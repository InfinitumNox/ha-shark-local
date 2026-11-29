"""Sensors for Shark Local."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import PERCENTAGE, EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.typing import StateType

from .coordinator import SharkLocalConfigEntry, SharkLocalCoordinator
from .entity import SharkLocalEntity
from .protocol import SharkStatus

PARALLEL_UPDATES = 0


@dataclass(frozen=True, kw_only=True)
class SharkSensorEntityDescription(SensorEntityDescription):
    """Describes a Shark Local sensor."""

    value_fn: Callable[[SharkStatus], StateType]


SENSORS: tuple[SharkSensorEntityDescription, ...] = (
    SharkSensorEntityDescription(
        key="battery",
        device_class=SensorDeviceClass.BATTERY,
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda status: status.battery_level,
    ),
    SharkSensorEntityDescription(
        key="status_code",
        translation_key="status_code",
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        value_fn=lambda status: status.mode,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: SharkLocalConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the sensors."""
    coordinator = entry.runtime_data
    async_add_entities(
        SharkLocalSensor(coordinator, description) for description in SENSORS
    )


class SharkLocalSensor(SharkLocalEntity, SensorEntity):
    """A value reported by the robot."""

    entity_description: SharkSensorEntityDescription

    def __init__(
        self,
        coordinator: SharkLocalCoordinator,
        description: SharkSensorEntityDescription,
    ) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator, description.key)
        self.entity_description = description

    @property
    def native_value(self) -> StateType:
        """Return the value."""
        return self.entity_description.value_fn(self.coordinator.data)
