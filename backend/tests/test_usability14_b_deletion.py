"""USABILITY-14 direction B: deletion durability, honest preview/counters.

Regression coverage on real temporary filesystems:
- stopped station delete, current/next/unplayed, single-track repeat;
- after/now, sync failure, stop/restart/startup deferred cleanup;
- bulk delete, unlink/cover failures, holds/retained/export protections;
- replacement/upload races, shared object reference integrity;
- station preview active/pending/bytes/backups, tombstone/retry, cleanup;
- platform stop -> station backend state reconciliation.
"""

from __future__ import annotations

from tests.helpers import live_revision

import json
import os
import shutil
import sqlite3
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app import db, media, queue_engine, uploads
from app.config import Settings
from app.main import create_app
from app.platform import db as platform_db
from app.platform import proxy as platform_proxy
from app.platform import registry as platform_registry
from app.platform.crypto import derive_station_token
from app.station import StationController
from app.util import ApiError
from tests.conftest import FakeClock, FakeEngine, FakeIcecast, FakeRunner
from tests.helpers import (
    make_playlist,
    play_next,
    silent_mp3_bytes,
    upload_and_get,
    upload_bytes,
    write_mp3,
)
from tests.test_platform_support import (
    OWNER_PASSWORD,
    OWNER_USERNAME,
    create_station,
    db_conn,
    login,
    platform_env,
    station_token,
)


def _conn_row(env, sql: str, params=()):
    conn = db.open_db(env.settings)
    try:
        return conn.execute(sql, params).fetchone()
    finally:
        conn.close()


def _upload(env, name: str, *, title: str | None = None, cover: bool = False, seconds: float = 1.0) -> dict:
    path = write_mp3(
        env.settings.music_dir.parent / f"{name}.mp3",
        title=title or name,
        artist="Автор",
        cover=cover,
        seconds=seconds,
    )
    return upload_and_get(env.client, path)


def _track_path(env, track_id: str) -> Path:
    row = _conn_row(env, "SELECT path FROM tracks WHERE id = ?", (track_id,))
    path = Path(str(row["path"]))
    return path if path.is_absolute() else env.settings.music_dir / path


def _play(env, playlist_id: str, mode: str = "now") -> dict:
    response = env.client.post(
        f"/api/admin/playlists/{playlist_id}/play", json={"mode": mode, "state_revision": live_revision(env.client)}
    )
    assert response.status_code == 200, response.text
    return response.json()


def _start_callback(env, position: dict) -> None:
    timestamp = env.clock.now().timestamp()
    link_path = Path(env.settings.queue_link_dir) / f"{position['id']}.mp3"
    response = env.client.post(
        "/api/internal/engine/track-start",
        data={"f": str(link_path), "ts": f"{timestamp:.3f}"},
        headers={"X-Internal-Token": env.internal_token},
    )
    assert response.status_code == 200, response.text


def _no_process_holds_path(path: Path) -> bool:
    """Best-effort /proc scan: no process fd points at the given path."""

    proc = Path("/proc")
    if not proc.is_dir():
        return True
    target = str(path)
    for entry in proc.iterdir():
        if not entry.name.isdigit():
            continue
        fd_dir = entry / "fd"
        try:
            for fd in fd_dir.iterdir():
                try:
                    link = os.readlink(fd)
                except OSError:
                    continue
                if link == target or link.startswith(target + " (deleted)"):
                    return False
        except OSError:
            continue
    return True


def _assert_gone(path: Path) -> None:
    assert not os.path.lexists(str(path)), f"path still exists: {path}"
    with pytest.raises(FileNotFoundError):
        os.lstat(path)
    assert _no_process_holds_path(path)


# ---------------------------------------------------------------------------
# Track delete core contract
# ---------------------------------------------------------------------------


def test_stopped_delete_now_removes_file_cover_relations_and_updates_counts(env, admin):
    track = _upload(env, "stopped-delete", title="Стоп", cover=True)
    other = _upload(env, "stopped-keep", title="Оставить")
    path = _track_path(env, track["id"])
    cover_row = _conn_row(env, "SELECT cover_path FROM tracks WHERE id = ?", (track["id"],))
    cover_path = env.settings.cover_dir / str(cover_row["cover_path"])
    assert path.exists() and cover_path.exists()
    playlist = make_playlist(env.client, "Удаление", [track["id"], other["id"]])
    # Historical rows keep their snapshot and must survive the track row.
    conn = db.open_db(env.settings)
    try:
        conn.execute(
            "INSERT INTO history(track_id, started_at, title, artist) "
            "VALUES(?, '2026-12-15T10:00:00Z', 'Стоп', 'Автор')",
            (track["id"],),
        )
        conn.commit()
    finally:
        conn.close()

    before = env.client.get("/api/admin/tracks").json()
    assert before["library"]["count"] == 2
    assert before["library"]["pending_delete_count"] == 0

    response = env.client.request(
        "DELETE", f"/api/admin/tracks/{track['id']}", json={"mode": "now"}
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["deleted"] is True
    assert body["pending"] is False
    assert body["pending_reason"] is None
    assert body["file_removed"] is True
    assert body["playlists_count"] == 1
    assert body["current"] is False
    assert body["mode"] == "now"

    _assert_gone(path)
    _assert_gone(cover_path)
    assert _conn_row(env, "SELECT 1 FROM tracks WHERE id = ?", (track["id"],)) is None
    assert _conn_row(env, "SELECT 1 FROM playlist_tracks WHERE track_id = ?", (track["id"],)) is None
    history = _conn_row(env, "SELECT * FROM history WHERE track_id = ?", (track["id"],))
    assert history is not None and history["title"] == "Стоп"
    assert _conn_row(env, "SELECT 1 FROM file_holds WHERE path LIKE ?", (f"%{path.name}%",)) is None

    listing = env.client.get("/api/admin/tracks").json()
    assert listing["total"] == 1
    assert [item["id"] for item in listing["items"]] == [other["id"]]
    assert listing["library"]["count"] == 1
    assert listing["library"]["pending_delete_count"] == 0
    assert listing["library"]["pending_delete_bytes"] == 0
    ids = env.client.get("/api/admin/tracks/ids").json()
    assert ids["ids"] == [other["id"]]
    assert ids["total"] == 1
    detail = env.client.get(f"/api/admin/playlists/{playlist['id']}").json()["playlist"]
    assert detail["track_count"] == 1
    assert detail["pending_delete_count"] == 0
    assert detail["pending_delete_bytes"] == 0
    assert [item["id"] for item in detail["tracks"]] == [other["id"]]
    system = env.client.get("/api/admin/playlists/library").json()["playlist"]
    assert system["track_count"] == 1
    assert system["pending_delete_count"] == 0
    storage = env.client.get("/api/admin/storage").json()
    assert storage["tracks"] == 1
    assert storage["pending_delete_count"] == 0
    assert storage["pending_delete_bytes"] == 0
    for method, url in (
        ("GET", f"/api/admin/tracks/{track['id']}/stream"),
        ("GET", f"/api/admin/tracks/{track['id']}/cover"),
        ("GET", f"/api/admin/tracks/{track['id']}/download"),
        ("PATCH", f"/api/admin/tracks/{track['id']}"),
    ):
        call = env.client.request(method, url, json={"title": "Нельзя"}) if method == "PATCH" else env.client.request(method, url)
        assert call.status_code == 404, (method, url, call.text)


def test_playlist_removal_only_removes_relation(env, admin):
    track = _upload(env, "relation-only", title="Связь")
    path = _track_path(env, track["id"])
    playlist = make_playlist(env.client, "Связи", [track["id"]])
    removed = env.client.request("DELETE",
        f"/api/admin/playlists/{playlist['id']}/tracks/{track['id']}"
    , json={"state_revision": live_revision(env.client)})
    assert removed.status_code == 200, removed.text
    assert path.exists()
    assert _conn_row(env, "SELECT 1 FROM tracks WHERE id = ?", (track["id"],)) is not None
    assert _conn_row(env, "SELECT 1 FROM playlist_tracks WHERE track_id = ?", (track["id"],)) is None
    library = env.client.get("/api/admin/tracks").json()
    assert library["total"] == 1 and library["items"][0]["id"] == track["id"]


def test_delete_after_current_marks_pending_then_purges_after_track_change(env, admin):
    first = _upload(env, "cur-after-a", title="Первый")
    second = _upload(env, "cur-after-b", title="Второй")
    playlist = make_playlist(env.client, "Эфир", [first["id"], second["id"]], repeat_mode="all")
    _play(env, playlist["id"], "now")
    started = play_next(env)
    assert started["track"]["id"] == first["id"]
    path = _track_path(env, first["id"])

    response = env.client.request(
        "DELETE", f"/api/admin/tracks/{first['id']}", json={"mode": "after"}
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["deleted"] is False
    assert body["pending"] is True
    assert body["current"] is True
    assert body["pending_reason_code"] == "current_track"
    assert "эфире" in body["pending_reason"]
    assert body["file_removed"] is False
    assert "pending_reason" in body
    assert path.exists()
    row = _conn_row(env, "SELECT pending_delete, pending_delete_reason, pending_delete_mode FROM tracks WHERE id = ?", (first["id"],))
    assert row["pending_delete"] == 1
    assert row["pending_delete_reason"] == "current_track"
    assert row["pending_delete_mode"] == "after"

    # Logically removed everywhere immediately, including counters and ids.
    listing = env.client.get("/api/admin/tracks").json()
    assert [item["id"] for item in listing["items"]] == [second["id"]]
    assert listing["library"]["count"] == 1
    assert listing["library"]["pending_delete_count"] == 1
    assert listing["library"]["pending_delete_bytes"] >= path.stat().st_size
    ids = env.client.get("/api/admin/tracks/ids").json()
    assert ids["ids"] == [second["id"]]
    playlist_view = env.client.get(f"/api/admin/playlists/{playlist['id']}").json()["playlist"]
    assert playlist_view["track_count"] == 1
    assert playlist_view["pending_delete_count"] == 1
    assert playlist_view["pending_delete_bytes"] >= path.stat().st_size
    system = env.client.get("/api/admin/playlists/library").json()["playlist"]
    assert system["track_count"] == 1
    assert system["pending_delete_count"] == 1
    queue = env.client.get("/api/admin/queue").json()
    assert all(item["track"]["id"] != first["id"] for item in queue["items"])

    # Next real start callback closes history and purges the old file.
    next_position = queue["items"][0]
    _start_callback(env, next_position)
    env.app.state.scheduler.tick()
    _assert_gone(path)
    assert _conn_row(env, "SELECT 1 FROM tracks WHERE id = ?", (first["id"],)) is None
    history = env.client.get("/api/admin/history", params={"limit": 20}).json()
    titles = [item["title"] for item in history["items"]]
    assert "Первый" in titles


def test_delete_pending_purges_on_stop_and_survives_restart(env, admin, tmp_path):
    track = _upload(env, "stop-pending", title="До стопа")
    playlist = make_playlist(env.client, "Стоп", [track["id"]], repeat_mode="one")
    _play(env, playlist["id"], "now")
    position = play_next(env)
    path = _track_path(env, track["id"])
    response = env.client.request(
        "DELETE", f"/api/admin/tracks/{track['id']}", json={"mode": "after"}
    )
    assert response.status_code == 200 and response.json()["pending"] is True
    assert path.exists()
    stopped = env.client.post("/api/admin/station/stop")
    assert stopped.status_code == 200, stopped.text
    _assert_gone(path)
    assert _conn_row(env, "SELECT 1 FROM tracks WHERE id = ?", (track["id"],)) is None
    assert env.client.get("/api/admin/station/status").json()["desired"] == "stopped"


def test_delete_single_track_repeat_one_now_does_not_loop_and_purges_on_silence(env, admin):
    track = _upload(env, "single-repeat", title="Один")
    playlist = make_playlist(env.client, "Один", [track["id"]], repeat_mode="one")
    _play(env, playlist["id"], "now")
    play_next(env)
    path = _track_path(env, track["id"])
    skips_before = env.engine.skip_calls
    response = env.client.request(
        "DELETE", f"/api/admin/tracks/{track['id']}", json={"mode": "now"}
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["deleted"] is False
    assert body["pending"] is True
    assert body["skipped"] is True
    assert body["current"] is True
    assert body["file_removed"] is False
    assert env.engine.skip_calls == skips_before + 1
    assert path.exists()

    # Engine has not delivered the start callback yet. Repeat must not queue the
    # deleted track again, and the scheduler must not issue a duplicate skip.
    env.app.state.scheduler.tick()
    assert env.engine.skip_calls == skips_before + 1
    queue = env.client.get("/api/admin/queue").json()
    assert queue["items"] == []
    conn = db.open_db(env.settings)
    try:
        positions = conn.execute(
            "SELECT COUNT(*) FROM queue_positions WHERE track_id = ? AND state IN ('pending','prepared')",
            (track["id"],),
        ).fetchone()[0]
        assert positions == 0
    finally:
        conn.close()

    # Skip to silence: stale current expires and the next scheduler pass purges.
    env.icecast.payload = {
        "available": True,
        "mount_present": True,
        "listeners": 0,
        "bitrate": 128,
        "title": None,
        "error": None,
    }
    env.clock.advance(30)
    env.app.state.scheduler.tick()
    _assert_gone(path)
    assert _conn_row(env, "SELECT 1 FROM tracks WHERE id = ?", (track["id"],)) is None
    assert env.client.get("/api/admin/queue").json()["items"] == []


def test_delete_sync_failure_is_durable_and_resumes_after_sync_recovers(env, admin):
    first = _upload(env, "sync-a", title="Эфир")
    second = _upload(env, "sync-b", title="Удалить")
    third = _upload(env, "sync-c", title="След")
    playlist = make_playlist(
        env.client, "Синх", [first["id"], second["id"], third["id"]], repeat_mode="all"
    )
    _play(env, playlist["id"], "now")
    play_next(env)
    path = _track_path(env, second["id"])

    env.engine.sync_ok = False
    response = env.client.request(
        "DELETE", f"/api/admin/tracks/{second['id']}", json={"mode": "after"}
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["deleted"] is False
    assert body["pending"] is True
    assert body["pending_reason_code"] == "queue_sync_failed"
    assert "Движок" in body["pending_reason"]
    assert body["file_removed"] is False
    assert path.exists()
    row = _conn_row(
        env,
        "SELECT pending_delete, pending_delete_reason, pending_delete_mode FROM tracks WHERE id = ?",
        (second["id"],),
    )
    assert row["pending_delete"] == 1
    assert row["pending_delete_reason"] == "queue_sync_failed"

    # Still pending while sync fails; automatic retry needs no manual action.
    env.app.state.scheduler.tick()
    assert path.exists()
    env.engine.sync_ok = True
    env.app.state.scheduler.tick()
    _assert_gone(path)
    assert _conn_row(env, "SELECT 1 FROM tracks WHERE id = ?", (second["id"],)) is None


def test_delete_now_sync_failure_retries_skip_automatically(env, admin):
    first = _upload(env, "nowsync-a", title="Текущий")
    second = _upload(env, "nowsync-b", title="Следующий")
    playlist = make_playlist(env.client, "NowSync", [first["id"], second["id"]], repeat_mode="all")
    _play(env, playlist["id"], "now")
    current = play_next(env)
    assert current["track"]["id"] == first["id"]
    path = _track_path(env, first["id"])
    env.engine.sync_ok = False
    conn = db.open_db(env.settings)
    try:
        db.set_setting(conn, "_engine_sync_error", env.clock.now().isoformat())
        conn.commit()
    finally:
        conn.close()
    skips_before = env.engine.skip_calls
    failed = env.client.request(
        "DELETE", f"/api/admin/tracks/{first['id']}", json={"mode": "now"}
    )
    assert failed.status_code in (409, 502), failed.text
    failed_body = failed.json()
    detail = failed_body["detail"]
    assert detail["pending"] is True
    assert detail["deleted"] is False
    assert detail["track_id"] == first["id"]
    assert detail["pending_reason_code"] == "queue_sync_failed"
    assert "Движок" in detail["pending_reason"]
    assert detail["file_removed"] is False
    assert detail["message"]
    assert detail["current"] is True
    assert path.exists()
    row = _conn_row(
        env,
        "SELECT pending_delete, pending_delete_reason, pending_delete_mode FROM tracks WHERE id = ?",
        (first["id"],),
    )
    assert row["pending_delete"] == 1
    assert row["pending_delete_mode"] == "now"
    assert row["pending_delete_reason"] == "queue_sync_failed"
    assert env.engine.skip_calls == skips_before

    # Already excluded from active library, counters and future queue.
    listing = env.client.get("/api/admin/tracks").json()
    assert listing["total"] == 1
    assert [item["id"] for item in listing["items"]] == [second["id"]]
    assert listing["library"]["pending_delete_count"] == 1
    queue = env.client.get("/api/admin/queue").json()
    assert all(item["track"]["id"] != first["id"] for item in queue["items"])

    # Retry after sync recovers re-arms the skip once and completes the purge
    # after the engine confirms the next track.
    env.engine.sync_ok = True
    retried = env.client.request(
        "DELETE", f"/api/admin/tracks/{first['id']}", json={"mode": "now"}
    )
    assert retried.status_code == 200, retried.text
    retried_body = retried.json()
    assert retried_body["deleted"] is False
    assert retried_body["pending"] is True
    assert retried_body["skipped"] is True
    assert env.engine.skip_calls == skips_before + 1
    assert path.exists()
    # Duplicate ticks before callback do not skip twice.
    env.app.state.scheduler.tick()
    assert env.engine.skip_calls == skips_before + 1

    queue = env.client.get("/api/admin/queue").json()
    next_position = queue["items"][0]
    assert next_position["track"]["id"] == second["id"]
    _start_callback(env, next_position)
    env.app.state.scheduler.tick()
    _assert_gone(path)
    assert _conn_row(env, "SELECT 1 FROM tracks WHERE id = ?", (first["id"],)) is None


def test_bulk_delete_now_sync_failure_reports_pending_maps_without_side_effect_loss(env, admin):
    current = _upload(env, "bulksync-a", title="Текущий bulk")
    following = _upload(env, "bulksync-b", title="Следующий bulk")
    extra = _upload(env, "bulksync-c", title="Лишний bulk")
    playlist = make_playlist(
        env.client, "BulkSync", [current["id"], following["id"], extra["id"]], repeat_mode="all"
    )
    _play(env, playlist["id"], "now")
    assert play_next(env)["track"]["id"] == current["id"]
    extra_path = _track_path(env, extra["id"])
    current_path = _track_path(env, current["id"])
    env.engine.sync_ok = False
    conn = db.open_db(env.settings)
    try:
        db.set_setting(conn, "_engine_sync_error", env.clock.now().isoformat())
        conn.commit()
    finally:
        conn.close()
    skips_before = env.engine.skip_calls
    failed = env.client.post(
        "/api/admin/tracks/bulk-delete",
        json={"ids": [current["id"], extra["id"]], "mode": "now"},
    )
    assert failed.status_code in (409, 502), failed.text
    detail = failed.json()["detail"]
    assert detail["pending"] == [current["id"], extra["id"]]
    assert detail["marked"] == [current["id"], extra["id"]]
    assert detail["file_removed"][current["id"]] is False
    assert detail["file_removed"][extra["id"]] is False
    assert detail["pending_reasons"][current["id"]]
    assert env.engine.skip_calls == skips_before
    # Both are excluded logically; files stay until the engine confirms.
    listing = env.client.get("/api/admin/tracks").json()
    assert [item["id"] for item in listing["items"]] == [following["id"]]
    assert listing["library"]["pending_delete_count"] == 2
    assert current_path.exists() and extra_path.exists()
    rows = _conn_row(
        env,
        "SELECT COUNT(*) FROM tracks WHERE id IN (?, ?) AND pending_delete = 1",
        (current["id"], extra["id"]),
    )
    assert rows[0] == 2
    stopped = env.client.post("/api/admin/station/stop")
    assert stopped.status_code == 200, stopped.text
    _assert_gone(current_path)
    _assert_gone(extra_path)
    assert env.client.get("/api/admin/tracks").json()["total"] == 1


def test_delete_now_sync_failure_then_stop_purges_pending(env, admin):
    first = _upload(env, "nowstop-a", title="Текущий стоп")
    second = _upload(env, "nowstop-b", title="Следующий стоп")
    playlist = make_playlist(env.client, "NowStop", [first["id"], second["id"]], repeat_mode="all")
    _play(env, playlist["id"], "now")
    assert play_next(env)["track"]["id"] == first["id"]
    path = _track_path(env, first["id"])
    env.engine.sync_ok = False
    conn = db.open_db(env.settings)
    try:
        db.set_setting(conn, "_engine_sync_error", env.clock.now().isoformat())
        conn.commit()
    finally:
        conn.close()
    failed = env.client.request(
        "DELETE", f"/api/admin/tracks/{first['id']}", json={"mode": "now"}
    )
    assert failed.status_code in (409, 502), failed.text
    assert failed.json()["detail"]["pending"] is True
    assert path.exists()
    assert _conn_row(env, "SELECT pending_delete FROM tracks WHERE id = ?", (first["id"],))[0] == 1

    stopped = env.client.post("/api/admin/station/stop")
    assert stopped.status_code == 200, stopped.text
    assert stopped.json()["desired"] == "stopped"
    _assert_gone(path)
    assert _conn_row(env, "SELECT 1 FROM tracks WHERE id = ?", (first["id"],)) is None
    remaining = env.client.get("/api/admin/tracks").json()
    assert [item["id"] for item in remaining["items"]] == [second["id"]]


def _restart_app(env) -> TestClient:
    engine = FakeEngine()
    icecast = FakeIcecast()
    station = StationController(
        env.settings,
        env.clock,
        engine=engine,
        icecast=icecast,
        runner=FakeRunner(),
        audio_probe=lambda *_: None,
    )
    app = create_app(
        settings=env.settings, clock=env.clock, station=station, engine=engine, icecast=icecast
    )
    return TestClient(app)


def test_pending_delete_completes_on_startup_after_interrupted_stop(env, admin):
    track = _upload(env, "startup-pending", title="После рестарта")
    path = _track_path(env, track["id"])
    conn = db.open_db(env.settings)
    try:
        now = env.clock.now()
        conn.execute(
            "UPDATE tracks SET pending_delete=1, pending_delete_reason='queue_sync_failed', "
            "pending_delete_at=?, pending_delete_mode='after' WHERE id = ?",
            (now.isoformat(), track["id"]),
        )
        conn.execute(
            "INSERT INTO queue_positions(id, track_id, source_kind, source_ref, manual, seq, state, created_at) "
            "VALUES('stale-current', ?, 'library', 'library:cycle:1', 0, 0, 'current', ?)",
            (track["id"], now.isoformat()),
        )
        conn.execute(
            "INSERT INTO playback_state(singleton, position_id, track_id, started_at, source_kind, source_ref) "
            "VALUES(1, 'stale-current', ?, ?, 'library', 'library:cycle:1')",
            (track["id"], now.isoformat()),
        )
        db.set_setting(conn, "desired_state", "stopped")
        db.set_setting(conn, "_engine_sync_error", now.isoformat())
        conn.commit()
    finally:
        conn.close()
    assert path.exists()

    with _restart_app(env) as _client:
        pass
    _assert_gone(path)
    assert _conn_row(env, "SELECT 1 FROM tracks WHERE id = ?", (track["id"],)) is None
    assert _conn_row(env, "SELECT 1 FROM playback_state WHERE singleton = 1") is None
    assert _conn_row(
        env, "SELECT value FROM settings WHERE key = '_engine_sync_error'"
    ) is None


def test_bulk_delete_fields_reasons_and_unlink_retry(env, admin, monkeypatch):
    tracks = [_upload(env, f"bulk-b-{i}", title=f"Bulk {i}") for i in range(3)]
    paths = {track["id"]: _track_path(env, track["id"]) for track in tracks}
    failed_id = tracks[1]["id"]
    original_unlink = Path.unlink

    def failing_unlink(self, *args, **kwargs):
        if self == paths[failed_id]:
            raise PermissionError("busy")
        return original_unlink(self, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", failing_unlink)
    response = env.client.post(
        "/api/admin/tracks/bulk-delete",
        json={"ids": [t["id"] for t in tracks] + ["missing"], "mode": "now"},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert sorted(body["deleted"]) == sorted([tracks[0]["id"], tracks[2]["id"]])
    assert body["purged"] == body["deleted"]
    assert body["pending"] == [failed_id]
    assert body["not_found"] == ["missing"]
    assert body["pending_reasons"][failed_id].startswith("Не удалось удалить файл")
    assert body["file_removed"][tracks[0]["id"]] is True
    assert body["file_removed"][tracks[2]["id"]] is True
    assert body["file_removed"][failed_id] is False
    assert paths[failed_id].exists()
    row = _conn_row(
        env,
        "SELECT pending_delete, pending_delete_reason FROM tracks WHERE id = ?",
        (failed_id,),
    )
    assert row["pending_delete"] == 1
    assert row["pending_delete_reason"] == "unlink_failed"

    monkeypatch.setattr(Path, "unlink", original_unlink)
    retry = env.client.request(
        "DELETE", f"/api/admin/tracks/{failed_id}", json={"mode": "now"}
    )
    assert retry.status_code == 200, retry.text
    retry_body = retry.json()
    assert retry_body["deleted"] is True
    assert retry_body["file_removed"] is True
    assert retry_body["pending_reason"] is None
    _assert_gone(paths[failed_id])
    assert _conn_row(env, "SELECT 1 FROM tracks WHERE id = ?", (failed_id,)) is None


def test_bulk_delete_now_current_switches_once_and_purges_after_callback(env, admin):
    current = _upload(env, "bulknow-a", title="Текущий")
    following = _upload(env, "bulknow-b", title="Следующий")
    unused = _upload(env, "bulknow-c", title="Лишний")
    playlist = make_playlist(
        env.client,
        "BulkNow",
        [current["id"], following["id"], unused["id"]],
        repeat_mode="all",
    )
    _play(env, playlist["id"], "now")
    first = play_next(env)
    assert first["track"]["id"] == current["id"]
    current_path = _track_path(env, current["id"])
    unused_path = _track_path(env, unused["id"])
    skips_before = env.engine.skip_calls
    response = env.client.post(
        "/api/admin/tracks/bulk-delete",
        json={"ids": [current["id"], unused["id"]], "mode": "now"},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["skipped"] is True
    assert env.engine.skip_calls == skips_before + 1
    assert body["deleted"] == [unused["id"]]
    assert body["pending"] == [current["id"]]
    assert body["pending_reasons"][current["id"]].startswith("Трек ещё звучит")
    assert body["file_removed"][unused["id"]] is True
    assert body["file_removed"][current["id"]] is False
    _assert_gone(unused_path)
    assert current_path.exists()

    env.app.state.scheduler.tick()
    assert env.engine.skip_calls == skips_before + 1
    queue = env.client.get("/api/admin/queue").json()
    next_position = queue["items"][0]
    assert next_position["track"]["id"] == following["id"]
    _start_callback(env, next_position)
    env.app.state.scheduler.tick()
    _assert_gone(current_path)
    assert _conn_row(env, "SELECT 1 FROM tracks WHERE id = ?", (current["id"],)) is None


def test_cover_cleanup_failure_keeps_pending_until_retry(env, admin, monkeypatch):
    track = _upload(env, "cover-fail", title="Обложка", cover=True)
    audio_path = _track_path(env, track["id"])
    cover_name = _conn_row(env, "SELECT cover_path FROM tracks WHERE id = ?", (track["id"],))["cover_path"]
    cover_path = env.settings.cover_dir / str(cover_name)
    original_unlink = Path.unlink

    def failing_unlink(self, *args, **kwargs):
        if self == cover_path:
            raise PermissionError("cover busy")
        return original_unlink(self, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", failing_unlink)
    response = env.client.request(
        "DELETE", f"/api/admin/tracks/{track['id']}", json={"mode": "now"}
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["deleted"] is False
    assert body["pending"] is True
    assert body["pending_reason_code"] == "cover_cleanup_failed"
    assert body["file_removed"] is True
    _assert_gone(audio_path)
    assert cover_path.exists()
    row = _conn_row(
        env,
        "SELECT pending_delete, pending_delete_reason FROM tracks WHERE id = ?",
        (track["id"],),
    )
    assert row["pending_delete"] == 1 and row["pending_delete_reason"] == "cover_cleanup_failed"

    monkeypatch.setattr(Path, "unlink", original_unlink)
    retry = env.client.request(
        "DELETE", f"/api/admin/tracks/{track['id']}", json={"mode": "now"}
    )
    assert retry.status_code == 200, retry.text
    assert retry.json()["deleted"] is True
    assert retry.json()["file_removed"] is True
    _assert_gone(cover_path)
    assert _conn_row(env, "SELECT 1 FROM tracks WHERE id = ?", (track["id"],)) is None


def test_preview_hold_blocks_purge_with_reason_then_releases(env, admin):
    track = _upload(env, "held-delete", title="Удерживаемый")
    path = _track_path(env, track["id"])
    conn = db.open_db(env.settings)
    try:
        lease = media.hold_version(conn, env.settings, path, "preview", env.clock.now())
    finally:
        conn.close()
    try:
        response = env.client.request(
            "DELETE", f"/api/admin/tracks/{track['id']}", json={"mode": "now"}
        )
        body = response.json()
        assert body["deleted"] is False
        assert body["pending"] is True
        assert body["pending_reason_code"] == "file_in_use"
        assert body["file_removed"] is False
        assert path.exists()
        assert _conn_row(env, "SELECT COUNT(*) FROM file_holds")[0] == 1
        retry = env.client.request(
            "DELETE", f"/api/admin/tracks/{track['id']}", json={"mode": "now"}
        )
        assert retry.json()["pending"] is True and path.exists()
    finally:
        lease.release()
    assert _conn_row(env, "SELECT COUNT(*) FROM file_holds")[0] == 0
    final = env.client.request(
        "DELETE", f"/api/admin/tracks/{track['id']}", json={"mode": "now"}
    )
    assert final.status_code == 200, final.text
    assert final.json()["deleted"] is True
    assert final.json()["file_removed"] is True
    _assert_gone(path)
    assert _conn_row(env, "SELECT 1 FROM tracks WHERE id = ?", (track["id"],)) is None


def test_retained_replaced_version_and_export_protect_deletion(env, admin):
    track = _upload(env, "retained-del", title="Замена", seconds=1.0)
    old_path = _track_path(env, track["id"])
    replacement = write_mp3(
        env.settings.music_dir.parent / "retained-new.mp3",
        title="Замена",
        artist="Автор",
        seconds=2.0,
    )
    pending = upload_bytes(
        env.client, replacement.name, replacement.read_bytes(), expect=202
    ).json()["pending"]
    decided = env.client.post(
        f"/api/admin/uploads/{pending['id']}/decide", json={"action": "replace"}
    )
    assert decided.status_code == 200, decided.text
    new_path = _track_path(env, track["id"])
    assert old_path.exists() and new_path.exists()

    # Hold the concrete replaced version: the whole purge waits, not only the old file.
    conn = db.open_db(env.settings)
    try:
        lease = media.hold_version(conn, env.settings, old_path, "preview", env.clock.now())
    finally:
        conn.close()
    try:
        response = env.client.request(
            "DELETE", f"/api/admin/tracks/{track['id']}", json={"mode": "now"}
        )
        body = response.json()
        assert body["pending"] is True
        assert body["pending_reason_code"] == "retained_in_use"
        assert body["file_removed"] is False
        assert old_path.exists() and new_path.exists()
    finally:
        lease.release()
    purged = env.client.request(
        "DELETE", f"/api/admin/tracks/{track['id']}", json={"mode": "now"}
    )
    assert purged.status_code == 200, purged.text
    assert purged.json()["deleted"] is True and purged.json()["file_removed"] is True
    _assert_gone(old_path)
    _assert_gone(new_path)
    assert _conn_row(env, "SELECT 1 FROM retained_files WHERE track_id = ?", (track["id"],)) is None


def test_export_snapshot_blocks_until_cancelled_then_purges(env, admin):
    track = _upload(env, "export-del", title="Экспорт")
    path = _track_path(env, track["id"])
    created = env.client.post(
        "/api/admin/exports",
        json={"scope": "tracks", "ids": [track["id"]], "format": "zip", "metadata": "original"},
    )
    assert created.status_code == 202, created.text
    job_id = created.json()["job"]["id"]

    response = env.client.request(
        "DELETE", f"/api/admin/tracks/{track['id']}", json={"mode": "now"}
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["deleted"] is False
    assert body["pending"] is True
    assert body["pending_reason_code"] == "export_active"
    assert body["file_removed"] is False
    assert path.exists()

    cancelled = env.client.post(f"/api/admin/exports/{job_id}/cancel")
    assert cancelled.status_code == 200, cancelled.text
    env.app.state.scheduler.tick()
    _assert_gone(path)
    assert _conn_row(env, "SELECT 1 FROM tracks WHERE id = ?", (track["id"],)) is None


def test_shared_audio_and_cover_are_preserved_until_last_reference(env, admin):
    first = _upload(env, "shared-a", title="Общий")
    second = _upload(env, "shared-b", title="Общий 2")
    first_path = _track_path(env, first["id"])
    first_row = _conn_row(env, "SELECT * FROM tracks WHERE id = ?", (first["id"],))
    # Add an explicit shared cover to both rows, then point the second row at
    # the same audio path (simulates a legacy/shared object reference).
    shared_cover = "shared-cover.jpg"
    (env.settings.cover_dir / shared_cover).write_bytes(b"shared-cover-bytes")
    conn = db.open_db(env.settings)
    try:
        conn.execute(
            "UPDATE tracks SET cover_path = ? WHERE id IN (?, ?)",
            (shared_cover, first["id"], second["id"]),
        )
        second_path = _track_path(env, second["id"])
        if second_path.exists():
            second_path.unlink()
        conn.execute(
            "UPDATE tracks SET path = ? WHERE id = ?",
            (first_row["path"], second["id"]),
        )
        conn.commit()
    finally:
        conn.close()

    first_delete = env.client.request(
        "DELETE", f"/api/admin/tracks/{first['id']}", json={"mode": "now"}
    )
    assert first_delete.status_code == 200, first_delete.text
    body = first_delete.json()
    assert body["deleted"] is True
    assert body["pending"] is False
    assert body["pending_reason"] is None
    assert body["file_removed"] is False
    assert body["shared_file"] is True
    assert first_path.exists()
    assert (env.settings.cover_dir / shared_cover).exists()
    assert _conn_row(env, "SELECT 1 FROM tracks WHERE id = ?", (first["id"],)) is None
    assert _conn_row(env, "SELECT 1 FROM tracks WHERE id = ?", (second["id"],)) is not None
    # The library row is gone; retrying the same delete is a 404 and must not
    # touch the shared file still referenced by the other track.
    retry = env.client.request(
        "DELETE", f"/api/admin/tracks/{first['id']}", json={"mode": "now"}
    )
    assert retry.status_code == 404
    assert first_path.exists()

    second_delete = env.client.request(
        "DELETE", f"/api/admin/tracks/{second['id']}", json={"mode": "now"}
    )
    assert second_delete.status_code == 200, second_delete.text
    second_body = second_delete.json()
    assert second_body["deleted"] is True
    assert second_body["file_removed"] is True
    _assert_gone(first_path)
    _assert_gone(env.settings.cover_dir / shared_cover)
    assert _conn_row(env, "SELECT 1 FROM tracks WHERE id = ?", (second["id"],)) is None


def test_replace_race_with_delete_does_not_resurrect_or_leak_staging(env, admin, monkeypatch):
    track = _upload(env, "race-old", title="Гонка", seconds=1.0)
    original_path = _track_path(env, track["id"])
    replacement = write_mp3(
        env.settings.music_dir.parent / "race-new.mp3",
        title="Гонка",
        artist="Автор",
        seconds=2.0,
    )
    pending = upload_bytes(
        env.client, replacement.name, replacement.read_bytes(), expect=202
    ).json()["pending"]
    staged_event = threading.Event()
    allow_event = threading.Event()
    original_stage = uploads._stage_replacement_file

    def slow_stage(*args, **kwargs):
        staged = original_stage(*args, **kwargs)
        staged_event.set()
        assert allow_event.wait(5.0)
        return staged

    monkeypatch.setattr(uploads, "_stage_replacement_file", slow_stage)
    result: dict = {}

    def decide_worker():
        conn = db.open_db(env.settings)
        try:
            result["value"] = uploads.decide(
                conn, env.settings, pending["id"], "replace", env.clock.now()
            )
        except Exception as exc:  # noqa: BLE001 - asserted below
            result["error"] = exc
        finally:
            conn.close()

    thread = threading.Thread(target=decide_worker)
    thread.start()
    assert staged_event.wait(5.0)
    deleted = env.client.request(
        "DELETE", f"/api/admin/tracks/{track['id']}", json={"mode": "now"}
    )
    assert deleted.status_code == 200, deleted.text
    assert deleted.json()["deleted"] is True
    allow_event.set()
    thread.join(timeout=10.0)
    assert not thread.is_alive()
    assert isinstance(result.get("error"), ApiError)
    assert result["error"].code == "stale_match"
    assert _conn_row(env, "SELECT COUNT(*) FROM tracks")[0] == 0
    assert _conn_row(env, "SELECT COUNT(*) FROM retained_files")[0] == 0
    staging = env.settings.music_dir / ".upload-staging"
    assert not staging.exists() or not any(staging.iterdir())
    library_files = [p for p in env.settings.music_dir.iterdir() if p.is_file()]
    assert library_files == []
    # The new pending file remains only until its own decision/cleanup; the
    # original audio is gone and no track row can be resurrected.
    _assert_gone(original_path)


# ---------------------------------------------------------------------------
# Platform preview, station deletion and stop reconciliation
# ---------------------------------------------------------------------------


def _write_station_db(directory: Path, active: list[tuple[str, int]], pending: list[tuple[str, int]]) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    music = directory / "music"
    music.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(directory / "app.db")
    try:
        conn.execute(
            "CREATE TABLE tracks(id TEXT PRIMARY KEY, path TEXT NOT NULL, pending_delete INTEGER DEFAULT 0, size INTEGER)"
        )
        for track_id, size in active:
            rel = f"{track_id}.mp3"
            (music / rel).write_bytes(b"a" * size)
            conn.execute(
                "INSERT INTO tracks(id, path, pending_delete, size) VALUES(?, ?, 0, ?)",
                (track_id, rel, size),
            )
        for track_id, size in pending:
            rel = f"{track_id}.mp3"
            (music / rel).write_bytes(b"p" * size)
            conn.execute(
                "INSERT INTO tracks(id, path, pending_delete, size) VALUES(?, ?, 1, ?)",
                (track_id, rel, size),
            )
        conn.commit()
    finally:
        conn.close()


def test_delete_preview_active_pending_bytes_backups_and_tombstone(tmp_path, monkeypatch):
    with platform_env(tmp_path) as env:
        station = create_station(
            env, name="Preview Radio", slug="preview-radio", icon="Orbit", color="#B9A5E8"
        )["station"]
        directory = env.settings.data_dir / station["id"]
        _write_station_db(
            directory,
            active=[("active1", 120)],
            pending=[("pending1", 250)],
        )
        covers = directory / "covers"
        covers.mkdir(exist_ok=True)
        (covers / "c.jpg").write_bytes(b"c" * 40)
        # Preserved gateway backup archive.
        backup_id = "bk_preview_1"
        backup_name = f"{backup_id}-{station['id']}-full.tar.gz"
        env.settings.backups_dir.mkdir(parents=True, exist_ok=True)
        (env.settings.backups_dir / backup_name).write_bytes(b"z" * 300)
        conn = platform_db.open_db(env.settings)
        try:
            now = env.clock.now().isoformat()
            conn.execute(
                "INSERT INTO backups(id, station_id, type, trigger_type, state, file_name, size_bytes, created_at) "
                "VALUES(?, ?, 'full', 'manual', 'success', ?, 300, ?)",
                (backup_id, station["id"], backup_name, now),
            )
            conn.commit()
        finally:
            conn.close()

        preview = env.client.get(
            f"/api/admin/stations/{station['slug']}/delete-preview"
        )
        assert preview.status_code == 200, preview.text
        data = preview.json()
        assert data["tracks"] == 1
        assert data["active_tracks"] == 1
        assert data["pending_delete_tracks"] == 1
        assert data["pending_delete_bytes"] == 250
        assert data["music_bytes"] >= 370
        assert data["cover_bytes"] == 40
        assert data["db_bytes"] > 0
        assert data["bytes"] >= data["music_bytes"] + data["cover_bytes"]
        assert data["backup_bytes"] == 300
        assert data["backup_files"] == 1
        assert data["backups_preserved"] is True
        assert data["sizes"]["pending_delete_tracks"] == 1
        assert data["sizes"]["pending_delete_bytes"] == 250
        assert data["sizes"]["tracks"] == 1
        assert data["deleting"] is False
        assert data["can_delete"] is True

        # Unreadable SQLite (corrupt content) must be null, not zero.
        original_db = (directory / "app.db").read_bytes()
        (directory / "app.db").write_bytes(b"not a sqlite database")
        corrupt = env.client.get(
            f"/api/admin/stations/{station['slug']}/delete-preview"
        ).json()
        assert corrupt["tracks"] is None
        assert corrupt["active_tracks"] is None
        assert corrupt["pending_delete_tracks"] is None
        assert corrupt["pending_delete_bytes"] is None
        # Restore DB and make traversal fail -> size fields must be null.
        (directory / "app.db").write_bytes(original_db)

        def broken_walk(path, *, followlinks=False, onerror=None, **kwargs):
            if onerror is not None:
                onerror(PermissionError("denied"))
            return iter(())

        monkeypatch.setattr(platform_registry.os, "walk", broken_walk)
        broken = env.client.get(
            f"/api/admin/stations/{station['slug']}/delete-preview"
        ).json()
        assert broken["bytes"] is None
        assert broken["music_bytes"] is None
        assert broken["cover_bytes"] is None
        monkeypatch.undo()
        assert broken["total_with_backups_bytes"] is None

        # Stale validation on DELETE is rejected before any state change.
        stale = env.client.request(
            "DELETE",
            f"/api/admin/stations/{station['slug']}",
            headers=env.owner_headers,
            json={"confirm_name": "Preview Radio", "station_id": "st_other"},
        )
        assert stale.status_code == 409
        assert stale.json()["detail"]["code"] == "station_changed"
        # A queued/running backup blocks deletion; completed archive does not.
        conn = platform_db.open_db(env.settings)
        try:
            conn.execute(
                "INSERT INTO disk_reservations(owner_id, station_id, kind, reserved_bytes, created_at, updated_at) "
                "VALUES(?, ?, 'station', 777, ?, ?)",
                (
                    station["id"],
                    station["id"],
                    env.clock.now().isoformat(),
                    env.clock.now().isoformat(),
                ),
            )
            conn.execute(
                "UPDATE backups SET state='running' WHERE id = ?", (backup_id,)
            )
            conn.commit()
        finally:
            conn.close()
        blocked = env.client.request(
            "DELETE",
            f"/api/admin/stations/{station['slug']}",
            headers=env.owner_headers,
            json={"confirm_name": "Preview Radio"},
        )
        assert blocked.status_code == 409
        assert blocked.json()["detail"]["code"] == "backup_in_progress"
        assert directory.is_dir()
        conn = platform_db.open_db(env.settings)
        try:
            conn.execute(
                "UPDATE backups SET state='success' WHERE id = ?", (backup_id,)
            )
            conn.commit()
        finally:
            conn.close()

        # Incomplete cleanup is a visible tombstone with a retryable preview.
        env.runner.fail_actions.add("stop")
        failed = env.client.request(
            "DELETE",
            f"/api/admin/stations/{station['slug']}",
            headers=env.owner_headers,
            json={"confirm_name": "Preview Radio"},
        )
        assert failed.status_code == 500
        assert failed.json()["detail"]["code"] == "delete_incomplete"
        tomb = env.client.get(
            f"/api/admin/stations/{station['slug']}/delete-preview"
        )
        assert tomb.status_code == 200, tomb.text
        tomb_data = tomb.json()
        assert tomb_data["deleting"] is True
        assert tomb_data["delete_status"] == "incomplete"
        assert tomb_data["can_retry"] is True
        assert tomb_data["deleting_error_id"] == failed.json()["detail"]["error_id"]
        assert directory.is_dir()

        env.runner.fail_actions.clear()
        deleted = env.client.request(
            "DELETE",
            f"/api/admin/stations/{station['slug']}",
            headers=env.owner_headers,
            json={"confirm_name": "Preview Radio"},
        )
        assert deleted.status_code == 200, deleted.text
        result = deleted.json()
        assert result["deleted_station_id"] == station["id"]
        assert result["backups_preserved"] is True
        assert result["backup_bytes"] == 300
        assert result["backup_files"] == 1
        assert result["station_dir_removed"] is True
        _assert_gone(directory)
        assert (env.settings.backups_dir / backup_name).exists()
        assert _no_process_holds_path(directory)
        assert all(row["id"] != station["id"] for row in db_conn(env)["stations"])
        conn = platform_db.open_db(env.settings)
        try:
            assert conn.execute(
                "SELECT COUNT(*) FROM disk_reservations WHERE station_id = ?",
                (station["id"],),
            ).fetchone()[0] == 0
        finally:
            conn.close()
        conn = platform_db.open_db(env.settings)
        try:
            released = conn.execute(
                "SELECT * FROM slug_history WHERE slug = ?", (station["slug"],)
            ).fetchall()
            assert released and released[0]["released_at"]
        finally:
            conn.close()
        assert env.client.get(
            f"/api/admin/stations/{station['slug']}/delete-preview"
        ).status_code == 404


def test_delete_preview_revision_rejects_stale_station_delete_without_side_effects(tmp_path):
    with platform_env(tmp_path) as env:
        station = create_station(
            env, name="Stale Target", slug="stale-target", icon="Orbit", color="#B9A5E8"
        )["station"]
        preview = env.client.get(
            f"/api/admin/stations/{station['slug']}/delete-preview"
        )
        assert preview.status_code == 200, preview.text
        data = preview.json()
        assert data["station_id"] == station["id"]
        assert data["revision"] == int(station["revision"])
        old_revision = int(data["revision"])

        # Another owner changes the station between preview and delete.
        changed = env.client.put(
            f"/api/admin/stations/{station['slug']}/config",
            headers=env.owner_headers,
            json={"revision": old_revision, "description": "Изменено после preview"},
        )
        assert changed.status_code == 200, changed.text
        fresh_preview = env.client.get(
            f"/api/admin/stations/{station['slug']}/delete-preview"
        ).json()
        assert fresh_preview["station_id"] == station["id"]
        assert int(fresh_preview["revision"]) > old_revision

        directory = env.settings.data_dir / station["id"]
        assert directory.is_dir()
        stale = env.client.request(
            "DELETE",
            f"/api/admin/stations/{station['slug']}",
            headers=env.owner_headers,
            json={
                "confirm_name": "Stale Target",
                "station_id": data["station_id"],
                "revision": old_revision,
            },
        )
        assert stale.status_code == 409, stale.text
        stale_detail = stale.json()["detail"]
        assert stale_detail["code"] == "station_changed"
        assert stale_detail["current_revision"] == int(fresh_preview["revision"])
        # No side effects: row remains active, not tombstoned, files still there.
        conn = platform_db.open_db(env.settings)
        try:
            row = conn.execute(
                "SELECT deleting FROM stations WHERE id = ?", (station["id"],)
            ).fetchone()
            assert row is not None and int(row["deleting"] or 0) == 0
        finally:
            conn.close()
        assert directory.is_dir()
        assert all(action != "stop" for action, _sid in env.runner.calls)

        # A second stale station_id is also rejected before any side effect.
        wrong_target = env.client.request(
            "DELETE",
            f"/api/admin/stations/{station['slug']}",
            headers=env.owner_headers,
            json={
                "confirm_name": "Stale Target",
                "station_id": "st_other000000",
                "revision": fresh_preview["revision"],
            },
        )
        assert wrong_target.status_code == 409
        assert wrong_target.json()["detail"]["code"] == "station_changed"

        deleted = env.client.request(
            "DELETE",
            f"/api/admin/stations/{station['slug']}",
            headers=env.owner_headers,
            json={
                "confirm_name": "Stale Target",
                "station_id": fresh_preview["station_id"],
                "revision": fresh_preview["revision"],
            },
        )
        assert deleted.status_code == 200, deleted.text
        assert deleted.json()["deleted_station_id"] == station["id"]
        _assert_gone(directory)


def test_platform_stop_reconciles_station_backend_and_purges_pending(tmp_path, monkeypatch):
    # Station-side endpoint/controller contract on a real station DB.
    root = tmp_path / "station"
    settings = Settings(
        db_path=root / "app.db",
        music_dir=root / "music",
        cover_dir=root / "covers",
        playlist_cover_dir=root / "covers" / "playlists",
        engine_dir=root / "run",
        engine_queue_file=root / "run" / "engine-queue.txt",
        engine_socket=root / "run" / "liquidsoap.sock",
        queue_link_dir=root / "run" / "queue",
        encoder_file=root / "etc" / "encoder.liq",
        station_file=root / "etc" / "station.liq",
        internal_token="station-internal-token",
        public_base_url="https://vanilladream.duckdns.org",
        public_origins=(
            "https://radio.example.test",
            "https://reserve.example.test",
            "https://vanilladream.duckdns.org",
        ),
        backend_url="http://127.0.0.1:8100",
        icecast_stats_url="http://127.0.0.1:8101/status-json.xsl",
        icecast_admin_user="admin",
        icecast_admin_password="icecast-secret",
        secure_cookies=False,
        scheduler_tick=3600.0,
        frontend_dist=root / "frontend",
        log_dir=root / "logs",
        min_free_bytes=0,
        scheduler_enabled=False,
        lfdr_api_url="",
        platform_internal_token="station-platform-token",
        station_id="st_0123456789ab",
    )
    settings.encoder_file.parent.mkdir(parents=True, exist_ok=True)
    settings.encoder_file.write_text("encoder_bitrate = 128\n", encoding="utf-8")
    settings.station_file.write_text(
        'station_name = "Station"\nstation_description = ""\nstation_genre = ""\n',
        encoding="utf-8",
    )
    clock = FakeClock(datetime(2026, 12, 15, 12, 50, tzinfo=timezone.utc))
    engine = FakeEngine()
    icecast = FakeIcecast()
    station = StationController(
        settings,
        clock,
        engine=engine,
        icecast=icecast,
        runner=FakeRunner(),
        audio_probe=lambda *_: None,
    )
    app = create_app(
        settings=settings, clock=clock, station=station, engine=engine, icecast=icecast
    )
    with TestClient(app) as client:
        from app import auth as station_auth
        from tests.conftest import ADMIN_PASSWORD

        conn = db.open_db(settings)
        try:
            station_auth.set_admin_password(conn, ADMIN_PASSWORD, clock.now())
            conn.commit()
        finally:
            conn.close()
        login_resp = client.post("/api/auth/login", json={"password": ADMIN_PASSWORD})
        client.headers.update({"X-CSRF-Token": login_resp.json()["csrf_token"]})
        mp3 = write_mp3(root / "pending.mp3", title="Удалить", artist="Автор")
        track = upload_and_get(client, mp3)
        playlist = make_playlist(client, "Один", [track["id"]])
        played = client.post(f"/api/admin/playlists/{playlist['id']}/play", json={"mode": "now", "state_revision": live_revision(client)})
        assert played.status_code == 200, played.text
        play_next(
            SimpleNamespace(
                client=client,
                clock=clock,
                engine=engine,
                icecast=icecast,
                app=app,
                settings=settings,
                internal_token="station-internal-token",
            )
        )
        conn = db.open_db(settings)
        try:
            row = conn.execute(
                "SELECT path FROM tracks WHERE id=?", (track["id"],)
            ).fetchone()
            path = settings.music_dir / row["path"]
        finally:
            conn.close()
        # Simulate the production failure: platform stopped the engine but the
        # station DB still has desired=playing, current playback and pending delete.
        client.request("DELETE", f"/api/admin/tracks/{track['id']}", json={"mode": "after"})
        conn = db.open_db(settings)
        try:
            db.set_setting(conn, "desired_state", "playing")
            db.set_setting(conn, "_engine_sync_error", "2026-12-15T12:55:00Z")
            conn.execute(
                "UPDATE tracks SET pending_delete_reason='queue_sync_failed' WHERE id = ?",
                (track["id"],),
            )
            conn.commit()
        finally:
            conn.close()
        assert path.exists()

        reconciled = client.post(
            "/api/internal/station/stopped",
            headers={
                "X-VD-Platform-Token": "station-platform-token",
                "X-VD-Station-Id": "st_0123456789ab",
            },
            json={},
        )
        assert reconciled.status_code == 200, reconciled.text
        body = reconciled.json()
        assert body["ok"] is True and body["desired"] == "stopped"
        _assert_gone(path)
        conn = db.open_db(settings)
        try:
            assert db.get_setting(conn, "desired_state") == "stopped"
            assert db.get_setting(conn, "_engine_sync_error") == ""
            assert db.get_setting(conn, "_stopping") == "1"
            assert conn.execute("SELECT COUNT(*) FROM tracks WHERE id=?", (track["id"],)).fetchone()[0] == 0
            assert conn.execute("SELECT COUNT(*) FROM playback_state").fetchone()[0] == 0
        finally:
            conn.close()

    # Gateway lifecycle stop calls the station reconciliation endpoint and exposes
    # its honest result.
    with platform_env(tmp_path) as env:
        station_row = create_station(
            env, name="Stop Radio", slug="stop-radio", icon="Orbit", color="#B9A5E8"
        )["station"]
        called = {}

        async def fake_reconcile(app, row):
            called["station_id"] = row["id"]
            return {"applied": True, "desired": "stopped", "state": "off"}

        monkeypatch.setattr(platform_proxy, "reconcile_station_stopped", fake_reconcile)
        # Non-operation legacy primary stop keeps the worker stop + station
        # reconcile contract and reports its honest convergence result.
        stopped = env.client.post(
            f"/api/admin/stations/{station_row['slug']}/stop",
            headers=env.owner_headers,
        )
        assert stopped.status_code == 200, stopped.text
        data = stopped.json()
        assert called["station_id"] == station_row["id"]
        assert data["station_state_synced"] is True
        assert data["station_state_sync"] == {
            "applied": True,
            "desired": "stopped",
            "state": "off",
        }
        assert ("stop", station_row["id"]) in env.runner.calls

        # The legacy station path proxies the playback-operation stop to the
        # station backend and returns its operation fields without a direct
        # gateway worker call.
        env.runner.calls.clear()
        env.station.lifecycle_calls.clear()
        proxied = env.client.post(
            f"/api/admin/stations/{station_row['slug']}/station/stop",
            headers=env.owner_headers,
            json={"operation_id": "op_stop_proxy"},
        )
        assert proxied.status_code == 200, proxied.text
        proxied_body = proxied.json()
        assert proxied_body["operation_id"] == "op_stop_proxy"
        assert proxied_body["phase"] == "confirmed"
        assert proxied_body["state"] == "off"
        assert proxied_body["desired"] == "stopped"
        assert proxied_body["active_operation"] is None
        assert proxied_body["last_operation"]["operation_id"] == "op_stop_proxy"
        assert env.runner.calls == []
        assert env.station.lifecycle_calls[-1]["path"] == "/api/admin/station/stop"
