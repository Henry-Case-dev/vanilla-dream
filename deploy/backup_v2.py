"""Compact infrastructure backup for Vanilla Dream Radio 2.0.0.

Backs up only the platform registry and per-station SQLite databases (small,
consistent sqlite3 online backups), never music/covers. Used by the daily
vanilla-dream-radio-backup.service; station-level user backups are handled by
the gateway/station APIs and are off by default.
"""

from __future__ import annotations

import argparse
import os
import re
import sqlite3
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote

STATION_ID_RE = re.compile(r"^st_[a-f0-9]+$")
BACKUP_KEEP = 7


def _source_connection(source: Path) -> sqlite3.Connection:
    """Open a consistent read-only SQLite source without creating sidecars.

    WAL databases need writable existing ``-wal``/``-shm`` sidecars for a
    read-only connection; the backup service has a narrow writable path for
    station data and platform sidecars. When no sidecars exist (checkpointed /
    closed database), use ``immutable=1`` so the service never creates
    root-owned WAL/SHM files in a read-only sandbox or station directory.
    """

    wal = source.with_name(source.name + "-wal")
    shm = source.with_name(source.name + "-shm")
    journal = source.with_name(source.name + "-journal")
    encoded = quote(str(source), safe="/")
    wal_present = wal.exists()
    shm_present = shm.exists()
    if wal_present or shm_present:
        if (
            not (wal_present and shm_present)
            or wal.is_symlink()
            or shm.is_symlink()
            or not wal.is_file()
            or not shm.is_file()
        ):
            raise ValueError(f"incomplete WAL sidecar state for {source}")
        return sqlite3.connect(f"file:{encoded}?mode=ro", uri=True, timeout=10)
    if journal.exists() or journal.is_symlink():
        raise ValueError(f"rollback journal is present for {source}")
    return sqlite3.connect(
        f"file:{encoded}?mode=ro&immutable=1", uri=True, timeout=10
    )


def _sqlite_backup(source: Path, target: Path) -> None:
    if source.is_symlink() or not source.is_file():
        raise ValueError(f"database is missing or unsafe: {source}")
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, temp = tempfile.mkstemp(prefix=".vdbackup-", dir=str(target.parent))
    os.fchmod(fd, 0o600)
    os.close(fd)
    try:
        src = _source_connection(source)
        try:
            dst = sqlite3.connect(temp)
            try:
                src.backup(dst)
                check = dst.execute("PRAGMA integrity_check").fetchone()[0]
                if check != "ok":
                    raise ValueError(f"backup integrity check failed for {source}")
            finally:
                dst.close()
        finally:
            src.close()
        os.chmod(temp, 0o600)
        os.replace(temp, target)
    except BaseException:
        try:
            os.unlink(temp)
        except OSError:
            pass
        raise


def _prune(directory: Path, pattern: str, keep: int = BACKUP_KEEP) -> list[str]:
    candidates = sorted(
        (path for path in directory.glob(pattern) if path.is_file() and not path.is_symlink()),
        key=lambda path: path.stat().st_mtime,
        reverse=True,
    )
    removed = []
    for path in candidates[keep:]:
        try:
            path.unlink()
            removed.append(path.name)
        except OSError:
            continue
    return removed


def run_backup(
    *,
    platform_db: Path,
    station_root: Path,
    destinations: list[Path],
    stamp: str | None = None,
) -> dict:
    stamp = stamp or datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    created: list[str] = []
    removed: list[str] = []
    skipped: list[str] = []
    for destination in destinations:
        if destination.is_symlink():
            raise ValueError("refusing symlinked backup destination")
        destination.mkdir(parents=True, exist_ok=True)
        os.chmod(destination, 0o700 if os.geteuid() == 0 else 0o750)
        if platform_db.is_file():
            target = destination / f"platform-{stamp}.db"
            _sqlite_backup(platform_db, target)
            created.append(str(target))
            removed.extend(
                f"{destination}/{name}" for name in _prune(destination, "platform-*.db")
            )
        else:
            skipped.append(str(platform_db))
        if station_root.is_dir() and not station_root.is_symlink():
            for entry in sorted(station_root.iterdir(), key=lambda item: item.name):
                if not STATION_ID_RE.fullmatch(entry.name):
                    continue
                if entry.is_symlink() or not entry.is_dir():
                    continue
                db = entry / "app.db"
                if not db.is_file():
                    skipped.append(str(db))
                    continue
                target = destination / f"station-{entry.name}-{stamp}.db"
                _sqlite_backup(db, target)
                created.append(str(target))
                removed.extend(
                    f"{destination}/{name}"
                    for name in _prune(destination, f"station-{entry.name}-*.db")
                )
    return {"stamp": stamp, "created": created, "removed": removed, "skipped": skipped}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--platform-db",
        default=os.environ.get("VD_PLATFORM_DB", "/var/lib/vanilla-dream-radio/platform.db"),
    )
    parser.add_argument(
        "--station-root",
        default=os.environ.get(
            "VD_PLATFORM_STATION_ROOT", "/srv/vanilla-dream-radio/stations"
        ),
    )
    parser.add_argument(
        "--dest",
        action="append",
        default=None,
        help="backup directory (may be repeated)",
    )
    args = parser.parse_args(argv)
    destinations = [Path(item) for item in (args.dest or ["/var/backups/vanilla-dream-radio"])]
    try:
        result = run_backup(
            platform_db=Path(args.platform_db),
            station_root=Path(args.station_root),
            destinations=destinations,
        )
    except Exception as exc:  # noqa: BLE001 - CLI boundary
        print(f"backup failed: {exc}", file=sys.stderr)
        return 1
    print(
        f"backup complete: {len(result['created'])} database(s), "
        f"{len(result['removed'])} old file(s) pruned"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
