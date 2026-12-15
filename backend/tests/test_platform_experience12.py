"""Targeted FIX-01/FIX-02/FIX-03.3 regression tests for 2.0.1."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import os
import shutil
import socket
import sqlite3
import threading
import time
from pathlib import Path

import httpx
import pytest

from app.platform import accounts, db, origins, registry
from app.platform.app import create_platform_app
from app.platform.proxy import _safe_header_value
from app.platform.runtime import RuntimeCommandError, RuntimeRunner, make_runner
from tests.helpers import short_temp_dir
from tests.test_platform_support import (
    FakeClock,
    FakeRunner,
    OWNER_PASSWORD,
    OWNER_USERNAME,
    make_settings,
    platform_env,
    create_admin,
    login,
)


def _owner(Context, env) -> dict:
    return env.owner_headers


def _create_station(env, body: dict, headers=None):
    return env.client.post(
        "/api/admin/stations",
        headers=env.owner_headers if headers is None else headers,
        json=body,
    )


# ---------------------------------------------------------------------------
# FIX-01 durable lifecycle / worker IPC
# ---------------------------------------------------------------------------


class _FakeWorker:
    def __init__(self, path: Path, secret: bytes) -> None:
        self.path = path
        self.secret = secret
        self.records: list[dict] = []
        self.responses: list[dict] | None = None
        self.error: dict | None = None
        self._stop = threading.Event()
        self._server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self._server.bind(str(path))
        self._server.listen(8)
        self._server.settimeout(0.1)
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                conn, _ = self._server.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            with conn:
                raw = b""
                while b"\n" not in raw and len(raw) < 64 * 1024:
                    chunk = conn.recv(4096)
                    if not chunk:
                        break
                    raw += chunk
                request = json.loads(raw.split(b"\n", 1)[0].decode("utf-8"))
                self.records.append(request)
                if self.responses is not None:
                    response = self.responses.pop(0)
                elif self.error is not None:
                    response = {
                        "ok": False,
                        "action": request.get("action", ""),
                        "code": self.error.get("code", "command_failed"),
                        "correlation_id": request.get("correlation_id", ""),
                        "detail": self.error.get("detail", ""),
                    }
                else:
                    response = {
                        "ok": True,
                        "action": request.get("action", ""),
                        "code": "ok",
                        "correlation_id": request.get("correlation_id", ""),
                    }
                conn.sendall(json.dumps(response).encode("utf-8") + b"\n")

    def close(self) -> None:
        self._stop.set()
        try:
            self._server.close()
        except OSError:
            pass
        self._thread.join(timeout=2)


def test_runtime_runner_worker_ipc_auth_actions_and_errors(tmp_path):
    secret = bytes(range(32))
    (tmp_path / "platform.secret").write_bytes(secret)
    socket_dir = short_temp_dir("vd-worker-")
    socket_path = socket_dir / "provision.sock"
    worker = None
    try:
        worker = _FakeWorker(socket_path, secret)
        settings = make_settings(
            tmp_path,
            provision_socket=str(socket_path),
            runtime_command="/bin/true",
        )
        runner = make_runner(settings)
        assert isinstance(runner, RuntimeRunner)
        result = runner.provision(
            "st_abcdef123456", "radio-one", 8201, "Радио Волна"
        )
        assert result["ok"] is True
        assert result["action"] == "provision"
        assert result["correlation_id"]
        request = worker.records[-1]
        expected_token = hmac.new(
            secret, b"provision-worker", hashlib.sha256
        ).hexdigest()
        assert request["token"] == expected_token
        assert request["action"] == "provision"
        assert request["station_id"] == "st_abcdef123456"
        assert request["slug"] == "radio-one"
        assert request["port"] == 8201
        assert request["name"] == "Радио Волна"
        assert set(request) <= {
            "token",
            "action",
            "station_id",
            "slug",
            "port",
            "name",
            "correlation_id",
        }

        started = runner("start_backend", "st_abcdef123456")
        assert started["correlation_id"]
        start_request = worker.records[-1]
        assert start_request["action"] == "start_backend"
        assert "slug" not in start_request and "port" not in start_request

        worker.error = {
            "code": "command_failed",
            "detail": "safe worker journal detail " + "x" * 500,
        }
        with pytest.raises(RuntimeCommandError) as excinfo:
            runner("start", "st_abcdef123456")
        assert excinfo.value.code == "command_failed"
        assert excinfo.value.correlation_id
    finally:
        if worker is not None:
            worker.close()
        shutil.rmtree(socket_dir, ignore_errors=True)


class _SlowProvisionRunner(FakeRunner):
    def __init__(self, started: threading.Event, release: threading.Event) -> None:
        super().__init__()
        self.started = started
        self.release = release
        self.provision_calls = 0

    def provision(self, station_id, slug, port, name):
        self.calls.append(("provision", station_id))
        self.provision_calls += 1
        self.started.set()
        assert self.release.wait(5.0)
        return {"ok": True}

    def deprovision(self, station_id):
        self.calls.append(("deprovision", station_id))
        return {"ok": True}


def test_create_station_short_lock_hides_pending_and_idempotency_waits(tmp_path):
    with platform_env(tmp_path) as env:
        started = threading.Event()
        release = threading.Event()
        runner = _SlowProvisionRunner(started, release)
        env.app.state.runtime_runner = runner

        outcome: dict = {}

        def create_first():
            outcome["response"] = env.client.post(
                "/api/admin/stations",
                headers={**env.owner_headers, "Idempotency-Key": "slow-key"},
                json={
                    "name": "Slow Radio",
                    "slug": "slow-radio",
                    "icon": "Orbit",
                    "color": "#B9A5E8",
                },
            )

        thread = threading.Thread(target=create_first)
        thread.start()
        assert started.wait(5.0)
        # While provisioning is in flight: no write lock blocks another
        # mutation, and pending rows are invisible to public/admin catalogs.
        t0 = time.monotonic()
        defaults = env.client.get("/api/platform/defaults")
        assert defaults.status_code == 200
        assert time.monotonic() - t0 < 2.0
        assert env.client.get("/api/public/stations").json()["stations"] == []
        assert env.client.get("/api/admin/stations").json()["stations"] == []
        assert env.client.get("/api/public/stations/slow-radio").status_code == 404
        assert env.client.get("/api/admin/stations/slow-radio/config").status_code == 404
        pending_row = None
        conn = db.open_db(env.settings)
        try:
            pending_row = conn.execute(
                "SELECT * FROM stations WHERE slug = 'slow-radio'"
            ).fetchone()
        finally:
            conn.close()
        assert pending_row is not None
        assert pending_row["provision_state"] == "pending"

        # Concurrent same-key replay must wait for readiness, not duplicate or
        # return a false 201 with a hidden pending station.
        replay: dict = {}

        def replay_call():
            replay["response"] = env.client.post(
                "/api/admin/stations",
                headers={**env.owner_headers, "Idempotency-Key": "slow-key"},
                json={
                    "name": "Slow Radio",
                    "slug": "slow-radio",
                    "icon": "Orbit",
                    "color": "#B9A5E8",
                },
            )

        replay_thread = threading.Thread(target=replay_call)
        replay_thread.start()
        time.sleep(0.15)
        assert replay_thread.is_alive()
        release.set()
        thread.join(timeout=10.0)
        replay_thread.join(timeout=10.0)
        assert outcome["response"].status_code == 201, outcome["response"].text
        first_body = outcome["response"].json()
        assert replay["response"].status_code == 201, replay["response"].text
        assert replay["response"].json()["station"]["id"] == first_body["station"]["id"]
        assert runner.provision_calls == 1
        rows = env.client.get("/api/public/stations").json()["stations"]
        assert [item["slug"] for item in rows] == ["slow-radio"]


def test_create_station_repairable_cleanup_and_retry(tmp_path):
    with platform_env(tmp_path) as env:
        env.runner.fail_actions.add("start_backend")
        env.runner.fail_actions.add("stop_backend")
        failed = env.client.post(
            "/api/admin/stations",
            headers={**env.owner_headers, "Idempotency-Key": "repair-key"},
            json={
                "name": "Repair Radio",
                "slug": "repair-radio",
                "icon": "Orbit",
                "color": "#B9A5E8",
            },
        )
        assert failed.status_code == 502, failed.text
        detail = failed.json()["detail"]
        assert detail["code"] == "station_start_failed"
        assert "Изменения отменены" not in detail["message"]
        assert detail.get("repairable") is True
        assert detail.get("error_id")
        assert detail.get("correlation_id")
        assert "boom" not in json.dumps(detail)
        conn = db.open_db(env.settings)
        try:
            row = conn.execute(
                "SELECT * FROM stations WHERE slug = 'repair-radio'"
            ).fetchone()
            assert row is not None
            assert row["provision_state"] == "failed"
            assert row["provision_error_id"] == detail["error_id"]
            failed_id = row["id"]
            assert conn.execute("SELECT COUNT(*) FROM idempotency_keys").fetchone()[0] == 0
        finally:
            conn.close()
        assert Path(env.settings.data_dir / failed_id).is_dir()
        assert env.client.get("/api/public/stations").json()["stations"] == []
        assert env.client.get("/api/admin/stations").json()["stations"] == []
        assert env.client.get("/api/public/stations/repair-radio").status_code == 404

        env.runner.fail_actions.clear()
        retried = env.client.post(
            "/api/admin/stations",
            headers={**env.owner_headers, "Idempotency-Key": "repair-key"},
            json={
                "name": "Repair Radio",
                "slug": "repair-radio",
                "icon": "Orbit",
                "color": "#B9A5E8",
            },
        )
        assert retried.status_code == 201, retried.text
        new_id = retried.json()["station"]["id"]
        assert new_id != failed_id
        assert not Path(env.settings.data_dir / failed_id).exists()
        conn = db.open_db(env.settings)
        try:
            rows = conn.execute("SELECT id, provision_state FROM stations").fetchall()
            assert [(r["id"], r["provision_state"]) for r in rows] == [(new_id, "ready")]
            assert conn.execute(
                "SELECT COUNT(*) FROM slug_history WHERE station_id = ?", (failed_id,)
            ).fetchone()[0] == 0
        finally:
            conn.close()


def test_recover_pending_and_failed_creations_at_startup(tmp_path):
    with platform_env(tmp_path) as env:
        ready = _create_station(
            env,
            {
                "name": "Existing",
                "slug": "existing",
                "icon": "Orbit",
                "color": "#B9A5E8",
            },
        )
        assert ready.status_code == 201
        existing = ready.json()["station"]
        now = "2026-12-14T10:00:00Z"
        pending_id = "st_111111111111"
        failed_id = "st_222222222222"
        for sid, slug, state in (
            (pending_id, "pending-gone", "pending"),
            (failed_id, "failed-gone", "failed"),
        ):
            directory = env.settings.data_dir / sid
            directory.mkdir(parents=True)
            (directory / "orphan").write_text("x", encoding="utf-8")
            conn = db.open_db(env.settings)
            try:
                with db.transaction(conn):
                    conn.execute(
                        "INSERT INTO stations(id, slug, name, description, genre, icon, color, "
                        "visible, order_index, port, data_dir, created_at, updated_at, "
                        "provision_state, provision_started_at, provision_fence) "
                        "VALUES(?, ?, 'X', '', '', 'Orbit', '#B9A5E8', 1, 99, ?, ?, ?, ?, ?, ?, 1)",
                        (
                            sid,
                            slug,
                            8990 if sid == pending_id else 8991,
                            str(directory),
                            now,
                            now,
                            state,
                            now,
                        ),
                    )
                    registry.record_slug_history(conn, slug, sid, now)
            finally:
                conn.close()
        recovered = registry.recover_pending_creations(
            env.settings, env.clock, env.runner
        )
        assert recovered == 2
        conn = db.open_db(env.settings)
        try:
            rows = conn.execute("SELECT id FROM stations").fetchall()
            assert [row["id"] for row in rows] == [existing["id"]]
            assert conn.execute(
                "SELECT COUNT(*) FROM slug_history WHERE slug IN ('pending-gone', 'failed-gone')"
            ).fetchone()[0] == 0
        finally:
            conn.close()
        assert not (env.settings.data_dir / pending_id).exists()
        assert not (env.settings.data_dir / failed_id).exists()


# ---------------------------------------------------------------------------
# FIX-02 canonical origin roles
# ---------------------------------------------------------------------------


def _invitation_payload(env, **body):
    response = env.client.post(
        "/api/platform/invitations", headers=env.owner_headers, json=body
    )
    assert response.status_code == 201, response.text
    return response.json()


def test_origin_roles_ignore_env_order_and_persist_owner_primary_change(tmp_path):
    with platform_env(
        tmp_path,
        public_base_url="https://radio.example.test",
        public_origins=(
            "https://reserve.example.test",
            "https://radio.example.test",
        ),
    ) as env:
        created = _create_station(
            env,
            {
                "name": "Origin Radio",
                "slug": "origin-radio",
                "icon": "Orbit",
                "color": "#B9A5E8",
            },
        )
        assert created.status_code == 201, created.text
        station_id = created.json()["station"]["id"]
        origins = created.json()["station"]["origins"]
        assert [item["origin"] for item in origins] == [
            "https://radio.example.test",
            "https://reserve.example.test",
        ]
        assert origins[0]["primary"] is True and origins[0]["role"] == "primary"
        assert origins[1]["reserve"] is True and origins[1]["role"] == "reserve"

        public_station = env.client.get("/api/public/stations/origin-radio").json()
        assert public_station["urls"]["stream"].startswith(
            "https://radio.example.test/"
        )
        assert public_station["primary_url"] == "https://radio.example.test"
        assert public_station["reserve_url"] == "https://reserve.example.test"
        domains = env.client.get("/api/platform/domains").json()
        assert domains["primary_url"] == "https://radio.example.test"
        assert domains["reserve_url"] == "https://reserve.example.test"
        assert domains["configured"]["public_base_url"] == "https://radio.example.test"
        assert [item["origin"] for item in domains["origins"]] == [
            "https://radio.example.test",
            "https://reserve.example.test",
        ]

        invitation = _invitation_payload(
            env, station_ids=[station_id], can_create=False, ttl_hours=24
        )
        token = invitation["token"]
        assert invitation["primary_url"] == (
            f"https://radio.example.test/invite/{token}"
        )
        assert invitation["reserve_url"] == (
            f"https://reserve.example.test/invite/{token}"
        )
        assert invitation["links"]["primary_link"]["role"] == "primary"
        assert invitation["links"]["reserve_link"]["role"] == "reserve"

        # Admin cannot change the platform primary; invalid values are rejected.
        create_admin(env, "plainadmin", "plain-pass-1")
        admin_headers = {
            "X-CSRF-Token": login(env, "plainadmin", "plain-pass-1")
        }
        denied = env.client.put(
            "/api/platform/domains/primary",
            headers=admin_headers,
            json={"primary_url": "https://reserve.example.test"},
        )
        assert denied.status_code == 403
        owner_csrf = login(env, OWNER_USERNAME, OWNER_PASSWORD)
        owner_headers = {"X-CSRF-Token": owner_csrf}
        invalid = env.client.put(
            "/api/platform/domains/primary",
            headers=owner_headers,
            json={"primary_url": "https://untrusted.example.test"},
        )
        assert invalid.status_code == 422
        changed = env.client.put(
            "/api/platform/domains/primary",
            headers=owner_headers,
            json={"primary_url": "https://reserve.example.test"},
        )
        assert changed.status_code == 200, changed.text
        assert changed.json()["primary_url"] == "https://reserve.example.test"
        assert changed.json()["reserve_url"] == "https://radio.example.test"
        assert env.station.effective_calls[-1]["public_base_url"] == (
            "https://reserve.example.test"
        )
        assert env.client.get("/api/public/stations/origin-radio").json()["urls"][
            "stream"
        ].startswith("https://reserve.example.test/")
        m3u = env.client.get("/origin-radio/radio.m3u")
        assert "https://reserve.example.test/origin-radio/radio.mp3" in m3u.text
        reset = env.client.post(
            f"/api/platform/accounts/{env.owner['id']}/reset-password",
            headers=owner_headers,
        )
        assert reset.status_code == 201, reset.text
        rlinks = reset.json()["links"]
        assert rlinks["primary_link"]["origin"] == "https://reserve.example.test"
        assert rlinks["reserve_link"]["origin"] == "https://radio.example.test"
        assert rlinks["primary_url"] == (
            f"https://reserve.example.test/reset/{reset.json()['token']}"
        )
        assert rlinks["reserve_url"] == (
            f"https://radio.example.test/reset/{reset.json()['token']}"
        )

    # Restart with a different env seed/order keeps the persisted preference.
    with platform_env(
        tmp_path,
        bootstrap_owner=False,
        public_base_url="https://radio.example.test",
        public_origins=(
            "https://radio.example.test",
            "https://reserve.example.test",
        ),
    ) as env2:
        assert env2.client.get("/api/platform/domains").status_code == 401
        csrf = login(env2, OWNER_USERNAME, OWNER_PASSWORD)
        headers = {"X-CSRF-Token": csrf}
        domains = env2.client.get("/api/platform/domains", headers=headers).json()
        assert domains["primary_url"] == "https://reserve.example.test"
        public_station = env2.client.get("/api/public/stations/origin-radio").json()
        assert public_station["urls"]["stream"].startswith(
            "https://reserve.example.test/"
        )


def test_origin_backfill_from_station_db_preserves_existing_data(tmp_path):
    settings = make_settings(
        tmp_path,
        public_base_url="https://reserve.example.test",
        public_origins=(
            "https://reserve.example.test",
            "https://radio.example.test",
        ),
    )
    settings.ensure_directories()
    db.init_db(settings)
    station_id = "st_aaaaaaaaaaaa"
    directory = settings.data_dir / station_id
    directory.mkdir(parents=True)
    station_conn = sqlite3.connect(directory / "app.db")
    try:
        station_conn.execute("CREATE TABLE settings(key TEXT PRIMARY KEY, value TEXT)")
        station_conn.execute(
            "INSERT INTO settings(key, value) VALUES('public_base_url', 'https://radio.example.test')"
        )
        station_conn.commit()
    finally:
        station_conn.close()
    conn = db.open_db(settings)
    try:
        with db.transaction(conn):
            conn.execute(
                "INSERT INTO stations(id, slug, name, description, genre, icon, color, "
                "visible, order_index, port, data_dir, created_at, updated_at) "
                "VALUES(?, 'legacy', 'Legacy', '', '', 'Orbit', '#B9A5E8', 1, 0, 8201, ?, ?, ?)",
                (
                    station_id,
                    str(directory),
                    "2026-01-01T00:00:00Z",
                    "2026-01-01T00:00:00Z",
                ),
            )
    finally:
        conn.close()
    with platform_env(tmp_path, settings=settings) as env:
        conn = db.open_db(settings)
        try:
            stored = conn.execute(
                "SELECT value FROM platform_settings WHERE key = 'public_primary_url'"
            ).fetchone()
            assert stored is not None
            assert stored["value"] == "https://radio.example.test"
            # Other existing platform/station data is not reset.
            assert conn.execute("SELECT COUNT(*) FROM accounts").fetchone()[0] >= 1
        finally:
            conn.close()
        domains = env.client.get("/api/platform/domains").json()
        assert domains["primary_url"] == "https://radio.example.test"
        invitation = _invitation_payload(
            env, station_ids=[station_id], can_create=False, ttl_hours=24
        )
        assert invitation["primary_url"].startswith("https://radio.example.test/")
        assert invitation["reserve_url"].startswith("https://reserve.example.test/")
        station_conn = sqlite3.connect(directory / "app.db")
        try:
            value = station_conn.execute(
                "SELECT value FROM settings WHERE key = 'public_base_url'"
            ).fetchone()[0]
            assert value == "https://radio.example.test"
        finally:
            station_conn.close()


def test_cors_allowlist_untrusted_hosts_and_legacy_roots(tmp_path):
    with platform_env(tmp_path) as env:
        created = _create_station(
            env,
            {
                "name": "Cors Radio",
                "slug": "cors-radio",
                "icon": "Orbit",
                "color": "#B9A5E8",
            },
        )
        assert created.status_code == 201
        bad_host = env.client.get(
            "/api/public/stations",
            headers={"Host": "evil.example.test"},
        )
        assert bad_host.status_code == 421
        bad_origin = env.client.get(
            "/api/public/stations",
            headers={
                "Host": "radio.example.test",
                "Origin": "https://evil.example.test",
            },
        )
        assert bad_origin.status_code == 403
        env.client.cookies.clear()
        good = env.client.get(
            "/api/public/stations",
            headers={
                "Host": "radio.example.test",
                "Origin": "https://reserve.example.test",
            },
        )
        assert good.status_code == 200
        assert good.headers["access-control-allow-origin"] == "https://reserve.example.test"
        for legacy in (
            "/radio.mp3",
            "/radio.m3u",
            "/radio.pls",
            "/api/public/now-playing",
            "/api/public/history",
        ):
            assert env.client.get(legacy).status_code == 404


# ---------------------------------------------------------------------------
# FIX-03.3 UTF-8 ICY headers, conditional Icy-MetaData, HEAD/disconnect
# ---------------------------------------------------------------------------


def test_safe_header_value_preserves_utf8_and_rejects_controls():
    cyrillic = "Радио Волна"
    safe = _safe_header_value(cyrillic)
    assert safe.encode("latin-1") == cyrillic.encode("utf-8")
    assert safe.encode("latin-1").decode("utf-8") == cyrillic
    hostile = _safe_header_value("Evil\r\nInjected: yes\x00\u0007")
    assert "\r" not in hostile and "\n" not in hostile and "\x00" not in hostile
    assert hostile.encode("latin-1").decode("utf-8") == "Evil Injected: yes"
    assert _safe_header_value("\r\n\x00   ") == ""


def test_proxy_stream_icy_unicode_conditional_metadata_head_and_domains(tmp_path):
    with platform_env(tmp_path) as env:
        created = _create_station(
            env,
            {
                "name": "Радио Волна",
                "slug": "wave-radio",
                "stream_name": "Эфир Волны",
                "genre": "Джаз",
                "icon": "Orbit",
                "color": "#B9A5E8",
            },
        )
        assert created.status_code == 201
        env.icecast.icy_headers = {
            "icy-name": "Радио Волна",
            "icy-description": "Описание станции",
            "icy-genre": "Джаз",
            "icy-br": "128",
            "icy-metaint": "16000",
        }
        async def _request(method: str, path: str, headers: dict | None = None):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=env.app),
                base_url="http://radio.example.test",
            ) as client:
                return await client.request(method, path, headers=headers or {})

        first = asyncio.run(_request("GET", "/wave-radio/radio.mp3"))
        assert first.status_code == 200, first.text
        assert first.headers["icy-name"] == "Радио Волна"
        assert first.headers["icy-description"] == "Описание станции"
        assert first.headers["icy-genre"] == "Джаз"
        assert first.headers["icy-br"] == "128"
        assert first.content == b"".join(env.icecast.chunks)
        upstream_headers = env.icecast.requests[-1]["headers"]
        assert "icy-metadata" not in upstream_headers

        with_meta = asyncio.run(
            _request(
                "GET",
                "/wave-radio/radio.mp3",
                {"Host": "reserve.example.test", "Icy-MetaData": "1"},
            )
        )
        assert with_meta.status_code == 200
        assert with_meta.headers["icy-name"] == "Радио Волна"
        assert env.icecast.requests[-1]["headers"].get("icy-metadata") == "1"

        # Real Icecast 2.4.4 rejects HEAD with 400; the gateway probes with GET
        # and returns headers without streaming the body.
        env.icecast.reject_head = True
        head = asyncio.run(_request("HEAD", "/wave-radio/radio.mp3"))
        assert head.status_code == 200
        assert head.content == b""
        assert head.headers["icy-name"] == "Радио Волна"
        assert env.icecast.requests[-1]["method"] == "GET"
        assert "icy-metadata" not in env.icecast.requests[-1]["headers"]
        head_meta = asyncio.run(
            _request("HEAD", "/wave-radio/radio.mp3", {"Icy-MetaData": "1"})
        )
        assert head_meta.status_code == 200
        assert head_meta.content == b""
        assert env.icecast.requests[-1]["method"] == "GET"
        assert env.icecast.requests[-1]["headers"].get("icy-metadata") == "1"

        # Unicode is preserved in JSON, M3U and PLS; requested origin is used.
        env.station.public_payload = {
            "station": {
                "name": "Old",
                "stream_url": "https://old.example/radio.mp3",
                "base_url": "https://old.example",
                "public_origins": [],
            },
            "track": {"id": "t1", "title": "Песня", "artist": "Исполнитель"},
            "listeners": {"available": True, "count": 1},
            "server_time": "2026-12-14T10:00:00Z",
        }
        now = env.client.get("/api/public/stations/wave-radio/now-playing")
        assert now.status_code == 200
        assert now.json()["track"]["title"] == "Песня"
        assert now.json()["station"]["name"] == "Радио Волна"
        m3u = env.client.get(
            "/wave-radio/radio.m3u", headers={"Host": "reserve.example.test"}
        )
        assert "Эфир Волны" in m3u.text
        assert "https://reserve.example.test/wave-radio/radio.mp3" in m3u.text
        pls = env.client.get(
            "/wave-radio/radio.pls", headers={"Host": "reserve.example.test"}
        )
        assert "Title1=Эфир Волны" in pls.text
        assert "File1=https://reserve.example.test/wave-radio/radio.mp3" in pls.text


def test_proxy_stream_wire_utf8_bytes_no_buffering_and_disconnect_close(tmp_path):
    with platform_env(tmp_path) as env:
        created = _create_station(
            env,
            {
                "name": "Wire Radio",
                "slug": "wire-radio",
                "icon": "Orbit",
                "color": "#B9A5E8",
            },
        )
        assert created.status_code == 201
        station = created.json()["station"]
        closed = None
        first_sent = None

        class ControlledStream(httpx.AsyncByteStream):
            def __init__(self, gate, was_closed):
                self.gate = gate
                self.was_closed = was_closed

            async def __aiter__(self):
                try:
                    yield b"first-audio-chunk"
                    await self.gate.wait()
                    yield b"never-sent"
                finally:
                    self.was_closed.set()

            async def aclose(self):
                self.was_closed.set()

        async def scenario():
            gate = asyncio.Event()
            was_closed = asyncio.Event()
            nonlocal closed, first_sent
            closed = was_closed
            first_sent = asyncio.Event()
            captured = {}

            def handler(request: httpx.Request) -> httpx.Response:
                captured["headers"] = dict(request.headers)
                return httpx.Response(
                    200,
                    headers=[
                        (b"content-type", b"audio/mpeg"),
                        (b"icy-name", "Радио Волна".encode("utf-8")),
                    ],
                    stream=ControlledStream(gate, was_closed),
                )

            env.app.state.icecast_transport = httpx.MockTransport(handler)
            body_chunks: list[bytes] = []
            response_headers: list[tuple[bytes, bytes]] = []
            status_holder: list[int] = []

            async def receive():
                await first_sent.wait()
                return {"type": "http.disconnect"}

            async def send(message):
                if message["type"] == "http.response.start":
                    status_holder.append(message["status"])
                    response_headers.extend(message.get("headers", []))
                elif message["type"] == "http.response.body":
                    chunk = message.get("body", b"")
                    if chunk:
                        body_chunks.append(chunk)
                        first_sent.set()

            scope = {
                "type": "http",
                "asgi": {"version": "3.0"},
                "http_version": "1.1",
                "method": "GET",
                "scheme": "https",
                "path": "/wire-radio/radio.mp3",
                "raw_path": b"/wire-radio/radio.mp3",
                "query_string": b"",
                "root_path": "",
                "headers": [
                    (b"host", b"radio.example.test"),
                    (b"accept", b"audio/mpeg"),
                ],
                "client": ("127.0.0.1", 12345),
                "server": ("radio.example.test", 443),
            }
            await env.app(scope, receive, send)
            await asyncio.wait_for(was_closed.wait(), timeout=2.0)
            header_map = {key.decode(): value for key, value in response_headers}
            assert status_holder == [200]
            assert body_chunks == [b"first-audio-chunk"]
            # Raw wire bytes are the original UTF-8 sequence, and metadata was
            # not requested upstream because the client did not ask for it.
            assert header_map["icy-name"] == "Радио Волна".encode("utf-8")
            assert "icy-metadata" not in captured["headers"]
            assert captured["headers"]["accept-encoding"] == "identity"

        asyncio.run(scenario())


# ---------------------------------------------------------------------------
# Reviewer 2.0.1 #2: delete cleanup errors remain repairable and visible
# ---------------------------------------------------------------------------


class _DeprovisionFailRunner(FakeRunner):
    def __init__(self) -> None:
        super().__init__()
        self.fail_deprovision = True
        self.deprovision_calls = 0

    def deprovision(self, station_id):
        self.deprovision_calls += 1
        if self.fail_deprovision:
            raise RuntimeError("deprovision failed")
        self.calls.append(("deprovision", station_id))
        return {"ok": True}


def test_delete_cleanup_failure_keeps_tombstone_and_retry_succeeds(tmp_path):
    with platform_env(tmp_path) as env:
        station = _create_station(
            env,
            {
                "name": "Delete Me",
                "slug": "delete-me",
                "icon": "Orbit",
                "color": "#B9A5E8",
            },
        ).json()["station"]
        other = _create_station(
            env,
            {
                "name": "Keep Me",
                "slug": "keep-me",
                "icon": "Star",
                "color": "#93D18D",
            },
        ).json()["station"]
        station_dir = Path(env.settings.data_dir / station["id"])
        assert station_dir.is_dir()

        # Stop failure must not be hidden and must not delete the row/data.
        env.runner.fail_actions.add("stop")
        failed = env.client.request(
            "DELETE",
            "/api/admin/stations/delete-me",
            headers=env.owner_headers,
            json={"confirm_name": "Delete Me"},
        )
        assert failed.status_code == 500, failed.text
        detail = failed.json()["detail"]
        assert detail["code"] == "delete_incomplete"
        assert detail.get("error_id") and detail.get("correlation_id")
        assert detail.get("repairable") is True
        assert "boom" not in json.dumps(detail)
        conn = db.open_db(env.settings)
        try:
            row = conn.execute(
                "SELECT * FROM stations WHERE id = ?", (station["id"],)
            ).fetchone()
            assert row is not None
            assert int(row["deleting"]) == 1
            assert row["deleting_error_id"] == detail["error_id"]
            assert row["last_lifecycle_error"] == "station_delete_stop_failed"
            assert conn.execute(
                "SELECT 1 FROM stations WHERE id = ?", (other["id"],)
            ).fetchone() is not None
        finally:
            conn.close()
        assert station_dir.is_dir()
        assert env.client.get("/api/public/stations/delete-me").status_code == 404
        assert [
            item["slug"]
            for item in env.client.get("/api/admin/stations").json()["stations"]
        ] == ["keep-me"]

        # Retry with the same owner DELETE after the fault clears.
        env.runner.fail_actions.clear()
        retried = env.client.request(
            "DELETE",
            "/api/admin/stations/delete-me",
            headers=env.owner_headers,
            json={"confirm_name": "Delete Me"},
        )
        assert retried.status_code == 200, retried.text
        assert retried.json()["deleted_station_id"] == station["id"]
        assert not station_dir.exists()
        conn = db.open_db(env.settings)
        try:
            assert conn.execute(
                "SELECT 1 FROM stations WHERE id = ?", (station["id"],)
            ).fetchone() is None
            assert conn.execute(
                "SELECT 1 FROM stations WHERE id = ?", (other["id"],)
            ).fetchone() is not None
        finally:
            conn.close()
        assert env.client.get("/api/admin/stations/keep-me/config").status_code == 200


def test_delete_deprovision_failure_preserves_data_until_confirmed(tmp_path):
    with platform_env(tmp_path) as env:
        station = _create_station(
            env,
            {
                "name": "Deprovision Fail",
                "slug": "deprovision-fail",
                "icon": "Orbit",
                "color": "#B9A5E8",
            },
        ).json()["station"]
        runner = _DeprovisionFailRunner()
        env.app.state.runtime_runner = runner
        station_dir = Path(env.settings.data_dir / station["id"])
        failed = env.client.request(
            "DELETE",
            "/api/admin/stations/deprovision-fail",
            headers=env.owner_headers,
            json={"confirm_name": "Deprovision Fail"},
        )
        assert failed.status_code == 500, failed.text
        detail = failed.json()["detail"]
        assert detail["code"] == "delete_incomplete"
        assert detail["stage"] == "deprovision"
        assert detail.get("error_id") and detail.get("correlation_id")
        assert runner.deprovision_calls == 1
        conn = db.open_db(env.settings)
        try:
            row = conn.execute(
                "SELECT * FROM stations WHERE id = ?", (station["id"],)
            ).fetchone()
            assert row is not None and int(row["deleting"]) == 1
            assert row["deleting_error_id"] == detail["error_id"]
            assert row["last_lifecycle_error"] == "station_delete_deprovision_failed"
        finally:
            conn.close()
        # Data is not removed while cleanup is unconfirmed.
        assert station_dir.is_dir()
        assert (station_dir / "station.json").is_file()

        runner.fail_deprovision = False
        retried = env.client.request(
            "DELETE",
            "/api/admin/stations/deprovision-fail",
            headers=env.owner_headers,
            json={"confirm_name": "Deprovision Fail"},
        )
        assert retried.status_code == 200, retried.text
        assert runner.deprovision_calls == 2
        assert not station_dir.exists()
        conn = db.open_db(env.settings)
        try:
            assert conn.execute(
                "SELECT 1 FROM stations WHERE id = ?", (station["id"],)
            ).fetchone() is None
        finally:
            conn.close()


def test_recover_pending_deletions_records_failures_and_retries(tmp_path):
    with platform_env(tmp_path) as env:
        station = _create_station(
            env,
            {
                "name": "Recover Fail",
                "slug": "recover-fail",
                "icon": "Orbit",
                "color": "#B9A5E8",
            },
        ).json()["station"]
        station_id = station["id"]
        station_dir = Path(env.settings.data_dir / station_id)
        conn = db.open_db(env.settings)
        try:
            with db.transaction(conn):
                conn.execute(
                    "UPDATE stations SET deleting = 1, deleting_started_at = ? "
                    "WHERE id = ?",
                    ("2026-12-14T10:00:00Z", station_id),
                )
        finally:
            conn.close()
        env.runner.fail_actions.add("stop")
        recovered = registry.recover_pending_deletions(
            env.settings, env.clock, env.runner
        )
        assert recovered == 0
        conn = db.open_db(env.settings)
        try:
            row = conn.execute(
                "SELECT * FROM stations WHERE id = ?", (station_id,)
            ).fetchone()
            assert row is not None and int(row["deleting"]) == 1
            assert row["deleting_error_id"]
            assert row["last_lifecycle_error"] == "station_delete_stop_failed"
            error_id = row["deleting_error_id"]
        finally:
            conn.close()
        assert station_dir.is_dir()

        env.runner.fail_actions.clear()
        recovered = registry.recover_pending_deletions(
            env.settings, env.clock, env.runner
        )
        assert recovered == 1
        assert not station_dir.exists()
        conn = db.open_db(env.settings)
        try:
            assert conn.execute(
                "SELECT 1 FROM stations WHERE id = ?", (station_id,)
            ).fetchone() is None
        finally:
            conn.close()
