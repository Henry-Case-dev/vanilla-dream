"""Real server resource measurements and per-station usage accumulation."""

from __future__ import annotations

import os
import shutil
from pathlib import Path

from app.util import ApiError

from . import db
from .registry import station_dir


def _walk_bytes(path: Path, *, skip_dirs: set[str] | None = None) -> int:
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


def _station_usage(settings, row) -> dict:
    directory = station_dir(settings, row["id"])
    if not directory.exists():
        return {
            "station_id": row["id"],
            "slug": row["slug"],
            "name": row["name"],
            "total_bytes": 0,
            "music_bytes": 0,
            "covers_bytes": 0,
            "exports_bytes": 0,
            "database_bytes": 0,
            "runtime_bytes": 0,
            "other_bytes": 0,
            "deleting": bool(row["deleting"]),
        }
    assigned = 0
    music = _walk_bytes(directory / "music")
    covers = _walk_bytes(directory / "covers")
    exports = _walk_bytes(directory / "exports")
    runtime = _walk_bytes(directory / "runtime") + _walk_bytes(directory / "logs")
    database = 0
    for suffix in ("", "-wal", "-shm"):
        db_file = directory / f"app.db{suffix}"
        try:
            if db_file.is_file() and not db_file.is_symlink():
                database += int(db_file.stat().st_size)
        except OSError:
            pass
    total = _walk_bytes(directory)
    known = music + covers + exports + runtime + database
    other = max(0, total - known)
    assigned = total
    del assigned
    return {
        "station_id": row["id"],
        "slug": row["slug"],
        "name": row["name"],
        "total_bytes": total,
        "music_bytes": music,
        "covers_bytes": covers,
        "exports_bytes": exports,
        "database_bytes": database,
        "runtime_bytes": runtime,
        "other_bytes": other,
        "deleting": bool(row["deleting"]),
    }


def backups_usage(settings) -> dict:
    root = Path(settings.backups_dir)
    archives = 0
    temp = 0
    archive_count = 0
    if root.exists():
        for entry in os.scandir(root):
            try:
                if entry.is_dir(follow_symlinks=False):
                    if entry.name.startswith(".tmp") or entry.name.startswith("tmp-"):
                        temp += _walk_bytes(Path(entry.path))
                    continue
                if entry.is_symlink() or not entry.is_file(follow_symlinks=False):
                    continue
                size = int(entry.stat(follow_symlinks=False).st_size)
                if entry.name.startswith("."):
                    temp += size
                else:
                    archives += size
                    archive_count += 1
            except OSError:
                continue
    return {
        "archives_bytes": archives,
        "archive_count": archive_count,
        "temp_bytes": temp,
        "total_bytes": archives + temp,
    }


def _memory() -> dict | None:
    try:
        values = {}
        with open("/proc/meminfo", "r", encoding="ascii") as handle:
            for line in handle:
                name, _, rest = line.partition(":")
                parts = rest.strip().split()
                if parts and parts[0].isdigit():
                    values[name] = int(parts[0]) * 1024
        if "MemTotal" not in values:
            return None
        total = values["MemTotal"]
        available = values.get("MemAvailable")
        if available is None:
            available = (
                values.get("MemFree", 0)
                + values.get("Buffers", 0)
                + values.get("Cached", 0)
            )
        swap_total = values.get("SwapTotal", 0)
        swap_free = values.get("SwapFree", 0)
        return {
            "available": True,
            "total_bytes": total,
            "available_bytes": available,
            "used_bytes": max(0, total - available),
            "swap_total_bytes": swap_total,
            "swap_free_bytes": swap_free,
            "swap_used_bytes": max(0, swap_total - swap_free),
        }
    except OSError:
        return None


def _cpu() -> dict:
    try:
        load = os.getloadavg()
    except (AttributeError, OSError):
        load = None
    return {
        "available": True,
        "count": os.cpu_count(),
        "load_average": list(load) if load is not None else None,
    }


def _ledger_values(settings, conn, ledger=None) -> tuple[int, int]:
    from .disk import DiskLedger

    effective = ledger or DiskLedger(settings=settings)
    floor = effective.floor_bytes(settings, conn=conn)
    try:
        row = conn.execute(
            "SELECT COALESCE(SUM(reserved_bytes), 0) AS total FROM disk_reservations"
        ).fetchone()
        reserved = int(row["total"] or 0) if row is not None else 0
    except Exception:  # noqa: BLE001 - older/uninitialised DB falls back safely
        reserved = 0
    return max(0, int(floor)), max(0, int(reserved))


def resources_payload(settings, ledger=None) -> dict:
    data_dir = Path(settings.data_dir)
    data_dir.mkdir(parents=True, exist_ok=True)
    usage_fn = getattr(settings, "disk_usage", None) or shutil.disk_usage
    try:
        usage = usage_fn(data_dir)
        total = int(usage.total)
        free = int(usage.free)
        used = max(0, total - free)
    except OSError:
        raise ApiError(
            503,
            "disk_check_failed",
            "Не удалось проверить свободное место на диске.",
        ) from None
    conn = db.open_db(settings)
    try:
        station_rows = conn.execute(
            "SELECT * FROM stations WHERE provision_state = 'ready' ORDER BY order_index ASC, created_at ASC, id ASC"
        ).fetchall()
        backup_rows = conn.execute("SELECT state, size_bytes FROM backups").fetchall()
        system_reserve, reserved = _ledger_values(settings, conn, ledger)
    finally:
        conn.close()
    stations = [_station_usage(settings, row) for row in station_rows]
    backups = backups_usage(settings)
    try:
        platform_db_bytes = sum(
            Path(f"{settings.db_path}{suffix}").stat().st_size
            for suffix in ("", "-wal", "-shm")
            if Path(f"{settings.db_path}{suffix}").exists()
        )
    except OSError:
        platform_db_bytes = 0
    min_free = system_reserve
    available = max(0, free - system_reserve - reserved)
    stations_total = sum(item["total_bytes"] for item in stations)
    cpu = _cpu()
    memory = _memory()
    music_total = sum(item["music_bytes"] for item in stations)
    covers_total = sum(item["covers_bytes"] for item in stations)
    temp_total = (
        sum(item["exports_bytes"] + item["runtime_bytes"] for item in stations)
        + backups["temp_bytes"]
    )
    return {
        "disk": {
            "available": True,
            "path": str(data_dir),
            "total_bytes": total,
            "used_bytes": used,
            "free_bytes": free,
            "min_free_bytes": min_free,
            "system_reserve_bytes": system_reserve,
            "floor_bytes": system_reserve,
            "reserved_bytes": reserved,
            "available_bytes": available,
            "reserve_ok": free >= system_reserve,
            "usable_free_bytes": available,
            "backups_bytes": backups["total_bytes"],
        },
        "memory": memory,
        "cpu": cpu,
        "load_average": cpu.get("load_average"),
        "stations": stations,
        "stations_total_bytes": stations_total,
        "music_bytes": music_total,
        "covers_bytes": covers_total,
        "temp_bytes": temp_total,
        "backups_bytes": backups["total_bytes"],
        "stations_count": len(stations),
        "breakdown": {
            "music_bytes": music_total,
            "covers_bytes": covers_total,
            "temp_bytes": temp_total,
            "backups_bytes": backups["total_bytes"],
            "stations_bytes": stations_total,
        },
        "backups": {
            **backups,
            "records": len(backup_rows),
            "successful_records": sum(1 for row in backup_rows if row["state"] == "success"),
        },
        "platform": {
            "db_bytes": platform_db_bytes,
            "station_count": len(stations),
        },
        "accounting": {
            "note": (
                "Filesystem used/free already include station files and backups; "
                "station/backup totals are separate path-based breakdowns."
            ),
            "stations_bytes": stations_total,
            "backups_bytes": backups["total_bytes"],
            "platform_db_bytes": platform_db_bytes,
        },
    }
