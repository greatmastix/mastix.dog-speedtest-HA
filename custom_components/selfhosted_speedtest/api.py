"""Client for the self-hosted speedtest API v1.

Only depends on aiohttp, so it can be tested without Home Assistant. The server only sends and receives
data; all timing happens here. The transfers themselves run in worker processes (see transfer.py), so
the test can use every core and Home Assistant's event loop stays free.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
import contextlib
from dataclasses import dataclass
import itertools
import json
import logging
import os
from pathlib import Path
import re
import statistics
import sys
import time
from typing import Any

import aiohttp
from yarl import URL

from .transfer import (
    SpeedtestApiError,
    SpeedtestAuthError,
    SpeedtestConnectionError,
    SpeedtestError,
    SpeedtestUnavailable,
    check_response,
    create_transfer_session,
    run_streams,
)

__all__ = [
    "KEY_PATTERN",
    "Measurement",
    "ServerInfo",
    "SpeedtestApiError",
    "SpeedtestAuthError",
    "SpeedtestClient",
    "SpeedtestConnectionError",
    "SpeedtestError",
    "SpeedtestUnavailable",
    "create_transfer_session",
    "normalize_url",
]

_LOGGER = logging.getLogger(__package__)

KEY_PATTERN = re.compile(r"^spt_[0-9a-f]{12}_[A-Za-z0-9_-]{43}$")

# For /info and /ping.
REQUEST_TIMEOUT = aiohttp.ClientTimeout(total=15)

TRANSFER_SCRIPT = str(Path(__file__).with_name("transfer.py"))
# Starting Python and importing aiohttp can take a few seconds on a slow machine.
WORKER_START_TIMEOUT = 30

# Errors that mean the connection broke (a stream going live cuts connections without an error body).
_CONNECTION_ERRORS = (aiohttp.ClientError, TimeoutError, OSError)


class _WorkerStartError(Exception):
    """The worker processes could not be started: fall back to transfers in this process."""


class _TransferInterrupted(ConnectionError):
    """A worker lost its connection, or died."""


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


def default_processes(streams: int) -> int:
    """One worker per usable core, but not more than there are streams."""
    cpus = getattr(os, "process_cpu_count", os.cpu_count)() or 1
    return max(1, min(streams, cpus))


def _default_cafile() -> str | None:
    try:
        import certifi  # optional; Home Assistant ships it and trusts its bundle
    except ImportError:
        return None
    return certifi.where()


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


async def _timed(
    tasks: list[asyncio.Task[Any]], total: Callable[[], int], seconds: float, warmup: float
) -> float:
    """Waits `seconds` while `tasks` run; returns Mbit/s after the warm-up. A task that ends has failed."""

    async def wait(sec: float) -> None:
        done, _ = await asyncio.wait(tasks, timeout=sec, return_when=asyncio.FIRST_EXCEPTION)
        for task in done:
            task.result()  # raises its error
            raise _TransferInterrupted("transfer ended early")

    await wait(warmup)
    t0, b0 = time.monotonic(), total()
    await wait(seconds - warmup)
    return (total() - b0) * 8 / 1e6 / (time.monotonic() - t0)


def _worker_error(message: str) -> Exception:
    kind, _, reason = message.partition(" ")
    if kind == "auth":
        return SpeedtestAuthError(reason)
    if kind == "unavailable":
        return SpeedtestUnavailable(reason)
    if kind == "api":
        return SpeedtestApiError(reason)
    return _TransferInterrupted(reason or kind)


async def _stop(task: asyncio.Task[Any]) -> None:
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)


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
                await check_response(resp)
                data = await resp.json(content_type=None)
        except SpeedtestError:
            raise
        except ValueError as err:  # not JSON
            raise SpeedtestApiError("bad-response") from err
        except _CONNECTION_ERRORS as err:
            raise SpeedtestConnectionError(type(err).__name__) from err
        return ServerInfo.from_json(data)

    async def measure(
        self,
        info: ServerInfo,
        session: aiohttp.ClientSession,
        *,
        processes: int | None = None,
        cafile: str | None = None,
    ) -> Measurement:
        """Runs a full test with the settings `info` recommends.

        `session` carries the pings (and the transfers, if worker processes can't be used); give it its own
        connector and close it afterwards. `processes`: number of worker processes for the transfers,
        default one per core; 0 runs them in this process. `cafile`: CA bundle for the workers, default
        certifi's like Home Assistant.
        """
        if processes is None:
            processes = default_processes(info.streams)
        if cafile is None:
            cafile = _default_cafile()
        try:
            return await self._measure(info, session, processes, cafile)
        except _CONNECTION_ERRORS as err:
            # A stream that starts mid-test cuts the connections without an error body, and a refused
            # upload can look like a broken connection too: ask /info what happened.
            after = await self.info()  # raises SpeedtestConnectionError if the server is really gone
            raise SpeedtestUnavailable(after.reason or "interrupted") from err

    async def _measure(
        self, info: ServerInfo, session: aiohttp.ClientSession, processes: int, cafile: str | None
    ) -> Measurement:
        api, headers = self._api, self._headers

        async def ping() -> float:
            t0 = time.perf_counter()
            async with session.get(api + "/ping", headers=headers, timeout=REQUEST_TIMEOUT) as resp:
                await check_response(resp)
                await resp.read()
            return (time.perf_counter() - t0) * 1000

        await ping()  # opens the connection, not counted
        pings = [await ping() for _ in range(max(2, info.pings))]

        async def transfer(direction: str) -> tuple[float, int]:
            nonlocal processes
            if processes > 0:
                try:
                    return await self._transfer_in_processes(direction, info, processes, cafile)
                except _WorkerStartError as err:
                    _LOGGER.warning(
                        "Could not start worker processes (%s); measuring in Home Assistant's own "
                        "process, which may not reach full speed on a slow CPU",
                        err,
                    )
                    processes = 0
            return await self._transfer_in_process(direction, info, session)

        down_mbit, down_bytes = await transfer("download")
        up_mbit, up_bytes = await transfer("upload")
        return Measurement(
            ping_ms=round(statistics.median(pings), 1),
            jitter_ms=round(statistics.mean(abs(a - b) for a, b in itertools.pairwise(pings)), 1),
            download_mbit=round(down_mbit, 1),
            upload_mbit=round(up_mbit, 1),
            bytes_used=down_bytes + up_bytes,
        )

    async def _transfer_in_process(
        self, direction: str, info: ServerInfo, session: aiohttp.ClientSession
    ) -> tuple[float, int]:
        total = 0

        def add(n: int) -> None:
            nonlocal total
            total += n

        task = asyncio.create_task(
            run_streams(session, self._api, self._headers, direction, info.request_bytes, info.streams, add)
        )
        try:
            mbit = await _timed([task], lambda: total, info.seconds, info.warmup_seconds)
        finally:
            await _stop(task)
        return mbit, total

    async def _transfer_in_processes(
        self, direction: str, info: ServerInfo, processes: int, cafile: str | None
    ) -> tuple[float, int]:
        procs: list[asyncio.subprocess.Process] = []
        readers: list[asyncio.Task[None]] = []
        try:
            await self._start_workers(procs, processes)
            totals = [0] * len(procs)
            for i, proc in enumerate(procs):
                streams = info.streams // len(procs) + (i < info.streams % len(procs))
                settings = {
                    "api": self._api,
                    # Through the pipe, not the command line, so the key never shows up in `ps`.
                    "authorization": self._headers["Authorization"],
                    "direction": direction,
                    "request_bytes": info.request_bytes,
                    "streams": streams,
                    "cafile": cafile,
                    "max_seconds": info.seconds + 30,
                }
                assert proc.stdin is not None
                proc.stdin.write(json.dumps(settings).encode() + b"\n")
                await proc.stdin.drain()

            async def read(i: int, proc: asyncio.subprocess.Process) -> None:
                assert proc.stdout is not None
                while line := await proc.stdout.readline():
                    kind, _, rest = line.decode().strip().partition(" ")
                    if kind == "b":
                        totals[i] = int(rest)
                    elif kind == "e":
                        raise _worker_error(rest)
                raise _TransferInterrupted("worker exited")

            readers = [asyncio.create_task(read(i, proc)) for i, proc in enumerate(procs)]
            mbit = await _timed(readers, lambda: sum(totals), info.seconds, info.warmup_seconds)
            return mbit, sum(totals)
        finally:
            for proc in procs:
                if proc.returncode is None:
                    with contextlib.suppress(ProcessLookupError):
                        proc.kill()
            await asyncio.gather(*(_stop(r) for r in readers))
            await asyncio.gather(*(proc.wait() for proc in procs))

    async def _start_workers(self, procs: list[asyncio.subprocess.Process], count: int) -> None:
        """Starts `count` workers into `procs` and waits until each says "ready"."""
        try:
            for _ in range(count):
                procs.append(
                    await asyncio.create_subprocess_exec(
                        # -P: don't put this directory on sys.path; its modules aren't meant for the worker.
                        sys.executable, "-P", TRANSFER_SCRIPT,
                        stdin=asyncio.subprocess.PIPE,
                        stdout=asyncio.subprocess.PIPE,
                        stderr=asyncio.subprocess.PIPE,
                    )
                )
        except OSError as err:
            raise _WorkerStartError(f"{type(err).__name__}: {err}") from err
        try:
            async with asyncio.timeout(WORKER_START_TIMEOUT):
                for proc in procs:
                    assert proc.stdout is not None
                    if (await proc.stdout.readline()).strip() == b"ready":
                        continue
                    await proc.wait()
                    assert proc.stderr is not None
                    output = (await proc.stderr.read()).decode(errors="replace").strip()
                    raise _WorkerStartError(output.splitlines()[-1] if output else "worker exited")
        except TimeoutError as err:
            raise _WorkerStartError("workers did not start in time") from err

