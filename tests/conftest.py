"""Fixtures for Shark Local tests."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator, Awaitable, Callable
import time

from homeassistant.const import CONF_HOST, CONF_PORT
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.shark_local.const import DOMAIN

from .fake_robot import FakeRobot

MAC = "f4:3c:3b:0d:f4:ab"


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations: None) -> None:
    """Load custom integrations in every test."""


@pytest.fixture
async def robot(socket_enabled: None) -> AsyncGenerator[FakeRobot]:
    """Start a fake robot on a free local port."""
    fake = FakeRobot()
    await fake.start()
    yield fake
    await fake.stop()


@pytest.fixture
def mock_entry(robot: FakeRobot) -> MockConfigEntry:
    """Return a config entry that points at the fake robot."""
    return MockConfigEntry(
        domain=DOMAIN,
        title="Shark",
        unique_id=MAC,
        data={CONF_HOST: "127.0.0.1", CONF_PORT: robot.port},
    )


async def wait_for(
    condition: Callable[[], bool | Awaitable[bool]], timeout: float = 5.0
) -> None:
    """Wait until condition() is true, letting the event loop run."""
    deadline = time.monotonic() + timeout
    while True:
        result = condition()
        if not isinstance(result, bool):
            result = await result
        if result:
            return
        if time.monotonic() > deadline:
            raise AssertionError("condition not met in time")
        await asyncio.sleep(0.02)
