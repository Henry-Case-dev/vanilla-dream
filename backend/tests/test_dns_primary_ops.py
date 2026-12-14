"""Safety properties of deploy/dns/install_primary.sh and backup_primary.sh.

The scripts are exercised in an isolated --prefix tree with a stub systemctl, so
no test touches /etc, systemd, the real state files or BIND. The BIND utilities
are required for the configuration checks; without them the module is skipped.
"""

from __future__ import annotations

import base64
import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import tarfile

import pytest

ROOT = Path(__file__).resolve().parents[2]
INSTALL = ROOT / "deploy/dns/install_primary.sh"
BACKUP = ROOT / "deploy/dns/backup_primary.sh"
UNIT = ROOT / "deploy/systemd/vanilla-dream-radio-dns-primary.service"
KEY = "test.key"
SECRET = base64.b64encode(b"vanilla-dream-test-key-material").decode("ascii")
pytestmark = pytest.mark.skipif(
    not (shutil.which("named-checkconf") and shutil.which("named-checkzone")),
    reason="BIND utilities are not installed",
)


def _env(tmp_path: Path, *, fail_systemctl: bool = False) -> dict[str, str]:
    stub = tmp_path / "bin"
    stub.mkdir(exist_ok=True)
    calls = tmp_path / "calls"
    stub.joinpath("systemctl").write_text(
        "#!/bin/sh\n"
        f"echo \"$*\" >> {calls}\n"
        + ("exit 1\n" if fail_systemctl else "exit 0\n"),
        encoding="ascii",
    )
    stub.joinpath("systemctl").chmod(0o755)
    return dict(os.environ, PATH=f"{stub}:{os.environ['PATH']}")


def _stage(tmp_path: Path, version: str = "v1", serial: int = 1) -> Path:
    stage = tmp_path / "root/etc/bind/vanilla-dream" / version
    stage.joinpath("keys").mkdir(parents=True, mode=0o750)
    stage.joinpath(f"keys/{KEY}.conf").write_text(
        f'key "{KEY}" {{\n    algorithm hmac-sha256;\n    secret "{SECRET}";\n}};\n',
        encoding="ascii",
    )
    stage.joinpath(f"keys/{KEY}.conf").chmod(0o600)
    return stage


def _generate(tmp_path: Path, stage: Path, serial: int = 1, env: dict | None = None) -> None:
    subprocess.run(
        [
            str(INSTALL), "--prefix", str(tmp_path / "root"), "--stage", str(stage),
            "--zone", "radio.test", "--serial", str(serial),
            "--primary", "192.0.2.10", "--origin", "192.0.2.10", "--rname", "admin.owner.test",
            "--peer", "ns1.provider.test", "192.0.2.11", "192.0.2.12", KEY,
            "--peer", "ns2.other.test", "192.0.2.13", "-", "-",
        ],
        check=True, env=env or _env(tmp_path), capture_output=True, text=True, timeout=60,
    )


def _backup(tmp_path: Path, env: dict | None = None, *extra: str) -> Path:
    archive = tmp_path / "backup.tar.gz"
    subprocess.run(
        [
            str(BACKUP), "--output", str(archive), "--root-prefix", str(tmp_path / "root"),
            "--base", str(tmp_path / "root/etc/bind/vanilla-dream"),
            "--unit", str(tmp_path / "root/etc/systemd/system/vanilla-dream-radio-dns-primary.service"),
            "--radio-env", str(tmp_path / "root/etc/vanilla-dream-radio/env"),
            "--renew-env", str(tmp_path / "root/etc/vanilla-dream-dns/renew.env"),
            "--state", str(tmp_path / "root/var/lib/vanilla-dream-dns/registration.json"),
            *extra,
        ],
        check=True, env=env or _env(tmp_path), capture_output=True, text=True, timeout=60,
    )
    return archive


def _state_files(tmp_path: Path) -> None:
    root = tmp_path / "root"
    root.joinpath("etc/vanilla-dream-dns").mkdir(parents=True, mode=0o700)
    root.joinpath("etc/vanilla-dream-dns/renew.env").write_text("DNSHE_API_KEY=test\n", encoding="ascii")
    root.joinpath("var/lib/vanilla-dream-dns").mkdir(parents=True, mode=0o750)
    root.joinpath("var/lib/vanilla-dream-dns/registration.json").write_text('{"version":1}\n', encoding="ascii")
    root.joinpath("etc/vanilla-dream-radio").mkdir(parents=True, mode=0o750)
    root.joinpath("etc/vanilla-dream-radio/env").write_text("VD_DNS_DOMAIN=radio.test\n", encoding="ascii")


def _rewrite(archive: Path, target: Path, *, current: str | None = None, extra: dict[str, bytes] | None = None,
             unlisted: dict[str, bytes] | None = None, symlink: str | None = None) -> None:
    """Extract a backup, mutate it, rebuild a valid checksum sidecar."""
    work = target.parent / (target.name + ".dir")
    with tarfile.open(archive, "r:gz") as source:
        source.extractall(work, filter="data")
    if current is not None:
        manifest = work / "MANIFEST.txt"
        lines = [line for line in manifest.read_text(encoding="ascii").splitlines()
                 if not line.startswith("current=")]
        manifest.write_text("\n".join(lines + [f"current={current}"]) + "\n", encoding="ascii")
    for name, data in (extra or {}).items():
        work.joinpath(name).parent.mkdir(parents=True, exist_ok=True)
        work.joinpath(name).write_bytes(data)
    hashes = []
    for path in sorted(work.rglob("*")):
        if path.is_file() and path.name != "MANIFEST.sha256":
            hashes.append(f"{hashlib.sha256(path.read_bytes()).hexdigest()}  {path.relative_to(work)}")
    work.joinpath("MANIFEST.sha256").write_text("\n".join(hashes) + "\n", encoding="ascii")
    for name, data in (unlisted or {}).items():
        work.joinpath(name).parent.mkdir(parents=True, exist_ok=True)
        work.joinpath(name).write_bytes(data)
    with tarfile.open(target, "w:gz") as output:
        for path in sorted(work.rglob("*")):
            output.add(path, arcname=str(path.relative_to(work)), recursive=False)
        if symlink is not None:
            info = tarfile.TarInfo("etc/bind/vanilla-dream/v1/link.conf")
            info.type = tarfile.SYMTYPE
            info.linkname = symlink
            output.addfile(info)
    target.chmod(0o600)
    sidecar = target.with_name(target.name + ".sha256")
    sidecar.write_text(f"{hashlib.sha256(target.read_bytes()).hexdigest()}  {target.name}\n", encoding="ascii")
    sidecar.chmod(0o600)


def _manifest_variant(archive: Path, target: Path, mutate) -> None:
    """Rewrite MANIFEST.sha256 only, keeping every file in place."""
    work = target.parent / (target.name + ".dir")
    with tarfile.open(archive, "r:gz") as source:
        source.extractall(work, filter="data")
    manifest = work / "MANIFEST.sha256"
    lines = mutate(manifest.read_text(encoding="ascii").splitlines())
    manifest.write_text("\n".join(lines) + "\n", encoding="ascii")
    with tarfile.open(target, "w:gz") as output:
        for path in sorted(work.rglob("*")):
            output.add(path, arcname=str(path.relative_to(work)), recursive=False)
    target.chmod(0o600)
    sidecar = target.with_name(target.name + ".sha256")
    sidecar.write_text(f"{hashlib.sha256(target.read_bytes()).hexdigest()}  {target.name}\n", encoding="ascii")
    sidecar.chmod(0o600)


def _restore(tmp_path: Path, archive: Path, root: str = "restored", *extra: str):
    return subprocess.run(
        [str(INSTALL), "--prefix", str(tmp_path / root), "--restore", str(archive), *extra],
        env=_env(tmp_path), capture_output=True, text=True, timeout=60,
    )


def test_prefix_install_never_calls_systemctl(tmp_path):
    env = _env(tmp_path)
    stage = _stage(tmp_path)
    _generate(tmp_path, stage, env=env)
    assert (tmp_path / "root/etc/bind/vanilla-dream/current").is_symlink()
    assert (tmp_path / "root/etc/systemd/system/vanilla-dream-radio-dns-primary.service").read_text() == \
        UNIT.read_text()
    assert not (tmp_path / "calls").exists()


def test_check_only_writes_no_state_and_no_unit(tmp_path):
    env = _env(tmp_path)
    _state_files(tmp_path)
    stage = _stage(tmp_path)
    result = subprocess.run(
        [str(INSTALL), "--prefix", str(tmp_path / "root"), "--stage", str(stage),
         "--zone", "radio.test", "--serial", "1", "--primary", "192.0.2.10",
         "--origin", "192.0.2.10", "--rname", "admin.owner.test",
         "--peer", "ns1.provider.test", "192.0.2.11", "192.0.2.12", KEY,
         "--check-only", "--stop-system-named"],
        env=env, capture_output=True, text=True, timeout=60,
    )
    assert result.returncode == 0, result.stderr
    assert not (tmp_path / "root/etc/bind/vanilla-dream/current").exists()
    assert not (tmp_path / "root/etc/systemd/system").exists()
    assert not (tmp_path / "calls").exists()


def test_backup_refuses_existing_output_and_force_replaces(tmp_path):
    env = _env(tmp_path)
    _state_files(tmp_path)
    _generate(tmp_path, _stage(tmp_path), env=env)
    archive = _backup(tmp_path, env)
    assert archive.stat().st_mode & 0o777 == 0o600
    assert (tmp_path / "backup.tar.gz.sha256").read_text().split()[1] == "backup.tar.gz"
    again = subprocess.run(
        [str(BACKUP), "--output", str(archive), "--root-prefix", str(tmp_path / "root"),
         "--base", str(tmp_path / "root/etc/bind/vanilla-dream")],
        env=env, capture_output=True, text=True, timeout=60,
    )
    assert again.returncode == 1 and "--force" in again.stderr
    _backup(tmp_path, env, "--force")
    link = tmp_path / "link.tar.gz"
    link.symlink_to(tmp_path / "backup.tar.gz")
    refused = subprocess.run(
        [str(BACKUP), "--output", str(link), "--root-prefix", str(tmp_path / "root"),
         "--base", str(tmp_path / "root/etc/bind/vanilla-dream")],
        env=env, capture_output=True, text=True, timeout=60,
    )
    assert refused.returncode == 1 and "symlink" in refused.stderr


def test_backup_manifest_covers_manifest_txt(tmp_path):
    env = _env(tmp_path)
    _generate(tmp_path, _stage(tmp_path), env=env)
    archive = _backup(tmp_path, env)
    with tarfile.open(archive, "r:gz") as source:
        manifest = source.extractfile("MANIFEST.sha256").read().decode("ascii")
    assert any(line.split("  ", 1)[1] == "MANIFEST.txt" for line in manifest.splitlines())


def test_restore_requires_sidecar(tmp_path):
    env = _env(tmp_path)
    _generate(tmp_path, _stage(tmp_path), env=env)
    archive = _backup(tmp_path, env)
    copy = archive.with_name("nosidecar.tar.gz")
    copy.write_bytes(archive.read_bytes())
    copy.chmod(0o600)
    result = _restore(tmp_path, tmp_path / "nosidecar.tar.gz")
    assert result.returncode == 1 and "requires the checksum" in result.stderr


def test_restore_rejects_symlink_and_foreign_members(tmp_path):
    env = _env(tmp_path)
    _generate(tmp_path, _stage(tmp_path), env=env)
    archive = _backup(tmp_path, env)
    _rewrite(archive, tmp_path / "sym.tar.gz", symlink="/etc/passwd")
    result = _restore(tmp_path, tmp_path / "sym.tar.gz")
    assert result.returncode == 1 and "unsupported archive member type" in result.stderr
    _rewrite(archive, tmp_path / "foreign.tar.gz", extra={"etc/passwd": b"x"})
    result = _restore(tmp_path, tmp_path / "foreign.tar.gz")
    assert result.returncode == 1 and "unexpected archive member" in result.stderr


def test_restore_rejects_version_traversal(tmp_path):
    env = _env(tmp_path)
    _generate(tmp_path, _stage(tmp_path), env=env)
    archive = _backup(tmp_path, env)
    for name in ("../evil", "current", "a/b"):
        target = tmp_path / f"{name.replace('/', '-').replace('..', 'dot')}.tar.gz"
        _rewrite(archive, target, current=name)
        result = _restore(tmp_path, target)
        assert result.returncode == 1 and "invalid version name" in result.stderr


def test_restore_rejects_unlisted_version_file(tmp_path):
    env = _env(tmp_path)
    _generate(tmp_path, _stage(tmp_path), env=env)
    archive = _backup(tmp_path, env)
    _rewrite(archive, tmp_path / "unlisted.tar.gz",
             unlisted={"etc/bind/vanilla-dream/v1/secondary-203.0.113.9.conf": b"x\n"})
    result = _restore(tmp_path, tmp_path / "unlisted.tar.gz")
    assert result.returncode == 1 and "not covered by MANIFEST.sha256" in result.stderr


def test_restore_state_refuses_symlink_and_keeps_other_state(tmp_path):
    env = _env(tmp_path)
    _state_files(tmp_path)
    _generate(tmp_path, _stage(tmp_path), env=env)
    archive = _backup(tmp_path, env)
    root = tmp_path / "restored"
    root.joinpath("etc/vanilla-dream-radio").mkdir(parents=True, mode=0o750)
    root.joinpath("etc/vanilla-dream-radio/env").symlink_to("/nonexistent")
    result = _restore(tmp_path, archive, "restored", "--restore-state")
    assert result.returncode == 1 and "refusing to restore over the symlink" in result.stderr
    assert not root.joinpath("etc/vanilla-dream-dns/renew.env").exists()
    assert not root.joinpath("var/lib/vanilla-dream-dns/registration.json").exists()


def test_restore_rejects_manifest_path_traversal(tmp_path):
    env = _env(tmp_path)
    _generate(tmp_path, _stage(tmp_path), env=env)
    archive = _backup(tmp_path, env)
    payloads = [
        "etc/bind/vanilla-dream/v1/../../../../etc/passwd",
        "/etc/passwd",
        "etc/../etc/passwd",
        "etc/bind/vanilla-dream/v1/keys/../../../../x",
        "./etc/passwd",
        "etc/bind/vanilla-dream/v1/..\\..\\etc\\passwd",
    ]
    for index, payload in enumerate(payloads):
        target = tmp_path / f"traversal-{index}.tar.gz"
        _manifest_variant(
            archive, target,
            lambda lines, payload=payload: lines + [f"{'a' * 64}  {payload}"],
        )
        result = _restore(tmp_path, target)
        assert result.returncode == 1, payload
        assert "unsafe path in MANIFEST.sha256" in result.stderr or "not allowed" in result.stderr, result.stderr
        assert not (tmp_path / "restored/etc/bind/vanilla-dream/current").exists()


def test_restore_requires_manifest_txt_in_checksum_list(tmp_path):
    env = _env(tmp_path)
    _generate(tmp_path, _stage(tmp_path), env=env)
    archive = _backup(tmp_path, env)
    _manifest_variant(
        archive, tmp_path / "no-manifest-txt.tar.gz",
        lambda lines: [line for line in lines if not line.endswith("  MANIFEST.txt")],
    )
    result = _restore(tmp_path, tmp_path / "no-manifest-txt.tar.gz")
    assert result.returncode == 1 and "MANIFEST.txt is not covered" in result.stderr


@pytest.mark.parametrize("path", [
    "etc/systemd/system/vanilla-dream-radio-dns-primary.service",
    "etc/vanilla-dream-radio/env",
    "etc/vanilla-dream-dns/renew.env",
    "var/lib/vanilla-dream-dns/registration.json",
])
def test_restore_rejects_unlisted_archive_files(tmp_path, path):
    env = _env(tmp_path)
    _state_files(tmp_path)
    _generate(tmp_path, _stage(tmp_path), env=env)
    archive = _backup(tmp_path, env)
    target = tmp_path / "uncovered.tar.gz"
    _manifest_variant(
        archive, target,
        lambda lines: [line for line in lines if not line.endswith("  " + path)],
    )
    result = _restore(tmp_path, target)
    assert result.returncode == 1 and "not covered by MANIFEST.sha256" in result.stderr, result.stderr


def test_restore_rejects_uncovered_other_version(tmp_path):
    env = _env(tmp_path)
    _generate(tmp_path, _stage(tmp_path), env=env)
    shutil.copytree(tmp_path / "root/etc/bind/vanilla-dream/v1", tmp_path / "root/etc/bind/vanilla-dream/v2")
    archive = _backup(tmp_path, env)
    target = tmp_path / "uncovered-version.tar.gz"
    _manifest_variant(
        archive, target,
        lambda lines: [line for line in lines if not line.endswith("  etc/bind/vanilla-dream/v2/primary.conf")],
    )
    result = _restore(tmp_path, target)
    assert result.returncode == 1 and "not covered by MANIFEST.sha256" in result.stderr


def test_ipv6_secondary_names_are_accepted(tmp_path):
    env = _env(tmp_path)
    stage = tmp_path / "root/etc/bind/vanilla-dream/v6"
    stage.joinpath("keys").mkdir(parents=True, mode=0o750)
    stage.joinpath(f"keys/{KEY}.conf").write_text(
        f'key "{KEY}" {{\n    algorithm hmac-sha256;\n    secret "{SECRET}";\n}};\n', encoding="ascii"
    )
    stage.joinpath(f"keys/{KEY}.conf").chmod(0o600)
    subprocess.run(
        [
            str(INSTALL), "--prefix", str(tmp_path / "root"), "--stage", str(stage),
            "--zone", "radio6.test", "--serial", "1",
            "--primary", "2001:db8::10", "--origin", "192.0.2.10", "--rname", "admin.owner.test",
            "--peer", "ns1.provider.test", "2001:db8::11", "2001:db8::12", KEY,
            "--peer", "ns2.other.test", "2001:db8::13", "-", "-",
        ],
        check=True, env=env, capture_output=True, text=True, timeout=60,
    )
    assert stage.joinpath("check-secondary-2001:db8::11.conf").is_file()
    archive = _backup(tmp_path, env)
    with tarfile.open(archive, "r:gz") as source:
        names = source.getnames()
    assert "etc/bind/vanilla-dream/v6/check-secondary-2001:db8::11.conf" in names
    result = _restore(tmp_path, archive, "ipv6-restored")
    assert result.returncode == 0, result.stderr
    assert (tmp_path / "ipv6-restored/etc/bind/vanilla-dream/v6/check-secondary-2001:db8::11.conf").is_file()


def test_restore_state_rejects_hard_linked_target(tmp_path):
    env = _env(tmp_path)
    _state_files(tmp_path)
    _generate(tmp_path, _stage(tmp_path), env=env)
    archive = _backup(tmp_path, env)
    root = tmp_path / "restored"
    root.joinpath("etc/vanilla-dream-radio").mkdir(parents=True, mode=0o750)
    other = root / "other"
    other.write_bytes((tmp_path / "root/etc/vanilla-dream-radio/env").read_bytes())
    os.link(other, root / "etc/vanilla-dream-radio/env")
    result = _restore(tmp_path, archive, "restored", "--restore-state")
    assert result.returncode == 1 and "multiple hard links" in result.stderr
