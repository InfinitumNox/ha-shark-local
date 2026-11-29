"""Tests for the protocol helpers."""

from __future__ import annotations

import base64

import pytest

from custom_components.shark_local.protocol import (
    PAYLOAD_RETURN_TO_BASE,
    PAYLOAD_START,
    PAYLOAD_STATUS_REQUEST,
    DecodeError,
    decode_payload,
    decode_protobuf,
    is_valid_payload,
    parse_status,
)

from .fake_robot import encode_protobuf


def _b64(fields: dict) -> bytes:
    return base64.b64encode(encode_protobuf(fields))


def test_command_payloads() -> None:
    """The fixed payloads decode to the documented messages."""
    assert decode_payload(PAYLOAD_START) == {7: {1: {2: 75}}, 16: 9}
    assert decode_payload(PAYLOAD_RETURN_TO_BASE) == {7: {1: {2: 50}}, 16: 17}
    assert decode_payload(PAYLOAD_STATUS_REQUEST) == {8: {1: 3}}


def test_parse_status_real_message() -> None:
    """A status as sent by an RV2500AWF-EU at the dock."""
    raw = {
        1: 3485730,
        2: 71,
        4: 14,
        9: {8: 100, 9: 0, 11: 20},
        10: 1,
        16: {1: "", 17: 2, 19: ""},
        35: 2,
        36: 2,
    }
    status = parse_status(_b64(raw))
    assert status is not None
    assert status.mode == 14
    assert status.battery_level == 100
    assert status.charging_state == 0
    assert not status.is_charging
    assert status.raw[2] == 71


def test_parse_status_defaults_and_equality() -> None:
    """Missing fields mean 0, and the sequence number does not count."""
    first = parse_status(_b64({1: 1, 9: {8: 55}}))
    second = parse_status(_b64({1: 2, 4: 0, 9: {1: 0, 8: 55}}))
    assert first is not None and second is not None
    assert first.mode == 0
    assert first == second
    charging = parse_status(_b64({4: 14, 9: {1: 3, 8: 55}}))
    assert charging is not None and charging.is_charging


@pytest.mark.parametrize(
    "payload",
    [
        b"not base64!",
        _b64({1: 5, 2: 71}),  # no battery block: not a status message
        _b64({9: 5}),  # battery is not a nested message
        base64.b64encode(b"\x08"),  # truncated varint
    ],
)
def test_parse_status_rejects(payload: bytes) -> None:
    """Payloads that are not status messages give None."""
    assert parse_status(payload) is None


def test_battery_out_of_range() -> None:
    """Battery values outside 0-100 are treated as unknown."""
    status = parse_status(_b64({4: 6, 9: {8: 250}}))
    assert status is not None
    assert status.battery_level is None


def test_decode_wire_types() -> None:
    """Fixed-width numbers, bytes and repeated fields decode."""
    data = (
        bytes([0x09])
        + (5).to_bytes(8, "little")  # field 1, fixed64
        + bytes([0x15])
        + (7).to_bytes(4, "little")  # field 2, fixed32
        + bytes([0x1A, 0x02, 0xFF, 0xFF])  # field 3, bytes that are no message
        + bytes([0x20, 0x01, 0x20, 0x02])  # field 4 twice
    )
    assert decode_protobuf(data) == {1: 5, 2: 7, 3: "ffff", 4: [1, 2]}


@pytest.mark.parametrize(
    "data",
    [
        bytes([0x0B]),
        bytes([0x09, 0x00]),
        bytes([0x15, 0x00]),
        bytes([0x1A, 0x05, 0x00]),
        bytes([0x00]),
    ],
)
def test_decode_errors(data: bytes) -> None:
    """Broken messages raise DecodeError."""
    with pytest.raises(DecodeError):
        decode_protobuf(data)


def test_is_valid_payload() -> None:
    """Only base64 protobuf text is accepted as raw payload."""
    assert is_valid_payload(PAYLOAD_START.decode())
    assert not is_valid_payload("")
    assert not is_valid_payload("äöü")
    assert not is_valid_payload("%%%")
