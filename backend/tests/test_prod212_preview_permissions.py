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


def _station_settings(tmp_path):
    from app.config import Settings

    return Settings(
        db_path=tmp_path / "app.db",
        music_dir=tmp_path / "music",
        cover_dir=tmp_path / "covers",
        engine_dir=tmp_path / "run",
        engine_queue_file=tmp_path / "run" / "engine-queue.txt",
        engine_socket=tmp_path / "run" / "liquidsoap.sock",
        queue_link_dir=tmp_path / "run" / "queue",
        encoder_file=tmp_path / "etc" / "encoder.liq",
        station_file=tmp_path / "etc" / "station.liq",
        internal_token="internal-test-token",
        public_base_url="https://radio.example.test",
        public_origins=("https://radio.example.test",),
        backend_url="http://127.0.0.1:8100",
        icecast_stats_url="http://127.0.0.1:8101/status-json.xsl",
        icecast_admin_user="admin",
        icecast_admin_password="icecast-secret",
        secure_cookies=False,
        scheduler_tick=3600.0,
        frontend_dist=tmp_path / "frontend",
        log_dir=tmp_path / "logs",
        min_free_bytes=0,
        scheduler_enabled=False,
        lfdr_api_url="",
        station_id="st_0123456789ab",
        station_slug="station",
    )


@POSIX_ONLY
def test_remove_foreign_wal_sidecars_only_removes_other_owner(tmp_path, monkeypatch):
    from app import db as station_db

    db_path = tmp_path / "app.db"
    db_path.write_bytes(b"db")
    wal = tmp_path / "app.db-wal"
    shm = tmp_path / "app.db-shm"
    wal.write_bytes(b"wal")
    shm.write_bytes(b"shm")
    real_uid = os.geteuid()

    monkeypatch.setattr(station_db, "_current_uid", lambda: real_uid)
    assert station_db._remove_foreign_wal_sidecars(db_path) == 0
    assert wal.exists() and shm.exists()

    monkeypatch.setattr(station_db, "_current_uid", lambda: real_uid + 1)
    assert station_db._remove_foreign_wal_sidecars(db_path) == 2
    assert not wal.exists() and not shm.exists()


@POSIX_ONLY
def test_station_open_db_recovers_from_foreign_owned_wal_sidecars(tmp_path, monkeypatch):
    from app import db as station_db

    settings = _station_settings(tmp_path)
    station_db.init_db(settings)
    # init_db closes cleanly, so the checkpointed WAL has no sidecars.
    wal = tmp_path / "app.db-wal"
    shm = tmp_path / "app.db-shm"
    assert not wal.exists() and not shm.exists()

    # Simulate a platform/backup reader racing a WAL close and leaving
    # sidecars owned by another uid in the station directory.
    wal.write_bytes(b"foreign-wal")
    shm.write_bytes(b"foreign-shm")
    real_connect = sqlite3.connect
    calls = {"n": 0}

    def flaky_connect(*args, **kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            raise sqlite3.OperationalError("unable to open database file")
        return real_connect(*args, **kwargs)

    real_uid = os.geteuid()
    monkeypatch.setattr(station_db, "_current_uid", lambda: real_uid + 1)
    monkeypatch.setattr(station_db.sqlite3, "connect", flaky_connect)

    conn = station_db.open_db(settings)
    try:
        assert calls["n"] >= 2
        row = conn.execute(
            "SELECT value FROM settings WHERE key = 'station_name'"
        ).fetchone()
        assert row is not None
        assert wal.read_bytes() != b"foreign-wal"
    finally:
        conn.close()
    # Close may checkpoint and remove sidecars; either way the foreign content
    # must be gone and the database must remain readable.
    reopen = station_db.open_db(settings)
    try:
        assert reopen.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    finally:
        reopen.close()
