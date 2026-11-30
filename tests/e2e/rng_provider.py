#!/usr/bin/env python3
"""Deterministic QRNG provider for the isolated E2E stand only.

The backend now keeps one independent, consume-once buffer per source:

* LfDR: ``GET /qrng_api/qrng?length=N&format=HEX`` -> ``{"qrn": <hex>, "length": N}``
* ANU:  ``GET /anu?length=N&type=uint8``            -> ``{"data": [int, ...]}``
        A request must carry a non-empty ``x-api-key``; a key starting with
        ``e2e-anu-bad`` is answered with 401 so key-refusal can be exercised.

Every byte at absolute stream offset ``i`` is a pure function of ``i`` and the
source (two different deterministic streams).  A block request therefore returns
exactly the next slice of the infinite stream, and the test can reconstruct the
bytes the backend consumed from ``served - buffered_bytes``.  That is what makes
the one-shot (never reuse consumed bytes) property observable.

The provider only listens on loopback and never contacts a real endpoint.
"""

from __future__ import annotations

import argparse
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

LFDR_PATH = "/qrng_api/qrng"
ANU_PATH = "/anu"
STATUS_PATH = "/status"
PROBE_PATH = "/fallback-probe"

MAX_REQUEST_BYTES = 65536
REJECT_KEY_PREFIX = "e2e-anu-bad"
# 251 is prime and every byte stays < 252, so a Fisher-Yates pass over up to
# eight ids never hits a rejection and consumes exactly one byte per swap.
STREAM_MODULUS = 251
STREAM_SALTS = {"lfdr": (37, 11), "anu": (53, 7)}
SOURCES = ("lfdr", "anu")

PROBE_MARKER = "local-fallback-probe.enabled"


def _stream_byte(source: str, index: int) -> int:
    mul, add = STREAM_SALTS[source]
    return (index * mul + add) % STREAM_MODULUS


def stream_bytes(source: str, start: int, length: int) -> bytes:
    """Return ``length`` bytes of the deterministic stream from absolute offset."""

    if source not in STREAM_SALTS:
        raise ValueError(f"unknown source {source!r}")
    if start < 0 or length < 0:
        raise ValueError("stream offset/length must be non-negative")
    return bytes(_stream_byte(source, start + step) for step in range(length))


class ProviderState:
    def __init__(self, state_file: Path, default_bytes: int) -> None:
        self.state_file = state_file
        self.default_bytes = default_bytes
        self.lock = threading.RLock()
        self.started_at = time.time()
        self.fallback_probe_active = False
        self.sources = {
            source: {
                "started": 0,
                "completed": 0,
                "rejected": 0,
                "in_flight": 0,
                "served": 0,
                "last_path": None,
                "last_completed_path": None,
                "last_completed_at": None,
                "last_rejected_at": None,
            }
            for source in SOURCES
        }

    def _write_state_locked(self) -> None:
        payload = {
            "provider": "vdr-e2e-deterministic",
            "pattern": "deterministic-stream",
            "modulus": STREAM_MODULUS,
            "default_bytes": self.default_bytes,
            "started_at": self.started_at,
            "fallback_probe_active": self.fallback_probe_active,
            "sources": {
                source: dict(values) for source, values in self.sources.items()
            },
        }
        try:
            self.state_file.write_text(json.dumps(payload), encoding="utf-8")
        except OSError:
            # Diagnostics only; a read-only state path must not stop the server.
            pass

    def begin_request(self, source: str, path: str) -> None:
        with self.lock:
            entry = self.sources[source]
            entry["started"] += 1
            entry["in_flight"] += 1
            entry["last_path"] = path
            self._write_state_locked()

    def serve(self, source: str, path: str, length: int) -> bytes:
        with self.lock:
            entry = self.sources[source]
            data = stream_bytes(source, int(entry["served"]), length)
            entry["served"] = int(entry["served"]) + length
            entry["completed"] += 1
            entry["in_flight"] = max(0, int(entry["in_flight"]) - 1)
            entry["last_completed_path"] = path
            entry["last_completed_at"] = time.time()
            self._write_state_locked()
            return data

    def reject(self, source: str, path: str) -> None:
        with self.lock:
            entry = self.sources[source]
            entry["rejected"] += 1
            entry["in_flight"] = max(0, int(entry["in_flight"]) - 1)
            entry["last_rejected_at"] = time.time()
            self._write_state_locked()

    def finish_without_data(self, source: str) -> None:
        with self.lock:
            entry = self.sources[source]
            entry["in_flight"] = max(0, int(entry["in_flight"]) - 1)
            self._write_state_locked()

    def status(self) -> dict:
        with self.lock:
            return {
                "provider": "vdr-e2e-deterministic",
                "pattern": "deterministic-stream",
                "modulus": STREAM_MODULUS,
                "default_bytes": self.default_bytes,
                "started_at": self.started_at,
                "fallback_probe_active": self.fallback_probe_active,
                "sources": {
                    source: dict(values) for source, values in self.sources.items()
                },
            }

    def set_fallback_probe(self, enabled: bool) -> None:
        with self.lock:
            self.fallback_probe_active = enabled
            marker = self.state_file.parent / PROBE_MARKER
            try:
                if enabled:
                    marker.write_text(str(time.time()), encoding="utf-8")
                else:
                    marker.unlink(missing_ok=True)
            except OSError:
                pass
            self._write_state_locked()


class Handler(BaseHTTPRequestHandler):
    server_version = "VDR-E2E-RNG/2"

    def log_message(self, _format: str, *_args) -> None:
        pass

    @property
    def state(self) -> ProviderState:
        return self.server.provider_state  # type: ignore[attr-defined]

    def _json(self, payload: dict, status: int = 200) -> None:
        body = json.dumps(payload, separators=(",", ":")).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)
        self.wfile.flush()

    def _length(self, query: dict) -> int | None:
        raw = query.get("length", [str(self.state.default_bytes)])[0]
        try:
            length = int(raw)
        except (TypeError, ValueError):
            return None
        if not 1 <= length <= MAX_REQUEST_BYTES:
            return None
        return length

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path
        query = parse_qs(parsed.query)
        if path == STATUS_PATH:
            self._json(self.state.status())
            return
        if path == PROBE_PATH:
            enabled = query.get("enabled", ["0"])[0] == "1"
            self.state.set_fallback_probe(enabled)
            self._json({"fallback_probe_active": enabled})
            return
        if path not in (LFDR_PATH, ANU_PATH):
            self.send_error(404)
            return
        source = "lfdr" if path == LFDR_PATH else "anu"
        length = self._length(query)
        if length is None:
            self.send_error(400, "invalid length")
            return
        self.state.begin_request(source, path)
        if source == "anu":
            key = (self.headers.get("x-api-key") or "").strip()
            if not key or key.startswith(REJECT_KEY_PREFIX):
                self.state.reject(source, path)
                self._json({"detail": "anu key rejected"}, status=401)
                return
        try:
            data = self.state.serve(source, path, length)
        except Exception:
            self.state.finish_without_data(source)
            raise
        if source == "lfdr":
            self._json({"qrn": data.hex(), "length": length})
        else:
            self._json({"data": list(data)})


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=8302)
    parser.add_argument("--state", type=Path, required=True)
    parser.add_argument("--bytes", type=int, default=1024)
    args = parser.parse_args()
    if args.bytes < 5:
        parser.error("--bytes must provide at least five bytes for the E2E permutation")

    args.state.parent.mkdir(parents=True, exist_ok=True)
    provider_state = ProviderState(args.state, args.bytes)
    server = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    server.daemon_threads = True
    server.provider_state = provider_state  # type: ignore[attr-defined]
    print(
        f"e2e deterministic QRNG (lfdr+anu streams) on 127.0.0.1:{args.port}",
        flush=True,
    )
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        return 0
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
