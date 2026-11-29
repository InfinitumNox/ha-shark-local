"""Shark Local: control Shark robot vacuums over the local network."""

from __future__ import annotations

from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryNotReady

from .coordinator import SharkLocalConfigEntry, SharkLocalCoordinator

PLATFORMS: list[Platform] = [Platform.BINARY_SENSOR, Platform.SENSOR, Platform.VACUUM]


async def async_setup_entry(hass: HomeAssistant, entry: SharkLocalConfigEntry) -> bool:
    """Connect to the robot and set up its entities."""
    coordinator = SharkLocalCoordinator(hass, entry)
    try:
        await coordinator.async_config_entry_first_refresh()
    except ConfigEntryNotReady:
        await coordinator.async_shutdown()
        raise
    entry.runtime_data = coordinator
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: SharkLocalConfigEntry) -> bool:
    """Unload the entities. The coordinator closes the connection itself."""
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
