"""Vacuum entity for Shark Local."""

from __future__ import annotations

from typing import Any

from homeassistant.components.vacuum import (
    ATTR_FAN_SPEED,
    StateVacuumEntity,
    VacuumActivity,
    VacuumEntityFeature,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.restore_state import RestoreEntity

from .const import DOMAIN
from .coordinator import SharkLocalConfigEntry, SharkLocalCoordinator
from .entity import SharkLocalEntity
from .protocol import (
    MODE_CLEANING,
    MODE_DOCKED,
    MODE_DOCKING,
    MODE_RETURNING,
    PAYLOAD_RETURN_TO_BASE,
    PAYLOAD_STATUS_REQUEST,
    POWER_LEVELS,
    POWER_NAMES,
    is_valid_payload,
    start_payload,
)

PARALLEL_UPDATES = 1

ACTIVITY_BY_MODE = {
    MODE_CLEANING: VacuumActivity.CLEANING,
    MODE_RETURNING: VacuumActivity.RETURNING,
    MODE_DOCKING: VacuumActivity.RETURNING,
    MODE_DOCKED: VacuumActivity.DOCKED,
}

FIXED_COMMANDS = {
    "stop": PAYLOAD_RETURN_TO_BASE,
    "return_to_base": PAYLOAD_RETURN_TO_BASE,
    "request_status": PAYLOAD_STATUS_REQUEST,
}


async def async_setup_entry(
    hass: HomeAssistant,
    entry: SharkLocalConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the vacuum entity."""
    async_add_entities([SharkLocalVacuum(entry.runtime_data)])


class SharkLocalVacuum(SharkLocalEntity, StateVacuumEntity, RestoreEntity):
    """The robot itself."""

    _attr_name = None
    _attr_supported_features = (
        VacuumEntityFeature.START
        | VacuumEntityFeature.STOP
        | VacuumEntityFeature.RETURN_HOME
        | VacuumEntityFeature.FAN_SPEED
        | VacuumEntityFeature.STATE
        | VacuumEntityFeature.SEND_COMMAND
    )

    def __init__(self, coordinator: SharkLocalCoordinator) -> None:
        """Initialize the vacuum."""
        super().__init__(coordinator, "vacuum")
        self._attr_fan_speed_list = list(POWER_LEVELS)

    async def async_added_to_hass(self) -> None:
        """Restore the chosen suction power."""
        await super().async_added_to_hass()
        last_state = await self.async_get_last_state()
        if (
            last_state is not None
            and (speed := last_state.attributes.get(ATTR_FAN_SPEED)) in POWER_LEVELS
        ):
            self.coordinator.selected_power = POWER_LEVELS[speed]

    @property
    def activity(self) -> VacuumActivity | None:
        """Return what the robot is doing; None for modes not mapped yet."""
        return ACTIVITY_BY_MODE.get(self.coordinator.data.mode)

    @property
    def fan_speed(self) -> str | None:
        """Return the suction power of the running job, else the chosen one."""
        status = self.coordinator.data
        if status.mode == MODE_CLEANING and status.power_level is not None:
            return POWER_NAMES.get(status.power_level)
        return POWER_NAMES.get(self.coordinator.selected_power)

    async def async_start(self) -> None:
        """Start cleaning with the chosen suction power."""
        await self.coordinator.async_send_command(
            start_payload(self.coordinator.selected_power)
        )

    async def async_stop(self, **kwargs: Any) -> None:
        """Stop cleaning. The robot then drives back to its dock."""
        await self.coordinator.async_send_command(PAYLOAD_RETURN_TO_BASE)

    async def async_return_to_base(self, **kwargs: Any) -> None:
        """Send the robot back to its dock."""
        await self.coordinator.async_send_command(PAYLOAD_RETURN_TO_BASE)

    async def async_set_fan_speed(self, fan_speed: str, **kwargs: Any) -> None:
        """Set the suction power."""
        if fan_speed not in POWER_LEVELS:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="invalid_fan_speed",
                translation_placeholders={
                    "fan_speed": fan_speed,
                    "options": ", ".join(POWER_LEVELS),
                },
            )
        await self.coordinator.async_set_power(POWER_LEVELS[fan_speed])
        self.async_write_ha_state()

    async def async_send_command(
        self,
        command: str,
        params: dict[str, Any] | list[Any] | None = None,
        **kwargs: Any,
    ) -> None:
        """Send a named command, or a raw payload with command "raw"."""
        if command == "start":
            await self.async_start()
            return
        if command in FIXED_COMMANDS:
            await self.coordinator.async_send_command(FIXED_COMMANDS[command])
            return
        if command != "raw":
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="unknown_command",
                translation_placeholders={"command": command},
            )
        payload = params.get("payload") if isinstance(params, dict) else None
        if not isinstance(payload, str) or not is_valid_payload(payload):
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key="invalid_payload"
            )
        await self.coordinator.async_send_command(payload.encode("ascii"))
