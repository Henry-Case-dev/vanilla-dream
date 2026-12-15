"""Canonical public URL helpers for both configured HTTPS origins."""

from __future__ import annotations

from . import db, origins


def _resolved(settings, conn=None) -> dict:
    if conn is not None:
        return origins.resolve(conn, settings)
    opened = db.open_db(settings)
    try:
        return origins.resolve(opened, settings)
    finally:
        opened.close()


def public_origin_entries(settings, conn=None) -> list[dict]:
    return _resolved(settings, conn)["origins"]


def token_links(settings, token: str, route_prefix: str, api_path: str, *, conn=None) -> dict:
    resolved = _resolved(settings, conn)
    links = []
    for entry in resolved["origins"]:
        origin = entry["origin"]
        links.append(
            {
                "id": entry["id"],
                "origin": origin,
                "role": entry["role"],
                "primary": bool(entry["primary"]),
                "reserve": bool(entry["reserve"]),
                "url": f"{origin}/{route_prefix}/{token}",
                "api_url": f"{origin}{api_path}",
            }
        )
    primary = next((item for item in links if item["primary"]), links[0] if links else None)
    reserve = next((item for item in links if not item["primary"]), None)
    return {
        "token": token,
        "primary": primary["url"] if primary else None,
        "reserve": reserve["url"] if reserve else None,
        "primary_url": primary["url"] if primary else None,
        "reserve_url": reserve["url"] if reserve else None,
        "api_url": primary["api_url"] if primary else None,
        "primary_link": primary,
        "reserve_link": reserve,
        "all": links,
        "origins": resolved["origins"],
    }


def station_urls(base: str, slug: str) -> dict:
    root = f"{base}/{slug}"
    return {
        "player": f"{root}/",
        "stream": f"{root}/radio.mp3",
        "mp3": f"{root}/radio.mp3",
        "m3u": f"{root}/radio.m3u",
        "pls": f"{root}/radio.pls",
        "api": f"{base}/api/public/stations/{slug}",
        "metadata": f"{base}/api/public/stations/{slug}/now-playing",
        "history": f"{base}/api/public/stations/{slug}/history",
        "events": f"{base}/api/public/stations/{slug}/events",
    }


def station_origins_urls(settings, slug: str, *, conn=None, resolved: dict | None = None) -> list[dict]:
    resolved = resolved or _resolved(settings, conn)
    return [
        {
            "id": entry["id"],
            "origin": entry["origin"],
            "label": entry["label"],
            "primary": entry["primary"],
            "reserve": entry["reserve"],
            "role": entry["role"],
            "urls": station_urls(entry["origin"], slug),
        }
        for entry in resolved["origins"]
    ]


def request_base(request, settings, conn=None) -> str:
    """Origin for this response: the requested allowed origin, else global primary."""

    resolved = _resolved(settings, conn)
    allowlist = tuple(resolved["allowlist"])
    trusted = getattr(request.state, "trusted_origin", None)
    if trusted and trusted in allowlist:
        return trusted
    return resolved["primary"]


def safe_relative_rest(rest: str) -> str:
    """Validate a catch-all path segment before appending it to an upstream URL.

    Rejects percent-encoded sequences as well as backslash, NUL/control chars
    and any empty, dot or parent segment. This must run on the already decoded
    route parameter and the caller also rejects percent-encoded raw paths
    before Starlette decodes them.
    """

    if not isinstance(rest, str) or not rest:
        raise ValueError("invalid path")
    if any(part in rest for part in ("%", "\\", "\x00")):
        raise ValueError("invalid path")
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in rest):
        raise ValueError("invalid path")
    parts = rest.split("/")
    if any(part in ("", ".", "..") for part in parts):
        raise ValueError("invalid path")
    return rest
