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
    encode_payload,
    encode_protobuf,
    is_valid_payload,
    parse_device_info,
    parse_status,
    power_payload,
    start_payload,
)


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


def test_payloads_match_recorded_app_commands() -> None:
    """Built payloads are byte for byte what the Shark app sends."""
    assert PAYLOAD_START == b"OgQKAhBLgAEJ"
    assert PAYLOAD_RETURN_TO_BASE == b"OgQKAhAygAER"
    assert start_payload(75) == PAYLOAD_START
    assert power_payload(100) == b"OgQKAhBk"
    assert power_payload(50) == b"OgQKAhAy"
    assert power_payload(75) == b"OgQKAhBL"
    assert decode_payload(start_payload(100)) == {7: {1: {2: 100}}, 16: 9}


def test_encode_round_trip() -> None:
    """Encoding and decoding give back the same message."""
    message = {1: 300, 2: {3: "abc", 4: [1, 2]}, 5: b"\xff\xfe"}
    assert decode_protobuf(encode_protobuf(message)) == {
        1: 300,
        2: {3: "616263", 4: [1, 2]},
        5: "fffe",
    }
    assert encode_payload({8: {1: 3}}) == PAYLOAD_STATUS_REQUEST


def test_parse_status_power_level() -> None:
    """The suction power of a running job is read from field 16.3."""
    cleaning = parse_status(_b64({4: 6, 9: {8: 90}, 16: {2: 3, 3: 100}}))
    assert cleaning is not None and cleaning.power_level == 100
    docked = parse_status(_b64({4: 14, 9: {8: 90}, 16: {1: "", 3: 0, 17: 2}}))
    assert docked is not None and docked.power_level is None
    assert cleaning != parse_status(_b64({4: 6, 9: {8: 90}, 16: {3: 50}}))


def test_parse_device_info() -> None:
    """The device info message of the robot's cloud module is parsed."""
    recorded = (
        b"UjIyH1NoYXJrX1JWMjUwMEFXRi1FVS1mNDNjM2IwZGY0YWI6D0FDMDAwVzAzMTU1NDYxNA=="
    )
    info = parse_device_info(recorded)
    assert info is not None
    assert info.model == "RV2500AWF-EU"
    assert info.serial_number == "AC000W031554614"

    other_name = parse_device_info(_b64({10: {6: "Robot X"}}))
    assert other_name is not None
    assert other_name.model == "Robot X"
    assert other_name.serial_number is None


@pytest.mark.parametrize(
    "payload",
    [
        PAYLOAD_STATUS_REQUEST,
        b"SAE=",
        b"not base64!",
        _b64({10: 1}),
        _b64({10: {1: 5}}),
        base64.b64encode(b"\x52\x02\x32\x01"),  # truncated inner field
        _b64({10: {6: b"\xff\xfe"}}),  # not UTF-8
    ],
)
def test_parse_device_info_rejects(payload: bytes) -> None:
    """Other messages are not mistaken for device info."""
    assert parse_device_info(payload) is None
