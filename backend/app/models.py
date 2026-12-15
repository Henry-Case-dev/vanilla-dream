"""Row -> API payload mapping helpers."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from typing import Any
from urllib.parse import quote

from .config import (
    SYSTEM_PLAYLIST_DESCRIPTION,
    SYSTEM_PLAYLIST_ID,
    SYSTEM_PLAYLIST_NAME,
    Settings,
    public_api_prefix,
)

SOURCE_LABELS = {
    "override": "Ручной выбор",
    "schedule": "Расписание",
    "rotation": "Ротация",
    "playlist": "Плейлист",
    "library": "Вся медиатека",
    "manual": "Ручная очередь",
}

STATE_LABELS = {
    "off": "Остановлено",
    "starting": "Запускается",
    "on_air": "В эфире",
    "no_music": "Нет музыки",
    "reconnecting": "Восстанавливает соединение",
    "error": "Ошибка",
}

REPEAT_MODES = ("none", "all", "one")
ROTATION_MODES = ("sequential", "by_count", "random")
TRANSITIONS = ("after_track", "immediate")


def _value(row: sqlite3.Row | dict[str, Any], key: str, default: Any = None) -> Any:
    if isinstance(row, sqlite3.Row):
        return row[key] if key in row.keys() else default
    return row.get(key, default)


def cover_version(row: sqlite3.Row | dict[str, Any]) -> str | None:
    """Cache-busting version for the public track cover URL.

    The cover endpoint is cached for 300 s, so a replaced or edited cover must
    get a new URL. Both timestamps use the same ISO format; the newest wins.
    The effective cover file name is folded in as a short token, so a new image
    also busts the cache even when two changes share one timestamp (or a mocked
    clock is frozen). Without any timestamp the plain URL is kept.
    """

    candidates = [
        str(value)
        for value in (_value(row, "updated_at"), _value(row, "replaced_at"))
        if value
    ]
    if not candidates:
        return None
    stamp = max(candidates)
    cover_name = _value(row, "custom_cover_path") or _value(row, "cover_path")
    if cover_name:
        token = hashlib.sha256(str(cover_name).encode("utf-8")).hexdigest()[:8]
        return f"{stamp}-{token}"
    return stamp


def public_cover_url(
    settings: Settings,
    track_id,
    row: sqlite3.Row | dict[str, Any],
    *,
    base: str | None = None,
) -> str:
    root = (base or settings.public_base_url or "").rstrip("/")
    url = f"{root}{public_api_prefix(settings)}/cover/{track_id}"
    version = cover_version(row)
    if version:
        url += "?v=" + quote(version, safe="")
    return url


def playlist_membership_counts(
    conn: sqlite3.Connection, track_ids
) -> dict[str, int]:
    """Count user playlists (not «Вся медиатека») containing each track."""

    ids = [str(track_id) for track_id in track_ids if track_id]
    if not ids:
        return {}
    placeholders = ",".join("?" for _ in ids)
    rows = conn.execute(
        "SELECT pt.track_id AS track_id, COUNT(*) AS count "
        "FROM playlist_tracks pt JOIN playlists p ON p.id = pt.playlist_id "
        f"WHERE p.system = 0 AND pt.playlist_id <> ? AND pt.track_id IN ({placeholders}) "
        "GROUP BY pt.track_id",
        (SYSTEM_PLAYLIST_ID, *ids),
    ).fetchall()
    return {str(row["track_id"]): int(row["count"] or 0) for row in rows}


def track_payload(
    row: sqlite3.Row | dict[str, Any],
    settings: Settings,
    *,
    include_source: bool = False,
    playlists_count: int | None = None,
) -> dict[str, Any]:
    track_id = _value(row, "id")
    cover_path = _value(row, "cover_path")
    custom_cover = _value(row, "custom_cover_path")
    effective_cover = custom_cover or cover_path
    if custom_cover:
        cover_kind = "custom"
    elif cover_path:
        cover_kind = "file"
    else:
        cover_kind = "none"
    cover_url = (
        public_cover_url(settings, track_id, row) if effective_cover else None
    )
    original_cover_url = (
        f"{settings.public_base_url}{public_api_prefix(settings)}/cover/{track_id}?source=original"
        if custom_cover
        and cover_path
        and (settings.cover_dir / str(cover_path)).exists()
        else None
    )
    duplicate_of = _value(row, "duplicate_of")
    payload: dict[str, Any] = {
        "id": track_id,
        "title": _value(row, "title") or "",
        "artist": _value(row, "artist"),
        "album": _value(row, "album"),
        "genre": _value(row, "genre"),
        "year": _value(row, "year"),
        "duration": _value(row, "duration"),
        "bitrate": _value(row, "bitrate"),
        "size": _value(row, "size"),
        "ext": _value(row, "ext"),
        "cover_url": cover_url,
        "cover_kind": cover_kind,
        "is_duplicate": bool(duplicate_of),
        "duplicate_kind": _value(row, "duplicate_kind"),
        "duplicate_of": duplicate_of,
        "can_revert_cover": bool(custom_cover),
        "source_filename": _value(row, "source_filename"),
        "play_count": _value(row, "play_count", 0) or 0,
        "pending_delete": bool(_value(row, "pending_delete", 0)),
        "created_at": _value(row, "created_at"),
        "updated_at": _value(row, "updated_at"),
        "replaced_at": _value(row, "replaced_at"),
        "stream_url": f"/api/admin/tracks/{track_id}/stream",
    }
    if original_cover_url:
        payload["original_cover_url"] = original_cover_url
    if playlists_count is not None:
        payload["playlists_count"] = int(playlists_count)
    if include_source:
        payload["source_title"] = _value(row, "source_title")
        payload["source_artist"] = _value(row, "source_artist")
        payload["source_album"] = _value(row, "source_album")
        payload["source_genre"] = _value(row, "source_genre")
        payload["sha256"] = _value(row, "sha256")
        payload["path"] = _value(row, "path")
    return payload


def playlist_available_rows(
    conn: sqlite3.Connection,
    playlist_id: str,
    *,
    limit: int | None = None,
    offset: int = 0,
) -> list[sqlite3.Row]:
    if playlist_id == SYSTEM_PLAYLIST_ID:
        sql = (
            "SELECT t.*, NULL AS playlist_position FROM tracks t "
            "WHERE t.pending_delete = 0 ORDER BY t.created_at ASC, t.id ASC"
        )
        params: list[Any] = []
    else:
        sql = (
            "SELECT t.*, pt.position AS playlist_position FROM playlist_tracks pt "
            "JOIN tracks t ON t.id = pt.track_id WHERE pt.playlist_id = ? "
            "AND t.pending_delete = 0 ORDER BY pt.position ASC"
        )
        params = [playlist_id]
    if limit is not None:
        sql += " LIMIT ? OFFSET ?"
        params.extend([max(0, int(limit)), max(0, int(offset))])
    return conn.execute(sql, params).fetchall()


def playlist_available_ids(conn: sqlite3.Connection, playlist_id: str) -> list[str]:
    return [str(row["id"]) for row in playlist_available_rows(conn, playlist_id)]


def playlist_stats(conn: sqlite3.Connection, playlist_id: str) -> dict[str, int | float]:
    if playlist_id == SYSTEM_PLAYLIST_ID:
        row = conn.execute(
            "SELECT "
            "COALESCE(SUM(CASE WHEN pending_delete = 0 THEN 1 ELSE 0 END), 0) AS count, "
            "COALESCE(SUM(CASE WHEN pending_delete = 0 THEN duration ELSE 0 END), 0) AS duration, "
            "COALESCE(SUM(CASE WHEN pending_delete = 1 THEN 1 ELSE 0 END), 0) AS pending, "
            "COALESCE(SUM(CASE WHEN pending_delete = 1 THEN size ELSE 0 END), 0) AS pending_bytes "
            "FROM tracks"
        ).fetchone()
    else:
        row = conn.execute(
            "SELECT COALESCE(SUM(CASE WHEN t.pending_delete = 0 THEN 1 ELSE 0 END), 0) AS count, "
            "COALESCE(SUM(CASE WHEN t.pending_delete = 0 THEN t.duration ELSE 0 END), 0) AS duration, "
            "COALESCE(SUM(CASE WHEN t.pending_delete = 1 THEN 1 ELSE 0 END), 0) AS pending, "
            "COALESCE(SUM(CASE WHEN t.pending_delete = 1 THEN t.size ELSE 0 END), 0) AS pending_bytes "
            "FROM playlist_tracks pt JOIN tracks t ON t.id = pt.track_id "
            "WHERE pt.playlist_id = ?",
            (playlist_id,),
        ).fetchone()
    return {
        "count": int(row["count"] or 0),
        "duration": float(row["duration"] or 0.0),
        "pending_delete_count": int(row["pending"] or 0),
        "pending_delete_bytes": int(row["pending_bytes"] or 0),
    }


def playlist_auto_cover(conn: sqlite3.Connection, playlist_id: str) -> str | None:
    if playlist_id == SYSTEM_PLAYLIST_ID:
        row = conn.execute(
            "SELECT COALESCE(custom_cover_path, cover_path) AS cover FROM tracks "
            "WHERE pending_delete = 0 "
            "AND COALESCE(custom_cover_path, cover_path) IS NOT NULL "
            "AND COALESCE(custom_cover_path, cover_path) != '' "
            "ORDER BY created_at ASC, id ASC LIMIT 1"
        ).fetchone()
    else:
        row = conn.execute(
            "SELECT COALESCE(t.custom_cover_path, t.cover_path) AS cover "
            "FROM playlist_tracks pt JOIN tracks t ON t.id = pt.track_id "
            "WHERE pt.playlist_id = ? AND t.pending_delete = 0 "
            "AND COALESCE(t.custom_cover_path, t.cover_path) IS NOT NULL "
            "AND COALESCE(t.custom_cover_path, t.cover_path) != '' "
            "ORDER BY pt.position ASC LIMIT 1",
            (playlist_id,),
        ).fetchone()
    return str(row["cover"]) if row and row["cover"] else None


def playlist_payload(
    conn: sqlite3.Connection,
    row: sqlite3.Row | dict[str, Any],
    settings: Settings,
    now=None,
) -> dict[str, Any]:
    from .util import parse_iso

    playlist_id = str(_value(row, "id"))
    stats = playlist_stats(conn, playlist_id)
    custom_cover = _value(row, "cover_path")
    auto_cover = None if custom_cover else playlist_auto_cover(conn, playlist_id)
    cover_kind = "custom" if custom_cover else ("auto" if auto_cover else "none")
    updated_at = _value(row, "updated_at")
    version = 0
    parsed = parse_iso(updated_at)
    if parsed is not None:
        version = int(parsed.timestamp())
    cover_url = None
    if cover_kind != "none":
        cover_url = (
            f"{settings.public_base_url}{public_api_prefix(settings)}/playlist-cover/{playlist_id}"
            f"?v={version}"
        )
    system = bool(_value(row, "system", 0)) or playlist_id == SYSTEM_PLAYLIST_ID
    name = _value(row, "name")
    description = _value(row, "description")
    if system:
        name = SYSTEM_PLAYLIST_NAME
        description = SYSTEM_PLAYLIST_DESCRIPTION
    repeat_governed_by = None
    try:
        from . import queue_engine

        repeat_governed_by = queue_engine.repeat_governed_by(conn, playlist_id, now)
    except Exception:  # noqa: BLE001 - payload remains usable during startup
        repeat_governed_by = None
    return {
        "id": playlist_id,
        "name": name,
        "description": description,
        "system": system,
        "shuffle": bool(_value(row, "shuffle", 0)),
        "repeat_mode": _value(row, "repeat_mode", "none") or "none",
        "repeat_governed_by": repeat_governed_by,
        "cover_url": cover_url,
        "cover_kind": cover_kind,
        "track_count": stats["count"],
        "duration": stats["duration"],
        "pending_delete_count": stats["pending_delete_count"],
        "pending_delete_bytes": stats["pending_delete_bytes"],
        "created_at": _value(row, "created_at"),
        "updated_at": updated_at,
    }


def source_payload(conn: sqlite3.Connection, kind: str | None, ref: str | None) -> dict[str, Any]:
    playlist_id = None
    name = SOURCE_LABELS.get(kind or "", "Источник")
    if ref:
        parts = ref.split(":")
        if "playlist" in parts:
            index = parts.index("playlist")
            if index + 1 < len(parts):
                playlist_id = parts[index + 1]
        if "item" in parts:
            index = parts.index("item")
            if index + 1 < len(parts):
                item = conn.execute(
                    "SELECT ri.playlist_id, p.name FROM rotation_items ri "
                    "LEFT JOIN playlists p ON p.id = ri.playlist_id WHERE ri.id = ?",
                    (parts[index + 1],),
                ).fetchone()
                if item and item["playlist_id"]:
                    playlist_id = item["playlist_id"]
                    name = f"Ротация · {item['name'] or 'без названия'}"
        if playlist_id:
            row = conn.execute("SELECT name FROM playlists WHERE id = ?", (playlist_id,)).fetchone()
            if row:
                name = row["name"]
        if kind == "schedule":
            rule = rule_id_from_ref(ref)
            if rule:
                row = conn.execute(
                    "SELECT name FROM schedule_rules WHERE id = ?", (rule,)
                ).fetchone()
                if row and row["name"]:
                    name = f"Расписание · {row['name']}"
    return {
        "kind": kind or "unknown",
        "label": SOURCE_LABELS.get(kind or "", "Источник"),
        "playlist_id": playlist_id,
        "name": name,
    }


def rule_id_from_ref(ref: str | None) -> str | None:
    if not ref:
        return None
    parts = ref.split(":")
    if parts and parts[0] == "schedule" and len(parts) > 1:
        return parts[1]
    if parts and parts[0] == "override" and len(parts) > 1:
        return None
    return None


def schedule_rule_payload(conn: sqlite3.Connection, row: sqlite3.Row) -> dict[str, Any]:
    days = []
    try:
        days = json.loads(row["days"])
    except (TypeError, ValueError):
        days = []
    return {
        "id": row["id"],
        "name": row["name"],
        "playlist_id": row["playlist_id"],
        "use_rotation": bool(row["rotation"]),
        "days": [int(day) for day in days],
        "start": minutes_to_hhmm(int(row["start_min"])),
        "end": minutes_to_hhmm(int(row["end_min"])),
        "start_min": int(row["start_min"]),
        "end_min": int(row["end_min"]),
        "enabled": bool(row["enabled"]),
        "priority": int(row["priority"]),
        "transition": row["transition"] or "after_track",
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def minutes_to_hhmm(minutes: int) -> str:
    minutes = int(minutes) % (24 * 60)
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


def hhmm_to_minutes(value: str) -> int:
    text = str(value or "").strip()
    if ":" not in text:
        raise ValueError("time")
    hours_text, minutes_text = text.split(":", 1)
    hours = int(hours_text)
    minutes = int(minutes_text)
    if not (0 <= hours <= 24) or not (0 <= minutes < 60):
        raise ValueError("time")
    total = hours * 60 + minutes
    if total > 24 * 60:
        raise ValueError("time")
    return total % (24 * 60)
