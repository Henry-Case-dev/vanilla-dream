"""Station -> gateway engine lifecycle IPC and platform-mode regression tests.

Reproduces the production defect where the unprivileged station backend called
`systemctl start` directly (Interactive authentication required) instead of
asking the gateway to run the narrow fixed engine action through the root
provisioning worker.
"""

from __future__ import annotations

from tests.helpers import live_revision

import asyncio
import io
import json
import sqlite3
import subprocess
import threading
import time
import urllib.error
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlsplit

import pytest
from fastapi.testclient import TestClient

from app import db as station_db
from app.config import Settings
from app.engine_lifecycle import EngineLifecycleResult, RemoteEngineLifecycle
from app.icecast import IcecastClient
from app.main import create_app
from app.station import StationController
from app.util import Clock
from tests.conftest import FakeEngine, FakeIcecast
from tests.helpers import make_playlist, upload_and_get, write_mp3
from tests.test_platform_support import (
    FakeRunner as PlatformFakeRunner,
    OWNER_PASSWORD,
    OWNER_USERNAME,
    create_station,
    login,
    platform_env,
    station_token,
)
from app.platform import db as platform_db
from app.platform.crypto import derive_station_token, load_platform_secret
from app.platform.runtime import RuntimeCommandError
from app import randomness


STATION_ID = "st_791dca511669"
STATION_SLUG = "testovoe-radio"
STATION_TOKEN = "station-internal-token"


@pytest.fixture(autouse=True)
def _stub_platform_disk(monkeypatch):
    from app import media

    monkeypatch.setattr(
        media,
        "_platform_urlopen",
        lambda request, timeout: _LifecycleResponse(
            200, {"ok": True, "available": True, "sufficient": True}
        ),
    )
    yield


class _FakeClock(Clock):
    def __init__(self) -> None:
        self.current = datetime(2026, 12, 15, 9, 0, tzinfo=timezone.utc)

    def now(self) -> datetime:
        return self.current

    def advance(self, seconds: float) -> datetime:
        self.current = self.current + timedelta(seconds=seconds)
        return self.current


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


class _FakeGateway:
    def __init__(
        self,
        *,
        error: Exception | None = None,
        http_error: dict | None = None,
        on_action=None,
    ) -> None:
        self.calls: list[dict] = []
        self.error = error
        self.http_error = http_error
        self.on_action = on_action

    def __call__(self, request, timeout):
        payload = json.loads((request.data or b"{}").decode("utf-8"))
        headers = {key.lower(): value for key, value in request.header_items()}
        self.calls.append(
            {
                "url": request.full_url,
                "method": request.get_method(),
                "headers": headers,
                "payload": payload,
                "timeout": timeout,
            }
        )
        if self.error is not None:
            raise self.error
        if self.http_error is not None:
            raise urllib.error.HTTPError(
                request.full_url,
                502,
                "Bad Gateway",
                {},
                io.BytesIO(
                    json.dumps(self.http_error, ensure_ascii=False).encode("utf-8")
                ),
            )
        action = payload.get("action", "")
        if self.on_action is not None:
            self.on_action(action)
        return _LifecycleResponse(
            200,
            {
                "ok": True,
                "station_id": payload.get("station_id"),
                "action": action,
                "correlation_id": "corr-gateway-1",
            },
        )


class _AuthFailRunner:
    """Read-only is-active works; every mutating systemctl fails like prod."""

    def __init__(self, *, active: bool = True) -> None:
        self.units = {"default": "active" if active else "inactive"}
        self.calls: list[list[str]] = []
        self.mutations: list[tuple[str, str]] = []
        self.active = active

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
            code = 0 if state == "active" else 3
            return subprocess.CompletedProcess(command, code, state + "\n", "")
        return subprocess.CompletedProcess(command, 0, "", "")


def _station_settings(
    root: Path,
    *,
    platform_base_url: str = "http://gateway.test",
    platform_mode: bool = True,
    platform_token: str = STATION_TOKEN,
    station_id: str = STATION_ID,
    slug: str = STATION_SLUG,
) -> Settings:
    settings = Settings(
        db_path=root / "app.db",
        music_dir=root / "music",
        cover_dir=root / "covers",
        playlist_cover_dir=root / "covers" / "playlists",
        engine_dir=root / "runtime",
        engine_queue_file=root / "runtime" / "engine-queue.txt",
        engine_socket=root / "runtime" / "liquidsoap.sock",
        queue_link_dir=root / "runtime" / "queue",
        encoder_file=root / "etc" / "encoder.liq",
        station_file=root / "etc" / "station.liq",
        internal_token="station-callback-token",
        public_base_url="https://vanilla-dream.cc.cd",
        public_origins=("https://vanilla-dream.cc.cd",),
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
        station_id=station_id,
        station_slug=slug,
        platform_mode=platform_mode,
        platform_internal_token=platform_token,
        platform_base_url=platform_base_url,
        icecast_mount=f"/s-{station_id}.mp3",
    )
    settings.ensure_directories()
    settings.encoder_file.parent.mkdir(parents=True, exist_ok=True)
    settings.encoder_file.write_text("encoder_bitrate = 128\n", encoding="utf-8")
    settings.station_file.write_text(
        'station_name = "Тестовое радио"\n'
        'station_description = ""\n'
        'station_genre = ""\n',
        encoding="utf-8",
    )
    return settings


def _station_env(
    tmp_path: Path,
    *,
    gateway: _FakeGateway | None = None,
    engine_lifecycle=None,
    platform_base_url: str = "http://gateway.test",
    active_runner: bool = True,
    sync_ok: bool = True,
):
    root = tmp_path / "station"
    settings = _station_settings(root, platform_base_url=platform_base_url)
    clock = _FakeClock()
    engine = FakeEngine()
    engine.sync_ok = sync_ok
    icecast = FakeIcecast()
    runner = _AuthFailRunner(active=active_runner)
    if engine_lifecycle is None:
        engine_lifecycle = RemoteEngineLifecycle(
            settings, opener=gateway or _FakeGateway()
        )
    station = StationController(
        settings,
        clock,
        engine=engine,
        icecast=icecast,
        runner=runner,
        audio_probe=lambda *_: None,
        engine_lifecycle=engine_lifecycle,
    )
    app = create_app(
        settings=settings,
        clock=clock,
        station=station,
        engine=engine,
        icecast=icecast,
    )
    headers = {
        "X-VD-Platform-Token": STATION_TOKEN,
        "X-VD-Station-Id": STATION_ID,
    }
    return SimpleNamespace(
        root=root,
        settings=settings,
        clock=clock,
        engine=engine,
        icecast=icecast,
        runner=runner,
        station=station,
        app=app,
        headers=headers,
    )


def _upload(env, name: str) -> dict:
    return upload_and_get(
        env.client,
        write_mp3(env.settings.music_dir.parent / f"{name}.mp3", title=name),
    )


# ---------------------------------------------------------------------------
# Gateway internal engine lifecycle endpoint
# ---------------------------------------------------------------------------


def test_gateway_engine_lifecycle_auth_binding_actions_and_no_leaks(tmp_path):
    with platform_env(tmp_path) as env:
        station_a = create_station(
            env,
            name="Station A",
            slug="station-a",
            icon="Orbit",
            color="#B9A5E8",
        )["station"]
        station_b = create_station(
            env,
            name="Station B",
            slug="station-b",
            icon="Star",
            color="#93D18D",
        )["station"]
        id_a, id_b = station_a["id"], station_b["id"]
        token_a = station_token(env, id_a)
        env.runner.calls.clear()
        for path in (
            "/internal/platform/engine/lifecycle",
            "/api/internal/platform/engine/lifecycle",
        ):
            missing = env.client.post(
                path, json={"station_id": id_a, "action": "start_engine"}
            )
            assert missing.status_code == 403, (path, missing.text)
            master = env.client.post(
                path,
                headers={
                    "X-VD-Platform-Token": env.internal_token,
                    "X-VD-Station-Id": id_a,
                },
                json={"station_id": id_a, "action": "start_engine"},
            )
            assert master.status_code == 403
            wrong = env.client.post(
                path,
                headers={"X-VD-Platform-Token": "wrong", "X-VD-Station-Id": id_a},
                json={"station_id": id_a, "action": "start_engine"},
            )
            assert wrong.status_code == 403
            foreign = env.client.post(
                path,
                headers={"X-VD-Platform-Token": token_a},
                json={"station_id": id_b, "action": "start_engine"},
            )
            assert foreign.status_code == 403
            mismatch = env.client.post(
                path,
                headers={"X-VD-Platform-Token": token_a, "X-VD-Station-Id": id_b},
                json={"station_id": id_a, "action": "start_engine"},
            )
            assert mismatch.status_code == 403
            missing_station = env.client.post(
                path,
                headers={"X-VD-Platform-Token": token_a},
                json={"action": "start_engine"},
            )
            assert missing_station.status_code == 403
            for bad_action in ("start", "stop", "restart", "shell", "provision", ""):
                invalid = env.client.post(
                    path,
                    headers={"X-VD-Platform-Token": token_a},
                    json={"station_id": id_a, "action": bad_action},
                )
                assert invalid.status_code == 422, (bad_action, invalid.text)
        assert env.runner.calls == []

        # Non-ready / deleting rows are rejected even with a valid token for
        # that id (the row must still be ready and not deleting).
        conn = platform_db.open_db(env.settings)
        try:
            conn.execute(
                "UPDATE stations SET deleting = 1 WHERE id = ?", (id_a,)
            )
            conn.commit()
        finally:
            conn.close()
        deleting = env.client.post(
            "/internal/platform/engine/lifecycle",
            headers={"X-VD-Platform-Token": token_a},
            json={"station_id": id_a, "action": "start_engine"},
        )
        assert deleting.status_code == 403
        conn = platform_db.open_db(env.settings)
        try:
            conn.execute(
                "UPDATE stations SET deleting = 0, provision_state = 'pending' WHERE id = ?",
                (id_a,),
            )
            conn.commit()
        finally:
            conn.close()
        pending = env.client.post(
            "/internal/platform/engine/lifecycle",
            headers={"X-VD-Platform-Token": token_a},
            json={"station_id": id_a, "action": "start_engine"},
        )
        assert pending.status_code == 403
        assert env.runner.calls == []


def test_gateway_engine_lifecycle_syncs_platform_db_for_actions(tmp_path):
    with platform_env(tmp_path) as env:
        station = create_station(
            env,
            name="Lifecycle Radio",
            slug="lifecycle-radio",
            icon="Orbit",
            color="#B9A5E8",
        )["station"]
        sid = station["id"]
        token = station_token(env, sid)
        headers = {"X-VD-Platform-Token": token, "X-VD-Station-Id": sid}
        env.runner.calls.clear()

        started = env.client.post(
            "/internal/platform/engine/lifecycle",
            headers=headers,
            json={"station_id": sid, "action": "start_engine"},
        )
        assert started.status_code == 200, started.text
        body = started.json()
        assert body["ok"] is True
        assert body["station_id"] == sid
        assert body["action"] == "start_engine"
        assert body["correlation_id"]
        assert env.runner.calls == [("start_engine", sid)]
        row = _platform_station_row(env, sid)
        assert row["desired_state"] == "playing"
        assert row["observed_state"] == "running"
        assert row["last_lifecycle_error"] is None
        assert row["revision"] >= 2
        assert row["updated_at"]

        restarted = env.client.post(
            "/api/internal/platform/engine/lifecycle",
            headers={"X-VD-Platform-Token": token},
            json={"station_id": sid, "action": "restart_engine"},
        )
        assert restarted.status_code == 200, restarted.text
        assert env.runner.calls[-1] == ("restart_engine", sid)
        row = _platform_station_row(env, sid)
        assert row["desired_state"] == "playing"
        assert row["observed_state"] == "running"
        assert row["last_lifecycle_error"] is None

        stopped = env.client.post(
            "/internal/platform/engine/lifecycle",
            headers=headers,
            json={"station_id": sid, "action": "stop_engine"},
        )
        assert stopped.status_code == 200, stopped.text
        assert env.runner.calls[-1] == ("stop_engine", sid)
        row = _platform_station_row(env, sid)
        assert row["desired_state"] == "stopped"
        assert row["observed_state"] == "stopped"
        assert row["last_lifecycle_error"] is None


def _platform_station_row(env, station_id: str) -> dict:
    conn = platform_db.open_db(env.settings)
    try:
        row = conn.execute(
            "SELECT * FROM stations WHERE id = ?", (station_id,)
        ).fetchone()
        assert row is not None
        return dict(row)
    finally:
        conn.close()


def test_gateway_engine_lifecycle_worker_failure_sanitized_and_state_rules(tmp_path):
    with platform_env(tmp_path) as env:
        station = create_station(
            env,
            name="Fail Lifecycle",
            slug="fail-lifecycle",
            icon="Orbit",
            color="#B9A5E8",
        )["station"]
        sid = station["id"]
        token = station_token(env, sid)
        headers = {"X-VD-Platform-Token": token, "X-VD-Station-Id": sid}
        env.runner.calls.clear()

        class FailingRunner:
            def __call__(self, action, station_id):
                self.calls = getattr(self, "calls", []) + [(action, station_id)]
                raise RuntimeCommandError(
                    "station runtime helper failed",
                    "RAW STDERR /etc/vanilla-dream-radio/secret-token",
                    code="failed",
                    correlation_id="corr-worker-1",
                )

        failing = FailingRunner()
        env.app.state.runtime_runner = failing

        failed_start = env.client.post(
            "/internal/platform/engine/lifecycle",
            headers=headers,
            json={"station_id": sid, "action": "start_engine"},
        )
        assert failed_start.status_code == 502
        detail = failed_start.json()["detail"]
        assert detail["code"] == "engine_lifecycle_failed"
        assert detail["message"]
        assert detail["error_id"].startswith("err_")
        assert detail["correlation_id"] == "corr-worker-1"
        assert "RAW STDERR" not in failed_start.text
        assert "secret-token" not in failed_start.text
        assert failing.calls == [("start_engine", sid)]
        row = _platform_station_row(env, sid)
        assert row["desired_state"] == "playing"
        assert row["observed_state"] == "stopped"
        assert row["last_lifecycle_error"] == "engine_lifecycle_failed"
        assert "RAW STDERR" not in str(row["last_lifecycle_error"])

        # restart failure keeps desired playing / observed stopped as well.
        failed_restart = env.client.post(
            "/internal/platform/engine/lifecycle",
            headers=headers,
            json={"station_id": sid, "action": "restart_engine"},
        )
        assert failed_restart.status_code == 502
        row = _platform_station_row(env, sid)
        assert row["desired_state"] == "playing"
        assert row["observed_state"] == "stopped"
        assert row["last_lifecycle_error"] == "engine_lifecycle_failed"

        # Successful start, then stop failure must keep desired playing.
        env.app.state.runtime_runner = PlatformFakeRunner()
        ok_start = env.client.post(
            "/internal/platform/engine/lifecycle",
            headers=headers,
            json={"station_id": sid, "action": "start_engine"},
        )
        assert ok_start.status_code == 200
        conn = platform_db.open_db(env.settings)
        try:
            conn.execute(
                "UPDATE stations SET desired_state = 'playing', observed_state = 'running' "
                "WHERE id = ?",
                (sid,),
            )
            conn.commit()
        finally:
            conn.close()
        env.app.state.runtime_runner = failing
        failed_stop = env.client.post(
            "/internal/platform/engine/lifecycle",
            headers=headers,
            json={"station_id": sid, "action": "stop_engine"},
        )
        assert failed_stop.status_code == 502
        row = _platform_station_row(env, sid)
        assert row["desired_state"] == "playing"
        assert row["last_lifecycle_error"] == "engine_lifecycle_failed"


def test_gateway_engine_lifecycle_failure_codes_keep_platform_sync(tmp_path):
    with platform_env(tmp_path) as env:
        station = create_station(
            env,
            name="Sync Failure",
            slug="sync-failure",
            icon="Orbit",
            color="#B9A5E8",
        )["station"]
        sid = station["id"]
        token = station_token(env, sid)
        headers = {"X-VD-Platform-Token": token, "X-VD-Station-Id": sid}

        class CodeRunner:
            def __init__(self, code: str) -> None:
                self.code = code
                self.calls: list[tuple[str, str]] = []

            def __call__(self, action, station_id):
                self.calls.append((action, station_id))
                raise RuntimeCommandError(
                    "worker rejected",
                    code=self.code,
                    correlation_id="corr-special",
                )

        def set_row(desired: str, observed: str) -> None:
            conn = platform_db.open_db(env.settings)
            try:
                conn.execute(
                    "UPDATE stations SET desired_state = ?, observed_state = ?, "
                    "last_lifecycle_error = NULL WHERE id = ?",
                    (desired, observed, sid),
                )
                conn.commit()
            finally:
                conn.close()

        # Worker guard rejected after a concurrent stop/auto-start race: the
        # platform must stay synced to stopped instead of inventing playing.
        set_row("stopped", "stopped")
        guard_runner = CodeRunner("station_stopped")
        env.app.state.runtime_runner = guard_runner
        for action in ("start_engine", "restart_engine"):
            failed = env.client.post(
                "/internal/platform/engine/lifecycle",
                headers=headers,
                json={"station_id": sid, "action": action},
            )
            assert failed.status_code == 502, failed.text
            assert failed.json()["detail"]["code"] == "engine_lifecycle_failed"
            row = _platform_station_row(env, sid)
            assert row["desired_state"] == "stopped"
            assert row["observed_state"] == "stopped"
            assert row["last_lifecycle_error"] == "station_stopped"
        assert guard_runner.calls == [
            ("start_engine", sid),
            ("restart_engine", sid),
        ]

        # Unavailable station DB: preserve newer desired/observed state and
        # only record the error.
        set_row("playing", "running")
        unavailable = CodeRunner("station_state_unavailable")
        env.app.state.runtime_runner = unavailable
        failed = env.client.post(
            "/internal/platform/engine/lifecycle",
            headers=headers,
            json={"station_id": sid, "action": "start_engine"},
        )
        assert failed.status_code == 502
        row = _platform_station_row(env, sid)
        assert row["desired_state"] == "playing"
        assert row["observed_state"] == "running"
        assert row["last_lifecycle_error"] == "station_state_unavailable"

        # Other start/restart failures keep the previous playing/stopped sync.
        env.app.state.runtime_runner = CodeRunner("failed")
        failed = env.client.post(
            "/internal/platform/engine/lifecycle",
            headers=headers,
            json={"station_id": sid, "action": "start_engine"},
        )
        assert failed.status_code == 502
        row = _platform_station_row(env, sid)
        assert row["desired_state"] == "playing"
        assert row["observed_state"] == "stopped"
        assert row["last_lifecycle_error"] == "engine_lifecycle_failed"


def test_gateway_internal_and_admin_lifecycle_are_serialized(tmp_path):
    with platform_env(tmp_path) as env:
        station = create_station(
            env,
            name="Serialized Lifecycle",
            slug="serialized-lifecycle",
            icon="Orbit",
            color="#B9A5E8",
        )["station"]
        sid = station["id"]
        slug = station["slug"]
        token = station_token(env, sid)
        internal_headers = {"X-VD-Platform-Token": token, "X-VD-Station-Id": sid}

        def make_runner(block_action: str, state: dict, lock, started, release):
            class SlowRunner:
                def __call__(self, action, station_id):
                    with lock:
                        state["calls"].append((action, station_id))
                        state["active"] += 1
                        state["max_active"] = max(
                            state["max_active"], state["active"]
                        )
                    try:
                        if action == block_action:
                            started.set()
                            assert release.wait(5.0)
                    finally:
                        with lock:
                            state["active"] -= 1
                    return {
                        "ok": True,
                        "action": action,
                        "station_id": station_id,
                    }

            return SlowRunner()

        # Internal start_engine first, admin stop waits for the same station lock.
        lock1 = threading.Lock()
        state1 = {"calls": [], "active": 0, "max_active": 0}
        started1 = threading.Event()
        release1 = threading.Event()
        env.app.state.runtime_runner = make_runner(
            "start_engine", state1, lock1, started1, release1
        )
        results1: dict = {}

        def first_internal():
            results1["internal"] = env.client.post(
                "/internal/platform/engine/lifecycle",
                headers=internal_headers,
                json={"station_id": sid, "action": "start_engine"},
            )

        def first_admin_stop():
            results1["admin"] = env.client.post(
                f"/api/admin/stations/{slug}/stop", headers=env.owner_headers
            )

        thread_a = threading.Thread(target=first_internal)
        thread_a.start()
        assert started1.wait(5.0)
        thread_b = threading.Thread(target=first_admin_stop)
        thread_b.start()
        time.sleep(0.2)
        with lock1:
            assert state1["calls"] == [("start_engine", sid)]
        release1.set()
        thread_a.join(timeout=5.0)
        thread_b.join(timeout=5.0)
        assert not thread_a.is_alive() and not thread_b.is_alive()
        assert results1["internal"].status_code == 200, results1["internal"].text
        assert results1["admin"].status_code == 200, results1["admin"].text
        assert state1["calls"] == [("start_engine", sid), ("stop", sid)]
        assert state1["max_active"] == 1
        row = _platform_station_row(env, sid)
        assert row["desired_state"] == "stopped"
        assert row["observed_state"] == "stopped"

        # Admin stop first, internal start_engine waits; final DB matches last worker action.
        lock2 = threading.Lock()
        state2 = {"calls": [], "active": 0, "max_active": 0}
        started2 = threading.Event()
        release2 = threading.Event()
        env.app.state.runtime_runner = make_runner(
            "stop", state2, lock2, started2, release2
        )
        results2: dict = {}

        def second_admin_stop():
            results2["admin"] = env.client.post(
                f"/api/admin/stations/{slug}/stop", headers=env.owner_headers
            )

        def second_internal():
            results2["internal"] = env.client.post(
                "/internal/platform/engine/lifecycle",
                headers=internal_headers,
                json={"station_id": sid, "action": "start_engine"},
            )

        thread_c = threading.Thread(target=second_admin_stop)
        thread_c.start()
        assert started2.wait(5.0)
        thread_d = threading.Thread(target=second_internal)
        thread_d.start()
        time.sleep(0.2)
        with lock2:
            assert state2["calls"] == [("stop", sid)]
        release2.set()
        thread_c.join(timeout=5.0)
        thread_d.join(timeout=5.0)
        assert not thread_c.is_alive() and not thread_d.is_alive()
        assert results2["admin"].status_code == 200, results2["admin"].text
        assert results2["internal"].status_code == 200, results2["internal"].text
        assert state2["calls"] == [("stop", sid), ("start_engine", sid)]
        assert state2["max_active"] == 1
        row = _platform_station_row(env, sid)
        assert row["desired_state"] == "playing"
        assert row["observed_state"] == "running"


def test_admin_start_post_push_retry_does_not_hold_lifecycle_lock(tmp_path):
    """A starting station backend auto-start must not deadlock with admin start.

    Reproduces the interleaving where the admin start pushed effective settings
    after the runner while the station backend lifespan simultaneously called
    the internal start_engine endpoint: holding the per-station lock across the
    post-push retry blocked the station and stalled the gateway.
    """

    import httpx

    with platform_env(tmp_path) as env:
        station = create_station(
            env,
            name="Interleaved Start",
            slug="interleaved-start",
            icon="Orbit",
            color="#B9A5E8",
        )["station"]
        sid = station["id"]
        slug = station["slug"]
        token = station_token(env, sid)
        internal_headers = {
            "X-VD-Platform-Token": token,
            "X-VD-Station-Id": sid,
        }

        events: list[tuple] = []

        class RecordingRunner:
            def __call__(self, action, station_id):
                events.append(("runner", action))
                return {"ok": True, "action": action, "station_id": station_id}

        env.app.state.runtime_runner = RecordingRunner()

        class InterleavedStationTransport(httpx.AsyncBaseTransport):
            def __init__(self, inner):
                self.inner = inner
                self.effective_calls = 0
                self.push_waiting = threading.Event()
                self.autostart_done = threading.Event()

            async def handle_async_request(self, request):
                if request.url.path in {
                    "/api/internal/station/effective-settings",
                    "/api/internal/platform/effective-settings",
                }:
                    self.effective_calls += 1
                    call_number = self.effective_calls
                    events.append(("effective", call_number))
                    if call_number <= 2:
                        # Station backend is still stopped during pre-apply;
                        # the proxy tries both canonical effective-settings paths.
                        raise httpx.ConnectError("station stopped", request=request)
                    if call_number == 3:
                        # Post-runner retry: the station backend is starting and
                        # its lifespan auto-start needs the internal endpoint.
                        self.push_waiting.set()
                        completed = await asyncio.to_thread(
                            self.autostart_done.wait, 2.0
                        )
                        events.append(("push_unblocked", completed))
                        if not completed:
                            raise httpx.ConnectError(
                                "post-push blocked by lifecycle lock", request=request
                            )
                return await self.inner.handle_async_request(request)

        inner_transport = env.app.state.station_transport
        transport = InterleavedStationTransport(inner_transport)
        env.app.state.station_transport = transport
        env.station.effective_calls.clear()

        results: dict[str, object] = {}

        def simulate_station_autostart():
            assert transport.push_waiting.wait(3.0)
            results["autostart"] = env.client.post(
                "/internal/platform/engine/lifecycle",
                headers=internal_headers,
                json={"station_id": sid, "action": "start_engine"},
            )
            transport.autostart_done.set()

        def admin_start():
            results["admin"] = env.client.post(
                f"/api/admin/stations/{slug}/start",
                headers=env.owner_headers,
            )

        autostart_thread = threading.Thread(target=simulate_station_autostart)
        admin_thread = threading.Thread(target=admin_start)
        autostart_thread.start()
        admin_thread.start()
        admin_thread.join(timeout=5.0)
        autostart_thread.join(timeout=5.0)
        assert not admin_thread.is_alive(), events
        assert not autostart_thread.is_alive(), events

        assert results["admin"].status_code == 200, results["admin"].text
        assert results["autostart"].status_code == 200, results["autostart"].text
        assert transport.effective_calls == 3
        assert results["admin"].json()["runtime_apply"]["applied"] is True
        assert results["autostart"].json()["desired_state"] == "playing"
        assert results["autostart"].json()["observed_state"] == "running"

        # The internal start_engine ran while the admin post-push retry was
        # still in flight, proving the HTTP push did not hold the lifecycle lock.
        assert ("runner", "start") in events
        assert ("runner", "start_engine") in events
        assert events.index(("effective", 3)) < events.index(("runner", "start_engine"))
        assert events.index(("runner", "start_engine")) < events.index(("push_unblocked", True))
        assert events.index(("runner", "start")) < events.index(("effective", 3))

        row = _platform_station_row(env, sid)
        assert row["desired_state"] == "playing"
        assert row["observed_state"] == "running"
        assert row["last_lifecycle_error"] is None
        assert len(env.station.effective_calls) == 1


# ---------------------------------------------------------------------------
# Station backend remote lifecycle (production defect regression)
# ---------------------------------------------------------------------------
# ---------------------------------------------------------------------------
# Station backend remote lifecycle (production defect regression)
# ---------------------------------------------------------------------------


def test_station_play_playlist_uses_gateway_ipc_not_local_systemctl(tmp_path):
    gateway = _FakeGateway()
    env = _station_env(tmp_path, gateway=gateway)
    env.settings.engine_socket.write_text("", encoding="utf-8")
    with TestClient(env.app) as client:
        env.client = client
        client.headers.update(env.headers)
        track = _upload(env, "track-one")
        playlist = make_playlist(client, "Library", [track["id"]])
        response = client.post(
            f"/api/admin/playlists/{playlist['id']}/play",
            json={"mode": "now", "state_revision": live_revision(client)},
        )
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["started"] is True
        assert body["engine_synced"] is True
        assert body["station"]["desired"] == "playing"
        assert body["station"]["last_error"] is None
        assert [call["payload"]["action"] for call in gateway.calls] == [
            "start_engine"
        ]
        call = gateway.calls[0]
        assert call["method"] == "POST"
        assert call["url"].endswith("/api/internal/platform/engine/lifecycle")
        assert call["headers"]["x-vd-platform-token"] == STATION_TOKEN
        assert call["headers"]["x-vd-station-id"] == STATION_ID
        assert call["payload"] == {
            "station_id": STATION_ID,
            "action": "start_engine",
        }
        assert call["timeout"] >= 35.0
        # The local mutating systemctl path was never used; only the read-only
        # is-active/show probes remain allowed.
        assert env.runner.mutations == []
        conn = station_db.open_db(env.settings)
        try:
            assert station_db.get_setting(conn, "desired_state") == "playing"
        finally:
            conn.close()
        assert env.settings.engine_queue_file.read_text(encoding="utf-8").strip()


def test_station_mutating_paths_and_settings_use_remote_lifecycle(tmp_path):
    gateway = _FakeGateway()
    env = _station_env(tmp_path, gateway=gateway)
    env.settings.engine_socket.write_text("", encoding="utf-8")
    with TestClient(env.app) as client:
        env.client = client
        client.headers.update(env.headers)
        _upload(env, "track-one")
        started = client.post("/api/admin/station/start")
        assert started.status_code == 200, started.text
        assert gateway.calls[-1]["payload"]["action"] == "start_engine"

        stopped = client.post("/api/admin/station/stop")
        assert stopped.status_code == 200, stopped.text
        assert gateway.calls[-1]["payload"]["action"] == "stop_engine"

        started = client.post("/api/admin/station/start")
        assert started.status_code == 200
        calls_before_restart = len(gateway.calls)
        # Station-side engine restart is not an ordinary product action in
        # platform mode: only the owner technical service API may restart it.
        restarted = client.post("/api/admin/station/restart")
        assert restarted.status_code == 403, restarted.text
        assert restarted.json()["detail"]["code"] == "platform_owner_only"
        assert len(gateway.calls) == calls_before_restart

        bitrate = client.put("/api/admin/settings", json={"bitrate": 192})
        assert bitrate.status_code == 200, bitrate.text
        assert bitrate.json()["engine_restarted"] is True
        assert gateway.calls[-1]["payload"]["action"] == "restart_engine"

        desired_stop = client.put(
            "/api/admin/settings", json={"desired_state": "stopped"}
        )
        assert desired_stop.status_code == 200, desired_stop.text
        assert gateway.calls[-1]["payload"]["action"] == "stop_engine"

        desired_start = client.put(
            "/api/admin/settings", json={"desired_state": "playing"}
        )
        assert desired_start.status_code == 200, desired_start.text
        assert gateway.calls[-1]["payload"]["action"] == "start_engine"
        assert env.runner.mutations == []
        assert all(call["payload"]["station_id"] == STATION_ID for call in gateway.calls)


def test_station_recover_playback_and_auto_start_use_remote_lifecycle(tmp_path):
    gateway = _FakeGateway()
    env = _station_env(tmp_path, gateway=gateway)
    env.settings.engine_socket.write_text("", encoding="utf-8")
    with TestClient(env.app) as client:
        env.client = client
        client.headers.update(env.headers)
        now = env.clock.now()
        conn = station_db.open_db(env.settings)
        try:
            # recover_playback: proven fault -> controlled remote restart.
            station_db.set_setting(conn, "desired_state", "playing")
            conn.commit()
            env.engine.sync_ok = False
            status = {
                "desired": "playing",
                "state": "error",
                "reason": "engine_sync_failed",
                "stats_available": True,
                "unit_active": True,
            }
            recovery = env.station.recover_playback(conn, now, status)
            assert recovery["action"] == "restarted"
            assert gateway.calls[-1]["payload"]["action"] == "restart_engine"

            # auto_start_if_needed: inactive unit while desired=playing starts
            # via the remote start_engine action.
            station_db.set_setting(conn, "desired_state", "playing")
            station_db.delete_setting(conn, "_last_auto_start")
            conn.commit()
            auto_status = {
                "desired": "playing",
                "state": "error",
                "reason": "engine_unavailable",
                "unit_active": False,
                "stats_available": True,
                "source_has_tracks": True,
                "future_count": 0,
            }
            assert env.station.auto_start_if_needed(conn, now, auto_status) is True
            assert gateway.calls[-1]["payload"]["action"] == "start_engine"
        finally:
            conn.close()
        assert env.runner.mutations == []


def test_station_ipc_failure_is_sanitized_fail_closed_with_diagnostic_ids(tmp_path):
    gateway = _FakeGateway(
        http_error={
            "detail": {
                "code": "engine_lifecycle_failed",
                "message": "RAW STDERR secret /etc/path",
                "error_id": "err_gateway123",
                "correlation_id": "corr-gateway-fail",
            }
        }
    )
    env = _station_env(tmp_path, gateway=gateway, active_runner=False)
    with TestClient(env.app) as client:
        env.client = client
        client.headers.update(env.headers)
        _upload(env, "track-one")
        response = client.post("/api/admin/station/start")
        assert response.status_code == 502, response.text
        detail = response.json()["detail"]
        assert detail["code"] == "engine_start_failed"
        assert detail["error_id"] == "err_gateway123"
        assert detail["correlation_id"] == "corr-gateway-fail"
        assert "RAW STDERR" not in response.text
        assert "Interactive authentication" not in response.text
        assert env.runner.mutations == []

        conn = station_db.open_db(env.settings)
        try:
            # A failed start rolls the intent back to the previous stopped
            # state instead of leaving a stale desired=playing behind.
            assert station_db.get_setting(conn, "desired_state") == "stopped"
            last_error = station_db.get_setting(conn, "engine_last_error")
            assert last_error
            assert "RAW STDERR" not in last_error
            assert "Interactive authentication" not in last_error
            assert station_db.get_setting(conn, "_engine_last_error_id") == "err_gateway123"
            assert (
                station_db.get_setting(conn, "_engine_last_error_correlation_id")
                == "corr-gateway-fail"
            )
            status = env.station.status(conn, env.clock.now())
        finally:
            conn.close()
        assert status["state"] == "off"
        assert status["reason"] == "stopped_by_owner"
        assert status["state"] != "starting"
        assert status["unit_active"] is False
        assert status["last_error_id"] == "err_gateway123"
        assert status["last_error_correlation_id"] == "corr-gateway-fail"

        services = client.get("/api/admin/services").json()
        liquid = next(item for item in services["services"] if item["id"] == "liquidsoap")
        assert liquid["last_error_id"] == "err_gateway123"
        assert liquid["last_error_correlation_id"] == "corr-gateway-fail"
        assert services["last_error_id"] == "err_gateway123"
        assert services["last_error_correlation_id"] == "corr-gateway-fail"


def test_station_unavailable_or_unconfigured_gateway_fails_closed(tmp_path):
    # Gateway reachable error (no HTTP body) and completely absent base URL
    # both fail closed without falling back to the local mutating runner.
    gateway = _FakeGateway(error=urllib.error.URLError("gateway down"))
    env = _station_env(tmp_path, gateway=gateway)
    with TestClient(env.app) as client:
        env.client = client
        client.headers.update(env.headers)
        response = client.post("/api/admin/station/start")
        assert response.status_code == 502, response.text
        detail = response.json()["detail"]
        assert detail["code"] == "engine_start_failed"
        assert detail["error_id"].startswith("err_")
        assert detail["correlation_id"]
        assert "gateway down" not in response.text
        assert "URLError" not in response.text
        assert env.runner.mutations == []
        conn = station_db.open_db(env.settings)
        try:
            last_error = station_db.get_setting(conn, "engine_last_error")
            assert last_error == "Не удалось запустить движок. Проверьте службу и журнал."
            status = env.station.status(conn, env.clock.now())
        finally:
            conn.close()
        assert status["state"] == "off"

    # platform_mode=true with no configured platform base URL: fail closed.
    root = tmp_path / "unconfigured"
    settings = _station_settings(root)
    clock = _FakeClock()
    runner = _AuthFailRunner()
    station = StationController(
        settings,
        clock,
        engine=FakeEngine(),
        icecast=FakeIcecast(),
        runner=runner,
        audio_probe=lambda *_: None,
    )
    assert station.uses_remote_lifecycle is True
    assert isinstance(station.engine_lifecycle, RemoteEngineLifecycle)
    # Empty base URL is not configured for RemoteEngineLifecycle.
    station.engine_lifecycle = RemoteEngineLifecycle(
        _station_settings(root, platform_base_url=""),
        opener=_FakeGateway(),
    )
    app = create_app(
        settings=settings,
        clock=clock,
        station=station,
        engine=FakeEngine(),
        icecast=FakeIcecast(),
    )
    with TestClient(app) as client:
        client.headers.update(
            {"X-VD-Platform-Token": STATION_TOKEN, "X-VD-Station-Id": STATION_ID}
        )
        failed = client.post("/api/admin/station/start")
        assert failed.status_code == 502
        assert failed.json()["detail"]["error_id"].startswith("err_")
        assert runner.mutations == []


def test_station_failed_start_restores_previous_intent_and_flags(tmp_path):
    gateway = _FakeGateway(
        http_error={
            "detail": {
                "code": "maintenance_active",
                "message": "Станция остановлена на техническое обслуживание.",
                "error_id": "err-maint-1",
                "correlation_id": "corr-maint-1",
            }
        }
    )
    env = _station_env(tmp_path, gateway=gateway)
    with TestClient(env.app) as client:
        env.client = client
        client.headers.update(env.headers)
        _upload(env, "track-rollback")
        now = env.clock.now()
        conn = station_db.open_db(env.settings)
        try:
            station_db.set_setting(conn, "desired_state", "stopped")
            station_db.set_setting(conn, "_stopping", "1")
            station_db.set_setting(conn, "_platform_bitrate_restart_required", "1")
            station_db.set_setting(conn, "_engine_suspect_since", "2026-12-15T08:00:00Z")
            conn.commit()
        finally:
            conn.close()

        failed = client.post("/api/admin/station/start")
        assert failed.status_code == 502, failed.text
        assert failed.json()["detail"]["code"] == "engine_start_failed"
        conn = station_db.open_db(env.settings)
        try:
            def raw(key: str):
                row = conn.execute(
                    "SELECT value FROM settings WHERE key = ?", (key,)
                ).fetchone()
                return row["value"] if row is not None else None

            assert station_db.get_setting(conn, "desired_state") == "stopped"
            assert station_db.get_setting(conn, "_stopping") == "1"
            assert (
                station_db.get_setting(conn, "_platform_bitrate_restart_required")
                == "1"
            )
            assert (
                station_db.get_setting(conn, "_engine_suspect_since")
                == "2026-12-15T08:00:00Z"
            )
            assert raw("_engine_start_at") is None
            assert raw("_engine_start_synced") is None
            assert station_db.get_setting(conn, "engine_last_error")
            assert station_db.get_setting(conn, "_engine_last_error_id") == "err-maint-1"
        finally:
            conn.close()

        # A previous playing intent is also preserved when a start attempt fails.
        conn = station_db.open_db(env.settings)
        try:
            station_db.set_setting(conn, "desired_state", "playing")
            station_db.delete_setting(conn, "_stopping")
            station_db.delete_setting(conn, "_platform_bitrate_restart_required")
            station_db.delete_setting(conn, "_engine_suspect_since")
            conn.commit()
        finally:
            conn.close()
        failed_playing = client.post("/api/admin/station/start")
        assert failed_playing.status_code == 502, failed_playing.text
        conn = station_db.open_db(env.settings)
        try:
            def raw2(key: str):
                row = conn.execute(
                    "SELECT value FROM settings WHERE key = ?", (key,)
                ).fetchone()
                return row["value"] if row is not None else None

            assert station_db.get_setting(conn, "desired_state") == "playing"
            assert raw2("_stopping") is None
            assert raw2("_platform_bitrate_restart_required") is None
            assert raw2("_engine_start_at") is None
        finally:
            conn.close()
        assert env.runner.mutations == []


def test_station_remote_stop_failure_keeps_desired_and_sanitizes(tmp_path):
    gateway = _FakeGateway(
        http_error={
            "detail": {
                "code": "engine_lifecycle_failed",
                "message": "failed",
                "error_id": "err-stop-1",
                "correlation_id": "corr-stop-1",
            }
        }
    )
    env = _station_env(tmp_path, gateway=gateway)
    with TestClient(env.app) as client:
        env.client = client
        client.headers.update(env.headers)
        now = env.clock.now()
        conn = station_db.open_db(env.settings)
        try:
            station_db.set_setting(conn, "desired_state", "playing")
            conn.commit()
            failed = client.post("/api/admin/station/stop")
            assert failed.status_code == 502, failed.text
            detail = failed.json()["detail"]
            assert detail["code"] == "engine_stop_failed"
            assert detail["error_id"] == "err-stop-1"
            assert detail["correlation_id"] == "corr-stop-1"
            assert station_db.get_setting(conn, "desired_state") == "playing"
            assert not station_db.get_setting(conn, "_stopping")
            assert "RAW" not in (station_db.get_setting(conn, "engine_last_error") or "")
            assert env.runner.mutations == []
        finally:
            conn.close()


def test_station_lifecycle_operations_are_serialized_by_controller_lock(tmp_path):
    class SlowLifecycle:
        remote = True

        def __init__(self) -> None:
            self.calls: list[str] = []
            self.active = 0
            self.max_active = 0
            self.entered = threading.Event()
            self.release = threading.Event()
            self.lock = threading.Lock()

        def __call__(self, action: str):
            with self.lock:
                self.calls.append(action)
                self.active += 1
                self.max_active = max(self.max_active, self.active)
            self.entered.set()
            self.release.wait(5.0)
            with self.lock:
                self.active -= 1
            return EngineLifecycleResult(
                ok=True,
                action=action,
                error_id="",
                correlation_id="corr-slow-1",
                remote=True,
            )

    lifecycle = SlowLifecycle()
    env = _station_env(tmp_path, engine_lifecycle=lifecycle)
    env.settings.engine_socket.write_text("", encoding="utf-8")
    with TestClient(env.app):
        now = env.clock.now()
        results: list[dict] = []
        error: list[BaseException] = []

        def run_start():
            conn = station_db.open_db(env.settings)
            try:
                results.append(env.station.start(conn, now))
            except BaseException as exc:  # noqa: BLE001
                error.append(exc)
            finally:
                conn.close()

        thread_one = threading.Thread(target=run_start)
        thread_one.start()
        assert lifecycle.entered.wait(2.0)
        # Hold the controller lock from another thread: a concurrent lifecycle
        # operation must wait, not issue a second worker command.
        second_started = threading.Event()
        second_done = threading.Event()

        def run_second():
            second_started.set()
            run_start()
            second_done.set()

        thread_two = threading.Thread(target=run_second)
        thread_two.start()
        assert second_started.wait(2.0)
        time.sleep(0.1)
        assert len(lifecycle.calls) == 1
        assert lifecycle.max_active == 1
        lifecycle.release.set()
        thread_one.join(timeout=5.0)
        thread_two.join(timeout=5.0)
        assert not error
        assert len(lifecycle.calls) == 2
        assert lifecycle.max_active == 1
        assert len(results) == 2


# ---------------------------------------------------------------------------
# Gateway + real station runtime seam
# ---------------------------------------------------------------------------


def test_station_to_gateway_to_worker_seam_updates_both_dbs(tmp_path):
    randomness.reset_state()
    with platform_env(tmp_path) as env:
        station = create_station(
            env,
            name="Тестовое радио",
            slug="seam-radio",
            icon="Orbit",
            color="#B9A5E8",
        )["station"]
        sid = station["id"]
        slug = station["slug"]
        token = derive_station_token(load_platform_secret(env.settings), sid)
        station_root = tmp_path / "runtime-station"
        settings = _station_settings(
            station_root,
            platform_base_url="http://gateway.invalid",
            platform_token=token,
            station_id=sid,
            slug=slug,
        )
        settings.engine_socket.parent.mkdir(parents=True, exist_ok=True)
        settings.engine_socket.write_text("", encoding="utf-8")
        clock = _FakeClock()
        engine = FakeEngine()
        icecast = FakeIcecast()
        runner = _AuthFailRunner(active=True)

        class GatewayForwarder:
            remote = True

            def __init__(self, opener) -> None:
                self.opener = opener

            def __call__(self, request, timeout):
                return self.opener(request, timeout)

        gateway_calls: list[dict] = []

        def forward(request, timeout):
            payload = json.loads((request.data or b"{}").decode("utf-8"))
            headers = {
                key: value
                for key, value in request.header_items()
                if key.lower() not in ("host", "content-length")
            }
            gateway_calls.append(
                {
                    "payload": payload,
                    "headers": {k.lower(): v for k, v in headers.items()},
                }
            )
            parsed = urlsplit(request.full_url)
            response = env.client.post(
                parsed.path, content=request.data, headers=headers
            )
            return _LifecycleResponse(response.status_code, response.content)

        remote = RemoteEngineLifecycle(settings, opener=forward)
        station_controller = StationController(
            settings,
            clock,
            engine=engine,
            icecast=icecast,
            runner=runner,
            audio_probe=lambda *_: None,
            engine_lifecycle=remote,
        )
        station_app = create_app(
            settings=settings,
            clock=clock,
            station=station_controller,
            engine=engine,
            icecast=icecast,
        )
        headers = {"X-VD-Platform-Token": token, "X-VD-Station-Id": sid}
        env.runner.calls.clear()
        with TestClient(station_app) as station_client:
            station_client.headers.update(headers)
            track = upload_and_get(
                station_client,
                write_mp3(settings.music_dir.parent / "seam-one.mp3", title="Seam One"),
            )
            playlist = make_playlist(station_client, "Seam", [track["id"]])
            played = station_client.post(
                f"/api/admin/playlists/{playlist['id']}/play",
                json={"mode": "now", "state_revision": live_revision(station_client)},
            )
            assert played.status_code == 200, played.text
            body = played.json()
            assert body["started"] is True
            assert body["engine_synced"] is True
            assert body["station"]["desired"] == "playing"
            assert gateway_calls
            assert gateway_calls[-1]["payload"] == {
                "station_id": sid,
                "action": "start_engine",
            }
            assert gateway_calls[-1]["headers"]["x-vd-platform-token"] == token
            assert gateway_calls[-1]["headers"]["x-vd-station-id"] == sid
            assert env.runner.calls == [("start_engine", sid)]
            assert runner.mutations == []

            platform_row = _platform_station_row(env, sid)
            assert platform_row["desired_state"] == "playing"
            assert platform_row["observed_state"] == "running"
            assert platform_row["last_lifecycle_error"] is None
            conn = station_db.open_db(settings)
            try:
                assert station_db.get_setting(conn, "desired_state") == "playing"
            finally:
                conn.close()

            # Platform lifecycle endpoint (worker start/stop/restart) updates
            # the same platform columns and uses only its fixed actions.
            env.runner.calls.clear()
            stopped = env.client.post(
                f"/api/admin/stations/{slug}/stop",
                headers=env.owner_headers,
            )
            assert stopped.status_code == 200, stopped.text
            assert ("stop", sid) in env.runner.calls
            platform_row = _platform_station_row(env, sid)
            assert platform_row["desired_state"] == "stopped"
            assert platform_row["observed_state"] == "stopped"
            restarted = env.client.post(
                f"/api/admin/stations/{slug}/start",
                headers=env.owner_headers,
            )
            assert restarted.status_code == 200, restarted.text
            assert ("start", sid) in env.runner.calls
            platform_row = _platform_station_row(env, sid)
            assert platform_row["desired_state"] == "playing"
            assert platform_row["observed_state"] == "running"

            # Station backend stop/start agreement: both DBs converge and only
            # the fixed station-scoped engine actions reach the worker.
            env.runner.calls.clear()
            station_stopped = station_client.post("/api/admin/station/stop")
            assert station_stopped.status_code == 200, station_stopped.text
            assert env.runner.calls == [("stop_engine", sid)]
            platform_row = _platform_station_row(env, sid)
            assert platform_row["desired_state"] == "stopped"
            assert platform_row["observed_state"] == "stopped"
            conn = station_db.open_db(settings)
            try:
                assert station_db.get_setting(conn, "desired_state") == "stopped"
            finally:
                conn.close()
            assert runner.mutations == []
    randomness.reset_state()
