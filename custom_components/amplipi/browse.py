"""What can be chosen and searched in the media browser."""

from __future__ import annotations

import asyncio
from collections.abc import Iterable

from homeassistant.components import media_source
from homeassistant.components.media_player import (
    BrowseError,
    BrowseMedia,
    MediaClass,
    MediaType,
    SearchMedia,
    SearchMediaQuery,
)
from homeassistant.core import HomeAssistant

from .const import DOMAIN, LOGGER
from .models import AmpliPiState, Stream

SOURCES = "amplipi://sources"
STREAM = "amplipi://stream/"
STATIONS = frozenset({"internet_radio", "fm_radio", "pandora"})

SEARCH_TIMEOUT = 8
# Per place that is searched, so that one cannot crowd out the others.
SEARCH_LIMIT = 20


def stream_from_id(state: AmpliPiState, media_id: str) -> tuple[str, Stream] | None:
    """Return the name and stream a media ID or a name stands for."""
    choices = state.playable_streams()
    if (stream := choices.get(media_id)) is not None:
        return media_id, stream
    for name, stream in choices.items():
        if media_id == f"{STREAM}{stream.id}":
            return name, stream
    return None


async def async_browse(
    hass: HomeAssistant, state: AmpliPiState, media_id: str | None
) -> BrowseMedia:
    """Browse the AmpliPi's sources and Home Assistant's media."""
    if media_id and media_source.is_media_source_id(media_id):
        return await media_source.async_browse_media(
            hass, media_id, content_filter=_is_audio
        )
    sources = BrowseMedia(
        title="Sources",
        media_class=MediaClass.DIRECTORY,
        media_content_id=SOURCES,
        media_content_type=MediaType.MUSIC,
        can_play=False,
        can_expand=True,
        can_search=True,
        children_media_class=MediaClass.MUSIC,
    )
    if media_id == SOURCES:
        sources.children = _sources(state)
        return sources
    if media_id:
        raise BrowseError(
            translation_domain=DOMAIN,
            translation_key="cannot_play",
            translation_placeholders={"media": media_id},
        )

    children = [sources]
    try:
        root = await media_source.async_browse_media(
            hass, None, content_filter=_is_audio
        )
        children.extend(root.children or [])
    except BrowseError as err:
        LOGGER.debug("No media sources: %s", err)
    return BrowseMedia(
        title="AmpliPi",
        media_class=MediaClass.DIRECTORY,
        media_content_id="",
        media_content_type="",
        can_play=False,
        can_expand=True,
        can_search=True,
        children=children,
        children_media_class=MediaClass.DIRECTORY,
    )


async def async_search(
    hass: HomeAssistant, state: AmpliPiState, query: SearchMediaQuery
) -> SearchMedia:
    """Search one place, or the sources and all of Home Assistant's media."""
    within = query.media_content_id
    if within and media_source.is_media_source_id(within):
        found = await media_source.async_search_media(hass, within, query)
        return SearchMedia(result=[i for i in found.result if _is_usable(i)])

    words = query.search_query.casefold().split()
    result = [
        item
        for item in _sources(state)
        if all(word in item.title.casefold() for word in words)
    ]
    if within != SOURCES:
        root = await async_browse(hass, state, None)
        places = [
            item.media_content_id
            for item in root.children or []
            if media_source.is_media_source_id(item.media_content_id)
        ]
        for items in await asyncio.gather(
            *(_search_place(hass, place, query) for place in places)
        ):
            result.extend(items)
    if query.media_filter_classes:
        result = [i for i in result if i.media_class in query.media_filter_classes]
    return SearchMedia(result=result)


async def _search_place(
    hass: HomeAssistant, place: str, query: SearchMediaQuery
) -> Iterable[BrowseMedia]:
    """Search one media source. A slow or broken one must not spoil the rest."""
    try:
        async with asyncio.timeout(SEARCH_TIMEOUT):
            found = await media_source.async_search_media(hass, place, query)
    except Exception as err:
        LOGGER.debug("Cannot search %s: %r", place, err)
        return []
    return [item for item in found.result if _is_usable(item)][:SEARCH_LIMIT]


def _sources(state: AmpliPiState) -> list[BrowseMedia]:
    return [
        BrowseMedia(
            title=name,
            media_class=MediaClass.CHANNEL
            if stream.type in STATIONS
            else MediaClass.MUSIC,
            media_content_id=f"{STREAM}{stream.id}",
            media_content_type=MediaType.MUSIC,
            can_play=True,
            can_expand=False,
        )
        for name, stream in state.playable_streams().items()
        if not stream.playback.error
    ]


def _is_audio(item: BrowseMedia) -> bool:
    return item.media_content_type.startswith("audio/")


def _is_usable(item: BrowseMedia) -> bool:
    return item.can_expand or _is_audio(item)
