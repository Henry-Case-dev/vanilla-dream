"""Public station catalog, public API proxy, playlists and Icecast stream."""

from __future__ import annotations

import asyncio
import re
import sqlite3

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse, Response

from app.util import ApiError

from . import db, origins as origins_module, proxy
from .registry import get_station_by_id, get_station_by_slug, require_station_by_slug
from .security import get_conn
from .urls import request_base

router = APIRouter(tags=["public"])

PUBLIC_PROXY_PREFIXES = (
    "now-playing",
    "history",
    "events",
    "queue",
    "cover/",
    "playlist-cover/",
)
_SAFE_PUBLIC_ID = r"[A-Za-z0-9_-]+"
_PUBLIC_PROXY_RE = re.compile(
    rf"^(?:now-playing|history|events|queue|(?:cover|playlist-cover)/{_SAFE_PUBLIC_ID})$"
)


def _station_still_public(settings, station_id: str) -> bool:
    conn = db.open_db(settings)
    try:
        return get_station_by_id(conn, station_id) is not None
    except sqlite3.Error:
        return False
    finally:
        conn.close()


def _stream_name(station_row) -> str:
    name = station_row["stream_name"] or station_row["name"] or "Radio"
    return " ".join(str(name).splitlines()).strip() or "Radio"


@router.get("/origins.json")
async def public_origins_bootstrap(
    request: Request,
    conn: sqlite3.Connection = Depends(get_conn),
):
    payload = origins_module.resolve(conn, request.app.state.settings)
    return JSONResponse(payload, headers={"Cache-Control": "no-store"})


@router.get("/api/public/stations")
async def public_stations(
    request: Request,
    conn: sqlite3.Connection = Depends(get_conn),
):
    settings = request.app.state.settings
    base = request_base(request, settings, conn)
    rows = conn.execute(
        "SELECT * FROM stations WHERE visible = 1 AND deleting = 0 "
        "AND provision_state = 'ready' "
        "ORDER BY order_index ASC, created_at ASC, id ASC"
    ).fetchall()
    health = await asyncio.gather(
        *(proxy.fetch_station_health(request.app, row) for row in rows),
        return_exceptions=True,
    )
    stations = []
    for row, item in zip(rows, health):
        health_data = item if isinstance(item, dict) else None
        stations.append(
            proxy.public_station_payload(
                settings, row, base, health=health_data, conn=conn
            )
        )
    return {"stations": stations}


@router.get("/api/public/stations/{slug}")
async def public_station(
    slug: str,
    request: Request,
    conn: sqlite3.Connection = Depends(get_conn),
):
    row = require_station_by_slug(conn, slug)
    settings = request.app.state.settings
    base = request_base(request, settings, conn)
    health_data = await proxy.fetch_station_health(request.app, row)
    return proxy.public_station_payload(
        settings, row, base, health=health_data, conn=conn
    )


def _raw_path_is_safe(request: Request) -> bool:
    raw_path = request.scope.get("raw_path")
    if not isinstance(raw_path, (bytes, bytearray)) or not raw_path:
        return False
    try:
        text = bytes(raw_path).decode("ascii")
    except UnicodeDecodeError:
        return False
    if "?" in text or "#" in text:
        return False
    if any(token in text for token in ("%", "\\", "\x00")):
        return False
    segments = text.split("/")
    # Leading slash produces one empty segment; no empty/dot segments after it.
    return all(segment not in ("", ".", "..") for segment in segments[1:])


def _public_proxy_path(rest: str, request: Request | None = None) -> str | None:
    if not isinstance(rest, str) or not rest:
        return None
    if request is not None and not _raw_path_is_safe(request):
        return None
    if not _PUBLIC_PROXY_RE.fullmatch(rest):
        return None
    return rest


@router.api_route(
    "/api/public/stations/{slug}/{rest:path}", methods=["GET", "HEAD"]
)
async def public_station_proxy(
    slug: str,
    rest: str,
    request: Request,
    conn: sqlite3.Connection = Depends(get_conn),
):
    row = require_station_by_slug(conn, slug)
    upstream_rest = _public_proxy_path(rest, request)
    if upstream_rest is None:
        raise ApiError(404, "not_found", "Не найдено.")
    settings = request.app.state.settings
    base = request_base(request, settings, conn)
    station_id = row["id"]
    is_json = upstream_rest in ("now-playing", "history")
    is_queue = upstream_rest == "queue"
    is_events = upstream_rest == "events"
    if is_json:
        rewriter = lambda payload: proxy.rewrite_public_payload(  # noqa: E731
            settings, row, payload, base, conn=conn
        )
    elif is_queue:
        rewriter = lambda payload: proxy.rewrite_public_queue_payload(  # noqa: E731
            settings, row, payload, base
        )
    else:
        rewriter = None
    response = await proxy.proxy_station_request(
        request,
        row,
        f"/api/public/{upstream_rest}",
        allow_json_rewrite=rewriter,
        sse_transform=(
            (lambda line: proxy.rewrite_sse_line(settings, row, line, base, conn=conn))
            if is_events
            else None
        ),
        check_allowed=lambda: _station_still_public(settings, station_id),
    )
    if is_queue:
        response.headers["Cache-Control"] = "no-store"
    return response


@router.api_route("/{slug}/radio.mp3", methods=["GET", "HEAD"])
async def station_stream(
    slug: str,
    request: Request,
    conn: sqlite3.Connection = Depends(get_conn),
):
    row = require_station_by_slug(conn, slug)
    return await proxy.proxy_icecast_mount(request, row)


@router.get("/{slug}/radio.m3u")
def station_m3u(
    slug: str,
    request: Request,
    conn: sqlite3.Connection = Depends(get_conn),
):
    row = require_station_by_slug(conn, slug)
    base = request_base(request, request.app.state.settings, conn)
    name = _stream_name(row)
    body = (
        "#EXTM3U\n"
        f"#EXTINF:-1,{name}\n"
        f"{base}/{row['slug']}/radio.mp3\n"
    )
    return Response(
        content=body,
        media_type="audio/x-mpegurl",
        headers={"Cache-Control": "no-store"},
    )


@router.get("/{slug}/radio.pls")
def station_pls(
    slug: str,
    request: Request,
    conn: sqlite3.Connection = Depends(get_conn),
):
    row = require_station_by_slug(conn, slug)
    base = request_base(request, request.app.state.settings, conn)
    name = _stream_name(row)
    body = (
        "[playlist]\n"
        "NumberOfEntries=1\n"
        f"File1={base}/{row['slug']}/radio.mp3\n"
        f"Title1={name}\n"
        "Length1=-1\n"
        "Version=2\n"
    )
    return Response(
        content=body,
        media_type="audio/x-scpls",
        headers={"Cache-Control": "no-store"},
    )
