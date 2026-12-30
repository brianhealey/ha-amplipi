"""The blueprint that lets rooms play along with a player on an input."""

import asyncio
import shutil
from pathlib import Path

from homeassistant.setup import async_setup_component

from .conftest import wait_for
from .test_media_player import KITCHEN, STUDY, attrs, call

BLUEPRINT = Path(__file__).parents[1] / "blueprints/automation/amplipi/play_along.yaml"
PORT = "media_player.port"
PATIO = "media_player.patio"


async def automation(hass, tmp_path, **inputs):
    hass.config.config_dir = str(tmp_path)
    target = tmp_path / "blueprints/automation/amplipi/play_along.yaml"
    target.parent.mkdir(parents=True)
    shutil.copy(BLUEPRINT, target)
    hass.states.async_set(PORT, "idle")
    config = {
        "use_blueprint": {
            "path": "amplipi/play_along.yaml",
            "input": {
                "player": PORT,
                "source": "Sonos",
                "rooms": [KITCHEN, STUDY, PATIO],
                "off_after": {"seconds": 0},
                **inputs,
            },
        }
    }
    assert await async_setup_component(hass, "automation", {"automation": config})
    await hass.async_block_till_done()
    assert len(hass.states.async_entity_ids("automation")) == 1


def state(hass, entity_id):
    return hass.states.get(entity_id).state


async def test_rooms_play_along(hass, amplipi, setup, tmp_path):
    await automation(hass, tmp_path, set_volume=True, volume=30)
    amplipi.listen(1, "Radio", "Study")
    amplipi.push()
    await wait_for(lambda: state(hass, STUDY) != "off")
    amplipi.stream("Radio")["info"]["state"] = "playing"
    amplipi.push()
    await wait_for(lambda: state(hass, STUDY) == "playing")

    hass.states.async_set(PORT, "playing")
    await wait_for(lambda: attrs(hass, PATIO).get("volume_level") == 0.3)
    await wait_for(lambda: attrs(hass, KITCHEN).get("volume_level") == 0.3)
    assert attrs(hass, KITCHEN)["source"] == attrs(hass, PATIO)["source"] == "Sonos"
    assert attrs(hass, STUDY)["source"] == "Radio"

    # Someone chooses something else in one of the rooms.
    await call(hass, "unjoin", PATIO)
    await call(hass, "select_source", PATIO, source="Jazz")
    await wait_for(lambda: attrs(hass, PATIO).get("source") == "Jazz")

    hass.states.async_set(PORT, "paused")
    await wait_for(lambda: state(hass, KITCHEN) == "off")
    assert attrs(hass, PATIO)["source"] == "Jazz"
    assert attrs(hass, STUDY)["source"] == "Radio"


async def test_restart_does_not_start_rooms(hass, amplipi, setup, tmp_path):
    await automation(hass, tmp_path)
    hass.states.async_set(PORT, "unavailable")
    await hass.async_block_till_done()
    hass.states.async_set(PORT, "playing")
    await asyncio.sleep(0.2)
    assert state(hass, KITCHEN) == "off"


async def test_rooms_go_off_after_a_restart_in_between(hass, amplipi, setup, tmp_path):
    amplipi.listen(0, "Sonos", "Kitchen", "Study")
    amplipi.listen(1, "Radio", "Patio")
    amplipi.push()
    await wait_for(lambda: state(hass, PATIO) != "off")
    await automation(hass, tmp_path)
    hass.states.async_set(PORT, "unavailable")
    await hass.async_block_till_done()
    await wait_for(lambda: state(hass, KITCHEN) == "off")
    assert state(hass, PATIO) != "off"


async def test_short_sound_leaves_no_room_on(hass, amplipi, setup, tmp_path):
    await automation(hass, tmp_path)
    change = amplipi._change

    async def slow(*args):
        await asyncio.sleep(0.1)
        return await change(*args)

    amplipi._change = slow
    hass.states.async_set(PORT, "playing")
    await asyncio.sleep(0.05)
    hass.states.async_set(PORT, "idle")
    await wait_for(lambda: len(amplipi.requests) >= 3)
    await wait_for(lambda: state(hass, KITCHEN) == "off")
    await wait_for(lambda: state(hass, PATIO) == "off")
