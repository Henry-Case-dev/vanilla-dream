"""Station-side enrichment configuration, credentials cache and worker manager."""

from __future__ import annotations

import json
import logging
import sqlite3
import threading
import time
import urllib.error
import urllib.request
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from typing import Callable

from .. import db
from ..config import Settings
from ..util import to_iso

LOGGER = logging.getLogger("vdradio.enrichment")

PLATFORM_CONFIG_SETTING = "_platform_enrichment_config"
PLATFORM_EPOCH_SETTING = "_platform_enrichment_epoch"


@dataclass
class EnrichmentConfig:
    station_id: str = "local"
    config_epoch: str = "local:0"
    global_auto_enabled: bool = True
    station_auto_enabled: bool = True
    global_audio_enabled: bool = True
    station_audio_enabled: bool = True
    inherit_stored_global: bool = True
    station_inherit_key: bool = True
    inheritance_confirmed: bool = True
    global_user_key_configured: bool = False
    own_key_configured: bool = False
    inheritance_key_available: bool = False
    inheritance_effective: bool = False
    key_source: str = "none"
    key_status: str = "not_connected"
    app_key: str = ""
    user_key: str = ""
    credentials_error: str | None = None
    platform_managed: bool = False
    raw: dict = field(default_factory=dict)

    @property
    def auto_enabled(self) -> bool:
        return bool(self.global_auto_enabled and self.station_auto_enabled)

    @property
    def manual_allowed(self) -> bool:
        return bool(self.global_auto_enabled)

    @property
    def audio_recognition_enabled(self) -> bool:
        return bool(self.global_audio_enabled and self.station_audio_enabled)

    @property
    def app_key_configured(self) -> bool:
        return bool(self.app_key)

    @property
    def fingerprint_available(self) -> bool:
        return bool(self.audio_recognition_enabled and self.app_key and self.user_key)

    @property
    def inheritance_status(self) -> str:
        if not self.inherit_stored_global:
            return "disabled"
        if not self.global_user_key_configured:
            return "no_key"
        return "available"

    @property
    def acoustid_status(self) -> str:
        return _acoustid_status(
            own_configured=self.own_key_configured,
            inherit_global=self.inherit_stored_global,
            station_inherit=self.station_inherit_key,
            global_key_configured=self.global_user_key_configured,
        )

    def public(self) -> dict:
        return {
            "station_auto_enabled": self.station_auto_enabled,
            "station_audio_enabled": self.station_audio_enabled,
            "station_inherit_key": self.station_inherit_key,
            "inherit_user_key": self.station_inherit_key,
            "user_key_configured": self.own_key_configured,
            "station": {
                "auto_enabled": self.station_auto_enabled,
                "audio_recognition_enabled": self.station_audio_enabled,
                "inherit_user_key": self.station_inherit_key,
            },
            "effective": {
                "auto_enabled": self.auto_enabled,
                "audio_recognition_enabled": self.audio_recognition_enabled,
                "inheritance_effective": self.inheritance_effective,
                "inherit_user_key_effective": bool(
                    self.inherit_stored_global
                    and self.station_inherit_key
                    and self.global_user_key_configured
                    and self.global_auto_enabled
                ),
                "inheritance_key_available": self.inheritance_key_available,
                "key_status": self.key_status,
                "audio_available": self.fingerprint_available,
                "config_epoch": self.config_epoch,
            },
            "auto_enabled": self.auto_enabled,
            "audio_recognition_enabled": self.audio_recognition_enabled,
            "audio_available": self.fingerprint_available,
            "global_auto_enabled": self.global_auto_enabled,
            "global_audio_enabled": self.global_audio_enabled,
            "inherit_global": self.inherit_stored_global,
            "inherit_user_key_effective": bool(
                self.inherit_stored_global
                and self.station_inherit_key
                and self.global_user_key_configured
                and self.global_auto_enabled
            ),
            "inheritance_confirmed": True,
            "inheritance_status": self.inheritance_status,
            "inheritance_key_available": self.inheritance_key_available,
            "inheritance_effective": self.inheritance_effective,
            "acoustid_status": self.acoustid_status,
            "global_user_key_configured": self.global_user_key_configured,
            "own_key_configured": self.own_key_configured,
            "app_key_configured": self.app_key_configured,
            "key_source": self.key_source,
            "key_status": self.key_status,
            "config_epoch": self.config_epoch,
            "platform_managed": self.platform_managed,
        }


def _acoustid_status(
    *,
    own_configured: bool,
    inherit_global: bool,
    station_inherit: bool,
    global_key_configured: bool,
) -> str:
    if own_configured:
        return "own"
    if not inherit_global or not station_inherit:
        return "disabled"
    if not global_key_configured:
        return "no_key"
    return "inherited"


def _bool(value, default: bool = False) -> bool:
    if isinstance(value, bool):
        return value
    if value is None:
        return default
    if isinstance(value, (int, float)):
        return bool(value)
    text = str(value).strip().lower()
    if text in ("1", "true", "yes", "on"):
        return True
    if text in ("0", "false", "no", "off", ""):
        return False
    return default


def _station_setting(conn: sqlite3.Connection, key: str, default: str) -> str:
    try:
        return db.get_setting(conn, key, default)
    except sqlite3.Error:
        return default


def _decrypt_local_key(settings: Settings, token: str | None) -> str:
    if not token:
        return ""
    try:
        from ..platform.crypto import decrypt_secret, load_platform_secret

        return decrypt_secret(load_platform_secret(settings), token)
    except Exception:  # noqa: BLE001 - corrupt key material is unavailable, never fatal
        return ""


class EnrichmentManager:
    """Per-station in-memory runtime for config, credentials and background work."""

    def __init__(self, settings: Settings, clock, *, app=None) -> None:
        self.settings = settings
        self.clock = clock
        self.app = app
        self.instance_id = uuid.uuid4().hex
        self.transport = None
        self.fpcalc_runner = None
        self.credentials_fetcher: Callable | None = None
        self.fingerprint_slot = None
        self._credentials_cache: dict = {}
        self._credentials_lock = threading.Lock()
        self._remote_limiter = None
        self.provider_state: dict[str, dict] = {}
        self.provider_status: dict[str, dict] = {}
        from .providers import SHARED_RATE_LIMITER

        self.rate_limiter = SHARED_RATE_LIMITER
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._tick_lock = threading.Lock()
        self._started = False

    # -- config ------------------------------------------------------------

    def platform_managed(self) -> bool:
        return bool(getattr(self.settings, "platform_mode", False))

    def _standalone_config(self, conn: sqlite3.Connection, settings: Settings) -> EnrichmentConfig:
        station_auto = _bool(_station_setting(conn, "enrichment_auto_enabled", "1"), True)
        station_audio = _bool(_station_setting(conn, "enrichment_audio_enabled", "1"), True)
        station_inherit = _bool(_station_setting(conn, "enrichment_inherit_key", "1"), True)
        global_user_key = str(getattr(settings, "acoustid_user_key", "") or "")
        app_key = str(getattr(settings, "acoustid_app_key", "") or "")
        own_token = _station_setting(conn, "enrichment_own_key_encrypted", "")
        own_configured = bool(own_token)
        own_key = _decrypt_local_key(settings, own_token)
        global_configured = bool(global_user_key)
        inherit_key_available = bool(station_inherit and global_configured)
        inheritance_effective = inherit_key_available
        if own_configured:
            key_source = "own"
            user_key = own_key
            key_status = "own"
        elif inheritance_effective:
            key_source = "inherited"
            user_key = global_user_key
            key_status = "inherited"
        else:
            key_source = "none"
            user_key = ""
            key_status = "inherited" if inherit_key_available else "not_connected"
        epoch_value = _station_setting(conn, "_enrichment_local_epoch", "0")
        config = EnrichmentConfig(
            station_id=str(getattr(settings, "station_id", "") or "local"),
            config_epoch=f"local:{epoch_value}",
            global_auto_enabled=True,
            station_auto_enabled=station_auto,
            global_audio_enabled=True,
            station_audio_enabled=station_audio,
            inherit_stored_global=True,
            station_inherit_key=station_inherit,
            inheritance_confirmed=True,
            global_user_key_configured=global_configured,
            own_key_configured=own_configured,
            inheritance_key_available=inherit_key_available,
            inheritance_effective=inheritance_effective,
            key_source=key_source,
            key_status=key_status,
            app_key=app_key,
            user_key=user_key,
            platform_managed=False,
        )
        return config

    def _platform_public_config(self, conn: sqlite3.Connection) -> dict:
        raw = _station_setting(conn, PLATFORM_CONFIG_SETTING, "")
        if not raw:
            return {}
        try:
            parsed = json.loads(raw)
        except (TypeError, ValueError):
            return {}
        return parsed if isinstance(parsed, dict) else {}

    def _fetch_remote_credentials(self, config: EnrichmentConfig) -> dict:
        if self.credentials_fetcher is not None:
            return self.credentials_fetcher(config) or {}
        base = str(getattr(self.settings, "platform_base_url", "") or "").rstrip("/")
        token = str(getattr(self.settings, "platform_internal_token", "") or "")
        station_id = str(getattr(self.settings, "station_id", "") or "")
        if not base or not token or not station_id:
            return {"error": "unavailable"}
        url = f"{base}/api/internal/platform/enrichment/credentials"
        body = json.dumps({"station_id": station_id}).encode("utf-8")
        request = urllib.request.Request(
            url,
            data=body,
            method="POST",
            headers={
                "Content-Type": "application/json",
                "Accept": "application/json",
                "X-VD-Platform-Token": token,
                "X-VD-Station-Id": station_id,
            },
        )
        try:
            with urllib.request.urlopen(request, timeout=5.0) as response:
                raw = response.read(65536)
            parsed = json.loads(raw.decode("utf-8"))
            if isinstance(parsed, dict):
                return parsed
            return {"error": "invalid_response"}
        except Exception as exc:  # noqa: BLE001 - never log tokens/keys
            LOGGER.warning("enrichment credentials fetch failed: %s", type(exc).__name__)
            return {"error": "unavailable"}

    def resolve_config(
        self,
        conn: sqlite3.Connection,
        settings: Settings | None = None,
        *,
        force_credentials: bool = False,
    ) -> EnrichmentConfig:
        settings = settings or self.settings
        if not self.platform_managed():
            return self._standalone_config(conn, settings)
        raw = self._platform_public_config(conn)
        epoch = str(raw.get("config_epoch") or _station_setting(conn, PLATFORM_EPOCH_SETTING, "platform:0"))

        def _parse(raw_map: dict) -> dict:
            station_auto = _bool(raw_map.get("station_auto_enabled"), True)
            station_audio = _bool(raw_map.get("station_audio_enabled"), True)
            station_inherit = _bool(raw_map.get("station_inherit_key"), True)
            global_auto = _bool(raw_map.get("global_auto_enabled"), True)
            global_audio = _bool(raw_map.get("global_audio_enabled"), True)
            inherit_global = _bool(raw_map.get("inherit_global"), True)
            global_key_configured = _bool(raw_map.get("global_user_key_configured"), False)
            own_configured = _bool(raw_map.get("own_key_configured"), False)
            inherit_key_available = bool(
                station_inherit and inherit_global and global_key_configured
            )
            inheritance_effective = bool(inherit_key_available and global_auto)
            key_source = str(raw_map.get("key_source") or "none")
            if own_configured:
                key_source = "own"
            elif inheritance_effective:
                key_source = "inherited"
            else:
                key_source = "none"
            key_status = str(raw_map.get("key_status") or "")
            if key_status not in ("own", "inherited", "not_connected"):
                key_status = (
                    "own"
                    if own_configured
                    else ("inherited" if inherit_key_available else "not_connected")
                )
            return {
                "station_auto": station_auto,
                "station_audio": station_audio,
                "station_inherit": station_inherit,
                "global_auto": global_auto,
                "global_audio": global_audio,
                "inherit_global": inherit_global,
                "global_key_configured": global_key_configured,
                "own_configured": own_configured,
                "inheritance_key_available": inherit_key_available,
                "inheritance_effective": inheritance_effective,
                "key_source": key_source,
                "key_status": key_status,
            }

        parsed = _parse(raw)
        from .worker import fetch_credentials_cached

        credentials = fetch_credentials_cached(
            self, conn, epoch, raw, settings, force=bool(force_credentials)
        )
        remote_epoch = str(credentials.get("config_epoch") or "")
        if remote_epoch and remote_epoch != epoch and not credentials.get("error"):
            # Existing station/gateway restarted before a push: accept the
            # authoritative public flags/epoch returned with the credentials.
            updated_raw = dict(raw)
            for key in (
                "station_auto_enabled",
                "station_audio_enabled",
                "station_inherit_key",
                "global_auto_enabled",
                "global_audio_enabled",
                "inherit_global",
                "inheritance_confirmed",
                "global_user_key_configured",
                "own_key_configured",
                "inheritance_key_available",
                "key_source",
                "key_status",
                "app_key_configured",
                "audio_available",
                "acoustid_status",
            ):
                if key in credentials:
                    updated_raw[key] = credentials[key]
            if "key_source" not in updated_raw or updated_raw.get("key_source") == "none":
                if credentials.get("key_source"):
                    updated_raw["key_source"] = credentials["key_source"]
            updated_raw["config_epoch"] = remote_epoch
            with db.transaction(conn):
                db.set_setting(
                    conn,
                    PLATFORM_CONFIG_SETTING,
                    json.dumps(updated_raw, ensure_ascii=False),
                )
                db.set_setting(conn, PLATFORM_EPOCH_SETTING, remote_epoch)
                from .store import invalidate_config_epoch

                invalidate_config_epoch(
                    conn, settings, self.clock.now(), remote_epoch
                )
            epoch = remote_epoch
            raw = updated_raw
            parsed = _parse(raw)
            self.provider_state.clear()
            self.provider_status.clear()
            self.cache_credentials(epoch, credentials)
        elif remote_epoch and remote_epoch != epoch:
            credentials = {"error": "config_changed"}
        error = credentials.get("error")
        station_auto = parsed["station_auto"]
        station_audio = parsed["station_audio"]
        station_inherit = parsed["station_inherit"]
        global_auto = parsed["global_auto"]
        global_audio = parsed["global_audio"]
        inherit_global = parsed["inherit_global"]
        global_key_configured = parsed["global_key_configured"]
        own_configured = parsed["own_configured"]
        inherit_key_available = parsed["inheritance_key_available"]
        inheritance_effective = parsed["inheritance_effective"]
        key_source = parsed["key_source"]
        key_status = parsed["key_status"]
        if "global_auto_enabled" in credentials and isinstance(credentials["global_auto_enabled"], bool):
            global_auto = credentials["global_auto_enabled"]
        if "global_audio_enabled" in credentials and isinstance(credentials["global_audio_enabled"], bool):
            global_audio = credentials["global_audio_enabled"]
        if "inherit_global" in credentials and isinstance(credentials["inherit_global"], bool):
            inherit_global = credentials["inherit_global"]
        if "station_auto_enabled" in credentials and isinstance(credentials["station_auto_enabled"], bool):
            station_auto = credentials["station_auto_enabled"]
        if "station_audio_enabled" in credentials and isinstance(credentials["station_audio_enabled"], bool):
            station_audio = credentials["station_audio_enabled"]
        if "station_inherit_key" in credentials and isinstance(credentials["station_inherit_key"], bool):
            station_inherit = credentials["station_inherit_key"]
        if "global_user_key_configured" in credentials and isinstance(credentials["global_user_key_configured"], bool):
            global_key_configured = credentials["global_user_key_configured"]
        if "own_key_configured" in credentials and isinstance(credentials["own_key_configured"], bool):
            own_configured = credentials["own_key_configured"]
        if "inheritance_key_available" in credentials and isinstance(credentials["inheritance_key_available"], bool):
            inherit_key_available = credentials["inheritance_key_available"]
        else:
            inherit_key_available = bool(
                station_inherit and inherit_global and global_key_configured
            )
        if credentials.get("key_source"):
            key_source = str(credentials["key_source"])
        if isinstance(credentials.get("inheritance_effective"), bool):
            inheritance_effective = credentials["inheritance_effective"]
        else:
            inheritance_effective = bool(inherit_key_available and global_auto)
        if not global_auto and key_source == "inherited":
            # Inherited lookup is not effective while automatic processing is off.
            inheritance_effective = False
            key_source = "none"
        if own_configured:
            key_source = "own"
        elif key_source not in ("inherited", "none"):
            key_source = "inherited" if inheritance_effective else "none"
        app_key = str(credentials.get("app_key") or "")
        user_key = str(credentials.get("user_key") or "")
        if key_source == "none":
            user_key = ""
        credentialed_status = credentials.get("key_status")
        if credentialed_status in ("own", "inherited", "not_connected"):
            key_status = str(credentialed_status)
        else:
            key_status = (
                "own"
                if own_configured
                else ("inherited" if inherit_key_available else "not_connected")
            )
        own_configured = bool(own_configured or key_source == "own")
        return EnrichmentConfig(
            station_id=str(getattr(settings, "station_id", "") or "local"),
            config_epoch=epoch,
            global_auto_enabled=global_auto,
            station_auto_enabled=station_auto,
            global_audio_enabled=global_audio,
            station_audio_enabled=station_audio,
            inherit_stored_global=inherit_global,
            station_inherit_key=station_inherit,
            inheritance_confirmed=True,
            global_user_key_configured=global_key_configured,
            own_key_configured=own_configured,
            inheritance_key_available=inherit_key_available,
            inheritance_effective=inheritance_effective,
            key_source=key_source,
            key_status=key_status,
            app_key=app_key,
            user_key=user_key,
            credentials_error=error,
            platform_managed=True,
            raw=raw,
        )

    def cache_credentials(self, epoch: str, credentials: dict) -> None:
        with self._credentials_lock:
            # Keep only the current epoch's raw keys in memory, with a short TTL.
            self._credentials_cache = {
                str(epoch): {
                    "data": dict(credentials),
                    "at": float(self.clock.now().timestamp()),
                }
            }

    def cached_credentials(self, epoch: str, *, force: bool = False) -> dict | None:
        ttl = max(0.0, float(getattr(self.settings, "enrichment_credentials_ttl", 30.0) or 0.0))
        now_ts = float(self.clock.now().timestamp())
        with self._credentials_lock:
            entry = self._credentials_cache.get(str(epoch))
            if entry is None:
                return None
            if isinstance(entry, dict) and "data" in entry and "at" in entry:
                data = dict(entry["data"])
                at = float(entry.get("at") or 0.0)
            else:
                data = dict(entry) if isinstance(entry, dict) else None
                at = now_ts
            if data is None:
                return None
            if data.get("error"):
                # Transient/error credentials are never reused from cache.
                self._credentials_cache.pop(str(epoch), None)
                return None
            if force:
                return None
            if ttl > 0 and now_ts - at > ttl:
                self._credentials_cache.pop(str(epoch), None)
                return None
            return data

    def clear_credentials(self, epoch: str | None = None) -> None:
        with self._credentials_lock:
            if epoch is None:
                self._credentials_cache.clear()
            else:
                self._credentials_cache.pop(str(epoch), None)

    def current_epoch(self, conn: sqlite3.Connection, settings: Settings | None = None) -> str:
        settings = settings or self.settings
        if not self.platform_managed():
            return f"local:{_station_setting(conn, '_enrichment_local_epoch', '0')}"
        raw = self._platform_public_config(conn)
        return str(raw.get("config_epoch") or _station_setting(conn, PLATFORM_EPOCH_SETTING, "platform:0"))

    def apply_platform_payload(
        self,
        conn: sqlite3.Connection,
        payload: dict,
        now: datetime,
        *,
        settings: Settings | None = None,
    ) -> dict:
        """Store gateway-pushed public enrichment config and invalidate old work."""

        if not isinstance(payload, dict):
            payload = {}
        epoch = str(payload.get("config_epoch") or "")
        stored = {
            key: payload.get(key)
            for key in (
                "station_auto_enabled",
                "station_audio_enabled",
                "station_inherit_key",
                "global_auto_enabled",
                "global_audio_enabled",
                "inherit_global",
                "inheritance_confirmed",
                "inheritance_key_available",
                "global_user_key_configured",
                "own_key_configured",
                "inheritance_effective",
                "key_source",
                "key_status",
                "acoustid_status",
                "config_epoch",
                "app_key_configured",
                "audio_available",
            )
        }
        with db.transaction(conn):
            db.set_setting(conn, PLATFORM_CONFIG_SETTING, json.dumps(stored, ensure_ascii=False))
            if epoch:
                db.set_setting(conn, PLATFORM_EPOCH_SETTING, epoch)
            from .store import invalidate_config_epoch

            invalidate_config_epoch(conn, settings or self.settings, now, epoch or self.current_epoch(conn, settings))
        self.clear_credentials()
        self.provider_state.clear()
        self.provider_status.clear()
        self.wake()
        return stored

    def bump_local_epoch(self, conn: sqlite3.Connection, now: datetime) -> str:
        current = 0
        try:
            current = int(_station_setting(conn, "_enrichment_local_epoch", "0") or 0)
        except ValueError:
            current = 0
        epoch = str(current + 1)
        db.set_setting(conn, "_enrichment_local_epoch", epoch)
        from .store import invalidate_config_epoch

        invalidate_config_epoch(conn, self.settings, now, f"local:{epoch}")
        self.clear_credentials()
        self.provider_state.clear()
        self.provider_status.clear()
        self.wake()
        return f"local:{epoch}"

    # -- provider diagnostics (secret-free, current epoch) -----------------

    @staticmethod
    def _provider_state_name(code: str, category: str) -> str:
        code = str(code or "")
        category = str(category or "")
        if category == "auth":
            if code == "user_key_required":
                return "no_key"
            return "key_rejected"
        if code == "app_key_missing" or code == "fpcalc_unavailable":
            return "unavailable"
        if code == "provider_rate_limited":
            return "rate_limited"
        if category == "transient":
            return "temporarily_unavailable"
        return "unavailable"

    def record_provider_error(
        self,
        provider: str,
        epoch: str,
        code: str,
        category: str,
    ) -> None:
        now_iso = to_iso(self.clock.now()) or ""
        previous = self.provider_status.get(provider) or {}
        last_success = (
            previous.get("last_success_at")
            if str(previous.get("epoch") or "") == str(epoch)
            else None
        )
        self.provider_status[provider] = {
            "provider": provider,
            "epoch": str(epoch),
            "state": self._provider_state_name(code, category),
            "code": str(code or "")[:64] or "provider_error",
            "category": str(category or "")[:32] or None,
            "updated_at": now_iso,
            "last_success_at": last_success,
        }

    def record_provider_ok(self, provider: str, epoch: str) -> None:
        now_iso = to_iso(self.clock.now()) or ""
        self.provider_status[provider] = {
            "provider": provider,
            "epoch": str(epoch),
            "state": "ok",
            "code": None,
            "category": None,
            "updated_at": now_iso,
            "last_success_at": now_iso,
        }

    def provider_status_snapshot(self, epoch: str | None = None) -> dict[str, dict]:
        result: dict[str, dict] = {}
        for provider, status in list(self.provider_status.items()):
            if not isinstance(status, dict):
                continue
            if epoch is not None and str(status.get("epoch") or "") != str(epoch):
                continue
            result[str(provider)] = {
                key: status.get(key)
                for key in (
                    "provider",
                    "epoch",
                    "state",
                    "code",
                    "category",
                    "updated_at",
                    "last_success_at",
                )
            }
        return result

    def mark_provider_unavailable(
        self,
        provider: str,
        epoch: str,
        code: str,
        category: str = "auth",
    ) -> None:
        self.provider_state[provider] = {
            "epoch": str(epoch),
            "code": str(code),
            "category": str(category or "auth"),
        }
        self.record_provider_error(provider, epoch, code, category or "auth")

    def provider_unavailable_state(self, provider: str, epoch: str) -> dict | None:
        state = self.provider_state.get(provider)
        if state and str(state.get("epoch")) == str(epoch):
            return dict(state)
        return None

    def provider_unavailable(self, provider: str, epoch: str) -> str | None:
        state = self.provider_unavailable_state(provider, epoch)
        if state:
            return str(state.get("code") or "provider_unavailable")
        return None


    def public_config_view(self, conn: sqlite3.Connection, settings: Settings | None = None) -> dict:
        """Secret-free config view that never performs network I/O."""

        settings = settings or self.settings
        if not self.platform_managed():
            return self._standalone_config(conn, settings).public()
        raw = self._platform_public_config(conn)
        station_auto = _bool(raw.get("station_auto_enabled"), True)
        station_audio = _bool(raw.get("station_audio_enabled"), True)
        station_inherit = _bool(raw.get("station_inherit_key"), True)
        global_auto = _bool(raw.get("global_auto_enabled"), True)
        global_audio = _bool(raw.get("global_audio_enabled"), True)
        inherit_global = _bool(raw.get("inherit_global"), True)
        global_key = _bool(raw.get("global_user_key_configured"), False)
        own_key = _bool(raw.get("own_key_configured"), False)
        inherit_key_available = bool(station_inherit and inherit_global and global_key)
        inheritance_effective = bool(inherit_key_available and global_auto)
        key_source = str(raw.get("key_source") or "")
        if own_key:
            key_source = "own"
        elif inheritance_effective:
            key_source = "inherited"
        else:
            key_source = "none"
        key_status = "own" if own_key else (
            "inherited" if inherit_key_available else "not_connected"
        )
        acoustid_status = _acoustid_status(
            own_configured=own_key,
            inherit_global=inherit_global,
            station_inherit=station_inherit,
            global_key_configured=global_key,
        )
        inheritance_status = (
            "disabled"
            if not inherit_global
            else ("no_key" if not global_key else "available")
        )
        app_key_configured = _bool(raw.get("app_key_configured"), bool(getattr(settings, "acoustid_app_key", "")))
        audio_available_raw = raw.get("audio_available")
        if audio_available_raw is None:
            # Legacy payload without an explicit availability flag: when both
            # an own key and inheritance are present we cannot know whether
            # the own token was usable, so do not claim availability.
            ambiguous_key = own_key and inheritance_effective
            audio_available = bool(
                global_audio
                and station_audio
                and app_key_configured
                and (own_key or inheritance_effective)
                and not ambiguous_key
            )
        else:
            audio_available = _bool(audio_available_raw, False)
        effective_auto = bool(global_auto and station_auto)
        effective_audio = bool(global_audio and station_audio)
        epoch = str(raw.get("config_epoch") or _station_setting(conn, PLATFORM_EPOCH_SETTING, "platform:0"))
        return {
            "station_auto_enabled": station_auto,
            "station_audio_enabled": station_audio,
            "station_inherit_key": station_inherit,
            "inherit_user_key": station_inherit,
            "inherit_user_key_effective": bool(
                inherit_global and station_inherit and global_key and global_auto
            ),
            "inheritance_confirmed": True,
            "inheritance_status": inheritance_status,
            "inheritance_key_available": inherit_key_available,
            "acoustid_status": acoustid_status,
            "user_key_configured": own_key,
            "station": {
                "auto_enabled": station_auto,
                "audio_recognition_enabled": station_audio,
                "inherit_user_key": station_inherit,
            },
            "effective": {
                "auto_enabled": effective_auto,
                "audio_recognition_enabled": effective_audio,
                "inheritance_effective": inheritance_effective,
                "inherit_user_key_effective": bool(
                    inherit_global and station_inherit and global_key and global_auto
                ),
                "inheritance_key_available": inherit_key_available,
                "key_status": key_status,
                "audio_available": bool(audio_available),
                "config_epoch": epoch,
            },
            "auto_enabled": effective_auto,
            "audio_recognition_enabled": effective_audio,
            "audio_available": bool(audio_available),
            "global_auto_enabled": global_auto,
            "global_audio_enabled": global_audio,
            "inherit_global": inherit_global,
            "inheritance_effective": inheritance_effective,
            "global_user_key_configured": global_key,
            "own_key_configured": own_key,
            "app_key_configured": app_key_configured,
            "key_source": key_source,
            "key_status": key_status,
            "config_epoch": epoch,
            "platform_managed": True,
        }

    def public_status(self, conn: sqlite3.Connection, settings: Settings | None = None) -> dict:
        return self.public_config_view(conn, settings)

    # -- worker lifecycle --------------------------------------------------

    def worker_enabled(self) -> bool:
        flag = getattr(self.settings, "enrichment_worker_enabled", None)
        if flag is None:
            return bool(getattr(self.settings, "platform_mode", False))
        return bool(flag)

    def start(self) -> None:
        if self._started or not self.worker_enabled():
            return
        self._started = True
        self._stop.clear()
        self._thread = threading.Thread(
            target=self._loop, name="vd-enrichment-worker", daemon=True
        )
        self._thread.start()

    def _loop(self) -> None:
        poll = max(0.05, float(getattr(self.settings, "enrichment_poll_seconds", 2.0) or 2.0))
        while not self._stop.is_set():
            try:
                self.tick()
            except Exception:  # noqa: BLE001 - worker loop must survive one bad pass
                LOGGER.exception("enrichment worker tick failed")
            self._wake.wait(timeout=poll)
            self._wake.clear()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()
        thread = self._thread
        if thread is not None and thread.is_alive():
            thread.join(timeout=5.0)
        self._thread = None
        self._started = False

    def wake(self) -> None:
        self._wake.set()

    def tick(self, *, limit: int = 1) -> bool:
        """Process bounded due work; returns True when any job was handled."""

        from .worker import worker_tick

        if not self._tick_lock.acquire(blocking=False):
            return False
        try:
            return worker_tick(self, limit=limit)
        finally:
            self._tick_lock.release()
