"""What to attach to a problem report."""

from __future__ import annotations

from dataclasses import asdict
from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.const import CONF_HOST
from homeassistant.core import HomeAssistant

from .coordinator import AmpliPiConfigEntry

# The settings of a stream, which can hold passwords, are never read at all.
PRIVATE = {CONF_HOST, "uid", "unique_id", "image_url"}


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: AmpliPiConfigEntry
) -> dict[str, Any]:
    """Return the state without what identifies the home."""
    coordinator = entry.runtime_data
    state = asdict(coordinator.data)
    return async_redact_data(
        {
            "entry": dict(entry.data),
            "options": dict(entry.options),
            "combined_rooms": [
                {**subentry.data, "name": subentry.title}
                for subentry in entry.subentries.values()
            ],
            "connected": coordinator.last_update_success,
            "state": state,
            "health": asdict(coordinator.health.data),
        },
        PRIVATE,
    )
