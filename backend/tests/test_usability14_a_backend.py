"""VD-RADIO-USABILITY-14 direction A backend contracts.

Covers owner-only technical services, durable maintenance, global platform
recovery operation/status/executor, pending-switch cancellation, product stop
synchronization and migration/allow-list safety.
"""

from __future__ import annotations

from tests.helpers import live_revision

import dataclasses
import importlib.util
import json
import os
import signal
import sqlite3
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from fastapi.testclient import TestClient

from app import db as station_db
from app import media as station_media
from app import randomness
from app.config import Settings as StationSettings
from app.engine_lifecycle import RemoteEngineLifecycle
from app.main import create_app
from app.platform import db as platform_db
from app.platform import operations
from app.platform.config import PlatformSettings
from app.platform.runtime import RuntimeRunner
from app.station import FAILURE_WINDOW_SECONDS, StationController
from app.util import parse_iso, to_iso
from tests.conftest import FakeEngine, FakeIcecast, FakeRunner as StationFakeRunner
from tests.helpers import make_playlist, play_next, upload_and_get, write_mp3
from tests.test_platform_support import (
    OWNER_PASSWORD,
    OWNER_USERNAME,
    FakeClock,
    FakeRunner as PlatformFakeRunner,
    create_admin,
    create_station,
    login,
    make_settings,
    platform_env,
    station_token,
)


def as_user(env, username: str, password: str) -> dict:
    return {"X-CSRF-Token": login(env, username, password)}


def owner_headers(env) -> dict:
    return as_user(env, OWNER_USERNAME, OWNER_PASSWORD)


class RecoveryRunner(PlatformFakeRunner):
    def __init__(self, *, fail: bool = False) -> None:
        super().__init__()
        self.platform_calls: list[tuple[str, str | None]] = []
        self.fail = fail

    def request_platform_restart(self, operation_id: str, *, correlation_id=None):
        self.platform_calls.append((operation_id, correlation_id))
        if self.fail:
            raise RuntimeError("recovery queue boom secret-free")
        return {
            "ok": True,
            "action": "platform_restart",
            "operation_id": operation_id,
            "correlation_id": correlation_id or "corr",
        }


def _station_rows(env) -> dict[str, dict]:
    conn = platform_db.open_db(env.settings)
    try:
        return {
            row["id"]: dict(row)
            for row in conn.execute("SELECT * FROM stations").fetchall()
        }
    finally:
        conn.close()


def _write_operation_status(env, operation_id: str, payload: dict) -> Path:
    directory = env.settings.db_path.parent / "operations"
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{operation_id}.json"
    path.write_text(
        json.dumps({"operation_id": operation_id, **payload}, ensure_ascii=False),
        encoding="utf-8",
    )
    return path


class _LifecycleResponse:
    def __init__(self, status: int, body: bytes | dict) -> None:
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


def _stub_platform_disk(monkeypatch):
    monkeypatch.setattr(
        station_media,
        "_platform_urlopen",
        lambda request, timeout: _LifecycleResponse(
            200, {"ok": True, "available": True, "sufficient": True}
        ),
    )


class _StationProbeRunner:
    def __init__(self, *, active: bool = True) -> None:
        self.active = active
        self.calls: list[list[str]] = []
        self.mutations: list[tuple[str, str]] = []

    def __call__(self, command, capture_output=True, text=True, timeout=None, env=None):
        self.calls.append(list(command))
        action = command[-2]
        unit = command[-1]
        if action in ("start", "stop", "restart"):
            self.mutations.append((action, unit))
            return subprocess.CompletedProcess(
                command, 1, "", "Interactive authentication required."
            )
        if action == "ActiveEnterTimestamp":
            return subprocess.CompletedProcess(
                command, 0, "ActiveEnterTimestamp=Wed 2026-12-15 09:00:00 UTC\n", ""
            )
        if action == "is-active":
            state = "active" if self.active else "inactive"
            code = 0 if self.active else 3
            return subprocess.CompletedProcess(command, code, state + "\n", "")
        return subprocess.CompletedProcess(command, 0, "", "")


class _GatewayLifecycleForwarder:
    def __init__(self, env) -> None:
        self.env = env
        self.calls: list[dict] = []

    def __call__(self, request, timeout):
        payload = json.loads((request.data or b"{}").decode("utf-8"))
        headers = {
            key: value
            for key, value in request.header_items()
            if key.lower() not in ("host", "content-length")
        }
        self.calls.append({"payload": payload, "headers": headers})
        from urllib.parse import urlsplit

        parsed = urlsplit(request.full_url)
        response = self.env.client.post(
            parsed.path, content=request.data, headers=headers
        )
        return _LifecycleResponse(response.status_code, response.content)


def _real_platform_station_runtime(
    env, root: Path, *, sid: str, slug: str, active_runner: bool = True
):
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
        internal_token="station-callback-token",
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
    runner = _StationProbeRunner(active=active_runner)
    forwarder = _GatewayLifecycleForwarder(env)
    remote = RemoteEngineLifecycle(settings, opener=forwarder)
    station_controller = StationController(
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
        station=station_controller,
        engine=engine,
        icecast=icecast,
    )
    return SimpleNamespace(
        app=app,
        settings=settings,
        clock=clock,
        station=station_controller,
        engine=engine,
        icecast=icecast,
        runner=runner,
        forwarder=forwarder,
        headers={
            "X-VD-Platform-Token": token,
            "X-VD-Station-Id": sid,
        },
    )


def _station_setting(runtime, key: str) -> str | None:
    conn = station_db.open_db(runtime.settings)
    try:
        return station_db.get_setting(conn, key)
    finally:
        conn.close()


def _station_queue_snapshot(runtime) -> dict:
    conn = station_db.open_db(runtime.settings)
    try:
        return {
            "desired_state": station_db.get_setting(conn, "desired_state"),
            "selected_playlist_id": station_db.get_setting(conn, "selected_playlist_id"),
            "pending_source": station_db.get_setting(conn, "pending_source"),
            "queue_revision": station_db.get_setting(conn, "queue_revision"),
            "state_revision": station_db.get_setting(conn, "state_revision"),
            "queue_positions": conn.execute(
                "SELECT COUNT(*) FROM queue_positions"
            ).fetchone()[0],
        }
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# 1. Owner-only restart aliases and product start/stop
# ---------------------------------------------------------------------------


def test_restart_aliases_are_owner_only_and_product_aliases_stay_working(tmp_path):
    with platform_env(tmp_path) as env:
        station = create_station(
            env, name="Alias Radio", slug="alias-radio",
            icon="Orbit", color="#B9A5E8"
        )["station"]
        sid, slug = station["id"], station["slug"]
        admin_id = create_admin(
            env, "alias-admin", "alias-pass-1",
            can_create=True, station_ids=[sid]
        )
        admin_headers = as_user(env, "alias-admin", "alias-pass-1")

        # Admin + can_create + station access still cannot restart the engine
        # or services through any alias, and an anonymous caller is rejected.
        env.runner.calls.clear()
        for path in (
            f"/api/admin/stations/{slug}/restart",
            f"/api/admin/stations/{slug}/station/restart",
        ):
            denied = env.client.post(path, headers=admin_headers)
            assert denied.status_code == 403, (path, denied.text)
            anon = env.client.post(path)
            assert anon.status_code in (401, 403), (path, anon.text)
            no_csrf = env.client.post(path, headers={"X-CSRF-Token": "wrong"})
            assert no_csrf.status_code == 403
            assert no_csrf.json()["detail"]["code"] == "csrf_failed"
        # Owner still needs CSRF for the legacy alias.
        owner = owner_headers(env)
        no_csrf = env.client.post(
            f"/api/admin/stations/{slug}/restart",
            headers={"X-CSRF-Token": "wrong"},
        )
        assert no_csrf.status_code == 403
        assert no_csrf.json()["detail"]["code"] == "csrf_failed"
        assert env.runner.calls == []

        # Primary product start/stop without operation correlation keeps the
        # existing gateway worker lifecycle (backward-compatible direct API).
        admin_headers = as_user(env, "alias-admin", "alias-pass-1")
        env.runner.calls.clear()
        started = env.client.post(
            f"/api/admin/stations/{slug}/start", headers=admin_headers
        )
        assert started.status_code == 200, started.text
        assert ("start", sid) in env.runner.calls
        row = _station_rows(env)[sid]
        assert row["desired_state"] == "playing"
        assert row["observed_state"] == "running"

        stopped = env.client.post(
            f"/api/admin/stations/{slug}/stop", headers=admin_headers
        )
        assert stopped.status_code == 200, stopped.text
        assert ("stop", sid) in env.runner.calls
        row = _station_rows(env)[sid]
        assert row["desired_state"] == "stopped"
        assert row["observed_state"] == "stopped"
        # Product stop asked the running station backend to converge its local
        # state/queue and purge deferred deletions.
        assert env.station.finalize_calls >= 1

        # The real frontend path uses the legacy station aliases with
        # operation correlation: the gateway proxies to the station backend
        # playback-operation endpoint instead of running the worker itself.
        env.runner.calls.clear()
        env.station.lifecycle_calls.clear()
        legacy_headers = {
            **admin_headers,
            "Idempotency-Key": "alias-start-key",
            "X-Operation-Id": "op_alias_legacy",
        }
        started_legacy = env.client.post(
            f"/api/admin/stations/{slug}/station/start",
            headers=legacy_headers,
            json={"operation_id": "op_alias_legacy"},
        )
        assert started_legacy.status_code == 200, started_legacy.text
        started_body = started_legacy.json()
        assert started_body["operation_id"] == "op_alias_legacy"
        assert started_body["phase"] == "confirmed"
        assert started_body["application"] == "applied"
        assert started_body["engine_synced"] is True
        assert started_body["active_operation"] is None
        assert started_body["last_operation"]["operation_id"] == "op_alias_legacy"
        assert started_body["state"] == "on_air"
        assert started_body["desired"] == "playing"
        assert env.runner.calls == []
        assert len(env.station.lifecycle_calls) == 1
        call = env.station.lifecycle_calls[0]
        assert call["path"] == "/api/admin/station/start"
        assert json.loads(call["body"]) == {"operation_id": "op_alias_legacy"}
        assert call["headers"]["idempotency-key"] == "alias-start-key"
        assert call["headers"]["x-operation-id"] == "op_alias_legacy"
        call_headers = {k.lower(): v for k, v in call["headers"].items()}
        assert call_headers["idempotency-key"] == "alias-start-key"
        assert call_headers["x-operation-id"] == "op_alias_legacy"

        stopped_legacy = env.client.post(
            f"/api/admin/stations/{slug}/station/stop",
            headers=legacy_headers,
            json={"operation_id": "op_alias_legacy_stop"},
        )
        assert stopped_legacy.status_code == 200, stopped_legacy.text
        stopped_body = stopped_legacy.json()
        assert stopped_body["operation_id"] == "op_alias_legacy_stop"
        assert stopped_body["phase"] == "confirmed"
        assert stopped_body["state"] == "off"
        assert stopped_body["desired"] == "stopped"
        assert env.runner.calls == []
        assert env.station.lifecycle_calls[-1]["path"] == "/api/admin/station/stop"
        assert json.loads(env.station.lifecycle_calls[-1]["body"]) == {
            "operation_id": "op_alias_legacy_stop"
        }
        # Fake station backend does not drive the platform worker by itself;
        # the real station backend calls the gateway internal engine endpoint.
        row = _station_rows(env)[sid]
        assert row["desired_state"] == "stopped"

        # Owner restart alias is an owner-only technical restart preserving the
        # stopped desired intent (does not switch the broadcast on).
        owner = owner_headers(env)
        env.runner.calls.clear()
        restarted = env.client.post(
            f"/api/admin/stations/{slug}/restart", headers=owner
        )
        assert restarted.status_code == 200, restarted.text
        assert ("restart_backend", sid) in env.runner.calls
        assert not any(call[0] in ("start", "restart") for call in env.runner.calls)
        row = _station_rows(env)[sid]
        assert row["desired_state"] == "stopped"
        assert row["observed_state"] == "stopped"
        assert restarted.json()["operation_id"].startswith("op_")

        # Legacy station/restart alias has the same owner-only contract.
        env.runner.calls.clear()
        env.client.post(
            f"/api/admin/stations/{slug}/start", headers=owner
        )
        restarted2 = env.client.post(
            f"/api/admin/stations/{slug}/station/restart", headers=owner
        )
        assert restarted2.status_code == 200, restarted2.text
        assert ("restart", sid) in env.runner.calls
        assert _station_rows(env)[sid]["desired_state"] == "playing"


def test_gateway_legacy_station_lifecycle_proxies_real_station_operations(
    tmp_path, monkeypatch
):
    _stub_platform_disk(monkeypatch)
    randomness.reset_state()
    with platform_env(tmp_path) as env:
        station = create_station(
            env,
            name="Real Operation",
            slug="real-operation",
            icon="Orbit",
            color="#B9A5E8",
        )["station"]
        sid, slug = station["id"], station["slug"]
        create_admin(env, "real-op-admin", "real-op-pass-1", station_ids=[sid])
        admin_headers = as_user(env, "real-op-admin", "real-op-pass-1")
        runtime = _real_platform_station_runtime(
            env, tmp_path / "station-runtime", sid=sid, slug=slug
        )
        env.app.state.station_transport = httpx.ASGITransport(app=runtime.app)
        with TestClient(runtime.app) as station_client:
            station_client.headers.update(runtime.headers)
            track = upload_and_get(
                station_client,
                write_mp3(
                    runtime.settings.music_dir.parent / "real-op.mp3",
                    title="Real Op Track",
                ),
            )
            make_playlist(station_client, "Real Op Playlist", [track["id"]])
        env.runner.calls.clear()
        started = env.client.post(
            f"/api/admin/stations/{slug}/station/start",
            headers={**admin_headers, "Idempotency-Key": "real-op-start-key"},
            json={"operation_id": "op_real_start"},
        )
        assert started.status_code == 200, started.text
        body = started.json()
        assert body["operation_id"] == "op_real_start"
        assert body["phase"] in ("preparing_queue", "recovering", "confirmed")
        assert body["application"] in ("applied", "pending")
        assert body["engine_sync"]["application"] == body["application"]
        assert body["engine_synced"] == body["engine_sync"]["acknowledged"]
        assert isinstance(body["state_revision"], int)
        assert isinstance(body["applied_revision"], int)
        assert body["server_time"]
        assert "active_operation" in body
        assert body["last_operation"]["operation_id"] == "op_real_start"
        assert ("start_engine", sid) in env.runner.calls
        assert not any(
            call[0] in ("start", "stop") for call in env.runner.calls
        )
        platform_row = _station_rows(env)[sid]
        assert platform_row["desired_state"] == "playing"
        assert platform_row["observed_state"] == "running"
        conn = station_db.open_db(runtime.settings)
        try:
            rows = conn.execute("SELECT * FROM playback_operations").fetchall()
            assert len(rows) == 1
            assert rows[0]["operation_id"] == "op_real_start"
            assert rows[0]["kind"] == "start"
            status = runtime.station.status(conn, runtime.clock.now())
            assert status["operation_id"] == "op_real_start"
            assert status["last_operation"]["operation_id"] == "op_real_start"
        finally:
            conn.close()

        state = env.client.get(
            f"/api/admin/stations/{slug}/station/state", headers=admin_headers
        )
        assert state.status_code == 200, state.text
        state_body = state.json()
        assert state_body["operation_id"] == "op_real_start"
        assert state_body["phase"] in ("preparing_queue", "recovering", "confirmed")
        assert state_body["last_operation"]["operation_id"] == "op_real_start"
        assert state_body["last_operation"]["phase"] == state_body["phase"]

        env.runner.calls.clear()
        stopped = env.client.post(
            f"/api/admin/stations/{slug}/station/stop",
            headers={**admin_headers, "Idempotency-Key": "real-op-stop-key"},
            json={"operation_id": "op_real_stop"},
        )
        assert stopped.status_code == 200, stopped.text
        stop_body = stopped.json()
        assert stop_body["operation_id"] == "op_real_stop"
        assert stop_body["phase"] == "confirmed"
        assert stop_body["state"] == "off"
        assert stop_body["desired"] == "stopped"
        assert stop_body["application"] == "applied"
        assert stop_body["engine_sync"] == {
            "acknowledged": True,
            "application": "applied",
        }
        assert stop_body["engine_synced"] is True
        assert isinstance(stop_body["state_revision"], int)
        assert isinstance(stop_body["applied_revision"], int)
        assert stop_body["server_time"]
        assert stop_body["active_operation"] is None
        assert stop_body["last_operation"]["operation_id"] == "op_real_stop"
        assert stop_body["last_operation"]["phase"] == "confirmed"
        assert stop_body["last_operation"]["outcome"] == "stopped"
        assert ("stop_engine", sid) in env.runner.calls
        assert not any(
            call[0] in ("start", "stop") for call in env.runner.calls
        )
        platform_row = _station_rows(env)[sid]
        assert platform_row["desired_state"] == "stopped"
        assert platform_row["observed_state"] == "stopped"
        conn = station_db.open_db(runtime.settings)
        try:
            rows = conn.execute(
                "SELECT * FROM playback_operations ORDER BY rowid"
            ).fetchall()
            assert [row["operation_id"] for row in rows] == [
                "op_real_start",
                "op_real_stop",
            ]
            assert rows[-1]["phase"] == "confirmed"
        finally:
            conn.close()
    randomness.reset_state()


def test_operation_aware_start_restarts_only_playing_target_for_bitrate(
    tmp_path, monkeypatch
):
    _stub_platform_disk(monkeypatch)
    randomness.reset_state()
    with platform_env(tmp_path) as env:
        first = create_station(
            env,
            name="Bitrate Target",
            slug="bitrate-target",
            icon="Orbit",
            color="#B9A5E8",
        )["station"]
        second = create_station(
            env,
            name="Bitrate Other",
            slug="bitrate-other",
            icon="Star",
            color="#93D18D",
        )["station"]
        sid, slug = first["id"], first["slug"]
        sid2 = second["id"]
        create_admin(
            env, "bitrate-admin", "bitrate-pass-1", station_ids=[sid]
        )
        admin_headers = as_user(env, "bitrate-admin", "bitrate-pass-1")
        second_before = _station_rows(env)[sid2]
        runtime = _real_platform_station_runtime(
            env, tmp_path / "bitrate-runtime", sid=sid, slug=slug
        )
        runtime.settings.engine_socket.write_text("", encoding="utf-8")
        env.app.state.station_transport = httpx.ASGITransport(app=runtime.app)
        with TestClient(runtime.app) as station_client:
            station_client.headers.update(runtime.headers)
            track = upload_and_get(
                station_client,
                write_mp3(
                    runtime.settings.music_dir.parent / "bitrate-track.mp3",
                    title="Bitrate Track",
                ),
            )
            make_playlist(station_client, "Bitrate Playlist", [track["id"]])

            env.runner.calls.clear()
            started = env.client.post(
                f"/api/admin/stations/{slug}/station/start",
                headers={**admin_headers, "Idempotency-Key": "bitrate-start-key"},
                json={"operation_id": "op_bitrate_start"},
            )
            assert started.status_code == 200, started.text
            assert started.json()["operation_id"] == "op_bitrate_start"
            assert env.runner.calls == [("start_engine", sid)]
            assert _station_rows(env)[sid]["desired_state"] == "playing"
            assert _station_rows(env)[sid]["observed_state"] == "running"
            assert not _station_setting(
                runtime, "_platform_bitrate_restart_required"
            )

            # Changing the bitrate while the station is playing pushes the new
            # effective settings; the station backend records that the engine
            # still needs a restart.
            config = env.client.get(
                f"/api/admin/stations/{slug}/config", headers=admin_headers
            )
            assert config.status_code == 200, config.text
            updated = env.client.put(
                f"/api/admin/stations/{slug}/config",
                headers=admin_headers,
                json={"revision": config.json()["revision"], "bitrate": 256},
            )
            assert updated.status_code == 200, updated.text
            apply_body = updated.json()["runtime_apply"]
            assert apply_body["applied"] is True
            assert apply_body["restart_required"] is True
            assert (
                _station_setting(runtime, "_platform_bitrate_restart_required")
                == "1"
            )
            assert env.runner.calls == [("start_engine", sid)]

            # Operation-aware start of the already-playing station must apply
            # the pending bitrate restart to only this station and keep the
            # correlated operation response.
            env.runner.calls.clear()
            restarted = env.client.post(
                f"/api/admin/stations/{slug}/station/start",
                headers={**admin_headers, "Idempotency-Key": "bitrate-restart-key"},
                json={"operation_id": "op_bitrate_restart"},
            )
            assert restarted.status_code == 200, restarted.text
            restart_body = restarted.json()
            assert restart_body["operation_id"] == "op_bitrate_restart"
            assert restart_body["phase"] in (
                "preparing_queue",
                "recovering",
                "confirmed",
            )
            assert "active_operation" in restart_body
            assert (
                restart_body["last_operation"]["operation_id"]
                == "op_bitrate_restart"
            )
            assert restart_body["last_operation"]["phase"] == restart_body["phase"]
            assert restart_body["desired"] == "playing"
            assert isinstance(restart_body["state_revision"], int)
            assert env.runner.calls == [("restart_engine", sid)]
            assert not _station_setting(
                runtime, "_platform_bitrate_restart_required"
            )
            platform_row = _station_rows(env)[sid]
            assert platform_row["desired_state"] == "playing"
            assert platform_row["observed_state"] == "running"
            assert platform_row["last_lifecycle_error"] is None
            assert _station_rows(env)[sid2] == second_before
            conn = station_db.open_db(runtime.settings)
            try:
                rows = conn.execute(
                    "SELECT * FROM playback_operations ORDER BY rowid"
                ).fetchall()
                assert [row["operation_id"] for row in rows] == [
                    "op_bitrate_start",
                    "op_bitrate_restart",
                ]
                assert rows[-1]["kind"] == "start"
                assert rows[-1]["phase"] in (
                    "preparing_queue",
                    "recovering",
                    "confirmed",
                )
            finally:
                conn.close()

            # An already-playing station without a pending bitrate change does
            # a normal start without an extra engine restart (primary alias).
            env.runner.calls.clear()
            plain = env.client.post(
                f"/api/admin/stations/{slug}/start",
                headers=admin_headers,
                json={"operation_id": "op_bitrate_playing_plain"},
            )
            assert plain.status_code == 200, plain.text
            plain_body = plain.json()
            assert plain_body["operation_id"] == "op_bitrate_playing_plain"
            assert plain_body["phase"] != "failed"
            assert env.runner.calls == [("start_engine", sid)]

            stopped = env.client.post(
                f"/api/admin/stations/{slug}/station/stop",
                headers={**admin_headers, "Idempotency-Key": "bitrate-stop-key"},
                json={"operation_id": "op_bitrate_stop"},
            )
            assert stopped.status_code == 200, stopped.text
            assert stopped.json()["operation_id"] == "op_bitrate_stop"
            assert stopped.json()["phase"] == "confirmed"
            assert _station_rows(env)[sid]["desired_state"] == "stopped"
            assert env.runner.calls[-1] == ("stop_engine", sid)

            # A stopped station with a lingering pending flag still performs an
            # ordinary start (never a restart) and clears the flag.
            conn = station_db.open_db(runtime.settings)
            try:
                station_db.set_setting(
                    conn, "_platform_bitrate_restart_required", "1"
                )
                conn.commit()
            finally:
                conn.close()
            env.runner.calls.clear()
            stopped_start = env.client.post(
                f"/api/admin/stations/{slug}/station/start",
                headers={
                    **admin_headers,
                    "Idempotency-Key": "bitrate-stopped-start-key",
                },
                json={"operation_id": "op_bitrate_stopped_start"},
            )
            assert stopped_start.status_code == 200, stopped_start.text
            stopped_body = stopped_start.json()
            assert stopped_body["operation_id"] == "op_bitrate_stopped_start"
            assert stopped_body["phase"] != "failed"
            assert stopped_body["desired"] == "playing"
            assert env.runner.calls == [("start_engine", sid)]
            assert not _station_setting(
                runtime, "_platform_bitrate_restart_required"
            )
            assert _station_rows(env)[sid]["desired_state"] == "playing"
            assert _station_rows(env)[sid]["observed_state"] == "running"
            assert _station_rows(env)[sid2] == second_before
    randomness.reset_state()


def test_operation_aware_bitrate_restart_failure_keeps_flag_for_retry(
    tmp_path, monkeypatch
):
    _stub_platform_disk(monkeypatch)
    randomness.reset_state()
    with platform_env(tmp_path) as env:
        station = create_station(
            env,
            name="Bitrate Retry",
            slug="bitrate-retry",
            icon="Orbit",
            color="#B9A5E8",
        )["station"]
        sid, slug = station["id"], station["slug"]
        create_admin(
            env, "bitrate-retry-admin", "bitrate-retry-pass-1", station_ids=[sid]
        )
        admin_headers = as_user(
            env, "bitrate-retry-admin", "bitrate-retry-pass-1"
        )
        runtime = _real_platform_station_runtime(
            env, tmp_path / "bitrate-retry-runtime", sid=sid, slug=slug
        )
        runtime.settings.engine_socket.write_text("", encoding="utf-8")
        env.app.state.station_transport = httpx.ASGITransport(app=runtime.app)
        with TestClient(runtime.app) as station_client:
            station_client.headers.update(runtime.headers)
            track = upload_and_get(
                station_client,
                write_mp3(
                    runtime.settings.music_dir.parent / "bitrate-retry.mp3",
                    title="Bitrate Retry Track",
                ),
            )
            make_playlist(station_client, "Bitrate Retry Playlist", [track["id"]])

            env.runner.calls.clear()
            started = env.client.post(
                f"/api/admin/stations/{slug}/station/start",
                headers={
                    **admin_headers,
                    "Idempotency-Key": "bitrate-retry-start-key",
                },
                json={"operation_id": "op_retry_bitrate_start"},
            )
            assert started.status_code == 200, started.text
            assert _station_rows(env)[sid]["desired_state"] == "playing"
            conn = station_db.open_db(runtime.settings)
            try:
                station_db.set_setting(
                    conn, "_platform_bitrate_restart_required", "1"
                )
                conn.commit()
            finally:
                conn.close()

            env.runner.calls.clear()
            env.runner.fail_actions.add("restart_engine")
            try:
                failed = env.client.post(
                    f"/api/admin/stations/{slug}/station/start",
                    headers={
                        **admin_headers,
                        "Idempotency-Key": "bitrate-restart-fail-key",
                    },
                    json={"operation_id": "op_bitrate_restart_failed"},
                )
            finally:
                env.runner.fail_actions.discard("restart_engine")
            assert failed.status_code == 502, failed.text
            assert failed.json()["detail"]["code"] == "engine_restart_failed"
            assert env.runner.calls == [("restart_engine", sid)]
            assert (
                _station_setting(runtime, "_platform_bitrate_restart_required")
                == "1"
            )
            assert _station_setting(runtime, "desired_state") == "playing"
            assert (
                _station_setting(runtime, "engine_last_error")
                == "Не удалось перезапустить движок. Проверьте службу и журнал."
            )
            failed_row = _station_rows(env)[sid]
            assert failed_row["desired_state"] == "playing"
            conn = station_db.open_db(runtime.settings)
            try:
                row = conn.execute(
                    "SELECT * FROM playback_operations WHERE operation_id = ?",
                    ("op_bitrate_restart_failed",),
                ).fetchone()
                assert row["phase"] == "failed"
                assert row["error_code"] == "engine_restart_failed"
                assert row["error_message"]
            finally:
                conn.close()

            # The preserved pending flag drives the retry restart; a success
            # clears it and confirms the platform desired/observed state.
            env.runner.calls.clear()
            retried = env.client.post(
                f"/api/admin/stations/{slug}/station/start",
                headers={
                    **admin_headers,
                    "Idempotency-Key": "bitrate-restart-retry-key",
                },
                json={"operation_id": "op_bitrate_restart_retry"},
            )
            assert retried.status_code == 200, retried.text
            retry_body = retried.json()
            assert retry_body["operation_id"] == "op_bitrate_restart_retry"
            assert retry_body["phase"] in (
                "preparing_queue",
                "recovering",
                "confirmed",
            )
            assert env.runner.calls == [("restart_engine", sid)]
            assert not _station_setting(
                runtime, "_platform_bitrate_restart_required"
            )
            platform_row = _station_rows(env)[sid]
            assert platform_row["desired_state"] == "playing"
            assert platform_row["observed_state"] == "running"
            assert platform_row["last_lifecycle_error"] is None
            conn = station_db.open_db(runtime.settings)
            try:
                rows = conn.execute(
                    "SELECT * FROM playback_operations ORDER BY rowid"
                ).fetchall()
                assert [row["operation_id"] for row in rows] == [
                    "op_retry_bitrate_start",
                    "op_bitrate_restart_failed",
                    "op_bitrate_restart_retry",
                ]
                assert rows[1]["phase"] == "failed"
                assert rows[2]["phase"] in (
                    "preparing_queue",
                    "recovering",
                    "confirmed",
                )
            finally:
                conn.close()
    randomness.reset_state()


def test_bitrate_restart_success_clears_failure_limit_after_three_failures(
    tmp_path, monkeypatch
):
    _stub_platform_disk(monkeypatch)
    randomness.reset_state()
    with platform_env(tmp_path) as env:
        station = create_station(
            env,
            name="Bitrate Limit",
            slug="bitrate-limit",
            icon="Orbit",
            color="#B9A5E8",
        )["station"]
        other = create_station(
            env,
            name="Bitrate Limit Other",
            slug="bitrate-limit-other",
            icon="Star",
            color="#93D18D",
        )["station"]
        sid, slug = station["id"], station["slug"]
        other_before = _station_rows(env)[other["id"]]
        create_admin(
            env, "bitrate-limit-admin", "bitrate-limit-pass-1", station_ids=[sid]
        )
        admin_headers = as_user(
            env, "bitrate-limit-admin", "bitrate-limit-pass-1"
        )
        runtime = _real_platform_station_runtime(
            env, tmp_path / "bitrate-limit-runtime", sid=sid, slug=slug
        )
        runtime.settings.engine_socket.write_text("", encoding="utf-8")
        env.app.state.station_transport = httpx.ASGITransport(app=runtime.app)
        with TestClient(runtime.app) as station_client:
            station_client.headers.update(runtime.headers)
            track = upload_and_get(
                station_client,
                write_mp3(
                    runtime.settings.music_dir.parent / "bitrate-limit.mp3",
                    title="Bitrate Limit Track",
                ),
            )
            make_playlist(station_client, "Bitrate Limit Playlist", [track["id"]])

            started = env.client.post(
                f"/api/admin/stations/{slug}/station/start",
                headers={
                    **admin_headers,
                    "Idempotency-Key": "bitrate-limit-start-key",
                },
                json={"operation_id": "op_bitrate_limit_start"},
            )
            assert started.status_code == 200, started.text
            conn = station_db.open_db(runtime.settings)
            try:
                station_db.set_setting(
                    conn, "_platform_bitrate_restart_required", "1"
                )
                conn.commit()
            finally:
                conn.close()

            # Three consecutive lifecycle failures inside one failure window
            # keep the pending bitrate flag and the playing intent while each
            # operation is marked failed.
            env.runner.calls.clear()
            env.runner.fail_actions.add("restart_engine")
            try:
                for attempt in range(1, 4):
                    failed = env.client.post(
                        f"/api/admin/stations/{slug}/station/start",
                        headers={
                            **admin_headers,
                            "Idempotency-Key": f"bitrate-limit-fail-{attempt}",
                        },
                        json={"operation_id": f"op_bitrate_limit_fail_{attempt}"},
                    )
                    assert failed.status_code == 502, failed.text
                    assert (
                        failed.json()["detail"]["code"]
                        == "engine_restart_failed"
                    )
                    failures = json.loads(
                        _station_setting(runtime, "_engine_failures") or "[]"
                    )
                    assert len(failures) == attempt
                    now = runtime.clock.now()
                    assert all(
                        0
                        <= (now - parse_iso(value)).total_seconds()
                        <= FAILURE_WINDOW_SECONDS
                        for value in failures
                    )
                    assert (
                        _station_setting(
                            runtime, "_platform_bitrate_restart_required"
                        )
                        == "1"
                    )
                    assert (
                        _station_setting(runtime, "desired_state") == "playing"
                    )
                    assert _station_setting(
                        runtime, "engine_last_error"
                    ) == "Не удалось перезапустить движок. Проверьте службу и журнал."
                    conn = station_db.open_db(runtime.settings)
                    try:
                        row = conn.execute(
                            "SELECT * FROM playback_operations WHERE operation_id = ?",
                            (f"op_bitrate_limit_fail_{attempt}",),
                        ).fetchone()
                        assert row["phase"] == "failed"
                        assert row["error_code"] == "engine_restart_failed"
                    finally:
                        conn.close()
            finally:
                env.runner.fail_actions.discard("restart_engine")
            assert env.runner.calls == [("restart_engine", sid)] * 3

            # The successful retry clears the recorded failures so a full
            # failure-limit window cannot turn the confirmed restart into a
            # false engine_unavailable/error state.
            retried = env.client.post(
                f"/api/admin/stations/{slug}/station/start",
                headers={
                    **admin_headers,
                    "Idempotency-Key": "bitrate-limit-retry-key",
                },
                json={"operation_id": "op_bitrate_limit_retry"},
            )
            assert retried.status_code == 200, retried.text
            retry_body = retried.json()
            assert retry_body["operation_id"] == "op_bitrate_limit_retry"
            assert retry_body["phase"] in (
                "preparing_queue",
                "recovering",
                "confirmed",
            )
            assert retry_body["phase"] != "failed"
            assert retry_body["desired"] == "playing"
            assert not retry_body.get("error")
            assert not retry_body.get("last_error")
            assert not _station_setting(runtime, "_engine_failures")
            assert not _station_setting(
                runtime, "_platform_bitrate_restart_required"
            )
            assert _station_setting(runtime, "engine_last_error") in (None, "")
            assert not _station_setting(runtime, "_engine_last_error_id")
            assert not _station_setting(
                runtime, "_engine_last_error_correlation_id"
            )
            assert env.runner.calls == [("restart_engine", sid)] * 4
            platform_row = _station_rows(env)[sid]
            assert platform_row["desired_state"] == "playing"
            assert platform_row["observed_state"] == "running"
            assert platform_row["last_lifecycle_error"] is None
            assert _station_rows(env)[other["id"]] == other_before
            conn = station_db.open_db(runtime.settings)
            try:
                rows = conn.execute(
                    "SELECT * FROM playback_operations WHERE operation_id LIKE "
                    "'op_bitrate_limit_%' ORDER BY rowid"
                ).fetchall()
                assert [row["operation_id"] for row in rows] == [
                    "op_bitrate_limit_start",
                    "op_bitrate_limit_fail_1",
                    "op_bitrate_limit_fail_2",
                    "op_bitrate_limit_fail_3",
                    "op_bitrate_limit_retry",
                ]
                assert [row["phase"] for row in rows[1:4]] == [
                    "failed",
                    "failed",
                    "failed",
                ]
                allowed_success = (
                    "preparing_queue",
                    "recovering",
                    "confirmed",
                )
                assert rows[0]["phase"] in allowed_success
                assert rows[4]["phase"] in allowed_success
                status = runtime.station.status(conn, runtime.clock.now())
                assert status["desired"] == "playing"
                assert status["state"] != "error"
                assert status["reason"] not in (
                    "engine_unavailable",
                    "engine_sync_failed",
                    "playback_stalled",
                )
                assert not status.get("last_error")
            finally:
                conn.close()

            for path in ("station/state", "station/status"):
                response = env.client.get(
                    f"/api/admin/stations/{slug}/{path}",
                    headers=admin_headers,
                )
                assert response.status_code == 200, response.text
                payload = response.json()
                assert payload.get("state") != "error"
                assert payload.get("status") != "error"
                assert payload.get("reason") not in (
                    "engine_unavailable",
                    "engine_sync_failed",
                    "playback_stalled",
                )
                assert not payload.get("last_error")
                assert not payload.get("error")
                serialized = json.dumps(payload, ensure_ascii=False)
                assert "engine_unavailable" not in serialized
                assert "engine_sync_failed" not in serialized
    randomness.reset_state()


def test_operation_aware_start_transient_preapply_failure_retries_real_settings(
    tmp_path, monkeypatch
):
    _stub_platform_disk(monkeypatch)
    randomness.reset_state()
    with platform_env(tmp_path) as env:
        station = create_station(
            env,
            name="Flaky Preapply",
            slug="flaky-preapply",
            icon="Orbit",
            color="#B9A5E8",
        )["station"]
        sid, slug = station["id"], station["slug"]
        create_admin(
            env, "flaky-admin", "flaky-pass-1", station_ids=[sid]
        )
        admin_headers = as_user(env, "flaky-admin", "flaky-pass-1")
        conn = platform_db.open_db(env.settings)
        try:
            with platform_db.transaction(conn):
                conn.execute(
                    "UPDATE stations SET bitrate_override = 256 WHERE id = ?",
                    (sid,),
                )
        finally:
            conn.close()
        runtime = _real_platform_station_runtime(
            env, tmp_path / "flaky-runtime", sid=sid, slug=slug
        )
        runtime.settings.engine_socket.write_text("", encoding="utf-8")

        class _FlakyEffectiveTransport(httpx.AsyncBaseTransport):
            def __init__(self, app, failures: int) -> None:
                self.inner = httpx.ASGITransport(app=app)
                self.remaining = failures
                self.effective_requests = 0

            async def handle_async_request(self, request):
                if request.url.path.endswith("/effective-settings"):
                    self.effective_requests += 1
                    if self.remaining > 0:
                        self.remaining -= 1
                        return httpx.Response(
                            503,
                            json={
                                "detail": {
                                    "code": "unavailable",
                                    "message": "busy",
                                }
                            },
                            request=request,
                        )
                return await self.inner.handle_async_request(request)

        transport = _FlakyEffectiveTransport(runtime.app, failures=2)
        env.app.state.station_transport = transport
        with TestClient(runtime.app) as station_client:
            station_client.headers.update(runtime.headers)
            track = upload_and_get(
                station_client,
                write_mp3(
                    runtime.settings.music_dir.parent / "flaky-track.mp3",
                    title="Flaky Track",
                ),
            )
            make_playlist(station_client, "Flaky Playlist", [track["id"]])
            env.runner.calls.clear()
            started = env.client.post(
                f"/api/admin/stations/{slug}/station/start",
                headers={**admin_headers, "Idempotency-Key": "flaky-start-key"},
                json={"operation_id": "op_flaky_start"},
            )
            assert started.status_code == 200, started.text
            body = started.json()
            assert body["operation_id"] == "op_flaky_start"
            assert body["phase"] != "failed"
            assert body["desired"] == "playing"
            assert "active_operation" in body
            assert body["last_operation"]["operation_id"] == "op_flaky_start"
            assert isinstance(body["state_revision"], int)
            assert env.runner.calls == [("start_engine", sid)]
            # Pre-apply failed, then the post-start bounded retry failed once
            # and applied the real station settings on the next attempt.
            assert transport.effective_requests == 3
            assert transport.remaining == 0
            assert _station_setting(runtime, "bitrate") == "256"
            encoder = runtime.settings.encoder_file.read_text(encoding="utf-8")
            assert "encoder_bitrate = 256" in encoder
            # The encoder started before settings were applied, so the setting
            # remains honestly marked for the next restart rather than hidden.
            assert (
                _station_setting(runtime, "_platform_bitrate_restart_required")
                == "1"
            )
            conn = station_db.open_db(runtime.settings)
            try:
                row = conn.execute(
                    "SELECT * FROM playback_operations WHERE operation_id = ?",
                    ("op_flaky_start",),
                ).fetchone()
                assert row["kind"] == "start"
                assert row["phase"] != "failed"
            finally:
                conn.close()
            # The next operation-aware start applies that pending restart to
            # this station only and clears the flag after success.
            env.runner.calls.clear()
            followup = env.client.post(
                f"/api/admin/stations/{slug}/station/start",
                headers={**admin_headers, "Idempotency-Key": "flaky-retry-key"},
                json={"operation_id": "op_flaky_followup"},
            )
            assert followup.status_code == 200, followup.text
            followup_body = followup.json()
            assert followup_body["operation_id"] == "op_flaky_followup"
            assert followup_body["phase"] in (
                "preparing_queue",
                "recovering",
                "confirmed",
            )
            assert env.runner.calls == [("restart_engine", sid)]
            assert not _station_setting(
                runtime, "_platform_bitrate_restart_required"
            )
            assert _station_rows(env)[sid]["desired_state"] == "playing"
            assert _station_rows(env)[sid]["observed_state"] == "running"
    randomness.reset_state()


def test_platform_gateway_blocks_admin_restart_through_proxy_paths(tmp_path):
    with platform_env(tmp_path) as env:
        station = create_station(
            env, name="Proxy Restart", slug="proxy-restart",
            icon="Orbit", color="#B9A5E8"
        )["station"]
        sid, slug = station["id"], station["slug"]
        create_admin(env, "proxy-admin", "proxy-pass-1", station_ids=[sid])
        admin_headers = as_user(env, "proxy-admin", "proxy-pass-1")
        env.runner.calls.clear()
        env.station.calls.clear()
        # Catch-all is only a fallback; even a non-canonical spelling must not
        # proxy an engine restart to the station backend.
        for path in (
            f"/api/admin/stations/{slug}/station/restart/",
            f"/api/admin/stations/{slug}/station/restart",
            f"/api/admin/stations/{slug}/restart",
        ):
            response = env.client.post(path, headers=admin_headers, follow_redirects=True)
            assert response.status_code in (403, 404, 405), (path, response.status_code, response.text)
        assert env.station.calls == []
        assert env.runner.calls == []


# ---------------------------------------------------------------------------
# 2. Owner-only station technical services and durable maintenance
# ---------------------------------------------------------------------------


def test_owner_station_services_maintenance_start_stop_restart_semantics(tmp_path):
    with platform_env(tmp_path) as env:
        station = create_station(
            env, name="Services Radio", slug="services-radio",
            icon="Orbit", color="#B9A5E8"
        )["station"]
        sid, slug = station["id"], station["slug"]
        create_admin(
            env, "svc-admin", "svc-pass-1", can_create=True, station_ids=[sid]
        )
        owner = env.owner_headers

        # Product start makes the station intent playing.
        assert env.client.post(
            f"/api/admin/stations/{slug}/start", headers=owner
        ).status_code == 200
        assert _station_rows(env)[sid]["desired_state"] == "playing"

        # Admin/anon cannot use the owner technical service API.
        admin_headers = as_user(env, "svc-admin", "svc-pass-1")
        for action in ("start", "stop", "restart"):
            path = f"/api/platform/stations/{sid}/services/{action}"
            denied = env.client.post(path, headers=admin_headers)
            assert denied.status_code == 403, (action, denied.text)
            anon = env.client.post(path)
            assert anon.status_code in (401, 403)
            no_csrf = env.client.post(path, headers={"X-CSRF-Token": "wrong"})
            assert no_csrf.status_code == 403

        owner = owner_headers(env)
        # Technical stop: durable maintenance, engine+backend stopped,
        # desired_state intent preserved, no false on_air anywhere.
        env.runner.calls.clear()
        stopped = env.client.post(
            f"/api/platform/stations/{sid}/services/stop", headers=owner
        )
        assert stopped.status_code == 200, stopped.text
        body = stopped.json()
        assert body["ok"] is True
        assert body["operation_id"].startswith("op_")
        assert body["correlation_id"]
        assert body["action"] == "stop"
        assert body["station_id"] == sid
        assert body["maintenance"] is True
        assert body["maintenance_state"] == "maintenance"
        assert body["runtime"]["desired_state"] == "playing"
        assert body["runtime"]["observed_state"] == "stopped"
        assert body["station"]["maintenance"] is True
        assert body["station"]["maintenance_state"] == "maintenance"
        assert "backend" in body["services"] and "engine" in body["services"]
        assert ("stop_engine", sid) in env.runner.calls
        assert ("stop_backend", sid) in env.runner.calls
        row = _station_rows(env)[sid]
        assert row["maintenance"] == 1
        assert row["maintenance_since"]
        assert row["desired_state"] == "playing"
        assert row["observed_state"] == "stopped"

        # Admin station list/public payload expose maintenance and status off.
        admin_headers = as_user(env, "svc-admin", "svc-pass-1")
        listing = env.client.get("/api/admin/stations", headers=admin_headers).json()
        item = next(s for s in listing["stations"] if s["id"] == sid)
        assert item["maintenance"] is True
        assert item["maintenance_state"] == "maintenance"
        assert item["status"] == "off"
        assert item["reason"] == "maintenance"
        public = env.client.get(f"/api/public/stations/{slug}").json()
        assert public["maintenance"] is True
        assert public["maintenance_state"] == "maintenance"
        assert public["status"] == "off"
        assert public["desired"] == "playing"
        now = env.client.get(f"/api/public/stations/{slug}/now-playing").json()
        assert now["station"]["maintenance"] is True
        assert now["station"]["maintenance_state"] == "maintenance"
        assert now["station"]["status"] == "off"
        # Admin station state/status proxy also exposes maintenance and never
        # presents a false on-air status.
        state_proxy = env.client.get(
            f"/api/admin/stations/{slug}/station/state", headers=admin_headers
        ).json()
        assert state_proxy["maintenance"] is True
        assert state_proxy["status"] == "off"
        assert state_proxy["reason"] == "maintenance"
        owner = owner_headers(env)
        services = env.client.get("/api/platform/services").json()
        svc_entry = next(s for s in services["stations"] if s["id"] == sid)
        assert svc_entry["maintenance"] is True
        assert sid in services["maintenance"]["station_ids"]

        # Product start is rejected with a clear 409 during maintenance, for
        # both the assigned admin and the owner.
        for username, password in (
            ("svc-admin", "svc-pass-1"),
            (OWNER_USERNAME, OWNER_PASSWORD),
        ):
            headers = as_user(env, username, password)
            rejected = env.client.post(
                f"/api/admin/stations/{slug}/start", headers=headers
            )
            assert rejected.status_code == 409, rejected.text
            assert rejected.json()["detail"]["code"] == "maintenance_active"
            assert rejected.json()["detail"]["maintenance_state"] == "maintenance"
        admin_headers = as_user(env, "svc-admin", "svc-pass-1")
        owner = owner_headers(env)

        # Internal engine start/restart via the per-station token is blocked by
        # maintenance; the per-station token is not an owner credential.
        internal_headers = {
            "X-VD-Platform-Token": station_token(env, sid),
            "X-VD-Station-Id": sid,
        }
        for action in ("start_engine", "restart_engine"):
            blocked = env.client.post(
                "/internal/platform/engine/lifecycle",
                headers=internal_headers,
                json={"station_id": sid, "action": action},
            )
            assert blocked.status_code == 409, (action, blocked.text)
            assert blocked.json()["detail"]["code"] == "maintenance_active"

        # Product stop remains available during maintenance and updates intent.
        admin_headers = as_user(env, "svc-admin", "svc-pass-1")
        stopped_product = env.client.post(
            f"/api/admin/stations/{slug}/stop", headers=admin_headers
        )
        assert stopped_product.status_code == 200, stopped_product.text
        assert _station_rows(env)[sid]["desired_state"] == "stopped"
        assert _station_rows(env)[sid]["maintenance"] == 1

        # Technical start with desired=stopped brings up the backend only and
        # clears maintenance explicitly.
        owner = owner_headers(env)
        env.runner.calls.clear()
        started_backend = env.client.post(
            f"/api/platform/stations/{sid}/services/start", headers=owner
        )
        assert started_backend.status_code == 200, started_backend.text
        assert env.runner.calls == [("start_backend", sid)]
        assert started_backend.json()["maintenance"] is False
        row = _station_rows(env)[sid]
        assert row["maintenance"] == 0
        assert row["desired_state"] == "stopped"
        assert row["observed_state"] == "stopped"

        # Technical start with desired=playing restores the broadcast engine.
        assert env.client.post(
            f"/api/admin/stations/{slug}/start", headers=owner
        ).status_code == 200
        row = _station_rows(env)[sid]
        row_conn = platform_db.open_db(env.settings)
        try:
            with platform_db.transaction(row_conn):
                row_conn.execute(
                    "UPDATE stations SET maintenance = 1, maintenance_since = ? WHERE id = ?",
                    ("2026-12-14T10:00:00Z", sid),
                )
        finally:
            row_conn.close()
        env.runner.calls.clear()
        restored = env.client.post(
            f"/api/platform/stations/{sid}/services/start", headers=owner
        )
        assert restored.status_code == 200, restored.text
        assert env.runner.calls == [("start", sid)]
        assert restored.json()["runtime"]["desired_state"] == "playing"
        assert restored.json()["runtime"]["observed_state"] == "running"
        assert restored.json()["maintenance"] is False

        # Technical restart preserves intent; stopped stations never start the
        # air engine.
        env.runner.calls.clear()
        restarted = env.client.post(
            f"/api/platform/stations/{sid}/services/restart", headers=owner
        )
        assert restarted.status_code == 200, restarted.text
        assert env.runner.calls == [("restart", sid)]
        assert env.client.post(
            f"/api/admin/stations/{slug}/stop", headers=owner
        ).status_code == 200
        env.runner.calls.clear()
        restarted_stopped = env.client.post(
            f"/api/platform/stations/{sid}/services/restart", headers=owner
        )
        assert restarted_stopped.status_code == 200, restarted_stopped.text
        assert env.runner.calls == [("restart_backend", sid)]
        assert _station_rows(env)[sid]["desired_state"] == "stopped"
        assert restarted_stopped.json()["maintenance"] is False


def test_gateway_maintenance_blocks_playlist_start_paths_before_side_effects(
    tmp_path, monkeypatch
):
    _stub_platform_disk(monkeypatch)
    randomness.reset_state()
    with platform_env(tmp_path / "platform") as env:
        station = create_station(
            env,
            name="Maintenance Radio",
            slug="maintenance-radio",
            icon="Orbit",
            color="#B9A5E8",
        )["station"]
        sid, slug = station["id"], station["slug"]
        create_admin(
            env, "maint-admin", "maint-pass-1", station_ids=[sid]
        )
        admin_headers = as_user(env, "maint-admin", "maint-pass-1")
        runtime = _real_platform_station_runtime(
            env, tmp_path / "station-runtime", sid=sid, slug=slug
        )
        env.app.state.station_transport = httpx.ASGITransport(app=runtime.app)
        with TestClient(runtime.app) as station_client:
            station_client.headers.update(runtime.headers)
            track = upload_and_get(
                station_client,
                write_mp3(
                    runtime.settings.music_dir.parent / "maint-track.mp3",
                    title="Maint Track",
                ),
            )
            playlist = make_playlist(
                station_client, "Maintenance Playlist", [track["id"]]
            )

        # Technical stop enters durable maintenance while platform desired=stopped.
        env.runner.calls.clear()
        owner = owner_headers(env)
        stopped = env.client.post(
            f"/api/platform/stations/{sid}/services/stop",
            headers=owner,
        )
        assert stopped.status_code == 200, stopped.text
        row = _station_rows(env)[sid]
        assert row["maintenance"] == 1
        assert row["desired_state"] == "stopped"
        assert _station_setting(runtime, "desired_state") == "stopped"
        before = _station_queue_snapshot(runtime)
        env.runner.calls.clear()
        runtime.runner.mutations.clear()
        runtime.forwarder.calls.clear()

        start_paths = [
            (
                f"/api/admin/stations/{slug}/playlists/{playlist['id']}/play",
                {"mode": "now"},
            ),
            (
                f"/api/admin/stations/{slug}/playlists/{playlist['id']}/restart",
                None,
            ),
            (f"/api/admin/stations/{slug}/start", None),
            (f"/api/admin/stations/{slug}/station/start", None),
        ]
        for username, password in (
            ("maint-admin", "maint-pass-1"),
            (OWNER_USERNAME, OWNER_PASSWORD),
        ):
            headers = as_user(env, username, password)
            for path, body in start_paths:
                if body is None:
                    response = env.client.post(path, headers=headers)
                else:
                    response = env.client.post(path, headers=headers, json=body)
                assert response.status_code == 409, (username, path, response.text)
                detail = response.json()["detail"]
                assert detail["code"] == "maintenance_active", (path, detail)
                assert detail["maintenance_state"] == "maintenance"
                assert detail["message"]
        # No station DB/queue mutation, no engine or station proxy call.
        assert _station_queue_snapshot(runtime) == before
        assert env.runner.calls == []
        assert runtime.runner.mutations == []
        assert runtime.forwarder.calls == []
        row = _station_rows(env)[sid]
        assert row["maintenance"] == 1
        assert row["desired_state"] == "stopped"

        # Explicit owner services/start with platform desired=stopped starts
        # only the management backend; the station stays off air.
        env.runner.calls.clear()
        owner = owner_headers(env)
        started_backend = env.client.post(
            f"/api/platform/stations/{sid}/services/start",
            headers=owner,
        )
        assert started_backend.status_code == 200, started_backend.text
        assert env.runner.calls == [("start_backend", sid)]
        row = _station_rows(env)[sid]
        assert row["maintenance"] == 0
        assert row["desired_state"] == "stopped"
        assert _station_setting(runtime, "desired_state") == "stopped"
        assert runtime.runner.mutations == []
        assert runtime.forwarder.calls == []
        conn = station_db.open_db(runtime.settings)
        try:
            status = runtime.station.status(conn, runtime.clock.now())
            assert status["desired"] == "stopped"
            assert status["state"] == "off"
            auto_status = {
                **status,
                "unit_active": False,
                "state": "error",
                "reason": "engine_unavailable",
                "stats_available": True,
                "source_has_tracks": True,
                "future_count": 0,
            }
            assert (
                runtime.station.auto_start_if_needed(
                    conn, runtime.clock.now(), auto_status
                )
                is False
            )
        finally:
            conn.close()
        assert env.runner.calls == [("start_backend", sid)]
        admin_headers = as_user(env, "maint-admin", "maint-pass-1")
        state = env.client.get(
            f"/api/admin/stations/{slug}/station/state", headers=admin_headers
        )
        assert state.status_code == 200, state.text
        assert state.json()["status"] == "off"
        assert state.json()["desired"] == "stopped"

        # Normal playlist play outside maintenance still starts via the real
        # gateway -> station backend -> gateway internal lifecycle path.
        env.runner.calls.clear()
        played = env.client.post(
            start_paths[0][0],
            headers=admin_headers,
            json={"mode": "now", "state_revision": state.json()["state_revision"]},
        )
        assert played.status_code == 200, played.text
        body = played.json()
        assert body["started"] is True
        assert body["station"]["desired"] == "playing"
        assert ("start_engine", sid) in env.runner.calls
        assert runtime.forwarder.calls[-1]["payload"] == {
            "station_id": sid,
            "action": "start_engine",
        }
        assert _station_rows(env)[sid]["desired_state"] == "playing"
        assert _station_setting(runtime, "desired_state") == "playing"
        assert runtime.runner.mutations == []

        # Product stop remains available during maintenance and converges both
        # platform and station intent while maintenance stays active.
        env.runner.calls.clear()
        owner = owner_headers(env)
        env.client.post(
            f"/api/platform/stations/{sid}/services/stop",
            headers=owner,
        )
        assert _station_rows(env)[sid]["maintenance"] == 1
        assert _station_rows(env)[sid]["desired_state"] == "playing"
        env.runner.calls.clear()
        admin_headers = as_user(env, "maint-admin", "maint-pass-1")
        product_stop = env.client.post(
            f"/api/admin/stations/{slug}/stop", headers=admin_headers
        )
        assert product_stop.status_code == 200, product_stop.text
        assert ("stop", sid) in env.runner.calls
        row = _station_rows(env)[sid]
        assert row["desired_state"] == "stopped"
        assert row["maintenance"] == 1
        assert _station_setting(runtime, "desired_state") == "stopped"
    randomness.reset_state()


def test_real_station_maintenance_guard_blocks_scheduler_and_auto_start(
    tmp_path, monkeypatch
):
    _stub_platform_disk(monkeypatch)
    randomness.reset_state()
    with platform_env(tmp_path / "platform") as env:
        station = create_station(
            env,
            name="Guard Radio",
            slug="guard-radio",
            icon="Orbit",
            color="#B9A5E8",
        )["station"]
        sid, slug = station["id"], station["slug"]
        runtime = _real_platform_station_runtime(
            env,
            tmp_path / "station-runtime",
            sid=sid,
            slug=slug,
            active_runner=False,
        )
        env.app.state.station_transport = httpx.ASGITransport(app=runtime.app)
        with TestClient(runtime.app) as station_client:
            station_client.headers.update(runtime.headers)
            track = upload_and_get(
                station_client,
                write_mp3(
                    runtime.settings.music_dir.parent / "guard-track.mp3",
                    title="Guard Track",
                ),
            )
            make_playlist(station_client, "Guard Playlist", [track["id"]])
        # Platform desired=playing, then technical stop enters maintenance while
        # preserving the playing intent.
        assert env.client.post(
            f"/api/admin/stations/{slug}/start",
            headers=env.owner_headers,
        ).status_code == 200
        # Sync the real station DB to playing as the platform start would.
        conn = station_db.open_db(runtime.settings)
        try:
            station_db.set_setting(conn, "desired_state", "playing")
            station_db.delete_setting(conn, "_last_auto_start")
            conn.commit()
        finally:
            conn.close()
        env.runner.calls.clear()
        stopped = env.client.post(
            f"/api/platform/stations/{sid}/services/stop",
            headers=env.owner_headers,
        )
        assert stopped.status_code == 200, stopped.text
        assert _station_rows(env)[sid]["maintenance"] == 1
        assert _station_rows(env)[sid]["desired_state"] == "playing"
        env.runner.calls.clear()
        runtime.runner.mutations.clear()
        runtime.forwarder.calls.clear()

        # Both the scheduler-style auto-start and the boot-style auto-start path
        # must not start the Liquidsoap unit while platform maintenance blocks
        # the internal lifecycle endpoint.
        conn = station_db.open_db(runtime.settings)
        try:
            now = runtime.clock.now()
            status = runtime.station.status(conn, now)
            assert status["desired"] == "playing"
            assert status["state"] == "off" or status["state"] == "error"
            auto_status = {
                **status,
                "desired": "playing",
                "unit_active": False,
                "state": "error",
                "reason": "engine_unavailable",
                "stats_available": True,
                "source_has_tracks": True,
                "future_count": 0,
            }
            assert (
                runtime.station.auto_start_if_needed(conn, now, auto_status)
                is False
            )
            runtime.app.state.scheduler.tick()
        finally:
            conn.close()
        assert env.runner.calls == []
        assert runtime.runner.mutations == []
        assert runtime.forwarder.calls
        assert all(
            call["payload"]["action"] in ("start_engine", "restart_engine")
            for call in runtime.forwarder.calls
        )
        # Intent is preserved by maintenance, but the engine never started.
        assert _station_setting(runtime, "desired_state") == "playing"
    randomness.reset_state()


def test_station_service_errors_ids_station_readiness_and_failure_record(tmp_path):
    with platform_env(tmp_path) as env:
        station = create_station(
            env, name="Error Radio", slug="error-radio",
            icon="Orbit", color="#B9A5E8"
        )["station"]
        sid = station["id"]
        owner = env.owner_headers
        # Unknown/malformed station, action and deleting/not-ready states.
        assert env.client.post(
            "/api/platform/stations/st_ffffffffffff/services/start", headers=owner
        ).status_code == 404
        assert env.client.post(
            "/api/platform/stations/not-an-id/services/start", headers=owner
        ).status_code == 404
        invalid_action = env.client.post(
            f"/api/platform/stations/{sid}/services/shell", headers=owner
        )
        assert invalid_action.status_code == 422
        conn = platform_db.open_db(env.settings)
        try:
            with platform_db.transaction(conn):
                conn.execute("UPDATE stations SET deleting = 1 WHERE id = ?", (sid,))
        finally:
            conn.close()
        deleting = env.client.post(
            f"/api/platform/stations/{sid}/services/start", headers=owner
        )
        assert deleting.status_code == 409
        assert deleting.json()["detail"]["code"] == "station_unavailable"
        conn = platform_db.open_db(env.settings)
        try:
            with platform_db.transaction(conn):
                conn.execute("UPDATE stations SET deleting = 0 WHERE id = ?", (sid,))
        finally:
            conn.close()

        # Worker failure returns sanitized 502 with diagnostics and durable
        # failed operation.
        env.runner.fail_actions.add("stop_backend")
        failed = env.client.post(
            f"/api/platform/stations/{sid}/services/stop", headers=owner
        )
        assert failed.status_code == 502, failed.text
        detail = failed.json()["detail"]
        assert detail["code"] == "station_service_failed"
        assert detail["error_id"]
        assert detail["operation_id"].startswith("op_")
        assert detail["correlation_id"]
        assert "runner failed" not in json.dumps(detail)
        assert _station_rows(env)[sid]["maintenance"] == 1
        op = env.client.get(
            f"/api/platform/services/operations/{detail['operation_id']}",
            headers=owner,
        )
        assert op.status_code == 200, op.text
        assert op.json()["status"] == "failed"
        assert op.json()["error"]
        assert op.json()["error_id"] == detail["error_id"]

        # A subsequent explicit owner start recovers from maintenance failure.
        env.runner.fail_actions.clear()
        recovered = env.client.post(
            f"/api/platform/stations/{sid}/services/start", headers=owner
        )
        assert recovered.status_code == 200, recovered.text
        assert _station_rows(env)[sid]["maintenance"] == 0


def test_owner_role_is_rechecked_and_revoked_account_fails_closed(tmp_path):
    with platform_env(tmp_path) as env:
        station = create_station(
            env, name="Role Radio", slug="role-radio",
            icon="Orbit", color="#B9A5E8"
        )["station"]
        admin_id = create_admin(
            env, "fresh-admin", "fresh-pass-1", station_ids=[station["id"]]
        )
        headers = as_user(env, "fresh-admin", "fresh-pass-1")
        # Demote in the DB after login: the session role is checked fresh by
        # dependencies and the side-effect lock.
        conn = platform_db.open_db(env.settings)
        try:
            with platform_db.transaction(conn):
                conn.execute(
                    "UPDATE accounts SET role = 'owner' WHERE id = ?", (admin_id,)
                )
                conn.execute(
                    "UPDATE accounts SET role = 'admin' WHERE id = ?", (admin_id,)
                )
        finally:
            conn.close()
        denied = env.client.post(
            f"/api/platform/stations/{station['id']}/services/stop",
            headers=headers,
        )
        assert denied.status_code == 403


# ---------------------------------------------------------------------------
# 3. Global platform restart operation, idempotency and status
# ---------------------------------------------------------------------------


def test_global_radio_restart_is_owner_only_idempotent_and_reconciled(tmp_path):
    with platform_env(tmp_path) as env:
        first = create_station(
            env, name="Global One", slug="global-one",
            icon="Orbit", color="#B9A5E8"
        )["station"]
        second = create_station(
            env, name="Global Two", slug="global-two",
            icon="Star", color="#93D18D"
        )["station"]
        assert env.client.post(
            f"/api/admin/stations/{first['slug']}/start", headers=env.owner_headers
        ).status_code == 200
        runner = RecoveryRunner()
        env.app.state.runtime_runner = runner
        create_admin(
            env, "global-admin", "global-pass-1",
            can_create=True, station_ids=[first["id"], second["id"]]
        )
        admin_headers = as_user(env, "global-admin", "global-pass-1")

        path = "/api/platform/services/radio/restart"
        assert env.client.post(path, headers=admin_headers).status_code == 403
        assert env.client.post(path).status_code in (401, 403)
        assert env.client.post(path, headers={"X-CSRF-Token": "bad"}).status_code in (401, 403)
        owner = owner_headers(env)
        first_response = env.client.post(path, headers=owner)
        assert first_response.status_code == 202, first_response.text
        data = first_response.json()
        assert data["scope"] == "all_radio"
        assert data["status"] in ("queued", "running")
        assert data["operation_id"].startswith("op_")
        assert {item["id"] for item in data["affected_stations"]} == {
            first["id"], second["id"]
        }
        assert len(runner.platform_calls) == 1
        op_id = data["operation_id"]
        assert runner.platform_calls[0][0] == op_id

        # Concurrent/duplicate request returns the existing operation and does
        # not queue a second parallel recovery.
        duplicate = env.client.post(path, headers=owner)
        assert duplicate.status_code == 202
        assert duplicate.json()["operation_id"] == op_id
        assert duplicate.json().get("reused") is True
        assert len(runner.platform_calls) == 1

        # Status file reconciliation: running -> completed.
        _write_operation_status(
            env,
            op_id,
            {
                "scope": "all_radio",
                "status": "running",
                "started_at": "2026-12-14T10:00:01Z",
                "finished_at": None,
                "current_step": "restarting_gateway",
                "error_id": None,
                "error": None,
                "stations": [],
            },
        )
        running = env.client.get(
            f"/api/platform/services/operations/{op_id}", headers=owner
        )
        assert running.status_code == 200, running.text
        assert running.json()["status"] == "running"
        assert running.json()["current_step"] == "restarting_gateway"
        admin_headers = as_user(env, "global-admin", "global-pass-1")
        assert env.client.get(
            f"/api/platform/services/operations/{op_id}", headers=admin_headers
        ).status_code == 403
        owner = owner_headers(env)

        stations_result = [
            {"id": first["id"], "status": "broadcast_restored"},
            {"id": second["id"], "status": "backend_started_stopped"},
        ]
        _write_operation_status(
            env,
            op_id,
            {
                "scope": "all_radio",
                "status": "completed",
                "started_at": "2026-12-14T10:00:01Z",
                "finished_at": "2026-12-14T10:00:20Z",
                "current_step": "completed",
                "error_id": None,
                "error": None,
                "stations": stations_result,
            },
        )
        completed = env.client.get(
            f"/api/platform/services/operations/{op_id}", headers=owner
        )
        assert completed.status_code == 200, completed.text
        payload = completed.json()
        assert payload["status"] == "completed"
        assert payload["finished_at"] == "2026-12-14T10:00:20Z"
        assert payload["stations"] == stations_result

        services = env.client.get("/api/platform/services").json()
        assert services["platform_operation"]["operation_id"] == op_id
        assert services["platform_operation"]["status"] == "completed"
        assert services["station_count"] == 2
        assert services["services"]
        for item in services["stations"]:
            assert "maintenance" in item and "maintenance_state" in item

        # A new operation is allowed once the previous one is terminal.
        again = env.client.post(path, headers=owner)
        assert again.status_code == 202
        assert again.json()["operation_id"] != op_id
        assert len(runner.platform_calls) == 2

        # Unknown operation id is an honest 404 (owner read).
        assert env.client.get(
            "/api/platform/services/operations/op_ffffffffffffffff",
            headers=owner,
        ).status_code == 404
        assert env.client.get(
            "/api/platform/services/operations/bad", headers=owner
        ).status_code == 404


def test_global_recovery_queue_failure_is_recorded_without_secrets(tmp_path):
    with platform_env(tmp_path) as env:
        runner = RecoveryRunner(fail=True)
        env.app.state.runtime_runner = runner
        response = env.client.post(
            "/api/platform/services/radio/restart", headers=env.owner_headers
        )
        assert response.status_code == 202, response.text
        op_id = response.json()["operation_id"]
        status = env.client.get(
            f"/api/platform/services/operations/{op_id}", headers=env.owner_headers
        ).json()
        assert status["status"] == "failed"
        assert status["error_id"]
        assert "secret-free" not in json.dumps(status)
        # A failed queueing attempt no longer blocks a fresh recovery request.
        runner.fail = False
        retried = env.client.post(
            "/api/platform/services/radio/restart", headers=env.owner_headers
        )
        assert retried.status_code == 202
        assert retried.json()["operation_id"] != op_id
        assert len(runner.platform_calls) == 2


def test_global_recovery_crash_before_dispatch_is_recovered_on_startup(tmp_path):
    with platform_env(tmp_path) as env:
        runner = RecoveryRunner()
        env.app.state.runtime_runner = runner
        op_id = "op_0123456789abcdef"
        old = "2026-12-14T09:57:00Z"
        conn = platform_db.open_db(env.settings)
        try:
            with platform_db.transaction(conn):
                conn.execute(
                    "INSERT INTO platform_operations(id, scope, action, status, "
                    "current_step, affected_stations, created_by, created_at, updated_at) "
                    "VALUES(?, 'all_radio', 'restart', 'queued', 'queued', '[]', NULL, ?, ?)",
                    (op_id, old, old),
                )
        finally:
            conn.close()

        # Startup reconciliation re-queues the same durable operation id.
        assert (
            operations.recover_active_operations(env.settings, env.clock, runner) == 1
        )
        assert [call[0] for call in runner.platform_calls] == [op_id]
        conn = platform_db.open_db(env.settings)
        try:
            rows = conn.execute(
                "SELECT * FROM platform_operations WHERE scope = 'all_radio'"
            ).fetchall()
            assert len(rows) == 1
            row = dict(rows[0])
            assert row["id"] == op_id
            assert row["status"] == "queued"
            assert row["dispatch_attempts"] == 1
            assert row["last_dispatch_at"]
        finally:
            conn.close()

        # A repeated request while the dispatched operation is within grace is
        # reused without queueing a second parallel oneshot.
        owner = owner_headers(env)
        reused = env.client.post(
            "/api/platform/services/radio/restart", headers=owner
        )
        assert reused.status_code == 202, reused.text
        assert reused.json()["operation_id"] == op_id
        assert reused.json()["reused"] is True
        assert len(runner.platform_calls) == 1


def test_global_recovery_missing_status_file_redispatches_same_operation_then_fails(tmp_path):
    with platform_env(tmp_path) as env:
        runner = RecoveryRunner()
        env.app.state.runtime_runner = runner
        owner = owner_headers(env)
        path = "/api/platform/services/radio/restart"
        first = env.client.post(path, headers=owner)
        assert first.status_code == 202, first.text
        op_id = first.json()["operation_id"]
        assert [call[0] for call in runner.platform_calls] == [op_id]

        # Immediately after dispatch the grace window prevents duplicate work.
        duplicate = env.client.post(path, headers=owner)
        assert duplicate.status_code == 202
        assert duplicate.json()["operation_id"] == op_id
        assert duplicate.json()["reused"] is True
        assert len(runner.platform_calls) == 1

        # No status file after grace: the same operation id is re-queued
        # idempotently (no second operation row, no parallel id).
        env.clock.advance(operations.RECONCILE_GRACE_SECONDS + 1)
        got = env.client.get(
            f"/api/platform/services/operations/{op_id}", headers=owner
        )
        assert got.status_code == 200, got.text
        assert got.json()["status"] == "queued"
        assert [call[0] for call in runner.platform_calls] == [op_id, op_id]
        # A read inside the next grace window does not dispatch again.
        again = env.client.get(
            f"/api/platform/services/operations/{op_id}", headers=owner
        )
        assert again.status_code == 200
        assert len(runner.platform_calls) == 2

        # Reading /api/platform/services also reconciles the latest operation.
        env.clock.advance(operations.RECONCILE_GRACE_SECONDS + 1)
        services = env.client.get("/api/platform/services", headers=owner)
        assert services.status_code == 200, services.text
        assert services.json()["platform_operation"]["operation_id"] == op_id
        assert len(runner.platform_calls) == 3

        # Attempt budget exhausted: fail with a sanitized diagnostic id so the
        # operation is no longer active forever.
        env.clock.advance(operations.RECONCILE_GRACE_SECONDS + 1)
        failed = env.client.get(
            f"/api/platform/services/operations/{op_id}", headers=owner
        )
        assert failed.status_code == 200, failed.text
        failed_payload = failed.json()
        assert failed_payload["status"] == "failed"
        assert failed_payload["finished_at"]
        assert failed_payload["error_id"].startswith("err_")
        assert failed_payload["error"] == operations.DISPATCH_EXHAUSTED_CODE
        assert len(runner.platform_calls) == 3

        # A new request after failure creates and dispatches a fresh operation
        # instead of reusing a permanently stuck one.
        retried = env.client.post(path, headers=owner)
        assert retried.status_code == 202, retried.text
        new_id = retried.json()["operation_id"]
        assert new_id != op_id
        assert len(runner.platform_calls) == 4
        assert runner.platform_calls[-1][0] == new_id


def test_global_recovery_stale_running_status_fails_and_unblocks_new_request(tmp_path):
    with platform_env(tmp_path) as env:
        runner = RecoveryRunner()
        env.app.state.runtime_runner = runner
        owner = owner_headers(env)
        path = "/api/platform/services/radio/restart"
        first = env.client.post(path, headers=owner)
        assert first.status_code == 202, first.text
        op_id = first.json()["operation_id"]
        assert len(runner.platform_calls) == 1

        old_dt = env.clock.now() - timedelta(
            seconds=operations.STALE_STATUS_TIMEOUT_SECONDS + 60
        )
        old_iso = to_iso(old_dt)
        status_path = _write_operation_status(
            env,
            op_id,
            {
                "scope": "all_radio",
                "status": "running",
                "started_at": old_iso,
                "updated_at": old_iso,
                "heartbeat_at": old_iso,
                "finished_at": None,
                "current_step": "restarting_gateway",
                "error_id": None,
                "error": None,
                "stations": [],
            },
        )
        os.utime(status_path, (old_dt.timestamp(), old_dt.timestamp()))

        got = env.client.get(
            f"/api/platform/services/operations/{op_id}", headers=owner
        )
        assert got.status_code == 200, got.text
        payload = got.json()
        assert payload["status"] == "failed"
        assert payload["finished_at"]
        assert payload["error_id"].startswith("err_")
        assert payload["error"] == operations.STALE_STATUS_CODE
        assert "secret" not in json.dumps(payload).lower()
        # The abandoned oneshot is not re-dispatched in parallel.
        assert len(runner.platform_calls) == 1

        conn = platform_db.open_db(env.settings)
        try:
            row = dict(
                conn.execute(
                    "SELECT * FROM platform_operations WHERE id = ?", (op_id,)
                ).fetchone()
            )
            assert row["status"] == "failed"
            assert row["error_id"] == payload["error_id"]
            assert row["error"] == operations.STALE_STATUS_CODE
        finally:
            conn.close()

        # A new recovery request is no longer blocked by the stale operation.
        retried = env.client.post(path, headers=owner)
        assert retried.status_code == 202, retried.text
        new_id = retried.json()["operation_id"]
        assert new_id != op_id
        assert len(runner.platform_calls) == 2
        assert runner.platform_calls[-1][0] == new_id


def test_global_recovery_fresh_status_heartbeat_and_legacy_handling(tmp_path):
    with platform_env(tmp_path) as env:
        runner = RecoveryRunner()
        env.app.state.runtime_runner = runner
        owner = owner_headers(env)
        path = "/api/platform/services/radio/restart"
        first = env.client.post(path, headers=owner)
        assert first.status_code == 202, first.text
        op_id = first.json()["operation_id"]
        assert len(runner.platform_calls) == 1

        now = env.clock.now()
        fresh_iso = to_iso(now)
        status_path = _write_operation_status(
            env,
            op_id,
            {
                "scope": "all_radio",
                "status": "running",
                "started_at": fresh_iso,
                "updated_at": fresh_iso,
                "heartbeat_at": fresh_iso,
                "finished_at": None,
                "current_step": "waiting_gateway",
                "error_id": None,
                "error": None,
                "stations": [],
            },
        )
        # Even with an old file mtime, the explicit heartbeat keeps it fresh.
        old_mtime = (now - timedelta(seconds=1200)).timestamp()
        os.utime(status_path, (old_mtime, old_mtime))
        running = env.client.get(
            f"/api/platform/services/operations/{op_id}", headers=owner
        )
        assert running.status_code == 200, running.text
        assert running.json()["status"] == "running"
        assert running.json()["current_step"] == "waiting_gateway"
        reused = env.client.post(path, headers=owner)
        assert reused.status_code == 202
        assert reused.json()["operation_id"] == op_id
        assert reused.json()["reused"] is True
        assert len(runner.platform_calls) == 1

        # Legacy status file without heartbeat fields uses file mtime: fresh
        # mtime stays running, while an old mtime is treated as abandoned.
        legacy_payload = {
            "scope": "all_radio",
            "status": "running",
            "started_at": fresh_iso,
            "finished_at": None,
            "current_step": "starting_station_services",
            "error_id": None,
            "error": None,
            "stations": [],
        }
        status_path = _write_operation_status(env, op_id, legacy_payload)
        now_epoch = now.timestamp()
        os.utime(status_path, (now_epoch, now_epoch))
        legacy_fresh = env.client.get(
            f"/api/platform/services/operations/{op_id}", headers=owner
        )
        assert legacy_fresh.status_code == 200
        assert legacy_fresh.json()["status"] == "running"
        stale_epoch = (
            now - timedelta(seconds=operations.STALE_STATUS_TIMEOUT_SECONDS + 60)
        ).timestamp()
        os.utime(status_path, (stale_epoch, stale_epoch))
        legacy_stale = env.client.get(
            f"/api/platform/services/operations/{op_id}", headers=owner
        )
        assert legacy_stale.status_code == 200
        assert legacy_stale.json()["status"] == "failed"
        assert legacy_stale.json()["error"] == operations.STALE_STATUS_CODE
        assert legacy_stale.json()["error_id"].startswith("err_")


def test_global_recovery_terminal_status_file_is_not_marked_stale(tmp_path):
    with platform_env(tmp_path) as env:
        runner = RecoveryRunner()
        env.app.state.runtime_runner = runner
        owner = owner_headers(env)
        path = "/api/platform/services/radio/restart"
        first = env.client.post(path, headers=owner)
        assert first.status_code == 202, first.text
        op_id = first.json()["operation_id"]
        old_dt = env.clock.now() - timedelta(seconds=3600)
        old_iso = to_iso(old_dt)
        status_path = _write_operation_status(
            env,
            op_id,
            {
                "scope": "all_radio",
                "status": "completed",
                "started_at": old_iso,
                "updated_at": old_iso,
                "heartbeat_at": old_iso,
                "finished_at": old_iso,
                "current_step": "completed",
                "error_id": None,
                "error": None,
                "stations": [],
            },
        )
        os.utime(status_path, (old_dt.timestamp(), old_dt.timestamp()))
        terminal = env.client.get(
            f"/api/platform/services/operations/{op_id}", headers=owner
        )
        assert terminal.status_code == 200, terminal.text
        assert terminal.json()["status"] == "completed"
        assert terminal.json()["error_id"] is None
        # A terminal operation is never overwritten by stale-status failure.
        assert terminal.json()["status"] != "failed"


def test_global_recovery_existing_completed_operation_is_not_redispatched(tmp_path):
    with platform_env(tmp_path) as env:
        runner = RecoveryRunner()
        env.app.state.runtime_runner = runner
        op_id = "op_abcdef0123456789"
        old = "2026-12-14T09:00:00Z"
        conn = platform_db.open_db(env.settings)
        try:
            with platform_db.transaction(conn):
                conn.execute(
                    "INSERT INTO platform_operations(id, scope, action, status, "
                    "current_step, affected_stations, result_stations, created_at, updated_at) "
                    "VALUES(?, 'all_radio', 'restart', 'completed', 'completed', '[]', '[]', ?, ?)",
                    (op_id, old, old),
                )
        finally:
            conn.close()
        owner = owner_headers(env)
        got = env.client.get(
            f"/api/platform/services/operations/{op_id}", headers=owner
        )
        assert got.status_code == 200
        assert got.json()["status"] == "completed"
        assert runner.platform_calls == []
        assert operations.recover_active_operations(env.settings, env.clock, runner) == 0
        assert runner.platform_calls == []


# ---------------------------------------------------------------------------
# 4. Global recovery executor + migration + pending cancel + product stop
# ---------------------------------------------------------------------------


def _load_deploy_module(name: str, filename: str):
    deploy = Path(__file__).resolve().parents[2] / "deploy"
    spec = importlib.util.spec_from_file_location(name, deploy / filename)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def test_platform_recovery_executor_restarts_only_radio_units_and_preserves_intent(tmp_path):
    module = _load_deploy_module("platform_recovery_u14", "platform_recovery.py")
    db_path = tmp_path / "platform.db"
    schema = (
        Path(__file__).resolve().parents[2] / "deploy" / "platform_schema.sql"
    ).read_text(encoding="utf-8")
    conn = sqlite3.connect(str(db_path))
    try:
        conn.executescript(schema)
        station_specs = [
            ("st_000000000001", "playing-lib", "playing", 0, 2),
            ("st_000000000002", "playing-empty", "playing", 0, 0),
            ("st_000000000003", "stopped-lib", "stopped", 0, 1),
            ("st_000000000004", "maint-playing", "playing", 1, 1),
        ]
        affected = []
        for index, (sid, slug, desired, maintenance, track_count) in enumerate(
            station_specs, start=1
        ):
            data_dir = tmp_path / "stations" / sid
            data_dir.mkdir(parents=True)
            sconn = sqlite3.connect(str(data_dir / "app.db"))
            try:
                sconn.execute(
                    "CREATE TABLE tracks(id TEXT PRIMARY KEY, pending_delete INTEGER DEFAULT 0)"
                )
                for track_index in range(track_count):
                    sconn.execute(
                        "INSERT INTO tracks(id, pending_delete) VALUES(?, 0)",
                        (f"t{track_index}",),
                    )
                sconn.commit()
            finally:
                sconn.close()
            now = "2026-12-14T10:00:00Z"
            conn.execute(
                "INSERT INTO stations(id, slug, name, icon, color, order_index, port, data_dir, "
                "created_at, updated_at, desired_state, maintenance) "
                "VALUES(?, ?, ?, 'Orbit', '#B9A5E8', ?, ?, ?, ?, ?, ?, ?)",
                (
                    sid,
                    slug,
                    f"Station {index}",
                    index,
                    8200 + index,
                    str(data_dir),
                    now,
                    now,
                    desired,
                    maintenance,
                ),
            )
            affected.append(
                {
                    "id": sid,
                    "slug": slug,
                    "name": f"Station {index}",
                    "desired_state": desired,
                    "maintenance": bool(maintenance),
                }
            )
        op_id = "op_0123456789abcdef"
        conn.execute(
            "INSERT INTO platform_operations(id, scope, action, status, affected_stations, "
            "created_at, updated_at) VALUES(?, 'all_radio', 'restart', 'queued', ?, ?, ?)",
            (op_id, json.dumps(affected), now, now),
        )
        conn.commit()
    finally:
        conn.close()

    calls: list[tuple[str, str]] = []
    active: set[str] = set()

    class FakeSystemctl:
        def __call__(self, verb: str, unit: str):
            calls.append((verb, unit))
            if verb in ("start", "restart"):
                active.add(unit)
            elif verb == "stop":
                active.discard(unit)
            return True, "ok"

        def active(self, unit: str) -> bool:
            return unit in active

    status_dir = tmp_path / "operations"
    cfg = module.RecoveryConfig(
        operation_id=op_id,
        platform_db=db_path,
        status_dir=status_dir,
        platform_secret=tmp_path / "platform.secret",
        systemctl=tmp_path / "fake-systemctl",
        gateway_url="http://127.0.0.1:8100/api/public/stations",
        gateway_timeout=0.0,
        service_timeout=1.0,
        poll_interval=0.01,
    )
    rc = module.run_recovery(
        cfg,
        systemctl=FakeSystemctl(),
        gateway_healthy=lambda: True,
    )
    assert rc == 0
    status = json.loads((status_dir / f"{op_id}.json").read_text(encoding="utf-8"))
    assert status["status"] == "completed"
    assert status["finished_at"]
    by_id = {item["id"]: item for item in status["stations"]}
    assert by_id["st_000000000001"]["status"] == "broadcast_restored"
    assert by_id["st_000000000002"]["status"] == "backend_started_empty"
    assert by_id["st_000000000003"]["status"] == "backend_started_stopped"
    assert by_id["st_000000000004"]["status"] == "maintenance_kept"

    units = [unit for _verb, unit in calls]
    assert all(unit.startswith("vanilla-dream-radio-") for unit in units), units
    # Shared recovery order: provision worker -> Icecast -> gateway.
    restart_units = [unit for verb, unit in calls if verb == "restart"]
    assert restart_units == [
        "vanilla-dream-radio-provision.service",
        "vanilla-dream-radio-icecast.service",
        "vanilla-dream-radio-api.service",
    ]
    # Engine starts only for the non-empty desired=playing, non-maintenance one.
    engine_starts = [
        unit
        for verb, unit in calls
        if verb == "start" and "liquidsoap@" in unit
    ]
    assert engine_starts == [
        "vanilla-dream-radio-liquidsoap@st_000000000001.service"
    ]
    # Maintenance station backend is never started.
    started_backends = {
        unit
        for verb, unit in calls
        if verb == "start" and "-station@" in unit
    }
    assert "vanilla-dream-radio-station@st_000000000004.service" not in started_backends
    assert "vanilla-dream-radio-station@st_000000000001.service" in started_backends
    assert "vanilla-dream-radio-station@st_000000000002.service" in started_backends
    assert "vanilla-dream-radio-station@st_000000000003.service" in started_backends


def _recovery_fixture_db(
    tmp_path: Path, station_specs: list[dict], snapshot_rows: list[dict] | None = None
) -> tuple[Path, str]:
    db_path = tmp_path / "platform.db"
    schema = (
        Path(__file__).resolve().parents[2] / "deploy" / "platform_schema.sql"
    ).read_text(encoding="utf-8")
    conn = sqlite3.connect(str(db_path))
    try:
        conn.executescript(schema)
        for index, spec in enumerate(station_specs, start=1):
            sid = spec["id"]
            data_dir = tmp_path / "stations" / sid
            data_dir.mkdir(parents=True)
            sconn = sqlite3.connect(str(data_dir / "app.db"))
            try:
                sconn.execute(
                    "CREATE TABLE tracks(id TEXT PRIMARY KEY, pending_delete INTEGER DEFAULT 0)"
                )
                for track_index in range(int(spec.get("tracks", 1))):
                    sconn.execute(
                        "INSERT INTO tracks(id, pending_delete) VALUES(?, 0)",
                        (f"t{track_index}",),
                    )
                sconn.commit()
            finally:
                sconn.close()
            now = "2026-12-14T10:00:00Z"
            conn.execute(
                "INSERT INTO stations(id, slug, name, icon, color, order_index, port, data_dir, "
                "created_at, updated_at, desired_state, maintenance, deleting, provision_state) "
                "VALUES(?, ?, ?, 'Orbit', '#B9A5E8', ?, ?, ?, ?, ?, ?, ?, ?, 'ready')",
                (
                    sid,
                    spec.get("slug", f"station-{index}"),
                    spec.get("name", f"Station {index}"),
                    index,
                    8200 + index,
                    str(data_dir),
                    now,
                    now,
                    spec.get("desired_state", "stopped"),
                    int(bool(spec.get("maintenance"))),
                    int(bool(spec.get("deleting"))),
                ),
            )
        affected = snapshot_rows or [
            {
                "id": spec["id"],
                "slug": spec.get("slug", f"station-{index}"),
                "name": spec.get("name", f"Station {index}"),
                "desired_state": spec.get("snapshot_desired", spec.get("desired_state", "stopped")),
                "maintenance": bool(
                    spec.get("snapshot_maintenance", spec.get("maintenance"))
                ),
            }
            for index, spec in enumerate(station_specs, start=1)
        ]
        op_id = "op_0123456789abcdef"
        now = "2026-12-14T10:00:00Z"
        conn.execute(
            "INSERT INTO platform_operations(id, scope, action, status, affected_stations, "
            "created_at, updated_at) VALUES(?, 'all_radio', 'restart', 'queued', ?, ?, ?)",
            (op_id, json.dumps(affected), now, now),
        )
        conn.commit()
    finally:
        conn.close()
    return db_path, op_id


def _recovery_config(module, tmp_path: Path, db_path: Path, op_id: str):
    return module.RecoveryConfig(
        operation_id=op_id,
        platform_db=db_path,
        status_dir=tmp_path / "operations",
        platform_secret=tmp_path / "platform.secret",
        systemctl=tmp_path / "fake-systemctl",
        gateway_url="http://127.0.0.1:8100/api/public/stations",
        gateway_timeout=0.0,
        service_timeout=1.0,
        poll_interval=0.01,
    )


def test_platform_recovery_executor_uses_current_state_not_snapshot(tmp_path):
    module = _load_deploy_module("platform_recovery_refresh_u14", "platform_recovery.py")
    db_path, op_id = _recovery_fixture_db(
        tmp_path,
        [
            {
                "id": "st_000000000001",
                "desired_state": "stopped",
                "snapshot_desired": "playing",
                "tracks": 2,
            },
            {
                "id": "st_000000000002",
                "desired_state": "playing",
                "maintenance": 1,
                "snapshot_desired": "playing",
                "snapshot_maintenance": False,
                "tracks": 2,
            },
            {
                "id": "st_000000000003",
                "desired_state": "playing",
                "deleting": 1,
                "snapshot_desired": "playing",
                "tracks": 2,
            },
        ],
    )
    calls: list[tuple[str, str]] = []
    active: set[str] = set()

    class FakeSystemctl:
        def __call__(self, verb: str, unit: str):
            calls.append((verb, unit))
            if verb in ("start", "restart"):
                active.add(unit)
            elif verb == "stop":
                active.discard(unit)
            return True, "ok"

        def active(self, unit: str) -> bool:
            return unit in active

    cfg = _recovery_config(module, tmp_path, db_path, op_id)
    rc = module.run_recovery(
        cfg, systemctl=FakeSystemctl(), gateway_healthy=lambda: True
    )
    assert rc == 0
    status = json.loads((cfg.status_dir / f"{op_id}.json").read_text(encoding="utf-8"))
    assert status["status"] == "completed"
    by_id = {item["id"]: item for item in status["stations"]}
    assert by_id["st_000000000001"]["status"] == "backend_started_stopped"
    assert by_id["st_000000000001"]["desired_state"] == "stopped"
    assert by_id["st_000000000002"]["status"] == "maintenance_kept"
    assert by_id["st_000000000002"]["maintenance"] is True
    assert by_id["st_000000000003"]["status"] == "removed"
    engine_starts = [
        unit for verb, unit in calls if verb == "start" and "liquidsoap@" in unit
    ]
    assert engine_starts == []
    started_backends = [
        unit for verb, unit in calls if verb == "start" and "-station@" in unit
    ]
    assert "vanilla-dream-radio-station@st_000000000001.service" in started_backends
    assert "vanilla-dream-radio-station@st_000000000002.service" not in started_backends
    assert "vanilla-dream-radio-station@st_000000000003.service" not in started_backends


def test_platform_recovery_executor_rereads_state_before_engine_start(tmp_path):
    module = _load_deploy_module(
        "platform_recovery_midrun_u14", "platform_recovery.py"
    )
    db_path, op_id = _recovery_fixture_db(
        tmp_path,
        [
            {
                "id": "st_000000000011",
                "desired_state": "playing",
                "snapshot_desired": "playing",
                "tracks": 2,
            },
            {
                "id": "st_000000000012",
                "desired_state": "playing",
                "snapshot_desired": "playing",
                "tracks": 2,
            },
            {
                "id": "st_000000000013",
                "desired_state": "playing",
                "snapshot_desired": "playing",
                "tracks": 2,
            },
        ],
    )

    def mutate_station(station_id: str, **fields) -> None:
        conn = sqlite3.connect(str(db_path))
        try:
            assignments = ", ".join(f"{key} = ?" for key in fields)
            conn.execute(
                f"UPDATE stations SET {assignments} WHERE id = ?",
                (*fields.values(), station_id),
            )
            conn.commit()
        finally:
            conn.close()

    calls: list[tuple[str, str]] = []
    active: set[str] = set()
    mutations = {
        "st_000000000011": {"desired_state": "stopped"},
        "st_000000000012": {"maintenance": 1},
        "st_000000000013": {"deleting": 1},
    }

    class MutatingSystemctl:
        def __call__(self, verb: str, unit: str):
            calls.append((verb, unit))
            if verb == "start" and "vanilla-dream-radio-station@" in unit:
                sid = unit.split("@", 1)[1].split(".", 1)[0]
                if sid in mutations:
                    mutate_station(sid, **mutations[sid])
            if verb in ("start", "restart"):
                active.add(unit)
            elif verb == "stop":
                active.discard(unit)
            return True, "ok"

        def active(self, unit: str) -> bool:
            return unit in active

    cfg = _recovery_config(module, tmp_path, db_path, op_id)
    rc = module.run_recovery(
        cfg, systemctl=MutatingSystemctl(), gateway_healthy=lambda: True
    )
    assert rc == 0
    status = json.loads((cfg.status_dir / f"{op_id}.json").read_text(encoding="utf-8"))
    assert status["status"] == "completed"
    by_id = {item["id"]: item for item in status["stations"]}
    assert by_id["st_000000000011"]["status"] == "backend_started_stopped"
    assert by_id["st_000000000012"]["status"] == "maintenance_kept"
    assert by_id["st_000000000013"]["status"] == "removed"
    engine_starts = [
        unit for verb, unit in calls if verb == "start" and "liquidsoap@" in unit
    ]
    assert engine_starts == []


def test_platform_recovery_executor_failure_is_reported(tmp_path):
    module = _load_deploy_module("platform_recovery_fail_u14", "platform_recovery.py")
    db_path = tmp_path / "platform.db"
    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute(
            "CREATE TABLE platform_operations(id TEXT PRIMARY KEY, scope TEXT, status TEXT, "
            "affected_stations TEXT)"
        )
        op_id = "op_abcdef0123456789"
        conn.execute(
            "INSERT INTO platform_operations VALUES(?, 'all_radio', 'queued', '[]')",
            (op_id,),
        )
        conn.commit()
    finally:
        conn.close()

    def failing(verb: str, unit: str):
        return (False, "boom") if (verb == "restart" and "icecast" in unit) else (True, "ok")

    status_dir = tmp_path / "operations"
    cfg = module.RecoveryConfig(
        operation_id=op_id,
        platform_db=db_path,
        status_dir=status_dir,
        platform_secret=tmp_path / "secret",
        systemctl=tmp_path / "systemctl",
        gateway_url="http://invalid",
        gateway_timeout=0.0,
        service_timeout=0.1,
        poll_interval=0.01,
    )
    assert module.run_recovery(cfg, systemctl=failing, gateway_healthy=lambda: True) == 1
    status = json.loads((status_dir / f"{op_id}.json").read_text(encoding="utf-8"))
    assert status["status"] == "failed"
    assert status["error_id"]
    assert status["error"] == "icecast_restart_failed"


def test_platform_recovery_executor_writes_heartbeat_on_steps_and_waits(
    tmp_path, monkeypatch
):
    module = _load_deploy_module("platform_recovery_hb_u14", "platform_recovery.py")
    db_path, op_id = _recovery_fixture_db(tmp_path, [])
    writes: list[dict] = []
    original_write = module.write_status

    def recording_write(cfg, payload):
        writes.append(dict(payload))
        original_write(cfg, payload)

    monkeypatch.setattr(module, "write_status", recording_write)
    monkeypatch.setattr(module, "HEARTBEAT_INTERVAL_SECONDS", 0.01)
    base = datetime(2026, 12, 14, 10, 0, tzinfo=timezone.utc)
    ticks = {"value": 0}

    def fake_now_iso():
        ticks["value"] += 1
        stamp = base + timedelta(seconds=ticks["value"])
        return stamp.isoformat(timespec="milliseconds").replace("+00:00", "Z")

    monkeypatch.setattr(module, "now_iso", fake_now_iso)
    wait_calls = {"count": 0}

    def gateway_healthy():
        wait_calls["count"] += 1
        return wait_calls["count"] >= 4

    class FakeSystemctl:
        def __call__(self, verb: str, unit: str):
            return True, "ok"

        def active(self, unit: str) -> bool:
            return True

    cfg = module.RecoveryConfig(
        operation_id=op_id,
        platform_db=db_path,
        status_dir=tmp_path / "operations",
        platform_secret=tmp_path / "platform.secret",
        systemctl=tmp_path / "fake-systemctl",
        gateway_url="http://127.0.0.1:8100/api/public/stations",
        gateway_timeout=0.2,
        service_timeout=0.1,
        poll_interval=0.01,
    )
    rc = module.run_recovery(
        cfg, systemctl=FakeSystemctl(), gateway_healthy=gateway_healthy
    )
    assert rc == 0
    assert writes
    assert all(item.get("heartbeat_at") for item in writes)
    assert all(item.get("updated_at") for item in writes)
    steps = {item.get("current_step") for item in writes}
    assert {
        "loading_operation",
        "stopping_station_services",
        "restarting_provision_worker",
        "restarting_icecast",
        "restarting_gateway",
        "waiting_gateway",
        "starting_station_services",
        "completed",
    } <= steps
    waiting_heartbeats = [
        item for item in writes if item.get("current_step") == "waiting_gateway"
    ]
    assert len(waiting_heartbeats) >= 2
    assert len({item["heartbeat_at"] for item in waiting_heartbeats}) >= 2
    assert wait_calls["count"] >= 4
    final = json.loads(
        (cfg.status_dir / f"{op_id}.json").read_text(encoding="utf-8")
    )
    assert final["status"] == "completed"
    assert final["heartbeat_at"]
    assert final["updated_at"]
    assert final["finished_at"]


def test_platform_recovery_executor_killed_after_running_status_leaves_heartbeat(
    tmp_path,
):
    module_path = Path(__file__).resolve().parents[2] / "deploy" / "platform_recovery.py"
    db_path, op_id = _recovery_fixture_db(tmp_path, [])
    fake = tmp_path / "fake-systemctl"
    fake.write_text("#!/usr/bin/env bash\nsleep 10\nexit 0\n", encoding="utf-8")
    os.chmod(fake, 0o755)
    status_dir = tmp_path / "operations"
    proc = subprocess.Popen(
        [
            sys.executable,
            str(module_path),
            "--operation-id",
            op_id,
            "--platform-db",
            str(db_path),
            "--status-dir",
            str(status_dir),
            "--platform-secret",
            str(tmp_path / "platform.secret"),
            "--systemctl",
            str(fake),
            "--gateway-timeout",
            "0",
            "--command-timeout",
            "5",
            "--service-timeout",
            "0.1",
            "--poll-interval",
            "0.01",
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    status_path = status_dir / f"{op_id}.json"
    try:
        deadline = time.monotonic() + 5.0
        while not status_path.exists() and time.monotonic() < deadline:
            time.sleep(0.02)
        assert status_path.exists(), "executor did not write its running status"
        payload = json.loads(status_path.read_text(encoding="utf-8"))
        assert payload["status"] == "running"
        assert payload["heartbeat_at"]
        assert payload["updated_at"]
        assert payload["current_step"]
    finally:
        try:
            os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            proc.kill()
        proc.wait(timeout=5.0)
    # The killed executor leaves a running status with heartbeat metadata; the
    # gateway treats it as stale only after the heartbeat timeout expires.
    body = json.loads(status_path.read_text(encoding="utf-8"))
    assert body["status"] == "running"
    assert body["heartbeat_at"]


def test_platform_recovery_unit_timeout_is_finite_and_below_stale_timeout():
    unit = (
        Path(__file__).resolve().parents[2]
        / "deploy"
        / "systemd"
        / "vanilla-dream-radio-platform-recovery@.service"
    ).read_text(encoding="utf-8")
    lines = [line.strip() for line in unit.splitlines()]
    timeout_lines = [line for line in lines if line.startswith("TimeoutStartSec=")]
    assert len(timeout_lines) == 1
    raw = timeout_lines[0].split("=", 1)[1].strip()
    assert raw.isdigit()
    unit_timeout = int(raw)
    stop_lines = [line for line in lines if line.startswith("TimeoutStopSec=")]
    assert len(stop_lines) == 1 and stop_lines[0].split("=", 1)[1].strip().isdigit()
    stop_timeout = int(stop_lines[0].split("=", 1)[1].strip())
    assert 0 < unit_timeout + stop_timeout < operations.STALE_STATUS_TIMEOUT_SECONDS
    assert "heartbeat_at" in unit


def test_provision_worker_platform_restart_allowlist_and_runner_validation(tmp_path):
    module = _load_deploy_module("provision_worker_u14", "provision_worker.py")
    secret = bytes(range(32))
    secret_path = tmp_path / "platform.secret"
    secret_path.write_bytes(secret)
    log = tmp_path / "systemctl.log"
    fake = tmp_path / "fake-systemctl"
    fake.write_text(
        "#!/usr/bin/env bash\n"
        f"printf '%s\\n' \"$*\" >> {str(log)!r}\n"
        "exit 0\n",
        encoding="utf-8",
    )
    os.chmod(fake, 0o755)
    cfg = module.WorkerConfig(
        socket_path=tmp_path / "provision.sock",
        secret_path=secret_path,
        prefix=None,
        release_dir=tmp_path,
        stationctl=tmp_path / "stationctl",
        systemctl=fake,
        python=Path(sys.executable),
        timeout=5.0,
    )
    token = module.provision_worker_token(secret)
    op_id = "op_0123456789abcdef"

    def request(payload: dict) -> dict:
        raw = json.dumps({"token": token, **payload}).encode("utf-8")
        req, _ = module.validate_request(raw, cfg)
        return module.execute_request(cfg, req)

    response = request(
        {"action": "platform_restart", "operation_id": op_id, "correlation_id": "c1"}
    )
    assert response["ok"] is True
    assert response["code"] == "queued"
    assert response["correlation_id"] == "c1"
    assert log.read_text(encoding="utf-8").strip() == (
        f"start --no-block vanilla-dream-radio-platform-recovery@{op_id}.service"
    )

    bad_payloads = [
        {"action": "platform_restart", "operation_id": "op_bad", "correlation_id": "c"},
        {"action": "platform_restart", "operation_id": op_id, "station_id": "st_abcdef123456"},
        {"action": "platform_restart", "operation_id": op_id, "path": "/etc/passwd"},
        {"action": "platform_restart"},
        {"action": "start", "station_id": "st_abcdef123456", "operation_id": op_id},
    ]
    for payload in bad_payloads:
        raw = json.dumps({"token": token, **payload}).encode("utf-8")
        with pytest.raises(module.RequestError):
            module.validate_request(raw, cfg)

    # RuntimeRunner validates operation ids and exposes the fixed action.
    runner = RuntimeRunner(
        str(fake), platform_secret=secret, socket_path=""
    )
    # Without a worker socket it falls back to the fixed CLI verb; the stub
    # fake-systemctl is not stationctl, so validate the id before any spawn.
    from app.platform.runtime import RuntimeCommandError

    with pytest.raises(RuntimeCommandError):
        runner.request_platform_restart("bad")


def test_stationctl_platform_recovery_verb_is_fixed_and_validated(tmp_path):
    import shutil

    bash = shutil.which("bash")
    if bash is None:
        pytest.skip("bash is not available")
    stationctl = Path(__file__).resolve().parents[2] / "deploy" / "stationctl.sh"
    log = tmp_path / "systemctl.log"
    fake = tmp_path / "fake-systemctl"
    fake.write_text(
        "#!/usr/bin/env bash\n"
        f"printf '%s\\n' \"$*\" >> {str(log)!r}\n"
        "exit 0\n",
        encoding="utf-8",
    )
    os.chmod(fake, 0o755)
    env = {
        **os.environ,
        "VDR_PREFIX": str(tmp_path),
        "VDR_SYSTEMCTL": str(fake),
    }
    op_id = "op_0123456789abcdef"
    result = subprocess.run(
        [bash, str(stationctl), "platform-recovery", op_id],
        env=env, capture_output=True, text=True, check=False,
    )
    assert result.returncode == 0, result.stderr
    assert log.read_text(encoding="utf-8").strip() == (
        f"start --no-block vanilla-dream-radio-platform-recovery@{op_id}.service"
    )
    for bad in ("op_bad", "op_0123456789abcde", "../op_0123456789abcdef", ""):
        before = log.read_text(encoding="utf-8") if log.exists() else ""
        failed = subprocess.run(
            [bash, str(stationctl), "platform-recovery", bad],
            env=env, capture_output=True, text=True, check=False,
        )
        assert failed.returncode != 0, bad
        assert (log.read_text(encoding="utf-8") if log.exists() else "") == before


def test_platform_db_migration_adds_maintenance_and_operations_without_touching_data(tmp_path):
    settings = make_settings(tmp_path)
    conn = sqlite3.connect(str(settings.db_path))
    try:
        conn.executescript(
            """
            CREATE TABLE stations (
                id TEXT PRIMARY KEY, slug TEXT NOT NULL UNIQUE, name TEXT NOT NULL,
                description TEXT NOT NULL DEFAULT '', genre TEXT NOT NULL DEFAULT '',
                stream_name TEXT, icon TEXT NOT NULL, color TEXT NOT NULL,
                visible INTEGER NOT NULL DEFAULT 1, order_index INTEGER NOT NULL,
                port INTEGER NOT NULL UNIQUE, data_dir TEXT NOT NULL,
                created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
                revision INTEGER NOT NULL DEFAULT 1, deleting INTEGER NOT NULL DEFAULT 0,
                provision_state TEXT NOT NULL DEFAULT 'ready', desired_state TEXT NOT NULL DEFAULT 'stopped',
                observed_state TEXT NOT NULL DEFAULT 'stopped', last_lifecycle_error TEXT
            );
            CREATE TABLE slug_history (
                slug TEXT PRIMARY KEY, station_id TEXT NOT NULL,
                first_used_at TEXT NOT NULL, last_used_at TEXT NOT NULL
            );
            CREATE TABLE platform_settings (key TEXT PRIMARY KEY, value TEXT NOT NULL, updated_at TEXT NOT NULL);
            INSERT INTO stations(id, slug, name, icon, color, order_index, port, data_dir,
                created_at, updated_at, desired_state, observed_state)
            VALUES('st_abcdef123456','legacy-radio','Legacy','Orbit','#B9A5E8',0,8201,
                '/tmp/legacy','2026-01-01T00:00:00Z','2026-01-01T00:00:00Z','playing','running');
            INSERT INTO platform_settings(key, value, updated_at)
            VALUES('disk_reserve_bytes','3221225472','2026-01-01T00:00:00Z');
            """
        )
        conn.commit()
    finally:
        conn.close()
    platform_db.init_db(settings)
    platform_db.init_db(settings)
    conn = sqlite3.connect(str(settings.db_path))
    conn.row_factory = sqlite3.Row
    try:
        columns = {r["name"] for r in conn.execute("PRAGMA table_info(stations)")}
        assert {"maintenance", "maintenance_since", "maintenance_reason"} <= columns
        tables = {
            r["name"]
            for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
        }
        assert "platform_operations" in tables
        operation_columns = {
            r["name"] for r in conn.execute("PRAGMA table_info(platform_operations)")
        }
        assert {"dispatch_attempts", "last_dispatch_at"} <= operation_columns
        row = conn.execute("SELECT * FROM stations WHERE id='st_abcdef123456'").fetchone()
        assert row["desired_state"] == "playing"
        assert row["maintenance"] == 0
        reserve = conn.execute(
            "SELECT value FROM platform_settings WHERE key='disk_reserve_bytes'"
        ).fetchone()["value"]
        assert reserve == "3221225472"
    finally:
        conn.close()


def test_platform_db_migration_adds_operation_dispatch_columns_idempotently(tmp_path):
    settings = make_settings(tmp_path)
    conn = sqlite3.connect(str(settings.db_path))
    try:
        conn.executescript(
            """
            CREATE TABLE platform_operations (
                id TEXT PRIMARY KEY,
                scope TEXT NOT NULL,
                action TEXT,
                station_id TEXT,
                status TEXT NOT NULL DEFAULT 'queued'
                    CHECK(status IN ('queued', 'running', 'completed', 'failed')),
                started_at TEXT,
                finished_at TEXT,
                current_step TEXT,
                error_id TEXT,
                error TEXT,
                affected_stations TEXT NOT NULL DEFAULT '[]',
                result_stations TEXT,
                created_by TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            INSERT INTO platform_operations(id, scope, action, status, current_step,
                affected_stations, created_at, updated_at)
            VALUES('op_0123456789abcdef', 'all_radio', 'restart', 'queued', 'queued',
                '[]', '2026-12-14T10:00:00Z', '2026-12-14T10:00:00Z');
            """
        )
        conn.commit()
    finally:
        conn.close()
    platform_db.init_db(settings)
    platform_db.init_db(settings)
    conn = sqlite3.connect(str(settings.db_path))
    conn.row_factory = sqlite3.Row
    try:
        columns = {
            r["name"] for r in conn.execute("PRAGMA table_info(platform_operations)")
        }
        assert {"dispatch_attempts", "last_dispatch_at"} <= columns
        row = conn.execute(
            "SELECT * FROM platform_operations WHERE id='op_0123456789abcdef'"
        ).fetchone()
        assert row["status"] == "queued"
        assert row["dispatch_attempts"] == 0
        assert row["last_dispatch_at"] is None
    finally:
        conn.close()


def test_pending_switch_cancel_contract_and_gateway_proxy(tmp_path, env, admin):
    """Cancel removes only the prepared switch; stream/current/queue stay."""
    a = upload_and_get(
        env.client, write_mp3(env.settings.music_dir.parent / "cancel-a.mp3", title="Cancel A")
    )
    b = upload_and_get(
        env.client, write_mp3(env.settings.music_dir.parent / "cancel-b.mp3", title="Cancel B")
    )
    playlist_a = make_playlist(env.client, "Cancel A", [a["id"]], repeat_mode="all")
    playlist_b = make_playlist(env.client, "Cancel B", [b["id"]], repeat_mode="all")
    played = env.client.post(
        f"/api/admin/playlists/{playlist_a['id']}/play", json={"mode": "now", "state_revision": live_revision(env.client)}
    )
    assert played.status_code == 200, played.text
    current_position = play_next(env)
    assert current_position is not None
    playing = env.client.get("/api/admin/station/status").json()
    assert playing["desired"] == "playing"
    assert playing["state"] in ("on_air", "starting", "no_music", "reconnecting", "error")

    switched = env.client.post(
        f"/api/admin/playlists/{playlist_b['id']}/play", json={"mode": "next", "state_revision": live_revision(env.client)}
    )
    assert switched.status_code == 200, switched.text
    state_before = env.client.get("/api/admin/station/state").json()
    assert state_before["pending_source"]["playlist_id"] == playlist_b["id"]
    revision = state_before["state_revision"]

    # Stale revision is rejected with the current application state and does
    # not cancel the pending switch.
    stale = env.client.post(
        "/api/admin/station/pending-source/cancel",
        json={"expected_revision": revision - 1},
    )
    assert stale.status_code == 409, stale.text
    detail = stale.json()["detail"]
    assert detail["code"] == "stale_state"
    assert detail["state"]["pending_source"]["playlist_id"] == playlist_b["id"]
    assert env.client.get("/api/admin/station/state").json()["pending_source"] is not None

    # Mismatched target playlist is also a stale state.
    mismatch = env.client.post(
        "/api/admin/station/pending-source/cancel",
        json={"expected_revision": revision, "playlist_id": playlist_a["id"]},
    )
    assert mismatch.status_code == 409
    assert mismatch.json()["detail"]["code"] == "stale_state"

    # Invalid revision is a schema error; missing CSRF is rejected.
    invalid = env.client.post(
        "/api/admin/station/pending-source/cancel",
        json={"expected_revision": "not-a-number"},
    )
    assert invalid.status_code == 422
    env.client.headers.pop("X-CSRF-Token", None)
    no_csrf = env.client.post(
        "/api/admin/station/pending-source/cancel",
        json={"expected_revision": str(revision), "playlist_id": playlist_b["id"]},
    )
    assert no_csrf.status_code == 403
    # Restore CSRF via a fresh token from /me.
    me = env.client.get("/api/auth/me").json()
    env.client.headers.update({"X-CSRF-Token": me["csrf_token"]})

    cancelled = env.client.post(
        "/api/admin/station/pending-source/cancel",
        json={"expected_revision": str(revision), "playlist_id": playlist_b["id"]},
    )
    assert cancelled.status_code == 200, cancelled.text
    body = cancelled.json()
    assert body["cancelled"] is True
    assert body["engine_synced"] is True
    assert body["application"] == "applied"
    assert body["state"]["pending_source"] is None
    assert body["state"]["program_playlist_id"] == playlist_a["id"]
    assert body["station"]["desired"] == "playing"
    # Current stream/playback stays untouched; queue restores source A.
    playback = env.client.get("/api/admin/queue").json()
    assert playback["current"]["id"] == current_position["id"]
    assert all(item["track"]["id"] == a["id"] for item in playback["items"])
    assert env.client.get("/api/admin/station/state").json()["pending_source"] is None

    # Idempotent no-pending answer.
    none = env.client.post(
        "/api/admin/station/pending-source/cancel",
        json={"expected_revision": body["state"]["state_revision"]},
    )
    assert none.status_code == 200, none.text
    assert none.json()["cancelled"] is False
    assert none.json()["state"]["pending_source"] is None

    # Gateway proxy path + ACL/revocation/foreign station.
    with platform_env(tmp_path / "platform") as penv:
        station = create_station(
            penv, name="Cancel Proxy", slug="cancel-proxy",
            icon="Orbit", color="#B9A5E8"
        )["station"]
        other = create_station(
            penv, name="Other Radio", slug="other-radio",
            icon="Star", color="#93D18D"
        )["station"]
        admin_id = create_admin(
            penv, "cancel-admin", "cancel-pass-1", station_ids=[station["id"]]
        )
        headers = as_user(penv, "cancel-admin", "cancel-pass-1")
        proxied = penv.client.post(
            f"/api/admin/stations/{station['slug']}/station/pending-source/cancel",
            headers=headers,
            json={"expected_revision": 1, "playlist_id": "pl"},
        )
        assert proxied.status_code == 200, proxied.text
        last = penv.station.calls[-1]
        assert last["path"] == "/api/admin/station/pending-source/cancel"
        assert last["headers"].get("x-vd-account-id") == admin_id
        foreign = penv.client.post(
            f"/api/admin/stations/{other['slug']}/station/pending-source/cancel",
            headers=headers,
            json={},
        )
        assert foreign.status_code == 403
        assert penv.client.post(
            f"/api/admin/stations/{station['slug']}/station/pending-source/cancel",
            json={},
        ).status_code in (401, 403)
        missing_csrf = penv.client.post(
            f"/api/admin/stations/{station['slug']}/station/pending-source/cancel",
            json={},
        )
        assert missing_csrf.status_code in (401, 403)


def test_station_platform_stop_finalizes_desired_queue_and_pending_purge(tmp_path, env, admin):
    """The platform-stop local finalizer persists stopped state and purges."""

    track = upload_and_get(
        env.client,
        write_mp3(env.settings.music_dir.parent / "purge-me.mp3", title="Purge Me"),
    )
    playlist = make_playlist(env.client, "Purge List", [track["id"]], repeat_mode="one")
    assert env.client.post(
        f"/api/admin/playlists/{playlist['id']}/play", json={"mode": "now", "state_revision": live_revision(env.client)}
    ).status_code == 200
    position = play_next(env)
    assert position is not None
    # Mark as pending delete while it is current: it must survive until stop.
    deleted = env.client.post(
        "/api/admin/tracks/bulk-delete",
        json={"ids": [track["id"]], "mode": "after"},
    )
    assert deleted.status_code == 200, deleted.text
    assert track["id"] in deleted.json()["pending"]
    path = Path(env.settings.music_dir) / track["path"]
    assert path.exists()

    # Authenticate the platform -> station finalize endpoint.
    token = "platform-stop-token-for-test"
    updated = dataclasses.replace(
        env.app.state.settings,
        platform_mode=True,
        platform_internal_token=token,
        station_id="st_abcdef123456",
    )
    env.app.state.settings = updated
    env.app.state.station.settings = updated
    env.app.state.scheduler.settings = updated
    finalize = env.client.post(
        "/api/internal/platform/station-stop",
        headers={
            "X-VD-Platform-Token": token,
            "X-VD-Station-Id": "st_abcdef123456",
        },
        json={},
    )
    assert finalize.status_code == 200, finalize.text
    assert finalize.json()["status"]["desired"] == "stopped"

    conn = station_db.open_db(updated)
    try:
        assert station_db.get_setting(conn, "desired_state") == "stopped"
        assert station_db.get_setting(conn, "_stopping") == "1"
        assert not station_db.get_setting(conn, "_engine_sync_error")
        assert conn.execute("SELECT COUNT(*) FROM playback_state").fetchone()[0] == 0
        assert conn.execute(
            "SELECT COUNT(*) FROM queue_positions WHERE state = 'current'"
        ).fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM tracks WHERE id = ?", (track["id"],)).fetchone()[0] == 0
    finally:
        conn.close()
    assert not path.exists()


def test_platform_recovery_reads_live_and_closed_wal_snapshots_without_sidecars(tmp_path):
    module = _load_deploy_module("platform_recovery_snapshot_u14", "platform_recovery.py")

    def identity(path):
        info = path.stat()
        return (info.st_ino, info.st_size, info.st_mtime_ns, info.st_mode)

    platform_db = tmp_path / "platform.db"
    pwriter = sqlite3.connect(platform_db)
    station_dir = tmp_path / "stations" / "st_0123456789ab"
    station_dir.mkdir(parents=True)
    station_db_path = station_dir / "app.db"
    swriter = sqlite3.connect(station_db_path)
    try:
        pwriter.execute("PRAGMA journal_mode=WAL")
        pwriter.execute("CREATE TABLE platform_settings(key TEXT PRIMARY KEY, value TEXT)")
        pwriter.execute("INSERT INTO platform_settings VALUES('public_primary_url', 'https://radio.example.test')")
        pwriter.commit()
        swriter.execute("PRAGMA journal_mode=WAL")
        swriter.execute("CREATE TABLE tracks(id TEXT PRIMARY KEY, pending_delete INTEGER NOT NULL DEFAULT 0)")
        swriter.execute("INSERT INTO tracks(id, pending_delete) VALUES('t1', 0)")
        swriter.commit()
        assert (tmp_path / "platform.db-wal").exists()
        assert (station_dir / "app.db-wal").exists()
        platform_files = ("platform.db", "platform.db-wal", "platform.db-shm")
        station_files = ("app.db", "app.db-wal", "app.db-shm")
        before_platform = {name: identity(tmp_path / name) for name in platform_files}
        before_station = {name: identity(station_dir / name) for name in station_files}
        conn = module._read_only_conn(platform_db)
        try:
            row = conn.execute(
                "SELECT value FROM platform_settings WHERE key = 'public_primary_url'"
            ).fetchone()
            assert row["value"] == "https://radio.example.test"
        finally:
            conn.close()
        assert module._station_library_count(str(station_dir)) == (1, None)
        assert {name: identity(tmp_path / name) for name in platform_files} == before_platform
        assert {name: identity(station_dir / name) for name in station_files} == before_station
    finally:
        swriter.close()
        pwriter.close()

    # Closed WAL databases with no sidecars must also stay sidecar-free.
    closed_platform = tmp_path / "closed-platform.db"
    conn = sqlite3.connect(closed_platform)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("CREATE TABLE platform_settings(key TEXT PRIMARY KEY, value TEXT)")
    conn.execute("INSERT INTO platform_settings VALUES('k', 'v')")
    conn.commit()
    conn.close()
    assert not (tmp_path / "closed-platform.db-wal").exists()
    ro = module._read_only_conn(closed_platform)
    try:
        assert ro.execute("SELECT value FROM platform_settings WHERE key='k'").fetchone()["value"] == "v"
    finally:
        ro.close()
    assert not (tmp_path / "closed-platform.db-wal").exists()
    assert not (tmp_path / "closed-platform.db-shm").exists()

    closed_station = tmp_path / "closed-station"
    closed_station.mkdir()
    closed_station_db = closed_station / "app.db"
    conn = sqlite3.connect(closed_station_db)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("CREATE TABLE tracks(id TEXT PRIMARY KEY, pending_delete INTEGER NOT NULL DEFAULT 0)")
    conn.execute("INSERT INTO tracks(id, pending_delete) VALUES('t2', 0)")
    conn.commit()
    conn.close()
    assert not (closed_station / "app.db-wal").exists()
    assert module._station_library_count(str(closed_station)) == (1, None)
    assert not (closed_station / "app.db-wal").exists()
    assert not (closed_station / "app.db-shm").exists()
