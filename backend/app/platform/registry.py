"""Station registry: creation, slug rules, config inheritance and deletion."""

from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import shutil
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


def get_station_by_slug(conn, slug: str, *, include_deleting: bool = False):
    if not isinstance(slug, str):
        return None
    if include_deleting:
        return conn.execute("SELECT * FROM stations WHERE slug = ?", (slug,)).fetchone()
    return conn.execute(
        "SELECT * FROM stations WHERE slug = ? AND deleting = 0", (slug,)
    ).fetchone()


def get_station_by_id(conn, station_id: str, *, include_deleting: bool = False):
    if include_deleting:
        return conn.execute("SELECT * FROM stations WHERE id = ?", (station_id,)).fetchone()
    return conn.execute(
        "SELECT * FROM stations WHERE id = ? AND deleting = 0", (station_id,)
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


def station_payload(settings, row, *, base: str | None = None, include_runtime: bool = True) -> dict:
    base = base or settings.public_base_url
    payload = _station_fields(row)
    payload["urls"] = station_urls(base, row["slug"])
    payload["origins"] = station_origins_urls(settings, row["slug"])
    payload["desired"] = row["desired_state"]
    payload["desired_state"] = row["desired_state"]
    payload["observed_state"] = row["observed_state"]
    if include_runtime:
        payload["runtime"] = {
            "desired_state": row["desired_state"],
            "observed_state": row["observed_state"],
            "last_error": row["last_lifecycle_error"],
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
        "state": anu_status.get("state"),
        "last_check_at": anu_status.get("last_check_at"),
        "last_error": anu_status.get("last_error"),
        "key_masked": anu_status.get("key_masked"),
        "key_digest": anu_status.get("key_digest"),
        "generation": anu_status.get("generation"),
        "quota": anu_status.get("quota"),
        "sources": anu_status.get("sources"),
        "last_used": anu_status.get("last_used"),
        "last_source": anu_status.get("last_source"),
        "last_used_source": anu_status.get("last_used_source"),
        "last_used_at": anu_status.get("last_used_at"),
    }
    return {
        "bitrate": bitrate,
        "schedule_timezone": timezone_name,
        "default_transition": transition,
        "stream_name": row["stream_name"] or row["name"],
        "anu": anu_view,
    }


def runtime_effective_payload(conn, settings, row, qrng) -> dict:
    eff = effective_settings(conn, settings, row, qrng)
    base = settings.public_base_url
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
        "public_base_url": base,
        "public_origins": list(settings.public_origins or ()),
        "urls": station_urls(base, row["slug"]),
        "origins": station_origins_urls(settings, row["slug"]),
        "revision": int(row["revision"]),
    }


def config_payload(conn, settings, row, qrng, *, base: str | None = None) -> dict:
    defaults = defaults_payload(conn)
    eff = effective_settings(conn, settings, row, qrng)
    station = station_payload(settings, row, base=base)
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
        },
        "effective": effective_view,
        "defaults": defaults_view,
        "supported": BURSTS,
        "urls": station["urls"],
        "origins": station["origins"],
        "anu": eff["anu"],
    }


def account_station_rows(conn, account) -> list:
    if account.get("role") == "owner":
        return conn.execute(
            "SELECT * FROM stations WHERE deleting = 0" + _station_order_sql()
        ).fetchall()
    return conn.execute(
        "SELECT s.* FROM stations s JOIN station_admins sa ON sa.station_id = s.id "
        "WHERE sa.account_id = ? AND s.deleting = 0 "
        "ORDER BY s.order_index ASC, s.created_at ASC, s.id ASC",
        (account["id"],),
    ).fetchall()


def account_station_payloads(conn, settings, account) -> list[dict]:
    return [station_payload(settings, row) for row in account_station_rows(conn, account)]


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
    min_free = int(getattr(settings, "min_free_bytes", 0) or 0)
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
        "SELECT id, icon, color FROM stations WHERE deleting = 0"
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
    if not isinstance(body, dict):
        raise ApiError(422, "invalid_body", "Некорректный запрос.")
    is_owner = account.get("role") == "owner"
    if not is_owner and not account.get("can_create"):
        raise ApiError(
            403,
            "create_forbidden",
            "У вас нет права создавать радиостанции.",
        )
    idem_key = str(
        idempotency_key or body.get("idempotency_key") or ""
    ).strip()[:200]
    request_hash = _request_hash(body)
    lookup_now = clock.now()
    if idem_key:
        with db.transaction(conn):
            existing = _idempotency_lookup(
                conn, "station_create", idem_key, account["id"], request_hash, lookup_now
            )
        if existing is not None:
            return (*existing, False) if include_created else existing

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

    # Resource sanity check + ledger reservation happen before any registry
    # or filesystem change and are released on success and failure.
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
    lookup_now = now
    now_text = to_iso(now) or ""
    created_dir: Path | None = None
    used_provision_helper = False
    provision_helper = getattr(runner, "provision", None) if runner is not None else None
    try:
        with db.transaction(conn):
            if idem_key:
                existing = _idempotency_lookup(
                    conn, "station_create", idem_key, account["id"], request_hash, now
                )
                if existing is not None:
                    return (*existing, False) if include_created else existing
            slug = requested_slug
            if slug is None:
                slug = make_unique_slug(conn, name or "station")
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
            if not callable(provision_helper) and directory.exists():
                raise ApiError(500, "station_dir_exists", "Каталог станции уже существует.")
            if not callable(provision_helper):
                created_dir = directory
            row_values = {
                "id": station_id,
                "slug": slug,
                "name": name,
                "description": description or "",
                "genre": genre or "",
                "stream_name": stream_name,
                "icon": icon,
                "color": color,
                "visible": 1 if visible_value else 0,
                "order_index": order_index,
                "port": port,
                "data_dir": str(directory),
                "created_at": now_text,
                "updated_at": now_text,
                "revision": 1,
                "deleting": 0,
                "deleting_started_at": None,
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
            row = conn.execute("SELECT * FROM stations WHERE id = ?", (station_id,)).fetchone()
            if callable(provision_helper):
                used_provision_helper = True
                try:
                    provision_helper(station_id, slug, port, name)
                except Exception as exc:  # noqa: BLE001
                    raise ApiError(
                        502,
                        "station_provision_failed",
                        "Не удалось подготовить службы станции. Изменения отменены.",
                    ) from exc
                write_station_config_file(settings, row, conn)
            else:
                create_station_layout(settings, row_values)
                write_station_config_file(settings, row, conn)
            payload = config_payload(conn, settings, row, qrng)
            payload["can_create"] = True
            db.log_audit(
                conn,
                now_text,
                account["id"],
                "station.create",
                station_id,
                {"slug": slug, "port": port},
            )
            if idem_key:
                _idempotency_store(
                    conn,
                    "station_create",
                    idem_key,
                    account["id"],
                    request_hash,
                    201,
                    payload,
                    now,
                )
            result = (201, payload, True) if include_created else (201, payload)
        return result
    except BaseException as exc:
        if used_provision_helper:
            deprovision = getattr(runner, "deprovision", None) if runner is not None else None
            if callable(deprovision):
                try:
                    deprovision(station_id if "station_id" in locals() else "")
                except Exception:  # noqa: BLE001
                    pass
        if created_dir is not None and created_dir.exists():
            shutil.rmtree(created_dir, ignore_errors=True)
        if isinstance(exc, OSError):
            raise ApiError(
                500,
                "station_create_failed",
                "Не удалось подготовить каталоги станции. Изменения отменены.",
            ) from exc
        raise
    finally:
        effective_ledger.release_owner(create_owner, settings=settings)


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

    from .runtime import make_runner, run_lifecycle

    effective_runner = make_runner(settings, runner) if runner is not None else None
    if effective_runner is not None:
        try:
            run_lifecycle(effective_runner, station_id, "stop_backend")
        except Exception:  # noqa: BLE001 - best effort cleanup
            pass
        deprovision = getattr(effective_runner, "deprovision", None)
        if callable(deprovision):
            try:
                deprovision(station_id)
            except Exception:  # noqa: BLE001
                pass
    directory = station_dir(settings, station_id)
    try:
        if directory.exists():
            shutil.rmtree(directory, ignore_errors=True)
    except OSError:
        pass
    now_text = now_iso(clock)
    with db.transaction(conn):
        restore_slug_history_after_failed_create(conn, station_id, now_text)
        conn.execute("DELETE FROM station_admins WHERE station_id = ?", (station_id,))
        conn.execute("DELETE FROM station_anu_state WHERE station_id = ?", (station_id,))
        conn.execute("DELETE FROM stations WHERE id = ?", (station_id,))
        if idempotency_key and account_id:
            conn.execute(
                "DELETE FROM idempotency_keys WHERE scope = 'station_create' "
                "AND idempotency_key = ? AND account_id = ?",
                (idempotency_key, account_id),
            )
        db.log_audit(
            conn,
            now_text,
            account_id,
            "station.create.rollback",
            station_id,
            {},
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
        params = list(values.values())
        conn.execute(
            f"UPDATE stations SET {assignments}, revision = revision + 1, updated_at = ? "
            "WHERE id = ?",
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


def delete_preview(conn, settings, station_row) -> dict:
    directory = station_dir(settings, station_row["id"])
    total_bytes = 0
    files = 0

    def _walk(path: Path, *, skip_dirs: set[str] | None = None) -> int:
        total = 0
        if not path.exists():
            return 0
        skip = skip_dirs or set()
        for root, dirnames, filenames in os.walk(path, followlinks=False):
            dirnames[:] = [name for name in dirnames if name not in skip]
            for name in filenames:
                file_path = Path(root) / name
                try:
                    if file_path.is_symlink():
                        continue
                    total += int(file_path.lstat().st_size)
                except OSError:
                    continue
        return total

    try:
        if directory.exists():
            for root, _dirnames, filenames in os.walk(directory, followlinks=False):
                for name in filenames:
                    path = Path(root) / name
                    if path.is_symlink():
                        continue
                    try:
                        total_bytes += int(path.lstat().st_size)
                        files += 1
                    except OSError:
                        continue
    except OSError:
        pass
    music_bytes = _walk(directory / "music")
    cover_bytes = _walk(directory / "covers")
    db_bytes = 0
    for suffix in ("", "-wal", "-shm"):
        candidate = Path(f"{directory / 'app.db'}{suffix}")
        try:
            if candidate.is_file() and not candidate.is_symlink():
                db_bytes += int(candidate.stat().st_size)
        except OSError:
            pass
    tracks = None
    db_path = directory / "app.db"
    if db_path.is_file() and not db_path.is_symlink():
        try:
            import sqlite3

            read_conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=2)
            try:
                tracks = int(
                    read_conn.execute("SELECT COUNT(*) FROM tracks").fetchone()[0]
                )
            finally:
                read_conn.close()
        except (sqlite3.Error, OSError, ValueError):
            tracks = None
    running = station_row["desired_state"] == "playing" or station_row["observed_state"] == "running"
    backup_running = conn.execute(
        "SELECT COUNT(*) AS c FROM backups WHERE station_id = ? AND state IN ('queued','running','cancelling')",
        (station_row["id"],),
    ).fetchone()["c"]
    sizes = {
        "total_bytes": total_bytes,
        "data_bytes": total_bytes,
        "music_bytes": music_bytes,
        "cover_bytes": cover_bytes,
        "db_bytes": db_bytes,
        "tracks": tracks,
    }
    station_view = station_payload(settings, station_row)
    station_view.update(
        {
            "sizes": sizes,
            "storage": sizes,
            "total_bytes": total_bytes,
            "bytes": total_bytes,
            "music_bytes": music_bytes,
            "cover_bytes": cover_bytes,
            "db_bytes": db_bytes,
            "tracks": tracks,
            "active_air": running,
            "active_stream": running,
            "desired": station_row["desired_state"],
            "desired_state": station_row["desired_state"],
            "status": "off" if station_row["desired_state"] == "stopped" else None,
        }
    )
    return {
        "station": station_view,
        "station_id": station_row["id"],
        "slug": station_row["slug"],
        "name": station_row["name"],
        "confirm_name": station_row["name"],
        "data_bytes": total_bytes,
        "total_bytes": total_bytes,
        "bytes": total_bytes,
        "sizes": sizes,
        "file_count": files,
        "tracks": tracks,
        "music_bytes": music_bytes,
        "cover_bytes": cover_bytes,
        "db_bytes": db_bytes,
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
        "can_delete": True,
        "requires_owner": True,
        "warning": "Удаление необратимо. Музыка, история и настройки станции будут удалены.",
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
    confirm_name = str(body.get("confirm_name") or "")
    if confirm_name != station_row["name"]:
        raise ApiError(
            422,
            "confirm_name_mismatch",
            "Для удаления введите точное название станции.",
            {"confirm_name": "Название не совпадает."},
        )
    station_id = station_row["id"]
    slug = station_row["slug"]
    now_text = now_iso(clock)
    with db.transaction(conn):
        conn.execute(
            "UPDATE stations SET deleting = 1, deleting_started_at = ?, updated_at = ?, "
            "revision = revision + 1 WHERE id = ? AND deleting = 0",
            (now_text, now_text, station_id),
        )
        db.log_audit(conn, now_text, actor_id, "station.delete.begin", station_id, {"slug": slug})
    try:
        from .runtime import make_runner, run_lifecycle

        effective_runner = make_runner(settings, runner)
        run_lifecycle(effective_runner, station_id, "stop")
        deprovision = getattr(effective_runner, "deprovision", None)
        if callable(deprovision):
            try:
                deprovision(station_id)
            except Exception:  # noqa: BLE001 - stop already removed deleting station
                pass
    except Exception:
        with db.transaction(conn):
            conn.execute(
                "UPDATE stations SET deleting = 0, deleting_started_at = NULL WHERE id = ?",
                (station_id,),
            )
        raise
    directory = station_dir(settings, station_id)
    try:
        if directory.exists():
            shutil.rmtree(directory)
    except OSError:
        raise ApiError(
            500,
            "delete_incomplete",
            "Не удалось полностью удалить данные станции. Повторите операцию позже.",
        ) from None
    with db.transaction(conn):
        finish_stamp = now_iso(clock)
        record_slug_history(conn, slug, station_id, finish_stamp, release=True)
        conn.execute("DELETE FROM stations WHERE id = ?", (station_id,))
        conn.execute("DELETE FROM station_admins WHERE station_id = ?", (station_id,))
        db.log_audit(conn, finish_stamp, actor_id, "station.delete.complete", station_id, {"slug": slug})
    return {"ok": True, "deleted_station_id": station_id, "slug": slug}


def recover_pending_deletions(settings, clock, runner) -> int:
    """Resume interrupted station deletions safely at startup."""

    from .runtime import make_runner, run_lifecycle

    conn = db.open_db(settings)
    recovered = 0
    try:
        rows = conn.execute(
            "SELECT * FROM stations WHERE deleting = 1 ORDER BY created_at ASC"
        ).fetchall()
        for row in rows:
            station_id = row["id"]
            try:
                run_lifecycle(make_runner(settings, runner), station_id, "stop")
            except Exception:
                continue
            directory = station_dir(settings, station_id)
            try:
                if directory.exists():
                    shutil.rmtree(directory)
            except OSError:
                continue
            with db.transaction(conn):
                recover_stamp = now_iso(clock)
                record_slug_history(conn, row["slug"], station_id, recover_stamp, release=True)
                conn.execute("DELETE FROM stations WHERE id = ?", (station_id,))
                conn.execute("DELETE FROM station_admins WHERE station_id = ?", (station_id,))
                db.log_audit(
                    conn,
                    recover_stamp,
                    None,
                    "station.delete.recover",
                    station_id,
                    {"slug": row["slug"]},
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
