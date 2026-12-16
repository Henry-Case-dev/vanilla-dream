"""Station admin API plus ACL-checked catch-all proxy to station backends."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import sqlite3
import threading
from datetime import datetime

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse

from app.util import ApiError, Clock, to_iso

from . import db, operations, proxy, registry, station_services
from .lifecycle import station_lifecycle_lock
from .registry import (
    account_station_payloads,
    begin_station_create,
    check_acl,
    compensate_station_create,
    config_payload,
    delete_preview,
    delete_station,
    existing_combos,
    get_station_by_id,
    get_station_by_slug,
    has_station_access,
    new_error_id,
    publish_station_create,
    require_station_by_slug,
    runtime_effective_payload,
    station_payload,
    update_lifecycle_state,
    update_station_config,
)
from .runtime import make_runner, run_lifecycle
from .security import (
    CSRF_HEADER,
    csrf_token_for,
    get_clock,
    get_conn,
    require_account,
    require_csrf_account,
    require_owner,
    require_owner_read,
)
from .urls import request_base, safe_relative_rest

router = APIRouter(tags=["admin"])
LOGGER = logging.getLogger("vdradio.platform.admin")

BLOCKED_ADMIN_PREFIXES = (
    "settings/origins",
    "settings/origins/check",
    "settings/anu",
    "settings/anu/check",
    "settings/qrng",
)

_LOGO_LOCK = threading.Lock()
_LOGO_LOCKS: dict[tuple[str, str, str], threading.Lock] = {}


async def _json_body_optional(request: Request) -> dict:
    raw = await request.body()
    if not raw:
        return {}
    try:
        body = json.loads(raw)
    except Exception:  # noqa: BLE001
        raise ApiError(400, "invalid_body", "Некорректный запрос.") from None
    if not isinstance(body, dict):
        raise ApiError(400, "invalid_body", "Некорректный запрос.")
    return body


def _require_csrf_value(request: Request, session: dict, conn, clock) -> None:
    provided = request.headers.get(CSRF_HEADER) or request.headers.get("x-csrf-token") or ""
    expected = csrf_token_for(conn, session["token"], clock)
    if not provided or not hmac.compare_digest(provided, expected):
        raise ApiError(403, "csrf_failed", "Неверный или отсутствующий CSRF-токен.")


def _logo_lock(scope: str, account_id: str, key: str) -> threading.Lock:
    with _LOGO_LOCK:
        lock = _LOGO_LOCKS.get((scope, account_id, key))
        if lock is None:
            lock = threading.Lock()
            _LOGO_LOCKS[(scope, account_id, key)] = lock
        return lock


def _request_hash(body: dict) -> str:
    return hashlib.sha256(
        json.dumps(body, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode(
            "utf-8"
        )
    ).hexdigest()


def _logo_idempotent(
    request: Request,
    conn,
    clock: Clock,
    account_id: str,
    scope: str,
    body: dict,
    generate,
) -> dict:
    key = str(
        request.headers.get("Idempotency-Key")
        or request.headers.get("idempotency-key")
        or body.get("idempotency_key")
        or ""
    ).strip()[:200]
    now = clock.now()
    stamp = to_iso(now) or ""
    if not key:
        result = generate()
        return {"icon": result["icon"], "color": result["color"]}
    request_hash = _request_hash(body)

    def lookup():
        row = conn.execute(
            "SELECT * FROM idempotency_keys WHERE scope = ? AND idempotency_key = ? AND account_id = ?",
            (scope, key, account_id),
        ).fetchone()
        if row is None:
            return None
        if row["request_hash"] != request_hash:
            raise ApiError(
                409,
                "idempotency_conflict",
                "Повтор запроса с тем же ключом идемпотентности содержит другие данные.",
            )
        try:
            return json.loads(row["response_json"])
        except (TypeError, ValueError):
            return None

    existing = lookup()
    if existing is not None:
        return existing
    lock = _logo_lock(scope, account_id, key)
    with lock:
        existing = lookup()
        if existing is not None:
            return existing
        result = generate()
        response = {"icon": result["icon"], "color": result["color"]}
        from datetime import timedelta

        expires = to_iso(now + timedelta(hours=1)) or ""
        try:
            with db.transaction(conn):
                conn.execute(
                    "INSERT INTO idempotency_keys(scope, idempotency_key, account_id, request_hash, "
                    "status_code, response_json, created_at, expires_at) VALUES(?, ?, ?, ?, 200, ?, ?, ?) "
                    "ON CONFLICT(scope, idempotency_key, account_id) DO UPDATE SET "
                    "request_hash = excluded.request_hash, status_code = excluded.status_code, "
                    "response_json = excluded.response_json, expires_at = excluded.expires_at",
                    (scope, key, account_id, request_hash, json.dumps(response), stamp, expires),
                )
        except sqlite3.Error:
            pass
        return response


# ---------------------------------------------------------------------------
# Station list and creation
# ---------------------------------------------------------------------------


@router.get("/api/admin/stations")
async def list_stations(
    request: Request,
    session: dict = Depends(require_account),
    conn: sqlite3.Connection = Depends(get_conn),
):
    settings = request.app.state.settings
    account = session["account"]
    base = request_base(request, settings, conn)
    rows = registry.account_station_rows(conn, account)
    health = await asyncio.gather(
        *(proxy.fetch_station_health(request.app, row) for row in rows),
        return_exceptions=True,
    )
    stations = []
    for row, item in zip(rows, health):
        health_data = item if isinstance(item, dict) else None
        payload = station_payload(settings, row, base=base, include_runtime=True, conn=conn)
        payload.update(proxy.health_enrichment(row, health_data))
        stations.append(payload)
    is_owner = account["role"] == "owner"
    return {
        "stations": stations,
        "count": len(stations),
        "is_owner": is_owner,
        "can_create": bool(is_owner or account.get("can_create")),
        "can_delete": is_owner,
        "can_manage_platform": is_owner,
    }


class _CreateStageError(Exception):
    def __init__(
        self,
        code: str,
        message: str,
        *,
        status_code: int = 502,
        correlation_id: str | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code
        self.correlation_id = correlation_id


@router.post("/api/admin/stations", status_code=201)
async def create_station_endpoint(
    request: Request,
    session: dict = Depends(require_csrf_account),
    conn: sqlite3.Connection = Depends(get_conn),
    clock: Clock = Depends(get_clock),
):
    body = await _json_body_optional(request)
    idem = request.headers.get("Idempotency-Key") or request.headers.get("idempotency-key")
    idem_key = str(
        idem or body.get("idempotency_key") or ""
    ).strip()[:200] or None
    settings = request.app.state.settings
    account = session["account"]
    qrng = request.app.state.qrng
    ledger = request.app.state.disk_ledger
    runner = make_runner(settings, getattr(request.app.state, "runtime_runner", None))

    async def _wait_or_reject(row: dict) -> None:
        if row["provision_state"] == "pending":
            event = registry._active_create_event(row["id"])
            if event is not None:
                await asyncio.to_thread(event.wait, 180.0)
                return
        compensation = await asyncio.to_thread(
            compensate_station_create,
            conn,
            settings,
            clock,
            runner,
            row["id"],
            error_code="station_create_retry",
            error_id=row.get("provision_error_id") or new_error_id(),
            actor_id=account["id"],
            ledger=ledger,
        )
        if not compensation.get("compensated"):
            raise registry._creation_failure_error(
                "station_create_failed",
                "Не удалось создать радио.",
                compensation,
                correlation_id=None,
            )

    try:
        await asyncio.to_thread(
            registry.recover_pending_creations, settings, clock, runner
        )
    except Exception:  # noqa: BLE001 - recovery is retried explicitly below
        pass
    while True:
        pending = await asyncio.to_thread(
            begin_station_create,
            conn,
            settings,
            clock,
            qrng,
            account,
            body,
            idempotency_key=idem_key,
            ledger=ledger,
        )
        if pending["kind"] == "replay":
            return JSONResponse(pending["payload"], status_code=pending["status"])
        if pending["kind"] == "existing_pending":
            await _wait_or_reject(pending["row"])
            continue

        station_id = pending["station_id"]
        correlation_id: str | None = registry.new_correlation_id()
        try:
            try:
                provision_result = await asyncio.to_thread(
                    registry.provision_station_create, settings, runner, pending
                )
                if provision_result.get("correlation_id"):
                    correlation_id = provision_result["correlation_id"]
            except OSError as exc:
                raise _CreateStageError(
                    "station_create_failed",
                    "Не удалось подготовить каталоги станции.",
                    status_code=500,
                ) from exc
            except Exception as exc:  # noqa: BLE001
                raise _CreateStageError(
                    "station_provision_failed",
                    "Не удалось подготовить службы станции.",
                    correlation_id=getattr(exc, "correlation_id", None),
                ) from exc

            try:
                result = await asyncio.to_thread(
                    run_lifecycle, runner, station_id, "start_backend"
                )
                if isinstance(result, dict) and result.get("ok") is False:
                    raise RuntimeError("start_backend failed")
                if isinstance(result, dict) and result.get("correlation_id"):
                    correlation_id = str(result["correlation_id"]) or correlation_id
            except Exception as exc:  # noqa: BLE001
                extra = getattr(exc, "extra", None)
                if isinstance(extra, dict) and extra.get("correlation_id"):
                    correlation_id = str(extra["correlation_id"]) or correlation_id
                raise _CreateStageError(
                    "station_start_failed",
                    "Не удалось запустить службу станции.",
                    correlation_id=correlation_id,
                ) from exc

            station_row = dict(pending["row"])
            health = await proxy.wait_station_ready(
                request.app,
                station_row,
                timeout=settings.station_start_timeout,
                interval=settings.station_start_poll_interval,
            )
            if health is None:
                raise _CreateStageError(
                    "station_health_failed",
                    "Станция не ответила на проверку готовности.",
                    correlation_id=correlation_id,
                )

            effective_payload = await asyncio.to_thread(
                runtime_effective_payload,
                conn,
                settings,
                pending["row"],
                qrng,
            )
            effective_push = await proxy.push_effective_settings_with_retry(
                request.app,
                station_row,
                effective_payload,
                attempts=3,
                delay=0.1,
            )
            if not effective_push.get("applied"):
                raise _CreateStageError(
                    "station_effective_settings_failed",
                    "Не удалось применить настройки станции.",
                    correlation_id=correlation_id,
                )

            status, payload = await asyncio.to_thread(
                publish_station_create,
                conn,
                settings,
                clock,
                qrng,
                account["id"],
                pending,
                effective_push=effective_push,
                correlation_id=correlation_id,
            )
        except BaseException as exc:
            if isinstance(exc, ApiError) and exc.code == "insufficient_disk":
                registry._finish_active_create(station_id)
                raise
            stage_code = "station_create_failed"
            stage_message = "Не удалось создать радио."
            status_code = 502
            if isinstance(exc, _CreateStageError):
                stage_code = exc.code
                stage_message = exc.message
                status_code = exc.status_code
                correlation_id = exc.correlation_id or correlation_id
            elif isinstance(exc, ApiError) and exc.code in (
                "station_publication_conflict",
                "station_dir_exists",
            ):
                stage_code = exc.code
                stage_message = exc.message
            try:
                compensation = await asyncio.to_thread(
                    compensate_station_create,
                    conn,
                    settings,
                    clock,
                    runner,
                    station_id,
                    error_code=stage_code,
                    error_id=new_error_id(),
                    correlation_id=correlation_id,
                    actor_id=account["id"],
                    ledger=ledger,
                )
            except Exception:  # noqa: BLE001 - cleanup state stays repairable
                compensation = {"compensated": False, "deleted": False}
            registry._finish_active_create(station_id)
            raise registry._creation_failure_error(
                stage_code,
                stage_message,
                compensation,
                correlation_id=correlation_id,
                status_code=status_code,
            ) from exc
        else:
            if pending.get("ledger_owner"):
                try:
                    await asyncio.to_thread(
                        ledger.release_owner,
                        pending["ledger_owner"],
                        settings=settings,
                    )
                except Exception:  # noqa: BLE001 - startup cleanup removes orphan claims
                    pass
            registry._finish_active_create(station_id)
            return JSONResponse(payload, status_code=status)


@router.post("/api/admin/logo/random")
async def draft_logo_random(
    request: Request,
    session: dict = Depends(require_csrf_account),
    conn: sqlite3.Connection = Depends(get_conn),
    clock: Clock = Depends(get_clock),
):
    account = session["account"]
    if account["role"] != "owner" and not account.get("can_create"):
        raise ApiError(
            403,
            "create_forbidden",
            "У вас нет права создавать радиостанции.",
        )
    body = await _json_body_optional(request)
    qrng = request.app.state.qrng
    exclude = existing_combos(conn)

    def generate():
        return qrng.select_logo(station_row=None, conn=conn, exclude=exclude)

    result = await asyncio.to_thread(
        _logo_idempotent,
        request,
        conn,
        clock,
        account["id"],
        "logo_random:draft",
        body,
        generate,
    )
    return result


# ---------------------------------------------------------------------------
# Station-specific endpoints (must be registered before the catch-all)
# ---------------------------------------------------------------------------


def _station_and_acl(conn, session: dict, slug: str):
    row = require_station_by_slug(conn, slug)
    check_acl(conn, session["account"], row)
    return row


def _reject_maintenance_start(row) -> None:
    maintenance = operations.station_maintenance_fields(row)
    if maintenance["maintenance"]:
        raise ApiError(
            409,
            "maintenance_active",
            "Станция остановлена на техническое обслуживание. Запуск эфира временно недоступен.",
            extra={
                "station_id": row["id"],
                "maintenance": True,
                "maintenance_state": "maintenance",
            },
        )


def _is_product_start_path(normalized_rest: str) -> bool:
    """Return True for station/playlist product paths that start the air."""

    if normalized_rest in ("start", "station/start"):
        return True
    segments = normalized_rest.split("/")
    if (
        len(segments) == 3
        and segments[0] == "playlists"
        and segments[2] in ("play", "restart")
    ):
        return True
    return False


@router.get("/api/admin/stations/{slug}/config")
def get_station_config(
    slug: str,
    request: Request,
    session: dict = Depends(require_account),
    conn: sqlite3.Connection = Depends(get_conn),
):
    row = _station_and_acl(conn, session, slug)
    base = request_base(request, request.app.state.settings, conn)
    return config_payload(
        conn,
        request.app.state.settings,
        row,
        request.app.state.qrng,
        base=base,
    )


@router.put("/api/admin/stations/{slug}/config")
async def put_station_config(
    slug: str,
    request: Request,
    session: dict = Depends(require_csrf_account),
    conn: sqlite3.Connection = Depends(get_conn),
    clock: Clock = Depends(get_clock),
):
    row = require_station_by_slug(conn, slug)
    body = await _json_body_optional(request)
    settings = request.app.state.settings
    qrng = request.app.state.qrng
    result = await asyncio.to_thread(
        update_station_config,
        conn,
        settings,
        clock,
        qrng,
        session["account"],
        row,
        body,
    )
    updated = get_station_by_id(conn, row["id"])
    if updated is not None:
        effective_payload = runtime_effective_payload(conn, settings, updated, qrng)
        push = await proxy.push_effective_settings(request.app, updated, effective_payload)
        result["runtime_apply"] = push
    return result


@router.post("/api/admin/stations/{slug}/config/apply")
async def apply_station_config(
    slug: str,
    request: Request,
    session: dict = Depends(require_csrf_account),
    conn: sqlite3.Connection = Depends(get_conn),
    clock: Clock = Depends(get_clock),
):
    """Re-push saved effective settings to one station and finish a needed restart."""

    await _json_body_optional(request)
    row = require_station_by_slug(conn, slug)
    check_acl(conn, session["account"], row)
    account_id = str(session.get("account_id") or "")
    _require_fresh_station_access(conn, account_id, row["id"])
    settings = request.app.state.settings
    qrng = request.app.state.qrng
    runner = make_runner(settings, getattr(request.app.state, "runtime_runner", None))
    request.state.platform_account = session
    fresh = get_station_by_id(conn, row["id"])
    if fresh is None:
        raise ApiError(404, "station_not_found", "Станция не найдена.")

    def maintenance_error() -> ApiError:
        return ApiError(
            409,
            "maintenance_active",
            "Станция остановлена на техническое обслуживание. Запуск эфира временно недоступен.",
            extra={
                "station_id": row["id"],
                "maintenance": True,
                "maintenance_state": "maintenance",
            },
        )

    maintenance = operations.station_maintenance_fields(fresh)
    effective_payload = runtime_effective_payload(conn, settings, fresh, qrng)
    runtime_apply = await proxy.push_effective_settings(
        request.app, fresh, effective_payload
    )
    error_id: str | None = None
    correlation_id: str | None = None
    restarted = False
    if (
        maintenance["maintenance"]
        and fresh["desired_state"] == "playing"
        and (not runtime_apply.get("applied") or runtime_apply.get("restart_required"))
    ):
        raise maintenance_error()
    if not runtime_apply.get("applied"):
        error_id = new_error_id()
    elif runtime_apply.get("restart_required") and fresh["desired_state"] == "playing":
        lock = station_lifecycle_lock(request.app, row["id"])
        async with lock:
            _require_fresh_station_access(conn, account_id, row["id"])
            current = get_station_by_id(conn, row["id"])
            if current is None:
                raise ApiError(404, "station_not_found", "Станция не найдена.")
            if operations.station_maintenance_fields(current)["maintenance"]:
                raise maintenance_error()
            if current["desired_state"] == "playing":
                try:
                    await asyncio.to_thread(
                        run_lifecycle, runner, row["id"], "restart"
                    )
                except ApiError as exc:
                    await asyncio.to_thread(
                        update_lifecycle_state,
                        conn,
                        clock,
                        row["id"],
                        "restart",
                        ok=False,
                        error=exc.code,
                    )
                    error_id = str((exc.extra or {}).get("error_id") or new_error_id())
                    correlation_id = (exc.extra or {}).get("correlation_id")
                    runtime_apply = {
                        **runtime_apply,
                        "applied": False,
                        "restart_required": True,
                        "error": "restart_failed",
                    }
                else:
                    await asyncio.to_thread(
                        update_lifecycle_state, conn, clock, row["id"], "restart", ok=True
                    )
                    restarted = True
                    runtime_apply = {
                        **runtime_apply,
                        "applied": True,
                        "restart_required": False,
                        "restarted": True,
                    }
            else:
                # Desired intent became stopped while waiting for the lock:
                # apply settings only and never start broadcast.
                runtime_apply = {**runtime_apply, "restart_required": False}
    latest = get_station_by_id(conn, row["id"]) or fresh
    response = {
        "ok": bool(runtime_apply.get("applied")),
        "runtime_apply": runtime_apply,
        "restarted": restarted,
        "station": station_payload(settings, latest, conn=conn),
    }
    if error_id:
        response["error_id"] = error_id
    if correlation_id:
        response["correlation_id"] = correlation_id
    return response


@router.post("/api/admin/stations/{slug}/logo/random")
async def station_logo_random(
    slug: str,
    request: Request,
    session: dict = Depends(require_csrf_account),
    conn: sqlite3.Connection = Depends(get_conn),
    clock: Clock = Depends(get_clock),
):
    row = _station_and_acl(conn, session, slug)
    body = await _json_body_optional(request)
    qrng = request.app.state.qrng
    exclude = existing_combos(conn)

    def generate():
        return qrng.select_logo(station_row=row, conn=conn, exclude=exclude)

    result = await asyncio.to_thread(
        _logo_idempotent,
        request,
        conn,
        clock,
        session["account"]["id"],
        f"logo_random:station:{row['id']}",
        body,
        generate,
    )
    return result


@router.post("/api/admin/stations/{slug}/anu/check")
async def station_anu_check(
    slug: str,
    request: Request,
    session: dict = Depends(require_csrf_account),
    conn: sqlite3.Connection = Depends(get_conn),
):
    row = _station_and_acl(conn, session, slug)
    body = await _json_body_optional(request)
    qrng = request.app.state.qrng
    candidate = str(body.get("api_key") or "").strip()
    if not candidate:
        mode, effective_key = qrng.station_effective_key(row, conn)
        candidate = effective_key
        if not candidate:
            return {
                "ok": False,
                "category": "not_configured",
                "cached": False,
                "retryable": False,
                "status": qrng.status(station_row=row, conn=conn),
            }
    result = qrng.validate_key(candidate)
    return {
        "ok": bool(result.get("ok")),
        "category": result.get("category"),
        "cached": bool(result.get("cached")),
        "retryable": bool(result.get("retryable")),
        "status": qrng.status(station_row=row, conn=conn),
    }


@router.get("/api/admin/stations/{slug}/delete-preview")
def get_delete_preview(
    slug: str,
    request: Request,
    session: dict = Depends(require_owner_read),
    conn: sqlite3.Connection = Depends(get_conn),
):
    row = get_station_by_slug(conn, slug)
    if row is None:
        tombstone = get_station_by_slug(conn, slug, include_deleting=True)
        if tombstone is not None and int(tombstone["deleting"] or 0):
            row = tombstone
    if row is None:
        raise ApiError(404, "station_not_found", "Станция не найдена.")
    return delete_preview(conn, request.app.state.settings, row)


@router.delete("/api/admin/stations/{slug}")
async def delete_station_endpoint(
    slug: str,
    request: Request,
    session: dict = Depends(require_owner),
    conn: sqlite3.Connection = Depends(get_conn),
    clock: Clock = Depends(get_clock),
):
    row = get_station_by_slug(conn, slug)
    if row is None:
        # Owner retry of a previously incomplete deletion (tombstone).
        row = get_station_by_slug(conn, slug, include_deleting=True)
        if row is not None and not int(row["deleting"] or 0):
            row = None
    if row is None:
        raise ApiError(404, "station_not_found", "Станция не найдена.")
    body = await _json_body_optional(request)
    lock = station_lifecycle_lock(request.app, row["id"])
    async with lock:
        result = await asyncio.to_thread(
            delete_station,
            conn,
            request.app.state.settings,
            clock,
            make_runner(request.app.state.settings, getattr(request.app.state, "runtime_runner", None)),
            row,
            body,
            session["account_id"],
        )
    return result


def _require_fresh_station_access(conn, account_id: str, station_id: str) -> None:
    account = conn.execute(
        "SELECT id, role, can_create, revoked_at FROM accounts WHERE id = ?",
        (account_id,),
    ).fetchone()
    if account is None or account["revoked_at"]:
        raise ApiError(403, "forbidden", "Доступ отозван.")
    station = get_station_by_id(conn, station_id)
    if station is None:
        raise ApiError(404, "station_not_found", "Станция не найдена.")
    if account["role"] == "owner":
        return
    row = conn.execute(
        "SELECT 1 FROM station_admins WHERE account_id = ? AND station_id = ?",
        (account_id, station_id),
    ).fetchone()
    if row is None:
        raise ApiError(403, "forbidden", "Нет доступа к этой станции.")


async def _lifecycle_endpoint(
    request: Request, session: dict, conn, clock, slug: str, action: str
):
    if action == "restart":
        raise ApiError(
            403,
            "platform_owner_only",
            "Перезапуск служб станции доступен только владельцу платформы.",
        )
    row = _station_and_acl(conn, session, slug)
    settings = request.app.state.settings
    qrng = request.app.state.qrng
    runner = make_runner(
        settings, getattr(request.app.state, "runtime_runner", None)
    )
    request.state.platform_account = session
    fresh_before_apply = get_station_by_id(conn, row["id"])
    if action == "start" and fresh_before_apply is not None:
        _reject_maintenance_start(fresh_before_apply)
    pre_apply = None
    if action in ("start", "restart") and fresh_before_apply is not None:
        # Push effective settings BEFORE the runner starts/restarts the engine
        # so the station uses current defaults/overrides/ANU marker on the
        # very first start. A pending bitrate change on an already-playing
        # station requires the runner's restart action for this station only.
        # The HTTP push must stay outside the shared lifecycle lock: a starting
        # station backend runs its own lifespan auto-start, which calls the
        # internal engine endpoint and needs that lock before it can serve us.
        effective_payload = runtime_effective_payload(
            conn, settings, fresh_before_apply, qrng
        )
        pre_apply = await proxy.push_effective_settings(
            request.app, fresh_before_apply, effective_payload
        )
    lock = station_lifecycle_lock(request.app, row["id"])
    async with lock:
        # Check the current account role/revocation, ACL, station readiness and
        # maintenance state immediately before the worker side effect.
        _require_fresh_station_access(conn, session["account_id"], row["id"])
        fresh_before = get_station_by_id(conn, row["id"])
        if fresh_before is None:
            raise ApiError(404, "station_not_found", "Станция не найдена.")
        if action == "start":
            _reject_maintenance_start(fresh_before)
        lifecycle_action = action
        if (
            action == "start"
            and fresh_before is not None
            and pre_apply is not None
            and pre_apply.get("applied")
            and pre_apply.get("restart_required")
            and fresh_before["desired_state"] == "playing"
        ):
            lifecycle_action = "restart"
        try:
            lifecycle_result = await asyncio.to_thread(
                run_lifecycle, runner, row["id"], lifecycle_action
            )
        except ApiError as exc:
            # stationctl restores the previous station settings snapshot on a
            # failed unit action, so keep platform desired/observed unchanged
            # and record only the sanitized error code.
            await asyncio.to_thread(
                update_lifecycle_state,
                conn,
                clock,
                row["id"],
                action,
                ok=False,
                error=exc.code,
            )
            raise
        await asyncio.to_thread(
            update_lifecycle_state, conn, clock, row["id"], action, ok=True
        )
        fresh = get_station_by_id(conn, row["id"])
        station_state_sync = None
        if action == "stop":
            # The worker stopped the engine and updated the platform row. Make
            # the station backend converge its local desired/playback state and
            # finish deferred deletion cleanup; legacy/offline backends are
            # reported honestly without failing the already applied stop.
            station_state_sync = await proxy.reconcile_station_stopped(
                request.app, fresh or row
            )
    runtime_apply = None
    if fresh is not None and action in ("start", "restart"):
        if pre_apply is not None and pre_apply.get("applied"):
            runtime_apply = pre_apply
        else:
            effective_payload = runtime_effective_payload(
                conn, settings, fresh, qrng
            )
            runtime_apply = await proxy.push_effective_settings_with_retry(
                request.app, fresh, effective_payload, attempts=8, delay=0.4
            )
    latest = get_station_by_id(conn, row["id"]) or fresh
    result = {
        "ok": True,
        "action": action,
        "correlation_id": (
            lifecycle_result.get("correlation_id")
            if isinstance(lifecycle_result, dict)
            else None
        ),
        "station": station_payload(settings, latest, conn=conn),
        "runtime": {
            "desired_state": latest["desired_state"],
            "observed_state": latest["observed_state"],
            "last_error": latest["last_lifecycle_error"],
        },
        "runtime_apply": runtime_apply,
    }
    if action == "stop":
        sync_result = station_state_sync or {"applied": False}
        result["station_state_sync"] = sync_result
        result["station_state_synced"] = bool(sync_result.get("applied"))
        result["station_sync"] = sync_result
    return result


async def _request_is_operation_aware(request: Request) -> bool:
    """Return True when a lifecycle request carries operation correlation.

    The frontend uses the legacy ``/station/start|stop`` aliases and sends
    both ``operation_id`` and ``Idempotency-Key``. Direct API callers on the
    primary ``/start|stop`` aliases stay backward compatible: only requests
    that explicitly ask for operation correlation take the station-backend
    playback-operation path; older calls keep the gateway worker lifecycle.
    """

    for name in ("idempotency-key", "x-operation-id"):
        if str(request.headers.get(name) or "").strip():
            return True
    raw = await request.body()
    if not raw:
        return False
    try:
        body = json.loads(raw)
    except (ValueError, UnicodeDecodeError):
        return False
    if not isinstance(body, dict):
        return False
    for key in ("operation_id", "idempotency_key"):
        value = body.get(key)
        if isinstance(value, str) and value.strip():
            return True
    return False


async def _operational_station_lifecycle(
    request: Request,
    session: dict,
    conn,
    clock,
    slug: str,
    action: str,
):
    """Proxy a product start/stop to the station backend playback operation.

    The station backend owns correlated ``playback_operations`` and calls the
    gateway internal engine lifecycle endpoint for the actual root worker
    action, which also synchronizes platform desired/observed state. The
    gateway keeps session/CSRF/ACL, answers maintenance before any push/proxy
    side effect, and pushes effective settings before start (outside the
    shared lifecycle lock, like ``_lifecycle_endpoint``). It must not hold the
    per-station lock across the station HTTP call because the station backend
    acquires it through the internal engine endpoint during the operation.

    If a product stop cannot reach the station backend (legacy/offline
    backend), the gateway falls back to the worker stop + station reconcile so
    the broadcast still stops and platform intent converges. A start against
    an unreachable backend returns the honest 502 ``station_unavailable``;
    any response produced by a reachable station backend is returned unchanged.
    """

    row = _station_and_acl(conn, session, slug)
    settings = request.app.state.settings
    qrng = request.app.state.qrng
    request.state.platform_account = session
    fresh = get_station_by_id(conn, row["id"])
    if fresh is None:
        raise ApiError(404, "station_not_found", "Станция не найдена.")
    _require_fresh_station_access(conn, session["account_id"], row["id"])
    pre_apply = None
    effective_payload = None
    if action == "start":
        _reject_maintenance_start(fresh)
        effective_payload = runtime_effective_payload(conn, settings, fresh, qrng)
        pre_apply = await proxy.push_effective_settings(
            request.app, fresh, effective_payload
        )
        # Re-read right before proxying: the push may have taken a moment and
        # an owner may have entered maintenance or revoked access meanwhile.
        refreshed = get_station_by_id(conn, row["id"])
        if refreshed is None:
            raise ApiError(404, "station_not_found", "Станция не найдена.")
        _require_fresh_station_access(conn, session["account_id"], row["id"])
        _reject_maintenance_start(refreshed)
        fresh = refreshed

    station_id = row["id"]
    account_id = session["account_id"]
    check_allowed = lambda: _acl_still_allowed(settings, account_id, station_id)
    upstream_path = f"/api/admin/station/{action}"
    if action == "stop":

        async def fallback_stop():
            payload = await _lifecycle_endpoint(
                request, session, conn, clock, slug, "stop"
            )
            return JSONResponse(payload)

        return await proxy.proxy_station_request(
            request,
            fresh,
            upstream_path,
            check_allowed=check_allowed,
            on_unavailable=fallback_stop,
        )
    pre_apply_applied = bool(pre_apply and pre_apply.get("applied"))
    response = await proxy.proxy_station_request(
        request,
        fresh,
        upstream_path,
        check_allowed=check_allowed,
        # Buffer the small start JSON response when the pre-apply failed so
        # the bounded post-start settings retry runs before we answer and the
        # station backend's operation response is returned unchanged.
        allow_json_rewrite=None if pre_apply_applied else (lambda payload: payload),
    )
    if not pre_apply_applied and 200 <= response.status_code < 300:
        latest = get_station_by_id(conn, row["id"]) or fresh
        post_apply = await proxy.push_effective_settings_with_retry(
            request.app,
            latest,
            effective_payload or {},
            attempts=8,
            delay=0.4,
        )
        LOGGER.info(
            "post-start effective settings retry station_id=%s applied=%s status_code=%s",
            station_id,
            bool(post_apply.get("applied")),
            post_apply.get("status_code"),
        )
    return response


@router.post("/api/admin/stations/{slug}/start")
async def start_station(
    slug: str,
    request: Request,
    session: dict = Depends(require_csrf_account),
    conn: sqlite3.Connection = Depends(get_conn),
    clock: Clock = Depends(get_clock),
):
    if await _request_is_operation_aware(request):
        return await _operational_station_lifecycle(
            request, session, conn, clock, slug, "start"
        )
    return await _lifecycle_endpoint(request, session, conn, clock, slug, "start")


@router.post("/api/admin/stations/{slug}/stop")
async def stop_station(
    slug: str,
    request: Request,
    session: dict = Depends(require_csrf_account),
    conn: sqlite3.Connection = Depends(get_conn),
    clock: Clock = Depends(get_clock),
):
    if await _request_is_operation_aware(request):
        return await _operational_station_lifecycle(
            request, session, conn, clock, slug, "stop"
        )
    return await _lifecycle_endpoint(request, session, conn, clock, slug, "stop")


@router.post("/api/admin/stations/{slug}/restart")
async def restart_station(
    slug: str,
    request: Request,
    session: dict = Depends(require_owner),
    conn: sqlite3.Connection = Depends(get_conn),
    clock: Clock = Depends(get_clock),
):
    row = require_station_by_slug(conn, slug)
    return await station_services.run_station_service_action(
        request.app, session, conn, clock, row["id"], "restart"
    )


@router.put("/api/admin/stations/{slug}/default-playlist")
async def update_default_playlist(
    slug: str,
    request: Request,
    session: dict = Depends(require_csrf_account),
    conn: sqlite3.Connection = Depends(get_conn),
):
    row = _station_and_acl(conn, session, slug)
    body = await _json_body_optional(request)
    if set(body) != {"default_playlist_id"}:
        raise ApiError(
            422,
            "invalid_body",
            "Передайте только параметр default_playlist_id.",
            {"body": "Ожидается только default_playlist_id."},
        )
    playlist_id = body.get("default_playlist_id")
    if playlist_id is not None and not isinstance(playlist_id, str):
        raise ApiError(
            422,
            "invalid_default_playlist",
            "Некорректный идентификатор плейлиста.",
            {"default_playlist_id": "Некорректное значение."},
        )
    playlist_id = (playlist_id or "").strip()
    if len(playlist_id) > 128 or any(ch in playlist_id for ch in "\r\n\t\x00"):
        raise ApiError(
            422,
            "invalid_default_playlist",
            "Некорректный идентификатор плейлиста.",
            {"default_playlist_id": "Некорректное значение."},
        )
    request.state.platform_account = session
    return await proxy.forward_station_json(
        request,
        row,
        "PUT",
        "/api/admin/settings",
        {"default_playlist_id": playlist_id},
    )


@router.put("/api/admin/stations/{slug}/schedule-enabled")
async def update_schedule_enabled(
    slug: str,
    request: Request,
    session: dict = Depends(require_csrf_account),
    conn: sqlite3.Connection = Depends(get_conn),
):
    row = _station_and_acl(conn, session, slug)
    body = await _json_body_optional(request)
    if set(body) != {"schedule_enabled"} or not isinstance(body.get("schedule_enabled"), bool):
        raise ApiError(
            422,
            "invalid_body",
            "Передайте только логический параметр schedule_enabled.",
            {"schedule_enabled": "Ожидается true или false."},
        )
    request.state.platform_account = session
    return await proxy.forward_station_json(
        request,
        row,
        "PUT",
        "/api/admin/settings",
        {"schedule_enabled": bool(body["schedule_enabled"])},
    )


@router.post("/api/admin/stations/{slug}/skip")
async def skip_station(
    slug: str,
    request: Request,
    session: dict = Depends(require_csrf_account),
    conn: sqlite3.Connection = Depends(get_conn),
):
    row = _station_and_acl(conn, session, slug)
    request.state.platform_account = session
    return await proxy.proxy_station_request(
        request,
        row,
        "/api/admin/station/skip",
        check_allowed=lambda: _acl_still_allowed(
            request.app.state.settings, session["account_id"], row["id"]
        ),
    )


@router.post("/api/admin/stations/{slug}/station/start")
async def legacy_station_start(
    slug: str,
    request: Request,
    session: dict = Depends(require_csrf_account),
    conn: sqlite3.Connection = Depends(get_conn),
    clock: Clock = Depends(get_clock),
):
    return await _operational_station_lifecycle(
        request, session, conn, clock, slug, "start"
    )


@router.post("/api/admin/stations/{slug}/station/stop")
async def legacy_station_stop(
    slug: str,
    request: Request,
    session: dict = Depends(require_csrf_account),
    conn: sqlite3.Connection = Depends(get_conn),
    clock: Clock = Depends(get_clock),
):
    return await _operational_station_lifecycle(
        request, session, conn, clock, slug, "stop"
    )


@router.post("/api/admin/stations/{slug}/station/restart")
async def legacy_station_restart(
    slug: str,
    request: Request,
    session: dict = Depends(require_owner),
    conn: sqlite3.Connection = Depends(get_conn),
    clock: Clock = Depends(get_clock),
):
    row = require_station_by_slug(conn, slug)
    return await station_services.run_station_service_action(
        request.app, session, conn, clock, row["id"], "restart"
    )


@router.post("/api/admin/stations/{slug}/station/skip")
async def legacy_station_skip(
    slug: str,
    request: Request,
    session: dict = Depends(require_csrf_account),
    conn: sqlite3.Connection = Depends(get_conn),
):
    row = _station_and_acl(conn, session, slug)
    request.state.platform_account = session
    return await proxy.proxy_station_request(
        request,
        row,
        "/api/admin/station/skip",
        check_allowed=lambda: _acl_still_allowed(
            request.app.state.settings, session["account_id"], row["id"]
        ),
    )


# ---------------------------------------------------------------------------
# Existing station admin API catch-all proxy
# ---------------------------------------------------------------------------


def _acl_still_allowed(settings, account_id: str, station_id: str) -> bool:
    conn = db.open_db(settings)
    try:
        account = conn.execute(
            "SELECT id, role, can_create, revoked_at FROM accounts WHERE id = ?",
            (account_id,),
        ).fetchone()
        if account is None or account["revoked_at"]:
            return False
        station = get_station_by_id(conn, station_id)
        if station is None:
            return False
        if account["role"] == "owner":
            return True
        row = conn.execute(
            "SELECT 1 FROM station_admins WHERE account_id = ? AND station_id = ?",
            (account_id, station_id),
        ).fetchone()
        return row is not None
    except sqlite3.Error:
        return False
    finally:
        conn.close()


def _raw_admin_path_is_safe(request: Request) -> bool:
    raw_path = request.scope.get("raw_path")
    if not isinstance(raw_path, (bytes, bytearray)) or not raw_path:
        return False
    try:
        text = bytes(raw_path).decode("ascii")
    except UnicodeDecodeError:
        return False
    if "?" in text or "#" in text:
        return False
    if any(token in text for token in ("%", "\\", "\x00")):
        return False
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in text):
        return False
    segments = text.split("/")
    return all(
        segment not in ("", ".", "..") for segment in segments[1:]
    )


def _is_blocked_admin_path(rest: str) -> bool:
    normalized = rest.strip("/").lower()
    for prefix in BLOCKED_ADMIN_PREFIXES:
        if normalized == prefix or normalized.startswith(prefix + "/"):
            return True
    return False


@router.api_route(
    "/api/admin/stations/{slug}/{rest:path}",
    methods=["GET", "POST", "PUT", "PATCH", "DELETE", "HEAD"],
)
async def station_admin_proxy(
    slug: str,
    rest: str,
    request: Request,
    session: dict = Depends(require_account),
    conn: sqlite3.Connection = Depends(get_conn),
    clock: Clock = Depends(get_clock),
):
    if request.method.upper() not in ("GET", "HEAD", "OPTIONS"):
        _require_csrf_value(request, session, conn, clock)
    row = require_station_by_slug(conn, slug)
    check_acl(conn, session["account"], row)
    if (
        request.method.upper() not in ("GET", "HEAD", "OPTIONS")
        and _is_product_start_path(rest.strip("/").lower())
    ):
        # Block every product start/resume path before proxying or touching
        # the station backend (direct start aliases and playlist play/restart),
        # including harmless spelling variants such as a trailing slash.
        _reject_maintenance_start(row)
    if not _raw_admin_path_is_safe(request):
        raise ApiError(404, "not_found", "Не найдено.")
    try:
        safe_rest = safe_relative_rest(rest)
    except ValueError:
        raise ApiError(404, "not_found", "Не найдено.") from None
    normalized_rest = safe_rest.strip("/").lower()
    if normalized_rest in ("restart", "station/restart"):
        raise ApiError(
            403,
            "platform_owner_only",
            "Перезапуск служб станции доступен только владельцу платформы.",
        )
    if session["role"] != "owner" and _is_blocked_admin_path(normalized_rest):
        raise ApiError(
            403,
            "platform_endpoint_forbidden",
            "Этот параметр относится к настройкам платформы и недоступен администратору станции.",
        )
    if (
        request.method.upper() not in ("GET", "HEAD", "OPTIONS")
        and (
            normalized_rest == "settings"
            or normalized_rest.startswith("settings/")
        )
    ):
        raise ApiError(
            403,
            "settings_managed_by_platform",
            "Параметры вещания и метаданные станции изменяются через настройки платформы.",
        )
    rewrite = None
    if normalized_rest in ("station/state", "station/status"):
        maintenance = operations.station_maintenance_fields(row)
        desired_snapshot = row["desired_state"]

        def rewrite(payload: dict, _m=maintenance, _desired=desired_snapshot) -> dict:
            if not isinstance(payload, dict):
                return payload
            payload["maintenance"] = _m["maintenance"]
            payload["maintenance_state"] = _m["maintenance_state"]
            payload["maintenance_since"] = _m["maintenance_since"]
            payload["maintenance_reason"] = _m["maintenance_reason"]
            if _m["maintenance"]:
                payload["status"] = "off"
                payload["state"] = "off"
                payload["reason"] = "maintenance"
                payload["desired"] = _desired
            return payload

    request.state.platform_account = session
    station_id = row["id"]
    account_id = session["account_id"]
    settings = request.app.state.settings
    return await proxy.proxy_station_request(
        request,
        row,
        f"/api/admin/{safe_rest}",
        allow_json_rewrite=rewrite,
        check_allowed=lambda: _acl_still_allowed(settings, account_id, station_id),
    )
