"""Environment-driven configuration for the platform gateway.

The gateway intentionally accepts the same DNS/monitoring environment names
as the single-station backend so ``app.dns_status``/``app.dns_probes``/``app.dnshe``
can be reused with a platform settings object without copying credentials.
"""

from __future__ import annotations

import ipaddress
import json
import os
import re
from dataclasses import dataclass
from pathlib import Path

from app.public_origins import (
    DEFAULT_PUBLIC_ORIGINS,
    configured_origins,
    normalize_origin,
    normalize_public_base,
)


def _env(name: str, default: str | None = None) -> str | None:
    value = os.environ.get(name)
    if value is None or value == "":
        return default
    return value


def _env_bool(name: str, default: bool) -> bool:
    value = os.environ.get(name)
    if value is None or value == "":
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def _env_int(name: str, default: int) -> int:
    try:
        return int(_env(name, str(default)) or default)
    except (TypeError, ValueError):
        return default


def _env_float(name: str, default: float) -> float:
    try:
        return float(_env(name, str(default)) or default)
    except (TypeError, ValueError):
        return default


@dataclass(frozen=True)
class PlatformSettings:
    db_path: Path
    data_dir: Path
    backups_dir: Path
    frontend_dist: Path
    log_dir: Path
    public_base_url: str
    public_origins: tuple[str, ...] | str | None
    public_http_base_url: str
    secure_cookies: bool
    internal_token: str
    station_port_start: int
    runtime_command: str
    station_backend_host: str
    icecast_base_url: str
    icecast_stats_url: str
    icecast_admin_user: str
    icecast_admin_password: str
    min_free_bytes: int
    disk_reserve_bytes: int | None = None
    anu_api_key: str = ""
    anu_api_url: str = "https://api.quantumnumbers.anu.edu.au"
    lfdr_api_url: str = "https://lfdr.de/qrng_api/qrng"
    anu_monthly_quota: int = 100
    backup_tick_seconds: float = 60.0
    backup_scheduler_enabled: bool = True
    operations_stale_status_timeout_seconds: float | None = None
    platform_unit: str = "vanilla-dream-radio-api.service"
    icecast_unit: str = "vanilla-dream-radio-icecast.service"
    station_group: str = "vdradio"
    platform_secret_file: Path | None = None
    station_start_timeout: float = 15.0
    station_start_poll_interval: float = 0.25
    # DNS monitor settings (same names/shape as app.config.Settings).
    dns_domain: str = ""
    dns_zone_file: Path | None = None
    dns_primary_unit: str = ""
    dns_primary_address: str = ""
    dns_parent_servers: tuple[str, ...] = ()
    dns_providers: tuple[dict, ...] = ()
    dns_ipv4: str = ""
    dns_resolvers: tuple[str, ...] = ()
    dns_registration_file: Path | None = None
    # Test/stand injection points (left empty in production).
    station_transport: object = None
    icecast_transport: object = None
    runtime_runner: object = None
    service_inspector: object = None
    disk_usage: object = None
    provision_socket: str = ""
    acoustid_app_key: str = ""
    acoustid_user_key: str = ""
    acoustid_inheritance_confirmed: bool = False

    def __post_init__(self) -> None:
        seed = normalize_public_base(
            self.public_base_url, allow_local_http=not self.secure_cookies
        )
        if not seed:
            raise ValueError("VD_PUBLIC_BASE_URL requires an HTTPS hostname")
        object.__setattr__(self, "public_base_url", seed)
        seed_origin = normalize_origin(seed)
        if seed.startswith("http://") and seed_origin is None:
            # Isolated local stand: keep an explicit local origin tuple as is.
            if self.public_origins is None or self.public_origins == "":
                origins = (seed,)
            elif isinstance(self.public_origins, str):
                origins = tuple(filter(None, (v.strip() for v in self.public_origins.split(","))))
            else:
                origins = tuple(self.public_origins)
            if seed not in origins:
                origins = (seed, *origins)
            object.__setattr__(self, "public_origins", origins)
        else:
            raw_origins = self.public_origins
            if isinstance(raw_origins, str):
                values = raw_origins.split(",")
                if not any(value.strip(" ") for value in values):
                    raw_origins = None
            elif raw_origins is not None and not any(
                str(value).strip(" ") for value in raw_origins
            ):
                raw_origins = None
            # VD_PUBLIC_BASE_URL is only a legacy seed/fallback for the
            # persisted primary preference.  The deployment allowlist is
            # authoritative membership; an old env seed outside it must not
            # stop the gateway from starting or reintroduce that origin.
            object.__setattr__(
                self,
                "public_origins",
                configured_origins(
                    raw_origins,
                    seed_origin if raw_origins is None else None,
                ),
            )
        if self.public_http_base_url:
            legacy = self.public_http_base_url
            if not legacy.startswith("http://") or not normalize_origin("https://" + legacy[7:]):
                raise ValueError("Invalid VD_PUBLIC_HTTP_BASE_URL")
        if self.dns_domain and normalize_origin("https://" + self.dns_domain) != "https://" + self.dns_domain:
            raise ValueError("Invalid VD_DNS_DOMAIN")
        if self.dns_ipv4 and not ipaddress.IPv4Address(self.dns_ipv4).is_global:
            raise ValueError("VD_DNS_IPV4 must be a public IPv4 address")
        if self.dns_primary_unit and not re.fullmatch(
            r"[a-zA-Z0-9][a-zA-Z0-9_.@-]*", self.dns_primary_unit
        ):
            raise ValueError("Invalid VD_DNS_PRIMARY_UNIT")
        if self.dns_primary_address:
            ipaddress.ip_address(self.dns_primary_address)
        for address in (*self.dns_parent_servers, *self.dns_resolvers):
            if not ipaddress.ip_address(address).is_global:
                raise ValueError("DNS observers must be public addresses")
        names = set()
        servers = set()
        for provider in self.dns_providers:
            name = provider["name"]
            if (
                not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_. -]*", name)
                or name in names
                or name.lower() in {"duckdns", "dnshe"}
            ):
                raise ValueError("Invalid or duplicate secondary provider")
            names.add(name)
            for ns in provider["servers"]:
                host = ns["name"]
                if (
                    normalize_origin("https://" + host) != "https://" + host
                    or host in servers
                    or not ipaddress.ip_address(ns["address"]).is_global
                ):
                    raise ValueError("Invalid or duplicate secondary server")
                servers.add(host)

    @classmethod
    def from_env(cls) -> "PlatformSettings":
        db_path = Path(
            _env("VD_PLATFORM_DB", "/var/lib/vanilla-dream-radio/platform.db")
            or "/var/lib/vanilla-dream-radio/platform.db"
        )
        data_dir = Path(
            _env(
                "VD_PLATFORM_DATA_DIR",
                _env("VD_PLATFORM_STATION_ROOT", "/srv/vanilla-dream-radio/stations")
                or "/srv/vanilla-dream-radio/stations",
            )
            or "/srv/vanilla-dream-radio/stations"
        )
        backups_dir = Path(
            _env("VD_PLATFORM_BACKUPS_DIR", str(db_path.parent / "backups"))
            or str(db_path.parent / "backups")
        )
        engine_dir = Path(_env("VD_ENGINE_DIR", "/run/vanilla-dream-radio") or "/run/vanilla-dream-radio")
        try:
            dns_parents = json.loads(_env("VD_DNS_PARENT_SERVERS", "[]") or "[]")
            dns_providers = json.loads(_env("VD_DNS_PROVIDERS", "[]") or "[]")
        except json.JSONDecodeError as exc:
            raise ValueError("Invalid DNS monitor configuration") from exc
        if not isinstance(dns_parents, list) or not isinstance(dns_providers, list):
            raise ValueError("DNS server configuration must be JSON arrays")
        runtime_command = (
            _env("VD_PLATFORM_RUNTIME_COMMAND", "")
            or _env("VD_STATIONCTL", "")
            or "/opt/vanilla-dream-radio/current/deploy/stationctl.sh"
        )
        internal_token = (
            _env("VD_PLATFORM_INTERNAL_TOKEN", "")
            or _env("VD_INTERNAL_TOKEN", "")
            or ""
        )
        from .disk import MIN_SYSTEM_RESERVE_BYTES

        min_free_bytes = max(
            MIN_SYSTEM_RESERVE_BYTES,
            _env_int("VD_MIN_FREE_BYTES", 3 * 1024 * 1024 * 1024),
        )
        disk_reserve_bytes = max(
            MIN_SYSTEM_RESERVE_BYTES,
            _env_int("VD_PLATFORM_DISK_RESERVE_BYTES", min_free_bytes),
        )
        return cls(
            db_path=db_path,
            data_dir=data_dir,
            backups_dir=backups_dir,
            frontend_dist=Path(_env("VD_FRONTEND_DIST", "/opt/vanilla-dream-radio/frontend-dist") or ""),
            log_dir=Path(_env("VD_LOG_DIR", "/var/log/vanilla-dream-radio") or ""),
            public_base_url=_env("VD_PUBLIC_BASE_URL", DEFAULT_PUBLIC_ORIGINS)
            or DEFAULT_PUBLIC_ORIGINS,
            public_origins=_env("VD_PUBLIC_ORIGINS"),
            public_http_base_url=(_env("VD_PUBLIC_HTTP_BASE_URL", "") or "").rstrip("/"),
            secure_cookies=_env_bool("VD_SECURE_COOKIES", True),
            internal_token=internal_token,
            station_port_start=_env_int("VD_PLATFORM_STATION_PORT_START", 8201),
            runtime_command=runtime_command,
            provision_socket=_env("VD_PLATFORM_PROVISION_SOCKET", "") or "",
            station_backend_host=_env("VD_PLATFORM_STATION_HOST", "127.0.0.1")
            or "127.0.0.1",
            icecast_base_url=(
                _env("VD_PLATFORM_ICECAST_URL", "http://127.0.0.1:8101")
                or "http://127.0.0.1:8101"
            ).rstrip("/"),
            icecast_stats_url=_env(
                "VD_ICECAST_STATS_URL", "http://127.0.0.1:8101/status-json.xsl"
            )
            or "",
            icecast_admin_user=_env("VD_ICECAST_ADMIN_USER", "admin") or "admin",
            icecast_admin_password=_env("VD_ICECAST_ADMIN_PASSWORD", "") or "",
            min_free_bytes=min_free_bytes,
            disk_reserve_bytes=disk_reserve_bytes,
            anu_api_key=_env("VD_PLATFORM_ANU_API_KEY", "")
            or _env("VD_ANU_API_KEY", "")
            or "",
            anu_api_url=_env("VD_ANU_API_URL", "https://api.quantumnumbers.anu.edu.au")
            or "https://api.quantumnumbers.anu.edu.au",
            lfdr_api_url=_env("VD_LFDR_API_URL", "https://lfdr.de/qrng_api/qrng")
            or "https://lfdr.de/qrng_api/qrng",
            anu_monthly_quota=_env_int(
                "VD_PLATFORM_ANU_MONTHLY_QUOTA",
                _env_int("VD_ANU_MONTHLY_QUOTA", 100),
            ),
            backup_tick_seconds=_env_float("VD_PLATFORM_BACKUP_TICK", 60.0),
            backup_scheduler_enabled=_env_bool("VD_PLATFORM_BACKUP_SCHEDULER", True),
            operations_stale_status_timeout_seconds=_env_float(
                "VD_PLATFORM_OPERATION_STALE_TIMEOUT", 300.0
            ),
            platform_unit=_env("VD_PLATFORM_UNIT", "vanilla-dream-radio-api.service")
            or "vanilla-dream-radio-api.service",
            icecast_unit=_env("VD_ICECAST_UNIT", "vanilla-dream-radio-icecast.service")
            or "vanilla-dream-radio-icecast.service",
            station_group=_env("VD_PLATFORM_STATION_GROUP", "vdradio") or "vdradio",
            platform_secret_file=(
                Path(_env("VD_PLATFORM_SECRET_FILE", "") or "")
                if _env("VD_PLATFORM_SECRET_FILE", "")
                else None
            ),
            station_start_timeout=_env_float("VD_PLATFORM_START_TIMEOUT", 15.0),
            station_start_poll_interval=_env_float(
                "VD_PLATFORM_START_POLL_INTERVAL", 0.25
            ),
            dns_domain=_env("VD_DNS_DOMAIN", "") or "",
            dns_zone_file=Path(_env("VD_DNS_ZONE_FILE", "") or "")
            if _env("VD_DNS_ZONE_FILE", "")
            else None,
            dns_primary_unit=_env("VD_DNS_PRIMARY_UNIT", "") or "",
            dns_primary_address=_env("VD_DNS_PRIMARY_ADDRESS", "") or "",
            dns_parent_servers=tuple(dns_parents),
            dns_providers=tuple(dns_providers),
            dns_ipv4=_env("VD_DNS_IPV4", "") or "",
            dns_resolvers=tuple(
                filter(None, (_env("VD_DNS_RESOLVERS", "") or "").split(","))
            ),
            dns_registration_file=Path(
                _env("VD_DNS_REGISTRATION_FILE", "/var/lib/vanilla-dream-dns/registration.json")
                or "/var/lib/vanilla-dream-dns/registration.json"
            ),
            acoustid_app_key=_env("VD_ACOUSTID_APP_KEY", "") or "",
            acoustid_user_key=_env("VD_ACOUSTID_USER_KEY", "") or "",
            acoustid_inheritance_confirmed=_env_bool(
                "VD_ACOUSTID_INHERITANCE_CONFIRMED", False
            ),
        )

    def ensure_directories(self) -> None:
        for path in (self.db_path.parent, self.data_dir, self.backups_dir):
            path.mkdir(parents=True, exist_ok=True)
        for path, mode in (
            (self.db_path.parent, 0o750),
            # The station root is a traversal directory for per-station
            # isolated users; keep it world-traversable, never 0750.
            (self.data_dir, 0o755),
            (self.backups_dir, 0o750),
        ):
            try:
                os.chmod(path, mode)
            except OSError:
                pass

    @property
    def engine_dir(self) -> Path:
        return self.db_path.parent / "runtime"
