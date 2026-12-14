"""Narrow station lifecycle command runner and read-only service inspector."""

from __future__ import annotations

import re
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

from app.util import ApiError

ALLOWED_LIFECYCLE_ACTIONS = ("start", "stop", "restart")
# Internal narrow unit operations mapped to the documented vd-stationctl
# vocabulary (``station|engine <id>``); used to stop the station backend around
# an offline database restore.
EXTRA_UNIT_ACTIONS = {
    "stop_backend": ("stop", "station"),
    "start_backend": ("start", "station"),
    "restart_backend": ("restart", "station"),
    "stop_engine": ("stop", "engine"),
    "start_engine": ("start", "engine"),
}
# Commands with a single CLI verb + station id (hyphenated in vd-stationctl).
SIMPLE_ACTIONS = {"fix_ownership": "fix-ownership"}


class RuntimeCommandError(RuntimeError):
    def __init__(self, message: str, detail: str = "") -> None:
        super().__init__(message)
        self.detail = detail


class RuntimeRunner:
    """Invoke the allow-listed ``stationctl.sh start|stop|restart|fix-ownership <station_id>``.

    The gateway never exposes a shell or arbitrary systemctl arguments; only
    fixed lifecycle actions for an id that already passed registry validation.
    """

    def __init__(self, command: str, timeout: float = 90.0) -> None:
        self.command = str(command or "")
        self.timeout = timeout

    def _argv(self, action: str, station_id: str) -> list[str]:
        if (
            action not in ALLOWED_LIFECYCLE_ACTIONS
            and action not in EXTRA_UNIT_ACTIONS
            and action not in SIMPLE_ACTIONS
        ):
            raise RuntimeCommandError("unsupported lifecycle action")
        if (
            not station_id.startswith("st_")
            or len(station_id) <= 3
            or not all(ch in "0123456789abcdef" for ch in station_id[3:])
        ):
            raise RuntimeCommandError("invalid station id")
        if not self.command:
            raise RuntimeCommandError("station runtime helper is not configured")
        parts = shlex.split(self.command)
        if action in EXTRA_UNIT_ACTIONS:
            verb, kind = EXTRA_UNIT_ACTIONS[action]
            return [*parts, verb, kind, station_id]
        if action in SIMPLE_ACTIONS:
            return [*parts, SIMPLE_ACTIONS[action], station_id]
        if len(parts) == 1:
            return [parts[0], action, station_id]
        return [*parts, action, station_id]

    def _run(self, argv: list[str]) -> None:
        executable = Path(argv[0])
        if executable.is_absolute() or "/" in argv[0]:
            available = executable.exists()
        else:
            available = shutil.which(argv[0]) is not None
        if not available:
            raise RuntimeCommandError("station runtime helper is unavailable")
        try:
            completed = subprocess.run(
                argv,
                capture_output=True,
                text=True,
                timeout=self.timeout,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise RuntimeCommandError(
                "station runtime helper failed", type(exc).__name__
            ) from exc
        if completed.returncode != 0:
            detail = (completed.stderr or completed.stdout or "").strip()[:400]
            raise RuntimeCommandError("station runtime helper failed", detail)

    def __call__(self, action: str, station_id: str) -> dict:
        argv = self._argv(action, station_id)
        self._run(argv)
        return {"ok": True, "action": action, "station_id": station_id}

    @staticmethod
    def _validate_station_id(station_id: str) -> None:
        if (
            not station_id.startswith("st_")
            or len(station_id) <= 3
            or not all(ch in "0123456789abcdef" for ch in station_id[3:])
        ):
            raise RuntimeCommandError("invalid station id")

    def provision(
        self, station_id: str, slug: str, port: int, name: str
    ) -> dict:
        self._validate_station_id(station_id)
        if not re.fullmatch(r"[a-z0-9]([a-z0-9-]{0,30}[a-z0-9])?", str(slug or "")):
            raise RuntimeCommandError("invalid station slug")
        try:
            port_value = int(port)
        except (TypeError, ValueError):
            raise RuntimeCommandError("invalid station port") from None
        if not 8201 <= port_value <= 8999:
            raise RuntimeCommandError("invalid station port")
        clean_name = " ".join(str(name or "").splitlines()).strip()
        clean_name = (
            clean_name.replace('"', "'").replace("\\", "/").replace("#{", "# {")
        )
        if not clean_name:
            clean_name = f"Radio {slug}"
        parts = shlex.split(self.command)
        if not self.command:
            raise RuntimeCommandError("station runtime helper is not configured")
        argv = [*parts, "provision", station_id, slug, str(port_value), clean_name[:200]]
        self._run(argv)
        return {"ok": True, "action": "provision", "station_id": station_id}

    def deprovision(self, station_id: str) -> dict:
        self._validate_station_id(station_id)
        if not self.command:
            raise RuntimeCommandError("station runtime helper is not configured")
        parts = shlex.split(self.command)
        argv = [*parts, "deprovision", station_id]
        self._run(argv)
        return {"ok": True, "action": "deprovision", "station_id": station_id}


class ServiceInspector:
    """Read-only ``systemctl is-active`` probe for fixed shared/station units."""

    def __init__(self, timeout: float = 3.0) -> None:
        self.timeout = timeout

    def unit_active(self, unit: str) -> str:
        if not unit or any(ch.isspace() for ch in unit):
            return "unknown"
        if sys.platform.startswith("win"):
            return "unknown"
        try:
            completed = subprocess.run(
                ["systemctl", "is-active", unit],
                capture_output=True,
                text=True,
                timeout=self.timeout,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            return "unknown"
        state = (completed.stdout or "").strip().lower()
        if state in {"active", "activating", "deactivating", "inactive", "failed", "unknown"}:
            return state
        if completed.returncode == 3:
            return "inactive"
        return "unknown"


def make_runner(settings, injected=None):
    if injected is not None:
        return injected
    runner = getattr(settings, "runtime_runner", None)
    if runner is not None:
        return runner
    return RuntimeRunner(settings.runtime_command)


def make_service_inspector(settings, injected=None):
    if injected is not None:
        return injected
    inspector = getattr(settings, "service_inspector", None)
    if inspector is not None:
        return inspector
    return ServiceInspector()


def run_lifecycle(runner, station_id: str, action: str) -> dict:
    try:
        result = runner(action, station_id)
    except RuntimeCommandError as exc:
        raise ApiError(
            502,
            "runtime_command_failed",
            "Не удалось выполнить команду управления службами станции.",
        ) from exc
    except ApiError:
        raise
    except Exception as exc:  # noqa: BLE001 - runner may be an injected fake
        raise ApiError(
            502,
            "runtime_command_failed",
            "Не удалось выполнить команду управления службами станции.",
        ) from exc
    if isinstance(result, dict) and result.get("ok") is False:
        raise ApiError(
            502,
            "runtime_command_failed",
            "Не удалось выполнить команду управления службами станции.",
        )
    return result if isinstance(result, dict) else {"ok": True}
