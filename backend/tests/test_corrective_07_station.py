"""VD-RADIO-HOTFIX-07: AIR-01 recovery contract and STATE-01 status revisions.

AIR-01: re-selecting the already-current playlist must not answer
``already_active`` while the station is provably not serving audio. The healthy
(and still-starting) case stays an idempotent no-op; a proven fault is
reconciled through the existing engine sync and, only when necessary, the same
bounded controlled restart the scheduler uses.

STATE-01: a real station status transition (``starting`` → ``reconnecting`` →
``error`` → ``on_air``) must bump the existing ``state_revision`` that SSE and
the admin control already watch, without inflating it on unchanged reads/ticks.
"""

from __future__ import annotations

from tests.helpers import live_revision

from dataclasses import replace

from app import db, queue_engine, randomness
from app.util import to_iso
from tests.helpers import make_playlist, play_next, upload_and_get, write_mp3


def _upload(env, name: str, seconds: float = 1.0) -> dict:
    return upload_and_get(
        env.client,
        write_mp3(
            env.settings.music_dir.parent / f"{name}.mp3",
            title=name,
            seconds=seconds,
        ),
    )


def _play(env, playlist_id: str, mode: str = "now"):
    response = env.client.post(
        f"/api/admin/playlists/{playlist_id}/play", json={"mode": mode, "state_revision": live_revision(env.client)}
    )
    assert response.status_code == 200, response.text
    return response.json()


def _status(env) -> dict:
    response = env.client.get("/api/admin/station/status")
    assert response.status_code == 200, response.text
    return response.json()


def _state(env) -> dict:
    response = env.client.get("/api/admin/station/state")
    assert response.status_code == 200, response.text
    return response.json()


def _mount(env, present: bool = True) -> None:
    env.icecast.payload = {
        "available": True,
        "mount_present": present,
        "listeners": 1 if present else 0,
        "bitrate": 128,
        "title": None,
        "error": None,
    }


def _playback_state(env) -> dict | None:
    conn = db.open_db(env.settings)
    try:
        row = conn.execute(
            "SELECT * FROM playback_state WHERE singleton = 1"
        ).fetchone()
        return dict(row) if row is not None else None
    finally:
        conn.close()


def _cycle(env, playlist_id: str) -> dict:
    conn = db.open_db(env.settings)
    try:
        return dict(
            db.get_json_setting(conn, f"_cycle:playlist:{playlist_id}", {}) or {}
        )
    finally:
        conn.close()


def _unit_calls(env, action: str) -> int:
    """systemctl calls for the engine unit; ``is-active`` probes are ignored."""

    return len(
        [
            call
            for call in env.runner.calls
            if len(call) >= 2 and call[-2] == action and call[-1] == env.settings.engine_unit
        ]
    )


def _revisions(env) -> tuple[int, int, int]:
    conn = db.open_db(env.settings)
    try:
        return (
            queue_engine.state_revision(conn),
            queue_engine.queue_revision(conn),
            queue_engine.history_revision(conn),
        )
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# AIR-01: a stalled engine must really be recovered
# ---------------------------------------------------------------------------


def test_stalled_engine_reselect_runs_bounded_recovery(env, admin):
    tracks = [_upload(env, f"stall-{index}") for index in range(3)]
    playlist = make_playlist(
        env.client, "Зависший", [track["id"] for track in tracks], repeat_mode="all"
    )
    first = _play(env, playlist["id"])
    assert first["started"] is True
    _mount(env, True)
    play_next(env)
    cycle_before = _cycle(env, playlist["id"])
    assert cycle_before.get("cycle") == 1
    assert cycle_before.get("started_ids")

    # Far beyond the expected end of the current instance: a proven hang, not
    # a cold start that would still be inside the start grace.
    env.clock.advance(70)
    before = _status(env)
    assert before["state"] == "error"
    assert before["reason"] == "playback_stalled"
    restarts = _unit_calls(env, "restart")
    sync_calls = env.engine.sync_calls

    body = _play(env, playlist["id"])

    assert body["started"] is False
    assert body["status"] == "switching"
    assert body["recovery"]["attempted"] is True
    assert body["recovery"]["action"] == "restarted"
    assert body["recovery"]["reason"] == "playback_stalled"
    assert body["recovery"]["engine_synced"] is True
    assert body["engine_synced"] is True
    assert body["station"]["desired"] == "playing"
    # The existing controlled restart was used exactly once, and the queue was
    # reconciled with the freshly restarted engine.
    assert _unit_calls(env, "restart") == restarts + 1
    assert env.engine.sync_calls > sync_calls
    # The musical cycle is programming state: a hang repair must not reset it.
    assert _cycle(env, playlist["id"]) == cycle_before

    # Boundary: a second click right after the restart still names the same
    # fault internally but must obey the shared cooldown instead of hammering
    # the unit; the active recovery operation is presented as non-final.
    env.clock.advance(70)
    stalled_again = _status(env)
    assert stalled_again["state"] == "starting"
    assert stalled_again["reason"] == "recovering"
    assert stalled_again["active_operation"] is not None
    assert stalled_again["active_operation"]["phase"] in ("preparing_queue", "recovering")
    conn = db.open_db(env.settings)
    try:
        db.set_setting(conn, "_last_engine_recovery", to_iso(env.clock.now()))
        conn.commit()
    finally:
        conn.close()
    repeats = _unit_calls(env, "restart")
    repeated = _play(env, playlist["id"])
    assert repeated["recovery"]["attempted"] is True
    assert repeated["recovery"]["action"] == "pending"
    assert repeated["recovery"]["blocked"] == "cooldown"
    assert _unit_calls(env, "restart") == repeats


def test_healthy_on_air_reselect_stays_idempotent(env, admin, monkeypatch):
    tracks = [_upload(env, f"air-{index}") for index in range(3)]
    playlist = make_playlist(
        env.client,
        "Здоровый",
        [track["id"] for track in tracks],
        shuffle=True,
        repeat_mode="all",
    )
    # A configured source makes the entropy prefetch reachable, so an empty
    # call list proves the repeated selection did not become a new shuffle.
    env.app.state.settings = replace(
        env.app.state.settings, lfdr_api_url="https://lfdr.test/qrng_api/qrng"
    )
    env.app.state.station.settings = env.app.state.settings
    prefetches: list[int] = []
    monkeypatch.setattr(
        randomness, "prefetch", lambda _settings, target=0: prefetches.append(target)
    )

    _play(env, playlist["id"])
    _mount(env, True)
    play_next(env)
    before = _state(env)
    assert before["status"] == "on_air"
    playback_before = _playback_state(env)
    assert playback_before is not None and playback_before["track_id"]
    cycle_before = _cycle(env, playlist["id"])
    revisions_before = _revisions(env)
    sync_calls = env.engine.sync_calls
    restarts = _unit_calls(env, "restart")
    prefetches.clear()

    second = _play(env, playlist["id"])
    third = _play(env, playlist["id"])

    assert second["status"] == "already_active"
    assert third["status"] == "already_active"
    assert second["started"] is False and third["started"] is False
    assert second["engine_synced"] is False
    assert second["engine_application"] == "already_active"
    assert second["recovery"] == {
        "attempted": False,
        "action": "none",
        "reason": "playing",
    }
    after = _state(env)
    assert after["state_revision"] == before["state_revision"]
    assert after["effective_source"] == before["effective_source"]
    assert after["selected_playlist_id"] == before["selected_playlist_id"]
    assert after["pending_source"] is None
    assert _playback_state(env) == playback_before
    assert _cycle(env, playlist["id"]) == cycle_before
    assert _revisions(env) == revisions_before
    assert env.engine.sync_calls == sync_calls
    assert _unit_calls(env, "restart") == restarts
    assert prefetches == []


def test_inactive_unit_reselect_starts_engine_via_existing_path(env, admin):
    tracks = [_upload(env, f"unit-{index}") for index in range(2)]
    playlist = make_playlist(
        env.client, "Упавший юнит", [track["id"] for track in tracks], repeat_mode="all"
    )
    _mount(env, True)
    _play(env, playlist["id"])
    play_next(env)

    # The engine process exited while the station still wants to play.
    env.runner.units[env.settings.engine_unit] = "inactive"
    env.station.invalidate_unit_cache()
    env.station.invalidate_engine_instance()
    starts = _unit_calls(env, "start")
    restarts = _unit_calls(env, "restart")

    body = _play(env, playlist["id"])

    assert body["started"] is True
    assert body["status"] == "switching"
    assert body["recovery"]["attempted"] is True
    assert body["recovery"]["action"] == "started"
    assert body["engine_synced"] is True
    assert body["station"]["desired"] == "playing"
    assert _unit_calls(env, "start") == starts + 1
    assert _unit_calls(env, "restart") == restarts


def test_sync_failure_reselect_reconciles_without_restart(env, admin):
    tracks = [_upload(env, f"sync-{index}") for index in range(2)]
    playlist = make_playlist(
        env.client, "Синхронизация", [track["id"] for track in tracks], repeat_mode="all"
    )
    _mount(env, True)
    env.engine.sync_ok = False
    started = _play(env, playlist["id"])
    assert started["engine_application"] == "pending"
    # Exhaust the bounded recovery budget: only then is the sync failure a
    # terminal operation failure and a final station error.
    conn = db.open_db(env.settings)
    try:
        db.set_setting(conn, "_engine_recovery_blocked", "1")
        conn.commit()
    finally:
        conn.close()
    env.clock.advance(10.5)
    env.app.state.scheduler.tick()
    failed = _status(env)
    assert failed["state"] == "error"
    assert failed["reason"] == "engine_sync_failed"
    assert failed["active_operation"] is None
    assert failed["last_operation"]["phase"] == "failed"

    env.engine.sync_ok = True
    restarts = _unit_calls(env, "restart")
    sync_calls = env.engine.sync_calls

    body = _play(env, playlist["id"])

    assert body["recovery"]["attempted"] is True
    assert body["recovery"]["action"] == "reconciled"
    assert body["recovery"]["reason"] == "engine_sync_failed"
    assert body["recovery"]["engine_synced"] is True
    assert body["engine_synced"] is True
    assert body["engine_application"] == "applied"
    # A stale sync failure is repaired by reconciliation: the engine was not
    # restarting and must not be interrupted.
    assert _unit_calls(env, "restart") == restarts
    assert env.engine.sync_calls == sync_calls + 1
    conn = db.open_db(env.settings)
    try:
        assert not db.get_setting(conn, "_engine_sync_error")
    finally:
        conn.close()
    assert body["station"]["state"] != "error"


# ---------------------------------------------------------------------------
# STATE-01: real status transitions reach the existing revision channel
# ---------------------------------------------------------------------------


def test_status_transitions_bump_existing_state_revision(env, admin):
    tracks = [_upload(env, f"state-{index}") for index in range(3)]
    playlist = make_playlist(
        env.client, "Статусы", [track["id"] for track in tracks], repeat_mode="all"
    )
    _play(env, playlist["id"])
    baseline = _state(env)["state_revision"]
    restarts = _unit_calls(env, "restart")

    # Cold start, no mount yet: the same "starting" status on repeated ticks
    # must not inflate the revision.
    env.app.state.scheduler.tick()
    assert _state(env)["state_revision"] == baseline
    env.app.state.scheduler.tick()
    assert _state(env)["state_revision"] == baseline

    # starting -> reconnecting: a real transition the playlist page used to see
    # only through its 15 s fallback poll.
    env.clock.advance(31)
    env.app.state.scheduler.tick()
    reconnecting = _state(env)
    assert reconnecting["status"] == "reconnecting"
    assert reconnecting["reason"] == "mount_missing"
    # One bump for the status transition and one for the real non-terminal
    # operation phase change preparing_queue -> recovering.
    assert reconnecting["state_revision"] == baseline + 2
    env.app.state.scheduler.tick()
    assert _state(env)["state_revision"] == baseline + 2

    # reconnecting -> no_music once the mount is back but no instance has
    # started yet.
    _mount(env, True)
    env.app.state.scheduler.tick()
    silent = _state(env)
    assert silent["status"] == "no_music"
    assert silent["state_revision"] == reconnecting["state_revision"] + 1

    # no_music -> on_air when the engine really starts a track. The confirmed
    # track start is itself a state fact, so this step may add more than the
    # single status transition bump.
    play_next(env)
    on_air = _state(env)
    assert on_air["status"] == "on_air"
    assert on_air["state_revision"] > silent["state_revision"]

    # on_air -> error (engine_sync_failed): a real engine refusal, not a start
    # grace artefact. A forced resend proves it the same way production does.
    env.engine.sync_report_result = {
        "ok": False,
        "reply": "",
        "resolved": 0,
        "failed": 0,
        "error": "engine_unavailable",
    }
    conn = db.open_db(env.settings)
    try:
        assert (
            queue_engine.sync_engine(
                conn, env.settings, env.engine, now=env.clock.now(), force=True
            )
            is False
        )
    finally:
        conn.close()
    env.app.state.scheduler.tick()
    error = _state(env)
    assert error["status"] == "error"
    assert error["reason"] == "engine_sync_failed"
    assert error["state_revision"] == on_air["state_revision"] + 1
    # The existing consumer payload carries the same transition and revision,
    # so no second channel is needed.
    public = env.client.get("/api/public/now-playing").json()
    assert public["station"]["status"] == "error"
    assert public["station"]["reason"] == "engine_sync_failed"
    assert public["station"]["state_revision"] == error["state_revision"]

    # error -> on_air when the engine accepts the queue again.
    env.engine.sync_report_result = None
    env.app.state.scheduler.tick()
    recovered = _state(env)
    assert recovered["status"] == "on_air"
    assert recovered["state_revision"] == error["state_revision"] + 1

    # Reading never inflates the revision.
    stable = _state(env)["state_revision"]
    for _ in range(3):
        assert _state(env)["state_revision"] == stable
        assert _status(env)["state"] == "on_air"
    assert _state(env)["state_revision"] == stable
    # Purely suspicious ticks without a status change do not restart a healthy
    # engine either.
    assert _unit_calls(env, "restart") == restarts
