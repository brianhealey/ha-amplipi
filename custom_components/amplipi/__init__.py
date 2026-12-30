"""AmpliPi whole-home audio for Home Assistant."""

from __future__ import annotations

from homeassistant.const import CONF_HOST, CONF_PORT, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .client import AmpliPiClient
from .coordinator import AmpliPiConfigEntry, AmpliPiCoordinator
from .entity import hub_device_info

PLATFORMS = [Platform.MEDIA_PLAYER]


async def async_setup_entry(hass: HomeAssistant, entry: AmpliPiConfigEntry) -> bool:
    """Set up an AmpliPi."""
    client = AmpliPiClient(
        async_get_clientsession(hass), entry.data[CONF_HOST], entry.data[CONF_PORT]
    )
    coordinator = AmpliPiCoordinator(hass, entry, client)
    await coordinator.async_config_entry_first_refresh()
    entry.runtime_data = coordinator

    # The rooms point to this device, so it has to exist first.
    hub = dr.async_get(hass).async_get_or_create(
        config_entry_id=entry.entry_id, **hub_device_info(coordinator).as_dict()
    )
    coordinator.hub_device_id = hub.id
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    coordinator.start_listening()
    return True


async def async_unload_entry(hass: HomeAssistant, entry: AmpliPiConfigEntry) -> bool:
    """Unload an AmpliPi."""
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
