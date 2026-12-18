# Architecture

Companion documents: [README](../README.md) · [Platform](PLATFORM.md) ·
[Development](DEVELOPMENT.md) · [Media library](MEDIA_LIBRARY.md) ·
[Public interfaces](PUBLIC_INTERFACES.md) · [Runbook](RUNBOOK.md) ·
[DNS](DNS.md).

## Platform and station topology

```
Browser / VLC / Minecraft World Radio
        │  HTTPS / HTTP (Caddy is the only public entry point)
        ▼
      Caddy (both configured HTTPS origins, /origins.json)
        │
        ├── /api/*, /origins.json, /<slug>/radio.* ─► Platform gateway 127.0.0.1:8100
        │                                             │  registry, accounts, ACL, CSRF,
        │                                             │  slug routing, proxy, QRNG,
        │                                             │  defaults/overrides, backups
        │                                             │  (vdradio, ProtectSystem=strict,
        │                                             │   NoNewPrivileges=yes, no working sudo)
        │                                             │  HMAC UNIX socket provision.sock
        │                                             ▼
        │                                      Root provisioning worker
        │                                      (vanilla-dream-radio-provision.service,
        │                                       outside gateway mount namespace,
        │                                       fixed allowlist -> root vd-stationctl)
        │                                             ├──► Station A backend 127.0.0.1:8201+
        │                                             ├──► Station B backend 127.0.0.1:8202+
        │                                             └──► Station N backend ...
        │                                                   │  each has own SQLite, music,
        │                                                   │  covers, exports, runtime,
        │                                                   │  Liquidsoap socket/unit
        │                                                   ▼
        │                                             Liquidsoap A/B/N (one per station)
        │                                                   │  MP3 /s-st_<id>.mp3
        │                                                   ▼
        └── static SPA (/, /<slug>/, /admin/*)         Shared Icecast 127.0.0.1:8101
                                                             │
                                                             └──► listeners
```

The gateway (`app.platform_main:app`) is the control plane. It never runs inside
a station runtime and owns the platform SQLite registry
(`/var/lib/vanilla-dream-radio/platform.db`). Each station runs the existing
single-station FastAPI application (`app.main:app`) as an isolated process with
one worker, its own SQLite database, directories, Unix user, systemd template
units and Liquidsoap instance. One codebase, one virtualenv/version and one
React build serve all stations; nothing is copied per station.

The backend owns programming: every station decides its own source, queue,
shuffle/repeat, rotation, schedule and overrides in Python. Liquidsoap only
decodes/encodes prepared requests and reports real track starts via `on_track`.
There is no second shuffle/repeat inside Liquidsoap.

Every station receives the same features and contracts — the migrated first
station is an ordinary station with no `is_original` branch, privilege, ID
hardcoding or automatic fallback target. The platform works with zero stations.

## Components

| Component | Responsibility |
| --- | --- |
| `backend/app/platform/registry.py` | Station creation/slug rules/config inheritance/effective settings/deletion preview and recovery; immutable `st_<hex>` IDs, unique mutable slugs, `order_index` |
| `backend/app/platform/accounts.py`, `security.py`, `crypto.py` | Accounts, scrypt passwords, sessions, CSRF, rate limits, invitations, password resets, ACL guards, encrypted ANU key storage |
| `backend/app/platform/routes_public.py`, `proxy.py`, `urls.py` | Public catalog and station API/SSE/covers proxy, canonical origin-aware URL/JSON/SSE rewriting, stream proxy to exact mount, M3U/PLS |
| `backend/app/platform/routes_admin.py` | Station list/create/config/logo/ANU/lifecycle/delete endpoints and authenticated catch-all proxy with ACL/CSRF/header stripping/stream revocation |
| `backend/app/platform/routes_platform.py`, `routes_auth.py`, `routes_invitations.py` | Platform defaults/global ANU/domains (incl. owner primary selection)/resources/disk reserve/services/backups/admins/invitations; login/logout/me/password; public invite/reset pages API |
| `backend/app/platform/qrng.py` | Shared ANU → LfDR → SystemRandom chain, per-key buffers, atomic quota ledger, unbiased sampling, logo allowlist selection |
| `backend/app/platform/backups.py`, `resources.py`, `services.py`, `domains.py`, `dns_monitor.py` | Backup policy/worker/restore; real disk/RAM/CPU accounting; unit/station service states; zero-station-safe DNS/HTTPS/page/API/broadcast monitor shared by periodic `python -B -m app.platform.dns_monitor` and manual check |
| `backend/app/platform/runtime.py`, `internal.py`, `config.py`, `db.py`, `disk.py`, `origins.py`, `constants.py` | Worker IPC client with HMAC token and CLI fallback, per-station-token QRNG/disk reserve-release-status-reset and engine-lifecycle endpoints, shared disk reservation ledger with persisted owner reserve, domain-role resolver, environment settings, registry schema, allowlists |
| `backend/app/engine_lifecycle.py`, `upload_space.py` | Station-side fail-closed remote engine lifecycle transport (platform mode) and ASGI multipart/staging disk reservation guard; legacy local runner only outside platform mode |
| `backend/app/queue_engine.py` | Per-station source resolution (override → schedule → rotation → default playlist → all library), pass model, repeat modes, manual positions, prepared window, playlist rotation, pass remainder, engine queue file and symlinks |
| `backend/app/randomness.py` | Per-station shuffle chain; in platform mode ANU bytes come from the gateway shared QRNG endpoint (status/effective key handled server-side) and shuffle state stays station-local |
| `backend/app/scheduler.py` | Weekly rules in the station IANA timezone, overnight windows, priorities, expiring overrides |
| `backend/app/station.py`, `icecast.py` | Station desired vs actual state, duration snapshot, engine lifecycle transport (remote per-station HMAC IPC in platform mode; read-only local probes; legacy local runner only outside platform mode), readiness socket/ACK/mount/audio, bounded recovery and diagnostics, listener/bitrate stats strictly for the station's exact mount |
| `backend/app/media.py`, `uploads.py`, `exports.py`, `api_exports.py` | Streaming upload, SHA-256 dedupe, Mutagen tags/covers, concrete version holds, two-phase import, replacement, snapshotted background exports |
| `backend/app/liquidsoap.py`, `radio/liquidsoap.liq` | Engine queue file + `vd_sync` command, full/partial ACK parsing, skip, `on_track` callback; per-station rendered script uses `/s-<station_id>.mp3` |
| `backend/app/api_admin.py`, `api_public.py`, `api_internal.py`, `auth.py`, `public_origins.py` | Station-scoped runtime APIs and internal callbacks; in platform mode accepts the per-station HMAC-derived gateway token and never trusts client headers; legacy server-side routes remain internal/test-compatible |
| `frontend/src/` | One React SPA: premium full-screen public player `/` and `/<slug>/` (artwork/hero, station deck, collapsed/half/full sheet with Links/Queue/History/About), station admin `/admin/stations/<slug>/...` with unified settings tabs `/admin/settings/{station,admins,platform}` (legacy `/admin/platform`, `/admin/admins` redirect), all stations via station switcher/route, invite/reset pages; station-scoped API client, public queue client and origin fallback |
| `deploy/provision_worker.py` | Root provisioning/lifecycle IPC worker outside gateway sandbox: HMAC-authenticated UNIX socket, peer UID check, fixed action allowlist and validated fixed-argv helper invocation |
| `deploy/stationctl.sh`, `station_provision.py`, `icecast_config.py` | Root-owned fixed-argument lifecycle/provisioning helper, per-station directories/users/env/Liquidsoap rendering, per-mount Icecast credentials and SIGHUP rendering |
| `deploy/migrate_v2.py`, `platform_env.py`, `backup_v2.py` | 1.5.1 → 2.0.0 migration/rollback manifest, env key preservation, compact infrastructure DB backup |

## Isolation and data ownership

- **Platform DB** (`platform.db`, WAL, `user_version=1`, `0600`; state
  directory `0750`) stores accounts/sessions/invitations/resets, station
  registry and ACL, defaults/overrides, encrypted ANU keys, quota ledger, backup
  records, idempotency keys and audit log. It never stores tracks or media. See
  [Platform](PLATFORM.md#platform-database).
- **Station data** lives under `/srv/vanilla-dream-radio/stations/<station_id>/`:
  `app.db` (station schema 9), `music/`, `covers/` (+ `playlists/`), `runtime/`,
  `exports/`, `logs/` and `station.json`. Each station has its own temporary
  directories, queue symlink directory/socket, locks, engine generation,
  history and settings. There is no shared music catalog or global audio
  deduplication: identical names and hashes in different stations are separate
  files, and replace/delete/export in one station never changes another.
- **Per-station OS isolation:** each station runs under its own Unix user/group
  `vdradio-<station_id>` (not a member of the gateway group `vdradio`), with
  data directories mode `2770` (setgid, owner station-user, group `vdradio`,
  other=0) and files `0660` (including `app.db`, `app.db-wal` and `app.db-shm`),
  so the gateway group can read/write for owner backups/restore and read-only
  delete previews without granting cross-station runtime access or leaking
  other local accounts. The station backend enforces station `2770`/`0660` in
  `db.enforce_db_permissions` only when `Settings.station_id` is set; platform
  state keeps `0750`/`0600`. Existing station trees are normalized in place by
  update/migration without replacing open DBs or restarting services, and new
  WAL/SHM sidecars inherit group `vdradio`/`0660` via setgid + `UMask=0007`.
  Read-only gateway/root preview, backup, recovery and update reads use the
  shared private SQLite snapshot helper (`backend/app/sqlite_snapshot.py`):
  main DB (+ WAL when present) is copied to a private temp dir after stable
  source-identity checks and only the copy is opened, so source files are never
  opened by SQLite and no foreign `-wal`/`-shm` sidecars are created;
  partial/symlinked/rollback-journal states fail closed.
  `/etc/vanilla-dream-radio/stations/<id>`
  holds the station env and rendered Liquidsoap files; stations cannot write
  the application tree or other stations' directories. systemd units use
  `ProtectSystem=strict`, `NoNewPrivileges=yes`, loopback binds and only the
  station's own directory in `ReadWritePaths` (plus its two metadata `.liq`
  files).
- **Immutable identity:** storage, SQLite, Icecast mount `/s-<station_id>.mp3`,
  systemd units, callbacks and internal jobs all use the immutable
  `station_id`. Public/admin URLs and generated links use the mutable `slug`; a
  slug change updates routing atomically without moving data, changing the
  mount or touching playback. Old slugs return 404, never redirect to another
  station.
- **Privilege and internal API boundary:** gateway runs as unprivileged
  `vdradio` with `ProtectSystem=strict`/`NoNewPrivileges=yes` and no write
  access to `/etc`, systemd units or accounts; station provisioning/lifecycle
  crosses the separate root `vanilla-dream-radio-provision.service` over
  `/run/vanilla-dream-radio/provision.sock` (0750 dir / 0660 socket
  root:vdradio, newline JSON + HMAC-SHA256 token derived from platform secret,
  `SO_PEERCRED`, fixed allowlist; worker invokes root `vd-stationctl` with fixed
  argv). In platform mode the station backend never runs mutating `systemctl`:
  every engine mutation calls the gateway
  `POST /api/internal/platform/engine/lifecycle` with its per-station HMAC
  token and `start_engine|stop_engine|restart_engine`; the gateway verifies
  token↔station↔ready/non-deleting row and delegates to the same root worker
  (mutation lock; worker refuses start/restart unless station DB
  `desired_state=playing` and `_stopping != 1`). Station backends bind
  `127.0.0.1` and accept gateway calls only with
  the per-station derived `X-VD-Platform-Token = HMAC-SHA256(platform_secret,
  station_id)` in explicit platform mode; the shared deployment master token is
  never sent to stations. Gateway strips client cookies/authorization/`X-VD-*`/
  `X-Internal-*` headers and supplies trusted identity/station headers. Caddy
  never routes `/api/internal/*` or `/internal/*`. The gateway enforces platform
  session/CSRF/ACL on every request and streaming response rechecks access.

## State model

Each station's `desired_state` (`playing|stopped`) is persisted in its own
settings (and mirrored in the platform registry for lifecycle/orchestration).
Actual state is computed on every read from that station's unit, exact mount and
programming:

| State | Condition |
| --- | --- |
| `off` | desired state is stopped |
| `starting` | unit active, mount missing for less than 30 s |
| `on_air` | mount present and a current track is known |
| `no_music` | mount present, nothing playable in the queue |
| `reconnecting` | unit active, mount missing for more than 30 s |
| `error` | unit failed or restarted too often |

A schedule rule can never start a station the owner stopped. Gateway lifecycle
`start|stop|restart` is delegated over the authenticated provisioning-worker
socket to root `vd-stationctl` and synchronizes platform DB
`desired_state`/`observed_state`/`last_lifecycle_error`; the station backend's
engine mutations use the per-station HMAC gateway lifecycle IPC (same worker
actions and serialization) and fail closed when IPC is unavailable, never
falling back to local mutating `systemctl`. Platform and station `desired_state`
stay consistent after success/failure; `vd-stationctl` marks `stopped` before
stopping the engine, clears stale recovery/error/bitrate-restart flags on
start/restart and restores prior state on failure. Readiness is confirmed by
Liquidsoap socket, queue ACK, mount and actual audio instead of trusting
`systemctl start`; a failed launch becomes an honest `error` rather than an
endless «Запуск», reported with sanitized `error_id`/`correlation_id` (raw
stderr/secrets never exposed). The public player shows «Эфир временно
недоступен» while the admin panel keeps diagnostics. Stopping keeps the station
management backend available and stops only its encoder. Station creation is a
durable `pending → ready|failed` lifecycle outside SQLite write locks;
pending/failed stations stay hidden, failed cleanup is repairable/retried on
next request/startup recovery.

## Queue contract (1.4.0, per station)

Three facts stay separate and are never substituted for each other:

1. **Intention** — `desired_state`, the permanent source and the logically
   calculated queue live in that station's SQLite.
2. **Applied** — the ordered prepared window the engine has confirmed, with each
   position id, track id, audio version and engine instance. `applied` is only
   reported after a full ACK for exactly that window.
3. **Actual** — the instance that really started, identified by the position id
   and file version reported through `on_track`.

`sync_engine` takes the snapshot and writes the engine file under the station
queue lock, performs the socket call outside every lock and transaction, then
re-acquires the lock and rejects the result if the revision, engine instance or
prepared signature changed meanwhile. A full ACK applies the window; a partial
ACK keeps the user's intention, never clears a working queue, and is retried.
An unchanged confirmed signature is not sent to `set_queue` again regardless of
elapsed time. Callback correlation records which position/version was handed to
the engine, so a late event from another instance, order or file version cannot
rewrite the current track or duplicate history.

## Playback operations (2.1.4)

Playback commands (`start`, `stop`, `retry`, playlist play/restart, `skip` and
related lifecycle actions) are correlated by durable `playback_operations` rows
in the station SQLite (additive schema v8): `operation_id`, optional
`idempotency_key`, `kind`, phase (`accepted`, `executing`, `preparing_queue`,
`recovering`, `confirmed`, `failed`, `unknown`), accepted/required-applied/result
revisions, terminal outcome, sanitized terminal error (`code`/`message`/
`retryable`/`error_id`/`correlation_id`), `superseded_by` and timestamps.
Replays with the same `operation_id`/`Idempotency-Key` return the existing
operation without repeating side effects; a new lifecycle command supersedes the
previous active operation; unfinished rows reconcile as `recovering` after a
station backend restart. Cold-start Liquidsoap socket pending, queue sync
retries and grace windows remain `preparing_queue` (`application="pending"`, no
terminal error), recovery is `recovering`, `confirmed` is written only from an
observed fact (`on_air` with a real current track, stopped/off, or full ACK of
the target source), proven lifecycle/engine failures become `failed`, and lost
responses/timeouts become `unknown` with reconciliation instead of a false error
or success. Confirming an operation clears only its own errors/toast/onboarding
and engine error fields tied to it; unrelated current errors survive. Station
`/station/state`, `/station/status`, SSE and mutation responses expose the
operation view (`active_operation`/`last_operation`) with `sync` details beside
`server_time`/`state_revision`/`applied_revision`. A phase change of the active
operation increments `state_revision`, so SSE and other tabs see
`preparing_queue` → `recovering`/`confirmed` without waiting for the next poll.
While `desired=playing` and the operation is `preparing_queue`/`recovering`/
`unknown`, status/health/public now-playing present a non-final state
(`starting` with `recovering`/`engine_starting` reason) instead of terminal
`error`; only a terminal `failed` (or a proven failure with no active
operation) reports `error` with a safe message and diagnostic IDs. A healthy
re-selection of the already active source (`already_active`) records and
returns its own confirmed no-op operation with the request's `operation_id`
(`outcome="already_active"`, `engine_synced=false`,
`application="already_active"`) and never reuses a previous failed operation's
phase/error. User-facing API/storage error strings pass through `error_text`
sanitization; raw exceptions, tracebacks, systemctl output and paths stay in
protected logs.

## Queue positions

Each generated position in a station is a row in `queue_positions` with a
stable UUID. Before a position is prepared for the engine the station backend
creates a symlink in its own runtime queue directory to the real audio file and
writes that path into its `engine-queue.txt`; Liquidsoap plays the symlink and
reports the exact `filename` back through `on_track`. "Current track" is an
observed fact, not an estimate, and it survives renames inside the music
directory. (The `annotate:` request protocol cannot be used: Liquidsoap 2.2.4
rejects it for a non-root user.) Future positions, including ones already
prepared by the engine, are editable; only the running instance is not. A
position removed from the desired queue is released separately from the actual
engine instance.

## Station modes (1.2.0)

A station has one explicit mode. `playlist` mode plays the permanently selected
playlist (`selected_playlist_id`, «Вся медиатека» on a fresh install); `auto`
mode resolves the source from the schedule, then rotation, then the default
playlist, then the system playlist. A normal playlist choice changes the mode
and the selected playlist — it does not create a manual override. Overrides
exist only for an explicit temporary action (one track, until a time, until the
next schedule change, until cancelled) and never replace the mode.

A switch writes the new state, rebuilds and confirms the engine queue, and only
then moves the playback (`now`) or schedules it for the end of the current track
(`next`, stored as `pending_source`). Every state change bumps `state_revision`,
so a late result cannot roll the station back to an older selection. Mode,
override, schedule, rotation and related playlist programming mutations require
the current `state_revision` in the request body; `GET .../schedule` and
`GET .../rotation` expose top-level `state_revision`/`applied_revision`
(rotation also nests them). A missing/null revision returns 422
`state_revision_required`, an invalid type 422 `invalid_revision`, and a stale
value 409 `stale_state` with the current `detail.state`/`state_revision` (and
`current` resource for schedule/rotation) before any mutation. Their responses
always report the actual `engine_synced`/`application` (`saved`/`applied`/
`pending`, or `error` with `error:"engine_sync_failed"` when a recorded engine
sync failure is terminal; an active playback operation in `preparing_queue`/
`recovering` stays `pending` without a terminal error), `state_revision` and
`applied_revision`, so a saved-but-unconfirmed or failed change is never
presented as an engine-confirmed application. A
server revision rollback/restore is accepted as new state: it does not stop the
active public feed/polling/SSE/primary recheck, invalidates only in-flight admin
control requests, and discards HTTP snapshots older than the rollback barrier
(including the same millisecond `server_time` with an older revision).
Admin-control-first rollback uses `server_time` from
`GET /api/admin/station/state` to raise the same barrier and update the
monotonic server-time reference (fallback revision ceiling when `server_time` is
absent), so delayed pre-rollback public snapshots are rejected in both
public-first and admin-control-first order before the next post-rollback
snapshot is accepted.

The engine instance is identified by the station Liquidsoap unit's start
timestamp: a station-backend-only restart keeps `prepared` positions, an engine
restart resets them and resyncs. `vd_sync` names every accepted and rejected
position, so the backend never reports an unplayable request as prepared.

## Cycles, shuffle and repeat

Each station source keeps its cycle in its own `settings` (`_cycle:<source key>`):
ordered track ids of the actual pass, not-yet-started remainder, cycle number,
started ids, explicit exclusions and Repeat One target. The actual pass and the
planned next pass are distinct: planning the next pass does not close the
current one, and a prepared next pass is never presented as already playing.
Already started tracks never return to the same pass. A repeated file version
under the same track id is the same composition; a confirmed independent copy
is a different one.

Membership changes join the unstarted part of the actual pass (appended in saved
order, or mixed into the unplanned remainder when shuffle is on). A batch upload
accumulates completed additions and reconciles them in one queue application, so
the number of syncs and QRNG operations does not grow with the file count; each
file is still visible as soon as it is committed. A request that adds no new
track does not rebuild or sync anything. An empty active source resumes with the
first available track; an exhausted `repeat=none` source plays only newly added
tracks and then goes silent again.

Rotation counts planned positions against its quota but advances the cursor only
on a confirmed start, so prefetch cannot exceed the quota and a cancelled future
position does not consume it. `shuffle` and `repeat_mode` are plain playlist
columns and the only source of truth for the playlist page, the player bar and
the playlist cards. Enabling shuffle reorders the unplanned remainder, disabling
restores the saved order, `all → none` only drops positions of a future pass, and
Repeat One keeps the ordinary progress. There is no anti-repeat swap between
passes: a uniform permutation may legitimately repeat the previous last track.

The pass remainder (`GET /api/admin/stations/<slug>/queue/remainder`, also
embedded in the queue snapshot) is a read-only projection of unstarted
automatic positions. It excludes visible queue rows, manual inserts and the
planned next pass, and never shuffles or consumes entropy.

## Quantum randomness and logos

The platform gateway owns one shared QRNG chain: **ANU** (valid key configured
and reachable) → **LfDR** → local OS `SystemRandom`. It is not a new shuffle
mode; a saved Shuffle Off stays off. The gateway keeps per-key source buffers
(ANU/LfDR), bytes are removed atomically by exactly one operation and are never
reused, logged, stored in SQLite raw or mixed with another key. Operations pin
one source: if that source fails mid-operation, the partial result is discarded
and the permutation restarts from the original list on the next source (or
returns an honest failure; local fallback is used per chain). Provider bytes are
used directly by unbiased Fisher–Yates with rejection sampling, never as a seed.

The monthly ANU quota ledger is stored atomically in the platform DB keyed by
`SHA-256(key)` + month, so the same key in global and station-own scope shares
one budget and separate keys do not block each other. 401/403, 429 and timeouts
use bounded backoff/circuit state. The ANU key is stored encrypted with
`platform.secret` (`0600`) and is never returned by `GET
/api/admin/stations/<slug>/config`, `GET /api/platform/anu` or public responses;
only status/quota/last source/error category are exposed. A station may inherit
the global key or save its own; a failed own key goes to LfDR, never silently to
the global key. In platform mode a station runtime obtains entropy from the
gateway service endpoint `POST /internal/platform/qrng/bytes`
(`X-VD-Platform-Token`), passing its station id (and no key material); the
gateway resolves the effective key, quota and source. Station runtime
`app.randomness` still converts provider bytes into shuffle operations and
exposes only status. Standalone station tests continue to exercise the same
chain with deterministic provider fakes.

Station logos use the same shared QRNG service over a local allowlist of 54
Lucide icon names and 10 readable dark-theme colors (`backend/app/platform/constants.py`).
Selection excludes existing combinations while available and returns only
`{icon,color}` as a draft; it never mutates station config, queue, shuffle,
last source or music buffers. The frontend statically imports the allowlisted
`lucide-react` icons (no network image/CDN/generator) and renders a neutral
fallback for unknown stored values without rewriting stored data. The same logo
model applies to every station, including the migrated first one.

## Sources and the system playlist

Every station always has a source decision, made in its backend:

1. active manual override (an explicit «В эфир» on a playlist or an override scope);
2. active schedule rule (highest priority, deterministic tie-break);
3. enabled rotation with at least one usable item;
4. the playlist explicitly set as the default;
5. **«Вся медиатека»** — a system playlist that always exists and always contains
   every available track of that station's library (virtual membership, no
   duplicated rows);
6. technical silence.

«Вся медиатека» is used when nothing else is configured for the current moment; it
is not a way to ignore a deliberately chosen source. A user playlist that was
chosen but is empty or has finished without repeat is reported as such
(`no_music` with a reason) instead of silently switching to the whole library.
Rotation and the schedule may move to their next eligible item by design.

The system playlist ships with shuffle and repeat-all enabled so a fresh
station plays music as soon as files exist; the owner/admin with ACL can change
both, and the choice persists. It cannot be deleted and its membership cannot
be edited — removing music is done in the library, which immediately updates the
playlist. Each station has a separate system playlist and separate library.

## Shared Icecast and streaming

One Icecast service on `127.0.0.1:8101` serves all stations. Each station's
Liquidsoap instance encodes MP3 CBR stereo 44.1 kHz and connects to
`/s-<station_id>.mp3` with a unique per-mount source username/password rendered
from its env into the shared Icecast config. Mount additions/removals are
rendered by `deploy/icecast_config.py` (installed `root:vdradio 0640`) and
applied with SIGHUP; update always sends SIGHUP after applying config, and
active sources are not restarted for ordinary station create/start/stop/rename.
Each station's per-mount credentials are rotated during refresh/update if it
still carries legacy shared credentials; the global source password is an
operator-only fallback and never given to a station. The legacy root mount
`/radio.mp3` is never rendered. Statistics/status queries select the
exact station mount and report unavailable rather than another source or fake
zeros.

The gateway proxies `/<slug>/radio.mp3` streaming from the exact Icecast mount
using a streaming HTTP client with `Accept-Encoding: identity`, no whole-body
buffering, upstream `icy-*`/content headers preserved (UTF-8 fixed via latin-1
framing with control characters stripped, `Icy-MetaData` only when requested)
and no redirect to HTML; missing mount returns honest JSON 404/503. M3U/PLS endpoints return
`audio/x-mpegurl`/`audio/x-scpls` pointing to `{requested allowed
origin}/{slug}/radio.mp3` with station `stream_name`/name. Listener counts come
from Icecast stats; a present mount is not treated as proof of audible sound
(technical silence is reported honestly).

## Media pipeline (1.1.0)

Upload is two-phase and scoped per station. A received file is streamed to that
station's `music/.pending/`, probed with Mutagen, decoded end-to-end with
`ffmpeg` and hashed; if it matches nothing it is stored as
`music/<track_id><ext>` and inserted. Validation is real decoding, not only
headers: a file whose tags parse but whose audio stream does not decode is
rejected (422 `corrupt_audio`), a missing decoder fails closed (503) instead of
accepting the file, and a replacement validates the exact staged bytes before
the old file can be displaced. Decodes run outside SQLite write transactions, at
most two at a time. If it matches an existing record by content (same SHA-256)
or by normalised tags (title+artist, album equal or differing), the file stays
pending with its own id until the admin decides «Сохранить копию» or
«Пропустить». A pending file is invisible to the library, the system playlist,
the queue and the public API. Confirmation is idempotent and creates an
independent record (`duplicate_of`, `duplicate_kind`), never overwriting the
original file.

`sha256` is an indexed detection tool, not a uniqueness constraint; ids and
physical paths stay unique. Metadata edits (title, artist, album) and custom
covers live in SQLite and `covers/custom/`, never in the source audio file, and
never restart the engine.

Export is a background job: a single track is streamed (optionally from a
temporary copy with rewritten ID3/APIC, no re-encoding), while a playlist, a
selection or the whole library becomes a `ZIP_STORED` archive under that
station's `exports/<job>/` with `<NNN> - Artist - Title.ext` entries and
`playlist.m3u8`. One archive runs at a time, memory stays bounded, free space is
checked before starting, and archives expire automatically.

A concrete file version is protected by a `file_holds` row (or a per-download
lease) from selection until the response ends, cancellation or failure. Cleanup
of retained files, replacements and deletes checks those holds and the engine's
confirmed release, not the current symlink. Each export job counts active
transfers independently (`active_downloads`); finishing one does not free
another, and the TTL applies to an idle finished archive. A snapshot fixes the
composition, audio versions, metadata and covers at creation time, so a later
replace or delete does not change an existing job. Missing items are reported as
a count plus a list instead of a silently incomplete archive.

Track deletion is a durable state machine in the station SQLite:
`pending_delete` plus `pending_delete_reason`/`pending_delete_at`/
`pending_delete_mode` exclude the track from every active query immediately and
record why physical cleanup waits (current playback, future queue position,
unresolved engine sync, file hold, export snapshot, retained version, unlink or
cover failure). Cleanup runs after callbacks, stop, engine restart/startup and
scheduler ticks; shared audio/cover objects are reference-checked before unlink,
and failed unlinking keeps the row for retry instead of claiming success.
Removing a track from a playlist only deletes the relation. Platform stop
reconciles the station backend's stopped state after the root worker stops the
engine so stale `desired_state=playing`, current playback rows and pending
deletions cannot survive a gateway/lifecycle stop; station delete preview
separates active tracks, pending-delete bytes, real occupancy and preserved
backups and reports unavailable readings as `null`.

The running instance keeps the duration captured in `playback_state.duration`
when it started. Replacing a 5-minute file with a 2-minute file does not make the
current instance look finished; catalog duration, future positions and downloads
use the new version.

## Settings inheritance and configuration flow

Platform defaults (bitrate, schedule timezone, default transition) live in the
platform registry. A station row stores nullable overrides; the gateway computes
effective values and pushes them to the station backend's internal
`/api/internal/station/effective-settings` endpoint after save, after default
changes for inheriting stations, after station start/restart and on explicit
retry. Saved settings can be re-pushed without editing via
`POST /api/admin/stations/{slug}/config/apply` (session + CSRF + fresh ACL;
playing bitrate `restart_required` performs a bounded product restart of only
that station, stopped stations are never started, maintenance blocks engine
action with 409) or owner `POST /api/platform/effective-settings/apply` (all
ready non-deleting stations, no broadcast restart, returns `apply_results`/
`applied_stations`/`failed`/`restart_stations`). The station applies
metadata/ICY name, visibility, timezone, transition and bitrate; a bitrate
change rewrites only that station's encoder config and reports
`restart_required`, never resetting active playlist/shuffle/repeat. Station
settings `revision` gives optimistic concurrency (stale save → 409 with current
snapshot). This flow is described in detail in [Platform](PLATFORM.md).

## Public access, DNS and environment

Caddy is the only public HTTP/HTTPS listener; the gateway, station backends and
Icecast bind to localhost only, and Liquidsoap's command socket is a local UNIX
socket. Canonical routes, origin fallback and authentication boundaries are
specified in [Public interfaces](PUBLIC_INTERFACES.md). The premium public player
is a full-screen hero/artwork composition with a swipeable station deck and a
collapsed/half/full bottom sheet; its Queue tab uses the read-only
`GET /api/public/stations/<slug>/queue` projection of planned future positions
(no current track, no queue mutation/refill/shuffle, no QRNG consumption).
An explicit `VD_PUBLIC_ORIGINS` list is authoritative and the single platform origin
resolver assigns explicit roles: `https://vanilla-dream.cc.cd` is primary and
`https://vanilladream.duckdns.org` is reserve (persisted primary preference
inside the allowlist, `GET /origins.json` bootstrap, owner-only validated
change). Both map to the same VPS and serve identical station-scoped paths.
The public player takes roles only from server payloads, tracks metadata and
confirmed audio origins separately from the preferred last working origin,
shows the factual metadata/audio origins in About and keeps origin/role groups
with current-connection markers in Links (the top reserve banner and the Links
«Подключено через резервный адрес» phrase are not rendered), rechecks primary
without restarting active reserve audio, and preserves multi-origin fallback
across both domains.

A Hidden Primary BIND 9 instance holds the authoritative zone while le_dns and
1984 Hosting act as independent secondaries delegated by DNSHE; DuckDNS remains
an independent reserve origin. Monitoring and renewal timers are separate
operational processes, not part of the audio path. The platform monitor (`python -B -m app.platform.dns_monitor` and the owner's
manual check share one `domains.collect` path) probes `/` SPA and
`/api/public/stations` without legacy routes, separating DNS, HTTPS
connection/certificate, page, API and aggregate broadcast state
(`no_stations`/`stopped`/`on_air`/`unavailable`/`degraded`). Page/API errors are
not certificate/HTTPS errors; zero, stopped or faulty stations do not make the
domain unavailable; primary change requires a fresh confirmed check. Details
are in [DNS](DNS.md). Production runs as native systemd services on a single Ubuntu
24.04 VPS; Docker/WSL is only a development workspace (see
[Development](DEVELOPMENT.md)).

## Backups and resources

Two distinct backup layers exist:

1. **User station backups (gateway, off by default).** `settings_data` archives
   contain the sanitized station SQLite/config only; `full` archives add
   `music/**` and `covers/**`. Creation and restore are owner-only, go through
   `/api/platform/backups` endpoints and the «Платформа» settings tab
   (`/admin/settings/platform`), stream
   downloads, support cancellation and recheck the disk reserve before writing.
   Automatic retention keeps one latest successful automatic archive per
   station/type after verification; manual archives are never auto-pruned.
   Restore validates archive content/integrity, stops only that station, swaps
   only its DB/files with rollback, invokes `fix-ownership` before service
   start, preserves the current ANU key and restores a deleted station with the
   same id/slug. It leaves other stations and platform accounts untouched.
2. **Infrastructure database backup (daily timer, operational).**
   `deploy/backup_v2.py` writes compact consistent SQLite backups of
   `platform.db` and each station `app.db` to `/var/backups/vanilla-dream-radio`
   (`0600`, integrity-checked, 7 newest per series), never music/covers. Systemd
   `vanilla-dream-radio-backup.service` runs as root with `UMask=0077`; backup
   reads use the shared private SQLite snapshot helper (copy to private temp dir
   with stable source identity; source DB/WAL are never opened by SQLite, so no
   root-owned sidecars are created).

`GET /api/platform/resources` reports real filesystem/RAM/CPU measurements and
per-station usage without fake zeros; `GET /api/platform/services` reports
gateway/shared Icecast and per-station backend/engine unit states. The shared
disk ledger uses a persisted owner `disk_reserve_bytes` (default 3 GiB,
minimum 512 MiB, `GET /api/platform/disk` with `min_reserve_bytes`,
`PUT /api/platform/disk/reserve` alias `PUT /api/platform/settings/disk`,
audited) applied to every station at once; values below the minimum are
rejected 422 and legacy persisted values below it clamp fail-safe; freeing
operations are never blocked;
station admins receive aggregate status without foreign paths
(`GET .../storage/disk`, internal `/internal/platform/disk/status`) and the
upload dialog renders a compact disk meter with pre-upload warning and concrete
507 reason/available bytes. Multipart/staging/copy/cover/replacement/export/
download/backup writes reserve peak bytes and hand written bytes back with
`note_written` only after the multipart downstream consumes each chunk;
cancellation/errors and station backend restart (`disk/reset` for that station
only) release claims. See
[Platform](PLATFORM.md#backups-and-resources) for policy fields, archive layout
and error codes.

## Failure behaviour

- **Gateway down:** stations keep their current desired state and streams.
  Existing audio continues; management/API/administration is unavailable until
  the gateway restarts. Registered stations remain intact on disk.
- **Station backend down:** its Liquidsoap keeps playing the prepared requests.
  On restart the backend re-reads its engine instance/playback state,
  reconciles the prepared window and history, and warns when the stored track
  disagrees with Icecast title. A healthy engine is not restarted for a
  backend-only restart. Other stations and the gateway are unaffected.
- **Station engine down or hung:** only that station's mount disappears or goes
  stale; its API/gateway still works and reports `reconnecting`/`error`. Queue
  reconciliation runs first; a controlled restart is bounded, requires a real
  engine change/suspicion and never loops. A station the owner stopped, or an
  empty source, is not restarted. Other stations keep broadcasting.
- **Empty library or queue:** the station mount stays alive with technical
  silence and reports `no_music`.
- **Icecast statistics unavailable:** the station reports `stats_available:
  false` / unavailable listener data instead of fake zeros; the exact mount is
  still required for status.
- **Missing/stopped station:** unknown slug → honest 404 (public API JSON, SPA
  not-found state); stopped station → stopped state, no fallback to another
  station's music. Missing Icecast mount → JSON 404/503 on stream route.
- **Disk pressure:** uploads/exports/backups/restores check free space against
  the persisted shared reserve and ledger claims and fail closed with structured
  errors (`insufficient_space`, `insufficient_disk`, `disk_check_failed`/
  `disk_status_failed`); 507 includes the concrete reason and available bytes.
  Cancellation/errors and station backend restart release claims; removing
  music and managing broadcast remain available at the reserve limit. Backups
  never delete the previous success on failure. Platform resources report real
  errors rather than zeros.
- **Engine lifecycle failure:** the station backend reports sanitized
  `error_id`/`correlation_id`, keeps platform/station desired state consistent
  and surfaces an actionable admin error; it never loops in «Запуск» or shows
  fake «В эфире». The public player shows «Эфир временно недоступен» without
  exposing technical strings and keeps station identity/links.
- **Interrupted deletion:** station is marked `deleting`; startup recovery
  resumes stopping and removing only that station's files and row.
- **Caddy failure:** only the radio site file is restored, validated/reloaded
  and rechecked together with Adminbot health and both radio HTTPS origins.
- **Gateway↔station mismatch:** the per-station derived HMAC token fails closed
  when missing/wrong or mismatched with the claimed station; client-supplied
  identity headers are ignored. Engine lifecycle IPC requires the verified
  ready, non-deleting station row and fixed action allowlist; missing/unavailable
  IPC fails closed rather than running local `systemctl`. Gateway↔worker
  failures return sanitized `error_id`/`correlation_id`, and incomplete station
  creation cleanup stays a hidden repairable `failed` row rather than exposing a
  partial station.

## Deployment (2.1.4)

Production targets native systemd on Ubuntu 24.04. `deploy/install.sh` performs
an idempotent fresh install (gateway + root provisioning worker + shared
Icecast + zero stations) or migrates an existing 1.5.1 single-station
installation via `deploy/migrate_v2.py`. It creates the `vdradio` user/group,
station root, state/backup/config directories, per-release virtualenv, systemd
units/templates (including `vanilla-dream-radio-provision.service`), the root
`vd-stationctl` helper and sudoers rule (manual/recovery; gateway has
`NoNewPrivileges=yes`), log rotation, tmpfiles and the rendered Caddy site,
without touching Adminbot, DNS/BIND/DNSHE/timers or existing data.

`deploy/update.sh` stages `releases/<sha>` with its own virtualenv under
`venvs/<sha>`, verifies the release SHA and frontend artifact, snapshots
configuration (including the provision unit), backs up existing databases
(including compact platform/station DB copies), renders and validates units/
Icecast XML/Caddy, installs/restarts the root provisioning worker and waits for
its socket, stops the gateway only for the coherent switch, migrates 1.5.1 data
if still present, refreshes station configs (including legacy shared-credential
rotation) and restarts only affected active station backend/engines, always
sends Icecast SIGHUP after applying config/refresh, then verifies gateway
health, migrated station health/mount, Adminbot and Caddy on every configured
host. Stopped stations and unrelated services stay untouched. On failure it
restores release, virtualenv, frontend, configuration, provision unit and Caddy
site, restarts the worker if active, reloads Icecast, and reverts a
deploy-performed migration (via the manifest);
before starting a previous release it reads that release's own
`SCHEMA_VERSION` and the live `PRAGMA user_version` and fails closed on a
mismatch, printing the pre-deploy backup path instead of restoring data
automatically. There are no down-migrations.

All application code and static assets under `/opt/vanilla-dream-radio` are
root-owned and read-only to services (`0755`, `a+rX,go-w` normalization);
station and platform data/config permissions are restrictive as described above.
`deploy/deploy.ps1` builds the frontend, pushes `main` and runs the staged
release's own `update.sh`; the installed `current/deploy/update.sh` can be an
older copy, and both install/update refuse a staged SHA mismatch.

## Media enrichment (2.2.0)

Each station runtime owns a small durable in-process enrichment worker and
additive SQLite queue/proposal tables (station schema 9). It never participates
in upload, playback, readiness or provisioning critical paths; complete tracks
are skipped before any job or external request. Provider adapters (MusicBrainz,
Cover Art Archive, optional Chromaprint/AcoustID) share installation-wide rate
limits through the gateway, keep keys server-side (platform-secret encryption,
in-memory station resolution) and treat missing keys/fpcalc as fingerprint-only
degradation. Contracts and settings are documented in
[`MEDIA_LIBRARY.md`](MEDIA_LIBRARY.md#metadata-enrichment-220) and
[`PLATFORM.md`](PLATFORM.md#media-enrichment-settings-220).
