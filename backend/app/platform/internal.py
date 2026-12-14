"""Token-protected internal platform endpoints for station runtimes.

Canonical QRNG bytes endpoint (documented in ``platform/README.md``):

    POST /internal/platform/qrng/bytes
    Header: X-VD-Platform-Token: <VD_PLATFORM_INTERNAL_TOKEN>
    Body: {"station_id": "st_...", "length": 64}
    Response: {"ok": true, "source": "anu|lfdr|system", "length": 64,
               "encoding": "base64", "bytes": "..."}

Aliases: ``/api/internal/platform/qrng/bytes`` (same handler) and GET with
``?length=&station_id=&raw=1``. With ``Accept: application/octet-stream`` or
``raw=1`` the response body is raw bytes.
"""

from __future__ import annotations

import base64
import hmac
import sqlite3

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse, Response

from app.util import ApiError

from . import db
from .registry import get_station_by_id
from .security import get_conn

router = APIRouter(tags=["internal-platform"])


def _require_service_token(request: Request) -> None:
    expected = str(getattr(request.app.state.settings, "internal_token", "") or "")
    provided = (
        request.headers.get("X-VD-Platform-Token")
        or request.headers.get("X-Internal-Token")
        or ""
    )
    if not expected or not provided or not hmac.compare_digest(provided, expected):
        raise ApiError(403, "forbidden", "Неверный сервисный токен.")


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
    station_id: str | None,
    length,
    raw: bool,
):
    _require_service_token(request)
    station_row = None
    if station_id:
        station_row = get_station_by_id(conn, str(station_id))
        if station_row is None:
            raise ApiError(404, "station_not_found", "Станция не найдена.")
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
            "station_id": station_row["id"] if station_row is not None else None,
            "source": result["source"],
            "source_label": result["source_label"],
            "length": len(data),
            "encoding": "base64",
            "bytes": base64.b64encode(data).decode("ascii"),
        }
    )


async def _serve_internal_post(request: Request, conn: sqlite3.Connection):
    body = await _read_json_optional(request)
    station_id = (
        body.get("station_id")
        or request.headers.get("X-VD-Station-Id")
        or request.headers.get("X-Station-Id")
    )
    return _serve_bytes(
        request,
        conn,
        station_id=station_id,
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
    return _serve_bytes(
        request,
        conn,
        station_id=station_id,
        length=length,
        raw=raw in ("1", "true", "yes"),
    )
