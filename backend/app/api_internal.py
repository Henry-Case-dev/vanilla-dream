"""Internal engine callback endpoints (token protected, localhost only)."""

from __future__ import annotations

import asyncio
import dataclasses
import hashlib
import hmac
import json
import re
import sqlite3
import time
from pathlib import Path

from fastapi import APIRouter, Depends, Request

from . import __version__, db, queue_engine, randomness, scheduler
from .auth import get_conn
from .config import DEFAULT_BITRATE, SUPPORTED_BITRATES
from .models import TRANSITIONS
from .util import ApiError, epoch_to_dt, escape_liq_string, write_existing_text_in_place

router = APIRouter(prefix="/api/internal", tags=["internal"])

LOCAL_HOSTS = {"127.0.0.1", "::1", "localhost", "testclient"}
PLATFORM_TOKEN_HEADER = "X-VD-Platform-Token"
UNKNOWN_POSITION_WARNING_INTERVAL = 300.0
UNKNOWN_POSITION_WARNING_LIMIT = 1024


def _require_token(request: Request) -> None:
    expected = request.app.state.settings.internal_token
    provided = request.headers.get("X-Internal-Token") or ""
    if not expected or not provided or not hmac.compare_digest(provided, expected):
        raise ApiError(403, "forbidden", "Неверный внутренний токен.")


def _require_local(request: Request) -> None:
    host = request.client.host if request.client else ""
    headers = getattr(request, "headers", {})
    if headers.get("X-Forwarded-For"):
        raise ApiError(404, "not_found", "Не найдено.")
    if host not in LOCAL_HOSTS:
        raise ApiError(404, "not_found", "Не найдено.")


@router.post("/engine/track-start")
async def engine_track_start(request: Request, conn: sqlite3.Connection = Depends(get_conn)):
    _require_local(request)
    _require_token(request)
    form = await request.form()
    settings = request.app.state.settings
    file_value = form.get("f")
    position_id = ""
    if file_value:
        # Accept either the path alone or a full `<id>\t<path>` engine line.
        link = Path(str(file_value).split("\t")[-1])
        try:
            in_link_dir = link.is_absolute() and link.parent.resolve() == Path(
                settings.queue_link_dir
            ).resolve()
        except OSError:
            in_link_dir = False
        if not in_link_dir:
            raise ApiError(422, "invalid_engine_path", "Недопустимый путь очереди движка.")
        position_id = link.stem
    if not position_id:
        # Defensive legacy support for the form field used before symlinks.
        position_id = str(form.get("vd") or "")
    now = request.app.state.clock.now()
    started_at = epoch_to_dt(form.get("ts"))
    if started_at is None:
        raise ApiError(422, "invalid_timestamp", "Не удалось прочитать время начала трека.")
    warn_state = getattr(request.app.state, "unknown_position_warnings", None)
    if warn_state is None:
        warn_state = {}
        request.app.state.unknown_position_warnings = warn_state
    result = await asyncio.to_thread(
        _handle_with_retry, conn, settings, position_id, started_at, now, warn_state
    )
    request.app.state.scheduler.wake()
    # An unknown position means the callback arrived before the backend can
    # correlate it, or it belongs to a discarded/replaced engine generation.
    # Returning 200 here would let Liquidsoap drop the only real start event.
    # A retryable 5xx keeps the original timestamp intact; the engine retries a
    # bounded number of times and then logs the unresolved event.
    if result.get("status") == "unknown":
        raise ApiError(
            503,
            "unknown_engine_position",
            "Позиция движка ещё не известна. Повторите отправку.",
        )
    return {"status": result.get("status", "ok"), "track_id": result.get("track_id")}


def _position_exists(conn: sqlite3.Connection, position_id: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM queue_positions WHERE id = ?", (position_id,)
    ).fetchone()
    return row is not None


def _remember_position(state: dict | None, position_id: str, now_mono: float) -> None:
    if state is None:
        return
    if len(state) >= UNKNOWN_POSITION_WARNING_LIMIT:
        oldest = min(state, key=state.get)
        state.pop(oldest, None)
    state[position_id] = now_mono


def _warn_unknown_once(
    state: dict | None,
    conn: sqlite3.Connection,
    position_id: str,
    now_mono: float,
) -> None:
    """Log an unknown position once per warning window instead of per retry."""

    if state is not None:
        previous = state.get(position_id)
        if previous is not None and now_mono - previous < UNKNOWN_POSITION_WARNING_INTERVAL:
            return
    db.log_event(
        conn,
        "warning",
        "engine",
        "Движок сообщил о неизвестной позиции",
        {"position_id": position_id},
    )
    conn.commit()
    _remember_position(state, position_id, now_mono)


def _handle_with_retry(
    conn,
    settings,
    position_id,
    started_at,
    now,
    warn_state: dict | None = None,
):
    result = None
    last_error: Exception | None = None
    for delay in (0.0, 0.05, 0.15, 0.4):
        if delay:
            time.sleep(delay)
        try:
            if not (
                _position_exists(conn, position_id)
                or queue_engine.position_recoverable_by_correlation(
                    conn, position_id, now
                )
            ):
                # The queue engine would log this identical warning on every
                # retry. Deduplicate it here before returning the retryable 503.
                _warn_unknown_once(warn_state, conn, position_id, time.monotonic())
                return {"status": "unknown", "track_id": None}
            # Remember the successful/known attempt so a race that deletes the
            # row immediately afterwards cannot produce a second warning burst.
            _remember_position(warn_state, position_id, time.monotonic())
            result = queue_engine.handle_track_start(
                conn, settings, position_id, started_at, now
            )
            break
        except sqlite3.OperationalError as exc:
            if "locked" not in str(exc).lower() and "busy" not in str(exc).lower():
                raise
            try:
                conn.rollback()
            except sqlite3.Error:
                pass
            last_error = exc
    if result is None:
        raise ApiError(
            503,
            "engine_callback_busy",
            "Не удалось сохранить событие движка. Повторите отправку.",
        ) from last_error
    return result

@router.get("/health")
def internal_health(request: Request):
    _require_local(request)
    return {"status": "ok"}


# ---------------------------------------------------------------------------
# Platform gateway service endpoints (shared token, loopback peer)
# ---------------------------------------------------------------------------


def _require_platform_service(request: Request) -> None:
    settings = request.app.state.settings
    expected = str(getattr(settings, "platform_internal_token", "") or "")
    provided = request.headers.get(PLATFORM_TOKEN_HEADER) or ""
    if (
        not expected
        or not provided
        or not hmac.compare_digest(provided.encode("utf-8"), expected.encode("utf-8"))
    ):
        raise ApiError(403, "forbidden", "Неверный служебный токен платформы.")
    host = request.client.host if request.client else ""
    if host not in LOCAL_HOSTS:
        raise ApiError(404, "not_found", "Не найдено.")
    configured_station = str(getattr(settings, "station_id", "") or "")
    header_station = request.headers.get("X-VD-Station-Id") or ""
    if configured_station and header_station and header_station != configured_station:
        raise ApiError(
            403,
            "forbidden",
            "Служебный токен платформы не соответствует станции.",
        )


def _platform_payload(body: dict) -> dict:
    payload = dict(body)
    for key in ("effective", "settings", "values"):
        nested = body.get(key)
        if isinstance(nested, dict):
            payload = {**payload, **nested}
    return payload


def _parse_effective_bitrate(payload: dict) -> int | None:
    if "bitrate" not in payload:
        return None
    raw = payload["bitrate"]
    if raw is None or raw == "":
        return DEFAULT_BITRATE
    if isinstance(raw, bool):
        raise ApiError(422, "invalid_bitrate", "Битрейт должен быть числом.")
    try:
        bitrate = int(raw)
    except (TypeError, ValueError):
        raise ApiError(422, "invalid_bitrate", "Битрейт должен быть числом.")
    if bitrate not in SUPPORTED_BITRATES:
        raise ApiError(
            422,
            "invalid_bitrate",
            "Недопустимый битрейт. Доступны: "
            + ", ".join(str(value) for value in SUPPORTED_BITRATES)
            + " кбит/с.",
            {"bitrate": "Недопустимое значение."},
        )
    return bitrate


def _parse_effective_timezone(payload: dict) -> str | None:
    if "timezone" not in payload and "schedule_timezone" not in payload:
        return None
    raw = payload.get("timezone")
    if raw is None:
        raw = payload.get("schedule_timezone")
    if raw is None or str(raw).strip() == "":
        raw = db.DEFAULT_SETTINGS["timezone"]
    timezone_name = str(raw).strip()
    if not scheduler.valid_timezone(timezone_name):
        raise ApiError(
            422,
            "invalid_timezone",
            "Неизвестный часовой пояс.",
            {"timezone": "Выберите пояс из списка IANA."},
        )
    return timezone_name


def _parse_effective_transition(payload: dict) -> str | None:
    if "default_transition" not in payload and "transition" not in payload:
        return None
    raw = payload.get("default_transition")
    if raw is None:
        raw = payload.get("transition")
    transition = str(raw or "after_track").strip()
    if transition not in TRANSITIONS:
        raise ApiError(422, "invalid_transition", "Недопустимый режим перехода.")
    return transition


def _parse_effective_slug(payload: dict) -> str | None:
    if "slug" not in payload or payload.get("slug") is None:
        return None
    slug = str(payload.get("slug") or "").strip()
    if not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,30}[a-z0-9])?", slug):
        raise ApiError(422, "invalid_slug", "Недопустимый адрес станции.")
    return slug


def _parse_effective_metadata(payload: dict) -> dict[str, str]:
    values: dict[str, str] = {}
    name_value = payload.get("name", payload.get("station_name"))
    if "name" in payload or "station_name" in payload:
        name = str(name_value or "").strip()
        if not name:
            raise ApiError(
                422,
                "invalid_station_name",
                "Укажите название станции.",
                {"station_name": "Обязательное поле."},
            )
        if len(name) > 100:
            raise ApiError(422, "invalid_station_name", "Название станции слишком длинное.")
        values["station_name"] = name
    if "description" in payload or "station_description" in payload:
        description = str(
            payload.get("description", payload.get("station_description")) or ""
        ).strip()
        if len(description) > 300:
            raise ApiError(422, "invalid_station_description", "Описание слишком длинное.")
        values["station_description"] = description
    if "genre" in payload or "station_genre" in payload:
        genre = str(payload.get("genre", payload.get("station_genre")) or "").strip()
        if len(genre) > 60:
            raise ApiError(422, "invalid_station_genre", "Жанр слишком длинный.")
        values["station_genre"] = genre
    if "stream_name" in payload:
        stream_name = str(payload.get("stream_name") or "").strip()
        if len(stream_name) > 100:
            raise ApiError(422, "invalid_stream_name", "Название в потоке слишком длинное.")
        values["_platform_stream_name"] = stream_name
    return values


def _station_anu_marker_id(value: str) -> str:
    """Domain-separated local marker id; never a raw provider/key digest."""

    return hashlib.sha256(
        ("vd-station-anu-marker:" + str(value or "")).encode("utf-8")
    ).hexdigest()


def _platform_anu_marker(
    *,
    mode: str | None,
    raw_key: str | None,
    status_enabled: bool | None,
    has_own_key: bool,
    nested_digest: str,
    revision,
    station_id: str,
    flat_key_supplied: bool,
) -> str:
    """Return a non-secret local marker for the platform-selected ANU config.

    The platform gateway owns the real ANU keys and chooses the effective key
    for this station from the verified per-station token. The station only needs
    an opaque, non-reversible identity to drive buffer generations, so no raw
    gateway key is stored in the station DB or sent back to the platform.
    """

    own_mode = bool(mode in ("own", "station", "custom") or has_own_key)
    if raw_key is not None:
        if raw_key == "":
            return ""
        digest = _station_anu_marker_id(raw_key)
        if own_mode:
            prefix = "platform-own"
        elif mode in ("inherit", "global", "shared"):
            prefix = "platform-shared"
        elif mode is None and not flat_key_supplied:
            prefix = "platform-own"
        else:
            prefix = "platform-shared"
        return f"{prefix}:{digest}"
    if status_enabled is False:
        return ""
    if status_enabled is True:
        prefix = "platform-own" if own_mode else "platform-shared"
        parts: list[str] = []
        if nested_digest:
            # The gateway sends an already-opaque key identifier (never the
            # raw provider-key SHA-256); persist it as the marker identity.
            parts.append(nested_digest)
        elif own_mode and revision not in (None, ""):
            parts.append(f"rev-{revision}")
        if not parts:
            parts.append(station_id or "status")
        return prefix + ":" + ":".join(parts)
    if mode is not None:
        # A mode without key/status must not leave a stale key active.
        return ""
    return ""


def _parse_effective_anu(
    payload: dict,
) -> tuple[bool, str | None, str | None, str | None]:
    """Parse optional effective ANU config into a non-secret marker only."""

    present = False
    mode: str | None = None
    api_url: str | None = None
    raw_key: str | None = None
    status_enabled: bool | None = None
    nested_digest = ""
    has_own_key = False
    flat_key_supplied = False

    flat_mode = payload.get("anu_mode") if "anu_mode" in payload else None
    flat_key_field = (
        "anu_key"
        if "anu_key" in payload
        else ("anu_api_key" if "anu_api_key" in payload else None)
    )
    nested_present = "anu" in payload or "anu_config" in payload
    if (
        flat_key_field is None
        and not nested_present
        and "key" in payload
        and (flat_mode is not None or payload.get("mode") is not None)
    ):
        flat_key_field = "key"
        if flat_mode is None and payload.get("mode") is not None:
            flat_mode = payload.get("mode")
    if flat_mode is not None or flat_key_field is not None or nested_present:
        present = True
    if flat_mode is not None:
        mode = str(flat_mode).strip().lower() or "none"
    if flat_key_field is not None:
        raw_key = str(payload[flat_key_field] or "").strip()
        flat_key_supplied = True
    if nested_present:
        nested = payload["anu"] if "anu" in payload else payload["anu_config"]
        if nested is None:
            mode = mode or "none"
            if raw_key is None:
                raw_key = ""
        elif isinstance(nested, dict):
            if nested.get("mode") is not None:
                mode = str(nested["mode"]).strip().lower() or "none"
            if nested.get("key_digest") is not None:
                nested_digest = str(nested.get("key_digest") or "")
            has_own_key = bool(nested.get("has_own_key"))
            key_field = next(
                (
                    field
                    for field in ("key", "api_key", "effective_key", "anu_key")
                    if field in nested
                ),
                None,
            )
            if key_field is not None:
                raw_key = str(nested[key_field] or "").strip()
            else:
                if "configured" in nested:
                    status_enabled = bool(nested.get("configured"))
                elif "has_key" in nested:
                    status_enabled = bool(nested.get("has_key"))
            if nested.get("api_url"):
                api_url = str(nested["api_url"]).strip()
        else:
            raise ApiError(422, "invalid_anu", "Некорректная конфигурация ANU.")

    if mode is not None:
        allowed = {
            "inherit",
            "global",
            "own",
            "station",
            "none",
            "disabled",
            "shared",
            "custom",
        }
        if mode not in allowed:
            raise ApiError(422, "invalid_anu_mode", "Недопустимый режим ANU.")
    if raw_key is not None and len(raw_key) > 512:
        raise ApiError(422, "invalid_anu_key", "Ключ ANU слишком длинный.")
    if api_url is not None and not re.match(r"^https?://[^\s]+$", api_url):
        raise ApiError(422, "invalid_anu_url", "Некорректный адрес ANU.")
    marker = (
        _platform_anu_marker(
            mode=mode,
            raw_key=raw_key,
            status_enabled=status_enabled,
            has_own_key=has_own_key,
            nested_digest=nested_digest,
            revision=payload.get("revision"),
            station_id=str(payload.get("station_id") or ""),
            flat_key_supplied=flat_key_supplied,
        )
        if present
        else ""
    )
    return present, mode, marker, api_url


async def _read_json_object(request: Request) -> dict:
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001 - malformed client JSON
        raise ApiError(400, "invalid_body", "Некорректный запрос.")
    if not isinstance(body, dict):
        raise ApiError(400, "invalid_body", "Некорректный запрос.")
    return body


@router.post("/platform/effective-settings")
@router.post("/station/effective-settings", include_in_schema=False)
async def platform_effective_settings(
    request: Request, conn: sqlite3.Connection = Depends(get_conn)
):
    """Apply gateway-computed effective station settings.

    The gateway owns inheritance/override resolution and sends the effective
    values. This endpoint never changes the active playlist, shuffle or repeat
    state. A bitrate change while playing writes the encoder config and marks
    that an engine restart is required; the gateway decides when to restart the
    station unit.
    """

    _require_platform_service(request)
    body = await _read_json_object(request)
    payload = _platform_payload(body)
    state = request.app.state
    configured_station_id = str(getattr(state.settings, "station_id", "") or "")
    payload_station_id = payload.get("station_id")
    if (
        configured_station_id
        and payload_station_id not in (None, "")
        and str(payload_station_id) != configured_station_id
    ):
        raise ApiError(
            403,
            "forbidden",
            "Служебный токен платформы не соответствует станции.",
        )
    bitrate = _parse_effective_bitrate(payload)
    timezone_name = _parse_effective_timezone(payload)
    transition = _parse_effective_transition(payload)
    metadata = _parse_effective_metadata(payload)
    slug_update = _parse_effective_slug(payload)
    anu_present, anu_mode, anu_key, anu_url = _parse_effective_anu(payload)
    enrichment_payload = payload.get("enrichment") if isinstance(payload.get("enrichment"), dict) else None
    settings = state.settings
    replace_preview: dict = {}
    if slug_update is not None and slug_update != settings.station_slug:
        replace_preview["station_slug"] = slug_update
    if "public_base_url" in payload and payload.get("public_base_url"):
        replace_preview["public_base_url"] = str(payload["public_base_url"])
        origins_value = payload.get("public_origins")
        if isinstance(origins_value, (list, tuple)) and origins_value:
            replace_preview["public_origins"] = tuple(
                str(origin) for origin in origins_value if str(origin).strip()
            )
        try:
            dataclasses.replace(settings, **replace_preview)
        except ValueError:
            raise ApiError(
                422,
                "invalid_public_url",
                "Некорректный публичный адрес станции.",
                {"public_base_url": "Недопустимый адрес."},
            )
    now = state.clock.now()
    previous = db.all_settings(conn, include_internal=True)
    changed: list[str] = []
    updates: dict[str, str] = {}
    bitrate_changed = False

    if bitrate is not None:
        updates["bitrate"] = str(bitrate)
        if previous.get("bitrate", str(DEFAULT_BITRATE)) != str(bitrate):
            bitrate_changed = True
            changed.append("bitrate")
        if bitrate_changed or not settings.encoder_file.exists():
            try:
                write_existing_text_in_place(
                    settings.encoder_file, f"encoder_bitrate = {int(bitrate)}\n"
                )
            except OSError:
                raise ApiError(
                    500,
                    "engine_config_write_failed",
                    "Не удалось записать конфигурацию движка. Изменения не сохранены.",
                )
    if timezone_name is not None:
        updates["timezone"] = timezone_name
        if previous.get("timezone", db.DEFAULT_SETTINGS["timezone"]) != timezone_name:
            changed.append("timezone")
    if transition is not None:
        updates["default_transition"] = transition
        if (
            previous.get("default_transition", db.DEFAULT_SETTINGS["default_transition"])
            != transition
        ):
            changed.append("default_transition")
    if slug_update is not None:
        if previous.get("_platform_station_slug", "") != slug_update:
            changed.append("slug")
        updates["_platform_station_slug"] = slug_update
    if "public_base_url" in replace_preview:
        updates["public_base_url"] = replace_preview["public_base_url"]
        if previous.get("public_base_url", "") != replace_preview["public_base_url"]:
            changed.append("public_base_url")
    if "public_origins" in replace_preview:
        updates["_platform_public_origins"] = json.dumps(
            list(replace_preview["public_origins"]), ensure_ascii=False
        )
    metadata_changed = any(
        previous.get(key, db.DEFAULT_SETTINGS.get(key, "")) != value
        for key, value in metadata.items()
    )
    for key, value in metadata.items():
        updates[key] = value
    if metadata_changed:
        changed.append("metadata")
    if metadata:
        # Rewrite Liquidsoap metadata include once with the full effective
        # values (name/description/genre/stream_name).
        station_name = updates.get(
            "station_name", previous.get("station_name", "Vanilla Dream Radio")
        )
        description = updates.get(
            "station_description", previous.get("station_description", "")
        )
        genre = updates.get("station_genre", previous.get("station_genre", ""))
        stream_name = updates.get(
            "_platform_stream_name",
            previous.get("_platform_stream_name", "") or station_name,
        )
        icy_name = stream_name or station_name
        try:
            write_existing_text_in_place(
                settings.station_file,
                f'station_name = "{escape_liq_string(icy_name)}"\n'
                f'station_description = "{escape_liq_string(description)}"\n'
                f'station_genre = "{escape_liq_string(genre)}"\n',
            )
        except OSError:
            raise ApiError(
                500,
                "engine_config_write_failed",
                "Не удалось записать конфигурацию движка. Изменения не сохранены.",
            )

    old_settings = state.settings
    new_key: str | None = None
    if enrichment_payload is not None:
        prior_raw = previous.get("_platform_enrichment_config", "")
        try:
            prior_obj = json.loads(prior_raw) if prior_raw else {}
        except (TypeError, ValueError):
            prior_obj = {}
        if prior_obj != enrichment_payload:
            changed.append("enrichment")
    if anu_present:
        new_key = anu_key or ""
        old_mode = previous.get("_platform_effective_anu_mode", "")
        effective_mode = anu_mode if anu_mode is not None else old_mode
        if (
            new_key != old_settings.anu_api_key
            or previous.get("_platform_effective_anu_applied") != "1"
            or (anu_mode is not None and effective_mode != old_mode)
        ):
            changed.append("anu")
        updates["_platform_effective_anu_applied"] = "1"
        updates["_platform_effective_anu_mode"] = effective_mode or ""
        # Only the opaque marker/digest is persisted; raw gateway ANU keys are
        # never stored in the station database.
        updates["_platform_effective_anu_key"] = new_key

    with state.settings_lock:
        if updates:
            with db.transaction(conn):
                for key, value in updates.items():
                    db.set_setting(conn, key, value)
        replace_values: dict = dict(replace_preview)
        if anu_present:
            replace_values["anu_api_key"] = new_key or ""
            if anu_url:
                replace_values["anu_api_url"] = anu_url
        if replace_values:
            updated_settings = dataclasses.replace(state.settings, **replace_values)
            state.settings = state.station.settings = state.scheduler.settings = updated_settings
            if getattr(state, "icecast", None) is not None and hasattr(
                state.icecast, "settings"
            ):
                state.icecast.settings = updated_settings
            effective_settings = updated_settings
        else:
            effective_settings = state.settings

    if anu_present:
        if new_key:
            randomness.activate_anu_key(effective_settings, new_key)
        else:
            randomness.deactivate_anu_key()
    gateway_anu_status = payload.get("anu")
    if (
        getattr(effective_settings, "platform_mode", False)
        and isinstance(gateway_anu_status, dict)
    ):
        randomness.remember_platform_status(effective_settings, gateway_anu_status)
    if enrichment_payload is not None:
        manager = getattr(state, "enrichment", None)
        if manager is not None:
            manager.settings = effective_settings
            manager.apply_platform_payload(
                conn, enrichment_payload, now, settings=effective_settings
            )
            manager.wake()

    desired = state.station.desired(conn)
    if bitrate_changed:
        if desired == "playing":
            db.set_setting(conn, "_platform_bitrate_restart_required", "1")
            conn.commit()
        else:
            db.delete_setting(conn, "_platform_bitrate_restart_required")
            conn.commit()
    restart_required = (
        db.get_setting(conn, "_platform_bitrate_restart_required") == "1"
    )

    if "timezone" in changed or "default_transition" in changed:
        wake = getattr(state.scheduler, "wake", None)
        if callable(wake):
            wake()

    status = state.station.status(conn, now)
    current = db.all_settings(conn, include_internal=True)
    configured_anu = bool(getattr(effective_settings, "anu_api_key", ""))
    anu_digest = (
        _station_anu_marker_id(str(effective_settings.anu_api_key))[:16]
        if configured_anu
        else None
    )
    applied = {
        "bitrate": int(current.get("bitrate", str(DEFAULT_BITRATE)) or DEFAULT_BITRATE),
        "timezone": current.get("timezone", db.DEFAULT_SETTINGS["timezone"]),
        "default_transition": current.get(
            "default_transition", db.DEFAULT_SETTINGS["default_transition"]
        ),
        "anu": {
            "mode": current.get("_platform_effective_anu_mode") or ("own" if configured_anu else "none"),
            "configured": configured_anu,
            "key_digest": anu_digest,
        },
    }
    return {
        "ok": True,
        "applied": applied,
        "applied_fields": changed,
        "changed": changed,
        "enrichment": (
            {
                "config_epoch": enrichment_payload.get("config_epoch")
                if enrichment_payload is not None
                else current.get("_platform_enrichment_epoch", ""),
            }
        ),
        "bitrate_changed": bitrate_changed,
        "restart_required": bool(restart_required),
        "engine_restarted": False,
        "qrng": randomness.status(effective_settings),
        "station": {
            "id": getattr(effective_settings, "station_id", ""),
            "slug": getattr(effective_settings, "station_slug", ""),
            "mount": getattr(effective_settings, "icecast_mount", "/radio.mp3"),
        },
        "revision": payload.get("revision"),
        "status": status,
    }


@router.post("/station/stopped")
@router.post("/platform/station-stopped", include_in_schema=False)
@router.post("/platform/station-stop")
def platform_station_stopped(
    request: Request, conn: sqlite3.Connection = Depends(get_conn)
):
    """Gateway-owned engine stop completed: reconcile the station-local state.

    This endpoint never starts or stops services. It is authenticated with the
    per-station platform token and only marks the station stopped, closes the
    current playback row and purges deferred track deletions whose engine
    references are gone. The legacy ``/platform/station-stop`` path is kept as
    a compatibility alias for existing callers.
    """

    _require_platform_service(request)
    state = request.app.state
    now = state.clock.now()
    status = state.station.reconcile_stopped(conn, now)
    state.station_status = status
    wake = getattr(state.scheduler, "wake", None)
    if callable(wake):
        wake()
    return {
        "ok": True,
        "desired": status.get("desired"),
        "state": status.get("state"),
        "reason": status.get("reason"),
        "has_current": status.get("has_current"),
        "status": status,
    }


@router.get("/platform/health")
def platform_health(request: Request, conn: sqlite3.Connection = Depends(get_conn)):
    _require_platform_service(request)
    settings = request.app.state.settings
    now = request.app.state.clock.now()
    status = request.app.state.station.status(conn, now)
    applied_revision = db.get_int_setting(conn, "applied_revision", 0)
    detail = {**status, "applied_revision": applied_revision}
    return {
        "ok": True,
        "status": "ok",
        "healthy": True,
        "service": "station",
        "version": __version__,
        "platform_mode": bool(getattr(settings, "platform_mode", False)),
        "station": {
            "id": getattr(settings, "station_id", ""),
            "slug": getattr(settings, "station_slug", ""),
            "mount": getattr(settings, "icecast_mount", "/radio.mp3"),
            "state": status.get("state"),
            "desired": status.get("desired"),
            "mount_present": status.get("mount_present"),
            "unit_active": status.get("unit_active"),
        },
        "state": status.get("state"),
        "desired": status.get("desired"),
        "reason": status.get("reason"),
        "mount_present": status.get("mount_present"),
        "unit_active": status.get("unit_active"),
        "listeners": status.get("listeners"),
        "operation_id": status.get("operation_id"),
        "phase": status.get("phase"),
        "active_operation": status.get("active_operation"),
        "last_operation": status.get("last_operation"),
        "state_revision": status.get("state_revision"),
        "applied_revision": applied_revision,
        "detail": detail,
    }


@router.get("/engine/status")
def engine_status(request: Request):
    """Read-only engine reconciliation status (token + localhost only)."""

    _require_local(request)
    _require_token(request)
    engine = getattr(request.app.state, "engine", None)
    status_fn = getattr(engine, "status", None)
    if not callable(status_fn):
        raise ApiError(
            503,
            "engine_status_unavailable",
            "Движок не предоставляет статус очереди.",
        )
    status = status_fn()
    if not status.get("available"):
        raise ApiError(
            503,
            "engine_status_unavailable",
            "Движок не отвечает на запрос статуса.",
        )
    return {
        "ok": bool(status.get("ok")),
        "consistent": status.get("consistent"),
        "instance": status.get("instance"),
        "started": status.get("started"),
        "generation": status.get("generation"),
        "current": {
            "position_id": status.get("current_id"),
            "path": status.get("current_path"),
        },
        "last_started": {
            "path": status.get("last_started"),
            "at": status.get("last_started_at"),
        },
        "prepared": {
            "count": status.get("prepared_count"),
            "position_ids": status.get("prepared_ids") or [],
            "empty": status.get("empty"),
            "engine_length": status.get("engine_length"),
        },
        "primary": {
            "count": status.get("primary_count"),
            "position_ids": status.get("primary_ids") or [],
        },
        "error": status.get("error"),
    }
