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
"""

from __future__ import annotations

import base64
import hmac
import sqlite3

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse, Response

from app.util import ApiError

from . import db
from .crypto import derive_station_token, load_platform_secret
from .registry import get_station_by_id
from .security import get_conn

router = APIRouter(tags=["internal-platform"])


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
    if raw or "application/octet-stream" in (request.headers.get("accept") or ""):
        return Response(
            content=data,
            media_type="application/octet-stream",
            headers={
                "X-VD-QRNG-Source": result["source"],
                "X-VD-QRNG-Length": str(len(data)),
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
        result = ledger.reserve(request.app.state.settings, station_id, amount)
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
    result = ledger.release(request.app.state.settings, station_id, amount)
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
    return JSONResponse(
        _disk_status_payload(
            request.app.state.disk_ledger, request.app.state.settings
        )
    )


async def _serve_disk_reset(request: Request, conn: sqlite3.Connection):
    body = await _read_json_optional(request)
    raw_station_id = body.get("station_id")
    if not isinstance(raw_station_id, str) or not raw_station_id.strip():
        raise ApiError(403, "forbidden", "Неверный сервисный токен.")
    station_id = _require_station_identity(request, conn, raw_station_id.strip())
    ledger = request.app.state.disk_ledger
    try:
        result = ledger.release_station_claims(
            station_id, settings=request.app.state.settings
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
