"""Base entity for Shark Local."""

from __future__ import annotations

from homeassistant.helpers.device_registry import CONNECTION_NETWORK_MAC, DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN, MANUFACTURER
from .coordinator import SharkLocalCoordinator


class SharkLocalEntity(CoordinatorEntity[SharkLocalCoordinator]):
    """An entity that belongs to the robot device."""

    _attr_has_entity_name = True

    def __init__(self, coordinator: SharkLocalCoordinator, key: str) -> None:
        """Initialize the entity."""
        super().__init__(coordinator)
        entry = coordinator.config_entry
        device_id = entry.unique_id or entry.entry_id
        self._attr_unique_id = f"{device_id}-{key}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, device_id)},
            connections=(
                {(CONNECTION_NETWORK_MAC, entry.unique_id)}
                if entry.unique_id
                else set()
            ),
            manufacturer=MANUFACTURER,
            name=entry.title,
        )
