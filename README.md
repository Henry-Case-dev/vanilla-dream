# Vanilla Dream Radio

Self-hosted internet radio for a small community: a continuous MP3 stream, a
public web player and a browser control panel. Built to replace a paid radio
hosting account with something one person can run on a single VPS. Current version: **1.5.1**.

- **Liquidsoap** decodes and encodes the stream, **Icecast** distributes it.
- **FastAPI + SQLite** owns the library, playlists, rotation, schedule, queue
  and station state. One process, no broker, no second database.
- **React + Vite** (static build) provides the public player and the admin panel.
- Every configured station address (one primary plus reserves) is served by the
  same Caddy instance with automatic HTTPS.

## Features

- Library with drag-and-drop batch upload, progress per file, Mutagen tags and
  embedded cover extraction, Cyrillic/Unicode safe.
- Duplicate-safe import: identical files and matching tags are never silently
  rejected or overwritten; the owner reviews matches in one dialog and decides
  per file or in bulk, keeping independent copies when needed.
- Per-track editor for title, artist, album and a custom cover (with return to
  the original), applied without touching the source file.
- Download a single track (with current tags or as the original file), a
  selection, a playlist or the whole library as a ZIP with `playlist.m3u8`.
- **«Вся медиатека»** — a system playlist that always contains every available
  track; new uploads join it automatically, deleted files leave it, and it plays
  with shuffle and repeat out of the box, so the station works without any
  manual playlist setup.
- Playlists with ordering, shuffle cycles, repeat modes and their own covers
  (uploaded or derived from the tracks).
- Rotation across playlists (sequential, by track count, random).
- Weekly schedule in a configurable IANA timezone with overnight rules,
  priorities and transition modes.
- Queue that reflects what the engine will actually play, with manual
  "play now" / "play next" interventions that do not disable the schedule.
- Station control (start, stop, restart, skip) as real systemd operations, with
  desired state, actual unit state and stream availability kept separate.
- Public player, M3U/PLS playlists, direct MP3 endpoint (also over plain HTTP for
  Minecraft's World Radio mod), now-playing metadata and listener counts from
  Icecast statistics.
- Several independently deployed HTTPS addresses for the station. The public
  player and metadata switch to a working reserve without reloading the page;
  the active audio stream keeps playing across metadata fallback.
- Admin card «Домены и доступность» with per-address DNS/HTTPS/certificate and
  broadcast observations, authoritative DNS provider status, Hidden Primary
  zone state and the DNSHE registration/automatic-renewal state. The HTTPS
  check runs from the station server; DNS is checked through the configured
  resolvers and authoritative servers.
- BIND generator and standalone Hidden Primary restore tooling, private DNS
  state backup/restore, DNSHE renewal with a durable pending marker and explicit
  recovery from an ambiguous provider response.

## Requirements

Ubuntu 24.04 (or similar), Icecast 2.4, Liquidsoap 2.2, Python 3.12, Caddy for
TLS termination, ffmpeg for media probing. The optional Hidden Primary uses
BIND 9. No Docker, no Redis, no external application services.

## Install

```bash
sudo bash deploy/install.sh --sha <git-commit> --admin-password-file /root/vdr-password
```

The script is idempotent: it creates the `vdradio` user, directories, virtual
environment, secrets, systemd units, sudoers allow-list, log rotation and the
Caddy site, initialises the database and leaves the station stopped until you
start it from the panel.

The Hidden Primary DNS service is installed and restored separately with
`deploy/dns/install_primary.sh`; ordinary application installs and updates do
not start, stop or reconfigure BIND. See [`docs/DNS.md`](docs/DNS.md) and
[`docs/RUNBOOK.md`](docs/RUNBOOK.md).

## Update

```bash
pwsh deploy/deploy.ps1        # builds the frontend, pushes main, updates the server
```

The server keeps three releases under `/opt/vanilla-dream-radio/releases` and
rolls back the symlink if the API does not become healthy. The database, music,
covers, settings, DNS zone and Adminbot are not recreated or reset by an update.

## Configuration

Runtime configuration is environment based (`VD_*`, see `.env.example`) and is
written to `/etc/vanilla-dream-radio/env` on the server. Station name,
description, genre and bitrate are editable in the panel; a bitrate change
restarts the engine. `VD_PUBLIC_ORIGINS` is the explicit allowed address pool;
when omitted or empty, the legacy DuckDNS default is kept for older
installations.
DNSHE renewal configuration lives in `/etc/vanilla-dream-dns/renew.env` and is
described in [`docs/DNS.md`](docs/DNS.md).

## Layout on the server

| Path | Contents |
| --- | --- |
| `/opt/vanilla-dream-radio/current` | checked-out release (code) |
| `/opt/vanilla-dream-radio/venv` | Python environment |
| `/opt/vanilla-dream-radio/frontend-dist` | static frontend build |
| `/srv/vanilla-dream-radio/music` | audio files |
| `/srv/vanilla-dream-radio/covers` | extracted covers and playlist covers |
| `/var/lib/vanilla-dream-radio` | SQLite database and state |
| `/etc/vanilla-dream-radio` | configuration and secrets |
| `/var/backups/vanilla-dream-radio` | daily compact database backups |
| `/etc/bind/vanilla-dream/current` | Hidden Primary BIND configuration (optional) |
| `/etc/vanilla-dream-dns` | DNSHE renewal environment (root only) |

## Screenshots

| Public player | Admin overview |
| --- | --- |
| ![Public player](docs/screenshots/public-player.jpg) | ![Admin overview](docs/screenshots/overview.jpg) |

| Library | Schedule |
| --- | --- |
| ![Library](docs/screenshots/library.jpg) | ![Schedule](docs/screenshots/schedule.jpg) |

## Tests

```bash
cd backend && python -m pytest -q                    # backend behaviour
cd frontend && npm run test:unit && npm run test:e2e # UI unit and Playwright
python tests/e2e/dns_failover_origins.py             # isolated origins/browser
```

Operational DNS checks and recovery commands are in [`docs/DNS.md`](docs/DNS.md)
and [`docs/RUNBOOK.md`](docs/RUNBOOK.md). Release acceptance records are in
[`tests/evidence/`](tests/evidence/).

## Change history

<details>
<summary>Change history</summary>

- **1.5.1** — DNSHE renewal follows the documented free 180-day window without
  undocumented price fields; ambiguous responses recover through read-only
  verification without duplicate POSTs. Public metadata and history fall back
  on stalled origins while audio continues; monitoring separates domain/HTTPS,
  certificate, broadcast and DNS-provider states; Hidden Primary installation
  and private backup are reproducible; explicit `VD_PUBLIC_ORIGINS` no longer
  forces DuckDNS. See [`CHANGELOG.md`](CHANGELOG.md).
- **1.5.0** — reserve stream addresses, DNS failover and monitoring, hidden
  primary and DNSHE renewal tooling.
- **1.4.2 and earlier** — see [`CHANGELOG.md`](CHANGELOG.md).

</details>

## Licence

No licence is granted for this source. All rights reserved by the author.
