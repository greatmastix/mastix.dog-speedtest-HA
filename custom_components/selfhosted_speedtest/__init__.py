"""The Self-hosted Speedtest integration."""

from __future__ import annotations

from homeassistant.const import Platform
from homeassistant.core import HomeAssistant

from .coordinator import SpeedtestConfigEntry, SpeedtestCoordinator

PLATFORMS = [Platform.BINARY_SENSOR, Platform.BUTTON, Platform.SENSOR]


async def async_setup_entry(hass: HomeAssistant, entry: SpeedtestConfigEntry) -> bool:
    coordinator = SpeedtestCoordinator(hass, entry)
    await coordinator.async_load()
    await coordinator.async_config_entry_first_refresh()  # checks the key, but runs no test
    entry.runtime_data = coordinator
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    coordinator.async_schedule_next(startup=True)
    entry.async_on_unload(coordinator.async_cancel_timer)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: SpeedtestConfigEntry) -> bool:
    # A running test is a background task of the entry and gets cancelled with it.
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)


async def async_remove_entry(hass: HomeAssistant, entry: SpeedtestConfigEntry) -> None:
    await SpeedtestCoordinator(hass, entry).async_remove_store()
