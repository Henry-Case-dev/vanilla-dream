"""Platform backup policy, background archive creation, download and restore."""

from __future__ import annotations

import asyncio
import io
import json
import logging
import os
import secrets
import shutil
import sqlite3
import tarfile
import threading
from datetime import datetime, timedelta
from pathlib import Path

from app import __version__ as APP_VERSION
from app.config import SUPPORTED_BITRATES
from app.util import ApiError, Clock, is_relative_to, parse_iso, to_iso

from . import db
from .disk import DiskLedger
from .constants import (
    BACKUP_ID_PREFIX,
    BACKUP_TYPE_LABELS,
    BACKUP_TYPES,
    COLOR_SET,
    DEFAULT_BACKUP_POLICY,
    DEFAULT_COLOR,
    DEFAULT_ICON,
    ICON_SET,
)
from .registry import (
    STATION_FILE_MODE,
    apply_station_path_permissions,
    check_disk_space,
    create_station_layout,
    get_station_by_id,
    next_port,
    record_slug_history,
    slug_taken,
    station_dir,
    station_payload,
    validate_slug,
    write_station_config_file,
)

LOGGER = logging.getLogger("vdradio.platform.backups")
CHUNK = 1024 * 1024
TMP_PREFIX = ".tmp"
SAFE_TOP_EXTENSIONS = {".json", ".conf", ".ini", ".yml", ".yaml"}
FORBIDDEN_NAME_PARTS = ("secret", "token", "password", "credential", "key")


class BackupCancelled(RuntimeError):
    pass


class BackupFailure(RuntimeError):
    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(detail or code)
        self.code = code


def now_iso(clock: Clock) -> str:
    return to_iso(clock.now()) or ""


BACKUP_ERROR_MESSAGES = {
    "insufficient_disk": "Недостаточно свободного места на диске.",
    "station_missing": "Станция не найдена.",
    "archive_failed": "Не удалось создать архив резервной копии.",
    "archive_verify_failed": "Архив не прошёл проверку целостности.",
    "cancelled": "Операция отменена.",
}


def backup_payload(row, station_row=None) -> dict:
    state = row["state"]
    error_code = row["error"]
    payload = {
        "id": row["id"],
        "station_id": row["station_id"],
        "type": row["type"],
        "type_label": BACKUP_TYPE_LABELS.get(row["type"], row["type"]),
        "trigger": row["trigger_type"],
        "state": state,
        "status": state,
        "cancel_requested": bool(row["cancel_requested"]),
        "size_bytes": int(row["size_bytes"] or 0),
        "estimate_bytes": int(row["estimate_bytes"] or 0),
        "created_by": row["created_by"],
        "created_at": row["created_at"],
        "started_at": row["started_at"],
        "finished_at": row["finished_at"],
        "error": BACKUP_ERROR_MESSAGES.get(error_code, error_code),
        "error_code": error_code,
        "restored_at": row["restored_at"],
        "verified": bool(row["verified"]),
        "download_available": bool(state == "success" and row["file_name"]),
        "can_restore": bool(state == "success" and row["file_name"] and row["verified"]),
        "can_cancel": state in ("queued", "running", "cancelling"),
        "requires_stop": None,
        "progress": 0.0 if state == "queued" else None,
    }
    if station_row is not None:
        payload["station_slug"] = station_row["slug"]
        payload["station_name"] = station_row["name"]
        payload["requires_stop"] = station_row["desired_state"] == "playing"
    return payload


def _schedule_from_hours(hours: int) -> str:
    return {24: "daily", 168: "weekly", 720: "monthly"}.get(int(hours), f"{int(hours)}h")


def _hours_from_schedule(value) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if 1 <= value <= 720 else None
    text = str(value or "").strip().lower()
    mapping = {"daily": 24, "weekly": 168, "monthly": 720}
    if text in mapping:
        return mapping[text]
    if text.endswith("h") and text[:-1].isdigit():
        hours = int(text[:-1])
        return hours if 1 <= hours <= 720 else None
    if text.isdigit():
        hours = int(text)
        return hours if 1 <= hours <= 720 else None
    return None


def _stored_policy(conn) -> dict:
    raw = db.get_json_setting(conn, "backup_policy", DEFAULT_BACKUP_POLICY)
    policy = dict(DEFAULT_BACKUP_POLICY)
    if isinstance(raw, dict):
        policy.update({key: raw[key] for key in DEFAULT_BACKUP_POLICY if key in raw})
    policy["auto_backups"] = bool(policy.get("auto_backups"))
    try:
        policy["interval_hours"] = max(1, int(policy.get("interval_hours") or 24))
    except (TypeError, ValueError):
        policy["interval_hours"] = 24
    try:
        policy["retention_keep"] = max(1, int(policy.get("retention_keep") or 1))
    except (TypeError, ValueError):
        policy["retention_keep"] = 1
    if policy.get("type") not in BACKUP_TYPES:
        policy["type"] = "settings_data"
    if policy.get("station_ids") != "all":
        if not isinstance(policy.get("station_ids"), list):
            policy["station_ids"] = "all"
        else:
            policy["station_ids"] = [
                str(item) for item in policy["station_ids"] if isinstance(item, str)
            ]
    return policy


def policy_payload(conn) -> dict:
    stored = _stored_policy(conn)
    existing_ids = [
        row["id"]
        for row in conn.execute(
            "SELECT id FROM stations WHERE deleting = 0 AND provision_state = 'ready' "
            "ORDER BY order_index ASC, created_at ASC, id ASC"
        ).fetchall()
    ]
    if stored["station_ids"] == "all":
        selected_ids = list(existing_ids)
        mode = "all"
    else:
        existing_set = set(existing_ids)
        selected_ids = [item for item in stored["station_ids"] if item in existing_set]
        mode = "selected"
    next_run = db.get_setting(conn, "backup_next_run_at")
    last_run = db.get_setting(conn, "backup_last_auto_run_at")
    public_policy = {
        **stored,
        "station_ids": selected_ids,
        "station_ids_mode": mode,
        "schedule": _schedule_from_hours(stored["interval_hours"]),
        "retention": stored["retention_keep"],
        "next_run_at": next_run,
        "last_auto_run_at": last_run,
    }
    return {
        "policy": public_policy,
        "auto_backups": stored["auto_backups"],
        "next_run_at": next_run,
        "last_auto_run_at": last_run,
        "schedule": public_policy["schedule"],
        "retention": stored["retention_keep"],
    }


def validate_policy(body: dict, conn) -> dict:
    if not isinstance(body, dict):
        raise ApiError(422, "invalid_body", "Некорректный запрос.")
    policy = _stored_policy(conn)
    accepted = {
        "auto_backups",
        "autoBackups",
        "type",
        "station_ids",
        "stationIds",
        "interval_hours",
        "intervalHours",
        "retention_keep",
        "retention",
        "schedule",
    }
    read_only = {
        "policy",
        "next_run_at",
        "last_auto_run_at",
        "nextRunAt",
        "lastAutoRunAt",
        "types",
        "disk",
        "raw",
    }
    unknown = sorted(set(body) - accepted - read_only)
    if unknown:
        raise ApiError(
            422,
            "unknown_setting",
            "Неизвестный параметр политики резервных копий.",
            {key: "Неизвестный параметр." for key in unknown},
        )
    if "auto_backups" in body or "autoBackups" in body:
        raw_value = body["auto_backups"] if "auto_backups" in body else body["autoBackups"]
        if not isinstance(raw_value, bool):
            raise ApiError(422, "invalid_auto_backups", "Некорректное значение переключателя.")
        policy["auto_backups"] = raw_value
    if "type" in body:
        if body["type"] not in BACKUP_TYPES:
            raise ApiError(422, "invalid_backup_type", "Недопустимый тип резервной копии.")
        policy["type"] = body["type"]
    if "interval_hours" in body or "intervalHours" in body:
        raw_value = (
            body["interval_hours"] if "interval_hours" in body else body["intervalHours"]
        )
        if isinstance(raw_value, bool):
            raise ApiError(422, "invalid_interval", "Некорректная периодичность.")
        try:
            interval = int(raw_value)
        except (TypeError, ValueError):
            raise ApiError(422, "invalid_interval", "Некорректная периодичность.") from None
        if not 1 <= interval <= 720:
            raise ApiError(
                422,
                "invalid_interval",
                "Периодичность должна быть от 1 до 720 часов.",
            )
        policy["interval_hours"] = interval
    if "schedule" in body:
        hours = _hours_from_schedule(body["schedule"])
        if hours is None:
            raise ApiError(
                422,
                "invalid_interval",
                "Некорректная периодичность резервных копий.",
            )
        policy["interval_hours"] = hours
    if "retention_keep" in body or "retention" in body:
        raw_value = (
            body["retention_keep"] if "retention_keep" in body else body["retention"]
        )
        if isinstance(raw_value, bool):
            raise ApiError(422, "invalid_retention", "Некорректная политика хранения.")
        try:
            keep = int(raw_value)
        except (TypeError, ValueError):
            raise ApiError(422, "invalid_retention", "Некорректная политика хранения.") from None
        if not 1 <= keep <= 100:
            raise ApiError(
                422,
                "invalid_retention",
                "Хранить можно от 1 до 100 успешных автоматических копий.",
            )
        policy["retention_keep"] = keep
    station_value = None
    if "station_ids" in body:
        station_value = body["station_ids"]
    elif "stationIds" in body:
        station_value = body["stationIds"]
    if station_value is not None:
        if station_value != "all":
            if not isinstance(station_value, list) or any(
                not isinstance(item, str) for item in station_value
            ):
                raise ApiError(422, "invalid_stations", "Некорректный список станций.")
            unique = []
            for station_id in station_value:
                if station_id not in unique:
                    unique.append(station_id)
                row = conn.execute(
                    "SELECT 1 FROM stations WHERE id = ? AND deleting = 0 AND provision_state = 'ready'", (station_id,)
                ).fetchone()
                if row is None:
                    raise ApiError(
                        422,
                        "invalid_station",
                        "Указана несуществующая станция.",
                        {"station_ids": "Станция не найдена."},
                    )
            existing_ids = [
                row["id"]
                for row in conn.execute(
                    "SELECT id FROM stations WHERE deleting = 0 ORDER BY id ASC"
                ).fetchall()
            ]
            if unique and set(unique) == set(existing_ids):
                policy["station_ids"] = "all"
            else:
                policy["station_ids"] = unique
        else:
            policy["station_ids"] = "all"
    return policy

def save_policy(conn, clock: Clock, body: dict) -> dict:
    policy = validate_policy(body, conn)
    now = clock.now()
    stamp = to_iso(now) or ""
    with db.transaction(conn):
        previous = _stored_policy(conn)
        db.set_setting(conn, "backup_policy", json.dumps(policy), stamp)
        if policy["auto_backups"]:
            next_run = db.get_setting(conn, "backup_next_run_at")
            if (
                not previous.get("auto_backups")
                or not next_run
                or previous.get("interval_hours") != policy["interval_hours"]
            ):
                db.set_setting(
                    conn,
                    "backup_next_run_at",
                    to_iso(now + timedelta(hours=policy["interval_hours"])) or "",
                    stamp,
                )
        else:
            db.set_setting(conn, "backup_next_run_at", "", stamp)
        db.log_audit(conn, stamp, None, "backups.policy.update", None, {"auto_backups": policy["auto_backups"]})
    return policy_payload(conn)


# ---------------------------------------------------------------------------
# Estimation and filesystem helpers
# ---------------------------------------------------------------------------


def _safe_regular(path: Path) -> bool:
    try:
        return path.is_file() and not path.is_symlink()
    except OSError:
        return False


def _safe_top_file(path: Path) -> bool:
    if not _safe_regular(path):
        return False
    name = path.name.lower()
    if name.startswith(".") or name.endswith((".db", ".db-wal", ".db-shm")):
        return False
    if any(part in name for part in FORBIDDEN_NAME_PARTS):
        return False
    return path.suffix.lower() in SAFE_TOP_EXTENSIONS


def _included_files(settings, station_row, backup_type: str) -> tuple[list[tuple[Path, str]], int]:
    directory = station_dir(settings, station_row["id"])
    files: list[tuple[Path, str]] = []
    total = 0
    app_db = directory / "app.db"
    if _safe_regular(app_db):
        size = app_db.stat().st_size
        files.append((app_db, "app.db"))
        total += size
    station_json = directory / "station.json"
    if _safe_regular(station_json):
        size = station_json.stat().st_size
        files.append((station_json, "station.json"))
        total += size
    else:
        total += 512
    if directory.exists():
        for entry in directory.iterdir():
            if entry.name in {"app.db", "station.json"}:
                continue
            if _safe_top_file(entry):
                files.append((entry, entry.name))
                try:
                    total += entry.stat().st_size
                except OSError:
                    pass
    if backup_type == "full":
        for base_name in ("music", "covers"):
            base = directory / base_name
            if not base.exists():
                continue
            for root, dirnames, filenames in os.walk(base, followlinks=False):
                dirnames[:] = [name for name in dirnames if name not in {".pending", ".tmp"} and not name.startswith(".tmp")]
                for name in filenames:
                    path = Path(root) / name
                    if not _safe_regular(path):
                        continue
                    rel = f"{base_name}/{path.relative_to(base).as_posix()}"
                    try:
                        size = path.stat().st_size
                    except OSError:
                        continue
                    files.append((path, rel))
                    total += size
    overhead = max(4096, int(total * 0.05) + 2048 * max(1, len(files) // 8))
    return files, total + overhead


def estimate_backup(
    conn,
    settings,
    station_row,
    backup_type: str,
    *,
    ledger=None,
) -> dict:
    _files, estimate = _included_files(settings, station_row, backup_type)
    effective_ledger = ledger or DiskLedger(settings=settings)
    # Backups live under backups_dir, which may be its own mount; probe that
    # path rather than the station data directory.
    target = Path(settings.backups_dir)
    target.mkdir(parents=True, exist_ok=True)
    try:
        free, total = effective_ledger.probe(settings, target)
    except OSError:
        raise ApiError(503, "disk_check_failed", "Не удалось проверить свободное место на диске.") from None
    floor = effective_ledger.floor_bytes(settings)
    reserved = effective_ledger.reserved_bytes(settings=settings)
    available = free - floor - reserved
    fits = available >= estimate
    return {
        "station_id": station_row["id"],
        "type": backup_type,
        "estimate_bytes": estimate,
        "estimated_bytes": estimate,
        "size_bytes": estimate,
        "temp_bytes": estimate,
        "required_bytes": floor + reserved + estimate,
        "free_bytes": free,
        "total_bytes": total,
        "min_free_bytes": floor,
        "floor_bytes": floor,
        "reserved_bytes": reserved,
        "available_bytes": max(0, available),
        "remaining_after_bytes": free - estimate,
        "free_after_bytes": free - estimate,
        "remaining_bytes": free - estimate,
        "available_after_bytes": available - estimate,
        "fits": fits,
        "allowed": fits,
        "reason": None if fits else "Недостаточно свободного места на диске для резервной копии.",
    }


def _archive_name(backup_id: str, station_id: str, backup_type: str) -> str:
    suffix = "settings" if backup_type == "settings_data" else "full"
    return f"{backup_id}-{station_id}-{suffix}.tar.gz"


def backup_path(settings, file_name: str) -> Path:
    if not file_name or "/" in file_name or "\\" in file_name or file_name in (".", ".."):
        raise ApiError(404, "backup_file_not_found", "Файл резервной копии не найден.")
    root = Path(settings.backups_dir).resolve()
    candidate = (root / file_name).resolve()
    if not is_relative_to(candidate, root):
        raise ApiError(404, "backup_file_not_found", "Файл резервной копии не найден.")
    if not candidate.is_file() or candidate.is_symlink():
        raise ApiError(404, "backup_file_not_found", "Файл резервной копии не найден.")
    return candidate


# ---------------------------------------------------------------------------
# Archive writer helpers
# ---------------------------------------------------------------------------


class _CancelReader:
    def __init__(self, handle, cancel_check):
        self.handle = handle
        self.cancel_check = cancel_check

    def read(self, size: int = CHUNK) -> bytes:
        if self.cancel_check():
            raise BackupCancelled()
        return self.handle.read(size)


class _LedgerAccountingWriter:
    """File wrapper that hands the backup ledger claim back as bytes hit disk."""

    def __init__(self, handle, *, ledger, settings, station_id, owner_id, target):
        self.handle = handle
        self.ledger = ledger
        self.settings = settings
        self.station_id = station_id
        self.owner_id = owner_id
        self.target = target
        self.written = 0
        self.released = 0

    def write(self, data) -> int:
        result = self.handle.write(data)
        written = len(data) if result is None else int(result)
        self.written += written
        self._account(force=False)
        return result if result is not None else written

    def _account(self, *, force: bool) -> None:
        pending = self.written - self.released
        if pending <= 0:
            return
        if not force and pending < 64 * 1024:
            return
        try:
            result = self.ledger.release(
                self.settings,
                self.station_id,
                pending,
                owner_id=self.owner_id,
                target=self.target,
            )
            released = int(result.get("released_bytes") or 0)
        except Exception:  # noqa: BLE001 - final finally still releases the claim
            released = 0
        if released > 0:
            self.released += released

    def flush(self) -> None:
        self.handle.flush()
        self._account(force=False)

    def close_accounting(self) -> None:
        self.flush()
        self._account(force=True)


def _sanitize_station_db(source: Path, destination: Path) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    src = db.read_only_connection(source, timeout=5.0)
    dst = None
    try:
        dst = sqlite3.connect(str(destination))
        src.backup(dst)
        dst.execute("PRAGMA foreign_keys = ON")
        # Overwrite deleted cells instead of leaving secrets in free pages,
        # then VACUUM rebuilds a compact database without any prior pages.
        dst.execute("PRAGMA secure_delete = ON")
        tables = {
            row[0]
            for row in dst.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            ).fetchall()
        }
        if "settings" in tables:
            # Never export credentials or platform/runtime effective-state keys:
            # _qrng* (provider keys/UI markers) and _platform* (applied effective
            # ANU key/mode, slug etc.) are re-applied by the gateway after restore.
            dst.execute(
                "DELETE FROM settings WHERE key LIKE '\\_qrng%' ESCAPE '\\' "
                "OR key LIKE '\\_platform%' ESCAPE '\\' "
                "OR key IN ('admin_password_set', 'enrichment_own_key_encrypted')"
            )
        if "sessions" in tables:
            dst.execute("DELETE FROM sessions")
        if "admin" in tables:
            dst.execute("DELETE FROM admin")
        dst.commit()
        try:
            dst.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        except sqlite3.Error:
            pass
        dst.execute("PRAGMA journal_mode = DELETE")
        dst.execute("VACUUM")
        dst.commit()
    finally:
        if dst is not None:
            dst.close()
        src.close()
    for suffix in ("-wal", "-shm", "-journal"):
        sidecar = Path(f"{destination}{suffix}")
        try:
            if sidecar.exists():
                sidecar.unlink()
        except OSError:
            pass
    try:
        os.chmod(destination, 0o600)
    except OSError:
        pass


def _add_file(tar: tarfile.TarFile, arcname: str, source: Path, cancel_check) -> None:
    stat = source.stat()
    info = tarfile.TarInfo(name=arcname)
    info.size = int(stat.st_size)
    info.mtime = int(stat.st_mtime)
    info.mode = 0o640
    info.uid = 0
    info.gid = 0
    info.uname = ""
    info.gname = ""
    with open(source, "rb") as handle:
        tar.addfile(info, _CancelReader(handle, cancel_check))


def _add_dir(tar: tarfile.TarFile, arcname: str) -> None:
    info = tarfile.TarInfo(name=arcname)
    info.type = tarfile.DIRTYPE
    info.mode = 0o750
    tar.addfile(info)


def _build_manifest(settings, clock, station_row, backup_row, backup_type) -> dict:
    return {
        "format": "vanilla-dream-radio-backup",
        "format_version": 1,
        "backup_id": backup_row["id"],
        "station_id": station_row["id"],
        "type": backup_type,
        "created_at": backup_row["created_at"],
        "created_by": backup_row["created_by"],
        "platform_version": APP_VERSION,
        "station": {
            "id": station_row["id"],
            "slug": station_row["slug"],
            "name": station_row["name"],
            "description": station_row["description"] or "",
            "genre": station_row["genre"] or "",
            "stream_name": station_row["stream_name"],
            "icon": station_row["icon"],
            "color": station_row["color"],
            "visible": bool(station_row["visible"]),
            "order_index": int(station_row["order_index"]),
            "port": int(station_row["port"]),
            "bitrate_override": station_row["bitrate_override"],
            "timezone_override": station_row["timezone_override"],
            "transition_override": station_row["transition_override"],
            "anu_mode": station_row["anu_mode"] or "inherit",
            "desired_state": station_row["desired_state"],
            "created_at": station_row["created_at"],
        },
        "contents": {
            "database": True,
            "config": True,
            "music": backup_type == "full",
            "covers": backup_type == "full",
        },
        "notes": (
            "settings_data содержит базу и конфигурацию без аудиофайлов и обложек."
            if backup_type == "settings_data"
            else "Полная копия станции содержит базу, конфигурацию, музыку и обложки."
        ),
        "secrets_included": False,
    }


# ---------------------------------------------------------------------------
# Manager
# ---------------------------------------------------------------------------


class BackupManager:
    def __init__(self, app) -> None:
        self.app = app
        self.settings = app.state.settings
        self.clock: Clock = app.state.clock
        self._threads: dict[str, threading.Thread] = {}
        self._cancel_events: dict[str, threading.Event] = {}
        self._lock = threading.Lock()
        self._scheduler_task: asyncio.Task | None = None
        self._stop_event = asyncio.Event()

    def _ledger(self) -> DiskLedger:
        ledger = getattr(self.app.state, "disk_ledger", None)
        if ledger is None:
            ledger = DiskLedger(settings=self.settings)
            self.app.state.disk_ledger = ledger
        return ledger

    # -- create/list/download/delete -----------------------------------
    def create_record(
        self,
        conn,
        station_row,
        backup_type: str,
        *,
        trigger: str = "manual",
        actor_id: str | None = None,
    ) -> dict:
        if backup_type not in BACKUP_TYPES:
            raise ApiError(422, "invalid_backup_type", "Недопустимый тип резервной копии.")
        ledger = self._ledger()
        info = estimate_backup(
            conn, self.settings, station_row, backup_type, ledger=ledger
        )
        if not info["fits"]:
            raise ApiError(
                507,
                "insufficient_disk",
                "Недостаточно свободного места для резервной копии с учётом резерва.",
                extra={
                    "estimate_bytes": info["estimate_bytes"],
                    "free_bytes": info["free_bytes"],
                    "min_free_bytes": info["min_free_bytes"],
                    "reserved_bytes": info.get("reserved_bytes", 0),
                    "available_bytes": info.get("available_bytes", 0),
                    "required_bytes": info["required_bytes"],
                },
            )
        backup_id = BACKUP_ID_PREFIX + secrets.token_hex(6)
        owner_id = f"backup:{backup_id}"
        reservation = ledger.reserve(
            self.settings,
            station_row["id"],
            info["estimate_bytes"],
            owner_id=owner_id,
            kind="backup",
            target=Path(self.settings.backups_dir),
        )
        if not reservation.get("ok"):
            raise ApiError(
                507,
                "insufficient_disk",
                "Недостаточно свободного места для резервной копии с учётом резерва.",
                extra={
                    "estimate_bytes": info["estimate_bytes"],
                    "free_bytes": reservation.get("free_bytes"),
                    "min_free_bytes": reservation.get("floor_bytes"),
                    "reserved_bytes": reservation.get("total_reserved_bytes"),
                    "available_bytes": reservation.get("available_bytes"),
                    "required_bytes": info["estimate_bytes"],
                },
            )
        stamp = to_iso(self.clock.now()) or ""
        try:
            with db.transaction(conn):
                conn.execute(
                    "INSERT INTO backups(id, station_id, type, trigger_type, state, created_by, "
                    "created_at, estimate_bytes) VALUES(?, ?, ?, ?, 'queued', ?, ?, ?)",
                    (
                        backup_id,
                        station_row["id"],
                        backup_type,
                        trigger,
                        actor_id,
                        stamp,
                        info["estimate_bytes"],
                    ),
                )
                db.log_audit(
                    conn,
                    stamp,
                    actor_id,
                    "backup.create",
                    station_row["id"],
                    {"backup_id": backup_id, "type": backup_type, "trigger": trigger},
                )
                row = conn.execute(
                    "SELECT * FROM backups WHERE id = ?", (backup_id,)
                ).fetchone()
            self.start(backup_id)
        except BaseException:
            ledger.release_owner(owner_id, settings=self.settings)
            raise
        return backup_payload(row, station_row)

    def start(self, backup_id: str) -> None:
        with self._lock:
            if backup_id in self._threads and self._threads[backup_id].is_alive():
                return
            cancel_event = threading.Event()
            self._cancel_events[backup_id] = cancel_event
            thread = threading.Thread(
                target=self._run_backup,
                args=(backup_id, cancel_event),
                name=f"vd-backup-{backup_id}",
                daemon=True,
            )
            self._threads[backup_id] = thread
            thread.start()

    def wait(self, backup_id: str, timeout: float = 10.0) -> None:
        with self._lock:
            thread = self._threads.get(backup_id)
        if thread is not None:
            thread.join(timeout)

    def request_cancel(self, backup_id: str) -> None:
        with self._lock:
            event = self._cancel_events.get(backup_id)
        if event is not None:
            event.set()

    def _run_backup(self, backup_id: str, cancel_event: threading.Event) -> None:
        conn = db.open_db(self.settings)
        temp_dir: Path | None = None
        temp_archive: Path | None = None
        ledger = self._ledger()
        owner_id = f"backup:{backup_id}"
        try:
            row = conn.execute("SELECT * FROM backups WHERE id = ?", (backup_id,)).fetchone()
            if row is None:
                return
            if row["cancel_requested"]:
                self._finish_cancelled(conn, backup_id)
                return
            stamp = now_iso(self.clock)
            with db.transaction(conn):
                conn.execute(
                    "UPDATE backups SET state = 'running', started_at = ? "
                    "WHERE id = ? AND state IN ('queued','cancelling')",
                    (stamp, backup_id),
                )
            station_row = get_station_by_id(conn, row["station_id"])
            if station_row is None:
                raise BackupFailure("station_missing")
            backup_type = row["type"]
            files, expected = _included_files(self.settings, station_row, backup_type)
            existing_claim = ledger.reserved_for(owner_id, settings=self.settings)
            if expected > existing_claim:
                reserve_result = ledger.reserve(
                    self.settings,
                    station_row["id"],
                    expected - existing_claim,
                    owner_id=owner_id,
                    kind="backup",
                    target=Path(self.settings.backups_dir),
                )
                if not reserve_result.get("ok"):
                    raise BackupFailure("insufficient_disk")
            try:
                try:
                    check_disk_space(
                        self.settings,
                        expected,
                        target=Path(self.settings.backups_dir),
                    )
                except TypeError:
                    # Legacy/injected test hook with a two-argument signature.
                    check_disk_space(self.settings, expected)
            except ApiError:
                raise BackupFailure("insufficient_disk")
            if cancel_event.is_set():
                raise BackupCancelled()
            backups_root = Path(self.settings.backups_dir)
            tmp_root = backups_root / TMP_PREFIX
            tmp_root.mkdir(parents=True, exist_ok=True)
            temp_dir = tmp_root / f"backup-{backup_id}-{secrets.token_hex(4)}"
            temp_dir.mkdir(parents=True, exist_ok=False)
            os.chmod(temp_dir, 0o750)
            temp_archive = temp_dir / "archive.tar.gz"

            manifest = _build_manifest(
                self.settings, self.clock, station_row, row, backup_type
            )

            def cancelled() -> bool:
                return cancel_event.is_set()

            with open(temp_archive, "wb") as raw_archive:
                accounting = _LedgerAccountingWriter(
                    raw_archive,
                    ledger=ledger,
                    settings=self.settings,
                    station_id=station_row["id"],
                    owner_id=owner_id,
                    target=Path(self.settings.backups_dir),
                )
                with tarfile.open(fileobj=accounting, mode="w:gz", compresslevel=6) as tar:
                    raw = json.dumps(manifest, ensure_ascii=False, indent=2).encode("utf-8")
                    info = tarfile.TarInfo("manifest.json")
                    info.size = len(raw)
                    info.mode = 0o640
                    tar.addfile(info, io.BytesIO(raw))

                    station_json = station_dir(self.settings, station_row["id"]) / "station.json"
                    if not _safe_regular(station_json):
                        generated = json.dumps(
                            {
                                "id": station_row["id"],
                                "slug": station_row["slug"],
                                "name": station_row["name"],
                                "description": station_row["description"] or "",
                                "genre": station_row["genre"] or "",
                                "stream_name": station_row["stream_name"],
                                "icon": station_row["icon"],
                                "color": station_row["color"],
                                "visible": bool(station_row["visible"]),
                                "port": int(station_row["port"]),
                            },
                            ensure_ascii=False,
                            indent=2,
                        ).encode("utf-8")
                        info = tarfile.TarInfo("station.json")
                        info.size = len(generated)
                        info.mode = 0o640
                        tar.addfile(info, io.BytesIO(generated))

                    for source, arcname in files:
                        if cancelled():
                            raise BackupCancelled()
                        if arcname == "app.db":
                            sanitized = temp_dir / "app.db"
                            _sanitize_station_db(source, sanitized)
                            _add_file(tar, "app.db", sanitized, cancelled)
                        else:
                            _add_file(tar, arcname, source, cancelled)
                    if backup_type == "full":
                        if cancelled():
                            raise BackupCancelled()
                        _add_dir(tar, "music/")
                        _add_dir(tar, "covers/")
                accounting.close_accounting()

            if cancelled():
                raise BackupCancelled()
            # Verify archive integrity before publishing it.
            with tarfile.open(temp_archive, "r:gz") as check:
                names = check.getnames()
                if "manifest.json" not in names:
                    raise BackupFailure("archive_verify_failed")
            size = temp_archive.stat().st_size
            if size <= 0:
                raise BackupFailure("archive_verify_failed")
            file_name = _archive_name(backup_id, station_row["id"], backup_type)
            destination = backups_root / file_name
            os.replace(temp_archive, destination)
            try:
                os.chmod(destination, 0o640)
            except OSError:
                pass
            finished = now_iso(self.clock)
            with db.transaction(conn):
                conn.execute(
                    "UPDATE backups SET state = 'success', file_name = ?, size_bytes = ?, "
                    "verified = 1, finished_at = ?, error = NULL WHERE id = ?",
                    (file_name, size, finished, backup_id),
                )
                db.log_audit(
                    conn,
                    finished,
                    row["created_by"],
                    "backup.success",
                    station_row["id"],
                    {"backup_id": backup_id, "type": backup_type, "size_bytes": size},
                )
            if row["trigger_type"] == "auto":
                self._apply_retention(conn, station_row["id"], backup_type)
        except BackupCancelled:
            self._finish_cancelled(conn, backup_id)
        except BackupFailure as exc:
            self._finish_failed(conn, backup_id, exc.code)
        except Exception as exc:  # noqa: BLE001 - never crash the gateway worker
            LOGGER.warning("backup %s failed: %s", backup_id, type(exc).__name__)
            self._finish_failed(conn, backup_id, "archive_failed")
        finally:
            try:
                ledger.release_owner(owner_id, settings=self.settings)
            except Exception:  # noqa: BLE001 - cleanup must not hide the result
                LOGGER.warning("failed to release backup disk claim %s", backup_id)
            try:
                if temp_archive is not None and temp_archive.exists():
                    temp_archive.unlink()
            except OSError:
                pass
            if temp_dir is not None and temp_dir.exists():
                shutil.rmtree(temp_dir, ignore_errors=True)
            try:
                tmp_root = Path(self.settings.backups_dir) / TMP_PREFIX
                if tmp_root.exists() and not any(tmp_root.iterdir()):
                    tmp_root.rmdir()
            except OSError:
                pass
            conn.close()
            with self._lock:
                self._cancel_events.pop(backup_id, None)

    def _finish_failed(self, conn, backup_id: str, code: str) -> None:
        stamp = now_iso(self.clock)
        with db.transaction(conn):
            conn.execute(
                "UPDATE backups SET state = 'failed', finished_at = ?, error = ? "
                "WHERE id = ?",
                (stamp, code, backup_id),
            )

    def _finish_cancelled(self, conn, backup_id: str) -> None:
        stamp = now_iso(self.clock)
        with db.transaction(conn):
            conn.execute(
                "UPDATE backups SET state = 'cancelled', finished_at = ?, error = 'cancelled' "
                "WHERE id = ?",
                (stamp, backup_id),
            )

    def _apply_retention(self, conn, station_id: str, backup_type: str) -> None:
        policy = _stored_policy(conn)
        keep = max(1, int(policy.get("retention_keep") or 1))
        rows = conn.execute(
            "SELECT * FROM backups WHERE station_id = ? AND type = ? AND trigger_type = 'auto' "
            "AND state = 'success' ORDER BY finished_at DESC, created_at DESC, rowid DESC",
            (station_id, backup_type),
        ).fetchall()
        for row in rows[keep:]:
            try:
                if row["file_name"]:
                    path = backup_path(self.settings, row["file_name"])
                    path.unlink(missing_ok=True)
            except (ApiError, OSError):
                continue
            with db.transaction(conn):
                conn.execute("DELETE FROM backups WHERE id = ?", (row["id"],))
                db.log_audit(
                    conn,
                    now_iso(self.clock),
                    None,
                    "backup.retention.delete",
                    station_id,
                    {"backup_id": row["id"]},
                )

    # -- automatic scheduler -------------------------------------------
    def run_due(self, now: datetime | None = None) -> list[str]:
        conn = db.open_db(self.settings)
        started: list[str] = []
        try:
            policy = _stored_policy(conn)
            policy_info = policy_payload(conn)
            if not policy.get("auto_backups"):
                return []
            now = now or self.clock.now()
            next_at = parse_iso(policy_info.get("next_run_at"))
            if next_at is None:
                # Enabling without a stored schedule waits one interval; the
                # owner can always run a manual backup immediately.
                with db.transaction(conn):
                    db.set_setting(
                        conn,
                        "backup_next_run_at",
                        to_iso(now + timedelta(hours=policy["interval_hours"])) or "",
                        to_iso(now) or "",
                    )
                return []
            if next_at > now:
                return []
            if policy["station_ids"] == "all":
                rows = conn.execute(
                    "SELECT * FROM stations WHERE deleting = 0 AND provision_state = 'ready' "
                    "ORDER BY order_index ASC, created_at ASC, id ASC"
                ).fetchall()
            else:
                rows = []
                for station_id in policy["station_ids"]:
                    row = get_station_by_id(conn, station_id)
                    if row is not None:
                        rows.append(row)
            for row in rows:
                active = conn.execute(
                    "SELECT 1 FROM backups WHERE station_id = ? AND type = ? "
                    "AND trigger_type = 'auto' AND state IN ('queued','running','cancelling') LIMIT 1",
                    (row["id"], policy["type"]),
                ).fetchone()
                if active is not None:
                    continue
                try:
                    payload = self.create_record(
                        conn,
                        row,
                        policy["type"],
                        trigger="auto",
                        actor_id=None,
                    )
                    started.append(payload["id"])
                except ApiError as exc:
                    if exc.code == "insufficient_disk":
                        LOGGER.warning(
                            "automatic backup skipped for %s: insufficient disk", row["id"]
                        )
                        continue
                    raise
            stamp = to_iso(now) or ""
            with db.transaction(conn):
                db.set_setting(
                    conn,
                    "backup_last_auto_run_at",
                    stamp,
                    stamp,
                )
                db.set_setting(
                    conn,
                    "backup_next_run_at",
                    to_iso(now + timedelta(hours=policy["interval_hours"])) or "",
                    stamp,
                )
            return started
        finally:
            conn.close()

    async def scheduler_loop(self) -> None:
        tick = max(0.05, float(getattr(self.settings, "backup_tick_seconds", 60.0) or 60.0))
        while not self._stop_event.is_set():
            try:
                await asyncio.to_thread(self.run_due)
            except Exception:  # noqa: BLE001
                LOGGER.warning("backup scheduler pass failed", exc_info=False)
            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=tick)
            except (asyncio.TimeoutError, TimeoutError):
                continue

    def start_scheduler(self) -> None:
        if not getattr(self.settings, "backup_scheduler_enabled", True):
            return
        if self._scheduler_task is not None and not self._scheduler_task.done():
            return
        self._scheduler_task = asyncio.create_task(
            self.scheduler_loop(), name="vd-platform-backups"
        )

    async def stop(self) -> None:
        self._stop_event.set()
        task = self._scheduler_task
        if task is not None:
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):
                pass
        with self._lock:
            threads = list(self._threads.values())
        for thread in threads:
            if thread.is_alive():
                thread.join(timeout=1.0)

    def cancel(self, conn, backup_id: str) -> dict:
        row = conn.execute("SELECT * FROM backups WHERE id = ?", (backup_id,)).fetchone()
        if row is None:
            raise ApiError(404, "backup_not_found", "Резервная копия не найдена.")
        if row["state"] not in ("queued", "running", "cancelling"):
            return {
                "ok": True,
                "cancelled": False,
                "backup": backup_payload(row),
            }
        self.request_cancel(backup_id)
        with db.transaction(conn):
            conn.execute(
                "UPDATE backups SET cancel_requested = 1, state = 'cancelling' WHERE id = ?",
                (backup_id,),
            )
            updated = conn.execute(
                "SELECT * FROM backups WHERE id = ?", (backup_id,)
            ).fetchone()
        return {
            "ok": True,
            "cancelling": True,
            "cancelled": False,
            "backup": backup_payload(updated),
        }

    # -- delete ---------------------------------------------------------
    def delete(self, conn, backup_id: str) -> dict:
        row = conn.execute("SELECT * FROM backups WHERE id = ?", (backup_id,)).fetchone()
        if row is None:
            raise ApiError(404, "backup_not_found", "Резервная копия не найдена.")
        if row["state"] in ("queued", "running", "cancelling"):
            self.request_cancel(backup_id)
            stamp = now_iso(self.clock)
            with db.transaction(conn):
                conn.execute(
                    "UPDATE backups SET cancel_requested = 1, state = 'cancelling' WHERE id = ?",
                    (backup_id,),
                )
                updated = conn.execute(
                    "SELECT * FROM backups WHERE id = ?", (backup_id,)
                ).fetchone()
            return {"ok": True, "cancelling": True, "backup": backup_payload(updated)}
        if row["file_name"]:
            try:
                path = backup_path(self.settings, row["file_name"])
                path.unlink(missing_ok=True)
            except ApiError:
                pass
        stamp = now_iso(self.clock)
        with db.transaction(conn):
            conn.execute("DELETE FROM backups WHERE id = ?", (backup_id,))
            db.log_audit(
                conn, stamp, None, "backup.delete", row["station_id"], {"backup_id": backup_id}
            )
        return {"ok": True, "deleted": True, "id": backup_id}

    # -- restore --------------------------------------------------------
    def _validate_archive(self, archive_path: Path, backup_row) -> dict:
        try:
            with tarfile.open(archive_path, "r:gz") as tar:
                members = tar.getmembers()
                allowed_paths: list[tuple[tarfile.TarInfo, str]] = []
                total_size = 0
                for member in members:
                    name = member.name
                    if name.startswith("/") or ".." in Path(name).parts or "\\" in name:
                        raise BackupFailure("archive_invalid")
                    if member.issym() or member.islnk() or member.isdev() or member.isfifo():
                        raise BackupFailure("archive_invalid")
                    if member.isdir():
                        if name.strip("/") not in {
                            "music",
                            "covers",
                        } and not name.strip("/").startswith(("music/", "covers/")):
                            raise BackupFailure("archive_invalid")
                        continue
                    if not member.isfile():
                        raise BackupFailure("archive_invalid")
                    if not (
                        name in {"manifest.json", "station.json", "app.db"}
                        or name.startswith("music/")
                        or name.startswith("covers/")
                    ):
                        raise BackupFailure("archive_invalid")
                    total_size += int(member.size or 0)
                    allowed_paths.append((member, name))
                manifest_member = next(
                    (m for m, n in allowed_paths if n == "manifest.json"), None
                )
                if manifest_member is None:
                    raise BackupFailure("archive_invalid")
                manifest_file = tar.extractfile(manifest_member)
                if manifest_file is None:
                    raise BackupFailure("archive_invalid")
                manifest = json.loads(manifest_file.read(1024 * 1024).decode("utf-8"))
        except BackupFailure:
            raise
        except Exception:  # noqa: BLE001
            raise ApiError(422, "restore_validation_failed", "Архив резервной копии повреждён или недопустим.") from None
        if not isinstance(manifest, dict):
            raise ApiError(422, "restore_validation_failed", "Архив резервной копии повреждён.")
        if manifest.get("format") != "vanilla-dream-radio-backup" or manifest.get("format_version") != 1:
            raise ApiError(422, "restore_validation_failed", "Формат архива не поддерживается.")
        if manifest.get("station_id") != backup_row["station_id"] or manifest.get("backup_id") != backup_row["id"]:
            raise ApiError(422, "restore_validation_failed", "Архив относится к другой станции или копии.")
        if manifest.get("type") != backup_row["type"]:
            raise ApiError(422, "restore_validation_failed", "Тип архива не совпадает с записью копии.")
        station_meta = manifest.get("station")
        if not isinstance(station_meta, dict) or station_meta.get("id") != backup_row["station_id"]:
            raise ApiError(422, "restore_validation_failed", "Метаданные станции в архиве некорректны.")
        return {"manifest": manifest, "members": allowed_paths, "total_size": total_size}

    def _extract_archive(
        self, archive_path: Path, destination: Path, members: list, cancel_check
    ) -> None:
        destination.mkdir(parents=True, exist_ok=False)
        with tarfile.open(archive_path, "r:gz") as tar:
            for member, name in members:
                if cancel_check():
                    raise BackupCancelled()
                target = destination / name
                target.parent.mkdir(parents=True, exist_ok=True)
                source = tar.extractfile(member)
                if source is None:
                    raise ApiError(422, "restore_validation_failed", "Архив повреждён.")
                with open(target, "wb") as handle:
                    while True:
                        if cancel_check():
                            raise BackupCancelled()
                        chunk = source.read(CHUNK)
                        if not chunk:
                            break
                        handle.write(chunk)
                try:
                    os.chmod(target, STATION_FILE_MODE)
                except OSError:
                    pass

    def _rollback_restore(
        self,
        directory: Path,
        rollback_dir: Path,
        touched: list[str],
        is_new_station: bool,
        preexisting_dir: bool,
    ) -> bool:
        """Restore the previous station files after a failed restore apply."""

        if is_new_station and not preexisting_dir:
            try:
                if directory.exists():
                    shutil.rmtree(directory)
                return not directory.exists()
            except OSError:
                return False
        ok = True
        for name in reversed(list(dict.fromkeys(touched))):
            target = directory / name
            saved = rollback_dir / name
            try:
                if saved.exists():
                    if target.exists():
                        if target.is_dir() and not target.is_symlink():
                            shutil.rmtree(target)
                        else:
                            target.unlink(missing_ok=True)
                    target.parent.mkdir(parents=True, exist_ok=True)
                    shutil.move(str(saved), str(target))
                elif target.exists():
                    if target.is_dir() and not target.is_symlink():
                        shutil.rmtree(target)
                    else:
                        target.unlink(missing_ok=True)
            except OSError:
                ok = False
        return ok

    def _sync_restored_desired_state(self, directory: Path, desired: str) -> None:
        """Keep a restored station stopped unless it was playing in the registry."""

        db_path = directory / "app.db"
        if not db_path.is_file() or db_path.is_symlink():
            return
        try:
            conn = sqlite3.connect(str(db_path), timeout=5)
            try:
                tables = {
                    row[0]
                    for row in conn.execute(
                        "SELECT name FROM sqlite_master WHERE type = 'table'"
                    ).fetchall()
                }
                if "settings" in tables:
                    with conn:
                        conn.execute(
                            "INSERT INTO settings(key, value) VALUES('desired_state', ?) "
                            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                            (desired,),
                        )
            finally:
                conn.close()
        except sqlite3.Error:
            # A settings_data archive of a never-started station may have no DB;
            # the station backend creates its schema on first start.
            return

    def restore(
        self,
        conn,
        qrng,
        runner,
        backup_id: str,
        body: dict,
        actor_id: str,
    ) -> dict:
        """Validate and apply a restore of one station from a verified archive.

        Returns metadata; the async route applies the effective-settings push.
        """

        if not isinstance(body, dict):
            raise ApiError(422, "invalid_body", "Некорректный запрос.")
        if body.get("confirm") is not True:
            raise ApiError(
                422,
                "confirmation_required",
                "Подтвердите восстановление резервной копии.",
            )
        row = conn.execute("SELECT * FROM backups WHERE id = ?", (backup_id,)).fetchone()
        if row is None:
            raise ApiError(404, "backup_not_found", "Резервная копия не найдена.")
        if row["state"] != "success" or not row["file_name"]:
            raise ApiError(409, "backup_not_ready", "Восстановить можно только успешную резервную копию.")
        archive_path = backup_path(self.settings, row["file_name"])
        validated = self._validate_archive(archive_path, row)
        manifest = validated["manifest"]
        total_size = validated["total_size"]
        station_id = row["station_id"]
        existing = get_station_by_id(conn, station_id)
        station_meta = manifest["station"]
        desired_slug = str(station_meta.get("slug") or "")
        try:
            desired_slug = validate_slug(desired_slug)
        except ApiError:
            if existing is None:
                raise ApiError(422, "restore_validation_failed", "Некорректный адрес станции в архиве.")
            desired_slug = existing["slug"]
        if existing is not None and desired_slug != existing["slug"]:
            if slug_taken(conn, desired_slug, exclude_station_id=station_id):
                raise ApiError(
                    409,
                    "slug_taken",
                    "Адрес станции из архива уже занят другой станцией.",
                )
        if existing is None and slug_taken(conn, desired_slug):
            raise ApiError(
                409,
                "slug_taken",
                "Адрес станции из архива уже занят другой станцией.",
            )
        try:
            check_disk_space(self.settings, total_size)
        except ApiError as exc:
            raise ApiError(
                507,
                "insufficient_disk",
                "Недостаточно свободного места для безопасного восстановления.",
                extra=exc.extra,
            ) from None
        backups_root = Path(self.settings.backups_dir)
        tmp_root = backups_root / TMP_PREFIX
        extract_dir = tmp_root / f"restore-{backup_id}-{secrets.token_hex(4)}"
        cancel_event = threading.Event()
        was_playing = bool(existing is not None and existing["desired_state"] == "playing")
        committed = False
        provisioned_helper = False
        runtime_stopped = False
        chosen_port: int | None = None
        directory: Path | None = None
        preexisting_dir = False
        rollback_dir: Path | None = None
        touched: list[str] = []
        ledger = self._ledger()
        reserved_owner_ids: list[str] = []
        try:
            # Reserve both the extracted temporary payload and the final
            # restored target size before stopping the station or mutating disk.
            if total_size > 0:
                restore_token = secrets.token_hex(8)
                for suffix, reserve_target in (
                    ("temp", backups_root),
                    ("target", Path(self.settings.data_dir)),
                ):
                    owner_id = f"restore-{suffix}:{backup_id}:{restore_token}"
                    reservation = ledger.reserve(
                        self.settings,
                        station_id,
                        total_size,
                        owner_id=owner_id,
                        kind="restore",
                        target=reserve_target,
                    )
                    if not reservation.get("ok"):
                        raise ApiError(
                            507,
                            "insufficient_disk",
                            "Недостаточно свободного места для безопасного восстановления.",
                            extra={
                                key: reservation[key]
                                for key in (
                                    "available_bytes",
                                    "free_bytes",
                                    "floor_bytes",
                                    "total_reserved_bytes",
                                )
                                if key in reservation
                            },
                        )
                    reserved_owner_ids.append(owner_id)
            tmp_root.mkdir(parents=True, exist_ok=True)
            self._extract_archive(
                archive_path,
                extract_dir,
                validated["members"],
                cancel_event.is_set,
            )
            db_file = extract_dir / "app.db"
            if db_file.exists():
                try:
                    check = sqlite3.connect(f"file:{db_file}?mode=ro", uri=True)
                    try:
                        result = check.execute("PRAGMA integrity_check").fetchone()
                    finally:
                        check.close()
                except sqlite3.Error:
                    raise ApiError(422, "restore_validation_failed", "База данных в архиве повреждена.") from None
                if not result or str(result[0]).lower() != "ok":
                    raise ApiError(422, "restore_validation_failed", "База данных в архиве не прошла проверку.")
            station_meta = self._sanitize_station_meta(station_meta, desired_slug)
            if existing is not None:
                try:
                    runner("stop", station_id)
                    runtime_stopped = True
                except Exception:  # noqa: BLE001
                    raise ApiError(
                        502,
                        "runtime_command_failed",
                        "Не удалось остановить станцию перед восстановлением.",
                    ) from None
                # Normal stop keeps the management backend running; restoring
                # the SQLite database requires the station backend offline too.
                try:
                    runner("stop_backend", station_id)
                except Exception:  # noqa: BLE001
                    raise ApiError(
                        502,
                        "runtime_command_failed",
                        "Не удалось остановить backend станции перед восстановлением.",
                    ) from None
            else:
                chosen_port = int(
                    station_meta.get("port") or next_port(conn, self.settings.station_port_start)
                )
                if conn.execute(
                    "SELECT 1 FROM stations WHERE port = ?", (chosen_port,)
                ).fetchone() is not None:
                    chosen_port = next_port(conn, self.settings.station_port_start)
            stamp = now_iso(self.clock)
            directory = station_dir(self.settings, station_id)
            preexisting_dir = directory.exists()
            provision_helper = (
                getattr(runner, "provision", None)
                if runner is not None and callable(runner)
                else None
            )
            if existing is None and callable(provision_helper):
                # A deleted station lost its systemd unit/user; provision it
                # before writing restored files so ownership can be restored to
                # the station UID afterwards (files are written as vdradio).
                try:
                    provision_helper(
                        station_id,
                        station_meta["slug"],
                        chosen_port,
                        station_meta["name"],
                    )
                    provisioned_helper = True
                except Exception as exc:  # noqa: BLE001
                    raise ApiError(
                        502,
                        "station_provision_failed",
                        "Не удалось подготовить службу восстанавливаемой станции.",
                    ) from exc
            create_station_layout(self.settings, {"id": station_id})
            rollback_dir = directory / f".restore-old-{secrets.token_hex(4)}"
            rollback_dir.mkdir(parents=True, exist_ok=False)
            try:
                # Database replacement is shared by both backup types.
                for suffix in ("app.db", "app.db-wal", "app.db-shm"):
                    name = suffix
                    candidate = directory / name
                    if candidate.exists():
                        shutil.move(str(candidate), str(rollback_dir / name))
                    touched.append(name)
                if db_file.exists():
                    for sidecar in (extract_dir / "app.db-wal", extract_dir / "app.db-shm"):
                        if sidecar.exists():
                            sidecar.unlink()
                    self._move_or_copy(db_file, directory / "app.db")
                if row["type"] == "full":
                    for name in ("music", "covers"):
                        target = directory / name
                        if target.exists():
                            shutil.move(str(target), str(rollback_dir / name))
                        touched.append(name)
                        extracted = extract_dir / name
                        if extracted.exists():
                            shutil.move(str(extracted), str(target))
                        else:
                            target.mkdir(parents=True, exist_ok=True)
                            apply_station_path_permissions(
                                target,
                                is_dir=True,
                                group_name=getattr(self.settings, "station_group", "vdradio"),
                            )
                # Preserve metadata file rollback point, then rewrite config.
                config_file = directory / "station.json"
                if config_file.exists():
                    shutil.move(str(config_file), str(rollback_dir / "station.json"))
                touched.append("station.json")
                self._sync_restored_desired_state(
                    directory, "playing" if was_playing else "stopped"
                )
                config_row = {
                    "id": station_id,
                    "slug": station_meta["slug"],
                    "name": station_meta["name"],
                    "description": station_meta["description"],
                    "genre": station_meta["genre"],
                    "stream_name": station_meta["stream_name"],
                    "icon": station_meta["icon"],
                    "color": station_meta["color"],
                    "visible": station_meta["visible"],
                    "port": int(existing["port"]) if existing is not None else int(chosen_port),
                    "updated_at": stamp,
                }
                write_station_config_file(self.settings, config_row, conn)
                # Restore station-UID ownership and group rwX (2770/0660) after
                # all gateway file operations, before backend/engine start.
                try:
                    if runner is None or not callable(runner):
                        raise RuntimeError("runner unavailable")
                    ownership_result = runner("fix_ownership", station_id)
                    if isinstance(ownership_result, dict) and ownership_result.get("ok") is False:
                        raise RuntimeError("fix_ownership failed")
                except Exception as exc:  # noqa: BLE001
                    raise ApiError(
                        502,
                        "restore_ownership_failed",
                        "Не удалось восстановить права файлов станции. Восстановление отменено.",
                    ) from exc
                with db.transaction(conn):
                    if existing is None:
                        if conn.execute(
                            "SELECT 1 FROM stations WHERE port = ?", (chosen_port,)
                        ).fetchone() is not None:
                            raise ApiError(
                                409,
                                "port_conflict",
                                "Порт станции уже занят. Повторите восстановление.",
                            )
                        order = conn.execute(
                            "SELECT COALESCE(MAX(order_index), -1) AS m FROM stations"
                        ).fetchone()["m"]
                        conn.execute(
                            "INSERT INTO stations(id, slug, name, description, genre, stream_name, "
                            "icon, color, visible, order_index, port, data_dir, created_at, updated_at, "
                            "revision, bitrate_override, timezone_override, transition_override, "
                            "anu_mode, desired_state, observed_state) "
                            "VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?, ?, 'inherit', 'stopped', 'stopped')",
                            (
                                station_id,
                                station_meta["slug"],
                                station_meta["name"],
                                station_meta["description"],
                                station_meta["genre"],
                                station_meta["stream_name"],
                                station_meta["icon"],
                                station_meta["color"],
                                station_meta["visible"],
                                int(order) + 1,
                                chosen_port,
                                str(directory),
                                station_meta.get("created_at") or stamp,
                                stamp,
                                station_meta["bitrate_override"],
                                station_meta["timezone_override"],
                                station_meta["transition_override"],
                            ),
                        )
                    else:
                        conn.execute(
                            "UPDATE stations SET slug = ?, name = ?, description = ?, genre = ?, "
                            "stream_name = ?, icon = ?, color = ?, visible = ?, bitrate_override = ?, "
                            "timezone_override = ?, transition_override = ?, revision = revision + 1, "
                            "updated_at = ? WHERE id = ?",
                            (
                                station_meta["slug"],
                                station_meta["name"],
                                station_meta["description"],
                                station_meta["genre"],
                                station_meta["stream_name"],
                                station_meta["icon"],
                                station_meta["color"],
                                station_meta["visible"],
                                station_meta["bitrate_override"],
                                station_meta["timezone_override"],
                                station_meta["transition_override"],
                                stamp,
                                station_id,
                            ),
                        )
                    if existing is None:
                        record_slug_history(
                            conn, station_meta["slug"], station_id, stamp
                        )
                    else:
                        if existing["slug"] != station_meta["slug"]:
                            record_slug_history(
                                conn, existing["slug"], station_id, stamp, release=True
                            )
                        record_slug_history(
                            conn, station_meta["slug"], station_id, stamp
                        )
                    conn.execute(
                        "UPDATE backups SET restored_at = ? WHERE id = ?", (stamp, backup_id)
                    )
                    db.log_audit(
                        conn,
                        stamp,
                        actor_id,
                        "backup.restore",
                        station_id,
                        {"backup_id": backup_id, "type": row["type"]},
                    )
                committed = True
            except BaseException:
                if not committed:
                    self._rollback_restore(
                        directory,
                        rollback_dir,
                        touched,
                        existing is None,
                        preexisting_dir,
                    )
                raise
            if rollback_dir is not None and rollback_dir.exists():
                shutil.rmtree(rollback_dir, ignore_errors=True)
            runtime_result = {"applied": False, "error": "skipped"}
            try:
                if existing is not None:
                    if was_playing:
                        runner("start", station_id)
                    else:
                        # Existing stopped station: restart only the management
                        # backend; the engine stays off.
                        runner("start_backend", station_id)
                elif provisioned_helper:
                    # Provisioned restored station: start only the management
                    # backend; no engine start is requested.
                    runner("start_backend", station_id)
                else:
                    # A restored deleted station needs auto-provisioning via
                    # `start`; stop its engine right away to keep it stopped.
                    runner("start", station_id)
                    runner("stop", station_id)
                with db.transaction(conn):
                    conn.execute(
                        "UPDATE stations SET observed_state = ?, last_lifecycle_error = NULL "
                        "WHERE id = ?",
                        ("running" if was_playing else "stopped", station_id),
                    )
                runtime_result = {"applied": True, "restarted": bool(was_playing)}
            except Exception:  # noqa: BLE001
                with db.transaction(conn):
                    conn.execute(
                        "UPDATE stations SET observed_state = 'stopped', "
                        "last_lifecycle_error = 'restart_failed' WHERE id = ?",
                        (station_id,),
                    )
                runtime_result = {"applied": False, "error": "restart_failed"}
            station_final = conn.execute(
                "SELECT * FROM stations WHERE id = ?", (station_id,)
            ).fetchone()
            return {
                "ok": True,
                "backup": backup_payload(
                    conn.execute("SELECT * FROM backups WHERE id = ?", (backup_id,)).fetchone(),
                    station_final,
                ),
                "station": station_payload(self.settings, station_final),
                "restored_station_id": station_id,
                "restored_type": row["type"],
                "restarted": bool(was_playing),
                "runtime": runtime_result,
                "isolated_check": {"validated": True, "sqlite_integrity": True, "bytes": total_size},
            }
        finally:
            for owner_id in reserved_owner_ids:
                try:
                    ledger.release_owner(owner_id, settings=self.settings)
                except Exception:  # noqa: BLE001 - cleanup must not hide result
                    LOGGER.warning(
                        "failed to release restore disk claim %s", backup_id
                    )
            if not committed and existing is not None and runtime_stopped and callable(runner):
                try:
                    if was_playing:
                        runner("start", station_id)
                    else:
                        runner("start_backend", station_id)
                except Exception:  # noqa: BLE001 - preserve the original failure
                    LOGGER.warning(
                        "failed to restart previous runtime after restore failure for %s",
                        station_id,
                    )
            if not committed and provisioned_helper:
                deprovision = (
                    getattr(runner, "deprovision", None)
                    if runner is not None and callable(runner)
                    else None
                )
                if callable(deprovision):
                    try:
                        deprovision(station_id)
                    except Exception:  # noqa: BLE001
                        pass
            if rollback_dir is not None and rollback_dir.exists():
                try:
                    if committed or not any(rollback_dir.iterdir()):
                        shutil.rmtree(rollback_dir, ignore_errors=True)
                    else:
                        # Keep saved previous files if rollback could not finish.
                        LOGGER.warning("restore rollback incomplete for %s", station_id)
                except OSError:
                    pass
            if extract_dir.exists():
                shutil.rmtree(extract_dir, ignore_errors=True)
            try:
                if tmp_root.exists() and not any(tmp_root.iterdir()):
                    tmp_root.rmdir()
            except OSError:
                pass

    @staticmethod
    def _move_or_copy(source: Path, destination: Path) -> None:
        destination.parent.mkdir(parents=True, exist_ok=True)
        try:
            os.replace(source, destination)
        except OSError:
            shutil.copy2(source, destination)
            try:
                source.unlink()
            except OSError:
                pass

    @staticmethod
    def _sanitize_station_meta(meta: dict, slug: str) -> dict:
        name = str(meta.get("name") or "").strip()
        if not name:
            raise ApiError(422, "restore_validation_failed", "В архиве отсутствует название станции.")
        icon = str(meta.get("icon") or DEFAULT_ICON)
        if icon not in ICON_SET:
            icon = DEFAULT_ICON
        color = str(meta.get("color") or DEFAULT_COLOR)
        if color not in COLOR_SET:
            color = DEFAULT_COLOR
        bitrate = meta.get("bitrate_override")
        if bitrate is not None:
            try:
                bitrate = int(bitrate)
            except (TypeError, ValueError):
                bitrate = None
            if bitrate not in SUPPORTED_BITRATES:
                bitrate = None
        timezone_value = meta.get("timezone_override")
        if timezone_value is not None:
            try:
                from zoneinfo import ZoneInfo

                ZoneInfo(str(timezone_value))
            except Exception:  # noqa: BLE001
                timezone_value = None
        transition = meta.get("transition_override")
        if transition not in ("after_track", "immediate"):
            transition = None
        stream_name = meta.get("stream_name")
        if stream_name is not None:
            stream_name = str(stream_name).strip() or None
            if stream_name and len(stream_name) > 100:
                stream_name = stream_name[:100]
        return {
            "slug": slug,
            "name": name[:100],
            "description": str(meta.get("description") or "")[:300],
            "genre": str(meta.get("genre") or "")[:60],
            "stream_name": stream_name,
            "icon": icon,
            "color": color,
            "visible": 1 if meta.get("visible", True) else 0,
            "bitrate_override": bitrate,
            "timezone_override": timezone_value,
            "transition_override": transition,
            "port": meta.get("port"),
            "created_at": meta.get("created_at"),
        }

    def cleanup_tmp(self) -> None:
        tmp_root = Path(self.settings.backups_dir) / TMP_PREFIX
        if not tmp_root.exists():
            return
        try:
            for entry in tmp_root.iterdir():
                try:
                    if entry.is_dir():
                        # Only our own staging directories are removed.
                        if entry.name.startswith(("backup-", "restore-")):
                            shutil.rmtree(entry, ignore_errors=True)
                    elif entry.name.startswith("backup-"):
                        entry.unlink(missing_ok=True)
                except OSError:
                    continue
            if not any(tmp_root.iterdir()):
                tmp_root.rmdir()
        except OSError:
            return
