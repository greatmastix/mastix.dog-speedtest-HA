"""Client for the self-hosted speedtest API v1.

Only depends on aiohttp, so it can be tested without Home Assistant. The server only sends and receives
data; all timing happens here.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass
import itertools
import os
import re
import statistics
import time
from typing import Any

import aiohttp
from yarl import URL

KEY_PATTERN = re.compile(r"^spt_[0-9a-f]{12}_[A-Za-z0-9_-]{43}$")

# Random, so nothing on the way can compress it.
CHUNK = os.urandom(256 * 1024)

# For /info and /ping. Transfers use TRANSFER_TIMEOUT: no total limit, the test cancels them itself.
REQUEST_TIMEOUT = aiohttp.ClientTimeout(total=15)
TRANSFER_TIMEOUT = aiohttp.ClientTimeout(total=None, sock_connect=15, sock_read=15)

# Errors that mean the connection broke (a stream going live cuts connections without an error body).
_CONNECTION_ERRORS = (aiohttp.ClientError, TimeoutError, OSError)


class SpeedtestError(Exception):
    """Base error. `reason` is the server's error code or a short local one."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class SpeedtestAuthError(SpeedtestError):
    """The key is missing, wrong or deleted (401)."""


class SpeedtestUnavailable(SpeedtestError):
    """No test possible right now: live, live-unknown, busy, daily-limit, or a test that was cut off."""


class SpeedtestConnectionError(SpeedtestError):
    """The server could not be reached."""


class SpeedtestApiError(SpeedtestError):
    """The server answered something unexpected: a bug in the client or not a speedtest server."""


def normalize_url(url: str) -> str:
    """Returns the base URL without a trailing slash. Raises ValueError if it isn't an http(s) URL."""
    url = url.strip().rstrip("/")
    try:
        parsed = URL(url)
    except ValueError as err:
        raise ValueError(url) from err
    if parsed.scheme not in ("http", "https") or not parsed.host:
        raise ValueError(url)
    return url


@dataclass(frozen=True, slots=True)
class ServerInfo:
    """The answer of GET /info."""

    available: bool
    reason: str | None
    request_bytes: int
    streams: int
    seconds: float
    warmup_seconds: float
    pings: int

    @classmethod
    def from_json(cls, data: Any) -> ServerInfo:
        try:
            limits, rec = data["limits"], data["recommended"]
            info = cls(
                available=bool(data["available"]),
                reason=data.get("reason"),
                request_bytes=int(limits["request_bytes"]),
                streams=int(rec["streams"]),
                seconds=float(rec["seconds"]),
                warmup_seconds=float(rec["warmup_seconds"]),
                pings=int(rec["pings"]),
            )
        except (KeyError, TypeError, ValueError) as err:
            raise SpeedtestApiError("bad-response") from err
        if info.request_bytes < 1 or info.streams < 1 or info.seconds <= info.warmup_seconds:
            raise SpeedtestApiError("bad-response")
        return info


@dataclass(frozen=True, slots=True)
class Measurement:
    """The result of one test."""

    ping_ms: float
    jitter_ms: float
    download_mbit: float
    upload_mbit: float
    bytes_used: int


async def _check(resp: aiohttp.ClientResponse) -> None:
    if resp.status < 400:
        return
    try:
        reason = str((await resp.json(content_type=None))["error"])
    except Exception:  # noqa: BLE001 - any body that isn't {"error": ...}
        reason = f"http-{resp.status}"
    if resp.status == 401:
        raise SpeedtestAuthError(reason)
    if resp.status == 503:
        raise SpeedtestUnavailable(reason)
    raise SpeedtestApiError(reason)


async def _transfer(
    worker: Callable[[Callable[[int], None]], Awaitable[None]],
    streams: int,
    seconds: float,
    warmup: float,
) -> tuple[float, int]:
    """Runs `streams` workers for `seconds`; returns (Mbit/s after the warm-up, bytes moved in total)."""
    total = 0

    def add(n: int) -> None:
        nonlocal total
        total += n

    tasks = [asyncio.create_task(worker(add)) for _ in range(streams)]
    try:

        async def wait(sec: float) -> None:
            done, _ = await asyncio.wait(tasks, timeout=sec, return_when=asyncio.FIRST_EXCEPTION)
            for task in done:
                task.result()  # workers loop forever, so a finished one has failed: raise it

        await wait(warmup)
        t0, b0 = time.monotonic(), total
        await wait(seconds - warmup)
        mbit = (total - b0) * 8 / 1e6 / (time.monotonic() - t0)
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
    return mbit, total


class SpeedtestClient:
    """Talks to one speedtest server with one API key."""

    def __init__(self, session: aiohttp.ClientSession, url: str, api_key: str) -> None:
        self._session = session
        self._api = normalize_url(url) + "/api/v1"
        self._headers = {"Authorization": f"Bearer {api_key.strip()}"}

    async def info(self) -> ServerInfo:
        """Checks the key and asks whether a test can run now."""
        try:
            async with self._session.get(
                self._api + "/info", headers=self._headers, timeout=REQUEST_TIMEOUT
            ) as resp:
                await _check(resp)
                data = await resp.json(content_type=None)
        except SpeedtestError:
            raise
        except ValueError as err:  # not JSON
            raise SpeedtestApiError("bad-response") from err
        except _CONNECTION_ERRORS as err:
            raise SpeedtestConnectionError(type(err).__name__) from err
        return ServerInfo.from_json(data)

    async def measure(self, info: ServerInfo, session: aiohttp.ClientSession) -> Measurement:
        """Runs a full test with the settings `info` recommends.

        `session` carries the test traffic; give it its own connector so the test doesn't share
        connections with anything else, and close it afterwards.
        """
        try:
            return await self._measure(info, session)
        except _CONNECTION_ERRORS as err:
            # A stream that starts mid-test cuts the connections without an error body, and a refused
            # upload can look like a broken connection too: ask /info what happened.
            after = await self.info()  # raises SpeedtestConnectionError if the server is really gone
            raise SpeedtestUnavailable(after.reason or "interrupted") from err

    async def _measure(self, info: ServerInfo, session: aiohttp.ClientSession) -> Measurement:
        api, headers = self._api, self._headers

        async def ping() -> float:
            t0 = time.perf_counter()
            async with session.get(api + "/ping", headers=headers, timeout=REQUEST_TIMEOUT) as resp:
                await _check(resp)
                await resp.read()
            return (time.perf_counter() - t0) * 1000

        await ping()  # opens the connection, not counted
        pings = [await ping() for _ in range(max(2, info.pings))]

        async def down(add: Callable[[int], None]) -> None:
            while True:
                async with session.get(
                    api + "/download", headers=headers, timeout=TRANSFER_TIMEOUT
                ) as resp:
                    await _check(resp)
                    async for part in resp.content.iter_any():
                        add(len(part))

        chunks = max(1, info.request_bytes // len(CHUNK))
        chunk = CHUNK if info.request_bytes >= len(CHUNK) else CHUNK[: info.request_bytes]

        async def up(add: Callable[[int], None]) -> None:
            async def body() -> AsyncIterator[bytes]:
                for _ in range(chunks):
                    yield chunk
                    # Counted once aiohttp asks for the next chunk, i.e. this one is in the socket buffer.
                    # Buffers are full after the warm-up, so this matches what goes over the wire.
                    add(len(chunk))

            while True:
                async with session.post(
                    api + "/upload", headers=headers, data=body(), timeout=TRANSFER_TIMEOUT
                ) as resp:
                    await _check(resp)
                    await resp.read()

        args = info.streams, info.seconds, info.warmup_seconds
        down_mbit, down_bytes = await _transfer(down, *args)
        up_mbit, up_bytes = await _transfer(up, *args)
        return Measurement(
            ping_ms=round(statistics.median(pings), 1),
            jitter_ms=round(statistics.mean(abs(a - b) for a, b in itertools.pairwise(pings)), 1),
            download_mbit=round(down_mbit, 1),
            upload_mbit=round(up_mbit, 1),
            bytes_used=down_bytes + up_bytes,
        )


def create_transfer_session(ssl_context: Any) -> aiohttp.ClientSession:
    """A session with its own connection pool, for the test traffic only."""
    return aiohttp.ClientSession(connector=aiohttp.TCPConnector(ssl=ssl_context))
