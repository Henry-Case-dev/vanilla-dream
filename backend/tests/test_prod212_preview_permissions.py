"""PROD-212-01: station DB group modes and gateway delete preview over WAL."""

from __future__ import annotations

import os
import sqlite3
import stat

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
