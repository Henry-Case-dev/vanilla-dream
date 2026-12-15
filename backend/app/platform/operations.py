"""Durable platform operation records and recovery status reconciliation.

Global radio recovery runs in a fixed root systemd oneshot so it survives the
gateway and provisioning-worker restart it performs. The gateway records the
operation in the platform DB before queuing the oneshot; the oneshot writes
atomic JSON status files under ``<platform-db-dir>/operations`` which the
gateway reconciles into the DB row on startup and on every read. The root
executor never writes SQLite, so database ownership/WAL sidecars stay owned by
the gateway service user.
"""

from __future__ import annotations

import json
import logging
import os
import re
import secrets
import stat
from datetime import datetime, timezone
from pathlib import Path

from app.util import parse_iso, to_iso

from . import db

LOGGER = logging.getLogger("vdradio.platform.operations")

OPERATION_ID_RE = re.compile(r"^op_[a-f0-9]{16}$")
MAX_STATUS_FILE_BYTES = 256 * 1024
# Grace before re-queuing an active recovery operation whose status file has
# not appeared yet. A repeated dispatch uses the same operation id/unit, so it
# remains idempotent and cannot start a second parallel recovery.
RECONCILE_GRACE_SECONDS = 30.0
MAX_DISPATCH_ATTEMPTS = 3
DISPATCH_EXHAUSTED_CODE = "platform_recovery_dispatch_exhausted"
# A running/queued status file whose heartbeat is older than this is treated as
# an abandoned oneshot. The systemd unit has TimeoutStartSec=240 (killed before
# this threshold), so failing the operation here cannot overlap a new oneshot.
STALE_STATUS_TIMEOUT_SECONDS = 300.0
STALE_STATUS_TIMEOUT_ENV = "VD_PLATFORM_OPERATION_STALE_TIMEOUT"
STALE_STATUS_CODE = "platform_recovery_status_timeout"


def new_operation_id() -> str:
    return "op_" + secrets.token_hex(8)


def valid_operation_id(value: object) -> bool:
    return isinstance(value, str) and bool(OPERATION_ID_RE.fullmatch(value))


def status_dir(settings) -> Path:
    override = str(getattr(settings, "operations_dir", "") or "").strip()
    if override:
        return Path(override)
    return Path(settings.db_path).parent / "operations"


def _status_path(settings, operation_id: str) -> Path | None:
    if not valid_operation_id(operation_id):
        return None
    return status_dir(settings) / f"{operation_id}.json"


def _read_status_file_snapshot(
    settings, operation_id: str
) -> tuple[dict | None, datetime | None]:
    path = _status_path(settings, operation_id)
    if path is None:
        return None, None
    try:
        st = os.lstat(path)
    except OSError:
        return None, None
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
        return None, None
    if st.st_size > MAX_STATUS_FILE_BYTES:
        return None, None
    mtime = datetime.fromtimestamp(st.st_mtime, tz=timezone.utc)
    try:
        raw = path.read_bytes()
    except OSError:
        return None, None
    try:
        data = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return None, None
    return (data if isinstance(data, dict) else None), mtime


def read_status_file(settings, operation_id: str) -> dict | None:
    data, _mtime = _read_status_file_snapshot(settings, operation_id)
    return data


def _safe_text(value: object, limit: int = 300) -> str | None:
    if value is None:
        return None
    text = str(value)
    text = "".join(ch if (ch in "\t" or ord(ch) >= 0x20) and ch != "\x7f" else " " for ch in text)
    text = " ".join(text.split())[:limit]
    return text or None


def _json_list(value) -> list:
    if isinstance(value, list):
        return value
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
        except (TypeError, ValueError):
            return []
        return parsed if isinstance(parsed, list) else []
    return []


def _encode_list(value) -> str:
    try:
        return json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    except (TypeError, ValueError):
        return "[]"


def create_operation(
    conn,
    clock,
    *,
    scope: str,
    action: str | None = None,
    station_id: str | None = None,
    affected_stations: list[dict] | None = None,
    actor_id: str | None = None,
    status: str = "queued",
    current_step: str | None = None,
    operation_id: str | None = None,
) -> dict:
    now_text = to_iso(clock.now()) or ""
    op_id = operation_id or new_operation_id()
    affected = list(affected_stations or [])
    with db.transaction(conn):
        conn.execute(
            "INSERT INTO platform_operations(id, scope, action, station_id, status, "
            "started_at, finished_at, current_step, error_id, error, affected_stations, "
            "result_stations, created_by, created_at, updated_at) "
            "VALUES(?, ?, ?, ?, ?, NULL, NULL, ?, NULL, NULL, ?, NULL, ?, ?, ?)",
            (
                op_id,
                scope,
                action,
                station_id,
                status,
                current_step,
                _encode_list(affected),
                actor_id,
                now_text,
                now_text,
            ),
        )
    return {
        "id": op_id,
        "scope": scope,
        "action": action,
        "station_id": station_id,
        "status": status,
        "started_at": None,
        "finished_at": None,
        "current_step": current_step,
        "error_id": None,
        "error": None,
        "affected_stations": affected,
        "result_stations": None,
        "created_by": actor_id,
        "created_at": now_text,
        "updated_at": now_text,
    }


def update_operation(conn, clock, operation_id: str, **fields) -> None:
    allowed = {
        "status",
        "started_at",
        "finished_at",
        "current_step",
        "error_id",
        "error",
        "affected_stations",
        "result_stations",
    }
    updates = {}
    for key, value in fields.items():
        if key not in allowed:
            continue
        if key in ("affected_stations", "result_stations"):
            updates[key] = _encode_list(value or [])
        elif key == "error":
            updates[key] = _safe_text(value, 500)
        elif key == "error_id":
            updates[key] = _safe_text(value, 80)
        elif key == "current_step":
            updates[key] = _safe_text(value, 120)
        else:
            updates[key] = value
    if not updates:
        return
    updates["updated_at"] = to_iso(clock.now()) or ""
    assignments = ", ".join(f"{key} = ?" for key in updates)
    with db.transaction(conn):
        conn.execute(
            f"UPDATE platform_operations SET {assignments} WHERE id = ?",
            (*updates.values(), operation_id),
        )


def _reload_operation(conn, operation_id: str) -> dict:
    fresh = conn.execute(
        "SELECT * FROM platform_operations WHERE id = ?", (operation_id,)
    ).fetchone()
    return dict(fresh) if fresh is not None else {}


def _reconcile_grace_seconds(settings) -> float:
    raw = getattr(settings, "operations_reconcile_grace_seconds", None)
    if raw is None:
        return RECONCILE_GRACE_SECONDS
    try:
        return max(0.0, float(raw))
    except (TypeError, ValueError):
        return RECONCILE_GRACE_SECONDS


def _max_dispatch_attempts(settings) -> int:
    raw = getattr(settings, "operations_max_dispatch_attempts", None)
    if raw is None:
        return MAX_DISPATCH_ATTEMPTS
    try:
        return max(1, int(raw))
    except (TypeError, ValueError):
        return MAX_DISPATCH_ATTEMPTS


def _operation_stale(settings, row: dict, now) -> bool:
    # An operation that was never claimed for dispatch has no oneshot in
    # flight; it is safe to enqueue immediately after the insert/dispatch crash
    # window (the atomic claim still prevents races with a pending background
    # task). Once a dispatch was claimed, wait the full grace interval so an
    # active oneshot has time to write its status file.
    if int(row.get("dispatch_attempts") or 0) <= 0:
        return True
    reference = parse_iso(row.get("last_dispatch_at"))
    if reference is None:
        return True
    return (now - reference).total_seconds() >= _reconcile_grace_seconds(settings)


def _stale_status_timeout_seconds(settings) -> float:
    for raw in (
        getattr(settings, "operations_stale_status_timeout_seconds", None),
        os.environ.get(STALE_STATUS_TIMEOUT_ENV),
    ):
        if raw is None:
            continue
        try:
            return max(0.0, float(raw))
        except (TypeError, ValueError):
            continue
    return STALE_STATUS_TIMEOUT_SECONDS


def _status_progress_at(
    file_data: dict, mtime: datetime | None
) -> datetime | None:
    stamps = []
    for key in ("heartbeat_at", "updated_at"):
        parsed = parse_iso(file_data.get(key))
        if parsed is not None:
            stamps.append(parsed)
    if stamps:
        return max(stamps)
    return mtime


def _is_global_recovery(row: dict) -> bool:
    return str(row.get("scope") or "") == "all_radio" and str(
        row.get("action") or ""
    ) == "restart"


def _status_file_stale(
    settings,
    file_data: dict,
    mtime: datetime | None,
    now: datetime,
) -> bool:
    progress = _status_progress_at(file_data, mtime)
    if progress is None:
        return True
    return (now - progress).total_seconds() > _stale_status_timeout_seconds(settings)


def _resolve_runner(settings, runner):
    if runner is not None:
        return runner
    from .runtime import make_runner

    return make_runner(settings, getattr(settings, "runtime_runner", None))


def _reconcile_missing_status(
    conn, settings, clock, row: dict, *, runner=None, allow_dispatch: bool = True
) -> dict:
    operation_id = str(row.get("id") or "")
    status = str(row.get("status") or "queued")
    if status not in ("queued", "running"):
        return row
    # Only durable global recovery operations are executed by the root oneshot
    # and therefore can be safely re-queued by the gateway. Station service
    # operations are synchronous and have no status file.
    if not _is_global_recovery(row):
        return row
    if not allow_dispatch:
        return row
    now = clock.now()
    if not _operation_stale(settings, row, now):
        return row
    return dispatch_operation(
        conn,
        settings,
        clock,
        operation_id,
        runner=runner,
        require_stale=True,
    )


def dispatch_operation(
    conn,
    settings,
    clock,
    operation_id: str,
    *,
    runner=None,
    require_stale: bool = False,
    initial_only: bool = False,
) -> dict:
    """Idempotently claim and queue the fixed recovery oneshot.

    The claim (attempt increment + last_dispatch_at) is committed before the
    worker/systemctl call, so concurrent readers/background tasks cannot queue
    two dispatches for the same attempt and a crash window is durable.
    """

    now = clock.now()
    now_text = to_iso(now) or ""
    row = _reload_operation(conn, operation_id)
    if not row or str(row.get("status") or "") not in ("queued", "running"):
        return row
    attempts_now = int(row.get("dispatch_attempts") or 0)
    if initial_only and attempts_now > 0:
        return row
    if require_stale and not _operation_stale(settings, row, now):
        return row

    max_attempts = _max_dispatch_attempts(settings)
    abandon = False
    with db.transaction(conn):
        fresh = _reload_operation(conn, operation_id)
        if not fresh or str(fresh.get("status") or "") not in ("queued", "running"):
            return fresh
        fresh_attempts = int(fresh.get("dispatch_attempts") or 0)
        if initial_only and fresh_attempts > 0:
            return fresh
        if require_stale and not _operation_stale(settings, fresh, now):
            return fresh
        if fresh_attempts >= max_attempts:
            abandon = True
        else:
            cursor = conn.execute(
                "UPDATE platform_operations SET dispatch_attempts = ?, "
                "last_dispatch_at = ?, updated_at = ? "
                "WHERE id = ? AND status IN ('queued', 'running') "
                "AND dispatch_attempts = ?",
                (
                    fresh_attempts + 1,
                    now_text,
                    now_text,
                    operation_id,
                    fresh_attempts,
                ),
            )
            if cursor.rowcount != 1:
                return _reload_operation(conn, operation_id)
    if abandon:
        mark_operation_failed(
            conn, clock, operation_id, code=DISPATCH_EXHAUSTED_CODE
        )
        return _reload_operation(conn, operation_id)

    resolved_runner = _resolve_runner(settings, runner)
    try:
        request_global_restart(settings, resolved_runner, operation_id)
    except Exception as exc:  # noqa: BLE001 - sanitize diagnostics into DB row
        code = getattr(exc, "code", None) or type(exc).__name__
        LOGGER.warning(
            "platform recovery queue failed operation_id=%s code=%s",
            operation_id,
            str(code)[:80],
        )
        mark_operation_failed(conn, clock, operation_id, code=str(code))
    return _reload_operation(conn, operation_id)


def reconcile_operation(
    conn,
    settings,
    clock,
    row,
    *,
    runner=None,
    allow_dispatch: bool = True,
) -> dict:
    row = dict(row)
    operation_id = str(row.get("id") or "")
    file_data, file_mtime = _read_status_file_snapshot(settings, operation_id)
    if file_data is None or str(file_data.get("operation_id") or "") != operation_id:
        file_data = None
        file_mtime = None
    status_rank = {"queued": 0, "running": 1, "completed": 2, "failed": 2}
    if file_data is not None:
        file_status = str(file_data.get("status") or "").strip().lower()
        if file_status in status_rank:
            current_status = str(row.get("status") or "queued")
            # A terminal DB state is final; otherwise accept an honest newer
            # executor status. Never downgrade completed/failed to queued.
            if status_rank[current_status] >= 2:
                return row
            if (
                file_status in ("queued", "running")
                and _is_global_recovery(row)
                and _status_file_stale(
                    settings, file_data, file_mtime, clock.now()
                )
            ):
                # The oneshot stopped updating its heartbeat after it had
                # already reported an active status (killed/OOM/systemd
                # timeout). Its unit has a shorter TimeoutStartSec, so it is
                # safe to fail the durable operation and unblock a new request
                # without starting a parallel recovery.
                mark_operation_failed(
                    conn,
                    clock,
                    operation_id,
                    code=STALE_STATUS_CODE,
                )
                fresh = _reload_operation(conn, operation_id)
                LOGGER.warning(
                    "platform recovery status became stale operation_id=%s error_id=%s",
                    operation_id,
                    fresh.get("error_id"),
                )
                return fresh
            if (
                file_status != current_status
                or file_data.get("finished_at")
                or file_data.get("current_step")
            ):
                updates = {
                    "status": file_status,
                    "started_at": row.get("started_at") or file_data.get("started_at"),
                    "finished_at": file_data.get("finished_at"),
                    "current_step": file_data.get("current_step"),
                    "error_id": file_data.get("error_id"),
                    "error": file_data.get("error"),
                }
                result_stations = file_data.get("stations")
                if isinstance(result_stations, list):
                    updates["result_stations"] = result_stations
                update_operation(conn, clock, operation_id, **updates)
                fresh = conn.execute(
                    "SELECT * FROM platform_operations WHERE id = ?", (operation_id,)
                ).fetchone()
                if fresh is not None:
                    row = dict(fresh)
            return row
    return _reconcile_missing_status(
        conn,
        settings,
        clock,
        row,
        runner=runner,
        allow_dispatch=allow_dispatch,
    )


def operation_payload(row: dict) -> dict:
    affected = _json_list(row.get("affected_stations"))
    stations = _json_list(row.get("result_stations"))
    if row.get("result_stations") is None:
        stations = affected
    return {
        "operation_id": row.get("id"),
        "scope": row.get("scope"),
        "action": row.get("action"),
        "station_id": row.get("station_id"),
        "status": row.get("status"),
        "started_at": row.get("started_at"),
        "finished_at": row.get("finished_at"),
        "current_step": row.get("current_step"),
        "error_id": row.get("error_id"),
        "error": row.get("error"),
        "stations": stations,
        "affected_stations": affected,
    }


def get_operation(conn, settings, clock, operation_id: str, *, runner=None) -> dict | None:
    row = conn.execute(
        "SELECT * FROM platform_operations WHERE id = ?", (operation_id,)
    ).fetchone()
    if row is None:
        return None
    row = reconcile_operation(conn, settings, clock, row, runner=runner)
    return operation_payload(row)


def latest_platform_operation(
    conn,
    settings,
    clock,
    *,
    scope: str = "all_radio",
    runner=None,
    allow_dispatch: bool = True,
) -> dict | None:
    row = conn.execute(
        "SELECT * FROM platform_operations WHERE scope = ? "
        "ORDER BY created_at DESC, id DESC LIMIT 1",
        (scope,),
    ).fetchone()
    if row is None:
        return None
    row = reconcile_operation(
        conn,
        settings,
        clock,
        row,
        runner=runner,
        allow_dispatch=allow_dispatch,
    )
    return operation_payload(row)


def active_platform_operation(
    conn,
    settings,
    clock,
    *,
    scope: str = "all_radio",
    runner=None,
    allow_dispatch: bool = True,
) -> dict | None:
    rows = conn.execute(
        "SELECT * FROM platform_operations WHERE scope = ? AND status IN ('queued', 'running') "
        "ORDER BY created_at DESC, id DESC",
        (scope,),
    ).fetchall()
    for raw in rows:
        row = reconcile_operation(
            conn,
            settings,
            clock,
            raw,
            runner=runner,
            allow_dispatch=allow_dispatch,
        )
        if row.get("status") in ("queued", "running"):
            return operation_payload(row)
    return None


def recover_active_operations(settings, clock, runner=None) -> int:
    """Reconcile interrupted/active operation rows at gateway startup."""

    conn = db.open_db(settings)
    try:
        rows = conn.execute(
            "SELECT * FROM platform_operations WHERE status IN ('queued', 'running')"
        ).fetchall()
        for row in rows:
            try:
                reconcile_operation(conn, settings, clock, row, runner=runner)
            except Exception:  # noqa: BLE001 - one row must not stop startup recovery
                LOGGER.warning(
                    "platform operation reconciliation failed operation_id=%s",
                    str(dict(row).get("id") or "")[:80],
                    exc_info=False,
                )
        return len(rows)
    finally:
        conn.close()


def mark_operation_failed(conn, clock, operation_id: str, *, code: str, error_id: str | None = None) -> None:
    safe_code = _safe_text(code, 120) or "platform_operation_failed"
    update_operation(
        conn,
        clock,
        operation_id,
        status="failed",
        finished_at=to_iso(clock.now()),
        current_step="failed",
        error_id=error_id or ("err_" + secrets.token_hex(4)),
        error=safe_code,
    )


def request_global_restart(settings, runner, operation_id: str, correlation_id: str | None = None) -> dict:
    """Queue the fixed root recovery oneshot through the narrow worker."""

    requester = getattr(runner, "request_platform_restart", None)
    if callable(requester):
        return requester(operation_id, correlation_id=correlation_id)
    # Injected test/local runners use the documented fixed action vocabulary.
    result = runner("platform_restart", operation_id)
    if isinstance(result, dict) and result.get("ok") is False:
        raise RuntimeError(str(result.get("code") or "platform_restart_failed"))
    return result if isinstance(result, dict) else {"ok": True}


def station_maintenance_fields(row) -> dict:
    keys = row.keys() if hasattr(row, "keys") else []
    active = bool(row["maintenance"]) if "maintenance" in keys else False
    since = row["maintenance_since"] if "maintenance_since" in keys else None
    reason = row["maintenance_reason"] if "maintenance_reason" in keys else None
    return {
        "maintenance": active,
        "maintenance_state": "maintenance" if active else "normal",
        "maintenance_since": since,
        "maintenance_reason": reason if active else None,
    }
