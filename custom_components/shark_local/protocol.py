"""Wire protocol of the robot's local MQTT interface.

Supported Shark robots run a small MQTT broker on TCP port 1883 without
authentication. The robot firmware takes commands on ``/qfeel/PbInput`` and
publishes its state on ``/qfeel/PbOutput``. Every payload is the base64 text of
a protobuf message.

The message definitions are not public, so messages are decoded without a
schema. The start, return and status payloads come from the sharklocal project
(https://github.com/sharkiqlibs/sharklocal). The suction power commands and the
device info message were recorded from the Shark app on an RV2500AWF-EU.

A command looks like ``{7: {1: {2: power}}, 16: operation}``: field 7.1.2 is the
suction power in percent and field 16 says what to do. Without field 16 the
command only changes the suction power of a running job.
"""

from __future__ import annotations

import base64
import binascii
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
import re
import struct
from typing import Any

COMMAND_TOPIC = "/qfeel/PbInput"
STATUS_TOPIC = "/qfeel/PbOutput"

# Suction power in percent (command field 7.1.2), as offered by the Shark app.
POWER_ECO = 50
POWER_NORMAL = 75
POWER_MAX = 100
POWER_LEVELS: dict[str, int] = {
    "Eco": POWER_ECO,
    "Normal": POWER_NORMAL,
    "Max": POWER_MAX,
}
POWER_NAMES: dict[int, str] = {level: name for name, level in POWER_LEVELS.items()}

# Operations (command field 16).
OPERATION_START = 9
OPERATION_RETURN_TO_BASE = 17

# Fields of the status message.
FIELD_MODE = 4
FIELD_BATTERY = 9
FIELD_JOB = 16
BATTERY_FIELD_CHARGING_STATE = 1
BATTERY_FIELD_LEVEL = 8
JOB_FIELD_POWER = 3

# Device info, sent on the command topic by the robot's own cloud module.
FIELD_DEVICE_INFO = 10
DEVICE_INFO_FIELD_NAME = 6
DEVICE_INFO_FIELD_SERIAL = 7

# Operating modes (field 4).
MODE_CLEANING = 6
MODE_RETURNING = 7
MODE_DOCKING = 13
MODE_DOCKED = 14
KNOWN_MODES = frozenset({MODE_CLEANING, MODE_RETURNING, MODE_DOCKING, MODE_DOCKED})

# Charging states (field 9.1).
CHARGING_STATE_CHARGING_ON_DOCK = 3

_MAX_DEPTH = 8
_NAME_PATTERN = re.compile(r"^Shark_(?P<model>.+)-[0-9a-f]{12}$", re.IGNORECASE)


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


def iter_fields(data: bytes) -> Iterator[tuple[int, int, int | bytes]]:
    """Yield (field number, wire type, value) for each field of a message.

    Length-delimited values are returned as raw bytes.
    """
    pos = 0
    while pos < len(data):
        tag, pos = _read_varint(data, pos)
        number, wire_type = tag >> 3, tag & 0x07
        if number == 0:
            raise DecodeError("field number 0")
        value: int | bytes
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
            value = data[pos : pos + length]
            pos += length
        elif wire_type == 5:
            if pos + 4 > len(data):
                raise DecodeError("truncated fixed32")
            value = struct.unpack_from("<I", data, pos)[0]
            pos += 4
        else:
            raise DecodeError(f"unsupported wire type {wire_type}")
        yield number, wire_type, value


def decode_protobuf(data: bytes, _depth: int = 0) -> dict[int, Any]:
    """Decode protobuf wire format without a schema.

    Varints and fixed-width numbers become ints. Length-delimited fields become
    nested dicts when they parse as a message and hex strings otherwise.
    Repeated fields become lists.
    """
    out: dict[int, Any] = {}
    for number, _wire_type, raw_value in iter_fields(data):
        value = (
            _decode_bytes(raw_value, _depth)
            if isinstance(raw_value, bytes)
            else raw_value
        )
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


def _encode_varint(value: int) -> bytes:
    out = bytearray()
    while True:
        byte = value & 0x7F
        value >>= 7
        out.append(byte | (0x80 if value else 0))
        if not value:
            return bytes(out)


def encode_protobuf(fields: Mapping[int, Any]) -> bytes:
    """Encode ints, bytes, strings and nested mappings as protobuf."""
    out = bytearray()
    for number, value in fields.items():
        for item in value if isinstance(value, list) else [value]:
            if isinstance(item, Mapping):
                body = encode_protobuf(item)
            elif isinstance(item, (bytes, str)):
                body = item.encode() if isinstance(item, str) else item
            else:
                out += _encode_varint(number << 3) + _encode_varint(item)
                continue
            out += _encode_varint(number << 3 | 2) + _encode_varint(len(body)) + body
    return bytes(out)


def encode_payload(fields: Mapping[int, Any]) -> bytes:
    """Encode a message as base64 text, ready to publish."""
    return base64.b64encode(encode_protobuf(fields))


def power_payload(level: int) -> bytes:
    """Return the command that changes the suction power of a running job."""
    return encode_payload({7: {1: {2: level}}})


def start_payload(level: int = POWER_NORMAL) -> bytes:
    """Return the command that starts cleaning with the given suction power."""
    return encode_payload({7: {1: {2: level}}, 16: OPERATION_START})


# Ready-made payloads. The Shark app sends the return command with power 50.
PAYLOAD_START = start_payload(POWER_NORMAL)  # b"OgQKAhBLgAEJ"
PAYLOAD_RETURN_TO_BASE = encode_payload(
    {7: {1: {2: POWER_ECO}}, 16: OPERATION_RETURN_TO_BASE}
)  # b"OgQKAhAygAER"
PAYLOAD_STATUS_REQUEST = b"QgIIAw=="  # {8: {1: 3}}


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
    power_level: int | None = None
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
    job = raw.get(FIELD_JOB)
    power = job.get(JOB_FIELD_POWER) if isinstance(job, dict) else None
    return SharkStatus(
        mode=mode,
        battery_level=level,
        charging_state=charging_state,
        power_level=power if isinstance(power, int) and power > 0 else None,
        raw=raw,
    )


@dataclass(frozen=True, slots=True)
class SharkDeviceInfo:
    """Model and serial number of the robot."""

    model: str | None
    serial_number: str | None


def parse_device_info(payload: bytes) -> SharkDeviceInfo | None:
    """Return the device info in a /qfeel/PbInput payload, None for other messages.

    The robot's cloud module sends this message when it starts, for example
    ``{10: {6: "Shark_RV2500AWF-EU-f43c3b0df4ab", 7: "AC000W031554614"}}``.
    """
    try:
        data = base64.b64decode(payload, validate=True)
        info = next(
            (
                value
                for number, wire_type, value in iter_fields(data)
                if number == FIELD_DEVICE_INFO and wire_type == 2
            ),
            None,
        )
        if not isinstance(info, bytes):
            return None
        strings = {
            number: value.decode("utf-8")
            for number, wire_type, value in iter_fields(info)
            if wire_type == 2
            and isinstance(value, bytes)
            and number in (DEVICE_INFO_FIELD_NAME, DEVICE_INFO_FIELD_SERIAL)
        }
    except ValueError:  # base64, protobuf and UTF-8 errors
        return None
    name = strings.get(DEVICE_INFO_FIELD_NAME) or None
    serial_number = strings.get(DEVICE_INFO_FIELD_SERIAL) or None
    if name is None and serial_number is None:
        return None
    model = name
    if name is not None and (match := _NAME_PATTERN.match(name)):
        model = match.group("model")
    return SharkDeviceInfo(model=model, serial_number=serial_number)
