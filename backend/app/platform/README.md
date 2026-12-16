# Platform gateway (`app.platform`)

The multi-station control plane for Vanilla Dream Radio 2.1.4. It owns the
platform SQLite registry (`accounts`, sessions, invitations, password resets,
stations/ACL, defaults/overrides, shared QRNG, backups, resources and routing),
serves the public station API and station-admin proxy, and never runs inside a
station runtime.

Entry point: `uvicorn app.platform_main:app --host 127.0.0.1 --port 8100 --workers 1 --proxy-headers --forwarded-allow-ips 127.0.0.1`.
The station runtime remains `app.main:app` on its own loopback port.

## Environment

Existing radio environment names are reused where possible; `Settings`-like
DNS fields (`VD_DNS_*`) are read by `PlatformSettings` so `app.dns_status`,
`app.dns_probes` and `app.dnshe` are reused without copying credentials.

| Variable | Default | Purpose |
|---|---|---|
| `VD_PLATFORM_DB` | `/var/lib/vanilla-dream-radio/platform.db` | Platform SQLite registry |
| `VD_PLATFORM_SECRET_FILE` | `<platform db dir>/platform.secret` | 0600 secret file used for key encryption and per-station token derivation |
| `VD_PLATFORM_DATA_DIR` (fallback `VD_PLATFORM_STATION_ROOT`) | `/srv/vanilla-dream-radio/stations` | Station directories root (matches `station_provision.py` / `stationctl.sh`) |
| `VD_PLATFORM_BACKUPS_DIR` | `<db dir>/backups` | Backup archives and staging |
| `VD_PUBLIC_BASE_URL` | `https://vanilladream.duckdns.org` | Legacy seed/fallback only; a persisted `public_primary_url` preference wins when valid inside the allowlist |
| `VD_PUBLIC_ORIGINS` | derived by `app.public_origins` | Authoritative deployment allowlist of valid HTTPS origins |
| `VD_PLATFORM_PROVISION_SOCKET` | `""` (production env sets `/run/vanilla-dream-radio/provision.sock`) | Root provisioning worker UNIX socket (newline JSON + HMAC token); absent/unconfigured deployments fall back to `VD_PLATFORM_RUNTIME_COMMAND` |
| `VD_SECURE_COOKIES` | `1` | Session cookie `Secure` flag (set `0` only for isolated local HTTP stands) |
| `VD_PLATFORM_INTERNAL_TOKEN` | empty | Platform master secret material for deployment env; no longer sent to stations (per-station tokens derive from `platform.secret`, see below) |
| `VD_PLATFORM_STATION_PORT_START` | `8201` | First station backend port |
| `VD_PLATFORM_RUNTIME_COMMAND` (fallback `VD_STATIONCTL`) | `/opt/vanilla-dream-radio/current/deploy/stationctl.sh` | Narrow lifecycle helper: `<cmd> start\|stop\|restart <station_id>` |
| `VD_PLATFORM_STATION_HOST` | `127.0.0.1` | Station backend bind host used by gateway |
| `VD_PLATFORM_ICECAST_URL` | `http://127.0.0.1:8101` | Shared Icecast base URL |
| `VD_MIN_FREE_BYTES` | `3221225472` | Disk reserve checked for create/backup/restore |
| `VD_PLATFORM_DISK_RESERVE_BYTES` | `VD_MIN_FREE_BYTES` (3 GiB; minimum 512 MiB) | fallback OS/Adminbot floor used by the shared disk ledger when no persisted owner setting `disk_reserve_bytes` exists; the owner setting applies to every station immediately; values below the 512 MiB minimum are clamped fail-safe |
| `VD_PLATFORM_ANU_API_KEY` / `VD_ANU_API_KEY` | empty | One-time seed for the encrypted global ANU key (stored encrypted on first start; never returned) |
| `VD_ANU_API_URL`, `VD_LFDR_API_URL` | upstream ANU/LfDR URLs | Provider endpoints |
| `VD_PLATFORM_ANU_MONTHLY_QUOTA` (fallback `VD_ANU_MONTHLY_QUOTA`) | `100` | Monthly ANU request budget per key identity |
| `VD_PLATFORM_BACKUP_TICK` | `60` | Backup scheduler tick (seconds) |
| `VD_PLATFORM_OPERATION_STALE_TIMEOUT` | `300` | Seconds without a recovery status heartbeat before a `running`/`queued` status file is treated as abandoned and reconciled to `failed`; the systemd recovery unit has `TimeoutStartSec=240` + `TimeoutStopSec=30` so it is terminated first |
| `VD_PLATFORM_BACKUP_SCHEDULER` | `1` | Enable in-process backup scheduler |
| `VD_PLATFORM_STATION_GROUP` | `vdradio` | Shared group for station dirs/files (2770/0660) |

A per-installation `platform.secret` (0600) in the platform DB directory is
used for authenticated at-rest encryption of stored ANU keys and per-station
HMAC token derivation (same formula as `deploy/station_provision.py`).

## Platform DB schema (idempotent `init_db`, WAL, `user_version = 1`)

- `accounts(id, username, username_lower UNIQUE, password_hash, salt, role owner/admin, can_create, created_at, updated_at, revoked_at, revision)`
- `sessions(id, account_id, token_hash UNIQUE, created_at, expires_at, last_seen)`
- `invitations(id, token_hash UNIQUE, created_by, station_ids JSON, can_create, ttl_hours, created_at, expires_at, accepted_at, accepted_by, revoked_at)`
- `password_reset_tokens(id, token_hash UNIQUE, account_id, created_by, created_at, expires_at, used_at, revoked_at)`
- `stations(id PK, slug UNIQUE, name, description, genre, stream_name, icon, color, visible, order_index, port UNIQUE, data_dir, created_at, updated_at, revision, deleting, deleting_started_at, deleting_error_id, provision_state ready/pending/failed, provision_error_id, provision_started_at, provision_fence, create_account_id, create_idempotency_key, create_request_hash, create_reservation_owner, bitrate_override NULL, timezone_override NULL, transition_override NULL, anu_mode inherit/own, anu_key_encrypted, anu_key_digest, desired_state, observed_state, last_lifecycle_error, maintenance INTEGER DEFAULT 0, maintenance_since, maintenance_reason)`
- `station_admins(account_id, station_id, granted_at)`
- `slug_history(slug PK, station_id, first_used_at, last_used_at, released_at, previous_station_id, previous_last_used_at, previous_released_at)` — every slug ever assigned; auto slug generation never reuses history, explicit free assignment is allowed, and a failed new station rollback restores the prior owner/release state instead of deleting history
- `station_anu_state(station_id PK FK, last_used_source, last_used_at)` — per-station last source of music-shuffle byte requests (logo picks do not update it)
- `disk_reservations(owner_id PK, station_id, kind station/backup/restore/create, reserved_bytes, created_at, updated_at)` — persistent shared disk reservation ledger; station claims survive gateway restart, orphaned gateway-owned claims (`backup`/`restore`/`create`) are cleaned at startup
- `platform_settings(key, value, updated_at)` — `default_bitrate`,
  `default_schedule_timezone`, `default_transition`, `backup_policy`,
  `backup_next_run_at`, `backup_last_auto_run_at`, encrypted global ANU key,
  `anu_generation`, `defaults_revision`, persisted owner `disk_reserve_bytes`,
  CSRF pepper
- `backups(id, station_id, type settings_data/full, trigger_type manual/auto, state, cancel_requested, file_name, size_bytes, estimate_bytes, created_by, created_at, started_at, finished_at, error, restored_at, verified)`
- `quota_ledger(key_digest, month, used, updated_at, PRIMARY KEY(key_digest, month))`
- `idempotency_keys(scope, idempotency_key, account_id, request_hash, status_code, response_json, created_at, expires_at)`
- `platform_operations(id PK, scope all_radio/station, action, station_id, status queued/running/completed/failed, started_at, finished_at, current_step, error_id, error, affected_stations JSON, result_stations JSON, created_by, created_at, updated_at, dispatch_attempts INTEGER DEFAULT 0, last_dispatch_at)` — durable owner service/global recovery operation records (status JSON under `<db dir>/operations/` reconciled by the gateway; missing status files for global recovery are re-queued idempotently after a grace interval with that same operation id, bounded by `dispatch_attempts`, and fail with a sanitized `error_id` when exhausted)
- `audit_log(id, at, actor_id, action, station_id, details)`

Passwords use `app.auth.hash_password/verify_password` (scrypt). Session,
invitation and reset tokens are stored only as SHA-256 hashes. Audit rows never
contain tokens, passwords or ANU keys.

## Authentication, cookies and CSRF

- Cookie: `vd_session`, `HttpOnly`, `SameSite=Lax`, `Path=/`, `Secure` when
  `VD_SECURE_COOKIES=1`, 7-day TTL.
- CSRF: header `X-CSRF-Token`; token returned by login/me/accept/change-password
  as HMAC(pepper, sha256(session token)). Required on every authenticated
  mutation (including proxied station mutations and all owner mutations).
- `POST /api/auth/login {username,password}` → `{ok,user,csrf_token,stations}`;
  per-IP 5 failures/60 s rate limit → 429.
- `POST /api/auth/logout`, `GET /api/auth/me`, `POST /api/auth/change-password`
  (`current_password`/`current`, `new_password`/`new`, optional confirm).
  Password change/reset and account block/delete delete all old sessions.
- Roles: `owner` (all stations + platform endpoints) and `admin` (only
  `station_admins` assignments; `can_create` adds station creation and automatic
  ACL on created stations). Last active owner cannot be demoted, blocked or
  deleted.
- Owner accounts: `GET /api/platform/admins` returns active `admins`,
  `blocked_admins`, `invitations`, `owner_count` (active owners),
  `active_count`, `blocked_count` and account payloads with
  `status: active|blocked`, `blocked`, `blocked_at`, `revoked_at` compatibility
  alias, `can_create`, saved `station_ids`/`stations`, `revision` and
  `is_last_owner` (no hashes/tokens).
  `PATCH /api/platform/accounts/{id}` updates access (blocked accounts return
  409 `account_blocked`), `POST /api/platform/accounts/{id}/block` keeps
  role/can_create/station assignments while deleting sessions and revoking
  pending reset tokens (idempotent when already blocked),
  `POST /api/platform/accounts/{id}/unblock` restores login without restoring
  old sessions/reset tokens, `DELETE /api/platform/accounts/{id}` hard-deletes
  credentials, sessions, reset tokens, assignments, idempotency keys and
  account links while preserving technical audit/invitation history, freeing
  the username and leaving stations/media/on-air untouched, and
  `POST /api/platform/accounts/{id}/reset-password` issues a reset link
  (blocked → 409 `account_blocked`). All mutations require current `revision`
  (stale → 409 `revision_conflict` with `detail.current`); deleting an account
  with an in-flight station creation returns 409 `account_busy`.
  Legacy `accounts.revoked_at` rows are treated as blocked accounts; idempotent
  startup/migration cleanup removes leftover sessions/reset tokens without
  deleting the account or inventing lost assignments.

## Invitations and password reset

- Owner `POST /api/platform/invitations {station_ids?, can_create?, ttl_hours?}`
  (TTL 24/72/168, default 72; empty stations allowed only with `can_create`),
  `GET/DELETE /api/platform/invitations[/{id}]` (DELETE = revoke pending).
  Creation/reset responses return `token`, `url`, `primary_url`, `reserve_url`,
  `expires_at` and `links {token, primary, reserve, primary_url, reserve_url,
  api_url, primary_link, reserve_link, all}` for the **same token** on both
  configured origins (`primary`/`reserve` are copyable page URLs; `all` keeps
  per-origin page/API entries).
- Public `GET /api/invitations/{token}` (pending metadata) and
  `POST /api/invitations/{token}[/accept] {username,password,password_confirm?}`.
  Token consumption and account creation are one `BEGIN IMMEDIATE` transaction:
  username conflict/validation failure leaves the invitation usable; concurrent
  or repeated accept yields 410. Successful accept creates an admin account,
  grants assigned station ACL and sets the session cookie.
- Owner `POST /api/platform/accounts/{id}/reset-password` creates a single-use
  1-hour token; `GET/POST /api/password-reset/{token}`; successful reset marks
  used, changes the password, invalidates all sessions and revokes other
  pending reset tokens. Copyable page URLs use `/invite/<token>` and
  `/reset/<token>` (API endpoints are `/api/invitations/<token>` and
  `/api/password-reset/<token>`).

## Public endpoints

- `GET /origins.json` → resolved platform origin-role bootstrap
  `{primary, primary_url, primary_id, reserve, reserve_url, reserves, allowlist,
  origins}` with explicit `primary`/`reserve`/`role` fields. `VD_PUBLIC_ORIGINS`
  is the authoritative allowlist; `VD_PUBLIC_BASE_URL` is only a seed/fallback
  while no persisted `public_primary_url` exists; production resolves
  cc.cd as primary and DuckDNS as reserve. Owner-only
  `PUT/POST /api/platform/domains/primary {primary_url}` changes the persisted
  preference inside the allowlist.
- `GET /api/public/stations` → `{stations:[...]}` visible + `ready` only,
  stable order (`order_index, created_at, id`); hidden, pending and failed
  stations are omitted.
- `GET /api/public/stations/{slug}` → public station object (hidden direct link
  allowed; unknown slug 404). Includes `id, slug, name, description, genre,
  stream_name, icon, color, urls, origins, primary_url, reserve_url,
  request_origin`; `urls` uses the requested allowed origin when `Host` is one
  of the `VD_PUBLIC_ORIGINS` allowlist, otherwise the persisted primary.
  `origins` is always primary-first with explicit `primary`/`reserve`/`role`
  fields from the single platform resolver (`app.platform.origins`). Domain
  roles never depend on list order, request Host or health checks. Startup
  backfills a missing `platform_settings.public_primary_url` from the
  validated station database `settings.public_base_url`, then the deployment
  seed; `migrate_v2.py` stores the old database's validated effective value.
  Owner-only `PUT/POST /api/platform/domains/primary {primary_url}` validates
  against the allowlist, persists atomically and pushes effective settings to
  every ready station.
- `GET /api/public/stations/{slug}/now-playing|history|queue|events|cover/{id}|playlist-cover/{id}`
  proxies to the station backend `/api/public/...`. Only these exact
  SAFE-ID paths (`now-playing`, `history`, `queue`, `events`,
  `cover/<[A-Za-z0-9_-]+>`, `playlist-cover/<[A-Za-z0-9_-]+>`) are accepted;
  raw path validation rejects
  `%`, backslash, NUL, empty, `.`/`..` segments before any upstream request
  (encoded traversal such as `cover/%2e%2e/%2e%2e/api/admin/...` → 404, never
  reaches the station admin API). JSON payloads have
  station identity/URLs and cover URLs rewritten to canonical station-scoped
  routes on the requested origin; SSE `data:` snapshots are rewritten line by
  line. Unknown station/sub-path → 404 JSON; station unreachable → 502 JSON.
  `GET /api/public/stations/{slug}/queue` is a read-only projection of planned
  future positions (`queue_revision`, `server_time`, `stopped`,
  `items[{position,title,artist,duration,cover_url}]`), excludes the current
  track, never mutates/refills/shuffles the queue or consumes QRNG, returns
  empty items with `stopped:true` for a stopped station, rewrites covers for
  the requested allowed origin and sets `Cache-Control: no-store`.
- `GET /{slug}/radio.m3u|radio.pls`: canonical `{origin}/{slug}/radio.mp3`
  inside, using the requested allowed origin and station `stream_name` (or
  name). Content types `audio/x-mpegurl`, `audio/x-scpls`.
- `GET|HEAD /{slug}/radio.mp3`: streams the shared Icecast mount
  `/s-<station_id>.mp3` (streaming response, `Accept-Encoding: identity`,
  upstream `icy-*` headers preserved). UTF-8 `icy-name`/`icy-description`/
  `icy-genre` values are sanitized (CR/LF/NUL/control stripped) and mapped 1:1
  through latin-1 framing so the original UTF-8 bytes reach the client;
  `Icy-MetaData` is forwarded only when the client requested it; HEAD closes
  upstream without a body and client disconnect/cancellation closes the
  upstream stream. Never buffers the stream and never redirects audio to HTML.
  Missing mount → JSON 404/503.
- Legacy single-station root routes (`/radio.mp3`, `/radio.m3u`, `/radio.pls`,
  `/api/public/now-playing`, `/api/public/history`) are not registered (404).

## Station admin endpoints

`GET /api/admin/stations` lists owner=all / admin=assigned, including hidden.
`POST /api/admin/stations` requires owner or `can_create` (otherwise 403 before
any side effects). Creation is a durable short-transaction lifecycle: reserve
station id/slug/port/ACL/idempotency/pending state+fence and a disk claim in a
short write transaction; run the runtime worker `provision` (or local layout)
plus `start_backend`, health readiness and effective-settings push *outside*
any SQLite write lock; then publish `ready`/order/idempotency response/audit in
one short transaction. Pending/failed rows never appear in public or admin
catalogs. Failures stop/deprovision/remove only the new station and confirm
compensation before saying cancellations completed; if cleanup fails the row
stays `failed` with `provision_error_id` (hidden, repairable) and is safely
retried on the next request/startup recovery. Responses carry compact
`error_id`/`correlation_id`; technical worker/stderr detail stays in sanitized
logs and never reaches the admin. Repeated same idempotency key waits for an
in-flight creation and returns the stored 201 only after readiness; parallel
different creations do not block the gateway. In production the narrow root
worker is called over `VD_PLATFORM_PROVISION_SOCKET` with
`HMAC-SHA256(platform.secret[:32], b"provision-worker")` and fixed actions
(`provision|deprovision|start|stop|restart|start_backend|stop_backend|
start_engine|stop_engine|restart_engine|fix_ownership|sync_icecast|status`);
`start_engine`/`restart_engine` are additionally guarded by the station DB:
the worker refuses them with `station_stopped` unless `desired_state='playing'`
and `_stopping != '1'` (read-only SQLite with WAL sidecars or immutable mode,
never creating sidecars); `stop_engine` is always allowed. When no socket is
configured (local/unit tests) the command runner is used. Body `name` (required),
optional `slug` (else transliterated unique auto slug), `description`, `genre`,
`stream_name`, `visible` (default `true`), `icon`+`color` (both or neither;
neither uses shared QRNG) and optional `Idempotency-Key` header or
`idempotency_key` field. Creates `st_` + 12 hex id, next free port from
`VD_PLATFORM_STATION_PORT_START`, `stations/<id>/{music,covers,covers/playlists,runtime,exports,logs}`
and `station.json`; reserves a small disk-ledger claim before layout; starts
only the management backend (`start_backend`, never the engine),
`desired_state=stopped`, waits for health, then pushes current effective
settings (defaults/overrides + status-only ANU with opaque key id) before
returning; creator gets ACL; any start/health/effective-push failure stops the
backend, deprovisions/removes directories and restores registry/ACL/slug
history/idempotency rows; repeated same idempotency key+body returns the stored
201 response, different body → 409.

`GET/PUT /api/admin/stations/{slug}/config`:
- `GET` returns `{station, metadata, settings{bitrate,timezone,transition,anu},
  effective, defaults, revision, supported, urls, origins}`. `settings.*`
  contains `override/default/effective/inherited`; `effective.stream_name` is
  `stream_name or name`; `effective.anu` never contains keys.
- `PUT` requires `revision` (missing → 422, stale → 409 with `detail.current`).
  Fields: `name, slug, description, genre, stream_name, visible, icon, color,
  bitrate, timezone|schedule_timezone, transition|default_transition,
  anu_mode, anu_api_key|anu_key` (the response includes both the explicit
  `metadata/settings/effective/defaults` sections and the flat fields the admin
  UI reads from `station`). `null` clears a bitrate/timezone/transition override;
  `slug` changes are validated (`^[a-z0-9]([a-z0-9-]{0,30}[a-z0-9])?$`, reserved
  words rejected, collisions 409) atomically, return `slug_changed`,
  `previous_slug`, `slug_warning`, and old slug immediately stops resolving.
  Save returns `runtime_apply` and increments revision (saving with only the
  current revision returns current config with `no_changes`).
  After commit the gateway pushes effective settings to the station backend.
- `POST /api/admin/stations/{slug}/config/apply` (session + CSRF + fresh
  station ACL, body optional) re-pushes already-saved effective settings to that
  station only and returns `{ok, runtime_apply, restarted, station, error_id?}`.
  A playing station whose bitrate requires restart receives a bounded product
  restart of only that station through the lifecycle lock/worker (`restarted:
  true`); a stopped station is never started. Maintenance blocks engine action
  with 409 `maintenance_active`; unreachable/failed pushes return 200
  `ok:false`/`runtime_apply.applied:false`, restart failures return
  `restart_failed` with `error_id`/`correlation_id`.
- Defaults: `GET/PUT /api/platform/defaults` (owner). PUT updates only stations
  whose effective value changed via inheritance, returns `affected_stations`,
  `restart_required`/`restart_stations` (when bitrate changed and station
  backend reports restart), and `apply_results`. Works with zero stations.
- Retry apply: `POST /api/platform/effective-settings/apply` (owner + CSRF,
  body optional) re-pushes current effective defaults/overrides/ANU to all
  ready non-deleting stations without changing values/keys or restarting
  broadcasts; returns `{ok, apply_results, applied_stations, failed,
  failed_count, restart_required, restart_stations}`.
- Logos: `POST /api/admin/logo/random` (owner or `can_create`) and
  `POST /api/admin/stations/{slug}/logo/random` (station ACL) choose from the
  54-icon × 10-color allowlist (`constants.py`), excluding existing station
  combinations while available, and return only `{icon,color}`. They never
  mutate station data (draft only), never touch music RNG/shuffle state, and
  support `Idempotency-Key` replay/coalescing.
- ANU: `POST /api/admin/stations/{slug}/anu/check` (`{api_key?}`; validates the
  candidate or the effective key without saving). Global:
  `GET/PUT/DELETE /api/platform/anu`, `POST /api/platform/anu/check` (owner).
  Keys are validated with a provider request before saving; a rejected key
  leaves the previous configuration untouched; keys are stored encrypted and
  never returned; switching `anu_mode=inherit` removes only the local override
  and keeps spent quota ledger entries. Changing or deleting the global ANU key
  increments `anu_generation`, invalidates buffered bytes for old/new key
  identities, pushes new effective settings (status-only `anu` with new
  `key_digest`/`generation`) to every inheriting station (`anu_mode != 'own'`)
  and leaves station-local ANU overrides untouched; response lists
  `affected_stations` and `apply_results`. `status/config/effective/
  runtime_effective_payload` expose only an opaque key identifier:
  `key_digest = HMAC-SHA256(platform.secret, "anu-key-id:"+SHA256(key))` hex,
  never the raw provider-key SHA-256; station marker
  `_platform_effective_anu_key` receives only that opaque value. Internal
  `quota_ledger` still keys monthly usage by raw `SHA256(key)` on the platform.
  `effective_settings.anu` reports `last_used_source`/`last_source`/
  `last_used_at` from the per-station `station_anu_state` table
  (music-shuffle bytes only; station/draft logo generation never updates it).
- Station programming mutations require the current `state_revision`; `GET
  /api/admin/schedule` and `GET /api/admin/rotation` return top-level
  `state_revision`/`applied_revision`, missing/null returns 422
  `state_revision_required`, invalid types 422 `invalid_revision`, any mismatch
  409 `stale_state` before side effects. `application` reports `error` with
  sanitized `error:"engine_sync_failed"` when a sync failure is terminal (or
  proven with no active playback operation), `pending` while an active
  playback operation is still `preparing_queue`/`recovering` or without a
  recorded error, `applied` after ACK, `saved` for stopped/intent-only changes.
  Operation phase changes increment `state_revision`, and an active
  `preparing_queue`/`recovering`/`unknown` operation is presented as
  non-final (`starting`) rather than terminal `error` until `failed`.
- Product lifecycle: `/api/admin/stations/{slug}/station/start|stop` (the UI
  path) and operation-aware primary `/start|stop` (`operation_id`,
  `Idempotency-Key` or `X-Operation-Id`) proxy to the station backend
  `/api/admin/station/start|stop`, preserving body and correlation headers and
  returning the station operation fields (`operation_id`, `phase`,
  `active_operation`, `last_operation`, `application`, `engine_synced`,
  `state_revision`). The gateway still enforces session/CSRF/ACL/freshness,
  rejects maintenance `start` with 409 `maintenance_active` before push/proxy,
  and pushes effective settings before `start` outside the lifecycle lock. A
  failed pre-apply push is followed after a successful `start` by a bounded
  post-start settings retry (`attempts=8`, `0.4 s` delay) before the response
  is returned; failed starts never trigger it. An already-playing station with
  pending bitrate `restart_required` runs one correlated `restart_engine` for
  only that station inside `start`, clearing the pending flag only after
  success, while a stopped station still does an ordinary start.
  The station backend records `playback_operations` and calls the gateway
  internal engine lifecycle endpoint → root provisioning worker, which
  synchronizes platform DB `desired_state`/`observed_state`/
  `last_lifecycle_error` (start success → `playing/running`, stop success →
  `stopped/stopped`, failure → sanitized error without fake success). Product
  `stop` performed by the station backend converges desired state/current
  playback/queue and deferred purge; if the station backend is unreachable,
  `stop` falls back to the worker stop + local
  `/api/internal/platform/station-stop` finalizer and reports
  `station_state_sync`/`station_state_synced` honestly, while unreachable
  `start` returns 502 `station_unavailable` and reachable station errors are
  returned unchanged. Non-operation primary `/start|stop` keeps the worker
  lifecycle + finalizer response (`ok/action/correlation_id/station/runtime/
  station_state_sync`). `skip` proxies to the station backend
  `/api/admin/station/skip`. Failure returns 502 with `error_id`/
  `correlation_id` or the station backend's unchanged error. Engine/service restart aliases
  (`.../restart`, `.../station/restart`, station-side
  `/api/admin/station/restart` in platform mode) are owner-only; ordinary
  admins receive 403. Owner technical services live at
  `POST /api/platform/stations/{station_id}/services/{start|stop|restart}`
  (durable maintenance preservation, fixed worker allowlist, revalidated
  owner/station/role), and owner global recovery at
  `POST /api/platform/services/radio/restart` +
  `GET /api/platform/services/operations/{operation_id}` executed by the fixed
  `vanilla-dream-radio-platform-recovery@<op>.service` root oneshot
  (`deploy/platform_recovery.py`, worker action `platform_restart`) with atomic
  status files under `<platform db dir>/operations/` containing
  `updated_at`/`heartbeat_at`; a `running`/`queued` file without a fresh
  heartbeat for `VD_PLATFORM_OPERATION_STALE_TIMEOUT` (default 300 s) is
  failed with a sanitized `error_id`, unblocking a new recovery request while
  the systemd unit timeout guarantees the old oneshot is gone first.
  Station-originated engine mutations use the internal lifecycle endpoint
  (see below) which performs the same worker call/state sync. Station backend
  storage status is proxied at `GET /api/admin/stations/{slug}/storage/disk`
  (station route `/api/admin/storage/disk`) and exposes only shared ledger
  aggregates; a probe failure is 503, never fake zeros.
- Delete: `GET /api/admin/stations/{slug}/delete-preview` and
  `DELETE /api/admin/stations/{slug} {confirm_name}` are owner-only. Preview
  returns `data_bytes`, `file_count`, `active_stream`, `confirm_name`.
  Mismatched confirm name → 422. Deletion marks `deleting=1`, stops the station
  through the root provisioning worker, calls `deprovision` (which removes the
  Icecast mount, rewrites `icecast.xml` and SIGHUPs the active shared Icecast
  without restarting it), removes local directories, and only then deletes the
  registry row/ACL. Cleanup
  failures are never swallowed: the tombstone remains hidden with
  `deleting=1`, `deleting_error_id` and `last_lifecycle_error`, returns
  `delete_incomplete` with `error_id`/`correlation_id`, and is safely retried by
  a repeated owner DELETE or startup recovery; data is not removed before
  cleanup is confirmed. No backup is created automatically.
- Catch-all proxy `ANY /api/admin/stations/{slug}/{rest}` → station backend
  `/api/admin/{rest}` preserving query string, JSON, multipart/streaming
  uploads, file downloads, Range headers and SSE. Every request rechecks
  session+CSRF+station ACL; client `Cookie`, `X-CSRF-Token`, `Authorization` and
  `X-VD-*`/`X-Internal-*` headers are stripped and replaced with
  `X-VD-Platform-Token: <per-station derived HMAC token>`, `X-VD-Account-Id`,
  `X-VD-Account-Role`, `X-VD-Station-Id`, `X-VD-Station-Slug`,
  `X-VD-Public-Origin`. Streaming responses (SSE, downloads, assets) recheck
  account/ACL/station presence at start and every second, terminating when
  access is revoked. Ordinary admins receive 403 `platform_endpoint_forbidden`
  for legacy global-only station paths `settings/origins*`, `settings/anu*`,
  `settings/qrng`; owner requests are proxied. Catch-all raw paths containing
  `%` (any percent-encoded sequence, including double-encoded traversal),
  backslash, NUL/control or empty/dot segments are rejected with 404 before
  Starlette decoding; `safe_relative_rest` applies the same rejection to the
  decoded rest, and blocked/settings checks run on the normalized safe path.
  Any mutating request (`PUT/POST/PATCH/DELETE`) to legacy
  `/api/admin/settings` or its subtree is rejected with 403
  `settings_managed_by_platform` for everyone (no bitrate/timezone/
  public_base_url/desired_state/station_name bypass); the only supported
  default-playlist mutation is gateway
  `PUT /api/admin/stations/{slug}/default-playlist {default_playlist_id}`
  which forwards `{"default_playlist_id": ...}` to the station backend.
  **Frontend contract change:** switch default-playlist saves from
  `PUT /api/admin/stations/{slug}/settings` to this endpoint.

## Admin UI route contract

- Sidebar sections: Обзор, Медиатека, Плейлисты, Расписание, Настройки; no
  separate «Управление» block or «Все станции» item. The playlist list and
  account block remain; the station switcher lists accessible stations with
  logos/statuses, search (large lists), scrolling, long names and mobile
  layout, and hosts «Все станции» plus «Создать радио» when `can_create`.
- Unified settings: `/admin/settings/station` (redirects to
  `/admin/stations/<slug>/settings` or shows the no-station/create state),
  `/admin/settings/admins` (owner), `/admin/settings/platform` (owner), with
  `/admin/settings` redirecting to the appropriate tab; legacy `/admin/admins`
  and `/admin/platform/*` redirect to the matching tab. Owners see all tabs;
  ordinary admins see only «Станция»; server ACL, unsaved guard, direct links,
  refresh and back/forward work.

## Station backend integration (for station runtime Builder / D)

- Every station backend call from the gateway carries a per-station token in
  `X-VD-Platform-Token` = lowercase hex
  `HMAC-SHA256(key=platform.secret[:32], message=station_id UTF-8)` (same
  formula as `deploy/station_provision.py::platform_station_token`; platform
  implementation: `app.platform.crypto.derive_station_token` /
  `station_token_for_settings`, re-exported from `app.platform`). The shared
  master `VD_PLATFORM_INTERNAL_TOKEN` is never sent to a station. Also sent:
  `X-VD-Account-Id`, `X-VD-Account-Role`, `X-VD-Station-Id`,
  `X-VD-Station-Slug`, `X-VD-Public-Origin`. Station auth dependencies should
  accept this token in place of station-local session/CSRF and trust the
  station identity from the registry/path rather than client headers.
- Effective settings are pushed as JSON `POST` to
  `/api/internal/station/effective-settings` (station runtime also exposes
  `/api/internal/platform/effective-settings`; both are accepted by the
  current runtime), sent with `X-VD-Platform-Token` and `X-Internal-Token`.
  Payload includes `station_id, slug, name, description, genre, stream_name
  (effective), stream_name_override, icon, color, visible, bitrate,
  schedule_timezone/timezone, default_transition/transition, public_base_url,
  public_origins, urls, origins, revision`, and a status-only nested `anu`
  object (`mode, configured, has_key, has_own_key, own_configured,
  effective_configured, state, last_error, last_check_at, quota, ...`) with
  **no key material**. The station runtime turns that status into a synthetic
  `__platform__:...` identity and requests bytes from the shared QRNG
  endpoint, which resolves the real own/global key server-side. Station backend
  should apply metadata/ICY config, schedule timezone and bitrate, return
  `{ok:true, applied:true, restart_required:boolean}`; it owns restarting only
  its own engine/backend, never resets active playlist/shuffle/repeat, and never
  touches other stations or shared Icecast. The gateway pushes effective
  settings on creation (before the first start), after config updates, after
  owner default changes (affected inheriting stations), and before
  `start`/`restart` (with a short retry fallback when a backend was just
  started). Legacy station start/stop paths
  `/api/admin/stations/{slug}/station/start|stop` proxy to the station backend
  playback-operation endpoints (with the gateway stop fallback described
  above); `.../station/restart` stays owner-only through the gateway runner
  and `.../station/skip` proxies to the station backend.
- Station runtime expects `GET /api/public/now-playing|history|events` and
  `GET /api/public/cover/{id}`, `playlist-cover/{id}` (old root shapes are
  rewritten by the gateway), and old admin `/api/admin/*` endpoints from the
  existing app. Gateway exposes them only under station-scoped public/admin
  routes.
- Shared QRNG internal endpoint (canonical path):
  ```
  POST /internal/platform/qrng/bytes
  Header: X-VD-Platform-Token: <per-station HMAC token>   (X-Internal-Token header also checked against same value)
  Header: X-VD-Station-Id: st_...                         (optional hint; token always verified)
  Content-Type: application/json
  Body: {"station_id": "st_...", "length": 64}
  ```
  Response JSON: `{"ok":true,"station_id":...,"source":"anu"|"lfdr"|"local",
  "source_label":...,"length":64,"encoding":"base64","bytes":"..."}`.
  With `Accept: application/octet-stream` or `raw=true` the body is raw bytes
  (`Content-Type: application/octet-stream`, header `X-VD-QRNG-Source`).
  Aliases: `POST /api/internal/platform/qrng/bytes` and
  `GET /internal/platform/qrng/bytes?length=&station_id=&raw=1`.
  Missing/wrong service token → 403; unknown station → 404; length 1..65536
  (422 otherwise). ANU → LfDR → SystemRandom is attempted per operation for the
  station's effective key (own key failure never falls back to the global key;
  it goes to LfDR). Bytes are popped from shared per-key buffers and never
  reused; ANU provider calls atomically reserve from the shared
  `quota_ledger` keyed by SHA-256 of the key (same key in global and station
  own scope shares one quota bucket). Validation/logos use the same service
  and ledger but never touch station queue/shuffle state.
- Shared disk reservation ledger endpoint (canonical path):
  ```
  POST /internal/platform/disk/reserve
  POST /internal/platform/disk/release
  Header: X-VD-Platform-Token: <per-station HMAC token>   (X-Internal-Token also checked against same value)
  Header: X-VD-Station-Id: st_...                         (optional; must match body)
  Content-Type: application/json
  Body: {"station_id": "st_...", "bytes": 123456}
  ```
  Aliases: `POST /api/internal/platform/disk/reserve|release`. Authentication
  uses the same exported per-station `derive_station_token`; the body
  `station_id` must match the verified token and the header id (foreign,
  mismatched or shared master token → 403). `bytes` must be a non-negative
  integer (422 otherwise); `bytes=0` checks current availability without
  changing reservations. The gateway keeps one atomic persistent ledger in
  the platform DB table `disk_reservations` (`threading.Lock` + serialized
  SQLite `BEGIN IMMEDIATE` transactions), computing available space as real
  `shutil.disk_usage` free bytes on the relevant path minus the OS/Adminbot
  floor (`VD_PLATFORM_DISK_RESERVE_BYTES`, fallback
  `min_free_bytes`/`VD_MIN_FREE_BYTES`) minus the sum reserved by all owners
  (all stations plus gateway operations). The floor is a persisted platform
  setting `disk_reserve_bytes` (integer bytes, default 3 GiB, minimum
  `MIN_SYSTEM_RESERVE_BYTES = 512 MiB` for OS/SQLite/WAL/logs/Adminbot; no
  upper cap or percentage) editable only by the owner via
  `GET /api/platform/disk` (returns current `reserve_bytes` and
  `min_reserve_bytes`) and `PUT /api/platform/disk/reserve` (alias
  `PUT /api/platform/settings/disk`, CSRF enforced, audited as
  `platform.disk.reserve.update`). Values below the minimum return 422
  `invalid_reserve_bytes` with `min_reserve_bytes`/`reserve_bytes`;
  legacy/hand-edited below-minimum stored values are applied fail-safe as the
  minimum without rewriting the row, and env values below the minimum clamp at
  startup. Freeing operations (deletion/release) are never blocked by the
  minimum. Every ledger operation reads the setting immediately for all
  stations and falls back to `VD_PLATFORM_DISK_RESERVE_BYTES`/
  `VD_MIN_FREE_BYTES` when no setting is stored. A successful reserve increases
  the station/owner claim and returns
  `{ok:true, station_id, owner_id, reserved_bytes, total_reserved_bytes,
  available_bytes, free_bytes, total_bytes, floor_bytes}`. Insufficient space
  returns 507 `detail.code = "insufficient_space"` with no claim change;
  filesystem probe failure returns 507 `disk_reserve_failed`. Release
  decrements the station claim and clamps at zero (never negative), is
  idempotent/repeatable and still returns `ok:true` if the disk probe is
  unavailable. Station claims survive a gateway restart in SQLite; orphaned
  gateway claims for `backup`/`restore`/`create` are cleaned at gateway
  startup. Runtimes reserve before upload/copy/export and release on
  completion or error. The gateway also uses the same ledger for station
  creation (`create` claim before layout, released in `finally`), backup
  creation/worker (`backup` claim held through the worker and released as the
  archive grows/in `finally`), and restore (separate `restore-temp` on
  `backups_dir` and `restore-target` on `data_dir` claims for the
  uncompressed archive size, released in `finally`).

  Aggregate status for station admin disk indicators (per-station token,
  required `station_id`/`X-VD-Station-Id` match; no station names or paths):

  ```
  GET|POST /internal/platform/disk/status
  Headers: X-VD-Platform-Token: <per-station derived token>
           X-VD-Station-Id: st_...
  Response: {"ok": true, "available": true, "total_bytes": ..., "used_bytes": ...,
             "free_bytes": ..., "reserved_bytes": ..., "system_reserve_bytes": ...,
             "available_bytes": ...}
  ```

  Aliases: `/api/internal/platform/disk/status`. A failed disk probe returns
  503 `disk_status_failed` instead of fake zeros. `POST
  /internal/platform/disk/reset` (alias `/api/internal/platform/disk/reset`)
  with the same station identity deletes only that station's `kind='station'`
  reservations; station backends call it on startup in platform mode to drop
  claims orphaned by a crash/restart without touching gateway claims or other
  stations. The station admin endpoint `GET /api/admin/storage/disk` (also
  proxied per station) exposes the same aggregates to ordinary station admins;
  incoming multipart bodies are reserved through the same ledger by the
  station ASGI guard, and written bytes are handed back with `note_written`
  only after the downstream multipart parser/handler consumes each chunk (the
  next `receive` or handler completion), releasing residual claims on
  success/error/cancel/507 with no double accounting; the same accounting
  applies to ingest, staging, replacements, single downloads, ZIP exports and
  backup archives. The upload dialog renders a compact total/used/available/
  reserve meter with segments, pre-upload warning and concrete 507
  reason/available bytes (or an honest unavailable state). There are no
  artificial quotas; deleting music and managing broadcast stay available at
  the reserve limit, and automatic data deletion never happens.

- Engine lifecycle internal endpoint (station backend -> gateway -> root
  provision worker):
  ```
  POST /internal/platform/engine/lifecycle
  POST /api/internal/platform/engine/lifecycle   (alias)
  Header: X-VD-Platform-Token: <per-station HMAC token>
  Header: X-VD-Station-Id: st_...                (optional; must match body)
  Body: {"station_id": "st_...", "action": "start_engine|stop_engine|restart_engine"}
  ```
  Authentication uses the same per-station derived token; the verified row
  must be `provision_state='ready'` and `deleting=0`. Foreign/mismatched
  station ids, the shared master token and unknown/other actions (`start`,
  `stop`, `provision`, `deprovision`, shell or path fields) are rejected with
  403/422 without invoking the runner or leaking details. The gateway calls
  `make_runner(settings, runtime_runner)(action, station_id)` (fixed worker
  vocabulary; worker mutation lock serializes) and synchronizes platform DB
  `desired_state/observed_state/last_lifecycle_error/revision/updated_at`:
  start/restart success -> `playing/running` and cleared error; stop success ->
  `stopped/stopped` and cleared error; start/restart failure with worker code
  `station_stopped` -> `stopped/stopped` with error `station_stopped`;
  `station_state_unavailable` keeps desired/observed and records that error;
  other start/restart failures -> desired `playing`, observed `stopped`,
  sanitized error code; stop failure -> desired unchanged, sanitized error
  code. A shared per-station gateway lock serializes the platform lifecycle
  endpoints and this internal engine endpoint across the worker call and DB
  update, so platform state order matches worker action order. The lock is not
  held during effective-settings HTTP pushes/retries: pre-apply runs before
  acquiring it and the post-start push/retry after releasing it, so a starting
  station backend's lifespan auto-start cannot deadlock with the gateway.
  Success returns
  `{ok:true, station_id, action, correlation_id, desired_state, observed_state,
  revision}`. Worker failures return 502 `detail.code='engine_lifecycle_failed'`
  with a Russian message and `error_id`/`correlation_id`; raw stderr is never
  returned or logged. Caddy blocks both internal paths from public exposure.
  In platform mode the station backend calls this endpoint through
  `RemoteEngineLifecycle` (`VD_PLATFORM_BASE_URL`,
  `VD_PLATFORM_INTERNAL_TOKEN`, `VD_STATION_ID`, ~35 s timeout) for every
  mutating engine path (start/stop/restart/settings/recovery/scheduler) and
  fails closed when the gateway is unconfigured or unavailable — it never
  falls back to local mutating `systemctl`. Read-only `is-active/show` probes
  remain local. Only legacy `VD_PLATFORM_MODE=0`/unit-test wiring uses the
  local runner. Station status/services and API errors expose sanitized
  `last_error_id`/`correlation_id` while `engine_last_error` holds the action
  message, never raw stderr.
- Station runtime is provisioned with the derived per-station
  `VD_PLATFORM_INTERNAL_TOKEN` (`HMAC-SHA256(platform.secret[:32],
  station_id)`), never the shared gateway master; station backends bind only
  loopback; Caddy must never expose `/internal/*` or `/api/internal/*`.
  In platform mode the station backend uses this token for the gateway internal
  engine lifecycle endpoint instead of mutating systemd locally; read-only
  `is-active`/`show` probes remain local and `VD_PLATFORM_MODE=0` keeps the
  legacy local runner for unit tests.
- Each station directory has `app.db`, `music/`, `covers/` (with `playlists/`),
  `runtime/`, `exports/`, `logs/`, and a convenience `station.json`
  (`id, slug, name, port, paths, updated_at`). The gateway allocates immutable
  `id`/`port` and creates dirs/config; the station runtime creates/initializes
  its own `app.db`; unit provisioning/lifecycle is performed by the root
  provisioning worker (or an explicit local runner fallback in tests).

### Deployment permission model (OPS contract)

Station directories under `VD_PLATFORM_DATA_DIR` are owned by the station UID
(`vdradio-<id>`), group `vdradio`, mode `2770` (setgid); station files/units
use group rw (`0660`/UMask `0007`) while the gateway user `vdradio` is in the
shared `vdradio` group with `ReadWritePaths=/srv/vanilla-dream-radio/stations`.
The gateway can therefore create/read/backup/restore station files without
root. After an offline restore, once files and `station.json` are written by
the gateway and before the backend/engine starts, the gateway invokes
`vd-stationctl fix-ownership <station_id>` via the narrow runner
(`runner("fix_ownership", id)`). A failed ownership repair fails the restore
with 502 `restore_ownership_failed`, rolls back the changed files/database
transaction (and removes a newly restored station), and leaves the previous
state intact. Normal station creation/layout writes directories with
`2770`/`0660` group modes best-effort and delegates full ownership to
`vd-stationctl provision`; `station.json` rewrites use mode `0660` so the
station UID can read it via the shared group.

## Backups and resources

- Policy default `{auto_backups:false, type:"settings_data", station_ids:"all",
  interval_hours:24, retention_keep:1}`; the API also exposes UI aliases
  `schedule` (`daily`/`weekly`/`monthly` ↔ 24/168/720 h), `retention`, and
  `station_ids` as the currently selected station ids (`station_ids_mode` says
  whether the stored scope is `all` or `selected`). PUT accepts the echoed
  read-only response keys plus `schedule`/`retention` and maps an all-stations
  selection back to `all`. `GET/PUT /api/platform/backups/policy`
  does not create an archive on enable; auto backups run from the in-process
  scheduler only when enabled and due. `retention_keep` prunes older
  successful **automatic** archives of the same station/type only after a new
  archive is verified; manual archives are never auto-pruned; failed/cancelled
  jobs never remove the previous success and clean their staging directory.
- `GET /api/platform/backups/estimate?station_id=|slug=&type=` returns
  `estimate_bytes/free_bytes/remaining_after_bytes/fits` plus `floor_bytes`,
  `reserved_bytes`, `available_bytes`, `required_bytes`; it probes the real
  `backups_dir` mount and accounts for the configured floor plus all active
  disk-ledger reservations. `POST /api/platform/backups {station_id|slug,
  type}` atomically reserves the estimate in the ledger before returning 202
  (507 `insufficient_disk` when unavailable); the worker holds/releases that
  claim around writing (rechecking before write, failing with
  `insufficient_disk` on ENOSPC/guard failure) and always releases in
  `finally`.
  `GET /api/platform/backups`, `GET .../{id}/download` (streamed chunks,
  `application/gzip`), `DELETE .../{id}` (cancel active / delete finished) and
  `POST .../{id}/restore {confirm:true}` are owner-only.
- Archive format: `.tar.gz` with `manifest.json`, `station.json`, sanitized
  `app.db` (consistent SQLite backup; `PRAGMA secure_delete=ON`, every `_qrng*`
  and `_platform*` settings key — including `_platform_effective_anu_key`/
  mode/applied/slug markers — plus `admin_password_set`, sessions and old
  `admin` rows are deleted, then WAL checkpoint/truncate + `VACUUM` rebuilds
  the database so secrets remain neither in deleted rows nor in free SQLite
  pages), plus `music/**` and `covers/**` for `full` only.
  `settings_data` has no audio/covers; restoring it restores DB/config and
  keeps existing audio/covers, so it cannot recover deleted audio files.
- Restore validates archive paths/types, manifest station/backup/type identity,
  SQLite `PRAGMA integrity_check`, slug collision, disk reserve (two ledger
  claims for temporary extracted + final target size, released in `finally`),
  stops the target station through the root provisioning worker, extracts to an
  isolated temp dir, swaps only that station's DB/files with rollback on
  failure, restores metadata from manifest (keeping current ANU key; restoring
  a deleted station provisions it through the worker with the same id/slug),
  rewrites `station.json`, invokes
  `fix_ownership` **before** starting backend/engine (failure rolls back files
  and DB and deprovisions a newly restored station), keeps a non-playing
  station stopped (only its management backend is started), restarts if it was
  playing, pushes effective settings, and leaves all other stations and
  platform accounts untouched. Corrupt/foreign archives return 422
  `restore_validation_failed` before any mutation.
- `GET /api/platform/resources` returns real `shutil.disk_usage` values,
  `/proc/meminfo` memory, CPU count/load, per-station path-based breakdowns
  (`music/covers/exports/database/runtime/other`), backup archive/temp bytes and
  separate platform DB bytes; disk used/free are filesystem-level and path
  breakdowns are not double-counted. Disk errors return 503
  `disk_check_failed` rather than fake zeros.
- `GET /api/platform/backups/{id}/cancel` (or `DELETE .../{id}` on an active
  job) requests safe cancellation; the worker removes staging and marks
  `cancelled` without touching older successful archives.
- Runtime runner actions: `start|stop|restart`, legacy unit forms
  (`stop_backend`/`start_backend`), and `fix_ownership` →
  `vd-stationctl fix-ownership <station_id>`; only validated `st_<hex>` ids are
  accepted.
- `GET /api/platform/domains` returns the sanitized DNS/topology DTO plus
  configured origins (`requires_station:false`); the periodic
  `python -B -m app.platform.dns_monitor` service and owner `POST
  /api/platform/domains/check` share the same `domains.collect` collector
  (`/` + SPA root and `/api/public/stations` on the pinned IP, plus reused
  topology probes and lightweight per-station probes), never old single-station
  routes. The snapshot separates DNS, HTTPS connection/certificate, page,
  public API and aggregate broadcast state; hidden ready stations are read from
  the platform DB for the owner broadcast summary only (the public catalog
  remains `visible=1`), declared runtime status stays distinct from the
  `/<slug>/radio.mp3` prefix probe (`stream_ok`, `stream_status`, `streams`,
  `stations`), and unchecked streams are never reported as verified; zero
  stations and stopped/faulty stations keep the domain available, while
  page/API errors are distinct from HTTPS/certificate errors.
- `GET /api/platform/services` lists gateway, shared Icecast and per-station
  backend/engine unit states via a read-only injectable inspector, per-station
  `maintenance`/`maintenance_state`, top-level `maintenance` summary and latest
  `platform_operation`; zero stations is a normal state.

## Tests

Focused tests live in `backend/tests/test_platform_*.py` (not part of the
station tests) and use isolated tmp directories, a fake station/icecast ASGI
transport, fake lifecycle runner and deterministic provider stubs — no network
and no production ANU quota:

```bash
cd backend && python -m pytest -q tests/test_platform_*.py
```
