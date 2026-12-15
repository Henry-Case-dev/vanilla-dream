"""VD-RADIO-CORRECTIVE-06 (QUEUE-01..05): queue/engine lifecycle regressions.

Every test drives the real entrypoints (admin API, the internal engine callback,
``queue_engine.sync_engine``) and asserts observable state: queue rows, history,
the applied/persisted revisions and the on-air projection.
"""

from __future__ import annotations

from tests.helpers import live_revision

import threading

from app import db, queue_engine
from app.config import SYSTEM_PLAYLIST_ID
from tests.helpers import make_playlist, play_next, upload_and_get, write_mp3


def _upload(env, name: str, *, seconds: float = 1.0) -> dict:
    return upload_and_get(
        env.client,
        write_mp3(
            env.settings.music_dir.parent / f"{name}.mp3",
            seconds=seconds,
            title=name,
        ),
    )


def _settings_update(env, **values) -> dict:
    response = env.client.put("/api/admin/settings", json=values)
    assert response.status_code == 200, response.text
    return response.json()


def _mode(env, mode: str, playlist_id: str | None = None) -> dict:
    body = {"mode": mode}
    if playlist_id:
        body["playlist_id"] = playlist_id
    response = env.client.put("/api/admin/station/mode", json={"state_revision": live_revision(env.client), **(body)})
    assert response.status_code == 200, response.text
    return response.json()


def _open(env):
    return db.open_db(env.settings)


def _engine_ids(env) -> list[str]:
    return [
        line.split("\t", 1)[0]
        for line in env.settings.engine_queue_file.read_text(encoding="utf-8").splitlines()
        if line
    ]


def _reply(statuses: list[tuple[str, str]]) -> str:
    return "\n".join(
        ["OK", *(f"{status} {identifier}" for status, identifier in statuses), "END"]
    )


def _start_pass(
    env, count: int = 4, *, depth: int = 2, repeat_mode: str = "all"
) -> tuple[list[dict], dict]:
    """Play a real playlist source and fill the automatic window."""

    env.icecast.payload["mount_present"] = True
    _settings_update(env, queue_depth=depth)
    tracks = [_upload(env, f"c06-{index}") for index in range(count)]
    playlist = make_playlist(
        env.client,
        "C06 pass",
        [track["id"] for track in tracks],
        repeat_mode=repeat_mode,
    )
    _mode(env, "playlist", playlist["id"])
    started = env.client.post("/api/admin/station/start")
    assert started.status_code == 200, started.text
    env.app.state.scheduler.tick()
    return tracks, playlist


def _queue_items(env) -> list[dict]:
    return env.client.get("/api/admin/queue").json()["items"]


def _start_head(env, position_id: str) -> dict:
    """Report a real track start exactly as Liquidsoap does."""

    timestamp = env.clock.now().timestamp()
    response = env.client.post(
        "/api/internal/engine/track-start",
        data={
            "f": str(env.settings.queue_link_dir / f"{position_id}.mp3"),
            "ts": f"{timestamp:.3f}",
        },
        headers={"X-Internal-Token": env.internal_token},
    )
    return {"status_code": response.status_code, "body": response.json()}


def _position_track(conn, position_id: str) -> str:
    row = conn.execute(
        "SELECT track_id FROM queue_positions WHERE id = ?", (position_id,)
    ).fetchone()
    return str(row["track_id"]) if row is not None else ""


# ---------------------------------------------------------------------------
# QUEUE-01: a stale ACK must not lose the positions the engine really accepted
# ---------------------------------------------------------------------------


def test_stale_ack_keeps_engine_accepted_positions_for_their_start(env, admin):
    tracks, _playlist = _start_pass(env, count=4, depth=2)
    accepted_ids = _engine_ids(env)
    assert len(accepted_ids) >= 2
    conn = _open(env)
    try:
        # No earlier correlation for this window: everything below is produced
        # by the ACK that arrives late.
        db.set_json_setting(conn, queue_engine.ENGINE_CORRELATION_KEY, {})
        conn.commit()
        assert not db.get_json_setting(conn, queue_engine.ENGINE_CORRELATION_KEY, {})
        applied_before = db.get_setting(conn, "applied_revision")
        applied_record_before = db.get_setting(conn, queue_engine.ENGINE_APPLIED_KEY)
        instance = db.get_setting(conn, "_engine_instance") or ""
        deleted_track = _position_track(conn, accepted_ids[0])
    finally:
        conn.close()

    entered = threading.Event()
    release = threading.Event()
    snapshot_ids: list[str] = []
    synced: list[bool] = []

    class SlowEngine:
        def sync_report(self, expected_ids=None):
            snapshot_ids.extend(list(expected_ids or []))
            entered.set()
            assert release.wait(10.0), "test did not release the engine"
            return {
                "ok": True,
                "reply": _reply(
                    [("ok", identifier) for identifier in expected_ids or []]
                ),
            }

    sync_conn = _open(env)

    def run_sync():
        try:
            synced.append(
                queue_engine.sync_engine(
                    sync_conn,
                    env.settings,
                    SlowEngine(),
                    force=True,
                    sync_state={},
                )
            )
        finally:
            sync_conn.close()

    worker = threading.Thread(target=run_sync, daemon=True)
    worker.start()
    assert entered.wait(5.0), "sync never reached the engine call"

    # While the ACK is in flight another request changes the queue: the head
    # position is deleted and a manual play-now position takes the lead.
    edit_conn = _open(env)
    try:
        edit_conn.execute(
            "DELETE FROM queue_positions WHERE id = ?", (accepted_ids[0],)
        )
        queue_engine.bump_state_revision(edit_conn)
        edit_conn.commit()
        manual_id = queue_engine.enqueue_manual(
            edit_conn, env.settings, tracks[2]["id"], "play-now", env.clock.now()
        )
    finally:
        edit_conn.close()

    release.set()
    worker.join(10.0)
    assert not worker.is_alive()
    assert synced == [False], "a stale ACK must never confirm the new revision"
    assert snapshot_ids[: len(accepted_ids)] == accepted_ids

    conn = _open(env)
    try:
        # The new revision is not confirmed by the stale ACK.
        assert db.get_setting(conn, "applied_revision") == applied_before
        assert (
            db.get_setting(conn, queue_engine.ENGINE_APPLIED_KEY)
            == applied_record_before
        )
        manual_state = conn.execute(
            "SELECT state FROM queue_positions WHERE id = ?", (manual_id,)
        ).fetchone()
        assert manual_state is None or manual_state["state"] != "prepared"
        # But the accepted positions are recorded for the real start callback,
        # tied to the engine instance that holds them.
        data = db.get_json_setting(conn, queue_engine.ENGINE_CORRELATION_KEY, {})
        assert accepted_ids[0] in data
        assert accepted_ids[1] in data
        assert str(data[accepted_ids[0]]["instance"]) == str(instance)
        assert (
            manual_id not in data
        ), "a position that never left the backend is not trusted"
        assert str(data[accepted_ids[0]]["track_id"]) == deleted_track
        version = list(data[accepted_ids[0]]["version"])
        assert version[1], "the audio version of the accepted request is kept"
    finally:
        conn.close()

    # The real start of the removed position is now handled consistently.
    started = _start_head(env, accepted_ids[0])
    assert started["status_code"] == 200, started
    assert started["body"]["status"] == "ok"

    conn = _open(env)
    try:
        assert conn.execute(
            "SELECT COUNT(*) FROM history WHERE position_id = ?", (accepted_ids[0],)
        ).fetchone()[0] == 1
        state = conn.execute(
            "SELECT position_id FROM playback_state WHERE singleton = 1"
        ).fetchone()
        assert state["position_id"] == accepted_ids[0]
        # The start did not resurrect the composition into the future queue.
        resurrected = conn.execute(
            "SELECT COUNT(*) FROM queue_positions WHERE state IN ('pending','prepared') "
            "AND manual = 0 AND track_id = ?",
            (deleted_track,),
        ).fetchone()[0]
        assert resurrected == 0
    finally:
        conn.close()

    # A replayed callback stays a duplicate, never a second history row.
    again = _start_head(env, accepted_ids[0])
    assert again["status_code"] == 200, again
    assert again["body"]["status"] == "duplicate"
    conn = _open(env)
    try:
        assert conn.execute(
            "SELECT COUNT(*) FROM history WHERE position_id = ?", (accepted_ids[0],)
        ).fetchone()[0] == 1
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# QUEUE-02: an unchanged engine window still confirms the applied revision
# ---------------------------------------------------------------------------


def test_unchanged_window_confirms_applied_revision_without_resend(env, admin):
    _start_pass(env, count=5, depth=3)
    items = _queue_items(env)
    assert len(items) >= 3
    far = items[2]["id"]  # beyond ENGINE_PREFETCH: the live window is untouched

    conn = _open(env)
    try:
        calls_before = env.engine.sync_calls
        state_before = queue_engine.state_revision(conn)
        applied_before = int(db.get_setting(conn, "applied_revision") or 0)
    finally:
        conn.close()

    # A real queue edit that only changes the far part of the window.
    response = env.client.patch(f"/api/admin/queue/{far}", json={"move_to": 2})
    assert response.status_code == 200, response.text
    payload = response.json()
    assert env.engine.sync_calls == calls_before, "an unchanged window must not be resent"

    conn = _open(env)
    try:
        state_after = queue_engine.state_revision(conn)
        applied_after = int(db.get_setting(conn, "applied_revision") or 0)
        in_process = int(env.app.state.sync_state.get("applied_revision") or 0)
    finally:
        conn.close()
    assert state_after > state_before, "the edit really changed the state revision"
    assert payload["engine_synced"] is True
    # A logically successful operation is not left "pending" forever.
    assert applied_after >= state_after
    assert applied_before < state_after
    assert payload["applied_revision"] is not None
    assert int(payload["applied_revision"]) >= state_after
    assert in_process >= state_after


def test_changed_window_never_confirms_without_ack(env, admin):
    _start_pass(env, count=4, depth=2)
    ids = _engine_ids(env)
    assert len(ids) >= 2
    conn = _open(env)
    try:
        queue_engine.move_position(conn, ids[0], 1)  # the live head really changes
        conn.commit()
        state_now = queue_engine.state_revision(conn)
        env.engine.sync_report_result = {
            "ok": True,
            "reply": _reply([("fail", ids[1]), ("ok", ids[0])]),
        }
        assert (
            queue_engine.sync_engine(
                conn, env.settings, env.engine, force=True, sync_state={}
            )
            is False
        )
        applied = int(db.get_setting(conn, "applied_revision") or 0)
        assert applied < state_now, "no ACK means no confirmation of the new revision"
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# QUEUE-03: in_current_cycle reflects the actual pass composition
# ---------------------------------------------------------------------------


def _add_tracks(env, playlist_id: str, track_ids: list[str]) -> dict:
    response = env.client.post(
        f"/api/admin/playlists/{playlist_id}/tracks", json={"track_ids": track_ids, "state_revision": live_revision(env.client)}
    )
    assert response.status_code == 200, response.text
    return response.json()


def test_added_track_membership_comes_from_the_pass_composition(env, admin):
    tracks, playlist = _start_pass(env, count=4, depth=2)
    # The automatic window is full and does not contain the newcomer.
    window_before = [item["track"]["id"] for item in _queue_items(env)]
    assert len(window_before) == 2

    newcomer = _upload(env, "c06-late")
    body = _add_tracks(env, playlist["id"], [newcomer["id"]])
    assert body["added"] == 1
    assert body["in_current_cycle"] is True
    assert body["in_current_cycle_items"] == [
        {"track_id": newcomer["id"], "in_current_cycle": True}
    ]

    conn = _open(env)
    try:
        state = db.get_json_setting(conn, f"_cycle:playlist:{playlist['id']}", {})
        order = {str(item) for item in state.get("order") or []}
        remaining = {str(item) for item in state.get("remaining") or []}
        # The claim is true because the pass really contains the composition,
        # not because a source is active or a sync succeeded.
        assert newcomer["id"] in order
        assert newcomer["id"] in remaining
        assert newcomer["id"] not in set(window_before)
    finally:
        conn.close()

    # An engine that cannot confirm the window does not change the pass fact:
    # the report is a cycle fact, the ``application`` field is the sync fact.
    env.engine.sync_ok = False
    next(iter(env.settings.queue_link_dir.glob("*.mp3"))).unlink()
    second = _upload(env, "c06-late-2")
    pending = _add_tracks(env, playlist["id"], [second["id"]])
    assert pending["added"] == 1
    assert pending["application"] == "error"
    assert pending["error"] == "engine_sync_failed"
    assert pending["engine_synced"] is False
    assert pending["in_current_cycle"] is True


def test_added_track_membership_is_false_for_a_non_program_playlist(env, admin):
    tracks, _playing = _start_pass(env, count=3, depth=2)
    other = make_playlist(env.client, "C06 idle", [tracks[0]["id"]])
    newcomer = _upload(env, "c06-idle-late")
    body = _add_tracks(env, other["id"], [newcomer["id"]])
    assert body["added"] == 1
    # The station is playing and a source is active, but this playlist has no
    # current pass: nothing may be reported as included.
    assert body["in_current_cycle"] is False
    assert body["in_current_cycle_items"] == [
        {"track_id": newcomer["id"], "in_current_cycle": False}
    ]


def _batch_duplicate_upload(env, title: str, batch_id: str) -> None:
    """Upload bytes identical to an existing library track: a pending decision."""

    path = write_mp3(env.settings.music_dir.parent / f"dup-{title}.mp3", title=title)
    response = env.client.post(
        "/api/admin/tracks/upload",
        files={"file": (path.name, path.read_bytes(), "audio/mpeg")},
        data={"batch_id": batch_id},
    )
    assert response.status_code == 202, response.text


def test_batch_save_reports_per_track_cycle_membership(env, admin):
    env.icecast.payload["mount_present"] = True
    _settings_update(env, queue_depth=2)
    [_upload(env, f"c06-lib-{index}") for index in range(4)]
    _mode(env, "playlist", SYSTEM_PLAYLIST_ID)
    assert env.client.post("/api/admin/station/start").status_code == 200
    play_next(env)
    env.app.state.scheduler.tick()

    batch_id = "c06batchper"
    # Two duplicate uploads wait for a decision in one batch; "save" keeps them
    # as separate copies.
    _batch_duplicate_upload(env, "c06-lib-0", batch_id)
    _batch_duplicate_upload(env, "c06-lib-1", batch_id)

    saved = env.client.post(
        f"/api/admin/uploads/batch/{batch_id}/decide", json={"action": "save"}
    )
    assert saved.status_code == 200, saved.text
    body = saved.json()
    assert body["processed"] == 2
    saved_ids = {item["metadata"]["saved_track_id"] for item in body["batch"]["items"]}
    assert len(saved_ids) == 2
    assert body["in_current_cycle"] is True
    assert {item["track_id"] for item in body["in_current_cycle_items"]} == saved_ids
    assert all(item["in_current_cycle"] for item in body["in_current_cycle_items"])
    for item in body["batch"]["items"]:
        assert item["in_current_cycle"] is True


def test_library_upload_is_not_in_cycle_while_another_playlist_programs(env, admin):
    library_tracks = [_upload(env, f"c06-foreign-{index}") for index in range(3)]
    playlist = make_playlist(
        env.client, "C06 other", [track["id"] for track in library_tracks]
    )
    env.icecast.payload["mount_present"] = True
    _mode(env, "playlist", playlist["id"])
    assert env.client.post("/api/admin/station/start").status_code == 200
    play_next(env)

    path = write_mp3(
        env.settings.music_dir.parent / "c06-foreign-new.mp3", title="c06-foreign-new"
    )
    response = env.client.post(
        "/api/admin/tracks/upload",
        files={"file": (path.name, path.read_bytes(), "audio/mpeg")},
        data={"batch_id": "c06batchforeign"},
    )
    assert response.status_code == 201, response.text
    body = response.json()
    # The library is not the program source and no library transition is armed,
    # so the saved track is not part of the station's current cycle.
    assert body["application"] == "saved"
    assert body["in_current_cycle"] is False


# ---------------------------------------------------------------------------
# QUEUE-04: a manual insertion must not hide the unplayed pass remainder
# ---------------------------------------------------------------------------


def test_manual_insert_does_not_hide_unplayed_pass_remainder(env, admin):
    tracks, playlist = _start_pass(env, count=5, depth=2)
    assert play_next(env)["track"]["id"] == tracks[0]["id"]
    assert play_next(env)["track"]["id"] == tracks[1]["id"]

    conn = _open(env)
    try:
        state = db.get_json_setting(conn, f"_cycle:playlist:{playlist['id']}", {})
        remaining = [str(item) for item in state.get("remaining") or []]
        assert remaining, "the pass still has unplayed tracks"
        target = remaining[0]
        before = queue_engine.pass_remainder(conn, env.settings)
    finally:
        conn.close()
    assert before["source_key"] == f"playlist:{playlist['id']}"
    assert target in {item["track_id"] for item in before["items"]}

    # A manual play-now of a composition that still belongs to the pass.
    conn = _open(env)
    try:
        manual_position = queue_engine.enqueue_manual(
            conn, env.settings, target, "play-now", env.clock.now()
        )
    finally:
        conn.close()
    started = _start_head(env, manual_position)
    assert started["status_code"] == 200, started
    assert started["body"]["status"] == "ok"

    conn = _open(env)
    try:
        after = queue_engine.pass_remainder(conn, env.settings)
        assert (
            conn.execute(
                "SELECT COUNT(*) FROM history WHERE position_id = ?", (manual_position,)
            ).fetchone()[0]
            == 1
        )
    finally:
        conn.close()
    # The manual instance did not consume the pass: the remainder is unchanged
    # and still reports the unplayed composition.
    assert after["source_key"] == f"playlist:{playlist['id']}"
    assert after["total"] == before["total"]
    assert {item["track_id"] for item in after["items"]} == {
        item["track_id"] for item in before["items"]
    }
    assert target in {item["track_id"] for item in after["items"]}


# ---------------------------------------------------------------------------
# QUEUE-05: correlation cleanup keeps records that can still be confirmed
# ---------------------------------------------------------------------------


def test_correlation_cleanup_keeps_a_record_whose_start_may_still_arrive(env, admin):
    tracks = [_upload(env, f"c06-corr-{index}") for index in range(24)]
    playlist = make_playlist(
        env.client, "C06 corr", [track["id"] for track in tracks], repeat_mode="all"
    )
    env.icecast.payload["mount_present"] = True
    _settings_update(env, queue_depth=2)
    _mode(env, "playlist", playlist["id"])
    assert env.client.post("/api/admin/station/start").status_code == 200
    env.app.state.scheduler.tick()

    conn = _open(env)
    try:
        assert queue_engine.sync_engine(
            conn, env.settings, env.engine, force=True, sync_state={}
        )
        victim = _engine_ids(env)[0]
        # The engine holds this request but the desired queue already dropped
        # it: only the correlation can map the start back.
        conn.execute("DELETE FROM queue_positions WHERE id = ?", (victim,))
        queue_engine.bump_queue_revision(conn)
        conn.commit()
        assert queue_engine.position_recoverable_by_correlation(conn, victim) is True

        # Many later windows are written; the old fixed-size prune (16) dropped
        # this still-required record after a handful of queue edits.
        for _ in range(20):
            queue_engine.ensure_queue(conn, env.settings, env.clock.now())
            conn.commit()
            assert queue_engine.sync_engine(
                conn, env.settings, env.engine, force=True, sync_state={}
            )
            head = conn.execute(
                "SELECT id FROM queue_positions WHERE state IN ('pending','prepared') "
                "ORDER BY seq ASC LIMIT 1"
            ).fetchone()
            assert head is not None
            conn.execute("DELETE FROM queue_positions WHERE id = ?", (head["id"],))
            queue_engine.bump_queue_revision(conn)
            conn.commit()
        assert queue_engine.position_recoverable_by_correlation(conn, victim) is True
    finally:
        conn.close()

    started = _start_head(env, victim)
    assert started["status_code"] == 200, started
    assert started["body"]["status"] == "ok"
    conn = _open(env)
    try:
        assert conn.execute(
            "SELECT COUNT(*) FROM history WHERE position_id = ?", (victim,)
        ).fetchone()[0] == 1
    finally:
        conn.close()


def test_correlation_cleanup_bounds_completed_and_orphaned_records(env, admin):
    tracks, _playlist = _start_pass(env, count=6, depth=2)
    assert play_next(env)["track"]["id"] == tracks[0]["id"]

    conn = _open(env)
    try:
        assert queue_engine.sync_engine(
            conn, env.settings, env.engine, force=True, sync_state={}
        )
        started_id = conn.execute(
            "SELECT position_id FROM playback_state WHERE singleton = 1"
        ).fetchone()["position_id"]
        data = db.get_json_setting(conn, queue_engine.ENGINE_CORRELATION_KEY, {})
        assert started_id not in data, "a completed position is not a live record"

        # A new engine process makes every older record unusable for a callback.
        db.set_setting(conn, "_engine_instance", "engine-next")
        queue_engine.bump_state_revision(conn)
        conn.commit()
        for _ in range(20):
            queue_engine.ensure_queue(conn, env.settings, env.clock.now())
            conn.commit()
            queue_engine.sync_engine(
                conn, env.settings, env.engine, force=True, sync_state={}
            )
        data = db.get_json_setting(conn, queue_engine.ENGINE_CORRELATION_KEY, {})
        dead = [
            entry
            for entry in data.values()
            if str(entry.get("instance") or "") != "engine-next"
        ]
        assert len(dead) <= queue_engine.ENGINE_CORRELATION_LIMIT
        assert len(data) <= (
            queue_engine.ENGINE_CORRELATION_LIVE_LIMIT
            + queue_engine.ENGINE_CORRELATION_LIMIT
        )
    finally:
        conn.close()
