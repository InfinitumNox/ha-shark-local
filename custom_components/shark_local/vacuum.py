"""Vacuum entity for Shark Local."""

from __future__ import annotations

from typing import Any

from homeassistant.components.vacuum import (
    StateVacuumEntity,
    VacuumActivity,
    VacuumEntityFeature,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import DOMAIN
from .coordinator import SharkLocalConfigEntry, SharkLocalCoordinator
from .entity import SharkLocalEntity
from .protocol import (
    MODE_CLEANING,
    MODE_DOCKED,
    MODE_DOCKING,
    MODE_RETURNING,
    PAYLOAD_RETURN_TO_BASE,
    PAYLOAD_START,
    PAYLOAD_STATUS_REQUEST,
    is_valid_payload,
)

PARALLEL_UPDATES = 1

ACTIVITY_BY_MODE = {
    MODE_CLEANING: VacuumActivity.CLEANING,
    MODE_RETURNING: VacuumActivity.RETURNING,
    MODE_DOCKING: VacuumActivity.RETURNING,
    MODE_DOCKED: VacuumActivity.DOCKED,
}

NAMED_COMMANDS = {
    "start": PAYLOAD_START,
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


class SharkLocalVacuum(SharkLocalEntity, StateVacuumEntity):
    """The robot itself."""

    _attr_name = None
    _attr_supported_features = (
        VacuumEntityFeature.START
        | VacuumEntityFeature.STOP
        | VacuumEntityFeature.RETURN_HOME
        | VacuumEntityFeature.STATE
        | VacuumEntityFeature.SEND_COMMAND
    )

    def __init__(self, coordinator: SharkLocalCoordinator) -> None:
        """Initialize the vacuum."""
        super().__init__(coordinator, "vacuum")

    @property
    def activity(self) -> VacuumActivity | None:
        """Return what the robot is doing; None for modes not mapped yet."""
        return ACTIVITY_BY_MODE.get(self.coordinator.data.mode)

    async def async_start(self) -> None:
        """Start cleaning."""
        await self.coordinator.async_send_command(PAYLOAD_START)

    async def async_stop(self, **kwargs: Any) -> None:
        """Stop cleaning. The robot then drives back to its dock."""
        await self.coordinator.async_send_command(PAYLOAD_RETURN_TO_BASE)

    async def async_return_to_base(self, **kwargs: Any) -> None:
        """Send the robot back to its dock."""
        await self.coordinator.async_send_command(PAYLOAD_RETURN_TO_BASE)

    async def async_send_command(
        self,
        command: str,
        params: dict[str, Any] | list[Any] | None = None,
        **kwargs: Any,
    ) -> None:
        """Send a named command, or a raw payload with command "raw"."""
        if command in NAMED_COMMANDS:
            await self.coordinator.async_send_command(NAMED_COMMANDS[command])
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
