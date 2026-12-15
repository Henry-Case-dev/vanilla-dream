"""Deployment grants membership. SQLite selects a preferred member only."""

from __future__ import annotations

import re

from fastapi import Request

DEFAULT_PUBLIC_ORIGINS = "https://vanilladream.duckdns.org"
_LABEL = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
_HOST = re.compile(rf"({_LABEL}(?:\.{_LABEL})+)\.?(?::443)?")
_LOCAL = re.compile(r"(localhost|127\.0\.0\.1|\[::1\]|testserver|testclient)(?::([0-9]{1,5}))?")


def request_host_origin(host: str) -> str | None:
    # ASCII FQDNs (IDNs in A-label form), like the radio Caddy host list.
    if not host.isascii():
        return None
    match = _HOST.fullmatch(host.lower())
    if match and len(match[1]) <= 253 and match[1][-1].isalpha():
        return "https://" + match[1]
    return None


def normalize_origin(value: str) -> str | None:
    if not isinstance(value, str) or value[:8].lower() != "https://":
        return None
    return request_host_origin(value[8:].removesuffix("/"))


def _local_origin(host: str) -> str | None:
    match = _LOCAL.fullmatch(host.lower())
    if not match:
        return None
    port = int(match[2] or 80)
    if 1 <= port <= 65535:
        return "http://" + match[1] + (f":{port}" if port != 80 else "")
    return None


def normalize_public_base(value: str, *, allow_local_http: bool = False) -> str | None:
    if allow_local_http and isinstance(value, str) and value.startswith("http://"):
        return _local_origin(value[7:].removesuffix("/"))
    return normalize_origin(value)


def configured_origins(
    raw: str | tuple[str, ...] | None = None, seed: str | None = None
) -> tuple[str, ...]:
    """Build the public origin pool.

    An explicit ``VD_PUBLIC_ORIGINS`` list is the only source of truth: the
    DuckDNS site is *not* appended to it, and the stored/seed primary must be a
    member. Duplicating the current layout silently would hide a real
    configuration drift. Only installations without that variable keep the
    historical DuckDNS default (plus their configured seed) for compatibility.
    An empty or whitespace-only value is treated as absent, so an empty
    EnvironmentFile assignment cannot produce a different pool than Caddy and
    the backend.
    """

    if seed is not None and normalize_origin(seed) != seed:
        raise ValueError("Invalid VD_PUBLIC_BASE_URL")
    if isinstance(raw, str):
        values = raw.split(",")
        if not any(value.strip(" ") for value in values):
            raw = None
    elif raw is not None:
        values = list(raw)
        if not any(str(value).strip(" ") for value in values):
            raw = None
    if raw is None:
        values = [DEFAULT_PUBLIC_ORIGINS]
        if seed and seed not in values:
            values.append(seed)
    else:
        values = raw.split(",") if isinstance(raw, str) else list(raw)
    origins = []
    for value in values:
        origin = normalize_origin(value.strip(" "))
        if origin is None:
            raise ValueError("VD_PUBLIC_ORIGINS requires HTTPS hostnames")
        if origin not in origins:
            origins.append(origin)
    if raw is not None and seed and seed not in origins:
        raise ValueError("VD_PUBLIC_BASE_URL must be included in VD_PUBLIC_ORIGINS")
    return tuple(origins)


def safe_public_base(value: str, fallback: str, public_origins: tuple[str, ...]) -> str:
    """An isolated HTTP installation may only use its explicit local base."""
    primary = normalize_public_base(value or fallback, allow_local_http=True)
    if primary and (primary in public_origins or (primary == fallback and primary.startswith("http://"))):
        return primary
    raise ValueError("Stored public_base_url is outside VD_PUBLIC_ORIGINS")


def origin_entries(origins: tuple[str, ...], primary: str) -> tuple[str, list[dict]]:
    # Never advertise a local HTTP fixture as a public HTTPS fallback.
    if primary.startswith("http://"):
        return "", []
    if primary not in origins:
        raise ValueError("Unconfigured primary origin")
    entries = []
    for origin in (primary, *(url for url in origins if url != primary)):
        host = origin.removeprefix("https://")
        entries.append({"id": host, "label": host, "origin": origin, "primary": origin == primary})
    return entries[0]["id"], entries


def local_request_host(host: str, peer: str | None) -> bool:
    if peer not in {"127.0.0.1", "::1", "testclient"}:
        return False
    if host.split(":")[0].lower() in {"testserver", "testclient"} and peer != "testclient":
        return False
    return _local_origin(host) is not None


def trusted_host(request, settings) -> str | None:
    hosts = request.headers.getlist("host")
    if len(hosts) != 1:
        return None
    host = hosts[0]
    peer = request.client.host if request.client else None
    if local_request_host(host, peer):
        return _local_origin(host)
    origin = request_host_origin(host)
    return origin if origin in settings.public_origins else None


def normalize_request_origin(value: str) -> str | None:
    # Unlike configured URLs, an Origin header cannot have a trailing slash.
    if value.endswith("/"):
        return None
    return normalize_public_base(value, allow_local_http=True)


def public_read(request) -> bool:
    path = request.scope["path"]
    if request.method not in ("GET", "HEAD"):
        return False
    if path in {
        "/api/public/now-playing",
        "/api/public/history",
        "/api/public/queue",
        "/api/public/stations",
    }:
        return True
    if re.fullmatch(r"/api/public/(?:playlist-)?cover/[^/]+", path) is not None:
        return True
    if re.fullmatch(
        r"/api/public/stations/[^/]+(?:/(?:now-playing|history|events|queue|(?:playlist-)?cover/[^/]+))?",
        path,
    ) is not None:
        return True
    # Public playlist files are read-only and may be fetched from a reserve
    # origin; audio stream URLs remain directly usable without CORS.
    slug = r"[a-z0-9](?:[a-z0-9-]{0,30}[a-z0-9])?"
    return re.fullmatch(rf"/{slug}/radio\.(?:m3u|pls)", path) is not None


class OriginPolicy:
    """Check before routing without buffering SSE, uploads or leased files."""

    def __init__(self, app, error):
        self.app = app
        self.error = error

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        request = Request(scope)
        settings = request.app.state.settings
        target = trusted_host(request, settings)
        if target is None:
            error = self.error(421, "untrusted_host", "Этот адрес станции не разрешён.")
            return await error(scope, receive, send)
        request.state.trusted_origin = target
        sources = request.headers.getlist("origin")
        source = normalize_request_origin(sources[0]) if len(sources) == 1 else None
        cross = bool(sources) and source != target
        readable = public_read(request)
        if cross and (
            not readable or target not in settings.public_origins or source not in settings.public_origins
            or any(key in request.headers for key in ("cookie", "authorization", "x-csrf-token", "x-internal-token"))
        ):
            error = self.error(403, "untrusted_origin", "Источник запроса не разрешён.")
            return await error(scope, receive, send)

        async def send_public(message):
            if message["type"] == "http.response.start":
                headers = message.setdefault("headers", [])
                headers.append((b"vary", b"Origin"))
                if cross:
                    headers.append((b"access-control-allow-origin", source.encode("ascii")))
            await send(message)

        await self.app(scope, receive, send_public if readable else send)
