"""Shared-group station permissions and fix-ownership contract tests."""

from __future__ import annotations

import os
import sqlite3
import stat
from pathlib import Path

import pytest

from app.platform import db
from app.platform.runtime import RuntimeCommandError, RuntimeRunner
from tests.test_platform_support import (
    create_station,
    db_conn,
    platform_env,
    wait_backup,
)


def _station_dir(env, station_id: str) -> Path:
    conn = db.open_db(env.settings)
    try:
        row = conn.execute(
            "SELECT data_dir FROM stations WHERE id = ?", (station_id,)
        ).fetchone()
        return Path(row["data_dir"])
    finally:
        conn.close()


def test_station_layout_and_config_file_use_shared_group_modes(tmp_path):
    with platform_env(tmp_path) as env:
        station = create_station(
            env, name="Perm Radio", slug="perm-radio",
            icon="Orbit", color="#B9A5E8"
        )["station"]
        directory = _station_dir(env, station["id"])
        assert stat.S_IMODE(directory.stat().st_mode) == 0o2770
        for relative in ("music", "covers", "covers/playlists", "runtime", "exports", "logs"):
            target = directory / relative
            assert target.is_dir()
            assert stat.S_IMODE(target.stat().st_mode) == 0o2770, relative
        config_file = directory / "station.json"
        assert stat.S_IMODE(config_file.stat().st_mode) == 0o660

        # Rewriting station.json during config update keeps 0660 even if a
        # previous mode was more restrictive (e.g. legacy 0640).
        os.chmod(config_file, 0o640)
        updated = env.client.put(
            "/api/admin/stations/perm-radio/config",
            headers=env.owner_headers,
            json={"revision": 1, "name": "Perm Radio 2"},
        )
        assert updated.status_code == 200, updated.text
        assert stat.S_IMODE(config_file.stat().st_mode) == 0o660


def test_runtime_runner_maps_fix_ownership_and_validates_station_id(tmp_path):
    runner = RuntimeRunner("sudo -n /usr/local/sbin/vd-stationctl")
    assert runner._argv("fix_ownership", "st_abcdef123456") == [
        "sudo",
        "-n",
        "/usr/local/sbin/vd-stationctl",
        "fix-ownership",
        "st_abcdef123456",
    ]
    for bad in ("", "st_", "st_XYZ", "station1", "st_abc\n"):
        with pytest.raises(RuntimeCommandError):
            runner._argv("fix_ownership", bad)
    with pytest.raises(RuntimeCommandError):
        runner._argv("shell", "st_abcdef123456")

    # Real invocation through a tiny executable stub (no systemd/root needed).
    script = tmp_path / "fake-stationctl"
    log = tmp_path / "calls.txt"
    script.write_text(
        "#!/bin/sh\n"
        f"printf '%s\\n' \"$*\" >> '{log}'\n"
        "exit 0\n",
        encoding="utf-8",
    )
    os.chmod(script, 0o755)
    local_runner = RuntimeRunner(str(script))
    result = local_runner("fix_ownership", "st_abcdef123456")
    assert result["ok"] is True
    assert log.read_text(encoding="utf-8").strip() == "fix-ownership st_abcdef123456"


def test_restore_rewrites_station_config_with_group_mode_and_fix_ownership(tmp_path):
    with platform_env(tmp_path) as env:
        station = create_station(
            env, name="Restore Perm", slug="restore-perm",
            icon="Orbit", color="#B9A5E8"
        )["station"]
        directory = _station_dir(env, station["id"])
        db_file = directory / "app.db"
        conn = sqlite3.connect(str(db_file))
        try:
            conn.execute("CREATE TABLE tracks(id TEXT PRIMARY KEY, title TEXT)")
            conn.execute("INSERT INTO tracks(id, title) VALUES('t1', 'before')")
            conn.commit()
        finally:
            conn.close()
        created = env.client.post(
            "/api/platform/backups",
            headers=env.owner_headers,
            json={"station_id": station["id"], "type": "full"},
        ).json()["backup"]
        wait_backup(env, created["id"])
        os.chmod(directory / "station.json", 0o640)
        env.runner.calls.clear()
        restored = env.client.post(
            f"/api/platform/backups/{created['id']}/restore",
            headers=env.owner_headers,
            json={"confirm": True},
        )
        assert restored.status_code == 200, restored.text
        assert ("fix_ownership", station["id"]) in env.runner.calls
        assert stat.S_IMODE((directory / "station.json").stat().st_mode) == 0o660
        assert stat.S_IMODE(directory.stat().st_mode) == 0o2770
        assert restored.json()["station"]["name"] == "Restore Perm"
        assert db_conn(env)["stations"][0]["observed_state"] == "stopped"
