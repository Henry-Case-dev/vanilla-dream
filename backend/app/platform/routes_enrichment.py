"""Owner-only platform enrichment configuration and diagnostics endpoints."""

from __future__ import annotations

import sqlite3

from fastapi import APIRouter, Depends, Request

from app.util import ApiError, Clock

from . import db, enrichment, proxy
from .registry import runtime_effective_payload
from .security import get_clock, get_conn, require_owner, require_owner_read

router = APIRouter(tags=["platform"])


async def _json_body(request: Request) -> dict:
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        raise ApiError(400, "invalid_body", "Некорректный запрос.") from None
    if not isinstance(body, dict):
        raise ApiError(400, "invalid_body", "Некорректный запрос.")
    return body


async def _json_body_optional(request: Request) -> dict:
    raw = await request.body()
    if not raw:
        return {}
    try:
        import json

        parsed = json.loads(raw)
    except Exception:  # noqa: BLE001
        raise ApiError(400, "invalid_body", "Некорректный запрос.") from None
    if not isinstance(parsed, dict):
        raise ApiError(400, "invalid_body", "Некорректный запрос.")
    return parsed


async def _push_to_stations(request: Request, conn) -> tuple[list, list]:
    rows = conn.execute(
        "SELECT * FROM stations WHERE deleting = 0 AND provision_state = 'ready' "
        "ORDER BY order_index ASC, created_at ASC, id ASC"
    ).fetchall()
    results = []
    for row in rows:
        payload = runtime_effective_payload(
            conn, request.app.state.settings, row, request.app.state.qrng
        )
        result = await proxy.push_effective_settings_with_retry(
            request.app, row, payload, attempts=3, delay=0.1
        )
        results.append(
            {
                "station_id": row["id"],
                "slug": row["slug"],
                "name": row["name"],
                **result,
            }
        )
    return rows, results


def _payload(request: Request, conn, *, diagnostics: bool = True) -> dict:
    settings = request.app.state.settings
    public = enrichment.public_global_state(conn, settings)
    body = {
        "ok": True,
        "config": public,
        **public,
        "inheritance": {
            "stored": public["inherit_user_key"],
            "confirmed": public["inheritance_confirmed"],
            "key_available": public["inheritance_key_available"],
            "effective": public["inherit_user_key_effective"],
            "status": public["inheritance_status"],
            "global_user_key_configured": public["global_user_key_configured"],
        },
        "status": {
            "audio_recognition_enabled": public["audio_recognition_enabled"],
            "audio_available": public["audio_available"],
            "app_key_configured": public["app_key_configured"],
            "global_user_key_configured": public["global_user_key_configured"],
            "inheritance_status": public["inheritance_status"],
            "inheritance_key_available": public["inheritance_key_available"],
            "acoustid_status": public["acoustid_status"],
            "config_epoch": public["config_epoch"],
        },
    }
    if diagnostics:
        body["diagnostics"] = enrichment.aggregate_diagnostics(conn, settings)
    return body


@router.get("/api/platform/enrichment")
def get_platform_enrichment(
    request: Request,
    conn: sqlite3.Connection = Depends(get_conn),
    session: dict = Depends(require_owner_read),
):
    return _payload(request, conn, diagnostics=True)


@router.put("/api/platform/enrichment")
async def put_platform_enrichment(
    request: Request,
    session: dict = Depends(require_owner),
    conn: sqlite3.Connection = Depends(get_conn),
    clock: Clock = Depends(get_clock),
):
    body = await _json_body(request)
    enrichment.update_global_settings(
        conn, request.app.state.settings, clock, body, session["account_id"]
    )
    affected_rows, apply_results = await _push_to_stations(request, conn)
    result = _payload(request, conn, diagnostics=False)
    result.update(
        {
            "affected_stations": [
                {"id": row["id"], "slug": row["slug"], "name": row["name"]}
                for row in affected_rows
            ],
            "affected_count": len(affected_rows),
            "apply_results": apply_results,
        }
    )
    return result


@router.put("/api/platform/enrichment/user-key")
async def put_platform_user_key(
    request: Request,
    session: dict = Depends(require_owner),
    conn: sqlite3.Connection = Depends(get_conn),
    clock: Clock = Depends(get_clock),
):
    body = await _json_body(request)
    key = body.get("user_key", body.get("acoustid_user_key"))
    if key is None:
        raise ApiError(
            422,
            "acoustid_key_missing",
            "Введите ключ AcoustID.",
            {"user_key": "Обязательное поле."},
        )
    enrichment.set_global_user_key(
        conn, request.app.state.settings, clock, key, session["account_id"]
    )
    affected_rows, apply_results = await _push_to_stations(request, conn)
    result = _payload(request, conn, diagnostics=False)
    result.update(
        {
            "ok": True,
            "saved": True,
            "affected_stations": [
                {"id": row["id"], "slug": row["slug"], "name": row["name"]}
                for row in affected_rows
            ],
            "affected_count": len(affected_rows),
            "apply_results": apply_results,
        }
    )
    return result


@router.delete("/api/platform/enrichment/user-key")
async def delete_platform_user_key(
    request: Request,
    session: dict = Depends(require_owner),
    conn: sqlite3.Connection = Depends(get_conn),
    clock: Clock = Depends(get_clock),
):
    enrichment.clear_global_user_key(conn, clock, session["account_id"])
    affected_rows, apply_results = await _push_to_stations(request, conn)
    result = _payload(request, conn, diagnostics=False)
    result.update(
        {
            "ok": True,
            "deleted": True,
            "affected_stations": [
                {"id": row["id"], "slug": row["slug"], "name": row["name"]}
                for row in affected_rows
            ],
            "affected_count": len(affected_rows),
            "apply_results": apply_results,
        }
    )
    return result


@router.post("/api/platform/enrichment/user-key/check")
async def check_platform_user_key(
    request: Request,
    session: dict = Depends(require_owner),
    conn: sqlite3.Connection = Depends(get_conn),
):
    body = await _json_body_optional(request)
    key = body.get("user_key", body.get("acoustid_user_key", body.get("key")))
    result = enrichment.key_format_check(key)
    return {
        **result,
        "configured": bool(enrichment.get_global_user_key(conn, request.app.state.settings)),
        "saved": False,
    }
