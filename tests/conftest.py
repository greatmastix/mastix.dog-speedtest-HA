"""Fixtures. Everything runs against fakes on 127.0.0.1, never a real server."""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import dataclass, field
import os
from typing import Any

from aiohttp import web
from homeassistant.const import CONF_API_KEY, CONF_URL
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.selfhosted_speedtest.api import Measurement, ServerInfo
from custom_components.selfhosted_speedtest.const import DOMAIN

API_KEY = "spt_0123456789ab_" + "A" * 43
URL = "https://speedtest.example.com"

INFO = ServerInfo(
    available=True, reason=None, request_bytes=256_000_000, streams=5, seconds=10, warmup_seconds=2, pings=20
)
MEASUREMENT = Measurement(
    ping_ms=12.3, jitter_ms=1.5, download_mbit=250.4, upload_mbit=40.2, bytes_used=1_234_567
)


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations: None) -> None:
    """Lets Home Assistant load custom_components/."""


@pytest.fixture
def config_entry() -> MockConfigEntry:
    return MockConfigEntry(
        domain=DOMAIN, title="speedtest.example.com", unique_id="speedtest.example.com",
        data={CONF_URL: URL, CONF_API_KEY: API_KEY},
    )


@dataclass
class FakeServer:
    """A speedtest server with switches for the failure cases."""

    url: str = ""
    info: dict[str, Any] = field(default_factory=lambda: {
        "api": 1, "name": "speedtest", "available": True, "reason": None,
        "limits": {"request_bytes": 4_000_000, "request_seconds": 30, "parallel_per_address": 15},
        "recommended": {"streams": 2, "seconds": 1.0, "warmup_seconds": 0.2, "pings": 3},
    })
    status_info: int = 200
    download_error: tuple[int, str] | None = None  # (status, code) for /download
    cut_download: bool = False  # drop the connection mid-body, like a stream going live
    after_cut_reason: str | None = "live"
    uploaded: int = 0
    pings: int = 0


@pytest.fixture
async def fake_server(socket_enabled: None) -> AsyncIterator[FakeServer]:
    state = FakeServer()
    key_header = f"Bearer {API_KEY}"

    @web.middleware
    async def auth(request: web.Request, handler):  # type: ignore[no-untyped-def]
        if request.headers.get("Authorization") != key_header:
            return web.json_response({"error": "unauthorized"}, status=401)
        return await handler(request)

    async def info(request: web.Request) -> web.StreamResponse:
        if state.status_info != 200:
            return web.Response(status=state.status_info, text="nope")
        return web.json_response(state.info)

    async def ping(request: web.Request) -> web.StreamResponse:
        state.pings += 1
        return web.Response(status=204)

    async def download(request: web.Request) -> web.StreamResponse:
        if state.download_error:
            status, code = state.download_error
            return web.json_response({"error": code}, status=status)
        total = int(request.query.get("bytes", state.info["limits"]["request_bytes"]))
        resp = web.StreamResponse()
        resp.content_length = total
        await resp.prepare(request)
        block = os.urandom(64 * 1024)
        sent = 0
        while sent < total:
            if state.cut_download and sent > 256 * 1024:
                state.info = {**state.info, "available": False, "reason": state.after_cut_reason}
                request.transport.close()  # type: ignore[union-attr]
                return resp
            part = block[: total - sent]
            await resp.write(part)
            sent += len(part)
        return resp

    async def upload(request: web.Request) -> web.StreamResponse:
        n = 0
        async for part in request.content.iter_any():
            n += len(part)
        state.uploaded += n
        return web.json_response({"bytes": n})

    app = web.Application(middlewares=[auth], client_max_size=1 << 30)
    app.router.add_get("/api/v1/info", info)
    app.router.add_get("/api/v1/ping", ping)
    app.router.add_get("/api/v1/download", download)
    app.router.add_post("/api/v1/upload", upload)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]  # type: ignore[union-attr]
    state.url = f"http://127.0.0.1:{port}/"
    yield state
    await runner.cleanup()
