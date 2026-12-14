"""Backup policy, archive creation, download, retention and restore tests."""

from __future__ import annotations

import io
import json
import os
import sqlite3
import tarfile
from pathlib import Path
from types import SimpleNamespace

from app.platform import backups, db
from app.util import ApiError
from tests.test_platform_support import (
    OWNER_PASSWORD,
    OWNER_USERNAME,
    adjust_settings,
    create_admin,
    create_station,
    db_conn,
    login,
    platform_env,
    wait_backup,
)


def as_user(env, username: str, password: str) -> dict:
    csrf = login(env, username, password)
    return {"X-CSRF-Token": csrf}


def _station_dir(env, station_id: str) -> Path:
    conn = db.open_db(env.settings)
    try:
        row = conn.execute(
            "SELECT data_dir FROM stations WHERE id = ?", (station_id,)
        ).fetchone()
        return Path(row["data_dir"])
    finally:
        conn.close()


def _populate_station(env, station_id: str, *, db_value="before", audio=b"old-audio-bytes"):
    directory = _station_dir(env, station_id)
    (directory / "music").mkdir(parents=True, exist_ok=True)
    (directory / "covers").mkdir(parents=True, exist_ok=True)
    (directory / "music" / "song.mp3").write_bytes(audio)
    (directory / "covers" / "cover.jpg").write_bytes(b"\xff\xd8cover")
    db_path = directory / "app.db"
    conn = sqlite3.connect(str(db_path))
    try:
        conn.executescript(
            "CREATE TABLE IF NOT EXISTS tracks(id TEXT PRIMARY KEY, title TEXT);"
            "CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT);"
            "CREATE TABLE IF NOT EXISTS sessions(id TEXT PRIMARY KEY, data TEXT);"
            "CREATE TABLE IF NOT EXISTS admin(id INTEGER PRIMARY KEY, password_hash TEXT);"
        )
        conn.execute("DELETE FROM tracks")
        conn.execute("INSERT INTO tracks(id, title) VALUES('t1', ?)", (db_value,))
        conn.execute(
            "INSERT OR REPLACE INTO settings(key, value) VALUES('_qrng_anu_api_key', 'secret-station-key')"
        )
        conn.execute(
            "INSERT OR REPLACE INTO settings(key, value) VALUES('_platform_effective_anu_key', 'secret-platform-key')"
        )
        conn.execute(
            "INSERT OR REPLACE INTO settings(key, value) VALUES('_platform_effective_anu_mode', 'own')"
        )
        conn.execute(
            "INSERT OR REPLACE INTO settings(key, value) VALUES('_platform_station_slug', 'stored-slug')"
        )
        conn.execute(
            "INSERT OR REPLACE INTO settings(key, value) VALUES('station_name', 'Stored')"
        )
        conn.execute(
            "INSERT OR REPLACE INTO sessions(id, data) VALUES('s1', 'secret-session-token')"
        )
        conn.execute(
            "INSERT OR REPLACE INTO admin(id, password_hash) VALUES(1, 'secret-password-hash')"
        )
        conn.execute("CREATE TABLE IF NOT EXISTS scratch(data TEXT)")
        conn.execute("PRAGMA secure_delete = OFF")
        conn.execute("DELETE FROM scratch")
        conn.execute("INSERT INTO scratch(data) VALUES('free-page-secret-token')")
        conn.execute("DELETE FROM scratch")
        conn.commit()
    finally:
        conn.close()
    return directory


def _archive_members(data: bytes) -> dict[str, bytes]:
    result = {}
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as tar:
        for member in tar.getmembers():
            if member.isfile():
                handle = tar.extractfile(member)
                assert handle is not None
                result[member.name] = handle.read()
    return result


def test_backups_default_off_manual_types_content_download_delete(tmp_path):
    with platform_env(tmp_path) as env:
        station = create_station(
            env, name="Backup Radio", slug="backup-radio",
            icon="Orbit", color="#B9A5E8"
        )["station"]
        station_id = station["id"]
        directory = _populate_station(env, station_id)

        policy = env.client.get("/api/platform/backups/policy").json()
        assert policy["auto_backups"] is False
        assert policy["policy"]["auto_backups"] is False
        assert policy["policy"]["retention_keep"] == 1
        assert policy["next_run_at"] in (None, "")
        assert policy["disk"]["available"] is True
        assert env.client.get("/api/platform/backups").json()["backups"] == []
        # No automatic backup happened at station creation or startup.
        assert db_conn(env)["backups"] == []

        estimate = env.client.get(
            f"/api/platform/backups/estimate?station_id={station_id}&type=settings_data"
        )
        assert estimate.status_code == 200
        edata = estimate.json()
        assert edata["fits"] is True
        assert edata["estimate_bytes"] > 0
        assert edata["free_bytes"] >= edata["estimate_bytes"]

        # settings_data backup excludes audio/covers and scrubs secrets.
        created = env.client.post(
            "/api/platform/backups",
            headers=env.owner_headers,
            json={"station_id": station_id, "type": "settings_data"},
        )
        assert created.status_code == 202, created.text
        backup_id = created.json()["backup"]["id"]
        row = wait_backup(env, backup_id)
        assert row["state"] == "success", row
        assert row["verified"] == 1
        assert row["size_bytes"] > 0
        assert row["trigger_type"] == "manual"
        archive = backups.backup_path(env.settings, row["file_name"]).read_bytes()
        members = _archive_members(archive)
        assert "manifest.json" in members and "station.json" in members and "app.db" in members
        assert not any(name.startswith("music/") for name in members)
        assert not any(name.startswith("covers/") for name in members)
        manifest = json.loads(members["manifest.json"].decode("utf-8"))
        assert manifest["format"] == "vanilla-dream-radio-backup"
        assert manifest["station_id"] == station_id
        assert manifest["secrets_included"] is False
        assert b"secret-station-key" not in archive
        assert b"secret-platform-key" not in archive
        # The extracted SQLite database itself (not compressed archive bytes)
        # must not retain secrets in live rows, freelist or stale pages.
        raw_db = members["app.db"]
        for secret in (
            b"secret-station-key",
            b"secret-platform-key",
            b"secret-session-token",
            b"secret-password-hash",
            b"free-page-secret-token",
        ):
            assert secret not in raw_db, secret
        # Restored DB copy is consistent and contains no credentials/sessions.
        copy_path = tmp_path / "extracted-app.db"
        copy_path.write_bytes(members["app.db"])
        conn = sqlite3.connect(str(copy_path))
        try:
            assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
            assert conn.execute("SELECT title FROM tracks WHERE id='t1'").fetchone()[0] == "before"
            leaked_keys = [
                row[0]
                for row in conn.execute("SELECT key FROM settings").fetchall()
                if str(row[0]).startswith(("_qrng", "_platform"))
            ]
            assert leaked_keys == []
            assert conn.execute("SELECT COUNT(*) FROM settings WHERE key LIKE '_qrng%'").fetchone()[0] == 0
            assert conn.execute("SELECT COUNT(*) FROM settings WHERE key LIKE '_platform%'").fetchone()[0] == 0
            assert conn.execute("SELECT COUNT(*) FROM sessions").fetchone()[0] == 0
            assert conn.execute("SELECT COUNT(*) FROM admin").fetchone()[0] == 0
        finally:
            conn.close()
        # Original station data untouched.
        assert (directory / "music" / "song.mp3").read_bytes() == b"old-audio-bytes"

        # full backup includes music and covers.
        full_created = env.client.post(
            "/api/platform/backups",
            headers=env.owner_headers,
            json={"station_id": station_id, "type": "full"},
        )
        assert full_created.status_code == 202
        full_id = full_created.json()["backup"]["id"]
        full_row = wait_backup(env, full_id)
        assert full_row["state"] == "success"
        full_archive = backups.backup_path(env.settings, full_row["file_name"]).read_bytes()
        full_members = _archive_members(full_archive)
        assert full_members["music/song.mp3"] == b"old-audio-bytes"
        assert full_members["covers/cover.jpg"] == b"\xff\xd8cover"
        assert "app.db" in full_members

        listing = env.client.get("/api/platform/backups").json()
        assert len(listing["backups"]) == 2
        assert listing["backups"][0]["station"]["slug"] == "backup-radio"
        assert listing["disk"]["available"] is True

        # Streaming download returns the exact archive bytes.
        download = env.client.get(
            f"/api/platform/backups/{backup_id}/download",
            headers=env.owner_headers,
        )
        assert download.status_code == 200
        assert download.content == archive
        assert "attachment" in download.headers["content-disposition"]
        assert download.headers["content-type"].startswith("application/gzip")

        # Delete removes record and file; second delete 404, download 404.
        file_path = backups.backup_path(env.settings, row["file_name"])
        deleted = env.client.delete(
            f"/api/platform/backups/{backup_id}", headers=env.owner_headers
        )
        assert deleted.status_code == 200
        assert not file_path.exists()
        assert (
            env.client.get(
                f"/api/platform/backups/{backup_id}/download",
                headers=env.owner_headers,
            ).status_code
            == 404
        )
        assert (
            env.client.delete(
                f"/api/platform/backups/{backup_id}", headers=env.owner_headers
            ).status_code
            == 404
        )


def test_backup_disk_reserve_checks_before_and_during_write(tmp_path, monkeypatch):
    with platform_env(tmp_path) as env:
        station = create_station(
            env, name="Disk Radio", slug="disk-radio",
            icon="Orbit", color="#B9A5E8"
        )["station"]
        _populate_station(env, station["id"])

        # Fake low disk: operation refused with concrete reason, no record created.
        fake_usage = lambda path: SimpleNamespace(total=10_000, free=1_000, used=9_000)
        adjust_settings(env, disk_usage=fake_usage, min_free_bytes=1500)
        refused = env.client.post(
            "/api/platform/backups",
            headers=env.owner_headers,
            json={"station_id": station["id"], "type": "full"},
        )
        assert refused.status_code == 507
        assert refused.json()["detail"]["code"] == "insufficient_disk"
        assert db_conn(env)["backups"] == []
        # Policy endpoint still reports real available flag and disk numbers.
        policy = env.client.get("/api/platform/backups/policy").json()
        assert policy["disk"]["available"] is True
        assert policy["disk"]["free_bytes"] == 1_000
        assert policy["disk"]["reserve_ok"] is False

        # Normal disk: create a good backup first.
        adjust_settings(env, disk_usage=None, min_free_bytes=0)
        created = env.client.post(
            "/api/platform/backups",
            headers=env.owner_headers,
            json={"station_id": station["id"], "type": "settings_data"},
        )
        assert created.status_code == 202
        old_id = created.json()["backup"]["id"]
        old_row = wait_backup(env, old_id)
        assert old_row["state"] == "success"
        old_file = backups.backup_path(env.settings, old_row["file_name"])
        assert old_file.exists()
        old_bytes = old_file.read_bytes()

        # Worker re-check fails before writing: new record fails, old archive intact.
        def failing_disk(settings, required):
            raise ApiError(507, "insufficient_disk", "no space")

        monkeypatch.setattr(backups, "check_disk_space", failing_disk)
        second = env.client.post(
            "/api/platform/backups",
            headers=env.owner_headers,
            json={"station_id": station["id"], "type": "settings_data"},
        )
        assert second.status_code == 202
        new_id = second.json()["backup"]["id"]
        new_row = wait_backup(env, new_id)
        assert new_row["state"] == "failed"
        assert new_row["error"] == "insufficient_disk"
        assert old_file.exists() and old_file.read_bytes() == old_bytes
        # No temporary staging directories remain.
        tmp_root = env.settings.backups_dir / backups.TMP_PREFIX
        assert not tmp_root.exists() or list(tmp_root.iterdir()) == []
        # Startup cleanup removes stale owned staging dirs and keeps unrelated files.
        stale = tmp_root / "backup-stale-1234"
        stale.mkdir(parents=True, exist_ok=True)
        (stale / "partial").write_bytes(b"x")
        unrelated = tmp_root / "unrelated.txt"
        unrelated.write_text("keep", "utf-8")
        env.app.state.backup_manager.cleanup_tmp()
        assert not stale.exists()
        assert unrelated.exists()
        unrelated.unlink()
        tmp_root.rmdir()


def test_backup_auto_policy_retention_and_failed_new_keeps_old(tmp_path, monkeypatch):
    with platform_env(tmp_path) as env:
        station = create_station(
            env, name="Auto Radio", slug="auto-radio",
            icon="Orbit", color="#B9A5E8"
        )["station"]
        _populate_station(env, station["id"])

        # Validation of policy parameters.
        for bad in (
            {"type": "weird"},
            {"interval_hours": 0},
            {"retention_keep": 0},
            {"station_ids": ["st_missing"]},
            {"auto_backups": "yes"},
        ):
            response = env.client.put(
                "/api/platform/backups/policy", headers=env.owner_headers, json=bad
            )
            assert response.status_code == 422, bad

        enabled = env.client.put(
            "/api/platform/backups/policy",
            headers=env.owner_headers,
            json={
                "auto_backups": True,
                "type": "settings_data",
                "station_ids": "all",
                "interval_hours": 1,
                "retention_keep": 1,
            },
        )
        assert enabled.status_code == 200, enabled.text
        pdata = enabled.json()
        assert pdata["policy"]["auto_backups"] is True
        assert pdata["next_run_at"]
        # Enabling does not create an archive immediately.
        assert db_conn(env)["backups"] == []
        assert env.app.state.backup_manager.run_due(env.clock.now()) == []
        # Manual backup existing separately must never be auto-pruned.
        manual = env.client.post(
            "/api/platform/backups",
            headers=env.owner_headers,
            json={"station_id": station["id"], "type": "settings_data"},
        ).json()["backup"]
        manual_row = wait_backup(env, manual["id"])
        assert manual_row["state"] == "success"
        manual_file = backups.backup_path(env.settings, manual_row["file_name"])

        manager = env.app.state.backup_manager
        # Force first automatic run due.
        conn = db.open_db(env.settings)
        try:
            with db.transaction(conn):
                db.set_setting(
                    conn, "backup_next_run_at", "2020-01-01T00:00:00.000Z", "2020-01-01T00:00:00.000Z"
                )
        finally:
            conn.close()
        first_ids = manager.run_due(env.clock.now())
        assert len(first_ids) == 1
        first_row = wait_backup(env, first_ids[0])
        assert first_row["state"] == "success"
        assert first_row["trigger_type"] == "auto"
        first_file = backups.backup_path(env.settings, first_row["file_name"])
        assert first_file.exists()

        # Second automatic run after interval advances; retention keep=1 removes
        # the older automatic backup only after the new one succeeds.
        env.clock.advance(3600 + 5)
        conn = db.open_db(env.settings)
        try:
            with db.transaction(conn):
                db.set_setting(
                    conn, "backup_next_run_at", "2020-01-01T00:00:00.000Z", "2020-01-01T00:00:00.000Z"
                )
        finally:
            conn.close()
        second_ids = manager.run_due(env.clock.now())
        assert len(second_ids) == 1
        second_row = wait_backup(env, second_ids[0])
        assert second_row["state"] == "success"
        assert not first_file.exists()
        auto_rows = [
            row for row in db_conn(env)["backups"] if row["trigger_type"] == "auto"
        ]
        assert [row["id"] for row in auto_rows] == [second_row["id"]]
        assert manual_file.exists()

        # Failed new automatic backup must keep the last successful auto copy.
        env.clock.advance(3600 + 5)
        conn = db.open_db(env.settings)
        try:
            with db.transaction(conn):
                db.set_setting(
                    conn, "backup_next_run_at", "2020-01-01T00:00:00.000Z", "2020-01-01T00:00:00.000Z"
                )
        finally:
            conn.close()

        def fail_disk(settings, required):
            raise ApiError(507, "insufficient_disk", "no space")

        monkeypatch.setattr(backups, "check_disk_space", fail_disk)
        third_ids = manager.run_due(env.clock.now())
        assert len(third_ids) == 1
        third_row = wait_backup(env, third_ids[0])
        assert third_row["state"] == "failed"
        second_file = backups.backup_path(env.settings, second_row["file_name"])
        assert second_file.exists()
        assert any(
            row["id"] == second_row["id"] and row["state"] == "success"
            for row in db_conn(env)["backups"]
        )
        # Manual archive still untouched.
        assert manual_file.exists()

        # Disabling automation stops future runs and preserves archives.
        disabled = env.client.put(
            "/api/platform/backups/policy",
            headers=env.owner_headers,
            json={"auto_backups": False},
        )
        assert disabled.status_code == 200
        assert disabled.json()["next_run_at"] in (None, "")
        assert manager.run_due(env.clock.now()) == []
        assert second_file.exists()


def test_restore_confirmation_validation_single_station_and_deleted_station(tmp_path):
    with platform_env(tmp_path) as env:
        station_a = create_station(
            env, name="Restore A", slug="restore-a",
            icon="Orbit", color="#B9A5E8", description="original"
        )["station"]
        station_b = create_station(
            env, name="Restore B", slug="restore-b",
            icon="Star", color="#93D18D"
        )["station"]
        dir_a = _populate_station(env, station_a["id"], db_value="before", audio=b"old-audio")
        dir_b = _populate_station(env, station_b["id"], db_value="b-before", audio=b"b-audio")
        # A config override saved with backup metadata.
        cfg_a = env.client.get("/api/admin/stations/restore-a/config").json()
        updated_a = env.client.put(
            "/api/admin/stations/restore-a/config",
            headers=env.owner_headers,
            json={"revision": cfg_a["revision"], "bitrate": 192, "timezone": "UTC"},
        )
        assert updated_a.status_code == 200
        # Make the full snapshot of A.
        full_payload = env.client.post(
            "/api/platform/backups",
            headers=env.owner_headers,
            json={"station_id": station_a["id"], "type": "full"},
        ).json()["backup"]
        full_row = wait_backup(env, full_payload["id"])
        assert full_row["state"] == "success"
        full_archive_path = backups.backup_path(env.settings, full_row["file_name"])
        # Settings-data snapshot after the full snapshot (same DB "before").
        settings_payload = env.client.post(
            "/api/platform/backups",
            headers=env.owner_headers,
            json={"station_id": station_a["id"], "type": "settings_data"},
        ).json()["backup"]
        settings_row = wait_backup(env, settings_payload["id"])
        assert settings_row["state"] == "success"
        # A backup for B used for cross-station manifest validation.
        b_payload = env.client.post(
            "/api/platform/backups",
            headers=env.owner_headers,
            json={"station_id": station_b["id"], "type": "full"},
        ).json()["backup"]
        b_row = wait_backup(env, b_payload["id"])

        # Modify A live: metadata, slug? keep slug (test metadata restore), files.
        changed = env.client.put(
            "/api/admin/stations/restore-a/config",
            headers=env.owner_headers,
            json={
                "revision": 2,
                "name": "Modified A",
                "description": "changed",
                "visible": False,
                "icon": "Zap",
                "color": "#F0A6C8",
                "bitrate": None,
                "timezone": None,
            },
        )
        assert changed.status_code == 200
        (dir_a / "music" / "song.mp3").write_bytes(b"new-audio")
        (dir_a / "music" / "extra.mp3").write_bytes(b"extra")
        (dir_a / "covers" / "cover.jpg").write_bytes(b"new-cover")
        conn = sqlite3.connect(str(dir_a / "app.db"))
        try:
            conn.execute("UPDATE tracks SET title='after' WHERE id='t1'")
            conn.commit()
        finally:
            conn.close()
        b_conn = sqlite3.connect(str(dir_b / "app.db"))
        try:
            b_db_title = b_conn.execute(
                "SELECT title FROM tracks WHERE id='t1'"
            ).fetchone()[0]
        finally:
            b_conn.close()
        b_before_snapshot = {
            "music": (dir_b / "music" / "song.mp3").read_bytes(),
            "db": b_db_title,
        }
        # B metadata stays as is.
        b_cfg_before = env.client.get("/api/admin/stations/restore-b/config").json()["metadata"]

        # Confirmation is mandatory.
        missing = env.client.post(
            f"/api/platform/backups/{full_row['id']}/restore",
            headers=env.owner_headers,
            json={},
        )
        assert missing.status_code == 422
        assert missing.json()["detail"]["code"] == "confirmation_required"
        # Non-owner cannot restore.
        admin_id = create_admin(
            env, "restadmin", "rest-pass-1", station_ids=[station_a["id"]]
        )
        admin_headers = as_user(env, "restadmin", "rest-pass-1")
        assert (
            env.client.post(
                f"/api/platform/backups/{full_row['id']}/restore",
                headers=admin_headers,
                json={"confirm": True},
            ).status_code
            == 403
        )
        # Owner login again after admin session switch.
        owner_headers = as_user(env, OWNER_USERNAME, OWNER_PASSWORD)

        # Foreign archive manifest fails isolated validation before any change.
        original_b_path = backups.backup_path(env.settings, b_row["file_name"])
        original_b_bytes = original_b_path.read_bytes()
        conn = db.open_db(env.settings)
        try:
            with db.transaction(conn):
                # Point B's record at A's archive (manifest station_id mismatch).
                conn.execute(
                    "UPDATE backups SET file_name = ? WHERE id = ?",
                    (full_row["file_name"], b_row["id"]),
                )
        finally:
            conn.close()
        mismatch = env.client.post(
            f"/api/platform/backups/{b_row['id']}/restore",
            headers=owner_headers,
            json={"confirm": True},
        )
        assert mismatch.status_code == 422
        assert mismatch.json()["detail"]["code"] == "restore_validation_failed"
        assert (dir_b / "music" / "song.mp3").read_bytes() == b"b-audio"
        # Corrupted archive fails validation and touches nothing.
        bad_archive = backups.backup_path(env.settings, full_row["file_name"])
        original_full = bad_archive.read_bytes()
        corrupt_id = "bk_" + "deadbeef1234"
        corrupt_name = "corrupt.tar.gz"
        (env.settings.backups_dir / corrupt_name).write_bytes(b"not a tar archive")
        conn = db.open_db(env.settings)
        try:
            now = env.clock.now().isoformat().replace("+00:00", "Z")
            with db.transaction(conn):
                conn.execute(
                    "INSERT INTO backups(id, station_id, type, trigger_type, state, file_name, "
                    "size_bytes, estimate_bytes, created_at, verified) "
                    "VALUES(?, ?, 'full', 'manual', 'success', ?, 10, 10, ?, 1)",
                    (corrupt_id, station_a["id"], corrupt_name, now),
                )
        finally:
            conn.close()
        corrupt = env.client.post(
            f"/api/platform/backups/{corrupt_id}/restore",
            headers=owner_headers,
            json={"confirm": True},
        )
        assert corrupt.status_code == 422
        assert (dir_a / "music" / "song.mp3").read_bytes() == b"new-audio"
        # Restore B's record pointer for cleanliness.
        conn = db.open_db(env.settings)
        try:
            with db.transaction(conn):
                conn.execute(
                    "UPDATE backups SET file_name = ? WHERE id = ?",
                    (b_row["file_name"], b_row["id"]),
                )
        finally:
            conn.close()
        assert original_b_bytes == original_b_path.read_bytes()

        # Full restore of A restores metadata+files, stops station via runner,
        # touches only A, and pushes restored effective settings.
        env.station.effective_calls.clear()
        env.runner.calls.clear()
        restored = env.client.post(
            f"/api/platform/backups/{full_row['id']}/restore",
            headers=owner_headers,
            json={"confirm": True},
        )
        assert restored.status_code == 200, restored.text
        rdata = restored.json()
        assert rdata["ok"] is True
        assert rdata["restored_station_id"] == station_a["id"]
        assert rdata["restored_type"] == "full"
        assert rdata["isolated_check"]["validated"] is True
        calls = env.runner.calls
        assert ("stop", station_a["id"]) in calls
        assert ("fix_ownership", station_a["id"]) in calls
        assert calls.index(("stop", station_a["id"])) < calls.index(
            ("fix_ownership", station_a["id"])
        ) < calls.index(("start_backend", station_a["id"]))
        assert not any(
            call[0] == "start" and call[1] == station_a["id"] for call in calls
        )
        # Metadata restored (including slug/name/icon/color/visibility/overrides).
        cfg_after = env.client.get("/api/admin/stations/restore-a/config").json()
        assert cfg_after["metadata"]["name"] == "Restore A"
        assert cfg_after["metadata"]["description"] == "original"
        assert cfg_after["metadata"]["visible"] is True
        assert cfg_after["metadata"]["icon"] == "Orbit"
        assert cfg_after["metadata"]["color"] == "#B9A5E8"
        assert cfg_after["effective"]["bitrate"] == 192
        assert cfg_after["effective"]["schedule_timezone"] == "UTC"
        # Files and DB restored; extra file from modified state is gone.
        assert (dir_a / "music" / "song.mp3").read_bytes() == b"old-audio"
        assert not (dir_a / "music" / "extra.mp3").exists()
        assert (dir_a / "covers" / "cover.jpg").read_bytes() == b"\xff\xd8cover"
        conn = sqlite3.connect(str(dir_a / "app.db"))
        try:
            assert conn.execute("SELECT title FROM tracks WHERE id='t1'").fetchone()[0] == "before"
            assert (
                conn.execute(
                    "SELECT COUNT(*) FROM settings WHERE key LIKE '_qrng%'"
                ).fetchone()[0]
                == 0
            )
        finally:
            conn.close()
        # Effective settings push happened with restored data.
        assert env.station.effective_calls[-1]["name"] == "Restore A"
        assert env.station.effective_calls[-1]["bitrate"] == 192
        # Station B completely untouched.
        assert (dir_b / "music" / "song.mp3").read_bytes() == b"b-audio"
        assert b_cfg_before == env.client.get(
            "/api/admin/stations/restore-b/config"
        ).json()["metadata"]

        # settings_data restore restores DB but keeps current audio/covers;
        # it cannot recover deleted audio files.
        (dir_a / "music" / "song.mp3").unlink()
        (dir_a / "music" / "keep-untouched.mp3").write_bytes(b"keep-me")
        conn = sqlite3.connect(str(dir_a / "app.db"))
        try:
            conn.execute("UPDATE tracks SET title='modified-again' WHERE id='t1'")
            conn.commit()
        finally:
            conn.close()
        restored_data = env.client.post(
            f"/api/platform/backups/{settings_row['id']}/restore",
            headers=owner_headers,
            json={"confirm": True},
        )
        assert restored_data.status_code == 200, restored_data.text
        assert restored_data.json()["restored_type"] == "settings_data"
        assert not (dir_a / "music" / "song.mp3").exists()  # not recovered
        assert (dir_a / "music" / "keep-untouched.mp3").read_bytes() == b"keep-me"
        conn = sqlite3.connect(str(dir_a / "app.db"))
        try:
            assert conn.execute("SELECT title FROM tracks WHERE id='t1'").fetchone()[0] == "before"
        finally:
            conn.close()

        # Playing station: restore stops then restarts it and preserves desired.
        started = env.client.post(
            "/api/admin/stations/restore-a/start", headers=owner_headers
        )
        assert started.status_code == 200
        env.runner.calls.clear()
        restored_playing = env.client.post(
            f"/api/platform/backups/{full_row['id']}/restore",
            headers=owner_headers,
            json={"confirm": True},
        )
        assert restored_playing.status_code == 200, restored_playing.text
        assert ("stop", station_a["id"]) in env.runner.calls
        assert ("start", station_a["id"]) in env.runner.calls
        assert ("fix_ownership", station_a["id"]) in env.runner.calls
        assert env.runner.calls.index(("fix_ownership", station_a["id"])) < env.runner.calls.index(
            ("start", station_a["id"])
        )
        assert restored_playing.json()["restarted"] is True
        assert (
            env.client.get("/api/admin/stations/restore-a/config").json()["station"]["runtime"][
                "observed_state"
            ]
            == "running"
        )

        # Deleted station can be restored from its backup under the same ID/slug.
        station_c = create_station(
            env, headers=owner_headers, name="Restore C", slug="restore-c",
            icon="Orbit", color="#B9A5E8"
        )["station"]
        dir_c = _populate_station(env, station_c["id"], db_value="c-before", audio=b"c-audio")
        c_backup = env.client.post(
            "/api/platform/backups",
            headers=owner_headers,
            json={"station_id": station_c["id"], "type": "full"},
        ).json()["backup"]
        c_row = wait_backup(env, c_backup["id"])
        owner_headers = as_user(env, OWNER_USERNAME, OWNER_PASSWORD)
        deleted = env.client.request(
            "DELETE",
            "/api/admin/stations/restore-c",
            headers=owner_headers,
            json={"confirm_name": "Restore C"},
        )
        assert deleted.status_code == 200
        assert not dir_c.exists()
        env.runner.calls.clear()
        restored_c = env.client.post(
            f"/api/platform/backups/{c_row['id']}/restore",
            headers=owner_headers,
            json={"confirm": True},
        )
        assert restored_c.status_code == 200, restored_c.text
        assert restored_c.json()["station"]["id"] == station_c["id"]
        assert restored_c.json()["station"]["slug"] == "restore-c"
        assert (dir_c / "music" / "song.mp3").read_bytes() == b"c-audio"
        assert ("fix_ownership", station_c["id"]) in env.runner.calls
        assert env.runner.calls.index(("fix_ownership", station_c["id"])) < env.runner.calls.index(
            ("start", station_c["id"])
        )
        assert ("stop", station_c["id"]) in env.runner.calls
        runtime_after = env.client.get(
            "/api/admin/stations/restore-c/config"
        ).json()["station"]["runtime"]
        assert runtime_after["desired_state"] == "stopped"
        assert runtime_after["observed_state"] == "stopped"
        public = env.client.get("/api/public/stations/restore-c")
        assert public.status_code == 200
        assert public.json()["id"] == station_c["id"]


def test_restore_fix_ownership_failure_rolls_back_existing_and_deleted_station(tmp_path):
    with platform_env(tmp_path) as env:
        station = create_station(
            env, name="Rollback Radio", slug="rollback-radio",
            icon="Orbit", color="#B9A5E8"
        )["station"]
        directory = _populate_station(env, station["id"], db_value="before", audio=b"old")
        backup_payload = env.client.post(
            "/api/platform/backups",
            headers=env.owner_headers,
            json={"station_id": station["id"], "type": "full"},
        ).json()["backup"]
        backup_row = wait_backup(env, backup_payload["id"])
        assert backup_row["state"] == "success"

        # Modify live data and metadata after the snapshot.
        cfg = env.client.get("/api/admin/stations/rollback-radio/config").json()
        changed = env.client.put(
            "/api/admin/stations/rollback-radio/config",
            headers=env.owner_headers,
            json={"revision": cfg["revision"], "name": "Modified Rollback"},
        )
        assert changed.status_code == 200
        (directory / "music" / "song.mp3").write_bytes(b"new")
        (directory / "music" / "extra.mp3").write_bytes(b"extra")
        conn = sqlite3.connect(str(directory / "app.db"))
        try:
            conn.execute("UPDATE tracks SET title='after' WHERE id='t1'")
            conn.commit()
        finally:
            conn.close()

        env.runner.calls.clear()
        env.runner.fail_actions.add("fix_ownership")
        failed = env.client.post(
            f"/api/platform/backups/{backup_row['id']}/restore",
            headers=env.owner_headers,
            json={"confirm": True},
        )
        assert failed.status_code == 502, failed.text
        assert failed.json()["detail"]["code"] == "restore_ownership_failed"
        failed_calls = env.runner.calls
        assert ("fix_ownership", station["id"]) in failed_calls
        # Previous stopped runtime is restarted after rollback (backend only).
        assert ("start_backend", station["id"]) in failed_calls
        assert failed_calls.index(("fix_ownership", station["id"])) < failed_calls.index(
            ("start_backend", station["id"])
        )
        # All file changes were rolled back; metadata/revision unchanged.
        assert (directory / "music" / "song.mp3").read_bytes() == b"new"
        assert (directory / "music" / "extra.mp3").read_bytes() == b"extra"
        conn = sqlite3.connect(str(directory / "app.db"))
        try:
            assert conn.execute("SELECT title FROM tracks WHERE id='t1'").fetchone()[0] == "after"
        finally:
            conn.close()
        cfg_after_fail = env.client.get("/api/admin/stations/rollback-radio/config").json()
        assert cfg_after_fail["station"]["name"] == "Modified Rollback"
        assert cfg_after_fail["revision"] == changed.json()["revision"]
        assert not list(directory.glob(".restore-old-*"))
        conn = db.open_db(env.settings)
        try:
            assert conn.execute(
                "SELECT restored_at FROM backups WHERE id = ?", (backup_row["id"],)
            ).fetchone()["restored_at"] is None
        finally:
            conn.close()

        # Retry succeeds after the helper is available again.
        env.runner.fail_actions.clear()
        retried = env.client.post(
            f"/api/platform/backups/{backup_row['id']}/restore",
            headers=env.owner_headers,
            json={"confirm": True},
        )
        assert retried.status_code == 200, retried.text
        assert (directory / "music" / "song.mp3").read_bytes() == b"old"
        cfg_restored = env.client.get("/api/admin/stations/rollback-radio/config").json()
        assert cfg_restored["station"]["name"] == "Rollback Radio"

        # Deleted station: ownership failure leaves no registry row/directory.
        station2 = create_station(
            env, name="Deleted Rollback", slug="deleted-rollback",
            icon="Star", color="#93D18D"
        )["station"]
        dir2 = _populate_station(env, station2["id"], db_value="c-before", audio=b"c-old")
        backup2 = env.client.post(
            "/api/platform/backups",
            headers=env.owner_headers,
            json={"station_id": station2["id"], "type": "full"},
        ).json()["backup"]
        wait_backup(env, backup2["id"])
        deleted = env.client.request(
            "DELETE",
            "/api/admin/stations/deleted-rollback",
            headers=env.owner_headers,
            json={"confirm_name": "Deleted Rollback"},
        )
        assert deleted.status_code == 200
        assert not dir2.exists()
        env.runner.calls.clear()
        env.runner.fail_actions.add("fix_ownership")
        failed2 = env.client.post(
            f"/api/platform/backups/{backup2['id']}/restore",
            headers=env.owner_headers,
            json={"confirm": True},
        )
        assert failed2.status_code == 502
        assert failed2.json()["detail"]["code"] == "restore_ownership_failed"
        assert any(c == ("fix_ownership", station2["id"]) for c in env.runner.calls)
        assert not any(
            c[0] in ("start", "start_backend") and c[1] == station2["id"]
            for c in env.runner.calls
        )
        assert env.client.get("/api/public/stations/deleted-rollback").status_code == 404
        assert not dir2.exists()
        assert all(
            row["id"] != station2["id"] for row in db_conn(env)["stations"]
        )
        # Retry restores the deleted station under the same ID and slug.
        env.runner.fail_actions.clear()
        restored2 = env.client.post(
            f"/api/platform/backups/{backup2['id']}/restore",
            headers=env.owner_headers,
            json={"confirm": True},
        )
        assert restored2.status_code == 200, restored2.text
        assert restored2.json()["station"]["id"] == station2["id"]
        assert restored2.json()["station"]["slug"] == "deleted-rollback"
        assert (dir2 / "music" / "song.mp3").read_bytes() == b"c-old"


def test_restore_failure_restarts_playing_station_engine_and_backend(tmp_path):
    with platform_env(tmp_path) as env:
        station = create_station(
            env, name="Playing Rollback", slug="playing-rollback",
            icon="Orbit", color="#B9A5E8"
        )["station"]
        directory = _populate_station(env, station["id"], db_value="before", audio=b"old")
        backup = env.client.post(
            "/api/platform/backups",
            headers=env.owner_headers,
            json={"station_id": station["id"], "type": "full"},
        ).json()["backup"]
        wait_backup(env, backup["id"])
        started = env.client.post(
            "/api/admin/stations/playing-rollback/start",
            headers=env.owner_headers,
        )
        assert started.status_code == 200, started.text
        assert started.json()["runtime"]["desired_state"] == "playing"
        assert started.json()["runtime"]["observed_state"] == "running"
        (directory / "music" / "song.mp3").write_bytes(b"new")
        env.runner.calls.clear()
        env.runner.fail_actions.add("fix_ownership")
        failed = env.client.post(
            f"/api/platform/backups/{backup['id']}/restore",
            headers=env.owner_headers,
            json={"confirm": True},
        )
        assert failed.status_code == 502
        assert failed.json()["detail"]["code"] == "restore_ownership_failed"
        calls = env.runner.calls
        assert ("fix_ownership", station["id"]) in calls
        # Playing station: previous engine+backend are started again after the
        # failed restore rolled files back.
        assert ("start", station["id"]) in calls
        assert calls.index(("fix_ownership", station["id"])) < calls.index(
            ("start", station["id"])
        )
        assert (directory / "music" / "song.mp3").read_bytes() == b"new"
        cfg = env.client.get("/api/admin/stations/playing-rollback/config").json()
        assert cfg["station"]["runtime"]["desired_state"] == "playing"
        assert cfg["station"]["runtime"]["observed_state"] == "running"
