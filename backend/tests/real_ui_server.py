"""Real FastAPI server for UI-04 browser checks (local only, no production).

Runs the actual application with an isolated temporary database and the same
test seams used by backend/tests: fake systemctl unit state, fake engine sync and
a tiny Icecast status endpoint whose mount can be toggled over HTTP.

The Playwright spec reads ``VD_UI04_STATE_FILE`` to discover the temporary
directories and the internal token. Nothing here is imported by the app.
"""

from __future__ import annotations

import atexit
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import uvicorn

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import auth, db  # noqa: E402
from app import station as station_module  # noqa: E402
from app.config import Settings  # noqa: E402
from app.icecast import IcecastClient  # noqa: E402
from app.main import create_app  # noqa: E402
from app.station import StationController  # noqa: E402
from app.util import Clock  # noqa: E402

# Ускоряем только тестовый переход starting -> reconnecting.
station_module.STARTING_GRACE_SECONDS = 1

ADMIN_PASSWORD = "correct-horse-9"
INTERNAL_TOKEN = "ui04-internal-token"
BACKEND_PORT = 8100
ICECAST_PORT = 8101

MOUNT = {"on": False, "title": "UI-04 technical tone"}
CONTROL = {"unit": None}
SERVER_ROOT: Path | None = None


def cleanup_server_root() -> None:
    global SERVER_ROOT
    if SERVER_ROOT is not None:
        shutil.rmtree(SERVER_ROOT, ignore_errors=True)
        SERVER_ROOT = None


class FakeRunner:
    """Simulated `systemctl` unit state; start/stop act like the real unit."""

    def __init__(self) -> None:
        self.units: dict[str, str] = {}
        self.lock = threading.Lock()

    def __call__(self, command, capture_output=True, text=True, timeout=None, env=None):
        with self.lock:
            if "ActiveEnterTimestamp" in command:
                return subprocess.CompletedProcess(
                    command,
                    0,
                    "ActiveEnterTimestamp=Wed 2026-12-02 09:00:00 UTC\n",
                    "",
                )
            action = command[-2]
            unit = command[-1]
            if action == "is-active":
                state = CONTROL["unit"] or self.units.get(unit, "inactive")
                code = 0 if state == "active" else 3
                return subprocess.CompletedProcess(command, code, state + "\n", "")
            if action == "start":
                CONTROL["unit"] = None
                self.units[unit] = "active"
                return subprocess.CompletedProcess(command, 0, "", "")
            if action == "stop":
                CONTROL["unit"] = None
                self.units[unit] = "inactive"
                return subprocess.CompletedProcess(command, 0, "", "")
            if action == "restart":
                CONTROL["unit"] = None
                self.units[unit] = "active"
                return subprocess.CompletedProcess(command, 0, "", "")
            return subprocess.CompletedProcess(command, 0, "", "")


class FakeEngine:
    def __init__(self) -> None:
        self.sync_calls = 0

    def sync(self) -> bool:
        self.sync_calls += 1
        return True

    def sync_report(self, expected_ids=None) -> dict:
        self.sync_calls += 1
        ids = list(expected_ids or [])
        reply = "\n".join(["OK"] + [f"ok {identifier}" for identifier in ids] + ["END"])
        return {"ok": True, "resolved": len(ids), "failed": 0, "reply": reply}

    def skip(self) -> bool:
        return True

    def command(self, _name: str):
        return True, "OK\nEND"


def icecast_handler():
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args):  # noqa: D401 - silence test server
            return

        def _json(self, payload: dict, status: int = 200) -> None:
            body = json.dumps(payload).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):  # noqa: N802 - BaseHTTPRequestHandler API
            parsed = urlparse(self.path)
            if parsed.path == "/status-json.xsl":
                if not MOUNT["on"]:
                    return self._json({"icestats": {}})
                return self._json(
                    {
                        "icestats": {
                            "source": {
                                "listenurl": f"http://127.0.0.1:{ICECAST_PORT}/radio.mp3",
                                "listeners": 1,
                                "bitrate": 128,
                                "title": MOUNT["title"],
                            }
                        }
                    }
                )
            if parsed.path == "/control":
                query = parse_qs(parsed.query)
                if query.get("shutdown") == ["1"]:
                    self._json({"ok": True})
                    # Playwright завершает стенд без graceful-сигнала на Windows:
                    # отдельный control-запрос гарантированно убирает temp-корень.
                    threading.Timer(0.2, lambda: (cleanup_server_root(), os._exit(0))).start()
                    return
                if "mount" in query:
                    MOUNT["on"] = query["mount"][0] == "1"
                if "title" in query:
                    MOUNT["title"] = query["title"][0]
                if "unit" in query:
                    value = query["unit"][0]
                    CONTROL["unit"] = None if value in ("", "auto") else value
                return self._json(
                    {"mount": MOUNT["on"], "title": MOUNT["title"], "unit": CONTROL["unit"]}
                )
            return self._json({"error": "not found"}, 404)

    return Handler


def write_state(path: Path, settings: Settings) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(
            {
                "queue_link_dir": str(settings.queue_link_dir),
                "internal_token": INTERNAL_TOKEN,
                "admin_password": ADMIN_PASSWORD,
                "backend": f"http://127.0.0.1:{BACKEND_PORT}",
            }
        ),
        encoding="utf-8",
    )


def main() -> None:
    global SERVER_ROOT
    # Стенд может быть убит Playwright'ом без graceful-finally; подчищаем
    # собственные временные каталоги прошлых запусков при старте.
    for stale in Path(tempfile.gettempdir()).glob("vd-ui04-real-*"):
        try:
            if stale.is_dir():
                shutil.rmtree(stale, ignore_errors=True)
        except OSError:
            pass
    root = Path(tempfile.mkdtemp(prefix="vd-ui04-real-"))
    SERVER_ROOT = root
    cleaned = {"done": False}

    def cleanup() -> None:
        if cleaned["done"]:
            return
        cleaned["done"] = True
        cleanup_server_root()

    atexit.register(cleanup)

    def on_signal(_signum, _frame):
        cleanup()
        raise SystemExit(0)

    for sig in (signal.SIGTERM, signal.SIGINT):
        try:
            signal.signal(sig, on_signal)
        except (OSError, ValueError):
            pass

    settings = Settings(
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
        internal_token=INTERNAL_TOKEN,
        public_base_url=f"http://127.0.0.1:{BACKEND_PORT}",
        backend_url=f"http://127.0.0.1:{BACKEND_PORT}",
        icecast_stats_url=f"http://127.0.0.1:{ICECAST_PORT}/status-json.xsl",
        icecast_admin_user="admin",
        icecast_admin_password="icecast-secret",
        secure_cookies=False,
        scheduler_tick=0.5,
        unit_state_ttl=0.0,
        frontend_dist=root / "frontend",
        log_dir=root / "logs",
        min_free_bytes=0,
        scheduler_enabled=False,
        station_sudo=False,
        engine_start_grace=3.0,
        lfdr_api_url="",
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
    db.init_db(settings)
    conn = db.open_db(settings)
    try:
        auth.set_admin_password(conn, ADMIN_PASSWORD, datetime.now(timezone.utc))
        conn.commit()
    finally:
        conn.close()

    state_file = Path(
        os.environ.get("VD_UI04_STATE_FILE", root / "state.json")
    )
    write_state(state_file, settings)

    icecast_server = ThreadingHTTPServer(("127.0.0.1", ICECAST_PORT), icecast_handler())
    threading.Thread(target=icecast_server.serve_forever, daemon=True).start()

    clock = Clock()
    engine = FakeEngine()
    icecast = IcecastClient(settings, ttl=0.0)
    station = StationController(
        settings,
        clock,
        engine=engine,
        icecast=icecast,
        runner=FakeRunner(),
        audio_probe=lambda *_: None,
    )
    app = create_app(
        settings=settings, clock=clock, station=station, engine=engine, icecast=icecast
    )
    try:
        uvicorn.run(app, host="127.0.0.1", port=BACKEND_PORT, log_level="warning")
    finally:
        icecast_server.shutdown()
        cleanup()


if __name__ == "__main__":
    main()
