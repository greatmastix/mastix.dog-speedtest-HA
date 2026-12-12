"""Config, reauth, reconfigure and options flows."""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

from homeassistant.config_entries import SOURCE_USER
from homeassistant.const import CONF_API_KEY, CONF_URL
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.selfhosted_speedtest.api import (
    SpeedtestApiError,
    SpeedtestAuthError,
    SpeedtestConnectionError,
)
from custom_components.selfhosted_speedtest.const import CONF_INTERVAL, DOMAIN

from .conftest import API_KEY, INFO, URL

INFO_PATCH = "custom_components.selfhosted_speedtest.config_flow.SpeedtestClient.info"


@pytest.fixture(autouse=True)
def no_setup():
    with patch("custom_components.selfhosted_speedtest.async_setup_entry", return_value=True) as mock:
        yield mock


async def test_user_flow(hass: HomeAssistant) -> None:
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    assert result["type"] is FlowResultType.FORM
    with patch(INFO_PATCH, AsyncMock(return_value=INFO)):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_URL: URL + "/", CONF_API_KEY: f" {API_KEY} "}
        )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "speedtest.example.com"
    assert result["data"] == {CONF_URL: URL, CONF_API_KEY: API_KEY}
    assert result["result"].unique_id == "speedtest.example.com"


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (SpeedtestAuthError("unauthorized"), "invalid_auth"),
        (SpeedtestConnectionError("x"), "cannot_connect"),
        (SpeedtestApiError("bad-response"), "not_speedtest"),
        (RuntimeError(), "unknown"),
    ],
)
async def test_user_flow_errors(hass: HomeAssistant, error: Exception, expected: str) -> None:
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    with patch(INFO_PATCH, AsyncMock(side_effect=error)):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_URL: URL, CONF_API_KEY: API_KEY}
        )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": expected}
    # recovers
    with patch(INFO_PATCH, AsyncMock(return_value=INFO)):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_URL: URL, CONF_API_KEY: API_KEY}
        )
    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_user_flow_bad_input(hass: HomeAssistant) -> None:
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_URL: "speedtest.example.com", CONF_API_KEY: "hunter2"}
    )
    assert result["errors"] == {CONF_URL: "invalid_url", CONF_API_KEY: "invalid_key_format"}


async def test_already_configured(hass: HomeAssistant, config_entry: MockConfigEntry) -> None:
    config_entry.add_to_hass(hass)
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    with patch(INFO_PATCH, AsyncMock(return_value=INFO)):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_URL: URL, CONF_API_KEY: API_KEY}
        )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


async def test_reauth(hass: HomeAssistant, config_entry: MockConfigEntry) -> None:
    config_entry.add_to_hass(hass)
    result = await config_entry.start_reauth_flow(hass)
    assert result["step_id"] == "reauth_confirm"
    new_key = "spt_ffffffffffff_" + "z" * 43
    with patch(INFO_PATCH, AsyncMock(side_effect=SpeedtestAuthError("unauthorized"))):
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {CONF_API_KEY: new_key})
    assert result["errors"] == {"base": "invalid_auth"}
    with patch(INFO_PATCH, AsyncMock(return_value=INFO)):
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {CONF_API_KEY: new_key})
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert config_entry.data[CONF_API_KEY] == new_key


async def test_reconfigure(hass: HomeAssistant, config_entry: MockConfigEntry) -> None:
    config_entry.add_to_hass(hass)
    result = await config_entry.start_reconfigure_flow(hass)
    with patch(INFO_PATCH, AsyncMock(return_value=INFO)):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_URL: "https://speedtest.example.com/sub", CONF_API_KEY: API_KEY}
        )
    assert result["reason"] == "reconfigure_successful"
    assert config_entry.data[CONF_URL] == "https://speedtest.example.com/sub"


async def test_reconfigure_other_server(hass: HomeAssistant, config_entry: MockConfigEntry) -> None:
    config_entry.add_to_hass(hass)
    result = await config_entry.start_reconfigure_flow(hass)
    with patch(INFO_PATCH, AsyncMock(return_value=INFO)):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_URL: "https://other.example.org", CONF_API_KEY: API_KEY}
        )
    assert result["reason"] == "wrong_server"


async def test_options(hass: HomeAssistant, config_entry: MockConfigEntry) -> None:
    config_entry.add_to_hass(hass)
    result = await hass.config_entries.options.async_init(config_entry.entry_id)
    result = await hass.config_entries.options.async_configure(result["flow_id"], {CONF_INTERVAL: 1})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert config_entry.options == {CONF_INTERVAL: 1}
