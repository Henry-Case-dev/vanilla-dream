"""Platform-level enrichment config, inheritance, credentials and ACL tests."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from app.platform import db, enrichment
from app.platform.crypto import derive_station_token
from tests.test_platform_support import (
    OWNER_PASSWORD,
    OWNER_USERNAME,
    adjust_settings,
    create_admin,
    create_station,
    db_conn,
    login,
    platform_env,
    station_token,
)


def _admin_headers(env, username, password, station_ids=None, can_create=False):
    create_admin(env, username, password, station_ids=station_ids, can_create=can_create)
    csrf = login(env, username, password)
    return {"X-CSRF-Token": csrf}


def test_owner_only_csrf_masked_config_epoch_and_push(tmp_path):
    with platform_env(
        tmp_path,
        acoustid_app_key="platform-app-key-test",
        acoustid_inheritance_confirmed=False,
    ) as env:
        station = create_station(env, name="EnrichOne", slug="enrich-one")["station"]
        slug = station["slug"]
        env.station.effective_calls.clear()
        # Admin lacks owner endpoints.
        admin_headers = _admin_headers(env, "station-admin", "admin-pass-123", [station["id"]])
        assert env.client.get("/api/platform/enrichment", headers=admin_headers).status_code == 403
        assert env.client.put(
            "/api/platform/enrichment", headers=admin_headers, json={"auto_enabled": False}
        ).status_code == 403
        # Restore owner session and require CSRF on owner mutation.
        env.owner_csrf = login(env, OWNER_USERNAME, OWNER_PASSWORD)
        env.owner_headers = {"X-CSRF-Token": env.owner_csrf}
        assert env.client.put("/api/platform/enrichment", json={"auto_enabled": False}).status_code == 403
        initial = env.client.get("/api/platform/enrichment").json()
        assert initial["config"]["app_key_configured"] is True
        assert "platform-app-key-test" not in json.dumps(initial)
        assert initial["config"]["inherit_user_key"] is True
        assert initial["config"]["inherit_user_key_effective"] is False
        assert initial["config"]["inheritance_status"] == "unconfirmed"
        assert initial["config"]["inheritance_confirmed"] is False
        assert initial["config"]["auto_enabled"] is True
        assert initial["config"]["audio_recognition_enabled"] is True
        epoch0 = initial["config"]["config_epoch"]
        updated = env.client.put(
            "/api/platform/enrichment",
            headers=env.owner_headers,
            json={
                "auto_enabled": False,
                "audio_recognition_enabled": True,
                "inherit_user_key": False,
                "config_epoch": epoch0,
            },
        )
        assert updated.status_code == 200, updated.text
        body = updated.json()
        assert body["config"]["auto_enabled"] is False
        assert body["config"]["inherit_user_key"] is False
        assert body["config"]["inheritance_status"] == "disabled"
        assert int(body["config"]["config_epoch"]) > int(epoch0)
        assert body["affected_count"] == 1
        pushed = env.station.effective_calls[-1]
        assert pushed["enrichment"]["global_auto_enabled"] is False
        assert pushed["enrichment"]["inherit_global"] is False
        assert "platform-app-key-test" not in json.dumps(pushed)
        # Stale config epoch conflicts and keeps config unchanged.
        stale = env.client.put(
            "/api/platform/enrichment",
            headers=env.owner_headers,
            json={"auto_enabled": True, "config_epoch": epoch0},
        )
        assert stale.status_code == 409
        assert stale.json()["detail"]["code"] == "revision_conflict"
        assert "platform-app-key-test" not in stale.text
        station_cfg = env.client.get(f"/api/admin/stations/{slug}/config").json()
        assert station_cfg["enrichment"]["global_auto_enabled"] is False
        assert station_cfg["enrichment"]["inherit_global"] is False
        assert station_cfg["enrichment"]["config_epoch"].startswith(
            str(body["config"]["config_epoch"])
        )
        assert "platform-app-key-test" not in json.dumps(station_cfg)


def test_global_user_key_encrypted_masked_owner_only_and_check_does_not_save(tmp_path):
    with platform_env(tmp_path, acoustid_app_key="app-key-fake") as env:
        secret = "fake-global-user-key-001"
        before_epoch = env.client.get("/api/platform/enrichment").json()["config"]["config_epoch"]
        checked = env.client.post(
            "/api/platform/enrichment/user-key/check",
            headers=env.owner_headers,
            json={"user_key": secret},
        )
        assert checked.status_code == 200
        assert checked.json()["format_valid"] is True
        assert checked.json()["online_checked"] is False
        assert checked.json()["saved"] is False
        assert secret not in checked.text
        after_check = env.client.get("/api/platform/enrichment").json()
        assert after_check["config"]["global_user_key_configured"] is False
        assert after_check["config"]["config_epoch"] == before_epoch
        saved = env.client.put(
            "/api/platform/enrichment/user-key",
            headers=env.owner_headers,
            json={"user_key": secret},
        )
        assert saved.status_code == 200, saved.text
        assert secret not in saved.text
        assert saved.json()["config"]["global_user_key_configured"] is True
        assert saved.json()["config"]["user_key_configured"] is True
        assert int(saved.json()["config"]["config_epoch"]) > int(before_epoch)
        conn = db.open_db(env.settings)
        try:
            token = db.get_setting(conn, enrichment.SETTING_GLOBAL_USER_KEY)
            assert token and token != secret and secret not in token
            for table in ("platform_settings", "audit_log", "stations"):
                values = [
                    json.dumps(dict(row), ensure_ascii=False)
                    for row in conn.execute(f"SELECT * FROM {table}").fetchall()
                ]
                assert all(secret not in value for value in values)
        finally:
            conn.close()
        deleted = env.client.delete(
            "/api/platform/enrichment/user-key", headers=env.owner_headers
        )
        assert deleted.status_code == 200
        assert secret not in deleted.text
        assert deleted.json()["config"]["global_user_key_configured"] is False
        # Admin cannot set/delete global key.
        admin_headers = _admin_headers(env, "nokey-admin", "admin-pass-123")
        assert env.client.put(
            "/api/platform/enrichment/user-key",
            headers=admin_headers,
            json={"user_key": secret},
        ).status_code == 403
        assert env.client.delete(
            "/api/platform/enrichment/user-key", headers=admin_headers
        ).status_code == 403


def test_inheritance_policy_own_key_priority_and_credentials_isolation(tmp_path):
    # Unconfirmed inheritance never uses global user key.
    with platform_env(
        tmp_path / "unconfirmed",
        acoustid_app_key="app-key-fake",
        acoustid_inheritance_confirmed=False,
    ) as env:
        first = create_station(env, name="First", slug="first")["station"]
        second = create_station(env, name="Second", slug="second")["station"]
        env.client.put(
            "/api/platform/enrichment/user-key",
            headers=env.owner_headers,
            json={"user_key": "global-fake-key"},
        )
        cfg = env.client.get(f"/api/admin/stations/{first['slug']}/config")
        assert cfg.json()["enrichment"]["inheritance_status"] == "unconfirmed"
        assert cfg.json()["enrichment"]["inheritance_effective"] is False
        assert cfg.json()["enrichment"]["key_status"] == "not_connected"
        conn = db.open_db(env.settings)
        try:
            rows_first = db.get_setting  # noqa: F841
            station_row = conn.execute("SELECT * FROM stations WHERE id=?", (first["id"],)).fetchone()
            creds = enrichment.resolve_credentials(conn, env.settings, station_row)
            assert creds["user_key"] == "" and creds["key_source"] == "none"
            assert creds["app_key"] == "app-key-fake"
        finally:
            conn.close()
        # Internal credentials endpoint requires the per-station HMAC token.
        token = derive_station_token(env.platform_secret, first["id"])
        bad = env.client.post(
            "/api/internal/platform/enrichment/credentials",
            headers={"X-VD-Platform-Token": "wrong", "X-VD-Station-Id": first["id"]},
            json={"station_id": first["id"]},
        )
        assert bad.status_code == 403
        ok = env.client.post(
            "/api/internal/platform/enrichment/credentials",
            headers={"X-VD-Platform-Token": token, "X-VD-Station-Id": first["id"]},
            json={"station_id": first["id"]},
        )
        assert ok.status_code == 200, ok.text
        assert ok.json()["user_key"] == ""
        assert ok.json()["app_key"] == "app-key-fake"
        # Own key works even while inherited mode is unconfirmed.
        configured = env.client.put(
            f"/api/admin/stations/{first['slug']}/config",
            headers=env.owner_headers,
            json={
                "revision": cfg.json()["revision"],
                "enrichment": {"inherit_user_key": True},
                "acoustid_user_key": "own-first-key",
            },
        )
        assert configured.status_code == 200, configured.text
        assert "own-first-key" not in configured.text
        assert configured.json()["enrichment"]["own_key_configured"] is True
        assert configured.json()["enrichment"]["key_status"] == "own"
        own = env.client.post(
            "/api/internal/platform/enrichment/credentials",
            headers={"X-VD-Platform-Token": token, "X-VD-Station-Id": first["id"]},
            json={"station_id": first["id"]},
        ).json()
        assert own["user_key"] == "own-first-key" and own["key_source"] == "own"

    # Confirmed inheritance works for stations that allow it; own key takes priority;
    # global policy disables inherited lookup immediately.
    with platform_env(
        tmp_path / "confirmed",
        acoustid_app_key="app-key-fake",
        acoustid_inheritance_confirmed=True,
    ) as env:
        first = create_station(env, name="First", slug="first")["station"]
        second = create_station(env, name="Second", slug="second")["station"]
        env.client.put(
            "/api/platform/enrichment/user-key",
            headers=env.owner_headers,
            json={"user_key": "global-shared-fake-key"},
        )
        cfg1 = env.client.get(f"/api/admin/stations/{first['slug']}/config").json()
        assert cfg1["enrichment"]["inheritance_status"] == "available"
        assert cfg1["enrichment"]["inheritance_effective"] is True
        assert cfg1["enrichment"]["key_status"] == "inherited"
        assert cfg1["enrichment"]["audio_available"] is True
        conn = db.open_db(env.settings)
        try:
            row1 = conn.execute("SELECT * FROM stations WHERE id=?", (first["id"],)).fetchone()
            row2 = conn.execute("SELECT * FROM stations WHERE id=?", (second["id"],)).fetchone()
            credentials1 = enrichment.resolve_credentials(conn, env.settings, row1)
            credentials2 = enrichment.resolve_credentials(conn, env.settings, row2)
            assert credentials1["user_key"] == "global-shared-fake-key"
            assert credentials1["key_source"] == "inherited"
            assert credentials2["user_key"] == "global-shared-fake-key"
        finally:
            conn.close()
        # Station 2 opts out of inheritance and gets no user key.
        cfg2 = env.client.get(f"/api/admin/stations/{second['slug']}/config").json()
        optout = env.client.put(
            f"/api/admin/stations/{second['slug']}/config",
            headers=env.owner_headers,
            json={"revision": cfg2["revision"], "enrichment": {"inherit_user_key": False}},
        )
        assert optout.status_code == 200
        assert optout.json()["enrichment"]["inheritance_effective"] is False
        assert optout.json()["enrichment"]["key_status"] == "not_connected"
        conn = db.open_db(env.settings)
        try:
            row2 = conn.execute("SELECT * FROM stations WHERE id=?", (second["id"],)).fetchone()
            assert enrichment.resolve_credentials(conn, env.settings, row2)["user_key"] == ""
        finally:
            conn.close()
        # Station 1 gets own key with priority; deleting own key with explicit
        # "delete" switches back to inherited.
        cfg1b = env.client.get(f"/api/admin/stations/{first['slug']}/config").json()
        own = env.client.put(
            f"/api/admin/stations/{first['slug']}/config",
            headers=env.owner_headers,
            json={
                "revision": cfg1b["revision"],
                "enrichment": {"audio_recognition_enabled": True},
                "acoustid_user_key": "own-priority-key",
            },
        )
        assert own.status_code == 200
        conn = db.open_db(env.settings)
        try:
            row1 = conn.execute("SELECT * FROM stations WHERE id=?", (first["id"],)).fetchone()
            creds = enrichment.resolve_credentials(conn, env.settings, row1)
            assert creds["user_key"] == "own-priority-key" and creds["key_source"] == "own"
        finally:
            conn.close()
        cfg1c = env.client.get(f"/api/admin/stations/{first['slug']}/config").json()
        cleared = env.client.put(
            f"/api/admin/stations/{first['slug']}/config",
            headers=env.owner_headers,
            json={"revision": cfg1c["revision"], "acoustid_user_key_action": "delete"},
        )
        assert cleared.status_code == 200
        assert cleared.json()["enrichment"]["own_key_configured"] is False
        assert cleared.json()["enrichment"]["key_status"] == "inherited"
        # Disabling global inheritance stops inherited credentials immediately.
        env.client.put(
            "/api/platform/enrichment",
            headers=env.owner_headers,
            json={"inherit_user_key": False},
        )
        conn = db.open_db(env.settings)
        try:
            row1 = conn.execute("SELECT * FROM stations WHERE id=?", (first["id"],)).fetchone()
            creds = enrichment.resolve_credentials(conn, env.settings, row1)
            assert creds["user_key"] == "" and creds["key_source"] == "none"
        finally:
            conn.close()
        cfg_after = env.client.get(f"/api/admin/stations/{first['slug']}/config").json()
        assert cfg_after["enrichment"]["inheritance_status"] == "disabled"
        assert cfg_after["enrichment"]["audio_available"] is False


def test_station_config_enrichment_acl_csrf_epoch_and_no_key_leak(tmp_path):
    with platform_env(tmp_path, acoustid_app_key="app-key-fake") as env:
        station = create_station(env, name="Cfg", slug="cfg")["station"]
        other = create_station(env, name="Other", slug="other")["station"]
        env.station.effective_calls.clear()
        headers = _admin_headers(env, "cfg-admin", "admin-pass-123", [station["id"]])
        cfg = env.client.get(f"/api/admin/stations/{station['slug']}/config", headers=headers)
        assert cfg.status_code == 200
        epoch0 = cfg.json()["enrichment"]["config_epoch"]
        # Without CSRF rejected.
        no_csrf = env.client.put(
            f"/api/admin/stations/{station['slug']}/config",
            cookies=env.client.cookies,
            json={"revision": cfg.json()["revision"], "enrichment": {"auto_enabled": False}},
        )
        assert no_csrf.status_code == 403
        updated = env.client.put(
            f"/api/admin/stations/{station['slug']}/config",
            headers=headers,
            json={
                "revision": cfg.json()["revision"],
                "enrichment": {
                    "auto_enabled": False,
                    "audio_recognition_enabled": False,
                    "inherit_user_key": False,
                },
                "acoustid_user_key": "station-secret-key-9",
            },
        )
        assert updated.status_code == 200, updated.text
        data = updated.json()
        assert "station-secret-key-9" not in updated.text
        assert data["enrichment"]["station_auto_enabled"] is False
        assert data["enrichment"]["station_audio_enabled"] is False
        assert data["enrichment"]["station_inherit_key"] is False
        assert data["enrichment"]["own_key_configured"] is True
        assert data["enrichment"]["key_status"] == "own"
        assert data["enrichment"]["auto_enabled"] is False
        assert data["enrichment"]["config_epoch"] != epoch0
        pushed = env.station.effective_calls[-1]
        assert pushed["enrichment"]["station_auto_enabled"] is False
        assert pushed["enrichment"]["own_key_configured"] is True
        assert "station-secret-key-9" not in json.dumps(pushed)
        conn = db.open_db(env.settings)
        try:
            row = conn.execute(
                "SELECT acoustid_user_key_encrypted FROM stations WHERE id=?",
                (station["id"],),
            ).fetchone()
            assert row["acoustid_user_key_encrypted"]
            assert row["acoustid_user_key_encrypted"] != "station-secret-key-9"
        finally:
            conn.close()
        # Admin has ACL only on cfg station, not other.
        denied = env.client.get(
            f"/api/admin/stations/{other['slug']}/config", headers=headers
        )
        assert denied.status_code == 403
        # Unknown fields still rejected.
        cfg2 = env.client.get(f"/api/admin/stations/{station['slug']}/config").json()
        unknown = env.client.put(
            f"/api/admin/stations/{station['slug']}/config",
            headers=headers,
            json={"revision": cfg2["revision"], "enrichment": {"mystery": True}},
        )
        assert unknown.status_code == 422
        # Explicit inherit action clears own key and opts in.
        inherit = env.client.put(
            f"/api/admin/stations/{station['slug']}/config",
            headers=headers,
            json={"revision": cfg2["revision"], "acoustid_user_key_action": "inherit"},
        )
        assert inherit.status_code == 200
        assert inherit.json()["enrichment"]["own_key_configured"] is False
        assert inherit.json()["enrichment"]["station_inherit_key"] is True


def test_diagnostics_aggregates_station_counts_without_secrets(tmp_path):
    with platform_env(tmp_path) as env:
        station = create_station(env, name="Diag", slug="diag")["station"]
        data_dir = Path(db_conn(env)["stations"][0]["data_dir"])
        app_db = data_dir / "app.db"
        conn = sqlite3.connect(str(app_db))
        try:
            conn.executescript(
                """
                CREATE TABLE enrichment_proposals(id TEXT PRIMARY KEY, track_id TEXT, state TEXT, config_epoch TEXT);
                CREATE TABLE enrichment_jobs(id INTEGER PRIMARY KEY, track_id TEXT, state TEXT);
                CREATE TABLE enrichment_state(track_id TEXT PRIMARY KEY, last_search_at TEXT);
                INSERT INTO enrichment_proposals VALUES('p1','t1','open','0:0');
                INSERT INTO enrichment_proposals VALUES('p2','t1','open','0:0');
                INSERT INTO enrichment_proposals VALUES('p3','t2','rejected','0:0');
                INSERT INTO enrichment_jobs(track_id, state) VALUES('t1','queued'),('t2','error'),('t3','processing');
                INSERT INTO enrichment_state VALUES('t1','2026-12-17T10:00:00Z');
                """
            )
            conn.commit()
        finally:
            conn.close()
        payload = env.client.get("/api/platform/enrichment").json()
        diag = payload["diagnostics"]
        assert diag["totals"]["stations"] == 1
        assert diag["totals"]["proposals_open"] == 2
        assert diag["totals"]["proposal_tracks_total"] == 1
        assert diag["totals"]["jobs_queued"] == 1
        assert diag["totals"]["jobs_error"] == 1
        assert diag["totals"]["jobs_processing"] == 1
        assert diag["stations"][0]["last_search_at"] == "2026-12-17T10:00:00Z"
        assert str(app_db) not in json.dumps(diag)


def test_internal_provider_permit_endpoint_authenticates_and_limits(tmp_path):
    with platform_env(tmp_path) as env:
        station = create_station(env, name="Permit", slug="permit")["station"]
        token = derive_station_token(env.platform_secret, station["id"])
        headers = {"X-VD-Platform-Token": token, "X-VD-Station-Id": station["id"]}
        bad = env.client.post(
            "/api/internal/platform/enrichment/permit",
            headers={"X-VD-Platform-Token": "wrong", "X-VD-Station-Id": station["id"]},
            json={"station_id": station["id"], "provider": "musicbrainz"},
        )
        assert bad.status_code == 403
        first = env.client.post(
            "/api/internal/platform/enrichment/permit",
            headers=headers,
            json={"station_id": station["id"], "provider": "musicbrainz"},
        )
        assert first.status_code == 200
        assert first.json()["allowed"] is True
        second = env.client.post(
            "/api/internal/platform/enrichment/permit",
            headers=headers,
            json={"station_id": station["id"], "provider": "musicbrainz"},
        )
        assert second.status_code == 200
        # Real monotonic clock may already have some elapsed time, but the
        # conservative MusicBrainz spacing is enforced.
        assert second.json()["wait_seconds"] > 0 or second.json()["allowed"] is False
        invalid = env.client.post(
            "/api/internal/platform/enrichment/permit",
            headers=headers,
            json={"station_id": station["id"], "provider": "unknown"},
        )
        assert invalid.status_code == 422
