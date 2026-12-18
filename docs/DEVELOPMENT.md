# Development and local testing

This document covers the development workspace, isolated local configuration and
test suites for the 2.2.1 platform and station runtime. Production deployment
and recovery procedures are in [`RUNBOOK.md`](RUNBOOK.md); platform architecture
and contracts are in [`PLATFORM.md`](PLATFORM.md); DNS tooling is in
[`DNS.md`](DNS.md).

## Environment model

- **Development:** Linux shell in Docker or WSL. The container/WSL workspace is
  only a development tool; no containerization is required to run the platform
  or a station. There is no Dockerfile or Compose file in this repository and
  production does not use Docker.
- **Production:** native systemd services on Ubuntu 24.04 with Icecast 2.4,
  Liquidsoap 2.2, Caddy, FFmpeg, Python 3.12, the gateway user `vdradio` and
  per-station users `vdradio-<station_id>`. Gateway (`127.0.0.1:8100`), station
  backends (`127.0.0.1:8201+`) and shared Icecast (`127.0.0.1:8101`) listen on
  localhost only.
- **Tests:** backend tests use temporary directories and simulated
  engine/systemd/Icecast/provider boundaries; frontend unit tests and the default
  Playwright suite use a mock server. Neither requires production credentials,
  root, systemd or network access to production. A full station audio/queue check
  runs against an isolated Linux host stand with real Liquidsoap and Icecast
  (see below). Station provisioning, migration and deploy helpers have isolated
  filesystem tests (`--prefix`/temporary roots).

### Requirements

- Python 3.12 (project runtime; verified with 3.12.16)
- Node.js 22 and npm (verified with Node 22.24 and npm 10.9)
- FFmpeg in `PATH` (required for real audio validation; `VD_FFMPEG_PATH` can
  override the binary path)
- Git and a Linux shell
- Optional for the full engine or operational checks: Icecast 2.4, Liquidsoap
  2.2, Caddy, BIND 9 utilities, OpenSSL, Chromium for Playwright

Exact Python packages are pinned in `backend/requirements.txt` and
`backend/requirements-dev.txt` (which includes the runtime requirements plus
pytest and httpx; `httpx` is also a runtime dependency of the platform gateway
proxy). Frontend dependencies are locked in `frontend/package-lock.json`.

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

The suite creates temporary SQLite station databases, music/covers and engine
directories, and uses fake systemd/Icecast/engine/provider boundaries. Platform
gateway tests live in `tests/test_platform_*.py` (registry/inheritance/slugs,
auth/ACL/invitations, proxy/public rewrites, QRNG/logos, backups/restore,
resources/services/domains, compatibility and runtime integration) and use
isolated tmp directories, a fake station/Icecast ASGI transport, fake lifecycle
runner and deterministic provider stubs. Worker IPC protocol/auth/socket
permissions, origin-role resolution, durable pending/failed creation cleanup,
the shared disk ledger, engine lifecycle (station backend → gateway HMAC IPC →
root worker guard/desired sync), account block/unblock/delete and immediate
revocation, playback-operation phases/correlation and sanitized error
boundaries, platform DNS/HTTPS monitoring statuses, admin navigation/settings
and the premium player/public queue are covered by
`test_network08_deploy.py`, `test_platform_*.py`, `test_platform_engine_lifecycle.py`,
`test_platform_domains_monitor.py`, `test_runtime13_storage.py`,
`test_public_queue.py`, `test_platform_public_queue.py`, the 2.1.4
`test_polish16_state.py`/`test_polish16_text.py`/`test_platform_accounts16.py`
suites, media enrichment and searchable-select suites
(`test_media_enrichment_*.py`, `enrichment.spec.ts`,
`searchable-select.spec.ts`) and the Playwright `experience12-*`,
`admin13-nav.spec.ts`, `storage13.spec.ts`, `origins.spec.ts` and
`polish16-*` specs; station runtime
changes are covered by
`test_network08_runtime.py`, deploy/migration/Caddy/systemd/stationctl/backup_v2
checks by `test_network08_deploy.py` and `test_deploy_update.py`. No production
ANU quota or network access is used. A few POSIX-only permission/ownership checks
are skipped on non-POSIX hosts.

### Isolated local platform gateway

The platform reads `VD_*` from the process environment (it does not load `.env`
by itself). A minimal local gateway with zero stations needs no root and no
audio engine. `deploy/migrate_v2.py init-fresh` creates the registry and owner
account without touching production paths when pointed at a workspace directory:

```bash
cd /path/to/vanilla-dream
DEV="$PWD/.tmp/dev"
mkdir -p "$DEV/stations"

export VD_PLATFORM_DB="$DEV/platform.db"
export VD_PLATFORM_DATA_DIR="$DEV/stations"
export VD_PLATFORM_BACKUPS_DIR="$DEV/backups"
export VD_PUBLIC_BASE_URL="http://127.0.0.1:8100"
export VD_SECURE_COOKIES=0
export VD_PLATFORM_BACKUP_SCHEDULER=0

printf '%s\n' 'change-me-locally' > "$DEV/owner-password"
../.venv/bin/python deploy/migrate_v2.py init-fresh \
  --platform-db "$DEV/platform.db" --owner-username owner \
  --admin-password-file "$DEV/owner-password"

cd backend
../.venv/bin/python -m uvicorn app.platform_main:app --host 127.0.0.1 --port 8100
```

Check `curl -s http://127.0.0.1:8100/api/public/stations` (empty list is a valid
state) and `curl -s http://127.0.0.1:8100/origins.json` (resolved
primary/reserve roles) and `GET /api/auth/me` (unauthenticated). In this minimal
mode the gateway is fully usable for zero-station inspection, auth, defaults,
resources, domains and invites. Creating a station in production goes through
`VD_PLATFORM_PROVISION_SOCKET` to the root
`vanilla-dream-radio-provision.service` (`deploy/provision_worker.py`, HMAC
token, fixed allowlist); local tests inject a runner or configure the narrow CLI
fallback `VD_PLATFORM_RUNTIME_COMMAND`. Without a worker or helper the API
returns an honest 502 with `error_id`/`correlation_id` and rolls back the
registry row/directories rather than pretending success. Test helpers inject a
fake runner; `deploy/stationctl.sh` has an isolated
`VDR_PREFIX`/`VDR_SYSTEMCTL` mode used by tests that expects a prepared test
prefix layout. Never point a local trial at production units/ports. For real
content, use the isolated stand below; `/api/internal/station/...` settings
pushes report the station backend unavailable in the minimal setup and the
management UI shows honest stopped/error states.

### Isolated local station runtime configuration

The station runtime (`app.main:app`) also runs standalone for station-core
development and tests. Its legacy root paths exist only inside the station
runtime for compatibility/tests; the public platform surface is the gateway's
canonical `/<slug>/...` routes. A minimal local station config (`.tmp/` is
ignored by Git):

```bash
cd /path/to/vanilla-dream
DEV="$PWD/.tmp/station"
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

cd backend
../.venv/bin/python -m app.cli init-db
printf '%s\n' 'change-me-locally' | ../.venv/bin/python -m app.cli set-password
../.venv/bin/python -m app.cli check-config
../.venv/bin/python -m uvicorn app.main:app --host 127.0.0.1 --port 8301
```

Useful station CLI subcommands are `init-db`, `set-password`,
`password-is-set`, `check-config` and `backup --dest <directory>`. The station
runtime starts without Icecast or Liquidsoap and reports stopped/engine
unavailable; starting a station or decoding audio needs the real engine stack.
In production, each station instead receives its own
`/etc/vanilla-dream-radio/stations/<id>/env` from provisioning (station id/slug,
port, directories, mount `/s-<id>.mp3`, unique per-mount Icecast credentials and
the per-station HMAC-derived platform token),
so all paths/units derive from immutable station identity. Set
`VD_SECURE_COOKIES=0` only for local HTTP development; production uses secure
cookies over HTTPS.

## Frontend

Install locked dependencies and use the Vite dev server:

```bash
cd frontend
npm ci
npm run dev          # http://127.0.0.1:5173
```

Vite proxies `/api` (including SSE) to the local backend on `127.0.0.1:8100`
and the legacy root `/radio.*` entries to `127.0.0.1:8100`/`8101`. Canonical
`/<slug>/radio.mp3|m3u|pls` routes are served by Caddy/gateway in production and
on the front-door stand; the SPA routes are:

- `/` and `/<slug>/` — premium public player (full-screen artwork/hero,
  swipeable station deck, collapsed/half/full bottom sheet with Links/Queue/
  History/About, catalog from `/origins.json` + public stations, hidden direct
  link, stopped/empty/friendly-unavailable states, read-only queue/history and
  direct links across origins);
- `/admin` — login or station index;
- `/admin/stations/<slug>/{library,playlists,playlists/:id,schedule,settings}` —
  station panel; sidebar sections are Обзор/Медиатека/Плейлисты/Расписание/
  Настройки (no separate «Управление» block; «Все станции» and «Создать радио»
  are in the station switcher, `/admin/all-stations` remains direct);
- `/admin/settings` — unified settings with horizontal tabs «Станция»,
  «Администраторы» (owner), «Платформа» (owner):
  `/admin/settings/station` (redirects to the selected station's settings tab or
  an empty/create state), `/admin/settings/admins`, `/admin/settings/platform`;
  legacy `/admin/admins` and `/admin/platform/*` redirect to the matching tab;
- `/admin/all-stations`, `/invite/<token>`, `/reset/<token>` — all stations,
  invitation accept and password reset.

A built bundle can be checked with:

```bash
npm run typecheck
npm run build
npm run preview
```

`npm run build` runs `tsc --noEmit` and `vite build`; `npm run test:unit` runs
Vitest on `tests/unit/**/*.test.ts`; `npm run test:e2e` runs Playwright specs
against `tests/mock-server.mjs` on `http://127.0.0.1:4199` (Playwright requires a
free port 4199 and Chromium: `npx playwright install chromium`). The mock server
simulates the platform station/admin/platform APIs and UI behavior; it is not a
substitute for real audio, Caddy routing or the isolated real-engine stand.

## Isolated real-engine stand

`tests/e2e/harness_setup.sh` creates a separate **station-runtime** instance
with its own database, music/covers, API on `127.0.0.1:8301`, Icecast on
`127.0.0.1:8401`, Liquidsoap test unit, proxy on `127.0.0.1:8300` and a local
deterministic QRNG provider on `127.0.0.1:8302`. It is intended for a Linux host
with systemd, Liquidsoap and Icecast available; it requires root privileges to
manage the dedicated `vanilla-dream-radio-e2e-*` units and never touches
production units, ports, database or music. It expects the deployed tree/frontend
build paths (`/opt/vanilla-dream-radio/current` and
`/opt/vanilla-dream-radio/frontend-dist` by default; override with `VDR_E2E_APP`
and `VDR_E2E_DIST`). This stand runs the station runtime directly in legacy
single-station mode (its scripts use the station-core API/root routes), so it is
useful for real audio/queue/QRNG/media core checks; it is not proof of the
public gateway's canonical routing or multi-station ACL/provisioning.

Flows in `tests/e2e/` use the isolated stand with real audio and API calls:

```text
api_flow.py                    station-core API product flow against a running instance
playwright_flow.py             real-browser station UI scenarios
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

For multi-station platform work, backend tests cover the gateway/registry/ACL/
proxy/QRNG/backup/migration contracts with isolated fakes and a real station
runtime via ASGI (`test_platform_integration.py`), while a physical multi-station
audio stand requires native systemd provisioning (`deploy/station_provision.py`
with a test prefix/systemd, `vd-stationctl`, shared Icecast mount reload) on the
host; never create lasting dummy public stations in production for tests.

`backend/tests/real_ui_server.py` provides a local FastAPI station server with
isolated temporary state and test seams for browser checks. The non-default
`frontend/tests/real/playwright.real.config.ts` uses the repository
`backend/.venv` interpreter (`.venv/bin/python` on Linux, `Scripts/python.exe` on
Windows) or the `VD_REAL_PYTHON` override. For platform UI browser checks, use
the mock server (or an isolated gateway stand) rather than production data.

## Deployment and migration script checks

Shell deployment tooling is not executed by the unit tests. For documentation or
script-only changes, verify syntax without touching a host:

```bash
bash -n deploy/install.sh deploy/update.sh deploy/permissions.sh \
  deploy/caddy/site.sh deploy/stationctl.sh deploy/dns/timers.sh \
  deploy/dns/install_primary.sh deploy/dns/backup_primary.sh
python3 -m py_compile deploy/dns/prepare.py deploy/radio_env.py \
  deploy/platform_env.py deploy/station_provision.py deploy/icecast_config.py \
  deploy/backup_v2.py deploy/migrate_v2.py deploy/provision_worker.py
```

`backend/tests/test_network08_deploy.py`, `test_network08_runtime.py` and
`test_deploy_update.py` exercise migration, station provisioning, root worker
socket/authentication/IPC, static Caddy/systemd/sudoers wiring, Icecast
per-mount credentials and pure deploy helper functions in isolation. They do not run `install.sh`/`update.sh` or DNS scripts against
production. Use `python3 deploy/migrate_v2.py check` / `migrate --dry-run` and a
temporary `--prefix` tree for migration rehearsals; never test migration against
live production data.

Useful isolated migration rehearsal (prefix contains the full legacy layout
etc/var/srv):

```bash
python3 deploy/migrate_v2.py check --prefix "$TMP/root"
python3 deploy/migrate_v2.py migrate --prefix "$TMP/root" --dry-run
python3 deploy/migrate_v2.py migrate --prefix "$TMP/root"
python3 deploy/migrate_v2.py rollback-manifest "$TMP/root/var/backups/vanilla-dream-radio/v2-migration/<stamp>/manifest.json"
```
