"""Diagnostics for Shark Local."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.const import CONF_HOST
from homeassistant.core import HomeAssistant

from .coordinator import RecordedMessage, SharkLocalConfigEntry, describe_payload

TO_REDACT = {CONF_HOST, "unique_id", "serial_number"}

# Large messages (maps, paths) are summarized to keep the download readable.
MAX_PAYLOAD_CHARS = 512
MAX_HEX_CHARS = 128
MAX_LIST_ITEMS = 20


def _timestamp(value: float) -> str:
    return datetime.fromtimestamp(value, UTC).isoformat()


def _summarize(value: Any) -> Any:
    """Shorten long byte strings and lists, keep the structure."""
    if isinstance(value, dict):
        return {key: _summarize(item) for key, item in value.items()}
    if isinstance(value, list):
        items = [_summarize(item) for item in value[:MAX_LIST_ITEMS]]
        if len(value) > MAX_LIST_ITEMS:
            items.append(f"... {len(value)} items in total")
        return items
    if isinstance(value, str) and len(value) > MAX_HEX_CHARS:
        return f"<{len(value) // 2} bytes>"
    return value


def _message(message: RecordedMessage) -> dict[str, Any]:
    payload = message.payload.decode("ascii", "replace")
    return {
        "received": _timestamp(message.received),
        "topic": message.topic,
        "size": len(message.payload),
        "payload": payload
        if len(payload) <= MAX_PAYLOAD_CHARS
        else f"<{len(payload)} characters>",
        "decoded": _summarize(describe_payload(message.payload)),
    }


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: SharkLocalConfigEntry
) -> dict[str, Any]:
    """Return what the robot reported, to help add support for more models."""
    coordinator = entry.runtime_data
    status = coordinator.data
    device_info = coordinator.device_info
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
        "device_info": None
        if device_info is None
        else async_redact_data(
            {"model": device_info.model, "serial_number": device_info.serial_number},
            TO_REDACT,
        ),
        "status": None
        if status is None
        else {
            "mode": status.mode,
            "battery_level": status.battery_level,
            "charging_state": status.charging_state,
            "power_level": status.power_level,
        },
        "selected_power": coordinator.selected_power,
        "last_status_raw": _summarize(coordinator.last_raw),
        "seen_modes": {
            str(mode): _timestamp(seen) for mode, seen in coordinator.seen_modes.items()
        },
        "message_stats": coordinator.message_stats,
        "recent_commands": [
            _message(message) for message in coordinator.recent_commands
        ],
        "recent_other": [_message(message) for message in coordinator.recent_other],
        "recent_messages": [
            _message(message) for message in coordinator.recent_messages
        ],
    }
