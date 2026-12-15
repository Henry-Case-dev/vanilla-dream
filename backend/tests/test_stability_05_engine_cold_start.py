"""STABILITY-05 cold-start engine socket: no false 502 while Liquidsoap starts.

The real 1.4.0 acceptance hit ``engine_sync_failed`` because the unit was
active before its command socket existed. These tests drive the real admin
endpoints with a fake engine whose success depends on that socket.
"""

from __future__ import annotations

from tests.helpers import live_revision

from app import station as station_module
from tests.helpers import make_playlist, play_next, upload_and_get, write_mp3


def _upload(env, name: str) -> dict:
    return upload_and_get(
        env.client,
        write_mp3(env.settings.music_dir.parent / f"{name}.mp3", title=name),
    )


def _playlist(env, name: str, track: dict) -> dict:
    return make_playlist(env.client, name, [track["id"]])


def _play(env, playlist_id: str, mode: str = "now"):
    return env.client.post(
        f"/api/admin/playlists/{playlist_id}/play", json={"mode": mode, "state_revision": live_revision(env.client)}
    )


def _state(env) -> dict:
    response = env.client.get("/api/admin/station/state")
    assert response.status_code == 200, response.text
    return response.json()


def _ensure_socket_missing(env) -> None:
    env.settings.engine_socket.unlink(missing_ok=True)


def _create_socket(env) -> None:
    env.settings.engine_socket.parent.mkdir(parents=True, exist_ok=True)
    env.settings.engine_socket.write_text("", encoding="utf-8")


def _socket_aware_engine(env, monkeypatch):
    """Fake engine: missing socket fails, existing socket ACKs every id."""

    attempts: list[bool] = []

    def sync_report(expected_ids=None):
        present = env.settings.engine_socket.exists()
        attempts.append(present)
        if not present:
            return {"ok": False, "resolved": 0, "failed": 0, "reply": ""}
        expected = [str(identifier) for identifier in (expected_ids or [])]
        return {
            "ok": True,
            "resolved": len(expected),
            "failed": 0,
            "reply": "\n".join(["OK", *(f"ok {identifier}" for identifier in expected), "END"]),
        }

    monkeypatch.setattr(env.engine, "sync_report", sync_report)
    return attempts


def _always_failing_engine(env, monkeypatch) -> None:
    def sync_report(expected_ids=None):
        return {"ok": False, "resolved": 0, "failed": 0, "reply": ""}

    monkeypatch.setattr(env.engine, "sync_report", sync_report)


def _starting_station(env) -> tuple[dict, dict]:
    track = _upload(env, f"cold-base-{len(env.runner.calls)}")
    playlist = _playlist(env, "Cold base", track)
    response = _play(env, playlist["id"])
    assert response.status_code == 200, response.text
    assert response.json()["station"]["desired"] == "playing"
    return track, playlist


def test_cold_start_socket_appears_retries_once_and_succeeds(env, admin, monkeypatch):
    _starting_station(env)
    _ensure_socket_missing(env)
    attempts = _socket_aware_engine(env, monkeypatch)
    sleeps: list[float] = []

    def fake_sleep(seconds):
        sleeps.append(seconds)
        if len(sleeps) == 3:
            _create_socket(env)

    monkeypatch.setattr(station_module, "_sleep", fake_sleep)
    target = _upload(env, "cold-target")
    playlist = _playlist(env, "Cold target", target)

    response = _play(env, playlist["id"], "now")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["engine_synced"] is True
    assert body["status"] in ("applied", "switching")
    # First sync failed on the missing socket, the retry after the wait was a
    # full ACK. No unbounded retry loop.
    assert attempts == [False, True]
    assert len(sleeps) == 3
    assert sum(sleeps) <= station_module.ENGINE_SOCKET_WAIT_SECONDS + 1e-6

    state = _state(env)
    assert state["effective_source"]["playlist_id"] == playlist["id"]
    assert state["pending_source"] is None
    items = env.client.get("/api/admin/queue").json()["items"]
    assert items
    assert all(item["source"]["playlist_id"] == playlist["id"] for item in items)


def test_cold_start_socket_appears_between_attempt_and_check_retries(env, admin, monkeypatch):
    """COLD-1: the socket may appear after the failed sync but before the wait."""

    _starting_station(env)
    _ensure_socket_missing(env)
    attempts: list[bool] = []

    def sync_report(expected_ids=None):
        present = env.settings.engine_socket.exists()
        attempts.append(present)
        if len(attempts) == 1:
            # The first attempt returns the real socket-unavailable failure
            # while the socket materialises before _sync can inspect it.
            _create_socket(env)
            return {"ok": False, "resolved": 0, "failed": 0, "reply": ""}
        expected = [str(identifier) for identifier in (expected_ids or [])]
        return {
            "ok": True,
            "resolved": len(expected),
            "failed": 0,
            "reply": "\n".join(["OK", *(f"ok {identifier}" for identifier in expected), "END"]),
        }

    monkeypatch.setattr(env.engine, "sync_report", sync_report)
    sleeps: list[float] = []
    monkeypatch.setattr(station_module, "_sleep", lambda seconds: sleeps.append(seconds))
    target = _upload(env, "cold-gap")
    playlist = _playlist(env, "Cold gap", target)

    response = _play(env, playlist["id"], "now")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["engine_synced"] is True
    assert body["status"] in ("applied", "switching")
    assert attempts == [False, True]
    # The socket already exists at the wait call, so it must not sleep.
    assert sleeps == []
    items = env.client.get("/api/admin/queue").json()["items"]
    assert items
    assert all(item["source"]["playlist_id"] == playlist["id"] for item in items)


def test_cold_start_socket_never_appears_returns_409_and_keeps_pending(
    env, admin, monkeypatch
):
    _starting_station(env)
    play_next(env)
    _ensure_socket_missing(env)
    attempts = _socket_aware_engine(env, monkeypatch)
    sleeps: list[float] = []

    def fake_sleep(seconds):
        sleeps.append(seconds)

    monkeypatch.setattr(station_module, "_sleep", fake_sleep)
    target = _upload(env, "cold-pending")
    playlist = _playlist(env, "Cold pending", target)
    skips = env.engine.skip_calls

    response = _play(env, playlist["id"], "next")
    assert response.status_code == 409, response.text
    body = response.json()
    assert body["detail"]["code"] == "engine_starting"

    # A starting engine is not a failed user action: the pending transition
    # stays armed for the scheduler and was not cancelled or rebuilt away.
    state = _state(env)
    assert state["pending_source"]["playlist_id"] == playlist["id"]
    items = env.client.get("/api/admin/queue").json()["items"]
    assert any(item["track"]["id"] == target["id"] for item in items[:2])
    assert env.engine.skip_calls == skips
    # Only the first sync was attempted; a missing socket is not retried.
    assert attempts == [False]

    # The wait is bounded even when sleep is replaced with a no-op.
    assert len(sleeps) <= int(
        station_module.ENGINE_SOCKET_WAIT_SECONDS
        / station_module.ENGINE_SOCKET_POLL_SECONDS
    )
    assert sum(sleeps) <= station_module.ENGINE_SOCKET_WAIT_SECONDS + 1e-6


def test_inactive_unit_skips_wait_and_keeps_502(env, admin, monkeypatch):
    _starting_station(env)
    play_next(env)
    _ensure_socket_missing(env)
    _always_failing_engine(env, monkeypatch)
    env.runner.units[env.settings.engine_unit] = "inactive"
    env.station.invalidate_unit_cache(env.settings.engine_unit)
    sleeps: list[float] = []
    monkeypatch.setattr(station_module, "_sleep", lambda seconds: sleeps.append(seconds))
    target = _upload(env, "cold-inactive")
    playlist = _playlist(env, "Cold inactive", target)

    response = _play(env, playlist["id"], "next")
    assert response.status_code == 502, response.text
    assert response.json()["detail"]["code"] == "engine_sync_failed"
    assert sleeps == []


def test_present_socket_genuine_failure_stays_502(env, admin, monkeypatch):
    _starting_station(env)
    play_next(env)
    _create_socket(env)
    _always_failing_engine(env, monkeypatch)
    sleeps: list[float] = []
    monkeypatch.setattr(station_module, "_sleep", lambda seconds: sleeps.append(seconds))
    target = _upload(env, "cold-genuine")
    playlist = _playlist(env, "Cold genuine", target)

    response = _play(env, playlist["id"], "next")
    assert response.status_code == 502, response.text
    assert response.json()["detail"]["code"] == "engine_sync_failed"
    assert sleeps == []


def test_play_now_cold_start_keeps_manual_position_and_returns_409(
    env, admin, monkeypatch
):
    _starting_station(env)
    play_next(env)
    _ensure_socket_missing(env)
    _socket_aware_engine(env, monkeypatch)
    monkeypatch.setattr(station_module, "_sleep", lambda seconds: None)
    manual = _upload(env, "cold-manual")
    skips = env.engine.skip_calls

    response = env.client.post(f"/api/admin/station/play-now/{manual['id']}")
    assert response.status_code == 409, response.text
    assert response.json()["detail"]["code"] == "engine_starting"
    assert env.engine.skip_calls == skips

    # The manual position stays applied for the scheduler instead of being
    # rolled back as in a genuine sync failure.
    items = env.client.get("/api/admin/queue").json()["items"]
    assert any(item["track"]["id"] == manual["id"] for item in items)
