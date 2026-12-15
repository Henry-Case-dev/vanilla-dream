"""Engine lifecycle transport for the station backend.

In platform mode the unprivileged station backend never calls mutating
``systemctl`` commands directly. It asks the gateway internal endpoint
``POST /api/internal/platform/engine/lifecycle`` (per-station HMAC token and
station id) which delegates the fixed action vocabulary
``start_engine|stop_engine|restart_engine`` to the root provisioning worker.

Legacy single-station/test mode keeps the local allow-listed runner. The
remote transport fails closed: missing configuration, an unreachable gateway
or a rejected action never falls back to a local mutation.
"""

from __future__ import annotations

import json
import re
import secrets
import subprocess
import urllib.error
import urllib.request
from dataclasses import dataclass

ENGINE_LIFECYCLE_ACTIONS = ("start_engine", "stop_engine", "restart_engine")
PLATFORM_LIFECYCLE_TIMEOUT = 35.0
SYSTEMCTL = "/usr/bin/systemctl"
_IDENTIFIER_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")


def _new_error_id() -> str:
    return "err_" + secrets.token_hex(4)


def _new_correlation_id() -> str:
    return "req_" + secrets.token_hex(8)


def _sanitize_text(value: object, limit: int = 200) -> str:
    text = str(value or "")
    text = "".join(
        ch if (ch in "\t" or ord(ch) >= 0x20) and ch != "\x7f" else " "
        for ch in text
    )
    return " ".join(text.split())[:limit]


def _safe_identifier(value: object, fallback: str) -> str:
    text = str(value or "").strip()
    if _IDENTIFIER_RE.fullmatch(text):
        return text
    return fallback


@dataclass(frozen=True)
class EngineLifecycleResult:
    ok: bool
    action: str
    detail: str = ""
    code: str = ""
    error_id: str = ""
    correlation_id: str = ""
    remote: bool = False


def _platform_urlopen(request, timeout):
    """Indirection kept patchable for isolated lifecycle transport tests."""

    return urllib.request.urlopen(request, timeout=timeout)


def _response_status(response) -> int | None:
    try:
        return int(response.status)  # type: ignore[attr-defined]
    except (AttributeError, TypeError, ValueError):
        getcode = getattr(response, "getcode", None)
        if callable(getcode):
            try:
                return int(getcode())
            except (TypeError, ValueError):
                return None
    return None


class RemoteEngineLifecycle:
    """Station-side client for the gateway's fixed engine lifecycle endpoint."""

    remote = True

    def __init__(
        self,
        settings,
        *,
        opener=None,
        timeout: float = PLATFORM_LIFECYCLE_TIMEOUT,
    ) -> None:
        self.settings = settings
        self.opener = opener or _platform_urlopen
        self.timeout = float(timeout)

    def endpoint(self) -> str:
        base = str(getattr(self.settings, "platform_base_url", "") or "").strip().rstrip("/")
        if not base:
            return ""
        return base + "/api/internal/platform/engine/lifecycle"

    def _failure(
        self,
        action: str,
        code: str,
        *,
        detail: str = "",
        error_id: str = "",
        correlation_id: str = "",
    ) -> EngineLifecycleResult:
        return EngineLifecycleResult(
            ok=False,
            action=action,
            detail=_sanitize_text(detail),
            code=_safe_identifier(code, "engine_lifecycle_failed"),
            error_id=_safe_identifier(error_id, _new_error_id()),
            correlation_id=_safe_identifier(correlation_id, _new_correlation_id()),
            remote=True,
        )

    def _parse_error_payload(
        self, raw: bytes, action: str
    ) -> EngineLifecycleResult:
        parsed = None
        if raw:
            try:
                parsed = json.loads(raw.decode("utf-8"))
            except (ValueError, UnicodeDecodeError):
                parsed = None
        detail = parsed.get("detail") if isinstance(parsed, dict) else parsed
        if not isinstance(detail, dict):
            detail = {}
        return self._failure(
            action,
            str(detail.get("code") or "engine_lifecycle_failed"),
            detail=str(detail.get("message") or ""),
            error_id=str(detail.get("error_id") or ""),
            correlation_id=str(detail.get("correlation_id") or ""),
        )

    def __call__(self, action: str) -> EngineLifecycleResult:
        if action not in ENGINE_LIFECYCLE_ACTIONS:
            return self._failure(action, "invalid_action")
        endpoint = self.endpoint()
        token = str(getattr(self.settings, "platform_internal_token", "") or "")
        station_id = str(getattr(self.settings, "station_id", "") or "")
        if not endpoint or not token or not station_id:
            return self._failure(action, "engine_lifecycle_unconfigured")
        payload = {"station_id": station_id, "action": action}
        request = urllib.request.Request(
            endpoint,
            data=json.dumps(payload).encode("utf-8"),
            method="POST",
            headers={
                "X-VD-Platform-Token": token,
                "X-VD-Station-Id": station_id,
                "Content-Type": "application/json",
                "Accept": "application/json",
            },
        )
        try:
            with self.opener(request, self.timeout) as response:
                status = _response_status(response)
                if hasattr(response, "read"):
                    try:
                        body = response.read(65536)
                    except TypeError:
                        body = response.read()
                else:
                    body = b""
        except urllib.error.HTTPError as exc:
            raw = b""
            try:
                raw = exc.read(65536)
            except Exception:  # noqa: BLE001 - error body is optional
                raw = b""
            return self._parse_error_payload(raw, action)
        except Exception:  # noqa: BLE001 - fail closed on transport failure
            return self._failure(action, "engine_lifecycle_unavailable")
        if status is not None and not (200 <= status < 300):
            return self._failure(action, "engine_lifecycle_failed")
        try:
            parsed = json.loads(body.decode("utf-8")) if body else None
        except (ValueError, UnicodeDecodeError):
            parsed = None
        if not isinstance(parsed, dict):
            return self._failure(action, "engine_lifecycle_protocol_error")
        if parsed.get("ok") is not True:
            return self._failure(
                action,
                str(parsed.get("code") or "engine_lifecycle_failed"),
                detail=str(parsed.get("detail") or ""),
                error_id=str(parsed.get("error_id") or ""),
                correlation_id=str(parsed.get("correlation_id") or ""),
            )
        return EngineLifecycleResult(
            ok=True,
            action=action,
            detail=_sanitize_text(parsed.get("detail")),
            code=_safe_identifier(parsed.get("code") or "ok", "ok"),
            correlation_id=_safe_identifier(parsed.get("correlation_id"), _new_correlation_id()),
            remote=True,
        )


class LocalEngineLifecycle:
    """Explicit local runner used only by legacy/single-user/test wiring."""

    remote = False

    def __init__(self, settings, runner=subprocess.run) -> None:
        self.settings = settings
        self.runner = runner

    def __call__(self, action: str) -> EngineLifecycleResult:
        verbs = {
            "start_engine": "start",
            "stop_engine": "stop",
            "restart_engine": "restart",
        }
        verb = verbs.get(action)
        if verb is None:
            return EngineLifecycleResult(
                ok=False, action=action, code="invalid_action"
            )
        unit = self.settings.engine_unit
        if getattr(self.settings, "station_sudo", False):
            command = ["sudo", "-n", SYSTEMCTL, verb, unit]
        else:
            command = [SYSTEMCTL, verb, unit]
        env = {"PATH": "/usr/bin:/bin", "LC_ALL": "C", "LANG": "C"}
        try:
            result = self.runner(
                command,
                capture_output=True,
                text=True,
                timeout=20,
                env=env,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            return EngineLifecycleResult(
                ok=False,
                action=action,
                detail=str(exc),
                code="engine_lifecycle_failed",
            )
        output = (result.stdout or "").strip() or (result.stderr or "").strip()
        ok = result.returncode == 0
        return EngineLifecycleResult(
            ok=ok,
            action=action,
            detail=output,
            code="ok" if ok else "engine_lifecycle_failed",
        )
