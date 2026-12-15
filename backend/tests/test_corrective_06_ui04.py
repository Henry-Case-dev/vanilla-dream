"""VD-RADIO-CORRECTIVE-06 / UI-04: идемпотентность повторного выбора источника.

Повторный выбор уже действующего плейлиста с идентичными параметрами не должен
менять состояние станции, очередь, текущую композицию или расходовать
квантовую энтропию. Остановка и возобновление сохраняют музыкальный цикл.
"""

from __future__ import annotations

from tests.helpers import live_revision

from dataclasses import replace

from app import db, queue_engine, randomness
from tests.helpers import make_playlist, play_next, upload_and_get, write_mp3


def _upload(env, name: str) -> dict:
    return upload_and_get(
        env.client,
        write_mp3(env.settings.music_dir.parent / f"{name}.mp3", title=name),
    )


def _state(env) -> dict:
    response = env.client.get("/api/admin/station/state")
    assert response.status_code == 200, response.text
    return response.json()


def _play(env, playlist_id: str, mode: str = "now") -> dict:
    response = env.client.post(
        f"/api/admin/playlists/{playlist_id}/play", json={"mode": mode, "state_revision": live_revision(env.client)}
    )
    assert response.status_code == 200, response.text
    return response.json()


def _cycle(env, playlist_id: str) -> dict:
    conn = db.open_db(env.settings)
    try:
        return dict(
            db.get_json_setting(conn, f"_cycle:playlist:{playlist_id}", {}) or {}
        )
    finally:
        conn.close()


def _playback_state(env) -> dict | None:
    conn = db.open_db(env.settings)
    try:
        row = conn.execute(
            "SELECT * FROM playback_state WHERE singleton = 1"
        ).fetchone()
        return dict(row) if row is not None else None
    finally:
        conn.close()


def test_repeat_selection_of_active_source_is_idempotent(env, admin, monkeypatch):
    tracks = [_upload(env, f"idem-{index}") for index in range(3)]
    playlist = make_playlist(
        env.client,
        "Идемпотентный",
        [track["id"] for track in tracks],
        shuffle=True,
        repeat_mode="all",
    )
    # Настроенный источник случайности делает упреждающую догрузку достижимой,
    # иначе отсутствие вызова ничего не доказывало бы.
    env.app.state.settings = replace(
        env.app.state.settings, lfdr_api_url="https://lfdr.test/qrng_api/qrng"
    )
    env.app.state.station.settings = env.app.state.settings

    prefetches: list[int] = []
    monkeypatch.setattr(
        randomness, "prefetch", lambda _settings, target=0: prefetches.append(target)
    )

    first = _play(env, playlist["id"])
    assert first["status"] == "switching"
    play_next(env)
    before = _state(env)
    assert before["effective_source"]["playlist_id"] == playlist["id"]
    assert before["desired"] == "playing"
    playback_before = _playback_state(env)
    assert playback_before is not None and playback_before["track_id"]
    sync_calls_before = env.engine.sync_calls
    conn = db.open_db(env.settings)
    try:
        queue_before = queue_engine.queue_revision(conn)
        history_before = queue_engine.history_revision(conn)
    finally:
        conn.close()
    prefetches.clear()

    second = _play(env, playlist["id"])
    third = _play(env, playlist["id"])

    assert second["status"] == "already_active"
    assert third["status"] == "already_active"
    after = _state(env)
    assert after["state_revision"] == before["state_revision"]
    assert after["effective_source"] == before["effective_source"]
    assert after["selected_playlist_id"] == before["selected_playlist_id"]
    assert after["pending_source"] is None
    assert _playback_state(env) == playback_before
    assert env.engine.sync_calls == sync_calls_before
    assert prefetches == []

    conn = db.open_db(env.settings)
    try:
        assert queue_engine.queue_revision(conn) == queue_before
        assert queue_engine.history_revision(conn) == history_before
    finally:
        conn.close()


def test_stop_and_resume_keep_the_musical_cycle(env, admin):
    tracks = [_upload(env, f"resume-{index}") for index in range(4)]
    playlist = make_playlist(
        env.client,
        "Цикл",
        [track["id"] for track in tracks],
        repeat_mode="all",
    )
    _play(env, playlist["id"])
    play_next(env)
    cycle_before = _cycle(env, playlist["id"])
    assert cycle_before.get("cycle") == 1
    assert cycle_before.get("started_ids")

    stopped = env.client.post("/api/admin/station/stop")
    assert stopped.status_code == 200, stopped.text
    assert _state(env)["desired"] == "stopped"
    assert _cycle(env, playlist["id"]) == cycle_before

    resumed = _play(env, playlist["id"])
    assert resumed["started"] is True
    after = _state(env)
    assert after["desired"] == "playing"
    assert after["effective_source"]["playlist_id"] == playlist["id"]
    cycle_after = _cycle(env, playlist["id"])
    assert cycle_after.get("cycle") == cycle_before.get("cycle")
    assert cycle_after.get("order") == cycle_before.get("order")
    assert cycle_after.get("started_ids") == cycle_before.get("started_ids")
