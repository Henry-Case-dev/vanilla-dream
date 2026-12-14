# AGENTS.md — Vanilla Dream Radio

Self-hosted multi-station internet radio platform (2.0.0): a FastAPI platform
gateway owns accounts, ACL, registry and lifecycle; each station runs an
isolated FastAPI backend with its own SQLite/media/Liquidsoap; one shared
Icecast distributes per-station mounts; a React player/panel is the only user
interface.

## Rules

- **Never touch Adminbot** (`C:\Code\Python\adminbot`, `admin_bot.service`, its
  Caddy site, database, ports or secrets). It shares the VPS and must keep
  working. Radio has its own user `vdradio`, station users `vdradio-<station_id>`,
  units `vanilla-dream-radio-*`, databases, venvs, directories and Caddy site
  file.
- **Platform gateway + isolated station runtimes.** The gateway
  (`app.platform_main:app`, `vanilla-dream-radio-api.service`) listens on
  127.0.0.1:8100. Each station backend (`app.main:app`) listens on its own
  loopback port (8201+) with its own SQLite, music, covers, runtime and systemd
  templates `vanilla-dream-radio-station@<id>`/`vanilla-dream-radio-liquidsoap@<id>`.
  Never expose station ports, Icecast admin, the Liquidsoap socket or internal
  gateway/station endpoints (`/api/internal/*`, `/internal/*`).
- **Shared Icecast with isolated mounts.** One shared Icecast service on
  127.0.0.1:8101 serves `/s-<station_id>.mp3` with per-station source
  credentials; ordinary station operations never restart the shared service or
  other stations. Station identity/storage/mounts use immutable `st_<hex>` ids;
  public/admin URLs use the canonical mutable `slug`.
- **Canonical URLs only.** Public player `/`, station player `/<slug>/`, direct
  `/<slug>/radio.mp3|m3u|pls`, public API `/api/public/stations/<slug>/...`,
  admin `/admin/stations/<slug>/...`, platform `/admin/platform`, accounts
  `/admin/admins`, all stations `/admin/all-stations`. Legacy single-station
  root routes (`/radio.mp3`, `/radio.m3u`, `/radio.pls`,
  `/api/public/now-playing`, `/api/public/history`) are intentionally not
  served (404): do not add redirects, aliases or first-station fallbacks.
- **The backend owns programming.** Queue, shuffle, repeat, rotation, schedule
  and manual overrides are decided in Python per station. Liquidsoap only plays
  the prepared requests and reports real track starts through `on_track`. Do not
  add a second shuffle/repeat inside Liquidsoap.
- **One encoder per station.** No per-listener transcoding, no HLS, no extra
  bitrate ladder.
- **Privilege boundary.** The gateway runs as `vdradio` with exactly one narrow
  sudo helper `/usr/local/sbin/vd-stationctl` (fixed vocabulary, validated
  `st_<hex>` ids, no arbitrary systemctl/shell/paths; see `deploy/sudoers/`).
  Station provisioning/removal/fix-ownership goes through it, never a web shell.

## Secrets

Never commit `.env`, passwords, tokens, keys, the DuckDNS token, databases or
music. Production secrets live only under `/etc/vanilla-dream-radio/` (env and
Icecast configs `0640 root:vdradio`; per-station configs under `stations/`),
`/etc/vanilla-dream-dns/renew.env` (root 0600), `/var/lib/vanilla-dream-radio/`
(`platform.db`, station DBs, `platform.secret`; 0600/0750) and
`/etc/vanilla-dream-dns/`. The repository is public: check `git diff --cached`
before every commit. ANU keys are stored encrypted in the platform/station DB
and are never returned by API, logs or docs.

## Commands

```bash
# backend tests (local, Python 3.12 venv from repo root)
python3.12 -m venv .venv && .venv/bin/pip install -r backend/requirements-dev.txt
cd backend && ../.venv/bin/python -m pytest -q

# frontend typecheck, unit tests and build
cd frontend && npm ci && npm run typecheck && npm run test:unit && npm run build

# platform migration 1.5.1 -> 2.0.0 (safe preview/check, idempotent migrate)
sudo python3 deploy/migrate_v2.py check
sudo python3 deploy/migrate_v2.py migrate --dry-run
sudo python3 deploy/migrate_v2.py migrate
sudo python3 deploy/migrate_v2.py rollback-manifest <manifest-path>

# first installation on the VPS (idempotent; fresh = zero stations, existing 1.5.1 migrated)
sudo bash deploy/install.sh --sha <sha> --admin-password-file <path>
# or on the host: run the staged release's own script (update.sh re-execs it)
sudo bash /opt/vanilla-dream-radio/releases/<sha>/deploy/update.sh --sha <sha> --frontend <tar.gz>

# deploy a new commit from a developer machine (builds frontend, pushes main, stages release)
pwsh deploy/deploy.ps1

# narrow runtime helper (root; called by gateway via sudo)
sudo /usr/local/sbin/vd-stationctl start|stop|restart <station_id>
sudo /usr/local/sbin/vd-stationctl provision <station_id> <slug> <port> <name>
sudo /usr/local/sbin/vd-stationctl deprovision <station_id>
sudo /usr/local/sbin/vd-stationctl fix-ownership <station_id>
sudo /usr/local/sbin/vd-stationctl sync-icecast

# runtime checks
curl -s http://127.0.0.1:8100/api/public/stations
curl -s http://127.0.0.1:8101/status-json.xsl | head -c 400
systemctl status vanilla-dream-radio-api vanilla-dream-radio-icecast
systemctl status "vanilla-dream-radio-station@<station_id>" "vanilla-dream-radio-liquidsoap@<station_id>"
```

## Deployment and data rules

- Production must correspond to a specific Git commit (`/opt/vanilla-dream-radio/current`).
  Keep canonical links station-scoped; the first/migrated station has no
  special privileges or routing.
- Re-running `deploy/install.sh` or `deploy/update.sh` must never recreate the
  database, delete music or overwrite real settings with templates; migration
  must refuse ambiguous/unsafe states and preserve a rollback manifest.
- Any Caddy change: validate, reload, then verify Adminbot health **and** radio
  endpoints; roll back only our own site file on failure. Caddy must return 404
  for legacy root audio and never expose `/api/internal/*` or `/internal/*`.
- The engine is started by the station runtime only when `desired_state=playing`.
  Ordinary station create/start/stop/rename never restarts shared Icecast or
  other stations; use SIGHUP for mount config changes.
- Station user backups are off by default; full backups require real free-space
  checks and restore replaces only the selected station. The daily
  infrastructure backup (`deploy/backup_v2.py`) copies only platform/station
  SQLite DBs (no music). Never create automatic full media archives implicitly.
- Preserve DNS/BIND/DNSHE/timers, HTTPS origins, Adminbot and unrelated services.
  Do not change global harness files from inside the container.

## Visual verification is mandatory

Any frontend change is checked in a real browser (desktop 1920×1080, 1366×768,
mobile 390 px) with screenshots, no console errors, and the states
loading/empty/error. Do not claim a UI change works from source alone.
