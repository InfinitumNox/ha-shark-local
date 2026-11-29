"""Connection handling and state for one robot."""

from __future__ import annotations

import asyncio
from collections import deque
from collections.abc import Coroutine
from dataclasses import dataclass
import logging
import time
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_HOST, CONF_PORT
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .const import (
    CONNECT_TIMEOUT,
    DEFAULT_PORT,
    DOMAIN,
    ISSUE_URL,
    STALE_AFTER,
    STATUS_TIMEOUT,
    UPDATE_INTERVAL,
)
from .mqtt import SUBACK_FAILURE, MqttClient, MqttError
from .protocol import (
    COMMAND_TOPIC,
    KNOWN_MODES,
    PAYLOAD_STATUS_REQUEST,
    STATUS_TOPIC,
    DecodeError,
    SharkStatus,
    decode_payload,
    parse_status,
)

_LOGGER = logging.getLogger(__name__)

# Messages the robot's own cloud module sends all the time; not worth logging.
_QUIET_PAYLOADS = frozenset({PAYLOAD_STATUS_REQUEST, b"SAE="})

type SharkLocalConfigEntry = ConfigEntry[SharkLocalCoordinator]


@dataclass(slots=True)
class RecordedMessage:
    """A message seen on the robot's broker, kept for diagnostics."""

    received: float
    topic: str
    payload: bytes


def describe_payload(payload: bytes) -> Any:
    """Return a readable form of a payload for logs and diagnostics."""
    try:
        return decode_payload(payload)
    except DecodeError:
        return payload[:200].decode("utf-8", "replace")


class SharkLocalCoordinator(DataUpdateCoordinator[SharkStatus]):
    """Keep one MQTT connection to the robot and track its status.

    The robot pushes its status on every change (and its cloud module asks for
    it every few seconds), so updates arrive without polling. The regular
    refresh asks for a status as a fallback and reconnects if needed.
    """

    config_entry: SharkLocalConfigEntry

    def __init__(self, hass: HomeAssistant, entry: SharkLocalConfigEntry) -> None:
        """Initialize the coordinator."""
        self.host: str = entry.data[CONF_HOST]
        self.port: int = entry.data.get(CONF_PORT, DEFAULT_PORT)
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=f"{DOMAIN} {self.host}",
            update_interval=UPDATE_INTERVAL,
            always_update=False,
        )
        self.client = MqttClient(
            self.host,
            self.port,
            f"ha-shark-local-{entry.entry_id[-8:]}",
            on_message=self._handle_message,
            on_disconnect=self._handle_disconnect,
            task_factory=self._create_task,
        )
        self.recent_messages: deque[RecordedMessage] = deque(maxlen=50)
        self.recent_commands: deque[RecordedMessage] = deque(maxlen=20)
        self.seen_modes: dict[int, float] = {}
        self.last_raw: dict[int, Any] | None = None
        self._status_waiters: list[asyncio.Future[SharkStatus]] = []
        self._last_status_at: float | None = None
        self._connect_lock = asyncio.Lock()
        self._stopping = False

    @callback
    def _create_task(
        self, coro: Coroutine[Any, Any, None], name: str
    ) -> asyncio.Task[None]:
        return self.config_entry.async_create_background_task(self.hass, coro, name)

    async def _async_update_data(self) -> SharkStatus:
        """Make sure we are connected and ask the robot for its status."""
        try:
            await self._async_ensure_connected()
            return await self._async_request_status()
        except TimeoutError as err:
            if self.data is not None and self.client.is_connected and self._is_fresh():
                return self.data
            raise self._update_failed(err) from err
        except MqttError as err:
            raise self._update_failed(err) from err

    def _update_failed(self, err: Exception) -> UpdateFailed:
        return UpdateFailed(
            translation_domain=DOMAIN,
            translation_key="update_failed",
            translation_placeholders={
                "host": self.host,
                "error": str(err) or type(err).__name__,
            },
        )

    def _is_fresh(self) -> bool:
        return (
            self._last_status_at is not None
            and time.monotonic() - self._last_status_at < STALE_AFTER
        )

    async def _async_ensure_connected(self) -> None:
        async with self._connect_lock:
            if self.client.is_connected:
                return
            await self.client.connect(CONNECT_TIMEOUT)
            try:
                granted = await self.client.subscribe([STATUS_TOPIC, COMMAND_TOPIC])
            except (MqttError, TimeoutError):
                await self.client.disconnect()
                raise
            if not granted or granted[0] == SUBACK_FAILURE:
                await self.client.disconnect()
                raise MqttError(f"the robot refused the subscription to {STATUS_TOPIC}")
            _LOGGER.debug("Connected to %s:%s", self.host, self.port)

    async def _async_request_status(self) -> SharkStatus:
        future: asyncio.Future[SharkStatus] = self.hass.loop.create_future()
        self._status_waiters.append(future)
        try:
            await self.client.publish(COMMAND_TOPIC, PAYLOAD_STATUS_REQUEST)
            async with asyncio.timeout(STATUS_TIMEOUT):
                return await future
        finally:
            self._status_waiters.remove(future)
            if not future.done():
                future.cancel()
            elif not future.cancelled():
                future.exception()  # mark a stored exception as retrieved

    @callback
    def _handle_message(self, topic: str, payload: bytes) -> None:
        self.recent_messages.append(RecordedMessage(time.time(), topic, payload))
        if topic != STATUS_TOPIC:
            if payload not in _QUIET_PAYLOADS:
                # Commands from the Shark app pass through here, which helps
                # to learn the ones this integration does not support yet.
                self.recent_commands.append(
                    RecordedMessage(time.time(), topic, payload)
                )
                if _LOGGER.isEnabledFor(logging.DEBUG):
                    _LOGGER.debug("Message on %s: %s", topic, describe_payload(payload))
            return
        status = parse_status(payload)
        if status is None:
            _LOGGER.debug("Other message on %s: %s", topic, describe_payload(payload))
            return
        self._last_status_at = time.monotonic()
        self.last_raw = status.raw
        if status.mode not in self.seen_modes:
            self.seen_modes[status.mode] = time.time()
            if status.mode not in KNOWN_MODES:
                _LOGGER.info(
                    "The robot reported operating mode %s, which this integration "
                    "does not know yet. Please report it at %s together with what "
                    "the robot was doing at that moment",
                    status.mode,
                    ISSUE_URL,
                )
        for waiter in self._status_waiters:
            if not waiter.done():
                waiter.set_result(status)
        if status != self.data or not self.last_update_success:
            self.async_set_updated_data(status)

    @callback
    def _handle_disconnect(self, error: Exception | None) -> None:
        if self._stopping:
            return
        _LOGGER.debug("Connection to %s lost: %s", self.host, error)
        for waiter in self._status_waiters:
            if not waiter.done():
                waiter.set_exception(MqttError("connection lost"))
        # Reconnect right away; entities only become unavailable if that fails.
        self.config_entry.async_create_background_task(
            self.hass,
            self.async_request_refresh(),
            f"{DOMAIN} reconnect {self.host}",
            eager_start=False,
        )

    async def async_send_command(self, payload: bytes) -> None:
        """Send a command payload to the robot."""
        try:
            await self._async_ensure_connected()
            await self.client.publish(COMMAND_TOPIC, payload)
        except (MqttError, TimeoutError) as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="command_failed",
                translation_placeholders={"host": self.host, "error": str(err)},
            ) from err

    async def async_shutdown(self) -> None:
        """Stop refreshing and close the connection."""
        self._stopping = True
        await super().async_shutdown()
        await self.client.disconnect()
