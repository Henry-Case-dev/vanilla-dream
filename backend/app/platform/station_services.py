"""Owner-only technical station service actions.

These actions are deliberately separate from the product broadcast API
(``/api/admin/stations/{slug}/start|stop``): only the global platform owner,
freshly verified from the database, may start/stop/restart station services,
enter durable maintenance mode, or request platform-wide recovery.
"""

from __future__ import annotations

import asyncio
import logging
import re
import secrets
import sqlite3

from app.util import ApiError, to_iso

from . import db, operations
from .lifecycle import station_lifecycle_lock
from .registry import get_station_by_id, new_correlation_id, station_payload
from .runtime import RuntimeCommandError, make_runner, make_service_inspector

LOGGER = logging.getLogger("vdradio.platform.services")
STATION_ID_RE = re.compile(r"^st_[a-f0-9]+$")
SERVICE_ACTIONS = ("start", "stop", "restart")


class ServiceCommandError(RuntimeError):
    def __init__(self, code: str, correlation_id: str | None = None) -> None:
        super().__init__(code)
        self.code = code
        self.correlation_id = correlation_id


def require_current_owner(conn: sqlite3.Connection, account_id: str) -> dict:
    row = conn.execute(
        "SELECT id, username, role, can_create, revoked_at FROM accounts WHERE id = ?",
        (account_id,),
    ).fetchone()
    if row is None or row["revoked_at"] or row["role"] != "owner":
        raise ApiError(
            403,
            "forbidden",
            "Действие доступно только владельцу платформы.",
        )
    return {
        "id": row["id"],
        "username": row["username"],
        "role": row["role"],
        "can_create": bool(row["can_create"]),
    }


def require_fresh_station(conn: sqlite3.Connection, station_id: str):
    if not isinstance(station_id, str) or not STATION_ID_RE.fullmatch(station_id):
        raise ApiError(404, "station_not_found", "Станция не найдена.")
    row = get_station_by_id(
        conn, station_id, include_deleting=True, include_pending=True
    )
    if row is None:
        raise ApiError(404, "station_not_found", "Станция не найдена.")
    if int(row["deleting"] or 0) or str(row["provision_state"] or "") != "ready":
        raise ApiError(
            409,
            "station_unavailable",
            "Станция удаляется или ещё не готова к управлению службами.",
            extra={
                "station_id": station_id,
                "provision_state": row["provision_state"],
                "deleting": bool(row["deleting"]),
            },
        )
    return row


def _run_command(runner, action: str, station_id: str) -> dict:
    try:
        result = runner(action, station_id)
    except RuntimeCommandError as exc:
        raise ServiceCommandError(exc.code, exc.correlation_id) from None
    except ApiError as exc:
        raise ServiceCommandError(exc.code, None) from None
    except Exception as exc:  # noqa: BLE001 - injected/local runner failure is sanitized
        raise ServiceCommandError(type(exc).__name__, None) from None
    if isinstance(result, dict) and result.get("ok") is False:
        raise ServiceCommandError(
            str(result.get("code") or "service_command_failed"),
            result.get("correlation_id"),
        )
    return result if isinstance(result, dict) else {"ok": True}


def _services_status(settings, app, row) -> dict:
    inspector = make_service_inspector(
        settings, getattr(app.state, "service_inspector", None)
    )
    backend_unit = f"vanilla-dream-radio-station@{row['id']}.service"
    engine_unit = f"vanilla-dream-radio-liquidsoap@{row['id']}.service"

    def status(unit: str) -> str:
        try:
            if hasattr(inspector, "unit_active"):
                value = inspector.unit_active(unit)
            else:
                value = inspector(unit)
        except Exception:  # noqa: BLE001
            return "unknown"
        value = str(value or "").strip().lower()
        if value in {"active", "activating", "deactivating", "inactive", "failed", "unknown"}:
            return value
        return "unknown"

    return {
        "backend": {"unit": backend_unit, "status": status(backend_unit)},
        "engine": {"unit": engine_unit, "status": status(engine_unit)},
    }


def _result_payload(settings, app, conn, *, operation_id, correlation_id, action, row) -> dict:
    maintenance = operations.station_maintenance_fields(row)
    payload = station_payload(settings, row, conn=conn)
    return {
        "ok": True,
        "operation_id": operation_id,
        "correlation_id": correlation_id,
        "action": action,
        "station_id": row["id"],
        "maintenance": maintenance["maintenance"],
        "maintenance_state": maintenance["maintenance_state"],
        "maintenance_since": maintenance["maintenance_since"],
        "station": payload,
        "services": _services_status(settings, app, row),
        "runtime": {
            "desired_state": row["desired_state"],
            "observed_state": row["observed_state"],
            "last_error": row["last_lifecycle_error"],
        },
    }


async def run_station_service_action(
    app,
    session: dict,
    conn: sqlite3.Connection,
    clock,
    station_id: str,
    action: str,
) -> dict:
    if action not in SERVICE_ACTIONS:
        raise ApiError(
            422,
            "invalid_action",
            "Допустимые действия со службами станции: start, stop, restart.",
        )
    settings = app.state.settings
    account_id = str(session.get("account_id") or "")
    runner = make_runner(settings, getattr(app.state, "runtime_runner", None))
    lock = station_lifecycle_lock(app, station_id)
    async with lock:
        # Re-verify owner and target station immediately before any side effect.
        require_current_owner(conn, account_id)
        row = require_fresh_station(conn, station_id)
        now = clock.now()
        now_text = to_iso(now) or ""
        correlation_id = new_correlation_id()
        operation = await asyncio.to_thread(
            operations.create_operation,
            conn,
            clock,
            scope="station",
            action=action,
            station_id=station_id,
            affected_stations=[
                {
                    "id": row["id"],
                    "slug": row["slug"],
                    "name": row["name"],
                    "desired_state": row["desired_state"],
                    "maintenance": bool(row["maintenance"]),
                }
            ],
            actor_id=account_id,
            status="running",
            current_step=f"{action}_station_services",
        )
        operation_id = operation["id"]
        await asyncio.to_thread(
            operations.update_operation,
            conn,
            clock,
            operation_id,
            started_at=now_text,
        )
        maintenance_before = operations.station_maintenance_fields(row)
        desired_before = str(row["desired_state"] or "stopped")
        prior_since = maintenance_before["maintenance_since"]
        prior_reason = maintenance_before["maintenance_reason"]
        failed: ServiceCommandError | None = None
        try:
            if action == "stop":
                # Durable maintenance starts before any service action. The
                # desired-state intent is preserved unchanged.
                with db.transaction(conn):
                    conn.execute(
                        "UPDATE stations SET maintenance = 1, "
                        "maintenance_since = COALESCE(maintenance_since, ?), "
                        "maintenance_reason = ?, updated_at = ?, revision = revision + 1 "
                        "WHERE id = ?",
                        (now_text, "owner_service_stop", now_text, station_id),
                    )
                commands = [("stop_engine", station_id), ("stop_backend", station_id)]
                last_failure = None
                for cmd_action, target in commands:
                    require_current_owner(conn, account_id)
                    require_fresh_station(conn, station_id)
                    try:
                        await asyncio.to_thread(_run_command, runner, cmd_action, target)
                    except ServiceCommandError as exc:
                        last_failure = exc
                if last_failure is not None:
                    failed = last_failure
            else:
                # start/restart are the explicit owner exit from maintenance.
                if maintenance_before["maintenance"]:
                    with db.transaction(conn):
                        conn.execute(
                            "UPDATE stations SET maintenance = 0, maintenance_since = NULL, "
                            "maintenance_reason = NULL, updated_at = ?, revision = revision + 1 "
                            "WHERE id = ?",
                            (now_text, station_id),
                        )
                if action == "start":
                    lifecycle_action = "start" if desired_before == "playing" else "start_backend"
                else:
                    lifecycle_action = (
                        "restart" if desired_before == "playing" else "restart_backend"
                    )
                try:
                    await asyncio.to_thread(
                        _run_command, runner, lifecycle_action, station_id
                    )
                except ServiceCommandError as exc:
                    failed = exc
        except Exception as exc:  # noqa: BLE001 - sanitize unexpected failures
            failed = ServiceCommandError(type(exc).__name__, correlation_id)

        if failed is not None:
            error_id = "err_" + secrets.token_hex(4)
            # A failed explicit start/restart must not silently leave a
            # maintenance station exposed to automatic product starts.
            if action in ("start", "restart") and maintenance_before["maintenance"]:
                with db.transaction(conn):
                    conn.execute(
                        "UPDATE stations SET maintenance = 1, "
                        "maintenance_since = COALESCE(?, maintenance_since), "
                        "maintenance_reason = ?, last_lifecycle_error = ?, updated_at = ? "
                        "WHERE id = ?",
                        (
                            prior_since,
                            prior_reason or "owner_service_start_failed",
                            failed.code,
                            now_text,
                            station_id,
                        ),
                    )
            else:
                with db.transaction(conn):
                    conn.execute(
                        "UPDATE stations SET last_lifecycle_error = ?, updated_at = ? "
                        "WHERE id = ?",
                        (failed.code, now_text, station_id),
                    )
            await asyncio.to_thread(
                operations.update_operation,
                conn,
                clock,
                operation_id,
                status="failed",
                finished_at=now_text,
                current_step="failed",
                error_id=error_id,
                error=failed.code,
            )
            LOGGER.warning(
                "station service action failed station_id=%s action=%s operation_id=%s "
                "error_id=%s code=%s",
                station_id,
                action,
                operation_id,
                error_id,
                failed.code[:80],
            )
            fresh = get_station_by_id(conn, station_id) or row
            maintenance = operations.station_maintenance_fields(fresh)
            raise ApiError(
                502,
                "station_service_failed",
                "Не удалось выполнить действие со службами станции.",
                extra={
                    "action": action,
                    "station_id": station_id,
                    "operation_id": operation_id,
                    "correlation_id": failed.correlation_id or correlation_id,
                    "error_id": error_id,
                    "maintenance": maintenance["maintenance"],
                    "maintenance_state": maintenance["maintenance_state"],
                },
            ) from None

        if action == "stop":
            with db.transaction(conn):
                conn.execute(
                    "UPDATE stations SET observed_state = 'stopped', "
                    "last_lifecycle_error = NULL, updated_at = ?, revision = revision + 1 "
                    "WHERE id = ?",
                    (now_text, station_id),
                )
        else:
            observed = "running" if desired_before == "playing" else "stopped"
            with db.transaction(conn):
                conn.execute(
                    "UPDATE stations SET observed_state = ?, "
                    "last_lifecycle_error = NULL, updated_at = ?, revision = revision + 1 "
                    "WHERE id = ?",
                    (observed, now_text, station_id),
                )
        await asyncio.to_thread(
            operations.update_operation,
            conn,
            clock,
            operation_id,
            status="completed",
            finished_at=now_text,
            current_step="completed",
        )
        fresh = get_station_by_id(conn, station_id) or row
        result_stations = [
            {
                "id": fresh["id"],
                "slug": fresh["slug"],
                "name": fresh["name"],
                "desired_state": fresh["desired_state"],
                "maintenance": bool(fresh["maintenance"]),
                "status": "completed",
            }
        ]
        await asyncio.to_thread(
            operations.update_operation,
            conn,
            clock,
            operation_id,
            result_stations=result_stations,
        )
        return _result_payload(
            settings,
            app,
            conn,
            operation_id=operation_id,
            correlation_id=correlation_id,
            action=action,
            row=fresh,
        )
