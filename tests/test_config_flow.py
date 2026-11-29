"""Tests for the config flow."""

from __future__ import annotations

from collections.abc import Generator
from unittest.mock import AsyncMock, patch

from homeassistant.config_entries import SOURCE_USER
from homeassistant.const import CONF_HOST, CONF_PORT
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.shark_local.config_flow import get_mac_from_arp
from custom_components.shark_local.const import DOMAIN

from .conftest import MAC, wait_for
from .fake_robot import FakeRobot

FLOW = "custom_components.shark_local.config_flow"


@pytest.fixture
def flow_robot(robot: FakeRobot) -> Generator[FakeRobot]:
    """Point the flow at the fake robot and skip the entry setup."""
    with (
        patch(f"{FLOW}.DEFAULT_PORT", robot.port),
        patch(f"{FLOW}.STATUS_TIMEOUT", 0.5),
        patch(f"{FLOW}.get_mac_from_arp", return_value=MAC),
        patch(
            "custom_components.shark_local.async_setup_entry",
            AsyncMock(return_value=True),
        ),
    ):
        yield robot


async def test_user_flow(hass: HomeAssistant, flow_robot: FakeRobot) -> None:
    """A robot that answers is added with its MAC address as unique ID."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {}
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_HOST: " 127.0.0.1 "}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Shark"
    assert result["data"] == {CONF_HOST: "127.0.0.1", CONF_PORT: flow_robot.port}
    assert result["result"].unique_id == MAC
    await wait_for(lambda: flow_robot.connected_clients == 0)
    assert flow_robot.commands == [b"QgIIAw=="]


async def test_user_flow_without_mac(
    hass: HomeAssistant, flow_robot: FakeRobot
) -> None:
    """Without a MAC address the entry has no unique ID."""
    with patch(f"{FLOW}.get_mac_from_arp", return_value=None):
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": SOURCE_USER}
        )
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_HOST: "127.0.0.1"}
        )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id is None


async def test_cannot_connect_then_recover(
    hass: HomeAssistant, flow_robot: FakeRobot, unused_tcp_port: int
) -> None:
    """A closed port shows cannot_connect; the form can be sent again."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    with patch(f"{FLOW}.DEFAULT_PORT", unused_tcp_port):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_HOST: "127.0.0.1"}
        )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "cannot_connect"}
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_HOST: "127.0.0.1"}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_not_supported(hass: HomeAssistant, flow_robot: FakeRobot) -> None:
    """A broker that never sends a status is not a supported robot."""
    flow_robot.answer_status = False
    flow_robot.retain_status = False
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_HOST: "127.0.0.1"}
    )
    assert result["errors"] == {"base": "not_supported"}
    await wait_for(lambda: flow_robot.connected_clients == 0)


async def test_subscription_refused(hass: HomeAssistant, flow_robot: FakeRobot) -> None:
    """A broker that refuses the status topic is not supported."""
    flow_robot.refuse_subscriptions = True
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_HOST: "127.0.0.1"}
    )
    assert result["errors"] == {"base": "not_supported"}


async def test_unexpected_error(hass: HomeAssistant, flow_robot: FakeRobot) -> None:
    """Unexpected exceptions show the unknown error."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    with patch(f"{FLOW}.async_probe_robot", side_effect=RuntimeError):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_HOST: "127.0.0.1"}
        )
    assert result["errors"] == {"base": "unknown"}


async def test_already_configured_updates_host(
    hass: HomeAssistant, flow_robot: FakeRobot
) -> None:
    """The same robot under a new IP address updates the existing entry."""
    entry = MockConfigEntry(
        domain=DOMAIN, unique_id=MAC, data={CONF_HOST: "192.0.2.10", CONF_PORT: 1883}
    )
    entry.add_to_hass(hass)
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_HOST: "127.0.0.1"}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert entry.data[CONF_HOST] == "127.0.0.1"


async def test_same_host_aborts(hass: HomeAssistant, flow_robot: FakeRobot) -> None:
    """A host that is already configured aborts right away."""
    MockConfigEntry(
        domain=DOMAIN, data={CONF_HOST: "127.0.0.1", CONF_PORT: 1883}
    ).add_to_hass(hass)
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_HOST: "127.0.0.1"}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


async def test_reconfigure(hass: HomeAssistant, flow_robot: FakeRobot) -> None:
    """The IP address can be changed."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=MAC,
        data={CONF_HOST: "192.0.2.10", CONF_PORT: flow_robot.port},
    )
    entry.add_to_hass(hass)
    result = await entry.start_reconfigure_flow(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reconfigure"
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_HOST: "127.0.0.1"}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert entry.data[CONF_HOST] == "127.0.0.1"


async def test_reconfigure_wrong_device(
    hass: HomeAssistant, flow_robot: FakeRobot
) -> None:
    """Another robot at the new address is rejected."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id="aa:bb:cc:dd:ee:ff",
        data={CONF_HOST: "192.0.2.10", CONF_PORT: flow_robot.port},
    )
    entry.add_to_hass(hass)
    result = await entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_HOST: "127.0.0.1"}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "wrong_device"
    assert entry.data[CONF_HOST] == "192.0.2.10"


async def test_reconfigure_cannot_connect(
    hass: HomeAssistant, flow_robot: FakeRobot, unused_tcp_port: int
) -> None:
    """Errors are shown in the reconfigure form."""
    entry = MockConfigEntry(
        domain=DOMAIN, unique_id=MAC, data={CONF_HOST: "192.0.2.10", CONF_PORT: 1883}
    )
    entry.add_to_hass(hass)
    result = await entry.start_reconfigure_flow(hass)
    with patch(f"{FLOW}.DEFAULT_PORT", unused_tcp_port):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_HOST: "127.0.0.1"}
        )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "cannot_connect"}


def test_get_mac_from_arp(tmp_path) -> None:
    """The ARP table is parsed; missing or incomplete entries give None."""
    table = tmp_path / "arp"
    table.write_text(
        "IP address       HW type     Flags       HW address            Mask     Device\n"
        "192.168.178.162  0x1         0x2         F4:3C:3B:0D:F4:AB     *        end0\n"
        "192.168.178.50   0x1         0x0         00:00:00:00:00:00     *        end0\n"
    )
    real_open = open

    def fake_open(path, *args, **kwargs):
        return real_open(table if path == "/proc/net/arp" else path, *args, **kwargs)

    with patch("builtins.open", fake_open):
        assert get_mac_from_arp("192.168.178.162") == MAC
        assert get_mac_from_arp("192.168.178.50") is None
        assert get_mac_from_arp("192.168.178.99") is None
    with patch("builtins.open", side_effect=OSError):
        assert get_mac_from_arp("192.168.178.162") is None
