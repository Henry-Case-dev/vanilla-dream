"""Response-shape compatibility checks for the admin/public UI contracts."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from app.platform import backups, db
from app.util import ApiError
from tests.test_platform_support import (
    OWNER_PASSWORD,
    OWNER_USERNAME,
    adjust_settings,
    create_station,
    db_conn,
    platform_env,
    wait_backup,
)


def _station_dir(env, station_id: str) -> Path:
    conn = db.open_db(env.settings)
    try:
        row = conn.execute(
            "SELECT data_dir FROM stations WHERE id = ?", (station_id,)
        ).fetchone()
        return Path(row["data_dir"])
    finally:
        conn.close()


def test_config_response_flat_fields_and_anu_key_alias(tmp_path, monkeypatch):
    with platform_env(tmp_path) as env:
        station = create_station(
            env,
            name="Compat Radio",
            slug="compat-radio",
            icon="Orbit",
            color="#B9A5E8",
        )["station"]
        slug = station["slug"]
        updated = env.client.put(
            f"/api/admin/stations/{slug}/config",
            headers=env.owner_headers,
            json={"revision": 1, "bitrate": 192, "timezone": "UTC", "transition": "immediate"},
        )
        assert updated.status_code == 200, updated.text
        data = updated.json()
        # Flat fields read by normalizeStationConfig from data.station.
        st = data["station"]
        assert st["slug"] == slug
        assert st["name"] == "Compat Radio"
        assert st["bitrate"] == 192
        assert st["timezone"] == "UTC"
        assert st["transition"] == "immediate"
        assert st["revision"] == 2
        assert st["effective"]["bitrate"] == 192
        assert st["effective"]["timezone"] == "UTC"
        assert st["effective"]["transition"] == "immediate"
        assert st["defaults"]["bitrate"] == 128
        assert st["defaults"]["timezone"] == "Asia/Magadan"
        assert st["defaults"]["transition"] == "after_track"
        assert st["anu"]["mode"] == "inherit"
        assert st["anu"]["own_configured"] is False
        assert st["anu"]["effective_configured"] is False
        # Top-level aliases as well.
        assert data["effective"]["timezone"] == "UTC"
        assert data["effective"]["transition"] == "immediate"
        assert data["defaults"]["timezone"] == "Asia/Magadan"

        # Frontend sends `anu_key` (not only `anu_api_key`).
        from app.platform.qrng import QRNGService

        calls = []

        def fake_validate(self, candidate, station_row=None):
            calls.append(candidate)
            if candidate == "good-key":
                return {"ok": True, "category": None, "cached": False, "retryable": False}
            return {"ok": False, "category": "auth", "cached": False, "retryable": False}

        monkeypatch.setattr(QRNGService, "validate_key", fake_validate)
        accepted = env.client.put(
            f"/api/admin/stations/{slug}/config",
            headers=env.owner_headers,
            json={"revision": 2, "anu_mode": "own", "anu_key": "good-key"},
        )
        assert accepted.status_code == 200, accepted.text
        assert calls == ["good-key"]
        adata = accepted.json()
        assert adata["station"]["anu"]["mode"] == "own"
        assert adata["station"]["anu"]["own_configured"] is True
        assert adata["station"]["anu"]["effective_configured"] is True
        assert "good-key" not in accepted.text
        conn = db.open_db(env.settings)
        try:
            row = conn.execute(
                "SELECT anu_mode, anu_key_encrypted FROM stations WHERE id = ?",
                (station["id"],),
            ).fetchone()
            assert row["anu_mode"] == "own"
            assert row["anu_key_encrypted"] != "good-key"
        finally:
            conn.close()
        rejected = env.client.put(
            f"/api/admin/stations/{slug}/config",
            headers=env.owner_headers,
            json={"revision": 3, "anu_mode": "own", "anu_key": "bad-key"},
        )
        assert rejected.status_code == 422
        cfg = env.client.get(f"/api/admin/stations/{slug}/config").json()
        assert cfg["station"]["anu"]["own_configured"] is True


def test_backup_policy_ui_aliases_estimate_cancel_and_error_messages(tmp_path, monkeypatch):
    with platform_env(tmp_path) as env:
        station = create_station(
            env, name="Compat Backup", slug="compat-backup",
            icon="Orbit", color="#B9A5E8"
        )["station"]
        station_id = station["id"]
        directory = _station_dir(env, station_id)
        (directory / "music").mkdir(parents=True, exist_ok=True)
        (directory / "music" / "a.mp3").write_bytes(b"abc")

        policy = env.client.get("/api/platform/backups/policy").json()
        assert policy["policy"]["schedule"] == "daily"
        assert policy["policy"]["retention"] == 1
        assert policy["policy"]["station_ids"] == [station_id]
        assert "next_run_at" in policy["policy"]
        assert policy["disk"]["backups_bytes"] == 0

        # Frontend echoes the entire response plus schedule/retention aliases.
        body = {
            **policy,
            "auto_backups": True,
            "station_ids": [station_id],
            "type": "full",
            "schedule": "weekly",
            "retention": 2,
        }
        saved = env.client.put(
            "/api/platform/backups/policy",
            headers=env.owner_headers,
            json=body,
        )
        assert saved.status_code == 200, saved.text
        spolicy = saved.json()["policy"]
        assert spolicy["auto_backups"] is True
        assert spolicy["schedule"] == "weekly"
        assert spolicy["interval_hours"] == 168
        assert spolicy["retention"] == 2
        assert spolicy["retention_keep"] == 2
        assert spolicy["station_ids"] == [station_id]
        assert spolicy["station_ids_mode"] == "all"
        assert spolicy["next_run_at"]
        stored = db_conn(env)["settings"]["backup_policy"]
        assert '"interval_hours": 168' in stored and '"retention_keep": 2' in stored

        # Estimate carries both contract and UI field names.
        estimate = env.client.get(
            f"/api/platform/backups/estimate?station_id={station_id}&type=full"
        )
        assert estimate.status_code == 200
        edata = estimate.json()
        assert edata["size_bytes"] == edata["estimate_bytes"]
        assert edata["temp_bytes"] == edata["estimate_bytes"]
        assert edata["free_after_bytes"] == edata["free_bytes"] - edata["estimate_bytes"]
        assert edata["allowed"] is True
        assert edata["estimate"]["size_bytes"] == edata["size_bytes"]

        created = env.client.post(
            "/api/platform/backups",
            headers=env.owner_headers,
            json={"station_id": station_id, "type": "settings_data"},
        )
        assert created.status_code == 202
        item = created.json()["backup"]
        assert item["can_cancel"] is True
        assert item["station_slug"] == "compat-backup"
        assert item["station_name"] == "Compat Backup"
        backup_id = item["id"]
        wait_backup(env, backup_id)

        listed = env.client.get("/api/platform/backups").json()
        assert listed["next_run_at"]
        row = next(i for i in listed["backups"] if i["id"] == backup_id)
        assert row["status"] == "success"
        assert row["can_restore"] is True
        assert row["can_cancel"] is False
        assert row["station_slug"] == "compat-backup"
        assert row["error"] is None
        assert listed["disk"]["backups_bytes"] > 0

        # Cancel endpoint: terminal job reports not cancelled; queued/active cancels.
        terminal_cancel = env.client.post(
            f"/api/platform/backups/{backup_id}/cancel", headers=env.owner_headers
        )
        assert terminal_cancel.status_code == 200
        assert terminal_cancel.json()["cancelled"] is False
        now = env.clock.now().isoformat().replace("+00:00", "Z")
        conn = db.open_db(env.settings)
        try:
            with db.transaction(conn):
                conn.execute(
                    "INSERT INTO backups(id, station_id, type, trigger_type, state, "
                    "created_at, estimate_bytes) VALUES('bk_queued000001', ?, 'full', 'manual', 'queued', ?, 10)",
                    (station_id, now),
                )
        finally:
            conn.close()
        cancelling = env.client.post(
            "/api/platform/backups/bk_queued000001/cancel", headers=env.owner_headers
        )
        assert cancelling.status_code == 200
        assert cancelling.json()["cancelling"] is True
        assert cancelling.json()["backup"]["state"] == "cancelling"

        # Failed job API shows a human error plus stable error_code.
        def fail_disk(settings, required):
            raise ApiError(507, "insufficient_disk", "no space")

        monkeypatch.setattr(backups, "check_disk_space", fail_disk)
        failed = env.client.post(
            "/api/platform/backups",
            headers=env.owner_headers,
            json={"station_id": station_id, "type": "settings_data"},
        )
        failed_id = failed.json()["backup"]["id"]
        wait_backup(env, failed_id)
        failed_item = next(
            i
            for i in env.client.get("/api/platform/backups").json()["backups"]
            if i["id"] == failed_id
        )
        assert failed_item["error_code"] == "insufficient_disk"
        assert failed_item["error"] == "Недостаточно свободного места на диске."
        assert failed_item["can_restore"] is False


def test_resources_services_defaults_and_public_health_shapes(tmp_path):
    with platform_env(tmp_path) as env:
        station = create_station(
            env, name="Health Radio", slug="health-radio",
            icon="Orbit", color="#B9A5E8"
        )["station"]
        env.station.health_state = "on_air"
        env.station.health_desired = "playing"
        env.station.health_listeners = 7

        public_list = env.client.get("/api/public/stations").json()["stations"]
        assert public_list[0]["slug"] == "health-radio"
        assert public_list[0]["status"] == "on_air"
        assert public_list[0]["desired"] == "playing"
        assert public_list[0]["listeners"] == 7
        assert public_list[0]["visible"] is True
        assert len(public_list[0]["origins"]) == 2
        assert all(
            isinstance(item["origin"], str) and isinstance(item["primary"], bool)
            for item in public_list[0]["origins"]
        )
        admin_list = env.client.get("/api/admin/stations").json()["stations"]
        assert admin_list[0]["status"] == "on_air"
        assert admin_list[0]["desired_state"] == "playing"
        assert admin_list[0]["listeners"] == 7

        # Public now-playing rewrite includes normalized public_origins for
        # the player's origin/candidate logic.
        now = env.client.get(
            "/api/public/stations/health-radio/now-playing"
        ).json()
        assert now["station"]["public_origins"] == now["station"]["origins"]
        assert now["station"]["public_origins"][0]["origin"] == "https://radio.example.test"
        assert now["station"]["public_origins"][0]["primary"] is True

        resources = env.client.get("/api/platform/resources").json()
        assert resources["stations_count"] == 1
        assert resources["music_bytes"] == 0
        assert resources["temp_bytes"] == 0
        assert resources["backups_bytes"] == 0
        assert "load_average" in resources
        assert resources["disk"]["backups_bytes"] == 0
        assert resources["breakdown"]["stations_bytes"] == resources["stations_total_bytes"]

        services = env.client.get("/api/platform/services").json()
        for item in services["services"]:
            assert item["state"] in {"active", "inactive", "failed", "unknown"}
            assert item["state_label"]

        defaults = env.client.get("/api/platform/defaults").json()
        assert defaults["revision"] == 1
        stale = env.client.put(
            "/api/platform/defaults",
            headers=env.owner_headers,
            json={"bitrate": 192, "revision": 99},
        )
        assert stale.status_code == 409
        assert stale.json()["detail"]["code"] == "revision_conflict"
        assert stale.json()["detail"]["current"]["revision"] == 1
        saved = env.client.put(
            "/api/platform/defaults",
            headers=env.owner_headers,
            json={"bitrate": 192, "revision": 1},
        )
        assert saved.status_code == 200
        assert saved.json()["revision"] == 2
        assert saved.json()["defaults"]["bitrate"] == 192

        # Public station detail/list payloads and admin list render with hidden
        # station direct access (health state off fallback for stopped).
        env.station.health_state = "off"
        env.station.health_desired = "stopped"
        env.station.health_listeners = 0
        hidden = env.client.put(
            "/api/admin/stations/health-radio/config",
            headers=env.owner_headers,
            json={"revision": 1, "visible": False},
        )
        assert hidden.status_code == 200
        assert env.client.get("/api/public/stations").json()["stations"] == []
        direct = env.client.get("/api/public/stations/health-radio").json()
        assert direct["slug"] == "health-radio"


class ProvisionRunner:
    def __init__(self) -> None:
        self.calls = []
        self.fail_provision = False

    def __call__(self, action, station_id):
        self.calls.append((action, station_id))
        return {"ok": True}

    def provision(self, station_id, slug, port, name):
        self.calls.append(("provision", station_id, slug, port, name))
        if self.fail_provision:
            raise RuntimeError("provision failed")
        return {"ok": True}

    def deprovision(self, station_id):
        self.calls.append(("deprovision", station_id))
        return {"ok": True}


def test_station_create_delete_use_provisioning_helper_when_available(tmp_path):
    with platform_env(tmp_path) as env:
        runner = ProvisionRunner()
        env.app.state.runtime_runner = runner
        created = env.client.post(
            "/api/admin/stations",
            headers=env.owner_headers,
            json={
                "name": "Provisioned Radio",
                "slug": "provisioned-radio",
                "icon": "Orbit",
                "color": "#B9A5E8",
            },
        )
        assert created.status_code == 201, created.text
        station = created.json()["station"]
        provision_call = next(c for c in runner.calls if c[0] == "provision")
        assert provision_call[1:] == (
            station["id"],
            "provisioned-radio",
            8201,
            "Provisioned Radio",
        )
        # Config GET still works even if the provisioning helper owns dirs.
        assert env.client.get("/api/admin/stations/provisioned-radio/config").status_code == 200
        deleted = env.client.request(
            "DELETE",
            "/api/admin/stations/provisioned-radio",
            headers=env.owner_headers,
            json={"confirm_name": "Provisioned Radio"},
        )
        assert deleted.status_code == 200, deleted.text
        assert ("stop", station["id"]) in runner.calls
        assert ("deprovision", station["id"]) in runner.calls

        # Provisioning failure rolls the registry back and attempts cleanup.
        runner.calls.clear()
        runner.fail_provision = True
        failed = env.client.post(
            "/api/admin/stations",
            headers=env.owner_headers,
            json={
                "name": "Broken Radio",
                "slug": "broken-radio",
                "icon": "Orbit",
                "color": "#B9A5E8",
            },
        )
        assert failed.status_code == 502
        assert failed.json()["detail"]["code"] == "station_provision_failed"
        assert env.client.get("/api/admin/stations").json()["stations"] == []
        assert any(c[0] == "deprovision" for c in runner.calls)
