"""Config flow for the Self-hosted Speedtest integration."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from homeassistant.config_entries import (
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlowWithReload,
)
from homeassistant.const import CONF_API_KEY, CONF_URL
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.selector import (
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)
import voluptuous as vol
from yarl import URL

from .api import (
    KEY_PATTERN,
    SpeedtestApiError,
    SpeedtestAuthError,
    SpeedtestClient,
    SpeedtestConnectionError,
    normalize_url,
)
from .const import CONF_INTERVAL, DEFAULT_INTERVAL, DOMAIN, LOGGER, MAX_INTERVAL, MIN_INTERVAL
from .coordinator import SpeedtestConfigEntry

URL_SELECTOR = TextSelector(TextSelectorConfig(type=TextSelectorType.URL))
KEY_SELECTOR = TextSelector(TextSelectorConfig(type=TextSelectorType.PASSWORD))


async def _validate(hass: HomeAssistant, url: str, api_key: str) -> tuple[str, dict[str, str]]:
    """Returns (normalized URL, errors). Only asks /info: never starts a test."""
    errors: dict[str, str] = {}
    try:
        url = normalize_url(url)
    except ValueError:
        errors[CONF_URL] = "invalid_url"
    if not KEY_PATTERN.match(api_key.strip()):
        errors[CONF_API_KEY] = "invalid_key_format"
    if errors:
        return url, errors
    try:
        await SpeedtestClient(async_get_clientsession(hass), url, api_key).info()
    except SpeedtestAuthError:
        errors["base"] = "invalid_auth"
    except SpeedtestConnectionError:
        errors["base"] = "cannot_connect"
    except SpeedtestApiError:
        errors["base"] = "not_speedtest"
    except Exception:  # noqa: BLE001 - logged with traceback
        LOGGER.exception("Unexpected error while checking the speedtest server")
        errors["base"] = "unknown"
    return url, errors


def _host(url: str) -> str:
    return str(URL(url).host)


class SpeedtestConfigFlow(ConfigFlow, domain=DOMAIN):
    """URL + key, checked with /info. Unique id = host name."""

    VERSION = 1

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: SpeedtestConfigEntry) -> SpeedtestOptionsFlow:
        return SpeedtestOptionsFlow()

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            url, errors = await _validate(self.hass, user_input[CONF_URL], user_input[CONF_API_KEY])
            if not errors:
                await self.async_set_unique_id(_host(url))
                self._abort_if_unique_id_configured()
                return self.async_create_entry(
                    title=_host(url),
                    data={CONF_URL: url, CONF_API_KEY: user_input[CONF_API_KEY].strip()},
                )
        schema = vol.Schema(
            {vol.Required(CONF_URL): URL_SELECTOR, vol.Required(CONF_API_KEY): KEY_SELECTOR}
        )
        return self.async_show_form(
            step_id="user",
            data_schema=self.add_suggested_values_to_schema(schema, user_input),
            description_placeholders={"example_url": "https://speedtest.example.com"},
            errors=errors,
        )

    async def async_step_reauth(self, entry_data: Mapping[str, Any]) -> ConfigFlowResult:
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        entry = self._get_reauth_entry()
        if user_input is not None:
            _, errors = await _validate(self.hass, entry.data[CONF_URL], user_input[CONF_API_KEY])
            if not errors:
                return self.async_update_reload_and_abort(
                    entry, data_updates={CONF_API_KEY: user_input[CONF_API_KEY].strip()}
                )
        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=vol.Schema({vol.Required(CONF_API_KEY): KEY_SELECTOR}),
            description_placeholders={"host": entry.title},
            errors=errors,
        )

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        entry = self._get_reconfigure_entry()
        if user_input is not None:
            url, errors = await _validate(self.hass, user_input[CONF_URL], user_input[CONF_API_KEY])
            if not errors:
                await self.async_set_unique_id(_host(url))
                self._abort_if_unique_id_mismatch(reason="wrong_server")
                return self.async_update_reload_and_abort(
                    entry,
                    data_updates={CONF_URL: url, CONF_API_KEY: user_input[CONF_API_KEY].strip()},
                )
        schema = vol.Schema(
            {vol.Required(CONF_URL): URL_SELECTOR, vol.Required(CONF_API_KEY): KEY_SELECTOR}
        )
        return self.async_show_form(
            step_id="reconfigure",
            data_schema=self.add_suggested_values_to_schema(
                schema, {CONF_URL: entry.data[CONF_URL]} if user_input is None else user_input
            ),
            errors=errors,
        )


class SpeedtestOptionsFlow(OptionsFlowWithReload):
    """The test interval."""

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        if user_input is not None:
            return self.async_create_entry(data={CONF_INTERVAL: int(user_input[CONF_INTERVAL])})
        schema = vol.Schema(
            {
                vol.Required(
                    CONF_INTERVAL,
                    default=self.config_entry.options.get(CONF_INTERVAL, DEFAULT_INTERVAL),
                ): NumberSelector(
                    NumberSelectorConfig(
                        min=MIN_INTERVAL,
                        max=MAX_INTERVAL,
                        step=1,
                        mode=NumberSelectorMode.BOX,
                        unit_of_measurement="min",
                    )
                )
            }
        )
        return self.async_show_form(step_id="init", data_schema=schema)
