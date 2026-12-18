"""Station registry: creation, slug rules, config inheritance and deletion."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import secrets
import shutil
import sqlite3
import stat
import threading
import time
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from app.config import SUPPORTED_BITRATES
from app.models import TRANSITIONS
from app.util import ApiError, Clock, atomic_write_text, is_relative_to, parse_iso, to_iso

from . import db
from .disk import DiskLedger, STATION_CREATE_RESERVE_BYTES
from .constants import (
    BURSTS,
    COLOR_ALLOWLIST,
    COLOR_SET,
    DEFAULT_COLOR,
    DEFAULT_ICON,
    ICON_SET,
    RESERVED_SLUGS,
    SLUG_MAX_LENGTH,
    SLUG_PATTERN,
    STATION_ID_PREFIX,
)
from .urls import station_origins_urls, station_urls

_SLUG_RE = re.compile(SLUG_PATTERN)
_TRANSLIT = {
    "а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "е": "e", "ё": "e",
    "ж": "zh", "з": "z", "и": "i", "й": "y", "к": "k", "л": "l", "м": "m",
    "н": "n", "о": "o", "п": "p", "р": "r", "с": "s", "т": "t", "у": "u",
    "ф": "f", "х": "h", "ц": "ts", "ч": "ch", "ш": "sh", "щ": "sch",
    "ъ": "", "ы": "y", "ь": "", "э": "e", "ю": "yu", "я": "ya",
}


def now_iso(clock: Clock) -> str:
    return to_iso(clock.now()) or ""


def _station_order_sql() -> str:
    return " ORDER BY order_index ASC, created_at ASC, id ASC"


def slugify_name(name: str) -> str:
    base = []
    for ch in str(name or "").strip().lower():
        if ch in _TRANSLIT:
            base.append(_TRANSLIT[ch])
        elif ch.isascii() and (ch.isalnum() or ch == "-"):
            base.append(ch)
        else:
            base.append("-")
    slug = re.sub(r"-+", "-", "".join(base)).strip("-")[:SLUG_MAX_LENGTH].strip("-")
    if not slug:
        slug = "station"
    if slug in RESERVED_SLUGS:
        suffix = "-radio"
        slug = (slug[: SLUG_MAX_LENGTH - len(suffix)] + suffix).strip("-")
    return slug


def validate_slug(slug: str) -> str:
    if not isinstance(slug, str) or slug != slug.strip():
        raise ApiError(
            422,
            "invalid_slug",
            "Адрес станции может содержать только строчные латинские буквы, цифры и дефис.",
            {"slug": "Недопустимый адрес."},
        )
    if slug in RESERVED_SLUGS:
        raise ApiError(
            422,
            "slug_reserved",
            "Этот адрес станции зарезервирован системой.",
            {"slug": "Адрес зарезервирован."},
        )
    if len(slug) > SLUG_MAX_LENGTH or not _SLUG_RE.fullmatch(slug):
        raise ApiError(
            422,
            "invalid_slug",
            "Адрес станции должен содержать от 1 до 32 строчных латинских букв, цифр или дефисов и не начинаться/заканчиваться дефисом.",
            {"slug": "Недопустимый адрес."},
        )
    return slug


def slug_taken(conn, slug: str, *, exclude_station_id: str | None = None) -> bool:
    if exclude_station_id:
        row = conn.execute(
            "SELECT 1 FROM stations WHERE slug = ? AND id <> ?",
            (slug, exclude_station_id),
        ).fetchone()
    else:
        row = conn.execute("SELECT 1 FROM stations WHERE slug = ?", (slug,)).fetchone()
    return row is not None


def slug_history_exists(conn, slug: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM slug_history WHERE slug = ?", (slug,)
    ).fetchone()
    return row is not None


def record_slug_history(
    conn,
    slug: str,
    station_id: str,
    stamp: str,
    *,
    release: bool = False,
) -> None:
    """Remember every slug ever assigned so auto-generation never reuses it.

    Explicit reuse of a historical slug overwrites the active owner but keeps
    the prior owner/release state in ``previous_*`` columns so rolling back a
    failed new station restores the previous history instead of erasing it.
    """

    if not slug:
        return
    if release:
        cur = conn.execute(
            "UPDATE slug_history SET released_at = COALESCE(released_at, ?), last_used_at = ? "
            "WHERE slug = ? AND station_id = ?",
            (stamp, stamp, slug, station_id),
        )
        if int(cur.rowcount or 0) == 0:
            conn.execute(
                "INSERT INTO slug_history(slug, station_id, first_used_at, last_used_at, released_at) "
                "VALUES(?, ?, ?, ?, ?) "
                "ON CONFLICT(slug) DO UPDATE SET released_at = COALESCE(released_at, excluded.released_at), "
                "last_used_at = excluded.last_used_at",
                (slug, station_id, stamp, stamp, stamp),
            )
        return
    existing = conn.execute(
        "SELECT * FROM slug_history WHERE slug = ?", (slug,)
    ).fetchone()
    if existing is None:
        conn.execute(
            "INSERT INTO slug_history(slug, station_id, first_used_at, last_used_at, released_at) "
            "VALUES(?, ?, ?, ?, NULL)",
            (slug, station_id, stamp, stamp),
        )
        return
    if existing["station_id"] == station_id:
        conn.execute(
            "UPDATE slug_history SET last_used_at = ?, released_at = NULL WHERE slug = ?",
            (stamp, slug),
        )
        return
    conn.execute(
        "UPDATE slug_history SET previous_station_id = ?, previous_last_used_at = ?, "
        "previous_released_at = ?, station_id = ?, last_used_at = ?, released_at = NULL "
        "WHERE slug = ?",
        (
            existing["station_id"],
            existing["last_used_at"],
            existing["released_at"],
            station_id,
            stamp,
            slug,
        ),
    )


def restore_slug_history_after_failed_create(
    conn, station_id: str, fallback_stamp: str
) -> None:
    """Undo a just-created station's slug history, restoring prior ownership."""

    rows = conn.execute(
        "SELECT * FROM slug_history WHERE station_id = ?", (station_id,)
    ).fetchall()
    for row in rows:
        previous = row["previous_station_id"]
        if previous:
            conn.execute(
                "UPDATE slug_history SET station_id = ?, last_used_at = ?, released_at = ?, "
                "previous_station_id = NULL, previous_last_used_at = NULL, "
                "previous_released_at = NULL WHERE slug = ?",
                (
                    previous,
                    row["previous_last_used_at"] or row["last_used_at"] or fallback_stamp,
                    row["previous_released_at"],
                    row["slug"],
                ),
            )
        else:
            conn.execute("DELETE FROM slug_history WHERE slug = ?", (row["slug"],))


def make_unique_slug(conn, name: str) -> str:
    base = slugify_name(name)
    candidate = base
    index = 2
    while (
        candidate in RESERVED_SLUGS
        or slug_taken(conn, candidate)
        or slug_history_exists(conn, candidate)
    ):
        suffix = f"-{index}"
        candidate = (base[: SLUG_MAX_LENGTH - len(suffix)] + suffix).strip("-")
        index += 1
        if index > 10000:
            candidate = "st-" + secrets.token_hex(4)
            break
    return candidate


def get_station_by_slug(
    conn,
    slug: str,
    *,
    include_deleting: bool = False,
    include_pending: bool = False,
):
    if not isinstance(slug, str):
        return None
    clauses = ["slug = ?"]
    if not include_deleting:
        clauses.append("deleting = 0")
    if not include_pending:
        clauses.append("provision_state = 'ready'")
    return conn.execute(
        "SELECT * FROM stations WHERE " + " AND ".join(clauses), (slug,)
    ).fetchone()


def get_station_by_id(
    conn,
    station_id: str,
    *,
    include_deleting: bool = False,
    include_pending: bool = False,
):
    clauses = ["id = ?"]
    if not include_deleting:
        clauses.append("deleting = 0")
    if not include_pending:
        clauses.append("provision_state = 'ready'")
    return conn.execute(
        "SELECT * FROM stations WHERE " + " AND ".join(clauses), (station_id,)
    ).fetchone()


def require_station_by_slug(conn, slug: str):
    row = get_station_by_slug(conn, slug)
    if row is None:
        raise ApiError(404, "station_not_found", "Станция не найдена.")
    return row


STATION_GROUP_DEFAULT = "vdradio"
STATION_DIR_MODE = 0o2770
STATION_FILE_MODE = 0o660


def _station_group_gid(group_name: str) -> int | None:
    """Resolve the shared station group; best effort (may not exist in tests)."""

    if not group_name:
        return None
    try:
        import grp

        return int(grp.getgrnam(group_name).gr_gid)
    except (ImportError, KeyError, OSError, ValueError):
        return None


def apply_station_path_permissions(
    path: Path, *, is_dir: bool, group_name: str | None = None
) -> None:
    """Best-effort group/mode sync for shared station files and directories.

    Directories use 2770 (setgid, group rwX) and files 0660 so the station
    UID and the gateway user (shared group ``vdradio``) can cooperate without
    granting access to unrelated local accounts. Ownership changes to the
    station UID are performed by ``vd-stationctl fix-ownership`` after restore.
    """

    name = group_name or STATION_GROUP_DEFAULT
    gid = _station_group_gid(name)
    if gid is not None and hasattr(os, "chown"):
        try:
            os.chown(path, -1, gid)
        except OSError:
            pass
    mode = STATION_DIR_MODE if is_dir else STATION_FILE_MODE
    try:
        os.chmod(path, mode)
    except OSError:
        pass


def _station_group_name(settings) -> str:
    return str(getattr(settings, "station_group", "") or STATION_GROUP_DEFAULT)


def station_dir(settings, station_id: str) -> Path:
    root = Path(settings.data_dir).resolve()
    candidate = (root / station_id).resolve()
    if not is_relative_to(candidate, root):
        raise ApiError(500, "invalid_station_path", "Некорректный каталог станции.")
    return candidate


def _station_fields(row) -> dict:
    return {
        "id": row["id"],
        "slug": row["slug"],
        "name": row["name"],
        "description": row["description"] or "",
        "genre": row["genre"] or "",
        "stream_name": row["stream_name"],
        "icon": row["icon"],
        "color": row["color"],
        "visible": bool(row["visible"]),
        "order_index": int(row["order_index"]),
        "revision": int(row["revision"]),
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
        "overrides": {
            "bitrate": row["bitrate_override"],
            "timezone": row["timezone_override"],
            "transition": row["transition_override"],
        },
    }


def station_payload(
    settings,
    row,
    *,
    base: str | None = None,
    include_runtime: bool = True,
    conn=None,
    resolved: dict | None = None,
) -> dict:
    from . import origins

    if resolved is None:
        if conn is not None:
            resolved = origins.resolve(conn, settings)
        else:
            resolved = None
    if base is None:
        base = resolved["primary"] if resolved is not None else settings.public_base_url
    payload = _station_fields(row)
    payload["urls"] = station_urls(base, row["slug"])
    payload["origins"] = station_origins_urls(settings, row["slug"], resolved=resolved)
    if resolved is not None:
        payload["primary_url"] = resolved["primary_url"]
        payload["reserve_url"] = resolved["reserve_url"]
        payload["request_origin"] = base
    payload["desired"] = row["desired_state"]
    payload["desired_state"] = row["desired_state"]
    payload["observed_state"] = row["observed_state"]
    from .operations import station_maintenance_fields

    maintenance = station_maintenance_fields(row)
    payload["maintenance"] = maintenance["maintenance"]
    payload["maintenance_state"] = maintenance["maintenance_state"]
    payload["maintenance_since"] = maintenance["maintenance_since"]
    payload["maintenance_reason"] = maintenance["maintenance_reason"]
    if include_runtime:
        payload["runtime"] = {
            "desired_state": row["desired_state"],
            "observed_state": row["observed_state"],
            "last_error": row["last_lifecycle_error"],
            "maintenance": maintenance["maintenance"],
            "maintenance_state": maintenance["maintenance_state"],
        }
    return payload


def defaults_payload(conn) -> dict:
    return {
        "bitrate": int(db.get_setting(conn, "default_bitrate", "128") or 128),
        "schedule_timezone": db.get_setting(
            conn, "default_schedule_timezone", "Asia/Magadan"
        ) or "Asia/Magadan",
        "default_transition": db.get_setting(
            conn, "default_transition", "after_track"
        ) or "after_track",
    }


def effective_settings(conn, settings, row, qrng) -> dict:
    defaults = defaults_payload(conn)
    bitrate = (
        int(row["bitrate_override"])
        if row["bitrate_override"] is not None
        else defaults["bitrate"]
    )
    timezone_name = (
        row["timezone_override"]
        if row["timezone_override"]
        else defaults["schedule_timezone"]
    )
    transition = (
        row["transition_override"]
        if row["transition_override"]
        else defaults["default_transition"]
    )
    anu_status = qrng.status(station_row=row, conn=conn)
    anu_view = {
        "mode": anu_status["mode"],
        "configured": anu_status["configured"],
        "has_key": anu_status["has_key"],
        "has_own_key": anu_status.get("has_own_key", False),
        "own_configured": anu_status.get("own_configured", False),
        "shared_configured": anu_status.get("shared_configured", False),
        "effective_configured": anu_status.get("effective_configured", anu_status["configured"]),
        "key_status": anu_status.get("key_status"),
        "state": anu_status.get("state"),
        "availability": anu_status.get("availability"),
        "source_availability": anu_status.get("availability"),
        "last_check_at": anu_status.get("last_check_at"),
        "last_error": anu_status.get("last_error"),
        "last_error_at": anu_status.get("last_error_at"),
        "key_masked": anu_status.get("key_masked"),
        "key_digest": anu_status.get("key_digest"),
        "generation": anu_status.get("generation"),
        "quota": anu_status.get("quota"),
        "sources": anu_status.get("sources"),
        "last_used": anu_status.get("last_used"),
        "last_source": anu_status.get("last_source"),
        "last_used_source": anu_status.get("last_used_source"),
        "last_used_source_label": anu_status.get("last_used_source_label"),
        "last_used_at": anu_status.get("last_used_at"),
    }
    from . import enrichment

    enrichment_view = enrichment.station_view(conn, settings, row)
    return {
        "bitrate": bitrate,
        "schedule_timezone": timezone_name,
        "default_transition": transition,
        "stream_name": row["stream_name"] or row["name"],
        "anu": anu_view,
        "enrichment": enrichment_view,
    }


def runtime_effective_payload(conn, settings, row, qrng) -> dict:
    from . import origins

    eff = effective_settings(conn, settings, row, qrng)
    resolved = origins.resolve(conn, settings)
    base = resolved["primary"]
    return {
        "station_id": row["id"],
        "slug": row["slug"],
        "name": row["name"],
        "description": row["description"] or "",
        "genre": row["genre"] or "",
        "stream_name": eff["stream_name"],
        "stream_name_override": row["stream_name"],
        "icon": row["icon"],
        "color": row["color"],
        "visible": bool(row["visible"]),
        "bitrate": eff["bitrate"],
        "schedule_timezone": eff["schedule_timezone"],
        "timezone": eff["schedule_timezone"],
        "default_transition": eff["default_transition"],
        "transition": eff["default_transition"],
        "anu": eff["anu"],
        "enrichment": eff["enrichment"],
        "public_base_url": base,
        "public_origins": list(resolved["allowlist"]),
        "urls": station_urls(base, row["slug"]),
        "origins": station_origins_urls(settings, row["slug"], resolved=resolved),
        "revision": int(row["revision"]),
    }


def config_payload(conn, settings, row, qrng, *, base: str | None = None) -> dict:
    from . import origins

    defaults = defaults_payload(conn)
    eff = effective_settings(conn, settings, row, qrng)
    resolved = origins.resolve(conn, settings)
    station = station_payload(settings, row, base=base, conn=conn, resolved=resolved)
    metadata = {
        "name": row["name"],
        "slug": row["slug"],
        "description": row["description"] or "",
        "genre": row["genre"] or "",
        "stream_name": row["stream_name"],
        "visible": bool(row["visible"]),
        "icon": row["icon"],
        "color": row["color"],
    }
    effective_view = {
        "bitrate": eff["bitrate"],
        "timezone": eff["schedule_timezone"],
        "schedule_timezone": eff["schedule_timezone"],
        "transition": eff["default_transition"],
        "default_transition": eff["default_transition"],
        "stream_name": eff["stream_name"],
        "anu": eff["anu"],
        "enrichment": eff["enrichment"],
    }
    defaults_view = {
        "bitrate": defaults["bitrate"],
        "timezone": defaults["schedule_timezone"],
        "schedule_timezone": defaults["schedule_timezone"],
        "transition": defaults["default_transition"],
        "default_transition": defaults["default_transition"],
    }
    # The admin UI reads the flat config fields from the station object as well
    # as the explicit metadata/settings/effective sections below.
    station.update(
        {
            **metadata,
            "revision": int(row["revision"]),
            "bitrate": row["bitrate_override"],
            "timezone": row["timezone_override"],
            "transition": row["transition_override"],
            "bitrate_override": row["bitrate_override"],
            "timezone_override": row["timezone_override"],
            "transition_override": row["transition_override"],
            "effective": effective_view,
            "defaults": defaults_view,
            "anu": eff["anu"],
            "enrichment": eff["enrichment"],
        }
    )
    return {
        "station": station,
        **metadata,
        "slug": row["slug"],
        "revision": int(row["revision"]),
        "bitrate": row["bitrate_override"],
        "timezone": row["timezone_override"],
        "transition": row["transition_override"],
        "bitrate_override": row["bitrate_override"],
        "timezone_override": row["timezone_override"],
        "transition_override": row["transition_override"],
        "metadata": metadata,
        "settings": {
            "bitrate": {
                "override": row["bitrate_override"],
                "default": defaults["bitrate"],
                "effective": eff["bitrate"],
                "inherited": row["bitrate_override"] is None,
                "allowed": list(SUPPORTED_BITRATES),
            },
            "timezone": {
                "override": row["timezone_override"],
                "default": defaults["schedule_timezone"],
                "effective": eff["schedule_timezone"],
                "inherited": row["timezone_override"] is None,
            },
            "transition": {
                "override": row["transition_override"],
                "default": defaults["default_transition"],
                "effective": eff["default_transition"],
                "inherited": row["transition_override"] is None,
                "allowed": list(TRANSITIONS),
            },
            "anu": eff["anu"],
            "enrichment": eff["enrichment"],
        },
        "effective": effective_view,
        "defaults": defaults_view,
        "supported": BURSTS,
        "urls": station["urls"],
        "origins": station["origins"],
        "anu": eff["anu"],
        "enrichment": eff["enrichment"],
    }


def account_station_rows(conn, account) -> list:
    if account.get("role") == "owner":
        return conn.execute(
            "SELECT * FROM stations WHERE deleting = 0 AND provision_state = 'ready'"
            + _station_order_sql()
        ).fetchall()
    return conn.execute(
        "SELECT s.* FROM stations s JOIN station_admins sa ON sa.station_id = s.id "
        "WHERE sa.account_id = ? AND s.deleting = 0 AND s.provision_state = 'ready' "
        "ORDER BY s.order_index ASC, s.created_at ASC, s.id ASC",
        (account["id"],),
    ).fetchall()


def account_station_payloads(conn, settings, account) -> list[dict]:
    return [
        station_payload(settings, row, conn=conn)
        for row in account_station_rows(conn, account)
    ]


def has_station_access(conn, account: dict, station_id: str) -> bool:
    if not account or account.get("revoked_at"):
        return False
    if account.get("role") == "owner":
        return True
    row = conn.execute(
        "SELECT 1 FROM station_admins WHERE account_id = ? AND station_id = ?",
        (account["id"], station_id),
    ).fetchone()
    return row is not None


def check_acl(conn, account: dict, station_row) -> None:
    if not has_station_access(conn, account, station_row["id"]):
        raise ApiError(403, "forbidden", "Нет доступа к этой станции.")


def check_disk_space(settings, required_bytes: int = 0, *, target=None) -> dict:
    target = Path(target) if target is not None else Path(settings.data_dir)
    target.mkdir(parents=True, exist_ok=True)
    usage_fn = getattr(settings, "disk_usage", None) or shutil.disk_usage
    try:
        usage = usage_fn(target)
        free_bytes = int(usage.free)
        total_bytes = int(usage.total)
    except OSError:
        raise ApiError(
            503,
            "disk_check_failed",
            "Не удалось проверить свободное место на диске.",
        ) from None
    required = int(required_bytes or 0)
    min_free = DiskLedger(settings=settings).floor_bytes(settings)
    needs = min_free + required
    if free_bytes < needs:
        raise ApiError(
            507,
            "insufficient_disk",
            "Недостаточно свободного места на диске для операции.",
            extra={
                "free_bytes": free_bytes,
                "total_bytes": total_bytes,
                "required_bytes": needs,
                "min_free_bytes": min_free,
            },
        )
    return {
        "free_bytes": free_bytes,
        "total_bytes": total_bytes,
        "used_bytes": max(0, total_bytes - free_bytes),
        "min_free_bytes": min_free,
        "required_bytes": required,
    }


def next_port(conn, start: int) -> int:
    used = {int(row["port"]) for row in conn.execute("SELECT port FROM stations").fetchall()}
    port = max(1, int(start))
    while port in used:
        port += 1
    return port


def new_station_id(conn) -> str:
    while True:
        station_id = STATION_ID_PREFIX + secrets.token_hex(6)
        if conn.execute("SELECT 1 FROM stations WHERE id = ?", (station_id,)).fetchone() is None:
            return station_id


def write_station_config_file(settings, row, conn) -> None:
    directory = station_dir(settings, row["id"])
    if not directory.is_dir():
        return
    metadata = {
        "id": row["id"],
        "slug": row["slug"],
        "name": row["name"],
        "description": row["description"] or "",
        "genre": row["genre"] or "",
        "stream_name": row["stream_name"],
        "icon": row["icon"],
        "color": row["color"],
        "visible": bool(row["visible"]),
        "port": int(row["port"]),
        "paths": {
            "db": str(directory / "app.db"),
            "music": str(directory / "music"),
            "covers": str(directory / "covers"),
            "runtime": str(directory / "runtime"),
            "exports": str(directory / "exports"),
            "logs": str(directory / "logs"),
        },
        "updated_at": row["updated_at"],
    }
    try:
        config_path = directory / "station.json"
        atomic_write_text(
            config_path,
            json.dumps(metadata, ensure_ascii=False, indent=2) + "\n",
            default_mode=STATION_FILE_MODE,
        )
        apply_station_path_permissions(
            config_path, is_dir=False, group_name=_station_group_name(settings)
        )
    except OSError:
        # The registry is authoritative; the helper file is convenience config.
        pass


def create_station_layout(settings, fields: dict) -> Path:
    """Create the station directory tree with shared-group 2770/0660 modes.

    Best effort: in tests the ``vdradio`` group may not exist and an existing
    provisioned directory may belong to the station UID, so mode/group updates
    do not fail creation. ``vd-stationctl`` provisioning remains the primary
    owner/permission authority; ``fix-ownership`` repairs restored files.
    """

    directory = station_dir(settings, fields["id"])
    group_name = _station_group_name(settings)
    directory.mkdir(parents=True, exist_ok=True)
    apply_station_path_permissions(directory, is_dir=True, group_name=group_name)
    for relative in ("music", "covers", "covers/playlists", "runtime", "exports", "logs"):
        target = directory / relative
        target.mkdir(parents=True, exist_ok=True)
        apply_station_path_permissions(target, is_dir=True, group_name=group_name)
    return directory


def _validate_station_common(body: dict) -> dict:
    if not isinstance(body, dict):
        raise ApiError(422, "invalid_body", "Некорректный запрос.")
    return body


def _validate_name(body: dict, *, required: bool) -> str | None:
    if "name" not in body:
        if required:
            raise ApiError(
                422,
                "invalid_name",
                "Укажите название станции.",
                {"name": "Обязательное поле."},
            )
        return None
    name = str(body.get("name") or "").strip()
    if not name:
        raise ApiError(
            422,
            "invalid_name",
            "Укажите название станции.",
            {"name": "Обязательное поле."},
        )
    if len(name) > 100:
        raise ApiError(
            422,
            "invalid_name",
            "Название станции слишком длинное.",
            {"name": "Не более 100 символов."},
        )
    return name


def _validate_text(body: dict, key: str, limit: int) -> str | None:
    if key not in body:
        return None
    value = body.get(key)
    if value is None:
        return ""
    if not isinstance(value, str):
        raise ApiError(422, f"invalid_{key}", "Некорректное значение.")
    value = value.strip()
    if len(value) > limit:
        raise ApiError(
            422,
            f"invalid_{key}",
            "Слишком длинное значение.",
            {key: f"Не более {limit} символов."},
        )
    return value


def _validate_logo_values(icon: str, color: str) -> tuple[str, str]:
    if icon not in ICON_SET:
        raise ApiError(
            422,
            "invalid_icon",
            "Неизвестный символ логотипа.",
            {"icon": "Выберите символ из каталога."},
        )
    if color not in COLOR_SET:
        raise ApiError(
            422,
            "invalid_color",
            "Недопустимый цвет логотипа.",
            {"color": "Выберите цвет из палитры."},
        )
    return icon, color


def _validate_timezone(value: str) -> str:
    value = str(value or "").strip()
    if not value:
        raise ApiError(
            422,
            "invalid_timezone",
            "Укажите часовой пояс.",
            {"timezone": "Обязательное поле."},
        )
    try:
        ZoneInfo(value)
    except (ZoneInfoNotFoundError, ValueError, KeyError):
        raise ApiError(
            422,
            "invalid_timezone",
            "Неизвестный часовой пояс.",
            {"timezone": "Выберите пояс из списка IANA."},
        ) from None
    return value


def existing_combos(conn, *, exclude_station_id: str | None = None) -> set[tuple[str, str]]:
    rows = conn.execute(
        "SELECT id, icon, color FROM stations "
        "WHERE deleting = 0 AND provision_state = 'ready'"
    ).fetchall()
    return {
        (row["icon"], row["color"])
        for row in rows
        if (exclude_station_id is None or row["id"] != exclude_station_id)
    }


def _request_hash(body: dict) -> str:
    serialized = json.dumps(body, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(serialized.encode("utf-8")).hexdigest()


def _idempotency_lookup(
    conn, scope: str, key: str, account_id: str, request_hash: str, now: datetime | None = None
):
    row = conn.execute(
        "SELECT * FROM idempotency_keys WHERE scope = ? AND idempotency_key = ? AND account_id = ?",
        (scope, key, account_id),
    ).fetchone()
    if row is None:
        return None
    expires = parse_iso(row["expires_at"])
    if now is not None and expires is not None and expires <= now:
        conn.execute(
            "DELETE FROM idempotency_keys WHERE scope = ? AND idempotency_key = ? AND account_id = ?",
            (scope, key, account_id),
        )
        return None
    if row["request_hash"] != request_hash:
        raise ApiError(
            409,
            "idempotency_conflict",
            "Повтор запроса с тем же ключом идемпотентности содержит другие данные.",
        )
    try:
        return int(row["status_code"]), json.loads(row["response_json"])
    except (TypeError, ValueError):
        return None


def _idempotency_store(
    conn,
    scope: str,
    key: str,
    account_id: str,
    request_hash: str,
    status_code: int,
    payload: dict,
    now: datetime,
) -> None:
    from datetime import timedelta

    expires = to_iso(now + timedelta(hours=24))
    conn.execute(
        "INSERT INTO idempotency_keys(scope, idempotency_key, account_id, request_hash, "
        "status_code, response_json, created_at, expires_at) VALUES(?, ?, ?, ?, ?, ?, ?, ?) "
        "ON CONFLICT(scope, idempotency_key, account_id) DO UPDATE SET "
        "request_hash = excluded.request_hash, status_code = excluded.status_code, "
        "response_json = excluded.response_json, expires_at = excluded.expires_at",
        (
            scope,
            key,
            account_id,
            request_hash,
            status_code,
            json.dumps(payload, ensure_ascii=False),
            to_iso(now),
            expires,
        ),
    )


LOGGER = logging.getLogger("vdradio.platform.registry")
_ACTIVE_CREATES_LOCK = threading.Lock()
_ACTIVE_CREATES: dict[str, threading.Event] = {}


def new_error_id() -> str:
    return "err_" + secrets.token_hex(4)


def new_correlation_id() -> str:
    return "req_" + secrets.token_hex(8)


def _active_create_event(station_id: str) -> threading.Event | None:
    with _ACTIVE_CREATES_LOCK:
        return _ACTIVE_CREATES.get(station_id)


def _register_active_create(station_id: str) -> threading.Event:
    event = threading.Event()
    with _ACTIVE_CREATES_LOCK:
        existing = _ACTIVE_CREATES.get(station_id)
        if existing is not None:
            return existing
        _ACTIVE_CREATES[station_id] = event
    return event


def _finish_active_create(station_id: str) -> None:
    with _ACTIVE_CREATES_LOCK:
        event = _ACTIVE_CREATES.pop(station_id, None)
    if event is not None:
        event.set()


def _validate_create_body(conn, qrng, body: dict) -> dict:
    name = _validate_name(body, required=True)
    description = _validate_text(body, "description", 300)
    genre = _validate_text(body, "genre", 60)
    stream_name = body.get("stream_name")
    if stream_name is not None:
        if not isinstance(stream_name, str):
            raise ApiError(422, "invalid_stream_name", "Некорректное название в потоке.")
        stream_name = stream_name.strip() or None
        if stream_name and len(stream_name) > 100:
            raise ApiError(422, "invalid_stream_name", "Название в потоке слишком длинное.")
    visible_value = body.get("visible", True)
    if not isinstance(visible_value, bool):
        raise ApiError(422, "invalid_visibility", "Некорректное значение видимости.")
    has_icon = body.get("icon") is not None
    has_color = body.get("color") is not None
    if has_icon != has_color:
        raise ApiError(
            422,
            "invalid_logo_choice",
            "Укажите и символ, и цвет логотипа.",
            {"logo": "Нужны оба значения."},
        )
    requested_slug = body.get("slug")
    if requested_slug is not None and requested_slug != "":
        requested_slug = validate_slug(str(requested_slug))
    else:
        requested_slug = None
    if has_icon:
        icon, color = _validate_logo_values(str(body.get("icon")), str(body.get("color")))
    else:
        choice = qrng.select_logo(exclude=existing_combos(conn))
        icon, color = _validate_logo_values(choice["icon"], choice["color"])
    return {
        "name": name,
        "description": description or "",
        "genre": genre or "",
        "stream_name": stream_name,
        "visible": visible_value,
        "requested_slug": requested_slug,
        "icon": icon,
        "color": color,
    }


def _find_pending_create(conn, account_id: str, idem_key: str):
    if not idem_key:
        return None
    return conn.execute(
        "SELECT * FROM stations WHERE create_account_id = ? "
        "AND create_idempotency_key = ? AND provision_state IN ('pending', 'failed') "
        "AND deleting = 0 ORDER BY created_at DESC, id DESC LIMIT 1",
        (account_id, idem_key),
    ).fetchone()


def _check_existing_create(conn, account, idem_key: str, request_hash: str, now: datetime):
    """Return ('replay', (status, payload)) / ('pending', row) / None."""

    if idem_key:
        with db.transaction(conn):
            existing = _idempotency_lookup(
                conn, "station_create", idem_key, account["id"], request_hash, now
            )
        if existing is not None:
            return "replay", existing
        row = _find_pending_create(conn, account["id"], idem_key)
        if row is not None:
            if row["create_request_hash"] and row["create_request_hash"] != request_hash:
                raise ApiError(
                    409,
                    "idempotency_conflict",
                    "Повтор запроса с тем же ключом идемпотентности содержит другие данные.",
                )
            return "pending", row
    return None


def begin_station_create(
    conn,
    settings,
    clock: Clock,
    qrng,
    account: dict,
    body: dict,
    *,
    idempotency_key: str | None = None,
    ledger=None,
) -> dict:
    """Short durable reservation phase (never runs worker subprocesses)."""

    if not isinstance(body, dict):
        raise ApiError(422, "invalid_body", "Некорректный запрос.")
    is_owner = account.get("role") == "owner"
    if not is_owner and not account.get("can_create"):
        raise ApiError(
            403,
            "create_forbidden",
            "У вас нет права создавать радиостанции.",
        )
    idem_key = str(idempotency_key or body.get("idempotency_key") or "").strip()[:200]
    request_hash = _request_hash(body)
    now = clock.now()
    existing = _check_existing_create(conn, account, idem_key, request_hash, now)
    if existing is not None:
        kind, value = existing
        if kind == "replay":
            status, payload = value
            return {
                "kind": "replay",
                "status": status,
                "payload": payload,
                "created": False,
            }
        return {
            "kind": "existing_pending",
            "station_id": value["id"],
            "row": dict(value),
            "state": value["provision_state"],
            "error_id": value["provision_error_id"],
        }

    validated = _validate_create_body(conn, qrng, body)
    effective_ledger = ledger or DiskLedger(settings=settings)
    create_owner = "create:" + secrets.token_hex(8)
    reservation = effective_ledger.reserve(
        settings,
        None,
        STATION_CREATE_RESERVE_BYTES,
        owner_id=create_owner,
        kind="create",
        target=Path(settings.data_dir),
    )
    if not reservation.get("ok"):
        raise ApiError(
            507,
            "insufficient_disk",
            "Недостаточно свободного места на диске для создания станции.",
            extra={
                key: reservation[key]
                for key in (
                    "available_bytes",
                    "free_bytes",
                    "floor_bytes",
                    "total_reserved_bytes",
                )
                if key in reservation
            },
        )

    now = clock.now()
    now_text = to_iso(now) or ""
    registered_station_id: str | None = None
    deferred_result: dict | None = None
    try:
        with db.transaction(conn):
            if idem_key:
                existing_after = _idempotency_lookup(
                    conn, "station_create", idem_key, account["id"], request_hash, now
                )
                if existing_after is not None:
                    status, payload = existing_after
                    deferred_result = {
                        "kind": "replay",
                        "status": status,
                        "payload": payload,
                        "created": False,
                    }
                else:
                    pending_row = _find_pending_create(conn, account["id"], idem_key)
                    if pending_row is not None:
                        deferred_result = {
                            "kind": "existing_pending",
                            "station_id": pending_row["id"],
                            "row": dict(pending_row),
                            "state": pending_row["provision_state"],
                            "error_id": pending_row["provision_error_id"],
                        }
            slug = validated["requested_slug"]
            if deferred_result is None:
                if slug is None:
                    slug = make_unique_slug(conn, validated["name"] or "station")
                elif slug_taken(conn, slug):
                    raise ApiError(
                        409,
                        "slug_taken",
                        "Этот адрес станции уже занят.",
                        {"slug": "Адрес уже используется."},
                    )
                station_id = new_station_id(conn)
                port = next_port(conn, settings.station_port_start)
                max_order = conn.execute(
                    "SELECT COALESCE(MAX(order_index), -1) AS m FROM stations"
                ).fetchone()["m"]
                order_index = int(max_order) + 1
                directory = station_dir(settings, station_id)
                row_values = {
                    "id": station_id,
                    "slug": slug,
                    "name": validated["name"],
                    "description": validated["description"],
                    "genre": validated["genre"],
                    "stream_name": validated["stream_name"],
                    "icon": validated["icon"],
                    "color": validated["color"],
                    "visible": 1 if validated["visible"] else 0,
                    "order_index": order_index,
                    "port": port,
                    "data_dir": str(directory),
                    "created_at": now_text,
                    "updated_at": now_text,
                    "revision": 1,
                    "deleting": 0,
                    "deleting_started_at": None,
                    "provision_state": "pending",
                    "provision_error_id": None,
                    "provision_started_at": now_text,
                    "provision_fence": 1,
                    "create_account_id": account["id"],
                    "create_idempotency_key": idem_key or None,
                    "create_request_hash": request_hash,
                    "create_reservation_owner": create_owner,
                    "bitrate_override": None,
                    "timezone_override": None,
                    "transition_override": None,
                    "anu_mode": "inherit",
                    "anu_key_encrypted": None,
                    "anu_key_digest": None,
                    "desired_state": "stopped",
                    "observed_state": "stopped",
                    "last_lifecycle_error": None,
                }
                columns = ", ".join(row_values)
                placeholders = ", ".join("?" for _ in row_values)
                conn.execute(
                    f"INSERT INTO stations({columns}) VALUES({placeholders})",
                    tuple(row_values.values()),
                )
                conn.execute(
                    "INSERT OR IGNORE INTO station_admins(account_id, station_id, granted_at) "
                    "VALUES(?, ?, ?)",
                    (account["id"], station_id, now_text),
                )
                record_slug_history(conn, slug, station_id, now_text)
                _register_active_create(station_id)
                registered_station_id = station_id
                row = conn.execute(
                    "SELECT * FROM stations WHERE id = ?", (station_id,)
                ).fetchone()
                db.log_audit(
                    conn,
                    now_text,
                    account["id"],
                    "station.create.begin",
                    station_id,
                    {"slug": slug, "port": port},
                )
        if deferred_result is not None:
            effective_ledger.release_owner(create_owner, settings=settings)
            return deferred_result
        return {
            "kind": "reserved",
            "station_id": station_id,
            "slug": slug,
            "port": port,
            "name": validated["name"],
            "row": dict(row),
            "account_id": account["id"],
            "idem_key": idem_key or None,
            "request_hash": request_hash,
            "ledger_owner": create_owner,
            "fence": 1,
            "created_at": now_text,
        }
    except BaseException:
        if registered_station_id is not None:
            _finish_active_create(registered_station_id)
        effective_ledger.release_owner(create_owner, settings=settings)
        raise


def provision_station_create(settings, runner, pending: dict) -> dict:
    """Provision directories/units outside any SQLite write transaction."""

    station_id = pending["station_id"]
    row = dict(pending["row"])
    provision_helper = getattr(runner, "provision", None) if runner is not None else None
    if callable(provision_helper):
        result = provision_helper(
            station_id, pending["slug"], int(pending["port"]), pending["name"]
        )
        if isinstance(result, dict) and result.get("ok") is False:
            raise RuntimeError("station provision failed")
        correlation_id = (
            result.get("correlation_id") if isinstance(result, dict) else None
        )
        write_station_config_file(settings, row, None)
        return {"correlation_id": correlation_id}
    directory = station_dir(settings, station_id)
    if directory.exists():
        raise ApiError(500, "station_dir_exists", "Каталог станции уже существует.")
    create_station_layout(settings, row)
    write_station_config_file(settings, row, None)
    return {"correlation_id": None}


def publish_station_create(
    conn,
    settings,
    clock: Clock,
    qrng,
    account_id: str,
    pending: dict,
    *,
    effective_push: dict | None = None,
    correlation_id: str | None = None,
) -> tuple[int, dict]:
    """Short publication fence: pending -> ready + idempotency + audit atomically."""

    station_id = pending["station_id"]
    now = clock.now()
    now_text = to_iso(now) or ""
    with db.transaction(conn):
        row = conn.execute(
            "SELECT * FROM stations WHERE id = ? AND provision_state = 'pending' "
            "AND provision_fence = ?",
            (station_id, int(pending.get("fence") or 1)),
        ).fetchone()
        if row is None:
            raise ApiError(
                409,
                "station_publication_conflict",
                "Состояние создания станции изменилось. Повторите попытку.",
            )
        max_order = conn.execute(
            "SELECT COALESCE(MAX(order_index), -1) AS m FROM stations "
            "WHERE provision_state = 'ready' AND deleting = 0"
        ).fetchone()["m"]
        order_index = int(max_order) + 1
        conn.execute(
            "UPDATE stations SET provision_state = 'ready', provision_error_id = NULL, "
            "provision_started_at = NULL, order_index = ?, updated_at = ?, "
            "revision = 1, last_lifecycle_error = NULL, "
            "create_idempotency_key = NULL, create_request_hash = NULL, "
            "create_account_id = NULL, create_reservation_owner = NULL "
            "WHERE id = ? AND provision_state = 'pending'",
            (order_index, now_text, station_id),
        )
        fresh = conn.execute(
            "SELECT * FROM stations WHERE id = ?", (station_id,)
        ).fetchone()
        payload = config_payload(conn, settings, fresh, qrng)
        payload["can_create"] = True
        if correlation_id:
            payload["correlation_id"] = correlation_id
        if effective_push is not None:
            payload["runtime_apply"] = effective_push
        db.log_audit(
            conn,
            now_text,
            account_id,
            "station.create",
            station_id,
            {
                "slug": fresh["slug"],
                "port": int(fresh["port"]),
                "correlation_id": correlation_id,
            },
        )
        if pending.get("idem_key"):
            _idempotency_store(
                conn,
                "station_create",
                pending["idem_key"],
                account_id,
                pending.get("request_hash") or "",
                201,
                payload,
                now,
            )
    return 201, payload


def compensate_station_create(
    conn,
    settings,
    clock: Clock,
    runner,
    station_id: str,
    *,
    error_code: str = "station_create_failed",
    error_id: str | None = None,
    correlation_id: str | None = None,
    actor_id: str | None = None,
    ledger=None,
) -> dict:
    """Confirm cleanup of a pending/failed creation; never touch ready stations."""

    from .runtime import make_runner, run_lifecycle

    error_id = error_id or new_error_id()
    row = conn.execute(
        "SELECT * FROM stations WHERE id = ?", (station_id,)
    ).fetchone()
    if row is None:
        _finish_active_create(station_id)
        return {"compensated": True, "deleted": True, "error_id": error_id}
    if row["provision_state"] == "ready" or int(row["deleting"] or 0):
        _finish_active_create(station_id)
        return {"compensated": False, "deleted": False, "error_id": error_id}
    cleanup_errors: list[str] = []
    effective_runner = None
    if runner is not None:
        try:
            effective_runner = make_runner(settings, runner)
        except Exception as exc:  # noqa: BLE001
            cleanup_errors.append(type(exc).__name__)
            effective_runner = None
    stop_error: str | None = None
    deprovision_ok = False
    deprovision_available = False
    if effective_runner is not None:
        try:
            result = effective_runner("stop_backend", station_id)
            if isinstance(result, dict) and result.get("ok") is False:
                stop_error = "stop_backend_rejected"
        except Exception as exc:  # noqa: BLE001
            stop_error = "stop_backend:" + type(exc).__name__
        deprovision = getattr(effective_runner, "deprovision", None)
        if callable(deprovision):
            deprovision_available = True
            try:
                result = deprovision(station_id)
                if isinstance(result, dict) and result.get("ok") is False:
                    cleanup_errors.append("deprovision_rejected")
                else:
                    deprovision_ok = True
            except Exception as exc:  # noqa: BLE001
                cleanup_errors.append("deprovision:" + type(exc).__name__)
    # The narrow deprovision helper itself stops/removes the station services;
    # a stop_backend error for a not-yet-created unit is therefore covered by
    # a confirmed deprovision. Without that confirmation it stays repairable.
    if stop_error is not None and not deprovision_ok:
        cleanup_errors.insert(0, stop_error)
    if stop_error is None or deprovision_ok:
        try:
            directory = station_dir(settings, station_id)
            if directory.exists():
                shutil.rmtree(directory)
        except (OSError, ApiError) as exc:
            cleanup_errors.append("cleanup_dir:" + type(exc).__name__)

    now_text = now_iso(clock)
    if cleanup_errors:
        reason = ",".join(cleanup_errors)[:200]
        LOGGER.warning(
            "station create compensation incomplete station_id=%s error_id=%s correlation_id=%s stage=%s detail=%s",
            station_id,
            error_id,
            correlation_id,
            error_code,
            reason,
        )
        with db.transaction(conn):
            current = conn.execute(
                "SELECT * FROM stations WHERE id = ?", (station_id,)
            ).fetchone()
            if current is not None and current["provision_state"] in ("pending", "failed"):
                conn.execute(
                    "UPDATE stations SET provision_state = 'failed', provision_error_id = ?, "
                    "last_lifecycle_error = ?, updated_at = ?, revision = revision + 1 "
                    "WHERE id = ?",
                    (error_id, error_code, now_text, station_id),
                )
            db.log_audit(
                conn,
                now_text,
                actor_id,
                "station.create.compensate_pending",
                station_id,
                {
                    "error_id": error_id,
                    "correlation_id": correlation_id,
                    "stage": error_code,
                    "reason": reason,
                },
            )
        _finish_active_create(station_id)
        return {
            "compensated": False,
            "deleted": False,
            "error_id": error_id,
            "cleanup_errors": cleanup_errors,
        }

    owner = row["create_reservation_owner"] if "create_reservation_owner" in row.keys() else None
    with db.transaction(conn):
        current = conn.execute(
            "SELECT * FROM stations WHERE id = ?", (station_id,)
        ).fetchone()
        if current is None:
            deleted = True
        elif current["provision_state"] == "ready" or int(current["deleting"] or 0):
            deleted = False
        else:
            restore_slug_history_after_failed_create(conn, station_id, now_text)
            conn.execute("DELETE FROM station_admins WHERE station_id = ?", (station_id,))
            conn.execute("DELETE FROM station_anu_state WHERE station_id = ?", (station_id,))
            conn.execute(
                "DELETE FROM stations WHERE id = ? AND provision_state IN ('pending', 'failed')",
                (station_id,),
            )
            if current["create_idempotency_key"] and current["create_account_id"]:
                conn.execute(
                    "DELETE FROM idempotency_keys WHERE scope = 'station_create' "
                    "AND idempotency_key = ? AND account_id = ?",
                    (current["create_idempotency_key"], current["create_account_id"]),
                )
            db.log_audit(
                conn,
                now_text,
                actor_id,
                "station.create.rollback",
                station_id,
                {
                    "error_id": error_id,
                    "correlation_id": correlation_id,
                    "stage": error_code,
                },
            )
            deleted = True
    if deleted and owner:
        effective_ledger = ledger or DiskLedger(settings=settings)
        try:
            effective_ledger.release_owner(str(owner), settings=settings)
        except Exception:  # noqa: BLE001 - startup cleanup removes orphan create claims
            LOGGER.warning(
                "station create reservation release failed station_id=%s error_id=%s",
                station_id,
                error_id,
            )
    _finish_active_create(station_id)
    return {"compensated": bool(deleted), "deleted": deleted, "error_id": error_id}


def _creation_failure_error(
    code: str,
    stage_message: str,
    compensation: dict,
    *,
    correlation_id: str | None,
    status_code: int = 502,
) -> ApiError:
    error_id = compensation.get("error_id") or new_error_id()
    correlation_id = correlation_id or new_correlation_id()
    if compensation.get("compensated"):
        return ApiError(
            status_code,
            code,
            stage_message + " Изменения отменены.",
            extra={
                "error_id": error_id,
                "correlation_id": correlation_id,
                "cancelled": True,
            },
        )
    return ApiError(
        status_code,
        code,
        "Не удалось создать радио. Повторите попытку.",
        extra={
            "error_id": error_id,
            "correlation_id": correlation_id,
            "repairable": True,
            "cancelled": False,
        },
    )


def _wait_pending_create(
    conn,
    clock: Clock,
    account: dict,
    idem_key: str,
    request_hash: str,
    row,
    *,
    timeout: float = 180.0,
) -> None:
    """Wait for a concurrent same-key creation; stale rows return immediately."""

    station_id = row["id"]
    event = _active_create_event(station_id)
    if event is None:
        return
    deadline = time.monotonic() + max(0.0, timeout)
    while time.monotonic() < deadline:
        if event.wait(timeout=min(0.25, max(0.0, deadline - time.monotonic()))):
            return
        row = conn.execute(
            "SELECT * FROM stations WHERE id = ?", (station_id,)
        ).fetchone()
        if row is None or row["provision_state"] == "ready":
            return
        event = _active_create_event(station_id)
        if event is None:
            return


def create_station(
    conn,
    settings,
    clock: Clock,
    qrng,
    account: dict,
    body: dict,
    *,
    idempotency_key: str | None = None,
    runner=None,
    include_created: bool = False,
    ledger=None,
) -> tuple:
    """Synchronous durable creation (reserve -> provision -> publish).

    The gateway route adds backend start/health/effective-settings between the
    provision and publish phases; this helper preserves the registry contract
    for direct callers and never holds a write transaction during provisioning.
    """

    idem_key = str(idempotency_key or (body.get("idempotency_key") if isinstance(body, dict) else "") or "").strip()[:200]
    request_hash = _request_hash(body) if isinstance(body, dict) else ""
    while True:
        pending = begin_station_create(
            conn,
            settings,
            clock,
            qrng,
            account,
            body,
            idempotency_key=idempotency_key,
            ledger=ledger,
        )
        if pending["kind"] == "replay":
            result = (pending["status"], pending["payload"])
            return (*result, False) if include_created else result
        if pending["kind"] == "existing_pending":
            row = pending["row"]
            if pending["state"] == "pending":
                event = _active_create_event(row["id"])
                if event is not None:
                    _wait_pending_create(
                        conn, clock, account, idem_key, request_hash, row
                    )
                    continue
            compensation = compensate_station_create(
                conn,
                settings,
                clock,
                runner,
                row["id"],
                error_code="station_create_retry",
                error_id=pending.get("error_id") or new_error_id(),
                actor_id=account["id"],
                ledger=ledger,
            )
            if not compensation.get("compensated"):
                raise _creation_failure_error(
                    "station_create_failed",
                    "Не удалось создать радио.",
                    compensation,
                    correlation_id=None,
                )
            continue
        station_id = pending["station_id"]
        correlation_id = None
        try:
            provision_result = provision_station_create(settings, runner, pending)
            correlation_id = provision_result.get("correlation_id")
            status, payload = publish_station_create(
                conn,
                settings,
                clock,
                qrng,
                account["id"],
                pending,
                correlation_id=correlation_id,
            )
            if pending.get("ledger_owner"):
                effective_ledger = ledger or DiskLedger(settings=settings)
                effective_ledger.release_owner(
                    pending["ledger_owner"], settings=settings
                )
            _finish_active_create(station_id)
            result = (status, payload)
            return (*result, True) if include_created else result
        except BaseException as exc:
            compensation = compensate_station_create(
                conn,
                settings,
                clock,
                runner,
                station_id,
                error_code="station_provision_failed",
                error_id=new_error_id(),
                correlation_id=correlation_id,
                actor_id=account["id"],
                ledger=ledger,
            )
            _finish_active_create(station_id)
            if isinstance(exc, OSError):
                raise _creation_failure_error(
                    "station_create_failed",
                    "Не удалось подготовить каталоги станции.",
                    compensation,
                    correlation_id=correlation_id,
                    status_code=500,
                ) from exc
            if isinstance(exc, ApiError) and exc.code != "station_provision_failed":
                raise
            raise _creation_failure_error(
                "station_provision_failed",
                "Не удалось подготовить службы станции.",
                compensation,
                correlation_id=correlation_id,
            ) from exc


def rollback_created_station(
    conn,
    settings,
    clock: Clock,
    runner,
    station_id: str,
    *,
    idempotency_key: str | None = None,
    account_id: str | None = None,
) -> None:
    """Rollback a station that failed post-provision start/health validation."""

    compensate_station_create(
        conn,
        settings,
        clock,
        runner,
        station_id,
        error_code="station_create_failed",
        error_id=new_error_id(),
        actor_id=account_id,
    )


def _parse_config_body(body: dict, current_row, qrng, conn, settings, now: datetime) -> dict:
    allowed = {
        "revision",
        "name",
        "slug",
        "description",
        "genre",
        "stream_name",
        "visible",
        "icon",
        "color",
        "bitrate",
        "timezone",
        "schedule_timezone",
        "transition",
        "default_transition",
        "anu_mode",
        "anu_api_key",
        "anu_key",
        "idempotency_key",
        "enrichment",
        "enrichment_auto",
        "enrichment_auto_enabled",
        "enrichment_audio",
        "enrichment_audio_recognition_enabled",
        "enrichment_inherit_key",
        "acoustid_user_key",
        "acoustid_key",
        "user_key",
        "acoustid_user_key_action",
        "clear_acoustid_user_key",
    }
    unknown = sorted(set(body) - allowed)
    if unknown:
        raise ApiError(
            422,
            "unknown_setting",
            "Неизвестный параметр настроек.",
            {key: "Неизвестный параметр." for key in unknown},
        )
    if "revision" not in body or body.get("revision") is None:
        raise ApiError(
            422,
            "revision_required",
            "Для сохранения нужна текущая ревизия настроек станции.",
            {"revision": "Обязательное поле."},
        )
    try:
        revision = int(body["revision"])
    except (TypeError, ValueError):
        raise ApiError(422, "invalid_revision", "Некорректная ревизия.") from None
    if isinstance(body["revision"], bool):
        raise ApiError(422, "invalid_revision", "Некорректная ревизия.")
    if revision != int(current_row["revision"]):
        raise ApiError(
            409,
            "revision_conflict",
            "Настройки станции уже изменились. Обновите форму и повторите сохранение.",
            extra={"current": None},
        )

    values: dict = {}
    if "name" in body:
        values["name"] = _validate_name(body, required=True)
    for key, limit in (("description", 300), ("genre", 60)):
        if key in body:
            values[key] = _validate_text(body, key, limit) or ""
    if "stream_name" in body:
        value = body.get("stream_name")
        if value is not None and not isinstance(value, str):
            raise ApiError(422, "invalid_stream_name", "Некорректное название в потоке.")
        value = (value or "").strip() or None
        if value and len(value) > 100:
            raise ApiError(422, "invalid_stream_name", "Название в потоке слишком длинное.")
        values["stream_name"] = value
    if "visible" in body:
        if not isinstance(body["visible"], bool):
            raise ApiError(422, "invalid_visibility", "Некорректное значение видимости.")
        values["visible"] = 1 if body["visible"] else 0
    if "icon" in body or "color" in body:
        icon = str(body.get("icon", current_row["icon"]))
        color = str(body.get("color", current_row["color"]))
        icon, color = _validate_logo_values(icon, color)
        values["icon"] = icon
        values["color"] = color
    if "bitrate" in body:
        value = body["bitrate"]
        if value is None:
            values["bitrate_override"] = None
        else:
            if isinstance(value, bool):
                raise ApiError(422, "invalid_bitrate", "Некорректный битрейт.")
            try:
                bitrate = int(value)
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
            values["bitrate_override"] = bitrate
    if "timezone" in body and "schedule_timezone" in body and body["timezone"] != body["schedule_timezone"]:
        raise ApiError(422, "conflicting_timezone", "Указаны разные значения часового пояса.")
    if "timezone" in body or "schedule_timezone" in body:
        raw = body["timezone"] if "timezone" in body else body["schedule_timezone"]
        values["timezone_override"] = None if raw is None else _validate_timezone(raw)
    if "transition" in body and "default_transition" in body and body["transition"] != body["default_transition"]:
        raise ApiError(422, "conflicting_transition", "Указаны разные значения перехода.")
    if "transition" in body or "default_transition" in body:
        raw = body["transition"] if "transition" in body else body["default_transition"]
        if raw is None:
            values["transition_override"] = None
        else:
            transition = str(raw).strip()
            if transition not in TRANSITIONS:
                raise ApiError(
                    422,
                    "invalid_transition",
                    "Недопустимый режим перехода.",
                    {"transition": "Недопустимое значение."},
                )
            values["transition_override"] = transition

    # ANU configuration is validated before the transaction so a rejected key
    # leaves every field of the current configuration intact.
    if "anu_mode" in body or "anu_api_key" in body or "anu_key" in body:
        mode_requested = body.get("anu_mode")
        if mode_requested is not None and mode_requested not in ("inherit", "own"):
            raise ApiError(422, "invalid_anu_mode", "Недопустимый режим ключа ANU.")
        api_key_present = "anu_api_key" in body
        alias_key_present = "anu_key" in body
        if (
            api_key_present
            and alias_key_present
            and body.get("anu_api_key") != body.get("anu_key")
        ):
            raise ApiError(422, "conflicting_anu_key", "Указаны разные значения ключа ANU.")
        candidate_key = body.get("anu_api_key") if api_key_present else body.get("anu_key")
        if candidate_key is not None:
            if not isinstance(candidate_key, str):
                raise ApiError(422, "invalid_anu_key", "Некорректный ключ ANU.")
            candidate_key = candidate_key.strip()
        if mode_requested == "inherit" and not candidate_key:
            values["anu_mode"] = "inherit"
            values["anu_key_encrypted"] = None
            values["anu_key_digest"] = None
        else:
            if candidate_key:
                if len(candidate_key) > 512:
                    raise ApiError(422, "invalid_anu_key", "Ключ ANU слишком длинный.")
                check = qrng.validate_key(candidate_key)
                if not check.get("ok"):
                    category = check.get("category")
                    if category in ("auth", "invalid_response", "invalid_request"):
                        raise ApiError(
                            422,
                            "anu_key_rejected",
                            "ANU не принял этот ключ. Сохранённая конфигурация не изменена.",
                            {"anu_api_key": "Проверьте ключ ANU."},
                        )
                    if category in ("quota", "quota_exhausted"):
                        raise ApiError(
                            503,
                            "anu_quota_exhausted",
                            "Месячный лимит запросов ANU исчерпан. Сохранённая конфигурация не изменена.",
                        )
                    raise ApiError(
                        503,
                        "anu_unavailable",
                        "Не удалось проверить ключ ANU. Сохранённая конфигурация не изменена.",
                    )
                values["anu_mode"] = "own"
                values["anu_key_encrypted"] = qrng.encrypt_key(candidate_key)
                values["anu_key_digest"] = None
            elif mode_requested == "own":
                if not qrng.station_has_own_key(current_row):
                    raise ApiError(
                        422,
                        "anu_key_required",
                        "Введите ключ ANU, чтобы использовать собственный ключ.",
                        {"anu_api_key": "Обязательное поле."},
                    )
                values["anu_mode"] = "own"
            elif candidate_key == "" and (api_key_present or alias_key_present):
                # Explicit empty key without a mode is a validation error, not a
                # silent switch to the global key.
                raise ApiError(
                    422,
                    "anu_key_missing",
                    "Введите ключ ANU.",
                    {"anu_api_key": "Обязательное поле."},
                )

    # Enrichment station settings (additive; global policy still wins).
    enrichment_present = False
    nested_enrichment = body.get("enrichment")
    if nested_enrichment is not None and not isinstance(nested_enrichment, dict):
        raise ApiError(422, "invalid_enrichment", "Некорректные настройки поиска.")
    nested = nested_enrichment or {}
    nested_allowed = {
        "auto_enabled",
        "auto",
        "audio_recognition_enabled",
        "audio",
        "inherit_user_key",
        "inherit",
        "enrichment_auto",
        "enrichment_auto_enabled",
        "enrichment_audio",
        "enrichment_audio_recognition_enabled",
        "enrichment_inherit_key",
        "acoustid_user_key",
        "user_key",
        "acoustid_key",
        "acoustid_user_key_action",
        "clear_user_key",
    }
    nested_unknown = sorted(set(nested) - nested_allowed)
    if nested_unknown:
        raise ApiError(
            422,
            "unknown_setting",
            "Неизвестный параметр настроек.",
            {key: "Неизвестный параметр." for key in nested_unknown},
        )

    def _first_present(*keys, source=None):
        sources = [body, nested] if source is None else [source]
        for src in sources:
            for key in keys:
                if key in src and src is not None:
                    return key, src[key]
        return None, None

    def _parse_switch(value, field: str) -> int:
        if isinstance(value, bool):
            return 1 if value else 0
        if isinstance(value, int) and value in (0, 1):
            return value
        raise ApiError(
            422,
            "invalid_enrichment",
            "Некорректное значение переключателя поиска.",
            {field: "Некорректное значение."},
        )

    for body_key, nested_key, column in (
        (
            ("enrichment_auto", "enrichment_auto_enabled"),
            ("auto_enabled", "auto", "enrichment_auto", "enrichment_auto_enabled"),
            "enrichment_auto_enabled",
        ),
        (
            ("enrichment_audio", "enrichment_audio_recognition_enabled"),
            ("audio_recognition_enabled", "audio", "enrichment_audio", "enrichment_audio_recognition_enabled"),
            "enrichment_audio_enabled",
        ),
        (
            ("enrichment_inherit_key",),
            ("inherit_user_key", "inherit", "enrichment_inherit_key"),
            "enrichment_inherit_key",
        ),
    ):
        found = False
        value = None
        for key in body_key:
            if key in body:
                value = body[key]
                found = True
                break
        if not found:
            for key in nested_key:
                if key in nested:
                    value = nested[key]
                    found = True
                    break
        if found:
            values[column] = _parse_switch(value, column)
            enrichment_present = True

    # Optional own AcoustID user key: set/replace/delete, always explicit.
    action = None
    for key in ("acoustid_user_key_action",):
        if key in body and body.get(key) is not None:
            action = str(body.get(key)).strip().lower()
    if action is None and nested.get("acoustid_user_key_action") is not None:
        action = str(nested.get("acoustid_user_key_action")).strip().lower()
    clear_flag = bool(body.get("clear_acoustid_user_key")) or bool(
        nested.get("clear_user_key")
    )
    if action in ("clear", "delete", "remove") or clear_flag:
        values["acoustid_user_key_encrypted"] = None
        enrichment_present = True
    elif action == "inherit":
        values["acoustid_user_key_encrypted"] = None
        values["enrichment_inherit_key"] = 1
        enrichment_present = True
    elif action not in (None, "", "set", "replace"):
        raise ApiError(422, "invalid_acoustid_key_action", "Некорректное действие с ключом AcoustID.")
    key_present = False
    candidate_key = None
    for src in (body, nested):
        if not isinstance(src, dict):
            continue
        for key in ("acoustid_user_key", "user_key", "acoustid_key"):
            if key in src:
                candidate_key = src[key]
                key_present = True
                break
        if key_present:
            break
    if key_present and not (clear_flag or action in ("clear", "delete", "remove", "inherit")):
        if not isinstance(candidate_key, str):
            raise ApiError(422, "invalid_acoustid_key", "Некорректный ключ AcoustID.")
        text = candidate_key.strip()
        if not text:
            raise ApiError(
                422,
                "acoustid_key_missing",
                "Введите ключ AcoustID или очистите его явным действием.",
                {"acoustid_user_key": "Обязательное поле."},
            )
        if len(text) > 256:
            raise ApiError(422, "invalid_acoustid_key", "Ключ AcoustID слишком длинный.")
        if any(ord(ch) < 32 for ch in text):
            raise ApiError(422, "invalid_acoustid_key", "Некорректный ключ AcoustID.")
        from .crypto import encrypt_secret, load_platform_secret

        values["acoustid_user_key_encrypted"] = encrypt_secret(
            load_platform_secret(settings), text
        )
        enrichment_present = True
    if enrichment_present:
        values["_enrichment_changed"] = True

    new_slug = None
    if "slug" in body:
        requested_slug = validate_slug(str(body.get("slug") or ""))
        if requested_slug != current_row["slug"]:
            if slug_taken(conn, requested_slug, exclude_station_id=current_row["id"]):
                raise ApiError(
                    409,
                    "slug_taken",
                    "Этот адрес станции уже занят.",
                    {"slug": "Адрес уже используется."},
                )
            new_slug = requested_slug
            values["slug"] = requested_slug
    values["_new_slug"] = new_slug
    return values


def update_station_config(
    conn,
    settings,
    clock: Clock,
    qrng,
    account: dict,
    station_row,
    body: dict,
) -> dict:
    check_acl(conn, account, station_row)
    if not isinstance(body, dict):
        raise ApiError(422, "invalid_body", "Некорректный запрос.")
    # Build the current payload once for 409 responses without leaking secrets.
    now = clock.now()
    try:
        values = _parse_config_body(body, station_row, qrng, conn, settings, now)
    except ApiError as exc:
        if exc.status_code == 409 and exc.code == "revision_conflict":
            current = config_payload(conn, settings, station_row, qrng)
            exc.extra["current"] = current
        raise
    new_slug = values.pop("_new_slug", None)
    enrichment_changed = bool(values.pop("_enrichment_changed", False))
    if not values:
        payload = config_payload(conn, settings, station_row, qrng)
        payload["slug_changed"] = False
        payload["previous_slug"] = station_row["slug"]
        payload["no_changes"] = True
        return payload
    now_text = to_iso(now) or ""
    with db.transaction(conn):
        fresh = get_station_by_id(conn, station_row["id"])
        if fresh is None:
            raise ApiError(404, "station_not_found", "Станция не найдена.")
        if int(fresh["revision"]) != int(body["revision"]):
            current = config_payload(conn, settings, fresh, qrng)
            raise ApiError(
                409,
                "revision_conflict",
                "Настройки станции уже изменились. Обновите форму и повторите сохранение.",
                extra={"current": current},
            )
        if "slug" in values:
            requested_slug = values["slug"]
            if slug_taken(conn, requested_slug, exclude_station_id=station_row["id"]):
                raise ApiError(
                    409,
                    "slug_taken",
                    "Этот адрес станции уже занят.",
                    {"slug": "Адрес уже используется."},
                )
        old_own_key = ""
        if "anu_key_encrypted" in values or "anu_mode" in values:
            old_own_key = qrng.decrypt_key(station_row["anu_key_encrypted"])
        assignments = ", ".join(f"{key} = ?" for key in values)
        extra_assignment = (
            ", enrichment_config_epoch = COALESCE(enrichment_config_epoch, 0) + 1"
            if enrichment_changed
            else ""
        )
        params = list(values.values())
        conn.execute(
            f"UPDATE stations SET {assignments}, revision = revision + 1{extra_assignment}, "
            "updated_at = ? WHERE id = ?",
            (*params, now_text, station_row["id"]),
        )
        if new_slug is not None:
            record_slug_history(
                conn, station_row["slug"], station_row["id"], now_text, release=True
            )
            record_slug_history(conn, new_slug, station_row["id"], now_text)
        updated = conn.execute(
            "SELECT * FROM stations WHERE id = ?", (station_row["id"],)
        ).fetchone()
        write_station_config_file(settings, updated, conn)
        db.log_audit(
            conn,
            now_text,
            account["id"],
            "station.config.update",
            station_row["id"],
            {"fields": sorted(values.keys()), "slug_changed": bool(new_slug)},
        )
        payload = config_payload(conn, settings, updated, qrng)
    if old_own_key:
        qrng.invalidate_key(old_own_key)
    previous_slug = station_row["slug"] if new_slug else None
    if new_slug:
        payload["slug_changed"] = True
        payload["previous_slug"] = previous_slug
        payload["slug_warning"] = (
            "Старые ссылки с прежним адресом перестанут работать после сохранения."
        )
    else:
        payload["slug_changed"] = False
    payload["previous_slug"] = previous_slug
    return payload


def _tree_usage(path: Path) -> tuple[int | None, int | None]:
    """Return (bytes, files) for a directory tree, or (None, None) on error.

    A missing path really occupies 0 bytes. Any traversal/stat error makes the
    measurement unknown (``None``) instead of a misleading zero.
    """

    try:
        info = path.lstat()
    except FileNotFoundError:
        return 0, 0
    except OSError:
        return None, None
    if not stat.S_ISDIR(info.st_mode):
        return None, None
    total = 0
    files = 0
    failed = False

    def _on_error(_exc: OSError) -> None:
        nonlocal failed
        failed = True

    for root, _dirnames, filenames in os.walk(path, followlinks=False, onerror=_on_error):
        for name in filenames:
            file_path = Path(root) / name
            try:
                info = file_path.lstat()
            except OSError:
                failed = True
                continue
            if stat.S_ISLNK(info.st_mode):
                continue
            total += int(info.st_size)
            files += 1
    if failed:
        return None, None
    return total, files


def _station_backup_usage(conn, settings, station_id: str) -> tuple[int | None, int | None]:
    """Return (files, bytes) of preserved gateway backup archives for a station."""

    try:
        rows = conn.execute(
            "SELECT file_name FROM backups WHERE station_id = ?", (station_id,)
        ).fetchall()
    except Exception:  # noqa: BLE001 - unreadable backup table is unknown, not zero
        return None, None
    root = Path(settings.backups_dir).resolve()
    files = 0
    total = 0
    for row in rows:
        name = str(row["file_name"] or "")
        if not name or "/" in name or "\\" in name or name in (".", ".."):
            continue
        candidate = root / name
        try:
            if not is_relative_to(candidate.resolve(), root):
                continue
            info = candidate.lstat()
        except FileNotFoundError:
            continue
        except OSError:
            return None, None
        if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
            continue
        files += 1
        total += int(info.st_size)
    return files, total


def _station_track_usage(directory: Path) -> dict:
    """Read active/pending track counts and real pending file bytes from app.db."""

    result = {
        "active_tracks": None,
        "pending_delete_tracks": None,
        "pending_delete_bytes": None,
    }
    db_path = directory / "app.db"
    try:
        info = db_path.lstat()
    except FileNotFoundError:
        return result
    except OSError:
        return result
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
        return result
    try:
        read_conn = db.read_only_connection(db_path, timeout=2.0)
        try:
            active = read_conn.execute(
                "SELECT COUNT(*) FROM tracks WHERE pending_delete = 0"
            ).fetchone()[0]
            pending_rows = read_conn.execute(
                "SELECT path FROM tracks WHERE pending_delete = 1"
            ).fetchall()
            result["active_tracks"] = int(active or 0)
            result["pending_delete_tracks"] = len(pending_rows)
            music_dir = directory / "music"
            pending_bytes = 0
            bytes_known = True
            for row in pending_rows:
                stored = str(row[0] or "")
                if not stored:
                    continue
                candidate = Path(stored)
                if not candidate.is_absolute():
                    candidate = music_dir / candidate
                try:
                    info = candidate.lstat()
                except FileNotFoundError:
                    continue
                except OSError:
                    bytes_known = False
                    break
                if stat.S_ISREG(info.st_mode):
                    pending_bytes += int(info.st_size)
            result["pending_delete_bytes"] = pending_bytes if bytes_known else None
        finally:
            read_conn.close()
    except (sqlite3.Error, OSError, ValueError):
        return {
            "active_tracks": None,
            "pending_delete_tracks": None,
            "pending_delete_bytes": None,
        }
    return result


def delete_preview(conn, settings, station_row) -> dict:
    directory = station_dir(settings, station_row["id"])
    total_bytes, files = _tree_usage(directory)
    music_bytes, _music_files = _tree_usage(directory / "music")
    cover_bytes, _cover_files = _tree_usage(directory / "covers")

    db_bytes: int | None = 0
    for suffix in ("", "-wal", "-shm"):
        candidate = Path(f"{directory / 'app.db'}{suffix}")
        try:
            info = candidate.lstat()
        except FileNotFoundError:
            continue
        except OSError:
            db_bytes = None
            break
        if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
            continue
        db_bytes += int(info.st_size)

    track_usage = _station_track_usage(directory)
    tracks = track_usage["active_tracks"]
    pending_delete_tracks = track_usage["pending_delete_tracks"]
    pending_delete_bytes = track_usage["pending_delete_bytes"]
    backup_files, backup_bytes = _station_backup_usage(
        conn, settings, station_row["id"]
    )
    total_with_backups = (
        total_bytes + backup_bytes
        if total_bytes is not None and backup_bytes is not None
        else None
    )
    running = station_row["desired_state"] == "playing" or station_row["observed_state"] == "running"
    deleting = bool(int(station_row["deleting"] or 0)) if "deleting" in station_row.keys() else False
    backup_running = conn.execute(
        "SELECT COUNT(*) AS c FROM backups WHERE station_id = ? AND state IN ('queued','running','cancelling')",
        (station_row["id"],),
    ).fetchone()["c"]
    sizes = {
        "total_bytes": total_bytes,
        "data_bytes": total_bytes,
        "total_with_backups_bytes": total_with_backups,
        "music_bytes": music_bytes,
        "cover_bytes": cover_bytes,
        "db_bytes": db_bytes,
        "tracks": tracks,
        "active_tracks": tracks,
        "pending_delete_tracks": pending_delete_tracks,
        "pending_delete_bytes": pending_delete_bytes,
        "backup_bytes": backup_bytes,
        "backup_files": backup_files,
        "file_count": files,
    }
    station_view = station_payload(settings, station_row, conn=conn)
    station_view.update(
        {
            "sizes": sizes,
            "storage": sizes,
            "total_bytes": total_bytes,
            "bytes": total_bytes,
            "total_with_backups_bytes": total_with_backups,
            "music_bytes": music_bytes,
            "cover_bytes": cover_bytes,
            "db_bytes": db_bytes,
            "tracks": tracks,
            "active_tracks": tracks,
            "pending_delete_tracks": pending_delete_tracks,
            "pending_delete_bytes": pending_delete_bytes,
            "backup_bytes": backup_bytes,
            "backup_files": backup_files,
            "active_air": running,
            "active_stream": running,
            "desired": station_row["desired_state"],
            "desired_state": station_row["desired_state"],
            "status": "off" if station_row["desired_state"] == "stopped" else None,
        }
    )
    warning = (
        "Удаление необратимо. Музыка, история и настройки станции будут удалены."
        if not deleting
        else "Предыдущее удаление станции не завершено. Повторите попытку удаления."
    )
    return {
        "station": station_view,
        "station_id": station_row["id"],
        "revision": int(station_row["revision"]),
        "slug": station_row["slug"],
        "name": station_row["name"],
        "confirm_name": station_row["name"],
        "data_bytes": total_bytes,
        "total_bytes": total_bytes,
        "bytes": total_bytes,
        "total_with_backups_bytes": total_with_backups,
        "sizes": sizes,
        "file_count": files,
        "tracks": tracks,
        "active_tracks": tracks,
        "pending_delete_tracks": pending_delete_tracks,
        "pending_delete_bytes": pending_delete_bytes,
        "music_bytes": music_bytes,
        "cover_bytes": cover_bytes,
        "db_bytes": db_bytes,
        "backup_bytes": backup_bytes,
        "backup_files": backup_files,
        "backups_preserved": True,
        "deleting": deleting,
        "delete_status": (
            "incomplete"
            if deleting
            else ("running" if backup_running else "ready")
        ),
        "deleting_error_id": (
            station_row["deleting_error_id"] if "deleting_error_id" in station_row.keys() else None
        ),
        "last_lifecycle_error": (
            station_row["last_lifecycle_error"]
            if "last_lifecycle_error" in station_row.keys()
            else None
        ),
        "can_retry": deleting,
        "can_delete": not deleting,
        "active_stream": running,
        "active_air": running,
        "desired": station_row["desired_state"],
        "desired_state": station_row["desired_state"],
        "observed_state": station_row["observed_state"],
        "backups_running": int(backup_running or 0),
        "backup_available": True,
        "backups_available": True,
        "download_available": True,
        "download_links": [],
        "requires_owner": True,
        "warning": warning,
    }


class _DeletionCleanupError(Exception):
    def __init__(
        self,
        code: str,
        stage: str,
        cause: BaseException | None = None,
        correlation_id: str | None = None,
    ) -> None:
        super().__init__(code)
        self.code = code
        self.stage = stage
        self.cause = cause
        self.correlation_id = correlation_id


def _deletion_cleanup(settings, runner, station_id: str) -> dict:
    """Stop/deprovision/remove one station; never suppress cleanup errors."""

    from .runtime import make_runner, run_lifecycle

    correlation_id: str | None = None
    try:
        effective_runner = make_runner(settings, runner)
    except Exception as exc:  # noqa: BLE001
        raise _DeletionCleanupError(
            "station_delete_stop_failed", "stop", exc
        ) from exc
    try:
        result = run_lifecycle(effective_runner, station_id, "stop")
        if isinstance(result, dict) and result.get("correlation_id"):
            correlation_id = str(result["correlation_id"])
    except Exception as exc:  # noqa: BLE001
        extra = getattr(exc, "extra", None)
        if isinstance(extra, dict) and extra.get("correlation_id"):
            correlation_id = str(extra["correlation_id"])
        raise _DeletionCleanupError(
            "station_delete_stop_failed", "stop", exc, correlation_id
        ) from exc
    deprovision = getattr(effective_runner, "deprovision", None)
    if callable(deprovision):
        try:
            result = deprovision(station_id)
            if isinstance(result, dict):
                if result.get("correlation_id"):
                    correlation_id = str(result["correlation_id"])
                if result.get("ok") is False:
                    raise RuntimeError("deprovision rejected")
        except Exception as exc:  # noqa: BLE001
            corr = getattr(exc, "correlation_id", None) or correlation_id
            raise _DeletionCleanupError(
                "station_delete_deprovision_failed",
                "deprovision",
                exc,
                corr,
            ) from exc
    try:
        DiskLedger(settings=settings).release_station_claims(station_id)
    except Exception as exc:  # noqa: BLE001 - cleanup must stay honest
        raise _DeletionCleanupError(
            "station_delete_ledger_failed", "ledger", exc, correlation_id
        ) from exc
    try:
        directory = station_dir(settings, station_id)
        if os.path.lexists(str(directory)):
            if directory.is_symlink():
                raise OSError("station directory is a symlink")
            shutil.rmtree(directory)
        if os.path.lexists(str(directory)):
            raise OSError("station directory still exists after cleanup")
    except (OSError, ApiError) as exc:
        raise _DeletionCleanupError(
            "station_delete_files_failed", "files", exc, correlation_id
        ) from exc
    return {
        "ok": True,
        "correlation_id": correlation_id or new_correlation_id(),
    }


def _record_delete_failure(
    conn,
    clock: Clock,
    station_id: str,
    slug: str,
    actor_id: str | None,
    failure: _DeletionCleanupError,
    *,
    recovery: bool = False,
) -> dict:
    error_id = new_error_id()
    correlation_id = failure.correlation_id or new_correlation_id()
    reason = type(failure.cause).__name__ if failure.cause is not None else failure.code
    LOGGER.warning(
        "station delete cleanup incomplete station_id=%s error_id=%s correlation_id=%s stage=%s code=%s error=%s",
        station_id,
        error_id,
        correlation_id,
        failure.stage,
        failure.code,
        reason,
    )
    stamp = now_iso(clock)
    with db.transaction(conn):
        conn.execute(
            "UPDATE stations SET deleting = 1, "
            "deleting_started_at = COALESCE(deleting_started_at, ?), "
            "deleting_error_id = ?, last_lifecycle_error = ?, updated_at = ?, "
            "revision = revision + 1 WHERE id = ? AND deleting = 1",
            (stamp, error_id, failure.code, stamp, station_id),
        )
        db.log_audit(
            conn,
            stamp,
            None if recovery else actor_id,
            "station.delete.recover_failed" if recovery else "station.delete.failed",
            station_id,
            {
                "slug": slug,
                "stage": failure.stage,
                "code": failure.code,
                "reason": reason,
                "error_id": error_id,
                "correlation_id": correlation_id,
            },
        )
    return {
        "error_id": error_id,
        "correlation_id": correlation_id,
        "stage": failure.stage,
        "code": failure.code,
    }


def delete_station(
    conn,
    settings,
    clock: Clock,
    runner,
    station_row,
    body: dict,
    actor_id: str,
) -> dict:
    if not isinstance(body, dict):
        raise ApiError(422, "invalid_body", "Некорректный запрос.")
    station_id = str(station_row["id"])
    slug = str(station_row["slug"])
    fresh = get_station_by_id(conn, station_id, include_deleting=True)
    if fresh is None or str(fresh["slug"]) != slug:
        raise ApiError(404, "station_not_found", "Станция не найдена.")
    confirm_name = str(body.get("confirm_name") or "")
    if confirm_name != str(fresh["name"]):
        raise ApiError(
            422,
            "confirm_name_mismatch",
            "Для удаления введите точное название станции.",
            {"confirm_name": "Название не совпадает."},
        )
    expected_station_id = body.get("station_id")
    if expected_station_id not in (None, "") and str(expected_station_id) != station_id:
        raise ApiError(
            409,
            "station_changed",
            "Целевая станция изменилась. Обновите данные и повторите удаление.",
            extra={"current_slug": fresh["slug"], "current_name": fresh["name"]},
        )
    provided_revision = body.get("revision", body.get("preview_revision"))
    if provided_revision is not None:
        try:
            revision = int(provided_revision)
        except (TypeError, ValueError):
            raise ApiError(
                422, "invalid_revision", "Некорректная ревизия станции."
            ) from None
        if revision != int(fresh["revision"]):
            raise ApiError(
                409,
                "station_changed",
                "Данные станции изменились. Обновите подтверждение и повторите удаление.",
                extra={
                    "current_revision": int(fresh["revision"]),
                    "current_slug": fresh["slug"],
                    "current_name": fresh["name"],
                },
            )
    backup_running = int(
        conn.execute(
            "SELECT COUNT(*) AS c FROM backups WHERE station_id = ? "
            "AND state IN ('queued','running','cancelling')",
            (station_id,),
        ).fetchone()["c"]
        or 0
    )
    if backup_running:
        raise ApiError(
            409,
            "backup_in_progress",
            "Станция сейчас участвует в резервном копировании. Дождитесь завершения и повторите удаление.",
            {"backups_running": backup_running},
        )
    now_text = now_iso(clock)
    with db.transaction(conn):
        current = conn.execute(
            "SELECT * FROM stations WHERE id = ?", (station_id,)
        ).fetchone()
        if current is None or str(current["slug"]) != slug:
            raise ApiError(404, "station_not_found", "Станция не найдена.")
        if str(current["name"]) != confirm_name:
            raise ApiError(
                422,
                "confirm_name_mismatch",
                "Для удаления введите точное название станции.",
                {"confirm_name": "Название не совпадает."},
            )
        conn.execute(
            "UPDATE stations SET deleting = 1, "
            "deleting_started_at = COALESCE(deleting_started_at, ?), "
            "deleting_error_id = NULL, updated_at = ?, "
            "revision = revision + 1 WHERE id = ?",
            (now_text, now_text, station_id),
        )
        db.log_audit(
            conn,
            now_text,
            actor_id,
            "station.delete.begin",
            station_id,
            {"slug": slug},
        )
    try:
        cleanup = _deletion_cleanup(settings, runner, station_id)
    except _DeletionCleanupError as failure:
        info = _record_delete_failure(
            conn, clock, station_id, slug, actor_id, failure
        )
        raise ApiError(
            500,
            "delete_incomplete",
            "Не удалось полностью удалить станцию. Повторите попытку.",
            extra={
                "error_id": info["error_id"],
                "correlation_id": info["correlation_id"],
                "stage": info["stage"],
                "repairable": True,
            },
        ) from failure.cause
    correlation_id = cleanup.get("correlation_id")
    backup_files, backup_bytes = _station_backup_usage(conn, settings, station_id)
    with db.transaction(conn):
        finish_stamp = now_iso(clock)
        current = conn.execute(
            "SELECT * FROM stations WHERE id = ? AND deleting = 1", (station_id,)
        ).fetchone()
        if current is None:
            # Already removed by recovery; treat as idempotent completion.
            return {
                "ok": True,
                "deleted_station_id": station_id,
                "slug": slug,
                "backups_preserved": True,
                "backup_files": backup_files,
                "backup_bytes": backup_bytes,
            }
        record_slug_history(conn, slug, station_id, finish_stamp, release=True)
        conn.execute("DELETE FROM station_admins WHERE station_id = ?", (station_id,))
        conn.execute(
            "DELETE FROM stations WHERE id = ? AND deleting = 1", (station_id,)
        )
        db.log_audit(
            conn,
            finish_stamp,
            actor_id,
            "station.delete.complete",
            station_id,
            {
                "slug": slug,
                "correlation_id": correlation_id,
                "backup_files": backup_files,
                "backup_bytes": backup_bytes,
            },
        )
    return {
        "ok": True,
        "deleted_station_id": station_id,
        "slug": slug,
        "correlation_id": correlation_id,
        "backups_preserved": True,
        "backup_files": backup_files,
        "backup_bytes": backup_bytes,
        "station_dir_removed": True,
    }


def recover_pending_creations(settings, clock: Clock, runner) -> int:
    """Safely compensate incomplete creations left by a crash or failed cleanup."""

    conn = db.open_db(settings)
    recovered = 0
    try:
        rows = conn.execute(
            "SELECT id, provision_state, provision_error_id, provision_started_at "
            "FROM stations WHERE provision_state IN ('pending', 'failed') "
            "AND deleting = 0 ORDER BY created_at ASC, id ASC"
        ).fetchall()
        for row in rows:
            station_id = row["id"]
            if _active_create_event(station_id) is not None:
                continue
            result = compensate_station_create(
                conn,
                settings,
                clock,
                runner,
                station_id,
                error_code="station_create_crash_recovery",
                error_id=row["provision_error_id"] or new_error_id(),
                actor_id=None,
            )
            if result.get("compensated"):
                recovered += 1
        return recovered
    finally:
        conn.close()


def recover_pending_deletions(settings, clock: Clock, runner) -> int:
    """Resume interrupted station deletions; keep failures repairable."""

    conn = db.open_db(settings)
    recovered = 0
    try:
        rows = conn.execute(
            "SELECT * FROM stations WHERE deleting = 1 ORDER BY created_at ASC"
        ).fetchall()
        for row in rows:
            station_id = row["id"]
            slug = str(row["slug"] or "")
            try:
                cleanup = _deletion_cleanup(settings, runner, station_id)
            except _DeletionCleanupError as failure:
                if failure.correlation_id is None:
                    failure.correlation_id = new_correlation_id()
                _record_delete_failure(
                    conn,
                    clock,
                    station_id,
                    slug,
                    None,
                    failure,
                    recovery=True,
                )
                continue
            correlation_id = cleanup.get("correlation_id")
            with db.transaction(conn):
                current = conn.execute(
                    "SELECT * FROM stations WHERE id = ? AND deleting = 1",
                    (station_id,),
                ).fetchone()
                if current is None:
                    continue
                recover_stamp = now_iso(clock)
                record_slug_history(
                    conn, slug, station_id, recover_stamp, release=True
                )
                conn.execute(
                    "DELETE FROM station_admins WHERE station_id = ?", (station_id,)
                )
                conn.execute(
                    "DELETE FROM stations WHERE id = ? AND deleting = 1",
                    (station_id,),
                )
                db.log_audit(
                    conn,
                    recover_stamp,
                    None,
                    "station.delete.recover",
                    station_id,
                    {"slug": slug, "correlation_id": correlation_id},
                )
            recovered += 1
        return recovered
    finally:
        conn.close()


def update_lifecycle_state(
    conn, clock: Clock, station_id: str, action: str, *, ok: bool, error: str | None = None
) -> None:
    now_text = now_iso(clock)
    with db.transaction(conn):
        if ok:
            if action == "start":
                conn.execute(
                    "UPDATE stations SET desired_state = 'playing', observed_state = 'running', "
                    "last_lifecycle_error = NULL, updated_at = ? WHERE id = ?",
                    (now_text, station_id),
                )
            elif action == "stop":
                conn.execute(
                    "UPDATE stations SET desired_state = 'stopped', observed_state = 'stopped', "
                    "last_lifecycle_error = NULL, updated_at = ? WHERE id = ?",
                    (now_text, station_id),
                )
            elif action == "restart":
                conn.execute(
                    "UPDATE stations SET desired_state = 'playing', observed_state = 'running', "
                    "last_lifecycle_error = NULL, updated_at = ? WHERE id = ?",
                    (now_text, station_id),
                )
        else:
            conn.execute(
                "UPDATE stations SET last_lifecycle_error = ?, updated_at = ? WHERE id = ?",
                (error or "runtime_error", now_text, station_id),
            )
