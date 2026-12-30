"""Problems of the AmpliPi."""

from __future__ import annotations

from typing import Any

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
    BinarySensorEntityDescription,
)
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import AmpliPiConfigEntry
from .entity import AmpliPiHealthEntity, AmpliPiHubEntity

PARALLEL_UPDATES = 0

SENSORS = tuple(
    BinarySensorEntityDescription(
        key=key,
        translation_key=key,
        device_class=device_class,
        entity_category=EntityCategory.DIAGNOSTIC,
    )
    for key, device_class in {
        "too_hot": BinarySensorDeviceClass.HEAT,
        "low_voltage": BinarySensorDeviceClass.PROBLEM,
        "fan_problem": BinarySensorDeviceClass.PROBLEM,
        "fans_running": BinarySensorDeviceClass.RUNNING,
    }.items()
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: AmpliPiConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add a sensor for every problem this AmpliPi can notice."""
    coordinator = entry.runtime_data
    async_add_entities([SourceProblem(coordinator, "source_problem")])
    async_add_entities(
        HealthProblem(coordinator, description)
        for description in SENSORS
        if getattr(coordinator.health.data, description.key) is not None
    )


class HealthProblem(AmpliPiHealthEntity, BinarySensorEntity):
    """Something about the hardware."""

    @property
    def is_on(self) -> bool | None:
        """Return whether it is so."""
        return getattr(self.coordinator.data, self.entity_description.key)


class SourceProblem(AmpliPiHubEntity, BinarySensorEntity):
    """Whether a source, such as a music service, cannot be used."""

    _attr_device_class = BinarySensorDeviceClass.PROBLEM
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    @property
    def _problems(self) -> dict[str, str]:
        return {
            name: stream.playback.error
            for name, stream in self.coordinator.data.playable_streams().items()
            if stream.playback.error
        }

    @property
    def is_on(self) -> bool:
        """Return whether any source has a problem."""
        return bool(self._problems)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return which, and why."""
        return {"problems": self._problems}
