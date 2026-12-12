"""Diagnostics. The server URL and the key are redacted: the URL identifies the owner."""

from __future__ import annotations

from dataclasses import asdict
from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.const import CONF_API_KEY, CONF_URL
from homeassistant.core import HomeAssistant

from .coordinator import SpeedtestConfigEntry

TO_REDACT = {CONF_API_KEY, CONF_URL, "title", "unique_id"}


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: SpeedtestConfigEntry
) -> dict[str, Any]:
    coordinator = entry.runtime_data
    return {
        "entry": async_redact_data(entry.as_dict(), TO_REDACT),
        "info": asdict(coordinator.data) if coordinator.data else None,
        "last_update_success": coordinator.last_update_success,
        "result": coordinator.result.as_dict() if coordinator.result else None,
        "last_attempt": coordinator.last_attempt.isoformat() if coordinator.last_attempt else None,
        "last_skip_reason": coordinator.last_skip_reason,
        "running": coordinator.running,
        "interval_minutes": coordinator.interval.total_seconds() / 60,
    }
