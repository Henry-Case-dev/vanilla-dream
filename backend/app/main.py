"""FastAPI application factory: lifespan, scheduler task, error handlers."""

from __future__ import annotations

import asyncio
import dataclasses
import json
import logging
import os
import signal
import threading
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from . import __version__, api_admin, api_internal, api_public, auth, db, exports, media, queue_engine, randomness, uploads
from .enrichment.runtime import EnrichmentManager
from .upload_space import UploadSpaceMiddleware
from .config import Settings
from .public_origins import OriginPolicy
from .icecast import IcecastClient
from .liquidsoap import LiquidsoapClient
from .scheduler import SchedulerLoop
from .station import StationController
from .util import ApiError, Clock, to_iso

LOGGER = logging.getLogger("vdradio")


def _error(status: int, code: str, message: str, fields: dict | None = None) -> JSONResponse:
    detail: dict = {"code": code, "message": message}
    if fields:
        detail["fields"] = fields
    return JSONResponse({"detail": detail}, status_code=status)


def _install_shutdown_signal(shutdown_event: asyncio.Event) -> None:
    """Close long-lived SSE streams as soon as the service is asked to stop.

    Uvicorn sets its own SIGTERM/SIGINT handlers and only finishes the lifespan
    after it waited for connections; an open player tab would otherwise keep the
    process until the graceful-shutdown timeout. Chaining the previous handler
    means the shutdown event is set first, the SSE generators return, and the
    normal uvicorn shutdown proceeds immediately.
    """

    if os.name != "posix":
        return
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return

    for sig in (signal.SIGTERM, signal.SIGINT):
        try:
            previous = signal.getsignal(sig)
        except (ValueError, OSError):
            continue

        def handler(signum, frame, _previous=previous):
            try:
                loop.call_soon_threadsafe(shutdown_event.set)
            except RuntimeError:
                pass
            if callable(_previous):
                _previous(signum, frame)

        try:
            signal.signal(sig, handler)
        except (ValueError, OSError):
            continue


PLATFORM_ANU_MARKERS = ("platform-shared", "platform-own", "__platform__")


def _effective_anu_key(conn, settings: Settings) -> str:
    """Return the effective ANU marker/key for this station.

    In platform mode the gateway owns the real effective key and the QRNG
    service selects it from the verified station token. Only a non-secret
    opaque marker/digest survives a station backend restart; a legacy raw key
    found in the station DB is deleted rather than loaded or reused.
    Single-station deployments keep the existing admin-owned key fallback.
    """

    if getattr(settings, "platform_mode", False):
        stored = db.get_setting(conn, "_platform_effective_anu_key", "") or ""
        if stored and not stored.startswith(PLATFORM_ANU_MARKERS):
            # Legacy raw gateway key at rest: drop it without using it.
            db.delete_setting(conn, "_platform_effective_anu_key")
            db.set_setting(conn, "_platform_effective_anu_applied", "0")
            conn.commit()
            return ""
        if db.get_setting(conn, "_platform_effective_anu_applied") == "1":
            return stored
        return ""
    if randomness.saved_key_ui_owned(conn):
        return randomness.read_saved_key(conn)
    return settings.anu_api_key


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings: Settings = app.state.settings
    app.state.shutdown_event.clear()
    _install_shutdown_signal(app.state.shutdown_event)
    settings.ensure_directories()
    db.init_db(settings)
    if getattr(settings, "platform_mode", False):
        try:
            media.reset_platform_disk_claims(settings)
        except Exception:  # noqa: BLE001 - startup reset must not break offline boot
            LOGGER.warning("platform disk claim reset failed", exc_info=False)

    conn = db.open_db(settings)
    try:
        # The admin-editable key in SQLite wins once the owner has used the
        # settings card; otherwise the deployment environment is the source.
        effective_key = _effective_anu_key(conn, settings)
        if effective_key != settings.anu_api_key:
            settings = dataclasses.replace(settings, anu_api_key=effective_key)
            app.state.settings = settings
            app.state.station.settings = settings
            app.state.scheduler.settings = settings
        if effective_key:
            randomness.activate_anu_key(settings, effective_key)
        else:
            randomness.deactivate_anu_key()
        if getattr(settings, "platform_mode", False):
            platform_replace: dict = {}
            stored_slug = db.get_setting(conn, "_platform_station_slug", "") or ""
            if stored_slug and stored_slug != settings.station_slug:
                platform_replace["station_slug"] = stored_slug
            stored_origins = db.get_setting(conn, "_platform_public_origins", "") or ""
            if stored_origins:
                try:
                    origins_value = json.loads(stored_origins)
                except (TypeError, ValueError):
                    origins_value = None
                if isinstance(origins_value, list) and origins_value:
                    platform_replace["public_origins"] = tuple(
                        str(origin) for origin in origins_value
                    )
            if platform_replace:
                try:
                    settings = dataclasses.replace(settings, **platform_replace)
                except ValueError:
                    settings = settings
                else:
                    app.state.settings = settings
                    app.state.station.settings = settings
                    app.state.scheduler.settings = settings
                    if getattr(app.state, "icecast", None) is not None and hasattr(
                        app.state.icecast, "settings"
                    ):
                        app.state.icecast.settings = settings
        base = api_public.public_base(conn, settings)
        if base != settings.public_base_url:
            settings = dataclasses.replace(settings, public_base_url=base)
            app.state.settings = settings
            app.state.station.settings = settings
            app.state.scheduler.settings = settings
        # A backend-only restart must not disturb a running engine. The helper
        # compares the systemd instance (plus socket inode) before touching
        # prepared positions and is also used by the scheduler at runtime.
        app.state.station.invalidate_engine_instance()
        engine_instance_changed = app.state.station.reconcile_engine_instance(
            conn,
            app.state.clock.now(),
            sync_state=app.state.sync_state,
        )
        playback = conn.execute("SELECT * FROM playback_state WHERE singleton = 1").fetchone()
        desired_at_boot = db.get_setting(conn, "desired_state", "stopped")
        has_pending_delete = (
            conn.execute("SELECT 1 FROM tracks WHERE pending_delete = 1 LIMIT 1").fetchone()
            is not None
        )
        if desired_at_boot != "playing" and has_pending_delete:
            # After an interrupted stop with deferred deletion the stale engine
            # state must not block cleanup. A stopped station has no live engine
            # reference, so clear the stale sync error and current playback/queue
            # state. Without a pending deletion a backend-only restart keeps the
            # existing playback row.
            db.delete_setting(conn, "_engine_sync_error")
            queue_engine.discard_current_playback(conn, settings, app.state.clock.now())
            playback = None
        if playback is not None and playback["position_id"]:
            conn.execute(
                "UPDATE queue_positions SET state = 'current' WHERE id = ?",
                (playback["position_id"],),
            )
        auth.purge_expired_sessions(conn, app.state.clock.now())
        uploads.startup_cleanup(conn, settings)
        exports.startup_cleanup(conn, settings, app.state.clock.now())
        media.cleanup_retained_files(conn, settings)
        queue_engine.deactivate_expired_overrides(conn, app.state.clock.now())
        conn.commit()
        now = app.state.clock.now()
        # Cross-check the persisted current track against the live stream title
        # when Icecast is reachable. Mismatches are logged, never guessed away.
        try:
            stats = app.state.icecast.stats() if app.state.icecast is not None else {}
        except Exception:  # noqa: BLE001 - reconciliation is best effort
            stats = {}
        if playback is not None and playback["track_id"] and stats.get("mount_present"):
            track = conn.execute(
                "SELECT title, artist FROM tracks WHERE id = ?", (playback["track_id"],)
            ).fetchone()
            stream_title = str(stats.get("title") or "")
            if track is not None and stream_title:
                expected = (
                    f"{track['artist']} - {track['title']}"
                    if track["artist"]
                    else str(track["title"] or "")
                )
                if expected.lower() not in stream_title.lower() and str(
                    track["title"] or ""
                ).lower() not in stream_title.lower():
                    db.log_event(
                        conn,
                        "warning",
                        "engine",
                        "Название в потоке не совпадает с сохранённым текущим треком",
                        {"expected": expected, "stream": stream_title},
                        at=to_iso(now),
                    )
                    conn.commit()
        # Small demand-driven warmup so the first Shuffle after a restart can use
        # the configured quantum source without doing I/O in the queue lock.
        # LfDR is free and may be warmed even while stopped so a later start does
        # not lose the first large pass; ANU is only warmed for active playback.
        library_count = int(db.library_totals(conn)["count"] or 0)
        if (
            (settings.anu_api_key or settings.lfdr_api_url)
            and library_count
            and conn.execute("SELECT 1 FROM playlists WHERE shuffle = 1 LIMIT 1").fetchone()
        ):
            try:
                row = conn.execute(
                    "SELECT MAX(c) AS m FROM "
                    "(SELECT COUNT(*) AS c FROM playlist_tracks GROUP BY playlist_id)"
                ).fetchone()
                largest = max(library_count, int(row["m"] or 0) if row else 0)
                desired_playing = (
                    db.get_setting(conn, "desired_state") == "playing"
                )
                randomness.warmup(
                    settings,
                    randomness.needed_bytes_for_tracks(largest),
                    include_anu=desired_playing and bool(settings.anu_api_key),
                )
            except Exception:  # noqa: BLE001 - QRNG must never block startup
                LOGGER.warning("QRNG startup warmup failed", exc_info=True)
        queue_engine.ensure_queue(conn, settings, now)
        media.delete_pending_after_change(conn, settings)
        if engine_instance_changed and db.get_setting(conn, "desired_state") == "playing":
            try:
                queue_engine.sync_engine(
                    conn,
                    settings,
                    app.state.engine,
                    now=now,
                    force=True,
                    sync_state=app.state.sync_state,
                )
            except Exception:  # noqa: BLE001 - sync failure is reported by state
                LOGGER.exception("startup engine resync failed")
        if db.get_setting(conn, "desired_state") == "playing" and db.library_totals(conn)["count"]:
            db.delete_setting(conn, "_last_auto_start")
            conn.commit()
            try:
                status = app.state.station.status(conn, now, raw=True)
                app.state.station.auto_start_if_needed(conn, now, status)
            except Exception:  # noqa: BLE001 - engine resume must not stop the API
                LOGGER.exception("failed to resume desired state")
    finally:
        conn.close()

    scheduler: SchedulerLoop = app.state.scheduler
    enrichment_manager = getattr(app.state, "enrichment", None)
    if enrichment_manager is not None:
        enrichment_manager.settings = app.state.settings
        enrichment_manager.start()
    if settings.scheduler_enabled:
        scheduler.task = asyncio.create_task(scheduler.run(), name="vd-scheduler")
    try:
        yield
    finally:
        app.state.shutdown_event.set()
        if enrichment_manager is not None:
            enrichment_manager.stop()
        scheduler.stop()
        if scheduler.task is not None:
            try:
                await asyncio.wait_for(scheduler.task, timeout=5)
            except (asyncio.TimeoutError, TimeoutError, asyncio.CancelledError):
                scheduler.task.cancel()
        # The audio engine keeps playing on shutdown by design.


def create_app(
    settings: Settings | None = None,
    clock: Clock | None = None,
    station: StationController | None = None,
    engine=None,
    icecast=None,
) -> FastAPI:
    settings = settings or Settings.from_env()
    clock = clock or Clock()
    engine = (
        engine
        if engine is not None
        else LiquidsoapClient(
            settings.engine_socket, queue_link_dir=settings.queue_link_dir
        )
    )
    icecast = icecast if icecast is not None else IcecastClient(settings)
    station = station or StationController(settings, clock, engine=engine, icecast=icecast)

    app = FastAPI(title="Vanilla Dream Radio", version=__version__, lifespan=lifespan)
    app.state.settings = settings
    app.state.clock = clock
    app.state.engine = engine
    app.state.icecast = icecast
    app.state.station = station
    app.state.stats = None
    app.state.station_status = None
    app.state.next_schedule_change = None
    app.state.login_attempts = {}
    app.state.now_playing_changed = asyncio.Event()
    app.state.shutdown_event = asyncio.Event()
    app.state.sync_state = {}
    app.state.settings_lock = threading.Lock()
    app.state.scheduler = SchedulerLoop(
        app.state, settings, clock, station, engine, icecast
    )
    app.state.enrichment = EnrichmentManager(settings, clock, app=app)

    app.add_middleware(UploadSpaceMiddleware)
    app.add_middleware(OriginPolicy, error=_error)

    app.include_router(api_public.router)
    app.include_router(auth.router)
    app.include_router(api_admin.router)
    app.include_router(api_internal.router)

    @app.exception_handler(ApiError)
    async def _api_error(_request: Request, exc: ApiError):
        return JSONResponse(exc.payload(), status_code=exc.status_code)

    @app.exception_handler(RequestValidationError)
    async def _validation_error(_request: Request, exc: RequestValidationError):
        fields = {}
        for error in exc.errors():
            location = ".".join(str(part) for part in error.get("loc", []) if part != "body")
            fields[location or "body"] = "Некорректное значение."
        return _error(422, "validation_error", "Проверьте параметры запроса.", fields)

    @app.exception_handler(StarletteHTTPException)
    async def _http_error(_request: Request, exc: StarletteHTTPException):
        if isinstance(exc.detail, dict) and "code" in exc.detail:
            return JSONResponse({"detail": exc.detail}, status_code=exc.status_code)
        messages = {
            400: "Некорректный запрос.",
            401: "Требуется авторизация.",
            403: "Доступ запрещён.",
            404: "Не найдено.",
            405: "Метод не поддерживается.",
            409: "Конфликт запроса.",
            413: "Слишком большой запрос.",
            422: "Проверьте параметры запроса.",
            500: "Внутренняя ошибка сервера.",
        }
        message = messages.get(exc.status_code, "Ошибка запроса.")
        return _error(exc.status_code, "http_error", message)

    @app.exception_handler(Exception)
    async def _unhandled(_request: Request, exc: Exception):
        LOGGER.exception("unhandled API error: %s", exc)
        return _error(500, "internal_error", "Внутренняя ошибка сервера.")

    return app


app = create_app()
