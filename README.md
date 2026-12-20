# Self-hosted Speedtest for Home Assistant

Measures the speed between your Home Assistant machine and your own speedtest server: download, upload, ping and
jitter. The server only sends and receives data; Home Assistant does the timing, the same way the server's web page does.

## Installation

**HACS:** HACS → ⋮ → Custom repositories → add this repository's URL as an *Integration* → install
"Self-hosted Speedtest" → restart Home Assistant.

**Manually:** copy `custom_components/selfhosted_speedtest` into your `config/custom_components/` and restart.

Requires Home Assistant 2025.8 or newer.

## Setup

1. On your speedtest server, open `/admin` → API keys and create a key. It is shown only once.
2. In Home Assistant: Settings → Devices & services → Add integration → *Self-hosted Speedtest*.
3. Enter the server's base URL (e.g. `https://speedtest.example.com`) and the key (`spt_…`).

The test password of the web page is not used here. Use HTTPS with a valid certificate; certificate checks stay on.

If you delete the key on the server, Home Assistant asks for a new one (reauthentication). To change the address
or key later: the integration's ⋮ menu → *Reconfigure*.

## Entities

| Entity | Unit | Notes |
|---|---|---|
| Download, Upload | Mbit/s | |
| Ping, Jitter | ms | Median of 20 pings; mean difference between neighbouring pings |
| Last test | timestamp | |
| Data used | MB | Traffic of the last test (diagnostic) |
| Test available | on/off | Whether the server accepts a test now; attribute `reason` says why not (diagnostic) |
| Test running | on/off | (diagnostic) |
| Run test | button | Starts a test now |

Values are kept when a test is skipped and survive restarts. The sensors become *unavailable* only when the server
can't be reached.

## How often it tests

Every **6 hours** by default. Change it under the integration's *Configure*. Each test runs at full speed for about
20 seconds, roughly **2.5 GB on a 1 Gbit/s line**, and the server's daily traffic limit is shared by everybody who
uses it. Keep the interval long and use the *Run test* button when you want a fresh result.

- No test runs when Home Assistant starts. The first one runs one interval after the previous test, and at least
  10 minutes after startup.
- Before every test the server is asked whether a test is possible. A test is skipped and the old values stay when
  a video stream is live (`live`, `live-unknown`), the server is busy (`busy`) or the daily limit is used up
  (`daily-limit`, resets at 00:00 UTC). A stream that starts during a test also cancels the run.
- Only one test runs at a time.

You can also start a test from an automation with the `button.press` action on the *Run test* button.

## Limits

- The transfers run in separate worker processes, one per CPU core (up to the 5 parallel streams), using Home
  Assistant's own Python. One Python process can only use one core, and on a weak machine one core can't
  decrypt 1 Gbit/s of HTTPS. If the workers can't be started, the test runs inside Home Assistant instead and
  logs a warning; on a slow CPU it then may not reach full speed.
- On lines above roughly 1 Gbit/s, the Home Assistant machine's CPU can still be the limit, especially on ARM
  boards without AES hardware (e.g. Raspberry Pi 4). The Ookla CLI isn't a fair comparison there: it is native
  code and its test traffic is not encrypted.
- The server speaks HTTP/1.1, so each of the 5 parallel transfers uses its own connection. Test traffic uses its
  own connections, separate from the rest of Home Assistant.

## Troubleshooting

Diagnostics (the integration's ⋮ menu → *Download diagnostics*) leave out the server address and the key. For logs:

```yaml
logger:
  logs:
    custom_components.selfhosted_speedtest: debug
```

## Development

```bash
pip install -r requirements_test.txt ruff
ruff check .
pytest
```

The tests run against a fake server on 127.0.0.1, never a real one.
