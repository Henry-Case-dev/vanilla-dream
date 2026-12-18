"""VD-RADIO-NETWORK-08: station runtime adapter contracts.

Covers multi-station runtime configuration, gateway auth bridge, effective
settings, mount isolation, slug-aware public links and shared QRNG routing.
Uses only isolated temporary paths and controlled in-process providers.
"""

from __future__ import annotations

from tests.helpers import live_revision

import base64
import dataclasses
import json
import stat
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from urllib.error import URLError

import pytest
from fastapi.testclient import TestClient

from app import auth, db, exports, media, randomness
from app.config import (
    UNIT_API,
    UNIT_LIQUIDSOAP,
    Settings,
)
from app.engine_lifecycle import LocalEngineLifecycle
from app.icecast import IcecastClient
from app.main import create_app
from app.station import StationController, _stream_url
from app.util import Clock
from tests.conftest import FakeEngine, FakeIcecast, FakeRunner
from tests.helpers import (
    make_playlist,
    upload_and_get,
    upload_bytes,
    write_mp3,
)

PLATFORM_TOKEN = "platform-service-secret"
PLATFORM_HEADERS = {"X-VD-Platform-Token": PLATFORM_TOKEN}
STATION_ID = "st_abc123def456"
STATION_SLUG = "my-station"
LFDR_URL = "https://lfdr.test/qrng_api/qrng"


class _Clock(Clock):
    def __init__(self) -> None:
        self.current = datetime(2026, 12, 14, 9, 0, tzinfo=timezone.utc)

    def now(self) -> datetime:
        return self.current

    def advance(self, seconds: float) -> datetime:
        self.current = self.current + timedelta(seconds=seconds)
        return self.current


class _DiskLedger:
    """Fake shared platform disk ledger used via ``media._platform_urlopen``."""

    def __init__(self, limit=None, *, fail=False, fail_status=None) -> None:
        self.limit = limit
        self.fail = fail
        self.fail_status = fail_status
        self.reserved = 0
        self.peak = 0
        self.calls: list[dict] = []

    def __call__(self, request, timeout):
        url = request.full_url
        action = "reserve" if url.endswith("/reserve") else "release"
        payload = json.loads((request.data or b"{}").decode("utf-8"))
        headers = {key.lower(): value for key, value in request.header_items()}
        self.calls.append(
            {
                "action": action,
                "url": url,
                "payload": payload,
                "headers": headers,
            }
        )
        if self.fail:
            raise URLError("platform disk service unavailable")
        if self.fail_status is not None:
            response = _Response({"ok": False})
            response.status = self.fail_status
            return response
        amount = int(payload.get("bytes") or 0)
        if action == "reserve":
            if self.limit is not None and self.reserved + amount > self.limit:
                return _Response({"ok": False, "available": False})
            self.reserved += amount
            self.peak = max(self.peak, self.reserved)
        else:
            self.reserved = max(0, self.reserved - amount)
        return _Response({"ok": True, "reserved": self.reserved})


class _Response:
    def __init__(self, payload) -> None:
        self._body = json.dumps(payload).encode("utf-8")
        self.status = 200

    def read(self, limit: int = -1) -> bytes:
        if limit is None or limit < 0:
            data, self._body = self._body, b""
            return data
        data, self._body = self._body[:limit], self._body[limit:]
        return data

    def getcode(self) -> int:
        return 200

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False


def _make_runtime_env(
    tmp_path: Path,
    *,
    station_id: str = STATION_ID,
    station_slug: str = STATION_SLUG,
    platform_mode: bool = True,
    icecast_mount: str | None = None,
    **overrides,
):
    if icecast_mount is None:
        icecast_mount = f"/s-{station_id}.mp3" if station_id else "/radio.mp3"
    kwargs = dict(
        db_path=tmp_path / "app.db",
        music_dir=tmp_path / "music",
        cover_dir=tmp_path / "covers",
        playlist_cover_dir=tmp_path / "covers" / "playlists",
        engine_dir=tmp_path / "run",
        engine_queue_file=tmp_path / "run" / "engine-queue.txt",
        engine_socket=tmp_path / "run" / "liquidsoap.sock",
        queue_link_dir=tmp_path / "run" / "queue",
        encoder_file=tmp_path / "etc" / "encoder.liq",
        station_file=tmp_path / "etc" / "station.liq",
        internal_token="test-internal-token",
        public_base_url="https://vanilladream.duckdns.org",
        public_origins=(
            "https://radio.example.test",
            "https://reserve.example.test",
            "https://vanilladream.duckdns.org",
        ),
        backend_url="http://127.0.0.1:8100",
        icecast_stats_url="http://127.0.0.1:8101/status-json.xsl",
        icecast_admin_user="admin",
        icecast_admin_password="icecast-secret",
        secure_cookies=False,
        scheduler_tick=3600.0,
        frontend_dist=tmp_path / "frontend",
        log_dir=tmp_path / "logs",
        min_free_bytes=0,
        scheduler_enabled=False,
        lfdr_api_url="",
        station_id=station_id,
        station_slug=station_slug,
        platform_mode=platform_mode,
        platform_internal_token=PLATFORM_TOKEN,
        icecast_mount=icecast_mount,
        platform_base_url="",
    )
    kwargs.update(overrides)
    settings = Settings(**kwargs)
    settings.encoder_file.parent.mkdir(parents=True, exist_ok=True)
    settings.encoder_file.write_text("encoder_bitrate = 128\n", encoding="utf-8")
    settings.station_file.write_text(
        'station_name = "Vanilla Dream Radio"\n'
        'station_description = ""\n'
        'station_genre = ""\n',
        encoding="utf-8",
    )
    clock = _Clock()
    engine = FakeEngine()
    icecast = FakeIcecast()
    runner = FakeRunner()
    station = StationController(
        settings,
        clock,
        engine=engine,
        icecast=icecast,
        runner=runner,
        audio_probe=lambda *_: None,
        engine_lifecycle=LocalEngineLifecycle(settings, runner),
    )
    app = create_app(
        settings=settings,
        clock=clock,
        station=station,
        engine=engine,
        icecast=icecast,
    )
    return SimpleNamespace(
        settings=settings,
        app=app,
        clock=clock,
        engine=engine,
        icecast=icecast,
        station=station,
        runner=runner,
    )


@contextmanager
def _platform_client(tmp_path: Path, **kwargs):
    runtime = _make_runtime_env(tmp_path, **kwargs)
    with TestClient(runtime.app) as client:
        runtime.client = client
        runtime.settings = runtime.app.state.settings
        yield runtime


@pytest.fixture(autouse=True)
def _clean_randomness(monkeypatch):
    randomness.reset_state()
    monkeypatch.setattr(randomness, "_schedule_refill", lambda *_a, **_k: None)
    yield
    randomness.reset_state()


# ---------------------------------------------------------------------------
# Configuration and isolation
# ---------------------------------------------------------------------------


def test_from_env_legacy_defaults_and_platform_station_layout(monkeypatch, tmp_path):
    env_names = (
        "VD_STATION_ID",
        "VD_STATION_SLUG",
        "VD_STATION_DIR",
        "VD_PLATFORM_MODE",
        "VD_PLATFORM_INTERNAL_TOKEN",
        "VD_PLATFORM_BASE_URL",
        "VD_PLATFORM_QRNG_URL",
        "VD_PLATFORM_DISK_URL",
        "VD_ICECAST_MOUNT",
        "VD_ENGINE_UNIT",
        "VD_API_UNIT",
        "VD_DB_PATH",
        "VD_MUSIC_DIR",
        "VD_COVER_DIR",
        "VD_ENGINE_DIR",
        "VD_ENCODER_FILE",
        "VD_STATION_FILE",
        "VD_LOG_DIR",
        "VD_PENDING_DIR",
        "VD_EXPORT_DIR",
        "VD_PLAYLIST_COVER_DIR",
        "VD_ENGINE_QUEUE_FILE",
        "VD_ENGINE_SOCKET",
        "VD_QUEUE_LINK_DIR",
    )
    for name in env_names:
        monkeypatch.delenv(name, raising=False)
    legacy = Settings.from_env()
    assert legacy.platform_mode is False
    assert legacy.station_id == ""
    assert legacy.station_slug == ""
    assert legacy.station_dir is None
    assert legacy.engine_unit == UNIT_LIQUIDSOAP
    assert legacy.api_unit == UNIT_API
    assert legacy.icecast_mount == "/radio.mp3"
    assert legacy.platform_qrng_url == ""

    station_dir = tmp_path / "stations" / STATION_ID
    monkeypatch.setenv("VD_STATION_ID", STATION_ID)
    monkeypatch.setenv("VD_STATION_SLUG", STATION_SLUG)
    monkeypatch.setenv("VD_STATION_DIR", str(station_dir))
    monkeypatch.setenv("VD_PLATFORM_MODE", "1")
    monkeypatch.setenv("VD_PLATFORM_INTERNAL_TOKEN", PLATFORM_TOKEN)
    monkeypatch.setenv("VD_PLATFORM_BASE_URL", "http://127.0.0.1:8100")
    station = Settings.from_env()
    assert station.platform_mode is True
    assert station.station_id == STATION_ID
    assert station.station_slug == STATION_SLUG
    assert station.station_dir == station_dir
    assert station.db_path == station_dir / "app.db"
    assert station.music_dir == station_dir / "music"
    assert station.cover_dir == station_dir / "covers"
    assert station.playlist_cover_dir == station_dir / "covers" / "playlists"
    assert station.engine_dir == station_dir / "runtime"
    assert station.engine_queue_file == station_dir / "runtime" / "engine-queue.txt"
    assert station.engine_socket == station_dir / "runtime" / "liquidsoap.sock"
    assert station.queue_link_dir == station_dir / "runtime" / "queue"
    assert station.encoder_file == station_dir / "etc" / "encoder.liq"
    assert station.station_file == station_dir / "etc" / "station.liq"
    assert station.log_dir == station_dir / "logs"
    assert station.pending_dir == station_dir / "music" / ".pending"
    assert station.export_dir == station_dir / "exports"
    assert station.engine_unit == f"vanilla-dream-radio-liquidsoap@{STATION_ID}.service"
    assert station.api_unit == f"vanilla-dream-radio-station@{STATION_ID}.service"
    # Mount default remains legacy /radio.mp3 until gateway provisions it.
    assert station.icecast_mount == "/radio.mp3"
    assert station.platform_internal_token == PLATFORM_TOKEN
    assert station.platform_qrng_url == "http://127.0.0.1:8100/api/internal/platform/qrng"
    assert station.platform_disk_url == (
        "http://127.0.0.1:8100/internal/platform/disk"
    )

    monkeypatch.setenv("VD_PLATFORM_DISK_URL", "http://127.0.0.1:8100/custom/disk")
    assert Settings.from_env().platform_disk_url == (
        "http://127.0.0.1:8100/custom/disk"
    )
    monkeypatch.delenv("VD_PLATFORM_DISK_URL")
    monkeypatch.setenv("VD_ICECAST_MOUNT", f"/s-{STATION_ID}.mp3")
    monkeypatch.setenv("VD_ENGINE_UNIT", "vanilla-dream-radio-liquidsoap-e2e.service")
    monkeypatch.setenv("VD_API_UNIT", "vanilla-dream-radio-api-e2e.service")
    overridden = Settings.from_env()
    assert overridden.icecast_mount == f"/s-{STATION_ID}.mp3"
    assert overridden.engine_unit == "vanilla-dream-radio-liquidsoap-e2e.service"
    assert overridden.api_unit == "vanilla-dream-radio-api-e2e.service"


def test_two_station_directories_and_units_are_isolated(tmp_path):
    first = _make_runtime_env(
        tmp_path / "stations" / "st_one", station_id="st_one", station_slug="one"
    )
    second = _make_runtime_env(
        tmp_path / "stations" / "st_two", station_id="st_two", station_slug="two"
    )
    assert first.settings.db_path != second.settings.db_path
    assert first.settings.music_dir != second.settings.music_dir
    assert first.settings.cover_dir != second.settings.cover_dir
    assert first.settings.engine_socket != second.settings.engine_socket
    assert first.settings.queue_link_dir != second.settings.queue_link_dir
    assert first.settings.engine_unit != second.settings.engine_unit
    assert first.settings.api_unit != second.settings.api_unit
    assert first.settings.icecast_mount != second.settings.icecast_mount
    assert _stream_url(first.settings) == "http://127.0.0.1:8101/s-st_one.mp3"


# ---------------------------------------------------------------------------
# Gateway auth bridge
# ---------------------------------------------------------------------------


def test_platform_token_authenticates_admin_and_bypasses_csrf_only_with_valid_token(
    tmp_path,
):
    with _platform_client(tmp_path) as env:
        assert env.client.get("/api/admin/settings").status_code == 401
        wrong = env.client.get(
            "/api/admin/settings", headers={"X-VD-Platform-Token": "wrong"}
        )
        assert wrong.status_code == 401
        internal = env.client.get(
            "/api/admin/settings",
            headers={"X-Internal-Token": "test-internal-token"},
        )
        assert internal.status_code == 401
        ok = env.client.get("/api/admin/settings", headers=PLATFORM_HEADERS)
        assert ok.status_code == 200, ok.text
        me = env.client.get("/api/auth/me", headers=PLATFORM_HEADERS)
        assert me.json()["authenticated"] is True
        # Mutation succeeds without a station-local CSRF header.
        created = env.client.post(
            "/api/admin/playlists",
            json={"name": "Платформенный плейлист"},
            headers=PLATFORM_HEADERS,
        )
        assert created.status_code == 201, created.text
        # The same request still needs normal CSRF without the platform token.
        assert (
            env.client.post("/api/admin/playlists", json={"name": "Без CSRF"}).status_code
            == 401
        )


def test_platform_token_rejected_when_platform_mode_is_disabled(tmp_path):
    with _platform_client(tmp_path, platform_mode=False) as env:
        response = env.client.get("/api/admin/settings", headers=PLATFORM_HEADERS)
        assert response.status_code == 401
        assert env.client.get("/api/admin/settings").status_code == 401


def test_single_admin_cookie_and_csrf_still_work_in_platform_mode(tmp_path):
    with _platform_client(tmp_path) as env:
        conn = db.open_db(env.settings)
        try:
            auth.set_admin_password(conn, "correct-horse-9", env.clock.now())
            conn.commit()
        finally:
            conn.close()
        login = env.client.post(
            "/api/auth/login", json={"password": "correct-horse-9"}
        )
        assert login.status_code == 200, login.text
        assert env.client.get("/api/admin/settings").status_code == 200
        no_csrf = env.client.post("/api/admin/playlists", json={"name": "No CSRF"})
        assert no_csrf.status_code == 403
        csrf = login.json()["csrf_token"]
        ok = env.client.post(
            "/api/admin/playlists",
            json={"name": "With CSRF"},
            headers={"X-CSRF-Token": csrf},
        )
        assert ok.status_code == 201


# ---------------------------------------------------------------------------
# Effective settings and ANU generation
# ---------------------------------------------------------------------------


def _db_state(env) -> dict:
    conn = db.open_db(env.settings)
    try:
        playlists = [
            dict(row)
            for row in conn.execute(
                "SELECT id, shuffle, repeat_mode, updated_at FROM playlists ORDER BY id"
            ).fetchall()
        ]
        queue = [
            dict(row)
            for row in conn.execute(
                "SELECT id, seq, state, track_id, source_ref, manual "
                "FROM queue_positions ORDER BY seq, id"
            ).fetchall()
        ]
        playback = [
            dict(row)
            for row in conn.execute(
                "SELECT position_id, track_id, source_ref, started_at "
                "FROM playback_state WHERE singleton = 1"
            ).fetchall()
        ]
        return {
            "playlists": playlists,
            "queue": queue,
            "playback": playback,
            "selected_playlist_id": db.get_setting(conn, "selected_playlist_id"),
            "playback_mode": db.get_setting(conn, "playback_mode"),
            "bitrate": db.get_setting(conn, "bitrate"),
            "timezone": db.get_setting(conn, "timezone"),
            "default_transition": db.get_setting(conn, "default_transition"),
        }
    finally:
        conn.close()


def test_effective_settings_applies_values_without_touching_queue_or_shuffle(
    tmp_path,
):
    with _platform_client(tmp_path) as env:
        env.client.headers.update(PLATFORM_HEADERS)
        tracks = [
            upload_and_get(
                env.client,
                write_mp3(tmp_path / f"track-{index}.mp3", title=f"Track {index}"),
            )
            for index in range(3)
        ]
        playlist = make_playlist(
            env.client,
            "Активный плейлист",
            [track["id"] for track in tracks],
            shuffle=True,
            repeat_mode="all",
        )
        played = env.client.post(
            f"/api/admin/playlists/{playlist['id']}/play", json={"mode": "now", "state_revision": live_revision(env.client)}
        )
        assert played.status_code == 200, played.text
        before = _db_state(env)
        assert before["playlists"]
        restarts_before = [
            call for call in env.runner.calls if len(call) >= 2 and call[-2] == "restart"
        ]

        response = env.client.post(
            "/api/internal/platform/effective-settings",
            json={
                "bitrate": 192,
                "timezone": "Europe/Moscow",
                "default_transition": "immediate",
                "anu": {"mode": "own", "key": "key-one"},
            },
        )
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["ok"] is True
        assert body["applied"]["bitrate"] == 192
        assert body["applied"]["timezone"] == "Europe/Moscow"
        assert body["applied"]["default_transition"] == "immediate"
        assert body["applied"]["anu"]["configured"] is True
        assert body["applied"]["anu"]["mode"] == "own"
        assert "key-one" not in response.text
        assert set(body["changed"]) >= {"bitrate", "timezone", "default_transition", "anu"}
        assert body["restart_required"] is True
        assert body["engine_restarted"] is False
        assert body["status"]["desired"] == "playing"
        assert env.settings.encoder_file.read_text(encoding="utf-8") == (
            "encoder_bitrate = 192\n"
        )
        restarts_after = [
            call for call in env.runner.calls if len(call) >= 2 and call[-2] == "restart"
        ]
        assert restarts_after == restarts_before
        after = _db_state(env)
        for key in (
            "playlists",
            "queue",
            "playback",
            "selected_playlist_id",
            "playback_mode",
        ):
            assert after[key] == before[key], key
        assert after["bitrate"] == "192"
        assert after["timezone"] == "Europe/Moscow"
        assert after["default_transition"] == "immediate"
        marker_one = env.app.state.settings.anu_api_key
        assert marker_one.startswith("platform-own:")
        assert "key-one" not in marker_one
        with randomness._LOCK:
            anu = randomness._BUFFERS[randomness.SOURCE_ANU]
            assert anu.configured is True
            assert anu.key_digest == randomness._digest(marker_one)
            first_generation = anu.generation

        # Re-applying the same effective values is idempotent for the restore
        # marker and does not invalidate the entropy generation.
        again = env.client.post(
            "/api/internal/platform/effective-settings",
            json={
                "bitrate": "192",
                "timezone": "Europe/Moscow",
                "default_transition": "immediate",
                "anu": {"mode": "own", "key": "key-one"},
            },
        )
        assert again.status_code == 200, again.text
        assert again.json()["changed"] == []
        assert again.json()["restart_required"] is True
        assert again.json()["applied"]["anu"]["configured"] is True
        with randomness._LOCK:
            assert randomness._BUFFERS[randomness.SOURCE_ANU].generation == first_generation

        # Ordinary admin station-side engine restart is closed in platform
        # mode; the internal bitrate restart path still clears the marker.
        denied_restart = env.client.post("/api/admin/station/restart")
        assert denied_restart.status_code == 403, denied_restart.text
        conn = db.open_db(env.settings)
        try:
            assert env.station.restart_for_settings(conn, env.clock.now()) is True
        finally:
            conn.close()
        assert env.client.get("/api/admin/station/status").json()["desired"] == "playing"

        # Invalid timezone is atomic: no bitrate/config change is half-applied.
        encoder_before = env.settings.encoder_file.read_text(encoding="utf-8")
        invalid = env.client.post(
            "/api/internal/platform/effective-settings",
            json={"bitrate": 320, "timezone": "Not/AZone"},
        )
        assert invalid.status_code == 422
        assert invalid.json()["detail"]["code"] == "invalid_timezone"
        assert env.settings.encoder_file.read_text(encoding="utf-8") == encoder_before
        assert _db_state(env)["bitrate"] == "192"


def test_effective_settings_inheritance_updates_bitrate_and_clears_anu_on_demand(
    tmp_path,
):
    with _platform_client(tmp_path) as env:
        env.client.headers.update(PLATFORM_HEADERS)
        # Own key replaced by inherited platform key (gateway supplies the
        # effective key), then by an explicit empty effective key.
        first = env.client.post(
            "/api/internal/platform/effective-settings",
            json={"bitrate": 192, "anu": {"mode": "own", "key": "own-key"}},
        )
        assert first.status_code == 200, first.text
        assert first.json()["restart_required"] is False  # stopped: next start applies it

        inherited = env.client.post(
            "/api/internal/station/effective-settings",
            json={"bitrate": 160, "anu": {"mode": "inherit", "key": "global-key"}},
        )
        assert inherited.status_code == 200, inherited.text
        assert inherited.json()["applied"]["bitrate"] == 160
        assert inherited.json()["applied"]["anu"]["configured"] is True
        inherited_marker = env.app.state.settings.anu_api_key
        assert inherited_marker.startswith("platform-shared:")
        assert "global-key" not in inherited_marker
        assert "global-key" not in inherited.text
        with randomness._LOCK:
            buf = randomness._BUFFERS[randomness.SOURCE_ANU]
            assert buf.key_digest == randomness._digest(inherited_marker)

        cleared = env.client.post(
            "/api/internal/platform/effective-settings",
            json={"anu": {"mode": "inherit"}},
        )
        assert cleared.status_code == 200, cleared.text
        assert cleared.json()["applied"]["anu"]["configured"] is False
        assert env.app.state.settings.anu_api_key == ""
        with randomness._LOCK:
            buf = randomness._BUFFERS[randomness.SOURCE_ANU]
            assert buf.key_digest == b""
            assert buf.data == bytearray()
        assert env.settings.encoder_file.read_text(encoding="utf-8") == (
            "encoder_bitrate = 160\n"
        )


def test_effective_settings_writes_include_files_in_place_without_temp_or_rename(
    tmp_path, monkeypatch
):
    import os
    import tempfile

    with _platform_client(tmp_path) as env:
        env.client.headers.update(PLATFORM_HEADERS)
        encoder = env.settings.encoder_file
        station = env.settings.station_file
        parent = encoder.parent
        os.chmod(encoder, 0o660)
        os.chmod(station, 0o660)
        encoder_inode = encoder.stat().st_ino
        station_inode = station.stat().st_ino
        # 0750 root:station-group in production gives the station no directory
        # write; emulate the no-write directory (0550) so temp/rename fails.
        os.chmod(parent, 0o550)
        try:
            def forbid_temp_or_rename(*_args, **_kwargs):
                raise AssertionError("encoder/station include write used temp/rename")

            monkeypatch.setattr(tempfile, "mkstemp", forbid_temp_or_rename)
            monkeypatch.setattr(os, "replace", forbid_temp_or_rename)
            response = env.client.post(
                "/api/internal/platform/effective-settings",
                json={
                    "bitrate": 192,
                    "name": "Новое имя",
                    "description": "Описание",
                    "genre": "Jazz",
                },
            )
            assert response.status_code == 200, response.text
            assert encoder.read_text(encoding="utf-8") == "encoder_bitrate = 192\n"
            assert station.read_text(encoding="utf-8") == (
                'station_name = "Новое имя"\n'
                'station_description = "Описание"\n'
                'station_genre = "Jazz"\n'
            )
            # In-place write preserves the file identity and mode.
            assert encoder.stat().st_ino == encoder_inode
            assert station.stat().st_ino == station_inode
            assert stat.S_IMODE(encoder.stat().st_mode) == 0o660
            assert stat.S_IMODE(station.stat().st_mode) == 0o660
            assert sorted(path.name for path in parent.iterdir()) == [
                "encoder.liq",
                "station.liq",
            ]
            os.chmod(parent, 0o750)

            # Missing include file is an error, not silently created.
            encoder.unlink()
            missing = env.client.post(
                "/api/internal/platform/effective-settings",
                json={"bitrate": 160},
            )
            assert missing.status_code == 500, missing.text
            assert missing.json()["detail"]["code"] == "engine_config_write_failed"
            assert not encoder.exists()

            # Symlink target is rejected and never followed/overwritten.
            outside = tmp_path / "outside.liq"
            outside.write_text("keep\n", encoding="utf-8")
            encoder.symlink_to(outside)
            linked = env.client.post(
                "/api/internal/platform/effective-settings",
                json={"bitrate": 128},
            )
            assert linked.status_code == 500, linked.text
            assert linked.json()["detail"]["code"] == "engine_config_write_failed"
            assert outside.read_text(encoding="utf-8") == "keep\n"
        finally:
            os.chmod(parent, 0o750)


def test_effective_settings_validates_all_fields_before_applying(tmp_path):
    with _platform_client(tmp_path) as env:
        for body in (
            {"bitrate": 123},
            {"default_transition": "crossfade"},
            {"anu_mode": "unknown"},
            {"anu": {"mode": "own", "key": "x" * 513}},
        ):
            response = env.client.post(
                "/api/internal/platform/effective-settings",
                json=body,
                headers=PLATFORM_HEADERS,
            )
            assert response.status_code == 422, (body, response.text)
        assert env.client.post(
            "/api/internal/platform/effective-settings",
            json={"bitrate": 192},
        ).status_code == 403


# ---------------------------------------------------------------------------
# Platform shared QRNG routing
# ---------------------------------------------------------------------------


def test_platform_qrng_routes_anu_through_shared_endpoint_and_rotates_generation(
    tmp_path, monkeypatch
):
    calls = []
    counter = {"value": 1}

    def fake_urlopen(request, timeout):
        calls.append(
            {
                "url": request.full_url,
                "headers": dict(request.header_items()),
                "body": json.loads((request.data or b"{}").decode("utf-8")),
            }
        )
        value = counter["value"]
        counter["value"] += 1
        return _Response({"data": [value] * randomness.ANU_BLOCK_BYTES})

    monkeypatch.setattr(randomness, "_urlopen", fake_urlopen)
    with _platform_client(
        tmp_path, platform_base_url="http://127.0.0.1:8100"
    ) as env:
        env.client.headers.update(PLATFORM_HEADERS)
        applied = env.client.post(
            "/api/internal/platform/effective-settings",
            json={"anu": {"mode": "own", "key": "station-key-1"}},
        )
        assert applied.status_code == 200, applied.text
        assert "station-key-1" not in env.settings.db_path.read_bytes().decode(
            "latin-1"
        )
        settings = env.app.state.settings
        assert settings.platform_base_url == "http://127.0.0.1:8100"
        assert settings.platform_qrng_url == (
            "http://127.0.0.1:8100/api/internal/platform/qrng"
        )
        result = randomness.refill_now(
            settings, randomness.SOURCE_ANU, target=1024, max_blocks=1
        )
        assert result["ok"] is True
        assert result["filled"] == randomness.ANU_BLOCK_BYTES
        assert calls, "station must request ANU bytes from the platform"
        call = calls[-1]
        assert call["url"] == settings.platform_qrng_url
        lowered_headers = {key.lower(): value for key, value in call["headers"].items()}
        assert lowered_headers.get("x-vd-platform-token") == PLATFORM_TOKEN
        assert call["body"]["length"] == randomness.ANU_BLOCK_BYTES
        assert call["body"]["station_id"] == STATION_ID
        assert "key" not in call["body"]
        assert "api_key" not in call["body"]
        assert "key_digest" not in call["body"]
        assert "station-key-1" not in json.dumps(call, ensure_ascii=False)
        # No local standalone quota counter may be consumed in platform mode.
        assert not (tmp_path / randomness.QUOTA_FILE_NAME).exists()
        marker_one = settings.anu_api_key
        assert marker_one.startswith("platform-own:")
        with randomness._LOCK:
            buf = randomness._BUFFERS[randomness.SOURCE_ANU]
            assert len(buf.data) == randomness.ANU_BLOCK_BYTES
            assert set(buf.data) == {1}
            assert buf.key_digest == randomness._digest(marker_one)
            generation = buf.generation

        # Same key keeps the buffer and generation.
        same = env.client.post(
            "/api/internal/platform/effective-settings",
            json={"anu": {"mode": "own", "key": "station-key-1"}},
        )
        assert same.status_code == 200
        with randomness._LOCK:
            buf = randomness._BUFFERS[randomness.SOURCE_ANU]
            assert len(buf.data) == randomness.ANU_BLOCK_BYTES
            assert buf.generation == generation

        # Rotated effective key invalidates the old bytes and generation.
        rotated = env.client.post(
            "/api/internal/platform/effective-settings",
            json={"anu": {"mode": "own", "key": "station-key-2"}},
        )
        assert rotated.status_code == 200
        assert "anu" in rotated.json()["changed"]
        marker_two = env.app.state.settings.anu_api_key
        assert marker_two != marker_one
        assert "station-key-2" not in marker_two
        assert "station-key-2" not in rotated.text
        assert "station-key-2" not in env.settings.db_path.read_bytes().decode("latin-1")
        with randomness._LOCK:
            buf = randomness._BUFFERS[randomness.SOURCE_ANU]
            assert buf.data == bytearray()
            assert buf.generation == generation + 1
            assert buf.key_digest == randomness._digest(marker_two)
        refilled = randomness.refill_now(
            env.app.state.settings, randomness.SOURCE_ANU, target=1024, max_blocks=1
        )
        assert refilled["ok"] is True
        assert calls[-1]["body"]["station_id"] == STATION_ID
        assert "key" not in calls[-1]["body"]
        assert set(randomness._BUFFERS[randomness.SOURCE_ANU].data) == {2}


def test_platform_qrng_falls_back_to_bytes_endpoint_and_decodes_base64(
    tmp_path, monkeypatch
):
    import base64

    urls = []
    payload_bytes = bytes(range(256)) * 4  # 1024 bytes

    def fake_urlopen(request, timeout):
        urls.append(request.full_url)
        if request.full_url.endswith("/api/internal/platform/qrng"):
            response = _Response({})
            response.status = 404
            return response
        return _Response(
            {
                "ok": True,
                "station_id": STATION_ID,
                "source": "anu",
                "source_label": "ANU Quantum Numbers",
                "length": len(payload_bytes),
                "encoding": "base64",
                "bytes": base64.b64encode(payload_bytes).decode("ascii"),
            }
        )

    monkeypatch.setattr(randomness, "_urlopen", fake_urlopen)
    with _platform_client(
        tmp_path, platform_base_url="http://127.0.0.1:8100"
    ) as env:
        env.client.headers.update(PLATFORM_HEADERS)
        applied = env.client.post(
            "/api/internal/station/effective-settings",
            json={
                "station_id": STATION_ID,
                "anu": {"mode": "own", "key": "rotating-key"},
            },
        )
        assert applied.status_code == 200, applied.text
        result = randomness.refill_now(
            env.app.state.settings, randomness.SOURCE_ANU, target=1024, max_blocks=1
        )
        assert result["ok"] is True
        assert urls == [
            "http://127.0.0.1:8100/api/internal/platform/qrng",
            "http://127.0.0.1:8100/api/internal/platform/qrng/bytes",
        ]
        with randomness._LOCK:
            assert bytes(randomness._BUFFERS[randomness.SOURCE_ANU].data) == payload_bytes


def test_platform_anu_failure_falls_back_to_lfdr_without_using_global_key(
    tmp_path, monkeypatch
):
    platform_calls = []
    lfdr_calls = []

    def fake_urlopen(request, timeout):
        if "8100" in request.full_url:
            platform_calls.append(json.loads((request.data or b"{}").decode("utf-8")))
            raise URLError("platform unavailable")
        lfdr_calls.append(request.full_url)
        return _Response({"qrn": "ab" * randomness.LFDR_BLOCK_BYTES, "length": randomness.LFDR_BLOCK_BYTES})

    monkeypatch.setattr(randomness, "_urlopen", fake_urlopen)
    with _platform_client(
        tmp_path,
        platform_base_url="http://127.0.0.1:8100",
        anu_api_key="global-key",
        lfdr_api_url=LFDR_URL,
    ) as env:
        env.client.headers.update(PLATFORM_HEADERS)
        applied = env.client.post(
            "/api/internal/platform/effective-settings",
            json={"anu": {"mode": "own", "key": "own-key"}},
        )
        assert applied.status_code == 200, applied.text
        settings = env.app.state.settings
        assert settings.anu_api_key.startswith("platform-own:")
        assert "own-key" not in settings.anu_api_key
        assert "global-key" not in settings.anu_api_key
        conn = db.open_db(env.settings)
        try:
            stored_values = [row["value"] for row in conn.execute(
                "SELECT value FROM settings"
            ).fetchall()]
        finally:
            conn.close()
        assert all("own-key" not in value for value in stored_values)
        assert all("global-key" not in value for value in stored_values)

        anu = randomness.refill_now(
            settings, randomness.SOURCE_ANU, target=1024, max_blocks=1
        )
        assert anu["ok"] is False
        lfdr = randomness.refill_now(
            settings, randomness.SOURCE_LFDR, target=1024, max_blocks=1
        )
        assert lfdr["ok"] is True
        assert lfdr_calls
        values = ["a", "b", "c", "d"]
        source = randomness.shuffle_many([values], settings)
        assert source == "lfdr"
        assert sorted(values) == ["a", "b", "c", "d"]
        assert platform_calls
        assert all(call["station_id"] == STATION_ID for call in platform_calls)
        assert all("key" not in call and "api_key" not in call for call in platform_calls)
        assert all("global-key" not in json.dumps(call) for call in platform_calls)
        assert not (tmp_path / randomness.QUOTA_FILE_NAME).exists()


def test_platform_effective_status_payload_applies_metadata_and_shared_anu(
    tmp_path, monkeypatch
):
    calls = []

    def fake_urlopen(request, timeout):
        calls.append(
            {
                "url": request.full_url,
                "headers": {
                    key.lower(): value
                    for key, value in request.header_items()
                },
                "body": json.loads((request.data or b"{}").decode("utf-8")),
            }
        )
        return _Response({"data": [7] * randomness.ANU_BLOCK_BYTES})

    monkeypatch.setattr(randomness, "_urlopen", fake_urlopen)
    with _platform_client(
        tmp_path, platform_base_url="http://127.0.0.1:8100"
    ) as env:
        env.client.headers.update(PLATFORM_HEADERS)
        response = env.client.post(
            "/api/internal/station/effective-settings",
            json={
                "station_id": STATION_ID,
                "slug": "renamed-station",
                "name": "Новое имя",
                "description": "Новое описание",
                "genre": "Jazz",
                "stream_name": "Эфирное имя",
                "stream_name_override": "Эфирное имя",
                "visible": True,
                "bitrate": 160,
                "schedule_timezone": "Asia/Vladivostok",
                "timezone": "Asia/Vladivostok",
                "default_transition": "after_track",
                "transition": "after_track",
                "public_base_url": "https://radio.example.test",
                "public_origins": [
                    "https://radio.example.test",
                    "https://reserve.example.test",
                ],
                "revision": 7,
                "anu": {
                    "mode": "inherit",
                    "configured": True,
                    "has_key": True,
                    "has_own_key": False,
                    "key_masked": "••••••••",
                },
            },
        )
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["applied"]["bitrate"] == 160
        assert body["applied"]["timezone"] == "Asia/Vladivostok"
        assert body["applied"]["anu"]["configured"] is True
        assert body["applied"]["anu"]["mode"] == "inherit"
        assert body["revision"] == 7
        assert body["station"]["slug"] == "renamed-station"
        assert env.app.state.settings.station_slug == "renamed-station"
        assert env.app.state.settings.public_base_url == "https://radio.example.test"
        assert env.settings.station_file.read_text(encoding="utf-8") == (
            'station_name = "Эфирное имя"\n'
            'station_description = "Новое описание"\n'
            'station_genre = "Jazz"\n'
        )
        state = _db_state(env)
        assert state["bitrate"] == "160"
        assert state["timezone"] == "Asia/Vladivostok"
        conn = db.open_db(env.settings)
        try:
            assert db.get_setting(conn, "station_name") == "Новое имя"
            assert db.get_setting(conn, "station_description") == "Новое описание"
            assert db.get_setting(conn, "station_genre") == "Jazz"
        finally:
            conn.close()
        # New canonical slug is served; old slug no longer maps to this station.
        assert (
            env.client.get("/api/public/stations/renamed-station/now-playing").status_code
            == 200
        )
        assert (
            env.client.get(f"/api/public/stations/{STATION_SLUG}/now-playing").status_code
            == 404
        )
        # Status-only ANU is active through the shared gateway: no raw secret
        # is stored/sent, the station identity selects the effective key.
        settings = env.app.state.settings
        assert settings.anu_api_key.startswith("platform-shared:")
        anu = randomness.refill_now(
            settings, randomness.SOURCE_ANU, target=1024, max_blocks=1
        )
        assert anu["ok"] is True
        assert calls
        assert calls[-1]["body"]["station_id"] == STATION_ID
        assert calls[-1]["body"]["length"] == randomness.ANU_BLOCK_BYTES
        assert "key" not in calls[-1]["body"]
        assert "api_key" not in calls[-1]["body"]
        assert calls[-1]["headers"].get("x-vd-station-id") == STATION_ID
        assert calls[-1]["headers"].get("x-vd-platform-token") == PLATFORM_TOKEN

        # A subsequent status push disabling ANU clears the effective setting.
        disabled = env.client.post(
            "/api/internal/station/effective-settings",
            json={"anu": {"mode": "inherit", "configured": False, "has_key": False}},
        )
        assert disabled.status_code == 200, disabled.text
        assert disabled.json()["applied"]["anu"]["configured"] is False
        assert env.app.state.settings.anu_api_key == ""


def test_platform_station_qrng_status_propagates_gateway_fallback_and_quota(
    tmp_path, monkeypatch
):
    quota_exhausted = {
        "provider": "anu",
        "scope": "key",
        "scope_mode": "inherit",
        "per_station": False,
        "shared": True,
        "limit": 100,
        "used": 100,
        "remaining": 0,
        "fill_ratio": 1.0,
        "fill_percent": 100,
        "month": "2026-12",
        "persisted": True,
        "authoritative": True,
        "period": "monthly",
        "period_timezone": "UTC",
        "period_start": "2026-12-01T00:00:00+00:00",
        "reset_at": "2027-01-01T00:00:00+00:00",
    }
    sources = {
        "anu": {
            "source": "anu",
            "label": "ANU Quantum Numbers",
            "configured": True,
            "state": "quota_exhausted",
            "availability": "quota_exhausted",
            "last_error": "quota",
            "last_error_at": "2026-12-18T03:00:00+00:00",
            "last_success_at": "2026-12-17T02:00:00+00:00",
            "last_used_at": "2026-12-18T03:00:00+00:00",
        },
        "lfdr": {
            "source": "lfdr",
            "label": "LfDR",
            "configured": True,
            "state": "connected",
            "availability": "active_connected",
            "last_error": None,
            "last_success_at": "2026-12-18T03:00:00+00:00",
            "last_used_at": "2026-12-18T03:00:00+00:00",
        },
        "local": {
            "source": "local",
            "label": "SystemRandom",
            "configured": True,
            "state": "available",
            "availability": "available",
        },
    }

    def gateway_payload(
        source,
        availability,
        last_error,
        quota,
        *,
        last_used_source,
    ):
        states = {
            "active_connected": "connected",
            "quota_exhausted": "quota_exhausted",
        }
        labels = {
            "anu": "ANU Quantum Numbers",
            "lfdr": "LfDR",
            "local": "SystemRandom",
        }
        current_sources = {
            name: dict(item) for name, item in sources.items()
        }
        current_sources["anu"]["availability"] = availability
        current_sources["anu"]["state"] = states[availability]
        current_sources["anu"]["last_error"] = last_error
        current_sources["anu"]["last_error_at"] = (
            "2026-12-18T03:00:00+00:00" if last_error else None
        )
        return {
            "ok": True,
            "station_id": STATION_ID,
            "source": source,
            "source_label": labels[source],
            "length": 1024,
            "encoding": "base64",
            "bytes": base64.b64encode(b"\x2a" * 1024).decode("ascii"),
            "availability": availability,
            "source_availability": availability,
            "key_status": "connected",
            "state": states[availability],
            "configured": True,
            "has_key": True,
            "quota": quota,
            "sources": current_sources,
            "last_used_source": last_used_source,
            "last_used_source_label": labels[last_used_source],
            "last_used_at": "2026-12-18T03:00:00+00:00",
            "last_used": {
                "source": last_used_source,
                "at": "2026-12-18T03:00:00+00:00",
            },
            "last_error": last_error,
            "last_error_at": (
                "2026-12-18T03:00:00+00:00" if last_error else None
            ),
            "last_check_at": "2026-12-18T03:00:00+00:00",
        }

    current = {
        "payload": gateway_payload(
            "lfdr",
            "quota_exhausted",
            "quota",
            quota_exhausted,
            last_used_source="lfdr",
        )
    }

    def fake_urlopen(request, timeout):
        return _Response(current["payload"])

    monkeypatch.setattr(randomness, "_urlopen", fake_urlopen)
    with _platform_client(
        tmp_path, platform_base_url="http://127.0.0.1:8100"
    ) as env:
        env.client.headers.update(PLATFORM_HEADERS)
        applied = env.client.post(
            "/api/internal/station/effective-settings",
            json={
                "station_id": STATION_ID,
                "anu": {
                    "mode": "inherit",
                    "configured": True,
                    "has_key": True,
                    "key_status": "connected",
                    "state": "quota_exhausted",
                    "availability": "quota_exhausted",
                    "source_availability": "quota_exhausted",
                    "last_used_source": "lfdr",
                    "last_used_source_label": "LfDR",
                    "last_error": "quota",
                    "last_error_at": "2026-12-18T03:00:00+00:00",
                    "quota": quota_exhausted,
                    "sources": sources,
                },
            },
        )
        assert applied.status_code == 200, applied.text
        pushed = applied.json()["qrng"]
        assert pushed["availability"] == "quota_exhausted"
        assert pushed["key_status"] == "connected"
        assert pushed["last_used_source"] == "lfdr"
        assert pushed["last_used_source_label"] == "LfDR"
        assert pushed["quota"]["used"] == 100
        assert pushed["quota"]["limit"] == 100
        assert pushed["quota"]["remaining"] == 0
        assert pushed["quota"]["fill_percent"] == 100
        assert pushed["quota"]["reset_at"] == "2027-01-01T00:00:00+00:00"
        assert pushed["quota"]["scope"] == "key"
        assert pushed["sources"]["anu"]["availability"] == "quota_exhausted"

        settings = env.app.state.settings
        refilled = randomness.refill_now(
            settings, randomness.SOURCE_ANU, target=1024, max_blocks=1
        )
        assert refilled["ok"] is True
        with randomness._LOCK:
            assert randomness._BUFFERS[randomness.SOURCE_ANU].last_success_at is None
        diagnostics = env.client.get(
            "/api/admin/settings/qrng", headers=PLATFORM_HEADERS
        )
        assert diagnostics.status_code == 200, diagnostics.text
        body = diagnostics.json()
        assert body["availability"] == "quota_exhausted"
        assert body["source_availability"] == "quota_exhausted"
        assert body["state"] == "quota_exhausted"
        assert body["key_status"] == "connected"
        assert body["last_used_source"] == "lfdr"
        assert body["last_used_source_label"] == "LfDR"
        assert body["last_used"]["source"] == "lfdr"
        assert body["last_error"]["category"] == "quota"
        assert body["quota"] == quota_exhausted
        assert body["sources"]["anu"]["availability"] == "quota_exhausted"

        # Gateway recovery to ANU clears the stale error and quota snapshot.
        recovered_quota = {
            **quota_exhausted,
            "used": 1,
            "remaining": 99,
            "fill_ratio": 0.01,
            "fill_percent": 1,
        }
        current["payload"] = gateway_payload(
            "anu",
            "active_connected",
            None,
            recovered_quota,
            last_used_source="anu",
        )
        recovered = randomness.refill_now(
            settings, randomness.SOURCE_ANU, target=2048, max_blocks=1
        )
        assert recovered["ok"] is True
        with randomness._LOCK:
            assert randomness._BUFFERS[randomness.SOURCE_ANU].last_success_at is not None
        diagnostics = env.client.get(
            "/api/admin/settings/qrng", headers=PLATFORM_HEADERS
        )
        assert diagnostics.status_code == 200, diagnostics.text
        body = diagnostics.json()
        assert body["availability"] == "active_connected"
        assert body["source_availability"] == "active_connected"
        assert body["state"] == "connected"
        assert body["key_status"] == "connected"
        assert body["last_used_source"] == "anu"
        assert body["last_used_source_label"] == "ANU Quantum Numbers"
        assert body["last_error"]["category"] is None
        assert body["quota"]["used"] == 1
        assert body["quota"]["limit"] == 100
        assert body["quota"]["remaining"] == 99
        assert body["quota"]["fill_percent"] == 1
        assert body["quota"]["reset_at"] == "2027-01-01T00:00:00+00:00"
        assert body["sources"]["anu"]["availability"] == "active_connected"


def test_platform_without_qrng_endpoint_and_missing_sources_uses_local(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(randomness, "_urlopen", lambda *_a, **_k: (_ for _ in ()).throw(AssertionError("no external call")))
    with _platform_client(
        tmp_path,
        platform_base_url="",
        platform_qrng_url="",
        anu_api_key="only-key",
        lfdr_api_url="",
    ) as env:
        env.client.headers.update(PLATFORM_HEADERS)
        applied = env.client.post(
            "/api/internal/platform/effective-settings",
            json={"anu": {"mode": "own", "key": "only-key"}},
        )
        assert applied.status_code == 200, applied.text
        settings = env.app.state.settings
        status = randomness.status(settings)
        assert status["sources"]["anu"]["configured"] is False
        values = [1, 2, 3, 4]
        source = randomness.shuffle_many([values], settings)
        assert source == "local"
        assert sorted(values) == [1, 2, 3, 4]
        assert status["quota"]["scope"] == "platform"


# ---------------------------------------------------------------------------
# Mount isolation, units and station services
# ---------------------------------------------------------------------------


def test_icecast_stats_are_strictly_scoped_to_station_mount(tmp_path):
    payload = {
        "icestats": {
            "source": [
                {
                    "listenurl": "http://localhost:8101/s-other.mp3",
                    "listeners": 9,
                    "bitrate": 128,
                },
                {
                    "listenurl": f"http://localhost:8101/s-{STATION_ID}.mp3",
                    "listeners": 2,
                    "bitrate": 192,
                    "title": "Своя станция",
                },
            ]
        }
    }
    stats = IcecastClient._parse(payload, f"/s-{STATION_ID}.mp3")
    assert stats["mount_present"] is True
    assert stats["listeners"] == 2
    assert stats["bitrate"] == 192
    assert stats["title"] == "Своя станция"
    # Absent own mount never falls back to the first foreign source.
    foreign_only = {
        "icestats": {
            "source": {
                "listenurl": "http://localhost:8101/s-other.mp3",
                "listeners": 9,
                "bitrate": 128,
            }
        }
    }
    absent = IcecastClient._parse(foreign_only, f"/s-{STATION_ID}.mp3")
    assert absent["available"] is True
    assert absent["mount_present"] is False
    assert absent["listeners"] == 0
    assert absent["bitrate"] is None

    settings = _make_runtime_env(tmp_path).settings
    client = IcecastClient(settings, fetcher=lambda *_args: payload, ttl=0.0)
    assert client.stats()["listeners"] == 2
    client.settings = dataclasses.replace(settings, icecast_mount="/s-missing.mp3")
    assert client.stats()["mount_present"] is False


def test_station_status_services_and_systemctl_use_station_units_and_mount(tmp_path):
    with _platform_client(tmp_path) as env:
        env.client.headers.update(PLATFORM_HEADERS)
        track = upload_and_get(
            env.client, write_mp3(tmp_path / "unit-track.mp3", title="Unit")
        )
        assert track["id"]
        started = env.client.post("/api/admin/station/start")
        assert started.status_code == 200, started.text
        status = started.json()
        assert status["unit"] == f"vanilla-dream-radio-liquidsoap@{STATION_ID}.service"
        assert status["api_unit"] == f"vanilla-dream-radio-station@{STATION_ID}.service"
        assert status["icecast_mount"] == f"/s-{STATION_ID}.mp3"
        assert any(
            call[-2:] == [
                "start",
                f"vanilla-dream-radio-liquidsoap@{STATION_ID}.service",
            ]
            for call in env.runner.calls
        )
        services = {
            item["id"]: item for item in env.client.get("/api/admin/services").json()["services"]
        }
        assert services["api"]["unit"] == f"vanilla-dream-radio-station@{STATION_ID}.service"
        assert (
            services["liquidsoap"]["unit"]
            == f"vanilla-dream-radio-liquidsoap@{STATION_ID}.service"
        )
        health = env.client.get("/api/internal/platform/health").json()
        assert health["ok"] is True
        assert health["status"] == "ok"
        assert health["station"]["id"] == STATION_ID
        assert health["station"]["slug"] == STATION_SLUG
        assert health["station"]["mount"] == f"/s-{STATION_ID}.mp3"
        assert health["state"] in {"starting", "off", "no_music", "on_air", "error"}


def test_platform_health_and_effective_endpoints_require_service_token(tmp_path):
    with _platform_client(tmp_path) as env:
        env.client.headers.update(PLATFORM_HEADERS)
        assert env.client.get("/api/internal/platform/health").status_code == 200
        aliased = env.client.post(
            "/api/internal/station/effective-settings",
            json={"timezone": "Europe/Moscow"},
        )
        assert aliased.status_code == 200, aliased.text
        for path in (
            "/api/internal/platform/health",
            "/api/internal/platform/effective-settings",
        ):
            env.client.headers.pop("X-VD-Platform-Token", None)
            method = env.client.get if path.endswith("health") else env.client.post
            kwargs = {} if path.endswith("health") else {"json": {"bitrate": 192}}
            missing = method(path, **kwargs)
            assert missing.status_code == 403
            wrong = method(path, headers={"X-VD-Platform-Token": "nope"}, **kwargs)
            assert wrong.status_code == 403


def test_per_station_token_scopes_auth_internal_and_qrng(tmp_path, monkeypatch):
    station_token = "station-specific-platform-token"
    station_headers = {"X-VD-Platform-Token": station_token}
    calls = []

    def fake_urlopen(request, timeout):
        calls.append(
            {
                "headers": {key.lower(): value for key, value in request.header_items()},
                "body": json.loads((request.data or b"{}").decode("utf-8")),
            }
        )
        return _Response({"data": [3] * randomness.ANU_BLOCK_BYTES})

    monkeypatch.setattr(randomness, "_urlopen", fake_urlopen)
    with _platform_client(
        tmp_path,
        platform_base_url="http://127.0.0.1:8100",
        platform_internal_token=station_token,
    ) as env:
        assert (
            env.client.get("/api/admin/settings", headers=station_headers).status_code
            == 200
        )
        assert (
            env.client.get("/api/admin/settings", headers=PLATFORM_HEADERS).status_code
            == 401
        )
        assert (
            env.client.get(
                "/api/internal/platform/health", headers=station_headers
            ).status_code
            == 200
        )
        assert (
            env.client.get(
                "/api/internal/platform/health", headers=PLATFORM_HEADERS
            ).status_code
            == 403
        )
        mismatch = env.client.post(
            "/api/internal/platform/effective-settings",
            json={"station_id": "st_other_station", "bitrate": 192},
            headers=station_headers,
        )
        assert mismatch.status_code == 403
        applied = env.client.post(
            "/api/internal/platform/effective-settings",
            json={
                "station_id": STATION_ID,
                "anu": {"mode": "own", "key": "station-owned-secret"},
            },
            headers=station_headers,
        )
        assert applied.status_code == 200, applied.text
        assert "station-owned-secret" not in applied.text
        settings = env.app.state.settings
        assert settings.anu_api_key.startswith("platform-own:")
        assert "station-owned-secret" not in settings.anu_api_key
        result = randomness.refill_now(
            settings, randomness.SOURCE_ANU, target=1024, max_blocks=1
        )
        assert result["ok"] is True
        assert calls
        assert calls[-1]["headers"]["x-vd-platform-token"] == station_token
        assert "key" not in calls[-1]["body"]
        assert "api_key" not in calls[-1]["body"]
        assert "station-owned-secret" not in json.dumps(calls[-1])
        assert not (tmp_path / randomness.QUOTA_FILE_NAME).exists()


def test_platform_startup_drops_legacy_raw_effective_anu_key(tmp_path):
    runtime = _make_runtime_env(
        tmp_path,
        platform_base_url="http://127.0.0.1:8100",
        anu_api_key="legacy-env-secret",
    )
    db.init_db(runtime.settings)
    conn = db.open_db(runtime.settings)
    try:
        db.set_setting(conn, "_platform_effective_anu_applied", "1")
        db.set_setting(conn, "_platform_effective_anu_key", "legacy-db-global-secret")
        conn.commit()
    finally:
        conn.close()
    with TestClient(runtime.app) as client:
        settings = runtime.app.state.settings
        assert settings.anu_api_key == ""
        with randomness._LOCK:
            anu_buffer = randomness._BUFFERS[randomness.SOURCE_ANU]
            assert anu_buffer.key_digest == b""
            assert anu_buffer.data == bytearray()
        assert randomness.status(settings)["sources"]["anu"]["configured"] is False
        conn = db.open_db(settings)
        try:
            assert db.get_setting(conn, "_platform_effective_anu_key", "") == ""
            assert db.get_setting(conn, "_platform_effective_anu_applied", "") == "0"
            values = [row["value"] for row in conn.execute(
                "SELECT value FROM settings"
            ).fetchall()]
            assert all("legacy-db-global-secret" not in value for value in values)
            assert all("legacy-env-secret" not in value for value in values)
        finally:
            conn.close()
        assert client.get("/api/public/now-playing").status_code == 200


def test_platform_disk_reservation_hooks_upload_and_releases(tmp_path, monkeypatch):
    ledger = _DiskLedger(limit=10_000_000)
    monkeypatch.setattr(media, "_platform_urlopen", ledger)
    with _platform_client(
        tmp_path, platform_base_url="http://127.0.0.1:8100"
    ) as env:
        env.client.headers.update(PLATFORM_HEADERS)
        track = upload_and_get(
            env.client, write_mp3(tmp_path / "disk-track.mp3", title="Disk")
        )
        assert track["size"] > 0
        assert ledger.calls
        reserve_calls = [call for call in ledger.calls if call["action"] == "reserve"]
        release_calls = [call for call in ledger.calls if call["action"] == "release"]
        assert reserve_calls and release_calls
        assert all(
            set(call["payload"]) == {"station_id", "bytes"}
            and call["payload"]["station_id"] == STATION_ID
            for call in ledger.calls
        )
        assert all(
            call["headers"]["x-vd-platform-token"] == PLATFORM_TOKEN
            for call in ledger.calls
        )
        assert all(
            call["url"]
            in {
                "http://127.0.0.1:8100/internal/platform/disk/reserve",
                "http://127.0.0.1:8100/internal/platform/disk/release",
                "http://127.0.0.1:8100/internal/platform/disk/reset",
            }
            for call in ledger.calls
        )
        assert ledger.peak > 0
        assert ledger.reserved == 0
        assert media.reserved_bytes(env.settings.music_dir) == 0
        assert media.reserved_bytes(env.settings.pending_dir) == 0


def test_platform_disk_reservation_fails_closed_when_unavailable(
    tmp_path, monkeypatch
):
    ledger = _DiskLedger(fail=True)
    monkeypatch.setattr(media, "_platform_urlopen", ledger)
    with _platform_client(
        tmp_path, platform_base_url="http://127.0.0.1:8100"
    ) as env:
        env.client.headers.update(PLATFORM_HEADERS)
        payload = write_mp3(tmp_path / "fail.mp3", title="Fail").read_bytes()
        response = upload_bytes(env.client, "fail.mp3", payload, expect=None)
        assert response.status_code == 507, response.text
        assert response.json()["detail"]["code"] == "platform_disk_unavailable"
        assert ledger.calls
        assert media.reserved_bytes(env.settings.pending_dir) == 0


def test_platform_disk_reservation_denial_and_export_cancel_release(
    tmp_path, monkeypatch
):
    denied_ledger = _DiskLedger(limit=1)
    monkeypatch.setattr(media, "_platform_urlopen", denied_ledger)
    with _platform_client(
        tmp_path / "denied", platform_base_url="http://127.0.0.1:8100"
    ) as env:
        env.client.headers.update(PLATFORM_HEADERS)
        payload = write_mp3(tmp_path / "denied-source.mp3", title="Denied").read_bytes()
        response = upload_bytes(env.client, "denied.mp3", payload, expect=None)
        assert response.status_code == 507, response.text
        assert response.json()["detail"]["code"] == "not_enough_space"
        assert denied_ledger.reserved == 0

    ledger = _DiskLedger(limit=100_000_000)
    monkeypatch.setattr(media, "_platform_urlopen", ledger)
    with _platform_client(
        tmp_path / "export", platform_base_url="http://127.0.0.1:8100"
    ) as env:
        env.client.headers.update(PLATFORM_HEADERS)
        track = upload_and_get(
            env.client, write_mp3(tmp_path / "export-source.mp3", title="Export")
        )
        settings = dataclasses.replace(env.app.state.settings, export_reserve_bytes=0)
        conn = db.open_db(settings)
        try:
            status, payload = exports.create_export(
                conn,
                settings,
                {
                    "scope": "tracks",
                    "ids": [track["id"]],
                    "format": "zip",
                    "metadata": "original",
                },
                env.clock.now(),
            )
            assert status == 202
            assert ledger.reserved > 0
            exports.cancel_job(
                conn, settings, payload["job"]["id"], env.clock.now()
            )
            assert ledger.reserved == 0
        finally:
            conn.close()
        assert any(call["action"] == "release" for call in ledger.calls)


def test_space_reservation_releases_platform_claim_on_error(tmp_path, monkeypatch):
    ledger = _DiskLedger(limit=1_000_000)
    monkeypatch.setattr(media, "_platform_urlopen", ledger)
    with _platform_client(
        tmp_path, platform_base_url="http://127.0.0.1:8100"
    ) as env:
        try:
            with media.reserve_space(
                env.settings.music_dir, settings=env.app.state.settings
            ) as space:
                space.ensure(4096)
                assert ledger.reserved == 4096
                raise RuntimeError("operation aborted")
        except RuntimeError:
            pass
        assert ledger.reserved == 0
        releases = [call for call in ledger.calls if call["action"] == "release"]
        assert sum(call["payload"]["bytes"] for call in releases) == 4096


# ---------------------------------------------------------------------------
# Slug-aware public links and legacy compatibility
# ---------------------------------------------------------------------------


def test_slug_aware_public_links_cover_urls_and_sse(tmp_path):
    with _platform_client(tmp_path) as env:
        env.client.headers.update(PLATFORM_HEADERS)
        track = upload_and_get(
            env.client,
            write_mp3(
                tmp_path / "cover-track.mp3",
                title="С обложкой",
                cover=True,
            ),
        )
        playlist = make_playlist(
            env.client, "Слаг-плейлист", [track["id"]], shuffle=False
        )
        base = env.settings.public_base_url
        now_playing = env.client.get("/api/public/now-playing").json()
        station = now_playing["station"]
        assert station["stream_url"] == f"{base}/{STATION_SLUG}/radio.mp3"
        assert station["m3u_url"] == f"{base}/{STATION_SLUG}/radio.m3u"
        assert station["pls_url"] == f"{base}/{STATION_SLUG}/radio.pls"

        assert f"{base}/{STATION_SLUG}/radio.mp3" in env.client.get("/radio.m3u").text
        assert (
            f"File1={base}/{STATION_SLUG}/radio.mp3"
            in env.client.get("/radio.pls").text
        )
        # Station-scoped canonical routes exist alongside internal old routes.
        canonical = env.client.get(
            f"/api/public/stations/{STATION_SLUG}/now-playing"
        )
        assert canonical.status_code == 200, canonical.text
        assert canonical.json()["station"]["stream_url"] == (
            f"{base}/{STATION_SLUG}/radio.mp3"
        )
        assert (
            env.client.get(
                f"/api/public/stations/{STATION_SLUG}/history"
            ).status_code
            == 200
        )
        assert (
            env.client.get(f"/{STATION_SLUG}/radio.m3u").status_code == 200
        )
        assert (
            env.client.get(f"/{STATION_SLUG}/radio.pls").status_code == 200
        )
        assert (
            env.client.get("/api/public/stations/other-station/now-playing").status_code
            == 404
        )
        links = {
            item["key"]: item for item in env.client.get("/api/admin/links").json()["links"]
        }
        assert links["mp3"]["url"] == f"{base}/{STATION_SLUG}/radio.mp3"
        assert links["m3u"]["url"] == f"{base}/{STATION_SLUG}/radio.m3u"
        assert links["pls"]["url"] == f"{base}/{STATION_SLUG}/radio.pls"
        assert links["player"]["url"] == f"{base}/{STATION_SLUG}/"
        assert (
            links["metadata"]["url"]
            == f"{base}/api/public/stations/{STATION_SLUG}/now-playing"
        )

        detail = env.client.get(f"/api/admin/playlists/{playlist['id']}").json()["playlist"]
        assert detail["cover_url"].startswith(
            f"{base}/api/public/stations/{STATION_SLUG}/playlist-cover/{playlist['id']}"
        )
        tracks = env.client.get("/api/admin/tracks").json()["items"]
        track_payload = next(item for item in tracks if item["id"] == track["id"])
        assert track_payload["cover_url"].startswith(
            f"{base}/api/public/stations/{STATION_SLUG}/cover/{track['id']}"
        )

        # Old internal cover route remains served for gateway proxying.
        cover_resp = env.client.get(f"/api/public/cover/{track['id']}")
        assert cover_resp.status_code == 200

        with env.client.stream("GET", "/api/public/events") as response:
            assert response.status_code == 200
            for line in response.iter_lines():
                if line.startswith("data: "):
                    event = json.loads(line[len("data: "):])
                    assert event["station"]["stream_url"] == (
                        f"{base}/{STATION_SLUG}/radio.mp3"
                    )
                    break
            else:  # pragma: no cover
                raise AssertionError("SSE produced no snapshot")


def test_legacy_non_platform_links_keep_old_root_paths(tmp_path):
    with _platform_client(
        tmp_path,
        station_id="",
        station_slug="",
        platform_mode=False,
        platform_base_url="",
        platform_qrng_url="",
        icecast_mount="/radio.mp3",
    ) as env:
        env.client.headers.update(PLATFORM_HEADERS)
        env.client.headers.pop("X-VD-Platform-Token")
        conn = db.open_db(env.settings)
        try:
            auth.set_admin_password(conn, "correct-horse-9", env.clock.now())
            conn.commit()
        finally:
            conn.close()
        login = env.client.post("/api/auth/login", json={"password": "correct-horse-9"})
        assert login.status_code == 200, login.text
        env.client.headers.update({"X-CSRF-Token": login.json()["csrf_token"]})
        track = upload_and_get(
            env.client,
            write_mp3(tmp_path / "legacy-track.mp3", title="Legacy", cover=True),
        )
        base = env.settings.public_base_url
        payload = env.client.get("/api/public/now-playing").json()
        assert payload["station"]["stream_url"] == f"{base}/radio.mp3"
        tracks = env.client.get("/api/admin/tracks").json()["items"]
        stored = next(item for item in tracks if item["id"] == track["id"])
        assert stored["cover_url"].split("?")[0].startswith(
            f"{base}/api/public/cover/"
        )
        assert f"{base}/radio.mp3" in env.client.get("/radio.m3u").text
        links = {
            item["key"]: item for item in env.client.get("/api/admin/links").json()["links"]
        }
        assert links["mp3"]["url"] == f"{base}/radio.mp3"
        assert links["metadata"]["url"] == f"{base}/api/public/now-playing"
        assert _stream_url(env.settings) == "http://127.0.0.1:8101/radio.mp3"
