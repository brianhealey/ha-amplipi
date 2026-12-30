"""The AmpliPi's presets."""

from __future__ import annotations

from homeassistant.components.button import DOMAIN as BUTTON_DOMAIN
from homeassistant.components.button import ButtonEntity
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import AmpliPiConfigEntry, AmpliPiCoordinator
from .entity import AmpliPiHubEntity

PARALLEL_UPDATES = 1


async def async_setup_entry(
    hass: HomeAssistant,
    entry: AmpliPiConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Keep one button per preset, as they come and go."""
    coordinator = entry.runtime_data
    known: set[int] = set()

    @callback
    def update() -> None:
        presets = set(coordinator.data.presets)
        async_add_entities(PresetButton(coordinator, i) for i in presets - known)
        known.clear()
        known.update(presets)
        registry = er.async_get(hass)
        wanted = {f"{coordinator.data.uid}_preset_{i}" for i in presets}
        for entity in er.async_entries_for_config_entry(registry, entry.entry_id):
            if entity.domain == BUTTON_DOMAIN and entity.unique_id not in wanted:
                registry.async_remove(entity.entity_id)

    update()
    entry.async_on_unload(coordinator.async_add_listener(update))


class PresetButton(AmpliPiHubEntity, ButtonEntity):
    """Loads a preset."""

    _attr_translation_key = None

    def __init__(self, coordinator: AmpliPiCoordinator, preset_id: int) -> None:
        """Initialize the button."""
        super().__init__(coordinator, f"preset_{preset_id}")
        self._preset_id = preset_id

    @property
    def name(self) -> str | None:
        """Return the name, which can be changed on the AmpliPi."""
        return self.coordinator.data.presets.get(self._preset_id)

    async def async_press(self) -> None:
        """Load the preset."""
        async with self.coordinator.routing_lock:
            await self.coordinator.send(
                self.coordinator.client.load_preset(self._preset_id)
            )
