"""SQLite persistence for enrichment state, jobs, proposals, decisions and undo."""

from __future__ import annotations

import json
import sqlite3
import uuid
from datetime import datetime, timedelta
from pathlib import Path

from .. import db
from ..config import Settings
from ..util import is_relative_to, parse_iso, to_iso
from .eligibility import compute_version, cover_is_real, evaluate, get_state

STAGING_TTL_DAYS = 7
_UNSET = object()


def current_config_epoch(conn: sqlite3.Connection, settings: Settings) -> str:
    try:
        if getattr(settings, "platform_mode", False):
            raw = db.get_setting(conn, "_platform_enrichment_config", "")
            if raw:
                try:
                    parsed = json.loads(raw)
                except (TypeError, ValueError):
                    parsed = {}
                if isinstance(parsed, dict) and parsed.get("config_epoch"):
                    return str(parsed["config_epoch"])
            epoch = db.get_setting(conn, "_platform_enrichment_epoch", "")
            return str(epoch) if epoch else "platform:0"
        local = db.get_setting(conn, "_enrichment_local_epoch", "0")
        return f"local:{local or '0'}"
    except sqlite3.Error:
        return "local:0"


def enrichment_root(settings: Settings) -> Path:
    return settings.db_path.parent / "enrichment"


def staging_root(settings: Settings) -> Path:
    return enrichment_root(settings) / "staging"


def _json_dump(value) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def _ensure_state_row(conn: sqlite3.Connection, track_id: str, now: datetime) -> sqlite3.Row:
    row = conn.execute(
        "SELECT * FROM enrichment_state WHERE track_id = ?", (track_id,)
    ).fetchone()
    if row is not None:
        return row
    stamp = to_iso(now)
    conn.execute(
        "INSERT INTO enrichment_state(track_id, input_version, provenance, protected_fields, "
        "suppressed_parts, processing, created_at, updated_at) "
        "VALUES(?, '', '{}', '[]', '[]', 'idle', ?, ?)",
        (track_id, stamp, stamp),
    )
    return conn.execute(
        "SELECT * FROM enrichment_state WHERE track_id = ?", (track_id,)
    ).fetchone()


def update_state(
    conn: sqlite3.Connection,
    track_id: str,
    now: datetime,
    *,
    provenance: dict | None = None,
    protected_add=(),
    protected_remove=(),
    suppressed_add=(),
    suppressed_remove=(),
    processing: str | None = None,
    last_error: str | None = None,
    error_class: str | None = None,
    last_search_at: str | None = None,
    last_release_mbid: str | None | object = _UNSET,
    input_version: str | None = None,
) -> dict:
    """Lazily upsert one track's enrichment state.

    Only tracks that are actually processed or manually edited get a state row;
    complete legacy tracks are never mass-updated.
    """

    row = conn.execute("SELECT * FROM tracks WHERE id = ?", (track_id,)).fetchone()
    if row is None:
        raise KeyError(track_id)
    _ensure_state_row(conn, track_id, now)
    state = get_state(conn, track_id) or {}
    prov = dict(state.get("provenance") or {})
    if provenance:
        for key, value in provenance.items():
            if value is None:
                prov.pop(key, None)
            else:
                prov[key] = value
    protected = set(state.get("protected_fields") or [])
    protected.update(protected_add or ())
    protected.difference_update(protected_remove or ())
    suppressed = set(state.get("suppressed_parts") or [])
    suppressed.update(suppressed_add or ())
    suppressed.difference_update(suppressed_remove or ())
    stamp = to_iso(now)
    version = input_version
    if version is None:
        version = compute_version(
            row,
            {
                "provenance": prov,
                "protected_fields": sorted(protected),
                "suppressed_parts": sorted(suppressed),
            },
        )
    assignments = [
        "input_version = ?",
        "provenance = ?",
        "protected_fields = ?",
        "suppressed_parts = ?",
        "updated_at = ?",
    ]
    values: list = [
        version,
        _json_dump(prov),
        _json_dump(sorted(protected)),
        _json_dump(sorted(suppressed)),
        stamp,
    ]
    if processing is not None:
        assignments.append("processing = ?")
        values.append(processing)
    if last_error is not None:
        assignments.append("last_error = ?")
        values.append(last_error)
    if error_class is not None or last_error is not None:
        assignments.append("error_class = ?")
        values.append(error_class)
    if last_search_at is not None:
        assignments.append("last_search_at = ?")
        values.append(last_search_at)
    if last_release_mbid is not _UNSET:
        assignments.append("last_release_mbid = ?")
        values.append(str(last_release_mbid) if last_release_mbid else None)
    conn.execute(
        f"UPDATE enrichment_state SET {', '.join(assignments)} WHERE track_id = ?",
        (*values, track_id),
    )
    return get_state(conn, track_id) or {}


def refresh_state_version(conn: sqlite3.Connection, settings: Settings, track_id: str, now: datetime) -> str | None:
    row = conn.execute("SELECT * FROM tracks WHERE id = ?", (track_id,)).fetchone()
    if row is None:
        return None
    state = get_state(conn, track_id)
    if state is None:
        return compute_version(row)
    version = compute_version(row, state)
    if state.get("input_version") != version:
        conn.execute(
            "UPDATE enrichment_state SET input_version = ?, updated_at = ? WHERE track_id = ?",
            (version, to_iso(now), track_id),
        )
    return version


# ---------------------------------------------------------------------------
# Jobs
# ---------------------------------------------------------------------------


def job_key(station_id: str, track_id: str, input_version: str) -> str:
    return f"{station_id or 'local'}:{track_id}:{input_version}"


def enqueue_job(
    conn: sqlite3.Connection,
    *,
    station_id: str,
    track_id: str,
    input_version: str,
    kind: str,
    priority: int,
    now: datetime,
    config_epoch: str = "",
    refinement: dict | None = None,
) -> dict:
    """Create or reset the single idempotent job for this track version."""

    key = job_key(station_id, track_id, input_version)
    stamp = to_iso(now)
    existing = conn.execute(
        "SELECT * FROM enrichment_jobs WHERE idempotency_key = ?", (key,)
    ).fetchone()
    refinement_json = _json_dump(refinement or {})
    if existing is not None:
        if existing["state"] in ("queued", "leased", "processing", "staging"):
            if kind == "manual":
                conn.execute(
                    "UPDATE enrichment_jobs SET kind = 'manual', priority = ?, "
                    "search_refinement = ?, config_epoch = ?, next_run_at = NULL, "
                    "updated_at = ? WHERE id = ?",
                    (max(int(priority), int(existing["priority"] or 0)), refinement_json, config_epoch, stamp, existing["id"]),
                )
            return dict(
                conn.execute("SELECT * FROM enrichment_jobs WHERE id = ?", (existing["id"],)).fetchone()
            )
        conn.execute(
            "UPDATE enrichment_jobs SET kind = ?, priority = ?, state = 'queued', "
            "lease_owner = NULL, lease_expires_at = NULL, attempts = 0, next_run_at = NULL, "
            "config_epoch = ?, search_refinement = ?, error_code = NULL, error_class = NULL, "
            "started_at = NULL, finished_at = NULL, updated_at = ? WHERE id = ?",
            (kind, int(priority), config_epoch, refinement_json, stamp, existing["id"]),
        )
        return dict(
            conn.execute("SELECT * FROM enrichment_jobs WHERE id = ?", (existing["id"],)).fetchone()
        )
    conn.execute(
        "INSERT INTO enrichment_jobs(station_id, track_id, input_version, idempotency_key, "
        "kind, priority, state, attempts, max_attempts, config_epoch, search_refinement, "
        "created_at, updated_at) VALUES(?, ?, ?, ?, ?, ?, 'queued', 0, 3, ?, ?, ?, ?)",
        (
            station_id or "local",
            track_id,
            input_version,
            key,
            kind,
            int(priority),
            config_epoch,
            refinement_json,
            stamp,
            stamp,
        ),
    )
    row = conn.execute(
        "SELECT * FROM enrichment_jobs WHERE idempotency_key = ?", (key,)
    ).fetchone()
    return dict(row)


def job_payload(row) -> dict:
    try:
        refinement = json.loads(row["search_refinement"] or "{}")
    except (TypeError, ValueError):
        refinement = {}
    return {
        "id": int(row["id"]),
        "track_id": row["track_id"],
        "kind": row["kind"],
        "state": row["state"],
        "priority": int(row["priority"] or 0),
        "attempts": int(row["attempts"] or 0),
        "error_code": row["error_code"],
        "error_class": row["error_class"],
        "config_epoch": row["config_epoch"],
        "refinement": refinement if isinstance(refinement, dict) else {},
    }


def _stage_file(settings: Settings, rel_path: str | None) -> Path | None:
    if not rel_path:
        return None
    root = staging_root(settings)
    candidate = root / str(rel_path)
    if not is_relative_to(candidate, root):
        return None
    return candidate


def delete_staged_files(settings: Settings, proposal_id: str | None = None, rel_paths=None) -> int:
    removed = 0
    root = staging_root(settings)
    if rel_paths:
        for rel in rel_paths:
            path = _stage_file(settings, rel)
            if path is not None:
                try:
                    path.unlink(missing_ok=True)
                    removed += 1
                except OSError:
                    pass
        return removed
    if proposal_id:
        directory = root / str(proposal_id)
        if is_relative_to(directory, root) and directory.is_dir():
            try:
                entries = list(directory.iterdir())
            except OSError:
                entries = []
            for entry in entries:
                if entry.is_file():
                    try:
                        entry.unlink(missing_ok=True)
                        removed += 1
                    except OSError:
                        pass
            try:
                directory.rmdir()
            except OSError:
                pass
    return removed


def cleanup_staging(
    settings: Settings,
    now: datetime,
    *,
    ttl_days: int = STAGING_TTL_DAYS,
    conn: sqlite3.Connection | None = None,
) -> int:
    """Bounded cleanup of stale previews; never deletes open-proposal previews."""

    root = staging_root(settings)
    if not root.is_dir():
        return 0
    cutoff = now - timedelta(days=ttl_days)
    referenced: set[str] = set()
    own_conn = None
    try:
        query_conn = conn
        if query_conn is None:
            own_conn = db.open_db(settings)
            query_conn = own_conn
        try:
            rows = query_conn.execute(
                "SELECT c.cover_rel_path FROM enrichment_candidates c "
                "JOIN enrichment_proposals p ON p.id = c.proposal_id "
                "WHERE p.state = 'open' AND c.cover_rel_path IS NOT NULL "
                "AND c.cover_rel_path != ''"
            ).fetchall()
        except sqlite3.Error:
            rows = []
        for row in rows:
            value = str(row[0] or "").replace("\\", "/").strip("/")
            if value:
                referenced.add(value)
    finally:
        if own_conn is not None:
            own_conn.close()
    removed = 0
    try:
        entries = list(root.iterdir())[:200]
    except OSError:
        return 0

    def _referenced(rel: str) -> bool:
        rel = rel.replace("\\", "/").strip("/")
        if rel in referenced:
            return True
        prefix = rel + "/"
        return any(item == rel or item.startswith(prefix) for item in referenced)

    for entry in entries:
        if not is_relative_to(entry, root):
            continue
        try:
            rel_entry = entry.relative_to(root).as_posix()
            if entry.is_dir():
                newest = entry.stat().st_mtime
                for child in entry.iterdir():
                    try:
                        newest = max(newest, child.stat().st_mtime)
                    except OSError:
                        pass
                if datetime.fromtimestamp(newest, tz=now.tzinfo) <= cutoff:
                    for child in list(entry.iterdir()):
                        if not child.is_file():
                            continue
                        rel_child = child.relative_to(root).as_posix()
                        if _referenced(rel_child):
                            continue
                        child.unlink(missing_ok=True)
                        removed += 1
                    try:
                        if not any(entry.iterdir()):
                            entry.rmdir()
                    except OSError:
                        pass
            elif entry.is_file():
                if _referenced(rel_entry):
                    continue
                if datetime.fromtimestamp(entry.stat().st_mtime, tz=now.tzinfo) <= cutoff:
                    entry.unlink(missing_ok=True)
                    removed += 1
        except OSError:
            continue
    return removed

def proposal_stage_paths(conn: sqlite3.Connection, proposal_id: str) -> list[str]:
    rows = conn.execute(
        "SELECT cover_rel_path FROM enrichment_candidates WHERE proposal_id = ? "
        "AND cover_rel_path IS NOT NULL AND cover_rel_path != ''",
        (proposal_id,),
    ).fetchall()
    return [str(row["cover_rel_path"]) for row in rows]


def mark_proposal_stale(
    conn: sqlite3.Connection, settings: Settings, proposal_id: str, now: datetime, *, state: str = "stale"
) -> None:
    paths = proposal_stage_paths(conn, proposal_id)
    conn.execute(
        "UPDATE enrichment_proposals SET state = ?, updated_at = ?, decided_at = ? "
        "WHERE id = ? AND state = 'open'",
        (state, to_iso(now), to_iso(now), proposal_id),
    )
    delete_staged_files(settings, rel_paths=paths)
    delete_staged_files(settings, proposal_id=proposal_id)


def invalidate_track_work(
    conn: sqlite3.Connection,
    settings: Settings,
    track_id: str,
    now: datetime,
    *,
    proposal_state: str = "stale",
    cancel_active: bool = True,
    include_terminal: bool = False,
) -> None:
    """Invalidate proposals/jobs after edit, replace, delete or config change."""

    proposals = conn.execute(
        "SELECT id FROM enrichment_proposals WHERE track_id = ? AND state = 'open'",
        (track_id,),
    ).fetchall()
    for proposal in proposals:
        mark_proposal_stale(conn, settings, str(proposal["id"]), now, state=proposal_state)
    if cancel_active:
        stamp = to_iso(now)
        states = ("queued", "leased", "processing", "staging")
        if include_terminal:
            conn.execute(
                "DELETE FROM enrichment_jobs WHERE track_id = ?", (track_id,)
            )
        else:
            conn.execute(
                "UPDATE enrichment_jobs SET state = 'cancelled', lease_owner = NULL, "
                "lease_expires_at = NULL, finished_at = ?, updated_at = ? "
                f"WHERE track_id = ? AND state IN ({','.join('?' for _ in states)})",
                (stamp, stamp, track_id, *states),
            )


def cancel_track(conn: sqlite3.Connection, settings: Settings, track_id: str, now: datetime) -> None:
    """Drop all work for a deleted track and clean its staging previews."""

    invalidate_track_work(
        conn, settings, track_id, now, proposal_state="stale", cancel_active=True, include_terminal=True
    )
    proposals = conn.execute(
        "SELECT id FROM enrichment_proposals WHERE track_id = ?", (track_id,)
    ).fetchall()
    for proposal in proposals:
        delete_staged_files(settings, proposal_id=str(proposal["id"]))
    conn.execute("DELETE FROM enrichment_candidates WHERE track_id = ?", (track_id,))
    conn.execute("DELETE FROM enrichment_proposals WHERE track_id = ?", (track_id,))
    conn.execute("DELETE FROM enrichment_decisions WHERE track_id = ?", (track_id,))
    conn.execute("DELETE FROM enrichment_undo WHERE track_id = ?", (track_id,))
    conn.execute("DELETE FROM enrichment_state WHERE track_id = ?", (track_id,))


def invalidate_config_epoch(
    conn: sqlite3.Connection, settings: Settings, now: datetime, current_epoch: str
) -> None:
    """Invalidate open proposals and release/retry work from an old config epoch."""

    proposals = conn.execute(
        "SELECT id, track_id, config_epoch FROM enrichment_proposals WHERE state = 'open'"
    ).fetchall()
    stale_tracks: set[str] = set()
    for proposal in proposals:
        if str(proposal["config_epoch"] or "") != str(current_epoch):
            mark_proposal_stale(conn, settings, str(proposal["id"]), now, state="stale")
            stale_tracks.add(str(proposal["track_id"]))
    for track_id in stale_tracks:
        conn.execute(
            "UPDATE enrichment_state SET processing = 'idle', updated_at = ? "
            "WHERE track_id = ? AND processing = 'proposal'",
            (to_iso(now), track_id),
        )
    stamp = to_iso(now)
    conn.execute(
        "UPDATE enrichment_jobs SET state = 'queued', lease_owner = NULL, "
        "lease_expires_at = NULL, attempts = 0, next_run_at = NULL, "
        "config_epoch = ?, updated_at = ? "
        "WHERE state IN ('leased', 'processing', 'staging') AND config_epoch != ?",
        (str(current_epoch), stamp, str(current_epoch)),
    )
    conn.execute(
        "UPDATE enrichment_jobs SET state = 'queued', lease_owner = NULL, "
        "lease_expires_at = NULL, next_run_at = NULL, error_code = NULL, "
        "error_class = NULL, config_epoch = ?, updated_at = ? "
        "WHERE state = 'deferred' AND config_epoch != ?",
        (str(current_epoch), stamp, str(current_epoch)),
    )
    if stale_tracks:
        placeholders = ",".join("?" for _ in stale_tracks)
        conn.execute(
            "UPDATE enrichment_jobs SET state = 'queued', lease_owner = NULL, "
            "lease_expires_at = NULL, attempts = 0, next_run_at = NULL, "
            "error_code = NULL, error_class = NULL, config_epoch = ?, updated_at = ? "
            "WHERE state = 'proposal' AND track_id IN (" + placeholders + ")",
            (str(current_epoch), stamp, *sorted(stale_tracks)),
        )
    conn.execute(
        "UPDATE enrichment_state SET processing = 'queued', updated_at = ? "
        "WHERE processing IN ('deferred', 'error', 'proposal') AND track_id IN "
        "(SELECT track_id FROM enrichment_jobs WHERE state = 'queued' "
        "AND (next_run_at IS NULL OR next_run_at = ''))",
        (stamp,),
    )


def recover_leases(conn: sqlite3.Connection, now: datetime, lease_owner: str) -> int:
    """Recover jobs leased by a dead worker or whose lease has expired."""

    rows = conn.execute(
        "SELECT id, lease_owner, lease_expires_at FROM enrichment_jobs "
        "WHERE state IN ('leased', 'processing', 'staging')"
    ).fetchall()
    count = 0
    stamp = to_iso(now)
    now_stamp = stamp or ""
    for row in rows:
        expires = str(row["lease_expires_at"] or "")
        parsed = parse_iso(expires) if expires else None
        expired = (parsed is not None and parsed <= now) or not expires
        if row["lease_owner"] != lease_owner or expired:
            conn.execute(
                "UPDATE enrichment_jobs SET state = 'queued', lease_owner = NULL, "
                "lease_expires_at = NULL, next_run_at = NULL, updated_at = ? WHERE id = ?",
                (stamp, row["id"]),
            )
            count += 1
    return count


# ---------------------------------------------------------------------------
# Proposals / candidates / decisions
# ---------------------------------------------------------------------------


def create_proposal(
    conn: sqlite3.Connection,
    *,
    track_id: str,
    input_version: str,
    config_epoch: str,
    reasons: list[str],
    source_label: str,
    release_url: str | None,
    actions: list[str],
    conflicts: list[str],
    candidates: list[dict],
    now: datetime,
    proposal_id: str | None = None,
) -> str:
    proposal_id = proposal_id or ("ep_" + uuid.uuid4().hex)
    stamp = to_iso(now)
    conn.execute(
        "INSERT INTO enrichment_proposals(id, track_id, input_version, config_epoch, state, "
        "reasons, source_label, release_url, actions, rejected_parts, conflicts, created_at, updated_at) "
        "VALUES(?, ?, ?, ?, 'open', ?, ?, ?, ?, '[]', ?, ?, ?)",
        (
            proposal_id,
            track_id,
            input_version,
            config_epoch,
            _json_dump(reasons),
            source_label,
            release_url,
            _json_dump(actions),
            _json_dump(conflicts),
            stamp,
            stamp,
        ),
    )
    for index, candidate in enumerate(candidates[:5]):
        candidate_id = "ec_" + uuid.uuid4().hex
        conn.execute(
            "INSERT INTO enrichment_candidates(id, proposal_id, track_id, position, title, artist, "
            "album, genre, year, duration, version_label, release_title, release_year, "
            "recording_mbid, release_mbid, release_group_mbid, cover_rel_path, cover_kind, "
            "cover_available, data, created_at) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                candidate_id,
                proposal_id,
                track_id,
                index,
                candidate.get("title"),
                candidate.get("artist"),
                candidate.get("album"),
                candidate.get("genre"),
                candidate.get("year"),
                candidate.get("duration"),
                candidate.get("version_label"),
                candidate.get("release_title"),
                candidate.get("release_year"),
                candidate.get("recording_mbid"),
                candidate.get("release_mbid"),
                candidate.get("release_group_mbid"),
                candidate.get("cover_rel_path"),
                candidate.get("cover_kind"),
                1 if candidate.get("cover_available") else 0,
                _json_dump({k: v for k, v in candidate.items() if k not in {
                    "title", "artist", "album", "genre", "year", "duration", "version_label",
                    "release_title", "release_year", "recording_mbid", "release_mbid",
                    "release_group_mbid", "cover_rel_path", "cover_kind", "cover_available",
                }}),
                stamp,
            ),
        )
        candidate["id"] = candidate_id
    return proposal_id


def record_decision(
    conn: sqlite3.Connection,
    *,
    track_id: str,
    proposal_id: str | None,
    candidate_id: str | None,
    input_version: str,
    action: str,
    scope: str,
    detail: dict,
    idempotency_key: str | None,
    now: datetime,
) -> None:
    conn.execute(
        "INSERT INTO enrichment_decisions(track_id, proposal_id, candidate_id, input_version, "
        "action, scope, detail, idempotency_key, created_at) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            track_id,
            proposal_id,
            candidate_id,
            input_version,
            action,
            scope,
            _json_dump(detail),
            idempotency_key,
            to_iso(now),
        ),
    )


def decision_by_idempotency(conn: sqlite3.Connection, key: str | None):
    if not key:
        return None
    return conn.execute(
        "SELECT * FROM enrichment_decisions WHERE idempotency_key = ?", (key,)
    ).fetchone()


def set_undo(
    conn: sqlite3.Connection,
    *,
    track_id: str,
    proposal_id: str | None,
    candidate_id: str | None,
    input_version: str,
    file_sha256: str,
    snapshot: dict,
    now: datetime,
) -> None:
    stamp = to_iso(now)
    conn.execute(
        "INSERT INTO enrichment_undo(track_id, proposal_id, candidate_id, input_version, "
        "file_sha256, snapshot, active, created_at, updated_at) VALUES(?, ?, ?, ?, ?, ?, 1, ?, ?) "
        "ON CONFLICT(track_id) DO UPDATE SET proposal_id = excluded.proposal_id, "
        "candidate_id = excluded.candidate_id, input_version = excluded.input_version, "
        "file_sha256 = excluded.file_sha256, snapshot = excluded.snapshot, active = 1, "
        "updated_at = excluded.updated_at",
        (track_id, proposal_id, candidate_id, input_version, file_sha256, _json_dump(snapshot), stamp, stamp),
    )


def get_undo(conn: sqlite3.Connection, track_id: str) -> dict | None:
    row = conn.execute(
        "SELECT * FROM enrichment_undo WHERE track_id = ? AND active = 1", (track_id,)
    ).fetchone()
    if row is None:
        return None
    data = dict(row)
    try:
        data["snapshot"] = json.loads(data.get("snapshot") or "{}")
    except (TypeError, ValueError):
        data["snapshot"] = {}
    return data


def clear_undo(conn: sqlite3.Connection, track_id: str, now: datetime) -> None:
    conn.execute(
        "UPDATE enrichment_undo SET active = 0, updated_at = ? WHERE track_id = ?",
        (to_iso(now), track_id),
    )


# ---------------------------------------------------------------------------
# Lifecycle hooks used by media/uploads/api
# ---------------------------------------------------------------------------


AUTO_PRIORITY_BACKFILL = 10
AUTO_PRIORITY_UPLOAD = 50
AUTO_PRIORITY_MANUAL = 100


def on_track_saved(
    conn: sqlite3.Connection,
    settings: Settings,
    track_id: str,
    now: datetime,
    *,
    kind: str = "auto",
    priority: int = AUTO_PRIORITY_UPLOAD,
    config_epoch: str = "",
) -> dict | None:
    """Evaluate a newly promoted/saved track and enqueue only incomplete ones.

    A complete track is left entirely untouched: no state row, no job, no
    proposal, no updated_at/cover/revision change and no external request.
    """

    row = conn.execute("SELECT * FROM tracks WHERE id = ?", (track_id,)).fetchone()
    if row is None or int(row["pending_delete"] or 0):
        return None
    state = get_state(conn, track_id)
    verdict = evaluate(settings, row, state)
    if verdict.complete or not verdict.actionable:
        return None
    version = compute_version(row, state)
    # update_state creates/refreshes the lazy state row for an incomplete track.
    update_state(conn, track_id, now, processing="queued", input_version=version)
    job = enqueue_job(
        conn,
        station_id=str(getattr(settings, "station_id", "") or "local"),
        track_id=track_id,
        input_version=version,
        kind=kind,
        priority=priority,
        now=now,
        config_epoch=config_epoch,
    )
    return job


def on_upload_provenance(
    conn: sqlite3.Connection,
    track_id: str,
    now: datetime,
    *,
    title_from_filename: bool,
) -> None:
    """Persist proven filename-fallback title provenance for new uploads only."""

    if not title_from_filename:
        return
    row = conn.execute("SELECT * FROM tracks WHERE id = ?", (track_id,)).fetchone()
    if row is None:
        return
    update_state(
        conn,
        track_id,
        now,
        provenance={"title": "filename"},
        processing="idle",
    )


def on_manual_edit(
    conn: sqlite3.Connection,
    settings: Settings,
    track_id: str,
    *,
    fields: dict,
    cover_action: str | None = None,
    now: datetime,
) -> None:
    """Record manual provenance, protect cleared values and invalidate stale work."""

    row = conn.execute("SELECT * FROM tracks WHERE id = ?", (track_id,)).fetchone()
    if row is None:
        return
    state = get_state(conn, track_id)
    # Only create lazy state when something is cleared/protected or the track
    # already participated in enrichment; ordinary edits of a complete untouched
    # legacy track stay free of enrichment metadata.
    title_changed = "title" in fields
    if not fields and cover_action not in ("replace", "revert"):
        invalidate_track_work(conn, settings, track_id, now, cancel_active=True)
        return
    provenance_delta = {key: "manual" for key in fields}
    protected_add: set[str] = set()
    protected_remove: set[str] = set()
    for key in fields:
        if key in ("artist", "album", "genre", "year") and fields[key] in (None, ""):
            provenance_delta[key] = "manual_cleared"
            protected_add.add(key)
        elif key in ("artist",):
            protected_add.add(key)
            protected_remove.discard(key)
    if title_changed:
        protected_add.add("title")
    if cover_action == "replace":
        provenance_delta["cover"] = "manual"
        protected_add.add("cover")
        protected_remove.discard("cover")
    elif cover_action == "revert":
        # Reverting removed the custom cover; restore the extracted cover if
        # present, otherwise the deliberately absent cover is protected.
        updated = conn.execute("SELECT * FROM tracks WHERE id = ?", (track_id,)).fetchone()
        cover_state = cover_is_real(settings, updated)
        if cover_state:
            provenance_delta["cover"] = "manual"
            protected_add.add("cover")
        else:
            provenance_delta["cover"] = "manual_cleared"
            protected_add.add("cover")
    update_state(
        conn,
        track_id,
        now,
        provenance=provenance_delta,
        protected_add=protected_add,
        protected_remove=protected_remove,
        processing="idle",
        last_release_mbid=(
            None if cover_action in ("replace", "revert") else _UNSET
        ),
    )
    invalidate_track_work(conn, settings, track_id, now, cancel_active=True)


def on_track_replaced(
    conn: sqlite3.Connection,
    settings: Settings,
    track_id: str,
    now: datetime,
    *,
    title_from_filename: bool | None = None,
) -> None:
    """Invalidate old fingerprint/proposals and evaluate the new file version."""

    invalidate_track_work(
        conn, settings, track_id, now, proposal_state="stale", cancel_active=True
    )
    clear_undo(conn, track_id, now)
    state = get_state(conn, track_id)
    if state is not None:
        # File version changed: old per-version suppressions no longer apply;
        # manual protections/provenance are preserved. A new file's title
        # fallback provenance is decided by its own source tags.
        provenance_delta = None
        if title_from_filename is not None:
            provenance_delta = {"title": "filename" if title_from_filename else None}
        update_state(
            conn,
            track_id,
            now,
            provenance=provenance_delta,
            suppressed_remove=["tags", "cover"],
            processing="idle",
            last_error="",
            error_class="",
            last_release_mbid=None,
        )
    on_track_saved(conn, settings, track_id, now, kind="auto", priority=AUTO_PRIORITY_UPLOAD)
