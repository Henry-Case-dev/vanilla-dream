#!/usr/bin/env python3
"""Narrow root provisioning worker for Vanilla Dream Radio 2.2.0.

The platform gateway runs as the unprivileged ``vdradio`` user inside a
systemd sandbox with ``ProtectSystem=strict`` and no write access to
``/etc``, system accounts or systemd units. This small root service runs
outside that mount namespace (a separate systemd unit, never a child of the
gateway) and executes a fixed, validated vocabulary of station operations on
its behalf over a local UNIX socket.

Protocol (one JSON object per line, one response line per connection):

  request:  {"token": "<hmac>", "action": "...", "station_id": "st_...",
             "slug": "...", "port": 8201, "name": "...",
             "correlation_id": "..."}
  response: {"ok": true|false, "action": "...", "code": "...",
             "correlation_id": "...", "detail": "..."?}

``token`` is ``HMAC-SHA256(platform.secret[:32], b"provision-worker")`` in
hex. The worker never accepts paths, shell strings or arbitrary arguments; it
constructs fixed argv arrays for the root-owned ``vd-stationctl`` helper
(which in turn calls ``deploy/station_provision.py`` and ``systemctl``).
Secrets, environment dumps and raw stderr are never logged or returned.
"""

from __future__ import annotations

import argparse
import errno
import grp
import hashlib
import hmac
import json
import os
import pwd
import re
import secrets
import signal
import socket
import socketserver
import sqlite3
import stat
import struct
import subprocess
import sys
import threading
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote

DEFAULT_SOCKET = "/run/vanilla-dream-radio/provision.sock"
DEFAULT_SECRET = "/var/lib/vanilla-dream-radio/platform.secret"
DEFAULT_PLATFORM_DB = "/var/lib/vanilla-dream-radio/platform.db"
DEFAULT_STATIONCTL = "/usr/local/sbin/vd-stationctl"
DEFAULT_RELEASE_DIR = "/opt/vanilla-dream-radio/current"
DEFAULT_SYSTEMCTL = "/usr/bin/systemctl"
DEFAULT_PYTHON = "/usr/bin/python3"
MAX_REQUEST_BYTES = 16 * 1024
READ_TIMEOUT = 10.0

# Fixed vocabulary. Restart methods for a single unit are included because the
# existing platform RuntimeRunner exposes them; they are still station-id-only
# fixed unit operations, never arbitrary systemctl arguments.
ALLOWED_ACTIONS = frozenset(
    {
        "start",
        "stop",
        "restart",
        "status",
        "provision",
        "deprovision",
        "fix_ownership",
        "sync_icecast",
        "start_backend",
        "stop_backend",
        "restart_backend",
        "start_engine",
        "stop_engine",
        "restart_engine",
        "platform_restart",
    }
)
REQUEST_KEYS = frozenset(
    {
        "token",
        "action",
        "station_id",
        "slug",
        "port",
        "name",
        "correlation_id",
        "operation_id",
    }
)
STATION_ID_RE = re.compile(r"^st_[a-f0-9]+$")
SLUG_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,30}[a-z0-9])?$")
CORRELATION_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
OPERATION_ID_RE = re.compile(r"^op_[a-f0-9]{16}$")

# action -> stationctl argv after the executable (with {id} placeholder).
SIMPLE_UNIT_ACTIONS = {
    "start": ("start",),
    "stop": ("stop",),
    "restart": ("restart",),
    "start_backend": ("start", "station"),
    "stop_backend": ("stop", "station"),
    "restart_backend": ("restart", "station"),
    "start_engine": ("start", "engine"),
    "stop_engine": ("stop", "engine"),
    "restart_engine": ("restart", "engine"),
}
SIMPLE_ID_ACTIONS = {
    "deprovision": ("deprovision",),
    "fix_ownership": ("fix-ownership",),
}

_MUTATION_LOCK = threading.Lock()


def log_event(**fields: object) -> None:
    """Write a sanitized single-line event to stderr (systemd journal)."""

    parts = ["vd-provision-worker"]
    for key in (
        "event",
        "correlation_id",
        "action",
        "station_id",
        "code",
        "stage",
        "rc",
        "errno",
    ):
        if key in fields and fields[key] is not None:
            value = str(fields[key])
            if not re.fullmatch(r"[A-Za-z0-9._:=-]{0,80}", value):
                value = "sanitized"
            parts.append(f"{key}={value}")
    sys.stderr.write(" ".join(parts) + "\n")
    sys.stderr.flush()


def load_platform_secret(path: Path) -> bytes:
    """Read the same 32-byte secret used by platform/station tokens."""

    candidate = Path(path)
    try:
        st = os.lstat(candidate)
    except FileNotFoundError as exc:
        raise OSError(errno.ENOENT, "platform secret missing") from exc
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
        raise OSError(errno.EINVAL, "platform secret is unsafe")
    if st.st_mode & 0o002:
        raise OSError(errno.EACCES, "platform secret is world-writable")
    flags = os.O_RDONLY
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    fd = os.open(candidate, flags)
    try:
        st_fd = os.fstat(fd)
        if not stat.S_ISREG(st_fd.st_mode) or (st_fd.st_dev, st_fd.st_ino) != (
            st.st_dev,
            st.st_ino,
        ):
            raise OSError(errno.EINVAL, "platform secret changed")
        raw = os.read(fd, 4096)
    finally:
        os.close(fd)
    if len(raw) < 32:
        raise OSError(errno.EINVAL, "platform secret is invalid")
    return raw[:32]


def provision_worker_token(secret: bytes) -> str:
    """HMAC-SHA256(platform.secret[:32], b"provision-worker") hex."""

    key = bytes(secret)[:32]
    if len(key) < 32:
        raise ValueError("platform secret must be at least 32 bytes")
    return hmac.new(key, b"provision-worker", hashlib.sha256).hexdigest()


def validate_station_id(value: object) -> str:
    if not isinstance(value, str) or not STATION_ID_RE.fullmatch(value) or len(value) > 24:
        raise RequestError("invalid_request", "invalid station id")
    return value


def validate_slug(value: object) -> str:
    if not isinstance(value, str) or not SLUG_RE.fullmatch(value):
        raise RequestError("invalid_request", "invalid station slug")
    return value


def validate_port(value: object) -> int:
    if isinstance(value, bool):
        raise RequestError("invalid_request", "invalid station port")
    if isinstance(value, int):
        port = value
    elif isinstance(value, str) and value.isdigit():
        port = int(value)
    else:
        raise RequestError("invalid_request", "invalid station port")
    if not 8201 <= port <= 8999:
        raise RequestError("invalid_request", "invalid station port")
    return port


def validate_operation_id(value: object) -> str:
    if not isinstance(value, str) or not OPERATION_ID_RE.fullmatch(value):
        raise RequestError("invalid_request", "invalid platform operation id")
    return value


def validate_name(value: object) -> str:
    if value is None:
        return ""
    if not isinstance(value, str):
        raise RequestError("invalid_request", "invalid station name")
    if len(value) > 200:
        raise RequestError("invalid_request", "invalid station name")
    if any(ch in value for ch in ('"', "\\", "#{", "\r", "\n", "\0")):
        raise RequestError("invalid_request", "invalid station name")
    if any(ord(ch) < 32 for ch in value):
        raise RequestError("invalid_request", "invalid station name")
    return value


class RequestError(Exception):
    def __init__(self, code: str, detail: str) -> None:
        super().__init__(detail)
        self.code = code
        self.detail = detail
        self.action = ""
        self.correlation_id = ""


class WorkerFailure(Exception):
    def __init__(self, code: str, detail: str, rc: int | None = None, errno_value: int | None = None) -> None:
        super().__init__(detail)
        self.code = code
        self.detail = detail
        self.rc = rc
        self.errno_value = errno_value


@dataclass(frozen=True)
class WorkerConfig:
    socket_path: Path
    secret_path: Path
    prefix: Path | None
    release_dir: Path
    stationctl: Path
    systemctl: Path
    python: Path
    timeout: float


@dataclass(frozen=True)
class ValidatedRequest:
    action: str
    correlation_id: str
    station_id: str | None
    slug: str | None
    port: int | None
    name: str | None
    operation_id: str | None = None


def _correlation_from(data: dict, supplied: object) -> str:
    if supplied is None:
        return secrets.token_hex(8)
    if isinstance(supplied, str) and CORRELATION_RE.fullmatch(supplied):
        return supplied
    raise RequestError("invalid_request", "invalid correlation id")


def validate_request(
    raw: bytes, cfg: WorkerConfig
) -> tuple[ValidatedRequest, str]:
    """Validate framing, token and fields; returns (request, action-for-log)."""

    if len(raw) > MAX_REQUEST_BYTES:
        raise RequestError("invalid_request", "request too large")
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise RequestError("invalid_request", "invalid encoding") from exc
    try:
        data = json.loads(text)
    except (ValueError, TypeError) as exc:
        raise RequestError("invalid_request", "invalid json") from exc
    if not isinstance(data, dict):
        raise RequestError("invalid_request", "request must be an object")

    safe_action = data.get("action") if isinstance(data.get("action"), str) and data.get("action") in ALLOWED_ACTIONS else "-"
    try:
        supplied_corr = data.get("correlation_id")
        corr = (
            supplied_corr
            if isinstance(supplied_corr, str) and CORRELATION_RE.fullmatch(supplied_corr)
            else None
        ) or secrets.token_hex(8)
    except Exception:  # pragma: no cover - defensive
        corr = secrets.token_hex(8)
    try:
        try:
            secret = load_platform_secret(cfg.secret_path)
        except OSError:
            raise RequestError("unavailable", "platform secret is unavailable")
        expected = provision_worker_token(secret)
        token = data.get("token")
        if not isinstance(token, str) or not hmac.compare_digest(token, expected):
            raise RequestError("unauthorized", "invalid token")
        if set(data) - REQUEST_KEYS:
            raise RequestError("invalid_request", "unexpected field")
        try:
            corr = _correlation_from(data, data.get("correlation_id"))
        except RequestError:
            raise
        action = data.get("action")
        if not isinstance(action, str) or action not in ALLOWED_ACTIONS:
            raise RequestError("unsupported_action", "unsupported action")
        station_id_raw = data.get("station_id")
        slug_raw = data.get("slug")
        port_raw = data.get("port")
        name_raw = data.get("name")

        operation_id = None
        if action == "platform_restart":
            if station_id_raw not in (None, ""):
                raise RequestError("invalid_request", "unexpected station id")
            station_id = None
            operation_id = validate_operation_id(data.get("operation_id"))
        elif action in {"sync_icecast", "status"}:
            if station_id_raw in (None, ""):
                station_id = None
            else:
                station_id = validate_station_id(station_id_raw)
        else:
            station_id = validate_station_id(station_id_raw)

        if action != "platform_restart" and data.get("operation_id") not in (None, ""):
            raise RequestError("invalid_request", "unexpected field")
        if action == "provision":
            slug = validate_slug(slug_raw)
            if port_raw is None:
                raise RequestError("invalid_request", "invalid station port")
            port = validate_port(port_raw)
            name = validate_name(name_raw)
            req = ValidatedRequest(action, corr, station_id, slug, port, name)
        elif action == "platform_restart":
            if slug_raw not in (None, "") or port_raw is not None or name_raw not in (None, ""):
                raise RequestError("invalid_request", "unexpected field")
            req = ValidatedRequest(
                action, corr, None, None, None, None, operation_id=operation_id
            )
        else:
            if slug_raw not in (None, "") or port_raw is not None or name_raw not in (None, ""):
                raise RequestError("invalid_request", "unexpected field")
            if action == "sync_icecast" and station_id is not None:
                raise RequestError("invalid_request", "unexpected station id")
            req = ValidatedRequest(action, corr, station_id, None, None, None)
        return req, action
    except RequestError as exc:
        exc.action = safe_action
        exc.correlation_id = corr
        safe_station = data.get("station_id")
        if not (
            isinstance(safe_station, str)
            and STATION_ID_RE.fullmatch(safe_station)
            and len(safe_station) <= 24
        ):
            safe_station = None
        log_event(
            event="rejected",
            correlation_id=corr,
            action=safe_action,
            station_id=safe_station,
            code=exc.code,
        )
        raise


def response(
    ok: bool,
    action: object,
    code: str,
    correlation_id: str,
    detail: str | None = None,
) -> dict:
    payload: dict = {
        "ok": bool(ok),
        "action": action if isinstance(action, str) else "",
        "code": code,
        "correlation_id": correlation_id,
    }
    if detail:
        payload["detail"] = detail
    return payload


def _child_env(cfg: WorkerConfig) -> dict[str, str]:
    env = {
        "PATH": "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin",
        "LANG": "C.UTF-8",
        "LC_ALL": "C.UTF-8",
    }
    if cfg.prefix is not None:
        env.update(
            {
                "VDR_PREFIX": str(cfg.prefix),
                "VDR_RELEASE_DIR": str(cfg.release_dir),
                "VDR_SYSTEMCTL": str(cfg.systemctl),
                "VDR_PYTHON": str(cfg.python),
                "VDR_PLATFORM_SECRET": str(cfg.secret_path),
            }
        )
    return env


def _validate_stationctl(cfg: WorkerConfig) -> None:
    script = cfg.stationctl
    try:
        st = os.lstat(script)
    except OSError as exc:
        raise WorkerFailure("unavailable", "provisioning helper unavailable", errno_value=exc.errno) from exc
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
        raise WorkerFailure("unavailable", "provisioning helper unavailable", errno_value=errno.EINVAL)
    if not st.st_mode & stat.S_IXUSR:
        raise WorkerFailure("unavailable", "provisioning helper unavailable", errno_value=errno.EACCES)
    if os.geteuid() == 0 and cfg.prefix is None:
        if st.st_uid != 0 or (st.st_mode & 0o022):
            raise WorkerFailure("unavailable", "provisioning helper unavailable", errno_value=errno.EPERM)


def _classify_failure(stderr_bytes: bytes, returncode: int) -> tuple[str, int | None]:
    text = (stderr_bytes or b"").decode("utf-8", "replace")[-8000:]
    errno_value: int | None = None
    match = re.search(r"Errno\s+([0-9]+)", text)
    if match:
        try:
            errno_value = int(match.group(1))
        except ValueError:
            errno_value = None
    if errno_value is None:
        if "Read-only file system" in text:
            errno_value = errno.EROFS
        elif "No space left on device" in text:
            errno_value = errno.ENOSPC
        elif "Permission denied" in text:
            errno_value = errno.EACCES
    detail = f"provisioning helper failed (exit {returncode})"
    if errno_value == errno.EROFS:
        detail += ": read-only file system"
    elif errno_value is not None:
        detail += f": errno {errno_value}"
    return detail, errno_value


def _station_db_state(cfg: WorkerConfig, station_id: str) -> tuple[str, str]:
    """Read station desired/stopping flags without creating any sidecar files.

    Only the fixed path ``<prefix>/srv/vanilla-dream-radio/stations/<id>/app.db``
    for an already validated station id is touched. Existing WAL/SHM sidecars
    use ``mode=ro``; a checkpointed/closed database uses ``mode=ro&immutable=1``
    so the root worker never leaves root-owned sidecars in the station directory.
    """

    root = (
        cfg.prefix / "srv" / "vanilla-dream-radio" / "stations"
        if cfg.prefix is not None
        else Path("/srv/vanilla-dream-radio/stations")
    )
    db_path = root / station_id / "app.db"
    if db_path.is_symlink() or not db_path.is_file():
        raise ValueError("station database is missing or unsafe")
    wal = db_path.with_name(db_path.name + "-wal")
    shm = db_path.with_name(db_path.name + "-shm")
    journal = db_path.with_name(db_path.name + "-journal")
    wal_present = wal.exists()
    shm_present = shm.exists()
    if wal_present or shm_present:
        if (
            not (wal_present and shm_present)
            or wal.is_symlink()
            or shm.is_symlink()
            or not wal.is_file()
            or not shm.is_file()
        ):
            raise ValueError("incomplete station WAL sidecar state")
        uri = f"file:{quote(str(db_path), safe='/')}?mode=ro"
    else:
        if journal.exists() or journal.is_symlink():
            raise ValueError("station rollback journal is present")
        uri = f"file:{quote(str(db_path), safe='/')}?mode=ro&immutable=1"
    conn = sqlite3.connect(uri, uri=True, timeout=2.0)
    try:
        rows = dict(
            conn.execute(
                "SELECT key, value FROM settings "
                "WHERE key IN ('desired_state', '_stopping')"
            ).fetchall()
        )
    finally:
        conn.close()
    return str(rows.get("desired_state") or ""), str(rows.get("_stopping") or "")


def _guard_engine_start(cfg: WorkerConfig, req: ValidatedRequest) -> None:
    if req.action not in {"start_engine", "restart_engine"}:
        return
    assert req.station_id is not None
    try:
        desired, stopping = _station_db_state(cfg, req.station_id)
    except (OSError, ValueError, sqlite3.Error):
        log_event(
            event="rejected",
            correlation_id=req.correlation_id,
            action=req.action,
            station_id=req.station_id,
            code="station_state_unavailable",
        )
        raise WorkerFailure(
            "station_state_unavailable", "station state is unavailable"
        ) from None
    if desired != "playing" or stopping == "1":
        log_event(
            event="rejected",
            correlation_id=req.correlation_id,
            action=req.action,
            station_id=req.station_id,
            code="station_stopped",
        )
        raise WorkerFailure("station_stopped", "station is not marked playing")


def _run_helper(
    cfg: WorkerConfig,
    tail: list[str],
    *,
    correlation_id: str,
    action: str,
    station_id: str | None,
    stage: str,
    allow_inactive: bool = False,
) -> subprocess.CompletedProcess:
    _validate_stationctl(cfg)
    argv = [str(cfg.stationctl), *tail]
    try:
        completed = subprocess.run(
            argv,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=cfg.timeout,
            env=_child_env(cfg),
            check=False,
            text=False,
        )
    except subprocess.TimeoutExpired as exc:
        log_event(
            event="execute",
            correlation_id=correlation_id,
            action=action,
            station_id=station_id,
            stage=stage,
            code="timeout",
            rc=124,
        )
        raise WorkerFailure("timeout", "operation timed out", rc=124) from exc
    except OSError as exc:
        log_event(
            event="execute",
            correlation_id=correlation_id,
            action=action,
            station_id=station_id,
            stage=stage,
            code="unavailable",
            errno=exc.errno,
        )
        raise WorkerFailure("unavailable", "provisioning helper unavailable", errno_value=exc.errno) from exc
    if completed.returncode != 0 and not (allow_inactive and completed.returncode == 3):
        detail, errno_value = _classify_failure(completed.stderr, completed.returncode)
        log_event(
            event="execute",
            correlation_id=correlation_id,
            action=action,
            station_id=station_id,
            stage=stage,
            code="failed",
            rc=completed.returncode,
            errno=errno_value,
        )
        raise WorkerFailure(
            "failed", detail, rc=completed.returncode, errno_value=errno_value
        )
    return completed


def _unit_state(cfg: WorkerConfig, req: ValidatedRequest, kind: str) -> str:
    assert req.station_id is not None
    completed = _run_helper(
        cfg,
        ["status", kind, req.station_id],
        correlation_id=req.correlation_id,
        action=req.action,
        station_id=req.station_id,
        stage=f"status_{kind}",
        allow_inactive=True,
    )
    output = completed.stdout.decode("utf-8", "replace").strip().splitlines()
    state = output[0].strip().lower() if output else ""
    if state in {"active", "activating", "deactivating", "inactive", "failed"}:
        return state
    if completed.returncode == 3:
        return "inactive"
    return "unknown"


def _run_platform_recovery(cfg: WorkerConfig, req: ValidatedRequest) -> None:
    if req.action != "platform_restart" or not req.operation_id:
        raise RequestError("invalid_request", "invalid platform operation")
    unit = f"vanilla-dream-radio-platform-recovery@{req.operation_id}.service"
    systemctl = cfg.systemctl
    try:
        st = os.lstat(systemctl)
    except OSError as exc:
        raise WorkerFailure(
            "unavailable", "systemctl is unavailable", errno_value=exc.errno
        ) from exc
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode) or not st.st_mode & stat.S_IXUSR:
        raise WorkerFailure("unavailable", "systemctl is unavailable")
    if os.geteuid() == 0 and cfg.prefix is None:
        if st.st_uid != 0 or (st.st_mode & 0o022):
            raise WorkerFailure("unavailable", "systemctl is unavailable")
    try:
        completed = subprocess.run(
            [str(systemctl), "start", "--no-block", unit],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=min(cfg.timeout, 30.0),
            env=_child_env(cfg),
            check=False,
            text=False,
        )
    except subprocess.TimeoutExpired as exc:
        log_event(
            event="execute",
            correlation_id=req.correlation_id,
            action=req.action,
            stage="queue_recovery",
            code="timeout",
            rc=124,
        )
        raise WorkerFailure("timeout", "operation timed out", rc=124) from exc
    except OSError as exc:
        log_event(
            event="execute",
            correlation_id=req.correlation_id,
            action=req.action,
            stage="queue_recovery",
            code="unavailable",
            errno=exc.errno,
        )
        raise WorkerFailure(
            "unavailable", "systemctl unavailable", errno_value=exc.errno
        ) from exc
    if completed.returncode != 0:
        detail, errno_value = _classify_failure(completed.stderr, completed.returncode)
        log_event(
            event="execute",
            correlation_id=req.correlation_id,
            action=req.action,
            stage="queue_recovery",
            code="failed",
            rc=completed.returncode,
            errno=errno_value,
        )
        raise WorkerFailure(
            "failed", detail, rc=completed.returncode, errno_value=errno_value
        )
    log_event(
        event="execute",
        correlation_id=req.correlation_id,
        action=req.action,
        stage="queue_recovery",
        code="queued",
        rc=0,
    )


def execute_request(cfg: WorkerConfig, req: ValidatedRequest) -> dict:
    station_id = req.station_id
    if req.action == "platform_restart":
        _run_platform_recovery(cfg, req)
        return response(True, req.action, "queued", req.correlation_id)
    if req.action == "status":
        if station_id is None:
            return response(
                True, req.action, "ok", req.correlation_id, detail="ready"
            )
        backend = _unit_state(cfg, req, "station")
        engine = _unit_state(cfg, req, "engine")
        return response(
            True,
            req.action,
            "ok",
            req.correlation_id,
            detail=f"backend={backend};engine={engine}",
        )

    tail: list[str]
    if req.action == "sync_icecast":
        tail = ["sync-icecast"]
    elif req.action == "provision":
        assert req.station_id and req.slug and req.port is not None
        tail = [
            "provision",
            req.station_id,
            req.slug,
            str(req.port),
            req.name or "",
        ]
    elif req.action in SIMPLE_ID_ACTIONS:
        assert station_id is not None
        tail = [*SIMPLE_ID_ACTIONS[req.action], station_id]
    elif req.action in SIMPLE_UNIT_ACTIONS:
        assert station_id is not None
        tail = [*SIMPLE_UNIT_ACTIONS[req.action], station_id]
    else:  # pragma: no cover - allowlist checked earlier
        raise RequestError("unsupported_action", "unsupported action")

    with _MUTATION_LOCK:
        _guard_engine_start(cfg, req)
        completed = _run_helper(
            cfg,
            tail,
            correlation_id=req.correlation_id,
            action=req.action,
            station_id=station_id,
            stage="execute",
        )
    if completed.returncode != 0:  # pragma: no cover - _run_helper raises
        raise WorkerFailure("failed", "provisioning helper failed")
    log_event(
        event="execute",
        correlation_id=req.correlation_id,
        action=req.action,
        station_id=station_id,
        stage="done",
        code="ok",
        rc=0,
    )
    return response(True, req.action, "ok", req.correlation_id)


def _resolve_vdradio_gid() -> int:
    try:
        return grp.getgrnam("vdradio").gr_gid
    except KeyError:
        if os.geteuid() == 0:
            raise RuntimeError("required group vdradio is missing") from None
        return os.getegid()


def _reject_symlink_components(path: Path) -> None:
    current = Path(path.anchor or "/")
    for part in path.parts[1:]:
        current = current / part
        try:
            st = os.lstat(current)
        except FileNotFoundError:
            break
        if stat.S_ISLNK(st.st_mode):
            raise ValueError("refusing symlinked path component")


def prepare_socket_path(path: Path) -> tuple[Path, int, int]:
    """Create/validate the socket directory; return (path, parent_ino, expected gid)."""

    if not path.is_absolute() or ".." in path.parts:
        raise ValueError("socket path must be absolute without traversal")
    _reject_symlink_components(path)
    parent = path.parent
    try:
        st_parent = os.lstat(parent)
    except FileNotFoundError:
        os.makedirs(parent, mode=0o750, exist_ok=True)
        st_parent = os.lstat(parent)
    if stat.S_ISLNK(st_parent.st_mode) or not stat.S_ISDIR(st_parent.st_mode):
        raise ValueError("socket directory is unsafe")

    gid = _resolve_vdradio_gid()
    if os.geteuid() == 0:
        os.chown(parent, 0, gid)
    os.chmod(parent, 0o750)
    st_parent = os.lstat(parent)
    if not stat.S_ISDIR(st_parent.st_mode):
        raise ValueError("socket directory is unsafe")

    try:
        st_path = os.lstat(path)
    except FileNotFoundError:
        st_path = None
    if st_path is not None:
        if stat.S_ISLNK(st_path.st_mode):
            raise ValueError("refusing symlinked socket path")
        if not stat.S_ISSOCK(st_path.st_mode):
            raise ValueError("socket path exists and is not a socket")
        if os.geteuid() == 0 and st_path.st_uid not in (0, os.geteuid()):
            raise ValueError("refusing socket owned by another user")
        os.unlink(path)
    return path, st_parent.st_ino, gid


def _seal_socket(path: Path, parent_ino: int) -> None:
    if os.geteuid() == 0:
        os.chown(path, 0, _resolve_vdradio_gid())
    os.chmod(path, 0o660)
    st_parent = os.lstat(path.parent)
    st_sock = os.lstat(path)
    if (
        stat.S_ISLNK(st_sock.st_mode)
        or not stat.S_ISSOCK(st_sock.st_mode)
        or st_parent.st_ino != parent_ino
        or stat.S_IMODE(st_sock.st_mode) != 0o660
    ):
        raise ValueError("socket verification failed")
    if os.geteuid() == 0 and st_sock.st_uid != 0:
        raise ValueError("socket ownership verification failed")


class WorkerState:
    def __init__(self, cfg: WorkerConfig) -> None:
        self.cfg = cfg
        self.stop_event = threading.Event()
        self.allowed_uids = self._allowed_peer_uids()

    @staticmethod
    def _allowed_peer_uids() -> set[int]:
        uids = {os.geteuid()}
        if os.geteuid() == 0:
            uids.add(0)
            try:
                uids.add(pwd.getpwnam("vdradio").pw_uid)
            except KeyError:
                pass
        return uids

    def peer_allowed(self, uid: int | None) -> bool:
        return uid is not None and uid in self.allowed_uids


def _peer_uid(conn: socket.socket) -> int | None:
    if not hasattr(socket, "SO_PEERCRED"):
        return None
    try:
        raw = conn.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i"))
        _pid, uid, _gid = struct.unpack("3i", raw)
        return int(uid)
    except OSError:
        return None


def _read_request_line(conn: socket.socket) -> bytes | None:
    conn.settimeout(READ_TIMEOUT)
    buffer = bytearray()
    while True:
        chunk = conn.recv(4096)
        if not chunk:
            if not buffer:
                return None
            raise RequestError("invalid_request", "incomplete request")
        buffer.extend(chunk)
        if len(buffer) > MAX_REQUEST_BYTES:
            raise RequestError("invalid_request", "request too large")
        newline = buffer.find(b"\n")
        if newline != -1:
            line = bytes(buffer[:newline])
            rest = bytes(buffer[newline + 1 :]).strip()
            if rest:
                raise RequestError("invalid_request", "unexpected trailing data")
            if len(line) > MAX_REQUEST_BYTES:
                raise RequestError("invalid_request", "request too large")
            return line
        if len(buffer) == MAX_REQUEST_BYTES:
            raise RequestError("invalid_request", "request too large")


class WorkerHandler(socketserver.BaseRequestHandler):
    def handle(self) -> None:
        conn = self.request
        state: WorkerState = self.server.worker  # type: ignore[attr-defined]
        uid = _peer_uid(conn)
        if not state.peer_allowed(uid):
            log_event(event="peer_rejected", code="unauthorized", errno=errno.EACCES)
            return
        action_for_log = ""
        corr = secrets.token_hex(8)
        payload: dict
        try:
            try:
                raw = _read_request_line(conn)
            except TimeoutError:
                log_event(event="timeout", correlation_id=corr, code="invalid_request")
                return
            if raw is None:
                return
            req, action_for_log = validate_request(raw, state.cfg)
            corr = req.correlation_id
            payload = execute_request(state.cfg, req)
        except RequestError as exc:
            if exc.action:
                action_for_log = exc.action
            if exc.correlation_id:
                corr = exc.correlation_id
            if not action_for_log:
                log_event(
                    event="rejected",
                    correlation_id=corr,
                    code=exc.code,
                )
            payload = response(False, action_for_log, exc.code, corr, detail=exc.detail)
        except WorkerFailure as exc:
            log_event(
                event="execute",
                correlation_id=corr,
                action=action_for_log,
                code=exc.code,
            )
            payload = response(False, action_for_log, exc.code, corr, detail=exc.detail)
        except Exception:  # noqa: BLE001 - never leak internals to gateway
            log_event(
                event="error",
                correlation_id=corr,
                action=action_for_log,
                code="failed",
            )
            payload = response(False, action_for_log, "failed", corr, detail="internal error")
        try:
            conn.sendall(
                (json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n").encode(
                    "utf-8"
                )
            )
        except OSError:
            pass


class ThreadedUnixServer(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, server_address: str, handler, worker: WorkerState) -> None:
        self.worker = worker
        super().__init__(server_address, handler)


def serve(cfg: WorkerConfig) -> int:
    if os.geteuid() != 0 and cfg.prefix is None:
        sys.stderr.write("vd-provision-worker: must run as root\n")
        return 2
    _resolved, parent_ino, _gid = prepare_socket_path(cfg.socket_path)
    state = WorkerState(cfg)
    old_umask = os.umask(0o117)
    try:
        server = ThreadedUnixServer(str(cfg.socket_path), WorkerHandler, state)
    finally:
        os.umask(old_umask)
    try:
        _seal_socket(cfg.socket_path, parent_ino)
    except Exception:
        server.server_close()
        try:
            os.unlink(cfg.socket_path)
        except OSError:
            pass
        raise
    server.timeout = 0.5

    def _signal(_signum, _frame) -> None:
        state.stop_event.set()

    signal.signal(signal.SIGTERM, _signal)
    signal.signal(signal.SIGINT, _signal)
    log_event(event="started", stage="listen", code="ok")
    try:
        while not state.stop_event.is_set():
            try:
                server.handle_request()
            except OSError:
                if state.stop_event.is_set():
                    break
                continue
    finally:
        server.server_close()
        try:
            st = os.lstat(cfg.socket_path)
            if stat.S_ISSOCK(st.st_mode):
                os.unlink(cfg.socket_path)
        except OSError:
            pass
        log_event(event="stopped", stage="shutdown", code="ok")
    return 0


def _build_config(args: argparse.Namespace) -> WorkerConfig:
    env = os.environ
    prefix = Path(args.prefix).resolve() if args.prefix else None
    if args.prefix:
        raw_prefix = Path(args.prefix)
        if not raw_prefix.is_absolute() or raw_prefix.is_symlink():
            raise ValueError("prefix must be an absolute non-symlink path")

    if args.socket:
        socket_path = Path(args.socket)
    elif env.get("VD_PLATFORM_PROVISION_SOCKET"):
        socket_path = Path(env["VD_PLATFORM_PROVISION_SOCKET"])
    else:
        socket_path = Path(DEFAULT_SOCKET)

    secret_raw = args.platform_secret or env.get("VD_PLATFORM_SECRET_FILE")
    if not secret_raw:
        platform_db = env.get("VD_PLATFORM_DB")
        if platform_db:
            secret_raw = str(Path(platform_db).parent / "platform.secret")
        elif prefix is not None:
            secret_raw = str(prefix / "var" / "lib" / "vanilla-dream-radio" / "platform.secret")
        else:
            secret_raw = DEFAULT_SECRET
    secret_path = Path(secret_raw)

    if args.release_dir:
        release_dir = Path(args.release_dir)
    elif prefix is not None:
        release_dir = prefix / "opt" / "vanilla-dream-radio" / "current"
    else:
        release_dir = Path(DEFAULT_RELEASE_DIR)

    if args.stationctl:
        stationctl = Path(args.stationctl)
    elif prefix is not None:
        stationctl = release_dir / "deploy" / "stationctl.sh"
    else:
        stationctl = Path(DEFAULT_STATIONCTL)

    systemctl = Path(args.systemctl or env.get("VDR_SYSTEMCTL") or DEFAULT_SYSTEMCTL)
    python_bin = Path(args.python or env.get("VDR_PYTHON") or DEFAULT_PYTHON)
    if args.timeout <= 0:
        raise ValueError("timeout must be positive")
    return WorkerConfig(
        socket_path=socket_path,
        secret_path=secret_path,
        prefix=prefix,
        release_dir=release_dir,
        stationctl=stationctl,
        systemctl=systemctl,
        python=python_bin,
        timeout=float(args.timeout),
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--socket")
    parser.add_argument("--platform-secret")
    parser.add_argument("--prefix")
    parser.add_argument("--release-dir")
    parser.add_argument("--stationctl")
    parser.add_argument("--systemctl")
    parser.add_argument("--python")
    parser.add_argument("--timeout", type=float, default=120.0)
    args = parser.parse_args(argv)
    try:
        cfg = _build_config(args)
        return serve(cfg)
    except Exception as exc:  # noqa: BLE001 - startup boundary
        safe = exc.strerror if isinstance(exc, OSError) and exc.strerror else type(exc).__name__
        sys.stderr.write(f"vd-provision-worker: startup error ({safe})\n")
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
