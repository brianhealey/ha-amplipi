"""Decides which of the four audio paths plays a stream.

People choose what to hear, never a source number, so this has to do what they
would expect: join what is already playing, use a free path, and never take one
away from other rooms.
"""

from __future__ import annotations

from dataclasses import dataclass

from .models import AmpliPiState, Room, Source, Stream


class NoFreeSourceError(Exception):
    """Every path that can play this is in use by other rooms."""

    def __init__(self, busy_rooms: list[Room]) -> None:
        """Initialize with the rooms in the way."""
        super().__init__("no free source")
        self.busy_rooms = busy_rooms


@dataclass(frozen=True, slots=True)
class Plan:
    """How to let some rooms hear a stream."""

    source_id: int
    # Whether the source has to be switched to the stream.
    switch: bool
    # Idle rooms that would otherwise start playing along.
    disconnect: frozenset[int]


def plan_route(state: AmpliPiState, stream: Stream, room_ids: set[int]) -> Plan:
    """Plan how the given rooms can hear a stream."""
    for source in state.sources.values():
        if source.stream_id == stream.id and _can_play(source, stream):
            return Plan(source.id, switch=False, disconnect=frozenset())

    candidates = [s for s in state.sources.values() if _can_play(s, stream)]
    current = {state.rooms[room_id].source_id for room_id in room_ids}

    def others(source: Source) -> list[Room]:
        return [r for r in state.rooms_on(source.id) if r.id not in room_ids]

    free = [s for s in candidates if s.stream_id not in state.streams or not others(s)]
    if not free:
        # Rooms are on these, but none hears anything.
        free = [s for s in candidates if state.streams[s.stream_id].is_silent]
    if not free:
        raise NoFreeSourceError([room for s in candidates for room in others(s)])

    # Stay on the present path if possible, then prefer an unused one, then the
    # one that disturbs the fewest idle rooms.
    best = min(
        free,
        key=lambda s: (
            s.id not in current or (s.stream_id is None and bool(others(s))),
            s.stream_id is not None,
            len(others(s)),
            s.id,
        ),
    )
    return Plan(
        best.id, switch=True, disconnect=frozenset(room.id for room in others(best))
    )


def _can_play(source: Source, stream: Stream) -> bool:
    if stream.is_analog:
        return source.id == stream.input_index and not source.dac_on_rca
    return source.has_dac
