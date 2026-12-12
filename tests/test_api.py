"""The API client against a fake server on 127.0.0.1."""

from __future__ import annotations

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
    normalize_url,
)

from .conftest import API_KEY, FakeServer


async def test_full_measurement(fake_server: FakeServer) -> None:
    async with aiohttp.ClientSession() as session:
        client = SpeedtestClient(session, fake_server.url, API_KEY)
        info = await client.info()
        assert info.available and info.streams == 2 and info.pings == 3
        result = await client.measure(info, session)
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


async def test_busy_during_test(fake_server: FakeServer) -> None:
    fake_server.download_error = (503, "busy")
    async with aiohttp.ClientSession() as session:
        client = SpeedtestClient(session, fake_server.url, API_KEY)
        with pytest.raises(SpeedtestUnavailable) as err:
            await client.measure(await client.info(), session)
    assert err.value.reason == "busy"


async def test_stream_goes_live_mid_test(fake_server: FakeServer) -> None:
    """The server cuts the connection without an error body; /info then tells why."""
    fake_server.cut_download = True
    async with aiohttp.ClientSession() as session:
        client = SpeedtestClient(session, fake_server.url, API_KEY)
        with pytest.raises(SpeedtestUnavailable) as err:
            await client.measure(await client.info(), session)
    assert err.value.reason == "live"


async def test_cut_but_available_again(fake_server: FakeServer) -> None:
    fake_server.cut_download = True
    fake_server.after_cut_reason = None
    async with aiohttp.ClientSession() as session:
        client = SpeedtestClient(session, fake_server.url, API_KEY)
        info = await client.info()
        fake_server.info["available"] = True
        with pytest.raises(SpeedtestUnavailable) as err:
            await client.measure(info, session)
    assert err.value.reason == "interrupted"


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
