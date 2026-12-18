# Platform (2.2.1)

Vanilla Dream Radio 2.2.1 is a multi-station platform. A compact **platform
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
Caddy (both HTTPS origins, /origins.json) / one React build
    |
Platform gateway (FastAPI, 127.0.0.1:8100, 1 worker)
  vdradio; ProtectSystem=strict, NoNewPrivileges=yes; read-only /etc, /opt,
  accounts and systemd units; no working sudo
  accounts, sessions/CSRF, ACL, invitations, registry, defaults/overrides,
  routing/proxy, shared QRNG, backups, resources, DNS/domain monitor
    |
    | HMAC-authenticated newline-JSON over /run/vanilla-dream-radio/provision.sock
    | (dir 0750 root:vdradio, socket 0660 root:vdradio, SO_PEERCRED)
    v
Root provisioning worker (vanilla-dream-radio-provision.service, root)
  runs outside the gateway mount namespace; fixed action allowlist; validates
  st_<hex>/slug/port/name; no shell or arbitrary paths; calls root
  vd-stationctl with fixed argv -> systemd templates, /etc, accounts
    |
    +-- Station A: app.main:app on 127.0.0.1:8201+
    |     own app.db, music/, covers/, exports/, runtime/, logs/, Unix user
    |     vanilla-dream-radio-station@st_A + liquidsoap@st_A -> /s-st_A.mp3
    |     engine lifecycle -> gateway /api/internal/platform/engine/lifecycle
    |     (per-station HMAC) -> root worker -> vd-stationctl
    +-- Station B: ...
    +-- Station N: ...
    |
Shared Icecast 127.0.0.1:8101 (unique per-station mounts/credentials, SIGHUP)
```

- Station runtime entry point: `app.main:app` (existing FastAPI core, queue,
  media, uploads, exports, schedule, rotation).
- Gateway entry point: `app.platform_main:app`
  (`uvicorn app.platform_main:app --host 127.0.0.1 --port 8100 --workers 1`).
- Root provisioning worker: `deploy/provision_worker.py` under
  `vanilla-dream-radio-provision.service` (systemd unit, root, started before
  the gateway). The gateway never runs inside the worker and does not call
  `vd-stationctl` through sudo; the worker runs the root-owned
  `vd-stationctl` helper only with a fixed validated argv. `vd-stationctl`
  remains available to a root operator for manual/recovery operations.
- Station backend engine lifecycle in platform mode: the unprivileged station
  backend does not execute mutating `systemctl`; it calls the gateway's
  per-station authenticated `POST /api/internal/platform/engine/lifecycle`
  (`start_engine|stop_engine|restart_engine`), which delegates to the same root
  worker. Read-only `is-active`/`show` probes remain local; legacy
  single-user/test mode (`VD_PLATFORM_MODE=0`) keeps the local allow-listed
  runner.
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
| `VD_PLATFORM_SECRET_FILE` | Per-installation 0600 secret (derived next to the registry when unset) for ANU key encryption and HMAC token derivation; never printed/logged |
| `VD_PLATFORM_DATA_DIR` (fallback `VD_PLATFORM_STATION_ROOT`) | `/srv/vanilla-dream-radio/stations` — per-station root |
| `VD_PLATFORM_BACKUPS_DIR` | `<platform db>/backups` — user backup archives/staging |
| `VD_PLATFORM_PROVISION_SOCKET` | `/run/vanilla-dream-radio/provision.sock` in deployed env — root provisioning worker UNIX socket; if empty/unconfigured local/test deployments fall back to the command runner |
| `VD_PLATFORM_INTERNAL_TOKEN` | Deployment master secret material only; no longer sent to stations. Gateway↔station and worker↔gateway tokens are derived from the platform secret (`HMAC-SHA256`) |
| `VD_PLATFORM_STATION_PORT_START` | `8201` — first station loopback backend port |
| `VD_PLATFORM_STATION_HOST` | `127.0.0.1` — station backend bind host |
| `VD_PLATFORM_RUNTIME_COMMAND` (fallback `VD_STATIONCTL`) | CLI lifecycle/provisioning fallback `/opt/vanilla-dream-radio/current/deploy/stationctl.sh`; used only when no worker socket is configured/available (local/tests), not production normal path |
| `VD_PLATFORM_ICECAST_URL` | `http://127.0.0.1:8101` |
| `VD_PUBLIC_BASE_URL`, `VD_PUBLIC_ORIGINS` | `VD_PUBLIC_ORIGINS` is the authoritative HTTPS allowlist; `VD_PUBLIC_BASE_URL` is a legacy seed/fallback only while no persisted `public_primary_url` exists inside the allowlist (see [DNS](DNS.md)) |
| `VD_PLATFORM_DISK_RESERVE_BYTES` | fallback defaults to `VD_MIN_FREE_BYTES` (3 GiB) — OS/Adminbot floor in the shared disk reservation ledger when no persisted owner setting `disk_reserve_bytes` exists; values below the safe minimum (512 MiB) are clamped fail-safe |
| `VD_SECURE_COOKIES` | `1`; set `0` only for isolated local HTTP stands |
| `VD_PLATFORM_ANU_API_KEY` / `VD_ANU_API_KEY` | One-time seed for the encrypted global ANU key |
| `VD_PLATFORM_ANU_MONTHLY_QUOTA` (fallback `VD_ANU_MONTHLY_QUOTA`) | `100` requests/month per key identity |
| `VD_PLATFORM_BACKUP_TICK` / `VD_PLATFORM_BACKUP_SCHEDULER` | `60` s / `1` — in-process auto-backup scheduler |
| `VD_PLATFORM_OPERATION_STALE_TIMEOUT` | `300` s — active recovery status heartbeat timeout before reconciliation marks the operation `failed` (systemd unit `TimeoutStartSec=240` + `TimeoutStopSec=30` terminates the hung oneshot first) |
| `VD_PLATFORM_STATION_GROUP` | `vdradio` — shared group for station dirs/files |
| `VD_MIN_FREE_BYTES` | `3221225472` — operational disk reserve |
| `VD_DNS_*` | Reused by the gateway monitor without copying credentials |

A per-installation platform secret (32 random bytes, `0600`, read-only for the
services that need it) supplies authenticated at-rest encryption for stored ANU
keys (HMAC-SHA256 counter-mode keystream with encrypt-then-MAC tag, prefix
`v1:`) and derives per-station gateway tokens and the provisioning-worker HMAC
token. It never leaves the server and is never logged or returned by an API. A station env under `/etc/vanilla-dream-radio/stations/<id>/env`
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
- `stations(id PK, slug UNIQUE, name, description, genre, stream_name?, icon, color, visible, order_index, port UNIQUE, data_dir, created_at, updated_at, revision, deleting, deleting_started_at, deleting_error_id, provision_state ready|pending|failed, provision_error_id, provision_started_at, provision_fence, create_account_id, create_idempotency_key, create_request_hash, create_reservation_owner, bitrate_override NULL, timezone_override NULL, transition_override NULL, anu_mode inherit|own, anu_key_encrypted, anu_key_digest, desired_state, observed_state, last_lifecycle_error, maintenance INTEGER DEFAULT 0, maintenance_since TEXT, maintenance_reason TEXT)`
- `station_admins(account_id, station_id, granted_at)` — ACL assignments.
- `slug_history(slug PK, station_id, first_used_at, last_used_at, released_at, previous_station_id, previous_last_used_at, previous_released_at)` — every assigned slug; automatic slug generation never reuses historical names, explicit free assignment is allowed, failed creation rollback restores prior history.
- `station_anu_state(station_id PK, last_used_source, last_used_at)` — per-station music-shuffle source; logo picks do not update it.
- `disk_reservations(owner_id PK, station_id, kind station|backup|restore|create, reserved_bytes, created_at, updated_at)` — persistent shared disk reservation ledger; station claims survive gateway restart, orphaned gateway claims are cleaned at startup.
- `platform_settings(key, value, updated_at)` — defaults,
  backup policy, encrypted global ANU key/digest, `public_primary_url`/
  `public_primary_owner_set` (primary preference constrained to the deployment allowlist), `anu_generation`,
  `defaults_revision`, persisted owner `disk_reserve_bytes`, CSRF pepper,
  ANU URL/quota overrides, migration markers.
- `backups(id, station_id, type settings_data|full, trigger_type manual|auto, state, cancel_requested, file_name, size_bytes, estimate_bytes, created_by, created_at, started_at, finished_at, error, restored_at, verified)`
- `quota_ledger(key_digest, month, used, updated_at, PRIMARY KEY(key_digest, month))`
- `idempotency_keys(scope, idempotency_key, account_id, request_hash, status_code, response_json, created_at, expires_at)`
- `platform_operations(id PK, scope all_radio|station, action, station_id?, status queued|running|completed|failed, started_at, finished_at, current_step, error_id, error, affected_stations JSON, result_stations JSON, created_by, created_at, updated_at, dispatch_attempts, last_dispatch_at)` — durable station-service and global recovery operation status; root recovery writes atomic status JSON under `<platform db dir>/operations/` with `updated_at`/`heartbeat_at` refreshed at each stage and during long waits, and the gateway reconciles it. A queued/running global recovery without a status file is claimed and re-queued with the same `operation_id` after a 30 s grace interval (or immediately when it was never dispatched), at most 3 attempts; exhausted attempts mark it `failed` with a sanitized `error_id` instead of leaving it active forever. A `queued`/`running` status file whose heartbeat/mtime is older than `VD_PLATFORM_OPERATION_STALE_TIMEOUT` (default 300 s, with the oneshot hard-killed at 240 s + 30 s stop) is marked `failed` with `error_id`/`platform_recovery_status_timeout`, unblocking a new request without overlapping the dead oneshot; fresh running files and terminal legacy operations are untouched.
- `audit_log(id, at, actor_id, action, station_id, details)` — no tokens, passwords or ANU keys.

All additive columns/tables are applied idempotently on startup and by
`deploy/migrate_v2.py init_platform_schema`; existing station rows and the
default 3 GiB disk reserve are preserved unchanged.

Station runtime databases remain independent SQLite files
(`stations/<station_id>/app.db`, station schema 9). The platform registry never
stores a station's tracks, playlists, queue or media. A per-station convenience
`station.json` mirrors id/slug/name/port/paths for `station_provision.py`.

## Authentication, ACL and invitations

- Roles: `owner` (all stations + platform endpoints + account/backup/delete
  management) and `admin` (only assigned stations; `can_create` adds station
  creation and automatic ACL on stations it creates). The last active owner
  cannot be demoted, blocked or deleted (checked in the same transaction;
  409 `last_owner`).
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
  account blocking/deletion delete all sessions.
- Owner account administration:
  `GET /api/platform/admins` returns active `admins`, separate
  `blocked_admins`, `invitations`, `owner_count` (active owners),
  `active_count`, `blocked_count` and account payloads with `status`
  (`active|blocked`), `active`, `blocked`, `blocked_at`, legacy `revoked_at`
  alias, `can_create`, saved `stations`/`station_ids`, `revision` and
  `is_last_owner` (no hashes/tokens).
  `POST /api/platform/accounts/{id}/block` sets the blocked state (`revoked_at`),
  keeps role/`can_create`/`station_admins`, deletes all sessions and revokes
  pending reset tokens (idempotent when already blocked);
  `POST /api/platform/accounts/{id}/unblock` clears the blocked state while old
  sessions/reset tokens stay invalid; `DELETE /api/platform/accounts/{id}`
  hard-deletes the row with credentials, sessions, reset tokens, assignments
  and idempotency keys, revokes pending reset links/invitations issued by that
  account and detaches `stations.create_account_id` while preserving technical
  audit and accepted-invitation history; the username is free for a new
  invitation and stations/media/playlists/on-air are untouched (409
  `account_busy` while it has a pending station creation). `PATCH` updates
  access (`blocked` → 409 `account_blocked`). All account mutations require
  current `revision` (stale → 409 `revision_conflict` with `detail.current`)
  and return `account`/`deleted_id`; `POST /api/platform/accounts/{id}/reset-password`
  refuses blocked accounts with 409 `account_blocked`. Legacy rows with
  `revoked_at IS NOT NULL` are treated as blocked accounts; idempotent
  startup/migration cleanup removes leftover sessions and pending reset tokens
  without deleting accounts or inventing lost assignments.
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
- Every station admin/proxy request, SSE stream, upload body, export/download
  asset and callback rechecks session, CSRF and ACL. Blocking or deleting an
  account revokes access immediately: silent SSE streams and download/upload
  bodies are checked with a bounded interval during transfer, open admin tabs
  re-probe the session on focus/visibility and clear local personal keys on
  401, and password changes/direct API calls fail with 401/403. Ordinary admins receive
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
  `GET .../delete-preview`, then
  `DELETE /api/admin/stations/{slug} {confirm_name}`. The preview returns
  `tracks`/`active_tracks` (only non-pending rows), `pending_delete_tracks`,
  `pending_delete_bytes` (real bytes of pending files), `music_bytes`,
  `cover_bytes`, `db_bytes`, `file_count`, `total_bytes`/`bytes` (real station
  tree bytes, including pending files), plus preserved gateway archives as
  `backup_bytes`/`backup_files`/`total_with_backups_bytes`; unreadable or
  unavailable measurements are `null`, never `0`. `confirm_name` is the exact
  current station name; optional `station_id`/`revision`/`preview_revision`
  reject a stale target with 409 `station_changed`, and a queued/running backup
  rejects deletion with 409 `backup_in_progress`. Mismatched name → 422.
  The station is marked `deleting`, stopped through the root provisioning
  worker (and the station backend reconciles its stopped state/pending
  deletions), its ledger claims and directory removed, then registry/ACL rows
  deleted. A cleanup failure is never swallowed: the hidden tombstone stays
  `deleting=1` with `deleting_error_id`/`last_lifecycle_error`, the API returns
  `delete_incomplete` with `error_id`/`correlation_id`/`stage` and
  `repairable:true`, and `GET .../delete-preview` by the tombstone slug reports
  `deleting:true`, `delete_status:"incomplete"`, `can_retry:true` and the error
  id; a repeated owner DELETE or startup recovery retries cleanup idempotently.
  Agreed backup archives, slug history and audit stay preserved and are
  reported in the DELETE result (`backups_preserved`, `backup_files`,
  `backup_bytes`, `station_dir_removed`). Data is not removed before cleanup is
  confirmed. No automatic full backup is created. Other stations and accounts
  remain intact after deleting the first/last one.
- Product lifecycle operations: the UI path
  `POST /api/admin/stations/{slug}/station/start|stop` and operation-aware
  primary aliases (`operation_id`, `Idempotency-Key` or `X-Operation-Id`) are
  proxied to the station backend `/api/admin/station/start|stop` after the
  gateway checks session/CSRF/ACL and maintenance and pushes effective settings
  before `start` (outside the per-station lock). The response, `/station/state`,
  `/station/status`, SSE snapshots and health keep the station playback
  operation fields (`operation_id`, `phase`, `active_operation`,
  `last_operation`, `sync`). The station backend records `playback_operations`
  and invokes the internal engine lifecycle endpoint → root worker, which also
  synchronizes platform `desired_state`/`observed_state`/`last_lifecycle_error`.
  If a legacy product `stop` cannot reach the station backend, the gateway
  falls back to the fixed worker stop and station local finalizer
  (`desired_state=stopped`, closes current playback, clears queue sync error,
  purges deferred track deletions) and reports
  `station_state_sync`/`station_state_synced`; a failed reachable backend
  response is returned unchanged and an unreachable `start` returns honest 502
  `station_unavailable` without fake success. Non-operation primary
  `.../start|stop` calls keep the gateway worker lifecycle + finalizer path.

## Settings inheritance and runtime apply

Platform defaults: `default_bitrate` (`128`), `default_schedule_timezone`
(`Asia/Magadan`), `default_transition` (`after_track`). Station overrides are
nullable columns; inheritance is computed by the gateway.

- `GET /api/platform/defaults` (owner), `PUT /api/platform/defaults` updates
  only inheriting stations whose effective value changed, applies effective
  settings, returns `affected_stations`, `restart_required`/`restart_stations`
  and `apply_results`; `restart_stations` lists only stations whose push was
  applied and reported `restart_required`; failed pushes stay visible in
  `apply_results` with `applied:false`/`error`; works with zero stations.
- `POST /api/platform/effective-settings/apply` (owner + CSRF; body optional)
  re-pushes the current effective defaults/overrides/ANU payload to every ready
  non-deleting station without changing stored values or keys. It returns
  `{ok, apply_results, applied_stations, failed, failed_count,
  restart_required, restart_stations}` where `apply_results` uses the same
  `{station_id, slug, name, applied, ...}` shape as defaults/ANU,
  `applied_stations`/`failed` contain station ids, `ok` is false when any push
  failed, and `restart_stations` contains slugs whose push applied and reported
  `restart_required`. It never restarts or stops engines; a bitrate restart
  remains marked for the station admin retry endpoint or owner lifecycle. With
  zero stations it returns `ok:true` and empty lists. This is the retry path
  after a partial `apply_results` failure (for example an unavailable station)
  without re-entering the ANU key.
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
- `POST /api/admin/stations/{slug}/config/apply` (session + CSRF + fresh
  station ACL; body optional) re-pushes the saved effective settings to that
  station for an owner or assigned ordinary admin without changing config
  values and without touching any other station. It returns
  `{ok, runtime_apply, restarted, station, error_id?, correlation_id?}`.
  If `runtime_apply.restart_required` is true and platform
  `desired_state=playing`, it performs a bounded product restart of only that
  station through the shared per-station lifecycle lock and allow-listed worker
  (`restart`), then returns `restarted:true` with `runtime_apply.applied:true`
  and `restart_required:false`. A stopped station only receives settings and is
  never started. Maintenance blocks an engine action with 409
  `maintenance_active`. An unreachable/rejected push returns HTTP 200 with
  `ok:false`, `runtime_apply.applied:false`, `restarted:false` and the error
  code plus `error_id`; a failed restart returns `restart_failed` with
  `error_id`/`correlation_id` while preserving desired intent and queue.
- After commit the gateway posts the effective payload to the station backend
  at `POST /api/internal/station/effective-settings` (alias
  `/api/internal/platform/effective-settings`) with the per-station derived
  `X-VD-Platform-Token = HMAC-SHA256(platform_secret[:32], station_id)`
  (station runtime also accepts `X-Internal-Token` with the same value); the
  shared deployment master token is never sent to a station. The payload contains
  metadata, visibility, effective bitrate/timezone/transition, slug, public
  origins/URLs, revision and a status-only nested ANU object (no key material).
  The station applies metadata/ICY, timezone, transition and bitrate; a bitrate
  change writes only that station's encoder config and reports
  `restart_required` without touching active playlist/shuffle/repeat. The
  gateway pushes settings on config update, on default change for affected
  inheriting stations, on station `config/apply` retry, and on station
  start/restart with retry while the backend becomes ready.
- Station programming mutations require `state_revision`: `GET
  /api/admin/schedule` and `GET /api/admin/rotation` return top-level
  `state_revision`/`applied_revision`, protected mutations (`station/mode`,
  `station/override`, `schedule`, `rotation`, playlist `play|restart` and
  playlist mutations/delete) reject a missing/null revision with 422
  `state_revision_required`, an invalid type with 422 `invalid_revision`, and
  any mismatch with 409 `stale_state` (with `detail.state`,
  `detail.state_revision`; schedule/rotation also `detail.current`) before side
  effects. `application` reports `error` with sanitized
  `error:"engine_sync_failed"` and `engine_synced:false` when an engine sync
  failure is terminal (or proven with no active playback operation), `pending`
  while an active playback operation is still `preparing_queue`/`recovering` or
  no error was recorded, `applied` after a confirmed ACK, and `saved` for
  stopped/intent-only changes. Playback commands (`start/stop/restart/skip`,
  playlist `play/restart`) also return durable operation fields (`operation_id`,
  `phase`, `operation`, `active_operation`, `last_operation`, `sync`,
  `server_time`); during a cold start with a pending Liquidsoap socket/queue ACK
  `application` is `pending`, not `error`. A healthy re-selection of the already
  active source answers `status:"already_active"` with its own confirmed no-op
  operation (`operation_id` matching the request, `outcome:"already_active"`,
  `engine_synced:false`, `application:"already_active"`), never a previous
  operation's phase/error. Operation phase changes increment `state_revision`;
  while `desired=playing` and an operation is `preparing_queue`/`recovering`/
  `unknown`, station status/health and public now-playing present a non-final
  state (`starting` with `recovering`/`engine_starting` reason) rather than a
  terminal `error` until the operation becomes `failed`. Errors returned by the
  API are sanitized user-facing messages with optional safe
  `error_id`/`correlation_id`; raw exceptions, stderr and paths never leave the
  backend.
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
  `SHA-256(key)` + UTC calendar month (`YYYY-MM`). ANU's free plan is 100
  requests per calendar month per API key; the period is documented as a UTC
  calendar month and `reset_at` is the first day of the next month at 00:00
  UTC, computed from the service clock. The same key in global and station-own
  scope shares one key-scoped bucket (never a per-station counter); a distinct
  station own key has its own bucket. A station's own key failure goes to LfDR,
  never silently to the global key. 401/403/429/timeouts use bounded
  backoff/circuit state; validation calls the provider before saving and does
  not consume stored config on rejection. The local ledger is never reset on a
  key edit or restart.
- ANU status payloads (`/api/platform/anu`, station `config`/`effective.anu`,
  and the station runtime QRNG diagnostics) separate key configuration from
  source availability:
  - `key_status`: `connected` (validated), `not_configured`, `key_rejected`
    (401/403), or `unknown` (configured but not checked yet). Quota/network
    limits do not mark a valid key as rejected.
  - `availability` / `source_availability` (and per-source `availability` +
    `label`): `active_connected`, `quota_exhausted`, `rate_limited`,
    `temporarily_unavailable`, `key_rejected`, `not_configured`, `unknown`
    (`available` for local SystemRandom). `state` keeps the historical public
    values (`connected`, `auth_error`, `rate_limited`, `quota_exhausted`,
    `temporarily_unavailable`, `not_configured`, `unknown`). Only the exact/
    normalized ANU monthly quota message (`{"message":"Limit Exceeded"}`,
    `Quota Exceeded`/`Monthly limit reached`/`Quota exhausted`) is classified
    as monthly `quota_exhausted`; transient
    `429 {"message":"Rate limit exceeded"}` (and generic 429/Too Many
    Requests/RateLimitExceeded) stays `rate_limited`, never sets a month-scoped
    error cooldown, honours `Retry-After` in its bounded backoff and never
    returns `anu_quota_exhausted` on validate/save. 401/403 is
    `auth`/`key_rejected`; network/timeout/TLS/server/invalid-response errors
    are `temporarily_unavailable`. Exhausted monthly quota is a neutral
    provider limit, not an application failure.
  - `quota` always includes key-scoped `used`, `limit`, `remaining`,
    `fill_ratio` (0..1), `fill_percent` (0..100), `month`, `period`
    (`monthly`), `period_timezone` (`UTC`), `period_start`, `reset_at`,
    `scope: "key"`, `scope_mode` (`global`/`inherit`/`own`), `per_station:
    false`, `shared`, and `authoritative` (the station runtime's platform-mode
    `authoritative: false` placeholder is used only before the first gateway
    diagnostics arrive; gateway status/effective/fetch payloads carry real
    key-scoped numbers).
  - `last_used_source` plus `last_used_source_label`, and per-source `sources`
    (`source`, `label`, `availability`, `state`, timestamps/error categories)
    report the real fallback actually used (ANU/LfDR/local). Logo picks never
    overwrite the music-shuffle source.
  - In platform mode the station runtime holds an authoritative gateway
    diagnostics snapshot from effective-settings pushes and QRNG fetch
    responses (safe whitelisted fields only, no keys/tokens). `status()`,
    `GET /api/admin/settings/qrng` and the internal effective-settings
    `qrng` payload report the gateway's actual `source`/`last_used_source`,
    `availability`, `key_status`, `sources` and `quota` (including
    `used`/`limit`/`remaining`/`fill_percent`/`reset_at`/`scope`) even when
    the gateway fell back to LfDR/SystemRandom; a gateway fallback response is
    never counted as a local ANU success or `active_connected`.
- Automatic recovery: while the local monthly ledger is exhausted the gateway
  skips provider requests until the UTC month key rolls over, then clears the
  month-scoped quota cooldown and resumes ANU on the next operation without a
  key reconnect or restart. Provider quota/rate-limit errors use bounded
  backoff (honouring `Retry-After` when present) and clear on the next
  successful fetch; a stale month-scoped error is never pinned forever.
  Successful fetches clear `last_error`/`last_error_at`.
- Global ANU: owner `GET/PUT/DELETE /api/platform/anu`,
  `POST /api/platform/anu/check`; keys stored encrypted, never returned; mode
  `inherit` removes only the station override and keeps quota history.
  Station check: `POST /api/admin/stations/{slug}/anu/check {api_key?}` checks
  the candidate or effective key without saving.
- Station internal fetch endpoint:
  `POST /internal/platform/qrng/bytes` (aliases `/api/internal/platform/qrng/bytes`,
  `/internal/platform/qrng`, `/api/internal/platform/qrng`; GET
  `/internal/platform/qrng/bytes?length=&station_id=&raw=1`) with the
  per-station derived `X-VD-Platform-Token` (the shared deployment master is
  not accepted) and optional matching `X-VD-Station-Id`; body
  `{station_id?, length}`. JSON returns
  `{ok, station_id, source: anu|lfdr|local, source_label, length,
  encoding:"base64", bytes}` plus additive authoritative diagnostics
  (`availability`, `source_availability`, `key_status`, `state`, `configured`,
  `has_key`, `quota`, `sources`, `last_used_source`, `last_used_source_label`,
  `last_used_at`, `last_used`, `last_error`, `last_error_at`,
  `last_check_at`); `Accept: application/octet-stream` or `raw=true` returns
  raw bytes with `X-VD-QRNG-Source`, `X-VD-QRNG-Availability` and
  `X-VD-QRNG-Key-Status`. Missing/wrong/mismatched token →
  403, length outside 1..65536 → 422. Station runtimes use this service while
  resolving the real key server-side and propagate the returned source/quota/
  status into platform-mode diagnostics without treating fallback bytes as
  ANU success. The same authentication protects
  `/internal/platform/disk/reserve|release` for the shared disk ledger
  (`bytes` non-negative; `bytes=0` checks availability; insufficient space →
  507 `insufficient_space`; release clamps at zero and is idempotent).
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

- Origins: `GET /origins.json` returns the resolved platform role bootstrap
  `{primary, primary_url, primary_id, reserve, reserve_url, reserves, allowlist,
  origins}` where every origin entry carries `primary`/`reserve`/`role`.
  `https://vanilla-dream.cc.cd` is the primary and
  `https://vanilladream.duckdns.org` the reserve in the production allowlist;
  role comes only from the allowlist + persisted `public_primary_url`
  preference (backfilled non-destructively from a validated station primary or
  deployment seed on upgrade), never list order, request Host, health or
  current audio origin. Owner-only `PUT/POST /api/platform/domains/primary
  {primary_url}` validates against the allowlist, persists atomically and
  pushes effective settings to ready stations. Full origins are returned by
  public station/API DTOs, M3U/PLS, invite/reset links and Platform Domains.
- Public: `GET /api/public/stations` (visible + `provision_state=ready` only,
  registration order), `GET /api/public/stations/{slug}` (direct hidden allowed;
  pending/failed stations are not resolvable; unknown → 404; includes `id, slug,
  name, description, genre, stream_name, icon, color, urls, origins/roles,
  primary_url, reserve_url` and runtime status), and
  `GET /api/public/stations/{slug}/now-playing|history|queue|events|cover/{id}|
  playlist-cover/{id}` proxied to the station backend with JSON/SSE identity,
  URL and cover rewrites for the requested allowed origin. Only exact safe
  sub-paths (`now-playing`, `history`, `queue`, `events`, `cover/<id>`,
  `playlist-cover/<id>`) are accepted; raw percent-encoded/traversal/dot/backslash
  paths are rejected with 404 before upstream forwarding. Unknown sub-path → 404
  JSON; unreachable station → 502 JSON.
- Public queue: `GET|HEAD /api/public/stations/{slug}/queue` is a read-only
  projection of planned future positions (`{queue_revision, server_time,
  stopped, items:[{position,title,artist,duration,cover_url}]}`), excluding the
  current track. It never refills/rebuilds/shuffles/mutates the queue, advances
  history or consumes QRNG; stopped stations return `stopped:true` with empty
  items. The gateway allows only the exact station-scoped path, rewrites covers
  for the requested allowed origin, sets `no-store` and applies the public
  origin/CORS policy.
- Audio: `GET|HEAD /{slug}/radio.mp3` streams the exact Icecast mount
  `/s-<station_id>.mp3` without buffering or redirecting to HTML; missing mount
  → JSON 404/503. `GET /{slug}/radio.m3u` and `/{slug}/radio.pls` point to
  `{origin}/{slug}/radio.mp3` using the requested allowed origin and
  `stream_name`/name.
- Station admin: `GET /api/admin/stations` (owner all, admin assigned,
  including hidden, omitting pending/failed creation rows); `POST
  /api/admin/stations` (owner or `can_create`; body `name` + optional `slug,
  description, genre, stream_name, visible, icon, color`; `icon` and `color`
  must be supplied together or omitted for QRNG selection; `Idempotency-Key`
  header/field; creates `st_`+12 hex id, next free port, empty stopped station
  and creator ACL). Creation is a durable short-transaction lifecycle: reserve
  row `pending` + fence + disk claim, run worker `provision` and `start_backend`
  (management backend only, never engine) outside any SQLite write lock, wait
  for health readiness, push effective settings, then publish `ready`/order/
  idempotency/audit atomically. Repeated same key waits for an in-flight
  creation and returns stored 201 only after readiness; same key with different
  body → 409. On failure or crash, compensation stops/deprovisions/removes only
  the new station and restores slug-history/ACL/idempotency; if cleanup cannot
  be confirmed the row stays hidden `failed` (`provision_error_id`) and is
  retried on the next request/startup recovery. Responses include compact
  `error_id`/`correlation_id`; worker stderr/secret detail stays in sanitized
  journals. Config/logo/ANU/delete endpoints as above.
  Product lifecycle: legacy aliases
  `POST /api/admin/stations/{slug}/station/start|stop` (the UI path) and
  operation-aware primary `POST .../start|stop` (`operation_id`,
  `Idempotency-Key`, `X-Operation-Id`) are available to the owner and assigned
  admin and proxy to the station backend `/api/admin/station/start|stop`,
  preserving body/headers and returning its operation contract
  (`operation_id`, `phase`, `active_operation`, `last_operation`,
  `application`, `engine_synced`, `state_revision`). The gateway still checks
  session/CSRF/ACL/freshness, rejects maintenance `start` with 409
  `maintenance_active` before any push/proxy, pushes effective settings before
  `start` outside the lifecycle lock, and leaves the station backend's error
  response untouched. If that pre-apply push fails, a successful `start` runs
  a bounded post-start retry of the saved effective settings (`attempts=8`,
  `0.4 s` delay) before answering; a failed `start` never triggers that retry.
  An already-playing station with a pending bitrate restart
  (`restart_required` from the effective-settings push) performs one
  correlated engine restart of only that station (`restart_engine` through the
  internal lifecycle endpoint) inside `start`, clearing the pending flag only
  after success; a stopped station still performs an ordinary start. The
  station backend owns `playback_operations` and calls
  the internal engine lifecycle endpoint → fixed worker, which synchronizes
  platform DB `desired_state`/`observed_state`/`last_lifecycle_error` (success
  start → `playing/running`, success stop → `stopped/stopped`, failure →
  sanitized error without fake success). When a reachable station backend
  executes product `stop` it converges local `desired_state=stopped`, current
  playback/queue, sync/recovery flags and deferred track purge; if it is
  unreachable, legacy/operation-aware `stop` falls back to the worker stop +
  local finalizer `POST /api/internal/platform/station-stop` and reports
  `station_state_sync`/`station_state_synced` honestly; unreachable `start`
  returns 502 `station_unavailable` with no false success. Primary
  `.../start|stop` without operation correlation keeps the direct gateway
  worker lifecycle + finalizer response (`ok/action/correlation_id/station/
  runtime/station_state_sync`). During maintenance product `stop` stays
  allowed. Failures return `error_id`/`correlation_id` (or the station
  backend's unchanged error) and raw stderr is never exposed. The station
  backend's own engine mutations use
  `POST /api/internal/platform/engine/lifecycle`
  (`start_engine|stop_engine|restart_engine`) with per-station HMAC token; the
  gateway verifies token↔station↔ready/non-deleting row, rechecks maintenance
  and invokes the same worker, updates platform DB and returns `error_id`/
  `correlation_id` on 502. A shared per-station gateway lock serializes admin
  lifecycle actions and this endpoint across the worker call and DB update
  (effective-settings HTTP pushes/retries run outside the lock, before and
  after that critical section, so a starting backend's lifespan auto-start
  cannot deadlock with the gateway); a worker `station_stopped` rejection syncs
  platform `stopped/stopped`, and `station_state_unavailable` records the error
  without overwriting desired/observed state. `.../skip` proxies to the station
  backend. Engine/service restart is **not** a product action: legacy
  `POST .../restart` and `.../station/restart` (plus any catch-all/proxied
  station restart or station-side `/api/admin/station/restart` in platform
  mode) are owner-only and a per-station token is not an owner credential;
  ordinary admins receive 403.

  Owner-only technical services and maintenance:
  `POST /api/platform/stations/{station_id}/services/{start|stop|restart}`
  requires owner + CSRF, revalidates current role/account/station readiness
  under the per-station lifecycle lock immediately before side effects, and
  uses only the fixed worker allowlist (`stop_engine`, `stop_backend`,
  `start_backend`, `start`, `restart`, `start_engine`, etc.; no arbitrary unit
  names/shell). `stop` sets durable platform `maintenance=1` before stopping
  the engine and station backend, preserves `desired_state`, records
  `observed_state=stopped`, and leaves maintenance until an explicit owner
  `start`/`restart`; `start`/`restart` clear maintenance on success (restoring
  it on failure) and restore broadcast only when desired intent is `playing`
  (desired `stopped` starts/restarts the management backend only, never the
  air engine). Response:
  `{ok, operation_id, correlation_id, action, station_id, maintenance,
  maintenance_state, station, services, runtime}`; errors are sanitized 502/
  404/409/422 with `error_id`. Maintenance is exposed as `maintenance`,
  `maintenance_state` (`maintenance`|`normal`), `maintenance_since`,
  `maintenance_reason` on station payloads/state/status/services/public status;
  maintenance overrides public/admin status to `off` (`reason: maintenance`)
  while preserving desired intent, and blocks internal engine start/restart
  with 409 `maintenance_active`. The gateway rejects every product start/resume
  path during maintenance before proxying or touching station state — direct
  `start`/`station/start` and `playlists/*/play|restart` (including catch-all
  aliases) — with 409 `maintenance_active`; product `stop`, deletion,
  configuration and owner service actions remain available. A failed engine
  start in the station backend restores the previous `desired_state` and
  lifecycle flags (`_stopping`, bitrate-restart/recovery/engine-start markers)
  while keeping diagnostics, so a rejected or failed launch never leaves a
  stale `desired_state=playing` behind.

  Global radio platform recovery: owner-only `POST
  /api/platform/services/radio/restart` (CSRF) creates a durable
  `platform_operations` row (`scope=all_radio`) and returns 202
  `{operation_id, scope:"all_radio", status:"queued", affected_stations:[...]}`
  before any destructive step. The actual recovery runs in a fixed root
  systemd oneshot (`vanilla-dream-radio-platform-recovery@<operation_id>.service`,
  `deploy/platform_recovery.py`), queued through the worker's fixed
  `platform_restart` action with `systemctl start --no-block`; it is
  independent of the gateway/provision worker cgroup, so restarting them does
  not kill the executor. It touches only Vanilla Dream Radio units: stops
  present station backends/engines, restarts provision worker, shared Icecast
  and gateway in order, waits for gateway health, then starts station backends
  (skipping maintenance stations) and starts Liquidsoap only for stations with
  desired intent `playing` and a non-empty library; stopped/empty/maintenance
  stations stay off air. Before starting each station backend and again before
  starting its Liquidsoap unit, the executor re-reads the current station row
  (`desired_state`, `maintenance`, presence/deleting) from the platform DB
  instead of trusting the operation snapshot, so stops, maintenance entries or
  deletions made while an operation is queued/running are honored. It writes
  atomic status JSON under `<platform db dir>/operations/`, refreshing
  `updated_at`/`heartbeat_at` on every step and during gateway/unit waits while
  alive; the gateway reconciles it and serves
  `GET /api/platform/services/operations/{operation_id}` (owner) with
  `{operation_id, scope, status, started_at, finished_at, current_step,
  error_id, error, stations}`. Repeated restart while queued/running returns
  the existing operation (`reused:true`) without starting a parallel one; if
  the background dispatch or oneshot never produced a status file,
  startup/read reconciliation re-queues the same operation id after a grace
  interval (max 3 attempts, then `failed` with a sanitized `error_id`) so the
  operation cannot block recovery forever. If the oneshot died after writing a
  `running` status file, its heartbeat/mtime becomes stale after the configured
  timeout (300 s default; the systemd unit is hard-killed at 240 s + 30 s
  before that) and reconciliation marks the operation `failed` with
  `error_id`/`platform_recovery_status_timeout`, allowing a fresh request;
  stale status files are not blindly re-dispatched and terminal or fresh
  operations are untouched.
  `GET /api/platform/services` keeps `services`/`stations`/`station_count` and
  adds per-station `maintenance` fields, top-level `maintenance` summary and
  `platform_operation` (latest all_radio operation). The executor never exposes
  secrets or arbitrary command arguments; an unreachable gateway is handled by
  the documented narrow owner SSH/systemd recovery path in RUNBOOK.md.
  Station admin storage status:
  `GET /api/admin/stations/{slug}/storage/disk` (station backend
  `/api/admin/storage/disk`) returns aggregate shared disk totals from the
  platform ledger using the per-station token; no foreign station names or
  paths. A failed probe returns 503, never fake zeros.
- Catch-all `ANY /api/admin/stations/{slug}/{rest}` proxies to station backend
  `/api/admin/{rest}` preserving query, JSON, multipart/streaming uploads,
  downloads, Range and SSE. Client `Cookie`, `X-CSRF-Token`, `Authorization`,
  `X-VD-*`, `X-Internal-*` headers are stripped; the gateway adds
  the per-station derived `X-VD-Platform-Token`, `X-VD-Account-Id`,
  `X-VD-Account-Role`, `X-VD-Station-Id`, `X-VD-Station-Slug`,
  `X-VD-Public-Origin`. Mutating legacy `/api/admin/settings` paths are
  rejected (`403 settings_managed_by_platform`); default-playlist changes use
  `PUT /api/admin/stations/{slug}/default-playlist`.
- Platform owner (`owner` only; 403 for admins):
  defaults; global ANU; `GET /api/platform/domains`,
  `POST /api/platform/domains/check` (platform-safe probe of `/` SPA and
  `/api/public/stations` plus DNS/topology, shared with the periodic
  `python -B -m app.platform.dns_monitor` service, `requires_station:false`,
  works with zero stations and without legacy `/api/public/now-playing`/
  `/radio.mp3`; reports DNS `ok|mismatch|unconfigured|unknown`, HTTPS
  connection/certificate, page and API `ok|http_error|invalid|unavailable` and
  aggregate broadcast `no_stations|stopped|on_air|unavailable|degraded`
  separately; the broadcast summary includes ready non-deleting hidden
  (`visible=0`) stations, keeps declared `desired`/`status` distinct from the
  lightweight stream probe (`stream_ok` plus `stream_status`
  `ok|failed|unavailable|not_checked`, and `streams`/`stations` details), and
  does not treat an unchecked stream as verified; page/API errors are not
  certificate/HTTPS errors and zero/stopped/faulty stations do not make the
  domain unavailable); primary change requires a fresh confirmed check;
  `GET /api/platform/resources`;
  `GET /api/platform/disk` returns `reserve_bytes`, `system_reserve_bytes`,
  `default_reserve_bytes`, `min_reserve_bytes` (512 MiB minimum for OS,
  SQLite/WAL, logs and Adminbot; default 3 GiB unchanged). `PUT
  /api/platform/disk/reserve` (alias `PUT /api/platform/settings/disk`)
  persists owner `disk_reserve_bytes`, CSRF, audited
  `platform.disk.reserve.update`, rejects below-minimum values with 422
  `invalid_reserve_bytes` (`fields.reserve_bytes`, `min_reserve_bytes`,
  `reserve_bytes`), applies legacy below-minimum stored values fail-safe as
  the minimum without rewriting the row, and never blocks freeing operations;
  env values below the minimum are clamped fail-safe at startup;
  `GET /api/platform/services` (gateway, shared Icecast and per-station
  backend/engine plus maintenance/status fields and latest platform operation;
  zero stations normal); owner station service actions/global recovery/status
  endpoints as above; backup policy/estimate/list/create/
  cancel/download/delete/restore; admin accounts/invitations/reset endpoints.

### Admin navigation and unified settings

The admin sidebar keeps Обзор, Медиатека, Плейлисты, Расписание and Настройки,
with the playlist list and account block; there is no separate «Управление»
block or «Все станции» item. The station switcher lists accessible stations
with logos and live statuses, supports search/scrolling/long names/mobile and
contains «Все станции» plus «Создать радио» when `can_create`.

Settings are one page with horizontal tabs: «Станция»
(`/admin/settings/station` or `/admin/stations/<slug>/settings`),
«Администраторы» (owner) and «Платформа» (owner) at
`/admin/settings/admins|platform`; `/admin/settings` redirects to the matching
tab and legacy `/admin/admins`, `/admin/platform/*` redirect to the new tabs.
Owners see all tabs, ordinary admins only «Станция»; server-side ACL, unsaved
changes guard, direct links, refresh and browser history are preserved, and
owners can open global tabs without any stations (with the station tab showing
an empty/create state). The platform tab includes the persisted system disk
reserve card (`GET /api/platform/disk`, `PUT /api/platform/disk/reserve`).

## Station lifecycle and isolation

- Provisioning runs through the root provisioning worker (outside the gateway
  sandbox) and creates a dedicated Unix user/group `vdradio-<station_id>`
  (not a member of `vdradio`), directory
  `/srv/vanilla-dream-radio/stations/<id>` (mode `2770`, owner
  station-user:`vdradio`, files `0660`, other=0), config directory
  `/etc/vanilla-dream-radio/stations/<id>` (`0750 root:station-group`, no
  group write on the directory), env, per-station Liquidsoap script/env,
  encoder/station metadata files (`0640 root:station-group`; only
  `encoder.liq`/`station.liq` are `0660` and mounted writable as specific
  `ReadWritePaths` files in the station unit) and a shared-Icecast mount block
  with unique per-mount username/password. The station backend rewrites those
  two include files in place (no sibling temp/rename in the protected config
  directory), so it cannot replace root-owned `env`, `liquidsoap.env.liq` or
  `liquidsoap.liq`. The global
  Icecast source password is an operator-only fallback and never copied into
  station env/Liquidsoap config; legacy shared station credentials are rotated
  on refresh/update. Station directories are: `app.db`, `music/`,
  `covers/` (+ `playlists/`), `runtime/`, `exports/`, `logs/`, `station.json`.
  The station runtime initializes its own SQLite database and keeps the
  station modes (`2770` setgid dirs, `0660` files including `app.db`,
  `app.db-wal` and `app.db-shm`; the platform DB/secret remain `0750`/`0600`).
  The station backend's `enforce_db_permissions` applies the station scheme
  for a non-empty `station_id`; new WAL/SHM files inherit group `vdradio` and
  `0660` from the setgid directory and station unit `UMask=0007`. The gateway
  runs as `vdradio` (shared group `vdradio`) so it can read/write station files
  for owner backups/restore and read the delete preview counts read-only
  without cross-station runtime access. Read-only SQLite opens use the shared
  private snapshot helper (`backend/app/sqlite_snapshot.py`): source DB (+ WAL)
  is copied into a private temp dir with stable source-identity checks and only
  that copy is opened, so preview/update/backup/recovery reads never open the
  source with SQLite and never create foreign `-wal`/`-shm`; partial, symlinked
  or rollback-journal states fail closed (`null` preview, or a clear
  normalization error before touching files). `deploy/update.sh` and idempotent
  `deploy/migrate_v2.py` normalize every ready station's existing data tree
  in place (chmod/chown only, no open-file replacement or service restart), so
  an older `0750`/`0600` station directory is repaired without interrupting a
  broadcast; if the DB is still unreadable the preview stays `null`, not `0`.
- Lifecycle (`start|stop|restart|start_backend|stop_backend|start_engine|
  stop_engine|restart_engine|fix_ownership|sync_icecast|status|platform_restart`)
  goes through the worker's fixed allowlist to root `vd-stationctl`/fixed
  systemd template with validated
  `st_<hex>` ids and fixed unit names; the gateway has no working sudo
  escalations. In local/unit tests without a configured worker socket, the
  narrow CLI runner is used as an explicit fallback. Starting sets desired
  state playing and starts station backend + Liquidsoap; stopping marks desired
  `stopped` before stopping only the engine so management remains available;
  `vd-stationctl` clears stale recovery/error/bitrate-restart flags on
  start/restart and restores the prior state if the unit action fails. The
  worker mutation lock serializes lifecycle requests and refuses
  `start_engine`/`restart_engine` when station DB `desired_state` is not
  `playing` or `_stopping=1` (read via the shared private SQLite snapshot
  helper; no sidecar creation). In platform mode the station backend
  routes all mutating engine paths (start/stop/restart, settings,
  recovery/scheduler) through the gateway internal lifecycle endpoint with its
  per-station HMAC token; it fails closed when the IPC endpoint is unavailable
  and never falls back to local mutating `systemctl`. Platform and station
  desired state are synchronized after success/failure; a failed station-side
  start rolls `desired_state` and related lifecycle flags back to the previous
  intent, and readiness is verified
  by engine socket, queue ACK, mount and audio rather than treating
  `systemctl start` as proof of broadcast. Desired state is persisted per
  station; an explicitly stopped or maintenance station stays stopped/off
  after reboot and is not restarted by schedules, auto-start or backend
  restarts. A backend restart does not by
  itself drop the stream; engine failure recovery restores the same desired
  state/source. Station creation returns an empty, stopped station;
  inheritance never copies music or auto-starts it.
- Shared Icecast mount configuration is rendered from root-owned station env
  files by `deploy/icecast_config.py`; mount identity is `/s-<id>.mp3` and per-mount
  username/password are unique (Icecast 2.4.4 `client_check_source_auth`).
  Config is installed `root:vdradio 0640`; adding/removing a mount or refreshing
  credentials rewrites it and sends SIGHUP; update always sends SIGHUP after
  applying config. Active sources are not restarted. Legacy root mount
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
  `estimate_bytes`, `free_bytes`, `remaining_after_bytes`, `fits` plus
  `floor_bytes`, `reserved_bytes`, `available_bytes` (shared persistent disk
  ledger: real free space minus persisted owner `disk_reserve_bytes` (fallback
  `VD_PLATFORM_DISK_RESERVE_BYTES`, default 3 GiB; minimum 512 MiB) minus all
  active claims).
  The same reserve applies to every station immediately and is editable by the
  owner in the «Платформа» tab (`GET /api/platform/disk`,
  `PUT /api/platform/disk/reserve`, alias `PUT /api/platform/settings/disk`,
  CSRF, audit `platform.disk.reserve.update`; values below `min_reserve_bytes`
  are rejected 422 and legacy stored values below it clamp fail-safe). Ledger
  status/reset aggregates
  are available to station backends via per-station token
  (`/internal/platform/disk/status|reset`, aliases `/api/internal/platform/...`)
  without exposing station names/paths; a probe failure returns 503
  `disk_status_failed`, never fake zeros. `POST /api/platform/backups {station_id|slug,
  type}` atomically reserves the estimate and returns 202 (507
  `insufficient_disk` when unavailable); the worker holds/releases the claim
  around writing and rechecks before writing, failing with `insufficient_disk`
  on ENOSPC/guard failure. `GET /api/platform/backups`, `GET .../{id}/download`
  (streamed `application/gzip`), `DELETE .../{id}` (cancel active or delete
  finished), `POST .../{id}/cancel`, `POST .../{id}/restore {confirm:true}` are
  owner-only.
- Archive `.tar.gz` contains `manifest.json`, `station.json`, a sanitized
  consistent SQLite copy of `app.db` (`settings._qrng*` and `_platform*`
  markers including `_platform_effective_anu_key`, sessions and old `admin` rows
  removed, `secure_delete` + WAL checkpoint + `VACUUM` rebuild), plus
  `music/**` and `covers/**` only for `full`.
  `settings_data` has no audio/covers; restoring it keeps existing audio/covers
  and cannot recover deleted audio files.
- Restore validates safe archive paths/types, manifest station/backup/type
  identity, SQLite `PRAGMA integrity_check`, slug collision (for a deleted
  station), disk reserve, stops only the target station through the root
  provisioning worker,
  extracts to isolated temp, swaps only that station's DB/files with rollback,
  restores metadata (keeping the current ANU key; restoring a deleted station
  provisions it with the same id/slug), rewrites `station.json`, invokes
  `fix-ownership` before backend/engine start (failed ownership repair fails
  with 502 `restore_ownership_failed` and rolls back files/DB and a newly
  restored station), keeps a non-playing station stopped (starts only its
  management backend), restarts a permanently playing station, pushes effective
  settings and leaves all other stations/platform accounts untouched.
  `DELETE /api/platform/backups/{id}` on a queued/running/cancelling backup
  returns 202 `{ok:true, cancelling:true, backup:{state:"cancelling"}}`; a
  finished backup returns 200 `{deleted:true}`. Restore returns 200 after
  files/DB mutation with `runtime` (`applied:false, error:"restart_failed"`
  when the service restart failed) and `effective_settings_push`; corrupt/
  foreign archives return 422 `restore_validation_failed` before mutation.

### Resources

`GET /api/platform/resources` returns real `shutil.disk_usage` disk,
`/proc/meminfo` memory, CPU count/load, per-station path-based breakdown
(`music/covers/exports/database/runtime/other`), backup archive/temp bytes and
separate platform DB bytes. Disk used/free are filesystem-level, breakdowns are
not double-counted; disk errors return 503 `disk_check_failed`, not zeros.
`GET /api/platform/services` reports gateway/shared Icecast unit state and each
station's backend/engine unit state via a read-only inspector, per-station
`maintenance`/`maintenance_state`, a top-level `maintenance` summary and the
latest `platform_operation`; zero stations is normal. `GET /api/platform/domains` returns sanitized DNS/topology DTO plus
configured origins; `POST .../domains/check` runs the platform-safe probe
shared with `python -B -m app.platform.dns_monitor` (separate DNS `ok|mismatch|
unconfigured|unknown`, HTTPS connection/certificate, page/API `ok|http_error|
invalid|unavailable|unknown` and broadcast `no_stations|stopped|on_air|
unavailable|degraded|unknown` observations; hidden ready stations count in
the owner broadcast summary without appearing in `/api/public/stations`;
declared runtime status is kept separate from the lightweight `/<slug>/radio.mp3`
prefix probe (`stream_ok`, `stream_status`, `streams`, `stations`); no legacy
routes; page/API errors are not certificate/HTTPS errors, and
zero/stopped/faulty stations keep the domain available; primary change
requires a fresh confirmed check).

### Infrastructure database backup

`deploy/backup_v2.py` (run daily by `vanilla-dream-radio-backup.timer` as root,
`UMask=0077`) writes compact SQLite online backups of `platform.db` and every
`stations/st_*/app.db` into `/var/backups/vanilla-dream-radio` (`0600`),
verifies each with `PRAGMA integrity_check`, and keeps the 7 newest files per
series. It never includes music/covers and never follows symlinks. Each
database is read through the shared private SQLite snapshot helper (main DB +
optional WAL copied into a private temp dir with stable source-identity checks;
the source is never opened by SQLite), so the service never creates root-owned
sidecars, and incomplete/symlinked/journal WAL state fails closed. This is an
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
  history, `desired_state`, settings, origins and ANU config/quota; the
  validated effective primary origin is persisted as `public_primary_url`.
  Migrates the legacy quota file into `quota_ledger`.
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

- **Public edge:** Caddy is the only public listener. Gateway and station
  backends bind `127.0.0.1`; Icecast is loopback only; station ports, the
  provisioning/Icecast sockets and internal endpoints are never published by
  Caddy (404 for `/api/internal/*` and `/internal/*`). Legacy root audio routes
  return 404 and never redirect to HTML.
- **Gateway sandbox:** `vanilla-dream-radio-api.service` runs as unprivileged
  `vdradio` with `ProtectSystem=strict`, `ProtectHome=yes`, `PrivateTmp=yes`,
  `NoNewPrivileges=yes` and an explicit write surface limited to
  `/var/lib/vanilla-dream-radio`, `/var/log/vanilla-dream-radio`,
  `/var/backups/vanilla-dream-radio`, `/run/vanilla-dream-radio` and
  `/srv/vanilla-dream-radio/stations`. `/opt/vanilla-dream-radio`, `/etc`,
  systemd units and user accounts are read-only for the gateway. Although the
  sudoers file retains a narrow `vd-stationctl` rule for legacy/manual use, the
  gateway unit sets `NoNewPrivileges=yes` and cannot escalate via sudo; its
  provisioning/lifecycle path is the worker socket only.
- **Root provisioning worker boundary:** `vanilla-dream-radio-provision.service`
  is a separate root systemd unit running
  `python3 -I deploy/provision_worker.py` outside the gateway mount namespace
  (so `ProtectSystem=strict` on the gateway is not inherited). It runs with
  `ProtectSystem=strict`, `NoNewPrivileges=yes`, `PrivateTmp=yes` and a minimal
  `ReadWritePaths` of exactly `/etc/passwd`, `/etc/shadow`, `/etc/group`,
  `/etc/gshadow`, `/etc/.pwd.lock`, `/etc/vanilla-dream-radio`,
  `/etc/systemd/system`, `/srv/vanilla-dream-radio` and
  `/run/vanilla-dream-radio`. `/var/lib/vanilla-dream-radio` is explicitly
  `ReadOnlyPaths` (the worker may read the platform registry/secret but cannot
  write it); `/opt/vanilla-dream-radio`, `/home` and `/root` stay read-only.
  Account updates use the locked in-place writer in
  `deploy/system_accounts.py`; shadow-utils temp/lock siblings cannot be
  created. The worker starts before the gateway (`Before=api`) and is enabled
  and restarted by install/update before the gateway switch.
- **Worker IPC authentication and permissions:** the socket path is
  `/run/vanilla-dream-radio/provision.sock`; the parent directory is
  `0750 root:vdradio` and the socket is `0660 root:vdradio`, validated for
  ownership/mode/inode and symlink safety when created. Only root and `vdradio`
  peer UIDs are accepted via `SO_PEERCRED` (tests with an isolated prefix allow
  their own UID). Protocol is one newline-delimited JSON object per connection
  (max 16 KiB, 10 s read timeout, one response line), carrying a `token` equal
  to hex `HMAC-SHA256(platform_secret[:32], b"provision-worker")`, a fixed
  `action`, validated `station_id` (`st_<hex>`), optional slug/port/name only
  for `provision`, and a bounded `correlation_id`. Unknown fields, invalid
  tokens, wrong peer, unsupported actions and malformed values are rejected
  before any helper call; mutating helper calls are serialized (and engine
  start/restart are additionally guarded by the station DB desired/stopping
  state).
- **Worker action surface:** only the fixed allowlist
  `start|stop|restart|status|provision|deprovision|fix_ownership|sync_icecast|
  start_backend|stop_backend|restart_backend|start_engine|stop_engine|restart_engine|
  platform_restart` is accepted. `platform_restart` requires empty station id
  and a validated `op_<16 hex>` operation id and only runs the fixed
  `systemctl start --no-block vanilla-dream-radio-platform-recovery@<op>.service`
  template (no arbitrary unit/shell). The worker constructs a fixed argv for the root-owned
  `vd-stationctl` helper (never a shell, arbitrary systemctl arguments,
  paths or user-supplied environment); the helper re-validates IDs/ports/
  names and only runs fixed unit names. Errors return compact sanitized codes
  (`unauthorized`, `invalid_request`, `unsupported_action`, `unavailable`,
  `failed`, `timeout`) plus `correlation_id`; raw stderr/secrets are never
  returned to the gateway or written to logs (single-line sanitized events
  only). The gateway receives compact `error_id`/`correlation_id` in API
  errors while details remain in journald for support.
- **Lifecycle state and cleanup:** station creation runs as a durable
  `pending → ready|failed` state machine outside SQLite write locks. Pending and
  failed rows are hidden from public/admin catalogs; only the fenced
  publication transaction makes a station visible. Failed creations compensate
  with `stop_backend` + `deprovision` + confirmed directory/registry/ACL/slug-
  history/idempotency cleanup; incomplete cleanup leaves a hidden `failed` row
  with `provision_error_id` that is retried on the next create request and by
  gateway startup recovery (`recover_pending_creations`), alongside interrupted
  deletion recovery. Startup also drops orphaned gateway-owned disk claims
  while preserving station claims. The gateway's station-delete path is
  owner-only and uses the same worker boundary.
- **Gateway↔station authentication:** station runtime tokens are derived per
  station: `X-VD-Platform-Token = HMAC-SHA256(key=platform_secret[:32],
  message=station_id)` (lowercase hex). The shared deployment master token is
  never sent to a station or accepted by internal platform endpoints. Station
  runtimes accept platform tokens only in explicit platform mode and never
  trust client-supplied identity/role/station headers; gateway strips client
  cookies/authorization/`X-VD-*`/`X-Internal-*` and supplies trusted headers.
  Station-internal `/api/internal/*` endpoints additionally require a loopback
  peer; QRNG, shared disk reservation/release/status/reset and engine lifecycle
  authenticate with the same per-station token and reject mismatched station
  ids; engine lifecycle additionally requires a ready, non-deleting station row,
  accepts only the fixed engine-action allowlist and never returns raw stderr.
  Station auth dependencies bypass local session/CSRF only for that verified
  token; the gateway remains the authority for accounts, CSRF and ACL.
- **Origins and public reads:** origin policy validates `Host` against the
  `VD_PUBLIC_ORIGINS` allowlist (unknown → 421 `untrusted_host`). Domain roles
  come from the single platform resolver: allowlist + persisted
  `public_primary_url`; production makes `https://vanilla-dream.cc.cd` primary
  and `https://vanilladream.duckdns.org` reserve. Only the owner can change the
  primary (`PUT/POST /api/platform/domains/primary`), validated inside the
  allowlist and audited; `/origins.json` exposes roles without secrets.
  Cross-origin public GET reads (catalog/now-playing/history/covers/M3U/PLS)
  are allowed without cookies/auth/CSRF between configured origins and get
  `Vary: Origin` + CORS origin; SSE, auth and admin APIs are same-origin only.
  All mutations and admin APIs require session + CSRF; streaming proxy strips
  control characters and forwards `Icy-MetaData` only when requested.
- **Files and secrets:** app tree `/opt/vanilla-dream-radio` is root-owned
  read-only for services; platform DB/secret and backup archives are
  `0600`/`0750`; station data dirs are `2770` station-user:vdradio and stations
  never join the gateway group; station configs stay root-owned. Secrets (ANU
  keys in provider form, session/invitation tokens, Icecast/admin passwords,
  platform secret, worker HMAC token) are never logged or returned by APIs;
  archive manifests/audit logs omit them and backup SQLite is sanitized/rebuilt.
  Icecast config groups are applied correctly (`root:vdradio 0640`) so SIGHUP
  works for `vdradio` without widening permissions.
- **Adminbot and shared infrastructure:** Adminbot shares the VPS; its Caddy
  site, service, database, ports and secrets are outside radio changes. Every
  Caddy change is validated, reloaded and followed by Adminbot health plus radio
  HTTPS/public-routes, restoring only the radio site file on failure. E2E/local
  tests use deterministic fakes and never call production ANU quota or
  production services.

## Media enrichment settings (2.2.0)

The platform gateway owns global AcoustID/enrichment policy and the encrypted
global user key; station runtimes hold no raw keys at rest. See
[`MEDIA_LIBRARY.md`](MEDIA_LIBRARY.md) for the full contract. Summary:

- Env: `VD_ACOUSTID_APP_KEY` (server-side application key, placeholder only in
  `.env.example`, never committed/logged) and optional
  `VD_ACOUSTID_USER_KEY` operator seed fallback (used only when no encrypted
  global key is stored in `platform_settings`). `VD_ACOUSTID_INHERITANCE_CONFIRMED`
  is deprecated/ignored (no confirmation gate; existing env lines are harmless)
  and is no longer added by `deploy/platform_env.py`, which still preserves
  operator-provided keys and lines. Deploy scripts ensure
  `libchromaprint-tools` (`fpcalc`) best-effort without restarting Icecast or
  stations.
- Owner API: `GET /api/platform/enrichment` (masked config + aggregated
  diagnostics including additive `error_codes`/`error_categories` and per-station
  `last_error` code/category/time, no secrets), `PUT /api/platform/enrichment`
  (`auto_enabled`, `audio_recognition_enabled`, `inherit_user_key`; optional
  `config_epoch`, pushes effective settings to all stations), `PUT/DELETE
  /api/platform/enrichment/user-key`, `POST
  /api/platform/enrichment/user-key/check` (format check only, never saves).
  All responses are masked/boolean; audit rows never contain key material.
  Config exposes saved vs effective flags, `key_status`
  (`own`/`inherited`/`not_connected`), `acoustid_status`
  (`own`/`inherited`/`disabled`/`no_key`/`not_connected`), `inheritance_status`
  (`disabled`/`no_key`/`available`; never `unconfirmed`), `audio_available` and
  the legacy `inheritance_confirmed: true`. On the platform endpoint
  `inherit_user_key_effective` is global (global inherit toggle + key + auto);
  on station config/effective payloads it is station-scoped and is false for a
  station that opts out even when the global value is true. Shared-key
  inheritance is enabled by default when the global toggle is on and a global
  key is configured; no extra confirmation/env gate exists.
- Station config: `GET/PUT /api/admin/stations/<slug>/config` gain an additive
  `enrichment` object (station toggles/status/effective flags/config_epoch)
  and accept additive enrichment fields plus own-key set/replace/
  `acoustid_user_key_action: "delete"|"inherit"`. New stations default all
  enrichment toggles to on and immediately use the shared key when configured;
  legacy rows with missing values behave the same. Existing config/unknown
  field validation and ACL/CSRF/revision rules are unchanged. Global policy
  overrides station policy; disabling stops new/queued lookups immediately.
  Own station keys are stored encrypted in `stations.acoustid_user_key_encrypted`
  using `platform.secret` (outside DB/backups) and take priority; an invalid or
  unreadable own key never silently falls back to the shared key; deleting the
  own key is the explicit switch to inheritance. Station
  `GET /api/admin/enrichment/status` has an additive secret-free `providers`
  map (`state`/`code`/`category`/`updated_at`/`last_success_at`; states `ok`,
  `idle`, `rate_limited`, `temporarily_unavailable`, `key_rejected`, `no_key`,
  `disabled`, `unavailable`) so provider rate limits/temporary outages/key
  rejection are distinguishable from local configuration; transient errors
  never mutate saved settings.
- Internal: station runtimes receive public effective `enrichment` config in
  the existing effective-settings push and resolve raw keys in memory via
  per-station HMAC-authenticated `POST
  /api/internal/platform/enrichment/credentials`; provider permits come from
  `POST /api/internal/platform/enrichment/permit`. Config epoch changes
  invalidate leases/proposals/results; late responses from a disabled epoch are
  discarded.
- Platform DB additive columns on `stations`: `acoustid_user_key_encrypted`,
  `enrichment_auto_enabled`, `enrichment_audio_enabled`,
  `enrichment_inherit_key`, `enrichment_config_epoch`; global values live in
  `platform_settings` (`enrichment_auto_enabled`,
  `enrichment_audio_recognition_enabled`, `enrichment_inherit_user_key`,
  `enrichment_global_user_key_encrypted`, `enrichment_config_epoch`).
- Station DB schema version is `9` with additive `enrichment_state`,
  `enrichment_jobs`, `enrichment_proposals`, `enrichment_candidates`,
  `enrichment_decisions`, `enrichment_undo` tables; existing tracks rows are
  never mass-updated by migration. Backups keep the station DB tables and
  sanitized backups strip `_platform*` settings (keys/config are re-applied).
