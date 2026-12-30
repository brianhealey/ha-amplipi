"""Browsing and searching media."""

import pytest
from homeassistant.components.media_player import (
    BrowseError,
    BrowseMedia,
    SearchMedia,
)
from homeassistant.setup import async_setup_component

from .conftest import wait_for
from .test_media_player import KITCHEN, STUDY, attrs, call
from .test_play_media import play


async def browse(hass, media_id=None):
    entity = hass.data["media_player"].get_entity(KITCHEN)
    return await entity.async_browse_media("music", media_id)


async def search(hass, text, **data):
    result = await hass.services.async_call(
        "media_player",
        "search_media",
        {"entity_id": KITCHEN, "search_query": text, **data},
        blocking=True,
        return_response=True,
    )
    return result[KITCHEN].result


async def test_browse_and_play_a_source(hass, amplipi, setup):
    assert await async_setup_component(hass, "media_source", {})
    root = await browse(hass)
    assert root.children[0].title == "Sources"
    sources = await browse(hass, root.children[0].media_content_id)
    # Pandora has no login, so there is nothing to play.
    assert [c.title for c in sources.children] == [
        name for name in attrs(hass)["source_list"] if name != "Pandora"
    ]
    radio = next(c for c in sources.children if c.title == "Radio")
    await play(hass, radio.media_content_id)
    assert attrs(hass)["source"] == "Radio"
    with pytest.raises(BrowseError):
        await browse(hass, "amplipi://nothing")


async def test_search_everywhere(hass, amplipi, setup, monkeypatch):
    def item(title, kind="audio/mpeg"):
        return BrowseMedia(
            title=title,
            media_class="music",
            media_content_id=f"media-source://a/{title}",
            media_content_type=kind,
            can_play=True,
            can_expand=False,
        )

    async def places(hass, media_id, *, content_filter=None):
        root = item("root")
        root.children = [item("good"), item("broken")]
        return root

    async def find(hass, place, query):
        if place.endswith("broken"):
            raise RuntimeError
        return SearchMedia(result=[item("Radio Song"), item("Film", "video/mp4")])

    base = "custom_components.amplipi.browse.media_source."
    monkeypatch.setattr(base + "async_browse_media", places)
    monkeypatch.setattr(base + "async_search_media", find)
    assert [i.title for i in await search(hass, "RADIO")] == ["Radio", "Radio Song"]
    within = await search(hass, "radio", media_content_id="amplipi://sources")
    assert [i.title for i in within] == ["Radio"]


async def test_rooms_share_a_station(hass, amplipi, setup):
    await play(hass, "http://radio.example/live", "channel", title="Example FM")
    streams = len(amplipi.state["streams"])
    await call(
        hass,
        "play_media",
        STUDY,
        media_content_id="http://radio.example/live",
        media_content_type="channel",
    )
    assert len(amplipi.state["streams"]) == streams
    await wait_for(lambda: set(attrs(hass)["group_members"]) == {KITCHEN, STUDY})
