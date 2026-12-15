"""Narrow system account/group maintenance for the provisioning worker.

The root provisioning worker runs under ``ProtectSystem=strict`` with only the
specific account database files writable, not ``/etc`` as a directory.
shadow-utils ``useradd``/``groupadd`` create sibling temporary and lock files in
``/etc`` (``/etc/passwd+``, ``/etc/passwd.<pid>``, ``/etc/passwd.lock``) and
rename over the database, so they cannot run inside that boundary.

This module performs the small subset the platform needs: create a locked
system group/user with a unique UID/GID and remove only one station's entries.
It uses the standard ``/etc/.pwd.lock`` advisory lock, appends new entries to
the existing database files without replacing them, keeps a root-only backup
of each changed file under ``/etc/vanilla-dream-radio/account-backups``, and
never follows symlinks.
"""

from __future__ import annotations

import fcntl
import os
import re
import stat
import tempfile
import time
from pathlib import Path

DEFAULT_ETC = Path("/etc")
NAME_RE = re.compile(r"^[a-z_][a-z0-9_-]{0,31}$")
LOGIN_DEF_RE = re.compile(r"^\s*([A-Z0-9_]+)\s+([0-9]+)\s*$")


class AccountError(RuntimeError):
    pass


def _validate_name(name: str) -> str:
    if not isinstance(name, str) or not NAME_RE.fullmatch(name):
        raise AccountError("invalid account name")
    return name


def _lstat_regular(path: Path) -> os.stat_result:
    try:
        st = os.lstat(path)
    except FileNotFoundError as exc:
        raise AccountError(f"account file is missing: {path}") from exc
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
        raise AccountError(f"account file is unsafe: {path}")
    if os.geteuid() == 0 and st.st_uid != 0:
        raise AccountError(f"account file is not root-owned: {path}")
    return st


def _read_text(path: Path) -> str:
    _lstat_regular(path)
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(path, flags)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise AccountError(f"account file is unsafe: {path}")
        chunks: list[bytes] = []
        while True:
            chunk = os.read(fd, 65536)
            if not chunk:
                break
            chunks.append(chunk)
        return b"".join(chunks).decode("utf-8")
    finally:
        os.close(fd)


def _backup(path: Path, content: str, backup_dir: Path) -> None:
    if backup_dir.is_symlink():
        raise AccountError("account backup directory is a symlink")
    backup_dir.mkdir(parents=True, mode=0o700, exist_ok=True)
    st_dir = os.lstat(backup_dir)
    if stat.S_ISLNK(st_dir.st_mode) or not stat.S_ISDIR(st_dir.st_mode):
        raise AccountError("account backup directory is unsafe")
    if os.geteuid() == 0 and st_dir.st_uid != 0:
        raise AccountError("account backup directory is not root-owned")
    os.chmod(backup_dir, 0o700)
    target = backup_dir / f"{path.name}.bak"
    try:
        st_target = os.lstat(target)
    except FileNotFoundError:
        st_target = None
    if st_target is not None and (stat.S_ISLNK(st_target.st_mode) or not stat.S_ISREG(st_target.st_mode)):
        raise AccountError("account backup target is unsafe")
    fd, temp = tempfile.mkstemp(prefix=".account-", dir=str(backup_dir))
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp, target)
        os.chmod(target, 0o600)
    except BaseException:
        try:
            os.unlink(temp)
        except OSError:
            pass
        raise


def _append_line(path: Path, old_content: str, line: str) -> None:
    if "\n" in line or "\r" in line or ":" not in line:
        raise AccountError("invalid account line")
    flags = os.O_WRONLY | os.O_APPEND | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(path, flags)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise AccountError(f"account file is unsafe: {path}")
        prefix = "" if (not old_content or old_content.endswith("\n")) else "\n"
        data = (prefix + line + "\n").encode("utf-8")
        view = memoryview(data)
        while view:
            written = os.write(fd, view)
            if written <= 0:
                raise AccountError("could not append account entry")
            view = view[written:]
        os.fsync(fd)
    finally:
        os.close(fd)


def _replace_in_place(path: Path, old_content: str, new_content: str, backup_dir: Path) -> None:
    st_before = _lstat_regular(path)
    _backup(path, old_content, backup_dir)
    flags = os.O_WRONLY | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(path, flags)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or (st.st_dev, st.st_ino) != (
            st_before.st_dev,
            st_before.st_ino,
        ):
            raise AccountError(f"account file changed: {path}")
        data = new_content.encode("utf-8")
        offset = 0
        while offset < len(data):
            written = os.pwrite(fd, data[offset:], offset)
            if written <= 0:
                raise AccountError("could not write account file")
            offset += written
        os.ftruncate(fd, len(data))
        os.fsync(fd)
    finally:
        os.close(fd)


def _load_lines(path: Path) -> tuple[str, list[str]]:
    text = _read_text(path)
    return text, text.splitlines()


def _render_lines(lines: list[str]) -> str:
    return "\n".join(lines) + ("\n" if lines else "")


def _find_entry(lines: list[str], name: str) -> tuple[int, list[str]] | None:
    for index, line in enumerate(lines):
        if not line or line.startswith("#"):
            continue
        parts = line.split(":")
        if parts and parts[0] == name:
            return index, parts
    return None


def _used_ids(lines: list[str], field: int) -> set[int]:
    used: set[int] = set()
    for line in lines:
        if not line or line.startswith("#"):
            continue
        parts = line.split(":")
        if len(parts) > field:
            try:
                used.add(int(parts[field]))
            except ValueError:
                continue
    return used


def _login_defs(etc_dir: Path) -> dict[str, int]:
    values = {
        "SYS_UID_MIN": 100,
        "SYS_UID_MAX": 999,
        "SYS_GID_MIN": 100,
        "SYS_GID_MAX": 999,
        "PASS_MAX_DAYS": 99999,
        "PASS_WARN_AGE": 7,
    }
    path = etc_dir / "login.defs"
    try:
        text = _read_text(path)
    except AccountError:
        return values
    for line in text.splitlines():
        if line.lstrip().startswith("#"):
            continue
        match = LOGIN_DEF_RE.match(line)
        if match and match.group(1) in values:
            values[match.group(1)] = int(match.group(2))
    return values


def _allocate_id(used: set[int], low: int, high: int) -> int:
    if low < 1 or high < low:
        raise AccountError("invalid system id range")
    for candidate in range(high, low - 1, -1):
        if candidate not in used:
            return candidate
    raise AccountError("no free system id")


class _AccountLock:
    def __init__(self, etc_dir: Path) -> None:
        self.path = etc_dir / ".pwd.lock"
        self.fd: int | None = None

    def __enter__(self) -> None:
        _lstat_regular(self.path)
        flags = os.O_RDWR | getattr(os, "O_NOFOLLOW", 0)
        self.fd = os.open(self.path, flags)
        try:
            fcntl.lockf(self.fd, fcntl.LOCK_EX)
        except BaseException:
            os.close(self.fd)
            self.fd = None
            raise

    def __exit__(self, exc_type, exc, tb) -> None:
        if self.fd is not None:
            try:
                fcntl.lockf(self.fd, fcntl.LOCK_UN)
            finally:
                os.close(self.fd)
                self.fd = None


def _default_backup_dir(etc_dir: Path) -> Path:
    return etc_dir / "vanilla-dream-radio" / "account-backups"


def ensure_system_group(
    name: str,
    *,
    etc_dir: Path | str = DEFAULT_ETC,
    backup_dir: Path | str | None = None,
) -> int:
    """Create a locked system group if absent; return its GID."""

    name = _validate_name(name)
    etc = Path(etc_dir)
    backups = Path(backup_dir) if backup_dir is not None else _default_backup_dir(etc)
    group_path = etc / "group"
    gshadow_path = etc / "gshadow"
    with _AccountLock(etc):
        group_text, group_lines = _load_lines(group_path)
        gshadow_text, gshadow_lines = _load_lines(gshadow_path)
        existing = _find_entry(group_lines, name)
        if existing is not None:
            if _find_entry(gshadow_lines, name) is None:
                _backup(gshadow_path, gshadow_text, backups)
                _append_line(gshadow_path, gshadow_text, f"{name}:!::")
            return int(existing[1][2])
        defs = _login_defs(etc)
        used = _used_ids(group_lines, 2)
        gid = _allocate_id(used, defs["SYS_GID_MIN"], defs["SYS_GID_MAX"])
        _backup(group_path, group_text, backups)
        _append_line(group_path, group_text, f"{name}:x:{gid}:")
        if _find_entry(gshadow_lines, name) is None:
            _backup(gshadow_path, gshadow_text, backups)
            _append_line(gshadow_path, gshadow_text, f"{name}:!::")
        return gid


def ensure_user_group(
    name: str,
    home: Path | str,
    *,
    etc_dir: Path | str = DEFAULT_ETC,
    backup_dir: Path | str | None = None,
) -> tuple[int, int]:
    """Create a locked system user/group pair if absent; return (uid, gid)."""

    name = _validate_name(name)
    home_text = str(home)
    if not home_text or any(ch in home_text for ch in (":", "\n", "\r", "\0")):
        raise AccountError("invalid account home path")
    etc = Path(etc_dir)
    backups = Path(backup_dir) if backup_dir is not None else _default_backup_dir(etc)
    passwd_path = etc / "passwd"
    shadow_path = etc / "shadow"
    group_path = etc / "group"
    gshadow_path = etc / "gshadow"
    with _AccountLock(etc):
        passwd_text, passwd_lines = _load_lines(passwd_path)
        shadow_text, shadow_lines = _load_lines(shadow_path)
        group_text, group_lines = _load_lines(group_path)
        gshadow_text, gshadow_lines = _load_lines(gshadow_path)
        defs = _login_defs(etc)

        user = _find_entry(passwd_lines, name)
        group = _find_entry(group_lines, name)
        if group is None:
            used_gids = _used_ids(group_lines, 2)
            if user is not None and len(user[1]) > 3:
                preferred = int(user[1][3])
                gid = preferred if preferred > 0 and preferred not in used_gids else _allocate_id(
                    used_gids, defs["SYS_GID_MIN"], defs["SYS_GID_MAX"]
                )
            else:
                gid = _allocate_id(used_gids, defs["SYS_GID_MIN"], defs["SYS_GID_MAX"])
            _backup(group_path, group_text, backups)
            _append_line(group_path, group_text, f"{name}:x:{gid}:")
            group_text += ("" if group_text.endswith("\n") or not group_text else "\n") + f"{name}:x:{gid}:\n"
            group = _find_entry(group_lines + [f"{name}:x:{gid}:"], name)
            group_lines = group_lines + [f"{name}:x:{gid}:"]
        else:
            gid = int(group[1][2])

        if _find_entry(gshadow_lines, name) is None:
            _backup(gshadow_path, gshadow_text, backups)
            _append_line(gshadow_path, gshadow_text, f"{name}:!::")
            gshadow_lines = gshadow_lines + [f"{name}:!::"]

        if user is not None:
            uid = int(user[1][2])
            if _find_entry(shadow_lines, name) is None:
                days = int(time.time() // 86400)
                shadow_line = (
                    f"{name}:!:{days}:0:{defs['PASS_MAX_DAYS']}:{defs['PASS_WARN_AGE']}:::"
                )
                _backup(shadow_path, shadow_text, backups)
                _append_line(shadow_path, shadow_text, shadow_line)
            return uid, gid

        used_uids = _used_ids(passwd_lines, 2)
        uid = _allocate_id(used_uids, defs["SYS_UID_MIN"], defs["SYS_UID_MAX"])
        passwd_line = f"{name}:x:{uid}:{gid}:Vanilla Dream Radio station:{home_text}:/usr/sbin/nologin"
        _backup(passwd_path, passwd_text, backups)
        _append_line(passwd_path, passwd_text, passwd_line)
        days = int(time.time() // 86400)
        shadow_line = (
            f"{name}:!:{days}:0:{defs['PASS_MAX_DAYS']}:{defs['PASS_WARN_AGE']}:::"
        )
        _backup(shadow_path, shadow_text, backups)
        _append_line(shadow_path, shadow_text, shadow_line)
        return uid, gid


def remove_user_group(
    name: str,
    *,
    etc_dir: Path | str = DEFAULT_ETC,
    backup_dir: Path | str | None = None,
) -> bool:
    """Remove one account/group (exact name) from the account databases."""

    name = _validate_name(name)
    etc = Path(etc_dir)
    backups = Path(backup_dir) if backup_dir is not None else _default_backup_dir(etc)
    paths = (
        etc / "passwd",
        etc / "shadow",
        etc / "group",
        etc / "gshadow",
    )
    changed = False
    with _AccountLock(etc):
        for path in paths:
            old_text, lines = _load_lines(path)
            kept = []
            removed = False
            for line in lines:
                if not line or line.startswith("#"):
                    kept.append(line)
                    continue
                parts = line.split(":")
                if parts and parts[0] == name:
                    removed = True
                    continue
                kept.append(line)
            if not removed:
                continue
            new_text = _render_lines(kept)
            _replace_in_place(path, old_text, new_text, backups)
            changed = True
    return changed
