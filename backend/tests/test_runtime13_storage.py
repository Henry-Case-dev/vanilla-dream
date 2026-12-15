"""RUNTIME-13 storage transparency, shared reserve and peak accounting tests."""

from __future__ import annotations

import asyncio
import dataclasses
import json
import re
import threading
import urllib.error
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient

from app import db, media, uploads, exports, upload_space
from app.platform import backups, db as platform_db
from app.platform.app import create_platform_app
from app.platform.disk import DiskLedger, MIN_SYSTEM_RESERVE_BYTES
from app.upload_space import UploadSpaceMiddleware
from app.util import ApiError
from tests.helpers import (
    jpeg_bytes,
    silent_mp3_bytes,
    upload_bytes,
    upload_and_get,
    write_mp3,
)
from tests.test_platform_support import (
    adjust_settings,
    create_admin,
    create_station,
    db_conn,
    login,
    platform_env,
    station_token,
)
from tests.test_network08_runtime import (
    PLATFORM_HEADERS,
    PLATFORM_TOKEN,
    STATION_ID,
    _Response,
    _make_runtime_env,
    _platform_client,
)


# ---------------------------------------------------------------------------
# Owner-configured shared reserve
# ---------------------------------------------------------------------------


def test_owner_disk_reserve_setting_validation_persistence_and_all_stations(tmp_path):
    minimum = MIN_SYSTEM_RESERVE_BYTES
    with platform_env(tmp_path, min_free_bytes=minimum, disk_reserve_bytes=None) as env:
        st_a = create_station(
            env, name="Reserve A", slug="reserve-a", icon="Orbit", color="#B9A5E8"
        )["station"]
        st_b = create_station(
            env, name="Reserve B", slug="reserve-b", icon="Star", color="#93D18D"
        )["station"]
        adjust_settings(
            env,
            disk_usage=lambda path: SimpleNamespace(
                total=minimum + 50000, free=minimum + 10000, used=40000
            ),
            min_free_bytes=minimum,
            disk_reserve_bytes=None,
        )

        initial = env.client.get("/api/platform/disk")
        assert initial.status_code == 200, initial.text
        data = initial.json()
        assert data["reserve_bytes"] == minimum
        assert data["system_reserve_bytes"] == minimum
        assert data["min_reserve_bytes"] == minimum
        assert data["default_reserve_bytes"] == minimum
        assert data["persisted"] is False
        assert data["disk"]["system_reserve_bytes"] == minimum
        assert data["disk"]["available_bytes"] == 10000

        # Ordinary station admin cannot read or change platform disk settings.
        create_admin(env, "resadmin", "res-pass-1", station_ids=[st_a["id"]])
        login(env, "resadmin", "res-pass-1")
        assert env.client.get("/api/platform/disk").status_code == 403
        assert (
            env.client.put(
                "/api/platform/disk/reserve",
                headers={"X-CSRF-Token": login(env, "resadmin", "res-pass-1")},
                json={"reserve_bytes": minimum},
            ).status_code
            == 403
        )
        # Restore owner session.
        csrf = login(env, env.owner_username, env.owner_password)
        owner_headers = {"X-CSRF-Token": csrf}
        env.owner_headers = owner_headers

        for invalid in (-1, True, False, "100", 1.5, None, [], {}):
            response = env.client.put(
                "/api/platform/disk/reserve",
                headers=owner_headers,
                json={"reserve_bytes": invalid},
            )
            assert response.status_code == 422, (invalid, response.text)
        for too_low in (0, 1000, minimum - 1):
            low = env.client.put(
                "/api/platform/disk/reserve",
                headers=owner_headers,
                json={"reserve_bytes": too_low},
            )
            assert low.status_code == 422, (too_low, low.text)
            detail = low.json()["detail"]
            assert detail["code"] == "invalid_reserve_bytes"
            assert detail["min_reserve_bytes"] == minimum
            assert detail["reserve_bytes"] == too_low
            assert str(minimum) in detail["fields"]["reserve_bytes"]
            assert "512 МиБ" in detail["message"]
        missing = env.client.put(
            "/api/platform/disk/reserve", headers=owner_headers, json={}
        )
        assert missing.status_code == 422
        # CSRF is enforced on the owner write.
        no_csrf = env.client.put(
            "/api/platform/disk/reserve", json={"reserve_bytes": minimum}
        )
        assert no_csrf.status_code == 403

        saved_value = minimum + 5000
        saved = env.client.put(
            "/api/platform/disk/reserve",
            headers=owner_headers,
            json={"reserve_bytes": saved_value},
        )
        assert saved.status_code == 200, saved.text
        body = saved.json()
        assert body["ok"] is True
        assert body["reserve_bytes"] == saved_value
        assert body["system_reserve_bytes"] == saved_value
        assert body["min_reserve_bytes"] == minimum
        assert body["persisted"] is True
        assert body["disk"]["reserved_bytes"] == 0
        assert body["disk"]["available_bytes"] == 5000
        stored = db_conn(env)["settings"]
        assert stored["disk_reserve_bytes"] == str(saved_value)

        # Stale env floor must not override the persisted setting.
        adjust_settings(env, disk_reserve_bytes=123, min_free_bytes=minimum)
        ledger = env.app.state.disk_ledger
        assert ledger.floor_bytes(env.settings) == saved_value
        ledger.reserve(env.settings, st_a["id"], 5000)
        denied_b = ledger.reserve(env.settings, st_b["id"], 1)
        assert denied_b["ok"] is False
        assert denied_b["floor_bytes"] == saved_value
        assert denied_b["available_bytes"] == 0
        assert ledger.reserved_bytes(st_a["id"]) == 5000
        assert ledger.reserved_bytes(st_b["id"]) == 0
        ledger.release_owner(st_a["id"], settings=env.settings)

        # The alias updates immediately for both stations with no restart.
        alias_value = minimum + 1000
        alias = env.client.put(
            "/api/platform/settings/disk",
            headers=owner_headers,
            json={"system_reserve_bytes": alias_value},
        )
        assert alias.status_code == 200, alias.text
        assert alias.json()["reserve_bytes"] == alias_value
        ok_b = env.client.post(
            "/api/internal/platform/disk/reserve",
            headers={
                "X-VD-Platform-Token": station_token(env, st_b["id"]),
                "X-VD-Station-Id": st_b["id"],
            },
            json={"station_id": st_b["id"], "bytes": 9000},
        )
        assert ok_b.status_code == 200, ok_b.text
        assert ok_b.json()["floor_bytes"] == alias_value
        env.client.post(
            "/api/internal/platform/disk/release",
            headers={"X-VD-Platform-Token": station_token(env, st_b["id"])},
            json={"station_id": st_b["id"], "bytes": 9000},
        )
        # Zero and below-minimum values are rejected and do not change storage.
        zero = env.client.put(
            "/api/platform/disk/reserve",
            headers=owner_headers,
            json={"reserve_bytes": 0},
        )
        assert zero.status_code == 422
        assert db_conn(env)["settings"]["disk_reserve_bytes"] == str(alias_value)
        boundary = env.client.put(
            "/api/platform/disk/reserve",
            headers=owner_headers,
            json={"reserve_bytes": minimum},
        )
        assert boundary.status_code == 200, boundary.text
        assert boundary.json()["reserve_bytes"] == minimum
        assert db_conn(env)["settings"]["disk_reserve_bytes"] == str(minimum)
        conn = platform_db.open_db(env.settings)
        try:
            audit = conn.execute(
                "SELECT action, details FROM audit_log WHERE action = 'platform.disk.reserve.update' ORDER BY id DESC LIMIT 1"
            ).fetchone()
            assert audit is not None
            assert json.loads(audit["details"])["reserve_bytes"] == minimum
        finally:
            conn.close()
        resources = env.client.get("/api/platform/resources").json()
        assert resources["disk"]["system_reserve_bytes"] == minimum
        assert resources["disk"]["reserved_bytes"] == 0
        assert resources["disk"]["available_bytes"] == 10000


def test_default_system_reserve_is_3gib_when_env_not_overridden(tmp_path):
    with platform_env(tmp_path, min_free_bytes=3 * 1024**3, disk_reserve_bytes=None) as env:
        data = env.client.get("/api/platform/disk").json()
        assert data["reserve_bytes"] == 3 * 1024**3
        assert data["default_reserve_bytes"] == 3 * 1024**3


# ---------------------------------------------------------------------------
# Aggregate platform status and own-station reset
# ---------------------------------------------------------------------------


def test_platform_disk_status_aggregate_auth_and_reset_only_own_station(tmp_path):
    with platform_env(tmp_path) as env:
        st_a = create_station(
            env, name="Status A", slug="status-a", icon="Orbit", color="#B9A5E8"
        )["station"]
        st_b = create_station(
            env, name="Status B", slug="status-b", icon="Star", color="#93D18D"
        )["station"]
        id_a, id_b = st_a["id"], st_b["id"]
        token_a = station_token(env, id_a)
        token_b = station_token(env, id_b)
        adjust_settings(
            env,
            disk_usage=lambda path: SimpleNamespace(total=20000, free=10000, used=10000),
            min_free_bytes=0,
            disk_reserve_bytes=1000,
        )
        headers_a = {"X-VD-Platform-Token": token_a, "X-VD-Station-Id": id_a}
        headers_b = {"X-VD-Platform-Token": token_b, "X-VD-Station-Id": id_b}
        ledger = env.app.state.disk_ledger
        assert ledger.reserve(env.settings, id_a, 3000)["ok"] is True
        assert ledger.reserve(env.settings, id_b, 2000)["ok"] is True
        # A gateway backup claim also shares the same aggregate ledger.
        assert ledger.reserve(
            env.settings,
            id_a,
            500,
            owner_id="backup:bk_status",
            kind="backup",
            target=env.settings.backups_dir,
        )["ok"] is True

        # Auth failures: master token, missing station, cross binding.
        assert env.client.get("/internal/platform/disk/status").status_code == 403
        assert (
            env.client.get(
                "/internal/platform/disk/status",
                headers={"X-VD-Platform-Token": env.internal_token},
                params={"station_id": id_a},
            ).status_code
            == 403
        )
        assert (
            env.client.get(
                "/internal/platform/disk/status",
                headers=headers_a,
                params={"station_id": id_b},
            ).status_code
            == 403
        )
        assert (
            env.client.get(
                "/internal/platform/disk/status",
                headers={"X-VD-Platform-Token": token_a},
            ).status_code
            == 403
        )

        status = env.client.get(
            "/internal/platform/disk/status", headers=headers_a
        )
        assert status.status_code == 200, status.text
        data = status.json()
        assert set(data) == {
            "ok",
            "available",
            "total_bytes",
            "used_bytes",
            "free_bytes",
            "reserved_bytes",
            "system_reserve_bytes",
            "available_bytes",
        }
        assert data["ok"] is True and data["available"] is True
        assert data["total_bytes"] == 20000
        assert data["used_bytes"] == 10000
        assert data["free_bytes"] == 10000
        assert data["reserved_bytes"] == 5500
        assert data["system_reserve_bytes"] == 1000
        assert data["available_bytes"] == max(0, 10000 - 1000 - 5500)
        text = status.text
        assert "status-a" not in text and "Status A" not in text
        assert str(env.settings.data_dir) not in text

        # Alias POST returns the same aggregate view.
        alias = env.client.post(
            "/api/internal/platform/disk/status",
            headers=headers_b,
            json={"station_id": id_b},
        )
        assert alias.status_code == 200
        assert alias.json()["reserved_bytes"] == 5500

        # Probe failure is an honest 503, never fake zeros.
        adjust_settings(env, disk_usage=lambda path: (_ for _ in ()).throw(OSError("statvfs")))
        failed = env.client.get(
            "/internal/platform/disk/status", headers=headers_a
        )
        assert failed.status_code == 503
        assert failed.json()["detail"]["code"] == "disk_status_failed"
        assert "total_bytes" not in failed.json().get("detail", {})

        # Restore probe and verify own-station reset leaves foreign/gateway claims.
        adjust_settings(
            env,
            disk_usage=lambda path: SimpleNamespace(total=20000, free=10000, used=10000),
        )
        foreign = env.client.post(
            "/internal/platform/disk/reset",
            headers=headers_b,
            json={"station_id": id_a},
        )
        assert foreign.status_code == 403
        reset_a = env.client.post(
            "/internal/platform/disk/reset",
            headers=headers_a,
            json={"station_id": id_a},
        )
        assert reset_a.status_code == 200, reset_a.text
        rdata = reset_a.json()
        assert rdata["ok"] is True
        assert rdata["released_bytes"] == 3000
        assert ledger.reserved_bytes(id_a) == 0
        assert ledger.reserved_bytes(id_b) == 2000
        assert ledger.reserved_bytes("backup:bk_status") == 500
        # The other station's own claim remains reset-able and kind-scoped.
        reset_b = env.client.post(
            "/api/internal/platform/disk/reset",
            headers=headers_b,
            json={"station_id": id_b},
        )
        assert reset_b.status_code == 200
        assert reset_b.json()["released_bytes"] == 2000
        assert ledger.reserved_bytes("backup:bk_status") == 500


def test_gateway_disk_ledger_endpoints_offload_sync_work_from_event_loop(monkeypatch):
    from app.platform import internal as platform_internal

    main_thread = threading.get_ident()
    seen: list[tuple[str, int]] = []

    class FakeLedger:
        def reserve(self, settings, station_id, amount):
            seen.append(("reserve", threading.get_ident()))
            return {
                "ok": True,
                "reserved_bytes": amount,
                "total_reserved_bytes": amount,
                "available_bytes": 1000,
                "free_bytes": 5000,
                "total_bytes": 10000,
                "floor_bytes": 0,
            }

        def release(self, settings, station_id, amount):
            seen.append(("release", threading.get_ident()))
            return {"ok": True, "released_bytes": amount}

        def status(self, settings):
            seen.append(("status", threading.get_ident()))
            return {
                "ok": True,
                "available": True,
                "total_bytes": 10000,
                "used_bytes": 5000,
                "free_bytes": 5000,
                "reserved_bytes": 0,
                "system_reserve_bytes": 0,
                "available_bytes": 5000,
            }

        def release_station_claims(self, station_id, *, settings=None):
            seen.append(("release_station_claims", threading.get_ident()))
            return {"ok": True, "released_bytes": 0}

    state = SimpleNamespace(
        disk_ledger=FakeLedger(),
        settings=SimpleNamespace(),
    )
    request = SimpleNamespace(app=SimpleNamespace(state=state))

    async def fake_disk_request(req, conn):
        return "st_abc", 123

    async def fake_read_json_optional(req):
        return {"station_id": "st_abc"}

    monkeypatch.setattr(platform_internal, "_disk_request", fake_disk_request)
    monkeypatch.setattr(
        platform_internal, "_require_station_identity", lambda *a, **k: "st_abc"
    )
    monkeypatch.setattr(
        platform_internal, "_read_json_optional", fake_read_json_optional
    )

    async def run():
        await platform_internal._serve_disk_reserve(request, None)
        await platform_internal._serve_disk_release(request, None)
        await platform_internal._serve_disk_status(
            request, None, {"station_id": "st_abc"}
        )
        await platform_internal._serve_disk_reset(request, None)

    asyncio.run(run())
    assert [name for name, _tid in seen] == [
        "reserve",
        "release",
        "status",
        "release_station_claims",
    ]
    assert all(tid != main_thread for _name, tid in seen)


# ---------------------------------------------------------------------------
# Station admin status endpoint + platform mode integration
# ---------------------------------------------------------------------------
# ---------------------------------------------------------------------------
# Station admin status endpoint + platform mode integration
# ---------------------------------------------------------------------------


class _FakePlatformDisk:
    def __init__(self, *, free=10_000_000, total=20_000_000, floor=0, reserved=0):
        self.free = free
        self.total = total
        self.floor = floor
        self.reserved = reserved
        self.calls = []
        self.fail = False
        self.deny_detail = None

    def __call__(self, request, timeout):
        url = request.full_url
        action = "status" if "/status" in url else (
            "reserve" if url.endswith("/reserve") else (
                "release" if url.endswith("/release") else "reset"
            )
        )
        payload = json.loads((request.data or b"{}").decode("utf-8")) if request.data else {}
        self.calls.append({"action": action, "url": url, "payload": payload})
        if self.fail:
            raise urllib.error.URLError("platform down")
        if action == "reset":
            self.reserved = 0
            return _Response({"ok": True})
        if action == "status":
            available = max(0, self.free - self.floor - self.reserved)
            return _Response(
                {
                    "ok": True,
                    "available": True,
                    "total_bytes": self.total,
                    "used_bytes": self.total - self.free,
                    "free_bytes": self.free,
                    "reserved_bytes": self.reserved,
                    "system_reserve_bytes": self.floor,
                    "available_bytes": available,
                }
            )
        amount = int(payload.get("bytes") or 0)
        if action == "reserve":
            available = self.free - self.floor - self.reserved
            if amount > available:
                response = _Response(
                    {
                        "detail": {
                            "code": "insufficient_space",
                            "message": "Недостаточно свободного места на диске.",
                            "available_bytes": max(0, available),
                            "requested_bytes": amount,
                            "free_bytes": self.free,
                            "total_bytes": self.total,
                            "reserved_bytes": self.reserved,
                            "total_reserved_bytes": self.reserved,
                            "floor_bytes": self.floor,
                            "min_free_bytes": self.floor,
                        }
                    }
                )
                response.status = 507
                return response
            self.reserved += amount
        else:
            self.reserved = max(0, self.reserved - amount)
        return _Response(
            {
                "ok": True,
                "reserved_bytes": self.reserved,
                "total_reserved_bytes": self.reserved,
                "available_bytes": max(0, self.free - self.floor - self.reserved),
                "free_bytes": self.free,
                "total_bytes": self.total,
                "floor_bytes": self.floor,
            }
        )


def test_station_admin_storage_disk_non_platform_and_acl(env, admin):
    basic = env.client.get("/api/admin/storage/disk")
    assert basic.status_code == 200, basic.text
    data = basic.json()
    assert data["ok"] is True
    assert data["available"] is True
    for key in (
        "total_bytes",
        "used_bytes",
        "free_bytes",
        "reserved_bytes",
        "system_reserve_bytes",
        "available_bytes",
    ):
        assert isinstance(data[key], int)
    assert data["available_bytes"] == max(
        0, data["free_bytes"] - data["system_reserve_bytes"] - data["reserved_bytes"]
    )
    # Paths/technical details are not exposed.
    assert "music" not in basic.text
    assert str(env.settings.music_dir) not in basic.text


def test_station_admin_storage_disk_platform_mode_and_failure(tmp_path, monkeypatch):
    fake = _FakePlatformDisk(
        free=8000, total=20000, floor=1000, reserved=2500
    )
    monkeypatch.setattr(media, "_platform_urlopen", fake)
    with _platform_client(
        tmp_path, platform_base_url="http://127.0.0.1:8100"
    ) as env:
        env.client.headers.update(PLATFORM_HEADERS)
        # Startup reset was issued on the per-station token/station binding.
        assert any(c["action"] == "reset" for c in fake.calls)
        assert all(
            c["payload"].get("station_id") == STATION_ID or "/status" in c["url"]
            for c in fake.calls
        )
        fake.reserved = 2500
        response = env.client.get("/api/admin/storage/disk")
        assert response.status_code == 200, response.text
        data = response.json()
        assert set(data) == {
            "ok",
            "available",
            "total_bytes",
            "used_bytes",
            "free_bytes",
            "reserved_bytes",
            "system_reserve_bytes",
            "available_bytes",
        }
        assert data["reserved_bytes"] == 2500
        assert data["system_reserve_bytes"] == 1000
        assert data["available_bytes"] == 4500
        status_calls = [c for c in fake.calls if c["action"] == "status"]
        assert status_calls
        # Query-based GET includes station_id and headers carry per-station token.
        assert f"station_id={STATION_ID}" in status_calls[-1]["url"]

        fake.fail = True
        failed = env.client.get("/api/admin/storage/disk")
        assert failed.status_code == 503
        assert failed.json()["detail"]["code"] == "disk_status_unavailable"
        # No fake numeric totals in the failure response.
        assert "available_bytes" not in failed.json().get("detail", {})

        # Stale station claim is reset on station backend startup.
        fake.fail = False
        fake.reserved = 999
        from tests.test_network08_runtime import _make_runtime_env
        runtime = _make_runtime_env(
            tmp_path / "restarted", platform_base_url="http://127.0.0.1:8100"
        )
        with TestClient(runtime.app):
            pass
        assert fake.reserved == 0


def test_platform_reserve_denial_carries_available_bytes_into_upload_error(
    tmp_path, monkeypatch
):
    fake = _FakePlatformDisk(free=5000, total=20000, floor=1000, reserved=3500)
    monkeypatch.setattr(media, "_platform_urlopen", fake)
    with _platform_client(
        tmp_path, platform_base_url="http://127.0.0.1:8100"
    ) as env:
        env.client.headers.update(PLATFORM_HEADERS)
        fake.reserved = 3500
        payload = silent_mp3_bytes(1.0)
        response = upload_bytes(env.client, "denied.mp3", payload, expect=None)
        assert response.status_code == 507, response.text
        detail = response.json()["detail"]
        assert detail["code"] == "not_enough_space"
        assert detail["available_bytes"] == 500
        assert detail["requested_bytes"] >= len(payload)
        assert detail["free_bytes"] == 5000
        assert detail["total_bytes"] == 20000
        assert detail["reserved_bytes"] == 3500
        assert detail["floor_bytes"] == 1000
        assert detail["min_free_bytes"] == 1000
        assert "Доступно для загрузки" in detail["message"]
        assert fake.reserved == 3500
        # Failed upload leaves no local claim or pending file.
        assert media.reserved_bytes(env.settings.pending_dir) == 0
        assert not list(env.settings.pending_dir.iterdir())


def test_platform_mode_does_not_reject_with_stale_station_env_floor(tmp_path, monkeypatch):
    fake = _FakePlatformDisk(free=1_000_000, total=2_000_000, floor=1000, reserved=0)
    monkeypatch.setattr(media, "_platform_urlopen", fake)
    with _platform_client(
        tmp_path,
        platform_base_url="http://127.0.0.1:8100",
        min_free_bytes=10**15,
    ) as env:
        env.client.headers.update(PLATFORM_HEADERS)
        payload = silent_mp3_bytes(1.0)
        response = upload_bytes(env.client, "platform-floor.mp3", payload, expect=201)
        assert response.json()["track"]["size"] == len(payload)
        assert fake.reserved == 0
        assert media.reserved_bytes(env.settings.music_dir) == 0
        assert media.reserved_bytes(env.settings.pending_dir) == 0


# ---------------------------------------------------------------------------
# Multipart peak accounting middleware
# ---------------------------------------------------------------------------


def _scope(
    settings,
    *,
    content_length=None,
    path="/api/admin/tracks/upload",
    method="POST",
    content_type="multipart/form-data; boundary=----test",
):
    headers = [
        (b"content-type", content_type.encode("latin-1")),
    ]
    if content_length is not None:
        headers.append((b"content-length", str(content_length).encode()))
    app = SimpleNamespace(state=SimpleNamespace(settings=settings))
    return {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": method,
        "scheme": "http",
        "path": path,
        "raw_path": path.encode(),
        "query_string": b"",
        "headers": headers,
        "client": ("testclient", 123),
        "server": ("testserver", 80),
        "app": app,
    }


def _control_free(monkeypatch, value):
    state = {"free": int(value)}
    monkeypatch.setattr(media, "disk_free_bytes", lambda directory: state["free"])
    return state


def test_upload_middleware_rejects_before_read_and_releases_claim(settings, monkeypatch):
    _control_free(monkeypatch, 100)
    monkeypatch.setattr(media, "CHUNK_SIZE", 64)
    called = {"downstream": False}

    async def downstream(scope, receive, send):
        called["downstream"] = True
        await JSONResponse({"ok": True})(scope, receive, send)

    middleware = UploadSpaceMiddleware(downstream)
    body = b"x" * 500
    sent = []

    async def receive():
        return {"type": "http.request", "body": body, "more_body": False}

    async def send(message):
        sent.append(message)

    asyncio.run(middleware(_scope(settings, content_length=len(body)), receive, send))
    assert called["downstream"] is False
    start = next(m for m in sent if m["type"] == "http.response.start")
    assert start["status"] == 507
    raw = b"".join(m.get("body", b"") for m in sent if m["type"] == "http.response.body")
    detail = json.loads(raw)["detail"]
    assert detail["code"] == "not_enough_space"
    assert detail["available_bytes"] == 100
    assert "Доступно для загрузки" in detail["message"]
    assert media.reserved_bytes(settings.pending_dir) == 0


def test_upload_middleware_chunked_denial_during_read_cleans_up(settings, monkeypatch):
    state = _control_free(monkeypatch, 1500)
    monkeypatch.setattr(media, "CHUNK_SIZE", 512)
    chunks = [b"a" * 1000, b"b" * 1000]
    index = {"i": 0, "downstream": False}

    async def downstream(scope, receive, send):
        index["downstream"] = True
        while True:
            message = await receive()
            if message["type"] != "http.request":
                break
            body = message.get("body") or b""
            if body:
                # Simulate the spooled temp file consuming real filesystem free space.
                state["free"] = max(0, state["free"] - len(body))
            if not message.get("more_body", False):
                break
        await JSONResponse({"ok": True})(scope, receive, send)

    async def receive():
        if index["i"] >= len(chunks):
            return {"type": "http.request", "body": b"", "more_body": False}
        chunk = chunks[index["i"]]
        index["i"] += 1
        return {
            "type": "http.request",
            "body": chunk,
            "more_body": index["i"] < len(chunks),
        }

    sent = []

    async def send(message):
        sent.append(message)

    middleware = UploadSpaceMiddleware(downstream)
    asyncio.run(middleware(_scope(settings), receive, send))
    assert index["downstream"] is True
    start = next(m for m in sent if m["type"] == "http.response.start")
    assert start["status"] == 507
    raw = b"".join(m.get("body", b"") for m in sent if m["type"] == "http.response.body")
    detail = json.loads(raw)["detail"]
    assert detail["code"] == "not_enough_space"
    assert detail["available_bytes"] == 500
    assert media.reserved_bytes(settings.pending_dir) == 0


def test_upload_middleware_releases_claim_on_success_error_and_abort(settings, monkeypatch):
    state = _control_free(monkeypatch, 10_000)
    monkeypatch.setattr(media, "CHUNK_SIZE", 256)
    body = b"x" * 1000

    async def downstream(scope, receive, send):
        while True:
            message = await receive()
            if message["type"] != "http.request":
                break
            chunk = message.get("body") or b""
            state["free"] -= len(chunk)
            if not message.get("more_body", False):
                break
        await JSONResponse({"ok": True})(scope, receive, send)

    async def send(message):
        return None

    async def receive_ok():
        return {"type": "http.request", "body": body, "more_body": False}

    middleware = UploadSpaceMiddleware(downstream)
    asyncio.run(middleware(_scope(settings, content_length=len(body)), receive_ok, send))
    assert media.reserved_bytes(settings.pending_dir) == 0

    # Downstream error after consuming part of the body still releases the claim.
    async def boom(scope, receive, send):
        await receive()
        raise RuntimeError("handler failed")

    async def receive_part():
        return {"type": "http.request", "body": body[:100], "more_body": True}

    with pytest.raises(RuntimeError):
        asyncio.run(
            UploadSpaceMiddleware(boom)(
                _scope(settings, content_length=len(body)), receive_part, send
            )
        )
    assert media.reserved_bytes(settings.pending_dir) == 0

    # Client abort/cancellation also releases the remaining claim.
    async def cancelled(scope, receive, send):
        await receive()
        raise asyncio.CancelledError()

    with pytest.raises(asyncio.CancelledError):
        asyncio.run(
            UploadSpaceMiddleware(cancelled)(
                _scope(settings, content_length=len(body)), receive_part, send
            )
        )
    assert media.reserved_bytes(settings.pending_dir) == 0


def test_upload_middleware_no_double_charge_for_full_upload(env, admin, monkeypatch):
    payload = silent_mp3_bytes(1.0)
    _control_free(monkeypatch, len(payload) + 4096)
    response = upload_bytes(env.client, "peak.mp3", payload, expect=201)
    assert response.json()["track"]["size"] == len(payload)
    assert media.reserved_bytes(env.settings.pending_dir) == 0
    assert media.reserved_bytes(env.settings.music_dir) == 0


def test_all_multipart_admin_routes_are_guarded(env):
    schema = env.app.openapi()
    multipart_routes = []
    for path, operations in schema["paths"].items():
        for method, operation in operations.items():
            content = ((operation.get("requestBody") or {}).get("content") or {})
            if any(ct.startswith("multipart/form-data") for ct in content):
                multipart_routes.append((method.upper(), path))
    expected = {
        ("POST", "/api/admin/tracks/upload"),
        ("PUT", "/api/admin/tracks/{track_id}"),
        ("POST", "/api/admin/tracks/{track_id}/cover"),
        ("POST", "/api/admin/playlists/{playlist_id}/cover"),
    }
    assert expected <= set(multipart_routes)
    for method, path in multipart_routes:
        concrete = re.sub(r"\{[^/]+\}", "sample-id", path)
        assert upload_space.is_guarded(
            _scope(env.settings, path=concrete, method=method)
        ), (method, path)
    assert not upload_space.is_guarded(
        _scope(
            env.settings,
            path="/api/admin/tracks/sample-id",
            method="PUT",
            content_type="application/json",
        )
    )


def test_upload_middleware_does_not_intercept_json_put(settings, monkeypatch):
    calls = []

    async def downstream(scope, receive, send):
        calls.append((scope["method"], scope["path"]))
        await JSONResponse({"ok": True})(scope, receive, send)

    def unexpected_reserve(*args, **kwargs):
        raise AssertionError("non-multipart JSON PUT must not reserve upload space")

    monkeypatch.setattr(media, "reserve_space", unexpected_reserve)
    sent = []

    async def receive():
        return {"type": "http.request", "body": b'{"title":"x"}', "more_body": False}

    async def send(message):
        sent.append(message)

    asyncio.run(
        UploadSpaceMiddleware(downstream)(
            _scope(
                settings,
                path="/api/admin/tracks/trk-1",
                method="PUT",
                content_type="application/json",
            ),
            receive,
            send,
        )
    )
    assert calls == [("PUT", "/api/admin/tracks/trk-1")]
    assert next(m for m in sent if m["type"] == "http.response.start")["status"] == 200


def test_track_editor_multipart_put_guarded_507_and_success(tmp_path, monkeypatch):
    fake = _FakePlatformDisk(free=10, total=20000, floor=0, reserved=0)
    monkeypatch.setattr(media, "_platform_urlopen", fake)
    with _platform_client(
        tmp_path, platform_base_url="http://127.0.0.1:8100"
    ) as env:
        env.client.headers.update(PLATFORM_HEADERS)
        cover = jpeg_bytes()
        denied = env.client.put(
            "/api/admin/tracks/missing-track",
            data={"title": "Denied", "cover_action": "replace"},
            files={"cover": ("cover.jpg", cover, "image/jpeg")},
        )
        assert denied.status_code == 507, denied.text
        detail = denied.json()["detail"]
        assert detail["code"] == "not_enough_space"
        assert detail["available_bytes"] == 10
        assert "Доступно для загрузки" in detail["message"]
        assert fake.reserved == 0

        # With space available the multipart track editor PUT still works.
        fake.free = 1_000_000
        fake.reserved = 0
        track = upload_and_get(
            env.client,
            write_mp3(
                env.settings.music_dir.parent / "editor-track.mp3",
                title="Old title",
                artist="Artist",
            ),
        )
        fake.reserved = 0
        fake.calls.clear()
        updated = env.client.put(
            f"/api/admin/tracks/{track['id']}",
            data={"title": "New title", "cover_action": "replace"},
            files={"cover": ("cover.jpg", cover, "image/jpeg")},
        )
        assert updated.status_code == 200, updated.text
        assert updated.json()["track"]["title"] == "New title"
        assert any(call["action"] == "reserve" for call in fake.calls)
        assert any(call["action"] == "release" for call in fake.calls)
        assert fake.reserved == 0


def _run_middleware_chunks(
    settings,
    chunks,
    *,
    content_length=None,
    downstream_handler=None,
    on_received=None,
):
    index = {"i": 0}

    async def receive():
        if index["i"] >= len(chunks):
            return {"type": "http.request", "body": b"", "more_body": False}
        chunk = chunks[index["i"]]
        index["i"] += 1
        return {
            "type": "http.request",
            "body": chunk,
            "more_body": index["i"] < len(chunks),
        }

    async def downstream(scope, receive, send):
        if downstream_handler is not None:
            await downstream_handler(scope, receive, send)
            return
        while True:
            message = await receive()
            if message.get("type") != "http.request":
                break
            body = message.get("body") or b""
            if body and on_received is not None:
                on_received(body)
            if not message.get("more_body", False):
                break
        await JSONResponse({"ok": True})(scope, receive, send)

    sent = []

    async def send(message):
        sent.append(message)

    async def run():
        await UploadSpaceMiddleware(downstream)(
            _scope(settings, content_length=content_length), receive, send
        )

    asyncio.run(run())
    return sent


def test_upload_middleware_batches_platform_ledger_calls(tmp_path, monkeypatch):
    runtime = _make_runtime_env(
        tmp_path / "known",
        platform_base_url="http://127.0.0.1:8100",
    )
    batch = 64 * 1024
    monkeypatch.setattr(upload_space, "UPLOAD_SPACE_BATCH_BYTES", batch)
    chunk_size = 4 * 1024
    chunks = [b"x" * chunk_size for _ in range(256)]  # 1 MiB in 256 chunks
    body_length = chunk_size * len(chunks)

    fake = _FakePlatformDisk(
        free=100_000_000, total=200_000_000, floor=0, reserved=0
    )
    monkeypatch.setattr(media, "_platform_urlopen", fake)
    sent = _run_middleware_chunks(
        runtime.settings, chunks, content_length=body_length
    )
    assert next(m for m in sent if m["type"] == "http.response.start")["status"] == 200
    reserves = [c for c in fake.calls if c["action"] == "reserve"]
    releases = [c for c in fake.calls if c["action"] == "release"]
    assert len(reserves) == 1
    assert len(releases) <= body_length // batch + 1
    assert len(fake.calls) < len(chunks) // 4
    assert fake.reserved == 0

    # Unknown length reserves ahead in blocks and still batches releases.
    runtime_chunked = _make_runtime_env(
        tmp_path / "chunked",
        platform_base_url="http://127.0.0.1:8100",
    )
    fake.calls.clear()
    fake.reserved = 0
    sent = _run_middleware_chunks(runtime_chunked.settings, chunks)
    assert next(m for m in sent if m["type"] == "http.response.start")["status"] == 200
    blocks = (body_length + batch - 1) // batch
    reserves = [c for c in fake.calls if c["action"] == "reserve"]
    releases = [c for c in fake.calls if c["action"] == "release"]
    assert len(reserves) <= blocks + 1
    assert len(releases) <= blocks + 1
    assert len(fake.calls) < len(chunks) // 4
    assert fake.reserved == 0


def test_upload_middleware_chunked_block_reservation_never_false_rejects(
    tmp_path, monkeypatch
):
    runtime = _make_runtime_env(
        tmp_path / "tight",
        platform_base_url="http://127.0.0.1:8100",
    )
    fake = _FakePlatformDisk(free=1500, total=5000, floor=0, reserved=0)
    monkeypatch.setattr(media, "_platform_urlopen", fake)

    def on_received(body):
        fake.free = max(0, fake.free - len(body))

    chunks = [b"a" * 1000, b"b" * 1000]
    sent = _run_middleware_chunks(runtime.settings, chunks, on_received=on_received)
    assert next(m for m in sent if m["type"] == "http.response.start")["status"] == 507
    raw = b"".join(m.get("body", b"") for m in sent if m["type"] == "http.response.body")
    detail = json.loads(raw)["detail"]
    assert detail["code"] == "not_enough_space"
    assert detail["available_bytes"] == 500
    assert media.reserved_bytes(runtime.settings.pending_dir) == 0
    assert fake.reserved == 0


def test_upload_middleware_platform_error_flushes_and_releases(tmp_path, monkeypatch):
    runtime = _make_runtime_env(
        tmp_path / "platform-error",
        platform_base_url="http://127.0.0.1:8100",
    )
    monkeypatch.setattr(upload_space, "UPLOAD_SPACE_BATCH_BYTES", 64 * 1024)
    fake = _FakePlatformDisk(
        free=100_000_000, total=200_000_000, floor=0, reserved=0
    )
    monkeypatch.setattr(media, "_platform_urlopen", fake)

    async def boom(scope, receive, send):
        await receive()
        raise RuntimeError("handler failed")

    chunks = [b"x" * 4096 for _ in range(4)]
    with pytest.raises(RuntimeError):
        _run_middleware_chunks(
            runtime.settings,
            chunks,
            content_length=len(chunks) * 4096,
            downstream_handler=boom,
        )
    assert fake.reserved == 0
    assert any(call["action"] == "release" for call in fake.calls)


# ---------------------------------------------------------------------------
# note_written accounting: staging, replacement, exports, backups
# ---------------------------------------------------------------------------
# ---------------------------------------------------------------------------
# note_written accounting: staging, replacement, exports, backups
# ---------------------------------------------------------------------------


def test_staging_and_replacement_hand_back_claim_as_bytes_are_written(env, admin, monkeypatch):
    source = write_mp3(
        env.settings.music_dir.parent / "stage-account.mp3",
        title="Учёт копии",
        artist="Автор",
        seconds=1.0,
    )
    monkeypatch.setattr(media, "CHUNK_SIZE", max(128, source.stat().st_size // 4))
    env.app.state.settings = dataclasses.replace(
        env.app.state.settings, export_reserve_bytes=0
    )
    _control_free(monkeypatch, 10_000_000)
    observed = []
    original_note = media.SpaceReservation.note_written

    def note(self, written):
        observed.append(int(written))
        return original_note(self, written)

    monkeypatch.setattr(media.SpaceReservation, "note_written", note)
    staged = uploads._stage_track_file_reserved(env.settings, source, ".mp3", None, source.stat().st_size)
    assert Path(staged["target"]).exists()
    assert sum(observed) >= source.stat().st_size
    assert len(observed) >= 2
    assert media.reserved_bytes(env.settings.music_dir) == 0

    # Replacement decision also returns the copy claim progressively.
    track = upload_and_get(
        env.client, write_mp3(env.settings.music_dir.parent / "repl-base.mp3", title="Замена", artist="Автор")
    )
    observed.clear()
    pending = env.client.post(
        "/api/admin/tracks/upload",
        files={
            "file": (
                "repl-new.mp3",
                write_mp3(
                    env.settings.music_dir.parent / "repl-new.mp3",
                    title="Замена",
                    artist="Автор",
                    seconds=2.0,
                ).read_bytes(),
                "audio/mpeg",
            )
        },
    )
    # Same tags => pending duplicate; replace it with the target.
    assert pending.status_code == 202, pending.text
    pending_id = pending.json()["pending"]["id"]
    observed.clear()
    replaced = env.client.post(
        f"/api/admin/uploads/{pending_id}/decide",
        json={"action": "replace", "track_id": track["id"]},
    )
    assert replaced.status_code == 200, replaced.text
    assert replaced.json()["status"] == "replaced"
    assert sum(observed) >= source.stat().st_size
    assert media.reserved_bytes(env.settings.music_dir) == 0


def test_single_download_tag_rewrite_hands_back_claim(env, admin, monkeypatch):
    track = upload_and_get(
        env.client, write_mp3(env.settings.music_dir.parent / "tag-account.mp3", title="Теги", artist="Автор")
    )
    monkeypatch.setattr(media, "CHUNK_SIZE", 300)
    conn = db.open_db(env.settings)
    try:
        row = conn.execute("SELECT * FROM tracks WHERE id = ?", (track["id"],)).fetchone()
        source = media.resolve_track_path(env.settings, row)
        directory = env.settings.export_dir / "tmp"
        directory.mkdir(parents=True, exist_ok=True)
        space = media.reserve_space(directory, settings=env.settings)
        observed = []
        original_note = space.note_written

        def wrapped(written):
            observed.append(int(written))
            return original_note(written)

        space.note_written = wrapped  # type: ignore[method-assign]
        try:
            space.ensure(source.stat().st_size)
            destination = directory / "tags-test.mp3"
            exports._rewrite_tags(env.settings, row, source, destination, space=space)
            assert sum(observed) == source.stat().st_size
            assert len(observed) >= 2
            assert space.reserved == 0
            assert destination.exists()
        finally:
            space.release()
        path, _ctype, _disp, cleanup = exports.single_download(
            conn, env.settings, track["id"], "tags", env.clock.now()
        )
        assert path.exists()
        assert cleanup == path
        assert media.reserved_bytes(env.settings.export_dir) == 0
        cleanup.unlink(missing_ok=True)
    finally:
        conn.close()


def test_backup_writer_releases_claim_as_archive_grows(tmp_path, monkeypatch):
    releases = []

    class FakeLedger:
        def __init__(self):
            self.remaining = 1_000_000

        def release(self, settings, station_id, amount, *, owner_id, target=None):
            released = min(self.remaining, int(amount))
            self.remaining -= released
            releases.append((owner_id, released))
            return {"ok": True, "released_bytes": released}

    import tempfile

    ledger = FakeLedger()
    path = tmp_path / "archive.bin"
    writer_target = tmp_path
    with open(path, "wb") as handle:
        writer = backups._LedgerAccountingWriter(
            handle,
            ledger=ledger,
            settings=SimpleNamespace(backups_dir=writer_target),
            station_id="st_x",
            owner_id="backup:bk_test",
            target=writer_target,
        )
        writer.write(b"a" * 70_000)
        assert releases and releases[0][1] >= 64 * 1024
        writer.write(b"b" * 70_000)
        writer.close_accounting()
    assert ledger.remaining == 1_000_000 - sum(item[1] for item in releases)
    assert sum(item[1] for item in releases) >= 140_000


# ---------------------------------------------------------------------------
# Deletion/air management stays available while uploads are refused
# ---------------------------------------------------------------------------


def test_upload_refused_at_reserve_but_track_delete_still_succeeds(env, admin, monkeypatch):
    track = upload_and_get(
        env.client, write_mp3(env.settings.music_dir.parent / "keep.mp3", title="Удаляемый", artist="Автор")
    )
    _control_free(monkeypatch, 0)
    refused = upload_bytes(env.client, "blocked.mp3", silent_mp3_bytes(), expect=None)
    assert refused.status_code == 507
    assert refused.json()["detail"]["code"] == "not_enough_space"
    deleted = env.client.request("DELETE", f"/api/admin/tracks/{track['id']}", json={"mode": "now"})
    assert deleted.status_code == 200, deleted.text
    conn = db.open_db(env.settings)
    try:
        row = conn.execute("SELECT COUNT(*) AS c FROM tracks WHERE id = ?", (track["id"],)).fetchone()
        assert int(row["c"] or 0) == 0
    finally:
        conn.close()


class _SharedPlatformLedger:
    """Minimal per-station platform ledger double with a shared byte limit."""

    def __init__(self, *, limit: int, floor: int = 0) -> None:
        self.limit = limit
        self.floor = floor
        self.owners: dict[str, int] = {}
        self.lock = threading.Lock()

    def total(self) -> int:
        return sum(self.owners.values())

    def __call__(self, request, timeout):
        url = request.full_url
        payload = json.loads((request.data or b"{}").decode("utf-8")) if request.data else {}
        station_id = str(payload.get("station_id") or "")
        if url.endswith("/reset"):
            with self.lock:
                self.owners.pop(station_id, None)
            return _Response({"ok": True})
        if "/status" in url:
            with self.lock:
                total = self.total()
                available = max(0, self.limit - self.floor - total)
                return _Response(
                    {
                        "ok": True,
                        "available": True,
                        "total_bytes": self.limit + 10000,
                        "used_bytes": 10000,
                        "free_bytes": self.limit,
                        "reserved_bytes": total,
                        "system_reserve_bytes": self.floor,
                        "available_bytes": available,
                    }
                )
        amount = int(payload.get("bytes") or 0)
        if url.endswith("/reserve"):
            with self.lock:
                total = self.total()
                current = self.owners.get(station_id, 0)
                available = max(0, self.limit - self.floor - total)
                requested = amount if amount > 0 else current
                if amount > self.limit - self.floor - total:
                    response = _Response(
                        {
                            "detail": {
                                "code": "insufficient_space",
                                "message": "Недостаточно свободного места на диске.",
                                "available_bytes": available,
                                "requested_bytes": amount,
                                "free_bytes": self.limit,
                                "total_bytes": self.limit + 10000,
                                "reserved_bytes": current,
                                "total_reserved_bytes": total,
                                "floor_bytes": self.floor,
                            }
                        }
                    )
                    response.status = 507
                    return response
                if amount > 0:
                    self.owners[station_id] = current + amount
                    total += amount
                return _Response(
                    {
                        "ok": True,
                        "reserved_bytes": current + amount,
                        "total_reserved_bytes": total,
                        "available_bytes": max(0, self.limit - self.floor - total),
                        "free_bytes": self.limit,
                        "total_bytes": self.limit + 10000,
                        "floor_bytes": self.floor,
                    }
                )
        with self.lock:
            current = self.owners.get(station_id, 0)
            released = min(current, amount)
            if current - released > 0:
                self.owners[station_id] = current - released
            else:
                self.owners.pop(station_id, None)
            total = self.total()
            return _Response(
                {
                    "ok": True,
                    "released_bytes": released,
                    "reserved_bytes": current - released,
                    "total_reserved_bytes": total,
                    "available_bytes": max(0, self.limit - self.floor - total),
                    "free_bytes": self.limit,
                    "total_bytes": self.limit + 10000,
                    "floor_bytes": self.floor,
                }
            )


def test_parallel_platform_claims_across_two_stations_respect_shared_boundary(
    tmp_path, monkeypatch
):
    from tests.test_network08_runtime import _make_runtime_env

    ledger = _SharedPlatformLedger(limit=3000, floor=0)
    monkeypatch.setattr(media, "_platform_urlopen", ledger)
    rt_a = _make_runtime_env(
        tmp_path / "station-a",
        station_id="st_aaaaaaaaaaaa",
        station_slug="station-a",
        platform_base_url="http://127.0.0.1:8100",
    )
    rt_b = _make_runtime_env(
        tmp_path / "station-b",
        station_id="st_bbbbbbbbbbbb",
        station_slug="station-b",
        platform_base_url="http://127.0.0.1:8100",
    )
    barrier = threading.Barrier(2)
    observed = threading.Event()
    results: dict[str, str] = {}
    guard = threading.Lock()

    def reserve(label, settings):
        space = media.reserve_space(
            settings.music_dir,
            floor_bytes=10**12,  # stale station env floor must be ignored in platform mode
            settings=settings,
        )
        try:
            barrier.wait(timeout=5)
            space.ensure(2000)
        except ApiError as exc:
            with guard:
                results[label] = f"denied:{exc.code}:{exc.extra.get('available_bytes')}"
            observed.set()
        else:
            with guard:
                results[label] = "ok"
            # Keep the claim live until the other thread observed the boundary.
            observed.wait(timeout=5)
        finally:
            space.release()

    threads = [
        threading.Thread(target=reserve, args=("a", rt_a.settings)),
        threading.Thread(target=reserve, args=("b", rt_b.settings)),
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=20)
    assert sorted(results.values()) == ["denied:not_enough_space:1000", "ok"]
    assert ledger.total() == 0

    # Failure/abort inside a context releases the platform claim as well.
    try:
        with media.reserve_space(rt_a.settings.music_dir, settings=rt_a.settings) as space:
            space.ensure(1234)
            assert ledger.total() == 1234
            raise RuntimeError("cancelled")
    except RuntimeError:
        pass
    assert ledger.total() == 0


def test_upload_middleware_chunked_denial_survives_downstream_exception_handlers(
    settings, monkeypatch
):
    """A 507 raised while reading a chunked body must stay 507, not become 400.

    Starlette/FastAPI body parsers catch ordinary exceptions raised from the
    receive callback and turn them into a generic 400. The middleware carries
    its structured 507 past those handlers using a BaseException transport.
    """

    state = _control_free(monkeypatch, 1500)
    chunks = [b"a" * 1000, b"b" * 1000]
    index = {"i": 0}

    async def downstream_catching_exceptions(scope, receive, send):
        try:
            while True:
                message = await receive()
                if message["type"] != "http.request":
                    break
                body = message.get("body") or b""
                if body:
                    # Spooling the accepted multipart bytes consumes real disk.
                    state["free"] = max(0, state["free"] - len(body))
                if not message.get("more_body", False):
                    break
        except Exception:  # noqa: BLE001 - simulates FastAPI/Starlette parser
            await JSONResponse(
                {"detail": {"code": "bad_request", "message": "Некорректный запрос."}},
                status_code=400,
            )(scope, receive, send)
            return
        await JSONResponse({"ok": True})(scope, receive, send)

    async def receive():
        if index["i"] >= len(chunks):
            return {"type": "http.request", "body": b"", "more_body": False}
        chunk = chunks[index["i"]]
        index["i"] += 1
        return {
            "type": "http.request",
            "body": chunk,
            "more_body": index["i"] < len(chunks),
        }

    sent = []

    async def send(message):
        sent.append(message)

    middleware = UploadSpaceMiddleware(downstream_catching_exceptions)
    asyncio.run(middleware(_scope(settings), receive, send))
    start = next(m for m in sent if m["type"] == "http.response.start")
    assert start["status"] == 507
    raw = b"".join(m.get("body", b"") for m in sent if m["type"] == "http.response.body")
    detail = json.loads(raw)["detail"]
    assert detail["code"] == "not_enough_space"
    assert detail["available_bytes"] == 500
    assert "Доступно для загрузки" in detail["message"]
    assert media.reserved_bytes(settings.pending_dir) == 0


def test_upload_middleware_chunked_507_through_real_fastapi_multipart_parser(
    tmp_path, monkeypatch
):
    """Real FastAPI form parsing must return the middleware's structured 507."""

    class _DenyAfterFirstChunk:
        def __init__(self) -> None:
            self.reserved = 0
            self.noted = 0
            self.released = False

        def _available(self) -> int:
            return max(0, 1500 - self.noted - self.reserved)

        def ensure(self, total: int) -> None:
            if self.reserved + total - self.noted > 1500:
                raise ApiError(
                    507,
                    "not_enough_space",
                    "Недостаточно свободного места на диске для загрузки файла. "
                    f"Доступно для загрузки: {self._available()} Б.",
                    extra={
                        "available_bytes": self._available(),
                        "requested_bytes": total,
                    },
                )
            self.reserved = max(self.reserved, self.noted + total)

        def note_written(self, amount: int) -> None:
            self.noted += amount
            self.reserved = max(0, self.noted + self.reserved - amount)

        def release(self) -> None:
            self.released = True

    space = _DenyAfterFirstChunk()
    monkeypatch.setattr(media, "reserve_space", lambda *a, **k: space)
    app = FastAPI()
    app.state.settings = SimpleNamespace(
        pending_dir=tmp_path / "pending",
        music_dir=tmp_path,
        min_free_bytes=0,
        platform_base_url=None,
        platform_internal_token="",
        station_id="",
    )

    async def _upload(request: Request):
        await request.form()
        return JSONResponse({"ok": True})

    app.post("/api/admin/tracks/upload")(_upload)
    boundary = "----runtime13"
    prefix = (
        f"--{boundary}\r\n"
        'Content-Disposition: form-data; name="file"; filename="chunked.mp3"\r\n'
        "Content-Type: audio/mpeg\r\n\r\n"
    ).encode()
    suffix = f"\r\n--{boundary}--\r\n".encode()
    chunks = [prefix + b"a" * 400, b"a" * 600 + b"b" * 1200 + suffix]
    index = {"i": 0}

    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": "/api/admin/tracks/upload",
        "raw_path": b"/api/admin/tracks/upload",
        "query_string": b"",
        "root_path": "",
        "server": ("test", 80),
        "client": ("test", 80),
        "headers": [
            (
                b"content-type",
                f"multipart/form-data; boundary={boundary}".encode(),
            ),
            (b"transfer-encoding", b"chunked"),
        ],
        "app": app,
    }

    async def receive():
        if index["i"] >= len(chunks):
            return {"type": "http.request", "body": b"", "more_body": False}
        chunk = chunks[index["i"]]
        index["i"] += 1
        return {
            "type": "http.request",
            "body": chunk,
            "more_body": index["i"] < len(chunks),
        }

    sent = []

    async def send(message):
        sent.append(message)

    middleware = UploadSpaceMiddleware(app)
    asyncio.run(middleware(scope, receive, send))
    start = next(m for m in sent if m["type"] == "http.response.start")
    assert start["status"] == 507
    raw = b"".join(
        m.get("body", b"") for m in sent if m["type"] == "http.response.body"
    )
    detail = json.loads(raw)["detail"]
    assert detail["code"] == "not_enough_space"
    assert isinstance(detail["available_bytes"], int)
    assert detail["available_bytes"] >= 0
    assert (
        f"Доступно для загрузки: {detail['available_bytes']} Б"
        in detail["message"]
    )
    assert space.released is True
