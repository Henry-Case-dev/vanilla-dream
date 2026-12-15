"""STABILITY-05 §2.3/Q09 batch upload coalescing and §8.4 remainder endpoint.

The upload dialog sends one request per file but keeps one ``batch_id``. The
queue membership update must not be rebuilt per file (N signature/replenish/
QRNG passes); each committed row is visible in the library immediately. The
remainder endpoint is a read-only projection: no shuffle, no pass boundary, no
entropy consumption.
"""

from __future__ import annotations

from tests.helpers import live_revision

from app import db, queue_engine
from app.config import SYSTEM_PLAYLIST_ID
from tests.helpers import make_playlist, play_next, upload_and_get, write_mp3


def _upload(env, name: str) -> dict:
    return upload_and_get(
        env.client,
        write_mp3(env.settings.music_dir.parent / f"{name}.mp3", title=name),
    )


def _batch_upload(env, name: str, batch_id: str, *, expect: int | None = 201):
    path = write_mp3(
        env.settings.music_dir.parent / f"{name}.mp3", title=name
    )
    response = env.client.post(
        "/api/admin/tracks/upload",
        files={"file": (path.name, path.read_bytes(), "audio/mpeg")},
        data={"batch_id": batch_id},
    )
    if expect is not None:
        assert response.status_code == expect, response.text
    return response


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


def _future_automatic(env) -> list[dict]:
    conn = db.open_db(env.settings)
    try:
        return [
            dict(row)
            for row in conn.execute(
                "SELECT id, track_id, manual, state FROM queue_positions "
                "WHERE state IN ('pending', 'prepared') ORDER BY seq ASC"
            ).fetchall()
        ]
    finally:
        conn.close()


def _cycle_state(env, key: str = "library") -> dict:
    conn = db.open_db(env.settings)
    try:
        return db.get_json_setting(conn, f"_cycle:{key}", {}) or {}
    finally:
        conn.close()


def _counting_shuffle(monkeypatch):
    calls: list[list[list[str]]] = []

    def fake(groups, settings=None, *, local_factory=None):
        calls.append([list(group) for group in groups])
        for group in groups:
            group.reverse()
        return "anu"

    monkeypatch.setattr(queue_engine.randomness, "shuffle_many", fake)
    return calls


def _library_playing(env, depth: int, base_count: int, *, shuffle: bool) -> list[dict]:
    # A healthy mount keeps the station recovery path out of the scheduler
    # assertions: only the tick's own membership decision is measured.
    env.icecast.payload["mount_present"] = True
    env.client.patch(
        "/api/admin/playlists/library",
        json={"shuffle": shuffle, "repeat_mode": "all", "state_revision": live_revision(env.client)},
    )
    _settings_update(env, queue_depth=depth)
    tracks = [_upload(env, f"batch-base-{index}") for index in range(base_count)]
    _mode(env, "playlist", SYSTEM_PLAYLIST_ID)
    started = env.client.post("/api/admin/station/start")
    assert started.status_code == 200, started.text
    play_next(env)
    env.app.state.scheduler.tick()
    assert len(_future_automatic(env)) == depth
    return tracks


def test_batch_upload_defers_membership_and_rows_are_available_immediately(
    env, admin, monkeypatch
):
    calls = _counting_shuffle(monkeypatch)
    _library_playing(env, depth=2, base_count=4, shuffle=True)
    calls.clear()

    batch_id = "batchcoalesce01"
    added = []
    for index in range(3):
        response = _batch_upload(env, f"batch-new-{index}", batch_id)
        body = response.json()
        assert body["status"] == "added"
        assert body["batch_id"] == batch_id
        # Saved and coalesced, not yet folded into the queue.
        assert body["application"] == "pending"
        assert body["in_current_cycle"] is False
        # The row is committed and visible without F5 or batch completion.
        listing = env.client.get(
            "/api/admin/tracks", params={"q": f"batch-new-{index}"}
        ).json()
        assert listing["total"] == 1
        assert listing["items"][0]["id"] == body["track"]["id"]
        added.append(response)

        # A scheduler tick between two files of the same batch must not turn
        # the accumulated additions into one signature/replenish/QRNG pass per
        # file while the automatic window is already full.
        env.app.state.scheduler.tick()
        assert calls == []
        state = _cycle_state(env)
        new_ids = {item.json()["track"]["id"] for item in added}
        assert new_ids.isdisjoint(set(state.get("order") or []))
        assert new_ids.isdisjoint(set(state.get("remaining") or []))

    # Flushing the batch ends the coalescing window: every accumulated ID is
    # folded in exactly one update.
    cancelled = env.client.post(f"/api/admin/uploads/batch/{batch_id}/cancel")
    assert cancelled.status_code == 200, cancelled.text
    assert len(calls) == 1
    state = _cycle_state(env)
    new_ids = {response.json()["track"]["id"] for response in added}
    assert new_ids <= set(state.get("order") or [])
    assert new_ids <= set(state.get("order") or []) - set(state.get("started_ids") or [])

    # A following tick must not repeat the application.
    env.app.state.scheduler.tick()
    assert len(calls) == 1


def test_batch_flush_on_queue_need_is_one_coalesced_application(
    env, admin, monkeypatch
):
    calls = _counting_shuffle(monkeypatch)
    _library_playing(env, depth=3, base_count=5, shuffle=True)
    calls.clear()

    original = queue_engine.apply_membership_changes
    applies: list[int] = []

    def counting_apply(*args, **kwargs):
        applies.append(1)
        return original(*args, **kwargs)

    monkeypatch.setattr(queue_engine, "apply_membership_changes", counting_apply)

    batch_id = "batchneed01"
    added = [_batch_upload(env, f"batch-need-{index}", batch_id) for index in range(4)]
    assert applies == []
    assert calls == []

    # Simulate the armed window losing one position without a queue pass: the
    # next upload must apply all accumulated additions at once.
    conn = db.open_db(env.settings)
    try:
        victim = conn.execute(
            "SELECT id FROM queue_positions WHERE state IN ('pending', 'prepared') "
            "AND manual = 0 ORDER BY seq ASC LIMIT 1"
        ).fetchone()
        conn.execute("DELETE FROM queue_positions WHERE id = ?", (victim["id"],))
        conn.commit()
    finally:
        conn.close()

    last = _batch_upload(env, "batch-need-last", batch_id)
    body = last.json()
    assert body["application"] == "applied"
    assert body["in_current_cycle"] is True

    assert len(applies) == 1
    assert len(calls) == 1
    new_ids = {response.json()["track"]["id"] for response in added}
    new_ids.add(body["track"]["id"])
    state = _cycle_state(env)
    assert new_ids <= set(state.get("order") or [])


def _store_source_signature(
    env, key: str, ids: list[str], *, shuffle: bool, repeat: str
) -> None:
    conn = db.open_db(env.settings)
    try:
        db.set_json_setting(
            conn,
            f"_source_sig:{key}",
            {
                "ids": [str(item) for item in ids],
                "shuffle": bool(shuffle),
                "repeat": str(repeat),
            },
        )
        conn.commit()
    finally:
        conn.close()


def _set_playlist_order(env, playlist_id: str, track_ids: list[str]) -> None:
    conn = db.open_db(env.settings)
    try:
        for position, track_id in enumerate(track_ids):
            conn.execute(
                "UPDATE playlist_tracks SET position = ? "
                "WHERE playlist_id = ? AND track_id = ?",
                (position, playlist_id, track_id),
            )
        conn.commit()
    finally:
        conn.close()


def _delta_kind(env, playlist_id: str, *, shuffle: bool, repeat: str) -> str:
    conn = db.open_db(env.settings)
    try:
        return env.app.state.scheduler._membership_delta_kind(
            conn,
            key=f"playlist:{playlist_id}",
            playlist_id=playlist_id,
            shuffle=shuffle,
            repeat=repeat,
        )
    finally:
        conn.close()


def test_membership_delta_classifies_additions_removal_reorder_settings(env, admin):
    tracks = [_upload(env, f"delta-{index}") for index in range(4)]
    playlist = make_playlist(
        env.client,
        "Delta",
        [track["id"] for track in tracks[:3]],
        shuffle=False,
        repeat_mode="all",
    )
    playlist_id = playlist["id"]
    ids = [track["id"] for track in tracks]
    current_ids = ids[:3]
    key = f"playlist:{playlist_id}"

    # Identical set and order.
    _store_source_signature(env, key, current_ids, shuffle=False, repeat="all")
    assert _delta_kind(env, playlist_id, shuffle=False, repeat="all") == "none"

    # Additions only.
    _store_source_signature(env, key, ids[:2], shuffle=False, repeat="all")
    assert _delta_kind(env, playlist_id, shuffle=False, repeat="all") == "additions"

    # Removal.
    _store_source_signature(env, key, ids, shuffle=False, repeat="all")
    assert _delta_kind(env, playlist_id, shuffle=False, repeat="all") == "other"

    # Shuffle change.
    _store_source_signature(env, key, current_ids, shuffle=False, repeat="all")
    assert _delta_kind(env, playlist_id, shuffle=True, repeat="all") == "other"

    # Repeat change.
    _store_source_signature(env, key, current_ids, shuffle=False, repeat="all")
    assert _delta_kind(env, playlist_id, shuffle=False, repeat="none") == "other"

    # Pure reorder with Shuffle Off: same set, different order -> other.
    _set_playlist_order(env, playlist_id, [ids[0], ids[2], ids[1]])
    _store_source_signature(env, key, current_ids, shuffle=False, repeat="all")
    assert _delta_kind(env, playlist_id, shuffle=False, repeat="all") == "other"

    # The same order difference is irrelevant while Shuffle is On.
    _store_source_signature(env, key, current_ids, shuffle=True, repeat="all")
    assert _delta_kind(env, playlist_id, shuffle=True, repeat="all") == "none"


def test_deferral_rejects_reordered_pending_target(env, admin, monkeypatch):
    # depth=1 makes the single head position of the pending target a full
    # automatic window, so the target's membership delta is what decides.
    _library_playing(env, depth=1, base_count=4, shuffle=False)
    target_tracks = [_upload(env, f"target-{index}") for index in range(3)]
    target = make_playlist(
        env.client,
        "Target B",
        [track["id"] for track in target_tracks],
        shuffle=False,
        repeat_mode="all",
    )
    target_ids = [track["id"] for track in target_tracks]
    key = f"playlist:{target['id']}"
    _store_source_signature(env, key, target_ids, shuffle=False, repeat="all")

    # A real batch upload while the live library window is full keeps the
    # registry pending; then arm B as the pending target.
    uploaded = _batch_upload(env, "target-live", "batch-target-reorder")
    assert uploaded.json()["application"] == "pending"
    switching = env.client.post(
        f"/api/admin/playlists/{target['id']}/play", json={"mode": "next", "state_revision": live_revision(env.client)}
    )
    assert switching.status_code == 200, switching.text
    assert switching.json()["status"] == "switching"
    reordered = [target_ids[2], target_ids[0], target_ids[1]]
    _set_playlist_order(env, target["id"], reordered)
    assert getattr(env.app.state, "upload_membership", None)

    conn = db.open_db(env.settings)
    try:
        assert (
            env.app.state.scheduler._defer_upload_membership(conn, env.clock.now())
            is False
        )
    finally:
        conn.close()

    calls: list[int] = []
    original = queue_engine.ensure_queue

    def counting_ensure(*args, **kwargs):
        calls.append(1)
        return original(*args, **kwargs)

    monkeypatch.setattr(queue_engine, "ensure_queue", counting_ensure)
    env.app.state.scheduler.tick()
    assert calls
    conn = db.open_db(env.settings)
    try:
        stored = db.get_json_setting(conn, f"_source_sig:{key}", {}) or {}
    finally:
        conn.close()
    assert stored.get("ids") == reordered


def _drop_future_automatic(env, limit: int | None = None) -> int:
    conn = db.open_db(env.settings)
    try:
        rows = conn.execute(
            "SELECT id FROM queue_positions WHERE state IN ('pending', 'prepared') "
            "AND manual = 0 ORDER BY seq ASC"
        ).fetchall()
        if limit is not None:
            rows = rows[:limit]
        for row in rows:
            conn.execute("DELETE FROM queue_positions WHERE id = ?", (row["id"],))
        conn.commit()
        return len(rows)
    finally:
        conn.close()


def test_scheduler_tick_applies_batch_when_window_is_short(env, admin, monkeypatch):
    calls = _counting_shuffle(monkeypatch)
    _library_playing(env, depth=3, base_count=5, shuffle=True)
    calls.clear()

    batch_id = "batchshort01"
    added = [_batch_upload(env, f"batch-short-{index}", batch_id) for index in range(2)]
    assert calls == []
    assert _drop_future_automatic(env, limit=1) == 1

    # One real start/boundary removes a position from the full window; the next
    # tick must apply the accumulated batch promptly, not wait for the flush.
    env.app.state.scheduler.tick()
    assert len(calls) == 1
    new_ids = {response.json()["track"]["id"] for response in added}
    state = _cycle_state(env)
    assert new_ids <= set(state.get("order") or [])


def test_scheduler_tick_applies_batch_when_queue_is_empty(env, admin, monkeypatch):
    calls = _counting_shuffle(monkeypatch)
    _library_playing(env, depth=2, base_count=4, shuffle=True)
    calls.clear()

    batch_id = "batchemptyq01"
    added = [_batch_upload(env, f"batch-empty-{index}", batch_id) for index in range(2)]
    assert calls == []
    assert _drop_future_automatic(env) == 2

    env.app.state.scheduler.tick()
    assert len(calls) == 1
    assert len(_future_automatic(env)) == 2
    state = _cycle_state(env)
    new_ids = {response.json()["track"]["id"] for response in added}
    assert new_ids <= set(state.get("order") or [])


def test_restart_with_empty_registry_reconciles_batch_membership(env, admin, monkeypatch):
    calls = _counting_shuffle(monkeypatch)
    _library_playing(env, depth=2, base_count=4, shuffle=True)
    calls.clear()

    batch_id = "batchrestart01"
    added = [_batch_upload(env, f"batch-restart-{index}", batch_id) for index in range(3)]
    for _response in added:
        env.app.state.scheduler.tick()
    assert calls == []

    # Process restart: the in-memory coalescing hint is gone, while the
    # committed rows and the stale stored signature remain in the database.
    env.app.state.upload_membership = {}
    env.app.state.scheduler.tick()
    assert len(calls) == 1
    new_ids = {response.json()["track"]["id"] for response in added}
    state = _cycle_state(env)
    assert new_ids <= set(state.get("order") or [])


def test_stopped_station_uploads_are_saved_and_start_uses_them(env, admin, monkeypatch):
    _library_playing(env, depth=2, base_count=4, shuffle=True)
    stopped = env.client.post("/api/admin/station/stop")
    assert stopped.status_code == 200, stopped.text

    batch_id = "batchstopped01"
    bodies = [
        _batch_upload(env, f"batch-stop-{index}", batch_id).json() for index in range(3)
    ]
    assert all(body["application"] == "saved" for body in bodies)
    assert not getattr(env.app.state, "upload_membership", None)

    # A stopped tick must not crash or resurrect the pending batch.
    env.app.state.scheduler.tick()
    for body in bodies:
        listing = env.client.get(
            "/api/admin/tracks", params={"q": body["track"]["title"]}
        ).json()
        assert listing["total"] == 1
        assert listing["items"][0]["id"] == body["track"]["id"]

    started = env.client.post("/api/admin/station/start")
    assert started.status_code == 200, started.text
    env.app.state.scheduler.tick()
    state = _cycle_state(env)
    assert {body["track"]["id"] for body in bodies} <= set(state.get("order") or [])


def test_cancelled_batch_keeps_successful_track_rows(env, admin):
    _library_playing(env, depth=2, base_count=4, shuffle=False)
    batch_id = "batchcancel01"
    first = _batch_upload(env, "batch-cancel-a", batch_id).json()
    second = _batch_upload(env, "batch-cancel-b", batch_id).json()

    broken = env.client.post(
        "/api/admin/tracks/upload",
        files={"file": ("broken.mp3", b"not an audio file", "audio/mpeg")},
        data={"batch_id": batch_id},
    )
    assert broken.status_code >= 400

    cancelled = env.client.post(f"/api/admin/uploads/batch/{batch_id}/cancel")
    assert cancelled.status_code == 200, cancelled.text

    state = _cycle_state(env)
    successful = {first["track"]["id"], second["track"]["id"]}
    assert successful <= set(state.get("order") or [])

    for response in (first, second):
        listing = env.client.get(
            "/api/admin/tracks", params={"q": response["track"]["title"]}
        ).json()
        assert listing["total"] == 1
        assert listing["items"][0]["id"] == response["track"]["id"]

    batch = env.client.get(f"/api/admin/uploads/{batch_id}").json()["batch"]
    assert batch["counts"]["errors"] == 1


def _remainder(env, **params) -> dict:
    response = env.client.get("/api/admin/queue/remainder", params=params)
    assert response.status_code == 200, response.text
    return response.json()


def test_remainder_endpoint_is_ordered_read_only_and_paginated(env, admin, monkeypatch):
    tracks = [_upload(env, f"rem-{index}") for index in range(5)]
    playlist = make_playlist(
        env.client, "Remainder", [track["id"] for track in tracks], repeat_mode="all"
    )
    _settings_update(env, queue_depth=2)
    response = env.client.post(
        f"/api/admin/playlists/{playlist['id']}/play", json={"mode": "now", "state_revision": live_revision(env.client)}
    )
    assert response.status_code == 200, response.text

    visible = env.client.get("/api/admin/queue").json()["items"]
    visible_ids = {item["track"]["id"] for item in visible}
    assert len(visible) == 2

    calls: list = []

    def forbidden(*args, **kwargs):
        calls.append((args, kwargs))
        raise AssertionError("remainder must not shuffle")

    monkeypatch.setattr(queue_engine.randomness, "shuffle_many", forbidden)

    first_page = _remainder(env)
    assert calls == []
    assert first_page["source_key"] == f"playlist:{playlist['id']}"
    assert first_page["cycle"] == 1
    assert first_page["repeat_one"] is False
    assert first_page["offset"] == 0
    assert first_page["limit"] == 50
    assert first_page["total"] == 3
    expected = [track["id"] for track in tracks[2:]]
    assert [item["track_id"] for item in first_page["items"]] == expected
    assert {item["track_id"] for item in first_page["items"]}.isdisjoint(visible_ids)

    # The queue snapshot first page stays compatible with the new endpoint.
    snapshot_remainder = env.client.get("/api/admin/queue").json()["remainder"]
    assert snapshot_remainder["source_key"] == first_page["source_key"]
    assert snapshot_remainder["total"] == first_page["total"]
    assert snapshot_remainder["items"] == first_page["items"]

    second = _remainder(env, offset=1, limit=1)
    assert second["total"] == 3
    assert second["offset"] == 1
    assert second["limit"] == 1
    assert [item["track_id"] for item in second["items"]] == [expected[1]]
    assert calls == []

    # Empty remainder: everything is already in the visible window.
    small_tracks = [_upload(env, f"rem-small-{index}") for index in range(2)]
    small = make_playlist(
        env.client, "Remainder small", [track["id"] for track in small_tracks], repeat_mode="all"
    )
    response = env.client.post(f"/api/admin/playlists/{small['id']}/play", json={"mode": "now", "state_revision": live_revision(env.client)})
    assert response.status_code == 200, response.text
    empty = _remainder(env)
    assert empty["source_key"] == f"playlist:{small['id']}"
    assert empty["total"] == 0
    assert empty["items"] == []
    assert calls == []


def test_remainder_endpoint_rejects_invalid_pagination(env, admin):
    for params in ({"offset": -1}, {"limit": 0}, {"limit": 201}):
        response = env.client.get("/api/admin/queue/remainder", params=params)
        assert response.status_code == 422, response.text
        assert response.json()["detail"]["code"] == "invalid_pagination"
