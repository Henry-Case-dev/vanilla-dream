"""VD-RADIO-NETWORK-08 ops/deploy/migration tests (isolated temp dirs only).

Covers:
* systemd/caddy/sudoers deployment topology and zero-station install/update;
* shared Icecast 2.4 per-mount unique source credentials and station liquidsoap
  config generation without duplicating the music core;
* narrow stationctl validation and lifecycle/provisioning;
* idempotent 1.5.1 -> 2.0.0 migration with preserved rows/credentials/ANU
  quota, safe rerun and explicit rollback/fail-closed cases;
* compact database-only infrastructure backup;
* deploy helper syntax and shellcheck (when installed).
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import importlib.util
import json
import os
import re
import shutil
import socket
import sqlite3
import stat
import subprocess
import sys
import time
from pathlib import Path

import pytest

from tests.helpers import short_temp_dir

ROOT = Path(__file__).resolve().parents[2]
DEPLOY = ROOT / "deploy"
TEST_PLATFORM_SECRET = b"0123456789abcdef0123456789abcdef"
MIGRATE = DEPLOY / "migrate_v2.py"
STATION_PROVISION = DEPLOY / "station_provision.py"
ICECAST_CONFIG = DEPLOY / "icecast_config.py"
PLATFORM_ENV = DEPLOY / "platform_env.py"
BACKUP_V2 = DEPLOY / "backup_v2.py"
STATIONCTL = DEPLOY / "stationctl.sh"
PROVISION_WORKER = DEPLOY / "provision_worker.py"
SITE_TEMPLATE = DEPLOY / "caddy" / "vanilla-dream.caddy"


def _bash() -> str | None:
    for candidate in ("/bin/bash", shutil.which("bash")):
        if candidate and Path(candidate).exists():
            return candidate
    return None


def _posix(path: Path) -> str:
    return str(path)


def _expected_vdradio_gid() -> int:
    import grp

    try:
        return grp.getgrnam("vdradio").gr_gid
    except KeyError:
        return os.getegid()


def _run(argv, **kwargs):
    return subprocess.run(
        [str(item) for item in argv],
        capture_output=True,
        text=True,
        timeout=90,
        **kwargs,
    )


def _load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _password_hash(password: str, salt: bytes) -> str:
    return hashlib.scrypt(
        password.encode("utf-8"),
        salt=salt,
        n=2**14,
        r=8,
        p=1,
        maxmem=64 * 1024 * 1024,
        dklen=32,
    ).hex()


def _make_platform_env(
    root: Path, *, public_base: str = "https://vanilla-dream.cc.cd", create_secret: bool = True
) -> Path:
    env_dir = root / "etc" / "vanilla-dream-radio"
    env_dir.mkdir(parents=True, exist_ok=True)
    state = root / "var" / "lib" / "vanilla-dream-radio"
    state.mkdir(parents=True, exist_ok=True)
    secret = state / "platform.secret"
    if create_secret and not secret.exists():
        secret.write_bytes(TEST_PLATFORM_SECRET)
        os.chmod(secret, 0o600)
    env_file = env_dir / "env"
    env_file.write_text(
        "\n".join(
            [
                "# preserved DNS settings",
                "VD_PLATFORM_DB=" + str(state / "platform.db"),
                "VD_PUBLIC_BASE_URL=" + public_base,
                "VD_PUBLIC_ORIGINS=https://vanilla-dream.cc.cd,https://vanilladream.duckdns.org",
                "VD_INTERNAL_TOKEN=migrated-platform-token",
                "VD_ICECAST_ADMIN_PASSWORD=test-icecast-admin-secret",
                "VD_ANU_API_KEY=anu-secret-key-for-test",
                "VD_ANU_MONTHLY_QUOTA=250",
                "VD_LFDR_API_URL=https://lfdr.example.invalid/qrng",
                "VD_DNS_DOMAIN=vanilla-dream.cc.cd",
                "VD_DNS_PROVIDERS='[]'",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    return env_file


def _make_legacy_installation(root: Path) -> dict:
    schema_sql = (ROOT / "backend" / "app" / "schema.sql").read_text(encoding="utf-8")
    state = root / "var" / "lib" / "vanilla-dream-radio"
    state.mkdir(parents=True, exist_ok=True)
    db_path = state / "app.db"
    conn = sqlite3.connect(db_path)
    try:
        conn.executescript(schema_sql)
        salt = bytes.fromhex("00112233445566778899aabbccddeeff")
        password_hash = _password_hash("correct-horse-9", salt)
        conn.execute(
            "INSERT INTO admin(id, password_hash, salt, updated_at) VALUES(1, ?, ?, '2026-01-01T00:00:00+00:00')",
            (password_hash, salt.hex()),
        )
        conn.execute(
            "INSERT INTO sessions(id, token_hash, created_at, expires_at, last_seen) "
            "VALUES('old-session', 'old-hash', '2026-01-01T00:00:00+00:00', "
            "'2099-01-01T00:00:00+00:00', '2026-01-01T00:00:00+00:00')"
        )
        settings = {
            "station_name": "Vanilla Dream",
            "station_description": "Existing station",
            "station_genre": "Eclectic",
            "public_base_url": "https://vanilla-dream.cc.cd",
            "bitrate": "192",
            "timezone": "Europe/Moscow",
            "default_transition": "after_track",
            "desired_state": "playing",
            "playback_mode": "playlist",
            "selected_playlist_id": "library",
            "_qrng_anu_key_ui": "0",
            "admin_password_set": "1",
        }
        conn.executemany(
            "INSERT INTO settings(key, value) VALUES(?, ?)", settings.items()
        )
        conn.execute(
            "INSERT INTO tracks(id, sha256, path, ext, title, artist, album, duration, size, play_count, "
            "created_at, updated_at) VALUES('track-1', 'hash-1', 'track-1.mp3', '.mp3', "
            "'Track One', 'Artist', 'Album', 12.0, 100, 3, '2026-01-01T00:00:00+00:00', "
            "'2026-01-01T00:00:00+00:00')"
        )
        conn.execute(
            "INSERT INTO playlists(id, name, description, cover_path, shuffle, repeat_mode, system, "
            "created_at, updated_at) VALUES('library', 'Вся медиатека', '', NULL, 1, 'all', 1, "
            "'2026-01-01T00:00:00+00:00', '2026-01-01T00:00:00+00:00')"
        )
        conn.execute("INSERT INTO playlist_tracks(playlist_id, track_id, position) VALUES('library', 'track-1', 0)")
        conn.execute(
            "INSERT INTO queue_positions(id, track_id, source_kind, source_ref, manual, seq, state, "
            "created_at, engine_ref) VALUES('pos-1', 'track-1', 'library', 'library', 0, 1, 'pending', "
            "'2026-01-01T00:00:00+00:00', NULL)"
        )
        conn.execute(
            "INSERT INTO schedule_rules(id, name, playlist_id, rotation, days, start_min, end_min, "
            "enabled, priority, transition, created_at, updated_at) VALUES('sched-1', 'Main', "
            "'library', 1, '1,2,3,4,5,6,7', 0, 1440, 1, 0, 'after_track', "
            "'2026-01-01T00:00:00+00:00', '2026-01-01T00:00:00+00:00')"
        )
        conn.execute(
            "INSERT INTO rotations(id, name, mode, updated_at) VALUES('rot-1', 'Cycle', 'sequential', "
            "'2026-01-01T00:00:00+00:00')"
        )
        conn.execute(
            "INSERT INTO rotation_items(id, rotation_id, playlist_id, position, enabled, track_count) "
            "VALUES('item-1', 'rot-1', 'library', 0, 1, 1)"
        )
        conn.execute(
            "INSERT INTO history(track_id, position_id, started_at, ended_at, source_kind, source_ref, "
            "title, artist, album) VALUES('track-1', 'pos-1', '2026-01-01T00:00:00+00:00', "
            "'2026-01-01T00:00:12+00:00', 'library', 'library', 'Track One', 'Artist', 'Album')"
        )
        exports_dir = state / "exports" / "job-1"
        exports_dir.mkdir(parents=True)
        archive = exports_dir / "archive.zip"
        archive.write_bytes(b"zip-bytes")
        conn.execute(
            "INSERT INTO export_jobs(id, scope, scope_ref, track_ids, metadata_mode, format, state, "
            "processed, total, archive_path, archive_name, size, created_at, updated_at) "
            "VALUES('export-1', 'library', 'library', '[\"track-1\"]', 'tags', 'zip', 'ready', 1, 1, "
            "?, 'archive.zip', 9, '2026-01-01T00:00:00+00:00', '2026-01-01T00:00:00+00:00')",
            (str(archive),),
        )
        conn.execute("PRAGMA user_version = 6")
        conn.commit()
    finally:
        conn.close()
    music = root / "srv" / "vanilla-dream-radio" / "music"
    (music / ".pending").mkdir(parents=True)
    (music / "track-1.mp3").write_bytes(b"audio-track-one")
    (music / ".pending" / "pending-1.mp3").write_bytes(b"pending-audio")
    covers = root / "srv" / "vanilla-dream-radio" / "covers"
    (covers / "playlists").mkdir(parents=True)
    (covers / "track-1.jpg").write_bytes(b"cover-image")
    (covers / "playlists" / "library.jpg").write_bytes(b"playlist-cover")
    key_digest = hashlib.sha256(b"anu-secret-key-for-test").hexdigest()
    quota = {"version": 2, "month": "2026-12", "buckets": {key_digest: 7}}
    (state / "qrng-quota.json").write_text(json.dumps(quota), encoding="utf-8")
    env_file = _make_platform_env(root, create_secret=False)
    # Add platform aliases normally ensured by platform_env.py.
    with env_file.open("a", encoding="utf-8") as handle:
        handle.write("VD_PLATFORM_INTERNAL_TOKEN=migrated-platform-token\n")
        handle.write("VD_PLATFORM_MODE=1\n")
    return {
        "root": root,
        "env_file": env_file,
        "db": db_path,
        "music": music,
        "covers": covers,
        "exports": state / "exports",
        "quota": state / "qrng-quota.json",
        "password_hash": password_hash,
        "salt": salt.hex(),
        "key": "anu-secret-key-for-test",
        "archive": archive,
    }


def _migrate(root: Path, *extra: str, env_file: Path | None = None):
    return _run(
        [
            sys.executable,
            MIGRATE,
            "migrate",
            "--prefix",
            root,
            "--owner-username",
            "Henry-Case-dev",
            "--liquidsoap-source",
            ROOT / "radio" / "liquidsoap.liq",
            "--template",
            DEPLOY / "icecast.xml.template",
            *extra,
        ],
        env={**os.environ, **({"VDR_TEST_ENV": str(env_file)} if env_file else {})},
    )


# ---------------------------------------------------------------------------
# Deployment topology / units / caddy / helpers
# ---------------------------------------------------------------------------


def test_shell_scripts_have_valid_bash_syntax_and_shellcheck_if_available():
    bash = _bash()
    if bash is None:
        pytest.skip("bash is not available")
    scripts = [
        DEPLOY / "install.sh",
        DEPLOY / "update.sh",
        DEPLOY / "stationctl.sh",
        DEPLOY / "caddy" / "site.sh",
        DEPLOY / "permissions.sh",
        DEPLOY / "radio_env.py",
    ]
    for script in scripts:
        if script.suffix == ".py":
            result = _run([sys.executable, "-m", "py_compile", script])
        else:
            result = _run([bash, "-n", script])
        assert result.returncode == 0, (script, result.stderr)
    shellcheck = shutil.which("shellcheck")
    if shellcheck:
        for script in (STATIONCTL, DEPLOY / "install.sh", DEPLOY / "update.sh", DEPLOY / "caddy" / "site.sh"):
            result = _run([shellcheck, "-S", "error", script])
            assert result.returncode == 0, (script, result.stdout, result.stderr)


def test_systemd_units_topology_and_hardening():
    api = (DEPLOY / "systemd" / "vanilla-dream-radio-api.service").read_text()
    assert "app.platform_main:app" in api
    assert "--port 8100" in api
    assert "EnvironmentFile=/etc/vanilla-dream-radio/env" in api
    assert "User=vdradio" in api
    assert "ProtectSystem=strict" in api and "PrivateTmp=yes" in api
    api_writable = next(
        line for line in api.splitlines() if line.startswith("ReadWritePaths=")
    )
    assert "/opt/vanilla-dream-radio" not in api_writable
    assert "/srv/vanilla-dream-radio/stations" in api_writable

    station = (DEPLOY / "systemd" / "vanilla-dream-radio-station@.service").read_text()
    assert "User=vdradio-%i" in station and "Group=vdradio-%i" in station
    assert "SupplementaryGroups" not in station
    assert "UMask=0007" in station
    assert "EnvironmentFile=/etc/vanilla-dream-radio/stations/%i/env" in station
    assert "--port ${VD_STATION_PORT}" in station
    assert "NoNewPrivileges=yes" in station
    assert "ProtectSystem=strict" in station and "ProtectHome=yes" in station
    station_writable = next(
        line for line in station.splitlines() if line.startswith("ReadWritePaths=")
    ).split("=", 1)[1].split()
    assert station_writable == [
        "/srv/vanilla-dream-radio/stations/%i",
        "/etc/vanilla-dream-radio/stations/%i/encoder.liq",
        "/etc/vanilla-dream-radio/stations/%i/station.liq",
    ]
    assert "/etc/vanilla-dream-radio/stations/%i" not in station_writable
    assert "app.main:app" in station

    engine = (DEPLOY / "systemd" / "vanilla-dream-radio-liquidsoap@.service").read_text()
    assert "User=vdradio-%i" in engine and "Group=vdradio-%i" in engine
    assert "SupplementaryGroups" not in engine
    assert "UMask=0007" in engine
    assert "EnvironmentFile=/etc/vanilla-dream-radio/stations/%i/env" in engine
    assert "/etc/vanilla-dream-radio/stations/%i/liquidsoap.liq" in engine
    assert "NoNewPrivileges=yes" in engine and "ProtectSystem=strict" in engine
    assert "ReadWritePaths=/srv/vanilla-dream-radio/stations/%i" in engine

    icecast = (DEPLOY / "systemd" / "vanilla-dream-radio-icecast.service").read_text()
    assert "icecast2 -c /etc/vanilla-dream-radio/icecast.xml" in icecast
    assert "NoNewPrivileges=yes" in icecast

    backup = (DEPLOY / "systemd" / "vanilla-dream-radio-backup.service").read_text()
    assert "UMask=0077" in backup and "backup_v2.py" in backup and "ProtectSystem=strict" in backup
    exec_line = next(line for line in backup.splitlines() if line.startswith("ExecStart="))
    assert "backup_v2.py" in exec_line and "music" not in exec_line
    argv = exec_line.split()
    assert "tar" not in argv and not any("tar." in item for item in argv)
    backup_rw = next(
        line for line in backup.splitlines() if line.startswith("ReadWritePaths=")
    )
    assert "/var/backups/vanilla-dream-radio" in backup_rw
    assert "/srv/vanilla-dream-radio/stations" in backup_rw
    assert "-/var/lib/vanilla-dream-radio/platform.db-wal" in backup_rw
    assert "-/var/lib/vanilla-dream-radio/platform.db-shm" in backup_rw
    assert "/var/lib/vanilla-dream-radio " not in backup_rw
    assert "/etc" not in backup_rw and "/opt" not in backup_rw


def test_sudoers_only_allows_narrow_helper():
    text = (DEPLOY / "sudoers" / "vanilla-dream-radio").read_text()
    active = [line for line in text.splitlines() if line.strip() and not line.startswith("#")]
    assert active == [
        "Defaults:vdradio !requiretty",
        "vdradio ALL=(root) NOPASSWD: /usr/local/sbin/vd-stationctl",
    ]
    assert "/usr/bin/systemctl" not in text
    assert "ALL=(ALL)" not in text and "NOPASSWD: ALL" not in text


def test_stationctl_validates_inputs_and_only_builds_fixed_units(tmp_path):
    bash = _bash()
    if bash is None:
        pytest.skip("bash is not available")
    log = tmp_path / "systemctl.log"
    fake = tmp_path / "fake-systemctl"
    fake.write_text(
        "#!/usr/bin/env bash\n"
        f"printf '%s\\n' \"$*\" >> {_posix(log)!r}\n"
        "case \"$1\" in is-active) echo active; exit 0;; esac\n"
        "exit 0\n",
        encoding="utf-8",
    )
    os.chmod(fake, 0o755)
    env = {
        **os.environ,
        "VDR_PREFIX": str(tmp_path),
        "VDR_SYSTEMCTL": str(fake),
    }
    # Explicit station/engine form.
    result = _run([bash, STATIONCTL, "start", "engine", "st_0123456789ab"], env=env)
    assert result.returncode == 0, result.stderr
    result = _run([bash, STATIONCTL, "restart", "station", "st_0123456789ab"], env=env)
    assert result.returncode == 0, result.stderr
    result = _run([bash, STATIONCTL, "status", "engine", "st_0123456789ab"], env=env)
    assert result.returncode == 0 and result.stdout.strip() == "active"
    lines = log.read_text().splitlines()
    assert "start vanilla-dream-radio-liquidsoap@st_0123456789ab.service" in lines
    assert "restart vanilla-dream-radio-station@st_0123456789ab.service" in lines
    assert "is-active vanilla-dream-radio-liquidsoap@st_0123456789ab.service" in lines

    before = len(lines)
    for bad in (
        ["shell", "st_0123456789ab"],
        ["start", "engine", "../../etc/passwd"],
        ["start", "other", "st_0123456789ab"],
        ["start", "engine", "st_ABCDEF"],
        ["start", "engine", "st_"],
        ["start", "engine", "st_0123456789ab", "extra"],
        ["provision", "st_0123456789ab", "Bad Slug", "8201", "x"],
        ["provision", "st_0123456789ab", "ok", "80", "x"],
        ["deprovision", "st_bad!"],
    ):
        result = _run([bash, STATIONCTL, *bad], env=env)
        assert result.returncode != 0, bad
    assert len(log.read_text().splitlines()) == before
    text = STATIONCTL.read_text()
    assert "STATION_ID_RE='^st_[a-f0-9]+$'" in text
    assert "eval " not in text
    assert "vanilla-dream-radio-station@%s.service" in text
    assert "vanilla-dream-radio-liquidsoap@%s.service" in text


def test_stationctl_platform_contract_two_arg_lifecycle(tmp_path):
    bash = _bash()
    if bash is None:
        pytest.skip("bash is not available")
    log = tmp_path / "systemctl.log"
    fake = tmp_path / "fake-systemctl"
    fake.write_text("#!/usr/bin/env bash\n" f"printf '%s\\n' \"$*\" >> {_posix(log)!r}\n" "exit 0\n", encoding="utf-8")
    os.chmod(fake, 0o755)
    # Pre-provision a station env (no platform station.json needed for stop).
    etc = tmp_path / "etc" / "vanilla-dream-radio"
    env_file = etc / "env"
    etc.mkdir(parents=True)
    state = tmp_path / "var" / "lib" / "vanilla-dream-radio"
    state.mkdir(parents=True)
    secret = state / "platform.secret"
    secret.write_bytes(TEST_PLATFORM_SECRET)
    os.chmod(secret, 0o600)
    env_file.write_text(
        "VD_PUBLIC_BASE_URL=https://vanilla-dream.cc.cd\n"
        "VD_PLATFORM_DB=" + str(state / "platform.db") + "\n"
        "VD_INTERNAL_TOKEN=platform-token\n"
        "VD_ICECAST_ADMIN_PASSWORD=admin-secret\n",
        encoding="utf-8",
    )
    station_root = tmp_path / "srv" / "vanilla-dream-radio" / "stations"
    station_root.mkdir(parents=True)
    station_id = "st_0123456789ab"
    station_dir = station_root / station_id
    station_dir.mkdir(parents=True)
    (station_dir / "station.json").write_text(
        json.dumps({
            "id": station_id,
            "slug": "vanilla-dream",
            "name": "Test",
            "description": "Desc",
            "genre": "Rock",
            "port": 8201,
        }),
        encoding="utf-8",
    )
    env = {
        **os.environ,
        "VDR_PREFIX": str(tmp_path),
        "VDR_SYSTEMCTL": str(fake),
        "VDR_PYTHON": sys.executable,
        "VDR_RELEASE_DIR": str(ROOT),
    }
    # start auto-provisions and starts the station backend + engine
    result = _run([bash, STATIONCTL, "start", station_id], env=env)
    assert result.returncode == 0, result.stderr
    lines = log.read_text().splitlines()
    assert f"start vanilla-dream-radio-station@{station_id}.service" in lines
    assert f"start vanilla-dream-radio-liquidsoap@{station_id}.service" in lines
    station_env_path = etc / "stations" / station_id / "env"
    assert station_env_path.is_file()
    # Provision/start lifecycle uses per-station token, never shared gateway or
    # Icecast admin credentials.
    provisioned_env = radio_env_load = _load_module("radio_env_stationctl", DEPLOY / "radio_env.py").load(str(station_env_path))
    expected_station_token = hmac.new(
        TEST_PLATFORM_SECRET, station_id.encode("utf-8"), hashlib.sha256
    ).hexdigest()
    assert provisioned_env["VD_PLATFORM_INTERNAL_TOKEN"] == expected_station_token
    assert provisioned_env["VD_PLATFORM_INTERNAL_TOKEN"] != "platform-token"
    assert "VD_ICECAST_ADMIN_PASSWORD" not in provisioned_env
    # Explicit `start station` / platform start_backend never starts engine and
    # does not mark a new/stopped station as playing.
    log.write_text("", encoding="utf-8")
    result = _run([bash, STATIONCTL, "start", "station", station_id], env=env)
    assert result.returncode == 0, result.stderr
    lines = [line for line in log.read_text().splitlines() if line]
    assert lines == [f"start vanilla-dream-radio-station@{station_id}.service"]
    assert not any("liquidsoap" in line for line in lines)
    # provision creates config/user only; it never starts station or engine.
    log.write_text("", encoding="utf-8")
    result = _run([bash, STATIONCTL, "provision", station_id, "vanilla-dream", "8201", "Test"], env=env)
    assert result.returncode == 0, result.stderr
    provision_lines = [line for line in log.read_text().splitlines() if line]
    assert not any("start " in line for line in provision_lines)
    assert not any("liquidsoap" in line for line in provision_lines)
    # stop (not deleting) stops only the engine and leaves backend active
    log.write_text("", encoding="utf-8")
    result = _run([bash, STATIONCTL, "stop", station_id], env=env)
    assert result.returncode == 0, result.stderr
    text = log.read_text()
    assert "disable --now" in text
    assert f"disable --now vanilla-dream-radio-liquidsoap@{station_id}.service" in text
    assert "stop vanilla-dream-radio-station@" not in text
    # deleting flag makes stop deprovision/deprovision the isolated station data
    state = tmp_path / "var" / "lib" / "vanilla-dream-radio"
    state.mkdir(parents=True, exist_ok=True)
    platform_db = state / "platform.db"
    conn = sqlite3.connect(platform_db)
    conn.execute("CREATE TABLE stations(id TEXT PRIMARY KEY, deleting INTEGER NOT NULL DEFAULT 0)")
    conn.execute("INSERT INTO stations VALUES(?, 1)", (station_id,))
    conn.commit()
    conn.close()
    log.write_text("", encoding="utf-8")
    result = _run([bash, STATIONCTL, "stop", station_id], env=env)
    assert result.returncode == 0, result.stderr
    assert not (station_root / station_id).exists()
    assert not (etc / "stations" / station_id).exists()


def test_stationctl_fix_ownership_repairs_restore_tree_without_following_symlinks(tmp_path):
    bash = _bash()
    if bash is None:
        pytest.skip("bash is not available")
    station_id = "st_0123456789ab"
    station_root = tmp_path / "srv" / "vanilla-dream-radio" / "stations"
    station_dir = station_root / station_id
    (station_dir / "music" / "nested").mkdir(parents=True)
    (station_dir / "covers").mkdir()
    (station_dir / "runtime").mkdir()
    (station_dir / "station.json").write_text('{"id": "%s"}\n' % station_id, encoding="utf-8")
    db_file = station_dir / "app.db"
    db_file.write_bytes(b"sqlite-placeholder")
    track = station_dir / "music" / "nested" / "track.mp3"
    track.write_bytes(b"audio")
    os.chmod(station_dir, 0o755)
    os.chmod(station_dir / "music", 0o755)
    os.chmod(station_dir / "music" / "nested", 0o700)
    os.chmod(db_file, 0o600)
    os.chmod(track, 0o600)
    os.chmod(station_dir / "station.json", 0o640)
    outside = tmp_path / "outside-secret.txt"
    outside.write_text("outside", encoding="utf-8")
    os.chmod(outside, 0o644)
    link = station_dir / "music" / "link.mp3"
    link.symlink_to(outside)
    etc_env = tmp_path / "etc" / "vanilla-dream-radio" / "stations" / station_id / "env"
    etc_env.parent.mkdir(parents=True)
    etc_env.write_text("VD_STATION_ID=%s\n" % station_id, encoding="utf-8")
    os.chmod(etc_env, 0o640)

    fake = tmp_path / "fake-systemctl"
    fake.write_text("#!/usr/bin/env bash\nexit 0\n", encoding="utf-8")
    os.chmod(fake, 0o755)
    env = {
        **os.environ,
        "VDR_PREFIX": str(tmp_path),
        "VDR_RELEASE_DIR": str(ROOT),
        "VDR_SYSTEMCTL": str(fake),
        "VDR_PYTHON": sys.executable,
    }
    result = _run([bash, STATIONCTL, "fix-ownership", station_id], env=env)
    assert result.returncode == 0, result.stderr
    assert "ownership fixed" in result.stdout
    expected_gid = _expected_vdradio_gid()
    for directory in (
        station_dir,
        station_dir / "music",
        station_dir / "music" / "nested",
        station_dir / "covers",
        station_dir / "runtime",
    ):
        assert stat.S_IMODE(directory.stat().st_mode) == 0o2770, directory
        assert directory.stat().st_uid == os.getuid()
        assert directory.stat().st_gid == expected_gid
        assert (directory.stat().st_mode & 0o007) == 0
    for path in (db_file, track, station_dir / "station.json"):
        mode = stat.S_IMODE(path.stat().st_mode)
        assert mode == 0o660, (path, oct(mode))
        assert path.stat().st_uid == os.getuid()
        assert path.stat().st_gid == expected_gid
        assert (mode & 0o007) == 0
    assert link.is_symlink()
    assert stat.S_IMODE(outside.stat().st_mode) == 0o644
    assert outside.read_text() == "outside"
    assert stat.S_IMODE(etc_env.stat().st_mode) == 0o640
    assert etc_env.read_text() == f"VD_STATION_ID={station_id}\n"
    assert stat.S_IMODE((tmp_path / "srv" / "vanilla-dream-radio").stat().st_mode) == 0o755
    assert stat.S_IMODE(station_root.stat().st_mode) == 0o755
    # Validation remains narrow.
    for bad in ("fix-ownership", "fix-ownership ../etc", "fix-ownership st_ABCDEF", "fix-ownership st_0123456789ab extra"):
        args = [bash, STATIONCTL, *bad.split()]
        result = _run(args, env=env)
        assert result.returncode != 0, bad


def test_platform_env_preserves_legacy_settings_and_adds_platform_defaults(tmp_path):
    etc = tmp_path / "etc" / "vanilla-dream-radio"
    etc.mkdir(parents=True)
    env_file = etc / "env"
    original_lines = [
        "# preserved comment",
        "VD_DNS_DOMAIN=vanilla-dream.cc.cd",
        "VD_DNS_PROVIDERS='[{\"name\":\"Example DNS\", \"servers\":[]}]'",
        "VD_PUBLIC_BASE_URL=https://vanilla-dream.cc.cd",
        "VD_INTERNAL_TOKEN=legacy-shared-token",
        "VD_PUBLIC_ORIGINS=https://vanilla-dream.cc.cd,https://vanilladream.duckdns.org",
    ]
    env_file.write_text("\n".join(original_lines) + "\n", encoding="utf-8")
    result = _run([sys.executable, PLATFORM_ENV, env_file])
    assert result.returncode == 0, result.stderr
    text = env_file.read_text()
    assert "# preserved comment" in text
    assert "VD_DNS_DOMAIN=vanilla-dream.cc.cd" in text
    assert "VD_DNS_PROVIDERS='[{\"name\":\"Example DNS\", \"servers\":[]}]'" in text
    fields = _load_module("radio_env_check", DEPLOY / "radio_env.py").load(str(env_file))
    assert fields["VD_PLATFORM_INTERNAL_TOKEN"] == "legacy-shared-token"
    assert fields["VD_PLATFORM_DATA_DIR"] == "/srv/vanilla-dream-radio/stations"
    assert fields["VD_PLATFORM_DB"] == "/var/lib/vanilla-dream-radio/platform.db"
    assert "vd-stationctl" in fields["VD_PLATFORM_RUNTIME_COMMAND"]
    assert "sudo" not in fields["VD_PLATFORM_RUNTIME_COMMAND"]
    assert fields["VD_PLATFORM_PROVISION_SOCKET"] == "/run/vanilla-dream-radio/provision.sock"
    assert fields["VD_ICECAST_ADMIN_PASSWORD"]
    first = env_file.read_text()
    result = _run([sys.executable, PLATFORM_ENV, env_file])
    assert result.returncode == 0, result.stderr
    assert env_file.read_text() == first


def test_caddy_template_has_platform_routes_and_no_legacy_root_proxy(tmp_path):
    template = SITE_TEMPLATE.read_text()
    assert "__HTTPS_HOSTS__ {" in template and "__HTTP_HOSTS__ {" in template
    assert "@api_internal path /api/internal/* /internal/*" in template
    assert "respond @api_internal 404" in template
    assert "reverse_proxy @api 127.0.0.1:8100" in template
    assert "@station_stream path_regexp station_stream" in template
    assert "radio\\.(mp3|m3u|pls)$" in template
    assert "reverse_proxy @station_stream 127.0.0.1:8100" in template
    assert "respond @legacy_audio 404" in template
    assert "try_files {path} /index.html" in template
    assert "handle /radio.mp3" not in template
    assert "reverse_proxy 127.0.0.1:8101" not in template
    # Ordering inside route blocks: internal block, API, canonical stream,
    # legacy audio 404, then SPA file serving.
    https_section = template.split("__HTTPS_HOSTS__ {", 1)[1].split("__HTTP_HOSTS__", 1)[0]
    assert (
        https_section.index("respond @api_internal 404")
        < https_section.index("reverse_proxy @api 127.0.0.1:8100")
        < https_section.index("reverse_proxy @station_stream")
        < https_section.index("respond @legacy_audio 404")
        < https_section.index("try_files {path} /index.html")
    )
    # Render with both origins using the real release helper.
    bash = _bash()
    if bash is None:
        pytest.skip("bash is not available")
    env_file = tmp_path / "env"
    env_file.write_text(
        "VD_PUBLIC_BASE_URL=https://vanilla-dream.cc.cd\n"
        "VD_PUBLIC_ORIGINS=https://vanilla-dream.cc.cd,https://vanilladream.duckdns.org\n",
        encoding="utf-8",
    )
    program = """
set -Eeuo pipefail
. "$1/deploy/caddy/site.sh"
radio_render_site "$1" "$2"
"""
    result = _run(
        [bash, "-s", "--", ROOT, env_file],
        input=program,
        env={**os.environ, "APP_DIR": str(ROOT), "RELEASE_VENV": sys.prefix},
    )
    assert result.returncode == 0, result.stderr
    rendered = result.stdout
    assert "vanilla-dream.cc.cd, vanilladream.duckdns.org {" in rendered
    assert "http://vanilla-dream.cc.cd, http://vanilladream.duckdns.org {" in rendered
    assert "__" not in rendered


def test_deploy_scripts_wire_gateway_station_templates_and_zero_station_health():
    install = (DEPLOY / "install.sh").read_text()
    update = (DEPLOY / "update.sh").read_text()
    for text in (install, update):
        assert "vanilla-dream-radio-station@.service" in text
        assert "vanilla-dream-radio-liquidsoap@.service" in text
        assert "/usr/local/sbin/vd-stationctl" in text
        assert "deploy/stationctl.sh" in text
        assert 'install -d -o root -g root -m 0755 /srv/vanilla-dream-radio "$STATION_ROOT"' in text
        assert "migrate_v2.py" in text
        assert "platform_env.py" in text
        assert "icecast_config.py" in text
        assert "icecast.xml.template" in text
        assert "/api/public/stations" in text
        assert "/api/public/now-playing" not in text or "rollback" in text
        assert "radio_apply_site /etc/caddy" in text
    assert "app.platform_main:app" in (DEPLOY / "systemd" / "vanilla-dream-radio-api.service").read_text()
    # Fresh zero-station health probes the public stations list.
    assert "http://127.0.0.1:8100/api/public/stations" in install
    assert "api_gateway_healthy" in update
    # Update performs migration before API start and no whole-music backup.
    assert update.index("migrate_v2.py") < update.index('log "Starting API"')
    assert "rsync" not in update.split("log \"Backup before migration\"", 1)[1].split("log \"Preparing release virtualenv\"", 1)[0]
    assert "tar" not in update.split("log \"Backup before migration\"", 1)[1].split("log \"Preparing release virtualenv\"", 1)[0]
    # Active station services restart; stopped ones are not started.
    assert 'station_was_active' in update and 'systemctl restart "vanilla-dream-radio-station@$sid.service"' in update
    assert 'engine_was_active' in update
    assert "systemctl restart vanilla-dream-radio-icecast" not in install
    assert "systemctl restart vanilla-dream-radio-icecast" not in update
    assert "Adminbot" in install and "Adminbot" in update


# ---------------------------------------------------------------------------
# Icecast / station config generation
# ---------------------------------------------------------------------------


def test_station_public_origin_uses_persisted_primary_over_env_seed(tmp_path):
    env_file = _make_platform_env(tmp_path, public_base="https://vanilladream.duckdns.org")
    etc = env_file.parent
    station_root = tmp_path / "srv" / "vanilla-dream-radio" / "stations"
    station_root.mkdir(parents=True)
    db_path = tmp_path / "var" / "lib" / "vanilla-dream-radio" / "platform.db"
    conn = sqlite3.connect(db_path)
    conn.execute(
        "CREATE TABLE platform_settings (key TEXT PRIMARY KEY, value TEXT NOT NULL, updated_at TEXT NOT NULL)"
    )
    conn.execute(
        "INSERT INTO platform_settings VALUES ('public_primary_url', 'https://vanilla-dream.cc.cd', '2026-01-01')"
    )
    conn.commit()
    conn.close()
    args = [
        sys.executable,
        STATION_PROVISION,
        "ensure",
        "--id",
        "st_000000000003",
        "--slug",
        "primary-check",
        "--port",
        "8204",
        "--name",
        "Primary Check",
        "--etc-dir",
        etc,
        "--station-root",
        station_root,
        "--env-file",
        env_file,
        "--liquidsoap-source",
        ROOT / "radio" / "liquidsoap.liq",
        "--template",
        DEPLOY / "icecast.xml.template",
        "--no-create-user",
        "--no-systemctl",
    ]
    result = _run(args)
    assert result.returncode == 0, result.stderr
    radio_env = _load_module("radio_env_primary", DEPLOY / "radio_env.py")
    station_etc = etc / "stations" / "st_000000000003"
    assert radio_env.load(str(station_etc / "env"))["VD_PUBLIC_BASE_URL"] == "https://vanilla-dream.cc.cd"
    assert 'radio_public_url = "https://vanilla-dream.cc.cd/primary-check/"' in (
        station_etc / "liquidsoap.env.liq"
    ).read_text()
    # An explicit owner choice inside the allowlist wins on refresh too.
    conn = sqlite3.connect(db_path)
    conn.execute(
        "UPDATE platform_settings SET value = 'https://vanilladream.duckdns.org' "
        "WHERE key = 'public_primary_url'"
    )
    conn.commit()
    conn.close()
    refresh = _run(
        [
            sys.executable,
            STATION_PROVISION,
            "refresh",
            "--id",
            "st_000000000003",
            "--etc-dir",
            etc,
            "--station-root",
            station_root,
            "--env-file",
            env_file,
            "--liquidsoap-source",
            ROOT / "radio" / "liquidsoap.liq",
            "--template",
            DEPLOY / "icecast.xml.template",
            "--no-create-user",
            "--no-systemctl",
        ]
    )
    assert refresh.returncode == 0, refresh.stderr
    assert radio_env.load(str(station_etc / "env"))["VD_PUBLIC_BASE_URL"] == "https://vanilladream.duckdns.org"
    assert 'radio_public_url = "https://vanilladream.duckdns.org/primary-check/"' in (
        station_etc / "liquidsoap.env.liq"
    ).read_text()
    # Invalid persisted primary falls back within allowlist, never to a domain
    # outside VD_PUBLIC_ORIGINS and never to the legacy env seed when it is not
    # allowed.
    module = _load_module("station_provision_primary_unit", STATION_PROVISION)
    assert (
        module.resolve_public_origin(
            {
                "VD_PUBLIC_BASE_URL": "https://seed.invalid",
                "VD_PUBLIC_ORIGINS": "https://first.example,https://second.example",
                "VD_PLATFORM_DB": str(tmp_path / "missing-platform.db"),
            }
        )
        == "https://first.example"
    )
    assert (
        module.resolve_public_origin(
            {
                "VD_PUBLIC_BASE_URL": "https://seed.example",
                "VD_PUBLIC_ORIGINS": "https://first.example,https://second.example",
                "VD_PLATFORM_DB": str(tmp_path / "missing-platform.db"),
            }
        )
        == "https://first.example"
    )


def test_icecast_and_station_generation_isolated_unique_credentials(tmp_path):
    env_file = _make_platform_env(tmp_path)
    etc = env_file.parent
    station_root = tmp_path / "srv" / "vanilla-dream-radio" / "stations"
    station_root.mkdir(parents=True)
    results = []
    for index, slug in enumerate(("station-a", "station-b"), start=1):
        station_id = f"st_00000000000{index}"
        result = _run(
            [
                sys.executable,
                STATION_PROVISION,
                "ensure",
                "--id",
                station_id,
                "--slug",
                slug,
                "--port",
                str(8200 + index),
                "--name",
                f"Station {index}",
                "--description",
                "Test station",
                "--genre",
                "Rock",
                "--bitrate",
                "192",
                "--etc-dir",
                etc,
                "--station-root",
                station_root,
                "--env-file",
                env_file,
                "--liquidsoap-source",
                ROOT / "radio" / "liquidsoap.liq",
                "--template",
                DEPLOY / "icecast.xml.template",
                "--no-create-user",
                "--no-systemctl",
            ]
        )
        assert result.returncode == 0, result.stderr
        results.append((station_id, slug))
    radio_env = _load_module("radio_env_test", DEPLOY / "radio_env.py")
    env_a = radio_env.load(str(etc / "stations" / "st_000000000001" / "env"))
    env_b = radio_env.load(str(etc / "stations" / "st_000000000002" / "env"))
    assert env_a["VD_STATION_ID"] == "st_000000000001"
    assert env_a["VD_STATION_DIR"] == str(station_root / "st_000000000001")
    assert env_a["VD_PLATFORM_MODE"] == "1"
    assert env_a["VD_PLATFORM_BASE_URL"] == "http://127.0.0.1:8100"
    expected_a = hmac.new(
        TEST_PLATFORM_SECRET, b"st_000000000001", hashlib.sha256
    ).hexdigest()
    expected_b = hmac.new(
        TEST_PLATFORM_SECRET, b"st_000000000002", hashlib.sha256
    ).hexdigest()
    assert env_a["VD_PLATFORM_INTERNAL_TOKEN"] == expected_a
    assert env_b["VD_PLATFORM_INTERNAL_TOKEN"] == expected_b
    assert env_a["VD_PLATFORM_INTERNAL_TOKEN"] != env_b["VD_PLATFORM_INTERNAL_TOKEN"]
    assert "migrated-platform-token" not in env_a.values()
    assert "VD_ICECAST_ADMIN_PASSWORD" not in env_a
    assert "VD_ICECAST_ADMIN_USER" not in env_a
    assert "test-icecast-admin-secret" not in env_a.values()
    assert env_a["VD_ICECAST_MOUNT"] == "/s-st_000000000001.mp3"
    assert env_a["VD_PLATFORM_QRNG_URL"].endswith("/api/internal/platform/qrng/bytes")
    assert env_a["VD_API_UNIT"] == "vanilla-dream-radio-station@st_000000000001.service"
    assert env_a["VD_ENGINE_UNIT"] == "vanilla-dream-radio-liquidsoap@st_000000000001.service"
    # Icecast 2.4.4 enforces mount-specific source credentials; each station
    # has its own username/password, never the shared "source" identity or the
    # operator global source-password.
    assert env_a["VD_ICECAST_SOURCE_PASSWORD"] != env_b["VD_ICECAST_SOURCE_PASSWORD"]
    assert env_a["VD_ICECAST_SOURCE_USER"] != env_b["VD_ICECAST_SOURCE_USER"]
    assert env_a["VD_ICECAST_SOURCE_USER"] != "source"
    assert env_b["VD_ICECAST_SOURCE_USER"] != "source"
    assert env_a["VD_ICECAST_SOURCE_USER"] == "vd-st_000000000001"
    assert env_b["VD_ICECAST_SOURCE_USER"] == "vd-st_000000000002"
    global_icecast_password = (etc / "icecast-source-password").read_text().strip()
    assert env_a["VD_ICECAST_SOURCE_PASSWORD"] != global_icecast_password
    assert env_b["VD_ICECAST_SOURCE_PASSWORD"] != global_icecast_password
    assert env_a["VD_INTERNAL_TOKEN"] != env_b["VD_INTERNAL_TOKEN"]

    station_etc = etc / "stations" / "st_000000000001"
    liq_text = (station_etc / "liquidsoap.liq").read_text()
    assert f'%include "{station_etc}/liquidsoap.env.liq"' in liq_text
    assert "user=radio_icecast_source_user," in liq_text
    assert "radio_mount" in liq_text and "radio_icecast_source_password" in liq_text
    assert (station_etc / "encoder.liq").read_text() == "encoder_bitrate = 192\n"
    station_data = station_root / "st_000000000001"
    expected_gid = _expected_vdradio_gid()
    for name in ("music", "covers", "covers/playlists", "runtime", "runtime/queue", "exports", "logs"):
        path = station_data / name
        assert path.is_dir() and stat.S_IMODE(path.stat().st_mode) == 0o2770, name
        assert path.stat().st_uid == os.getuid()
        assert path.stat().st_gid == expected_gid
        assert (path.stat().st_mode & 0o007) == 0
    assert stat.S_IMODE(station_data.stat().st_mode) == 0o2770
    assert stat.S_IMODE(station_etc.stat().st_mode) == 0o750
    assert (station_etc.stat().st_mode & 0o020) == 0
    assert stat.S_IMODE((station_etc / "env").stat().st_mode) == 0o640
    assert stat.S_IMODE((station_etc / "liquidsoap.env.liq").stat().st_mode) == 0o640
    assert stat.S_IMODE((station_etc / "liquidsoap.liq").stat().st_mode) == 0o640
    assert stat.S_IMODE((station_etc / "encoder.liq").stat().st_mode) == 0o660
    assert (station_etc / "env").stat().st_uid == os.getuid()
    station_json = station_data / "station.json"
    assert stat.S_IMODE(station_json.stat().st_mode) == 0o660
    assert station_json.stat().st_gid == expected_gid
    assert (station_root.parent.stat().st_mode & 0o777) == 0o755
    assert (station_root.stat().st_mode & 0o777) == 0o755
    station_json = json.loads((station_data / "station.json").read_text())
    assert station_json["id"] == "st_000000000001" and station_json["slug"] == "station-a"
    assert station_json["port"] == 8201
    assert not (station_data / "app.db").exists()
    assert "desired_state" not in env_a

    xml = (etc / "icecast.xml").read_text()
    assert "/s-st_000000000001.mp3" in xml and "/s-st_000000000002.mp3" in xml
    assert env_a["VD_ICECAST_SOURCE_PASSWORD"] in xml
    assert env_b["VD_ICECAST_SOURCE_PASSWORD"] in xml
    assert env_a["VD_ICECAST_SOURCE_USER"] in xml
    assert env_b["VD_ICECAST_SOURCE_USER"] in xml
    assert global_icecast_password not in env_a.values()
    assert global_icecast_password not in env_b.values()
    assert global_icecast_password not in (station_etc / "liquidsoap.env.liq").read_text()
    assert "<mount-name>/radio.mp3</mount-name>" not in xml
    assert "__" not in xml
    import xml.etree.ElementTree as ET

    root = ET.fromstring(xml)
    mounts = {node.text: node for node in root.findall(".//mount-name")}
    assert set(mounts) == {"/s-st_000000000001.mp3", "/s-st_000000000002.mp3"}
    assert root.find(".//sources").text.strip() == "64"
    # Credentials are preserved idempotently on refresh and a changed metadata
    # file does not touch Icecast config unexpectedly.
    before = xml
    result = _run(
        [
            sys.executable,
            STATION_PROVISION,
            "refresh",
            "--id",
            "st_000000000001",
            "--etc-dir",
            etc,
            "--station-root",
            station_root,
            "--env-file",
            env_file,
            "--liquidsoap-source",
            ROOT / "radio" / "liquidsoap.liq",
            "--template",
            DEPLOY / "icecast.xml.template",
            "--no-create-user",
            "--no-systemctl",
        ]
    )
    assert result.returncode == 0, result.stderr
    assert radio_env.load(str(station_etc / "env"))["VD_ICECAST_SOURCE_PASSWORD"] == env_a["VD_ICECAST_SOURCE_PASSWORD"]
    assert (etc / "icecast.xml").read_text() == before

    # Reject malformed/mismatched mount env and legacy template.
    bad_env = etc / "stations" / "st_000000000001" / "env"
    original = bad_env.read_text()
    bad_env.write_text(original.replace("VD_ICECAST_MOUNT=/s-st_000000000001.mp3", "VD_ICECAST_MOUNT=/s-st_other.mp3"))
    result = _run(
        [
            sys.executable,
            ICECAST_CONFIG,
            "render",
            "--template",
            DEPLOY / "icecast.xml.template",
            "--env-file",
            env_file,
            "--stations-dir",
            etc / "stations",
            "--etc-dir",
            etc,
            "--output",
            etc / "icecast.xml",
        ]
    )
    assert result.returncode != 0
    bad_env.write_text(original)
    legacy_template = tmp_path / "legacy.xml"
    legacy_template.write_text(
        "<icecast><mount type=\"normal\"><mount-name>/radio.mp3</mount-name></mount>__STATION_MOUNTS__</icecast>"
    )
    result = _run(
        [
            sys.executable,
            ICECAST_CONFIG,
            "render",
            "--template",
            legacy_template,
            "--env-file",
            env_file,
            "--stations-dir",
            etc / "stations",
            "--etc-dir",
            etc,
            "--output",
            tmp_path / "out.xml",
        ]
    )
    assert result.returncode != 0


# ---------------------------------------------------------------------------
# Migration 1.5.1 -> 2.0.0
# ---------------------------------------------------------------------------


def test_platform_schema_snapshot_includes_platform_schema_and_extension_tables():
    snapshot = (DEPLOY / "platform_schema.sql").read_text(encoding="utf-8")
    platform_text = (ROOT / "backend" / "app" / "platform" / "db.py").read_text(encoding="utf-8")
    start = platform_text.index('SCHEMA = """') + len('SCHEMA = """')
    end = platform_text.index('"""', start)
    platform_schema = platform_text[start:end]
    # Every table/column from the authoritative platform schema must be present
    # in the deployment snapshot used by migration/init-fresh.
    for match in re.finditer(r"CREATE TABLE IF NOT EXISTS (\w+) \((.*?)\n\);", platform_schema, re.S):
        table = match.group(1)
        columns = re.findall(r"^\s*(\w+)\s+(?:TEXT|INTEGER|REAL)", match.group(2), re.M)
        assert f"CREATE TABLE IF NOT EXISTS {table} (" in snapshot, table
        block = snapshot.split(f"CREATE TABLE IF NOT EXISTS {table} (", 1)[1].split("\n);", 1)[0]
        for column in columns:
            assert re.search(rf"^\s*{re.escape(column)}\s+", block, re.M), (table, column)
    # PLATFORM amendment extension tables are mirrored by the snapshot.
    for name in ("slug_history", "station_anu_state"):
        assert f"CREATE TABLE IF NOT EXISTS {name} (" in snapshot
    assert "slug_history" in platform_schema and "station_anu_state" in platform_schema


def test_migration_preserves_data_owner_anu_quota_and_is_idempotent(tmp_path):
    legacy = _make_legacy_installation(tmp_path)
    root = tmp_path
    # Dry-run performs no writes or moves.
    result = _migrate(root, "--dry-run")
    assert result.returncode == 0, result.stderr
    dry = json.loads(result.stdout)
    assert dry["status"] == "dry-run" and dry["slug"] == "vanilla-dream"
    assert not (root / "var" / "lib" / "vanilla-dream-radio" / "platform.db").exists()
    assert legacy["db"].exists() and (legacy["music"] / "track-1.mp3").exists()

    result = _migrate(root)
    assert result.returncode == 0, result.stderr
    summary = json.loads(result.stdout)
    station_id = summary["station_id"]
    assert re.fullmatch(r"st_[0-9a-f]{12}", station_id)
    assert summary["slug"] == "vanilla-dream" and summary["port"] == 8201
    assert summary["desired_state"] == "playing"
    assert summary["owner_username"] == "Henry-Case-dev"
    assert "anu-secret-key" not in result.stdout

    state = root / "var" / "lib" / "vanilla-dream-radio"
    platform_db = state / "platform.db"
    data_dir = root / "srv" / "vanilla-dream-radio" / "stations" / station_id
    assert summary["data_dir"] == str(data_dir)
    assert platform_db.is_file() and stat.S_IMODE(platform_db.stat().st_mode) == 0o600
    conn = sqlite3.connect(platform_db)
    conn.row_factory = sqlite3.Row
    try:
        account = conn.execute("SELECT * FROM accounts WHERE username = ?", ("Henry-Case-dev",)).fetchone()
        assert account is not None
        assert account["username_lower"] == "henry-case-dev"
        assert account["role"] == "owner" and int(account["can_create"]) == 1
        assert account["password_hash"] == legacy["password_hash"]
        assert account["salt"] == legacy["salt"]
        assert conn.execute("SELECT COUNT(*) FROM sessions").fetchone()[0] == 0
        station = conn.execute("SELECT * FROM stations WHERE id = ?", (station_id,)).fetchone()
        assert station is not None
        assert station["slug"] == "vanilla-dream"
        assert station["name"] == "Vanilla Dream"
        assert station["description"] == "Existing station"
        assert station["genre"] == "Eclectic"
        assert int(station["port"]) == 8201
        assert station["desired_state"] == "playing"
        assert station["icon"] in {"Orbit", "Radio"} and station["color"] == "#B9A5E8"
        assert conn.execute(
            "SELECT COUNT(*) FROM station_admins WHERE account_id = ? AND station_id = ?",
            (account["id"], station_id),
        ).fetchone()[0] == 1
        settings = dict(conn.execute("SELECT key, value FROM platform_settings").fetchall())
        assert settings["default_bitrate"] == "192"
        assert settings["default_schedule_timezone"] == "Europe/Moscow"
        assert settings["default_transition"] == "after_track"
        policy = json.loads(settings["backup_policy"])
        assert policy["auto_backups"] is False
        assert settings["anu_global_key_encrypted"].startswith("v1:")
        assert legacy["key"] not in settings["anu_global_key_encrypted"]
        assert settings["anu_global_key_digest"] == hashlib.sha256(legacy["key"].encode()).hexdigest()
        # Verify platform crypto compatibility.
        crypto = _load_module("platform_crypto_test", ROOT / "backend" / "app" / "platform" / "crypto.py")
        secret = crypto.load_or_create_secret(platform_db)
        assert crypto.decrypt_secret(secret, settings["anu_global_key_encrypted"]) == legacy["key"]
        secret_file = state / "platform.secret"
        assert secret_file.is_file() and stat.S_IMODE(secret_file.stat().st_mode) == 0o600
        quota_digest = hashlib.sha256(legacy["key"].encode()).hexdigest()
        quota_row = conn.execute(
            "SELECT month, used FROM quota_ledger WHERE key_digest = ?", (quota_digest,)
        ).fetchone()
        assert quota_row is not None and quota_row["month"] == "2026-12" and int(quota_row["used"]) == 7
    finally:
        conn.close()

    # Old paths are moved, not duplicated; backups/manifest retain rollback info.
    assert not legacy["db"].exists()
    assert not legacy["music"].exists() and not legacy["covers"].exists()
    assert not legacy["exports"].exists()
    backup_dir = state.parent.parent / "backups" / "vanilla-dream-radio" / "pre-v2"
    backups = list(backup_dir.glob("app-*.db"))
    assert len(backups) == 1
    bak_conn = sqlite3.connect(backups[0])
    try:
        assert bak_conn.execute("SELECT COUNT(*) FROM tracks").fetchone()[0] == 1
        assert bak_conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    finally:
        bak_conn.close()

    assert (data_dir / "app.db").is_file()
    conn = sqlite3.connect(data_dir / "app.db")
    conn.row_factory = sqlite3.Row
    try:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 6
        assert conn.execute("SELECT COUNT(*) FROM tracks WHERE id='track-1'").fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM history").fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM queue_positions WHERE id='pos-1'").fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM schedule_rules WHERE id='sched-1'").fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM rotation_items WHERE id='item-1'").fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM playlist_tracks").fetchone()[0] == 1
        assert conn.execute("SELECT value FROM settings WHERE key='desired_state'").fetchone()[0] == "playing"
        assert conn.execute("SELECT value FROM settings WHERE key='bitrate'").fetchone()[0] == "192"
        assert conn.execute("SELECT COUNT(*) FROM sessions").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM admin").fetchone()[0] == 0
        export_row = conn.execute("SELECT archive_path FROM export_jobs WHERE id='export-1'").fetchone()
        assert export_row["archive_path"] == str(data_dir / "exports" / "job-1" / "archive.zip")
    finally:
        conn.close()
    assert (data_dir / "music" / "track-1.mp3").read_bytes() == b"audio-track-one"
    assert (data_dir / "music" / ".pending" / "pending-1.mp3").read_bytes() == b"pending-audio"
    assert (data_dir / "covers" / "track-1.jpg").read_bytes() == b"cover-image"
    assert (data_dir / "covers" / "playlists" / "library.jpg").read_bytes() == b"playlist-cover"
    assert (data_dir / "exports" / "job-1" / "archive.zip").is_file()
    assert (data_dir / "qrng-quota.json").is_file()
    assert stat.S_IMODE(data_dir.stat().st_mode) == 0o2770
    assert (data_dir / "music").stat().st_gid == _expected_vdradio_gid()
    assert stat.S_IMODE((data_dir / "app.db").stat().st_mode) == 0o660
    assert stat.S_IMODE((data_dir / "music" / "track-1.mp3").stat().st_mode) == 0o660

    # Station runtime env/config and Icecast mount.
    env_file = root / "etc" / "vanilla-dream-radio" / "env"
    radio_env = _load_module("radio_env_migrate", DEPLOY / "radio_env.py")
    station_env = radio_env.load(str(root / "etc" / "vanilla-dream-radio" / "stations" / station_id / "env"))
    assert station_env["VD_ICECAST_MOUNT"] == f"/s-{station_id}.mp3"
    assert station_env["VD_DB_PATH"] == str(data_dir / "app.db")
    assert station_env["VD_STATION_SLUG"] == "vanilla-dream"
    station_etc = root / "etc" / "vanilla-dream-radio" / "stations" / station_id
    assert f"%include \"{station_etc}/liquidsoap.env.liq\"" in (station_etc / "liquidsoap.liq").read_text()
    assert "encoder_bitrate = 192" in (station_etc / "encoder.liq").read_text()
    assert "station_name = \"Vanilla Dream\"" in (station_etc / "station.liq").read_text()
    station_json = json.loads((data_dir / "station.json").read_text())
    assert station_json["id"] == station_id and station_json["slug"] == "vanilla-dream"
    icecast = (root / "etc" / "vanilla-dream-radio" / "icecast.xml").read_text()
    assert f"<mount-name>/s-{station_id}.mp3</mount-name>" in icecast
    assert "<mount-name>/radio.mp3</mount-name>" not in icecast
    assert station_env["VD_ICECAST_SOURCE_PASSWORD"] in icecast
    # Global ANU key remains only encrypted in platform DB; station DB has no
    # legacy _qrng/_platform secret settings (and no raw key bytes after VACUUM).
    platform_conn = sqlite3.connect(platform_db)
    try:
        platform_tables = {
            row[0] for row in platform_conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
        }
    finally:
        platform_conn.close()
    assert {"slug_history", "station_anu_state"} <= platform_tables
    slug_rows = sqlite3.connect(platform_db).execute(
        "SELECT slug, station_id FROM slug_history"
    ).fetchall()
    assert (("vanilla-dream", station_id) in slug_rows)
    station_conn = sqlite3.connect(data_dir / "app.db")
    try:
        leaked_keys = station_conn.execute(
            "SELECT key, value FROM settings WHERE key LIKE '_qrng%' OR key LIKE '_platform%'"
        ).fetchall()
        assert leaked_keys == []
        values = [row[0] for row in station_conn.execute("SELECT value FROM settings").fetchall()]
        assert all(legacy["key"] not in str(value) for value in values)
    finally:
        station_conn.close()
    assert legacy["key"].encode() not in (data_dir / "app.db").read_bytes()
    assert legacy["key"] not in station_env.values()
    assert "VD_ICECAST_ADMIN_PASSWORD" not in station_env
    assert station_env["VD_PLATFORM_INTERNAL_TOKEN"] != "migrated-platform-token"

    manifest_path = Path(summary["manifest"])
    manifest = json.loads(manifest_path.read_text())
    assert manifest["status"] == "complete" and manifest["old_db_backup"] == str(backups[0])
    assert manifest["station_id"] == station_id

    # Idempotent rerun keeps IDs/credentials/rows and does not create a new
    # database backup.
    password_before = station_env["VD_ICECAST_SOURCE_PASSWORD"]
    result = _migrate(root)
    assert result.returncode == 0, result.stderr
    again = json.loads(result.stdout)
    assert again["status"] == "already-migrated"
    assert again["station_id"] == station_id
    assert radio_env.load(str(station_etc / "env"))["VD_ICECAST_SOURCE_PASSWORD"] == password_before
    assert len(list(backup_dir.glob("app-*.db"))) == 1
    conn = sqlite3.connect(platform_db)
    try:
        assert conn.execute("SELECT COUNT(*) FROM accounts").fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM stations").fetchone()[0] == 1
        assert conn.execute("SELECT password_hash, salt FROM accounts").fetchone() == (
            legacy["password_hash"],
            legacy["salt"],
        )
    finally:
        conn.close()


def test_migration_rerun_normalizes_station_db_modes_and_preserves_platform_state(tmp_path):
    legacy = _make_legacy_installation(tmp_path)
    result = _migrate(tmp_path)
    assert result.returncode == 0, result.stderr
    summary = json.loads(result.stdout)
    station_id = summary["station_id"]
    data_dir = Path(summary["data_dir"])
    state = tmp_path / "var" / "lib" / "vanilla-dream-radio"
    platform_db = state / "platform.db"
    platform_secret = state / "platform.secret"
    # Simulate the production defect: the station backend had tightened the
    # data dir/DB to 0750/0600 and sidecars predated the fix.
    (data_dir / "app.db-wal").write_bytes(b"")
    (data_dir / "app.db-shm").write_bytes(b"")
    for directory in (data_dir, data_dir / "music", data_dir / "covers"):
        os.chmod(directory, 0o750)
    for path in (
        data_dir / "app.db",
        data_dir / "app.db-wal",
        data_dir / "app.db-shm",
        data_dir / "station.json",
        data_dir / "music" / "track-1.mp3",
    ):
        os.chmod(path, 0o600)
    os.chmod(state, 0o750)
    os.chmod(platform_db, 0o600)
    os.chmod(platform_secret, 0o600)
    platform_db_before = platform_db.read_bytes()
    platform_secret_before = platform_secret.read_bytes()
    outside_backup = tmp_path / "var" / "backups" / "root-backup.db"
    outside_backup.parent.mkdir(parents=True, exist_ok=True)
    outside_backup.write_bytes(b"root-backup")
    os.chmod(outside_backup, 0o600)

    rerun = _migrate(tmp_path)
    assert rerun.returncode == 0, rerun.stderr
    again = json.loads(rerun.stdout)
    assert again["status"] == "already-migrated"
    assert again["station_id"] == station_id
    assert again["normalized_stations"] >= 1
    expected_gid = _expected_vdradio_gid()
    for directory in (
        data_dir,
        data_dir / "music",
        data_dir / "covers",
        data_dir / "runtime",
        data_dir / "exports",
        data_dir / "logs",
    ):
        assert stat.S_IMODE(directory.stat().st_mode) == 0o2770, directory
        assert directory.stat().st_gid == expected_gid
        assert (directory.stat().st_mode & 0o007) == 0
    for path in (
        data_dir / "app.db",
        data_dir / "app.db-wal",
        data_dir / "app.db-shm",
        data_dir / "station.json",
        data_dir / "music" / "track-1.mp3",
    ):
        mode = stat.S_IMODE(path.stat().st_mode)
        assert mode == 0o660, (path, oct(mode))
        assert path.stat().st_gid == expected_gid
        assert (mode & 0o007) == 0
    # Platform DB/secret and unrelated root backups keep their private modes
    # and contents; the normalizer only touches the station data tree.
    assert stat.S_IMODE(state.stat().st_mode) == 0o750
    assert stat.S_IMODE(platform_db.stat().st_mode) == 0o600
    assert stat.S_IMODE(platform_secret.stat().st_mode) == 0o600
    assert platform_db.read_bytes() == platform_db_before
    assert platform_secret.read_bytes() == platform_secret_before
    assert stat.S_IMODE(outside_backup.stat().st_mode) == 0o600
    assert outside_backup.read_bytes() == b"root-backup"


def test_normalize_existing_stations_repairs_only_valid_ready_trees(tmp_path):
    station_root = tmp_path / "srv" / "vanilla-dream-radio" / "stations"
    ready_id = "st_0123456789ab"
    not_ready_id = "st_ba9876543210"
    ready_dir = station_root / ready_id
    not_ready_dir = station_root / not_ready_id
    (ready_dir / "music" / "nested").mkdir(parents=True)
    (ready_dir / "covers").mkdir()
    (ready_dir / "station.json").write_text('{"id": "%s"}\n' % ready_id, encoding="utf-8")
    db_file = ready_dir / "app.db"
    db_file.write_bytes(b"sqlite-placeholder")
    wal = ready_dir / "app.db-wal"
    shm = ready_dir / "app.db-shm"
    wal.write_bytes(b"wal")
    shm.write_bytes(b"shm")
    track = ready_dir / "music" / "nested" / "track.mp3"
    track.write_bytes(b"audio")
    not_ready_dir.mkdir(parents=True)
    (not_ready_dir / "app.db").write_bytes(b"keep")
    foreign = station_root / "notes"
    foreign.mkdir()
    (foreign / "keep.txt").write_text("keep", encoding="utf-8")
    invalid = station_root / "st_XYZ"
    invalid.mkdir()
    (invalid / "keep.txt").write_text("keep", encoding="utf-8")
    outside = tmp_path / "outside-secret.txt"
    outside.write_text("outside", encoding="utf-8")
    os.chmod(outside, 0o644)
    link = ready_dir / "music" / "link.mp3"
    link.symlink_to(outside)
    for directory in (
        ready_dir,
        ready_dir / "music",
        ready_dir / "music" / "nested",
        ready_dir / "covers",
        not_ready_dir,
        foreign,
        invalid,
    ):
        os.chmod(directory, 0o750)
    for path in (
        db_file,
        wal,
        shm,
        track,
        ready_dir / "station.json",
        not_ready_dir / "app.db",
    ):
        os.chmod(path, 0o600)
    os.chmod(outside, 0o644)

    state = tmp_path / "var" / "lib" / "vanilla-dream-radio"
    state.mkdir(parents=True)
    os.chmod(state, 0o750)
    platform_db = state / "platform.db"
    platform_secret = state / "platform.secret"
    conn = sqlite3.connect(platform_db)
    try:
        conn.execute(
            "CREATE TABLE stations(id TEXT PRIMARY KEY, provision_state TEXT NOT NULL)"
        )
        conn.execute(
            "INSERT INTO stations(id, provision_state) VALUES(?, 'ready')",
            (ready_id,),
        )
        conn.execute(
            "INSERT INTO stations(id, provision_state) VALUES(?, 'provisioning')",
            (not_ready_id,),
        )
        conn.commit()
    finally:
        conn.close()
    platform_secret.write_bytes(b"s" * 40)
    os.chmod(platform_db, 0o600)
    os.chmod(platform_secret, 0o600)
    platform_db_before = platform_db.read_bytes()
    platform_secret_before = platform_secret.read_bytes()

    module = _load_module("station_provision_normalize_test", STATION_PROVISION)
    results = module.normalize_existing_stations(
        station_root=station_root,
        platform_db=platform_db,
        create_user=False,
    )
    assert [item["station_id"] for item in results] == [ready_id]
    expected_gid = _expected_vdradio_gid()
    for directory in (
        ready_dir,
        ready_dir / "music",
        ready_dir / "music" / "nested",
        ready_dir / "covers",
    ):
        assert stat.S_IMODE(directory.stat().st_mode) == 0o2770, directory
        assert directory.stat().st_uid == os.getuid()
        assert directory.stat().st_gid == expected_gid
        assert (directory.stat().st_mode & 0o007) == 0
    for path in (db_file, wal, shm, track, ready_dir / "station.json"):
        mode = stat.S_IMODE(path.stat().st_mode)
        assert mode == 0o660, (path, oct(mode))
        assert path.stat().st_uid == os.getuid()
        assert path.stat().st_gid == expected_gid
        assert (mode & 0o007) == 0
        assert (mode & 0o060) == 0o060
    # Only ready registry trees are touched: pending/foreign/invalid paths,
    # symlink target, platform DB/secret stay unchanged.
    assert stat.S_IMODE(not_ready_dir.stat().st_mode) == 0o750
    assert stat.S_IMODE((not_ready_dir / "app.db").stat().st_mode) == 0o600
    assert stat.S_IMODE(foreign.stat().st_mode) == 0o750
    assert stat.S_IMODE((foreign / "keep.txt").stat().st_mode) == 0o644
    assert stat.S_IMODE(invalid.stat().st_mode) == 0o750
    assert stat.S_IMODE((invalid / "keep.txt").stat().st_mode) == 0o644
    assert link.is_symlink()
    assert stat.S_IMODE(outside.stat().st_mode) == 0o644
    assert outside.read_text() == "outside"
    assert stat.S_IMODE(state.stat().st_mode) == 0o750
    assert stat.S_IMODE(platform_db.stat().st_mode) == 0o600
    assert stat.S_IMODE(platform_secret.stat().st_mode) == 0o600
    assert platform_db.read_bytes() == platform_db_before
    assert platform_secret.read_bytes() == platform_secret_before

    # CLI path is idempotent and still ignores non-ready/foreign dirs.
    os.chmod(ready_dir, 0o750)
    os.chmod(db_file, 0o600)
    os.chmod(wal, 0o600)
    os.chmod(shm, 0o600)
    cli = _run(
        [
            sys.executable,
            STATION_PROVISION,
            "normalize-existing",
            "--station-root", station_root,
            "--platform-db", platform_db,
            "--no-create-user",
        ]
    )
    assert cli.returncode == 0, cli.stderr
    assert "normalized 1 station data trees" in cli.stdout
    assert stat.S_IMODE(ready_dir.stat().st_mode) == 0o2770
    for path in (db_file, wal, shm):
        assert stat.S_IMODE(path.stat().st_mode) == 0o660
    assert stat.S_IMODE(not_ready_dir.stat().st_mode) == 0o750


def test_normalize_existing_stations_reads_closed_wal_platform_db_without_sidecars(tmp_path):
    station_root = tmp_path / "srv" / "vanilla-dream-radio" / "stations"
    ready_id = "st_0123456789ab"
    ready_dir = station_root / ready_id
    ready_dir.mkdir(parents=True)
    (ready_dir / "app.db").write_bytes(b"station-placeholder")
    os.chmod(ready_dir, 0o750)
    os.chmod(ready_dir / "app.db", 0o600)
    state = tmp_path / "var" / "lib" / "vanilla-dream-radio"
    state.mkdir(parents=True)
    os.chmod(state, 0o750)
    platform_db = state / "platform.db"
    platform_secret = state / "platform.secret"
    conn = sqlite3.connect(platform_db)
    try:
        assert conn.execute("PRAGMA journal_mode = WAL").fetchone()[0] == "wal"
        conn.execute(
            "CREATE TABLE stations(id TEXT PRIMARY KEY, provision_state TEXT NOT NULL)"
        )
        conn.execute(
            "INSERT INTO stations(id, provision_state) VALUES(?, 'ready')",
            (ready_id,),
        )
        conn.commit()
    finally:
        conn.close()
    wal = Path(f"{platform_db}-wal")
    shm = Path(f"{platform_db}-shm")
    assert not wal.exists() and not shm.exists()
    platform_secret.write_bytes(b"s" * 40)
    os.chmod(platform_db, 0o600)
    os.chmod(platform_secret, 0o600)
    platform_db_before = platform_db.read_bytes()
    platform_secret_before = platform_secret.read_bytes()

    module = _load_module("station_provision_wal_normalize", STATION_PROVISION)
    results = module.normalize_existing_stations(
        station_root=station_root,
        platform_db=platform_db,
        create_user=False,
    )
    assert [item["station_id"] for item in results] == [ready_id]
    assert stat.S_IMODE(ready_dir.stat().st_mode) == 0o2770
    assert stat.S_IMODE((ready_dir / "app.db").stat().st_mode) == 0o660
    # Closed WAL platform DB is read via immutable=1: no sidecars created and
    # platform DB/secret contents/modes stay untouched.
    assert not wal.exists() and not shm.exists()
    assert platform_db.read_bytes() == platform_db_before
    assert platform_secret.read_bytes() == platform_secret_before
    assert stat.S_IMODE(state.stat().st_mode) == 0o750
    assert stat.S_IMODE(platform_db.stat().st_mode) == 0o600
    assert stat.S_IMODE(platform_secret.stat().st_mode) == 0o600

    # CLI path also reads the closed WAL database without touching sidecars.
    os.chmod(ready_dir, 0o750)
    os.chmod(ready_dir / "app.db", 0o600)
    cli = _run(
        [
            sys.executable,
            STATION_PROVISION,
            "normalize-existing",
            "--station-root", station_root,
            "--platform-db", platform_db,
            "--no-create-user",
        ]
    )
    assert cli.returncode == 0, cli.stderr
    assert "normalized 1 station data trees" in cli.stdout
    assert stat.S_IMODE(ready_dir.stat().st_mode) == 0o2770
    assert stat.S_IMODE((ready_dir / "app.db").stat().st_mode) == 0o660
    assert not wal.exists() and not shm.exists()
    assert platform_db.read_bytes() == platform_db_before
    assert platform_secret.read_bytes() == platform_secret_before


def test_normalize_existing_stations_reads_active_wal_platform_db_with_sidecars(tmp_path):
    station_root = tmp_path / "srv" / "vanilla-dream-radio" / "stations"
    ready_id = "st_0123456789ab"
    ready_dir = station_root / ready_id
    ready_dir.mkdir(parents=True)
    (ready_dir / "app.db").write_bytes(b"station-placeholder")
    os.chmod(ready_dir, 0o750)
    os.chmod(ready_dir / "app.db", 0o600)
    state = tmp_path / "var" / "lib" / "vanilla-dream-radio"
    state.mkdir(parents=True)
    os.chmod(state, 0o750)
    platform_db = state / "platform.db"
    platform_secret = state / "platform.secret"
    conn = sqlite3.connect(platform_db)
    try:
        assert conn.execute("PRAGMA journal_mode = WAL").fetchone()[0] == "wal"
        conn.execute(
            "CREATE TABLE stations(id TEXT PRIMARY KEY, provision_state TEXT NOT NULL)"
        )
        conn.execute(
            "INSERT INTO stations(id, provision_state) VALUES(?, 'ready')",
            (ready_id,),
        )
        conn.commit()
        wal = Path(f"{platform_db}-wal")
        shm = Path(f"{platform_db}-shm")
        assert wal.is_file() and shm.is_file()
        os.chmod(platform_db, 0o600)
        os.chmod(wal, 0o600)
        os.chmod(shm, 0o600)
        platform_secret.write_bytes(b"s" * 40)
        os.chmod(platform_secret, 0o600)
        platform_db_before = platform_db.read_bytes()
        platform_secret_before = platform_secret.read_bytes()

        module = _load_module("station_provision_wal_active", STATION_PROVISION)
        results = module.normalize_existing_stations(
            station_root=station_root,
            platform_db=platform_db,
            create_user=False,
        )
        assert [item["station_id"] for item in results] == [ready_id]
        assert stat.S_IMODE(ready_dir.stat().st_mode) == 0o2770
        assert stat.S_IMODE((ready_dir / "app.db").stat().st_mode) == 0o660
        assert wal.is_file() and shm.is_file()
        assert platform_db.read_bytes() == platform_db_before
        assert platform_secret.read_bytes() == platform_secret_before
        assert stat.S_IMODE(platform_db.stat().st_mode) == 0o600
        assert stat.S_IMODE(wal.stat().st_mode) == 0o600
        assert stat.S_IMODE(shm.stat().st_mode) == 0o600
        # The existing writer remains usable and observes its data.
        conn.execute("INSERT INTO stations(id, provision_state) VALUES('st_other', 'ready')")
        conn.commit()
        rows = conn.execute("SELECT COUNT(*) FROM stations").fetchone()[0]
        assert rows == 2
    finally:
        conn.close()


def test_normalize_existing_stations_unsafe_platform_sidecars_fail_closed(tmp_path):
    station_root = tmp_path / "srv" / "vanilla-dream-radio" / "stations"
    ready_dir = station_root / "st_0123456789ab"
    ready_dir.mkdir(parents=True)
    (ready_dir / "app.db").write_bytes(b"station-placeholder")
    os.chmod(ready_dir, 0o750)
    state = tmp_path / "var" / "lib" / "vanilla-dream-radio"
    state.mkdir(parents=True)
    os.chmod(state, 0o750)
    platform_db = state / "platform.db"
    platform_secret = state / "platform.secret"
    conn = sqlite3.connect(platform_db)
    try:
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute(
            "CREATE TABLE stations(id TEXT PRIMARY KEY, provision_state TEXT NOT NULL)"
        )
        conn.execute(
            "INSERT INTO stations(id, provision_state) VALUES('st_0123456789ab', 'ready')"
        )
        conn.commit()
    finally:
        conn.close()
    platform_secret.write_bytes(b"s" * 40)
    os.chmod(platform_db, 0o600)
    os.chmod(platform_secret, 0o600)
    wal = Path(f"{platform_db}-wal")
    shm = Path(f"{platform_db}-shm")
    journal = Path(f"{platform_db}-journal")
    assert not wal.exists() and not shm.exists()
    platform_db_before = platform_db.read_bytes()
    platform_secret_before = platform_secret.read_bytes()
    module = _load_module("station_provision_wal_unsafe", STATION_PROVISION)

    # Partial sidecar state.
    wal.write_bytes(b"partial")
    os.chmod(wal, 0o600)
    with pytest.raises(ValueError, match="incomplete WAL sidecar state"):
        module.normalize_existing_stations(
            station_root=station_root,
            platform_db=platform_db,
            create_user=False,
        )
    assert not shm.exists()
    assert stat.S_IMODE(ready_dir.stat().st_mode) == 0o750
    wal.unlink()

    # Symlinked sidecar (plus missing pair).
    outside = tmp_path / "outside.db-shm"
    outside.write_bytes(b"outside")
    os.chmod(outside, 0o644)
    shm.symlink_to(outside)
    with pytest.raises(ValueError, match="incomplete WAL sidecar state"):
        module.normalize_existing_stations(
            station_root=station_root,
            platform_db=platform_db,
            create_user=False,
        )
    assert not wal.exists()
    assert shm.is_symlink()
    assert outside.read_bytes() == b"outside"
    assert stat.S_IMODE(outside.stat().st_mode) == 0o644
    shm.unlink()

    # Rollback journal present without WAL sidecars also fails closed.
    journal.write_bytes(b"journal")
    os.chmod(journal, 0o600)
    cli = _run(
        [
            sys.executable,
            STATION_PROVISION,
            "normalize-existing",
            "--station-root", station_root,
            "--platform-db", platform_db,
            "--no-create-user",
        ]
    )
    assert cli.returncode != 0
    assert "rollback journal is present" in cli.stderr
    assert not wal.exists() and not shm.exists()
    assert platform_db.read_bytes() == platform_db_before
    assert platform_secret.read_bytes() == platform_secret_before
    assert stat.S_IMODE(platform_db.stat().st_mode) == 0o600
    assert stat.S_IMODE(platform_secret.stat().st_mode) == 0o600
    assert stat.S_IMODE(ready_dir.stat().st_mode) == 0o750


def test_update_script_normalizes_station_data_permissions():
    text = (DEPLOY / "update.sh").read_text(encoding="utf-8")
    assert 'station_provision.py" normalize-existing' in text
    assert '--station-root "$STATION_ROOT" --platform-db "$PLATFORM_DB"' in text
    assert 'rollback_and_die "station data permission normalization failed"' in text
    # Normalization runs after per-station refresh/restart handling and before
    # the gateway starts, without stopping engines.
    assert text.index("normalize-existing") < text.index('log "Starting API"')
    assert text.index("normalize-existing") > text.index("station_provision.py\" refresh")


def test_migration_refuses_unsafe_states(tmp_path):
    legacy = _make_legacy_installation(tmp_path)
    # Missing admin credentials: refuse without creating platform DB/moving data.
    conn = sqlite3.connect(legacy["db"])
    conn.execute("DELETE FROM admin")
    conn.commit()
    conn.close()
    result = _migrate(tmp_path)
    assert result.returncode != 0
    assert "refusing" in result.stderr or "migration error" in result.stderr
    assert not (tmp_path / "var" / "lib" / "vanilla-dream-radio" / "platform.db").exists()
    assert legacy["db"].exists() and (legacy["music"] / "track-1.mp3").exists()

    # Symlinked database is refused.
    legacy2 = _make_legacy_installation(tmp_path / "second")
    real = legacy2["db"].with_name("real.db")
    legacy2["db"].rename(real)
    legacy2["db"].symlink_to(real)
    result = _migrate(tmp_path / "second")
    assert result.returncode != 0
    assert "symlink" in result.stderr


def test_migration_failure_after_move_auto_rolls_back_and_cli_returns_manifest(tmp_path, capsys, monkeypatch):
    legacy = _make_legacy_installation(tmp_path)
    module = _load_module("migrate_v2_failure_test", MIGRATE)
    # Deterministic manifest stamp: the test compares the retry manifest path
    # with the failed attempt and must not depend on crossing a second boundary.
    monkeypatch.setattr(module, "_stamp", lambda: "20260101T000000Z")
    original_ensure = module.station_provision.ensure_station

    def fail_after_move(*_args, **_kwargs):
        raise RuntimeError("injected failure after DB/media move and platform write")

    monkeypatch.setattr(module.station_provision, "ensure_station", fail_after_move)
    rc = module.main([
        "migrate",
        "--prefix", str(tmp_path),
        "--owner-username", "Henry-Case-dev",
        "--liquidsoap-source", str(ROOT / "radio" / "liquidsoap.liq"),
        "--template", str(DEPLOY / "icecast.xml.template"),
    ])
    captured = capsys.readouterr()
    assert rc == 1
    assert "injected failure" in captured.err
    payload = json.loads(captured.out.strip().splitlines()[-1])
    assert payload["status"] == "failed"
    manifest_path = Path(payload["manifest"])
    assert manifest_path.is_file()
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert manifest["status"] == "rolled-back"
    state = tmp_path / "var" / "lib" / "vanilla-dream-radio"
    assert not (state / "platform.db").exists()
    assert not (state / "platform.secret").exists()
    assert not (tmp_path / "srv" / "vanilla-dream-radio" / "stations" / manifest["station_id"]).exists()
    assert not (tmp_path / "etc" / "vanilla-dream-radio" / "stations" / manifest["station_id"]).exists()
    # Original 1.5.1 layout and metadata are intact and usable.
    assert legacy["db"].is_file()
    assert (legacy["music"] / "track-1.mp3").read_bytes() == b"audio-track-one"
    assert (legacy["music"] / ".pending" / "pending-1.mp3").read_bytes() == b"pending-audio"
    assert (legacy["covers"] / "track-1.jpg").read_bytes() == b"cover-image"
    assert (legacy["covers"] / "playlists" / "library.jpg").read_bytes() == b"playlist-cover"
    assert legacy["archive"].is_file()
    conn = sqlite3.connect(legacy["db"])
    conn.row_factory = sqlite3.Row
    try:
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert conn.execute("SELECT COUNT(*) FROM admin").fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM tracks WHERE id='track-1'").fetchone()[0] == 1
        assert conn.execute("SELECT value FROM settings WHERE key='station_name'").fetchone()[0] == "Vanilla Dream"
        assert conn.execute("SELECT value FROM settings WHERE key='desired_state'").fetchone()[0] == "playing"
        assert conn.execute("SELECT COUNT(*) FROM sessions").fetchone()[0] == 1
    finally:
        conn.close()
    # Re-running migration after automatic rollback succeeds.
    monkeypatch.setattr(module.station_provision, "ensure_station", original_ensure)
    rc = module.main([
        "migrate",
        "--prefix", str(tmp_path),
        "--owner-username", "Henry-Case-dev",
        "--liquidsoap-source", str(ROOT / "radio" / "liquidsoap.liq"),
        "--template", str(DEPLOY / "icecast.xml.template"),
    ])
    out = capsys.readouterr()
    assert rc == 0, out.err
    summary = json.loads(out.out.strip().splitlines()[-1])
    assert summary["status"] == "migrated"
    assert summary["manifest"] == str(manifest_path)


def test_migration_rollback_restores_legacy_layout_and_preserves_platform_db(tmp_path):
    legacy = _make_legacy_installation(tmp_path)
    result = _migrate(tmp_path)
    assert result.returncode == 0, result.stderr
    summary = json.loads(result.stdout)
    manifest = summary["manifest"]
    state = tmp_path / "var" / "lib" / "vanilla-dream-radio"
    platform_db = state / "platform.db"
    data_dir = Path(summary["data_dir"])
    rollback_helper = _load_module("migrate_v2_test", MIGRATE)
    # Post-migration extra account makes rollback refuse without --force.
    conn = sqlite3.connect(platform_db)
    conn.execute(
        "INSERT INTO accounts(id, username, username_lower, password_hash, salt, role, can_create, "
        "created_at, updated_at, revision) VALUES('acc_extra', 'other', 'other', 'h', 's', 'admin', 0, "
        "'2026-01-01T00:00:00+00:00', '2026-01-01T00:00:00+00:00', 1)"
    )
    conn.commit()
    conn.close()
    with pytest.raises(Exception) as excinfo:
        rollback_helper.rollback_manifest(Path(manifest))
    assert "refused" in str(excinfo.value)
    assert platform_db.exists() and data_dir.exists()

    conn = sqlite3.connect(platform_db)
    conn.execute("DELETE FROM accounts WHERE id='acc_extra'")
    conn.commit()
    conn.close()
    result = rollback_helper.rollback_manifest(Path(manifest))
    assert result["status"] == "rolled-back"
    assert legacy["db"].is_file() and (legacy["music"] / "track-1.mp3").is_file()
    assert (legacy["covers"] / "track-1.jpg").is_file()
    assert (legacy["exports"] / "job-1" / "archive.zip").is_file()
    assert not platform_db.exists()
    assert Path(result["platform_db_preserved"]).is_file()
    conn = sqlite3.connect(legacy["db"])
    try:
        assert conn.execute("SELECT COUNT(*) FROM admin").fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM tracks").fetchone()[0] == 1
    finally:
        conn.close()
    # Migration can run again after explicit rollback.
    result = _migrate(tmp_path)
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)["status"] in ("migrated", "already-migrated")


def test_init_fresh_platform_and_backup_v2(tmp_path):
    platform_db = tmp_path / "var" / "lib" / "vanilla-dream-radio" / "platform.db"
    password_file = tmp_path / "admin-password"
    password_file.write_text("fresh-owner-password-1\n", encoding="utf-8")
    result = _run(
        [
            sys.executable,
            MIGRATE,
            "init-fresh",
            "--platform-db",
            platform_db,
            "--owner-username",
            "Henry-Case-dev",
            "--admin-password-file",
            password_file,
        ]
    )
    assert result.returncode == 0, result.stderr
    payload = json.loads(result.stdout)
    assert payload["owner_created"] is True and "fresh-owner-password" not in result.stdout
    assert stat.S_IMODE(platform_db.stat().st_mode) == 0o600
    conn = sqlite3.connect(platform_db)
    conn.row_factory = sqlite3.Row
    try:
        row = conn.execute("SELECT * FROM accounts WHERE username='Henry-Case-dev'").fetchone()
        assert row["username_lower"] == "henry-case-dev"
        assert row["role"] == "owner"
        assert _password_hash("fresh-owner-password-1", bytes.fromhex(row["salt"])) == row["password_hash"]
        settings = dict(conn.execute("SELECT key, value FROM platform_settings").fetchall())
        assert settings["default_bitrate"] == "128"
        assert json.loads(settings["backup_policy"])["auto_backups"] is False
    finally:
        conn.close()
    # Rerun does not reset the owner password or duplicate settings.
    password_file.write_text("different-password-2\n", encoding="utf-8")
    result = _run(
        [
            sys.executable,
            MIGRATE,
            "init-fresh",
            "--platform-db",
            platform_db,
            "--owner-username",
            "Henry-Case-dev",
            "--admin-password-file",
            password_file,
        ]
    )
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)["owner_created"] is False

    # Compact infrastructure backup copies only databases (no music/covers).
    station_id = "st_0123456789ab"
    station_root = tmp_path / "srv" / "vanilla-dream-radio" / "stations"
    (station_root / station_id / "music").mkdir(parents=True)
    (station_root / station_id / "music" / "song.mp3").write_bytes(b"audio" * 100)
    station_db = station_root / station_id / "app.db"
    conn = sqlite3.connect(station_db)
    conn.execute("CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT)")
    conn.execute("INSERT INTO settings VALUES ('station_name', 'A')")
    conn.commit()
    conn.close()
    backups = tmp_path / "backups"
    result = _run(
        [
            sys.executable,
            BACKUP_V2,
            "--platform-db",
            platform_db,
            "--station-root",
            station_root,
            "--dest",
            backups,
        ]
    )
    assert result.returncode == 0, result.stderr
    files = sorted(path.name for path in backups.iterdir())
    assert len(files) == 2 and any(name.startswith("platform-") for name in files)
    assert any(name.startswith(f"station-{station_id}-") for name in files)
    assert all(path.stat().st_size < 1024 * 1024 for path in backups.iterdir())
    for path in backups.iterdir():
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
        check = sqlite3.connect(path)
        try:
            assert check.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        finally:
            check.close()
    assert not list(backups.rglob("*.mp3"))
    # Closed/checkpointed databases must be read via immutable=1: the backup
    # service must never create root-owned WAL/SHM sidecars in station dirs.
    assert not platform_db.with_name("platform.db-wal").exists()
    assert not platform_db.with_name("platform.db-shm").exists()
    assert not station_db.with_name("app.db-wal").exists()
    assert not station_db.with_name("app.db-shm").exists()

    # An active WAL database (with existing sidecars, as in production) must
    # include committed WAL rows in the backup without changing sidecar
    # ownership/modes.
    wal_id = "st_abcdef123456"
    wal_dir = station_root / wal_id
    wal_dir.mkdir(parents=True)
    wal_db = wal_dir / "app.db"
    live = sqlite3.connect(wal_db)
    try:
        live.execute("PRAGMA journal_mode=WAL")
        live.execute("CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT)")
        live.execute("INSERT INTO settings VALUES ('commit', 'B')")
        live.commit()
        assert wal_db.with_name("app.db-wal").exists()
        assert wal_db.with_name("app.db-shm").exists()
        before_modes = {
            name: stat.S_IMODE((wal_dir / name).stat().st_mode)
            for name in ("app.db-wal", "app.db-shm")
        }
        backups_wal = tmp_path / "backups-wal"
        result = _run(
            [
                sys.executable,
                BACKUP_V2,
                "--platform-db",
                platform_db,
                "--station-root",
                station_root,
                "--dest",
                backups_wal,
            ]
        )
        assert result.returncode == 0, result.stderr
        wal_backups = list(backups_wal.glob(f"station-{wal_id}-*.db"))
        assert len(wal_backups) == 1
        check = sqlite3.connect(wal_backups[0])
        try:
            assert check.execute("SELECT value FROM settings WHERE key='commit'").fetchone()[0] == "B"
            assert check.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        finally:
            check.close()
        for name, mode in before_modes.items():
            assert stat.S_IMODE((wal_dir / name).stat().st_mode) == mode
    finally:
        live.close()


def test_backup_v2_closed_wal_station_uses_snapshot_without_sidecars(tmp_path):
    station_id = "st_abcdef123456"
    station_root = tmp_path / "stations"
    station_dir = station_root / station_id
    station_dir.mkdir(parents=True)
    db_path = station_dir / "app.db"
    conn = sqlite3.connect(db_path)
    try:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT)")
        conn.execute("INSERT INTO settings VALUES ('snapshot', 'C')")
        conn.commit()
    finally:
        conn.close()
    assert not db_path.with_name("app.db-wal").exists()
    assert not db_path.with_name("app.db-shm").exists()
    before = db_path.read_bytes()
    backups = tmp_path / "backups"
    result = _run(
        [
            sys.executable,
            BACKUP_V2,
            "--platform-db",
            tmp_path / "missing-platform.db",
            "--station-root",
            station_root,
            "--dest",
            backups,
        ]
    )
    assert result.returncode == 0, result.stderr
    files = list(backups.glob(f"station-{station_id}-*.db"))
    assert len(files) == 1
    check = sqlite3.connect(files[0])
    try:
        assert check.execute("SELECT value FROM settings WHERE key='snapshot'").fetchone()[0] == "C"
    finally:
        check.close()
    assert db_path.read_bytes() == before
    assert not db_path.with_name("app.db-wal").exists()
    assert not db_path.with_name("app.db-shm").exists()


def test_deploy_sqlite_snapshot_helper_never_creates_source_sidecars(tmp_path):
    module = _load_module("sqlite_snapshot_test", DEPLOY / "sqlite_snapshot.py")
    db_path = tmp_path / "closed.db"
    conn = sqlite3.connect(db_path)
    try:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("CREATE TABLE t(x INTEGER)")
        conn.execute("INSERT INTO t(x) VALUES (1)")
        conn.commit()
    finally:
        conn.close()
    assert not db_path.with_name("closed.db-wal").exists()
    before = db_path.read_bytes()
    snap = module.snapshot_connection(db_path, timeout=2.0, prefix=".vd-test-")
    try:
        assert snap.execute("SELECT x FROM t").fetchall() == [(1,)]
    finally:
        snap.close()
    assert db_path.read_bytes() == before
    assert not db_path.with_name("closed.db-wal").exists()
    assert not db_path.with_name("closed.db-shm").exists()

    live_db = tmp_path / "live.db"
    writer = sqlite3.connect(live_db)
    try:
        writer.execute("PRAGMA journal_mode=WAL")
        writer.execute("CREATE TABLE t(x INTEGER)")
        writer.execute("INSERT INTO t(x) VALUES (2)")
        writer.commit()
        assert live_db.with_name("live.db-wal").exists()
        def identity(path):
            info = path.stat()
            return (info.st_ino, info.st_size, info.st_mtime_ns, info.st_mode)
        names = ("live.db", "live.db-wal", "live.db-shm")
        before_live = {name: identity(tmp_path / name) for name in names}
        snap = module.snapshot_connection(live_db, timeout=2.0, prefix=".vd-test-")
        try:
            assert snap.execute("SELECT x FROM t").fetchall() == [(2,)]
        finally:
            snap.close()
        after_live = {name: identity(tmp_path / name) for name in names}
        assert after_live == before_live
    finally:
        writer.close()


def test_provision_worker_station_state_snapshot_no_sidecars(tmp_path):
    module_name = "provision_worker_snapshot_test"
    spec = importlib.util.spec_from_file_location(module_name, PROVISION_WORKER)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    try:
        spec.loader.exec_module(module)
        station_id = "st_0123456789ab"
        station_dir = tmp_path / "srv" / "vanilla-dream-radio" / "stations" / station_id
        station_dir.mkdir(parents=True)
        db_path = station_dir / "app.db"
        writer = sqlite3.connect(db_path)
        try:
            writer.execute("PRAGMA journal_mode=WAL")
            writer.execute("CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT)")
            writer.execute("INSERT INTO settings VALUES ('desired_state', 'playing')")
            writer.commit()
            def identity(path):
                info = path.stat()
                return (info.st_ino, info.st_size, info.st_mtime_ns, info.st_mode)
            names = ("app.db", "app.db-wal", "app.db-shm")
            before = {name: identity(station_dir / name) for name in names}
            cfg = module.WorkerConfig(
                socket_path=tmp_path / "worker.sock",
                secret_path=tmp_path / "worker.secret",
                prefix=tmp_path,
                release_dir=tmp_path / "release",
                stationctl=tmp_path / "stationctl",
                systemctl=tmp_path / "systemctl",
                python=Path(sys.executable),
                timeout=2.0,
            )
            assert module._station_db_state(cfg, station_id) == ("playing", "")
            after = {name: identity(station_dir / name) for name in names}
            assert after == before
        finally:
            writer.close()
        assert module._station_db_state(cfg, station_id) == ("playing", "")
        assert not db_path.with_name("app.db-wal").exists()
        assert not db_path.with_name("app.db-shm").exists()
    finally:
        sys.modules.pop(module_name, None)


def test_station_provision_platform_reads_use_snapshots_without_sidecars(tmp_path):
    module = _load_module("station_provision_snapshot_test", STATION_PROVISION)
    platform_db = tmp_path / "platform.db"
    writer = sqlite3.connect(platform_db)
    try:
        writer.execute("PRAGMA journal_mode=WAL")
        writer.execute("CREATE TABLE platform_settings(key TEXT PRIMARY KEY, value TEXT)")
        writer.execute(
            "INSERT INTO platform_settings VALUES('public_primary_url', 'https://radio.example.test')"
        )
        writer.commit()
        def identity(path):
            info = path.stat()
            return (info.st_ino, info.st_size, info.st_mtime_ns, info.st_mode)
        names = ("platform.db", "platform.db-wal", "platform.db-shm")
        before = {name: identity(tmp_path / name) for name in names}
        assert module._stored_platform_primary({"VD_PLATFORM_DB": str(platform_db)}) == "https://radio.example.test"
        assert {name: identity(tmp_path / name) for name in names} == before
    finally:
        writer.close()
    # Closed WAL database remains sidecar-free after the read.
    assert not (tmp_path / "platform.db-wal").exists()
    assert module._stored_platform_primary({"VD_PLATFORM_DB": str(platform_db)}) == "https://radio.example.test"
    assert not (tmp_path / "platform.db-wal").exists()
    assert not (tmp_path / "platform.db-shm").exists()


def test_backup_v2_rejects_incomplete_wal_sidecars(tmp_path):
    station_root = tmp_path / "stations"
    db = station_root / "st_abcdef123456" / "app.db"
    db.parent.mkdir(parents=True)
    conn = sqlite3.connect(db)
    conn.execute("CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT)")
    conn.commit()
    conn.close()
    db.with_name("app.db-wal").write_bytes(b"orphan")
    backups = tmp_path / "backups"
    result = _run(
        [
            sys.executable,
            BACKUP_V2,
            "--platform-db",
            tmp_path / "missing-platform.db",
            "--station-root",
            station_root,
            "--dest",
            backups,
        ]
    )
    assert result.returncode != 0
    assert "incomplete WAL sidecar state" in result.stderr
    assert not list(backups.glob("station-*.db"))

# ---------------------------------------------------------------------------
# VD-RADIO-EXPERIENCE-12 FIX-01/FIX-03.2: provision worker + source isolation
# ---------------------------------------------------------------------------


def _worker_secret(root: Path) -> bytes:
    state = root / "var" / "lib" / "vanilla-dream-radio"
    state.mkdir(parents=True, exist_ok=True)
    secret = state / "platform.secret"
    secret.write_bytes(TEST_PLATFORM_SECRET)
    os.chmod(secret, 0o600)
    return TEST_PLATFORM_SECRET


def _worker_env(root: Path) -> Path:
    env_dir = root / "etc" / "vanilla-dream-radio"
    env_dir.mkdir(parents=True, exist_ok=True)
    env_file = env_dir / "env"
    env_file.write_text(
        "VD_PUBLIC_BASE_URL=https://vanilla-dream.cc.cd\n"
        "VD_PLATFORM_DB=" + str(root / "var" / "lib" / "vanilla-dream-radio" / "platform.db") + "\n"
        "VD_ICECAST_ADMIN_PASSWORD=test-icecast-admin-secret\n",
        encoding="utf-8",
    )
    return env_file


def _worker_token() -> str:
    return hmac.new(TEST_PLATFORM_SECRET, b"provision-worker", hashlib.sha256).hexdigest()


def _call_worker(socket_path: Path, payload: dict) -> dict:
    client = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    client.settimeout(10)
    try:
        client.connect(str(socket_path))
        client.sendall((json.dumps(payload) + "\n").encode("utf-8"))
        data = b""
        while not data.endswith(b"\n"):
            chunk = client.recv(4096)
            if not chunk:
                break
            data += chunk
        return json.loads(data)
    finally:
        client.close()


def _worker_socket_path(root: Path) -> Path:
    candidate = root / "run" / "provision.sock"
    if len(str(candidate)) <= 90:
        return candidate
    # UNIX sun_path is limited (~108 bytes); pytest tmp_path can be long.
    short = short_temp_dir("vdw-")
    return short / "provision.sock"


def _cleanup_worker_socket(sock: Path) -> None:
    if sock.parent.name.startswith("vdw-"):
        shutil.rmtree(sock.parent, ignore_errors=True)


def _start_worker(tmp_path: Path, *, extra_args=None):
    root = tmp_path
    _worker_secret(root)
    _worker_env(root)
    station_root = root / "srv" / "vanilla-dream-radio" / "stations"
    station_root.mkdir(parents=True, exist_ok=True)
    log = root / "systemctl.log"
    fake = root / "fake-systemctl"
    fake.write_text(
        "#!/usr/bin/env bash\n"
        f"printf '%s\\n' \"$*\" >> {_posix(log)!r}\n"
        "case \"$1\" in is-active) echo active; exit 0;; esac\n"
        "exit 0\n",
        encoding="utf-8",
    )
    os.chmod(fake, 0o755)
    sock = _worker_socket_path(root)
    argv = [
        sys.executable,
        PROVISION_WORKER,
        "--socket",
        str(sock),
        "--prefix",
        str(root),
        "--release-dir",
        str(ROOT),
        "--stationctl",
        str(STATIONCTL),
        "--systemctl",
        str(fake),
        "--python",
        sys.executable,
        "--platform-secret",
        str(root / "var" / "lib" / "vanilla-dream-radio" / "platform.secret"),
    ]
    if extra_args:
        argv.extend(extra_args)
    proc = subprocess.Popen(
        argv,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    for _ in range(200):
        if sock.exists() or proc.poll() is not None:
            break
        time.sleep(0.02)
    return proc, sock, log, station_root


def _stop_worker(proc) -> str:
    if proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=5)
    return proc.stderr.read() if proc.stderr else ""


def test_provision_worker_protocol_auth_validation_and_ipc_permissions(tmp_path):
    proc, sock, log, station_root = _start_worker(tmp_path)
    try:
        assert proc.poll() is None, _stop_worker(proc)
        assert sock.is_socket()
        assert stat.S_IMODE(sock.stat().st_mode) == 0o660
        assert stat.S_IMODE(sock.parent.stat().st_mode) == 0o750
        token = _worker_token()
        station_id = "st_0123456789ab"
        station_dir = station_root / station_id
        station_dir.mkdir(parents=True)
        (station_dir / "station.json").write_text(
            json.dumps(
                {
                    "id": station_id,
                    "slug": "radio-one",
                    "name": "Радио Волна",
                    "description": "",
                    "genre": "",
                    "port": 8201,
                }
            ),
            encoding="utf-8",
        )

        # Auth failure, malformed and forbidden inputs never invoke the helper.
        bad = _call_worker(sock, {"token": "0" * 64, "action": "sync_icecast"})
        assert bad["ok"] is False and bad["code"] == "unauthorized"
        assert bad["action"] == "sync_icecast"
        malformed = _call_worker(sock, {"token": token, "action": "start", "station_id": "../etc/passwd"})
        assert malformed["ok"] is False and malformed["code"] == "invalid_request"
        path_field = _call_worker(
            sock,
            {"token": token, "action": "start", "station_id": station_id, "path": "/etc/passwd"},
        )
        assert path_field["ok"] is False and path_field["code"] == "invalid_request"
        unknown = _call_worker(
            sock, {"token": token, "action": "shell", "station_id": station_id}
        )
        assert unknown["ok"] is False and unknown["code"] == "unsupported_action"
        bad_slug = _call_worker(
            sock,
            {
                "token": token,
                "action": "provision",
                "station_id": station_id,
                "slug": "Bad Slug",
                "port": 8201,
                "name": "x",
            },
        )
        assert bad_slug["ok"] is False and bad_slug["code"] == "invalid_request"
        assert not log.exists()

        ok = _call_worker(
            sock,
            {
                "token": token,
                "action": "provision",
                "station_id": station_id,
                "slug": "radio-one",
                "port": 8201,
                "name": "Радио Волна",
                "correlation_id": "corr-1",
            },
        )
        assert ok == {
            "ok": True,
            "action": "provision",
            "code": "ok",
            "correlation_id": "corr-1",
        }
        station_env = _load_module("radio_env_worker", DEPLOY / "radio_env.py").load(
            str(tmp_path / "etc" / "vanilla-dream-radio" / "stations" / station_id / "env")
        )
        assert station_env["VD_ICECAST_SOURCE_USER"] == f"vd-{station_id}"
        assert station_env["VD_ICECAST_SOURCE_PASSWORD"]
        xml = (tmp_path / "etc" / "vanilla-dream-radio" / "icecast.xml").read_text()
        assert f"<mount-name>/s-{station_id}.mp3</mount-name>" in xml
        assert f"<username>vd-{station_id}</username>" in xml
        assert "<mount-name>/radio.mp3</mount-name>" not in xml

        state = _call_worker(sock, {"token": token, "action": "status", "station_id": station_id})
        assert state["ok"] is True and state["code"] == "ok"
        assert state["detail"] == "backend=active;engine=active"
        log.write_text("", encoding="utf-8")
        started = _call_worker(
            sock, {"token": token, "action": "start_backend", "station_id": station_id}
        )
        assert started["ok"] is True and started["code"] == "ok"
        lines = log.read_text().splitlines()
        assert f"start vanilla-dream-radio-station@{station_id}.service" in lines
        assert not any("liquidsoap" in line for line in lines)

        # Adding stations never starts/stops neighbors and worker uses fixed argv.
        log.write_text("", encoding="utf-8")
        sync = _call_worker(
            sock, {"token": token, "action": "sync_icecast", "station_id": ""}
        )
        assert sync["ok"] is True
        sync_lines = log.read_text().splitlines()
        assert "is-active --quiet vanilla-dream-radio-icecast.service" in sync_lines
        assert "kill -s HUP vanilla-dream-radio-icecast.service" in sync_lines
        assert not any("liquidsoap@" in line for line in sync_lines)
    finally:
        stderr = _stop_worker(proc)
        _cleanup_worker_socket(sock)
    assert token not in stderr
    assert "radio-one" not in stderr
    assert "corr-1" in stderr
    assert "correlation_id=corr-1" in stderr


def test_provision_worker_socket_path_safety_and_clean_error(tmp_path):
    # The worker refuses symlinked/non-socket paths and does not follow them.
    proc, sock, log, station_root = _start_worker(tmp_path)
    try:
        assert proc.poll() is None
    finally:
        _stop_worker(proc)
        _cleanup_worker_socket(sock)
    assert sock.exists() is False  # cleaned up on shutdown

    root = tmp_path / "unsafe"
    root.mkdir()
    _worker_secret(root)
    _worker_env(root)
    fake = root / "fake-systemctl"
    fake.write_text("#!/usr/bin/env bash\nexit 0\n", encoding="utf-8")
    os.chmod(fake, 0o755)
    target = root / "target.sock"
    link_path = root / "run" / "provision.sock"
    link_path.parent.mkdir(parents=True)
    link_path.symlink_to(target)
    result = _run(
        [
            sys.executable,
            PROVISION_WORKER,
            "--socket",
            str(link_path),
            "--prefix",
            str(root),
            "--release-dir",
            str(ROOT),
            "--stationctl",
            str(STATIONCTL),
            "--systemctl",
            str(fake),
            "--python",
            sys.executable,
            "--platform-secret",
            str(root / "var" / "lib" / "vanilla-dream-radio" / "platform.secret"),
        ]
    )
    assert result.returncode != 0
    assert link_path.is_symlink() and not target.exists()
    assert "token" not in result.stderr.lower()

    # A non-socket file at the socket path is refused and preserved.
    link_path.unlink()
    link_path.write_text("keep", encoding="utf-8")
    result = _run(
        [
            sys.executable,
            PROVISION_WORKER,
            "--socket",
            str(link_path),
            "--prefix",
            str(root),
            "--release-dir",
            str(ROOT),
            "--stationctl",
            str(STATIONCTL),
            "--systemctl",
            str(fake),
            "--python",
            sys.executable,
            "--platform-secret",
            str(root / "var" / "lib" / "vanilla-dream-radio" / "platform.secret"),
        ]
    )
    assert result.returncode != 0
    assert link_path.is_file() and link_path.read_text() == "keep"

    # Relative/traversal socket paths are rejected.
    result = _run(
        [
            sys.executable,
            PROVISION_WORKER,
            "--socket",
            "../provision.sock",
            "--prefix",
            str(root),
            "--release-dir",
            str(ROOT),
            "--stationctl",
            str(STATIONCTL),
            "--systemctl",
            str(fake),
            "--python",
            sys.executable,
            "--platform-secret",
            str(root / "var" / "lib" / "vanilla-dream-radio" / "platform.secret"),
        ]
    )
    assert result.returncode != 0


def test_provision_worker_sanitizes_erofs_failure_and_does_not_log_secrets(tmp_path):
    root = tmp_path / "erofs"
    root.mkdir()
    _worker_secret(root)
    _worker_env(root)
    fake = root / "fake-systemctl"
    fake.write_text("#!/usr/bin/env bash\nexit 0\n", encoding="utf-8")
    os.chmod(fake, 0o755)
    # Simulate a read-only /etc failure from the helper: the worker returns a
    # short safe detail and logs only stage/exit/errno/correlation, never paths.
    helper = root / "fake-stationctl"
    helper.write_text(
        "#!/usr/bin/env bash\n"
        "printf '%s\\n' \"station provision error: [Errno 30] Read-only file system: '/etc/vanilla-dream-radio/stations/st_0123456789ab'\" >&2\n"
        "exit 1\n",
        encoding="utf-8",
    )
    os.chmod(helper, 0o755)
    sock = _worker_socket_path(root)
    proc = subprocess.Popen(
        [
            sys.executable,
            PROVISION_WORKER,
            "--socket",
            str(sock),
            "--prefix",
            str(root),
            "--release-dir",
            str(ROOT),
            "--stationctl",
            str(helper),
            "--systemctl",
            str(fake),
            "--python",
            sys.executable,
            "--platform-secret",
            str(root / "var" / "lib" / "vanilla-dream-radio" / "platform.secret"),
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        for _ in range(200):
            if sock.exists() or proc.poll() is not None:
                break
            time.sleep(0.02)
        assert proc.poll() is None
        token = _worker_token()
        reply = _call_worker(
            sock,
            {
                "token": token,
                "action": "provision",
                "station_id": "st_0123456789ab",
                "slug": "radio",
                "port": 8201,
                "name": "Radio",
                "correlation_id": "erofs-corr",
            },
        )
        assert reply["ok"] is False and reply["code"] == "failed"
        assert "read-only file system" in reply["detail"]
        assert "/etc/vanilla-dream-radio" not in reply["detail"]
        assert "station.json" not in reply["detail"]
    finally:
        stderr = _stop_worker(proc)
        _cleanup_worker_socket(sock)
    assert "correlation_id=erofs-corr" in stderr
    assert "errno=30" in stderr
    assert "stage=execute" in stderr
    assert "station_id=st_0123456789ab" in stderr
    assert "/etc/vanilla-dream-radio/stations" not in stderr
    assert token not in stderr
    assert "test-icecast-admin-secret" not in stderr


def test_worker_unit_sandbox_boundary_and_gateway_has_no_etc_write():
    api = (DEPLOY / "systemd" / "vanilla-dream-radio-api.service").read_text()
    worker = (DEPLOY / "systemd" / "vanilla-dream-radio-provision.service").read_text()
    assert "User=vdradio" in api and "User=root" not in api
    assert "NoNewPrivileges=yes" in api
    api_rw = next(line for line in api.splitlines() if line.startswith("ReadWritePaths="))
    assert "/etc" not in api_rw and "/opt/vanilla-dream-radio" not in api_rw
    assert "/run/vanilla-dream-radio" in api_rw
    # The root worker runs in its own unit outside the gateway namespace and
    # can write the provisioning targets; release tree stays read-only.
    assert "User=root" in worker
    assert "Restart=always" in worker
    assert "WantedBy=multi-user.target" in worker
    assert "ProtectSystem=strict" in worker and "ProtectHome=yes" in worker
    assert "PrivateTmp=yes" in worker
    worker_rw = next(line for line in worker.splitlines() if line.startswith("ReadWritePaths="))
    worker_paths = worker_rw.split("=", 1)[1].split()
    # Reviewer 2.0.1 #4: no broad /etc and no /var/lib write surface.
    assert "/etc" not in worker_paths
    assert "/var/lib/vanilla-dream-radio" not in worker_paths
    assert all(path not in {"/", "/etc", "/var", "/var/lib"} for path in worker_paths)
    for path in (
        "/etc/passwd",
        "/etc/shadow",
        "/etc/group",
        "/etc/gshadow",
        "/etc/.pwd.lock",
        "/etc/vanilla-dream-radio",
        "/etc/systemd/system",
        "/srv/vanilla-dream-radio",
        "/run/vanilla-dream-radio",
    ):
        assert path in worker_paths
    worker_ro = next(
        (line for line in worker.splitlines() if line.startswith("ReadOnlyPaths=")),
        "",
    )
    assert "/var/lib/vanilla-dream-radio" in worker_ro
    assert "/opt/vanilla-dream-radio" not in worker_rw
    assert "provision_worker.py" in worker
    assert "vanilla-dream-radio-api.service" not in worker.split("[Service]", 1)[1]

    install = (DEPLOY / "install.sh").read_text()
    update = (DEPLOY / "update.sh").read_text()
    for text in (install, update):
        assert "vanilla-dream-radio-provision.service" in text
        assert "deploy/systemd/vanilla-dream-radio-provision.service" in text or "vanilla-dream-radio-$unit.service" in text
        assert "provision.sock" in text
        assert "systemctl enable vanilla-dream-radio-provision.service" in text
    api_paths = api_rw.split("=", 1)[1].split()
    for path in (
        "/var/lib/vanilla-dream-radio",
        "/var/log/vanilla-dream-radio",
        "/var/backups/vanilla-dream-radio",
        "/run/vanilla-dream-radio",
        "/srv/vanilla-dream-radio/stations",
    ):
        assert path in api_paths
    assert "/etc" not in api_paths and "/opt/vanilla-dream-radio" not in api_paths
    assert "old_station_liq_env_sha" in update
    tmpfiles = (DEPLOY / "tmpfiles" / "vanilla-dream-radio.conf").read_text()
    assert "d /run/vanilla-dream-radio 0750 root vdradio -" in tmpfiles
    assert "d /run/vanilla-dream-radio/icecast 0750 vdradio vdradio -" in tmpfiles


def test_station_credentials_rotate_from_shared_legacy_and_stay_idempotent(tmp_path):
    env_file = _make_platform_env(tmp_path)
    etc = env_file.parent
    station_root = tmp_path / "srv" / "vanilla-dream-radio" / "stations"
    station_root.mkdir(parents=True)
    station_id = "st_0123456789ab"
    station_etc = etc / "stations" / station_id
    station_etc.mkdir(parents=True)
    global_secret = etc / "icecast-source-password"
    global_secret.write_text("sharedglobalpassword0123456789abcdef\n", encoding="utf-8")
    os.chmod(global_secret, 0o640)
    # Legacy 2.0.0 station env carried the shared "source" identity and global
    # source-password.
    (station_etc / "env").write_text(
        "\n".join(
            [
                f"VD_STATION_ID={station_id}",
                "VD_STATION_SLUG=legacy",
                "VD_STATION_PORT=8211",
                "VD_ICECAST_SOURCE_USER=source",
                "VD_ICECAST_SOURCE_PASSWORD=sharedglobalpassword0123456789abcdef",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    (station_root / station_id).mkdir(parents=True)
    (station_root / station_id / "station.json").write_text(
        json.dumps(
            {
                "id": station_id,
                "slug": "legacy",
                "name": "Legacy",
                "description": "",
                "genre": "",
                "port": 8211,
            }
        ),
        encoding="utf-8",
    )
    result = _run(
        [
            sys.executable,
            STATION_PROVISION,
            "refresh",
            "--id",
            station_id,
            "--etc-dir",
            etc,
            "--station-root",
            station_root,
            "--env-file",
            env_file,
            "--liquidsoap-source",
            ROOT / "radio" / "liquidsoap.liq",
            "--template",
            DEPLOY / "icecast.xml.template",
            "--no-create-user",
            "--no-systemctl",
        ]
    )
    assert result.returncode == 0, result.stderr
    radio_env = _load_module("radio_env_rotate", DEPLOY / "radio_env.py")
    rotated = radio_env.load(str(station_etc / "env"))
    assert rotated["VD_ICECAST_SOURCE_USER"] == f"vd-{station_id}"
    assert rotated["VD_ICECAST_SOURCE_PASSWORD"] != "sharedglobalpassword0123456789abcdef"
    assert rotated["VD_ICECAST_SOURCE_PASSWORD"] not in {
        global_secret.read_text().strip(),
        "",
    }
    liq_env = (station_etc / "liquidsoap.env.liq").read_text()
    assert f'radio_icecast_source_user = "vd-{station_id}"' in liq_env
    assert rotated["VD_ICECAST_SOURCE_PASSWORD"] in liq_env
    assert "sharedglobalpassword0123456789abcdef" not in liq_env
    xml = (etc / "icecast.xml").read_text()
    assert f"<username>vd-{station_id}</username>" in xml
    assert rotated["VD_ICECAST_SOURCE_PASSWORD"] in xml
    # Refreshing again preserves the rotated per-station credentials.
    result = _run(
        [
            sys.executable,
            STATION_PROVISION,
            "refresh",
            "--id",
            station_id,
            "--etc-dir",
            etc,
            "--station-root",
            station_root,
            "--env-file",
            env_file,
            "--liquidsoap-source",
            ROOT / "radio" / "liquidsoap.liq",
            "--template",
            DEPLOY / "icecast.xml.template",
            "--no-create-user",
            "--no-systemctl",
        ]
    )
    assert result.returncode == 0, result.stderr
    assert radio_env.load(str(station_etc / "env"))["VD_ICECAST_SOURCE_PASSWORD"] == rotated["VD_ICECAST_SOURCE_PASSWORD"]



def _make_account_fixture(root: Path) -> Path:
    etc = root / "etc"
    etc.mkdir()
    (etc / "passwd").write_text("root:x:0:0:root:/root:/bin/bash\n", encoding="utf-8")
    (etc / "shadow").write_text("root:*:19000:0:99999:7:::\n", encoding="utf-8")
    (etc / "group").write_text("root:x:0:\n", encoding="utf-8")
    (etc / "gshadow").write_text("root:*:::\n", encoding="utf-8")
    (etc / ".pwd.lock").write_text("", encoding="utf-8")
    (etc / "login.defs").write_text(
        "SYS_UID_MIN 100\nSYS_UID_MAX 999\nSYS_GID_MIN 100\nSYS_GID_MAX 999\n"
        "PASS_MAX_DAYS 99999\nPASS_WARN_AGE 7\n",
        encoding="utf-8",
    )
    os.chmod(etc / "passwd", 0o644)
    os.chmod(etc / "shadow", 0o640)
    os.chmod(etc / "group", 0o644)
    os.chmod(etc / "gshadow", 0o640)
    os.chmod(etc / ".pwd.lock", 0o600)
    return etc


def test_system_accounts_helper_is_narrow_in_place_and_idempotent(tmp_path):
    accounts = _load_module("system_accounts_test", DEPLOY / "system_accounts.py")
    etc = _make_account_fixture(tmp_path)
    before_entries = sorted(path.name for path in etc.iterdir())
    first_name = "vdradio-st_0123456789ab"
    second_name = "vdradio-st_0123456789cd"

    uid1, gid1 = accounts.ensure_user_group(
        first_name,
        "/srv/vanilla-dream-radio/stations/st_0123456789ab",
        etc_dir=etc,
    )
    assert 100 <= uid1 <= 999 and 100 <= gid1 <= 999
    passwd = (etc / "passwd").read_text().splitlines()
    shadow = (etc / "shadow").read_text().splitlines()
    group = (etc / "group").read_text().splitlines()
    gshadow = (etc / "gshadow").read_text().splitlines()
    assert any(line.startswith(f"{first_name}:x:{uid1}:{gid1}:") for line in passwd)
    assert any(line.startswith(f"{first_name}:!:") for line in shadow)
    assert f"{first_name}:x:{gid1}:" in group
    assert f"{first_name}:!::" in gshadow
    assert passwd[0] == "root:x:0:0:root:/root:/bin/bash"
    assert shadow[0] == "root:*:19000:0:99999:7:::"
    # Modes are preserved and no shadow-utils sibling temp/lock files appear
    # in /etc (writes are in place to the existing files only).
    assert stat.S_IMODE((etc / "passwd").stat().st_mode) == 0o644
    assert stat.S_IMODE((etc / "shadow").stat().st_mode) == 0o640
    assert stat.S_IMODE((etc / "group").stat().st_mode) == 0o644
    assert stat.S_IMODE((etc / "gshadow").stat().st_mode) == 0o640
    created = sorted(path.name for path in etc.iterdir())
    assert created == sorted(before_entries + ["vanilla-dream-radio"])
    backups = etc / "vanilla-dream-radio" / "account-backups"
    assert backups.is_dir() and stat.S_IMODE(backups.stat().st_mode) == 0o700
    assert stat.S_IMODE((backups / "passwd.bak").stat().st_mode) == 0o600
    assert first_name not in (backups / "passwd.bak").read_text()

    snapshot = {name: (etc / name).read_bytes() for name in ("passwd", "shadow", "group", "gshadow")}
    assert accounts.ensure_user_group(
        first_name,
        "/srv/vanilla-dream-radio/stations/st_0123456789ab",
        etc_dir=etc,
    ) == (uid1, gid1)
    for name, content in snapshot.items():
        assert (etc / name).read_bytes() == content

    uid2, gid2 = accounts.ensure_user_group(
        second_name,
        "/srv/vanilla-dream-radio/stations/st_0123456789cd",
        etc_dir=etc,
    )
    assert (uid2, gid2) != (uid1, gid1)
    assert uid1 != uid2 and gid1 != gid2
    platform_gid = accounts.ensure_system_group("vdradio", etc_dir=etc)
    assert 100 <= platform_gid <= 999
    assert accounts.ensure_system_group("vdradio", etc_dir=etc) == platform_gid
    assert f"vdradio:x:{platform_gid}:" in (etc / "group").read_text().splitlines()

    # Removing one station removes only that station's user/group entries.
    assert accounts.remove_user_group(first_name, etc_dir=etc) is True
    for name in ("passwd", "shadow", "group", "gshadow"):
        text = (etc / name).read_text()
        assert first_name not in text
        assert second_name in text
        assert text.startswith("root:")
    assert accounts.remove_user_group(first_name, etc_dir=etc) is False

    # Symlinked account database files are refused.
    outside = tmp_path / "outside-group"
    outside.write_bytes((etc / "group").read_bytes())
    outside_before = outside.read_bytes()
    (etc / "group").unlink()
    (etc / "group").symlink_to(outside)
    with pytest.raises(accounts.AccountError):
        accounts.ensure_system_group("another", etc_dir=etc)
    assert outside.read_bytes() == outside_before
    assert "another" not in outside.read_text()
    # station_provision no longer invokes shadow-utils from inside the sandbox.
    provision_source = STATION_PROVISION.read_text()
    assert "useradd" not in provision_source
    assert "groupadd" not in provision_source
    assert "userdel" not in provision_source


def test_station_config_boundary_in_place_includes_cannot_replace_protected_files(tmp_path):
    """Station config dir is 0750 root:station; only includes are group-writable.

    The station user may rewrite encoder.liq/station.liq in place via group rw,
    but directory permissions deny creating/renaming entries, so it cannot
    replace root-owned env/liquidsoap.env.liq/liquidsoap.liq.
    """

    from app.util import write_existing_text_in_place

    station_etc = tmp_path / "etc" / "vanilla-dream-radio" / "stations" / "st_0123456789ab"
    station_etc.mkdir(parents=True)
    for name, mode in (
        ("env", 0o640),
        ("liquidsoap.env.liq", 0o640),
        ("liquidsoap.liq", 0o640),
        ("encoder.liq", 0o660),
        ("station.liq", 0o660),
    ):
        path = station_etc / name
        path.write_text("original\n", encoding="utf-8")
        os.chmod(path, mode)
    os.chmod(station_etc, 0o750)
    try:
        dir_mode = stat.S_IMODE(station_etc.stat().st_mode)
        assert dir_mode == 0o750
        assert (dir_mode & 0o020) == 0  # no group write -> no create/rename/unlink
        assert (dir_mode & 0o007) == 0
        for name in ("env", "liquidsoap.env.liq", "liquidsoap.liq"):
            mode = stat.S_IMODE((station_etc / name).stat().st_mode)
            assert mode == 0o640 and (mode & 0o020) == 0
        for name in ("encoder.liq", "station.liq"):
            mode = stat.S_IMODE((station_etc / name).stat().st_mode)
            assert mode == 0o660 and (mode & 0o060) == 0o060

        # Emulate the station's group access: directory has no write (0550 is
        # at least as strict as 0750 for a non-owner group member), while the
        # existing group-writable include files can still be overwritten.
        os.chmod(station_etc, 0o550)
        encoder = station_etc / "encoder.liq"
        station = station_etc / "station.liq"
        encoder_inode = encoder.stat().st_ino
        station_inode = station.stat().st_ino
        write_existing_text_in_place(encoder, "encoder_bitrate = 192\n")
        write_existing_text_in_place(station, 'station_name = "Updated"\n')
        assert encoder.read_text(encoding="utf-8") == "encoder_bitrate = 192\n"
        assert station.read_text(encoding="utf-8") == 'station_name = "Updated"\n'
        assert encoder.stat().st_ino == encoder_inode
        assert station.stat().st_ino == station_inode
        assert stat.S_IMODE(encoder.stat().st_mode) == 0o660
        assert stat.S_IMODE(station.stat().st_mode) == 0o660
        # No temp files were created in the directory.
        assert sorted(path.name for path in station_etc.iterdir()) == [
            "encoder.liq",
            "env",
            "liquidsoap.env.liq",
            "liquidsoap.liq",
            "station.liq",
        ]
        # Replacing/creating another entry in the protected directory fails.
        with pytest.raises(PermissionError):
            (station_etc / "temp.tmp").write_text("x", encoding="utf-8")
        with pytest.raises(PermissionError):
            os.replace(encoder, station_etc / "env")
        os.chmod(station_etc, 0o750)

        # Missing/symlinked include targets are rejected, never created/followed.
        encoder.unlink()
        with pytest.raises(FileNotFoundError):
            write_existing_text_in_place(encoder, "encoder_bitrate = 128\n")
        assert not encoder.exists()
        outside = tmp_path / "outside.liq"
        outside.write_text("keep\n", encoding="utf-8")
        encoder.symlink_to(outside)
        with pytest.raises(OSError):
            write_existing_text_in_place(encoder, "encoder_bitrate = 128\n")
        assert outside.read_text(encoding="utf-8") == "keep\n"
    finally:
        os.chmod(station_etc, 0o750)

def _find_icecast2() -> Path | None:
    override = os.environ.get("ICECAST2_BIN")
    if override:
        candidate = Path(override)
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return candidate
    found = shutil.which("icecast2")
    return Path(found) if found else None


def test_real_icecast_mount_source_credentials_are_isolated(tmp_path):
    icecast = _find_icecast2()
    if icecast is None:
        pytest.skip("icecast2 binary is not available")
    sys.path.insert(0, str(DEPLOY))
    icecast_config = _load_module("icecast_config_isolation", ICECAST_CONFIG)
    template = (DEPLOY / "icecast.xml.template").read_text()
    station_a = "st_aaaaaaaaaaaa"
    station_b = "st_bbbbbbbbbbbb"
    password_a = "a" * 48
    password_b = "b" * 48
    global_password = "g" * 48
    mounts = [
        icecast_config.render_mount(station_a, f"vd-{station_a}", password_a),
        icecast_config.render_mount(station_b, f"vd-{station_b}", password_b),
    ]
    config = icecast_config.render_config(
        template,
        admin_password="admin-secret-for-test",
        source_password=global_password,
        relay_password="relay-secret-for-test",
        mounts=mounts,
    )
    probe = socket.socket()
    probe.bind(("127.0.0.1", 0))
    port = probe.getsockname()[1]
    probe.close()
    log_dir = tmp_path / "icecast-logs"
    log_dir.mkdir()
    web_dir = tmp_path / "web"
    admin_dir = tmp_path / "admin"
    web_dir.mkdir()
    admin_dir.mkdir()
    config = config.replace("<port>8101</port>", f"<port>{port}</port>")
    config = config.replace("/var/log/vanilla-dream-radio/icecast", str(log_dir))
    config = config.replace("/run/vanilla-dream-radio/icecast/icecast.pid", str(tmp_path / "icecast.pid"))
    config = config.replace("/usr/share/icecast2/web", str(web_dir))
    config = config.replace("/usr/share/icecast2/admin", str(admin_dir))
    config = config.replace("/usr/share/icecast2", str(tmp_path))
    config_path = tmp_path / "icecast.xml"
    config_path.write_text(config, encoding="utf-8")
    proc = subprocess.Popen(
        [str(icecast), "-c", str(config_path)],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        listening = False
        for _ in range(100):
            if proc.poll() is not None:
                break
            try:
                with socket.create_connection(("127.0.0.1", port), timeout=0.5):
                    listening = True
                    break
            except OSError:
                time.sleep(0.05)
        assert listening, "isolated icecast instance did not start"

        def source_status(mount: str, user: str, password: str) -> tuple[socket.socket, str]:
            client = socket.create_connection(("127.0.0.1", port), timeout=3)
            token = base64.b64encode(f"{user}:{password}".encode("utf-8")).decode("ascii")
            request = (
                f"SOURCE {mount} HTTP/1.0\r\n"
                f"Authorization: Basic {token}\r\n"
                "Content-Type: audio/mpeg\r\n"
                "User-Agent: vd-test\r\n\r\n"
            ).encode("ascii")
            client.sendall(request + b"\xff\xfb\x90\x00" * 400)
            line = b""
            try:
                while b"\r\n" not in line:
                    chunk = client.recv(256)
                    if not chunk:
                        break
                    line += chunk
            except socket.timeout:
                line = b"TIMEOUT"
            return client, line.split(b"\r\n", 1)[0].decode("latin1")

        accepted: list[socket.socket] = []
        try:
            conn, status = source_status(f"/s-{station_a}.mp3", f"vd-{station_a}", password_a)
            accepted.append(conn)
            assert "200" in status
            # Station A credentials cannot publish to stopped station B.
            conn, status = source_status(f"/s-{station_b}.mp3", f"vd-{station_a}", password_a)
            conn.close()
            assert "401" in status
            # Cross-mount/wrong-password and unlisted mount are rejected.
            conn, status = source_status(f"/s-{station_a}.mp3", f"vd-{station_a}", password_b)
            conn.close()
            assert "401" in status
            conn, status = source_status("/s-st_cccccccccccc.mp3", f"vd-{station_a}", password_a)
            conn.close()
            assert "401" in status
            # Global fallback secret cannot publish onto an explicit station mount.
            conn, status = source_status(f"/s-{station_a}.mp3", "source", global_password)
            conn.close()
            assert "401" in status
            # Station B still works with its own credentials.
            conn, status = source_status(f"/s-{station_b}.mp3", f"vd-{station_b}", password_b)
            accepted.append(conn)
            assert "200" in status
        finally:
            for conn in accepted:
                conn.close()
    finally:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=5)


def test_stationctl_deprovision_removes_mount_and_sighups_icecast_not_restart(tmp_path):
    bash = _bash()
    if bash is None:
        pytest.skip("bash is not available")
    env_file = _make_platform_env(tmp_path)
    etc = env_file.parent
    log = tmp_path / "systemctl.log"
    fake = tmp_path / "fake-systemctl"
    fake.write_text(
        "#!/usr/bin/env bash\n"
        f"printf '%s\\n' \"$*\" >> {_posix(log)!r}\n"
        "case \"$1\" in is-active) echo active; exit 0;; esac\n"
        "exit 0\n",
        encoding="utf-8",
    )
    os.chmod(fake, 0o755)
    env = {
        **os.environ,
        "VDR_PREFIX": str(tmp_path),
        "VDR_SYSTEMCTL": str(fake),
        "VDR_PYTHON": sys.executable,
        "VDR_RELEASE_DIR": str(ROOT),
    }
    first = "st_0123456789ab"
    second = "st_0123456789cd"
    for sid, slug, port in ((first, "radio-one", 8201), (second, "radio-two", 8202)):
        result = _run(
            [bash, STATIONCTL, "provision", sid, slug, str(port), f"Radio {sid}"],
            env=env,
        )
        assert result.returncode == 0, result.stderr
    xml_path = etc / "icecast.xml"
    xml_before = xml_path.read_text(encoding="utf-8")
    assert f"/s-{first}.mp3" in xml_before and f"/s-{second}.mp3" in xml_before

    log.write_text("", encoding="utf-8")
    result = _run([bash, STATIONCTL, "deprovision", first], env=env)
    assert result.returncode == 0, result.stderr
    station_root = tmp_path / "srv" / "vanilla-dream-radio" / "stations"
    assert not (station_root / first).exists()
    assert not (etc / "stations" / first).exists()
    xml_after = xml_path.read_text(encoding="utf-8")
    assert f"/s-{first}.mp3" not in xml_after
    assert f"/s-{second}.mp3" in xml_after
    lines = [line for line in log.read_text().splitlines() if line]
    assert "kill -s HUP vanilla-dream-radio-icecast.service" in lines
    assert not any("restart" in line and "icecast" in line for line in lines)
    assert not any("stop vanilla-dream-radio-icecast.service" in line for line in lines)


def test_stationctl_deprovision_and_stop_deleting_propagate_cleanup_failure(tmp_path):
    bash = _bash()
    if bash is None:
        pytest.skip("bash is not available")
    env_file = _make_platform_env(tmp_path)
    etc = env_file.parent
    log = tmp_path / "systemctl.log"
    fake = tmp_path / "fake-systemctl"

    def write_fake(*, fail_hup: bool) -> None:
        fake.write_text(
            "#!/usr/bin/env bash\n"
            f"printf '%s\\n' \"$*\" >> {_posix(log)!r}\n"
            + (
                'if [[ "$*" == *"kill -s HUP"* ]]; then exit 1; fi\n'
                if fail_hup
                else ""
            )
            + "case \"$1\" in is-active) echo active; exit 0;; esac\n"
            "exit 0\n",
            encoding="utf-8",
        )
        os.chmod(fake, 0o755)

    write_fake(fail_hup=False)
    env = {
        **os.environ,
        "VDR_PREFIX": str(tmp_path),
        "VDR_SYSTEMCTL": str(fake),
        "VDR_PYTHON": sys.executable,
        "VDR_RELEASE_DIR": str(ROOT),
    }
    station_id = "st_0123456789ef"
    result = _run(
        [bash, STATIONCTL, "provision", station_id, "radio-fail", "8201", "Fail Radio"],
        env=env,
    )
    assert result.returncode == 0, result.stderr
    xml_path = etc / "icecast.xml"
    assert f"/s-{station_id}.mp3" in xml_path.read_text(encoding="utf-8")

    # HUP failure must fail deprovision (no swallowed remove error). The XML
    # file was rendered before the failed reload; a retry still SIGHUPs.
    write_fake(fail_hup=True)
    log.write_text("", encoding="utf-8")
    failed = _run([bash, STATIONCTL, "deprovision", station_id], env=env)
    assert failed.returncode != 0, failed.stdout
    assert "kill -s HUP vanilla-dream-radio-icecast.service" in log.read_text()
    assert f"/s-{station_id}.mp3" not in xml_path.read_text(encoding="utf-8")

    write_fake(fail_hup=False)
    log.write_text("", encoding="utf-8")
    retried = _run([bash, STATIONCTL, "deprovision", station_id], env=env)
    assert retried.returncode == 0, retried.stderr
    assert "kill -s HUP vanilla-dream-radio-icecast.service" in log.read_text()

    # The stop branch for a deleting station must also propagate removal
    # failure instead of `|| true`.
    other = "st_0123456789aa"
    result = _run(
        [bash, STATIONCTL, "provision", other, "radio-stop-fail", "8202", "Stop Fail"],
        env=env,
    )
    assert result.returncode == 0, result.stderr
    state = tmp_path / "var" / "lib" / "vanilla-dream-radio"
    db_path = state / "platform.db"
    conn = sqlite3.connect(db_path)
    conn.execute(
        "CREATE TABLE IF NOT EXISTS stations(id TEXT PRIMARY KEY, deleting INTEGER NOT NULL DEFAULT 0)"
    )
    conn.execute("INSERT OR REPLACE INTO stations VALUES(?, 1)", (other,))
    conn.commit()
    conn.close()
    write_fake(fail_hup=True)
    log.write_text("", encoding="utf-8")
    stop_failed = _run([bash, STATIONCTL, "stop", other], env=env)
    assert stop_failed.returncode != 0, stop_failed.stdout
    assert "kill -s HUP vanilla-dream-radio-icecast.service" in log.read_text()


def test_provision_worker_deprovision_removes_mount_and_sighups_icecast(tmp_path):
    proc, sock, log, station_root = _start_worker(tmp_path)
    try:
        token = _worker_token()
        station_id = "st_0123456789ab"
        provisioned = _call_worker(
            sock,
            {
                "token": token,
                "action": "provision",
                "station_id": station_id,
                "slug": "radio-remove",
                "port": 8201,
                "name": "Radio Remove",
            },
        )
        assert provisioned["ok"] is True, provisioned
        etc = tmp_path / "etc" / "vanilla-dream-radio"
        xml_path = etc / "icecast.xml"
        assert f"/s-{station_id}.mp3" in xml_path.read_text(encoding="utf-8")
        log.write_text("", encoding="utf-8")
        removed = _call_worker(
            sock,
            {
                "token": token,
                "action": "deprovision",
                "station_id": station_id,
            },
        )
        assert removed["ok"] is True and removed["code"] == "ok", removed
        assert not (station_root / station_id).exists()
        assert not (etc / "stations" / station_id).exists()
        assert f"/s-{station_id}.mp3" not in xml_path.read_text(encoding="utf-8")
        lines = [line for line in log.read_text().splitlines() if line]
        assert "kill -s HUP vanilla-dream-radio-icecast.service" in lines
        assert not any("restart" in line and "icecast" in line for line in lines)
    finally:
        stderr = _stop_worker(proc)
        _cleanup_worker_socket(sock)
    assert "deprovision" in stderr


# ---------------------------------------------------------------------------
# VD-RADIO-RUNTIME-13: worker stop/start guard + stationctl desired sync
# ---------------------------------------------------------------------------


def _runtime13_stationctl_prefix(tmp_path: Path, station_id: str) -> dict:
    bash = _bash()
    if bash is None:
        pytest.skip("bash is not available")
    etc = tmp_path / "etc" / "vanilla-dream-radio"
    env_file = etc / "env"
    etc.mkdir(parents=True)
    state = tmp_path / "var" / "lib" / "vanilla-dream-radio"
    state.mkdir(parents=True)
    secret = state / "platform.secret"
    secret.write_bytes(TEST_PLATFORM_SECRET)
    os.chmod(secret, 0o600)
    env_file.write_text(
        "VD_PUBLIC_BASE_URL=https://vanilla-dream.cc.cd\n"
        "VD_PLATFORM_DB=" + str(state / "platform.db") + "\n"
        "VD_INTERNAL_TOKEN=platform-token\n"
        "VD_ICECAST_ADMIN_PASSWORD=admin-secret\n",
        encoding="utf-8",
    )
    station_root = tmp_path / "srv" / "vanilla-dream-radio" / "stations"
    station_dir = station_root / station_id
    station_dir.mkdir(parents=True)
    (station_dir / "station.json").write_text(
        json.dumps(
            {
                "id": station_id,
                "slug": "runtime13-radio",
                "name": "Runtime 13",
                "description": "Desc",
                "genre": "Rock",
                "port": 8201,
            }
        ),
        encoding="utf-8",
    )
    db_path = station_dir / "app.db"
    conn = sqlite3.connect(db_path)
    try:
        conn.execute(
            "CREATE TABLE settings(key TEXT PRIMARY KEY, value TEXT)"
        )
        conn.commit()
    finally:
        conn.close()
    base_env = {
        **os.environ,
        "VDR_PREFIX": str(tmp_path),
        "VDR_SYSTEMCTL": str(tmp_path / "fake-systemctl"),
        "VDR_PYTHON": sys.executable,
        "VDR_RELEASE_DIR": str(ROOT),
    }
    return {
        "bash": bash,
        "etc": etc,
        "state": state,
        "station_root": station_root,
        "station_dir": station_dir,
        "db_path": db_path,
        "env": base_env,
    }


def _runtime13_write_fake_systemctl(
    path: Path,
    log: Path,
    *,
    fail_actions: str = "",
    disable_fail_state: str = "",
    on_disable: str = "",
) -> None:
    body = "#!/usr/bin/env bash\n"
    body += f"printf '%s\\n' \"$*\" >> {_posix(log)!r}\n"
    if on_disable:
        body += on_disable
    body += "case \"$1\" in is-active)\n"
    if disable_fail_state:
        body += f"  if [[ -f {_posix(path.parent / 'disable-failed')!r} ]]; then echo {disable_fail_state}; exit 3; fi\n"
    body += "  echo active; exit 0;;\n"
    body += "esac\n"
    if fail_actions:
        body += (
            "if [[ -f "
            + _posix(path.parent / "fail-actions")
            + " ]] && grep -qx \"$1:$2\" "
            + _posix(path.parent / "fail-actions")
            + "; then exit 1; fi\n"
        )
    body += "exit 0\n"
    path.write_text(body, encoding="utf-8")
    os.chmod(path, 0o755)


def _settings_map(db_path: Path) -> dict:
    conn = sqlite3.connect(db_path)
    try:
        return dict(conn.execute("SELECT key, value FROM settings").fetchall())
    finally:
        conn.close()


def test_provision_worker_engine_guard_requires_desired_playing(tmp_path):
    proc, sock, log, station_root = _start_worker(tmp_path)
    try:
        token = _worker_token()
        station_id = "st_0123456789ab"
        station_dir = station_root / station_id
        station_dir.mkdir(parents=True)
        db_path = station_dir / "app.db"
        conn = sqlite3.connect(db_path)
        try:
            conn.execute("CREATE TABLE settings(key TEXT PRIMARY KEY, value TEXT)")
            conn.execute(
                "INSERT INTO settings(key, value) VALUES('desired_state', 'stopped')"
            )
            conn.commit()
        finally:
            conn.close()

        rejected_start = _call_worker(
            sock,
            {"token": token, "action": "start_engine", "station_id": station_id},
        )
        assert rejected_start["ok"] is False
        assert rejected_start["code"] == "station_stopped"
        rejected_restart = _call_worker(
            sock,
            {"token": token, "action": "restart_engine", "station_id": station_id},
        )
        assert rejected_restart["ok"] is False
        assert rejected_restart["code"] == "station_stopped"
        assert not log.exists()

        # Stopping flag also blocks start/restart; stop_engine stays allowed.
        conn = sqlite3.connect(db_path)
        try:
            conn.execute(
                "UPDATE settings SET value='playing' WHERE key='desired_state'"
            )
            conn.execute(
                "INSERT INTO settings(key, value) VALUES('_stopping', '1')"
            )
            conn.commit()
        finally:
            conn.close()
        stopping = _call_worker(
            sock,
            {"token": token, "action": "start_engine", "station_id": station_id},
        )
        assert stopping["ok"] is False and stopping["code"] == "station_stopped"
        assert not log.exists()

        allowed_stop = _call_worker(
            sock,
            {"token": token, "action": "stop_engine", "station_id": station_id},
        )
        assert allowed_stop["ok"] is True
        assert f"stop vanilla-dream-radio-liquidsoap@{station_id}.service" in log.read_text().splitlines()

        # Desired playing without stopping allows start_engine/restart_engine.
        conn = sqlite3.connect(db_path)
        try:
            conn.execute("UPDATE settings SET value='playing' WHERE key='desired_state'")
            conn.execute("DELETE FROM settings WHERE key='_stopping'")
            conn.commit()
        finally:
            conn.close()
        log.unlink(missing_ok=True)
        started = _call_worker(
            sock,
            {"token": token, "action": "start_engine", "station_id": station_id},
        )
        assert started["ok"] is True
        restarted = _call_worker(
            sock,
            {"token": token, "action": "restart_engine", "station_id": station_id},
        )
        assert restarted["ok"] is True
        lines = log.read_text().splitlines()
        assert f"start vanilla-dream-radio-liquidsoap@{station_id}.service" in lines
        assert f"restart vanilla-dream-radio-liquidsoap@{station_id}.service" in lines
        # Read-only guard never creates root-owned WAL/SHM sidecars.
        assert not db_path.with_name("app.db-wal").exists()
        assert not db_path.with_name("app.db-shm").exists()
    finally:
        _stop_worker(proc)
        _cleanup_worker_socket(sock)


def test_stationctl_mark_desired_clears_stale_flags_and_orders_stop(tmp_path):
    station_id = "st_0123456789ab"
    setup = _runtime13_stationctl_prefix(tmp_path, station_id)
    db_path = setup["db_path"]
    log = tmp_path / "systemctl.log"
    fake = tmp_path / "fake-systemctl"
    _runtime13_write_fake_systemctl(fake, log)

    stale_playing = {
        "_engine_suspect_since": "2026-12-15T09:00:00Z",
        "_engine_recovery_blocked": "1",
        "_engine_recovery_attempts": "2",
        "_engine_failures": "[]",
        "engine_last_error": "old",
        "_engine_last_error_id": "err_old",
        "_engine_last_error_correlation_id": "req_old",
        "_engine_sync_error": "old",
        "_platform_bitrate_restart_required": "1",
        "_stopping": "1",
        "_engine_start_at": "old",
        "_engine_start_synced": "0",
        "_engine_audio_state": "0",
        "_engine_audio_checked_at": "old",
        "_sync_warned": "1",
        "_last_auto_start": "old",
        "_engine_active_since": "old",
    }
    conn = sqlite3.connect(db_path)
    try:
        conn.execute(
            "INSERT INTO settings(key, value) VALUES('desired_state', 'stopped') "
            "ON CONFLICT(key) DO UPDATE SET value='stopped'"
        )
        for key, value in stale_playing.items():
            conn.execute(
                "INSERT INTO settings(key, value) VALUES(?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (key, value),
            )
        conn.commit()
    finally:
        conn.close()

    result = _run(
        [setup["bash"], STATIONCTL, "start", station_id],
        env=setup["env"],
    )
    assert result.returncode == 0, result.stderr
    values = _settings_map(db_path)
    assert values["desired_state"] == "playing"
    for key in stale_playing:
        assert key not in values, key

    # Stop must clear active/sync/bitrate/restart flags and mark desired
    # stopped + _stopping BEFORE the engine/disable command runs.
    stop_stale = {
        "_engine_active_since": "old",
        "_engine_start_at": "old",
        "_engine_start_synced": "1",
        "_engine_sync_error": "old",
        "_platform_bitrate_restart_required": "1",
        "_engine_suspect_since": "old",
        "_engine_recovery_blocked": "1",
        "_engine_recovery_attempts": "2",
        "_engine_failures": "[]",
        "_engine_audio_state": "1",
        "_engine_audio_checked_at": "old",
        "_sync_warned": "1",
        "_last_auto_start": "old",
    }
    conn = sqlite3.connect(db_path)
    try:
        for key, value in stop_stale.items():
            conn.execute(
                "INSERT INTO settings(key, value) VALUES(?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (key, value),
            )
        conn.commit()
    finally:
        conn.close()
    order_file = tmp_path / "stop-order.log"
    check_script = (
        f"{_posix(setup['env']['VDR_PYTHON'])} - {_posix(db_path)!r} "
        f"{_posix(order_file)!r} <<'PYCODE'\n"
        "import sqlite3, sys\n"
        "conn = sqlite3.connect(sys.argv[1])\n"
        "rows = dict(conn.execute(\"SELECT key, value FROM settings WHERE key IN "
        "('desired_state','_stopping')\").fetchall())\n"
        "with open(sys.argv[2], 'a', encoding='utf-8') as f:\n"
        "    f.write(f\"{rows.get('desired_state','')}|{rows.get('_stopping','')}\\n\")\n"
        "PYCODE\n"
    )
    on_disable = (
        "if [[ \"$1\" == \"disable\" ]]; then\n"
        + check_script
        + "fi\n"
    )
    _runtime13_write_fake_systemctl(fake, log, on_disable=on_disable)
    stopped = _run(
        [setup["bash"], STATIONCTL, "stop", station_id],
        env=setup["env"],
    )
    assert stopped.returncode == 0, stopped.stderr
    assert order_file.read_text(encoding="utf-8").strip() == "stopped|1"
    values = _settings_map(db_path)
    assert values["desired_state"] == "stopped"
    assert values["_stopping"] == "1"
    for key in stop_stale:
        assert key not in values, key


def test_stationctl_restores_previous_desired_on_engine_failure(tmp_path):
    station_id = "st_0123456789ac"
    setup = _runtime13_stationctl_prefix(tmp_path, station_id)
    db_path = setup["db_path"]
    log = tmp_path / "systemctl.log"
    fake = tmp_path / "fake-systemctl"
    fail_file = tmp_path / "fail-actions"
    _runtime13_write_fake_systemctl(fake, log, fail_actions=True)

    def seed(values):
        conn = sqlite3.connect(db_path)
        try:
            conn.execute("DELETE FROM settings")
            for key, value in values.items():
                conn.execute(
                    "INSERT INTO settings(key, value) VALUES(?, ?)", (key, value)
                )
            conn.commit()
        finally:
            conn.close()

    def failed_start_state():
        return {
            "desired_state": "stopped",
            "_stopping": "1",
            "_engine_suspect_since": "2026-12-15T09:00:00Z",
            "_engine_recovery_blocked": "1",
            "_engine_recovery_attempts": "2",
            "_last_engine_recovery": "2026-12-15T08:50:00Z",
            "_engine_failures": '["2026-12-15T08:55:00Z"]',
            "engine_last_error": "previous start error",
            "_engine_last_error_id": "err_prev_start",
            "_engine_last_error_correlation_id": "corr_prev_start",
            "_engine_sync_error": "previous sync error",
            "_platform_bitrate_restart_required": "1",
            "_engine_start_at": "2026-12-15T08:00:00Z",
            "_engine_start_synced": "0",
            "_engine_audio_checked_at": "2026-12-15T08:01:00Z",
            "_sync_warned": "1",
            "_last_auto_start": "2026-12-15T08:02:00Z",
            "_engine_active_since": "2026-12-15T08:03:00Z",
            "station_name": "Keep me",
        }

    start_state = failed_start_state()
    seed(start_state)
    fail_file.write_text("start:vanilla-dream-radio-liquidsoap@" + station_id + ".service\n")
    failed_start = _run(
        [setup["bash"], STATIONCTL, "start", station_id],
        env=setup["env"],
    )
    assert failed_start.returncode != 0
    values = _settings_map(db_path)
    for key, value in start_state.items():
        assert values.get(key) == value, key
    # A key absent from the snapshot stays absent after restore.
    assert "_engine_audio_state" not in values

    # Restart failure restores the previous desired playing state and all
    # modified flags/error identifiers exactly.
    restart_state = {
        "desired_state": "playing",
        "_engine_suspect_since": "2026-12-15T09:10:00Z",
        "_engine_recovery_blocked": "1",
        "_engine_recovery_attempts": "1",
        "_last_engine_recovery": "2026-12-15T09:00:00Z",
        "_engine_failures": '["2026-12-15T09:05:00Z"]',
        "engine_last_error": "previous restart error",
        "_engine_last_error_id": "err_prev_restart",
        "_engine_last_error_correlation_id": "corr_prev_restart",
        "_engine_sync_error": "restart sync error",
        "_platform_bitrate_restart_required": "1",
        "_engine_start_at": "2026-12-15T09:11:00Z",
        "_engine_start_synced": "0",
        "_engine_audio_state": "1",
        "_engine_audio_checked_at": "2026-12-15T09:12:00Z",
        "_sync_warned": "1",
        "_last_auto_start": "2026-12-15T09:13:00Z",
        "_engine_active_since": "2026-12-15T09:14:00Z",
    }
    seed(restart_state)
    fail_file.write_text(
        "restart:vanilla-dream-radio-liquidsoap@" + station_id + ".service\n"
    )
    failed_restart = _run(
        [setup["bash"], STATIONCTL, "restart", station_id],
        env=setup["env"],
    )
    assert failed_restart.returncode != 0
    values = _settings_map(db_path)
    assert "_stopping" not in values
    for key, value in restart_state.items():
        assert values.get(key) == value, key

    # Stop failure: desired stays playing, _stopping is removed and all
    # cleared flags/error fields are restored exactly.
    stop_failure_state = dict(restart_state)
    seed(stop_failure_state)
    fail_file.write_text("disable:--now\n")
    failed_stop = _run(
        [setup["bash"], STATIONCTL, "stop", station_id],
        env=setup["env"],
    )
    assert failed_stop.returncode != 0
    values = _settings_map(db_path)
    assert "_stopping" not in values
    for key, value in stop_failure_state.items():
        assert values.get(key) == value, key

    # A unit that is already inactive/failed counts as a successful stop and
    # still marks desired stopped plus _stopping (and clears stale flags).
    seed(
        {
            "desired_state": "playing",
            "_engine_active_since": "old",
            "_platform_bitrate_restart_required": "1",
            "_engine_failures": "[]",
            "_engine_sync_error": "old",
            "engine_last_error": "kept on stop",
        }
    )
    fail_file.write_text("disable:--now\n")
    failed_marker = tmp_path / "disable-failed"
    failed_marker.write_text("1")
    # is-active is called as `is-active <unit>`; the inline helper answers
    # inactive when the failure marker exists.
    _runtime13_write_fake_systemctl(
        fake, log, fail_actions=True, disable_fail_state="inactive"
    )
    failed_marker = tmp_path / "disable-failed"
    failed_marker.write_text("1")
    stopped = _run(
        [setup["bash"], STATIONCTL, "stop", station_id],
        env=setup["env"],
    )
    assert stopped.returncode == 0, stopped.stderr
    values = _settings_map(db_path)
    assert values["desired_state"] == "stopped"
    assert values["_stopping"] == "1"
    for key in (
        "_engine_active_since",
        "_platform_bitrate_restart_required",
        "_engine_failures",
        "_engine_sync_error",
    ):
        assert key not in values, key
