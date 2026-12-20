"""The download and upload streams, and a worker process that runs them.

One Python process can't move 1 Gbit/s of TLS on a weak CPU: everything (decryption, HTTP parsing) runs on
one core under the GIL. So the test starts a few of these as separate processes, one per core:

    python -P transfer.py

The worker prints "ready", reads one JSON line of settings from stdin, runs its streams and prints
"b <bytes so far>" every REPORT_INTERVAL. On failure it prints "e <kind> <reason>" and exits. The parent
does all the timing and stops the worker by killing it.

Self-contained on purpose (stdlib and aiohttp only, no relative imports): the worker runs this file as a
script. Inside Home Assistant the same code runs in-process as a fallback.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable
import json
import os
import ssl
import sys

import aiohttp

# Random, so nothing on the way can compress it.
CHUNK = os.urandom(256 * 1024)
# Read in large pieces with a large buffer: fewer Python steps per megabyte.
READ_SIZE = 1 << 20
READ_BUFSIZE = 4 << 20
# No total limit: the test cancels the transfers itself.
TRANSFER_TIMEOUT = aiohttp.ClientTimeout(total=None, sock_connect=15, sock_read=15)
REPORT_INTERVAL = 0.05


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


async def check_response(resp: aiohttp.ClientResponse) -> None:
    """Raises the matching SpeedtestError for an error status."""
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


def create_transfer_session(ssl_context: ssl.SSLContext | None) -> aiohttp.ClientSession:
    """A session with its own connection pool, for the test traffic only."""
    return aiohttp.ClientSession(
        connector=aiohttp.TCPConnector(ssl=ssl_context if ssl_context is not None else True),
        read_bufsize=READ_BUFSIZE,
    )


async def stream(
    session: aiohttp.ClientSession,
    api: str,
    headers: dict[str, str],
    direction: str,
    request_bytes: int,
    add: Callable[[int], None],
) -> None:
    """One stream: downloads or uploads back to back until cancelled; raises on failure."""
    if direction == "download":
        while True:
            async with session.get(api + "/download", headers=headers, timeout=TRANSFER_TIMEOUT) as resp:
                await check_response(resp)
                async for part in resp.content.iter_chunked(READ_SIZE):
                    add(len(part))

    chunks = max(1, request_bytes // len(CHUNK))
    chunk = CHUNK if request_bytes >= len(CHUNK) else CHUNK[:request_bytes]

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
            await check_response(resp)
            await resp.read()


async def run_streams(
    session: aiohttp.ClientSession,
    api: str,
    headers: dict[str, str],
    direction: str,
    request_bytes: int,
    count: int,
    add: Callable[[int], None],
) -> None:
    """Runs `count` streams until cancelled; raises the first failure."""
    tasks = [
        asyncio.create_task(stream(session, api, headers, direction, request_bytes, add))
        for _ in range(count)
    ]
    try:
        done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_EXCEPTION)
        for task in done:
            task.result()  # streams loop forever, so a finished one has failed: raise it
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


# ---- worker process ----


def _say(line: str) -> None:
    sys.stdout.write(line + "\n")
    sys.stdout.flush()


async def _worker(cfg: dict) -> None:
    total = 0

    def add(n: int) -> None:
        nonlocal total
        total += n

    async def report() -> None:
        while True:
            _say(f"b {total}")
            await asyncio.sleep(REPORT_INTERVAL)

    ssl_context = ssl.create_default_context(cafile=cfg.get("cafile"))
    headers = {"Authorization": cfg["authorization"]}
    reporter = asyncio.create_task(report())
    try:
        # A safety net: the parent kills the worker long before this.
        async with asyncio.timeout(cfg["max_seconds"]), create_transfer_session(ssl_context) as session:
            await run_streams(
                session, cfg["api"], headers, cfg["direction"], cfg["request_bytes"], cfg["streams"], add
            )
    except SpeedtestAuthError as err:
        _say(f"e auth {err.reason}")
    except SpeedtestUnavailable as err:
        _say(f"e unavailable {err.reason}")
    except SpeedtestApiError as err:
        _say(f"e api {err.reason}")
    except (aiohttp.ClientError, TimeoutError, OSError) as err:
        _say(f"e connection {type(err).__name__}")
    finally:
        reporter.cancel()


def main() -> None:
    _say("ready")
    cfg = json.loads(sys.stdin.readline())
    asyncio.run(_worker(cfg))


if __name__ == "__main__":
    main()
