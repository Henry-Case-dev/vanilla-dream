"""Queue engine: source resolution, shuffle/repeat cycles, rotation, engine sync.

Liquidsoap only plays annotated request paths; the backend is the single source of
truth for what should play next.  Positions are persisted in ``queue_positions``
with stable UUIDs that travel to Liquidsoap and come back through the
``track-start`` callback.
"""

from __future__ import annotations

import functools
import json
import logging
import random
import sqlite3
import threading
import uuid
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from . import db, media, playback_operations, randomness, scheduler
from .config import SYSTEM_PLAYLIST_ID, SYSTEM_PLAYLIST_NAME, Settings
from .models import (
    playlist_available_ids,
    playlist_available_rows,
    source_payload,
    track_payload,
)
from .util import ApiError, parse_iso, remove_queue_link, to_iso, utcnow

LOGGER = logging.getLogger("vdradio.queue")

ENGINE_PREFETCH = 2
ROTATION_ID = "default"
LIVE_STATES = ("pending", "prepared")
STATE_MODES = ("playlist", "auto")

# Persisted facts about the last fully confirmed prepared window and the small
# correlation window for callbacks. They are settings (not schema columns) so a
# backend-only restart can reuse a confirmed window without a second set_queue.
ENGINE_APPLIED_KEY = "_engine_applied"
ENGINE_CORRELATION_KEY = "_engine_prepared"
ENGINE_CORRELATION_LIMIT = 16
# Live records (a start callback can still arrive) are kept regardless of the
# fixed limit; this is only a guard against pathological growth. The real bound
# is the queue plus the engine window.
ENGINE_CORRELATION_LIVE_LIMIT = 128
ENGINE_CORRELATION_TTL_SECONDS = 6 * 3600.0

# One backend process owns programming; this lock keeps the scheduler thread and
# request threads from generating or syncing the same queue concurrently.
QUEUE_LOCK = threading.RLock()
# Serialises engine sync attempts so two snapshots cannot fight over the queue
# file/socket. It is deliberately separate from QUEUE_LOCK: the socket call runs
# outside QUEUE_LOCK, so callbacks, skips and queue edits are never blocked by a
# slow engine.
SYNC_LOCK = threading.RLock()


def _locked(func):
    @functools.wraps(func)
    def wrapper(*args, **kwargs):
        with QUEUE_LOCK:
            return func(*args, **kwargs)

    return wrapper


# ---------------------------------------------------------------------------
# Sources
# ---------------------------------------------------------------------------


@dataclass
class Source:
    kind: str
    key: str
    playlist_id: str | None = None
    rotation_id: str | None = None
    rotation_item_id: str | None = None
    rule_id: str | None = None
    override_id: str | None = None
    name: str = ""
    repeat_mode: str = "none"
    shuffle: bool = False
    by_count: bool = False
    allow_empty: bool = False
    fallback_allowed: bool = False
    is_system: bool = False

    @property
    def ref_prefix(self) -> str:
        return self.key

    def ref(self, cycle: int) -> str:
        return f"{self.key}:cycle:{cycle}"


@dataclass
class Choice:
    track_id: str | None
    cycle: int = 0
    reason: str = "ok"  # ok | exhausted | advanced


def key_of(ref: str | None) -> str:
    if not ref:
        return ""
    marker = ":cycle:"
    if marker in ref:
        return ref.rsplit(marker, 1)[0]
    return ref


def parse_item_id(ref: str | None) -> str | None:
    if not ref:
        return None
    parts = ref.split(":")
    if "item" in parts:
        index = parts.index("item")
        if index + 1 < len(parts):
            return parts[index + 1]
    return None


def parse_override_id(ref: str | None) -> str | None:
    if not ref:
        return None
    parts = ref.split(":")
    if parts and parts[0] == "override" and len(parts) > 1:
        return parts[1]
    return None


# ---------------------------------------------------------------------------
# Playback mode / state revision
# ---------------------------------------------------------------------------


def state_revision(conn: sqlite3.Connection) -> int:
    try:
        return int(db.get_setting(conn, "state_revision", "0") or 0)
    except (TypeError, ValueError):
        return 0


def bump_state_revision(conn: sqlite3.Connection) -> int:
    revision = state_revision(conn) + 1
    db.set_setting(conn, "state_revision", str(revision))
    return revision


def queue_revision(conn: sqlite3.Connection) -> int:
    try:
        return int(db.get_setting(conn, "queue_revision", "0") or 0)
    except (TypeError, ValueError):
        return 0


def bump_queue_revision(conn: sqlite3.Connection) -> int:
    revision = queue_revision(conn) + 1
    db.set_setting(conn, "queue_revision", str(revision))
    return revision


def history_revision(conn: sqlite3.Connection) -> int:
    try:
        return int(db.get_setting(conn, "history_revision", "0") or 0)
    except (TypeError, ValueError):
        return 0


def bump_history_revision(conn: sqlite3.Connection) -> int:
    revision = history_revision(conn) + 1
    db.set_setting(conn, "history_revision", str(revision))
    return revision


def playback_mode(conn: sqlite3.Connection) -> str:
    mode = db.get_setting(conn, "playback_mode", "playlist") or "playlist"
    return mode if mode in STATE_MODES else "playlist"


def selected_playlist_id(conn: sqlite3.Connection) -> str:
    value = db.get_setting(conn, "selected_playlist_id", SYSTEM_PLAYLIST_ID)
    return value or SYSTEM_PLAYLIST_ID


def effective_selected_playlist(conn: sqlite3.Connection) -> tuple[str, bool]:
    """Return (playlist id, fallback_used). A deleted selection falls back."""

    selected = selected_playlist_id(conn)
    if selected == SYSTEM_PLAYLIST_ID or get_playlist(conn, selected) is not None:
        return selected, False
    return SYSTEM_PLAYLIST_ID, True


def pending_source(conn: sqlite3.Connection) -> dict | None:
    value = db.get_json_setting(conn, "pending_source", None)
    return value if isinstance(value, dict) and value.get("playlist_id") else None


def pending_head_position_id(conn: sqlite3.Connection) -> str | None:
    pending = pending_source(conn)
    if pending is None:
        return None
    head_id = str(pending.get("head_position_id") or "")
    return head_id or None


def pending_head_state(conn: sqlite3.Connection) -> str | None:
    head_id = pending_head_position_id(conn)
    if not head_id:
        return None
    row = conn.execute(
        "SELECT state FROM queue_positions WHERE id = ?", (head_id,)
    ).fetchone()
    return str(row["state"]) if row is not None else None


def set_pending_source(
    conn: sqlite3.Connection,
    playlist_id: str,
    mode: str,
    now: datetime,
    head_position_id: str | None = None,
    operation_id: str | None = None,
) -> int:
    payload = {
        "playlist_id": playlist_id,
        "mode": mode if mode in STATE_MODES else "playlist",
        "requested_at": to_iso(now),
    }
    if head_position_id:
        payload["head_position_id"] = head_position_id
    if operation_id:
        payload["operation_id"] = operation_id
    db.set_json_setting(conn, "pending_source", payload)
    return bump_state_revision(conn)


def clear_pending_source(conn: sqlite3.Connection) -> bool:
    had_pending = bool(db.get_setting(conn, "pending_source"))
    if not had_pending:
        return False
    db.set_setting(conn, "pending_source", "")
    bump_state_revision(conn)
    return True


def _pending_target_cycle_setting() -> str:
    return "_pending_target_cycle"


def _save_pending_target_cycle(conn: sqlite3.Connection, source: Source) -> None:
    db.set_json_setting(
        conn,
        _pending_target_cycle_setting(),
        {
            "key": source.key,
            "playlist_id": source.playlist_id,
            "state": db.get_json_setting(conn, _cycle_setting_key(source.key), None),
        },
    )


def _restore_pending_target_cycle(conn: sqlite3.Connection) -> None:
    """Restore B's pre-switch pass while keeping membership changes made since.

    The armed head was drawn from B before the switch was cancelled. Restoring
    the raw snapshot would silently drop tracks added to B while pending (their
    signature is already reconciled, so a later selection would not re-add
    them). Merge the snapshot with the current B membership instead: keep the
    old pass state, append genuinely new unplayed IDs and drop removed ones.
    """

    data = db.get_json_setting(conn, _pending_target_cycle_setting(), None)
    if not isinstance(data, dict) or not data.get("key"):
        db.delete_setting(conn, _pending_target_cycle_setting())
        return
    key = str(data["key"])
    state = data.get("state")
    playlist_id = data.get("playlist_id")
    if playlist_id is None and key.startswith("playlist:"):
        playlist_id = key.split(":", 1)[1]
    current = db.get_json_setting(conn, _cycle_setting_key(key), None)
    if state is None:
        db.delete_setting(conn, _cycle_setting_key(key))
    elif not isinstance(state, dict):
        db.set_json_setting(conn, _cycle_setting_key(key), state)
    else:
        merged = dict(state)
        order = [str(item) for item in merged.get("order") or []]
        current_order = (
            [str(item) for item in current.get("order") or []]
            if isinstance(current, dict)
            else []
        )
        started_now = (
            {str(item) for item in current.get("started_ids") or []}
            if isinstance(current, dict)
            else set()
        )
        valid = (
            set(playlist_track_ids(conn, str(playlist_id)))
            if playlist_id
            else None
        )
        added = [
            track_id
            for track_id in current_order
            if track_id not in order and track_id not in started_now
        ]
        if valid is not None:
            added = [track_id for track_id in added if track_id in valid]
        removed = (
            {track_id for track_id in order if track_id not in valid}
            if valid is not None
            else set()
        )
        if removed:
            order = [track_id for track_id in order if track_id not in removed]
            merged["remaining"] = [
                track_id
                for track_id in merged.get("remaining") or []
                if track_id not in removed
            ]
            merged["started_ids"] = [
                track_id
                for track_id in merged.get("started_ids") or []
                if track_id not in removed
            ]
        for track_id in added:
            if track_id not in order:
                order.append(track_id)
            remaining = [str(item) for item in merged.get("remaining") or []]
            if track_id not in remaining:
                remaining.append(track_id)
            merged["remaining"] = remaining
            if merged.get("repeat_one"):
                saved = [str(item) for item in merged.get("repeat_saved_remaining") or []]
                if track_id not in saved:
                    saved.append(track_id)
                merged["repeat_saved_remaining"] = saved
            for plan in _plan_list(merged):
                plan_order = [str(item) for item in plan.get("order") or []]
                if track_id not in plan_order:
                    plan_order.append(track_id)
                plan["order"] = plan_order
                plan_remaining = [str(item) for item in plan.get("remaining") or []]
                if track_id not in plan_remaining:
                    plan_remaining.append(track_id)
                plan["remaining"] = plan_remaining
        if added:
            _set_plan_list(merged, _plan_list(merged))
        if added or removed:
            merged["order"] = order
        db.set_json_setting(conn, _cycle_setting_key(key), merged)
    db.delete_setting(conn, _pending_target_cycle_setting())


def _ref_cycle(ref: str | None) -> int:
    """Cycle number encoded in a source ref (0 when absent/malformed)."""

    if not ref:
        return 0
    marker = ":cycle:"
    if marker not in ref:
        return 0
    try:
        return int(ref.rsplit(marker, 1)[1])
    except (TypeError, ValueError):
        return 0


def _plan_list(state: dict) -> list[dict]:
    """Ordered planned internal passes (next one first).

    Quantitative rotation may queue several internal passes within one quota
    block. A single ``plan`` slot would overwrite the next pass while it is
    still queued; the list keeps every planned pass complete and distinct.
    Legacy state with one ``plan`` dict is read transparently.
    """

    plans = state.get("plans")
    if isinstance(plans, list):
        return [plan for plan in plans if isinstance(plan, dict)]
    plan = state.get("plan")
    return [plan] if isinstance(plan, dict) else []


def _set_plan_list(state: dict, plans: list[dict]) -> None:
    state.pop("plan", None)
    if plans:
        state["plans"] = plans
    else:
        state.pop("plans", None)


def _first_plan(state: dict) -> dict | None:
    plans = _plan_list(state)
    return plans[0] if plans else None


def _restore_positions_to_cycles(
    conn: sqlite3.Connection, rows: list[sqlite3.Row]
) -> None:
    """Return not-yet-started automatic positions to their pass remainder.

    A position was popped from the pass ``remaining`` when it was queued. If it
    is removed before it actually starts (source change, queue trim), it must go
    back to the same pass - the current actual pass or the planned next one - so
    that the pass keeps every unplayed composition exactly once.
    """

    grouped: dict[str, dict[int, list[str]]] = {}
    for row in rows:
        if row["manual"]:
            continue
        key = key_of(row["source_ref"])
        if not key:
            continue
        cycle = _ref_cycle(row["source_ref"])
        grouped.setdefault(key, {}).setdefault(cycle, []).append(str(row["track_id"]))
    for key, by_cycle in grouped.items():
        state = db.get_json_setting(conn, _cycle_setting_key(key), None)
        if not isinstance(state, dict):
            continue
        plans = _plan_list(state)
        changed = False
        for cycle, track_ids in by_cycle.items():
            target_plan = next(
                (
                    plan
                    for plan in plans
                    if cycle == int(plan.get("cycle") or 0)
                ),
                None,
            )
            if target_plan is not None:
                values = [str(item) for item in target_plan.get("remaining") or []]
                restored = [item for item in track_ids if item not in values]
                if restored:
                    target_plan["remaining"] = restored + values
                    changed = True
            elif cycle == int(state.get("cycle") or 0):
                values = [str(item) for item in state.get("remaining") or []]
                restored = [item for item in track_ids if item not in values]
                if restored:
                    state["remaining"] = restored + values
                    changed = True
            elif state.get("repeat_one"):
                # Repeat One keeps the ordinary pass aside; an unplayed
                # automatic position belongs to that saved remainder.
                values = [str(item) for item in state.get("repeat_saved_remaining") or []]
                restored = [item for item in track_ids if item not in values]
                if restored:
                    state["repeat_saved_remaining"] = restored + values
                    changed = True
        if changed:
            db.set_json_setting(conn, _cycle_setting_key(key), state)


def _unpop_future_automatic(
    conn: sqlite3.Connection, *, restore: bool = True
) -> None:
    """Return scheduled-but-unplayed automatic tracks to their cycle tails.

    The old source's cycle had already consumed these tracks when the queue was
    filled. Keeping them unplayed preserves the pass if the pending switch is
    cancelled or the same playlist is selected again later. Planned next-pass
    positions go back to that plan, never into the actual pass remainder.
    """

    rows = [row for row in future_positions(conn) if not row["manual"]]
    if not rows:
        return
    if restore:
        _restore_positions_to_cycles(conn, rows)
    for row in rows:
        conn.execute("DELETE FROM queue_positions WHERE id = ?", (row["id"],))
    bump_queue_revision(conn)
    _renumber(conn)


def _program_source_for_playlist(
    conn: sqlite3.Connection, playlist_id: str
) -> Source | None:
    key = (
        SYSTEM_PLAYLIST_ID
        if playlist_id == SYSTEM_PLAYLIST_ID
        else f"playlist:{playlist_id}"
    )
    return _playlist_source(
        conn,
        playlist_id,
        "playlist",
        key,
        allow_empty=True,
        fallback_allowed=False,
    )


def prepare_pending_source(
    conn: sqlite3.Connection,
    settings: Settings,
    playlist_id: str,
    now: datetime,
    *,
    should_reset: bool,
    operation_id: str | None = None,
) -> str:
    """Put the first track of the requested source at the head of the queue."""

    source = _program_source_for_playlist(conn, playlist_id)
    if source is None:
        raise ApiError(404, "playlist_not_found", "Плейлист не найден.")
    _save_pending_target_cycle(conn, source)
    if should_reset:
        reset_source_cycle(conn, playlist_id)
    _unpop_future_automatic(
        conn,
        restore=not (
            should_reset
            and playback_mode(conn) == "playlist"
            and selected_playlist_id(conn) == playlist_id
        ),
    )
    choice = next_track(conn, source, now, set(), settings)
    if not choice.track_id:
        if should_reset:
            raise ApiError(
                409,
                "playlist_exhausted",
                "В плейлисте нет доступных треков для переключения.",
            )
        reset_source_cycle(conn, playlist_id)
        choice = next_track(conn, source, now, set(), settings)
    if not choice.track_id:
        raise ApiError(
            409,
            "playlist_exhausted",
            "В плейлисте нет доступных треков для переключения.",
        )
    head_id = _insert_position(
        conn,
        choice.track_id,
        source.kind,
        source.ref(choice.cycle),
        manual=False,
        now=now,
        at_head=True,
    )
    _place_first_automatic_before_manual(conn)
    set_pending_source(
        conn,
        playlist_id,
        "playlist",
        now,
        head_position_id=head_id,
        operation_id=operation_id,
    )
    conn.commit()
    return head_id


def cancel_pending_source(conn: sqlite3.Connection) -> bool:
    """Cancel a prepared transition and restore the current source's queue."""

    if pending_source(conn) is None:
        return False
    if conn.execute(
        "DELETE FROM queue_positions WHERE state IN ('pending', 'prepared') "
        "AND manual = 0"
    ).rowcount:
        bump_queue_revision(conn)
    _renumber(conn)
    _restore_pending_target_cycle(conn)
    clear_pending_source(conn)
    conn.commit()
    return True


def commit_pending_source_state(
    conn: sqlite3.Connection,
    settings: Settings,
    now: datetime,
    *,
    fill: bool = False,
) -> bool:
    """Commit the prepared source without rebuilding the prepared queue."""

    pending = pending_source(conn)
    if pending is None:
        return False
    playlist_id = str(pending.get("playlist_id") or SYSTEM_PLAYLIST_ID)
    mode = str(pending.get("mode") or "playlist")
    if mode not in STATE_MODES:
        mode = "playlist"
    head_id = pending.get("head_position_id")
    db.set_setting(conn, "playback_mode", mode)
    db.set_setting(conn, "selected_playlist_id", playlist_id)
    db.set_setting(conn, "pending_source", "")
    db.delete_setting(conn, _pending_target_cycle_setting())
    conn.execute("UPDATE overrides SET active = 0 WHERE active = 1")
    bump_state_revision(conn)
    db.log_event(
        conn,
        "info",
        "station",
        "Источник переключён после текущего трека",
        {"playlist_id": playlist_id, "mode": mode, "head_position_id": head_id},
        at=to_iso(now),
    )
    conn.commit()
    if fill:
        ensure_queue(conn, settings, now)
        conn.commit()
    return True


def active_override(conn: sqlite3.Connection) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT * FROM overrides WHERE active = 1 "
        "ORDER BY created_at DESC, id DESC LIMIT 1"
    ).fetchone()


def override_payload(conn: sqlite3.Connection) -> dict | None:
    row = active_override(conn)
    if row is None:
        return None
    playlist = (
        conn.execute(
            "SELECT name FROM playlists WHERE id = ?", (row["playlist_id"],)
        ).fetchone()
        if row["playlist_id"]
        else None
    )
    return {
        "id": row["id"],
        "kind": row["kind"],
        "playlist_id": row["playlist_id"],
        "playlist_name": playlist["name"] if playlist else None,
        "scope": row["scope"],
        "expires_at": row["expires_at"],
        "active": bool(row["active"]),
        "created_at": row["created_at"],
        "note": row["note"],
    }


def _cycle_is_exhausted(conn: sqlite3.Connection, key: str) -> bool:
    """True only when the actual pass has nothing left to play.

    A planned-but-not-started next pass means the pass is not exhausted: its
    tracks are still waiting their real start and new additions must join the
    current pass before it. Merely planning the next cycle never closes the
    current one.
    """

    state = db.get_json_setting(conn, _cycle_setting_key(key), None)
    if not isinstance(state, dict) or not state.get("cycle"):
        return False
    if [item for item in state.get("remaining") or [] if item]:
        return False
    for plan in _plan_list(state):
        if [item for item in plan.get("remaining") or [] if item]:
            return False
        if _cycle_positions(
            conn,
            key,
            int(plan.get("cycle") or 0),
            ("pending", "prepared", "current"),
        ):
            return False
    if _cycle_positions(
        conn, key, int(state.get("cycle") or 0), ("pending", "prepared")
    ):
        return False
    return not any(
        key_of(row["source_ref"]) == key and not row["manual"]
        for row in future_positions(conn)
    )


def reset_source_cycle(conn: sqlite3.Connection, playlist_id: str) -> None:
    key = SYSTEM_PLAYLIST_ID if playlist_id == SYSTEM_PLAYLIST_ID else f"playlist:{playlist_id}"
    db.delete_setting(conn, _cycle_setting_key(key))
    clear_source_exclusions(conn, key)


def _place_first_automatic_before_manual(conn: sqlite3.Connection) -> None:
    future = future_positions(conn)
    automatic = [row for row in future if not row["manual"]]
    if not automatic:
        return
    first = automatic[0]
    manual_before = [
        row for row in future if row["manual"] and int(row["seq"]) < int(first["seq"])
    ]
    if not manual_before:
        return
    head = min(int(row["seq"]) for row in future) - 1
    conn.execute("UPDATE queue_positions SET seq = ? WHERE id = ?", (head, first["id"]))
    _renumber(conn)


def rebuild_source_queue(
    conn: sqlite3.Connection,
    settings: Settings,
    now: datetime,
    *,
    reset_playlist_cycle: str | None = None,
) -> list[str]:
    """Drop automatic future positions and build the newly resolved source.

    Not-started positions are returned to their own pass first: an explicit
    source change must not erase the previous pass, its exclusions or a planned
    next pass. The old source can resume exactly where it stopped if selected
    again.
    """

    dropped = [
        row for row in future_positions(conn) if not row["manual"]
    ]
    _restore_positions_to_cycles(conn, dropped)
    dropped_positions = conn.execute(
        "DELETE FROM queue_positions WHERE state IN ('pending', 'prepared') AND manual = 0"
    ).rowcount
    if dropped_positions:
        bump_queue_revision(conn)
    if reset_playlist_cycle:
        reset_source_cycle(conn, reset_playlist_cycle)
    _renumber(conn)
    conn.commit()
    created = ensure_queue(conn, settings, now)
    _place_first_automatic_before_manual(conn)
    conn.commit()
    return created


def apply_pending_source(conn: sqlite3.Connection, settings: Settings, now: datetime) -> bool:
    """Compatibility wrapper: commit the prepared source and fill the queue."""

    return commit_pending_source_state(conn, settings, now, fill=True)


def apply_pending_if_due(conn: sqlite3.Connection, settings: Settings, now: datetime) -> bool:
    """Commit a prepared switch only if its head already started.

    The prepared queue is never rebuilt here: the head position and the manual
    positions are already the new source. The track-start callback normally
    commits first; this is the durable fallback for a missed callback.
    """

    pending = pending_source(conn)
    if pending is None:
        return False
    head_id = str(pending.get("head_position_id") or "")
    if not head_id:
        return False
    playback = conn.execute(
        "SELECT position_id FROM playback_state WHERE singleton = 1"
    ).fetchone()
    head_state = pending_head_state(conn)
    started = bool(
        (playback is not None and playback["position_id"] == head_id)
        or head_state == "current"
    )
    if started:
        return commit_pending_source_state(conn, settings, now, fill=False)
    if head_state not in ("pending", "prepared"):
        # The prepared head was deleted or invalidated. Do not wait for a
        # callback that can no longer arrive; re-arm the same target if it still
        # has music, otherwise cancel and let the tick rebuild.
        if not _rearm_pending_head(conn, settings, now):
            cancel_pending_source(conn)
        return True
    return False


def select_playlist(
    conn: sqlite3.Connection,
    settings: Settings,
    playlist_id: str,
    mode: str,
    restart: bool,
    now: datetime,
    *,
    operation_id: str | None = None,
) -> dict:
    """Prepare a permanent playlist selection; the caller starts/syncs/skips."""

    if mode not in ("now", "next"):
        raise ApiError(422, "invalid_mode", "Режим запуска должен быть now или next.")
    playlist = get_playlist(conn, playlist_id)
    if playlist is None:
        raise ApiError(404, "playlist_not_found", "Плейлист не найден.")
    if not playlist_track_ids(conn, playlist_id):
        raise ApiError(422, "playlist_empty", "Плейлист пуст: добавьте треки перед запуском.")

    current = conn.execute(
        "SELECT * FROM playback_state WHERE singleton = 1"
    ).fetchone()
    has_current = bool(current is not None and current["track_id"])
    desired_playing = db.get_setting(conn, "desired_state", "stopped") == "playing"
    diagnostic = source_diagnostic(conn, now)
    source = diagnostic.get("source")
    target_is_current = bool(
        playback_mode(conn) == "playlist"
        and selected_playlist_id(conn) == playlist_id
        and source is not None
        and source.playlist_id == playlist_id
        and diagnostic.get("reason") is None
    )
    effective_active = bool(desired_playing and target_is_current)
    pending = pending_source(conn)
    if pending is not None:
        # Any explicit selection supersedes the prepared transition. This also
        # restores the current source's unplayed queue when the owner cancels.
        cancel_pending_source(conn)
        if target_is_current and not restart:
            return {
                "status": "applied",
                "pending": False,
                "skip": False,
                "need_start": False,
            }
    elif effective_active and not restart:
        return {
            "status": "already_active",
            "pending": False,
            "skip": False,
            "need_start": False,
        }

    cycle_key = SYSTEM_PLAYLIST_ID if playlist_id == SYSTEM_PLAYLIST_ID else f"playlist:{playlist_id}"
    exhausted = _cycle_is_exhausted(conn, cycle_key)
    should_reset = bool(restart or exhausted)

    if mode == "next" and has_current:
        prepare_pending_source(
            conn,
            settings,
            playlist_id,
            now,
            should_reset=should_reset,
            operation_id=operation_id,
        )
        return {
            "status": "switching",
            "pending": True,
            "skip": False,
            "need_start": False,
        }

    db.set_setting(conn, "playback_mode", "playlist")
    db.set_setting(conn, "selected_playlist_id", playlist_id)
    db.set_setting(conn, "pending_source", "")
    conn.execute("UPDATE overrides SET active = 0 WHERE active = 1")
    bump_state_revision(conn)
    if should_reset:
        reset_source_cycle(conn, playlist_id)
    rebuild_source_queue(conn, settings, now)
    conn.commit()
    return {
        "status": "switching" if has_current else "applied",
        "pending": False,
        "skip": has_current,
        "need_start": False,
    }


def set_playback_mode(
    conn: sqlite3.Connection,
    mode: str,
    playlist_id: str | None = None,
) -> None:
    if mode not in STATE_MODES:
        raise ApiError(422, "invalid_mode", "Режим должен быть playlist или auto.")
    if mode == "playlist":
        selected = playlist_id or selected_playlist_id(conn) or SYSTEM_PLAYLIST_ID
        if selected != SYSTEM_PLAYLIST_ID and get_playlist(conn, selected) is None:
            if playlist_id:
                raise ApiError(404, "playlist_not_found", "Плейлист не найден.")
            selected = SYSTEM_PLAYLIST_ID
        db.set_setting(conn, "selected_playlist_id", selected)
    db.set_setting(conn, "playback_mode", mode)
    bump_state_revision(conn)


def _effective_source_payload(
    conn: sqlite3.Connection, now: datetime
) -> tuple[dict | None, str | None, str | None]:
    diagnostic = source_diagnostic(conn, now)
    source = diagnostic.get("source")
    if source is None:
        return None, diagnostic.get("reason"), None
    governed_by = (
        "rotation" if source.rotation_id or source.rotation_item_id else "playlist"
    )
    return (
        {
            "kind": source.kind,
            "playlist_id": source.playlist_id,
            "name": source.name,
            "reason": diagnostic.get("reason"),
        },
        None,
        governed_by,
    )


def station_state(
    conn: sqlite3.Connection,
    settings: Settings,
    now: datetime,
    *,
    status: dict | None = None,
    engine_instance: str = "",
    public: bool = False,
) -> dict:
    mode = playback_mode(conn)
    selected = selected_playlist_id(conn)
    effective, diagnostic_reason, repeat_governed = _effective_source_payload(conn, now)
    fallback_selected, fallback_used = effective_selected_playlist(conn)
    notice = None
    if mode == "playlist" and fallback_used:
        notice = "Выбранный плейлист не найден, включена «Вся медиатека»."
    if fallback_used:
        selected = fallback_selected
    payload = {
        "mode": mode,
        "selected_playlist_id": selected,
        "program_playlist_id": effective.get("playlist_id") if effective else None,
        "repeat_governed_by": repeat_governed,
        "effective_source": effective,
        "pending_source": pending_source(conn),
        "override": None if public else override_payload(conn),
        "desired": (status or {}).get("desired", "stopped"),
        "status": (status or {}).get("state"),
        "reason": (status or {}).get("reason"),
        "engine_instance": engine_instance,
        "state_revision": state_revision(conn),
        "notice": notice if not public else None,
        "diagnostic_reason": diagnostic_reason,
    }
    if not public:
        view = playback_operations.operation_view(conn)
        payload.update(view)
        sync = (status or {}).get("sync")
        if isinstance(sync, dict):
            payload["sync"] = sync
        else:
            payload["sync"] = playback_operations.sync_snapshot(
                conn, now, phase=view.get("phase")
            )
    return payload


# ---------------------------------------------------------------------------
# Basic data helpers
# ---------------------------------------------------------------------------


def playlist_track_ids(conn: sqlite3.Connection, playlist_id: str) -> list[str]:
    return playlist_available_ids(conn, playlist_id)


def library_track_ids(conn: sqlite3.Connection) -> list[str]:
    return playlist_available_ids(conn, SYSTEM_PLAYLIST_ID)


def get_playlist(conn: sqlite3.Connection, playlist_id: str | None) -> sqlite3.Row | None:
    if not playlist_id:
        return None
    return conn.execute("SELECT * FROM playlists WHERE id = ?", (playlist_id,)).fetchone()


def system_playlist_row(conn: sqlite3.Connection) -> sqlite3.Row | None:
    row = get_playlist(conn, SYSTEM_PLAYLIST_ID)
    if row is not None:
        return row
    return None


def get_rotation(conn: sqlite3.Connection) -> sqlite3.Row:
    row = conn.execute(
        "SELECT * FROM rotations ORDER BY CASE WHEN id = ? THEN 0 ELSE 1 END, updated_at ASC LIMIT 1",
        (ROTATION_ID,),
    ).fetchone()
    if row is None:
        conn.execute(
            "INSERT INTO rotations(id, name, mode, updated_at) VALUES(?, ?, 'sequential', ?)",
            (ROTATION_ID, "Основная ротация", to_iso(None)),
        )
        row = conn.execute("SELECT * FROM rotations WHERE id = ?", (ROTATION_ID,)).fetchone()
    return row


def _rotation_items(conn: sqlite3.Connection, rotation_id: str) -> list[sqlite3.Row]:
    rows = conn.execute(
        "SELECT ri.*, p.name AS playlist_name FROM rotation_items ri "
        "LEFT JOIN playlists p ON p.id = ri.playlist_id "
        "WHERE ri.rotation_id = ? AND ri.enabled = 1 ORDER BY ri.position ASC, ri.id ASC",
        (rotation_id,),
    ).fetchall()
    usable = []
    for row in rows:
        ids = playlist_track_ids(conn, str(row["playlist_id"])) if row["playlist_id"] else []
        if ids:
            usable.append(row)
        else:
            _warn_once(
                conn,
                f"rotation:{row['id']}",
                "Пустой плейлист в ротации пропущен",
                {"playlist_id": row["playlist_id"]},
            )
    return usable


def _warn_once(conn: sqlite3.Connection, key: str, message: str, detail: dict | None = None) -> None:
    setting_key = f"_warn:{key}"
    if db.get_setting(conn, setting_key):
        return
    db.set_setting(conn, setting_key, "1")
    db.log_event(conn, "warning", "queue", message, detail)

def _played(conn: sqlite3.Connection, item_id: str) -> int:
    row = conn.execute(
        "SELECT played FROM rotation_state WHERE id = ?", (f"played:{item_id}",)
    ).fetchone()
    try:
        return int(row["played"]) if row else 0
    except (TypeError, ValueError):
        return 0


def _set_played(conn: sqlite3.Connection, item_id: str, value: int) -> None:
    conn.execute(
        "INSERT INTO rotation_state(id, item_id, played, updated_at) VALUES(?, ?, ?, ?) "
        "ON CONFLICT(id) DO UPDATE SET played = excluded.played, updated_at = excluded.updated_at",
        (f"played:{item_id}", item_id, int(value), to_iso(None)),
    )


def _cursor_item(conn: sqlite3.Connection, rotation_id: str) -> str | None:
    row = conn.execute(
        "SELECT item_id FROM rotation_state WHERE id = ?", (f"cursor:{rotation_id}",)
    ).fetchone()
    return str(row["item_id"]) if row and row["item_id"] else None


def _set_cursor(conn: sqlite3.Connection, rotation_id: str, item_id: str) -> None:
    conn.execute(
        "INSERT INTO rotation_state(id, item_id, played, updated_at) VALUES(?, ?, 0, ?) "
        "ON CONFLICT(id) DO UPDATE SET item_id = excluded.item_id, updated_at = excluded.updated_at",
        (f"cursor:{rotation_id}", item_id, to_iso(None)),
    )


def _advance_rotation(
    conn: sqlite3.Connection, rotation: sqlite3.Row, current_item_id: str | None
) -> sqlite3.Row | None:
    items = _rotation_items(conn, str(rotation["id"]))
    if not items:
        return None
    mode = rotation["mode"] or "sequential"
    ids = [str(item["id"]) for item in items]
    if mode == "random":
        choices = [item for item in items if str(item["id"]) != current_item_id] or items
        chosen = random.SystemRandom().choice(choices)
    else:
        if current_item_id in ids:
            index = ids.index(current_item_id)
            chosen = items[(index + 1) % len(items)]
        else:
            chosen = items[0]
    _set_cursor(conn, str(rotation["id"]), str(chosen["id"]))
    _set_played(conn, str(chosen["id"]), 0)
    _reset_cycles_for_item(conn, str(chosen["id"]))
    return chosen


def _reset_cycles_for_item(conn: sqlite3.Connection, item_id: str) -> None:
    conn.execute("DELETE FROM settings WHERE key LIKE ?", (f"_cycle:%:item:{item_id}",))


def _queued_for_item(conn: sqlite3.Connection, item_id: str) -> int:
    row = conn.execute(
        "SELECT COUNT(*) AS count FROM queue_positions "
        "WHERE state IN ('pending', 'prepared') AND source_ref LIKE ?",
        (f"%:item:{item_id}:cycle:%",),
    ).fetchone()
    return int(row["count"] or 0)


def _rotation_item_valid(conn: sqlite3.Connection, item_id: str) -> bool:
    row = conn.execute(
        "SELECT ri.playlist_id, ri.enabled FROM rotation_items ri WHERE ri.id = ?", (item_id,)
    ).fetchone()
    if row is None or not row["enabled"] or not row["playlist_id"]:
        return False
    return bool(playlist_track_ids(conn, str(row["playlist_id"])))


def _source_key_valid(conn: sqlite3.Connection, key: str, now: datetime) -> bool:
    """Is a queued source key still reachable under the current settings?"""

    if not key:
        return False
    if key == "library":
        return bool(library_track_ids(conn))
    parts = key.split(":")
    if not parts:
        return False
    if parts[0] == "playlist" and len(parts) > 1:
        playlist_id = parts[1]
        configured = {
            selected_playlist_id(conn),
            db.get_setting(conn, "default_playlist_id"),
        }
        return (
            playlist_id in configured
            and bool(playlist_track_ids(conn, playlist_id))
        )
    if parts[0] == "override" and len(parts) > 1:
        row = conn.execute(
            "SELECT active, expires_at FROM overrides WHERE id = ?", (parts[1],)
        ).fetchone()
        if row is None or not row["active"]:
            return False
        expires = parse_iso(row["expires_at"])
        if expires is not None and expires <= now:
            return False
        if "item" in parts:
            index = parts.index("item")
            if index + 1 >= len(parts):
                return False
            return _rotation_item_valid(conn, parts[index + 1])
        if "playlist" in parts:
            index = parts.index("playlist")
            if index + 1 >= len(parts):
                return False
            return bool(playlist_track_ids(conn, parts[index + 1]))
        return True
    if parts[0] == "schedule" and len(parts) > 1:
        rule = conn.execute(
            "SELECT * FROM schedule_rules WHERE id = ?", (parts[1],)
        ).fetchone()
        if rule is None or not rule["enabled"]:
            return False
        if db.get_setting(conn, "schedule_enabled", "1") != "1":
            return False
        local = scheduler.local_now(now, scheduler.station_tz(conn))
        if not scheduler.rule_matches(rule, local):
            return False
        if "item" in parts:
            index = parts.index("item")
            if index + 1 >= len(parts):
                return False
            return _rotation_item_valid(conn, parts[index + 1])
        if "playlist" in parts:
            index = parts.index("playlist")
            if index + 1 >= len(parts):
                return False
            return bool(playlist_track_ids(conn, parts[index + 1]))
        return True
    if parts[0] == "rotation" and "item" in parts:
        index = parts.index("item")
        if index + 1 >= len(parts):
            return False
        return _rotation_item_valid(conn, parts[index + 1])
    return True


def _current_rotation_item(
    conn: sqlite3.Connection, rotation: sqlite3.Row
) -> sqlite3.Row | None:
    items = _rotation_items(conn, str(rotation["id"]))
    if not items:
        return None
    current_id = _cursor_item(conn, str(rotation["id"]))
    current = next((item for item in items if str(item["id"]) == current_id), None)
    if current is None:
        if (rotation["mode"] or "sequential") == "random":
            current = random.SystemRandom().choice(items)
        else:
            current = items[0]
        _set_cursor(conn, str(rotation["id"]), str(current["id"]))
        _set_played(conn, str(current["id"]), 0)
    if (rotation["mode"] or "sequential") == "by_count":
        if _played(conn, str(current["id"])) >= max(1, int(current["track_count"] or 1)):
            current = _advance_rotation(conn, rotation, str(current["id"]))
    return current


# ---------------------------------------------------------------------------
# Source resolution
# ---------------------------------------------------------------------------


def deactivate_expired_overrides(conn: sqlite3.Connection, now: datetime) -> list[str]:
    rows = conn.execute(
        "SELECT id, expires_at FROM overrides WHERE active = 1 AND expires_at IS NOT NULL"
    ).fetchall()
    expired = []
    for row in rows:
        expires = parse_iso(row["expires_at"])
        if expires is not None and expires <= now:
            conn.execute("UPDATE overrides SET active = 0 WHERE id = ?", (row["id"],))
            expired.append(str(row["id"]))
    return expired


def _playlist_source(
    conn: sqlite3.Connection,
    playlist_id: str,
    kind: str,
    key: str,
    *,
    rule_id: str | None = None,
    override_id: str | None = None,
    allow_empty: bool = False,
    fallback_allowed: bool = False,
) -> Source | None:
    if playlist_id == SYSTEM_PLAYLIST_ID:
        return _system_source(
            conn,
            kind=kind,
            key=key,
            rule_id=rule_id,
            override_id=override_id,
            fallback_allowed=fallback_allowed,
            allow_empty=allow_empty,
        )
    playlist = get_playlist(conn, playlist_id)
    if playlist is None:
        return None
    if not playlist_track_ids(conn, playlist_id) and not allow_empty:
        _warn_once(
            conn, f"empty:{key}", "Пустой плейлист пропущен", {"playlist_id": playlist_id}
        )
        return None
    return Source(
        kind=kind,
        key=key,
        playlist_id=playlist_id,
        rule_id=rule_id,
        override_id=override_id,
        name=str(playlist["name"] or ""),
        repeat_mode=str(playlist["repeat_mode"] or "none"),
        shuffle=bool(playlist["shuffle"]),
        allow_empty=allow_empty,
        fallback_allowed=fallback_allowed,
    )


def _system_source(
    conn: sqlite3.Connection,
    *,
    kind: str = "library",
    key: str = SYSTEM_PLAYLIST_ID,
    rule_id: str | None = None,
    override_id: str | None = None,
    fallback_allowed: bool = False,
    allow_empty: bool = True,
) -> Source:
    row = system_playlist_row(conn)
    return Source(
        kind=kind,
        key=key,
        playlist_id=SYSTEM_PLAYLIST_ID,
        rule_id=rule_id,
        override_id=override_id,
        name=SYSTEM_PLAYLIST_NAME,
        repeat_mode=str((row["repeat_mode"] if row is not None else "all") or "none"),
        shuffle=bool(row["shuffle"]) if row is not None else True,
        allow_empty=allow_empty,
        fallback_allowed=fallback_allowed,
        is_system=True,
    )


def _rotation_source(
    conn: sqlite3.Connection,
    prefix: str,
    *,
    kind: str,
    rule_id: str | None = None,
    override_id: str | None = None,
) -> Source | None:
    rotation = get_rotation(conn)
    item = _current_rotation_item(conn, rotation)
    if item is None:
        _warn_once(conn, "rotation:empty", "В ротации нет доступных плейлистов", None)
        return None
    playlist = get_playlist(conn, item["playlist_id"])
    if playlist is None:
        return None
    key = f"{prefix}:item:{item['id']}"
    return Source(
        kind=kind,
        key=key,
        playlist_id=str(item["playlist_id"]),
        rotation_id=str(rotation["id"]),
        rotation_item_id=str(item["id"]),
        rule_id=rule_id,
        override_id=override_id,
        name=str(playlist["name"] or ""),
        repeat_mode="none",
        shuffle=bool(playlist["shuffle"]),
        by_count=(rotation["mode"] or "sequential") == "by_count",
        fallback_allowed=False,
        is_system=str(item["playlist_id"]) == SYSTEM_PLAYLIST_ID,
    )


def _one_track_override_consumed(
    conn: sqlite3.Connection, override_id: str
) -> bool:
    """A one-track override owns exactly one position: its assigned instance."""

    row = conn.execute(
        "SELECT 1 FROM queue_positions WHERE source_ref LIKE ? "
        "AND state IN ('pending', 'prepared', 'current') LIMIT 1",
        (f"override:{override_id}:%",),
    ).fetchone()
    return row is not None


def resolve_source(
    conn: sqlite3.Connection,
    now: datetime,
    excluded: frozenset[str] | set[str] = frozenset(),
) -> Source | None:
    deactivate_expired_overrides(conn, now)

    override = conn.execute(
        "SELECT * FROM overrides WHERE active = 1 ORDER BY created_at DESC, id DESC LIMIT 1"
    ).fetchone()
    if override is not None:
        kind = str(override["kind"] or "playlist")
        scope = str(override["scope"] or "")
        consumed = scope == "one_track" and _one_track_override_consumed(
            conn, str(override["id"])
        )
        if consumed:
            # The one assigned instance is already queued/current. Its temporary
            # source still owns that instance, but the next automatic track is
            # prepared from the real program underneath, so the override never
            # turns into a second track or blocks the schedule forever.
            override = None
    if override is not None:
        kind = str(override["kind"] or "playlist")
        if kind == "playlist" and override["playlist_id"]:
            key = f"override:{override['id']}:playlist:{override['playlist_id']}"
            if key not in excluded:
                source = _playlist_source(
                    conn,
                    str(override["playlist_id"]),
                    "override",
                    key,
                    override_id=str(override["id"]),
                    allow_empty=True,
                )
                if source is not None:
                    return source
        elif kind == "rotation":
            key = f"override:{override['id']}:rotation"
            source = _rotation_source(
                conn, key, kind="override", override_id=str(override["id"])
            )
            if source is not None and source.key not in excluded:
                return source

    mode = playback_mode(conn)
    if mode == "playlist":
        selected, fallback_used = effective_selected_playlist(conn)
        if fallback_used:
            _warn_once(
                conn,
                f"selected-playlist:{selected_playlist_id(conn)}",
                "Выбранный плейлист не найден, включена «Вся медиатека»",
                {"playlist_id": selected_playlist_id(conn)},
            )
        if selected == SYSTEM_PLAYLIST_ID:
            source = _system_source(conn)
            return source if source.key not in excluded else None
        key = f"playlist:{selected}"
        if key in excluded:
            return None
        return _playlist_source(
            conn,
            selected,
            "playlist",
            key,
            allow_empty=True,
            fallback_allowed=False,
        )

    for rule in scheduler.active_rules(conn, now):
        source = None
        if rule["playlist_id"]:
            key = f"schedule:{rule['id']}:playlist:{rule['playlist_id']}"
            if key not in excluded:
                source = _playlist_source(
                    conn,
                    str(rule["playlist_id"]),
                    "schedule",
                    key,
                    rule_id=str(rule["id"]),
                    allow_empty=False,
                    fallback_allowed=True,
                )
        elif int(rule["rotation"] or 0):
            key = f"schedule:{rule['id']}:rotation"
            source = _rotation_source(conn, key, kind="schedule", rule_id=str(rule["id"]))
            if source is not None and source.key in excluded:
                source = None
        if source is not None:
            return source
        _warn_once(
            conn,
            f"schedule-source:{rule['id']}",
            "Правило расписания пропущено: источник пуст или недоступен",
            {"rule_id": rule["id"], "playlist_id": rule["playlist_id"]},
        )

    source = _rotation_source(conn, "rotation", kind="rotation")
    if source is not None and source.key not in excluded:
        return source

    default_id = db.get_setting(conn, "default_playlist_id")
    if default_id == SYSTEM_PLAYLIST_ID:
        return _system_source(conn)
    if default_id:
        key = f"playlist:{default_id}"
        playlist = get_playlist(conn, default_id)
        if playlist is not None:
            return _playlist_source(
                conn,
                default_id,
                "playlist",
                key,
                allow_empty=True,
                fallback_allowed=False,
            )
        # Unknown default id falls back to the system playlist.

    return _system_source(conn)


# ---------------------------------------------------------------------------
# Cycles (shuffle / repeat)
# ---------------------------------------------------------------------------


def _cycle_setting_key(key: str) -> str:
    return f"_cycle:{key}"


def _cycle_state_visible(state) -> bool:
    """Whether deleting this pass state can change the visible remainder."""

    if not isinstance(state, dict):
        return False
    if state.get("cycle"):
        return True
    if state.get("plan") or state.get("plans"):
        return True
    return any(
        bool(state.get(field))
        for field in (
            "order",
            "remaining",
            "started_ids",
            "repeat_saved_remaining",
        )
    )


def _source_signature(conn: sqlite3.Connection, source: Source) -> dict:
    ids = playlist_track_ids(conn, source.playlist_id) if source.playlist_id else []
    return {
        "ids": ids,
        "shuffle": bool(source.shuffle),
        "repeat": source.repeat_mode,
    }


def _source_setting_key(key: str) -> str:
    return f"_source_sig:{key}"


def _invalidate_source_key(conn: sqlite3.Connection, key: str) -> int:
    rows = conn.execute(
        "SELECT id FROM queue_positions WHERE state IN ('pending', 'prepared') "
        "AND manual = 0 AND source_ref LIKE ?",
        (key + ":cycle:%",),
    ).fetchall()
    for row in rows:
        conn.execute("DELETE FROM queue_positions WHERE id = ?", (row["id"],))
    cycle_state = db.get_json_setting(conn, _cycle_setting_key(key), None)
    if rows or _cycle_state_visible(cycle_state):
        # A queued deletion or a real pass/remainder deletion changes what the
        # queue consumers see; an absent/empty setting is a no-op.
        bump_queue_revision(conn)
    db.delete_setting(conn, _cycle_setting_key(key))
    return len(rows)


def invalidate_position_refs(conn: sqlite3.Connection, fragments: list[str]) -> int:
    """Delete future positions whose source_ref contains any fragment."""

    if not fragments:
        return 0
    removed = 0
    keys: set[str] = set()
    for row in future_positions(conn):
        if row["manual"]:
            continue
        ref = str(row["source_ref"] or "")
        if any(fragment in ref for fragment in fragments):
            conn.execute("DELETE FROM queue_positions WHERE id = ?", (row["id"],))
            keys.add(key_of(ref))
            removed += 1
    for key in keys:
        db.delete_setting(conn, _cycle_setting_key(key))
    if removed:
        bump_queue_revision(conn)
    return removed


def invalidate_playlist_sources(conn: sqlite3.Connection, playlist_id: str) -> int:
    """Drop stale future positions for every source backed by a playlist."""

    keys: set[str] = set()
    for row in future_positions(conn):
        if row["manual"]:
            continue
        ref = row["source_ref"] or ""
        parts = ref.split(":")
        if "playlist" in parts:
            index = parts.index("playlist")
            if index + 1 < len(parts) and parts[index + 1] == playlist_id:
                keys.add(key_of(ref))
        if "item" in parts:
            index = parts.index("item")
            if index + 1 < len(parts):
                item = conn.execute(
                    "SELECT playlist_id FROM rotation_items WHERE id = ?",
                    (parts[index + 1],),
                ).fetchone()
                if item is not None and str(item["playlist_id"]) == playlist_id:
                    keys.add(key_of(ref))
    if playlist_id == SYSTEM_PLAYLIST_ID:
        keys.add(SYSTEM_PLAYLIST_ID)
    removed = 0
    for key in keys:
        removed += _invalidate_source_key(conn, key)
    db.delete_setting(conn, _source_setting_key(playlist_id))
    return removed


def rebuild_active_future(
    conn: sqlite3.Connection, settings: Settings, now: datetime, source_key: str
) -> list[str]:
    """Rebuild only the active source's automatic future, keeping its cycle."""

    for row in future_positions(conn):
        if row["manual"]:
            continue
        if key_of(row["source_ref"]) == source_key:
            conn.execute("DELETE FROM queue_positions WHERE id = ?", (row["id"],))
    _renumber(conn)
    conn.commit()
    created = ensure_queue(conn, settings, now)
    conn.commit()
    return created


def _current_unplayed(
    conn: sqlite3.Connection, key: str, state: dict, ids: list[str]
) -> list[str]:
    """Unplayed tracks of the *actual* pass: queued current-cycle positions plus
    the unplanned remainder. Planned next-pass positions are deliberately not
    included: they must never leak into the current pass."""

    valid = set(ids)
    cycle = int(state.get("cycle") or 0)
    values = [
        str(row["track_id"])
        for row in future_positions(conn)
        if not row["manual"]
        and key_of(row["source_ref"]) == key
        and _ref_cycle(row["source_ref"]) == cycle
    ]
    values.extend(str(item) for item in state.get("remaining") or [])
    result: list[str] = []
    for track_id in values:
        if track_id in valid and track_id not in result:
            result.append(track_id)
    return result


def _plan_unplayed(
    conn: sqlite3.Connection, key: str, plan: dict, ids: list[str]
) -> list[str]:
    valid = set(ids)
    cycle = int(plan.get("cycle") or 0)
    values = [
        str(row["track_id"])
        for row in future_positions(conn)
        if not row["manual"]
        and key_of(row["source_ref"]) == key
        and _ref_cycle(row["source_ref"]) == cycle
    ]
    values.extend(str(item) for item in plan.get("remaining") or [])
    result: list[str] = []
    for track_id in values:
        if track_id in valid and track_id not in result:
            result.append(track_id)
    return result


def _ordinary_unplayed(
    conn: sqlite3.Connection, key: str, state: dict, ids: list[str]
) -> list[str]:
    if state.get("repeat_one"):
        saved = state.get("repeat_saved_remaining")
        if saved is None:
            saved = state.get("remaining")
        values = [str(item) for item in (saved if saved is not None else [])]
        valid = set(ids)
        result: list[str] = []
        for track_id in values:
            if track_id in valid and track_id not in result:
                result.append(track_id)
        return result
    return _current_unplayed(conn, key, state, ids)


def reconcile_playlist_settings(
    conn: sqlite3.Connection,
    playlist_id: str,
    *,
    shuffle: bool,
    repeat: str,
    shuffle_changed: bool,
    repeat_changed: bool,
    now: datetime,
    cycle_key: str | None = None,
    settings: Settings | None = None,
) -> bool:
    """Reorder the remaining pass without resetting it; never starts a new pass."""

    key = cycle_key or (
        SYSTEM_PLAYLIST_ID
        if playlist_id == SYSTEM_PLAYLIST_ID
        else f"playlist:{playlist_id}"
    )
    state = db.get_json_setting(conn, _cycle_setting_key(key), None)
    if not isinstance(state, dict) or not state.get("cycle"):
        return False
    ids = playlist_track_ids(conn, playlist_id)
    order = [item for item in state.get("order") or [] if item in set(ids)]
    for track_id in ids:
        if track_id not in order:
            order.append(track_id)
    ordinary = _ordinary_unplayed(conn, key, state, ids)
    plans = _plan_list(state)
    plan_remaining = [
        _plan_unplayed(conn, key, plan, ids) for plan in plans
    ]

    if repeat_changed and repeat == "none":
        # Planned-but-not-started passes are cancelled; unplayed actual
        # positions stay. The current pass is allowed to finish.
        plans = []
        plan_remaining = []
    if shuffle_changed:
        groups = [ordinary] + plan_remaining
        if shuffle:
            _shuffle_groups(groups, settings)
        else:
            remaining_set = set(ordinary)
            ordinary = [track_id for track_id in order if track_id in remaining_set]
            plan_remaining = [
                [track_id for track_id in order if track_id in set(values)]
                for values in plan_remaining
            ]
    if repeat_changed:
        if repeat == "one":
            state_row = conn.execute(
                "SELECT * FROM playback_state WHERE singleton = 1"
            ).fetchone()
            target = None
            if (
                state_row is not None
                and state_row["track_id"]
                and key_of(state_row["source_ref"]) == key
                and str(state_row["track_id"]) in ids
            ):
                target = str(state_row["track_id"])
            if target is None and ids:
                # Initial Repeat One must follow the same Shuffle/QRNG chain
                # instead of always taking ids[0].
                if shuffle:
                    ordered = list(ids)
                    _shuffle_groups([ordered], settings)
                    target = ordered[0]
                else:
                    target = ids[0]
            state["repeat_one"] = True
            state["repeat_saved_remaining"] = ordinary
            state["repeat_target_id"] = target
            plans = []
            plan_remaining = []
        else:
            state.pop("repeat_one", None)
            state.pop("repeat_saved_remaining", None)
            state.pop("repeat_target_id", None)
    state["order"] = order
    state["remaining"] = ordinary
    if state.get("repeat_one"):
        state["repeat_saved_remaining"] = ordinary
    for plan, values in zip(plans, plan_remaining):
        plan["remaining"] = values
        plan["order"] = order
    _set_plan_list(state, plans)
    db.set_json_setting(conn, _cycle_setting_key(key), state)
    return True


def reorder_cycle_to_playlist(
    conn: sqlite3.Connection, playlist_id: str, cycle_key: str | None = None
) -> bool:
    key = cycle_key or (
        SYSTEM_PLAYLIST_ID
        if playlist_id == SYSTEM_PLAYLIST_ID
        else f"playlist:{playlist_id}"
    )
    state = db.get_json_setting(conn, _cycle_setting_key(key), None)
    if not isinstance(state, dict) or not state.get("cycle"):
        return False
    ids = playlist_track_ids(conn, playlist_id)
    row = conn.execute(
        "SELECT shuffle FROM playlists WHERE id = ?", (playlist_id,)
    ).fetchone()
    shuffle = bool(row["shuffle"]) if row is not None else False
    current_unplayed = _current_unplayed(conn, key, state, ids)
    state["order"] = list(ids)
    if shuffle:
        # With Shuffle On the saved playlist order is not the pass order. A
        # reorder updates membership only; the already random actual remainder
        # (including prepared positions) keeps its order.
        state["remaining"] = current_unplayed
    else:
        current_set = set(current_unplayed)
        state["remaining"] = [track_id for track_id in ids if track_id in current_set]
    plans = _plan_list(state)
    for plan in plans:
        plan_unplayed = _plan_unplayed(conn, key, plan, ids)
        plan["order"] = list(ids)
        if shuffle:
            plan["remaining"] = plan_unplayed
        else:
            plan_set = set(plan_unplayed)
            plan["remaining"] = [track_id for track_id in ids if track_id in plan_set]
    _set_plan_list(state, plans)
    if state.get("repeat_one"):
        if shuffle:
            saved = state.get("repeat_saved_remaining")
            state["repeat_saved_remaining"] = [
                track_id for track_id in (saved if saved is not None else []) if track_id in set(ids)
            ]
        else:
            saved_set = {str(item) for item in state.get("repeat_saved_remaining") or []}
            state["repeat_saved_remaining"] = [
                track_id for track_id in ids if track_id in saved_set
            ]
    db.set_json_setting(conn, _cycle_setting_key(key), state)
    return True


def program_playlist_id(conn: sqlite3.Connection, now: datetime | None = None) -> str | None:
    diagnostic = source_diagnostic(conn, now or utcnow())
    source = diagnostic.get("source")
    return source.playlist_id if source is not None else None


def repeat_governed_by(
    conn: sqlite3.Connection, playlist_id: str, now: datetime | None = None
) -> str | None:
    diagnostic = source_diagnostic(conn, now or utcnow())
    source = diagnostic.get("source")
    if source is None or source.playlist_id != playlist_id:
        return None
    if source.rotation_id or source.rotation_item_id:
        return "rotation"
    return "playlist"


def discard_current_playback(
    conn: sqlite3.Connection, settings: Settings, now: datetime
) -> bool:
    """Close current playback/queue state after a confirmed engine stop.

    Covers both normal playback_state and a stale ``queue_positions.state =
    'current'`` row left by an interrupted stop so deferred deletion cannot be
    blocked by a phantom engine reference.
    """

    stamp = to_iso(now)
    playback = conn.execute(
        "SELECT * FROM playback_state WHERE singleton = 1"
    ).fetchone()
    position_ids: set[str] = set()
    if playback is not None and playback["position_id"]:
        position_ids.add(str(playback["position_id"]))
    for row in conn.execute(
        "SELECT id FROM queue_positions WHERE state = 'current'"
    ).fetchall():
        position_ids.add(str(row["id"]))
    history_changed = False
    queue_changed = False
    for position_id in position_ids:
        if conn.execute(
            "UPDATE history SET ended_at = ? WHERE position_id = ? AND ended_at IS NULL",
            (stamp, position_id),
        ).rowcount:
            history_changed = True
        if conn.execute(
            "DELETE FROM queue_positions WHERE id = ? AND state = 'current'",
            (position_id,),
        ).rowcount:
            queue_changed = True
        remove_queue_link(settings, position_id)
        db.delete_setting(conn, f"_pending_delete_skip:{position_id}")
    if playback is not None:
        ended_override = parse_override_id(playback["source_ref"])
        if ended_override:
            conn.execute(
                "UPDATE overrides SET active = 0 WHERE id = ? AND scope = 'one_track'",
                (ended_override,),
            )
        conn.execute("DELETE FROM playback_state WHERE singleton = 1")
    if history_changed:
        bump_history_revision(conn)
    if queue_changed:
        bump_queue_revision(conn)
    changed = playback is not None or bool(position_ids)
    if changed:
        bump_state_revision(conn)
    return changed


def finish_silence(conn: sqlite3.Connection, now: datetime) -> bool:
    """Close the current track when the engine has transitioned to silence."""

    state = conn.execute("SELECT * FROM playback_state WHERE singleton = 1").fetchone()
    if state is None or not state["track_id"]:
        return False
    stamp = to_iso(now)
    if state["position_id"]:
        ended = conn.execute(
            "UPDATE history SET ended_at = ? WHERE position_id = ? AND ended_at IS NULL",
            (stamp, state["position_id"]),
        ).rowcount
        if ended:
            bump_history_revision(conn)
        if conn.execute(
            "DELETE FROM queue_positions WHERE id = ?", (state["position_id"],)
        ).rowcount:
            bump_queue_revision(conn)
    ended_override = parse_override_id(state["source_ref"])
    if ended_override:
        conn.execute(
            "UPDATE overrides SET active = 0 WHERE id = ? AND scope = 'one_track'",
            (ended_override,),
        )
    conn.execute("DELETE FROM playback_state WHERE singleton = 1")
    bump_state_revision(conn)
    conn.commit()
    return True


def _current_playback_ref(conn: sqlite3.Connection, key: str) -> str:
    row = conn.execute(
        "SELECT source_ref FROM playback_state WHERE singleton = 1 AND track_id IS NOT NULL"
    ).fetchone()
    if row is None or not row["source_ref"]:
        return ""
    ref = str(row["source_ref"])
    return ref if key_of(ref) == key else ""


def _finalize_plan_state(
    conn: sqlite3.Connection,
    state: dict,
    cycle: int,
    *,
    started_track_id: str | None = None,
) -> bool:
    """Promote the planned pass to the actual pass on its confirmed start.

    Unplayed tracks of the old actual pass (for example IDs added after the next
    pass was planned) now belong to the started pass, exactly as if they had
    arrived after the boundary.
    """

    plans = _plan_list(state)
    index = next(
        (
            position
            for position, plan in enumerate(plans)
            if int(plan.get("cycle") or 0) == int(cycle)
        ),
        None,
    )
    if index is None:
        return False
    plan = plans[index]
    leftover = [str(item) for item in state.get("remaining") or []]
    # Earlier plans were superseded by the real start; keep their unplayed
    # membership in the new actual pass rather than replaying/losing it.
    for earlier in plans[:index]:
        for track_id in earlier.get("remaining") or []:
            value = str(track_id)
            if value not in leftover:
                leftover.append(value)
    state["cycle"] = int(plan.get("cycle") or cycle)
    state["order"] = [str(item) for item in plan.get("order") or []]
    remaining = [str(item) for item in plan.get("remaining") or []]
    for track_id in leftover:
        if track_id not in remaining:
            remaining.append(track_id)
    state["remaining"] = remaining
    _set_plan_list(state, plans[index + 1 :])
    state["started"] = True
    state["started_ids"] = (
        [str(started_track_id)] if started_track_id is not None else []
    )
    return True


def _take_queued_cycle(
    conn: sqlite3.Connection, key: str, cycle: int
) -> list[str]:
    """Delete not-started positions of one cycle and return their track ids."""

    rows = conn.execute(
        "SELECT id, track_id FROM queue_positions WHERE source_ref = ? "
        "AND state IN ('pending', 'prepared') ORDER BY seq ASC, created_at ASC, id ASC",
        (f"{key}:cycle:{cycle}",),
    ).fetchall()
    if not rows:
        return []
    for row in rows:
        conn.execute("DELETE FROM queue_positions WHERE id = ?", (row["id"],))
    _renumber(conn)
    bump_queue_revision(conn)
    return [str(row["track_id"]) for row in rows]


def advance_repeat_target(conn: sqlite3.Connection, now: datetime) -> bool:
    diagnostic = source_diagnostic(conn, now)
    source = diagnostic.get("source")
    if source is None or source.repeat_mode != "one" or source.rotation_item_id:
        return False
    ids = playlist_track_ids(conn, source.playlist_id) if source.playlist_id else []
    if not ids:
        return False
    state = db.get_json_setting(conn, _cycle_setting_key(source.key), None) or {
        "cycle": 1,
        "order": list(ids),
        "remaining": list(ids),
        "started": False,
        "started_ids": [],
        "plans": [],
        "tail": None,
    }
    order = [item for item in state.get("order") or [] if item in set(ids)] or list(ids)
    saved_raw = state.get("repeat_saved_remaining")
    if saved_raw is None:
        saved_raw = state.get("remaining")
    if saved_raw is None:
        saved_raw = order
    saved = [item for item in saved_raw if item in set(ids)]
    old_target = state.get("repeat_target_id")
    target = old_target
    alternatives = [item for item in saved if item != old_target]
    if alternatives:
        target = alternatives[0]
    elif target in order:
        index = order.index(target)
        target = order[(index + 1) % len(order)]
    else:
        target = order[0]
    state["repeat_target_id"] = target
    if state.get("repeat_one"):
        state["repeat_saved_remaining"] = [
            item for item in saved if item != old_target
        ]
    db.set_json_setting(conn, _cycle_setting_key(source.key), state)
    return True


def _remove_cycle_tracks(
    conn: sqlite3.Connection, source: Source, removed_ids: set[str]
) -> None:
    if not removed_ids:
        return
    deleted = 0
    for row in future_positions(conn):
        if row["manual"]:
            continue
        if key_of(row["source_ref"]) == source.key and str(row["track_id"]) in removed_ids:
            deleted += conn.execute(
                "DELETE FROM queue_positions WHERE id = ?", (row["id"],)
            ).rowcount
    state = db.get_json_setting(conn, _cycle_setting_key(source.key), None)
    state_changed = False
    if isinstance(state, dict):
        state_before = json.dumps(state, sort_keys=True, default=str)
        order = [item for item in state.get("order") or [] if item not in removed_ids]
        remaining = [item for item in state.get("remaining") or [] if item not in removed_ids]
        started_ids = [
            item for item in state.get("started_ids") or [] if item not in removed_ids
        ]
        plans = _plan_list(state)
        for plan in plans:
            plan["order"] = [
                item for item in plan.get("order") or [] if item not in removed_ids
            ]
            plan["remaining"] = [
                item for item in plan.get("remaining") or [] if item not in removed_ids
            ]
        if state.get("repeat_target_id") in removed_ids:
            # The repeat object is gone: the next unplayed composition becomes
            # the target, otherwise the first remaining one. Never replay a
            # composition that was already part of this pass.
            fallback = remaining or order
            state["repeat_target_id"] = fallback[0] if fallback else None
        state["order"] = order
        state["remaining"] = remaining
        state["started_ids"] = started_ids
        _set_plan_list(state, plans)
        if state.get("repeat_one"):
            state["repeat_saved_remaining"] = [
                item for item in state.get("repeat_saved_remaining") or []
                if item not in removed_ids
            ]
        db.set_json_setting(conn, _cycle_setting_key(source.key), state)
        state_changed = json.dumps(state, sort_keys=True, default=str) != state_before
    if deleted or state_changed:
        bump_queue_revision(conn)
    _renumber(conn)


def replenish_cycle(
    conn: sqlite3.Connection,
    source: Source,
    added_ids: list[str],
    settings: Settings | None = None,
) -> None:
    """Add new playlist members to the unplayed part of the actual pass.

    When the next pass is already planned but its first position has not really
    started, the additions belong to the old actual pass: they are placed before
    any replay of the planned pass. The planned pass keeps its membership and
    gets the new IDs appended too, because it is still a full pass of the
    playlist. The operation is one coalesced update (one random operation).
    """

    if not added_ids:
        return
    state = db.get_json_setting(conn, _cycle_setting_key(source.key), None)
    if not isinstance(state, dict) or not state.get("cycle"):
        return
    plans = _plan_list(state)
    started_ref = _current_playback_ref(conn, source.key)
    for plan in list(plans):
        if _ref_cycle(started_ref) == int(plan.get("cycle") or 0):
            # The plan's first track already started (callback may still be in
            # flight): finalize it before routing additions.
            current = conn.execute(
                "SELECT track_id FROM playback_state WHERE singleton = 1"
            ).fetchone()
            _finalize_plan_state(
                conn,
                state,
                int(plan.get("cycle") or 0),
                started_track_id=str(current["track_id"]) if current is not None else None,
            )
            break
    plans = _plan_list(state)
    order = list(state.get("order") or [])
    remaining = list(state.get("remaining") or [])
    saved = list(state.get("repeat_saved_remaining") or [])
    for track_id in added_ids:
        if track_id not in order:
            order.append(track_id)
        if track_id not in remaining:
            remaining.append(track_id)
        if state.get("repeat_one") and track_id not in saved:
            saved.append(track_id)
        for plan in plans:
            plan_order = [str(item) for item in plan.get("order") or []]
            if track_id not in plan_order:
                plan_order.append(track_id)
                plan["order"] = plan_order
            plan_remaining = [str(item) for item in plan.get("remaining") or []]
            if track_id not in plan_remaining:
                plan_remaining.append(track_id)
                plan["remaining"] = plan_remaining
    if source.shuffle:
        plan_lists = [list(plan.get("remaining") or []) for plan in plans]
        _shuffle_groups([remaining] + plan_lists, settings)
        for plan, values in zip(plans, plan_lists):
            plan["remaining"] = values
    state["order"] = order
    state["remaining"] = remaining
    if state.get("repeat_one"):
        state["repeat_saved_remaining"] = saved
    for plan in plans:
        plan_order = list(plan.get("order") or [])
        plan_remaining = list(plan.get("remaining") or [])
        # Queued not-started plan positions would otherwise keep the replay
        # ahead of the new actual-pass members. Return them to the same plan and
        # rebuild after the additions.
        dropped = _take_queued_cycle(conn, source.key, int(plan.get("cycle") or 0))
        for track_id in reversed(dropped):
            if track_id not in plan_remaining:
                plan_remaining.insert(0, track_id)
        plan["order"] = plan_order
        plan["remaining"] = plan_remaining
    _set_plan_list(state, plans)
    if remaining:
        state["tail"] = remaining[-1]
    db.set_json_setting(conn, _cycle_setting_key(source.key), state)


def apply_membership_changes(
    conn: sqlite3.Connection,
    settings: Settings,
    now: datetime,
    playlist_ids: list[str] | None = None,
) -> list[str]:
    """Coalesce close library/playlist changes into one queue reconciliation.

    The upload API currently calls ``_library_membership_changed`` per file. A
    batch should accumulate the completed additions and call this helper once at
    the end instead: it reconciles the active source and the armed transition
    target with a single signature/replenish/QRNG operation, then fills the
    queue once. Each completed file is still available in the library/playlist
    immediately; only the derived queue update is coalesced.
    """

    pending = pending_source(conn)
    target_id = str((pending or {}).get("playlist_id") or "") if pending else ""
    source = resolve_source(conn, now)
    targets: list[Source] = []
    if source is not None:
        targets.append(source)
    if target_id:
        target = _program_source_for_playlist(conn, target_id)
        if target is not None and all(item.key != target.key for item in targets):
            targets.append(target)
    if playlist_ids:
        wanted = {str(item) for item in playlist_ids if item}
        targets = [item for item in targets if item.playlist_id in wanted]
    for target in targets:
        _apply_source_signature(conn, target, settings)
    created = ensure_queue(conn, settings, now)
    conn.commit()
    return created


def _apply_source_signature(
    conn: sqlite3.Connection,
    source: Source,
    settings: Settings | None = None,
) -> None:
    signature = _source_signature(conn, source)
    stored = db.get_json_setting(conn, _source_setting_key(source.key), None)
    new_ids = [str(item) for item in signature.get("ids") or []]
    if stored is not None:
        old_ids = [str(item) for item in stored.get("ids") or []]
        old_set, new_set = set(old_ids), set(new_ids)
        removed = old_set - new_set
        added = [track_id for track_id in new_ids if track_id not in old_set]
        if removed:
            _remove_cycle_tracks(conn, source, removed)
        if added:
            replenish_cycle(conn, source, added, settings)
    else:
        # A prepared transition target may already own a pass state without a
        # stored membership snapshot. Only IDs that never entered that pass are
        # additions; already played/queued members must not be replayed.
        state = db.get_json_setting(conn, _cycle_setting_key(source.key), None)
        if isinstance(state, dict) and state.get("cycle"):
            known = {
                str(item)
                for item in (
                    list(state.get("order") or [])
                    + list(state.get("started_ids") or [])
                    + list(state.get("remaining") or [])
                )
            }
            added = [track_id for track_id in new_ids if track_id not in known]
            if added:
                replenish_cycle(conn, source, added, settings)
    if stored != signature:
        db.set_json_setting(conn, _source_setting_key(source.key), signature)



def source_diagnostic(conn: sqlite3.Connection, now: datetime) -> dict:
    """Reason code + source metadata for status/no_music decisions."""

    source = resolve_source(conn, now)
    if source is None:
        return {"source": None, "reason": "no_source"}
    ids = playlist_track_ids(conn, source.playlist_id) if source.playlist_id else []
    if not ids:
        reason = "library_empty" if source.is_system else "playlist_empty"
        return {"source": source, "reason": reason}
    if source.repeat_mode not in ("all", "one") and _cycle_is_exhausted(
        conn, source.key
    ):
        return {"source": source, "reason": "playlist_exhausted"}
    return {"source": source, "reason": None}


def _current_source_has_future(conn: sqlite3.Connection, key: str) -> bool:
    return any(
        key_of(row["source_ref"]) == key for row in future_positions(conn)
    )



def _cycle_positions(
    conn: sqlite3.Connection, key: str, cycle: int, states: tuple[str, ...]
) -> list[sqlite3.Row]:
    placeholders = ",".join("?" for _ in states)
    return conn.execute(
        f"SELECT * FROM queue_positions WHERE source_ref = ? AND state IN ({placeholders})",
        (f"{key}:cycle:{cycle}", *states),
    ).fetchall()


def _draw_candidate(
    values: list[str],
    valid: set[str],
    excluded: set[str],
    exclude_ids: set[str] | None,
) -> str | None:
    while values:
        candidate = str(values.pop(0))
        if candidate not in valid:
            continue
        if candidate in excluded:
            continue
        if exclude_ids is not None and candidate in exclude_ids:
            continue
        return candidate
    return None


def _shuffle_groups(groups: list[list[str]], settings: Settings | None) -> None:
    """One pinned-source random operation for all affected remainder lists."""

    pending = [group for group in groups if len(group) > 1]
    if not pending:
        return
    randomness.shuffle_many(pending, settings, local_factory=random.SystemRandom)


def _cycle_next(
    conn: sqlite3.Connection,
    key: str,
    ids: list[str],
    *,
    shuffle: bool,
    repeat: str,
    exclude_ids: set[str],
    allow_duplicates: bool,
    settings: Settings | None = None,
) -> Choice:
    """Draw one automatic position from the actual pass, then its plan.

    The actual pass and the planned next pass are distinct. A new pass is only
    *planned* here; it becomes actual on its first confirmed engine start. New
    playlist members join the actual pass remainder until that happens.
    """

    state = db.get_json_setting(conn, _cycle_setting_key(key), None)
    if not isinstance(state, dict):
        state = {}
    valid = set(ids)
    cycle = int(state.get("cycle") or 0)

    if cycle <= 0:
        order = list(ids)
        remaining = list(ids)
        if shuffle:
            _shuffle_groups([remaining], settings)
        state = {
            "cycle": 1,
            "order": order,
            "remaining": remaining,
            "started": False,
            "started_ids": [],
            "plans": [],
            "tail": state.get("tail"),
            "repeat_target_id": state.get("repeat_target_id"),
        }
        cycle = 1
    else:
        order = [str(item) for item in state.get("order") or [] if str(item) in valid]
        for track_id in ids:
            if track_id not in order:
                order.append(track_id)
        state["order"] = order
        state["remaining"] = [
            str(item) for item in state.get("remaining") or [] if str(item) in valid
        ]
        plans = []
        for plan in _plan_list(state):
            plan_cycle = int(plan.get("cycle") or 0)
            if plan_cycle <= cycle:
                continue
            plan["order"] = [
                str(item) for item in plan.get("order") or [] if str(item) in valid
            ]
            plan["remaining"] = [
                str(item)
                for item in plan.get("remaining") or []
                if str(item) in valid
            ]
            plans.append(plan)
        plans.sort(key=lambda plan: int(plan.get("cycle") or 0))
        _set_plan_list(state, plans)

    while True:
        cycle = int(state.get("cycle") or 0)
        remaining = [str(item) for item in state.get("remaining") or []]
        excluded_now = excluded_tracks_for_ref(conn, f"{key}:cycle:{cycle}")
        candidate = _draw_candidate(
            remaining, valid, excluded_now, None if allow_duplicates else exclude_ids
        )
        if candidate is not None:
            state["remaining"] = remaining
            state["tail"] = candidate
            db.set_json_setting(conn, _cycle_setting_key(key), state)
            return Choice(candidate, cycle, "ok")

        # The actual pass has no unplanned remainder left. If positions of this
        # pass are still waiting to start, the next pass must not be opened yet.
        if not allow_duplicates and _cycle_positions(
            conn, key, cycle, ("pending", "prepared")
        ):
            db.set_json_setting(conn, _cycle_setting_key(key), state)
            return Choice(None, cycle, "blocked")
        if repeat == "none":
            state["remaining"] = []
            db.set_json_setting(conn, _cycle_setting_key(key), state)
            return Choice(None, cycle, "exhausted")

        plans = _plan_list(state)
        if not plans:
            plan_remaining = list(ids)
            if shuffle:
                _shuffle_groups([plan_remaining], settings)
            plans = [
                {
                    "cycle": cycle + 1,
                    "order": list(ids),
                    "remaining": plan_remaining,
                }
            ]
            _set_plan_list(state, plans)
        for plan in (plans if allow_duplicates else plans[:1]):
            plan_cycle = int(plan.get("cycle") or 0)
            plan_remaining = [str(item) for item in plan.get("remaining") or []]
            if not plan_remaining:
                continue
            plan_excluded = excluded_tracks_for_ref(conn, f"{key}:cycle:{plan_cycle}")
            planned = _draw_candidate(plan_remaining, valid, plan_excluded, None)
            if planned is not None:
                plan["remaining"] = plan_remaining
                state["tail"] = planned
                _set_plan_list(state, plans)
                db.set_json_setting(conn, _cycle_setting_key(key), state)
                return Choice(planned, plan_cycle, "ok")
            plan["remaining"] = plan_remaining
        if allow_duplicates and ids:
            # Quantitative rotation may need more than one internal pass over a
            # playlist smaller than the block size. Each internal pass is a
            # separate plan entry with its own cycle, so a queued earlier pass
            # can never be overwritten by the next one.
            next_cycle = (
                max([int(plan.get("cycle") or 0) for plan in plans] + [cycle]) + 1
            )
            next_remaining = list(ids)
            if shuffle:
                _shuffle_groups([next_remaining], settings)
            plan = {
                "cycle": next_cycle,
                "order": list(ids),
                "remaining": next_remaining,
            }
            plans.append(plan)
            next_excluded = excluded_tracks_for_ref(conn, f"{key}:cycle:{next_cycle}")
            planned = _draw_candidate(next_remaining, valid, next_excluded, None)
            if planned is not None:
                plan["remaining"] = next_remaining
                state["tail"] = planned
                _set_plan_list(state, plans)
                db.set_json_setting(conn, _cycle_setting_key(key), state)
                return Choice(planned, next_cycle, "ok")
            plans.pop()
            _set_plan_list(state, plans)
        # A planned pass is fully queued: for the non-quantitative case it
        # starts as a whole, so the queue stops here until its first position
        # really starts. Never plan the same next pass twice and never mix its
        # replay into the actual remainder.
        db.set_json_setting(conn, _cycle_setting_key(key), state)
        return Choice(None, cycle, "blocked")


def next_track(
    conn: sqlite3.Connection,
    source: Source,
    now: datetime,
    exclude_ids: set[str],
    settings: Settings | None = None,
) -> Choice:
    if not source.playlist_id:
        return Choice(None, reason="exhausted")
    ids = playlist_track_ids(conn, source.playlist_id)
    if not ids:
        return Choice(None, reason="empty" if source.is_system else "exhausted")

    state = db.get_json_setting(conn, _cycle_setting_key(source.key), None) or {}

    if source.repeat_mode == "one" and not source.rotation_item_id:
        if not state.get("cycle"):
            state = {
                "cycle": int(state.get("cycle") or 1),
                "order": list(ids),
                "remaining": list(ids),
                "started": False,
                "started_ids": [],
                "plans": [],
                "tail": state.get("tail"),
                "repeat_one": True,
                "repeat_saved_remaining": list(ids),
            }
        target = state.get("repeat_target_id")
        if target not in ids:
            if ids and source.shuffle:
                ordered = list(ids)
                _shuffle_groups([ordered], settings)
                target = ordered[0]
            else:
                target = ids[0]
        state["repeat_one"] = True
        saved = state.get("repeat_saved_remaining")
        if saved is None:
            saved = list(state.get("remaining") or ids)
        state["repeat_saved_remaining"] = [str(item) for item in saved]
        state["repeat_target_id"] = target
        state["started"] = bool(state.get("started"))
        db.set_json_setting(conn, _cycle_setting_key(source.key), state)
        return Choice(target, int(state.get("cycle") or 0), "ok")

    if source.rotation_item_id:
        if source.by_count:
            rotation = get_rotation(conn)
            item = conn.execute(
                "SELECT track_count FROM rotation_items WHERE id = ?",
                (source.rotation_item_id,),
            ).fetchone()
            quota = max(1, int((item["track_count"] if item is not None else 1) or 1))
            used = _played(conn, source.rotation_item_id) + _queued_for_item(
                conn, source.rotation_item_id
            )
            if used >= quota:
                # The quota boundary is counted by confirmed starts plus the
                # already prepared positions of this block. Never prefetch a
                # third/fourth track from a 1/2/N block; the cursor advances on
                # the real start of the boundary track, not on planning.
                return Choice(None, 0, "rotation_boundary")
        return _cycle_next(
            conn,
            source.key,
            ids,
            shuffle=source.shuffle,
            repeat="all" if source.by_count else "none",
            exclude_ids=exclude_ids,
            allow_duplicates=source.by_count,
            settings=settings,
        )

    repeat = source.repeat_mode
    return _cycle_next(
        conn,
        source.key,
        ids,
        shuffle=source.shuffle,
        repeat=repeat,
        exclude_ids=exclude_ids,
        allow_duplicates=False,
        settings=settings,
    )


# ---------------------------------------------------------------------------
# Queue rows
# ---------------------------------------------------------------------------


def future_positions(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT * FROM queue_positions WHERE state IN ('pending', 'prepared') ORDER BY seq ASC"
    ).fetchall()


def current_position(conn: sqlite3.Connection) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT * FROM queue_positions WHERE state = 'current' ORDER BY seq ASC LIMIT 1"
    ).fetchone()


def _renumber(conn: sqlite3.Connection) -> None:
    rows = conn.execute(
        "SELECT id FROM queue_positions WHERE state IN ('pending', 'prepared') "
        "ORDER BY seq ASC, created_at ASC, id ASC"
    ).fetchall()
    for index, row in enumerate(rows):
        conn.execute("UPDATE queue_positions SET seq = ? WHERE id = ?", (index, row["id"]))


def _queue_excluded_key(source_ref: str) -> str:
    return f"_queue_excluded:{source_ref}"


def excluded_tracks_for_ref(conn: sqlite3.Connection, source_ref: str) -> set[str]:
    values = db.get_json_setting(conn, _queue_excluded_key(source_ref), [])
    return {str(value) for value in values} if isinstance(values, list) else set()


def exclude_track_for_ref(conn: sqlite3.Connection, source_ref: str, track_id: str) -> None:
    values = excluded_tracks_for_ref(conn, source_ref)
    values.add(str(track_id))
    db.set_json_setting(conn, _queue_excluded_key(source_ref), sorted(values))


def clear_source_exclusions(conn: sqlite3.Connection, key: str) -> None:
    conn.execute(
        "DELETE FROM settings WHERE key LIKE ?", (f"_queue_excluded:{key}:%",)
    )


def _insert_position(
    conn: sqlite3.Connection,
    track_id: str,
    source_kind: str,
    source_ref: str,
    *,
    manual: bool,
    now: datetime,
    at_head: bool = False,
) -> str:
    position_id = uuid.uuid4().hex
    rows = conn.execute(
        "SELECT COALESCE(MAX(seq), -1) AS seq, COALESCE(MIN(seq), 0) AS first "
        "FROM queue_positions WHERE state IN ('pending', 'prepared')"
    ).fetchone()
    current_max = int(rows["seq"]) if rows["seq"] is not None else -1
    current_first = int(rows["first"]) if rows["first"] is not None else 0
    seq = current_first - 1 if at_head else current_max + 1
    conn.execute(
        "INSERT INTO queue_positions(id, track_id, source_kind, source_ref, manual, seq, state, "
        "created_at) VALUES(?, ?, ?, ?, ?, ?, 'pending', ?)",
        (
            position_id,
            track_id,
            source_kind,
            source_ref,
            1 if manual else 0,
            seq,
            to_iso(now),
        ),
    )
    _renumber(conn)
    bump_queue_revision(conn)
    return position_id


def _finalize_plan_if_started(conn: sqlite3.Connection) -> bool:
    """Promote a planned pass when the engine already started its first track.

    The callback normally does this, but a queue read/refill between the real
    start and the callback must still route new members to the started pass.
    """

    playback = conn.execute(
        "SELECT track_id, source_ref FROM playback_state WHERE singleton = 1"
    ).fetchone()
    if playback is None or not playback["source_ref"]:
        return False
    key = key_of(playback["source_ref"])
    cycle = _ref_cycle(playback["source_ref"])
    state = db.get_json_setting(conn, _cycle_setting_key(key), None)
    if not isinstance(state, dict) or not cycle:
        return False
    if not any(
        int(plan.get("cycle") or 0) == cycle for plan in _plan_list(state)
    ):
        return False
    _finalize_plan_state(
        conn, state, cycle, started_track_id=str(playback["track_id"])
    )
    db.set_json_setting(conn, _cycle_setting_key(key), state)
    return True


def _reconcile_pending_membership(
    conn: sqlite3.Connection, settings: Settings, now: datetime
) -> None:
    """Apply membership changes to both sides of an armed A -> B switch."""

    pending = pending_source(conn)
    target_id = str((pending or {}).get("playlist_id") or "")
    if target_id:
        target = _program_source_for_playlist(conn, target_id)
        if target is not None:
            _apply_source_signature(conn, target, settings)
    source = resolve_source(conn, now)
    if source is not None and source.playlist_id and source.playlist_id != target_id:
        _apply_source_signature(conn, source, settings)


@_locked
def ensure_queue(conn: sqlite3.Connection, settings: Settings, now: datetime) -> list[str]:
    """Fill future positions to ``queue_depth`` and keep the current source stable."""

    depth = max(1, db.get_int_setting(conn, "queue_depth", 6))
    _finalize_plan_if_started(conn)
    pending = pending_source(conn)
    if pending is not None and pending.get("head_position_id"):
        head_state = pending_head_state(conn)
        if head_state in ("pending", "prepared", "current"):
            # The transition queue is already prepared: its first automatic
            # position belongs to the new source. Keep it (and the manual order)
            # until the head actually starts; never refill from the old source.
            # Both playlists still accept membership changes in the meantime.
            _reconcile_pending_membership(conn, settings, now)
            conn.commit()
            return []
        # The prepared head disappeared (queue deletion, track/playlist
        # removal). If the target still has music, re-arm the same switch with
        # its next track; only a deleted/empty target cancels the intent.
        if not _rearm_pending_head(conn, settings, now):
            cancel_pending_source(conn)
        else:
            _reconcile_pending_membership(conn, settings, now)
            conn.commit()
            return []
    source = resolve_source(conn, now)
    if source is None:
        if conn.execute(
            "DELETE FROM queue_positions WHERE state IN ('pending', 'prepared') AND manual = 0"
        ).rowcount:
            bump_queue_revision(conn)
        _renumber(conn)
        conn.commit()
        return []
    _apply_source_signature(
        conn,
        source,
        settings,
    )
    future = future_positions(conn)
    planned_keys = {key_of(row["source_ref"]) for row in future if not row["manual"]}
    head = next(
        (
            row
            for row in future
            if not row["manual"] and row["state"] == "pending"
        ),
        None,
    )
    stale = head is not None and not _source_key_valid(
        conn, key_of(head["source_ref"]), now
    )
    override_head = parse_override_id(head["source_ref"]) if head is not None else None
    keep_override_head = bool(
        override_head
        and (active := active_override(conn)) is not None
        and str(active["id"]) == override_head
        and str(active["scope"] or "") == "one_track"
    )
    if planned_keys and (source.key not in planned_keys or stale) and not keep_override_head:
        dropped = [
            row
            for row in future
            if row["state"] in ("pending", "prepared") and not row["manual"]
        ]
        # Return the not-started positions to their own pass instead of
        # discarding the pass state. A source change (schedule/rotation/
        # override) must not reset the actual pass or its exclusions.
        _restore_positions_to_cycles(conn, dropped)
        if conn.execute(
            "DELETE FROM queue_positions WHERE state IN ('pending', 'prepared') AND manual = 0"
        ).rowcount:
            bump_queue_revision(conn)
        _renumber(conn)
        future = future_positions(conn)

    created: list[str] = []
    excluded_sources: set[str] = set()
    guard = 0
    while True:
        future = future_positions(conn)
        generated = [row for row in future if not row["manual"]]
        if len(generated) > depth:
            extras = [row for row in generated[depth:] if row["state"] == "pending"]
            if extras:
                _restore_positions_to_cycles(conn, extras)
                for row in extras:
                    conn.execute("DELETE FROM queue_positions WHERE id = ?", (row["id"],))
                _renumber(conn)
                bump_queue_revision(conn)
            break
        if len(generated) >= depth:
            break
        guard += 1
        if guard > depth * 4 + 8:
            break
        source = resolve_source(conn, now, excluded_sources)
        if source is None:
            break
        exclude_tracks = set()
        if source.repeat_mode != "one" and not source.by_count:
            exclude_tracks = {str(row["track_id"]) for row in future if not row["manual"]}
        choice = next_track(conn, source, now, exclude_tracks, settings)
        if choice.reason == "advanced":
            continue
        if choice.reason == "blocked":
            break
        if choice.reason in ("exhausted", "empty", "rotation_boundary") or not choice.track_id:
            if source.fallback_allowed:
                excluded_sources.add(source.key)
                continue
            break
        created.append(
            _insert_position(
                conn,
                choice.track_id,
                source.kind,
                source.ref(choice.cycle),
                manual=False,
                now=now,
            )
        )
    conn.commit()
    return created


@_locked
def enqueue_manual(
    conn: sqlite3.Connection,
    settings: Settings,
    track_id: str,
    mode: str,
    now: datetime,
) -> str:
    track = conn.execute(
        "SELECT * FROM tracks WHERE id = ? AND pending_delete = 0", (track_id,)
    ).fetchone()
    if track is None:
        raise ApiError(404, "track_not_found", "Трек не найден.")
    if mode not in ("play-now", "play-next", "queue"):
        raise ApiError(422, "invalid_mode", "Недопустимый способ добавления в очередь.")
    position_id = _insert_position(
        conn,
        track_id,
        "manual",
        f"manual:{mode}",
        manual=True,
        now=now,
        at_head=mode in ("play-now", "play-next"),
    )
    bump_state_revision(conn)
    conn.commit()
    return position_id


@_locked
def move_position(conn: sqlite3.Connection, position_id: str, move_to: int) -> None:
    row = conn.execute("SELECT * FROM queue_positions WHERE id = ?", (position_id,)).fetchone()
    if row is None:
        raise ApiError(404, "position_not_found", "Позиция очереди не найдена.")
    if row["state"] == "current":
        raise ApiError(
            409,
            "position_started",
            "Этот трек уже начал играть и не может быть перемещён.",
        )
    if row["state"] not in ("pending", "prepared"):
        raise ApiError(409, "position_started", "Позиция уже недоступна для изменения.")
    ordered = [
        str(item["id"])
        for item in conn.execute(
            "SELECT id FROM queue_positions WHERE state IN ('pending', 'prepared') "
            "ORDER BY seq ASC, created_at ASC, id ASC"
        ).fetchall()
    ]
    if position_id not in ordered:
        raise ApiError(404, "position_not_found", "Позиция очереди не найдена.")
    ordered.remove(position_id)
    target = max(0, min(int(move_to), len(ordered)))
    ordered.insert(target, position_id)
    for index, identifier in enumerate(ordered):
        conn.execute("UPDATE queue_positions SET seq = ? WHERE id = ?", (index, identifier))
    bump_state_revision(conn)
    bump_queue_revision(conn)
    conn.commit()


@_locked
def move_position_next(conn: sqlite3.Connection, position_id: str) -> None:
    row = conn.execute("SELECT * FROM queue_positions WHERE id = ?", (position_id,)).fetchone()
    if row is None:
        raise ApiError(404, "position_not_found", "Позиция очереди не найдена.")
    if row["state"] == "current":
        raise ApiError(
            409,
            "position_started",
            "Этот трек уже начал играть и не может быть перемещён.",
        )
    if row["state"] not in ("pending", "prepared"):
        raise ApiError(409, "position_started", "Позиция уже недоступна для изменения.")
    move_position(conn, position_id, 0)


def _rearm_pending_head(
    conn: sqlite3.Connection, settings: Settings, now: datetime
) -> bool:
    """Replace a deleted prepared head with the next track of the same target.

    Deleting the target *playlist* is still an explicit cancel. Deleting only
    the prepared head must not silently abandon the user's A -> B switch while B
    has other playable tracks.
    """

    pending = pending_source(conn)
    if pending is None:
        return False
    playlist_id = str(pending.get("playlist_id") or "")
    if not playlist_id or get_playlist(conn, playlist_id) is None:
        cancel_pending_source(conn)
        return False
    source = _program_source_for_playlist(conn, playlist_id)
    if source is None:
        cancel_pending_source(conn)
        return False
    choice = next_track(conn, source, now, set(), settings)
    if not choice.track_id:
        cancel_pending_source(conn)
        return False
    head_id = _insert_position(
        conn,
        choice.track_id,
        source.kind,
        source.ref(choice.cycle),
        manual=False,
        now=now,
        at_head=True,
    )
    _place_first_automatic_before_manual(conn)
    set_pending_source(
        conn,
        playlist_id,
        str(pending.get("mode") or "playlist"),
        now,
        head_id,
        operation_id=(
            str(pending.get("operation_id") or "") or None
        ),
    )
    conn.commit()
    return True


@_locked
def delete_position(conn: sqlite3.Connection, settings: Settings, position_id: str) -> None:
    row = conn.execute("SELECT * FROM queue_positions WHERE id = ?", (position_id,)).fetchone()
    if pending_head_position_id(conn) == position_id and (
        row is None or row["state"] in ("pending", "prepared")
    ):
        # Removing the prepared head does not delete the target playlist. Re-arm
        # the switch with the next track of the same target; only a deleted or
        # exhausted target cancels it.
        now = utcnow()
        if row is not None and not row["manual"] and key_of(row["source_ref"]):
            exclude_track_for_ref(conn, str(row["source_ref"]), str(row["track_id"]))
        if row is not None:
            conn.execute("DELETE FROM queue_positions WHERE id = ?", (position_id,))
            _renumber(conn)
            bump_queue_revision(conn)
        if not _rearm_pending_head(conn, settings, now):
            bump_state_revision(conn)
        return
    if row is None:
        raise ApiError(404, "position_not_found", "Позиция очереди не найдена.")
    if row["state"] == "current":
        raise ApiError(
            409,
            "position_started",
            "Этот трек уже начал играть и не может быть убран из текущего прохода.",
        )
    if row["state"] not in ("pending", "prepared"):
        raise ApiError(409, "position_started", "Позиция уже недоступна для удаления.")
    if not row["manual"] and key_of(row["source_ref"]):
        exclude_track_for_ref(conn, str(row["source_ref"]), str(row["track_id"]))
    conn.execute("DELETE FROM queue_positions WHERE id = ?", (position_id,))
    _renumber(conn)
    bump_state_revision(conn)
    bump_queue_revision(conn)
    conn.commit()
    # The runtime symlink is released only after a confirmed sync.


@_locked
def shuffle_pending(conn: sqlite3.Connection, settings: Settings | None = None) -> int:
    """Shuffle only the current actual pass's automatic future positions.

    Manual positions keep their order. Planned next-pass positions are not part
    of the current pass and stay where they are, so a one-off shuffle cannot
    move a replay ahead of the actual remainder. No pass boundary is changed.
    """

    future = future_positions(conn)
    if not future:
        return 0
    key = ""
    cycle = 0
    playback = conn.execute(
        "SELECT source_ref FROM playback_state WHERE singleton = 1"
    ).fetchone()
    if playback is not None and playback["source_ref"]:
        key = key_of(playback["source_ref"])
        cycle = _ref_cycle(playback["source_ref"])
    if not key:
        first = next((row for row in future if not row["manual"]), None)
        if first is not None:
            key = key_of(first["source_ref"])
            state = db.get_json_setting(conn, _cycle_setting_key(key), None)
            if isinstance(state, dict):
                cycle = int(state.get("cycle") or 0)
            else:
                cycle = _ref_cycle(first["source_ref"])
    if not key or not cycle:
        return 0
    indexes = [
        index
        for index, row in enumerate(future)
        if not row["manual"]
        and key_of(row["source_ref"]) == key
        and _ref_cycle(row["source_ref"]) == cycle
    ]
    if len(indexes) < 2:
        return 0
    identifiers = [str(future[index]["id"]) for index in indexes]
    randomness.shuffle_many([identifiers], settings, local_factory=random.SystemRandom)
    ordered = [str(row["id"]) for row in future]
    for index, identifier in zip(indexes, identifiers):
        ordered[index] = identifier
    for index, identifier in enumerate(ordered):
        conn.execute("UPDATE queue_positions SET seq = ? WHERE id = ?", (index, identifier))
    bump_state_revision(conn)
    bump_queue_revision(conn)
    conn.commit()
    return len(identifiers)


@_locked
def clear_manual(conn: sqlite3.Connection) -> int:
    cursor = conn.execute(
        "DELETE FROM queue_positions WHERE state IN ('pending', 'prepared') AND manual = 1"
    )
    _renumber(conn)
    bump_state_revision(conn)
    if cursor.rowcount:
        bump_queue_revision(conn)
    conn.commit()
    return cursor.rowcount or 0


# ---------------------------------------------------------------------------
# Engine sync
# ---------------------------------------------------------------------------


def build_engine_lines(conn: sqlite3.Connection, settings: Settings) -> list[str]:
    """Prepare symlinks and return ``<position_id>\\t<absolute link path>`` lines."""

    from .util import ensure_queue_link

    lines: list[str] = []
    for row in future_positions(conn)[:ENGINE_PREFETCH]:
        track = conn.execute(
            "SELECT * FROM tracks WHERE id = ? AND pending_delete = 0", (row["track_id"],)
        ).fetchone()
        if track is None:
            continue
        try:
            path = media.resolve_track_path(settings, track)
        except ApiError:
            continue
        if not path.exists():
            continue
        link = ensure_queue_link(settings, str(row["id"]), path)
        lines.append(f"{row['id']}\t{link}")
    return lines


def _track_version(track: sqlite3.Row | None) -> tuple[str, str, str, str, str, str]:
    """Stable identity of the concrete audio version, not just the track id."""

    if track is None:
        return ("", "", "", "", "", "")
    # ``updated_at`` is deliberately excluded: editing tags or a cover updates
    # it without changing the audio, and must not recreate request.queue.
    return (
        str(track["id"] or ""),
        str(track["sha256"] or ""),
        str(int(track["size"] or 0)),
        str(track["replaced_at"] or ""),
        str(track["path"] or ""),
        str(int(track["pending_delete"] or 0)),
    )


def prepared_signature(
    conn: sqlite3.Connection, instance: str | None = None
) -> tuple[tuple[str, ...], ...]:
    """Ordered prepared window: position, audio version and engine instance.

    The concrete version fields make a replacement, a changed file row or a new
    engine process a real difference. An unchanged signature means the engine
    already holds exactly this window and must not receive ``set_queue`` again.
    """

    if instance is None:
        instance = db.get_setting(conn, "_engine_instance") or ""
    entries: list[tuple[str, ...]] = []
    for row in future_positions(conn)[:ENGINE_PREFETCH]:
        track = conn.execute(
            "SELECT * FROM tracks WHERE id = ?", (row["track_id"],)
        ).fetchone()
        entries.append(
            (
                str(row["id"]),
                str(row["track_id"]),
                *_track_version(track),
                str(instance or ""),
            )
        )
    return tuple(entries)


def _normalized_signature(value) -> tuple[tuple[str, ...], ...]:
    try:
        return tuple(tuple(str(part) for part in entry) for entry in value or ())
    except TypeError:
        return ()


def _load_correlations(conn: sqlite3.Connection) -> dict[str, dict]:
    data = db.get_json_setting(conn, ENGINE_CORRELATION_KEY, {})
    if not isinstance(data, dict):
        return {}
    return {str(key): value for key, value in data.items() if isinstance(value, dict)}


def _engine_held_ids(conn: sqlite3.Connection) -> set[str]:
    """Positions the current engine window can still start.

    The engine only ever receives the prefetch window, so those positions plus
    the last confirmed window and the ACKed prepared rows are exactly the
    requests it really holds. Anything else is a released/orphaned request.
    """

    held = {str(row["id"]) for row in future_positions(conn)[:ENGINE_PREFETCH]}
    applied = _persisted_applied(conn)
    if applied is not None:
        held.update(str(item) for item in applied.get("ids") or [])
    held.update(_prepared_ids(conn))
    return held


def _correlation_is_live(
    conn: sqlite3.Connection,
    identifier: str,
    entry: dict,
    current_instance: str,
    now: datetime,
    held: set[str] | None = None,
) -> bool:
    """Whether the callback for this record can still confirm a real start.

    A record is dead once the engine cannot report that start anymore: another
    engine process owns the air, the start already happened (history exists), or
    the request was released and the callback lifetime has passed.
    """

    if _instance_mismatch(entry, current_instance):
        return False
    if conn.execute(
        "SELECT 1 FROM history WHERE position_id = ? LIMIT 1", (identifier,)
    ).fetchone():
        return False
    row = conn.execute(
        "SELECT state FROM queue_positions WHERE id = ?", (identifier,)
    ).fetchone()
    if row is not None:
        return str(row["state"]) != "current"
    if held is None:
        held = _engine_held_ids(conn)
    if identifier in held:
        return True
    # Released without being started: the callback may still be in flight, but
    # only within the callback lifetime. This keeps orphaned records bounded.
    return _correlation_is_bounded(entry, now)


def _store_correlations(
    conn: sqlite3.Connection, data: dict[str, dict], now: datetime
) -> None:
    """Persist correlations, pruning only records that can no longer matter.

    The TTL is the callback lifetime, so an older record is unusable whatever it
    describes. The size bound is separate: a live record (its start callback can
    still arrive) is never evicted by the fixed limit, while completed or
    orphaned records stay bounded. A live set is naturally bounded by the queue
    and the engine window; the hard cap only guards against pathological growth.
    """

    current_instance = db.get_setting(conn, "_engine_instance") or ""
    live: list[tuple[str, dict]] = []
    dead: list[tuple[str, dict]] = []
    held = _engine_held_ids(conn)
    for identifier, entry in data.items():
        prepared = parse_iso(entry.get("prepared_at"))
        if prepared is None:
            continue
        # The age bound is one-sided: a clock correction can make the stored
        # preparation time look briefly "future", but that record is still
        # bounded and must remain usable by the callback.
        if (now - prepared).total_seconds() > ENGINE_CORRELATION_TTL_SECONDS:
            continue
        if _correlation_is_live(
            conn, str(identifier), entry, current_instance, now, held
        ):
            live.append((str(identifier), entry))
        else:
            dead.append((str(identifier), entry))
    live.sort(key=lambda item: str(item[1].get("prepared_at") or ""))
    dead.sort(key=lambda item: str(item[1].get("prepared_at") or ""))
    kept = live[-ENGINE_CORRELATION_LIVE_LIMIT:] + dead[-ENGINE_CORRELATION_LIMIT:]
    db.set_json_setting(conn, ENGINE_CORRELATION_KEY, dict(kept))


def _correlation_entries(conn: sqlite3.Connection) -> dict[str, dict]:
    """Capture the prepared window as correlation entries.

    Taken from the exact snapshot that was handed to the engine, so an ACK that
    arrives after the desired queue changed can still be mapped to the positions
    the engine really accepted (and to their audio version).
    """

    entries: dict[str, dict] = {}
    for row in future_positions(conn)[:ENGINE_PREFETCH]:
        identifier = str(row["id"])
        track = conn.execute(
            "SELECT * FROM tracks WHERE id = ?", (row["track_id"],)
        ).fetchone()
        entries[identifier] = {
            "position_id": identifier,
            "track_id": str(row["track_id"]),
            "source_kind": str(row["source_kind"] or ""),
            "source_ref": str(row["source_ref"] or ""),
            "manual": bool(row["manual"]),
            "seq": int(row["seq"] or 0),
            "version": list(_track_version(track)),
            "duration": (
                float(track["duration"])
                if track is not None and track["duration"] is not None
                else None
            ),
            "title": track["title"] if track is not None else None,
            "artist": track["artist"] if track is not None else None,
            "album": track["album"] if track is not None else None,
        }
    return entries


def _record_correlations(
    conn: sqlite3.Connection,
    instance: str,
    now: datetime,
    entries: dict[str, dict],
    accepted_ids: list[str],
) -> None:
    """Persist engine-accepted positions, bound to the engine instance."""

    accepted = set(accepted_ids)
    if not accepted:
        return
    data = _load_correlations(conn)
    for identifier in accepted:
        entry = entries.get(str(identifier))
        if entry is None:
            # Only positions from the snapshot handed to the engine can be
            # recorded; an id that never left this backend is not trusted.
            continue
        data[str(identifier)] = {
            **entry,
            "instance": str(instance or ""),
            "prepared_at": to_iso(now) or "",
        }
    _store_correlations(conn, data, now)


def _record_prepared_correlations(
    conn: sqlite3.Connection,
    instance: str,
    now: datetime,
    accepted_ids: list[str],
) -> None:
    """Persist the positions actually accepted by the engine for callbacks.

    This is deliberately the engine's accepted set, not the desired queue: an
    unaccepted request can never produce a real start and must not be recovered.
    """

    if not accepted_ids:
        return
    _record_correlations(
        conn, instance, now, _correlation_entries(conn), accepted_ids
    )


def _drop_correlation(conn: sqlite3.Connection, position_id: str, now: datetime) -> None:
    data = _load_correlations(conn)
    if data.pop(str(position_id), None) is None:
        return
    _store_correlations(conn, data, now)


def _instance_mismatch(correlation: dict, current_instance: str) -> bool:
    recorded = str(correlation.get("instance") or "")
    current = str(current_instance or "")
    return bool(recorded and current and recorded != current)


def _correlation_is_bounded(correlation: dict, now: datetime) -> bool:
    prepared = parse_iso(correlation.get("prepared_at"))
    if prepared is None:
        return False
    # One-sided bound: a clock correction may place the stored preparation
    # slightly in the future, but the record is still bounded and safe. Only an
    # age beyond the callback lifetime is rejected.
    return (now - prepared).total_seconds() <= ENGINE_CORRELATION_TTL_SECONDS


def position_recoverable_by_correlation(
    conn: sqlite3.Connection, position_id: str, now: datetime | None = None
) -> bool:
    """Whether a missing position has a bounded correlation record to handle.

    This is the callback *gate*, not the recovery decision. A bounded record
    from an older engine instance also passes: ``handle_track_start`` classifies
    it as ``stale`` (and must not turn it into a retryable 503). Truly unknown,
    expired or already-historical positions return False. The helper is
    read-only; the real handler still revalidates instance/timestamp and commits
    idempotently.
    """

    from .util import utcnow

    now = now or utcnow()
    identifier = str(position_id)
    if not identifier:
        return False
    if conn.execute(
        "SELECT 1 FROM queue_positions WHERE id = ?", (identifier,)
    ).fetchone():
        return False
    correlation = _load_correlations(conn).get(identifier)
    if correlation is None:
        return False
    if str(correlation.get("position_id") or "") != identifier:
        return False
    if not str(correlation.get("track_id") or ""):
        return False
    if not _correlation_is_bounded(correlation, now):
        return False
    if conn.execute(
        "SELECT 1 FROM history WHERE position_id = ? LIMIT 1", (identifier,)
    ).fetchone():
        return False
    return True


def _prepared_links_present(
    conn: sqlite3.Connection, settings: Settings
) -> bool:
    """A confirmed window is only reusable while its runtime links exist."""

    for row in future_positions(conn)[:ENGINE_PREFETCH]:
        if not (Path(settings.queue_link_dir) / f"{row['id']}.mp3").exists():
            return False
    return True


def _cleanup_stale_links(settings: Settings, keep_ids: list[str]) -> None:
    link_dir = Path(settings.queue_link_dir)
    if not link_dir.exists():
        return
    keep = set(keep_ids)
    for entry in link_dir.glob("*.mp3"):
        if entry.stem in keep:
            continue
        try:
            entry.unlink()
        except OSError:
            continue


@_locked
def _drop_unplayable_positions(conn: sqlite3.Connection, settings: Settings) -> int:
    """Remove queued positions whose track row or file no longer exists."""

    removed = 0
    for row in future_positions(conn):
        track = conn.execute("SELECT * FROM tracks WHERE id = ?", (row["track_id"],)).fetchone()
        playable = False
        if track is not None and not track["pending_delete"]:
            try:
                playable = media.resolve_track_path(settings, track).exists()
            except ApiError:
                playable = False
        if playable:
            continue
        conn.execute("DELETE FROM queue_positions WHERE id = ?", (row["id"],))
        removed += 1
        _warn_once(
            conn,
            f"missing:{row['track_id']}",
            "Файл трека недоступен, позиция удалена из очереди",
            {"position_id": row["id"], "track_id": row["track_id"]},
        )
    if removed:
        bump_queue_revision(conn)
        _renumber(conn)
    return removed


def _parse_sync_reply(
    reply: str, expected_ids: list[str]
) -> tuple[dict[str, str] | None, list[str], str | None]:
    """Parse the per-position ``OK / ok <id> / fail <id> [/ END]`` reply.

    A reply is only trusted when it names exactly the ids from this snapshot,
    each at most once. Duplicate, foreign or malformed lines reject the whole
    reply: they could otherwise hide a missing/failed position behind a forged
    extra line. The real engine script terminates with socket close, so END is
    accepted but not required.
    """

    lines = [line.strip() for line in str(reply or "").splitlines() if line.strip()]
    if not lines:
        return None, list(expected_ids), "missing_reply"
    # The current engine replies exactly ``OK`` followed by per-position status
    # lines. A legacy ``OK <resolved> <failed>`` summary cannot prove which ids
    # were accepted and is therefore not a confirmation.
    if lines[0].upper() != "OK":
        return None, list(expected_ids), "bad_header"
    body = lines[1:]
    if "END" in body:
        index = body.index("END")
        if any(body[index + 1 :]):
            return None, list(expected_ids), "data_after_end"
        body = body[:index]
    expected = set(expected_ids)
    statuses: dict[str, str] = {}
    for line in body:
        parts = line.split(maxsplit=1)
        if len(parts) != 2 or parts[0].lower() not in ("ok", "fail"):
            return None, list(expected_ids), "malformed"
        identifier = parts[1].strip()
        if identifier not in expected:
            return None, list(expected_ids), "foreign"
        if identifier in statuses:
            return None, list(expected_ids), "duplicate"
        statuses[identifier] = parts[0].lower()
    missing = [identifier for identifier in expected_ids if identifier not in statuses]
    return statuses, missing, None


def _classify_sync(report: dict, expected_ids: list[str]) -> dict:
    statuses, missing, error = _parse_sync_reply(str(report.get("reply") or ""), expected_ids)
    if error is not None or statuses is None:
        return {
            "kind": "unconfirmed",
            "error": error or "malformed",
            "statuses": {},
            "accepted": [],
            "rejected": [],
            "missing": list(expected_ids),
        }
    accepted = [identifier for identifier in expected_ids if statuses.get(identifier) == "ok"]
    rejected = [identifier for identifier in expected_ids if statuses.get(identifier) == "fail"]
    full = not missing and len(accepted) == len(expected_ids)
    if full and expected_ids and statuses.get(expected_ids[0]) != "ok":
        # The required new head is never inferred from a neighbouring track.
        full = False
    return {
        "kind": "full" if full else ("partial" if accepted else "failed"),
        "error": None,
        "statuses": statuses,
        "accepted": accepted,
        "rejected": rejected,
        "missing": missing,
    }


def _persisted_applied(conn: sqlite3.Connection) -> dict | None:
    raw = db.get_json_setting(conn, ENGINE_APPLIED_KEY, None)
    return raw if isinstance(raw, dict) else None


def _persisted_signature_matches(
    conn: sqlite3.Connection, signature: tuple[tuple[str, ...], ...]
) -> bool:
    raw = _persisted_applied(conn)
    if raw is None:
        return False
    return _normalized_signature(raw.get("signature")) == signature


def _confirmed_signature(
    conn: sqlite3.Connection, sync_state: dict | None
) -> tuple[tuple[str, ...], ...] | None:
    """Return the last confirmed window, or None when no confirmation exists.

    ``sync_state`` is the in-process fast path. After a backend-only restart it
    is empty, so the persisted ``_engine_applied`` record is used instead: the
    same healthy engine already holds that exact window, and a second
    ``set_queue`` is not needed. A failed/partial attempt invalidates both.
    """

    if sync_state is None or sync_state.get("failed"):
        return None
    if "signature" in sync_state:
        return _normalized_signature(sync_state.get("signature"))
    raw = _persisted_applied(conn)
    if raw is None:
        return None
    return _normalized_signature(raw.get("signature"))


def _confirm_applied_revision(
    conn: sqlite3.Connection, sync_state: dict | None
) -> int:
    """Confirm the current revision for an engine window that is already there.

    Equal signatures mean the engine holds exactly the same positions with the
    same audio versions in the same process, so no ``set_queue`` is needed. A
    logical change that did not alter the live window (a far remainder, a
    playlist fact) is therefore already effective: reporting it as unapplied
    would keep consumers that compare ``applied_revision`` with
    ``state_revision`` waiting forever.
    """

    applied = state_revision(conn)
    db.set_setting(conn, "applied_revision", str(applied))
    raw = _persisted_applied(conn)
    if raw is not None:
        raw["revision"] = applied
        db.set_json_setting(conn, ENGINE_APPLIED_KEY, raw)
    if sync_state is not None:
        sync_state["applied_revision"] = applied
    return applied


def _mark_prepared(conn: sqlite3.Connection, identifiers: list[str]) -> None:
    if not identifiers:
        return
    placeholders = ",".join("?" for _ in identifiers)
    conn.execute(
        f"UPDATE queue_positions SET state = 'prepared' WHERE id IN ({placeholders})",
        list(identifiers),
    )


def _prepared_ids(conn: sqlite3.Connection) -> set[str]:
    return {
        str(row["id"])
        for row in conn.execute(
            "SELECT id FROM queue_positions WHERE state = 'prepared'"
        ).fetchall()
    }


def _replace_prepared(
    conn: sqlite3.Connection, identifiers: list[str]
) -> bool:
    """Apply the ACK's prepared set and bump the queue fact revision on change.

    Prepared rows are the applied queue, not a programming-intent change:
    ``queue_revision`` is the appropriate fact revision. ``state_revision`` is
    left alone so an ACK cannot invalidate an armed immediate transition that
    waits for a *program* change. A no-op ACK (the same prepared rows, e.g. a
    forced resend of an unchanged confirmed window) inflates neither.
    """

    before = _prepared_ids(conn)
    conn.execute("UPDATE queue_positions SET state = 'pending' WHERE state = 'prepared'")
    _mark_prepared(conn, identifiers)
    after = _prepared_ids(conn)
    if before == after:
        return False
    bump_queue_revision(conn)
    return True


def _record_sync_failure(
    conn: sqlite3.Connection,
    now: datetime,
    message: str,
    detail: dict | None,
) -> None:
    db.set_setting(conn, "_engine_sync_error", to_iso(now) or "")
    active_id = playback_operations.active_operation_id(conn)
    if active_id:
        db.set_setting(conn, "_engine_sync_error_operation_id", active_id)
    else:
        db.delete_setting(conn, "_engine_sync_error_operation_id")
    db.delete_setting(conn, ENGINE_APPLIED_KEY)
    if db.get_setting(conn, "_sync_warned") != "1":
        db.set_setting(conn, "_sync_warned", "1")
        db.log_event(conn, "warning", "engine", message, detail, at=to_iso(now))


def _apply_full_confirmation(
    conn: sqlite3.Connection,
    settings: Settings,
    now: datetime,
    instance: str,
    signature: tuple[tuple[str, ...], ...],
    expected_ids: list[str],
    sync_state: dict | None,
) -> None:
    _replace_prepared(conn, expected_ids)
    current = current_position(conn)
    keep_ids = expected_ids + ([str(current["id"])] if current is not None else [])
    _cleanup_stale_links(settings, keep_ids)
    _record_prepared_correlations(conn, instance, now, expected_ids)
    # The ACK may itself have changed the prepared set; applied_revision must
    # name the revision that includes that confirmed transition.
    applied_revision = state_revision(conn)
    db.set_setting(conn, "applied_revision", str(applied_revision))
    db.set_json_setting(
        conn,
        ENGINE_APPLIED_KEY,
        {
            "instance": instance,
            "revision": applied_revision,
            "ids": list(expected_ids),
            "signature": [list(entry) for entry in signature],
        },
    )
    active_id = playback_operations.active_operation_id(conn)
    playback_operations.clear_errors_for_operation(conn, active_id)
    db.set_setting(conn, "_engine_start_synced", "1")
    if sync_state is not None:
        sync_state["signature"] = signature
        sync_state["instance"] = instance
        sync_state["failed"] = False
        sync_state["applied_revision"] = applied_revision
        sync_state.pop("at", None)
        sync_state.pop("last_sync", None)
    if db.get_setting(conn, "_sync_warned") == "1":
        db.delete_setting(conn, "_sync_warned")
        db.log_event(
            conn, "info", "engine", "Синхронизация очереди с движком восстановлена", None
        )


def _apply_incomplete_confirmation(
    conn: sqlite3.Connection,
    now: datetime,
    instance: str,
    signature: tuple[tuple[str, ...], ...],
    expected_ids: list[str],
    result: dict,
    sync_state: dict | None,
) -> None:
    accepted = list(result.get("accepted") or [])
    _replace_prepared(conn, accepted)
    _record_prepared_correlations(conn, instance, now, accepted)
    if result.get("kind") == "partial":
        message = "Движок не подготовил часть очереди"
        detail = {
            "failed": sorted(result.get("rejected") or []),
            "missing": sorted(result.get("missing") or []),
            "positions": expected_ids,
        }
    else:
        message = "Движок недоступен, очередь сохранена и будет синхронизирована позже"
        detail = {
            "reason": result.get("error") or result.get("kind"),
            "positions": expected_ids,
        }
    _record_sync_failure(conn, now, message, detail)
    if sync_state is not None:
        sync_state["failed"] = True
        sync_state["last_sync"] = result.get("kind")
        sync_state.pop("signature", None)
        sync_state.pop("instance", None)
        sync_state.pop("at", None)


def _call_engine_sync(engine, expected_ids: list[str]) -> dict:
    if hasattr(engine, "sync_report"):
        try:
            try:
                return dict(engine.sync_report(expected_ids) or {})
            except TypeError:
                return dict(engine.sync_report() or {})
        except Exception as exc:  # noqa: BLE001 - a broken client is a failed sync
            LOGGER.warning(
                "engine sync report failed: %s",
                type(exc).__name__,
            )
            # Never propagate exception strings (paths/secrets) into sync
            # state, events or the admin API.
            return {"ok": False, "reply": "", "error": "engine_unavailable"}
    # A legacy engine object only returns a generic boolean. That cannot prove
    # which positions were accepted, so it is only enough for an empty window.
    ok = bool(engine and engine.sync())
    reply = "OK" if ok and not expected_ids else ""
    return {"ok": ok, "reply": reply, "resolved": None, "failed": None}


def sync_engine(
    conn: sqlite3.Connection,
    settings: Settings,
    engine,
    *,
    now: datetime | None = None,
    force: bool = False,
    sync_state: dict | None = None,
) -> bool:
    """Apply the prepared window to the engine and require a full ACK.

    Phase 1 (``QUEUE_LOCK``) takes the snapshot, writes the engine file and
    commits. The socket call runs without ``QUEUE_LOCK`` and without an open
    SQLite write transaction, so a slow engine cannot block the callback, skip
    or queue edits. Phase 3 re-acquires ``QUEUE_LOCK`` and revalidates the
    revision, engine instance and prepared signature before applying anything;
    a stale ACK is never applied. A stale ACK still proves which positions the
    engine accepted, so those are recorded for the later start callback without
    confirming the new revision.
    """

    from .util import atomic_write_text, utcnow

    now = now or utcnow()
    with SYNC_LOCK:
        # -- Phase 1: snapshot and prepare, under the queue lock -------------
        with QUEUE_LOCK:
            removed = _drop_unplayable_positions(conn, settings)
            instance = db.get_setting(conn, "_engine_instance") or ""
            signature = prepared_signature(conn, instance)
            if (
                not force
                and not removed
                and not db.get_setting(conn, "_engine_sync_error")
                and _prepared_links_present(conn, settings)
            ):
                confirmed = _confirmed_signature(conn, sync_state)
                if confirmed is not None and confirmed == _normalized_signature(signature):
                    # This exact prepared window is already confirmed. Do not
                    # call set_queue again regardless of elapsed time.
                    _confirm_applied_revision(conn, sync_state)
                    conn.commit()
                    return True
            lines = build_engine_lines(conn, settings)
            expected_ids = [line.split("\t", 1)[0] for line in lines]
            # The correlation snapshot describes exactly this window. It is
            # taken here so an ACK that arrives after the desired queue changed
            # can still be mapped to the positions the engine really accepted.
            snapshot_correlations = _correlation_entries(conn)
            content = "\n".join(lines)
            if content:
                content += "\n"
            diagnostic = source_diagnostic(conn, now)
            source = diagnostic.get("source")
            playable_source = bool(
                source is not None
                and diagnostic.get("reason") is None
                and playlist_track_ids(conn, source.playlist_id)
            )
            if not lines and playable_source:
                db.set_setting(conn, "_engine_sync_error", to_iso(now) or "")
                active_id = playback_operations.active_operation_id(conn)
                if active_id:
                    db.set_setting(conn, "_engine_sync_error_operation_id", active_id)
                db.log_event(
                    conn,
                    "error",
                    "engine",
                    "Пустая синхронизация при наличии источника отклонена",
                    None,
                )
                if sync_state is not None:
                    sync_state["failed"] = True
                    sync_state.pop("signature", None)
                    sync_state.pop("at", None)
                conn.commit()
                return False
            try:
                settings.ensure_directories()
                atomic_write_text(settings.engine_queue_file, content)
            except OSError:
                db.log_event(
                    conn, "error", "engine", "Не удалось записать файл очереди движка", None
                )
                if sync_state is not None:
                    sync_state["failed"] = True
                    sync_state.pop("signature", None)
                    sync_state.pop("at", None)
                conn.commit()
                return False
            revision = state_revision(conn)
            # Flush before external I/O: no SQLite write transaction may span
            # the socket call.
            conn.commit()

        # -- Phase 2: engine I/O outside every queue lock --------------------
        report = _call_engine_sync(engine, expected_ids)
        result = _classify_sync(report, expected_ids)

        # -- Phase 3: revalidate and apply, under the queue lock -------------
        with QUEUE_LOCK:
            current_instance = db.get_setting(conn, "_engine_instance") or ""
            current_signature = prepared_signature(conn, current_instance)
            current_revision = state_revision(conn)
            if (
                current_revision != revision
                or current_instance != instance
                or current_signature != signature
            ):
                db.log_event(
                    conn,
                    "info",
                    "engine",
                    "Устаревшее подтверждение синхронизации проигнорировано",
                    {
                        "revision": revision,
                        "current": current_revision,
                        "instance": instance,
                        "current_instance": current_instance,
                    },
                )
                if result.get("kind") != "full":
                    # The failed ACK described exactly the window we still have;
                    # do not let an old success mask it.
                    if _persisted_signature_matches(
                        conn, _normalized_signature(signature)
                    ) or (
                        sync_state is not None
                        and _normalized_signature(sync_state.get("signature"))
                        == _normalized_signature(signature)
                    ):
                        _record_sync_failure(
                            conn,
                            now,
                            "Движок недоступен, очередь сохранена и будет "
                            "синхронизирована позже",
                            {"reason": "stale_ack", "positions": expected_ids},
                        )
                        if sync_state is not None:
                            sync_state["failed"] = True
                            sync_state.pop("signature", None)
                            sync_state.pop("instance", None)
                accepted = list(result.get("accepted") or [])
                if accepted:
                    # The stale ACK never confirms the new revision, but the
                    # engine really accepted these positions and will report
                    # their start. Keep that fact (bound to the instance and to
                    # the audio version of the snapshot) so the callback is
                    # handled consistently instead of as an unknown position.
                    _record_correlations(
                        conn, instance, now, snapshot_correlations, accepted
                    )
                conn.commit()
                return False
            if result.get("kind") == "full":
                _apply_full_confirmation(
                    conn,
                    settings,
                    now,
                    instance,
                    signature,
                    expected_ids,
                    sync_state,
                )
                conn.commit()
                return True
            _apply_incomplete_confirmation(
                conn,
                now,
                instance,
                signature,
                expected_ids,
                result,
                sync_state,
            )
            conn.commit()
            return False


# ---------------------------------------------------------------------------
# Track start callback
# ---------------------------------------------------------------------------


def _restore_position_from_correlation(
    conn: sqlite3.Connection, correlation: dict
) -> sqlite3.Row | None:
    """Re-create the row of a position the engine itself accepted before it was
    removed from the desired queue. Only a recorded engine-accepted position can
    reach this path; an arbitrary callback still stays ``unknown``."""

    identifier = str(correlation.get("position_id") or "")
    track_id = str(correlation.get("track_id") or "")
    if not identifier or not track_id:
        return None
    conn.execute(
        "INSERT INTO queue_positions(id, track_id, source_kind, source_ref, manual, "
        "seq, state, created_at, started_at, engine_ref) "
        "VALUES(?, ?, ?, ?, ?, ?, 'pending', ?, NULL, NULL) "
        "ON CONFLICT(id) DO NOTHING",
        (
            identifier,
            track_id,
            str(correlation.get("source_kind") or "manual"),
            correlation.get("source_ref") or None,
            1 if correlation.get("manual") else 0,
            int(correlation.get("seq") or 0),
            correlation.get("prepared_at") or None,
        ),
    )
    return conn.execute(
        "SELECT * FROM queue_positions WHERE id = ?", (identifier,)
    ).fetchone()


def _snapshot_duration_for_start(
    track: sqlite3.Row | None, correlation: dict | None
) -> float | None:
    if correlation is not None and (
        track is None
        or str(correlation.get("track_id") or "") == str(track["id"])
    ):
        value = correlation.get("duration")
        try:
            return float(value) if value is not None else None
        except (TypeError, ValueError):
            pass
    if track is not None and track["duration"] is not None:
        return float(track["duration"])
    return None


@_locked
def handle_track_start(
    conn: sqlite3.Connection,
    settings: Settings,
    position_id: str,
    started_at: datetime,
    now: datetime,
) -> dict:
    current_instance = db.get_setting(conn, "_engine_instance") or ""
    correlation = _load_correlations(conn).get(str(position_id))
    if correlation is not None and _instance_mismatch(correlation, current_instance):
        # A callback from a previous engine process must not change the current
        # air state or create history. The engine lane reports retryable status
        # for genuinely unknown positions; a known-but-old instance is rejected.
        db.log_event(
            conn,
            "warning",
            "engine",
            "Устаревшее событие старого экземпляра движка отклонено",
            {
                "position_id": position_id,
                "instance": correlation.get("instance"),
                "current_instance": current_instance,
            },
        )
        conn.commit()
        return {"status": "stale", "track_id": correlation.get("track_id")}

    stamp = to_iso(started_at)
    previous = conn.execute("SELECT * FROM playback_state WHERE singleton = 1").fetchone()
    previous_started = parse_iso(previous["started_at"]) if previous is not None else None
    position = conn.execute(
        "SELECT * FROM queue_positions WHERE id = ?", (position_id,)
    ).fetchone()
    recovered = False
    if position is None:
        # A replayed event for an instance that already produced history is a
        # duplicate, never a new invented history row.
        if conn.execute(
            "SELECT 1 FROM history WHERE position_id = ? LIMIT 1", (position_id,)
        ).fetchone():
            conn.commit()
            return {
                "status": "duplicate",
                "track_id": correlation.get("track_id") if correlation else None,
            }
        if correlation is None or not position_recoverable_by_correlation(
            conn, position_id, now
        ):
            # Unknown stays retryable for the engine/API-internal lane; it does
            # not invent a current track or a history row. This also rejects an
            # expired/mismatched correlation instead of recovering stale state.
            db.log_event(
                conn,
                "warning",
                "engine",
                "Движок сообщил о неизвестной позиции",
                {"position_id": position_id},
            )
            conn.commit()
            return {"status": "unknown", "track_id": None}
        if previous_started is not None and started_at < previous_started:
            return {"status": "stale", "track_id": correlation.get("track_id")}
        position = _restore_position_from_correlation(conn, correlation)
        if position is None:
            db.log_event(
                conn,
                "warning",
                "engine",
                "Движок сообщил о неизвестной позиции",
                {"position_id": position_id},
            )
            conn.commit()
            return {"status": "unknown", "track_id": None}
        recovered = True
    else:
        if previous is not None and previous["position_id"] == position_id:
            if previous_started is not None and started_at < previous_started:
                return {"status": "stale", "track_id": position["track_id"]}
            return {"status": "duplicate", "track_id": position["track_id"]}
        if previous_started is not None and started_at < previous_started:
            return {"status": "stale", "track_id": position["track_id"]}
    if position["state"] == "current":
        return {"status": "duplicate", "track_id": position["track_id"]}
    if conn.execute(
        "SELECT 1 FROM history WHERE position_id = ? LIMIT 1", (position_id,)
    ).fetchone():
        return {"status": "duplicate", "track_id": position["track_id"]}

    track = conn.execute("SELECT * FROM tracks WHERE id = ?", (position["track_id"],)).fetchone()
    if previous is not None and previous["position_id"]:
        if conn.execute(
            "UPDATE history SET ended_at = ? WHERE position_id = ? AND ended_at IS NULL",
            (stamp, previous["position_id"]),
        ).rowcount:
            bump_history_revision(conn)
        conn.execute(
            "DELETE FROM queue_positions WHERE id = ? AND state = 'current'",
            (previous["position_id"],),
        )
        db.delete_setting(conn, f"_pending_delete_skip:{previous['position_id']}")
    conn.execute(
        "UPDATE queue_positions SET state = 'current', started_at = ?, engine_ref = ? WHERE id = ?",
        (stamp, position_id, position_id),
    )
    title = track["title"] if track else (correlation or {}).get("title")
    artist = track["artist"] if track else (correlation or {}).get("artist")
    album = track["album"] if track else (correlation or {}).get("album")
    conn.execute(
        "INSERT INTO history(track_id, position_id, started_at, ended_at, source_kind, source_ref, "
        "title, artist, album) VALUES(?, ?, ?, NULL, ?, ?, ?, ?, ?)",
        (
            position["track_id"],
            position_id,
            stamp,
            position["source_kind"],
            position["source_ref"],
            title,
            artist,
            album,
        ),
    )
    bump_history_revision(conn)
    # The running instance keeps the duration of the concrete audio version it
    # was prepared with. A catalog replacement afterward must not rewrite it.
    snapshot_duration = _snapshot_duration_for_start(track, correlation)
    conn.execute(
        "INSERT INTO playback_state(singleton, position_id, track_id, started_at, source_kind, "
        "source_ref, updated_at, duration) VALUES(1, ?, ?, ?, ?, ?, ?, ?) "
        "ON CONFLICT(singleton) DO UPDATE SET position_id = excluded.position_id, "
        "track_id = excluded.track_id, started_at = excluded.started_at, "
        "source_kind = excluded.source_kind, source_ref = excluded.source_ref, "
        "updated_at = excluded.updated_at, duration = excluded.duration",
        (
            position_id,
            position["track_id"],
            stamp,
            position["source_kind"],
            position["source_ref"],
            stamp,
            snapshot_duration,
        ),
    )
    conn.execute(
        "UPDATE tracks SET play_count = COALESCE(play_count, 0) + 1 WHERE id = ?",
        (position["track_id"],),
    )
    if not position["manual"]:
        cycle_key = key_of(position["source_ref"])
        cycle = _ref_cycle(position["source_ref"])
        cycle_state = db.get_json_setting(conn, _cycle_setting_key(cycle_key), None)
        if isinstance(cycle_state, dict) and cycle_state.get("cycle"):
            has_plan = any(
                int(plan.get("cycle") or 0) == cycle
                for plan in _plan_list(cycle_state)
            )
            if cycle and has_plan:
                # The planned next pass has really started: it becomes the
                # actual pass. Anything still unplayed from the old pass now
                # belongs to this pass (no replay of the old remainder first).
                _finalize_plan_state(
                    conn,
                    cycle_state,
                    cycle,
                    started_track_id=str(position["track_id"]),
                )
            elif cycle and cycle == int(cycle_state.get("cycle") or 0):
                cycle_state["started"] = True
                started_ids = [str(item) for item in cycle_state.get("started_ids") or []]
                if str(position["track_id"]) not in started_ids:
                    started_ids.append(str(position["track_id"]))
                cycle_state["started_ids"] = started_ids
            elif cycle and cycle > int(cycle_state.get("cycle") or 0):
                # Defensive: an engine start proves a newer pass even if the
                # planning state was lost. Never slide the boundary backwards.
                cycle_state["cycle"] = cycle
                cycle_state["started"] = True
                cycle_state["started_ids"] = [str(position["track_id"])]
                _set_plan_list(
                    cycle_state,
                    [
                        plan
                        for plan in _plan_list(cycle_state)
                        if int(plan.get("cycle") or 0) > cycle
                    ],
                )
            cycle_state["repeat_target_id"] = str(position["track_id"])
            if cycle_state.get("repeat_one"):
                target = str(position["track_id"])
                remaining = cycle_state.get("remaining")
                cycle_state["remaining"] = [
                    item for item in (remaining if remaining is not None else []) if item != target
                ]
                saved = cycle_state.get("repeat_saved_remaining")
                cycle_state["repeat_saved_remaining"] = [
                    item for item in (saved if saved is not None else []) if item != target
                ]
            db.set_json_setting(conn, _cycle_setting_key(cycle_key), cycle_state)

    override_id = parse_override_id(position["source_ref"])
    previous_override = (
        parse_override_id(previous["source_ref"]) if previous is not None else None
    )
    if previous_override and previous_override != override_id:
        # The temporary one-track override instance has factually ended. Only
        # now does the active override stop owning the station.
        conn.execute(
            "UPDATE overrides SET active = 0 WHERE id = ? AND scope = 'one_track'",
            (previous_override,),
        )
    item_id = parse_item_id(position["source_ref"])
    if item_id and position["source_kind"] in ("rotation", "schedule", "override"):
        played = _played(conn, item_id) + 1
        _set_played(conn, item_id, played)
        rotation = get_rotation(conn)
        item = conn.execute(
            "SELECT track_count FROM rotation_items WHERE id = ?", (item_id,)
        ).fetchone()
        if str(rotation["mode"] or "sequential") == "by_count":
            if item is not None and played >= max(1, int(item["track_count"] or 1)):
                # Quantitative rotation advances only at the real quota
                # boundary. Exhaustion of a tiny internal pass is not a boundary.
                _advance_rotation(conn, rotation, item_id)
        elif not _current_source_has_future(conn, key_of(position["source_ref"])) and (
            _cycle_is_exhausted(conn, key_of(position["source_ref"]))
        ):
            _advance_rotation(conn, rotation, item_id)

    media.delete_pending_after_change(conn, settings)
    pending = pending_source(conn)
    if pending is not None and pending.get("head_position_id") == position_id:
        # The prepared head actually started: commit the source and fill the
        # queue from it without rebuilding away the prepared positions.
        commit_pending_source_state(conn, settings, now, fill=True)
    _drop_correlation(conn, position_id, now)
    if recovered:
        db.log_event(
            conn,
            "info",
            "engine",
            "Позднее событие движка согласовано с подготовленной позицией",
            {"position_id": position_id},
        )
    bump_queue_revision(conn)
    bump_state_revision(conn)
    conn.commit()
    return {
        "status": "ok",
        "track_id": position["track_id"],
        "source_kind": position["source_kind"],
        "source_ref": position["source_ref"],
    }


# ---------------------------------------------------------------------------
# Snapshots
# ---------------------------------------------------------------------------


def _playlist_id_for_key(conn: sqlite3.Connection, key: str) -> str | None:
    if not key:
        return None
    if key == SYSTEM_PLAYLIST_ID:
        return SYSTEM_PLAYLIST_ID
    parts = key.split(":")
    if "playlist" in parts:
        index = parts.index("playlist")
        if index + 1 < len(parts):
            return parts[index + 1]
    if "item" in parts:
        index = parts.index("item")
        if index + 1 < len(parts):
            row = conn.execute(
                "SELECT playlist_id FROM rotation_items WHERE id = ?",
                (parts[index + 1],),
            ).fetchone()
            if row is not None and row["playlist_id"]:
                return str(row["playlist_id"])
    return None


def _remainder_key(conn: sqlite3.Connection) -> str | None:
    """Read-only key of the actual pass, never resolving/mutating the source."""

    playback = conn.execute(
        "SELECT source_ref FROM playback_state WHERE singleton = 1 AND track_id IS NOT NULL"
    ).fetchone()
    if playback is not None and playback["source_ref"]:
        key = key_of(str(playback["source_ref"]))
        # A manual insertion does not own a pass of its own: the automatic
        # program underneath keeps the actual remainder. An override instance
        # does own its own source key.
        if key and not key.startswith("manual:"):
            return key
    # No pass-owning instance is on air: the next automatic position already
    # describes the source whose pass continues.
    row = conn.execute(
        "SELECT source_ref FROM queue_positions WHERE manual = 0 "
        "AND state IN ('pending', 'prepared') "
        "ORDER BY seq ASC, created_at ASC, id ASC LIMIT 1"
    ).fetchone()
    if row is not None and row["source_ref"]:
        key = key_of(str(row["source_ref"]))
        if key:
            return key
    if playback_mode(conn) == "playlist":
        selected, _fallback = effective_selected_playlist(conn)
        return SYSTEM_PLAYLIST_ID if selected == SYSTEM_PLAYLIST_ID else f"playlist:{selected}"
    return None


def pass_remainder(
    conn: sqlite3.Connection,
    settings: Settings,
    *,
    key: str | None = None,
    include_items: bool = True,
    offset: int = 0,
    limit: int | None = None,
) -> dict:
    """Read-only projection of the actual pass remainder (STABILITY-05 §8.4).

    Never shuffles, never opens a new pass and never consumes entropy. Excludes
    positions already visible in the queue, manual inserts and the planned next
    pass. ``repeat_one`` is reported separately so the UI does not present the
    ordinary remainder as unconditionally next on air.
    """

    key = key or _remainder_key(conn)
    payload = {
        "source_key": key,
        "cycle": 0,
        "repeat_one": False,
        "total": 0,
        "items": [],
    }
    if not key:
        return payload
    state = db.get_json_setting(conn, _cycle_setting_key(key), None)
    if not isinstance(state, dict) or not state.get("cycle"):
        return payload
    cycle = int(state.get("cycle") or 0)
    repeat_one = bool(state.get("repeat_one"))
    if repeat_one:
        saved = state.get("repeat_saved_remaining")
        if saved is None:
            saved = state.get("remaining")
        values = [str(item) for item in (saved if saved is not None else [])]
    else:
        values = [str(item) for item in state.get("remaining") or []]
    started = {str(item) for item in state.get("started_ids") or []}
    playback = conn.execute(
        "SELECT track_id, source_ref FROM playback_state "
        "WHERE singleton = 1 AND track_id IS NOT NULL"
    ).fetchone()
    current_track = str(playback["track_id"]) if playback is not None else ""
    current_ref = str(playback["source_ref"] or "") if playback is not None else ""
    # Only an instance of *this* pass is consumed by its start. A manual insert
    # or another source playing the same composition does not make it played in
    # the automatic pass.
    current_in_pass = bool(
        current_track
        and current_ref
        and not current_ref.startswith("manual:")
        and key_of(current_ref) == key
        and _ref_cycle(current_ref) == cycle
    )
    visible = {
        str(row["track_id"])
        for row in future_positions(conn)
        if not row["manual"]
        and key_of(row["source_ref"]) == key
        and _ref_cycle(row["source_ref"]) == cycle
    }
    excluded = excluded_tracks_for_ref(conn, f"{key}:cycle:{cycle}")
    playlist_id = _playlist_id_for_key(conn, key)
    valid = set(playlist_track_ids(conn, playlist_id)) if playlist_id else set()
    ordered: list[str] = []
    for track_id in values:
        if track_id in ordered or track_id in visible or track_id in excluded:
            continue
        if track_id in started:
            continue
        if current_in_pass and current_track and track_id == current_track:
            # Legacy states may lack started_ids. The running instance of this
            # pass is never part of the unplayed remainder, regardless of the
            # stored list.
            continue
        if valid and track_id not in valid:
            continue
        ordered.append(track_id)
    payload["cycle"] = cycle
    payload["repeat_one"] = repeat_one
    payload["total"] = len(ordered)
    if not include_items:
        return payload
    start = max(0, int(offset or 0))
    selected = ordered[start:]
    if limit is not None:
        selected = selected[: max(0, int(limit))]
    items = []
    for track_id in selected:
        track = conn.execute(
            "SELECT * FROM tracks WHERE id = ? AND pending_delete = 0", (track_id,)
        ).fetchone()
        if track is None:
            continue
        items.append({"track_id": track_id, "track": track_payload(track, settings)})
    payload["items"] = items
    return payload


def queue_snapshot(conn: sqlite3.Connection, settings: Settings, now: datetime) -> dict:
    state = conn.execute("SELECT * FROM playback_state WHERE singleton = 1").fetchone()
    current = None
    remaining_current = 0.0
    if state is not None and state["track_id"]:
        track = conn.execute("SELECT * FROM tracks WHERE id = ?", (state["track_id"],)).fetchone()
        if track is not None:
            started = parse_iso(state["started_at"])
            elapsed = max(0.0, (now - started).total_seconds()) if started else 0.0
            snapshot_duration = state["duration"]
            duration = (
                float(snapshot_duration)
                if snapshot_duration is not None
                else float(track["duration"] or 0.0)
            )
            remaining_current = max(0.0, duration - elapsed) if duration else 0.0
            current_track = track_payload(track, settings)
            if duration:
                # "Now" is this running instance, not the current catalog row.
                current_track["duration"] = round(duration, 3)
            current = {
                "id": state["position_id"],
                "position_id": state["position_id"],
                "track": current_track,
                "source": source_payload(conn, state["source_kind"], state["source_ref"]),
                "started_at": state["started_at"],
                "elapsed": round(elapsed, 1),
                # The instance snapshot, not the live catalog duration: a
                # replaced 5-minute file that now reports 2 minutes must not
                # make the running instance look finished.
                "duration": round(duration, 1) if duration else 0.0,
                "remaining": round(remaining_current, 1),
            }
    items = []
    offset = remaining_current
    for index, row in enumerate(future_positions(conn)):
        track = conn.execute("SELECT * FROM tracks WHERE id = ?", (row["track_id"],)).fetchone()
        if track is None:
            continue
        estimated = now.timestamp() + offset
        items.append(
            {
                "id": row["id"],
                "position": index,
                "track": track_payload(track, settings),
                "source": source_payload(conn, row["source_kind"], row["source_ref"]),
                "prepared": row["state"] == "prepared",
                "manual": bool(row["manual"]),
                "estimated_start": datetime.fromtimestamp(estimated, tz=now.tzinfo).isoformat()
                if now.tzinfo
                else None,
            }
        )
        offset += float(track["duration"] or 0.0)
    remainder = pass_remainder(conn, settings, include_items=True, limit=50)
    return {
        "current": current,
        "items": items,
        "depth": db.get_int_setting(conn, "queue_depth", 6),
        "state_revision": state_revision(conn),
        "remainder": remainder,
    }


def playback_payload(conn: sqlite3.Connection, settings: Settings, now: datetime) -> dict | None:
    state = conn.execute("SELECT * FROM playback_state WHERE singleton = 1").fetchone()
    if state is None or not state["track_id"]:
        return None
    track = conn.execute("SELECT * FROM tracks WHERE id = ?", (state["track_id"],)).fetchone()
    if track is None:
        return None
    started = parse_iso(state["started_at"])
    elapsed = max(0.0, (now - started).total_seconds()) if started else 0.0
    snapshot_duration = state["duration"]
    duration = (
        float(snapshot_duration)
        if snapshot_duration is not None
        else float(track["duration"] or 0.0)
    )
    return {
        "track": track_payload(track, settings),
        "source": source_payload(conn, state["source_kind"], state["source_ref"]),
        "started_at": state["started_at"],
        "elapsed": round(min(elapsed, duration) if duration else elapsed, 1),
        "duration": duration,
        "position_id": state["position_id"],
    }


def next_track_preview(conn: sqlite3.Connection, settings: Settings) -> dict | None:
    future = future_positions(conn)
    if not future:
        return None
    row = future[0]
    track = conn.execute("SELECT * FROM tracks WHERE id = ?", (row["track_id"],)).fetchone()
    if track is None:
        return None
    return {
        "id": row["id"],
        "track": track_payload(track, settings),
        "source": source_payload(conn, row["source_kind"], row["source_ref"]),
    }


def rotation_preview(conn: sqlite3.Connection) -> dict:
    rotation = get_rotation(conn)
    items = _rotation_items(conn, str(rotation["id"]))
    cursor = _cursor_item(conn, str(rotation["id"]))
    current = next((item for item in items if str(item["id"]) == cursor), None)
    if current is None and items:
        current = items[0]
    return {
        "mode": rotation["mode"] or "sequential",
        "current": {
            "item_id": current["id"] if current else None,
            "playlist_id": current["playlist_id"] if current else None,
            "playlist_name": current["playlist_name"] if current else None,
        },
        "items": [
            {
                "id": item["id"],
                "playlist_id": item["playlist_id"],
                "playlist_name": item["playlist_name"],
                "position": item["position"],
                "track_count": item["track_count"],
                "enabled": bool(item["enabled"]),
                "played": _played(conn, str(item["id"])),
            }
            for item in conn.execute(
                "SELECT ri.*, p.name AS playlist_name FROM rotation_items ri "
                "LEFT JOIN playlists p ON p.id = ri.playlist_id WHERE ri.rotation_id = ? "
                "ORDER BY ri.position ASC, ri.id ASC",
                (rotation["id"],),
            ).fetchall()
        ],
    }

