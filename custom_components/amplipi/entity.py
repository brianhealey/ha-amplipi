"""Base for AmpliPi entities."""

from __future__ import annotations

from homeassistant.helpers import area_registry as ar
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN, MANUFACTURER
from .coordinator import AmpliPiCoordinator
from .models import Room


def hub_device_info(coordinator: AmpliPiCoordinator) -> DeviceInfo:
    """Describe the AmpliPi itself."""
    return DeviceInfo(
        identifiers={(DOMAIN, coordinator.data.uid)},
        manufacturer=MANUFACTURER,
        model="AmpliPi",
        name=coordinator.config_entry.title,
        sw_version=coordinator.data.version,
        configuration_url=coordinator.client.url,
    )


class AmpliPiRoomEntity(CoordinatorEntity[AmpliPiCoordinator]):
    """Something that belongs to one room."""

    _attr_has_entity_name = True

    def __init__(self, coordinator: AmpliPiCoordinator, room_id: int) -> None:
        """Initialize the entity."""
        super().__init__(coordinator)
        self.room_id = room_id
        uid = coordinator.data.uid
        room = coordinator.data.rooms[room_id]
        name = room.name
        area = ar.async_get(coordinator.hass).async_get_area_by_name(name)
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, f"{uid}_{room.key}")},
            manufacturer=MANUFACTURER,
            model="AmpliPi room",
            name=name,
            # Only an area that exists: a new one per zone would clutter the home.
            suggested_area=area.name if area else None,
            via_device_id=coordinator.hub_device_id,
        )

    @property
    def room(self) -> Room:
        """Return the room's present state."""
        return self.coordinator.data.rooms[self.room_id]

    @property
    def available(self) -> bool:
        """Return whether the room can be used."""
        room = self.coordinator.data.rooms.get(self.room_id)
        return super().available and room is not None and not room.disabled
