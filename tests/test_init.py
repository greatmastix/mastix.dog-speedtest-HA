"""Setup, scheduling, the button, restore and diagnostics."""

from __future__ import annotations

import asyncio
from dataclasses import replace
from datetime import timedelta
from unittest.mock import AsyncMock, patch

from freezegun.api import FrozenDateTimeFactory
from homeassistant.components.button import DOMAIN as BUTTON_DOMAIN, SERVICE_PRESS
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import ATTR_ENTITY_ID, STATE_OFF, STATE_ON, STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry, async_fire_time_changed
from pytest_homeassistant_custom_component.components.diagnostics import (
    get_diagnostics_for_config_entry,
)

from custom_components.selfhosted_speedtest.api import (
    SpeedtestAuthError,
    SpeedtestConnectionError,
    SpeedtestUnavailable,
)
from custom_components.selfhosted_speedtest.const import CONF_INTERVAL, DOMAIN

from .conftest import API_KEY, INFO, MEASUREMENT

CLIENT = "custom_components.selfhosted_speedtest.coordinator.SpeedtestClient"
DOWNLOAD = "sensor.speedtest_example_com_download"
BUTTON = "button.speedtest_example_com_run_test"
AVAILABLE = "binary_sensor.speedtest_example_com_test_available"


@pytest.fixture
def mock_client():
    with (
        patch(f"{CLIENT}.info", AsyncMock(return_value=INFO)) as info,
        patch(f"{CLIENT}.measure", AsyncMock(return_value=MEASUREMENT)) as measure,
    ):
        yield info, measure


async def _setup(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()


async def _press(hass: HomeAssistant) -> None:
    await hass.services.async_call(BUTTON_DOMAIN, SERVICE_PRESS, {ATTR_ENTITY_ID: BUTTON}, blocking=True)
    await hass.async_block_till_done()


async def test_setup_runs_no_test(hass: HomeAssistant, config_entry: MockConfigEntry, mock_client) -> None:
    _, measure = mock_client
    await _setup(hass, config_entry)
    assert config_entry.state is ConfigEntryState.LOADED
    assert hass.states.get(DOWNLOAD).state == STATE_UNKNOWN
    assert hass.states.get(AVAILABLE).state == STATE_ON
    measure.assert_not_called()


async def test_button_runs_test(hass: HomeAssistant, config_entry: MockConfigEntry, mock_client) -> None:
    await _setup(hass, config_entry)
    await _press(hass)
    assert float(hass.states.get(DOWNLOAD).state) == 250.4
    assert float(hass.states.get("sensor.speedtest_example_com_upload").state) == 40.2
    assert float(hass.states.get("sensor.speedtest_example_com_ping").state) == 12.3
    assert float(hass.states.get("sensor.speedtest_example_com_jitter").state) == 1.5
    assert hass.states.get("sensor.speedtest_example_com_last_test").state != STATE_UNKNOWN
    assert hass.states.get("binary_sensor.speedtest_example_com_test_running").state == STATE_OFF


async def test_button_when_live(hass: HomeAssistant, config_entry: MockConfigEntry, mock_client) -> None:
    info, measure = mock_client
    await _setup(hass, config_entry)
    await _press(hass)
    info.return_value = replace(INFO, available=False, reason="live")
    with pytest.raises(HomeAssistantError, match="live"):
        await _press(hass)
    measure.assert_called_once()
    # the old values stay
    assert float(hass.states.get(DOWNLOAD).state) == 250.4
    state = hass.states.get(AVAILABLE)
    assert state.state == STATE_OFF and state.attributes["reason"] == "live"


async def test_skipped_mid_test_keeps_values(
    hass: HomeAssistant, config_entry: MockConfigEntry, mock_client
) -> None:
    _, measure = mock_client
    await _setup(hass, config_entry)
    await _press(hass)
    measure.side_effect = SpeedtestUnavailable("daily-limit")
    await _press(hass)
    assert float(hass.states.get(DOWNLOAD).state) == 250.4
    assert hass.states.get(AVAILABLE).attributes["last_skip_reason"] == "daily-limit"


async def test_connection_failure_goes_unavailable(
    hass: HomeAssistant, config_entry: MockConfigEntry, mock_client
) -> None:
    _, measure = mock_client
    await _setup(hass, config_entry)
    await _press(hass)
    measure.side_effect = SpeedtestConnectionError("ClientConnectorError")
    await _press(hass)
    assert hass.states.get(DOWNLOAD).state == STATE_UNAVAILABLE
    # the button stays usable to retry
    assert hass.states.get(BUTTON).state != STATE_UNAVAILABLE


async def test_scheduled_test(
    hass: HomeAssistant, config_entry: MockConfigEntry, mock_client, freezer: FrozenDateTimeFactory
) -> None:
    _, measure = mock_client
    entry = MockConfigEntry(
        domain=DOMAIN, title=config_entry.title, unique_id=config_entry.unique_id,
        data=config_entry.data, options={CONF_INTERVAL: 60},
    )
    await _setup(hass, entry)
    freezer.tick(timedelta(minutes=9))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    measure.assert_not_called()
    freezer.tick(timedelta(minutes=2))  # past the 10 min startup delay
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert measure.call_count == 1
    freezer.tick(timedelta(minutes=61))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert measure.call_count == 2


async def test_restore_after_restart(
    hass: HomeAssistant, config_entry: MockConfigEntry, mock_client, hass_storage
) -> None:
    hass_storage[f"{DOMAIN}.{config_entry.entry_id}"] = {
        "version": 1,
        "key": f"{DOMAIN}.{config_entry.entry_id}",
        "data": {
            "result": {
                "ping_ms": 9.0, "jitter_ms": 0.4, "download_mbit": 99.9, "upload_mbit": 20.0,
                "bytes_used": 1000, "tested_at": "2026-01-01T00:00:00+00:00",
            },
            "last_attempt": "2026-01-01T00:00:00+00:00",
            "last_skip_reason": None,
        },
    }
    await _setup(hass, config_entry)
    assert float(hass.states.get(DOWNLOAD).state) == 99.9
    assert hass.states.get("sensor.speedtest_example_com_last_test").state == "2026-01-01T00:00:00+00:00"


async def test_auth_failure_starts_reauth(hass: HomeAssistant, config_entry: MockConfigEntry) -> None:
    with patch(f"{CLIENT}.info", AsyncMock(side_effect=SpeedtestAuthError("unauthorized"))):
        await _setup(hass, config_entry)
    assert config_entry.state is ConfigEntryState.SETUP_ERROR
    flows = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert flows and flows[0]["context"]["source"] == "reauth"


async def test_unreachable_on_start_retries(hass: HomeAssistant, config_entry: MockConfigEntry) -> None:
    with patch(f"{CLIENT}.info", AsyncMock(side_effect=SpeedtestConnectionError("x"))):
        await _setup(hass, config_entry)
    assert config_entry.state is ConfigEntryState.SETUP_RETRY


async def test_unload(hass: HomeAssistant, config_entry: MockConfigEntry, mock_client) -> None:
    await _setup(hass, config_entry)
    assert await hass.config_entries.async_unload(config_entry.entry_id)
    assert config_entry.state is ConfigEntryState.NOT_LOADED


async def test_diagnostics_redacted(
    hass: HomeAssistant, config_entry: MockConfigEntry, mock_client, hass_client
) -> None:
    await _setup(hass, config_entry)
    await _press(hass)
    diag = await get_diagnostics_for_config_entry(hass, hass_client, config_entry)
    text = str(diag)
    assert "example.com" not in text
    assert API_KEY not in text
    assert diag["result"]["download_mbit"] == 250.4


async def test_end_to_end(hass: HomeAssistant, fake_server) -> None:
    """No mocks: setup, button, real transfers against the fake server."""
    from homeassistant.const import CONF_API_KEY, CONF_URL

    entry = MockConfigEntry(
        domain=DOMAIN, title="speedtest.example.com", unique_id="speedtest.example.com",
        data={CONF_URL: fake_server.url.rstrip("/"), CONF_API_KEY: API_KEY},
    )
    await _setup(hass, entry)
    await _press(hass)
    for _ in range(200):  # the test is a background task: about 2.5 s here
        if not entry.runtime_data.running:
            break
        await asyncio.sleep(0.05)
    assert float(hass.states.get(DOWNLOAD).state) > 0
    assert float(hass.states.get("sensor.speedtest_example_com_upload").state) > 0
    assert fake_server.uploaded > 0
