"""Schema migration, backup compatibility and deployment config checks for enrichment."""

from __future__ import annotations

import importlib.util
import json
import sqlite3
import subprocess
import sys
from pathlib import Path

from app import db
from app.enrichment import providers, store
from app.enrichment.runtime import EnrichmentManager

ROOT = Path(__file__).resolve().parents[2]
DEPLOY = ROOT / "deploy"


def test_station_schema_v8_to_v9_additive_no_track_changes(settings):
    db.init_db(settings)
    conn = db.open_db(settings)
    try:
        conn.execute(
            "INSERT INTO tracks(id, sha256, path, ext, title, artist, cover_path, created_at, updated_at) "
            "VALUES('t1', 'sha', 't1.mp3', '.mp3', 'Title', 'Artist', 'cover.jpg', '2020-01-01T00:00:00Z', '2020-01-02T00:00:00Z')"
        )
        for table in (
            "enrichment_state",
            "enrichment_jobs",
            "enrichment_proposals",
            "enrichment_candidates",
            "enrichment_decisions",
            "enrichment_undo",
        ):
            conn.execute(f"DROP TABLE {table}")
        conn.execute("PRAGMA user_version = 8")
        conn.commit()
        before = dict(conn.execute("SELECT * FROM tracks WHERE id='t1'").fetchone())
    finally:
        conn.close()
    db.init_db(settings)
    conn = db.open_db(settings)
    try:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == db.SCHEMA_VERSION == 9
        tables = {
            row[0]
            for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }
        assert {
            "enrichment_state",
            "enrichment_jobs",
            "enrichment_proposals",
            "enrichment_candidates",
            "enrichment_decisions",
            "enrichment_undo",
        } <= tables
        after = dict(conn.execute("SELECT * FROM tracks WHERE id='t1'").fetchone())
        assert after == before
        # Lazy state: migration does not create enrichment rows for existing tracks.
        assert conn.execute("SELECT COUNT(*) FROM enrichment_state").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM enrichment_jobs").fetchone()[0] == 0
    finally:
        conn.close()


def test_platform_schema_adds_enrichment_columns_idempotently(tmp_path):
    from app.platform import db as platform_db
    from app.platform.config import PlatformSettings

    settings = PlatformSettings(
        db_path=tmp_path / "platform.db",
        data_dir=tmp_path / "stations",
        backups_dir=tmp_path / "backups",
        frontend_dist=tmp_path / "frontend",
        log_dir=tmp_path / "logs",
        public_base_url="https://radio.example.test",
        public_origins=("https://radio.example.test",),
        public_http_base_url="",
        secure_cookies=False,
        internal_token="token",
        station_port_start=8201,
        runtime_command="/bin/true",
        station_backend_host="127.0.0.1",
        icecast_base_url="http://icecast.test",
        icecast_stats_url="http://icecast.test/status-json.xsl",
        icecast_admin_user="admin",
        icecast_admin_password="",
        min_free_bytes=0,
        lfdr_api_url="",
        backup_scheduler_enabled=False,
    )
    platform_db.init_db(settings)
    conn = platform_db.open_db(settings)
    try:
        for column in (
            "acoustid_user_key_encrypted",
            "enrichment_auto_enabled",
            "enrichment_audio_enabled",
            "enrichment_inherit_key",
            "enrichment_config_epoch",
        ):
            conn.execute(f"ALTER TABLE stations DROP COLUMN {column}")
        conn.commit()
    finally:
        conn.close()
    # Both runtime init_db and deploy/migrate_v2 init_platform_schema add columns.
    platform_db.init_db(settings)
    conn = platform_db.open_db(settings)
    try:
        info = {
            row[1]: row for row in conn.execute("PRAGMA table_info(stations)").fetchall()
        }
        assert {
            "acoustid_user_key_encrypted",
            "enrichment_auto_enabled",
            "enrichment_audio_enabled",
            "enrichment_inherit_key",
            "enrichment_config_epoch",
        } <= set(info)
        # New and migrated station rows default to enrichment enabled with
        # shared-key inheritance allowed and no confirmation column/gate.
        for column in (
            "enrichment_auto_enabled",
            "enrichment_audio_enabled",
            "enrichment_inherit_key",
        ):
            assert str(info[column][4]) == "1"
    finally:
        conn.close()
    migrate_path = DEPLOY / "migrate_v2.py"
    spec = importlib.util.spec_from_file_location("migrate_enrichment_test", migrate_path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    try:
        conn.executescript((DEPLOY / "platform_schema.sql").read_text(encoding="utf-8"))
        # Simulate legacy registry missing additive station columns with an
        # existing station row; migrated rows must get enabled defaults.
        conn.execute("DROP TABLE stations")
        conn.execute(
            "CREATE TABLE stations (id TEXT PRIMARY KEY, slug TEXT UNIQUE, name TEXT, description TEXT, "
            "genre TEXT, stream_name TEXT, icon TEXT, color TEXT, visible INTEGER, order_index INTEGER, "
            "port INTEGER UNIQUE, data_dir TEXT, created_at TEXT, updated_at TEXT, revision INTEGER)"
        )
        conn.execute(
            "INSERT INTO stations(id, slug, name, icon, color, order_index, port, data_dir, created_at, updated_at, revision) "
            "VALUES('st_legacy', 'legacy', 'Legacy', '', '', 0, 8201, '/tmp/legacy', '2020-01-01', '2020-01-01', 1)"
        )
        conn.commit()
        module.init_platform_schema(conn)
        cols = {row[1] for row in conn.execute("PRAGMA table_info(stations)").fetchall()}
        assert "enrichment_auto_enabled" in cols and "acoustid_user_key_encrypted" in cols
        legacy_row = conn.execute(
            "SELECT enrichment_auto_enabled, enrichment_audio_enabled, "
            "enrichment_inherit_key, enrichment_config_epoch, acoustid_user_key_encrypted "
            "FROM stations WHERE id='st_legacy'"
        ).fetchone()
        assert tuple(legacy_row) == (1, 1, 1, 0, None)
        module.init_platform_schema(conn)
    finally:
        conn.close()


def test_backup_sanitize_keeps_enrichment_tables_and_removes_platform_state_keys(tmp_path):
    source = tmp_path / "source.db"
    conn = sqlite3.connect(str(source))
    try:
        conn.executescript(
            """
            CREATE TABLE settings(key TEXT PRIMARY KEY, value TEXT NOT NULL);
            CREATE TABLE enrichment_state(track_id TEXT PRIMARY KEY, provenance TEXT);
            CREATE TABLE enrichment_proposals(id TEXT PRIMARY KEY, state TEXT);
            INSERT INTO settings VALUES('station_name','Radio');
            INSERT INTO settings VALUES('_platform_enrichment_config','{}');
            INSERT INTO settings VALUES('enrichment_own_key_encrypted','v1:token');
            INSERT INTO enrichment_state VALUES('t1','{"title":"filename"}');
            INSERT INTO enrichment_proposals VALUES('p1','open');
            """
        )
        conn.commit()
    finally:
        conn.close()
    from app.platform import backups

    destination = tmp_path / "sanitized.db"
    backups._sanitize_station_db(source, destination)
    conn = sqlite3.connect(str(destination))
    try:
        tables = {
            row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }
        assert {"enrichment_state", "enrichment_proposals"} <= tables
        assert conn.execute("SELECT COUNT(*) FROM enrichment_proposals").fetchone()[0] == 1
        settings_keys = {row[0] for row in conn.execute("SELECT key FROM settings").fetchall()}
        assert "station_name" in settings_keys
        assert "_platform_enrichment_config" not in settings_keys
        assert "enrichment_own_key_encrypted" not in settings_keys
    finally:
        conn.close()


def test_deploy_installs_fpcalc_and_env_sample_has_placeholders_only():
    install = (DEPLOY / "install.sh").read_text(encoding="utf-8")
    update = (DEPLOY / "update.sh").read_text(encoding="utf-8")
    stationctl = (DEPLOY / "stationctl.sh").read_text(encoding="utf-8")
    env_example = (ROOT / ".env.example").read_text(encoding="utf-8")
    assert "libchromaprint-tools" in install
    assert "ensure_fpcalc_package" in update and "libchromaprint-tools" in update
    assert "ensure_fpcalc_available" in stationctl and "libchromaprint-tools" in stationctl
    assert "VD_ACOUSTID_APP_KEY=" in env_example
    assert "VD_ACOUSTID_USER_KEY" in env_example
    assert "VD_ACOUSTID_INHERITANCE_CONFIRMED" not in env_example
    # No provider secret value is bundled in repository config or deployment code.
    for text in (install, update, stationctl, env_example):
        assert "VD_ACOUSTID_APP_KEY=GJ" not in text
        assert "ACOUSTID_APP_KEY=GJ" not in text
    # platform_env preserves an operator-provided key and adds confirmed=0.
    env_file = DEPLOY / "platform_env.py"
    script = DEPLOY / "platform_env.py"
    # Run via import to avoid subprocess env differences.
    spec = importlib.util.spec_from_file_location("platform_env_enrichment_test", env_file)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    import tempfile

    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / "env"
        path.write_text(
            "VD_ACOUSTID_APP_KEY=operator-fake-app\n"
            "VD_ACOUSTID_USER_KEY=operator-fake-user\n"
            "VD_ACOUSTID_INHERITANCE_CONFIRMED=0\n"
            "VD_INTERNAL_TOKEN=legacy-token\n",
            encoding="utf-8",
        )
        fields = module.ensure_env(path)
        assert fields["VD_ACOUSTID_APP_KEY"] == "operator-fake-app"
        assert fields["VD_ACOUSTID_USER_KEY"] == "operator-fake-user"
        # Deprecated key is no longer added by defaults and an existing
        # operator line is preserved rather than rewritten.
        text = path.read_text(encoding="utf-8")
        assert "operator-fake-app" in text
        assert "operator-fake-user" in text
        assert "VD_ACOUSTID_INHERITANCE_CONFIRMED=0" in text
        # Fresh env file gets no confirmation gate default.
        fresh = Path(directory) / "fresh-env"
        fresh_fields = module.ensure_env(fresh)
        assert "VD_ACOUSTID_INHERITANCE_CONFIRMED" not in fresh_fields
        fresh_text = fresh.read_text(encoding="utf-8")
        assert "VD_ACOUSTID_INHERITANCE_CONFIRMED" not in fresh_text
        assert "VD_ACOUSTID_APP_KEY=" in fresh_text


def test_station_platform_mode_uses_injected_credentials_and_invalidates_epoch(env, admin):
    import dataclasses

    from tests.test_media_enrichment_backend import (
        FakeTransport,
        configure_enrichment,
        drain,
        json_response,
        mb_recording,
        rows,
        upload,
    )

    manager = env.app.state.enrichment
    transport = FakeTransport()
    transport.add(
        "GET",
        "https://musicbrainz.org/ws/2/recording?query=",
        json_response({"recordings": [mb_recording(title="Song (Live)", artist="Artist")]}),
    )
    transport.add(
        "GET",
        "https://coverartarchive.org/release/rel-1/front-500",
        json_response({"error": "no"}, status=404),
    )
    manager.transport = transport
    from app.enrichment.providers import RateLimiter

    limiter = RateLimiter(monotonic=lambda: 1.0)
    limiter.intervals = {k: 0.0 for k in limiter.intervals}
    manager.rate_limiter = limiter
    manager.settings = dataclasses.replace(
        env.settings,
        platform_mode=True,
        station_id="st_0123456789ab",
        platform_internal_token="station-token",
        platform_base_url="http://platform.invalid",
    )
    calls = []

    def fetcher(config):
        calls.append(config.config_epoch)
        return {
            "ok": True,
            "config_epoch": config.config_epoch,
            "app_key": "app-fake",
            "user_key": "inherited-fake",
            "key_source": "inherited",
            "global_auto_enabled": True,
            "global_audio_enabled": True,
            "station_auto_enabled": True,
            "station_audio_enabled": True,
            "inherit_global": True,
            "inheritance_confirmed": True,
            "global_user_key_configured": True,
            "own_key_configured": False,
            "inheritance_effective": True,
            "audio_recognition_enabled": True,
        }

    manager.credentials_fetcher = fetcher
    now = env.clock.now()
    conn = db.open_db(env.settings)
    try:
        manager.apply_platform_payload(
            conn,
            {
                "config_epoch": "5:0",
                "station_auto_enabled": True,
                "station_audio_enabled": True,
                "station_inherit_key": True,
                "global_auto_enabled": True,
                "global_audio_enabled": True,
                "inherit_global": True,
                "inheritance_confirmed": True,
                "global_user_key_configured": True,
                "own_key_configured": False,
                "key_source": "none",
                "app_key_configured": True,
                "audio_available": True,
            },
            now,
            settings=manager.settings,
        )
        config = manager.resolve_config(conn, manager.settings)
        assert config.platform_managed is True
        assert config.app_key == "app-fake" and config.user_key == "inherited-fake"
        assert config.key_source == "inherited" and config.audio_recognition_enabled is True
        assert calls == ["5:0"]  # credentials cached per config epoch
        # Config epoch change invalidates open proposals and old jobs.
        conn.execute(
            "INSERT INTO enrichment_proposals(id, track_id, input_version, config_epoch, state, actions) "
            "VALUES('p-old','t1','v1','5:0','open','[\"tags\"]')"
        )
        conn.execute(
            "INSERT INTO enrichment_jobs(track_id, input_version, idempotency_key, state, config_epoch) "
            "VALUES('t1','v1','k1','deferred','5:0')"
        )
        conn.commit()
        manager.apply_platform_payload(
            conn,
            {
                "config_epoch": "6:0",
                "station_auto_enabled": True,
                "station_audio_enabled": True,
                "station_inherit_key": True,
                "global_auto_enabled": False,
                "global_audio_enabled": True,
                "inherit_global": True,
                "inheritance_confirmed": True,
                "global_user_key_configured": True,
                "own_key_configured": False,
                "key_source": "none",
                "app_key_configured": True,
                "audio_available": False,
            },
            now,
            settings=manager.settings,
        )
        proposal = conn.execute(
            "SELECT state FROM enrichment_proposals WHERE id='p-old'"
        ).fetchone()
        assert proposal["state"] == "stale"
        job = conn.execute("SELECT state FROM enrichment_jobs WHERE idempotency_key='k1'").fetchone()
        assert job["state"] == "queued"
    finally:
        conn.close()
    # Disabled global auto defers without any provider request.
    transport.calls.clear()
    drain(env)
    assert transport.calls == []
