# Media library

This document describes the per-station media library, import, duplicate
handling, replacement, metadata/covers, deletion and export contracts. Storage
layout and runtime configuration are summarized in [`RUNBOOK.md`](RUNBOOK.md)
and [`PLATFORM.md`](PLATFORM.md); queue and playback semantics are in
[`ARCHITECTURE.md`](ARCHITECTURE.md).

## Station independence

In 2.0.0 every station has its own independent library, storage tree and system
playlist:

- Files live under `/srv/vanilla-dream-radio/stations/<station_id>/music/`,
  covers under `.../covers/` (+ `playlists/`), exports under `.../exports/`, and
  the catalog/history in `.../app.db`. There is no shared music directory,
  global deduplication or cross-station reference counting.
- The same file name, SHA-256 hash and tags may exist in two stations as
  separate objects. Replacing, deleting, editing, exporting, restoring or
  backing up in one station never changes files/records of another.
- «Вся медиатека» is the system playlist of exactly that station and contains
  every available track of that station's library. It cannot be deleted or
  edited by membership; deleting music is done in the station library.
- All admin endpoints below are reached through the platform gateway under
  `/api/admin/stations/<slug>/...` (for example
  `GET /api/admin/stations/vanilla-dream/tracks`). The gateway enforces the
  platform session, CSRF token and ACL, then proxies to that station's runtime
  `/api/admin/...` preserving streaming/multipart/Range behavior. Public
  covers/history are exposed only through the canonical station-scoped public
  routes (`/api/public/stations/<slug>/...`).

## Supported media and limits

- Accepted library formats are `.mp3`, `.flac`, `.ogg` and `.m4a`. The public
  stream is always encoded as MP3 by the station's Liquidsoap; source files are
  never transcoded in the library.
- Upload size is controlled by the `max_upload_mb` station setting (default
  300 MB); library quota is controlled by `max_library_gb` (0 means no library
  quota). In platform mode the shared disk ledger uses the persisted owner
  setting `disk_reserve_bytes` (default 3 GiB, minimum 512 MiB, editable in the
  platform settings) as its single authoritative floor; station-local
  `VD_MIN_FREE_BYTES` and `VD_EXPORT_RESERVE_BYTES` are not added on top.
  Incoming multipart bodies, pending files, replacements, covers, exports and
  backups reserve their peak bytes through that ledger (`note_written` returns
  claims as data reaches disk) and fail with HTTP 507 instead of overcommitting.
  The multipart guard keeps the current chunk's claim until the downstream
  multipart parser/handler has consumed that chunk (the next `receive` call or
  handler completion) and releases the residual claim on success, error,
  cancellation or 507; it never counts the same bytes twice.
  In standalone mode without the platform ledger the station-local
  `VD_MIN_FREE_BYTES` floor applies, with `VD_EXPORT_RESERVE_BYTES` as the
  additional local-only reserve for replacement and export staging paths.
- Metadata comes from Mutagen tags and embedded covers. Missing title falls
  back to the file name stem; display metadata can later be edited in SQLite
  without changing the source file.
- Imports, replacements and deletes require FFmpeg for real audio validation.
  Missing FFmpeg fails closed with 503 `audio_probe_unavailable`; it does not
  accept an unverified file.

## Two-phase import

1. `POST /api/admin/stations/<slug>/tracks/upload` streams the file into that
   station's `music/.pending/` (staged, invisible to the library, playlists,
   queue and public API).
2. The staged file is probed for tags/covers, decoded end-to-end with FFmpeg
   (to the null muxer, no stored output) and hashed with SHA-256. Decodes run
   outside SQLite write transactions, at most two at a time per station, so
   uploads cannot starve the broadcast encoder. The timeout is a runaway guard,
   not a short duration cap.
3. A file with valid tags but undecodable audio is rejected with 422
   `corrupt_audio`. Other files in the same batch continue independently.
4. A file with no duplicate match in that station is promoted to
   `music/<track_id><ext>` and becomes visible immediately; its system-playlist
   membership is applied to the current cycle at the next queue application
   (batch imports coalesce additions into one application instead of syncing
   per file).

Upload errors and duplicate decisions are reported per item; a batch can contain
added, pending, replaced, skipped and error entries.

## Duplicate detection and decisions

A matching file is not silently rejected or overwritten. It stays pending with
its own pending id and the station admin reviews the matches in the «Обнаружены
совпадения» dialog. Duplicate checks compare only within the same station:

- **Content match** — identical SHA-256; this always takes precedence.
- **Tag match** — normalized title and artist match, and the normalized album
  matches or is absent on both sides. Matching requires both title and artist
  tags.
- **Possible match** — normalized title and artist match, but the album differs
  or is present on only one side; shown for review.

Pending files are invisible to the library, «Вся медиатека», the queue and the
public API. A decision is one of:

- **Save copy** — creates an independent library record and file in the same
  station. The record is marked with `duplicate_of` / `duplicate_kind` and
  confirmed timestamp; the original is untouched. Confirmation is idempotent and
  safe after retries.
- **Skip** — discards the pending file and its staged cover.
- **Replace** — replaces an existing candidate track (see below). This is
  available only for a non-identical pending file with a matching candidate;
  if multiple candidates exist the admin must choose the target explicitly.

`GET /api/admin/stations/<slug>/uploads/{batch_id}` reports batch progress and
per-item state. `POST /api/admin/stations/<slug>/uploads/{pending_id}/decide`
and `POST /api/admin/stations/<slug>/uploads/batch/{batch_id}/decide` apply
decisions; cancelling a remaining batch (`POST .../cancel`) preserves tracks
that already completed. A pending cover is served from
`GET /api/admin/stations/<slug>/uploads/{pending_id}/cover` for review without
exposing it publicly.

## Replacement semantics

Replacing a track uses a staged copy and a snapshot of the reviewed match within
the same station:

- The target must still match the snapshot (file hash/path and not already
  marked for deletion); a changed match returns 409 `stale_match` with fresh
  candidates. The live track's identity and id stay the same.
- Space for the incoming copy plus the operational floor is reserved first; a
  failure leaves the existing track untouched.
- The replacement file is staged and decoded/validated before the switch. A
  corrupt or missing-FFmpeg replacement fails without displacing the working
  file.
- Display metadata fields (`title`, `artist`, `album`, `genre`) are updated
  from the new file only where the admin had not overridden the previous display
  value; an edited value is preserved. Because there is no historical
  `source_year`, a non-empty year is treated as a user edit and only a blank
  year is filled from the new file. Original tag snapshots (`source_*`) are
  updated for the new file.
- Extracted covers get a fresh unique filename; custom covers are owned by the
  editor endpoints and are not overwritten by replacement. The database switch
  is atomic with the new file and metadata.
- The old file is retained in that station's `retained_files` until no current
  engine instance, prepared queue release, active download lease (`file_holds`),
  export snapshot or unresolved queue sync of that station needs that concrete
  version. Cleanup runs after queue changes and on startup, and never deletes a
  file that a current consumer holds.
- The running instance keeps the duration captured at its start, so replacing a
  long track with a shorter one does not make the current playback appear
  finished; future positions and downloads use the new version.

Replacing or deleting a track in one station never affects another station that
contains the same source file or hash.

## Editing metadata and covers

`PATCH /api/admin/stations/<slug>/tracks/{track_id}` updates display metadata
(`title`, `artist`, `album`, `genre`, `year`).
`PUT /api/admin/stations/<slug>/tracks/{track_id}` applies title/artist/album and
an optional custom cover atomically (`cover_action=keep`, `replace` or
`revert`); the panel editor uses this all-or-nothing form. Source audio files are
never rewritten by the editor. Custom covers live under the station's
`covers/custom/` and are referenced from its SQLite; a custom cover can be
reverted to the extracted original cover, which is kept until then. Display
values are separate from `source_*` values, so the original tags remain
inspectable in the station admin API. Edits do not restart the engine.

Playlist covers are separate: `POST|DELETE
/api/admin/stations/<slug>/playlists/{id}/cover` stores a custom playlist cover
(or falls back to an automatic cover derived from that playlist's station
tracks); playlist deletion removes only its own cover. Track covers are never
touched by playlist operations.

## Deletion

`DELETE /api/admin/stations/<slug>/tracks/{track_id}` accepts `mode=after`
(default) or `mode=now`; `POST .../tracks/bulk-delete` accepts up to 500 ids
with the same modes. Removing a track from a user playlist
(`DELETE .../playlists/{id}/tracks/{track_id}`) only removes the membership
relation; the source file and library track stay untouched.

- Deleting marks the track unavailable immediately and removes it from the
  station's playlists and future/prepared queue positions; «Вся медиатека» of
  that station updates membership automatically. A pending-delete row is
  excluded from active lists, track ids, playlist/system-playlist counts,
  queue, exports, counters and the storage page. It keeps `playback_state`
  history as a historical record only.
- `mode=after` lets the current instance finish; physical removal is deferred
  until the engine has released it and queue sync is confirmed. `mode=now` on a
  playing current track switches to the next available track after the new
  queue is confirmed, or goes to silence when nothing follows, then purges when
  safe. `pending_delete_reason`/`pending_delete_at`/`pending_delete_mode` are
  stored durably in the station DB; the reason is refreshed on every cleanup
  pass (current track, future queue position, unresolved queue sync, file
  lease, export snapshot, retained version, unlink/cover cleanup failure,
  outside-library path).
- If a single-track repeat source is deleted it never loops/re-queues the same
  deleted track: the source is empty and the engine reaches silence, where the
  pending purge completes. A failed `mode=now` skip is retried automatically
  once the queue sync succeeds (at most once per current position id).
- Pending cleanup runs after track-start callbacks, station stop, engine
  restart/startup, scheduler ticks and explicit DELETE retries. `stop` through
  the platform gateway sends the station backend an internal stopped
  reconciliation after the root worker stops the engine, so `desired_state`,
  current playback/queue and deferred deletions converge even if the SQLite
  helper write failed; startup also clears stale stopped playback and sync
  state.
- Physical purge checks every owned object before unlinking: original audio,
  track-only extracted/custom covers, retained replaced versions, queue links,
  active download/preview leases (`file_holds`), export snapshots, unresolved
  queue sync, current playback and future prepared positions. Shared
  audio/cover references are preserved (bookkeeping/row removed, shared file
  kept). Failed unlinks keep the row pending with a durable reason and retry
  on later passes; the action is irreversible once the file is purged.
- Response contract keeps the existing fields and adds `pending_reason`
  (human-readable Russian reason or `null`) and `file_removed` (physical file
  confirmed absent) for a single DELETE, plus additive `pending_reason_code` /
  `shared_file`; `deleted` is `true` only when the track row is gone.
  `bulk-delete` keeps `marked/deleted/purged/pending/not_found/current` and adds
  `pending_reasons` (object `{track_id: reason}`) and `file_removed` (object
  `{track_id: bool}`). Active and pending counts are separated in track
  page `library`, playlist payloads (`pending_delete_count`,
  `pending_delete_bytes`) and `GET /api/admin/storage`.
- Deleting a whole station is a separate owner-only action managed by the
  platform gateway (`DELETE /api/admin/stations/<slug>` with confirm-name; see
  [`PLATFORM.md`](PLATFORM.md)); its preview separates active tracks, pending
  deletion files/bytes and real occupied bytes, and names preserved backups
  explicitly. Deletion stops/removes only that station's services, mount,
  directory/DB and ledger claims, keeps agreed backups/slug history/audit, and
  creates no automatic full backup.

## Direct downloads and exports

Single-track download (`GET /api/admin/stations/<slug>/tracks/{track_id}/download?mode=tags|original`)
streams the current concrete file version from that station:

- `mode=tags` produces a temporary copy with current display metadata and cover
  written into ID3/APIC tags (no re-encoding), and removes the temporary copy
  after the response.
- `mode=original` streams the stored file bytes unchanged.

Batch exports (`POST /api/admin/stations/<slug>/exports`) use a background job
snapshotted at creation time so later edits, replacements or deletes do not
change an existing job:

- `scope=playlist` or `scope=library` with `format=zip` builds a `ZIP_STORED`
  archive containing `<NNN> - Artist - Title.ext` entries and a UTF-8
  `playlist.m3u8` listing the entries; `scope=tracks` with `format=zip` does
  the same for selected tracks. Archives use the snapshot metadata and audio
  versions; in `metadata=tags` mode the snapshotted cover is embedded into the
  rewritten tags when present.
- `scope=tracks` with `format=files` returns per-file download descriptors; the
  admin downloads each through the single-track endpoint. `format=zip` is also
  available for selected tracks.
- `metadata=tags|original` selects rewritten display tags or original files.
- One archive is built at a time per station, free space is checked before
  starting, and archives expire (`VD_EXPORT_TTL_HOURS`, default 6) after an idle
  finished period. Active archive transfers hold independent leases
  (`active_downloads`), so finishing one download does not free another job's
  lease or delete a file in use.
- Missing tracks/files are reported as `missing` records and `complete=false`
  instead of silently producing an incomplete archive. Jobs can be inspected
  (`GET .../exports/{job_id}`), cancelled, retried and downloaded via
  `GET .../exports/{job_id}/archive`.

The station admin UI exposes the same operations scoped to the selected station:
upload progress, duplicate decisions, preview/stream, editor, download menu,
bulk selection/export and delete dialog. All admin endpoints require an
authenticated platform session, CSRF token for mutations and ACL for that
station (see [`PUBLIC_INTERFACES.md`](PUBLIC_INTERFACES.md)). Exports and
downloads are never shared across stations; full-station backups (`full` type,
off by default) are a separate owner-only feature described in
[`PLATFORM.md`](PLATFORM.md).

## Metadata enrichment (2.2.0)

The station backend runs a durable in-process enrichment worker that quietly
fills missing display tags and finds real track covers for incomplete tracks.
It never runs in the upload/replace/playback/readiness critical path and never
modifies original audio bytes, `source_*` tags, playlists, queue, schedule or
station settings. Complete tracks (display title, artist and a real existing
extracted/custom cover) are skipped before any request: no external call, no
fingerprint, no job, proposal, state row, cover or `updated_at` change. Album,
year and genre are optional and never trigger enrichment by themselves.

### Eligibility and provenance

- Complete means effective display `title`, `artist` and a real local cover
  (custom or extracted file; playlist auto covers never count). A referenced
  cover file that is missing/unreadable is treated as damaged, not as absent,
  and background enrichment will not overwrite it silently.
- A title generated as a filename fallback is considered missing only when
  new uploads recorded explicit `title=filename` provenance. Legacy rows with
  a non-empty title are treated conservatively as present.
- Lazy per-track state in `enrichment_state` records manual/cleared fields and
  protected values only for tracks that are actually processed or edited; old
  library rows receive no mass provenance UPDATE.
- Editing/clearing/reverting/removing cover via the existing editor marks
  manual/cleared provenance and protects the value from automatic restoration.
  Explicit manual search from the track editor can resume/unprotect missing
  fields for that track only.
- After automatic or manual enrichment applies changes, public/player/exports
  use the new display fields and cover normally; exported `original` files and
  downloaded `tags` metadata reflect the same catalog without re-encoding.

### Worker, queue and API

- `enrichment_jobs` is a durable SQLite queue with one idempotent job per
  `station_id + track_id + input_version`, a stable bounded backfill cursor,
  leases with restart recovery, priority (manual > upload > backfill) and
  exponential backoff with `Retry-After`. Periodically a bounded reconciliation
  restores missed jobs and hides stale proposals; complete/rejected/no-match
  tracks are not repeatedly searched externally.
- New uploads enqueue only after successful promotion/save and final duplicate
  decision; pending/skipped/rejected/error/cancelled uploads are excluded, and
  the upload response never waits for external network.
- Replacement invalidates old proposals/fingerprint/work and evaluates the new
  file version; deletion cancels its work and removes staged previews.
- Stage order is eligibility → MusicBrainz/local → optional Chromaprint via
  `fpcalc` + AcoustID → Cover Art Archive → auto-apply or open proposal. At
  most 5 plausible candidate variants are stored; wait for a user decision is
  a separate proposal state that does not hold the worker.
- Automatic apply happens only for an unambiguous confirmed recording/release
  and only fills missing data (never overwrites existing values; a cover-only
  gap applies only a cover). Any version/artist/duration conflict or ambiguous
  recordings/releases block automatic changes and produce a proposal with
  Russian reasons («Отличается версия трека», «Несколько изданий»,
  «Отличается исполнитель», «Отличается длительность») and no confidence
  percentage. Strong fingerprints never override version/duration conflicts;
  release-group fronts are separate candidates, not automatic surrogates.
- External cover images are fetched HTTPS-only from trusted MusicBrainz/CAA
  hosts (`coverartarchive.org`/`archive.org`), with each redirect revalidated,
  DNS/IP checked against private/loopback/link-local addresses, bounded
  redirects/time/bytes/pixels, real JPEG/PNG/WebP decoding via the existing
  Pillow cover pipeline, and disk-ledger reserved staging. Downloaded previews
  are served only from authenticated station-admin preview endpoints and do
  not touch library/public covers until applied. No AcoustID submit is ever
  made; keys/fingerprints/audio are never logged or returned.

Station admin endpoints (proxied through `/api/admin/stations/<slug>/...`):
`GET /tracks` accepts `has_proposal=1|true` and returns additive
`proposal: {id, actions}` per item plus top-level `proposal_tracks_total`;
`GET /tracks/{id}/enrichment` returns `{track, proposal, version,
config_epoch, enrichment}` where an open proposal contains
`{id, reasons, source_label, release_url, actions, candidates, changes,
conflicts, conflict_fields, version}` and each candidate has
`{id, tags:{title,artist,album,year,genre}, duration, version_label,
release_title, release_year, cover:{preview_url,available,kind}, changes,
conflicts, reasons}`; `POST /tracks/{id}/enrichment/search` (body `{}` or
`{title?, artist?, album?, unprotect?, resume?}`) enqueues a priority manual
search and returns `202 {state:"searching"}` (or `200 {state:"open", proposal}`
when an open proposal can be shown; complete tracks return `409
not_available`); `POST .../apply` accepts `{proposal_id, candidate_id,
expected_version, actions:{tags?: true | {fields:[...], values?}, cover?:
bool}}` with optional `Idempotency-Key`, applies only selected changes
atomically with optimistic version/epoch checks (`409 stale_conflict`,
`proposal_stale`, `cover_unavailable`, `422 no_changes`), closes the proposal
and persists unselected parts so they are not auto-repeated;
`POST .../reject` accepts `{proposal_id, expected_version, scope?:
"all"|"tags"|"cover"}`; `POST .../undo` reverts the last auto-applied
improvement only while applied values/cover remain current and protects the
restored values from re-auto-fill; `GET
/tracks/{id}/enrichment/candidates/{cid}/cover` serves the private preview;
`GET /enrichment/status` reports compact station diagnostics without secrets.
Closing the selection window without applying/rejecting keeps the proposal.

### Settings and effective credentials

Platform owner endpoints (owner-only; mutations require CSRF):
`GET /api/platform/enrichment` returns masked config/status/diagnostics (never
raw keys), `PUT /api/platform/enrichment` updates `{auto_enabled,
audio_recognition_enabled, inherit_user_key}` (optional `config_epoch` for
optimistic concurrency, increments `config_epoch`, pushes effective settings
to all stations), `PUT /api/platform/enrichment/user-key {user_key}` stores
the global AcoustID user key encrypted with the platform secret,
`DELETE /api/platform/enrichment/user-key` removes it, and `POST
/api/platform/enrichment/user-key/check {user_key}` validates format only
without saving or contacting the provider. The AcoustID application key is
supplied server-side through deployment env `VD_ACOUSTID_APP_KEY` (never in
Git, frontend, logs or responses); `.env.example` contains placeholders only.

Inheritance is a server policy, not onboarding: a station uses its own
encrypted AcoustID user key when configured (priority; an invalid or unreadable
own key is never silently replaced by the shared key — delete/switch
explicitly), else it may use the global owner user key when the global
inheritance toggle is on, a global key is configured (stored encrypted in
platform settings or accepted as the optional `VD_ACOUSTID_USER_KEY` environment
seed fallback), the station allows inheritance, and global automatic processing
is enabled for lookup jobs. There is no separate confirmation gate:
`VD_ACOUSTID_INHERITANCE_CONFIRMED` is deprecated/ignored and is no longer
added by deployment defaults. Shared-key inheritance is enabled by default for
new and existing stations without an own key; the legacy additive
`inheritance_confirmed` field is always `true` and the status values are never
`unconfirmed`. Defaults for global and station `auto_enabled`,
`audio_recognition_enabled` and `inherit_user_key` are `true`; disabling and
re-enabling any of them (owner global or station-level) takes effect on the
next push or credentials/epoch check without reconnecting keys. Disabling
inheritance stops inherited AcoustID lookups immediately (including queued
jobs) but keeps MusicBrainz/Cover Art Archive and own keys working; disabling
audio recognition skips only fingerprint lookups; disabling automatic
processing stops automatic (and manual) lookup work immediately while saved key
settings stay intact.

The API separates saved preferences from effective availability and exposes
secret-free connectivity state: `inherit_user_key`/`station_inherit_key`,
`app_key_configured`, `global_user_key_configured`, `own_key_configured`,
`inherit_global`, `global_auto_enabled`, `global_audio_enabled` and
`station_auto_enabled`/`station_audio_enabled` describe what is saved;
`auto_enabled`, `audio_recognition_enabled`, `inheritance_effective`,
`inherit_user_key_effective`, `inheritance_key_available`, `key_source`
(`own`/`inherited`/`none`), `key_status` (`own`/`inherited`/`not_connected`),
`acoustid_status` (`own`/`inherited`/`disabled`/`no_key`/`not_connected`) and
`audio_available` describe what is currently effective. Station payloads
(platform station config, station runtime `public_config_view` and standalone
`EnrichmentConfig.public`) expose station-scoped `inherit_user_key_effective`:
it is false when the station opts out of inheritance (`station_inherit_key` /
`inherit_user_key` is false), even when the platform-wide
`/api/platform/enrichment` global config reports inheritance effective for
other stations. Own-key stations still show `own_key_configured`,
`key_source`/`key_status = own` and keep their own key working while station
inheritance is off. `key_status` and
`acoustid_status` remain truthful when auto/audio toggles are off (the shared
key is still connected, just not used for lookups). Global
`inheritance_status` is `disabled`/`no_key`/`available`; station
`key_status` is `own`/`inherited`/`not_connected`. Station
`GET /api/admin/enrichment/status` additionally returns an additive
`providers` map (`musicbrainz`, `acoustid`, `coverart`) with compact
secret-free `state` (`ok`, `idle`, `rate_limited`, `temporarily_unavailable`,
`key_rejected`, `no_key`, `disabled`, `unavailable`), `code`, `category`,
`updated_at` and `last_success_at`; provider temporary errors/rate limits and
key rejections never modify saved toggles/keys and recover automatically on
the next retry/backoff or config epoch change. Platform owner diagnostics add
additive `error_codes`/`error_categories` totals/per-station and `last_error`
code/category/time from station DBs (no secrets or paths).

Every configuration change bumps `config_epoch`; station runtimes receive the
public effective payload through `/api/internal/station/effective-settings`,
store no raw keys, fetch effective keys in memory from the platform via the
per-station HMAC-authenticated `/api/internal/platform/enrichment/credentials`
endpoint, and discard stale lease/results whose epoch no longer matches.
Encrypted global/station keys and settings persist across restart, update,
migration and DB restore because only ciphertext lives in the platform DB while
`platform.secret` stays outside the DB/backups; station backups strip local
key settings. Station settings are part of the existing platform station config
payload (`enrichment` object) and are editable through
`PUT /api/admin/stations/<slug>/config` with additive fields (`enrichment`
object or `enrichment_auto`/`enrichment_auto_enabled`,
`enrichment_audio`/`enrichment_audio_recognition_enabled`,
`enrichment_inherit_key`, `acoustid_user_key` set/replace,
`acoustid_user_key_action: "delete"|"inherit"`). Standalone station endpoints
`GET/PUT /api/admin/enrichment/settings` use the same effective model from env
/ local encrypted storage.

Shared provider limits are conservative across the installation: MusicBrainz
at most 1 request/s (gateway `/internal/platform/enrichment/permit` plus local
limiter), AcoustID conservative 1/s global cap (within 3/s per user key),
moderate CAA concurrency, one CPU fingerprint (`fpcalc`, bounded timeout, low
priority, process/global lock) at a time. Missing `fpcalc`
(`libchromaprint-tools` installed best-effort by deploy scripts) or missing
keys degrade only the fingerprint step; provider auth errors defer work for the
current config epoch without hot loops and resume after a settings change.
Staging previews are bounded and cleaned when proposals are applied/rejected,
tracks deleted, or after staleness; staging uses the existing disk ledger and
never bypasses free-space quotas.
