#!/usr/bin/env python3
"""VD-RADIO-STABILITY-05: deterministic provider snapshot to real playback.

This flow is intended for the isolated stand created by ``harness_setup.sh``.
The stand's loopback-only provider returns an all-zero completed snapshot.  A
warm-up operation causes the backend refresh worker to consume that snapshot;
the target operation then uses the existing admin queue-shuffle endpoint.  With
six future positions, all-zero Fisher-Yates bytes produce
``[2, 3, 4, 5, 6, 1]``. The flow verifies that exact order in real Liquidsoap
``on_track`` history, not only in the queue response.

    python tests/e2e/rng_runtime_flow.py --base http://127.0.0.1:18080 \
        --password e2e-owner-password --fixtures /srv/vdr-e2e/fixtures

The flow always removes only its own playlist and tracks reconciled from its
unique upload batch. It does not reset the isolated stand or touch production.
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


RESULTS: list[tuple[str, bool, str]] = []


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
            # The daemon worker also keeps the caller bounded if name resolution
            # or connect itself has not returned yet.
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


def provider_status(api: Client, path: str, deadline: float | None = None) -> dict:
    status, payload = api.json("GET", path, timeout=2.0, deadline=deadline)
    if status != 200 or not isinstance(payload, dict):
        raise RuntimeError(f"provider status failed: {status} {payload}")
    return payload


def set_local_fallback_probe(api: Client, path: str, enabled: bool) -> dict:
    value = "1" if enabled else "0"
    status, payload = api.json("GET", f"{path}?enabled={value}", timeout=2.0)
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
            # Match runtimes where HTTPConnection.getresponse() has detached
            # its socket while HTTPResponse still owns the readable stream.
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


def track_id_from_upload(status: int, payload: Any) -> tuple[str | None, bool]:
    if not isinstance(payload, dict):
        return None, False
    if status == 201:
        return str((payload.get("track") or {}).get("id") or payload.get("id") or ""), True
    if status == 409:
        detail = payload.get("detail") or {}
        return str(detail.get("existing_track_id") or ""), False
    return None, False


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


def fisher_yates(values: list[Any], random_bytes: bytes) -> list[Any]:
    """Mirror backend.app.randomness._fisher_yates without importing backend."""
    result = list(values)
    offset = 0
    for index in range(len(result) - 1, 0, -1):
        upper = index + 1
        byte_count = max(1, (upper.bit_length() + 7) // 8)
        space = 1 << (byte_count * 8)
        limit = space - (space % upper)
        while True:
            end = offset + byte_count
            if end > len(random_bytes):
                raise ValueError("deterministic provider snapshot is too short")
            value = int.from_bytes(random_bytes[offset:end], "big")
            offset = end
            if value < limit:
                break
        chosen = value % upper
        result[index], result[chosen] = result[chosen], result[index]
    return result


def check_permutation_oracle() -> None:
    zero_bytes = bytes(1024)
    original = [1, 2, 3, 4, 5, 6]
    expected_first = [2, 3, 4, 5, 6, 1]
    expected_second = [3, 4, 5, 6, 1, 2]
    first = fisher_yates(original, zero_bytes)
    second = fisher_yates(first, zero_bytes)
    check("provider permutation oracle matches backend Fisher-Yates", first == expected_first)
    check(
        "second permutation reuses snapshot from offset zero on shuffled input",
        second == expected_second,
    )


def provider_snapshot_ready(
    api: Client, path: str, started: int, completed: int, deadline: float
) -> dict | None:
    try:
        status = provider_status(api, path, deadline)
    except RuntimeError:
        return None
    if (
        int(status.get("started") or 0) > started
        and int(status.get("completed") or 0) > completed
        and int(status.get("in_flight") or 0) == 0
        and status.get("last_completed_at")
        and status.get("last_completed_path") == "/qrng_api/qrng"
    ):
        return status
    return None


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
                if (
                    isinstance(item, dict)
                    and item.get("filename") in filenames
                    and item.get("state") == "added"
                    and item.get("id")
                ):
                    found[str(item["filename"])] = str(item["id"])
            if filenames.issubset(found):
                return list(found.values())
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return list(found.values())
        time.sleep(min(0.2, remaining))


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
    created_track_ids: list[str] = []
    uncertain_upload_names: set[str] = set()
    initial_desired: str | None = None
    initial_station_status: str | None = None
    batch = f"stability05-{uuid.uuid4().hex}"
    names = f"VD-RNG05-{uuid.uuid4().hex[:8]}"
    target_name = names + " target"
    warmup_name = names + " warmup"

    try:
        check_permutation_oracle()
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
        if (
            initial_desired not in ("playing", "stopped")
            or initial_station_status not in {
                "off", "starting", "reconnecting", "error", "no_music", "on_air"
            }
        ):
            raise RuntimeError("initial station state is incomplete")

        status, provider = api.json("GET", args.provider_status, timeout=2)
        check(
            "deterministic provider is reachable",
            status == 200
            and isinstance(provider, dict)
            and provider.get("bytes", 0) >= 5
            and provider.get("pattern") == "zero",
            str(provider),
        )
        if status != 200 or not isinstance(provider, dict):
            raise RuntimeError(f"deterministic provider unavailable: {status} {provider}")
        if provider.get("bytes", 0) < 5 or provider.get("pattern") != "zero":
            raise RuntimeError(f"provider is not configured for the zero-byte oracle: {provider}")
        initial_provider_started = int(provider.get("started") or 0)
        initial_provider_completed = int(provider.get("completed") or 0)

        track_ids: list[str] = []
        for index in range(1, 8):
            fixture = Path(args.fixtures) / f"tone-{index}.mp3"
            if not fixture.exists():
                raise RuntimeError(f"missing fixture: {fixture}")
            upload_status, payload = api.upload(fixture, batch)
            if upload_status >= 500:
                uncertain_upload_names.add(fixture.name)
            track_id, created = track_id_from_upload(upload_status, payload)
            if upload_status == 201 and not track_id:
                uncertain_upload_names.add(fixture.name)
            if not track_id:
                raise RuntimeError(f"upload {fixture.name} failed: {upload_status} {payload}")
            track_ids.append(track_id)
            if created:
                created_track_ids.append(track_id)
        check("seven controlled tracks available", len(track_ids) == 7, str(track_ids))

        status, payload = api.json(
            "POST", "/api/admin/playlists", {"name": target_name, "shuffle": False, "repeat_mode": "none"}
        )
        target_id = ((payload or {}).get("playlist") or {}).get("id")
        check("target playlist created", status in (200, 201) and bool(target_id), str(status))
        if not target_id:
            raise RuntimeError(f"target playlist create failed: {status} {payload}")
        status, payload = api.json(
            "POST", f"/api/admin/playlists/{target_id}/tracks", {"track_ids": track_ids}
        )
        check("target playlist contains seven tracks", status < 400 and payload.get("added") == 7, str(payload))

        # Starting a shuffled warm-up source schedules the provider refresh.  Its
        # local fallback result is deliberately irrelevant to the target source.
        status, payload = api.json(
            "POST", "/api/admin/playlists", {"name": warmup_name, "shuffle": True, "repeat_mode": "all"}
        )
        warmup_id = ((payload or {}).get("playlist") or {}).get("id")
        if not warmup_id:
            raise RuntimeError(f"warm-up playlist create failed: {status} {payload}")
        api.json("POST", f"/api/admin/playlists/{warmup_id}/tracks", {"track_ids": track_ids})
        status, payload = api.json("POST", f"/api/admin/playlists/{warmup_id}/play", {"mode": "now"})
        check("warm-up source accepted", status < 400, str(status))
        requested = api.wait(
            lambda deadline: provider_snapshot_ready(
                api,
                args.provider_status,
                initial_provider_started,
                initial_provider_completed,
                deadline,
            ),
            timeout=25,
        )
        check(
            "backend requested a completed provider snapshot",
            bool(requested),
            str(requested),
        )
        if not requested:
            raise RuntimeError("backend never contacted deterministic provider")
        snapshot_bytes = bytes(1024)

        status, _ = api.json("POST", f"/api/admin/playlists/{target_id}/play", {"mode": "now"})
        check("target source accepted", status < 400, str(status))
        target_now = api.wait(
            lambda deadline: target_source_ready(api, target_id, set(track_ids), deadline),
            timeout=45,
        )
        if not target_now:
            raise RuntimeError("target source did not reach a real current track")

        before_queue_status, before_queue = api.json("GET", "/api/admin/queue")
        current = before_queue.get("current") or {}
        before_future = before_queue.get("items") or []
        current_track = (current.get("track") or {}).get("id")
        future_ids = [(item.get("track") or {}).get("id") for item in before_future]
        future_ids = [value for value in future_ids if value]
        check(
            "target queue has one current and six future tracks",
            before_queue_status == 200 and len(future_ids) == 6,
            str(future_ids),
        )
        check(
            "target queue starts in fixture order",
            current_track == track_ids[0] and future_ids == track_ids[1:],
            f"expected={track_ids} actual={[current_track, *future_ids]}",
        )
        if current_track not in track_ids or len(future_ids) != 6:
            raise RuntimeError(f"unexpected target queue: {before_queue}")

        future_titles = [(item.get("track") or {}).get("title") or "" for item in before_future]
        expected_future = fisher_yates(future_ids, snapshot_bytes)
        titles_by_id = dict(zip(future_ids, future_titles))
        expected_future_titles = [titles_by_id[track_id] for track_id in expected_future]
        try:
            set_local_fallback_probe(api, args.fallback_probe, True)
            status, shuffled = api.json("POST", "/api/admin/queue/shuffle")
        finally:
            set_local_fallback_probe(api, args.fallback_probe, False)
        after_items = (shuffled or {}).get("items") or []
        after_ids = [(item.get("track") or {}).get("id") for item in after_items]
        after_titles = [(item.get("track") or {}).get("title") for item in after_items]
        check("admin queue shuffle accepted", status == 200, str(status))
        check("provider permutation is non-identity", expected_future != future_ids, f"before={future_ids} expected={expected_future}")
        check("queue IDs match the deterministic snapshot", after_ids == expected_future, f"expected={expected_future} actual={after_ids}")
        check("queue titles match the deterministic snapshot", after_titles == expected_future_titles, f"expected={expected_future_titles} actual={after_titles}")
        if after_ids != expected_future or after_titles != expected_future_titles:
            raise RuntimeError("first shuffle did not use the deterministic provider snapshot")
        check("first shuffle succeeded with local fallback disabled", status == 200)
        if status != 200:
            raise RuntimeError("first shuffle failed while deterministic snapshot was available")
        provider_after_first = provider_status(api, args.provider_status)
        if (
            int(provider_after_first.get("started") or 0) != initial_provider_started + 1
            or int(provider_after_first.get("completed") or 0) != initial_provider_completed + 1
            or int(provider_after_first.get("in_flight") or 0) != 0
        ):
            raise RuntimeError(
                f"provider request state changed during first shuffle: {provider_after_first}"
            )

        # Reusing the completed snapshot starts at offset zero for each
        # operation and applies the zero-byte permutation to the current order.
        expected_second = fisher_yates(expected_future, snapshot_bytes)
        expected_second_titles = [titles_by_id[track_id] for track_id in expected_second]
        try:
            set_local_fallback_probe(api, args.fallback_probe, True)
            status, shuffled_second = api.json("POST", "/api/admin/queue/shuffle")
        finally:
            set_local_fallback_probe(api, args.fallback_probe, False)
        second_items = (shuffled_second or {}).get("items") or []
        second_ids = [(item.get("track") or {}).get("id") for item in second_items]
        check("second admin queue shuffle accepted", status == 200, str(status))
        check("second snapshot permutation is non-identity", second_ids != future_ids, f"before={future_ids} second={second_ids}")
        check("second queue IDs match the same cached snapshot", second_ids == expected_second, f"expected={expected_second} actual={second_ids}")
        second_titles = [(item.get("track") or {}).get("title") for item in second_items]
        check("second queue titles match the same cached snapshot", second_titles == expected_second_titles, f"expected={expected_second_titles} actual={second_titles}")
        if second_ids != expected_second or second_titles != expected_second_titles:
            raise RuntimeError("second shuffle did not reuse the deterministic provider snapshot")
        check("second shuffle succeeded with local fallback disabled", status == 200)
        if status != 200:
            raise RuntimeError("second shuffle failed while deterministic snapshot was available")
        provider_after = provider_status(api, args.provider_status)
        check(
            "both shuffles used the warmed provider snapshot",
            provider_after == provider_after_first
            and int(provider_after.get("started") or 0) == initial_provider_started + 1
            and int(provider_after.get("completed") or 0) == initial_provider_completed + 1
            and int(provider_after.get("in_flight") or 0) == 0,
            str(provider_after),
        )

        observed = api.wait(
            lambda deadline: (
                history
                if len(history := history_for(api, target_id, set(track_ids), deadline)) >= 7
                else None
            ),
            timeout=110,
            interval=1.0,
        )
        observed_ids = [row.get("track_id") for row in (observed or [])]
        observed_titles = [row.get("title") for row in (observed or [])]
        expected_ids = [current_track] + expected_second
        expected_titles = [
            (current.get("track") or {}).get("title") or "",
            *expected_second_titles,
        ]
        check("real Liquidsoap history has the complete target pass", len(observed_ids) >= 7, str(observed_ids))
        check("on_track/history begins in the snapshot order", observed_ids[:7] == expected_ids, f"expected={expected_ids} actual={observed_ids[:7]}")
        check("history titles match the snapshot order", observed_titles[:7] == expected_titles, f"expected={expected_titles} actual={observed_titles[:7]}")
    except Exception as exc:  # noqa: BLE001 - report a failed E2E with cleanup
        check("runtime flow completed", False, repr(exc))
    finally:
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
            owned_playlist_active = current_source in {target_id, warmup_id}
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
        for playlist_id in (target_id, warmup_id):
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
