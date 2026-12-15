"""Media export: single-file downloads, tag rewriting and ZIP archives."""

from __future__ import annotations

import base64
import json
import os
import re
import shutil
import sqlite3
import tempfile
import threading
import unicodedata
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import quote

import mutagen
from mutagen.flac import Picture
from mutagen.id3 import APIC, TALB, TIT2, TPE1
from mutagen.mp4 import MP4Cover

from . import db, media
from .config import SYSTEM_PLAYLIST_ID, SYSTEM_PLAYLIST_NAME, Settings
from .models import playlist_available_ids
from .util import (
    ApiError,
    LeasedFileResponse,
    is_no_space_error,
    is_relative_to,
    parse_iso,
    to_iso,
)

CONTENT_TYPES = {
    ".mp3": "audio/mpeg",
    ".flac": "audio/flac",
    ".ogg": "audio/ogg",
    ".m4a": "audio/mp4",
}
INVALID_FILENAME_CHARS = set('<>:"/\\|?*')
WINDOWS_RESERVED = {"CON", "PRN", "AUX", "NUL"} | {
    f"{prefix}{number}" for prefix in ("COM", "LPT") for number in range(1, 10)
}
_ARCHIVE_LOCK = threading.Lock()


class _Cancelled(Exception):
    pass


class DownloadLease:
    """Exactly-once per-job archive transfer lease.

    Recommended api_admin wiring (follow-up lane, api_admin.py is outside this
    write scope)::

        return exports.leased_archive_response(
            settings, job_id, _now(request), path, name
        )

    ``LeasedFileResponse`` releases in ``finally`` around the entire ASGI call,
    so success, malformed/unsatisfiable Range (400/416), disconnect and any
    early exception release the counter exactly once. Acquiring in the route
    (before returning the response) also closes the cleanup window between
    ``archive_file`` and the first byte.
    """

    def __init__(self, settings: Settings, job_id: str, now: datetime) -> None:
        self.settings = settings
        self.job_id = job_id
        self.now = now
        self._acquired = False
        self._released = False
        self._lock = threading.Lock()

    def acquire(self) -> "DownloadLease":
        with self._lock:
            if self._acquired:
                return self
            self._acquired = True
        conn = None
        try:
            conn = db.open_db(self.settings)
            mark_downloading(conn, self.job_id, self.now)
        except BaseException:
            with self._lock:
                self._acquired = False
            raise
        finally:
            if conn is not None:
                conn.close()
        return self

    def release(self) -> None:
        with self._lock:
            if not self._acquired or self._released:
                return
            self._released = True
        try:
            finish_download(self.settings, self.job_id)
        except BaseException:  # noqa: BLE001 - release must not break a response
            LOGGER.exception("failed to release export lease %s", self.job_id)

    def __enter__(self) -> "DownloadLease":
        return self.acquire()

    def __exit__(self, *exc_info) -> None:
        self.release()


def archive_lease(settings: Settings, job_id: str, now: datetime) -> DownloadLease:
    """Acquire one independent transfer lease for an export archive."""

    return DownloadLease(settings, job_id, now).acquire()


def leased_archive_response(
    settings: Settings, job_id: str, now: datetime, path: Path, name: str
) -> LeasedFileResponse:
    """Build the archive response and guarantee lease release on every exit.

    Minimal api_admin call site::

        return exports.leased_archive_response(
            settings, job_id, _now(request), path, name
        )
    """

    lease = archive_lease(settings, job_id, now)
    try:
        return LeasedFileResponse(
            path,
            media_type="application/zip",
            headers={"Content-Disposition": content_disposition(name)},
            lease=lease,
        )
    except BaseException:
        lease.release()
        raise


# ---------------------------------------------------------------------------
# Naming
# ---------------------------------------------------------------------------


def sanitize_component(value, fallback: str = "") -> str:
    text = unicodedata.normalize("NFKC", str(value or ""))
    text = "".join(
        char for char in text if ord(char) >= 32 and char not in INVALID_FILENAME_CHARS
    )
    text = " ".join(text.split()).strip(" .")
    if not text:
        text = fallback
    return text[:120]


def download_name(row) -> str:
    artist = sanitize_component(row["artist"], "") if row["artist"] else ""
    title = sanitize_component(row["title"], "Без названия")
    base = f"{artist} - {title}" if artist else title
    ext = str(row["ext"] or "")
    return f"{base}{ext}"


def content_disposition(filename: str) -> str:
    fallback = filename.encode("ascii", "ignore").decode("ascii")
    fallback = re.sub(r'["\\\r\n]', "_", fallback).strip() or "track"
    return f"attachment; filename=\"{fallback}\"; filename*=UTF-8''{quote(filename)}"


def _windows_reserved(base: str) -> str:
    if base.upper() in WINDOWS_RESERVED:
        return f"_{base}"
    return base


def _collision_key(name: str) -> str:
    # The numeric prefix is only ordering; equal artist/title/ext still collide.
    return re.sub(r"^\d{3,} - ", "", name, count=1).casefold()


def _unique_entry(name: str, used: set[str]) -> str:
    stem, ext = os.path.splitext(name)
    candidate = name
    counter = 2
    while _collision_key(candidate) in used:
        candidate = f"{stem} ({counter}){ext}"
        counter += 1
    used.add(_collision_key(candidate))
    return candidate


def _entry_name(index: int, row, ext: str, used: set[str]) -> str:
    artist = sanitize_component(row["artist"], "") if row["artist"] else ""
    title = sanitize_component(row["title"], "Без названия")
    base = f"{index:03d} - " + (f"{artist} - " if artist else "") + title
    base = _windows_reserved(base).strip(" .")
    return _unique_entry(f"{base}{ext}", used)


def _archive_name(scope_name: str | None, now: datetime) -> str:
    base = sanitize_component(scope_name or "Экспорт", "Экспорт")
    stamp = now.strftime("%Y%m%d-%H%M%S")
    return f"{base} - {stamp}.zip"


# ---------------------------------------------------------------------------
# Cover / tag rewriting
# ---------------------------------------------------------------------------


def _cover_bytes(settings: Settings, row) -> bytes | None:
    if isinstance(row, dict):
        # Legacy jobs stored the whole image as Base64 in SQLite. Read it only
        # for compatibility; new snapshots reference a protected file instead.
        if row.get("cover_data"):
            try:
                return base64.b64decode(row["cover_data"])
            except (TypeError, ValueError):
                return None
        if "cover_snapshot" in row:
            snapshot = row.get("cover_snapshot")
            if snapshot:
                path = Path(str(snapshot))
                if is_relative_to(path, settings.export_dir):
                    try:
                        return path.read_bytes()
                    except OSError:
                        return None
            return None
    path = media.effective_cover_path(settings, row)
    if path is None:
        return None
    try:
        return path.read_bytes()
    except OSError:
        return None


def _rewrite_tags(
    settings: Settings,
    row,
    source: Path,
    destination: Path,
    *,
    space: media.SpaceReservation | None = None,
) -> None:
    """Copy ``source`` to ``destination`` and rewrite only its metadata tags."""

    with open(source, "rb") as src, open(destination, "wb") as dst:
        shutil.copyfileobj(
            src,
            media.AccountedWriter(dst, space) if space is not None else dst,
            media.CHUNK_SIZE,
        )
        dst.flush()
    ext = str(row["ext"] or "")
    title = str(row["title"] or "Без названия")
    artist = str(row["artist"] or "")
    album = str(row["album"] or "")
    cover = _cover_bytes(settings, row)
    try:
        audio = mutagen.File(str(destination))
        if audio is None:
            raise ApiError(422, "corrupt_audio", "Файл не является читаемым аудио или повреждён.")
        if ext == ".mp3":
            tags = audio.tags
            if tags is None:
                audio.add_tags()
                tags = audio.tags
            frames = (("TIT2", TIT2, title), ("TPE1", TPE1, artist), ("TALB", TALB, album))
            for frame_id, frame_type, value in frames:
                tags.delall(frame_id)
                if value:
                    tags.add(frame_type(encoding=3, text=[value]))
            tags.delall("APIC")
            if cover:
                tags.add(
                    APIC(encoding=3, mime="image/jpeg", type=3, desc="Cover", data=cover)
                )
            audio.save(v2_version=3)
        elif ext == ".m4a":
            tags = audio.tags
            if tags is None:
                audio.add_tags()
                tags = audio.tags
            for key, value in (
                ("\xa9nam", title),
                ("\xa9ART", artist),
                ("\xa9alb", album),
            ):
                if value:
                    tags[key] = [value]
                elif key in tags:
                    del tags[key]
            if cover:
                tags["covr"] = [MP4Cover(cover, imageformat=MP4Cover.FORMAT_JPEG)]
            elif "covr" in tags:
                del tags["covr"]
            audio.save()
        elif ext == ".flac":
            for key, value in (("title", title), ("artist", artist), ("album", album)):
                if value:
                    audio[key] = [value]
                elif key in audio:
                    del audio[key]
            audio.clear_pictures()
            if cover:
                picture = Picture()
                picture.type = 3
                picture.mime = "image/jpeg"
                picture.desc = "Cover"
                picture.data = cover
                audio.add_picture(picture)
            audio.save()
        elif ext == ".ogg":
            for key, value in (("title", title), ("artist", artist), ("album", album)):
                if value:
                    audio[key] = [value]
                elif key in audio:
                    del audio[key]
            if cover:
                picture = Picture()
                picture.type = 3
                picture.mime = "image/jpeg"
                picture.desc = "Cover"
                picture.data = cover
                audio["metadata_block_picture"] = [
                    base64.b64encode(picture.write()).decode("ascii")
                ]
            elif "metadata_block_picture" in audio:
                del audio["metadata_block_picture"]
            audio.save()
        else:
            raise ApiError(422, "unsupported_format", "Формат файла не поддерживает теги.")
    except ApiError:
        destination.unlink(missing_ok=True)
        raise
    except Exception as exc:  # noqa: BLE001 - mutagen raises many parser errors
        destination.unlink(missing_ok=True)
        raise ApiError(
            500,
            "tag_write_failed",
            "Не удалось подготовить файл с тегами. Скачайте оригинал.",
        ) from exc


def single_download(
    conn: sqlite3.Connection,
    settings: Settings,
    track_id: str,
    mode: str,
    now: datetime,
) -> tuple[Path, str, str, object | None]:
    if mode not in ("tags", "original"):
        raise ApiError(422, "invalid_mode", "Режим скачивания должен быть tags или original.")
    row = conn.execute(
        "SELECT * FROM tracks WHERE id = ? AND pending_delete = 0", (track_id,)
    ).fetchone()
    if row is None:
        raise ApiError(404, "track_not_found", "Трек не найден.")
    source = media.resolve_track_path(settings, row)
    if not source.exists():
        raise ApiError(404, "file_not_found", "Файл трека не найден.")
    name = download_name(row)
    content_type = CONTENT_TYPES.get(str(row["ext"] or ""), "application/octet-stream")
    if mode == "original":
        # Hold the exact resolved version before the response opens it. If a
        # replace/delete lands during the transfer, retained-file cleanup still
        # sees this lease and keeps the bytes until the response ends.
        lease = media.hold_version(conn, settings, source, "download", now)
        return (
            source,
            content_type,
            content_disposition(name),
            lease,
        )

    settings.export_dir.mkdir(parents=True, exist_ok=True)
    temp_dir = settings.export_dir / "tmp"
    temp_dir.mkdir(parents=True, exist_ok=True)
    try:
        incoming = source.stat().st_size
    except OSError as exc:
        raise ApiError(404, "file_not_found", "Файл трека не найден.") from exc
    space = media.reserve_space(
        temp_dir,
        floor_bytes=int(settings.min_free_bytes or 0),
        code="not_enough_space",
        message="Недостаточно свободного места для подготовки файла с тегами.",
        settings=settings,
    )
    try:
        space.ensure(incoming)
    except BaseException:
        space.release()
        raise
    try:
        fd, temp_name = tempfile.mkstemp(
            prefix="tagged-", suffix=str(row["ext"] or ""), dir=str(temp_dir)
        )
        os.close(fd)
    except OSError as exc:
        space.release()
        if is_no_space_error(exc):
            raise ApiError(
                507,
                "not_enough_space",
                "Недостаточно свободного места для подготовки файла с тегами.",
            ) from exc
        raise
    temp_path = Path(temp_name)
    # Hold the concrete source version for the synchronous rewrite too; the
    # response itself streams from the private temp copy.
    source_lease = media.hold_version(conn, settings, source, "download-tags", now)
    try:
        _rewrite_tags(settings, row, source, temp_path, space=space)
    except OSError as exc:
        temp_path.unlink(missing_ok=True)
        if is_no_space_error(exc):
            raise ApiError(
                507,
                "not_enough_space",
                "Недостаточно свободного места для подготовки файла с тегами.",
            ) from exc
        raise
    except BaseException:
        temp_path.unlink(missing_ok=True)
        raise
    finally:
        source_lease.release()
        # The temp copy now exists on disk; real free space covers it, so the
        # claim is not needed any more.
        space.release()
    return temp_path, content_type, content_disposition(name), temp_path


# ---------------------------------------------------------------------------
# Batch composition
# ---------------------------------------------------------------------------


def _resolve_scope(
    conn: sqlite3.Connection, scope: str, body: dict
) -> tuple[list[str], str | None, str | None]:
    if scope == "tracks":
        raw = body.get("ids")
        if not isinstance(raw, list) or not raw:
            raise ApiError(422, "invalid_ids", "Выберите треки для скачивания.")
        if len(raw) > 10000:
            raise ApiError(422, "too_many_ids", "Слишком много треков для одного экспорта.")
        ids: list[str] = []
        for value in raw:
            track_id = str(value or "")
            if track_id and track_id not in ids:
                ids.append(track_id)
        return ids, None, "Выбранные треки"
    if scope == "playlist":
        playlist_id = str(body.get("playlist_id") or "")
        if not playlist_id:
            raise ApiError(422, "invalid_playlist", "Выберите плейлист для скачивания.")
        row = conn.execute(
            "SELECT id, name FROM playlists WHERE id = ?", (playlist_id,)
        ).fetchone()
        if row is None:
            raise ApiError(404, "playlist_not_found", "Плейлист не найден.")
        name = SYSTEM_PLAYLIST_NAME if playlist_id == SYSTEM_PLAYLIST_ID else row["name"]
        return playlist_available_ids(conn, playlist_id), playlist_id, name
    rows = conn.execute(
        "SELECT id FROM tracks WHERE pending_delete = 0 ORDER BY created_at ASC, id ASC"
    ).fetchall()
    return [str(row["id"]) for row in rows], None, "Вся медиатека"


def _existing_rows(
    conn: sqlite3.Connection, ids: list[str]
) -> tuple[list, list[dict]]:
    rows = []
    missing: list[dict] = []
    for track_id in ids:
        row = conn.execute(
            "SELECT * FROM tracks WHERE id = ? AND pending_delete = 0", (track_id,)
        ).fetchone()
        if row is None:
            missing.append({"track_id": track_id, "reason": "track_not_found"})
        else:
            rows.append(row)
    return rows, missing


def _missing_file(row, reason: str = "file_not_found") -> dict:
    return {
        "track_id": str(row["id"]),
        "title": row["title"],
        "artist": row["artist"],
        "reason": reason,
    }


def _missing_snapshot(item: dict, reason: str = "file_not_found") -> dict:
    return {
        "track_id": str(item.get("track_id") or ""),
        "title": item.get("title"),
        "artist": item.get("artist"),
        "reason": reason,
    }


def _append_missing(missing: list[dict], entry: dict) -> None:
    key = (str(entry.get("track_id") or ""), str(entry.get("reason") or ""))
    if key not in {
        (str(item.get("track_id") or ""), str(item.get("reason") or ""))
        for item in missing
    }:
        missing.append(entry)


ACTIVE_EXPORT_STATES = ("queued", "preparing", "ready", "downloading")
def track_is_exported(conn: sqlite3.Connection, track_id: str) -> bool:
    placeholders = ",".join("?" for _ in ACTIVE_EXPORT_STATES)
    rows = conn.execute(
        f"SELECT track_ids FROM export_jobs WHERE state IN ({placeholders}) "
        "OR COALESCE(active_downloads, 0) > 0",
        ACTIVE_EXPORT_STATES,
    ).fetchall()
    for row in rows:
        try:
            ids = json.loads(row["track_ids"] or "[]")
        except (TypeError, ValueError):
            continue
        if track_id in {str(value) for value in ids}:
            return True
    return False


def path_is_exported(conn: sqlite3.Connection, path) -> bool:
    """True when an active export snapshot still references this absolute path."""

    target = Path(str(path))
    try:
        target_resolved = target.resolve()
    except OSError:
        target_resolved = target
    placeholders = ",".join("?" for _ in ACTIVE_EXPORT_STATES)
    rows = conn.execute(
        f"SELECT snapshot FROM export_jobs WHERE state IN ({placeholders}) "
        "OR COALESCE(active_downloads, 0) > 0",
        ACTIVE_EXPORT_STATES,
    ).fetchall()
    for row in rows:
        try:
            snapshot = json.loads(row["snapshot"] or "[]")
        except (TypeError, ValueError):
            continue
        if not isinstance(snapshot, list):
            continue
        for item in snapshot:
            if not isinstance(item, dict):
                continue
            stored = str(item.get("path") or "")
            if not stored:
                continue
            candidate = Path(stored)
            try:
                candidate_resolved = candidate.resolve()
            except OSError:
                candidate_resolved = candidate
            if candidate == target or candidate_resolved == target_resolved:
                return True
    return False


def _snapshot_track(
    settings: Settings, row, job_dir: Path, index: int
) -> dict:
    """Capture a compact, immutable metadata/cover/audio reference.

    The cover is copied once into the job directory instead of being stored as
    Base64 inside SQLite. The snapshot references a concrete file version, so a
    later replace/delete/edit of the track cannot change the archive.
    """

    source = media.resolve_track_path(settings, row)
    cover_path = media.effective_cover_path(settings, row)
    cover_snapshot = None
    if cover_path is not None:
        suffix = cover_path.suffix or ".jpg"
        destination = job_dir / f"cover-{index:05d}{suffix}"
        try:
            job_dir.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(cover_path, destination)
            cover_snapshot = str(destination)
        except OSError:
            cover_snapshot = None
    return {
        "track_id": str(row["id"]),
        "title": row["title"],
        "artist": row["artist"],
        "album": row["album"],
        "ext": row["ext"],
        "duration": row["duration"],
        "bitrate": row["bitrate"],
        "size": row["size"],
        "cover_path": media.effective_cover_name(row),
        "cover_snapshot": cover_snapshot,
        "path": str(source),
    }


def _snapshot_source(settings: Settings, snapshot: dict) -> Path:
    path = Path(str(snapshot.get("path") or ""))
    if not path.is_absolute():
        path = settings.music_dir / path
    if not is_relative_to(path, settings.music_dir):
        raise ApiError(404, "file_not_found", "Файл трека не найден.")
    return path


def disk_free(settings: Settings) -> int:
    """Free export space above the operational floor and live claims."""

    directory = settings.export_dir
    directory.mkdir(parents=True, exist_ok=True)
    return media.available_bytes(directory, floor_bytes=int(settings.min_free_bytes or 0))


def create_export(
    conn: sqlite3.Connection, settings: Settings, body: dict, now: datetime
) -> tuple[int, dict]:
    if not isinstance(body, dict):
        raise ApiError(422, "invalid_body", "Некорректный запрос.")
    scope = str(body.get("scope") or "tracks")
    if scope not in ("tracks", "playlist", "library"):
        raise ApiError(422, "invalid_scope", "Область экспорта должна быть tracks, playlist или library.")
    export_format = str(body.get("format") or "zip")
    if export_format not in ("zip", "files"):
        raise ApiError(422, "invalid_format", "Формат экспорта должен быть zip или files.")
    metadata_mode = str(body.get("metadata") or "tags")
    if metadata_mode not in ("tags", "original"):
        raise ApiError(422, "invalid_metadata", "Режим метаданных должен быть tags или original.")

    ids, scope_ref, scope_name = _resolve_scope(conn, scope, body)
    rows, missing = _existing_rows(conn, ids)
    if not rows:
        raise ApiError(
            422,
            "export_empty",
            "Выбранные треки не найдены или пусты.",
            extra={"missing": missing},
        )

    if export_format == "files":
        files = []
        for row in rows:
            source = media.resolve_track_path(settings, row)
            if not source.exists():
                missing.append(_missing_file(row))
                continue
            files.append(
                {
                    "track_id": row["id"],
                    "name": download_name(row),
                    "size": int(row["size"] or 0),
                    "url": f"/api/admin/tracks/{row['id']}/download?mode={metadata_mode}",
                }
            )
        if not files:
            raise ApiError(
                422,
                "export_empty",
                "Файлы выбранных треков не найдены.",
                extra={"missing": missing},
            )
        return 200, {
            "files": files,
            "total": len(files),
            "requested": len(ids),
            "missing": missing,
            "complete": not missing,
        }

    total_bytes = 0
    largest_bytes = 0
    for row in rows:
        source = media.resolve_track_path(settings, row)
        try:
            size = source.stat().st_size
        except OSError:
            missing.append(_missing_file(row))
            continue
        total_bytes += size
        largest_bytes = max(largest_bytes, size)
    # The claim is keyed by the filesystem, so the directory must exist first.
    settings.export_dir.mkdir(parents=True, exist_ok=True)
    job_id = os.urandom(16).hex()
    job_dir = _job_dir(settings, job_id)
    # Claim the job's peak space before it becomes visible. A second export
    # created in parallel therefore sees this claim instead of the same free
    # bytes, and the claim survives until the archive is built.
    try:
        _job_reservation(
            settings, job_id, _export_required_bytes(total_bytes, largest_bytes)
        )
    except BaseException:
        _drop_job_reservation(job_id)
        raise
    try:
        snapshot = [
            _snapshot_track(settings, row, job_dir, index)
            for index, row in enumerate(rows, start=1)
        ]
        stamp = to_iso(now)
        conn.execute(
            "INSERT INTO export_jobs(id, scope, scope_ref, track_ids, metadata_mode, format, state, "
            "processed, total, archive_path, archive_name, size, error, snapshot, created_at, "
            "updated_at, expires_at, missing) VALUES(?, ?, ?, ?, ?, 'zip', 'queued', 0, ?, NULL, "
            "NULL, NULL, NULL, ?, ?, ?, NULL, ?)",
            (
                job_id,
                scope,
                scope_ref,
                json.dumps([str(row["id"]) for row in rows], ensure_ascii=False),
                metadata_mode,
                len(rows),
                json.dumps(snapshot, ensure_ascii=False),
                stamp,
                stamp,
                json.dumps(missing, ensure_ascii=False) if missing else None,
            ),
        )
        conn.commit()
    except BaseException:
        _cleanup_job_files(settings, job_id)
        _drop_job_reservation(job_id)
        raise
    return 202, {
        "job": {
            "id": job_id,
            "state": "queued",
            "processed": 0,
            "total": len(rows),
            "progress": 0.0,
            "missing": missing,
            "complete": not missing,
        }
    }


# ---------------------------------------------------------------------------
# Job processing
# ---------------------------------------------------------------------------


def _job_row(conn: sqlite3.Connection, job_id: str):
    return conn.execute("SELECT * FROM export_jobs WHERE id = ?", (job_id,)).fetchone()


def job_payload(row) -> dict:
    state = str(row["state"] or "queued")
    processed = int(row["processed"] or 0)
    total = int(row["total"] or 0)
    if total:
        progress = round(min(1.0, processed / total), 4)
    else:
        progress = 1.0 if state == "ready" else 0.0
    archive = None
    if state in ("ready", "downloading") and row["archive_name"]:
        archive = {"name": row["archive_name"], "size": int(row["size"] or 0)}
    try:
        missing = json.loads(row["missing"] or "[]") if "missing" in row.keys() else []
    except (TypeError, ValueError):
        missing = []
    if not isinstance(missing, list):
        missing = []
    return {
        "id": row["id"],
        "state": state,
        "processed": processed,
        "total": total,
        "progress": progress,
        "archive": archive,
        "active_downloads": int(row["active_downloads"] or 0)
        if "active_downloads" in row.keys()
        else 0,
        "missing": missing,
        "complete": not missing,
        "error": row["error"],
        "expires_at": row["expires_at"],
        "scope": row["scope"],
        "format": row["format"],
        "metadata": row["metadata_mode"],
    }


def _job_dir(settings: Settings, job_id: str) -> Path:
    return settings.export_dir / job_id


def _cleanup_job_files(settings: Settings, job_id: str) -> None:
    shutil.rmtree(_job_dir(settings, job_id), ignore_errors=True)
    shutil.rmtree(settings.export_dir / "tmp" / job_id, ignore_errors=True)


# Space promised to a queued/preparing ZIP job. The claim survives the request
# that created the job (the archive is built later by a background task) and is
# dropped when the job finishes, is cancelled, fails or is reaped by cleanup.
_JOB_SPACE_LOCK = threading.Lock()
_JOB_RESERVATIONS: dict[str, media.SpaceReservation] = {}


def _export_floor_bytes(settings: Settings) -> int:
    """Operational reserves that must stay free for the VPS and Adminbot."""

    return int(settings.min_free_bytes or 0) + int(settings.export_reserve_bytes or 0)


def _export_required_bytes(total_bytes: int, largest_bytes: int = 0) -> int:
    """Peak space of one ZIP job: archive (+5%) plus one prepared track."""

    return int(int(total_bytes) * 1.05) + max(0, int(largest_bytes))


def _job_reservation(
    settings: Settings, job_id: str, needed: int
) -> media.SpaceReservation:
    with _JOB_SPACE_LOCK:
        space = _JOB_RESERVATIONS.get(job_id)
        if space is None:
            space = media.reserve_space(
                settings.export_dir,
                floor_bytes=_export_floor_bytes(settings),
                code="export_not_enough_space",
                message="Недостаточно свободного места для подготовки архива. "
                "Освободите место и попробуйте снова.",
                settings=settings,
            )
            _JOB_RESERVATIONS[job_id] = space
    space.ensure(needed)
    return space


def _drop_job_reservation(job_id: str) -> None:
    with _JOB_SPACE_LOCK:
        space = _JOB_RESERVATIONS.pop(job_id, None)
    if space is not None:
        space.release()


def release_all_space_reservations() -> int:
    """Drop every job claim (restart semantics and test isolation)."""

    with _JOB_SPACE_LOCK:
        job_ids = list(_JOB_RESERVATIONS)
    for job_id in job_ids:
        _drop_job_reservation(job_id)
    return media.release_all_space_reservations()


def _release_finished_job_reservations(conn: sqlite3.Connection) -> None:
    """Drop claims of jobs that are no longer queued or preparing."""

    with _JOB_SPACE_LOCK:
        job_ids = list(_JOB_RESERVATIONS)
    if not job_ids:
        return
    try:
        live = {
            str(row["id"])
            for row in conn.execute(
                "SELECT id FROM export_jobs WHERE state IN ('queued', 'preparing')"
            ).fetchall()
        }
    except sqlite3.Error:
        return
    for job_id in job_ids:
        if job_id not in live:
            _drop_job_reservation(job_id)


def process_job(settings: Settings, job_id: str, now: datetime | None = None) -> None:
    with _ARCHIVE_LOCK:
        conn = db.open_db(settings)
        job_dir = _job_dir(settings, job_id)
        tmp_dir = settings.export_dir / "tmp" / job_id
        missing: list[dict] = []
        try:
            row = _job_row(conn, job_id)
            if row is None or row["state"] != "queued":
                return
            now = now or datetime.now(tz=timezone.utc)
            conn.execute(
                "UPDATE export_jobs SET state = 'preparing', updated_at = ? WHERE id = ?",
                (to_iso(now), job_id),
            )
            conn.commit()
            ids = json.loads(row["track_ids"] or "[]")
            try:
                stored_missing = json.loads(row["missing"] or "[]") if row["missing"] else []
            except (TypeError, ValueError):
                stored_missing = []
            if isinstance(stored_missing, list):
                for entry in stored_missing:
                    if isinstance(entry, dict):
                        _append_missing(missing, entry)
            snapshot = json.loads(row["snapshot"] or "[]") if row["snapshot"] else []
            if not snapshot:
                snapshot = []
                for index, track_id in enumerate(ids, start=1):
                    track = conn.execute(
                        "SELECT * FROM tracks WHERE id = ?", (track_id,)
                    ).fetchone()
                    if track is not None:
                        snapshot.append(
                            _snapshot_track(settings, track, job_dir, index)
                        )
            metadata_mode = row["metadata_mode"] or "tags"
            total_bytes = 0
            largest_bytes = 0
            for item in snapshot:
                try:
                    size = _snapshot_source(settings, item).stat().st_size
                except OSError:
                    _append_missing(missing, _missing_snapshot(item))
                    continue
                total_bytes += size
                largest_bytes = max(largest_bytes, size)
            # Ledger-aware check: claims of parallel uploads, replacements and
            # other exports are subtracted, so two jobs can never promise the
            # same free bytes. The claim is reused across retries.
            space = _job_reservation(
                settings, job_id, _export_required_bytes(total_bytes, largest_bytes)
            )
            job_dir.mkdir(parents=True, exist_ok=True)
            tmp_dir.mkdir(parents=True, exist_ok=True)
            scope_name = None
            if row["scope"] == "playlist":
                playlist = conn.execute(
                    "SELECT name FROM playlists WHERE id = ?", (row["scope_ref"],)
                ).fetchone()
                scope_name = (
                    SYSTEM_PLAYLIST_NAME
                    if row["scope_ref"] == SYSTEM_PLAYLIST_ID
                    else (playlist["name"] if playlist else "Плейлист")
                )
            elif row["scope"] == "library":
                scope_name = "Вся медиатека"
            else:
                scope_name = "Выбранные треки"
            archive_name = _archive_name(scope_name, now)
            archive_path = job_dir / archive_name
            used: set[str] = set()
            entries: list[str] = []
            with zipfile.ZipFile(
                archive_path, "w", compression=zipfile.ZIP_STORED, allowZip64=True
            ) as archive:
                for index, item in enumerate(snapshot, start=1):
                    current = _job_row(conn, job_id)
                    if current is None or current["state"] in ("cancelled", "error"):
                        raise _Cancelled()
                    source = _snapshot_source(settings, item)
                    if not source.exists():
                        _append_missing(missing, _missing_snapshot(item))
                        conn.execute(
                            "UPDATE export_jobs SET processed = ?, updated_at = ? WHERE id = ?",
                            (index, to_iso(now), job_id),
                        )
                        conn.commit()
                        continue
                    ext = str(item.get("ext") or "")
                    arcname = _entry_name(index, item, ext, used)
                    entry_bytes = 0
                    try:
                        if metadata_mode == "tags":
                            prepared = tmp_dir / f"{index}{ext}"
                            _rewrite_tags(settings, item, source, prepared)
                            entry_bytes = prepared.stat().st_size
                            archive.write(prepared, arcname)
                            prepared.unlink(missing_ok=True)
                        else:
                            entry_bytes = source.stat().st_size
                            archive.write(source, arcname)
                    except (ApiError, OSError) as exc:
                        if is_no_space_error(exc):
                            # Real exhaustion: stop the whole job instead of
                            # marking every remaining track as missing.
                            raise ApiError(
                                507,
                                "export_not_enough_space",
                                "Недостаточно свободного места для подготовки архива. "
                                "Освободите место и попробуйте снова.",
                            ) from exc
                        reason = (
                            exc.code
                            if isinstance(exc, ApiError)
                            else "file_read_failed"
                        )
                        _append_missing(missing, _missing_snapshot(item, reason))
                        prepared = tmp_dir / f"{index}{ext}"
                        prepared.unlink(missing_ok=True)
                    else:
                        entries.append(arcname)
                        # The archive now really occupies these bytes; give
                        # the claim back so it is not counted twice.
                        space.note_written(entry_bytes)
                    conn.execute(
                        "UPDATE export_jobs SET processed = ?, updated_at = ? WHERE id = ?",
                        (index, to_iso(now), job_id),
                    )
                    conn.commit()
                if not entries:
                    raise ApiError(
                        404,
                        "export_empty",
                        "Ни один файл выбранных треков не найден.",
                        extra={"missing": missing},
                    )
                archive.writestr(
                    "playlist.m3u8",
                    ("#EXTM3U\n" + "\n".join(entries) + "\n").encode("utf-8"),
                )
            current = _job_row(conn, job_id)
            if current is None or current["state"] in ("cancelled", "error"):
                raise _Cancelled()
            size = archive_path.stat().st_size
            finished = now
            expires = finished + timedelta(
                hours=max(0.0, float(settings.export_ttl_hours or 6.0))
            )
            conn.execute(
                "UPDATE export_jobs SET state = 'ready', processed = ?, archive_path = ?, "
                "archive_name = ?, size = ?, error = NULL, missing = ?, updated_at = ?, "
                "finished_at = ?, expires_at = ? WHERE id = ?",
                (
                    len(snapshot),
                    str(archive_path),
                    archive_name,
                    size,
                    json.dumps(missing, ensure_ascii=False) if missing else None,
                    to_iso(finished),
                    to_iso(finished),
                    to_iso(expires),
                    job_id,
                ),
            )
            conn.commit()
        except _Cancelled:
            _cleanup_job_files(settings, job_id)
            conn.execute(
                "UPDATE export_jobs SET state = 'cancelled', updated_at = ? WHERE id = ?",
                (to_iso(now), job_id),
            )
            conn.commit()
        except ApiError as exc:
            _cleanup_job_files(settings, job_id)
            conn.execute(
                "UPDATE export_jobs SET state = 'error', error = ?, missing = ?, "
                "updated_at = ? WHERE id = ?",
                (
                    exc.message,
                    json.dumps(missing, ensure_ascii=False) if missing else None,
                    to_iso(now),
                    job_id,
                ),
            )
            conn.commit()
        except Exception as exc:  # noqa: BLE001 - a background job must not crash the app
            _cleanup_job_files(settings, job_id)
            message = (
                "Недостаточно свободного места на диске для подготовки архива."
                if is_no_space_error(exc)
                else "Не удалось подготовить архив."
            )
            try:
                conn.execute(
                    "UPDATE export_jobs SET state = 'error', error = ?, missing = ?, "
                    "updated_at = ? WHERE id = ?",
                    (
                        message,
                        json.dumps(missing, ensure_ascii=False) if missing else None,
                        to_iso(now),
                        job_id,
                    ),
                )
                conn.commit()
            except sqlite3.Error:
                conn.rollback()
        finally:
            shutil.rmtree(tmp_dir, ignore_errors=True)
            # The archive is either ready (its bytes are real) or removed; the
            # claim must never outlive the job that owned it.
            _drop_job_reservation(job_id)
            conn.close()


# ---------------------------------------------------------------------------
# Cancellation / lookup / cleanup
# ---------------------------------------------------------------------------


def get_job(conn: sqlite3.Connection, job_id: str) -> dict:
    row = _job_row(conn, job_id)
    if row is None:
        raise ApiError(404, "export_not_found", "Экспорт не найден.")
    return job_payload(row)


def mark_downloading(
    conn: sqlite3.Connection, job_id: str, now: datetime
) -> int:
    """Register one independent active transfer for this job.

    The counter, not a global state flag, decides when the archive may be
    cleaned. Two simultaneous responses therefore produce two increments and
    each ``finish_download`` releases exactly one of them.
    """

    row = _job_row(conn, job_id)
    if row is None:
        raise ApiError(404, "export_not_found", "Экспорт не найден.")
    state = str(row["state"] or "")
    archive = row["archive_path"]
    if state not in ("ready", "downloading") or not archive:
        raise ApiError(409, "export_not_ready", "Архив ещё не готов.")
    if not Path(str(archive)).exists():
        raise ApiError(404, "archive_not_found", "Файл архива не найден.")
    conn.execute(
        "UPDATE export_jobs SET active_downloads = COALESCE(active_downloads, 0) + 1, "
        "state = 'downloading', updated_at = ? WHERE id = ?",
        (to_iso(now), job_id),
    )
    conn.commit()
    active = conn.execute(
        "SELECT active_downloads FROM export_jobs WHERE id = ?", (job_id,)
    ).fetchone()
    return int(active["active_downloads"] or 0) if active is not None else 0


def finish_download(settings: Settings, job_id: str) -> None:
    """Release one transfer and return to ready only when all are finished."""

    conn = db.open_db(settings)
    try:
        row = _job_row(conn, job_id)
        if row is None:
            return
        conn.execute(
            "UPDATE export_jobs SET active_downloads = "
            "MAX(0, COALESCE(active_downloads, 0) - 1), updated_at = ? WHERE id = ?",
            (to_iso(datetime.now(tz=timezone.utc)), job_id),
        )
        current = _job_row(conn, job_id)
        if (
            current is not None
            and int(current["active_downloads"] or 0) <= 0
            and str(current["state"] or "") == "downloading"
        ):
            conn.execute(
                "UPDATE export_jobs SET state = 'ready', active_downloads = 0, "
                "updated_at = ? WHERE id = ?",
                (to_iso(datetime.now(tz=timezone.utc)), job_id),
            )
        conn.commit()
    finally:
        conn.close()


def cancel_job(
    conn: sqlite3.Connection, settings: Settings, job_id: str, now: datetime
) -> dict:
    row = _job_row(conn, job_id)
    if row is None:
        raise ApiError(404, "export_not_found", "Экспорт не найден.")
    state = str(row["state"] or "")
    active = int(row["active_downloads"] or 0) if "active_downloads" in row.keys() else 0
    if state == "downloading" or active > 0:
        raise ApiError(409, "export_downloading", "Архив уже скачивается.")
    if state in ("cancelled", "error"):
        _cleanup_job_files(settings, job_id)
        _drop_job_reservation(job_id)
        return {"job": job_payload(row)}
    _cleanup_job_files(settings, job_id)
    _drop_job_reservation(job_id)
    conn.execute(
        "UPDATE export_jobs SET state = 'cancelled', archive_path = NULL, updated_at = ? "
        "WHERE id = ?",
        (to_iso(now), job_id),
    )
    conn.commit()
    return {"job": job_payload(_job_row(conn, job_id))}


def retry_job(
    conn: sqlite3.Connection, settings: Settings, job_id: str, now: datetime
) -> dict:
    row = _job_row(conn, job_id)
    if row is None:
        raise ApiError(404, "export_not_found", "Экспорт не найден.")
    if str(row["state"] or "") != "error":
        raise ApiError(409, "export_not_retryable", "Повторить можно только неудачный экспорт.")
    _cleanup_job_files(settings, job_id)
    # A retry recomputes its requirement against current free space, so the old
    # claim (sized for the previous attempt) must not linger.
    _drop_job_reservation(job_id)
    conn.execute(
        "UPDATE export_jobs SET state = 'queued', processed = 0, archive_path = NULL, "
        "archive_name = NULL, size = NULL, error = NULL, missing = NULL, finished_at = NULL, "
        "expires_at = NULL, active_downloads = 0, updated_at = ? WHERE id = ?",
        (to_iso(now), job_id),
    )
    conn.commit()
    return {"job": {"id": job_id, "state": "queued", "processed": 0, "total": int(row["total"] or 0), "progress": 0.0}}



def archive_file(
    conn: sqlite3.Connection, settings: Settings, job_id: str
) -> tuple[Path, str]:
    row = _job_row(conn, job_id)
    if row is None:
        raise ApiError(404, "export_not_found", "Экспорт не найден.")
    if str(row["state"] or "") not in ("ready", "downloading") or not row["archive_path"]:
        raise ApiError(409, "export_not_ready", "Архив ещё не готов.")
    path = Path(str(row["archive_path"]))
    if not is_relative_to(path, settings.export_dir) or not path.exists():
        raise ApiError(404, "archive_not_found", "Файл архива не найден.")
    return path, str(row["archive_name"] or path.name)


def cleanup_exports(
    conn: sqlite3.Connection, settings: Settings, now: datetime
) -> int:
    media.cleanup_file_holds(conn, now)
    removed = 0
    rows = conn.execute("SELECT * FROM export_jobs").fetchall()
    for row in rows:
        job_id = str(row["id"])
        state = str(row["state"] or "")
        active = int(row["active_downloads"] or 0) if "active_downloads" in row.keys() else 0
        expires = parse_iso(row["expires_at"])
        if expires is None:
            finished = parse_iso(row["finished_at"])
            if finished is not None:
                expires = finished + timedelta(
                    hours=max(0.0, float(settings.export_ttl_hours or 6.0))
                )
        expired = expires is not None and expires <= now
        if active > 0 or state == "downloading":
            # TTL only applies to an unused ready archive. While any concrete
            # transfer is registered (or a legacy global state has not been
            # reconciled yet), the file stays. Independent jobs are unaffected.
            if not row["archive_path"] or not Path(str(row["archive_path"])).exists():
                _cleanup_job_files(settings, job_id)
                conn.execute(
                    "UPDATE export_jobs SET state = 'error', active_downloads = 0, "
                    "error = ?, updated_at = ? WHERE id = ?",
                    ("Файл архива не найден.", to_iso(now), job_id),
                )
            elif active == 0:
                conn.execute(
                    "UPDATE export_jobs SET state = 'ready', updated_at = ? WHERE id = ?",
                    (to_iso(now), job_id),
                )
            continue
        if expired or state in ("cancelled", "error"):
            _cleanup_job_files(settings, job_id)
            if expired:
                conn.execute("DELETE FROM export_jobs WHERE id = ?", (job_id,))
                removed += 1
        elif state == "ready":
            if not row["archive_path"] or not Path(str(row["archive_path"])).exists():
                _cleanup_job_files(settings, job_id)
                conn.execute(
                    "UPDATE export_jobs SET state = 'error', error = ?, updated_at = ? "
                    "WHERE id = ?",
                    ("Файл архива не найден.", to_iso(now), job_id),
                )
        elif state in ("queued", "preparing"):
            created = parse_iso(row["created_at"])
            ttl = timedelta(hours=max(0.0, float(settings.export_ttl_hours or 6.0)))
            if created is not None and now - created > ttl:
                _cleanup_job_files(settings, job_id)
                conn.execute(
                    "UPDATE export_jobs SET state = 'error', error = ?, updated_at = ? "
                    "WHERE id = ?",
                    ("Экспорт прерван.", to_iso(now), job_id),
                )
    tmp_root = settings.export_dir / "tmp"
    if tmp_root.is_dir():
        for entry in tmp_root.iterdir():
            try:
                modified = datetime.fromtimestamp(entry.stat().st_mtime, tz=now.tzinfo)
            except OSError:
                continue
            ttl = timedelta(hours=max(0.0, float(settings.export_ttl_hours or 6.0)))
            if now - modified > ttl:
                if entry.is_dir():
                    shutil.rmtree(entry, ignore_errors=True)
                else:
                    try:
                        entry.unlink(missing_ok=True)
                    except OSError:
                        pass
    conn.commit()
    _release_finished_job_reservations(conn)
    return removed


def startup_cleanup(conn: sqlite3.Connection, settings: Settings, now: datetime) -> None:
    settings.export_dir.mkdir(parents=True, exist_ok=True)
    # No HTTP response survives a process restart. Clear concrete file leases
    # and per-job transfer counters conservatively before reconciling jobs.
    media.clear_file_holds(conn)
    # Fresh process: no queued job keeps a space claim across a restart.
    release_all_space_reservations()
    conn.execute("UPDATE export_jobs SET active_downloads = 0")
    tmp_root = settings.export_dir / "tmp"
    if tmp_root.is_dir():
        for entry in list(tmp_root.iterdir()):
            try:
                if entry.is_dir():
                    shutil.rmtree(entry, ignore_errors=True)
                else:
                    entry.unlink(missing_ok=True)
            except OSError:
                continue
    for row in conn.execute("SELECT * FROM export_jobs").fetchall():
        job_id = str(row["id"])
        state = str(row["state"] or "")
        if state in ("queued", "preparing"):
            _cleanup_job_files(settings, job_id)
            conn.execute(
                "UPDATE export_jobs SET state = 'error', active_downloads = 0, "
                "error = ?, updated_at = ? WHERE id = ?",
                ("Экспорт прерван перезапуском сервиса.", to_iso(now), job_id),
            )
        elif state == "downloading":
            missing = not row["archive_path"] or not Path(str(row["archive_path"])).exists()
            if missing:
                _cleanup_job_files(settings, job_id)
                conn.execute(
                    "UPDATE export_jobs SET state = 'error', active_downloads = 0, "
                    "error = ?, updated_at = ? WHERE id = ?",
                    ("Файл архива не найден.", to_iso(now), job_id),
                )
            else:
                conn.execute(
                    "UPDATE export_jobs SET state = 'ready', active_downloads = 0, "
                    "updated_at = ? WHERE id = ?",
                    (to_iso(now), job_id),
                )
        elif state == "ready":
            expires = parse_iso(row["expires_at"])
            missing = not row["archive_path"] or not Path(str(row["archive_path"])).exists()
            if (expires is not None and expires <= now) or missing:
                _cleanup_job_files(settings, job_id)
                if expires is not None and expires <= now:
                    conn.execute("DELETE FROM export_jobs WHERE id = ?", (job_id,))
                else:
                    conn.execute(
                        "UPDATE export_jobs SET state = 'error', active_downloads = 0, "
                        "error = ?, updated_at = ? WHERE id = ?",
                        ("Файл архива не найден.", to_iso(now), job_id),
                    )
        elif state in ("cancelled", "error"):
            _cleanup_job_files(settings, job_id)
            conn.execute(
                "UPDATE export_jobs SET active_downloads = 0 WHERE id = ?", (job_id,)
            )
    conn.commit()
