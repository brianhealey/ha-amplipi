"""Announcements and playing media."""

from copy import deepcopy

import pytest
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError

from .conftest import wait_for
from .test_media_player import KITCHEN, STUDY, attrs, call

URL = "http://media.example/a%20song.mp3?x=1&y=2"


async def announce(hass, entity=KITCHEN, media=URL, **extra):
    data = {"media_content_id": media, "media_content_type": "music", "announce": True}
    if extra:
        data["extra"] = extra
    await call(hass, "play_media", entity, **data)


async def test_rooms_hear_one_announcement_together(hass, amplipi, setup):
    await announce(hass, [KITCHEN, STUDY])
    assert amplipi.requests == [
        (
            "POST",
            "/api/announce",
            {"media": URL, "zones": [0, 1], "wait": False, "keep_volume": True},
        )
    ]


async def test_announcements_in_turn(hass, amplipi, setup):
    await announce(hass)
    await announce(hass, volume=35)
    await announce(hass, volume=0)
    assert [r[2].get("vol_f") for r in amplipi.requests] == [None, 0.35, 0]


@pytest.mark.parametrize("volume", [101, -1, "loud"])
async def test_announcement_volume_is_checked(hass, amplipi, setup, volume):
    with pytest.raises(ServiceValidationError, match="percentage"):
        await announce(hass, volume=volume)
    assert amplipi.requests == []


async def test_refused_announcement_tells_every_room(hass, amplipi, setup):
    amplipi.fail = "it is not audio"
    with pytest.raises(HomeAssistantError, match="it is not audio"):
        await announce(hass, [KITCHEN, STUDY])
    assert len(amplipi.requests) == 1


async def test_rooms_do_not_flicker_during_an_announcement(hass, amplipi, setup):
    amplipi.listen(0, "Spotify", "Kitchen")
    amplipi.push()
    await wait_for(lambda: hass.states.get(KITCHEN).state == "playing")
    kitchen, study = deepcopy(hass.states.get(KITCHEN)), hass.states.get(STUDY)
    changes = []
    hass.bus.async_listen("state_changed", lambda event: changes.append(event))

    before = deepcopy(amplipi.state)
    amplipi.state["streams"].append(
        {"id": 2000, "name": "Announcement", "type": "file_player", "info": {}}
    )
    amplipi.state["sources"][0]["input"] = "stream=2000"
    zones = []
    for name in ("Kitchen", "Study"):
        zone = amplipi.zone(name)
        was = {k: zone[k] for k in ("source_id", "mute", "vol")}
        now = {"source_id": 0, "mute": False, "vol": -20}
        zone.update(now, vol_f=0.75)
        zones.append({"id": zone["id"], "before": was, "during": now})
    amplipi.state["announcement"] = {"stream_id": 2000, "input": "stream=2"}
    amplipi.state["announcement"]["zones"] = zones
    amplipi.push()
    # Something else that changes shows that the state above has arrived.
    amplipi.zone("Patio")["vol_f"] = 0.9
    amplipi.zone("Patio")["source_id"] = 1
    amplipi.push()
    await wait_for(lambda: hass.states.get("media_player.patio").state != "off")
    assert hass.states.get(KITCHEN).attributes == kitchen.attributes
    assert hass.states.get(STUDY) == study

    amplipi.zone("Kitchen").update(vol=-8, vol_f=0.9)  # turned up meanwhile
    amplipi.push()
    await wait_for(lambda: attrs(hass)["volume_level"] == 0.9)
    assert attrs(hass)["source"] == "Spotify"

    amplipi.state = before
    amplipi.push()
    await hass.async_block_till_done()
    assert "Announcement" not in str(changes)


async def play(hass, media, kind="music", **extra):
    await call(
        hass,
        "play_media",
        media_content_id=media,
        media_content_type=kind,
        extra=extra,
    )


async def test_play_an_address(hass, amplipi, setup):
    await play(hass, URL)
    created = amplipi.requests[0][2]
    assert created == {
        "name": "a song",
        "type": "file_player",
        "config": {"path": URL, "temporary": True},
    }
    assert hass.states.get(KITCHEN).state == "playing"
    assert "a song" not in attrs(hass)["source_list"]


async def test_play_a_station(hass, amplipi, setup):
    await play(hass, "http://radio.example/live", "channel", title="Example FM")
    created = amplipi.requests[0][2]
    assert (created["name"], created["type"]) == ("Example FM", "internet_radio")


async def test_play_a_source_by_name(hass, amplipi, setup):
    await play(hass, "Radio")
    assert attrs(hass)["source"] == "Radio"
    assert len([s for s in amplipi.state["streams"] if s["id"] >= 1996]) == 0


async def test_play_nonsense(hass, amplipi, setup):
    with pytest.raises(ServiceValidationError, match="cannot be played"):
        await play(hass, "no such thing")
    assert amplipi.requests == []


async def test_nothing_left_behind_when_all_paths_are_busy(hass, amplipi, setup):
    for source in amplipi.state["sources"]:
        source["has_dac"] = source["id"] == 0
    amplipi.listen(0, "Spotify", "Study")
    amplipi.push()
    await wait_for(lambda: hass.states.get(STUDY).state == "playing")
    with pytest.raises(ServiceValidationError, match="Study"):
        await play(hass, URL)
    assert not any(s["name"] == "a song" for s in amplipi.state["streams"])
