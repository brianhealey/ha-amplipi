"""One media player per room."""

from __future__ import annotations

from typing import Any

from homeassistant.components import media_source
from homeassistant.components.media_player import (
    ATTR_MEDIA_ANNOUNCE,
    ATTR_MEDIA_EXTRA,
    BrowseMedia,
    MediaPlayerDeviceClass,
    MediaPlayerEntity,
    MediaPlayerEntityFeature,
    MediaPlayerState,
    MediaType,
    RepeatMode,
    SearchMedia,
    SearchMediaQuery,
    async_process_play_media_url,
)
from homeassistant.components.media_player import DOMAIN as MP_DOMAIN
from homeassistant.core import (
    Event,
    EventStateChangedData,
    HomeAssistant,
    callback,
)
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.event import async_track_state_change_event
from homeassistant.util import slugify
from yarl import URL

from .browse import async_browse, async_search, stream_from_id
from .client import AmpliPiError
from .const import DOMAIN, LOGGER
from .coordinator import AmpliPiConfigEntry, AmpliPiCoordinator
from .entity import AmpliPiRoomEntity
from .linked import LinkedPlayer, linked_entities
from .models import NO_SOURCE, Playback, Room, Stream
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
    | MediaPlayerEntityFeature.GROUPING
    | MediaPlayerEntityFeature.PLAY_MEDIA
    | MediaPlayerEntityFeature.MEDIA_ANNOUNCE
    | MediaPlayerEntityFeature.BROWSE_MEDIA
    | MediaPlayerEntityFeature.SEARCH_MEDIA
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
# In bytes.
MAX_NAME = 128
RADIO_BROWSER = "media-source://radio_browser/"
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
        for room in coordinator.data.rooms.values():
            if room.disabled or room.id in known:
                continue
            known.add(room.id)
            async_add_entities(
                [AmpliPiRoom(coordinator, room.id)],
                config_subentry_id=room.subentry_id,
            )

    add_new_rooms()
    entry.async_on_unload(coordinator.async_add_listener(add_new_rooms))


class AmpliPiRoom(AmpliPiRoomEntity, MediaPlayerEntity):
    """A room's speakers."""

    _attr_name = None
    _attr_device_class = MediaPlayerDeviceClass.SPEAKER
    _attr_media_content_type = MediaType.MUSIC
    _attr_volume_step = 0.03
    _linked: LinkedPlayer | None = None

    def __init__(self, coordinator: AmpliPiCoordinator, room_id: int) -> None:
        """Initialize the room."""
        super().__init__(coordinator, room_id)
        self._attr_unique_id = f"{coordinator.data.uid}_{self.room.key}"
        # The default would repeat the name of a room that is also an area.
        self.entity_id = f"{MP_DOMAIN}.{slugify(self.room.name)}"
        self._refresh()

    async def async_added_to_hass(self) -> None:
        """Follow the players linked to inputs."""
        await super().async_added_to_hass()
        if linked := set(linked_entities(self.coordinator.config_entry).values()):
            self.async_on_remove(
                async_track_state_change_event(
                    self.hass, linked, self._handle_linked_update
                )
            )
        self._refresh()

    @callback
    def _handle_linked_update(self, event: Event[EventStateChangedData]) -> None:
        if self._linked is not None or self._stream_is_analog:
            self._refresh()
            self.async_write_ha_state()

    @property
    def _stream_is_analog(self) -> bool:
        stream = self.coordinator.data.stream_for(self.room)
        return stream is not None and stream.is_analog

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

        self._attr_group_members = self._group_entity_ids()
        self._linked = LinkedPlayer.find(
            self.coordinator.hass, self.coordinator.config_entry, stream
        )
        if self._linked is not None:
            self._show_linked(self._linked)

    def _show_linked(self, linked: LinkedPlayer) -> None:
        """Show what the player behind an analog input plays."""
        self._attr_state = linked.state
        self._attr_supported_features |= linked.features
        if linked.state is MediaPlayerState.IDLE:
            return
        self._attr_media_title = linked.attribute("media_title")
        self._attr_media_artist = linked.attribute("media_artist")
        self._attr_media_album_name = linked.attribute("media_album_name")
        self._attr_media_channel = linked.attribute("media_channel")
        self._attr_media_duration = linked.attribute("media_duration")
        self._attr_media_position = linked.attribute("media_position")
        self._attr_media_position_updated_at = linked.attribute(
            "media_position_updated_at"
        )
        self._attr_shuffle = linked.attribute("shuffle")
        self._attr_repeat = linked.attribute("repeat")
        self._attr_media_image_hash = linked.image_hash

    def _group_entity_ids(self) -> list[str]:
        """Return the players of the rooms grouped with this one, it included."""
        if not self.room.is_on:
            return []
        registry = er.async_get(self.coordinator.hass)
        uid = self.coordinator.data.uid
        ids = [
            registry.async_get_entity_id(MP_DOMAIN, DOMAIN, f"{uid}_{room.key}")
            for room in self.coordinator.group_of(self.room)
        ]
        return [entity_id for entity_id in ids if entity_id is not None]

    async def async_join_players(self, group_members: list[str]) -> None:
        """Let other rooms hear what this room hears."""
        registry = er.async_get(self.hass)
        rooms = {
            f"{self.coordinator.data.uid}_{room.key}": room.id
            for room in self.coordinator.data.rooms.values()
            if not room.disabled
        }
        joining: set[int] = set()
        for entity_id in group_members:
            entry = registry.async_get(entity_id)
            if (
                entry is None
                or entry.platform != DOMAIN
                or (room_id := rooms.get(entry.unique_id)) is None
            ):
                raise ServiceValidationError(
                    translation_domain=DOMAIN,
                    translation_key="cannot_join",
                    translation_placeholders={"entity_id": entity_id},
                )
            joining.add(room_id)
        joining.discard(self.room_id)

        async with self.coordinator.routing_lock:
            state = self.coordinator.data
            group = {room.id for room in self.coordinator.group_of(self.room)}
            joining -= group
            if not joining:
                return
            source_id = self.room.source_id
            playing = state.stream_for(self.room) is not None
            moving = set(joining)
            if not self.room.is_on:
                source_id = self._idle_source()
                moving.add(self.room_id)
            left = {state.rooms[i].source_id for i in moving} - {source_id, NO_SOURCE}

            await self._connect(moving, source_id)
            self.coordinator.forget_idle_group(joining)
            if not playing:
                self.coordinator.set_idle_group(group | moving)
                self.coordinator.async_update_listeners()
            for old in left:
                await self._stop_if_unheard(old)

    async def async_unjoin_player(self) -> None:
        """Leave the group. The other rooms play on, this one is off."""
        async with self.coordinator.routing_lock:
            if len(self.coordinator.group_of(self.room)) < 2:
                return
            self.coordinator.forget_idle_group({self.room_id})
            await self._update_rooms({self.room_id}, source_id=NO_SOURCE)

    def _idle_source(self) -> int:
        """Return a source that plays nothing."""
        for source in self.coordinator.data.sources.values():
            if source.stream_id is None:
                return source.id
        raise ServiceValidationError(
            translation_domain=DOMAIN, translation_key="choose_source"
        )

    async def _stop_if_unheard(self, source_id: int) -> None:
        """Do not leave music running for nobody."""
        state = self.coordinator.data
        source = state.sources.get(source_id)
        if source and source.stream_id is not None and not state.rooms_on(source_id):
            await self.coordinator.send(
                self.coordinator.client.set_source_stream(source_id, None)
            )

    async def async_set_volume_level(self, volume: float) -> None:
        """Set the volume."""
        await self.coordinator.set_volume(self.room_id, volume)

    async def async_mute_volume(self, mute: bool) -> None:
        """Mute or unmute."""
        await self._update_rooms({self.room_id}, mute=mute)

    async def async_turn_off(self) -> None:
        """Disconnect the room, and stop its music if nobody else listens."""
        async with self.coordinator.routing_lock:
            old = self.room.source_id
            self.coordinator.forget_idle_group({self.room_id})
            await self._update_rooms({self.room_id}, source_id=NO_SOURCE)
            await self._stop_if_unheard(old)

    async def async_turn_on(self) -> None:
        """Connect the room, quietly, to a path that plays nothing."""
        async with self.coordinator.routing_lock:
            if self.room.is_on:
                return
            await self._update_rooms(
                {self.room_id}, source_id=self._idle_source(), mute=False
            )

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

        async def run(room_ids: set[int]) -> None:
            async with self.coordinator.routing_lock:
                await self._play(stream, source, room_ids)

        await self.coordinator.together(("source", stream.id), self.room_id, run)

    async def _connect(self, room_ids: set[int], source_id: int) -> None:
        """Put rooms on a source.

        A room that was silent should be heard now. One that was muted while
        playing stays muted.
        """
        state = self.coordinator.data
        silent = {i for i in room_ids if not state.stream_for(state.rooms[i])}
        if silent:
            await self._update_rooms(silent, source_id=source_id, mute=False)
        if room_ids - silent:
            await self._update_rooms(room_ids - silent, source_id=source_id)

    async def _play(self, stream: Stream, name: str, chosen: set[int]) -> None:
        """Play a stream in the chosen rooms and the rooms grouped with them."""
        coordinator = self.coordinator
        state = coordinator.data

        def hears_it(room: Room) -> bool:
            current = state.stream_for(room)
            return current is not None and current.id == stream.id and not room.is_split

        if all(hears_it(state.rooms[i]) for i in chosen):
            await self._start(stream)
            return
        rooms = {r.id for i in chosen for r in coordinator.group_of(state.rooms[i])}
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

        # Before the source changes: it tells which rooms were silent.
        silent = {i for i in rooms if state.stream_for(state.rooms[i]) is None}
        if plan.disconnect:
            await self._update_rooms(plan.disconnect, source_id=NO_SOURCE)
        if plan.switch:
            await coordinator.send(
                coordinator.client.set_source_stream(plan.source_id, stream.id)
            )
        if silent:
            await self._update_rooms(silent, source_id=plan.source_id, mute=False)
        if rooms - silent:
            await self._update_rooms(rooms - silent, source_id=plan.source_id)

        coordinator.forget_idle_group(rooms)
        for old in {state.rooms[i].source_id for i in rooms} - {plan.source_id}:
            await self._stop_if_unheard(old)
        if not plan.switch:
            await self._start(stream)

    async def _start(self, stream: Stream) -> None:
        """Let a stream play that is already on but stopped or paused."""
        playback = stream.playback
        if playback.state in ("stopped", "paused") and "play" in playback.commands:
            await self.coordinator.send(
                self.coordinator.client.stream_command(stream.id, "play")
            )

    async def async_play_media(
        self, media_type: MediaType | str, media_id: str, **kwargs: Any
    ) -> None:
        """Play a file, a station or one of the AmpliPi's own sources."""
        extra = kwargs.get(ATTR_MEDIA_EXTRA) or {}

        async def resolve() -> str:
            url = media_id
            if media_source.is_media_source_id(media_id):
                media = await media_source.async_resolve_media(
                    self.hass, media_id, self.entity_id
                )
                url = media.url
            url = async_process_play_media_url(self.hass, url)
            if not url.startswith(("http://", "https://")):
                raise ServiceValidationError(
                    translation_domain=DOMAIN,
                    translation_key="cannot_play",
                    translation_placeholders={"media": media_id},
                )
            return url

        if kwargs.get(ATTR_MEDIA_ANNOUNCE):
            await self.coordinator.announce(
                self.room_id, media_id, _announce_volume(extra), resolve
            )
            return
        if found := stream_from_id(self.coordinator.data, media_id):
            await self.async_select_source(found[0])
            return

        metadata = extra.get("metadata") or {}
        title = extra.get("title") or metadata.get("title")
        # A station is started again if it drops out; a file ends.
        is_station = media_type == MediaType.CHANNEL or media_id.startswith(
            RADIO_BROWSER
        )

        async def run(room_ids: set[int]) -> None:
            url = await resolve()
            name = _shorten(title or _title(url))
            async with self.coordinator.routing_lock:
                await self._play_url(media_id, url, name, is_station, room_ids)

        await self.coordinator.together(("media", media_id), self.room_id, run)

    async def _play_url(
        self, media_id: str, url: str, name: str, is_station: bool, rooms: set[int]
    ) -> None:
        coordinator = self.coordinator
        # Rooms that want the same station share one path.
        playing = coordinator.station(media_id) if is_station else None
        if playing is not None and not playing.playback.error:
            await self._play(playing, name, rooms)
            return
        if is_station:
            kind, config = "internet_radio", {"url": url}
        else:
            kind, config = "file_player", {"path": url}
        known = set(coordinator.data.streams)
        state = await coordinator.send(
            coordinator.client.create_temporary_stream(name, kind, config)
        )
        stream = state.streams[max(set(state.streams) - known)]
        try:
            await self._play(stream, name, rooms)
        except HomeAssistantError:
            await coordinator.send(coordinator.client.delete_stream(stream.id))
            raise
        if is_station:
            coordinator.remember_station(media_id, stream)

    async def async_browse_media(
        self,
        media_content_type: MediaType | str | None = None,
        media_content_id: str | None = None,
    ) -> BrowseMedia:
        """Show what can be played."""
        return await async_browse(self.hass, self.coordinator.data, media_content_id)

    async def async_search_media(self, query: SearchMediaQuery) -> SearchMedia:
        """Find something to play."""
        return await async_search(self.hass, self.coordinator.data, query)

    async def async_media_play(self) -> None:
        """Resume."""
        await self._command("play", "media_play")

    async def async_media_pause(self) -> None:
        """Pause."""
        await self._command("pause", "media_pause")

    async def async_media_stop(self) -> None:
        """Stop."""
        await self._command("stop", "media_stop")

    async def async_media_next_track(self) -> None:
        """Skip to the next track."""
        await self._command("next", "media_next_track")

    async def async_media_previous_track(self) -> None:
        """Go back a track."""
        await self._command("prev", "media_previous_track")

    async def async_media_seek(self, position: float) -> None:
        """Jump to a position in the track."""
        await self._command(f"seek={position}", "media_seek", seek_position=position)

    async def async_set_shuffle(self, shuffle: bool) -> None:
        """Turn shuffle on or off."""
        await self._command(
            f"shuffle={'on' if shuffle else 'off'}", "shuffle_set", shuffle=shuffle
        )

    async def async_set_repeat(self, repeat: RepeatMode) -> None:
        """Set the repeat mode."""
        await self._command(f"repeat={repeat.value}", "repeat_set", repeat=repeat)

    async def async_get_media_image(self) -> tuple[bytes | None, str | None]:
        """Return the artwork of what the room plays."""
        if self._linked is not None:
            return await self._linked.async_get_image()
        stream = self.coordinator.data.stream_for(self.room)
        if stream is None or stream.playback.art_id is None:
            return None, None
        try:
            return await self.coordinator.client.get_art(stream.id)
        except AmpliPiError as err:
            LOGGER.debug("No artwork for %s: %s", self.entity_id, err)
            return None, None

    async def _command(self, command: str, service: str, **data: object) -> None:
        """Press a button of what plays: a stream, or the player behind an input."""
        if self._linked is not None:
            await self._linked.async_call(service, self._context, **data)
            return
        stream = self.coordinator.data.stream_for(self.room)
        if stream is not None:
            await self.coordinator.send(
                self.coordinator.client.stream_command(stream.id, command)
            )

    async def _update_rooms(
        self, room_ids: set[int] | frozenset[int], **changes: object
    ) -> None:
        await self.coordinator.update_rooms(room_ids, **changes)


def _announce_volume(extra: dict[str, Any]) -> float | None:
    """Return the volume to announce at, given in percent as for Sonos."""
    if (volume := extra.get("volume")) is None:
        return None
    try:
        level = float(volume) / 100
    except TypeError, ValueError:
        level = -1
    if not 0 <= level <= 1:
        raise ServiceValidationError(
            translation_domain=DOMAIN, translation_key="announce_volume"
        )
    return level


def _shorten(name: str) -> str:
    """Return a name as long as the AmpliPi accepts."""
    return name.encode()[:MAX_NAME].decode(errors="ignore")


def _title(url: str) -> str:
    """Return a readable name for an address."""
    parsed = URL(url)
    return parsed.name.rpartition(".")[0] or parsed.name or parsed.host or "Music"


def _state(is_on: bool, stream: Stream | None) -> MediaPlayerState:
    if not is_on:
        return MediaPlayerState.OFF
    if stream is None:
        return MediaPlayerState.IDLE
    if stream.is_analog:
        # Nothing tells whether music is coming in.
        return MediaPlayerState.ON
    return STATES.get(stream.playback.state, MediaPlayerState.IDLE)
