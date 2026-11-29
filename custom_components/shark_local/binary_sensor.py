"""Binary sensors for Shark Local."""

from __future__ import annotations

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
)
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import SharkLocalConfigEntry, SharkLocalCoordinator
from .entity import SharkLocalEntity

PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: SharkLocalConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the binary sensors."""
    async_add_entities([SharkLocalChargingSensor(entry.runtime_data)])


class SharkLocalChargingSensor(SharkLocalEntity, BinarySensorEntity):
    """On while the robot charges on its dock."""

    _attr_device_class = BinarySensorDeviceClass.BATTERY_CHARGING
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator: SharkLocalCoordinator) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator, "charging")

    @property
    def is_on(self) -> bool:
        """Return True while charging."""
        return self.coordinator.data.is_charging
