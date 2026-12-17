"""Provision an isolated Vanilla Dream Radio 2.2.0 station runtime.

Creates (idempotently) per-station directories, a dedicated Unix user/group
``vdradio-<station_id>``, private environment/config files, a station
Liquidsoap script with the canonical mount ``/s-<station_id>.mp3`` and unique
per-mount Icecast 2.4.4 source username/password (the global source-password
is never copied to a station), and refreshes the shared Icecast mount list.

Production runs this as root from the separate ``vanilla-dream-radio-provision``
worker service (or manually through the root-owned ``vd-stationctl`` helper);
it is never executed by the gateway sandbox. Tests run it with an isolated
``--prefix``; no system users are created and no services are signalled in that
mode.
"""

from __future__ import annotations

import argparse
import hashlib
import hmac
import os
import pwd
import grp
import re
import secrets
import shutil
import sqlite3
import stat
import subprocess
import sys
import tempfile
from pathlib import Path
from urllib.parse import quote, urlsplit

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import icecast_config  # noqa: E402
import radio_env  # noqa: E402
import system_accounts  # noqa: E402

STATION_ID_RE = re.compile(r"^st_[a-f0-9]+$")
SLUG_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,30}[a-z0-9])?$")
BITRATES = (96, 112, 128, 160, 192, 224, 256, 320)
DEFAULT_BITRATE = 128


def validate_station_id(station_id: str) -> str:
    if not isinstance(station_id, str) or not STATION_ID_RE.fullmatch(station_id):
        raise ValueError("station id must match ^st_[a-f0-9]+$")
    if len(station_id) > 24:
        raise ValueError("station id is too long")
    return station_id


def validate_slug(slug: str) -> str:
    if not isinstance(slug, str) or not SLUG_RE.fullmatch(slug):
        raise ValueError("invalid station slug")
    return slug


def validate_port(port: int) -> int:
    if isinstance(port, str):
        if not port.isdigit():
            raise ValueError("invalid station port")
        port = int(port)
    if not (8201 <= port <= 8999):
        raise ValueError("station port must be in 8201..8999")
    return port


def station_user(station_id: str) -> str:
    validate_station_id(station_id)
    name = f"vdradio-{station_id}"
    if len(name) > 32:
        raise ValueError("station service user name is too long")
    return name


def _chown(path: Path, uid: int, gid: int) -> None:
    try:
        os.chown(path, uid, gid, follow_symlinks=False)
    except PermissionError:
        if os.geteuid() == 0:
            raise


def _ensure_user(station_id: str, home: Path, create_user: bool) -> tuple[int | None, int | None]:
    name = station_user(station_id)
    if not create_user:
        return None, None
    try:
        entry = pwd.getpwnam(name)
        group = grp.getgrnam(name)
        return entry.pw_uid, group.gr_gid
    except KeyError:
        pass
    # The provisioning worker runs with a read-only /etc directory and only
    # the account database files writable; system_accounts updates those files
    # in place under /etc/.pwd.lock instead of invoking shadow-utils (which
    # creates sibling temp/lock files in /etc).
    uid, gid = system_accounts.ensure_user_group(name, home)
    try:
        entry = pwd.getpwnam(name)
    except KeyError:
        return uid, gid
    try:
        group = grp.getgrnam(name)
    except KeyError:
        return entry.pw_uid, gid
    return entry.pw_uid, group.gr_gid


STATION_DIR_MODE = 0o2770
STATION_FILE_MODE = 0o660
STATION_ETC_DIR_MODE = 0o750


def platform_group_gid(*, create_missing: bool = False) -> int:
    """Return the gid of the shared ``vdradio`` platform group.

    Production installs create this group and the gateway runs in it. The
    station user is deliberately *not* a member; station directories are
    ``2770 station-user:vdradio`` so only the station owner and the trusted
    gateway group can access them. In unprivileged isolated tests the group
    may be absent; fall back to the current gid only for test fixtures.
    """

    try:
        return grp.getgrnam("vdradio").gr_gid
    except KeyError:
        if create_missing and os.geteuid() == 0:
            gid = system_accounts.ensure_system_group("vdradio")
            try:
                return grp.getgrnam("vdradio").gr_gid
            except KeyError:
                return gid
        return os.getegid()


def platform_secret_path(
    platform: dict[str, str], override: Path | str | None = None
) -> Path:
    if override:
        return Path(override)
    if platform.get("VD_PLATFORM_SECRET_FILE"):
        return Path(platform["VD_PLATFORM_SECRET_FILE"])
    db_path = platform.get("VD_PLATFORM_DB", "/var/lib/vanilla-dream-radio/platform.db")
    return Path(db_path).parent / "platform.secret"


def load_platform_secret(path: Path) -> bytes:
    path = Path(path)
    if path.is_symlink():
        raise ValueError(f"refusing symlinked platform secret: {path}")
    if not path.is_file():
        raise ValueError(f"platform secret is missing: {path}")
    raw = path.read_bytes()
    if len(raw) < 32:
        raise ValueError(f"platform secret is invalid: {path}")
    return raw[:32]


def platform_station_token(secret: bytes, station_id: str) -> str:
    """Per-station gateway token: HMAC-SHA256(platform secret, station_id)."""

    validate_station_id(station_id)
    return hmac.new(secret, station_id.encode("utf-8"), hashlib.sha256).hexdigest()


def ensure_station_root_parents(station_root: Path) -> None:
    """Keep /srv/vanilla-dream-radio and stations/ 0755 root:root (traversal)."""

    parent = station_root.parent
    for path in (parent, station_root):
        if path.is_symlink():
            raise ValueError(f"refusing symlinked station root path: {path}")
        path.mkdir(parents=True, exist_ok=True)
        if not path.is_dir():
            raise ValueError(f"station root path is not a directory: {path}")
        if os.geteuid() == 0:
            _chown(path, 0, 0)
        try:
            os.chmod(path, 0o755)
        except PermissionError:
            if os.geteuid() == 0:
                raise


def _fix_regular_file(item: Path, uid: int, gid: int) -> None:
    st = os.lstat(item)
    if stat.S_ISLNK(st.st_mode):
        _chown(item, uid, gid)
        return
    if stat.S_ISDIR(st.st_mode):
        _chown(item, uid, gid)
        os.chmod(item, STATION_DIR_MODE)
        return
    _chown(item, uid, gid)
    if stat.S_ISREG(st.st_mode):
        owner_exec = stat.S_IMODE(st.st_mode) & stat.S_IXUSR
        os.chmod(item, STATION_FILE_MODE | owner_exec)
    else:
        try:
            os.chmod(item, STATION_FILE_MODE)
        except OSError:
            pass


def fix_station_tree(root: Path, uid: int, gid: int) -> None:
    """Recursively normalize one station data tree without following symlinks."""

    root = Path(root)
    if root.is_symlink() or not root.is_dir():
        raise ValueError(f"station data root is missing or unsafe: {root}")
    _chown(root, uid, gid)
    os.chmod(root, STATION_DIR_MODE)
    for dirpath, dirnames, filenames in os.walk(root, topdown=True, followlinks=False):
        base = Path(dirpath)
        for name in list(dirnames):
            item = base / name
            if item.is_symlink():
                _chown(item, uid, gid)
                dirnames.remove(name)
                continue
        for name in list(dirnames):
            item = base / name
            _chown(item, uid, gid)
            os.chmod(item, STATION_DIR_MODE)
        for name in filenames:
            _fix_regular_file(base / name, uid, gid)


def _station_identity(
    station_id: str,
    home: Path,
    *,
    create_user: bool,
) -> tuple[int, int, int, str, str]:
    """Return station_uid, station_primary_gid, vdradio_gid, user, group."""

    user = station_user(station_id)
    if create_user:
        uid, station_gid = _ensure_user(station_id, home, create_user=True)
        vdradio_gid = platform_group_gid(create_missing=True)
        return int(uid), int(station_gid), int(vdradio_gid), user, user
    try:
        entry = pwd.getpwnam(user)
        uid = entry.pw_uid
        station_gid = entry.pw_gid
    except KeyError:
        uid = os.getuid()
        station_gid = os.getegid()
    vdradio_gid = platform_group_gid(create_missing=False)
    return uid, station_gid, vdradio_gid, user, user


def fix_station_ownership(
    *,
    station_id: str,
    station_root: Path,
    create_user: bool | None = None,
) -> dict:
    """Repair ownership/modes after platform restore (data tree only)."""

    validate_station_id(station_id)
    station_root = Path(station_root)
    if create_user is None:
        create_user = os.geteuid() == 0 and str(station_root) == "/srv/vanilla-dream-radio/stations"
    if station_root.is_symlink():
        raise ValueError("refusing symlinked station root")
    ensure_station_root_parents(station_root)
    station_dir = station_root / station_id
    if station_dir.is_symlink() or not station_dir.is_dir():
        raise ValueError(f"station data directory is missing or unsafe: {station_dir}")
    resolved_root = station_root.resolve()
    resolved_dir = station_dir.resolve()
    if resolved_root not in resolved_dir.parents:
        raise ValueError("station path escapes its root")
    uid, station_gid, vdradio_gid, user, group = _station_identity(
        station_id, station_dir, create_user=create_user
    )
    fix_station_tree(station_dir, uid, vdradio_gid)
    return {
        "station_id": station_id,
        "station_dir": str(station_dir),
        "station_user": user,
        "station_uid": uid,
        "station_group": group,
        "station_primary_gid": station_gid,
        "vdradio_gid": vdradio_gid,
        "mode": oct(STATION_DIR_MODE),
    }


def _valid_station_dirs(station_root: Path) -> list[str]:
    """Return direct, non-symlinked ``st_<hex>`` directories under the root."""

    root = Path(station_root)
    if not root.exists():
        return []
    if root.is_symlink() or not root.is_dir():
        raise ValueError(f"station root is missing or unsafe: {root}")
    ids: list[str] = []
    for entry in sorted(root.iterdir(), key=lambda item: item.name):
        if entry.is_symlink() or not entry.is_dir():
            continue
        try:
            validate_station_id(entry.name)
        except ValueError:
            continue
        ids.append(entry.name)
    return ids


def _read_only_sqlite_connection(
    source: Path, *, timeout: float = 5.0
) -> sqlite3.Connection:
    """Open a read-only SQLite source without creating WAL/SHM sidecars.

    Existing WAL/SHM sidecar pair (an active writer) uses ``mode=ro``. A
    closed/checkpointed WAL database has no sidecars and uses
    ``mode=ro&immutable=1`` so root/update normalization never creates
    ``-wal``/``-shm`` files. Partial, symlinked, non-regular or rollback-journal
    states fail closed before SQLite can touch the filesystem.
    """

    path = Path(source)
    if path.is_symlink() or not path.is_file():
        raise ValueError(f"database is missing or unsafe: {path}")
    wal = path.with_name(path.name + "-wal")
    shm = path.with_name(path.name + "-shm")
    journal = path.with_name(path.name + "-journal")
    wal_present = wal.exists() or wal.is_symlink()
    shm_present = shm.exists() or shm.is_symlink()
    encoded = quote(str(path), safe="/")
    if wal_present or shm_present:
        if (
            not (wal_present and shm_present)
            or wal.is_symlink()
            or shm.is_symlink()
            or not wal.is_file()
            or not shm.is_file()
        ):
            raise ValueError(f"incomplete WAL sidecar state for {path}")
        return sqlite3.connect(f"file:{encoded}?mode=ro", uri=True, timeout=timeout)
    if journal.exists() or journal.is_symlink():
        raise ValueError(f"rollback journal is present for {path}")
    return sqlite3.connect(
        f"file:{encoded}?mode=ro&immutable=1", uri=True, timeout=timeout
    )


def _ready_station_ids(platform_db: Path) -> list[str] | None:
    """Read ready station ids from platform.db without writing to it.

    Returns ``None`` when the database does not exist (caller falls back to a
    validated directory scan); a present but unreadable/unsafe registry fails
    closed without creating sidecars or modifying platform state.
    """

    path = Path(platform_db)
    if not path.exists() and not path.is_symlink():
        return None
    try:
        conn = _read_only_sqlite_connection(path, timeout=5.0)
        try:
            rows = conn.execute(
                "SELECT id FROM stations WHERE provision_state = 'ready'"
            ).fetchall()
        finally:
            conn.close()
    except (sqlite3.Error, ValueError) as exc:
        raise ValueError(
            f"could not read station ids from platform database: {exc}"
        ) from exc
    ids: list[str] = []
    for row in rows:
        sid = str(row[0] or "")
        try:
            validate_station_id(sid)
        except ValueError:
            continue
        if sid not in ids:
            ids.append(sid)
    return ids


def normalize_existing_stations(
    *,
    station_root: Path,
    platform_db: Path | None = None,
    station_ids: list[str] | None = None,
    create_user: bool | None = None,
) -> list[dict]:
    """Idempotently normalize existing station data trees without downtime.

    Only direct valid ``st_<hex>`` directories inside ``station_root`` are
    touched: owner station-user, group vdradio, dirs 2770, files 0660 (app.db
    and -wal/-shm included), symlinks never followed. Platform state/secrets
    live outside this tree and are untouched. With ``platform_db`` present only
    ready registry stations are selected; otherwise valid directories are
    scanned. SQLite files are only chmod/chown'ed in place, never replaced, so
    a running station backend/engine is not interrupted.
    """

    root = Path(station_root)
    if root.is_symlink():
        raise ValueError("refusing symlinked station root")
    if root.exists() and not root.is_dir():
        raise ValueError(f"station root is not a directory: {root}")
    if station_ids is None:
        selected: list[str] | None = None
        if platform_db is not None:
            selected = _ready_station_ids(Path(platform_db))
        if selected is None:
            selected = _valid_station_dirs(root)
    else:
        selected = []
        for sid in station_ids:
            validate_station_id(sid)
            if sid not in selected:
                selected.append(sid)
    results: list[dict] = []
    for sid in selected:
        station_dir = root / sid
        if station_dir.is_symlink() or not station_dir.is_dir():
            continue
        resolved_root = root.resolve()
        resolved_dir = station_dir.resolve()
        if resolved_root not in resolved_dir.parents:
            continue
        results.append(
            fix_station_ownership(
                station_id=sid,
                station_root=root,
                create_user=create_user,
            )
        )
    return results


def _write_atomic(path: Path, text: str, mode: int) -> None:
    if path.is_symlink():
        raise ValueError(f"refusing to write through symlink: {path}")
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp = tempfile.mkstemp(prefix=".vd-", dir=str(path.parent))
    try:
        os.fchmod(fd, mode)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp, path)
        os.chmod(path, mode)
    except BaseException:
        try:
            os.unlink(temp)
        except OSError:
            pass
        raise


def _env_value(value: str) -> str:
    if re.fullmatch(r"[A-Za-z0-9_./:@,+\-]+", value):
        return value
    escaped = value.replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


def _render_env(values: dict[str, str]) -> str:
    lines = ["# Vanilla Dream Radio station environment (root-owned; no secrets in Git)."]
    for key in sorted(values):
        if not re.fullmatch(r"VD_[A-Z0-9_]+", key):
            raise ValueError(f"invalid environment key: {key}")
        value = str(values[key])
        if any(ch in value for ch in ("\n", "\r", "\0")):
            raise ValueError(f"invalid environment value for {key}")
        lines.append(f"{key}={_env_value(value)}")
    return "\n".join(lines) + "\n"


def _liquidsoap_string(value: str) -> str:
    if any(ch in value for ch in ('"', "\\", "\n", "\r")) or "#{" in value:
        raise ValueError("invalid Liquidsoap string value")
    return value


def _render_encoder(bitrate: int) -> str:
    return f"encoder_bitrate = {bitrate}\n"


def _render_station_meta(name: str, description: str, genre: str) -> str:
    return (
        f'station_name = "{_liquidsoap_string(name)}"\n'
        f'station_description = "{_liquidsoap_string(description)}"\n'
        f'station_genre = "{_liquidsoap_string(genre)}"\n'
    )


def render_station_liquidsoap(source: str, station_etc: Path) -> str:
    """Adapt the existing music-core script to a station without duplicating it."""

    base = "/etc/vanilla-dream-radio"
    station_base = str(station_etc)
    text = source.replace(f'{base}/liquidsoap.env.liq', f'{station_base}/liquidsoap.env.liq')
    text = text.replace(f'{base}/encoder.liq', f'{station_base}/encoder.liq')
    text = text.replace(f'{base}/station.liq', f'{station_base}/station.liq')
    if f"{station_base}/liquidsoap.env.liq" not in text:
        raise ValueError("Liquidsoap source has no expected include lines")
    if 'user="source",' in text:
        text = text.replace('user="source",', "user=radio_icecast_source_user,", 1)
    elif "user=radio_icecast_source_user," not in text:
        raise ValueError("Liquidsoap source output.icecast user line not found")
    if "radio_mount" not in text or "radio_icecast_source_password" not in text:
        raise ValueError("Liquidsoap source does not use the configured mount/password")
    return text


def _liquidsoap_env_values(
    *,
    station_id: str,
    station_root: Path,
    station_etc: Path,
    port: int,
    public_url: str,
    internal_token: str,
    source_user: str,
    source_password: str,
) -> dict[str, str]:
    values = {
        "runtime_dir": str(station_root / "runtime"),
        "queue_file": str(station_root / "runtime" / "engine-queue.txt"),
        "internal_url": f"http://127.0.0.1:{port}/api/internal/engine/track-start",
        "internal_token": internal_token,
        "icecast_source_user": source_user,
        "icecast_source_password": source_password,
        "mount": f"/s-{station_id}.mp3",
        "public_url": public_url,
    }
    for key, value in values.items():
        if re.search(r'["\\\r\n]|#\{', str(value)):
            raise ValueError(f"invalid Liquidsoap env value for {key}")
    return values


def _render_liquidsoap_env(values: dict[str, str]) -> str:
    return "".join(f'radio_{key} = "{value}"\n' for key, value in values.items())


def _platform_env_values(env_path: Path) -> dict[str, str]:
    fields = radio_env.load(str(env_path))
    return fields


def _normalize_public_origin(value: str | None) -> str:
    raw = str(value or "").strip().rstrip("/")
    if not raw:
        return ""
    try:
        parsed = urlsplit(raw)
    except ValueError:
        return ""
    if (
        parsed.scheme not in ("https", "http")
        or not parsed.netloc
        or parsed.path not in ("", "/")
        or parsed.query
        or parsed.fragment
        or "@" in parsed.netloc
    ):
        return ""
    return f"{parsed.scheme}://{parsed.netloc.lower()}"


def _stored_platform_primary(platform: dict[str, str]) -> str:
    db_path = platform.get("VD_PLATFORM_DB", "/var/lib/vanilla-dream-radio/platform.db")
    if not db_path:
        return ""
    path = Path(db_path)
    if path.is_symlink() or not path.is_file():
        return ""
    encoded = quote(str(path), safe="/")
    for suffix in ("?mode=ro", "?mode=ro&immutable=1"):
        try:
            conn = sqlite3.connect(f"file:{encoded}{suffix}", uri=True, timeout=1.0)
            try:
                row = conn.execute(
                    "SELECT value FROM platform_settings WHERE key = 'public_primary_url'"
                ).fetchone()
            finally:
                conn.close()
        except (sqlite3.Error, OSError):
            continue
        if row and row[0]:
            origin = _normalize_public_origin(str(row[0]))
            if origin:
                return origin
    return ""


def resolve_public_origin(platform: dict[str, str]) -> str:
    """Resolve the canonical primary origin for station env/Liquidsoap/ICY.

    ``VD_PUBLIC_ORIGINS`` is the allowlist and the persisted platform
    ``public_primary_url`` preference decides the primary role. The deployment
    ``VD_PUBLIC_BASE_URL`` value is only a legacy seed/fallback, so station
    runtime configs cannot drift to a reserve domain when the env seed does.
    """

    allowlist: list[str] = []
    for raw in str(platform.get("VD_PUBLIC_ORIGINS", "") or "").split(","):
        origin = _normalize_public_origin(raw)
        if origin and origin not in allowlist:
            allowlist.append(origin)
    seed = _normalize_public_origin(platform.get("VD_PUBLIC_BASE_URL", ""))
    if not allowlist and seed:
        allowlist.append(seed)
    stored = _stored_platform_primary(platform)
    if stored and stored in allowlist:
        return stored
    if seed and seed in allowlist:
        return seed
    if allowlist:
        return allowlist[0]
    return seed or "https://vanilladream.duckdns.org"


def _existing_secret(station_env: Path, key: str) -> str:
    if not station_env.exists() or station_env.is_symlink():
        return ""
    try:
        return radio_env.load(str(station_env)).get(key, "")
    except SystemExit:
        return ""


SOURCE_USER_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{1,63}$")
SOURCE_PASSWORD_RE = re.compile(r"^[A-Za-z0-9._~+/=-]{16,200}$")


def _valid_source_user(value: str) -> bool:
    return bool(SOURCE_USER_RE.fullmatch(value or ""))


def _valid_source_password(value: str) -> bool:
    return bool(SOURCE_PASSWORD_RE.fullmatch(value or ""))



def _resolve_run_systemctl(env_file: Path, run_systemctl: bool | None) -> bool:
    """Whether Icecast/systemd reload actions should be attempted.

    Production root operations target the real deployment (env under /etc).
    Isolated verification uses an explicit VDR_SYSTEMCTL fake; in that mode we
    must still be able to verify SIGHUP reloads without touching the host
    service manager. An explicit ``--no-systemctl`` (False) always wins.
    """

    if run_systemctl is not None:
        return bool(run_systemctl)
    if (
        env_file.resolve().parent == Path("/etc/vanilla-dream-radio")
        and os.geteuid() == 0
    ):
        return True
    return bool(os.environ.get("VDR_SYSTEMCTL"))


def ensure_station(
    *,
    station_id: str,
    slug: str,
    port: int,
    etc_dir: Path,
    station_root: Path,
    env_file: Path,
    name: str = "",
    description: str = "",
    genre: str = "",
    bitrate: int | None = None,
    liquidsoap_source: Path | None = None,
    template_path: Path | None = None,
    create_user: bool | None = None,
    run_systemctl: bool | None = None,
    update_icecast: bool = True,
    platform_secret: Path | str | None = None,
) -> dict:
    validate_station_id(station_id)
    validate_slug(slug)
    port = validate_port(port)
    if create_user is None:
        create_user = env_file.resolve().parent == Path("/etc/vanilla-dream-radio") and os.geteuid() == 0
    run_systemctl = _resolve_run_systemctl(env_file, run_systemctl)
    platform = _platform_env_values(env_file)
    if not platform:
        raise ValueError("platform environment is empty")
    if liquidsoap_source is None:
        liquidsoap_source = SCRIPT_DIR.parent / "radio" / "liquidsoap.liq"
    if template_path is None:
        template_path = SCRIPT_DIR / "icecast.xml.template"

    station_dir = station_root / station_id
    station_etc = etc_dir / "stations" / station_id
    if station_root.is_symlink() or etc_dir.is_symlink():
        raise ValueError("refusing symlinked station roots")
    station_dir.mkdir(parents=True, exist_ok=True)
    station_etc.mkdir(parents=True, exist_ok=True)
    if station_dir.is_symlink() or station_etc.is_symlink():
        raise ValueError("refusing symlinked station directory")

    ensure_station_root_parents(station_root)
    uid, station_gid, vdradio_gid, source_user, station_user_name = _station_identity(
        station_id, station_dir, create_user=bool(create_user)
    )

    # Per-station data layout: owner is the unique station uid, group is the
    # shared vdradio gateway group, mode 2770 (setgid) so new files inherit
    # group vdradio. The station user is NOT a member of vdradio and other
    # stations cannot access this tree (other=0).
    data_dirs = {
        "root": station_dir,
        "music": station_dir / "music",
        "pending": station_dir / "music" / ".pending",
        "covers": station_dir / "covers",
        "playlists": station_dir / "covers" / "playlists",
        "exports": station_dir / "exports",
        "runtime": station_dir / "runtime",
        "queue": station_dir / "runtime" / "queue",
        "logs": station_dir / "logs",
    }
    for path in data_dirs.values():
        if path.is_symlink():
            raise ValueError(f"refusing symlinked station path: {path}")
        path.mkdir(parents=True, exist_ok=True)
        os.chmod(path, STATION_DIR_MODE)
        _chown(path, uid, vdradio_gid)

    # /etc station config stays root:vdradio-<id> (private per-station group).
    os.chmod(station_etc, STATION_ETC_DIR_MODE)
    _chown(station_etc, 0, station_gid)

    station_env = station_etc / "env"
    # Icecast 2.4.4 authenticates a source against the mount block's own
    # <username>/<password> (client_check_source_auth). The global
    # <source-password> is an operator fallback for unlisted mounts and is
    # never distributed to station env/config: every station gets its own
    # username/password pair rendered into its mount block. Legacy station env
    # files that still carry the shared "source" user or the global password
    # are rotated here (single-station scope; update restarts only the affected
    # active engine).
    icecast_password_file = etc_dir / "icecast-source-password"
    global_source_password = ""
    if icecast_password_file.is_file() and not icecast_password_file.is_symlink():
        try:
            global_source_password = icecast_password_file.read_text(encoding="utf-8").strip()
        except OSError:
            global_source_password = ""
    existing_user = _existing_secret(station_env, "VD_ICECAST_SOURCE_USER")
    existing_password = _existing_secret(station_env, "VD_ICECAST_SOURCE_PASSWORD")
    shared_credentials = (
        not existing_user
        or existing_user == "source"
        or not existing_password
        or existing_password == global_source_password
        or existing_password == platform.get("VD_ICECAST_SOURCE_PASSWORD", "")
    )
    if (
        shared_credentials
        or not _valid_source_user(existing_user)
        or not _valid_source_password(existing_password)
    ):
        source_user = f"vd-{station_id}"
        source_password = secrets.token_hex(24)
    else:
        source_user = existing_user
        source_password = existing_password
    callback_token = _existing_secret(station_env, "VD_INTERNAL_TOKEN") or secrets.token_hex(32)
    secret = load_platform_secret(platform_secret_path(platform, platform_secret))
    per_station_token = platform_station_token(secret, station_id)
    public_origin = resolve_public_origin(platform)
    public_origins = platform.get("VD_PUBLIC_ORIGINS", "")
    station_public_url = public_origin.rstrip("/") + f"/{slug}/"

    env: dict[str, str] = {
        "VD_STATION_ID": station_id,
        "VD_PLATFORM_STATION_ID": station_id,
        "VD_STATION_SLUG": slug,
        "VD_STATION_PORT": str(port),
        "VD_STATION_DIR": str(station_dir),
        "VD_STATION_UNIT": f"vanilla-dream-radio-station@{station_id}.service",
        "VD_API_UNIT": f"vanilla-dream-radio-station@{station_id}.service",
        "VD_ENGINE_UNIT": f"vanilla-dream-radio-liquidsoap@{station_id}.service",
        "VD_ENGINE_LABEL": "Liquidsoap",
        "VD_PLATFORM_MODE": "1",
        "VD_PLATFORM_BASE_URL": "http://127.0.0.1:8100",
        "VD_PLATFORM_QRNG_URL": "http://127.0.0.1:8100/api/internal/platform/qrng/bytes",
        "VD_DB_PATH": str(station_dir / "app.db"),
        "VD_MUSIC_DIR": str(data_dirs["music"]),
        "VD_COVER_DIR": str(data_dirs["covers"]),
        "VD_PLAYLIST_COVER_DIR": str(data_dirs["playlists"]),
        "VD_PENDING_DIR": str(data_dirs["pending"]),
        "VD_EXPORT_DIR": str(data_dirs["exports"]),
        "VD_LOG_DIR": str(data_dirs["logs"]),
        "VD_ENGINE_DIR": str(data_dirs["runtime"]),
        "VD_ENGINE_QUEUE_FILE": str(data_dirs["runtime"] / "engine-queue.txt"),
        "VD_ENGINE_SOCKET": str(data_dirs["runtime"] / "liquidsoap.sock"),
        "VD_QUEUE_LINK_DIR": str(data_dirs["queue"]),
        "VD_ENCODER_FILE": str(station_etc / "encoder.liq"),
        "VD_STATION_FILE": str(station_etc / "station.liq"),
        "VD_ICECAST_MOUNT": f"/s-{station_id}.mp3",
        "VD_STATION_MOUNT": f"/s-{station_id}.mp3",
        "VD_ICECAST_SOURCE_USER": source_user,
        "VD_ICECAST_SOURCE_PASSWORD": source_password,
        "VD_INTERNAL_TOKEN": callback_token,
        # Per-station HMAC token derived from the platform secret; the shared
        # gateway token from /etc/vanilla-dream-radio/env is never copied.
        "VD_PLATFORM_INTERNAL_TOKEN": per_station_token,
        "VD_BACKEND_URL": f"http://127.0.0.1:{port}",
        "VD_PUBLIC_BASE_URL": public_origin,
        "VD_SECURE_COOKIES": platform.get("VD_SECURE_COOKIES", "1"),
        "VD_SCHEDULER_TICK": platform.get("VD_SCHEDULER_TICK", "1.0"),
        "VD_SCHEDULER_ENABLED": "1",
        "VD_STATION_SUDO": "0",
        # Public Icecast status endpoint; station env never contains the
        # shared Icecast admin credentials.
        "VD_ICECAST_STATS_URL": platform.get(
            "VD_ICECAST_STATS_URL", "http://127.0.0.1:8101/status-json.xsl"
        ),
        "VD_UPLOAD_TTL_HOURS": platform.get("VD_UPLOAD_TTL_HOURS", "24"),
        "VD_EXPORT_TTL_HOURS": platform.get("VD_EXPORT_TTL_HOURS", "6"),
        "VD_EXPORT_RESERVE_BYTES": platform.get("VD_EXPORT_RESERVE_BYTES", "536870912"),
        "VD_MIN_FREE_BYTES": platform.get("VD_MIN_FREE_BYTES", "3221225472"),
        "VD_HISTORY_RETENTION_DAYS": platform.get("VD_HISTORY_RETENTION_DAYS", "0"),
    }
    if public_origins:
        env["VD_PUBLIC_ORIGINS"] = public_origins
    for key in (
        "VD_ANU_API_URL",
        "VD_ANU_MONTHLY_QUOTA",
        "VD_LFDR_API_URL",
        "VD_FFMPEG_PATH",
        "VD_FPCALC_PATH",
    ):
        if platform.get(key):
            env[key] = platform[key]
    _write_atomic(station_env, _render_env(env), 0o640)
    liquid_env = _liquidsoap_env_values(
        station_id=station_id,
        station_root=station_dir,
        station_etc=station_etc,
        port=port,
        public_url=station_public_url,
        internal_token=callback_token,
        source_user=source_user,
        source_password=source_password,
    )
    _write_atomic(
        station_etc / "liquidsoap.env.liq", _render_liquidsoap_env(liquid_env), 0o640
    )
    source_text = liquidsoap_source.read_text(encoding="utf-8")
    liquidsoap_text = render_station_liquidsoap(source_text, station_etc)
    _write_atomic(station_etc / "liquidsoap.liq", liquidsoap_text, 0o640)

    encoder = station_etc / "encoder.liq"
    if not encoder.exists():
        effective_bitrate = bitrate if bitrate in BITRATES else DEFAULT_BITRATE
        _write_atomic(encoder, _render_encoder(effective_bitrate), 0o660)
    metadata = station_etc / "station.liq"
    if not metadata.exists():
        station_name = name.strip() or f"Radio {slug}"
        if len(station_name) > 200:
            station_name = station_name[:200]
        _write_atomic(
            metadata,
            _render_station_meta(
                station_name,
                description.strip()[:400],
                genre.strip()[:120],
            ),
            0o660,
        )

    # Set file ownership/modes: env/config stay read-only root:station-group,
    # encoder/station are writable by the station backend (backend rewrites
    # them on settings changes), all inside the root-owned station etc dir.
    for path, mode in (
        (station_env, 0o640),
        (station_etc / "liquidsoap.env.liq", 0o640),
        (station_etc / "liquidsoap.liq", 0o640),
        (encoder, 0o660),
        (metadata, 0o660),
    ):
        os.chmod(path, mode)
        # /etc config stays root:station-primary-group as before; the station
        # process may rewrite encoder/station.liq via group write (0660).
        _chown(path, 0, station_gid)

    # Platform metadata convenience file (matches registry.write_station_config_file).
    station_json = station_dir / "station.json"
    if not station_json.exists():
        import json

        metadata = {
            "id": station_id,
            "slug": slug,
            "name": name.strip() or f"Radio {slug}",
            "description": description.strip(),
            "genre": genre.strip(),
            "stream_name": None,
            "icon": "Orbit",
            "color": "#B9A5E8",
            "visible": True,
            "port": port,
            "paths": {
                "db": str(station_dir / "app.db"),
                "music": str(data_dirs["music"]),
                "covers": str(data_dirs["covers"]),
                "runtime": str(data_dirs["runtime"]),
                "exports": str(data_dirs["exports"]),
                "logs": str(data_dirs["logs"]),
            },
            "updated_at": None,
        }
        _write_atomic(
            station_json,
            json.dumps(metadata, ensure_ascii=False, indent=2) + "\n",
            0o640,
        )

    # Normalize the complete data tree last (including pre-existing files and
    # station.json): station-uid:vdradio, dirs 2770, files group rw other 0.
    fix_station_tree(station_dir, uid, vdradio_gid)

    if update_icecast:
        _refresh_icecast(
            etc_dir=etc_dir,
            env_path=env_file,
            stations_dir=etc_dir / "stations",
            template_path=template_path,
            run_systemctl=bool(run_systemctl),
        )

    return {
        "station_id": station_id,
        "slug": slug,
        "port": port,
        "station_dir": str(station_dir),
        "station_etc": str(station_etc),
        "station_user": station_user_name,
        "source_user": source_user,
        "source_password": source_password,
        "mount": f"/s-{station_id}.mp3",
    }


def refresh_station(
    *,
    station_id: str,
    etc_dir: Path,
    station_root: Path,
    env_file: Path,
    liquidsoap_source: Path | None = None,
    template_path: Path | None = None,
    create_user: bool | None = None,
    run_systemctl: bool | None = None,
    platform_secret: Path | str | None = None,
) -> dict:
    validate_station_id(station_id)
    station_env = etc_dir / "stations" / station_id / "env"
    if station_env.is_symlink() or not station_env.is_file():
        raise ValueError(f"station env is missing or unsafe: {station_env}")
    fields = radio_env.load(str(station_env))
    slug = validate_slug(fields.get("VD_STATION_SLUG", ""))
    port = validate_port(fields.get("VD_STATION_PORT", ""))
    return ensure_station(
        station_id=station_id,
        slug=slug,
        port=port,
        etc_dir=etc_dir,
        station_root=station_root,
        env_file=env_file,
        name="",
        description="",
        genre="",
        bitrate=None,
        liquidsoap_source=liquidsoap_source,
        template_path=template_path,
        create_user=create_user,
        run_systemctl=run_systemctl,
        platform_secret=platform_secret,
    )


def _refresh_icecast(
    *,
    etc_dir: Path,
    env_path: Path,
    stations_dir: Path,
    template_path: Path,
    run_systemctl: bool,
    force_hup: bool = False,
) -> None:
    if not template_path.exists() or env_path.resolve().parent != etc_dir.resolve():
        return
    output = etc_dir / "icecast.xml"
    before = output.read_bytes() if output.exists() else None
    try:
        text = icecast_config.render_to_file(
            template_path=template_path,
            env_path=env_path,
            stations_dir=stations_dir,
            etc_dir=etc_dir,
            output_path=output,
        )
    except ValueError as exc:
        # Missing admin password in a test fixture is not a station problem;
        # production platform env always carries it.
        if "VD_ICECAST_ADMIN_PASSWORD" in str(exc):
            return
        raise
    changed = before != text.encode("utf-8")
    if (changed or force_hup) and run_systemctl:
        _hup_icecast()


def _systemctl_binary() -> str:
    override = str(os.environ.get("VDR_SYSTEMCTL") or "").strip()
    if override:
        return override
    return "/usr/bin/systemctl"


def _hup_icecast() -> None:
    """Reload the shared Icecast config with SIGHUP; never restart it."""

    systemctl = _systemctl_binary()
    if not Path(systemctl).exists():
        raise FileNotFoundError(f"systemctl is unavailable: {systemctl}")
    active = subprocess.run(
        [systemctl, "is-active", "--quiet", "vanilla-dream-radio-icecast.service"],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    ).returncode == 0
    if active:
        subprocess.run(
            [systemctl, "kill", "-s", "HUP", "vanilla-dream-radio-icecast.service"],
            check=True,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )


def ensure_from_platform(
    *,
    station_id: str,
    etc_dir: Path,
    station_root: Path,
    env_file: Path,
    liquidsoap_source: Path | None = None,
    template_path: Path | None = None,
    create_user: bool | None = None,
    run_systemctl: bool | None = None,
    platform_secret: Path | str | None = None,
) -> dict:
    """Provision from the gateway's station.json (created by registry)."""

    import json

    validate_station_id(station_id)
    station_json = station_root / station_id / "station.json"
    if station_json.is_symlink() or not station_json.is_file():
        raise ValueError(f"station metadata is missing or unsafe: {station_json}")
    try:
        data = json.loads(station_json.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ValueError(f"station metadata is invalid: {exc}") from exc
    if not isinstance(data, dict) or str(data.get("id") or "") != station_id:
        raise ValueError("station metadata id mismatch")
    slug = validate_slug(str(data.get("slug") or ""))
    port = validate_port(data.get("port"))
    return ensure_station(
        station_id=station_id,
        slug=slug,
        port=port,
        etc_dir=etc_dir,
        station_root=station_root,
        env_file=env_file,
        name=str(data.get("name") or ""),
        description=str(data.get("description") or ""),
        genre=str(data.get("genre") or ""),
        bitrate=None,
        liquidsoap_source=liquidsoap_source,
        template_path=template_path,
        create_user=create_user,
        run_systemctl=run_systemctl,
        platform_secret=platform_secret,
    )


def remove_station(
    *,
    station_id: str,
    etc_dir: Path,
    station_root: Path,
    env_file: Path,
    template_path: Path | None = None,
    create_user: bool | None = None,
    run_systemctl: bool | None = None,
) -> None:
    validate_station_id(station_id)
    if create_user is None:
        create_user = env_file.resolve().parent == Path("/etc/vanilla-dream-radio") and os.geteuid() == 0
    run_systemctl = _resolve_run_systemctl(env_file, run_systemctl)
    if template_path is None:
        template_path = SCRIPT_DIR / "icecast.xml.template"
    station_dir = station_root / station_id
    station_etc = etc_dir / "stations" / station_id
    for parent, target in ((station_root, station_dir), (etc_dir / "stations", station_etc)):
        if parent.is_symlink():
            raise ValueError("refusing symlinked parent directory")
        if target.is_symlink():
            raise ValueError("refusing symlinked station directory")
        if target.exists():
            resolved_parent = parent.resolve()
            resolved_target = target.resolve()
            if resolved_parent not in resolved_target.parents:
                raise ValueError("station path escapes its root")
            shutil.rmtree(target)
    if create_user:
        name = station_user(station_id)
        try:
            pwd.getpwnam(name)
        except KeyError:
            pass
        else:
            # Remove only this station's account/group entries through the
            # narrow in-place helper; no shadow-utils temp files in /etc.
            system_accounts.remove_user_group(name)
    _refresh_icecast(
        etc_dir=etc_dir,
        env_path=env_file,
        stations_dir=etc_dir / "stations",
        template_path=template_path,
        run_systemctl=bool(run_systemctl),
        # Always reload after removal so a retry after a failed HUP still
        # applies the removed mount even if icecast.xml was already rendered.
        force_hup=True,
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    ensure = sub.add_parser("ensure")
    ensure.add_argument("--id", required=True)
    ensure.add_argument("--slug", required=True)
    ensure.add_argument("--port", required=True)
    ensure.add_argument("--name", default="")
    ensure.add_argument("--description", default="")
    ensure.add_argument("--genre", default="")
    ensure.add_argument("--bitrate", type=int)
    ensure.add_argument("--etc-dir", default="/etc/vanilla-dream-radio")
    ensure.add_argument("--station-root", default="/srv/vanilla-dream-radio/stations")
    ensure.add_argument("--env-file", default="/etc/vanilla-dream-radio/env")
    ensure.add_argument("--liquidsoap-source")
    ensure.add_argument("--template")
    ensure.add_argument("--no-create-user", action="store_true")
    ensure.add_argument("--no-systemctl", action="store_true")
    ensure.add_argument("--no-icecast", action="store_true")
    ensure.add_argument("--platform-secret")
    platform = sub.add_parser("ensure-from-platform")
    platform.add_argument("--id", required=True)
    platform.add_argument("--etc-dir", default="/etc/vanilla-dream-radio")
    platform.add_argument("--station-root", default="/srv/vanilla-dream-radio/stations")
    platform.add_argument("--env-file", default="/etc/vanilla-dream-radio/env")
    platform.add_argument("--liquidsoap-source")
    platform.add_argument("--template")
    platform.add_argument("--no-create-user", action="store_true")
    platform.add_argument("--no-systemctl", action="store_true")
    platform.add_argument("--platform-secret")
    refresh = sub.add_parser("refresh")
    refresh.add_argument("--id", required=True)
    refresh.add_argument("--etc-dir", default="/etc/vanilla-dream-radio")
    refresh.add_argument("--station-root", default="/srv/vanilla-dream-radio/stations")
    refresh.add_argument("--env-file", default="/etc/vanilla-dream-radio/env")
    refresh.add_argument("--liquidsoap-source")
    refresh.add_argument("--template")
    refresh.add_argument("--no-create-user", action="store_true")
    refresh.add_argument("--no-systemctl", action="store_true")
    refresh.add_argument("--platform-secret")
    fix = sub.add_parser("fix-ownership")
    fix.add_argument("--id", required=True)
    fix.add_argument("--station-root", default="/srv/vanilla-dream-radio/stations")
    fix.add_argument("--no-create-user", action="store_true")
    normalize = sub.add_parser("normalize-existing")
    normalize.add_argument("--station-root", default="/srv/vanilla-dream-radio/stations")
    normalize.add_argument("--platform-db")
    normalize.add_argument("--no-create-user", action="store_true")
    remove = sub.add_parser("remove")
    remove.add_argument("--id", required=True)
    remove.add_argument("--etc-dir", default="/etc/vanilla-dream-radio")
    remove.add_argument("--station-root", default="/srv/vanilla-dream-radio/stations")
    remove.add_argument("--env-file", default="/etc/vanilla-dream-radio/env")
    remove.add_argument("--template")
    remove.add_argument("--no-create-user", action="store_true")
    remove.add_argument("--no-systemctl", action="store_true")
    args = parser.parse_args(argv)
    try:
        if args.command == "fix-ownership":
            result = fix_station_ownership(
                station_id=args.id,
                station_root=Path(args.station_root),
                create_user=False if args.no_create_user else None,
            )
            print(f"station {result['station_id']} ownership fixed ({result['mode']})")
        elif args.command == "normalize-existing":
            normalized = normalize_existing_stations(
                station_root=Path(args.station_root),
                platform_db=Path(args.platform_db) if args.platform_db else None,
                create_user=False if args.no_create_user else None,
            )
            print(f"normalized {len(normalized)} station data trees")
        elif args.command == "ensure-from-platform":
            result = ensure_from_platform(
                station_id=args.id,
                etc_dir=Path(args.etc_dir),
                station_root=Path(args.station_root),
                env_file=Path(args.env_file),
                liquidsoap_source=Path(args.liquidsoap_source) if args.liquidsoap_source else None,
                template_path=Path(args.template) if args.template else None,
                create_user=False if args.no_create_user else None,
                run_systemctl=False if args.no_systemctl else None,
                platform_secret=Path(args.platform_secret) if args.platform_secret else None,
            )
            print(f"station {result['station_id']} provisioned from metadata")
        elif args.command == "refresh":
            result = refresh_station(
                station_id=args.id,
                etc_dir=Path(args.etc_dir),
                station_root=Path(args.station_root),
                env_file=Path(args.env_file),
                liquidsoap_source=Path(args.liquidsoap_source) if args.liquidsoap_source else None,
                template_path=Path(args.template) if args.template else None,
                create_user=False if args.no_create_user else None,
                run_systemctl=False if args.no_systemctl else None,
                platform_secret=Path(args.platform_secret) if args.platform_secret else None,
            )
            print(f"station {result['station_id']} refreshed")
        elif args.command == "ensure":
            result = ensure_station(
                station_id=args.id,
                slug=args.slug,
                port=args.port,
                etc_dir=Path(args.etc_dir),
                station_root=Path(args.station_root),
                env_file=Path(args.env_file),
                name=args.name,
                description=args.description,
                genre=args.genre,
                bitrate=args.bitrate,
                liquidsoap_source=Path(args.liquidsoap_source) if args.liquidsoap_source else None,
                template_path=Path(args.template) if args.template else None,
                create_user=False if args.no_create_user else None,
                run_systemctl=False if args.no_systemctl else None,
                update_icecast=not args.no_icecast,
                platform_secret=Path(args.platform_secret) if args.platform_secret else None,
            )
            print(f"station {result['station_id']} provisioned on 127.0.0.1:{result['port']}")
        else:
            remove_station(
                station_id=args.id,
                etc_dir=Path(args.etc_dir),
                station_root=Path(args.station_root),
                env_file=Path(args.env_file),
                template_path=Path(args.template) if args.template else None,
                create_user=False if args.no_create_user else None,
                run_systemctl=False if args.no_systemctl else None,
            )
            print(f"station {args.id} removed")
    except Exception as exc:  # noqa: BLE001 - CLI boundary
        print(f"station provision error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
