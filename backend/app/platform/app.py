"""Platform FastAPI application factory, lifespan and error handling."""

from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from app import __version__
from app.public_origins import OriginPolicy
from app.util import ApiError, Clock

from . import db
from .backups import BackupManager
from .config import PlatformSettings
from .disk import DiskLedger
from .internal import router as internal_router
from .qrng import QRNGService
from .registry import recover_pending_deletions
from .routes_admin import router as admin_router
from .routes_auth import router as auth_router
from .routes_invitations import router as invitations_router
from .routes_platform import router as platform_router
from .routes_public import router as public_router
from .runtime import make_runner
from .security import purge_expired_sessions

LOGGER = logging.getLogger("vdradio.platform")


def _error(status: int, code: str, message: str, fields: dict | None = None) -> JSONResponse:
    detail: dict = {"code": code, "message": message}
    if fields:
        detail["fields"] = fields
    return JSONResponse({"detail": detail}, status_code=status)


def _asgi_error(status: int, code: str, message: str):
    async def handler(scope, receive, send):
        response = _error(status, code, message)
        await response(scope, receive, send)

    return handler


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings: PlatformSettings = app.state.settings
    clock: Clock = app.state.clock
    settings.ensure_directories()
    db.init_db(settings)
    conn = db.open_db(settings)
    try:
        from app.util import to_iso

        stamp = to_iso(clock.now()) or ""
        db.seed_defaults(conn, stamp)
        purge_expired_sessions(conn, clock)
        conn.commit()
    finally:
        conn.close()
    # Migration may store the origin pool in platform_settings; honor it when
    # it is valid for the configured primary origin.
    conn = db.open_db(settings)
    try:
        stored_origins = db.get_setting(conn, "public_origins")
    finally:
        conn.close()
    if stored_origins:
        import json as _json
        from dataclasses import replace as _replace

        raw_origins = stored_origins
        if stored_origins.strip().startswith("["):
            try:
                parsed = _json.loads(stored_origins)
                if isinstance(parsed, list):
                    raw_origins = ",".join(str(item) for item in parsed)
            except ValueError:
                raw_origins = stored_origins
        try:
            updated_settings = _replace(settings, public_origins=raw_origins)
        except ValueError:
            updated_settings = None
        if updated_settings is not None and tuple(updated_settings.public_origins) != tuple(
            settings.public_origins
        ):
            app.state.settings = updated_settings
            app.state.qrng.settings = updated_settings
            app.state.backup_manager.settings = updated_settings
    try:
        app.state.disk_ledger.cleanup_claims(app.state.settings)
    except Exception:  # noqa: BLE001 - startup cleanup must not break the gateway
        LOGGER.warning("disk reservation cleanup failed", exc_info=False)
    app.state.qrng.bootstrap_global_key()
    app.state.backup_manager.cleanup_tmp()
    try:
        await asyncio.to_thread(
            recover_pending_deletions,
            settings,
            clock,
            make_runner(settings, getattr(app.state, "runtime_runner", None)),
        )
    except Exception:  # noqa: BLE001 - startup recovery must not break the gateway
        LOGGER.warning("pending station deletion recovery failed", exc_info=False)
    app.state.backup_manager.start_scheduler()
    app.state.shutdown_event.clear()
    try:
        yield
    finally:
        app.state.shutdown_event.set()
        try:
            await app.state.backup_manager.stop()
        except Exception:  # noqa: BLE001
            pass


def create_platform_app(
    settings: PlatformSettings | None = None,
    *,
    clock: Clock | None = None,
    qrng: QRNGService | None = None,
    station_transport=None,
    icecast_transport=None,
    runtime_runner=None,
    service_inspector=None,
    disk_usage=None,
) -> FastAPI:
    settings = settings or PlatformSettings.from_env()
    clock = clock or Clock()
    app = FastAPI(
        title="Vanilla Dream Radio Platform",
        version=__version__,
        lifespan=lifespan,
    )
    app.state.settings = settings
    app.state.clock = clock
    app.state.login_attempts = {}
    app.state.shutdown_event = asyncio.Event()
    app.state.qrng = qrng or QRNGService(settings, clock)
    app.state.station_transport = (
        station_transport if station_transport is not None else getattr(settings, "station_transport", None)
    )
    app.state.icecast_transport = (
        icecast_transport if icecast_transport is not None else getattr(settings, "icecast_transport", None)
    )
    app.state.runtime_runner = (
        runtime_runner if runtime_runner is not None else getattr(settings, "runtime_runner", None)
    )
    app.state.service_inspector = (
        service_inspector
        if service_inspector is not None
        else getattr(settings, "service_inspector", None)
    )
    app.state.disk_ledger = DiskLedger(
        settings=settings,
        disk_usage=disk_usage,
        settings_getter=lambda: app.state.settings,
    )
    app.state.backup_manager = BackupManager(app)

    app.add_middleware(OriginPolicy, error=_asgi_error)

    app.include_router(auth_router)
    app.include_router(invitations_router)
    app.include_router(platform_router)
    app.include_router(admin_router)
    app.include_router(public_router)
    app.include_router(internal_router)

    @app.exception_handler(ApiError)
    async def _api_error(_request: Request, exc: ApiError):
        return JSONResponse(exc.payload(), status_code=exc.status_code)

    @app.exception_handler(RequestValidationError)
    async def _validation_error(_request: Request, exc: RequestValidationError):
        fields = {}
        for error in exc.errors():
            location = ".".join(
                str(part) for part in error.get("loc", []) if part != "body"
            )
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
            421: "Этот адрес не разрешён.",
            422: "Проверьте параметры запроса.",
            500: "Внутренняя ошибка сервера.",
            507: "Недостаточно места на диске.",
        }
        message = messages.get(exc.status_code, "Ошибка запроса.")
        return _error(exc.status_code, "http_error", message)

    @app.exception_handler(Exception)
    async def _unhandled(_request: Request, exc: Exception):
        LOGGER.exception("unhandled platform API error: %s", type(exc).__name__)
        return _error(500, "internal_error", "Внутренняя ошибка сервера.")

    return app
