"""Ensure the 2.0.0 platform/gateway environment keys without clobbering.

The existing /etc/vanilla-dream-radio/env also carries DNS monitor/origin
settings; deployment must preserve every existing line and secret while adding
missing platform keys and generating secrets only once.
"""

from __future__ import annotations

import argparse
import os
import re
import secrets
import sys
import tempfile
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import radio_env  # noqa: E402

DEFAULTS = (
    ("VD_PLATFORM_DB", "/var/lib/vanilla-dream-radio/platform.db"),
    ("VD_PLATFORM_DATA_DIR", "/srv/vanilla-dream-radio/stations"),
    ("VD_PLATFORM_STATION_ROOT", "/srv/vanilla-dream-radio/stations"),
    ("VD_PLATFORM_BACKUPS_DIR", "/var/lib/vanilla-dream-radio/backups"),
    ("VD_PLATFORM_RUNTIME_COMMAND", "/usr/local/sbin/vd-stationctl"),
    ("VD_PLATFORM_PROVISION_SOCKET", "/run/vanilla-dream-radio/provision.sock"),
    ("VD_PLATFORM_UNIT", "vanilla-dream-radio-api.service"),
    ("VD_ICECAST_UNIT", "vanilla-dream-radio-icecast.service"),
    ("VD_DB_PATH", "/var/lib/vanilla-dream-radio/app.db"),
    ("VD_MUSIC_DIR", "/srv/vanilla-dream-radio/music"),
    ("VD_COVER_DIR", "/srv/vanilla-dream-radio/covers"),
    ("VD_PLAYLIST_COVER_DIR", "/srv/vanilla-dream-radio/covers/playlists"),
    ("VD_PENDING_DIR", "/srv/vanilla-dream-radio/music/.pending"),
    ("VD_EXPORT_DIR", "/var/lib/vanilla-dream-radio/exports"),
    ("VD_UPLOAD_TTL_HOURS", "24"),
    ("VD_EXPORT_TTL_HOURS", "6"),
    ("VD_EXPORT_RESERVE_BYTES", "536870912"),
    ("VD_MIN_FREE_BYTES", "3221225472"),
    ("VD_HISTORY_RETENTION_DAYS", "0"),
    ("VD_ENGINE_DIR", "/run/vanilla-dream-radio"),
    ("VD_ENGINE_QUEUE_FILE", "/run/vanilla-dream-radio/engine-queue.txt"),
    ("VD_ENGINE_SOCKET", "/run/vanilla-dream-radio/liquidsoap.sock"),
    ("VD_ENCODER_FILE", "/etc/vanilla-dream-radio/encoder.liq"),
    ("VD_STATION_FILE", "/etc/vanilla-dream-radio/station.liq"),
    ("VD_LOG_DIR", "/var/log/vanilla-dream-radio"),
    ("VD_FRONTEND_DIST", "/opt/vanilla-dream-radio/frontend-dist"),
    ("VD_ICECAST_STATS_URL", "http://127.0.0.1:8101/status-json.xsl"),
    ("VD_ICECAST_ADMIN_USER", "vdadmin"),
    ("VD_BACKEND_URL", "http://127.0.0.1:8100"),
    ("VD_PUBLIC_BASE_URL", "https://vanilla-dream.cc.cd"),
    ("VD_PUBLIC_ORIGINS", "https://vanilla-dream.cc.cd,https://vanilladream.duckdns.org"),
    ("VD_SECURE_COOKIES", "1"),
    ("VD_SCHEDULER_TICK", "1.0"),
    ("VD_ACOUSTID_INHERITANCE_CONFIRMED", "0"),
    ("VD_ACOUSTID_APP_KEY", ""),
)

SECRET_DEFAULTS = {
    "VD_INTERNAL_TOKEN": 32,
    "VD_ICECAST_ADMIN_PASSWORD": 20,
}


def _env_value(value: str) -> str:
    if re.fullmatch(r"[A-Za-z0-9_./:@,+\-]+", value):
        return value
    if any(ch in value for ch in ("\n", "\r", "\0")):
        raise ValueError("invalid environment value")
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def ensure_env(path: Path, *, defaults: bool = True) -> dict:
    path = Path(path)
    if path.is_symlink():
        raise ValueError(f"env file is a symlink: {path}")
    existing_lines: list[str] = []
    fields: dict[str, str] = {}
    if path.exists():
        if not path.is_file():
            raise ValueError(f"env path is not a file: {path}")
        existing_lines = path.read_text(encoding="utf-8").splitlines()
        fields = radio_env.load(str(path))
    additions: list[str] = []
    if not existing_lines:
        additions.append("# Vanilla Dream Radio 2.0.0 platform/gateway environment.")
    if defaults:
        for key, value in DEFAULTS:
            if key not in fields:
                additions.append(f"{key}={_env_value(value)}")
                fields[key] = value
    for key, length in SECRET_DEFAULTS.items():
        if key not in fields or not fields.get(key):
            value = secrets.token_hex(length)
            # Replace an empty existing assignment if present, else append.
            if key in fields:
                existing_lines = [
                    f"{key}={value}"
                    if re.match(rf"^{re.escape(key)}=", line)
                    else line
                    for line in existing_lines
                ]
                additions = [line for line in additions if not line.startswith(f"{key}=")]
            else:
                additions.append(f"{key}={value}")
            fields[key] = value
    # Platform gateway uses the shared platform token; on a migrated 1.5.1
    # install reuse the existing VD_INTERNAL_TOKEN value for the new name.
    if "VD_PLATFORM_INTERNAL_TOKEN" not in fields:
        value = fields.get("VD_INTERNAL_TOKEN") or fields.get(
            "VD_PLATFORM_INTERNAL_TOKEN", ""
        )
        if not value:
            value = secrets.token_hex(32)
        additions.append(f"VD_PLATFORM_INTERNAL_TOKEN={_env_value(value)}")
        fields["VD_PLATFORM_INTERNAL_TOKEN"] = value
    if not fields.get("VD_PLATFORM_INTERNAL_TOKEN"):
        value = secrets.token_hex(32)
        existing_lines = [
            f"VD_PLATFORM_INTERNAL_TOKEN={value}"
            if re.match(r"^VD_PLATFORM_INTERNAL_TOKEN=", line)
            else line
            for line in existing_lines
        ]
        additions.append(f"VD_PLATFORM_INTERNAL_TOKEN={_env_value(value)}")
        fields["VD_PLATFORM_INTERNAL_TOKEN"] = value
    if not additions and path.exists():
        return fields
    if additions:
        existing_lines.extend(additions)
    text = "\n".join(existing_lines) + "\n"
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp = tempfile.mkstemp(prefix=".env-", dir=str(path.parent))
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp, path)
    except BaseException:
        try:
            os.unlink(temp)
        except OSError:
            pass
        raise
    # Validate the written file as data (single-line VD_ assignments only).
    radio_env.load(str(path))
    return fields


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("env_file")
    parser.add_argument("--no-defaults", action="store_true")
    args = parser.parse_args(argv)
    try:
        fields = ensure_env(Path(args.env_file), defaults=not args.no_defaults)
    except Exception as exc:  # noqa: BLE001 - CLI boundary
        print(f"platform env error: {exc}", file=sys.stderr)
        return 1
    print(f"platform env ready: {len(fields)} assignments")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
