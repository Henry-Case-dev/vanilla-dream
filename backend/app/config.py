"""Runtime configuration.

Every value comes from a ``VD_`` environment variable so deployment secrets never
live in code.  The defaults match the production layout from the frozen contract;
local development and tests build ``Settings`` explicitly.
"""

from __future__ import annotations

import ipaddress
import json
import os
import re
from dataclasses import dataclass
from pathlib import Path

from .public_origins import (
    DEFAULT_PUBLIC_ORIGINS,
    configured_origins,
    normalize_origin,
    normalize_public_base,
)

DEFAULT_BITRATE = 128
SUPPORTED_BITRATES = (96, 112, 128, 160, 192, 224, 256, 320)
SYSTEM_PLAYLIST_ID = "library"
SYSTEM_PLAYLIST_NAME = "Вся медиатека"
SYSTEM_PLAYLIST_DESCRIPTION = "Все треки медиатеки. Обновляется автоматически."

UNIT_LIQUIDSOAP = "vanilla-dream-radio-liquidsoap.service"
UNIT_ICECAST = "vanilla-dream-radio-icecast.service"
UNIT_API = "vanilla-dream-radio-api.service"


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


def _env_float(name: str, default: float) -> float:
    try:
        return float(_env(name, str(default)) or default)
    except ValueError:
        return default


def _env_int(name: str, default: int) -> int:
    try:
        return int(_env(name, str(default)) or default)
    except ValueError:
        return default


@dataclass(frozen=True)
class Settings:
    db_path: Path
    music_dir: Path
    cover_dir: Path
    engine_dir: Path
    engine_queue_file: Path
    engine_socket: Path
    queue_link_dir: Path
    encoder_file: Path
    station_file: Path
    internal_token: str
    public_base_url: str
    backend_url: str
    icecast_stats_url: str
    icecast_admin_user: str
    icecast_admin_password: str
    secure_cookies: bool
    scheduler_tick: float
    frontend_dist: Path
    log_dir: Path
    min_free_bytes: int
    scheduler_enabled: bool = True
    unit_state_ttl: float = 3.0
    public_http_base_url: str = ""
    engine_unit: str = UNIT_LIQUIDSOAP
    station_sudo: bool = True
    engine_label: str = "Liquidsoap"
    playlist_cover_dir: Path | None = None
    engine_start_grace: float = 10.0
    pending_dir: Path | None = None
    export_dir: Path | None = None
    upload_ttl_hours: float = 24.0
    export_ttl_hours: float = 6.0
    export_reserve_bytes: int = 536870912
    history_retention_days: int = 0
    anu_api_key: str = ""
    anu_api_url: str = "https://api.quantumnumbers.anu.edu.au"
    lfdr_api_url: str = "https://lfdr.de/qrng_api/qrng"
    public_origins: tuple[str, ...] | str = DEFAULT_PUBLIC_ORIGINS
    dns_domain: str = ""
    dns_zone_file: Path | None = None
    dns_primary_unit: str = ""
    dns_primary_address: str = ""
    dns_parent_servers: tuple[str, ...] = ()
    dns_providers: tuple[dict, ...] = ()
    dns_ipv4: str = ""
    dns_resolvers: tuple[str, ...] = ()
    dns_registration_file: Path | None = None

    def __post_init__(self) -> None:
        seed = normalize_public_base(self.public_base_url, allow_local_http=not self.secure_cookies)
        if not seed:
            raise ValueError("VD_PUBLIC_BASE_URL requires an HTTPS hostname")
        object.__setattr__(self, "public_base_url", seed)
        seed_origin = normalize_origin(seed)
        if isinstance(self.public_origins, str):
            origins = configured_origins(self.public_origins, seed_origin)
        else:
            origins = configured_origins(self.public_origins)
            if seed_origin is not None and seed_origin not in origins:
                raise ValueError("VD_PUBLIC_BASE_URL must be included in VD_PUBLIC_ORIGINS")
        object.__setattr__(self, "public_origins", origins)
        if self.public_http_base_url:
            legacy = self.public_http_base_url
            if not legacy.startswith("http://") or not normalize_origin("https://" + legacy[7:]):
                raise ValueError("Invalid VD_PUBLIC_HTTP_BASE_URL")
        if self.playlist_cover_dir is None:
            object.__setattr__(self, "playlist_cover_dir", self.cover_dir / "playlists")
        if self.pending_dir is None:
            object.__setattr__(self, "pending_dir", self.music_dir / ".pending")
        if self.export_dir is None:
            object.__setattr__(self, "export_dir", self.db_path.parent / "exports")
        if self.dns_domain and normalize_origin("https://" + self.dns_domain) != "https://" + self.dns_domain:
            raise ValueError("Invalid VD_DNS_DOMAIN")
        if self.dns_ipv4 and not ipaddress.IPv4Address(self.dns_ipv4).is_global:
            raise ValueError("VD_DNS_IPV4 must be a public IPv4 address")
        if self.dns_primary_unit and not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.@-]*", self.dns_primary_unit):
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
            if (not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_. -]*", name) or name in names
                    or name.lower() in {"duckdns", "dnshe"}):
                raise ValueError("Invalid or duplicate secondary provider")
            names.add(name)
            for ns in provider["servers"]:
                host = ns["name"]
                if (normalize_origin("https://" + host) != "https://" + host or host in servers
                        or not ipaddress.ip_address(ns["address"]).is_global):
                    raise ValueError("Invalid or duplicate secondary server")
                servers.add(host)

    @classmethod
    def from_env(cls) -> "Settings":
        engine_dir = Path(_env("VD_ENGINE_DIR", "/run/vanilla-dream-radio") or "/run/vanilla-dream-radio")
        cover_dir = Path(_env("VD_COVER_DIR", "/srv/vanilla-dream-radio/covers") or "")
        try:
            dns_parents = json.loads(_env("VD_DNS_PARENT_SERVERS", "[]") or "[]")
            dns_providers = json.loads(_env("VD_DNS_PROVIDERS", "[]") or "[]")
        except json.JSONDecodeError as exc:
            raise ValueError("Invalid DNS monitor configuration") from exc
        if not isinstance(dns_parents, list) or not isinstance(dns_providers, list):
            raise ValueError("DNS server configuration must be JSON arrays")
        return cls(
            db_path=Path(_env("VD_DB_PATH", "/var/lib/vanilla-dream-radio/app.db") or ""),
            music_dir=Path(_env("VD_MUSIC_DIR", "/srv/vanilla-dream-radio/music") or ""),
            cover_dir=cover_dir,
            playlist_cover_dir=Path(
                _env("VD_PLAYLIST_COVER_DIR", str(cover_dir / "playlists")) or ""
            ),
            engine_dir=engine_dir,
            engine_queue_file=Path(
                _env("VD_ENGINE_QUEUE_FILE", str(engine_dir / "engine-queue.txt")) or ""
            ),
            engine_socket=Path(
                _env("VD_ENGINE_SOCKET", str(engine_dir / "liquidsoap.sock")) or ""
            ),
            queue_link_dir=Path(
                _env("VD_QUEUE_LINK_DIR", str(engine_dir / "queue")) or ""
            ),
            encoder_file=Path(_env("VD_ENCODER_FILE", "/etc/vanilla-dream-radio/encoder.liq") or ""),
            station_file=Path(_env("VD_STATION_FILE", "/etc/vanilla-dream-radio/station.liq") or ""),
            internal_token=_env("VD_INTERNAL_TOKEN", "") or "",
            public_base_url=_env("VD_PUBLIC_BASE_URL", DEFAULT_PUBLIC_ORIGINS),
            backend_url=(_env("VD_BACKEND_URL", "http://127.0.0.1:8100") or "").rstrip("/"),
            icecast_stats_url=_env("VD_ICECAST_STATS_URL", "http://127.0.0.1:8101/status-json.xsl") or "",
            icecast_admin_user=_env("VD_ICECAST_ADMIN_USER", "admin") or "admin",
            icecast_admin_password=_env("VD_ICECAST_ADMIN_PASSWORD", "") or "",
            secure_cookies=_env_bool("VD_SECURE_COOKIES", False),
            scheduler_tick=_env_float("VD_SCHEDULER_TICK", 5.0),
            frontend_dist=Path(_env("VD_FRONTEND_DIST", "/opt/vanilla-dream-radio/frontend-dist") or ""),
            log_dir=Path(_env("VD_LOG_DIR", "/var/log/vanilla-dream-radio") or ""),
            min_free_bytes=_env_int("VD_MIN_FREE_BYTES", 3 * 1024 * 1024 * 1024),
            scheduler_enabled=_env_bool("VD_SCHEDULER_ENABLED", True),
            unit_state_ttl=_env_float("VD_UNIT_STATE_TTL", 3.0),
            public_http_base_url=(_env("VD_PUBLIC_HTTP_BASE_URL", "") or "").rstrip("/"),
            engine_unit=_env("VD_ENGINE_UNIT", UNIT_LIQUIDSOAP) or UNIT_LIQUIDSOAP,
            station_sudo=_env_bool("VD_STATION_SUDO", True),
            engine_label=_env("VD_ENGINE_LABEL", "Liquidsoap") or "Liquidsoap",
            engine_start_grace=_env_float("VD_ENGINE_START_GRACE", 10.0),
            pending_dir=Path(
                _env("VD_PENDING_DIR", str(Path(_env("VD_MUSIC_DIR", "/srv/vanilla-dream-radio/music")) / ".pending"))
                or ""
            ),
            export_dir=Path(
                _env("VD_EXPORT_DIR", str(Path(_env("VD_DB_PATH", "/var/lib/vanilla-dream-radio/app.db")).parent / "exports"))
                or ""
            ),
            upload_ttl_hours=_env_float("VD_UPLOAD_TTL_HOURS", 24.0),
            export_ttl_hours=_env_float("VD_EXPORT_TTL_HOURS", 6.0),
            export_reserve_bytes=_env_int("VD_EXPORT_RESERVE_BYTES", 536870912),
            history_retention_days=_env_int("VD_HISTORY_RETENTION_DAYS", 0),
            anu_api_key=_env("VD_ANU_API_KEY", "") or "",
            anu_api_url=_env("VD_ANU_API_URL", "https://api.quantumnumbers.anu.edu.au")
            or "https://api.quantumnumbers.anu.edu.au",
            lfdr_api_url=_env("VD_LFDR_API_URL", "https://lfdr.de/qrng_api/qrng")
            or "https://lfdr.de/qrng_api/qrng",
            public_origins=_env("VD_PUBLIC_ORIGINS", DEFAULT_PUBLIC_ORIGINS)
            or DEFAULT_PUBLIC_ORIGINS,
            dns_domain=_env("VD_DNS_DOMAIN", "") or "",
            dns_zone_file=Path(_env("VD_DNS_ZONE_FILE", "") or "") if _env("VD_DNS_ZONE_FILE", "") else None,
            dns_primary_unit=_env("VD_DNS_PRIMARY_UNIT", "") or "",
            dns_primary_address=_env("VD_DNS_PRIMARY_ADDRESS", "") or "",
            dns_parent_servers=tuple(dns_parents),
            dns_providers=tuple(dns_providers),
            dns_ipv4=_env("VD_DNS_IPV4", "") or "",
            dns_resolvers=tuple(filter(None, (_env("VD_DNS_RESOLVERS", "") or "").split(","))),
            dns_registration_file=Path(_env("VD_DNS_REGISTRATION_FILE", "/var/lib/vanilla-dream-dns/registration.json")),
        )

    def ensure_directories(self) -> None:
        for path in (
            self.music_dir,
            self.cover_dir,
            self.playlist_cover_dir,
            self.pending_dir,
            self.export_dir,
            self.engine_dir,
            self.queue_link_dir,
            self.db_path.parent,
        ):
            path.mkdir(parents=True, exist_ok=True)
