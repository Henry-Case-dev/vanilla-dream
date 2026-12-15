"""VD5-03: at-rest permissions for the settings database (ANU API key)."""

from __future__ import annotations

import os
import stat
from dataclasses import replace
from pathlib import Path

import pytest

from app import db
from app.config import Settings

ROOT = Path(__file__).resolve().parents[2]
POSIX_ONLY = pytest.mark.skipif(os.name != "posix", reason="POSIX mode bits")


def _settings(tmp_path: Path) -> Settings:
    return replace(Settings.from_env(), db_path=tmp_path / "state" / "app.db")


def _mode(path: Path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


@POSIX_ONLY
def test_enforce_db_permissions_applies_and_is_idempotent(tmp_path):
    settings = _settings(tmp_path)
    state = settings.db_path.parent
    state.mkdir(parents=True)
    settings.db_path.write_bytes(b"")
    wal = Path(f"{settings.db_path}-wal")
    shm = Path(f"{settings.db_path}-shm")
    wal.write_bytes(b"")
    shm.write_bytes(b"")
    os.chmod(state, 0o755)
    for path in (settings.db_path, wal, shm):
        os.chmod(path, 0o644)

    db.enforce_db_permissions(settings)
    assert _mode(state) == 0o750
    for path in (settings.db_path, wal, shm):
        assert _mode(path) == 0o600

    # A second startup must not change anything (and must not fail).
    db.enforce_db_permissions(settings)
    assert _mode(state) == 0o750
    for path in (settings.db_path, wal, shm):
        assert _mode(path) == 0o600


@POSIX_ONLY
def test_open_db_hardens_new_database_and_wal_files(tmp_path):
    settings = _settings(tmp_path)
    conn = db.open_db(settings)
    try:
        conn.execute("CREATE TABLE t (x INTEGER)")
        conn.execute("INSERT INTO t VALUES (1)")
        conn.commit()
    finally:
        conn.close()

    # open_db already hardened the directory/database; the WAL/SHM sidecars
    # appear during the first write, so a later startup re-applies the same
    # idempotent rule (production also sets UMask=0077 on the API unit).
    db.enforce_db_permissions(settings)
    assert _mode(settings.db_path.parent) == 0o750
    assert _mode(settings.db_path) == 0o600
    for suffix in ("-wal", "-shm"):
        sidecar = Path(f"{settings.db_path}{suffix}")
        if sidecar.exists():
            assert _mode(sidecar) == 0o600


def test_enforce_db_permissions_is_idempotent_with_simulated_posix(tmp_path, monkeypatch):
    from types import SimpleNamespace

    settings = _settings(tmp_path)
    state = str(settings.db_path.parent)
    db_path = str(settings.db_path)
    paths = [state, db_path, f"{db_path}-wal", f"{db_path}-shm"]
    modes = {path: (0o755 if path == state else 0o644) for path in paths}
    calls: list[tuple[str, int]] = []

    monkeypatch.setattr(os, "name", "posix")
    monkeypatch.setattr(
        Path, "stat", lambda self: SimpleNamespace(st_mode=modes[str(self)])
    )

    def fake_chmod(self, mode):  # noqa: ANN001 - pathlib signature
        calls.append((str(self), mode))
        modes[str(self)] = mode

    monkeypatch.setattr(Path, "chmod", fake_chmod)
    db.enforce_db_permissions(settings)
    assert modes[state] == 0o750
    for path in paths[1:]:
        assert modes[path] == 0o600

    first_pass = len(calls)
    db.enforce_db_permissions(settings)
    assert len(calls) == first_pass, "second startup must not chmod again"


def test_enforce_db_permissions_targets_private_modes(tmp_path, monkeypatch):
    settings = _settings(tmp_path)
    settings.db_path.parent.mkdir(parents=True)
    settings.db_path.write_bytes(b"")
    calls: list[tuple[str, int]] = []

    def record_chmod(self, mode):  # noqa: ANN001 - pathlib signature
        calls.append((str(self), mode))

    monkeypatch.setattr(os, "name", "posix")
    monkeypatch.setattr(Path, "chmod", record_chmod)
    db.enforce_db_permissions(settings)
    assert (str(settings.db_path.parent), 0o750) in calls
    assert (str(settings.db_path), 0o600) in calls


def test_enforce_db_permissions_never_raises_on_denied_chmod(tmp_path, monkeypatch):
    settings = _settings(tmp_path)
    settings.db_path.parent.mkdir(parents=True)
    settings.db_path.write_bytes(b"")

    def deny(self, mode):  # noqa: ANN001 - pathlib signature
        raise PermissionError("not the owner")

    # Force the POSIX branch even on a developer Windows host so the
    # best-effort behaviour is covered everywhere.
    monkeypatch.setattr(os, "name", "posix")
    monkeypatch.setattr(Path, "chmod", deny)
    db.enforce_db_permissions(settings)  # must not raise


def test_api_unit_sets_private_umask():
    text = (ROOT / "deploy/systemd/vanilla-dream-radio-api.service").read_text(
        encoding="utf-8"
    )
    assert "UMask=0077" in text


def test_backup_unit_sets_private_umask():
    text = (ROOT / "deploy/systemd/vanilla-dream-radio-backup.service").read_text(
        encoding="utf-8"
    )
    assert "UMask=0077" in text


def test_install_hardens_state_directory_and_database():
    text = (ROOT / "deploy/install.sh").read_text(encoding="utf-8")
    assert 'install -d -o "$RADIO_USER" -g "$RADIO_GROUP" -m 0750 "$STATE_DIR"' in text
    assert 'chmod 0750 "$STATE_DIR"' in text
    assert 'chmod 0600 "$db_file"' in text
    assert 'chown "$RADIO_USER:$RADIO_GROUP" "$db_file"' in text
    assert "app.db-wal" in text and "app.db-shm" in text
    assert "find \"$BACKUP_DIR\"" in text


def test_update_hardens_state_database_and_backups():
    text = (ROOT / "deploy/update.sh").read_text(encoding="utf-8")
    assert '-m 0750 /var/lib/vanilla-dream-radio' in text
    assert 'chmod 0600 "$db_file"' in text
    assert 'chown "$RADIO_USER:$RADIO_USER" "$db_file"' in text
    assert 'chmod 0600 "$BACKUP_FILE"' in text
    assert 'find "$BACKUP_DIR" -maxdepth 1 -type f -name' in text
    assert "stat -c '%a %U:%G' /var/lib/vanilla-dream-radio/app.db" in text


@POSIX_ONLY
def test_station_db_uses_shared_group_modes_instead_of_platform_private_modes(tmp_path):
    platform = _settings(tmp_path / "platform")
    station = replace(
        platform,
        db_path=tmp_path / "station" / "app.db",
        station_id="st_0123456789ab",
        station_slug="station-a",
        station_dir=tmp_path / "station",
        platform_mode=True,
    )
    assert db.db_permission_modes(platform) == (0o750, 0o600)
    assert db.db_permission_modes(station) == (0o2770, 0o660)

    state = station.db_path.parent
    state.mkdir(parents=True)
    station.db_path.write_bytes(b"")
    for suffix in ("-wal", "-shm"):
        Path(f"{station.db_path}{suffix}").write_bytes(b"")
    os.chmod(state, 0o750)
    for path in (
        station.db_path,
        Path(f"{station.db_path}-wal"),
        Path(f"{station.db_path}-shm"),
    ):
        os.chmod(path, 0o600)

    db.enforce_db_permissions(station)
    assert _mode(state) == 0o2770
    assert _mode(state) & 0o007 == 0
    for path in (
        station.db_path,
        Path(f"{station.db_path}-wal"),
        Path(f"{station.db_path}-shm"),
    ):
        assert _mode(path) == 0o660
        assert _mode(path) & 0o007 == 0
        assert _mode(path) & 0o060 == 0o060
    # Idempotent and still does not touch a platform-style database elsewhere.
    db.enforce_db_permissions(station)
    platform_state = platform.db_path.parent
    platform_state.mkdir(parents=True, exist_ok=True)
    platform.db_path.write_bytes(b"")
    os.chmod(platform_state, 0o755)
    os.chmod(platform.db_path, 0o644)
    db.enforce_db_permissions(platform)
    assert _mode(platform_state) == 0o750
    assert _mode(platform.db_path) == 0o600
    # platform_mode=True alone (no station_id) keeps the private platform mode.
    platform_mode_only = replace(platform, platform_mode=True)
    assert db.db_permission_modes(platform_mode_only) == (0o750, 0o600)


@POSIX_ONLY
def test_open_db_station_applies_station_modes_to_wal_and_shm(tmp_path):
    base = _settings(tmp_path / "platform")
    station = replace(
        base,
        db_path=tmp_path / "station" / "app.db",
        station_id="st_0123456789ab",
        station_slug="station-a",
        station_dir=tmp_path / "station",
        platform_mode=True,
    )
    station.db_path.parent.mkdir(parents=True)
    os.chmod(station.db_path.parent, 0o750)
    conn = db.open_db(station)
    try:
        assert _mode(station.db_path.parent) == 0o2770
        assert _mode(station.db_path) == 0o660
        # Sidecars exist and are already 0660 right after open_db, before the
        # first caller write, even under a broader process umask.
        for suffix in ("-wal", "-shm"):
            sidecar = Path(f"{station.db_path}{suffix}")
            assert sidecar.exists(), suffix
            assert _mode(sidecar) == 0o660, (suffix, oct(_mode(sidecar)))
        conn.execute("CREATE TABLE t (x INTEGER)")
        conn.execute("INSERT INTO t VALUES (1)")
        conn.commit()
        for suffix in ("-wal", "-shm"):
            sidecar = Path(f"{station.db_path}{suffix}")
            if sidecar.exists():
                assert _mode(sidecar) == 0o660
    finally:
        conn.close()


def test_open_db_calls_permission_enforcement():
    text = (ROOT / "backend/app/db.py").read_text(encoding="utf-8")
    assert "def enforce_db_permissions(" in text
    assert "enforce_db_permissions(settings)" in text
    assert "STATE_DIR_MODE = 0o750" in text
    assert "DB_FILE_MODE = 0o600" in text
    assert "STATION_DIR_MODE = 0o2770" in text
    assert "STATION_DB_FILE_MODE = 0o660" in text
