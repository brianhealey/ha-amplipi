"""Things that go wrong in a real house."""

import asyncio

import pytest
from homeassistant.exceptions import HomeAssistantError

from custom_components.amplipi.diagnostics import async_get_config_entry_diagnostics

from .conftest import wait_for
from .test_combined import LIVING, living  # noqa: F401
from .test_llm import exposed, use  # noqa: F401
from .test_media_player import KITCHEN, STUDY, attrs, call
from .test_play_media import URL


async def play(hass, entity, media, kind="music", **extra):
    data = {"media_content_id": media, "media_content_type": kind}
    await call(
        hass, "play_media", entity, **data, **({"extra": extra} if extra else {})
    )


def heard(amplipi, room):
    """Return the name of what a room is connected to."""
    source = amplipi.state["sources"][amplipi.zone(room)["source_id"]]["input"]
    ids = {f"stream={s['id']}": s["name"] for s in amplipi.state["streams"]}
    return ids.get(source)


async def one_dac(hass, amplipi):
    amplipi.one_dac()
    await wait_for(
        lambda: (
            not hass.config_entries.async_entries("amplipi")[0]
            .runtime_data.data.sources[1]
            .has_dac
        )
    )


async def test_station_whose_id_was_used_again(hass, amplipi, setup):
    await play(hass, KITCHEN, "http://r/jazz", "channel", title="JazzFM")
    await call(hass, "turn_off", KITCHEN)
    await play(hass, KITCHEN, "http://r/rock", "channel", title="RockFM")
    await play(hass, KITCHEN, "http://r/jazz", "channel", title="JazzFM")
    assert heard(amplipi, "Kitchen") == "JazzFM"


async def test_choosing_a_stopped_source_plays_it(hass, amplipi, setup):
    amplipi.stream("Radio")["info"]["supported_cmds"] = ["play", "stop"]
    amplipi.listen(1, "Radio", "Kitchen")
    amplipi.push()
    await wait_for(lambda: hass.states.get(KITCHEN).state == "idle")
    await call(hass, "select_source", KITCHEN, source="Radio")
    assert amplipi.requests == [("POST", "/api/streams/4/play", None)]
    # So does joining it from another room.
    await call(hass, "select_source", STUDY, source="Radio")
    assert amplipi.requests[-1][1] == "/api/streams/4/play"
    amplipi.stream("Radio")["info"]["state"] = "playing"
    amplipi.push()
    await wait_for(lambda: hass.states.get(KITCHEN).state == "playing")
    amplipi.requests.clear()
    await call(hass, "select_source", KITCHEN, source="Radio")
    assert amplipi.requests == []


@pytest.mark.parametrize("dacs", [1, 4])
async def test_a_file_in_two_rooms_is_one_stream(hass, amplipi, setup, dacs):
    if dacs == 1:
        await one_dac(hass, amplipi)
    await play(hass, [KITCHEN, STUDY], URL)
    assert heard(amplipi, "Kitchen") == heard(amplipi, "Study") == "a song"
    assert sum(r[1] == "/api/stream" for r in amplipi.requests) == 1
    assert attrs(hass)["group_members"] == [KITCHEN, STUDY]


async def test_source_for_two_rooms_when_one_holds_the_only_path(hass, amplipi, setup):
    amplipi.listen(0, "AirPlay", "Study")
    amplipi.stream("AirPlay")["info"]["state"] = "playing"
    await one_dac(hass, amplipi)
    await call(hass, "select_source", [KITCHEN, STUDY], source="Spotify")
    assert heard(amplipi, "Kitchen") == heard(amplipi, "Study") == "Spotify"


async def test_assistant_plays_where_one_room_holds_the_only_path(
    hass,
    exposed,  # noqa: F811
    amplipi,
):
    amplipi.listen(0, "AirPlay", "Study")
    amplipi.stream("AirPlay")["info"]["state"] = "playing"
    await one_dac(hass, amplipi)
    await use(hass, "play_source", source="Spotify", rooms=["Kitchen", "Study"])
    assert heard(amplipi, "Kitchen") == heard(amplipi, "Study") == "Spotify"


async def test_silent_stream_does_not_block_the_only_path(hass, amplipi, setup):
    await one_dac(hass, amplipi)
    amplipi.listen(0, "Radio", "Kitchen")
    amplipi.stream("Radio")["info"]["state"] = "paused"
    amplipi.push()
    await wait_for(lambda: hass.states.get(KITCHEN).state == "paused")
    with pytest.raises(HomeAssistantError):
        await call(hass, "select_source", STUDY, source="Spotify")
    amplipi.stream("Radio")["info"]["state"] = "stopped"
    amplipi.push()
    await wait_for(lambda: hass.states.get(KITCHEN).state == "idle")
    await call(hass, "select_source", STUDY, source="Spotify")
    assert heard(amplipi, "Study") == "Spotify"
    assert hass.states.get(KITCHEN).state == "off"


async def test_slider_keeps_the_balance(hass, amplipi, living):  # noqa: F811
    front, back = amplipi.zone("Living Room Front"), amplipi.zone("Living Room Back")
    await call(hass, "select_source", LIVING, source="Spotify")
    change, delays = amplipi._change, iter([0.05, 0.01, 0.03, 0.02] * 20)

    async def slow(request, body, do):
        await asyncio.sleep(next(delays))

        def rounded():
            do()
            for zone in (front, back):  # whole decibels
                zone["vol_f"] = round(zone["vol_f"] * 80) / 80

        return await change(request, body, rounded)

    amplipi._change = slow
    levels = [0.45, 0.4, 0.35, 0.3, 0.27, 0.31, 0.36, 0.41, 0.44, 0.5] * 2
    tasks = []
    for level in levels:
        coming = call(hass, "volume_set", LIVING, volume_level=level)
        tasks.append(hass.async_create_task(coming))
        await asyncio.sleep(0.02)
    await asyncio.gather(*tasks)
    assert front["vol_f"] - back["vol_f"] == pytest.approx(0.2, abs=0.013)
    assert attrs(hass, LIVING)["volume_level"] == pytest.approx(0.5, abs=0.01)

    # Someone changes it on the AmpliPi's own page.
    front["vol_f"], back["vol_f"] = 0.5, 0.5
    amplipi.push()
    coordinator = living.runtime_data
    await wait_for(lambda: coordinator.data.zones[1].volume == 0.5)
    await call(hass, "volume_set", LIVING, volume_level=0.3)
    assert front["vol_f"] == back["vol_f"]


async def test_older_state_is_ignored(hass, amplipi, setup):
    coordinator = setup.runtime_data
    amplipi.state["revision"] = 10
    amplipi.zone("Kitchen")["vol_f"] = 0.7
    amplipi.push()
    await wait_for(lambda: coordinator.data.rooms[0].volume == 0.7)
    amplipi.state["revision"] = 9
    amplipi.zone("Kitchen")["vol_f"] = 0.2
    amplipi.push()
    await coordinator.async_refresh()
    await asyncio.sleep(0.05)
    assert coordinator.data.rooms[0].volume == 0.7
    # A new connection may be to an AmpliPi that was reset.
    amplipi.drop_feeds()
    await wait_for(lambda: coordinator.data.rooms[0].volume == 0.2)


async def test_long_title(hass, amplipi, setup):
    await play(hass, KITCHEN, URL, title="é" * 100)
    assert len(amplipi.requests[0][2]["name"].encode()) <= 128


async def test_diagnostics_hide_artwork_addresses(hass, amplipi, setup):
    amplipi.stream("Spotify")["info"]["img_url"] = "http://x/cover?token=SECRET"
    amplipi.push()
    await wait_for(lambda: "SECRET" in str(setup.runtime_data.data))
    assert "SECRET" not in str(await async_get_config_entry_diagnostics(hass, setup))


@pytest.mark.parametrize("form", ["http://{h}:{p}/", "{h}:{p}", " {h}:{p}/home "])
async def test_address_as_people_paste_it(hass, amplipi, form):
    flow = await hass.config_entries.flow.async_init(
        "amplipi", context={"source": "user"}
    )
    text = form.format(h=amplipi.host, p=amplipi.port)
    result = await hass.config_entries.flow.async_configure(
        flow["flow_id"], {"host": text, "port": 80}
    )
    assert result["type"] == "create_entry"
    assert result["data"] == {"host": amplipi.host, "port": amplipi.port}
