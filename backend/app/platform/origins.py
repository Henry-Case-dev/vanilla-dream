"""Canonical public-origin roles for the platform gateway.

The deployment environment (``VD_PUBLIC_ORIGINS``) is the allowlist of valid
HTTPS origins.  The persisted platform preference ``public_primary_url`` picks
the single primary origin *inside* that allowlist; every other allowed origin
is a reserve.  The list order, the request Host, health checks and the current
audio/data origin never decide the primary role.

Existing 2.0.0 installations migrated before this module stored their
effective primary only in the station database (``settings.public_base_url``).
``ensure_primary_preference`` performs a non-destructive one-time backfill from
that validated station preference, then from the deployment seed.  Once
persisted, the preference survives restarts and is independent of environment
ordering.
"""

from __future__ import annotations

import sqlite3
from datetime import datetime
from pathlib import Path

from app.public_origins import normalize_origin, normalize_public_base
from app.util import is_relative_to, to_iso

from . import db

PREFERENCE_KEY = "public_primary_url"


def _normalize(value: str | None, settings) -> str | None:
    if not value or not isinstance(value, str):
        return None
    allow_local_http = not bool(getattr(settings, "secure_cookies", True))
    return normalize_public_base(value.strip(), allow_local_http=allow_local_http)


def deployment_origins(settings) -> tuple[str, ...]:
    """The deployment allowlist, normalized and de-duplicated in config order."""

    result: list[str] = []
    for raw in tuple(settings.public_origins or ()):
        origin = _normalize(str(raw), settings)
        if origin and origin not in result:
            result.append(origin)
    if not result:
        seed = _normalize(settings.public_base_url, settings)
        if seed:
            result.append(seed)
    return tuple(result)


def _station_primary_candidate(settings, allowlist: tuple[str, ...]) -> str | None:
    """Read a validated legacy/station effective ``public_base_url`` value."""

    root = Path(settings.data_dir).resolve()
    try:
        conn = db.open_db(settings)
    except sqlite3.Error:
        return None
    try:
        rows = conn.execute(
            "SELECT id, data_dir FROM stations "
            "WHERE provision_state = 'ready' AND deleting = 0 "
            "ORDER BY order_index ASC, created_at ASC, id ASC"
        ).fetchall()
    except sqlite3.Error:
        rows = []
    finally:
        conn.close()
    for row in rows:
        try:
            directory = Path(row["data_dir"] or (root / row["id"])).resolve()
        except OSError:
            continue
        if not is_relative_to(directory, root):
            continue
        station_db = directory / "app.db"
        if not station_db.is_file() or station_db.is_symlink():
            continue
        try:
            # immutable=1 prevents read-only metadata lookup from creating
            # WAL/SHM sidecars owned by the gateway user in the station dir.
            station = sqlite3.connect(
                f"file:{station_db}?mode=ro&immutable=1", uri=True, timeout=1.0
            )
            try:
                found = station.execute(
                    "SELECT value FROM settings WHERE key = 'public_base_url'"
                ).fetchone()
            finally:
                station.close()
        except (sqlite3.Error, OSError):
            continue
        if not found:
            continue
        candidate = _normalize(str(found[0]), settings)
        if candidate and candidate in allowlist:
            return candidate
    return None


def ensure_primary_preference(
    settings, conn: sqlite3.Connection, now: datetime | None = None
) -> str:
    """Validate/backfill ``public_primary_url`` without touching other tables."""

    allowlist = deployment_origins(settings)
    stored = db.get_setting(conn, PREFERENCE_KEY)
    normalized = _normalize(stored, settings)
    owner_selected = db.get_setting(conn, "public_primary_owner_set") == "1"
    if normalized and normalized in allowlist:
        if owner_selected:
            return normalized
        # Existing 2.0.0 installs had no persisted platform preference; a
        # regression backfill could have seeded the env fallback (DuckDNS)
        # before the station DB was readable. Reconcile from the validated
        # station effective URL until the owner explicitly chooses primary.
        candidate = _station_primary_candidate(settings, allowlist)
        if candidate and candidate != normalized:
            stamp = to_iso(now) or to_iso(datetime.now().astimezone()) or ""
            with db.transaction(conn):
                db.set_setting(conn, PREFERENCE_KEY, candidate, stamp)
                db.set_setting(conn, "public_primary_owner_set", "0", stamp)
            return candidate
        return normalized
    candidate = _station_primary_candidate(settings, allowlist)
    if candidate is None:
        seed = _normalize(settings.public_base_url, settings)
        if seed in allowlist:
            candidate = seed
    if candidate is None:
        candidate = allowlist[0] if allowlist else settings.public_base_url
    stamp = to_iso(now) or to_iso(datetime.now().astimezone()) or ""
    with db.transaction(conn):
        db.set_setting(conn, PREFERENCE_KEY, candidate, stamp)
    return candidate


def validate_primary(settings, value: str) -> str:
    allowlist = deployment_origins(settings)
    candidate = _normalize(value, settings)
    if not candidate or candidate not in allowlist:
        raise ValueError("primary origin must be a configured public origin")
    return candidate


def assemble(allowlist: tuple[str, ...], primary: str) -> dict:
    if not allowlist:
        allowlist = (primary,)
    primary = primary if primary in allowlist else allowlist[0]
    ordered = [primary, *(origin for origin in allowlist if origin != primary)]
    entries = []
    reserves = []
    for origin in ordered:
        host = origin.removeprefix("https://").removeprefix("http://")
        is_primary = origin == primary
        entry = {
            "id": host,
            "label": host,
            "origin": origin,
            "primary": is_primary,
            "reserve": not is_primary,
            "role": "primary" if is_primary else "reserve",
        }
        entries.append(entry)
        if not is_primary:
            reserves.append(entry)
    return {
        "primary": primary,
        "primary_url": primary,
        "primary_id": entries[0]["id"],
        "reserve": reserves[0]["origin"] if reserves else None,
        "reserve_url": reserves[0]["origin"] if reserves else None,
        "reserves": reserves,
        "allowlist": list(allowlist),
        "origins": entries,
    }


def resolve(conn: sqlite3.Connection | None, settings) -> dict:
    allowlist = deployment_origins(settings)
    primary = None
    if conn is not None:
        try:
            stored = db.get_setting(conn, PREFERENCE_KEY)
        except sqlite3.Error:
            stored = None
        candidate = _normalize(stored, settings)
        if candidate and candidate in allowlist:
            primary = candidate
    if primary is None:
        seed = _normalize(settings.public_base_url, settings)
        if seed in allowlist:
            primary = seed
    if primary is None:
        primary = allowlist[0] if allowlist else settings.public_base_url
    return assemble(allowlist, primary)
