"""Tests for setup, entities and the connection lifecycle."""

from __future__ import annotations

import asyncio
from datetime import timedelta
from unittest.mock import patch

from homeassistant.components.vacuum import VacuumActivity
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import (
    CONF_HOST,
    CONF_PORT,
    STATE_OFF,
    STATE_ON,
    STATE_UNAVAILABLE,
)
from homeassistant.core import HomeAssistant, State
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.util import dt as dt_util
import pytest
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
    mock_restore_cache,
)

from custom_components.shark_local.const import DOMAIN
from custom_components.shark_local.diagnostics import async_get_config_entry_diagnostics
from custom_components.shark_local.protocol import (
    COMMAND_TOPIC,
    PAYLOAD_RETURN_TO_BASE,
    PAYLOAD_START,
    STATUS_TOPIC,
    encode_payload,
    power_payload,
    start_payload,
)

from .conftest import MAC, wait_for
from .fake_robot import FakeRobot

COORDINATOR = "custom_components.shark_local.coordinator"
VACUUM = "vacuum.shark"
BATTERY = "sensor.shark_battery"
CHARGING = "binary_sensor.shark_charging"


async def _setup(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()


async def test_setup_and_entities(
    hass: HomeAssistant, robot: FakeRobot, mock_entry: MockConfigEntry
) -> None:
    """The robot shows up as a docked vacuum with battery sensors."""
    await _setup(hass, mock_entry)
    assert mock_entry.state is ConfigEntryState.LOADED
    assert hass.states.get(VACUUM).state == VacuumActivity.DOCKED
    assert hass.states.get(BATTERY).state == "100"
    assert hass.states.get(CHARGING).state == STATE_OFF

    [device] = dr.async_entries_for_config_entry(
        dr.async_get(hass), mock_entry.entry_id
    )
    assert device.identifiers == {(DOMAIN, MAC)}
    assert device.manufacturer == "SharkNinja"
    assert (dr.CONNECTION_NETWORK_MAC, MAC) in device.connections

    entity_registry = er.async_get(hass)
    status_code = entity_registry.async_get("sensor.shark_status_code")
    assert status_code is not None
    assert status_code.disabled_by is er.RegistryEntryDisabler.INTEGRATION
    assert entity_registry.async_get(VACUUM).unique_id == f"{MAC}-vacuum"


async def test_commands_and_push_updates(
    hass: HomeAssistant, robot: FakeRobot, mock_entry: MockConfigEntry
) -> None:
    """Commands reach the robot and its pushed status updates the entities."""
    await _setup(hass, mock_entry)

    await hass.services.async_call(
        "vacuum", "start", {"entity_id": VACUUM}, blocking=True
    )
    await wait_for(lambda: hass.states.get(VACUUM).state == VacuumActivity.CLEANING)
    assert PAYLOAD_START in robot.commands

    await hass.services.async_call(
        "vacuum", "return_to_base", {"entity_id": VACUUM}, blocking=True
    )
    await wait_for(lambda: hass.states.get(VACUUM).state == VacuumActivity.RETURNING)

    robot.mode = 14
    robot.charging_state = 3
    robot.battery = 41
    robot.publish_status()
    await wait_for(lambda: hass.states.get(VACUUM).state == VacuumActivity.DOCKED)
    await wait_for(lambda: hass.states.get(BATTERY).state == "41")
    assert hass.states.get(CHARGING).state == STATE_ON

    robot.commands.clear()
    await hass.services.async_call(
        "vacuum", "stop", {"entity_id": VACUUM}, blocking=True
    )
    await wait_for(lambda: PAYLOAD_RETURN_TO_BASE in robot.commands)


async def test_unknown_mode(
    hass: HomeAssistant,
    robot: FakeRobot,
    mock_entry: MockConfigEntry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Modes without a mapping show as unknown and are logged once."""
    await _setup(hass, mock_entry)
    robot.mode = 21
    robot.publish_status()
    await wait_for(lambda: hass.states.get(VACUUM).state == "unknown")
    robot.publish_status()
    await hass.async_block_till_done()
    assert caplog.text.count("operating mode 21") == 1


async def test_send_command(
    hass: HomeAssistant, robot: FakeRobot, mock_entry: MockConfigEntry
) -> None:
    """Named and raw commands are sent; bad ones are rejected."""
    await _setup(hass, mock_entry)

    await hass.services.async_call(
        "vacuum",
        "send_command",
        {"entity_id": VACUUM, "command": "start"},
        blocking=True,
    )
    await wait_for(lambda: robot.mode == 6)

    await hass.services.async_call(
        "vacuum",
        "send_command",
        {"entity_id": VACUUM, "command": "raw", "params": {"payload": "OgQKAhAygAER"}},
        blocking=True,
    )
    await wait_for(lambda: robot.mode == 7)

    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(
            "vacuum",
            "send_command",
            {"entity_id": VACUUM, "command": "dance"},
            blocking=True,
        )
    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(
            "vacuum",
            "send_command",
            {"entity_id": VACUUM, "command": "raw", "params": {"payload": "!!"}},
            blocking=True,
        )
    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(
            "vacuum",
            "send_command",
            {"entity_id": VACUUM, "command": "raw"},
            blocking=True,
        )


async def test_reconnects_after_drop(
    hass: HomeAssistant, robot: FakeRobot, mock_entry: MockConfigEntry
) -> None:
    """A dropped connection is reopened without the entities going unavailable."""
    await _setup(hass, mock_entry)
    assert len(robot.client_ids) == 1
    await robot.drop_clients()
    await wait_for(lambda: robot.connected_clients == 1)
    assert len(robot.client_ids) == 2
    await hass.async_block_till_done()
    assert hass.states.get(VACUUM).state == VacuumActivity.DOCKED


async def test_unavailable_and_recovery(
    hass: HomeAssistant, robot: FakeRobot, mock_entry: MockConfigEntry
) -> None:
    """Entities go unavailable while the robot is offline and come back."""
    await _setup(hass, mock_entry)
    port = robot.port
    await robot.stop()
    await wait_for(lambda: hass.states.get(VACUUM).state == STATE_UNAVAILABLE)
    assert hass.states.get(BATTERY).state == STATE_UNAVAILABLE

    with pytest.raises(HomeAssistantError):
        await mock_entry.runtime_data.async_send_command(PAYLOAD_START)

    await robot.start(port)
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=31))
    await wait_for(lambda: hass.states.get(VACUUM).state == VacuumActivity.DOCKED)


async def test_quiet_robot_keeps_state(
    hass: HomeAssistant, robot: FakeRobot, mock_entry: MockConfigEntry
) -> None:
    """A robot that skips a status request keeps its last state for a while."""
    await _setup(hass, mock_entry)
    robot.answer_status = False
    robot.commands.clear()
    with patch(f"{COORDINATOR}.STATUS_TIMEOUT", 0.2):
        async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=31))
        await wait_for(lambda: len(robot.commands) == 1)
        await asyncio.sleep(0.5)
    assert hass.states.get(VACUUM).state == VacuumActivity.DOCKED


async def test_silent_robot_goes_unavailable(
    hass: HomeAssistant, robot: FakeRobot, mock_entry: MockConfigEntry
) -> None:
    """A connected robot that stops sending status goes unavailable."""
    await _setup(hass, mock_entry)
    robot.answer_status = False
    with (
        patch(f"{COORDINATOR}.STATUS_TIMEOUT", 0.2),
        patch(f"{COORDINATOR}.STALE_AFTER", 0),
    ):
        async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=31))
        await wait_for(lambda: hass.states.get(VACUUM).state == STATE_UNAVAILABLE)
    robot.answer_status = True
    robot.publish_status()
    await wait_for(lambda: hass.states.get(VACUUM).state == VacuumActivity.DOCKED)


async def test_setup_retry_when_offline(
    hass: HomeAssistant, socket_enabled: None, unused_tcp_port: int
) -> None:
    """An unreachable robot puts the entry into setup retry."""
    entry = MockConfigEntry(
        domain=DOMAIN, data={CONF_HOST: "127.0.0.1", CONF_PORT: unused_tcp_port}
    )
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.SETUP_RETRY


async def test_unload(
    hass: HomeAssistant, robot: FakeRobot, mock_entry: MockConfigEntry
) -> None:
    """Unloading closes the connection."""
    await _setup(hass, mock_entry)
    assert robot.connected_clients == 1
    assert await hass.config_entries.async_unload(mock_entry.entry_id)
    await hass.async_block_till_done()
    assert mock_entry.state is ConfigEntryState.NOT_LOADED
    await wait_for(lambda: robot.connected_clients == 0)


async def test_entry_without_unique_id(hass: HomeAssistant, robot: FakeRobot) -> None:
    """Entries without a MAC address use the entry ID for the device."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Shark",
        data={CONF_HOST: "127.0.0.1", CONF_PORT: robot.port},
    )
    await _setup(hass, entry)
    [device] = dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)
    assert device.identifiers == {(DOMAIN, entry.entry_id)}
    assert device.connections == set()


async def test_diagnostics(
    hass: HomeAssistant, robot: FakeRobot, mock_entry: MockConfigEntry
) -> None:
    """Diagnostics contain the raw status and recent messages, without host and MAC."""
    await _setup(hass, mock_entry)
    await mock_entry.runtime_data.async_send_command(PAYLOAD_START)
    await wait_for(lambda: robot.mode == 6)
    result = await async_get_config_entry_diagnostics(hass, mock_entry)
    assert result["connected"] is True
    assert [c["payload"] for c in result["recent_commands"]] == ["OgQKAhBLgAEJ"]
    assert result["recent_commands"][0]["decoded"] == {7: {1: {2: 75}}, 16: 9}
    assert result["status"] == {
        "mode": 6,
        "battery_level": 100,
        "charging_state": 0,
        "power_level": 75,
    }
    assert result["entry"]["data"][CONF_HOST] == "**REDACTED**"
    assert result["entry"]["unique_id"] == "**REDACTED**"
    assert result["last_status_raw"][2] == 71
    assert set(result["seen_modes"]) == {"6", "14"}
    assert any(m["topic"] == "/qfeel/PbOutput" for m in result["recent_messages"])


async def test_fan_speed(
    hass: HomeAssistant, robot: FakeRobot, mock_entry: MockConfigEntry
) -> None:
    """Suction power is kept for the next start and changes a running job."""
    await _setup(hass, mock_entry)
    state = hass.states.get(VACUUM)
    assert state.attributes["fan_speed_list"] == ["Eco", "Normal", "Max"]
    assert state.attributes["fan_speed"] == "Normal"

    # Docked: only remembered, like the Shark app does it.
    await hass.services.async_call(
        "vacuum",
        "set_fan_speed",
        {"entity_id": VACUUM, "fan_speed": "Max"},
        blocking=True,
    )
    assert hass.states.get(VACUUM).attributes["fan_speed"] == "Max"
    assert power_payload(100) not in robot.commands

    await hass.services.async_call(
        "vacuum", "start", {"entity_id": VACUUM}, blocking=True
    )
    await wait_for(lambda: hass.states.get(VACUUM).state == VacuumActivity.CLEANING)
    assert start_payload(100) in robot.commands
    assert robot.power == 100

    # Cleaning: sent right away.
    await hass.services.async_call(
        "vacuum",
        "set_fan_speed",
        {"entity_id": VACUUM, "fan_speed": "Eco"},
        blocking=True,
    )
    await wait_for(lambda: robot.power == 50)
    await wait_for(lambda: hass.states.get(VACUUM).attributes["fan_speed"] == "Eco")

    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(
            "vacuum",
            "set_fan_speed",
            {"entity_id": VACUUM, "fan_speed": "Turbo"},
            blocking=True,
        )


async def test_fan_speed_follows_app(
    hass: HomeAssistant, robot: FakeRobot, mock_entry: MockConfigEntry
) -> None:
    """A suction power changed in the Shark app is picked up and kept."""
    await _setup(hass, mock_entry)
    robot.mode = 6
    robot.power = 100
    robot.publish_status()
    await wait_for(lambda: hass.states.get(VACUUM).attributes["fan_speed"] == "Max")
    robot.mode = 14
    robot.publish_status()
    await wait_for(lambda: hass.states.get(VACUUM).state == VacuumActivity.DOCKED)
    assert hass.states.get(VACUUM).attributes["fan_speed"] == "Max"
    assert mock_entry.runtime_data.selected_power == 100


async def test_fan_speed_restored(
    hass: HomeAssistant, robot: FakeRobot, mock_entry: MockConfigEntry
) -> None:
    """The chosen suction power survives a restart."""
    mock_restore_cache(hass, [State(VACUUM, "docked", {"fan_speed": "Eco"})])
    await _setup(hass, mock_entry)
    assert hass.states.get(VACUUM).attributes["fan_speed"] == "Eco"
    await hass.services.async_call(
        "vacuum",
        "send_command",
        {"entity_id": VACUUM, "command": "start"},
        blocking=True,
    )
    await wait_for(lambda: start_payload(50) in robot.commands)


async def test_device_info_from_cloud_module(
    hass: HomeAssistant, robot: FakeRobot, mock_entry: MockConfigEntry
) -> None:
    """Model and serial number sent by the robot's cloud module end up on the device."""
    await _setup(hass, mock_entry)
    robot.publish(
        COMMAND_TOPIC,
        b"UjIyH1NoYXJrX1JWMjUwMEFXRi1FVS1mNDNjM2IwZGY0YWI6D0FDMDAwVzAzMTU1NDYxNA==",
    )
    registry = dr.async_get(hass)

    def device() -> dr.DeviceEntry:
        [entry] = dr.async_entries_for_config_entry(registry, mock_entry.entry_id)
        return entry

    await wait_for(lambda: device().model == "RV2500AWF-EU")
    assert device().serial_number == "AC000W031554614"
    result = await async_get_config_entry_diagnostics(hass, mock_entry)
    assert result["device_info"] == {
        "model": "RV2500AWF-EU",
        "serial_number": "**REDACTED**",
    }


async def test_diagnostics_summarize_large_messages(
    hass: HomeAssistant, robot: FakeRobot, mock_entry: MockConfigEntry
) -> None:
    """Large messages are shortened, other message types are kept separately."""
    await _setup(hass, mock_entry)
    big = encode_payload({2: 72, 5: bytes(range(256)) * 20, 6: list(range(30))})
    robot.publish(STATUS_TOPIC, big)
    coordinator = mock_entry.runtime_data
    await wait_for(lambda: len(coordinator.recent_other) == 1)
    result = await async_get_config_entry_diagnostics(hass, mock_entry)
    [other] = result["recent_other"]
    assert other["size"] == len(big)
    assert other["payload"] == f"<{len(big)} characters>"
    assert other["decoded"][2] == 72
    assert other["decoded"][5] == "<5120 bytes>"
    assert other["decoded"][6][-1] == "... 30 items in total"
    assert result["message_stats"][STATUS_TOPIC]["max_size"] == len(big)
