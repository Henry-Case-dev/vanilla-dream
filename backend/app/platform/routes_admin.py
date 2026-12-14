"""Station admin API plus ACL-checked catch-all proxy to station backends."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import sqlite3
import threading
from datetime import datetime

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse

from app.util import ApiError, Clock, to_iso

from . import db, proxy, registry
from .registry import (
    account_station_payloads,
    check_acl,
    config_payload,
    create_station,
    delete_preview,
    delete_station,
    existing_combos,
    get_station_by_id,
    get_station_by_slug,
    has_station_access,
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
    base = request_base(request, settings)
    rows = registry.account_station_rows(conn, account)
    health = await asyncio.gather(
        *(proxy.fetch_station_health(request.app, row) for row in rows),
        return_exceptions=True,
    )
    stations = []
    for row, item in zip(rows, health):
        health_data = item if isinstance(item, dict) else None
        payload = station_payload(settings, row, base=base, include_runtime=True)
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
    runner = make_runner(settings, getattr(request.app.state, "runtime_runner", None))
    status, payload, created = await asyncio.to_thread(
        create_station,
        conn,
        settings,
        clock,
        request.app.state.qrng,
        session["account"],
        body,
        idempotency_key=idem_key,
        runner=runner,
        include_created=True,
        ledger=request.app.state.disk_ledger,
    )
    if created:
        station_id = payload["station"]["id"]
        station_row = get_station_by_id(conn, station_id)

        async def _rollback_created() -> None:
            await asyncio.to_thread(
                registry.rollback_created_station,
                conn,
                settings,
                clock,
                runner,
                station_id,
                idempotency_key=idem_key,
                account_id=session["account_id"],
            )

        try:
            result = await asyncio.to_thread(runner, "start_backend", station_id)
            if isinstance(result, dict) and result.get("ok") is False:
                raise RuntimeError("start_backend failed")
        except Exception:
            await _rollback_created()
            raise ApiError(
                502,
                "station_start_failed",
                "Не удалось запустить службу станции. Изменения отменены.",
            ) from None
        health = (
            await proxy.wait_station_ready(
                request.app,
                station_row,
                timeout=settings.station_start_timeout,
                interval=settings.station_start_poll_interval,
            )
            if station_row is not None
            else None
        )
        if health is None:
            await _rollback_created()
            raise ApiError(
                502,
                "station_health_failed",
                "Станция не ответила на проверку готовности. Изменения отменены.",
            )
        # Bind defaults/overrides and status-only ANU config before the station
        # is exposed or ever started; failure rolls the new station back.
        if station_row is not None:
            effective_payload = runtime_effective_payload(
                conn,
                settings,
                station_row,
                request.app.state.qrng,
            )
            effective_push = await proxy.push_effective_settings_with_retry(
                request.app,
                station_row,
                effective_payload,
                attempts=3,
                delay=0.1,
            )
            if not effective_push.get("applied"):
                await _rollback_created()
                raise ApiError(
                    502,
                    "station_effective_settings_failed",
                    "Не удалось применить настройки станции. Изменения отменены.",
                )
            payload["runtime_apply"] = effective_push
            if idem_key:
                try:
                    with db.transaction(conn):
                        conn.execute(
                            "UPDATE idempotency_keys SET response_json = ? "
                            "WHERE scope = 'station_create' AND idempotency_key = ? "
                            "AND account_id = ?",
                            (
                                json.dumps(payload, ensure_ascii=False),
                                idem_key,
                                session["account_id"],
                            ),
                        )
                except sqlite3.Error:
                    pass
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


@router.get("/api/admin/stations/{slug}/config")
def get_station_config(
    slug: str,
    request: Request,
    session: dict = Depends(require_account),
    conn: sqlite3.Connection = Depends(get_conn),
):
    row = _station_and_acl(conn, session, slug)
    base = request_base(request, request.app.state.settings)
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
    row = require_station_by_slug(conn, slug)
    return delete_preview(conn, request.app.state.settings, row)


@router.delete("/api/admin/stations/{slug}")
async def delete_station_endpoint(
    slug: str,
    request: Request,
    session: dict = Depends(require_owner),
    conn: sqlite3.Connection = Depends(get_conn),
    clock: Clock = Depends(get_clock),
):
    row = require_station_by_slug(conn, slug)
    body = await _json_body_optional(request)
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


async def _lifecycle_endpoint(
    request: Request, session: dict, conn, clock, slug: str, action: str
):
    row = _station_and_acl(conn, session, slug)
    settings = request.app.state.settings
    qrng = request.app.state.qrng
    runner = make_runner(
        settings, getattr(request.app.state, "runtime_runner", None)
    )
    fresh_before = get_station_by_id(conn, row["id"])
    pre_apply = None
    lifecycle_action = action
    if action in ("start", "restart") and fresh_before is not None:
        # Push effective settings BEFORE the runner starts/restarts the engine
        # so the station uses current defaults/overrides/ANU marker on the
        # very first start. A pending bitrate change on an already-playing
        # station requires the runner's restart action for this station only.
        effective_payload = runtime_effective_payload(
            conn, settings, fresh_before, qrng
        )
        pre_apply = await proxy.push_effective_settings(
            request.app, fresh_before, effective_payload
        )
        if (
            action == "start"
            and pre_apply.get("applied")
            and pre_apply.get("restart_required")
            and fresh_before["desired_state"] == "playing"
        ):
            lifecycle_action = "restart"
    try:
        await asyncio.to_thread(
            run_lifecycle, runner, row["id"], lifecycle_action
        )
    except ApiError as exc:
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
    return {
        "ok": True,
        "action": action,
        "station": station_payload(settings, fresh),
        "runtime": {
            "desired_state": fresh["desired_state"],
            "observed_state": fresh["observed_state"],
            "last_error": fresh["last_lifecycle_error"],
        },
        "runtime_apply": runtime_apply,
    }


@router.post("/api/admin/stations/{slug}/start")
async def start_station(
    slug: str,
    request: Request,
    session: dict = Depends(require_csrf_account),
    conn: sqlite3.Connection = Depends(get_conn),
    clock: Clock = Depends(get_clock),
):
    return await _lifecycle_endpoint(request, session, conn, clock, slug, "start")


@router.post("/api/admin/stations/{slug}/stop")
async def stop_station(
    slug: str,
    request: Request,
    session: dict = Depends(require_csrf_account),
    conn: sqlite3.Connection = Depends(get_conn),
    clock: Clock = Depends(get_clock),
):
    return await _lifecycle_endpoint(request, session, conn, clock, slug, "stop")


@router.post("/api/admin/stations/{slug}/restart")
async def restart_station(
    slug: str,
    request: Request,
    session: dict = Depends(require_csrf_account),
    conn: sqlite3.Connection = Depends(get_conn),
    clock: Clock = Depends(get_clock),
):
    return await _lifecycle_endpoint(request, session, conn, clock, slug, "restart")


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
    return await _lifecycle_endpoint(request, session, conn, clock, slug, "start")


@router.post("/api/admin/stations/{slug}/station/stop")
async def legacy_station_stop(
    slug: str,
    request: Request,
    session: dict = Depends(require_csrf_account),
    conn: sqlite3.Connection = Depends(get_conn),
    clock: Clock = Depends(get_clock),
):
    return await _lifecycle_endpoint(request, session, conn, clock, slug, "stop")


@router.post("/api/admin/stations/{slug}/station/restart")
async def legacy_station_restart(
    slug: str,
    request: Request,
    session: dict = Depends(require_csrf_account),
    conn: sqlite3.Connection = Depends(get_conn),
    clock: Clock = Depends(get_clock),
):
    return await _lifecycle_endpoint(request, session, conn, clock, slug, "restart")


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
    if not _raw_admin_path_is_safe(request):
        raise ApiError(404, "not_found", "Не найдено.")
    try:
        safe_rest = safe_relative_rest(rest)
    except ValueError:
        raise ApiError(404, "not_found", "Не найдено.") from None
    normalized_rest = safe_rest.strip("/").lower()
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
    request.state.platform_account = session
    station_id = row["id"]
    account_id = session["account_id"]
    settings = request.app.state.settings
    return await proxy.proxy_station_request(
        request,
        row,
        f"/api/admin/{safe_rest}",
        check_allowed=lambda: _acl_still_allowed(settings, account_id, station_id),
    )
