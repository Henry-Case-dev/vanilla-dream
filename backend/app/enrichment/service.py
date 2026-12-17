"""Atomic enrichment application, cover promotion and optimistic rechecks."""

from __future__ import annotations

import io
import json
import os
import re
import sqlite3
import threading
from datetime import datetime
from pathlib import Path

from .. import db, media
from ..config import Settings
from ..util import ApiError, to_iso
from . import store
from .eligibility import compute_version, get_state


_TRACK_LOCKS_GUARD = threading.Lock()
_TRACK_LOCKS: dict[str, threading.RLock] = {}


def track_lock(track_id: str) -> threading.RLock:
    with _TRACK_LOCKS_GUARD:
        lock = _TRACK_LOCKS.get(str(track_id))
        if lock is None:
            lock = threading.RLock()
            _TRACK_LOCKS[str(track_id)] = lock
        return lock


class StaleConflict(Exception):
    def __init__(self, code: str = "stale_conflict", reason: str = "track_changed"):
        super().__init__(code)
        self.code = code
        self.reason = reason


def _safe_track_id(track_id: str) -> str:
    return re.sub(r"[^A-Za-z0-9_-]", "_", str(track_id))[:64] or "track"


def _staging_path(settings: Settings, rel_path: str) -> Path:
    from .store import staging_root

    root = staging_root(settings)
    candidate = root / str(rel_path)
    from ..util import is_relative_to

    if not is_relative_to(candidate, root) or not candidate.is_file():
        raise ApiError(409, "cover_unavailable", "Обложка варианта недоступна.")
    return candidate


def promote_staged_cover(
    settings: Settings, track_id: str, rel_path: str
) -> tuple[str, Path, bool]:
    """Promote a validated staged preview through the existing cover pipeline."""

    staged = _staging_path(settings, rel_path)
    try:
        data = staged.read_bytes()
    except OSError as exc:
        raise ApiError(409, "cover_unavailable", "Обложка варианта недоступна.") from exc
    temp_path: Path | None = None
    try:
        temp_path, relative = media.prepare_custom_cover(
            settings, track_id, io.BytesIO(data)
        )
        final = settings.cover_dir / relative
        existed = final.exists()
        os.replace(temp_path, final)
        temp_path = None
        return relative, final, existed
    except ApiError:
        raise
    except OSError as exc:
        raise ApiError(507, "not_enough_space", "Не удалось сохранить обложку.") from exc
    finally:
        if temp_path is not None:
            try:
                temp_path.unlink(missing_ok=True)
            except OSError:
                pass


def apply_changes(
    conn: sqlite3.Connection,
    settings: Settings,
    track_id: str,
    *,
    fields: dict,
    cover_rel_path: str | None,
    source: str,
    expected_version: str,
    now: datetime,
    proposal_id: str | None = None,
    candidate_id: str | None = None,
    idempotency_key: str | None = None,
    epoch_check=None,
    proposal_scope: str = "all",
    last_release_mbid: str | None = None,
) -> dict:
    """Apply selected tag fields and/or a staged cover atomically.

    ``source`` is ``auto`` (undo snapshot recorded) or ``manual`` (explicit
    user choice, protected provenance). All concurrency checks run inside the
    short ``BEGIN IMMEDIATE`` transaction after file promotion; a failed check
    removes the newly promoted cover and leaves the track untouched.
    """

    with track_lock(track_id):
        return _apply_changes_locked(
            conn,
            settings,
            track_id,
            fields=fields,
            cover_rel_path=cover_rel_path,
            source=source,
            expected_version=expected_version,
            now=now,
            proposal_id=proposal_id,
            candidate_id=candidate_id,
            idempotency_key=idempotency_key,
            epoch_check=epoch_check,
            proposal_scope=proposal_scope,
            last_release_mbid=last_release_mbid,
        )


def _apply_changes_locked(
    conn: sqlite3.Connection,
    settings: Settings,
    track_id: str,
    *,
    fields: dict,
    cover_rel_path: str | None,
    source: str,
    expected_version: str,
    now: datetime,
    proposal_id: str | None,
    candidate_id: str | None,
    idempotency_key: str | None,
    epoch_check,
    proposal_scope: str,
    last_release_mbid: str | None,
) -> dict:
    row = conn.execute(
        "SELECT * FROM tracks WHERE id = ? AND pending_delete = 0", (track_id,)
    ).fetchone()
    if row is None:
        raise StaleConflict("track_not_found", "track_missing")
    state_before = get_state(conn, track_id)
    current_version = compute_version(row, state_before)
    if str(expected_version or "") != current_version:
        raise StaleConflict("stale_conflict", "version_changed")

    clean_fields: dict = {}
    for field, value in (fields or {}).items():
        if field not in ("title", "artist", "album", "genre", "year"):
            continue
        if field == "year":
            if value in (None, ""):
                continue
            try:
                year = int(value)
            except (TypeError, ValueError):
                raise ApiError(422, "invalid_change", "Некорректный год.") from None
            if row["year"] == year:
                continue
            clean_fields["year"] = year
        elif field == "title":
            text = str(value or "").strip()
            if not text:
                continue
            same = str(row["title"] or "").strip() == text
            proven_fallback = bool(
                state_before
                and (state_before.get("provenance") or {}).get("title") == "filename"
            )
            if same and not proven_fallback:
                continue
            clean_fields["title"] = text[:300]
        else:
            text = str(value or "").strip()
            text_value = text[:300] if text else None
            existing = row[field]
            if (existing is None and text_value is None) or str(existing or "") == str(text_value or ""):
                continue
            clean_fields[field] = text_value
    if not clean_fields and not cover_rel_path:
        raise ApiError(409, "no_changes", "Нет изменений для применения.")

    new_relative: str | None = None
    final_path: Path | None = None
    existed_before = False
    old_custom = row["custom_cover_path"]
    if cover_rel_path:
        # Promotion uses the existing validated/rendered cover pipeline; only a
        # newly created file is removed on rollback.
        new_relative, final_path, existed_before = promote_staged_cover(
            settings, track_id, cover_rel_path
        )

    started = not conn.in_transaction
    try:
        if started:
            conn.execute("BEGIN IMMEDIATE")
        fresh = conn.execute(
            "SELECT * FROM tracks WHERE id = ? AND pending_delete = 0", (track_id,)
        ).fetchone()
        if fresh is None:
            raise StaleConflict("track_not_found", "track_missing")
        fresh_state = get_state(conn, track_id)
        if compute_version(fresh, fresh_state) != str(expected_version or ""):
            raise StaleConflict("stale_conflict", "version_changed")
        if epoch_check is not None and not epoch_check():
            raise StaleConflict("proposal_stale", "config_changed")
        if proposal_id:
            proposal = conn.execute(
                "SELECT * FROM enrichment_proposals WHERE id = ? AND track_id = ?",
                (proposal_id, track_id),
            ).fetchone()
            if proposal is None or proposal["state"] != "open":
                raise StaleConflict("proposal_stale", "proposal_closed")
        stamp = to_iso(now)
        updates = dict(clean_fields)
        if new_relative:
            updates["custom_cover_path"] = new_relative
        applied_fields = sorted(clean_fields.keys())
        if updates:
            updates["updated_at"] = stamp
            assignments = ", ".join(f"{key} = ?" for key in updates)
            conn.execute(
                f"UPDATE tracks SET {assignments} WHERE id = ?",
                (*updates.values(), track_id),
            )
        if source == "auto":
            snapshot = {
                "fields": {
                    field: {
                        "before": fresh[field],
                        "after": value,
                    }
                    for field, value in clean_fields.items()
                },
                "cover": (
                    {
                        "before_custom": fresh["custom_cover_path"],
                        "before_cover_path": fresh["cover_path"],
                        "after_custom": new_relative,
                    }
                    if new_relative
                    else None
                ),
                "candidate_id": candidate_id,
                "proposal_id": proposal_id,
            }
            store.set_undo(
                conn,
                track_id=track_id,
                proposal_id=proposal_id,
                candidate_id=candidate_id,
                input_version=current_version,
                file_sha256=str(fresh["sha256"] or ""),
                snapshot=snapshot,
                now=now,
            )
        provenance_delta = {
            field: ("enrichment" if source == "auto" else "manual")
            for field in applied_fields
        }
        protected_add: set[str] = set()
        if new_relative:
            provenance_delta["cover"] = "enrichment" if source == "auto" else "manual"
            protected_add.add("cover")
        if source == "manual":
            protected_add.update(applied_fields)
        resolved_release_mbid = (
            str(last_release_mbid)
            if new_relative and last_release_mbid
            else None
        )
        store.update_state(
            conn,
            track_id,
            now,
            provenance=provenance_delta,
            protected_add=protected_add,
            processing="idle",
            last_release_mbid=resolved_release_mbid,
        )
        if proposal_id:
            conn.execute(
                "UPDATE enrichment_proposals SET state = 'applied', "
                "rejected_parts = rejected_parts, updated_at = ?, decided_at = ? "
                "WHERE id = ?",
                (stamp, stamp, proposal_id),
            )
        detail = {
            "source": source,
            "fields": applied_fields,
            "values": clean_fields,
            "cover": bool(new_relative),
            "cover_relative": new_relative,
            "scope": "all" if (clean_fields and new_relative) else (
                "tags" if clean_fields else "cover"
            ),
        }
        if source == "manual":
            detail["scope"] = proposal_scope if proposal_scope in ("all", "tags", "cover") else detail["scope"]
        store.record_decision(
            conn,
            track_id=track_id,
            proposal_id=proposal_id,
            candidate_id=candidate_id,
            input_version=current_version,
            action="apply",
            scope=detail["scope"],
            detail=detail,
            idempotency_key=idempotency_key if source == "manual" else None,
            now=now,
        )
        if started:
            conn.commit()
    except BaseException:
        if started:
            conn.rollback()
        if final_path is not None and not existed_before:
            try:
                final_path.unlink(missing_ok=True)
            except OSError:
                pass
        raise
    if old_custom and new_relative and str(old_custom) != str(new_relative):
        media.remove_custom_cover(settings, old_custom)
    if cover_rel_path:
        store.delete_staged_files(settings, rel_paths=[cover_rel_path])
    updated = conn.execute("SELECT * FROM tracks WHERE id = ?", (track_id,)).fetchone()
    new_version = compute_version(updated, get_state(conn, track_id))
    return {
        "track": updated,
        "version": new_version,
        "applied_fields": applied_fields,
        "cover_relative": new_relative,
        "scope": detail["scope"],
    }


def undo_is_current(conn: sqlite3.Connection, track_id: str, undo: dict | None = None, row=None, state: dict | None = None) -> bool:
    undo = undo if undo is not None else store.get_undo(conn, track_id)
    if undo is None:
        return False
    row = row if row is not None else conn.execute(
        "SELECT * FROM tracks WHERE id = ? AND pending_delete = 0", (track_id,)
    ).fetchone()
    if row is None:
        return False
    if str(row["sha256"] or "") != str(undo.get("file_sha256") or ""):
        return False
    snapshot = undo.get("snapshot") or {}
    fields_snapshot = snapshot.get("fields") or {}
    cover_snapshot = snapshot.get("cover")
    state = state if state is not None else (get_state(conn, track_id) or {})
    provenance = state.get("provenance") or {}
    for field, info in fields_snapshot.items():
        if field not in ("title", "artist", "album", "genre", "year"):
            continue
        if row[field] != info.get("after") or provenance.get(field) == "manual":
            return False
    if cover_snapshot:
        if (
            str(row["custom_cover_path"] or "") != str(cover_snapshot.get("after_custom") or "")
            or provenance.get("cover") == "manual"
        ):
            return False
    return True


def can_undo(conn: sqlite3.Connection, track_id: str) -> bool:
    undo = store.get_undo(conn, track_id)
    if undo is None:
        return False
    return undo_is_current(conn, track_id, undo)


def undo_auto(conn: sqlite3.Connection, settings: Settings, track_id: str, now: datetime) -> dict:
    """Undo the last auto-applied improvement only if every value is current."""

    with track_lock(track_id):
        started = not conn.in_transaction
        if started:
            conn.execute("BEGIN IMMEDIATE")
        try:
            return _undo_auto_locked(conn, settings, track_id, now, started)
        except BaseException:
            if started:
                conn.rollback()
            raise


def _undo_auto_locked(
    conn: sqlite3.Connection, settings: Settings, track_id: str, now: datetime, started: bool
) -> dict:
    undo = store.get_undo(conn, track_id)
    if undo is None:
        raise ApiError(409, "undo_unavailable", "Отменять нечего.")
    row = conn.execute(
        "SELECT * FROM tracks WHERE id = ? AND pending_delete = 0", (track_id,)
    ).fetchone()
    if row is None:
        raise ApiError(404, "track_not_found", "Трек не найден.")
    if str(row["sha256"] or "") != str(undo.get("file_sha256") or ""):
        raise ApiError(409, "stale_conflict", "Трек изменился. Отмена недоступна.")
    snapshot = undo.get("snapshot") or {}
    fields_snapshot = snapshot.get("fields") or {}
    cover_snapshot = snapshot.get("cover")
    current_state = get_state(conn, track_id) or {}
    if not undo_is_current(conn, track_id, undo, row, current_state):
        raise ApiError(
            409,
            "stale_conflict",
            "Данные уже изменились. Отмена недоступна.",
        )
    remove_cover_relative = None
    if cover_snapshot:
        remove_cover_relative = cover_snapshot.get("after_custom")
    updates: dict = {}
    for field, info in fields_snapshot.items():
        if field in ("title", "artist", "album", "genre", "year"):
            updates[field] = info.get("before")
    if cover_snapshot:
        updates["custom_cover_path"] = cover_snapshot.get("before_custom")
    if updates:
        updates["updated_at"] = to_iso(now)
        assignments = ", ".join(f"{key} = ?" for key in updates)
        conn.execute(
            f"UPDATE tracks SET {assignments} WHERE id = ?",
            (*updates.values(), track_id),
        )
    protected_add = set(fields_snapshot.keys()) | ({"cover"} if cover_snapshot else set())
    provenance_delta = {field: "manual_restored" for field in protected_add}
    store.update_state(
        conn,
        track_id,
        now,
        provenance=provenance_delta,
        protected_add=protected_add,
        processing="idle",
        last_release_mbid=None,
    )
    store.clear_undo(conn, track_id, now)
    if undo.get("proposal_id"):
        store.mark_proposal_stale(
            conn, settings, str(undo["proposal_id"]), now, state="rejected"
        )
    store.record_decision(
        conn,
        track_id=track_id,
        proposal_id=undo.get("proposal_id"),
        candidate_id=undo.get("candidate_id"),
        input_version=str(undo.get("input_version") or ""),
        action="undo",
        scope="all",
        detail={"fields": sorted(fields_snapshot.keys()), "cover": bool(cover_snapshot)},
        idempotency_key=None,
        now=now,
    )
    if started:
        conn.commit()
    else:
        conn.commit()
    if remove_cover_relative:
        media.remove_custom_cover(settings, remove_cover_relative)
    updated = conn.execute("SELECT * FROM tracks WHERE id = ?", (track_id,)).fetchone()
    return {
        "track": updated,
        "version": compute_version(updated, get_state(conn, track_id)),
    }
