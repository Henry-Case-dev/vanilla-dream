"""PERM-01: the application tree stays root-owned and non-writable.

`/opt/vanilla-dream-radio` is code, not user data. A Windows-built frontend
artifact (bsdtar records 0777/0666 for every entry), restored verbatim by GNU
tar as root and preserved by `rsync -a`, used to leave `frontend-dist` world
writable; a legacy manual `chmod -R 777` could do the same for the whole tree.
These tests pin the shared policy, its wiring into both deploy scripts and the
fact that it preserves executable bits and never follows symlinks or touches
deploy scratch directories that contain /etc snapshots.
"""

from __future__ import annotations

import os
import re
import shutil
import sqlite3
import stat
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
DEPLOY = ROOT / "deploy"
INSTALL = DEPLOY / "install.sh"
UPDATE = DEPLOY / "update.sh"
PERMISSIONS = DEPLOY / "permissions.sh"


@pytest.mark.skipif(os.name != 'posix', reason='Linux deployment')
def test_radio_config_migration_and_engine_writes(tmp_path):
    from app.util import atomic_write_text

    for script in (INSTALL, UPDATE):
        text = script.read_text()
        assert 'vdr_secure_config "$ETC_DIR" "$RADIO_GROUP"' in text
        assert 'radio_env.py' in text and 'set -a' not in text
    unit = (DEPLOY / 'systemd/vanilla-dream-radio-api.service').read_text()
    writable = next(line for line in unit.splitlines() if line.startswith('ReadWritePaths=')).split()
    # The 2.0.0 gateway does not write station config files; it accesses the
    # isolated station data tree via the shared vdradio group for backups and
    # restore. Each station backend can update only its own /etc files.
    assert {path for path in writable if path.startswith('/etc/')} == set()
    assert '/srv/vanilla-dream-radio/stations' in writable
    assert '/opt/vanilla-dream-radio' not in ' '.join(writable)
    station_unit = (DEPLOY / 'systemd/vanilla-dream-radio-station@.service').read_text()
    station_writable = next(
        line for line in station_unit.splitlines() if line.startswith('ReadWritePaths=')
    ).split()
    assert {
        path for path in station_writable if path.startswith('/etc/')
    } == {
        '/etc/vanilla-dream-radio/stations/%i/encoder.liq',
        '/etc/vanilla-dream-radio/stations/%i/station.liq',
    }
    # The harness runs unprivileged. Check the requested owner and real mode changes separately.
    script = '''source "$1"
chown() { [[ $1 == root:vdradio ]]; }
vdr_secure_config "$2" vdradio
'''
    def apply():
        return subprocess.run(['bash', '-c', script, '_', PERMISSIONS, tmp_path]).returncode

    tmp_path.chmod(0o770)
    for name in ('env', 'icecast.xml', 'station.liq', 'encoder.liq'):
        (tmp_path / name).write_text('original')
    assert apply() == apply() == 0
    assert stat.S_IMODE(tmp_path.stat().st_mode) == 0o750
    for file in tmp_path.iterdir():
        assert file.read_text() == 'original'
        assert stat.S_IMODE(file.stat().st_mode) == (0o660 if file.suffix == '.liq' else 0o640)
    tmp_path.chmod(0o550)
    try:
        for file in tmp_path.glob('*.liq'):
            atomic_write_text(file, 'updated')
            assert file.read_text() == 'updated'
    finally:
        tmp_path.chmod(0o750)
    (tmp_path / 'env').unlink()
    (tmp_path / 'env').symlink_to('encoder.liq')
    assert apply() != 0
    (tmp_path / 'env').unlink()
    os.link(tmp_path / 'encoder.liq', tmp_path / 'env')
    assert apply() != 0


@pytest.mark.skipif(os.name != 'posix', reason='Linux deployment')
def test_reinstall_preserves_station_and_reads_environment_as_data(tmp_path):
    env = tmp_path / 'env'
    marker = tmp_path / 'executed'
    db = tmp_path / 'app.db'
    env.write_text(f'''VD_DB_PATH={db}
VD_INTERNAL_TOKEN=sample
VD_ICECAST_ADMIN_PASSWORD="a&$(touch {marker})"
VD_PUBLIC_BASE_URL=https://vanilladream.duckdns.org
VD_DNS_PROVIDERS='[{{"name":"Example DNS", "servers":[]}}]'
VD_MUSIC_DIR={tmp_path}/music
VD_COVER_DIR={tmp_path}/covers
VD_ENGINE_DIR={tmp_path}/run
VD_LOG_DIR={tmp_path}/log
VD_EXPORT_DIR={tmp_path}/exports
VD_PLAYLIST_COVER_DIR={tmp_path}/playlists
VD_PENDING_DIR={tmp_path}/pending
''')
    helper = [sys.executable, '-IB', DEPLOY / 'radio_env.py', env]
    provision = helper + ['install', ROOT / 'radio/icecast.xml.template', tmp_path / 'run']
    subprocess.run(provision, check=True)
    xml = tmp_path / 'icecast.xml'
    assert 'a&amp;$(touch ' in xml.read_text()
    snapshot = [path.read_bytes() for path in (xml, tmp_path / 'liquidsoap.env.liq')]
    subprocess.run(provision, check=True)
    assert snapshot == [path.read_bytes() for path in (xml, tmp_path / 'liquidsoap.env.liq')]
    metadata = INSTALL.read_text().split("<<'PY'\n")[-1].split('\nPY\n')[0]
    for expected in ('stopped', 'playing'):
        subprocess.run(helper + ['cli', 'init-db'], cwd=ROOT / 'backend', check=True)
        result = subprocess.run([sys.executable, '-', db, xml, str(DEPLOY)], input=metadata, text=True,
                                check=True, capture_output=True)
        print(result.stdout)
        assert f'desired_state={expected}' in result.stdout
        with sqlite3.connect(db) as conn:
            assert conn.execute("SELECT value FROM settings WHERE key='desired_state'").fetchone() == (expected,)
            conn.execute("UPDATE settings SET value='playing' WHERE key='desired_state'")
        conn.close()
    env.write_text(f'touch {marker}\n')
    bad = subprocess.run(helper, capture_output=True, text=True)
    print(bad.stderr)
    assert bad.returncode and 'line 1' in bad.stderr and str(marker) not in bad.stderr
    assert not marker.exists()


def _bash() -> str | None:
    candidates = [
        r"C:\Program Files\Git\bin\bash.exe",
        "/bin/bash",
        shutil.which("bash"),
    ]
    for candidate in candidates:
        if candidate and Path(candidate).exists():
            return str(candidate)
    return None


def _posix(bash: str, path: Path) -> str:
    if os.name == "posix":
        return str(path)
    converted = subprocess.run(
        [bash, "-lc", f"cygpath -u {str(path)!r}"],
        capture_output=True,
        text=True,
        timeout=30,
    )
    return converted.stdout.strip() or str(path).replace("\\", "/")


def _mode(path: Path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


def _scripts() -> list[Path]:
    return sorted(path for path in DEPLOY.glob("*.sh") if path.is_file())


def test_deploy_scripts_have_valid_bash_syntax():
    bash = _bash()
    if bash is None:
        pytest.skip("bash is not available")
    for script in (INSTALL, UPDATE, PERMISSIONS):
        result = subprocess.run(
            [bash, "-n", str(script)],
            capture_output=True,
            text=True,
            timeout=30,
        )
        assert result.returncode == 0, (script, result.stderr)


def test_no_recursive_chmod_can_reintroduce_world_writable_tree():
    for script in _scripts():
        text = script.read_text(encoding="utf-8")
        # Ignore comments: the policy file deliberately names the forbidden
        # forms when explaining why they are not used.
        code = "\n".join(line.split("#", 1)[0] for line in text.splitlines())
        assert not re.search(r"\bchmod\s+(?:-R|--recursive)\b", code), script
        assert not re.search(r"\bchmod\s+0?777\b", code), script


def test_frontend_artifact_never_restores_archive_permissions():
    text = UPDATE.read_text(encoding="utf-8")
    assert (
        'tar -xzf "$FRONTEND" -C "$FRONTEND_STAGE" '
        "--no-same-permissions --no-same-owner"
    ) in text
    assert "tar -xzf \"$FRONTEND\" -C \"$FRONTEND_STAGE\"\n" not in text
    assert 'vdr_harden_tree "$FRONTEND_ROOT"' in text


def test_shared_policy_is_sourced_by_install_and_update():
    for script in (INSTALL, UPDATE):
        text = script.read_text(encoding="utf-8")
        assert '. "$SCRIPT_DIR/permissions.sh"' in text, script
        assert "vdr_harden_app_layout" in text, script

    policy = PERMISSIONS.read_text(encoding="utf-8")
    assert "chmod a+rX,go-w {} +" in policy
    assert 'chown -R root:root "$root"' in policy
    assert "chown -h root:root" in policy
    assert "! -L \"$root\"" in policy
    assert "! -L \"$dir\"" in policy


def test_update_repairs_existing_tree_before_staging_and_after_frontend_copy():
    text = UPDATE.read_text(encoding="utf-8")
    layout = 'vdr_harden_app_layout "$APP_DIR"'
    assert text.count(layout) >= 2
    # One call is the --fix-permissions exit path, the other runs on every
    # deploy before the release/frontend are staged.
    assert text.index(layout) < text.index('[[ -n "$SHA" ]] || die')
    assert text.index(layout, text.index(layout) + 1) < text.index('log "Fetching $SHA"')
    assert text.index('vdr_harden_tree "$RELEASE_VENV"') < text.index(
        'log "Applying validated configuration"'
    )
    assert text.index('rsync -a --checksum --delete "$FRONTEND_ROOT"/ "$APP_DIR/frontend-dist"/') < text.index(
        'vdr_harden_tree "$APP_DIR/frontend-dist"'
    )
    assert text.index('vdr_harden_tree "$APP_DIR/frontend-dist"') < text.index(
        'log "Starting API"'
    )


def test_fix_permissions_mode_needs_no_sha_and_only_normalizes():
    text = UPDATE.read_text(encoding="utf-8")
    assert "--fix-permissions) FIX_PERMISSIONS=1; shift ;;" in text
    branch = text[text.index('if [[ "$FIX_PERMISSIONS" == "1" ]]') :]
    assert 'vdr_harden_app_layout "$APP_DIR"' in branch
    assert "exit 0" in branch
    assert text.index('if [[ "$FIX_PERMISSIONS" == "1" ]]') < text.index(
        '[[ -n "$SHA" ]] || die "--sha is required"'
    )
    # The repair path must not restart services or re-stage a release.
    repair = branch[: branch.index("exit 0")]
    assert "systemctl" not in repair
    assert "git clone" not in repair
    assert "rsync" not in repair


def test_install_applies_policy_to_release_and_virtualenv():
    text = INSTALL.read_text(encoding="utf-8")
    assert 'vdr_harden_app_layout "$APP_DIR"' in text
    assert 'vdr_harden_tree "$REL"' in text
    assert text.count('vdr_harden_app_layout "$APP_DIR"') >= 2


def test_units_cannot_write_the_application_tree():
    for unit in (
        "vanilla-dream-radio-api.service",
        "vanilla-dream-radio-liquidsoap.service",
    ):
        text = (DEPLOY / "systemd" / unit).read_text(encoding="utf-8")
        assert "ProtectSystem=strict" in text
        line = next(
            line for line in text.splitlines() if line.startswith("ReadWritePaths=")
        )
        assert "/opt/vanilla-dream-radio" not in line, unit
        assert "/opt" not in line, unit


def test_runbook_documents_policy_and_repair_command():
    text = (ROOT / "docs" / "RUNBOOK.md").read_text(encoding="utf-8")
    assert "--fix-permissions" in text
    assert "a+rX,go-w" in text
    assert "/opt/vanilla-dream-radio/frontend-dist" in text
    assert "`0755`" in text


# --- behavioural policy checks (POSIX mode bits only) ------------------------


POSIX_ONLY = pytest.mark.skipif(os.name != "posix", reason="POSIX mode bits")


def _build_hostile_tree(tmp_path: Path) -> tuple[Path, Path]:
    """A tree shaped like a Windows-built frontend plus a legacy 0777 install."""

    app = tmp_path / "app"
    release = app / "releases" / "sha"
    (release / "backend" / "app").mkdir(parents=True)
    (release / "deploy").mkdir()
    (release / "backend" / "app" / "db.py").write_text("SCHEMA_VERSION = 7\n")
    script = release / "deploy" / "update.sh"
    script.write_text("#!/usr/bin/env bash\n")
    os.chmod(script, 0o755)

    frontend = app / "frontend-dist"
    (frontend / "assets").mkdir(parents=True)
    (frontend / "index.html").write_text("<html></html>")
    (frontend / "assets" / "app.js").write_text("console.log(1)")
    assets = frontend / "assets" / "app-1.js"
    assets.write_text("x")

    venvs = app / "venvs" / "sha" / "bin"
    venvs.mkdir(parents=True)
    python = venvs / "python"
    python.write_text("#!/usr/bin/env bash\nexit 0\n")
    os.chmod(python, 0o755)
    (app / "venvs" / "sha" / "pyvenv.cfg").write_text("home = /usr/bin\n")

    (app / "venv").symlink_to(app / "venvs" / "sha", target_is_directory=True)
    (app / "current").symlink_to(release, target_is_directory=True)

    scratch = app / ".config-backup.test"
    scratch.mkdir()
    env_snapshot = scratch / "env"
    env_snapshot.write_text("VD_INTERNAL_TOKEN=placeholder\n")

    outside = tmp_path / "outside"
    outside.mkdir()
    (release / "escape").symlink_to(outside, target_is_directory=True)

    # Hostile modes: exactly what bsdtar/GNU tar produce from a Windows build.
    for path in (app, app / "releases", release, release / "backend", release / "backend" / "app", release / "deploy"):
        os.chmod(path, 0o777)
    for path in (release / "backend" / "app" / "db.py",):
        os.chmod(path, 0o666)
    os.chmod(frontend, 0o777)
    os.chmod(frontend / "assets", 0o777)
    os.chmod(frontend / "index.html", 0o666)
    os.chmod(frontend / "assets" / "app.js", 0o666)
    os.chmod(app / "venvs", 0o777)
    os.chmod(app / "venvs" / "sha", 0o777)
    os.chmod(app / "venvs" / "sha" / "bin", 0o777)
    os.chmod(app / "venvs" / "sha" / "pyvenv.cfg", 0o644)
    os.chmod(scratch, 0o700)
    os.chmod(env_snapshot, 0o600)
    os.chmod(outside, 0o777)
    return app, outside


def _run_layout(bash: str, app: Path) -> None:
    program = f"""
set -Eeuo pipefail
# CI runs unprivileged; ownership is checked by the static policy/install
# checks. Modes are what this test is about.
chown() {{ :; }}
. {_posix(bash, PERMISSIONS)!r}
vdr_harden_app_layout {_posix(bash, app)!r}
"""
    result = subprocess.run(
        [bash, "-s"], input=program, capture_output=True, text=True, timeout=60
    )
    assert result.returncode == 0, (result.stdout, result.stderr)


@POSIX_ONLY
def test_layout_removes_world_writable_modes_and_preserves_executables(tmp_path):
    bash = _bash()
    if bash is None:
        pytest.skip("bash is not available")
    app, outside = _build_hostile_tree(tmp_path)
    release = app / "releases" / "sha"

    _run_layout(bash, app)

    assert _mode(app) == 0o755
    assert _mode(app / "releases") == 0o755
    assert _mode(release) == 0o755
    assert _mode(release / "backend" / "app") == 0o755
    assert _mode(release / "backend" / "app" / "db.py") == 0o644
    # The deploy script must remain executable after a+rX,go-w.
    assert _mode(release / "deploy" / "update.sh") == 0o755
    assert _mode(app / "frontend-dist") == 0o755
    assert _mode(app / "frontend-dist" / "assets") == 0o755
    assert _mode(app / "frontend-dist" / "index.html") == 0o644
    assert _mode(app / "frontend-dist" / "assets" / "app.js") == 0o644
    assert _mode(app / "venvs" / "sha") == 0o755
    assert _mode(app / "venvs" / "sha" / "bin" / "python") == 0o755
    assert (app / "venvs" / "sha" / "bin" / "python").stat().st_mode & stat.S_IXUSR
    # Deploy scratch directories can contain /etc snapshots with secrets and
    # are not part of the code tree: they must be untouched.
    assert _mode(app / ".config-backup.test") == 0o700
    assert _mode(app / ".config-backup.test" / "env") == 0o600
    # Symlinks are kept and their targets are never chmod-ed through them.
    assert (app / "current").is_symlink()
    assert (app / "venv").is_symlink()
    assert (release / "escape").is_symlink()
    assert _mode(outside) == 0o777


@POSIX_ONLY
def test_layout_is_idempotent(tmp_path):
    bash = _bash()
    if bash is None:
        pytest.skip("bash is not available")
    app, _outside = _build_hostile_tree(tmp_path)

    _run_layout(bash, app)
    first = {
        path: _mode(path)
        for path in app.rglob("*")
        if path.is_file() or (path.is_dir() and not path.is_symlink())
    }
    _run_layout(bash, app)
    second = {
        path: _mode(path)
        for path in app.rglob("*")
        if path.is_file() or (path.is_dir() and not path.is_symlink())
    }
    assert second == first


@POSIX_ONLY
def test_layout_refuses_to_follow_a_symlinked_top_level_directory(tmp_path):
    bash = _bash()
    if bash is None:
        pytest.skip("bash is not available")
    app = tmp_path / "app"
    app.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    os.chmod(outside, 0o777)
    (app / "releases").symlink_to(outside, target_is_directory=True)
    os.chmod(app, 0o777)

    program = f"""
set -Eeuo pipefail
chown() {{ :; }}
. {_posix(bash, PERMISSIONS)!r}
vdr_harden_app_layout {_posix(bash, app)!r}
"""
    result = subprocess.run(
        [bash, "-s"], input=program, capture_output=True, text=True, timeout=30
    )
    assert result.returncode != 0
    assert "not a plain directory" in result.stderr
    assert _mode(outside) == 0o777


@POSIX_ONLY
def test_layout_accepts_a_freshly_created_empty_install(tmp_path):
    bash = _bash()
    if bash is None:
        pytest.skip("bash is not available")
    app = tmp_path / "app"
    (app / "releases").mkdir(parents=True)
    (app / "frontend-dist").mkdir()
    os.chmod(app, 0o777)
    os.chmod(app / "releases", 0o777)
    os.chmod(app / "frontend-dist", 0o777)

    _run_layout(bash, app)

    assert _mode(app) == 0o755
    assert _mode(app / "releases") == 0o755
    assert _mode(app / "frontend-dist") == 0o755
