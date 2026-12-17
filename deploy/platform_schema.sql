-- Vanilla Dream Radio 2.0.0 platform registry schema.
-- Mirrors backend/app/platform/db.py SCHEMA so deploy/migrate_v2.py can
-- initialize a fresh registry without importing runtime dependencies.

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

