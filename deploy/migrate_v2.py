"""Idempotent migration from Vanilla Dream Radio 1.5.1 to the 2.0.0 platform.

The 1.5.1 single station (one SQLite database, one music/covers tree, one
single-admin account, one ANU key/quota ledger) becomes the ordinary first
station of the platform registry:

* the station database and media are moved into an isolated station directory
  (no full duplicate of music is created);
* all rows, IDs, queue/cycle/rotation/schedule, history, desired state,
  settings, origins and ANU configuration/quota are preserved;
* the existing single-admin password hash/salt is copied unchanged into a
  platform owner account (username ``Henry-Case-dev`` by default, or
  ``VD_PLATFORM_OWNER_USERNAME``); no password is printed or reset;
* old station-local single-admin sessions and credentials are invalidated;
* platform defaults (bitrate, schedule timezone, transition, global ANU key)
  are stored in platform_settings;
* a minimal SQLite backup of the old database is taken before moving it, and a
  rollback manifest is written so an explicit migration rollback can restore the
  1.5.1 layout without discarding the new platform database silently.

The script never touches DNS/BIND/DNSHE/timers/Adminbot/Icecast config outside
the station mount rendering delegated to station_provision.py. It refuses
unsafe/ambiguous states instead of overwriting existing platform data.

Safe use:
  python3 deploy/migrate_v2.py migrate [--prefix DIR] [--dry-run]
  python3 deploy/migrate_v2.py check [--prefix DIR]
  python3 deploy/migrate_v2.py init-fresh --platform-db PATH --owner-username ... \\
      --admin-password-file PATH
  python3 deploy/migrate_v2.py rollback-manifest PATH [--force]
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import shutil
import sqlite3
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import radio_env  # noqa: E402
import sqlite_snapshot  # noqa: E402
import station_provision  # noqa: E402

SCHEMA_PATH = SCRIPT_DIR / "platform_schema.sql"
STATION_ID_RE = re.compile(r"^st_[a-f0-9]+$")
SLUG_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,30}[a-z0-9])?$")
USERNAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{2,63}$")
DEFAULT_OWNER_USERNAME = "Henry-Case-dev"
DEFAULT_SLUG = "vanilla-dream"
DEFAULT_STATION_PORT = 8201
DEFAULT_ICON = "Orbit"
DEFAULT_COLOR = "#B9A5E8"
PLATFORM_SCHEMA_VERSION = 1
DEFAULT_TIMESTAMP = "1970-01-01T00:00:00+00:00"


class MigrationError(RuntimeError):
    pass


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _stamp() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


# ---------------------------------------------------------------------------
# Platform secret/crypto compatibility (backend/app/platform/crypto.py)
# ---------------------------------------------------------------------------

_PLATFORM_SECRET_FILE = "platform.secret"
_SECRET_PREFIX = "v1:"


def _chown_platform_file(path: Path) -> None:
    """The gateway runs as vdradio; root-run migration must not leave root-owned DB files."""
    if os.geteuid() != 0:
        return
    try:
        import grp
        import pwd

        uid = pwd.getpwnam("vdradio").pw_uid
        gid = grp.getgrnam("vdradio").gr_gid
        os.chown(path, uid, gid)
    except KeyError:
        pass


def _load_or_create_platform_secret(platform_db: Path) -> bytes:
    path = platform_db.parent / _PLATFORM_SECRET_FILE
    if path.is_symlink():
        raise MigrationError(f"platform secret path is a symlink: {path}")
    try:
        raw = path.read_bytes()
        if len(raw) >= 32:
            return raw[:32]
    except OSError:
        pass
    secret = secrets.token_bytes(32)
    try:
        fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            os.write(fd, secret)
            os.fsync(fd)
        finally:
            os.close(fd)
        os.chmod(path, 0o600)
        if os.geteuid() == 0:
            try:
                import grp
                import pwd

                uid = pwd.getpwnam("vdradio").pw_uid
                gid = grp.getgrnam("vdradio").gr_gid
                os.chown(path, uid, gid)
            except KeyError:
                pass
    except FileExistsError:
        raw = path.read_bytes()
        if len(raw) >= 32:
            return raw[:32]
        raise MigrationError(f"platform secret is invalid: {path}")
    return secret


def _platform_subkey(secret: bytes, label: bytes) -> bytes:
    return hmac.new(secret, label, hashlib.sha256).digest()


def _platform_encrypt(secret: bytes, value: str) -> str:
    if not value:
        return ""
    nonce = os.urandom(16)
    enc_key = _platform_subkey(secret, b"vd-platform-enc")
    mac_key = _platform_subkey(secret, b"vd-platform-mac")
    plaintext = value.encode("utf-8")
    stream = bytearray()
    counter = 0
    while len(stream) < len(plaintext):
        stream.extend(
            hmac.new(enc_key, nonce + counter.to_bytes(8, "big"), hashlib.sha256).digest()
        )
        counter += 1
    ciphertext = bytes(a ^ b for a, b in zip(plaintext, stream))
    tag = hmac.new(mac_key, nonce + ciphertext, hashlib.sha256).digest()
    return _SECRET_PREFIX + base64.urlsafe_b64encode(nonce + tag + ciphertext).decode("ascii")


def _platform_key_digest(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


class Paths:
    def __init__(self, prefix: Path | None = None):
        root = prefix.resolve() if prefix else Path("/")
        self.prefix = root if prefix else None
        self.etc_dir = root / "etc" / "vanilla-dream-radio"
        self.env_file = self.etc_dir / "env"
        self.state_dir = root / "var" / "lib" / "vanilla-dream-radio"
        self.old_db = self.state_dir / "app.db"
        self.old_exports = self.state_dir / "exports"
        self.old_quota = self.state_dir / "qrng-quota.json"
        self.platform_db = self.state_dir / "platform.db"
        self.backup_dir = root / "var" / "backups" / "vanilla-dream-radio"
        self.station_root = root / "srv" / "vanilla-dream-radio" / "stations"
        self.old_music = root / "srv" / "vanilla-dream-radio" / "music"
        self.old_covers = root / "srv" / "vanilla-dream-radio" / "covers"
        self.liquidsoap_source = SCRIPT_DIR.parent / "radio" / "liquidsoap.liq"
        self.template_path = SCRIPT_DIR / "icecast.xml.template"


def _require_no_symlink(path: Path, *, allow_missing: bool = True) -> None:
    if path.is_symlink():
        raise MigrationError(f"refusing symlink path: {path}")
    if not allow_missing and not path.exists():
        raise MigrationError(f"missing required path: {path}")


def _sqlite_backup(source: Path, target: Path) -> None:
    if source.is_symlink() or not source.is_file():
        raise MigrationError(f"source database is missing or unsafe: {source}")
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, temp = tempfile.mkstemp(prefix=".vdmigrate-", dir=str(target.parent))
    os.fchmod(fd, 0o600)
    os.close(fd)
    try:
        src = sqlite_snapshot.snapshot_connection(source, timeout=10.0, prefix=".vdmigrate-src-")
        try:
            dst = sqlite3.connect(temp)
            try:
                src.backup(dst)
                check = dst.execute("PRAGMA integrity_check").fetchone()[0]
                if check != "ok":
                    raise MigrationError(f"backup integrity check failed for {source}")
            finally:
                dst.close()
        finally:
            src.close()
        os.chmod(temp, 0o600)
        os.replace(temp, target)
        os.chmod(target, 0o600)
    except BaseException:
        try:
            os.unlink(temp)
        except OSError:
            pass
        raise


def init_platform_schema(conn: sqlite3.Connection) -> None:
    sql = SCHEMA_PATH.read_text(encoding="utf-8")
    conn.executescript(sql)
    # Idempotent additive migrations for an already initialized registry.
    station_columns = _table_columns(conn, "stations")
    for name, ddl in (
        ("maintenance", "INTEGER NOT NULL DEFAULT 0"),
        ("maintenance_since", "TEXT"),
        ("maintenance_reason", "TEXT"),
        ("acoustid_user_key_encrypted", "TEXT"),
        ("enrichment_auto_enabled", "INTEGER NOT NULL DEFAULT 1"),
        ("enrichment_audio_enabled", "INTEGER NOT NULL DEFAULT 1"),
        ("enrichment_inherit_key", "INTEGER NOT NULL DEFAULT 1"),
        ("enrichment_config_epoch", "INTEGER NOT NULL DEFAULT 0"),
    ):
        if name not in station_columns:
            conn.execute(f"ALTER TABLE stations ADD COLUMN {name} {ddl}")
    operation_columns = _table_columns(conn, "platform_operations")
    for name, ddl in (
        ("dispatch_attempts", "INTEGER NOT NULL DEFAULT 0"),
        ("last_dispatch_at", "TEXT"),
    ):
        if name not in operation_columns:
            conn.execute(
                f"ALTER TABLE platform_operations ADD COLUMN {name} {ddl}"
            )
    # Mirror db._migrate_locked: legacy revoked accounts are blocked accounts,
    # not deleted ones. Drop leftover sessions/reset links idempotently.
    conn.execute(
        "DELETE FROM sessions WHERE account_id IN "
        "(SELECT id FROM accounts WHERE revoked_at IS NOT NULL)"
    )
    conn.execute(
        "UPDATE password_reset_tokens SET revoked_at = "
        "(SELECT a.revoked_at FROM accounts a WHERE a.id = password_reset_tokens.account_id) "
        "WHERE used_at IS NULL AND revoked_at IS NULL AND account_id IN "
        "(SELECT id FROM accounts WHERE revoked_at IS NOT NULL)"
    )
    conn.execute(f"PRAGMA user_version = {PLATFORM_SCHEMA_VERSION}")
    conn.commit()


def _table_columns(conn: sqlite3.Connection, table: str) -> set[str]:
    return {str(row[1]) for row in conn.execute(f"PRAGMA table_info({table})")}


def _insert_adapt(
    conn: sqlite3.Connection,
    table: str,
    data: dict,
    *,
    ignore: bool = False,
) -> str:
    columns = _table_columns(conn, table)
    if not columns:
        raise MigrationError(f"platform table is missing: {table}")
    filtered = {key: value for key, value in data.items() if key in columns}
    if not filtered:
        raise MigrationError(f"no compatible columns for {table}")
    column_sql = ", ".join(filtered)
    placeholders = ", ".join("?" for _ in filtered)
    verb = "INSERT OR IGNORE" if ignore else "INSERT"
    conn.execute(
        f"{verb} INTO {table} ({column_sql}) VALUES ({placeholders})",
        tuple(filtered.values()),
    )
    return filtered.get("id", "")


def _update_adapt(conn: sqlite3.Connection, table: str, row_id, data: dict) -> None:
    columns = _table_columns(conn, table)
    filtered = {key: value for key, value in data.items() if key in columns}
    if not filtered:
        return
    assignments = ", ".join(f"{key} = ?" for key in filtered)
    conn.execute(
        f"UPDATE {table} SET {assignments} WHERE id = ?",
        (*filtered.values(), row_id),
    )


def _setting_get(conn: sqlite3.Connection, key: str, default: str = "") -> str:
    try:
        row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    except sqlite3.Error:
        return default
    if row is None or row[0] is None:
        return default
    return str(row[0])


def _write_platform_setting(
    conn: sqlite3.Connection, key: str, value: str, *, overwrite: bool = False
) -> None:
    columns = _table_columns(conn, "platform_settings")
    stamp = now_iso()
    if {"key", "value"} <= columns:
        if "updated_at" in columns:
            if overwrite:
                conn.execute(
                    "INSERT INTO platform_settings(key, value, updated_at) VALUES(?, ?, ?) "
                    "ON CONFLICT(key) DO UPDATE SET value = excluded.value, "
                    "updated_at = excluded.updated_at",
                    (key, str(value), stamp),
                )
            else:
                conn.execute(
                    "INSERT OR IGNORE INTO platform_settings(key, value, updated_at) "
                    "VALUES(?, ?, ?)",
                    (key, str(value), stamp),
                )
        else:
            verb = "INSERT OR REPLACE" if overwrite else "INSERT OR IGNORE"
            conn.execute(
                f"{verb} INTO platform_settings(key, value) VALUES(?, ?)",
                (key, str(value)),
            )
        return
    # Compatibility with a single-row platform_settings layout: map the known
    # defaults to matching column names if a platform release initialised it.
    aliases = {
        "default_bitrate": ("default_bitrate", "bitrate"),
        "default_schedule_timezone": (
            "default_schedule_timezone",
            "schedule_timezone",
            "timezone",
            "default_timezone",
        ),
        "schedule_timezone": (
            "default_schedule_timezone",
            "schedule_timezone",
            "timezone",
            "default_timezone",
        ),
        "default_transition": ("default_transition", "transition"),
        "anu_global_key_encrypted": ("anu_api_key", "anu_api_key_encrypted", "anu_key"),
        "anu_api_url": ("anu_api_url", "anu_url"),
        "lfdr_api_url": ("lfdr_api_url", "lfdr_url"),
        "anu_monthly_quota": ("anu_monthly_quota", "anu_quota"),
    }
    row = conn.execute("SELECT id FROM platform_settings WHERE id = 1").fetchone()
    target_column = next((name for name in aliases.get(key, ()) if name in columns), None)
    if target_column is None:
        return
    if row is None:
        base = {}
        if "id" in columns:
            base["id"] = 1
        _insert_adapt(conn, "platform_settings", {**base, target_column: str(value)})
    else:
        conn.execute(
            f"UPDATE platform_settings SET {target_column} = ? WHERE id = 1",
            (str(value),),
        )


def _read_platform_setting(conn: sqlite3.Connection, key: str) -> str | None:
    try:
        columns = _table_columns(conn, "platform_settings")
        if {"key", "value"} <= columns:
            row = conn.execute(
                "SELECT value FROM platform_settings WHERE key = ?", (key,)
            ).fetchone()
            return str(row[0]) if row and row[0] is not None else None
    except sqlite3.Error:
        return None
    return None


def _validate_old_db(db_path: Path) -> dict:
    _require_no_symlink(db_path, allow_missing=False)
    if not db_path.is_file():
        raise MigrationError(f"old database is not a regular file: {db_path}")
    try:
        conn = sqlite_snapshot.snapshot_connection(db_path, timeout=10.0, prefix=".vdmigrate-old-")
        conn.row_factory = sqlite3.Row
        try:
            integrity = conn.execute("PRAGMA integrity_check").fetchone()[0]
            if integrity != "ok":
                raise MigrationError(f"old database failed integrity check: {integrity}")
            tables = {
                row[0]
                for row in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                ).fetchall()
            }
            required = {"settings", "tracks", "playlists", "admin"}
            missing = required - tables
            if missing:
                raise MigrationError(
                    "old database is not a 1.5.1 station database (missing "
                    + ", ".join(sorted(missing))
                    + ")"
                )
            version = int(conn.execute("PRAGMA user_version").fetchone()[0] or 0)
            if version > 6:
                raise MigrationError(
                    f"old database schema {version} is newer than 1.5.1 (expected <= 6)"
                )
            admin = conn.execute(
                "SELECT password_hash, salt FROM admin WHERE id = 1"
            ).fetchone()
            hash_value = str(admin["password_hash"] or "") if admin else ""
            salt_value = str(admin["salt"] or "") if admin else ""
            if not hash_value or not salt_value:
                raise MigrationError(
                    "old single-admin password hash/salt is missing; refusing to create an owner without credentials"
                )
            settings = {
                str(row["key"]): str(row["value"])
                for row in conn.execute("SELECT key, value FROM settings").fetchall()
            }
            counts = {}
            for table in ("tracks", "history", "playlists", "queue_positions", "schedule_rules"):
                if table in tables:
                    counts[table] = int(
                        conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
                    )
                else:
                    counts[table] = 0
            return {
                "version": version,
                "tables": tables,
                "settings": settings,
                "password_hash": hash_value,
                "salt": salt_value,
                "counts": counts,
            }
        finally:
            conn.close()
    except (sqlite3.Error, OSError, ValueError) as exc:
        raise MigrationError(f"old database is unreadable: {exc}") from exc


def _effective_anu_key(settings: dict[str, str], env: dict[str, str]) -> str:
    ui_owned = settings.get("_qrng_anu_key_ui") == "1"
    saved = settings.get("_qrng_anu_api_key", "")
    if ui_owned:
        return saved
    return env.get("VD_ANU_API_KEY", "") or saved



_ORIGIN_LABEL = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
_PUBLIC_ORIGIN_RE = re.compile(rf"https://{_ORIGIN_LABEL}(?:\.{_ORIGIN_LABEL})+")


def _normalize_public_origin(value: object) -> str:
    text = str(value or "").strip().rstrip("/")
    if not text or not text.isascii():
        return ""
    lowered = text.lower()
    if not _PUBLIC_ORIGIN_RE.fullmatch(lowered) or len(lowered) > 260:
        return ""
    return lowered


def _migration_public_origins(env: dict[str, str]) -> list[str]:
    result: list[str] = []
    for raw in str(env.get("VD_PUBLIC_ORIGINS") or "").split(","):
        origin = _normalize_public_origin(raw)
        if origin and origin not in result:
            result.append(origin)
    return result


def _effective_public_primary(settings: dict[str, str], env: dict[str, str]) -> str:
    allowlist = _migration_public_origins(env)
    old_value = _normalize_public_origin(settings.get("public_base_url"))
    env_value = _normalize_public_origin(env.get("VD_PUBLIC_BASE_URL"))
    if old_value and (not allowlist or old_value in allowlist):
        return old_value
    if env_value and (not allowlist or env_value in allowlist):
        return env_value
    if allowlist:
        return allowlist[0]
    return env_value or old_value


def _derive_station_id(old_db: Path, name: str, public_base: str) -> str:
    seed = f"vdr-v2:{old_db}:{name}:{public_base}".encode("utf-8")
    return "st_" + hashlib.sha256(seed).hexdigest()[:12]


def _port_in_use(conn: sqlite3.Connection, port: int, station_id: str | None = None) -> bool:
    row = conn.execute(
        "SELECT id FROM stations WHERE port = ?", (port,)
    ).fetchone()
    return bool(row and row["id"] != station_id)


def _choose_port(conn: sqlite3.Connection, requested: int | None) -> int:
    if requested is not None:
        port = station_provision.validate_port(requested)
        if _port_in_use(conn, port):
            raise MigrationError(f"station port {port} is already in use")
        return port
    rows = conn.execute("SELECT port FROM stations").fetchall()
    used = {int(row[0]) for row in rows}
    for port in range(DEFAULT_STATION_PORT, 9000):
        if port not in used:
            return port
    raise MigrationError("no free station port available")


def _move_contents(source: Path, target: Path) -> bool:
    """Move all entries from source into target without duplicating media."""

    if not source.exists():
        return False
    _require_no_symlink(source, allow_missing=False)
    if not source.is_dir():
        raise MigrationError(f"expected directory: {source}")
    _require_no_symlink(target)
    target.mkdir(parents=True, exist_ok=True)
    moved = False
    for child in sorted(source.iterdir(), key=lambda item: item.name):
        dest = target / child.name
        if dest.exists() or dest.is_symlink():
            if child.is_dir() and not child.is_symlink() and dest.is_dir() and not dest.is_symlink():
                moved = _move_contents(child, dest) or moved
                try:
                    child.rmdir()
                except OSError:
                    pass
                continue
            raise MigrationError(
                f"migration target already exists and differs: {dest}"
            )
        shutil.move(str(child), str(dest))
        moved = True
    try:
        source.rmdir()
    except OSError:
        pass
    return moved


def _rewrite_path_column(
    conn: sqlite3.Connection, table: str, column: str, old_prefix: str, new_prefix: str
) -> int:
    if not old_prefix or old_prefix == new_prefix:
        return 0
    columns = _table_columns(conn, table)
    if column not in columns:
        return 0
    old = old_prefix.rstrip("/")
    new = new_prefix.rstrip("/")
    cursor = conn.execute(
        f"UPDATE {table} SET {column} = ? || substr({column}, ?) "
        f"WHERE {column} IS NOT NULL AND substr({column}, 1, ?) = ?",
        (new, len(old) + 1, len(old), old),
    )
    return cursor.rowcount


def _prepare_station_db(
    *,
    old_db: Path,
    station_db: Path,
    old_music: Path,
    new_music: Path,
    old_covers: Path,
    new_covers: Path,
    old_exports: Path,
    new_exports: Path,
) -> None:
    if old_db.exists():
        if old_db.is_symlink():
            raise MigrationError("old database is a symlink")
        _sqlite_backup(old_db, station_db)
    elif not station_db.exists():
        raise MigrationError("both old and station databases are missing")
    conn = sqlite3.connect(str(station_db), timeout=10)
    try:
        conn.row_factory = sqlite3.Row
        # Overwrite/delete legacy ANU keys from station DB; the only persistent
        # copy of the real key is encrypted in the platform registry.
        conn.execute("PRAGMA secure_delete = ON")
        conn.execute("BEGIN IMMEDIATE")
        # Invalidate the old single-admin authentication path; the owner now
        # lives in the platform registry with the preserved hash/salt.
        tables = {
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
        }
        if "sessions" in tables:
            conn.execute("DELETE FROM sessions")
        if "admin" in tables:
            conn.execute("DELETE FROM admin")
        conn.execute(
            "DELETE FROM settings WHERE key LIKE '_qrng%' OR key LIKE '_platform%' "
            "OR key IN ('_csrf_pepper', 'admin_password_set')"
        )
        if "settings" in tables:
            conn.execute(
                "INSERT INTO settings(key, value) VALUES('admin_password_set', '0') "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value"
            )
        rewrite_map = (
            ("tracks", "path"),
            ("retained_files", "path"),
            ("pending_uploads", "temp_path"),
            ("pending_uploads", "cover_temp"),
            ("export_jobs", "archive_path"),
            ("file_holds", "path"),
        )
        for table, column in rewrite_map:
            _rewrite_path_column(conn, table, column, str(old_music), str(new_music))
            _rewrite_path_column(conn, table, column, str(old_covers), str(new_covers))
            _rewrite_path_column(conn, table, column, str(old_exports), str(new_exports))
        # Cover metadata is normally relative; rewrite absolute legacy values.
        for table, columns_ in (
            ("tracks", ("cover_path", "custom_cover_path")),
            ("playlists", ("cover_path",)),
        ):
            table_columns = _table_columns(conn, table)
            for column in columns_:
                if column in table_columns:
                    _rewrite_path_column(
                        conn, table, column, str(old_covers), str(new_covers)
                    )
        conn.commit()
        # Remove deleted key bytes from free pages/WAL as well.
        try:
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        except sqlite3.Error:
            pass
        conn.execute("VACUUM")
        check = conn.execute("PRAGMA integrity_check").fetchone()[0]
        if check != "ok":
            raise MigrationError(f"migrated station database failed integrity check: {check}")
    except BaseException:
        try:
            conn.rollback()
        except sqlite3.Error:
            pass
        raise
    finally:
        conn.close()
    os.chmod(station_db, 0o660)


def _read_existing_platform(paths: Paths, username: str) -> dict | None:
    if not paths.platform_db.exists():
        return None
    _require_no_symlink(paths.platform_db, allow_missing=False)
    try:
        conn = sqlite_snapshot.snapshot_connection(paths.platform_db, timeout=10.0, prefix=".vdmigrate-platform-")
        conn.row_factory = sqlite3.Row
        try:
            tables = {
                row[0]
                for row in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                ).fetchall()
            }
            if "stations" not in tables:
                return {"tables": tables, "owner": None, "station": None}
            station = conn.execute(
                "SELECT * FROM stations WHERE slug = ?", (DEFAULT_SLUG,)
            ).fetchone()
            owner = None
            if "accounts" in tables:
                owner = conn.execute(
                    "SELECT * FROM accounts WHERE username = ?", (username,)
                ).fetchone()
            return {
                "tables": tables,
                "station": dict(station) if station else None,
                "owner": dict(owner) if owner else None,
            }
        finally:
            conn.close()
    except (sqlite3.Error, OSError, ValueError) as exc:
        raise MigrationError(f"platform database is unreadable: {exc}") from exc


def _write_manifest(backup_root: Path, stamp: str, payload: dict) -> Path:
    manifest_dir = backup_root / "v2-migration" / stamp
    manifest_dir.mkdir(parents=True, exist_ok=True)
    os.chmod(manifest_dir, 0o700)
    path = manifest_dir / "manifest.json"
    _write_json(path, payload)
    return path


def _write_json(path: Path, payload: dict) -> None:
    if path.is_symlink():
        raise MigrationError(f"refusing symlink manifest: {path}")
    fd, temp = tempfile.mkstemp(prefix=".manifest-", dir=str(path.parent))
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=2, sort_keys=True)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp, path)
        os.chmod(path, 0o600)
    except BaseException:
        try:
            os.unlink(temp)
        except OSError:
            pass
        raise


def migrate(
    paths: Paths,
    *,
    owner_username: str | None = None,
    station_id: str | None = None,
    port: int | None = None,
    dry_run: bool = False,
    manifest_path: Path | None = None,
) -> dict:
    _require_no_symlink(paths.etc_dir)
    _require_no_symlink(paths.env_file, allow_missing=False)
    if not paths.env_file.is_file():
        raise MigrationError(f"platform/radio env file is missing: {paths.env_file}")
    env = radio_env.load(str(paths.env_file))
    for required in ("VD_PUBLIC_BASE_URL",):
        if not env.get(required):
            raise MigrationError(f"{required} is missing from the radio env")
    username = (
        owner_username
        or os.environ.get("VD_PLATFORM_OWNER_USERNAME")
        or env.get("VD_PLATFORM_OWNER_USERNAME")
        or DEFAULT_OWNER_USERNAME
    )
    if not USERNAME_RE.fullmatch(username):
        raise MigrationError("invalid owner username")

    old_db_present = paths.old_db.exists()
    info = _validate_old_db(paths.old_db) if old_db_present else None
    existing = _read_existing_platform(paths, username)

    # Idempotent complete rerun: platform row exists and old DB has moved.
    if existing and existing.get("station") and not old_db_present:
        station = existing["station"]
        data_dir = Path(str(station["data_dir"]))
        if not (data_dir / "app.db").is_file():
            raise MigrationError(
                "platform station record exists but station database is missing; refusing unsafe rerun"
            )
        if existing.get("owner") is not None and not dry_run:
            # Refresh configs/idempotently ensure layout without changing data.
            station_provision.ensure_station(
                station_id=str(station["id"]),
                slug=str(station["slug"]),
                port=int(station["port"]),
                etc_dir=paths.etc_dir,
                station_root=paths.station_root,
                env_file=paths.env_file,
                name=str(station.get("name") or ""),
                description=str(station.get("description") or ""),
                genre=str(station.get("genre") or ""),
                bitrate=None,
                liquidsoap_source=paths.liquidsoap_source,
                template_path=paths.template_path,
                create_user=paths.prefix is None and os.geteuid() == 0,
                run_systemctl=False,
            )
        normalized_stations = 0
        if not dry_run:
            # Repair station data tree modes (2770 dirs / 0660 files including
            # app.db and WAL/SHM) for every ready station after an idempotent
            # re-run, without touching platform DB/secret or replacing DBs.
            normalized_stations = len(
                station_provision.normalize_existing_stations(
                    station_root=paths.station_root,
                    platform_db=paths.platform_db,
                    create_user=paths.prefix is None and os.geteuid() == 0,
                )
            )
        stored_manifest = ""
        try:
            read_conn = sqlite_snapshot.snapshot_connection(paths.platform_db, timeout=10.0, prefix=".vdmigrate-manifest-")
            try:
                columns = _table_columns(read_conn, "platform_settings")
                if {"key", "value"} <= columns:
                    row = read_conn.execute(
                        "SELECT value FROM platform_settings WHERE key = 'migration_manifest'"
                    ).fetchone()
                    if row and row[0]:
                        stored_manifest = str(row[0])
            finally:
                read_conn.close()
        except (sqlite3.Error, OSError, ValueError):
            pass
        return {
            "status": "already-migrated",
            "station_id": str(station["id"]),
            "slug": str(station["slug"]),
            "port": int(station["port"]),
            "owner_username": username,
            "data_dir": str(station["data_dir"]),
            "desired_state": "preserved",
            "manifest": stored_manifest,
            "normalized_stations": normalized_stations,
        }

    if info is None:
        raise MigrationError("old 1.5.1 station database is missing")
    settings = info["settings"]
    public_base = env.get("VD_PUBLIC_BASE_URL", "")
    station_name = settings.get("station_name", "Vanilla Dream Radio") or "Vanilla Dream Radio"
    description = settings.get("station_description", "")
    genre = settings.get("station_genre", "")
    try:
        old_bitrate = int(settings.get("bitrate", "128") or "128")
    except ValueError:
        old_bitrate = 128
    timezone_name = settings.get("timezone", "Asia/Magadan") or "Asia/Magadan"
    transition = settings.get("default_transition", "after_track") or "after_track"
    desired_state = settings.get("desired_state", "stopped")
    anu_key = _effective_anu_key(settings, env)
    anu_url = env.get("VD_ANU_API_URL", "https://api.quantumnumbers.anu.edu.au")
    lfdr_url = env.get("VD_LFDR_API_URL", "https://lfdr.de/qrng_api/qrng")
    anu_quota = env.get("VD_ANU_MONTHLY_QUOTA", "")

    if existing and existing.get("station"):
        station_row = existing["station"]
        sid = str(station_row["id"])
        if not STATION_ID_RE.fullmatch(sid):
            raise MigrationError("existing platform station id is invalid")
        slug = str(station_row["slug"])
        if slug != DEFAULT_SLUG:
            raise MigrationError("existing station slug conflicts with vanilla-dream")
        data_dir = Path(str(station_row["data_dir"]))
        if str(data_dir) != str(paths.station_root / sid):
            expected = paths.station_root / sid
            if not data_dir.is_absolute() or paths.station_root.resolve() not in data_dir.resolve().parents:
                raise MigrationError("existing station data_dir is outside station root")
        station_port = int(station_row["port"])
    else:
        if station_id is not None:
            sid = station_provision.validate_station_id(station_id)
        else:
            sid = _derive_station_id(paths.old_db, station_name, public_base)
        if not STATION_ID_RE.fullmatch(sid) or len(sid) > 24:
            raise MigrationError("invalid station id")
        slug = DEFAULT_SLUG
        data_dir = paths.station_root / sid
        # Build a temporary read-write connection to choose a free port.
        if port is not None:
            station_provision.validate_port(port)
        if paths.platform_db.exists() and not dry_run:
            tmp_conn = sqlite3.connect(str(paths.platform_db), timeout=10)
            try:
                init_platform_schema(tmp_conn)
                if _port_in_use(tmp_conn, port) if port is not None else False:
                    raise MigrationError(f"station port {port} is already in use")
                station_port = _choose_port(tmp_conn, port)
            finally:
                tmp_conn.close()
        else:
            station_port = port if port is not None else DEFAULT_STATION_PORT
        if station_port is None:
            station_port = DEFAULT_STATION_PORT

    if existing and existing.get("station") and port is not None and int(existing["station"]["port"]) != port:
        raise MigrationError("requested port differs from existing migrated station port")
    if existing and existing.get("station") and station_id is not None and existing["station"]["id"] != station_id:
        raise MigrationError("requested station id differs from existing migrated station id")

    if dry_run:
        return {
            "status": "dry-run",
            "station_id": sid,
            "slug": slug,
            "port": station_port,
            "data_dir": str(data_dir),
            "owner_username": username,
            "old_db": str(paths.old_db),
            "old_music": str(paths.old_music),
            "old_covers": str(paths.old_covers),
            "old_exports": str(paths.old_exports),
            "desired_state": desired_state,
            "counts": info["counts"],
            "txdb_version": info["version"],
            "anu_configured": bool(anu_key),
        }

    # Validate no target conflicts before changing anything.
    _require_no_symlink(paths.station_root)
    _require_no_symlink(paths.backup_dir)
    if (data_dir / "app.db").exists() and old_db_present:
        raise MigrationError(f"station database already exists while old DB still present: {data_dir / 'app.db'}")
    for old_path, new_path in (
        (paths.old_music, data_dir / "music"),
        (paths.old_covers, data_dir / "covers"),
        (paths.old_exports, data_dir / "exports"),
    ):
        if old_path.exists() and new_path.exists():
            if old_path.is_dir() and new_path.is_dir():
                old_children = {item.name for item in old_path.iterdir()}
                new_children = {item.name for item in new_path.iterdir()}
                conflict = old_children & new_children
                if conflict:
                    raise MigrationError(
                        f"migration target conflict in {new_path}: {sorted(conflict)[0]}"
                    )
            else:
                raise MigrationError(f"migration target conflict: {new_path}")

    stamp = _stamp()
    if manifest_path is not None:
        path_stamp = Path(manifest_path).parent.name
        if path_stamp:
            stamp = path_stamp
    backup_root = paths.backup_dir / "pre-v2"
    backup_root.mkdir(parents=True, exist_ok=True)
    os.chmod(backup_root, 0o700)
    old_db_backup = backup_root / f"app-{stamp}.db"
    _sqlite_backup(paths.old_db, old_db_backup)
    platform_secret_file = paths.platform_db.parent / "platform.secret"
    manifest = {
        "version": 1,
        "status": "in-progress",
        "created_at": now_iso(),
        "old_db": str(paths.old_db),
        "old_db_backup": str(old_db_backup),
        "old_music": str(paths.old_music),
        "old_covers": str(paths.old_covers),
        "old_exports": str(paths.old_exports),
        "old_quota": str(paths.old_quota),
        "station_root": str(paths.station_root),
        "station_etc": str(paths.etc_dir / "stations" / sid),
        "station_id": sid,
        "slug": slug,
        "port": station_port,
        "data_dir": str(data_dir),
        "platform_db": str(paths.platform_db),
        "platform_secret": str(platform_secret_file),
        "platform_secret_existed": platform_secret_file.exists(),
        "owner_username": username,
        "env_file": str(paths.env_file),
        "backup_root": str(backup_root),
    }
    if manifest_path is not None:
        manifest_path = Path(manifest_path)
        if manifest_path.is_symlink():
            raise MigrationError(f"refusing symlink manifest: {manifest_path}")
        manifest_path.parent.mkdir(parents=True, exist_ok=True)
        os.chmod(manifest_path.parent, 0o700)
        _write_json(manifest_path, manifest)
    else:
        manifest_path = _write_manifest(paths.backup_dir, stamp, manifest)

    try:
        station_provision.ensure_station_root_parents(paths.station_root)
        data_dir.mkdir(parents=True, exist_ok=True)
        os.chmod(data_dir, 0o2770)
        moved_music = _move_contents(paths.old_music, data_dir / "music")
        moved_covers = _move_contents(paths.old_covers, data_dir / "covers")
        moved_exports = _move_contents(paths.old_exports, data_dir / "exports")

        _prepare_station_db(
            old_db=paths.old_db if old_db_present else data_dir / "app.db",
            station_db=data_dir / "app.db",
            old_music=paths.old_music,
            new_music=data_dir / "music",
            old_covers=paths.old_covers,
            new_covers=data_dir / "covers",
            old_exports=paths.old_exports,
            new_exports=data_dir / "exports",
        )
        if old_db_present:
            for suffix in ("", "-wal", "-shm"):
                candidate = Path(f"{paths.old_db}{suffix}")
                if candidate.exists() and not candidate.is_symlink():
                    candidate.unlink()

        if paths.old_quota.exists() and not paths.old_quota.is_symlink():
            quota_target = data_dir / "qrng-quota.json"
            if not quota_target.exists():
                shutil.copy2(paths.old_quota, quota_target)
                os.chmod(quota_target, 0o660)

        # Platform registry transaction: account, station, ACL and defaults.
        paths.platform_db.parent.mkdir(parents=True, exist_ok=True)
        platform_secret = _load_or_create_platform_secret(paths.platform_db)
        conn = sqlite3.connect(str(paths.platform_db), timeout=15)
        conn.row_factory = sqlite3.Row
        try:
            init_platform_schema(conn)
            conn.execute("BEGIN IMMEDIATE")
            stamp_now = now_iso()
            account_columns = _table_columns(conn, "accounts")
            if "username_lower" in account_columns:
                existing_owner = conn.execute(
                    "SELECT * FROM accounts WHERE username_lower = ?", (username.lower(),)
                ).fetchone()
            else:
                existing_owner = conn.execute(
                    "SELECT * FROM accounts WHERE username = ?", (username,)
                ).fetchone()
            if existing_owner is None:
                account_id = "acc_" + secrets.token_hex(6)
                _insert_adapt(
                    conn,
                    "accounts",
                    {
                        "id": account_id,
                        "username": username,
                        "username_lower": username.lower(),
                        "password_hash": info["password_hash"],
                        "salt": info["salt"],
                        "role": "owner",
                        "can_create": 1,
                        "created_at": stamp_now,
                        "updated_at": stamp_now,
                        "revoked_at": None,
                        "revision": 1,
                    },
                )
            else:
                account_id = str(existing_owner["id"])
                _update_adapt(
                    conn,
                    "accounts",
                    account_id,
                    {
                        "role": "owner",
                        "can_create": 1,
                        "revoked_at": None,
                        "updated_at": stamp_now,
                    },
                )
            existing_station = conn.execute(
                "SELECT * FROM stations WHERE slug = ?", (slug,)
            ).fetchone()
            desired_value = desired_state if desired_state in ("playing", "stopped") else "stopped"
            observed_value = "running" if desired_value == "playing" else "stopped"
            if existing_station is None:
                max_order = conn.execute(
                    "SELECT COALESCE(MAX(order_index), -1) FROM stations"
                ).fetchone()[0]
                _insert_adapt(
                    conn,
                    "stations",
                    {
                        "id": sid,
                        "slug": slug,
                        "name": station_name,
                        "description": description,
                        "genre": genre,
                        "stream_name": None,
                        "icon": DEFAULT_ICON,
                        "color": DEFAULT_COLOR,
                        "visible": 1,
                        "order_index": int(max_order) + 1,
                        "port": station_port,
                        "data_dir": str(data_dir),
                        "created_at": stamp_now,
                        "updated_at": stamp_now,
                        "revision": 1,
                        "deleting": 0,
                        "deleting_started_at": None,
                        "bitrate_override": None,
                        "timezone_override": None,
                        "transition_override": None,
                        "anu_mode": "inherit",
                        "anu_key_encrypted": None,
                        "anu_key_digest": None,
                        "desired_state": desired_value,
                        "observed_state": observed_value,
                        "last_lifecycle_error": None,
                    },
                )
            else:
                if str(existing_station["id"]) != sid:
                    raise MigrationError("platform station already exists with another id")
                _update_adapt(
                    conn,
                    "stations",
                    sid,
                    {"data_dir": str(data_dir), "port": station_port, "updated_at": stamp_now},
                )
            admins_columns = _table_columns(conn, "station_admins")
            link = {"account_id": account_id, "station_id": sid}
            if "granted_at" in admins_columns:
                link["granted_at"] = stamp_now
            if "created_at" in admins_columns:
                link["created_at"] = stamp_now
            _insert_adapt(conn, "station_admins", link, ignore=True)

            global_key_cipher = ""
            if anu_key:
                global_key_cipher = _platform_encrypt(platform_secret, anu_key)
            settings_to_store = [
                ("default_bitrate", str(old_bitrate)),
                ("default_schedule_timezone", timezone_name),
                ("default_transition", transition),
                ("backup_policy", json.dumps({
                    "auto_backups": False,
                    "type": "settings_data",
                    "station_ids": "all",
                    "interval_hours": 24,
                    "retention_keep": 1,
                })),
                ("_csrf_pepper", secrets.token_hex(32)),
                ("migrated_from", "1.5.1"),
                ("migrated_at", stamp_now),
                ("migrated_station_id", sid),
                ("migrated_owner_id", account_id),
                ("migration_manifest", str(manifest_path)),
            ]
            if global_key_cipher:
                settings_to_store.extend(
                    [
                        ("anu_global_key_encrypted", global_key_cipher),
                        ("anu_global_key_digest", _platform_key_digest(anu_key)),
                    ]
                )
            if anu_url and anu_url != "https://api.quantumnumbers.anu.edu.au":
                settings_to_store.append(("anu_api_url", anu_url))
            if lfdr_url and lfdr_url != "https://lfdr.de/qrng_api/qrng":
                settings_to_store.append(("lfdr_api_url", lfdr_url))
            if anu_quota:
                settings_to_store.append(("anu_monthly_quota", str(anu_quota)))
            if env.get("VD_PUBLIC_ORIGINS"):
                settings_to_store.append(("public_origins", env["VD_PUBLIC_ORIGINS"]))
            migrated_primary = _effective_public_primary(settings, env)
            if migrated_primary:
                settings_to_store.append(("public_primary_url", migrated_primary))
            for key, value in settings_to_store:
                _write_platform_setting(conn, key, str(value), overwrite=True)

            # Keep the initial station slug in platform slug history.
            slug_columns = _table_columns(conn, "slug_history")
            if {"slug", "station_id", "first_used_at", "last_used_at"} <= slug_columns:
                conn.execute(
                    "INSERT OR IGNORE INTO slug_history(slug, station_id, first_used_at, last_used_at) "
                    "VALUES(?, ?, ?, ?)",
                    (slug, sid, stamp_now, stamp_now),
                )

            # Preserve the legacy per-key quota counter as platform quota_ledger rows.
            ledger_columns = _table_columns(conn, "quota_ledger")
            if {"key_digest", "month", "used", "updated_at"} <= ledger_columns:
                if paths.old_quota.exists() and not paths.old_quota.is_symlink():
                    try:
                        quota_payload = json.loads(paths.old_quota.read_text(encoding="utf-8"))
                    except (OSError, ValueError):
                        quota_payload = {}
                    buckets = quota_payload.get("buckets") if isinstance(quota_payload, dict) else None
                    month = str(quota_payload.get("month") or "") if isinstance(quota_payload, dict) else ""
                    if isinstance(buckets, dict) and month:
                        for digest, used in buckets.items():
                            if not isinstance(digest, str) or not digest:
                                continue
                            try:
                                used_int = max(0, int(used or 0))
                            except (TypeError, ValueError):
                                continue
                            conn.execute(
                                "INSERT INTO quota_ledger(key_digest, month, used, updated_at) "
                                "VALUES(?, ?, ?, ?) "
                                "ON CONFLICT(key_digest, month) DO UPDATE SET "
                                "used = MAX(quota_ledger.used, excluded.used), "
                                "updated_at = excluded.updated_at",
                                (digest, month, used_int, stamp_now),
                            )
            conn.commit()
        except BaseException:
            try:
                conn.rollback()
            except sqlite3.Error:
                pass
            raise
        finally:
            conn.close()
        os.chmod(paths.platform_db, 0o600)
        _chown_platform_file(paths.platform_db)
        for suffix in ("-wal", "-shm"):
            sidecar = Path(f"{paths.platform_db}{suffix}")
            if sidecar.exists() and not sidecar.is_symlink():
                os.chmod(sidecar, 0o600)
                _chown_platform_file(sidecar)

        # Station runtime files, isolated directory ownership and Icecast mount.
        result = station_provision.ensure_station(
            station_id=sid,
            slug=slug,
            port=station_port,
            etc_dir=paths.etc_dir,
            station_root=paths.station_root,
            env_file=paths.env_file,
            name=station_name,
            description=description,
            genre=genre,
            bitrate=old_bitrate,
            liquidsoap_source=paths.liquidsoap_source,
            template_path=paths.template_path,
            create_user=paths.prefix is None and os.geteuid() == 0,
            run_systemctl=False,
            platform_secret=paths.platform_db.parent / "platform.secret",
        )
        normalized_stations = len(
            station_provision.normalize_existing_stations(
                station_root=paths.station_root,
                platform_db=paths.platform_db,
                create_user=paths.prefix is None and os.geteuid() == 0,
            )
        )
        manifest.update(
            {
                "status": "complete",
                "completed_at": now_iso(),
                "station_user": result["station_user"],
                "moved": {
                    "music": moved_music,
                    "covers": moved_covers,
                    "exports": moved_exports,
                },
                "manifest_path": str(manifest_path),
                "desired_state": desired_state,
                "normalized_stations": normalized_stations,
            }
        )
        _write_json(manifest_path, manifest)
    except BaseException as exc:
        rollback_error = None
        rollback_result = {}
        try:
            rollback_result = rollback_manifest(manifest_path, force=True)
        except BaseException as rollback_exc:  # noqa: BLE001
            rollback_error = str(rollback_exc)
        if rollback_error:
            message = (
                f"migration failed: {exc}; manifest={manifest_path}; "
                f"rollback failed: {rollback_error}"
            )
        else:
            message = (
                f"migration failed: {exc}; manifest={manifest_path}; "
                "rolled back to 1.5.1 layout"
            )
        error = MigrationError(message)
        error.manifest = str(manifest_path)
        error.rollback = rollback_result
        raise error from exc

    return {
        "status": "migrated",
        "station_id": sid,
        "slug": slug,
        "port": station_port,
        "owner_username": username,
        "data_dir": str(data_dir),
        "desired_state": desired_state,
        "manifest": str(manifest_path),
        "old_db_backup": str(old_db_backup),
        "counts": info["counts"],
        "anu_configured": bool(anu_key),
        "public_primary_url": _effective_public_primary(settings, env),
        "normalized_stations": normalized_stations,
    }


def check(paths: Paths, owner_username: str | None = None) -> dict:
    env_values = {}
    if paths.env_file.is_file() and not paths.env_file.is_symlink():
        try:
            env_values = radio_env.load(str(paths.env_file))
        except SystemExit:
            env_values = {}
    username = (
        owner_username
        or os.environ.get("VD_PLATFORM_OWNER_USERNAME")
        or env_values.get("VD_PLATFORM_OWNER_USERNAME")
        or DEFAULT_OWNER_USERNAME
    )
    result: dict = {"env_file": str(paths.env_file), "platform_db": str(paths.platform_db)}
    if paths.env_file.is_file() and not paths.env_file.is_symlink():
        env = radio_env.load(str(paths.env_file))
        result["public_base_url"] = env.get("VD_PUBLIC_BASE_URL", "")
    if paths.old_db.is_file():
        result["old_db"] = (
            _validate_old_db(paths.old_db)["counts"] if paths.old_db.is_file() else None
        )
    else:
        result["old_db"] = None
    existing = _read_existing_platform(paths, username)
    if existing and existing.get("station"):
        result["platform_station"] = {
            "id": existing["station"].get("id"),
            "slug": existing["station"].get("slug"),
            "port": existing["station"].get("port"),
            "data_dir": existing["station"].get("data_dir"),
        }
    if existing and existing.get("owner"):
        result["owner"] = {
            "id": existing["owner"].get("id"),
            "username": existing["owner"].get("username"),
            "role": existing["owner"].get("role"),
        }
    return result


def rollback_manifest(manifest_path: Path, *, force: bool = False) -> dict:
    if manifest_path.is_symlink() or not manifest_path.is_file():
        raise MigrationError("rollback manifest is missing or unsafe")
    payload = json.loads(manifest_path.read_text(encoding="utf-8"))
    if payload.get("status") == "rolled-back":
        return {
            "status": "already-rolled-back",
            "old_db": str(payload.get("old_db", "")),
            "rollback_dir": str(payload.get("rollback_dir", "")),
            "platform_db_preserved": str(
                Path(payload.get("rollback_dir", "")) / "platform.db"
            ),
            "manifest": str(manifest_path),
        }
    if payload.get("status") not in ("complete", "in-progress", "failed"):
        raise MigrationError("rollback manifest has an unknown status")
    platform_db = Path(payload["platform_db"])
    if platform_db.exists():
        _require_no_symlink(platform_db, allow_missing=False)
        conn = sqlite_snapshot.snapshot_connection(platform_db, timeout=10.0, prefix=".vdmigrate-rollback-")
        conn.row_factory = sqlite3.Row
        try:
            tables = {
                row[0]
                for row in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                ).fetchall()
            }
            counts = {}
            for table in (
                "accounts",
                "sessions",
                "invitations",
                "password_reset_tokens",
                "stations",
                "station_admins",
                "backups",
            ):
                if table in tables:
                    counts[table] = int(
                        conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
                    )
            extra = (
                counts.get("accounts", 0) > 1
                or counts.get("stations", 0) > 1
                or counts.get("station_admins", 0) > 1
                or counts.get("sessions", 0) > 0
                or counts.get("invitations", 0) > 0
                or counts.get("password_reset_tokens", 0) > 0
                or counts.get("backups", 0) > 0
            )
        finally:
            conn.close()
        if extra and not force:
            raise MigrationError(
                "rollback refused: platform database contains post-migration data; "
                "re-run with explicit --force only after exporting required data"
            )
    rollback_dir = manifest_path.parent / f"rollback-{_stamp()}"
    rollback_dir.mkdir(parents=True, exist_ok=True)
    os.chmod(rollback_dir, 0o700)
    data_dir = Path(payload["data_dir"])
    old_music = Path(payload["old_music"])
    old_covers = Path(payload["old_covers"])
    old_exports = Path(payload["old_exports"])
    old_db = Path(payload["old_db"])
    backup_db = Path(payload["old_db_backup"])
    if not backup_db.is_file() or backup_db.is_symlink():
        raise MigrationError("old database backup is missing or unsafe")
    # Move migrated media back only when the destination is free.
    for new_root, old_root, label in (
        (data_dir / "music", old_music, "music"),
        (data_dir / "covers", old_covers, "covers"),
        (data_dir / "exports", old_exports, "exports"),
    ):
        if new_root.exists():
            if old_root.exists() and not old_root.is_dir():
                raise MigrationError(f"rollback target {label} is not a directory: {old_root}")
            old_root.mkdir(parents=True, exist_ok=True)
            for child in sorted(new_root.iterdir(), key=lambda item: item.name):
                dest = old_root / child.name
                if dest.exists() and not force:
                    raise MigrationError(f"rollback conflict: {dest}")
                if dest.exists():
                    if dest.is_dir():
                        shutil.rmtree(dest)
                    else:
                        dest.unlink()
                shutil.move(str(child), str(dest))
            try:
                new_root.rmdir()
            except OSError:
                pass
    station_db = data_dir / "app.db"
    if station_db.exists():
        _sqlite_backup(station_db, rollback_dir / "station-app.db")
        if not force:
            os.replace(station_db, rollback_dir / "station-app.db")
        else:
            station_db.unlink()
        for suffix in ("-wal", "-shm"):
            sidecar = Path(f"{station_db}{suffix}")
            if sidecar.exists():
                sidecar.unlink()
    old_db.parent.mkdir(parents=True, exist_ok=True)
    if old_db.exists():
        if not force:
            raise MigrationError(f"old database path is occupied: {old_db}")
        old_db.unlink()
    shutil.copy2(backup_db, old_db)
    os.chmod(old_db, 0o600)
    if os.geteuid() == 0:
        try:
            import grp
            import pwd

            uid = pwd.getpwnam("vdradio").pw_uid
            gid = grp.getgrnam("vdradio").gr_gid
            os.chown(old_db, uid, gid)
        except (KeyError, OSError):
            pass
    if platform_db.exists():
        moved_db = rollback_dir / "platform.db"
        if moved_db.exists():
            moved_db.unlink()
        shutil.move(str(platform_db), str(moved_db))
        for suffix in ("-wal", "-shm"):
            sidecar = Path(f"{platform_db}{suffix}")
            if sidecar.exists():
                shutil.move(str(sidecar), str(rollback_dir / f"platform.db{suffix}"))
    platform_secret = Path(payload.get("platform_secret") or "")
    if (
        platform_secret
        and str(payload.get("platform_secret_existed", True)) in ("False", "false", "0")
        and platform_secret.exists()
        and not platform_secret.is_symlink()
    ):
        try:
            shutil.move(str(platform_secret), str(rollback_dir / "platform.secret"))
        except OSError:
            pass
    station_root = Path(payload.get("station_root", ""))
    station_dir = data_dir
    if station_dir.exists() and station_dir.parent == station_root:
        try:
            if not any(station_dir.iterdir()):
                station_dir.rmdir()
            else:
                shutil.move(str(station_dir), str(rollback_dir / "station-data"))
        except OSError:
            pass
    station_etc = Path(payload.get("station_etc", ""))
    etc_parent = Path(payload.get("env_file", "")).parent / "stations"
    if station_etc.exists() and station_etc.parent == etc_parent:
        shutil.move(str(station_etc), str(rollback_dir / "station-etc"))
    payload.update(
        {
            "status": "rolled-back",
            "rolled_back_at": now_iso(),
            "rollback_dir": str(rollback_dir),
        }
    )
    _write_json(manifest_path, payload)
    return {
        "status": "rolled-back",
        "old_db": str(old_db),
        "rollback_dir": str(rollback_dir),
        "platform_db_preserved": str(rollback_dir / "platform.db"),
    }


def init_fresh(
    *,
    platform_db: Path,
    owner_username: str,
    password_file: Path | None,
) -> dict:
    if not USERNAME_RE.fullmatch(owner_username):
        raise MigrationError("invalid owner username")
    _require_no_symlink(platform_db)
    platform_db.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(platform_db), timeout=15)
    conn.row_factory = sqlite3.Row
    created_owner = False
    try:
        init_platform_schema(conn)
        conn.execute("BEGIN IMMEDIATE")
        existing = conn.execute(
            "SELECT id FROM accounts WHERE username = ?", (owner_username,)
        ).fetchone()
        any_owner = conn.execute(
            "SELECT COUNT(*) FROM accounts WHERE role = 'owner'"
        ).fetchone()[0]
        if existing is None and not any_owner and password_file is not None:
            _require_no_symlink(password_file, allow_missing=False)
            if not password_file.is_file():
                raise MigrationError("admin password file is missing")
            password = password_file.read_text(encoding="utf-8").splitlines()
            password = password[0] if password else ""
            if len(password) < 8:
                raise MigrationError("admin password must contain at least 8 characters")
            salt = secrets.token_bytes(16)
            digest = hashlib.scrypt(
                password.encode("utf-8"),
                salt=salt,
                n=2**14,
                r=8,
                p=1,
                maxmem=64 * 1024 * 1024,
                dklen=32,
            )
            stamp = now_iso()
            _insert_adapt(
                conn,
                "accounts",
                {
                    "id": "acc_" + secrets.token_hex(6),
                    "username": owner_username,
                    "username_lower": owner_username.lower(),
                    "password_hash": digest.hex(),
                    "salt": salt.hex(),
                    "role": "owner",
                    "can_create": 1,
                    "created_at": stamp,
                    "updated_at": stamp,
                    "revision": 1,
                },
            )
            created_owner = True
        elif existing is not None:
            _update_adapt(
                conn,
                "accounts",
                str(existing["id"]),
                {"role": "owner", "can_create": 1, "revoked_at": None},
            )
        # Platform defaults: automatic backups are off by default.
        _write_platform_setting(conn, "default_bitrate", "128")
        _write_platform_setting(conn, "default_schedule_timezone", "Asia/Magadan")
        _write_platform_setting(conn, "default_transition", "after_track")
        _write_platform_setting(conn, "backup_policy", json.dumps({
            "auto_backups": False,
            "type": "settings_data",
            "station_ids": "all",
            "interval_hours": 24,
            "retention_keep": 1,
        }))
        _write_platform_setting(conn, "_csrf_pepper", secrets.token_hex(32))
        conn.commit()
    except BaseException:
        try:
            conn.rollback()
        except sqlite3.Error:
            pass
        raise
    finally:
        conn.close()
    os.chmod(platform_db, 0o600)
    _chown_platform_file(platform_db)
    _load_or_create_platform_secret(platform_db)
    return {
        "status": "initialized",
        "platform_db": str(platform_db),
        "owner_username": owner_username,
        "owner_created": created_owner,
    }


def _paths_from_args(args) -> Paths:
    paths = Paths(Path(args.prefix) if getattr(args, "prefix", None) else None)
    if getattr(args, "env_file", None):
        paths.env_file = Path(args.env_file)
        paths.etc_dir = paths.env_file.parent
    if getattr(args, "old_db", None):
        paths.old_db = Path(args.old_db)
        paths.state_dir = paths.old_db.parent
        if not getattr(args, "platform_db", None):
            paths.platform_db = paths.state_dir / "platform.db"
        if not getattr(args, "old_exports", None):
            paths.old_exports = paths.state_dir / "exports"
        if not getattr(args, "old_quota", None):
            paths.old_quota = paths.state_dir / "qrng-quota.json"
    if getattr(args, "platform_db", None):
        paths.platform_db = Path(args.platform_db)
    if getattr(args, "station_root", None):
        paths.station_root = Path(args.station_root)
    if getattr(args, "old_music", None):
        paths.old_music = Path(args.old_music)
    if getattr(args, "old_covers", None):
        paths.old_covers = Path(args.old_covers)
    if getattr(args, "old_exports", None):
        paths.old_exports = Path(args.old_exports)
    if getattr(args, "old_quota", None):
        paths.old_quota = Path(args.old_quota)
    if getattr(args, "backup_dir", None):
        paths.backup_dir = Path(args.backup_dir)
    if getattr(args, "liquidsoap_source", None):
        paths.liquidsoap_source = Path(args.liquidsoap_source)
    if getattr(args, "template", None):
        paths.template_path = Path(args.template)
    return paths


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    migrate_parser = sub.add_parser("migrate")
    migrate_parser.add_argument("--prefix")
    migrate_parser.add_argument("--env-file")
    migrate_parser.add_argument("--old-db")
    migrate_parser.add_argument("--old-music")
    migrate_parser.add_argument("--old-covers")
    migrate_parser.add_argument("--old-exports")
    migrate_parser.add_argument("--old-quota")
    migrate_parser.add_argument("--platform-db")
    migrate_parser.add_argument("--station-root")
    migrate_parser.add_argument("--backup-dir")
    migrate_parser.add_argument("--liquidsoap-source")
    migrate_parser.add_argument("--template")
    migrate_parser.add_argument("--owner-username")
    migrate_parser.add_argument("--station-id")
    migrate_parser.add_argument("--port", type=int)
    migrate_parser.add_argument("--dry-run", action="store_true")
    migrate_parser.add_argument("--manifest-path")
    check_parser = sub.add_parser("check")
    check_parser.add_argument("--prefix")
    check_parser.add_argument("--env-file")
    check_parser.add_argument("--old-db")
    check_parser.add_argument("--platform-db")
    check_parser.add_argument("--owner-username")
    rollback_parser = sub.add_parser("rollback-manifest")
    rollback_parser.add_argument("manifest")
    rollback_parser.add_argument("--force", action="store_true")
    init_parser = sub.add_parser("init-fresh")
    init_parser.add_argument("--platform-db", required=True)
    init_parser.add_argument("--owner-username", default=DEFAULT_OWNER_USERNAME)
    init_parser.add_argument("--admin-password-file")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        if args.command == "migrate":
            result = migrate(
                _paths_from_args(args),
                owner_username=args.owner_username,
                station_id=args.station_id,
                port=args.port,
                dry_run=args.dry_run,
                manifest_path=Path(args.manifest_path) if args.manifest_path else None,
            )
        elif args.command == "check":
            result = check(_paths_from_args(args), args.owner_username)
        elif args.command == "rollback-manifest":
            result = rollback_manifest(Path(args.manifest), force=args.force)
        elif args.command == "init-fresh":
            result = init_fresh(
                platform_db=Path(args.platform_db),
                owner_username=args.owner_username,
                password_file=Path(args.admin_password_file)
                if args.admin_password_file
                else None,
            )
        else:
            return 2
    except MigrationError as exc:
        print(f"migration error: {exc}", file=sys.stderr)
        manifest = getattr(exc, "manifest", "")
        if manifest:
            print(json.dumps({
                "status": "failed",
                "manifest": manifest,
                "error": str(exc),
            }, ensure_ascii=False, sort_keys=True))
        return 1
    except Exception as exc:  # noqa: BLE001 - CLI boundary
        print(f"migration failed: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
