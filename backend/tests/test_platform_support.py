"""Shared helpers and deterministic test doubles for platform gateway tests."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse
from fastapi.testclient import TestClient

from app.platform import accounts, db

from app.platform.app import create_platform_app
from app.platform.config import PlatformSettings
from app.platform.crypto import derive_station_token, load_platform_secret
from app.util import Clock

OWNER_USERNAME = "owner"
OWNER_PASSWORD = "owner-pass-123"
INTERNAL_TOKEN = "platform-test-token"


class FakeClock(Clock):
    def __init__(self, start: datetime | None = None) -> None:
        self.current = start or datetime(2026, 12, 14, 10, 0, tzinfo=timezone.utc)

    def now(self) -> datetime:
        return self.current

    def advance(self, seconds: float) -> datetime:
        self.current = self.current + timedelta(seconds=seconds)
        return self.current


class FakeRunner:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []
        self.fail_actions: set[str] = set()

    def __call__(self, action: str, station_id: str):
        self.calls.append((action, station_id))
        if action in self.fail_actions:
            raise RuntimeError("runner failed")
        return {"ok": True, "action": action, "station_id": station_id}


class FakeServiceInspector:
    def __init__(self, status: str = "active") -> None:
        self.status = status
        self.units: list[str] = []

    def unit_active(self, unit: str) -> str:
        self.units.append(unit)
        return self.status


def make_fake_station_app(expected_secret: bytes | None = None):
    app = FastAPI()
    state = SimpleNamespace(
        calls=[],
        effective_calls=[],
        effective_paths=[],
        effective_headers=[],
        health_headers=[],
        health_calls=0,
        effective_status=200,
        effective_restart_required=False,
        effective_status_by_station={},
        effective_restart_required_by_station={},
        public_payload=None,
        public_queue_payload=None,
        public_queue_by_slug={},
        public_queue_calls=[],
        public_queue_fail_origins=set(),
        cover_bytes=b"\xff\xd8\xff\xe0fake-jpeg",
        health_state="off",
        health_desired="stopped",
        health_listeners=0,
        health_status_code=200,
        finalize_calls=0,
    )

    def _check_token(request: Request):
        if expected_secret is not None:
            provided = request.headers.get("X-VD-Platform-Token") or ""
            station_id = request.headers.get("X-VD-Station-Id") or ""
            expected = (
                derive_station_token(expected_secret, station_id)
                if station_id
                else ""
            )
            if not expected or not hmac.compare_digest(provided, expected):
                return JSONResponse(
                    {"detail": {"code": "forbidden", "message": "bad token"}},
                    status_code=403,
                )
        return None

    async def _effective(request: Request):
        rejection = _check_token(request)
        if rejection is not None:
            return rejection
        body = await request.json()
        state.effective_calls.append(body)
        state.effective_paths.append(request.url.path)
        state.effective_headers.append(dict(request.headers))
        station_id = body.get("station_id") if isinstance(body, dict) else None
        status = state.effective_status_by_station.get(station_id, state.effective_status)
        if status != 200:
            return JSONResponse(
                {"detail": {"code": "rejected", "message": "bad"}},
                status_code=status,
            )
        restart_required = state.effective_restart_required_by_station.get(
            station_id, state.effective_restart_required
        )
        return {
            "ok": True,
            "applied": True,
            "restart_required": bool(restart_required),
        }

    @app.post("/api/internal/station/effective-settings")
    async def effective_settings(request: Request):
        return await _effective(request)

    @app.post("/api/internal/platform/effective-settings")
    async def effective_settings_alias(request: Request):
        return await _effective(request)

    @app.get("/api/public/now-playing")
    def public_now_playing():
        payload = state.public_payload or {
            "station": {
                "name": "Old Station Name",
                "description": "old",
                "status": "on_air",
                "status_label": "В эфире",
                "stream_url": "https://old.example/radio.mp3",
                "m3u_url": "https://old.example/radio.m3u",
                "pls_url": "https://old.example/radio.pls",
                "base_url": "https://old.example",
                "public_origins": [],
                "desired": "playing",
            },
            "track": {
                "id": "trk1",
                "title": "Track One",
                "artist": "Artist",
                "cover_url": "https://old.example/api/public/cover/trk1?v=2",
            },
            "next_track": {
                "id": "trk2",
                "title": "Track Two",
                "cover_url": "/api/public/cover/trk2",
            },
            "listeners": {"available": True, "count": 3},
            "server_time": "2026-12-14T10:00:00Z",
        }
        return JSONResponse(payload)

    @app.get("/api/public/history")
    def public_history():
        return {
            "items": [
                {
                    "id": "h1",
                    "title": "Old Track",
                    "cover_url": "https://old.example/api/public/cover/trk1?v=1",
                }
            ],
            "server_time": "2026-12-14T10:00:00Z",
        }

    @app.api_route("/api/public/queue", methods=["GET", "HEAD"])
    def public_queue(request: Request):
        slug = request.headers.get("X-VD-Station-Slug") or ""
        origin = request.headers.get("X-VD-Public-Origin") or ""
        state.public_queue_calls.append(
            {
                "method": request.method,
                "slug": slug,
                "origin": origin,
                "path": request.url.path,
                "query": request.url.query,
                "headers": dict(request.headers),
            }
        )
        if origin in state.public_queue_fail_origins:
            return JSONResponse(
                {"detail": {"code": "unavailable", "message": "primary down"}},
                status_code=503,
            )
        payload = state.public_queue_by_slug.get(slug) or state.public_queue_payload
        if payload is None:
            payload = {
                "queue_revision": 4,
                "server_time": "2026-12-14T10:00:00Z",
                "stopped": False,
                "items": [
                    {
                        "position": 0,
                        "title": "Queue One",
                        "artist": "Artist",
                        "duration": 120.0,
                        "cover_url": "https://old.example/api/public/cover/trk2?v=3",
                    },
                    {
                        "position": 1,
                        "title": "Queue Two",
                        "artist": None,
                        "duration": 180.0,
                        "cover_url": "/api/public/cover/trk3",
                    },
                ],
            }
        return JSONResponse(payload)

    @app.get("/api/public/events")
    async def public_events():
        async def gen():
            yield "data: " + json.dumps(
                {
                    "station": {
                        "name": "Old",
                        "stream_url": "https://old.example/radio.mp3",
                    },
                    "track": {
                        "title": "SSE Track",
                        "cover_url": "https://old.example/api/public/cover/trk1",
                    },
                }
            ) + "\n\n"
            yield ": heartbeat\n\n"

        return StreamingResponse(gen(), media_type="text/event-stream")

    @app.get("/api/public/cover/{track_id}")
    def public_cover(track_id: str, source: str | None = None):
        return Response(
            content=state.cover_bytes,
            media_type="image/jpeg",
            headers={"Cache-Control": "public, max-age=300", "ETag": '"cover1"'},
        )

    @app.get("/api/public/playlist-cover/{playlist_id}")
    def public_playlist_cover(playlist_id: str):
        return Response(content=state.cover_bytes, media_type="image/jpeg")

    @app.post("/api/internal/platform/station-stop")
    @app.post("/api/internal/station/stopped")
    def platform_station_stop(request: Request):
        rejection = _check_token(request)
        if rejection is not None:
            return rejection
        state.finalize_calls += 1
        return {
            "ok": True,
            "status": {
                "state": "off",
                "status": "off",
                "desired": "stopped",
                "reason": "stopped_by_owner",
            },
        }

    @app.get("/api/internal/platform/health")
    def platform_health(request: Request):
        state.health_calls += 1
        state.health_headers.append(dict(request.headers))
        rejection = _check_token(request)
        if rejection is not None:
            return rejection
        if state.health_status_code != 200:
            return JSONResponse(
                {"detail": {"code": "unavailable", "message": "starting"}},
                status_code=state.health_status_code,
            )
        return {
            "ok": True,
            "status": "ok",
            "state": state.health_state,
            "desired": state.health_desired,
            "listeners": state.health_listeners,
            "station": {
                "id": request.headers.get("X-VD-Station-Id") or "",
                "slug": request.headers.get("X-VD-Station-Slug") or "",
                "state": state.health_state,
                "desired": state.health_desired,
            },
        }

    @app.api_route(
        "/api/admin/{rest:path}",
        methods=["GET", "POST", "PUT", "PATCH", "DELETE", "HEAD"],
    )
    async def admin_catch_all(rest: str, request: Request):
        rejection = _check_token(request)
        if rejection is not None:
            return rejection
        raw = await request.body()
        record = {
            "method": request.method,
            "path": request.url.path,
            "query": request.url.query,
            "rest": rest,
            "headers": dict(request.headers),
            "body": raw,
        }
        state.calls.append(record)
        if rest == "station/skip":
            return {"ok": True, "skipped": True}
        if rest.startswith("tracks/") and rest.endswith("/download"):
            return Response(
                content=b"ID3-download-bytes",
                media_type="audio/mpeg",
                headers={"Content-Disposition": 'attachment; filename="track.mp3"'},
            )
        if rest == "items/events":
            async def gen():
                yield "data: first\n\n"
                yield "data: second\n\n"

            return StreamingResponse(gen(), media_type="text/event-stream")
        if rest == "slow-events":
            async def slow_gen():
                yield "data: first\n\n"
                await asyncio.sleep(1.2)
                yield "data: second\n\n"

            return StreamingResponse(slow_gen(), media_type="text/event-stream")
        if rest == "settings/origins":
            return {"owner_only": True, "origins": ["https://radio.example.test"]}
        if rest == "mutate":
            try:
                parsed = json.loads(raw.decode("utf-8")) if raw else None
            except ValueError:
                parsed = None
            return {
                "method": request.method,
                "path": request.url.path,
                "query": request.url.query,
                "json": parsed,
                "body_len": len(raw),
                "saw_cookie": "cookie" in request.headers,
                "saw_csrf": "x-csrf-token" in request.headers,
                "saw_platform_token": request.headers.get("X-VD-Platform-Token"),
                "account_id": request.headers.get("X-VD-Account-Id"),
                "station_slug": request.headers.get("X-VD-Station-Slug"),
            }
        return {
            "method": request.method,
            "path": request.url.path,
            "query": request.url.query,
            "rest": rest,
            "body": raw.decode("utf-8", errors="replace"),
        }

    app.state.fake = state
    return app


def make_fake_icecast_app():
    app = FastAPI()
    state = SimpleNamespace(
        paths=[],
        chunks=[b"\xff\xfb\x90\x00", b"audio-chunk-2"],
        status_code=200,
        available=True,
        reject_head=False,
        requests=[],
        icy_headers={
            "icy-name": "Test Stream",
            "icy-br": "128",
            "icy-metaint": "16000",
        },
    )

    def _wire_header(value: str) -> str:
        return str(value).encode("utf-8").decode("latin-1")

    @app.api_route("/s-{name}.mp3", methods=["GET", "HEAD"])
    async def mount(name: str, request: Request):
        state.paths.append(f"/s-{name}.mp3")
        state.requests.append(
            {"method": request.method, "headers": dict(request.headers)}
        )
        if state.reject_head and request.method == "HEAD":
            return Response(status_code=400, text="Bad Request")
        if not state.available:
            return JSONResponse({"error": "mount not found"}, status_code=404)
        if state.status_code != 200:
            return JSONResponse({"error": "unavailable"}, status_code=state.status_code)
        headers = {key: _wire_header(value) for key, value in state.icy_headers.items()}
        if request.method == "HEAD":
            return Response(status_code=200, media_type="audio/mpeg", headers=headers)

        async def gen():
            for chunk in state.chunks:
                yield chunk

        return StreamingResponse(
            gen(),
            status_code=200,
            media_type="audio/mpeg",
            headers=headers,
        )

    app.state.icecast = state
    return app


def make_settings(tmp_path: Path, **overrides) -> PlatformSettings:
    base = dict(
        db_path=tmp_path / "platform.db",
        data_dir=tmp_path / "stations",
        backups_dir=tmp_path / "backups",
        frontend_dist=tmp_path / "frontend",
        log_dir=tmp_path / "logs",
        public_base_url="https://radio.example.test",
        public_origins=("https://radio.example.test", "https://reserve.example.test"),
        public_http_base_url="",
        secure_cookies=False,
        internal_token=INTERNAL_TOKEN,
        station_port_start=8201,
        runtime_command="/bin/true",
        station_backend_host="127.0.0.1",
        icecast_base_url="http://icecast.test",
        icecast_stats_url="http://icecast.test/status-json.xsl",
        icecast_admin_user="admin",
        icecast_admin_password="",
        min_free_bytes=0,
        lfdr_api_url="",
        backup_tick_seconds=3600.0,
        backup_scheduler_enabled=False,
        dns_domain="",
        dns_registration_file=tmp_path / "registration.json",
    )
    base.update(overrides)
    return PlatformSettings(**base)


@contextmanager
def platform_env(
    tmp_path: Path,
    *,
    settings: PlatformSettings | None = None,
    bootstrap_owner: bool = True,
    qrng=None,
    **settings_overrides,
):
    settings = settings or make_settings(tmp_path, **settings_overrides)
    clock = FakeClock()
    runner = FakeRunner()
    inspector = FakeServiceInspector()
    platform_secret = load_platform_secret(settings)
    station_app = make_fake_station_app(platform_secret)
    icecast_app = make_fake_icecast_app()
    app = create_platform_app(
        settings,
        clock=clock,
        qrng=qrng,
        station_transport=httpx.ASGITransport(app=station_app),
        icecast_transport=httpx.ASGITransport(app=icecast_app),
        runtime_runner=runner,
        service_inspector=inspector,
    )
    with TestClient(app) as client:
        conn = db.open_db(settings)
        try:
            if bootstrap_owner:
                accounts.create_owner_with_password(
                    conn, clock, OWNER_USERNAME, OWNER_PASSWORD
                )
        finally:
            conn.close()
        env = SimpleNamespace(
            app=app,
            client=client,
            settings=settings,
            clock=clock,
            runner=runner,
            inspector=inspector,
            station_app=station_app,
            station=station_app.state.fake,
            icecast_app=icecast_app,
            icecast=icecast_app.state.icecast,
            owner_username=OWNER_USERNAME,
            owner_password=OWNER_PASSWORD,
            internal_token=settings.internal_token,
            platform_secret=platform_secret,
        )
        if bootstrap_owner:
            env.owner_csrf = login(env, OWNER_USERNAME, OWNER_PASSWORD)
            env.owner_headers = {"X-CSRF-Token": env.owner_csrf}
            me = client.get("/api/auth/me").json()
            env.owner = me.get("user")
        yield env


def login(env, username: str, password: str) -> str:
    response = env.client.post(
        "/api/auth/login", json={"username": username, "password": password}
    )
    assert response.status_code == 200, response.text
    return response.json()["csrf_token"]


def create_admin(
    env,
    username: str,
    password: str,
    *,
    can_create: bool = False,
    station_ids: list[str] | None = None,
    role: str = "admin",
) -> str:
    conn = db.open_db(env.settings)
    try:
        account_id = accounts.create_account(
            conn,
            env.clock,
            username=username,
            password=password,
            role=role,
            can_create=can_create,
        )
        now = env.clock.now().isoformat(timespec="milliseconds").replace("+00:00", "Z")
        for station_id in station_ids or []:
            conn.execute(
                "INSERT OR IGNORE INTO station_admins(account_id, station_id, granted_at) "
                "VALUES(?, ?, ?)",
                (account_id, station_id, now),
            )
        conn.commit()
        return account_id
    finally:
        conn.close()


def create_station(env, headers=None, **body) -> dict:
    headers = env.owner_headers if headers is None else headers
    body = {"name": body.pop("name", "Test Radio"), **body}
    response = env.client.post("/api/admin/stations", headers=headers, json=body)
    assert response.status_code == 201, response.text
    return response.json()


def wait_backup(env, backup_id: str, timeout: float = 10.0) -> dict:
    env.app.state.backup_manager.wait(backup_id, timeout=timeout)
    conn = db.open_db(env.settings)
    try:
        row = conn.execute("SELECT * FROM backups WHERE id = ?", (backup_id,)).fetchone()
        assert row is not None
        return dict(row)
    finally:
        conn.close()


def adjust_settings(env, **overrides):
    from dataclasses import replace

    updated = replace(env.settings, **overrides)
    env.settings = updated
    env.app.state.settings = updated
    env.app.state.backup_manager.settings = updated
    return updated


def db_conn(env):
    conn = db.open_db(env.settings)
    try:
        return {
            "accounts": [dict(r) for r in conn.execute("SELECT * FROM accounts").fetchall()],
            "stations": [dict(r) for r in conn.execute("SELECT * FROM stations").fetchall()],
            "invitations": [dict(r) for r in conn.execute("SELECT * FROM invitations").fetchall()],
            "backups": [dict(r) for r in conn.execute("SELECT * FROM backups").fetchall()],
            "quota": [dict(r) for r in conn.execute("SELECT * FROM quota_ledger").fetchall()],
            "settings": {
                r["key"]: r["value"]
                for r in conn.execute("SELECT * FROM platform_settings").fetchall()
            },
        }
    finally:
        conn.close()


def station_token(env, station_id: str) -> str:
    return derive_station_token(env.platform_secret, station_id)
