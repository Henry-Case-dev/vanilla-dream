"""STABILITY-05 cold-start ACK: ``play_playlist`` must not claim a false start.

``station.start`` now returns the real sync result, and ``play_playlist`` only
reports ``engine_synced`` after a full ACK. A started station has no confirmed
current instance yet, so it must report ``switching`` rather than ``applied``.
"""

from __future__ import annotations

from tests.helpers import live_revision

from tests.helpers import make_playlist, upload_and_get, write_mp3


def _upload(env, name: str) -> dict:
    return upload_and_get(
        env.client,
        write_mp3(
            env.settings.music_dir.parent / f"{name}.mp3",
            title=name,
        ),
    )


def _playlist(env, name: str, track: dict) -> dict:
    return make_playlist(env.client, name, [track["id"]])


def _play(env, playlist_id: str, mode: str = "now"):
    return env.client.post(
        f"/api/admin/playlists/{playlist_id}/play", json={"mode": mode, "state_revision": live_revision(env.client)}
    )


def test_play_playlist_cold_start_reports_full_ack(env, admin):
    track = _upload(env, "cold-start-ok")
    playlist = _playlist(env, "Cold start", track)
    assert env.client.get("/api/admin/station/status").json()["desired"] == "stopped"
    sync_calls = env.engine.sync_calls

    response = _play(env, playlist["id"])
    assert response.status_code == 200, response.text
    body = response.json()

    assert body["started"] is True
    assert body["engine_synced"] is True
    assert body["engine_application"] == "applied"
    # The unit was started and the queue was acknowledged, but no track has
    # really begun yet, so the operation is not "applied".
    assert body["status"] == "switching"
    assert body["station"]["desired"] == "playing"
    assert body["station"]["has_current"] is False
    assert body["station"]["engine_synced"] is True
    assert body["station"]["engine_sync"] == {
        "acknowledged": True,
        "application": "applied",
    }
    assert env.engine.sync_calls == sync_calls + 1
    assert env.settings.engine_queue_file.read_text(encoding="utf-8").strip()

    # Idempotency: the playlist is already the effective source, so a second
    # play must not start or sync the engine again.
    sync_calls = env.engine.sync_calls
    again = _play(env, playlist["id"])
    assert again.status_code == 200, again.text
    repeated = again.json()
    assert repeated["started"] is False
    assert repeated["status"] == "already_active"
    assert repeated["engine_synced"] is False
    assert env.engine.sync_calls == sync_calls


def test_play_playlist_cold_start_failed_ack_is_not_applied(env, admin):
    track = _upload(env, "cold-start-fail")
    playlist = _playlist(env, "Cold start fail", track)
    env.engine.sync_report_result = {
        "ok": False,
        "reply": "",
        "resolved": 0,
        "failed": 0,
        "error": "engine_unavailable",
    }

    response = _play(env, playlist["id"])
    assert response.status_code == 200, response.text
    body = response.json()

    assert body["started"] is True
    assert body["engine_synced"] is False
    # Cold-start socket/grace is preparing_queue, not a terminal error.
    assert body["engine_application"] == "pending"
    assert body["status"] == "switching"
    assert body["station"]["desired"] == "playing"
    assert body["station"]["engine_synced"] is False
    assert body["station"]["engine_sync"] == {
        "acknowledged": False,
        "application": "pending",
    }
    assert body["phase"] in ("preparing_queue", "recovering")
    assert "error" not in body


def test_station_start_endpoint_exposes_real_ack(env, admin):
    _upload(env, "station-start-ok")
    response = env.client.post("/api/admin/station/start")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["engine_synced"] is True
    assert body["engine_sync"] == {"acknowledged": True, "application": "applied"}


def test_station_start_endpoint_reports_failed_ack(env, admin):
    _upload(env, "station-start-fail")
    env.engine.sync_report_result = {
        "ok": False,
        "reply": "",
        "resolved": 0,
        "failed": 0,
        "error": "engine_unavailable",
    }
    response = env.client.post("/api/admin/station/start")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["desired"] == "playing"
    assert body["engine_synced"] is False
    # A cold-start ACK wait is pending preparation, not a final failure.
    assert body["engine_sync"] == {"acknowledged": False, "application": "pending"}
    assert body["operation_id"].startswith("op_")
    assert body["phase"] in ("preparing_queue", "recovering")
