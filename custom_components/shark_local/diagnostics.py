"""Diagnostics for Shark Local."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.const import CONF_HOST
from homeassistant.core import HomeAssistant

from .coordinator import RecordedMessage, SharkLocalConfigEntry, describe_payload

TO_REDACT = {CONF_HOST, "unique_id"}


def _timestamp(value: float) -> str:
    return datetime.fromtimestamp(value, UTC).isoformat()


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: SharkLocalConfigEntry
) -> dict[str, Any]:
    """Return what the robot reported, to help add support for more models."""
    coordinator = entry.runtime_data
    status = coordinator.data
    return {
        "entry": async_redact_data(
            {
                "title": entry.title,
                "data": dict(entry.data),
                "unique_id": entry.unique_id,
            },
            TO_REDACT,
        ),
        "connected": coordinator.client.is_connected,
        "last_update_success": coordinator.last_update_success,
        "status": None
        if status is None
        else {
            "mode": status.mode,
            "battery_level": status.battery_level,
            "charging_state": status.charging_state,
        },
        "last_status_raw": coordinator.last_raw,
        "seen_modes": {
            str(mode): _timestamp(seen) for mode, seen in coordinator.seen_modes.items()
        },
        "recent_commands": [
            _message(message) for message in coordinator.recent_commands
        ],
        "recent_messages": [
            _message(message) for message in coordinator.recent_messages
        ],
    }


def _message(message: RecordedMessage) -> dict[str, Any]:
    return {
        "received": _timestamp(message.received),
        "topic": message.topic,
        "payload": message.payload.decode("ascii", "replace"),
        "decoded": describe_payload(message.payload),
    }
