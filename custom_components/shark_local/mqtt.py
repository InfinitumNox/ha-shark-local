"""Minimal asyncio MQTT 3.1.1 client for the broker that runs on the robot.

The robot's broker needs no credentials and everything of interest is sent
with QoS 0, so this client implements only what the integration needs:
CONNECT, SUBSCRIBE, PUBLISH (QoS 0 out; QoS 0, 1 and 2 in), PINGREQ and
DISCONNECT. It has no dependencies outside the standard library.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Coroutine, Iterable
import contextlib
import itertools
import logging
import struct
import time
from typing import Any

_LOGGER = logging.getLogger(__name__)

_CONNECT = 0x10
_PUBLISH_QOS0 = 0x30
_PUBACK = 0x40
_PUBREC = 0x50
_PUBCOMP = 0x70
_SUBSCRIBE = 0x82
_PINGREQ = b"\xc0\x00"
_DISCONNECT = b"\xe0\x00"

_TYPE_CONNACK = 2
_TYPE_PUBLISH = 3
_TYPE_PUBREL = 6
_TYPE_SUBACK = 9
_TYPE_PINGRESP = 13

MAX_PACKET_SIZE = 256 * 1024
SUBACK_FAILURE = 0x80

_CONNACK_ERRORS = {
    1: "unacceptable protocol version",
    2: "client identifier rejected",
    3: "server unavailable",
    4: "bad user name or password",
    5: "not authorized",
}

type MessageCallback = Callable[[str, bytes], None]
type DisconnectCallback = Callable[[Exception | None], None]
type TaskFactory = Callable[[Coroutine[Any, Any, None], str], asyncio.Task[None]]


class MqttError(Exception):
    """Base class for MQTT client errors."""


class MqttConnectionError(MqttError):
    """The connection could not be opened or was lost."""


def _encode_length(length: int) -> bytes:
    out = bytearray()
    while True:
        byte = length % 128
        length //= 128
        if length:
            byte |= 0x80
        out.append(byte)
        if not length:
            return bytes(out)


def _encode_string(value: str) -> bytes:
    data = value.encode("utf-8")
    return struct.pack("!H", len(data)) + data


def _packet(first_byte: int, body: bytes) -> bytes:
    return bytes((first_byte,)) + _encode_length(len(body)) + body


async def _read_packet(reader: asyncio.StreamReader) -> tuple[int, bytes]:
    """Read one MQTT control packet and return (first byte, body)."""
    first = (await reader.readexactly(1))[0]
    length = 0
    for shift in (0, 7, 14, 21):
        byte = (await reader.readexactly(1))[0]
        length |= (byte & 0x7F) << shift
        if not byte & 0x80:
            break
    else:
        raise MqttError("malformed remaining length")
    if length > MAX_PACKET_SIZE:
        raise MqttError(f"packet too large ({length} bytes)")
    body = await reader.readexactly(length) if length else b""
    return first, body


def _default_task_factory(
    coro: Coroutine[Any, Any, None], name: str
) -> asyncio.Task[None]:
    return asyncio.get_running_loop().create_task(coro, name=name)


class MqttClient:
    """A single MQTT connection with keepalive."""

    def __init__(
        self,
        host: str,
        port: int,
        client_id: str,
        *,
        on_message: MessageCallback,
        on_disconnect: DisconnectCallback | None = None,
        keepalive: int = 60,
        task_factory: TaskFactory | None = None,
    ) -> None:
        """Initialize the client. Nothing happens until connect() is called."""
        self.host = host
        self.port = port
        self.client_id = client_id
        self.keepalive = keepalive
        self._on_message = on_message
        self._on_disconnect = on_disconnect
        self._task_factory = task_factory or _default_task_factory
        self._writer: asyncio.StreamWriter | None = None
        self._tasks: set[asyncio.Task[None]] = set()
        self._pending: dict[int, asyncio.Future[list[int]]] = {}
        self._packet_ids = itertools.cycle(range(1, 0x10000))
        self._last_received = 0.0
        self._connected = False
        self._closing = False

    @property
    def is_connected(self) -> bool:
        """Return True while the connection is up."""
        return self._connected

    @property
    def peer_ip(self) -> str | None:
        """Return the IP address of the broker, if connected."""
        if self._writer is None:
            return None
        peer = self._writer.get_extra_info("peername")
        return peer[0] if peer else None

    async def connect(self, timeout: float = 10.0) -> None:
        """Open the TCP connection and complete the MQTT handshake."""
        if self._connected:
            return
        self._closing = False
        writer: asyncio.StreamWriter | None = None
        try:
            async with asyncio.timeout(timeout):
                reader, writer = await asyncio.open_connection(self.host, self.port)
                body = (
                    _encode_string("MQTT")
                    + bytes((4, 0x02))  # protocol level 3.1.1, clean session
                    + struct.pack("!H", self.keepalive)
                    + _encode_string(self.client_id)
                )
                writer.write(_packet(_CONNECT, body))
                await writer.drain()
                first, payload = await _read_packet(reader)
        except (OSError, EOFError, MqttError) as err:
            if writer is not None:
                await _close_writer(writer)
            raise MqttConnectionError(
                f"cannot connect to {self.host}:{self.port}: {err!r}"
            ) from err
        if first >> 4 != _TYPE_CONNACK or len(payload) < 2:
            await _close_writer(writer)
            raise MqttConnectionError("broker did not answer with CONNACK")
        if payload[1]:
            await _close_writer(writer)
            reason = _CONNACK_ERRORS.get(payload[1], f"code {payload[1]}")
            raise MqttConnectionError(f"connection refused: {reason}")
        self._writer = writer
        self._connected = True
        self._last_received = time.monotonic()
        self._start_task(self._read_loop(reader), "reader")
        self._start_task(self._keepalive_loop(), "keepalive")

    async def subscribe(
        self, topics: Iterable[str], timeout: float = 10.0
    ) -> list[int]:
        """Subscribe with QoS 0 and return the result code per topic.

        A result code of 0x80 means the broker refused that topic.
        """
        writer = self._require_writer()
        packet_id = next(self._packet_ids)
        body = struct.pack("!H", packet_id) + b"".join(
            _encode_string(topic) + b"\x00" for topic in topics
        )
        future: asyncio.Future[list[int]] = asyncio.get_running_loop().create_future()
        self._pending[packet_id] = future
        try:
            writer.write(_packet(_SUBSCRIBE, body))
            await writer.drain()
            async with asyncio.timeout(timeout):
                return await future
        except OSError as err:
            raise MqttConnectionError(f"subscribe failed: {err!r}") from err
        finally:
            self._pending.pop(packet_id, None)

    async def publish(self, topic: str, payload: bytes) -> None:
        """Publish a message with QoS 0."""
        writer = self._require_writer()
        try:
            writer.write(_packet(_PUBLISH_QOS0, _encode_string(topic) + payload))
            await writer.drain()
        except OSError as err:
            raise MqttConnectionError(f"publish failed: {err!r}") from err

    async def disconnect(self) -> None:
        """Close the connection. Safe to call at any time."""
        self._closing = True
        writer = self._writer
        if writer is not None and self._connected:
            with contextlib.suppress(OSError, RuntimeError, TimeoutError):
                writer.write(_DISCONNECT)
                async with asyncio.timeout(2):
                    await writer.drain()
        self._connection_lost(None)
        if writer is not None:
            await _close_writer(writer)
        tasks = [task for task in self._tasks if task is not asyncio.current_task()]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    def _require_writer(self) -> asyncio.StreamWriter:
        if not self._connected or self._writer is None:
            raise MqttConnectionError("not connected")
        return self._writer

    def _start_task(self, coro: Coroutine[Any, Any, None], name: str) -> None:
        task = self._task_factory(coro, f"shark_local mqtt {name} {self.host}")
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    def _send(self, data: bytes) -> None:
        writer = self._writer
        if writer is not None and not writer.is_closing():
            writer.write(data)

    async def _read_loop(self, reader: asyncio.StreamReader) -> None:
        error: Exception | None = None
        try:
            while True:
                first, body = await _read_packet(reader)
                self._last_received = time.monotonic()
                self._handle_packet(first, body)
        except (OSError, EOFError, MqttError) as err:
            error = err
        except Exception as err:
            _LOGGER.exception("Unexpected error reading from %s", self.host)
            error = err
        self._connection_lost(error or MqttConnectionError("connection closed"))

    async def _keepalive_loop(self) -> None:
        interval = max(1.0, self.keepalive / 2)
        while self._connected:
            await asyncio.sleep(interval)
            if time.monotonic() - self._last_received > self.keepalive * 1.5:
                self._connection_lost(MqttConnectionError("keepalive timeout"))
                return
            self._send(_PINGREQ)

    def _handle_packet(self, first: int, body: bytes) -> None:
        packet_type = first >> 4
        if packet_type == _TYPE_PUBLISH:
            self._handle_publish(first, body)
        elif packet_type == _TYPE_SUBACK:
            if len(body) >= 2:
                packet_id = struct.unpack_from("!H", body)[0]
                future = self._pending.get(packet_id)
                if future is not None and not future.done():
                    future.set_result(list(body[2:]))
        elif packet_type == _TYPE_PUBREL:
            self._send(_packet(_PUBCOMP, body[:2]))
        elif packet_type != _TYPE_PINGRESP:
            _LOGGER.debug(
                "Ignoring MQTT packet type %s from %s", packet_type, self.host
            )

    def _handle_publish(self, first: int, body: bytes) -> None:
        qos = (first >> 1) & 0x03
        if len(body) < 2:
            raise MqttError("malformed PUBLISH")
        topic_end = 2 + struct.unpack_from("!H", body)[0]
        topic = body[2:topic_end].decode("utf-8", "replace")
        offset = topic_end
        if qos:
            packet_id = body[offset : offset + 2]
            offset += 2
            self._send(_packet(_PUBACK if qos == 1 else _PUBREC, packet_id))
        try:
            self._on_message(topic, body[offset:])
        except Exception:
            _LOGGER.exception("Error handling message on %s", topic)

    def _connection_lost(self, error: Exception | None) -> None:
        was_connected = self._connected
        self._connected = False
        current = asyncio.current_task()
        for task in list(self._tasks):
            if task is not current:
                task.cancel()
        for future in self._pending.values():
            if not future.done():
                future.set_exception(MqttConnectionError("connection lost"))
        self._pending.clear()
        if self._writer is not None:
            self._writer.close()
            self._writer = None
        if was_connected and not self._closing and self._on_disconnect is not None:
            self._on_disconnect(error)


async def _close_writer(writer: asyncio.StreamWriter) -> None:
    writer.close()
    with contextlib.suppress(Exception):
        async with asyncio.timeout(2):
            await writer.wait_closed()
