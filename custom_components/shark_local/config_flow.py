"""Config flow for Shark Local."""

from __future__ import annotations

import asyncio
import logging
import secrets
from typing import Any

from homeassistant.config_entries import ConfigFlow, ConfigFlowResult
from homeassistant.const import CONF_HOST, CONF_PORT
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.device_registry import format_mac
import voluptuous as vol

from .const import CONNECT_TIMEOUT, DEFAULT_NAME, DEFAULT_PORT, DOMAIN, STATUS_TIMEOUT
from .mqtt import SUBACK_FAILURE, MqttClient, MqttConnectionError, MqttError
from .protocol import COMMAND_TOPIC, PAYLOAD_STATUS_REQUEST, STATUS_TOPIC, parse_status

_LOGGER = logging.getLogger(__name__)

STEP_SCHEMA = vol.Schema({vol.Required(CONF_HOST): str})


class CannotConnect(Exception):
    """Nothing answered on the MQTT port."""


class NotSupported(Exception):
    """Something answered, but not like a Shark robot."""


def get_mac_from_arp(ip_address: str) -> str | None:
    """Look up the MAC address of a host we just talked to (Linux only)."""
    try:
        with open("/proc/net/arp", encoding="ascii") as arp_table:
            next(arp_table, None)  # header
            for line in arp_table:
                parts = line.split()
                if (
                    len(parts) >= 4
                    and parts[0] == ip_address
                    and parts[3] != "00:00:00:00:00:00"
                ):
                    return format_mac(parts[3])
    except OSError:
        return None
    return None


async def async_probe_robot(hass: HomeAssistant, host: str, port: int) -> str | None:
    """Check that a Shark robot answers at host and return its MAC address if known."""
    status_received: asyncio.Future[None] = hass.loop.create_future()

    @callback
    def on_message(topic: str, payload: bytes) -> None:
        if (
            topic == STATUS_TOPIC
            and not status_received.done()
            and parse_status(payload) is not None
        ):
            status_received.set_result(None)

    client = MqttClient(
        host,
        port,
        f"ha-shark-local-setup-{secrets.token_hex(3)}",
        on_message=on_message,
        task_factory=lambda coro, name: hass.async_create_background_task(coro, name),
    )
    try:
        try:
            await client.connect(CONNECT_TIMEOUT)
        except MqttConnectionError as err:
            raise CannotConnect from err
        try:
            granted = await client.subscribe([STATUS_TOPIC])
            if granted[:1] == [SUBACK_FAILURE]:
                raise NotSupported
            await client.publish(COMMAND_TOPIC, PAYLOAD_STATUS_REQUEST)
            async with asyncio.timeout(STATUS_TIMEOUT):
                await status_received
        except (MqttError, TimeoutError) as err:
            raise NotSupported from err
        peer_ip = client.peer_ip
    finally:
        await client.disconnect()
        if not status_received.done():
            status_received.cancel()
    if peer_ip is None:
        return None
    return await hass.async_add_executor_job(get_mac_from_arp, peer_ip)


class SharkLocalConfigFlow(ConfigFlow, domain=DOMAIN):
    """Set up a robot by its IP address."""

    VERSION = 1
    MINOR_VERSION = 1

    async def _async_validate(
        self, host: str, errors: dict[str, str]
    ) -> tuple[bool, str | None]:
        """Probe the robot. Return (success, MAC address)."""
        try:
            mac = await async_probe_robot(self.hass, host, DEFAULT_PORT)
        except CannotConnect:
            errors["base"] = "cannot_connect"
        except NotSupported:
            errors["base"] = "not_supported"
        except Exception:
            _LOGGER.exception("Unexpected error while checking %s", host)
            errors["base"] = "unknown"
        else:
            return True, mac
        return False, None

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for the IP address."""
        errors: dict[str, str] = {}
        if user_input is not None:
            host = user_input[CONF_HOST].strip()
            self._async_abort_entries_match({CONF_HOST: host})
            ok, mac = await self._async_validate(host, errors)
            if ok:
                if mac:
                    await self.async_set_unique_id(mac)
                    self._abort_if_unique_id_configured(updates={CONF_HOST: host})
                return self.async_create_entry(
                    title=DEFAULT_NAME, data={CONF_HOST: host, CONF_PORT: DEFAULT_PORT}
                )
        return self.async_show_form(
            step_id="user",
            data_schema=self.add_suggested_values_to_schema(STEP_SCHEMA, user_input),
            errors=errors,
        )

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Change the IP address of a configured robot."""
        entry = self._get_reconfigure_entry()
        errors: dict[str, str] = {}
        if user_input is not None:
            host = user_input[CONF_HOST].strip()
            ok, mac = await self._async_validate(host, errors)
            if ok:
                if mac and entry.unique_id and mac != entry.unique_id:
                    return self.async_abort(reason="wrong_device")
                return self.async_update_reload_and_abort(
                    entry, data_updates={CONF_HOST: host}
                )
        return self.async_show_form(
            step_id="reconfigure",
            data_schema=self.add_suggested_values_to_schema(
                STEP_SCHEMA, user_input or {CONF_HOST: entry.data[CONF_HOST]}
            ),
            errors=errors,
        )
