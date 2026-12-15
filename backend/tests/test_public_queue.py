"""UX-03: public read-only queue contract at the station runtime."""

from __future__ import annotations

from tests.helpers import live_revision

from dataclasses import replace
from datetime import datetime
import sqlite3

from app import db, queue_engine, randomness
from tests.helpers import make_playlist, play_next, upload_and_get, write_mp3


def _upload(env, name: str, title: str, artist: str = "Artist", cover: bool = False) -> dict:
    return upload_and_get(
        env.client,
        write_mp3(
            env.settings.music_dir.parent / f"{name}.mp3",
            title=title,
            artist=artist,
            cover=cover,
        ),
    )


def _use_playlist(
    env,
    playlist_id: str,
    depth: int | None = None,
    start: bool = False,
) -> None:
    response = env.client.put(
        "/api/admin/station/mode",
        json={"mode": "playlist", "playlist_id": playlist_id, "state_revision": live_revision(env.client)},
    )
    assert response.status_code == 200, response.text
    if depth is not None:
        settings = env.client.put("/api/admin/settings", json={"queue_depth": depth})
        assert settings.status_code == 200, settings.text
    if start:
        started = env.client.post("/api/admin/station/start")
        assert started.status_code == 200, started.text
    env.app.state.scheduler.tick()


def _setup_playing(env, count: int = 5, depth: int | None = None):
    tracks = [
        _upload(
            env,
            f"q{i}",
            f"Track {i + 1}",
            artist=f"Artist {i + 1}",
            cover=(i == 1),
        )
        for i in range(count)
    ]
    playlist = make_playlist(
        env.client, "Queue Playlist", [track["id"] for track in tracks]
    )
    _use_playlist(env, playlist["id"], depth=depth or count, start=True)
    current = play_next(env)
    assert current is not None
    assert current["track"]["id"] == tracks[0]["id"]
    return tracks, playlist


def _admin_queue_titles(env) -> list[str]:
    return [
        item["track"]["title"]
        for item in env.client.get("/api/admin/queue").json()["items"]
    ]


def _public_queue(env, path: str = "/api/public/queue", **kwargs) -> dict:
    response = env.client.get(path, **kwargs)
    assert response.status_code == 200, response.text
    return response.json()


def test_public_queue_shape_order_covers_and_no_internal_leak(env, admin):
    tracks, _playlist = _setup_playing(env, count=5)
    response = env.client.get("/api/public/queue")
    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "no-store"
    payload = response.json()

    assert set(payload) == {"queue_revision", "server_time", "stopped", "items"}
    assert payload["stopped"] is False
    assert payload["queue_revision"] == env.client.get(
        "/api/public/now-playing"
    ).json()["queue_revision"]
    datetime.fromisoformat(payload["server_time"].replace("Z", "+00:00"))

    expected_titles = _admin_queue_titles(env)
    assert expected_titles == ["Track 2", "Track 3", "Track 4", "Track 5"]
    assert [item["title"] for item in payload["items"]] == expected_titles
    assert [item["position"] for item in payload["items"]] == [0, 1, 2, 3]

    for index, item in enumerate(payload["items"]):
        assert set(item) == {"position", "title", "artist", "duration", "cover_url"}
        assert item["position"] == index
        assert item["artist"] == f"Artist {index + 2}"
        assert item["duration"] > 0
        assert not any(
            key
            in item
            for key in (
                "id",
                "track_id",
                "source",
                "manual",
                "prepared",
                "path",
                "filename",
                "source_filename",
                "estimated_start",
                "playlist_id",
                "position_id",
                "remainder",
            )
        )

    covered = payload["items"][0]
    assert covered["title"] == "Track 2"
    assert covered["cover_url"].startswith(
        env.settings.public_base_url + "/api/public/cover/"
    )
    assert covered["cover_url"].split("?")[0].endswith(f"/api/public/cover/{tracks[1]['id']}")
    assert all(item["cover_url"] is None for item in payload["items"][1:])

    # Requested allowed reserve origin produces reserve cover URLs too.
    reserve = _public_queue(env, headers={"Host": "reserve.example.test"})
    assert reserve["items"][0]["cover_url"].startswith(
        "https://reserve.example.test/api/public/cover/"
    )

    # The gateway-facing internal route is read-only and leaves no filesystem
    # or track-row internals in the public projection.
    serialized = response.text
    assert str(env.settings.music_dir) not in serialized
    assert "source_ref" not in serialized
    assert "manual" not in serialized


def test_station_scoped_alias_and_slug_validation(env, admin):
    _setup_playing(env, count=4)
    settings = replace(env.app.state.settings, station_slug="queue-station")
    env.app.state.settings = settings
    env.app.state.station.settings = settings
    env.app.state.scheduler.settings = settings

    alias = _public_queue(env, "/api/public/stations/queue-station/queue")
    direct = _public_queue(env)
    assert alias == direct
    assert [item["title"] for item in alias["items"]] == [
        "Track 2",
        "Track 3",
        "Track 4",
    ]
    assert alias["items"][0]["cover_url"].startswith(
        env.settings.public_base_url
        + "/api/public/stations/queue-station/cover/"
    )

    missing = env.client.get("/api/public/stations/other-station/queue")
    assert missing.status_code == 404
    assert missing.json()["detail"]["code"] == "station_not_found"


def test_queue_read_does_not_mutate_database_or_engine(env, admin, monkeypatch):
    _setup_playing(env, count=5)
    conn = db.open_db(env.settings)
    try:
        before_dump = "\n".join(conn.iterdump())
        before_revisions = {
            "queue_revision": queue_engine.queue_revision(conn),
            "state_revision": queue_engine.state_revision(conn),
            "history_revision": queue_engine.history_revision(conn),
        }
    finally:
        conn.close()

    def forbidden(*_args, **_kwargs):
        raise AssertionError("public queue read attempted a mutation/refill")

    for module, names in (
        (
            queue_engine,
            (
                "ensure_queue",
                "rebuild_active_future",
                "rebuild_source_queue",
                "shuffle_pending",
                "next_track",
                "enqueue_manual",
                "sync_engine",
                "bump_queue_revision",
                "bump_state_revision",
                "bump_history_revision",
            ),
        ),
        (
            randomness,
            (
                "shuffle_many",
                "shuffle_many_nonblocking",
                "shuffle",
                "prefetch",
                "refill_now",
                "_reserve_anu_request",
            ),
        ),
        (
            db,
            ("set_setting", "delete_setting", "set_json_setting", "log_event"),
        ),
    ):
        for name in names:
            monkeypatch.setattr(module, name, forbidden)

    sync_before = env.engine.sync_calls
    skip_before = env.engine.skip_calls
    first = _public_queue(env)
    second = _public_queue(env)
    assert first["items"] == second["items"]
    assert first["queue_revision"] == before_revisions["queue_revision"]
    assert env.engine.sync_calls == sync_before
    assert env.engine.skip_calls == skip_before

    conn = db.open_db(env.settings)
    try:
        after_dump = "\n".join(conn.iterdump())
        after_revisions = {
            "queue_revision": queue_engine.queue_revision(conn),
            "state_revision": queue_engine.state_revision(conn),
            "history_revision": queue_engine.history_revision(conn),
        }
    finally:
        conn.close()
    assert after_revisions == before_revisions
    assert after_dump == before_dump


def test_skip_playlist_switch_repeat_manual_insert_and_stop_are_reflected(env, admin):
    tracks, playlist = _setup_playing(env, count=5, depth=5)
    initial = _public_queue(env)
    assert [item["title"] for item in initial["items"]] == [
        "Track 2",
        "Track 3",
        "Track 4",
        "Track 5",
    ]

    # Skip: the engine starts the already planned next position.
    skipped = env.client.post("/api/admin/station/skip")
    assert skipped.status_code == 200, skipped.text
    assert play_next(env)["track"]["id"] == tracks[1]["id"]
    after_skip = _public_queue(env)
    assert [item["title"] for item in after_skip["items"]] == [
        "Track 3",
        "Track 4",
        "Track 5",
    ]
    assert after_skip["queue_revision"] != initial["queue_revision"]

    # Playlist switch: the prepared head of the new playlist is shown.
    other_tracks = [
        _upload(env, f"b{i}", f"Other {i + 1}") for i in range(3)
    ]
    other = make_playlist(
        env.client, "Other Playlist", [track["id"] for track in other_tracks]
    )
    switched = env.client.post(f"/api/admin/playlists/{other['id']}/play", json={"mode": "next", "state_revision": live_revision(env.client)})
    assert switched.status_code == 200, switched.text
    env.app.state.scheduler.tick()
    after_switch = _public_queue(env)
    assert [item["title"] for item in after_switch["items"]] == _admin_queue_titles(env)
    assert after_switch["items"][0]["title"] == "Other 1"
    assert all(not item["title"].startswith("Track ") for item in after_switch["items"])

    # The prepared switch starts and the rest of the new source is planned.
    assert play_next(env)["track"]["title"] == "Other 1"
    playing_other = _public_queue(env)
    assert [item["title"] for item in playing_other["items"]] == [
        "Other 2",
        "Other 3",
    ]

    # Repeat mode change rebuilds the already-planned active future.
    patched = env.client.patch(
        f"/api/admin/playlists/{other['id']}",
        json={"repeat_mode": "one", "state_revision": live_revision(env.client)},
    )
    assert patched.status_code == 200, patched.text
    env.app.state.scheduler.tick()
    repeated = _public_queue(env)
    repeated_titles = [item["title"] for item in repeated["items"]]
    assert repeated_titles == _admin_queue_titles(env)
    assert len(repeated_titles) > len(playing_other["items"])
    assert set(repeated_titles) == {"Other 1"}

    # Manual insert: play-next at the head and queue at the tail.
    manual_head = _upload(env, "manual-head", "Manual Head")
    manual_tail = _upload(env, "manual-tail", "Manual Tail")
    head_response = env.client.post(
        f"/api/admin/tracks/{manual_head['id']}/play-next"
    )
    assert head_response.status_code == 200, head_response.text
    tail_response = env.client.post(f"/api/admin/tracks/{manual_tail['id']}/queue")
    assert tail_response.status_code == 200, tail_response.text
    with_manual = _public_queue(env)
    titles = [item["title"] for item in with_manual["items"]]
    assert titles == _admin_queue_titles(env)
    assert titles[0] == "Manual Head"
    assert titles[-1] == "Manual Tail"
    assert [item["position"] for item in with_manual["items"]] == list(
        range(len(with_manual["items"]))
    )

    # Stopped station hides planned future positions and reports stopped.
    stopped = env.client.post("/api/admin/station/stop")
    assert stopped.status_code == 200, stopped.text
    stopped_queue = _public_queue(env)
    assert stopped_queue["stopped"] is True
    assert stopped_queue["items"] == []
    assert stopped_queue["queue_revision"] == with_manual["queue_revision"] or isinstance(
        stopped_queue["queue_revision"], int
    )


def test_empty_queue_and_stopped_station(env, admin):
    stopped = _public_queue(env)
    assert stopped["stopped"] is True
    assert stopped["items"] == []
    assert isinstance(stopped["queue_revision"], int)

    started = env.client.post("/api/admin/station/start")
    assert started.status_code == 200, started.text
    env.app.state.scheduler.tick()
    empty_playing = _public_queue(env)
    assert empty_playing["stopped"] is False
    assert empty_playing["items"] == []
    assert isinstance(empty_playing["queue_revision"], int)
    assert datetime.fromisoformat(empty_playing["server_time"].replace("Z", "+00:00"))


def test_public_queue_cors_origin_policy_and_methods(env, admin):
    _setup_playing(env, count=4)
    env.client.cookies.clear()
    env.client.headers.pop("X-CSRF-Token", None)

    allowed = env.client.get(
        "/api/public/queue",
        headers={
            "Host": "reserve.example.test",
            "Origin": "https://radio.example.test",
        },
    )
    assert allowed.status_code == 200, allowed.text
    assert allowed.headers["access-control-allow-origin"] == "https://radio.example.test"
    assert "access-control-allow-credentials" not in allowed.headers
    assert "Origin" in allowed.headers.get("vary", "")
    assert allowed.headers["cache-control"] == "no-store"
    assert allowed.json()["items"][0]["cover_url"].startswith(
        "https://reserve.example.test/api/public/cover/"
    )

    denied = env.client.get(
        "/api/public/queue",
        headers={
            "Host": "reserve.example.test",
            "Origin": "https://attacker.example.test",
        },
    )
    assert denied.status_code == 403
    assert denied.json()["detail"]["code"] == "untrusted_origin"

    bad_host = env.client.get(
        "/api/public/queue", headers={"Host": "attacker.example.test"}
    )
    assert bad_host.status_code == 421

    head = env.client.head("/api/public/queue")
    assert head.status_code == 200
    assert head.content == b""
    assert head.headers["cache-control"] == "no-store"
