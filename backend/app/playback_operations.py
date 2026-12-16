"""Durable playback operation correlation (STATE, 2.1.4).

A playback command is not the same thing as its observable result. The
operation row records what was accepted, which server phase it is in and which
terminal outcome (if any) was proven. It is additive to the existing station
status/settings contract and never replaces the real playback state.
"""

from __future__ import annotations

import re
import secrets
import sqlite3
from datetime import datetime

from . import db
from .error_text import DEFAULT_OPERATION_ERROR, sanitize_user_error
from .util import to_iso

PHASES = (
    "accepted",
    "executing",
    "preparing_queue",
    "recovering",
    "confirmed",
    "failed",
    "unknown",
)
ACTIVE_PHASES = (
    "accepted",
    "executing",
    "preparing_queue",
    "recovering",
    "unknown",
)
TERMINAL_PHASES = ("confirmed", "failed")
KINDS = (
    "start",
    "stop",
    "retry",
    "restart",
    "playlist_play",
    "playlist_restart",
    "skip",
    "recover",
    "source_mode",
)

_OPERATION_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,79}$")
_SAFE_ERROR_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,79}$")

SAFE_MESSAGES = {
    "engine_start_failed": "Не удалось запустить движок. Проверьте службу и журнал.",
    "engine_stop_failed": "Не удалось остановить движок. Проверьте службу и журнал.",
    "engine_restart_failed": "Не удалось перезапустить движок. Проверьте службу и журнал.",
    "engine_sync_failed": "Движок не принял подготовленную очередь.",
    "engine_unavailable": "Движок недоступен.",
    "playback_stalled": "Эфир остановился: движок не подтверждает воспроизведение.",
    "library_empty": "В медиатеке нет доступных треков.",
    "playlist_empty": "В выбранном плейлисте нет доступных треков.",
    "engine_lifecycle_failed": "Не удалось выполнить действие с движком.",
    "engine_starting": "Движок запускается, очередь ещё не подтверждена.",
}


def new_operation_id() -> str:
    return "op_" + secrets.token_hex(8)


def normalize_operation_id(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text or not _OPERATION_ID_RE.fullmatch(text):
        return None
    return text


def normalize_idempotency_key(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text or len(text) > 128:
        return None
    return text


def _diagnostic_id(value: object) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    if not text or not _SAFE_ERROR_ID_RE.fullmatch(text):
        return None
    return text


def safe_message(code: str | None, fallback: str | None = None) -> str:
    safe_fallback = sanitize_user_error(fallback)
    if safe_fallback:
        return safe_fallback[:300]
    if code and code in SAFE_MESSAGES:
        return SAFE_MESSAGES[code]
    return DEFAULT_OPERATION_ERROR


def state_revision(conn: sqlite3.Connection) -> int:
    try:
        return int(db.get_setting(conn, "state_revision", "0") or 0)
    except (TypeError, ValueError, sqlite3.Error):
        return 0


def bump_state_revision(conn: sqlite3.Connection) -> int:
    revision = state_revision(conn) + 1
    db.set_setting(conn, "state_revision", str(revision))
    return revision




def _row_dict(row: sqlite3.Row | None) -> dict | None:
    return dict(row) if row is not None else None


def serialize(row: sqlite3.Row | dict | None) -> dict | None:
    if row is None:
        return None
    data = dict(row)
    error = None
    if data.get("error_code") or data.get("error_message"):
        code = data.get("error_code") or "engine_error"
        error = {
            "code": code,
            "message": safe_message(code, data.get("error_message")),
            "retryable": bool(data.get("error_retryable")),
            "error_id": data.get("error_id") or None,
            "correlation_id": data.get("error_correlation_id") or None,
        }
    phase = str(data.get("phase") or "unknown")
    return {
        "operation_id": str(data.get("operation_id") or ""),
        "kind": str(data.get("kind") or ""),
        "phase": phase,
        "desired": data.get("desired") or None,
        "playlist_id": data.get("playlist_id") or None,
        "playlist_mode": data.get("playlist_mode") or None,
        "restart": bool(data.get("restart")),
        "started_from_stopped": bool(data.get("started_from_stopped")),
        "accepted_revision": data.get("accepted_revision"),
        "required_applied_revision": data.get("required_applied_revision"),
        "result_revision": data.get("result_revision"),
        "outcome": data.get("outcome") or None,
        "created_at": data.get("created_at"),
        "updated_at": data.get("updated_at"),
        "completed_at": data.get("completed_at"),
        "error": error if phase in TERMINAL_PHASES else None,
        "superseded_by": data.get("superseded_by") or None,
    }


def get_operation(
    conn: sqlite3.Connection, operation_id: str | None
) -> sqlite3.Row | None:
    if not operation_id:
        return None
    return conn.execute(
        "SELECT * FROM playback_operations WHERE operation_id = ?",
        (operation_id,),
    ).fetchone()


def find_operation(
    conn: sqlite3.Connection,
    *,
    operation_id: str | None = None,
    idempotency_key: str | None = None,
) -> sqlite3.Row | None:
    normalized = normalize_operation_id(operation_id)
    if normalized:
        row = get_operation(conn, normalized)
        if row is not None:
            return row
    key = normalize_idempotency_key(idempotency_key)
    if key:
        return conn.execute(
            "SELECT * FROM playback_operations WHERE idempotency_key = ?",
            (key,),
        ).fetchone()
    return None


def active_operation(conn: sqlite3.Connection) -> dict | None:
    row = conn.execute(
        "SELECT * FROM playback_operations WHERE superseded_by IS NULL "
        "AND phase IN ('accepted', 'executing', 'preparing_queue', 'recovering', 'unknown') "
        "ORDER BY updated_at DESC, rowid DESC LIMIT 1"
    ).fetchone()
    return serialize(row)


def active_operation_id(conn: sqlite3.Connection) -> str | None:
    current = active_operation(conn)
    return current["operation_id"] if current else None


def last_operation(conn: sqlite3.Connection) -> dict | None:
    row = conn.execute(
        "SELECT * FROM playback_operations ORDER BY updated_at DESC, rowid DESC LIMIT 1"
    ).fetchone()
    return serialize(row)


def operation_view(conn: sqlite3.Connection) -> dict:
    active = active_operation(conn)
    last = last_operation(conn)
    # The active operation is authoritative when present; otherwise expose the
    # last completed/attempted operation so a late client can still correlate.
    chosen = active or last
    return {
        "operation_id": chosen["operation_id"] if chosen else None,
        "phase": chosen["phase"] if chosen else None,
        "active_operation": active,
        "last_operation": last,
    }


TERMINAL_TECHNICAL_REASONS = (
    "engine_sync_failed",
    "engine_unavailable",
    "playback_stalled",
)


def present_status(
    state: str,
    reason: str | None,
    *,
    desired: str,
    active_operation: dict | None,
) -> tuple[str, str | None]:
    """Never present an active preparation/recovery as a final engine error.

    The raw diagnostics stay on the operation/error fields; the displayed
    station status remains non-terminal until the server marks the operation
    ``failed``. Terminal failures (no active operation) keep the real error.
    """

    if desired != "playing" or not isinstance(active_operation, dict):
        return state, reason
    phase = str(active_operation.get("phase") or "")
    if phase not in ACTIVE_PHASES:
        return state, reason
    if phase in ("recovering", "unknown") and state in ("starting", "error"):
        return "starting", "recovering"
    if state == "error" and reason in TERMINAL_TECHNICAL_REASONS:
        return "starting", "engine_starting"
    return state, reason


def sync_snapshot(
    conn: sqlite3.Connection,
    now: datetime,
    *,
    phase: str | None = None,
    socket_pending: bool = False,
    in_grace: bool = False,
) -> dict:
    sync_error_at = db.get_setting(conn, "_engine_sync_error") or ""
    start_at = db.get_setting(conn, "_engine_start_at") or ""
    synced = db.get_setting(conn, "_engine_start_synced") == "1"
    pending = bool(
        phase in ACTIVE_PHASES
        or ((in_grace or socket_pending) and not synced)
    )
    reason = None
    if phase in ("preparing_queue", "accepted", "executing"):
        if socket_pending:
            reason = "engine_socket_pending"
        elif in_grace:
            reason = "engine_start_grace"
        elif sync_error_at:
            reason = "queue_ack_pending"
        else:
            reason = "preparing_queue"
    elif phase == "recovering":
        reason = "recovering"
    elif phase == "unknown":
        reason = "unknown"
    elif sync_error_at and not synced:
        reason = "engine_sync_failed"
    attempts = db.get_int_setting(conn, "_engine_recovery_attempts", 0)
    _ = now
    return {
        "pending": pending,
        "reason": reason,
        "since": start_at or sync_error_at or None,
        "attempts": attempts,
        "next_retry": None,
        "synced": synced,
    }


def create_operation(
    conn: sqlite3.Connection,
    now: datetime,
    kind: str,
    *,
    desired: str | None = None,
    playlist_id: str | None = None,
    playlist_mode: str | None = None,
    restart: bool = False,
    started_from_stopped: bool = False,
    operation_id: str | None = None,
    idempotency_key: str | None = None,
    required_applied_revision: int | None = None,
    accepted_revision: int | None = None,
    station_id: str | None = None,
    supersede: bool = True,
    bump_revision: bool = True,
) -> tuple[sqlite3.Row, bool]:
    """Return ``(row, created)``. An existing key is returned untouched."""

    normalized_id = normalize_operation_id(operation_id)
    key = normalize_idempotency_key(idempotency_key)
    existing = find_operation(
        conn, operation_id=normalized_id, idempotency_key=key
    )
    if existing is not None:
        return existing, False
    op_id = normalized_id or new_operation_id()
    stamp = to_iso(now) or ""
    accepted = accepted_revision if accepted_revision is not None else state_revision(conn)
    if supersede:
        active_rows = conn.execute(
            "SELECT operation_id FROM playback_operations WHERE superseded_by IS NULL "
            "AND phase IN ('accepted', 'executing', 'preparing_queue', 'recovering', 'unknown')"
        ).fetchall()
        for row in active_rows:
            conn.execute(
                "UPDATE playback_operations SET superseded_by = ?, updated_at = ? "
                "WHERE operation_id = ?",
                (op_id, stamp, str(row["operation_id"])),
            )
    conn.execute(
        "INSERT INTO playback_operations("
        "operation_id, idempotency_key, station_id, kind, phase, desired, playlist_id, "
        "playlist_mode, restart, started_from_stopped, accepted_revision, "
        "required_applied_revision, created_at, updated_at"
        ") VALUES(?, ?, ?, ?, 'accepted', ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            op_id,
            key,
            station_id or db.get_setting(conn, "station_id", "") or None,
            kind,
            desired,
            playlist_id,
            playlist_mode,
            1 if restart else 0,
            1 if started_from_stopped else 0,
            accepted,
            required_applied_revision,
            stamp,
            stamp,
        ),
    )
    if bump_revision:
        bump_state_revision(conn)
    row = get_operation(conn, op_id)
    assert row is not None
    return row, True


def update_operation(
    conn: sqlite3.Connection,
    operation_id: str | None,
    now: datetime,
    *,
    phase: str | None = None,
    outcome: str | None = None,
    required_applied_revision: int | None = None,
    result_revision: int | None = None,
    error: dict | None = None,
    superseded_by: str | None = None,
    bump_revision: bool = True,
    allow_superseded: bool = False,
) -> sqlite3.Row | None:
    if not operation_id:
        return None
    row = get_operation(conn, operation_id)
    if row is None:
        return None
    if phase is not None and phase not in PHASES:
        raise ValueError(f"invalid operation phase: {phase}")
    current_phase = str(row["phase"])
    is_terminal = current_phase in TERMINAL_PHASES
    if is_terminal and phase is not None and phase != current_phase:
        # A terminal result is immutable; only a duplicate read/reconcile sees it.
        return row
    if row["superseded_by"] and not allow_superseded:
        if phase in ("confirmed", "failed", "preparing_queue", "recovering") and phase != current_phase:
            return row
    stamp = to_iso(now) or ""
    updates: dict[str, object] = {"updated_at": stamp}
    phase_changed = phase is not None and phase != current_phase
    if phase is not None:
        updates["phase"] = phase
    if outcome is not None:
        updates["outcome"] = outcome
    if required_applied_revision is not None:
        updates["required_applied_revision"] = required_applied_revision
    if result_revision is not None:
        updates["result_revision"] = result_revision
    if superseded_by is not None:
        updates["superseded_by"] = superseded_by
    if phase in TERMINAL_PHASES:
        updates["completed_at"] = stamp
    if error is not None:
        updates["error_code"] = str(error.get("code") or "engine_error")[:80]
        updates["error_message"] = safe_message(
            str(error.get("code") or ""),
            str(error.get("message") or ""),
        )
        updates["error_retryable"] = 1 if error.get("retryable") else 0
        updates["error_id"] = _diagnostic_id(error.get("error_id"))
        updates["error_correlation_id"] = _diagnostic_id(
            error.get("correlation_id")
        )
    elif phase == "confirmed":
        updates["error_code"] = None
        updates["error_message"] = None
        updates["error_retryable"] = 0
        updates["error_id"] = None
        updates["error_correlation_id"] = None
    if not updates:
        return row
    columns = ", ".join(f"{key} = ?" for key in updates)
    conn.execute(
        f"UPDATE playback_operations SET {columns} WHERE operation_id = ?",
        (*updates.values(), operation_id),
    )
    if phase_changed and bump_revision:
        bump_state_revision(conn)
    return get_operation(conn, operation_id)


def fail_operation(
    conn: sqlite3.Connection,
    operation_id: str | None,
    now: datetime,
    *,
    code: str,
    message: str | None = None,
    retryable: bool = True,
    error_id: object = None,
    correlation_id: object = None,
    outcome: str | None = None,
    bump_revision: bool = True,
) -> sqlite3.Row | None:
    return update_operation(
        conn,
        operation_id,
        now,
        phase="failed",
        outcome=outcome,
        error={
            "code": code,
            "message": safe_message(code, message),
            "retryable": retryable,
            "error_id": error_id,
            "correlation_id": correlation_id,
        },
        bump_revision=bump_revision,
    )


def _error_owner_clearable(
    conn: sqlite3.Connection, owner: str, operation_id: str | None
) -> bool:
    if not owner:
        return True
    if operation_id and owner == operation_id:
        return True
    row = get_operation(conn, owner)
    if row is None:
        return True
    if row["superseded_by"]:
        return True
    return str(row["phase"]) in TERMINAL_PHASES


def clear_errors_for_operation(
    conn: sqlite3.Connection, operation_id: str | None
) -> None:
    """Clear engine error fields tied to this/older operations, not unrelated ones."""

    error_owner = db.get_setting(conn, "_engine_last_error_operation_id") or ""
    if _error_owner_clearable(conn, error_owner, operation_id):
        db.set_setting(conn, "engine_last_error", "")
        db.delete_setting(conn, "_engine_last_error_id")
        db.delete_setting(conn, "_engine_last_error_correlation_id")
        db.delete_setting(conn, "_engine_last_error_operation_id")
    sync_owner = db.get_setting(conn, "_engine_sync_error_operation_id") or ""
    if _error_owner_clearable(conn, sync_owner, operation_id):
        db.delete_setting(conn, "_engine_sync_error")
        db.delete_setting(conn, "_engine_sync_error_operation_id")


def reconcile_operation(
    conn: sqlite3.Connection,
    now: datetime,
    *,
    status: dict,
    has_current: bool,
    effective_playlist_id: str | None,
    pending_source: dict | None,
    applied_revision: int | None,
    engine_socket_pending: bool,
    in_start_grace: bool,
    recovery_pending: bool,
    recovery_blocked: bool,
    failures: int,
    failure_limit: int,
    library_count: int,
    source_has_tracks: bool,
    bump_revision: bool = True,
) -> dict | None:
    """Advance the active operation from observable server facts.

    ``status`` is the computed station status payload (``desired``, ``state``,
    ``reason``). This never invents an outcome: confirmation requires a real
    on-air/current fact, stop confirmation requires stopped/off, and failure
    requires a proven terminal refusal rather than a transient cold-start.
    """

    row = conn.execute(
        "SELECT * FROM playback_operations WHERE superseded_by IS NULL "
        "AND phase IN ('accepted', 'executing', 'preparing_queue', 'recovering', 'unknown') "
        "ORDER BY updated_at DESC, rowid DESC LIMIT 1"
    ).fetchone()
    if row is None:
        return None
    op = serialize(row)
    assert op is not None
    op_id = op["operation_id"]
    phase = op["phase"]
    kind = op["kind"]
    desired = str(status.get("desired") or "")
    state = str(status.get("state") or "")
    reason = status.get("reason")
    accepted_revision = op.get("accepted_revision")
    required_revision = op.get("required_applied_revision")
    result_revision = state_revision(conn)

    def confirm(outcome: str, bump: bool = bump_revision) -> dict | None:
        updated = update_operation(
            conn,
            op_id,
            now,
            phase="confirmed",
            outcome=outcome,
            result_revision=result_revision,
            bump_revision=bump,
        )
        clear_errors_for_operation(conn, op_id)
        return serialize(updated)

    def fail(code: str, message: str | None = None, retryable: bool = True) -> dict | None:
        error_id = db.get_setting(conn, "_engine_last_error_id") or None
        correlation = (
            db.get_setting(conn, "_engine_last_error_correlation_id") or None
        )
        updated = fail_operation(
            conn,
            op_id,
            now,
            code=code,
            message=message,
            retryable=retryable,
            error_id=error_id,
            correlation_id=correlation,
            outcome="failed",
            bump_revision=bump_revision,
        )
        return serialize(updated)

    def move(next_phase: str) -> dict | None:
        if next_phase == phase:
            return op
        updated = update_operation(
            conn,
            op_id,
            now,
            phase=next_phase,
            bump_revision=bump_revision,
        )
        return serialize(updated)

    if kind == "stop":
        if desired == "stopped" and state == "off":
            return confirm("stopped")
        if state == "error" and (recovery_blocked or failures >= failure_limit):
            return fail("engine_stop_failed", retryable=True)
        if phase in ("accepted", "executing"):
            return move("executing")
        return op

    if desired != "playing":
        # A non-stop operation was superseded/rolled back before playing began.
        if phase in ("accepted", "executing"):
            return move("recovering")
        return op

    is_playlist_target = kind in ("playlist_play", "playlist_restart")
    target_playlist = op.get("playlist_id")
    playlist_mode = op.get("playlist_mode")
    target_matches = bool(
        not is_playlist_target
        or not target_playlist
        or effective_playlist_id == target_playlist
    )
    pending_matches = bool(
        pending_source
        and target_playlist
        and str(pending_source.get("playlist_id") or "") == target_playlist
        and (
            not pending_source.get("operation_id")
            or pending_source.get("operation_id") == op_id
        )
    )
    ack_confirms = bool(
        required_revision is None
        or (applied_revision is not None and applied_revision >= required_revision)
    )

    if kind == "playlist_play" and playlist_mode == "next":
        if pending_matches and ack_confirms:
            return confirm("pending_source_applied")
        if (
            target_matches
            and state == "on_air"
            and has_current
            and ack_confirms
        ):
            return confirm("on_air")
    elif is_playlist_target and playlist_mode != "next":
        if state == "on_air" and has_current and target_matches and ack_confirms:
            return confirm("on_air")
    elif kind in ("start", "retry", "restart", "recover"):
        if state == "on_air" and has_current:
            return confirm("on_air")

    # Honest empty-source terminal outcome: confirmed but never a fake on_air.
    if (
        state == "no_music"
        and reason in (
            "library_empty",
            "playlist_empty",
            "playlist_exhausted",
            "no_source",
        )
        and target_matches
    ):
        if kind == "playlist_play" and playlist_mode == "next":
            if pending_matches and ack_confirms:
                return confirm("no_music_pending_source")
        else:
            return confirm("no_music")

    # Proven terminal refusal after grace/retries/recovery exhaustion.
    if state == "error":
        if reason == "engine_sync_failed" and not in_start_grace:
            if recovery_blocked or failures >= failure_limit:
                return fail("engine_sync_failed", retryable=True)
            if recovery_pending:
                return move("recovering")
            if engine_socket_pending:
                return move("preparing_queue")
            # The scheduler has a bounded reconciliation/restart path; keep the
            # operation non-terminal while recovery is still possible.
            return move("recovering")
        if reason == "engine_unavailable":
            if recovery_blocked or failures >= failure_limit:
                message = db.get_setting(conn, "engine_last_error") or None
                return fail("engine_unavailable", message=message, retryable=True)
            if recovery_pending:
                return move("recovering")
        if reason == "playback_stalled":
            if recovery_blocked or failures >= failure_limit:
                return fail("playback_stalled", retryable=True)
            return move("recovering")
        if recovery_blocked or failures >= failure_limit:
            code = "engine_unavailable"
            message = db.get_setting(conn, "engine_last_error") or None
            return fail(code, message=message, retryable=True)

    if state in ("starting", "reconnecting"):
        if recovery_pending:
            return move("recovering")
        if engine_socket_pending or in_start_grace:
            return move("preparing_queue")
        if phase in ("accepted", "executing"):
            return move("preparing_queue")
        return op
    if state == "no_music" and reason == "engine_starting":
        if recovery_pending:
            return move("recovering")
        return move("preparing_queue")
    if state == "no_music" and not source_has_tracks and library_count == 0:
        return confirm("no_music")

    if engine_socket_pending or in_start_grace:
        if phase != "preparing_queue":
            return move("preparing_queue")
        return op

    if recovery_pending and not recovery_blocked:
        return move("recovering")

    if recovery_blocked or failures >= failure_limit:
        code = str(reason or "engine_unavailable")
        message = db.get_setting(conn, "engine_last_error") or None
        return fail(code, message=message, retryable=True)

    if phase in ("accepted", "executing"):
        return move("preparing_queue")
    if phase == "preparing_queue" and not engine_socket_pending and not in_start_grace:
        # No socket/grace evidence and no on-air fact yet: continue waiting for
        # scheduler/next snapshot rather than declaring a false success/failure.
        if db.get_setting(conn, "_engine_sync_error") and not recovery_pending:
            return move("recovering")
    return op
