"""Tools for AI agents."""

import probatio
import pytest
from homeassistant.components.homeassistant.exposed_entities import async_expose_entity
from homeassistant.core import Context
from homeassistant.helpers import area_registry as ar
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import llm
from homeassistant.setup import async_setup_component
from pytest_homeassistant.common import async_mock_service

from custom_components.amplipi.llm import async_get_tools

from .conftest import wait_for
from .test_media_player import KITCHEN, STUDY, attrs

PATIO = "media_player.patio"


def context(device_id=None):
    return llm.LLMContext(
        platform="test",
        context=Context(),
        language="en",
        assistant="conversation",
        device_id=device_id,
    )


@pytest.fixture
async def exposed(hass, amplipi, entry):
    """Set up with the patio hidden from the assistant."""
    assert await async_setup_component(hass, "homeassistant", {})
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    for entity_id in (KITCHEN, STUDY, PATIO):
        async_expose_entity(hass, "conversation", entity_id, entity_id != PATIO)


async def use(hass, name, device_id=None, **args):
    ctx = context(device_id)
    tools = async_get_tools(hass, ctx, llm.LLM_API_ASSIST).tools
    tool = next(t for t in tools if t.name == f"amplipi__{name}")
    assert tool.integration == "amplipi"
    call = llm.ToolInput(tool_name=tool.name, tool_args=args)
    result = await tool.async_call(hass, call, ctx)
    await hass.async_block_till_done()
    return result


async def test_only_exposed_rooms(hass, exposed, amplipi):
    offered = async_get_tools(hass, context(), llm.LLM_API_ASSIST)
    assert "Patio" not in offered.prompt
    assert async_get_tools(hass, context(), "other") is None
    result = await use(hass, "now_playing")
    assert [r["room"] for r in result.data["rooms"]] == ["Kitchen", "Study"]
    result = await use(hass, "play_source", source="Radio", rooms=["Patio"])
    assert result.error
    assert result.data["error"] == (
        "There is no room called Patio. Rooms: Kitchen, Study."
    )
    assert amplipi.requests == []


async def test_nothing_offered_when_no_room_is_exposed(hass, exposed):
    for entity_id in (KITCHEN, STUDY):
        async_expose_entity(hass, "conversation", entity_id, False)
    assert async_get_tools(hass, context(), llm.LLM_API_ASSIST) is None


async def test_play_in_rooms_then_split(hass, exposed, amplipi):
    result = await use(hass, "play_source", source="Radio", rooms=["kitchen ", "STUDY"])
    assert result.data == {"playing": "Radio", "rooms": ["Kitchen", "Study"]}
    await wait_for(lambda: len(attrs(hass)["group_members"]) == 2)
    rooms = (await use(hass, "now_playing")).data["rooms"]
    assert rooms[0]["grouped_with"] == ["Study"]
    await use(hass, "ungroup_rooms", rooms=["Study"])
    assert hass.states.get(STUDY).state == "off"
    assert hass.states.get(KITCHEN).state != "off"


async def test_group_keeps_what_plays(hass, exposed, amplipi):
    amplipi.listen(0, "Spotify", "Study")
    amplipi.push()
    await wait_for(lambda: hass.states.get(STUDY).state == "playing")
    # A blank argument counts as left out.
    await use(hass, "group_rooms", rooms=["Kitchen", "Study"], music_from="")
    assert attrs(hass)["source"] == "Spotify"
    assert (await use(hass, "group_rooms", rooms=["Kitchen"])).error


async def test_the_room_the_user_is_in(hass, exposed, entry):
    assert (await use(hass, "play_source", source="Radio")).error
    area = ar.async_get(hass).async_create("Den")
    devices = dr.async_get(hass)
    study = er.async_get(hass).async_get(STUDY)
    devices.async_update_device(study.device_id, area_id=area.id)
    speaker = devices.async_get_or_create(
        config_entry_id=entry.entry_id, identifiers={("test", "satellite")}
    )
    devices.async_update_device(speaker.id, area_id=area.id)
    result = await use(hass, "play_source", speaker.id, source="Radio")
    assert result.data["rooms"] == ["Study"]
    result = await use(hass, "play_source", source="Radio", rooms=["den"])
    assert result.data["rooms"] == ["Study"]


async def test_announce(hass, exposed, monkeypatch):
    monkeypatch.setattr(
        "custom_components.amplipi.llm._speech_engine", lambda hass: "tts.voice"
    )
    spoken = async_mock_service(hass, "tts", "speak")
    await use(hass, "announce", message="Dinner", all_rooms=True)
    assert spoken[0].data == {
        "entity_id": "tts.voice",
        "media_player_entity_id": [KITCHEN, STUDY],
        "message": "Dinner",
    }


async def test_schemas_can_be_sent_to_a_model(hass, exposed):
    for tool in async_get_tools(hass, context(), llm.LLM_API_ASSIST).tools:
        schema = probatio.to_openapi(
            tool.parameters,
            custom_serializer=llm.selector_serializer,
            openapi_version="3.1.0",
        )
        assert schema["type"] == "object"
