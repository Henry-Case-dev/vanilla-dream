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
        assert initial["config"]["inheritance_status"] == "no_key"
        assert initial["config"]["inheritance_confirmed"] is True
        assert initial["config"]["acoustid_status"] == "no_key"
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
        assert "unconfirmed" not in updated.text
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
        assert saved.json()["config"]["inheritance_status"] == "available"
        assert saved.json()["config"]["inherit_user_key_effective"] is True
        assert saved.json()["config"]["acoustid_status"] == "inherited"
        assert saved.json()["config"]["inheritance_confirmed"] is True
        assert "unconfirmed" not in saved.text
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
    # Default shared-key inheritance works immediately after upgrade with no
    # confirmation gate (even if the legacy env/settings flag is false).
    with platform_env(
        tmp_path / "default-inherit",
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
        cfg = env.client.get(f"/api/admin/stations/{first['slug']}/config").json()
        assert cfg["enrichment"]["inheritance_status"] == "available"
        assert cfg["enrichment"]["inheritance_confirmed"] is True
        assert cfg["enrichment"]["inheritance_effective"] is True
        assert cfg["enrichment"]["key_status"] == "inherited"
        assert cfg["enrichment"]["key_source"] == "inherited"
        assert cfg["enrichment"]["acoustid_status"] == "inherited"
        assert cfg["enrichment"]["audio_available"] is True
        assert "unconfirmed" not in json.dumps(cfg)
        conn = db.open_db(env.settings)
        try:
            row1 = conn.execute("SELECT * FROM stations WHERE id=?", (first["id"],)).fetchone()
            row2 = conn.execute("SELECT * FROM stations WHERE id=?", (second["id"],)).fetchone()
            assert row1["enrichment_auto_enabled"] == 1
            assert row1["enrichment_audio_enabled"] == 1
            assert row1["enrichment_inherit_key"] == 1
            assert row2["enrichment_auto_enabled"] == 1
            credentials1 = enrichment.resolve_credentials(conn, env.settings, row1)
            credentials2 = enrichment.resolve_credentials(conn, env.settings, row2)
            assert credentials1["user_key"] == "global-fake-key"
            assert credentials1["key_source"] == "inherited"
            assert credentials1["inheritance_effective"] is True
            assert credentials1["inheritance_confirmed"] is True
            assert credentials1["key_status"] == "inherited"
            assert credentials2["user_key"] == "global-fake-key"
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
        assert ok.json()["user_key"] == "global-fake-key"
        assert ok.json()["key_source"] == "inherited"
        assert ok.json()["key_status"] == "inherited"
        assert "global-fake-key" not in json.dumps(
            cfg, ensure_ascii=False
        )  # public config never exposes raw key
        assert "global-fake-key" not in env.client.get(
            f"/api/admin/stations/{first['slug']}/config"
        ).text

        # Station 2 opts out of inheritance and gets no inherited user key;
        # re-enabling it works automatically without reconnect.
        cfg2 = env.client.get(f"/api/admin/stations/{second['slug']}/config").json()
        optout = env.client.put(
            f"/api/admin/stations/{second['slug']}/config",
            headers=env.owner_headers,
            json={"revision": cfg2["revision"], "enrichment": {"inherit_user_key": False}},
        )
        assert optout.status_code == 200
        assert optout.json()["enrichment"]["inheritance_effective"] is False
        assert optout.json()["enrichment"]["inherit_user_key_effective"] is False
        assert optout.json()["enrichment"]["effective"]["inherit_user_key_effective"] is False
        assert optout.json()["enrichment"]["key_status"] == "not_connected"
        assert optout.json()["enrichment"]["key_source"] == "none"
        assert optout.json()["enrichment"]["acoustid_status"] == "disabled"
        assert optout.json()["enrichment"]["audio_available"] is False
        # Global platform state remains global (other stations still inherit).
        global_while_optout = env.client.get("/api/platform/enrichment").json()
        assert global_while_optout["config"]["inherit_user_key_effective"] is True
        conn = db.open_db(env.settings)
        try:
            row2 = conn.execute("SELECT * FROM stations WHERE id=?", (second["id"],)).fetchone()
            assert enrichment.resolve_credentials(conn, env.settings, row2)["user_key"] == ""
        finally:
            conn.close()
        # Disabling station audio/auto must not disable MusicBrainz/CAA or
        # erase saved preferences; key connectivity stays visible.
        cfg2b = env.client.get(f"/api/admin/stations/{second['slug']}/config").json()
        changed = env.client.put(
            f"/api/admin/stations/{second['slug']}/config",
            headers=env.owner_headers,
            json={
                "revision": cfg2b["revision"],
                "enrichment": {
                    "auto_enabled": False,
                    "audio_recognition_enabled": False,
                    "inherit_user_key": True,
                },
            },
        )
        assert changed.status_code == 200, changed.text
        assert changed.json()["enrichment"]["auto_enabled"] is False
        assert changed.json()["enrichment"]["station_auto_enabled"] is False
        assert changed.json()["enrichment"]["audio_recognition_enabled"] is False
        assert changed.json()["enrichment"]["key_status"] == "inherited"
        assert changed.json()["enrichment"]["audio_available"] is False
        cfg2c = env.client.get(f"/api/admin/stations/{second['slug']}/config").json()
        reenabled = env.client.put(
            f"/api/admin/stations/{second['slug']}/config",
            headers=env.owner_headers,
            json={
                "revision": cfg2c["revision"],
                "enrichment": {
                    "auto_enabled": True,
                    "audio_recognition_enabled": True,
                    "inherit_user_key": True,
                },
            },
        )
        assert reenabled.status_code == 200
        assert reenabled.json()["enrichment"]["inheritance_effective"] is True
        assert reenabled.json()["enrichment"]["inherit_user_key_effective"] is True
        assert reenabled.json()["enrichment"]["key_status"] == "inherited"
        assert reenabled.json()["enrichment"]["audio_available"] is True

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
        assert own.json()["enrichment"]["own_key_configured"] is True
        assert own.json()["enrichment"]["key_source"] == "own"
        assert own.json()["enrichment"]["key_status"] == "own"
        assert own.json()["enrichment"]["inherit_user_key_effective"] is True
        conn = db.open_db(env.settings)
        try:
            row1 = conn.execute("SELECT * FROM stations WHERE id=?", (first["id"],)).fetchone()
            creds = enrichment.resolve_credentials(conn, env.settings, row1)
            assert creds["user_key"] == "own-priority-key" and creds["key_source"] == "own"
            assert creds["key_status"] == "own"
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

        # Invalid/unreadable own key never silently falls back to the shared
        # global key; explicit delete is required.
        conn = db.open_db(env.settings)
        try:
            conn.execute(
                "UPDATE stations SET acoustid_user_key_encrypted=? WHERE id=?",
                ("not-a-valid-token", first["id"]),
            )
            conn.commit()
            row1 = conn.execute("SELECT * FROM stations WHERE id=?", (first["id"],)).fetchone()
            view = enrichment.station_view(conn, env.settings, row1)
            assert view["own_key_configured"] is True
            assert view["key_source"] == "own"
            assert view["key_status"] == "own"
            assert view["audio_available"] is False
            creds = enrichment.resolve_credentials(conn, env.settings, row1)
            assert creds["own_key_configured"] is True
            assert creds["key_source"] == "own"
            assert creds["user_key"] == ""
            assert creds["audio_available"] is False
        finally:
            conn.close()

        # Global inheritance disable stops inherited credentials immediately;
        # station own keys still work while AcoustID audio is allowed.
        env.client.put(
            "/api/platform/enrichment",
            headers=env.owner_headers,
            json={"inherit_user_key": False},
        )
        conn = db.open_db(env.settings)
        try:
            row2 = conn.execute("SELECT * FROM stations WHERE id=?", (second["id"],)).fetchone()
            creds = enrichment.resolve_credentials(conn, env.settings, row2)
            assert creds["user_key"] == "" and creds["key_source"] == "none"
            assert creds["key_status"] == "not_connected"
        finally:
            conn.close()
        cfg_after = env.client.get(f"/api/admin/stations/{second['slug']}/config").json()
        assert cfg_after["enrichment"]["inheritance_status"] == "disabled"
        assert cfg_after["enrichment"]["inheritance_effective"] is False
        assert cfg_after["enrichment"]["audio_available"] is False

        # Global automatic-processing disable keeps saved key connectivity
        # truthful but makes inheritance/audio ineffective; re-enable resumes.
        enabled = env.client.put(
            "/api/platform/enrichment",
            headers=env.owner_headers,
            json={"inherit_user_key": True, "auto_enabled": False},
        )
        assert enabled.status_code == 200, enabled.text
        platform_cfg = enabled.json()["config"]
        assert platform_cfg["inherit_user_key"] is True
        assert platform_cfg["inherit_user_key_effective"] is False
        assert platform_cfg["inheritance_status"] == "available"
        assert platform_cfg["audio_available"] is False
        assert platform_cfg["inheritance_confirmed"] is True
        station_auto_off = env.client.get(f"/api/admin/stations/{second['slug']}/config").json()
        assert station_auto_off["enrichment"]["inherit_global"] is True
        assert station_auto_off["enrichment"]["inheritance_effective"] is False
        assert station_auto_off["enrichment"]["inherit_user_key_effective"] is False
        assert station_auto_off["enrichment"]["key_status"] == "inherited"
        assert station_auto_off["enrichment"]["audio_available"] is False
        conn = db.open_db(env.settings)
        try:
            row2 = conn.execute("SELECT * FROM stations WHERE id=?", (second["id"],)).fetchone()
            creds = enrichment.resolve_credentials(conn, env.settings, row2)
            assert creds["user_key"] == "" and creds["key_source"] == "none"
            assert creds["key_status"] == "inherited"
            assert creds["inheritance_effective"] is False
        finally:
            conn.close()
        resumed = env.client.put(
            "/api/platform/enrichment",
            headers=env.owner_headers,
            json={"auto_enabled": True, "inherit_user_key": True},
        )
        assert resumed.status_code == 200
        assert resumed.json()["config"]["inherit_user_key_effective"] is True
        station_resumed = env.client.get(f"/api/admin/stations/{second['slug']}/config").json()
        assert station_resumed["enrichment"]["inheritance_effective"] is True
        assert station_resumed["enrichment"]["inherit_user_key_effective"] is True
        assert station_resumed["enrichment"]["audio_available"] is True
        conn = db.open_db(env.settings)
        try:
            row2 = conn.execute("SELECT * FROM stations WHERE id=?", (second["id"],)).fetchone()
            creds = enrichment.resolve_credentials(conn, env.settings, row2)
            assert creds["user_key"] == "global-fake-key"
            assert creds["key_source"] == "inherited"
            assert creds["inheritance_effective"] is True
        finally:
            conn.close()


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


def test_acoustid_key_validation_rejects_control_chars_on_platform_paths(tmp_path):
    with platform_env(tmp_path, acoustid_app_key="app-key-fake") as env:
        station = create_station(env, name="KeyVal", slug="key-val")["station"]
        cfg = env.client.get(f"/api/admin/stations/{station['slug']}/config").json()
        bad_keys = [
            "bad\nX-Injected: 1",
            "bad\rkey",
            "bad\tkey",
            "bad\x00key",
            "k" * 257,
        ]
        for bad in bad_keys:
            own = env.client.put(
                f"/api/admin/stations/{station['slug']}/config",
                headers=env.owner_headers,
                json={"revision": cfg["revision"], "acoustid_user_key": bad},
            )
            assert own.status_code == 422, own.text
            assert own.json()["detail"]["code"] == "invalid_acoustid_key"
            assert "X-Injected" not in own.text
            global_key = env.client.put(
                "/api/platform/enrichment/user-key",
                headers=env.owner_headers,
                json={"user_key": bad},
            )
            assert global_key.status_code == 422, global_key.text
            assert global_key.json()["detail"]["code"] == "invalid_acoustid_key"
        after = env.client.get(f"/api/admin/stations/{station['slug']}/config").json()
        assert after["revision"] == cfg["revision"]
        assert after["enrichment"]["own_key_configured"] is False
        assert env.client.get("/api/platform/enrichment").json()["config"][
            "global_user_key_configured"
        ] is False
        # Empty key keeps the established missing-key validation code.
        missing = env.client.put(
            "/api/platform/enrichment/user-key",
            headers=env.owner_headers,
            json={"user_key": "   "},
        )
        assert missing.status_code == 422
        assert missing.json()["detail"]["code"] == "acoustid_key_missing"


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
    from app.enrichment.providers import RateLimiter

    with platform_env(tmp_path) as env:
        now = [500.0]
        env.app.state.enrichment_limiter = RateLimiter(monotonic=lambda: now[0])
        station = create_station(env, name="Permit", slug="permit")["station"]
        other = create_station(env, name="PermitTwo", slug="permit-two")["station"]
        token = derive_station_token(env.platform_secret, station["id"])
        other_token = derive_station_token(env.platform_secret, other["id"])
        headers = {"X-VD-Platform-Token": token, "X-VD-Station-Id": station["id"]}
        other_headers = {
            "X-VD-Platform-Token": other_token,
            "X-VD-Station-Id": other["id"],
        }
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
        # Another station shares the same installation-wide limiter (no
        # per-station bypass for MusicBrainz or the shared AcoustID cap).
        shared = env.client.post(
            "/api/internal/platform/enrichment/permit",
            headers=other_headers,
            json={"station_id": other["id"], "provider": "musicbrainz"},
        )
        assert shared.status_code == 200
        assert shared.json()["allowed"] is False
        assert shared.json()["wait_seconds"] == 1.0
        acoustid_first = env.client.post(
            "/api/internal/platform/enrichment/permit",
            headers=headers,
            json={"station_id": station["id"], "provider": "acoustid"},
        )
        assert acoustid_first.json()["allowed"] is True
        acoustid_other = env.client.post(
            "/api/internal/platform/enrichment/permit",
            headers=other_headers,
            json={"station_id": other["id"], "provider": "acoustid"},
        )
        assert acoustid_other.json()["allowed"] is False
        assert acoustid_other.json()["wait_seconds"] == 1.0
        now[0] += 1.1
        later = env.client.post(
            "/api/internal/platform/enrichment/permit",
            headers=other_headers,
            json={"station_id": other["id"], "provider": "musicbrainz"},
        )
        assert later.json()["allowed"] is True
        invalid = env.client.post(
            "/api/internal/platform/enrichment/permit",
            headers=headers,
            json={"station_id": station["id"], "provider": "unknown"},
        )
        assert invalid.status_code == 422

def test_existing_station_and_env_seed_inherit_without_confirmation(tmp_path):
    # Existing station created before shared key configured gets it as soon as
    # the global key exists; env seed fallback also works with no confirmation.
    from app.platform import db as platform_db

    with platform_env(
        tmp_path / "seed",
        acoustid_app_key="app-key-fake",
        acoustid_user_key="env-seed-global-key",
        acoustid_inheritance_confirmed=False,
    ) as env:
        station = create_station(env, name="Seed", slug="seed")["station"]
        cfg = env.client.get(f"/api/admin/stations/{station['slug']}/config").json()
        assert cfg["enrichment"]["inherit_user_key"] is True
        assert cfg["enrichment"]["inheritance_effective"] is True
        assert cfg["enrichment"]["inheritance_status"] == "available"
        assert cfg["enrichment"]["inheritance_confirmed"] is True
        assert cfg["enrichment"]["key_source"] == "inherited"
        assert cfg["enrichment"]["key_status"] == "inherited"
        assert cfg["enrichment"]["acoustid_status"] == "inherited"
        assert cfg["enrichment"]["audio_available"] is True
        assert env.client.get("/api/platform/enrichment").json()["config"][
            "global_user_key_configured"
        ] is True
        conn = platform_db.open_db(env.settings)
        try:
            row = conn.execute("SELECT * FROM stations WHERE id=?", (station["id"],)).fetchone()
            creds = enrichment.resolve_credentials(conn, env.settings, row)
            assert creds["user_key"] == "env-seed-global-key"
            assert creds["key_source"] == "inherited"
        finally:
            conn.close()
        assert "env-seed-global-key" not in env.client.get(
            "/api/platform/enrichment"
        ).text
        assert "env-seed-global-key" not in env.client.get(
            f"/api/admin/stations/{station['slug']}/config"
        ).text


def test_platform_keys_and_settings_persist_across_restart_backup_restore(tmp_path):
    import sqlite3

    from app.platform import db as platform_db
    from tests.test_platform_support import login

    global_key = "persist-global-key-123"
    own_key = "persist-own-key-456"
    with platform_env(tmp_path, acoustid_app_key="persist-app-key") as env:
        station = create_station(env, name="Persist", slug="persist")["station"]
        saved = env.client.put(
            "/api/platform/enrichment/user-key",
            headers=env.owner_headers,
            json={"user_key": global_key},
        )
        assert saved.status_code == 200, saved.text
        cfg = env.client.get(f"/api/admin/stations/{station['slug']}/config").json()
        updated = env.client.put(
            f"/api/admin/stations/{station['slug']}/config",
            headers=env.owner_headers,
            json={
                "revision": cfg["revision"],
                "enrichment": {
                    "auto_enabled": False,
                    "inherit_user_key": False,
                },
                "acoustid_user_key": own_key,
            },
        )
        assert updated.status_code == 200, updated.text
        assert global_key not in updated.text and own_key not in updated.text

    # Restart: new app/connection against the same platform DB/secret.
    with platform_env(tmp_path, acoustid_app_key="persist-app-key", bootstrap_owner=False) as env2:
        csrf = login(env2, OWNER_USERNAME, OWNER_PASSWORD)
        headers = {"X-CSRF-Token": csrf}
        platform_state = env2.client.get("/api/platform/enrichment").json()
        assert platform_state["config"]["global_user_key_configured"] is True
        assert platform_state["config"]["auto_enabled"] is True
        assert platform_state["config"]["inherit_user_key"] is True
        cfg2 = env2.client.get("/api/admin/stations/persist/config").json()
        assert cfg2["enrichment"]["own_key_configured"] is True
        assert cfg2["enrichment"]["station_auto_enabled"] is False
        assert cfg2["enrichment"]["station_inherit_key"] is False
        assert cfg2["enrichment"]["key_status"] == "own"
        conn = platform_db.open_db(env2.settings)
        try:
            row = conn.execute("SELECT * FROM stations WHERE slug='persist'").fetchone()
            creds = enrichment.resolve_credentials(conn, env2.settings, row)
            assert creds["user_key"] == own_key
            assert creds["key_source"] == "own"
        finally:
            conn.close()
        assert cfg2["enrichment"]["key_source"] == "own"
        # Global key decrypts correctly too after clearing own key.
        cfg3 = env2.client.get("/api/admin/stations/persist/config").json()
        cleared = env2.client.put(
            "/api/admin/stations/persist/config",
            headers=headers,
            json={
                "revision": cfg3["revision"],
                "enrichment": {"auto_enabled": True, "inherit_user_key": True},
                "acoustid_user_key_action": "delete",
            },
        )
        assert cleared.status_code == 200, cleared.text
        assert cleared.json()["enrichment"]["key_status"] == "inherited"
        conn = platform_db.open_db(env2.settings)
        try:
            row = conn.execute("SELECT * FROM stations WHERE slug='persist'").fetchone()
            creds = enrichment.resolve_credentials(conn, env2.settings, row)
            assert creds["user_key"] == global_key
        finally:
            conn.close()
        # Restore own key to verify both survive a DB backup/restore.
        cfg4 = env2.client.get("/api/admin/stations/persist/config").json()
        re_own = env2.client.put(
            "/api/admin/stations/persist/config",
            headers=headers,
            json={"revision": cfg4["revision"], "acoustid_user_key": own_key},
        )
        assert re_own.status_code == 200
        source = env2.settings.db_path

        def _backup(src: Path, dest: Path) -> None:
            s_conn = sqlite3.connect(f"file:{src}?mode=ro", uri=True)
            d_conn = sqlite3.connect(str(dest))
            try:
                s_conn.backup(d_conn)
                d_conn.commit()
            finally:
                d_conn.close()
                s_conn.close()

        backup_path = tmp_path / "platform-backup.db"
        _backup(source, backup_path)
        backup_bytes = backup_path.read_bytes()
        assert global_key.encode() not in backup_bytes
        assert own_key.encode() not in backup_bytes

    # Restore the database (platform.secret stays outside DB/backup).
    for suffix in ("", "-wal", "-shm", "-journal"):
        candidate = Path(str(tmp_path / "platform.db") + suffix)
        if candidate.exists():
            candidate.unlink()
    src_backup = sqlite3.connect(str(backup_path))
    restored = sqlite3.connect(str(tmp_path / "platform.db"))
    try:
        src_backup.backup(restored)
        restored.commit()
    finally:
        restored.close()
        src_backup.close()
    with platform_env(tmp_path, acoustid_app_key="persist-app-key", bootstrap_owner=False) as env3:
        login(env3, OWNER_USERNAME, OWNER_PASSWORD)
        platform_state = env3.client.get("/api/platform/enrichment").json()
        assert platform_state["config"]["global_user_key_configured"] is True
        assert platform_state["config"]["inheritance_status"] == "available"
        cfg5 = env3.client.get("/api/admin/stations/persist/config").json()
        assert cfg5["enrichment"]["own_key_configured"] is True
        assert cfg5["enrichment"]["key_status"] == "own"
        conn = platform_db.open_db(env3.settings)
        try:
            row = conn.execute("SELECT * FROM stations WHERE slug='persist'").fetchone()
            creds = enrichment.resolve_credentials(conn, env3.settings, row)
            assert creds["user_key"] == own_key
            assert creds["key_source"] == "own"
        finally:
            conn.close()
        assert global_key not in env3.client.get("/api/platform/enrichment").text
        assert own_key not in env3.client.get("/api/admin/stations/persist/config").text


def test_platform_diagnostics_include_provider_error_categories_without_secrets(tmp_path):
    import sqlite3

    with platform_env(tmp_path, acoustid_app_key="app-key-fake") as env:
        station = create_station(env, name="DiagErr", slug="diag-err")["station"]
        data_dir = Path(db_conn(env)["stations"][0]["data_dir"])
        app_db = data_dir / "app.db"
        conn = sqlite3.connect(str(app_db))
        try:
            conn.executescript(
                """
                CREATE TABLE enrichment_state(track_id TEXT PRIMARY KEY, last_error TEXT, error_class TEXT, last_search_at TEXT);
                CREATE TABLE enrichment_jobs(id INTEGER PRIMARY KEY, track_id TEXT, state TEXT, error_code TEXT, error_class TEXT);
                INSERT INTO enrichment_jobs(track_id, state, error_code, error_class) VALUES('t1','queued','provider_rate_limited','transient');
                INSERT INTO enrichment_jobs(track_id, state, error_code, error_class) VALUES('t2','deferred','invalid_key','auth');
                INSERT INTO enrichment_state VALUES('t1','provider_rate_limited','transient','2026-12-17T10:00:00Z');
                """
            )
            conn.commit()
        finally:
            conn.close()
        payload = env.client.get("/api/platform/enrichment").json()
        diag = payload["diagnostics"]
        assert diag["totals"]["error_categories"]["transient"] == 1
        assert diag["totals"]["error_categories"]["auth"] == 1
        assert diag["totals"]["error_codes"]["provider_rate_limited"] == 1
        assert diag["stations"][0]["error_categories"] == {"transient": 1, "auth": 1}
        assert diag["stations"][0]["last_error"]["code"] == "provider_rate_limited"
        assert diag["stations"][0]["last_error"]["category"] == "transient"
        assert str(app_db) not in json.dumps(diag)
        assert "app-key-fake" not in json.dumps(payload)
