"""Tests for the MQTT client."""

from __future__ import annotations

import asyncio

import pytest

from custom_components.shark_local.mqtt import MqttClient, MqttConnectionError
from custom_components.shark_local.protocol import (
    COMMAND_TOPIC,
    PAYLOAD_START,
    PAYLOAD_STATUS_REQUEST,
    STATUS_TOPIC,
)

from .conftest import wait_for
from .fake_robot import FakeRobot


def _client(
    robot: FakeRobot,
    messages: list,
    disconnects: list | None = None,
    keepalive: int = 60,
) -> MqttClient:
    return MqttClient(
        "127.0.0.1",
        robot.port,
        "test-client",
        on_message=lambda topic, payload: messages.append((topic, payload)),
        on_disconnect=None if disconnects is None else disconnects.append,
        keepalive=keepalive,
    )


async def test_connect_subscribe_publish(robot: FakeRobot) -> None:
    """Retained status, a status request and a command round trip."""
    messages: list[tuple[str, bytes]] = []
    client = _client(robot, messages)
    await client.connect()
    assert client.is_connected
    assert client.peer_ip == "127.0.0.1"
    assert await client.subscribe([STATUS_TOPIC, COMMAND_TOPIC]) == [0, 0]
    await wait_for(lambda: len(messages) == 1)  # retained status
    await client.publish(COMMAND_TOPIC, PAYLOAD_STATUS_REQUEST)
    await wait_for(lambda: len(messages) == 3)  # own request echoed, then status
    assert messages[1] == (COMMAND_TOPIC, PAYLOAD_STATUS_REQUEST)
    assert messages[2][0] == STATUS_TOPIC
    await client.publish(COMMAND_TOPIC, PAYLOAD_START)
    await wait_for(lambda: robot.mode == 6)
    await client.disconnect()
    assert not client.is_connected
    await wait_for(lambda: robot.connected_clients == 0)


async def test_qos1_message_is_acknowledged(robot: FakeRobot) -> None:
    """Messages with QoS 1 reach the callback."""
    messages: list[tuple[str, bytes]] = []
    robot.retain_status = False
    client = _client(robot, messages)
    await client.connect()
    await client.subscribe([STATUS_TOPIC])
    robot.publish(STATUS_TOPIC, b"QgIIAw==", qos=1)
    await wait_for(lambda: messages == [(STATUS_TOPIC, b"QgIIAw==")])
    await client.disconnect()


async def test_callback_errors_do_not_drop_connection(robot: FakeRobot) -> None:
    """An exception in the message callback is logged, not fatal."""

    def broken(topic: str, payload: bytes) -> None:
        raise RuntimeError("boom")

    client = MqttClient("127.0.0.1", robot.port, "test", on_message=broken)
    await client.connect()
    await client.subscribe([STATUS_TOPIC])
    await asyncio.sleep(0.1)
    assert client.is_connected
    await client.disconnect()


async def test_connect_refused(socket_enabled: None, unused_tcp_port: int) -> None:
    """A closed port raises MqttConnectionError."""
    client = MqttClient(
        "127.0.0.1", unused_tcp_port, "test", on_message=lambda t, p: None
    )
    with pytest.raises(MqttConnectionError):
        await client.connect(timeout=2)
    assert not client.is_connected


async def test_connack_refused(robot: FakeRobot) -> None:
    """A CONNACK error code raises MqttConnectionError."""
    robot.connack_code = 5
    client = _client(robot, [])
    with pytest.raises(MqttConnectionError, match="not authorized"):
        await client.connect()


async def test_not_connected(robot: FakeRobot) -> None:
    """Publishing without a connection raises."""
    client = _client(robot, [])
    with pytest.raises(MqttConnectionError):
        await client.publish(COMMAND_TOPIC, b"x")
    await client.disconnect()  # harmless when not connected


async def test_server_drop_calls_on_disconnect(robot: FakeRobot) -> None:
    """Losing the connection calls on_disconnect once."""
    disconnects: list[Exception | None] = []
    client = _client(robot, [], disconnects)
    await client.connect()
    await robot.drop_clients()
    await wait_for(lambda: len(disconnects) == 1)
    assert not client.is_connected
    with pytest.raises(MqttConnectionError):
        await client.publish(COMMAND_TOPIC, b"x")
    await client.disconnect()
    assert len(disconnects) == 1


async def test_subscribe_refused(robot: FakeRobot) -> None:
    """A refused subscription is reported with code 0x80."""
    client = _client(robot, [])
    await client.connect()
    robot.refuse_subscriptions = True
    assert await client.subscribe([STATUS_TOPIC]) == [0x80]
    await client.disconnect()


async def test_keepalive_timeout(robot: FakeRobot) -> None:
    """A broker that stops answering is detected by the keepalive."""
    robot.answer_ping = False
    robot.retain_status = False
    disconnects: list[Exception | None] = []
    client = _client(robot, [], disconnects, keepalive=1)
    await client.connect()
    await wait_for(lambda: len(disconnects) == 1, timeout=5)
    assert "keepalive" in str(disconnects[0])
    await client.disconnect()


async def test_keepalive_ping(robot: FakeRobot) -> None:
    """Pings keep an idle connection open."""
    robot.retain_status = False
    disconnects: list[Exception | None] = []
    client = _client(robot, [], disconnects, keepalive=1)
    await client.connect()
    await asyncio.sleep(2.5)
    assert client.is_connected
    assert disconnects == []
    await client.disconnect()
