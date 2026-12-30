"""What the AmpliPi measures about itself."""

from __future__ import annotations

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import (
    PERCENTAGE,
    EntityCategory,
    UnitOfPressure,
    UnitOfTemperature,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import AmpliPiConfigEntry
from .entity import AmpliPiHealthEntity

PARALLEL_UPDATES = 0


def _measurement(
    key: str,
    device_class: SensorDeviceClass = SensorDeviceClass.TEMPERATURE,
    unit: str = UnitOfTemperature.CELSIUS,
    *,
    enabled: bool = True,
) -> SensorEntityDescription:
    return SensorEntityDescription(
        key=key,
        translation_key=key,
        device_class=device_class,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=unit,
        suggested_display_precision=0,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=enabled,
    )


SENSORS = (
    _measurement("amplifier_temperature"),
    _measurement("power_supply_temperature"),
    _measurement("processor_temperature", enabled=False),
    _measurement("case_temperature"),
    _measurement("case_humidity", SensorDeviceClass.HUMIDITY, PERCENTAGE),
    _measurement(
        "case_pressure", SensorDeviceClass.ATMOSPHERIC_PRESSURE, UnitOfPressure.HPA
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: AmpliPiConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add a sensor for everything this AmpliPi measures."""
    coordinator = entry.runtime_data
    added: set[str] = set()

    @callback
    def add_new() -> None:
        """Add what is measured now and was not before: a sensor can be built in."""
        new = [
            description
            for description in SENSORS
            if description.key not in added
            and getattr(coordinator.health.data, description.key) is not None
        ]
        added.update(description.key for description in new)
        if new:
            async_add_entities(AmpliPiSensor(coordinator, d) for d in new)

    add_new()
    entry.async_on_unload(coordinator.health.async_add_listener(add_new))


class AmpliPiSensor(AmpliPiHealthEntity, SensorEntity):
    """A measurement."""

    @property
    def native_value(self) -> float | None:
        """Return what was measured last."""
        return getattr(self.coordinator.data, self.entity_description.key)
