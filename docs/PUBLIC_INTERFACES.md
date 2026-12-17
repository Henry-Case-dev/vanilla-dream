# Public interfaces

This document describes the externally visible HTTP/stream surface, origin and
fallback behavior, authentication boundaries and client limitations for the
2.2.0 multi-station platform. Queue internals are in
[`ARCHITECTURE.md`](ARCHITECTURE.md); platform internals are in
[`PLATFORM.md`](PLATFORM.md); DNS/provider rollout is in [`DNS.md`](DNS.md).

## Entry points and canonical URLs

Caddy is the only public listener and terminates HTTPS with automatic
certificates. Internal services bind to localhost only: the platform gateway on
`127.0.0.1:8100`, station backends on `127.0.0.1:8201+`, and shared Icecast on
`127.0.0.1:8101`. Liquidsoap command sockets are per-station UNIX sockets; they
are never published. Caddy never routes `/api/internal/*` or `/internal/*`
(404).

Both configured public origins —
`https://vanilla-dream.cc.cd` (primary) and
`https://vanilladream.duckdns.org` (reserve) — serve the same canonical
station-scoped paths from the same VPS:

| Path | Backend | Notes |
| --- | --- | --- |
| `/` | static SPA | Common public player; first visible station by registration order |
| `/<slug>/` | static SPA | Station public player; unknown slug renders not-found state |
| `/<slug>/radio.mp3` | gateway → shared Icecast | Exact station mount `/s-<station_id>.mp3`, flush streaming proxy, never HTML |
| `/<slug>/radio.m3u` | gateway | `audio/x-mpegurl` pointing to `/<slug>/radio.mp3` on requested allowed origin |
| `/<slug>/radio.pls` | gateway | `audio/x-scpls` pointing to `/<slug>/radio.mp3` on requested allowed origin |
| `/api/public/stations` | gateway | Visible ready station list in stable order |
| `/api/public/stations/<slug>` and `/api/public/stations/<slug>/{now-playing,history,queue,events,cover/...,playlist-cover/...}` | gateway → station backend | Canonical public API/SSE/covers; queue is read-only |
| `/origins.json` | gateway | Resolved primary/reserve/allowlist bootstrap |
| `/api/auth/*` | gateway | Login/logout/me/change-password |
| `/api/invitations/<token>` | gateway | Public invitation info/accept |
| `/api/password-reset/<token>` | gateway | Public password-reset info/consume |
| `/api/admin/stations` and `/api/admin/stations/<slug>/...` | gateway → station backend | ACL-protected station admin API |
| `/api/platform/...` | gateway | Owner-only platform management API |
| `/admin/*`, `/admin/stations/<slug>/...`, `/admin/settings/{station,admins,platform}`, `/admin/all-stations`, `/invite/<token>`, `/reset/<token>` | static SPA | Admin panel/routes (legacy `/admin/platform/*` and `/admin/admins` redirect); API enforces authentication |
| `/assets/*` | static files | Hashed frontend assets |
| `/api/internal/*`, `/internal/*` | not routed | Loopback + service token only |

**Legacy routes are intentionally not served.** `/radio.mp3`, `/radio.m3u`,
`/radio.pls`, `/api/public/queue`, `/api/public/now-playing`,
`/api/public/history` and other old single-station root paths return 404 (Caddy also rejects any other
`*.mp3|m3u|pls` path and redirects only non-audio plain HTTP requests to HTTPS).
No redirects to a first station, historical aliases or bypass routes exist.
Existing third-party player URLs must be updated once to `/<slug>/...`.

The stream is MP3 CBR stereo 44.1 kHz with a configurable per-station bitrate
(supported 96, 112, 128, 160, 192, 224, 256, 320 kbps; default 128). There is no
per-listener transcoding or HLS. Direct stream, M3U/PLS and public API routes are
also available on plain HTTP for players that require it; other HTTP paths
redirect to HTTPS.

### Slugs, visibility and station list

- `slug` is lowercase Latin letters, digits and hyphens, 1–32 characters, no
  leading/trailing hyphen; reserved service names (`api`, `admin`, `assets`,
  `invite`, `static`, `platform`, etc.) are rejected. It is unique and can be
  changed by a station admin/owner with current `revision`; the old slug stops
  resolving immediately (404) with no redirect or reuse as an alias.
- `GET /api/public/stations` returns only `visible`, `ready` stations (not
  `deleting`, pending or failed) in stable registration order
  (`order_index`, `created_at`, `id`). A hidden
  station is still reachable directly via `GET /api/public/stations/<slug>` and
  its player/stream links; hiding is not a privacy/auth boundary.
- Stopped stations remain listed/visible with their stopped state; they never
  play or fall back to another station. A platform with zero stations returns
  an empty list and the root player shows an honest empty state.
- Public station objects include `id, slug, name, description, genre,
  stream_name, icon, color, visible, status/desired/observed`, runtime fields
  when available, `urls`, `origins` entries with explicit
  `primary`/`reserve`/`role`, plus `primary_url` and `reserve_url`. Generated
  links use the requested allowed origin when `Host` matches
  `VD_PUBLIC_ORIGINS`, otherwise the resolved primary; M3U/PLS use the station's
  `stream_name` or `name` and point only to the same station on the requested
  origin.

## Public read API

All public API responses are JSON unless noted; errors use
`{"detail":{"code":"...","message":"..."}}`. Unknown station slug/sub-path
returns 404 JSON; a station backend that cannot be reached returns 502 JSON
(`station_unavailable`). None of these calls starts a station or changes
playback.

### `GET /api/public/stations/<slug>/now-playing`

Station snapshot for the selected station. Principal fields:

- `station`: `id, slug, name, description, genre, stream_name, icon, color,
  visible`, `status`/`status_label`/`reason`, `desired` (`playing|stopped`),
  `mode`, `effective_source`, `stream_url`, `m3u_url`, `pls_url`, `base_url`,
  `public_origins` (primary plus reserve entries with canonical station URLs),
  `bitrate` when Icecast stats are available.
- `track`: current track id/title/artist/album/genre/year/duration/cover URL,
  `started_at`, `elapsed`, `progress`; `null` when nothing is actually playing.
- `source`: effective playback source block; `next_track` preview and
  `next_schedule_change` when known.
- `listeners`: `available` and `count`; when Icecast statistics cannot be read
  `available=false` and `count=null` instead of fake zeros.
- `stats_available`, `server_time`, `data_generation`, `queue_revision`,
  `history_revision`.

The gateway rewrites station identity, cover URLs (`/<slug>/...` public API
covers) and generated links to the requested allowed origin. Stable state keys
are `off`, `starting`, `on_air`, `no_music`, `reconnecting`, `error`; a stopped
station is never started by a schedule rule or API read.

### `GET /api/public/stations/<slug>/history?limit=N`

Recent playback history of that station (`limit` clamped to 1..100, default
20): `items` with track id/title/artist/album, start/end timestamps, source and
cover URL, plus `data_generation` and `server_time`. History belongs only to
the requested station.

### `GET /api/public/stations/<slug>/queue`

Read-only public projection of the **planned future** queue positions for the
station. It does not include the current track and never refills, rebuilds,
shuffles or mutates the server queue, advances history or consumes QRNG
entropy/quota. Response:

```json
{
  "queue_revision": 42,
  "server_time": "2026-12-15T12:00:00+00:00",
  "stopped": false,
  "items": [
    {"position": 0, "title": "Next track", "artist": "Artist",
     "duration": 183.2, "cover_url": "https://origin/api/public/stations/slug/cover/id"}
  ]
}
```

A stopped station returns `stopped:true` and an empty `items` list. `position`
is the zero-based order in this projection; `duration` may be `null`. The
gateway allows only the exact station-scoped queue path, rewrites cover URLs for
the requested allowed origin, does not expose internal queue fields and sets
`Cache-Control: no-store`. Unknown station/sub-path → 404 JSON;
station-unreachable → 502 JSON. `HEAD` is supported without a body.

### `GET /api/public/stations/<slug>/events`

Server-Sent Events (`text/event-stream`, `Cache-Control: no-cache`,
`X-Accel-Buffering: no`) for that station. Each `data:` frame has the
now-playing snapshot shape with canonical station/origin rewrites; initial
snapshot, change-coalesced updates and periodic fallback snapshots are sent;
comment heartbeat is sent periodically. Stale snapshots are dropped by clients
by data generation/revision/`server_time`. A server revision rollback/restore
is accepted as new state and keeps active HTTP polling/SSE/primary recheck
running; snapshots older than the rollback barrier (including the same
millisecond `server_time` with an older revision) are discarded, and stale
in-flight admin-control responses cannot overwrite the new state. Admin-control
first rollback uses `server_time` from `GET /api/admin/station/state` (with a
revision-ceiling fallback when absent) to raise the same barrier, so delayed
pre-rollback public snapshots are rejected in both public-first and
admin-control-first order. SSE is
same-origin only and is not
part of cross-origin public-read allowlist; the multi-origin fallback player
uses polling across origins instead. The stream terminates when the station is
deleted/unpublished or access is revoked.

### Covers

- `GET /api/public/stations/<slug>/cover/<track_id>` returns the station's
  effective track cover (custom or extracted), `image/jpeg`, cacheable with
  versioned `?v=`; `?source=original` returns the extracted original cover.
- `GET /api/public/stations/<slug>/playlist-cover/<playlist_id>` returns the
  station's custom or automatic playlist cover.

Cover URLs are rewritten to the requested allowed origin by the gateway; covers
of different stations are never shared.

## Authentication, accounts and administration

- Sessions use cookie `vd_session` (`HttpOnly`, `SameSite=Lax`, `Path=/`,
  `Secure` in production, 7-day TTL). `POST /api/auth/login {username,password}`
  → `{ok,user,csrf_token,stations}`; per-client rate limit 5 failures/60 s.
  `POST /api/auth/logout`, `GET /api/auth/me` (session, user, CSRF token, brief
  station list), `POST /api/auth/change-password`
  (`current_password`/`current`, `new_password`/`new`, optional confirmation).
  Every authenticated mutation requires `X-CSRF-Token`; missing/wrong → 403
  `csrf_failed`. Password change invalidates other sessions; password reset
  and account blocking/deletion invalidate all sessions.
- Roles: `owner` (all stations and platform endpoints) and `admin` (assigned
  stations in `station_admins`; optional `can_create` allows station creation
  and grants ACL on the created station). Only the owner can manage accounts/
  invitations/resets, platform defaults/ANU/backups, and delete stations; the
  last active owner cannot be blocked, deleted or demoted (409 `last_owner`).
  Ordinary admins get
  `403 platform_endpoint_forbidden` on legacy global-only station paths
  (`settings/origins*`, `settings/anu*`, `settings/qrng`).
- Invitations: owner creates via `POST /api/platform/invitations` with selected
  stations (`station_ids`) and optional `can_create`, TTL 24/72/168 hours
  (default 72); single-use token stored hashed; responses include copyable page
  URLs `https://<origin>/invite/<token>` and API URLs for both configured
  origins for the same token. Public `GET /api/invitations/<token>` returns
  pending metadata; `POST /api/invitations/<token>` or `.../accept` creates the
  admin account atomically and sets the session cookie. Expired/revoked/used
  tokens return honest 404/410/422; a username conflict leaves the invitation
  usable; concurrent/repeated accept yields 410.
- Owner account management: `GET /api/platform/admins` returns separate active
  `admins` and `blocked_admins`, `invitations`, `owner_count`, `active_count`,
  `blocked_count`; account payloads include `status` (`active|blocked`),
  `active`, `blocked`, `blocked_at`, compatibility `revoked_at`, `can_create`,
  saved stations/`station_ids`, `revision` and `is_last_owner` (never hashes or
  tokens). `POST /api/platform/accounts/{id}/block` keeps role, creation right
  and station assignments but deletes sessions and revokes pending reset links;
  `POST /api/platform/accounts/{id}/unblock` restores login without old sessions
  or reset tokens; `DELETE /api/platform/accounts/{id}` removes credentials,
  sessions, reset tokens, assignments and idempotency keys, revokes pending
  invitations/reset links issued by the account, preserves audit and accepted
  invitation history, frees the username and leaves stations/media/playlists/
  on-air untouched. Mutations require current `revision` (409
  `revision_conflict` with `detail.current`), protect the last active owner and
  reject deletion with 409 `account_busy` while a station creation is pending.
  The panel shows active accounts and a compact collapsed blocked list with
  separate block/unblock/delete actions and confirmations, and removes deleted
  rows without a manual refresh. Blocking/deleting immediately revokes open
  tabs on both origins, silent SSE, upload bodies, export downloads, password
  changes and direct API calls.
- Password reset: owner `POST /api/platform/accounts/{id}/reset-password`
  creates a single-use 1-hour link (`/reset/<token>` page, `/api/password-reset/<token>`
  API endpoints on both origins; blocked account → 409 `account_blocked`).
  Successful reset marks token used, changes password, invalidates all sessions
  and revokes other pending resets.
- Admin panel routes: `/admin` (login or station index), `/admin/stations/<slug>`
  (overview), `.../library`, `.../playlists`, `.../playlists/<id>`,
  `.../schedule`, `.../settings`; `/admin/all-stations` (create if permitted,
  search/list, delete owner-only with confirm-name and preview). Settings is one
  page with horizontal tabs: `/admin/settings/station` (selected station
  settings; redirects to `/admin/stations/<slug>/settings` or shows the
  no-station state/create action), `/admin/settings/admins` (owner: accounts,
  invitations, resets) and `/admin/settings/platform` (owner: defaults, global
  ANU, domains, resources, disk reserve, backups, services); `/admin/settings`
  redirects to the appropriate tab. Ordinary admins see only «Станция»; owner
  tabs keep server-side ACL and the unsaved-changes guard, direct links, refresh
  and browser back/forward. Legacy `/admin/admins` and `/admin/platform/*`
  redirect to `/admin/settings/admins` and `/admin/settings/platform`. The
  sidebar has no «Управление» block or separate «Все станции» item: sections are
  Обзор, Медиатека, Плейлисты, Расписание, Настройки, with the playlist list
  and account block preserved. The station switcher lists accessible stations
  with logos and live statuses, supports search for larger lists, scrolling,
  long names and mobile layout, and includes «Все станции» plus «Создать радио»
  when `can_create` is granted. `/invite/<token>` and `/reset/<token>` are
  public pages. The panel only shows stations returned by
  `GET /api/admin/stations` (owner all, admin assigned, including hidden).
  Station switching is per-tab/session, not global state.
- Station admin JSON: existing station endpoints (tracks/uploads/exports/
  playlists/schedule/queue/station state/history/links/storage/services) are
  available through the gateway catch-all under
  `/api/admin/stations/<slug>/...` with their station JSON shapes; mutations
  require session + CSRF + ACL. `GET .../station/state` includes
  `state_revision`, `applied_revision`, `server_time` and the playback
  operation view (`operation_id`, `phase`, `active_operation`,
  `last_operation`, `sync`). Playback commands (`start/stop/restart/skip`,
  playlist `play/restart`) return `operation_id`, `phase`, `sync` and accept a
  client `operation_id` or `Idempotency-Key` for idempotent replay without
  duplicate side effects. Operation phases are `accepted`, `executing`,
  `preparing_queue` (cold-start socket pending/queue ACK, `application: pending`,
  not an error), `recovering`, `confirmed` (only observed `on_air`
  with a real current track, stopped/off, or confirmed target source/ACK),
  `failed` (proven lifecycle/engine failure with safe `error_id`/
  `correlation_id`) and `unknown` (lost response/timeout/restart, reconciled
  later). A healthy re-selection of the already active source answers
  `status:"already_active"` with its own confirmed no-op operation whose
  `operation_id` matches the request (`outcome:"already_active"`,
  `engine_synced:false`, `application:"already_active"`), never a previous
  operation's phase/error. Operation phase changes increment `state_revision`;
  while `desired=playing` and an operation is `preparing_queue`/`recovering`/
  `unknown`, station state/status/health and public now-playing present a
  non-final state (`starting` with `recovering`/`engine_starting` reason)
  instead of terminal `error` until the operation is `failed`. Config is centralized at
  `GET/PUT /api/admin/stations/<slug>/config` (metadata, visibility, logo,
  slug, nullable bitrate/timezone/transition overrides, ANU mode/key, optimistic
  `revision`); logos via `POST .../logo/random` and draft
  `POST /api/admin/logo/random`; ANU validation via `POST .../anu/check`;
  product lifecycle via `POST .../start|stop|skip` (also aliases
  `.../station/start|stop|skip`). The legacy UI path
  `.../station/start|stop` and operation-aware primary `.../start|stop`
  (`operation_id`, `Idempotency-Key` or `X-Operation-Id`) proxy to the station
  backend `/api/admin/station/start|stop`, preserving body/headers and
  returning `operation_id`, `phase`, `active_operation`, `last_operation`,
  `application`, `engine_synced`, `state/status`, `state_revision`,
  `applied_revision` and `sync`; `GET .../station/state|status`, admin health
  enrichment and `/api/internal/platform/health` preserve the operation view.
  The station backend owns durable `playback_operations` (idempotent replay by
  `operation_id`/`Idempotency-Key`, `already_active` no-op operations) and
  drives the internal engine lifecycle endpoint → privileged worker; platform
  `desired_state`/`observed_state`/`last_lifecycle_error` synchronize through
  that path. The gateway enforces session/CSRF/ACL/freshness, maintenance 409
  `maintenance_active` for `start` before push/proxy, and pushes effective
  settings before `start` outside the per-station lock. When that pre-apply
  push fails, a successful `start` performs a bounded post-start retry of the
  saved effective settings (`attempts=8`, `0.4 s` delay) before the operation
  response is returned; a failed `start` does not. For an already-playing
  station with pending bitrate `restart_required`, the correlated `start`
  operation performs one engine restart of only that station and clears the
  pending flag only after a successful restart (a stopped station still does
  a normal start). Product `stop` also
  converges station backend desired state/current playback/queue and deferred
  purge; when the station backend is unreachable, `stop` falls back to the
  worker stop + internal finalizer (`/api/internal/station/stopped`,
  compatibility alias `/api/internal/platform/station-stop`) and reports
  `station_state_sync`/`station_state_synced` honestly, while unreachable
  `start` returns 502 `station_unavailable` and reachable backend errors are
  relayed unchanged. Non-operation primary `.../start|stop` retains the worker
  lifecycle + finalizer response (`ok/action/correlation_id/station/runtime/
  station_state_sync`). Engine/service `start|stop|restart` and platform
  recovery are **owner-only** system operations: legacy owner aliases
  `POST .../restart` and `.../station/restart` remain owner-only, while
  ordinary `admin` (even with station ACL and `can_create`) receives 403.
  Pending switch cancellation is `POST .../station/pending-source/cancel` on
  the station backend, proxied by the gateway with session/CSRF/ACL; body
  `{expected_revision?, playlist_id?}`, returns `cancelled`, current
  application `state`, `engine_synced`, `application`; missing pending is
  `{cancelled:false, state}` and stale revision/target is 409 `stale_state`
  with the current `state`. Station state/status and station/admin/public
  payloads expose durable `maintenance` + `maintenance_state`
  (`maintenance`/`normal`), `maintenance_since`/`maintenance_reason`; during
  maintenance public/admin status is `off` (`reason: maintenance`) while
  desired intent is preserved. Product start/resume paths during maintenance —
  `POST .../start`, `.../station/start`, `.../playlists/{id}/play`,
  `.../playlists/{id}/restart` and proxied aliases — return 409
  `maintenance_active` before proxying or mutating the station DB/queue;
  product `stop` remains allowed. Failed station-side engine starts roll back
  `desired_state`/lifecycle flags to the previous intent. Storage status via
  `GET .../storage/disk` (shared ledger aggregates only, including
  `system_reserve_bytes`); owner-only `GET .../delete-preview` and
  `DELETE ...` (`confirm_name`, optional `station_id`/`revision`).
  Config/subscription pushes report `runtime_apply` (`applied:false` with
  `error`/`restart_required`) instead of implying that an unreachable station
  applied the change. `POST .../config/apply` (session + CSRF + station ACL;
  body optional) re-pushes the already-saved effective settings to that station
  without editing config values. It returns
  `{ok, runtime_apply, restarted, station, error_id?}` and is available to an
  assigned ordinary admin; a playing station whose effective bitrate requires
  an engine restart gets a bounded product restart of only that station
  (`restarted:true`), while a stopped station only receives settings and never
  starts broadcast. Unreachable/failed pushes return HTTP 200 with `ok:false`,
  `runtime_apply.applied:false` and the error code so the UI can retry; failed
  restarts report `restart_failed` with `error_id`. Maintenance returns 409
  `maintenance_active` when engine action is required. Owner
  `POST /api/platform/effective-settings/apply` (owner + CSRF; body optional)
  re-pushes current effective defaults/overrides/ANU to all ready non-deleting
  stations without changing values or keys and without restarting broadcasts,
  returning `{ok, apply_results, applied_stations, failed, failed_count,
  restart_required, restart_stations}`. Full request/response contracts are in
  [`PLATFORM.md`](PLATFORM.md).
- Deletion response fields (station admin):
  `DELETE .../tracks/{id}` keeps `deleted/pending/playlists_count/mode/current/
  skipped` and adds `pending_reason` (human-readable Russian reason or `null`),
  `pending_reason_code`, `file_removed` (physical file confirmed absent) and
  `shared_file`; `deleted` is true only when the record is gone.
  `POST .../tracks/bulk-delete` keeps `marked/deleted/purged/pending/not_found/
  current/mode/skipped` and adds `pending_reasons` (`{track_id: reason}`) and
  `file_removed` (`{track_id: bool}`). Track listings expose
  `library.pending_delete_count`/`pending_delete_bytes`; playlist payloads add
  `pending_delete_bytes`; `GET .../storage` adds `pending_delete_count`/
  `pending_delete_bytes`. Station delete preview returns `tracks`/
  `active_tracks`, `pending_delete_tracks`, `pending_delete_bytes`,
  `music_bytes`, `cover_bytes`, `db_bytes`, `total_bytes`/`bytes`,
  `backup_bytes`, `backup_files`, `total_with_backups_bytes` (nullable on read
  error) and tombstone fields `deleting`, `delete_status`, `deleting_error_id`,
  `can_retry`; DELETE result adds `backups_preserved`, `backup_files`,
  `backup_bytes`, `station_dir_removed`.
- Platform owner API: `/api/platform/defaults`, `/api/platform/anu` (+
  `/check`), `/api/platform/domains` (+ `/check`, separated DNS/HTTPS/
  certificate/page/API/broadcast states sharing `domains.collect` with the
  periodic `python -B -m app.platform.dns_monitor` service; no legacy routes;
  zero/stopped/faulty stations keep the domain available; primary change
  requires a fresh confirmed check; the owner broadcast summary counts all
  ready non-deleting stations including `visible=0`, while the public catalog
  still returns only visible stations, and separates declared runtime status
  from a lightweight stream probe `stream_ok`/`stream_status` plus
  `streams`/`stations` details), `/api/platform/resources`,
  `/api/platform/disk` and `PUT /api/platform/disk/reserve` (alias
  `PUT /api/platform/settings/disk`, persisted owner `disk_reserve_bytes`
  default 3 GiB, minimum `min_reserve_bytes = 512 MiB`, CSRF, audited;
  below-minimum values return 422 with `min_reserve_bytes` and current
  `reserve_bytes`; legacy stored below-minimum values apply fail-safe as the
  minimum without rewriting storage; freeing disk space is never blocked),
  `/api/platform/services` (extends the existing `services`/`stations`/
  `station_count` with per-station maintenance fields, top-level `maintenance`
  summary and latest `platform_operation`), owner technical station services
  `POST /api/platform/stations/{station_id}/services/{start|stop|restart}`
  (owner + CSRF, fixed worker allowlist, durable maintenance for `stop`,
  preserves desired state; returns `{ok, operation_id, correlation_id, action,
  station_id, maintenance, maintenance_state, station, services, runtime?}`;
  failures are sanitized 502/404/409 with `error_id`), global radio recovery
  `POST /api/platform/services/radio/restart` (owner + CSRF; 202 with
  `{operation_id, scope:"all_radio", status:"queued", affected_stations}` before
  any destructive step; duplicate active request returns the existing operation
  with `reused:true`), operational status
  `GET /api/platform/services/operations/{operation_id}` (owner; durable
  `queued|running|completed|failed`, `started_at`, `finished_at`,
  `current_step`, `error_id`, `error`, `stations`; a queued/running operation
  without a status file is idempotently re-queued with the same id after the
  grace interval and ultimately fails with a sanitized `error_id` if attempts
  are exhausted; a running/queued status file with a stale heartbeat/mtime
  past the safe timeout is marked `failed` with
  `error_id`/`platform_recovery_status_timeout` so a new recovery request is
  not blocked forever), `/api/platform/backups/
  policy|estimate|...` (`DELETE` of an active backup returns 202 `cancelling`;
  restore returns 200 with `runtime`/`effective_settings_push`; defaults/ANU/
  primary report per-station `apply_results`), `/api/platform/admins`,
  `/api/platform/invitations`, `/api/platform/accounts/...`. Stored secrets
  (ANU keys, Icecast/admin credentials, session/invite tokens) are never
  returned by admin/public responses.
- Station programming mutations (`PUT .../station/mode`, `POST/DELETE
  .../station/override`, `POST/PATCH/DELETE .../schedule`, `PUT .../rotation`,
  `POST .../playlists/{id}/play|restart` and playlist mutations/delete) require
  the current `state_revision` in the JSON body (for `DELETE` endpoints too)
  and return the factual sync outcome `engine_synced`, `application` (`saved`
  for stopped/intent-only, `applied` for a confirmed engine ACK, `pending`
  while an active playback operation is `preparing_queue`/`recovering` or when
  saved without a recorded sync error, `error` with sanitized
  `error:"engine_sync_failed"` and `engine_synced:false` when the engine sync
  failed terminally or with no active playback operation), `state_revision` and
  `applied_revision`; `PUT .../settings` also
  returns those sync/revision fields. `GET .../schedule` and `GET .../rotation`
  expose top-level `state_revision`/`applied_revision` (rotation also nests
  them in `rotation`) so the UI can send the real revision. Missing/null
  `state_revision` returns 422 `state_revision_required`; invalid types return
  422 `invalid_revision`; any mismatch with the current revision is rejected
  with 409 `stale_state` and `detail.state`/`detail.state_revision` (schedule
  and rotation also include `detail.current`) before any side effect. HTTP
  200/201 for a pending or error application does not claim the engine
  confirmed it.
- `/api/internal/engine/track-start`, `/api/internal/engine/status`,
  `/api/internal/health`, `/api/internal/station/effective-settings`,
  `/api/internal/platform/health` (top-level `operation_id`, `phase`,
  `active_operation`, `last_operation`, `state_revision`, `applied_revision`
  plus the full status in `detail`), `/api/internal/station/stopped` (and
  compatibility aliases `/api/internal/platform/station-stopped`,
  `/api/internal/platform/station-stop`; platform-token local finalizer for
  product stop; clears desired state/current playback/queue and runs deferred
  purge), `/internal/platform/qrng/bytes`,
  `/internal/platform/disk/{reserve,release,status,reset}` (aliases under
  `/api/internal/platform/...`) and `/internal/platform/engine/lifecycle`
  (alias `/api/internal/platform/engine/lifecycle`) are loopback/service-token
  endpoints for engine and gateway integration, not public APIs. Platform
  endpoints require the per-station derived `X-VD-Platform-Token` and matching
  `station_id`/`X-VD-Station-Id`; engine lifecycle accepts only
  `start_engine|stop_engine|restart_engine` for a ready, non-deleting station
  and delegates to the root provisioning worker (mutation lock; worker guard
  `desired_state=playing`, not stopping; `start_engine`/`restart_engine` are
  rejected with 409 `maintenance_active` during platform maintenance),
  returning `error_id`/`correlation_id` on failure without raw stderr. A
  per-station token is never an owner credential and cannot call any
  `/api/platform/*` owner route or global recovery. Disk status returns aggregate totals without
  foreign station names/paths and 503 on probe failure (never fake zeros);
  disk reset removes only that station's stale `kind='station'` claims.
  Station callbacks reject non-localhost/forwarded requests and client-supplied
  identity headers.

## Origin policy and web player fallback

`VD_PUBLIC_ORIGINS` is the authoritative allowlist of HTTPS origins.
`VD_PUBLIC_BASE_URL` is only a legacy deployment seed/fallback: it is not the
primary authority when a validated persisted `public_primary_url` preference
exists inside the allowlist. Domain roles come from the single platform
resolver; production uses `https://vanilla-dream.cc.cd` as primary and
`https://vanilladream.duckdns.org` as reserve, never list order, request Host,
health checks or the current audio/data origin. `GET /origins.json` exposes the
resolved `primary`/`reserve`/`allowlist` and per-origin roles; only the owner can
change the primary within the allowlist via
`PUT/POST /api/platform/domains/primary`; promotion requires a fresh confirmed
check of DNS, HTTPS/certificate, page and API. Every request Host must match one of
those origins (loopback dev hosts allowed only from local peers); unknown hosts
receive 421 `untrusted_host`.

- Cross-origin public GET reads (station catalog/now-playing/history/queue/
  covers/M3U/PLS) are allowed between configured origins only without cookies,
  authorization or CSRF headers; others receive 403 `untrusted_origin`. They
  carry `Vary: Origin` and an `Access-Control-Allow-Origin` matching the allowed
  origin. SSE, auth and admin APIs are same-origin only.
- The premium React public player uses the full-screen artwork/hero, swipeable
  station deck and collapsed/half/full bottom sheet (Links, Queue, History,
  About); the Queue tab loads the read-only station-scoped queue endpoint using
  the same origin-fallback rules as metadata/history. A technical engine fault
  shows the calm «Эфир временно недоступен» state with the station identity and
  links preserved instead of exposing technical headers; intentionally stopped
  or empty stations keep their own states. The player keeps one
  selected slug from the URL/tab and uses a
  single-flight polling loop across ordered origin candidates (last working
  origin, page origin, other configured origins), with an independent 3.5 s
  timeout per attempt and no cancellation by periodic polls/visibility changes.
  Metadata, current track, cover, progress, station state, listeners, links and
  history move to the metadata origin together for the same station; stale
  snapshots are rejected by station slug, data generation, revision and
  `serverTime`. Domain roles come only from server `origins.json`/station
  `publicOrigins`/`originRoles` payloads, never list order, request Host or the
  current connection. Metadata origin, confirmed audio origin and preferred
  last working origin are separate state: neither the top reserve banner nor
  the «Подключено через резервный адрес» phrase in Links is rendered; Links
  keeps primary/reserve groups with current-connection markers, and About
  shows the factual metadata and audio origins with their server roles. While
  metadata is served from reserve, the player lightly
  rechecks primary (5/10/20/30 s backoff and `online`) and returns metadata,
  queue and history to primary without interrupting an active audio stream. If
  all origins are unavailable the player shows an honest error with
  backoff/retry and never displays (or plays) another station's state.
  In admin views, lifecycle failures expose compact `error_id`/`correlation_id`
  and sanitized short reasons for support while the public surface stays
  human-readable and never leaks internal operation identifiers; raw
  exceptions, stderr, paths and secrets are never returned.
- Audio uses one `<audio>` element per tab with the preferred origin's
  `/<slug>/radio.mp3` and configured alternatives for that same station; the
  controller keeps volume/listening intent in localStorage. A working audio
  stream is not interrupted when metadata fails over or recovers; the page does
  not reload. Local pause/volume never controls server broadcast.
- Admin API calls always go to the current page origin and require the session
  cookie and CSRF token; public cross-origin reads omit credentials.

## Compatibility and boundaries

- Compatible clients include VLC, browser players, mobile radio players and
  World Radio for Minecraft; each needs the station-scoped
  `/<slug>/radio.mp3`, `/<slug>/radio.m3u` or `/<slug>/radio.pls` URL. There is
  no automatic translation of old root URLs.
- The public API is read-only: there is no public upload, station control,
  registration or listener account. Owner/admin access is required for all
  management.
- Listener counts depend on shared Icecast `status-json.xsl` scoped to the
  exact station mount; unavailable stats are reported honestly. A present mount
  alone is not proof of audible sound.
- No SLA or high-availability claim is made. Both domains resolve to one VPS;
  DNS providers and reserve origins are external dependencies with their own
  availability and propagation delays, and third-party players may cache the
  primary address without switching automatically.
