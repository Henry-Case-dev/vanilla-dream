"""PROD-212-01: station DB group modes and gateway delete preview over WAL."""

from __future__ import annotations

import os
import sqlite3
import stat
from pathlib import Path

import pytest

from app.platform import registry
from tests.test_platform_support import create_station, platform_env

POSIX_ONLY = pytest.mark.skipif(os.name != "posix", reason="POSIX mode bits")


def _write_wal_station_db(directory, *, active, pending):
    music = directory / "music"
    music.mkdir(parents=True, exist_ok=True)
    db_path = directory / "app.db"
    conn = sqlite3.connect(str(db_path))
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute(
        "CREATE TABLE tracks("
        "id TEXT PRIMARY KEY, path TEXT NOT NULL, "
        "pending_delete INTEGER NOT NULL DEFAULT 0, size INTEGER NOT NULL DEFAULT 0)"
    )
    for track_id, size in active:
        relative = f"{track_id}.mp3"
        (music / relative).write_bytes(b"a" * size)
        conn.execute(
            "INSERT INTO tracks(id, path, pending_delete, size) VALUES(?, ?, 0, ?)",
            (track_id, relative, size),
        )
    for track_id, size in pending:
        relative = f"{track_id}.mp3"
        (music / relative).write_bytes(b"p" * size)
        conn.execute(
            "INSERT INTO tracks(id, path, pending_delete, size) VALUES(?, ?, 1, ?)",
            (track_id, relative, size),
        )
    conn.commit()
    # The station layout contract: dir 2770 vdradio setgid, DB/WAL/SHM 0660
    # with no other access.
    os.chmod(directory, 0o2770)
    for suffix in ("", "-wal", "-shm"):
        path = directory / f"app.db{suffix}"
        if path.exists():
            os.chmod(path, 0o660)
    return conn


def _assert_group_mode(path, *, directory=False):
    mode = stat.S_IMODE(path.stat().st_mode)
    expected = 0o2770 if directory else 0o660
    assert mode == expected, (path, oct(mode))
    assert stat.S_IMODE(mode) & 0o007 == 0
    if directory:
        assert path.stat().st_mode & stat.S_ISGID
        assert mode & 0o070 == 0o070
    else:
        assert mode & 0o060 == 0o060


@POSIX_ONLY
def test_gateway_delete_preview_reads_closed_wal_station_without_creating_sidecars(tmp_path):
    with platform_env(tmp_path) as env:
        station = create_station(
            env,
            name="Closed WAL Radio",
            slug="closed-wal",
            icon="Orbit",
            color="#B9A5E8",
        )["station"]
        directory = env.settings.data_dir / station["id"]
        writer = _write_wal_station_db(
            directory,
            active=[("active1", 120)],
            pending=[("pending1", 250)],
        )
        writer.close()
        # A cleanly closed WAL database has no sidecar files.
        wal = directory / "app.db-wal"
        shm = directory / "app.db-shm"
        assert not wal.exists() and not shm.exists()
        db_before = (directory / "app.db").read_bytes()

        usage = registry._station_track_usage(directory)
        assert usage == {
            "active_tracks": 1,
            "pending_delete_tracks": 1,
            "pending_delete_bytes": 250,
        }
        preview = env.client.get(
            f"/api/admin/stations/{station['slug']}/delete-preview",
            headers=env.owner_headers,
        )
        assert preview.status_code == 200, preview.text
        data = preview.json()
        assert data["tracks"] == 1
        assert data["active_tracks"] == 1
        assert data["pending_delete_tracks"] == 1
        assert data["pending_delete_bytes"] == 250
        # Read-only immutable access must never create gateway-owned sidecars
        # in the station directory or alter the database file.
        assert not wal.exists() and not shm.exists()
        assert (directory / "app.db").read_bytes() == db_before


def test_gateway_delete_preview_partial_or_symlink_sidecars_fail_closed_null(tmp_path):
    with platform_env(tmp_path) as env:
        station = create_station(
            env,
            name="Unsafe WAL Radio",
            slug="unsafe-wal",
            icon="Orbit",
            color="#B9A5E8",
        )["station"]
        directory = env.settings.data_dir / station["id"]
        writer = _write_wal_station_db(
            directory,
            active=[("active1", 120)],
            pending=[("pending1", 250)],
        )
        writer.close()
        wal = directory / "app.db-wal"
        shm = directory / "app.db-shm"
        assert not wal.exists() and not shm.exists()
        outside = tmp_path / "outside.shm"
        outside.write_bytes(b"outside")
        os.chmod(outside, 0o644)
        db_before = (directory / "app.db").read_bytes()

        # Only one WAL sidecar present -> fail closed, never create the other.
        wal.write_bytes(b"partial")
        os.chmod(wal, 0o660)
        usage = registry._station_track_usage(directory)
        assert usage == {
            "active_tracks": None,
            "pending_delete_tracks": None,
            "pending_delete_bytes": None,
        }
        assert not shm.exists()
        preview = env.client.get(
            f"/api/admin/stations/{station['slug']}/delete-preview",
            headers=env.owner_headers,
        )
        assert preview.status_code == 200, preview.text
        data = preview.json()
        assert data["tracks"] is None and data["active_tracks"] is None
        assert data["pending_delete_tracks"] is None
        assert data["pending_delete_bytes"] is None
        assert not shm.exists()

        # Symlinked/mismatched sidecar -> fail closed, never create the pair
        # or touch the symlink target.
        wal.unlink()
        shm.symlink_to(outside)
        usage = registry._station_track_usage(directory)
        assert usage == {
            "active_tracks": None,
            "pending_delete_tracks": None,
            "pending_delete_bytes": None,
        }
        assert not wal.exists()
        assert shm.is_symlink()
        assert outside.read_bytes() == b"outside"
        assert stat.S_IMODE(outside.stat().st_mode) == 0o644
        assert (directory / "app.db").read_bytes() == db_before


@POSIX_ONLY
def test_gateway_delete_preview_reads_group_mode_wal_station_db(tmp_path):
    with platform_env(tmp_path) as env:
        station = create_station(
            env,
            name="WAL Preview Radio",
            slug="wal-preview",
            icon="Orbit",
            color="#B9A5E8",
        )["station"]
        directory = env.settings.data_dir / station["id"]
        writer = _write_wal_station_db(
            directory,
            active=[("active1", 120), ("active2", 80)],
            pending=[("pending1", 250)],
        )
        try:
            # Precondition for production: WAL/SHM exist while the station
            # writer connection is open, and all paths are group-accessible.
            for suffix in ("", "-wal", "-shm"):
                path = directory / f"app.db{suffix}"
                assert path.is_file(), suffix
                _assert_group_mode(path)
            _assert_group_mode(directory, directory=True)

            # Same read-only query path used by GET delete-preview must succeed
            # with a live WAL writer and report real active/pending values.
            usage = registry._station_track_usage(directory)
            assert usage == {
                "active_tracks": 2,
                "pending_delete_tracks": 1,
                "pending_delete_bytes": 250,
            }
            preview = env.client.get(
                f"/api/admin/stations/{station['slug']}/delete-preview",
                headers=env.owner_headers,
            )
            assert preview.status_code == 200, preview.text
            data = preview.json()
            assert data["tracks"] == 2
            assert data["active_tracks"] == 2
            assert data["pending_delete_tracks"] == 1
            assert data["pending_delete_bytes"] == 250
            assert data["sizes"]["pending_delete_tracks"] == 1
            assert data["sizes"]["pending_delete_bytes"] == 250
        finally:
            writer.close()


def test_station_track_usage_unavailable_is_null_not_zero(tmp_path, monkeypatch):
    # Missing directory/DB.
    missing = registry._station_track_usage(tmp_path / "missing")
    assert missing == {
        "active_tracks": None,
        "pending_delete_tracks": None,
        "pending_delete_bytes": None,
    }

    # Inaccessible SQLite (simulates gateway UID outside the vdradio group):
    # read failure must stay unknown, never fabricate zero counts.
    directory = tmp_path / "st_0123456789ab"
    directory.mkdir()
    (directory / "app.db").write_bytes(b"not readable by gateway")

    def deny_connect(*_args, **_kwargs):
        raise sqlite3.OperationalError("unable to open database file")

    monkeypatch.setattr(sqlite3, "connect", deny_connect)
    denied = registry._station_track_usage(directory)
    assert denied == {
        "active_tracks": None,
        "pending_delete_tracks": None,
        "pending_delete_bytes": None,
    }


@POSIX_ONLY
def test_snapshot_reader_reads_live_wal_without_touching_station_files(tmp_path, monkeypatch):
    from app.platform import db as platform_db

    directory = tmp_path / "st_0123456789ab"
    directory.mkdir()
    writer = _write_wal_station_db(
        directory,
        active=[("active1", 10), ("active2", 20)],
        pending=[],
    )
    try:
        db_path = directory / "app.db"
        wal = directory / "app.db-wal"
        shm = directory / "app.db-shm"
        assert wal.exists() and shm.exists()

        def identity(path):
            info = path.stat()
            return (info.st_ino, info.st_size, info.st_mtime_ns, info.st_mode)

        names = ("app.db", "app.db-wal", "app.db-shm")
        before = {name: identity(directory / name) for name in names}
        opened = []
        real_connect = sqlite3.connect

        def recording_connect(target, *args, **kwargs):
            opened.append(str(target))
            return real_connect(target, *args, **kwargs)

        monkeypatch.setattr(platform_db.sqlite3, "connect", recording_connect)
        conn = platform_db.read_only_connection(db_path)
        snapshot_path = None
        try:
            rows = conn.execute("SELECT id FROM tracks ORDER BY id").fetchall()
            assert [row[0] for row in rows] == ["active1", "active2"]
            database_list = conn.execute("PRAGMA database_list").fetchall()
            snapshot_path = Path(database_list[0][2])
            assert snapshot_path.name == "snapshot.db"
            assert snapshot_path.parent != directory
            assert snapshot_path.parent.is_dir()
            assert opened == [str(snapshot_path)]
        finally:
            snapshot_dir = snapshot_path.parent if snapshot_path is not None else None
            conn.close()
        assert snapshot_dir is not None and not snapshot_dir.exists()
        after = {name: identity(directory / name) for name in names}
        # No sidecar creation/locking/chmod/write in the station directory.
        assert after == before
    finally:
        writer.close()


@POSIX_ONLY
def test_snapshot_reader_survives_sidecars_disappearing_before_copy(tmp_path, monkeypatch):
    from app import sqlite_snapshot as snapshot_module
    from app.platform import db as platform_db

    directory = tmp_path / "st_0123456789ab"
    directory.mkdir()
    writer = _write_wal_station_db(
        directory,
        active=[("active1", 10)],
        pending=[],
    )
    db_path = directory / "app.db"
    wal = directory / "app.db-wal"
    shm = directory / "app.db-shm"
    assert wal.exists() and shm.exists()

    real_snapshot_state = snapshot_module._snapshot_state
    first = {"done": False}

    def race_state(db_path_arg, wal_arg, shm_arg):
        if not first["done"]:
            first["done"] = True
            # Station closes its writer and removes the WAL/SHM pair exactly
            # after validation saw it, before the copy starts.
            writer.close()
            assert not wal.exists() and not shm.exists()
        return real_snapshot_state(db_path_arg, wal_arg, shm_arg)

    monkeypatch.setattr(snapshot_module, "_snapshot_state", race_state)
    conn = platform_db.read_only_connection(db_path)
    try:
        rows = conn.execute("SELECT id FROM tracks ORDER BY id").fetchall()
        assert [row[0] for row in rows] == ["active1"]
    finally:
        conn.close()
    assert not wal.exists() and not shm.exists()


@POSIX_ONLY
def test_snapshot_reader_rejects_partial_or_symlink_sidecars_directly(tmp_path):
    from app.platform import db as platform_db

    directory = tmp_path / "st_0123456789ab"
    directory.mkdir()
    db_path = directory / "app.db"
    db_path.write_bytes(b"not a database")
    wal = directory / "app.db-wal"
    shm = directory / "app.db-shm"
    wal.write_bytes(b"partial")
    with pytest.raises(ValueError, match="incomplete WAL sidecar state"):
        platform_db.read_only_connection(db_path)
    assert not shm.exists()
    wal.unlink()
    outside = tmp_path / "outside.shm"
    outside.write_bytes(b"outside")
    shm.symlink_to(outside)
    with pytest.raises(ValueError, match="incomplete WAL sidecar state"):
        platform_db.read_only_connection(db_path)
    assert outside.read_bytes() == b"outside"
    shm.unlink()
    journal = directory / "app.db-journal"
    journal.write_bytes(b"rollback")
    with pytest.raises(ValueError, match="rollback journal"):
        platform_db.read_only_connection(db_path)
    journal.unlink()
    link = tmp_path / "app-link.db"
    link.symlink_to(db_path)
    with pytest.raises(ValueError, match="missing or unsafe"):
        platform_db.read_only_connection(link)


@POSIX_ONLY
def test_snapshot_reader_retries_when_source_changes_during_copy(tmp_path, monkeypatch):
    from app import sqlite_snapshot as snapshot_module
    from app.platform import db as platform_db

    directory = tmp_path / "st_0123456789ab"
    directory.mkdir()
    db_path = directory / "app.db"
    writer = sqlite3.connect(str(db_path))
    try:
        writer.execute("PRAGMA journal_mode = WAL")
        writer.execute("CREATE TABLE t(x INTEGER)")
        writer.execute("INSERT INTO t(x) VALUES (1)")
        writer.commit()
        real_copyfile = snapshot_module.shutil.copyfile
        mutated = {"done": False}

        def race_copyfile(src, dst, *args, **kwargs):
            if not mutated["done"] and Path(src) == db_path:
                mutated["done"] = True
                writer.execute("INSERT INTO t(x) VALUES (2)")
                writer.commit()
            return real_copyfile(src, dst, *args, **kwargs)

        monkeypatch.setattr(snapshot_module.shutil, "copyfile", race_copyfile)
        conn = platform_db.read_only_connection(db_path)
        try:
            values = [row[0] for row in conn.execute("SELECT x FROM t ORDER BY x")]
            assert values == [1, 2]
        finally:
            conn.close()
    finally:
        writer.close()
    assert mutated["done"]


@POSIX_ONLY
def test_snapshot_reader_cleans_temp_dirs_on_failure(tmp_path, monkeypatch):
    from app import sqlite_snapshot as snapshot_module
    from app.platform import db as platform_db

    source = tmp_path / "broken.db"
    source.write_bytes(b"not a sqlite database")
    created = []
    real_mkdtemp = snapshot_module.tempfile.mkdtemp

    def recording_mkdtemp(*args, **kwargs):
        path = real_mkdtemp(*args, **kwargs)
        created.append(Path(path))
        return path

    monkeypatch.setattr(snapshot_module.tempfile, "mkdtemp", recording_mkdtemp)
    with pytest.raises(sqlite3.DatabaseError):
        platform_db.read_only_connection(source)
    assert len(created) >= 2
    assert all(not path.exists() for path in created)


@POSIX_ONLY
def test_backup_sanitize_reads_live_wal_snapshot_without_sidecars(tmp_path):
    from app.platform import backups

    directory = tmp_path / "st_0123456789ab"
    directory.mkdir()
    writer = _write_wal_station_db(
        directory,
        active=[("active1", 12)],
        pending=[],
    )
    try:
        db_path = directory / "app.db"
        wal = directory / "app.db-wal"
        shm = directory / "app.db-shm"
        def identity(path):
            info = path.stat()
            return (info.st_ino, info.st_size, info.st_mtime_ns, info.st_mode)
        before = {name: identity(directory / name) for name in ("app.db", "app.db-wal", "app.db-shm")}
        destination = tmp_path / "sanitized.db"
        backups._sanitize_station_db(db_path, destination)
        assert [name for name in ("app.db-wal", "app.db-shm") if not (directory / name).exists()] == []
        after = {name: identity(directory / name) for name in ("app.db", "app.db-wal", "app.db-shm")}
        assert after == before
        check = sqlite3.connect(str(destination))
        try:
            assert check.execute("SELECT COUNT(*) FROM tracks").fetchone()[0] == 1
            assert check.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        finally:
            check.close()
    finally:
        writer.close()
