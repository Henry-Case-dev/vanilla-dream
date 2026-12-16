"""Station control: desired vs actual state and allow-listed systemctl calls."""

from __future__ import annotations

import functools
import json
import logging
import os
import re
import secrets
import shutil
import subprocess
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

from . import db, media, playback_operations, queue_engine
from .config import UNIT_ICECAST, Settings
from .error_text import (
    DEFAULT_ENGINE_ERROR,
    sanitize_log_detail,
    sanitize_user_error,
)
from .engine_lifecycle import (
    ENGINE_LIFECYCLE_ACTIONS,
    EngineLifecycleResult,
    RemoteEngineLifecycle,
)
from .liquidsoap import LiquidsoapClient
from .models import STATE_LABELS
from .scheduler import PENDING_IMMEDIATE_SETTING
from .util import ApiError, Clock, parse_iso, remove_queue_link, to_iso

LOGGER = logging.getLogger("vdradio.station")

SYSTEMCTL = "/usr/bin/systemctl"
STARTING_GRACE_SECONDS = 30
FAILURE_WINDOW_SECONDS = 120
FAILURE_LIMIT = 3
AUTO_START_COOLDOWN = 10.0
PLAYBACK_STALL_SECONDS = 60
CURRENT_TRACK_GRACE_SECONDS = 5
ENGINE_INSTANCE_TTL_SECONDS = 5.0
# A cold-start unit becomes active before Liquidsoap creates its command
# socket. The admin API may briefly wait for that socket instead of reporting a
# false sync failure; the wait is bounded so no request is held for long.
ENGINE_SOCKET_WAIT_SECONDS = 10.0
ENGINE_SOCKET_POLL_SECONDS = 0.2
# An active but hung engine is not restarted on the first suspicious tick.
# Queue/sync correction runs first; a controlled restart needs a bounded
# persistence threshold, a cooldown and the existing failure cap.
ENGINE_RECOVERY_GRACE_SECONDS = 45.0
ENGINE_RECOVERY_COOLDOWN = 60.0
ENGINE_AUDIO_PROBE_INTERVAL = 30.0
AUDIO_SILENCE_MAX_DB = -90.0
AUDIO_PROBE_TIMEOUT = 8.0
# Reasons that describe an intentionally empty/exhausted source or a normal
# rotation/schedule gap. Restarting the engine cannot create music there.
INTENTIONAL_SILENCE_REASONS = frozenset(
    {
        "playlist_exhausted",
        "repeat_off",
        "repeat_off_exhausted",
        "source_exhausted",
        "playlist_empty",
        "library_empty",
        "no_source",
        "schedule_gap",
        "rotation_gap",
    }
)
# A re-selection of the current source may interrupt the engine only for these
# proven faults. ``starting``/``engine_starting`` and an exhausted/empty source
# are normal evolution or intentional silence.
PROVEN_FAULT_REASONS = frozenset(
    {
        "playback_stalled",
        "engine_sync_failed",
        "engine_unavailable",
        "mount_missing",
    }
)
# Last observed station status triple. Real changes bump the existing
# ``state_revision`` consumers already watch; repeated reads never do.
STATUS_SNAPSHOT_KEY = "_station_status_snapshot"
LIFECYCLE_ACTIONS = {
    "start_engine": "start",
    "stop_engine": "stop",
    "restart_engine": "restart",
}
LIFECYCLE_MESSAGES = {
    "start_engine": "Не удалось запустить движок. Проверьте службу и журнал.",
    "stop_engine": "Не удалось остановить движок. Проверьте службу и журнал.",
    "restart_engine": "Не удалось перезапустить движок. Проверьте службу и журнал.",
}


def _serialized_lifecycle(method):
    """Serialize mutating lifecycle operations across API and scheduler threads."""

    @functools.wraps(method)
    def wrapper(self, *args, **kwargs):
        with self._lifecycle_lock:
            return method(self, *args, **kwargs)

    return wrapper


def compute_state(
    *,
    desired: str,
    unit_active: bool,
    unit_state: str,
    mount_present: bool,
    has_current: bool,
    active_since: datetime | None,
    now: datetime,
    recent_failures: int,
    has_library: bool = True,
) -> str:
    if desired != "playing":
        return "off"
    if unit_state == "failed" or recent_failures >= FAILURE_LIMIT:
        return "error"
    if not unit_active:
        if unit_state in ("activating", "reloading", "deactivating"):
            return "starting"
        return "error"
    if not mount_present:
        if active_since is None:
            return "starting"
        if (now - active_since).total_seconds() <= STARTING_GRACE_SECONDS:
            return "starting"
        return "reconnecting"
    if not has_current:
        return "no_music"
    return "on_air"


def current_instance_duration(conn, state_row) -> float | None:
    """Return the duration captured when the current instance started.

    The live ``tracks`` row may already describe a replacement file. The
    playback snapshot is the fact for the running instance; the catalog value
    is only a compatibility fallback for legacy rows without a snapshot.
    """

    if state_row is None:
        return None
    snapshot = state_row["duration"] if "duration" in state_row.keys() else None
    if snapshot is not None:
        try:
            return float(snapshot)
        except (TypeError, ValueError):
            pass
    if not state_row["track_id"]:
        return None
    track = conn.execute(
        "SELECT duration FROM tracks WHERE id = ?", (state_row["track_id"],)
    ).fetchone()
    if track is not None and track["duration"]:
        try:
            return float(track["duration"])
        except (TypeError, ValueError):
            return None
    return None


def _sleep(seconds: float) -> None:
    """Indirection so tests can control cold-start waits without patching time.sleep globally."""

    time.sleep(seconds)


def _stream_url(settings: Settings) -> str:
    parts = urlsplit(settings.icecast_stats_url or "")
    if not parts.scheme or not parts.netloc:
        return ""
    mount = getattr(settings, "icecast_mount", "/radio.mp3") or "/radio.mp3"
    if not mount.startswith("/"):
        mount = "/" + mount
    return urlunsplit((parts.scheme, parts.netloc, mount, "", ""))


def _default_audio_probe(settings: Settings) -> bool | None:
    """Sample the local stream and report whether it carries real audio.

    Icecast's mount and metadata can exist during technical silence. A short
    ffmpeg volume probe distinguishes digital silence from actual signal. Any
    missing tool or probe error returns ``None`` (unknown), never "silent".
    """

    if os.name != "posix":
        # The production engine is Linux-only; local Windows runs must not try
        # to probe a non-existent local mount.
        return None
    ffmpeg = shutil.which("ffmpeg")
    url = _stream_url(settings)
    if not ffmpeg or not url:
        return None
    command = [
        ffmpeg,
        "-hide_banner",
        "-v",
        "info",
        "-t",
        "1",
        "-i",
        url,
        "-af",
        "volumedetect",
        "-f",
        "null",
        "-",
    ]
    try:
        result = subprocess.run(
            command,
            capture_output=True,
            text=True,
            timeout=AUDIO_PROBE_TIMEOUT,
            env={"PATH": "/usr/bin:/bin:/usr/local/bin", "LC_ALL": "C", "LANG": "C"},
        )
    except (OSError, subprocess.SubprocessError):
        return None
    match = re.search(
        r"max_volume:\s*(-?(?:\d+(?:\.\d+)?|inf))\s*dB",
        result.stderr or "",
    )
    if match is None:
        return None
    value = match.group(1)
    if value == "-inf":
        return False
    try:
        return float(value) > AUDIO_SILENCE_MAX_DB
    except ValueError:
        return None


class StationController:
    def __init__(
        self,
        settings: Settings,
        clock: Clock,
        engine: LiquidsoapClient | None = None,
        icecast=None,
        runner=subprocess.run,
        audio_probe=None,
        engine_lifecycle=None,
    ) -> None:
        self.settings = settings
        self.clock = clock
        self.engine = engine
        self.icecast = icecast
        self.runner = runner
        self.audio_probe = audio_probe or _default_audio_probe
        self._lifecycle_lock = threading.RLock()
        if engine_lifecycle is None and bool(
            getattr(settings, "platform_mode", False)
        ):
            engine_lifecycle = RemoteEngineLifecycle(settings)
        self.engine_lifecycle = engine_lifecycle
        self._unit_cache: dict[str, tuple[str, datetime]] = {}
        self._instance_cache: tuple[str, datetime] | None = None
        self._audio_cache: tuple[float, bool | None] | None = None

    # -- systemctl ---------------------------------------------------------
    def _systemctl(self, action: str, unit: str | None = None, sudo: bool = True):
        if action not in ("start", "stop", "restart", "is-active"):
            raise ValueError(f"systemctl action not allowed: {action}")
        unit = unit or self.settings.engine_unit
        command = []
        if sudo and self.settings.station_sudo:
            command.extend(["sudo", "-n", SYSTEMCTL, action, unit])
        else:
            command.extend([SYSTEMCTL, action, unit])
        env = {
            "PATH": "/usr/bin:/bin",
            "LC_ALL": "C",
            "LANG": "C",
        }
        try:
            result = self.runner(
                command,
                capture_output=True,
                text=True,
                timeout=20,
                env=env,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            LOGGER.warning("systemctl %s failed to run: %s", action, exc)
            return False, str(exc), -1
        output = (result.stdout or "").strip() or (result.stderr or "").strip()
        ok = result.returncode == 0
        if action == "is-active":
            ok = output in ("active", "activating", "reloading")
        return ok, output, result.returncode

    @property
    def uses_remote_lifecycle(self) -> bool:
        return bool(
            self.engine_lifecycle is not None
            and getattr(self.engine_lifecycle, "remote", False)
        )

    def _apply_engine_lifecycle(self, action: str) -> EngineLifecycleResult:
        if action not in ENGINE_LIFECYCLE_ACTIONS:
            raise ValueError(f"engine lifecycle action not allowed: {action}")
        remote_path = self.uses_remote_lifecycle
        if self.engine_lifecycle is not None:
            try:
                raw = self.engine_lifecycle(action)
            except Exception as exc:  # noqa: BLE001 - convert to safe result
                detail = "" if remote_path else str(exc)
                LOGGER.warning(
                    "engine lifecycle transport failed action=%s error=%s",
                    action,
                    type(exc).__name__,
                )
                raw = EngineLifecycleResult(
                    ok=False,
                    action=action,
                    detail=detail,
                    code="engine_lifecycle_failed",
                    remote=remote_path,
                )
            if isinstance(raw, EngineLifecycleResult):
                result = raw
            elif isinstance(raw, dict):
                result = EngineLifecycleResult(
                    ok=bool(raw.get("ok")),
                    action=action,
                    detail=str(raw.get("detail") or ""),
                    code=str(raw.get("code") or ""),
                    error_id=str(raw.get("error_id") or ""),
                    correlation_id=str(raw.get("correlation_id") or ""),
                    remote=bool(raw.get("remote", remote_path)),
                )
            else:
                result = EngineLifecycleResult(
                    ok=bool(raw), action=action, remote=remote_path
                )
        else:
            verb = LIFECYCLE_ACTIONS[action]
            ok, output, _code = self._systemctl(verb)
            result = EngineLifecycleResult(
                ok=ok,
                action=action,
                detail=output or "",
                code="ok" if ok else "engine_lifecycle_failed",
            )
        if not result.ok:
            error_id = result.error_id or ("err_" + secrets.token_hex(4))
            correlation_id = result.correlation_id or (
                "req_" + secrets.token_hex(8)
            )
            if not result.error_id or not result.correlation_id:
                result = EngineLifecycleResult(
                    ok=False,
                    action=action,
                    detail=result.detail,
                    code=result.code or "engine_lifecycle_failed",
                    error_id=error_id,
                    correlation_id=correlation_id,
                    remote=bool(result.remote or remote_path),
                )
        return result

    def _record_lifecycle_failure(
        self,
        conn,
        now: datetime,
        result: EngineLifecycleResult,
        operation_id: str | None = None,
    ) -> int:
        message = LIFECYCLE_MESSAGES.get(
            result.action, "Не удалось выполнить действие с движком"
        )
        # Raw systemctl stdout/stderr and exception strings stay in the
        # protected service log; the persisted/API message is always the safe
        # short Russian reason plus the diagnostic ids below.
        if result.detail:
            LOGGER.warning(
                "engine lifecycle failure action=%s code=%s detail=%s",
                result.action,
                result.code or "engine_lifecycle_failed",
                sanitize_log_detail(result.detail),
            )
        failures = self._failures(conn, now) + [to_iso(now) or ""]
        db.set_json_setting(conn, "_engine_failures", failures)
        db.set_setting(conn, "engine_last_error", message[:500])
        db.set_setting(
            conn,
            "_engine_last_error_id",
            (result.error_id or "")[:80],
        )
        db.set_setting(
            conn,
            "_engine_last_error_correlation_id",
            (result.correlation_id or "")[:80],
        )
        owner = operation_id or playback_operations.active_operation_id(conn)
        if owner:
            db.set_setting(conn, "_engine_last_error_operation_id", owner)
        else:
            db.delete_setting(conn, "_engine_last_error_operation_id")
        return len(failures)

    @staticmethod
    def _lifecycle_extra(
        result: EngineLifecycleResult, attempts: int | None = None
    ) -> dict:
        extra: dict = {}
        if result.error_id:
            extra["error_id"] = result.error_id
        if result.correlation_id:
            extra["correlation_id"] = result.correlation_id
        if attempts is not None:
            extra["attempts"] = attempts
        return extra

    def _log_lifecycle_failure(
        self,
        conn,
        now: datetime,
        result: EngineLifecycleResult,
        message: str,
        *,
        extra: dict | None = None,
    ) -> None:
        detail: dict = dict(extra or {})
        detail.update(
            {
                "code": result.code or "engine_lifecycle_failed",
                "error_id": result.error_id or None,
                "correlation_id": result.correlation_id or None,
            }
        )
        db.log_event(
            conn,
            "error",
            "station",
            message,
            detail,
            at=to_iso(now),
        )

    def invalidate_unit_cache(self, unit: str | None = None) -> None:
        if unit is None:
            self._unit_cache.clear()
        else:
            self._unit_cache.pop(unit, None)
        if unit is None or unit == self.settings.engine_unit:
            self.invalidate_engine_instance()

    def invalidate_engine_instance(self) -> None:
        self._instance_cache = None

    def _unit_state(self, unit: str, sudo: bool, now: datetime | None = None) -> str:
        now = now or self.clock.now()
        ttl = float(self.settings.unit_state_ttl or 0)
        cached = self._unit_cache.get(unit)
        if cached is not None and ttl > 0:
            age = (now - cached[1]).total_seconds()
            if 0 <= age < ttl:
                return cached[0]
        _ok, output, code = self._systemctl("is-active", unit, sudo=sudo)
        if code == -1:
            state = "unknown"
        else:
            state = output.splitlines()[0].strip() if output else "unknown"
        self._unit_cache[unit] = (state, now)
        return state

    def unit_info(self, now: datetime | None = None) -> tuple[bool, str]:
        state = self._unit_state(self.settings.engine_unit, sudo=True, now=now)
        return state in ("active", "activating", "reloading"), state

    def command_socket(self) -> Path:
        return Path(self.settings.engine_socket)

    def engine_socket_pending(self, conn, now: datetime | None = None) -> bool:
        """True when a playing, active unit has not created its socket yet."""

        if self.desired(conn) != "playing":
            return False
        if self.command_socket().exists():
            return False
        unit_active, _ = self.unit_info(now or self.clock.now())
        return unit_active

    def wait_for_engine_socket(
        self,
        conn,
        now: datetime | None = None,
        *,
        timeout: float = ENGINE_SOCKET_WAIT_SECONDS,
        interval: float = ENGINE_SOCKET_POLL_SECONDS,
    ) -> bool:
        """Poll briefly for a starting engine's command socket.

        Returns ``True`` only once the socket exists. It never waits when the
        station is not meant to play or the unit is not active: those are real
        faults, not a cold-start window.
        """

        path = self.command_socket()
        if path.exists():
            return True
        if not self.engine_socket_pending(conn, now):
            return False
        timeout = max(0.0, float(timeout))
        interval = max(0.01, float(interval))
        deadline = time.monotonic() + timeout
        # Poll count is a hard bound even when a test replaces sleep with a
        # no-op: the total requested sleep never exceeds ``timeout``.
        polls = max(1, int(timeout / interval))
        for _ in range(polls):
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            _sleep(min(interval, remaining))
            if path.exists():
                return True
        return path.exists()

    def unit_state_of(self, unit: str, now: datetime | None = None) -> str:
        return self._unit_state(unit, sudo=False, now=now)

    def unit_last_start(self, unit: str) -> str | None:
        try:
            result = self.runner(
                [SYSTEMCTL, "show", "-p", "ActiveEnterTimestamp", unit],
                capture_output=True,
                text=True,
                timeout=10,
                env={"PATH": "/usr/bin:/bin", "LC_ALL": "C", "LANG": "C"},
            )
        except (OSError, subprocess.SubprocessError):
            return None
        output = (result.stdout or "").strip()
        if not output:
            return None
        if "=" in output:
            output = output.split("=", 1)[1].strip()
        return output or None

    def engine_instance(self) -> str:
        now = self.clock.now()
        cached = self._instance_cache
        if (
            cached is not None
            and 0
            <= (now - cached[1]).total_seconds()
            < ENGINE_INSTANCE_TTL_SECONDS
        ):
            return cached[0]
        timestamp = self.unit_last_start(self.settings.engine_unit) or ""
        try:
            inode = str(self.settings.engine_socket.stat().st_ino)
        except OSError:
            inode = ""
        instance = f"{timestamp}|{inode}" if timestamp or inode else ""
        self._instance_cache = (instance, now)
        return instance

    def reconcile_engine_instance(
        self,
        conn,
        now: datetime | None = None,
        sync_state: dict | None = None,
    ) -> bool:
        """Detect a new Liquidsoap instance and reset the stale runtime state.

        A backend-only restart keeps the same instance and therefore keeps the
        prepared positions. An actual engine restart invalidates the prepared
        positions and the current playback row so the scheduler can resync once.
        """

        now = now or self.clock.now()
        instance = self.engine_instance()
        stored = db.get_setting(conn, "_engine_instance")
        if instance == stored:
            return False
        if not instance and stored:
            # The engine identity is temporarily unavailable (unit down or
            # systemctl failure). Waiting avoids resetting the queue every tick;
            # the next visible identity is compared with the stored one.
            return False

        conn.execute(
            "UPDATE queue_positions SET state = 'pending' WHERE state = 'prepared'"
        )
        playback = conn.execute(
            "SELECT position_id FROM playback_state WHERE singleton = 1"
        ).fetchone()
        if playback is not None:
            if playback["position_id"]:
                if conn.execute(
                    "UPDATE history SET ended_at = ? "
                    "WHERE position_id = ? AND ended_at IS NULL",
                    (to_iso(now), playback["position_id"]),
                ).rowcount:
                    queue_engine.bump_history_revision(conn)
                if conn.execute(
                    "DELETE FROM queue_positions WHERE id = ?",
                    (playback["position_id"],),
                ).rowcount:
                    queue_engine.bump_queue_revision(conn)
            conn.execute("DELETE FROM playback_state WHERE singleton = 1")
        db.delete_setting(conn, "_engine_sync_error")
        if sync_state is not None:
            sync_state.clear()
        db.set_setting(conn, "_engine_instance", instance)
        db.log_event(
            conn,
            "info",
            "station",
            "Обнаружен перезапуск движка: очередь будет восстановлена",
            {"instance": instance},
            at=to_iso(now),
        )
        conn.commit()
        return True

    # -- desired state -----------------------------------------------------
    def _set_desired(self, conn, value: str) -> None:
        previous = self.desired(conn)
        db.set_setting(conn, "desired_state", value)
        if previous != value:
            queue_engine.bump_state_revision(conn)

    def desired(self, conn) -> str:
        return db.get_setting(conn, "desired_state", "stopped") or "stopped"

    def _failures(self, conn, now: datetime) -> list[str]:
        try:
            values = json.loads(db.get_setting(conn, "_engine_failures") or "[]")
        except (TypeError, ValueError):
            values = []
        recent = []
        for value in values:
            moment = parse_iso(value)
            if moment and (now - moment).total_seconds() <= FAILURE_WINDOW_SECONDS:
                recent.append(value)
        return recent

    def _record_failure(self, conn, now: datetime, message: str) -> int:
        failures = self._failures(conn, now) + [to_iso(now) or ""]
        db.set_json_setting(conn, "_engine_failures", failures)
        safe = sanitize_user_error(message, fallback=DEFAULT_ENGINE_ERROR)
        db.set_setting(conn, "engine_last_error", (safe or DEFAULT_ENGINE_ERROR)[:500])
        return len(failures)

    def _clear_failures(self, conn) -> None:
        db.delete_setting(conn, "_engine_failures")
        db.set_setting(conn, "engine_last_error", "")
        db.delete_setting(conn, "_engine_last_error_id")
        db.delete_setting(conn, "_engine_last_error_correlation_id")

    def _clear_recovery_state(self, conn) -> None:
        db.delete_setting(conn, "_engine_suspect_since")
        db.delete_setting(conn, "_engine_recovery_blocked")
        db.delete_setting(conn, "_engine_recovery_attempts")
        db.delete_setting(conn, "_engine_audio_state")
        db.delete_setting(conn, "_engine_audio_checked_at")
        self._audio_cache = None

    def _audio_reality(self, now: datetime, *, force: bool = False) -> bool | None:
        """Return a cached real-audio verdict for the current local stream."""

        if not force and self._audio_cache is not None:
            age = now.timestamp() - self._audio_cache[0]
            if 0 <= age < ENGINE_AUDIO_PROBE_INTERVAL:
                return self._audio_cache[1]
        try:
            verdict = self.audio_probe(self.settings)
        except TypeError:
            try:
                verdict = self.audio_probe()
            except Exception:  # noqa: BLE001 - probe failure is unknown, not silent
                verdict = None
        except Exception:  # noqa: BLE001 - probe failure is unknown, not silent
            verdict = None
        if verdict not in (True, False):
            verdict = None
        self._audio_cache = (now.timestamp(), verdict)
        return verdict

    def active_since(self, conn, now: datetime, unit_active: bool) -> datetime | None:
        stored = parse_iso(db.get_setting(conn, "_engine_active_since"))
        if unit_active:
            if stored is None:
                db.set_setting(conn, "_engine_active_since", to_iso(now) or "")
                return now
            return stored
        if stored is not None:
            db.delete_setting(conn, "_engine_active_since")
        return None

    # -- status ------------------------------------------------------------
    def status(
        self,
        conn,
        now: datetime,
        stats: dict | None = None,
        *,
        raw: bool = False,
    ) -> dict:
        stats = stats if stats is not None else (
            self.icecast.stats() if self.icecast is not None else {"available": False, "mount_present": False}
        )
        unit_active, unit_state = self.unit_info(now)
        active_since = self.active_since(conn, now, unit_active)
        desired = self.desired(conn)
        state_row = conn.execute("SELECT * FROM playback_state WHERE singleton = 1").fetchone()
        reported_current = bool(state_row and state_row["track_id"])
        current_started = parse_iso(state_row["started_at"]) if state_row is not None else None
        current_duration = current_instance_duration(conn, state_row)
        current_stale = False
        if (
            reported_current
            and current_started is not None
            and current_duration is not None
            and (now - current_started).total_seconds()
            > current_duration + CURRENT_TRACK_GRACE_SECONDS
        ):
            current_stale = True
        has_current = reported_current and not current_stale
        library_count = db.library_totals(conn)["count"]
        has_library = library_count > 0
        failures = len(self._failures(conn, now))
        mount_present = bool(stats.get("mount_present"))
        state = compute_state(
            desired=desired,
            unit_active=unit_active,
            unit_state=unit_state,
            mount_present=mount_present,
            has_current=has_current,
            active_since=active_since,
            now=now,
            recent_failures=failures,
            has_library=has_library,
        )
        if (
            desired == "playing"
            and state == "starting"
            and failures > 0
            and db.get_setting(conn, "engine_last_error")
        ):
            # A lifecycle failure is a real fault, never an endless "starting".
            state = "error"
        future_count = len(queue_engine.future_positions(conn))
        diagnostic = queue_engine.source_diagnostic(conn, now)
        source = diagnostic.get("source")
        source_tracks = (
            bool(queue_engine.playlist_track_ids(conn, source.playlist_id))
            if source is not None and source.playlist_id
            else False
        )
        reason = None
        if desired != "playing":
            reason = "stopped_by_owner"
        elif state == "on_air":
            reason = "playing"
        elif state == "starting":
            reason = "engine_starting"
        elif state == "reconnecting":
            reason = "mount_missing"
        elif state == "error":
            reason = "engine_unavailable"
        elif state == "no_music":
            if not has_library:
                reason = "library_empty"
            elif future_count > 0:
                reason = "engine_starting"
            else:
                reason = diagnostic.get("reason") or "no_source"

        startup = current_started
        if startup is None:
            last_row = conn.execute(
                "SELECT started_at FROM history WHERE started_at IS NOT NULL "
                "ORDER BY started_at DESC, id DESC LIMIT 1"
            ).fetchone()
            startup = parse_iso(last_row["started_at"]) if last_row else None
        stall_reference = startup or active_since
        elapsed = (now - stall_reference).total_seconds() if stall_reference is not None else None
        duration = current_duration
        stalled = False
        if desired == "playing" and mount_present and source_tracks and future_count > 0:
            if not has_current and elapsed is not None and elapsed > PLAYBACK_STALL_SECONDS:
                stalled = True
            elif (
                has_current
                and duration is not None
                and startup is not None
                and (now - startup).total_seconds() > duration + PLAYBACK_STALL_SECONDS
            ):
                stalled = True
        if stalled:
            state = "error"
            reason = "playback_stalled"
        elif (
            desired == "playing"
            and state != "off"
            and db.get_setting(conn, "_engine_sync_error")
        ):
            state = "error"
            reason = "engine_sync_failed"
        start_at = parse_iso(db.get_setting(conn, "_engine_start_at"))
        start_synced = db.get_setting(conn, "_engine_start_synced") == "1"
        grace = float(self.settings.engine_start_grace or 0)
        in_start_grace = bool(
            desired == "playing"
            and start_at is not None
            and not start_synced
            and 0 <= (now - start_at).total_seconds() < grace
        )
        if in_start_grace and (
            (state == "error" and reason == "engine_sync_failed")
            or (state == "no_music" and reason == "engine_starting")
        ):
            # A normal engine start can briefly fail to sync while the unit is
            # still coming up. Do not flash an error during the start window.
            state = "starting"
            reason = "engine_starting"
        recovery_pending = bool(db.get_setting(conn, "_engine_suspect_since"))
        recovery_blocked = db.get_setting(conn, "_engine_recovery_blocked") == "1"
        socket_pending = self.engine_socket_pending(conn, now)
        try:
            applied_revision = int(db.get_setting(conn, "applied_revision", "0") or 0)
        except (TypeError, ValueError):
            applied_revision = 0
        pending = queue_engine.pending_source(conn)
        status_observation = {"desired": desired, "state": state, "reason": reason}
        # STATE-01: publish a real status change on the existing revision
        # channel (SSE and the admin control already compare
        # ``state_revision``). An unchanged status never bumps, so repeated
        # reads and ticks cannot inflate the revision.
        status_changed = self.note_status_transition(conn, status_observation)
        operation_before = playback_operations.active_operation(conn)
        reconciled = playback_operations.reconcile_operation(
            conn,
            now,
            status=status_observation,
            has_current=has_current,
            effective_playlist_id=source.playlist_id if source is not None else None,
            pending_source=pending,
            applied_revision=applied_revision,
            engine_socket_pending=socket_pending,
            in_start_grace=in_start_grace,
            recovery_pending=recovery_pending,
            recovery_blocked=recovery_blocked,
            failures=failures,
            failure_limit=FAILURE_LIMIT,
            library_count=library_count,
            source_has_tracks=source_tracks,
            # Status/desired transitions already bump the revision; phase
            # changes from a read are only published explicitly below when a
            # terminal result is reached without a status transition.
            bump_revision=False,
        )
        # Any real phase change is a published operation fact, including
        # non-terminal transitions (preparing_queue -> recovering). Status
        # transitions already bump the same revision; avoid double-bumping in
        # that single snapshot but never lose a phase-only change.
        if (
            operation_before is not None
            and reconciled is not None
            and reconciled.get("phase") != operation_before.get("phase")
            and not status_changed
        ):
            playback_operations.bump_state_revision(conn)
        active_after = playback_operations.active_operation(conn)
        presented_state = state
        presented_reason = reason
        if not raw:
            presented_state, presented_reason = playback_operations.present_status(
                state,
                reason,
                desired=desired,
                active_operation=active_after,
            )
        operation_view = playback_operations.operation_view(conn)
        sync_info = playback_operations.sync_snapshot(
            conn,
            now,
            phase=operation_view.get("phase"),
            socket_pending=socket_pending,
            in_grace=in_start_grace,
        )
        conn.commit()
        state_payload = queue_engine.station_state(
            conn,
            self.settings,
            now,
            status={
                **status_observation,
                "state": presented_state,
                "reason": presented_reason,
                "sync": sync_info,
            },
            engine_instance=self.engine_instance(),
        )
        return {
            "state": presented_state,
            "status": presented_state,
            "label": STATE_LABELS.get(presented_state, presented_state),
            "reason": presented_reason,
            "desired": desired,
            "unit": self.settings.engine_unit,
            "api_unit": self.settings.api_unit,
            "icecast_mount": self.settings.icecast_mount,
            "unit_active": unit_active,
            "unit_state": unit_state,
            "mount_present": mount_present,
            "stats_available": bool(stats.get("available")),
            "listeners": stats.get("listeners"),
            "bitrate": stats.get("bitrate"),
            "has_current": has_current,
            "current_duration": current_duration,
            "source_has_tracks": source_tracks,
            "future_count": future_count,
            "audio_reality": db.get_setting(conn, "_engine_audio_state") or None,
            "recovery_pending": bool(db.get_setting(conn, "_engine_suspect_since")),
            "recovery_blocked": db.get_setting(conn, "_engine_recovery_blocked") == "1",
            "since": to_iso(active_since),
            "last_start": db.get_setting(conn, "engine_last_start") or None,
            "last_error": sanitize_user_error(
                db.get_setting(conn, "engine_last_error"),
                fallback=DEFAULT_ENGINE_ERROR,
            ),
            "last_error_id": db.get_setting(conn, "_engine_last_error_id") or None,
            "last_error_correlation_id": (
                db.get_setting(conn, "_engine_last_error_correlation_id") or None
            ),
            "engine_synced": start_synced,
            "sync": sync_info,
            **state_payload,
        }

    # -- commands ----------------------------------------------------------
    def note_status_transition(self, conn, status: dict) -> bool:
        """Publish a real status change on the existing revision channel.

        Consumers (the SSE hub and the admin control) already compare
        ``state_revision``; ``starting`` → ``reconnecting`` → ``error`` used to
        change nothing there, so a playlist page waited for its 15 s fallback
        poll. The observed ``(desired, state, reason)`` triple is persisted:
        only a real change bumps the revision, so repeated reads and ticks with
        an unchanged status never inflate it. A changed ``desired`` is already
        bumped by ``_set_desired``, so it is recorded without a second bump.
        """

        current = {
            "desired": str(status.get("desired") or ""),
            "state": str(status.get("state") or ""),
            "reason": str(status.get("reason") or ""),
        }
        previous = None
        raw = db.get_setting(conn, STATUS_SNAPSHOT_KEY)
        if raw:
            try:
                value = json.loads(raw)
            except (TypeError, ValueError):
                value = None
            if isinstance(value, dict):
                previous = {
                    "desired": str(value.get("desired") or ""),
                    "state": str(value.get("state") or ""),
                    "reason": str(value.get("reason") or ""),
                }
        if previous == current:
            return False
        db.set_json_setting(conn, STATUS_SNAPSHOT_KEY, current)
        if previous is not None and previous["desired"] == current["desired"]:
            queue_engine.bump_state_revision(conn)
            self._rearm_immediate_transition(conn, queue_engine.state_revision(conn))
            return True
        return False

    def _rearm_immediate_transition(self, conn, revision: int) -> None:
        """Keep an armed schedule transition valid across a status change.

        The scheduler arms a pending immediate transition against the exact
        ``state_revision`` it observed. A station status transition is not a
        superseding program change, so the armed payload is moved to the new
        revision instead of being cancelled as stale.
        """

        raw = db.get_setting(conn, PENDING_IMMEDIATE_SETTING)
        if not raw:
            return
        try:
            payload = json.loads(raw)
        except (TypeError, ValueError):
            return
        if not isinstance(payload, dict):
            return
        try:
            armed = int(payload.get("state_revision"))
        except (TypeError, ValueError):
            return
        if armed == revision:
            return
        payload["state_revision"] = revision
        db.set_json_setting(conn, PENDING_IMMEDIATE_SETTING, payload)

    def _mark_engine_start(self, conn, now: datetime) -> None:
        db.set_setting(conn, "_engine_start_at", to_iso(now) or "")
        db.set_setting(conn, "_engine_start_synced", "0")
        conn.commit()

    def _clear_engine_start(self, conn) -> None:
        db.delete_setting(conn, "_engine_start_at")
        db.delete_setting(conn, "_engine_start_synced")
        conn.commit()

    def _wait_for_remote_engine_socket(self, conn, now: datetime) -> bool:
        if not self.uses_remote_lifecycle:
            return False
        try:
            return self.wait_for_engine_socket(conn, now)
        except Exception:  # noqa: BLE001 - readiness wait is bounded/best effort
            LOGGER.warning("engine socket readiness wait failed", exc_info=False)
            return False

    @_serialized_lifecycle
    def _start_unit(
        self,
        conn,
        now: datetime,
        raise_on_error: bool,
        operation_id: str | None = None,
    ) -> bool:
        self._mark_engine_start(conn, now)
        result = self._apply_engine_lifecycle("start_engine")
        self.invalidate_unit_cache(self.settings.engine_unit)
        if result.ok:
            db.set_setting(conn, "engine_last_start", to_iso(now) or "")
            self._clear_failures(conn)
            db.log_event(conn, "info", "station", "Эфир запущен", None)
            conn.commit()
            return True
        count = self._record_lifecycle_failure(
            conn, now, result, operation_id=operation_id
        )
        self._log_lifecycle_failure(
            conn,
            now,
            result,
            "Не удалось запустить движок",
            extra={"attempts": count},
        )
        conn.commit()
        if raise_on_error:
            raise ApiError(
                502,
                "engine_start_failed",
                "Не удалось запустить движок. Проверьте службу и журнал.",
                extra=self._lifecycle_extra(result, attempts=count),
            )
        return False

    @staticmethod
    def _snapshot_start_intent(conn) -> dict:
        keys = (
            "desired_state",
            "_stopping",
            "_platform_bitrate_restart_required",
            "_engine_start_at",
            "_engine_start_synced",
            "_engine_suspect_since",
            "_engine_recovery_blocked",
            "_engine_recovery_attempts",
            "_engine_audio_state",
            "_engine_audio_checked_at",
        )
        placeholders = ",".join("?" for _ in keys)
        rows = conn.execute(
            f"SELECT key, value FROM settings WHERE key IN ({placeholders})",
            keys,
        ).fetchall()
        snapshot = {key: None for key in keys}
        for row in rows:
            snapshot[str(row["key"])] = row["value"]
        return snapshot

    def _restore_start_intent(self, conn, previous: dict) -> None:
        previous_desired = str(previous.get("desired_state") or "stopped")
        if self.desired(conn) != previous_desired:
            self._set_desired(conn, previous_desired)
        for key, value in previous.items():
            if key == "desired_state":
                continue
            if value is None:
                db.delete_setting(conn, key)
            else:
                db.set_setting(conn, key, value)
        conn.commit()

    def _attach_application(
        self,
        conn,
        status: dict,
        application: str,
        *,
        acknowledged: bool,
    ) -> dict:
        sync_result = {
            "acknowledged": bool(acknowledged),
            "application": application,
        }
        status["engine_sync"] = dict(sync_result)
        status["engine_synced"] = bool(sync_result["acknowledged"])
        status["application"] = application
        try:
            status["applied_revision"] = int(
                db.get_setting(conn, "applied_revision", "0") or 0
            )
        except (TypeError, ValueError):
            status["applied_revision"] = 0
        return status

    def _replay_application(self, conn, status: dict, operation) -> dict:
        phase = str(operation["phase"]) if operation is not None else ""
        if self.engine is None:
            application, acknowledged = "unavailable", False
        elif phase == "failed":
            application, acknowledged = "error", False
        elif phase == "confirmed":
            application, acknowledged = "applied", True
        else:
            application, acknowledged = "pending", False
        return self._attach_application(
            conn, status, application, acknowledged=acknowledged
        )

    @_serialized_lifecycle
    def start(
        self,
        conn,
        now: datetime | None = None,
        *,
        operation_id: str | None = None,
        idempotency_key: str | None = None,
        operation_kind: str = "start",
        playlist_id: str | None = None,
        playlist_mode: str | None = None,
        started_from_stopped: bool | None = None,
    ) -> dict:
        now = now or self.clock.now()
        existing = playback_operations.find_operation(
            conn, operation_id=operation_id, idempotency_key=idempotency_key
        )
        if existing is not None:
            # Idempotent replay (lost response/retry): never repeat the
            # lifecycle side effect; let the snapshot resolve the phase and
            # still return the complete application/sync contract.
            status = self.status(conn, now)
            return self._replay_application(conn, status, existing)
        was_stopped = self.desired(conn) != "playing"
        op_row, _created = playback_operations.create_operation(
            conn,
            now,
            operation_kind,
            desired="playing",
            playlist_id=playlist_id,
            playlist_mode=playlist_mode,
            started_from_stopped=(
                was_stopped
                if started_from_stopped is None
                else started_from_stopped
            ),
            operation_id=operation_id,
            idempotency_key=idempotency_key,
            accepted_revision=queue_engine.state_revision(conn),
            station_id=getattr(self.settings, "station_id", "") or None,
            supersede=True,
        )
        op_id = str(op_row["operation_id"])
        playback_operations.update_operation(conn, op_id, now, phase="executing")
        conn.commit()
        previous_intent = self._snapshot_start_intent(conn)
        bitrate_restart = (
            self.desired(conn) == "playing"
            and db.get_setting(conn, "_platform_bitrate_restart_required") == "1"
        )
        try:
            db.delete_setting(conn, "_stopping")
            was_playing = self.desired(conn) == "playing" and self.unit_info(now)[0]
            self._set_desired(conn, "playing")
            self._clear_recovery_state(conn)
            conn.commit()
            if bitrate_restart:
                # An already-playing station with a pending bitrate change needs
                # an engine restart (not a start that leaves the old encoder
                # config). Keep the flag until the restart actually succeeds so
                # a failure can be retried and never claims the change applied.
                self._reset_prepared(conn)
                self._forget_current(conn, now)
                self._mark_engine_start(conn, now)
                queue_engine.ensure_queue(conn, self.settings, now)
                playback_operations.update_operation(
                    conn,
                    op_id,
                    now,
                    phase="preparing_queue",
                    required_applied_revision=queue_engine.state_revision(conn),
                )
                result = self._apply_engine_lifecycle("restart_engine")
                self.invalidate_unit_cache(self.settings.engine_unit)
                if not result.ok:
                    count = self._record_lifecycle_failure(
                        conn, now, result, operation_id=op_id
                    )
                    self._log_lifecycle_failure(
                        conn,
                        now,
                        result,
                        "Не удалось перезапустить движок",
                        extra={"attempts": count},
                    )
                    conn.commit()
                    raise ApiError(
                        502,
                        "engine_restart_failed",
                        "Не удалось перезапустить движок. Проверьте службу и журнал.",
                        extra=self._lifecycle_extra(result, attempts=count),
                    )
                db.set_setting(conn, "engine_last_start", to_iso(now) or "")
                db.delete_setting(conn, "_platform_bitrate_restart_required")
                self._clear_failures(conn)
                playback_operations.clear_errors_for_operation(conn, op_id)
                db.log_event(
                    conn,
                    "info",
                    "station",
                    "Движок перезапущен после смены настроек",
                    None,
                )
                conn.commit()
            else:
                if not was_playing:
                    self._forget_current(conn, now)
                    self._reset_prepared(conn)
                db.delete_setting(conn, "_platform_bitrate_restart_required")
                queue_engine.ensure_queue(conn, self.settings, now)
                playback_operations.update_operation(
                    conn,
                    op_id,
                    now,
                    phase="preparing_queue",
                    required_applied_revision=queue_engine.state_revision(conn),
                )
                if db.library_totals(conn)["count"] == 0:
                    db.log_event(
                        conn,
                        "warning",
                        "station",
                        "Эфир включён без музыки: техническая тишина",
                        None,
                    )
                self._start_unit(conn, now, raise_on_error=True, operation_id=op_id)
        except BaseException as exc:
            if isinstance(exc, ApiError):
                extra = exc.extra or {}
                playback_operations.fail_operation(
                    conn,
                    op_id,
                    now,
                    code=exc.code,
                    message=exc.message,
                    retryable=True,
                    error_id=extra.get("error_id"),
                    correlation_id=extra.get("correlation_id"),
                )
            else:
                playback_operations.fail_operation(
                    conn,
                    op_id,
                    now,
                    code="engine_start_failed",
                    message=LIFECYCLE_MESSAGES["start_engine"],
                    retryable=True,
                )
            # A failed engine start must not leave a stale desired=playing /
            # cleared _stopping intent behind; restore the previous intent
            # while keeping the recorded failure diagnostics.
            self._restore_start_intent(conn, previous_intent)
            conn.commit()
            raise
        self._wait_for_remote_engine_socket(conn, now)
        acknowledged = False
        if self.engine is not None:
            acknowledged = bool(
                queue_engine.sync_engine(conn, self.settings, self.engine)
            )
        status = self.status(conn, now)
        op_after = playback_operations.serialize(
            playback_operations.get_operation(conn, op_id)
        )
        phase = op_after["phase"] if op_after else None
        if self.engine is None:
            application = "unavailable"
        elif acknowledged:
            application = "applied"
        elif phase == "failed":
            application = "error"
        else:
            # Cold-start socket/grace/ack wait is preparation, never a final
            # error in the mutation response.
            application = "pending"
        # The caller asked for a real start; expose the actual ACK outcome at
        # both top level and engine_sync so it never has to infer a confirmed
        # application from a bare 200.
        return self._attach_application(
            conn, status, application, acknowledged=acknowledged
        )

    @_serialized_lifecycle
    def stop(
        self,
        conn,
        now: datetime | None = None,
        *,
        operation_id: str | None = None,
        idempotency_key: str | None = None,
    ) -> dict:
        now = now or self.clock.now()
        existing = playback_operations.find_operation(
            conn, operation_id=operation_id, idempotency_key=idempotency_key
        )
        if existing is not None:
            status = self.status(conn, now)
            return self._replay_application(conn, status, existing)
        op_row, _created = playback_operations.create_operation(
            conn,
            now,
            "stop",
            desired="stopped",
            operation_id=operation_id,
            idempotency_key=idempotency_key,
            accepted_revision=queue_engine.state_revision(conn),
            station_id=getattr(self.settings, "station_id", "") or None,
            supersede=True,
        )
        op_id = str(op_row["operation_id"])
        playback_operations.update_operation(conn, op_id, now, phase="executing")
        db.set_setting(conn, "_stopping", "1")
        conn.commit()
        result = self._apply_engine_lifecycle("stop_engine")
        self.invalidate_unit_cache(self.settings.engine_unit)
        if not result.ok:
            db.delete_setting(conn, "_stopping")
            count = self._record_lifecycle_failure(
                conn, now, result, operation_id=op_id
            )
            playback_operations.fail_operation(
                conn,
                op_id,
                now,
                code="engine_stop_failed",
                message=LIFECYCLE_MESSAGES["stop_engine"],
                retryable=True,
                error_id=result.error_id,
                correlation_id=result.correlation_id,
            )
            self._log_lifecycle_failure(
                conn,
                now,
                result,
                "Не удалось остановить движок",
                extra={"attempts": count},
            )
            conn.commit()
            raise ApiError(
                502,
                "engine_stop_failed",
                "Не удалось остановить движок. Проверьте службу и журнал.",
                extra=self._lifecycle_extra(result, attempts=count),
            )
        self._mark_stopped_local(
            conn, now, message="Эфир остановлен владельцем", operation_id=op_id
        )
        status = self.status(conn, now)
        op_after = playback_operations.serialize(
            playback_operations.get_operation(conn, op_id)
        )
        phase = op_after["phase"] if op_after else None
        stopped_confirmed = bool(
            (status.get("desired") == "stopped" and status.get("state") == "off")
            or phase == "confirmed"
        )
        if stopped_confirmed:
            application, acknowledged = "applied", True
        elif phase == "failed":
            application, acknowledged = "error", False
        elif self.engine is None:
            application, acknowledged = "unavailable", False
        else:
            application, acknowledged = "pending", False
        return self._attach_application(
            conn, status, application, acknowledged=acknowledged
        )

    def _mark_stopped_local(
        self,
        conn,
        now: datetime,
        *,
        message: str,
        operation_id: str | None = None,
    ) -> None:
        """Converge local persisted state to stopped and purge deferred tracks."""

        db.set_setting(conn, "_stopping", "1")
        self._set_desired(conn, "stopped")
        playback_operations.clear_errors_for_operation(conn, operation_id)
        db.delete_setting(conn, "_engine_active_since")
        self._clear_engine_start(conn)
        self._clear_recovery_state(conn)
        queue_engine.discard_current_playback(conn, self.settings, now)
        media.delete_pending_after_change(conn, self.settings, now)
        db.log_event(conn, "info", "station", message, None)
        conn.commit()

    @_serialized_lifecycle
    def finalize_platform_stop(self, conn, now: datetime | None = None) -> dict:
        """Apply the stopped state locally after the platform worker stopped
        the engine; the station backend management stays available."""

        now = now or self.clock.now()
        self._mark_stopped_local(
            conn, now, message="Эфир остановлен платформой"
        )
        return self.status(conn, now)

    @_serialized_lifecycle
    def reconcile_stopped(self, conn, now: datetime | None = None) -> dict:
        """Reconcile the station DB after the platform stopped the engine.

        Compatibility wrapper used by the internal stop callback and gateway
        reconciliation: marks desired stopped, closes the current history
        entry, releases playback/queue rows and purges deferred deletions now
        that no engine can reference them.
        """

        now = now or self.clock.now()
        self._mark_stopped_local(
            conn, now, message="Эфир остановлен платформой: состояние станции согласовано"
        )
        return self.status(conn, now)

    def _forget_current(self, conn, now: datetime) -> None:
        state = conn.execute(
            "SELECT position_id FROM playback_state WHERE singleton = 1"
        ).fetchone()
        if state is not None and state["position_id"]:
            conn.execute(
                "UPDATE history SET ended_at = ? WHERE position_id = ? AND ended_at IS NULL",
                (to_iso(now), state["position_id"]),
            )
            conn.execute(
                "DELETE FROM queue_positions WHERE id = ?", (state["position_id"],)
            )
            remove_queue_link(self.settings, str(state["position_id"]))
        conn.execute("DELETE FROM playback_state WHERE singleton = 1")
        conn.commit()

    def _reset_prepared(self, conn) -> None:
        conn.execute(
            "UPDATE queue_positions SET state = 'pending' WHERE state = 'prepared'"
        )
        conn.commit()

    @_serialized_lifecycle
    def restart(
        self,
        conn,
        now: datetime | None = None,
        *,
        operation_id: str | None = None,
        idempotency_key: str | None = None,
    ) -> dict:
        now = now or self.clock.now()
        if playback_operations.find_operation(
            conn, operation_id=operation_id, idempotency_key=idempotency_key
        ) is not None:
            return self.status(conn, now)
        if self.desired(conn) != "playing":
            raise ApiError(
                409,
                "station_stopped",
                "Сначала включите эфир: перезапуск сохраняет желаемое состояние.",
            )
        op_row, _created = playback_operations.create_operation(
            conn,
            now,
            "restart",
            desired="playing",
            operation_id=operation_id,
            idempotency_key=idempotency_key,
            accepted_revision=queue_engine.state_revision(conn),
            station_id=getattr(self.settings, "station_id", "") or None,
            supersede=True,
        )
        op_id = str(op_row["operation_id"])
        playback_operations.update_operation(conn, op_id, now, phase="executing")
        self._reset_prepared(conn)
        self._forget_current(conn, now)
        self._mark_engine_start(conn, now)
        self._clear_recovery_state(conn)
        queue_engine.ensure_queue(conn, self.settings, now)
        playback_operations.update_operation(
            conn,
            op_id,
            now,
            phase="preparing_queue",
            required_applied_revision=queue_engine.state_revision(conn),
        )
        result = self._apply_engine_lifecycle("restart_engine")
        self.invalidate_unit_cache(self.settings.engine_unit)
        if not result.ok:
            count = self._record_lifecycle_failure(
                conn, now, result, operation_id=op_id
            )
            playback_operations.fail_operation(
                conn,
                op_id,
                now,
                code="engine_restart_failed",
                message=LIFECYCLE_MESSAGES["restart_engine"],
                retryable=True,
                error_id=result.error_id,
                correlation_id=result.correlation_id,
            )
            self._log_lifecycle_failure(
                conn,
                now,
                result,
                "Не удалось перезапустить движок",
                extra={"attempts": count},
            )
            conn.commit()
            raise ApiError(
                502,
                "engine_restart_failed",
                "Не удалось перезапустить движок. Проверьте службу и журнал.",
                extra=self._lifecycle_extra(result, attempts=count),
            )
        self._wait_for_remote_engine_socket(conn, now)
        acknowledged = False
        if self.engine is not None:
            acknowledged = bool(
                queue_engine.sync_engine(conn, self.settings, self.engine)
            )
        db.set_setting(conn, "engine_last_start", to_iso(now) or "")
        db.delete_setting(conn, "_platform_bitrate_restart_required")
        playback_operations.clear_errors_for_operation(conn, op_id)
        db.log_event(conn, "info", "station", "Движок перезапущен", None)
        conn.commit()
        status = self.status(conn, now)
        op_after = playback_operations.serialize(
            playback_operations.get_operation(conn, op_id)
        )
        phase = op_after["phase"] if op_after else None
        if self.engine is None:
            application = "unavailable"
        elif acknowledged:
            application = "applied"
        elif phase == "failed":
            application = "error"
        else:
            application = "pending"
        sync_result = {
            "acknowledged": acknowledged,
            "application": application,
        }
        status["engine_sync"] = dict(sync_result)
        status["engine_synced"] = bool(sync_result["acknowledged"])
        return status

    @_serialized_lifecycle
    def restart_for_settings(self, conn, now: datetime) -> bool:
        if self.desired(conn) != "playing":
            return False
        self._reset_prepared(conn)
        self._forget_current(conn, now)
        self._mark_engine_start(conn, now)
        result = self._apply_engine_lifecycle("restart_engine")
        self.invalidate_unit_cache(self.settings.engine_unit)
        if result.ok:
            db.set_setting(conn, "engine_last_start", to_iso(now) or "")
            db.delete_setting(conn, "_platform_bitrate_restart_required")
            self._clear_failures(conn)
            self._clear_recovery_state(conn)
            db.log_event(conn, "info", "station", "Движок перезапущен после смены настроек", None)
        else:
            count = self._record_lifecycle_failure(conn, now, result)
            self._log_lifecycle_failure(
                conn,
                now,
                result,
                "Не удалось перезапустить движок после смены настроек",
                extra={"attempts": count},
            )
        conn.commit()
        return result.ok

    def skip(self, conn) -> None:
        if self.engine is None or not self.engine.skip():
            raise ApiError(503, "engine_unavailable", "Движок недоступен. Пропуск не выполнен.")

    def _recovery_allowed(self, conn, now: datetime) -> tuple[bool, str]:
        """Shared bounded-recovery budget: block flag, attempts/failures, cooldown."""

        if db.get_setting(conn, "_engine_recovery_blocked") == "1":
            return False, "exhausted"
        attempts = db.get_int_setting(conn, "_engine_recovery_attempts", 0)
        if attempts >= FAILURE_LIMIT or len(self._failures(conn, now)) >= FAILURE_LIMIT:
            db.set_setting(conn, "_engine_recovery_blocked", "1")
            conn.commit()
            return False, "exhausted"
        last_recovery = parse_iso(db.get_setting(conn, "_last_engine_recovery"))
        if (
            last_recovery is not None
            and (now - last_recovery).total_seconds() < ENGINE_RECOVERY_COOLDOWN
        ):
            return False, "cooldown"
        return True, ""

    @_serialized_lifecycle
    def _restart_engine(
        self,
        conn,
        now: datetime,
        *,
        status: dict,
        elapsed: float = 0.0,
        audio: bool | None = None,
        operation_id: str | None = None,
    ) -> tuple[bool, bool]:
        """One controlled restart of an active but faulty engine.

        Shared by the scheduler's persistence path and by an explicit owner
        request, so no second recovery mechanism exists and both obey the same
        cooldown, attempt cap and failure cap. Returns ``(restarted, synced)``.
        """

        attempts = db.get_int_setting(conn, "_engine_recovery_attempts", 0) + 1
        db.set_setting(conn, "_engine_recovery_attempts", str(attempts))
        db.set_setting(conn, "_last_engine_recovery", to_iso(now) or "")
        self._reset_prepared(conn)
        self._forget_current(conn, now)
        self._mark_engine_start(conn, now)
        queue_engine.ensure_queue(conn, self.settings, now)
        result = self._apply_engine_lifecycle("restart_engine")
        self.invalidate_unit_cache(self.settings.engine_unit)
        self._audio_cache = None
        synced = False
        if result.ok:
            db.set_setting(conn, "engine_last_start", to_iso(now) or "")
            db.delete_setting(conn, "_platform_bitrate_restart_required")
            db.delete_setting(conn, "_engine_suspect_since")
            self._clear_failures(conn)
            db.log_event(
                conn,
                "warning",
                "station",
                "Движок перезапущен после зависания",
                {
                    "reason": status.get("reason"),
                    "suspect_seconds": round(elapsed, 1),
                    "audio": audio,
                },
                at=to_iso(now),
            )
            if self.engine is not None:
                try:
                    synced = bool(
                        queue_engine.sync_engine(
                            conn, self.settings, self.engine, now=now, force=True
                        )
                    )
                except Exception:  # noqa: BLE001 - state reports the failure
                    LOGGER.exception("post-recovery engine sync failed")
        else:
            count = self._record_lifecycle_failure(
                conn, now, result, operation_id=operation_id
            )
            if count >= FAILURE_LIMIT:
                db.set_setting(conn, "_engine_recovery_blocked", "1")
            self._log_lifecycle_failure(
                conn,
                now,
                result,
                "Не удалось перезапустить зависший движок",
                extra={"attempts": count},
            )
        conn.commit()
        return result.ok, synced

    @_serialized_lifecycle
    def recover_playback(
        self,
        conn,
        now: datetime,
        status: dict,
        *,
        operation_id: str | None = None,
        idempotency_key: str | None = None,
    ) -> dict:
        """Repair a re-selected current source instead of a silent no-op.

        A repeated selection of the already-current playlist answered
        ``already_active`` even when the station was provably not serving
        audio. The healthy and still-starting cases stay untouched; a proven
        fault is reconciled through the existing engine sync first and, only
        when the engine still does not confirm (or the fault is a hang/no
        mount), through the same controlled restart the scheduler uses.

        Returns an additive record for the API: ``attempted``, ``action``
        (``none``/``reconciled``/``restarted``/``pending``/``failed``),
        ``reason`` and, when relevant, ``engine_synced``/``blocked``.
        """

        record: dict = {
            "attempted": False,
            "action": "none",
            "reason": status.get("reason"),
        }
        reason = str(status.get("reason") or "")
        state = str(status.get("state") or "")
        if status.get("desired") != "playing":
            return record
        # Healthy, cold-starting and intentionally silent stations are left
        # alone: a second click must never interrupt a working composition.
        if state in ("on_air", "starting", "off") or reason == "engine_starting":
            return record
        if reason == "mount_missing" and not status.get("stats_available"):
            # Icecast itself is unreachable; restarting Liquidsoap cannot
            # create a mount and would only add another outage.
            return record
        if not status.get("unit_active"):
            # The unit is down; the caller's start path is the existing
            # mechanism that brings it back.
            return record
        if reason not in PROVEN_FAULT_REASONS:
            return record

        record["attempted"] = True
        op_row, _created = playback_operations.create_operation(
            conn,
            now,
            "recover",
            desired="playing",
            operation_id=operation_id,
            idempotency_key=idempotency_key,
            accepted_revision=queue_engine.state_revision(conn),
            station_id=getattr(self.settings, "station_id", "") or None,
            supersede=True,
        )
        op_id = str(op_row["operation_id"])
        playback_operations.update_operation(conn, op_id, now, phase="recovering")
        record["operation_id"] = op_id
        if reason in ("playback_stalled", "mount_missing"):
            # Keep the scheduler's bounded persistence clock: a fault that
            # survives this attempt still has its shared recovery budget.
            if not db.get_setting(conn, "_engine_suspect_since"):
                db.set_setting(conn, "_engine_suspect_since", to_iso(now) or "")
        queue_engine.ensure_queue(conn, self.settings, now)
        playback_operations.update_operation(
            conn,
            op_id,
            now,
            phase="recovering",
            required_applied_revision=queue_engine.state_revision(conn),
        )
        synced = False
        if self.engine is not None:
            try:
                synced = bool(
                    queue_engine.sync_engine(
                        conn, self.settings, self.engine, now=now, force=True
                    )
                )
            except Exception:  # noqa: BLE001 - the state reports the failure
                LOGGER.exception("recovery engine sync failed")
                synced = False
        conn.commit()
        if reason == "engine_sync_failed" and synced:
            # The engine accepted the prepared window again: the reported sync
            # failure was stale, and a restart would interrupt a healthy engine.
            db.log_event(
                conn,
                "info",
                "station",
                "Синхронизация эфира восстановлена",
                None,
                at=to_iso(now),
            )
            conn.commit()
            record.update({"action": "reconciled", "engine_synced": True})
            return record

        allowed, blocked = self._recovery_allowed(conn, now)
        if not allowed:
            if blocked == "exhausted":
                playback_operations.fail_operation(
                    conn,
                    op_id,
                    now,
                    code="engine_sync_failed" if reason == "engine_sync_failed" else "engine_unavailable",
                    message="Восстановление остановлено: исчерпан бюджет повторов.",
                    retryable=True,
                    outcome="failed",
                )
                conn.commit()
            record.update(
                {
                    "action": "pending" if blocked == "cooldown" else "blocked",
                    "blocked": blocked,
                }
            )
            return record
        audio_state = db.get_setting(conn, "_engine_audio_state")
        restarted, restarted_synced = self._restart_engine(
            conn,
            now,
            status=status,
            audio=None if audio_state in (None, "") else audio_state == "1",
            operation_id=op_id,
        )
        record.update(
            {
                "action": "restarted" if restarted else "failed",
                "engine_synced": bool(restarted and restarted_synced),
            }
        )
        if not restarted:
            error_id = db.get_setting(conn, "_engine_last_error_id") or None
            correlation = (
                db.get_setting(conn, "_engine_last_error_correlation_id") or None
            )
            playback_operations.fail_operation(
                conn,
                op_id,
                now,
                code="engine_restart_failed",
                message=LIFECYCLE_MESSAGES["restart_engine"],
                retryable=True,
                error_id=error_id,
                correlation_id=correlation,
                outcome="failed",
            )
            conn.commit()
        return record

    @_serialized_lifecycle
    def auto_start_if_needed(self, conn, now: datetime, status: dict) -> bool:
        if db.get_setting(conn, "_stopping") == "1":
            return False
        if status.get("desired") != "playing":
            self._clear_recovery_state(conn)
            conn.commit()
            return False

        unit_active = bool(status.get("unit_active"))
        library_count = db.library_totals(conn)["count"]
        source_has_tracks = bool(status.get("source_has_tracks"))
        future_count = int(status.get("future_count") or 0)
        stats_known = bool(status.get("stats_available"))

        audio: bool | None = None
        if (
            unit_active
            and status.get("mount_present")
            and stats_known
            and source_has_tracks
            and library_count > 0
        ):
            audio = self._audio_reality(now)
            db.set_setting(
                conn,
                "_engine_audio_state",
                "" if audio is None else ("1" if audio else "0"),
            )
            db.set_setting(conn, "_engine_audio_checked_at", to_iso(now) or "")

        healthy = status.get("state") == "on_air" and audio is not False
        if healthy:
            # A healthy engine is never restarted; clear any old suspicion or
            # recovery lockout so a corrected cause recovers without a reload.
            if (
                db.get_setting(conn, "_engine_suspect_since")
                or db.get_setting(conn, "_engine_recovery_blocked")
                or self._failures(conn, now)
            ):
                self._clear_recovery_state(conn)
                self._clear_failures(conn)
            conn.commit()
            return False

        if not unit_active:
            # An intentionally stopped/empty station is never started here;
            # only a desired=playing station whose unit actually exited.
            if len(self._failures(conn, now)) >= FAILURE_LIMIT:
                db.set_setting(conn, "_engine_recovery_blocked", "1")
                conn.commit()
                return False
            if db.get_setting(conn, "_engine_recovery_blocked") == "1":
                return False
            last = parse_iso(db.get_setting(conn, "_last_auto_start"))
            if last is not None and (now - last).total_seconds() < AUTO_START_COOLDOWN:
                return False
            db.set_setting(conn, "_last_auto_start", to_iso(now) or "")
            conn.commit()
            active_id = playback_operations.active_operation_id(conn)
            if active_id:
                playback_operations.update_operation(
                    conn, active_id, now, phase="recovering"
                )
                conn.commit()
            self._reset_prepared(conn)
            self._forget_current(conn, now)
            queue_engine.ensure_queue(conn, self.settings, now)
            started = self._start_unit(
                conn, now, raise_on_error=False, operation_id=active_id
            )
            if started and self.engine is not None:
                queue_engine.sync_engine(conn, self.settings, self.engine)
            return started

        # --- active unit, but the visible state is not healthy ---------------
        if not stats_known:
            # Icecast itself is unavailable; restarting Liquidsoap would not
            # prove or fix anything. Keep queue/sync reconciliation only.
            queue_engine.ensure_queue(conn, self.settings, now)
            conn.commit()
            return False
        has_current = bool(status.get("has_current"))
        reason = str(status.get("reason") or "")
        engine_fault = (
            status.get("state") == "error"
            or reason
            in {
                "engine_sync_failed",
                "playback_stalled",
                "engine_unavailable",
                "mount_missing",
            }
        )
        if status.get("state") == "starting" and reason == "engine_starting":
            # Normal cold start inside the bounded starting window: scheduler
            # sync/operation reconciliation owns confirmation, not restart
            # recovery.
            return False
        # An empty window is intentional only when it is explained by an
        # exhausted/empty source boundary. A proven engine fault with the same
        # empty window must still go through the bounded recovery path.
        intentional_silence = (
            library_count == 0
            or not source_has_tracks
            or (
                not has_current
                and future_count <= 0
                and not engine_fault
                and reason in INTENTIONAL_SILENCE_REASONS
            )
        )
        if intentional_silence:
            # Empty/technical-silence/exhausted source is intentional, not a
            # hang. Do not restart the engine and keep the reason visible.
            db.delete_setting(conn, "_engine_suspect_since")
            conn.commit()
            return False
        allowed, _blocked = self._recovery_allowed(conn, now)
        if not allowed:
            active_id = playback_operations.active_operation_id(conn)
            if active_id and _blocked == "exhausted":
                message = db.get_setting(conn, "engine_last_error") or None
                playback_operations.fail_operation(
                    conn,
                    active_id,
                    now,
                    code="engine_sync_failed"
                    if reason == "engine_sync_failed"
                    else str(reason or "engine_unavailable"),
                    message=message,
                    retryable=True,
                    outcome="failed",
                )
                conn.commit()
            else:
                conn.commit()
            return False

        active_id = playback_operations.active_operation_id(conn)
        if active_id:
            playback_operations.update_operation(
                conn, active_id, now, phase="recovering"
            )
        suspect_since = parse_iso(db.get_setting(conn, "_engine_suspect_since"))
        if suspect_since is None:
            db.set_setting(conn, "_engine_suspect_since", to_iso(now) or "")
            # Soft measures first: the scheduler tick has already performed
            # ensure_queue + conditional sync_engine for this state. Do not
            # resend an unchanged prepared window; only record the suspicion
            # and give the proven sync one bounded grace period.
            queue_engine.ensure_queue(conn, self.settings, now)
            db.log_event(
                conn,
                "warning",
                "station",
                "Эфир не подтверждает звучание: выполняется согласование",
                {
                    "state": status.get("state"),
                    "reason": status.get("reason"),
                    "audio": audio,
                    "future": future_count,
                },
                at=to_iso(now),
            )
            conn.commit()
            return False

        elapsed = (now - suspect_since).total_seconds()
        if elapsed < ENGINE_RECOVERY_GRACE_SECONDS:
            queue_engine.ensure_queue(conn, self.settings, now)
            conn.commit()
            return False

        # Bounded, one controlled restart after proven soft-measure failure.
        restarted, _synced = self._restart_engine(
            conn,
            now,
            status=status,
            elapsed=elapsed,
            audio=audio,
            operation_id=active_id,
        )
        if active_id and not restarted:
            message = db.get_setting(conn, "engine_last_error") or None
            playback_operations.fail_operation(
                conn,
                active_id,
                now,
                code="engine_restart_failed",
                message=message,
                retryable=True,
                outcome="failed",
            )
            conn.commit()
        return restarted

    def services(self, conn) -> list[dict]:
        units = [
            ("api", self.settings.api_unit, "Backend", True),
            ("liquidsoap", self.settings.engine_unit, self.settings.engine_label, False),
            ("icecast", UNIT_ICECAST, "Icecast", False),
        ]
        state_labels = {
            "active": "Работает",
            "activating": "Запускается",
            "reloading": "Перезагружается",
            "inactive": "Остановлена",
            "failed": "Ошибка",
            "unknown": "Неизвестно",
        }
        last_error = sanitize_user_error(
            db.get_setting(conn, "engine_last_error"),
            fallback=DEFAULT_ENGINE_ERROR,
        )
        last_error_id = db.get_setting(conn, "_engine_last_error_id") or None
        last_error_correlation_id = (
            db.get_setting(conn, "_engine_last_error_correlation_id") or None
        )
        result = []
        for service_id, unit, label, is_api in units:
            if is_api:
                state = "active"
                detail = "процесс отвечает"
                last_start = None
            else:
                state = self.unit_state_of(unit)
                detail = "Состояние службы"
                last_start = self.unit_last_start(unit)
            result.append(
                {
                    "id": service_id,
                    "unit": unit,
                    "label": label,
                    "state": state,
                    "state_label": state_labels.get(state, "Неизвестно"),
                    "detail": detail,
                    "last_start": last_start,
                    "last_error": last_error if service_id == "liquidsoap" else None,
                    "last_error_id": (
                        last_error_id if service_id == "liquidsoap" else None
                    ),
                    "last_error_correlation_id": (
                        last_error_correlation_id
                        if service_id == "liquidsoap"
                        else None
                    ),
                }
            )
        return result
