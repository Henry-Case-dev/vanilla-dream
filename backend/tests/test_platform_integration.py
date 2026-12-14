"""Integration check against the real station runtime adapter (Builder B).

The gateway pushes effective settings to the actual FastAPI station runtime
from ``app.main`` over an in-process ASGI transport and verifies its applied
settings, metadata files and shared-ANU configuration without any network.
"""

from __future__ import annotations

import json

import httpx
from fastapi.testclient import TestClient

from app import db as station_db
from app import randomness
from app.config import Settings as StationSettings
from app.main import create_app as create_station_app
from app.platform import db as platform_db
from app.station import StationController
from app.util import Clock as StationClock
from tests.conftest import FakeEngine, FakeIcecast
from app.platform.crypto import derive_station_token, load_platform_secret
from tests.test_platform_support import (
    FakeClock,
    FakeRunner,
    OWNER_PASSWORD,
    OWNER_USERNAME,
    create_station as gateway_create_station,
    login,
    platform_env,
)


class StationFakeRunner:
    def __call__(self, command, **kwargs):
        class Result:
            returncode = 0
            stdout = "active\n"
            stderr = ""

        return Result()


def _station_runtime(tmp_path, *, station_id: str, slug: str, token: str):
    root = tmp_path / "runtime-station"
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
        public_origins=(
            "https://radio.example.test",
            "https://reserve.example.test",
        ),
        backend_url="http://127.0.0.1:8100",
        icecast_stats_url="http://127.0.0.1:8101/status-json.xsl",
        icecast_admin_user="admin",
        icecast_admin_password="icecast-secret",
        secure_cookies=False,
        scheduler_tick=3600.0,
        frontend_dist=tmp_path / "frontend",
        log_dir=root / "logs",
        min_free_bytes=0,
        scheduler_enabled=False,
        lfdr_api_url="",
        station_id=station_id,
        station_slug=slug,
        platform_mode=True,
        platform_internal_token=token,
        platform_base_url="http://127.0.0.1:8100",
        icecast_mount=f"/s-{station_id}.mp3",
    )
    settings.ensure_directories()
    station_db.init_db(settings)
    clock = StationClock()
    engine = FakeEngine()
    icecast = FakeIcecast()
    station = StationController(
        settings,
        clock,
        engine=engine,
        icecast=icecast,
        runner=StationFakeRunner(),
        audio_probe=lambda *_: None,
    )
    app = create_station_app(
        settings=settings,
        clock=clock,
        station=station,
        engine=engine,
        icecast=icecast,
    )
    return app, settings


def test_gateway_effective_settings_pushes_to_real_station_runtime(tmp_path):
    randomness.reset_state()
    with platform_env(tmp_path) as env:
        station = gateway_create_station(
            env,
            name="Initial Name",
            slug="integration-radio",
            icon="Orbit",
            color="#B9A5E8",
        )["station"]
        station_id = station["id"]
        slug = station["slug"]

        # Set a global ANU key without calling the external provider; the
        # gateway must send only a non-secret effective status to the station.
        conn = platform_db.open_db(env.settings)
        try:
            env.app.state.qrng.set_global_key("global-integration-key", conn)
        finally:
            conn.close()

        runtime_app, runtime_settings = _station_runtime(
            tmp_path,
            station_id=station_id,
            slug=slug,
            token=derive_station_token(
                load_platform_secret(env.settings), station_id
            ),
        )
        env.app.state.station_transport = httpx.ASGITransport(app=runtime_app)

        updated = env.client.put(
            f"/api/admin/stations/{slug}/config",
            headers=env.owner_headers,
            json={
                "revision": 1,
                "name": "Renamed Runtime",
                "description": "Runtime description",
                "genre": "Synth",
                "stream_name": "Runtime ICY",
                "bitrate": 192,
                "timezone": "Europe/Moscow",
                "transition": "immediate",
            },
        )
        assert updated.status_code == 200, updated.text
        body = updated.json()
        assert body["runtime_apply"]["applied"] is True, body["runtime_apply"]
        assert body["runtime_apply"]["path"] in (
            "/api/internal/station/effective-settings",
            "/api/internal/platform/effective-settings",
        )
        assert "global-integration-key" not in updated.text

        # Real station runtime applied effective fields and files.
        state = runtime_app.state
        assert state.settings.station_slug == slug
        assert state.settings.public_base_url == "https://radio.example.test"
        assert state.settings.encoder_file.read_text("utf-8") == "encoder_bitrate = 192\n"
        station_liq = runtime_settings.station_file.read_text("utf-8")
        assert 'station_name = "Runtime ICY"' in station_liq
        assert 'station_description = "Runtime description"' in station_liq
        assert 'station_genre = "Synth"' in station_liq
        db_conn = station_db.open_db(state.settings)
        try:
            values = station_db.all_settings(db_conn, include_internal=True)
            assert values["bitrate"] == "192"
            assert values["timezone"] == "Europe/Moscow"
            assert values["default_transition"] == "immediate"
            assert values["station_name"] == "Renamed Runtime"
            assert values["_platform_station_slug"] == slug
        finally:
            db_conn.close()
        # Status-only effective ANU: station has a synthetic platform identity,
        # never the global key itself.
        assert state.settings.anu_api_key.startswith(("platform-shared:", "platform-own:"))
        assert "global-integration-key" not in state.settings.anu_api_key

        # Second update: station own key mode is pushed as status-only too; the
        # secret is encrypted in the platform registry and never sent/returned.
        conn = platform_db.open_db(env.settings)
        try:
            conn.execute(
                "UPDATE stations SET anu_mode = 'own', anu_key_encrypted = ? WHERE id = ?",
                (env.app.state.qrng.encrypt_key("own-integration-key"), station_id),
            )
            conn.commit()
        finally:
            conn.close()
        second = env.client.put(
            f"/api/admin/stations/{slug}/config",
            headers=env.owner_headers,
            json={"revision": 2, "name": "Renamed Runtime 2"},
        )
        assert second.status_code == 200, second.text
        assert second.json()["runtime_apply"]["applied"] is True
        assert "own-integration-key" not in second.text
        assert state.settings.anu_api_key.startswith("platform-own:")
        assert "own-integration-key" not in state.settings.anu_api_key
        db_conn = station_db.open_db(state.settings)
        try:
            values = station_db.all_settings(db_conn, include_internal=True)
            assert values["station_name"] == "Renamed Runtime 2"
            assert values["_platform_effective_anu_mode"] == "own"
        finally:
            db_conn.close()
        randomness.reset_state()
