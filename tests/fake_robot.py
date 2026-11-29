"""A tiny MQTT broker that behaves like a Shark robot, for tests."""

from __future__ import annotations

import asyncio
import base64
import struct
from typing import Any

from custom_components.shark_local.protocol import (
    COMMAND_TOPIC,
    PAYLOAD_RETURN_TO_BASE,
    PAYLOAD_START,
    PAYLOAD_STATUS_REQUEST,
    STATUS_TOPIC,
)


def _varint(value: int) -> bytes:
    out = bytearray()
    while True:
        byte = value & 0x7F
        value >>= 7
        out.append(byte | (0x80 if value else 0))
        if not value:
            return bytes(out)


def encode_protobuf(fields: dict[int, Any]) -> bytes:
    """Encode ints, bytes, strings and nested dicts as protobuf."""
    out = bytearray()
    for number, value in fields.items():
        for item in value if isinstance(value, list) else [value]:
            if isinstance(item, dict):
                body = encode_protobuf(item)
            elif isinstance(item, (bytes, str)):
                body = item.encode() if isinstance(item, str) else item
            else:
                out += _varint(number << 3) + _varint(item)
                continue
            out += _varint(number << 3 | 2) + _varint(len(body)) + body
    return bytes(out)


def _length(value: int) -> bytes:
    out = bytearray()
    while True:
        byte = value % 128
        value //= 128
        out.append(byte | (0x80 if value else 0))
        if not value:
            return bytes(out)


def _packet(first: int, body: bytes) -> bytes:
    return bytes((first,)) + _length(len(body)) + body


def publish_packet(
    topic: str, payload: bytes, *, retain: bool = False, qos: int = 0
) -> bytes:
    """Build a PUBLISH packet as a broker would send it."""
    data = topic.encode()
    body = struct.pack("!H", len(data)) + data
    if qos:
        body += b"\x00\x2a"
    return _packet(0x30 | (qos << 1) | int(retain), body + payload)


async def _read_packet(reader: asyncio.StreamReader) -> tuple[int, bytes]:
    first = (await reader.readexactly(1))[0]
    length = 0
    shift = 0
    while True:
        byte = (await reader.readexactly(1))[0]
        length |= (byte & 0x7F) << shift
        if not byte & 0x80:
            break
        shift += 7
    return first, await reader.readexactly(length) if length else b""


class _Client:
    def __init__(self, writer: asyncio.StreamWriter) -> None:
        self.writer = writer
        self.topics: set[str] = set()
        self.client_id = ""


class FakeRobot:
    """Answers like a Shark robot's built-in broker."""

    def __init__(self) -> None:
        self.mode = 14
        self.battery = 100
        self.charging_state = 0
        self.sequence = 3485730
        self.port = 0
        self.connack_code = 0
        self.answer_status = True
        self.answer_ping = True
        self.retain_status = True
        self.refuse_subscriptions = False
        self.commands: list[bytes] = []
        self.client_ids: list[str] = []
        self._clients: set[_Client] = set()
        self._handlers: set[asyncio.Task[Any]] = set()
        self._server: asyncio.Server | None = None

    @property
    def connected_clients(self) -> int:
        """Return the number of open client connections."""
        return len(self._clients)

    async def start(self, port: int = 0) -> None:
        """Start listening on 127.0.0.1."""
        self._server = await asyncio.start_server(self._handle, "127.0.0.1", port)
        self.port = self._server.sockets[0].getsockname()[1]

    async def stop(self) -> None:
        """Stop listening and drop every client."""
        if self._server is not None:
            self._server.close()
        await self.drop_clients()
        if self._server is not None:
            await self._server.wait_closed()
            self._server = None

    async def drop_clients(self) -> None:
        """Close all client connections, like a Wi-Fi drop."""
        for client in list(self._clients):
            client.writer.close()
        await asyncio.gather(*self._handlers, return_exceptions=True)

    def status_payload(self) -> bytes:
        """Return a status message like the one an RV2500AWF-EU sends."""
        self.sequence += 1
        battery: dict[int, Any] = {9: 0, 11: 20}
        if self.charging_state:
            battery[1] = self.charging_state
        if self.battery:
            battery[8] = self.battery
        fields: dict[int, Any] = {1: self.sequence, 2: 71}
        if self.mode:
            fields[4] = self.mode
        fields.update({9: battery, 10: 1, 16: {17: 2}, 35: 2, 36: 2})
        return base64.b64encode(encode_protobuf(fields))

    def publish(self, topic: str, payload: bytes, qos: int = 0) -> None:
        """Send a message to every client subscribed to topic."""
        for client in list(self._clients):
            if topic in client.topics:
                client.writer.write(publish_packet(topic, payload, qos=qos))

    def publish_status(self) -> None:
        """Push the current status."""
        self.publish(STATUS_TOPIC, self.status_payload())

    def _on_command(self, payload: bytes) -> None:
        self.commands.append(payload)
        if payload == PAYLOAD_STATUS_REQUEST:
            if self.answer_status:
                self.publish_status()
        elif payload == PAYLOAD_START:
            self.mode = 6
            self.charging_state = 0
            self.publish_status()
        elif payload == PAYLOAD_RETURN_TO_BASE:
            self.mode = 7
            self.publish_status()

    async def _handle(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        task = asyncio.current_task()
        assert task is not None
        self._handlers.add(task)
        client = _Client(writer)
        self._clients.add(client)
        try:
            while True:
                first, body = await _read_packet(reader)
                kind = first >> 4
                if kind == 1:  # CONNECT
                    id_start = 12
                    id_length = struct.unpack_from("!H", body, 10)[0]
                    client.client_id = body[id_start : id_start + id_length].decode()
                    self.client_ids.append(client.client_id)
                    writer.write(bytes((0x20, 2, 0, self.connack_code)))
                    if self.connack_code:
                        await writer.drain()
                        break
                elif kind == 8:  # SUBSCRIBE
                    pos = 2
                    codes = []
                    while pos < len(body):
                        topic_length = struct.unpack_from("!H", body, pos)[0]
                        topic = body[pos + 2 : pos + 2 + topic_length].decode()
                        pos += 3 + topic_length
                        if self.refuse_subscriptions:
                            codes.append(0x80)
                        else:
                            codes.append(0)
                            client.topics.add(topic)
                    writer.write(_packet(0x90, body[:2] + bytes(codes)))
                    if STATUS_TOPIC in client.topics and self.retain_status:
                        writer.write(
                            publish_packet(
                                STATUS_TOPIC, self.status_payload(), retain=True
                            )
                        )
                elif kind == 3:  # PUBLISH
                    topic_length = struct.unpack_from("!H", body)[0]
                    topic = body[2 : 2 + topic_length].decode()
                    payload = body[2 + topic_length :]
                    self.publish(topic, payload)
                    if topic == COMMAND_TOPIC:
                        self._on_command(payload)
                elif kind == 12:  # PINGREQ
                    if self.answer_ping:
                        writer.write(b"\xd0\x00")
                elif kind == 14:  # DISCONNECT
                    break
                await writer.drain()
        except (asyncio.IncompleteReadError, ConnectionError):
            pass
        finally:
            self._clients.discard(client)
            writer.close()
            self._handlers.discard(task)
