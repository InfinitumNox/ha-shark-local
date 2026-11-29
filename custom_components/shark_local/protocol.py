"""Wire protocol of the robot's local MQTT interface.

Supported Shark robots run a small MQTT broker on TCP port 1883 without
authentication. The robot firmware takes commands on ``/qfeel/PbInput`` and
publishes its state on ``/qfeel/PbOutput``. Every payload is the base64 text of
a protobuf message.

The message definitions are not public, so messages are decoded without a
schema. The field numbers and command payloads below come from the sharklocal
project (https://github.com/sharkiqlibs/sharklocal) and were checked against
real robots.
"""

from __future__ import annotations

import base64
import binascii
from dataclasses import dataclass, field
import struct
from typing import Any

COMMAND_TOPIC = "/qfeel/PbInput"
STATUS_TOPIC = "/qfeel/PbOutput"

# Command payloads, sent as they are.
PAYLOAD_START = b"OgQKAhBLgAEJ"  # {7: {1: {2: 75}}, 16: 9}
PAYLOAD_RETURN_TO_BASE = b"OgQKAhAygAER"  # {7: {1: {2: 50}}, 16: 17}
PAYLOAD_STATUS_REQUEST = b"QgIIAw=="  # {8: {1: 3}}

# Fields of the status message.
FIELD_MODE = 4
FIELD_BATTERY = 9
BATTERY_FIELD_CHARGING_STATE = 1
BATTERY_FIELD_LEVEL = 8

# Operating modes (field 4).
MODE_CLEANING = 6
MODE_RETURNING = 7
MODE_DOCKING = 13
MODE_DOCKED = 14
KNOWN_MODES = frozenset({MODE_CLEANING, MODE_RETURNING, MODE_DOCKING, MODE_DOCKED})

# Charging states (field 9.1).
CHARGING_STATE_CHARGING_ON_DOCK = 3

_MAX_DEPTH = 8


class DecodeError(ValueError):
    """Raised when a payload is not valid protobuf."""


def _read_varint(data: bytes, pos: int) -> tuple[int, int]:
    """Read a varint starting at pos and return (value, next position)."""
    result = 0
    shift = 0
    while True:
        if pos >= len(data):
            raise DecodeError("truncated varint")
        byte = data[pos]
        pos += 1
        result |= (byte & 0x7F) << shift
        if not byte & 0x80:
            return result, pos
        shift += 7
        if shift > 63:
            raise DecodeError("varint too long")


def decode_protobuf(data: bytes, _depth: int = 0) -> dict[int, Any]:
    """Decode protobuf wire format without a schema.

    Varints and fixed-width numbers become ints. Length-delimited fields become
    nested dicts when they parse as a message and hex strings otherwise.
    Repeated fields become lists.
    """
    out: dict[int, Any] = {}
    pos = 0
    while pos < len(data):
        tag, pos = _read_varint(data, pos)
        number, wire_type = tag >> 3, tag & 0x07
        if number == 0:
            raise DecodeError("field number 0")
        value: Any
        if wire_type == 0:
            value, pos = _read_varint(data, pos)
        elif wire_type == 1:
            if pos + 8 > len(data):
                raise DecodeError("truncated fixed64")
            value = struct.unpack_from("<Q", data, pos)[0]
            pos += 8
        elif wire_type == 2:
            length, pos = _read_varint(data, pos)
            if pos + length > len(data):
                raise DecodeError("truncated field")
            value = _decode_bytes(data[pos : pos + length], _depth)
            pos += length
        elif wire_type == 5:
            if pos + 4 > len(data):
                raise DecodeError("truncated fixed32")
            value = struct.unpack_from("<I", data, pos)[0]
            pos += 4
        else:
            raise DecodeError(f"unsupported wire type {wire_type}")
        if number in out:
            previous = out[number]
            out[number] = (
                [*previous, value] if isinstance(previous, list) else [previous, value]
            )
        else:
            out[number] = value
    return out


def _decode_bytes(chunk: bytes, depth: int) -> Any:
    """Decode a length-delimited value as a nested message if possible."""
    if chunk and depth < _MAX_DEPTH:
        try:
            return decode_protobuf(chunk, depth + 1)
        except DecodeError:
            pass
    return chunk.hex()


def decode_payload(payload: bytes) -> dict[int, Any]:
    """Decode a base64 text payload as used on the robot's topics."""
    try:
        data = base64.b64decode(payload, validate=True)
    except (binascii.Error, ValueError) as err:
        raise DecodeError("payload is not base64") from err
    return decode_protobuf(data)


def is_valid_payload(payload: str) -> bool:
    """Return True if payload is base64 text of a protobuf message."""
    try:
        decode_payload(payload.encode("ascii"))
    except (DecodeError, UnicodeEncodeError):
        return False
    return bool(payload)


@dataclass(frozen=True, slots=True)
class SharkStatus:
    """State reported by the robot, reduced to fields with a known meaning."""

    mode: int
    battery_level: int | None
    charging_state: int
    raw: dict[int, Any] = field(default_factory=dict, compare=False, repr=False)

    @property
    def is_charging(self) -> bool:
        """Return True while the robot charges on its dock."""
        return self.charging_state == CHARGING_STATE_CHARGING_ON_DOCK


def parse_status(payload: bytes) -> SharkStatus | None:
    """Return the status in a /qfeel/PbOutput payload, None for other messages."""
    try:
        raw = decode_payload(payload)
    except DecodeError:
        return None
    battery = raw.get(FIELD_BATTERY)
    if not isinstance(battery, dict):
        return None
    # Protobuf leaves out fields that hold their default value (0).
    mode = raw.get(FIELD_MODE, 0)
    charging_state = battery.get(BATTERY_FIELD_CHARGING_STATE, 0)
    if not isinstance(mode, int) or not isinstance(charging_state, int):
        return None
    level = battery.get(BATTERY_FIELD_LEVEL)
    if not isinstance(level, int) or not 0 <= level <= 100:
        level = None
    return SharkStatus(
        mode=mode, battery_level=level, charging_state=charging_state, raw=raw
    )
