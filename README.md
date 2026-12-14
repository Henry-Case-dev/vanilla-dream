# Vanilla Dream Radio

**Self-hosted internet radio with a web player and station management dashboard**

Vanilla Dream Radio is a self-hosted internet radio station with a continuous
audio stream, a public web player and a browser-based management dashboard. It
provides media library management, playlist automation, scheduling and resilient
stream access without a commercial radio hosting platform.

Public player: <https://vanilla-dream.cc.cd/> (primary HTTPS address). The
independent DuckDNS address <https://vanilladream.duckdns.org/> is a reserve
origin. Direct stream links are `/radio.mp3`, `/radio.m3u` and `/radio.pls` on
each configured address.

## Features

- **Continuous stream and public player.** One shared MP3 stereo stream
  (44.1 kHz, default 128 kbps, selectable bitrate) from Liquidsoap/Icecast;
  player shows track, cover, progress, source, listeners and history, with
  local volume and direct MP3/M3U/PLS links for VLC, mobile players and
  compatible clients such as World Radio for Minecraft.
- **Resilient origins.** Explicit HTTPS addresses (`VD_PUBLIC_ORIGINS`);
  metadata, history, covers and links fall back to a working reserve without
  reloading while the active audio stream keeps playing.
- **Admin panel.** Overview, library, playlists, rotation, weekly schedule,
  queue, station control, settings, storage/services and «Домены и
  доступность» (DNS/HTTPS/certificate, providers, Hidden Primary, renewal).
- **Media library.** Batch drag-and-drop upload with per-file progress, Mutagen
  tags, embedded covers, Unicode-safe metadata, search/sort/paging and FFmpeg
  decode validation. Formats: MP3, FLAC, OGG, M4A.
- **Duplicate-safe import.** SHA-256 and tag matches require an explicit choice:
  save an independent copy, skip or replace; nothing is silently overwritten.
- **Editing and replacement.** Panel edits title/artist/album and custom cover
  (API also supports genre/year) without touching source audio; custom covers
  revert to original. Replacement preserves user-edited fields, validates audio
  before switching and retains the old version while in use.
- **Downloads and exports.** Single track with tags or original bytes, selected
  files, playlist or whole library as ZIP with `playlist.m3u8`; snapshotted
  background jobs report missing items honestly.
- **Playlists, rotation, queue and schedule.** Playlist ordering/covers,
  shuffle/repeat, sequential/by-count/random rotation, system playlist **«Вся
  медиатека»** with automatic membership, engine queue with play-now/play-next
  inserts and source switches, and weekly schedule in an IANA timezone with
  overnight rules and priorities.
- **Shuffle randomness.** Existing shuffle uses one chain: ANU (when configured
  and reachable) → LfDR → local `SystemRandom`; it is not a separate mode and
  shuffle off uses no entropy. The ANU key stays server-side with a persisted
  monthly quota; without providers shuffle still works via the local fallback,
  without a quantum guarantee.
- **DNS resilience.** BIND 9 Hidden Primary holds the zone; DNSHE delegates it
  to independent secondaries le_dns and 1984 Hosting. DuckDNS is a separate
  reserve origin, not an authoritative secondary.
  Monitoring separates domain/DNS, HTTPS/certificate, providers, Hidden
  Primary and actual broadcast state. DNSHE renewal uses a timer with a durable
  pending marker; Hidden Primary has separate install/backup/restore tooling.
- **Operations.** Idempotent install, staged updates with per-release
  virtualenvs, health/audio checks, schema-aware rollback, daily compact SQLite
  backups and systemd resource limits.

## Architecture

```mermaid
flowchart LR
  Browser["Browser: public player / admin panel"] --> Caddy["Caddy: HTTPS entry point"]
  Players["External players"] --> Caddy
  Caddy -->|"/radio.mp3"| Icecast["Icecast 127.0.0.1:8101"]
  Caddy -->|"/api/public, /api/admin, /api/auth"| API["FastAPI 127.0.0.1:8100"]
  Caddy -->|"static SPA"| SPA["React build"]
  SPA -->|"API calls"| API
  API --> DB[("SQLite: library, playlists, queue, schedule, settings")]
  API -->|"prepared queue + vd_sync"| Liquidsoap["Liquidsoap (unprivileged)"]
  Liquidsoap -->|"encoded MP3"| Icecast
  Icecast --> Listeners["Listeners"]
  Liquidsoap -->|"on_track callback"| API
  QRNG["Optional QRNG: ANU -> LfDR -> SystemRandom"] -.->|"shuffle bytes"| API
  DNSHE["DNSHE delegation"] --> Secondaries["le_dns / 1984 Hosting secondaries"]
  BIND["Hidden Primary BIND 9"] -->|"AXFR/IXFR + NOTIFY"| Secondaries
  DuckDNS["DuckDNS reserve origin"] --> Caddy
  Timers["systemd timers: monitoring, renewal, backups"] -.->|"observe / protect"| API
  Timers -.->|"renewal check"| DNSHE
```

The backend owns programming: library membership, playlists, pass cycles,
shuffle/repeat, rotation, schedule, overrides, queue and history live in SQLite
and Python. Liquidsoap only decodes/encodes prepared requests and reports actual
starts; it has no second shuffle, repeat or scheduler. DNS serves names, not
audio; timers are operational infrastructure. See
[`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md).

### Stack and versions

| Area | Components |
| --- | --- |
| Backend | Python 3.12, FastAPI 0.165, Uvicorn 0.54, SQLite (schema 6), Mutagen 1.48, Pillow 13, python-multipart 0.0.34, tzdata 2026.6 |
| Audio / edge | Ubuntu 24.04, Icecast 2.4, Liquidsoap 2.2 (validated 2.2.4), FFmpeg, Caddy, systemd |
| Frontend | React 18.3, TypeScript 5.7, Vite 6, React Router 6.30 (6.30.6 in lockfile), lucide-react 0.469, Node.js 22 for build/tests |
| Tests | pytest 9.2, httpx 0.28, Vitest 3.2, Playwright 1.64, isolated Python/Node e2e flows |
| DNS / ops | BIND 9 Hidden Primary, le_dns, 1984 Hosting, DuckDNS reserve, DNSHE tooling, systemd timers |

Exact pins are in `backend/requirements.txt`, `backend/requirements-dev.txt`
and `frontend/package-lock.json`.

Runtime configuration uses `VD_*` environment variables (see `.env.example`).
An explicit `VD_PUBLIC_ORIGINS` list is authoritative (DuckDNS is not added
implicitly); when it is omitted or empty, older installations keep the legacy
DuckDNS default.

## Quick start

Local development needs no production credentials or audio engine. Production
is native systemd on Ubuntu 24.04; Docker/WSL is only a development environment
(no Dockerfile/Compose). See [`docs/DEVELOPMENT.md`](docs/DEVELOPMENT.md) for
isolated configuration and the host-level engine stand.

Requirements: Linux shell, Python 3.12, Node.js 22 with npm, FFmpeg, Git.

```bash
python3.12 -m venv .venv
.venv/bin/pip install -r backend/requirements-dev.txt
cd frontend && npm ci && cd ..
cp .env.example .env
# Edit .env: local paths, VD_PUBLIC_BASE_URL=http://127.0.0.1:8100, VD_SECURE_COOKIES=0
set -a; . ./.env; set +a     # .env is not loaded automatically; app reads VD_* env
cd backend
../.venv/bin/python -m app.cli init-db
printf '%s\n' 'change-me-locally' | ../.venv/bin/python -m app.cli set-password
../.venv/bin/python -m uvicorn app.main:app --host 127.0.0.1 --port 8100
```

In a second terminal start Vite (proxies `/api`, `/radio.*`, SSE to
`127.0.0.1:8100`/`8101`). This minimal setup shows honest “engine off” states,
not a full station; full audio needs the isolated Linux stand
(`tests/e2e/harness_setup.sh`) and runbooks.

```bash
cd frontend && npm run dev    # http://127.0.0.1:5173
```

## Testing

```bash
cd backend && ../.venv/bin/python -m pytest -q
cd frontend && npm run typecheck && npm run test:unit && npm run build
cd frontend && npm run test:e2e    # Playwright against tests/mock-server.mjs
```

Backend tests use temporary data and simulated engine/service boundaries; no
production credentials or running station are needed. Playwright uses a mock
server, needs Chromium (`npx playwright install chromium`) and a free port 4199;
it is not proof of real audio integration. Real-engine checks run against the
isolated host stand and are described in [`docs/DEVELOPMENT.md`](docs/DEVELOPMENT.md);
acceptance records live in [`tests/evidence/`](tests/evidence/README.md).

## Deployment and operations

Production targets Ubuntu 24.04 with systemd, Caddy, Icecast, Liquidsoap,
FFmpeg and Python 3.12. Installation is idempotent and leaves the station
stopped until started from the panel:

```bash
sudo bash deploy/install.sh --sha <git-commit> --admin-password-file <path-to-password-file>
```

It creates the `vdradio` user, service directories, virtualenv, secrets,
systemd units, sudoers allow-list, log rotation and Caddy site, and initializes
SQLite without overwriting existing data, music or settings. The optional
Hidden Primary BIND service is installed/restored separately with
`deploy/dns/install_primary.sh`; application installs and updates never start,
stop or reconfigure BIND.

Updates stage `releases/<sha>` with its own virtualenv, verify the frontend
artifact, back up state and roll back release/frontend/configuration on failed
health or stream checks. Rollback refuses a release whose `SCHEMA_VERSION` does
not match the live database. On a workstation with configured SSH access
`pwsh deploy/deploy.ps1` builds the frontend, pushes `main` and runs the staged
release script; on the host run the staged release’s own
`releases/<sha>/deploy/update.sh` per the runbook. There is no `deploy.sh`.

Operations, diagnostics, backup/restore, deploy/rollback and DNS procedures:
[`docs/RUNBOOK.md`](docs/RUNBOOK.md) and [`docs/DNS.md`](docs/DNS.md).

## Repository structure

```text
backend/       FastAPI app, schema, pytest suite
frontend/      React/TypeScript player and admin panel, unit and Playwright tests
radio/         Liquidsoap script and Icecast XML template
deploy/        install/update, systemd units, Caddy, DNS/BIND tooling
docs/          architecture, development, media library, public interfaces, runbook, DNS
tests/         isolated e2e flows and release acceptance evidence
```

## Documentation

| Document | Contents |
| --- | --- |
| [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) | Queue ownership, engine contract, state, cycles, media pipeline, failures, deployment |
| [`docs/DEVELOPMENT.md`](docs/DEVELOPMENT.md) | Docker/WSL, isolated config, commands, test suites, isolated engine stand |
| [`docs/MEDIA_LIBRARY.md`](docs/MEDIA_LIBRARY.md) | Import formats, duplicates, replacement, metadata/covers, deletion, exports |
| [`docs/PUBLIC_INTERFACES.md`](docs/PUBLIC_INTERFACES.md) | Stream/playlist URLs, public API/SSE, origins/fallback, auth/internal boundaries |
| [`docs/RUNBOOK.md`](docs/RUNBOOK.md) | Operations, diagnostics, backup/restore, deploy/rollback |
| [`docs/DNS.md`](docs/DNS.md) | Hidden Primary, delegation, providers, renewal, monitoring |
| [`CHANGELOG.md`](CHANGELOG.md) | Full release history |
| [`tests/evidence/`](tests/evidence/README.md) | Acceptance summaries and reproducible checks |

## Screenshots

Illustrative screenshots from an earlier release (the public address shown is
the legacy DuckDNS origin; the current primary is
<https://vanilla-dream.cc.cd/>):

| Public player | Admin overview |
| --- | --- |
| ![Public player](docs/screenshots/public-player.jpg) | ![Admin overview](docs/screenshots/overview.jpg) |

| Library | Schedule |
| --- | --- |
| ![Library](docs/screenshots/library.jpg) | ![Schedule](docs/screenshots/schedule.jpg) |

## Development approach

Vanilla Dream Radio is developed with AI-assisted engineering under owner
direction: the owner defines requirements, architectural constraints and
operational rules, diagnoses issues from real use and controls production;
implementation proceeds through OpenCode with agentic orchestration, independent
review and automated plus live acceptance checks. The owner does not write every
line by hand.

## Current state and limitations

- Single station on one VPS, one shared MP3 stream. No multi-station/tenancy,
  per-listener transcoding, HLS, public write API or multi-user admin roles;
  the panel has one administrator password.
- No SLA or high availability: VPS/network failure stops the stream; DNS and
  reserve origins improve name/address resilience only, and third-party players
  may cache the primary address without switching automatically.
- DNSHE, le_dns, 1984 Hosting and DuckDNS are external dependencies; monitoring
  and renewal timers report real state but cannot prevent provider outages.
- Quantum shuffle is opportunistic: ANU requires a key and quota, LfDR is an
  external free service, and `SystemRandom` is the final fallback.
- The release version lives in `VERSION` and `CHANGELOG.md`; the repository
  branch/candidate and deployed production commit can differ. See Git tags,
  GitHub Releases when published, and `tests/evidence/`.

## Change history and licence

See [`CHANGELOG.md`](CHANGELOG.md) and GitHub Releases/tags.

No licence is granted for this source. All rights reserved by the author.
