"""AmpliPi whole-home audio for Home Assistant."""

from __future__ import annotations

import re

from homeassistant.const import CONF_HOST, CONF_PORT, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .client import AmpliPiClient
from .const import DOMAIN, MIN_VERSION
from .coordinator import AmpliPiConfigEntry, AmpliPiCoordinator
from .entity import hub_device_info

PLATFORMS = [
    Platform.BINARY_SENSOR,
    Platform.BUTTON,
    Platform.MEDIA_PLAYER,
    Platform.SENSOR,
    Platform.SWITCH,
]


async def async_setup_entry(hass: HomeAssistant, entry: AmpliPiConfigEntry) -> bool:
    """Set up an AmpliPi."""
    client = AmpliPiClient(
        async_get_clientsession(hass), entry.data[CONF_HOST], entry.data[CONF_PORT]
    )
    coordinator = AmpliPiCoordinator(hass, entry, client)
    await coordinator.async_config_entry_first_refresh()
    # The music must work even if this does not.
    await coordinator.health.async_refresh()
    entry.runtime_data = coordinator

    # The rooms point to this device, so it has to exist first.
    hub = dr.async_get(hass).async_get_or_create(
        config_entry_id=entry.entry_id, **hub_device_info(coordinator).as_dict()
    )
    coordinator.hub_device_id = hub.id
    _remove_replaced_rooms(hass, coordinator)
    _check_version(hass, coordinator)
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    coordinator.start_listening()
    entry.async_on_unload(entry.add_update_listener(_reload))
    return True


async def _reload(hass: HomeAssistant, entry: AmpliPiConfigEntry) -> None:
    """Apply changed settings, and rooms that were added, edited or deleted."""
    hass.config_entries.async_schedule_reload(entry.entry_id)


def _check_version(hass: HomeAssistant, coordinator: AmpliPiCoordinator) -> None:
    """Tell when the AmpliPi needs an update. It is checked again on every start."""
    version = coordinator.data.version
    numbers = tuple(int(n) for n in re.findall(r"\d+", version)[:2])
    issue_id = f"old_version_{coordinator.data.uid}"
    if numbers >= MIN_VERSION:
        ir.async_delete_issue(hass, DOMAIN, issue_id)
        return
    ir.async_create_issue(
        hass,
        DOMAIN,
        issue_id,
        is_fixable=False,
        severity=ir.IssueSeverity.WARNING,
        translation_key="old_version",
        translation_placeholders={
            "version": version,
            "needed": ".".join(map(str, MIN_VERSION)),
        },
    )


def _remove_replaced_rooms(
    hass: HomeAssistant, coordinator: AmpliPiCoordinator
) -> None:
    """Remove zones that became part of a room, and rooms that were split up.

    A zone that is only disabled keeps its place in Home Assistant.
    """
    state = coordinator.data
    present = {f"{state.uid}_{room.key}" for room in state.rooms.values()}
    devices = dr.async_get(hass)
    entry_id = coordinator.config_entry.entry_id
    for device in dr.async_entries_for_config_entry(devices, entry_id):
        if device.id != coordinator.hub_device_id and not any(
            domain == DOMAIN and key in present for domain, key in device.identifiers
        ):
            devices.async_remove_device(device.id)


async def async_unload_entry(hass: HomeAssistant, entry: AmpliPiConfigEntry) -> bool:
    """Unload an AmpliPi."""
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
