"""Shows and controls the player that feeds an analog input.

An AmpliPi cannot tell what comes in over a cable. If Home Assistant has the
device on the other end, such as a Sonos Port, a room listening to that input
can show its song and pass on its buttons.
"""

from __future__ import annotations

import hashlib
from typing import Any

from homeassistant.components.media_player import (
    DATA_COMPONENT,
    MediaPlayerEntityFeature,
    MediaPlayerState,
)
from homeassistant.components.media_player import DOMAIN as MP_DOMAIN
from homeassistant.const import (
    ATTR_ENTITY_ID,
    ATTR_SUPPORTED_FEATURES,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
)
from homeassistant.core import Context, HomeAssistant, State
from homeassistant.helpers import entity_registry as er

from .const import CONF_LINKED_INPUTS, DOMAIN
from .coordinator import AmpliPiConfigEntry
from .models import Stream

PASSED_ON = (
    MediaPlayerEntityFeature.PLAY
    | MediaPlayerEntityFeature.PAUSE
    | MediaPlayerEntityFeature.STOP
    | MediaPlayerEntityFeature.NEXT_TRACK
    | MediaPlayerEntityFeature.PREVIOUS_TRACK
    | MediaPlayerEntityFeature.SEEK
    | MediaPlayerEntityFeature.SHUFFLE_SET
    | MediaPlayerEntityFeature.REPEAT_SET
)
STATES = {
    MediaPlayerState.PLAYING.value: MediaPlayerState.PLAYING,
    MediaPlayerState.PAUSED.value: MediaPlayerState.PAUSED,
    MediaPlayerState.BUFFERING.value: MediaPlayerState.BUFFERING,
}


def linked_entities(entry: AmpliPiConfigEntry) -> dict[int, str]:
    """Return the linked player of each input, by stream ID."""
    return {
        int(stream_id): entity_id
        for stream_id, entity_id in entry.options.get(CONF_LINKED_INPUTS, {}).items()
    }


def is_own_entity(hass: HomeAssistant, entity_id: str) -> bool:
    """Return whether an entity is an AmpliPi room, which would make a loop."""
    entry = er.async_get(hass).async_get(entity_id)
    return entry is not None and entry.platform == DOMAIN


class LinkedPlayer:
    """The player behind an input, as it is now."""

    def __init__(self, hass: HomeAssistant, state: State) -> None:
        """Initialize from the player's state."""
        self._hass = hass
        self._state = state

    @classmethod
    def find(
        cls, hass: HomeAssistant, entry: AmpliPiConfigEntry, stream: Stream | None
    ) -> LinkedPlayer | None:
        """Return the usable player linked to a stream, if any."""
        if stream is None or not stream.is_analog:
            return None
        entity_id = linked_entities(entry).get(stream.id)
        if entity_id is None or is_own_entity(hass, entity_id):
            return None
        state = hass.states.get(entity_id)
        if state is None or state.state in (STATE_UNAVAILABLE, STATE_UNKNOWN):
            return None
        return cls(hass, state)

    @property
    def state(self) -> MediaPlayerState:
        """Return what the player does."""
        return STATES.get(self._state.state, MediaPlayerState.IDLE)

    @property
    def features(self) -> MediaPlayerEntityFeature:
        """Return the buttons that can be passed on."""
        return PASSED_ON & MediaPlayerEntityFeature(
            self._state.attributes.get(ATTR_SUPPORTED_FEATURES, 0)
        )

    @property
    def image_hash(self) -> str | None:
        """Return something that changes with the artwork."""
        picture = self._state.attributes.get("entity_picture")
        if picture is None:
            return None
        return hashlib.sha256(picture.encode()).hexdigest()[:16]

    def attribute(self, name: str) -> Any:
        """Return one of the player's attributes."""
        return self._state.attributes.get(name)

    async def async_get_image(self) -> tuple[bytes | None, str | None]:
        """Return the player's artwork."""
        player = self._hass.data[DATA_COMPONENT].get_entity(self._state.entity_id)
        if player is None:
            return None, None
        return await player.async_get_media_image()

    async def async_call(
        self, service: str, context: Context | None, **data: Any
    ) -> None:
        """Press one of the player's buttons."""
        await self._hass.services.async_call(
            MP_DOMAIN,
            service,
            {ATTR_ENTITY_ID: self._state.entity_id, **data},
            blocking=True,
            context=context,
        )
