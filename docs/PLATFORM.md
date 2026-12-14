# Platform (2.0.0)

Vanilla Dream Radio 2.0.0 is a multi-station platform. A compact **platform
gateway** owns accounts, access control, the station registry, shared defaults,
QRNG, lifecycle and backup orchestration. Every station runs an isolated copy
of the station runtime with its own SQLite database, media, encoder and Icecast
mount; all stations share one React frontend, one Python codebase/version and
one Icecast server.

Companion documents: [Architecture](ARCHITECTURE.md) ·
[Public interfaces](PUBLIC_INTERFACES.md) · [Runbook](RUNBOOK.md) ·
[DNS](DNS.md) · [Media library](MEDIA_LIBRARY.md).

## Topology

```
Caddy (both HTTPS origins) / one React build
    |
Platform gateway (FastAPI, 127.0.0.1:8100, 1 worker)
  accounts, sessions/CSRF, ACL, invitations, registry, defaults/overrides,
  routing/proxy, shared QRNG, backups, resources, DNS/domain monitor,
  lifecycle through the narrow vd-stationctl helper
    |
    +-- Station A: app.main:app on 127.0.0.1:8201+
    |     own app.db, music/, covers/, exports/, runtime/, logs/, Unix user
    |     vanilla-dream-radio-station@st_A + liquidsoap@st_A -> /s-st_A.mp3
    +-- Station B: ...
    +-- Station N: ...
    |
Shared Icecast 127.0.0.1:8101 (unique per-station mounts/credentials)
```

- Station runtime entry point: `app.main:app` (existing FastAPI core, queue,
  media, uploads, exports, schedule, rotation).
- Gateway entry point: `app.platform_main:app`
  (`uvicorn app.platform_main:app --host 127.0.0.1 --port 8100 --workers 1`).
- Caddy is the only public listener. Internal paths (`/api/internal/*`,
  `/internal/*`) are never routed by Caddy. Station backends bind loopback only.
- A station is **not** a child of the first station. There is no `is_original`
  flag or hardcoded station id; a fresh platform may have zero stations, and
  deleting the first/last station leaves the platform and other stations working.

## Configuration

Production environment lives in `/etc/vanilla-dream-radio/env` (added
idempotently by `deploy/platform_env.py`; existing DNS/origin lines and secrets
are preserved). Local stands can set the same variables directly. Key platform
variables:

| Variable | Default / purpose |
| --- | --- |
| `VD_PLATFORM_DB` | `/var/lib/vanilla-dream-radio/platform.db` — platform registry (WAL, `user_version=1`) |
| `VD_PLATFORM_DATA_DIR` (fallback `VD_PLATFORM_STATION_ROOT`) | `/srv/vanilla-dream-radio/stations` — per-station root |
| `VD_PLATFORM_BACKUPS_DIR` | `<platform db>/backups` — user backup archives/staging |
| `VD_PLATFORM_INTERNAL_TOKEN` (fallback `VD_INTERNAL_TOKEN`) | Shared gateway↔station service token (`X-VD-Platform-Token`); empty fails closed |
| `VD_PLATFORM_STATION_PORT_START` | `8201` — first station loopback backend port |
| `VD_PLATFORM_STATION_HOST` | `127.0.0.1` — station backend bind host |
| `VD_PLATFORM_RUNTIME_COMMAND` (fallback `VD_STATIONCTL`) | `/opt/vanilla-dream-radio/current/deploy/stationctl.sh`; production env uses `sudo -n /usr/local/sbin/vd-stationctl` |
| `VD_PLATFORM_ICECAST_URL` | `http://127.0.0.1:8101` |
| `VD_PUBLIC_BASE_URL`, `VD_PUBLIC_ORIGINS` | Primary origin and explicit authoritative origin pool (see [DNS](DNS.md)) |
| `VD_SECURE_COOKIES` | `1`; set `0` only for isolated local HTTP stands |
| `VD_PLATFORM_ANU_API_KEY` / `VD_ANU_API_KEY` | One-time seed for the encrypted global ANU key |
| `VD_PLATFORM_ANU_MONTHLY_QUOTA` (fallback `VD_ANU_MONTHLY_QUOTA`) | `100` requests/month per key identity |
| `VD_PLATFORM_BACKUP_TICK` / `VD_PLATFORM_BACKUP_SCHEDULER` | `60` s / `1` — in-process auto-backup scheduler |
| `VD_PLATFORM_STATION_GROUP` | `vdradio` — shared group for station dirs/files |
| `VD_MIN_FREE_BYTES` | `3221225472` — operational disk reserve |
| `VD_DNS_*` | Reused by the gateway monitor without copying credentials |

A per-installation `platform.secret` (32 random bytes, `0600`) next to
`platform.db` supplies authenticated at-rest encryption for stored ANU keys
(HMAC-SHA256 counter-mode keystream with encrypt-then-MAC tag, prefix `v1:`).
It never leaves the server. A station env under `/etc/vanilla-dream-radio/stations/<id>/env`
sets its immutable `VD_STATION_ID`, `VD_STATION_SLUG`, loopback port,
directories, mount `/s-<id>.mp3`, unique Icecast credentials, service token and
`VD_PLATFORM_MODE`/internal URL; the station backend derives all its paths and
units from these values.

## Platform database

Schema is applied idempotently (`backend/app/platform/db.py`; mirrored in
`deploy/platform_schema.sql` for migration/initialization). Tables:

- `accounts(id, username, username_lower UNIQUE, password_hash, salt, role owner|admin, can_create, created_at, updated_at, revoked_at?, revision)`
- `sessions(id, account_id, token_hash UNIQUE, created_at, expires_at, last_seen)` — tokens stored hashed only; 7-day TTL.
- `invitations(id, token_hash UNIQUE, created_by, station_ids JSON, can_create, ttl_hours, created_at, expires_at, accepted_at, accepted_by, revoked_at)`
- `password_reset_tokens(id, token_hash UNIQUE, account_id, created_by, created_at, expires_at, used_at, revoked_at)`
- `stations(id PK, slug UNIQUE, name, description, genre, stream_name?, icon, color, visible, order_index, port UNIQUE, data_dir, created_at, updated_at, revision, deleting, deleting_started_at, bitrate_override NULL, timezone_override NULL, transition_override NULL, anu_mode inherit|own, anu_key_encrypted, anu_key_digest, desired_state, observed_state, last_lifecycle_error)`
- `station_admins(account_id, station_id, granted_at)` — ACL assignments.
- `platform_settings(key, value, updated_at)` — defaults, backup policy,
  encrypted global ANU key/digest, origin pool from migration, CSRF pepper,
  ANU URL/quota overrides, audit/migration markers.
- `backups(id, station_id, type settings_data|full, trigger_type manual|auto, state, cancel_requested, file_name, size_bytes, estimate_bytes, created_by, created_at, started_at, finished_at, error, restored_at, verified)`
- `quota_ledger(key_digest, month, used, updated_at, PRIMARY KEY(key_digest, month))`
- `idempotency_keys(scope, idempotency_key, account_id, request_hash, status_code, response_json, created_at, expires_at)`
- `audit_log(id, at, actor_id, action, station_id, details)` — no tokens, passwords or ANU keys.

Station runtime databases remain independent SQLite files
(`stations/<station_id>/app.db`, station schema 6). The platform registry never
stores a station's tracks, playlists, queue or media. A per-station convenience
`station.json` mirrors id/slug/name/port/paths for `station_provision.py`.

## Authentication, ACL and invitations

- Roles: `owner` (all stations + platform endpoints + account/backup/delete
  management) and `admin` (only assigned stations; `can_create` adds station
  creation and automatic ACL on stations it creates). The last active owner
  cannot be demoted or revoked.
- Cookie `vd_session` is `HttpOnly`, `SameSite=Lax`, `Path=/`, `Secure` when
  `VD_SECURE_COOKIES=1`, TTL 7 days. Every authenticated mutation requires
  `X-CSRF-Token` = HMAC(pepper, SHA-256(session token)); login/me/accept/
  change-password return it. Login is rate-limited (5 failures/60 s per client
  → 429). Passwords are scrypt hashes; minimum length 8; usernames 3–32
  characters (`A-Za-z0-9._-`).
- `POST /api/auth/login {username,password}` → `{ok,user,csrf_token,stations}`;
  `POST /api/auth/logout`; `GET /api/auth/me`; `POST /api/auth/change-password`
  (`current_password`/`current`, `new_password`/`new`, optional confirmation).
  Password change invalidates the account's other sessions; password reset and
  account revocation delete all sessions.
- Owner account administration:
  `GET /api/platform/admins` (accounts, assignments, invitations; no hashes/
  tokens), `PATCH/DELETE /api/platform/accounts/{id}` (`PATCH` requires current
  `revision`; stale → 409 with `detail.current`; deleting/revoking keeps
  stations and their streams), `POST /api/platform/accounts/{id}/reset-password`.
- Invitations: owner `POST /api/platform/invitations {station_ids?, can_create?,
  ttl_hours?}` (24/72/168, default 72; empty station list allowed only with
  `can_create`), `GET /api/platform/invitations[/{id}]`,
  `DELETE /api/platform/invitations/{id}` (revoke pending). Response includes
  the token and copyable links for both origins: `/invite/<token>` pages and
  `/api/invitations/<token>` API endpoints for the same token.
- Public invitation: `GET /api/invitations/{token}` (pending metadata),
  `POST /api/invitations/{token}[/accept] {username,password,password_confirm?}`.
  Consumption and account creation are one `BEGIN IMMEDIATE` transaction; a
  username conflict/validation error leaves the invitation usable; repeated or
  concurrent accept returns 410. Success creates an admin account, grants the
  assigned station ACL and sets the session cookie.
- Password reset: owner creates a single-use 1-hour token
  (`POST /api/platform/accounts/{id}/reset-password`); public
  `GET /api/password-reset/{token}` and `POST /api/password-reset/{token}`
  (SPA page `/reset/<token>`). Successful reset marks the token used, changes
  the password, invalidates all sessions and revokes other pending reset tokens.
- Every station admin/proxy request, SSE stream, export/download asset and
  callback rechecks session, CSRF and ACL. Revocation blocks new operations and
  closes streaming/private results (streaming responses are rechecked at start
  and at least every second). Ordinary admins receive
  `403 platform_endpoint_forbidden` for legacy global-only station paths
  (`settings/origins*`, `settings/anu*`, `settings/qrng`); owner requests are
  proxied.

## Station identifiers, slugs and visibility

- `station_id`: immutable `st_` + 12 lowercase hex characters. Used for
  directories, DB, mount `/s-<id>.mp3`, systemd units, callbacks and internal
  operations.
- `slug`: mutable public alias, `^[a-z0-9]([a-z0-9-]{0,30}[a-z0-9])?$` (1–32
  characters). Reserved service segments (`api`, `admin`, `auth`, `invite`,
  `reset`, `password-reset`, `assets`, `static`, `platform`, `login`, `logout`,
  `health`, `public`, `internal`, `backups`, `backup`, `favicon`, `manifest`,
  `robots`, `index`, `sitemap`, `stations`, `station`, `settings`, `services`,
  `resources`) are rejected. Slug collisions are checked atomically; the old
  slug immediately stops resolving (404), with no historical alias or
  redirect. The API returns `slug_changed`, `previous_slug` and
  `slug_warning`; the UI warns that copied old links stop working. Freed slugs
  are not automatically reassigned; assigning one to a station is an explicit
  configuration action.
- `name`, `description`, `genre`, optional `stream_name` (ICY; defaults to
  `name`), `visible` (hidden stations remain reachable by direct slug link,
  just omitted from the public list), `icon` and `color` (allowlist logo).
- Public list order is stable by `order_index, created_at, id` (registration
  order); the root player uses the first visible station. No global selected
  station state exists; selection is local to the URL/tab.
- Deletion is owner-only and always identical: lookup by slug, optional
  `GET .../delete-preview` (data bytes, file count, active stream, tracks,
  `confirm_name`), then `DELETE /api/admin/stations/{slug} {confirm_name}`.
  Mismatched name → 422. The station is marked `deleting`, stopped through the
  helper, its directories removed, then registry/ACL rows deleted. Interrupted
  deletions resume on gateway startup. No automatic full backup is created.
  Other stations and accounts remain intact after deleting the first/last one.

## Settings inheritance and runtime apply

Platform defaults: `default_bitrate` (`128`), `default_schedule_timezone`
(`Asia/Magadan`), `default_transition` (`after_track`). Station overrides are
nullable columns; inheritance is computed by the gateway.

- `GET /api/platform/defaults` (owner), `PUT /api/platform/defaults` updates
  only inheriting stations whose effective value changed, applies effective
  settings, returns `affected_stations`, `restart_required`/`restart_stations`
  and `apply_results`; works with zero stations.
- `GET /api/admin/stations/{slug}/config` returns `station`, `metadata`,
  `settings` with per-field `override/default/effective/inherited`,
  `effective`, `defaults`, `revision`, `supported` allowlists, `urls`, `origins`
  and status-only `effective.anu` (never keys).
- `PUT /api/admin/stations/{slug}/config` requires current `revision` (missing
  → 422, stale → 409 with `detail.current`). Accepted fields: `name, slug,
  description, genre, stream_name, visible, icon, color, bitrate, timezone|
  schedule_timezone, transition|default_transition, anu_mode, anu_api_key|
  anu_key`. `null` for bitrate/timezone/transition clears an override; unknown
  fields are rejected. Save returns `runtime_apply`, increments `revision`;
  saving with only the current revision returns `no_changes`.
- After commit the gateway posts the effective payload to the station backend
  at `POST /api/internal/station/effective-settings` (alias
  `/api/internal/platform/effective-settings`) with `X-VD-Platform-Token`
  (station runtime also accepts `X-Internal-Token`). The payload contains
  metadata, visibility, effective bitrate/timezone/transition, slug, public
  origins/URLs, revision and a status-only nested ANU object (no key material).
  The station applies metadata/ICY, timezone, transition and bitrate; a bitrate
  change writes only that station's encoder config and reports
  `restart_required` without touching active playlist/shuffle/repeat. The
  gateway pushes settings on config update, on default change for affected
  inheriting stations, and on station start/restart with retry while the
  backend becomes ready.
- Config `GET/PUT` includes the flat aliases the station panel reads; legacy
  station settings endpoints may exist in the station runtime for tests, but
  the gateway config API is authoritative.

## Shared QRNG and station logos

- The gateway owns one QRNG chain per operation: **ANU** (key configured and
  reachable) → **LfDR** → local `SystemRandom`. There is no separate "quantum
  mode"; shuffle off consumes no entropy. Bytes come from shared per-key
  buffers, are popped atomically, never reused or stored in SQLite as raw data,
  and reject biased bytes using unbiased rejection sampling directly over the
  stream (never as a seed).
- The ANU monthly quota ledger is atomic (`BEGIN IMMEDIATE`) and keyed by
  `SHA-256(key)` + month. The same key in global and station-own scope shares
  one bucket. A station's own key failure goes to LfDR, never silently to the
  global key. 401/403/429/timeouts use bounded backoff/circuit state;
  validation calls the provider before saving and does not consume stored
  config on rejection.
- Global ANU: owner `GET/PUT/DELETE /api/platform/anu`,
  `POST /api/platform/anu/check`; keys stored encrypted, never returned; mode
  `inherit` removes only the station override and keeps quota history.
  Station check: `POST /api/admin/stations/{slug}/anu/check {api_key?}` checks
  the candidate or effective key without saving.
- Station internal fetch endpoint:
  `POST /internal/platform/qrng/bytes` (aliases `/api/internal/platform/qrng/bytes`,
  `/internal/platform/qrng`, `/api/internal/platform/qrng`; GET
  `/internal/platform/qrng/bytes?length=&station_id=&raw=1`) with
  `X-VD-Platform-Token`; body `{station_id?, length}`. JSON returns
  `{ok, station_id, source: anu|lfdr|system, source_label, length,
  encoding:"base64", bytes}`; `Accept: application/octet-stream` or `raw=true`
  returns raw bytes with `X-VD-QRNG-Source`. Missing/wrong token → 403,
  unknown station → 404, length outside 1..65536 → 422. Station runtimes use
  this service while resolving the real key server-side.
- Logos: allowlist of 54 Lucide names in `backend/app/platform/constants.py`
  and 10 dark-theme colors (`#B9A5E8`, `#9BB8F5`, `#8ED6E8`, `#7AD9C2`,
  `#F0A6C8`, `#F3C57A`, `#93D18D`, `#D7A8F0`, `#E8A59A`, `#A8C7E8`).
  Defaults `Orbit` / `#B9A5E8`. `POST /api/admin/logo/random` (owner or
  `can_create`; draft) and `POST /api/admin/stations/{slug}/logo/random`
  (station ACL) return only `{icon,color}`, prefer combinations not used by
  existing stations while available, do not mutate station data/music state,
  and support `Idempotency-Key`. The frontend maps the same names via static
  `lucide-react` imports and renders a fallback for unknown stored values
  without altering the stored data.

## Public and admin API surface

Canonical routes are station-scoped; legacy single-station root routes are not
registered. Full shapes are in [Public interfaces](PUBLIC_INTERFACES.md).

- Public: `GET /api/public/stations` (visible only, registration order),
  `GET /api/public/stations/{slug}` (direct hidden allowed; unknown → 404;
  includes `id, slug, name, description, genre, stream_name, icon, color,
  urls, origins` and runtime status), and
  `GET /api/public/stations/{slug}/now-playing|history|events|cover/{id}|
  playlist-cover/{id}` proxied to the station backend with JSON/SSE identity,
  URL and cover rewrites for the requested allowed origin. Unknown sub-path →
  404 JSON; unreachable station → 502 JSON.
- Audio: `GET|HEAD /{slug}/radio.mp3` streams the exact Icecast mount
  `/s-<station_id>.mp3` without buffering or redirecting to HTML; missing mount
  → JSON 404/503. `GET /{slug}/radio.m3u` and `/{slug}/radio.pls` point to
  `{origin}/{slug}/radio.mp3` using the requested allowed origin and
  `stream_name`/name.
- Station admin: `GET /api/admin/stations` (owner all, admin assigned,
  including hidden); `POST /api/admin/stations` (owner or `can_create`; body
  `name` + optional `slug, description, genre, stream_name, visible, icon,
  color`; `icon` and `color` must be supplied together or omitted for QRNG
  selection; `Idempotency-Key` header/field; creates `st_`+12 hex id, next free
  port, dirs and `station.json`, empty and stopped, creator ACL; failure rolls
  back row/dirs; repeated same key+body returns stored 201, different body →
  409). Config/logo/ANU/delete endpoints as above.
  Lifecycle: `POST /api/admin/stations/{slug}/start|stop|restart` call the
  narrow helper and return 502 on failure while recording
  `last_lifecycle_error` without changing desired state;
  `.../skip` proxies to the station backend. Legacy
  `.../station/start|stop|restart` map to the same helper;
  `.../station/skip` proxies.
- Catch-all `ANY /api/admin/stations/{slug}/{rest}` proxies to station backend
  `/api/admin/{rest}` preserving query, JSON, multipart/streaming uploads,
  downloads, Range and SSE. Client `Cookie`, `X-CSRF-Token`, `Authorization`,
  `X-VD-*`, `X-Internal-*` headers are stripped; the gateway adds
  `X-VD-Platform-Token`, `X-VD-Account-Id`, `X-VD-Account-Role`,
  `X-VD-Station-Id`, `X-VD-Station-Slug`, `X-VD-Public-Origin`.
- Platform owner (`owner` only; 403 for admins):
  defaults; global ANU; `GET /api/platform/domains`,
  `POST /api/platform/domains/check` (platform-safe probe of `/` SPA and
  `/api/public/stations` plus DNS/topology, `requires_station:false`, works
  with zero stations and without legacy routes); `GET /api/platform/resources`;
  `GET /api/platform/services` (gateway, shared Icecast and per-station
  backend/engine; zero stations normal); backup policy/estimate/list/create/
  cancel/download/delete/restore; admin accounts/invitations/reset endpoints.

## Station lifecycle and isolation

- Provisioning creates a dedicated Unix user/group `vdradio-<station_id>`
  (not a member of `vdradio`), directory
  `/srv/vanilla-dream-radio/stations/<id>` (mode `2770`, owner
  station-user:`vdradio`, files `0660`, other=0), config directory
  `/etc/vanilla-dream-radio/stations/<id>` (`0750 root:station-group`), env,
  per-station Liquidsoap script/env, encoder/station metadata files and a
  shared-Icecast mount block with unique credentials. Station directories are:
  `app.db`, `music/`, `covers/` (+ `playlists/`), `runtime/`, `exports/`,
  `logs/`, `station.json`. The station runtime initializes its own SQLite
  database. The gateway runs as `vdradio` (shared group `vdradio`) so it can
  read/write station files for owner backups/restore without cross-station
  runtime access.
- Lifecycle (`start|stop|restart`) goes through `vd-stationctl` with validated
  `st_<hex>` ids and fixed unit names. Starting sets desired state playing and
  starts station backend + Liquidsoap; stopping stops only the engine so
  management remains available. Desired state is persisted per station; an
  explicitly stopped station stays stopped after reboot and is not restarted by
  schedules or backend restarts. A backend restart does not by itself drop the
  stream; engine failure recovery restores the same desired state/source.
  Station creation returns an empty, stopped station; inheritance never copies
  music or auto-starts it.
- Shared Icecast mount configuration is rendered from root-owned station env
  files by `deploy/icecast_config.py`; mount identity is `/s-<id>.mp3` and per-mount
  username/password are unique. Adding/removing a mount rewrites config and
  sends SIGHUP; active sources are not restarted. Legacy root mount
  `/radio.mp3` is never rendered. Station stats/health query the exact mount
  and station backend; a missing mount is not substituted by another source.
- `vd-stationctl fix-ownership <id>` repairs only that station's data tree after
  an offline restore (`chown -R station_uid:vdradio`, no symlink following,
  dirs `2770`, files group-rw/other-0) and never touches `/etc` configuration
  globally.

## Backups and resources

### User station backups (gateway)

- Policy default `{auto_backups:false, type:"settings_data", station_ids:"all",
  interval_hours:24, retention_keep:1}`; owner `GET/PUT
  /api/platform/backups/policy` also accepts UI aliases `schedule`
  (`daily`/`weekly`/`monthly` ↔ 24/168/720 h), `retention` and station
  selection (`station_ids_mode` all/selected). Enabling the policy does not
  create an archive immediately; the in-process scheduler runs automatic
  backups only when enabled and due (default tick 60 s). Failed/cancelled jobs
  clean staging and never remove an older successful archive; retention prunes
  only older successful automatic archives of the same station/type after a new
  archive is verified. Manual archives are never auto-pruned.
- `GET /api/platform/backups/estimate?station_id=|slug=&type=` returns
  `estimate_bytes`, `free_bytes`, `remaining_after_bytes`, `fits` (requires
  `free >= VD_MIN_FREE_BYTES + estimate`). `POST /api/platform/backups
  {station_id|slug, type}` returns 202 after the pre-start reserve check; the
  worker rechecks before writing and fails with `insufficient_disk` on ENOSPC
  or guard failure. `GET /api/platform/backups`, `GET .../{id}/download`
  (streamed `application/gzip`), `DELETE .../{id}` (cancel active or delete
  finished), `POST .../{id}/cancel`, `POST .../{id}/restore {confirm:true}` are
  owner-only.
- Archive `.tar.gz` contains `manifest.json`, `station.json`, a sanitized
  consistent SQLite copy of `app.db` (`settings._qrng*`, sessions and old
  `admin` rows scrubbed), plus `music/**` and `covers/**` only for `full`.
  `settings_data` has no audio/covers; restoring it keeps existing audio/covers
  and cannot recover deleted audio files.
- Restore validates safe archive paths/types, manifest station/backup/type
  identity, SQLite `PRAGMA integrity_check`, slug collision (for a deleted
  station), disk reserve, stops only the target station through the helper,
  extracts to isolated temp, swaps only that station's DB/files with rollback,
  restores metadata (keeping the current ANU key; restoring a deleted station
  provisions it with the same id/slug), rewrites `station.json`, invokes
  `fix-ownership` before backend/engine start (failed ownership repair fails
  with 502 `restore_ownership_failed` and rolls back files/DB and a newly
  restored station), keeps a non-playing station stopped (starts only its
  management backend), restarts a permanently playing station, pushes effective
  settings and leaves all other stations/platform accounts untouched.
  Corrupt/foreign archives return 422 `restore_validation_failed` before
  mutation.

### Resources

`GET /api/platform/resources` returns real `shutil.disk_usage` disk,
`/proc/meminfo` memory, CPU count/load, per-station path-based breakdown
(`music/covers/exports/database/runtime/other`), backup archive/temp bytes and
separate platform DB bytes. Disk used/free are filesystem-level, breakdowns are
not double-counted; disk errors return 503 `disk_check_failed`, not zeros.
`GET /api/platform/services` reports gateway/shared Icecast unit state and each
station's backend/engine unit state via a read-only inspector; zero stations is
normal. `GET /api/platform/domains` returns sanitized DNS/topology DTO plus
configured origins; `POST .../domains/check` runs the platform-safe probe.

### Infrastructure database backup

`deploy/backup_v2.py` (run daily by `vanilla-dream-radio-backup.timer` as root,
`UMask=0077`) writes compact SQLite online backups of `platform.db` and every
`stations/st_*/app.db` into `/var/backups/vanilla-dream-radio` (`0600`),
verifies each with `PRAGMA integrity_check`, and keeps the 7 newest files per
series. It never includes music/covers and never follows symlinks. This is an
operational safety net, not a user-facing media archive.

## Migration from 1.5.1

`deploy/migrate_v2.py` (invoked by `install.sh`/`update.sh`, or run manually)
converts the old single station into the ordinary first platform station:

- Validates the 1.5.1 database (schema ≤ 6, integrity) and refuses symlinks/
  ambiguous targets/conflicts. Takes a consistent copy under
  `/var/backups/vanilla-dream-radio/pre-v2/app-<stamp>.db` and writes a manifest
  at `/var/backups/vanilla-dream-radio/v2-migration/<stamp>/manifest.json`
  before changing anything.
- Creates `platform.db` schema and moves old DB/music/covers/exports into
  `stations/<station_id>/` without duplicating media. Rewrites paths in the
  station DB, preserves tracks, playlists, queue/cycles/rotation/schedule,
  history, `desired_state`, settings, origins and ANU config/quota. Migrates
  the legacy quota file into `quota_ledger`.
- Creates the owner account from the existing scrypt hash/salt under username
  `Henry-Case-dev` (or `VD_PLATFORM_OWNER_USERNAME`); no password is printed,
  requested or reset. Old single-admin sessions/credentials are invalidated.
  Sets platform defaults from old settings and the global encrypted ANU key,
  station slug `vanilla-dream`, ID derived deterministically, default port
  `8201` (next free if needed), default icon/color, `desired_state` preserved.
- Provisioning renders per-station config/mount. A complete rerun is
  idempotent (`status: already-migrated`). `check` reports observable state;
  `migrate --dry-run` plans without writes.
- Rollback: `rollback-manifest <path> [--force]` moves media/DB back to the
  1.5.1 paths, restores the pre-migration DB, moves the platform DB aside in a
  timestamped `rollback-*` directory and updates the manifest. It refuses when
  the platform DB already contains post-migration accounts/stations/sessions/
  invitations/backups unless `--force` is explicit after exporting data. The
  deploy script also refuses to start a previous release whose schema does not
  match the live database and provides the pre-deploy backup path for an
  explicit operator decision. DNS/BIND/DNSHE/timers, Icecast outside the
  rendered station mount, Adminbot and its services are untouched.

## Security boundaries

- Caddy is the only public listener. Gateway and station backends bind
  `127.0.0.1`; Icecast layout is loopback only; station ports and internal
  endpoints are never published by Caddy (404 for `/api/internal/*` and
  `/internal/*`).
- Service token `X-VD-Platform-Token` authenticates gateway→station calls; a
  station runtime accepts it only in platform mode and only with the shared
  token, and never trusts client-supplied identity/role/station headers. The
  internal platform endpoints additionally require a loopback peer. Station auth
  dependencies bypass local session/CSRF only for that verified token; the
  gateway remains the authority for accounts, CSRF and ACL.
- Origin policy validates the `Host` against `VD_PUBLIC_ORIGINS` (unknown →
  421 `untrusted_host`). Cross-origin public GET reads (catalog/now-playing/
  history/covers) are allowed without cookies/auth/CSRF and get
  `Vary: Origin` + CORS origin; SSE is same-origin only. All mutations and
  admin APIs require same-origin session + CSRF.
- Files: app tree `/opt/vanilla-dream-radio` is root-owned read-only for
  services; platform DB/secret and backup archives are `0600`/`0750`; station
  data dirs are `2770` station-user:vdradio; stations never join the gateway
  group. `vd-stationctl` is the only sudo right of `vdradio`; no arbitrary
  shell/systemctl/Caddy/BIND access.
- Adminbot shares the VPS: its Caddy site, service, database, ports and
  secrets are outside radio changes. Every Caddy change is validated, reloaded
  and followed by Adminbot health plus radio HTTPS/public-route checks,
  restoring only the radio site file on failure.
- Secrets (ANU keys in provider form, session/invitation tokens, Icecast/admin
  passwords, `platform.secret`) are never logged or returned by APIs; archive
  manifests and audit logs omit them. E2E/local tests use deterministic fakes
  and never call production ANU quota or production services.
