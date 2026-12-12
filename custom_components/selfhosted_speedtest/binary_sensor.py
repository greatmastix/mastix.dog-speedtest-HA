"""Diagnostic binary sensors: can a test run now, is one running."""

from __future__ import annotations

from typing import Any

from homeassistant.components.binary_sensor import BinarySensorDeviceClass, BinarySensorEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import SpeedtestConfigEntry, SpeedtestCoordinator
from .entity import SpeedtestEntity

PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: SpeedtestConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    coordinator = entry.runtime_data
    async_add_entities([AvailableSensor(coordinator), RunningSensor(coordinator)])


class AvailableSensor(SpeedtestEntity, BinarySensorEntity):
    """On when the server would accept a test now (from /info); `reason` says why not."""

    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator: SpeedtestCoordinator) -> None:
        super().__init__(coordinator, "test_available")

    @property
    def is_on(self) -> bool:
        return self.coordinator.data.available

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return {
            "reason": self.coordinator.data.reason,
            "last_skip_reason": self.coordinator.last_skip_reason,
        }


class RunningSensor(SpeedtestEntity, BinarySensorEntity):
    """On while a test is running."""

    _attr_device_class = BinarySensorDeviceClass.RUNNING
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator: SpeedtestCoordinator) -> None:
        super().__init__(coordinator, "test_running")

    @property
    def available(self) -> bool:
        return True

    @property
    def is_on(self) -> bool:
        return self.coordinator.running
