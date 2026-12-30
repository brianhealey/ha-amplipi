"""Keeps one up-to-date copy of the AmpliPi's state."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .client import AmpliPiClient, AmpliPiConnectionError, AmpliPiError
from .const import DOMAIN, LOGGER, SUBENTRY_ROOM
from .health import HealthCoordinator
from .models import AmpliPiState, Room

type AmpliPiConfigEntry = ConfigEntry[AmpliPiCoordinator]

# Changes arrive on the event feed. The AmpliPi drops events for a reader that
# falls behind, so an occasional full read catches anything missed.
FALLBACK_INTERVAL = timedelta(seconds=60)
ANNOUNCE_GATHER = 0.05
RECONNECT_MIN = 1.0
RECONNECT_MAX = 30.0


@dataclass(slots=True)
class Announcement:
    """A message that is about to be sent."""

    room_ids: set[int] = field(default_factory=set)
    task: asyncio.Task[None] = field(init=False)


class AmpliPiCoordinator(DataUpdateCoordinator[AmpliPiState]):
    """Follow an AmpliPi and send it commands."""

    config_entry: AmpliPiConfigEntry
    # Set before any entity is created.
    hub_device_id: str

    def __init__(
        self, hass: HomeAssistant, entry: AmpliPiConfigEntry, client: AmpliPiClient
    ) -> None:
        """Initialize the coordinator."""
        super().__init__(
            hass,
            LOGGER,
            config_entry=entry,
            name=DOMAIN,
            update_interval=FALLBACK_INTERVAL,
            always_update=False,
        )
        self.client = client
        self.health = HealthCoordinator(hass, entry, client)
        # Choosing a source takes several requests that must not interleave.
        self.routing_lock = asyncio.Lock()
        # Rooms joined while nothing plays. The AmpliPi has no notion of that:
        # there, rooms are together only by hearing the same source.
        self._idle_groups: list[frozenset[int]] = []
        # How much louder or softer than its room each combined zone is.
        self._balance: dict[int, float] = {}
        # Stations that were started from the media browser, by media ID.
        self.stations: dict[str, int] = {}
        # Announcements that more rooms can still join.
        self._announcements: dict[tuple[str, float | None], Announcement] = {}

    def group_of(self, room: Room) -> list[Room]:
        """Return the rooms that act together with this one, itself included."""
        state = self.data
        if not room.is_on or state.stream_for(room) is not None:
            return state.group_of(room)
        for group in self._idle_groups:
            if room.id in group:
                rooms = [state.rooms[i] for i in sorted(group) if i in state.rooms]
                return [r for r in rooms if r.source_id == room.source_id]
        return [room]

    def set_idle_group(self, room_ids: set[int]) -> None:
        """Remember rooms joined while nothing plays."""
        self.forget_idle_group(room_ids)
        if len(room_ids) > 1:
            self._idle_groups.append(frozenset(room_ids))

    def forget_idle_group(self, room_ids: set[int]) -> None:
        """Take rooms out of the group they were in."""
        self._idle_groups = [
            rest for group in self._idle_groups if len(rest := group - room_ids) > 1
        ]

    async def _async_update_data(self) -> AmpliPiState:
        try:
            return self._checked(await self.client.get_state())
        except AmpliPiError as err:
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="cannot_connect",
                translation_placeholders={"error": str(err)},
            ) from err

    def _checked(self, state: AmpliPiState) -> AmpliPiState:
        """Refuse another AmpliPi that took over the address."""
        if state.uid != self.config_entry.unique_id:
            raise AmpliPiConnectionError("a different AmpliPi answers at this address")
        state = state.combined(
            {**subentry.data, "name": subentry.title, "subentry_id": subentry_id}
            for subentry_id, subentry in self.config_entry.subentries.items()
            if subentry.subentry_type == SUBENTRY_ROOM
        )
        for room in state.rooms.values():
            # At either end of the scale the difference cannot be seen.
            if all(0 < zone.volume < 1 for zone in room.zones):
                for zone in room.zones:
                    self._balance[zone.id] = zone.volume - room.volume
        return state

    def start_listening(self) -> None:
        """Follow the event feed until the entry is unloaded."""
        self.config_entry.async_create_background_task(
            self.hass, self._listen(), f"{DOMAIN} event feed"
        )

    async def _listen(self) -> None:
        delay = RECONNECT_MIN
        while True:
            try:
                async for state in self.client.events():
                    self._push(self._checked(state))
                    delay = RECONNECT_MIN
                error: AmpliPiError = AmpliPiConnectionError("event feed ended")
            except AmpliPiError as err:
                error = err
            LOGGER.debug("Event feed lost (%s), next try in %s s", error, delay)
            # A feed can end while the AmpliPi is fine: only an unanswered
            # request makes the rooms unavailable.
            await self.async_refresh()
            await asyncio.sleep(delay)
            delay = min(delay * 2, RECONNECT_MAX)

    def _push(self, state: AmpliPiState) -> None:
        if state != self.data or not self.last_update_success:
            self.async_set_updated_data(state)

    async def update_rooms(self, room_ids: Iterable[int], **changes: Any) -> None:
        """Change rooms, whatever number of zones each has."""
        rooms = [self.data.rooms[i] for i in room_ids]
        volume = changes.pop("vol_f", None)
        # The change to make, by the zones that need the same.
        updates: dict[float | None, list[int]] = {}
        for room in rooms:
            for zone_id in room.zone_ids:
                level = volume
                if volume and room.zones:
                    level = round(volume + self._balance.get(zone_id, 0), 4)
                    level = min(1.0, max(0.0, level))
                updates.setdefault(level, []).append(zone_id)
        for level, zone_ids in updates.items():
            extra = {} if level is None else {"vol_f": level}
            await self.send(self.client.update_rooms(zone_ids, **changes, **extra))

    async def announce(
        self,
        room_id: int,
        media_id: str,
        volume: float | None,
        resolve: Callable[[], Awaitable[str]],
    ) -> None:
        """Announce in a room.

        Home Assistant asks every room by itself. Rooms that get the same message
        at the same moment must hear it together, not one after another.
        """
        key = (media_id, volume)
        if (announcement := self._announcements.get(key)) is None:

            async def play(this: Announcement) -> None:
                try:
                    await asyncio.sleep(ANNOUNCE_GATHER)
                finally:
                    del self._announcements[key]
                url = await resolve()
                rooms = [self.data.rooms[i] for i in this.room_ids]
                zone_ids = [zone_id for room in rooms for zone_id in room.zone_ids]
                await self.send(self.client.announce(url, zone_ids, volume))

            announcement = self._announcements[key] = Announcement()
            announcement.task = self.config_entry.async_create_task(
                self.hass, play(announcement), f"{DOMAIN} announcement"
            )
        announcement.room_ids.add(room_id)
        # One room's caller giving up must not silence the others.
        await asyncio.shield(announcement.task)

    async def send(self, command: Awaitable[AmpliPiState]) -> AmpliPiState:
        """Run a command and show its result at once."""
        try:
            state = self._checked(await command)
        except AmpliPiError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="command_failed",
                translation_placeholders={"error": str(err)},
            ) from err
        self._push(state)
        return state
