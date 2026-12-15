"""Platform owner endpoints: defaults/ANU/domains/resources/services."""

from __future__ import annotations

import sqlite3
from pathlib import Path
from types import SimpleNamespace

from app import dns_probes
from app.platform import db
from tests.test_platform_support import (
    OWNER_PASSWORD,
    OWNER_USERNAME,
    adjust_settings,
    create_admin,
    create_station,
    login,
    platform_env,
)


def as_user(env, username: str, password: str) -> dict:
    csrf = login(env, username, password)
    return {"X-CSRF-Token": csrf}


def test_platform_defaults_and_anu_survive_zero_stations(tmp_path):
    with platform_env(tmp_path) as env:
        defaults = env.client.get("/api/platform/defaults")
        assert defaults.status_code == 200
        data = defaults.json()
        assert data["defaults"] == {
            "bitrate": 128,
            "schedule_timezone": "Asia/Magadan",
            "default_transition": "after_track",
        }
        assert data["affected_count"] == 0
        assert data["stations"] == []
        updated = env.client.put(
            "/api/platform/defaults",
            headers=env.owner_headers,
            json={"schedule_timezone": "UTC", "bitrate": 160, "default_transition": "immediate"},
        )
        assert updated.status_code == 200, updated.text
        udata = updated.json()
        assert udata["affected_stations"] == []
        assert udata["affected_count"] == 0
        assert udata["restart_required"] is False
        assert udata["defaults"]["bitrate"] == 160

        anu = env.client.get("/api/platform/anu")
        assert anu.status_code == 200
        status = anu.json()["status"]
        assert status["has_key"] is False
        assert status["configured"] is False
        assert status["quota"]["limit"] == 100
        assert status["quota"]["used"] == 0
        check = env.client.post(
            "/api/platform/anu/check", headers=env.owner_headers, json={}
        )
        assert check.status_code == 422
        assert check.json()["detail"]["code"] == "anu_key_missing"
        cleared = env.client.delete("/api/platform/anu", headers=env.owner_headers)
        assert cleared.status_code == 200
        assert cleared.json()["status"]["has_key"] is False
        # Defaults/ANU are owner-only.
        create_admin(env, "plainadmin", "plain-pass-1")
        headers = as_user(env, "plainadmin", "plain-pass-1")
        assert env.client.get("/api/platform/defaults", headers=headers).status_code == 403
        assert env.client.get("/api/platform/anu", headers=headers).status_code == 403
        assert env.client.post("/api/platform/domains/check", headers=headers).status_code == 403
        assert env.client.get("/api/platform/services", headers=headers).status_code == 403
        assert env.client.get("/api/platform/resources", headers=headers).status_code == 403
        assert env.client.get("/api/platform/backups/policy", headers=headers).status_code == 403


def test_domains_monitor_works_with_zero_stations_and_no_old_station_routes(
    tmp_path, monkeypatch
):
    with platform_env(
        tmp_path,
        dns_domain="radio.example.test",
        dns_ipv4="8.8.8.8",
        dns_resolvers=(),
        dns_parent_servers=(),
        dns_providers=(),
    ) as env:
        # No stations exist.
        assert env.client.get("/api/public/stations").json() == {"stations": []}
        initial = env.client.get("/api/platform/domains")
        assert initial.status_code == 200, initial.text
        idata = initial.json()
        assert idata["configured"]["requires_station"] is False
        assert idata["configured"]["monitoring_configured"] is True
        assert len(idata["origins"]) == 2
        assert all(item["status"] == "unknown" for item in idata["origins"])
        assert idata["registration"]["domain"] == "radio.example.test"
        assert idata["registration"]["state"] == "no_data"

        fetched_paths = []

        async def fake_addresses(host, server, semaphore):
            return {
                "A": {"status": "online", "addresses": ["8.8.8.8"]},
                "AAAA": {"status": "online", "addresses": []},
            }

        async def fake_topology(settings, now, semaphore, *, observations=None):
            return observations

        def fake_fetch(host, address, path, limit):
            fetched_paths.append((host, path))
            expiry = "2027-12-01T00:00:00Z"
            if path == "/":
                return 200, "text/html", b'<!doctype html><html><div id="root"></div></html>', expiry
            if path == "/api/public/stations":
                return 200, "application/json", b'{"stations": []}', expiry
            raise AssertionError(f"unexpected platform probe path {path}")

        monkeypatch.setattr(dns_probes, "addresses", fake_addresses)
        monkeypatch.setattr(dns_probes, "topology", fake_topology)
        monkeypatch.setattr(dns_probes, "_fetch", fake_fetch)

        checked = env.client.post(
            "/api/platform/domains/check", headers=env.owner_headers
        )
        assert checked.status_code == 200, checked.text
        cdata = checked.json()
        statuses = {item["origin"]: item["status"] for item in cdata["origins"]}
        assert statuses == {
            "https://radio.example.test": "online",
            "https://reserve.example.test": "online",
        }
        assert all(
            item["detail"]["broadcast"]["state"] == "no_stations"
            and item["detail"]["broadcast"]["stations_total"] == 0
            for item in cdata["origins"]
        )
        assert all(
            item["detail"]["dns"]["status"] == "ok"
            and item["detail"]["https"]["connection_status"] == "ok"
            and item["detail"]["page"]["status"] == "ok"
            and item["detail"]["api"]["status"] == "ok"
            for item in cdata["origins"]
        )
        paths = {path for _host, path in fetched_paths}
        assert paths == {"/", "/api/public/stations"}
        assert all(path not in {"/api/public/now-playing", "/radio.mp3"} for _h, path in fetched_paths)
        # Fresh snapshot is persisted and returned by GET without any new probe.
        fetched_before = list(fetched_paths)
        again = env.client.get("/api/platform/domains").json()
        assert fetched_paths == fetched_before
        assert {item["origin"]: item["status"] for item in again["origins"]} == statuses
        assert again["origins"][0]["detail"]["https"]["certificate_status"] == "valid"
        assert again["origins"][0]["checked_at"]

        # DNS mismatch is a domain error independent of any station.
        env.clock.advance(31)

        async def wrong_addresses(host, server, semaphore):
            return {
                "A": {"status": "online", "addresses": ["9.9.9.9"]},
                "AAAA": {"status": "online", "addresses": []},
            }

        monkeypatch.setattr(dns_probes, "addresses", wrong_addresses)
        failed = env.client.post(
            "/api/platform/domains/check", headers=env.owner_headers
        )
        assert failed.status_code == 200
        assert all(item["status"] == "dns_error" for item in failed.json()["origins"])


def test_resources_accounting_and_disk_failure(tmp_path):
    with platform_env(tmp_path) as env:
        station_a = create_station(
            env, name="Res A", slug="res-a", icon="Orbit", color="#B9A5E8"
        )["station"]
        station_b = create_station(
            env, name="Res B", slug="res-b", icon="Star", color="#93D18D"
        )["station"]
        conn = db.open_db(env.settings)
        try:
            paths = {
                row["id"]: Path(row["data_dir"])
                for row in conn.execute("SELECT id, data_dir FROM stations").fetchall()
            }
        finally:
            conn.close()
        dir_a = paths[station_a["id"]]
        dir_b = paths[station_b["id"]]
        (dir_a / "music" / "one.bin").write_bytes(b"a" * 1000)
        (dir_a / "covers" / "c.bin").write_bytes(b"b" * 500)
        (dir_a / "exports" / "e.bin").write_bytes(b"c" * 300)
        db_a = sqlite3.connect(str(dir_a / "app.db"))
        try:
            db_a.execute("CREATE TABLE t(x TEXT)")
            db_a.commit()
        finally:
            db_a.close()
        (dir_b / "music" / "two.bin").write_bytes(b"d" * 2000)

        resources = env.client.get("/api/platform/resources")
        assert resources.status_code == 200, resources.text
        data = resources.json()
        disk = data["disk"]
        assert disk["available"] is True
        assert disk["total_bytes"] > 0
        assert disk["used_bytes"] + disk["free_bytes"] == disk["total_bytes"]
        assert disk["min_free_bytes"] == 0
        assert data["memory"] is None or data["memory"]["total_bytes"] > 0
        assert data["cpu"]["count"] and data["cpu"]["count"] >= 1
        stations = {item["station_id"]: item for item in data["stations"]}
        assert set(stations) == {station_a["id"], station_b["id"]}
        item_a = stations[station_a["id"]]
        item_b = stations[station_b["id"]]
        assert item_a["music_bytes"] == 1000
        assert item_a["covers_bytes"] == 500
        assert item_a["exports_bytes"] == 300
        assert item_a["database_bytes"] > 0
        assert item_a["total_bytes"] >= 1800 + item_a["database_bytes"]
        assert item_b["music_bytes"] == 2000
        assert item_a["total_bytes"] == (
            item_a["music_bytes"]
            + item_a["covers_bytes"]
            + item_a["exports_bytes"]
            + item_a["database_bytes"]
            + item_a["runtime_bytes"]
            + item_a["other_bytes"]
        )
        assert data["stations_total_bytes"] == item_a["total_bytes"] + item_b["total_bytes"]
        assert data["accounting"]["stations_bytes"] == data["stations_total_bytes"]
        assert data["backups"]["archives_bytes"] == 0
        assert data["platform"]["station_count"] == 2

        # Backup archive bytes are accounted separately, not double-counted
        # in station usage.
        created = env.client.post(
            "/api/platform/backups",
            headers=env.owner_headers,
            json={"station_id": station_a["id"], "type": "full"},
        )
        backup_id = created.json()["backup"]["id"]
        env.app.state.backup_manager.wait(backup_id, timeout=10)
        after = env.client.get("/api/platform/resources").json()
        assert after["backups"]["archives_bytes"] > 0
        assert after["backups"]["archive_count"] == 1
        assert after["backups"]["total_bytes"] == after["backups"]["archives_bytes"]
        assert after["stations_total_bytes"] == data["stations_total_bytes"]
        item_a_after = {
            item["station_id"]: item for item in after["stations"]
        }[station_a["id"]]
        assert item_a_after["total_bytes"] == item_a["total_bytes"]

        # Unknown/failed disk state is explicit, not fake zeros.
        def failing_usage(path):
            raise OSError("statvfs failed")

        adjust_settings(env, disk_usage=failing_usage)
        failed = env.client.get("/api/platform/resources")
        assert failed.status_code == 503
        assert failed.json()["detail"]["code"] == "disk_check_failed"
        policy = env.client.get("/api/platform/backups/policy").json()
        assert policy["disk"]["available"] is False
        assert policy["disk"]["free_bytes"] is None
        assert policy["disk"]["error"]


def test_services_listing_handles_zero_and_multiple_stations(tmp_path):
    with platform_env(tmp_path) as env:
        zero = env.client.get("/api/platform/services")
        assert zero.status_code == 200, zero.text
        zdata = zero.json()
        assert zdata["station_count"] == 0
        assert zdata["stations"] == []
        services = {item["id"]: item for item in zdata["services"]}
        assert services["gateway"]["status"] == "active"
        assert services["icecast"]["status"] == "active"
        assert "vanilla-dream-radio-icecast.service" in env.inspector.units

        station = create_station(
            env, name="Svc Radio", slug="svc-radio", icon="Orbit", color="#B9A5E8"
        )["station"]
        with_station = env.client.get("/api/platform/services").json()
        assert with_station["station_count"] == 1
        entry = with_station["stations"][0]
        assert entry["id"] == station["id"]
        assert entry["backend"]["unit"] == f"vanilla-dream-radio-station@{station['id']}.service"
        assert entry["engine"]["unit"] == f"vanilla-dream-radio-liquidsoap@{station['id']}.service"
        assert entry["backend"]["status"] == "active"
        assert entry["engine"]["status"] == "active"
        # Unknown service states are reported honestly.
        env.inspector.status = "unknown"
        unknown = env.client.get("/api/platform/services").json()
        assert all(item["status"] == "unknown" for item in unknown["services"] if item["id"] == "icecast")
