"""NOW-01..03: public now-playing shape, SSE, history, link files, covers."""

from __future__ import annotations

from tests.helpers import live_revision

import asyncio
import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from fastapi.testclient import TestClient

from app import db
from app.api_public import _event_source
from app.main import create_app
from tests.helpers import make_playlist, play_next, upload_and_get, write_mp3


def _setup_playing(env, admin, *, listeners: int = 7):
    first = upload_and_get(
        env.client,
        write_mp3(env.settings.music_dir.parent / "now1.mp3", title="Первый", artist="Ваниль", cover=True),
    )
    second = upload_and_get(
        env.client,
        write_mp3(env.settings.music_dir.parent / "now2.mp3", title="Второй", artist="Мечта"),
    )
    playlist = make_playlist(env.client, "Эфир", [first["id"], second["id"]])
    env.client.put("/api/admin/settings", json={"default_playlist_id": playlist["id"]})
    env.client.put("/api/admin/station/mode", json={"mode": "auto", "state_revision": live_revision(env.client)})
    env.client.post("/api/admin/station/start")
    env.icecast.payload = {
        "available": True,
        "mount_present": True,
        "listeners": listeners,
        "bitrate": 128,
        "title": "Ваниль - Первый",
        "error": None,
    }
    position = play_next(env)
    env.app.state.scheduler.tick()
    return first, second, playlist, position


def test_now_playing_shape(env, admin):
    first, second, playlist, position = _setup_playing(env, admin)
    conn = db.open_db(env.settings)
    try:
        row = conn.execute("SELECT started_at FROM playback_state WHERE singleton = 1").fetchone()
    finally:
        conn.close()
    from app.util import parse_iso

    started = parse_iso(row["started_at"])
    env.clock.set(started + timedelta(seconds=0.4))
    payload = env.client.get("/api/public/now-playing").json()

    station = payload["station"]
    base = env.settings.public_base_url
    assert station["name"] == "Vanilla Dream Radio"
    assert station["description"]
    assert station["status"] == "on_air"
    assert station["status_label"] == "В эфире"
    assert station["desired"] == "playing"
    assert station["stream_url"] == f"{base}/radio.mp3"
    assert station["m3u_url"] == f"{base}/radio.m3u"
    assert station["pls_url"] == f"{base}/radio.pls"
    assert station["bitrate"] == 128

    track = payload["track"]
    assert track["id"] == first["id"]
    assert track["title"] == "Первый"
    assert track["artist"] == "Ваниль"
    assert track["duration"] > 0
    assert 0.0 < track["progress"] <= 1.0
    assert 0.0 <= track["elapsed"] <= track["duration"]
    assert track["cover_url"].split("?")[0].endswith(f"/api/public/cover/{first['id']}")
    assert track["started_at"]

    assert payload["source"]["kind"] == "playlist"
    assert payload["source"]["playlist_id"] == playlist["id"]
    assert payload["source"]["name"] == "Эфир"
    assert payload["listeners"] == {"available": True, "count": 7}
    assert payload["stats_available"] is True
    assert payload["next_track"]["id"] == second["id"]
    assert payload["next_schedule_change"] is None


def test_now_playing_is_public(env, admin):
    _setup_playing(env, admin)
    env.client.cookies.clear()
    public = env.client.get("/api/public/now-playing")
    assert public.status_code == 200
    assert env.client.get("/api/admin/settings").status_code == 401


def test_stats_unavailable_is_not_zero(env, admin):
    first = upload_and_get(
        env.client, write_mp3(env.settings.music_dir.parent / "nostats.mp3", title="No stats")
    )
    playlist = make_playlist(env.client, "Stats", [first["id"]])
    env.client.put("/api/admin/settings", json={"default_playlist_id": playlist["id"]})
    env.client.put("/api/admin/station/mode", json={"mode": "auto", "state_revision": live_revision(env.client)})
    env.client.post("/api/admin/station/start")
    env.icecast.payload = {
        "available": False,
        "mount_present": False,
        "listeners": None,
        "bitrate": None,
        "title": None,
        "error": "stats_unavailable",
    }
    env.app.state.scheduler.tick()
    payload = env.client.get("/api/public/now-playing").json()
    assert payload["listeners"] == {"available": False, "count": None}
    assert payload["stats_available"] is False
    assert payload["station"]["bitrate"] is None
    assert payload["station"]["status_label"] != "В эфире"


def test_stopped_station_payload(env):
    payload = env.client.get("/api/public/now-playing").json()
    assert payload["station"]["status"] == "off"
    assert payload["station"]["status_label"] == "Остановлено"
    assert payload["track"] is None
    assert payload["source"]["kind"] == "none"
    assert payload["next_track"] is None
    assert payload["listeners"]["available"] is True
    assert payload["listeners"]["count"] == 0


def test_stopped_station_hides_last_track(env, admin):
    _setup_playing(env, admin)
    stopped = env.client.post("/api/admin/station/stop")
    assert stopped.status_code == 200
    env.app.state.scheduler.tick()
    payload = env.client.get("/api/public/now-playing").json()
    assert payload["station"]["desired"] == "stopped"
    assert payload["station"]["status"] == "off"
    assert payload["track"] is None
    assert payload["next_track"] is None
    assert payload["source"]["kind"] == "none"
    history = env.client.get("/api/public/history").json()["items"]
    assert history and history[0]["ended_at"] is not None


def test_history_endpoint(env, admin):
    first, second, playlist, position = _setup_playing(env, admin)
    second_position = play_next(env)
    history = env.client.get("/api/public/history", params={"limit": 10}).json()
    assert len(history["items"]) == 2
    assert history["items"][0]["track_id"] == second_position["track"]["id"]
    assert history["items"][1]["track_id"] == first["id"]
    assert history["items"][0]["title"] == "Второй"
    assert history["items"][0]["source"]["playlist_id"] == playlist["id"]
    assert history["items"][0]["ended_at"] is None
    assert history["items"][1]["ended_at"] is not None

    limited = env.client.get("/api/public/history", params={"limit": 1}).json()
    assert len(limited["items"]) == 1
    assert limited["items"][0]["track_id"] == second_position["track"]["id"]


def test_history_cover_url_follows_the_requested_allowed_origin(env, admin):
    _setup_playing(env, admin)
    primary = env.settings.public_base_url
    reserve = "https://reserve.example.test"
    assert reserve in env.settings.public_origins

    default_items = env.client.get("/api/public/history").json()["items"]
    default_cover = next(item["cover_url"] for item in default_items if item["cover_url"])
    assert default_cover.startswith(primary + "/api/public/cover/")

    routed_items = env.client.get(
        "/api/public/history", headers={"Host": "reserve.example.test"}
    ).json()["items"]
    routed_cover = next(item["cover_url"] for item in routed_items if item["cover_url"])
    assert routed_cover.startswith(reserve + "/api/public/cover/")

    # A syntactically valid but unconfigured Host never becomes a cover origin.
    denied = env.client.get("/api/public/history", headers={"Host": "evil.example.test"})
    assert denied.status_code == 421


def test_player_link_files(env, admin):
    _setup_playing(env, admin)
    base = env.settings.public_base_url
    m3u = env.client.get("/radio.m3u")
    assert m3u.status_code == 200
    assert m3u.headers["content-type"].startswith("audio/x-mpegurl")
    assert m3u.text.startswith("#EXTM3U")
    assert f"{base}/radio.mp3" in m3u.text

    pls = env.client.get("/radio.pls")
    assert pls.status_code == 200
    assert pls.headers["content-type"].startswith("audio/x-scpls")
    assert "NumberOfEntries=1" in pls.text
    assert f"File1={base}/radio.mp3" in pls.text
    assert "Version=2" in pls.text

    env.client.cookies.clear()
    assert env.client.get("/radio.m3u").status_code == 200
    assert env.client.get("/radio.pls").status_code == 200


def test_sse_first_event(env, admin):
    _setup_playing(env, admin)
    with env.client.stream("GET", "/api/public/events") as response:
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("text/event-stream")
        for line in response.iter_lines():
            if line.startswith("data: "):
                payload = json.loads(line[len("data: "):])
                assert "station" in payload
                assert payload["station"]["status"] in {
                    "on_air",
                    "starting",
                    "reconnecting",
                    "no_music",
                    "off",
                    "error",
                }
                break
        else:  # pragma: no cover
            raise AssertionError("SSE stream produced no data event")


class _FakeSseRequest:
    def __init__(self, app, disconnected: bool = False):
        self.app = app
        self._disconnected = disconnected

    async def is_disconnected(self) -> bool:
        return self._disconnected


def _sse_app():
    state = SimpleNamespace(
        now_playing_changed=asyncio.Event(), shutdown_event=asyncio.Event()
    )
    return SimpleNamespace(state=state)


async def _collect_sse(app, request, *, shutdown_event=None, snapshot=None):
    chunks = []
    async for chunk in _event_source(
        request, shutdown_event=shutdown_event, snapshot=snapshot
    ):
        chunks.append(chunk)
    return chunks


def test_sse_stops_when_shutdown_event_is_set():
    app = _sse_app()
    app.state.shutdown_event.set()
    request = _FakeSseRequest(app)
    chunks = asyncio.run(
        _collect_sse(
            app,
            request,
            shutdown_event=app.state.shutdown_event,
            snapshot=lambda: {"station": {"status": "off"}},
        )
    )
    assert chunks == []


def test_sse_stops_on_disconnect():
    app = _sse_app()
    request = _FakeSseRequest(app, disconnected=True)
    chunks = asyncio.run(
        _collect_sse(
            app,
            request,
            shutdown_event=app.state.shutdown_event,
            snapshot=lambda: {"station": {"status": "off"}},
        )
    )
    assert chunks == []


def test_sse_returns_after_shutdown_during_stream():
    app = _sse_app()

    def snapshot():
        app.state.shutdown_event.set()
        return {"station": {"status": "off"}}

    request = _FakeSseRequest(app)
    chunks = asyncio.run(
        _collect_sse(
            app,
            request,
            shutdown_event=app.state.shutdown_event,
            snapshot=snapshot,
        )
    )
    assert len(chunks) == 1
    assert chunks[0].startswith("data: ")
    assert json.loads(chunks[0][len("data: ") :])["station"]["status"] == "off"


def test_lifespan_sets_shutdown_event(env):
    app = create_app(
        settings=env.settings,
        clock=env.clock,
        station=env.station,
        engine=env.engine,
        icecast=env.icecast,
    )
    assert not app.state.shutdown_event.is_set()
    with TestClient(app):
        assert not app.state.shutdown_event.is_set()
    assert app.state.shutdown_event.is_set()


def test_public_cover_404_for_missing(env):
    response = env.client.get("/api/public/cover/missing")
    assert response.status_code == 404
    assert response.json()["detail"]["code"] == "cover_not_found"
    playlist_cover = env.client.get("/api/public/playlist-cover/missing")
    assert playlist_cover.status_code == 404


def test_public_base_url_setting_changes_links(env, admin):
    response = env.client.put(
        "/api/admin/settings", json={"public_base_url": "https://radio.example.test/"}
    )
    assert response.status_code == 200, response.text
    assert response.json()["settings"]["public_base_url"] == "https://radio.example.test"
    payload = env.client.get("/api/public/now-playing").json()
    assert payload["station"]["stream_url"] == "https://radio.example.test/radio.mp3"
    assert "https://radio.example.test/radio.mp3" in env.client.get("/radio.m3u").text
    links = env.client.get("/api/admin/links").json()["links"]
    by_key = {item["key"]: item for item in links}
    assert by_key["mp3"]["url"] == "https://radio.example.test/radio.mp3"
    assert "world_radio" not in by_key


def test_cover_cache_headers(env, admin):
    first, _second, _playlist, _position = _setup_playing(env, admin)
    cover = env.client.get(f"/api/public/cover/{first['id']}")
    assert cover.status_code == 200
    assert "max-age" in cover.headers.get("cache-control", "")


def test_data_generation_survives_restart_and_resets_after_restore(env, admin):
    from app import scheduler
    from app.api_public import (
        _is_stale_snapshot,
        _snapshot_revisions,
        _snapshot_server_time,
    )

    _setup_playing(env, admin)
    before = env.client.get("/api/public/now-playing").json()
    generation = before["data_generation"]
    assert generation

    # A normal process restart opens a fresh connection to the same database:
    # the saved program and the data generation are unchanged.
    conn = db.open_db(env.settings)
    try:
        saved_mode = db.get_setting(conn, "playback_mode")
        saved_default = db.get_setting(conn, "default_playlist_id")
        assert scheduler.peek_data_generation(conn) == generation
    finally:
        conn.close()
    conn = db.open_db(env.settings)
    try:
        assert scheduler.peek_data_generation(conn) == generation
        assert db.get_setting(conn, "playback_mode") == saved_mode
        assert db.get_setting(conn, "default_playlist_id") == saved_default
    finally:
        conn.close()

    # A backup restore can move every revision backwards while keeping the same
    # stored generation token. The newer server time is the new baseline.
    env.clock.advance(10)
    conn = db.open_db(env.settings)
    try:
        for key in ("state_revision", "queue_revision", "history_revision"):
            db.set_setting(conn, key, "0")
        conn.commit()
    finally:
        conn.close()
    same_generation = env.client.get("/api/public/now-playing").json()
    assert same_generation["data_generation"] == generation
    assert same_generation["queue_revision"] == 0
    assert (
        _is_stale_snapshot(
            same_generation,
            _snapshot_revisions(before),
            _snapshot_server_time(before),
        )
        is False
    )

    # A backup from another database generation replaces the token as well.
    conn = db.open_db(env.settings)
    try:
        db.set_setting(conn, scheduler.DATA_GENERATION_SETTING, "restored-generation")
        for key in ("state_revision", "queue_revision", "history_revision"):
            db.set_setting(conn, key, "0")
        conn.commit()
    finally:
        conn.close()

    after = env.client.get("/api/public/now-playing").json()
    assert after["data_generation"] == "restored-generation" != generation
    assert after["queue_revision"] == 0
    assert after["history_revision"] == 0
    assert after["station"]["state_revision"] == 0
    assert (
        _is_stale_snapshot(
            after,
            _snapshot_revisions(before),
            _snapshot_server_time(before),
        )
        is False
    )
    history = env.client.get("/api/public/history").json()
    assert history["data_generation"] == "restored-generation"


def test_stale_snapshot_within_same_generation_is_rejected():
    from app.api_public import _is_stale_snapshot

    fresh = {
        "data_generation": "gen-a",
        "queue_revision": 5,
        "history_revision": 7,
        "station": {"state_revision": 9},
    }
    older = {
        "data_generation": "gen-a",
        "queue_revision": 4,
        "history_revision": 7,
        "station": {"state_revision": 9},
    }
    newer = {
        "data_generation": "gen-a",
        "queue_revision": 6,
        "history_revision": 8,
        "station": {"state_revision": 10},
    }
    assert _is_stale_snapshot(fresh, None) is False
    assert _is_stale_snapshot(older, ("gen-a", 9, 5, 7)) is True
    assert _is_stale_snapshot(newer, ("gen-a", 9, 5, 7)) is False
    # A lower revision under a new generation is a restore, not staleness.
    restored = {
        "data_generation": "gen-b",
        "queue_revision": 1,
        "history_revision": 1,
        "station": {"state_revision": 1},
    }
    assert _is_stale_snapshot(restored, ("gen-a", 9, 5, 7)) is False
    # Even with the same stored generation, a newer server time is a restored
    # database generation and must be accepted with lower revisions.
    t0 = datetime(2026, 11, 23, 9, 0, tzinfo=timezone.utc)
    t1 = datetime(2026, 11, 23, 9, 5, tzinfo=timezone.utc)
    same_generation_newer = {
        "data_generation": "gen-a",
        "queue_revision": 1,
        "history_revision": 1,
        "station": {"state_revision": 1},
        "server_time": t1.isoformat(),
    }
    assert _is_stale_snapshot(same_generation_newer, ("gen-a", 9, 5, 7), t0) is False
    same_generation_older = {**same_generation_newer, "server_time": t0.isoformat()}
    assert _is_stale_snapshot(same_generation_older, ("gen-a", 9, 5, 7), t1) is True
    # Legacy payloads without a generation cannot be ordered; keep them.
    assert _is_stale_snapshot({"queue_revision": 1}, ("gen-a", 9, 5, 7)) is False


def test_sse_event_source_drops_stale_generation_and_accepts_restore(monkeypatch):
    import app.api_public as api_public

    monkeypatch.setattr(api_public, "SSE_INTERVAL", 0.02)
    monkeypatch.setattr(api_public, "SSE_TICK", 0.01)

    app = _sse_app()
    request = _FakeSseRequest(app)
    shutdown = asyncio.Event()
    sequence = [
        {
            "data_generation": "gen-a",
            "queue_revision": 5,
            "history_revision": 5,
            "station": {"state_revision": 5, "status": "off"},
        },
        {
            "data_generation": "gen-a",
            "queue_revision": 3,
            "history_revision": 3,
            "station": {"state_revision": 3, "status": "off"},
        },
        {
            "data_generation": "gen-b",
            "queue_revision": 1,
            "history_revision": 1,
            "station": {"state_revision": 1, "status": "off"},
        },
        {
            "data_generation": "gen-b",
            "queue_revision": 2,
            "history_revision": 2,
            "station": {"state_revision": 2, "status": "off"},
        },
    ]
    import threading

    index = {"value": 0}
    guard = threading.Lock()

    def snapshot():
        with guard:
            position = index["value"]
            if position < len(sequence) - 1:
                index["value"] = position + 1
        payload = sequence[position]
        if position == len(sequence) - 1:
            shutdown.set()
        return payload

    async def collect():
        chunks = []
        generator = _event_source(request, shutdown_event=shutdown, snapshot=snapshot)
        try:
            while True:
                try:
                    chunk = await asyncio.wait_for(generator.__anext__(), timeout=1.0)
                except (asyncio.TimeoutError, StopAsyncIteration):
                    break
                chunks.append(json.loads(chunk[len("data: "):]))
        finally:
            await generator.aclose()
        return chunks

    payloads = asyncio.run(collect())
    assert [item["data_generation"] for item in payloads] == ["gen-a", "gen-b", "gen-b"]
    assert [item["queue_revision"] for item in payloads] == [5, 1, 2]


def test_sse_multiple_subscribers_all_receive_shared_wakeup(monkeypatch):
    import app.api_public as api_public

    monkeypatch.setattr(api_public, "SSE_TICK", 0.01)

    app = _sse_app()
    request = _FakeSseRequest(app)
    revision = {"value": 0}

    def snapshot():
        return {
            "data_generation": "gen-live",
            "queue_revision": revision["value"],
            "history_revision": revision["value"],
            "station": {"state_revision": revision["value"], "status": "off"},
        }

    async def run():
        first = _event_source(
            request, shutdown_event=app.state.shutdown_event, snapshot=snapshot
        )
        second = _event_source(
            request, shutdown_event=app.state.shutdown_event, snapshot=snapshot
        )
        try:
            initial_first = await asyncio.wait_for(first.__anext__(), timeout=1.0)
            initial_second = await asyncio.wait_for(second.__anext__(), timeout=1.0)
            revision["value"] = 1
            app.state.now_playing_changed.set()
            changed_first = await asyncio.wait_for(first.__anext__(), timeout=2.0)
            changed_second = await asyncio.wait_for(second.__anext__(), timeout=2.0)
            return [initial_first, initial_second, changed_first, changed_second]
        finally:
            await first.aclose()
            await second.aclose()

    chunks = asyncio.run(run())
    payloads = [json.loads(chunk[len("data: "):]) for chunk in chunks]
    # Both subscribers got the initial and the event-driven snapshot: no
    # subscriber swallowed the shared notification.
    assert [item["queue_revision"] for item in payloads[:2]] == [0, 0]
    assert [item["queue_revision"] for item in payloads[2:]] == [1, 1]
