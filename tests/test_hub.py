"""What belongs to the AmpliPi as a whole."""

import json

from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import issue_registry as ir

from custom_components.amplipi.diagnostics import async_get_config_entry_diagnostics

from .conftest import UID, wait_for
from .test_media_player import KITCHEN

EQ = {"enabled": True, "preamp_db": -3, "bands": [{"type": "lowshelf"}]}


def state(hass, entity_id):
    found = hass.states.get(entity_id)
    return found and found.state


async def test_health(hass, amplipi, setup):
    assert state(hass, "sensor.amplipi_amplifier_temperature") == "45.5"
    assert state(hass, "sensor.amplipi_power_supply_temperature") == "50"
    assert state(hass, "sensor.amplipi_processor_temperature") is None  # disabled
    assert state(hass, "binary_sensor.amplipi_fans") == "on"
    assert state(hass, "binary_sensor.amplipi_fan_problem") == "off"
    assert state(hass, "binary_sensor.amplipi_low_voltage") == "off"


async def test_air_in_the_case(hass, amplipi, setup):
    temperature = "sensor.amplipi_case_temperature"
    assert state(hass, temperature) is None
    amplipi.hardware["case"] = {
        "level": "normal",
        "temperature_c": 31.4,
        "humidity_percent": 38.2,
        "pressure_hpa": 980.5,
    }
    await setup.runtime_data.health.async_refresh()
    await hass.async_block_till_done()
    assert state(hass, temperature) == "31.4"
    assert state(hass, "sensor.amplipi_case_humidity") == "38.2"
    assert state(hass, "sensor.amplipi_case_air_pressure") == "980.5"
    assert state(hass, "binary_sensor.amplipi_too_hot") == "off"
    amplipi.hardware["case"] = {"level": "hot", "temperature_c": 61}
    await setup.runtime_data.health.async_refresh()
    await hass.async_block_till_done()
    assert state(hass, "binary_sensor.amplipi_too_hot") == "on"
    assert state(hass, "sensor.amplipi_case_humidity") == "unknown"


async def test_fans_without_power(hass, amplipi, setup):
    amplipi.hardware["units"][0]["power"] = {"en_12v": False, "pg_12v": False}
    await setup.runtime_data.health.async_refresh()
    await hass.async_block_till_done()
    assert state(hass, "binary_sensor.amplipi_fan_problem") == "on"
    assert state(hass, "binary_sensor.amplipi_fans") == "off"


async def test_music_works_without_health(hass, amplipi, entry):
    amplipi.hardware = []
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert state(hass, KITCHEN) == "off"
    assert state(hass, "sensor.amplipi_amplifier_temperature") is None


async def test_source_problem(hass, amplipi, setup):
    problem = hass.states.get("binary_sensor.amplipi_source_problem")
    assert problem.state == "on"
    assert problem.attributes["problems"] == {"Pandora": "No login saved"}
    amplipi.stream("Pandora")["info"] = {"state": "stopped"}
    amplipi.push()
    await wait_for(lambda: state(hass, problem.entity_id) == "off")


async def test_equalizer(hass, amplipi, setup):
    switch = "switch.amplipi_equalizer"
    assert state(hass, switch) is None
    amplipi.state["info"]["eq_available"] = True
    amplipi.state["sources"][0]["eq"] = dict(EQ)
    amplipi.push()
    await wait_for(lambda: state(hass, switch) == "on")
    await hass.services.async_call(
        "switch", "turn_off", {"entity_id": switch}, blocking=True
    )
    assert amplipi.requests == [
        ("PATCH", "/api/sources/0", {"eq": {**EQ, "enabled": False}})
    ]
    assert state(hass, switch) == "off"


async def test_presets_come_and_go(hass, amplipi, setup):
    amplipi.state["presets"] = [{"id": 7, "name": "Dinner"}]
    amplipi.push()
    await wait_for(lambda: state(hass, "button.amplipi_dinner"))
    await hass.services.async_call(
        "button", "press", {"entity_id": "button.amplipi_dinner"}, blocking=True
    )
    assert amplipi.requests[0][:2] == ("POST", "/api/presets/7/load")
    amplipi.state["presets"] = []
    amplipi.push()
    registry = er.async_get(hass)
    await wait_for(lambda: registry.async_get("button.amplipi_dinner") is None)


async def test_diagnostics_hold_nothing_private(hass, amplipi, setup):
    amplipi.stream("Radio")["config"] = {"password": "hunter2"}
    amplipi.push()
    await hass.async_block_till_done()
    text = json.dumps(
        await async_get_config_entry_diagnostics(hass, setup), default=str
    )
    assert "Kitchen" in text
    for private in (UID, "hunter2", amplipi.host):
        assert private not in text


async def test_old_software_is_reported_until_updated(hass, amplipi, entry):
    amplipi.state["info"]["version"] = "0.6.0-go"
    assert await hass.config_entries.async_setup(entry.entry_id)
    issues = ir.async_get(hass)
    assert issues.async_get_issue("amplipi", f"old_version_{UID}")
    amplipi.state["info"]["version"] = "0.7.0-go"
    assert await hass.config_entries.async_reload(entry.entry_id)
    assert issues.async_get_issue("amplipi", f"old_version_{UID}") is None
