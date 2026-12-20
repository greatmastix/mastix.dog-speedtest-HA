"""The API client against a fake server on 127.0.0.1."""

from __future__ import annotations

from unittest.mock import patch

import aiohttp
import pytest

from custom_components.selfhosted_speedtest.api import (
    KEY_PATTERN,
    ServerInfo,
    SpeedtestApiError,
    SpeedtestAuthError,
    SpeedtestClient,
    SpeedtestConnectionError,
    SpeedtestUnavailable,
    default_processes,
    normalize_url,
)

from .conftest import API_KEY, FakeServer

MODES = pytest.mark.parametrize("processes", [0, 2], ids=["in-process", "workers"])


@MODES
async def test_full_measurement(
    fake_server: FakeServer, processes: int, caplog: pytest.LogCaptureFixture
) -> None:
    async with aiohttp.ClientSession() as session:
        client = SpeedtestClient(session, fake_server.url, API_KEY)
        info = await client.info()
        assert info.available and info.streams == 2 and info.pings == 3
        result = await client.measure(info, session, processes=processes)
    assert "worker processes" not in caplog.text
    assert result.download_mbit > 0
    assert result.upload_mbit > 0
    assert result.ping_ms > 0 and result.jitter_ms >= 0
    assert result.bytes_used > 0
    assert fake_server.pings == 4  # one to open the connection + 3 counted


async def test_wrong_key(fake_server: FakeServer) -> None:
    async with aiohttp.ClientSession() as session:
        with pytest.raises(SpeedtestAuthError):
            await SpeedtestClient(session, fake_server.url, "spt_000000000000_" + "B" * 43).info()


async def test_not_available(fake_server: FakeServer) -> None:
    fake_server.info.update(available=False, reason="daily-limit")
    async with aiohttp.ClientSession() as session:
        info = await SpeedtestClient(session, fake_server.url, API_KEY).info()
    assert not info.available and info.reason == "daily-limit"


async def test_not_a_speedtest_server(fake_server: FakeServer) -> None:
    fake_server.status_info = 500
    async with aiohttp.ClientSession() as session:
        with pytest.raises(SpeedtestApiError):
            await SpeedtestClient(session, fake_server.url, API_KEY).info()


async def test_unreachable(socket_enabled: None) -> None:
    async with aiohttp.ClientSession() as session:
        with pytest.raises(SpeedtestConnectionError):
            await SpeedtestClient(session, "http://127.0.0.1:1", API_KEY).info()


@MODES
async def test_busy_during_test(fake_server: FakeServer, processes: int) -> None:
    fake_server.download_error = (503, "busy")
    async with aiohttp.ClientSession() as session:
        client = SpeedtestClient(session, fake_server.url, API_KEY)
        with pytest.raises(SpeedtestUnavailable) as err:
            await client.measure(await client.info(), session, processes=processes)
    assert err.value.reason == "busy"


@MODES
async def test_stream_goes_live_mid_test(fake_server: FakeServer, processes: int) -> None:
    """The server cuts the connection without an error body; /info then tells why."""
    fake_server.cut_download = True
    async with aiohttp.ClientSession() as session:
        client = SpeedtestClient(session, fake_server.url, API_KEY)
        with pytest.raises(SpeedtestUnavailable) as err:
            await client.measure(await client.info(), session, processes=processes)
    assert err.value.reason == "live"


@MODES
async def test_cut_but_available_again(fake_server: FakeServer, processes: int) -> None:
    fake_server.cut_download = True
    fake_server.after_cut_reason = None
    async with aiohttp.ClientSession() as session:
        client = SpeedtestClient(session, fake_server.url, API_KEY)
        info = await client.info()
        fake_server.info["available"] = True
        with pytest.raises(SpeedtestUnavailable) as err:
            await client.measure(info, session, processes=processes)
    assert err.value.reason == "interrupted"


async def test_wrong_key_in_workers(fake_server: FakeServer) -> None:
    async with aiohttp.ClientSession() as session:
        info = await SpeedtestClient(session, fake_server.url, API_KEY).info()
        client = SpeedtestClient(session, fake_server.url, "spt_000000000000_" + "B" * 43)
        with pytest.raises(SpeedtestAuthError):
            await client._transfer_in_processes("download", info, 1, None)


async def test_workers_fail_to_start(
    fake_server: FakeServer, caplog: pytest.LogCaptureFixture, tmp_path
) -> None:
    """A broken worker falls back to measuring in-process, with a warning."""
    broken = tmp_path / "transfer.py"
    broken.write_text("raise SystemExit('boom')\n")
    async with aiohttp.ClientSession() as session:
        client = SpeedtestClient(session, fake_server.url, API_KEY)
        with patch("custom_components.selfhosted_speedtest.api.TRANSFER_SCRIPT", str(broken)):
            result = await client.measure(await client.info(), session, processes=2)
    assert result.download_mbit > 0 and result.upload_mbit > 0
    assert "Could not start worker processes (boom)" in caplog.text


def test_default_processes() -> None:
    assert default_processes(1) == 1
    assert 1 <= default_processes(5) <= 5


def test_bad_info() -> None:
    with pytest.raises(SpeedtestApiError):
        ServerInfo.from_json({"available": True})
    with pytest.raises(SpeedtestApiError):
        ServerInfo.from_json(["nope"])


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://speedtest.example.com/", "https://speedtest.example.com"),
        ("  https://example.com/sub/ ", "https://example.com/sub"),
        ("http://192.168.1.2:8080", "http://192.168.1.2:8080"),
    ],
)
def test_normalize_url(url: str, expected: str) -> None:
    assert normalize_url(url) == expected


@pytest.mark.parametrize("url", ["speedtest.example.com", "ftp://example.com", "https://", ""])
def test_normalize_url_invalid(url: str) -> None:
    with pytest.raises(ValueError):
        normalize_url(url)


def test_key_pattern() -> None:
    assert KEY_PATTERN.match(API_KEY)
    assert not KEY_PATTERN.match("spt_0123456789AB_" + "A" * 43)
    assert not KEY_PATTERN.match("spt_0123456789ab_" + "A" * 42)
