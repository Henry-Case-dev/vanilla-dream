#!/usr/bin/env python3
"""Deterministic QRNG provider for the isolated E2E stand only.

The backend consumes this endpoint through ``VD_LFDR_API_URL``.  It returns a
completed, all-zero byte snapshot, so Fisher-Yates has one reproducible outcome
and the E2E flow can prove that the prepared order reached the real engine.
"""

from __future__ import annotations

import argparse
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse


class ProviderState:
    def __init__(self, byte_count: int, state_file: Path) -> None:
        self.data = bytes(byte_count)
        self.state_file = state_file
        self.lock = threading.Lock()
        self.started = 0
        self.completed = 0
        self.in_flight = 0
        self.last_completed_at = None
        self.last_path = None
        self.last_completed_path = None
        self.fallback_probe_active = False
        self.started_at = time.time()

    def _write_state(self) -> None:
        payload = {
            "started": self.started,
            "completed": self.completed,
            "in_flight": self.in_flight,
            "last_path": self.last_path,
            "last_completed_path": self.last_completed_path,
            "bytes": len(self.data),
            "pattern": "zero",
            "started_at": self.started_at,
            "last_completed_at": self.last_completed_at,
        }
        self.state_file.write_text(json.dumps(payload), encoding="utf-8")

    def begin_request(self, path: str) -> None:
        with self.lock:
            self.started += 1
            self.in_flight += 1
            self.last_path = path
            self._write_state()

    def finish_request(self, path: str, completed: bool) -> None:
        with self.lock:
            self.in_flight = max(0, self.in_flight - 1)
            if completed:
                self.completed += 1
                self.last_completed_at = time.time()
                self.last_completed_path = path
            self._write_state()

    def status(self) -> dict:
        with self.lock:
            return {
                "started": self.started,
                "completed": self.completed,
                "in_flight": self.in_flight,
                "bytes": len(self.data),
                "pattern": "zero",
                "started_at": self.started_at,
                "last_completed_at": self.last_completed_at,
                "last_path": self.last_path,
                "last_completed_path": self.last_completed_path,
                "fallback_probe_active": self.fallback_probe_active,
            }

    def set_fallback_probe(self, enabled: bool) -> None:
        with self.lock:
            self.fallback_probe_active = enabled
            marker = self.state_file.parent / "local-fallback-probe.enabled"
            if enabled:
                marker.write_text(str(time.time()), encoding="utf-8")
            else:
                marker.unlink(missing_ok=True)


class Handler(BaseHTTPRequestHandler):
    server_version = "VDR-E2E-RNG/1"

    def log_message(self, _format: str, *_args) -> None:
        pass

    @property
    def state(self) -> ProviderState:
        return self.server.provider_state  # type: ignore[attr-defined]

    def _json(self, payload: dict) -> None:
        body = json.dumps(payload, separators=(",", ":")).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)
        self.wfile.flush()

    def do_GET(self) -> None:
        path = urlparse(self.path).path
        if path == "/status":
            self._json(self.state.status())
            return
        if path == "/fallback-probe":
            enabled = parse_qs(urlparse(self.path).query).get("enabled", ["0"])[0] == "1"
            self.state.set_fallback_probe(enabled)
            self._json({"fallback_probe_active": enabled})
            return
        if path != "/qrng_api/qrng":
            self.send_error(404)
            return
        self.state.begin_request(path)
        completed = False
        try:
            self._json({"qrn": self.state.data.hex()})
            completed = True
        finally:
            self.state.finish_request(path, completed)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=8302)
    parser.add_argument("--state", type=Path, required=True)
    parser.add_argument("--bytes", type=int, default=1024)
    args = parser.parse_args()
    if args.bytes < 5:
        parser.error("--bytes must provide at least five bytes for the E2E permutation")

    args.state.parent.mkdir(parents=True, exist_ok=True)
    provider_state = ProviderState(args.bytes, args.state)
    server = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    server.provider_state = provider_state  # type: ignore[attr-defined]
    print(f"e2e deterministic QRNG on 127.0.0.1:{args.port}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        return 0
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
