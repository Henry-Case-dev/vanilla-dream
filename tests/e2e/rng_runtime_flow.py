#!/usr/bin/env python3
"""VD-RADIO-STABILITY-05: per-source QRNG buffers to real playback.

Intended for the isolated stand created by ``harness_setup.sh``.  The loopback
provider serves two independent deterministic streams:

* LfDR via ``VD_LFDR_API_URL`` (``/qrng_api/qrng``)
* ANU via ``VD_ANU_API_URL`` (``/anu``, key checked by the provider)

The backend now issues bytes from one consume-once buffer per source.  This flow
reads ``served`` (provider) and ``buffered_bytes`` (backend status) to reconstruct
the exact stream offset of every shuffle, then verifies the resulting queue order
against a mirrored Fisher-Yates.  Reusing already consumed bytes would produce a
different order and fail.

    python tests/e2e/rng_runtime_flow.py --base http://127.0.0.1:18080 \
        --password e2e-owner-password --fixtures /srv/vdr-e2e/fixtures

The flow always removes only its own playlists and the tracks it created in this
run.  It never resets the stand and never touches production.
"""

from __future__ import annotations

import argparse
import http.client
import importlib.util
import json
import queue
import re
import socket
import sys
import threading
import time
import urllib.request
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

try:  # The provider module lives next to this flow.
    from rng_provider import stream_bytes
except ImportError:  # pragma: no cover - only when run from another directory
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from rng_provider import stream_bytes  # type: ignore[no-redef]


RESULTS: list[tuple[str, bool, str]] = []
ANU_GOOD_KEY = "e2e-anu-good"
ANU_REPLACEMENT_KEY = "e2e-anu-good-2"
ANU_BAD_KEY = "e2e-anu-bad"


def check(name: str, ok: bool, detail: str = "") -> bool:
    RESULTS.append((name, bool(ok), detail))
    print(f"[{'PASS' if ok else 'FAIL'}] {name}" + (f" — {detail}" if detail else ""))
    return bool(ok)


class Client:
    def __init__(self, base: str) -> None:
        self.base = base.rstrip("/")
        self.cookie: str = ""
        self.csrf: str = ""

    @staticmethod
    def _read_response(response, deadline: float) -> bytes:
        chunks = []
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("HTTP response deadline expired")
            if getattr(response, "length", None) == 0:
                return b"".join(chunks)
            response_file = getattr(response, "fp", None)
            raw_stream = getattr(response_file, "raw", None)
            if raw_stream is None:
                response_file = getattr(response_file, "fp", None)
                raw_stream = getattr(response_file, "raw", None)
            response_socket = getattr(raw_stream, "_sock", None)
            if response_socket is not None:
                try:
                    response_socket.settimeout(remaining)
                except OSError:
                    # Preserve buffered data if HTTPConnection detached its
                    # socket after parsing a close-delimited response.
                    pass
            chunk = response.read1(65536)
            if time.monotonic() > deadline:
                raise TimeoutError("HTTP response deadline expired")
            if not chunk:
                return b"".join(chunks)
            chunks.append(chunk)

    @staticmethod
    def _perform_request(request, deadline: float) -> tuple[int, bytes, dict[str, str]]:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return 599, b"request deadline expired", {}

        parsed = urlsplit(request.full_url)
        if parsed.scheme not in ("http", "https") or not parsed.hostname:
            raise ValueError("HTTP client requires an absolute HTTP or HTTPS URL")
        connection_type = (
            http.client.HTTPSConnection
            if parsed.scheme == "https"
            else http.client.HTTPConnection
        )
        connection = connection_type(
            parsed.hostname,
            parsed.port,
            timeout=remaining,
        )
        path = parsed.path or "/"
        if parsed.query:
            path += "?" + parsed.query
        result: queue.Queue = queue.Queue(maxsize=1)
        response_socket = None
        active_response = [None]

        def run_request() -> None:
            nonlocal response_socket
            response = None
            try:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError("HTTP request deadline expired")
                connection.timeout = remaining
                connection.connect()
                response_socket = connection.sock
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError("HTTP request deadline expired")
                if connection.sock is None:
                    raise OSError("HTTP request socket is unavailable")
                connection.sock.settimeout(remaining)
                connection.request(
                    request.get_method(),
                    path,
                    body=request.data,
                    headers=dict(request.header_items()),
                )
                response = connection.getresponse()
                active_response[0] = response
                raw = Client._read_response(response, deadline)
                result.put((response.status, raw, dict(response.getheaders())))
            except Exception as exc:
                result.put(exc)
            finally:
                try:
                    if response is not None:
                        response.close()
                finally:
                    connection.close()

        worker = threading.Thread(target=run_request, daemon=True)
        worker.start()
        worker.join(max(0.0, deadline - time.monotonic()))
        if worker.is_alive():
            # Shutting down the socket interrupts stalled writes and reads.
            if response_socket is not None:
                try:
                    response_socket.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
                connection.close()
            response = active_response[0]
            if response is not None:
                response.close()
            worker.join(0.05)
            return 599, b"HTTP response deadline expired", {}

        outcome = result.get_nowait()
        if isinstance(outcome, Exception):
            return 599, repr(outcome).encode(), {}
        return outcome

    def request(
        self,
        method: str,
        path: str,
        payload: Any = None,
        timeout: float = 60.0,
        deadline: float | None = None,
    ):
        started_at = time.monotonic()
        request_deadline = started_at + timeout
        if deadline is not None:
            request_deadline = min(request_deadline, deadline)
        if request_deadline <= time.monotonic():
            return 599, b"request deadline expired", {}
        body = json.dumps(payload).encode() if payload is not None else None
        request = urllib.request.Request(self.base + path, data=body, method=method)
        if body is not None:
            request.add_header("Content-Type", "application/json")
        if self.cookie:
            request.add_header("Cookie", self.cookie)
        if self.csrf and method not in ("GET", "HEAD"):
            request.add_header("X-CSRF-Token", self.csrf)
        return self._perform_request(request, request_deadline)

    def json(
        self,
        method: str,
        path: str,
        payload: Any = None,
        timeout: float = 15.0,
        deadline: float | None = None,
    ) -> tuple[int, Any]:
        status, raw, _headers = self.request(method, path, payload, timeout, deadline)
        try:
            return status, json.loads(raw or b"null")
        except json.JSONDecodeError:
            return status, raw.decode("utf-8", "replace")

    def login(self, password: str) -> None:
        status, raw, headers = self.request(
            "POST", "/api/auth/login", {"password": password}, timeout=15.0
        )
        if status != 200:
            raise RuntimeError(f"login failed: {status} {raw[:200]!r}")
        cookie = next(
            (
                value
                for name, value in headers.items()
                if name.casefold() == "set-cookie"
            ),
            "",
        )
        self.cookie = cookie.split(";", 1)[0]
        payload = json.loads(raw or b"{}")
        self.csrf = str(payload.get("csrf_token") or "")
        if not self.csrf:
            raise RuntimeError("login returned no CSRF token")

    def upload(
        self, path: Path, batch: str, timeout: float = 180.0
    ) -> tuple[int, Any]:
        upload_deadline = time.monotonic() + timeout
        boundary = "----vdr-rng-" + uuid.uuid4().hex
        content = path.read_bytes()
        body = b"".join(
            [
                f"--{boundary}\r\n".encode(),
                f'Content-Disposition: form-data; name="file"; filename="{path.name}"\r\n'.encode(),
                b"Content-Type: audio/mpeg\r\n\r\n",
                content,
                f"\r\n--{boundary}\r\n".encode(),
                f'Content-Disposition: form-data; name="batch_id"\r\n\r\n{batch}\r\n'.encode(),
                f"--{boundary}--\r\n".encode(),
            ]
        )
        request = urllib.request.Request(
            self.base + "/api/admin/tracks/upload", data=body, method="POST"
        )
        request.add_header("Content-Type", f"multipart/form-data; boundary={boundary}")
        request.add_header("Cookie", self.cookie)
        request.add_header("X-CSRF-Token", self.csrf)
        status, raw, _headers = self._perform_request(request, upload_deadline)
        try:
            return status, json.loads(raw or b"null")
        except json.JSONDecodeError:
            return status, raw.decode("utf-8", "replace")

    def wait(self, predicate, timeout: float = 45.0, interval: float = 0.5):
        deadline = time.monotonic() + timeout
        last = None
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return last
            last = predicate(deadline)
            if last:
                return last
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return last
            time.sleep(min(interval, remaining))


# ---------------------------------------------------------------------------
# Provider / backend status helpers
# ---------------------------------------------------------------------------


def provider_status(api: Client, path: str, deadline: float | None = None) -> dict:
    status, payload = api.json("GET", path, timeout=2.0, deadline=deadline)
    if status != 200 or not isinstance(payload, dict):
        raise RuntimeError(f"provider status failed: {status} {payload}")
    return payload


def provider_source(
    api: Client, path: str, source: str, deadline: float | None = None
) -> dict:
    payload = provider_status(api, path, deadline)
    entry = (payload.get("sources") or {}).get(source)
    if not isinstance(entry, dict):
        raise RuntimeError(f"provider exposed no {source} counters: {payload}")
    return entry


def qrng_status(api: Client, deadline: float | None = None) -> dict:
    status, payload = api.json(
        "GET", "/api/admin/settings/qrng", timeout=5.0, deadline=deadline
    )
    if status != 200 or not isinstance(payload, dict):
        raise RuntimeError(f"qrng status failed: {status} {payload}")
    return payload


def source_consumed(
    api: Client, provider_path: str, source: str, deadline: float | None = None
) -> int:
    """Bytes already issued to the backend for ``source`` (served - buffered).

    The provider halves are read around the backend read; a background refill can
    append bytes but never changes the consumed prefix, so requiring equal
    ``served`` on both sides makes the subtraction race-free.
    """

    last = None
    for _ in range(60):
        first = provider_source(api, provider_path, source, deadline)
        qrng_first = qrng_status(api, deadline)
        second = provider_source(api, provider_path, source, deadline)
        qrng_second = qrng_status(api, deadline)
        served = int(second.get("served") or 0)
        buffered = int(
            ((qrng_second.get("sources") or {}).get(source) or {}).get(
                "buffered_bytes"
            )
            or 0
        )
        buffered_first = int(
            ((qrng_first.get("sources") or {}).get(source) or {}).get(
                "buffered_bytes"
            )
            or 0
        )
        if (
            int(first.get("served") or 0) == served
            and buffered_first == buffered
            and served >= buffered
        ):
            return served - buffered
        last = (int(first.get("served") or 0), served, buffered_first, buffered)
        time.sleep(0.1)
    raise RuntimeError(f"provider/buffer counters never stabilised for {source}: {last}")


def set_local_fallback_probe(api: Client, path: str, enabled: bool) -> dict:
    value = "1" if enabled else "0"
    status, payload = api.json("GET", f"{path}?enabled={value}", timeout=3.0)
    if status != 200 or not isinstance(payload, dict):
        raise RuntimeError(f"local fallback probe toggle failed: {status} {payload}")
    if payload.get("fallback_probe_active") is not enabled:
        raise RuntimeError(f"local fallback probe state did not change: {payload}")
    return payload


def now_playing(api: Client, deadline: float | None = None) -> dict | None:
    status, payload = api.json(
        "GET", "/api/public/now-playing", timeout=5.0, deadline=deadline
    )
    return payload if status == 200 and isinstance(payload, dict) else None


def fetch_queue(api: Client, deadline: float | None = None) -> dict:
    status, payload = api.json(
        "GET", "/api/admin/queue", timeout=10.0, deadline=deadline
    )
    if status != 200 or not isinstance(payload, dict):
        raise RuntimeError(f"queue unavailable: {status} {payload}")
    return payload


def queue_item_ids(queue: dict) -> list[str]:
    return [
        str((item.get("track") or {}).get("id"))
        for item in (queue.get("items") or [])
    ]


def target_source_ready(
    api: Client, target_id: str, track_ids: set[str], deadline: float
) -> dict | None:
    snapshot = now_playing(api, deadline)
    if (
        snapshot
        and (snapshot.get("source") or {}).get("playlist_id") == target_id
        and (snapshot.get("track") or {}).get("id") in track_ids
    ):
        return snapshot
    return None


def station_state_ready(
    api: Client,
    desired: str,
    was_on_air: bool,
    deadline: float,
) -> dict | None:
    snapshot = now_playing(api, deadline)
    if not snapshot:
        return None
    station = snapshot.get("station") or {}
    if (
        station.get("desired") == desired
        and (station.get("status") == "on_air") == was_on_air
    ):
        return snapshot
    return None


# ---------------------------------------------------------------------------
# Local deadline / proxy probes (kept from the original runtime flow)
# ---------------------------------------------------------------------------


class SlowHeadersHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, _format: str, *_args) -> None:
        pass

    def do_GET(self) -> None:
        if self.path == "/fast":
            body = b"ok"
            self.send_response(200)
            self.send_header("Set-Cookie", "session=deadline-probe; Path=/")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if self.path == "/error":
            body = b'{"detail":"conflict"}'
            self.send_response(409)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if self.path.startswith("/api/admin/uploads/"):
            batch_id = self.path.rsplit("/", 1)[-1]
            items = self.server.uploaded_batches.get(batch_id, [])
            body = json.dumps({"batch": {"items": items}}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if self.path == "/slow-body":
            self.wfile.write(b"HTTP/1.0 200 OK\r\n\r\n")
            self.wfile.flush()
            self.close_connection = True
            for byte in b"01234567890123456789":
                try:
                    self.wfile.write(bytes((byte,)))
                    self.wfile.flush()
                except OSError:
                    self.server.client_disconnected.set()
                    return
                time.sleep(0.04)
            return
        self._send_slow_headers()

    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length", "0"))
        body = self.rfile.read(length) if length else b""
        match = re.search(rb'name="batch_id"\r\n\r\n([^\r\n]+)', body)
        if match:
            batch_id = match.group(1).decode("ascii")
            self.server.uploaded_batches[batch_id] = [
                {
                    "id": "owned-track",
                    "state": "added",
                    "filename": Path(__file__).name,
                }
            ]
        self._send_slow_headers()

    def _send_slow_headers(self) -> None:
        for byte in b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\nConnection: close\r\n\r\nok":
            try:
                self.wfile.write(bytes((byte,)))
                self.wfile.flush()
            except OSError:
                self.server.client_disconnected.set()
                return
            time.sleep(0.04)


class SlowHeadersServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, address, handler):
        self.uploaded_batches = {}
        self.client_disconnected = threading.Event()
        super().__init__(address, handler)

    def handle_error(self, _request, _client_address) -> None:
        # Client-side deadline closure is expected during this probe.
        pass


class LoginUpstreamHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, _format: str, *_args) -> None:
        pass

    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length", "0"))
        if length:
            self.rfile.read(length)
        body = json.dumps({"csrf_token": "local-csrf"}).encode()
        self.send_response(200)
        self.send_header("set-cookie", "session=local-proxy; Path=/")
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def check_proxy_http10_login() -> None:
    proxy_path = Path(__file__).with_name("harness_proxy.py")
    spec = importlib.util.spec_from_file_location("vdr_e2e_harness_proxy", proxy_path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load test proxy: {proxy_path}")
    proxy_module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(proxy_module)

    upstream = ThreadingHTTPServer(("127.0.0.1", 0), LoginUpstreamHandler)
    upstream.daemon_threads = True
    proxy_module.API = upstream.server_address
    proxy = ThreadingHTTPServer(("127.0.0.1", 0), proxy_module.Handler)
    proxy.daemon_threads = True
    upstream_thread = threading.Thread(target=upstream.serve_forever, daemon=True)
    proxy_thread = threading.Thread(target=proxy.serve_forever, daemon=True)
    upstream_thread.start()
    proxy_thread.start()

    try:
        client = Client(f"http://127.0.0.1:{proxy.server_port}")
        try:
            client.login("local-password")
        except Exception as exc:
            check("HTTP/1.0 proxy login reads body and lowercase cookie", False, repr(exc))
            return
        check(
            "HTTP/1.0 proxy login reads body and lowercase cookie",
            client.csrf == "local-csrf" and client.cookie == "session=local-proxy",
            f"csrf={client.csrf!r} cookie={client.cookie!r}",
        )

        connection = http.client.HTTPConnection(
            "127.0.0.1", proxy.server_port, timeout=2.0
        )
        response = None
        try:
            connection.request("POST", "/api/auth/login", body=b"")
            response = connection.getresponse()
            response_headers = dict(response.getheaders())
            close_delimited = response.will_close and response.length is None
            connection.sock = None
            response_body = Client._read_response(
                response, time.monotonic() + 2.0
            )
            check(
                "close-delimited proxy body survives a detached connection socket",
                close_delimited
                and "Content-Length" not in response_headers
                and json.loads(response_body) == {"csrf_token": "local-csrf"},
            )
        finally:
            if response is not None:
                response.close()
            connection.close()
    finally:
        proxy.shutdown()
        proxy.server_close()
        proxy_thread.join(1.0)
        upstream.shutdown()
        upstream.server_close()
        upstream_thread.join(1.0)


def check_http_deadline_probe() -> None:
    server = SlowHeadersServer(("127.0.0.1", 0), SlowHeadersHandler)
    server_thread = threading.Thread(target=server.serve_forever, daemon=True)
    server_thread.start()
    client = Client(f"http://127.0.0.1:{server.server_port}")
    timeout = 0.3
    try:
        started = time.monotonic()
        result = client.wait(
            lambda deadline: client.json(
                "GET", "/slow", timeout=2.0, deadline=deadline
            )[0]
            == 200,
            timeout=timeout,
            interval=0.01,
        )
        elapsed = time.monotonic() - started
        check(
            "wait predicate with byte-wise slow HTTP headers stays within deadline",
            result is False and elapsed <= timeout + 0.2,
            f"elapsed={elapsed:.3f}s deadline={timeout:.3f}s",
        )
        check(
            "timed-out slow-header request closes its socket",
            server.client_disconnected.wait(1.0),
        )

        server.client_disconnected.clear()
        started = time.monotonic()
        status, _raw, _headers = client.request(
            "GET", "/slow-body", timeout=timeout
        )
        elapsed = time.monotonic() - started
        check(
            "response body reads stay within the same deadline",
            status == 599 and elapsed <= timeout + 0.2,
            f"status={status} elapsed={elapsed:.3f}s deadline={timeout:.3f}s",
        )
        check(
            "timed-out response-body request closes its socket",
            server.client_disconnected.wait(1.0),
        )

        server.client_disconnected.clear()
        started = time.monotonic()
        status, _payload = client.upload(Path(__file__), "deadline-probe", timeout=timeout)
        elapsed = time.monotonic() - started
        check(
            "multipart upload with byte-wise slow HTTP headers stays within deadline",
            status == 599 and elapsed <= timeout + 0.2,
            f"status={status} elapsed={elapsed:.3f}s deadline={timeout:.3f}s",
        )
        check(
            "timed-out multipart upload closes its socket",
            server.client_disconnected.wait(1.0),
        )
        reconciled = reconcile_created_tracks(
            client, "deadline-probe", {Path(__file__).name}, timeout=1.0
        )
        check(
            "accepted upload with lost response is found by its unique batch",
            reconciled == ["owned-track"],
            str(reconciled),
        )

        status, raw, headers = client.request("GET", "/fast", timeout=1.0)
        check(
            "normal HTTP response and login cookie remain readable",
            status == 200
            and raw == b"ok"
            and headers.get("Set-Cookie", "").startswith("session=deadline-probe"),
        )
        status, payload = client.json("GET", "/error", timeout=1.0)
        check(
            "HTTP error responses retain their status and payload",
            status == 409 and payload == {"detail": "conflict"},
        )
    finally:
        server.shutdown()
        server.server_close()
        server_thread.join(1.0)


# ---------------------------------------------------------------------------
# Stream / permutation oracle
# ---------------------------------------------------------------------------


def track_id_from_upload(status: int, payload: Any) -> tuple[str | None, bool]:
    if not isinstance(payload, dict):
        return None, False
    if status == 201:
        return str((payload.get("track") or {}).get("id") or payload.get("id") or ""), True
    if status == 409:
        detail = payload.get("detail") or {}
        return str(detail.get("existing_track_id") or ""), False
    return None, False


def resolve_upload(
    api: Client, status: int, payload: Any
) -> tuple[str | None, bool, bool]:
    """Resolve an upload to a track id, created flag and uncertainty flag.

    The current backend answers a duplicate with 202 and a pending decision, so
    an idempotent rerun must decide ``save`` (which creates a new owned copy
    that this flow deletes) instead of failing.  A lost decision response is
    reported as uncertain for batch reconciliation.
    """

    track_id, created = track_id_from_upload(status, payload)
    if track_id:
        return track_id, created, False
    if status == 202 and isinstance(payload, dict):
        pending = payload.get("pending") or {}
        pending_id = str(pending.get("id") or "")
        if not pending_id:
            return None, False, True
        decide_status, decided = api.json(
            "POST",
            f"/api/admin/uploads/{pending_id}/decide",
            {"action": "save"},
            timeout=120.0,
        )
        decided_track = str(((decided or {}).get("track") or {}).get("id") or "")
        if decide_status == 200 and decided_track:
            return decided_track, True, False
        return None, False, True
    return None, False, status >= 500


def history_for(
    api: Client,
    playlist_id: str,
    track_ids: set[str],
    deadline: float | None = None,
) -> list[dict]:
    status, payload = api.json(
        "GET", "/api/public/history?limit=100", timeout=3.0, deadline=deadline
    )
    if status != 200 or not isinstance(payload, dict):
        return []
    result = []
    for row in reversed(payload.get("items") or []):
        source = row.get("source") or {}
        if source.get("playlist_id") == playlist_id and row.get("track_id") in track_ids:
            result.append(row)
    return result


def randbelow_byte_count(modulus: int) -> int:
    """Exact mirror of backend ``_randbelow`` byte width.

    ``((m - 1).bit_length() + 7) // 8`` — not ``m.bit_length()``: an exact
    multiple of 256 (m=256) still fits in one byte, m=257 needs two.
    """

    if modulus < 2:
        raise ValueError("modulus must be at least two for a random draw")
    return ((modulus - 1).bit_length() + 7) // 8


def fisher_yates(values: list[Any], random_bytes: bytes) -> list[Any]:
    """Mirror backend.app.randomness._fisher_yates without importing backend."""

    result = list(values)
    offset = 0
    for index in range(len(result) - 1, 0, -1):
        upper = index + 1
        byte_count = randbelow_byte_count(upper)
        space = 1 << (byte_count * 8)
        limit = space - (space % upper)
        while True:
            end = offset + byte_count
            if end > len(random_bytes):
                raise ValueError("deterministic provider stream slice is too short")
            value = int.from_bytes(random_bytes[offset:end], "big")
            offset = end
            if value < limit:
                break
        chosen = value % upper
        result[index], result[chosen] = result[chosen], result[index]
    return result


def check_stream_oracle() -> None:
    check(
        "oracle byte width for modulus 256 is one byte",
        randbelow_byte_count(256) == 1,
    )
    check(
        "oracle byte width for modulus 257 is two bytes",
        randbelow_byte_count(257) == 2,
    )
    for source in ("lfdr", "anu"):
        whole = stream_bytes(source, 0, 3000)
        recombined = stream_bytes(source, 0, 1024) + stream_bytes(source, 1024, 1976)
        check(
            f"{source}: stream is independent of provider block boundaries",
            whole == recombined,
        )
        check(
            f"{source}: every stream byte is below the rejection limit",
            max(whole) < 252,
            f"max={max(whole)}",
        )
        head = stream_bytes(source, 0, 64)
        tail = stream_bytes(source, 64, 64)
        check(f"{source}: the stream advances instead of repeating", head != tail)
        original = [1, 2, 3, 4, 5, 6]
        first = fisher_yates(original, head)
        second = fisher_yates(first, tail)
        reused = fisher_yates(first, head)
        check(
            f"{source}: next-offset order differs from a reused snapshot",
            second != reused,
            f"next={second} reused={reused}",
        )

    check(
        "LfDR and ANU deterministic streams differ",
        stream_bytes("lfdr", 0, 64) != stream_bytes("anu", 0, 64),
    )
    # 256 ids: every draw is one byte, so exactly 255 bytes are consumed. A
    # mirror using m.bit_length() would demand two bytes and exhaust this slice.
    values_256 = list(range(256))
    result_256 = fisher_yates(values_256, bytes(255))
    check(
        "256-item pass consumes exactly one byte per draw",
        sorted(result_256) == values_256,
    )
    short_256 = False
    try:
        fisher_yates(values_256, bytes(254))
    except ValueError:
        short_256 = True
    check("256-item pass requires exactly 255 bytes", short_256)
    # 257 ids: 255 one-byte draws plus one two-byte draw = 257 bytes.
    values_257 = list(range(257))
    result_257 = fisher_yates(values_257, bytes(257))
    check(
        "257-item pass uses one two-byte draw and consumes 257 bytes",
        sorted(result_257) == values_257,
    )


def reconcile_created_tracks(
    api: Client,
    batch: str,
    filenames: set[str],
    timeout: float = 10.0,
) -> list[str]:
    if not filenames:
        return []
    deadline = time.monotonic() + timeout
    found: dict[str, str] = {}
    while True:
        status, payload = api.json(
            "GET", f"/api/admin/uploads/{batch}", timeout=5.0, deadline=deadline
        )
        batch_payload = payload.get("batch") if isinstance(payload, dict) else None
        if status == 200 and isinstance(batch_payload, dict):
            for item in batch_payload.get("items", []):
                if not isinstance(item, dict):
                    continue
                if item.get("filename") not in filenames:
                    continue
                state = str(item.get("state") or "")
                possible = (item.get("metadata") or {}).get("saved_track_id")
                if not possible and state in ("added", "replaced"):
                    possible = item.get("id")
                if state in ("added", "saved", "replaced") and possible:
                    found[str(item["filename"])] = str(possible)
            if filenames.issubset(found):
                return list(found.values())
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return list(found.values())
        time.sleep(min(0.2, remaining))


# ---------------------------------------------------------------------------
# Shuffle oracle against the live queue
# ---------------------------------------------------------------------------


def perform_expected_shuffle(
    api: Client,
    source: str,
    provider_path: str,
    probe_path: str,
    deadline: float | None = None,
    attempts: int = 4,
) -> tuple[dict | None, str]:
    """Shuffle the real queue and require the exact per-source buffer result."""

    last_detail = ""
    for _ in range(attempts):
        queue = fetch_queue(api, deadline)
        before = queue_item_ids(queue)
        if len(before) < 2:
            return None, f"fewer than two future positions: {before}"
        consumed = source_consumed(api, provider_path, source, deadline)
        expected = fisher_yates(before, stream_bytes(source, consumed, 128))
        try:
            set_local_fallback_probe(api, probe_path, True)
            status, payload = api.json(
                "POST", "/api/admin/queue/shuffle", timeout=20.0, deadline=deadline
            )
        finally:
            set_local_fallback_probe(api, probe_path, False)
        if status != 200:
            return None, f"shuffle status {status}: {payload}"
        after = queue_item_ids(payload or {})
        if after == expected:
            return {
                "before": before,
                "after": after,
                "consumed": consumed,
                "expected": expected,
            }, ""
        # A real track may have started while the request was in flight; the
        # future set (and therefore the expected permutation) legitimately moved.
        fresh = queue_item_ids(fetch_queue(api, deadline))
        if fresh != before and len(fresh) >= 2:
            last_detail = f"playback advanced during shuffle: {before} -> {fresh}"
            continue
        return None, (
            f"queue order mismatch for {source}: expected={expected} "
            f"actual={after} consumed={consumed}"
        )
    return None, last_detail or "shuffle did not stabilise"


def wait_lfdr_warm(
    api: Client,
    provider_path: str,
    initial_completed: int,
    initial_buffered: int,
    deadline: float,
) -> dict | None:
    try:
        payload = qrng_status(api, deadline)
        buffered = int((payload.get("sources") or {}).get("lfdr", {}).get("buffered_bytes") or 0)
        completed = int(
            provider_source(api, provider_path, "lfdr", deadline).get("completed") or 0
        )
    except Exception:
        return None
    if buffered >= 64 and (
        completed > initial_completed or initial_buffered >= 64
    ):
        return payload
    return None


def wait_lfdr_ready(
    api: Client,
    provider_path: str,
    needed: int,
    deadline: float,
) -> dict | None:
    """Wait for an idle, stable, sufficiently full LfDR buffer.

    ``wait_lfdr_warm`` only proves that some bytes arrived; a refill can still
    be appending.  Requiring two equal ``served``/``buffered`` reads with
    ``in_flight == 0`` makes ``consumed == 0`` deterministic on a cold start.
    """

    for _ in range(100):
        if deadline - time.monotonic() <= 0:
            return None
        try:
            first_served = int(
                provider_source(api, provider_path, "lfdr", deadline).get("served") or 0
            )
            first = qrng_status(api, deadline)
            first_buffered = int(
                ((first.get("sources") or {}).get("lfdr", {}) or {}).get(
                    "buffered_bytes"
                )
                or 0
            )
            time.sleep(0.1)
            second_served = int(
                provider_source(api, provider_path, "lfdr", deadline).get("served") or 0
            )
            second = qrng_status(api, deadline)
            second_buffered = int(
                ((second.get("sources") or {}).get("lfdr", {}) or {}).get(
                    "buffered_bytes"
                )
                or 0
            )
            idle = int(
                provider_source(api, provider_path, "lfdr", deadline).get("in_flight")
                or 0
            )
        except Exception:
            time.sleep(0.1)
            continue
        if (
            first_served == second_served
            and first_buffered == second_buffered
            and second_buffered >= needed
            and idle == 0
        ):
            return second
        time.sleep(0.1)
    return None


def upload_fixtures(
    api: Client, fixtures: Path, batch: str, count: int = 7
) -> tuple[list[str], list[str], set[str]]:
    track_ids: list[str] = []
    created: list[str] = []
    uncertain: set[str] = set()
    for index in range(1, count + 1):
        fixture = fixtures / f"tone-{index}.mp3"
        if not fixture.exists():
            raise RuntimeError(f"missing fixture: {fixture}")
        status, payload = api.upload(fixture, batch)
        track_id, was_created, uncertain_flag = resolve_upload(api, status, payload)
        if uncertain_flag:
            uncertain.add(fixture.name)
        if not track_id:
            raise RuntimeError(f"upload {fixture.name} failed: {status} {payload}")
        track_ids.append(track_id)
        if was_created:
            created.append(track_id)
    return track_ids, created, uncertain


def create_playlist(
    api: Client, name: str, track_ids: list[str], *, shuffle: bool, repeat: str
) -> str:
    status, payload = api.json(
        "POST",
        "/api/admin/playlists",
        {"name": name, "shuffle": shuffle, "repeat_mode": repeat},
    )
    playlist_id = ((payload or {}).get("playlist") or {}).get("id")
    if status not in (200, 201) or not playlist_id:
        raise RuntimeError(f"playlist create failed: {status} {payload}")
    status, payload = api.json(
        "POST",
        f"/api/admin/playlists/{playlist_id}/tracks",
        {"track_ids": track_ids},
    )
    if status >= 400:
        raise RuntimeError(f"playlist membership failed: {status} {payload}")
    return str(playlist_id)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base", default="http://127.0.0.1:18080")
    parser.add_argument("--password", default="e2e-owner-password")
    parser.add_argument("--fixtures", required=True)
    parser.add_argument("--provider-status", default="/e2e/rng-status")
    parser.add_argument("--fallback-probe", default="/e2e/rng-fallback-probe")
    args = parser.parse_args()

    api = Client(args.base)
    target_id: str | None = None
    warmup_id: str | None = None
    anu_id: str | None = None
    created_track_ids: list[str] = []
    uncertain_upload_names: set[str] = set()
    initial_desired: str | None = None
    initial_station_status: str | None = None
    batch = f"stability05-{uuid.uuid4().hex}"
    names = f"VD-RNG05-{uuid.uuid4().hex[:8]}"

    try:
        check_stream_oracle()
        check_http_deadline_probe()
        check_proxy_http10_login()
        api.login(args.password)
        check("admin login", bool(api.csrf))

        status, initial_now = api.json("GET", "/api/public/now-playing", timeout=5)
        if status != 200 or not isinstance(initial_now, dict):
            raise RuntimeError(f"initial station state unavailable: {status} {initial_now}")
        initial_station = initial_now.get("station") or {}
        initial_desired = initial_station.get("desired")
        initial_station_status = initial_station.get("status")
        check(
            "initial station desired and playback state recorded",
            initial_desired in ("playing", "stopped")
            and initial_station_status in {
                "off", "starting", "reconnecting", "error", "no_music", "on_air"
            },
            f"desired={initial_desired} status={initial_station_status}",
        )
        if initial_desired not in ("playing", "stopped"):
            raise RuntimeError("initial station state is incomplete")

        # Establish a known state: no ANU key until the settings scenario saves
        # one.  This also makes the flow idempotent against a previous run.
        status, _ = api.json("DELETE", "/api/admin/settings/anu")
        check("ANU key cleared before LfDR scenarios", status == 200, str(status))
        status, _ = api.json("PUT", "/api/admin/settings", {"queue_depth": 6})
        check("queue depth prepared for the pass oracle", status == 200, str(status))
        provider = provider_status(api, args.provider_status)
        check(
            "deterministic two-source provider is reachable",
            provider.get("pattern") == "deterministic-stream"
            and set((provider.get("sources") or {})) == {"lfdr", "anu"},
            str(provider.get("pattern")),
        )
        if provider.get("pattern") != "deterministic-stream":
            raise RuntimeError(f"unexpected provider status: {provider}")
        initial_lfdr_completed = int(
            (provider["sources"]["lfdr"]).get("completed") or 0
        )
        lfdr_only_anu_started = int((provider["sources"]["anu"]).get("started") or 0)
        initial_lfdr_buffered = int(
            ((qrng_status(api).get("sources") or {}).get("lfdr", {}) or {}).get(
                "buffered_bytes"
            )
            or 0
        )

        track_ids, created_track_ids, uncertain_upload_names = upload_fixtures(
            api, Path(args.fixtures), batch
        )
        check("seven controlled tracks available", len(track_ids) == 7, str(track_ids))

        target_id = create_playlist(
            api, names + " target", track_ids, shuffle=False, repeat="none"
        )
        check("target playlist created", bool(target_id))
        warmup_id = create_playlist(
            api, names + " warmup", track_ids, shuffle=True, repeat="all"
        )
        check("warm-up playlist created", bool(warmup_id))

        # Warm-up causes real prefetch/refill so the first target Shuffle has
        # consumed-once LfDR bytes available without doing I/O in the queue lock.
        status, _ = api.json("POST", f"/api/admin/playlists/{warmup_id}/play", {"mode": "now"})
        check("warm-up source accepted", status < 400, str(status))
        pre_warm_completed = initial_lfdr_completed
        warmed = api.wait(
            lambda deadline: wait_lfdr_warm(
                api,
                args.provider_status,
                initial_lfdr_completed,
                initial_lfdr_buffered,
                deadline,
            ),
            timeout=45,
        )
        check(
            "LfDR buffer is usable after warm-up/refill",
            bool(warmed),
            f"buffered={((warmed or {}).get('sources') or {}).get('lfdr', {}).get('buffered_bytes')}",
        )
        if not warmed:
            raise RuntimeError("backend never made LfDR bytes available")

        # On a truly cold process the first shuffle sees an unbound/empty LfDR
        # buffer (prefetch is a no-op until the buffer owns the provider URL),
        # falls back to local once and records ``buffer_empty``; the fallback
        # then schedules the refill.  A pre-warmed stand (rerun in the same
        # process) instead reports no fallback.  Make both states explicit
        # instead of asserting a healthy fallback.
        warm_status = qrng_status(api)
        warm_lfdr = (warm_status.get("sources") or {}).get("lfdr", {}) or {}
        warm_fallback = warm_lfdr.get("last_fallback")
        warm_buffered = int(warm_lfdr.get("buffered_bytes") or 0)
        warm_start = initial_lfdr_buffered >= 64
        cold_start = warm_fallback == "buffer_empty" and not warm_start
        current_completed = int(
            provider_source(api, args.provider_status, "lfdr").get("completed") or 0
        )
        check(
            "cold-start LfDR fallback is explicit (buffer_empty) or already warm",
            warm_fallback in (None, "buffer_empty"),
            f"last_fallback={warm_fallback!r}",
        )
        check(
            "cold-start refill fetched fresh LfDR bytes",
            (not cold_start) or current_completed > pre_warm_completed,
            f"cold_start={cold_start} before={pre_warm_completed} after={current_completed}",
        )
        check(
            "warm-up left at least one usable LfDR block",
            warm_buffered >= 64,
            f"warm_start={warm_start} buffered={warm_buffered}",
        )
        initial_lfdr_completed = current_completed

        status, _ = api.json("POST", f"/api/admin/playlists/{target_id}/play", {"mode": "now"})
        check("target source accepted", status < 400, str(status))
        target_now = api.wait(
            lambda deadline: target_source_ready(api, target_id, set(track_ids), deadline),
            timeout=45,
        )
        if not target_now:
            raise RuntimeError("target source did not reach a real current track")

        before_queue = fetch_queue(api)
        current = before_queue.get("current") or {}
        before_future = queue_item_ids(before_queue)
        current_track = (current.get("track") or {}).get("id")
        check(
            "target queue has one current and six future tracks",
            len(before_future) == 6,
            str(before_future),
        )
        check(
            "target queue starts in fixture order",
            current_track == track_ids[0] and before_future == track_ids[1:],
            f"expected={track_ids} actual={[current_track, *before_future]}",
        )
        if current_track not in track_ids or len(before_future) != 6:
            raise RuntimeError(f"unexpected target queue: {before_queue}")

        # Do not race an in-flight refill when reading the consumed prefix: the
        # provider/buffer counters must be idle and stable first.
        lfdr_needed = max(64, len(before_future) * 2)
        lfdr_ready = api.wait(
            lambda deadline: wait_lfdr_ready(
                api, args.provider_status, lfdr_needed, deadline
            ),
            timeout=30,
        )
        check(
            "LfDR buffer is idle and stable before the target shuffle",
            bool(lfdr_ready),
            f"needed={lfdr_needed} "
            f"buffered={((lfdr_ready or {}).get('sources') or {}).get('lfdr', {}).get('buffered_bytes')}",
        )
        if not lfdr_ready:
            raise RuntimeError("LfDR buffer never became idle and stable")

        first, detail = perform_expected_shuffle(
            api, "lfdr", args.provider_status, args.fallback_probe
        )
        check("first LfDR shuffle used the deterministic stream", first is not None, detail)
        if not first:
            raise RuntimeError(detail)
        check(
            "first LfDR shuffle is a real permutation",
            first["after"] != first["before"],
            f"before={first['before']} after={first['after']}",
        )
        check(
            "first LfDR shuffles exactly the consumed buffer prefix",
            first["after"] == first["expected"],
            f"expected={first['expected']} actual={first['after']}",
        )
        status_after_first = qrng_status(api)
        check(
            "first LfDR shuffle recorded last_used=lfdr",
            (status_after_first.get("last_used") or {}).get("source") == "lfdr",
            str(status_after_first.get("last_used")),
        )
        if cold_start:
            check(
                "cold-start local fallback consumed no LfDR provider bytes",
                first["consumed"] == 0,
                f"consumed={first['consumed']}",
            )
        post_first_fallback = (
            (status_after_first.get("sources") or {}).get("lfdr", {}) or {}
        ).get("last_fallback")
        check(
            "cold-start fallback stays explicit after the target shuffle",
            (cold_start and post_first_fallback == "buffer_empty")
            or (
                not cold_start
                and post_first_fallback in (None, "buffer_empty")
            ),
            f"cold_start={cold_start} fallback={post_first_fallback!r}",
        )

        second, detail = perform_expected_shuffle(
            api, "lfdr", args.provider_status, args.fallback_probe
        )
        check("second LfDR shuffle used the deterministic stream", second is not None, detail)
        if not second:
            raise RuntimeError(detail)
        check(
            "second LfDR shuffle consumed new bytes, not a reused snapshot",
            second["consumed"] > first["consumed"],
            f"first={first['consumed']} second={second['consumed']}",
        )
        reused_hypothesis = fisher_yates(
            first["after"], stream_bytes("lfdr", first["consumed"], 128)
        )
        check(
            "second LfDR order equals the next stream slice",
            second["after"] == second["expected"],
            f"expected={second['expected']} actual={second['after']}",
        )
        check(
            "second LfDR order is not the first snapshot replayed",
            second["after"] != reused_hypothesis,
            f"reused={reused_hypothesis} actual={second['after']}",
        )
        status_after_second = qrng_status(api)
        check(
            "second LfDR shuffle recorded last_used=lfdr",
            (status_after_second.get("last_used") or {}).get("source") == "lfdr",
            str(status_after_second.get("last_used")),
        )
        anu_after_lfdr = provider_source(api, args.provider_status, "anu")
        anu_status_after_lfdr = (
            status_after_second.get("sources") or {}
        ).get("anu", {})
        check(
            "missing ANU key never contacted the ANU provider",
            int(anu_after_lfdr.get("started") or 0) == lfdr_only_anu_started
            and anu_status_after_lfdr.get("last_fallback") is None,
            f"started={anu_after_lfdr.get('started')} baseline={lfdr_only_anu_started} "
            f"fallback={anu_status_after_lfdr.get('last_fallback')}",
        )

        # Real playback: the last synced order must reach Liquidsoap on_track.
        expected_second = second["after"]
        expected_pass = [current_track, *expected_second]
        observed = api.wait(
            lambda deadline: (
                history
                if len(history := history_for(api, target_id, set(track_ids), deadline)) >= 7
                else None
            ),
            timeout=130,
            interval=1.0,
        )
        observed_ids = [row.get("track_id") for row in (observed or [])]
        check(
            "real Liquidsoap history has the complete target pass",
            len(observed_ids) >= 7,
            str(observed_ids),
        )
        check(
            "on_track/history follows the second (last synced) buffer order",
            observed_ids[:7] == expected_pass,
            f"expected={expected_pass} actual={observed_ids[:7]}",
        )
        check(
            "real history contains no duplicate track in the target pass",
            len(observed_ids[:7]) == len(set(observed_ids[:7])),
            str(observed_ids[:7]),
        )

        # ---- ANU settings E2E with the controlled provider -----------------
        anu_id = create_playlist(
            api, names + " anu", track_ids, shuffle=True, repeat="all"
        )
        status, _ = api.json("POST", f"/api/admin/playlists/{anu_id}/play", {"mode": "now"})
        check("ANU scenario source accepted", status < 400, str(status))
        anu_now = api.wait(
            lambda deadline: target_source_ready(api, anu_id, set(track_ids), deadline),
            timeout=45,
        )
        if not anu_now:
            raise RuntimeError("ANU scenario source did not start")

        status, body = api.json("GET", "/api/admin/settings/qrng")
        check(
            "qrng status reports ANU unconfigured before any key",
            status == 200
            and (body.get("sources") or {}).get("anu", {}).get("configured") is False,
            str(status),
        )
        check(
            "LfDR is configured and connected",
            (body.get("sources") or {}).get("lfdr", {}).get("configured") is True,
            str((body.get("sources") or {}).get("lfdr")),
        )

        status, body = api.json("POST", "/api/admin/settings/anu/check", {})
        check(
            "check without a key is rejected as anu_key_missing",
            status == 422
            and ((body or {}).get("detail") or {}).get("code") == "anu_key_missing",
            f"{status} {body}",
        )

        bad_before = provider_source(api, args.provider_status, "anu")
        status, body = api.json(
            "POST", "/api/admin/settings/anu/check", {"api_key": ANU_BAD_KEY}
        )
        bad_after = provider_source(api, args.provider_status, "anu")
        check(
            "bad ANU candidate is refused without saving",
            status == 200
            and body.get("ok") is False
            and body.get("category") == "auth"
            and body.get("retryable") is False,
            str(body),
        )
        check(
            "provider counted the refused ANU check",
            int(bad_after.get("rejected") or 0) > int(bad_before.get("rejected") or 0),
            f"before={bad_before.get('rejected')} after={bad_after.get('rejected')}",
        )
        still = qrng_status(api)
        check(
            "bad ANU candidate left the saved source unconfigured",
            (still.get("sources") or {}).get("anu", {}).get("configured") is False,
            str((still.get("sources") or {}).get("anu")),
        )

        good_before = provider_source(api, args.provider_status, "anu")
        status, body = api.json(
            "POST", "/api/admin/settings/anu/check", {"api_key": ANU_GOOD_KEY}
        )
        good_after = provider_source(api, args.provider_status, "anu")
        check(
            "good ANU candidate checks successfully and is not saved by check",
            status == 200
            and body.get("ok") is True
            and (body.get("status", {}).get("sources", {}).get("anu", {}) or {}).get(
                "configured"
            )
            is False,
            str(body),
        )
        check(
            "provider served exactly one ANU block for the check",
            int(good_after.get("served") or 0) - int(good_before.get("served") or 0)
            == 1024,
            f"before={good_before.get('served')} after={good_after.get('served')}",
        )

        status, raw, _headers = api.request(
            "PUT", "/api/admin/settings/anu", {"api_key": ANU_GOOD_KEY}, timeout=15.0
        )
        saved_payload = json.loads(raw or b"{}")
        saved_after = provider_source(api, args.provider_status, "anu")
        check(
            "saving the checked ANU key installs its pending block without refetching",
            status == 200
            and int(saved_after.get("served") or 0) == int(good_after.get("served") or 0)
            and (saved_payload.get("status", {}).get("sources", {}).get("anu", {}) or {}).get(
                "configured"
            )
            is True
            and int(
                (saved_payload.get("status", {}).get("sources", {}).get("anu", {}) or {}).get(
                    "buffered_bytes"
                )
                or 0
            )
            >= 1024,
            f"{status} {saved_payload.get('status', {}).get('sources', {}).get('anu')}",
        )
        check(
            "saved key never appears in the settings response",
            ANU_GOOD_KEY not in raw.decode("utf-8", "replace"),
            "key leaked" if ANU_GOOD_KEY in raw.decode("utf-8", "replace") else "",
        )

        anu_shuffle, detail = perform_expected_shuffle(
            api, "anu", args.provider_status, args.fallback_probe
        )
        check("ANU shuffle used the per-source buffer", anu_shuffle is not None, detail)
        if anu_shuffle:
            check(
                "ANU shuffle matches the ANU stream prefix",
                anu_shuffle["after"] == anu_shuffle["expected"],
                f"expected={anu_shuffle['expected']} actual={anu_shuffle['after']}",
            )
            used = qrng_status(api)
            check(
                "ANU shuffle recorded last_used=anu",
                (used.get("last_used") or {}).get("source") == "anu",
                str(used.get("last_used")),
            )

        # A failed candidate must not poison the saved source or its live buffer.
        before_poison = qrng_status(api)["sources"]["anu"]
        status, body = api.json(
            "POST", "/api/admin/settings/anu/check", {"api_key": ANU_BAD_KEY}
        )
        after_poison = qrng_status(api)["sources"]["anu"]
        check(
            "second bad candidate is refused",
            status == 200 and body.get("ok") is False and body.get("category") == "auth",
            str(body),
        )
        check(
            "failed candidate preserved the saved ANU buffer and status",
            after_poison.get("configured") is True
            and after_poison.get("buffered_bytes") == before_poison.get("buffered_bytes")
            and after_poison.get("last_error") == before_poison.get("last_error")
            and after_poison.get("last_fallback") == before_poison.get("last_fallback")
            and after_poison.get("state") == "connected",
            f"before={before_poison} after={after_poison}",
        )
        anu_shuffle2, detail = perform_expected_shuffle(
            api, "anu", args.provider_status, args.fallback_probe
        )
        check(
            "saved ANU source still serves the live buffer after a failed candidate",
            anu_shuffle2 is not None
            and anu_shuffle2["after"] == anu_shuffle2["expected"],
            detail,
        )

        replacement_before = provider_source(api, args.provider_status, "anu")
        status, body = api.json(
            "POST",
            "/api/admin/settings/anu/check",
            {"api_key": ANU_REPLACEMENT_KEY},
        )
        replacement_after = provider_source(api, args.provider_status, "anu")
        check(
            "replacement ANU candidate checks successfully",
            status == 200 and body.get("ok") is True,
            f"{status} {body.get('category')}",
        )
        check(
            "provider served a fresh block for the replacement candidate",
            int(replacement_after.get("served") or 0)
            - int(replacement_before.get("served") or 0)
            == 1024,
            f"before={replacement_before.get('served')} after={replacement_after.get('served')}",
        )
        status, raw, _headers = api.request(
            "PUT",
            "/api/admin/settings/anu",
            {"api_key": ANU_REPLACEMENT_KEY},
            timeout=15.0,
        )
        replaced_payload = json.loads(raw or b"{}")
        replaced_anu = (
            replaced_payload.get("status", {}).get("sources", {}).get("anu", {}) or {}
        )
        check(
            "replacement key is saved and its block replaces the buffer",
            status == 200
            and replaced_anu.get("configured") is True
            and int(replaced_anu.get("buffered_bytes") or 0) == 1024
            and ANU_REPLACEMENT_KEY not in raw.decode("utf-8", "replace"),
            f"{status} {replaced_anu}",
        )
        anu_shuffle3, detail = perform_expected_shuffle(
            api, "anu", args.provider_status, args.fallback_probe
        )
        check(
            "replacement ANU buffer matches the second stream block",
            anu_shuffle3 is not None
            and anu_shuffle3["after"] == anu_shuffle3["expected"]
            and anu_shuffle3["consumed"] >= 1024,
            detail or f"consumed={((anu_shuffle3 or {}).get('consumed'))}",
        )

        status, raw, _headers = api.request(
            "DELETE", "/api/admin/settings/anu", None, timeout=15.0
        )
        deleted_payload = json.loads(raw or b"{}")
        deleted_anu = (
            deleted_payload.get("status", {}).get("sources", {}).get("anu", {}) or {}
        )
        anu_after_delete = provider_source(api, args.provider_status, "anu")
        check(
            "deleting the ANU key clears its buffer and configuration",
            status == 200
            and deleted_anu.get("configured") is False
            and int(deleted_anu.get("buffered_bytes") or 0) == 0,
            f"{status} {deleted_anu}",
        )
        lfdr_shuffle, detail = perform_expected_shuffle(
            api, "lfdr", args.provider_status, args.fallback_probe
        )
        check(
            "after ANU deletion the operation falls back to LfDR",
            lfdr_shuffle is not None
            and lfdr_shuffle["after"] == lfdr_shuffle["expected"]
            and int(anu_after_delete.get("served") or 0)
            == int(provider_source(api, args.provider_status, "anu").get("served") or 0),
            detail,
        )
    except Exception as exc:  # noqa: BLE001 - report a failed E2E with cleanup
        check("runtime flow completed", False, repr(exc))
    finally:
        try:
            set_local_fallback_probe(api, args.fallback_probe, False)
        except Exception:
            pass
        try:
            for track_id in reconcile_created_tracks(
                api, batch, uncertain_upload_names
            ):
                if track_id not in created_track_ids:
                    created_track_ids.append(track_id)
        except Exception as exc:
            print(f"cleanup upload reconciliation warning: {exc}", file=sys.stderr)

        # Stop only when owned files may still be held by the engine, then
        # restore the station's entry state after deleting owned data.
        try:
            status, current_now = api.json("GET", "/api/public/now-playing", timeout=5)
            current_desired = (current_now.get("station") or {}).get("desired") if status == 200 else None
            current_source = (current_now.get("source") or {}).get("playlist_id") if status == 200 else None
            owned_playlist_active = current_source in {target_id, warmup_id, anu_id}
            current_track_id = (current_now.get("track") or {}).get("id") if status == 200 else None
            need_stop = current_desired == "playing" and (
                owned_playlist_active or current_track_id in created_track_ids
            )
            if need_stop:
                api.json("POST", "/api/admin/station/stop", timeout=15)
                api.wait(
                    lambda deadline: (
                        snapshot
                        if (
                            (snapshot := api.json(
                                "GET",
                                "/api/public/now-playing",
                                timeout=5.0,
                                deadline=deadline,
                            )[1]).get("station", {}).get("status")
                            == "off"
                        )
                        else None
                    ),
                    timeout=20,
                )
        except Exception as exc:
            print(f"cleanup stop warning: {exc}", file=sys.stderr)
        try:
            api.json("DELETE", "/api/admin/settings/anu", timeout=15)
        except Exception:
            pass
        for playlist_id in (target_id, warmup_id, anu_id):
            if playlist_id:
                try:
                    api.json("DELETE", f"/api/admin/playlists/{playlist_id}")
                except Exception:
                    pass
        for track_id in created_track_ids:
            try:
                api.json("DELETE", f"/api/admin/tracks/{track_id}", {"mode": "now"})
            except Exception:
                pass
        if initial_desired is not None:
            try:
                status, now = api.json("GET", "/api/public/now-playing", timeout=5)
                current_desired = (now.get("station") or {}).get("desired") if status == 200 else None
                if initial_desired == "playing" and current_desired != "playing":
                    api.json("POST", "/api/admin/station/start", timeout=15)
                elif initial_desired == "stopped" and current_desired != "stopped":
                    api.json("POST", "/api/admin/station/stop", timeout=15)
                restored = api.wait(
                    lambda deadline: station_state_ready(
                        api,
                        initial_desired,
                        initial_station_status == "on_air",
                        deadline,
                    ),
                    timeout=45,
                )
                check(
                    "restore initial station desired and playback state",
                    bool(restored),
                    f"desired={initial_desired} status={initial_station_status}",
                )
            except Exception as exc:
                check("restore initial station desired and playback state", False, repr(exc))

    failed = [name for name, ok, _detail in RESULTS if not ok]
    print(f"\n{len(RESULTS) - len(failed)}/{len(RESULTS)} stability-05 checks passed")
    if failed:
        print("FAILED:")
        for name in failed:
            print(f" - {name}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
