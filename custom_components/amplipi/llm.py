"""Tools that let a voice assistant or AI agent use the rooms."""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

import probatio
from homeassistant.components.homeassistant import async_should_expose
from homeassistant.components.llm import LLMTools
from homeassistant.components.media_player import DOMAIN as MP_DOMAIN
from homeassistant.core import HomeAssistant, State, callback
from homeassistant.helpers import area_registry as ar
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import intent
from homeassistant.helpers.llm import (
    LLM_API_ASSIST,
    LLMContext,
    Tool,
    ToolAnnotations,
    ToolInput,
    ToolResult,
)

from .const import DOMAIN

READ = ToolAnnotations(
    read_only=True, destructive=False, idempotent=True, open_world=False
)
CONTROL = ToolAnnotations(destructive=False, idempotent=True, open_world=False)
SAY = ToolAnnotations(destructive=False, open_world=False)

PLAYING = ("playing", "paused", "buffering", "on")


class ToolError(Exception):
    """Something the model can put right or tell the user."""


@callback
def _exposed(hass: HomeAssistant, llm_context: LLMContext) -> dict[str, State]:
    """Return the rooms that this assistant may know about, by entity ID."""
    registry = er.async_get(hass)
    return {
        state.entity_id: state
        for state in sorted(hass.states.async_all(MP_DOMAIN), key=lambda s: s.name)
        if (entity := registry.async_get(state.entity_id)) is not None
        and entity.platform == DOMAIN
        and state.state != "unavailable"
        and async_should_expose(hass, llm_context.assistant, state.entity_id)
    }


def _normalize(name: str) -> str:
    return " ".join(name.casefold().split())


class RoomTool(Tool):
    """A tool that works on rooms given by name."""

    integration = DOMAIN

    async def async_call(
        self, hass: HomeAssistant, tool_input: ToolInput, llm_context: LLMContext
    ) -> ToolResult:
        """Call the tool."""
        rooms = _exposed(hass, llm_context)
        args = {
            key: value
            for key, value in tool_input.tool_args.items()
            if not intent.is_blank_slot_value(value) and value != []
        }
        try:
            data = await self._run(hass, llm_context, rooms, self.parameters(args))
        except ToolError as err:
            return ToolResult(data={"error": str(err)}, error=True)
        return ToolResult(data=data)

    async def _run(
        self,
        hass: HomeAssistant,
        llm_context: LLMContext,
        rooms: dict[str, State],
        args: dict[str, Any],
    ) -> dict[str, Any]:
        raise NotImplementedError

    @staticmethod
    def _find(
        hass: HomeAssistant,
        llm_context: LLMContext,
        rooms: dict[str, State],
        names: Iterable[str] | None,
    ) -> list[str]:
        """Return the entity IDs of rooms, or of the room the user is in."""
        entities, devices = er.async_get(hass), dr.async_get(hass)
        areas = ar.async_get(hass)
        by_name: dict[str, list[str]] = {}
        by_area: dict[str, list[str]] = {}
        for entity_id, state in rooms.items():
            entity = entities.async_get(entity_id)
            for name in intent.async_get_entity_aliases(hass, entity, state=state):
                by_name.setdefault(_normalize(name), []).append(entity_id)
            device = devices.async_get(entity.device_id) if entity.device_id else None
            if area_id := entity.area_id or (device and device.area_id):
                by_area.setdefault(area_id, []).append(entity_id)

        if not names:
            speaker = (
                devices.async_get(llm_context.device_id)
                if llm_context.device_id
                else None
            )
            if speaker and speaker.area_id in by_area:
                return by_area[speaker.area_id]
            raise ToolError(f"Say which room. {_choices(rooms)}")

        found: dict[str, None] = {}
        for name in names:
            matches = by_name.get(_normalize(name))
            if not matches and (area := areas.async_get_area_by_name(name)):
                matches = by_area.get(area.id)
            if not matches:
                raise ToolError(f"There is no room called {name}. {_choices(rooms)}")
            found.update(dict.fromkeys(matches))
        return list(found)

    @staticmethod
    async def _service(
        hass: HomeAssistant, llm_context: LLMContext, service: str, **data: Any
    ) -> None:
        await hass.services.async_call(
            MP_DOMAIN, service, data, blocking=True, context=llm_context.context
        )

    @staticmethod
    async def _join(
        hass: HomeAssistant, llm_context: LLMContext, leader: str, others: list[str]
    ) -> None:
        if others:
            await RoomTool._service(
                hass, llm_context, "join", entity_id=leader, group_members=others
            )


def _choices(rooms: dict[str, State]) -> str:
    return f"Rooms: {', '.join(state.name for state in rooms.values())}."


def _names(rooms: dict[str, State], entity_ids: Iterable[str]) -> list[str]:
    return [rooms[entity_id].name for entity_id in entity_ids if entity_id in rooms]


ROOMS = [cv.string]
WHICH = "Names of the rooms. Leave out for the room that the user is in"


class NowPlayingTool(RoomTool):
    """Tell what plays where."""

    name = f"{DOMAIN}__now_playing"
    title = "What plays in each room"
    description = (
        "Tells what every room of the AmpliPi sound system plays, its volume, which "
        "rooms are grouped, and which sources can be chosen."
    )
    annotations = READ

    async def _run(self, hass, llm_context, rooms, args):
        result, sources = [], {}
        for state in rooms.values():
            shown = state.attributes
            info: dict[str, Any] = {"room": state.name, "state": state.state}
            if state.state != "off":
                for key, attribute in {
                    "source": "source",
                    "title": "media_title",
                    "artist": "media_artist",
                    "album": "media_album_name",
                    "station": "media_channel",
                }.items():
                    if shown.get(attribute):
                        info[key] = shown[attribute]
                if (volume := shown.get("volume_level")) is not None:
                    info["volume_percent"] = round(volume * 100)
                info["muted"] = bool(shown.get("is_volume_muted"))
                members = _names(rooms, shown.get("group_members") or [])
                if len(members) > 1:
                    info["grouped_with"] = [m for m in members if m != state.name]
            sources.update(dict.fromkeys(shown.get("source_list") or []))
            result.append(info)
        return {"rooms": result, "sources": list(sources)}


class PlaySourceTool(RoomTool):
    """Play a source in rooms."""

    name = f"{DOMAIN}__play_source"
    title = "Play a source"
    description = (
        "Plays one of the AmpliPi's sources, such as a saved station or a music "
        "service, in one or more rooms. Several rooms play it together, as a group. "
        "For a song or anything else that is not a source, search for media instead."
    )
    annotations = CONTROL

    def __init__(self, sources: list[str]) -> None:
        """Initialize with what can be chosen."""
        self.parameters = probatio.Schema(
            {
                probatio.Required("source"): probatio.In(sources),
                probatio.Optional("rooms", description=WHICH): ROOMS,
            }
        )

    async def _run(self, hass, llm_context, rooms, args):
        first, *others = self._find(hass, llm_context, rooms, args.get("rooms"))
        await self._service(
            hass, llm_context, "select_source", entity_id=first, source=args["source"]
        )
        await self._join(hass, llm_context, first, others)
        return {"playing": args["source"], "rooms": _names(rooms, [first, *others])}


class GroupTool(RoomTool):
    """Let rooms play the same."""

    name = f"{DOMAIN}__group_rooms"
    title = "Group rooms"
    description = (
        "Lets rooms play the same music together. What plays in music_from continues, "
        "and is then also heard in the other rooms."
    )
    parameters = probatio.Schema(
        {
            probatio.Required("rooms", description="Names of the rooms"): ROOMS,
            probatio.Optional(
                "music_from",
                description=(
                    "The room whose music to keep. "
                    "Leave out for the first one that plays something"
                ),
            ): cv.string,
        }
    )
    annotations = CONTROL

    async def _run(self, hass, llm_context, rooms, args):
        ids = self._find(hass, llm_context, rooms, args.get("rooms"))
        if keep := args.get("music_from"):
            leader = self._find(hass, llm_context, rooms, [keep])[0]
        else:
            leader = next((i for i in ids if rooms[i].state in PLAYING), ids[0])
        others = [i for i in ids if i != leader]
        if not others:
            raise ToolError("A group needs at least two rooms.")
        await self._join(hass, llm_context, leader, others)
        return {"grouped": _names(rooms, [leader, *others])}


class UngroupTool(RoomTool):
    """Take rooms out of their group."""

    name = f"{DOMAIN}__ungroup_rooms"
    title = "Take rooms out of a group"
    description = (
        "Takes rooms out of their group. They go silent, the other rooms play on."
    )
    parameters = probatio.Schema({probatio.Optional("rooms", description=WHICH): ROOMS})
    annotations = CONTROL

    async def _run(self, hass, llm_context, rooms, args):
        ids = self._find(hass, llm_context, rooms, args.get("rooms"))
        for entity_id in ids:
            await self._service(hass, llm_context, "unjoin", entity_id=entity_id)
        return {"ungrouped": _names(rooms, ids)}


class AnnounceTool(RoomTool):
    """Say something in rooms."""

    name = f"{DOMAIN}__announce"
    title = "Announce in rooms"
    description = (
        "Speaks a message in rooms of the AmpliPi. Music there pauses for the "
        "message and then continues."
    )
    annotations = SAY

    def __init__(self, engine: str) -> None:
        """Initialize with the voice to use."""
        self._engine = engine
        self.parameters = probatio.Schema(
            {
                probatio.Required("message", description="What to say"): cv.string,
                probatio.Optional(
                    "rooms", description=f"{WHICH}, or all_rooms for everywhere"
                ): ROOMS,
                probatio.Optional("all_rooms"): cv.boolean,
            }
        )

    async def _run(self, hass, llm_context, rooms, args):
        ids = (
            list(rooms)
            if args.get("all_rooms")
            else self._find(hass, llm_context, rooms, args.get("rooms"))
        )
        await hass.services.async_call(
            "tts",
            "speak",
            {
                "entity_id": self._engine,
                "media_player_entity_id": ids,
                "message": args["message"],
            },
            blocking=True,
            context=llm_context.context,
        )
        return {"announced_in": _names(rooms, ids)}


@callback
def async_get_tools(
    hass: HomeAssistant, llm_context: LLMContext, api_id: str
) -> LLMTools | None:
    """Return the tools when a room is exposed to the assistant."""
    if api_id != LLM_API_ASSIST or not llm_context.assistant:
        return None
    rooms = _exposed(hass, llm_context)
    if not rooms:
        return None

    tools: list[Tool] = [NowPlayingTool()]
    sources = dict.fromkeys(
        source
        for state in rooms.values()
        for source in state.attributes.get("source_list") or []
    )
    if sources:
        tools.append(PlaySourceTool(list(sources)))
    if len(rooms) > 1:
        tools += [GroupTool(), UngroupTool()]
    if engine := _speech_engine(hass):
        tools.append(AnnounceTool(engine))
    return LLMTools(
        tools=tools,
        prompt=f"The AmpliPi sound system plays music in rooms. {_choices(rooms)}",
    )


def _speech_engine(hass: HomeAssistant) -> str | None:
    if "tts" not in hass.config.components:
        return None
    from homeassistant.components.tts import (
        async_default_engine,
    )

    engine = async_default_engine(hass)
    # Old engines are no entities, and cannot be used with this action.
    return engine if engine and engine.startswith("tts.") else None
