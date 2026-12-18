"""Private SQLite snapshot reader for read-only cross-uid database access.

Preview/diagnostic readers, backup sanitizers and root deploy tools can run
under a different uid than station backends. Opening a live station app.db
directly with SQLite can race the station WAL close and create foreign-owned
-wal/-shm sidecars in the station directory, breaking the station's next open.
This helper only reads/copies source files into a private temp dir and opens
the copy; source files are never touched by SQLite.
"""

from __future__ import annotations

import os
import shutil
import sqlite3
import stat
import tempfile
import time
import weakref
from pathlib import Path
from typing import Any


class SnapshotConnection(sqlite3.Connection):
    _vd_snapshot_finalizer: Any = None

    def close(self) -> None:
        try:
            super().close()
        finally:
            finalizer = self._vd_snapshot_finalizer
            self._vd_snapshot_finalizer = None
            if finalizer is not None:
                finalizer()


def _source_identity(path: Path) -> tuple[int, int, int, int] | None:
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
        raise ValueError(f"database is missing or unsafe: {path}")
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns)


def _snapshot_state(db_path: Path, wal: Path, shm: Path):
    return (_source_identity(db_path), _source_identity(wal), _source_identity(shm))


def snapshot_connection(
    source: Path, *, timeout: float = 10.0, prefix: str = "vd-ro-"
) -> sqlite3.Connection:
    """Open ``source`` through a private temp snapshot, never source sidecars."""

    path = Path(source)
    if path.is_symlink() or not path.is_file():
        raise ValueError(f"database is missing or unsafe: {path}")
    wal = path.with_name(path.name + "-wal")
    shm = path.with_name(path.name + "-shm")
    journal = path.with_name(path.name + "-journal")
    wal_present = wal.exists() or wal.is_symlink()
    shm_present = shm.exists() or shm.is_symlink()
    if wal_present or shm_present:
        if (
            not (wal_present and shm_present)
            or wal.is_symlink()
            or shm.is_symlink()
            or not wal.is_file()
            or not shm.is_file()
        ):
            raise ValueError(f"incomplete WAL sidecar state for {path}")
    if journal.exists() or journal.is_symlink():
        raise ValueError(f"rollback journal is present for {path}")

    last_error: Exception | None = None
    for attempt in range(5):
        snapshot_dir = Path(tempfile.mkdtemp(prefix=prefix))
        try:
            before = _snapshot_state(path, wal, shm)
            if before[0] is None:
                raise FileNotFoundError(path)
            snapshot_db = snapshot_dir / "snapshot.db"
            shutil.copyfile(path, snapshot_db, follow_symlinks=False)
            os.chmod(snapshot_db, 0o600)
            if before[1] is not None:
                snapshot_wal = snapshot_dir / "snapshot.db-wal"
                shutil.copyfile(wal, snapshot_wal, follow_symlinks=False)
                os.chmod(snapshot_wal, 0o600)
            after = _snapshot_state(path, wal, shm)
            if before != after:
                shutil.rmtree(snapshot_dir, ignore_errors=True)
                time.sleep(0.01)
                continue
            conn = sqlite3.connect(
                str(snapshot_db),
                timeout=timeout,
                check_same_thread=False,
                factory=SnapshotConnection,
            )
            conn._vd_snapshot_finalizer = weakref.finalize(
                conn, shutil.rmtree, str(snapshot_dir), ignore_errors=True
            )
            try:
                conn.execute("PRAGMA query_only = ON")
                conn.execute("SELECT COUNT(*) FROM sqlite_master").fetchone()
            except sqlite3.DatabaseError:
                conn.close()
                raise
            return conn
        except (OSError, sqlite3.Error, ValueError) as exc:
            last_error = exc
            shutil.rmtree(snapshot_dir, ignore_errors=True)
            if attempt < 4:
                time.sleep(0.01)
                continue
    assert last_error is not None
    raise last_error
