"""STABILITY-05 cycle/rotation/override lane (actual vs planned pass model).

Covers the queue-level contract of §1.1, §2.1-2.3, §3.1-3.3, §8.4 and the
Q01/Q04/Q05/Q07/Q08/Q10, E05/E06 acceptance scenarios. Tests use the real admin
API, the real internal track-start callback and the real queue read model; no
target behaviour is mocked. Randomness is patched only where the contract is
"must use the QRNG path", never to fake the queue outcome.
"""

from __future__ import annotations

from tests.helpers import live_revision

from dataclasses import replace

import pytest

from app import db, playlists, queue_engine
from app.config import SYSTEM_PLAYLIST_ID
from tests.helpers import make_playlist, play_next, upload_and_get, write_mp3


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------


def _upload(env, name: str, title: str | None = None) -> dict:
    return upload_and_get(
        env.client,
        write_mp3(env.settings.music_dir.parent / f"{name}.mp3", title=title or name),
    )


def _settings_update(env, **values) -> dict:
    response = env.client.put("/api/admin/settings", json=values)
    assert response.status_code == 200, response.text
    return response.json()


def _play(env, playlist_id: str, mode: str = "now") -> dict:
    response = env.client.post(
        f"/api/admin/playlists/{playlist_id}/play", json={"mode": mode, "state_revision": live_revision(env.client)}
    )
    assert response.status_code == 200, response.text
    return response.json()


def _add(env, playlist_id: str, tracks: list[dict]) -> dict:
    response = env.client.post(
        f"/api/admin/playlists/{playlist_id}/tracks",
        json={"track_ids": [track["id"] for track in tracks], "state_revision": live_revision(env.client)},
    )
    assert response.status_code == 200, response.text
    return response.json()


def _rows(env) -> list[dict]:
    conn = db.open_db(env.settings)
    try:
        return [
            dict(row)
            for row in conn.execute(
                "SELECT id, track_id, source_ref, manual, state, seq "
                "FROM queue_positions WHERE state IN ('pending', 'prepared') "
                "ORDER BY seq ASC"
            ).fetchall()
        ]
    finally:
        conn.close()


def _queue_ids(env) -> list[str]:
    return [item["track"]["id"] for item in env.client.get("/api/admin/queue").json()["items"]]


def _cycle_state(env, key: str) -> dict:
    conn = db.open_db(env.settings)
    try:
        return db.get_json_setting(conn, f"_cycle:{key}", {}) or {}
    finally:
        conn.close()


def _cycle_of(ref: str) -> int:
    return queue_engine._ref_cycle(ref)


def _reverse_shuffle(monkeypatch):
    calls: list[list[list]] = []

    def fake(groups, settings=None, *, local_factory=None):
        calls.append([list(group) for group in groups])
        for group in groups:
            group.reverse()
        return "anu"

    monkeypatch.setattr(queue_engine.randomness, "shuffle_many", fake)
    return calls


# ---------------------------------------------------------------------------
# Q04 / Q01: additions belong to the actual pass until the plan really starts
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("shuffle", [False, True])
def test_new_track_joins_actual_pass_before_planned_replay(env, admin, monkeypatch, shuffle):
    if shuffle:
        _reverse_shuffle(monkeypatch)
    tracks = [_upload(env, f"q04-{index}") for index in range(3)]
    playlist = make_playlist(
        env.client,
        "Q04 pass",
        [track["id"] for track in tracks],
        shuffle=shuffle,
        repeat_mode="all",
    )
    _settings_update(env, queue_depth=3)
    _play(env, playlist["id"])
    for _ in range(3):
        assert play_next(env) is not None

    # The current pass is fully started; the next pass is only planned.
    planned = _rows(env)
    assert planned and all(_cycle_of(row["source_ref"]) == 2 for row in planned)

    added = _upload(env, "q04-d")
    assert _add(env, playlist["id"], [added])["added"] == 1

    rows = _rows(env)
    assert rows[0]["track_id"] == added["id"]
    assert _cycle_of(rows[0]["source_ref"]) == 1
    assert all(_cycle_of(row["source_ref"]) in (1, 2) for row in rows)
    # The new track is queued before any replay position of the planned pass.
    added_index = next(index for index, row in enumerate(rows) if row["track_id"] == added["id"])
    assert added_index == 0
    assert all(
        _cycle_of(row["source_ref"]) == 2 for row in rows[1:]
    )

    started = play_next(env)
    assert started is not None and started["track"]["id"] == added["id"]
    # Immediately after its real start the following planned pass may appear.
    assert any(_cycle_of(row["source_ref"]) == 2 for row in _rows(env))


def test_addition_after_plan_started_joins_new_actual_pass(env, admin):
    tracks = [_upload(env, f"q04-start-{index}") for index in range(3)]
    playlist = make_playlist(
        env.client,
        "Q04 started plan",
        [track["id"] for track in tracks],
        repeat_mode="all",
    )
    _settings_update(env, queue_depth=3)
    _play(env, playlist["id"])
    for _ in range(3):
        assert play_next(env) is not None

    planned = _rows(env)
    assert planned and all(_cycle_of(row["source_ref"]) == 2 for row in planned)
    started = play_next(env)
    assert started is not None
    # The first planned track really started: the plan is now actual.
    state = _cycle_state(env, f"playlist:{playlist['id']}")
    assert state["cycle"] == 2 and not state.get("plan")

    added = _upload(env, "q04-after-start")
    _add(env, playlist["id"], [added])
    state = _cycle_state(env, f"playlist:{playlist['id']}")
    assert state["cycle"] == 2
    assert added["id"] in (state.get("remaining") or []) or any(
        row["track_id"] == added["id"] for row in _rows(env)
    )
    assert all(_cycle_of(row["source_ref"]) == 2 for row in _rows(env))


def test_added_tracks_all_play_in_actual_pass_before_boundary(env, admin):
    tracks = [_upload(env, f"q01-old-{index}") for index in range(8)]
    playlist = make_playlist(
        env.client,
        "Q01 pass",
        [track["id"] for track in tracks],
        repeat_mode="all",
    )
    _settings_update(env, queue_depth=4)
    _play(env, playlist["id"])
    first = play_next(env)["track"]["id"]
    second = play_next(env)["track"]["id"]

    new_tracks = [_upload(env, f"q01-new-{index}") for index in range(4)]
    assert _add(env, playlist["id"], new_tracks)["added"] == 4

    played: list[str] = []
    for _ in range(30):
        position = play_next(env)
        assert position is not None
        played.append(position["track"]["id"])
        if any(_cycle_of(row["source_ref"]) == 2 for row in _rows(env)):
            break
    assert set(track["id"] for track in new_tracks) <= set(played)
    assert first not in played
    assert second not in played
    assert len(played) == len(set(played))


# ---------------------------------------------------------------------------
# Q05: Repeat Off cancels the planned pass, keeps unplayed actual positions
# ---------------------------------------------------------------------------


def test_repeat_off_cancels_planned_pass_without_losing_actual_remainder(env, admin):
    tracks = [_upload(env, f"q05-{index}") for index in range(3)]
    playlist = make_playlist(
        env.client,
        "Q05 pass",
        [track["id"] for track in tracks],
        repeat_mode="all",
    )
    _settings_update(env, queue_depth=3)
    _play(env, playlist["id"])
    for _ in range(3):
        assert play_next(env) is not None
    assert _rows(env) and all(_cycle_of(row["source_ref"]) == 2 for row in _rows(env))

    added = _upload(env, "q05-d")
    assert _add(env, playlist["id"], [added])["added"] == 1
    assert _rows(env)[0]["track_id"] == added["id"]

    toggled = env.client.patch(
        f"/api/admin/playlists/{playlist['id']}", json={"repeat_mode": "none", "state_revision": live_revision(env.client)}
    )
    assert toggled.status_code == 200, toggled.text
    rows = _rows(env)
    assert [row["track_id"] for row in rows] == [added["id"]]
    assert all(_cycle_of(row["source_ref"]) == 1 for row in rows)

    assert play_next(env)["track"]["id"] == added["id"]
    env.app.state.scheduler.tick()
    assert _queue_ids(env) == []


# ---------------------------------------------------------------------------
# Q07: pending A -> B keeps both memberships and re-arms a deleted head
# ---------------------------------------------------------------------------


def test_pending_switch_keeps_memberships_and_rearms_next_target(env, admin):
    a_tracks = [_upload(env, f"q07-a-{index}") for index in range(2)]
    b_tracks = [_upload(env, f"q07-b-{index}") for index in range(2)]
    playlist_a = make_playlist(
        env.client, "Q07 A", [track["id"] for track in a_tracks], repeat_mode="all"
    )
    playlist_b = make_playlist(
        env.client, "Q07 B", [track["id"] for track in b_tracks], repeat_mode="all"
    )
    _settings_update(env, queue_depth=3)
    _play(env, playlist_a["id"])
    assert play_next(env) is not None
    pending = _play(env, playlist_b["id"], "next")
    assert pending["status"] == "switching"

    state = env.client.get("/api/admin/station/state").json()
    head_id = state["pending_source"]["head_position_id"]
    head_track = next(row["track_id"] for row in _rows(env) if row["id"] == head_id)

    new_track = _upload(env, "q07-b-new")
    assert _add(env, playlist_b["id"], [new_track])["added"] == 1
    env.app.state.scheduler.tick()
    state = env.client.get("/api/admin/station/state").json()
    assert state["pending_source"]["head_position_id"] == head_id
    b_state = _cycle_state(env, f"playlist:{playlist_b['id']}")
    assert new_track["id"] in (b_state.get("order") or [])
    assert new_track["id"] in (b_state.get("remaining") or [])

    deleted = env.client.delete(f"/api/admin/queue/{head_id}")
    assert deleted.status_code == 200, deleted.text
    state = env.client.get("/api/admin/station/state").json()
    assert state["pending_source"]["playlist_id"] == playlist_b["id"]
    new_head = state["pending_source"]["head_position_id"]
    assert new_head and new_head != head_id
    new_head_track = next(row["track_id"] for row in _rows(env) if row["id"] == new_head)
    assert new_head_track != head_track

    # Cancelling the transition restores the actual A pass, not a stale snapshot.
    env.client.put("/api/admin/station/mode", json={"mode": "playlist", "playlist_id": playlist_a["id"], "state_revision": live_revision(env.client)})
    state = env.client.get("/api/admin/station/state").json()
    assert state["pending_source"] is None
    assert state["program_playlist_id"] == playlist_a["id"]
    assert _queue_ids(env)


# ---------------------------------------------------------------------------
# Q08: exhausted Repeat Off resumes only with new tracks; stopped stays stopped
# ---------------------------------------------------------------------------


def test_exhausted_source_resumes_only_new_tracks_and_stopped_stays_stopped(env, admin):
    old = _upload(env, "q08-old")
    playlist = make_playlist(
        env.client, "Q08 pass", [old["id"]], repeat_mode="none"
    )
    _settings_update(env, queue_depth=2)
    _play(env, playlist["id"])
    assert play_next(env)["track"]["id"] == old["id"]
    env.app.state.scheduler.tick()
    assert _queue_ids(env) == []

    env.client.post("/api/admin/station/stop")
    starts = len([call for call in env.runner.calls if call and call[-2] == "start"])

    new_tracks = [_upload(env, f"q08-new-{index}") for index in range(2)]
    _add(env, playlist["id"], new_tracks)
    env.app.state.scheduler.tick()
    queued = _queue_ids(env)
    assert old["id"] not in queued
    assert set(queued) == {track["id"] for track in new_tracks}
    assert len([call for call in env.runner.calls if call and call[-2] == "start"]) == starts
    assert env.client.get("/api/admin/station/state").json()["desired"] == "stopped"

    env.client.post("/api/admin/station/start")
    started = play_next(env)
    assert started is not None and started["track"]["id"] in {
        track["id"] for track in new_tracks
    }


# ---------------------------------------------------------------------------
# Q10: prepared/manual edits and one-off shuffle keep the actual pass intact
# ---------------------------------------------------------------------------


def test_prepared_delete_and_one_off_shuffle_respect_actual_pass(env, admin):
    tracks = [_upload(env, f"q10-{index}") for index in range(5)]
    playlist = make_playlist(
        env.client, "Q10 pass", [track["id"] for track in tracks], repeat_mode="all"
    )
    _settings_update(env, queue_depth=5)
    _play(env, playlist["id"])
    current = play_next(env)
    assert current is not None

    prepared = [row for row in _rows(env) if row["state"] == "prepared"]
    assert prepared
    victim = prepared[0]
    deleted = env.client.delete(f"/api/admin/queue/{victim['id']}")
    assert deleted.status_code == 200, deleted.text

    manual = _upload(env, "q10-manual")
    env.client.post(f"/api/admin/tracks/{manual['id']}/queue")
    before_manual = [row["id"] for row in _rows(env) if row["manual"]]
    shuffled = env.client.post("/api/admin/queue/shuffle")
    assert shuffled.status_code == 200, shuffled.text
    after_rows = _rows(env)
    assert [row["id"] for row in after_rows if row["manual"]] == before_manual
    assert victim["track_id"] not in [row["track_id"] for row in after_rows]
    # The running instance is untouched by queue edits/shuffle.
    assert env.client.get("/api/admin/queue").json()["current"]["track"]["id"] == current["track"]["id"]


# ---------------------------------------------------------------------------
# Repeat One: initial QRNG target, target survives additions, empty exit
# ---------------------------------------------------------------------------


def test_repeat_one_initial_target_uses_shuffle(env, admin, monkeypatch):
    calls = _reverse_shuffle(monkeypatch)
    tracks = [_upload(env, f"one-qrng-{index}") for index in range(3)]
    playlist = make_playlist(
        env.client,
        "One QRNG",
        [track["id"] for track in tracks],
        shuffle=True,
        repeat_mode="one",
    )
    _settings_update(env, queue_depth=2)
    _play(env, playlist["id"])
    started = play_next(env)
    assert started is not None
    # Reverse local "QRNG" makes the last playlist member the first target.
    assert started["track"]["id"] == tracks[-1]["id"]
    state = _cycle_state(env, f"playlist:{playlist['id']}")
    assert state["repeat_target_id"] == tracks[-1]["id"]
    assert calls, "Repeat One initial start must use the shuffle/QRNG path"


def test_repeat_one_target_survives_add_and_empty_exit_does_not_replay(env, admin):
    tracks = [_upload(env, f"one-add-{index}") for index in range(3)]
    playlist = make_playlist(
        env.client,
        "One add",
        [track["id"] for track in tracks],
        repeat_mode="one",
    )
    _settings_update(env, queue_depth=3)
    _play(env, playlist["id"])
    first = play_next(env)["track"]["id"]
    state = _cycle_state(env, f"playlist:{playlist['id']}")
    assert state["repeat_target_id"] == first

    added = _upload(env, "one-add-new")
    _add(env, playlist["id"], [added])
    state = _cycle_state(env, f"playlist:{playlist['id']}")
    assert state["repeat_target_id"] == first
    assert added["id"] in (state.get("order") or [])

    # Leaving Repeat One restores the ordinary unplayed remainder; it must not
    # replay the already started target just because the saved list is empty.
    env.client.patch(f"/api/admin/playlists/{playlist['id']}", json={"repeat_mode": "all", "state_revision": live_revision(env.client)})
    queued = _queue_ids(env)
    assert first not in queued
    assert added["id"] in queued


def test_repeat_one_exit_to_none_with_empty_remainder_stays_silent(env, admin):
    track = _upload(env, "one-empty")
    playlist = make_playlist(
        env.client, "One empty", [track["id"]], repeat_mode="one"
    )
    _settings_update(env, queue_depth=2)
    _play(env, playlist["id"])
    assert play_next(env)["track"]["id"] == track["id"]

    env.client.patch(f"/api/admin/playlists/{playlist['id']}", json={"repeat_mode": "none", "state_revision": live_revision(env.client)})
    env.app.state.scheduler.tick()
    assert _queue_ids(env) == []


# ---------------------------------------------------------------------------
# E05: rotation quota 1/2/N, smaller playlist than quota, boundary cursor
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("quota", [1, 2, 3])
def test_rotation_quota_is_not_exceeded_by_prefetch(env, admin, quota):
    a_tracks = [_upload(env, f"e05-a-{quota}-{index}") for index in range(5)]
    b_track = _upload(env, f"e05-b-{quota}")
    playlist_a = make_playlist(env.client, "E05 A", [track["id"] for track in a_tracks])
    playlist_b = make_playlist(env.client, "E05 B", [b_track["id"]])
    response = env.client.put(
        "/api/admin/rotation",
        json={
            "mode": "by_count",
            "items": [
                {"playlist_id": playlist_a["id"], "position": 0, "track_count": quota},
                {"playlist_id": playlist_b["id"], "position": 1, "track_count": 1},
            ], "state_revision": live_revision(env.client)},
    )
    assert response.status_code == 200, response.text
    env.client.put("/api/admin/station/mode", json={"mode": "auto", "state_revision": live_revision(env.client)})
    env.app.state.scheduler.tick()

    rows = _rows(env)
    a_rows = [row for row in rows if f":item:" in row["source_ref"] and row["source_ref"].startswith("rotation:item:")]
    assert len(a_rows) == quota
    assert len(rows) == quota

    conn = db.open_db(env.settings)
    try:
        cursor_before = queue_engine._cursor_item(conn, "default")
        assert cursor_before is not None
    finally:
        conn.close()
    for index in range(quota):
        play_next(env)
        conn = db.open_db(env.settings)
        try:
            cursor_now = queue_engine._cursor_item(conn, "default")
        finally:
            conn.close()
        if index < quota - 1:
            assert cursor_now == cursor_before
    conn = db.open_db(env.settings)
    try:
        cursor_after = queue_engine._cursor_item(conn, "default")
    finally:
        conn.close()
    assert cursor_after != cursor_before


@pytest.mark.parametrize(
    "quota,depth,size,expected",
    [
        (6, 3, 2, "ABABAB"),
        (4, 1, 2, "ABAB"),
        (5, 2, 2, "ABABA"),
        (6, 2, 3, "ABCABC"),
        (4, 2, 1, "AAAA"),
        (5, 3, 2, "ABABA"),
    ],
)
def test_by_count_internal_passes_are_complete(env, admin, quota, depth, size, expected):
    names = ["A", "B", "C"][:size]
    tracks = {
        name: _upload(env, f"e05-pass-{quota}-{depth}-{name}") for name in names
    }
    playlist = make_playlist(
        env.client,
        f"E05 pass {quota}-{depth}",
        [tracks[name]["id"] for name in names],
    )
    marker = _upload(env, f"e05-pass-marker-{quota}-{depth}")
    marker_playlist = make_playlist(
        env.client, f"E05 marker {quota}-{depth}", [marker["id"]]
    )
    response = env.client.put(
        "/api/admin/rotation",
        json={
            "mode": "by_count",
            "items": [
                {
                    "playlist_id": playlist["id"],
                    "position": 0,
                    "track_count": quota,
                },
                {
                    "playlist_id": marker_playlist["id"],
                    "position": 1,
                    "track_count": 1,
                },
            ], "state_revision": live_revision(env.client)},
    )
    assert response.status_code == 200, response.text
    _settings_update(env, queue_depth=depth)
    env.client.put("/api/admin/station/mode", json={"mode": "auto", "state_revision": live_revision(env.client)})
    env.app.state.scheduler.tick()

    played = [play_next(env)["track"]["id"] for _ in range(quota)]
    expected_ids = [tracks[name]["id"] for name in expected]
    assert played == expected_ids
    # Every internal pass is complete: no track is repeated inside it and no
    # member is omitted.
    for start in range(0, quota, size):
        block = played[start:start + size]
        assert len(block) == len(set(block))


def test_rotation_playlist_smaller_than_quota_repeats_within_block(env, admin):
    only = _upload(env, "e05-small")
    next_track = _upload(env, "e05-small-next")
    playlist = make_playlist(env.client, "E05 small", [only["id"]])
    playlist_next = make_playlist(env.client, "E05 small next", [next_track["id"]])
    response = env.client.put(
        "/api/admin/rotation",
        json={
            "mode": "by_count",
            "items": [
                {"playlist_id": playlist["id"], "position": 0, "track_count": 3},
                {"playlist_id": playlist_next["id"], "position": 1, "track_count": 1},
            ], "state_revision": live_revision(env.client)},
    )
    assert response.status_code == 200, response.text
    env.client.put("/api/admin/station/mode", json={"mode": "auto", "state_revision": live_revision(env.client)})
    env.app.state.scheduler.tick()

    rows = _rows(env)
    assert len(rows) == 3
    assert {row["track_id"] for row in rows} == {only["id"]}
    # The quota block may revisit the tiny playlist as a new internal pass.
    assert len({_cycle_of(row["source_ref"]) for row in rows}) >= 1

    played = [play_next(env)["source"]["playlist_id"] for _ in range(3)]
    assert played == [playlist["id"], playlist["id"], playlist["id"]]


# ---------------------------------------------------------------------------
# E06: one-track override owns only its instance, then yields to the program
# ---------------------------------------------------------------------------


def test_cancelling_pending_switch_keeps_target_membership_additions(env, admin):
    default_track = _upload(env, "cancel-default")
    b_tracks = [_upload(env, f"cancel-b-{index}") for index in range(2)]
    playlist_a = make_playlist(
        env.client, "Cancel A", [default_track["id"]], repeat_mode="all"
    )
    playlist_b = make_playlist(
        env.client, "Cancel B", [track["id"] for track in b_tracks], repeat_mode="all"
    )
    # Give B a real pre-transition pass: B1 already played, B2 is next.
    conn = db.open_db(env.settings)
    try:
        db.set_json_setting(
            conn,
            f"_cycle:playlist:{playlist_b['id']}",
            {
                "cycle": 5,
                "order": [track["id"] for track in b_tracks],
                "remaining": [b_tracks[1]["id"]],
                "started": True,
                "started_ids": [b_tracks[0]["id"]],
                "tail": b_tracks[0]["id"],
                "plan": None,
            },
        )
        conn.commit()
    finally:
        conn.close()

    _settings_update(env, queue_depth=2)
    _play(env, playlist_a["id"])
    assert play_next(env)["track"]["id"] == default_track["id"]
    pending = _play(env, playlist_b["id"], "next")
    assert pending["status"] == "switching"

    added = _upload(env, "cancel-b-new")
    assert _add(env, playlist_b["id"], [added])["added"] == 1
    env.app.state.scheduler.tick()

    env.client.put(
        "/api/admin/station/mode",
        json={"mode": "playlist", "playlist_id": playlist_a["id"], "state_revision": live_revision(env.client)},
    )
    state = env.client.get("/api/admin/station/state").json()
    assert state["pending_source"] is None
    b_state = _cycle_state(env, f"playlist:{playlist_b['id']}")
    assert b_state["cycle"] == 5
    assert added["id"] in (b_state.get("order") or [])
    assert added["id"] in (b_state.get("remaining") or [])
    assert b_tracks[1]["id"] in (b_state.get("remaining") or [])
    assert b_state.get("started_ids") == [b_tracks[0]["id"]]

    # A later explicit selection resumes B's current pass with the new member.
    _play(env, playlist_b["id"], "now")
    queued = _queue_ids(env)
    assert added["id"] in queued
    assert b_tracks[0]["id"] not in queued
    played = [play_next(env)["track"]["id"] for _ in range(2)]
    assert played == [b_tracks[1]["id"], added["id"]]


def test_one_track_override_does_not_reset_default_pass(env, admin):
    tracks = [_upload(env, f"e06-default-{index}") for index in range(3)]
    override_track = _upload(env, "e06-default-override")
    default_playlist = make_playlist(
        env.client, "E06 default", [track["id"] for track in tracks], repeat_mode="all"
    )
    override_playlist = make_playlist(
        env.client, "E06 default override", [override_track["id"]], repeat_mode="all"
    )
    _settings_update(env, queue_depth=3)
    _play(env, default_playlist["id"])
    first = play_next(env)["track"]["id"]

    created = env.client.post(
        "/api/admin/station/override",
        json={
            "kind": "playlist",
            "scope": "one_track",
            "playlist_id": override_playlist["id"], "state_revision": live_revision(env.client)},
    )
    assert created.status_code == 200, created.text
    assert play_next(env)["track"]["id"] == override_track["id"]

    remaining = [track["id"] for track in tracks if track["id"] != first]
    state = _cycle_state(env, f"playlist:{default_playlist['id']}")
    assert state["cycle"] == 1 and state["remaining"] == []
    queued_defaults = [
        row["track_id"]
        for row in _rows(env)
        if queue_engine.key_of(row["source_ref"]) == f"playlist:{default_playlist['id']}"
    ]
    assert queued_defaults == remaining
    played = [play_next(env)["track"]["id"] for _ in range(2)]
    assert played == remaining


def test_one_track_override_active_until_fact_end(env, admin):
    old = _upload(env, "e06-old")
    override_track = _upload(env, "e06-override")
    old_playlist = make_playlist(env.client, "E06 old", [old["id"]], repeat_mode="all")
    override_playlist = make_playlist(
        env.client, "E06 override", [override_track["id"]], repeat_mode="all"
    )
    _settings_update(env, queue_depth=3)
    _play(env, old_playlist["id"])
    assert play_next(env)["track"]["id"] == old["id"]

    created = env.client.post(
        "/api/admin/station/override",
        json={
            "kind": "playlist",
            "scope": "one_track",
            "playlist_id": override_playlist["id"], "state_revision": live_revision(env.client)},
    )
    assert created.status_code == 200, created.text
    override_id = created.json()["override"]["id"]
    rows = _rows(env)
    assert rows and queue_engine.parse_override_id(rows[0]["source_ref"]) == override_id
    # The override queues exactly one assigned instance; the program follows it.
    assert sum(
        1 for row in rows if queue_engine.parse_override_id(row["source_ref"]) == override_id
    ) == 1

    started = play_next(env)
    assert started["track"]["id"] == override_track["id"]
    conn = db.open_db(env.settings)
    try:
        row = conn.execute(
            "SELECT active FROM overrides WHERE id = ?", (override_id,)
        ).fetchone()
        assert row["active"] == 1  # still owns the factual instance
    finally:
        conn.close()

    # The next automatic program track is prepared underneath while override
    # still plays; no second override track is queued.
    env.app.state.scheduler.tick()
    rows = _rows(env)
    assert all(
        queue_engine.parse_override_id(row["source_ref"]) != override_id
        for row in rows
    )
    following = play_next(env)
    assert following["track"]["id"] != override_track["id"]
    conn = db.open_db(env.settings)
    try:
        row = conn.execute(
            "SELECT active FROM overrides WHERE id = ?", (override_id,)
        ).fetchone()
        assert row["active"] == 0
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# §2.3: one coalesced membership reconciliation for a batch
# ---------------------------------------------------------------------------


def test_membership_batch_coalesces_one_random_operation(env, admin, monkeypatch):
    base = [_upload(env, f"batch-base-{index}") for index in range(3)]
    playlist = make_playlist(
        env.client,
        "Batch coalesce",
        [track["id"] for track in base],
        shuffle=True,
        repeat_mode="all",
    )
    _settings_update(env, queue_depth=2)
    _play(env, playlist["id"])
    assert play_next(env) is not None

    additions = [_upload(env, f"batch-new-{index}") for index in range(4)]
    conn = db.open_db(env.settings)
    try:
        result = playlists.add_tracks(
            conn,
            env.settings,
            playlist["id"],
            [track["id"] for track in additions],
            env.clock.now(),
        )
        assert result["added"] == 4
        conn.commit()
        calls: list[list[list]] = []

        def fake(groups, settings=None, *, local_factory=None):
            calls.append([list(group) for group in groups])
            for group in groups:
                group.reverse()
            return "anu"

        monkeypatch.setattr(queue_engine.randomness, "shuffle_many", fake)
        queue_engine.apply_membership_changes(
            conn, env.settings, env.clock.now()
        )
        conn.commit()
        state = db.get_json_setting(conn, f"_cycle:playlist:{playlist['id']}", {})
    finally:
        conn.close()
    assert len(calls) == 1
    assert set(track["id"] for track in additions) <= set(state.get("order") or [])
    assert set(track["id"] for track in additions) <= set(state.get("remaining") or [])


# ---------------------------------------------------------------------------
# §8.4: read-only remainder projection, no shuffle / no entropy on GET
# ---------------------------------------------------------------------------


def test_pass_remainder_excludes_legacy_current_track(env, admin):
    tracks = [_upload(env, f"legacy-rem-{index}") for index in range(3)]
    playlist = make_playlist(
        env.client,
        "Legacy remainder",
        [track["id"] for track in tracks],
        repeat_mode="all",
    )
    _settings_update(env, queue_depth=3)
    _play(env, playlist["id"])
    assert play_next(env)["track"]["id"] == tracks[0]["id"]

    conn = db.open_db(env.settings)
    try:
        # Simulate a state written by an older version: no started_ids, and the
        # running track still listed in the remainder.
        state = db.get_json_setting(conn, f"_cycle:playlist:{playlist['id']}", {})
        state.pop("started_ids", None)
        state["remaining"] = [track["id"] for track in tracks]
        db.set_json_setting(conn, f"_cycle:playlist:{playlist['id']}", state)
        conn.execute(
            "DELETE FROM queue_positions WHERE state IN ('pending', 'prepared')"
        )
        conn.commit()
        remainder = queue_engine.pass_remainder(conn, env.settings)
    finally:
        conn.close()
    ids = [item["track_id"] for item in remainder["items"]]
    assert tracks[0]["id"] not in ids
    assert ids == [tracks[1]["id"], tracks[2]["id"]]


def test_pass_remainder_is_ordered_read_only_and_plan_free(env, admin, monkeypatch):
    tracks = [_upload(env, f"rem-{index}") for index in range(5)]
    playlist = make_playlist(
        env.client,
        "Remainder",
        [track["id"] for track in tracks],
        repeat_mode="all",
    )
    _settings_update(env, queue_depth=2)
    _play(env, playlist["id"])
    rows_before = _rows(env)
    assert len(rows_before) == 2

    calls: list = []

    def forbidden(*args, **kwargs):
        calls.append((args, kwargs))
        raise AssertionError("remainder projection must not shuffle")

    monkeypatch.setattr(queue_engine.randomness, "shuffle_many", forbidden)
    conn = db.open_db(env.settings)
    try:
        remainder = queue_engine.pass_remainder(conn, env.settings)
    finally:
        conn.close()
    assert calls == []
    assert remainder["total"] == 3
    assert [item["track_id"] for item in remainder["items"]] == [
        track["id"] for track in tracks[2:]
    ]
    assert _rows(env) == rows_before

    # Once the next pass is only planned, its positions are not reported as the
    # actual remainder; only genuinely unplayed current-pass additions count.
    for _ in range(5):
        assert play_next(env) is not None
    env.app.state.scheduler.tick()
    rows = _rows(env)
    assert rows and all(_cycle_of(row["source_ref"]) == 2 for row in rows)
    added = _upload(env, "rem-d")
    _add(env, playlist["id"], [added])
    conn = db.open_db(env.settings)
    try:
        remainder = queue_engine.pass_remainder(conn, env.settings)
    finally:
        conn.close()
    # The new track is already visible in the actual pass and the planned
    # replay positions are excluded by construction.
    assert remainder["cycle"] == 1
    assert added["id"] not in {item["track_id"] for item in remainder["items"]}
    assert all(
        track["id"] not in {item["track_id"] for item in remainder["items"]}
        for track in tracks
    )
