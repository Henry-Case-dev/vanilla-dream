"""Platform-global AcoustID configuration, inheritance and credential resolution.

Raw provider keys are encrypted at rest with the existing platform secret and
are only returned to a station runtime over the per-station authenticated
internal credentials endpoint; they are never returned by owner/station APIs
or written to logs/audit details.
"""

from __future__ import annotations

import json
import logging
import sqlite3
from datetime import datetime

from app.config import Settings as StationSettings  # noqa: F401 - typing only
from app.util import ApiError, Clock, to_iso

from . import db
from .crypto import decrypt_secret, encrypt_secret, load_platform_secret

LOGGER = logging.getLogger("vdradio.platform.enrichment")

SETTING_AUTO = "enrichment_auto_enabled"
SETTING_AUDIO = "enrichment_audio_recognition_enabled"
SETTING_INHERIT = "enrichment_inherit_user_key"
SETTING_EPOCH = "enrichment_config_epoch"
SETTING_GLOBAL_USER_KEY = "enrichment_global_user_key_encrypted"


def _bool_setting(conn, key: str, default: bool = True) -> bool:
    raw = db.get_setting(conn, key)
    if raw is None:
        return default
    return str(raw).strip().lower() in ("1", "true", "yes", "on")


def _epoch(conn) -> int:
    try:
        return int(db.get_setting(conn, SETTING_EPOCH, "0") or 0)
    except (TypeError, ValueError):
        return 0


def bump_global_epoch(conn, now: datetime) -> int:
    value = _epoch(conn) + 1
    db.set_setting(conn, SETTING_EPOCH, str(value), to_iso(now) or "")
    return value


def _app_key(settings) -> str:
    return str(getattr(settings, "acoustid_app_key", "") or "")


def _encrypt(settings, value: str) -> str:
    if not value:
        return ""
    return encrypt_secret(load_platform_secret(settings), value)


def _decrypt(settings, token: str | None) -> str:
    if not token:
        return ""
    try:
        return decrypt_secret(load_platform_secret(settings), str(token))
    except Exception:  # noqa: BLE001 - unreadable secret means unavailable
        return ""


def get_global_user_key(conn, settings) -> str:
    row = db.get_setting(conn, SETTING_GLOBAL_USER_KEY)
    if row:
        decrypted = _decrypt(settings, row)
        if decrypted:
            return decrypted
        return ""
    # Optional environment seed for isolated/standalone deployments.
    return str(getattr(settings, "acoustid_user_key", "") or "")


def global_state(conn, settings) -> dict:
    auto_enabled = _bool_setting(conn, SETTING_AUTO, True)
    audio_enabled = _bool_setting(conn, SETTING_AUDIO, True)
    inherit_stored = _bool_setting(conn, SETTING_INHERIT, True)
    confirmed = bool(getattr(settings, "acoustid_inheritance_confirmed", False))
    app_key = _app_key(settings)
    user_key = get_global_user_key(conn, settings)
    inherit_effective = bool(inherit_stored and confirmed and user_key and auto_enabled)
    if not inherit_stored:
        inheritance_status = "disabled"
    elif not confirmed:
        inheritance_status = "unconfirmed"
    elif not user_key:
        inheritance_status = "no_key"
    else:
        inheritance_status = "available"
    epoch = _epoch(conn)
    return {
        "auto_enabled": auto_enabled,
        "audio_recognition_enabled": audio_enabled,
        "inherit_user_key": inherit_stored,
        "inherit_user_key_effective": inherit_effective,
        "inheritance_confirmed": confirmed,
        "inheritance_status": inheritance_status,
        "app_key_configured": bool(app_key),
        "global_user_key_configured": bool(user_key),
        "user_key_configured": bool(user_key),
        "audio_available": bool(audio_enabled and app_key and inherit_effective),
        "config_epoch": str(epoch),
        "_app_key": app_key,
        "_user_key": user_key,
    }


def public_global_state(conn, settings) -> dict:
    state = global_state(conn, settings)
    return {key: value for key, value in state.items() if not key.startswith("_")}


def _station_enrichment_flags(row) -> tuple[bool, bool, bool]:
    keys = row.keys() if hasattr(row, "keys") else []
    auto = bool(int(row["enrichment_auto_enabled"])) if "enrichment_auto_enabled" in keys and row["enrichment_auto_enabled"] is not None else True
    audio = bool(int(row["enrichment_audio_enabled"])) if "enrichment_audio_enabled" in keys and row["enrichment_audio_enabled"] is not None else True
    inherit = bool(int(row["enrichment_inherit_key"])) if "enrichment_inherit_key" in keys and row["enrichment_inherit_key"] is not None else True
    return auto, audio, inherit


def station_own_key_state(conn, settings, station_row) -> tuple[bool, str]:
    keys = station_row.keys() if hasattr(station_row, "keys") else []
    if "acoustid_user_key_encrypted" not in keys:
        return False, ""
    token = station_row["acoustid_user_key_encrypted"]
    if not token:
        return False, ""
    return True, _decrypt(settings, token)


def station_own_user_key(conn, settings, station_row) -> str:
    _configured, key = station_own_key_state(conn, settings, station_row)
    return key


def station_view(conn, settings, station_row) -> dict:
    state = global_state(conn, settings)
    station_auto, station_audio, station_inherit = _station_enrichment_flags(station_row)
    own_key = station_own_user_key(conn, settings, station_row)
    own_configured, _own_key = station_own_key_state(conn, settings, station_row)
    inherit_effective = bool(
        station_inherit
        and state["inherit_user_key_effective"]
    )
    if own_configured:
        key_source = "own"
        key_status = "own"
    elif inherit_effective:
        key_source = "inherited"
        key_status = "inherited"
    else:
        key_source = "none"
        key_status = "not_connected"
    station_epoch = 0
    try:
        if hasattr(station_row, "keys") and "enrichment_config_epoch" in station_row.keys():
            station_epoch = int(station_row["enrichment_config_epoch"] or 0)
    except (KeyError, TypeError, ValueError):
        station_epoch = 0
    config_epoch = f"{state['config_epoch']}:{station_epoch}"
    auto_enabled = bool(state["auto_enabled"] and station_auto)
    audio_enabled = bool(state["audio_recognition_enabled"] and station_audio)
    audio_available = bool(
        audio_enabled
        and state["app_key_configured"]
        and (bool(own_key) if own_configured else inherit_effective)
    )
    return {
        "station_auto_enabled": station_auto,
        "station_audio_enabled": station_audio,
        "station_inherit_key": station_inherit,
        "inherit_user_key": station_inherit,
        "user_key_configured": own_configured,
        "station": {
            "auto_enabled": station_auto,
            "audio_recognition_enabled": station_audio,
            "inherit_user_key": station_inherit,
        },
        "effective": {
            "auto_enabled": auto_enabled,
            "audio_recognition_enabled": audio_enabled,
            "inheritance_effective": inherit_effective,
            "key_status": key_status,
            "audio_available": audio_available,
            "config_epoch": config_epoch,
        },
        "own_key_configured": own_configured,
        "key_mode": "own" if own_configured else ("inherit" if station_inherit else "none"),
        "key_source": key_source,
        "key_status": key_status,
        "global_auto_enabled": bool(state["auto_enabled"]),
        "global_audio_enabled": bool(state["audio_recognition_enabled"]),
        "inherit_global": bool(state["inherit_user_key"]),
        "inherit_user_key_effective": bool(state["inherit_user_key_effective"]),
        "inheritance_confirmed": bool(state["inheritance_confirmed"]),
        "inheritance_status": state["inheritance_status"],
        "inheritance_effective": inherit_effective,
        "global_user_key_configured": bool(state["global_user_key_configured"]),
        "app_key_configured": bool(state["app_key_configured"]),
        "auto_enabled": auto_enabled,
        "audio_recognition_enabled": audio_enabled,
        "audio_available": audio_available,
        "config_epoch": config_epoch,
    }


def resolve_credentials(conn, settings, station_row) -> dict:
    view = station_view(conn, settings, station_row)
    state = global_state(conn, settings)
    own_configured, own_key = station_own_key_state(conn, settings, station_row)
    if own_configured:
        user_key = own_key
        key_source = "own"
    elif view["inheritance_effective"]:
        user_key = state["_user_key"]
        key_source = "inherited"
    else:
        user_key = ""
        key_source = "none"
    return {
        "ok": True,
        "station_id": station_row["id"],
        "config_epoch": view["config_epoch"],
        "app_key": state["_app_key"],
        "user_key": user_key,
        "key_source": key_source,
        "station_auto_enabled": view["station_auto_enabled"],
        "station_audio_enabled": view["station_audio_enabled"],
        "station_inherit_key": view["station_inherit_key"],
        "global_auto_enabled": view["global_auto_enabled"],
        "global_audio_enabled": view["global_audio_enabled"],
        "inherit_global": view["inherit_global"],
        "inheritance_confirmed": view["inheritance_confirmed"],
        "inheritance_effective": view["inheritance_effective"],
        "global_user_key_configured": view["global_user_key_configured"],
        "own_key_configured": bool(own_configured),
        "app_key_configured": bool(state["_app_key"]),
        "audio_recognition_enabled": view["audio_recognition_enabled"],
        "audio_available": bool(user_key and state["_app_key"] and view["audio_recognition_enabled"]),
    }


def validate_user_key(value) -> str:
    if not isinstance(value, str):
        raise ApiError(422, "invalid_acoustid_key", "Некорректный ключ AcoustID.")
    text = value.strip()
    if not text:
        raise ApiError(
            422,
            "acoustid_key_missing",
            "Введите ключ AcoustID.",
            {"user_key": "Обязательное поле."},
        )
    if len(text) > 256 or any(ord(ch) < 32 for ch in text):
        raise ApiError(422, "invalid_acoustid_key", "Ключ AcoustID слишком длинный.")
    return text


def update_global_settings(conn, settings, clock: Clock, body: dict, actor_id: str) -> dict:
    if not isinstance(body, dict):
        raise ApiError(422, "invalid_body", "Некорректный запрос.")
    allowed = {
        "auto_enabled",
        "audio_recognition_enabled",
        "inherit_user_key",
        "revision",
        "config_epoch",
    }
    unknown = sorted(set(body) - allowed)
    if unknown:
        raise ApiError(
            422,
            "unknown_setting",
            "Неизвестный параметр настроек.",
            {key: "Неизвестный параметр." for key in unknown},
        )
    current_epoch = _epoch(conn)
    expected = body.get("config_epoch", body.get("revision"))
    if expected is not None and str(expected) != str(current_epoch):
        raise ApiError(
            409,
            "revision_conflict",
            "Настройки поиска уже изменились. Обновите форму.",
            extra={"current": public_global_state(conn, settings)},
        )
    values: dict[str, str] = {}
    for key in ("auto_enabled", "audio_recognition_enabled", "inherit_user_key"):
        if key in body:
            value = body[key]
            if isinstance(value, bool):
                values[key] = "1" if value else "0"
            elif isinstance(value, int) and value in (0, 1):
                values[key] = "1" if value else "0"
            else:
                raise ApiError(422, "invalid_setting", "Некорректное значение переключателя.")
    mapping = {
        "auto_enabled": SETTING_AUTO,
        "audio_recognition_enabled": SETTING_AUDIO,
        "inherit_user_key": SETTING_INHERIT,
    }
    now_text = to_iso(clock.now()) or ""
    with db.transaction(conn):
        for key, value in values.items():
            db.set_setting(conn, mapping[key], value, now_text)
        bump_global_epoch(conn, clock.now())
        db.log_audit(
            conn,
            now_text,
            actor_id,
            "platform.enrichment.update",
            None,
            {"fields": sorted(values.keys())},
        )
    return public_global_state(conn, settings)


def set_global_user_key(conn, settings, clock: Clock, value: str, actor_id: str) -> None:
    key = validate_user_key(value)
    now_text = to_iso(clock.now()) or ""
    with db.transaction(conn):
        db.set_setting(conn, SETTING_GLOBAL_USER_KEY, _encrypt(settings, key), now_text)
        bump_global_epoch(conn, clock.now())
        db.log_audit(
            conn,
            now_text,
            actor_id,
            "platform.enrichment.user_key.update",
            None,
            {"configured": True},
        )


def clear_global_user_key(conn, clock: Clock, actor_id: str) -> None:
    now_text = to_iso(clock.now()) or ""
    with db.transaction(conn):
        db.delete_setting(conn, SETTING_GLOBAL_USER_KEY)
        bump_global_epoch(conn, clock.now())
        db.log_audit(
            conn,
            now_text,
            actor_id,
            "platform.enrichment.user_key.clear",
            None,
            {},
        )


def key_format_check(value) -> dict:
    try:
        key = validate_user_key(value)
    except ApiError as exc:
        return {
            "ok": False,
            "format_valid": False,
            "online_checked": False,
            "saved": False,
            "message": exc.message,
        }
    return {
        "ok": True,
        "format_valid": True,
        "online_checked": False,
        "saved": False,
        "message": "Формат ключа корректен. Онлайн-проверка не выполнялась.",
    }


def aggregate_diagnostics(conn, settings) -> dict:
    stations = conn.execute(
        "SELECT * FROM stations WHERE deleting = 0 AND provision_state = 'ready' "
        "ORDER BY order_index ASC, created_at ASC, id ASC"
    ).fetchall()
    totals = {
        "stations": len(stations),
        "proposals_open": 0,
        "proposal_tracks_total": 0,
        "jobs_queued": 0,
        "jobs_processing": 0,
        "jobs_deferred": 0,
        "jobs_error": 0,
        "jobs_complete": 0,
        "jobs_no_match": 0,
    }
    per_station = []
    for row in stations:
        entry = {
            "station_id": row["id"],
            "slug": row["slug"],
            "name": row["name"],
            "available": True,
            "proposals_open": 0,
            "proposal_tracks_total": 0,
            "jobs_queued": 0,
            "jobs_processing": 0,
            "jobs_deferred": 0,
            "jobs_error": 0,
            "last_search_at": None,
        }
        from .registry import station_dir

        db_path = station_dir(settings, row["id"]) / "app.db"
        station_conn = None
        try:
            if not db_path.is_file():
                entry["available"] = False
                per_station.append(entry)
                continue
            station_conn = db.read_only_connection(db_path)
            station_conn.row_factory = sqlite3.Row
            tables = {
                r[0]
                for r in station_conn.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table'"
                ).fetchall()
            }
            if "enrichment_proposals" in tables:
                entry["proposals_open"] = int(
                    station_conn.execute(
                        "SELECT COUNT(*) FROM enrichment_proposals WHERE state = 'open'"
                    ).fetchone()[0]
                    or 0
                )
                entry["proposal_tracks_total"] = int(
                    station_conn.execute(
                        "SELECT COUNT(DISTINCT track_id) FROM enrichment_proposals WHERE state = 'open'"
                    ).fetchone()[0]
                    or 0
                )
            if "enrichment_jobs" in tables:
                for state, key in (
                    ("queued", "jobs_queued"),
                    ("processing", "jobs_processing"),
                    ("leased", "jobs_processing"),
                    ("staging", "jobs_processing"),
                    ("deferred", "jobs_deferred"),
                    ("error", "jobs_error"),
                ):
                    entry[key] += int(
                        station_conn.execute(
                            "SELECT COUNT(*) FROM enrichment_jobs WHERE state = ?", (state,)
                        ).fetchone()[0]
                        or 0
                    )
            if "enrichment_state" in tables:
                row_at = station_conn.execute(
                    "SELECT MAX(last_search_at) FROM enrichment_state"
                ).fetchone()[0]
                entry["last_search_at"] = row_at
        except Exception:  # noqa: BLE001 - diagnostics are best effort, no paths leak
            entry["available"] = False
        finally:
            if station_conn is not None:
                try:
                    station_conn.close()
                except Exception:  # noqa: BLE001
                    pass
        for key in (
            "proposals_open",
            "proposal_tracks_total",
            "jobs_queued",
            "jobs_processing",
            "jobs_deferred",
            "jobs_error",
        ):
            totals[key] += int(entry.get(key, 0) or 0)
        per_station.append(entry)
    return {"totals": totals, "stations": per_station}
