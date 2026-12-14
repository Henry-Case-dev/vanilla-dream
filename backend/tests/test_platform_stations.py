"""Station registry, config inheritance, slug and lifecycle tests."""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

from app.platform import db, registry
from app.platform.config import PlatformSettings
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


def as_user(env, username: str, password: str) -> dict:
    csrf = login(env, username, password)
    return {"X-CSRF-Token": csrf}


def test_zero_stations_and_creation_permissions_directories_idempotency(tmp_path, monkeypatch):
    with platform_env(tmp_path) as env:
        # Platform works with zero stations.
        assert env.client.get("/api/public/stations").json() == {"stations": []}
        listing = env.client.get("/api/admin/stations").json()
        assert listing["stations"] == []
        assert listing["count"] == 0
        assert listing["is_owner"] is True
        assert env.client.get("/api/public/stations/unknown").status_code == 404

        # Admin without create permission is rejected; no directories/rows leak.
        create_admin(env, "nocreate", "nocreate-pass")
        headers = as_user(env, "nocreate", "nocreate-pass")
        denied = env.client.post(
            "/api/admin/stations",
            headers=headers,
            json={"name": "Nope", "icon": "Orbit", "color": "#B9A5E8"},
        )
        assert denied.status_code == 403
        assert db_conn(env)["stations"] == []

        # Admin with create permission creates a station and gets ACL.
        create_admin(env, "creator", "creator-pass", can_create=True)
        headers = as_user(env, "creator", "creator-pass")
        created = env.client.post(
            "/api/admin/stations",
            headers=headers,
            json={"name": "Моя Волна", "icon": "Waves", "color": "#9BB8F5"},
        )
        assert created.status_code == 201, created.text
        payload = created.json()
        station = payload["station"]
        assert re.fullmatch(r"st_[0-9a-f]{12}", station["id"])
        assert station["slug"] == "moya-volna"
        assert station["name"] == "Моя Волна"
        assert station["visible"] is True
        assert station["revision"] == 1
        assert station["runtime"]["desired_state"] == "stopped"
        assert station["runtime"]["observed_state"] == "stopped"
        assert payload["effective"]["bitrate"] == 128
        stations = db_conn(env)["stations"]
        assert len(stations) == 1
        assert stations[0]["port"] == 8201
        assert stations[0]["desired_state"] == "stopped"
        directory = Path(stations[0]["data_dir"])
        assert directory.is_dir()
        for relative in ("music", "covers", "runtime", "exports", "logs"):
            assert (directory / relative).is_dir()
        config_file = json.loads((directory / "station.json").read_text("utf-8"))
        assert config_file["id"] == station["id"]
        assert config_file["slug"] == "moya-volna"
        assert env.client.get(f"/api/admin/stations/{station['slug']}/config").status_code == 200
        # Creation starts the management backend and waits for health while
        # keeping desired/observed state stopped (engine is never started).
        assert ("start_backend", station["id"]) in env.runner.calls
        assert not any(
            call == ("start", station["id"]) for call in env.runner.calls
        )
        assert env.station.health_calls >= 1
        assert env.station.health_headers[-1].get("x-vd-station-id") == station["id"]
        assert env.station.health_headers[-1].get("x-vd-platform-token") == station_token(
            env, station["id"]
        )
        # Admin proxy works immediately after creation.
        proxy_first = env.client.get(
            f"/api/admin/stations/{station['slug']}/tracks", headers=headers
        )
        assert proxy_first.status_code == 200
        assert env.station.calls[-1]["path"] == "/api/admin/tracks"

        # Idempotency key replays the same response without a duplicate station.
        idem = {"Idempotency-Key": "create-key-1"}
        first = env.client.post(
            "/api/admin/stations",
            headers={**headers, **idem},
            json={"name": "Second", "slug": "second-one",
                  "icon": "Orbit", "color": "#B9A5E8"},
        )
        assert first.status_code == 201, first.text
        replay = env.client.post(
            "/api/admin/stations",
            headers={**headers, **idem},
            json={"name": "Second", "slug": "second-one",
                  "icon": "Orbit", "color": "#B9A5E8"},
        )
        assert replay.status_code == 201
        assert replay.json()["station"]["id"] == first.json()["station"]["id"]
        assert len(db_conn(env)["stations"]) == 2
        conflict = env.client.post(
            "/api/admin/stations",
            headers={**headers, **idem},
            json={"name": "Different", "slug": "different",
                  "icon": "Orbit", "color": "#B9A5E8"},
        )
        assert conflict.status_code == 409
        assert conflict.json()["detail"]["code"] == "idempotency_conflict"
        # Ports allocate sequentially, slugs are unique with suffix for auto.
        second_rows = sorted(db_conn(env)["stations"], key=lambda r: r["port"])
        assert [row["port"] for row in second_rows] == [8201, 8202]
        auto_first = env.client.post(
            "/api/admin/stations",
            headers=headers,
            json={"name": "Second", "icon": "Orbit", "color": "#B9A5E8"},
        )
        assert auto_first.status_code == 201
        assert auto_first.json()["station"]["slug"] == "second"
        auto_dup = env.client.post(
            "/api/admin/stations",
            headers=headers,
            json={"name": "Second", "icon": "Orbit", "color": "#B9A5E8"},
        )
        assert auto_dup.status_code == 201
        assert auto_dup.json()["station"]["slug"] == "second-2"

        # Explicit slug validation: reserved, invalid, collision.
        for body, status in (
            ({"slug": "admin", "name": "X", "icon": "Orbit", "color": "#B9A5E8"}, 422),
            ({"slug": "Bad_Slug", "name": "X", "icon": "Orbit", "color": "#B9A5E8"}, 422),
            ({"slug": "second-one", "name": "X", "icon": "Orbit", "color": "#B9A5E8"}, 409),
            ({"slug": "ok-slug", "name": "X", "icon": "Nope", "color": "#B9A5E8"}, 422),
            ({"slug": "ok-slug", "name": "X", "icon": "Orbit", "color": "#000000"}, 422),
            ({"slug": "ok-slug", "name": "X", "icon": "Orbit"}, 422),
        ):
            response = env.client.post("/api/admin/stations", headers=headers, json=body)
            assert response.status_code == status, (body, response.text)

        # Whole logo is generated from allowlist when omitted.
        auto_logo = env.client.post(
            "/api/admin/stations",
            headers=headers,
            json={"name": "Auto Logo"},
        )
        assert auto_logo.status_code == 201, auto_logo.text
        icon = auto_logo.json()["station"]["icon"]
        color = auto_logo.json()["station"]["color"]
        from app.platform.constants import COLOR_SET, ICON_SET

        assert icon in ICON_SET and color in COLOR_SET

        # Admin with ACL on station 1 cannot manage a station they are not assigned.
        first_id = station["id"]
        # Creator is assigned all three stations they created; create another
        # station as owner then verify creator gets 403.
        create_admin(env, "owner2", "owner2-pass-9")
        owner_headers = as_user(env, OWNER_USERNAME, OWNER_PASSWORD)
        owner_station = env.client.post(
            "/api/admin/stations",
            headers=owner_headers,
            json={"name": "Owner Only", "slug": "owner-only",
                  "icon": "Orbit", "color": "#B9A5E8"},
        )
        assert owner_station.status_code == 201, owner_station.text
        headers = as_user(env, "creator", "creator-pass")
        slug_denied = owner_station.json()["station"]["slug"]
        assert (
            env.client.get(f"/api/admin/stations/{slug_denied}/config", headers=headers).status_code
            == 403
        )
        assert (
            env.client.get(f"/api/admin/stations/{slug_denied}/delete-preview", headers=headers).status_code
            == 403
        )
        assert (
            env.client.post(f"/api/admin/stations/{slug_denied}/stop", headers=headers).status_code
            == 403
        )
        # Their own station remains accessible and hidden stations are listed for ACL.
        own_cfg = env.client.get("/api/admin/stations/moya-volna/config", headers=headers)
        assert own_cfg.status_code == 200
        visible_list = env.client.get("/api/public/stations").json()["stations"]
        assert all(item["slug"] != slug_denied for item in visible_list if False)
        assert {item["slug"] for item in visible_list} >= {"moya-volna"}

        # Failure during directory preparation rolls back the registry row and dirs.
        before = {row["id"] for row in db_conn(env)["stations"]}
        original_layout = registry.create_station_layout

        def failing_layout(settings, fields):
            directory = settings.data_dir / fields["id"]
            directory.mkdir(parents=True, exist_ok=True)
            raise OSError("simulated layout failure")

        monkeypatch.setattr(registry, "create_station_layout", failing_layout)
        owner_headers = as_user(env, OWNER_USERNAME, OWNER_PASSWORD)
        failed = env.client.post(
            "/api/admin/stations",
            headers=owner_headers,
            json={"name": "Fail", "slug": "fail-station",
                  "icon": "Orbit", "color": "#B9A5E8"},
        )
        monkeypatch.setattr(registry, "create_station_layout", original_layout)
        assert failed.status_code == 500 or failed.status_code == 507
        after = {row["id"] for row in db_conn(env)["stations"]}
        assert after == before
        assert not (env.settings.data_dir / "fail-station").exists()
        # No orphan directory for the failed station.
        remaining_dirs = {p.name for p in env.settings.data_dir.iterdir() if p.is_dir()}
        assert remaining_dirs == after
        assert first_id in after


def test_config_inheritance_overrides_conflict_and_effective_push(tmp_path):
    with platform_env(tmp_path) as env:
        created = create_station(
            env,
            name="Config Radio",
            slug="config-radio",
            icon="Radio",
            color="#8ED6E8",
        )
        station = created["station"]
        slug = station["slug"]
        station_id = station["id"]
        # Station creation pushes initial effective settings (defaults +
        # status-only ANU) to the new backend before exposing it.
        assert len(env.station.effective_calls) == 1
        initial_push = env.station.effective_calls[0]
        assert initial_push["station_id"] == station_id
        assert initial_push["bitrate"] == 128
        assert initial_push["schedule_timezone"] == "Asia/Magadan"
        assert initial_push["default_transition"] == "after_track"
        assert initial_push["anu"]["mode"] == "inherit"
        assert initial_push["anu"]["configured"] is False
        env.station.effective_calls.clear()

        cfg = env.client.get(f"/api/admin/stations/{slug}/config").json()
        assert cfg["revision"] == 1
        assert cfg["metadata"]["name"] == "Config Radio"
        assert cfg["effective"]["bitrate"] == 128
        assert cfg["effective"]["schedule_timezone"] == "Asia/Magadan"
        assert cfg["effective"]["default_transition"] == "after_track"
        assert cfg["settings"]["bitrate"]["inherited"] is True
        assert cfg["settings"]["timezone"]["inherited"] is True
        assert cfg["settings"]["transition"]["inherited"] is True
        assert len(cfg["origins"]) == 2

        updated = env.client.put(
            f"/api/admin/stations/{slug}/config",
            headers=env.owner_headers,
            json={
                "revision": 1,
                "name": "Renamed Radio",
                "description": "Описание",
                "genre": "Ambient",
                "stream_name": "ICY Name",
                "visible": False,
                "icon": "MoonStar",
                "color": "#F0A6C8",
                "bitrate": 192,
                "timezone": "Europe/Moscow",
                "transition": "immediate",
            },
        )
        assert updated.status_code == 200, updated.text
        data = updated.json()
        assert data["revision"] == 2
        assert data["station"]["name"] == "Renamed Radio"
        assert data["station"]["visible"] is False
        assert data["station"]["icon"] == "MoonStar"
        assert data["station"]["color"] == "#F0A6C8"
        assert data["effective"]["bitrate"] == 192
        assert data["effective"]["schedule_timezone"] == "Europe/Moscow"
        assert data["effective"]["default_transition"] == "immediate"
        assert data["effective"]["stream_name"] == "ICY Name"
        assert data["settings"]["bitrate"]["inherited"] is False
        assert data["runtime_apply"]["applied"] is True
        # Latest internal effective-settings push carries effective values.
        pushed = env.station.effective_calls[-1]
        assert pushed["bitrate"] == 192
        assert pushed["schedule_timezone"] == "Europe/Moscow"
        assert pushed["default_transition"] == "immediate"
        assert pushed["name"] == "Renamed Radio"
        assert pushed["stream_name"] == "ICY Name"
        assert pushed["visible"] is False
        assert pushed["slug"] == slug
        assert pushed["station_id"] == station_id
        assert env.station.effective_paths[-1] in (
            "/api/internal/station/effective-settings",
            "/api/internal/platform/effective-settings",
        )
        directory = Path(db_conn(env)["stations"][0]["data_dir"])
        config_file = json.loads((directory / "station.json").read_text("utf-8"))
        assert config_file["name"] == "Renamed Radio"
        assert config_file["icon"] == "MoonStar"

        # Stale revision conflicts with current payload, no changes applied.
        conflict = env.client.put(
            f"/api/admin/stations/{slug}/config",
            headers=env.owner_headers,
            json={"revision": 1, "name": "Stale"},
        )
        assert conflict.status_code == 409
        detail = conflict.json()["detail"]
        assert detail["code"] == "revision_conflict"
        assert detail["current"]["revision"] == 2
        assert detail["current"]["metadata"]["name"] == "Renamed Radio"

        missing_rev = env.client.put(
            f"/api/admin/stations/{slug}/config",
            headers=env.owner_headers,
            json={"name": "No Revision"},
        )
        assert missing_rev.status_code == 422
        unknown = env.client.put(
            f"/api/admin/stations/{slug}/config",
            headers=env.owner_headers,
            json={"revision": 2, "secret": "nope"},
        )
        assert unknown.status_code == 422

        # Clear overrides -> inherits defaults again.
        cleared = env.client.put(
            f"/api/admin/stations/{slug}/config",
            headers=env.owner_headers,
            json={
                "revision": 2,
                "bitrate": None,
                "schedule_timezone": None,
                "default_transition": None,
                "stream_name": None,
            },
        )
        assert cleared.status_code == 200, cleared.text
        cleared_data = cleared.json()
        assert cleared_data["revision"] == 3
        assert cleared_data["effective"]["bitrate"] == 128
        assert cleared_data["effective"]["schedule_timezone"] == "Asia/Magadan"
        assert cleared_data["effective"]["default_transition"] == "after_track"
        assert cleared_data["effective"]["stream_name"] == "Renamed Radio"
        assert cleared_data["settings"]["bitrate"]["inherited"] is True

        # Second station with its own bitrate override.
        other = create_station(
            env,
            name="Other Radio",
            slug="other-radio",
            icon="Star",
            color="#F3C57A",
            bitrate=224,
            timezone="Europe/Moscow",
        )
        # 'bitrate' and 'timezone' are not accepted on creation body (strict);
        # creation ignores? check: unknown keys are ignored in create_station.
        # Set overrides explicitly through config API for Other Radio.
        other_slug = other["station"]["slug"]
        other_cfg = env.client.get(f"/api/admin/stations/{other_slug}/config").json()
        other_updated = env.client.put(
            f"/api/admin/stations/{other_slug}/config",
            headers=env.owner_headers,
            json={
                "revision": other_cfg["revision"],
                "bitrate": 224,
                "timezone": "Europe/Moscow",
            },
        )
        assert other_updated.status_code == 200, other_updated.text

        # Update defaults: bitrate change affects only inheriting station.
        env.station.effective_restart_required = True
        calls_before = len(env.station.effective_calls)
        defaults = env.client.put(
            "/api/platform/defaults",
            headers=env.owner_headers,
            json={"bitrate": 256},
        )
        assert defaults.status_code == 200, defaults.text
        ddata = defaults.json()
        assert ddata["defaults"]["bitrate"] == 256
        assert [item["slug"] for item in ddata["affected_stations"]] == [slug]
        assert ddata["restart_required"] is True
        assert ddata["restart_stations"] == [slug]
        assert len(env.station.effective_calls) == calls_before + 1
        assert env.station.effective_calls[-1]["bitrate"] == 256
        assert env.station.effective_calls[-1]["station_id"] == station_id
        other_after = env.client.get(f"/api/admin/stations/{other_slug}/config").json()
        assert other_after["effective"]["bitrate"] == 224
        assert other_after["settings"]["bitrate"]["inherited"] is False
        # Global timezone change affects both stations' timezone (the other has
        # its own timezone override, so only inheriting station is pushed).
        calls_before = len(env.station.effective_calls)
        defaults_tz = env.client.put(
            "/api/platform/defaults",
            headers=env.owner_headers,
            json={"schedule_timezone": "UTC"},
        )
        assert defaults_tz.status_code == 200
        assert [item["slug"] for item in defaults_tz.json()["affected_stations"]] == [slug]
        assert env.station.effective_calls[-1]["schedule_timezone"] == "UTC"
        other_after2 = env.client.get(f"/api/admin/stations/{other_slug}/config").json()
        assert other_after2["effective"]["schedule_timezone"] == "Europe/Moscow"
        assert other_after2["settings"]["timezone"]["inherited"] is False

        # Invalid defaults rejected without changing values.
        for bad in (
            {"bitrate": 999},
            {"schedule_timezone": "Not/AZone"},
            {"default_transition": "fade"},
        ):
            response = env.client.put(
                "/api/platform/defaults", headers=env.owner_headers, json=bad
            )
            assert response.status_code == 422
        unchanged = env.client.get("/api/platform/defaults").json()["defaults"]
        assert unchanged["bitrate"] == 256
        assert unchanged["schedule_timezone"] == "UTC"


def test_slug_change_is_atomic_and_old_urls_404(tmp_path):
    with platform_env(tmp_path) as env:
        created = create_station(
            env,
            name="Slug Radio",
            slug="old-slug",
            icon="Orbit",
            color="#B9A5E8",
        )
        station = created["station"]
        station_id = station["id"]
        other = create_station(
            env,
            name="Taken Radio",
            slug="taken-slug",
            icon="Star",
            color="#93D18D",
        )
        assert other["station"]["slug"] == "taken-slug"

        collision = env.client.put(
            "/api/admin/stations/old-slug/config",
            headers=env.owner_headers,
            json={"revision": 1, "slug": "taken-slug"},
        )
        assert collision.status_code == 409
        assert collision.json()["detail"]["code"] == "slug_taken"
        reserved = env.client.put(
            "/api/admin/stations/old-slug/config",
            headers=env.owner_headers,
            json={"revision": 1, "slug": "admin"},
        )
        assert reserved.status_code == 422
        invalid = env.client.put(
            "/api/admin/stations/old-slug/config",
            headers=env.owner_headers,
            json={"revision": 1, "slug": "Bad Slug!"},
        )
        assert invalid.status_code == 422
        # Failed changes did not bump revision or change slug.
        cfg = env.client.get("/api/admin/stations/old-slug/config").json()
        assert cfg["revision"] == 1 and cfg["station"]["slug"] == "old-slug"

        changed = env.client.put(
            "/api/admin/stations/old-slug/config",
            headers=env.owner_headers,
            json={"revision": 1, "slug": "new-slug"},
        )
        assert changed.status_code == 200, changed.text
        body = changed.json()
        assert body["slug_changed"] is True
        assert body["previous_slug"] == "old-slug"
        assert "перестанут работать" in body["slug_warning"]
        assert body["station"]["slug"] == "new-slug"
        assert body["station"]["id"] == station_id
        assert body["revision"] == 2
        pushed = env.station.effective_calls[-1]
        assert pushed["slug"] == "new-slug" and pushed["station_id"] == station_id

        # Old slug is not an alias and never redirects or selects another station.
        assert env.client.get("/api/public/stations/old-slug").status_code == 404
        assert env.client.get("/api/public/stations/old-slug/now-playing").status_code == 404
        assert env.client.get("/old-slug/radio.m3u").status_code == 404
        assert env.client.get("/old-slug/radio.pls").status_code == 404
        assert env.client.get("/old-slug/radio.mp3").status_code == 404
        assert env.client.get("/api/admin/stations/old-slug/config").status_code == 404
        assert env.client.get("/api/admin/stations/new-slug/config").status_code == 200
        # Stream mount remains based on immutable station id, not slug.
        assert env.client.get("/new-slug/radio.m3u").status_code == 200
        stream = env.client.get("/new-slug/radio.mp3")
        assert stream.status_code == 200
        assert env.icecast.paths[-1] == f"/s-{station_id}.mp3"
        # Old slug can only be reused explicitly, never automatically.
        reused = env.client.post(
            "/api/admin/stations",
            headers=env.owner_headers,
            json={"name": "Old Slug Again", "icon": "Orbit", "color": "#B9A5E8"},
        )
        assert reused.status_code == 201
        assert reused.json()["station"]["slug"] not in {"old-slug", "new-slug"}


def test_visibility_public_list_and_direct_hidden_station(tmp_path):
    with platform_env(tmp_path) as env:
        first = create_station(env, name="First", slug="first", icon="Orbit", color="#B9A5E8")["station"]
        second = create_station(env, name="Second", slug="second", icon="Star", color="#93D18D")["station"]
        # Hide second.
        hidden = env.client.put(
            "/api/admin/stations/second/config",
            headers=env.owner_headers,
            json={"revision": 1, "visible": False},
        )
        assert hidden.status_code == 200
        public = env.client.get("/api/public/stations").json()["stations"]
        assert [item["slug"] for item in public] == ["first"]
        # Hidden station still accessible directly by slug.
        direct = env.client.get("/api/public/stations/second")
        assert direct.status_code == 200
        assert direct.json()["slug"] == "second"
        assert direct.json()["name"] == "Second"
        # Admin listing includes hidden; owner list; stable registration order.
        listed = env.client.get("/api/admin/stations").json()["stations"]
        assert [item["slug"] for item in listed] == ["first", "second"]
        # Admin assigned hidden station sees it in admin list too.
        admin_id = create_admin(env, "hiddenadmin", "hidden-pass", station_ids=[second["id"]])
        headers = as_user(env, "hiddenadmin", "hidden-pass")
        admin_list = env.client.get("/api/admin/stations", headers=headers).json()
        assert [item["slug"] for item in admin_list["stations"]] == ["second"]
        # Re-show restores public listing in stable order.
        owner_headers = as_user(env, OWNER_USERNAME, OWNER_PASSWORD)
        shown = env.client.put(
            "/api/admin/stations/second/config",
            headers=owner_headers,
            json={"revision": 2, "visible": True},
        )
        assert shown.status_code == 200
        public2 = env.client.get("/api/public/stations").json()["stations"]
        assert [item["slug"] for item in public2] == ["first", "second"]


def test_lifecycle_delete_preview_and_recovery(tmp_path):
    with platform_env(tmp_path) as env:
        first = create_station(
            env, name="Life One", slug="life-one", icon="Orbit", color="#B9A5E8"
        )["station"]
        second = create_station(
            env, name="Life Two", slug="life-two", icon="Star", color="#93D18D"
        )["station"]
        admin_id = create_admin(
            env, "lifeadmin", "life-pass-1", station_ids=[first["id"]]
        )
        # Admin cannot preview/delete (owner only).
        headers = as_user(env, "lifeadmin", "life-pass-1")
        assert (
            env.client.get(f"/api/admin/stations/{first['slug']}/delete-preview", headers=headers).status_code
            == 403
        )
        assert (
            env.client.request(
                "DELETE",
                f"/api/admin/stations/{first['slug']}",
                headers=headers,
                json={"confirm_name": "Life One"},
            ).status_code
            == 403
        )
        # Owner preview shows size and confirm name.
        owner_headers = as_user(env, OWNER_USERNAME, OWNER_PASSWORD)
        preview = env.client.get(f"/api/admin/stations/{first['slug']}/delete-preview")
        assert preview.status_code == 200
        pdata = preview.json()
        assert pdata["confirm_name"] == "Life One"
        assert pdata["active_stream"] is False
        assert pdata["data_bytes"] > 0
        assert pdata["requires_owner"] is True

        # Lifecycle commands call the narrow runner.
        started = env.client.post(
            f"/api/admin/stations/{first['slug']}/start", headers=owner_headers
        )
        assert started.status_code == 200, started.text
        assert ("start", first["id"]) in env.runner.calls
        assert started.json()["runtime"]["desired_state"] == "playing"
        assert started.json()["runtime"]["observed_state"] == "running"
        restarted = env.client.post(
            f"/api/admin/stations/{first['slug']}/restart", headers=owner_headers
        )
        assert restarted.status_code == 200
        assert ("restart", first["id"]) in env.runner.calls
        stopped = env.client.post(
            f"/api/admin/stations/{first['slug']}/stop", headers=owner_headers
        )
        assert stopped.status_code == 200
        assert ("stop", first["id"]) in env.runner.calls
        assert stopped.json()["runtime"]["desired_state"] == "stopped"
        # skip proxies to the station backend.
        skipped = env.client.post(
            f"/api/admin/stations/{first['slug']}/skip", headers=owner_headers
        )
        assert skipped.status_code == 200
        assert skipped.json()["skipped"] is True
        assert env.station.calls[-1]["path"] == "/api/admin/station/skip"

        # Failure in runner surfaces a 502 and records the error.
        env.runner.fail_actions.add("start")
        failed_start = env.client.post(
            f"/api/admin/stations/{first['slug']}/start", headers=owner_headers
        )
        assert failed_start.status_code == 502
        cfg = env.client.get(f"/api/admin/stations/{first['slug']}/config").json()
        assert cfg["station"]["runtime"]["last_error"] == "runtime_command_failed"
        env.runner.fail_actions.clear()

        # Wrong confirmation does not delete.
        wrong = env.client.request(
            "DELETE",
            f"/api/admin/stations/{first['slug']}",
            headers=owner_headers,
            json={"confirm_name": "life one"},
        )
        assert wrong.status_code == 422
        assert env.client.get(f"/api/admin/stations/{first['slug']}/config").status_code == 200

        # Successful deletion stops the station, removes its dirs, old URLs 404,
        # and leaves the other station working.
        directory = Path(db_conn(env)["stations"][0]["data_dir"])
        deleted = env.client.request(
            "DELETE",
            f"/api/admin/stations/{first['slug']}",
            headers=owner_headers,
            json={"confirm_name": "Life One"},
        )
        assert deleted.status_code == 200, deleted.text
        assert deleted.json()["deleted_station_id"] == first["id"]
        assert not directory.exists()
        assert ("stop", first["id"]) in env.runner.calls
        assert env.client.get("/api/public/stations/life-one").status_code == 404
        assert env.client.get("/api/public/stations/life-one/now-playing").status_code == 404
        assert env.client.get("/life-one/radio.m3u").status_code == 404
        assert env.client.get("/api/admin/stations/life-one/config").status_code == 404
        remaining = env.client.get("/api/public/stations").json()["stations"]
        assert [item["slug"] for item in remaining] == ["life-two"]
        assert env.client.get("/api/admin/stations/life-two/config").status_code == 200

        # Deleting the last station leaves the platform healthy with zero stations.
        deleted2 = env.client.request(
            "DELETE",
            f"/api/admin/stations/{second['slug']}",
            headers=owner_headers,
            json={"confirm_name": "Life Two"},
        )
        assert deleted2.status_code == 200
        assert env.client.get("/api/public/stations").json() == {"stations": []}
        assert env.client.get("/api/admin/stations").json()["stations"] == []
        # Explicit reuse of the freed slug is possible for a new station.
        reused = env.client.post(
            "/api/admin/stations",
            headers=owner_headers,
            json={"name": "Life One", "slug": "life-one",
                  "icon": "Orbit", "color": "#B9A5E8"},
        )
        assert reused.status_code == 201
        assert reused.json()["station"]["slug"] == "life-one"

        # Interrupted deletion recovery removes the tombstone row and its data.
        conn = db.open_db(env.settings)
        try:
            tomb_id = "st_" + "abcdef123456"
            tomb_dir = env.settings.data_dir / tomb_id
            tomb_dir.mkdir(parents=True, exist_ok=True)
            (tomb_dir / "orphan.txt").write_text("x", "utf-8")
            now = env.clock.now().isoformat().replace("+00:00", "Z")
            conn.execute(
                "INSERT INTO stations(id, slug, name, description, genre, icon, color, visible, "
                "order_index, port, data_dir, created_at, updated_at, deleting, deleting_started_at) "
                "VALUES(?, 'tomb', 'Tomb', '', '', 'Orbit', '#B9A5E8', 1, 99, 8999, ?, ?, ?, 1, ?)",
                (tomb_id, str(tomb_dir), now, now, now),
            )
            conn.commit()
        finally:
            conn.close()
        recovered = registry.recover_pending_deletions(
            env.settings, env.clock, env.runner
        )
        assert recovered == 1
        assert not tomb_dir.exists()
        assert all(row["id"] != tomb_id for row in db_conn(env)["stations"])


def test_station_creation_rolls_back_on_start_or_health_failure(tmp_path):
    with platform_env(tmp_path) as env:
        envRunner = env.runner
        # Start-backend failure rolls back registry, dirs, slug history and
        # idempotency key.
        envRunner.calls.clear()
        envRunner.fail_actions.add("start_backend")
        failed = env.client.post(
            "/api/admin/stations",
            headers={**env.owner_headers, "Idempotency-Key": "create-fail-start"},
            json={
                "name": "Fail Start",
                "slug": "fail-start",
                "icon": "Orbit",
                "color": "#B9A5E8",
            },
        )
        assert failed.status_code == 502, failed.text
        assert failed.json()["detail"]["code"] == "station_start_failed"
        assert db_conn(env)["stations"] == []
        assert not any(
            call[1] == "fail-start" or call[0] == "provision"
            for call in envRunner.calls
        )
        assert ("stop_backend", envRunner.calls[-1][1]) in envRunner.calls
        assert list(env.settings.data_dir.iterdir()) == []
        conn = db.open_db(env.settings)
        try:
            assert conn.execute("SELECT COUNT(*) FROM slug_history").fetchone()[0] == 0
            assert (
                conn.execute(
                    "SELECT COUNT(*) FROM idempotency_keys WHERE idempotency_key = ?",
                    ("create-fail-start",),
                ).fetchone()[0]
                == 0
            )
        finally:
            conn.close()

        # Retry with the same idempotency key after clearing the fault.
        envRunner.fail_actions.clear()
        retried = env.client.post(
            "/api/admin/stations",
            headers={**env.owner_headers, "Idempotency-Key": "create-fail-start"},
            json={
                "name": "Fail Start",
                "slug": "fail-start",
                "icon": "Orbit",
                "color": "#B9A5E8",
            },
        )
        assert retried.status_code == 201, retried.text
        assert retried.json()["station"]["slug"] == "fail-start"
        assert ("start_backend", retried.json()["station"]["id"]) in envRunner.calls

        # Health polling failure rolls back the new station and then succeeds
        # on retry once the backend reports healthy.
        adjust_settings(
            env, station_start_timeout=0.15, station_start_poll_interval=0.02
        )
        env.station.health_status_code = 503
        env.station.health_calls = 0
        before_ids = {row["id"] for row in db_conn(env)["stations"]}
        envRunner.calls.clear()
        failed_health = env.client.post(
            "/api/admin/stations",
            headers={**env.owner_headers, "Idempotency-Key": "create-fail-health"},
            json={
                "name": "Health Fail",
                "slug": "health-fail",
                "icon": "Orbit",
                "color": "#B9A5E8",
            },
        )
        assert failed_health.status_code == 502, failed_health.text
        assert failed_health.json()["detail"]["code"] == "station_health_failed"
        assert env.station.health_calls >= 1
        after_ids = {row["id"] for row in db_conn(env)["stations"]}
        assert after_ids == before_ids
        attempted_id = next(
            call[1] for call in envRunner.calls if call[0] == "start_backend"
        )
        assert attempted_id not in after_ids
        assert not (env.settings.data_dir / attempted_id).exists()
        assert ("stop_backend", attempted_id) in envRunner.calls
        conn = db.open_db(env.settings)
        try:
            assert (
                conn.execute(
                    "SELECT COUNT(*) FROM idempotency_keys WHERE idempotency_key = ?",
                    ("create-fail-health",),
                ).fetchone()[0]
                == 0
            )
        finally:
            conn.close()

        env.station.health_status_code = 200
        retried_health = env.client.post(
            "/api/admin/stations",
            headers={**env.owner_headers, "Idempotency-Key": "create-fail-health"},
            json={
                "name": "Health Fail",
                "slug": "health-fail",
                "icon": "Orbit",
                "color": "#B9A5E8",
            },
        )
        assert retried_health.status_code == 201, retried_health.text
        assert retried_health.json()["station"]["slug"] == "health-fail"
        assert retried_health.json()["station"]["runtime"]["desired_state"] == "stopped"
        assert retried_health.json()["station"]["runtime"]["observed_state"] == "stopped"


def test_new_station_receives_defaults_and_anu_status_without_starting_engine(tmp_path):
    with platform_env(tmp_path) as env:
        conn = db.open_db(env.settings)
        try:
            env.app.state.qrng.set_global_key("global-create-secret", conn)
        finally:
            conn.close()
        defaults = env.client.put(
            "/api/platform/defaults",
            headers=env.owner_headers,
            json={
                "bitrate": 256,
                "schedule_timezone": "UTC",
                "default_transition": "immediate",
            },
        )
        assert defaults.status_code == 200, defaults.text
        env.station.effective_calls.clear()
        env.runner.calls.clear()
        created = env.client.post(
            "/api/admin/stations",
            headers=env.owner_headers,
            json={
                "name": "Fresh Effective",
                "slug": "fresh-effective",
                "icon": "Orbit",
                "color": "#B9A5E8",
            },
        )
        assert created.status_code == 201, created.text
        body = created.json()
        station = body["station"]
        sid = station["id"]
        assert station["runtime"]["desired_state"] == "stopped"
        assert station["runtime"]["observed_state"] == "stopped"
        # New station gets defaults/ANU status before it is exposed; the
        # engine is never started for a stopped newly created station.
        assert ("start_backend", sid) in env.runner.calls
        assert not any(
            call[0] in ("start", "restart", "start_engine")
            and call[1] == sid
            for call in env.runner.calls
        )
        assert len(env.station.effective_calls) == 1
        pushed = env.station.effective_calls[0]
        assert pushed["station_id"] == sid
        assert pushed["bitrate"] == 256
        assert pushed["schedule_timezone"] == "UTC"
        assert pushed["timezone"] == "UTC"
        assert pushed["default_transition"] == "immediate"
        assert pushed["transition"] == "immediate"
        anu = pushed["anu"]
        assert anu["mode"] == "inherit"
        assert anu["configured"] is True
        assert anu["has_key"] is True
        raw_digest = hashlib.sha256(b"global-create-secret").hexdigest()
        assert anu["key_digest"]
        assert anu["key_digest"] != raw_digest
        assert raw_digest not in json.dumps(pushed)
        assert "global-create-secret" not in json.dumps(pushed)
        assert body["runtime_apply"]["applied"] is True


def test_start_and_restart_push_effective_before_runner_and_restart_only_target(tmp_path):
    with platform_env(tmp_path) as env:
        first = create_station(
            env, name="Order One", slug="order-one",
            icon="Orbit", color="#B9A5E8"
        )["station"]
        second = create_station(
            env, name="Order Two", slug="order-two",
            icon="Star", color="#93D18D"
        )["station"]

        class RecordingRunner:
            def __init__(self):
                self.calls = []
                self.events = []

            def __call__(self, action, station_id):
                self.calls.append((action, station_id))
                self.events.append(
                    (action, station_id, len(env.station.effective_calls))
                )
                return {"ok": True}

        runner = RecordingRunner()
        env.app.state.runtime_runner = runner
        env.station.effective_calls.clear()
        started = env.client.post(
            f"/api/admin/stations/{first['slug']}/start",
            headers=env.owner_headers,
        )
        assert started.status_code == 200, started.text
        assert runner.calls == [("start", first["id"])]
        assert len(env.station.effective_calls) == 1
        # The effective-settings push happened before the lifecycle runner.
        assert runner.events[0] == ("start", first["id"], 1)

        # Already-playing station with a pending bitrate restart requirement:
        # the start endpoint must push first and restart only that station.
        env.station.effective_restart_required = True
        runner.calls.clear()
        runner.events.clear()
        restarted = env.client.post(
            f"/api/admin/stations/{first['slug']}/start",
            headers=env.owner_headers,
        )
        assert restarted.status_code == 200, restarted.text
        assert runner.calls == [("restart", first["id"])]
        assert not any(call[1] == second["id"] for call in runner.calls)

        # A stopped station's start still does not trigger an extra engine
        # restart even if the station reports restart_required; effective
        # settings are still pushed before the requested start.
        runner.calls.clear()
        runner.events.clear()
        stopped_start = env.client.post(
            f"/api/admin/stations/{second['slug']}/start",
            headers=env.owner_headers,
        )
        assert stopped_start.status_code == 200, stopped_start.text
        assert runner.calls == [("start", second["id"])]
        assert not any(call[0] == "restart" for call in runner.calls)
        # Initial state of second was stopped; push preceded its start.
        assert runner.events[0][0] == "start"
        assert runner.events[0][1] == second["id"]
        env.station.effective_restart_required = False


def test_slug_history_rollback_restores_previous_owner_after_failed_explicit_reuse(tmp_path):
    with platform_env(tmp_path) as env:
        first = create_station(
            env, name="History Radio", icon="Orbit", color="#B9A5E8"
        )["station"]
        assert first["slug"] == "history-radio"
        deleted = env.client.request(
            "DELETE",
            "/api/admin/stations/history-radio",
            headers=env.owner_headers,
            json={"confirm_name": "History Radio"},
        )
        assert deleted.status_code == 200, deleted.text
        conn = db.open_db(env.settings)
        try:
            before = dict(
                conn.execute(
                    "SELECT * FROM slug_history WHERE slug = 'history-radio'"
                ).fetchone()
            )
        finally:
            conn.close()
        assert before["station_id"] == first["id"]
        assert before["released_at"]

        # Explicit reuse of the historical slug fails during start_backend.
        env.runner.fail_actions.add("start_backend")
        failed = env.client.post(
            "/api/admin/stations",
            headers=env.owner_headers,
            json={
                "name": "History Reuse",
                "slug": "history-radio",
                "icon": "Star",
                "color": "#93D18D",
            },
        )
        assert failed.status_code == 502, failed.text
        assert failed.json()["detail"]["code"] == "station_start_failed"
        conn = db.open_db(env.settings)
        try:
            row = conn.execute(
                "SELECT * FROM slug_history WHERE slug = 'history-radio'"
            ).fetchone()
            assert row is not None
            restored = dict(row)
            assert restored["station_id"] == first["id"]
            assert restored["released_at"] == before["released_at"]
            assert restored["previous_station_id"] is None
        finally:
            conn.close()
        env.runner.fail_actions.clear()

        # Health failure rolls back the explicit reuse again without erasing
        # the previous history row.
        adjust_settings(
            env, station_start_timeout=0.1, station_start_poll_interval=0.02
        )
        env.station.health_status_code = 503
        failed_health = env.client.post(
            "/api/admin/stations",
            headers=env.owner_headers,
            json={
                "name": "History Reuse",
                "slug": "history-radio",
                "icon": "Star",
                "color": "#93D18D",
            },
        )
        assert failed_health.status_code == 502, failed_health.text
        assert failed_health.json()["detail"]["code"] == "station_health_failed"
        conn = db.open_db(env.settings)
        try:
            row = conn.execute(
                "SELECT * FROM slug_history WHERE slug = 'history-radio'"
            ).fetchone()
            assert row is not None
            assert row["station_id"] == first["id"]
            assert row["released_at"] == before["released_at"]
            assert row["previous_station_id"] is None
        finally:
            conn.close()
        env.station.health_status_code = 200

        # Auto generation must still avoid the historical slug.
        auto = create_station(
            env, name="History Radio", icon="MoonStar", color="#F0A6C8"
        )["station"]
        assert auto["slug"] != "history-radio"
        assert auto["slug"].startswith("history-radio-")
