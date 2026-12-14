"""Static allowlists and shared constants for the platform gateway."""

from __future__ import annotations

from app.config import SUPPORTED_BITRATES
from app.models import REPEAT_MODES, ROTATION_MODES, TRANSITIONS

ICON_ALLOWLIST = (
    "Orbit",
    "Waves",
    "AudioLines",
    "MoonStar",
    "Atom",
    "Hexagon",
    "Infinity",
    "Zap",
    "Mountain",
    "Sparkles",
    "Disc3",
    "Flame",
    "Radio",
    "RadioTower",
    "Music2",
    "Music3",
    "Music4",
    "Mic2",
    "Headphones",
    "Speaker",
    "Signal",
    "Satellite",
    "Rocket",
    "Star",
    "Sun",
    "Moon",
    "Cloud",
    "CloudMoon",
    "Wind",
    "Droplets",
    "Leaf",
    "Trees",
    "Flower2",
    "Snowflake",
    "Compass",
    "Globe2",
    "Aperture",
    "Box",
    "CircleDot",
    "Diamond",
    "Layers",
    "Radar",
    "Ripple",
    "Shell",
    "Shuffle",
    "Wand2",
    "Binary",
    "Cpu",
    "Gauge",
    "Telescope",
    "Feather",
    "Heart",
    "Crown",
    "Gem",
)
ICON_SET = frozenset(ICON_ALLOWLIST)

COLOR_ALLOWLIST = (
    "#B9A5E8",
    "#9BB8F5",
    "#8ED6E8",
    "#7AD9C2",
    "#F0A6C8",
    "#F3C57A",
    "#93D18D",
    "#D7A8F0",
    "#E8A59A",
    "#A8C7E8",
)
COLOR_SET = frozenset(COLOR_ALLOWLIST)

DEFAULT_ICON = "Orbit"
DEFAULT_COLOR = "#B9A5E8"

# Segments that can never be used as a station URL alias because they are real
# API/SPA/service paths.
RESERVED_SLUGS = frozenset(
    {
        "api",
        "admin",
        "auth",
        "invite",
        "reset",
        "password-reset",
        "assets",
        "static",
        "platform",
        "login",
        "logout",
        "health",
        "public",
        "internal",
        "backups",
        "backup",
        "favicon",
        "manifest",
        "robots",
        "index",
        "sitemap",
        "stations",
        "station",
        "settings",
        "services",
        "resources",
    }
)

SLUG_MAX_LENGTH = 32
SLUG_PATTERN = r"^[a-z0-9]([a-z0-9-]{0,30}[a-z0-9])?$"
STATION_ID_PREFIX = "st_"
ACCOUNT_ID_PREFIX = "acc_"
INVITATION_ID_PREFIX = "inv_"
RESET_ID_PREFIX = "rst_"
BACKUP_ID_PREFIX = "bk_"

BURSTS = {
    "bitrates": list(SUPPORTED_BITRATES),
    "transitions": list(TRANSITIONS),
    "repeat_modes": list(REPEAT_MODES),
    "rotation_modes": list(ROTATION_MODES),
    "icons": list(ICON_ALLOWLIST),
    "colors": list(COLOR_ALLOWLIST),
}

INVITATION_TTL_CHOICES_HOURS = (24, 72, 168)
INVITATION_DEFAULT_TTL_HOURS = 72
PASSWORD_RESET_TTL_HOURS = 1

SESSION_TTL_DAYS = 7
LOGIN_WINDOW_SECONDS = 60
LOGIN_MAX_FAILURES = 5
MIN_PASSWORD_LENGTH = 8
USERNAME_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9._-]{2,31}$"
USERNAME_MAX_LENGTH = 32

DEFAULT_DEFINITIONS = {
    "default_bitrate": "128",
    "default_schedule_timezone": "Asia/Magadan",
    "default_transition": "after_track",
}

DEFAULT_BACKUP_POLICY = {
    "auto_backups": False,
    "type": "settings_data",
    "station_ids": "all",
    "interval_hours": 24,
    "retention_keep": 1,
}
BACKUP_TYPES = ("settings_data", "full")
BACKUP_TYPE_LABELS = {
    "settings_data": "Настройки и данные",
    "full": "Полная копия станции",
}
BACKUP_STATES = (
    "queued",
    "running",
    "cancelling",
    "success",
    "failed",
    "cancelled",
)

PLATFORM_ORIGIN_ALIASES = ("primary", "reserve")
