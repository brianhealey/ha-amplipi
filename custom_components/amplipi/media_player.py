"""One media player per room."""

from __future__ import annotations

from homeassistant.components.media_player import DOMAIN as MP_DOMAIN
from homeassistant.components.media_player import (
    MediaPlayerDeviceClass,
    MediaPlayerEntity,
    MediaPlayerEntityFeature,
    MediaPlayerState,
    MediaType,
    RepeatMode,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util import slugify

from .client import AmpliPiError
from .const import DOMAIN, LOGGER
from .coordinator import AmpliPiConfigEntry, AmpliPiCoordinator
from .entity import AmpliPiRoomEntity
from .models import NO_SOURCE, Playback, Stream
from .routing import NoFreeSourceError, plan_route

# The coordinator orders the requests that need it.
PARALLEL_UPDATES = 0

ALWAYS = (
    MediaPlayerEntityFeature.VOLUME_SET
    | MediaPlayerEntityFeature.VOLUME_STEP
    | MediaPlayerEntityFeature.VOLUME_MUTE
    | MediaPlayerEntityFeature.SELECT_SOURCE
    | MediaPlayerEntityFeature.TURN_ON
    | MediaPlayerEntityFeature.TURN_OFF
)
COMMANDS = {
    "play": MediaPlayerEntityFeature.PLAY,
    "pause": MediaPlayerEntityFeature.PAUSE,
    "stop": MediaPlayerEntityFeature.STOP,
    "next": MediaPlayerEntityFeature.NEXT_TRACK,
    "prev": MediaPlayerEntityFeature.PREVIOUS_TRACK,
    "seek": MediaPlayerEntityFeature.SEEK,
    "shuffle": MediaPlayerEntityFeature.SHUFFLE_SET,
    "repeat": MediaPlayerEntityFeature.REPEAT_SET,
}
REPEAT = {"one": RepeatMode.ONE, "all": RepeatMode.ALL}
STATES = {
    "playing": MediaPlayerState.PLAYING,
    "paused": MediaPlayerState.PAUSED,
    "loading": MediaPlayerState.BUFFERING,
}


async def async_setup_entry(
    hass: HomeAssistant,
    entry: AmpliPiConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add a player for every room, now and when one is enabled later."""
    coordinator = entry.runtime_data
    known: set[int] = set()

    @callback
    def add_new_rooms() -> None:
        new = {
            room.id
            for room in coordinator.data.rooms.values()
            if not room.disabled and room.id not in known
        }
        if new:
            known.update(new)
            async_add_entities(AmpliPiRoom(coordinator, i) for i in sorted(new))

    add_new_rooms()
    entry.async_on_unload(coordinator.async_add_listener(add_new_rooms))


class AmpliPiRoom(AmpliPiRoomEntity, MediaPlayerEntity):
    """A room's speakers."""

    _attr_name = None
    _attr_device_class = MediaPlayerDeviceClass.SPEAKER
    _attr_media_content_type = MediaType.MUSIC
    _attr_volume_step = 0.03

    def __init__(self, coordinator: AmpliPiCoordinator, room_id: int) -> None:
        """Initialize the room."""
        super().__init__(coordinator, room_id)
        self._attr_unique_id = f"{coordinator.data.uid}_zone_{room_id}"
        # The default would repeat the name of a room that is also an area.
        self.entity_id = f"{MP_DOMAIN}.{slugify(self.room.name)}"
        self._refresh()

    @callback
    def _handle_coordinator_update(self) -> None:
        self._refresh()
        super()._handle_coordinator_update()

    @callback
    def _refresh(self) -> None:
        """Take over the room's state from the coordinator."""
        state = self.coordinator.data
        if self.room_id not in state.rooms:
            return
        room = self.room
        stream = state.stream_for(room)
        playback = stream.playback if stream else Playback()

        self._attr_volume_level = room.volume
        self._attr_is_volume_muted = room.muted
        self._attr_state = _state(room.is_on, stream)

        choices = state.playable_streams()
        self._attr_source_list = list(choices)
        self._attr_source = next(
            (name for name, s in choices.items() if stream and s.id == stream.id), None
        )

        active = self._attr_state in (
            MediaPlayerState.PLAYING,
            MediaPlayerState.PAUSED,
            MediaPlayerState.BUFFERING,
        )
        shown = playback if active else Playback()
        self._attr_media_title = shown.track or shown.station
        self._attr_media_artist = shown.artist
        self._attr_media_album_name = shown.album
        self._attr_media_channel = shown.station
        self._attr_media_duration = shown.duration
        self._attr_media_position = shown.position
        self._attr_media_position_updated_at = shown.position_updated_at
        self._attr_shuffle = shown.shuffle
        self._attr_repeat = REPEAT.get(shown.repeat, RepeatMode.OFF)
        # Home Assistant shows the picture when it has a hash, and fetches it
        # again when the hash changes.
        self._attr_media_image_hash = shown.art_id

        features = ALWAYS
        for command, feature in COMMANDS.items():
            if command in playback.commands:
                features |= feature
        self._attr_supported_features = features

    async def async_set_volume_level(self, volume: float) -> None:
        """Set the volume."""
        await self._update_rooms({self.room_id}, vol_f=volume)

    async def async_mute_volume(self, mute: bool) -> None:
        """Mute or unmute."""
        await self._update_rooms({self.room_id}, mute=mute)

    async def async_turn_off(self) -> None:
        """Disconnect the room, and stop its music if nobody else listens."""
        async with self.coordinator.routing_lock:
            state = self.coordinator.data
            room = self.room
            await self._update_rooms({self.room_id}, source_id=NO_SOURCE)
            if state.stream_for(room) and state.rooms_on(room.source_id) == [room]:
                await self.coordinator.send(
                    self.coordinator.client.set_source_stream(room.source_id, None)
                )

    async def async_turn_on(self) -> None:
        """Connect the room, quietly, to a path that plays nothing."""
        async with self.coordinator.routing_lock:
            if self.room.is_on:
                return
            state = self.coordinator.data
            idle = [s.id for s in state.sources.values() if s.stream_id is None]
            if not idle:
                raise ServiceValidationError(
                    translation_domain=DOMAIN, translation_key="choose_source"
                )
            await self._update_rooms({self.room_id}, source_id=idle[0], mute=False)

    async def async_select_source(self, source: str) -> None:
        """Play a stream in this room and the rooms grouped with it."""
        stream = self.coordinator.data.playable_streams().get(source)
        if stream is None:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="unknown_source",
                translation_placeholders={"source": source},
            )
        if stream.playback.error:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="source_not_working",
                translation_placeholders={
                    "source": source,
                    "error": stream.playback.error,
                },
            )
        async with self.coordinator.routing_lock:
            await self._play(stream, source)

    async def _play(self, stream: Stream, name: str) -> None:
        coordinator = self.coordinator
        state = coordinator.data
        current = state.stream_for(self.room)
        if current is not None and current.id == stream.id:
            return
        rooms = {room.id for room in state.group_of(self.room)}
        try:
            plan = plan_route(state, stream, rooms)
        except NoFreeSourceError as err:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="no_free_source",
                translation_placeholders={
                    "source": name,
                    "rooms": ", ".join(dict.fromkeys(r.name for r in err.busy_rooms)),
                },
            ) from err

        if plan.disconnect:
            await self._update_rooms(plan.disconnect, source_id=NO_SOURCE)
        if plan.switch:
            await coordinator.send(
                coordinator.client.set_source_stream(plan.source_id, stream.id)
            )
        # A room that was silent because nothing played should be heard now. One
        # that was muted while playing stays muted.
        changes = {"source_id": plan.source_id}
        if current is None:
            changes["mute"] = False
        await self._update_rooms(rooms, **changes)

        # Do not leave the old music running for nobody.
        old = state.rooms[self.room_id].source_id
        if (
            current is not None
            and old != plan.source_id
            and not coordinator.data.rooms_on(old)
        ):
            await coordinator.send(coordinator.client.set_source_stream(old, None))

    async def async_media_play(self) -> None:
        """Resume."""
        await self._command("play")

    async def async_media_pause(self) -> None:
        """Pause."""
        await self._command("pause")

    async def async_media_stop(self) -> None:
        """Stop."""
        await self._command("stop")

    async def async_media_next_track(self) -> None:
        """Skip to the next track."""
        await self._command("next")

    async def async_media_previous_track(self) -> None:
        """Go back a track."""
        await self._command("prev")

    async def async_media_seek(self, position: float) -> None:
        """Jump to a position in the track."""
        await self._command(f"seek={position}")

    async def async_set_shuffle(self, shuffle: bool) -> None:
        """Turn shuffle on or off."""
        await self._command(f"shuffle={'on' if shuffle else 'off'}")

    async def async_set_repeat(self, repeat: RepeatMode) -> None:
        """Set the repeat mode."""
        await self._command(f"repeat={repeat.value}")

    async def async_get_media_image(self) -> tuple[bytes | None, str | None]:
        """Return the artwork, which the AmpliPi has for every source."""
        stream = self.coordinator.data.stream_for(self.room)
        if stream is None or stream.playback.art_id is None:
            return None, None
        try:
            return await self.coordinator.client.get_art(stream.id)
        except AmpliPiError as err:
            LOGGER.debug("No artwork for %s: %s", self.entity_id, err)
            return None, None

    async def _command(self, command: str) -> None:
        stream = self.coordinator.data.stream_for(self.room)
        if stream is not None:
            await self.coordinator.send(
                self.coordinator.client.stream_command(stream.id, command)
            )

    async def _update_rooms(
        self, room_ids: set[int] | frozenset[int], **changes: object
    ) -> None:
        await self.coordinator.send(
            self.coordinator.client.update_rooms(room_ids, **changes)
        )


def _state(is_on: bool, stream: Stream | None) -> MediaPlayerState:
    if not is_on:
        return MediaPlayerState.OFF
    if stream is None:
        return MediaPlayerState.IDLE
    if stream.is_analog:
        # Nothing tells whether music is coming in.
        return MediaPlayerState.ON
    return STATES.get(stream.playback.state, MediaPlayerState.IDLE)
