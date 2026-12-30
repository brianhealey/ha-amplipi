"""Keeps one up-to-date copy of the AmpliPi's state."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Hashable, Iterable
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
from .models import AmpliPiState, Room, Stream

type AmpliPiConfigEntry = ConfigEntry[AmpliPiCoordinator]

# Changes arrive on the event feed. The AmpliPi drops events for a reader that
# falls behind, so an occasional full read catches anything missed.
FALLBACK_INTERVAL = timedelta(seconds=60)
# Home Assistant asks every room by itself, at the same moment.
GATHER = 0.01
ANNOUNCE_GATHER = 0.05
# The AmpliPi rounds volumes to whole decibels.
VOLUME_ROUNDING = 0.02
RECONNECT_MIN = 1.0
RECONNECT_MAX = 30.0


@dataclass(slots=True)
class Shared:
    """A request that several rooms make together, about to be carried out."""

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
        # The volume each zone was last given here.
        self._given: dict[int, float] = {}
        # Volume changes go one by one, or an old one could end up last.
        self._volume_lock = asyncio.Lock()
        self._volume_wanted: dict[int, object] = {}
        # Stations that were started from the media browser, by media ID: the
        # stream and its name. The AmpliPi uses IDs again.
        self._stations: dict[str, tuple[int, str]] = {}
        # Requests that more rooms can still join.
        self._shared: dict[Hashable, Shared] = {}
        self._revision = 0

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
            state = self._checked(await self.client.get_state())
        except AmpliPiError as err:
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="cannot_connect",
                translation_placeholders={"error": str(err)},
            ) from err
        return state if self._is_new(state) else self.data

    def _is_new(self, state: AmpliPiState) -> bool:
        """Return whether nothing newer is known: answers can overtake each other."""
        if state.revision < self._revision:
            return False
        self._revision = state.revision
        self._stations = {
            media_id: (stream_id, name)
            for media_id, (stream_id, name) in self._stations.items()
            if (stream := state.streams.get(stream_id))
            and stream.temporary
            and stream.name == name
        }
        if not self._volume_lock.locked():
            self._learn_balance(state)
        return True

    def _learn_balance(self, state: AmpliPiState) -> None:
        """Remember how zones of a room differ, if someone else set them."""
        for room in state.rooms.values():
            # At either end of the scale the difference cannot be seen.
            if not all(0 < zone.volume < 1 for zone in room.zones):
                continue
            # What was set here comes back rounded, which would add up.
            if all(
                abs(zone.volume - self._given.get(zone.id, -1)) < VOLUME_ROUNDING
                for zone in room.zones
            ):
                continue
            for zone in room.zones:
                self._balance[zone.id] = zone.volume - room.volume
                self._given.pop(zone.id, None)

    def station(self, media_id: str) -> Stream | None:
        """Return the stream that already plays a station."""
        stream_id, _ = self._stations.get(media_id, (None, ""))
        return self.data.streams.get(stream_id)

    def remember_station(self, media_id: str, stream: Stream) -> None:
        """Let other rooms that want this station join it."""
        self._stations[media_id] = (stream.id, stream.name)

    def _checked(self, state: AmpliPiState) -> AmpliPiState:
        """Refuse another AmpliPi that took over the address."""
        if state.uid != self.config_entry.unique_id:
            raise AmpliPiConnectionError("a different AmpliPi answers at this address")
        return state.combined(
            {**subentry.data, "name": subentry.title, "subentry_id": subentry_id}
            for subentry_id, subentry in self.config_entry.subentries.items()
            if subentry.subentry_type == SUBENTRY_ROOM
        )

    def start_listening(self) -> None:
        """Follow the event feed until the entry is unloaded."""
        self.config_entry.async_create_background_task(
            self.hass, self._listen(), f"{DOMAIN} event feed"
        )

    async def _listen(self) -> None:
        delay = RECONNECT_MIN
        while True:
            # This may be to an AmpliPi that was reset meanwhile.
            self._revision = 0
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
        if not self._is_new(state):
            return
        if state != self.data or not self.last_update_success:
            self.async_set_updated_data(state)

    async def update_rooms(self, room_ids: Iterable[int], **changes: Any) -> None:
        """Change rooms, whatever number of zones each has."""
        zone_ids = [z for i in room_ids for z in self.data.rooms[i].zone_ids]
        await self.send(self.client.update_rooms(zone_ids, **changes))

    async def set_volume(self, room_id: int, volume: float) -> None:
        """Set a room's volume, keeping the balance between its zones."""
        request = self._volume_wanted[room_id] = object()
        async with self._volume_lock:
            if self._volume_wanted.get(room_id) is not request:
                return  # the slider has moved on
            room = self.data.rooms[room_id]
            if not room.zones:
                await self.send(self.client.update_rooms(room.zone_ids, vol_f=volume))
                return
            levels = dict.fromkeys(room.zone_ids, volume)
            if volume:
                for zone_id in levels:
                    level = round(volume + self._balance.get(zone_id, 0), 4)
                    levels[zone_id] = min(1.0, max(0.0, level))
            await self.send(
                self.client.update_each_room(
                    [
                        {"id": zone_id, "vol_f": level}
                        for zone_id, level in levels.items()
                    ]
                )
            )
            self._given.update(levels)

    async def together(
        self,
        key: Hashable,
        room_id: int,
        run: Callable[[set[int]], Awaitable[None]],
        wait: float = GATHER,
    ) -> None:
        """Carry out once what several rooms are asked at the same moment.

        Home Assistant asks every room by itself. One after another, they would
        get in each other's way or hear the same thing at different times.
        """
        if (shared := self._shared.get(key)) is None:

            async def carry_out(this: Shared) -> None:
                try:
                    await asyncio.sleep(wait)
                finally:
                    del self._shared[key]
                await run(this.room_ids)

            shared = self._shared[key] = Shared()
            shared.task = self.config_entry.async_create_task(
                self.hass, carry_out(shared), f"{DOMAIN} {key}"
            )
        shared.room_ids.add(room_id)
        # One room's caller giving up must not stop the others.
        await asyncio.shield(shared.task)

    async def announce(
        self,
        room_id: int,
        media_id: str,
        volume: float | None,
        resolve: Callable[[], Awaitable[str]],
    ) -> None:
        """Announce in a room, together with others that get the same message."""

        async def run(room_ids: set[int]) -> None:
            url = await resolve()
            zone_ids = [z for i in room_ids for z in self.data.rooms[i].zone_ids]
            await self.send(self.client.announce(url, zone_ids, volume))

        await self.together(
            ("announce", media_id, volume), room_id, run, ANNOUNCE_GATHER
        )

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
