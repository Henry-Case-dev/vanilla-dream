"""ASGI guard that accounts incoming multipart upload bytes in the disk ledger.

Starlette/FastAPI parse and spool ``UploadFile`` bodies to a temporary file in
``/tmp`` before the route handler runs. Without this middleware that incoming
copy is invisible to the shared disk ledger: a large upload could fill the VPS
or eat the protected reserve before ``receive_upload`` starts its own claim.

For the known upload endpoints the middleware:

* reserves the incoming ``Content-Length`` (or each chunk when the request is
  chunked) through the same :class:`app.media.SpaceReservation` ledger used by
  uploads/backups, so denial is a real 507 before/while the body is read;
* hands the claim back with ``note_written`` for every received chunk, which
  matches the real free-space reduction of the spooled request body and avoids
  counting the same bytes twice (the handler later reserves its own pending
  file copy);
* releases any remainder on success, error, 507 or client disconnect and never
  leaves a stale claim behind.
"""

from __future__ import annotations

import asyncio
import logging
import re

from starlette.responses import JSONResponse

from . import media
from .util import ApiError

LOGGER = logging.getLogger("vdradio.upload_space")

_UPLOAD_PATHS = re.compile(
    r"^/api/admin/(?:tracks/upload|tracks/[^/]+/cover|playlists/[^/]+/cover)$"
)


def _header(scope, name: str) -> str:
    target = name.encode("latin-1").lower()
    for key, value in scope.get("headers") or []:
        if key.lower() == target:
            return value.decode("latin-1")
    return ""


def _is_guarded(scope) -> bool:
    if scope.get("type") != "http":
        return False
    if str(scope.get("method", "")).upper() not in ("POST", "PUT"):
        return False
    path = str(scope.get("path", "") or "")
    if not _UPLOAD_PATHS.match(path):
        return False
    content_type = _header(scope, "content-type").lower()
    return content_type.startswith("multipart/form-data")


class UploadSpaceMiddleware:
    def __init__(self, app) -> None:
        self.app = app

    async def __call__(self, scope, receive, send):
        if not _is_guarded(scope):
            await self.app(scope, receive, send)
            return
        app_obj = scope.get("app")
        settings = getattr(getattr(app_obj, "state", None), "settings", None)
        if settings is None:
            await self.app(scope, receive, send)
            return
        pending_dir = getattr(settings, "pending_dir", None) or (
            settings.music_dir / ".pending"
        )
        try:
            pending_dir.mkdir(parents=True, exist_ok=True)
        except OSError:
            pass
        space = media.reserve_space(
            pending_dir,
            floor_bytes=max(0, int(getattr(settings, "min_free_bytes", 0) or 0)),
            code="not_enough_space",
            message="Недостаточно свободного места на диске для загрузки файла.",
            settings=settings,
        )
        raw_length = _header(scope, "content-length").strip()
        content_length: int | None = None
        if raw_length.isdigit():
            content_length = int(raw_length)
        response_started = False

        async def tracked_send(message):
            nonlocal response_started
            if message.get("type") == "http.response.start":
                response_started = True
            await send(message)

        try:
            if content_length:
                await asyncio.to_thread(space.ensure, content_length)
            budget = content_length or 0

            async def tracked_receive():
                nonlocal budget
                message = await receive()
                if message.get("type") == "http.request":
                    chunk = message.get("body") or b""
                    if chunk:
                        length = len(chunk)
                        if content_length is None:
                            await asyncio.to_thread(
                                space.ensure, space.reserved + length
                            )
                        elif length > budget:
                            extra = length - budget
                            await asyncio.to_thread(
                                space.ensure, space.reserved + extra
                            )
                            budget += extra
                        if content_length is not None:
                            budget = max(0, budget - length)
                        await asyncio.to_thread(space.note_written, length)
                return message

            await self.app(scope, tracked_receive, tracked_send)
        except ApiError as exc:
            if not response_started:
                response = JSONResponse(exc.payload(), status_code=exc.status_code)
                await response(scope, receive, send)
            else:
                raise
        finally:
            try:
                await asyncio.to_thread(space.release)
            except Exception:  # noqa: BLE001 - cleanup must never break response
                LOGGER.warning("upload space claim release failed", exc_info=False)
