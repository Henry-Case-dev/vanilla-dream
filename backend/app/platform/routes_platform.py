"""Platform owner API: defaults, ANU, domains, resources, services, backups,
accounts, invitations and password resets."""

from __future__ import annotations

import asyncio
import json
import logging
import sqlite3
import shutil
import time
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import APIRouter, BackgroundTasks, Depends, Query, Request
from fastapi.responses import JSONResponse, StreamingResponse

from app import dns_status
from app.config import SUPPORTED_BITRATES
from app.models import TRANSITIONS
from app.util import ApiError, Clock, to_iso

from . import (
    accounts,
    backups,
    db,
    disk,
    domains,
    operations,
    origins,
    proxy,
    resources,
    services,
    station_services,
)
from .constants import BACKUP_TYPE_LABELS, BACKUP_TYPES
from .registry import (
    defaults_payload,
    get_station_by_id,
    get_station_by_slug,
    runtime_effective_payload,
)
from .runtime import make_runner, make_service_inspector
from .security import (
    get_clock,
    get_conn,
    require_owner,
    require_owner_read,
)
from .urls import token_links

LOGGER = logging.getLogger("vdradio.platform.routes")
router = APIRouter(tags=["platform"])

DEFAULTS_KEYS = {
    "bitrate",
    "schedule_timezone",
    "timezone",
    "default_transition",
    "transition",
    "revision",
}


def _defaults_revision(conn) -> int:
    try:
        return max(1, int(db.get_setting(conn, "defaults_revision", "1") or 1))
    except (TypeError, ValueError):
        return 1


async def _json_body(request: Request) -> dict:
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        raise ApiError(400, "invalid_body", "Некорректный запрос.") from None
    if not isinstance(body, dict):
        raise ApiError(400, "invalid_body", "Некорректный запрос.")
    return body


def _disk_ledger_values(settings, ledger=None) -> tuple[int, int]:
    effective = ledger or disk.DiskLedger(settings=settings)
    conn = db.open_db(settings)
    try:
        return resources._ledger_values(settings, conn, effective)
    finally:
        conn.close()


def _disk_summary(settings, ledger=None) -> dict:
    target = settings.data_dir
    backups_bytes = resources.backups_usage(settings)["total_bytes"]
    system_reserve, reserved = _disk_ledger_values(settings, ledger)
    try:
        usage_fn = getattr(settings, "disk_usage", None) or shutil.disk_usage
        usage = usage_fn(target)
        free = int(usage.free)
        total = int(usage.total)
        available = max(0, free - system_reserve - reserved)
        return {
            "available": True,
            "total_bytes": total,
            "used_bytes": max(0, total - free),
            "free_bytes": free,
            "min_free_bytes": system_reserve,
            "system_reserve_bytes": system_reserve,
            "floor_bytes": system_reserve,
            "reserved_bytes": reserved,
            "available_bytes": available,
            "reserve_ok": free >= system_reserve,
            "backups_bytes": backups_bytes,
        }
    except OSError:
        return {
            "available": False,
            "error": "Не удалось проверить место",
            "total_bytes": None,
            "used_bytes": None,
            "free_bytes": None,
            "min_free_bytes": system_reserve,
            "system_reserve_bytes": system_reserve,
            "floor_bytes": system_reserve,
            "reserved_bytes": reserved,
            "available_bytes": None,
            "reserve_ok": False,
            "backups_bytes": backups_bytes,
        }


def _disk_settings_payload(request: Request, conn: sqlite3.Connection, ledger=None) -> dict:
    settings = request.app.state.settings
    effective_ledger = ledger or request.app.state.disk_ledger
    persisted = disk.persisted_reserve_bytes(settings, conn)
    current = effective_ledger.floor_bytes(settings, conn=conn)
    return {
        "ok": True,
        "reserve_bytes": current,
        "system_reserve_bytes": current,
        "min_reserve_bytes": disk.MIN_SYSTEM_RESERVE_BYTES,
        "default_reserve_bytes": disk.default_floor_bytes(settings),
        "persisted": persisted is not None,
        "disk": _disk_summary(settings, effective_ledger),
    }


def _validate_reserve_bytes(value) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ApiError(
            422,
            "invalid_reserve_bytes",
            "Системный резерв должен быть целым числом байт.",
            {"reserve_bytes": "Укажите целое число байт не меньше нуля."},
        )
    if value < disk.MIN_SYSTEM_RESERVE_BYTES:
        minimum = disk.MIN_SYSTEM_RESERVE_BYTES
        raise ApiError(
            422,
            "invalid_reserve_bytes",
            "Системный резерв не может быть меньше 512 МиБ: это защищает "
            "ОС, базы SQLite/WAL, журналы и Adminbot от заполнения диска.",
            {"reserve_bytes": f"Минимальное значение — {minimum} байт."},
            extra={"min_reserve_bytes": minimum, "reserve_bytes": int(value)},
        )
    return int(value)


@router.get("/api/platform/disk")
def get_platform_disk(
    request: Request,
    conn: sqlite3.Connection = Depends(get_conn),
    session: dict = Depends(require_owner_read),
):
    return _disk_settings_payload(request, conn)


async def _put_platform_disk_reserve(
    request: Request,
    session: dict,
    conn: sqlite3.Connection,
    clock: Clock,
):
    body = await _json_body(request)
    keys = ("reserve_bytes", "system_reserve_bytes", "disk_reserve_bytes")
    present = [key for key in keys if key in body]
    if not present:
        raise ApiError(
            422,
            "invalid_reserve_bytes",
            "Укажите системный резерв диска.",
            {"reserve_bytes": "Обязательное поле."},
        )
    raw = body[present[0]]
    for key in present[1:]:
        if body[key] != raw:
            raise ApiError(
                422,
                "invalid_reserve_bytes",
                "Переданы разные значения системного резерва.",
                {"reserve_bytes": "Значения не совпадают."},
            )
    reserve_bytes = _validate_reserve_bytes(raw)
    previous = request.app.state.disk_ledger.floor_bytes(
        request.app.state.settings, conn=conn
    )
    stamp = to_iso(clock.now()) or ""
    with db.transaction(conn):
        db.set_setting(conn, disk.DISK_RESERVE_SETTING_KEY, str(reserve_bytes), stamp)
        db.log_audit(
            conn,
            stamp,
            session["account_id"],
            "platform.disk.reserve.update",
            None,
            {
                "reserve_bytes": reserve_bytes,
                "previous_reserve_bytes": previous,
            },
        )
    return _disk_settings_payload(request, conn)


@router.put("/api/platform/disk/reserve")
async def put_platform_disk_reserve(
    request: Request,
    session: dict = Depends(require_owner),
    conn: sqlite3.Connection = Depends(get_conn),
    clock: Clock = Depends(get_clock),
):
    return await _put_platform_disk_reserve(request, session, conn, clock)


@router.put("/api/platform/settings/disk")
async def put_platform_disk_settings_alias(
    request: Request,
    session: dict = Depends(require_owner),
    conn: sqlite3.Connection = Depends(get_conn),
    clock: Clock = Depends(get_clock),
):
    return await _put_platform_disk_reserve(request, session, conn, clock)


# ---------------------------------------------------------------------------
# Defaults
# ---------------------------------------------------------------------------


def _validate_timezone(value: str) -> str:
    text = str(value or "").strip()
    try:
        ZoneInfo(text)
    except (ZoneInfoNotFoundError, ValueError, KeyError):
        raise ApiError(
            422,
            "invalid_timezone",
            "Неизвестный часовой пояс.",
            {"timezone": "Выберите пояс из списка IANA."},
        ) from None
    if not text:
        raise ApiError(422, "invalid_timezone", "Укажите часовой пояс.")
    return text


@router.get("/api/platform/defaults")
def get_defaults(
    conn: sqlite3.Connection = Depends(get_conn),
    session: dict = Depends(require_owner_read),
):
    defaults = defaults_payload(conn)
    rows = conn.execute(
        "SELECT * FROM stations WHERE deleting = 0 AND provision_state = 'ready' ORDER BY order_index ASC, created_at ASC, id ASC"
    ).fetchall()
    revision = _defaults_revision(conn)
    return {
        "defaults": defaults,
        **defaults,
        "revision": revision,
        "supported": {"bitrates": list(SUPPORTED_BITRATES), "transitions": list(TRANSITIONS)},
        "stations": [
            {
                "id": row["id"],
                "slug": row["slug"],
                "name": row["name"],
                "bitrate_override": row["bitrate_override"],
                "timezone_override": row["timezone_override"],
                "transition_override": row["transition_override"],
            }
            for row in rows
        ],
        "affected_count": len(rows),
    }


@router.put("/api/platform/defaults")
async def put_defaults(
    request: Request,
    session: dict = Depends(require_owner),
    conn: sqlite3.Connection = Depends(get_conn),
    clock: Clock = Depends(get_clock),
):
    body = await _json_body(request)
    unknown = sorted(set(body) - DEFAULTS_KEYS)
    if unknown:
        raise ApiError(
            422,
            "unknown_setting",
            "Неизвестный параметр настроек по умолчанию.",
            {key: "Неизвестный параметр." for key in unknown},
        )
    current_revision = _defaults_revision(conn)
    if "revision" in body and body.get("revision") is not None:
        raw_revision = body.get("revision")
        if isinstance(raw_revision, bool):
            raise ApiError(422, "invalid_revision", "Некорректная ревизия настроек.")
        try:
            provided_revision = int(raw_revision)
        except (TypeError, ValueError):
            raise ApiError(422, "invalid_revision", "Некорректная ревизия настроек.") from None
        if provided_revision != current_revision:
            current = defaults_payload(conn)
            raise ApiError(
                409,
                "revision_conflict",
                "Настройки по умолчанию уже изменились. Обновите форму и повторите.",
                extra={
                    "current": {
                        "defaults": current,
                        **current,
                        "revision": current_revision,
                    }
                },
            )
    previous = defaults_payload(conn)
    updates = {}
    if "bitrate" in body:
        raw = body["bitrate"]
        if raw is None:
            bitrate = 128
        else:
            if isinstance(raw, bool):
                raise ApiError(422, "invalid_bitrate", "Некорректный битрейт.")
            try:
                bitrate = int(raw)
            except (TypeError, ValueError):
                raise ApiError(422, "invalid_bitrate", "Битрейт должен быть числом.") from None
            if bitrate not in SUPPORTED_BITRATES:
                raise ApiError(
                    422,
                    "invalid_bitrate",
                    "Недопустимый битрейт. Доступны: "
                    + ", ".join(str(v) for v in SUPPORTED_BITRATES)
                    + " кбит/с.",
                    {"bitrate": "Недопустимое значение."},
                )
        updates["default_bitrate"] = str(bitrate)
    if "timezone" in body or "schedule_timezone" in body:
        if "timezone" in body and "schedule_timezone" in body and body["timezone"] != body["schedule_timezone"]:
            raise ApiError(422, "conflicting_timezone", "Указаны разные значения часового пояса.")
        raw = body["schedule_timezone"] if "schedule_timezone" in body else body["timezone"]
        updates["default_schedule_timezone"] = _validate_timezone(raw)
    if "transition" in body or "default_transition" in body:
        if "transition" in body and "default_transition" in body and body["transition"] != body["default_transition"]:
            raise ApiError(422, "conflicting_transition", "Указаны разные значения перехода.")
        raw = body["default_transition"] if "default_transition" in body else body["transition"]
        transition = str(raw or "").strip()
        if transition not in TRANSITIONS:
            raise ApiError(
                422,
                "invalid_transition",
                "Недопустимый режим перехода.",
                {"transition": "Недопустимое значение."},
            )
        updates["default_transition"] = transition
    if not updates:
        raise ApiError(422, "no_changes", "Нет изменений для сохранения.")
    stamp = to_iso(clock.now()) or ""
    with db.transaction(conn):
        for key, value in updates.items():
            db.set_setting(conn, key, value, stamp)
        db.set_setting(conn, "defaults_revision", str(current_revision + 1), stamp)
        db.log_audit(
            conn,
            stamp,
            session["account_id"],
            "platform.defaults.update",
            None,
            {"fields": sorted(updates.keys())},
        )
    new_defaults = defaults_payload(conn)
    changed_fields = []
    if previous["bitrate"] != new_defaults["bitrate"]:
        changed_fields.append("bitrate")
    if previous["schedule_timezone"] != new_defaults["schedule_timezone"]:
        changed_fields.append("schedule_timezone")
    if previous["default_transition"] != new_defaults["default_transition"]:
        changed_fields.append("default_transition")
    rows = conn.execute(
        "SELECT * FROM stations WHERE deleting = 0 AND provision_state = 'ready' ORDER BY order_index ASC, created_at ASC, id ASC"
    ).fetchall()
    affected = []
    for row in rows:
        inherited_changed = (
            ("bitrate" in changed_fields and row["bitrate_override"] is None)
            or ("schedule_timezone" in changed_fields and row["timezone_override"] is None)
            or ("default_transition" in changed_fields and row["transition_override"] is None)
        )
        if inherited_changed or not changed_fields:
            affected.append(row)
    apply_results = []
    for row in affected:
        payload = runtime_effective_payload(conn, request.app.state.settings, row, request.app.state.qrng)
        result = await proxy.push_effective_settings(request.app, row, payload)
        apply_results.append(
            {
                "station_id": row["id"],
                "slug": row["slug"],
                "name": row["name"],
                **result,
            }
        )
    restart_stations = [
        item["slug"]
        for item in apply_results
        if ("bitrate" in changed_fields)
        and item.get("applied")
        and item.get("restart_required", True)
        and any(row["id"] == item["station_id"] and row["bitrate_override"] is None for row in affected)
    ]
    return {
        "ok": True,
        "defaults": new_defaults,
        **new_defaults,
        "revision": current_revision + 1,
        "changed": changed_fields,
        "affected_stations": [
            {"id": row["id"], "slug": row["slug"], "name": row["name"]} for row in affected
        ],
        "affected_count": len(affected),
        "restart_required": bool(restart_stations),
        "restart_stations": restart_stations,
        "apply_results": apply_results,
        "supported": {"bitrates": list(SUPPORTED_BITRATES), "transitions": list(TRANSITIONS)},
    }


# ---------------------------------------------------------------------------
# Global ANU
# ---------------------------------------------------------------------------


@router.get("/api/platform/anu")
def get_global_anu(
    request: Request,
    conn: sqlite3.Connection = Depends(get_conn),
    session: dict = Depends(require_owner_read),
):
    status = request.app.state.qrng.status(None, conn)
    return {"status": status, **status}


async def _push_global_anu_to_inheriting(request: Request, conn) -> tuple[list, list]:
    rows = conn.execute(
        "SELECT * FROM stations WHERE deleting = 0 AND provision_state = 'ready' AND anu_mode <> 'own' "
        "ORDER BY order_index ASC, created_at ASC, id ASC"
    ).fetchall()
    results = []
    for row in rows:
        payload = runtime_effective_payload(
            conn, request.app.state.settings, row, request.app.state.qrng
        )
        result = await proxy.push_effective_settings(request.app, row, payload)
        results.append(
            {
                "station_id": row["id"],
                "slug": row["slug"],
                "name": row["name"],
                **result,
            }
        )
    return rows, results


@router.put("/api/platform/anu")
async def put_global_anu(
    request: Request,
    session: dict = Depends(require_owner),
    conn: sqlite3.Connection = Depends(get_conn),
    clock: Clock = Depends(get_clock),
):
    body = await _json_body(request)
    candidate = str(body.get("api_key") or "").strip()
    if not candidate:
        raise ApiError(
            422,
            "anu_key_missing",
            "Введите ключ ANU.",
            {"api_key": "Обязательное поле."},
        )
    if len(candidate) > 512:
        raise ApiError(422, "invalid_anu_key", "Ключ ANU слишком длинный.")
    qrng = request.app.state.qrng
    check = qrng.validate_key(candidate)
    if not check.get("ok"):
        category = check.get("category")
        if category in ("auth", "invalid_response", "invalid_request"):
            raise ApiError(
                422,
                "anu_key_rejected",
                "ANU не принял этот ключ. Сохранённый ключ не изменён.",
                {"api_key": "Проверьте ключ ANU."},
            )
        if category in ("quota", "quota_exhausted"):
            raise ApiError(
                503,
                "anu_quota_exhausted",
                "Месячный лимит запросов ANU исчерпан. Сохранённый ключ не изменён.",
            )
        raise ApiError(
            503,
            "anu_unavailable",
            "Не удалось проверить ключ ANU. Сохранённый ключ не изменён.",
        )
    qrng.set_global_key(candidate, conn)
    with db.transaction(conn):
        db.log_audit(
            conn,
            to_iso(clock.now()) or "",
            session["account_id"],
            "platform.anu.update",
            None,
            {"configured": True},
        )
    affected_rows, apply_results = await _push_global_anu_to_inheriting(
        request, conn
    )
    status = qrng.status(None, conn)
    return {
        "ok": True,
        "status": status,
        **status,
        "affected_stations": [
            {"id": row["id"], "slug": row["slug"], "name": row["name"]}
            for row in affected_rows
        ],
        "affected_count": len(affected_rows),
        "apply_results": apply_results,
    }


@router.delete("/api/platform/anu")
async def delete_global_anu(
    request: Request,
    session: dict = Depends(require_owner),
    conn: sqlite3.Connection = Depends(get_conn),
    clock: Clock = Depends(get_clock),
):
    qrng = request.app.state.qrng
    qrng.clear_global_key()
    with db.transaction(conn):
        db.log_audit(
            conn,
            to_iso(clock.now()) or "",
            session["account_id"],
            "platform.anu.clear",
            None,
            {},
        )
    affected_rows, apply_results = await _push_global_anu_to_inheriting(
        request, conn
    )
    status = qrng.status(None, conn)
    return {
        "ok": True,
        "status": status,
        **status,
        "affected_stations": [
            {"id": row["id"], "slug": row["slug"], "name": row["name"]}
            for row in affected_rows
        ],
        "affected_count": len(affected_rows),
        "apply_results": apply_results,
    }


async def _json_body_optional(request: Request) -> dict:
    raw = await request.body()
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
    except Exception:  # noqa: BLE001
        raise ApiError(400, "invalid_body", "Некорректный запрос.") from None
    if not isinstance(parsed, dict):
        raise ApiError(400, "invalid_body", "Некорректный запрос.")
    return parsed


@router.post("/api/platform/effective-settings/apply")
async def apply_effective_settings(
    request: Request,
    session: dict = Depends(require_owner),
    conn: sqlite3.Connection = Depends(get_conn),
):
    """Re-push current effective defaults/overrides/ANU to all ready stations."""

    await _json_body_optional(request)
    settings = request.app.state.settings
    qrng = request.app.state.qrng
    rows = conn.execute(
        "SELECT * FROM stations WHERE deleting = 0 AND provision_state = 'ready' "
        "ORDER BY order_index ASC, created_at ASC, id ASC"
    ).fetchall()
    apply_results = []
    for row in rows:
        payload = runtime_effective_payload(conn, settings, row, qrng)
        result = await proxy.push_effective_settings(request.app, row, payload)
        apply_results.append(
            {
                "station_id": row["id"],
                "slug": row["slug"],
                "name": row["name"],
                **result,
            }
        )
    applied_results = [item for item in apply_results if item.get("applied")]
    failed_results = [item for item in apply_results if not item.get("applied")]
    restart_stations = [
        item["slug"]
        for item in applied_results
        if item.get("restart_required")
    ]
    return {
        "ok": not failed_results,
        "apply_results": apply_results,
        "applied_stations": [item["station_id"] for item in applied_results],
        "failed": [item["station_id"] for item in failed_results],
        "failed_count": len(failed_results),
        "restart_required": bool(restart_stations),
        "restart_stations": restart_stations,
    }


@router.post("/api/platform/anu/check")
async def check_global_anu(
    request: Request,
    session: dict = Depends(require_owner),
    conn: sqlite3.Connection = Depends(get_conn),
):
    body = {}
    if request.headers.get("content-length") not in (None, "0") or await request.body():
        try:
            parsed = await request.json()
            if isinstance(parsed, dict):
                body = parsed
        except Exception:  # noqa: BLE001
            raise ApiError(400, "invalid_body", "Некорректный запрос.") from None
    qrng = request.app.state.qrng
    candidate = str(body.get("api_key") or "").strip()
    if not candidate:
        candidate = qrng.get_global_key(conn)
    if not candidate:
        raise ApiError(
            422,
            "anu_key_missing",
            "Введите ключ ANU или сохраните его перед проверкой.",
            {"api_key": "Ключ не задан."},
        )
    result = qrng.validate_key(candidate)
    status = qrng.status(None, conn)
    return {
        "ok": bool(result.get("ok")),
        "category": result.get("category"),
        "cached": bool(result.get("cached")),
        "retryable": bool(result.get("retryable")),
        "status": status,
        **status,
    }


# ---------------------------------------------------------------------------
# Domains / DNS monitor
# ---------------------------------------------------------------------------


@router.get("/api/platform/domains")
def get_domains(
    request: Request,
    session: dict = Depends(require_owner_read),
    conn: sqlite3.Connection = Depends(get_conn),
    clock: Clock = Depends(get_clock),
):
    return domains.snapshot(request.app.state.settings, clock.now(), conn)


@router.post("/api/platform/domains/check")
async def check_domains(
    request: Request,
    session: dict = Depends(require_owner),
    conn: sqlite3.Connection = Depends(get_conn),
    clock: Clock = Depends(get_clock),
):
    await domains.collect(request.app.state.settings, clock.now())
    return domains.snapshot(request.app.state.settings, clock.now(), conn)


async def _change_primary_origin(
    request: Request, session: dict, conn: sqlite3.Connection, clock: Clock
):
    body = await _json_body(request)
    raw = (
        body.get("primary_url")
        or body.get("public_primary_url")
        or body.get("public_base_url")
        or body.get("origin")
        or body.get("primary")
    )
    settings = request.app.state.settings
    try:
        primary = origins.validate_primary(settings, str(raw or ""))
    except ValueError:
        raise ApiError(
            422,
            "invalid_primary_origin",
            "Выберите основной адрес из настроенных доменов.",
            {"primary_url": "Адрес не входит в список доменов платформы."},
        ) from None
    now = clock.now()
    if dns_status.primary_verified(settings, primary, now) is False:
        raise ApiError(
            409,
            "primary_not_verified",
            "Основным можно сделать только проверенный HTTPS-адрес. "
            "Запустите проверку адресов и повторите.",
        )
    stamp = to_iso(now) or ""
    with db.transaction(conn):
        db.set_setting(conn, origins.PREFERENCE_KEY, primary, stamp)
        db.set_setting(conn, "public_primary_owner_set", "1", stamp)
        db.log_audit(
            conn,
            stamp,
            session["account_id"],
            "platform.domains.primary",
            None,
            {"primary": primary},
        )
    rows = conn.execute(
        "SELECT * FROM stations WHERE provision_state = 'ready' AND deleting = 0 "
        "ORDER BY order_index ASC, created_at ASC, id ASC"
    ).fetchall()
    apply_results = []
    qrng = request.app.state.qrng
    for row in rows:
        payload = runtime_effective_payload(conn, settings, row, qrng)
        push = await proxy.push_effective_settings_with_retry(
            request.app, row, payload, attempts=4, delay=0.2
        )
        apply_results.append(
            {
                "station_id": row["id"],
                "slug": row["slug"],
                "applied": bool(push.get("applied")),
                "error": push.get("error"),
            }
        )
    snapshot = domains.snapshot(settings, clock.now(), conn)
    return {
        "ok": True,
        **snapshot,
        "applied_stations": [
            item["station_id"] for item in apply_results if item["applied"]
        ],
        "apply_results": apply_results,
    }


@router.put("/api/platform/domains/primary")
@router.post("/api/platform/domains/primary")
@router.put("/api/platform/domains")
@router.post("/api/platform/domains")
async def change_primary_origin(
    request: Request,
    session: dict = Depends(require_owner),
    conn: sqlite3.Connection = Depends(get_conn),
    clock: Clock = Depends(get_clock),
):
    return await _change_primary_origin(request, session, conn, clock)


# ---------------------------------------------------------------------------
# Resources and services
# ---------------------------------------------------------------------------


@router.get("/api/platform/resources")
def get_resources(
    request: Request,
    session: dict = Depends(require_owner_read),
):
    return resources.resources_payload(
        request.app.state.settings, ledger=request.app.state.disk_ledger
    )


@router.get("/api/platform/services")
def get_services(
    request: Request,
    session: dict = Depends(require_owner_read),
    clock: Clock = Depends(get_clock),
):
    settings = request.app.state.settings
    inspector = make_service_inspector(
        settings, getattr(request.app.state, "service_inspector", None)
    )
    runner = make_runner(settings, getattr(request.app.state, "runtime_runner", None))
    return services.services_payload(
        settings, inspector, clock=clock, runner=runner
    )


@router.post("/api/platform/services/radio/restart", status_code=202)
async def restart_radio_platform(
    request: Request,
    background_tasks: BackgroundTasks,
    session: dict = Depends(require_owner),
    conn: sqlite3.Connection = Depends(get_conn),
    clock: Clock = Depends(get_clock),
):
    """Queue one global Vanilla Dream Radio recovery operation (owner-only)."""

    settings = request.app.state.settings
    now_text = to_iso(clock.now()) or ""
    runner = make_runner(settings, getattr(request.app.state, "runtime_runner", None))
    existing = None
    created = None
    affected: list[dict] = []
    # Reconcile/redispatch any stale active operation outside the write
    # transaction so a worker call never holds the platform DB lock.
    station_services.require_current_owner(conn, session["account_id"])
    active = operations.active_platform_operation(
        conn, settings, clock, scope="all_radio", runner=runner
    )
    if active is not None:
        existing = active
    else:
        with db.transaction(conn):
            station_services.require_current_owner(conn, session["account_id"])
            active = operations.active_platform_operation(
                conn,
                settings,
                clock,
                scope="all_radio",
                allow_dispatch=False,
            )
            if active is not None:
                existing = active
            else:
                rows = conn.execute(
                    "SELECT * FROM stations WHERE deleting = 0 AND provision_state = 'ready' "
                    "ORDER BY order_index ASC, created_at ASC, id ASC"
                ).fetchall()
                affected = [
                    {
                        "id": row["id"],
                        "slug": row["slug"],
                        "name": row["name"],
                        "desired_state": row["desired_state"],
                        "maintenance": bool(row["maintenance"]),
                    }
                    for row in rows
                ]
                created = operations.create_operation(
                    conn,
                    clock,
                    scope="all_radio",
                    action="restart",
                    affected_stations=affected,
                    actor_id=session["account_id"],
                    status="queued",
                    current_step="queued",
                )
                db.log_audit(
                    conn,
                    now_text,
                    session["account_id"],
                    "platform.services.radio.restart",
                    None,
                    {
                        "operation_id": created["id"],
                        "affected_count": len(affected),
                    },
                )
    if existing is not None:
        return JSONResponse(
            {
                **existing,
                "reused": True,
                "deduplicated": True,
            },
            status_code=202,
        )
    assert created is not None
    operation_id = created["id"]

    async def _queue_operation() -> None:
        def _dispatch() -> None:
            queue_conn = db.open_db(settings)
            try:
                operations.dispatch_operation(
                    queue_conn,
                    settings,
                    clock,
                    operation_id,
                    runner=runner,
                    initial_only=True,
                )
            finally:
                queue_conn.close()

        await asyncio.to_thread(_dispatch)

    background_tasks.add_task(_queue_operation)
    payload = {
        "operation_id": operation_id,
        "scope": "all_radio",
        "status": "queued",
        "affected_stations": affected,
        "stations": affected,
        "action": "restart",
        "started_at": None,
        "finished_at": None,
        "current_step": "queued",
        "error_id": None,
        "error": None,
        "reused": False,
    }
    return JSONResponse(payload, status_code=202)


@router.get("/api/platform/services/operations/{operation_id}")
def get_platform_operation(
    operation_id: str,
    request: Request,
    session: dict = Depends(require_owner_read),
    conn: sqlite3.Connection = Depends(get_conn),
    clock: Clock = Depends(get_clock),
):
    if not operations.valid_operation_id(operation_id):
        raise ApiError(404, "operation_not_found", "Операция не найдена.")
    settings = request.app.state.settings
    runner = make_runner(settings, getattr(request.app.state, "runtime_runner", None))
    payload = operations.get_operation(
        conn, settings, clock, operation_id, runner=runner
    )
    if payload is None:
        raise ApiError(404, "operation_not_found", "Операция не найдена.")
    return payload


@router.post("/api/platform/stations/{station_id}/services/{action}")
async def station_services_action(
    station_id: str,
    action: str,
    request: Request,
    session: dict = Depends(require_owner),
    conn: sqlite3.Connection = Depends(get_conn),
    clock: Clock = Depends(get_clock),
):
    return await station_services.run_station_service_action(
        request.app, session, conn, clock, station_id, action
    )


# ---------------------------------------------------------------------------
# Backups
# ---------------------------------------------------------------------------


@router.get("/api/platform/backups/policy")
def get_backup_policy(
    request: Request,
    conn: sqlite3.Connection = Depends(get_conn),
    session: dict = Depends(require_owner_read),
):
    payload = backups.policy_payload(conn)
    return {
        **payload,
        "types": [
            {"id": key, "label": BACKUP_TYPE_LABELS[key]} for key in BACKUP_TYPES
        ],
        "disk": _disk_summary(request.app.state.settings, request.app.state.disk_ledger),
    }


@router.put("/api/platform/backups/policy")
async def put_backup_policy(
    request: Request,
    session: dict = Depends(require_owner),
    conn: sqlite3.Connection = Depends(get_conn),
    clock: Clock = Depends(get_clock),
):
    body = await _json_body(request)
    payload = backups.save_policy(conn, clock, body)
    with db.transaction(conn):
        db.log_audit(
            conn,
            to_iso(clock.now()) or "",
            session["account_id"],
            "platform.backups.policy",
            None,
            {"auto_backups": payload["policy"]["auto_backups"]},
        )
    return {
        **payload,
        "types": [{"id": key, "label": BACKUP_TYPE_LABELS[key]} for key in BACKUP_TYPES],
        "disk": _disk_summary(request.app.state.settings, request.app.state.disk_ledger),
    }


@router.get("/api/platform/backups")
def list_backups(
    request: Request,
    station_id: str | None = Query(default=None),
    conn: sqlite3.Connection = Depends(get_conn),
    session: dict = Depends(require_owner_read),
):
    if station_id:
        rows = conn.execute(
            "SELECT * FROM backups WHERE station_id = ? ORDER BY created_at DESC, id DESC",
            (station_id,),
        ).fetchall()
    else:
        rows = conn.execute(
            "SELECT * FROM backups ORDER BY created_at DESC, id DESC"
        ).fetchall()
    items = []
    for row in rows:
        station = get_station_by_id(conn, row["station_id"], include_deleting=True)
        item = backups.backup_payload(row, station)
        item["station"] = (
            {"id": station["id"], "slug": station["slug"], "name": station["name"]}
            if station is not None
            else None
        )
        items.append(item)
    policy_info = backups.policy_payload(conn)
    return {
        "backups": items,
        "items": items,
        "policy": policy_info,
        "next_run_at": policy_info.get("next_run_at"),
        "last_auto_run_at": policy_info.get("last_auto_run_at"),
        "disk": _disk_summary(request.app.state.settings, request.app.state.disk_ledger),
    }


@router.get("/api/platform/backups/estimate")
def estimate_backup_endpoint(
    request: Request,
    station_id: str | None = Query(default=None),
    slug: str | None = Query(default=None),
    type: str = Query(default="settings_data"),
    conn: sqlite3.Connection = Depends(get_conn),
    session: dict = Depends(require_owner_read),
):
    if type not in BACKUP_TYPES:
        raise ApiError(422, "invalid_backup_type", "Недопустимый тип резервной копии.")
    station = None
    if station_id:
        station = get_station_by_id(conn, station_id)
    elif slug:
        station = get_station_by_slug(conn, slug)
    if station is None:
        raise ApiError(404, "station_not_found", "Станция не найдена.")
    estimate = backups.estimate_backup(
        conn,
        request.app.state.settings,
        station,
        type,
        ledger=request.app.state.disk_ledger,
    )
    return {
        "station": {"id": station["id"], "slug": station["slug"], "name": station["name"]},
        "estimate": estimate,
        **estimate,
    }


@router.post("/api/platform/backups")
async def create_backup(
    request: Request,
    session: dict = Depends(require_owner),
    conn: sqlite3.Connection = Depends(get_conn),
):
    body = await _json_body(request)
    station_id = body.get("station_id")
    slug = body.get("slug")
    station = None
    if station_id:
        station = get_station_by_id(conn, str(station_id))
    elif slug:
        station = get_station_by_slug(conn, str(slug))
    if station is None:
        raise ApiError(404, "station_not_found", "Станция не найдена.")
    backup_type = body.get("type", "settings_data")
    manager = request.app.state.backup_manager
    payload = manager.create_record(
        conn,
        station,
        backup_type,
        trigger="manual",
        actor_id=session["account_id"],
    )
    return JSONResponse({"backup": payload}, status_code=202)


@router.post("/api/platform/backups/{backup_id}/cancel")
def cancel_backup(
    backup_id: str,
    request: Request,
    session: dict = Depends(require_owner),
    conn: sqlite3.Connection = Depends(get_conn),
):
    result = request.app.state.backup_manager.cancel(conn, backup_id)
    return result


@router.get("/api/platform/backups/{backup_id}/download")
def download_backup(
    backup_id: str,
    request: Request,
    conn: sqlite3.Connection = Depends(get_conn),
    session: dict = Depends(require_owner_read),
):
    row = conn.execute("SELECT * FROM backups WHERE id = ?", (backup_id,)).fetchone()
    if row is None:
        raise ApiError(404, "backup_not_found", "Резервная копия не найдена.")
    if row["state"] != "success" or not row["file_name"]:
        raise ApiError(409, "backup_not_downloadable", "Файл резервной копии недоступен.")
    path = backups.backup_path(request.app.state.settings, row["file_name"])
    size = path.stat().st_size
    filename = path.name
    settings = request.app.state.settings
    account_id = session["account_id"]

    def _still_owner() -> bool:
        check_conn = db.open_db(settings)
        try:
            account = check_conn.execute(
                "SELECT role, revoked_at FROM accounts WHERE id = ?", (account_id,)
            ).fetchone()
            return bool(
                account is not None
                and account["role"] == "owner"
                and account["revoked_at"] is None
            )
        except sqlite3.Error:
            return False
        finally:
            check_conn.close()

    def _iter_file():
        last_check = time.monotonic()
        if not _still_owner():
            return
        with open(path, "rb") as handle:
            while True:
                chunk = handle.read(backups.CHUNK)
                if not chunk:
                    break
                if time.monotonic() - last_check >= 1.0:
                    last_check = time.monotonic()
                    if not _still_owner():
                        break
                yield chunk

    response = StreamingResponse(_iter_file(), media_type="application/gzip")
    response.headers["Content-Length"] = str(size)
    response.headers["Content-Disposition"] = f'attachment; filename="{filename}"'
    response.headers["Cache-Control"] = "no-store"
    return response


@router.delete("/api/platform/backups/{backup_id}")
def delete_backup(
    backup_id: str,
    request: Request,
    session: dict = Depends(require_owner),
    conn: sqlite3.Connection = Depends(get_conn),
):
    result = request.app.state.backup_manager.delete(conn, backup_id)
    return JSONResponse(result, status_code=202 if result.get("cancelling") else 200)


def _restore_worker(app, backup_id: str, body: dict, actor_id: str):
    settings = app.state.settings
    clock = app.state.clock
    qrng = app.state.qrng
    conn = db.open_db(settings)
    try:
        runner = make_runner(settings, getattr(app.state, "runtime_runner", None))
        result = app.state.backup_manager.restore(
            conn, qrng, runner, backup_id, body, actor_id
        )
        station_row = get_station_by_id(conn, result["restored_station_id"])
        payload = (
            runtime_effective_payload(conn, settings, station_row, qrng)
            if station_row is not None
            else None
        )
        station_info = dict(station_row) if station_row is not None else None
        return result, station_info, payload
    finally:
        conn.close()


@router.post("/api/platform/backups/{backup_id}/restore")
async def restore_backup_endpoint(
    backup_id: str,
    request: Request,
    session: dict = Depends(require_owner),
    conn: sqlite3.Connection = Depends(get_conn),
    clock: Clock = Depends(get_clock),
):
    body = await _json_body(request)
    result, station_info, payload = await asyncio.to_thread(
        _restore_worker, request.app, backup_id, body, session["account_id"]
    )
    if station_info is not None and payload is not None:
        try:
            push = await proxy.push_effective_settings_with_retry(
                request.app, station_info, payload, attempts=4, delay=0.3
            )
            if result.get("runtime", {}).get("error") in (None, "skipped"):
                result["runtime"] = push
            else:
                result["effective_settings_push"] = push
        except Exception:  # noqa: BLE001 - restore itself already succeeded
            result["effective_settings_push"] = {"applied": False, "error": "push_failed"}
    return result


# ---------------------------------------------------------------------------
# Admins, invitations, accounts
# ---------------------------------------------------------------------------


@router.get("/api/platform/admins")
def get_admins(
    conn: sqlite3.Connection = Depends(get_conn),
    clock: Clock = Depends(get_clock),
    session: dict = Depends(require_owner_read),
):
    return accounts.list_admins(conn, clock)


@router.post("/api/platform/invitations", status_code=201)
async def create_invitation_endpoint(
    request: Request,
    session: dict = Depends(require_owner),
    conn: sqlite3.Connection = Depends(get_conn),
    clock: Clock = Depends(get_clock),
):
    body = await _json_body(request)
    invitation, token = accounts.create_invitation(conn, clock, session["account_id"], body)
    links = token_links(
        request.app.state.settings,
        token,
        "invite",
        f"/api/invitations/{token}",
        conn=conn,
    )
    with db.transaction(conn):
        db.log_audit(
            conn,
            to_iso(clock.now()) or "",
            session["account_id"],
            "platform.invitation.create",
            None,
            {"invitation_id": invitation["id"]},
        )
    return {
        "invitation": invitation,
        "token": token,
        "url": links.get("primary"),
        "primary_url": links.get("primary"),
        "reserve_url": links.get("reserve"),
        "expires_at": invitation.get("expires_at"),
        "links": links,
    }


@router.get("/api/platform/invitations")
def list_invitations(
    conn: sqlite3.Connection = Depends(get_conn),
    clock: Clock = Depends(get_clock),
    session: dict = Depends(require_owner_read),
):
    rows = conn.execute(
        "SELECT * FROM invitations ORDER BY created_at DESC, id DESC"
    ).fetchall()
    return {
        "invitations": [accounts.invitation_payload(conn, clock, row) for row in rows]
    }


@router.get("/api/platform/invitations/{invitation_id}")
def get_invitation(
    invitation_id: str,
    conn: sqlite3.Connection = Depends(get_conn),
    clock: Clock = Depends(get_clock),
    session: dict = Depends(require_owner_read),
):
    row = conn.execute(
        "SELECT * FROM invitations WHERE id = ?", (invitation_id,)
    ).fetchone()
    if row is None:
        raise ApiError(404, "invitation_not_found", "Приглашение не найдено.")
    return {"invitation": accounts.invitation_payload(conn, clock, row)}


@router.delete("/api/platform/invitations/{invitation_id}")
def delete_invitation(
    invitation_id: str,
    session: dict = Depends(require_owner),
    conn: sqlite3.Connection = Depends(get_conn),
    clock: Clock = Depends(get_clock),
):
    invitation = accounts.revoke_invitation(conn, clock, invitation_id)
    with db.transaction(conn):
        db.log_audit(
            conn,
            to_iso(clock.now()) or "",
            session["account_id"],
            "platform.invitation.revoke",
            None,
            {"invitation_id": invitation_id},
        )
    return {"ok": True, "invitation": invitation}


@router.patch("/api/platform/accounts/{account_id}")
async def patch_account(
    account_id: str,
    request: Request,
    session: dict = Depends(require_owner),
    conn: sqlite3.Connection = Depends(get_conn),
    clock: Clock = Depends(get_clock),
):
    body = await _json_body(request)
    result = accounts.update_account(
        conn, clock, account_id, body, session["account_id"]
    )
    return {"ok": True, **result}


@router.post("/api/platform/accounts/{account_id}/block")
async def block_account_endpoint(
    account_id: str,
    request: Request,
    session: dict = Depends(require_owner),
    conn: sqlite3.Connection = Depends(get_conn),
    clock: Clock = Depends(get_clock),
):
    body = await _json_body_optional(request)
    return accounts.block_account(
        conn, clock, account_id, body, session["account_id"]
    )


@router.post("/api/platform/accounts/{account_id}/unblock")
async def unblock_account_endpoint(
    account_id: str,
    request: Request,
    session: dict = Depends(require_owner),
    conn: sqlite3.Connection = Depends(get_conn),
    clock: Clock = Depends(get_clock),
):
    body = await _json_body_optional(request)
    return accounts.unblock_account(
        conn, clock, account_id, body, session["account_id"]
    )


@router.delete("/api/platform/accounts/{account_id}")
async def delete_account(
    account_id: str,
    request: Request,
    session: dict = Depends(require_owner),
    conn: sqlite3.Connection = Depends(get_conn),
    clock: Clock = Depends(get_clock),
):
    body = await _json_body_optional(request)
    return accounts.delete_account(
        conn, clock, account_id, body, session["account_id"]
    )


@router.post("/api/platform/accounts/{account_id}/reset-password", status_code=201)
def create_password_reset_endpoint(
    account_id: str,
    request: Request,
    session: dict = Depends(require_owner),
    conn: sqlite3.Connection = Depends(get_conn),
    clock: Clock = Depends(get_clock),
):
    row = accounts.account_row_by_id(conn, account_id)
    if row is None:
        raise ApiError(404, "account_not_found", "Аккаунт не найден.")
    if row["revoked_at"]:
        raise ApiError(409, "account_blocked", "Аккаунт заблокирован.")
    reset, token = accounts.create_password_reset(
        conn, clock, row, session["account_id"]
    )
    links = token_links(
        request.app.state.settings,
        token,
        "reset",
        f"/api/password-reset/{token}",
        conn=conn,
    )
    with db.transaction(conn):
        db.log_audit(
            conn,
            to_iso(clock.now()) or "",
            session["account_id"],
            "platform.account.reset.create",
            None,
            {"account_id": account_id},
        )
    return {
        "ok": True,
        "reset": reset,
        "username": row["username"],
        "token": token,
        "url": links.get("primary"),
        "primary_url": links.get("primary"),
        "reserve_url": links.get("reserve"),
        "expires_at": reset.get("expires_at"),
        "links": links,
    }
