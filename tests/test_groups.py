"""Rooms that play together, and players behind inputs."""

import pytest
from homeassistant.components.media_player import MediaPlayerEntityFeature as F
from homeassistant.core import callback
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.exceptions import ServiceValidationError

from custom_components.amplipi.const import CONF_LINKED_INPUTS

from .conftest import wait_for
from .test_media_player import KITCHEN, STUDY, attrs, call

PATIO = "media_player.patio"
PORT = "media_player.port"


async def playing(hass, amplipi, source, stream, *rooms):
    amplipi.listen(source, stream, *rooms)
    amplipi.push()
    entity = f"media_player.{rooms[0].lower()}"
    await wait_for(lambda: attrs(hass, entity).get("source") == stream)


async def test_join_keeps_volume_and_is_heard(hass, amplipi, setup):
    await playing(hass, amplipi, 1, "Radio", "Kitchen")
    amplipi.zone("Study")["vol_f"] = 0.2
    await call(hass, "join", group_members=[STUDY, KITCHEN])
    assert attrs(hass)["group_members"] == [KITCHEN, STUDY]
    assert attrs(hass, STUDY)["group_members"] == [KITCHEN, STUDY]
    study = amplipi.zone("Study")
    assert (study["source_id"], study["vol_f"], study["mute"]) == (1, 0.2, False)


async def test_joining_leaves_other_music_only_if_unheard(hass, amplipi, setup):
    await playing(hass, amplipi, 0, "Radio", "Kitchen")
    await playing(hass, amplipi, 1, "Jazz", "Study", "Patio")
    amplipi.zone("Study")["mute"] = True
    amplipi.push()
    await wait_for(lambda: attrs(hass, STUDY)["is_volume_muted"])
    await call(hass, "join", group_members=[STUDY])
    assert amplipi.zone("Study")["mute"] is True  # muted on purpose
    assert amplipi.state["sources"][1]["input"] == "stream=5"
    await call(hass, "join", group_members=[PATIO])
    assert amplipi.state["sources"][1]["input"] == ""


async def test_unjoin(hass, amplipi, setup):
    await playing(hass, amplipi, 0, "Radio", "Kitchen", "Study")
    await call(hass, "unjoin", STUDY)
    assert hass.states.get(STUDY).state == "off"
    assert hass.states.get(KITCHEN).state != "off"
    await call(hass, "unjoin")  # alone: nothing to leave, the music plays on
    assert amplipi.state["sources"][0]["input"] == "stream=4"
    assert amplipi.zone("Kitchen")["source_id"] == 0


async def test_join_before_anything_plays(hass, amplipi, setup):
    await call(hass, "join", group_members=[STUDY])
    assert attrs(hass)["group_members"] == [KITCHEN, STUDY]
    await call(hass, "select_source", source="Spotify")
    assert attrs(hass, STUDY)["source"] == "Spotify"
    assert hass.states.get(PATIO).state == "off"


async def test_only_own_rooms_can_join(hass, amplipi, setup):
    hass.states.async_set(PORT, "playing")
    with pytest.raises(ServiceValidationError, match="same AmpliPi"):
        await call(hass, "join", group_members=[STUDY, PORT])
    assert amplipi.requests == []


@pytest.fixture
async def linked(hass, amplipi, setup):
    """Link the Sonos input to a player."""
    hass.states.async_set(
        PORT,
        "playing",
        {
            "supported_features": int(
                F.PAUSE | F.NEXT_TRACK | F.VOLUME_SET | F.GROUPING
            ),
            "media_title": "Port song",
            "media_artist": "Port artist",
            "entity_picture": "/api/x",
        },
    )
    result = await hass.config_entries.options.async_init(setup.entry_id)
    assert [str(key) for key in result["data_schema"].schema] == ["Sonos", "Input 2"]
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"Sonos": PORT}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    assert setup.options == {CONF_LINKED_INPUTS: {"996": PORT}}
    await playing(hass, amplipi, 0, "Sonos", "Kitchen")


async def test_linked_input_shows_and_controls_the_player(hass, amplipi, linked):
    state = hass.states.get(KITCHEN)
    assert state.state == "playing"
    assert state.attributes["media_title"] == "Port song"
    assert state.attributes["entity_picture"]
    features = state.attributes["supported_features"]
    assert features & F.NEXT_TRACK
    assert not features & F.SEEK

    # Only the state exists here, so a listener stands in for the player.
    pressed = []

    @callback
    def pause(event):
        if event.data["service"] == "media_pause":
            pressed.append(event.data["service_data"]["entity_id"])

    hass.bus.async_listen("call_service", pause)
    await call(hass, "media_pause")
    await hass.async_block_till_done()
    assert PORT in str(pressed)
    assert amplipi.requests == []

    hass.states.async_set(PORT, "paused", {"media_title": "Next song"})
    await wait_for(lambda: hass.states.get(KITCHEN).state == "paused")
    assert attrs(hass)["media_title"] == "Next song"


async def test_linked_player_missing(hass, amplipi, linked):
    hass.states.async_set(PORT, "unavailable")
    await wait_for(lambda: hass.states.get(KITCHEN).state == "on")
    assert "media_title" not in attrs(hass)
    hass.states.async_remove(PORT)
    await hass.async_block_till_done()
    assert hass.states.get(KITCHEN).state == "on"


async def test_input_linked_to_a_room_is_ignored(hass, amplipi, setup):
    hass.config_entries.async_update_entry(
        setup, options={CONF_LINKED_INPUTS: {"996": STUDY}}
    )
    await hass.config_entries.async_reload(setup.entry_id)
    await hass.async_block_till_done()
    await playing(hass, amplipi, 0, "Sonos", "Kitchen", "Study")
    assert hass.states.get(KITCHEN).state == "on"
