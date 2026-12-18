"""Admin API: library, playlists, rotation, schedule, queue, station, settings."""

from __future__ import annotations

import dataclasses
import json
import os
import shutil
import sqlite3
import threading
import uuid
from datetime import datetime, timedelta
from pathlib import Path

from fastapi import APIRouter, Body, Depends, File, Form, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse
from starlette.background import BackgroundTask

from . import api_exports, db, dns_status, exports, media, playback_operations, playlists, queue_engine, randomness, scheduler, uploads
from .enrichment import api as enrichment_api, store as enrichment_store
from .auth import get_conn, require_csrf, require_session
from .config import (
    SUPPORTED_BITRATES,
    SYSTEM_PLAYLIST_ID,
    Settings,
    public_api_prefix,
    public_stream_prefix,
)
from .models import (
    REPEAT_MODES,
    ROTATION_MODES,
    TRANSITIONS,
    hhmm_to_minutes,
    minutes_to_hhmm,
    playlist_membership_counts,
    playlist_payload,
    public_cover_url,
    schedule_rule_payload,
    source_payload,
    track_payload,
)
from .public_origins import (
    normalize_origin,
    origin_entries,
    safe_public_base,
)
from .api_public import public_base, request_public_base
from .error_text import sanitize_user_error
from .util import ApiError, escape_liq_string, is_relative_to, parse_iso, to_iso, write_existing_text_in_place

router = APIRouter(prefix="/api/admin", tags=["admin"], dependencies=[Depends(require_session)])


def _now(request: Request) -> datetime:
    return request.app.state.clock.now()


def _settings(request: Request) -> Settings:
    return request.app.state.settings


def _sync_once(request: Request, conn) -> bool:
    return queue_engine.sync_engine(
        conn,
        request.app.state.settings,
        request.app.state.engine,
        now=request.app.state.clock.now(),
        sync_state=getattr(request.app.state, "sync_state", None),
    )


def _sync(request: Request, conn) -> bool:
    """Sync the engine; briefly wait only for a cold-start command socket.

    A unit can be active while Liquidsoap has not created its UNIX socket yet.
    In that specific window a failed sync is retried once after a bounded wait.
    The wait helper returns immediately when the socket already exists, so the
    socket may appear between the failed attempt and this check without losing
    the retry. Every other failure (unit inactive, unexpected reply) is
    returned as-is.
    """

    if request.app.state.station.desired(conn) != "playing":
        return False
    if _sync_once(request, conn):
        return True
    station = request.app.state.station
    now = request.app.state.clock.now()
    if station.desired(conn) != "playing":
        return False
    if not station.unit_info(now)[0]:
        return False
    # A starting unit is required. The wait helper returns True without
    # sleeping when the socket already exists, covering the N=0 gap between the
    # failed attempt and this check; it polls only while it is still absent.
    if not station.wait_for_engine_socket(conn, now):
        return False
    return _sync_once(request, conn)


def _engine_sync_error(
    request: Request, conn, message: str, *, extra: dict | None = None
) -> ApiError:
    """Honest error for a failed sync, distinguishing a starting engine."""

    station = request.app.state.station
    if station.engine_socket_pending(conn, request.app.state.clock.now()):
        return ApiError(
            409,
            "engine_starting",
            "Источник применён, движок запускается. Очередь подтвердится "
            "автоматически, повторять действие не нужно.",
            extra=extra,
        )
    return ApiError(502, "engine_sync_failed", message, extra=extra)


def _single_pending_delete_extra(
    request: Request,
    conn: sqlite3.Connection,
    track_id: str,
    path_hint: str | None,
    *,
    mode: str,
    current: bool,
    skipped: bool = False,
) -> dict:
    """Structured pending-delete state for a failed delete mutation.

    A sync/skip failure happens after the track is already excluded from the
    library, so the client must refresh and show the real pending outcome
    instead of treating the HTTP error as "nothing changed".
    """

    status = media.track_delete_status(
        conn,
        _settings(request),
        track_id,
        path_hint=path_hint,
    )
    return {
        "track_id": track_id,
        "deleted": bool(status["deleted"]),
        "pending": bool(status["pending"]),
        "pending_reason": status["pending_reason"],
        "pending_reason_code": status["pending_reason_code"],
        "file_removed": bool(status["file_removed"]),
        "shared_file": bool(status["shared_file"]),
        "mode": mode,
        "current": bool(current),
        "skipped": bool(skipped),
    }


def _bulk_pending_delete_extra(
    request: Request,
    conn: sqlite3.Connection,
    track_ids: list[str],
    path_hints: dict[str, str | None],
    *,
    mode: str,
    current: list[str],
    skipped: bool = False,
) -> dict:
    settings = _settings(request)
    statuses = {
        track_id: media.track_delete_status(
            conn, settings, track_id, path_hint=path_hints.get(track_id)
        )
        for track_id in track_ids
    }
    return {
        "marked": list(track_ids),
        "track_ids": list(track_ids),
        "deleted": [],
        "pending": list(track_ids),
        "pending_reasons": {
            track_id: statuses[track_id]["pending_reason"]
            for track_id in track_ids
            if statuses[track_id]["pending_reason"]
        },
        "pending_reason_codes": {
            track_id: statuses[track_id]["pending_reason_code"]
            for track_id in track_ids
            if statuses[track_id]["pending_reason_code"]
        },
        "file_removed": {
            track_id: bool(statuses[track_id]["file_removed"])
            for track_id in track_ids
        },
        "shared_files": {
            track_id: bool(statuses[track_id]["shared_file"])
            for track_id in track_ids
        },
        "mode": mode,
        "current": list(current),
        "skipped": bool(skipped),
    }


def _queue_sync(request: Request, conn) -> bool:
    if request.app.state.station.desired(conn) != "playing":
        return False
    if not _sync(request, conn):
        raise _engine_sync_error(
            request,
            conn,
            "Движок не подтвердил изменение очереди. Повторите попытку.",
        )
    return True


def _applied_revision_db(conn) -> int | None:
    try:
        raw = db.get_setting(conn, "applied_revision", "0")
        return int(raw or 0)
    except (TypeError, ValueError, sqlite3.Error):
        return None


def _applied_revision(request: Request) -> int | None:
    value = getattr(request.app.state, "sync_state", {}).get("applied_revision")
    if value is None:
        conn = db.open_db(request.app.state.settings)
        try:
            value = _applied_revision_db(conn)
        finally:
            conn.close()
    return int(value) if value is not None else None


def _request_state_revision(body, *, required: bool = False) -> int | None:
    """Parse an optimistic ``state_revision`` from a JSON body.

    Protected programming mutations pass ``required=True``: a missing or null
    value is rejected with ``state_revision_required`` before any side effect.
    """

    if not isinstance(body, dict) or "state_revision" not in body or body.get("state_revision") is None:
        if required:
            raise ApiError(
                422,
                "state_revision_required",
                "Передайте актуальную ревизию состояния.",
                {"state_revision": "Обязательное поле."},
            )
        return None
    raw = body.get("state_revision")
    if isinstance(raw, bool):
        raise ApiError(422, "invalid_revision", "Некорректная ревизия состояния.")
    if isinstance(raw, int):
        value = raw
    elif isinstance(raw, str):
        text = raw.strip()
        if not text or not text.lstrip("+").isdigit():
            raise ApiError(422, "invalid_revision", "Некорректная ревизия состояния.")
        value = int(text)
    else:
        raise ApiError(422, "invalid_revision", "Некорректная ревизия состояния.")
    if value < 0:
        raise ApiError(422, "invalid_revision", "Некорректная ревизия состояния.")
    return value


def _state_payload(
    request: Request,
    conn: sqlite3.Connection,
    now: datetime | None = None,
) -> dict:
    settings = _settings(request)
    now = now or _now(request)
    status = request.app.state.station.status(conn, now)
    request.app.state.station_status = status
    state = queue_engine.station_state(
        conn,
        settings,
        now,
        status=status,
        engine_instance=request.app.state.station.engine_instance(),
    )
    return {
        **state,
        "station": status,
        "applied_revision": _applied_revision(request),
        "server_time": to_iso(now),
    }


def _check_state_revision(
    request: Request,
    conn: sqlite3.Connection,
    body,
    *,
    now: datetime | None = None,
    current_factory=None,
    required: bool = True,
) -> None:
    """Require the current optimistic revision before any side effect."""

    provided = _request_state_revision(body, required=required)
    if provided is None:
        return
    current = queue_engine.state_revision(conn)
    if provided != current:
        state = _state_payload(request, conn, now)
        extra: dict = {
            "state_revision": current,
            "state": state,
            "applied_revision": state.get("applied_revision"),
        }
        if current_factory is not None:
            try:
                extra["current"] = current_factory()
            except Exception:  # noqa: BLE001 - conflict payload is best effort
                pass
        raise ApiError(
            409,
            "stale_state",
            "Состояние эфира уже изменилось в другой вкладке. Обновите данные и повторите.",
            extra=extra,
        )


def _operation_key(
    request: Request, body: dict | None = None
) -> tuple[str | None, str | None]:
    """Extract client correlation: JSON operation_id or Idempotency-Key header."""

    data = body if isinstance(body, dict) else {}
    raw_body_id = data.get("operation_id")
    raw_header_id = request.headers.get("x-operation-id")
    raw_header_key = request.headers.get("idempotency-key")
    body_key = data.get("idempotency_key")
    operation_id = None
    for candidate in (raw_body_id, raw_header_id):
        if candidate is None or (isinstance(candidate, str) and not candidate.strip()):
            continue
        operation_id = playback_operations.normalize_operation_id(candidate)
        if operation_id is None:
            raise ApiError(
                422,
                "invalid_operation_id",
                "Некорректный идентификатор операции.",
            )
        break
    idempotency_key = None
    for candidate in (raw_header_key, body_key):
        if candidate is None or (isinstance(candidate, str) and not candidate.strip()):
            continue
        idempotency_key = playback_operations.normalize_idempotency_key(candidate)
        if idempotency_key is None:
            raise ApiError(
                422,
                "invalid_idempotency_key",
                "Некорректный ключ идемпотентности.",
            )
        break
    return operation_id, idempotency_key


def _sync_outcome(
    conn, synced: bool, *, operation_id: str | None = None
) -> tuple[str, str | None]:
    """Distinguish an applied sync, an honest error, and a pending sync."""

    if synced:
        return "applied", None
    if operation_id:
        row = playback_operations.serialize(
            playback_operations.get_operation(conn, operation_id)
        )
        if row and row["phase"] == "failed":
            return "error", "engine_sync_failed"
        # A lifecycle operation in grace/socket/ACK wait is preparation, not a
        # terminal error even if the first sync attempt returned unavailable.
        return "pending", None
    if db.get_setting(conn, "_engine_sync_error"):
        return "error", "engine_sync_failed"
    return "pending", None


def _application_fields(
    request: Request, conn: sqlite3.Connection, synced: bool
) -> dict:
    playing = request.app.state.station.desired(conn) == "playing"
    if not playing:
        return {"engine_synced": False, "application": "saved"}
    application, error = _sync_outcome(conn, synced)
    payload: dict = {
        "engine_synced": bool(synced),
        "application": application,
    }
    if error:
        payload["error"] = error
    return payload


def _prefetch_shuffle_source(
    request: Request, conn: sqlite3.Connection, playlist_id: str | None = None
) -> None:
    """Best-effort, non-blocking prefetch for a shuffle-enabled source."""

    try:
        settings = _settings(request)
        if not (settings.anu_api_key or settings.lfdr_api_url):
            return
        if not playlist_id:
            playlist_id = queue_engine.program_playlist_id(conn, _now(request))
        if not playlist_id:
            return
        row = conn.execute(
            "SELECT shuffle FROM playlists WHERE id = ?", (playlist_id,)
        ).fetchone()
        if row is None or not int(row["shuffle"] or 0):
            return
        if playlist_id == SYSTEM_PLAYLIST_ID:
            counted = conn.execute(
                "SELECT COUNT(*) FROM tracks WHERE pending_delete = 0"
            ).fetchone()
        else:
            counted = conn.execute(
                "SELECT COUNT(*) FROM playlist_tracks pt "
                "JOIN tracks t ON t.id = pt.track_id "
                "WHERE pt.playlist_id = ? AND t.pending_delete = 0",
                (playlist_id,),
            ).fetchone()
        count = int(counted[0] or 0) if counted is not None else 0
        if count < 2:
            return
        randomness.prefetch(settings, randomness.needed_bytes_for_tracks(count))
    except Exception:  # noqa: BLE001 - prefetch must never affect the route
        return


# --- Batch upload membership coalescing (§2.3 / Q09) ------------------------
#
# The upload dialog sends one request per file and keeps the same batch_id for
# the whole batch. Reconciling the queue after every file would mean N signature
# updates, N pass replenishments and N QRNG operations for a single batch. Each
# completed track row is committed by ``uploads.receive_upload`` and is visible
# in the library / system playlist immediately; only the derived queue update is
# accumulated per batch and applied once at the first point the queue actually
# needs it. Pending decisions and cancellations flush the accumulated IDs so a
# partial batch never loses the successful files.

# Treat the queue window as short when fewer automatic positions are armed than
# the configured depth: the next real start will need a membership update.
_UPLOAD_MEMBERSHIP_LOCK = threading.Lock()
# The registry is only a coalescing hint; the stored source signature remains
# authoritative. Bound it so abandoned successful batches cannot grow memory.
_UPLOAD_MEMBERSHIP_MAX_IDS = 10_000


def _register_upload_additions(request: Request, batch_id: str, track_id: str) -> None:
    with _UPLOAD_MEMBERSHIP_LOCK:
        registry = getattr(request.app.state, "upload_membership", None)
        if registry is None:
            registry = {}
            request.app.state.upload_membership = registry
        bucket = registry.setdefault(str(batch_id), set())
        bucket.add(str(track_id))
        if sum(len(items) for items in registry.values()) > _UPLOAD_MEMBERSHIP_MAX_IDS:
            # Dropping hints never drops a track: the next queue pass reads the
            # full membership signature from the database.
            registry.clear()
            registry[str(batch_id)] = {str(track_id)}


def _batch_has_upload_additions(request: Request, batch_id: str) -> bool:
    with _UPLOAD_MEMBERSHIP_LOCK:
        registry = getattr(request.app.state, "upload_membership", None) or {}
        return bool(registry.get(str(batch_id)))


def _clear_upload_membership(request: Request, batch_id: str | None = None) -> None:
    with _UPLOAD_MEMBERSHIP_LOCK:
        registry = getattr(request.app.state, "upload_membership", None)
        if not registry:
            return
        if batch_id is None:
            registry.clear()
        else:
            registry.pop(str(batch_id), None)


def _library_membership_relevant(request: Request, conn, now) -> bool:
    """True when a library change can touch the actual or armed source."""

    if request.app.state.station.desired(conn) != "playing":
        return False
    if queue_engine.program_playlist_id(conn, now) == SYSTEM_PLAYLIST_ID:
        return True
    pending = queue_engine.pending_source(conn)
    return bool(
        pending
        and str(pending.get("playlist_id") or "") == SYSTEM_PLAYLIST_ID
    )


def _upload_membership_due(request: Request, conn, now) -> bool:
    """Apply now when the queue is empty or its automatic window is short."""

    if not _library_membership_relevant(request, conn, now):
        return False
    depth = max(1, db.get_int_setting(conn, "queue_depth", 6))
    automatic = [
        row for row in queue_engine.future_positions(conn) if not row["manual"]
    ]
    return len(automatic) < depth


def _flush_upload_membership(request: Request, conn, now) -> str:
    """One coalesced reconciliation for every accumulated upload addition."""

    if not _library_membership_relevant(request, conn, now):
        _clear_upload_membership(request)
        return "saved"
    queue_engine.apply_membership_changes(conn, request.app.state.settings, now)
    # ``apply_membership_changes`` reconciles the full current signature, so
    # every accumulated batch is covered by this single pass.
    _clear_upload_membership(request)
    synced = _sync(request, conn)
    request.app.state.scheduler.wake()
    application, _error = _sync_outcome(conn, synced)
    return application


def _cycle_state_includes(conn, key: str, track_id: str) -> bool:
    """Membership in the composition of one actual pass."""

    state = db.get_json_setting(conn, f"_cycle:{key}", None)
    if not isinstance(state, dict):
        return False
    return str(track_id) in {str(item) for item in state.get("order") or []}


def _cycle_keys(conn, playlist_id: str, now) -> list[str]:
    """Pass keys that can actually hold this playlist's current pass.

    A playlist is programmed through its own key, or through a rotation /
    schedule / override source that owns its own pass key. A playlist that is
    neither on air nor armed has no current pass at all: its old state is not a
    current cycle, so nothing may be reported as included.
    """

    keys: list[str] = []
    diagnostic = queue_engine.source_diagnostic(conn, now)
    source = diagnostic.get("source")
    if source is not None and source.playlist_id == playlist_id:
        keys.append(str(source.key))
    pending = queue_engine.pending_source(conn)
    if pending is not None and str(pending.get("playlist_id") or "") == playlist_id:
        armed = (
            SYSTEM_PLAYLIST_ID
            if playlist_id == SYSTEM_PLAYLIST_ID
            else f"playlist:{playlist_id}"
        )
        if armed not in keys:
            keys.append(armed)
    return keys


def _track_in_cycle(conn, playlist_id: str, track_id: str, now) -> bool:
    """Membership in the actual pass, not merely in the visible window."""

    return any(
        _cycle_state_includes(conn, key, track_id)
        for key in _cycle_keys(conn, playlist_id, now)
    )


def _in_current_cycle(conn, playlist_id: str, track_ids, now) -> tuple[bool, list[dict]]:
    """Per-track pass membership plus an aggregate that needs full success."""

    keys = _cycle_keys(conn, playlist_id, now)
    items = [
        {
            "track_id": str(track_id),
            "in_current_cycle": any(
                _cycle_state_includes(conn, key, track_id) for key in keys
            ),
        }
        for track_id in track_ids
    ]
    aggregate = bool(items) and all(item["in_current_cycle"] for item in items)
    return aggregate, items


def _batch_saved_track_ids(batch) -> list[str]:
    """Track ids reported by a batch payload, in batch order."""

    ids: list[str] = []
    for item in (batch or {}).get("items") or []:
        if not isinstance(item, dict):
            continue
        if str(item.get("state") or "") not in ("added", "saved"):
            continue
        metadata = item.get("metadata") if isinstance(item.get("metadata"), dict) else {}
        track_id = str(metadata.get("saved_track_id") or item.get("id") or "")
        if track_id and track_id not in ids:
            ids.append(track_id)
    return ids


def _replace_application(request: Request, conn, changed: bool) -> dict:
    """Rebuild the queue and force one sync after replacing audio files.

    The replace can affect any source, so this is not limited to the library
    playlist. When the station is stopped nothing has to be confirmed: the
    on-disk queue is authoritative and the next start refreshes every link.
    """

    now = request.app.state.clock.now()
    if changed:
        queue_engine.bump_state_revision(conn)
        queue_engine.bump_queue_revision(conn)
        conn.commit()
        queue_engine.ensure_queue(conn, request.app.state.settings, now)
        conn.commit()
    if not changed or request.app.state.station.desired(conn) != "playing":
        synced = True
    else:
        synced = queue_engine.sync_engine(
            conn,
            request.app.state.settings,
            request.app.state.engine,
            now=now,
            force=True,
            sync_state=getattr(request.app.state, "sync_state", None),
        )
    request.app.state.scheduler.wake()
    error = None
    if not changed or request.app.state.station.desired(conn) != "playing":
        application = "saved"
    else:
        application, error = _sync_outcome(conn, synced)
    payload = {
        "application": application,
        "engine_synced": bool(synced),
        "state_revision": queue_engine.state_revision(conn),
        "applied_revision": _applied_revision(request),
    }
    if error:
        payload["error"] = error
    return payload


ENGINE_SETTING_KEYS = ("station_name", "station_description", "station_genre", "bitrate")


def _write_engine_files(settings: Settings, values: dict, changed: dict) -> None:
    """Rewrite Liquidsoap include files that actually changed.

    The engine script includes these files and expects plain bindings
    (`encoder_bitrate = 128`, `station_name = "..."`); the `:=` operator is
    rejected by liquidsoap 2.2.4.
    """

    if "bitrate" in changed:
        write_existing_text_in_place(
            settings.encoder_file, f"encoder_bitrate = {int(values['bitrate'])}\n"
        )
    station_keys = {"station_name", "station_description", "station_genre"}
    if station_keys & set(changed):
        text = (
            f'station_name = "{escape_liq_string(values.get("station_name", ""))}"\n'
            f'station_description = "{escape_liq_string(values.get("station_description", ""))}"\n'
            f'station_genre = "{escape_liq_string(values.get("station_genre", ""))}"\n'
        )
        write_existing_text_in_place(settings.station_file, text)


# ---------------------------------------------------------------------------
# Library
# ---------------------------------------------------------------------------


SORT_COLUMNS = {
    "title": "py_lower(COALESCE(title, ''))",
    "artist": "py_lower(COALESCE(artist, ''))",
    "album": "py_lower(COALESCE(album, ''))",
    "duration": "COALESCE(duration, 0)",
    "created": "created_at",
}


@router.get("/tracks")
def list_tracks(
    request: Request,
    q: str = "",
    sort: str = "created",
    order: str = "desc",
    limit: int = 50,
    offset: int = 0,
    has_proposal: str = "",
    conn: sqlite3.Connection = Depends(get_conn),
):
    settings = _settings(request)
    column = SORT_COLUMNS.get(sort)
    if column is None:
        raise ApiError(422, "invalid_sort", "Недопустимая сортировка.")
    direction = "ASC" if str(order).lower() == "asc" else "DESC"
    limit = max(1, min(int(limit or 50), 200))
    offset = max(0, int(offset or 0))
    base_where = "WHERE pending_delete = 0"
    params: list = []
    text = (q or "").strip().lower()
    if text:
        escaped = text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        pattern = f"%{escaped}%"
        base_where += (
            " AND (py_lower(title) LIKE ? ESCAPE '\\' OR py_lower(COALESCE(artist, '')) LIKE ? ESCAPE '\\' "
            "OR py_lower(COALESCE(album, '')) LIKE ? ESCAPE '\\')"
        )
        params.extend([pattern, pattern, pattern])
    want_proposal = str(has_proposal or "").strip().lower() in {
        "1",
        "true",
        "yes",
        "on",
    }
    valid_proposal_ids = sorted(
        enrichment_api.valid_proposal_track_ids(conn, settings)
    )
    if valid_proposal_ids:
        placeholders = ",".join("?" for _ in valid_proposal_ids)
        valid_clause = f" AND id IN ({placeholders})"
        proposal_tracks_total = conn.execute(
            f"SELECT COUNT(*) AS count FROM tracks {base_where}{valid_clause}",
            (*params, *valid_proposal_ids),
        ).fetchone()["count"]
    else:
        valid_clause = " AND 0"
        proposal_tracks_total = 0
    where = base_where
    query_params = list(params)
    if want_proposal:
        where += valid_clause
        if valid_proposal_ids:
            query_params.extend(valid_proposal_ids)
    total = conn.execute(f"SELECT COUNT(*) AS count FROM tracks {where}", query_params).fetchone()["count"]
    rows = conn.execute(
        f"SELECT * FROM tracks {where} ORDER BY {column} {direction}, rowid ASC LIMIT ? OFFSET ?",
        (*query_params, limit, offset),
    ).fetchall()
    counts = playlist_membership_counts(conn, [row["id"] for row in rows])
    proposals = enrichment_api.proposal_map(conn, rows, settings=settings)
    items = []
    for row in rows:
        item = track_payload(row, settings, playlists_count=counts.get(str(row["id"]), 0))
        item["proposal"] = proposals.get(str(row["id"]))
        items.append(item)
    return {
        "items": items,
        "total": int(total or 0),
        "library": db.library_totals(conn),
        "proposal_tracks_total": int(proposal_tracks_total or 0),
    }


@router.get("/tracks/ids")
def list_track_ids(
    request: Request,
    q: str = "",
    exclude_playlist_id: str = "",
    conn: sqlite3.Connection = Depends(get_conn),
):
    where = "WHERE pending_delete = 0"
    params: list = []
    text = (q or "").strip().lower()
    if text:
        escaped = text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        pattern = f"%{escaped}%"
        where += (
            " AND (py_lower(title) LIKE ? ESCAPE '\\' "
            "OR py_lower(COALESCE(artist, '')) LIKE ? ESCAPE '\\' "
            "OR py_lower(COALESCE(album, '')) LIKE ? ESCAPE '\\')"
        )
        params.extend([pattern, pattern, pattern])
    if exclude_playlist_id:
        if exclude_playlist_id == "library":
            where += " AND 0"
        else:
            where += (
                " AND id NOT IN (SELECT track_id FROM playlist_tracks WHERE playlist_id = ?)"
            )
            params.append(exclude_playlist_id)
    rows = conn.execute(
        f"SELECT id FROM tracks {where} ORDER BY created_at ASC, id ASC", params
    ).fetchall()
    ids = [str(row["id"]) for row in rows]
    return {"ids": ids, "total": len(ids)}


@router.post("/tracks/upload")
def upload_track(
    request: Request,
    file: UploadFile = File(...),
    batch_id: str | None = Form(None),
    conn: sqlite3.Connection = Depends(get_conn),
    session: dict = Depends(require_csrf),
):
    settings = _settings(request)
    result = uploads.receive_upload(
        conn, settings, file.file, file.filename, _now(request), batch_id=batch_id
    )
    if result["status"] == "added":
        now = _now(request)
        track_id = str(result["track"]["id"])
        queue_engine.bump_state_revision(conn)
        conn.commit()
        _register_upload_additions(request, result["batch_id"], track_id)
        if _upload_membership_due(request, conn, now):
            application = _flush_upload_membership(request, conn, now)
        elif _library_membership_relevant(request, conn, now):
            # The row is already visible in the library/system playlist; the
            # queue update rides with the rest of the batch and is applied by
            # the next queue pass or as soon as a position is actually needed.
            application = "pending"
        else:
            _clear_upload_membership(request, result["batch_id"])
            application = "saved"
        synced = application == "applied"
        payload = {
            "status": "added",
            "track": track_payload(result["track"], settings, include_source=True),
            "batch_id": result["batch_id"],
            "application": application,
            "in_current_cycle": _track_in_cycle(
                conn, SYSTEM_PLAYLIST_ID, track_id, now
            ),
            "engine_synced": synced,
            "state_revision": queue_engine.state_revision(conn),
            "applied_revision": _applied_revision(request),
        }
        if application == "error":
            payload["error"] = "engine_sync_failed"
        return JSONResponse(payload, status_code=201)
    return JSONResponse(
        {
            "status": "pending",
            "pending": result["pending"],
            "batch_id": result["batch_id"],
        },
        status_code=202,
    )


@router.get("/uploads/{batch_id}")
def get_upload_batch(
    batch_id: str,
    request: Request,
    conn: sqlite3.Connection = Depends(get_conn),
):
    payload = uploads.batch_payload(conn, _settings(request), batch_id)
    if payload is None:
        raise ApiError(404, "batch_not_found", "Загрузка не найдена.")
    return {"batch": payload}


@router.get("/uploads/{pending_id}/cover")
def get_pending_cover(
    pending_id: str,
    request: Request,
    conn: sqlite3.Connection = Depends(get_conn),
):
    row = conn.execute(
        "SELECT cover_temp FROM pending_uploads WHERE id = ?", (pending_id,)
    ).fetchone()
    if row is None or not row["cover_temp"]:
        raise ApiError(404, "cover_not_found", "Обложка не найдена.")
    path = Path(str(row["cover_temp"]))
    if not is_relative_to(path, _settings(request).pending_dir) or not path.exists():
        raise ApiError(404, "cover_not_found", "Обложка не найдена.")
    from PIL import Image

    try:
        with Image.open(path) as image:
            image_format = image.format
    except Exception:  # noqa: BLE001 - malformed pending cover
        raise ApiError(404, "cover_not_found", "Обложка не найдена.")
    media_type = {
        "JPEG": "image/jpeg",
        "PNG": "image/png",
        "WEBP": "image/webp",
    }.get(str(image_format or ""), "application/octet-stream")
    return FileResponse(
        path, media_type=media_type, headers={"Cache-Control": "private, max-age=0"}
    )


@router.post("/uploads/batch/{batch_id}/decide")
def decide_upload_batch(
    batch_id: str,
    request: Request,
    body: dict = Body(default={}),
    conn: sqlite3.Connection = Depends(get_conn),
    session: dict = Depends(require_csrf),
):
    data = body or {}
    action = str(data.get("action") or "")
    result = uploads.batch_decide(
        conn,
        _settings(request),
        batch_id,
        action,
        str(data.get("scope") or "all"),
        str(data.get("query") or ""),
        _now(request),
    )
    if action == "save" and result.get("processed"):
        queue_engine.bump_state_revision(conn)
        conn.commit()
        application = _flush_upload_membership(request, conn, _now(request))
        result["application"] = application
        result["engine_synced"] = application == "applied"
        if application == "error":
            result["error"] = "engine_sync_failed"
        cycle_ids = _batch_saved_track_ids(result.get("batch"))
        in_cycle, cycle_items = _in_current_cycle(
            conn, SYSTEM_PLAYLIST_ID, cycle_ids, _now(request)
        )
        flags = {item["track_id"]: item["in_current_cycle"] for item in cycle_items}
        for entry in (result.get("batch") or {}).get("items") or []:
            if not isinstance(entry, dict):
                continue
            metadata = (
                entry.get("metadata") if isinstance(entry.get("metadata"), dict) else {}
            )
            track_id = str(metadata.get("saved_track_id") or entry.get("id") or "")
            if track_id in flags:
                entry["in_current_cycle"] = flags[track_id]
        result["in_current_cycle"] = in_cycle
        result["in_current_cycle_items"] = cycle_items
        result["state_revision"] = queue_engine.state_revision(conn)
        result["applied_revision"] = _applied_revision(request)
    elif action == "replace":
        result.update(_replace_application(request, conn, bool(result.get("replaced"))))
    return result


@router.post("/uploads/batch/{batch_id}/cancel")
def cancel_upload_batch(
    batch_id: str,
    request: Request,
    conn: sqlite3.Connection = Depends(get_conn),
    session: dict = Depends(require_csrf),
):
    result = uploads.batch_cancel(conn, _settings(request), batch_id, _now(request))
    if _batch_has_upload_additions(request, batch_id):
        # Cancelling the remaining files must not lose the IDs that already
        # completed: fold them into the queue once, now that the batch is over.
        _flush_upload_membership(request, conn, _now(request))
    else:
        _clear_upload_membership(request, batch_id)
    return result


@router.post("/uploads/{pending_id}/decide")
def decide_upload(
    pending_id: str,
    request: Request,
    body: dict = Body(default={}),
    conn: sqlite3.Connection = Depends(get_conn),
    session: dict = Depends(require_csrf),
):
    data = body or {}
    action = str(data.get("action") or "")
    track_id = data.get("track_id")
    result = uploads.decide(
        conn,
        _settings(request),
        pending_id,
        action,
        _now(request),
        track_id=str(track_id) if track_id else None,
    )
    if action == "save":
        queue_engine.bump_state_revision(conn)
        conn.commit()
        application = _flush_upload_membership(request, conn, _now(request))
        result["application"] = application
        result["engine_synced"] = application == "applied"
        if application == "error":
            result["error"] = "engine_sync_failed"
        saved = result.get("track") if isinstance(result.get("track"), dict) else None
        pending_payload = (
            result.get("pending") if isinstance(result.get("pending"), dict) else {}
        )
        pending_metadata = (
            pending_payload.get("metadata")
            if isinstance(pending_payload.get("metadata"), dict)
            else {}
        )
        saved_id = str(
            (saved or {}).get("id") or pending_metadata.get("saved_track_id") or ""
        )
        in_cycle, cycle_items = _in_current_cycle(
            conn, SYSTEM_PLAYLIST_ID, [saved_id] if saved_id else [], _now(request)
        )
        result["in_current_cycle"] = in_cycle
        result["in_current_cycle_items"] = cycle_items
        result["state_revision"] = queue_engine.state_revision(conn)
        result["applied_revision"] = _applied_revision(request)
    elif action == "replace":
        result.update(
            _replace_application(request, conn, result.get("status") == "replaced")
        )
    return result


@router.patch("/tracks/{track_id}")
def patch_track(
    track_id: str,
    request: Request,
    body: dict = Body(...),
    conn: sqlite3.Connection = Depends(get_conn),
    session: dict = Depends(require_csrf),
):
    settings = _settings(request)
    now = _now(request)
    data = body or {}
    row = media.update_metadata(conn, track_id, data, now)
    changed_fields = {
        key: row[key]
        for key in ("title", "artist", "album", "genre", "year")
        if isinstance(data, dict) and key in data
    }
    if changed_fields:
        enrichment_store.on_manual_edit(
            conn, settings, track_id, fields=changed_fields, cover_action=None, now=now
        )
        conn.commit()
    return {"track": track_payload(row, settings, include_source=True)}


@router.put("/tracks/{track_id}")
def put_track_atomic(
    track_id: str,
    request: Request,
    title: str | None = Form(None),
    artist: str | None = Form(None),
    album: str | None = Form(None),
    cover_action: str = Form("keep"),
    cover: UploadFile | None = File(None),
    conn: sqlite3.Connection = Depends(get_conn),
    session: dict = Depends(require_csrf),
):
    fields: dict = {}
    if title is not None:
        fields["title"] = title
    if artist is not None:
        fields["artist"] = artist
    if album is not None:
        fields["album"] = album
    cover_stream = cover.file if cover is not None else None
    settings = _settings(request)
    now = _now(request)
    row = media.update_track_atomic(
        conn,
        settings,
        track_id,
        fields,
        cover_stream,
        cover_action,
        now,
    )
    if fields or cover_action in ("replace", "revert"):
        changes = {key: row[key] for key in fields if key in row.keys()}
        enrichment_store.on_manual_edit(
            conn,
            settings,
            track_id,
            fields=changes,
            cover_action=cover_action if cover_action in ("replace", "revert") else None,
            now=now,
        )
        conn.commit()
    return {"track": track_payload(row, settings, include_source=True)}


def _track_path_hint(conn: sqlite3.Connection, track_id: str) -> str | None:
    row = conn.execute(
        "SELECT path FROM tracks WHERE id = ?", (track_id,)
    ).fetchone()
    return str(row["path"] or "") if row is not None else None


@router.delete("/tracks/{track_id}")
def delete_track(
    track_id: str,
    request: Request,
    body: dict = Body(default={}),
    conn: sqlite3.Connection = Depends(get_conn),
    session: dict = Depends(require_csrf),
):
    settings = _settings(request)
    mode = str((body or {}).get("mode") or "after")
    if mode not in ("after", "now"):
        raise ApiError(422, "invalid_delete_mode", "Режим удаления должен быть after или now.")
    now = _now(request)
    path_hint = _track_path_hint(conn, track_id)
    result = media.delete_track(conn, settings, track_id, now, mode=mode)
    queue_engine.ensure_queue(conn, settings, now)
    synced = _sync(request, conn)
    playing = request.app.state.station.desired(conn) == "playing"
    skipped = False
    if result.get("current") and mode == "now" and playing:
        if not synced:
            media.mark_pending_reason(conn, track_id, "queue_sync_failed", now=now)
            conn.commit()
            request.app.state.scheduler.wake()
            raise _engine_sync_error(
                request,
                conn,
                "Не удалось подтвердить очередь перед удалением. Трек исключён и будет удалён позже.",
                extra=_single_pending_delete_extra(
                    request,
                    conn,
                    track_id,
                    path_hint,
                    mode=mode,
                    current=True,
                ),
            )
        current_position = conn.execute(
            "SELECT position_id FROM playback_state WHERE singleton = 1"
        ).fetchone()
        skip_position_id = (
            str(current_position["position_id"])
            if current_position is not None and current_position["position_id"]
            else ""
        )
        try:
            request.app.state.station.skip(conn)
        except ApiError as exc:
            media.mark_pending_reason(conn, track_id, "skip_failed", now=now)
            conn.commit()
            request.app.state.scheduler.wake()
            exc.extra.update(
                _single_pending_delete_extra(
                    request,
                    conn,
                    track_id,
                    path_hint,
                    mode=mode,
                    current=True,
                )
            )
            raise
        skipped = True
        if skip_position_id:
            db.set_setting(conn, f"_pending_delete_skip:{skip_position_id}", "1")
    purged = media.purge_confirmed(conn, settings, track_id, now=now)
    conn.commit()
    status = media.track_delete_status(
        conn, settings, track_id, path_hint=path_hint
    )
    request.app.state.scheduler.wake()
    return {
        **result,
        "deleted": bool(status["deleted"]),
        "pending": bool(status["pending"]),
        "pending_reason": status["pending_reason"],
        "pending_reason_code": status["pending_reason_code"],
        "file_removed": bool(status["file_removed"]),
        "shared_file": bool(status["shared_file"]),
        "skipped": skipped,
    }


@router.post("/tracks/bulk-delete")
def bulk_delete(
    request: Request,
    body: dict = Body(...),
    conn: sqlite3.Connection = Depends(get_conn),
    session: dict = Depends(require_csrf),
):
    ids = body.get("ids") if isinstance(body, dict) else None
    if not isinstance(ids, list) or not ids:
        raise ApiError(422, "invalid_ids", "Передайте список треков для удаления.")
    if len(ids) > 500:
        raise ApiError(422, "too_many_ids", "За один раз можно удалить не более 500 треков.")
    mode = str((body or {}).get("mode") or "after")
    if mode not in ("after", "now"):
        raise ApiError(422, "invalid_delete_mode", "Режим удаления должен быть after или now.")
    settings = _settings(request)
    now = _now(request)
    path_hints = {
        str(raw): _track_path_hint(conn, str(raw))
        for raw in ids
        if str(raw or "")
    }
    result = media.bulk_delete(
        conn, settings, [str(raw or "") for raw in ids], now, mode=mode
    )
    queue_engine.ensure_queue(conn, settings, now)
    synced = _sync(request, conn)
    playing = request.app.state.station.desired(conn) == "playing"
    skipped = False
    if result["current"] and mode == "now" and playing:
        if not synced:
            for track_id in result["marked"]:
                media.mark_pending_reason(
                    conn, track_id, "queue_sync_failed", now=now
                )
            conn.commit()
            request.app.state.scheduler.wake()
            raise _engine_sync_error(
                request,
                conn,
                "Не удалось подтвердить очередь перед удалением. Треки исключены и будут удалены позже.",
                extra=_bulk_pending_delete_extra(
                    request,
                    conn,
                    result["marked"],
                    path_hints,
                    mode=mode,
                    current=result["current"],
                ),
            )
        current_position = conn.execute(
            "SELECT position_id FROM playback_state WHERE singleton = 1"
        ).fetchone()
        skip_position_id = (
            str(current_position["position_id"])
            if current_position is not None and current_position["position_id"]
            else ""
        )
        try:
            request.app.state.station.skip(conn)
        except ApiError as exc:
            for track_id in result["marked"]:
                media.mark_pending_reason(conn, track_id, "skip_failed", now=now)
            conn.commit()
            request.app.state.scheduler.wake()
            exc.extra.update(
                _bulk_pending_delete_extra(
                    request,
                    conn,
                    result["marked"],
                    path_hints,
                    mode=mode,
                    current=result["current"],
                )
            )
            raise
        skipped = True
        if skip_position_id:
            db.set_setting(conn, f"_pending_delete_skip:{skip_position_id}", "1")
    purged: list[str] = []
    for track_id in result["marked"]:
        if media.purge_confirmed(conn, settings, track_id, now=now):
            purged.append(track_id)
    conn.commit()
    purged_set = set(purged)
    pending = [track_id for track_id in result["marked"] if track_id not in purged_set]
    statuses = {
        track_id: media.track_delete_status(
            conn, settings, track_id, path_hint=path_hints.get(track_id)
        )
        for track_id in result["marked"]
    }
    pending_reasons = {
        track_id: statuses[track_id]["pending_reason"]
        for track_id in pending
        if statuses[track_id]["pending_reason"]
    }
    file_removed = {
        track_id: bool(statuses[track_id]["file_removed"])
        for track_id in result["marked"]
    }
    shared_files = {
        track_id: bool(statuses[track_id]["shared_file"])
        for track_id in result["marked"]
    }
    request.app.state.scheduler.wake()
    return {
        **result,
        "deleted": purged,
        "purged": purged,
        "pending": pending,
        "pending_reasons": pending_reasons,
        "file_removed": file_removed,
        "shared_files": shared_files,
        "mode": mode,
        "skipped": skipped,
    }


AUDIO_TYPES = {
    ".mp3": "audio/mpeg",
    ".flac": "audio/flac",
    ".ogg": "audio/ogg",
    ".m4a": "audio/mp4",
}


@router.get("/tracks/{track_id}/stream")
def stream_track(
    track_id: str,
    request: Request,
    conn: sqlite3.Connection = Depends(get_conn),
):
    row = conn.execute(
        "SELECT * FROM tracks WHERE id = ? AND pending_delete = 0", (track_id,)
    ).fetchone()
    if row is None:
        raise ApiError(404, "track_not_found", "Трек не найден.")
    settings = _settings(request)
    path = media.resolve_track_path(settings, row)
    if not path.exists():
        raise ApiError(404, "file_not_found", "Файл трека не найден.")
    # Pin Range continuations to the exact content version. A replace keeps the
    # track ID but points at new bytes; an old If-Range validator must not be
    # silently continued from the new file.
    version = str(row["sha256"] or "")
    if not version:
        stat = path.stat()
        version = f"{stat.st_size}-{stat.st_mtime_ns}"
    etag = f'"{version}"'
    if request.headers.get("range") is not None:
        if_range = request.headers.get("if-range")
        if if_range is not None and if_range != etag:
            raise ApiError(
                409,
                "preview_version_changed",
                "Файл трека изменился во время предпрослушивания. Начните воспроизведение заново.",
            )
    return media.leased_file_response(
        conn,
        settings,
        path,
        "preview",
        _now(request),
        media_type=AUDIO_TYPES.get(str(row["ext"] or ""), "application/octet-stream"),
        headers={"Accept-Ranges": "bytes", "ETag": etag},
    )


@router.get("/tracks/{track_id}/cover")
def track_cover(
    track_id: str,
    request: Request,
    conn: sqlite3.Connection = Depends(get_conn),
):
    row = conn.execute(
        "SELECT * FROM tracks WHERE id = ? AND pending_delete = 0", (track_id,)
    ).fetchone()
    if row is None:
        raise ApiError(404, "cover_not_found", "Обложка не найдена.")
    path = media.effective_cover_path(_settings(request), row)
    if path is None:
        raise ApiError(404, "cover_not_found", "Обложка не найдена.")
    return FileResponse(path, media_type="image/jpeg")


@router.post("/tracks/{track_id}/cover")
def upload_track_cover(
    track_id: str,
    request: Request,
    file: UploadFile = File(...),
    conn: sqlite3.Connection = Depends(get_conn),
    session: dict = Depends(require_csrf),
):
    settings = _settings(request)
    row = conn.execute(
        "SELECT * FROM tracks WHERE id = ? AND pending_delete = 0", (track_id,)
    ).fetchone()
    if row is None:
        raise ApiError(404, "track_not_found", "Трек не найден.")
    name = media.save_custom_cover(settings, track_id, file.file)
    old = row["custom_cover_path"]
    now = _now(request)
    conn.execute(
        "UPDATE tracks SET custom_cover_path = ?, updated_at = ? WHERE id = ?",
        (name, to_iso(now), track_id),
    )
    enrichment_store.on_manual_edit(
        conn, settings, track_id, fields={}, cover_action="replace", now=now
    )
    conn.commit()
    if old and old != name:
        media.remove_custom_cover(settings, old)
    updated = conn.execute("SELECT * FROM tracks WHERE id = ?", (track_id,)).fetchone()
    return {"track": track_payload(updated, settings, include_source=True)}


@router.delete("/tracks/{track_id}/cover")
def delete_track_cover(
    track_id: str,
    request: Request,
    conn: sqlite3.Connection = Depends(get_conn),
    session: dict = Depends(require_csrf),
):
    settings = _settings(request)
    row = conn.execute(
        "SELECT * FROM tracks WHERE id = ? AND pending_delete = 0", (track_id,)
    ).fetchone()
    if row is None:
        raise ApiError(404, "track_not_found", "Трек не найден.")
    now = _now(request)
    media.remove_custom_cover(settings, row["custom_cover_path"])
    conn.execute(
        "UPDATE tracks SET custom_cover_path = NULL, updated_at = ? WHERE id = ?",
        (to_iso(now), track_id),
    )
    enrichment_store.on_manual_edit(
        conn, settings, track_id, fields={}, cover_action="revert", now=now
    )
    conn.commit()
    updated = conn.execute("SELECT * FROM tracks WHERE id = ?", (track_id,)).fetchone()
    return {"track": track_payload(updated, settings, include_source=True)}


@router.get("/tracks/{track_id}/download")
def download_track(
    track_id: str,
    request: Request,
    mode: str = "tags",
    conn: sqlite3.Connection = Depends(get_conn),
):
    path, media_type, disposition, cleanup = exports.single_download(
        conn, _settings(request), track_id, mode, _now(request)
    )
    background = BackgroundTask(cleanup.unlink, missing_ok=True) if cleanup else None
    return FileResponse(
        path,
        media_type=media_type,
        headers={"Content-Disposition": disposition},
        background=background,
    )


def _after_manual_change(
    request: Request,
    conn,
    settings,
    skip: bool,
    position_id: str | None = None,
) -> dict:
    now = _now(request)
    queue_engine.ensure_queue(conn, settings, now)
    synced = _sync(request, conn)
    if skip:
        if not synced:
            if request.app.state.station.engine_socket_pending(conn, now):
                # Cold start: the manual position is already applied. Keep it
                # for the scheduler instead of cancelling/rebuilding the queue.
                raise _engine_sync_error(
                    request,
                    conn,
                    "Движок не подтвердил очередь. Трек не запущен, попробуйте снова.",
                )
            # Never skip into a track the engine did not confirm. Roll the
            # manual position back so the previous queue stays intact.
            if position_id:
                conn.execute("DELETE FROM queue_positions WHERE id = ?", (position_id,))
                conn.commit()
                queue_engine.ensure_queue(conn, settings, now)
                conn.commit()
                # Restore the previous queue file even though the engine is
                # currently refusing the command.
                _sync(request, conn)
            raise _engine_sync_error(
                request,
                conn,
                "Движок не подтвердил очередь. Трек не запущен, попробуйте снова.",
            )
        request.app.state.station.skip(conn)
    request.app.state.scheduler.wake()
    payload = queue_engine.queue_snapshot(conn, settings, now)
    payload["engine_synced"] = synced
    payload["applied_revision"] = _applied_revision(request)
    return payload


def _manual_add(request: Request, conn, track_id: str, mode: str, skip: bool) -> dict:
    settings = _settings(request)
    position_id = queue_engine.enqueue_manual(conn, settings, track_id, mode, _now(request))
    should_skip = skip and request.app.state.station.desired(conn) == "playing"
    return _after_manual_change(
        request, conn, settings, skip=should_skip, position_id=position_id
    )


router.include_router(api_exports.router)
router.include_router(enrichment_api.router)


@router.post("/tracks/{track_id}/play-now")
def track_play_now(
    track_id: str,
    request: Request,
    conn: sqlite3.Connection = Depends(get_conn),
    session: dict = Depends(require_csrf),
):
    return _manual_add(request, conn, track_id, "play-now", skip=True)


@router.post("/tracks/{track_id}/play-next")
def track_play_next(
    track_id: str,
    request: Request,
    conn: sqlite3.Connection = Depends(get_conn),
    session: dict = Depends(require_csrf),
):
    return _manual_add(request, conn, track_id, "play-next", skip=False)


@router.post("/tracks/{track_id}/queue")
def track_queue(
    track_id: str,
    request: Request,
    conn: sqlite3.Connection = Depends(get_conn),
    session: dict = Depends(require_csrf),
):
    return _manual_add(request, conn, track_id, "queue", skip=False)


# ---------------------------------------------------------------------------
# Playlists
# ---------------------------------------------------------------------------


@router.get("/playlists")
def get_playlists(request: Request, conn: sqlite3.Connection = Depends(get_conn)):
    return {"items": playlists.list_playlists(conn, _settings(request), _now(request))}


@router.post("/playlists", status_code=201)
def post_playlist(
    request: Request,
    body: dict = Body(...),
    conn: sqlite3.Connection = Depends(get_conn),
    session: dict = Depends(require_csrf),
):
    payload = playlists.create_playlist(
        conn,
        _settings(request),
        name=body.get("name"),
        description=body.get("description"),
        shuffle=bool(body.get("shuffle")),
        repeat_mode=body.get("repeat_mode") or "none",
        now=_now(request),
    )
    if payload.get("shuffle"):
        _prefetch_shuffle_source(request, conn, str(payload.get("id") or ""))
    return {"playlist": payload}

@router.get("/playlists/{playlist_id}")
def get_playlist(
    playlist_id: str,
    request: Request,
    tracks_limit: int = 500,
    tracks_offset: int = 0,
    conn: sqlite3.Connection = Depends(get_conn),
):
    return {
        "playlist": playlists.playlist_detail(
            conn,
            _settings(request),
            playlist_id,
            tracks_limit=tracks_limit,
            tracks_offset=tracks_offset,
            now=_now(request),
        )
    }


@router.patch("/playlists/{playlist_id}")
def patch_playlist(
    playlist_id: str,
    request: Request,
    body: dict = Body(...),
    conn: sqlite3.Connection = Depends(get_conn),
    session: dict = Depends(require_csrf),
):
    settings = _settings(request)
    now = _now(request)
    _check_state_revision(
        request,
        conn,
        body,
        now=now,
    )
    before = playlists.require_playlist(conn, playlist_id)
    payload = playlists.update_playlist(conn, settings, playlist_id, body or {}, now)
    shuffle_changed = isinstance(body, dict) and "shuffle" in body and bool(body.get("shuffle")) != bool(before["shuffle"])
    repeat_changed = isinstance(body, dict) and "repeat_mode" in body and str(body.get("repeat_mode") or "") != str(before["repeat_mode"] or "")
    if shuffle_changed or repeat_changed:
        queue_engine.bump_state_revision(conn)
        conn.commit()
    application = "saved"
    sync_error = None
    synced = False
    if (shuffle_changed or repeat_changed) and request.app.state.station.desired(conn) == "playing":
        diagnostic = queue_engine.source_diagnostic(conn, now)
        source = diagnostic.get("source")
        if source is not None and source.playlist_id == playlist_id:
            queue_engine.reconcile_playlist_settings(
                conn,
                playlist_id,
                shuffle=bool(payload["shuffle"]),
                repeat=str(payload["repeat_mode"]),
                shuffle_changed=shuffle_changed,
                repeat_changed=repeat_changed,
                now=now,
                cycle_key=source.key,
                settings=settings,
            )
            queue_engine.rebuild_active_future(conn, settings, now, source.key)
            conn.commit()
            synced = _sync(request, conn)
            application, sync_error = _sync_outcome(conn, synced)
            request.app.state.scheduler.wake()
    elif shuffle_changed or repeat_changed:
        application = "saved"
    if payload.get("shuffle"):
        _prefetch_shuffle_source(request, conn, playlist_id)
    response = {
        "playlist": playlist_payload(
            conn, playlists.require_playlist(conn, playlist_id), settings, _now(request)
        ),
        "application": application,
        "engine_synced": synced,
        "state_revision": queue_engine.state_revision(conn),
        "applied_revision": _applied_revision(request),
    }
    if sync_error:
        response["error"] = sync_error
    return response


@router.delete("/playlists/{playlist_id}")
def delete_playlist(
    playlist_id: str,
    request: Request,
    body: dict = Body(default={}),
    conn: sqlite3.Connection = Depends(get_conn),
    session: dict = Depends(require_csrf),
):
    settings = _settings(request)
    now = _now(request)
    _check_state_revision(
        request,
        conn,
        body,
        now=now,
    )
    rotation_item_ids = [
        str(row["id"])
        for row in conn.execute(
            "SELECT id FROM rotation_items WHERE playlist_id = ?", (playlist_id,)
        ).fetchall()
    ]
    pending = queue_engine.pending_source(conn)
    if pending is not None and str(pending.get("playlist_id")) == playlist_id:
        queue_engine.cancel_pending_source(conn)
    result = playlists.delete_playlist(conn, settings, playlist_id, now)
    queue_engine.bump_state_revision(conn)
    queue_engine.invalidate_playlist_sources(conn, playlist_id)
    queue_engine.invalidate_position_refs(
        conn, [f":item:{item_id}:" for item_id in rotation_item_ids]
    )
    queue_engine.ensure_queue(conn, settings, now)
    synced = _sync(request, conn)
    request.app.state.scheduler.wake()
    result.update(
        {
            "state_revision": queue_engine.state_revision(conn),
            "applied_revision": _applied_revision(request),
            **_application_fields(request, conn, synced),
        }
    )
    return result


@router.post("/playlists/{playlist_id}/tracks")
def add_playlist_tracks(
    playlist_id: str,
    request: Request,
    body: dict = Body(...),
    conn: sqlite3.Connection = Depends(get_conn),
    session: dict = Depends(require_csrf),
):
    ids = body.get("track_ids") if isinstance(body, dict) else None
    settings = _settings(request)
    now = _now(request)
    _check_state_revision(
        request,
        conn,
        body,
        now=now,
    )
    before = set(queue_engine.playlist_track_ids(conn, playlist_id))
    result = playlists.add_tracks(
        conn, settings, playlist_id, ids or [], now
    )
    added_ids: list[str] = []
    if result.get("added"):
        after = set(queue_engine.playlist_track_ids(conn, playlist_id))
        for raw_id in ids or []:
            track_id = str(raw_id or "").strip()
            if track_id and track_id not in before and track_id in after:
                if track_id not in added_ids:
                    added_ids.append(track_id)
    application = "saved"
    sync_error = None
    synced = False
    if result.get("added"):
        queue_engine.bump_state_revision(conn)
        conn.commit()
        diagnostic = queue_engine.source_diagnostic(conn, now)
        source = diagnostic.get("source")
        if source is not None and source.playlist_id == playlist_id:
            queue_engine.ensure_queue(conn, settings, now)
            conn.commit()
            if request.app.state.station.desired(conn) == "playing":
                synced = queue_engine.sync_engine(
                    conn,
                    settings,
                    request.app.state.engine,
                    now=now,
                    sync_state=getattr(request.app.state, "sync_state", None),
                )
                application, sync_error = _sync_outcome(conn, synced)
                request.app.state.scheduler.wake()
            else:
                application = "saved"
    if result.get("added"):
        _prefetch_shuffle_source(request, conn, playlist_id)
    in_cycle, cycle_items = _in_current_cycle(conn, playlist_id, added_ids, now)
    response = {
        **result,
        "application": application,
        "in_current_cycle": in_cycle,
        "in_current_cycle_items": cycle_items,
        "engine_synced": synced,
        "state_revision": queue_engine.state_revision(conn),
        "applied_revision": _applied_revision(request),
    }
    if sync_error:
        response["error"] = sync_error
    return response


@router.delete("/playlists/{playlist_id}/tracks/{track_id}")
def remove_playlist_track(
    playlist_id: str,
    track_id: str,
    request: Request,
    body: dict = Body(default={}),
    conn: sqlite3.Connection = Depends(get_conn),
    session: dict = Depends(require_csrf),
):
    settings = _settings(request)
    now = _now(request)
    _check_state_revision(
        request,
        conn,
        body,
        now=now,
    )
    result = playlists.remove_track(
        conn, settings, playlist_id, track_id, now
    )
    queue_engine.bump_state_revision(conn)
    conn.commit()
    diagnostic = queue_engine.source_diagnostic(conn, now)
    source = diagnostic.get("source")
    if source is not None and source.playlist_id == playlist_id:
        queue_engine.ensure_queue(conn, settings, now)
        conn.commit()
        synced = _sync(request, conn)
        request.app.state.scheduler.wake()
        result["engine_synced"] = synced
        if request.app.state.station.desired(conn) == "playing":
            application, error = _sync_outcome(conn, synced)
            result["application"] = application
            if error:
                result["error"] = error
        else:
            result["application"] = "applied"
    else:
        result["engine_synced"] = False
        result["application"] = "saved"
    result["state_revision"] = queue_engine.state_revision(conn)
    result["applied_revision"] = _applied_revision(request)
    return result


@router.put("/playlists/{playlist_id}/order")
def reorder_playlist(
    playlist_id: str,
    request: Request,
    body: dict = Body(...),
    conn: sqlite3.Connection = Depends(get_conn),
    session: dict = Depends(require_csrf),
):
    settings = _settings(request)
    now = _now(request)
    _check_state_revision(
        request,
        conn,
        body,
        now=now,
    )
    result = playlists.reorder(
        conn,
        settings,
        playlist_id,
        body.get("track_ids") or [],
        now,
    )
    queue_engine.bump_state_revision(conn)
    conn.commit()
    diagnostic = queue_engine.source_diagnostic(conn, now)
    source = diagnostic.get("source")
    if source is not None and source.playlist_id == playlist_id:
        queue_engine.reorder_cycle_to_playlist(conn, playlist_id, source.key)
        queue_engine.rebuild_active_future(conn, settings, now, source.key)
        conn.commit()
        synced = _sync(request, conn)
        request.app.state.scheduler.wake()
        result["engine_synced"] = synced
        if request.app.state.station.desired(conn) == "playing":
            application, error = _sync_outcome(conn, synced)
            result["application"] = application
            if error:
                result["error"] = error
        else:
            result["application"] = "applied"
    else:
        result["engine_synced"] = False
        result["application"] = "saved"
    result["state_revision"] = queue_engine.state_revision(conn)
    result["applied_revision"] = _applied_revision(request)
    return result


@router.post("/playlists/{playlist_id}/cover")
def upload_playlist_cover(
    playlist_id: str,
    request: Request,
    file: UploadFile = File(...),
    conn: sqlite3.Connection = Depends(get_conn),
    session: dict = Depends(require_csrf),
):
    settings = _settings(request)
    row = playlists.require_playlist(conn, playlist_id)
    old_cover = row["cover_path"]
    name = media.save_playlist_cover(settings, playlist_id, file.file)
    if old_cover and old_cover != name:
        playlists.remove_playlist_cover(settings, {"cover_path": old_cover})
    conn.execute(
        "UPDATE playlists SET cover_path = ?, updated_at = ? WHERE id = ?",
        (name, to_iso(_now(request)), playlist_id),
    )
    conn.commit()
    return {
        "playlist": playlist_payload(
            conn, playlists.require_playlist(conn, playlist_id), settings, _now(request)
        )
    }


@router.delete("/playlists/{playlist_id}/cover")
def delete_playlist_cover(
    playlist_id: str,
    request: Request,
    conn: sqlite3.Connection = Depends(get_conn),
    session: dict = Depends(require_csrf),
):
    settings = _settings(request)
    row = playlists.require_playlist(conn, playlist_id)
    playlists.remove_playlist_cover(settings, row)
    conn.execute(
        "UPDATE playlists SET cover_path = NULL, updated_at = ? WHERE id = ?",
        (to_iso(_now(request)), playlist_id),
    )
    conn.commit()
    return {
        "playlist": playlist_payload(
            conn, playlists.require_playlist(conn, playlist_id), settings, _now(request)
        )
    }


@router.post("/playlists/{playlist_id}/play")
def play_playlist(
    playlist_id: str,
    request: Request,
    body: dict = Body(default={}),
    conn: sqlite3.Connection = Depends(get_conn),
    session: dict = Depends(require_csrf),
):
    settings = _settings(request)
    now = _now(request)
    data = body if isinstance(body, dict) else {}
    operation_id_in, idempotency_key = _operation_key(request, data)
    existing_operation = playback_operations.find_operation(
        conn, operation_id=operation_id_in, idempotency_key=idempotency_key
    )
    if existing_operation is not None:
        # Idempotent replay after a lost response: no new selection/sync/start
        # side effect, and no stale state_revision rejection of the same key.
        return _playlist_replay_response(
            request, conn, settings, playlist_id, existing_operation, now
        )
    _check_state_revision(
        request,
        conn,
        data,
        now=now,
    )
    mode = str(data.get("mode") or "now")
    restart = bool(data.get("restart"))
    station = request.app.state.station
    operation_id = operation_id_in or playback_operations.new_operation_id()
    result = queue_engine.select_playlist(
        conn,
        settings,
        playlist_id,
        mode,
        restart,
        now,
        operation_id=operation_id,
    )
    started = False
    synced = False
    sync_application = "pending"
    sync_error: str | None = None
    start_sync: dict | None = None
    operation_id_used: str | None = None
    # Additive outcome of an explicit recovery attempt (AIR-01). Older clients
    # keep using the fields below; the playlist panel can tell a real recovery
    # from an idle "already active" answer.
    recovery: dict = {"attempted": False, "action": "none", "reason": None}
    before = station.status(conn, now, raw=True)
    unit_active = bool(before.get("unit_active"))
    start_needed = mode == "now" and (
        station.desired(conn) != "playing" or not unit_active
    )
    was_stopped = station.desired(conn) != "playing"
    if start_needed:
        recovery = {
            "attempted": True,
            "action": "started",
            "reason": before.get("reason"),
        }
        start_status = station.start(
            conn,
            now,
            operation_id=operation_id,
            idempotency_key=idempotency_key,
            operation_kind="playlist_restart" if restart else "playlist_play",
            playlist_id=playlist_id,
            playlist_mode=mode,
            started_from_stopped=was_stopped,
        )
        operation_id_used = operation_id
        started = True
        start_sync = dict(start_status.get("engine_sync") or {})
        # ``engine_synced`` means a full ACK of the prepared window, not merely
        # that the unit was asked to start.
        synced = bool(start_sync.get("acknowledged"))
        sync_application = str(start_sync.get("application") or "pending")
        if not synced and getattr(station, "uses_remote_lifecycle", False):
            # Bounded socket wait + one sync retry for the remote lifecycle
            # path; never report a confirmed application without a full ACK.
            synced = _sync(request, conn)
            sync_application, sync_error = _sync_outcome(
                conn, synced, operation_id=operation_id_used
            )
            start_sync = {
                "acknowledged": synced,
                "application": sync_application,
            }
    elif result["status"] != "already_active":
        op_kind = "playlist_restart" if restart else "playlist_play"
        op_row, _created = playback_operations.create_operation(
            conn,
            now,
            op_kind,
            desired="playing",
            playlist_id=playlist_id,
            playlist_mode=mode,
            restart=restart,
            started_from_stopped=was_stopped and mode == "now",
            operation_id=operation_id,
            idempotency_key=idempotency_key,
            accepted_revision=queue_engine.state_revision(conn),
            station_id=getattr(settings, "station_id", "") or None,
            supersede=True,
        )
        operation_id_used = str(op_row["operation_id"])
        playback_operations.update_operation(
            conn, operation_id_used, now, phase="executing"
        )
        conn.commit()
        if station.desired(conn) == "playing":
            if not result["pending"]:
                queue_engine.ensure_queue(conn, settings, now)
                conn.commit()
            playback_operations.update_operation(
                conn,
                operation_id_used,
                now,
                phase="preparing_queue",
                required_applied_revision=queue_engine.state_revision(conn),
            )
            conn.commit()
            synced = _sync(request, conn)
            op_after_sync = playback_operations.serialize(
                playback_operations.get_operation(conn, operation_id_used)
            )
            if synced:
                sync_application = "applied"
                sync_error = None
                if op_after_sync and op_after_sync["phase"] != "confirmed":
                    playback_operations.update_operation(
                        conn,
                        operation_id_used,
                        now,
                        phase="preparing_queue",
                        result_revision=queue_engine.state_revision(conn),
                    )
                    conn.commit()
            elif station.engine_socket_pending(conn, now):
                sync_application = "pending"
                playback_operations.update_operation(
                    conn,
                    operation_id_used,
                    now,
                    phase="preparing_queue",
                )
                conn.commit()
                raise _operation_sync_error(
                    request,
                    conn,
                    operation_id_used,
                    "Движок не подтвердил новую очередь. Переключение не выполнено.",
                    starting=True,
                )
            else:
                message = "Движок не подтвердил новую очередь. Переключение не выполнено."
                if result["pending"]:
                    queue_engine.cancel_pending_source(conn)
                    queue_engine.ensure_queue(conn, settings, now)
                    conn.commit()
                    # Restore the old queue file even though the engine refused
                    # the command; the next scheduler retry will confirm it.
                    _sync(request, conn)
                playback_operations.fail_operation(
                    conn,
                    operation_id_used,
                    now,
                    code="engine_sync_failed",
                    message=message,
                    retryable=True,
                    outcome="failed",
                )
                conn.commit()
                raise _operation_sync_error(
                    request,
                    conn,
                    operation_id_used,
                    message,
                    starting=False,
                )
        else:
            playback_operations.update_operation(
                conn,
                operation_id_used,
                now,
                phase="confirmed",
                outcome="saved",
                result_revision=queue_engine.state_revision(conn),
            )
            sync_application = "saved"
            conn.commit()
    else:
        # AIR-01: re-selecting the current source used to answer
        # ``already_active`` even when the station was provably not serving
        # audio (stalled engine, stale sync failure, missing mount). Use the
        # existing bounded recovery instead of a silent no-op.
        recovery = station.recover_playback(
            conn,
            now,
            before,
            operation_id=operation_id,
            idempotency_key=idempotency_key,
        )
        action = recovery.get("action")
        operation_id_used = recovery.get("operation_id") or None
        if action in ("reconciled", "restarted"):
            synced = bool(recovery.get("engine_synced"))
            sync_application, sync_error = _sync_outcome(
                conn, synced, operation_id=operation_id_used
            )
        elif action == "failed":
            extra = {}
            error_id = db.get_setting(conn, "_engine_last_error_id")
            correlation_id = db.get_setting(conn, "_engine_last_error_correlation_id")
            if error_id:
                extra["error_id"] = error_id
            if correlation_id:
                extra["correlation_id"] = correlation_id
            attempts = db.get_int_setting(conn, "_engine_recovery_attempts", 0)
            if attempts:
                extra["attempts"] = attempts
            if operation_id_used:
                extra.update(
                    {
                        "operation_id": operation_id_used,
                        "phase": "failed",
                    }
                )
            raise ApiError(
                502,
                "engine_restart_failed",
                "Не удалось перезапустить движок. Проверьте службу и журнал.",
                extra=extra,
            )
        elif action in ("pending", "blocked"):
            sync_application = str(
                recovery.get("blocked") == "exhausted"
                and "error"
                or "pending"
            )
            if recovery.get("blocked") == "exhausted":
                sync_error = "engine_sync_failed"
        else:
            sync_application = "already_active"
            if operation_id_used is None:
                # A healthy re-selection is a confirmed no-op command of its
                # own: correlate it to this request and never surface a
                # previous failed/foreign operation as this command's result.
                op_kind = "playlist_restart" if restart else "playlist_play"
                op_row, created = playback_operations.create_operation(
                    conn,
                    now,
                    op_kind,
                    desired="playing",
                    playlist_id=playlist_id,
                    playlist_mode=mode,
                    restart=restart,
                    started_from_stopped=False,
                    operation_id=operation_id,
                    idempotency_key=idempotency_key,
                    accepted_revision=queue_engine.state_revision(conn),
                    station_id=getattr(settings, "station_id", "") or None,
                    supersede=True,
                    bump_revision=False,
                )
                operation_id_used = str(op_row["operation_id"])
                if created:
                    playback_operations.update_operation(
                        conn,
                        operation_id_used,
                        now,
                        phase="confirmed",
                        outcome="already_active",
                        result_revision=queue_engine.state_revision(conn),
                        bump_revision=False,
                    )
                    conn.commit()
    if result.get("skip") and not started and station.desired(conn) == "playing":
        station.skip(conn)
    status = station.status(conn, now)
    if started and start_sync is not None:
        # Keep the ACK outcome attached to the station payload returned with the
        # start operation; a later poll reports its own live state.
        status["engine_sync"] = dict(start_sync)
        status["engine_synced"] = bool(start_sync.get("acknowledged"))
        phase = status.get("phase")
        if phase == "failed":
            status["engine_sync"] = {
                "acknowledged": False,
                "application": "error",
            }
            status["engine_synced"] = False
    request.app.state.station_status = status
    request.app.state.scheduler.wake()
    response_status = result["status"]
    if started:
        # A started station has no confirmed current instance until the engine
        # callback arrives. Only a full ACK plus a real current track is
        # "applied"; anything else is honestly still switching.
        response_status = "applied" if synced and status.get("has_current") else "switching"
    elif recovery.get("action") == "restarted":
        response_status = "switching"
    elif recovery.get("action") == "reconciled":
        response_status = "applied" if synced and status.get("has_current") else "switching"
    elif recovery.get("action") in ("pending", "blocked"):
        response_status = "switching"
    elif response_status == "applied" and not status.get("has_current"):
        response_status = "switching"
    # Повторный выбор уже действующего источника не должен запускать даже
    # упреждающую догрузку квантовой энтропии: это не новая операция shuffle.
    if sync_application != "already_active" and recovery.get("action") not in (
        "reconciled",
        "restarted",
        "failed",
    ):
        _prefetch_shuffle_source(request, conn, playlist_id)
    op = playback_operations.serialize(
        playback_operations.get_operation(conn, operation_id_used)
    ) if operation_id_used else None
    if op and op["phase"] == "failed" and status.get("phase") != "failed":
        pass
    response = {
        "status": response_status,
        "started": started,
        "engine_synced": synced,
        "engine_application": sync_application,
        "application": sync_application,
        "recovery": recovery,
        "station": status,
        "playlist": playlist_payload(
            conn, playlists.require_playlist(conn, playlist_id), settings, _now(request)
        ),
        "state_revision": queue_engine.state_revision(conn),
        "applied_revision": _applied_revision(request),
    }
    if sync_application == "error":
        response["error"] = sync_error or "engine_sync_failed"
    response.update(
        _playlist_operation_fields(
            conn, now, operation_id_used, status
        )
    )
    response["server_time"] = to_iso(now)
    return response


def _playlist_operation_fields(
    conn,
    now: datetime,
    operation_id: str | None,
    status: dict | None = None,
) -> dict:
    view = playback_operations.operation_view(conn)
    if operation_id:
        op = playback_operations.serialize(
            playback_operations.get_operation(conn, operation_id)
        )
    else:
        op = view.get("active_operation") or view.get("last_operation")
    sync = playback_operations.sync_snapshot(
        conn, now, phase=(op or {}).get("phase")
    )
    if isinstance(status, dict) and isinstance(status.get("sync"), dict):
        sync = status["sync"]
    return {
        "operation_id": (op or {}).get("operation_id"),
        "phase": (op or {}).get("phase"),
        "operation": op,
        "active_operation": view.get("active_operation"),
        "last_operation": view.get("last_operation"),
        "sync": sync,
    }


def _playlist_replay_response(
    request: Request,
    conn: sqlite3.Connection,
    settings: Settings,
    playlist_id: str,
    operation_row,
    now: datetime,
) -> dict:
    """Rebuild the accepted/completed response for an idempotent replay."""

    station = request.app.state.station
    op = playback_operations.serialize(operation_row)
    assert op is not None
    status = station.status(conn, now)
    request.app.state.station_status = status
    effective = status.get("effective_source") or {}
    pending = status.get("pending_source") or {}
    target_matches = (
        effective.get("playlist_id") == playlist_id
        or (
            op.get("playlist_mode") == "next"
            and pending.get("playlist_id") == playlist_id
        )
    )
    if op["phase"] == "confirmed":
        application = "applied"
        response_status = (
            "applied" if status.get("has_current") and target_matches else "switching"
        ) if op["playlist_mode"] != "next" else "applied"
    elif op["phase"] == "failed":
        application = "error"
        response_status = "switching"
    else:
        application = "pending"
        response_status = "switching"
    response = {
        "status": response_status,
        "started": bool(op.get("started_from_stopped")),
        "engine_synced": application == "applied",
        "engine_application": application,
        "application": application,
        "recovery": {"attempted": False, "action": "none", "reason": status.get("reason")},
        "station": status,
        "playlist": playlist_payload(
            conn, playlists.require_playlist(conn, playlist_id), settings, _now(request)
        ),
        "state_revision": queue_engine.state_revision(conn),
        "applied_revision": _applied_revision(request),
    }
    if application == "error" and op.get("error"):
        response["error"] = op["error"].get("code") or "engine_sync_failed"
    response.update(
        _playlist_operation_fields(conn, now, op["operation_id"], status)
    )
    response["server_time"] = to_iso(now)
    return response


def _operation_sync_error(
    request: Request,
    conn,
    operation_id: str | None,
    message: str,
    *,
    starting: bool,
) -> ApiError:
    station = request.app.state.station
    op = playback_operations.serialize(
        playback_operations.get_operation(conn, operation_id)
    ) if operation_id else None
    extra: dict = {}
    if operation_id:
        extra["operation_id"] = operation_id
        extra["phase"] = (op or {}).get("phase")
    if starting or station.engine_socket_pending(conn, request.app.state.clock.now()):
        extra.setdefault("phase", "preparing_queue")
        return ApiError(
            409,
            "engine_starting",
            "Источник применён, движок запускается. Очередь подтвердится "
            "автоматически, повторять действие не нужно.",
            extra=extra,
        )
    return ApiError(502, "engine_sync_failed", message, extra=extra)


@router.post("/playlists/{playlist_id}/restart")
def restart_playlist(
    playlist_id: str,
    request: Request,
    body: dict = Body(default={}),
    conn: sqlite3.Connection = Depends(get_conn),
    session: dict = Depends(require_csrf),
):
    data = body if isinstance(body, dict) else {}
    forwarded = {"mode": "now", "restart": True}
    if "state_revision" in data:
        forwarded["state_revision"] = data.get("state_revision")
    return play_playlist(
        playlist_id,
        request,
        body=forwarded,
        conn=conn,
        session=session,
    )


@router.post("/playlists/{playlist_id}/rotation")
def add_playlist_to_rotation(
    playlist_id: str,
    request: Request,
    body: dict = Body(default={}),
    conn: sqlite3.Connection = Depends(get_conn),
    session: dict = Depends(require_csrf),
):
    now = _now(request)
    _check_state_revision(
        request,
        conn,
        body,
        now=now,
        current_factory=lambda: _rotation_payload(conn, request),
    )
    playlists.require_playlist(conn, playlist_id)
    rotation = queue_engine.get_rotation(conn)
    existing = conn.execute(
        "SELECT * FROM rotation_items WHERE rotation_id = ? AND playlist_id = ?",
        (rotation["id"], playlist_id),
    ).fetchone()
    if existing is None:
        row = conn.execute(
            "SELECT COALESCE(MAX(position), -1) AS position FROM rotation_items WHERE rotation_id = ?",
            (rotation["id"],),
        ).fetchone()
        position = int(body.get("position", int(row["position"]) + 1))
        track_count = max(1, int(body.get("track_count") or 1))
        conn.execute(
            "INSERT INTO rotation_items(id, rotation_id, playlist_id, position, enabled, track_count) "
            "VALUES(?, ?, ?, ?, 1, ?)",
            (uuid.uuid4().hex, rotation["id"], playlist_id, position, track_count),
        )
    else:
        conn.execute(
            "UPDATE rotation_items SET enabled = 1 WHERE id = ?", (existing["id"],)
        )
    queue_engine.bump_state_revision(conn)
    conn.commit()
    queue_engine.ensure_queue(conn, _settings(request), now)
    synced = _sync(request, conn)
    if queue_engine.playback_mode(conn) == "auto":
        request.app.state.scheduler.wake()
    payload = _rotation_payload(conn, request)
    return {
        "rotation": payload,
        "state_revision": queue_engine.state_revision(conn),
        "applied_revision": _applied_revision(request),
        **_application_fields(request, conn, synced),
    }


# ---------------------------------------------------------------------------
# Rotation
# ---------------------------------------------------------------------------


def _rotation_payload(conn, request: Request | None = None) -> dict:
    rotation = queue_engine.get_rotation(conn)
    preview = queue_engine.rotation_preview(conn)
    payload = {
        "id": rotation["id"],
        "name": rotation["name"],
        "mode": rotation["mode"],
        "items": preview["items"],
        "current": preview["current"],
        "modes": list(ROTATION_MODES),
        "state_revision": queue_engine.state_revision(conn),
        "applied_revision": (
            _applied_revision(request)
            if request is not None
            else _applied_revision_db(conn)
        ),
    }
    return payload


@router.get("/rotation")
def get_rotation(request: Request, conn: sqlite3.Connection = Depends(get_conn)):
    payload = _rotation_payload(conn, request)
    return {**payload, "rotation": payload}


@router.put("/rotation")
def put_rotation(
    request: Request,
    body: dict = Body(...),
    conn: sqlite3.Connection = Depends(get_conn),
    session: dict = Depends(require_csrf),
):
    now = _now(request)
    _check_state_revision(
        request,
        conn,
        body,
        now=now,
        current_factory=lambda: _rotation_payload(conn, request),
    )
    mode = str(body.get("mode") or "sequential")
    if mode not in ROTATION_MODES:
        raise ApiError(422, "invalid_mode", "Недопустимый режим ротации.")
    items = body.get("items")
    if not isinstance(items, list):
        raise ApiError(422, "invalid_items", "Передайте список элементов ротации.")
    rotation = queue_engine.get_rotation(conn)
    seen: set[str] = set()
    prepared = []
    for index, item in enumerate(items):
        if not isinstance(item, dict):
            raise ApiError(422, "invalid_items", "Некорректный элемент ротации.")
        playlist_id = str(item.get("playlist_id") or "")
        playlists.require_playlist(conn, playlist_id)
        if playlist_id in seen:
            raise ApiError(422, "duplicate_playlist", "Плейлист повторяется в ротации.")
        seen.add(playlist_id)
        try:
            track_count = max(1, int(item.get("track_count") or 1))
        except (TypeError, ValueError):
            raise ApiError(422, "invalid_track_count", "Количество треков должно быть числом.")
        if track_count > 100:
            raise ApiError(
                422, "invalid_track_count", "Количество треков не может превышать 100."
            )
        prepared.append(
            {
                "playlist_id": playlist_id,
                "position": int(item.get("position", index)),
                "enabled": 0 if item.get("enabled") is False else 1,
                "track_count": track_count,
            }
        )
    conn.execute("DELETE FROM rotation_items WHERE rotation_id = ?", (rotation["id"],))
    for item in prepared:
        conn.execute(
            "INSERT INTO rotation_items(id, rotation_id, playlist_id, position, enabled, track_count) "
            "VALUES(?, ?, ?, ?, ?, ?)",
            (
                uuid.uuid4().hex,
                rotation["id"],
                item["playlist_id"],
                item["position"],
                item["enabled"],
                item["track_count"],
            ),
        )
    conn.execute(
        "UPDATE rotations SET mode = ?, updated_at = ? WHERE id = ?",
        (mode, to_iso(now), rotation["id"]),
    )
    conn.execute("DELETE FROM rotation_state WHERE id LIKE 'cursor:%'")
    queue_engine.bump_state_revision(conn)
    conn.commit()
    queue_engine.ensure_queue(conn, _settings(request), now)
    synced = _sync(request, conn)
    request.app.state.scheduler.wake()
    payload = _rotation_payload(conn, request)
    return {
        **payload,
        "rotation": payload,
        "state_revision": queue_engine.state_revision(conn),
        "applied_revision": _applied_revision(request),
        **_application_fields(request, conn, synced),
    }


@router.get("/rotation/next-preview")
def rotation_next_preview(request: Request, conn: sqlite3.Connection = Depends(get_conn)):
    return queue_engine.rotation_preview(conn)


# ---------------------------------------------------------------------------
# Schedule
# ---------------------------------------------------------------------------


def _rule_payload_from_body(conn, body: dict, existing: sqlite3.Row | None, now: datetime):
    merged = {}
    for key in (
        "name",
        "playlist_id",
        "use_rotation",
        "days",
        "start",
        "end",
        "enabled",
        "priority",
        "transition",
    ):
        if key in (body or {}):
            merged[key] = body[key]
    if existing is not None:
        merged.setdefault("name", existing["name"])
        merged.setdefault("playlist_id", existing["playlist_id"])
        merged.setdefault("use_rotation", bool(existing["rotation"]))
        merged.setdefault("days", scheduler.parse_days(existing["days"]))
        merged.setdefault("start", minutes_to_hhmm(int(existing["start_min"])))
        merged.setdefault("end", minutes_to_hhmm(int(existing["end_min"])))
        merged.setdefault("enabled", bool(existing["enabled"]))
        merged.setdefault("priority", int(existing["priority"]))
        merged.setdefault("transition", existing["transition"])
    name = str(merged.get("name") or "").strip()
    if not name:
        raise ApiError(422, "invalid_name", "Укажите название правила.", {"name": "Укажите название."})
    playlist_id = merged.get("playlist_id") or None
    use_rotation = merged.get("use_rotation")
    if playlist_id:
        playlists.require_playlist(conn, str(playlist_id))
        rotation_flag = 1 if use_rotation else 0
    else:
        if use_rotation is False:
            raise ApiError(
                422,
                "invalid_rule_source",
                "Правило должно ссылаться на существующий плейлист "
                "или использовать ротацию.",
                {"playlist_id": "Выберите плейлист."},
            )
        rotation_flag = 1
    days = merged.get("days")
    if not isinstance(days, list):
        raise ApiError(422, "invalid_days", "Передайте список дней недели.")
    parsed_days = []
    for value in days:
        try:
            day = int(value)
        except (TypeError, ValueError):
            raise ApiError(422, "invalid_days", "Дни недели должны быть числами 0–6.")
        if not (0 <= day <= 6):
            raise ApiError(422, "invalid_days", "Дни недели должны быть числами 0–6.")
        if day not in parsed_days:
            parsed_days.append(day)
    if not parsed_days:
        raise ApiError(422, "invalid_days", "Выберите хотя бы один день недели.")
    try:
        start_min = hhmm_to_minutes(str(merged.get("start") or ""))
        end_min = hhmm_to_minutes(str(merged.get("end") or ""))
    except (TypeError, ValueError):
        raise ApiError(422, "invalid_time", "Время указывается в формате ЧЧ:ММ.")
    if start_min == end_min:
        raise ApiError(422, "invalid_time", "Начало и конец правила не могут совпадать.")
    transition = str(
        merged.get("transition")
        or db.get_setting(conn, "default_transition", "after_track")
        or "after_track"
    )
    if transition not in TRANSITIONS:
        raise ApiError(422, "invalid_transition", "Недопустимый режим перехода.")
    try:
        priority = int(merged.get("priority") or 0)
    except (TypeError, ValueError):
        raise ApiError(422, "invalid_priority", "Приоритет должен быть числом.")
    return {
        "name": name,
        "playlist_id": str(playlist_id) if playlist_id else None,
        "rotation": rotation_flag,
        "days": scheduler.encode_days(parsed_days),
        "start_min": start_min,
        "end_min": end_min,
        "enabled": 0 if merged.get("enabled") is False else 1,
        "priority": priority,
        "transition": transition,
        "updated_at": to_iso(now),
    }


def _schedule_payload(
    conn: sqlite3.Connection, now: datetime, request: Request | None = None
) -> dict:
    rows = conn.execute("SELECT * FROM schedule_rules ORDER BY priority DESC, start_min ASC").fetchall()
    active = scheduler.active_rule(conn, now)
    change_at, rule_name = scheduler.next_schedule_change(conn, now)
    return {
        "rules": [schedule_rule_payload(conn, row) for row in rows],
        "conflicts": scheduler.conflicts(conn),
        "schedule_enabled": db.get_setting(conn, "schedule_enabled", "1") == "1",
        "timezone": db.get_setting(conn, "timezone"),
        "active_rule_id": active["id"] if active else None,
        "next_change": (
            {"at": change_at.isoformat(), "rule_name": rule_name} if change_at else None
        ),
        "state_revision": queue_engine.state_revision(conn),
        "applied_revision": (
            _applied_revision(request)
            if request is not None
            else _applied_revision_db(conn)
        ),
    }


@router.get("/schedule")
def get_schedule(request: Request, conn: sqlite3.Connection = Depends(get_conn)):
    now = _now(request)
    return _schedule_payload(conn, now, request)


@router.post("/schedule", status_code=201)
def post_schedule(
    request: Request,
    body: dict = Body(...),
    conn: sqlite3.Connection = Depends(get_conn),
    session: dict = Depends(require_csrf),
):
    now = _now(request)
    _check_state_revision(
        request,
        conn,
        body,
        now=now,
        current_factory=lambda: _schedule_payload(conn, now, request),
    )
    values = _rule_payload_from_body(conn, body, None, now)
    rule_id = uuid.uuid4().hex
    conn.execute(
        "INSERT INTO schedule_rules(id, name, playlist_id, rotation, days, start_min, end_min, "
        "enabled, priority, transition, created_at, updated_at) "
        "VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            rule_id,
            values["name"],
            values["playlist_id"],
            values["rotation"],
            values["days"],
            values["start_min"],
            values["end_min"],
            values["enabled"],
            values["priority"],
            values["transition"],
            to_iso(now),
            values["updated_at"],
        ),
    )
    db.set_setting(conn, "last_schedule_change", to_iso(now) or "")
    queue_engine.bump_state_revision(conn)
    conn.commit()
    queue_engine.ensure_queue(conn, _settings(request), now)
    synced = _sync(request, conn)
    request.app.state.scheduler.wake()
    row = conn.execute("SELECT * FROM schedule_rules WHERE id = ?", (rule_id,)).fetchone()
    return {
        "rule": schedule_rule_payload(conn, row),
        "state_revision": queue_engine.state_revision(conn),
        "applied_revision": _applied_revision(request),
        **_application_fields(request, conn, synced),
    }


@router.patch("/schedule/{rule_id}")
def patch_schedule(
    rule_id: str,
    request: Request,
    body: dict = Body(...),
    conn: sqlite3.Connection = Depends(get_conn),
    session: dict = Depends(require_csrf),
):
    existing = conn.execute("SELECT * FROM schedule_rules WHERE id = ?", (rule_id,)).fetchone()
    if existing is None:
        raise ApiError(404, "rule_not_found", "Правило расписания не найдено.")
    now = _now(request)
    _check_state_revision(
        request,
        conn,
        body,
        now=now,
        current_factory=lambda: _schedule_payload(conn, now, request),
    )
    values = _rule_payload_from_body(conn, body, existing, now)
    conn.execute(
        "UPDATE schedule_rules SET name = ?, playlist_id = ?, rotation = ?, days = ?, "
        "start_min = ?, end_min = ?, enabled = ?, priority = ?, transition = ?, updated_at = ? "
        "WHERE id = ?",
        (
            values["name"],
            values["playlist_id"],
            values["rotation"],
            values["days"],
            values["start_min"],
            values["end_min"],
            values["enabled"],
            values["priority"],
            values["transition"],
            values["updated_at"],
            rule_id,
        ),
    )
    db.set_setting(conn, "last_schedule_change", to_iso(now) or "")
    queue_engine.bump_state_revision(conn)
    conn.commit()
    queue_engine.ensure_queue(conn, _settings(request), now)
    synced = _sync(request, conn)
    request.app.state.scheduler.wake()
    row = conn.execute("SELECT * FROM schedule_rules WHERE id = ?", (rule_id,)).fetchone()
    return {
        "rule": schedule_rule_payload(conn, row),
        "state_revision": queue_engine.state_revision(conn),
        "applied_revision": _applied_revision(request),
        **_application_fields(request, conn, synced),
    }


@router.delete("/schedule/{rule_id}")
def delete_schedule(
    rule_id: str,
    request: Request,
    body: dict = Body(default={}),
    conn: sqlite3.Connection = Depends(get_conn),
    session: dict = Depends(require_csrf),
):
    existing = conn.execute("SELECT id FROM schedule_rules WHERE id = ?", (rule_id,)).fetchone()
    if existing is None:
        raise ApiError(404, "rule_not_found", "Правило расписания не найдено.")
    now = _now(request)
    _check_state_revision(
        request,
        conn,
        body,
        now=now,
        current_factory=lambda: _schedule_payload(conn, now, request),
    )
    conn.execute("DELETE FROM schedule_rules WHERE id = ?", (rule_id,))
    db.set_setting(conn, "last_schedule_change", to_iso(now) or "")
    queue_engine.bump_state_revision(conn)
    conn.commit()
    queue_engine.ensure_queue(conn, _settings(request), now)
    synced = _sync(request, conn)
    request.app.state.scheduler.wake()
    return {
        "deleted": True,
        "state_revision": queue_engine.state_revision(conn),
        "applied_revision": _applied_revision(request),
        **_application_fields(request, conn, synced),
    }


@router.get("/schedule/conflicts")
def schedule_conflicts(request: Request, conn: sqlite3.Connection = Depends(get_conn)):
    return {"conflicts": scheduler.conflicts(conn)}


# ---------------------------------------------------------------------------
# Queue
# ---------------------------------------------------------------------------


@router.get("/queue")
def get_queue(request: Request, conn: sqlite3.Connection = Depends(get_conn)):
    return queue_engine.queue_snapshot(conn, _settings(request), _now(request))


@router.get("/queue/remainder")
def get_queue_remainder(
    request: Request,
    offset: int = 0,
    limit: int = 50,
    conn: sqlite3.Connection = Depends(get_conn),
):
    """Read-only page of the actual pass remainder (§8.4).

    Uses the same projection as ``queue_snapshot.remainder``; it never shuffles,
    opens a pass or consumes QRNG entropy. Visible queue positions, manual
    inserts and the planned next pass are excluded by the projection.
    """

    if offset < 0 or limit < 1 or limit > 200:
        raise ApiError(
            422,
            "invalid_pagination",
            "Некорректные параметры выборки остатка прохода.",
        )
    payload = queue_engine.pass_remainder(
        conn,
        _settings(request),
        include_items=True,
        offset=offset,
        limit=limit,
    )
    payload["offset"] = offset
    payload["limit"] = limit
    return payload


@router.patch("/queue/{position_id}")
def patch_queue(
    position_id: str,
    request: Request,
    body: dict = Body(...),
    conn: sqlite3.Connection = Depends(get_conn),
    session: dict = Depends(require_csrf),
):
    try:
        move_to = int(body.get("move_to"))
    except (TypeError, ValueError):
        raise ApiError(422, "invalid_move", "Укажите новую позицию в очереди.")
    try:
        queue_engine.move_position(conn, position_id, move_to)
    except ApiError as exc:
        if exc.code == "position_started":
            exc.extra["queue"] = queue_engine.queue_snapshot(
                conn, _settings(request), _now(request)
            )
        raise
    synced = _queue_sync(request, conn)
    payload = queue_engine.queue_snapshot(conn, _settings(request), _now(request))
    payload["engine_synced"] = synced
    payload["applied_revision"] = _applied_revision(request)
    return payload


@router.post("/queue/{position_id}/move-next")
def move_queue_next(
    position_id: str,
    request: Request,
    conn: sqlite3.Connection = Depends(get_conn),
    session: dict = Depends(require_csrf),
):
    try:
        queue_engine.move_position_next(conn, position_id)
    except ApiError as exc:
        if exc.code == "position_started":
            exc.extra["queue"] = queue_engine.queue_snapshot(
                conn, _settings(request), _now(request)
            )
        raise
    synced = _queue_sync(request, conn)
    payload = queue_engine.queue_snapshot(conn, _settings(request), _now(request))
    payload["engine_synced"] = synced
    payload["applied_revision"] = _applied_revision(request)
    return payload


@router.delete("/queue/{position_id}")
def delete_queue(
    position_id: str,
    request: Request,
    conn: sqlite3.Connection = Depends(get_conn),
    session: dict = Depends(require_csrf),
):
    try:
        queue_engine.delete_position(conn, _settings(request), position_id)
    except ApiError as exc:
        if exc.code == "position_started":
            exc.extra["queue"] = queue_engine.queue_snapshot(
                conn, _settings(request), _now(request)
            )
        raise
    queue_engine.ensure_queue(conn, _settings(request), _now(request))
    synced = _queue_sync(request, conn)
    payload = queue_engine.queue_snapshot(conn, _settings(request), _now(request))
    payload["engine_synced"] = synced
    payload["applied_revision"] = _applied_revision(request)
    return payload


@router.post("/queue/shuffle")
def post_queue_shuffle(
    request: Request,
    conn: sqlite3.Connection = Depends(get_conn),
    session: dict = Depends(require_csrf),
):
    count = queue_engine.shuffle_pending(conn, _settings(request))
    synced = _queue_sync(request, conn)
    payload = queue_engine.queue_snapshot(conn, _settings(request), _now(request))
    payload["shuffled"] = count
    payload["engine_synced"] = synced
    payload["applied_revision"] = _applied_revision(request)
    return payload


@router.post("/queue/clear-manual")
def post_queue_clear_manual(
    request: Request,
    conn: sqlite3.Connection = Depends(get_conn),
    session: dict = Depends(require_csrf),
):
    removed = queue_engine.clear_manual(conn)
    queue_engine.ensure_queue(conn, _settings(request), _now(request))
    synced = _queue_sync(request, conn)
    payload = queue_engine.queue_snapshot(conn, _settings(request), _now(request))
    payload["removed"] = removed
    payload["engine_synced"] = synced
    payload["applied_revision"] = _applied_revision(request)
    return payload


# ---------------------------------------------------------------------------
# Station control and overrides
# ---------------------------------------------------------------------------


@router.get("/station/state")
def station_state(request: Request, conn: sqlite3.Connection = Depends(get_conn)):
    now = _now(request)
    status = request.app.state.station.status(conn, now)
    request.app.state.station_status = status
    state = queue_engine.station_state(
        conn,
        _settings(request),
        now,
        status=status,
        engine_instance=request.app.state.station.engine_instance(),
    )
    state["applied_revision"] = _applied_revision(request)
    state["server_time"] = to_iso(now)
    state.setdefault("sync", playback_operations.sync_snapshot(
        conn, now, phase=state.get("phase")
    ))
    return state


@router.put("/station/mode")
def station_mode(
    request: Request,
    body: dict = Body(...),
    conn: sqlite3.Connection = Depends(get_conn),
    session: dict = Depends(require_csrf),
):
    settings = _settings(request)
    now = _now(request)
    data = body if isinstance(body, dict) else {}
    _check_state_revision(
        request,
        conn,
        data,
        now=now,
    )
    mode = str(data.get("mode") or "")
    playlist_id = data.get("playlist_id")
    if mode not in queue_engine.STATE_MODES:
        raise ApiError(422, "invalid_mode", "Режим должен быть playlist или auto.")
    if mode == "playlist":
        selected = (
            str(playlist_id)
            if playlist_id
            else (queue_engine.selected_playlist_id(conn) or SYSTEM_PLAYLIST_ID)
        )
        if selected != SYSTEM_PLAYLIST_ID and queue_engine.get_playlist(conn, selected) is None:
            if playlist_id:
                raise ApiError(404, "playlist_not_found", "Плейлист не найден.")
    if queue_engine.pending_source(conn) is not None:
        queue_engine.cancel_pending_source(conn)
    queue_engine.set_playback_mode(conn, mode, str(playlist_id) if playlist_id else None)
    queue_engine.rebuild_source_queue(conn, settings, now)
    conn.commit()
    synced = False
    if request.app.state.station.desired(conn) == "playing":
        synced = _sync(request, conn)
    request.app.state.scheduler.wake()
    status = request.app.state.station.status(conn, now)
    request.app.state.station_status = status
    state = queue_engine.station_state(
        conn,
        settings,
        now,
        status=status,
        engine_instance=request.app.state.station.engine_instance(),
    )
    _prefetch_shuffle_source(
        request, conn, str(playlist_id) if playlist_id else None
    )
    return {
        **state,
        "station": status,
        "state_revision": state["state_revision"],
        "applied_revision": _applied_revision(request),
        **_application_fields(request, conn, synced),
    }


@router.get("/station/status")
def station_status(request: Request, conn: sqlite3.Connection = Depends(get_conn)):
    now = _now(request)
    status = request.app.state.station.status(conn, now)
    request.app.state.station_status = status
    status["queue"] = queue_engine.queue_snapshot(conn, _settings(request), now)
    status["applied_revision"] = _applied_revision(request)
    status["server_time"] = to_iso(now)
    status.setdefault("sync", playback_operations.sync_snapshot(
        conn, now, phase=status.get("phase")
    ))
    return status


@router.post("/station/start")
def station_start(
    request: Request,
    body: dict = Body(default={}),
    conn: sqlite3.Connection = Depends(get_conn),
    session: dict = Depends(require_csrf),
):
    operation_id, idempotency_key = _operation_key(request, body)
    status = request.app.state.station.start(
        conn,
        _now(request),
        operation_id=operation_id,
        idempotency_key=idempotency_key,
        operation_kind="start",
    )
    request.app.state.station_status = status
    request.app.state.scheduler.wake()
    _prefetch_shuffle_source(request, conn)
    if "application" not in status:
        status["application"] = (status.get("engine_sync") or {}).get("application")
    if "applied_revision" not in status:
        status["applied_revision"] = _applied_revision(request)
    status["server_time"] = to_iso(_now(request))
    return status


@router.post("/station/stop")
def station_stop(
    request: Request,
    body: dict = Body(default={}),
    conn: sqlite3.Connection = Depends(get_conn),
    session: dict = Depends(require_csrf),
):
    operation_id, idempotency_key = _operation_key(request, body)
    status = request.app.state.station.stop(
        conn,
        _now(request),
        operation_id=operation_id,
        idempotency_key=idempotency_key,
    )
    request.app.state.station_status = status
    request.app.state.scheduler.wake()
    if "application" not in status:
        status["application"] = (status.get("engine_sync") or {}).get("application")
    if "applied_revision" not in status:
        status["applied_revision"] = _applied_revision(request)
    status["server_time"] = to_iso(_now(request))
    return status


@router.post("/station/pending-source/cancel")
def cancel_pending_source_endpoint(
    request: Request,
    body: dict = Body(default={}),
    conn: sqlite3.Connection = Depends(get_conn),
    session: dict = Depends(require_csrf),
):
    """Cancel only the pending A->B switch without stopping playback."""

    settings = _settings(request)
    now = _now(request)
    station = request.app.state.station
    data = body if isinstance(body, dict) else {}
    raw_revision = data.get("expected_revision")
    expected_revision: int | None = None
    if raw_revision is not None:
        if isinstance(raw_revision, bool):
            raise ApiError(422, "invalid_revision", "Некорректная ревизия состояния.")
        try:
            if isinstance(raw_revision, str):
                text = raw_revision.strip()
                if not text:
                    raise ValueError
                expected_revision = int(text)
            elif isinstance(raw_revision, int):
                expected_revision = raw_revision
            else:
                raise ValueError
        except (TypeError, ValueError):
            raise ApiError(422, "invalid_revision", "Некорректная ревизия состояния.") from None
    raw_playlist = data.get("playlist_id")
    playlist_id: str | None = None
    if raw_playlist is not None:
        if not isinstance(raw_playlist, str) or len(raw_playlist) > 128:
            raise ApiError(422, "invalid_playlist", "Некорректный идентификатор плейлиста.")
        playlist_id = raw_playlist.strip() or None

    def _snapshot() -> tuple[dict, dict]:
        status = station.status(conn, now)
        request.app.state.station_status = status
        state = queue_engine.station_state(
            conn,
            settings,
            now,
            status=status,
            engine_instance=station.engine_instance(),
        )
        state["applied_revision"] = _applied_revision(request)
        return status, state

    status, state = _snapshot()
    current_revision = queue_engine.state_revision(conn)
    if expected_revision is not None and expected_revision != current_revision:
        raise ApiError(
            409,
            "stale_state",
            "Состояние станции уже изменилось. Обновите данные и повторите.",
            extra={
                "state": state,
                "station": status,
                "state_revision": current_revision,
                "applied_revision": state.get("applied_revision"),
            },
        )
    pending = queue_engine.pending_source(conn)
    if (
        pending is not None
        and playlist_id
        and str(pending.get("playlist_id") or "") != playlist_id
    ):
        raise ApiError(
            409,
            "stale_state",
            "Ожидаемое переключение уже изменилось. Обновите данные.",
            extra={
                "state": state,
                "station": status,
                "state_revision": current_revision,
                "applied_revision": state.get("applied_revision"),
            },
        )
    if pending is None:
        return {
            "cancelled": False,
            "state": state,
            "station": status,
            "engine_synced": False,
            "application": "unchanged",
            "state_revision": current_revision,
            "applied_revision": state.get("applied_revision"),
        }

    cancelled = queue_engine.cancel_pending_source(conn)
    queue_engine.ensure_queue(conn, settings, now)
    conn.commit()
    synced = False
    application = "saved"
    if station.desired(conn) == "playing":
        synced = _sync(request, conn)
        if synced:
            application = "applied"
        elif db.get_setting(conn, "_engine_sync_error"):
            application = "error"
        else:
            application = "pending"
    request.app.state.scheduler.wake()
    status, state = _snapshot()
    return {
        "cancelled": bool(cancelled),
        "state": state,
        "station": status,
        "engine_synced": synced,
        "application": application,
        "state_revision": queue_engine.state_revision(conn),
        "applied_revision": state.get("applied_revision"),
    }


@router.post("/station/restart")
def station_restart(
    request: Request,
    body: dict = Body(default={}),
    conn: sqlite3.Connection = Depends(get_conn),
    session: dict = Depends(require_csrf),
):
    if getattr(request.app.state.settings, "platform_mode", False):
        raise ApiError(
            403,
            "platform_owner_only",
            "Перезапуск движка станции доступен только владельцу платформы через системный API.",
        )
    operation_id, idempotency_key = _operation_key(request, body)
    status = request.app.state.station.restart(
        conn,
        _now(request),
        operation_id=operation_id,
        idempotency_key=idempotency_key,
    )
    request.app.state.station_status = status
    request.app.state.scheduler.wake()
    _prefetch_shuffle_source(request, conn)
    status["server_time"] = to_iso(_now(request))
    return status


@router.post("/station/skip")
def station_skip(
    request: Request,
    body: dict = Body(default={}),
    conn: sqlite3.Connection = Depends(get_conn),
    session: dict = Depends(require_csrf),
):
    settings = _settings(request)
    now = _now(request)
    operation_id_in, idempotency_key = _operation_key(request, body)
    existing = playback_operations.find_operation(
        conn, operation_id=operation_id_in, idempotency_key=idempotency_key
    )
    operation_id = operation_id_in or playback_operations.new_operation_id()
    if existing is not None:
        operation_id = str(existing["operation_id"])
        op = playback_operations.serialize(existing)
        payload = queue_engine.queue_snapshot(conn, settings, now)
        payload.update(_playlist_operation_fields(conn, now, operation_id, None))
        if op and op["phase"] == "failed" and op.get("error"):
            payload["error"] = op["error"].get("code")
        return payload
    op_row, _created = playback_operations.create_operation(
        conn,
        now,
        "skip",
        desired=request.app.state.station.desired(conn),
        operation_id=operation_id,
        idempotency_key=idempotency_key,
        accepted_revision=queue_engine.state_revision(conn),
        station_id=getattr(settings, "station_id", "") or None,
        supersede=False,
    )
    operation_id = str(op_row["operation_id"])
    playback_operations.update_operation(conn, operation_id, now, phase="executing")
    conn.commit()
    try:
        moved_target = queue_engine.advance_repeat_target(conn, now)
        if moved_target:
            diagnostic = queue_engine.source_diagnostic(conn, now)
            source = diagnostic.get("source")
            if source is not None:
                queue_engine.rebuild_active_future(conn, settings, now, source.key)
                conn.commit()
                if request.app.state.station.desired(conn) == "playing" and not _sync(request, conn):
                    playback_operations.fail_operation(
                        conn,
                        operation_id,
                        now,
                        code="engine_sync_failed",
                        message="Движок не подтвердил новую цель повтора. Пропуск не выполнен.",
                        retryable=True,
                    )
                    conn.commit()
                    raise _operation_sync_error(
                        request,
                        conn,
                        operation_id,
                        "Движок не подтвердил новую цель повтора. Пропуск не выполнен.",
                        starting=request.app.state.station.engine_socket_pending(conn, now),
                    )
        request.app.state.station.skip(conn)
    except ApiError as exc:
        op = playback_operations.serialize(
            playback_operations.get_operation(conn, operation_id)
        )
        if not op or op["phase"] != "failed":
            playback_operations.fail_operation(
                conn,
                operation_id,
                now,
                code=exc.code,
                message=exc.message,
                retryable=True,
                error_id=(exc.extra or {}).get("error_id"),
                correlation_id=(exc.extra or {}).get("correlation_id"),
            )
            conn.commit()
        raise
    playback_operations.update_operation(
        conn,
        operation_id,
        now,
        phase="confirmed",
        outcome="skip_accepted",
        result_revision=queue_engine.state_revision(conn),
    )
    conn.commit()
    request.app.state.scheduler.wake()
    payload = queue_engine.queue_snapshot(conn, settings, now)
    payload["repeat_target_moved"] = moved_target
    payload.update(_playlist_operation_fields(conn, now, operation_id, None))
    return payload


@router.post("/station/play-now/{track_id}")
def station_play_now(
    track_id: str,
    request: Request,
    conn: sqlite3.Connection = Depends(get_conn),
    session: dict = Depends(require_csrf),
):
    return _manual_add(request, conn, track_id, "play-now", skip=True)


@router.post("/station/play-next/{track_id}")
def station_play_next(
    track_id: str,
    request: Request,
    conn: sqlite3.Connection = Depends(get_conn),
    session: dict = Depends(require_csrf),
):
    return _manual_add(request, conn, track_id, "play-next", skip=False)


def _override_payload(conn, override_id: str) -> dict | None:
    row = conn.execute("SELECT * FROM overrides WHERE id = ?", (override_id,)).fetchone()
    if row is None:
        return None
    playlist = (
        conn.execute("SELECT name FROM playlists WHERE id = ?", (row["playlist_id"],)).fetchone()
        if row["playlist_id"]
        else None
    )
    return {
        "id": row["id"],
        "kind": row["kind"],
        "playlist_id": row["playlist_id"],
        "playlist_name": playlist["name"] if playlist else None,
        "scope": row["scope"],
        "expires_at": row["expires_at"],
        "active": bool(row["active"]),
        "created_at": row["created_at"],
        "note": row["note"],
    }


def _parse_until(conn, value, now: datetime) -> datetime:
    text = str(value or "").strip()
    if not text:
        raise ApiError(422, "invalid_until", "Укажите время окончания переопределения.")
    if "T" in text or "-" in text:
        moment = parse_iso(text)
        if moment is None:
            raise ApiError(422, "invalid_until", "Некорректное время окончания.")
        if moment <= now:
            raise ApiError(422, "invalid_until", "Время окончания уже прошло.")
        return moment
    try:
        minutes = hhmm_to_minutes(text)
    except (TypeError, ValueError):
        raise ApiError(422, "invalid_until", "Время указывается в формате ЧЧ:ММ или ISO.")
    zone = scheduler.station_tz(conn)
    local = now.astimezone(zone)
    candidate = local.replace(hour=minutes // 60, minute=minutes % 60, second=0, microsecond=0)
    if candidate <= local:
        candidate = candidate + timedelta(days=1)
    return candidate.astimezone(now.tzinfo)


@router.post("/station/override")
def create_station_override(
    request: Request,
    body: dict = Body(...),
    conn: sqlite3.Connection = Depends(get_conn),
    session: dict = Depends(require_csrf),
):
    settings = _settings(request)
    now = _now(request)
    _check_state_revision(
        request,
        conn,
        body,
        now=now,
    )
    kind = str(body.get("kind") or "playlist")
    if kind not in ("playlist", "rotation"):
        raise ApiError(422, "invalid_kind", "Недопустимый тип переопределения.")
    scope = str(body.get("scope") or "indefinite")
    if scope not in ("one_track", "until_time", "until_schedule_change", "indefinite"):
        raise ApiError(422, "invalid_scope", "Недопустимый срок переопределения.")
    playlist_id = body.get("playlist_id") or None
    if kind == "playlist":
        if not playlist_id:
            raise ApiError(422, "invalid_playlist", "Выберите плейлист для переопределения.")
        playlists.require_playlist(conn, str(playlist_id))
        if not queue_engine.playlist_track_ids(conn, str(playlist_id)):
            raise ApiError(
                422, "empty_playlist", "Плейлист пуст: добавьте треки перед переопределением."
            )
    else:
        playlist_id = None
    expires_at = None
    if scope == "until_time":
        expires_at = to_iso(_parse_until(conn, body.get("until"), now))
    elif scope == "until_schedule_change":
        change_at, _name = scheduler.next_schedule_change(conn, now)
        if change_at is None:
            raise ApiError(422, "no_schedule", "Нет предстоящей смены расписания.")
        expires_at = to_iso(change_at)

    conn.execute("UPDATE overrides SET active = 0 WHERE active = 1")
    override_id = uuid.uuid4().hex
    conn.execute(
        "INSERT INTO overrides(id, kind, playlist_id, scope, expires_at, active, created_at, note) "
        "VALUES(?, ?, ?, ?, ?, 1, ?, ?)",
        (
            override_id,
            kind,
            str(playlist_id) if playlist_id else None,
            scope,
            expires_at,
            to_iso(now),
            str(body.get("note") or "").strip() or None,
        ),
    )
    queue_engine.bump_state_revision(conn)
    conn.commit()
    queue_engine.ensure_queue(conn, settings, now)
    synced = _sync(request, conn)
    request.app.state.scheduler.wake()
    status = request.app.state.station.status(conn, now)
    request.app.state.station_status = status
    return {
        "override": _override_payload(conn, override_id),
        "queue": queue_engine.queue_snapshot(conn, settings, now),
        "mode": queue_engine.playback_mode(conn),
        "state_revision": queue_engine.state_revision(conn),
        "applied_revision": _applied_revision(request),
        "station": status,
        **_application_fields(request, conn, synced),
    }


@router.delete("/station/override")
def delete_station_override(
    request: Request,
    body: dict = Body(default={}),
    conn: sqlite3.Connection = Depends(get_conn),
    session: dict = Depends(require_csrf),
):
    settings = _settings(request)
    now = _now(request)
    _check_state_revision(
        request,
        conn,
        body,
        now=now,
    )
    conn.execute("UPDATE overrides SET active = 0 WHERE active = 1")
    queue_engine.bump_state_revision(conn)
    conn.commit()
    queue_engine.ensure_queue(conn, settings, now)
    synced = _sync(request, conn)
    request.app.state.scheduler.wake()
    status = request.app.state.station.status(conn, now)
    request.app.state.station_status = status
    return {
        "cleared": True,
        "queue": queue_engine.queue_snapshot(conn, settings, now),
        "mode": queue_engine.playback_mode(conn),
        "effective_source": queue_engine.station_state(
            conn, settings, now, status=status, public=True
        ).get("effective_source"),
        "state_revision": queue_engine.state_revision(conn),
        "applied_revision": _applied_revision(request),
        "station": status,
        **_application_fields(request, conn, synced),
    }


# ---------------------------------------------------------------------------
# Settings, storage, services, history, links
# ---------------------------------------------------------------------------


WRITABLE_SETTINGS = {
    "station_name",
    "station_description",
    "station_genre",
    "public_base_url",
    "bitrate",
    "timezone",
    "schedule_enabled",
    "default_transition",
    "default_playlist_id",
    "desired_state",
    "queue_depth",
    "max_upload_mb",
    "max_library_gb",
}


READONLY_SETTINGS = {"admin_password_set", "engine_last_start", "engine_last_error", "last_schedule_change"}


def _validate_settings(conn, body: dict, now: datetime, public_origins: tuple[str, ...]) -> dict:
    if not isinstance(body, dict):
        raise ApiError(422, "invalid_body", "Некорректный запрос.")
    unknown = [key for key in body if key not in WRITABLE_SETTINGS and key not in READONLY_SETTINGS]
    if unknown:
        raise ApiError(
            422,
            "unknown_setting",
            "Неизвестный параметр настроек.",
            {key: "Неизвестный параметр." for key in unknown},
        )
    readonly = [key for key in body if key in READONLY_SETTINGS]
    if readonly:
        raise ApiError(
            422,
            "readonly_setting",
            "Этот параметр изменяется только системой.",
            {key: "Только для чтения." for key in readonly},
        )
    values: dict[str, str] = {}
    if "station_name" in body:
        name = str(body["station_name"] or "").strip()
        if not name:
            raise ApiError(422, "invalid_station_name", "Укажите название станции.", {"station_name": "Обязательное поле."})
        if len(name) > 100:
            raise ApiError(422, "invalid_station_name", "Название станции слишком длинное.")
        values["station_name"] = name
    if "station_description" in body:
        description = str(body["station_description"] or "").strip()
        if len(description) > 300:
            raise ApiError(422, "invalid_station_description", "Описание слишком длинное.")
        values["station_description"] = description
    if "station_genre" in body:
        genre = str(body["station_genre"] or "").strip()
        if len(genre) > 60:
            raise ApiError(422, "invalid_station_genre", "Жанр слишком длинный.")
        values["station_genre"] = genre
    if "bitrate" in body:
        try:
            bitrate = int(body["bitrate"])
        except (TypeError, ValueError):
            raise ApiError(422, "invalid_bitrate", "Битрейт должен быть числом.")
        if bitrate not in SUPPORTED_BITRATES:
            raise ApiError(
                422,
                "invalid_bitrate",
                "Недопустимый битрейт. Доступны: "
                + ", ".join(str(value) for value in SUPPORTED_BITRATES)
                + " кбит/с.",
                {"bitrate": "Недопустимое значение."},
            )
        values["bitrate"] = str(bitrate)
    if "timezone" in body:
        timezone_name = str(body["timezone"] or "").strip()
        if not scheduler.valid_timezone(timezone_name):
            raise ApiError(422, "invalid_timezone", "Неизвестный часовой пояс.", {"timezone": "Выберите пояс из списка IANA."})
        values["timezone"] = timezone_name
    if "schedule_enabled" in body:
        values["schedule_enabled"] = "1" if body["schedule_enabled"] else "0"
    if "default_transition" in body:
        transition = str(body["default_transition"] or "after_track")
        if transition not in TRANSITIONS:
            raise ApiError(422, "invalid_transition", "Недопустимый режим перехода.")
        values["default_transition"] = transition
    if "default_playlist_id" in body:
        playlist_id = str(body["default_playlist_id"] or "")
        if playlist_id:
            playlists.require_playlist(conn, playlist_id)
        values["default_playlist_id"] = playlist_id
    if "queue_depth" in body:
        try:
            depth = int(body["queue_depth"])
        except (TypeError, ValueError):
            raise ApiError(422, "invalid_queue_depth", "Глубина очереди должна быть числом.")
        if not (1 <= depth <= 20):
            raise ApiError(422, "invalid_queue_depth", "Глубина очереди должна быть от 1 до 20.")
        values["queue_depth"] = str(depth)
    if "max_upload_mb" in body:
        try:
            size = int(body["max_upload_mb"])
        except (TypeError, ValueError):
            raise ApiError(422, "invalid_max_upload", "Лимит загрузки должен быть числом.")
        if not (1 <= size <= 2000):
            raise ApiError(422, "invalid_max_upload", "Лимит загрузки должен быть от 1 до 2000 МБ.")
        values["max_upload_mb"] = str(size)
    if "max_library_gb" in body:
        try:
            limit = int(body["max_library_gb"])
        except (TypeError, ValueError):
            raise ApiError(422, "invalid_max_library", "Лимит медиатеки должен быть числом.")
        if not (0 <= limit <= 10000):
            raise ApiError(422, "invalid_max_library", "Лимит медиатеки должен быть от 0 до 10000 ГБ.")
        values["max_library_gb"] = str(limit)
    if "public_base_url" in body:
        origin = normalize_origin(body["public_base_url"])
        if origin not in public_origins:
            raise ApiError(422, "invalid_public_url", "Выберите HTTPS-адрес из списка доменов станции.", {"public_base_url": "Адрес не настроен на сервере."})
        values["public_base_url"] = origin
    if "desired_state" in body:
        desired = str(body["desired_state"] or "")
        if desired not in ("playing", "stopped"):
            raise ApiError(422, "invalid_desired_state", "Недопустимое желаемое состояние.")
        values["desired_state"] = desired
    return values


@router.get("/settings")
def get_settings(request: Request, conn: sqlite3.Connection = Depends(get_conn)):
    settings_map = db.all_settings(conn)
    if settings_map.get("engine_last_error"):
        settings_map["engine_last_error"] = sanitize_user_error(
            settings_map["engine_last_error"],
            fallback="Не удалось выполнить действие с движком. Проверьте службу и журнал.",
        ) or ""
    settings_map["public_base_url"] = safe_public_base(
        settings_map.get("public_base_url") or _settings(request).public_base_url,
        _settings(request).public_base_url,
        _settings(request).public_origins,
    )
    return {
        **settings_map,
        "settings": settings_map,
        "supported": {
            "bitrates": list(SUPPORTED_BITRATES),
            "transitions": list(TRANSITIONS),
            "repeat_modes": list(REPEAT_MODES),
            "rotation_modes": list(ROTATION_MODES),
        },
    }


@router.put("/settings")
def put_settings(
    request: Request,
    body: dict = Body(...),
    conn: sqlite3.Connection = Depends(get_conn),
    session: dict = Depends(require_csrf),
):
    settings = _settings(request)
    now = _now(request)
    if isinstance(body, dict) and isinstance(body.get("settings"), dict):
        body = body["settings"]
    values = _validate_settings(conn, body, now, settings.public_origins)
    previous = db.all_settings(conn)
    if "public_base_url" in values:
        current = previous.get("public_base_url") or settings.public_base_url
        target = values["public_base_url"]
        if target != current and dns_status.primary_verified(settings, target, now) is False:
            raise ApiError(
                409,
                "primary_not_verified",
                "Основным можно сделать только проверенный HTTPS-адрес. "
                "Запустите проверку адресов и повторите.",
            )
    engine_values = {
        key: values.get(key, previous.get(key, "")) for key in ENGINE_SETTING_KEYS
    }
    changed_engine_fields = {
        key: values[key]
        for key in ENGINE_SETTING_KEYS
        if key in values and previous.get(key, "") != values[key]
    }
    engine_restarted = False
    if changed_engine_fields:
        try:
            _write_engine_files(settings, engine_values, changed_engine_fields)
        except OSError:
            raise ApiError(
                500,
                "engine_config_write_failed",
                "Не удалось записать конфигурацию движка. Изменения не сохранены.",
            )
    desired_change = values.pop("desired_state", None)
    state = request.app.state
    with state.settings_lock:
        updated = state.settings
        if "public_base_url" in values:
            updated = dataclasses.replace(updated, public_base_url=values["public_base_url"])
        with db.transaction(conn):
            for key, value in values.items():
                db.set_setting(conn, key, value)
        if updated is not state.settings:
            state.settings = state.station.settings = state.scheduler.settings = updated
    if changed_engine_fields:
        engine_restarted = request.app.state.station.restart_for_settings(conn, now)
    if desired_change is not None:
        if desired_change == "playing":
            request.app.state.station.start(conn, now)
        else:
            request.app.state.station.stop(conn, now)
    public_base_only = "public_base_url" in values and desired_change is None and all(
        key == "public_base_url" or previous.get(key) == value for key, value in values.items()
    )
    status = state.station_status
    synced = False
    if not public_base_only:
        queue_engine.ensure_queue(conn, request.app.state.settings, now)
        synced = _sync(request, conn)
        request.app.state.scheduler.wake()
        if desired_change == "playing":
            _prefetch_shuffle_source(request, conn)
        status = state.station.status(conn, now)
        state.station_status = status
    settings_map = db.all_settings(conn)
    if settings_map.get("engine_last_error"):
        settings_map["engine_last_error"] = sanitize_user_error(
            settings_map["engine_last_error"],
            fallback="Не удалось выполнить действие с движком. Проверьте службу и журнал.",
        ) or ""
    settings_map["public_base_url"] = safe_public_base(
        settings_map.get("public_base_url") or request.app.state.settings.public_base_url,
        request.app.state.settings.public_base_url,
        request.app.state.settings.public_origins,
    )
    application_fields = (
        {"engine_synced": False, "application": "saved"}
        if public_base_only
        else _application_fields(request, conn, synced)
    )
    return {
        **settings_map,
        "settings": settings_map,
        "station": status,
        "engine_restarted": engine_restarted,
        "engine_fields_changed": sorted(changed_engine_fields),
        "state_revision": queue_engine.state_revision(conn),
        "applied_revision": _applied_revision(request),
        **application_fields,
    }


def _origin_status_payload(request: Request, conn: sqlite3.Connection) -> dict:
    settings = _settings(request)
    base = public_base(conn, settings)
    primary_id, entries = origin_entries(settings.public_origins, base)
    return {"primary_id": primary_id, "config_only": True,
            **dns_status.snapshot(settings, entries, _now(request))}


@router.get("/settings/origins")
def get_public_origins(request: Request, conn: sqlite3.Connection = Depends(get_conn)):
    """Return configured origins and the latest explicit DNS observation."""

    return _origin_status_payload(request, conn)


@router.post("/settings/origins/check")
async def check_public_origins(
    request: Request,
    conn: sqlite3.Connection = Depends(get_conn),
    session: dict = Depends(require_csrf),
):
    """Check DNS via the system resolver without changing provider state."""

    await dns_status.collect(_settings(request), _now(request))
    return _origin_status_payload(request, conn)


def _apply_anu_key(request: Request, key: str) -> None:
    state = request.app.state
    with state.settings_lock:
        settings = dataclasses.replace(state.settings, anu_api_key=str(key or ""))
        state.settings = state.station.settings = state.scheduler.settings = settings
    if key:
        randomness.activate_anu_key(settings, key)
    else:
        randomness.deactivate_anu_key()


@router.get("/settings/qrng")
def get_qrng_status(request: Request):
    return randomness.status(_settings(request))


@router.post("/settings/anu/check")
def check_anu_key(
    request: Request,
    body: dict = Body(...),
    session: dict = Depends(require_csrf),
):
    settings = _settings(request)
    candidate = str((body or {}).get("api_key") or "").strip()
    if not candidate:
        candidate = settings.anu_api_key
    if not candidate:
        raise ApiError(
            422,
            "anu_key_missing",
            "Введите ключ ANU или сохраните его перед проверкой.",
            {"api_key": "Ключ не задан."},
        )
    result = randomness.validate_anu_key(settings, candidate)
    category = result.get("category")
    return {
        "ok": bool(result.get("ok")),
        "category": category,
        "cached": bool(result.get("cached")),
        "retryable": category in (
            "network",
            "timeout",
            "server",
            "tls",
            "rate_limited",
            "quota",
            "quota_exhausted",
        ),
        "status": randomness.status(settings),
    }


@router.put("/settings/anu")
def put_anu_key(
    request: Request,
    body: dict = Body(...),
    conn: sqlite3.Connection = Depends(get_conn),
    session: dict = Depends(require_csrf),
):
    settings = _settings(request)
    candidate = str((body or {}).get("api_key") or "").strip()
    if not candidate:
        raise ApiError(
            422,
            "anu_key_missing",
            "Введите ключ ANU.",
            {"api_key": "Ключ не задан."},
        )
    if len(candidate) > 512:
        raise ApiError(
            422,
            "anu_key_invalid",
            "Ключ ANU слишком длинный.",
            {"api_key": "Проверьте ключ."},
        )
    result = randomness.validate_anu_key(settings, candidate)
    if not result.get("ok"):
        category = result.get("category")
        if category in ("auth", "invalid_response", "invalid_request"):
            raise ApiError(
                422,
                "anu_key_rejected",
                "ANU не принял этот ключ.",
                {"api_key": "Проверьте ключ ANU."},
            )
        if category in ("quota", "quota_exhausted"):
            raise ApiError(
                503,
                "anu_quota_exhausted",
                "Месячный лимит запросов ANU исчерпан. Ключ не изменён.",
            )
        raise ApiError(
            503,
            "anu_unavailable",
            "Не удалось проверить ключ ANU. Повторите проверку позже.",
        )
    db.set_setting(conn, randomness.ANU_KEY_SETTING, candidate)
    db.set_setting(conn, randomness.ANU_KEY_UI_SETTING, "1")
    conn.commit()
    _apply_anu_key(request, candidate)
    return {"status": randomness.status(_settings(request))}


@router.delete("/settings/anu")
def delete_anu_key(
    request: Request,
    conn: sqlite3.Connection = Depends(get_conn),
    session: dict = Depends(require_csrf),
):
    db.set_setting(conn, randomness.ANU_KEY_SETTING, "")
    db.set_setting(conn, randomness.ANU_KEY_UI_SETTING, "1")
    conn.commit()
    _apply_anu_key(request, "")
    return {"status": randomness.status(_settings(request))}


@router.get("/storage")
def storage(request: Request, conn: sqlite3.Connection = Depends(get_conn)):
    settings = _settings(request)
    totals = db.library_totals(conn)
    cover_bytes = 0
    for directory in (
        settings.cover_dir,
        settings.playlist_cover_dir,
        settings.cover_dir / "custom",
    ):
        try:
            for entry in os.scandir(directory):
                if entry.is_file():
                    cover_bytes += entry.stat().st_size
        except OSError:
            continue
    free_bytes = total_bytes = 0
    try:
        statvfs = os.statvfs(str(settings.music_dir))
        free_bytes = statvfs.f_bavail * statvfs.f_frsize
        total_bytes = statvfs.f_blocks * statvfs.f_frsize
    except (AttributeError, OSError):
        usage = shutil.disk_usage(settings.music_dir)
        free_bytes, total_bytes = usage.free, usage.total
    try:
        db_bytes = settings.db_path.stat().st_size
    except OSError:
        db_bytes = 0
    return {
        "tracks": totals["count"],
        "bytes": totals["bytes"],
        "pending_delete_count": totals["pending_delete_count"],
        "pending_delete_bytes": totals["pending_delete_bytes"],
        "cover_bytes": cover_bytes,
        "db_bytes": db_bytes,
        "free_bytes": free_bytes,
        "total_bytes": total_bytes,
        "limit_gb": db.get_float_setting(conn, "max_library_gb", 0.0),
    }


@router.get("/storage/disk")
def storage_disk(request: Request):
    """Aggregate free-space status for the upload dialog (no foreign paths)."""

    settings = _settings(request)
    if media._platform_disk_endpoints(settings) is not None:
        status = media.platform_disk_status(settings)
        if not isinstance(status, dict):
            raise ApiError(
                503,
                "disk_status_unavailable",
                "Не удалось получить данные о месте на диске.",
            )
        return {
            "ok": True,
            "available": True,
            **{
                key: int(status.get(key) or 0)
                for key in (
                    "total_bytes",
                    "used_bytes",
                    "free_bytes",
                    "reserved_bytes",
                    "system_reserve_bytes",
                    "available_bytes",
                )
            },
        }
    try:
        state = media.disk_state(settings)
    except OSError:
        raise ApiError(
            503,
            "disk_status_unavailable",
            "Не удалось получить данные о месте на диске.",
        ) from None
    return state


@router.get("/services")
def services(request: Request, conn: sqlite3.Connection = Depends(get_conn)):
    return {
        "services": request.app.state.station.services(conn),
        "last_error_id": db.get_setting(conn, "_engine_last_error_id") or None,
        "last_error_correlation_id": (
            db.get_setting(conn, "_engine_last_error_correlation_id") or None
        ),
    }


@router.get("/history")
def admin_history(
    request: Request,
    limit: int = 50,
    conn: sqlite3.Connection = Depends(get_conn),
):
    limit = max(1, min(int(limit or 50), 200))
    rows = conn.execute(
        "SELECT h.*, COALESCE(t.custom_cover_path, t.cover_path) AS cover_path, "
        "t.cover_path AS track_cover_path, t.custom_cover_path AS track_custom_cover_path, "
        "t.updated_at AS track_updated_at, t.replaced_at AS track_replaced_at "
        "FROM history h LEFT JOIN tracks t ON t.id = h.track_id "
        "ORDER BY h.started_at DESC, h.id DESC LIMIT ?",
        (limit,),
    ).fetchall()
    settings = _settings(request)
    base = request_public_base(request, conn, settings)
    items = []
    for row in rows:
        items.append(
            {
                "id": row["id"],
                "track_id": row["track_id"],
                "title": row["title"],
                "artist": row["artist"],
                "album": row["album"],
                "started_at": row["started_at"],
                "ended_at": row["ended_at"],
                "source": source_payload(conn, row["source_kind"], row["source_ref"]),
                "cover_url": (
                    public_cover_url(
                        settings,
                        row["track_id"],
                        {
                            "cover_path": row["track_cover_path"],
                            "custom_cover_path": row["track_custom_cover_path"],
                            "updated_at": row["track_updated_at"],
                            "replaced_at": row["track_replaced_at"],
                        },
                        base=base,
                    )
                    if row["track_id"] and row["cover_path"]
                    else None
                ),
            }
        )
    return {"items": items}


@router.get("/links")
def links(request: Request, conn: sqlite3.Connection = Depends(get_conn)):
    settings = _settings(request)
    base = request_public_base(request, conn, settings)
    stream_prefix = public_stream_prefix(settings)
    api_prefix = public_api_prefix(settings)
    stream = f"{base}{stream_prefix}/radio.mp3"
    items = [
        {
            "key": "mp3",
            "label": "Прямая ссылка на поток",
            "url": stream,
            "description": "Прямая ссылка на аудиопоток для интернет-радиоплееров и совместимых приложений",
            "primary": True,
        }
    ]
    if settings.public_http_base_url:
        items.append(
            {
                "key": "http_mp3",
                "label": "HTTP-поток",
                "url": f"{settings.public_http_base_url}{stream_prefix}/radio.mp3",
                "description": "Дополнительная HTTP-ссылка на тот же аудиопоток",
            }
        )
    items.extend(
        [
            {
                "key": "player",
                "label": "Публичный плеер",
                "url": f"{base}{stream_prefix}/",
                "description": "Страница прослушивания в браузере",
            },
            {
                "key": "m3u",
                "label": "Плейлист M3U",
                "url": f"{base}{stream_prefix}/radio.m3u",
                "description": "Файл плейлиста для VLC и других плееров",
            },
            {
                "key": "pls",
                "label": "Плейлист PLS",
                "url": f"{base}{stream_prefix}/radio.pls",
                "description": "Файл плейлиста PLS для совместимых плееров",
            },
            {
                "key": "metadata",
                "label": "Метаданные эфира",
                "url": f"{base}{api_prefix}/now-playing",
                "description": "Текущий трек, источник и статистика станции в JSON",
            },
        ]
    )
    primary = public_base(conn, settings)
    _primary_id, origin_list = origin_entries(settings.public_origins, primary)
    per_origin = []
    for entry in origin_list:
        origin_base = str(entry["origin"])
        per_origin.append(
            {
                "id": entry["id"],
                "origin": entry["origin"],
                "label": entry["label"],
                "primary": entry["primary"],
                "urls": {
                    "stream": f"{origin_base}{stream_prefix}/radio.mp3",
                    "m3u": f"{origin_base}{stream_prefix}/radio.m3u",
                    "pls": f"{origin_base}{stream_prefix}/radio.pls",
                    "player": f"{origin_base}{stream_prefix}/",
                    "metadata": f"{origin_base}{api_prefix}/now-playing",
                },
            }
        )
    return {"links": items, "origins": per_origin}
