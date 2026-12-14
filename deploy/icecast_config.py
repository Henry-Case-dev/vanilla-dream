"""Render the shared Icecast 2.4 configuration with per-station mounts.

Icecast 2.4.4 supports mount-specific ``<username>``/``<password>`` source
credentials and dynamically attaching a source to a mount that is not present
in the XML (using the global source-password). To keep the shared server safe
and each station isolated, every station has an explicit mount block rendered
from its root-owned station env file, with its own source username/password.
Icecast reloads such mount additions with SIGHUP without restarting active
sources (no restart is required on start/stop/rename). The config is only
rewritten during provisioning/install/update, not on ordinary starts.

The legacy root mount /radio.mp3 is never rendered.
"""

from __future__ import annotations

import argparse
import os
import re
import secrets
import sys
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path
from xml.sax.saxutils import escape

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import radio_env  # noqa: E402

STATION_ID_RE = re.compile(r"^st_[a-f0-9]+$")
MOUNT_RE = re.compile(r"^/s-(st_[a-f0-9]+)\.mp3$")


def validate_station_id(station_id: str) -> str:
    if not isinstance(station_id, str) or not STATION_ID_RE.fullmatch(station_id):
        raise ValueError("invalid station id")
    if len(station_id) > 24:
        raise ValueError("station id is too long")
    return station_id


def _xml(value: str) -> str:
    return escape(str(value), {'"': "&quot;", "'": "&apos;"})


def render_mount(station_id: str, username: str, password: str) -> str:
    validate_station_id(station_id)
    if not username or not password or any(c in username + password for c in "<>&\"'\r\n"):
        raise ValueError("invalid station source credentials")
    mount = f"/s-{station_id}.mp3"
    return "\n".join(
        [
            '  <mount type="normal">',
            f"    <mount-name>{_xml(mount)}</mount-name>",
            f"    <username>{_xml(username)}</username>",
            f"    <password>{_xml(password)}</password>",
            "    <max-listeners>200</max-listeners>",
            "    <public>0</public>",
            "    <burst-size>65536</burst-size>",
            "    <hidden>0</hidden>",
            "    <no-yp>1</no-yp>",
            "    <charset>utf-8</charset>",
            "  </mount>",
        ]
    )


def collect_mounts(stations_dir: Path) -> list[str]:
    """Read mount credentials from root-owned station env files.

    Only validated station directories are considered; malformed or incomplete
    entries fail closed so a broken station cannot silently lose its unique
    credential and fall back to the shared global password.
    """

    if not stations_dir.exists():
        return []
    if stations_dir.is_symlink() or not stations_dir.is_dir():
        raise ValueError("stations directory is not a plain directory")
    mounts: list[str] = []
    seen: set[str] = set()
    for entry in sorted(stations_dir.iterdir(), key=lambda item: item.name):
        if not entry.name.startswith("st_"):
            continue
        station_id = validate_station_id(entry.name)
        if entry.is_symlink() or not entry.is_dir():
            raise ValueError(f"station directory is unsafe: {entry.name}")
        env_path = entry / "env"
        if env_path.is_symlink() or not env_path.is_file():
            raise ValueError(f"station env is missing or unsafe: {entry.name}")
        fields = radio_env.load(str(env_path))
        mount = fields.get("VD_ICECAST_MOUNT", "")
        expected = f"/s-{station_id}.mp3"
        if mount != expected:
            raise ValueError(f"station {station_id} mount mismatch")
        match = MOUNT_RE.fullmatch(mount)
        if not match or match.group(1) != station_id:
            raise ValueError(f"station {station_id} has an invalid mount")
        username = fields.get("VD_ICECAST_SOURCE_USER", "")
        password = fields.get("VD_ICECAST_SOURCE_PASSWORD", "")
        if not username or not password:
            raise ValueError(f"station {station_id} source credentials are missing")
        if mount in seen:
            raise ValueError("duplicate station mount")
        seen.add(mount)
        mounts.append(render_mount(station_id, username, password))
    return mounts


def render_config(
    template: str,
    *,
    admin_password: str,
    source_password: str,
    relay_password: str,
    mounts: list[str],
) -> str:
    if not admin_password or not source_password or not relay_password:
        raise ValueError("Icecast passwords are required")
    if "__STATION_MOUNTS__" not in template:
        raise ValueError("Icecast template has no station mount placeholder")
    if "<mount-name>/radio.mp3</mount-name>" in template:
        raise ValueError("legacy root mount is not allowed in the template")
    text = template
    for placeholder, value in (
        ("__SOURCE_PASSWORD__", source_password),
        ("__RELAY_PASSWORD__", relay_password),
        ("__ADMIN_PASSWORD__", admin_password),
    ):
        if placeholder not in text:
            raise ValueError(f"Icecast template is missing {placeholder}")
        text = text.replace(placeholder, _xml(value))
    text = text.replace("__STATION_MOUNTS__", "\n\n".join(mounts))
    if "__" in text:
        raise ValueError("unrendered placeholder in Icecast configuration")
    # Validate the final XML before it can be installed.
    root = ET.fromstring(text)
    for node in root.findall(".//mount-name"):
        if (node.text or "") == "/radio.mp3":
            raise ValueError("legacy root mount is not allowed")
    return text


def _ensure_secret(path: Path, *, create: bool = True) -> str:
    if path.is_symlink():
        raise ValueError(f"secret path is a symlink: {path}")
    if path.exists():
        if not path.is_file():
            raise ValueError(f"secret path is not a file: {path}")
        value = path.read_text(encoding="utf-8").strip()
        if not re.fullmatch(r"[A-Za-z0-9._~+/=-]{8,200}", value):
            raise ValueError(f"secret file is invalid: {path}")
        return value
    if not create:
        raise ValueError(f"secret file is missing: {path}")
    path.parent.mkdir(parents=True, exist_ok=True)
    value = secrets.token_hex(20)
    fd, temp = tempfile.mkstemp(prefix=".secret-", dir=str(path.parent))
    try:
        os.fchmod(fd, 0o640)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(value + "\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp, path)
    except BaseException:
        try:
            os.unlink(temp)
        except OSError:
            pass
        raise
    return value


def write_atomic(path: Path, text: str, mode: int = 0o640) -> None:
    if path.is_symlink():
        raise ValueError(f"refusing to write through symlink: {path}")
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp = tempfile.mkstemp(prefix=".icecast-", dir=str(path.parent))
    try:
        os.fchmod(fd, mode)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp, path)
        os.chmod(path, mode)
    except BaseException:
        try:
            os.unlink(temp)
        except OSError:
            pass
        raise


def render_to_file(
    *,
    template_path: Path,
    env_path: Path,
    stations_dir: Path,
    etc_dir: Path,
    output_path: Path,
    source_password_file: Path | None = None,
    relay_password_file: Path | None = None,
) -> str:
    template = template_path.read_text(encoding="utf-8")
    fields = radio_env.load(str(env_path))
    admin_password = fields.get("VD_ICECAST_ADMIN_PASSWORD", "")
    if not admin_password:
        raise ValueError("VD_ICECAST_ADMIN_PASSWORD is missing from the radio env")
    source_path = source_password_file or (etc_dir / "icecast-source-password")
    relay_path = relay_password_file or (etc_dir / "icecast-relay-password")
    source_password = _ensure_secret(source_path)
    relay_password = _ensure_secret(relay_path)
    mounts = collect_mounts(stations_dir)
    text = render_config(
        template,
        admin_password=admin_password,
        source_password=source_password,
        relay_password=relay_password,
        mounts=mounts,
    )
    write_atomic(output_path, text, mode=0o640)
    return text


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    render = sub.add_parser("render")
    render.add_argument("--template", required=True)
    render.add_argument("--env-file", required=True)
    render.add_argument("--stations-dir", required=True)
    render.add_argument("--etc-dir", required=True)
    render.add_argument("--output", required=True)
    render.add_argument("--source-password-file")
    render.add_argument("--relay-password-file")
    validate = sub.add_parser("validate")
    validate.add_argument("--xml", required=True)
    args = parser.parse_args(argv)

    if args.command == "render":
        try:
            render_to_file(
                template_path=Path(args.template),
                env_path=Path(args.env_file),
                stations_dir=Path(args.stations_dir),
                etc_dir=Path(args.etc_dir),
                output_path=Path(args.output),
                source_password_file=Path(args.source_password_file)
                if args.source_password_file
                else None,
                relay_password_file=Path(args.relay_password_file)
                if args.relay_password_file
                else None,
            )
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            print(f"ICEcast configuration error: {exc}", file=sys.stderr)
            return 1
        return 0
    if args.command == "validate":
        try:
            root = ET.parse(args.xml).getroot()
            for node in root.findall(".//mount-name"):
                if (node.text or "") == "/radio.mp3":
                    raise ValueError("legacy root mount present")
        except Exception as exc:  # noqa: BLE001
            print(f"icecast configuration is invalid: {exc}", file=sys.stderr)
            return 1
        return 0
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
