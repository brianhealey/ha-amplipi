"""What an AmpliPi reports, as typed read-only data."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import Any

NO_SOURCE = -1

# Stream types that carry no audio of their own on this software.
UNSUPPORTED_TYPES = frozenset({"aux", "plexamp"})
SILENT = frozenset({"stopped", "connected", "disconnected", "error"})


@dataclass(frozen=True, slots=True)
class Playback:
    """What a stream is playing."""

    state: str = ""
    track: str | None = None
    artist: str | None = None
    album: str | None = None
    station: str | None = None
    image_url: str | None = None
    error: str | None = None
    commands: frozenset[str] = frozenset()
    duration: float | None = None
    position: float | None = None
    position_updated_at: datetime | None = None
    shuffle: bool = False
    repeat: str = ""
    # Changes with the artwork; None when there is none.
    art_id: str | None = None


@dataclass(frozen=True, slots=True)
class Stream:
    """Something that can be played: AirPlay, a station, an analog input."""

    id: int
    name: str
    type: str
    disabled: bool = False
    # Made to play one thing, so not something to choose.
    temporary: bool = False
    input_index: int | None = None
    playback: Playback = field(default_factory=Playback)

    @property
    def is_analog(self) -> bool:
        """Return whether this is one of the RCA inputs."""
        return self.type == "rca"

    @property
    def is_silent(self) -> bool:
        """Return whether it plays nothing, and nobody means to continue it."""
        return self.playback.state in SILENT


@dataclass(frozen=True, slots=True)
class Source:
    """One of the four audio paths. Never shown to people."""

    id: int
    stream_id: int | None
    has_dac: bool = True
    dac_on_rca: bool = False


@dataclass(frozen=True, slots=True)
class Room:
    """A zone, or several zones that are one room to the people in it."""

    id: int
    name: str
    source_id: int
    muted: bool
    volume: float
    disabled: bool = False
    # The zones of a combined room.
    zones: tuple[Room, ...] = ()
    subentry_id: str | None = None

    @property
    def key(self) -> str:
        """Return what identifies the room, also after a restart."""
        if self.subentry_id:
            return f"room_{self.subentry_id}"
        return f"zone_{self.id}"

    @property
    def zone_ids(self) -> list[int]:
        """Return the zones the room consists of."""
        return [zone.id for zone in self.zones] or [self.id]

    @property
    def is_split(self) -> bool:
        """Return whether the zones of the room hear different things."""
        return len({zone.source_id for zone in self.zones}) > 1

    @property
    def is_on(self) -> bool:
        """Return whether the room is connected to a source."""
        return self.source_id >= 0


@dataclass(frozen=True, slots=True)
class AmpliPiState:
    """Everything an AmpliPi reports."""

    uid: str
    version: str
    sources: dict[int, Source]
    rooms: dict[int, Room]
    streams: dict[int, Stream]
    # Every zone on its own, whatever is combined in rooms.
    zones: dict[int, Room]
    presets: dict[int, str] = field(default_factory=dict)
    # Whether the equalizer is on, by the sources that have one.
    equalizers: dict[int, bool] = field(default_factory=dict)
    # Grows with every change on the AmpliPi. 0 if it does not tell.
    revision: int = field(default=0, compare=False)

    def combined(self, rooms: Iterable[Mapping[str, Any]]) -> AmpliPiState:
        """Return the state with some zones shown as one room."""
        result = dict(self.rooms)
        for wanted in rooms:
            zones = tuple(
                result[i]
                for i in sorted(wanted["zones"])
                if i in result and not result[i].disabled and not result[i].zones
            )
            if len(zones) < 2:
                continue
            on = [zone for zone in zones if zone.is_on]
            for zone in zones:
                del result[zone.id]
            result[zones[0].id] = Room(
                id=zones[0].id,
                name=wanted["name"],
                source_id=on[0].source_id if on else NO_SOURCE,
                muted=all(zone.muted for zone in on or zones),
                volume=sum(zone.volume for zone in zones) / len(zones),
                zones=zones,
                subentry_id=wanted["subentry_id"],
            )
        return replace(self, rooms=dict(sorted(result.items())))

    def stream_for(self, room: Room) -> Stream | None:
        """Return the stream a room is listening to."""
        source = self.sources.get(room.source_id)
        if source is None or source.stream_id is None:
            return None
        return self.streams.get(source.stream_id)

    def rooms_on(self, source_id: int) -> list[Room]:
        """Return the usable rooms connected to a source."""
        return [
            room
            for room in self.rooms.values()
            if room.source_id == source_id and not room.disabled
        ]

    def group_of(self, room: Room) -> list[Room]:
        """Return the rooms sharing what this room plays, itself included."""
        if self.stream_for(room) is None:
            return [room]
        return self.rooms_on(room.source_id)

    def playable_streams(self) -> dict[str, Stream]:
        """Return the streams a room can choose, by unique display name."""
        result: dict[str, Stream] = {}
        for stream in self.streams.values():
            if stream.disabled or stream.temporary or stream.type in UNSUPPORTED_TYPES:
                continue
            if stream.is_analog:
                source = self.sources.get(stream.input_index or 0)
                # The jack is taken by a sound card's cable.
                if source is None or source.dac_on_rca:
                    continue
            name, count = stream.name, 2
            while name in result:
                name, count = f"{stream.name} ({count})", count + 1
            result[name] = stream
        return result


def _stream_id(value: str) -> int | None:
    prefix, _, number = value.partition("=")
    return int(number) if prefix == "stream" and number.isdigit() else None


def _without_announcement(data: dict[str, Any]) -> dict[str, Any]:
    """Return the state as it will be again when the announcement is over.

    Rooms would otherwise seem to change what they play for a few seconds, which
    sets off automations. What someone changed meanwhile is shown as it is.
    """
    announcement = data["announcement"]
    stream_id = announcement["stream_id"]
    changed = {zone["id"]: zone for zone in announcement["zones"]}

    def room(raw: dict[str, Any]) -> dict[str, Any]:
        if (zone := changed.get(raw["id"])) is None:
            return raw
        before, during, raw = zone["before"], zone["during"], dict(raw)
        if raw["vol"] == during["vol"]:
            low, high = raw.get("vol_min", -80), raw.get("vol_max", 0)
            raw["vol_f"] = (before["vol"] - low) / ((high - low) or 1)
        if raw["source_id"] == during["source_id"]:
            raw["source_id"] = before["source_id"]
            if raw["mute"] == during["mute"]:
                raw["mute"] = before["mute"]
        return raw

    def source(raw: dict[str, Any]) -> dict[str, Any]:
        if _stream_id(raw.get("input") or "") != stream_id:
            return raw
        return {**raw, "input": announcement.get("input", "")}

    return {
        **data,
        "zones": [room(raw) for raw in data["zones"]],
        "sources": [source(raw) for raw in data["sources"]],
        "streams": [s for s in data.get("streams") or [] if s["id"] != stream_id],
    }


def parse_state(data: dict[str, Any]) -> AmpliPiState:
    """Convert the API's JSON. Raises KeyError or ValueError if it is not one."""
    info = data["info"]
    if data.get("announcement"):
        data = _without_announcement(data)
    streams: dict[int, Stream] = {}
    for raw in data.get("streams") or []:
        playing = raw.get("info") or {}
        updated = playing.get("position_updated_at")
        streams[raw["id"]] = Stream(
            id=raw["id"],
            name=raw["name"],
            type=raw["type"],
            disabled=bool(raw.get("disabled")),
            temporary=raw.get("temporary", (raw.get("config") or {}).get("temporary"))
            is True,
            # The event feed gives the index; the full state has it in config.
            input_index=raw.get("input_index", (raw.get("config") or {}).get("index")),
            playback=Playback(
                state=playing.get("state", ""),
                track=playing.get("track") or None,
                artist=playing.get("artist") or None,
                album=playing.get("album") or None,
                station=playing.get("station") or None,
                image_url=playing.get("img_url") or None,
                error=playing.get("error") or None,
                commands=frozenset(playing.get("supported_cmds") or ()),
                duration=playing.get("duration"),
                position=playing.get("position", 0) if updated else None,
                position_updated_at=datetime.fromisoformat(updated)
                if updated
                else None,
                shuffle=playing.get("shuffle", False),
                repeat=playing.get("repeat", ""),
                art_id=playing.get("art_id") or None,
            ),
        )
    zones = {
        raw["id"]: Room(
            id=raw["id"],
            name=raw["name"],
            source_id=raw["source_id"],
            muted=raw["mute"],
            volume=raw["vol_f"],
            disabled=raw.get("disabled", False),
        )
        for raw in data["zones"]
    }
    return AmpliPiState(
        uid=info["uid"],
        version=info["version"],
        sources={
            raw["id"]: Source(
                id=raw["id"],
                stream_id=_stream_id(raw.get("input") or ""),
                has_dac=raw.get("has_dac", True),
                dac_on_rca=raw.get("dac_on_rca", False),
            )
            for raw in data["sources"]
        },
        rooms=zones,
        zones=zones,
        streams=streams,
        presets={raw["id"]: raw["name"] for raw in data.get("presets") or []},
        equalizers={
            raw["id"]: raw["eq"]["enabled"]
            for raw in data["sources"]
            if raw.get("eq") and info.get("eq_available")
        },
        revision=data.get("revision", 0),
    )
