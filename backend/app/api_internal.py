"""Internal engine callback endpoints (token protected, localhost only)."""

from __future__ import annotations

import asyncio
import hmac
import sqlite3
import time
from pathlib import Path

from fastapi import APIRouter, Depends, Request

from . import db, queue_engine
from .auth import get_conn
from .util import ApiError, epoch_to_dt

router = APIRouter(prefix="/api/internal", tags=["internal"])

LOCAL_HOSTS = {"127.0.0.1", "::1", "localhost", "testclient"}
UNKNOWN_POSITION_WARNING_INTERVAL = 300.0
UNKNOWN_POSITION_WARNING_LIMIT = 1024


def _require_token(request: Request) -> None:
    expected = request.app.state.settings.internal_token
    provided = request.headers.get("X-Internal-Token") or ""
    if not expected or not provided or not hmac.compare_digest(provided, expected):
        raise ApiError(403, "forbidden", "Неверный внутренний токен.")


def _require_local(request: Request) -> None:
    host = request.client.host if request.client else ""
    headers = getattr(request, "headers", {})
    if headers.get("X-Forwarded-For"):
        raise ApiError(404, "not_found", "Не найдено.")
    if host not in LOCAL_HOSTS:
        raise ApiError(404, "not_found", "Не найдено.")


@router.post("/engine/track-start")
async def engine_track_start(request: Request, conn: sqlite3.Connection = Depends(get_conn)):
    _require_local(request)
    _require_token(request)
    form = await request.form()
    settings = request.app.state.settings
    file_value = form.get("f")
    position_id = ""
    if file_value:
        # Accept either the path alone or a full `<id>\t<path>` engine line.
        link = Path(str(file_value).split("\t")[-1])
        try:
            in_link_dir = link.is_absolute() and link.parent.resolve() == Path(
                settings.queue_link_dir
            ).resolve()
        except OSError:
            in_link_dir = False
        if not in_link_dir:
            raise ApiError(422, "invalid_engine_path", "Недопустимый путь очереди движка.")
        position_id = link.stem
    if not position_id:
        # Defensive legacy support for the form field used before symlinks.
        position_id = str(form.get("vd") or "")
    now = request.app.state.clock.now()
    started_at = epoch_to_dt(form.get("ts"))
    if started_at is None:
        raise ApiError(422, "invalid_timestamp", "Не удалось прочитать время начала трека.")
    warn_state = getattr(request.app.state, "unknown_position_warnings", None)
    if warn_state is None:
        warn_state = {}
        request.app.state.unknown_position_warnings = warn_state
    result = await asyncio.to_thread(
        _handle_with_retry, conn, settings, position_id, started_at, now, warn_state
    )
    request.app.state.scheduler.wake()
    # An unknown position means the callback arrived before the backend can
    # correlate it, or it belongs to a discarded/replaced engine generation.
    # Returning 200 here would let Liquidsoap drop the only real start event.
    # A retryable 5xx keeps the original timestamp intact; the engine retries a
    # bounded number of times and then logs the unresolved event.
    if result.get("status") == "unknown":
        raise ApiError(
            503,
            "unknown_engine_position",
            "Позиция движка ещё не известна. Повторите отправку.",
        )
    return {"status": result.get("status", "ok"), "track_id": result.get("track_id")}


def _position_exists(conn: sqlite3.Connection, position_id: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM queue_positions WHERE id = ?", (position_id,)
    ).fetchone()
    return row is not None


def _remember_position(state: dict | None, position_id: str, now_mono: float) -> None:
    if state is None:
        return
    if len(state) >= UNKNOWN_POSITION_WARNING_LIMIT:
        oldest = min(state, key=state.get)
        state.pop(oldest, None)
    state[position_id] = now_mono


def _warn_unknown_once(
    state: dict | None,
    conn: sqlite3.Connection,
    position_id: str,
    now_mono: float,
) -> None:
    """Log an unknown position once per warning window instead of per retry."""

    if state is not None:
        previous = state.get(position_id)
        if previous is not None and now_mono - previous < UNKNOWN_POSITION_WARNING_INTERVAL:
            return
    db.log_event(
        conn,
        "warning",
        "engine",
        "Движок сообщил о неизвестной позиции",
        {"position_id": position_id},
    )
    conn.commit()
    _remember_position(state, position_id, now_mono)


def _handle_with_retry(
    conn,
    settings,
    position_id,
    started_at,
    now,
    warn_state: dict | None = None,
):
    result = None
    last_error: Exception | None = None
    for delay in (0.0, 0.05, 0.15, 0.4):
        if delay:
            time.sleep(delay)
        try:
            if not (
                _position_exists(conn, position_id)
                or queue_engine.position_recoverable_by_correlation(
                    conn, position_id, now
                )
            ):
                # The queue engine would log this identical warning on every
                # retry. Deduplicate it here before returning the retryable 503.
                _warn_unknown_once(warn_state, conn, position_id, time.monotonic())
                return {"status": "unknown", "track_id": None}
            # Remember the successful/known attempt so a race that deletes the
            # row immediately afterwards cannot produce a second warning burst.
            _remember_position(warn_state, position_id, time.monotonic())
            result = queue_engine.handle_track_start(
                conn, settings, position_id, started_at, now
            )
            break
        except sqlite3.OperationalError as exc:
            if "locked" not in str(exc).lower() and "busy" not in str(exc).lower():
                raise
            try:
                conn.rollback()
            except sqlite3.Error:
                pass
            last_error = exc
    if result is None:
        raise ApiError(
            503,
            "engine_callback_busy",
            "Не удалось сохранить событие движка. Повторите отправку.",
        ) from last_error
    return result

@router.get("/health")
def internal_health(request: Request):
    _require_local(request)
    return {"status": "ok"}


@router.get("/engine/status")
def engine_status(request: Request):
    """Read-only engine reconciliation status (token + localhost only)."""

    _require_local(request)
    _require_token(request)
    engine = getattr(request.app.state, "engine", None)
    status_fn = getattr(engine, "status", None)
    if not callable(status_fn):
        raise ApiError(
            503,
            "engine_status_unavailable",
            "Движок не предоставляет статус очереди.",
        )
    status = status_fn()
    if not status.get("available"):
        raise ApiError(
            503,
            "engine_status_unavailable",
            "Движок не отвечает на запрос статуса.",
        )
    return {
        "ok": bool(status.get("ok")),
        "consistent": status.get("consistent"),
        "instance": status.get("instance"),
        "started": status.get("started"),
        "generation": status.get("generation"),
        "current": {
            "position_id": status.get("current_id"),
            "path": status.get("current_path"),
        },
        "last_started": {
            "path": status.get("last_started"),
            "at": status.get("last_started_at"),
        },
        "prepared": {
            "count": status.get("prepared_count"),
            "position_ids": status.get("prepared_ids") or [],
            "empty": status.get("empty"),
            "engine_length": status.get("engine_length"),
        },
        "primary": {
            "count": status.get("primary_count"),
            "position_ids": status.get("primary_ids") or [],
        },
        "error": status.get("error"),
    }
