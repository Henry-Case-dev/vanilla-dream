"""Platform registry SQLite schema and idempotent migrations."""

from __future__ import annotations

import json
import os
import secrets
import sqlite3
import stat
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator
from urllib.parse import quote

from .constants import DEFAULT_BACKUP_POLICY, DEFAULT_DEFINITIONS

SCHEMA_VERSION = 1

SCHEMA = """
CREATE TABLE IF NOT EXISTS accounts (
    id TEXT PRIMARY KEY,
    username TEXT NOT NULL,
    username_lower TEXT NOT NULL UNIQUE,
    password_hash TEXT NOT NULL,
    salt TEXT NOT NULL,
    role TEXT NOT NULL CHECK(role IN ('owner', 'admin')),
    can_create INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    revoked_at TEXT,
    revision INTEGER NOT NULL DEFAULT 1
);

CREATE TABLE IF NOT EXISTS sessions (
    id TEXT PRIMARY KEY,
    account_id TEXT NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
    token_hash TEXT NOT NULL UNIQUE,
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    last_seen TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_sessions_account ON sessions(account_id);

CREATE TABLE IF NOT EXISTS invitations (
    id TEXT PRIMARY KEY,
    token_hash TEXT NOT NULL UNIQUE,
    created_by TEXT NOT NULL,
    station_ids TEXT NOT NULL DEFAULT '[]',
    can_create INTEGER NOT NULL DEFAULT 0,
    ttl_hours INTEGER NOT NULL DEFAULT 72,
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    accepted_at TEXT,
    accepted_by TEXT,
    revoked_at TEXT
);

CREATE TABLE IF NOT EXISTS password_reset_tokens (
    id TEXT PRIMARY KEY,
    token_hash TEXT NOT NULL UNIQUE,
    account_id TEXT NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
    created_by TEXT,
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    used_at TEXT,
    revoked_at TEXT
);

CREATE TABLE IF NOT EXISTS stations (
    id TEXT PRIMARY KEY,
    slug TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    genre TEXT NOT NULL DEFAULT '',
    stream_name TEXT,
    icon TEXT NOT NULL,
    color TEXT NOT NULL,
    visible INTEGER NOT NULL DEFAULT 1,
    order_index INTEGER NOT NULL,
    port INTEGER NOT NULL UNIQUE,
    data_dir TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    revision INTEGER NOT NULL DEFAULT 1,
    deleting INTEGER NOT NULL DEFAULT 0,
    deleting_started_at TEXT,
    deleting_error_id TEXT,
    provision_state TEXT NOT NULL DEFAULT 'ready',
    provision_error_id TEXT,
    provision_started_at TEXT,
    provision_fence INTEGER NOT NULL DEFAULT 0,
    create_account_id TEXT,
    create_idempotency_key TEXT,
    create_request_hash TEXT,
    create_reservation_owner TEXT,
    bitrate_override INTEGER,
    timezone_override TEXT,
    transition_override TEXT,
    anu_mode TEXT NOT NULL DEFAULT 'inherit' CHECK(anu_mode IN ('inherit', 'own')),
    anu_key_encrypted TEXT,
    anu_key_digest TEXT,
    desired_state TEXT NOT NULL DEFAULT 'stopped'
        CHECK(desired_state IN ('playing', 'stopped')),
    observed_state TEXT NOT NULL DEFAULT 'stopped',
    last_lifecycle_error TEXT,
    maintenance INTEGER NOT NULL DEFAULT 0,
    maintenance_since TEXT,
    maintenance_reason TEXT,
    acoustid_user_key_encrypted TEXT,
    enrichment_auto_enabled INTEGER NOT NULL DEFAULT 1,
    enrichment_audio_enabled INTEGER NOT NULL DEFAULT 1,
    enrichment_inherit_key INTEGER NOT NULL DEFAULT 1,
    enrichment_config_epoch INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS station_admins (
    account_id TEXT NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
    station_id TEXT NOT NULL REFERENCES stations(id) ON DELETE CASCADE,
    granted_at TEXT NOT NULL,
    PRIMARY KEY (account_id, station_id)
);
CREATE INDEX IF NOT EXISTS idx_station_admins_station ON station_admins(station_id);

CREATE TABLE IF NOT EXISTS platform_settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS backups (
    id TEXT PRIMARY KEY,
    station_id TEXT NOT NULL,
    type TEXT NOT NULL CHECK(type IN ('settings_data', 'full')),
    trigger_type TEXT NOT NULL DEFAULT 'manual'
        CHECK(trigger_type IN ('manual', 'auto')),
    state TEXT NOT NULL DEFAULT 'queued',
    cancel_requested INTEGER NOT NULL DEFAULT 0,
    file_name TEXT,
    size_bytes INTEGER NOT NULL DEFAULT 0,
    estimate_bytes INTEGER NOT NULL DEFAULT 0,
    created_by TEXT,
    created_at TEXT NOT NULL,
    started_at TEXT,
    finished_at TEXT,
    error TEXT,
    restored_at TEXT,
    verified INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_backups_station ON backups(station_id, type, state);

CREATE TABLE IF NOT EXISTS quota_ledger (
    key_digest TEXT NOT NULL,
    month TEXT NOT NULL,
    used INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (key_digest, month)
);

CREATE TABLE IF NOT EXISTS slug_history (
    slug TEXT PRIMARY KEY,
    station_id TEXT NOT NULL,
    first_used_at TEXT NOT NULL,
    last_used_at TEXT NOT NULL,
    released_at TEXT,
    previous_station_id TEXT,
    previous_last_used_at TEXT,
    previous_released_at TEXT
);

CREATE TABLE IF NOT EXISTS disk_reservations (
    owner_id TEXT PRIMARY KEY,
    station_id TEXT,
    kind TEXT NOT NULL DEFAULT 'station',
    reserved_bytes INTEGER NOT NULL DEFAULT 0 CHECK(reserved_bytes >= 0),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_disk_reservations_station
    ON disk_reservations(station_id);

CREATE TABLE IF NOT EXISTS station_anu_state (
    station_id TEXT PRIMARY KEY REFERENCES stations(id) ON DELETE CASCADE,
    last_used_source TEXT,
    last_used_at TEXT
);

CREATE TABLE IF NOT EXISTS idempotency_keys (
    scope TEXT NOT NULL,
    idempotency_key TEXT NOT NULL,
    account_id TEXT NOT NULL,
    request_hash TEXT NOT NULL,
    status_code INTEGER NOT NULL,
    response_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    PRIMARY KEY (scope, idempotency_key, account_id)
);

CREATE TABLE IF NOT EXISTS audit_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    at TEXT NOT NULL,
    actor_id TEXT,
    action TEXT NOT NULL,
    station_id TEXT,
    details TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS platform_operations (
    id TEXT PRIMARY KEY,
    scope TEXT NOT NULL,
    action TEXT,
    station_id TEXT,
    status TEXT NOT NULL DEFAULT 'queued'
        CHECK(status IN ('queued', 'running', 'completed', 'failed')),
    started_at TEXT,
    finished_at TEXT,
    current_step TEXT,
    error_id TEXT,
    error TEXT,
    affected_stations TEXT NOT NULL DEFAULT '[]',
    result_stations TEXT,
    created_by TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    dispatch_attempts INTEGER NOT NULL DEFAULT 0,
    last_dispatch_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_platform_operations_scope_status
    ON platform_operations(scope, status, created_at);
"""


def _restrict_mode(path: Path, mode: int) -> None:
    try:
        if stat.S_IMODE(path.stat().st_mode) == mode:
            return
        path.chmod(mode)
    except OSError:
        return


def enforce_permissions(settings) -> None:
    if os.name != "posix":
        return
    _restrict_mode(Path(settings.db_path).parent, 0o750)
    for suffix in ("", "-wal", "-shm"):
        _restrict_mode(Path(f"{settings.db_path}{suffix}"), 0o600)


def read_only_connection(source: Path, *, timeout: float = 5.0) -> sqlite3.Connection:
    """Open a read-only SQLite source without creating WAL/SHM sidecars.

    Existing WAL/SHM sidecar pair (an active writer) is opened with
    ``mode=ro``. A checkpointed/closed WAL database has no sidecars and is
    opened with ``mode=ro&immutable=1`` so read-only previews never create
    gateway/root-owned files in the station directory or next to platform.db.
    Partial, symlinked, non-regular or rollback-journal states fail closed.
    """

    path = Path(source)
    if path.is_symlink() or not path.is_file():
        raise ValueError(f"database is missing or unsafe: {path}")
    wal = path.with_name(path.name + "-wal")
    shm = path.with_name(path.name + "-shm")
    journal = path.with_name(path.name + "-journal")
    wal_present = wal.exists() or wal.is_symlink()
    shm_present = shm.exists() or shm.is_symlink()
    encoded = quote(str(path), safe="/")
    if wal_present or shm_present:
        if (
            not (wal_present and shm_present)
            or wal.is_symlink()
            or shm.is_symlink()
            or not wal.is_file()
            or not shm.is_file()
        ):
            raise ValueError(f"incomplete WAL sidecar state for {path}")
        return sqlite3.connect(f"file:{encoded}?mode=ro", uri=True, timeout=timeout)
    if journal.exists() or journal.is_symlink():
        raise ValueError(f"rollback journal is present for {path}")
    return sqlite3.connect(
        f"file:{encoded}?mode=ro&immutable=1", uri=True, timeout=timeout
    )


def open_db(settings) -> sqlite3.Connection:
    db_path = Path(settings.db_path)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path), timeout=10.0, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA busy_timeout = 10000")
    conn.execute("PRAGMA synchronous = NORMAL")
    enforce_permissions(settings)
    return conn


def _columns(conn: sqlite3.Connection, table: str) -> set[str]:
    return {str(row["name"]) for row in conn.execute(f"PRAGMA table_info({table})").fetchall()}


def _migrate_locked(conn: sqlite3.Connection) -> None:
    # Future additive migrations land here; every statement must be idempotent.
    station_columns = _columns(conn, "stations")
    additions = {
        "deleting": "INTEGER NOT NULL DEFAULT 0",
        "deleting_started_at": "TEXT",
        "deleting_error_id": "TEXT",
        "provision_state": "TEXT NOT NULL DEFAULT 'ready'",
        "provision_error_id": "TEXT",
        "provision_started_at": "TEXT",
        "provision_fence": "INTEGER NOT NULL DEFAULT 0",
        "create_account_id": "TEXT",
        "create_idempotency_key": "TEXT",
        "create_request_hash": "TEXT",
        "create_reservation_owner": "TEXT",
        "bitrate_override": "INTEGER",
        "timezone_override": "TEXT",
        "transition_override": "TEXT",
        "anu_mode": "TEXT NOT NULL DEFAULT 'inherit'",
        "anu_key_encrypted": "TEXT",
        "anu_key_digest": "TEXT",
        "desired_state": "TEXT NOT NULL DEFAULT 'stopped'",
        "observed_state": "TEXT NOT NULL DEFAULT 'stopped'",
        "last_lifecycle_error": "TEXT",
        "maintenance": "INTEGER NOT NULL DEFAULT 0",
        "maintenance_since": "TEXT",
        "maintenance_reason": "TEXT",
        "acoustid_user_key_encrypted": "TEXT",
        "enrichment_auto_enabled": "INTEGER NOT NULL DEFAULT 1",
        "enrichment_audio_enabled": "INTEGER NOT NULL DEFAULT 1",
        "enrichment_inherit_key": "INTEGER NOT NULL DEFAULT 1",
        "enrichment_config_epoch": "INTEGER NOT NULL DEFAULT 0",
    }
    for name, ddl in additions.items():
        if name not in station_columns:
            conn.execute(f"ALTER TABLE stations ADD COLUMN {name} {ddl}")
    slug_columns = _columns(conn, "slug_history")
    slug_additions = {
        "previous_station_id": "TEXT",
        "previous_last_used_at": "TEXT",
        "previous_released_at": "TEXT",
    }
    for name, ddl in slug_additions.items():
        if name not in slug_columns:
            conn.execute(f"ALTER TABLE slug_history ADD COLUMN {name} {ddl}")
    ops_columns = _columns(conn, "platform_operations")
    ops_additions = {
        "dispatch_attempts": "INTEGER NOT NULL DEFAULT 0",
        "last_dispatch_at": "TEXT",
    }
    for name, ddl in ops_additions.items():
        if name not in ops_columns:
            conn.execute(f"ALTER TABLE platform_operations ADD COLUMN {name} {ddl}")
    # Legacy ``revoked_at`` accounts are blocked accounts now: keep the row and
    # its saved assignments, but make sure no session or pending reset token
    # survives. Idempotent; never deletes historical accounts automatically.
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


def init_db(settings) -> None:
    settings.ensure_directories()
    conn = open_db(settings)
    try:
        previous_version = int(conn.execute("PRAGMA user_version").fetchone()[0] or 0)
        conn.executescript(SCHEMA)
        started = not conn.in_transaction
        if started:
            conn.execute("BEGIN IMMEDIATE")
        try:
            _migrate_locked(conn)
            # Backfill current slugs once so renames/deletes always retain
            # history even for stations created before slug_history existed.
            conn.execute(
                "INSERT OR IGNORE INTO slug_history(slug, station_id, first_used_at, last_used_at) "
                "SELECT slug, id, COALESCE(created_at, ''), COALESCE(updated_at, created_at, '') "
                "FROM stations"
            )
            if previous_version < SCHEMA_VERSION:
                conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
            if started:
                conn.commit()
        except BaseException:
            if started:
                conn.rollback()
            raise
    finally:
        conn.close()


@contextmanager
def transaction(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    """Serialized write transaction (BEGIN IMMEDIATE)."""

    started = not conn.in_transaction
    if started:
        conn.execute("BEGIN IMMEDIATE")
    try:
        yield conn
        if started:
            conn.commit()
    except BaseException:
        if started:
            conn.rollback()
        raise


def get_setting(conn: sqlite3.Connection, key: str, default: str | None = None) -> str | None:
    row = conn.execute(
        "SELECT value FROM platform_settings WHERE key = ?", (key,)
    ).fetchone()
    if row is None:
        return default
    return str(row["value"])


def set_setting(
    conn: sqlite3.Connection, key: str, value: str, now_iso: str
) -> None:
    conn.execute(
        "INSERT INTO platform_settings(key, value, updated_at) VALUES(?, ?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at",
        (key, value, now_iso),
    )


def delete_setting(conn: sqlite3.Connection, key: str) -> None:
    conn.execute("DELETE FROM platform_settings WHERE key = ?", (key,))


def get_json_setting(conn: sqlite3.Connection, key: str, default: Any = None) -> Any:
    raw = get_setting(conn, key)
    if raw is None:
        return default
    try:
        return json.loads(raw)
    except (TypeError, ValueError):
        return default


def seed_defaults(conn: sqlite3.Connection, now_iso: str, seed_global_anu: bool = False) -> None:
    for key, value in DEFAULT_DEFINITIONS.items():
        conn.execute(
            "INSERT INTO platform_settings(key, value, updated_at) VALUES(?, ?, ?) "
            "ON CONFLICT(key) DO NOTHING",
            (key, value, now_iso),
        )
    conn.execute(
        "INSERT INTO platform_settings(key, value, updated_at) VALUES(?, ?, ?) "
        "ON CONFLICT(key) DO NOTHING",
        ("backup_policy", json.dumps(DEFAULT_BACKUP_POLICY), now_iso),
    )
    conn.execute(
        "INSERT INTO platform_settings(key, value, updated_at) VALUES(?, ?, ?) "
        "ON CONFLICT(key) DO NOTHING",
        ("_csrf_pepper", secrets.token_hex(32), now_iso),
    )
    conn.execute(
        "INSERT INTO platform_settings(key, value, updated_at) VALUES(?, ?, ?) "
        "ON CONFLICT(key) DO NOTHING",
        ("defaults_revision", "1", now_iso),
    )


def ensure_csrf_pepper(conn: sqlite3.Connection, now_iso: str) -> str:
    pepper = get_setting(conn, "_csrf_pepper")
    if not pepper:
        pepper = secrets.token_hex(32)
        set_setting(conn, "_csrf_pepper", pepper, now_iso)
        conn.commit()
    return pepper


def log_audit(
    conn: sqlite3.Connection,
    now_iso: str,
    actor_id: str | None,
    action: str,
    station_id: str | None = None,
    details: dict | None = None,
) -> None:
    safe_details = details or {}
    conn.execute(
        "INSERT INTO audit_log(at, actor_id, action, station_id, details) VALUES(?, ?, ?, ?, ?)",
        (now_iso, actor_id, action, station_id, json.dumps(safe_details, ensure_ascii=False)),
    )
