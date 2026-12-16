"""Independent gateway product-lifecycle contract probe for d554bf6.

Uses the real platform gateway ASGI app and the real station backend ASGI app
wired through httpx.ASGITransport (with simulated external engine/icecast/
systemctl test doubles), not the candidate's new gateway-lifecycle test file.
"""
from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import tempfile
import traceback
from pathlib import Path

REPO = Path("/scratch/vdr-p16-render")
BACKEND = REPO / "backend"
sys.path.insert(0, str(BACKEND))

import httpx

from app import db as station_db
from app import media as station_media
from app import randomness
from app.config import Settings as StationSettings
from app.engine_lifecycle import RemoteEngineLifecycle
from app.main import create_app
from app.platform import db as platform_db
from app.station import StationController
from app.util import Clock, to_iso
from tests.conftest import FakeEngine, FakeIcecast
from tests.helpers import make_playlist, upload_and_get, write_mp3
from tests.test_platform_support import (
    OWNER_PASSWORD,
    OWNER_USERNAME,
    create_admin,
    create_station,
    login,
    platform_env,
    station_token,
)

TMP_ROOT = Path(os.environ.get("PROBE_TMP", "/tmp/opencode/p16-render-6"))
PROBE_OUT = Path(os.environ.get("PROBE_OUT", str(TMP_ROOT / "gateway-probe.json")))
WORK_ROOT = TMP_ROOT / "unset"
CANDIDATE = "756ee409479b01050fdfbe69def0f140cacb7baa"


class FakeClock(Clock):
    def __init__(self):
        self.current = __import__("datetime").datetime(
            2026, 12, 14, 10, 0, tzinfo=__import__("datetime").timezone.utc
        )

    def now(self):
        return self.current


class StationProbeRunner:
    """Only is-active/show are used by station controller in platform mode."""

    def __init__(self):
        self.calls = []

    def __call__(self, command, capture_output=True, text=True, timeout=None, env=None):
        self.calls.append(list(command))
        action = command[-2] if len(command) >= 2 else ""
        unit = command[-1] if command else ""
        if action == "is-active":
            return subprocess.CompletedProcess(command, 0, "active\n", "")
        if action == "ActiveEnterTimestamp":
            return subprocess.CompletedProcess(
                command, 0, "ActiveEnterTimestamp=Wed 2026-12-15 09:00:00 UTC\n", ""
            )
        return subprocess.CompletedProcess(command, 0, "", "")


class _ForwardedResponse:
    def __init__(self, status: int, body: bytes | dict):
        if isinstance(body, dict):
            body = json.dumps(body, ensure_ascii=False).encode("utf-8")
        self.status = status
        self._body = bytes(body)

    def read(self, limit: int = -1) -> bytes:
        if limit is None or limit < 0:
            data, self._body = self._body, b""
            return data
        data, self._body = self._body[:limit], self._body[limit:]
        return data

    def getcode(self) -> int:
        return self.status

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False


class GatewayLifecycleForwarder:
    def __init__(self, env):
        self.env = env
        self.calls = []

    def __call__(self, request, timeout):
        from urllib.parse import urlsplit

        payload = json.loads((request.data or b"{}").decode("utf-8"))
        headers = {
            key: value
            for key, value in request.header_items()
            if key.lower() not in ("host", "content-length")
        }
        parsed = urlsplit(request.full_url)
        self.calls.append({"path": parsed.path, "payload": payload, "headers": headers})
        response = self.env.client.post(
            parsed.path, content=request.data, headers=headers
        )
        return _ForwardedResponse(response.status_code, response.content)


class RecordingASGI:
    """Wrap real station app, buffering request bodies for observation."""

    def __init__(self, app):
        self.app = app
        self.requests = []

    async def __call__(self, scope, receive, send):
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return
        chunks = []
        msg = await receive()
        if msg.get("type") == "http.request":
            chunks.append(msg.get("body", b"") or b"")
            while msg.get("more_body", False):
                msg = await receive()
                if msg.get("type") != "http.request":
                    break
                chunks.append(msg.get("body", b"") or b"")
        raw = b"".join(chunks)
        headers = {}
        for key, value in scope.get("headers", []):
            headers[key.decode("latin-1").lower()] = value.decode("latin-1")
        record = {
            "method": scope.get("method"),
            "path": scope.get("path"),
            "headers": headers,
            "raw_body": raw,
            "json": None,
        }
        try:
            parsed = json.loads(raw.decode("utf-8")) if raw else None
            if isinstance(parsed, dict):
                record["json"] = parsed
        except (ValueError, UnicodeDecodeError):
            pass
        self.requests.append(record)
        delivered = {"done": False}

        async def replay_receive():
            if not delivered["done"]:
                delivered["done"] = True
                return {"type": "http.request", "body": raw, "more_body": False}
            # Keep is_disconnected() false while a streaming route (SSE) is
            # being read; a bare disconnect would end the stream immediately.
            return {"type": "http.request", "body": b"", "more_body": False}

        await self.app(scope, replay_receive, send)

    def clear(self):
        self.requests.clear()


class RaisingTransport(httpx.AsyncBaseTransport):
    def __init__(self):
        self.requests = []

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        body = await request.aread()
        self.requests.append(
            {
                "method": request.method,
                "path": request.url.path,
                "headers": dict(request.headers),
                "raw_body": body,
            }
        )
        raise httpx.ConnectError("station backend unreachable (probe)", request=request)


class ErrorInjectingASGI:
    """Return a controlled 502 response for selected station paths."""

    def __init__(self, app, fail_paths):
        self.app = app
        self.fail_paths = set(fail_paths)
        self.requests = []

    async def __call__(self, scope, receive, send):
        if scope.get("type") == "http":
            path = scope.get("path")
            self.requests.append(
                {"method": scope.get("method"), "path": path}
            )
            if path in self.fail_paths:
                body = json.dumps(
                    {
                        "detail": {
                            "code": "station_backend_probe_reject",
                            "message": "Станционный backend отклонил действие.",
                        }
                    },
                    ensure_ascii=False,
                ).encode("utf-8")
                await send(
                    {
                        "type": "http.response.start",
                        "status": 502,
                        "headers": [
                            (b"content-type", b"application/json"),
                            (b"content-length", str(len(body)).encode()),
                        ],
                    }
                )
                await send({"type": "http.response.body", "body": body})
                return
        await self.app(scope, receive, send)


def patch_platform_disk():
    def fake_urlopen(request, timeout):
        return _ForwardedResponse(
            200, {"ok": True, "available": True, "sufficient": True}
        )

    station_media._platform_urlopen = fake_urlopen


def build_station_runtime(env, root: Path, *, sid: str, slug: str):
    token = station_token(env, sid)
    settings = StationSettings(
        db_path=root / "app.db",
        music_dir=root / "music",
        cover_dir=root / "covers",
        playlist_cover_dir=root / "covers" / "playlists",
        engine_dir=root / "run",
        engine_queue_file=root / "run" / "engine-queue.txt",
        engine_socket=root / "run" / "liquidsoap.sock",
        queue_link_dir=root / "run" / "queue",
        encoder_file=root / "etc" / "encoder.liq",
        station_file=root / "etc" / "station.liq",
        internal_token="probe-station-callback-token",
        public_base_url="https://radio.example.test",
        public_origins=("https://radio.example.test",),
        backend_url="http://127.0.0.1:8100",
        icecast_stats_url="http://127.0.0.1:8101/status-json.xsl",
        icecast_admin_user="admin",
        icecast_admin_password="icecast-secret",
        secure_cookies=False,
        scheduler_tick=3600.0,
        frontend_dist=root / "frontend",
        log_dir=root / "logs",
        min_free_bytes=0,
        scheduler_enabled=False,
        lfdr_api_url="",
        station_id=sid,
        station_slug=slug,
        platform_mode=True,
        platform_internal_token=token,
        platform_base_url="http://gateway.site",
        icecast_mount=f"/s-{sid}.mp3",
    )
    settings.ensure_directories()
    settings.encoder_file.parent.mkdir(parents=True, exist_ok=True)
    settings.encoder_file.write_text("encoder_bitrate = 128\n", encoding="utf-8")
    settings.station_file.write_text(
        'station_name = "Vanilla Dream Radio"\n'
        'station_description = ""\n'
        'station_genre = ""\n',
        encoding="utf-8",
    )
    station_db.init_db(settings)
    clock = FakeClock()
    engine = FakeEngine()
    icecast = FakeIcecast()
    runner = StationProbeRunner()
    forwarder = GatewayLifecycleForwarder(env)
    remote = RemoteEngineLifecycle(settings, opener=forwarder)
    station = StationController(
        settings,
        clock,
        engine=engine,
        icecast=icecast,
        runner=runner,
        audio_probe=lambda *_: None,
        engine_lifecycle=remote,
    )
    app = create_app(
        settings=settings,
        clock=clock,
        station=station,
        engine=engine,
        icecast=icecast,
    )
    return {
        "app": app,
        "settings": settings,
        "clock": clock,
        "station": station,
        "engine": engine,
        "icecast": icecast,
        "runner": runner,
        "forwarder": forwarder,
        "token": token,
        "headers": {
            "X-VD-Platform-Token": token,
            "X-VD-Station-Id": sid,
        },
    }


def station_op_rows(runtime):
    conn = station_db.open_db(runtime["settings"])
    try:
        return [
            dict(row)
            for row in conn.execute(
                "SELECT * FROM playback_operations ORDER BY rowid"
            ).fetchall()
        ]
    finally:
        conn.close()


def platform_station_row(env, sid):
    conn = platform_db.open_db(env.settings)
    try:
        row = conn.execute("SELECT * FROM stations WHERE id = ?", (sid,)).fetchone()
        return dict(row) if row is not None else None
    finally:
        conn.close()


def set_platform_station(env, sid, **fields):
    conn = platform_db.open_db(env.settings)
    try:
        columns = ", ".join(f"{key} = ?" for key in fields)
        with platform_db.transaction(conn):
            conn.execute(
                f"UPDATE stations SET {columns} WHERE id = ?",
                (*fields.values(), sid),
            )
    finally:
        conn.close()


def station_setting(runtime, key):
    conn = station_db.open_db(runtime["settings"])
    try:
        return station_db.get_setting(conn, key)
    finally:
        conn.close()


def set_station_setting(runtime, key, value):
    conn = station_db.open_db(runtime["settings"])
    try:
        station_db.set_setting(conn, key, value)
        conn.commit()
    finally:
        conn.close()


def admin_headers(env, username, password):
    return {"X-CSRF-Token": login(env, username, password)}


async def fetch_internal_health(runtime, sid):
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=runtime["app"]),
        base_url="http://127.0.0.1:8100",
    ) as client:
        return await client.get(
            "/api/internal/platform/health", headers=runtime["headers"]
        )


async def fetch_station_sse_snapshot(runtime):
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=runtime["app"]),
        base_url="http://127.0.0.1:8100",
        timeout=httpx.Timeout(5.0),
    ) as client:
        async with client.stream("GET", "/api/public/events") as response:
            if response.status_code != 200:
                return {"status_code": response.status_code, "payload": None}
            async for line in response.aiter_lines():
                if line.startswith("data:"):
                    return {
                        "status_code": response.status_code,
                        "payload": json.loads(line[len("data:") :].strip()),
                    }
    return {"status_code": 200, "payload": None}


def prepare_station(env, root: Path, *, name="Gateway Probe", slug="gateway-probe"):
    station = create_station(
        env, name=name, slug=slug, icon="Orbit", color="#B9A5E8"
    )["station"]
    sid = station["id"]
    runtime = build_station_runtime(env, root / "station-runtime", sid=sid, slug=slug)
    recorder = RecordingASGI(runtime["app"])
    env.app.state.station_transport = httpx.ASGITransport(app=recorder)
    return station, runtime, recorder


def seed_track_and_playlist(runtime):
    from fastapi.testclient import TestClient

    with TestClient(runtime["app"]) as client:
        client.headers.update(runtime["headers"])
        track = upload_and_get(
            client,
            write_mp3(
                runtime["settings"].music_dir.parent / "probe.mp3",
                title="Probe Track",
            ),
        )
        playlist = make_playlist(client, "Probe Playlist", [track["id"]])
    return track, playlist


def check(cond, message, facts=None):
    if not cond:
        raise AssertionError(message if facts is None else f"{message}: {facts}")


class FlakyEffectiveTransport(httpx.AsyncBaseTransport):
    """Wrap a real ASGI station app; fail first N effective-settings calls with 503."""

    def __init__(self, app, *, fail_effective=0):
        self.inner = httpx.ASGITransport(app=app)
        self.fail_effective_remaining = int(fail_effective)
        self.effective_requests = 0
        self.requests = []

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(
            {
                "method": request.method,
                "path": request.url.path,
            }
        )
        if request.url.path.endswith("/effective-settings"):
            self.effective_requests += 1
            if self.fail_effective_remaining > 0:
                self.fail_effective_remaining -= 1
                return httpx.Response(
                    503,
                    json={"detail": {"code": "unavailable", "message": "busy"}},
                    request=request,
                )
        return await self.inner.handle_async_request(request)


# ---------------------------------------------------------------------------
# Scenario 1: full operation contract, surfaces, idempotency, ACL/CSRF,
# maintenance, legacy non-operation path, restart owner-only
# ---------------------------------------------------------------------------
def scenario_full_contract():
    facts = {}
    with platform_env(WORK_ROOT / "env1") as env:
        station, runtime, recorder = prepare_station(
            env, WORK_ROOT / "env1"
        )
        sid, slug = station["id"], station["slug"]
        admin_id = create_admin(
            env, "probe-admin", "probe-pass-1", station_ids=[sid]
        )
        admin = admin_headers(env, "probe-admin", "probe-pass-1")
        create_admin(env, "probe-outsider", "outsider-pass-1")
        outsider = admin_headers(env, "probe-outsider", "outsider-pass-1")
        seed_track_and_playlist(runtime)
        env.runner.calls.clear()
        recorder.clear()

        # 1. CSRF guard before any proxy/push.
        before = len(recorder.requests)
        no_csrf = env.client.post(
            f"/api/admin/stations/{slug}/station/start",
            headers={"X-CSRF-Token": "wrong"},
            json={"operation_id": "op_probe_bad_csrf"},
        )
        check(no_csrf.status_code == 403, "no csrf status", no_csrf.text)
        check(no_csrf.json()["detail"]["code"] == "csrf_failed", "csrf code", no_csrf.text)
        check(len(recorder.requests) == before, "csrf must not proxy/push")
        check(station_op_rows(runtime) == [], "csrf must not create operation")

        # 2. ACL before any proxy/push.
        denied = env.client.post(
            f"/api/admin/stations/{slug}/station/start",
            headers=outsider,
            json={"operation_id": "op_probe_outsider"},
        )
        check(denied.status_code == 403, "outsider status", denied.text)
        check(len(recorder.requests) == before, "ACL must not proxy/push")
        check(station_op_rows(runtime) == [], "ACL must not create operation")
        # The single TestClient cookie jar now holds the outsider session;
        # re-authenticate as the assigned admin before further admin calls.
        admin = admin_headers(env, "probe-admin", "probe-pass-1")

        # 3. Maintenance start rejected before any push/proxy (legacy + primary).
        set_platform_station(
            env,
            sid,
            maintenance=1,
            maintenance_since="2026-12-14T10:00:00.000Z",
            maintenance_reason="probe",
            desired_state="stopped",
        )
        for label, path, payload in (
            (
                "legacy",
                f"/api/admin/stations/{slug}/station/start",
                {"operation_id": "op_probe_maint_legacy"},
            ),
            (
                "primary",
                f"/api/admin/stations/{slug}/start",
                {"operation_id": "op_probe_maint_primary"},
            ),
        ):
            resp = env.client.post(
                path,
                headers={**admin, "Idempotency-Key": f"probe-maint-{label}"},
                json=payload,
            )
            check(resp.status_code == 409, f"maintenance {label} status", resp.text)
            check(
                resp.json()["detail"]["code"] == "maintenance_active",
                f"maintenance {label} code",
                resp.text,
            )
        check(len(recorder.requests) == before, "maintenance start must not push/proxy")
        check(env.runner.calls == [], "maintenance start must not run worker")
        check(station_op_rows(runtime) == [], "maintenance start must not create op")
        facts["maintenance_start"] = {
            "status": 409,
            "code": "maintenance_active",
            "station_requests": 0,
            "worker_calls": 0,
            "operations": 0,
        }
        set_platform_station(
            env, sid, maintenance=0, maintenance_since=None, maintenance_reason=None
        )

        # 4. Legacy UI start proxies to real station backend with operation fields.
        recorder.clear()
        env.runner.calls.clear()
        start_headers = {
            **admin,
            "Idempotency-Key": "probe-start-key-1",
            "X-Operation-Id": "op_probe_start_envelope",
        }
        started = env.client.post(
            f"/api/admin/stations/{slug}/station/start",
            headers=start_headers,
            json={"operation_id": "op_probe_start_1"},
        )
        check(started.status_code == 200, "start status", started.text)
        body = started.json()
        facts["start_response"] = {
            key: body.get(key)
            for key in (
                "ok",
                "operation_id",
                "phase",
                "state",
                "status",
                "desired",
                "application",
                "engine_sync",
                "engine_synced",
                "state_revision",
                "applied_revision",
                "last_operation",
                "active_operation",
            )
        }
        facts["start_response"]["top_level_application_present"] = "application" in body
        facts["start_response"]["keys"] = sorted(body.keys())
        check(body["operation_id"] == "op_probe_start_1", "start op id", body)
        check(
            body["phase"] in ("preparing_queue", "recovering", "confirmed"),
            "start phase",
            body.get("phase"),
        )
        check("active_operation" in body and "last_operation" in body, "op views present")
        check(
            body["last_operation"] and body["last_operation"]["operation_id"] == "op_probe_start_1",
            "start last_operation",
            body.get("last_operation"),
        )
        check(body["desired"] == "playing", "start desired", body.get("desired"))
        check(
            body["state"] in ("starting", "on_air") or body["status"] in ("starting", "on_air"),
            "start non-final state",
            (body.get("state"), body.get("status")),
        )
        engine_sync_obj = body.get("engine_sync") if isinstance(body.get("engine_sync"), dict) else {}
        check(
            isinstance(body.get("application"), str)
            and body["application"] in ("applied", "pending")
            and body["application"] == engine_sync_obj.get("application")
            and isinstance(body.get("engine_synced"), bool)
            and body["engine_synced"] == bool(engine_sync_obj.get("acknowledged"))
            and isinstance(body.get("applied_revision"), int)
            and isinstance(body.get("state_revision"), int),
            "start full sync/application/revision contract",
            {
                "keys": sorted(body.keys()),
                "application": body.get("application"),
                "engine_sync": body.get("engine_sync"),
                "engine_synced": body.get("engine_synced"),
                "applied_revision": body.get("applied_revision"),
                "state_revision": body.get("state_revision"),
            },
        )

        start_reqs = [r for r in recorder.requests if r["path"] == "/api/admin/station/start"]
        check(len(start_reqs) == 1, "station start proxy count", len(start_reqs))
        req = start_reqs[0]
        check(req["method"] == "POST", "station start method", req["method"])
        check(req["json"] == {"operation_id": "op_probe_start_1"}, "forwarded body", req["json"])
        check(
            req["headers"].get("idempotency-key") == "probe-start-key-1",
            "forwarded idempotency-key",
            req["headers"].get("idempotency-key"),
        )
        check(
            req["headers"].get("x-operation-id") == "op_probe_start_envelope",
            "forwarded x-operation-id",
        )
        check(req["headers"].get("x-vd-station-id") == sid, "station id header")
        check(req["headers"].get("x-vd-account-id") == admin_id, "account id header")
        # Effective settings pushed before proxying start.
        eff_index = next(
            (
                i
                for i, r in enumerate(recorder.requests)
                if r["path"]
                in (
                    "/api/internal/station/effective-settings",
                    "/api/internal/platform/effective-settings",
                )
            ),
            None,
        )
        start_index = next(
            i
            for i, r in enumerate(recorder.requests)
            if r["path"] == "/api/admin/station/start"
        )
        check(eff_index is not None and eff_index < start_index, "effective settings before start", [r["path"] for r in recorder.requests])
        check(("start_engine", sid) in env.runner.calls, "internal engine start_engine worker", env.runner.calls)
        check(("start", sid) not in env.runner.calls, "gateway must not run direct start worker", env.runner.calls)
        check(("stop", sid) not in env.runner.calls, "no stop worker on start", env.runner.calls)

        rows = station_op_rows(runtime)
        check(len(rows) == 1, "station DB one op row", rows)
        check(rows[0]["operation_id"] == "op_probe_start_1", "DB op id", rows[0])
        check(rows[0]["kind"] == "start", "DB op kind", rows[0])
        check(rows[0]["station_id"] == sid, "DB op station_id", rows[0])
        prow = platform_station_row(env, sid)
        check(
            prow["desired_state"] == "playing" and prow["observed_state"] == "running",
            "platform desired/observed after start",
            (prow["desired_state"], prow["observed_state"]),
        )
        facts["start_proxy"] = {
            "station_path": req["path"],
            "forwarded_body": req["json"],
            "forwarded_idempotency_key": req["headers"].get("idempotency-key"),
            "forwarded_x_operation_id": req["headers"].get("x-operation-id"),
            "x_vd_station_id": req["headers"].get("x-vd-station-id"),
            "x_vd_account_id": req["headers"].get("x-vd-account-id"),
            "effective_settings_pushed_before_start": True,
            "station_requests_order": [r["path"] for r in recorder.requests],
            "worker_calls": list(env.runner.calls),
            "station_db_operation": {
                k: rows[0].get(k)
                for k in ("operation_id", "idempotency_key", "kind", "phase", "desired", "station_id")
            },
            "platform_row": {
                "desired_state": prow["desired_state"],
                "observed_state": prow["observed_state"],
            },
        }

        # 5. Idempotent retry of the same operation_id/Idempotency-Key.
        worker_before = len(env.runner.calls)
        rows_before = len(station_op_rows(runtime))
        retry = env.client.post(
            f"/api/admin/stations/{slug}/station/start",
            headers=start_headers,
            json={"operation_id": "op_probe_start_1"},
        )
        check(retry.status_code == 200, "start retry status", retry.text)
        retry_body = retry.json()
        check(retry_body["operation_id"] == "op_probe_start_1", "retry op", retry_body)
        check(retry_body["last_operation"]["operation_id"] == "op_probe_start_1", "retry last op")
        check(len(station_op_rows(runtime)) == rows_before, "retry no duplicate row")
        check(len(env.runner.calls) == worker_before, "retry no duplicate worker side effect", env.runner.calls)
        check(retry_body.get("application") in ("applied", "pending"), "retry application", retry_body)
        check(retry_body.get("engine_sync", {}).get("application") == retry_body.get("application"), "retry engine_sync.application", retry_body)
        check(retry_body.get("engine_synced") == bool(retry_body.get("engine_sync", {}).get("acknowledged")), "retry engine_synced", retry_body)
        check(isinstance(retry_body.get("applied_revision"), int) and isinstance(retry_body.get("state_revision"), int), "retry revisions", retry_body)
        facts["start_idempotent_retry"] = {
            "status": retry.status_code,
            "operation_id": retry_body["operation_id"],
            "phase": retry_body["phase"],
            "application": retry_body.get("application"),
            "engine_sync": retry_body.get("engine_sync"),
            "engine_synced": retry_body.get("engine_synced"),
            "applied_revision": retry_body.get("applied_revision"),
            "state_revision": retry_body.get("state_revision"),
            "station_rows": len(station_op_rows(runtime)),
            "worker_calls_unchanged": len(env.runner.calls) == worker_before,
        }

        # 6. State/status via gateway preserve operation fields.
        state = env.client.get(
            f"/api/admin/stations/{slug}/station/state", headers=admin
        )
        check(state.status_code == 200, "state status", state.text)
        state_body = state.json()
        status = env.client.get(
            f"/api/admin/stations/{slug}/station/status", headers=admin
        )
        check(status.status_code == 200, "status status", status.text)
        status_body = status.json()
        for label, data in (("state", state_body), ("status", status_body)):
            check(data.get("operation_id") == "op_probe_start_1", f"{label} operation_id", data.get("operation_id"))
            check(data.get("phase") in ("preparing_queue", "recovering", "confirmed"), f"{label} phase", data.get("phase"))
            check(
                data.get("last_operation", {}).get("operation_id") == "op_probe_start_1",
                f"{label} last_operation",
                data.get("last_operation"),
            )
            check("active_operation" in data, f"{label} active_operation key")
            check(isinstance(data.get("state_revision"), int), f"{label} state_revision")
            check(data.get("desired") == "playing", f"{label} desired")
        facts["state_status"] = {
            "state": {
                k: state_body.get(k)
                for k in ("operation_id", "phase", "desired", "status", "state", "state_revision", "applied_revision")
            },
            "state_last_operation": state_body.get("last_operation", {}).get("operation_id"),
            "state_active_operation": (state_body.get("active_operation") or {}).get("operation_id"),
            "status": {
                k: status_body.get(k)
                for k in ("operation_id", "phase", "desired", "state", "state_revision")
            },
            "status_last_operation": status_body.get("last_operation", {}).get("operation_id"),
        }

        # 7. Internal station health exposes operation fields.
        health_resp = asyncio.run(fetch_internal_health(runtime, sid))
        check(health_resp.status_code == 200, "internal health status", health_resp.text)
        health = health_resp.json()
        check(health.get("operation_id") == "op_probe_start_1", "health operation_id", health.get("operation_id"))
        check(health.get("phase") in ("preparing_queue", "recovering", "confirmed"), "health phase", health.get("phase"))
        check(isinstance(health.get("active_operation"), (dict, type(None))), "health active_operation")
        check(
            (health.get("last_operation") or {}).get("operation_id") == "op_probe_start_1",
            "health last_operation",
            health.get("last_operation"),
        )
        check(isinstance(health.get("state_revision"), int), "health state_revision")
        check(isinstance(health.get("applied_revision"), int), "health applied_revision")
        check(isinstance(health.get("detail"), dict), "health detail")
        check(health["detail"].get("operation_id") == "op_probe_start_1", "health detail op")
        facts["internal_health"] = {
            k: health.get(k)
            for k in (
                "state",
                "desired",
                "reason",
                "operation_id",
                "phase",
                "state_revision",
                "applied_revision",
            )
        }
        facts["internal_health"]["active_operation"] = (
            health.get("active_operation") or {}
        ).get("operation_id")
        facts["internal_health"]["last_operation"] = (
            health.get("last_operation") or {}
        ).get("operation_id")
        facts["internal_health"]["detail_applied_revision"] = health["detail"].get(
            "applied_revision"
        )

        # 8. AllStations listing health enrichment contains operation fields.
        listing = env.client.get("/api/admin/stations", headers=admin)
        check(listing.status_code == 200, "listing status", listing.text)
        item = next(s for s in listing.json()["stations"] if s["id"] == sid)
        check(item.get("operation_id") == "op_probe_start_1", "AllStations operation_id", item.get("operation_id"))
        check(item.get("phase") in ("preparing_queue", "recovering", "confirmed"), "AllStations phase", item.get("phase"))
        check(
            (item.get("last_operation") or {}).get("operation_id") == "op_probe_start_1",
            "AllStations last_operation",
            item.get("last_operation"),
        )
        check("active_operation" in item, "AllStations active_operation key")
        check(isinstance(item.get("state_revision"), int), "AllStations state_revision")
        check(isinstance(item.get("applied_revision"), int), "AllStations applied_revision")
        check(item.get("status") in ("starting", "on_air"), "AllStations status", item.get("status"))
        facts["all_stations_health_enrichment"] = {
            k: item.get(k)
            for k in (
                "status",
                "desired",
                "reason",
                "operation_id",
                "phase",
                "state_revision",
                "applied_revision",
                "maintenance",
            )
        }
        facts["all_stations_health_enrichment"]["last_operation"] = (
            item.get("last_operation") or {}
        ).get("operation_id")
        facts["all_stations_health_enrichment"]["active_operation"] = (
            item.get("active_operation") or {}
        ).get("operation_id")

        # 9. Public payload keeps non-final state and does not leak op fields.
        public = env.client.get(f"/api/public/stations/{slug}")
        check(public.status_code == 200, "public station status", public.text)
        public_body = public.json()
        check(public_body.get("status") in ("starting", "on_air"), "public status", public_body.get("status"))
        for forbidden in ("operation_id", "active_operation", "last_operation", "phase"):
            check(forbidden not in public_body, f"public must not expose {forbidden}", sorted(public_body.keys()))
        facts["public_station"] = {
            "status": public_body.get("status"),
            "desired": public_body.get("desired"),
            "reason": public_body.get("reason"),
            "no_internal_operation_fields": True,
        }

        # 10. Public SSE snapshot/revision feed + gateway SSE rewriter reflect
        # the same non-final revision without exposing internal operation IDs.
        from app import api_public
        from app.platform import proxy as platform_proxy

        sse_payload = api_public._snapshot(runtime["app"])
        sse_revisions = api_public._read_revisions(runtime["app"])
        station_sse = sse_payload.get("station") or {}
        check(station_sse.get("status") in ("starting", "on_air"), "SSE status", station_sse.get("status"))
        check(
            station_sse.get("state_revision") == state_body.get("state_revision"),
            "SSE state_revision matches state",
            (station_sse.get("state_revision"), state_body.get("state_revision")),
        )
        check(
            sse_revisions is not None and sse_revisions[1] == state_body.get("state_revision"),
            "SSE revision signal matches state_revision",
            sse_revisions,
        )
        check("operation_id" not in station_sse, "SSE public must not leak operation_id")
        pconn = platform_db.open_db(env.settings)
        try:
            rewritten_line = platform_proxy.rewrite_sse_line(
                env.settings,
                platform_station_row(env, sid),
                "data: " + json.dumps(sse_payload, ensure_ascii=False),
                "http://127.0.0.1:8100",
                conn=pconn,
            )
        finally:
            pconn.close()
        rewritten_payload = json.loads(rewritten_line.split(":", 1)[1].strip())
        rewritten_station = rewritten_payload.get("station") or {}
        check(
            rewritten_station.get("status") == station_sse.get("status")
            and rewritten_station.get("state_revision") == station_sse.get("state_revision"),
            "gateway SSE rewrite keeps status/revision",
            rewritten_station,
        )
        check("operation_id" not in rewritten_station, "gateway SSE must not leak operation_id")
        facts["public_sse_snapshot"] = {
            "source": "real station api_public._snapshot/_read_revisions (SSE feed) + real gateway rewrite_sse_line",
            "station_status": station_sse.get("status"),
            "reason": station_sse.get("reason"),
            "state_revision": station_sse.get("state_revision"),
            "sse_revision_signal_state": sse_revisions[1] if sse_revisions else None,
            "matches_state_revision": station_sse.get("state_revision")
            == state_body.get("state_revision"),
            "no_internal_operation_id": "operation_id" not in station_sse,
            "gateway_rewrite_status": rewritten_station.get("status"),
            "gateway_rewrite_state_revision": rewritten_station.get("state_revision"),
        }

        # 11. Client CSRF/ACL already verified. Product stop during maintenance works.
        set_platform_station(
            env,
            sid,
            maintenance=1,
            maintenance_since="2026-12-14T10:00:00.000Z",
            maintenance_reason="probe-stop-allowed",
        )
        maint_state = env.client.get(
            f"/api/admin/stations/{slug}/station/state", headers=admin
        ).json()
        check(
            maint_state.get("maintenance") is True
            and maint_state.get("status") == "off"
            and maint_state.get("reason") == "maintenance",
            "state maintenance rewrite",
            maint_state,
        )
        check(
            maint_state.get("operation_id") == "op_probe_start_1",
            "maintenance state keeps operation_id",
            maint_state.get("operation_id"),
        )
        recorder.clear()
        env.runner.calls.clear()
        stop_headers = {
            **admin,
            "Idempotency-Key": "probe-stop-key-1",
            "X-Operation-Id": "op_probe_stop_envelope",
        }
        stopped = env.client.post(
            f"/api/admin/stations/{slug}/station/stop",
            headers=stop_headers,
            json={"operation_id": "op_probe_stop_1"},
        )
        check(stopped.status_code == 200, "stop status", stopped.text)
        stop_body = stopped.json()
        check(stop_body.get("operation_id") == "op_probe_stop_1", "stop op", stop_body)
        check(stop_body.get("phase") == "confirmed", "stop phase confirmed", stop_body.get("phase"))
        check(stop_body.get("state") == "off", "stop state off", stop_body.get("state"))
        check(stop_body.get("desired") == "stopped", "stop desired", stop_body.get("desired"))
        check(
            (stop_body.get("last_operation") or {}).get("operation_id") == "op_probe_stop_1",
            "stop last_operation",
            stop_body.get("last_operation"),
        )
        check(
            stop_body.get("application") == "applied"
            and stop_body.get("engine_sync") == {"acknowledged": True, "application": "applied"}
            and stop_body.get("engine_synced") is True
            and isinstance(stop_body.get("applied_revision"), int)
            and isinstance(stop_body.get("state_revision"), int),
            "stop full sync/application/revision contract",
            {
                "application": stop_body.get("application"),
                "engine_sync": stop_body.get("engine_sync"),
                "engine_synced": stop_body.get("engine_synced"),
                "applied_revision": stop_body.get("applied_revision"),
                "state_revision": stop_body.get("state_revision"),
            },
        )
        stop_reqs = [r for r in recorder.requests if r["path"] == "/api/admin/station/stop"]
        check(len(stop_reqs) == 1, "station stop proxy count", len(stop_reqs))
        sreq = stop_reqs[0]
        check(sreq["json"] == {"operation_id": "op_probe_stop_1"}, "stop forwarded body", sreq["json"])
        check(sreq["headers"].get("idempotency-key") == "probe-stop-key-1", "stop forwarded idem key")
        check(sreq["headers"].get("x-operation-id") == "op_probe_stop_envelope", "stop forwarded x-op")
        check(("stop_engine", sid) in env.runner.calls, "internal stop_engine worker", env.runner.calls)
        check(("stop", sid) not in env.runner.calls, "no direct worker stop while reachable", env.runner.calls)
        rows2 = station_op_rows(runtime)
        check([r["operation_id"] for r in rows2] == ["op_probe_start_1", "op_probe_stop_1"], "station rows after stop", [r["operation_id"] for r in rows2])
        start_row = rows2[0]
        stop_row = rows2[1]
        check(start_row["superseded_by"] == "op_probe_stop_1", "old active start superseded by stop", start_row)
        check(stop_row["phase"] == "confirmed", "DB stop confirmed", stop_row)
        prow2 = platform_station_row(env, sid)
        check(
            prow2["desired_state"] == "stopped" and prow2["observed_state"] == "stopped",
            "platform desired/observed after stop",
            (prow2["desired_state"], prow2["observed_state"]),
        )
        facts["stop_during_maintenance"] = {
            "status": stopped.status_code,
            "operation_id": stop_body["operation_id"],
            "application_field_present": "application" in stop_body,
            "engine_sync": stop_body.get("engine_sync"),
            "engine_synced": stop_body.get("engine_synced"),
            "keys": sorted(stop_body.keys()),
            "phase": stop_body["phase"],
            "state": stop_body["state"],
            "desired": stop_body["desired"],
            "forwarded_path": sreq["path"],
            "forwarded_body": sreq["json"],
            "forwarded_idempotency_key": sreq["headers"].get("idempotency-key"),
            "worker_calls": list(env.runner.calls),
            "station_db_rows": [r["operation_id"] for r in rows2],
            "start_superseded_by": start_row["superseded_by"],
            "platform_row": {
                "desired_state": prow2["desired_state"],
                "observed_state": prow2["observed_state"],
            },
            "maintenance_state_rewrite_kept_operation": True,
        }

        # Stop idempotent retry.
        worker_before = len(env.runner.calls)
        retry_stop = env.client.post(
            f"/api/admin/stations/{slug}/station/stop",
            headers=stop_headers,
            json={"operation_id": "op_probe_stop_1"},
        )
        check(retry_stop.status_code == 200, "stop retry status", retry_stop.text)
        retry_stop_body = retry_stop.json()
        check(retry_stop_body.get("operation_id") == "op_probe_stop_1", "stop retry op", retry_stop_body)
        check(retry_stop_body.get("phase") == "confirmed", "stop retry confirmed")
        check(
            retry_stop_body.get("application") == "applied"
            and retry_stop_body.get("engine_sync") == {"acknowledged": True, "application": "applied"}
            and retry_stop_body.get("engine_synced") is True
            and isinstance(retry_stop_body.get("applied_revision"), int),
            "stop retry contract fields",
            retry_stop_body,
        )
        check(len(station_op_rows(runtime)) == 2, "stop retry no new row")
        check(len(env.runner.calls) == worker_before, "stop retry no extra worker effect", env.runner.calls)
        facts["stop_idempotent_retry"] = {
            "status": retry_stop.status_code,
            "operation_id": retry_stop_body["operation_id"],
            "phase": retry_stop_body["phase"],
            "application": retry_stop_body.get("application"),
            "engine_sync": retry_stop_body.get("engine_sync"),
            "engine_synced": retry_stop_body.get("engine_synced"),
            "applied_revision": retry_stop_body.get("applied_revision"),
            "station_rows": len(station_op_rows(runtime)),
            "worker_calls_unchanged": len(env.runner.calls) == worker_before,
        }
        set_platform_station(
            env, sid, maintenance=0, maintenance_since=None, maintenance_reason=None
        )

        # 12. Owner-only restart aliases return 403 for station admin.
        recorder.clear()
        env.runner.calls.clear()
        restart_statuses = {}
        for path, expected in (
            (f"/api/admin/stations/{slug}/restart", 403),
            (f"/api/admin/stations/{slug}/station/restart", 403),
            (f"/api/admin/stations/{slug}/station/restart/", None),
        ):
            resp = env.client.post(path, headers=admin)
            restart_statuses[path] = resp.status_code
            if expected is not None:
                check(resp.status_code == expected, f"admin restart {path} status", resp.text)
                check(
                    resp.json()["detail"]["code"] in ("forbidden", "platform_owner_only"),
                    f"admin restart {path} code",
                    resp.text,
                )
            else:
                check(resp.status_code in (403, 404, 405), f"admin restart variant {path}", resp.text)
        check(recorder.requests == [], "admin restart must not proxy", recorder.requests)
        check(env.runner.calls == [], "admin restart must not run worker", env.runner.calls)
        facts["admin_restart_aliases"] = {
            "statuses": restart_statuses,
            "canonical_aliases_403": True,
            "station_requests": 0,
            "worker_calls": 0,
        }

        # 13. Plain primary /start and /stop (no operation correlation) keep worker path.
        recorder.clear()
        env.runner.calls.clear()
        plain_start = env.client.post(
            f"/api/admin/stations/{slug}/start", headers=admin
        )
        check(plain_start.status_code == 200, "plain start status", plain_start.text)
        plain_start_body = plain_start.json()
        check(plain_start_body.get("ok") is True and plain_start_body.get("action") == "start", "plain start response", plain_start_body)
        check(("start", sid) in env.runner.calls, "plain start worker", env.runner.calls)
        check(
            all(
                r["path"] not in ("/api/admin/station/start", "/api/admin/station/stop")
                for r in recorder.requests
            ),
            "plain start must not call station operation endpoint",
            [r["path"] for r in recorder.requests],
        )
        prow3 = platform_station_row(env, sid)
        check(
            prow3["desired_state"] == "playing" and prow3["observed_state"] == "running",
            "plain start platform row",
            (prow3["desired_state"], prow3["observed_state"]),
        )
        plain_stop = env.client.post(
            f"/api/admin/stations/{slug}/stop", headers=admin
        )
        check(plain_stop.status_code == 200, "plain stop status", plain_stop.text)
        plain_stop_body = plain_stop.json()
        check(plain_stop_body.get("ok") is True and plain_stop_body.get("action") == "stop", "plain stop response", plain_stop_body)
        check(("stop", sid) in env.runner.calls, "plain stop worker", env.runner.calls)
        check(
            all(
                r["path"] not in ("/api/admin/station/start", "/api/admin/station/stop")
                for r in recorder.requests
            ),
            "plain stop must not call station operation endpoint",
            [r["path"] for r in recorder.requests],
        )
        check("station_state_sync" in plain_stop_body, "plain stop station_state_sync field")
        prow4 = platform_station_row(env, sid)
        check(
            prow4["desired_state"] == "stopped" and prow4["observed_state"] == "stopped",
            "plain stop platform row",
            (prow4["desired_state"], prow4["observed_state"]),
        )
        facts["plain_primary_worker_path"] = {
            "start": {
                "status": plain_start.status_code,
                "action": plain_start_body.get("action"),
                "worker_calls": [c for c in env.runner.calls if c[0] in ("start", "stop")],
                "station_operation_calls": 0,
            },
            "stop": {
                "status": plain_stop.status_code,
                "action": plain_stop_body.get("action"),
                "station_state_synced": plain_stop_body.get("station_state_synced"),
                "station_operation_calls": 0,
            },
        }
    return facts


# ---------------------------------------------------------------------------
# Scenario 2: unavailable station backend fallback + reachable errors unchanged
# ---------------------------------------------------------------------------
def scenario_unavailable_and_errors():
    facts = {}
    with platform_env(WORK_ROOT / "env2") as env:
        station, runtime, recorder = prepare_station(
            env, WORK_ROOT / "env2", name="Offline Probe", slug="offline-probe"
        )
        sid, slug = station["id"], station["slug"]
        create_admin(env, "offline-admin", "offline-pass-1", station_ids=[sid])
        admin = admin_headers(env, "offline-admin", "offline-pass-1")
        seed_track_and_playlist(runtime)
        env.runner.calls.clear()
        recorder.clear()

        # Simulate platform intent currently playing for fallback stop convergence.
        set_platform_station(env, sid, desired_state="playing", observed_state="running")

        raising = RaisingTransport()
        env.app.state.station_transport = raising
        env.runner.calls.clear()
        start_down = env.client.post(
            f"/api/admin/stations/{slug}/station/start",
            headers={**admin, "Idempotency-Key": "probe-down-start-key"},
            json={"operation_id": "op_probe_down_start"},
        )
        check(start_down.status_code == 502, "unreachable start status", start_down.text)
        check(
            start_down.json()["detail"]["code"] == "station_unavailable",
            "unreachable start code",
            start_down.text,
        )
        check(env.runner.calls == [], "unreachable start must not run worker", env.runner.calls)
        prow = platform_station_row(env, sid)
        check(
            prow["desired_state"] == "playing" and prow["observed_state"] == "running",
            "unreachable start must not invent success/rollback",
            (prow["desired_state"], prow["observed_state"]),
        )
        check(station_op_rows(runtime) == [], "unreachable start must not create station op")
        down_paths = [r["path"] for r in raising.requests]
        check("/api/admin/station/start" in down_paths, "start proxy attempted", down_paths)
        facts["unreachable_start"] = {
            "status": start_down.status_code,
            "code": start_down.json()["detail"]["code"],
            "worker_calls": 0,
            "station_requests": down_paths,
            "platform_row": {
                "desired_state": prow["desired_state"],
                "observed_state": prow["observed_state"],
            },
            "station_operations": 0,
        }

        raising.requests.clear()
        env.runner.calls.clear()
        stop_down = env.client.post(
            f"/api/admin/stations/{slug}/station/stop",
            headers={**admin, "Idempotency-Key": "probe-down-stop-key"},
            json={"operation_id": "op_probe_down_stop"},
        )
        check(stop_down.status_code == 200, "unreachable stop fallback status", stop_down.text)
        stop_body = stop_down.json()
        check(stop_body.get("ok") is True, "fallback stop ok", stop_body)
        check(stop_body.get("action") == "stop", "fallback stop action", stop_body)
        check(("stop", sid) in env.runner.calls, "fallback stop runs worker", env.runner.calls)
        check(stop_body.get("station_state_synced") is False, "fallback stop station_state_synced false", stop_body)
        sync_info = stop_body.get("station_state_sync") or {}
        check(sync_info.get("applied") is False, "fallback stop sync applied false", stop_body)
        prow2 = platform_station_row(env, sid)
        check(
            prow2["desired_state"] == "stopped" and prow2["observed_state"] == "stopped",
            "fallback stop converges platform row",
            (prow2["desired_state"], prow2["observed_state"]),
        )
        check(station_op_rows(runtime) == [], "fallback stop no station op when unreachable")
        down_stop_paths = [r["path"] for r in raising.requests]
        check("/api/admin/station/stop" in down_stop_paths, "stop proxy attempted", down_stop_paths)
        check("/api/internal/station/stopped" in down_stop_paths, "finalizer attempted", down_stop_paths)
        facts["unreachable_stop_fallback"] = {
            "status": stop_down.status_code,
            "ok": stop_body.get("ok"),
            "action": stop_body.get("action"),
            "station_state_synced": stop_body.get("station_state_synced"),
            "station_state_sync": sync_info,
            "worker_calls": list(env.runner.calls),
            "station_requests": down_stop_paths,
            "platform_row": {
                "desired_state": prow2["desired_state"],
                "observed_state": prow2["observed_state"],
            },
            "station_operations": 0,
        }

        # Restore reachable transport for real station validation errors.
        env.app.state.station_transport = httpx.ASGITransport(app=recorder)
        recorder.clear()
        env.runner.calls.clear()
        invalid_results = {}
        for action in ("start", "stop"):
            resp = env.client.post(
                f"/api/admin/stations/{slug}/station/{action}",
                headers=admin,
                json={"operation_id": "bad id"},
            )
            check(resp.status_code == 422, f"invalid op {action} status", resp.text)
            check(
                resp.json()["detail"]["code"] == "invalid_operation_id",
                f"invalid op {action} code",
                resp.text,
            )
            invalid_results[action] = {
                "status": resp.status_code,
                "detail": resp.json()["detail"],
            }
        check(env.runner.calls == [], "reachable validation errors must not run worker fallback", env.runner.calls)
        check(station_op_rows(runtime) == [], "invalid operation ids must not create station ops")
        invalid_proxy_paths = [
            r["path"]
            for r in recorder.requests
            if r["path"].startswith("/api/admin/station/")
        ]
        check(
            invalid_proxy_paths == ["/api/admin/station/start", "/api/admin/station/stop"],
            "validation errors came from real proxied station backend",
            invalid_proxy_paths,
        )
        facts["reachable_real_validation_errors"] = {
            "responses": invalid_results,
            "proxied_paths": invalid_proxy_paths,
            "worker_calls": 0,
            "station_operations": 0,
        }

        # Reachable backend returns 502: relayed unchanged for both start and stop.
        injector = ErrorInjectingASGI(
            runtime["app"],
            {"/api/admin/station/start", "/api/admin/station/stop"},
        )
        env.app.state.station_transport = httpx.ASGITransport(app=injector)
        env.runner.calls.clear()
        relayed = {}
        for action, op in (("start", "op_probe_err_start"), ("stop", "op_probe_err_stop")):
            resp = env.client.post(
                f"/api/admin/stations/{slug}/station/{action}",
                headers=admin,
                json={"operation_id": op},
            )
            check(resp.status_code == 502, f"relayed 502 {action} status", resp.text)
            detail = resp.json()["detail"]
            check(
                detail.get("code") == "station_backend_probe_reject"
                and detail.get("message") == "Станционный backend отклонил действие.",
                f"relayed 502 {action} body unchanged",
                resp.text,
            )
            relayed[action] = {
                "status": resp.status_code,
                "detail": detail,
            }
        check(env.runner.calls == [], "reachable 502 must not trigger worker fallback", env.runner.calls)
        check(station_op_rows(runtime) == [], "relayed 502 must not create station ops")
        facts["reachable_backend_502_relayed"] = {
            "responses": relayed,
            "worker_calls": 0,
            "station_operations": 0,
        }
    return facts


# ---------------------------------------------------------------------------
# Scenario 3: primary alias detection (body/header) and header-only stop
# ---------------------------------------------------------------------------
def scenario_primary_alias_detection():
    facts = {}
    with platform_env(WORK_ROOT / "env3") as env:
        station, runtime, recorder = prepare_station(
            env, WORK_ROOT / "env3", name="Alias Probe", slug="alias-probe"
        )
        sid, slug = station["id"], station["slug"]
        create_admin(env, "alias-admin", "alias-pass-1", station_ids=[sid])
        admin = admin_headers(env, "alias-admin", "alias-pass-1")
        seed_track_and_playlist(runtime)
        env.runner.calls.clear()
        recorder.clear()

        results = {}
        # body operation_id only
        started = env.client.post(
            f"/api/admin/stations/{slug}/start",
            headers=admin,
            json={"operation_id": "op_probe_alias_body"},
        )
        check(started.status_code == 200, "primary body start status", started.text)
        body = started.json()
        check(body.get("operation_id") == "op_probe_alias_body", "primary body op", body)
        check(("start_engine", sid) in env.runner.calls, "primary body start uses engine worker", env.runner.calls)
        check(("start", sid) not in env.runner.calls, "primary body start no direct worker")
        check(
            any(r["path"] == "/api/admin/station/start" for r in recorder.requests),
            "primary body start proxy recorded",
            [r["path"] for r in recorder.requests],
        )
        results["primary_start_body_operation_id"] = {
            "status": started.status_code,
            "operation_id": body.get("operation_id"),
            "phase": body.get("phase"),
            "proxied": True,
        }

        # header Idempotency-Key only on stop (no body)
        recorder.clear()
        env.runner.calls.clear()
        stopped = env.client.post(
            f"/api/admin/stations/{slug}/stop",
            headers={**admin, "Idempotency-Key": "probe-primary-stop-header"},
        )
        check(stopped.status_code == 200, "primary header stop status", stopped.text)
        sbody = stopped.json()
        check(sbody.get("phase") == "confirmed" and sbody.get("state") == "off", "primary header stop confirmed", sbody)
        check(sbody.get("operation_id"), "primary header stop has operation_id", sbody)
        check(("stop_engine", sid) in env.runner.calls, "primary header stop engine worker", env.runner.calls)
        stop_req = next(r for r in recorder.requests if r["path"] == "/api/admin/station/stop")
        check(
            stop_req["headers"].get("idempotency-key") == "probe-primary-stop-header",
            "header-only stop preserves idempotency-key",
            stop_req["headers"].get("idempotency-key"),
        )
        results["primary_stop_idempotency_header_only"] = {
            "status": stopped.status_code,
            "operation_id": sbody.get("operation_id"),
            "phase": sbody.get("phase"),
            "proxied": True,
        }

        # X-Operation-Id header only on start (no body)
        recorder.clear()
        env.runner.calls.clear()
        started2 = env.client.post(
            f"/api/admin/stations/{slug}/start",
            headers={**admin, "X-Operation-Id": "op_probe_alias_header"},
        )
        check(started2.status_code == 200, "primary header start status", started2.text)
        b2 = started2.json()
        check(b2.get("operation_id") == "op_probe_alias_header", "primary header start op", b2)
        check(
            ("start_engine", sid) in env.runner.calls and ("start", sid) not in env.runner.calls,
            "primary header start uses engine worker",
            env.runner.calls,
        )
        results["primary_start_x_operation_id_header_only"] = {
            "status": started2.status_code,
            "operation_id": b2.get("operation_id"),
            "phase": b2.get("phase"),
            "proxied": True,
        }
        facts = results
    return facts


# ---------------------------------------------------------------------------
# Scenario 4: pending bitrate restart semantics with real station backend
# ---------------------------------------------------------------------------
def scenario_bitrate_restart():
    facts = {}
    root = Path(tempfile.mkdtemp(prefix="s-bitrate-", dir=str(WORK_ROOT)))
    with platform_env(root / "env") as env:
        target = create_station(
            env, name="Bitrate Target", slug="bitrate-target", icon="Orbit", color="#B9A5E8"
        )["station"]
        other = create_station(
            env, name="Bitrate Other", slug="bitrate-other", icon="Star", color="#93D18D"
        )["station"]
        sid, slug = target["id"], target["slug"]
        sid2 = other["id"]
        admin_id = create_admin(env, "bitrate-admin", "bitrate-pass-1", station_ids=[sid])
        admin = admin_headers(env, "bitrate-admin", "bitrate-pass-1")
        runtime = build_station_runtime(env, root / "runtime", sid=sid, slug=slug)
        runtime["settings"].engine_socket.write_text("", encoding="utf-8")
        recorder = RecordingASGI(runtime["app"])
        env.app.state.station_transport = httpx.ASGITransport(app=recorder)
        seed_track_and_playlist(runtime)
        env.runner.calls.clear()
        recorder.clear()
        other_before = platform_station_row(env, sid2)

        def start_op(op_id, *, headers_extra=None, expect_status=200):
            return env.client.post(
                f"/api/admin/stations/{slug}/station/start",
                headers={**admin, "Idempotency-Key": f"{op_id}-key", **(headers_extra or {})},
                json={"operation_id": op_id},
            )

        # Initial operation-aware start: ordinary start_engine, no restart.
        started = start_op("op_bt_start")
        check(started.status_code == 200, "bt initial start", started.text)
        body = started.json()
        check(body.get("operation_id") == "op_bt_start", "bt initial op", body)
        check(body.get("application") in ("applied", "pending"), "bt initial application", body)
        check(body.get("engine_sync", {}).get("application") == body.get("application"), "bt initial engine_sync", body)
        check(body.get("engine_synced") == bool(body.get("engine_sync", {}).get("acknowledged")), "bt initial engine_synced", body)
        check(env.runner.calls == [("start_engine", sid)], "bt initial worker", env.runner.calls)
        check(not station_setting(runtime, "_platform_bitrate_restart_required"), "bt initial flag absent")
        prow = platform_station_row(env, sid)
        check((prow["desired_state"], prow["observed_state"]) == ("playing", "running"), "bt initial platform row", prow)

        # Already-playing station without pending flag: start_engine, not restart_engine.
        env.runner.calls.clear()
        plain = start_op("op_bt_plain_playing")
        check(plain.status_code == 200, "bt plain playing start", plain.text)
        plain_body = plain.json()
        check(plain_body.get("phase") != "failed", "bt plain phase", plain_body)
        check(env.runner.calls == [("start_engine", sid)], "bt plain playing must use start_engine not restart", env.runner.calls)

        # Change bitrate while playing -> real effective push marks pending restart.
        cfg = env.client.get(f"/api/admin/stations/{slug}/config", headers=admin)
        check(cfg.status_code == 200, "bt config get", cfg.text)
        cfg_body = cfg.json()
        revision = cfg_body.get("revision")
        check(isinstance(revision, int), "bt config revision", cfg_body)
        env.runner.calls.clear()
        updated = env.client.put(
            f"/api/admin/stations/{slug}/config",
            headers=admin,
            json={"revision": revision, "bitrate": 256},
        )
        check(updated.status_code == 200, "bt config put", updated.text)
        updated_body = updated.json()
        runtime_apply = updated_body.get("runtime_apply") or {}
        check(
            runtime_apply.get("applied") is True and runtime_apply.get("restart_required") is True,
            "bt config runtime_apply restart_required",
            updated_body,
        )
        check(station_setting(runtime, "_platform_bitrate_restart_required") == "1", "bt pending flag set")
        check("encoder_bitrate = 256" in runtime["settings"].encoder_file.read_text(encoding="utf-8"), "bt encoder 256 written")
        check(env.runner.calls == [], "bt config apply must not restart engine", env.runner.calls)

        # Operation-aware start must perform exactly one correlated restart_engine only for target.
        env.runner.calls.clear()
        restarted = start_op("op_bt_restart")
        check(restarted.status_code == 200, "bt restart start", restarted.text)
        rbody = restarted.json()
        check(rbody.get("operation_id") == "op_bt_restart", "bt restart op", rbody)
        check(rbody.get("phase") in ("preparing_queue", "recovering", "confirmed"), "bt restart phase", rbody.get("phase"))
        check("active_operation" in rbody and "last_operation" in rbody, "bt restart op views", rbody)
        check((rbody.get("last_operation") or {}).get("operation_id") == "op_bt_restart", "bt restart last op", rbody.get("last_operation"))
        check(rbody.get("desired") == "playing", "bt restart desired", rbody)
        check(rbody.get("application") in ("applied", "pending"), "bt restart application", rbody)
        check(rbody.get("engine_sync", {}).get("application") == rbody.get("application"), "bt restart engine_sync", rbody)
        check(rbody.get("engine_synced") == bool(rbody.get("engine_sync", {}).get("acknowledged")), "bt restart engine_synced", rbody)
        check(isinstance(rbody.get("state_revision"), int) and isinstance(rbody.get("applied_revision"), int), "bt restart revisions", rbody)
        check(env.runner.calls == [("restart_engine", sid)], "bt restart exact worker calls", env.runner.calls)
        check(not station_setting(runtime, "_platform_bitrate_restart_required"), "bt restart flag cleared")
        prow2 = platform_station_row(env, sid)
        check((prow2["desired_state"], prow2["observed_state"]) == ("playing", "running"), "bt restart platform row", prow2)
        check(platform_station_row(env, sid2) == other_before, "bt other station untouched after restart", (other_before, platform_station_row(env, sid2)))
        rows = station_op_rows(runtime)
        check(rows[-1]["operation_id"] == "op_bt_restart", "bt restart station op row", rows[-1])
        check(rows[-1]["kind"] == "start" and rows[-1]["phase"] in ("preparing_queue", "recovering", "confirmed"), "bt restart row phase", rows[-1])
        facts["pending_bitrate_restart"] = {
            "initial_worker_calls": [["start_engine", sid]],
            "plain_playing_worker_calls": [["start_engine", sid]],
            "config_runtime_apply": {
                "applied": runtime_apply.get("applied"),
                "restart_required": runtime_apply.get("restart_required"),
            },
            "flag_before_restart": "1",
            "restart_worker_calls": [["restart_engine", sid]],
            "response": {
                k: rbody.get(k)
                for k in (
                    "operation_id",
                    "phase",
                    "application",
                    "engine_sync",
                    "engine_synced",
                    "state_revision",
                    "applied_revision",
                    "desired",
                )
            },
            "flag_after_restart": station_setting(runtime, "_platform_bitrate_restart_required") or None,
            "platform_row": {"desired_state": prow2["desired_state"], "observed_state": prow2["observed_state"]},
            "other_station_unchanged": True,
        }

        # Three consecutive restart_engine failures (within one failure window):
        # flag and failed operations are preserved; each returns 502 with error.
        cfg2 = env.client.get(f"/api/admin/stations/{slug}/config", headers=admin).json()
        updated2 = env.client.put(
            f"/api/admin/stations/{slug}/config",
            headers=admin,
            json={"revision": cfg2["revision"], "bitrate": 320},
        )
        check(updated2.status_code == 200, "bt config2 put", updated2.text)
        check((updated2.json().get("runtime_apply") or {}).get("restart_required") is True, "bt config2 restart_required", updated2.text)
        check(station_setting(runtime, "_platform_bitrate_restart_required") == "1", "bt flag set for failures")
        env.runner.calls.clear()
        env.runner.fail_actions.add("restart_engine")
        failure_records = []
        try:
            for attempt in range(1, 4):
                op_id = f"op_bt_restart_fail_{attempt}"
                failed = start_op(op_id)
                check(failed.status_code == 502, f"bt failed restart {attempt} status", failed.text)
                check(failed.json().get("detail", {}).get("code") == "engine_restart_failed", f"bt failed restart {attempt} code", failed.text)
                flag_now = station_setting(runtime, "_platform_bitrate_restart_required")
                check(flag_now == "1", f"bt failure {attempt} keeps flag", flag_now)
                failures_raw = station_setting(runtime, "_engine_failures") or "[]"
                failures = json.loads(failures_raw)
                check(len(failures) == attempt, f"bt failure {attempt} recorded count", len(failures))
                last_err = station_setting(runtime, "engine_last_error") or ""
                check("Не удалось перезапустить движок" in last_err, f"bt failure {attempt} engine_last_error", last_err)
                fail_row = next(r for r in station_op_rows(runtime) if r["operation_id"] == op_id)
                check(fail_row["phase"] == "failed", f"bt failure {attempt} op phase", fail_row)
                check(fail_row["error_code"] == "engine_restart_failed", f"bt failure {attempt} op code", fail_row)
                check(env.runner.calls == [("restart_engine", sid)] * attempt, f"bt failure {attempt} worker calls", env.runner.calls)
                check(platform_station_row(env, sid2) == other_before, f"bt other untouched after failure {attempt}")
                failure_records.append({
                    "attempt": attempt,
                    "status": failed.status_code,
                    "code": failed.json().get("detail", {}).get("code"),
                    "flag": flag_now,
                    "failures_count": len(failures),
                    "engine_last_error": last_err,
                    "operation_phase": fail_row["phase"],
                    "operation_error_code": fail_row["error_code"],
                })
        finally:
            env.runner.fail_actions.discard("restart_engine")
        check(env.runner.calls == [("restart_engine", sid)] * 3, "bt three failed worker calls", env.runner.calls)

        # 4th attempt succeeds: failures/error ids/flag cleared, healthy state.
        retried = start_op("op_bt_restart_retry")
        check(retried.status_code == 200, "bt retry start", retried.text)
        retry_body = retried.json()
        check(retry_body.get("operation_id") == "op_bt_restart_retry", "bt retry op", retry_body)
        check(retry_body.get("phase") in ("preparing_queue", "recovering", "confirmed"), "bt retry phase", retry_body.get("phase"))
        check(retry_body.get("phase") != "failed", "bt retry not failed", retry_body.get("phase"))
        check(retry_body.get("desired") == "playing", "bt retry desired", retry_body)
        check(retry_body.get("application") in ("applied", "pending"), "bt retry application", retry_body)
        check(not retry_body.get("error") and not retry_body.get("last_error"), "bt retry response no error", retry_body)
        check(env.runner.calls == [("restart_engine", sid)] * 4, "bt retry worker calls 3 failed + 1 success", env.runner.calls)
        flag_after = station_setting(runtime, "_platform_bitrate_restart_required")
        check(not flag_after, "bt retry flag cleared", flag_after)
        failures_after = station_setting(runtime, "_engine_failures")
        check(not failures_after, "bt retry failures cleared", failures_after)
        last_error_after = station_setting(runtime, "engine_last_error")
        check(not last_error_after, "bt retry engine_last_error cleared", last_error_after)
        for key in ("_engine_last_error_id", "_engine_last_error_correlation_id"):
            value = station_setting(runtime, key)
            check(not value, f"bt retry {key} cleared", value)
        prow3 = platform_station_row(env, sid)
        check((prow3["desired_state"], prow3["observed_state"]) == ("playing", "running"), "bt retry platform row", prow3)
        check(prow3.get("last_lifecycle_error") is None, "bt retry platform last_lifecycle_error cleared", prow3)
        check(platform_station_row(env, sid2) == other_before, "bt other untouched after retry")
        state_retry = env.client.get(f"/api/admin/stations/{slug}/station/state", headers=admin)
        status_retry = env.client.get(f"/api/admin/stations/{slug}/station/status", headers=admin)
        check(state_retry.status_code == 200, "bt state after retry", state_retry.text)
        check(status_retry.status_code == 200, "bt status after retry", status_retry.text)
        for label, payload in (("state", state_retry.json()), ("status", status_retry.json())):
            check(payload.get("state") != "error", f"bt {label} state healthy", payload)
            check(payload.get("status") != "error", f"bt {label} status healthy", payload)
            check(payload.get("reason") not in ("engine_unavailable", "engine_sync_failed", "playback_stalled"), f"bt {label} reason healthy", payload.get("reason"))
            check(not payload.get("last_error"), f"bt {label} no last_error", payload.get("last_error"))
            serialized = json.dumps(payload, ensure_ascii=False)
            check("engine_unavailable" not in serialized and "engine_sync_failed" not in serialized, f"bt {label} no error codes", serialized[:400])
        rows_after = station_op_rows(runtime)
        by_id = {r["operation_id"]: r for r in rows_after}
        check(by_id["op_bt_restart_retry"]["phase"] in ("preparing_queue", "recovering", "confirmed"), "bt retry operation row phase", by_id["op_bt_restart_retry"])
        check(all(by_id[f"op_bt_restart_fail_{i}"]["phase"] == "failed" for i in (1, 2, 3)), "bt failed operation rows", [by_id[f"op_bt_restart_fail_{i}"]["phase"] for i in (1, 2, 3)])
        facts["three_restart_failures_then_success"] = {
            "failures": failure_records,
            "retry": {
                "status": retried.status_code,
                "operation_id": retry_body.get("operation_id"),
                "phase": retry_body.get("phase"),
                "desired": retry_body.get("desired"),
                "application": retry_body.get("application"),
                "engine_sync": retry_body.get("engine_sync"),
                "engine_synced": retry_body.get("engine_synced"),
                "worker_calls": [["restart_engine", sid]] * 4,
                "flag_after": flag_after or None,
                "engine_failures_after": failures_after or None,
                "engine_last_error_after": last_error_after or None,
                "error_ids_after": {
                    key: station_setting(runtime, key) or None
                    for key in ("_engine_last_error_id", "_engine_last_error_correlation_id")
                },
                "platform_row": {
                    "desired_state": prow3["desired_state"],
                    "observed_state": prow3["observed_state"],
                    "last_lifecycle_error": prow3.get("last_lifecycle_error"),
                },
                "state_after": {
                    "state": state_retry.json().get("state"),
                    "status": state_retry.json().get("status"),
                    "reason": state_retry.json().get("reason"),
                    "last_error": state_retry.json().get("last_error"),
                },
                "status_after": {
                    "state": status_retry.json().get("state"),
                    "status": status_retry.json().get("status"),
                    "reason": status_retry.json().get("reason"),
                    "last_error": status_retry.json().get("last_error"),
                },
                "station_operation_phases": {
                    "failed": [by_id[f"op_bt_restart_fail_{i}"]["phase"] for i in (1, 2, 3)],
                    "retry": by_id["op_bt_restart_retry"]["phase"],
                },
                "other_station_unchanged": True,
            },
        }

        # Stopped station with lingering pending flag: ordinary start, no restart.
        env.runner.calls.clear()
        stopped = env.client.post(
            f"/api/admin/stations/{slug}/station/stop",
            headers={**admin, "Idempotency-Key": "bt-stop-key"},
            json={"operation_id": "op_bt_stop"},
        )
        check(stopped.status_code == 200, "bt stop", stopped.text)
        stop_body = stopped.json()
        check(stop_body.get("phase") == "confirmed" and stop_body.get("state") == "off", "bt stop confirmed", stop_body)
        check(stop_body.get("application") == "applied" and stop_body.get("engine_synced") is True, "bt stop full sync", stop_body)
        check(env.runner.calls == [("stop_engine", sid)], "bt stop worker", env.runner.calls)
        set_station_setting(runtime, "_platform_bitrate_restart_required", "1")
        env.runner.calls.clear()
        stopped_start = start_op("op_bt_stopped_start")
        check(stopped_start.status_code == 200, "bt stopped start", stopped_start.text)
        stopped_body = stopped_start.json()
        check(stopped_body.get("phase") != "failed" and stopped_body.get("desired") == "playing", "bt stopped start response", stopped_body)
        check(env.runner.calls == [("start_engine", sid)], "bt stopped start must use start_engine", env.runner.calls)
        check(not station_setting(runtime, "_platform_bitrate_restart_required"), "bt stopped start clears flag")
        check(platform_station_row(env, sid2) == other_before, "bt other untouched after stopped start")
        facts["stopped_lingering_flag"] = {
            "worker_calls": [["start_engine", sid]],
            "restart_engine_calls": 0,
            "flag_after": station_setting(runtime, "_platform_bitrate_restart_required") or None,
            "desired": stopped_body.get("desired"),
            "phase": stopped_body.get("phase"),
        }
    return facts


# ---------------------------------------------------------------------------
# Scenario 5: transient pre-apply failure + failed start no post-retry
# ---------------------------------------------------------------------------
def scenario_preapply_transient_and_failed_start():
    facts = {}
    # --- Part A: 503 x2 -> post-start bounded retry applies real settings ---
    root1 = Path(tempfile.mkdtemp(prefix="s-preapply-ok-", dir=str(WORK_ROOT)))
    with platform_env(root1 / "env") as env:
        station = create_station(
            env, name="Flaky Preapply", slug="flaky-preapply", icon="Orbit", color="#B9A5E8"
        )["station"]
        sid, slug = station["id"], station["slug"]
        create_admin(env, "flaky-admin", "flaky-pass-1", station_ids=[sid])
        admin = admin_headers(env, "flaky-admin", "flaky-pass-1")
        set_platform_station(env, sid, bitrate_override=256)
        runtime = build_station_runtime(env, root1 / "runtime", sid=sid, slug=slug)
        runtime["settings"].engine_socket.write_text("", encoding="utf-8")
        seed_track_and_playlist(runtime)
        transport = FlakyEffectiveTransport(runtime["app"], fail_effective=2)
        env.app.state.station_transport = transport
        env.runner.calls.clear()
        started = env.client.post(
            f"/api/admin/stations/{slug}/station/start",
            headers={**admin, "Idempotency-Key": "flaky-start-key"},
            json={"operation_id": "op_flaky_start"},
        )
        check(started.status_code == 200, "flaky start status", started.text)
        body = started.json()
        check(body.get("operation_id") == "op_flaky_start", "flaky start op", body)
        check(body.get("phase") != "failed" and body.get("desired") == "playing", "flaky start phase/desired", body)
        check(body.get("application") in ("applied", "pending"), "flaky start application", body)
        check(body.get("engine_sync", {}).get("application") == body.get("application"), "flaky engine_sync", body)
        check(body.get("engine_synced") == bool(body.get("engine_sync", {}).get("acknowledged")), "flaky engine_synced", body)
        check("active_operation" in body and "last_operation" in body, "flaky operation views", body)
        check((body.get("last_operation") or {}).get("operation_id") == "op_flaky_start", "flaky last op", body.get("last_operation"))
        check(isinstance(body.get("state_revision"), int) and isinstance(body.get("applied_revision"), int), "flaky revisions", body)
        check(env.runner.calls == [("start_engine", sid)], "flaky worker calls", env.runner.calls)
        initial_effective_requests = transport.effective_requests
        initial_failures_remaining = transport.fail_effective_remaining
        check(initial_effective_requests == 3, "flaky pre-apply + 2 retries = 3 effective requests", initial_effective_requests)
        check(initial_failures_remaining == 0, "flaky transient failures consumed", initial_failures_remaining)
        check(station_setting(runtime, "bitrate") == "256", "flaky bitrate setting applied", station_setting(runtime, "bitrate"))
        encoder = runtime["settings"].encoder_file.read_text(encoding="utf-8")
        check("encoder_bitrate = 256" in encoder, "flaky encoder file updated", encoder)
        check(station_setting(runtime, "_platform_bitrate_restart_required") == "1", "flaky pending restart flag after late apply")
        frow = next(r for r in station_op_rows(runtime) if r["operation_id"] == "op_flaky_start")
        check(frow["kind"] == "start" and frow["phase"] != "failed", "flaky station operation", frow)

        # The next operation-aware start applies the pending restart and clears flag.
        env.runner.calls.clear()
        followup = env.client.post(
            f"/api/admin/stations/{slug}/station/start",
            headers={**admin, "Idempotency-Key": "flaky-followup-key"},
            json={"operation_id": "op_flaky_followup"},
        )
        check(followup.status_code == 200, "flaky followup status", followup.text)
        fbody = followup.json()
        check(fbody.get("operation_id") == "op_flaky_followup" and fbody.get("phase") in ("preparing_queue", "recovering", "confirmed"), "flaky followup response", fbody)
        check(env.runner.calls == [("restart_engine", sid)], "flaky followup restarts engine", env.runner.calls)
        check(not station_setting(runtime, "_platform_bitrate_restart_required"), "flaky followup clears flag")
        prow = platform_station_row(env, sid)
        check((prow["desired_state"], prow["observed_state"]) == ("playing", "running"), "flaky followup platform row", prow)
        facts["transient_preapply_retry"] = {
            "response": {
                k: body.get(k)
                for k in ("operation_id", "phase", "application", "engine_sync", "engine_synced", "state_revision", "applied_revision")
            },
            "effective_requests_at_initial_response": initial_effective_requests,
            "failures_remaining_at_initial_response": initial_failures_remaining,
            "effective_requests_total_with_followup": transport.effective_requests,
            "worker_calls": [["start_engine", sid]],
            "station_bitrate": "256",
            "encoder_updated": True,
            "pending_restart_flag_after_late_apply": "1",
            "followup_worker_calls": [["restart_engine", sid]],
            "followup_flag_after": station_setting(runtime, "_platform_bitrate_restart_required") or None,
        }

    # --- Part B: failed start (pre-apply failed + real worker refusal) does NOT post-retry ---
    root2 = Path(tempfile.mkdtemp(prefix="s-preapply-fail-", dir=str(WORK_ROOT)))
    with platform_env(root2 / "env") as env:
        station = create_station(
            env, name="Failed Preapply", slug="failed-preapply", icon="Orbit", color="#B9A5E8"
        )["station"]
        sid, slug = station["id"], station["slug"]
        create_admin(env, "failed-admin", "failed-pass-1", station_ids=[sid])
        admin = admin_headers(env, "failed-admin", "failed-pass-1")
        runtime = build_station_runtime(env, root2 / "runtime", sid=sid, slug=slug)
        runtime["settings"].engine_socket.write_text("", encoding="utf-8")
        seed_track_and_playlist(runtime)
        transport = FlakyEffectiveTransport(runtime["app"], fail_effective=1)
        env.app.state.station_transport = transport
        env.runner.calls.clear()
        env.runner.fail_actions.add("start_engine")
        try:
            failed = env.client.post(
                f"/api/admin/stations/{slug}/station/start",
                headers={**admin, "Idempotency-Key": "failed-preapply-key"},
                json={"operation_id": "op_failed_preapply"},
            )
        finally:
            env.runner.fail_actions.discard("start_engine")
        check(failed.status_code == 502, "failed start status", failed.text)
        check(failed.json().get("detail", {}).get("code") == "engine_start_failed", "failed start code", failed.text)
        check(transport.effective_requests == 1, "failed start must not post-retry effective settings", transport.effective_requests)
        check(transport.fail_effective_remaining == 0, "failed start effective failure consumed", transport.fail_effective_remaining)
        check(env.runner.calls == [("start_engine", sid)], "failed start worker attempted once", env.runner.calls)
        frow = next(r for r in station_op_rows(runtime) if r["operation_id"] == "op_failed_preapply")
        check(frow["phase"] == "failed", "failed start operation phase", frow)
        facts["failed_start_no_post_retry"] = {
            "status": failed.status_code,
            "code": failed.json().get("detail", {}).get("code"),
            "effective_requests": transport.effective_requests,
            "effective_requests_after": transport.effective_requests,
            "worker_calls": [["start_engine", sid]],
            "station_operation_phase": frow["phase"],
            "station_operation_error_code": frow.get("error_code"),
        }
    return facts


def main():
    global WORK_ROOT
    TMP_ROOT.mkdir(parents=True, exist_ok=True)
    WORK_ROOT = Path(tempfile.mkdtemp(prefix="run-", dir=str(TMP_ROOT)))
    (WORK_ROOT / "env1").mkdir()
    (WORK_ROOT / "env2").mkdir()
    (WORK_ROOT / "env3").mkdir()
    patch_platform_disk()
    randomness.reset_state()
    scenarios = [
        ("gateway_operation_contract_surfaces_ACL_CSRF_maintenance", scenario_full_contract),
        ("gateway_unavailable_fallback_and_reachable_errors", scenario_unavailable_and_errors),
        ("primary_alias_operation_correlation_detection", scenario_primary_alias_detection),
        ("bitrate_restart_semantics_real_backend", scenario_bitrate_restart),
        ("preapply_transient_retry_and_failed_start_no_retry", scenario_preapply_transient_and_failed_start),
    ]
    out = {
        "candidate": CANDIDATE,
        "version": (REPO / "VERSION").read_text().strip(),
        "method": "real platform gateway ASGI + real station backend ASGI via httpx.ASGITransport; external engine/icecast/systemctl simulated",
        "scenarios": [],
    }
    all_ok = True
    for name, fn in scenarios:
        try:
            facts = fn()
            out["scenarios"].append(
                {"name": name, "passed": True, "facts": facts}
            )
        except Exception as exc:  # noqa: BLE001
            all_ok = False
            out["scenarios"].append(
                {
                    "name": name,
                    "passed": False,
                    "error": f"{type(exc).__name__}: {exc}",
                    "traceback": traceback.format_exc(),
                }
            )
        finally:
            randomness.reset_state()
    out["summary"] = {
        "total": len(scenarios),
        "passed": sum(1 for s in out["scenarios"] if s["passed"]),
        "failed": sum(1 for s in out["scenarios"] if not s["passed"]),
    }
    out["verdict"] = "PASS" if all_ok else "FAIL"
    target = PROBE_OUT
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(out, ensure_ascii=False, indent=2) + "\n")
    print(json.dumps(out, ensure_ascii=False, indent=2))
    sys.exit(0 if all_ok else 1)


if __name__ == "__main__":
    main()
