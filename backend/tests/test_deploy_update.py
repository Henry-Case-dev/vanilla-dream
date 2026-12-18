"""Testable parts of deploy/update.sh: conditional engine restart and rollback."""

from __future__ import annotations

import io
import os
import re
import shutil
import sqlite3
import stat
import subprocess
import sys
import tarfile
from pathlib import Path

import pytest

from tests.helpers import short_temp_dir

SCRIPT = Path(__file__).resolve().parents[2] / "deploy" / "update.sh"
DEPLOY_PS1 = Path(__file__).resolve().parents[2] / "deploy" / "deploy.ps1"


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


def _helpers(script_text: str) -> str:
    match = re.search(
        r"# BEGIN TESTABLE HELPERS\n(.*?)\n# END TESTABLE HELPERS",
        script_text,
        flags=re.S,
    )
    assert match is not None
    script_dir = str(SCRIPT.parent).replace("\\", "/")
    return f"SCRIPT_DIR={script_dir!r}\n" + match.group(1)


def _block(script_text: str, begin: str, end: str) -> str:
    match = re.search(
        re.escape(begin) + r"\n(.*?)\n" + re.escape(end),
        script_text,
        flags=re.S,
    )
    assert match is not None, f"block {begin!r} not found"
    return match.group(1)


def _arg_parsing_block() -> str:
    return _block(
        SCRIPT.read_text(encoding="utf-8"),
        "# BEGIN ARG PARSING",
        "# END ARG PARSING",
    )


def _staged_reexec_block() -> str:
    return _block(
        SCRIPT.read_text(encoding="utf-8"),
        "# BEGIN STAGED RE-EXEC",
        "# END STAGED RE-EXEC",
    )


def _function(name: str) -> str:
    text = SCRIPT.read_text(encoding="utf-8")
    match = re.search(
        rf"^{re.escape(name)}\(\) \{{\n.*?\n\}}\n",
        text,
        flags=re.S | re.M,
    )
    assert match is not None, f"{name} not found"
    return match.group(0)


def _frontend_artifact_ok_function() -> str:
    return _function("frontend_artifact_ok")


def _unsafe_pipefail_consumers(text: str) -> list[str]:
    """Return lines whose pipeline ends in an early-exit consumer.

    ``head`` and ``grep -q`` close the pipe after the first match. If the
    producer is unbounded (tar/grep/sed output), it can receive SIGPIPE and
    ``pipefail`` turns the pipeline into a failure. Safe here-string uses such
    as ``head -n1 <<<"$value"`` are not pipelines and are not reported.
    """

    hits: list[str] = []
    logical = text.replace("\\\n", " ")
    for number, line in enumerate(logical.splitlines(), 1):
        code = line.split("#", 1)[0]
        for segment in code.split("|")[1:]:
            words = segment.strip().split()
            if not words:
                continue
            if words[0] == "head":
                hits.append(f"{number}: {line.strip()}")
                break
            if words[0] == "grep" and any(
                word.startswith("-") and not word.startswith("--") and "q" in word
                for word in words[1:]
            ):
                hits.append(f"{number}: {line.strip()}")
                break
    return hits


def test_update_script_has_valid_bash_syntax():
    bash = _bash()
    if bash is None:
        pytest.skip("bash is not available")
    result = subprocess.run(
        [bash, "-n", str(SCRIPT)],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr


def test_engine_restart_is_conditional_and_preserves_stopped():
    bash = _bash()
    if bash is None:
        pytest.skip("bash is not available")
    helpers = _helpers(SCRIPT.read_text(encoding="utf-8"))
    program = helpers + """
engine_restart_needed 0 1 0 && exit 11 || true
engine_restart_needed 1 0 0 && exit 12 || true
engine_restart_needed 1 0 1 || exit 13
engine_restart_needed 1 1 0 || exit 14
exit 0
"""
    result = subprocess.run(
        [bash, "-s"],
        input=program,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 0, (result.stdout, result.stderr)


def test_update_script_does_not_unconditionally_restart_engine():
    text = SCRIPT.read_text(encoding="utf-8")
    assert 'engine_restart_needed "$ENGINE_WAS_ACTIVE"' in text
    assert 'rollback_release "API/migration health check failed"' in text
    assert "restore_frontend" in text
    assert "runtime_expects_stream" in text
    assert "frontend_artifact_ok" in text
    assert "CONFIG_APPLIED=1" in text
    assert "ENGINE_PROCESS_UPDATED=1" in text
    assert 'log "Restarting the engine to pick up the new script"' not in text
    for name in (
        "icecast.xml",
        "slice",
        "api.service",
        "liquidsoap.service",
        "icecast.service",
        "backup.service",
        "backup.timer",
        "sudoers",
        "logrotate",
        "tmpfiles",
        "env",
    ):
        assert name in text
    assert text.index("systemd-analyze verify") < text.index("CONFIG_APPLIED=1")
    assert text.index('visudo -cf "$STAGE/sudoers"') < text.index("CONFIG_APPLIED=1")
    assert 'invalid or missing --frontend artifact' in text


def _posix(bash: str, path: Path) -> str:
    converted = subprocess.run(
        [bash, "-lc", f"cygpath -u {str(path)!r}"],
        capture_output=True,
        text=True,
        timeout=30,
    )
    return converted.stdout.strip() or str(path).replace("\\", "/")


def _winpath(path: Path) -> str:
    """A drive-letter path for native Python (no MSYS argument conversion)."""

    return str(path).replace("\\", "/")


def test_rollback_engine_restart_requires_applied_process_update():
    bash = _bash()
    if bash is None:
        pytest.skip("bash is not available")
    helpers = _helpers(SCRIPT.read_text(encoding="utf-8"))
    program = helpers + """
rollback_engine_needed 0 1 && exit 11 || true
rollback_engine_needed 1 0 && exit 12 || true
rollback_engine_needed 1 1 || exit 13
exit 0
"""
    result = subprocess.run([bash, "-s"], input=program, capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, (result.stdout, result.stderr)


def test_frontend_artifact_validation(tmp_path):
    bash = _bash()
    if bash is None:
        pytest.skip("bash is not available")
    helpers = _helpers(SCRIPT.read_text(encoding="utf-8"))
    good = tmp_path / "good.tar.gz"
    with tarfile.open(good, "w:gz") as archive:
        data = b"<html></html>"
        info = tarfile.TarInfo("dist/index.html")
        info.size = len(data)
        archive.addfile(info, io.BytesIO(data))
    bad = tmp_path / "bad.tar.gz"
    bad.write_bytes(b"not a tar")
    program = helpers + f"""
frontend_artifact_ok {_posix(bash, good)!r} || exit 11
frontend_artifact_ok {_posix(bash, bad)!r} && exit 12 || true
frontend_artifact_ok {_posix(bash, tmp_path / 'missing.tar.gz')!r} && exit 13 || true
exit 0
"""
    result = subprocess.run([bash, "-s"], input=program, capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, (result.stdout, result.stderr)


def test_frontend_artifact_ok_under_pipefail(tmp_path):
    bash = _bash()
    if bash is None:
        pytest.skip("bash is not available")
    function = _frontend_artifact_ok_function()

    def make_tar(name: str, member: str, extra: int = 0) -> Path:
        path = tmp_path / name
        with tarfile.open(path, "w:gz") as archive:
            data = b"<html></html>"
            info = tarfile.TarInfo(member)
            info.size = len(data)
            archive.addfile(info, io.BytesIO(data))
            for index in range(extra):
                filler = tarfile.TarInfo(f"assets/file-{index:05d}.js")
                filler.size = 0
                archive.addfile(filler, io.BytesIO(b""))
        return path

    # The top-level artifact deliberately has thousands of entries after
    # index.html: the old `tar -tzf | grep -q` pipeline exits grep on the first
    # match and tar receives SIGPIPE under pipefail.
    top = make_tar("top.tar.gz", "index.html", extra=5000)
    nested = make_tar("nested.tar.gz", "dist/index.html", extra=5000)
    noindex = make_tar("noindex.tar.gz", "dist/app.js")
    missing = tmp_path / "missing.tar.gz"
    bad = tmp_path / "bad.tar.gz"
    bad.write_bytes(b"not a tar")

    program = "set -euo pipefail\n" + function + f"""
frontend_artifact_ok {_posix(bash, top)!r} || {{ echo top-failed; exit 11; }}
frontend_artifact_ok {_posix(bash, nested)!r} || {{ echo nested-failed; exit 12; }}
frontend_artifact_ok {_posix(bash, noindex)!r} && {{ echo noindex-accepted; exit 13; }} || true
frontend_artifact_ok {_posix(bash, missing)!r} && {{ echo missing-accepted; exit 14; }} || true
frontend_artifact_ok {_posix(bash, bad)!r} && {{ echo bad-accepted; exit 15; }} || true
exit 0
"""
    result = subprocess.run(
        [bash, "-s"], input=program, capture_output=True, text=True, timeout=30
    )
    assert result.returncode == 0, (result.stdout, result.stderr)


def test_frontend_artifact_ok_has_no_early_exit_pipeline():
    text = SCRIPT.read_text(encoding="utf-8")
    assert not re.search(r"tar -tzf[^\n]*\|\s*grep -q", text)
    assert not re.search(r"tar -tzf[^\n]*\|\s*head", text)
    assert 'listing="$(tar -tzf "$artifact" 2>/dev/null)" || return 1' in text
    assert "grep -qE '(^|/)index\\.html$' <<<\"$listing\"" in text


def test_update_script_has_no_unbounded_pipefail_consumers():
    hits = _unsafe_pipefail_consumers(SCRIPT.read_text(encoding="utf-8"))
    assert not hits, "unsafe pipefail consumer(s): " + "; ".join(hits)


def test_pipefail_guard_detects_old_forms():
    sample = "\n".join(
        [
            "a | head -n1",
            "b | grep -qE 'x'",
            "c | grep -Eq 'x'",
            'd | grep -v q',
            'grep -qE "x" <<<"$value"',
            "e | tail -n +2",
        ]
    )
    hits = _unsafe_pipefail_consumers(sample)
    assert len(hits) == 3, hits
    assert not _unsafe_pipefail_consumers('grep -qE "x" <<<"$value"\n')


def test_config_stage_is_group_readable_before_liquidsoap_check():
    text = SCRIPT.read_text(encoding="utf-8")
    assert re.search(r"^RADIO_GROUP=vdradio$", text, flags=re.M)
    marker = 'STAGE="$(mktemp -d "$APP_DIR/.config-stage.XXXXXX")"'
    check = (
        'sudo -u "$RADIO_USER" /usr/bin/liquidsoap --check '
        '"$STAGE/liquidsoap.liq"'
    )
    assert marker in text
    assert check in text
    segment = text[text.index(marker) : text.index(check)]
    assert 'chown "root:$RADIO_GROUP" "$STAGE"' in segment
    assert 'chmod 0750 "$STAGE"' in segment
    # Staged files keep their root-owned, world-readable mode.
    assert (
        'install -o root -g root -m 0644 "$REL/radio/liquidsoap.liq" '
        '"$STAGE/liquidsoap.liq"'
    ) in segment


@pytest.mark.skipif(os.name != "posix", reason="POSIX ownership/mode semantics only")
def test_config_stage_group_reader_can_traverse_and_open():
    import pwd

    # Use a world-traversable parent (/tmp) like /opt/vanilla-dream-radio in
    # production; pytest's own tmp root is often 0700 and would block the
    # non-owner child before it reaches the 0750 stage.
    stage_root = short_temp_dir("vdr-config-stage-")
    try:
        os.chmod(stage_root, 0o755)
        stage = stage_root / "stage"
        stage.mkdir()
        liquidsoap = stage / "liquidsoap.liq"
        liquidsoap.write_text("radio = ...\n", encoding="utf-8")
        os.chmod(stage, 0o700)
        os.chmod(liquidsoap, 0o644)

        gid = os.getgid()
        os.chown(stage, -1, gid)  # same as chown root:vdradio, group side
        os.chmod(stage, 0o750)
        assert stat.S_IMODE(stage.stat().st_mode) == 0o750
        assert stat.S_IMODE(liquidsoap.stat().st_mode) == 0o644
        assert stage.stat().st_gid == gid

        if os.geteuid() != 0:
            pytest.skip("requires root to switch to a non-owner uid; mode bits asserted")
        try:
            nobody = pwd.getpwnam("nobody").pw_uid
        except KeyError:
            nobody = 65534

        pid = os.fork()
        if pid == 0:
            try:
                os.setgid(gid)
                os.setuid(nobody)
                os.chdir(stage)
                with open(liquidsoap, "rb") as handle:
                    assert handle.read(1)
            except BaseException:
                os._exit(1)
            os._exit(0)
        _, status = os.waitpid(pid, 0)
        assert os.waitstatus_to_exitcode(status) == 0
    finally:
        shutil.rmtree(stage_root, ignore_errors=True)


def _asset_program(tmp_path, bash, name='app.js'):
    dist = tmp_path / 'frontend-dist' / 'assets'
    dist.mkdir(parents=True)
    (dist / name).write_text('alert(1)')
    return f'APP_DIR={_posix(bash, tmp_path)!r}\n. {_posix(bash, SCRIPT.parent / "caddy/site.sh")!r}\n' + r'''
serve_js() {
  while [[ $1 != --output ]]; do shift; done
  printf 'alert(1)' > "$2"
  printf '200 text/javascript; charset=utf-8'
}
'''


def test_caddy_public_asset_ok_under_pipefail_many_matches(tmp_path):
    bash = _bash()
    if bash is None:
        pytest.skip("bash is not available")
    function = _asset_program(tmp_path, bash, 'app-00001.js')
    log = tmp_path / "curl.log"
    program = "set -euo pipefail\n" + function + f"""
curl() {{
  local last
  for last in "$@"; do :; done
  if [[ "$last" == "https://example.com/" ]]; then
    local i
    for i in $(seq 1 20000); do
      printf '<script src="/assets/app-%05d.js"></script>\\n' "$i"
    done
    printf '200'
    return 0
  fi
  printf '%s\\n' "$*" >> {_posix(bash, log)!r}
  serve_js "$@"
}}
radio_public_asset_ok example.com
printf 'caddy-ok\\n'
grep -F '/assets/app-00001.js' {_posix(bash, log)!r} >/dev/null
"""
    result = subprocess.run(
        [bash, "-s"], input=program, capture_output=True, text=True, timeout=60
    )
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert "caddy-ok" in result.stdout


def test_caddy_public_asset_ok_single_asset(tmp_path):
    bash = _bash()
    if bash is None:
        pytest.skip("bash is not available")
    function = _asset_program(tmp_path, bash)
    log = tmp_path / "curl.log"
    program = "set -euo pipefail\n" + function + f"""
curl() {{
  local last
  for last in "$@"; do :; done
  if [[ "$last" == "https://example.com/" ]]; then
    printf '<script src="/assets/app.js"></script>\\n200'
    return 0
  fi
  printf '%s\\n' "$*" >> {_posix(bash, log)!r}
  serve_js "$@"
}}
radio_public_asset_ok example.com
grep -F '/assets/app.js' {_posix(bash, log)!r} >/dev/null
"""
    result = subprocess.run(
        [bash, "-s"], input=program, capture_output=True, text=True, timeout=30
    )
    assert result.returncode == 0, (result.stdout, result.stderr)


def test_stream_audio_state_under_pipefail_many_volume_lines():
    bash = _bash()
    if bash is None:
        pytest.skip("bash is not available")
    function = _function("stream_audio_state")
    program = "set -euo pipefail\n" + function + """
ffmpeg() {
  printf 'max_volume: -1.0 dB\\n' >&2
  local i
  for i in $(seq 1 20000); do
    printf 'max_volume: -2.0 dB\\n' >&2
  done
  return 0
}
result="$(stream_audio_state)"
[[ "$result" == "yes" ]] || { echo "expected yes, got $result" >&2; exit 11; }
"""
    result = subprocess.run(
        [bash, "-s"], input=program, capture_output=True, text=True, timeout=60
    )
    assert result.returncode == 0, (result.stdout, result.stderr)


def test_stream_audio_state_single_line_semantics():
    bash = _bash()
    if bash is None:
        pytest.skip("bash is not available")
    function = _function("stream_audio_state")
    program = "set -euo pipefail\n" + function + """
ffmpeg() {
  case "${FFMPEG_MODE:-yes}" in
    yes) printf 'max_volume: -1.0 dB\\n' >&2 ;;
    no) printf 'max_volume: -120.0 dB\\n' >&2 ;;
    none) : ;;
  esac
  return 0
}
FFMPEG_MODE=yes; [[ "$(stream_audio_state)" == "yes" ]] || exit 11
FFMPEG_MODE=no; [[ "$(stream_audio_state)" == "no" ]] || exit 12
FFMPEG_MODE=none; [[ "$(stream_audio_state)" == "unknown" ]] || exit 13
"""
    result = subprocess.run(
        [bash, "-s"], input=program, capture_output=True, text=True, timeout=30
    )
    assert result.returncode == 0, (result.stdout, result.stderr)


def test_rollback_and_die_invokes_rollback_and_exits(tmp_path):
    bash = _bash()
    if bash is None:
        pytest.skip("bash is not available")
    helpers = _helpers(SCRIPT.read_text(encoding="utf-8"))
    marker = tmp_path / "rolled"
    program = helpers + f"""
rollback_release() {{ printf '%s' "$1" > {_posix(bash, marker)!r}; }}
die() {{ exit 23; }}
rollback_and_die "tmpfiles apply failed"
"""
    result = subprocess.run([bash, "-s"], input=program, capture_output=True, text=True, timeout=30)
    assert result.returncode == 23
    assert marker.read_text(encoding="utf-8") == "tmpfiles apply failed"


def test_post_apply_failure_restores_config_and_units(tmp_path):
    bash = _bash()
    if bash is None:
        pytest.skip("bash is not available")
    helpers = _helpers(SCRIPT.read_text(encoding="utf-8"))
    rollback = tmp_path / "rollback"
    unit = tmp_path / "vanilla-dream-radio-api.service"
    env = tmp_path / "env"
    unit.write_text("old-unit", encoding="utf-8")
    env.write_text("OLD=1\n", encoding="utf-8")
    program = helpers + f"""
ROLLBACK_DIR={_posix(bash, rollback)!r}
CONFIG_NAMES=(api.service env)
CONFIG_PATHS=({_posix(bash, unit)!r} {_posix(bash, env)!r})
snapshot_config
printf 'new-unit' > {_posix(bash, unit)!r}
printf 'NEW=1' > {_posix(bash, env)!r}
rollback_release() {{ restore_config; }}
die() {{ exit 23; }}
rollback_and_die "tmpfiles apply failed"
"""
    result = subprocess.run([bash, "-s"], input=program, capture_output=True, text=True, timeout=30)
    assert result.returncode == 23
    assert unit.read_text(encoding="utf-8") == "old-unit"
    assert env.read_text(encoding="utf-8") == "OLD=1\n"


@pytest.mark.parametrize('site_status', [0, 1])
def test_rollback_stops_api_before_restore_and_starts_after(tmp_path, site_status):
    bash = _bash()
    if bash is None:
        pytest.skip("bash is not available")
    helpers = _helpers(SCRIPT.read_text(encoding="utf-8"))
    log = tmp_path / "systemctl.log"
    prev = _schema_release(tmp_path / "prev", 6)
    app = tmp_path / "app"
    app.mkdir()
    program = helpers + f"""
log() {{ :; }}
systemctl() {{ printf '%s\\n' "$*" >> {_posix(bash, log)!r}; return 0; }}
systemd-tmpfiles() {{ :; }}
api_healthy() {{ return 0; }}
restore_config() {{ printf 'restore-config\\n' >> {_posix(bash, log)!r}; }}
restore_frontend() {{ :; }}
APP_DIR={_posix(bash, app)!r}
PREV={_posix(bash, prev)!r}
PREV_VENV_LINK=""
PREV_VENV_DIR=""
VENV_TOUCHED=0
ENGINE_WAS_ACTIVE=0
ENGINE_PROCESS_UPDATED=0
FRONTEND_BACKUP=""
FRONTEND_BACKUP_READY=0
STAGE=""
FRONTEND_STAGE=""
ROLLBACK_DIR=""
DB_PATH={_posix(bash, tmp_path / 'app.db')!r}
BACKUP_FILE=""
API_WAS_ACTIVE_BEFORE=1
API_STARTED=0
RADIO_SITE_CHECK=1
radio_adminbot_health_ok() {{ return 0; }}
radio_restored_site_ok() {{ echo site-check >> {_posix(bash, log)!r}; return {site_status}; }}
rollback_release "rollback test"
"""
    result = subprocess.run([bash, "-s"], input=program, capture_output=True, text=True, timeout=30)
    assert result.returncode == site_status, (result.stdout, result.stderr)
    assert ('rollback restored' in result.stdout) == (site_status == 0)
    if site_status:
        assert 'Rollback incomplete' in result.stderr
        print(result.stderr)
    lines = [line for line in log.read_text(encoding="utf-8").splitlines() if line]
    indexed = {line: index for index, line in enumerate(lines)}
    stop = next(line for line in lines if line.startswith("stop vanilla-dream-radio-api.service"))
    restore = lines.index("restore-config")
    start = next(line for line in lines if line.startswith("start vanilla-dream-radio-api.service"))
    assert indexed[stop] < restore < indexed[start] < indexed['site-check']
    assert not any("restart vanilla-dream-radio-api.service" in line for line in lines)


def test_cleanup_removes_incomplete_and_unretained_venvs_nonfatally(tmp_path):
    bash = _bash()
    if bash is None:
        pytest.skip("bash is not available")
    helpers = _helpers(SCRIPT.read_text(encoding="utf-8"))
    root = tmp_path / "venvs"
    root.mkdir()
    keep = root / "keep-sha"
    keep.mkdir()
    live_incomplete = root / "failed-live"
    live_incomplete.mkdir()
    (live_incomplete / ".deploy-incomplete").write_text("1", encoding="utf-8")
    unused_incomplete = root / "failed-unused"
    unused_incomplete.mkdir()
    (unused_incomplete / ".deploy-incomplete").write_text("1", encoding="utf-8")
    old = root / "old-sha"
    old.mkdir()
    proc = tmp_path / "proc" / "4242"
    proc.mkdir(parents=True)
    (proc / "cmdline").write_bytes(
        _posix(bash, live_incomplete).encode("utf-8") + b"/bin/python\0"
    )
    program = helpers + f"""
VDR_PROC_ROOT={_posix(bash, tmp_path / 'proc')!r}
cleanup_old_venvs {_posix(bash, root)!r} '' '' keep-sha || echo cleanup-warning
"""
    result = subprocess.run([bash, "-s"], input=program, capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert keep.exists()
    assert live_incomplete.exists()
    assert not unused_incomplete.exists()
    assert not old.exists()
    text = SCRIPT.read_text(encoding="utf-8")
    assert "could not clean old release venvs" in text
    assert "could not remove old release" in text


def _schema_release(root: Path, version: int | str) -> Path:
    """Create a staged release tree whose db.py advertises ``version``."""

    (root / "backend" / "app").mkdir(parents=True, exist_ok=True)
    (root / "backend" / "app" / "db.py").write_text(
        f'"""Database layer."""\n\nSCHEMA_VERSION = {version}\n',
        encoding="utf-8",
    )
    return root


def _schema_db(path: Path, user_version: int) -> Path:
    """Create a real SQLite database with an actual ``PRAGMA user_version``."""

    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    try:
        conn.execute("CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT)")
        conn.execute("INSERT INTO settings VALUES ('station_name', 'x')")
        conn.execute(f"PRAGMA user_version = {user_version}")
        conn.commit()
    finally:
        conn.close()
    return path


def _user_version(path: Path) -> int:
    conn = sqlite3.connect(path)
    try:
        return int(conn.execute("PRAGMA user_version").fetchone()[0])
    finally:
        conn.close()


def _rollback_program(helpers, bash, tmp_path, systemctl_body, extra=""):
    log = tmp_path / "systemctl.log"
    prev = _schema_release(tmp_path / "prev", 6)
    app = tmp_path / "app"
    app.mkdir(exist_ok=True)
    return helpers + f"""
log() {{ :; }}
systemctl() {{ printf '%s\\n' "$*" >> {_posix(bash, log)!r}; {systemctl_body} }}
api_healthy() {{ return 0; }}
restore_config() {{ :; }}
restore_frontend() {{ :; }}
APP_DIR={_posix(bash, app)!r}
PREV={_posix(bash, prev)!r}
PREV_VENV_LINK=""
PREV_VENV_DIR=""
VENV_TOUCHED=0
ENGINE_WAS_ACTIVE=0
ENGINE_PROCESS_UPDATED=0
FRONTEND_BACKUP=""
FRONTEND_BACKUP_READY=0
STAGE=""
FRONTEND_STAGE=""
ROLLBACK_DIR=""
DB_PATH={_posix(bash, tmp_path / 'app.db')!r}
BACKUP_FILE=""
API_WAS_ACTIVE_BEFORE=0
API_STARTED=0
{extra}
rollback_release "rollback test" || true
exit 0
""", log


def test_rollback_daemon_reload_failure_is_manual_attention(tmp_path):
    bash = _bash()
    if bash is None:
        pytest.skip("bash is not available")
    helpers = _helpers(SCRIPT.read_text(encoding="utf-8"))
    systemctl_body = '[[ "$*" == "daemon-reload" ]] && return 1; return 0;'
    program, _log = _rollback_program(helpers, bash, tmp_path, systemctl_body)
    result = subprocess.run([bash, "-s"], input=program, capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert "manual attention required" in result.stderr
    assert "rollback restored" not in result.stdout


def test_rollback_engine_restart_failure_is_manual_attention(tmp_path):
    bash = _bash()
    if bash is None:
        pytest.skip("bash is not available")
    helpers = _helpers(SCRIPT.read_text(encoding="utf-8"))
    systemctl_body = '[[ "$*" == "restart vanilla-dream-radio-liquidsoap.service" ]] && return 1; return 0;'
    program, _log = _rollback_program(
        helpers,
        bash,
        tmp_path,
        systemctl_body,
        'ENGINE_WAS_ACTIVE=1\nENGINE_PROCESS_UPDATED=1',
    )
    result = subprocess.run([bash, "-s"], input=program, capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert "manual attention required" in result.stderr
    assert "rollback restored" not in result.stdout


def test_rollback_stop_failure_skips_destructive_restore(tmp_path):
    bash = _bash()
    if bash is None:
        pytest.skip("bash is not available")
    helpers = _helpers(SCRIPT.read_text(encoding="utf-8"))
    marker = tmp_path / "restored"
    program = helpers + f"""
log() {{ :; }}
systemctl() {{ [[ "$*" == "stop vanilla-dream-radio-api.service" ]] && return 1; return 0; }}
api_healthy() {{ return 0; }}
restore_config() {{ touch {_posix(bash, marker)!r}; }}
restore_frontend() {{ :; }}
APP_DIR={_posix(bash, tmp_path / 'app')!r}
PREV=""
PREV_VENV_LINK=""
PREV_VENV_DIR=""
VENV_TOUCHED=1
ENGINE_WAS_ACTIVE=1
ENGINE_PROCESS_UPDATED=1
FRONTEND_BACKUP=""
FRONTEND_BACKUP_READY=0
STAGE=""
FRONTEND_STAGE=""
ROLLBACK_DIR=""
API_WAS_ACTIVE_BEFORE=1
API_STARTED=0
rollback_release "stop failure" || exit 19
exit 0
"""
    result = subprocess.run([bash, "-s"], input=program, capture_output=True, text=True, timeout=30)
    assert result.returncode == 19, (result.stdout, result.stderr)
    assert "could not stop API" in result.stderr
    assert not marker.exists()


def test_rollback_keeps_live_incomplete_release_venv(tmp_path):
    bash = _bash()
    if bash is None:
        pytest.skip("bash is not available")
    helpers = _helpers(SCRIPT.read_text(encoding="utf-8"))
    release_venv = tmp_path / "venvs" / "new-sha"
    release_venv.mkdir(parents=True)
    (release_venv / ".deploy-incomplete").write_text("1", encoding="utf-8")
    proc = tmp_path / "proc" / "5555"
    proc.mkdir(parents=True)
    (proc / "cmdline").write_bytes(
        _posix(bash, release_venv).encode("utf-8") + b"/bin/python\0"
    )
    program, _log = _rollback_program(
        helpers,
        bash,
        tmp_path,
        "return 0;",
        f'RELEASE_VENV={_posix(bash, release_venv)!r}\nVDR_PROC_ROOT={_posix(bash, tmp_path / "proc")!r}',
    )
    result = subprocess.run([bash, "-s"], input=program, capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert release_venv.exists()


def test_pre_switch_failure_restores_config_units_and_venv(tmp_path):
    bash = _bash()
    if bash is None:
        pytest.skip("bash is not available")
    helpers = _helpers(SCRIPT.read_text(encoding="utf-8"))
    app = tmp_path / "app"
    app.mkdir()
    old_venv = app / "venv"
    old_venv.mkdir()
    (old_venv / "marker").write_text("old", encoding="utf-8")
    target = tmp_path / "venvs" / "new"
    target.mkdir(parents=True)
    previous = app / "venv.previous.test"
    rollback = tmp_path / "rollback"
    prev = _schema_release(tmp_path / "prev", 6)
    unit = tmp_path / "api.service"
    env = tmp_path / "env"
    unit.write_text("old-unit", encoding="utf-8")
    env.write_text("OLD=1\n", encoding="utf-8")
    program = helpers + f"""
log() {{ :; }}
systemctl() {{ :; }}
api_healthy() {{ return 0; }}
restore_frontend() {{ :; }}
APP_DIR={_posix(bash, app)!r}
PREV={_posix(bash, prev)!r}
ROLLBACK_DIR={_posix(bash, rollback)!r}
CONFIG_NAMES=(api.service env)
CONFIG_PATHS=({_posix(bash, unit)!r} {_posix(bash, env)!r})
DB_PATH={_posix(bash, tmp_path / 'app.db')!r}
BACKUP_FILE=""
snapshot_config
printf 'new-unit' > {_posix(bash, unit)!r}
printf 'NEW=1' > {_posix(bash, env)!r}
switch_venv_link "$APP_DIR" {_posix(bash, target)!r} {_posix(bash, previous)!r}
PREV_VENV_LINK=""
PREV_VENV_DIR={_posix(bash, previous)!r}
VENV_TOUCHED=1
ENGINE_WAS_ACTIVE=0
ENGINE_PROCESS_UPDATED=0
FRONTEND_BACKUP=""
FRONTEND_BACKUP_READY=0
STAGE=""
FRONTEND_STAGE=""
rollback_release "pre-switch failure"
test "$(cat {_posix(bash, unit)!r})" = old-unit || exit 21
test "$(cat {_posix(bash, env)!r})" = OLD=1 || exit 22
test -d {_posix(bash, old_venv)!r} && test ! -L {_posix(bash, old_venv)!r} || exit 23
test "$(cat {_posix(bash, old_venv)!r}/marker)" = old || exit 24
"""
    result = subprocess.run([bash, "-s"], input=program, capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, (result.stdout, result.stderr)


def test_snapshot_config_restores_previous_units_and_absent_files(tmp_path):
    bash = _bash()
    if bash is None:
        pytest.skip("bash is not available")
    helpers = _helpers(SCRIPT.read_text(encoding="utf-8"))
    rollback = tmp_path / "rollback"
    first = tmp_path / "first.service"
    second = tmp_path / "second.service"
    first.write_text("old-unit", encoding="utf-8")
    program = helpers + f"""
ROLLBACK_DIR={_posix(bash, rollback)!r}
CONFIG_NAMES=(first second)
CONFIG_PATHS=({_posix(bash, first)!r} {_posix(bash, second)!r})
snapshot_config
printf 'new-unit' > {_posix(bash, first)!r}
touch {_posix(bash, second)!r}
restore_config
"""
    result = subprocess.run([bash, "-s"], input=program, capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert first.read_text(encoding="utf-8") == "old-unit"
    assert not second.exists()


def test_switch_and_restore_release_venv(tmp_path):
    bash = _bash()
    if bash is None:
        pytest.skip("bash is not available")
    helpers = _helpers(SCRIPT.read_text(encoding="utf-8"))
    app = tmp_path / "app"
    old_venv = app / "venv"
    old_venv.mkdir(parents=True)
    (old_venv / "marker").write_text("old", encoding="utf-8")
    target = tmp_path / "venvs" / "new"
    target.mkdir(parents=True)
    previous = tmp_path / "venv.previous"
    previous_link = tmp_path / "previous-link"
    previous_link.mkdir()
    (previous_link / "marker").write_text("link-old", encoding="utf-8")
    program = (
        helpers
        + f"""
export MSYS=winsymlinks:nativestrict
switch_venv_link {_posix(bash, app)!r} {_posix(bash, target)!r} {_posix(bash, previous)!r}
test -L {_posix(bash, old_venv)!r}
test "$(readlink {_posix(bash, old_venv)!r})" = {_posix(bash, target)!r}
restore_venv_link {_posix(bash, app)!r} '' {_posix(bash, previous)!r}
test -d {_posix(bash, old_venv)!r} && test ! -L {_posix(bash, old_venv)!r}
test "$(cat {_posix(bash, old_venv)!r}/marker)" = old || exit 21
rm -rf {_posix(bash, old_venv)!r}
ln -s {_posix(bash, previous_link)!r} {_posix(bash, old_venv)!r}
switch_venv_link {_posix(bash, app)!r} {_posix(bash, target)!r} ''
restore_venv_link {_posix(bash, app)!r} {_posix(bash, previous_link)!r} ''
test -L {_posix(bash, old_venv)!r}
test "$(readlink {_posix(bash, old_venv)!r})" = {_posix(bash, previous_link)!r}
"""
    )
    result = subprocess.run([bash, "-s"], input=program, capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert (old_venv / "marker").read_text(encoding="utf-8") == "link-old"


def test_venv_requires_install_for_same_and_different_sha(tmp_path):
    bash = _bash()
    if bash is None:
        pytest.skip("bash is not available")
    helpers = _helpers(SCRIPT.read_text(encoding="utf-8"))
    app = tmp_path / "app"
    app.mkdir()
    target = tmp_path / "venvs" / "sha"
    target.mkdir(parents=True)
    other = tmp_path / "venvs" / "other"
    other.mkdir(parents=True)
    (app / "venv").symlink_to(target, target_is_directory=True)
    program = helpers + f"""
venv_requires_install {_posix(bash, app)!r} {_posix(bash, target)!r} && exit 11 || true
venv_requires_install {_posix(bash, app)!r} {_posix(bash, other)!r} || exit 12
exit 0
"""
    result = subprocess.run([bash, "-s"], input=program, capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, (result.stdout, result.stderr)


def test_venv_retention_keeps_current_previous_and_newest(tmp_path):
    bash = _bash()
    if bash is None:
        pytest.skip("bash is not available")
    helpers = _helpers(SCRIPT.read_text(encoding="utf-8"))
    root = tmp_path / "venvs"
    root.mkdir()
    names = ["old-a", "old-b", "previous", "current", "keep-sha"]
    for index, name in enumerate(names):
        path = root / name
        path.mkdir()
        (path / "marker").write_text(name, encoding="utf-8")
        os.utime(path, (100 + index, 100 + index))
    app = tmp_path / "app"
    app.mkdir()
    legacy_old = app / "venv.previous.old"
    legacy_previous = app / "venv.previous.current"
    legacy_old.mkdir()
    legacy_previous.mkdir()
    os.utime(legacy_old, (100, 100))
    os.utime(legacy_previous, (200, 200))
    program = helpers + f"""
cleanup_old_venvs {_posix(bash, root)!r} {_posix(bash, root / 'current')!r} {_posix(bash, root / 'previous')!r} keep-sha
cleanup_old_legacy_venvs {_posix(bash, app)!r} {_posix(bash, legacy_previous)!r}
"""
    result = subprocess.run([bash, "-s"], input=program, capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert (root / "current").exists() and (root / "previous").exists()
    assert (root / "keep-sha").exists()
    assert not (root / "old-a").exists() and not (root / "old-b").exists()
    assert (legacy_previous).exists() and not legacy_old.exists()


def test_venv_disk_guard_and_sqlite_integrity(tmp_path):
    bash = _bash()
    if bash is None:
        pytest.skip("bash is not available")
    helpers = _helpers(SCRIPT.read_text(encoding="utf-8"))
    disk_dir = tmp_path / "disk"
    db = tmp_path / "backup.db"
    conn = sqlite3.connect(db)
    conn.execute("CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT)")
    conn.execute("INSERT INTO settings VALUES ('x','y')")
    conn.commit()
    conn.close()
    corrupt = tmp_path / "corrupt.db"
    corrupt.write_bytes(b"not sqlite")
    python_bin = sys.executable.replace("\\", "/")
    program = helpers + f"""
df() {{ printf 'Filesystem 1024-blocks Used Available Capacity Mounted\\n'; printf 'x 100 1 99 1%% /\\n'; }}
venv_disk_ok {_posix(bash, disk_dir)!r} 50 || exit 11
venv_disk_ok {_posix(bash, disk_dir)!r} 1000 && exit 12 || true
export PYTHON_BIN={python_bin!r}
sqlite_integrity_ok {str(db).replace(chr(92), '/')!r} || exit 13
sqlite_integrity_ok {str(corrupt).replace(chr(92), '/')!r} && exit 14 || true
exit 0
"""
    result = subprocess.run([bash, "-s"], input=program, capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, (result.stdout, result.stderr)


def test_runtime_expects_stream_uses_effective_program(tmp_path):
    bash = _bash()
    if bash is None:
        pytest.skip("bash is not available")
    helpers = _helpers(SCRIPT.read_text(encoding="utf-8"))
    app = tmp_path / "app"
    python_dir = app / "venv" / "bin"
    python_dir.mkdir(parents=True)
    wrapper = python_dir / "python"
    real_python = sys.executable.replace("\\", "/")
    wrapper.write_text(
        f'#!/usr/bin/env bash\nexec {real_python!r} "$@"\n', encoding="utf-8"
    )
    os.chmod(wrapper, 0o755)
    program = helpers + f"""
APP_DIR={_posix(bash, app)!r}
chmod +x "$APP_DIR/venv/bin/python"
curl() {{
  if [[ "$MODE" == "yes" ]]; then
    printf '%s' '{{"station":{{"desired":"playing","effective_source":{{"kind":"library"}}}},"track":{{"id":"1"}},"next_track":null}}'
  else
    printf '%s' '{{"station":{{"desired":"playing","effective_source":null}},"track":null,"next_track":null}}'
  fi
}}
MODE=yes; [ "$(runtime_expects_stream)" = "1" ] || exit 11
MODE=no; [ "$(runtime_expects_stream)" = "0" ] || exit 12
exit 0
"""
    result = subprocess.run([bash, "-s"], input=program, capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, (result.stdout, result.stderr)


def test_caddy_asset_probe_uses_sni_and_adminbot_baseline_helpers(tmp_path):
    bash = _bash()
    if bash is None:
        pytest.skip("bash is not available")
    helpers = _helpers(SCRIPT.read_text(encoding="utf-8"))
    log = tmp_path / "curl.log"
    program = helpers + '\n' + _asset_program(tmp_path, bash) + f"""
curl() {{
  printf '%s\\n' "$*" >> {_posix(bash, log)!r}
  case "$*" in
    *"--resolve example.com:443:127.0.0.1"*"https://example.com/") printf '<script src="/assets/app.js"></script>\\n200' ;;
    *"/assets/app.js") serve_js "$@" ;;
    *) return 1 ;;
  esac
}}
radio_public_asset_ok example.com || exit 11
[ "$(adminbot_compare_states 1 0)" = regressed ] || exit 12
[ "$(adminbot_compare_states 0 0)" = preexisting ] || exit 13
[ "$(adminbot_compare_states 0 1)" = recovered ] || exit 14
systemctl() {{ [[ "$*" == "is-active --quiet vanilla-dream-radio-backup.timer" ]]; }}
backup_timer_ok || exit 15
exit 0
"""
    result = subprocess.run([bash, "-s"], input=program, capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, (result.stdout, result.stderr)
    calls = log.read_text(encoding="utf-8")
    assert "--resolve example.com:443:127.0.0.1" in calls
    assert "https://example.com/assets/app.js" in calls


def test_update_uses_per_release_venv_and_guards_post_apply_failures():
    text = SCRIPT.read_text(encoding="utf-8")
    assert 'RELEASE_VENV="$VENV_ROOT/$SHA"' in text
    assert 'switch_venv_link "$APP_DIR"' in text
    assert "restore_venv_link" in text
    assert 'rollback_and_die "tmpfiles apply failed"' in text
    assert 'rollback_and_die "Icecast reload failed"' in text
    assert text.index('RELEASE_VENV/bin/pip') < text.index("CONFIG_APPLIED=1")
    assert text.index('systemctl stop vanilla-dream-radio-api.service') < text.index(
        'switch_venv_link "$APP_DIR"'
    )
    assert "venv_requires_install" in text
    assert "cleanup_old_venvs" in text
    assert text.count("venv_disk_ok") >= 2
    assert ".deploy-incomplete" in text
    assert "adminbot_compare_states" in text
    assert 'if [[ "$SWITCHED" == "1" || "$CONFIG_APPLIED" == "1" ]]' in text


def test_snapshot_and_restore_file_helpers(tmp_path):
    bash = _bash()
    if bash is None:
        pytest.skip("bash is not available")
    helpers = _helpers(SCRIPT.read_text(encoding="utf-8"))
    target = tmp_path / "unit.service"
    target.write_text("old", encoding="utf-8")
    backup = tmp_path / "backup" / "unit.service"
    absent_target = tmp_path / "new.service"
    absent_backup = tmp_path / "backup" / "new.service"
    program = (
        helpers
        + f"""
backup_file {_posix(bash, target)!r} {_posix(bash, backup)!r}
backup_file {_posix(bash, absent_target)!r} {_posix(bash, absent_backup)!r}
printf 'new' > {_posix(bash, target)!r}
restore_file {_posix(bash, backup)!r} {_posix(bash, target)!r}
touch {_posix(bash, absent_target)!r}
restore_file {_posix(bash, absent_backup)!r} {_posix(bash, absent_target)!r}
"""
    )
    result = subprocess.run([bash, "-s"], input=program, capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert target.read_text(encoding="utf-8") == "old"
    assert not absent_target.exists()


def test_frontend_restore_replaces_mixed_release(tmp_path):
    bash = _bash()
    if bash is None:
        pytest.skip("bash is not available")
    helpers = _helpers(SCRIPT.read_text(encoding="utf-8"))
    backup = tmp_path / "backup"
    target = tmp_path / "target"
    backup.mkdir()
    target.mkdir()
    (backup / "index.html").write_text("old", encoding="utf-8")
    (target / "index.html").write_text("new", encoding="utf-8")
    (target / "extra.js").write_text("new-only", encoding="utf-8")
    for directory in (target, backup):
        os.utime(directory / "index.html", (1000, 1000))

    def posix(path: Path) -> str:
        converted = subprocess.run(
            [bash, "-lc", f"cygpath -u {str(path)!r}"],
            capture_output=True,
            text=True,
            timeout=30,
        )
        return converted.stdout.strip() or str(path).replace("\\", "/")

    program = helpers + f"\nrestore_frontend {posix(backup)!r} {posix(target)!r}\n"
    result = subprocess.run(
        [bash, "-s"],
        input=program,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr
    assert (target / "index.html").read_text(encoding="utf-8") == "old"
    assert not (target / "extra.js").exists()


def _deploy_remote_script() -> str:
    text = DEPLOY_PS1.read_text(encoding="utf-8")
    match = re.search(r"@'\r?\n(.*?)\r?\n'@", text, flags=re.S)
    assert match is not None, "deploy.ps1 remote here-string not found"
    return match.group(1).replace("\r\n", "\n")


def test_deploy_ps1_runs_the_staged_candidate_script():
    text = DEPLOY_PS1.read_text(encoding="utf-8")
    assert "/opt/vanilla-dream-radio/current/deploy/update.sh" not in text
    assert 'releases/$SHA' in text
    assert 'rev-parse HEAD' in text
    assert 'exec bash "$REL/deploy/update.sh"' in text
    assert '.Replace("`r`n", "`n")' in text
    assert "staged release" in text
    assert "deploy/update.sh" in text


def test_deploy_ps1_remote_snippet_executes_verified_candidate(tmp_path):
    bash = _bash()
    if bash is None:
        pytest.skip("bash is not available")
    sha = "a" * 40
    app = tmp_path / "app"
    release = app / "releases" / sha
    (release / ".git").mkdir(parents=True)
    marker = tmp_path / "marker"
    candidate = release / "deploy" / "update.sh"
    candidate.parent.mkdir(parents=True)
    candidate.write_text(
        "#!/usr/bin/env bash\nprintf '%s' \"$*\" > " + repr(_posix(bash, marker)) + "\n",
        encoding="utf-8",
    )
    snippet = (
        _deploy_remote_script()
        .replace("__SHA__", sha)
        .replace("__FRONTEND__", "/tmp/vdr-dist.tar.gz")
    )
    program = f"""
git() {{
  if [[ "$1" == "-C" && "$3" == "rev-parse" ]]; then printf '%s\\n' "$FAKE_SHA"; return 0; fi
  return 0
}}
FAKE_SHA={sha}
VDR_APP_DIR={_posix(bash, app)!r}
{snippet}
"""
    result = subprocess.run(
        [bash, "-s"], input=program, capture_output=True, text=True, timeout=30
    )
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert marker.read_text(encoding="utf-8") == (
        f"--sha {sha} --frontend /tmp/vdr-dist.tar.gz"
    )


def test_deploy_ps1_remote_snippet_rejects_staged_sha_mismatch(tmp_path):
    bash = _bash()
    if bash is None:
        pytest.skip("bash is not available")
    sha = "b" * 40
    app = tmp_path / "app"
    release = app / "releases" / sha
    (release / ".git").mkdir(parents=True)
    marker = tmp_path / "marker"
    candidate = release / "deploy" / "update.sh"
    candidate.parent.mkdir(parents=True)
    candidate.write_text(
        "#!/usr/bin/env bash\ntouch " + repr(_posix(bash, marker)) + "\n",
        encoding="utf-8",
    )
    snippet = (
        _deploy_remote_script()
        .replace("__SHA__", sha)
        .replace("__FRONTEND__", "/tmp/vdr-dist.tar.gz")
    )
    program = f"""
git() {{
  if [[ "$1" == "-C" && "$3" == "rev-parse" ]]; then printf '%s\\n' "deadbeef"; return 0; fi
  return 0
}}
VDR_APP_DIR={_posix(bash, app)!r}
{snippet}
"""
    result = subprocess.run(
        [bash, "-s"], input=program, capture_output=True, text=True, timeout=30
    )
    assert result.returncode == 3, (result.stdout, result.stderr)
    assert not marker.exists()
    assert "expected" in result.stderr


def test_update_reexecs_staged_script_before_work():
    text = SCRIPT.read_text(encoding="utf-8")
    assert "VDR_UPDATE_REEXEC" in text
    assert "reexec_staged_update" in text
    assert "should_reexec_staged_update" in text
    assert '[[ -n "$candidate" && -f "$candidate" ]]' in text
    assert "readlink -f" in text
    assert 'exec bash "$candidate"' in text
    assert 'staged release script does not match' in text
    assert '[[ "$STAGED_SHA" == "$SHA" ]]' in text
    assert 'has no deploy/update.sh' in text
    assert 'ORIG_ARGS=("$@")' in text
    assert '"${ORIG_ARGS[@]}"' in text
    assert text.index("reexec_staged_update") < text.index('PREV="$(readlink -f')


def test_update_reexec_helper_executes_staged_script(tmp_path):
    bash = _bash()
    if bash is None:
        pytest.skip("bash is not available")
    helpers = _helpers(SCRIPT.read_text(encoding="utf-8"))
    sha = "c" * 40
    app = tmp_path / "app"
    candidate = app / "releases" / sha / "deploy" / "update.sh"
    candidate.parent.mkdir(parents=True)
    marker = tmp_path / "marker"
    candidate.write_text(
        "#!/usr/bin/env bash\nprintf '%s' \"$*\" > " + repr(_posix(bash, marker)) + "\n",
        encoding="utf-8",
    )
    installed = tmp_path / "installed.sh"
    installed.write_text("#!/usr/bin/env bash\n", encoding="utf-8")
    program = helpers + f"""
git() {{
  if [[ "$1" == "-C" && "$3" == "rev-parse" ]]; then printf '%s\\n' "$FAKE_SHA"; return 0; fi
  return 0
}}
FAKE_SHA={sha}
reexec_staged_update {_posix(bash, installed)!r} {_posix(bash, app)!r} {sha!r} --sha {sha!r} --frontend /tmp/f.tar.gz
exit $?
"""
    result = subprocess.run(
        [bash, "-s"], input=program, capture_output=True, text=True, timeout=30
    )
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert marker.read_text(encoding="utf-8") == f"--sha {sha} --frontend /tmp/f.tar.gz"


def test_update_reexec_helper_skips_same_script(tmp_path):
    bash = _bash()
    if bash is None:
        pytest.skip("bash is not available")
    helpers = _helpers(SCRIPT.read_text(encoding="utf-8"))
    sha = "d" * 40
    app = tmp_path / "app"
    candidate = app / "releases" / sha / "deploy" / "update.sh"
    candidate.parent.mkdir(parents=True)
    marker = tmp_path / "marker"
    candidate.write_text(
        "#!/usr/bin/env bash\ntouch " + repr(_posix(bash, marker)) + "\n",
        encoding="utf-8",
    )
    program = helpers + f"""
git() {{ printf '%s\\n' "$FAKE_SHA"; }}
FAKE_SHA={sha}
reexec_staged_update {_posix(bash, candidate)!r} {_posix(bash, app)!r} {sha!r} --sha {sha!r}
exit $?
"""
    result = subprocess.run(
        [bash, "-s"], input=program, capture_output=True, text=True, timeout=30
    )
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert not marker.exists()


def test_update_reexec_helper_rejects_sha_mismatch(tmp_path):
    bash = _bash()
    if bash is None:
        pytest.skip("bash is not available")
    helpers = _helpers(SCRIPT.read_text(encoding="utf-8"))
    sha = "e" * 40
    app = tmp_path / "app"
    candidate = app / "releases" / sha / "deploy" / "update.sh"
    candidate.parent.mkdir(parents=True)
    marker = tmp_path / "marker"
    candidate.write_text(
        "#!/usr/bin/env bash\ntouch " + repr(_posix(bash, marker)) + "\n",
        encoding="utf-8",
    )
    installed = tmp_path / "installed.sh"
    installed.write_text("#!/usr/bin/env bash\n", encoding="utf-8")
    program = helpers + f"""
git() {{ printf '%s\\n' "deadbeef"; }}
reexec_staged_update {_posix(bash, installed)!r} {_posix(bash, app)!r} {sha!r} --sha {sha!r}
exit $?
"""
    result = subprocess.run(
        [bash, "-s"], input=program, capture_output=True, text=True, timeout=30
    )
    assert result.returncode == 3, (result.stdout, result.stderr)
    assert not marker.exists()
    assert "expected" in result.stderr


def _write_real_call_site_script(tmp_path, sha, *, fake_sha=None):
    bash = _bash()
    if bash is None:
        pytest.skip("bash is not available")
    helpers = _helpers(SCRIPT.read_text(encoding="utf-8"))
    app = tmp_path / "app"
    candidate = app / "releases" / sha / "deploy" / "update.sh"
    candidate.parent.mkdir(parents=True)
    marker = tmp_path / "marker"
    parse = _arg_parsing_block()
    candidate.write_text(
        "#!/usr/bin/env bash\n"
        "set -Eeuo pipefail\n"
        f"{parse}\n"
        '[[ -n "$SHA" ]] || { echo "ERROR: --sha is required" >&2; exit 1; }\n'
        f"printf '%s\\n' \"${{ORIG_ARGS[@]}}\" > {_posix(bash, marker)!r}\n",
        encoding="utf-8",
    )
    installed = tmp_path / "installed.sh"
    installed.write_text(
        "#!/usr/bin/env bash\n"
        "set -Eeuo pipefail\n"
        f"APP_DIR={_posix(bash, app)!r}\n"
        "die() { printf 'ERROR: %s\\n' \"$*\" >&2; exit 1; }\n"
        f"{helpers}\n"
        "git() {\n"
        '  if [[ "$1" == "-C" && "$3" == "rev-parse" ]]; then printf \'%s\\n\' "$FAKE_SHA"; return 0; fi\n'
        "  return 0\n"
        "}\n"
        f"FAKE_SHA={fake_sha or sha}\n"
        f"{parse}\n"
        f"{_staged_reexec_block()}\n"
        "exit 0\n",
        encoding="utf-8",
    )
    return installed, candidate, marker


def test_update_real_call_site_forwards_original_argv(tmp_path):
    bash = _bash()
    if bash is None:
        pytest.skip("bash is not available")
    sha = "1" * 40
    frontend = "/tmp/frontend dir/frontend.tar.gz"
    installed, _candidate, marker = _write_real_call_site_script(tmp_path, sha)
    result = subprocess.run(
        [bash, str(installed), "--frontend", frontend, "--sha", sha],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert marker.read_text(encoding="utf-8").splitlines() == [
        "--frontend",
        frontend,
        "--sha",
        sha,
    ]


def test_update_real_call_site_preserves_sha_first_order(tmp_path):
    bash = _bash()
    if bash is None:
        pytest.skip("bash is not available")
    sha = "2" * 40
    installed, _candidate, marker = _write_real_call_site_script(tmp_path, sha)
    result = subprocess.run(
        [bash, str(installed), "--sha", sha, "--frontend", "/tmp/f.tar.gz"],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert marker.read_text(encoding="utf-8").splitlines() == [
        "--sha",
        sha,
        "--frontend",
        "/tmp/f.tar.gz",
    ]


def test_update_real_call_site_rejects_staged_sha_mismatch(tmp_path):
    bash = _bash()
    if bash is None:
        pytest.skip("bash is not available")
    sha = "3" * 40
    installed, _candidate, marker = _write_real_call_site_script(
        tmp_path, sha, fake_sha="deadbeef"
    )
    result = subprocess.run(
        [bash, str(installed), "--sha", sha],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 1, (result.stdout, result.stderr)
    assert not marker.exists()
    assert "expected" in result.stderr


def test_update_real_call_site_honors_reexec_guard(tmp_path):
    bash = _bash()
    if bash is None:
        pytest.skip("bash is not available")
    sha = "4" * 40
    installed, _candidate, marker = _write_real_call_site_script(tmp_path, sha)
    env = dict(os.environ, VDR_UPDATE_REEXEC="1")
    result = subprocess.run(
        [bash, str(installed), "--sha", sha],
        capture_output=True,
        text=True,
        timeout=30,
        env=env,
    )
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert not marker.exists()


def test_update_real_parse_rejects_unknown_option(tmp_path):
    bash = _bash()
    if bash is None:
        pytest.skip("bash is not available")
    sha = "5" * 40
    installed, _candidate, marker = _write_real_call_site_script(tmp_path, sha)
    result = subprocess.run(
        [bash, str(installed), "--sha", sha, "--bogus"],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 2, (result.stdout, result.stderr)
    assert "Unknown argument: --bogus" in result.stderr
    assert not marker.exists()


# --- Corrective 06 (DEPLOY-01): rollback must respect the actual DB schema -------


def test_release_schema_version_reads_staged_constant(tmp_path):
    bash = _bash()
    if bash is None:
        pytest.skip("bash is not available")
    helpers = _helpers(SCRIPT.read_text(encoding="utf-8"))
    good = _schema_release(tmp_path / "good", 7)
    commented = _schema_release(tmp_path / "commented", 8)
    (commented / "backend" / "app" / "db.py").write_text(
        "SCHEMA_VERSION = 8  # bumped\n", encoding="utf-8"
    )
    broken = _schema_release(tmp_path / "broken", "'six'")
    empty = tmp_path / "empty"
    (empty / "backend" / "app").mkdir(parents=True)
    program = helpers + f"""
[ "$(release_schema_version {_posix(bash, good)!r})" = 7 ] || exit 11
[ "$(release_schema_version {_posix(bash, commented)!r})" = 8 ] || exit 12
release_schema_version {_posix(bash, broken)!r} && exit 13 || true
release_schema_version {_posix(bash, empty)!r} && exit 14 || true
release_schema_version {_posix(bash, tmp_path / 'missing')!r} && exit 15 || true
release_schema_version '' && exit 16 || true
exit 0
"""
    result = subprocess.run(
        [bash, "-s"], input=program, capture_output=True, text=True, timeout=30
    )
    assert result.returncode == 0, (result.stdout, result.stderr)


def test_database_schema_version_reads_actual_user_version(tmp_path):
    bash = _bash()
    if bash is None:
        pytest.skip("bash is not available")
    helpers = _helpers(SCRIPT.read_text(encoding="utf-8"))
    db = _schema_db(tmp_path / "state" / "app.db", 7)
    zero = _schema_db(tmp_path / "zero" / "app.db", 0)
    corrupt = tmp_path / "corrupt.db"
    corrupt.write_bytes(b"not sqlite at all")
    python_bin = sys.executable.replace("\\", "/")
    program = helpers + f"""
[ "$(database_schema_version {_winpath(db)!r} {python_bin!r})" = 7 ] || exit 11
[ "$(database_schema_version {_winpath(zero)!r} {python_bin!r})" = 0 ] || exit 12
database_schema_version {_winpath(corrupt)!r} {python_bin!r} && exit 13 || true
database_schema_version {_winpath(tmp_path / 'missing.db')!r} {python_bin!r} && exit 14 || true
exit 0
"""
    result = subprocess.run(
        [bash, "-s"], input=program, capture_output=True, text=True, timeout=120
    )
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert _user_version(db) == 7
    assert _user_version(zero) == 0


def test_rollback_schema_check_is_fail_closed(tmp_path):
    bash = _bash()
    if bash is None:
        pytest.skip("bash is not available")
    helpers = _helpers(SCRIPT.read_text(encoding="utf-8"))
    prev = _schema_release(tmp_path / "prev", 6)
    prev_newer = _schema_release(tmp_path / "prev-newer", 8)
    db6 = _schema_db(tmp_path / "db6" / "app.db", 6)
    db7 = _schema_db(tmp_path / "db7" / "app.db", 7)
    db0 = _schema_db(tmp_path / "db0" / "app.db", 0)
    corrupt = tmp_path / "corrupt.db"
    corrupt.write_bytes(b"not sqlite at all")
    missing_db = tmp_path / "missing.db"
    unparsable = tmp_path / "unparsable"
    (unparsable / "backend" / "app").mkdir(parents=True)
    python_bin = sys.executable.replace("\\", "/")
    program = helpers + f"""
rollback_schema_check {_posix(bash, prev)!r} {_winpath(db6)!r} {python_bin!r} >/dev/null || exit 11
rollback_schema_check {_posix(bash, prev)!r} {_winpath(missing_db)!r} {python_bin!r} >/dev/null || exit 12
rollback_schema_check {_posix(bash, prev)!r} {_winpath(db7)!r} {python_bin!r} && exit 13 || true
rollback_schema_check {_posix(bash, prev)!r} {_winpath(db0)!r} {python_bin!r} && exit 14 || true
rollback_schema_check {_posix(bash, prev_newer)!r} {_winpath(db7)!r} {python_bin!r} && exit 15 || true
rollback_schema_check {_posix(bash, prev)!r} {_winpath(corrupt)!r} {python_bin!r} && exit 16 || true
rollback_schema_check '' {_winpath(db6)!r} {python_bin!r} && exit 17 || true
rollback_schema_check {_posix(bash, tmp_path / 'gone')!r} {_winpath(db6)!r} {python_bin!r} && exit 18 || true
rollback_schema_check {_posix(bash, unparsable)!r} {_winpath(db6)!r} {python_bin!r} && exit 19 || true
newer="$(rollback_schema_check {_posix(bash, prev)!r} {_winpath(db7)!r} {python_bin!r})" || true
grep -q 'incompatible: previous release expects schema 6 but database is 7' <<<"$newer" || exit 20
older="$(rollback_schema_check {_posix(bash, prev)!r} {_winpath(db0)!r} {python_bin!r})" || true
grep -q 'database is older' <<<"$older" || exit 21
exit 0
"""
    result = subprocess.run(
        [bash, "-s"], input=program, capture_output=True, text=True, timeout=120
    )
    assert result.returncode == 0, (result.stdout, result.stderr)


def _schema_rollback_program(bash, helpers, tmp_path, prev, db, *, backup=None, rollback_dir=None):
    app = tmp_path / "app"
    app.mkdir(exist_ok=True)
    log = tmp_path / "systemctl.log"
    backup = backup if backup is not None else tmp_path / "backup.db"
    backup.write_bytes(b"backup-placeholder")
    rollback_dir = rollback_dir if rollback_dir is not None else tmp_path / "config-snapshot"
    rollback_dir.mkdir(exist_ok=True)
    program = helpers + f"""
export MSYS=winsymlinks:nativestrict
log() {{ :; }}
systemctl() {{ printf '%s\\n' "$*" >> {_posix(bash, log)!r}; return 0; }}
systemd-tmpfiles() {{ :; }}
api_healthy() {{ return 0; }}
restore_config() {{ printf 'restore-config\\n' >> {_posix(bash, log)!r}; }}
restore_frontend() {{ :; }}
APP_DIR={_posix(bash, app)!r}
PREV={_posix(bash, prev)!r}
PREV_VENV_LINK=""
PREV_VENV_DIR=""
VENV_TOUCHED=0
ENGINE_WAS_ACTIVE=0
ENGINE_PROCESS_UPDATED=0
FRONTEND_BACKUP=""
FRONTEND_BACKUP_READY=0
STAGE=""
FRONTEND_STAGE=""
ROLLBACK_DIR={_posix(bash, rollback_dir)!r}
DB_PATH={_winpath(db)!r}
BACKUP_FILE={_posix(bash, backup)!r}
PYTHON_BIN={sys.executable.replace(chr(92), "/")!r}
API_WAS_ACTIVE_BEFORE=1
API_STARTED=0
rollback_release "health check failed"
printf 'status=%s\\n' "$?"
printf 'current-target=%s\\n' "$(readlink "$APP_DIR/current" 2>/dev/null || true)"
exit 0
"""
    return program, app, log, rollback_dir, backup


def test_rollback_refuses_incompatible_schema_and_leaves_api_stopped(tmp_path):
    bash = _bash()
    if bash is None:
        pytest.skip("bash is not available")
    helpers = _helpers(SCRIPT.read_text(encoding="utf-8"))
    prev = _schema_release(tmp_path / "prev", 6)
    db = _schema_db(tmp_path / "state" / "app.db", 7)
    program, app, log, rollback_dir, backup = _schema_rollback_program(
        bash, helpers, tmp_path, prev, db
    )
    result = subprocess.run(
        [bash, "-s"], input=program, capture_output=True, text=True, timeout=30
    )
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert "status=1" in result.stdout
    assert "rollback refused" in result.stderr
    assert (
        "incompatible: previous release expects schema 6 but database is 7"
        in result.stderr
    )
    assert "API stays stopped" in result.stderr
    assert "pre-deploy database backup" in result.stderr
    assert _posix(bash, backup) in result.stderr
    calls = log.read_text(encoding="utf-8")
    assert "stop vanilla-dream-radio-api.service" in calls
    assert "start vanilla-dream-radio-api.service" not in calls
    assert "restore-config" not in calls
    # The previous release is not linked in and the config snapshot is kept.
    assert not (app / "current").exists()
    assert rollback_dir.exists()
    # The database itself is untouched by the refusal.
    assert _user_version(db) == 7


def test_rollback_allows_matching_schema_and_starts_previous_release(tmp_path):
    bash = _bash()
    if bash is None:
        pytest.skip("bash is not available")
    helpers = _helpers(SCRIPT.read_text(encoding="utf-8"))
    prev = _schema_release(tmp_path / "prev", 6)
    db = _schema_db(tmp_path / "state" / "app.db", 6)
    program, app, log, _rollback_dir, _backup = _schema_rollback_program(
        bash, helpers, tmp_path, prev, db
    )
    result = subprocess.run(
        [bash, "-s"], input=program, capture_output=True, text=True, timeout=30
    )
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert "status=0" in result.stdout
    assert "rollback restored" in result.stdout
    assert "rollback refused" not in result.stderr
    calls = log.read_text(encoding="utf-8")
    assert "stop vanilla-dream-radio-api.service" in calls
    assert "restore-config" in calls
    assert "start vanilla-dream-radio-api.service" in calls
    assert calls.index("stop vanilla-dream-radio-api.service") < calls.index("restore-config")
    assert calls.index("restore-config") < calls.index("start vanilla-dream-radio-api.service")
    assert f"current-target={_posix(bash, prev)}" in result.stdout
    assert _user_version(db) == 6


def test_rollback_refuses_when_previous_release_is_missing(tmp_path):
    bash = _bash()
    if bash is None:
        pytest.skip("bash is not available")
    helpers = _helpers(SCRIPT.read_text(encoding="utf-8"))
    db = _schema_db(tmp_path / "state" / "app.db", 6)
    program, _app, log, _rollback_dir, _backup = _schema_rollback_program(
        bash, helpers, tmp_path, tmp_path / "no-such-release", db
    )
    result = subprocess.run(
        [bash, "-s"], input=program, capture_output=True, text=True, timeout=30
    )
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert "status=1" in result.stdout
    assert "previous release directory is missing" in result.stderr
    assert "start vanilla-dream-radio-api.service" not in log.read_text(encoding="utf-8")


def test_rollback_gate_is_wired_before_restore_and_keeps_backup_contract():
    text = SCRIPT.read_text(encoding="utf-8")
    body = _function("rollback_release")
    assert "rollback_schema_check" in body
    assert body.index("rollback_schema_check") < body.index(
        "systemctl start vanilla-dream-radio-api.service"
    )
    assert body.index("rollback_schema_check") < body.index("restore_config")
    assert 'DB_PATH="${VDR_DB_PATH:-/var/lib/vanilla-dream-radio/app.db}"' in text
    assert "release_schema_version" in _function("rollback_schema_check")
    schema_fn = _function("database_schema_version")
    assert "snapshot_connection" in schema_fn
    assert "mode=ro" not in schema_fn
    # The pre-deploy backup is still taken before the release venv is prepared,
    # and the rollback never copies a backup over the live database on its own.
    assert text.index('log "Backup before migration"') < text.index(
        'log "Preparing release virtualenv"'
    )
    assert 'BACKUP_FILE="$BACKUP_DIR/app-$STAMP.db"' in text
    assert "sqlite_integrity_ok" in text
    assert 'cp -a "$BACKUP_FILE"' not in text
    assert 'mv -Tf "$BACKUP_FILE"' not in text
    assert "PRAGMA user_version" not in body


@pytest.mark.skipif(os.name != 'posix', reason='Linux deployment')
@pytest.mark.parametrize('mode', ['install', 'update', 'missing', 'validate', 'reload', 'health',
                                  'tls', 'redirect', 'asset', 'invalid',
                                  'html', 'wrongjs', 'wrongmime', 'partial', 'css_only'])
def test_radio_site_transaction(tmp_path, mode):
    action = 'install' if mode in ('install', 'missing') else 'update'
    script = (SCRIPT.parent / (action + '.sh')).read_text().replace('\\\n', ' ')
    source = '. "$REL/deploy/caddy/site.sh"'
    assert script.index('[[ "$STAGED_SHA" == "$SHA" ]]') < script.index(source)
    call = next(line for line in script.splitlines() if line.startswith('radio_apply_site '))
    call = call.split('||')[0].replace('/etc/caddy', '"$PWD"')
    sites = tmp_path / 'sites'
    sites.mkdir()
    config = tmp_path / 'Caddyfile'
    shared = '# unrelated\n' if mode == 'missing' else 'import sites/*.caddy\n'
    config.write_text(shared)
    sibling = sites / 'other.caddy'
    sibling.write_text('unchanged')
    site = sites / 'vanilla-dream.caddy'
    previous = 'vanilladream.duckdns.org {\n}\n'
    if mode == 'partial':
        previous = 'old.radio.test, ' + previous
    if action == 'update':
        site.write_text(previous)
    assets = tmp_path / 'frontend-dist/assets'
    assets.mkdir(parents=True)
    (assets / 'app.js').write_text('alert(1)')
    env = 'VD_PUBLIC_BASE_URL=https://vanilladream.duckdns.org\n'
    if action == 'update':
        # Production keeps both the new primary and the legacy DuckDNS reserve.
        env += ('VD_PUBLIC_ORIGINS=https://vanilla-dream.cc.cd,'
                'https://vanilladream.duckdns.org\n')
    if mode == 'invalid':
        env = 'VD_PUBLIC_BASE_URL=https://bad.test/path\n'
    (tmp_path / 'env').write_text(env)
    program = r'''set -Eeuo pipefail
ETC_DIR=$PWD; STAGE=$PWD; APP_DIR=$PWD
sleep() { :; }
caddy() { echo validate >> calls; [[ $1 == validate && $MODE != validate ]]; }
systemctl() {
  echo "$*" >> calls
  if [[ $1 == reload && $(grep -c '^reload caddy' calls) == 2 ]]; then touch restoring; fi
  if [[ $MODE == reload && $1 == reload && ! -f failed ]]; then touch failed; return 1; fi
  return 0
}
curl() {
  local url=${!#} host status=200
  echo "$url" >> calls
  host=${url#*://}; host=${host%%/*}
  if [[ -f restoring ]]; then
    [[ $MODE != partial || $url != https://vanilladream.duckdns.org/* ]] || return 60
    MODE=restored
  fi
  if [[ "$*" == *"--write-out '%{http_code}'"* || "$*" == *"--output /dev/null"* ]]; then
    if [[ $url == https://*/radio.* || $url == http://*/radio.* || $url == https://*/api/internal/* ]]; then
      printf '404'
    elif [[ $url == https://*/api/public/stations || $url == https://*/api/public/now-playing ]]; then
      printf '200'
    else
      printf '%s' "$status"
    fi
    return 0
  fi
  if [[ $host == vanilladream.duckdns.org ]]; then
    [[ $MODE != tls || $url != https:* ]] || return 60
    [[ $MODE != redirect ]] || status=302
  fi
  case "$url" in
    */healthz) [[ $MODE != health ]] || status=503; printf '\n%s' "$status" ;;
    */api/public/stations|*/api/public/now-playing)
      printf '{"stations":[]}\n%s' "$status" ;;
    */assets/app.js)
      while [[ $1 != --output ]]; do shift; done
      printf 'alert(1)' > "$2"
      case $MODE in
        asset|partial) printf '404 text/html' ;;
        html) printf '<html>SPA</html>' > "$2"; printf '200 text/html' ;;
        wrongjs) printf 'alert(2)' > "$2"; printf '200 application/javascript' ;;
        wrongmime) printf '200 text/html' ;;
        *) printf '200 application/javascript' ;;
      esac
      return 0 ;;
    */) printf '<link href="/assets/app.css">'; [[ $MODE == css_only ]] || printf '<script src="/assets/app.js"></script>'; printf '\n%s' "$status" ;;
    *) return 1 ;;
  esac
}
''' + source + '\n' + call + ' || exit $?\n'
    result = subprocess.run(['bash', '-s'], input=program, cwd=tmp_path, text=True,
                            capture_output=True, timeout=30, env=dict(os.environ, MODE=mode,
                            REL=str(SCRIPT.parents[1]), RELEASE_VENV=sys.prefix))
    assert config.read_text() == shared and sibling.read_text() == 'unchanged'
    assert not list(sites.glob('.vdradio.*'))
    calls = (tmp_path / 'calls').read_text().splitlines() if (tmp_path / 'calls').exists() else []
    if mode in ('missing', 'invalid'):
        assert result.returncode == 1 and not calls
        return
    if mode in ('install', 'update'):
        assert result.returncode == 0, result.stderr
        rendered = site.read_text()
        assert '__' not in rendered and 'vanilladream.duckdns.org {' in rendered
        assert ('vanilla-dream.cc.cd' in rendered) == (mode == 'update')
        assert '@station_stream path_regexp' in rendered
        assert 'respond @legacy_audio 404' in rendered
        assert calls[:2] == ['validate', 'reload caddy']
    else:
        assert result.returncode == (2 if mode == 'partial' else 1), result.stderr
        assert site.read_text() == previous
        assert ('rollback incomplete' in result.stderr) == (mode == 'partial'), result.stderr
        if mode != 'validate':
            after = calls[len(calls) - calls[::-1].index('reload caddy'):]
            assert 'https://vanilladream.duckdns.org/api/public/stations' in after
            if mode == 'partial':
                assert 'https://old.radio.test/api/public/stations' in after
                assert 'https://old.radio.test/assets/app.js' in after
        assert calls.count('reload caddy') == (0 if mode == 'validate' else 2)
        for index, entry in enumerate(calls):
            if entry == 'reload caddy':
                assert calls[index - 1] == 'validate'


@pytest.mark.skipif(os.name != 'posix', reason='Linux deployment')
def test_radio_origins_follow_explicit_pool_and_legacy_default(tmp_path):
    """An explicit pool is authoritative; absent configuration keeps DuckDNS."""

    bash = _bash()
    if bash is None:
        pytest.skip("bash is not available")
    release = SCRIPT.parents[1]
    env_file = tmp_path / 'env'
    program = r'''
set -Eeuo pipefail
ETC_DIR=$PWD; STAGE=$PWD; APP_DIR=$PWD
. "$1/deploy/caddy/site.sh"
radio_render_site "$1" "$2"
'''
    run_env = dict(os.environ, RELEASE_VENV=sys.prefix)

    def render(text):
        env_file.write_text(text)
        return subprocess.run(
            [bash, '-s', '--', str(release), str(env_file)],
            input=program, cwd=tmp_path, text=True, capture_output=True,
            timeout=30, env=run_env,
        )

    explicit = render(
        'VD_PUBLIC_BASE_URL=https://new.example.test\n'
        'VD_PUBLIC_ORIGINS=https://new.example.test\n'
    )
    assert explicit.returncode == 0, explicit.stderr
    assert 'new.example.test {' in explicit.stdout
    assert 'vanilladream.duckdns.org' not in explicit.stdout

    legacy = render('VD_PUBLIC_BASE_URL=https://new.example.test\n')
    assert legacy.returncode == 0, legacy.stderr
    assert 'new.example.test' in legacy.stdout
    assert 'vanilladream.duckdns.org' in legacy.stdout

    blank = render(
        'VD_PUBLIC_BASE_URL=https://new.example.test\n'
        'VD_PUBLIC_ORIGINS=\n'
    )
    assert blank.returncode == 0, blank.stderr
    assert 'new.example.test' in blank.stdout
    assert 'vanilladream.duckdns.org' in blank.stdout

    invalid = render(
        'VD_PUBLIC_BASE_URL=https://vanilladream.duckdns.org\n'
        'VD_PUBLIC_ORIGINS=https://new.example.test\n'
    )
    assert invalid.returncode == 1
    assert 'VD_PUBLIC_BASE_URL must be included in VD_PUBLIC_ORIGINS' in invalid.stderr


def test_hidden_primary_and_serial_rollback(tmp_path):
    def stage(name, serial, address, *extra):
        return subprocess.run([sys.executable, SCRIPT.parent / 'dns/prepare.py', tmp_path / name,
            '--zone', 'radio.test', '--serial', str(serial), '--primary', '192.0.2.10',
            '--origin', address, '--rname', 'admin.owner.test',
            '--peer', 'ns1.provider.test', '192.0.2.11', '192.0.2.12', 'key.test',
            '--peer', 'ns2.other.test', '192.0.2.13', '-', '-', *extra],
            text=True, capture_output=True, timeout=30)
    first = tmp_path / 'first'
    assert stage('first', 15, '192.0.2.20').returncode == 0
    zone = (first / 'radio.zone').read_text()
    assert 'SOA hidden-primary.radio.test. admin.owner.test.' in zone
    assert 'hidden-primary.radio.test. IN A 192.0.2.10' in zone
    assert 'NS hidden-primary' not in zone and 'CNAME' not in zone
    options = (first / 'primary.options.conf').read_text()
    assert 'recursion no;' in options and 'allow-transfer { none; };' in options
    rules = (first / 'primary.zones.conf').read_text()
    assert 'allow-query { any; };' in rules and 'allow-update { none; };' in rules
    assert 'allow-transfer { { !{ !192.0.2.11; any; }; key "key.test"; }; 192.0.2.13; };' in rules
    assert 'also-notify { 192.0.2.12 key "key.test"; };' in rules
    assert stage('first', 15, '192.0.2.20', '--check').returncode != 0  # no TSIG include
    assert stage('bad', 15, '192.0.2.21', '--previous', first / 'radio.zone').returncode != 0
    assert stage('second', 16, '192.0.2.21', '--previous', first / 'radio.zone').returncode == 0
    assert stage('rollback', 17, '192.0.2.20', '--previous', tmp_path / 'second/radio.zone').returncode == 0
    assert (tmp_path / 'rollback/radio.zone').read_text() == zone.replace('( 15 ', '( 17 ')
    assert stage('bad', 16, '192.0.2.20', '--peer', '-', '192.0.2.11', '-', '-').returncode != 0


def test_dns_timer_rollback_preserves_existing_monitor(tmp_path):
    program = r'''set -euo pipefail
. "$1/dns/timers.sh"
renew=vanilla-dream-radio-dnshe-renew.timer
DNS_TIMERS+=("$renew")
systemctl() {
  case "$1" in
    is-active|is-enabled) [[ "$3" != "$renew" ]] || test -f "$1" ;;
    enable) touch is-enabled ;;
    start) touch is-active ;;
    stop) rm is-active ;;
    disable) rm is-enabled ;;
    *) return 1 ;;
  esac || return 1
  echo "$*" >> calls
}
activate_dns_timers
activate_dns_timers
restore_dns_timers
'''
    subprocess.run(['bash', '-s', '--', SCRIPT.parent], input=program, cwd=tmp_path,
                   text=True, timeout=10, check=True)
    calls = (tmp_path / 'calls').read_text().splitlines()
    assert [line for line in calls if not line.startswith('is-')] == [
        f'{verb} vanilla-dream-radio-dnshe-renew.timer' for verb in ('enable', 'start', 'stop', 'disable')]
    assert not (tmp_path / 'is-enabled').exists() and not (tmp_path / 'is-active').exists()


@pytest.mark.skipif(os.name != 'posix', reason='Linux deployment')
@pytest.mark.parametrize('failure', ['schema', 'stop-api', 'stop-timer'])
def test_early_rollback_restores_dns_timers(tmp_path, failure):
    prev = _schema_release(tmp_path / 'prev', 6)
    db = _schema_db(tmp_path / 'app.db', 7)
    before = db.read_bytes()
    helpers = _helpers(SCRIPT.read_text())
    program, app, _, snapshot, _ = _schema_rollback_program('bash', helpers, tmp_path, prev, db)
    program = program.split('rollback_release "health check failed"')[0] + r'''
set -eu
. "$1/dns/timers.sh"
failure=$2
monitor=${DNS_TIMERS[0]}
renew=vanilla-dream-radio-dnshe-renew.timer
DNS_TIMERS+=("$renew")
touch "$monitor.enabled"
systemctl() {
  echo "$*"
  case $1 in
    is-active) test -f "$3.active" ;;
    is-enabled) test -f "$3.enabled" ;;
    enable) touch "$2.enabled" ;;
    start) touch "$2.active" ;;
    stop)
      if [[ $2 == vanilla-dream-radio-api.service ]]; then [[ $failure != stop-api ]]; return; fi
      if [[ $2 == "$monitor" && $failure == stop-timer ]]; then return 1; fi
      rm "$2.active" ;;
    disable) rm "$2.enabled" ;;
    *) return 99 ;;
  esac
}
DNS_TIMERS_TOUCHED=1
activate_dns_timers
test -f "$renew.enabled" && test -f "$renew.active" || exit 10
rollback_release "health check failed" || exit $?
'''
    result = subprocess.run(['bash', '-s', '--', SCRIPT.parent, failure], cwd=tmp_path,
                            input=program, capture_output=True, text=True, timeout=10)
    print(result.stdout, result.stderr, 'rollback exit', result.returncode)
    assert result.returncode == 1
    assert ('could not stop API' if failure == 'stop-api' else 'rollback refused') in result.stderr
    assert ('DNS timer rollback incomplete' in result.stderr) == (failure == 'stop-timer')
    assert 'start vanilla-dream-radio-api.service' not in result.stdout
    assert not (app / 'current').is_symlink() and snapshot.exists() and db.read_bytes() == before
    assert [p.name for p in tmp_path.glob('*.enabled')] == ['vanilla-dream-radio-dns-monitor.timer.enabled']
    assert [p.name for p in tmp_path.glob('*.active')] == (
        ['vanilla-dream-radio-dns-monitor.timer.active'] if failure == 'stop-timer' else [])


@pytest.mark.skipif(os.name != 'posix', reason='Linux deployment')
def test_registration_status_access_migration(tmp_path):
    import fcntl
    from app import dnshe, dnshe_renew
    from app.util import utcnow, to_iso

    # Use the current uid/gid for the worker and verify the requested production identity.
    def migrate(success=True):
        program = r'''set -eu
. "$1/dns/timers.sh"
sudo() {
  [[ "$1 $2 $3 $4" == '-u vdrenew -g vdradio' ]] || return 90
  shift 4
  "$@"
}
prepare_registration_status "$PWD"
'''
        result = subprocess.run(['bash', '-s', '--', SCRIPT.parent], input=program, text=True,
                                cwd=tmp_path, capture_output=True, timeout=10)
        print('registration migration exit', result.returncode, result.stderr)
        assert result.returncode == (0 if success else 1)

    tmp_path.chmod(0o2750)
    status = tmp_path / 'registration.json'
    private = tmp_path / 'private'
    private.write_text('private')
    private.chmod(0o600)
    migrate()
    assert not status.exists()
    lock = tmp_path / 'registration.lock'
    now = utcnow()
    state = dict(domain='radio.test', checked_at=to_iso(now), last_success_at=to_iso(now), never_expires=True)
    dnshe_renew._save(status, state)
    status.chmod(0o600)
    before = status.read_bytes()
    with lock.open('a') as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        migrate(False)
        assert stat.S_IMODE(status.stat().st_mode) == 0o600
    for _ in range(2):
        migrate()
        assert status.read_bytes() == before
        dnshe_renew._save(status, state)
        assert stat.S_IMODE(status.stat().st_mode) == 0o640
        assert status.stat().st_gid == tmp_path.stat().st_gid
        assert dnshe.registration('radio.test', status, now)['error'] is None
    print('registration mode', oct(stat.S_IMODE(status.stat().st_mode)), 'group matches directory')
    status.unlink()
    status.symlink_to(private)
    migrate(False)
    status.unlink()
    os.link(private, status)
    migrate(False)
    assert all(stat.S_IMODE(p.stat().st_mode) == 0o600 for p in (private, lock))
    assert private.read_text() == 'private'

def test_shared_group_setgid_ownership_topology_for_gateway_and_stations():
    install = (SCRIPT.parent / "install.sh").read_text(encoding="utf-8")
    update = SCRIPT.read_text(encoding="utf-8")
    for text in (install, update):
        assert 'install -d -o root -g root -m 0755 /srv/vanilla-dream-radio "$STATION_ROOT"' in text
        assert 'install -d -o "$RADIO_USER" -g "$RADIO_GROUP" -m 0750 "$STATE_DIR"' in text or 'install -d -o "$RADIO_USER" -g "$RADIO_USER" -m 0750 /var/lib/vanilla-dream-radio' in text
    deploy = SCRIPT.parent
    api = (deploy / "systemd/vanilla-dream-radio-api.service").read_text(encoding="utf-8")
    api_writable = next(line for line in api.splitlines() if line.startswith("ReadWritePaths=")).split()
    assert "/srv/vanilla-dream-radio/stations" in api_writable
    assert "/opt/vanilla-dream-radio" not in " ".join(api_writable)
    station = (deploy / "systemd/vanilla-dream-radio-station@.service").read_text(encoding="utf-8")
    assert "User=vdradio-%i" in station and "Group=vdradio-%i" in station
    assert "SupplementaryGroups" not in station
    assert "UMask=0007" in station
    assert "ReadWritePaths=/srv/vanilla-dream-radio/stations/%i" in station
    provision = (deploy / "station_provision.py").read_text(encoding="utf-8")
    assert "STATION_DIR_MODE = 0o2770" in provision
    assert "STATION_FILE_MODE = 0o660" in provision
    assert "SupplementaryGroups" not in provision
    migration = (deploy / "migrate_v2.py").read_text(encoding="utf-8")
    assert "0o2770" in migration
    stationctl = (deploy / "stationctl.sh").read_text(encoding="utf-8")
    assert "fix-ownership" in stationctl
    sudoers = (deploy / "sudoers/vanilla-dream-radio").read_text(encoding="utf-8")
    assert "NOPASSWD: /usr/local/sbin/vd-stationctl" in sudoers
    assert "/usr/bin/systemctl" not in sudoers
    # Migration failure rollback: both deploy scripts pass a known manifest
    # path early and call rollback-manifest before starting the old release.
    assert 'MIGRATION_MANIFEST="/var/backups/vanilla-dream-radio/v2-migration/$MIGRATION_STAMP/manifest.json"' in install
    assert 'MIGRATION_MANIFEST="$MIGRATION_BACKUP_DIR/v2-migration/$STAMP/manifest.json"' in update
    for text in (install, update):
        assert '--manifest-path "$MIGRATION_MANIFEST"' in text
        assert 'rollback-manifest "$MIGRATION_MANIFEST"' in text
        assert text.index('MIGRATION_MANIFEST=') < text.index('migrate_v2.py" migrate')
        assert "--force" in text
    assert 'rollback-manifest "$MIGRATION_MANIFEST" --force' in update
