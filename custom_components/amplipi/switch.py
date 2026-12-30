"""The equalizer."""

from __future__ import annotations

from typing import Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import AmpliPiConfigEntry
from .entity import AmpliPiHubEntity

PARALLEL_UPDATES = 1


async def async_setup_entry(
    hass: HomeAssistant,
    entry: AmpliPiConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add the switch once an equalizer is set up on the AmpliPi."""
    coordinator = entry.runtime_data
    added = False

    @callback
    def add() -> None:
        nonlocal added
        if not added and coordinator.data.equalizers:
            added = True
            async_add_entities([Equalizer(coordinator, "equalizer")])

    add()
    entry.async_on_unload(coordinator.async_add_listener(add))


class Equalizer(AmpliPiHubEntity, SwitchEntity):
    """Turns the sound settings made on the AmpliPi on and off.

    They are kept per audio path, which people never choose, so this is one
    switch for all of them.
    """

    _attr_entity_category = EntityCategory.CONFIG

    @property
    def available(self) -> bool:
        """Return whether there is an equalizer to switch."""
        return super().available and bool(self.coordinator.data.equalizers)

    @property
    def is_on(self) -> bool:
        """Return whether any path uses it."""
        return any(self.coordinator.data.equalizers.values())

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Use the equalizer."""
        await self._set(True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Play the sound as it is."""
        await self._set(False)

    async def _set(self, enabled: bool) -> None:
        coordinator = self.coordinator
        for source_id, is_on in coordinator.data.equalizers.items():
            if is_on != enabled:
                await coordinator.send(
                    coordinator.client.set_equalizer(source_id, enabled)
                )
