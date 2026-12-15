"""Persistent shared disk reservation ledger for station runtimes and gateway ops.

The gateway runs as a single worker process, but reservations and the
gateway's own backup/restore/create claims are persisted in the platform SQLite
database so a gateway restart does not forget station reservations. Every
reserve/release runs under a process lock and a serialized SQLite transaction
(``BEGIN IMMEDIATE``), so concurrent stations and platform operations cannot
overbook the filesystem beyond the configured OS/Adminbot reserve floor.
"""

from __future__ import annotations

import shutil
import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path

from . import db

# Small reservation protecting station directory/config creation.
STATION_CREATE_RESERVE_BYTES = 64 * 1024
GATEWAY_CLAIM_KINDS = ("backup", "restore", "create")
DISK_RESERVE_SETTING_KEY = "disk_reserve_bytes"

# Lower bound for the owner-configured system reserve (512 MiB).
#
# The VPS is shared with Adminbot and normal OS services. Even a short burst of
# journal/apt logs, SQLite WAL/checkpoint work for the platform and station
# databases, temporary upload/export spool files and service restarts needs
# headroom; disallowing 0 (or a few KiB) prevents an accidental one-click
# removal of that protection while leaving the default 3 GiB and larger values
# untouched. It is not a percentage or a media quota and deliberately small
# enough for modest disks; operations that free space are never blocked by it.
MIN_SYSTEM_RESERVE_BYTES = 512 * 1024 * 1024


def effective_reserve_bytes(value: int | None) -> int | None:
    """Apply the fail-safe minimum to a persisted owner reserve value."""

    if value is None:
        return None
    return max(MIN_SYSTEM_RESERVE_BYTES, int(value))


def parse_reserve_bytes(raw) -> int | None:
    """Parse a persisted reserve value; invalid/negative values are ignored."""

    if raw is None:
        return None
    if isinstance(raw, bool):
        return None
    if isinstance(raw, int):
        return raw if raw >= 0 else None
    try:
        value = int(str(raw).strip())
    except (TypeError, ValueError):
        return None
    return value if value >= 0 else None


def default_floor_bytes(settings) -> int:
    configured = getattr(settings, "disk_reserve_bytes", None)
    if configured is not None and not isinstance(configured, bool):
        try:
            return max(0, int(configured))
        except (TypeError, ValueError):
            pass
    try:
        return max(0, int(getattr(settings, "min_free_bytes", 0) or 0))
    except (TypeError, ValueError):
        return 0


def persisted_reserve_bytes(settings, conn=None) -> int | None:
    """Read the owner-configured system reserve from platform_settings.

    Uses the caller's connection inside a ledger transaction when available;
    isolated/read-only callers open a short read-only connection and fall back
    to the environment floor when the table/file does not exist yet.
    """

    if conn is not None:
        try:
            row = conn.execute(
                "SELECT value FROM platform_settings WHERE key = ?",
                (DISK_RESERVE_SETTING_KEY,),
            ).fetchone()
        except sqlite3.Error:
            return None
        if row is None:
            return None
        return parse_reserve_bytes(row["value"] if "value" in row.keys() else row[0])
    try:
        path = Path(settings.db_path)
    except (AttributeError, TypeError):
        return None
    if not path.exists():
        return None
    try:
        uri = path.resolve().as_uri() + "?mode=ro"
        ro = sqlite3.connect(uri, uri=True, timeout=5.0)
    except (sqlite3.Error, ValueError, OSError):
        return None
    try:
        row = ro.execute(
            "SELECT value FROM platform_settings WHERE key = ?",
            (DISK_RESERVE_SETTING_KEY,),
        ).fetchone()
    except sqlite3.Error:
        row = None
    finally:
        ro.close()
    if row is None:
        return None
    return parse_reserve_bytes(row[0])

_DISK_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS disk_reservations (
    owner_id TEXT PRIMARY KEY,
    station_id TEXT,
    kind TEXT NOT NULL DEFAULT 'station',
    reserved_bytes INTEGER NOT NULL DEFAULT 0 CHECK(reserved_bytes >= 0),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_disk_reservations_station
    ON disk_reservations(station_id);
"""


def _now_iso() -> str:
    return (
        datetime.now(timezone.utc)
        .isoformat(timespec="milliseconds")
        .replace("+00:00", "Z")
    )


class DiskLedger:
    """Atomic per-owner reservation accounting over real free space."""

    def __init__(
        self,
        settings=None,
        disk_usage=None,
        settings_getter=None,
    ) -> None:
        self._lock = threading.RLock()
        self._settings = settings
        self._settings_getter = settings_getter
        self._disk_usage = disk_usage

    def _resolve_settings(self, settings=None):
        if settings is not None:
            self._settings = settings
            return settings
        if self._settings_getter is not None:
            current = self._settings_getter()
            if current is not None:
                self._settings = current
                return current
        if self._settings is None:
            raise RuntimeError("disk ledger settings are not configured")
        return self._settings

    def _open(self, settings):
        conn = db.open_db(settings)
        try:
            # init_db creates this table; the lazy guard keeps isolated callers
            # and migrated databases working without requiring another boot.
            try:
                conn.execute("SELECT 1 FROM disk_reservations LIMIT 1").fetchone()
            except sqlite3.OperationalError:
                conn.executescript(_DISK_SCHEMA_SQL)
        except sqlite3.Error:
            conn.close()
            raise
        return conn

    def _usage_fn(self, settings):
        return (
            self._disk_usage
            or getattr(settings, "disk_usage", None)
            or shutil.disk_usage
        )

    def floor_bytes(self, settings=None, conn=None) -> int:
        settings = self._resolve_settings(settings)
        persisted = persisted_reserve_bytes(settings, conn)
        if persisted is not None:
            # Legacy/hand-edited values below the safe minimum fail safe to the
            # minimum instead of silently disabling the reserve. The stored
            # value is not rewritten until the owner saves a new setting.
            return effective_reserve_bytes(persisted)
        return default_floor_bytes(settings)

    def probe(self, settings=None, target=None) -> tuple[int, int]:
        settings = self._resolve_settings(settings)
        usage_fn = self._usage_fn(settings)
        base = Path(target) if target is not None else Path(settings.data_dir)
        candidates = [base, base.parent, Path(settings.data_dir), Path(settings.db_path).parent]
        seen = []
        last_error: OSError | None = None
        for candidate in candidates:
            if candidate in seen:
                continue
            seen.append(candidate)
            try:
                usage = usage_fn(candidate)
                return int(usage.free), int(usage.total)
            except OSError as exc:
                last_error = exc
                continue
        if last_error is not None:
            raise last_error
        raise OSError("disk usage probe failed")

    def _lock_usage(self, settings, target=None) -> tuple[int, int]:
        # Kept for compatibility with the original helper name used in tests.
        return self.probe(settings, target)

    @staticmethod
    def _sum_rows(rows) -> int:
        return int(sum(int(row["reserved_bytes"] or 0) for row in rows))

    def reserved_bytes(self, owner_id: str | None = None, *, settings=None) -> int:
        settings = self._resolve_settings(settings)
        with self._lock:
            conn = self._open(settings)
            try:
                if owner_id is not None:
                    row = conn.execute(
                        "SELECT reserved_bytes FROM disk_reservations WHERE owner_id = ?",
                        (str(owner_id),),
                    ).fetchone()
                    return int(row["reserved_bytes"] or 0) if row is not None else 0
                rows = conn.execute(
                    "SELECT reserved_bytes FROM disk_reservations"
                ).fetchall()
                return self._sum_rows(rows)
            finally:
                conn.close()

    def reserved_for(self, owner_id: str, *, settings=None) -> int:
        return self.reserved_bytes(owner_id, settings=settings)

    def available_bytes(self, settings=None, target=None) -> int:
        settings = self._resolve_settings(settings)
        with self._lock:
            conn = self._open(settings)
            try:
                rows = conn.execute(
                    "SELECT reserved_bytes FROM disk_reservations"
                ).fetchall()
                reserved_total = self._sum_rows(rows)
                floor = self.floor_bytes(settings, conn=conn)
            finally:
                conn.close()
            free, _total = self.probe(settings, target)
            return max(0, free - floor - reserved_total)

    def status(self, settings=None, target=None) -> dict:
        """Atomic aggregate view of the real filesystem and shared ledger."""

        settings = self._resolve_settings(settings)
        with self._lock:
            conn = self._open(settings)
            try:
                rows = conn.execute(
                    "SELECT reserved_bytes FROM disk_reservations"
                ).fetchall()
                reserved_total = self._sum_rows(rows)
                floor = self.floor_bytes(settings, conn=conn)
                free, total = self.probe(settings, target)
            finally:
                conn.close()
        used = max(0, total - free)
        available = max(0, free - floor - reserved_total)
        return {
            "ok": True,
            "available": True,
            "total_bytes": total,
            "used_bytes": used,
            "free_bytes": free,
            "reserved_bytes": reserved_total,
            "system_reserve_bytes": floor,
            "available_bytes": available,
        }

    def reserve(
        self,
        settings=None,
        station_id: str | None = None,
        amount: int = 0,
        *,
        owner_id: str | None = None,
        kind: str = "station",
        target=None,
    ) -> dict:
        settings = self._resolve_settings(settings)
        owner = str(owner_id or station_id or "")
        if not owner:
            raise ValueError("disk reservation requires an owner or station id")
        amount = int(amount)
        if amount < 0:
            raise ValueError("reservation amount must be non-negative")
        with self._lock:
            conn = self._open(settings)
            try:
                with db.transaction(conn):
                    free, total = self.probe(settings, target)
                    floor = self.floor_bytes(settings, conn=conn)
                    rows = conn.execute(
                        "SELECT owner_id, reserved_bytes FROM disk_reservations"
                    ).fetchall()
                    reserved_total = self._sum_rows(rows)
                    current = next(
                        (
                            int(row["reserved_bytes"] or 0)
                            for row in rows
                            if row["owner_id"] == owner
                        ),
                        0,
                    )
                    available = free - floor - reserved_total
                    if amount == 0:
                        result = {
                            "ok": available >= 0,
                            "station_id": station_id,
                            "owner_id": owner,
                            "reserved_bytes": current,
                            "total_reserved_bytes": reserved_total,
                            "available_bytes": max(0, available),
                            "free_bytes": free,
                            "total_bytes": total,
                            "floor_bytes": floor,
                        }
                        if not result["ok"]:
                            result["code"] = "insufficient_space"
                        return result
                    if amount > available:
                        return {
                            "ok": False,
                            "code": "insufficient_space",
                            "station_id": station_id,
                            "owner_id": owner,
                            "requested_bytes": amount,
                            "reserved_bytes": current,
                            "total_reserved_bytes": reserved_total,
                            "available_bytes": max(0, available),
                            "free_bytes": free,
                            "total_bytes": total,
                            "floor_bytes": floor,
                        }
                    stamp = _now_iso()
                    new_current = current + amount
                    conn.execute(
                        "INSERT INTO disk_reservations(owner_id, station_id, kind, "
                        "reserved_bytes, created_at, updated_at) VALUES(?, ?, ?, ?, ?, ?) "
                        "ON CONFLICT(owner_id) DO UPDATE SET "
                        "station_id = excluded.station_id, kind = excluded.kind, "
                        "reserved_bytes = excluded.reserved_bytes, updated_at = excluded.updated_at",
                        (owner, station_id, kind, new_current, stamp, stamp),
                    )
                    reserved_total += amount
                    available_after = free - floor - reserved_total
                    return {
                        "ok": True,
                        "station_id": station_id,
                        "owner_id": owner,
                        "reserved_bytes": new_current,
                        "total_reserved_bytes": reserved_total,
                        "available_bytes": max(0, available_after),
                        "free_bytes": free,
                        "total_bytes": total,
                        "floor_bytes": floor,
                    }
            finally:
                conn.close()

    def _release_result(
        self,
        settings,
        *,
        station_id,
        owner_id,
        released: int,
        remaining: int,
        reserved_total: int,
        target=None,
    ) -> dict:
        floor = self.floor_bytes(settings)
        available = None
        free = None
        total = None
        try:
            free, total = self.probe(settings, target)
            available = max(0, free - floor - reserved_total)
        except OSError:
            # Releasing must always succeed and drop the local claim even when
            # the filesystem probe is temporarily unavailable.
            pass
        return {
            "ok": True,
            "station_id": station_id,
            "owner_id": owner_id,
            "released_bytes": released,
            "reserved_bytes": remaining,
            "total_reserved_bytes": reserved_total,
            "available_bytes": available,
            "free_bytes": free,
            "total_bytes": total,
            "floor_bytes": floor,
        }

    def release(
        self,
        settings=None,
        station_id: str | None = None,
        amount: int = 0,
        *,
        owner_id: str | None = None,
        target=None,
    ) -> dict:
        settings = self._resolve_settings(settings)
        owner = str(owner_id or station_id or "")
        if not owner:
            raise ValueError("disk release requires an owner or station id")
        amount = int(amount)
        if amount < 0:
            raise ValueError("release amount must be non-negative")
        with self._lock:
            conn = self._open(settings)
            try:
                with db.transaction(conn):
                    row = conn.execute(
                        "SELECT station_id, reserved_bytes FROM disk_reservations "
                        "WHERE owner_id = ?",
                        (owner,),
                    ).fetchone()
                    current = int(row["reserved_bytes"] or 0) if row is not None else 0
                    row_station = row["station_id"] if row is not None else None
                    released = min(current, amount)
                    remaining = current - released
                    if remaining > 0:
                        conn.execute(
                            "UPDATE disk_reservations SET reserved_bytes = ?, updated_at = ? "
                            "WHERE owner_id = ?",
                            (remaining, _now_iso(), owner),
                        )
                    elif row is not None:
                        conn.execute(
                            "DELETE FROM disk_reservations WHERE owner_id = ?", (owner,)
                        )
                    rows = conn.execute(
                        "SELECT reserved_bytes FROM disk_reservations"
                    ).fetchall()
                    reserved_total = self._sum_rows(rows)
                resolved_station = station_id if station_id is not None else row_station
                return self._release_result(
                    settings,
                    station_id=resolved_station,
                    owner_id=owner,
                    released=released,
                    remaining=remaining,
                    reserved_total=reserved_total,
                    target=target,
                )
            finally:
                conn.close()

    def release_owner(
        self, owner_id: str, *, settings=None, target=None
    ) -> dict:
        settings = self._resolve_settings(settings)
        owner = str(owner_id)
        with self._lock:
            conn = self._open(settings)
            try:
                with db.transaction(conn):
                    row = conn.execute(
                        "SELECT station_id, reserved_bytes FROM disk_reservations "
                        "WHERE owner_id = ?",
                        (owner,),
                    ).fetchone()
                    current = int(row["reserved_bytes"] or 0) if row is not None else 0
                    row_station = row["station_id"] if row is not None else None
                    if row is not None:
                        conn.execute(
                            "DELETE FROM disk_reservations WHERE owner_id = ?", (owner,)
                        )
                    rows = conn.execute(
                        "SELECT reserved_bytes FROM disk_reservations"
                    ).fetchall()
                    reserved_total = self._sum_rows(rows)
                return self._release_result(
                    settings,
                    station_id=row_station,
                    owner_id=owner,
                    released=current,
                    remaining=0,
                    reserved_total=reserved_total,
                    target=target,
                )
            finally:
                conn.close()

    def release_station_claims(
        self, station_id: str, *, settings=None, target=None
    ) -> dict:
        """Drop only the caller station's own ``kind='station'`` claims.

        Used when a station backend restarts: its in-process reservations were
        lost with the old process, so stale row(s) must not keep blocking disk
        operations. Gateway backup/restore/create and other stations' claims
        are never touched.
        """

        settings = self._resolve_settings(settings)
        sid = str(station_id or "").strip()
        if not sid:
            raise ValueError("station id is required")
        with self._lock:
            conn = self._open(settings)
            try:
                with db.transaction(conn):
                    rows = conn.execute(
                        "SELECT owner_id, reserved_bytes FROM disk_reservations "
                        "WHERE kind = 'station' AND (station_id = ? OR owner_id = ?)",
                        (sid, sid),
                    ).fetchall()
                    released = sum(int(row["reserved_bytes"] or 0) for row in rows)
                    if rows:
                        conn.execute(
                            "DELETE FROM disk_reservations "
                            "WHERE kind = 'station' AND (station_id = ? OR owner_id = ?)",
                            (sid, sid),
                        )
                    remaining_rows = conn.execute(
                        "SELECT reserved_bytes FROM disk_reservations"
                    ).fetchall()
                    reserved_total = self._sum_rows(remaining_rows)
                return self._release_result(
                    settings,
                    station_id=sid,
                    owner_id=sid,
                    released=released,
                    remaining=0,
                    reserved_total=reserved_total,
                    target=target,
                )
            finally:
                conn.close()

    def cleanup_claims(
        self, settings=None, kinds: tuple[str, ...] = GATEWAY_CLAIM_KINDS
    ) -> int:
        """Drop orphaned gateway-owned claims after a gateway restart.

        Station claims (``kind='station'``) persist because station runtimes
        survive a gateway restart and release them on completion/error.
        """

        settings = self._resolve_settings(settings)
        cleaned_kinds = tuple(str(kind) for kind in kinds if kind)
        if not cleaned_kinds:
            return 0
        with self._lock:
            conn = self._open(settings)
            try:
                with db.transaction(conn):
                    placeholders = ", ".join("?" for _ in cleaned_kinds)
                    cur = conn.execute(
                        f"DELETE FROM disk_reservations WHERE kind IN ({placeholders})",
                        cleaned_kinds,
                    )
                    return int(cur.rowcount or 0)
            finally:
                conn.close()
