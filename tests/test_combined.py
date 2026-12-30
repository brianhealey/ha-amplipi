"""Several zones that are one room."""

import pytest
from homeassistant.config_entries import SOURCE_USER
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er

from custom_components.amplipi.config_flow import _shared_name
from custom_components.amplipi.const import SUBENTRY_ROOM

from .conftest import UID, wait_for
from .test_media_player import KITCHEN, attrs, call

LIVING = "media_player.living_room"
FRONT = "media_player.living_room_front"
BACK = "media_player.living_room_back"


@pytest.fixture
async def living(hass, amplipi, entry):
    """Set up two living room zones and combine them as a person would."""
    amplipi.zone("Study").update(name="Living Room Front", vol_f=0.6)
    amplipi.zone("Patio").update(name="Living Room Back", vol_f=0.4)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert hass.states.get(FRONT)
    form = await add_room(hass, entry)
    suggested = {
        str(key): (key.description or {}).get("suggested_value")
        for key in form["data_schema"].schema
    }
    assert suggested == {"zones": ["1", "2"], "name": None}
    result = await answer(hass, form, zones=["1"])
    assert result["errors"] == {"zones": "choose_two"}
    result = await answer(hass, form, zones=["1", "2"])
    assert result["type"] is FlowResultType.CREATE_ENTRY
    amplipi.requests.clear()
    return entry


async def add_room(hass, entry):
    return await hass.config_entries.subentries.async_init(
        (entry.entry_id, SUBENTRY_ROOM), context={"source": SOURCE_USER}
    )


async def answer(hass, form, **data):
    result = await hass.config_entries.subentries.async_configure(form["flow_id"], data)
    await hass.async_block_till_done()
    return result


def the_room(entry):
    return next(iter(entry.subentries.values()))


async def test_one_player_replaces_the_zones(hass, amplipi, living):
    players = hass.states.async_entity_ids("media_player")
    assert sorted(players) == [KITCHEN, LIVING]
    registry = er.async_get(hass)
    assert registry.async_get(LIVING).unique_id == (
        f"{UID}_room_{the_room(living).subentry_id}"
    )
    assert registry.async_get(FRONT) is None
    assert registry.async_get(BACK) is None
    names = {
        d.name
        for d in dr.async_entries_for_config_entry(dr.async_get(hass), living.entry_id)
    }
    assert names == {"AmpliPi", "Kitchen", "Living Room"}


async def test_everything_applies_to_all_zones(hass, amplipi, living):
    await call(hass, "select_source", LIVING, source="Spotify")
    front, back = amplipi.zone("Living Room Front"), amplipi.zone("Living Room Back")
    assert front["source_id"] == back["source_id"] >= 0
    assert not front["mute"]
    assert not back["mute"]
    assert hass.states.get(LIVING).state == "playing"
    await call(hass, "join", LIVING, group_members=[KITCHEN])
    assert attrs(hass, LIVING)["group_members"] == [KITCHEN, LIVING]
    await call(hass, "turn_off", LIVING)
    assert (front["source_id"], back["source_id"]) == (-1, -1)
    assert hass.states.get(KITCHEN).state == "playing"


async def test_volume_keeps_the_balance(hass, amplipi, living):
    front, back = amplipi.zone("Living Room Front"), amplipi.zone("Living Room Back")
    await call(hass, "select_source", LIVING, source="Spotify")
    assert attrs(hass, LIVING)["volume_level"] == pytest.approx(0.5)
    for level, expected in [
        (0.3, (0.4, 0.2)),
        (0, (0, 0)),  # silent means both
        (0.5, (0.6, 0.4)),  # and the balance is not lost
        (1, (1, 0.9)),
    ]:
        await call(hass, "volume_set", LIVING, volume_level=level)
        assert (front["vol_f"], back["vol_f"]) == pytest.approx(expected)


async def test_zone_left_out_elsewhere_is_taken_along(hass, amplipi, living):
    amplipi.listen(0, "Spotify", "Living Room Front")
    amplipi.push()
    await wait_for(lambda: hass.states.get(LIVING).state == "playing")
    await call(hass, "select_source", LIVING, source="Spotify")
    assert amplipi.zone("Living Room Back")["source_id"] == 0


async def test_deleting_the_room_brings_the_zones_back(hass, amplipi, living):
    hass.config_entries.async_remove_subentry(living, the_room(living).subentry_id)
    await hass.async_block_till_done()
    players = hass.states.async_entity_ids("media_player")
    assert sorted(players) == [KITCHEN, BACK, FRONT]
    assert er.async_get(hass).async_get(LIVING) is None


async def test_editing_keeps_the_player(hass, amplipi, living):
    amplipi.zone("Zone 4")["disabled"] = False
    amplipi.push()
    await wait_for(lambda: hass.states.get("media_player.zone_4"))
    form = await living.start_subentry_reconfigure_flow(
        hass, the_room(living).subentry_id
    )
    result = await answer(hass, form, zones=["1", "2", "3"], name="Lounge")
    assert result["reason"] == "reconfigure_successful"
    players = hass.states.async_entity_ids("media_player")
    assert sorted(players) == [KITCHEN, LIVING]  # same player, so nothing breaks
    assert hass.states.get(LIVING).name == "Lounge"
    await call(hass, "volume_mute", LIVING, is_volume_muted=True)
    assert amplipi.requests[-1][2]["zones"] == [1, 2, 3]


async def test_no_zones_left(hass, amplipi, living):
    result = await add_room(hass, living)
    assert result["reason"] == "not_enough_zones"  # only the kitchen


def test_shared_name():
    assert _shared_name(["Living Room Front", "living room Back"]) == "Living Room"
    assert _shared_name(["Den", "Bar"]) == ""
