"""Rooms as media players."""

import pytest
from homeassistant.components.media_player import MediaPlayerEntityFeature as F
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import STATE_UNAVAILABLE
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import area_registry as ar
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er

from custom_components.amplipi import coordinator as coordinator_module

from .conftest import UID, wait_for

KITCHEN = "media_player.kitchen"
STUDY = "media_player.study"


async def call(hass, service, entity=KITCHEN, **data):
    await hass.services.async_call(
        "media_player", service, {"entity_id": entity, **data}, blocking=True
    )


def attrs(hass, entity=KITCHEN):
    return hass.states.get(entity).attributes


async def test_rooms_and_devices(hass, setup):
    players = hass.states.async_entity_ids("media_player")
    assert sorted(players) == [KITCHEN, "media_player.patio", STUDY]  # not Zone 4
    entity = er.async_get(hass).async_get(KITCHEN)
    assert entity.unique_id == f"{UID}_zone_0"
    devices = dr.async_get(hass)
    room = devices.async_get(entity.device_id)
    hub = devices.async_get(room.via_device_id)
    assert ("amplipi", UID) in hub.identifiers
    assert hub.sw_version == "0.7.0"


async def test_room_joins_an_area_that_exists(hass, amplipi, entry):
    kitchen = ar.async_get(hass).async_create("Kitchen")
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    devices, entities = dr.async_get(hass), er.async_get(hass)
    assert (
        devices.async_get(entities.async_get(KITCHEN).device_id).area_id == kitchen.id
    )
    assert [a.name for a in ar.async_get(hass).async_list_areas()] == ["Kitchen"]


async def test_nothing_deprecated_is_used(hass, setup, caplog):
    assert "will stop working" not in caplog.text


async def test_room_enabled_later_appears(hass, amplipi, setup):
    amplipi.zone("Zone 4")["disabled"] = False
    amplipi.push()
    await wait_for(lambda: hass.states.get("media_player.zone_4"))


async def test_source_list_only_has_what_works(hass, amplipi, setup):
    assert attrs(hass)["source_list"] == [
        "Sonos",
        "Input 2",
        "AirPlay",
        "Spotify",
        "Pandora",
        "Radio",
        "Jazz",
    ]
    # A sound card now uses the second jack; two streams share a name.
    amplipi.state["sources"][1]["dac_on_rca"] = True
    amplipi.stream("Jazz")["name"] = "Radio"
    amplipi.push()
    await wait_for(lambda: "Radio (2)" in attrs(hass)["source_list"])
    assert "Input 2" not in attrs(hass)["source_list"]


async def test_volume_and_mute(hass, amplipi, setup):
    amplipi.listen(0, "Radio", "Kitchen")
    amplipi.push()
    await wait_for(lambda: attrs(hass).get("source") == "Radio")
    await call(hass, "volume_set", volume_level=0.3)
    assert attrs(hass)["volume_level"] == 0.3
    await call(hass, "volume_up")
    assert amplipi.zone("Kitchen")["vol_f"] == pytest.approx(0.33)
    await call(hass, "volume_mute", is_volume_muted=True)
    assert attrs(hass)["is_volume_muted"] is True
    assert amplipi.zone("Study")["mute"] is True


async def test_select_source_from_off(hass, amplipi, setup):
    assert hass.states.get(KITCHEN).state == "off"
    await call(hass, "select_source", source="Spotify")
    state = hass.states.get(KITCHEN)
    assert state.state == "playing"
    assert state.attributes["source"] == "Spotify"
    assert state.attributes["media_title"] == "Song"
    assert state.attributes["media_artist"] == "Artist"
    assert state.attributes["is_volume_muted"] is False
    assert amplipi.zone("Kitchen")["vol_f"] == 0.5  # never changed
    assert state.attributes["supported_features"] & F.NEXT_TRACK


async def test_second_room_joins_the_same_stream(hass, amplipi, setup):
    await call(hass, "select_source", source="Spotify")
    await call(hass, "select_source", STUDY, source="Spotify")
    assert amplipi.zone("Study")["source_id"] == amplipi.zone("Kitchen")["source_id"]


async def test_analog_input_uses_its_own_source(hass, amplipi, setup):
    await call(hass, "select_source", source="Input 2")
    assert amplipi.zone("Kitchen")["source_id"] == 1
    assert hass.states.get(KITCHEN).state == "on"


async def test_changing_a_room_changes_its_group(hass, amplipi, setup):
    amplipi.listen(2, "Radio", "Kitchen", "Study")
    amplipi.zone("Study")["mute"] = True
    amplipi.push()
    await wait_for(lambda: attrs(hass, STUDY).get("source") == "Radio")
    await call(hass, "select_source", source="Spotify")
    assert attrs(hass, STUDY)["source"] == "Spotify"
    assert attrs(hass, STUDY)["is_volume_muted"] is True  # muted on purpose
    assert amplipi.state["sources"][2]["input"] == "stream=2"


async def test_other_music_is_not_disturbed(hass, amplipi, setup):
    amplipi.listen(0, "Radio", "Study")
    amplipi.push()
    await wait_for(lambda: attrs(hass, STUDY).get("source") == "Radio")
    await call(hass, "select_source", source="Spotify")
    assert attrs(hass, STUDY)["source"] == "Radio"
    assert amplipi.zone("Kitchen")["source_id"] != 0


async def test_idle_rooms_do_not_start_playing(hass, amplipi, setup):
    """Rooms resting on the same silent source must stay silent."""
    for source in amplipi.state["sources"][1:]:
        source["has_dac"] = False
    amplipi.listen(0, None, "Kitchen", "Study")
    amplipi.push()
    await wait_for(lambda: hass.states.get(STUDY).state == "idle")
    await call(hass, "select_source", source="Spotify")
    assert hass.states.get(KITCHEN).state == "playing"
    assert hass.states.get(STUDY).state == "off"


async def test_no_free_source_changes_nothing(hass, amplipi, setup):
    for source in amplipi.state["sources"][1:]:
        source["has_dac"] = False
    amplipi.listen(0, "Radio", "Study")
    amplipi.stream("Radio")["info"]["state"] = "playing"
    amplipi.push()
    await wait_for(lambda: attrs(hass, STUDY).get("source") == "Radio")
    with pytest.raises(ServiceValidationError, match="Study") as err:
        await call(hass, "select_source", source="Spotify")
    assert err.value.translation_key == "no_free_source"
    assert amplipi.requests == []


async def test_broken_and_unknown_sources(hass, amplipi, setup):
    with pytest.raises(ServiceValidationError, match="No login saved"):
        await call(hass, "select_source", source="Pandora")
    with pytest.raises(ServiceValidationError):
        await call(hass, "select_source", source="Nonsense")
    assert amplipi.requests == []


async def test_turn_off_stops_music_only_for_the_last_room(hass, amplipi, setup):
    amplipi.listen(0, "Radio", "Kitchen", "Study")
    amplipi.push()
    await wait_for(lambda: attrs(hass, STUDY).get("source") == "Radio")
    await call(hass, "turn_off")
    assert hass.states.get(KITCHEN).state == "off"
    assert amplipi.state["sources"][0]["input"] == "stream=4"
    await call(hass, "turn_off", STUDY)
    assert amplipi.state["sources"][0]["input"] == ""


async def test_turn_on_is_silent_and_keeps_volume(hass, amplipi, setup):
    amplipi.listen(0, "Radio", "Study")
    amplipi.push()
    await wait_for(lambda: attrs(hass, STUDY).get("source") == "Radio")
    await call(hass, "turn_on")
    assert hass.states.get(KITCHEN).state == "idle"
    assert amplipi.zone("Kitchen")["vol_f"] == 0.5


async def test_buttons(hass, amplipi, setup):
    amplipi.listen(0, "Spotify", "Kitchen")
    amplipi.push()
    await wait_for(lambda: hass.states.get(KITCHEN).state == "playing")
    await call(hass, "media_next_track")
    await call(hass, "media_pause")
    assert [r[1] for r in amplipi.requests] == [
        "/api/streams/2/next",
        "/api/streams/2/pause",
    ]


async def test_refused_command_is_explained(hass, amplipi, setup):
    amplipi.fail = "hardware failure"
    with pytest.raises(HomeAssistantError, match="hardware failure"):
        await call(hass, "volume_set", volume_level=0.2)


async def test_unreachable_then_back_without_a_restart(
    hass, amplipi, setup, monkeypatch
):
    monkeypatch.setattr(coordinator_module, "RECONNECT_MIN", 0.02)
    amplipi.listen(0, "Radio", "Kitchen")
    amplipi.push()
    await wait_for(lambda: attrs(hass).get("source") == "Radio")
    amplipi.fail = "rebooting"
    amplipi.drop_feeds()
    await wait_for(lambda: hass.states.get(KITCHEN).state == STATE_UNAVAILABLE)
    amplipi.fail = None
    amplipi.zone("Kitchen")["vol_f"] = 0.1
    await wait_for(lambda: attrs(hass).get("volume_level") == 0.1, timeout=8)
    await wait_for(lambda: amplipi.feeds)


async def test_unload(hass, amplipi, setup):
    assert await hass.config_entries.async_unload(setup.entry_id)
    assert setup.state is ConfigEntryState.NOT_LOADED


async def test_not_ready_when_unreachable(hass, amplipi, entry):
    amplipi.fail = "starting"
    assert not await hass.config_entries.async_setup(entry.entry_id)
    assert entry.state is ConfigEntryState.SETUP_RETRY


async def listen_spotify(hass, amplipi):
    amplipi.listen(0, "Spotify", "Kitchen")
    amplipi.push()
    await wait_for(lambda: hass.states.get(KITCHEN).state == "playing")


async def test_position_shuffle_and_repeat(hass, amplipi, setup):
    await listen_spotify(hass, amplipi)
    a = attrs(hass)
    assert (a["media_duration"], a["media_position"]) == (200, 10.5)
    assert a["media_position_updated_at"].isoformat().startswith("2026-12-30T01:23:00")
    assert (a["shuffle"], a["repeat"]) == (True, "all")
    await call(hass, "media_seek", seek_position=42)
    await call(hass, "shuffle_set", shuffle=False)
    await call(hass, "repeat_set", repeat="one")
    assert [r[1].rsplit("/", 1)[1] for r in amplipi.requests] == [
        "seek=42.0",
        "shuffle=off",
        "repeat=one",
    ]


async def test_buttons_follow_the_source(hass, amplipi, setup):
    await listen_spotify(hass, amplipi)
    assert attrs(hass)["supported_features"] & F.SEEK
    amplipi.stream("Radio")["info"] = {
        "state": "playing",
        "station": "Radio",
        "supported_cmds": ["play", "stop"],
    }
    await call(hass, "select_source", source="Radio")
    features = attrs(hass)["supported_features"]
    assert features & F.STOP
    assert not features & (F.SEEK | F.PAUSE | F.NEXT_TRACK | F.SHUFFLE_SET)
    assert attrs(hass)["media_title"] == "Radio"  # until a song is known


async def test_artwork_changes_with_the_song(hass, amplipi, setup, hass_client_no_auth):
    await listen_spotify(hass, amplipi)
    client = await hass_client_no_auth()
    first = attrs(hass)["entity_picture"]
    response = await client.get(first)
    assert (response.status, await response.read()) == (200, b"picture")

    amplipi.stream("Spotify")["info"]["art_id"] = "bbb"
    amplipi.push()
    await wait_for(lambda: attrs(hass)["entity_picture"] != first)

    amplipi.art = None  # disappeared: an error, not a crash
    response = await client.get(attrs(hass)["entity_picture"])
    assert response.status >= 400

    amplipi.stream("Spotify")["info"].pop("art_id")
    amplipi.push()
    await wait_for(lambda: "entity_picture" not in attrs(hass))
