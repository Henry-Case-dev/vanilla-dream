"""STABILITY-05 Q07: deleting a track row that is the prepared head of B.

The armed A -> B transition belongs to the queue. A library track-row deletion
must not cancel it: the queue re-arms B's next playable track, and only a
genuinely empty/deleted B cancels the switch. These tests go through the real
admin track-delete endpoint and the real station state read model.
"""

from __future__ import annotations

from tests.helpers import live_revision

from app import db
from tests.helpers import make_playlist, play_next, upload_and_get, write_mp3


def _upload(env, name: str) -> dict:
    return upload_and_get(
        env.client,
        write_mp3(env.settings.music_dir.parent / f"{name}.mp3", title=name),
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


def _state(env) -> dict:
    response = env.client.get("/api/admin/station/state")
    assert response.status_code == 200, response.text
    return response.json()


def _engine_sync_error(env):
    conn = db.open_db(env.settings)
    try:
        return conn.execute(
            "SELECT value FROM settings WHERE key = '_engine_sync_error'"
        ).fetchone()
    finally:
        conn.close()


def _arm(env, b_count: int):
    a_tracks = [_upload(env, f"q07-a-{index}") for index in range(2)]
    b_tracks = [_upload(env, f"q07-b-{index}") for index in range(b_count)]
    playlist_a = make_playlist(
        env.client, f"A {b_count}", [track["id"] for track in a_tracks], repeat_mode="all"
    )
    playlist_b = make_playlist(
        env.client, f"B {b_count}", [track["id"] for track in b_tracks], repeat_mode="all"
    )
    _settings_update(env, queue_depth=3)
    _play(env, playlist_a["id"], "now")
    play_next(env)
    assert _play(env, playlist_b["id"], "next")["status"] == "switching"
    state = _state(env)
    head_id = state["pending_source"]["head_position_id"]
    queue = env.client.get("/api/admin/queue").json()
    head = next(item for item in queue["items"] if item["id"] == head_id)
    return playlist_a, playlist_b, b_tracks, head


def test_track_row_delete_of_prepared_head_rearms_next_b_track(env, admin):
    playlist_a, playlist_b, b_tracks, head = _arm(env, 3)
    deleted_track = head["track"]["id"]

    response = env.client.request(
        "DELETE", f"/api/admin/tracks/{deleted_track}", json={"mode": "after"}
    )
    assert response.status_code == 200, response.text

    state = _state(env)
    assert state["program_playlist_id"] == playlist_a["id"]
    assert state["pending_source"]["playlist_id"] == playlist_b["id"]
    assert state["pending_source"]["head_position_id"] != head["id"]

    new_head_id = state["pending_source"]["head_position_id"]
    queue = env.client.get("/api/admin/queue").json()
    new_head = next(item for item in queue["items"] if item["id"] == new_head_id)
    assert new_head["track"]["id"] != deleted_track
    assert new_head["track"]["id"] in {track["id"] for track in b_tracks}
    assert all(item["track"]["id"] != deleted_track for item in queue["items"])
    assert _engine_sync_error(env) is None


def test_track_row_delete_of_prepared_head_with_empty_b_cancels_switch(env, admin):
    playlist_a, playlist_b, b_tracks, head = _arm(env, 1)
    assert len(b_tracks) == 1
    deleted_track = head["track"]["id"]

    response = env.client.request(
        "DELETE", f"/api/admin/tracks/{deleted_track}", json={"mode": "after"}
    )
    assert response.status_code == 200, response.text

    state = _state(env)
    # B exists but has no playable track left: only now is the switch cancelled.
    assert state["pending_source"] is None
    assert state["program_playlist_id"] == playlist_a["id"]
    queue = env.client.get("/api/admin/queue").json()
    assert all(item["track"]["id"] != deleted_track for item in queue["items"])
    assert _engine_sync_error(env) is None
