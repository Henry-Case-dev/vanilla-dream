"""Narrow station lifecycle runner and read-only service inspector.

In production the gateway talks to the narrowly scoped root provisioning worker
outside its own mount namespace over a newline-delimited JSON UNIX socket
(``VD_PLATFORM_PROVISION_SOCKET``, default
``/run/vanilla-dream-radio/provision.sock``).  The worker is authenticated with
``HMAC-SHA256(platform.secret[:32], b"provision-worker")`` and only accepts the
fixed action vocabulary below.  Local/unit-test installations without a worker
fall back to the narrow ``vd-stationctl`` command runner.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import shlex
import shutil
import socket
import subprocess
import sys
from pathlib import Path

from app.util import ApiError

from .crypto import load_platform_secret

LOGGER = logging.getLogger("vdradio.platform.runtime")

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
    "restart_engine": ("restart", "engine"),
}
# Commands with a single CLI verb + station id (hyphenated in vd-stationctl).
SIMPLE_ACTIONS = {"fix_ownership": "fix-ownership"}
WORKER_ACTIONS = {
    "provision",
    "deprovision",
    "start",
    "stop",
    "restart",
    "start_backend",
    "stop_backend",
    "restart_backend",
    "start_engine",
    "stop_engine",
    "restart_engine",
    "fix_ownership",
    "sync_icecast",
    "status",
}
DEFAULT_PROVISION_SOCKET = "/run/vanilla-dream-radio/provision.sock"
WORKER_TOKEN_LABEL = b"provision-worker"
MAX_WORKER_RESPONSE = 64 * 1024
OPERATION_ID_RE = re.compile(r"^op_[a-f0-9]{16}$")


def _sanitize_detail(value: object, limit: int = 400) -> str:
    text = str(value or "")
    text = "".join(
        ch if (ch in "\t" or ord(ch) >= 0x20) and ch != "\x7f" else " "
        for ch in text
    )
    return " ".join(text.split())[:limit]


def _sanitize_message(value: object, limit: int = 200) -> str:
    return _sanitize_detail(value, limit)


class RuntimeCommandError(RuntimeError):
    def __init__(
        self,
        message: str,
        detail: str = "",
        *,
        code: str | None = None,
        correlation_id: str | None = None,
        action: str | None = None,
        station_id: str | None = None,
    ) -> None:
        super().__init__(message)
        self.detail = _sanitize_detail(detail)
        self.code = code or "runtime_command_failed"
        self.correlation_id = correlation_id
        self.action = action
        self.station_id = station_id


def _new_correlation_id() -> str:
    return "req_" + secrets.token_hex(8)


class RuntimeRunner:
    """Invoke the allow-listed station lifecycle interface.

    The gateway never exposes a shell or arbitrary systemctl arguments; only
    fixed lifecycle actions for an id that already passed registry validation.
    """

    def __init__(
        self,
        command: str,
        timeout: float = 90.0,
        *,
        socket_path: str | None = None,
        settings=None,
        platform_secret: bytes | str | None = None,
        secret: bytes | str | None = None,
        token: str | None = None,
    ) -> None:
        self.command = str(command or "")
        self.timeout = timeout
        self.settings = settings
        self.socket_path = str(socket_path) if socket_path else ""
        raw_secret = platform_secret if platform_secret is not None else secret
        self.platform_secret = raw_secret
        self.token = token

    # ------------------------------------------------------------------
    # Validation
    # ------------------------------------------------------------------

    @staticmethod
    def _validate_station_id(station_id: str) -> None:
        if (
            not station_id.startswith("st_")
            or len(station_id) <= 3
            or not all(ch in "0123456789abcdef" for ch in station_id[3:])
        ):
            raise RuntimeCommandError("invalid station id", code="invalid_station_id")

    def _argv(self, action: str, station_id: str) -> list[str]:
        if action not in WORKER_ACTIONS:
            raise RuntimeCommandError("unsupported lifecycle action", code="unsupported_action")
        if action != "sync_icecast":
            self._validate_station_id(station_id)
        elif station_id:
            self._validate_station_id(station_id)
        if not self.command:
            raise RuntimeCommandError(
                "station runtime helper is not configured",
                code="runtime_unavailable",
            )
        parts = shlex.split(self.command)
        if action == "sync_icecast":
            return [*parts, "sync-icecast"]
        if action in EXTRA_UNIT_ACTIONS:
            verb, kind = EXTRA_UNIT_ACTIONS[action]
            return [*parts, verb, kind, station_id]
        if action in SIMPLE_ACTIONS:
            return [*parts, SIMPLE_ACTIONS[action], station_id]
        if action == "status":
            return [*parts, "status", station_id]
        if len(parts) == 1:
            return [parts[0], action, station_id]
        return [*parts, action, station_id]

    # ------------------------------------------------------------------
    # Worker IPC
    # ------------------------------------------------------------------

    def _configured_socket(self) -> tuple[str, bool]:
        """Return (path, explicitly_configured)."""

        if self.socket_path:
            return self.socket_path, True
        env_value = str(os.environ.get("VD_PLATFORM_PROVISION_SOCKET") or "").strip()
        if env_value:
            return env_value, True
        if os.path.exists(DEFAULT_PROVISION_SOCKET):
            return DEFAULT_PROVISION_SOCKET, False
        return "", False

    def _worker_token(self) -> str:
        if self.token:
            return self.token
        secret_value = self.platform_secret
        if isinstance(secret_value, str):
            secret_bytes = secret_value.encode("utf-8")
        elif isinstance(secret_value, (bytes, bytearray)):
            secret_bytes = bytes(secret_value)
        elif secret_value is not None:
            secret_bytes = bytes(secret_value)
        elif self.settings is not None:
            try:
                secret_bytes = load_platform_secret(self.settings)
            except Exception:  # noqa: BLE001 - fail with an explicit auth error
                secret_bytes = b""
        else:
            secret_path = str(os.environ.get("VD_PLATFORM_SECRET_FILE") or "").strip()
            db_path = str(os.environ.get("VD_PLATFORM_DB") or "").strip()
            if not secret_path and db_path:
                secret_path = str(Path(db_path).parent / "platform.secret")
            secret_bytes = b""
            if secret_path:
                try:
                    secret_bytes = Path(secret_path).read_bytes()
                except OSError:
                    secret_bytes = b""
        if len(secret_bytes) < 32:
            raise RuntimeCommandError(
                "provision worker secret is unavailable",
                code="worker_auth_unavailable",
            )
        return hmac.new(
            secret_bytes[:32], WORKER_TOKEN_LABEL, hashlib.sha256
        ).hexdigest()

    def _call_worker(
        self,
        socket_path: str,
        action: str,
        station_id: str,
        payload: dict,
        correlation_id: str,
    ) -> dict:
        token = self._worker_token()
        request = {
            "token": token,
            "action": action,
            "station_id": station_id,
            "correlation_id": correlation_id,
            **payload,
        }
        try:
            wire = json.dumps(request, ensure_ascii=False, separators=(",", ":")).encode(
                "utf-8"
            ) + b"\n"
        except (TypeError, ValueError):
            raise RuntimeCommandError(
                "invalid worker request",
                code="invalid_request",
                correlation_id=correlation_id,
                action=action,
                station_id=station_id,
            ) from None
        client = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        client.settimeout(self.timeout)
        try:
            client.connect(socket_path)
            client.sendall(wire)
            chunks = bytearray()
            while len(chunks) < MAX_WORKER_RESPONSE:
                data = client.recv(4096)
                if not data:
                    break
                chunks.extend(data)
                if b"\n" in data:
                    break
        except (OSError, TimeoutError) as exc:
            LOGGER.warning(
                "provision worker unavailable action=%s station_id=%s correlation_id=%s error=%s",
                action,
                station_id,
                correlation_id,
                type(exc).__name__,
            )
            raise RuntimeCommandError(
                "station runtime worker is unavailable",
                type(exc).__name__,
                code="worker_unavailable",
                correlation_id=correlation_id,
                action=action,
                station_id=station_id,
            ) from exc
        finally:
            try:
                client.close()
            except OSError:
                pass
        line = bytes(chunks).split(b"\n", 1)[0].strip()
        if not line:
            raise RuntimeCommandError(
                "station runtime worker returned an empty response",
                code="worker_protocol_error",
                correlation_id=correlation_id,
                action=action,
                station_id=station_id,
            )
        try:
            response = json.loads(line.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            raise RuntimeCommandError(
                "station runtime worker returned an invalid response",
                code="worker_protocol_error",
                correlation_id=correlation_id,
                action=action,
                station_id=station_id,
            ) from None
        if not isinstance(response, dict):
            raise RuntimeCommandError(
                "station runtime worker returned an invalid response",
                code="worker_protocol_error",
                correlation_id=correlation_id,
                action=action,
                station_id=station_id,
            )
        return response

    @staticmethod
    def _worker_result(
        response: dict,
        action: str,
        station_id: str,
        correlation_id: str,
    ) -> dict:
        response_cid = _sanitize_message(
            response.get("correlation_id") or correlation_id, 64
        )
        code = response.get("code")
        okay = response.get("ok")
        if okay is False:
            safe_code = _sanitize_message(code or "worker_error", 80)
            LOGGER.warning(
                "provision worker action failed action=%s station_id=%s correlation_id=%s code=%s",
                action,
                station_id,
                response_cid,
                safe_code,
            )
            raise RuntimeCommandError(
                "station runtime helper failed",
                "",
                code=safe_code,
                correlation_id=response_cid,
                action=action,
                station_id=station_id,
            )
        if okay is not True:
            error_code = str(code or "")
            if error_code and error_code not in {
                "ok",
                "success",
                "started",
                "stopped",
                "restarted",
                "provisioned",
                "deprovisioned",
                "fixed",
                "synced",
                "status",
            }:
                safe_code = _sanitize_message(error_code, 80)
                LOGGER.warning(
                    "provision worker action failed action=%s station_id=%s correlation_id=%s code=%s",
                    action,
                    station_id,
                    response_cid,
                    safe_code,
                )
                raise RuntimeCommandError(
                    "station runtime helper failed",
                    "",
                    code=safe_code,
                    correlation_id=response_cid,
                    action=action,
                    station_id=station_id,
                )
        LOGGER.info(
            "provision worker ok action=%s station_id=%s correlation_id=%s code=%s",
            action,
            station_id,
            response_cid,
            _sanitize_message(code or "ok", 80),
        )
        result = {
            "ok": True,
            "action": action,
            "station_id": station_id,
            "correlation_id": response_cid,
        }
        if code:
            result["code"] = _sanitize_message(code, 80)
        if response.get("detail") is not None:
            result["detail"] = _sanitize_detail(response.get("detail"), 400)
        return result

    # ------------------------------------------------------------------
    # CLI fallback
    # ------------------------------------------------------------------

    def _run_cli(self, argv: list[str]) -> None:
        executable = Path(argv[0])
        if executable.is_absolute() or "/" in argv[0]:
            available = executable.exists()
        else:
            available = shutil.which(argv[0]) is not None
        if not available:
            raise RuntimeCommandError(
                "station runtime helper is unavailable",
                code="runtime_unavailable",
            )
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
                "station runtime helper failed",
                type(exc).__name__,
                code="runtime_unavailable",
            ) from exc
        if completed.returncode != 0:
            detail = _sanitize_detail(completed.stderr or completed.stdout or "")
            LOGGER.warning(
                "station runtime helper failed exit_code=%s detail=%s",
                completed.returncode,
                detail,
            )
            raise RuntimeCommandError(
                "station runtime helper failed",
                detail,
                code="runtime_command_failed",
            )

    # ------------------------------------------------------------------
    # Public operations
    # ------------------------------------------------------------------

    def _dispatch(
        self,
        action: str,
        station_id: str = "",
        payload: dict | None = None,
        *,
        correlation_id: str | None = None,
    ) -> dict:
        if action not in WORKER_ACTIONS:
            raise RuntimeCommandError("unsupported lifecycle action", code="unsupported_action")
        if not (action in ("sync_icecast", "status") and not station_id):
            self._validate_station_id(station_id)
        cid = correlation_id or _new_correlation_id()
        socket_path, explicit = self._configured_socket()
        if socket_path and (os.path.exists(socket_path) or explicit):
            response = self._call_worker(
                socket_path, action, station_id, payload or {}, cid
            )
            return self._worker_result(response, action, station_id, cid)
        argv = self._argv(action, station_id)
        self._run_cli(argv)
        return {
            "ok": True,
            "action": action,
            "station_id": station_id,
            "correlation_id": cid,
        }

    def __call__(
        self, action: str, station_id: str = "", *, correlation_id: str | None = None
    ) -> dict:
        return self._dispatch(action, station_id, correlation_id=correlation_id)

    def sync_icecast(self, *, correlation_id: str | None = None) -> dict:
        cid = correlation_id or _new_correlation_id()
        socket_path, explicit = self._configured_socket()
        if socket_path and (os.path.exists(socket_path) or explicit):
            response = self._call_worker(socket_path, "sync_icecast", "", {}, cid)
            return self._worker_result(response, "sync_icecast", "", cid)
        argv = self._argv("sync_icecast", "")
        self._run_cli(argv)
        return {
            "ok": True,
            "action": "sync_icecast",
            "station_id": "",
            "correlation_id": cid,
        }

    def request_platform_restart(
        self, operation_id: str, *, correlation_id: str | None = None
    ) -> dict:
        """Queue the fixed root platform-recovery oneshot (never waits for it)."""

        if not isinstance(operation_id, str) or not OPERATION_ID_RE.fullmatch(operation_id):
            raise RuntimeCommandError(
                "invalid platform operation id", code="invalid_operation_id"
            )
        cid = correlation_id or _new_correlation_id()
        socket_path, explicit = self._configured_socket()
        if socket_path and (os.path.exists(socket_path) or explicit):
            response = self._call_worker(
                socket_path,
                "platform_restart",
                "",
                {"operation_id": operation_id},
                cid,
            )
            return self._worker_result(response, "platform_restart", "", cid)
        parts = shlex.split(self.command)
        if not parts:
            raise RuntimeCommandError(
                "station runtime helper is unavailable",
                code="runtime_unavailable",
            )
        self._run_cli([*parts, "platform-recovery", operation_id])
        return {
            "ok": True,
            "action": "platform_restart",
            "station_id": "",
            "correlation_id": cid,
            "operation_id": operation_id,
        }

    def provision(
        self,
        station_id: str,
        slug: str,
        port: int,
        name: str,
        *,
        correlation_id: str | None = None,
    ) -> dict:
        self._validate_station_id(station_id)
        if not re.fullmatch(r"[a-z0-9]([a-z0-9-]{0,30}[a-z0-9])?", str(slug or "")):
            raise RuntimeCommandError("invalid station slug", code="invalid_slug")
        try:
            port_value = int(port)
        except (TypeError, ValueError):
            raise RuntimeCommandError("invalid station port", code="invalid_port") from None
        if not 8201 <= port_value <= 8999:
            raise RuntimeCommandError("invalid station port", code="invalid_port")
        clean_name = " ".join(str(name or "").splitlines()).strip()
        clean_name = (
            clean_name.replace('"', "'").replace("\\", "/").replace("#{", "# {")
        )
        if not clean_name:
            clean_name = f"Radio {slug}"
        payload = {
            "slug": slug,
            "port": port_value,
            "name": clean_name[:200],
        }
        return self._dispatch(
            "provision", station_id, payload, correlation_id=correlation_id
        )

    def deprovision(
        self, station_id: str, *, correlation_id: str | None = None
    ) -> dict:
        self._validate_station_id(station_id)
        return self._dispatch("deprovision", station_id, correlation_id=correlation_id)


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
    return RuntimeRunner(
        settings.runtime_command,
        socket_path=getattr(settings, "provision_socket", "") or None,
        settings=settings,
    )


def make_service_inspector(settings, injected=None):
    if injected is not None:
        return injected
    inspector = getattr(settings, "service_inspector", None)
    if inspector is not None:
        return inspector
    return ServiceInspector()


def run_lifecycle(runner, station_id: str, action: str) -> dict:
    correlation_id = None
    try:
        result = runner(action, station_id)
    except RuntimeCommandError as exc:
        correlation_id = exc.correlation_id or _new_correlation_id()
        LOGGER.warning(
            "lifecycle command failed action=%s station_id=%s correlation_id=%s code=%s",
            action,
            station_id,
            correlation_id,
            exc.code,
        )
        raise ApiError(
            502,
            "runtime_command_failed",
            "Не удалось выполнить команду управления службами станции.",
            extra={
                "error_id": "err_" + secrets.token_hex(4),
                "correlation_id": correlation_id,
            },
        ) from exc
    except ApiError:
        raise
    except Exception as exc:  # noqa: BLE001 - runner may be an injected fake
        correlation_id = _new_correlation_id()
        LOGGER.warning(
            "lifecycle command error action=%s station_id=%s correlation_id=%s error=%s",
            action,
            station_id,
            correlation_id,
            type(exc).__name__,
        )
        raise ApiError(
            502,
            "runtime_command_failed",
            "Не удалось выполнить команду управления службами станции.",
            extra={
                "error_id": "err_" + secrets.token_hex(4),
                "correlation_id": correlation_id,
            },
        ) from exc
    if isinstance(result, dict) and result.get("ok") is False:
        code = _sanitize_message(result.get("code") or "runtime_command_failed", 80)
        cid = str(result.get("correlation_id") or _new_correlation_id())
        LOGGER.warning(
            "lifecycle command rejected action=%s station_id=%s correlation_id=%s code=%s",
            action,
            station_id,
            cid,
            code,
        )
        raise ApiError(
            502,
            "runtime_command_failed",
            "Не удалось выполнить команду управления службами станции.",
            extra={
                "error_id": "err_" + secrets.token_hex(4),
                "correlation_id": cid,
            },
        )
    if isinstance(result, dict):
        result = {**result}
        result.setdefault("ok", True)
        if result.get("correlation_id") is None:
            result["correlation_id"] = correlation_id or _new_correlation_id()
        return result
    return {"ok": True, "correlation_id": correlation_id or _new_correlation_id()}
