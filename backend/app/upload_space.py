"""ASGI guard that accounts incoming multipart upload bytes in the disk ledger.

Starlette/FastAPI parse and spool ``UploadFile`` bodies to a temporary file in
``/tmp`` before the route handler runs. Without this middleware that incoming
copy is invisible to the shared disk ledger: a large upload could fill the VPS
or eat the protected reserve before ``receive_upload`` starts its own claim.

Every mutating multipart route (track upload, track editor cover/update, track
cover and playlist cover) is guarded. The middleware:

* reserves the incoming ``Content-Length`` (or chunks in ahead-of-time blocks
  when the request is chunked) through the same
  :class:`app.media.SpaceReservation` ledger used by uploads/backups, so denial
  is a real 507 before/while the body is read;
* hands the claim back with ``note_written`` in bounded batches only after the
  downstream consumer has actually finished with the previous chunk (the next
  ``receive`` call or handler completion), matching the real free-space
  reduction without issuing a ledger RPC for every 64 KiB chunk (and avoiding
  counting the same bytes twice because the handler later reserves its own
  pending file copy);
* releases any residual claim on success, error, 507 or client disconnect and
  never leaves a stale claim.
"""

from __future__ import annotations

import asyncio
import logging
import re

from starlette.responses import JSONResponse

from . import media
from .util import ApiError

LOGGER = logging.getLogger("vdradio.upload_space")

# Ledger release batches: a few calls per MiB instead of one per chunk.
UPLOAD_SPACE_BATCH_BYTES = 1024 * 1024

_UPLOAD_PATHS = re.compile(
    r"^/api/admin/(?:tracks/upload|tracks/[^/]+|tracks/[^/]+/cover|playlists/[^/]+/cover)$"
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


is_guarded = _is_guarded


class _UploadSpaceDenied(BaseException):
    """Carry a ledger 507 past Starlette body parsers unchanged.

    Raising an ordinary Exception from the ASGI ``receive`` callback is caught
    by the downstream request-body parser and converted into a generic HTTP
    400. A BaseException bypasses those handlers so this middleware can send
    the structured 507 JSON response itself.
    """

    def __init__(self, error: ApiError) -> None:
        super().__init__(str(error))
        self.error = error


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
        batch_bytes = max(1, int(UPLOAD_SPACE_BATCH_BYTES))
        # Cumulative accounting:
        #   accepted: bytes handed to the downstream app in returned messages
        #   settled:  bytes the downstream has proven it finished with (the
        #             next receive call or normal handler completion)
        #   noted:    bytes already returned to the ledger via note_written
        #   reserved: cumulative bytes the ledger claim has covered before notes
        accepted = 0
        settled = 0
        noted = 0
        reserved = 0
        response_started = False
        terminal_pending = False

        async def tracked_send(message):
            nonlocal response_started
            if message.get("type") == "http.response.start":
                response_started = True
            await send(message)

        async def flush_written(force: bool = False) -> None:
            nonlocal noted
            pending = settled - noted
            if pending <= 0 or (not force and pending < batch_bytes):
                return
            # Advance the accounted watermark before awaiting so cancellation
            # during the worker call cannot note the same bytes twice; the
            # finally cleanup still releases any residual claim.
            noted += pending
            await asyncio.to_thread(space.note_written, pending)

        async def reserve_for(next_accepted: int) -> None:
            nonlocal reserved
            if next_accepted <= reserved:
                return
            # Bytes already spooled to disk must stop counting as a claim
            # before an availability check grows the reservation, otherwise
            # the ledger would double-count written bytes and falsely reject.
            if settled > noted:
                await flush_written(force=True)
            if content_length is not None:
                target_coverage = next_accepted
            else:
                blocks = (next_accepted + batch_bytes - 1) // batch_bytes
                target_coverage = blocks * batch_bytes
            try:
                await asyncio.to_thread(space.ensure, target_coverage - noted)
            except ApiError:
                if target_coverage <= next_accepted:
                    raise
                # A block-ahead reservation must never falsely reject a chunk
                # that fits in the current free space: retry exact coverage.
                await asyncio.to_thread(space.ensure, next_accepted - noted)
                target_coverage = next_accepted
            reserved = max(reserved, target_coverage)

        try:
            if content_length is not None and content_length > 0:
                await asyncio.to_thread(space.ensure, content_length)
                reserved = content_length

            async def tracked_receive():
                nonlocal accepted, settled, terminal_pending
                # The downstream is pulling the next piece, so the previous
                # message has been parsed and written to its spool/storage.
                # Only now may its bytes stop being covered by the claim.
                if accepted > settled:
                    settled = accepted
                    await flush_written(force=terminal_pending)
                if terminal_pending:
                    # The final body chunk was handed over with more_body=True
                    # so this extra receive observes its consumption. Return the
                    # terminal empty ASGI message now that its claim is settled.
                    terminal_pending = False
                    return {"type": "http.request", "body": b"", "more_body": False}
                message = await receive()
                if message.get("type") != "http.request":
                    return message
                chunk = message.get("body") or b""
                final = not message.get("more_body", False)
                try:
                    if chunk:
                        length = len(chunk)
                        await reserve_for(accepted + length)
                        accepted += length
                except ApiError as exc:
                    raise _UploadSpaceDenied(exc) from None
                if final:
                    # Never release accounting before the consumer has finished
                    # with this chunk. For a non-empty final chunk, hand it over
                    # with more_body=True and report end-of-body on the next
                    # receive after the parser/spool write has completed.
                    if chunk:
                        terminal_pending = True
                        return {**message, "body": chunk, "more_body": True}
                    await flush_written(force=True)
                return message

            await self.app(scope, tracked_receive, tracked_send)
            # A normal handler return means the final returned message has been
            # consumed. An error/cancel path releases the whole residual claim
            # in finally instead; in both cases no bytes are counted twice.
            if accepted > settled:
                settled = accepted
                await flush_written(force=True)
        except _UploadSpaceDenied as denied:
            if not response_started:
                response = JSONResponse(
                    denied.error.payload(), status_code=denied.error.status_code
                )
                await response(scope, receive, send)
            else:
                raise
        except ApiError as exc:
            if not response_started:
                response = JSONResponse(exc.payload(), status_code=exc.status_code)
                await response(scope, receive, send)
            else:
                raise
        finally:
            # Any unconfirmed bytes (error, cancellation, client abort) are
            # released with the whole residual claim. ``release`` is the
            # authoritative cleanup for both local and platform ledgers.
            try:
                await asyncio.to_thread(space.release)
            except Exception:  # noqa: BLE001 - cleanup must never mask original error
                LOGGER.warning("upload space claim release failed", exc_info=False)
