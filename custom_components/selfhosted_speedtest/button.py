"""Button that starts a speed test."""

from __future__ import annotations

from homeassistant.components.button import ButtonEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import SpeedtestConfigEntry, SpeedtestCoordinator
from .entity import SpeedtestEntity

PARALLEL_UPDATES = 1


async def async_setup_entry(
    hass: HomeAssistant,
    entry: SpeedtestConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    async_add_entities([RunTestButton(entry.runtime_data)])


class RunTestButton(SpeedtestEntity, ButtonEntity):
    """Checks /info and starts a test in the background; errors (live, busy, ...) are shown to the user."""

    def __init__(self, coordinator: SpeedtestCoordinator) -> None:
        super().__init__(coordinator, "run_test")

    @property
    def available(self) -> bool:
        # Stays pressable while the server looks unreachable: pressing it is a way to retry.
        return True

    async def async_press(self) -> None:
        await self.coordinator.async_start_test()
