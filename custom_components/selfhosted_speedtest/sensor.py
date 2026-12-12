"""Speed test result sensors."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import EntityCategory, UnitOfDataRate, UnitOfInformation, UnitOfTime
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import SpeedtestConfigEntry, SpeedtestCoordinator, SpeedtestResult
from .entity import SpeedtestEntity

PARALLEL_UPDATES = 0


@dataclass(frozen=True, kw_only=True)
class SpeedtestSensorDescription(SensorEntityDescription):
    value_fn: Callable[[SpeedtestResult], float | int | datetime]


SENSORS: tuple[SpeedtestSensorDescription, ...] = (
    SpeedtestSensorDescription(
        key="download",
        device_class=SensorDeviceClass.DATA_RATE,
        native_unit_of_measurement=UnitOfDataRate.MEGABITS_PER_SECOND,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=1,
        value_fn=lambda r: r.download_mbit,
    ),
    SpeedtestSensorDescription(
        key="upload",
        device_class=SensorDeviceClass.DATA_RATE,
        native_unit_of_measurement=UnitOfDataRate.MEGABITS_PER_SECOND,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=1,
        value_fn=lambda r: r.upload_mbit,
    ),
    SpeedtestSensorDescription(
        key="ping",
        device_class=SensorDeviceClass.DURATION,
        native_unit_of_measurement=UnitOfTime.MILLISECONDS,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=1,
        value_fn=lambda r: r.ping_ms,
    ),
    SpeedtestSensorDescription(
        key="jitter",
        device_class=SensorDeviceClass.DURATION,
        native_unit_of_measurement=UnitOfTime.MILLISECONDS,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=1,
        value_fn=lambda r: r.jitter_ms,
    ),
    SpeedtestSensorDescription(
        key="last_test",
        device_class=SensorDeviceClass.TIMESTAMP,
        value_fn=lambda r: r.tested_at,
    ),
    SpeedtestSensorDescription(
        key="data_used",
        device_class=SensorDeviceClass.DATA_SIZE,
        native_unit_of_measurement=UnitOfInformation.BYTES,
        suggested_unit_of_measurement=UnitOfInformation.MEGABYTES,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=0,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda r: r.bytes_used,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: SpeedtestConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    coordinator = entry.runtime_data
    async_add_entities(SpeedtestSensor(coordinator, description) for description in SENSORS)


class SpeedtestSensor(SpeedtestEntity, SensorEntity):
    """Shows a value of the last successful test; skipped runs leave it unchanged."""

    entity_description: SpeedtestSensorDescription

    def __init__(self, coordinator: SpeedtestCoordinator, description: SpeedtestSensorDescription) -> None:
        super().__init__(coordinator, description.key)
        self.entity_description = description

    @property
    def native_value(self) -> float | int | datetime | None:
        result = self.coordinator.result
        return None if result is None else self.entity_description.value_fn(result)
