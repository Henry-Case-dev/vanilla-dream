"""VD-RADIO-POLISH-16 STATE: correlated playback operations and honest phases.

These tests exercise the real admin endpoints, station controller and scheduler
with the deterministic fake engine/systemctl. They cover cold starts with a
delayed socket/ACK, stop/start cycles, genuine lifecycle failure, startup
recovery, idempotent replay after a lost response and concurrent commands.
"""

from __future__ import annotations

import sqlite3

from app import db, playback_operations, queue_engine
from tests.helpers import (
    live_revision,
    make_playlist,
    play_next,
    upload_and_get,
    write_mp3,
)


def _upload(env, name: str) -> dict:
    return upload_and_get(
        env.client,
        write_mp3(env.settings.music_dir.parent / f"{name}.mp3", title=name),
    )


def _playlist(env, name: str, track_ids: list[str]) -> dict:
    return make_playlist(env.client, name, track_ids)


def _state(env) -> dict:
    response = env.client.get("/api/admin/station/state")
    assert response.status_code == 200, response.text
    return response.json()


def _status(env) -> dict:
    response = env.client.get("/api/admin/station/status")
    assert response.status_code == 200, response.text
    return response.json()


def _play(env, playlist_id: str, *, mode: str = "now", operation_id: str | None = None):
    body = {"mode": mode, "state_revision": live_revision(env.client)}
    if operation_id:
        body["operation_id"] = operation_id
    return env.client.post(f"/api/admin/playlists/{playlist_id}/play", json=body)


def _socket_engine(env, monkeypatch, *, ok=None):
    """Fake engine that requires the command socket (cold start behaviour)."""

    attempts: list[bool] = []

    def sync_report(expected_ids=None):
        present = env.settings.engine_socket.exists()
        attempts.append(present)
        if not present or (ok is not None and not ok()):
            return {"ok": False, "resolved": 0, "failed": 0, "reply": ""}
        expected = [str(item) for item in (expected_ids or [])]
        return {
            "ok": True,
            "resolved": len(expected),
            "failed": 0,
            "reply": "\n".join(["OK", *(f"ok {item}" for item in expected), "END"]),
        }

    monkeypatch.setattr(env.engine, "sync_report", sync_report)
    return attempts


def _create_socket(env) -> None:
    env.settings.engine_socket.parent.mkdir(parents=True, exist_ok=True)
    env.settings.engine_socket.write_text("", encoding="utf-8")


def _mount(env, present: bool = True) -> None:
    env.icecast.payload = {
        "available": True,
        "mount_present": present,
        "listeners": 1 if present else 0,
        "bitrate": 128,
        "title": None,
        "error": None,
    }


def _start_calls(env) -> int:
    return len(
        [
            call
            for call in env.runner.calls
            if len(call) >= 2
            and call[-2] == "start"
            and call[-1] == env.settings.engine_unit
        ]
    )


# ---------------------------------------------------------------------------
# Migration and startup recovery
# ---------------------------------------------------------------------------


def test_operation_table_migration_preserves_existing_db_and_is_idempotent(settings):
    db.init_db(settings)
    conn = db.open_db(settings)
    try:
        conn.execute("DROP TABLE playback_operations")
        conn.execute(
            "INSERT INTO settings(key, value) VALUES('keep_me', 'yes') "
            "ON CONFLICT(key) DO UPDATE SET value = 'yes'"
        )
        conn.execute("PRAGMA user_version = 7")
        conn.commit()
    finally:
        conn.close()

    db.init_db(settings)
    conn = db.open_db(settings)
    try:
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        columns = {
            row["name"]
            for row in conn.execute("PRAGMA table_info(playback_operations)")
        }
        preserved = db.get_setting(conn, "keep_me")
    finally:
        conn.close()
    assert version == db.SCHEMA_VERSION == 8
    assert {"operation_id", "kind", "phase", "accepted_revision", "required_applied_revision",
            "result_revision", "error_code", "error_message", "superseded_by",
            "idempotency_key"} <= columns
    assert preserved == "yes"

    # A database with the table already present stays intact on re-init.
    db.init_db(settings)
    conn = db.open_db(settings)
    try:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 8
        assert db.get_setting(conn, "keep_me") == "yes"
    finally:
        conn.close()


def test_unfinished_operations_become_recovering_after_backend_restart(env, admin):
    conn = db.open_db(env.settings)
    try:
        now = env.clock.now()
        before_revision = queue_engine.state_revision(conn)
        row, created = playback_operations.create_operation(
            conn, now, "start", desired="playing", operation_id="op_restart_pending"
        )
        assert created and row["phase"] == "accepted"
        playback_operations.update_operation(
            conn, "op_restart_pending", now, phase="preparing_queue"
        )
        conn.commit()
    finally:
        conn.close()

    db.init_db(env.settings)
    conn = db.open_db(env.settings)
    try:
        row = playback_operations.serialize(
            playback_operations.get_operation(conn, "op_restart_pending")
        )
        assert row is not None
        assert row["phase"] == "recovering"
        assert row["operation_id"] == "op_restart_pending"
        assert queue_engine.state_revision(conn) > before_revision
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# Cold start / delayed ACK / stop-start / idempotency
# ---------------------------------------------------------------------------


def test_station_start_stop_responses_expose_application_sync_and_revisions(
    env, admin
):
    _upload(env, "contract-start")
    _create_socket(env)
    _mount(env, True)

    starts_before = _start_calls(env)
    started = env.client.post(
        "/api/admin/station/start",
        json={"operation_id": "op_contract_start"},
    )
    assert started.status_code == 200, started.text
    body = started.json()
    assert body["operation_id"] == "op_contract_start"
    assert body["phase"] in ("preparing_queue", "recovering", "confirmed")
    assert body["application"] in ("applied", "pending")
    assert body["engine_sync"]["application"] == body["application"]
    assert body["engine_synced"] == body["engine_sync"]["acknowledged"]
    assert isinstance(body["state_revision"], int)
    assert isinstance(body["applied_revision"], int)
    assert body["server_time"]
    assert "active_operation" in body
    assert body["last_operation"]["operation_id"] == "op_contract_start"
    assert _start_calls(env) == starts_before + 1

    # Idempotent replay returns the same complete contract without a new start.
    replay = env.client.post(
        "/api/admin/station/start",
        json={"operation_id": "op_contract_start"},
    )
    assert replay.status_code == 200, replay.text
    replay_body = replay.json()
    assert replay_body["operation_id"] == "op_contract_start"
    assert replay_body["application"] in ("applied", "pending")
    assert replay_body["engine_sync"]["application"] == replay_body["application"]
    assert replay_body["engine_synced"] == replay_body["engine_sync"]["acknowledged"]
    assert isinstance(replay_body["state_revision"], int)
    assert isinstance(replay_body["applied_revision"], int)
    assert replay_body["server_time"]
    assert replay_body["last_operation"]["operation_id"] == "op_contract_start"
    assert _start_calls(env) == starts_before + 1

    stopped = env.client.post(
        "/api/admin/station/stop",
        json={"operation_id": "op_contract_stop"},
    )
    assert stopped.status_code == 200, stopped.text
    stop_body = stopped.json()
    assert stop_body["operation_id"] == "op_contract_stop"
    assert stop_body["phase"] == "confirmed"
    assert stop_body["state"] == "off"
    assert stop_body["desired"] == "stopped"
    assert stop_body["application"] == "applied"
    assert stop_body["engine_sync"] == {
        "acknowledged": True,
        "application": "applied",
    }
    assert stop_body["engine_synced"] is True
    assert isinstance(stop_body["state_revision"], int)
    assert isinstance(stop_body["applied_revision"], int)
    assert stop_body["server_time"]
    assert stop_body["active_operation"] is None
    assert stop_body["last_operation"]["operation_id"] == "op_contract_stop"
    assert stop_body["last_operation"]["phase"] == "confirmed"

    # Stop replay stays confirmed/applied without repeating the engine stop.
    stop_calls = len([call for call in env.runner.calls if call[-2] == "stop"])
    stop_replay = env.client.post(
        "/api/admin/station/stop",
        json={"operation_id": "op_contract_stop"},
    )
    assert stop_replay.status_code == 200, stop_replay.text
    stop_replay_body = stop_replay.json()
    assert stop_replay_body["operation_id"] == "op_contract_stop"
    assert stop_replay_body["phase"] == "confirmed"
    assert stop_replay_body["state"] == "off"
    assert stop_replay_body["application"] == "applied"
    assert stop_replay_body["engine_sync"] == {
        "acknowledged": True,
        "application": "applied",
    }
    assert stop_replay_body["engine_synced"] is True
    assert isinstance(stop_replay_body["state_revision"], int)
    assert isinstance(stop_replay_body["applied_revision"], int)
    assert stop_replay_body["server_time"]
    assert stop_replay_body["active_operation"] is None
    assert stop_replay_body["last_operation"]["operation_id"] == "op_contract_stop"
    assert (
        len([call for call in env.runner.calls if call[-2] == "stop"])
        == stop_calls
    )


def test_repeated_cold_starts_are_preparing_queue_then_confirmed_without_errors(
    env, admin, monkeypatch
):
    track = _upload(env, "cold-one")
    playlist = _playlist(env, "Cold loop", [track["id"]])
    env.settings.engine_socket.unlink(missing_ok=True)
    _mount(env, True)
    seen_ids: list[str] = []

    for attempt in range(3):
        env.settings.engine_socket.unlink(missing_ok=True)
        _socket_engine(env, monkeypatch)
        operation_id = f"op_cold_{attempt}"
        response = _play(env, playlist["id"], operation_id=operation_id)
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["started"] is True
        assert body["operation_id"] == operation_id
        assert body["phase"] in ("preparing_queue", "recovering")
        assert body["application"] == "pending"
        assert "error" not in body
        seen_ids.append(body["operation_id"])

        snap = _state(env)
        assert snap["active_operation"]["operation_id"] == operation_id
        assert snap["active_operation"]["phase"] in ("preparing_queue", "recovering")
        assert snap["phase"] in ("preparing_queue", "recovering")
        assert snap["sync"]["pending"] is True
        assert snap["status"] in ("starting", "no_music")
        assert snap["reason"] == "engine_starting"
        status = _status(env)
        assert status["state"] != "error"
        assert status["last_error"] in (None, "")

        # Socket and full ACK arrive; the engine then reports the real track.
        _create_socket(env)
        env.app.state.scheduler.tick()
        play_next(env)
        env.app.state.scheduler.tick()
        confirmed = _state(env)
        assert confirmed["status"] == "on_air"
        assert confirmed["active_operation"] is None
        assert confirmed["last_operation"]["operation_id"] == operation_id
        assert confirmed["last_operation"]["phase"] == "confirmed"
        assert confirmed["last_operation"]["outcome"] == "on_air"
        assert confirmed["sync"]["pending"] is False
        assert _status(env)["last_error"] in (None, "")

        # Stop is confirmed only by desired=stopped/off and gets its own op.
        stop = env.client.post(
            "/api/admin/station/stop",
            json={"operation_id": f"op_stop_{attempt}"},
        )
        assert stop.status_code == 200, stop.text
        stop_body = stop.json()
        assert stop_body["desired"] == "stopped"
        assert stop_body["state"] == "off"
        assert stop_body["operation_id"] == f"op_stop_{attempt}"
        assert stop_body["last_operation"]["kind"] == "stop"
        assert stop_body["last_operation"]["phase"] == "confirmed"
        assert stop_body["last_operation"]["outcome"] == "stopped"

    assert len(set(seen_ids)) == 3


def test_delayed_ack_is_preparing_not_failed_and_recovers_automatically(
    env, admin, monkeypatch
):
    track = _upload(env, "delayed-ack")
    playlist = _playlist(env, "Delayed ack", [track["id"]])
    env.settings.engine_socket.unlink(missing_ok=True)
    _mount(env, True)
    ok = {"value": False}
    _socket_engine(env, monkeypatch, ok=lambda: ok["value"])

    response = env.client.post(
        "/api/admin/station/start", json={"operation_id": "op_delayed"}
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["phase"] == "preparing_queue"
    assert body["engine_sync"]["application"] == "pending"

    # Inside start grace a refused ACK is still preparing_queue, not failed.
    env.clock.advance(2)
    status = _status(env)
    assert status["state"] in ("starting", "no_music")
    assert status["active_operation"]["phase"] in ("preparing_queue", "recovering")
    assert _state(env)["reason"] == "engine_starting"

    # After grace the scheduler enters bounded recovery without a fake success.
    env.clock.advance(9)
    env.app.state.scheduler.tick()
    recovering = _state(env)
    assert recovering["active_operation"] is not None
    assert recovering["active_operation"]["phase"] == "recovering"
    assert recovering["status"] == "starting"
    assert recovering["reason"] == "recovering"
    assert _status(env)["state"] == "starting"
    public = env.client.get("/api/public/now-playing")
    assert public.status_code == 200, public.text
    public_station = public.json()["station"]
    assert public_station["status"] == "starting"
    assert public_station["reason"] == "recovering"
    assert "active_operation" not in public_station
    assert "operation_id" not in public_station

    # Socket appears and the engine finally ACKs; the real track start confirms.
    _create_socket(env)
    ok["value"] = True
    env.app.state.scheduler.tick()
    play_next(env)
    env.app.state.scheduler.tick()
    final = _state(env)
    assert final["status"] == "on_air"
    assert final["active_operation"] is None
    assert final["last_operation"]["operation_id"] == "op_delayed"
    assert final["last_operation"]["phase"] == "confirmed"
    assert _status(env)["last_error"] in (None, "")


def test_stale_ack_is_ignored_without_final_error_and_next_ack_confirms(
    env, admin, monkeypatch
):
    track = _upload(env, "stale-ack")
    playlist = _playlist(env, "Stale ACK", [track["id"]])
    _create_socket(env)
    _mount(env, True)
    calls = {"count": 0}

    def stale_then_full(expected_ids=None):
        calls["count"] += 1
        expected = [str(item) for item in (expected_ids or [])]
        reply = "\n".join(["OK", *(f"ok {item}" for item in expected), "END"])
        if calls["count"] == 1:
            # A newer revision lands while the ACK is in flight: queue_engine
            # must ignore this stale confirmation, not confirm or fail it.
            conn = db.open_db(env.settings)
            try:
                queue_engine.bump_state_revision(conn)
                conn.commit()
            finally:
                conn.close()
        return {
            "ok": True,
            "resolved": len(expected),
            "failed": 0,
            "reply": reply,
        }

    monkeypatch.setattr(env.engine, "sync_report", stale_then_full)
    response = _play(env, playlist["id"], operation_id="op_stale_ack")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["operation_id"] == "op_stale_ack"
    assert body["phase"] in ("preparing_queue", "recovering")
    assert body["application"] == "pending"
    assert "error" not in body

    state = _state(env)
    assert state["active_operation"]["operation_id"] == "op_stale_ack"
    assert state["active_operation"]["phase"] in ("preparing_queue", "recovering")
    assert state["status"] != "error"
    assert _status(env)["last_error"] in (None, "")

    # The next non-stale ACK and the real track start confirm the operation.
    env.app.state.scheduler.tick()
    play_next(env)
    env.app.state.scheduler.tick()
    confirmed = _state(env)
    assert confirmed["status"] == "on_air"
    assert confirmed["last_operation"]["operation_id"] == "op_stale_ack"
    assert confirmed["last_operation"]["phase"] == "confirmed"


def test_genuine_lifecycle_failure_is_failed_with_safe_id_and_no_on_air(env, admin):
    _upload(env, "real-failure")
    env.runner.fail_actions.add("start")
    response = env.client.post(
        "/api/admin/station/start", json={"operation_id": "op_fail_real"}
    )
    assert response.status_code == 502, response.text
    detail = response.json()["detail"]
    assert detail["code"] == "engine_start_failed"
    assert detail["error_id"].startswith("err_")
    assert detail["correlation_id"].startswith("req_")

    state = _state(env)
    assert state["desired"] == "stopped"
    assert state["status"] == "off"
    op = state["last_operation"]
    assert op["operation_id"] == "op_fail_real"
    assert op["phase"] == "failed"
    assert op["error"]["code"] == "engine_start_failed"
    assert "boom" not in op["error"]["message"]
    assert op["error"]["error_id"] == detail["error_id"]
    assert state["active_operation"] is None

    # A new operation can retry after the failure; it gets a fresh id and
    # confirms from the real on-air fact, clearing the old operation error.
    env.runner.fail_actions.discard("start")
    _create_socket(env)
    _mount(env, True)
    retry = env.client.post(
        "/api/admin/station/start", json={"operation_id": "op_fail_retry"}
    )
    assert retry.status_code == 200, retry.text
    assert retry.json()["operation_id"] == "op_fail_retry"
    env.app.state.scheduler.tick()
    play_next(env)
    env.app.state.scheduler.tick()
    final = _state(env)
    assert final["status"] == "on_air"
    assert final["last_operation"]["operation_id"] == "op_fail_retry"
    assert final["last_operation"]["phase"] == "confirmed"
    assert _status(env)["last_error"] in (None, "")


def test_lost_response_idempotent_retry_does_not_duplicate_start_or_sync(env, admin):
    track = _upload(env, "lost-response")
    playlist = _playlist(env, "Lost response", [track["id"]])
    env.settings.engine_socket.unlink(missing_ok=True)
    starts = _start_calls(env)
    syncs = env.engine.sync_calls

    first = _play(env, playlist["id"], operation_id="op_lost_1")
    assert first.status_code == 200, first.text
    first_body = first.json()
    assert first_body["operation_id"] == "op_lost_1"
    assert first_body["phase"] in ("preparing_queue", "recovering")
    starts_after = _start_calls(env)
    syncs_after = env.engine.sync_calls
    assert starts_after == starts + 1

    # The client lost the HTTP response and retries with the same operation id
    # and even its old state_revision: no second side effect, no stale 409.
    replay = env.client.post(
        f"/api/admin/playlists/{playlist['id']}/play",
        json={
            "mode": "now",
            "operation_id": "op_lost_1",
            "state_revision": first_body["state_revision"] - 1,
        },
    )
    assert replay.status_code == 200, replay.text
    replay_body = replay.json()
    assert replay_body["operation_id"] == "op_lost_1"
    assert replay_body["station"]["desired"] == "playing"
    assert _start_calls(env) == starts_after
    assert env.engine.sync_calls == syncs_after

    # Idempotency-Key header behaves the same for station start after stop.
    env.client.post("/api/admin/station/stop", json={"operation_id": "op_stop_lost"})
    starts = _start_calls(env)
    headers = {"Idempotency-Key": "idem-lost-1"}
    one = env.client.post("/api/admin/station/start", headers=headers)
    assert one.status_code == 200, one.text
    one_body = one.json()
    assert one_body["operation_id"].startswith("op_")
    calls = _start_calls(env)
    assert calls == starts + 1
    two = env.client.post("/api/admin/station/start", headers=headers)
    assert two.status_code == 200, two.text
    assert two.json()["operation_id"] == one_body["operation_id"]
    assert _start_calls(env) == calls


def test_concurrent_start_stop_next_and_stale_conflict_have_no_extra_side_effects(
    env, admin, monkeypatch
):
    tracks = [_upload(env, f"concurrent-{index}") for index in range(2)]
    playlist = _playlist(env, "Concurrent A", [tracks[0]["id"]])
    other = _playlist(env, "Concurrent B", [tracks[1]["id"]])
    _create_socket(env)
    _mount(env, True)

    start = env.client.post(
        "/api/admin/station/start", json={"operation_id": "op_conc_start"}
    )
    assert start.status_code == 200, start.text
    stop = env.client.post(
        "/api/admin/station/stop", json={"operation_id": "op_conc_stop"}
    )
    assert stop.status_code == 200, stop.text
    assert stop.json()["state"] == "off"

    conn = db.open_db(env.settings)
    try:
        old = playback_operations.serialize(
            playback_operations.get_operation(conn, "op_conc_start")
        )
        assert old is not None
        assert old["superseded_by"] == "op_conc_stop"
    finally:
        conn.close()

    # Start after stop is a new operation and does not inherit the superseded one.
    again = env.client.post(
        "/api/admin/station/start", json={"operation_id": "op_conc_start_2"}
    )
    assert again.status_code == 200, again.text
    assert again.json()["operation_id"] == "op_conc_start_2"
    assert again.json()["operation_id"] != "op_conc_start"
    env.app.state.scheduler.tick()
    play_next(env)
    env.app.state.scheduler.tick()
    assert _state(env)["status"] == "on_air"

    # Pending next switch carries its operation id and confirms after ACK.
    next_response = _play(env, other["id"], mode="next", operation_id="op_conc_next")
    assert next_response.status_code == 200, next_response.text
    next_body = next_response.json()
    assert next_body["operation_id"] == "op_conc_next"
    state = _state(env)
    assert state["pending_source"]["playlist_id"] == other["id"]
    assert state["pending_source"]["operation_id"] == "op_conc_next"

    # Stale state_revision 409 is rejected before any operation/side effect.
    conn = db.open_db(env.settings)
    try:
        ops_before = conn.execute(
            "SELECT COUNT(*) FROM playback_operations"
        ).fetchone()[0]
    finally:
        conn.close()
    stale = env.client.post(
        f"/api/admin/playlists/{playlist['id']}/play",
        json={
            "mode": "now",
            "operation_id": "op_conc_stale",
            "state_revision": 0,
        },
    )
    assert stale.status_code == 409
    assert stale.json()["detail"]["code"] == "stale_state"
    conn = db.open_db(env.settings)
    try:
        assert (
            conn.execute("SELECT COUNT(*) FROM playback_operations").fetchone()[0]
            == ops_before
        )
        assert playback_operations.get_operation(conn, "op_conc_stale") is None
    finally:
        conn.close()


def test_confirmed_operation_clears_only_its_own_engine_error(env, admin):
    track = _upload(env, "error-owner")
    playlist = _playlist(env, "Error owner", [track["id"]])
    conn = db.open_db(env.settings)
    try:
        now = env.clock.now()
        target, _ = playback_operations.create_operation(
            conn, now, "start", desired="playing", operation_id="op_target_done"
        )
        other, _ = playback_operations.create_operation(
            conn, now, "start", desired="playing", operation_id="op_other_active"
        )
        assert other["operation_id"] and target["operation_id"]
        db.set_setting(conn, "engine_last_error", "unrelated failure")
        db.set_setting(conn, "_engine_last_error_id", "err_unrelated")
        db.set_setting(conn, "_engine_last_error_operation_id", "op_other_active")
        db.set_setting(conn, "_engine_sync_error", "2026-12-16T00:00:00Z")
        db.set_setting(conn, "_engine_sync_error_operation_id", "op_target_done")
        playback_operations.clear_errors_for_operation(conn, "op_target_done")
        assert db.get_setting(conn, "engine_last_error") == "unrelated failure"
        assert db.get_setting(conn, "_engine_last_error_id") == "err_unrelated"
        assert not db.get_setting(conn, "_engine_sync_error")
        conn.commit()
    finally:
        conn.close()
    _ = playlist


# ---------------------------------------------------------------------------
# Review regressions: already_active correlation, non-final active status,
# phase transitions on the revision/SSE channel
# ---------------------------------------------------------------------------


def test_already_active_after_failed_operation_returns_own_confirmed_noop(env, admin):
    track = _upload(env, "already-active-user")
    other_track = _upload(env, "failed-b-track")
    playlist = make_playlist(
        env.client, "Active A", [track["id"]], repeat_mode="all"
    )
    other = _playlist(env, "Failed B", [other_track["id"]])
    _create_socket(env)
    _mount(env, True)
    first = _play(env, playlist["id"], operation_id="op_active_a")
    assert first.status_code == 200, first.text
    env.app.state.scheduler.tick()
    play_next(env)
    env.app.state.scheduler.tick()
    assert _state(env)["status"] == "on_air"

    # B is a real failed playlist_play operation (engine refused the sync);
    # A remains the effective playing source after the pending switch cancels.
    env.engine.sync_ok = False
    failed = _play(env, other["id"], mode="next", operation_id="op_failed_b")
    assert failed.status_code == 502, failed.text
    env.engine.sync_ok = True
    env.app.state.scheduler.tick()
    before = _state(env)
    assert before["status"] == "on_air"
    assert before["last_operation"]["operation_id"] == "op_failed_b"
    assert before["last_operation"]["phase"] == "failed"
    revision_before = before["state_revision"]

    response = env.client.post(
        f"/api/admin/playlists/{playlist['id']}/play",
        json={
            "mode": "now",
            "state_revision": live_revision(env.client),
            "operation_id": "op_already_a",
        },
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == "already_active"
    assert body["started"] is False
    assert body["engine_synced"] is False
    assert body["engine_application"] == "already_active"
    assert body["application"] == "already_active"
    assert "error" not in body
    # The response is about this request's own confirmed no-op, never B's
    # failed phase/error.
    assert body["operation_id"] == "op_already_a"
    assert body["phase"] == "confirmed"
    assert body["operation"]["operation_id"] == "op_already_a"
    assert body["operation"]["phase"] == "confirmed"
    assert body["operation"]["outcome"] == "already_active"
    assert body["operation"]["error"] is None
    assert body["last_operation"]["operation_id"] == "op_already_a"
    assert body["last_operation"]["phase"] == "confirmed"
    assert body["state_revision"] == revision_before

    after = _state(env)
    assert after["state_revision"] == revision_before
    assert after["status"] == "on_air"
    assert after["last_operation"]["operation_id"] == "op_already_a"
    assert after["last_operation"]["phase"] == "confirmed"
    assert after["last_operation"]["error"] is None


def test_transient_active_operation_is_not_final_error_until_failed(
    env, admin, monkeypatch
):
    from dataclasses import replace

    from app.platform import proxy

    track = _upload(env, "transient-status")
    playlist = _playlist(env, "Transient", [track["id"]])
    env.settings.engine_socket.unlink(missing_ok=True)
    _mount(env, True)
    ok = {"value": False}
    _socket_engine(env, monkeypatch, ok=lambda: ok["value"])

    response = env.client.post(
        "/api/admin/station/start", json={"operation_id": "op_transient"}
    )
    assert response.status_code == 200, response.text
    assert response.json()["phase"] == "preparing_queue"

    # Past the start grace, a still-active preparing/recovering operation must
    # not surface a final engine error anywhere.
    env.clock.advance(11)
    env.app.state.scheduler.tick()
    state = _state(env)
    assert state["active_operation"] is not None
    assert state["active_operation"]["phase"] in ("preparing_queue", "recovering")
    assert state["status"] == "starting"
    assert state["reason"] in ("engine_starting", "recovering")
    assert state["sync"]["pending"] is True
    status = _status(env)
    assert status["state"] == state["status"]
    assert status["reason"] == state["reason"]
    assert status["last_error"] in (None, "")

    env.app.state.settings = replace(
        env.app.state.settings, platform_internal_token="platform-state-token"
    )
    health = env.client.get(
        "/api/internal/platform/health",
        headers={"X-VD-Platform-Token": "platform-state-token"},
    )
    assert health.status_code == 200, health.text
    health_body = health.json()
    assert health_body["state"] == state["status"]
    assert health_body["reason"] == state["reason"]
    assert health_body["station"]["state"] == state["status"]
    assert health_body["operation_id"] == state["active_operation"]["operation_id"]
    assert health_body["phase"] == state["active_operation"]["phase"]
    assert health_body["active_operation"]["operation_id"] == state["active_operation"]["operation_id"]
    assert health_body["last_operation"]["operation_id"] == state["active_operation"]["operation_id"]
    assert health_body["state_revision"] == state["state_revision"]
    assert health_body["applied_revision"] == state["applied_revision"]
    assert health_body["detail"]["applied_revision"] == state["applied_revision"]

    enriched = proxy.health_enrichment(
        {
            "desired_state": "playing",
            "maintenance": False,
        },
        {
            "state": "error",
            "desired": "playing",
            "reason": "engine_sync_failed",
            "detail": status,
        },
    )
    assert enriched["status"] == "starting"
    assert enriched["reason"] in ("engine_starting", "recovering")

    public = env.client.get("/api/public/now-playing").json()["station"]
    assert public["status"] == "starting"
    assert public["reason"] == state["reason"]

    # Exhausting the bounded recovery budget turns the operation terminal and
    # the real error reappears with the operation failure and safe message.
    conn = db.open_db(env.settings)
    try:
        db.set_setting(conn, "_engine_recovery_blocked", "1")
        conn.commit()
    finally:
        conn.close()
    terminal = _state(env)
    assert terminal["status"] == "error"
    assert terminal["reason"] == "engine_sync_failed"
    assert terminal["active_operation"] is None
    assert terminal["last_operation"]["operation_id"] == "op_transient"
    assert terminal["last_operation"]["phase"] == "failed"
    assert terminal["last_operation"]["error"]["code"] == "engine_sync_failed"
    assert terminal["last_operation"]["error"]["message"]
    assert "boom" not in terminal["last_operation"]["error"]["message"]
    assert _status(env)["state"] == "error"
    terminal_health = env.client.get(
        "/api/internal/platform/health",
        headers={"X-VD-Platform-Token": "platform-state-token"},
    ).json()
    assert terminal_health["state"] == "error"
    assert terminal_health["reason"] == "engine_sync_failed"
    terminal_public = env.client.get("/api/public/now-playing").json()["station"]
    assert terminal_public["status"] == "error"
    assert terminal_public["reason"] == "engine_sync_failed"


def test_operation_phase_change_bumps_revision_and_converges_with_sse_snapshot(
    env, admin, monkeypatch
):
    from app import api_public
    from app.util import to_iso

    track = _upload(env, "revision-phase")
    playlist = _playlist(env, "Revision phase", [track["id"]])
    env.settings.engine_socket.unlink(missing_ok=True)
    _mount(env, True)
    ok = {"value": False}
    _socket_engine(env, monkeypatch, ok=lambda: ok["value"])

    response = env.client.post(
        "/api/admin/station/start", json={"operation_id": "op_phase_rev"}
    )
    assert response.status_code == 200, response.text
    assert response.json()["phase"] == "preparing_queue"
    env.clock.advance(1)
    prepared = _state(env)
    assert prepared["status"] == "starting"
    assert prepared["reason"] == "engine_starting"
    assert prepared["active_operation"]["phase"] == "preparing_queue"
    revision_prepared = prepared["state_revision"]
    sse_before = api_public._read_revisions(env.app)
    assert sse_before is not None
    assert sse_before[1] == revision_prepared

    # Repeated reads/tick without a phase/status change keep the revision.
    assert _state(env)["state_revision"] == revision_prepared
    env.app.state.scheduler.tick()
    assert _state(env)["state_revision"] == revision_prepared

    # Phase-only transition preparing_queue -> recovering (raw display still
    # "starting") must publish a new revision instead of waiting 15 s.
    conn = db.open_db(env.settings)
    try:
        db.set_setting(conn, "_engine_suspect_since", to_iso(env.clock.now()))
        conn.commit()
    finally:
        conn.close()
    recovering = _state(env)
    assert recovering["active_operation"]["phase"] == "recovering"
    assert recovering["status"] == "starting"
    assert recovering["reason"] == "recovering"
    assert recovering["state_revision"] == revision_prepared + 1
    assert _state(env)["state_revision"] == revision_prepared + 1
    sse_after = api_public._read_revisions(env.app)
    assert sse_after is not None
    assert sse_after[1] == recovering["state_revision"]
    assert sse_after[1] != sse_before[1]
    public = env.client.get("/api/public/now-playing").json()
    assert public["station"]["state_revision"] == recovering["state_revision"]
    assert public["station"]["status"] == "starting"
    assert public["station"]["reason"] == "recovering"
    status = _status(env)
    assert status["state"] == recovering["status"]
    assert status["reason"] == recovering["reason"]

    # Confirmation is another real phase change and is visible in every
    # snapshot/SSE revision signal.
    _create_socket(env)
    ok["value"] = True
    env.app.state.scheduler.tick()
    play_next(env)
    env.app.state.scheduler.tick()
    confirmed = _state(env)
    assert confirmed["status"] == "on_air"
    assert confirmed["active_operation"] is None
    assert confirmed["last_operation"]["operation_id"] == "op_phase_rev"
    assert confirmed["last_operation"]["phase"] == "confirmed"
    assert confirmed["state_revision"] > recovering["state_revision"]
    sse_confirmed = api_public._read_revisions(env.app)
    assert sse_confirmed is not None
    assert sse_confirmed[1] == confirmed["state_revision"]
    public_confirmed = env.client.get("/api/public/now-playing").json()
    assert public_confirmed["station"]["state_revision"] == confirmed["state_revision"]
    assert public_confirmed["station"]["status"] == "on_air"
    _ = playlist
