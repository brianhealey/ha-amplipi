"""Temperatures of the AmpliPi."""

from __future__ import annotations

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import EntityCategory, UnitOfTemperature
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import AmpliPiConfigEntry
from .entity import AmpliPiHealthEntity

PARALLEL_UPDATES = 0


def _temperature(key: str, *, enabled: bool = True) -> SensorEntityDescription:
    return SensorEntityDescription(
        key=key,
        translation_key=key,
        device_class=SensorDeviceClass.TEMPERATURE,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        suggested_display_precision=0,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=enabled,
    )


SENSORS = (
    _temperature("amplifier_temperature"),
    _temperature("power_supply_temperature"),
    _temperature("processor_temperature", enabled=False),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: AmpliPiConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add a sensor for everything this AmpliPi measures."""
    coordinator = entry.runtime_data
    async_add_entities(
        AmpliPiSensor(coordinator, description)
        for description in SENSORS
        if getattr(coordinator.health.data, description.key) is not None
    )


class AmpliPiSensor(AmpliPiHealthEntity, SensorEntity):
    """A temperature."""

    @property
    def native_value(self) -> float | None:
        """Return the temperature."""
        return getattr(self.coordinator.data, self.entity_description.key)
