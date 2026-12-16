"""Public API: now playing, history, SSE, player link files and covers."""

from __future__ import annotations

import asyncio
import contextlib
import json
import sqlite3
from datetime import datetime

from fastapi import APIRouter, Depends, Request, Response
from fastapi.responses import (
    FileResponse,
    JSONResponse,
    PlainTextResponse,
    StreamingResponse,
)

from . import db, media, queue_engine, scheduler
from .auth import get_conn
from .config import public_stream_prefix
from .models import (
    STATE_LABELS,
    playlist_auto_cover,
    public_cover_url,
    source_payload,
)
from .public_origins import (
    origin_entries,
    safe_public_base,
)
from .util import ApiError, clamp, is_relative_to, parse_iso

router = APIRouter(tags=["public"])

SSE_INTERVAL = 5
SSE_HEARTBEAT = 15
SSE_TICK = 1.0
COVER_CACHE = "public, max-age=300"


def _snapshot_revisions(payload) -> tuple[str, int, int, int] | None:
    """(data_generation, state, queue, history) carried by an SSE snapshot."""

    if not isinstance(payload, dict):
        return None
    generation = payload.get("data_generation")
    if not isinstance(generation, str) or not generation:
        return None
    station = payload.get("station") or {}
    try:
        return (
            generation,
            int(station.get("state_revision") or 0),
            int(payload.get("queue_revision") or 0),
            int(payload.get("history_revision") or 0),
        )
    except (TypeError, ValueError):
        return None


def _snapshot_server_time(payload):
    """Parsed server timestamp; the primary ordering signal across restores."""

    if not isinstance(payload, dict):
        return None
    value = payload.get("server_time")
    if not isinstance(value, str) or not value:
        return None
    return parse_iso(value)


def _is_stale_snapshot(
    payload,
    previous: tuple[str, int, int, int] | None,
    previous_time: datetime | None = None,
) -> bool:
    """Reject an older snapshot unless a new data generation superseded it.

    A restored backup can legitimately move every revision backwards while
    keeping the same stored generation (a backup of the same database carries
    the same token). Server time orders snapshots in that case: a newer
    ``server_time`` is a new baseline, while an older one is genuinely stale.

    Revision counters normally grow, so when the generation changes or the
    server time is unavailable/equal the explicit generation and revisions
    decide.
    """

    current = _snapshot_revisions(payload)
    if current is None or previous is None:
        return False
    if current[0] != previous[0]:
        # An explicit new generation is accepted even if its revisions (or a
        # skewed clock) look older: a restore must be able to reset the stream.
        return False
    incoming_time = _snapshot_server_time(payload)
    if previous_time is not None and incoming_time is not None:
        if incoming_time < previous_time:
            return True
        if incoming_time > previous_time:
            return False
    return (
        current[1] < previous[1]
        or current[2] < previous[2]
        or current[3] < previous[3]
    )


def _read_revisions(app):
    """Cheap change signal for the SSE hub (one query set, no full snapshot)."""

    settings = getattr(app.state, "settings", None)
    if settings is None or not hasattr(settings, "db_path"):
        return None
    conn = None
    try:
        conn = db.open_db(settings)
        return (
            scheduler.peek_data_generation(conn),
            queue_engine.state_revision(conn),
            queue_engine.queue_revision(conn),
            queue_engine.history_revision(conn),
            db.get_setting(conn, "public_base_url"),
        )
    except Exception:  # noqa: BLE001 - a transient DB issue must not kill SSE
        return None
    finally:
        if conn is not None:
            conn.close()


class _SseHub:
    """Per-app fan-out: one watcher, a shared version, per-subscriber positions.

    Subscribers never clear a shared event. The watcher is the only consumer of
    ``now_playing_changed`` and publishes a monotonically growing version; each
    subscriber remembers the version it already sent, so one client cannot
    swallow another client's notification.
    """

    def __init__(self, app):
        self.app = app
        self._condition = asyncio.Condition()
        self._version = 0
        self._subscribers = 0
        self._task: asyncio.Task | None = None
        self._revisions = None
        self._running = False
        self._cache_lock = asyncio.Lock()
        self._cache_version = -1
        self._cache_payload = None

    @property
    def version(self) -> int:
        return self._version

    async def subscribe(self) -> int:
        async with self._condition:
            self._subscribers += 1
            if self._task is None or self._task.done():
                self._running = True
                self._task = asyncio.create_task(
                    self._watch(), name="vd-sse-hub"
                )
            return self._version

    async def unsubscribe(self) -> None:
        task = None
        async with self._condition:
            self._subscribers = max(0, self._subscribers - 1)
            if self._subscribers == 0 and self._task is not None:
                self._running = False
                task, self._task = self._task, None
        if task is not None:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task

    async def wait(self, seen: int, timeout: float) -> int:
        async with self._condition:
            if self._version <= seen:
                try:
                    await asyncio.wait_for(self._condition.wait(), timeout=timeout)
                except (asyncio.TimeoutError, TimeoutError):
                    pass
            return self._version

    async def _publish(self) -> None:
        async with self._condition:
            self._version += 1
            self._condition.notify_all()

    async def snapshot(self, version: int, builder):
        """Build one heavy snapshot per published version, shared by clients."""

        async with self._cache_lock:
            if self._cache_version == version and self._cache_payload is not None:
                return self._cache_payload
            payload = await asyncio.to_thread(builder)
            self._cache_version = version
            self._cache_payload = payload
            return payload

    async def _watch(self) -> None:
        try:
            while self._running:
                shutdown = getattr(self.app.state, "shutdown_event", None)
                if shutdown is not None and shutdown.is_set():
                    return
                changed = False
                event = getattr(self.app.state, "now_playing_changed", None)
                if event is not None and event.is_set():
                    # The watcher is the single clearer; subscribers only read
                    # the resulting version, so no notification is lost.
                    event.clear()
                    changed = True
                revisions = await asyncio.to_thread(_read_revisions, self.app)
                if revisions is not None:
                    # The first poll only establishes the baseline; the
                    # subscriber already receives a fresh initial snapshot.
                    if self._revisions is not None and revisions != self._revisions:
                        changed = True
                    self._revisions = revisions
                if changed:
                    await self._publish()
                try:
                    if event is not None:
                        await asyncio.wait_for(event.wait(), timeout=SSE_TICK)
                    else:
                        await asyncio.sleep(SSE_TICK)
                except (asyncio.TimeoutError, TimeoutError):
                    pass
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - subscribers keep their 5s fallback
            import logging

            logging.getLogger("vdradio.sse").exception("SSE hub watcher failed")


def _hub_for(app) -> _SseHub:
    hub = getattr(app.state, "sse_hub", None)
    if hub is None:
        hub = _SseHub(app)
        app.state.sse_hub = hub
    return hub


def public_base(conn: sqlite3.Connection, settings) -> str:
    value = db.get_setting(conn, "public_base_url") or settings.public_base_url
    return safe_public_base(value, settings.public_base_url, settings.public_origins)


def request_public_base(request: Request, conn: sqlite3.Connection, settings) -> str:
    """Choose a playlist URL only for this request's explicitly allowed Host."""

    origin = request.state.trusted_origin
    return origin if origin in settings.public_origins else public_base(conn, settings)


def _public_track(track: sqlite3.Row, settings, base: str) -> dict:
    effective_cover = track["custom_cover_path"] or track["cover_path"]
    cover_url = (
        public_cover_url(settings, track["id"], track, base=base)
        if effective_cover
        else None
    )
    return {
        "id": track["id"],
        "title": track["title"],
        "artist": track["artist"],
        "album": track["album"],
        "genre": track["genre"],
        "year": track["year"],
        "cover_url": cover_url,
        "duration": track["duration"],
    }


def _no_source() -> dict:
    return {
        "kind": "none",
        "label": "Источник не выбран",
        "playlist_id": None,
        "name": None,
    }


def build_now_playing(
    conn: sqlite3.Connection,
    app,
    now: datetime | None = None,
    *,
    generation: str | None = None,
) -> dict:
    settings = app.state.settings
    clock = app.state.clock
    now = now or clock.now()
    base = public_base(conn, settings)
    _, public_origins = origin_entries(settings.public_origins, base)
    if generation is None:
        generation = scheduler.peek_data_generation(conn)
    status = getattr(app.state, "station_status", None)
    if status is None:
        status = app.state.station.status(conn, now)
    stats = getattr(app.state, "stats", None)
    if stats is None:
        stats = app.state.icecast.stats() if app.state.icecast is not None else {"available": False}

    playback = queue_engine.playback_payload(conn, settings, now)
    if status.get("desired") != "playing" or status.get("has_current") is False:
        playback = None
    track_payload: dict | None = None
    source = _no_source()
    if playback is not None:
        row = conn.execute("SELECT * FROM tracks WHERE id = ?", (playback["track"]["id"],)).fetchone()
        if row is not None:
            track_payload = _public_track(row, settings, base)
            # The current instance finishes the old file: duration and progress
            # come from the snapshot taken at track start, not from the row's
            # freshly replaced metadata.
            track_payload["duration"] = playback["duration"]
            track_payload.update(
                {
                    "started_at": playback["started_at"],
                    "elapsed": playback["elapsed"],
                    "progress": round(
                        clamp(
                            playback["elapsed"] / playback["duration"]
                            if playback["duration"]
                            else 0.0,
                            0.0,
                            1.0,
                        ),
                        4,
                    ),
                }
            )
            source = playback["source"]

    preview = queue_engine.next_track_preview(conn, settings)
    if status.get("desired") != "playing":
        preview = None
    next_track = None
    if preview is not None:
        next_track = {
            "id": preview["track"]["id"],
            "title": preview["track"]["title"],
            "artist": preview["track"]["artist"],
            "album": preview["track"]["album"],
            "duration": preview["track"]["duration"],
            "cover_url": preview["track"]["cover_url"],
            "source": preview["source"],
        }

    change_at, rule_name = scheduler.next_schedule_change(conn, now)
    stats_available = bool(stats.get("available"))
    bitrate = stats.get("bitrate") if stats_available else None
    state = status.get("state", "off")
    public_reason = status.get("reason")
    active_operation = status.get("active_operation") or {}
    active_phase = (
        active_operation.get("phase") if isinstance(active_operation, dict) else None
    )
    if (
        status.get("desired") == "playing"
        and state == "error"
        and active_phase
        in ("accepted", "executing", "preparing_queue", "recovering", "unknown")
    ):
        # While the server is still preparing/recovering an accepted playback
        # operation, the public player must not surface a technical error or
        # internal identifiers, nor claim on-air before confirmation.
        state = "starting"
        public_reason = (
            "recovering"
            if active_phase in ("recovering", "unknown")
            else "engine_starting"
        )
    state_block = queue_engine.station_state(
        conn, settings, now, status=status, public=True
    )
    stream_prefix = public_stream_prefix(settings)
    return {
        "data_generation": generation,
        "queue_revision": queue_engine.queue_revision(conn),
        "history_revision": queue_engine.history_revision(conn),
        "station": {
            "name": db.get_setting(conn, "station_name"),
            "description": db.get_setting(conn, "station_description"),
            "status": state,
            "status_label": STATE_LABELS.get(state, state),
            "reason": public_reason,
            "mode": state_block.get("mode"),
            "effective_source": state_block.get("effective_source"),
            "state_revision": state_block.get("state_revision"),
            "desired": status.get("desired", db.get_setting(conn, "desired_state")),
            "stream_url": f"{base}{stream_prefix}/radio.mp3",
            "m3u_url": f"{base}{stream_prefix}/radio.m3u",
            "pls_url": f"{base}{stream_prefix}/radio.pls",
            "base_url": base,
            "public_origins": public_origins,
            "bitrate": bitrate,
        },
        "track": track_payload,
        "source": source,
        "listeners": {
            "available": stats_available,
            "count": int(stats.get("listeners") or 0) if stats_available else None,
        },
        "next_track": next_track,
        "next_schedule_change": (
            {"at": change_at.isoformat(), "rule_name": rule_name} if change_at else None
        ),
        "stats_available": stats_available,
        "server_time": now.isoformat(),
    }


def build_public_queue(
    conn: sqlite3.Connection,
    request: Request,
    now: datetime | None = None,
) -> dict:
    """Read-only public projection of the planned future queue positions.

    The engine's ``future_positions()`` list is the single source of order.
    Nothing here refills, rebuilds, shuffles, advances history, consumes QRNG
    entropy/quota or commits a transaction.
    """

    settings = request.app.state.settings
    now = now or request.app.state.clock.now()
    stopped = (db.get_setting(conn, "desired_state", "stopped") or "stopped") != "playing"
    items: list[dict] = []
    if not stopped:
        base = request_public_base(request, conn, settings)
        for row in queue_engine.future_positions(conn):
            track = conn.execute(
                "SELECT * FROM tracks WHERE id = ?", (row["track_id"],)
            ).fetchone()
            if track is None:
                continue
            effective_cover = track["custom_cover_path"] or track["cover_path"]
            cover_url = (
                public_cover_url(settings, track["id"], track, base=base)
                if effective_cover
                else None
            )
            items.append(
                {
                    "position": len(items),
                    "title": track["title"],
                    "artist": track["artist"],
                    "duration": track["duration"],
                    "cover_url": cover_url,
                }
            )
    return {
        "queue_revision": queue_engine.queue_revision(conn),
        "server_time": now.isoformat(),
        "stopped": stopped,
        "items": items,
    }


@router.api_route("/api/public/queue", methods=["GET", "HEAD"])
def queue(request: Request, conn: sqlite3.Connection = Depends(get_conn)):
    payload = build_public_queue(conn, request)
    if request.method == "HEAD":
        return Response(
            status_code=200,
            media_type="application/json",
            headers={"Cache-Control": "no-store"},
        )
    return JSONResponse(payload, headers={"Cache-Control": "no-store"})


@router.get("/api/public/now-playing")
def now_playing(request: Request, conn: sqlite3.Connection = Depends(get_conn)):
    generation = scheduler.ensure_data_generation(conn)
    conn.commit()
    return build_now_playing(conn, request.app, generation=generation)


@router.get("/api/public/history")
def history(
    request: Request,
    limit: int = 20,
    conn: sqlite3.Connection = Depends(get_conn),
):
    limit = max(1, min(int(limit or 20), 100))
    settings = request.app.state.settings
    generation = scheduler.ensure_data_generation(conn)
    conn.commit()
    # Cover URLs follow the explicitly allowed request origin so a reserve
    # domain does not keep pointing images at the unavailable primary.
    base = request_public_base(request, conn, settings)
    rows = conn.execute(
        "SELECT h.*, COALESCE(t.custom_cover_path, t.cover_path) AS cover_path, "
        "t.cover_path AS track_cover_path, t.custom_cover_path AS track_custom_cover_path, "
        "t.updated_at AS track_updated_at, t.replaced_at AS track_replaced_at "
        "FROM history h LEFT JOIN tracks t ON t.id = h.track_id "
        "ORDER BY h.started_at DESC, h.id DESC LIMIT ?",
        (limit,),
    ).fetchall()
    items = []
    for row in rows:
        items.append(
            {
                "id": row["id"],
                "track_id": row["track_id"],
                "title": row["title"],
                "artist": row["artist"],
                "album": row["album"],
                "started_at": row["started_at"],
                "ended_at": row["ended_at"],
                "source": source_payload(conn, row["source_kind"], row["source_ref"]),
                "cover_url": (
                    public_cover_url(
                        settings,
                        row["track_id"],
                        {
                            "cover_path": row["track_cover_path"],
                            "custom_cover_path": row["track_custom_cover_path"],
                            "updated_at": row["track_updated_at"],
                            "replaced_at": row["track_replaced_at"],
                        },
                        base=base,
                    )
                    if row["cover_path"] and row["track_id"]
                    else None
                ),
            }
        )
    return {
        "data_generation": generation,
        "server_time": request.app.state.clock.now().isoformat(),
        "items": items,
    }


async def _event_source(request: Request, *, shutdown_event=None, snapshot=None):
    """Yield SSE snapshots until shutdown or client disconnect.

    Each subscriber tracks its own hub version. A notification is never cleared
    by a subscriber, so several open players all receive important changes
    promptly while bursty writes are coalesced by the single hub watcher. The
    five-second periodic snapshot remains as the polling fallback.
    """

    app = request.app
    loop = asyncio.get_running_loop()
    shutdown = shutdown_event
    if shutdown is None:
        shutdown = getattr(app.state, "shutdown_event", None)
    if shutdown is None:
        shutdown = asyncio.Event()
    if shutdown.is_set() or await request.is_disconnected():
        return
    hub = _hub_for(app)
    take_snapshot = snapshot or (lambda: _snapshot(app))
    heartbeat_at = loop.time()
    last_sent = 0.0
    seen = await hub.subscribe()
    previous_revisions: tuple[str, int, int, int] | None = None
    previous_time: datetime | None = None
    try:
        while True:
            if shutdown.is_set():
                return
            if await request.is_disconnected():
                return
            now = loop.time()
            if (
                last_sent == 0.0
                or now - last_sent >= SSE_INTERVAL
                or hub.version > seen
            ):
                target = hub.version
                if target > seen:
                    # A burst of writes produced at most one hub version; all
                    # subscribers share the same heavy build for that version.
                    payload = await hub.snapshot(target, take_snapshot)
                else:
                    payload = await asyncio.to_thread(take_snapshot)
                if not _is_stale_snapshot(payload, previous_revisions, previous_time):
                    yield "data: " + json.dumps(payload, ensure_ascii=False) + "\n\n"
                    previous_revisions = (
                        _snapshot_revisions(payload) or previous_revisions
                    )
                    previous_time = _snapshot_server_time(payload) or previous_time
                    last_sent = loop.time()
                    heartbeat_at = max(heartbeat_at, last_sent)
                else:
                    # Never regress an already delivered generation; skip this
                    # stale build and wait for the next signal.
                    last_sent = loop.time()
                seen = max(seen, target)
            if loop.time() - heartbeat_at >= SSE_HEARTBEAT:
                heartbeat_at = loop.time()
                yield ": heartbeat\n\n"
            remaining = max(0.05, min(SSE_TICK, SSE_INTERVAL - (loop.time() - last_sent)))
            await hub.wait(seen, remaining)
    finally:
        # Cancels the shared watcher when the last client leaves or the app
        # shuts down. Subscriber-local state dies with the generator.
        await hub.unsubscribe()


def _snapshot(app) -> dict:
    conn = db.open_db(app.state.settings)
    try:
        generation = scheduler.ensure_data_generation(conn)
        conn.commit()
        return build_now_playing(conn, app, generation=generation)
    finally:
        conn.close()


@router.get("/api/public/events")
async def events(request: Request):
    return StreamingResponse(
        _event_source(request),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.get("/api/public/cover/{track_id}")
def public_cover(
    track_id: str,
    request: Request,
    source: str | None = None,
    conn: sqlite3.Connection = Depends(get_conn),
):
    row = conn.execute(
        "SELECT cover_path, custom_cover_path FROM tracks WHERE id = ?", (track_id,)
    ).fetchone()
    if row is None:
        raise ApiError(404, "cover_not_found", "Обложка не найдена.")
    settings = request.app.state.settings
    if source == "original":
        if not row["cover_path"]:
            raise ApiError(404, "cover_not_found", "Обложка не найдена.")
        path = settings.cover_dir / str(row["cover_path"])
        if not is_relative_to(path, settings.cover_dir) or not path.exists():
            raise ApiError(404, "cover_not_found", "Обложка не найдена.")
    else:
        path = media.effective_cover_path(settings, row)
        if path is None:
            raise ApiError(404, "cover_not_found", "Обложка не найдена.")
    return FileResponse(path, media_type="image/jpeg", headers={"Cache-Control": COVER_CACHE})


@router.get("/api/public/playlist-cover/{playlist_id}")
def playlist_cover(
    playlist_id: str,
    request: Request,
    conn: sqlite3.Connection = Depends(get_conn),
):
    settings = request.app.state.settings
    row = conn.execute(
        "SELECT cover_path FROM playlists WHERE id = ?", (playlist_id,)
    ).fetchone()
    if row is None:
        raise ApiError(404, "playlist_not_found", "Плейлист не найден.")
    if row["cover_path"]:
        path = settings.playlist_cover_dir / str(row["cover_path"])
        if is_relative_to(path, settings.playlist_cover_dir) and path.exists():
            return FileResponse(
                path, media_type="image/jpeg", headers={"Cache-Control": COVER_CACHE}
            )
    auto = playlist_auto_cover(conn, playlist_id)
    if not auto:
        raise ApiError(404, "cover_not_found", "Обложка не найдена.")
    path = settings.cover_dir / str(auto)
    if not is_relative_to(path, settings.cover_dir) or not path.exists():
        raise ApiError(404, "cover_not_found", "Обложка не найдена.")
    return FileResponse(path, media_type="image/jpeg", headers={"Cache-Control": COVER_CACHE})


def _stream_links(request: Request, conn: sqlite3.Connection, settings) -> tuple[str, str]:
    base = request_public_base(request, conn, settings)
    name = db.get_setting(conn, "station_name") or "Vanilla Dream Radio"
    return base, " ".join(name.splitlines())


@router.get("/radio.m3u")
def m3u(request: Request, conn: sqlite3.Connection = Depends(get_conn)):
    settings = request.app.state.settings
    base, name = _stream_links(request, conn, settings)
    prefix = public_stream_prefix(settings)
    body = f"#EXTM3U\n#EXTINF:-1,{name}\n{base}{prefix}/radio.mp3\n"
    return PlainTextResponse(body, media_type="audio/x-mpegurl")


@router.get("/radio.pls")
def pls(request: Request, conn: sqlite3.Connection = Depends(get_conn)):
    settings = request.app.state.settings
    base, name = _stream_links(request, conn, settings)
    prefix = public_stream_prefix(settings)
    body = (
        "[playlist]\n"
        "NumberOfEntries=1\n"
        f"File1={base}{prefix}/radio.mp3\n"
        f"Title1={name}\n"
        "Length1=-1\n"
        "Version=2\n"
    )
    return PlainTextResponse(body, media_type="audio/x-scpls")


# Station-scoped public aliases. The gateway normally strips
# /api/public/stations/<slug> before proxying to the internal old routes, but
# the station runtime can also answer its canonical prefix directly in tests
# and isolated deployments. The old internal routes above remain unchanged.
def _require_station_slug(request: Request, slug: str) -> None:
    configured = str(getattr(request.app.state.settings, "station_slug", "") or "")
    if not configured or slug != configured:
        raise ApiError(404, "station_not_found", "Станция не найдена.")


@router.get("/api/public/stations/{slug}/now-playing")
def station_now_playing(
    slug: str, request: Request, conn: sqlite3.Connection = Depends(get_conn)
):
    _require_station_slug(request, slug)
    return now_playing(request, conn)


@router.api_route(
    "/api/public/stations/{slug}/queue", methods=["GET", "HEAD"]
)
def station_queue(
    slug: str,
    request: Request,
    conn: sqlite3.Connection = Depends(get_conn),
):
    _require_station_slug(request, slug)
    return queue(request, conn)


@router.get("/api/public/stations/{slug}/history")
def station_history(
    slug: str,
    request: Request,
    limit: int = 20,
    conn: sqlite3.Connection = Depends(get_conn),
):
    _require_station_slug(request, slug)
    return history(request, limit, conn)


@router.get("/api/public/stations/{slug}/events")
async def station_events(slug: str, request: Request):
    _require_station_slug(request, slug)
    return await events(request)


@router.get("/api/public/stations/{slug}/cover/{track_id}")
def station_cover(
    slug: str,
    track_id: str,
    request: Request,
    source: str | None = None,
    conn: sqlite3.Connection = Depends(get_conn),
):
    _require_station_slug(request, slug)
    return public_cover(track_id, request, source, conn)


@router.get("/api/public/stations/{slug}/playlist-cover/{playlist_id}")
def station_playlist_cover(
    slug: str,
    playlist_id: str,
    request: Request,
    conn: sqlite3.Connection = Depends(get_conn),
):
    _require_station_slug(request, slug)
    return playlist_cover(playlist_id, request, conn)


@router.get("/{slug}/radio.m3u")
def station_m3u(slug: str, request: Request, conn: sqlite3.Connection = Depends(get_conn)):
    _require_station_slug(request, slug)
    return m3u(request, conn)


@router.get("/{slug}/radio.pls")
def station_pls(slug: str, request: Request, conn: sqlite3.Connection = Depends(get_conn)):
    _require_station_slug(request, slug)
    return pls(request, conn)

