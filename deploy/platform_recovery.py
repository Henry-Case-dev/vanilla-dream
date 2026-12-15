#!/usr/bin/env python3
"""Fixed root oneshot for Vanilla Dream Radio platform recovery.

Invoked only by the root systemd template unit
``vanilla-dream-radio-platform-recovery@<operation_id>.service`` (queued by the
narrow provision worker with ``systemctl start --no-block``). It runs outside
the gateway/provision-worker units, so restarting them never kills the
executor. It touches only Vanilla Dream Radio units, never Adminbot, Caddy,
BIND/DNSHE, the OS or unrelated services, and writes atomic JSON status files
readable by the gateway instead of writing SQLite as root.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import secrets
import sqlite3
import stat
import subprocess
import sys
import time
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote

OPERATION_ID_RE = re.compile(r"^op_[a-f0-9]{16}$")
STATION_ID_RE = re.compile(r"^st_[a-f0-9]+$")
DEFAULT_PLATFORM_DB = Path("/var/lib/vanilla-dream-radio/platform.db")
DEFAULT_SYSTEMCTL = Path("/usr/bin/systemctl")
DEFAULT_GATEWAY_URL = "http://127.0.0.1:8100/api/public/stations"
API_UNIT = "vanilla-dream-radio-api.service"
PROVISION_UNIT = "vanilla-dream-radio-provision.service"
ICECAST_UNIT = "vanilla-dream-radio-icecast.service"
RECOVERY_UNIT_PREFIX = "vanilla-dream-radio-platform-recovery@"
# While a status file is active, refresh heartbeat_at/updated_at at least this
# often during long waits; the gateway treats a status file older than its
# stale timeout (default 300 s) as an abandoned oneshot.
HEARTBEAT_INTERVAL_SECONDS = 5.0


class RecoveryError(RuntimeError):
    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(detail or code)
        self.code = code
        self.detail = detail or code


@dataclass(frozen=True)
class RecoveryConfig:
    operation_id: str
    platform_db: Path
    status_dir: Path
    platform_secret: Path
    systemctl: Path
    gateway_url: str
    command_timeout: float = 30.0
    gateway_timeout: float = 45.0
    service_timeout: float = 15.0
    poll_interval: float = 0.25


def now_iso() -> str:
    return (
        datetime.now(timezone.utc)
        .isoformat(timespec="milliseconds")
        .replace("+00:00", "Z")
    )


def _safe_message(value: object, limit: int = 200) -> str:
    text = str(value or "")
    text = "".join(ch if (ch in "\t" or ord(ch) >= 0x20) and ch != "\x7f" else " " for ch in text)
    return " ".join(text.split())[:limit]


def _vdradio_gid() -> int | None:
    try:
        import grp

        return grp.getgrnam("vdradio").gr_gid
    except (ImportError, KeyError, OSError):
        return None


def write_status(cfg: RecoveryConfig, payload: dict) -> None:
    directory = Path(cfg.status_dir)
    try:
        st_dir = os.lstat(directory)
    except FileNotFoundError:
        directory.mkdir(parents=True, mode=0o750, exist_ok=True)
        st_dir = os.lstat(directory)
    if stat.S_ISLNK(st_dir.st_mode) or not stat.S_ISDIR(st_dir.st_mode):
        raise RecoveryError("status_dir_unsafe")
    gid = _vdradio_gid()
    if os.geteuid() == 0:
        try:
            os.chmod(directory, 0o750)
            if gid is not None:
                os.chown(directory, 0, gid)
        except OSError:
            pass
    path = directory / f"{cfg.operation_id}.json"
    temp = directory / f".{cfg.operation_id}.{os.getpid()}.tmp"
    data = (
        json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n"
    ).encode("utf-8")
    fd = os.open(
        temp,
        os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0),
        0o640,
    )
    try:
        os.write(fd, data)
        os.fsync(fd)
    finally:
        os.close(fd)
    try:
        if os.geteuid() == 0 and gid is not None:
            os.chown(temp, 0, gid)
        os.chmod(temp, 0o640)
        os.replace(temp, path)
        try:
            dir_fd = os.open(directory, os.O_RDONLY)
            try:
                os.fsync(dir_fd)
            finally:
                os.close(dir_fd)
        except OSError:
            pass
    except BaseException:
        try:
            temp.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def _read_only_conn(path: Path, *, immutable_ok: bool = True) -> sqlite3.Connection:
    if path.is_symlink() or not path.is_file():
        raise RecoveryError("platform_db_unavailable")
    query = f"file:{quote(str(path), safe='/')}?mode=ro"
    if immutable_ok:
        wal = path.with_name(path.name + "-wal")
        shm = path.with_name(path.name + "-shm")
        if not wal.exists() and not shm.exists():
            query += "&immutable=1"
    try:
        conn = sqlite3.connect(query, uri=True, timeout=10.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout = 5000")
        return conn
    except sqlite3.Error:
        raise RecoveryError("platform_db_unavailable") from None


def _normalize_desired(value: object) -> str:
    desired = str(value or "stopped")
    return desired if desired in ("playing", "stopped") else "stopped"


def _station_state_from_row(station_id: str, row, fallback: dict | None = None) -> dict:
    fallback = fallback or {}
    if row is None:
        return {
            "id": station_id,
            "slug": str(fallback.get("slug") or ""),
            "name": str(fallback.get("name") or ""),
            "desired_state": _normalize_desired(fallback.get("desired_state")),
            "maintenance": bool(fallback.get("maintenance")),
            "data_dir": str(fallback.get("data_dir") or ""),
            "present": False,
        }
    present = not int(row["deleting"] or 0) and str(row["provision_state"] or "") == "ready"
    return {
        "id": station_id,
        "slug": str(row["slug"] or ""),
        "name": str(row["name"] or ""),
        "desired_state": _normalize_desired(row["desired_state"]),
        "maintenance": bool(row["maintenance"]),
        "data_dir": str(row["data_dir"] or ""),
        "present": present,
    }


def _read_station_state(
    cfg: RecoveryConfig, station_id: str, fallback: dict | None = None
) -> dict:
    """Re-read the current station intent/presence from the platform DB."""

    conn = _read_only_conn(cfg.platform_db)
    try:
        row = conn.execute(
            "SELECT id, slug, name, data_dir, deleting, provision_state, "
            "desired_state, maintenance FROM stations WHERE id = ?",
            (station_id,),
        ).fetchone()
    except sqlite3.Error:
        raise RecoveryError("platform_db_unavailable") from None
    finally:
        conn.close()
    return _station_state_from_row(station_id, row, fallback)


def load_operation(cfg: RecoveryConfig) -> dict:
    conn = _read_only_conn(cfg.platform_db)
    try:
        row = conn.execute(
            "SELECT * FROM platform_operations WHERE id = ?", (cfg.operation_id,)
        ).fetchone()
        if row is None or str(row["scope"] or "") != "all_radio":
            raise RecoveryError("operation_not_found")
        if str(row["status"] or "") in ("completed", "failed"):
            return {"terminal": True, "row": dict(row)}
        try:
            affected = json.loads(row["affected_stations"] or "[]")
        except (TypeError, ValueError):
            raise RecoveryError("invalid_operation_snapshot") from None
        if not isinstance(affected, list):
            raise RecoveryError("invalid_operation_snapshot")
        stations: list[dict] = []
        for item in affected:
            if not isinstance(item, dict):
                raise RecoveryError("invalid_operation_snapshot")
            station_id = str(item.get("id") or "")
            if not STATION_ID_RE.fullmatch(station_id) or len(station_id) > 24:
                raise RecoveryError("invalid_operation_snapshot")
            station_row = conn.execute(
                "SELECT id, slug, name, data_dir, port, deleting, provision_state, "
                "desired_state, maintenance FROM stations WHERE id = ?",
                (station_id,),
            ).fetchone()
            snapshot_fallback = {
                "slug": item.get("slug") or "",
                "name": item.get("name") or "",
                "desired_state": item.get("desired_state"),
                "maintenance": bool(item.get("maintenance")),
                "data_dir": "",
            }
            stations.append(
                _station_state_from_row(
                    station_id, station_row, snapshot_fallback
                )
            )
        return {"terminal": False, "stations": stations}
    except sqlite3.Error:
        raise RecoveryError("platform_db_unavailable") from None
    finally:
        conn.close()


def _station_units(station_id: str) -> tuple[str, str]:
    return (
        f"vanilla-dream-radio-station@{station_id}.service",
        f"vanilla-dream-radio-liquidsoap@{station_id}.service",
    )


def _default_systemctl(cfg: RecoveryConfig):
    def run(verb: str, unit: str) -> tuple[bool, str]:
        if not cfg.systemctl.exists():
            return False, "systemctl_unavailable"
        env = {
            "PATH": "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin",
            "LANG": "C.UTF-8",
            "LC_ALL": "C.UTF-8",
        }
        argv = [str(cfg.systemctl), verb, unit]
        try:
            completed = subprocess.run(
                argv,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                timeout=cfg.command_timeout,
                env=env,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            return False, type(exc).__name__
        if completed.returncode != 0:
            return False, f"{verb}_failed"
        return True, "ok"

    def active(unit: str) -> bool:
        ok, _ = run("is-active", unit)
        return ok

    run.active = active  # type: ignore[attr-defined]
    return run


def _default_gateway_healthy(cfg: RecoveryConfig) -> bool:
    try:
        with urllib.request.urlopen(cfg.gateway_url, timeout=3.0) as response:
            return int(getattr(response, "status", 200)) == 200
    except Exception:  # noqa: BLE001 - probe failure is simply unhealthy
        return False


def _station_library_count(data_dir: str) -> tuple[int | None, str | None]:
    if not data_dir:
        return None, "station_dir_missing"
    db_path = Path(data_dir) / "app.db"
    if db_path.is_symlink() or not db_path.is_file():
        return None, "station_db_unavailable"
    query = f"file:{quote(str(db_path), safe='/')}?mode=ro"
    wal = db_path.with_name(db_path.name + "-wal")
    shm = db_path.with_name(db_path.name + "-shm")
    if not wal.exists() and not shm.exists():
        query += "&immutable=1"
    try:
        conn = sqlite3.connect(query, uri=True, timeout=5.0)
        try:
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA busy_timeout = 5000")
            row = conn.execute(
                "SELECT COUNT(*) AS count FROM tracks WHERE pending_delete = 0"
            ).fetchone()
            return int(row["count"] or 0), None
        finally:
            conn.close()
    except sqlite3.Error:
        return None, "station_db_unavailable"


def _wait_active(
    cfg: RecoveryConfig,
    active_fn,
    unit: str,
    timeout: float,
    heartbeat=None,
) -> bool:
    deadline = time.monotonic() + max(0.0, timeout)
    last_heartbeat = time.monotonic()
    while True:
        if active_fn(unit):
            return True
        now_monotonic = time.monotonic()
        if now_monotonic >= deadline:
            return False
        if heartbeat is not None and (
            now_monotonic - last_heartbeat >= HEARTBEAT_INTERVAL_SECONDS
        ):
            heartbeat()
            last_heartbeat = time.monotonic()
        time.sleep(max(0.01, cfg.poll_interval))


def run_recovery(
    cfg: RecoveryConfig,
    *,
    systemctl=None,
    gateway_healthy=None,
    library_count=None,
) -> int:
    if not OPERATION_ID_RE.fullmatch(cfg.operation_id or ""):
        sys.stderr.write("vd-platform-recovery: invalid operation id\n")
        return 2
    systemctl = systemctl or _default_systemctl(cfg)
    active_fn = getattr(systemctl, "active", None)
    if active_fn is None:
        active_fn = lambda _unit: True  # type: ignore[assignment]
    gateway_healthy = gateway_healthy or (lambda: _default_gateway_healthy(cfg))
    library_count = library_count or _station_library_count
    started_at = now_iso()
    status: dict = {
        "operation_id": cfg.operation_id,
        "scope": "all_radio",
        "status": "running",
        "started_at": started_at,
        "updated_at": started_at,
        "heartbeat_at": started_at,
        "finished_at": None,
        "current_step": "starting",
        "error_id": None,
        "error": None,
        "stations": [],
    }

    def flush(**changes) -> None:
        stamp = now_iso()
        status.update(changes)
        status["updated_at"] = stamp
        status["heartbeat_at"] = stamp
        write_status(cfg, status)

    def touch() -> None:
        flush()

    try:
        flush(current_step="loading_operation")
        operation = load_operation(cfg)
        if operation.get("terminal"):
            return 0
        stations = operation["stations"]
        station_results: list[dict] = []
        failure: RecoveryError | None = None

        def fail(exc: RecoveryError) -> None:
            nonlocal failure
            if failure is None:
                failure = exc

        flush(current_step="stopping_station_services")
        for station in stations:
            touch()
            if not station["present"]:
                station_results.append(
                    {
                        **{k: station[k] for k in ("id", "slug", "name", "desired_state", "maintenance")},
                        "status": "removed",
                    }
                )
                continue
            backend_unit, engine_unit = _station_units(station["id"])
            ok_backend, _ = systemctl("stop", backend_unit)
            touch()
            ok_engine, _ = systemctl("stop", engine_unit)
            touch()
            if not ok_backend:
                fail(RecoveryError("station_stop_failed"))
            if not ok_engine:
                fail(RecoveryError("station_engine_stop_failed"))

        flush(current_step="restarting_provision_worker")
        ok, _ = systemctl("restart", PROVISION_UNIT)
        if not ok:
            fail(RecoveryError("provision_worker_restart_failed"))

        flush(current_step="restarting_icecast")
        ok, _ = systemctl("restart", ICECAST_UNIT)
        if not ok:
            fail(RecoveryError("icecast_restart_failed"))

        flush(current_step="restarting_gateway")
        ok, _ = systemctl("restart", API_UNIT)
        if not ok:
            fail(RecoveryError("gateway_restart_failed"))

        flush(current_step="waiting_gateway")
        gateway_ok = False
        if cfg.gateway_timeout > 0:
            deadline = time.monotonic() + cfg.gateway_timeout
            last_heartbeat = time.monotonic()
            while True:
                try:
                    if gateway_healthy():
                        gateway_ok = True
                        break
                except Exception:  # noqa: BLE001
                    gateway_ok = False
                now_monotonic = time.monotonic()
                if now_monotonic - last_heartbeat >= HEARTBEAT_INTERVAL_SECONDS:
                    touch()
                    last_heartbeat = time.monotonic()
                if now_monotonic >= deadline:
                    break
                time.sleep(max(0.01, cfg.poll_interval))
        else:
            gateway_ok = True
        if not gateway_ok:
            fail(RecoveryError("gateway_health_failed"))

        flush(current_step="starting_station_services")
        for station in stations:
            touch()
            if not station["present"]:
                continue
            current = _read_station_state(cfg, station["id"], station)
            base_result = {
                k: current[k]
                for k in ("id", "slug", "name", "desired_state", "maintenance")
            }
            if not current["present"]:
                station_results.append({**base_result, "status": "removed"})
                continue
            if current["maintenance"]:
                station_results.append({**base_result, "status": "maintenance_kept"})
                continue
            backend_unit, engine_unit = _station_units(station["id"])
            touch()
            ok_backend, _ = systemctl("start", backend_unit)
            touch()
            if not ok_backend or not _wait_active(
                cfg,
                active_fn,
                backend_unit,
                cfg.service_timeout,
                heartbeat=touch,
            ):
                station_results.append(
                    {
                        **base_result,
                        "status": "failed",
                        "error": "backend_start_failed",
                    }
                )
                fail(RecoveryError("station_start_failed"))
                continue
            # Re-read after the backend start: an administrator may have
            # stopped/maintained/deleted the station while the operation ran.
            touch()
            current = _read_station_state(cfg, station["id"], current)
            base_result = {
                k: current[k]
                for k in ("id", "slug", "name", "desired_state", "maintenance")
            }
            if not current["present"]:
                station_results.append({**base_result, "status": "removed"})
                continue
            if current["maintenance"]:
                station_results.append({**base_result, "status": "maintenance_kept"})
                continue
            if current["desired_state"] != "playing":
                station_results.append(
                    {**base_result, "status": "backend_started_stopped"}
                )
                continue
            touch()
            count, error = library_count(current["data_dir"])
            touch()
            if error is not None:
                station_results.append(
                    {**base_result, "status": "failed", "error": error}
                )
                fail(RecoveryError(error))
                continue
            if int(count or 0) <= 0:
                # Empty stations stay off air: no Liquidsoap unit is started.
                station_results.append(
                    {**base_result, "status": "backend_started_empty"}
                )
                continue
            # Re-read immediately before starting the air engine as well.
            current = _read_station_state(cfg, station["id"], current)
            base_result = {
                k: current[k]
                for k in ("id", "slug", "name", "desired_state", "maintenance")
            }
            if not current["present"]:
                station_results.append({**base_result, "status": "removed"})
                continue
            if current["maintenance"]:
                station_results.append({**base_result, "status": "maintenance_kept"})
                continue
            if current["desired_state"] != "playing":
                station_results.append(
                    {**base_result, "status": "backend_started_stopped"}
                )
                continue
            touch()
            ok_engine, _ = systemctl("start", engine_unit)
            touch()
            if not ok_engine or not _wait_active(
                cfg,
                active_fn,
                engine_unit,
                cfg.service_timeout,
                heartbeat=touch,
            ):
                station_results.append(
                    {
                        **base_result,
                        "status": "failed",
                        "error": "engine_start_failed",
                    }
                )
                fail(RecoveryError("station_engine_start_failed"))
                continue
            station_results.append(
                {**base_result, "status": "broadcast_restored"}
            )

        if failure is not None:
            flush(
                status="failed",
                finished_at=now_iso(),
                current_step="failed",
                error_id="err_" + secrets.token_hex(4),
                error=failure.code,
                stations=station_results,
            )
            return 1
        flush(
            status="completed",
            finished_at=now_iso(),
            current_step="completed",
            stations=station_results,
        )
        return 0
    except RecoveryError as exc:
        try:
            flush(
                status="failed",
                finished_at=now_iso(),
                current_step="failed",
                error_id="err_" + secrets.token_hex(4),
                error=exc.code,
            )
        except Exception:  # noqa: BLE001 - status write failure is reported on stderr
            sys.stderr.write("vd-platform-recovery: failed to write status\n")
        return 1
    except Exception as exc:  # noqa: BLE001 - never leak internals/secrets
        code = _safe_message(type(exc).__name__, 80) or "recovery_failed"
        try:
            flush(
                status="failed",
                finished_at=now_iso(),
                current_step="failed",
                error_id="err_" + secrets.token_hex(4),
                error=code,
            )
        except Exception:  # noqa: BLE001
            pass
        return 1


def _build_config(args: argparse.Namespace) -> RecoveryConfig:
    op_id = str(args.operation_id or "")
    if not OPERATION_ID_RE.fullmatch(op_id):
        raise ValueError("invalid operation id")
    platform_db = Path(args.platform_db)
    status_dir = (
        Path(args.status_dir)
        if args.status_dir
        else platform_db.parent / "operations"
    )
    secret = (
        Path(args.platform_secret)
        if args.platform_secret
        else platform_db.parent / "platform.secret"
    )
    systemctl = Path(args.systemctl or DEFAULT_SYSTEMCTL)
    return RecoveryConfig(
        operation_id=op_id,
        platform_db=platform_db,
        status_dir=status_dir,
        platform_secret=secret,
        systemctl=systemctl,
        gateway_url=str(args.gateway_url or DEFAULT_GATEWAY_URL),
        command_timeout=float(args.command_timeout),
        gateway_timeout=float(args.gateway_timeout),
        service_timeout=float(args.service_timeout),
        poll_interval=float(args.poll_interval),
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--operation-id", required=True)
    parser.add_argument("--platform-db", default=str(DEFAULT_PLATFORM_DB))
    parser.add_argument("--status-dir")
    parser.add_argument("--platform-secret")
    parser.add_argument("--systemctl", default=str(DEFAULT_SYSTEMCTL))
    parser.add_argument("--gateway-url", default=DEFAULT_GATEWAY_URL)
    parser.add_argument("--command-timeout", type=float, default=30.0)
    parser.add_argument("--gateway-timeout", type=float, default=45.0)
    parser.add_argument("--service-timeout", type=float, default=15.0)
    parser.add_argument("--poll-interval", type=float, default=0.25)
    args = parser.parse_args(argv)
    try:
        cfg = _build_config(args)
    except Exception as exc:  # noqa: BLE001 - startup boundary
        sys.stderr.write(f"vd-platform-recovery: startup error ({type(exc).__name__})\n")
        return 2
    return run_recovery(cfg)


if __name__ == "__main__":
    raise SystemExit(main())
