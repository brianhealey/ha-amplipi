"""What an AmpliPi reports, as typed read-only data."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

NO_SOURCE = -1

# Stream types that carry no audio of their own on this software.
UNSUPPORTED_TYPES = frozenset({"aux", "plexamp"})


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
    input_index: int | None = None
    playback: Playback = field(default_factory=Playback)

    @property
    def is_analog(self) -> bool:
        """Return whether this is one of the RCA inputs."""
        return self.type == "rca"


@dataclass(frozen=True, slots=True)
class Source:
    """One of the four audio paths. Never shown to people."""

    id: int
    stream_id: int | None
    has_dac: bool = True
    dac_on_rca: bool = False


@dataclass(frozen=True, slots=True)
class Room:
    """An amplified zone."""

    id: int
    name: str
    source_id: int
    muted: bool
    volume: float
    disabled: bool = False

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
            if stream.disabled or stream.type in UNSUPPORTED_TYPES:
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


def parse_state(data: dict[str, Any]) -> AmpliPiState:
    """Convert the API's JSON. Raises KeyError or ValueError if it is not one."""
    info = data["info"]
    streams: dict[int, Stream] = {}
    for raw in data.get("streams") or []:
        playing = raw.get("info") or {}
        updated = playing.get("position_updated_at")
        streams[raw["id"]] = Stream(
            id=raw["id"],
            name=raw["name"],
            type=raw["type"],
            disabled=bool(raw.get("disabled")),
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
        rooms={
            raw["id"]: Room(
                id=raw["id"],
                name=raw["name"],
                source_id=raw["source_id"],
                muted=raw["mute"],
                volume=raw["vol_f"],
                disabled=raw.get("disabled", False),
            )
            for raw in data["zones"]
        },
        streams=streams,
    )
