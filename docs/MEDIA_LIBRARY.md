# Media library

This document describes the media library, import, duplicate handling,
replacement, metadata/covers, deletion and export contracts. Storage layout and
runtime configuration are summarized in [`RUNBOOK.md`](RUNBOOK.md); queue and
playback semantics are in [`ARCHITECTURE.md`](ARCHITECTURE.md).

## Supported media and limits

- Accepted library formats are `.mp3`, `.flac`, `.ogg` and `.m4a`. The public
  stream is always encoded as MP3 by Liquidsoap; source files are never
  transcoded in the library.
- Upload size is controlled by the `max_upload_mb` station setting (default
  300 MB); library quota is controlled by `max_library_gb` (0 means no library
  quota). The shared disk guard reserves `VD_MIN_FREE_BYTES` plus
  `VD_EXPORT_RESERVE_BYTES` for imports, pending files, replacements and
  exports.
- Metadata comes from Mutagen tags and embedded covers. Missing title falls
  back to the file name stem; display metadata can later be edited in SQLite
  without changing the source file.
- Imports, replacements and deletes require FFmpeg for real audio validation.
  Missing FFmpeg fails closed with 503 `audio_probe_unavailable`; it does not
  accept an unverified file.

## Two-phase import

1. `POST /api/admin/tracks/upload` streams the file into `music/.pending/`
   (staged, invisible to the library, playlists, queue and public API).
2. The staged file is probed for tags/covers, decoded end-to-end with FFmpeg
   (to the null muxer, no stored output) and hashed with SHA-256. Decodes run
   outside SQLite write transactions, at most two at a time, so uploads cannot
   starve the broadcast encoder. The timeout is a runaway guard, not a short
   duration cap.
3. A file with valid tags but undecodable audio is rejected with 422
   `corrupt_audio`. Other files in the same batch continue independently.
4. A file with no duplicate match is promoted to `music/<track_id><ext>` and
   becomes visible immediately; its system-playlist membership is applied to
   the current cycle at the next queue application (batch imports coalesce
   additions into one application instead of syncing per file).

Upload errors and duplicate decisions are reported per item; a batch can contain
added, pending, replaced, skipped and error entries.

## Duplicate detection and decisions

A matching file is not silently rejected or overwritten. It stays pending with
its own pending id and the owner reviews the matches in the «Обнаружены
совпадения» dialog:

- **Content match** — identical SHA-256; this always takes precedence.
- **Tag match** — normalized title and artist match, and the normalized album
  matches or is absent on both sides. Matching requires both title and artist
  tags.
- **Possible match** — normalized title and artist match, but the album differs
  or is present on only one side; shown for review.

Pending files are invisible to the library, «Вся медиатека», the queue and the
public API. A decision is one of:

- **Save copy** — creates an independent library record and file. The record is
  marked with `duplicate_of` / `duplicate_kind` and confirmed timestamp; the
  original is untouched. Confirmation is idempotent and safe after retries.
- **Skip** — discards the pending file and its staged cover.
- **Replace** — replaces an existing candidate track (see below). This is
  available only for a non-identical pending file with a matching candidate;
  if multiple candidates exist the owner must choose the target explicitly.

`GET /api/admin/uploads/{batch_id}` reports batch progress and per-item state.
`POST /api/admin/uploads/{pending_id}/decide` and
`POST /api/admin/uploads/batch/{batch_id}/decide` apply decisions; cancelling a
remaining batch (`POST .../cancel`) preserves tracks that already completed.
A pending cover is served from `GET /api/admin/uploads/{pending_id}/cover` for
review without exposing it publicly.

## Replacement semantics

Replacing a track uses a staged copy and a snapshot of the reviewed match:

- The target must still match the snapshot (file hash/path and not already
  marked for deletion); a changed match returns 409 `stale_match` with fresh
  candidates. The live track's identity and id stay the same.
- Space for the incoming copy plus the operational floor is reserved first; a
  failure leaves the existing track untouched.
- The replacement file is staged and decoded/validated before the switch. A
  corrupt or missing-FFmpeg replacement fails without displacing the working
  file.
- Display metadata fields (`title`, `artist`, `album`, `genre`) are updated
  from the new file only where the owner had not overridden the previous
  display value; an edited value is preserved. Because there is no historical
  `source_year`, a non-empty year is treated as a user edit and only a blank
  year is filled from the new file. Original tag snapshots (`source_*`) are
  updated for the new file.
- Extracted covers get a fresh unique filename; custom covers are owned by the
  editor endpoints and are not overwritten by replacement. The database switch
  is atomic with the new file and metadata.
- The old file is retained in `retained_files` until no current engine
  instance, prepared queue release, active download lease (`file_holds`),
  export snapshot or unresolved queue sync still needs that concrete version.
  Cleanup runs after queue changes and on startup, and never deletes a file
  that a current consumer holds.
- The running instance keeps the duration captured at its start, so replacing a
  long track with a shorter one does not make the current playback appear
  finished; future positions and downloads use the new version.

## Editing metadata and covers

`PATCH /api/admin/tracks/{track_id}` updates display metadata (`title`,
`artist`, `album`, `genre`, `year`). `PUT /api/admin/tracks/{track_id}` applies
title/artist/album and an optional custom cover atomically (`cover_action=keep`,
`replace` or `revert`); the panel editor uses this all-or-nothing form. Source
audio files are never rewritten by the editor. Custom covers live under
`covers/custom/` and are referenced from SQLite; a custom cover can be reverted
to the extracted original cover, which is kept until then. Display values are
separate from `source_*` values, so the original tags remain inspectable in the
admin API. Edits do not restart the engine.

Playlist covers are separate: `POST|DELETE /api/admin/playlists/{id}/cover`
stores a custom playlist cover (or falls back to an automatic cover derived
from playlist tracks); playlist deletion removes only its own cover. Track
covers are never touched by playlist operations.

## Deletion

`DELETE /api/admin/tracks/{track_id}` accepts `mode=after` (default) or
`mode=now`; `POST /api/admin/tracks/bulk-delete` accepts up to 500 ids with the
same modes.

- Deleting marks the track unavailable immediately and removes it from
  playlists and future/prepared queue positions; «Вся медиатека» updates
  membership automatically.
- `mode=after` lets the current instance finish; physical removal is deferred
  until the engine has released it and queue sync is confirmed.
- `mode=now` on a playing current track skips to the next available track after
  the new queue is confirmed, then purges when safe.
- Physical purge never removes files referenced by active download/preview
  leases, export snapshots, unresolved queue sync, current playback or future
  prepared positions. Failed unlinks keep the record so a later cleanup pass
  can retry. The action is irreversible once the file is purged.

## Direct downloads and exports

Single-track download (`GET /api/admin/tracks/{track_id}/download?mode=tags|original`)
streams the current concrete file version:

- `mode=tags` produces a temporary copy with current display metadata and cover
  written into ID3/APIC tags (no re-encoding), and removes the temporary copy
  after the response.
- `mode=original` streams the stored file bytes unchanged.

Batch exports (`POST /api/admin/exports`) use a background job snapshotted at
creation time so later edits, replacements or deletes do not change an existing
job:

- `scope=playlist` or `scope=library` with `format=zip` builds a `ZIP_STORED`
  archive containing `<NNN> - Artist - Title.ext` entries and a UTF-8
  `playlist.m3u8` listing the entries; `scope=tracks` with `format=zip` does
  the same for selected tracks. Archives use the snapshot metadata and audio
  versions; in `metadata=tags` mode the snapshotted cover is embedded into the
  rewritten tags when present.
- `scope=tracks` with `format=files` returns per-file download descriptors; the
  owner downloads each through the single-track endpoint. `format=zip` is also
  available for selected tracks.
- `metadata=tags|original` selects rewritten display tags or original files.
- One archive is built at a time, free space is checked before starting, and
  archives expire (`VD_EXPORT_TTL_HOURS`, default 6) after an idle finished
  period. Active archive transfers hold independent leases
  (`active_downloads`), so finishing one download does not free another job's
  lease or delete a file in use.
- Missing tracks/files are reported as `missing` records and `complete=false`
  instead of silently producing an incomplete archive. Jobs can be inspected
  (`GET /api/admin/exports/{job_id}`), cancelled, retried and downloaded via
  `GET /api/admin/exports/{job_id}/archive`.

The admin library UI exposes the same operations: upload progress, duplicate
decisions, preview/stream, editor, download menu, bulk selection/export and
delete dialog. All admin endpoints require an authenticated session and CSRF
token for mutations (see [`PUBLIC_INTERFACES.md`](PUBLIC_INTERFACES.md)).
