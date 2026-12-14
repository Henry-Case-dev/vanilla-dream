# Architecture

Companion documents: [README](../README.md) ·
[Development](DEVELOPMENT.md) · [Media library](MEDIA_LIBRARY.md) ·
[Public interfaces](PUBLIC_INTERFACES.md) · [Runbook](RUNBOOK.md) ·
[DNS](DNS.md).

## Data flow

```
Browser / VLC / Minecraft World Radio
        │  HTTPS / HTTP (only entry point)
        ▼
      Caddy ──────────────► /radio.mp3 ──► Icecast 127.0.0.1:8101
        │                                   ▲  one encoded MP3 stream
        ├──────────────► /api/* ──► FastAPI 127.0.0.1:8100
        │                                   │  writes engine-queue.txt,
        │                                   │  sends `vd_sync` over a UNIX socket
        │                                   ▼
        └──────────────► static frontend   Liquidsoap (unprivileged)
                                            │  request.queue + on_track
                                            └─ POST /api/internal/engine/track-start
```

The backend never touches audio: it decides *what* should play and Liquidsoap
decides *how* it is decoded and encoded. Every listener receives the same stream.

## Components

| Component | Responsibility |
| --- | --- |
| `backend/app/queue_engine.py` | source resolution (override → schedule → rotation → default playlist → all library), actual/planned pass model, repeat modes, manual positions, generation and confirmation of the prepared window, playlist rotation (sequential / by-count / random) with persisted counters, pass remainder, engine queue file and per-position symlinks |
| `backend/app/randomness.py` | one-shot ANU/LfDR buffers and the ANU → LfDR → local shuffle chain, quota/backoff, safe ANU status |
| `backend/app/scheduler.py` | weekly rules in the station timezone, overnight windows, priorities, overrides with expiry |
| `backend/app/station.py` | desired state vs unit state vs stream availability, duration snapshot of the running instance, allow-listed systemctl calls and bounded recovery |
| `backend/app/media.py` | streaming upload, SHA-256 dedupe, Mutagen tags, cover extraction, concrete file-version holds, safe delete |
| `backend/app/uploads.py` | two-phase import, duplicate decisions, replace and batch membership changes |
| `backend/app/exports.py` | per-job archives, independent download leases, versioned snapshots, honest missing-item reporting |
| `backend/app/liquidsoap.py` | engine queue file + `vd_sync` command, full/partial ACK parsing, skip, honest error reporting |
| `backend/app/icecast.py` | listener/bitrate statistics, `stats_unavailable` when Icecast cannot answer |
| `backend/app/api_public.py` | read-only now-playing/history/SSE/covers and M3U/PLS endpoints |
| `backend/app/api_admin.py` | session-protected panel API for media, playlists, rotation, schedule, queue, station, settings, DNS and QRNG state |
| `backend/app/api_internal.py` | localhost + token-protected engine callbacks and health/status |
| `backend/app/auth.py` | single-admin scrypt password, server sessions, cookies, CSRF and login rate limiting |
| `backend/app/public_origins.py` | configured HTTPS origin pool, Host validation and public-read CORS policy |
| `backend/app/dns_status.py`, `dns_probes.py`, `dnshe.py`, `dnshe_renew.py` | DNS/HTTPS/certificate/provider observations and DNSHE renewal state |
| `frontend/src/` | React/TypeScript public player and admin panel (built into static assets) |
| `radio/liquidsoap.liq` | playback, MP3 encoding, track-start reporting, silence fallback |

## State model

`desired_state` (`playing|stopped`) is stored in `settings`. Actual state is
computed on every read:

| State | Condition |
| --- | --- |
| `off` | desired state is stopped |
| `starting` | unit active, mount missing for less than 30 s |
| `on_air` | mount present and a current track is known |
| `no_music` | mount present, nothing playable in the queue |
| `reconnecting` | unit active, mount missing for more than 30 s |
| `error` | unit failed or restarted too often |

A rule can never start a station the owner stopped.

## Queue contract (1.4.0)

Three facts stay separate and are never substituted for each other:

1. **Intention** — `desired_state`, the permanent source and the logically
   calculated queue live in SQLite.
2. **Applied** — the ordered prepared window the engine has confirmed, with each
   position id, track id, audio version and engine instance. `applied` is only
   reported after a full ACK for exactly that window.
3. **Actual** — the instance that really started, identified by the position id
   and file version reported through `on_track`.

`sync_engine` takes the snapshot and writes the engine file under the queue lock,
performs the socket call outside every lock and transaction, then re-acquires the
lock and rejects the result if the revision, engine instance or prepared signature
changed meanwhile. A full ACK applies the window; a partial ACK keeps the user's
intention, never clears a working queue, and is retried. An unchanged confirmed
signature is not sent to `set_queue` again regardless of elapsed time. Callback
correlation records which position/version was handed to the engine, so a late
event from another instance, order or file version cannot rewrite the current
track or duplicate history.

## Queue positions

Each generated position is a row in `queue_positions` with a stable UUID. Before a
position is prepared for the engine the backend creates a symlink
`/run/vanilla-dream-radio/queue/<uuid>.mp3` to the real audio file and writes that
path into `engine-queue.txt`; Liquidsoap plays the symlink and reports the exact
`filename` back through `on_track`. "Current track" is therefore an observed fact,
not an estimate, and it survives renames inside the music directory. (The
`annotate:` request protocol cannot be used: Liquidsoap 2.2.4 rejects it for a
non-root user.) Future positions, including ones already prepared by the engine,
are editable; only the running instance is not. A position removed from the
desired queue is released separately from the actual engine instance, so an
already started track is not reported as nonexistent.

## Station modes (1.2.0)

The station has one explicit mode. `playlist` mode plays the permanently selected
playlist (`selected_playlist_id`, «Вся медиатека» on a fresh install); `auto` mode
resolves the source from the schedule, then rotation, then the default playlist,
then the system playlist. A normal playlist choice changes the mode and the
selected playlist — it does not create a manual override. Overrides exist only for
an explicit temporary action (one track, until a time, until the next schedule
change, until cancelled) and never replace the mode.

A switch writes the new state, rebuilds and confirms the engine queue, and only
then moves the playback (`now`) or schedules it for the end of the current track
(`next`, stored as `pending_source`). Every state change bumps `state_revision`, so
a late result cannot roll the station back to an older selection.

The engine instance is identified by the liquidsoap unit's start timestamp: a
backend-only restart keeps `prepared` positions, an engine restart resets them and
resyncs. `vd_sync` names every accepted and rejected position, so the backend never
reports an unplayable request as prepared.

## Cycles, shuffle and repeat

Each source keeps its cycle in `settings` (`_cycle:<source key>`): the ordered
track ids of the actual pass, the not-yet-started remainder, the cycle number,
started ids, explicit exclusions and the Repeat One target. The actual pass and
the planned next pass are distinct: planning the next pass does not close the
current one, and a prepared next pass is never presented as already playing.
Already started tracks never return to the same pass. A repeated file version
under the same track id is the same composition; a confirmed independent copy is
a different one.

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

The pass remainder (`GET /api/admin/queue/remainder`, also embedded in the queue
snapshot) is a read-only projection of unstarted automatic positions. It excludes
visible queue rows, manual inserts and the planned next pass, and never shuffles
or consumes entropy.

## Quantum randomness (1.4.0)

The existing shuffle uses one chain: ANU (valid key and reachable) → LfDR → local
OS PRNG. It is not a new mode; a saved Shuffle Off stays off. Each source owns a
small independent one-shot buffer; bytes are removed atomically by exactly one
operation and are never reused, logged, stored in SQLite or mixed with another
source. One shuffle operation is pinned to one source: if that source fails
mid-operation, the partial result is discarded and the permutation restarts from
the original list on the next source. ANU has a persisted monthly request quota;
401/403, 429 and timeouts use bounded backoff and a circuit breaker without
permanently pinning a fallback.

`randomness.shuffle_many` implements Fisher–Yates with unbiased rejection
sampling directly over the bytes; the data is never used as a seed. It is called
for every real track permutation (new pass, repeat, replenishment, enabling
shuffle, one-off «Перемешать», initial Repeat One with shuffle, rotation and
schedule sources). Shuffle Off and read-only API calls consume no entropy.

The ANU key is stored server-side and is never returned by
`GET /api/admin/settings/qrng` or any public response. The settings card only
exposes configured/state, quota, last completed source and a bounded error
category. `PUT/DELETE /api/admin/settings/anu` and
`POST /api/admin/settings/anu/check` require admin auth and CSRF; an empty field
keeps the saved key, an explicit disable clears it and its buffer.

## Sources and the system playlist

The station always has a source decision, made in the backend:

1. active manual override (an explicit «В эфир» on a playlist or an override scope);
2. active schedule rule (highest priority, deterministic tie-break);
3. enabled rotation with at least one usable item;
4. the playlist explicitly set as the default;
5. **«Вся медиатека»** — a system playlist that always exists and always contains
   every available track of the library (virtual membership, no duplicated rows);
6. technical silence.

«Вся медиатека» is used when nothing else is configured for the current moment; it
is not a way to ignore a deliberately chosen source. A user playlist that was
chosen but is empty or has finished without repeat is reported as such
(`no_music` with a reason) instead of silently switching to the whole library.
Rotation and the schedule may move to their next eligible item by design.

The system playlist ships with shuffle and repeat-all enabled so a fresh
installation plays music as soon as files exist; the owner can change both, and
the choice persists. It cannot be deleted and its membership cannot be edited —
removing music is done in the library, which immediately updates the playlist.

## Media pipeline (1.1.0)

Upload is two-phase. A received file is streamed to `music/.pending/`, probed with
Mutagen, decoded end-to-end with `ffmpeg` and hashed; if it matches nothing it is
stored as `music/<track_id><ext>` and inserted. Validation is real decoding, not
only headers: a file whose tags parse but whose audio stream does not decode is
rejected (422 `corrupt_audio`), a missing decoder fails closed (503) instead of
accepting the file, and a replacement validates the exact staged bytes before the
old file can be displaced. Decodes run outside SQLite write transactions, at most
two at a time. If it matches an existing record by content (same SHA-256) or by
normalised tags (title+artist, album equal or differing), the file stays pending
with its own id until the owner decides «Сохранить копию» or «Пропустить». A
pending file is invisible to the library, the system playlist, the queue and the
public API. Confirmation is idempotent and creates an independent record
(`duplicate_of`, `duplicate_kind`), never overwriting the original file.

`sha256` is an indexed detection tool, not a uniqueness constraint; ids and
physical paths stay unique. Metadata edits (title, artist, album) and custom
covers live in SQLite and `covers/custom/`, never in the source audio file, and
never restart the engine.

Export is a background job: a single track is streamed (optionally from a
temporary copy with rewritten ID3/APIC, no re-encoding), while a playlist, a
selection or the whole library becomes a `ZIP_STORED` archive under
`state/exports/<job>/` with `<NNN> - Artist - Title.ext` entries and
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

The running instance keeps the duration captured in `playback_state.duration`
when it started. Replacing a 5-minute file with a 2-minute file does not make the
current instance look finished; catalog duration, future positions and downloads
use the new version.

## Public access, DNS and environment

Caddy is the only public HTTP/HTTPS listener; FastAPI and Icecast bind to
localhost only, and Liquidsoap's command socket is a local UNIX socket. Public
routes, origin fallback and authentication boundaries are specified in
[Public interfaces](PUBLIC_INTERFACES.md). A Hidden Primary BIND 9 instance
holds the authoritative zone while le_dns and 1984 Hosting act as independent
secondaries delegated by DNSHE; DuckDNS remains an independent reserve origin.
Monitoring and renewal timers are separate operational processes, not part of
the audio path. Details are in [DNS](DNS.md). Production runs as native systemd
services on a single Ubuntu 24.04 VPS; Docker/WSL is used only as a development
workspace (see [Development](DEVELOPMENT.md)).

## Failure behaviour

- Backend down: Liquidsoap keeps playing the prepared requests. On the next start
  the backend re-reads the engine instance and playback state, reconciles the
  prepared window and history, and warns when the stored track disagrees with the
  Icecast title. A healthy engine is not restarted for a backend-only restart.
- Engine down or hung: the mount disappears or goes stale, the API still works and
  reports `reconnecting`/`error`. Queue reconciliation runs first; a controlled
  restart is bounded, requires a real engine change/suspicion and never loops. A
  station the owner stopped, or an empty source, is not restarted.
- Empty library or queue: the mount stays alive with technical silence and the
  station reports `no_music`.
- Icecast statistics unavailable: the API reports `stats_available: false`
  instead of fake zeros.
- A present mount and fresh metadata are not proof of sound; the backend checks
  actual audio and reports technical silence honestly.

## Deployment (1.4.0)

`deploy/update.sh` stages and verifies the release before switching. Each release
gets its own virtualenv under `venvs/<sha>` and its own `releases/<sha>` tree; the
previous frontend build is backed up and restored on rollback instead of being
overwritten without recovery.
The API is stopped only for the coherent switch, then health-checked. Liquidsoap
is restarted only when the station was active and the engine script or unit
actually changed; frontend-only and backend-only releases leave it alone, and a
stopped station stays stopped. On a failed health check the script restores the
previous release, venv, frontend build and configuration, then verifies the API
and (only if it was touched) the engine. The database is never restored
automatically; migrations are additive and idempotent, so new uploads and edits
are not lost by a rollback.

A rollback must not start a release that cannot handle the live schema. Before
starting the previous release, `update.sh` reads that release's own
`SCHEMA_VERSION` from `releases/<old-sha>/backend/app/db.py` and the actual
`PRAGMA user_version` of the database, and allows the rollback only when both
numbers are equal (or no database exists yet). A database newer than the previous
release, a database older than it, an unreadable database, or a missing/unparsable
`db.py` fail closed: the API stays stopped, nothing is switched back, the
pre-deploy backup path and configuration snapshot are printed, and the operator
chooses between a forward-fix and an explicit database restore. There are no
down-migrations; compatibility is proven by comparing versions, not by guessing.

`deploy/deploy.ps1` does not run the installed `current/deploy/update.sh`: it
fetches the selected commit into `releases/<sha>`, verifies that `HEAD` and
`deploy/update.sh` belong to that commit, and executes that release's own script.
`update.sh` re-execs into the staged script before doing any work and
`install.sh` checks the staged identity before installing; both refuse a staged
SHA mismatch, so an old installed copy cannot silently run old logic.

State is private by default: the state directory is `0750`, the SQLite database
and its `-wal`/`-shm` files are `0600 vdradio:vdradio` (enforced idempotently at
open and by install/update), and the API and backup units run with `UMask=0077`
because the settings table holds the provider key.
