"""Polls /info and runs the speed tests."""

from __future__ import annotations

import asyncio
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_API_KEY, CONF_URL
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed, HomeAssistantError
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.event import async_track_point_in_utc_time
from homeassistant.helpers.storage import Store
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util
from homeassistant.util.ssl import get_default_context

from .api import (
    ServerInfo,
    SpeedtestApiError,
    SpeedtestAuthError,
    SpeedtestClient,
    SpeedtestError,
    SpeedtestUnavailable,
    create_transfer_session,
)
from .const import (
    CONF_INTERVAL,
    DEFAULT_INTERVAL,
    DOMAIN,
    INFO_INTERVAL,
    LOGGER,
    STARTUP_DELAY,
    STORAGE_VERSION,
)

type SpeedtestConfigEntry = ConfigEntry[SpeedtestCoordinator]


@dataclass(frozen=True, slots=True)
class SpeedtestResult:
    """The last successful test."""

    ping_ms: float
    jitter_ms: float
    download_mbit: float
    upload_mbit: float
    bytes_used: int
    tested_at: datetime

    def as_dict(self) -> dict[str, Any]:
        return {**asdict(self), "tested_at": self.tested_at.isoformat()}

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> SpeedtestResult:
        return cls(
            ping_ms=float(data["ping_ms"]),
            jitter_ms=float(data["jitter_ms"]),
            download_mbit=float(data["download_mbit"]),
            upload_mbit=float(data["upload_mbit"]),
            bytes_used=int(data["bytes_used"]),
            tested_at=dt_util.parse_datetime(data["tested_at"], raise_on_error=True),
        )


class SpeedtestCoordinator(DataUpdateCoordinator[ServerInfo]):
    """`data` is the latest /info; `result` the last test, kept across skipped runs and restarts."""

    config_entry: SpeedtestConfigEntry

    def __init__(self, hass: HomeAssistant, entry: SpeedtestConfigEntry) -> None:
        super().__init__(hass, LOGGER, config_entry=entry, name=DOMAIN, update_interval=INFO_INTERVAL)
        self.client = SpeedtestClient(
            async_get_clientsession(hass), entry.data[CONF_URL], entry.data[CONF_API_KEY]
        )
        self._store: Store[dict[str, Any]] = Store(hass, STORAGE_VERSION, f"{DOMAIN}.{entry.entry_id}")
        self.result: SpeedtestResult | None = None
        self.last_attempt: datetime | None = None
        self.last_skip_reason: str | None = None
        self.running = False
        self._unsub_timer: CALLBACK_TYPE | None = None

    # ---- stored state ----

    async def async_load(self) -> None:
        """Restores the last result, so sensors keep their values after a restart."""
        stored = await self._store.async_load() or {}
        try:
            if stored.get("result"):
                self.result = SpeedtestResult.from_dict(stored["result"])
            if stored.get("last_attempt"):
                self.last_attempt = dt_util.parse_datetime(stored["last_attempt"], raise_on_error=True)
        except (KeyError, TypeError, ValueError):
            LOGGER.warning("Ignoring unreadable stored speed test result")
        self.last_skip_reason = stored.get("last_skip_reason")

    @callback
    def _data_to_save(self) -> dict[str, Any]:
        return {
            "result": self.result.as_dict() if self.result else None,
            "last_attempt": self.last_attempt.isoformat() if self.last_attempt else None,
            "last_skip_reason": self.last_skip_reason,
        }

    async def async_remove_store(self) -> None:
        await self._store.async_remove()

    # ---- /info polling ----

    async def _async_update_data(self) -> ServerInfo:
        try:
            return await self.client.info()
        except SpeedtestAuthError as err:
            raise ConfigEntryAuthFailed(translation_domain=DOMAIN, translation_key="auth_failed") from err
        except SpeedtestError as err:
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="cannot_connect",
                translation_placeholders={"error": err.reason},
            ) from err

    # ---- schedule ----

    @property
    def interval(self) -> timedelta:
        return timedelta(minutes=self.config_entry.options.get(CONF_INTERVAL, DEFAULT_INTERVAL))

    @callback
    def async_schedule_next(self, *, startup: bool = False) -> None:
        """Plans the next scheduled test: one interval after the last attempt, never right at startup."""
        self.async_cancel_timer()
        now = dt_util.utcnow()
        next_run = now + self.interval
        if startup:
            next_run = now + min(self.interval, STARTUP_DELAY)
            if self.last_attempt is not None:
                next_run = max(next_run, self.last_attempt + self.interval)
        LOGGER.debug("Next speed test at %s", next_run)
        self._unsub_timer = async_track_point_in_utc_time(self.hass, self._async_timer_fired, next_run)

    @callback
    def async_cancel_timer(self) -> None:
        if self._unsub_timer is not None:
            self._unsub_timer()
            self._unsub_timer = None

    async def _async_timer_fired(self, _now: datetime) -> None:
        self._unsub_timer = None
        try:
            await self.async_start_test()
        except HomeAssistantError as err:
            LOGGER.info("Scheduled speed test skipped: %s", err)

    # ---- running a test ----

    async def async_start_test(self) -> None:
        """Asks /info, then runs the transfers as a background task.

        Raises HomeAssistantError (translated) when the test can't start; then nothing else changes
        except the "Test available" state.
        """
        if self.running:
            raise HomeAssistantError(translation_domain=DOMAIN, translation_key="already_running")
        self.running = True
        self.async_cancel_timer()
        self.async_update_listeners()
        try:
            info = await self._async_check_available()
        except HomeAssistantError:
            self._async_finish()
            raise
        except BaseException:  # cancelled while unloading
            self.running = False
            raise
        self.config_entry.async_create_background_task(
            self.hass, self._async_run(info), f"{DOMAIN} speed test"
        )

    async def _async_check_available(self) -> ServerInfo:
        try:
            info = await self.client.info()
        except SpeedtestAuthError as err:
            self.config_entry.async_start_reauth(self.hass)
            raise HomeAssistantError(translation_domain=DOMAIN, translation_key="auth_failed") from err
        except SpeedtestError as err:
            self.async_set_update_error(err)
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="cannot_connect",
                translation_placeholders={"error": err.reason},
            ) from err
        self.async_set_updated_data(info)
        if not info.available:
            self.last_skip_reason = info.reason or "unknown"
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="not_available",
                translation_placeholders={"reason": self.last_skip_reason},
            )
        return info

    async def _async_run(self, info: ServerInfo) -> None:
        try:
            async with create_transfer_session(get_default_context()) as session:
                measurement = await self.client.measure(info, session)
        except asyncio.CancelledError:
            # Unloading: don't schedule anything new.
            self.running = False
            raise
        except SpeedtestAuthError:
            LOGGER.warning("Speed test refused: the API key is no longer valid")
            self.config_entry.async_start_reauth(self.hass)
        except SpeedtestUnavailable as err:
            # live, busy, daily-limit, ...: keep the old values.
            LOGGER.info("Speed test skipped: %s", err.reason)
            self.last_skip_reason = err.reason
        except SpeedtestApiError as err:
            LOGGER.error("Unexpected answer from the speedtest server: %s", err.reason)
        except SpeedtestError as err:
            # /info failed after the transfer broke: the server is really unreachable.
            LOGGER.warning("Speed test failed, server unreachable: %s", err.reason)
            self.async_set_update_error(err)
        except Exception:  # noqa: BLE001 - logged with traceback
            LOGGER.exception("Unexpected error during the speed test")
        else:
            self.result = SpeedtestResult(
                ping_ms=measurement.ping_ms,
                jitter_ms=measurement.jitter_ms,
                download_mbit=measurement.download_mbit,
                upload_mbit=measurement.upload_mbit,
                bytes_used=measurement.bytes_used,
                tested_at=dt_util.utcnow(),
            )
            self.last_skip_reason = None
            LOGGER.debug("Speed test done: %s", self.result)
        self._async_finish()

    @callback
    def _async_finish(self) -> None:
        self.running = False
        self.last_attempt = dt_util.utcnow()
        self._store.async_delay_save(self._data_to_save, 1)
        self.async_schedule_next()
        self.async_update_listeners()

