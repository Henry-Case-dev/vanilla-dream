"""Canonical public URL helpers for both configured HTTPS origins."""

from __future__ import annotations

from app.public_origins import origin_entries


def public_origin_entries(settings) -> list[dict]:
    origins = tuple(settings.public_origins or ())
    primary = settings.public_base_url
    if primary not in origins and primary.startswith("https://"):
        origins = (primary, *origins)
    result = []
    for origin in origins:
        result.append(
            {
                "id": origin.removeprefix("https://").removeprefix("http://"),
                "label": origin.removeprefix("https://").removeprefix("http://"),
                "origin": origin,
                "primary": origin == primary,
            }
        )
    return result


def token_links(settings, token: str, route_prefix: str, api_path: str) -> dict:
    entries = public_origin_entries(settings)
    links = []
    for entry in entries:
        origin = entry["origin"]
        links.append(
            {
                "id": entry["id"],
                "origin": origin,
                "primary": bool(entry["primary"]),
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


def station_origins_urls(settings, slug: str) -> list[dict]:
    entries = public_origin_entries(settings)
    return [
        {
            "id": entry["id"],
            "origin": entry["origin"],
            "label": entry["label"],
            "primary": entry["primary"],
            "urls": station_urls(entry["origin"], slug),
        }
        for entry in entries
    ]


def request_base(request, settings) -> str:
    trusted = getattr(request.state, "trusted_origin", None)
    if trusted and trusted in (settings.public_origins or ()):
        return trusted
    primary = settings.public_base_url
    origins = settings.public_origins or ()
    if primary.startswith("http://"):
        return primary
    try:
        primary_id, entries = origin_entries(origins, primary)
        del primary_id
        return entries[0]["origin"] if entries else primary
    except ValueError:
        return primary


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
