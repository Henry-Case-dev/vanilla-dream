# Vanilla Dream Radio

**Self-hosted multi-station internet radio platform with a public player, station panel and owner control plane**

Vanilla Dream Radio 2.2.1 runs several independent radio stations on one
community server while sharing a single React application, one FastAPI codebase
and one Icecast server. Each station has its own backend process, SQLite
database, media library, Liquidsoap encoder and Icecast mount. A compact
platform gateway owns accounts, access control, station registry, shared
defaults and lifecycle. Station provisioning crosses an explicit privilege
boundary: an unprivileged gateway talks over an authenticated local UNIX socket
to a separate root provisioning worker outside its sandboxed mount namespace.

Public player: <https://vanilla-dream.cc.cd/> (primary HTTPS address). The
independent DuckDNS address <https://vanilladream.duckdns.org/> is a reserve
origin; both serve the same canonical station-scoped routes. A station is
reachable at `/<slug>/`, with direct links `/<slug>/radio.mp3`,
`/<slug>/radio.m3u` and `/<slug>/radio.pls` on each configured address.

**Breaking change in 2.0.0:** the old single-station root URLs (`/radio.mp3`,
`/radio.m3u`, `/radio.pls`, `/api/public/now-playing`, `/api/public/history`)
are no longer served. They return 404 and never redirect to a station. Update
external players once to the canonical `/<slug>/...` URLs of the station.

## Features

- **Multi-station platform.** One control gateway, shared Icecast and one
  isolated runtime per station. Stations have immutable internal IDs (used for
  storage, mounts, units and callbacks) and editable unique public slugs (used
  in player, stream, playlist, public API and admin URLs). All stations —
  including the migrated first one — use the same runtime and ACL; the platform
  works with zero stations, and removing the last station does not break it.
- **Shared Icecast, separate streams.** Each station mounts at
  `/s-<station_id>.mp3` with unique per-mount source username/password
  credentials; the shared global Icecast source password is an operator-only
  fallback and is never given to a station. Legacy shared station credentials
  are rotated during refresh/update. Ordinary station
  create/start/stop/rename operations update the Icecast config and reload it
  with SIGHUP without restarting other stations or the shared service. Every
  station encodes its own MP3 CBR stereo 44.1 kHz stream (default 128 kbps,
  configurable per station/override).
- **Premium full-screen public player.** `/` is the common public player (the
  first visible station in registration order opens by default); `/<slug>/` is
  the station player. The premium player uses a full-screen atmospheric
  composition: crossfading artwork/background, a large cover and hero card with
  track/artist/progress, local playback and volume. A swipeable station deck
  supports 1:1 pointer drag, flick, previous/next arrows and keyboard with
  cancel/commit and reduced-motion behavior; neighboring station previews are
  lightweight and never create extra audio. A continuous bottom sheet snaps
  collapsed/half/full with a drag handle, focus trap in full, inert collapsed
  content, Escape handling and safe-area/zoom adaptation. Four tabs provide
  **Links** (primary/reserve direct MP3/M3U/PLS), **Queue** (upcoming planned
  tracks from the read-only queue API), **History** and **About**. The public
  UI never controls server broadcast state; one `<audio>` element per tab and
  local volume/listening intent are preserved. Hidden stations remain directly
  reachable by slug but are omitted from the public list; stopped stations stay
  visible with their stopped state.
- **Resilient origins and explicit roles.** `VD_PUBLIC_ORIGINS` is the
  authoritative allowlist of HTTPS origins; `VD_PUBLIC_BASE_URL` is only a
  deployment seed/fallback, not the primary authority. A persisted primary
  preference inside the allowlist makes `https://vanilla-dream.cc.cd` primary
  and `https://vanilladream.duckdns.org` reserve in production (never decided
  by list order, request host or health checks). `GET /origins.json` exposes the
  same resolved roles for bootstrap, and the owner can change the primary
  atomically inside the allowlist via `/api/platform/domains/primary`.
  Public origin roles come only from server payloads, never list order, Host or
  the current connection. Metadata origin, confirmed audio origin and the
  preferred last working origin are tracked separately: neither the top
  reserve banner nor the «Подключено через резервный адрес» line in Links is
  rendered; About shows the actual metadata/audio addresses and roles, Links
  keeps origin/role groups with current-connection markers, and while metadata
  runs from reserve the player lightly rechecks primary (5–30 s backoff and
  `online`) and returns metadata/queue/history to primary without interrupting
  active audio. Metadata, history, queue, covers
  and playlist links still fall back between origins while keeping the selected
  station and without reloading the page; the fallback never switches to
  another station's music.
- **Accounts, ACL and invitations.** Owner and admin roles with server-side
  sessions and CSRF protection. The owner manages all stations, platform
  settings, accounts, invitations, password resets, backups and station
  deletion. Accounts support separate **block** (keeps role, creation right and
  station assignments while deleting sessions and pending reset links),
  **unblock** (restores login without resurrecting old sessions) and **delete**
  (removes credentials/sessions/reset links/assignments, revokes pending
  outgoing invitations and frees the username while preserving audit and
  accepted invitation history and never touching stations, media, playlists or
  on-air state). The last active owner is protected server-side; blocking or
  deleting revokes access immediately in open tabs on both origins, silent SSE
  streams, in-flight uploads, exports, password changes and direct API calls.
  The admin panel separates active accounts from a compact collapsed blocked
  list and removes deleted rows without a manual refresh. Ordinary admins see
  only assigned stations and can create stations only with the create
  permission. Invitations are single-use (default 72 hours) and password-reset
  links are single-use (1 hour); tokens are stored hashed at rest.
- **Privileged engine lifecycle.** In platform mode the station backend never
  runs mutating `systemctl`: every engine `start`/`stop`/`restart` (including
  settings, recovery and scheduler paths) goes through a narrow per-station
  HMAC gateway endpoint to the root provisioning worker with a fixed
  `start_engine`/`stop_engine`/`restart_engine` action set, mutation lock and
  worker guard (`desired_state=playing`, not stopping). Platform and station
  `desired_state` stay synchronized; readiness checks liquidsoap socket, queue
  ACK, mount and actual audio rather than assuming systemd start is on-air, and
  failures return sanitized `error_id`/`correlation_id` instead of leaking raw
  stderr or leaving an endless «Запуск». Product start/stop remain available to
  assigned station admins; engine/service restart and global platform recovery
  are owner-only. The owner can technically stop/start/restart one station's
  services with durable maintenance mode (`maintenance`/`maintenance_state`
  exposed in station and public status, never reported as on-air, blocking all
  product start/playlist-start paths with 409 before side effects and blocking
  automatic restarts until explicit owner start/restart), and trigger an
  idempotent global radio recovery whose fixed root systemd oneshot restarts
  only Vanilla Dream Radio components, re-reads current station desired/
  maintenance state before starting services, and restores desired intent
  without starting empty, stopped or maintenance stations; missing recovery
  status files are reconciled/retried with the same operation id, active status
  files carry heartbeats, and a hung/killed oneshot is reported failed after a
  bounded timeout instead of hanging forever. Failed engine starts roll
  the station intent back to its previous state. The admin UI exposes broadcast control as
  a prominent contextual start/stop action in «Обзор» and playlist/source
  actions backed by one server-confirmed lifecycle store, including pending
  switch cancellation. Playback commands are correlated by a durable
  `playback_operations` row (`operation_id`, `kind`, `phase`, revisions,
  terminal error): cold-start socket/queue preparation stays `preparing_queue`,
  recovery stays `recovering`, `confirmed` requires the real server fact
  (`on_air` with a current track or stopped/off, never a guessed revision),
  proven lifecycle/engine failures are `failed` with sanitized diagnostic ids,
  and a lost response or timeout becomes `unknown` with reconciliation instead
  of a false error or success. Replays with the same `operation_id` or
  `Idempotency-Key` reuse the operation without duplicating side effects;
  unfinished operations reconcile after a backend restart, and confirming an
  operation clears only its own error/toast. An active server operation in
  `preparing_queue`/`recovering`/`unknown` stays a non-final
  `starting`/`recovering` state across state, health, lists, public player and
  admin surfaces (never a false `on_air` or terminal error); a healthy
  re-selection of the already active source gets its own confirmed
  `already_active` no-op operation, a lost client response/timeout remains
  `unknown` with reconciliation until confirmed, and only a terminal `failed`
  shows one sanitized error with a diagnostic ID. Gateway product lifecycle
  endpoints proxy `/station/start|stop` to the station's playback operations
  with the request correlation/idempotency keys, pre-apply effective settings
  with a bounded `restart_required`/post-start retry, return top-level
  `application`/`engine_sync`/`engine_synced`/`applied_revision`/
  `state_revision`, and a successful bitrate restart after repeated failures
  clears failure/error state while preserving guards, maintenance, ACL, CSRF,
  owner-only restart boundaries, fallback and honest 502 errors. Ordinary station admins have no
  owner service block in
  the DOM and make no owner-only requests, while the owner gets the compact
  «Движок/Службы» panel and Services card with scope dialogs and durable
  operation status. The public player shows a calm «Эфир временно недоступен»
  state while the admin panel exposes diagnostics.
- **Admin panel.** Station-scoped overview, library, playlists, rotation,
  weekly schedule, queue, station control and settings; plus «Все станции»
  (`/admin/all-stations`) through the station switcher. There is no separate
  «Управление» sidebar block: the main sections are Обзор, Медиатека,
  Плейлисты, Расписание and Настройки. Settings is one page with horizontal
  tabs **Станция** (metadata, visibility, ICY stream name, vector logo, slug
  with an explicit warning for old links, bitrate, schedule timezone, default
  transition, ANU key mode and deletion), **Администраторы** (active and
  blocked accounts, access permissions, blocking/unblocking, deletion with
  username release, invitations, password resets) and **Платформа** (owner defaults,
  ANU, domains, resources, disk reserve, backups, services). Owners see all
  three tabs; ordinary admins see only «Станция» without a redundant single-tab
  strip (`/admin/settings/*`; legacy
  `/admin/platform` and `/admin/admins` redirect there). The station switcher
  lists accessible stations with logos and live statuses, supports search for
  larger lists, long names and mobile layouts, and hosts «Все станции» and
  «Создать радио» when permitted.
- **First broadcast path and useful empty states.** A new invited admin with no
  stations and creation rights sees a compact three-step path (create a station,
  add music, explicitly start the broadcast) inside the normal panel, not a
  separate wizard. Invitation acceptance relies on the verified session and
  server ACL; closing the hint leaves the ordinary panel and never auto-opens
  it again. All station-creation entry points select the newly created station
  and open its library with a one-time upload dialog. Empty, filtered, loading,
  error and unknown library states are distinct; the empty library offers one
  primary upload action and drag-and-drop. Broadcast start always uses the
  shared server-confirmed lifecycle, and the final state offers the public
  player and canonical MP3 link (clipboard confirmation only after a successful
  clipboard write, with a manual fallback). Onboarding skip/completion is
  browser-local UI preference scoped by account and immutable station ID (not
  synchronized across devices and never a source of rights or broadcast state).
  Existing working stations and admins get no automatic onboarding; a compact
  voluntary «Первый запуск» link remains in empty states and explicitly resumes
  the guided path (and a new station's one-time upload dialog) even after a
  skip, completion or station deletion. Empty All stations keeps one primary
  create action; owner-created stations open the library with its upload dialog
  without the guide block.
- **Calm admin ergonomics.** The working panel uses calmer surfaces and clearer
  hierarchy without changing the dark palette, purple accent, large artwork or
  section structure. The Overview cover stays 288×288 on desktop with a square
  logo/color fallback and no layout jump; track metadata, progress, source and
  status are ordered, the three metrics share one compact surface, and queue
  and links sit side by side at roughly 60/40 with readable time,
  accessible actions and WCAG AA (≥4.5:1) hint contrast on the primary link
  surface. Settings cards align, expose one canonical address
  preview, show inherited values contextually and keep a quiet clean state with
  active Save/Cancel plus dirty status only when changed; ordinary admins get
  no redundant single-tab strip. Library bulk actions do not shift the table,
  disabled schedule shows saved rules with one primary enable action and a
  separate add action, all four schedule states stay distinct, playlist cards
  and the bottom dock stay consistent, and keyboard focus, touch targets
  (including a 24 px / 44 px coarse First launch link), reduced motion and
  320 px mobile layouts are covered. The bottom player bar keeps its control
  block (shuffle, repeat, next, local listening and volume) centered
  regardless of role, owner service controls, track title, station status,
  section or audio connection state; temporary audio states sit in a fixed
  `aria-live` slot, the constant «Локально» label is gone, and tooltips/ARIA
  labels are concise action names with short reasons (consequences live in
  confirmation dialogs). The duplicate «Публичный плеер» link is gone from the
  sidebar and onboarding; Overview keeps one neutral link in its header next
  to the broadcast action, pointing to the current station's canonical
  `/<slug>/` and following station switches on desktop, tablet and mobile.
  Invitation, admin and error copy is shorter: known failures name the
  concrete cause, unknown ones show a safe phrase and diagnostic ID instead of
  raw exceptions or internal details, and the same error is not duplicated in
  an inline block and a toast.
- **Defaults and overrides.** Platform defaults for bitrate, schedule timezone
  and default transition are inherited by stations unless overridden locally.
  Changing a default updates only inheriting stations and warns when a bitrate
  change requires an engine restart for affected stations. Partial push
  failures stay visible as `apply_results` and can be retried with owner
  `POST /api/platform/effective-settings/apply` without re-entering values or
  keys and without restarting broadcasts. Global infrastructure and secrets are
  owner-only.
- **Quantum randomness and logos.** Every station uses one shuffle chain:
  ANU (when configured and reachable) → LfDR → local `SystemRandom`;
  shuffle-off consumes no entropy. The shared gateway QRNG service applies
  unbiased rejection sampling, never reuses bytes and keeps one atomic monthly
  ANU quota ledger per key identity across global/station scopes. Stations may
  inherit the global ANU key or use an encrypted own key; key failures fall
  back to LfDR, never silently to the global key. Automatic station logos use
  the same QRNG service over a local allowlist of 54 Lucide symbols and 10
  readable dark-theme colors, never touching music shuffle state.
- **Backups off by default.** User backups are disabled unless the owner turns
  them on. Two types exist: `settings_data` (database/configuration, no audio)
  and `full` (station database, audio and covers). Creation and restore check
  real free space against a reserve before starting and again before writing;
  archives are streamed, cancellable, and restore replaces only one station
  (including rollback and `fix-ownership` before service start). Deleting an
  active backup reports `cancelling` until removal is confirmed, and restore
  reports the factual runtime/settings-push outcome instead of unconditional
  success. Automatic retention keeps one latest successful automatic copy per
  station/type; manual copies are never auto-pruned. The separate daily
  infrastructure backup keeps compact SQLite copies of the platform and station
  databases (no music).
- **Operations view.** Real server resources (CPU, RAM, disk and per-station
  breakdown), shared/per-station service states, separated domain/DNS/TLS/
  page/API/broadcast monitoring that works with zero stations, and backup
  policy/estimates. One owner-configured persisted system disk reserve
  (default 3 GiB, minimum 512 MiB enforced fail-safe, editable in the
  «Платформа» tab, applied to every station immediately) protects the VPS and
  Adminbot; the upload dialog shows the shared disk state (total, used,
  available for upload and reserve, plus in-flight reservations), warns when
  selected files exceed the currently available volume and reports the
  concrete available amount on 507, while the backend ledger enforces the
  reserve atomically across parallel uploads, multipart/staging, replacements,
  exports and backups. Automatic and manual domain monitoring share one
  collector; zero, stopped or faulty stations do not mark the domain
  unavailable. The owner broadcast summary counts all ready stations including
  hidden ones and separates declared runtime status from a lightweight stream
  probe; the public catalog still returns only visible stations.
- **Media library (per station).** Batch drag-and-drop upload with per-file
  progress, Mutagen tags, embedded covers, Unicode-safe metadata, search/sort/
  paging and FFmpeg decode validation. MP3, FLAC, OGG and M4A are accepted.
  Duplicate SHA-256/tag matches require an explicit save-copy/skip/replace
  decision; nothing is silently overwritten. Each station has an independent
  library, files, covers, exports and system playlist «Вся медиатека» — equal
  names or hashes in two stations are separate files.
- **Quiet media enrichment.** Incomplete tracks (missing display title/artist
  or a real local cover) get background enrichment without blocking upload,
  playback or the browser: a durable per-station queue uses MusicBrainz,
  Cover Art Archive and optional Chromaprint/AcoustID (`fpcalc`), fills only
  missing data on an unambiguous match, and otherwise keeps a compact
  proposal reachable from one icon in the track row. The comparison window
  supports independent tags/cover choices, cover-only, tags-only, explicit
  dismissal and manual re-search; complete tracks are skipped before any
  request and never modified. AcoustID configuration is server-side with an
  encrypted owner key, optional per-station own keys and shared-key
  inheritance enabled out of the box on server-side policy toggles (owner or
  station can disable it); no user onboarding, registration or separate
  confirmation step is required. Settings expose only compact switches and
  masked key actions. See [`docs/MEDIA_LIBRARY.md`](docs/MEDIA_LIBRARY.md).
- **Keyboard search in long selectors.** Time zones and long dynamic lists
  (playlists, stations, backups) use one reusable searchable combobox with
  local Unicode-aware filtering, full keyboard/touch/mobile-safe-area support
  and preserved existing form semantics; short selects remain unchanged.
- **Truthful deletion and preview.** Removing a track marks it unavailable
  immediately with durable `pending_delete_reason`/`at`/`mode` and removes it
  from active library views, playlists, future queue positions, exports and
  counters; physical purge waits for confirmed engine release and completes
  after stop, startup, scheduler ticks, sync or retry. `mode=now` switches a
  current track safely or reaches silence (including a single-track repeat),
  and responses distinguish `deleted`/`pending`/`pending_reason`/`file_removed`.
  Station delete preview separates active tracks, pending files/bytes, music,
  covers, database, preserved backups and real occupied bytes, reads the
  station DB through the shared private SQLite snapshot helper (copies the
  main DB and optional WAL into a private temp directory after verifying stable
  source identity; source files are never opened by SQLite and no foreign
  WAL/SHM sidecars are created), failing closed on partial/symlink/journal
  states; reports `null`/unknown on read errors (never `0`) and rejects stale
  targets or active backups with 409;
  delete-dialog, library, playlist, queue, overview, station counts and cache
  refresh from the server outcome. During station deletion and its open
  error/retry dialog the UI pins the station context across hidden tombstones
  (`deleting=1`) and 404s, shows an honest error/retry with a 120 s client
  timeout, processes fresh previews/revisions on retry, and only clears scoped
  onboarding/session state after a server-confirmed success.
- **Editing, replacement, downloads and exports.** Display metadata and custom
  covers live in SQLite without touching source audio; replacement validates
  audio before switching and retains the old version while in use. Single
  downloads, selected files, playlist or whole-library ZIP exports with
  `playlist.m3u8` run as snapshotted background jobs with honest missing-item
  reporting.
- **Public queue.** `GET /api/public/stations/<slug>/queue` exposes only the
  read-only planned upcoming positions (not the current track) with title,
  artist, duration and cover URL. Reading it never refills, rebuilds, shuffles
  or mutates the server queue, advances history or consumes QRNG; a stopped
  station returns `stopped:true` and an empty list. The gateway allows only the
  canonical station-scoped path, rewrites cover URLs for the requested origin,
  applies the public-origin policy and sets `Cache-Control: no-store`.
- **Playlists, rotation, queue and schedule.** Playlist ordering/covers,
  shuffle/repeat, sequential/by-count/random rotation, engine queue with
  play-now/play-next inserts and source switches, weekly schedule in the
  station's IANA timezone with overnight rules and priorities, played history
  and manual overrides. Mode/override/schedule/rotation/playlist mutations
  require the current `state_revision` (missing/invalid 422, stale 409
  `stale_state` before side effects) and return factual `engine_synced`/
  `application` (`pending` while an active playback operation is
  preparing/recovering; `error` with `engine_sync_failed` only for terminal
  failure)/`state_revision`; settings, defaults, ANU and primary changes report
  `runtime_apply`/`apply_results` honestly and can be retried without editing
  via assigned-admin `POST .../config/apply` (bitrate restart only that station;
  a stopped station never starts) or owner effective-settings apply, and
  rotation refresh/conflict plus deleted-station/revoked-audio closure are
  handled in the UI; a server rollback/restore is accepted without stopping
  public live polling/SSE updates, and the rollback barrier is raised in both
  public-first and admin-control-first order via `server_time` in
  `/api/admin/station/state` (revision-ceiling fallback when `server_time` is
  absent). The backend owns programming; Liquidsoap only plays the prepared
  requests and reports real track starts through `on_track`.
- **DNS resilience.** BIND 9 Hidden Primary holds the zone; DNSHE delegates it
  to independent secondaries le_dns and 1984 Hosting; DuckDNS is a separate
  reserve origin. Domain/DNS, HTTPS/certificate, providers, Hidden Primary and
  per-stream availability are shown separately. Both domains point to the same
  VPS; DNS/origin resilience is not a second physical server. Platform domain
  monitoring runs automatically and on demand through one collector with zero
  stations, checking the public page, API and station broadcast state separately
  from DNS and HTTPS/certificate health.

## Canonical URL layout

| Purpose | Path |
| --- | --- |
| Common public player | `/` |
| Station public player | `/<slug>/` |
| Direct MP3 | `/<slug>/radio.mp3` |
| M3U / PLS playlist | `/<slug>/radio.m3u`, `/<slug>/radio.pls` |
| Public station list | `/api/public/stations` |
| Public station data | `/api/public/stations/<slug>/...` |
| Public station queue | `/api/public/stations/<slug>/queue` |
| Origin roles bootstrap | `/origins.json` |
| Station admin panel | `/admin/stations/<slug>/...` |
| Unified settings | `/admin/settings` (tabs `/admin/settings/station`, `/admin/settings/admins`, `/admin/settings/platform`; legacy `/admin/platform`, `/admin/admins` redirect) |
| All accessible stations | `/admin/all-stations` (also in the station switcher) |
| Invitation / password reset pages | `/invite/<token>`, `/reset/<token>` |

Slug rules: lowercase Latin letters, digits and hyphens, 1–32 characters, no
leading/trailing hyphen; service words (`api`, `admin`, `assets`, `invite`,
`static`, `platform`, etc.) are reserved. Changing a slug is atomic, changes all
generated links immediately, does not move data or change the Icecast mount, and
stops serving the old slug (unknown slugs return 404, never another station).
The old single-station paths are intentionally not registered.

## Architecture

```mermaid
flowchart LR
  Browser["Browser: public player / station panel / platform panel"] --> Caddy["Caddy: HTTPS on both origins, /origins.json"]
  Players["External players: VLC, mobile, Minecraft World Radio"] --> Caddy
  Caddy -->|"/api/*, /origins.json, /<slug>/radio.*"| Gateway["Platform gateway FastAPI 127.0.0.1:8100 (vdradio, ProtectSystem=strict, NoNewPrivileges)"]
  Caddy -->|"static SPA: /, /<slug>/, /admin/*"| SPA["React build"]
  SPA -->|"API calls"| Gateway
  Gateway --> PDB[("Platform SQLite: accounts, ACL, registry, defaults, backups, quota ledger")]
  Gateway -->|"authenticated loopback proxy + effective settings + engine lifecycle IPC"| A["Station A backend 127.0.0.1:8201+"]
  Gateway -->|"authenticated loopback proxy"| B["Station B backend"]
  Gateway -->|"stream /<slug>/radio.mp3"| Icecast["Shared Icecast 127.0.0.1:8101"]
  A --> ADB[("Station A SQLite, media, covers")]
  B --> BDB[("Station B SQLite, media, covers")]
  A -->|"prepared queue + vd_sync"| LA["Liquidsoap A"]
  B -->|"prepared queue + vd_sync"| LB["Liquidsoap B"]
  LA -->|"MP3 /s-st_<A>.mp3"| Icecast
  LB -->|"MP3 /s-st_<B>.mp3"| Icecast
  Icecast --> Listeners["Listeners"]
  Gateway -->|"shared QRNG: ANU -> LfDR -> SystemRandom"| QRNG["Encrypted ANU keys, quota ledger"]
  Gateway -->|"HMAC UNIX socket /run/vanilla-dream-radio/provision.sock"| Worker["vanilla-dream-radio-provision.service (root, outside gateway mount namespace)"]
  A -->|"per-station HMAC engine lifecycle IPC"| Gateway
  Worker -->|"validated fixed argv"| Lifecycle["root vd-stationctl -> systemd templates, /etc, accounts"]
  DNSHE["DNSHE delegation"] --> Secondaries["le_dns / 1984 Hosting secondaries"]
  BIND["Hidden Primary BIND 9"] -->|"AXFR/IXFR + NOTIFY"| Secondaries
  DuckDNS["DuckDNS reserve origin"] --> Caddy
```

The gateway owns accounts, sessions, CSRF, ACL, invitations, the station
registry, slug routing, defaults/overrides, shared QRNG, station lifecycle,
backups/resources and DNS monitoring. It runs as unprivileged `vdradio` with
`ProtectSystem=strict` and `NoNewPrivileges=yes`; it has no effective sudo and
cannot write `/etc`, systemd units or user accounts. Station lifecycle,
provisioning and Icecast mount synchronization are delegated over the local UNIX
socket `/run/vanilla-dream-radio/provision.sock` (directory `0750 root:vdradio`,
socket `0660 root:vdradio`) to the separate root
`vanilla-dream-radio-provision.service` outside the gateway mount namespace.
Messages are newline-delimited JSON authenticated with an HMAC-SHA256 token
derived from the platform secret, restricted to a fixed action allowlist and
peer-checked; the worker validates IDs/ports/names and invokes the root-owned
`vd-stationctl` helper with fixed argv (never a shell or arbitrary paths). The
worker writes only the account database files, its own station/systemd config
trees, station/runtime data and socket; the platform registry/secret under
`/var/lib` are read-only to it. In platform mode a station backend never runs
mutating `systemctl` itself: it sends fixed engine actions to the gateway
internal lifecycle endpoint, which delegates to the same root worker; platform
and station `desired_state` stay synchronized and readiness is confirmed by
engine socket, queue ACK, mount and real audio. Each
station runs the existing FastAPI station runtime with one worker on a loopback
port, its own SQLite database, directories, Unix user, systemd units and
Liquidsoap config. Station data directories are `2770` (setgid)
station-user:`vdradio` and station files/databases are `0660` with other=0, so
the gateway group can read previews/backups while stations remain isolated;
platform DB/secret stay `0750`/`0600`. Existing station trees are normalized in
place by update/migration without stopping the broadcast; previews, backups,
recovery and deploy read-only opens use the private SQLite snapshot helper
(`backend/app/sqlite_snapshot.py`): the source DB is copied (with WAL when
present) to a private temp directory with stable source-identity checks and
never opened by SQLite, so gateway/root readers never create `-wal`/`-shm`
files in station directories. The backend owns programming: library membership, playlists,
pass cycles, shuffle/repeat, rotation, schedule, overrides, queue and history
live in the station's SQLite and Python; Liquidsoap only decodes/encodes prepared
requests and reports actual starts. See [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md)
and [`docs/PLATFORM.md`](docs/PLATFORM.md).

### Stack and versions

| Area | Components |
| --- | --- |
| Release | `2.2.1` (`VERSION`, `backend/app/__init__.py`, `frontend/package.json`) |
| Backend | Python 3.12, FastAPI 0.165, Uvicorn 0.54, httpx 0.28.1, SQLite (station schema 9, platform registry schema 1), Mutagen 1.48, Pillow 13, python-multipart 0.0.34, tzdata 2026.6 |
| Audio / edge | Ubuntu 24.04, Icecast 2.4 (validated per-mount credentials with SIGHUP reload), Liquidsoap 2.2 (validated 2.2.4), FFmpeg, Chromaprint (`fpcalc` via `libchromaprint-tools`), Caddy, systemd |
| Frontend | React 18.3, TypeScript 5.7, Vite 6, React Router 6.28, lucide-react 0.469, Node.js 22 for build/tests |
| Tests | pytest 9.2, httpx 0.28, Vitest 3.2, Playwright 1.64, isolated Python/Node flows |
| DNS / ops | BIND 9 Hidden Primary, le_dns, 1984 Hosting, DuckDNS reserve, DNSHE tooling, systemd timers |

Exact pins are in `backend/requirements.txt`, `backend/requirements-dev.txt`
and `frontend/package-lock.json`. Runtime uses `VD_*` environment variables.
Production configuration lives in `/etc/vanilla-dream-radio/env`; deployment
adds missing platform keys (`VD_PLATFORM_DB`, `VD_PLATFORM_DATA_DIR`,
`VD_PLATFORM_PROVISION_SOCKET`, etc.) without overwriting existing DNS or origin
settings. The shared deployment master token is no longer sent to stations;
each station and the provisioning worker use HMAC tokens derived from the
platform secret. See [`docs/PLATFORM.md`](docs/PLATFORM.md) for every platform
variable.

## Quick start

Local development needs no production credentials, audio engine or root
provisioning. Production is native systemd on Ubuntu 24.04; Docker/WSL is only
a development environment (there is no Dockerfile or Compose file).

Requirements: Linux shell, Python 3.12, Node.js 22 with npm, FFmpeg, Git.

```bash
python3.12 -m venv .venv
.venv/bin/pip install -r backend/requirements-dev.txt
cd frontend && npm ci && cd ..

# Minimal local platform gateway (zero stations is a valid state)
DEV="$PWD/.tmp/dev"; mkdir -p "$DEV/stations"
export VD_PLATFORM_DB="$DEV/platform.db"
export VD_PLATFORM_DATA_DIR="$DEV/stations"
export VD_PLATFORM_BACKUPS_DIR="$DEV/backups"
export VD_PUBLIC_BASE_URL="http://127.0.0.1:8100"
export VD_SECURE_COOKIES=0
printf '%s\n' 'change-me-locally' > "$DEV/owner-password"
.venv/bin/python deploy/migrate_v2.py init-fresh --platform-db "$DEV/platform.db" \
  --owner-username owner --admin-password-file "$DEV/owner-password"
cd backend
../.venv/bin/python -m uvicorn app.platform_main:app --host 127.0.0.1 --port 8100
```

The gateway answers API requests on `127.0.0.1:8100` (`GET
/api/public/stations` returns an empty station list and is a valid state). In a
second terminal start the Vite dev server, which proxies `/api` and SSE to the
gateway, then open `http://127.0.0.1:5173/` for the public player and
`http://127.0.0.1:5173/admin` to log in:

```bash
cd frontend && npm run dev    # http://127.0.0.1:5173
```

Vite's default proxy covers `/api` and the legacy `/radio.*` paths; canonical
`/<slug>/radio.*` stream routing is served by Caddy on the deployed stand. In
this minimal zero-station setup there is no root provisioning worker; station
creation requires either the production `VD_PLATFORM_PROVISION_SOCKET` worker or
the local/unit-test `VD_PLATFORM_RUNTIME_COMMAND` fallback, and otherwise the
API returns an honest error and rolls back. The minimal run shows stopped/
engine-off states and does not start systemd stations or real audio. Full
multi-station audio requires the isolated Linux host stand with systemd,
Liquidsoap and Icecast described in [`docs/DEVELOPMENT.md`](docs/DEVELOPMENT.md)
and [`docs/RUNBOOK.md`](docs/RUNBOOK.md).

## Testing

```bash
cd backend && ../.venv/bin/python -m pytest -q
cd frontend && npm run typecheck && npm run test:unit && npm run build
cd frontend && npm run test:e2e    # Playwright against tests/mock-server.mjs
```

Backend tests use temporary data and simulated engine/service boundaries; no
production credentials or running station are needed. Platform tests live in
`backend/tests/test_platform_*.py`; station-runtime, migration and deploy checks
are in `test_network08_runtime.py`, `test_network08_deploy.py` and
`test_deploy_update.py`. Playwright uses a local mock server, needs Chromium
(`npx playwright install chromium`) and a free port 4199; it is not proof of
real audio or multi-station production provisioning. Real-engine checks use the
isolated host stand and are described in
[`docs/DEVELOPMENT.md`](docs/DEVELOPMENT.md); local verification records live in
[`tests/evidence/release-2.2.1.md`](tests/evidence/release-2.2.1.md),
[`tests/evidence/release-2.2.0.md`](tests/evidence/release-2.2.0.md),
[`tests/evidence/release-2.1.4.md`](tests/evidence/release-2.1.4.md) and the
POLISH-16 audits/implementation notes in
[`tests/evidence/polish-16/`](tests/evidence/polish-16/) (owner mandate and
contract: [`plans/VD-RADIO-POLISH-16.md`](plans/VD-RADIO-POLISH-16.md)); earlier
onboarding, release acceptance records and UI screenshots remain under
`tests/evidence/`.

## Deployment, migration and rollback

Production targets Ubuntu 24.04 with systemd, Caddy, Icecast, Liquidsoap,
FFmpeg and Python 3.12. The gateway runs as `vanilla-dream-radio-api.service`
(`app.platform_main:app`, loopback port 8100) as unprivileged `vdradio` with
`ProtectSystem=strict` and `NoNewPrivileges=yes`. Station lifecycle and
provisioning are executed by the root
`vanilla-dream-radio-provision.service` outside the gateway namespace over the
authenticated `/run/vanilla-dream-radio/provision.sock` (HMAC-SHA256 from the
platform secret, strict action allowlist, `SO_PEERCRED`). That worker calls the
root-owned `vd-stationctl` fixed-argument helper (also usable by a root operator
for recovery). Each station has its own `vanilla-dream-radio-station@<id>.service`
and `vanilla-dream-radio-liquidsoap@<id>.service`; the shared
`vanilla-dream-radio-icecast.service` is not restarted for ordinary station
operations. Its config is applied with SIGHUP, and each mount authenticates its
station with unique per-mount source credentials (legacy shared credentials are
rotated on refresh/update).

Fresh installation starts with the gateway, the root provisioning worker, shared
Icecast and zero stations:

```bash
sudo bash deploy/install.sh --sha <git-commit> \
  --admin-password-file <path-to-owner-password-file>
```

An existing 1.5.1 installation is migrated by the same script or a staged
update. `deploy/migrate_v2.py` moves the old database/media into an isolated
station directory without duplicating music, preserves tracks, playlists,
queue/cycles, history, schedule, desired state, settings, origins and ANU/quota,
copies the existing password hash/salt into the owner account (default
`Henry-Case-dev`, no password disclosure or reset), sets slug `vanilla-dream`,
invalidates old single-admin sessions, stores platform defaults/global ANU key
and writes a rollback manifest. Migration is idempotent and refuses unsafe or
ambiguous states:

```bash
sudo python3 deploy/migrate_v2.py check
sudo python3 deploy/migrate_v2.py migrate --dry-run
sudo python3 deploy/migrate_v2.py migrate
sudo python3 deploy/migrate_v2.py rollback-manifest <manifest-path> [--force]
```

Updates stage `releases/<sha>` with their own virtualenv, build the React frontend
locally, verify the artifact, back up existing databases/configuration, install
and restart `vanilla-dream-radio-provision.service`, wait for its socket,
migrate if needed, refresh per-station config/credentials, restart only affected
station processes, validate Caddy, always send Icecast SIGHUP after applying its
config (and again after station refresh), and roll back release, frontend,
configuration, worker, Icecast reload and a deploy-performed migration on
failure while verifying Adminbot and radio endpoints. A failed rollback gate keeps the API
stopped and names the pre-deploy backup instead of starting an incompatible
release. On a workstation with configured SSH access, `pwsh deploy/deploy.ps1`
builds the frontend, pushes `main` and runs the staged release script; on the
host run the staged release's own `releases/<sha>/deploy/update.sh` per the
runbook. There is no `deploy.sh`.

The daily `vanilla-dream-radio-backup.timer` runs the compact infrastructure
backup (`deploy/backup_v2.py`) of the platform database and every station
database only (no music/covers), WAL-aware and integrity-checked, with
permission-restricted copies.
User-facing station backups are configured in the «Платформа» tab (`/admin/settings/platform`) and are off by
default. Caddy routes `/api/*`, `/origins.json` and `/<slug>/radio.{mp3,m3u,pls}`
to the gateway, serves the SPA elsewhere, and returns 404 for legacy root audio
paths; internal API paths are never exposed. Operations, diagnostics, provisioning, backup/
restore, migration, deploy/rollback and DNS procedures are in
[`docs/RUNBOOK.md`](docs/RUNBOOK.md) and [`docs/DNS.md`](docs/DNS.md).

## Repository structure

```text
backend/       Station runtime (app.main) + platform gateway (app.platform),
               shared QRNG/auth helpers, schema and pytest suite
frontend/      React/TypeScript public player, station/platform admin panel,
               unit and Playwright tests
radio/         Liquidsoap script and legacy Icecast template (station mounts are
               rendered from deploy/icecast.xml.template)
deploy/         install/update, migration v2, root provision_worker, stationctl/
               station provision, compact backup v2, systemd units, Caddy, DNS/BIND
docs/          platform, architecture, development, media library, public
               interfaces, runbook, DNS
tests/         isolated flows and release acceptance evidence
```

## Documentation

| Document | Contents |
| --- | --- |
| [`docs/PLATFORM.md`](docs/PLATFORM.md) | Platform gateway, registry schema, ACL/sessions, inheritance, QRNG/logos, backups, migration, security boundaries |
| [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) | Gateway/station topology, isolation, queue/engine contract, state, cycles, media pipeline, failures, deployment |
| [`docs/DEVELOPMENT.md`](docs/DEVELOPMENT.md) | Docker/WSL, local gateway and station config, commands, test suites, host stand |
| [`docs/MEDIA_LIBRARY.md`](docs/MEDIA_LIBRARY.md) | Per-station media isolation, import formats, duplicates, replacement, metadata/covers, deletion, exports |
| [`docs/PUBLIC_INTERFACES.md`](docs/PUBLIC_INTERFACES.md) | Canonical station-scoped URLs, public API/SSE, origins/fallback, auth/internal boundaries |
| [`docs/RUNBOOK.md`](docs/RUNBOOK.md) | Units incl. root provisioning worker/socket, migration, backup/restore, deploy/rollback, Icecast reload, Caddy, diagnostics |
| [`docs/DNS.md`](docs/DNS.md) | Hidden Primary, delegation, providers, renewal, monitoring |
| [`CHANGELOG.md`](CHANGELOG.md) | Full release history |
| [`plans/VD-RADIO-POLISH-16.md`](plans/VD-RADIO-POLISH-16.md) | 2.1.4 owner mandate, STATE/ACCOUNTS/TEXT/PLAYERBAR audit and contracts |
| [`tests/evidence/`](tests/evidence/README.md) | Acceptance summaries and reproducible checks |

## Screenshots

Illustrative screenshots from an earlier single-station release (the public
address shown is the legacy DuckDNS origin; the current primary is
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

- Several stations can run on one VPS with isolated Unix users, processes,
  SQLite databases, directories, media libraries and Icecast mounts. Each
  station encodes its own MP3 stream; there is no per-listener transcoding,
  HLS, extra bitrate ladder or public write API.
- No public registration, payments or listener accounts. Access is invitation
  based; roles are owner and admin (with optional station-creation permission).
  Users are managed by the owner. The first-broadcast guide is a UI aid for new
  accounts without stations: skip/completion is stored only in the browser
  (`localStorage`, scoped by account and immutable station ID) and is not
  synchronized across devices or treated as a source of rights or broadcast
  state. Release 2.2.0 adds quiet background metadata/cover enrichment with a
  durable worker, MusicBrainz/Cover Art Archive/AcoustID adapters, explicit
  AcoustID key inheritance policy, compact library proposals and a unified
  keyboard-searchable long-selector control. Live AcoustID/providers and the
  production negative/positive acceptance controls are recorded in
  [`tests/evidence/release-2.2.0.md`](tests/evidence/release-2.2.0.md);
  earlier 2.1.4 production acceptance remains in
  [`tests/evidence/release-2.1.4.md`](tests/evidence/release-2.1.4.md).
  AcoustID shared user-key inheritance is enabled by default through the
  platform policy toggle and encrypted server-side keys (no per-user AcoustID
  registration or confirmation step) and can be disabled globally or per
  station; metadata search via MusicBrainz/Cover Art Archive and per-station
  own keys remain available.
  Release 2.2.1 activates shared AcoustID inheritance out of the box (removing
  the internal confirmation blocker), fixes real AcoustID response parsing and
  conservative matching/transient retries, separates ANU key status from
  monthly quota exhaustion with quota usage/reset date/fallback source and
  honest UI states, and keeps the platform limiters and provider fallback
  (ANU → LfDR → SystemRandom) intact. Read-only gateway/root database previews,
  backups and recovery now use private SQLite snapshots so they cannot create
  foreign WAL/SHM sidecars in live station directories. Production 2.2.1
  acceptance (real CC-track AcoustID recognition, ordinary-user scenario,
  inheritance opt-out/global toggle/own-key priority, ANU provider quota/fallback
  evidence, main-station read-only negative control and cleanup) is recorded
  in [`tests/evidence/release-2.2.1.md`](tests/evidence/release-2.2.1.md); the
  earlier 2.2.0 acceptance remains in
  [`tests/evidence/release-2.2.0.md`](tests/evidence/release-2.2.0.md).
- Automatic user backups are off by default. A full backup copies audio and can
  consume significant disk space; free-space checks are real, not a guarantee
  against external disk use. Infrastructure database backups exclude music by
  design.
- Migration to 2.0.0 intentionally breaks old single-station URLs; external
  players must be updated once to `/<slug>/radio.mp3` (or M3U/PLS). The old
  first station has no special privileges or fallback routing. Domain roles are
  explicit (`https://vanilla-dream.cc.cd` primary, DuckDNS reserve); changing the
  primary is an owner selection within the configured allowlist.
- No SLA or high availability: one VPS/one shared Icecast remains a single
  point of failure for all streams; DNS and reserve origins improve
  name/address resilience only, and third-party players may cache the primary
  address without switching automatically.
- DNSHE, le_dns, 1984 Hosting and DuckDNS are external dependencies; monitoring
  and renewal timers report real state but cannot prevent provider outages.
- Quantum entropy is opportunistic: ANU requires a key and quota, LfDR is an
  external free service, and `SystemRandom` is the final fallback. Logos use the
  same chain; no quantum guarantee is claimed when a fallback serves a request.
- The complete global recovery executor relies on systemd; environments
  without systemd (for example Docker development containers) can validate the
  APIs, tests and UI but cannot exercise the live recovery oneshot itself.
- The release version lives in `VERSION` and `CHANGELOG.md`; the repository
  branch/candidate and deployed production commit can differ. See Git tags,
  GitHub Releases when published, and `tests/evidence/`.

## Change history and licence

See [`CHANGELOG.md`](CHANGELOG.md) and GitHub Releases/tags.

No licence is granted for this source. All rights reserved by the author.
