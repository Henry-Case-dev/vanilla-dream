"""Token-protected internal platform endpoints for station runtimes.

Canonical QRNG bytes endpoint (documented in ``platform/README.md``):

    POST /internal/platform/qrng/bytes
    Header: X-VD-Platform-Token: <per-station derived token>
    Header: X-VD-Station-Id: st_...   (optional hint; token always verified)
    Body: {"station_id": "st_...", "length": 64}
    Response: {"ok": true, "source": "anu|lfdr|local", "length": 64,
               "encoding": "base64", "bytes": "..."}

The token is ``HMAC-SHA256(platform.secret[:32], station_id)`` hex (same
formula as deploy/station_provision.py); the shared platform token is never
accepted. The station identity is taken from the
verified token/header; a body/header station_id that does not match the token
is rejected with 403. Aliases: ``/api/internal/platform/qrng/bytes`` and
``/api/internal/platform/qrng`` plus GET with ``?length=&station_id=&raw=1``.

Shared disk ledger endpoints:

    POST /internal/platform/disk/reserve
    POST /internal/platform/disk/release
    Header: X-VD-Platform-Token: <per-station derived token>
    Header: X-VD-Station-Id: st_...   (optional; must match body)
    Body: {"station_id": "st_...", "bytes": 12345}
    Response: {"ok": true, "reserved_bytes": 12345, "available_bytes": ...}

Aggregate status (no station names/paths, only platform-wide numbers):

    GET|POST /internal/platform/disk/status
    Header: X-VD-Platform-Token: <per-station derived token>
    Header/query/body station_id: st_...
    Response: {"ok": true, "available": true, "total_bytes": ..., "used_bytes": ...,
               "free_bytes": ..., "reserved_bytes": ..., "system_reserve_bytes": ...,
               "available_bytes": ...}

Stale station claim reset after a station backend restart:

    POST /internal/platform/disk/reset
    Body: {"station_id": "st_..."}
    Deletes only that sleeping station's own ``kind='station'`` rows.

All endpoints authenticate with the same per-station token; body/query
``station_id`` must match the verified station. ``bytes=0`` checks current
availability without changing the claim. Insufficient space returns HTTP 507
with detail code ``insufficient_space``. A failed status probe returns 503
``disk_status_failed`` (never fake zeros). Aliases:
``/api/internal/platform/disk/{reserve,release,status,reset}``.

Engine lifecycle endpoint (station runtime -> gateway -> root provisioning
worker):

    POST /internal/platform/engine/lifecycle
    POST /api/internal/platform/engine/lifecycle
    Header: X-VD-Platform-Token: <per-station derived token>
    Header: X-VD-Station-Id: st_...   (optional; must match body)
    Body: {"station_id": "st_...", "action": "start_engine|stop_engine|restart_engine"}

Only the fixed engine action allowlist is accepted for the verified ready,
non-deleting station row; other station ids, the shared master token and
unknown actions are rejected. The gateway invokes the narrow worker runner and
synchronizes the platform station lifecycle columns. Worker failures return
502 ``engine_lifecycle_failed`` with ``error_id`` and ``correlation_id`` and
never expose raw stderr.
"""

from __future__ import annotations

import asyncio
import base64
import hmac
import json
import logging
import re
import secrets
import sqlite3

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse, Response

from app.util import ApiError, to_iso

from . import db
from .crypto import derive_station_token, load_platform_secret
from .lifecycle import station_lifecycle_lock
from .registry import get_station_by_id, new_correlation_id, new_error_id
from .runtime import RuntimeCommandError, make_runner
from .security import get_conn

LOGGER = logging.getLogger("vdradio.platform.internal")
router = APIRouter(tags=["internal-platform"])

ENGINE_LIFECYCLE_ACTIONS = ("start_engine", "stop_engine", "restart_engine")
_SAFE_ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")


def _safe_identifier(value: object, fallback: str) -> str:
    text = str(value or "").strip()
    return text if _SAFE_ID_RE.fullmatch(text) else fallback


def _safe_code(value: object, fallback: str = "engine_lifecycle_failed") -> str:
    text = str(value or "").strip()
    if not text:
        return fallback
    text = "".join(ch if ord(ch) >= 0x20 and ch != "\x7f" else " " for ch in text)
    text = " ".join(text.split())[:80]
    return text or fallback


def _apply_engine_lifecycle_state(
    conn,
    clock,
    station_id: str,
    action: str,
    *,
    ok: bool,
    error: str | None = None,
    failure_code: str | None = None,
) -> dict:
    now_text = to_iso(clock.now()) or ""
    code = failure_code or error or "engine_lifecycle_failed"
    with db.transaction(conn):
        if ok:
            if action in ("start_engine", "restart_engine"):
                conn.execute(
                    "UPDATE stations SET desired_state = 'playing', observed_state = 'running', "
                    "last_lifecycle_error = NULL, updated_at = ?, revision = revision + 1 "
                    "WHERE id = ?",
                    (now_text, station_id),
                )
            elif action == "stop_engine":
                conn.execute(
                    "UPDATE stations SET desired_state = 'stopped', observed_state = 'stopped', "
                    "last_lifecycle_error = NULL, updated_at = ?, revision = revision + 1 "
                    "WHERE id = ?",
                    (now_text, station_id),
                )
        elif action in ("start_engine", "restart_engine"):
            if code == "station_stopped":
                # Worker guard rejected because the station DB was no longer
                # playing/stopping (e.g. a concurrent stop or auto-start race).
                conn.execute(
                    "UPDATE stations SET desired_state = 'stopped', observed_state = 'stopped', "
                    "last_lifecycle_error = ?, updated_at = ?, revision = revision + 1 "
                    "WHERE id = ?",
                    (code, now_text, station_id),
                )
            elif code == "station_state_unavailable":
                # The worker could not read the station DB; do not invent a
                # newer desired/observed state, only record the error.
                conn.execute(
                    "UPDATE stations SET last_lifecycle_error = ?, updated_at = ?, "
                    "revision = revision + 1 WHERE id = ?",
                    (code, now_text, station_id),
                )
            else:
                conn.execute(
                    "UPDATE stations SET desired_state = 'playing', observed_state = 'stopped', "
                    "last_lifecycle_error = ?, updated_at = ?, revision = revision + 1 "
                    "WHERE id = ?",
                    (error or "engine_lifecycle_failed", now_text, station_id),
                )
        else:
            conn.execute(
                "UPDATE stations SET last_lifecycle_error = ?, updated_at = ?, "
                "revision = revision + 1 WHERE id = ?",
                (error or "engine_lifecycle_failed", now_text, station_id),
            )
    row = conn.execute(
        "SELECT desired_state, observed_state, last_lifecycle_error, revision "
        "FROM stations WHERE id = ?",
        (station_id,),
    ).fetchone()
    if row is None:
        return {}
    return {
        "desired_state": row["desired_state"],
        "observed_state": row["observed_state"],
        "last_lifecycle_error": row["last_lifecycle_error"],
        "revision": int(row["revision"]),
    }

def _authenticate_station(
    request: Request,
    conn: sqlite3.Connection,
    claimed_station_id: str | None = None,
):
    """Return the station row authenticated by its per-station HMAC token."""

    settings = request.app.state.settings
    secret = load_platform_secret(settings)
    provided = (
        request.headers.get("X-VD-Platform-Token")
        or request.headers.get("X-Internal-Token")
        or ""
    )
    if not secret or not provided:
        raise ApiError(403, "forbidden", "Неверный сервисный токен.")
    claimed = str(claimed_station_id or "").strip()
    if claimed:
        row = get_station_by_id(conn, claimed)
        if row is None:
            raise ApiError(403, "forbidden", "Неверный сервисный токен.")
        expected = derive_station_token(secret, row["id"])
        if not expected or not hmac.compare_digest(provided, expected):
            raise ApiError(403, "forbidden", "Неверный сервисный токен.")
        return row
    matches = []
    for row in conn.execute(
        "SELECT * FROM stations WHERE deleting = 0 AND provision_state = 'ready'"
    ).fetchall():
        expected = derive_station_token(secret, row["id"])
        if expected and hmac.compare_digest(provided, expected):
            matches.append(row)
    if len(matches) != 1:
        raise ApiError(403, "forbidden", "Неверный сервисный токен.")
    return matches[0]


def _resolve_claimed_station(request: Request, body_station_id=None) -> str:
    header_id = str(request.headers.get("X-VD-Station-Id") or "").strip()
    body_id = str(body_station_id or "").strip()
    if header_id and body_id and header_id != body_id:
        raise ApiError(403, "forbidden", "Неверный сервисный токен.")
    return header_id or body_id


async def _read_json_optional(request: Request) -> dict:
    raw = await request.body()
    if not raw:
        return {}
    try:
        import json

        body = json.loads(raw)
    except Exception:  # noqa: BLE001
        raise ApiError(400, "invalid_body", "Некорректный запрос.") from None
    if not isinstance(body, dict):
        raise ApiError(400, "invalid_body", "Некорректный запрос.")
    return body


def _serve_bytes(
    request: Request,
    conn: sqlite3.Connection,
    *,
    station_row,
    length,
    raw: bool,
):
    if length is None:
        raise ApiError(
            422,
            "invalid_length",
            "Укажите длину запроса случайных байт.",
            {"length": "Обязательное поле."},
        )
    result = request.app.state.qrng.read_bytes(length, station_row, conn)
    data: bytes = result["bytes"]
    status = request.app.state.qrng.status(station_row, conn)
    diagnostics = {
        "availability": status.get("availability"),
        "source_availability": status.get("source_availability"),
        "key_status": status.get("key_status"),
        "state": status.get("state"),
        "configured": bool(status.get("configured")),
        "has_key": bool(status.get("has_key")),
        "quota": status.get("quota"),
        "sources": status.get("sources"),
        "last_used_source": result["source"],
        "last_used_source_label": result["source_label"],
        "last_used_at": status.get("last_used_at"),
        "last_used": {"source": result["source"], "at": status.get("last_used_at")},
        "last_error": status.get("last_error"),
        "last_error_at": status.get("last_error_at"),
        "last_check_at": status.get("last_check_at"),
    }
    if raw or "application/octet-stream" in (request.headers.get("accept") or ""):
        return Response(
            content=data,
            media_type="application/octet-stream",
            headers={
                "X-VD-QRNG-Source": result["source"],
                "X-VD-QRNG-Length": str(len(data)),
                "X-VD-QRNG-Availability": str(status.get("availability") or ""),
                "X-VD-QRNG-Key-Status": str(status.get("key_status") or ""),
                "Cache-Control": "no-store",
            },
        )
    return JSONResponse(
        {
            "ok": True,
            "station_id": station_row["id"],
            "source": result["source"],
            "source_label": result["source_label"],
            "length": len(data),
            "encoding": "base64",
            "bytes": base64.b64encode(data).decode("ascii"),
            **diagnostics,
        }
    )


async def _serve_internal_post(request: Request, conn: sqlite3.Connection):
    body = await _read_json_optional(request)
    claimed = _resolve_claimed_station(request, body.get("station_id"))
    station_row = _authenticate_station(request, conn, claimed)
    return _serve_bytes(
        request,
        conn,
        station_row=station_row,
        length=body.get("length", body.get("bytes")),
        raw=bool(body.get("raw"))
        or str(body.get("encoding") or "").lower() == "raw",
    )


@router.post("/internal/platform/qrng/bytes")
async def qrng_bytes_internal(
    request: Request,
    conn: sqlite3.Connection = Depends(get_conn),
):
    return await _serve_internal_post(request, conn)


@router.post("/api/internal/platform/qrng/bytes")
async def qrng_bytes_internal_alias(
    request: Request,
    conn: sqlite3.Connection = Depends(get_conn),
):
    return await _serve_internal_post(request, conn)


@router.post("/internal/platform/qrng")
async def qrng_internal_short(
    request: Request,
    conn: sqlite3.Connection = Depends(get_conn),
):
    return await _serve_internal_post(request, conn)


@router.post("/api/internal/platform/qrng")
async def qrng_internal_short_alias(
    request: Request,
    conn: sqlite3.Connection = Depends(get_conn),
):
    return await _serve_internal_post(request, conn)


@router.get("/internal/platform/qrng/bytes")
def qrng_bytes_internal_get(
    request: Request,
    length: int | None = None,
    station_id: str | None = None,
    raw: str | None = None,
    conn: sqlite3.Connection = Depends(get_conn),
):
    claimed = _resolve_claimed_station(request, station_id)
    station_row = _authenticate_station(request, conn, claimed)
    return _serve_bytes(
        request,
        conn,
        station_row=station_row,
        length=length,
        raw=raw in ("1", "true", "yes"),
    )


# ---------------------------------------------------------------------------
# Shared disk reservation ledger
# ---------------------------------------------------------------------------


def _validate_disk_bytes(body: dict) -> int:
    value = body.get("bytes")
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ApiError(
            422,
            "invalid_bytes",
            "Поле bytes должно быть неотрицательным целым числом.",
            {"bytes": "Некорректное значение."},
        )
    return value


async def _disk_request(
    request: Request, conn: sqlite3.Connection
) -> tuple[str, int]:
    body = await _read_json_optional(request)
    raw_station_id = body.get("station_id")
    if not isinstance(raw_station_id, str) or not raw_station_id.strip():
        raise ApiError(403, "forbidden", "Неверный сервисный токен.")
    station_id = raw_station_id.strip()
    claimed = _resolve_claimed_station(request, station_id)
    station_row = _authenticate_station(request, conn, claimed)
    if station_row["id"] != station_id:
        raise ApiError(403, "forbidden", "Неверный сервисный токен.")
    return station_row["id"], _validate_disk_bytes(body)


def _disk_error_result(result: dict) -> dict:
    extra = {
        key: result[key]
        for key in (
            "requested_bytes",
            "reserved_bytes",
            "total_reserved_bytes",
            "available_bytes",
            "free_bytes",
            "total_bytes",
            "floor_bytes",
        )
        if key in result
    }
    return extra


async def _serve_disk_reserve(request: Request, conn: sqlite3.Connection):
    station_id, amount = await _disk_request(request, conn)
    ledger = request.app.state.disk_ledger
    try:
        result = await asyncio.to_thread(
            ledger.reserve, request.app.state.settings, station_id, amount
        )
    except OSError:
        raise ApiError(
            507,
            "disk_reserve_failed",
            "Не удалось проверить свободное место на диске.",
        ) from None
    if not result.get("ok"):
        raise ApiError(
            507,
            result.get("code") or "insufficient_space",
            "Недостаточно свободного места на диске.",
            extra=_disk_error_result(result),
        )
    return JSONResponse(result)


async def _serve_disk_release(request: Request, conn: sqlite3.Connection):
    station_id, amount = await _disk_request(request, conn)
    ledger = request.app.state.disk_ledger
    result = await asyncio.to_thread(
        ledger.release, request.app.state.settings, station_id, amount
    )
    return JSONResponse(result)


@router.post("/internal/platform/disk/reserve")
async def disk_reserve_internal(
    request: Request,
    conn: sqlite3.Connection = Depends(get_conn),
):
    return await _serve_disk_reserve(request, conn)


@router.post("/api/internal/platform/disk/reserve")
async def disk_reserve_internal_alias(
    request: Request,
    conn: sqlite3.Connection = Depends(get_conn),
):
    return await _serve_disk_reserve(request, conn)


@router.post("/internal/platform/disk/release")
async def disk_release_internal(
    request: Request,
    conn: sqlite3.Connection = Depends(get_conn),
):
    return await _serve_disk_release(request, conn)


@router.post("/api/internal/platform/disk/release")
async def disk_release_internal_alias(
    request: Request,
    conn: sqlite3.Connection = Depends(get_conn),
):
    return await _serve_disk_release(request, conn)

# ---------------------------------------------------------------------------
# Engine lifecycle (station runtime -> gateway -> narrow provision worker)
# ---------------------------------------------------------------------------


def _engine_lifecycle_request(
    request: Request, conn: sqlite3.Connection, body: dict
) -> tuple[str, str]:
    raw_station_id = body.get("station_id")
    if not isinstance(raw_station_id, str) or not raw_station_id.strip():
        raise ApiError(403, "forbidden", "Неверный сервисный токен.")
    station_id = raw_station_id.strip()
    claimed = _resolve_claimed_station(request, station_id)
    if claimed != station_id:
        raise ApiError(403, "forbidden", "Неверный сервисный токен.")
    station_row = _authenticate_station(request, conn, claimed)
    if (
        station_row["id"] != station_id
        or str(station_row["provision_state"] or "") != "ready"
        or int(station_row["deleting"] or 0)
    ):
        raise ApiError(403, "forbidden", "Неверный сервисный токен.")
    action = body.get("action")
    if not isinstance(action, str) or action not in ENGINE_LIFECYCLE_ACTIONS:
        raise ApiError(
            422,
            "invalid_action",
            "Недопустимое действие управления движком.",
        )
    return station_id, action


async def _serve_engine_lifecycle(request: Request, conn: sqlite3.Connection):
    body = await _read_json_optional(request)
    station_id, action = _engine_lifecycle_request(request, conn, body)
    settings = request.app.state.settings
    clock = request.app.state.clock
    runner = make_runner(
        settings, getattr(request.app.state, "runtime_runner", None)
    )

    def _call_runner() -> dict:
        return runner(action, station_id)

    lock = station_lifecycle_lock(request.app, station_id)
    async with lock:
        # Re-read the current station row immediately before the side effect.
        fresh = get_station_by_id(conn, station_id)
        if (
            fresh is None
            or str(fresh["provision_state"] or "") != "ready"
            or int(fresh["deleting"] or 0)
        ):
            raise ApiError(403, "forbidden", "Неверный сервисный токен.")
        if (
            action in ("start_engine", "restart_engine")
            and bool(fresh["maintenance"])
        ):
            raise ApiError(
                409,
                "maintenance_active",
                "Станция остановлена на техническое обслуживание. Запуск эфира временно недоступен.",
                extra={
                    "station_id": station_id,
                    "maintenance": True,
                    "maintenance_state": "maintenance",
                },
            )
        try:
            result = await asyncio.to_thread(_call_runner)
            if not isinstance(result, dict):
                raise RuntimeCommandError(
                    "engine lifecycle returned an invalid result",
                    code="engine_lifecycle_failed",
                    action=action,
                    station_id=station_id,
                )
            if result.get("ok") is False:
                raise RuntimeCommandError(
                    "engine lifecycle rejected",
                    code=_safe_code(result.get("code")),
                    correlation_id=_safe_identifier(
                        result.get("correlation_id"), new_correlation_id()
                    ),
                    action=action,
                    station_id=station_id,
                )
        except Exception as exc:  # noqa: BLE001 - sanitize every runner failure
            correlation_id = (
                _safe_identifier(
                    getattr(exc, "correlation_id", None), new_correlation_id()
                )
                if isinstance(exc, RuntimeCommandError)
                else new_correlation_id()
            )
            error_id = new_error_id()
            code = (
                _safe_code(getattr(exc, "code", None))
                if isinstance(exc, RuntimeCommandError)
                else type(exc).__name__
            )
            await asyncio.to_thread(
                _apply_engine_lifecycle_state,
                conn,
                clock,
                station_id,
                action,
                ok=False,
                error="engine_lifecycle_failed",
                failure_code=code,
            )
            LOGGER.warning(
                "engine lifecycle failed station_id=%s action=%s correlation_id=%s "
                "error_id=%s code=%s",
                station_id,
                action,
                correlation_id,
                error_id,
                _safe_identifier(code, "engine_lifecycle_failed"),
            )
            raise ApiError(
                502,
                "engine_lifecycle_failed",
                "Не удалось выполнить действие с движком станции. Проверьте службу и журнал.",
                extra={
                    "error_id": error_id,
                    "correlation_id": correlation_id,
                },
            ) from None

        correlation_id = _safe_identifier(
            result.get("correlation_id") if isinstance(result, dict) else None,
            new_correlation_id(),
        )
        state = await asyncio.to_thread(
            _apply_engine_lifecycle_state,
            conn,
            clock,
            station_id,
            action,
            ok=True,
        )
    return JSONResponse(
        {
            "ok": True,
            "station_id": station_id,
            "action": action,
            "correlation_id": correlation_id,
            **state,
        }
    )

@router.post("/internal/platform/engine/lifecycle")
async def engine_lifecycle_internal(
    request: Request,
    conn: sqlite3.Connection = Depends(get_conn),
):
    return await _serve_engine_lifecycle(request, conn)


@router.post("/api/internal/platform/engine/lifecycle")
async def engine_lifecycle_internal_alias(
    request: Request,
    conn: sqlite3.Connection = Depends(get_conn),
):
    return await _serve_engine_lifecycle(request, conn)




# ---------------------------------------------------------------------------
# Aggregate disk status and own-station claim reset
# ---------------------------------------------------------------------------


def _require_station_identity(request: Request, conn: sqlite3.Connection, claimed=None):
    station_id = _resolve_claimed_station(request, claimed)
    if not station_id:
        raise ApiError(403, "forbidden", "Неверный сервисный токен.")
    station_row = _authenticate_station(request, conn, station_id)
    if station_row["id"] != station_id:
        raise ApiError(403, "forbidden", "Неверный сервисный токен.")
    return station_row["id"]


def _disk_status_payload(ledger, settings) -> dict:
    try:
        result = ledger.status(settings)
    except (OSError, sqlite3.Error):
        raise ApiError(
            503,
            "disk_status_failed",
            "Не удалось получить данные о месте на диске.",
        ) from None
    payload = {"ok": True, "available": True}
    for key in (
        "total_bytes",
        "used_bytes",
        "free_bytes",
        "reserved_bytes",
        "system_reserve_bytes",
        "available_bytes",
    ):
        payload[key] = int(result.get(key) or 0)
    return payload


async def _serve_disk_status(request: Request, conn: sqlite3.Connection, body: dict | None = None):
    body = body or {}
    _require_station_identity(request, conn, body.get("station_id"))
    payload = await asyncio.to_thread(
        _disk_status_payload,
        request.app.state.disk_ledger,
        request.app.state.settings,
    )
    return JSONResponse(payload)


async def _serve_disk_reset(request: Request, conn: sqlite3.Connection):
    body = await _read_json_optional(request)
    raw_station_id = body.get("station_id")
    if not isinstance(raw_station_id, str) or not raw_station_id.strip():
        raise ApiError(403, "forbidden", "Неверный сервисный токен.")
    station_id = _require_station_identity(request, conn, raw_station_id.strip())
    ledger = request.app.state.disk_ledger
    try:
        result = await asyncio.to_thread(
            ledger.release_station_claims,
            station_id,
            settings=request.app.state.settings,
        )
    except sqlite3.Error:
        raise ApiError(
            503,
            "disk_reset_failed",
            "Не удалось освободить резерв места на диске.",
        ) from None
    return JSONResponse(result)


@router.get("/internal/platform/disk/status")
def disk_status_internal_get(
    request: Request,
    station_id: str | None = None,
    conn: sqlite3.Connection = Depends(get_conn),
):
    _require_station_identity(request, conn, station_id)
    return JSONResponse(
        _disk_status_payload(
            request.app.state.disk_ledger, request.app.state.settings
        )
    )


@router.get("/api/internal/platform/disk/status")
def disk_status_internal_get_alias(
    request: Request,
    station_id: str | None = None,
    conn: sqlite3.Connection = Depends(get_conn),
):
    _require_station_identity(request, conn, station_id)
    return JSONResponse(
        _disk_status_payload(
            request.app.state.disk_ledger, request.app.state.settings
        )
    )


@router.post("/internal/platform/disk/status")
async def disk_status_internal_post(
    request: Request,
    conn: sqlite3.Connection = Depends(get_conn),
):
    body = await _read_json_optional(request)
    return await _serve_disk_status(request, conn, body)


@router.post("/api/internal/platform/disk/status")
async def disk_status_internal_post_alias(
    request: Request,
    conn: sqlite3.Connection = Depends(get_conn),
):
    body = await _read_json_optional(request)
    return await _serve_disk_status(request, conn, body)


@router.post("/internal/platform/disk/reset")
async def disk_reset_internal(
    request: Request,
    conn: sqlite3.Connection = Depends(get_conn),
):
    return await _serve_disk_reset(request, conn)


@router.post("/api/internal/platform/disk/reset")
async def disk_reset_internal_alias(
    request: Request,
    conn: sqlite3.Connection = Depends(get_conn),
):
    return await _serve_disk_reset(request, conn)


@router.post("/internal/platform/enrichment/credentials")
@router.post("/api/internal/platform/enrichment/credentials", include_in_schema=False)
async def enrichment_credentials_internal(
    request: Request, conn: sqlite3.Connection = Depends(get_conn)
):
    """Resolve effective AcoustID credentials for one authenticated station.

    Raw keys are returned only over loopback to the station runtime and are
    never logged or persisted by the gateway response path.
    """

    body = await _read_json_optional(request)
    claimed = _resolve_claimed_station(request, body.get("station_id"))
    station_row = _authenticate_station(request, conn, claimed)
    from . import enrichment as enrichment_service

    return enrichment_service.resolve_credentials(
        conn, request.app.state.settings, station_row
    )


@router.post("/internal/platform/enrichment/permit")
@router.post("/api/internal/platform/enrichment/permit", include_in_schema=False)
async def enrichment_permit_internal(
    request: Request, conn: sqlite3.Connection = Depends(get_conn)
):
    """Global installation-wide provider rate limiter permit."""

    body = await _read_json_optional(request)
    claimed = _resolve_claimed_station(request, body.get("station_id"))
    _authenticate_station(request, conn, claimed)
    provider = str(body.get("provider") or "").strip().lower()
    if provider not in ("musicbrainz", "acoustid", "coverart"):
        raise ApiError(422, "invalid_provider", "Неизвестный источник.")
    limiter = getattr(request.app.state, "enrichment_limiter", None)
    if limiter is None:
        from app.enrichment.providers import RateLimiter

        limiter = RateLimiter()
        request.app.state.enrichment_limiter = limiter
    wait = float(limiter.wait_seconds(provider))
    return {
        "ok": True,
        "provider": provider,
        "allowed": wait <= 0,
        "wait_seconds": wait,
    }
