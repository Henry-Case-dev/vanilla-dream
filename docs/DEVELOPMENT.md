# Development and local testing

This document covers the development workspace, isolated local configuration and
test suites. Production deployment and recovery procedures are in
[`RUNBOOK.md`](RUNBOOK.md); DNS tooling is in [`DNS.md`](DNS.md).

## Environment model

- **Development:** Linux shell in Docker or WSL. The container/WSL workspace is
  only a development tool; no containerization is required to run the station.
  There is no Dockerfile or Compose file in this repository and production does
  not use Docker.
- **Production:** native systemd services on Ubuntu 24.04 with Icecast 2.4,
  Liquidsoap 2.2, Caddy, FFmpeg, Python 3.12 and the `vdradio` service user.
  Application processes listen on localhost only.
- **Tests:** backend tests use temporary directories and simulated
  engine/systemd/Icecast boundaries; frontend unit tests and the default
  Playwright suite use a mock server. Neither requires production credentials.
  A full audio/queue check runs against an isolated Linux stand with real
  Liquidsoap and Icecast (see below).

### Requirements

- Python 3.12 (verified with 3.12.16)
- Node.js 22 and npm (verified with Node 22.24 and npm 10.9)
- FFmpeg in `PATH` (required for real audio validation; `VD_FFMPEG_PATH` can
  override the binary path)
- Git and a Linux shell
- Optional for the full engine or operational checks: Icecast 2.4, Liquidsoap
  2.2, Caddy, BIND 9 utilities, OpenSSL, Chromium for Playwright

Exact Python packages are pinned in `backend/requirements.txt` and
`backend/requirements-dev.txt` (which includes the runtime requirements plus
pytest and httpx). Frontend dependencies are locked in
`frontend/package-lock.json`.

## Backend

Install dependencies into a virtualenv from the repository root:

```bash
python3.12 -m venv .venv
.venv/bin/pip install -r backend/requirements-dev.txt
```

Run the backend tests:

```bash
cd backend
../.venv/bin/python -m pytest -q
```

The suite creates its own temporary SQLite database, music/covers and engine
directories, and uses fake systemd/Icecast/engine boundaries. It does not need
Icecast, Liquidsoap, root access, network access to production, DNS credentials
or an existing station database. One platform-specific permission test may be
skipped depending on the host.

### Isolated local backend configuration

The application reads `VD_*` variables from the process environment; it does not
load `.env` by itself. `.env.example` is the configuration reference with the
production layout and placeholder secrets. For local development, point every
path to a writable workspace directory and use local HTTP settings. This block
was verified from the repository root (`.tmp/` is ignored by Git):

```bash
cd /path/to/vanilla-dream
DEV="$PWD/.tmp/dev"
mkdir -p "$DEV"

export VD_DB_PATH="$DEV/app.db"
export VD_MUSIC_DIR="$DEV/music"
export VD_COVER_DIR="$DEV/covers"
export VD_PLAYLIST_COVER_DIR="$DEV/covers/playlists"
export VD_PENDING_DIR="$DEV/music/.pending"
export VD_EXPORT_DIR="$DEV/exports"
export VD_LOG_DIR="$DEV/log"
export VD_ENGINE_DIR="$DEV/run"
export VD_ENGINE_QUEUE_FILE="$DEV/run/engine-queue.txt"
export VD_ENGINE_SOCKET="$DEV/run/liquidsoap.sock"
export VD_ENCODER_FILE="$DEV/etc/encoder.liq"
export VD_STATION_FILE="$DEV/etc/station.liq"
export VD_FRONTEND_DIST="$PWD/frontend/dist"
export VD_BACKEND_URL="http://127.0.0.1:8100"
export VD_ICECAST_STATS_URL="http://127.0.0.1:8101/status-json.xsl"
export VD_ICECAST_ADMIN_USER="admin"
export VD_ICECAST_ADMIN_PASSWORD="local-dev-icecast"
export VD_INTERNAL_TOKEN="local-dev-token"
export VD_PUBLIC_BASE_URL="http://127.0.0.1:8100"
export VD_SECURE_COOKIES=0
export VD_SCHEDULER_TICK=1
```

Initialize the database, create a local administrator password and check the
configuration:

```bash
cd backend
../.venv/bin/python -m app.cli init-db
printf '%s\n' 'change-me-locally' | ../.venv/bin/python -m app.cli set-password
../.venv/bin/python -m app.cli check-config
```

Start the API for local development (single worker, matching production):

```bash
../.venv/bin/python -m uvicorn app.main:app --host 127.0.0.1 --port 8100
```

Useful CLI subcommands are `init-db`, `set-password`,
`password-is-set`, `check-config` and `backup --dest <directory>`. The API will
start without Icecast or Liquidsoap and report the station as stopped/engine
unavailable; starting a station or decoding audio needs the real engine stack.
Set `VD_SECURE_COOKIES=0` only for local HTTP development; production uses
secure cookies over HTTPS.

## Frontend

Install locked dependencies and use the Vite dev server:

```bash
cd frontend
npm ci
npm run dev          # http://127.0.0.1:5173
```

Vite proxies `/api`, `/radio.mp3`, `/radio.m3u`, `/radio.pls` and SSE to the
local backend (`127.0.0.1:8100`) and Icecast (`127.0.0.1:8101`). The admin panel
is served at `/admin/`, the public player at `/`. A built bundle can be checked
with:

```bash
npm run typecheck
npm run build
npm run preview
```

`npm run build` runs `tsc --noEmit` and `vite build`; `npm run test:unit` runs
Vitest on `tests/unit/**/*.test.ts`; `npm run test:e2e` runs Playwright specs
against `tests/mock-server.mjs` on `http://127.0.0.1:4199`. Playwright requires
a free port 4199 and Chromium (`npx playwright install chromium`). The mock
server simulates API responses for UI behavior; it is not a substitute for the
isolated real-engine stand below.

## Isolated real-engine stand

`tests/e2e/harness_setup.sh` creates a separate test instance with its own
database, music/covers, API on `127.0.0.1:8301`, Icecast on `127.0.0.1:8401`,
Liquidsoap test unit, proxy on `127.0.0.1:8300` and a local deterministic QRNG
provider on `127.0.0.1:8302`. It is intended for a Linux host with systemd,
Liquidsoap and Icecast available; it requires root privileges to manage the
dedicated `vanilla-dream-radio-e2e-*` units and never touches production units,
ports, database or music. It expects the deployed tree/frontend build paths
(`/opt/vanilla-dream-radio/current` and `/opt/vanilla-dream-radio/frontend-dist`
by default; override with `VDR_E2E_APP` and `VDR_E2E_DIST`).

Flows in `tests/e2e/` use the isolated stand with real audio and API calls:

```text
api_flow.py                    API product flow against a running instance
playwright_flow.py             real-browser product scenarios
stress_checks.py               larger library, real audio signal, stream changes
media_flow.py                  import/duplicates/editor/downloads/ZIP export
core03_flow.py                 real queue/playlist switching with Liquidsoap
media03_flow.py                replacement of a playing track
stability05_cycles_flow.py     pass cycles, rotation and remainder checks
rng_runtime_flow.py            per-source QRNG buffers through real playback
dns_failover_origins.py        isolated HTTPS fallback/browser stack
dns_zone_local.py              local BIND/authority integration with Node 22
```

`make_fixtures.py` creates small synthetic MP3 tones for the flows; fixtures
remain test data and must not be imported into production. Other scripts in
`tests/e2e/` that mention `/opt/vanilla-dream-radio` or production host checks
(`server_check.py`, `api_flow.py`) are for an authorized live check only and
require explicit operator parameters; they are not part of the credential-free
local test path.

`backend/tests/real_ui_server.py` provides a local FastAPI server with isolated
temporary state and test seams for browser checks. The non-default
`frontend/tests/real/playwright.real.config.ts` uses the repository
`backend/.venv` interpreter (`.venv/bin/python` on Linux, `Scripts/python.exe` on
Windows) or the `VD_REAL_PYTHON` override.

## Deployment script checks

Shell deployment tooling is not executed by the unit tests. For documentation or
script-only changes, verify syntax without touching a host:

```bash
bash -n deploy/install.sh deploy/update.sh deploy/permissions.sh \
  deploy/caddy/site.sh deploy/dns/timers.sh \
  deploy/dns/install_primary.sh deploy/dns/backup_primary.sh
python3 -m py_compile deploy/dns/prepare.py deploy/radio_env.py
```

The deployment tests in `backend/tests/test_deploy_update.py` exercise the
pure helper functions of `deploy/update.sh` in isolation. Do not run
`install.sh`, `update.sh` or the DNS scripts against production for a
documentation change.
