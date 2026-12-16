"""Station schedule: station timezone, active rules, boundaries, conflicts."""

from __future__ import annotations

import json
import secrets
import sqlite3
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from . import db

DAY_NAMES = ("Понедельник", "Вторник", "Среда", "Четверг", "Пятница", "Суббота", "Воскресенье")

# Explicit identity of the database contents. A backup restore (even with lower
# revision numbers) changes this value, while a normal process restart with the
# same database keeps it. Stored as an internal setting: no schema change and
# never exposed through the admin settings payload.
DATA_GENERATION_SETTING = "_data_generation"

# The armed immediate schedule transition. JSON payload with the rule, mode,
# effective source key, rule revision and data generation it belongs to, so a
# later tick can tell a fresh transition from an obsolete one.
PENDING_IMMEDIATE_SETTING = "_pending_immediate_transition"


def peek_data_generation(conn: sqlite3.Connection) -> str:
    """Return the stored data generation without creating or committing one."""

    return db.get_setting(conn, DATA_GENERATION_SETTING, "")


def ensure_data_generation(conn: sqlite3.Connection) -> str:
    """Return the database generation, creating a stable one on first use.

    The caller owns the transaction. ``INSERT ... ON CONFLICT DO NOTHING`` plus
    a second read keeps the value stable if two processes initialise it at the
    same time.
    """

    value = peek_data_generation(conn)
    if value:
        return value
    candidate = secrets.token_hex(16)
    conn.execute(
        "INSERT INTO settings(key, value) VALUES(?, ?) ON CONFLICT(key) DO NOTHING",
        (DATA_GENERATION_SETTING, candidate),
    )
    return peek_data_generation(conn) or candidate


def _parse_immediate_pending(raw: str | None) -> dict | None:
    if not raw:
        return None
    try:
        payload = json.loads(raw)
    except (TypeError, ValueError):
        return None
    if not isinstance(payload, dict):
        return None
    for key in ("rule_id", "mode", "source_key", "rule_updated_at", "generation"):
        if not isinstance(payload.get(key), str):
            return None
    return payload


def station_zone(name: str):
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError, KeyError):
        try:
            return ZoneInfo("UTC")
        except (ZoneInfoNotFoundError, ValueError, KeyError):
            return timezone.utc


def valid_timezone(name: str) -> bool:
    try:
        ZoneInfo(name)
        return True
    except (ZoneInfoNotFoundError, ValueError, KeyError):
        return False


def station_tz(conn: sqlite3.Connection) -> ZoneInfo:
    return station_zone(db.get_setting(conn, "timezone", "Asia/Magadan") or "Asia/Magadan")


def local_now(now_utc: datetime, zone: ZoneInfo) -> datetime:
    return now_utc.astimezone(zone)


def parse_days(raw: str | list | None) -> list[int]:
    if isinstance(raw, list):
        values = raw
    else:
        try:
            values = json.loads(raw or "[]")
        except (TypeError, ValueError):
            values = []
    result = []
    for value in values:
        try:
            day = int(value)
        except (TypeError, ValueError):
            continue
        if 0 <= day <= 6 and day not in result:
            result.append(day)
    return sorted(result)


def encode_days(days: list[int]) -> str:
    return json.dumps(sorted({int(day) for day in days}), ensure_ascii=False)


def _overnight(rule: sqlite3.Row) -> bool:
    return int(rule["end_min"]) <= int(rule["start_min"])


def rule_matches(rule: sqlite3.Row, local_dt: datetime, days: list[int] | None = None) -> bool:
    days = parse_days(rule["days"]) if days is None else days
    if not days:
        return False
    minute = local_dt.hour * 60 + local_dt.minute
    weekday = local_dt.weekday()
    previous = (weekday - 1) % 7
    start = int(rule["start_min"])
    end = int(rule["end_min"])
    if _overnight(rule):
        if weekday in days and minute >= start:
            return True
        if previous in days and minute < end:
            return True
        return False
    return weekday in days and start <= minute < end


def active_rule(conn: sqlite3.Connection, now_utc: datetime) -> sqlite3.Row | None:
    if db.get_setting(conn, "schedule_enabled", "1") != "1":
        return None
    zone = station_tz(conn)
    local = local_now(now_utc, zone)
    rows = conn.execute(
        "SELECT * FROM schedule_rules WHERE enabled = 1 ORDER BY priority DESC, start_min ASC, id ASC"
    ).fetchall()
    for row in rows:
        if rule_matches(row, local):
            return row
    return None


def active_rules(conn: sqlite3.Connection, now_utc: datetime) -> list[sqlite3.Row]:
    """All active rules in deterministic priority order (first = winner)."""

    if db.get_setting(conn, "schedule_enabled", "1") != "1":
        return []
    local = local_now(now_utc, station_tz(conn))
    rows = conn.execute(
        "SELECT * FROM schedule_rules WHERE enabled = 1 ORDER BY priority DESC, start_min ASC, id ASC"
    ).fetchall()
    return [row for row in rows if rule_matches(row, local)]


def _rule_occurrences(rule: sqlite3.Row, zone: ZoneInfo, start_date: date, days_ahead: int = 10):
    """Yield (utc_dt, event, name) for rule starts and ends."""

    days = parse_days(rule["days"])
    start_min = int(rule["start_min"])
    end_min = int(rule["end_min"])
    overnight = _overnight(rule)
    for offset in range(days_ahead):
        current = start_date + timedelta(days=offset)
        if current.weekday() in days:
            start_local = datetime.combine(current, time(0, 0), tzinfo=zone) + timedelta(minutes=start_min)
            yield start_local.astimezone(timezone.utc), "start", rule["name"]
            end_date = current + timedelta(days=1) if overnight else current
            end_local = datetime.combine(end_date, time(0, 0), tzinfo=zone) + timedelta(minutes=end_min)
            yield end_local.astimezone(timezone.utc), "end", rule["name"]


def next_schedule_change(
    conn: sqlite3.Connection, now_utc: datetime
) -> tuple[datetime | None, str | None]:
    if db.get_setting(conn, "schedule_enabled", "1") != "1":
        return None, None
    zone = station_tz(conn)
    today = local_now(now_utc, zone).date()
    best: tuple[datetime, str] | None = None
    rows = conn.execute("SELECT * FROM schedule_rules WHERE enabled = 1").fetchall()
    for rule in rows:
        for moment, _event, name in _rule_occurrences(rule, zone, today):
            if moment <= now_utc:
                continue
            if best is None or moment < best[0]:
                best = (moment, name or "Расписание")
    if best is None:
        return None, None
    return best[0], best[1]


def upcoming_changes(
    conn: sqlite3.Connection, now_utc: datetime, limit: int = 8
) -> list[dict]:
    if db.get_setting(conn, "schedule_enabled", "1") != "1":
        return []
    zone = station_tz(conn)
    today = local_now(now_utc, zone).date()
    changes = []
    for rule in conn.execute("SELECT * FROM schedule_rules WHERE enabled = 1").fetchall():
        for moment, event, name in _rule_occurrences(rule, zone, today):
            if moment <= now_utc:
                continue
            changes.append({"at": moment, "event": event, "rule_name": name or "Расписание"})
    changes.sort(key=lambda item: item["at"])
    return changes[:limit]


def _segments(rule: sqlite3.Row) -> list[tuple[int, int]]:
    start = int(rule["start_min"])
    end = int(rule["end_min"])
    if _overnight(rule):
        return [(start, 24 * 60), (0, end)]
    return [(start, end)]


def conflicts(conn: sqlite3.Connection) -> list[dict]:
    rules = conn.execute(
        "SELECT * FROM schedule_rules WHERE enabled = 1 ORDER BY priority DESC, id ASC"
    ).fetchall()
    found = []
    for index, first in enumerate(rules):
        first_days = set(parse_days(first["days"]))
        if not first_days:
            continue
        for second in rules[index + 1 :]:
            second_days = set(parse_days(second["days"]))
            if not second_days:
                continue
            overlapping_days = sorted(first_days & second_days)
            # An overnight rule starting on day X also touches day X+1.
            for day in list(overlapping_days):
                if _overnight(first) and (day + 1) % 7 in second_days:
                    overlapping_days.append((day + 1) % 7)
                if _overnight(second) and (day + 1) % 7 in first_days:
                    overlapping_days.append((day + 1) % 7)
            overlapping_days = sorted(set(overlapping_days))
            if not overlapping_days:
                continue
            overlap_minutes = []
            for start_a, end_a in _segments(first):
                for start_b, end_b in _segments(second):
                    low = max(start_a, start_b)
                    high = min(end_a, end_b)
                    if low < high:
                        overlap_minutes.append((low, high))
            if overlap_minutes:
                found.append(
                    {
                        "a_id": first["id"],
                        "a_name": first["name"],
                        "b_id": second["id"],
                        "b_name": second["name"],
                        "days": overlapping_days,
                        "days_label": ", ".join(DAY_NAMES[day] for day in overlapping_days),
                        "priority_a": int(first["priority"]),
                        "priority_b": int(second["priority"]),
                        "winner_id": first["id"],
                        "message": (
                            f"«{first['name']}» и «{second['name']}» пересекаются. "
                            f"Приоритет выше у «{first['name']}»."
                        ),
                    }
                )
    return found


# ---------------------------------------------------------------------------
# Periodic loop (one asyncio task, owned by the app lifespan)
# ---------------------------------------------------------------------------


class SchedulerLoop:
    """Runs one tick every ``VD_SCHEDULER_TICK`` seconds in a worker thread."""

    def __init__(self, app_state, settings, clock, station, engine, icecast):
        import asyncio

        self.app_state = app_state
        self.settings = settings
        self.clock = clock
        self.station = station
        self.engine = engine
        self.icecast = icecast
        self._wake = asyncio.Event()
        self._stop = asyncio.Event()
        self._sync_state: dict = getattr(app_state, "sync_state", {})
        self.task = None

    def wake(self) -> None:
        self._wake.set()

    async def run(self) -> None:
        import asyncio
        import logging

        logger = logging.getLogger("vdradio.scheduler")
        self._stop.clear()
        while not self._stop.is_set():
            try:
                await asyncio.to_thread(self.tick)
            except Exception:  # noqa: BLE001 - the loop must survive a bad tick
                logger.exception("scheduler tick failed")
            self.app_state.now_playing_changed.set()
            try:
                await asyncio.wait_for(self._wake.wait(), timeout=self.settings.scheduler_tick)
            except (asyncio.TimeoutError, TimeoutError):
                pass
            self._wake.clear()

    def stop(self) -> None:
        self._stop.set()

    # -- immediate schedule transition helpers -----------------------------

    def _cancel_immediate(self, conn, reason: str, pending_id: str = "") -> None:
        """Drop an armed transition that no longer describes the live program."""

        from . import db
        from .util import to_iso

        if not db.get_setting(conn, PENDING_IMMEDIATE_SETTING):
            return
        db.delete_setting(conn, PENDING_IMMEDIATE_SETTING)
        db.log_event(
            conn,
            "info",
            "station",
            "Устаревший немедленный переход расписания отменён",
            {"reason": reason, "rule_id": pending_id},
            at=to_iso(self.clock.now()),
        )

    def _valid_immediate(self, conn, now, mode: str, rule):
        """Return the armed transition only while it still fits reality."""

        from . import db, queue_engine

        raw = db.get_setting(conn, PENDING_IMMEDIATE_SETTING)
        pending = _parse_immediate_pending(raw)
        if raw and pending is None:
            self._cancel_immediate(conn, "malformed")
            return None
        if pending is None:
            return None
        rule_id = str(pending["rule_id"])
        if mode != "auto" or pending["mode"] != "auto":
            self._cancel_immediate(conn, "mode", rule_id)
            return None
        if pending["generation"] != peek_data_generation(conn):
            self._cancel_immediate(conn, "generation", rule_id)
            return None
        try:
            armed_revision = int(pending.get("state_revision"))
        except (TypeError, ValueError):
            armed_revision = -1
        if armed_revision != queue_engine.state_revision(conn):
            # Any newer semantic change (override lifecycle, source selection,
            # explicit queue action) supersedes this armed transition.
            self._cancel_immediate(conn, "revision", rule_id)
            return None
        if queue_engine.active_override(conn) is not None:
            self._cancel_immediate(conn, "override", rule_id)
            return None
        if queue_engine.pending_source(conn) is not None:
            self._cancel_immediate(conn, "pending_source", rule_id)
            return None
        current = conn.execute(
            "SELECT source_ref FROM playback_state WHERE singleton = 1"
        ).fetchone()
        if current is not None and queue_engine.parse_override_id(current["source_ref"]):
            # A one-track override is deactivated when it starts, but it still
            # owns the current instance until the engine actually moves on.
            self._cancel_immediate(conn, "override_playing", rule_id)
            return None
        if rule is None or str(rule["id"]) != rule_id:
            self._cancel_immediate(conn, "rule_inactive", rule_id)
            return None
        if str(rule["transition"] or "after_track") != "immediate":
            self._cancel_immediate(conn, "transition", rule_id)
            return None
        if str(rule["updated_at"] or "") != pending["rule_updated_at"]:
            self._cancel_immediate(conn, "rule_changed", rule_id)
            return None
        diagnostic = queue_engine.source_diagnostic(conn, now)
        source = diagnostic.get("source")
        if (
            source is None
            or str(source.rule_id or "") != rule_id
            or source.key != pending["source_key"]
            or diagnostic.get("reason") is not None
        ):
            self._cancel_immediate(conn, "effective_source", rule_id)
            return None
        return pending

    def _confirmed_head(self, conn, source_key: str):
        """First engine position, only when the queue contract confirmed it."""

        from . import queue_engine

        future = queue_engine.future_positions(conn)
        if not future:
            return None
        head = future[0]
        if str(head["state"]) != "prepared":
            return None
        if head["manual"]:
            # An explicit queued manual action is still a confirmed replacement;
            # the scheduled source follows it instead of being skipped twice.
            return head
        if queue_engine.key_of(head["source_ref"]) != source_key:
            return None
        return head

    def _skip_pending_deleted_current(
        self, conn, now, *, already_skipped: bool = False
    ) -> bool:
        """Retry an armed "delete now" skip once the queue sync is confirmed.

        The skip marker is bound to the current position id, so a scheduler
        tick or engine callback that has not moved playback yet can never issue
        a second skip for the same track. A new position (or next callback)
        naturally gets a fresh attempt.
        """

        from . import db, media
        from .util import to_iso

        row = conn.execute(
            "SELECT p.position_id, p.track_id, t.pending_delete, t.pending_delete_mode "
            "FROM playback_state p JOIN tracks t ON t.id = p.track_id "
            "WHERE p.singleton = 1 AND p.track_id IS NOT NULL"
        ).fetchone()
        if row is None or not int(row["pending_delete"] or 0):
            return False
        if str(row["pending_delete_mode"] or "after") != "now":
            return False
        position_id = str(row["position_id"] or "")
        if not position_id:
            return False
        marker = f"_pending_delete_skip:{position_id}"
        if already_skipped:
            db.set_setting(conn, marker, "1")
            return True
        if db.get_setting(conn, marker) == "1":
            return False
        if self.engine is None:
            return False
        if not self.engine.skip():
            media.mark_pending_reason(
                conn, str(row["track_id"]), "skip_failed", now
            )
            return False
        db.set_setting(conn, marker, "1")
        media.mark_pending_reason(conn, str(row["track_id"]), "current_track", now)
        db.log_event(
            conn,
            "info",
            "media",
            "Повторное переключение для удаляемого текущего трека",
            {
                "track_id": str(row["track_id"]),
                "position_id": position_id,
            },
            at=to_iso(now),
        )
        return True

    def _execute_immediate(self, conn, now, mode: str, rule) -> bool:
        """Skip at most once, and only for a confirmed replacement head."""

        from . import db, queue_engine
        from .util import to_iso

        pending = self._valid_immediate(conn, now, mode, rule)
        if pending is None:
            return False
        rule_id = str(pending["rule_id"])
        current = conn.execute(
            "SELECT position_id, source_ref FROM playback_state WHERE singleton = 1"
        ).fetchone()
        if current is not None and current["position_id"]:
            if queue_engine.key_of(current["source_ref"]) == pending["source_key"]:
                # The live instance already belongs to the target rule; the
                # program moved on naturally. No skip is needed or allowed.
                self._cancel_immediate(conn, "already_effective", rule_id)
                return False
        else:
            # No healthy current instance: the confirmed head simply starts.
            self._cancel_immediate(conn, "no_current", rule_id)
            return False
        head = self._confirmed_head(conn, pending["source_key"])
        if head is None:
            # The replacement was not confirmed by the queue contract yet.
            # Keep the armed transition for a later tick, never skip blind.
            return False
        if self.engine is None or not self.engine.skip():
            return False
        db.delete_setting(conn, PENDING_IMMEDIATE_SETTING)
        db.log_event(
            conn,
            "info",
            "station",
            "Немедленный переход выполнен после подтверждения очереди",
            {
                "rule_id": rule_id,
                "head_position_id": str(head["id"]),
                "source_key": pending["source_key"],
            },
            at=to_iso(now),
        )
        return True

    # -- batch upload coalescing (§2.3 / Q09) ------------------------------

    def _upload_membership_pending(self) -> bool:
        """True while the admin upload path holds unapplied batch additions.

        The admin upload path owns this registry and uses it only as a
        coalescing hint; the stored source signature stays authoritative. Read
        it under the same lock so the scheduler never sees a half-updated
        batch.
        """

        registry = getattr(self.app_state, "upload_membership", None)
        if not registry:
            return False
        from . import api_admin

        with api_admin._UPLOAD_MEMBERSHIP_LOCK:
            return any(bool(ids) for ids in registry.values())

    @staticmethod
    def _membership_delta_kind(
        conn,
        *,
        key: str,
        playlist_id: str | None,
        shuffle: bool,
        repeat: str,
    ) -> str:
        """Classify one playlist source's stored-vs-actual membership delta.

        ``additions`` means the only difference is new playlist members;
        ``none`` means the signature is current; ``other`` means a real
        membership/settings change (removal, reorder, shuffle or repeat) that
        must go through the normal queue pass.
        """

        from . import db, queue_engine

        stored = db.get_json_setting(conn, f"_source_sig:{key}", None)
        if not isinstance(stored, dict):
            return "other"
        if bool(stored.get("shuffle")) != bool(shuffle):
            return "other"
        if str(stored.get("repeat") or "") != str(repeat):
            return "other"
        current_ids = (
            queue_engine.playlist_track_ids(conn, playlist_id)
            if playlist_id
            else []
        )
        old_ids = [str(item) for item in stored.get("ids") or []]
        old_set, new_set = set(old_ids), set(current_ids)
        if old_set - new_set:
            return "other"
        if not shuffle:
            # Order is semantic only when Shuffle is off. A pure reorder must
            # take the normal queue path even though the ID set is unchanged;
            # this check has to run before the no-additions return.
            kept_order = [track_id for track_id in current_ids if track_id in old_set]
            if kept_order != old_ids:
                return "other"
        added = [track_id for track_id in current_ids if track_id not in old_set]
        if not added:
            return "none"
        return "additions"

    def _defer_upload_membership(self, conn, now) -> bool:
        """Leave a still-accumulating upload batch out of this tick.

        The upload dialog keeps one batch ID for the whole sequence. A tick that
        lands between two files must not turn the accumulated additions into one
        signature/replenish/QRNG pass per file. Deferral is safe only while the
        automatic window is already full and the only pending delta is
        additions; an empty/short window, a real source/schedule transition, a
        playlist edit or a restart (empty registry) takes the normal
        ``ensure_queue`` path.
        """

        from . import db, queue_engine
        from .config import SYSTEM_PLAYLIST_ID

        if not self._upload_membership_pending():
            return False
        pending = queue_engine.pending_source(conn)
        if pending is not None and not pending.get("head_position_id"):
            # A malformed/no-head transition must be rebuilt by the normal pass.
            return False
        depth = max(1, db.get_int_setting(conn, "queue_depth", 6))
        automatic = [
            row for row in queue_engine.future_positions(conn) if not row["manual"]
        ]
        if len(automatic) < depth:
            return False
        source = queue_engine.resolve_source(conn, now)
        if source is None or not source.playlist_id:
            return False
        allowed_keys = {source.key}
        target_key = ""
        if pending is not None:
            target_id = str(pending.get("playlist_id") or "")
            if target_id == SYSTEM_PLAYLIST_ID:
                row = queue_engine.system_playlist_row(conn)
                target_key = SYSTEM_PLAYLIST_ID
                target_shuffle = bool(row["shuffle"]) if row is not None else True
                target_repeat = str(
                    (row["repeat_mode"] if row is not None else "all") or "none"
                )
            else:
                row = queue_engine.get_playlist(conn, target_id)
                if row is None:
                    return False
                target_key = f"playlist:{target_id}"
                target_shuffle = bool(row["shuffle"])
                target_repeat = str(row["repeat_mode"] or "none")
            allowed_keys.add(target_key)
        if any(
            queue_engine.key_of(row["source_ref"]) not in allowed_keys
            for row in automatic
        ):
            # The window belongs to another/stale source: a real source
            # transition is pending and must run now.
            return False
        current_delta = self._membership_delta_kind(
            conn,
            key=source.key,
            playlist_id=source.playlist_id,
            shuffle=source.shuffle,
            repeat=source.repeat_mode,
        )
        if current_delta == "other":
            return False
        deferred = current_delta == "additions"
        if pending is not None:
            target_delta = self._membership_delta_kind(
                conn,
                key=target_key,
                playlist_id=str(pending.get("playlist_id") or ""),
                shuffle=target_shuffle,
                repeat=target_repeat,
            )
            if target_delta == "other":
                return False
            deferred = deferred or target_delta == "additions"
        return deferred

    def tick(self) -> dict:
        from datetime import timedelta

        from . import db, media, queue_engine, uploads, exports
        from . import scheduler as schedule_module
        from .auth import purge_expired_sessions
        from .util import to_iso

        conn = db.open_db(self.settings)
        try:
            now = self.clock.now()
            schedule_module.ensure_data_generation(conn)
            purge_expired_sessions(conn, now)
            uploads.cleanup_pending(conn, self.settings, now)
            exports.cleanup_exports(conn, self.settings, now)
            media.cleanup_retained_files(conn, self.settings)
            queue_engine.deactivate_expired_overrides(conn, now)
            queue_engine.apply_pending_if_due(conn, self.settings, now)
            stats = self.icecast.stats() if self.icecast is not None else {"available": False}
            status = self.station.status(conn, now, stats, raw=True)
            desired = status.get("desired")
            if desired == "playing" and (
                not status.get("mount_present")
                or not status.get("has_current")
                or status.get("state") in (
                    "starting",
                    "reconnecting",
                    "no_music",
                    "error",
                )
            ):
                # A missing mount or a silent/errored engine is the only moment
                # where a fresh systemctl instance query is worth its cost.
                self.station.invalidate_engine_instance()
            engine_instance_changed = self.station.reconcile_engine_instance(
                conn, now, self._sync_state
            )
            mode = queue_engine.playback_mode(conn)
            rule = schedule_module.active_rule(conn, now) if mode == "auto" else None
            new_rule_id = str(rule["id"]) if rule is not None else ""
            active_marker = db.get_setting(conn, "_active_rule")
            if mode == "auto" and new_rule_id != active_marker:
                db.set_setting(conn, "_active_rule", new_rule_id)
                db.set_setting(conn, "last_schedule_change", to_iso(now) or "")
                queue_engine.bump_state_revision(conn)
                if new_rule_id:
                    # A new schedule block is a fresh pass even for repeat=none
                    # sources and even when the same rule returns the next day.
                    queue_engine.invalidate_position_refs(
                        conn, [f"schedule:{new_rule_id}:"]
                    )
                    conn.execute(
                        "DELETE FROM settings WHERE key LIKE ?",
                        (f"_cycle:schedule:{new_rule_id}:%",),
                    )
                if (
                    rule is not None
                    and str(rule["transition"] or "after_track") == "immediate"
                    and desired == "playing"
                ):
                    # Arm the transition only against the source that is
                    # actually effective right now (an override wins).
                    diagnostic = queue_engine.source_diagnostic(conn, now)
                    source = diagnostic.get("source")
                    if (
                        source is not None
                        and str(source.rule_id or "") == new_rule_id
                        and diagnostic.get("reason") is None
                    ):
                        db.set_setting(
                            conn,
                            PENDING_IMMEDIATE_SETTING,
                            json.dumps(
                                {
                                    "rule_id": new_rule_id,
                                    "mode": "auto",
                                    "source_key": source.key,
                                    "rule_updated_at": str(rule["updated_at"] or ""),
                                    "state_revision": queue_engine.state_revision(conn),
                                    "generation": schedule_module.peek_data_generation(conn),
                                    "created_at": to_iso(now) or "",
                                },
                                ensure_ascii=False,
                                sort_keys=True,
                            ),
                        )
                    else:
                        db.delete_setting(conn, PENDING_IMMEDIATE_SETTING)
                else:
                    db.delete_setting(conn, PENDING_IMMEDIATE_SETTING)
            elif mode != "auto":
                # Leaving automatic mode invalidates both the remembered rule
                # and any armed transition; returning to auto recalculates.
                if active_marker:
                    db.set_setting(conn, "_active_rule", "")
                db.delete_setting(conn, PENDING_IMMEDIATE_SETTING)
            if desired != "playing":
                db.delete_setting(conn, PENDING_IMMEDIATE_SETTING)

            synced = False
            if desired == "playing":
                # A batch upload in flight is applied once at its flush/boundary
                # instead of once per file; health, engine sync and status below
                # still run for every tick.
                if not self._defer_upload_membership(conn, now):
                    queue_engine.ensure_queue(conn, self.settings, now)
                if self.engine is not None:
                    synced = queue_engine.sync_engine(
                        conn,
                        self.settings,
                        self.engine,
                        now=now,
                        force=engine_instance_changed,
                        sync_state=self._sync_state,
                    )
                if synced:
                    # One confirmed skip per transition, only after the freshly
                    # synced queue confirms the replacement head.
                    immediate_skipped = self._execute_immediate(
                        conn, now, mode, rule
                    )
                    self._skip_pending_deleted_current(
                        conn, now, already_skipped=immediate_skipped
                    )
                if self.station.auto_start_if_needed(conn, now, status):
                    status = self.station.status(conn, now, stats)
            else:
                queue_engine.ensure_queue(conn, self.settings, now)
            playback = conn.execute(
                "SELECT track_id FROM playback_state WHERE singleton = 1"
            ).fetchone()
            # Status is computed after queue/engine work so reason and
            # playback_stalled reflect the actual queue state of this tick.
            status = self.station.status(conn, now, stats)
            if (
                desired == "playing"
                and status.get("mount_present")
                and not status.get("has_current")
                and status.get("state") == "no_music"
            ):
                if queue_engine.finish_silence(conn, now):
                    status = self.station.status(conn, now, stats)
            media.delete_pending_after_change(conn, self.settings)
            conn.commit()
            change_at, rule_name = schedule_module.next_schedule_change(conn, now)
            self.app_state.station_status = status
            self.app_state.stats = stats
            self.app_state.next_schedule_change = (
                {"at": change_at.isoformat(), "rule_name": rule_name} if change_at else None
            )
            retention = int(getattr(self.settings, "history_retention_days", 0) or 0)
            if retention > 0:
                cutoff = now - timedelta(days=retention)
                conn.execute(
                    "DELETE FROM history WHERE started_at IS NOT NULL AND started_at < ?",
                    (to_iso(cutoff),),
                )
            conn.execute(
                "DELETE FROM events WHERE id NOT IN "
                "(SELECT id FROM events ORDER BY id DESC LIMIT 2000)"
            )
            conn.commit()
            return status
        finally:
            conn.close()
