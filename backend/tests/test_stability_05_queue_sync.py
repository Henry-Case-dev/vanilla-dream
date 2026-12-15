"""STABILITY-05 queue lane: strict ACK, lock scope, callback correlation.

These tests exercise the real ``queue_engine`` entrypoints and the real internal
track-start callback handler. They complement the engine-contract tests (client
protocol/script) without mocking the behaviour under test.
"""

from __future__ import annotations

from tests.helpers import live_revision

import threading
from datetime import datetime, timedelta

from app import db, queue_engine
from tests.helpers import make_playlist, upload_and_get, write_mp3


def _upload(env, name: str, seconds: float = 1.0, title: str | None = None) -> dict:
    return upload_and_get(
        env.client,
        write_mp3(
            env.settings.music_dir.parent / f"{name}.mp3",
            seconds=seconds,
            title=title or name,
        ),
    )


def _start(env, tracks: list[dict] | None = None):
    if tracks is None:
        tracks = [_upload(env, f"sync-{index}") for index in range(3)]
    playlist = make_playlist(env.client, "Sync lane", [track["id"] for track in tracks])
    played = env.client.post(
        f"/api/admin/playlists/{playlist['id']}/play", json={"mode": "now", "state_revision": live_revision(env.client)}
    )
    assert played.status_code == 200, played.text
    env.app.state.scheduler.tick()
    return tracks, playlist


def _engine_ids(env) -> list[str]:
    lines = [
        line
        for line in env.settings.engine_queue_file.read_text(encoding="utf-8").splitlines()
        if line
    ]
    return [line.split("\t", 1)[0] for line in lines]


def _state(conn, identifier: str) -> str | None:
    row = conn.execute(
        "SELECT state FROM queue_positions WHERE id = ?", (identifier,)
    ).fetchone()
    return row["state"] if row is not None else None


def _open(env):
    return db.open_db(env.settings)


def _reply(statuses: list[tuple[str, str]]) -> str:
    return "\n".join(["OK", *(f"{status} {identifier}" for status, identifier in statuses), "END"])


def _start_head(env, position: dict, *, started_at=None) -> dict:
    timestamp = (started_at or env.clock.now()).timestamp()
    response = env.client.post(
        "/api/internal/engine/track-start",
        data={
            "f": str(env.settings.queue_link_dir / f"{position['id']}.mp3"),
            "ts": f"{timestamp:.3f}",
        },
        headers={"X-Internal-Token": env.internal_token},
    )
    assert response.status_code == 200, response.text
    return response.json()


# ---------------------------------------------------------------------------
# Strict per-position ACK
# ---------------------------------------------------------------------------


def test_partial_ack_marks_only_accepted_and_never_advances_applied(env, admin):
    _start(env)
    ids = _engine_ids(env)
    assert len(ids) >= 2
    conn = _open(env)
    try:
        applied_before = db.get_setting(conn, "applied_revision")
        env.engine.sync_report_result = {
            "ok": True,
            "reply": _reply([("fail", ids[0]), ("ok", ids[1])] + [("ok", item) for item in ids[2:]]),
        }
        assert queue_engine.sync_engine(conn, env.settings, env.engine, force=True) is False
        assert _state(conn, ids[0]) == "pending"
        assert _state(conn, ids[1]) == "prepared"
        assert db.get_setting(conn, "applied_revision") == applied_before
        assert db.get_setting(conn, "_engine_sync_error")

        # Reverse order: the head is accepted but the full window is not, so a
        # skip/immediate transition must still not be considered confirmed.
        env.engine.sync_report_result = {
            "ok": True,
            "reply": _reply(
                [("ok", ids[0]), ("fail", ids[1])] + [("ok", item) for item in ids[2:]]
            ),
        }
        assert queue_engine.sync_engine(conn, env.settings, env.engine, force=True) is False
        assert _state(conn, ids[0]) == "prepared"
        assert _state(conn, ids[1]) == "pending"
        snapshot = queue_engine.queue_snapshot(conn, env.settings, env.clock.now())
        assert snapshot["items"][0]["id"] == ids[0]
        assert snapshot["items"][0]["prepared"] is True
        assert db.get_setting(conn, "applied_revision") == applied_before
    finally:
        conn.close()


def test_missing_and_duplicate_ack_are_not_full(env, admin):
    _start(env)
    ids = _engine_ids(env)
    assert len(ids) >= 2
    conn = _open(env)
    try:
        applied_before = db.get_setting(conn, "applied_revision")
        # Missing: only the head is named.
        env.engine.sync_report_result = {
            "ok": True,
            "reply": _reply([("ok", ids[0])]),
        }
        assert queue_engine.sync_engine(conn, env.settings, env.engine, force=True) is False
        assert _state(conn, ids[0]) == "prepared"
        for identifier in ids[1:]:
            assert _state(conn, identifier) == "pending"
        assert db.get_setting(conn, "applied_revision") == applied_before
        assert not db.get_setting(conn, queue_engine.ENGINE_APPLIED_KEY)

        # Duplicate: a repeated ok line must not hide the rest of the window.
        env.engine.sync_report_result = {
            "ok": True,
            "reply": _reply([("ok", ids[0]), ("ok", ids[0])] + [("ok", item) for item in ids[1:]]),
        }
        assert queue_engine.sync_engine(conn, env.settings, env.engine, force=True) is False
        assert db.get_setting(conn, "applied_revision") == applied_before
        assert all(_state(conn, identifier) == "pending" for identifier in ids)
    finally:
        conn.close()


def test_foreign_and_stale_ack_are_rejected(env, admin, monkeypatch):
    _start(env)
    ids = _engine_ids(env)
    conn = _open(env)
    try:
        applied_before = db.get_setting(conn, "applied_revision")
        env.engine.sync_report_result = {
            "ok": True,
            "reply": _reply([("ok", item) for item in ids] + [("ok", "f" * 32)]),
        }
        assert queue_engine.sync_engine(conn, env.settings, env.engine, force=True) is False
        assert db.get_setting(conn, "applied_revision") == applied_before
        assert all(_state(conn, identifier) == "pending" for identifier in ids)

        # Restore a full confirmation first.
        env.engine.sync_report_result = {
            "ok": True,
            "reply": _reply([("ok", item) for item in ids]),
        }
        assert queue_engine.sync_engine(conn, env.settings, env.engine, force=True) is True
        prepared_before = {
            row["id"] for row in conn.execute(
                "SELECT id FROM queue_positions WHERE state = 'prepared'"
            ).fetchall()
        }

        original = env.engine.sync_report

        def stale(expected_ids=None):
            queue_engine.bump_state_revision(conn)
            conn.commit()
            return original(expected_ids)

        monkeypatch.setattr(env.engine, "sync_report", stale)
        assert queue_engine.sync_engine(conn, env.settings, env.engine, force=True) is False
        prepared_after = {
            row["id"] for row in conn.execute(
                "SELECT id FROM queue_positions WHERE state = 'prepared'"
            ).fetchall()
        }
        assert prepared_after == prepared_before
    finally:
        conn.close()


def test_engine_instance_change_during_sync_rejects_ack(env, admin, monkeypatch):
    _start(env)
    ids = _engine_ids(env)
    conn = _open(env)
    try:
        original = env.engine.sync_report

        def instance_changed(expected_ids=None):
            db.set_setting(conn, "_engine_instance", "engine-b")
            conn.commit()
            return original(expected_ids)

        monkeypatch.setattr(env.engine, "sync_report", instance_changed)
        applied_before = db.get_setting(conn, "applied_revision")
        prepared_before = {
            row["id"]
            for row in conn.execute(
                "SELECT id FROM queue_positions WHERE state = 'prepared'"
            ).fetchall()
        }
        assert queue_engine.sync_engine(conn, env.settings, env.engine, force=True) is False
        assert db.get_setting(conn, "applied_revision") == applied_before
        # The stale ACK is ignored, not partially applied: the previous
        # (now old-instance) prepared state is left for reconciliation.
        prepared_after = {
            row["id"]
            for row in conn.execute(
                "SELECT id FROM queue_positions WHERE state = 'prepared'"
            ).fetchall()
        }
        assert prepared_after == prepared_before
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# Unchanged confirmed state / real changes
# ---------------------------------------------------------------------------


def test_prepared_signature_tracks_version_and_instance(env, admin):
    tracks, _playlist = _start(env)
    conn = _open(env)
    try:
        first = queue_engine.prepared_signature(conn)
        head_track = conn.execute(
            "SELECT track_id FROM queue_positions WHERE state IN ('pending','prepared') "
            "ORDER BY seq ASC LIMIT 1"
        ).fetchone()["track_id"]
        conn.execute(
            "UPDATE tracks SET replaced_at = ? WHERE id = ?",
            ("2026-11-30T12:00:00+00:00", head_track),
        )
        conn.commit()
        second = queue_engine.prepared_signature(conn)
        assert second != first
        db.set_setting(conn, "_engine_instance", "engine-next")
        conn.commit()
        assert queue_engine.prepared_signature(conn) != second
    finally:
        conn.close()


def test_unchanged_confirmed_window_survives_backend_restart_without_set_queue(env, admin):
    _start(env)
    calls = env.engine.sync_calls
    conn = _open(env)
    try:
        # A fresh in-memory sync_state simulates a backend-only restart; the
        # persisted confirmation still describes the same healthy engine.
        later = env.clock.now() + timedelta(hours=1)
        assert queue_engine.sync_engine(
            conn, env.settings, env.engine, now=later, sync_state={}
        )
        assert env.engine.sync_calls == calls
        # A real audio-version change must resync even with the persisted fact.
        head_track = conn.execute(
            "SELECT track_id FROM queue_positions WHERE state IN ('pending','prepared') "
            "ORDER BY seq ASC LIMIT 1"
        ).fetchone()["track_id"]
        conn.execute(
            "UPDATE tracks SET replaced_at = ? WHERE id = ?",
            ("2026-11-30T13:00:00+00:00", head_track),
        )
        conn.commit()
        assert queue_engine.sync_engine(
            conn, env.settings, env.engine, now=later, sync_state={}
        )
        assert env.engine.sync_calls == calls + 1
    finally:
        conn.close()


def test_tag_only_updated_at_does_not_recreate_request_queue(env, admin):
    _start(env)
    calls = env.engine.sync_calls
    conn = _open(env)
    try:
        head_track = conn.execute(
            "SELECT track_id FROM queue_positions WHERE state IN ('pending','prepared') "
            "ORDER BY seq ASC LIMIT 1"
        ).fetchone()["track_id"]
        conn.execute(
            "UPDATE tracks SET updated_at = ? WHERE id = ?",
            ("2026-11-30T14:00:00+00:00", head_track),
        )
        conn.commit()
        assert queue_engine.sync_engine(
            conn, env.settings, env.engine, sync_state=env.app.state.sync_state
        )
        assert env.engine.sync_calls == calls
    finally:
        conn.close()


def test_missing_runtime_link_is_detected_as_divergence_and_resynced(env, admin):
    _start(env)
    calls = env.engine.sync_calls
    ids = _engine_ids(env)
    link = env.settings.queue_link_dir / f"{ids[0]}.mp3"
    assert link.exists()
    link.unlink()
    conn = _open(env)
    try:
        assert queue_engine.sync_engine(
            conn, env.settings, env.engine, sync_state=env.app.state.sync_state
        )
        assert env.engine.sync_calls == calls + 1
        assert link.exists()
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# Lock scope: socket I/O must not block callback/skip/queue edits
# ---------------------------------------------------------------------------


def test_engine_socket_call_does_not_hold_the_queue_lock(env, admin):
    tracks, _playlist = _start(env)
    ids = [item["id"] for item in env.client.get("/api/admin/queue").json()["items"]]
    assert len(ids) >= 3

    entered = threading.Event()
    release = threading.Event()

    class BlockingEngine:
        def sync_report(self, expected_ids=None):
            entered.set()
            assert release.wait(10.0), "test did not release the blocking socket"
            return {
                "ok": True,
                "reply": _reply([("ok", identifier) for identifier in expected_ids or []]),
            }

    engine = BlockingEngine()
    sync_result: list[bool] = []
    sync_conn = _open(env)

    def run_sync():
        try:
            sync_result.append(
                queue_engine.sync_engine(
                    sync_conn,
                    env.settings,
                    engine,
                    force=True,
                    sync_state={},
                )
            )
        finally:
            sync_conn.close()

    worker = threading.Thread(target=run_sync, daemon=True)
    worker.start()
    assert entered.wait(5.0), "sync never reached the socket call"

    # Callback thread: handle_track_start must acquire QUEUE_LOCK and commit
    # while the socket is still blocked.
    callback_conn = _open(env)
    callback_result: list[dict] = []

    def run_callback():
        try:
            callback_result.append(
                queue_engine.handle_track_start(
                    callback_conn,
                    env.settings,
                    ids[0],
                    env.clock.now(),
                    env.clock.now(),
                )
            )
        finally:
            callback_conn.close()

    callback = threading.Thread(target=run_callback, daemon=True)
    callback.start()
    callback.join(5.0)
    assert not callback.is_alive(), "callback was blocked by engine socket I/O"
    assert callback_result and callback_result[0]["status"] == "ok"

    # A queue edit must also proceed while the socket is blocked.
    move_conn = _open(env)
    edited: list[bool] = []

    def run_move():
        try:
            queue_engine.move_position(move_conn, ids[2], 1)
            edited.append(True)
        finally:
            move_conn.close()

    mover = threading.Thread(target=run_move, daemon=True)
    mover.start()
    mover.join(5.0)
    assert not mover.is_alive(), "queue edit was blocked by engine socket I/O"
    assert edited == [True]

    # Skip does not need the queue snapshot lock; it must answer immediately.
    assert env.engine.skip() is True

    release.set()
    worker.join(10.0)
    assert not worker.is_alive()
    # The callback moved the revision while the ACK was in flight: the ACK is
    # stale and must not be applied.
    assert sync_result == [False]


# ---------------------------------------------------------------------------
# Callback correlation: old instance, cancelled position, duplicates
# ---------------------------------------------------------------------------


def test_late_callback_from_previous_engine_instance_is_rejected(env, admin):
    _start(env)
    head = env.client.get("/api/admin/queue").json()["items"][0]
    conn = _open(env)
    try:
        # Record the window as accepted by engine-a.
        db.set_setting(conn, "_engine_instance", "engine-a")
        conn.commit()
        ids = _engine_ids(env)
        env.engine.sync_report_result = {
            "ok": True,
            "reply": _reply([("ok", identifier) for identifier in ids]),
        }
        assert queue_engine.sync_engine(conn, env.settings, env.engine, force=True) is True
        db.set_setting(conn, "_engine_instance", "engine-b")
        conn.commit()

        result = queue_engine.handle_track_start(
            conn, env.settings, head["id"], env.clock.now(), env.clock.now()
        )
        assert result["status"] == "stale"
        assert conn.execute(
            "SELECT COUNT(*) FROM history WHERE position_id = ?", (head["id"],)
        ).fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM playback_state").fetchone()[0] == 0
    finally:
        conn.close()


def test_late_callback_recovers_cancelled_position_once_without_duplicate_history(env, admin):
    _start(env)
    head = env.client.get("/api/admin/queue").json()["items"][0]
    started_at = env.clock.now() + timedelta(seconds=1)
    conn = _open(env)
    try:
        # Simulate a rebuild/cancel that removed the position from the desired
        # queue after the engine had already accepted it.
        conn.execute("DELETE FROM queue_positions WHERE id = ?", (head["id"],))
        conn.commit()
    finally:
        conn.close()

    # A new connection stands in for a backend restart: correlation lives in
    # the database, not in process memory.
    conn = _open(env)
    try:
        first = queue_engine.handle_track_start(
            conn, env.settings, head["id"], started_at, started_at
        )
        assert first["status"] == "ok"
        state = conn.execute(
            "SELECT position_id FROM playback_state WHERE singleton = 1"
        ).fetchone()
        assert state["position_id"] == head["id"]
        assert conn.execute(
            "SELECT COUNT(*) FROM history WHERE position_id = ?", (head["id"],)
        ).fetchone()[0] == 1

        again = queue_engine.handle_track_start(
            conn, env.settings, head["id"], started_at, started_at
        )
        assert again["status"] == "duplicate"
        assert conn.execute(
            "SELECT COUNT(*) FROM history WHERE position_id = ?", (head["id"],)
        ).fetchone()[0] == 1
    finally:
        conn.close()


def test_partial_ack_bumps_revisions_only_on_real_prepared_change(env, admin):
    _start(env)
    ids = _engine_ids(env)
    assert len(ids) >= 2
    conn = _open(env)
    try:
        queue_before = queue_engine.queue_revision(conn)
        state_before = queue_engine.state_revision(conn)
        env.engine.sync_report_result = {
            "ok": True,
            "reply": _reply([("fail", ids[0]), ("ok", ids[1])]),
        }
        assert queue_engine.sync_engine(conn, env.settings, env.engine, force=True) is False
        queue_after = queue_engine.queue_revision(conn)
        state_after = queue_engine.state_revision(conn)
        # The ACK itself moved head prepared->pending and tail pending->prepared.
        # That is an applied-queue fact: queue_revision changes, while the
        # programming-intent state_revision does not (armed transitions stay).
        assert queue_after > queue_before
        assert state_after == state_before
        assert _state(conn, ids[0]) == "pending"
        assert _state(conn, ids[1]) == "prepared"

        # Re-applying the exact same partial result is a no-op for the prepared
        # set and must not inflate revisions artificially.
        assert queue_engine.sync_engine(conn, env.settings, env.engine, force=True) is False
        assert queue_engine.queue_revision(conn) == queue_after
        assert queue_engine.state_revision(conn) == state_after
    finally:
        conn.close()


def test_full_ack_noop_does_not_inflate_revisions_or_applied(env, admin):
    _start(env)
    ids = _engine_ids(env)
    conn = _open(env)
    try:
        queue_before = queue_engine.queue_revision(conn)
        state_before = queue_engine.state_revision(conn)
        applied_before = db.get_setting(conn, "applied_revision")
        env.engine.sync_report_result = {
            "ok": True,
            "reply": _reply([("ok", identifier) for identifier in ids]),
        }
        assert queue_engine.sync_engine(conn, env.settings, env.engine, force=True) is True
        assert queue_engine.queue_revision(conn) == queue_before
        assert queue_engine.state_revision(conn) == state_before
        assert db.get_setting(conn, "applied_revision") == applied_before
    finally:
        conn.close()


def test_position_recoverable_gate_is_bounded_and_history_safe(env, admin):
    _start(env)
    items = env.client.get("/api/admin/queue").json()["items"]
    head = items[0]
    now = env.clock.now()
    conn = _open(env)
    try:
        # An existing position never needs correlation recovery.
        assert queue_engine.position_recoverable_by_correlation(conn, head["id"], now) is False

        # A cancelled/rebased position with a live confirmation is recoverable.
        conn.execute("DELETE FROM queue_positions WHERE id = ?", (head["id"],))
        conn.commit()
        assert queue_engine.position_recoverable_by_correlation(conn, head["id"], now) is True
        # The gate is read-only and idempotent.
        assert queue_engine.position_recoverable_by_correlation(conn, head["id"], now) is True

        started_at = now + timedelta(seconds=1)
        result = queue_engine.handle_track_start(
            conn, env.settings, head["id"], started_at, started_at
        )
        assert result["status"] == "ok"
        assert conn.execute(
            "SELECT COUNT(*) FROM history WHERE position_id = ?", (head["id"],)
        ).fetchone()[0] == 1
        # Once started, recovery is no longer available: the position row and
        # history exist, so a replay is a duplicate, not a second history row.
        assert queue_engine.position_recoverable_by_correlation(
            conn, head["id"], started_at
        ) is False
        conn.execute("DELETE FROM queue_positions WHERE id = ?", (head["id"],))
        conn.commit()
        assert queue_engine.position_recoverable_by_correlation(
            conn, head["id"], started_at
        ) is False
        again = queue_engine.handle_track_start(
            conn, env.settings, head["id"], started_at, started_at
        )
        assert again["status"] == "duplicate"
        assert conn.execute(
            "SELECT COUNT(*) FROM history WHERE position_id = ?", (head["id"],)
        ).fetchone()[0] == 1
    finally:
        conn.close()


def test_recovery_gate_rejects_unknown_expired_and_old_instance(env, admin):
    _start(env)
    items = env.client.get("/api/admin/queue").json()["items"]
    now = env.clock.now()
    conn = _open(env)
    try:
        assert queue_engine.position_recoverable_by_correlation(conn, "e" * 32, now) is False

        expired = items[0]
        conn.execute("DELETE FROM queue_positions WHERE id = ?", (expired["id"],))
        data = db.get_json_setting(conn, queue_engine.ENGINE_CORRELATION_KEY, {})
        data[expired["id"]]["prepared_at"] = "2000-01-01T00:00:00+00:00"
        db.set_json_setting(conn, queue_engine.ENGINE_CORRELATION_KEY, data)
        conn.commit()
        assert queue_engine.position_recoverable_by_correlation(
            conn, expired["id"], now
        ) is False
        stale = queue_engine.handle_track_start(
            conn, env.settings, expired["id"], now + timedelta(seconds=1), now
        )
        assert stale["status"] == "unknown"
        assert conn.execute(
            "SELECT COUNT(*) FROM history WHERE position_id = ?", (expired["id"],)
        ).fetchone()[0] == 0

        older_instance = items[1]
        conn.execute("DELETE FROM queue_positions WHERE id = ?", (older_instance["id"],))
        db.set_setting(conn, "_engine_instance", "engine-next")
        conn.commit()
        # The gate admits a bounded record from the old instance so the handler
        # can classify it as stale; it must not become a retryable 503.
        assert queue_engine.position_recoverable_by_correlation(
            conn, older_instance["id"], now
        ) is True
        rejected = queue_engine.handle_track_start(
            conn, env.settings, older_instance["id"], now + timedelta(seconds=1), now
        )
        assert rejected["status"] == "stale"
        assert conn.execute(
            "SELECT COUNT(*) FROM history WHERE position_id = ?", (older_instance["id"],)
        ).fetchone()[0] == 0
    finally:
        conn.close()


def test_unknown_callback_without_correlation_never_invents_history(env, admin):
    _start(env)
    conn = _open(env)
    try:
        result = queue_engine.handle_track_start(
            conn,
            env.settings,
            "e" * 32,
            env.clock.now(),
            env.clock.now(),
        )
        assert result["status"] == "unknown"
        assert conn.execute("SELECT COUNT(*) FROM playback_state").fetchone()[0] == 0
        assert conn.execute(
            "SELECT COUNT(*) FROM history WHERE position_id = ?", ("e" * 32,)
        ).fetchone()[0] == 0
    finally:
        conn.close()


def test_internal_callback_recovers_removed_position_and_classifies_stale(env, admin):
    _start(env)
    items = env.client.get("/api/admin/queue").json()["items"]
    recovered = items[0]
    older_instance = items[1]
    now = env.clock.now()
    headers = {"X-Internal-Token": env.internal_token}

    conn = _open(env)
    try:
        # The engine had accepted both positions before a rebuild removed them
        # from the desired queue. Only the correlation records remain.
        conn.execute("DELETE FROM queue_positions WHERE id = ?", (recovered["id"],))
        conn.commit()
    finally:
        conn.close()

    response = env.client.post(
        "/api/internal/engine/track-start",
        data={
            "f": str(env.settings.queue_link_dir / f"{recovered['id']}.mp3"),
            "ts": f"{(now + timedelta(seconds=1)).timestamp():.3f}",
        },
        headers=headers,
    )
    assert response.status_code == 200, response.text
    assert response.json()["status"] == "ok"

    conn = _open(env)
    try:
        playback = conn.execute(
            "SELECT position_id FROM playback_state WHERE singleton = 1"
        ).fetchone()
        assert playback is not None and playback["position_id"] == recovered["id"]
        assert conn.execute(
            "SELECT COUNT(*) FROM history WHERE position_id = ?", (recovered["id"],)
        ).fetchone()[0] == 1

        conn.execute("DELETE FROM queue_positions WHERE id = ?", (older_instance["id"],))
        db.set_setting(conn, "_engine_instance", "engine-next")
        conn.commit()
    finally:
        conn.close()

    stale = env.client.post(
        "/api/internal/engine/track-start",
        data={
            "f": str(env.settings.queue_link_dir / f"{older_instance['id']}.mp3"),
            "ts": f"{(now + timedelta(seconds=2)).timestamp():.3f}",
        },
        headers=headers,
    )
    assert stale.status_code == 200, stale.text
    assert stale.json()["status"] == "stale"

    conn = _open(env)
    try:
        assert conn.execute(
            "SELECT COUNT(*) FROM history WHERE position_id = ?", (older_instance["id"],)
        ).fetchone()[0] == 0
    finally:
        conn.close()

    unknown = env.client.post(
        "/api/internal/engine/track-start",
        data={
            "f": str(env.settings.queue_link_dir / "unknown.mp3"),
            "ts": f"{(now + timedelta(seconds=3)).timestamp():.3f}",
        },
        headers=headers,
    )
    assert unknown.status_code == 503
    assert unknown.json()["detail"]["code"] == "unknown_engine_position"


# ---------------------------------------------------------------------------
# Current instance duration snapshot (M03 queue-side part)
# ---------------------------------------------------------------------------


def test_queue_snapshot_uses_instance_duration_and_future_catalog_duration(env, admin):
    long_track = _upload(env, "snap-long", seconds=60.0, title="Long")
    middle = _upload(env, "snap-mid", seconds=5.0, title="Mid")
    last = _upload(env, "snap-last", seconds=9.0, title="Last")
    _tracks, _playlist = _start(env, [long_track, middle, last])
    head = env.client.get("/api/admin/queue").json()["items"][0]
    assert head["track"]["id"] == long_track["id"]
    _start_head(env, head)

    conn = _open(env)
    try:
        original = conn.execute(
            "SELECT duration FROM playback_state WHERE singleton = 1"
        ).fetchone()["duration"]
        assert original > 50
        conn.execute("UPDATE tracks SET duration = 2 WHERE id = ?", (long_track["id"],))
        conn.execute("UPDATE tracks SET duration = 77 WHERE id = ?", (middle["id"],))
        conn.commit()

        snapshot_at = env.clock.now() + timedelta(seconds=30)
        snapshot = queue_engine.queue_snapshot(conn, env.settings, snapshot_at)
        current = snapshot["current"]
        assert current is not None
        assert current["duration"] == round(float(original), 1)
        assert current["remaining"] == round(float(original) - 30.0, 1)
        assert current["track"]["duration"] == round(float(original), 3)
        assert snapshot["items"][0]["track"]["id"] == middle["id"]
        assert snapshot["items"][0]["track"]["duration"] == 77

        first_start = snapshot["items"][0]["estimated_start"]
        second_start = snapshot["items"][1]["estimated_start"]
        delta = (
            datetime.fromisoformat(second_start) - datetime.fromisoformat(first_start)
        ).total_seconds()
        assert abs(delta - 77) < 0.1
    finally:
        conn.close()
