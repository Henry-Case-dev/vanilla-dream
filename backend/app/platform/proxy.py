"""Station-backend HTTP proxying, SSE/download streaming and public rewrites."""

from __future__ import annotations

import asyncio
import json
import re
import time
from typing import Callable

import httpx
from fastapi import Request
from starlette.responses import JSONResponse, Response, StreamingResponse

from app.util import ApiError

from . import db
from .crypto import station_token_for_settings
from .security import CSRF_HEADER
from .urls import station_origins_urls, station_urls

STREAM_TIMEOUT = httpx.Timeout(10.0, connect=5.0, read=None, write=None, pool=5.0)
JSON_TIMEOUT = httpx.Timeout(10.0, connect=5.0)
EFFECTIVE_SETTINGS_PATHS = (
    "/api/internal/station/effective-settings",
    "/api/internal/platform/effective-settings",
)
PRESERVE_RESPONSE_HEADERS = {
    "content-type",
    "content-disposition",
    "cache-control",
    "etag",
    "last-modified",
    "accept-ranges",
    "content-range",
    "content-length",
    "x-accel-buffering",
    "icy-name",
    "icy-description",
    "icy-genre",
    "icy-br",
    "icy-metaint",
    "icy-pub",
    "icy-url",
    "location",
}
REQUEST_HEADER_ALLOWLIST = {
    "accept",
    "accept-language",
    "content-type",
    "range",
    "if-range",
    "if-none-match",
    "if-modified-since",
    "last-event-id",
    "content-disposition",
    "idempotency-key",
    "x-operation-id",
}
HOP_BY_HOP = {
    "connection",
    "keep-alive",
    "proxy-authenticate",
    "proxy-authorization",
    "te",
    "trailers",
    "transfer-encoding",
    "upgrade",
    "set-cookie",
}


def station_base_url(settings, station_row) -> str:
    return f"http://{settings.station_backend_host}:{int(station_row['port'])}"


def station_service_token(settings, station_row) -> str:
    """Per-station token derived from ``platform.secret`` and the station id."""

    return station_token_for_settings(settings, station_row["id"])


def _transport_for(app, kind: str):
    if kind == "icecast":
        injected = getattr(app.state, "icecast_transport", None)
        if injected is not None:
            return injected
        configured = getattr(app.state.settings, "icecast_transport", None)
        return configured
    injected = getattr(app.state, "station_transport", None)
    if injected is not None:
        return injected
    return getattr(app.state.settings, "station_transport", None)


def _client_for(app, kind: str, timeout: httpx.Timeout) -> httpx.AsyncClient:
    transport = _transport_for(app, kind)
    if transport is not None:
        return httpx.AsyncClient(transport=transport, timeout=timeout, follow_redirects=False)
    return httpx.AsyncClient(
        transport=httpx.AsyncHTTPTransport(retries=0),
        timeout=timeout,
        follow_redirects=False,
    )


def internal_headers(request: Request, station_row, *, include_account: bool = True) -> dict:
    settings = request.app.state.settings
    headers = {
        "X-VD-Platform-Token": station_service_token(settings, station_row),
        "X-VD-Station-Id": station_row["id"],
        "X-VD-Station-Slug": station_row["slug"],
    }
    origin = getattr(request.state, "trusted_origin", None)
    if origin:
        headers["X-VD-Public-Origin"] = origin
    if include_account:
        session = getattr(request.state, "platform_account", None)
        if session:
            account = session.get("account", session)
            headers["X-VD-Account-Id"] = str(account.get("id") or "")
            headers["X-VD-Account-Role"] = str(account.get("role") or "")
    return headers


def copy_request_headers(request: Request, station_row, *, include_account: bool = True) -> dict:
    headers = {}
    for name in REQUEST_HEADER_ALLOWLIST:
        value = request.headers.get(name)
        if value is not None:
            headers[name] = value
    # Keep proxied bytes exactly as received by the station backend; compression
    # would otherwise be dropped when response headers are filtered.
    headers["accept-encoding"] = "identity"
    headers.update(internal_headers(request, station_row, include_account=include_account))
    return headers


def filter_response_headers(upstream: httpx.Response) -> dict:
    headers = {}
    for key, value in upstream.headers.items():
        lower = key.lower()
        if lower in PRESERVE_RESPONSE_HEADERS and lower not in HOP_BY_HOP:
            headers[key] = value
    return headers


def _upstream_url(settings, station_row, path: str, query_string: bytes = b"") -> str:
    url = station_base_url(settings, station_row) + path
    if query_string:
        url += "?" + query_string.decode("latin-1")
    return url


async def push_effective_settings(app, station_row, payload: dict) -> dict:
    """Push effective settings to the station backend's internal endpoint."""

    settings = app.state.settings
    headers = {
        "X-VD-Platform-Token": station_service_token(settings, station_row),
        "X-VD-Station-Id": station_row["id"],
        "X-VD-Station-Slug": station_row["slug"],
        "Content-Type": "application/json",
    }
    last_error = "unreachable"
    for path in EFFECTIVE_SETTINGS_PATHS:
        client = _client_for(app, "station", JSON_TIMEOUT)
        try:
            response = await client.post(
                station_base_url(settings, station_row) + path,
                headers=headers,
                json=payload,
            )
        except Exception:  # noqa: BLE001 - station process may be stopped
            last_error = "unreachable"
            continue
        finally:
            await client.aclose()
        if response.status_code == 404 and path != EFFECTIVE_SETTINGS_PATHS[-1]:
            last_error = "not_found"
            continue
        if 200 <= response.status_code < 300:
            result = {"applied": True, "status_code": response.status_code, "path": path}
            try:
                data = response.json()
                if isinstance(data, dict):
                    if "restart_required" in data:
                        result["restart_required"] = bool(data["restart_required"])
                    result["response"] = {
                        key: data[key]
                        for key in ("ok", "applied", "restart_required", "revision")
                        if key in data
                    }
            except ValueError:
                pass
            return result
        result = {"applied": False, "status_code": response.status_code, "path": path}
        try:
            data = response.json()
            if isinstance(data, dict):
                detail = data.get("detail")
                if isinstance(detail, dict):
                    result["error"] = str(detail.get("code") or "station_rejected")
                elif isinstance(data.get("error"), str):
                    result["error"] = data["error"]
                else:
                    result["error"] = "station_rejected"
            else:
                result["error"] = "station_rejected"
        except ValueError:
            result["error"] = "station_rejected"
        return result
    return {"applied": False, "error": last_error}


async def push_effective_settings_with_retry(
    app, station_row, payload: dict, *, attempts: int = 6, delay: float = 0.4
) -> dict:
    last = {"applied": False, "error": "unreachable"}
    for attempt in range(max(1, attempts)):
        last = await push_effective_settings(app, station_row, payload)
        if last.get("applied"):
            return last
        if attempt + 1 < attempts:
            await asyncio.sleep(delay)
    return last


def _safe_header_value(value: str) -> str:
    """Sanitize an upstream header value while preserving UTF-8 bytes 1:1.

    Starlette encodes response header values as latin-1.  Mapping the UTF-8
    bytes of the logical value through latin-1 (``encode("utf-8") ->
    decode("latin-1")``) makes the wire bytes the original UTF-8 sequence, so
    Cyrillic station metadata survives instead of being dropped.  CR/LF/NUL
    and other control characters are stripped/replaced to prevent header
    injection; an empty result is not emitted.
    """

    if isinstance(value, (bytes, bytearray)):
        raw = bytes(value).translate(
            bytes(32 if (b < 0x20 or b == 0x7F) else b for b in range(256))
        ).strip()
        if not raw:
            return ""
        # Preserve raw header bytes 1:1 through Starlette's latin-1 framing.
        return raw.decode("latin-1")
    text = str(value or "")
    cleaned = "".join(
        " " if (ord(ch) < 0x20 or ord(ch) == 0x7F) else ch
        for ch in text
    )
    cleaned = " ".join(cleaned.split())
    if not cleaned:
        return ""
    try:
        encoded = cleaned.encode("utf-8")
    except UnicodeEncodeError:
        encoded = cleaned.encode("utf-8", "replace")
    return encoded.decode("latin-1")


class _AccessRevoked(Exception):
    """Raised while forwarding a request body after the ACL was revoked."""


async def _guard_chunks(
    source,
    check_allowed: Callable[[], bool] | None,
    check_interval: float,
    *,
    stop_on_denied: bool,
    check_each_chunk: bool = False,
):
    """Yield chunks while re-checking access even when the source is silent."""
    if check_allowed is None:
        async for chunk in source:
            yield chunk
        return
    if not await asyncio.to_thread(check_allowed):
        if stop_on_denied:
            return
        raise _AccessRevoked()
    last_check = time.monotonic()
    iterator = source.__aiter__()
    pending = asyncio.ensure_future(iterator.__anext__())
    try:
        while True:
            remaining = max(0.0, check_interval - (time.monotonic() - last_check))
            done, _ = await asyncio.wait({pending}, timeout=remaining)
            if not done:
                last_check = time.monotonic()
                if not await asyncio.to_thread(check_allowed):
                    if stop_on_denied:
                        return
                    raise _AccessRevoked()
                continue
            try:
                chunk = pending.result()
            except StopAsyncIteration:
                break
            pending = None
            if check_each_chunk or time.monotonic() - last_check >= check_interval:
                last_check = time.monotonic()
                if not await asyncio.to_thread(check_allowed):
                    if stop_on_denied:
                        return
                    raise _AccessRevoked()
            yield chunk
            pending = asyncio.ensure_future(iterator.__anext__())
    finally:
        if pending is not None:
            if not pending.done():
                pending.cancel()
            try:
                await pending
            except BaseException:  # noqa: BLE001 - cleanup only
                pass


async def proxy_station_request(
    request: Request,
    station_row,
    upstream_path: str,
    *,
    allow_json_rewrite: Callable[[dict], dict] | None = None,
    sse_transform: Callable[[str], str] | None = None,
    check_allowed: Callable[[], bool] | None = None,
    check_interval: float = 1.0,
    on_unavailable=None,
):
    settings = request.app.state.settings
    query_string = request.scope.get("query_string", b"")
    url = _upstream_url(settings, station_row, upstream_path, query_string)
    headers = copy_request_headers(request, station_row)
    method = request.method.upper()
    client = _client_for(request.app, "station", STREAM_TIMEOUT)
    if check_allowed is not None and not await asyncio.to_thread(check_allowed):
        await client.aclose()
        return JSONResponse(
            {"detail": {"code": "forbidden", "message": "Доступ отозван."}},
            status_code=403,
        )
    body_stream = None
    body_access_revoked = False
    if method not in ("GET", "HEAD", "OPTIONS"):
        async def _body_iter():
            nonlocal body_access_revoked
            guarded = _guard_chunks(
                request.stream(),
                check_allowed,
                check_interval,
                stop_on_denied=False,
                check_each_chunk=True,
            )
            try:
                async for chunk in guarded:
                    if chunk:
                        yield chunk
            except _AccessRevoked:
                body_access_revoked = True
                raise

        body_stream = _body_iter()
    try:
        upstream_request = client.build_request(
            method,
            url,
            headers=headers,
            content=body_stream,
        )
        upstream = await client.send(upstream_request, stream=True)
    except _AccessRevoked:
        await client.aclose()
        return JSONResponse(
            {"detail": {"code": "forbidden", "message": "Доступ отозван."}},
            status_code=403,
        )
    except Exception:  # noqa: BLE001 - unavailable station backend
        await client.aclose()
        if on_unavailable is not None:
            return await on_unavailable()
        return JSONResponse(
            {"detail": {"code": "station_unavailable", "message": "Станция временно недоступна."}},
            status_code=502,
        )
    if body_access_revoked:
        await upstream.aclose()
        await client.aclose()
        return JSONResponse(
            {"detail": {"code": "forbidden", "message": "Доступ отозван."}},
            status_code=403,
        )

    content_type = upstream.headers.get("content-type", "")
    is_json_response = "application/json" in content_type.lower()
    is_sse = "text/event-stream" in content_type.lower()

    if allow_json_rewrite is not None and is_json_response and method != "HEAD":
        try:
            raw = await upstream.aread()
        finally:
            await upstream.aclose()
            await client.aclose()
        out_headers = filter_response_headers(upstream)
        if 200 <= upstream.status_code < 300:
            try:
                payload = json.loads(raw.decode("utf-8"))
                if isinstance(payload, dict):
                    payload = allow_json_rewrite(payload)
                    raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            except (ValueError, UnicodeDecodeError):
                pass
        out_headers.pop("content-length", None)
        return Response(content=raw, status_code=upstream.status_code, headers=out_headers)

    out_headers = filter_response_headers(upstream)
    response_status = upstream.status_code

    async def _stream_generator():
        guarded = _guard_chunks(
            upstream.aiter_raw(),
            check_allowed,
            check_interval,
            stop_on_denied=True,
        )
        try:
            if is_sse and sse_transform is not None:
                buffer = ""
                async for chunk in guarded:
                    buffer += chunk.decode("utf-8", errors="replace")
                    while "\n" in buffer:
                        line, buffer = buffer.split("\n", 1)
                        if line.startswith("data:"):
                            line = sse_transform(line)
                        yield (line + "\n").encode("utf-8")
                if buffer:
                    yield buffer.encode("utf-8")
            else:
                async for chunk in guarded:
                    if chunk:
                        yield chunk
        except asyncio.CancelledError:
            raise
        finally:
            await upstream.aclose()
            await client.aclose()

    if method == "HEAD":
        await upstream.aclose()
        await client.aclose()
        return Response(status_code=response_status, headers=out_headers)
    return StreamingResponse(
        _stream_generator(),
        status_code=response_status,
        headers=out_headers,
    )


_Cover_pattern = re.compile(
    r"^(?:https?://[^/]+)?/api/public/"
    r"(?:stations/[^/]+/)?(cover|playlist-cover)/"
)


def _rewrite_cover_url(value: str, base: str, slug: str) -> str:
    match = _Cover_pattern.match(value)
    if not match:
        return value
    kind = match.group(1)
    rest = value[match.end():]
    return f"{base}/api/public/stations/{slug}/{kind}/{rest}"


def _rewrite_cover_fields(value, base: str, slug: str):
    if isinstance(value, dict):
        result = {}
        for key, item in value.items():
            if key.endswith("cover_url") and isinstance(item, str):
                result[key] = _rewrite_cover_url(item, base, slug)
            else:
                result[key] = _rewrite_cover_fields(item, base, slug)
        return result
    if isinstance(value, list):
        return [_rewrite_cover_fields(item, base, slug) for item in value]
    return value


def rewrite_public_queue_payload(
    settings, station_row, payload: dict, base: str
) -> dict:
    """Rewrite only public cover URLs for the station-scoped queue contract."""

    if not isinstance(payload, dict):
        return payload
    return _rewrite_cover_fields(payload, base, station_row["slug"])


def rewrite_public_payload(
    settings,
    station_row,
    payload: dict,
    base: str,
    *,
    conn=None,
    resolved: dict | None = None,
) -> dict:
    if not isinstance(payload, dict):
        return payload
    from . import origins as origins_module

    if resolved is None and conn is not None:
        resolved = origins_module.resolve(conn, settings)
    result = _rewrite_cover_fields(payload, base, station_row["slug"])
    urls = station_urls(base, station_row["slug"])
    origins = station_origins_urls(
        settings, station_row["slug"], conn=conn, resolved=resolved
    )
    from .operations import station_maintenance_fields

    maintenance = station_maintenance_fields(station_row)
    station = result.get("station")
    if isinstance(station, dict):
        station["id"] = station_row["id"]
        station["slug"] = station_row["slug"]
        station["name"] = station_row["name"]
        station["description"] = station_row["description"] or ""
        station["genre"] = station_row["genre"] or ""
        station["stream_name"] = station_row["stream_name"] or station_row["name"]
        station["icon"] = station_row["icon"]
        station["color"] = station_row["color"]
        station["visible"] = bool(station_row["visible"])
        station["stream_url"] = urls["stream"]
        station["m3u_url"] = urls["m3u"]
        station["pls_url"] = urls["pls"]
        station["base_url"] = base
        station["public_origins"] = origins
        station["urls"] = urls
        station["origins"] = origins
        if resolved is not None:
            station["primary_url"] = resolved["primary_url"]
            station["reserve_url"] = resolved["reserve_url"]
            station["request_origin"] = base
        station["maintenance"] = maintenance["maintenance"]
        station["maintenance_state"] = maintenance["maintenance_state"]
        station["maintenance_since"] = maintenance["maintenance_since"]
        station["maintenance_reason"] = maintenance["maintenance_reason"]
        if maintenance["maintenance"]:
            station["status"] = "off"
            station["status_label"] = "Обслуживание"
            station["reason"] = "maintenance"
            station["desired"] = station_row["desired_state"]
            station["desired_state"] = station_row["desired_state"]
    result["urls"] = urls
    if resolved is not None:
        result["primary_url"] = resolved["primary_url"]
        result["reserve_url"] = resolved["reserve_url"]
        result["request_origin"] = base
    return result


def rewrite_sse_line(
    settings,
    station_row,
    line: str,
    base: str,
    *,
    conn=None,
    resolved: dict | None = None,
) -> str:
    prefix = "data:"
    if not line.startswith(prefix):
        return line
    raw = line[len(prefix):]
    stripped = raw.strip()
    if not stripped:
        return line
    try:
        payload = json.loads(stripped)
    except ValueError:
        return line
    if not isinstance(payload, dict):
        return line
    rewritten = rewrite_public_payload(
        settings, station_row, payload, base, conn=conn, resolved=resolved
    )
    return prefix + " " + json.dumps(rewritten, ensure_ascii=False)


VALID_HEALTH_STATES = {"off", "starting", "on_air", "no_music", "reconnecting", "error"}


async def fetch_station_health(app, station_row) -> dict | None:
    """Best-effort read-only station state for catalog/admin lists."""

    settings = app.state.settings
    headers = {
        "X-VD-Platform-Token": station_service_token(settings, station_row),
        "X-VD-Station-Id": station_row["id"],
        "X-VD-Station-Slug": station_row["slug"],
        "Accept": "application/json",
    }
    client = _client_for(
        app, "station", httpx.Timeout(2.0, connect=0.5, read=1.5, write=1.5)
    )
    try:
        response = await client.get(
            station_base_url(settings, station_row) + "/api/internal/platform/health",
            headers=headers,
        )
        if response.status_code != 200:
            return None
        data = response.json()
        return data if isinstance(data, dict) else None
    except Exception:  # noqa: BLE001 - health enrichment is optional
        return None
    finally:
        await client.aclose()


async def wait_station_ready(
    app,
    station_row,
    *,
    timeout: float | None = None,
    interval: float | None = None,
) -> dict | None:
    """Poll the station management health endpoint until ready or timeout."""

    settings = app.state.settings
    total = float(
        settings.station_start_timeout if timeout is None else timeout
    )
    delay = max(
        0.01,
        float(settings.station_start_poll_interval if interval is None else interval),
    )
    deadline = time.monotonic() + max(0.0, total)
    while True:
        health = await fetch_station_health(app, station_row)
        if (
            isinstance(health, dict)
            and health.get("ok") is not False
            and health.get("healthy") is not False
        ):
            return health
        if time.monotonic() >= deadline:
            return None
        await asyncio.sleep(delay)


async def reconcile_station_stopped(app, station_row) -> dict:
    """Tell a reachable station backend that the platform stopped its engine.

    The root worker may not be able to update the station SQLite (busy/locked or
    permissions), so after a successful platform stop the backend applies the
    local stopped transition and purges deferred deletions. Failure is reported
    honestly and never starts/stops services through another path.
    """

    settings = app.state.settings
    headers = {
        "X-VD-Platform-Token": station_service_token(settings, station_row),
        "X-VD-Station-Id": station_row["id"],
        "X-VD-Station-Slug": station_row["slug"],
        "Accept": "application/json",
        "Content-Type": "application/json",
    }
    client = _client_for(app, "station", JSON_TIMEOUT)
    try:
        response = await client.post(
            station_base_url(settings, station_row) + "/api/internal/station/stopped",
            headers=headers,
            json={},
        )
    except Exception:  # noqa: BLE001 - station may be intentionally unreachable
        return {"applied": False, "error": "unreachable"}
    finally:
        await client.aclose()
    if 200 <= response.status_code < 300:
        try:
            data = response.json()
        except ValueError:
            data = {}
        if not isinstance(data, dict):
            data = {}
        return {
            "applied": True,
            "status_code": response.status_code,
            "desired": data.get("desired"),
            "state": data.get("state"),
        }
    if response.status_code == 404:
        return {
            "applied": False,
            "status_code": response.status_code,
            "error": "not_supported",
        }
    error = "station_rejected"
    try:
        data = response.json()
        detail = data.get("detail") if isinstance(data, dict) else None
        if isinstance(detail, dict) and detail.get("code"):
            error = str(detail["code"])
    except ValueError:
        pass
    return {
        "applied": False,
        "status_code": response.status_code,
        "error": error,
    }


async def forward_station_json(
    request: Request, station_row, method: str, path: str, payload: dict
):
    """Forward one narrow JSON request to a station backend."""

    settings = request.app.state.settings
    headers = {
        "Accept": "application/json",
        "Content-Type": "application/json",
    }
    headers.update(internal_headers(request, station_row))
    client = _client_for(request.app, "station", JSON_TIMEOUT)
    try:
        response = await client.request(
            method,
            station_base_url(settings, station_row) + path,
            headers=headers,
            json=payload,
        )
    except Exception:  # noqa: BLE001
        return JSONResponse(
            {"detail": {"code": "station_unavailable", "message": "Станция временно недоступна."}},
            status_code=502,
        )
    finally:
        await client.aclose()
    out_headers = filter_response_headers(response)
    out_headers.pop("content-length", None)
    return Response(
        content=response.content,
        status_code=response.status_code,
        headers=out_headers,
    )


def health_enrichment(station_row, health: dict | None) -> dict:
    from .operations import station_maintenance_fields

    maintenance = station_maintenance_fields(station_row)
    desired = station_row["desired_state"]
    status = None
    listeners = None
    status_reason = None
    operation_extra = None
    if isinstance(health, dict):
        detail = health.get("detail")
        source = detail if isinstance(detail, dict) else health
        if isinstance(source, dict):
            present = {
                key: source[key]
                for key in (
                    "operation_id",
                    "phase",
                    "active_operation",
                    "last_operation",
                    "state_revision",
                    "applied_revision",
                    "sync",
                )
                if key in source
            }
            if present:
                operation_extra = present
        raw_state = health.get("state")
        if raw_state is None and isinstance(health.get("station"), dict):
            raw_state = health["station"].get("state")
        if raw_state in VALID_HEALTH_STATES:
            status = raw_state
        raw_reason = health.get("reason")
        if raw_reason is None and isinstance(health.get("station"), dict):
            raw_reason = health["station"].get("reason")
        if isinstance(raw_reason, str) and raw_reason:
            status_reason = raw_reason
        raw_desired = health.get("desired")
        if raw_desired is None and isinstance(health.get("station"), dict):
            raw_desired = health["station"].get("desired")
        if raw_desired in ("playing", "stopped"):
            desired = raw_desired
        raw_listeners = health.get("listeners")
        if isinstance(raw_listeners, dict):
            raw_listeners = raw_listeners.get("count")
        if isinstance(raw_listeners, int) and not isinstance(raw_listeners, bool):
            listeners = max(0, raw_listeners)
        if status is not None:
            from app import playback_operations

            detail = health.get("detail")
            active = health.get("active_operation") or (
                detail.get("active_operation") if isinstance(detail, dict) else None
            )
            status, presented_reason = playback_operations.present_status(
                status,
                status_reason,
                desired=desired,
                active_operation=active if isinstance(active, dict) else None,
            )
            if presented_reason != status_reason:
                status_reason = presented_reason
    if maintenance["maintenance"]:
        # A technically stopped station never reports a false on-air state,
        # while its desired intent remains visible separately.
        status = "off"
        desired = station_row["desired_state"]
        reason = "maintenance"
    else:
        reason = status_reason
        if status is None:
            status = "off" if desired == "stopped" else "error"
    payload = {
        "status": status,
        "desired": desired,
        "desired_state": desired,
        "listeners": listeners,
        "maintenance": maintenance["maintenance"],
        "maintenance_state": maintenance["maintenance_state"],
        "maintenance_since": maintenance["maintenance_since"],
        "maintenance_reason": maintenance["maintenance_reason"],
        "reason": reason,
    }
    if operation_extra:
        payload.update(operation_extra)
    return payload


def public_station_payload(
    settings,
    station_row,
    base: str,
    *,
    health: dict | None = None,
    conn=None,
    resolved: dict | None = None,
) -> dict:
    from . import origins as origins_module

    if resolved is None and conn is not None:
        resolved = origins_module.resolve(conn, settings)
    if resolved is not None:
        base = base or resolved["primary"]
    extra = health_enrichment(station_row, health)
    return {
        "id": station_row["id"],
        "slug": station_row["slug"],
        "name": station_row["name"],
        "description": station_row["description"] or "",
        "genre": station_row["genre"] or "",
        "stream_name": station_row["stream_name"] or station_row["name"],
        "icon": station_row["icon"],
        "color": station_row["color"],
        "visible": bool(station_row["visible"]),
        "desired": extra["desired"],
        "desired_state": extra["desired"],
        "status": extra["status"],
        "listeners": extra["listeners"],
        "maintenance": extra["maintenance"],
        "maintenance_state": extra["maintenance_state"],
        "maintenance_since": extra["maintenance_since"],
        "maintenance_reason": extra["maintenance_reason"],
        "reason": extra["reason"],
        "urls": station_urls(base, station_row["slug"]),
        "origins": station_origins_urls(
            settings, station_row["slug"], conn=conn, resolved=resolved
        ),
        "primary_url": resolved["primary_url"] if resolved is not None else None,
        "reserve_url": resolved["reserve_url"] if resolved is not None else None,
        "request_origin": base,
    }


async def proxy_icecast_mount(request: Request, station_row):
    """Stream the shared Icecast mount without buffering the whole stream."""

    settings = request.app.state.settings
    url = f"{settings.icecast_base_url}/s-{station_row['id']}.mp3"
    is_head = request.method.upper() == "HEAD"
    # Icecast 2.4.4 rejects HEAD requests on mount endpoints with 400. Probe the
    # mount with GET and close immediately to obtain real headers without
    # buffering the stream or failing a valid client HEAD request.
    method = "GET"
    client = _client_for(request.app, "icecast", STREAM_TIMEOUT)
    upstream_headers = {
        "Accept": "audio/mpeg",
        "Accept-Encoding": "identity",
    }
    requested_metadata = request.headers.get("icy-metadata")
    if requested_metadata is not None:
        clean_metadata = "".join(
            ch for ch in str(requested_metadata).strip()
            if ch.isdigit()
        )[:8]
        if clean_metadata:
            upstream_headers["Icy-MetaData"] = clean_metadata
    try:
        upstream_request = client.build_request(
            method,
            url,
            headers=upstream_headers,
        )
        upstream = await client.send(upstream_request, stream=True)
    except Exception:  # noqa: BLE001
        await client.aclose()
        return JSONResponse(
            {"detail": {"code": "stream_unavailable", "message": "Поток станции недоступен."}},
            status_code=503,
        )
    if upstream.status_code != 200:
        status = 404 if upstream.status_code == 404 else 503
        await upstream.aclose()
        await client.aclose()
        return JSONResponse(
            {
                "detail": {
                    "code": "stream_unavailable",
                    "message": "Станция сейчас не в эфире или поток недоступен.",
                }
            },
            status_code=status,
        )
    headers = {
        "Content-Type": upstream.headers.get("content-type", "audio/mpeg") or "audio/mpeg",
        "Cache-Control": "no-cache, no-store",
        "X-Accel-Buffering": "no",
    }
    for name in (
        "icy-name",
        "icy-description",
        "icy-genre",
        "icy-br",
        "icy-metaint",
        "icy-pub",
        "icy-url",
    ):
        value = upstream.headers.get(name)
        if value:
            clean = _safe_header_value(value)
            if clean:
                headers["-".join(part.capitalize() for part in name.split("-"))] = clean

    async def _audio_generator():
        try:
            async for chunk in upstream.aiter_raw():
                if chunk:
                    yield chunk
        except asyncio.CancelledError:
            raise
        finally:
            await upstream.aclose()
            await client.aclose()

    if is_head:
        await upstream.aclose()
        await client.aclose()
        return Response(status_code=200, headers=headers)
    return StreamingResponse(_audio_generator(), status_code=200, headers=headers)
