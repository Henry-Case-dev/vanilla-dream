"""VD-RADIO-STABILITY-05: station/exports/file-version integrity lane."""

from __future__ import annotations

import asyncio
import io
import json
import shutil
import zipfile
from datetime import timedelta
from pathlib import Path

import mutagen
import pytest

from app import db, exports, media, queue_engine, util
from app.config import UNIT_LIQUIDSOAP
from tests.helpers import write_mp3


def _conn(env):
    return db.open_db(env.settings)


def _row(env, track_id):
    conn = _conn(env)
    try:
        return conn.execute("SELECT * FROM tracks WHERE id = ?", (track_id,)).fetchone()
    finally:
        conn.close()


def _track_path(env, row) -> Path:
    path = Path(str(row["path"]))
    return path if path.is_absolute() else env.settings.music_dir / path


def _upload(env, name: str, seconds: float, title: str = "Track", artist: str = "Artist"):
    path = write_mp3(
        env.settings.music_dir.parent / f"{name}.mp3",
        seconds=seconds,
        title=title,
        artist=artist,
    )
    response = env.client.post(
        "/api/admin/tracks/upload",
        files={"file": (path.name, path.read_bytes(), "audio/mpeg")},
    )
    assert response.status_code == 201, response.text
    return response.json()["track"]


def _replace(env, track_id: str, name: str, seconds: float, title: str, artist: str):
    path = write_mp3(
        env.settings.music_dir.parent / f"{name}.mp3",
        seconds=seconds,
        title=title,
        artist=artist,
    )
    response = env.client.post(
        "/api/admin/tracks/upload",
        files={"file": (path.name, path.read_bytes(), "audio/mpeg")},
    )
    assert response.status_code == 202, response.text
    pending_id = response.json()["pending"]["id"]
    decided = env.client.post(
        f"/api/admin/uploads/{pending_id}/decide",
        json={"action": "replace", "track_id": track_id},
    )
    assert decided.status_code == 200, decided.text
    assert decided.json()["status"] == "replaced"
    return path


def _mount(env, present: bool = True) -> None:
    env.icecast.payload = {
        "available": True,
        "mount_present": present,
        "listeners": 1,
        "bitrate": 128,
        "title": "Track - Artist",
        "error": None,
    }


def _start_current(env) -> dict:
    started = env.client.post("/api/admin/station/start")
    assert started.status_code == 200, started.text
    env.app.state.scheduler.tick()
    queue = env.client.get("/api/admin/queue").json()
    assert queue["items"], queue
    item = queue["items"][0]
    link = Path(env.settings.queue_link_dir) / f"{item['id']}.mp3"
    response = env.client.post(
        "/api/internal/engine/track-start",
        data={"f": str(link), "ts": f"{env.clock.now().timestamp():.3f}"},
        headers={"X-Internal-Token": env.internal_token},
    )
    assert response.status_code == 200, response.text
    return item


def _clear_playback_and_links(env) -> None:
    conn = _conn(env)
    try:
        conn.execute("DELETE FROM playback_state")
        conn.execute("DELETE FROM queue_positions")
        conn.commit()
    finally:
        conn.close()
    shutil.rmtree(env.settings.queue_link_dir, ignore_errors=True)


# ---------------------------------------------------------------------------
# Current instance duration snapshot (M03)
# ---------------------------------------------------------------------------


def test_current_duration_snapshot_keeps_5min_instance_after_2min_replacement(env, admin):
    track = _upload(env, "dur-long", 300.0, title="Duration", artist="Artist")
    _mount(env)
    _start_current(env)
    env.clock.advance(130)

    _replace(env, track["id"], "dur-short", 120.0, "Duration", "Artist")

    conn = _conn(env)
    try:
        state = conn.execute("SELECT * FROM playback_state WHERE singleton = 1").fetchone()
        assert float(state["duration"]) == pytest.approx(300.0, abs=2.0)
        assert float(_row(env, track["id"])["duration"]) == pytest.approx(120.0, abs=2.0)
        status = env.station.status(conn, env.clock.now())
        playback = queue_engine.playback_payload(conn, env.settings, env.clock.now())
    finally:
        conn.close()
    # 130 s into a 300 s instance: the 120 s catalog value must not declare it
    # finished or stall the station.
    assert status["has_current"] is True
    assert status["state"] == "on_air"
    assert playback is not None and playback["duration"] == pytest.approx(300.0, abs=2.0)


def test_current_duration_snapshot_keeps_2min_instance_after_5min_replacement(env, admin):
    track = _upload(env, "dur-short2", 120.0, title="Duration2", artist="Artist")
    _mount(env)
    _start_current(env)
    env.app.state.scheduler.tick()
    env.clock.advance(130)

    _replace(env, track["id"], "dur-long2", 300.0, "Duration2", "Artist")

    conn = _conn(env)
    try:
        state = conn.execute("SELECT * FROM playback_state WHERE singleton = 1").fetchone()
        assert float(state["duration"]) == pytest.approx(120.0, abs=2.0)
        assert float(_row(env, track["id"])["duration"]) == pytest.approx(300.0, abs=2.0)
        status = env.station.status(conn, env.clock.now())
        playback = queue_engine.playback_payload(conn, env.settings, env.clock.now())
    finally:
        conn.close()
    # The old 2-minute instance is over; the new 5-minute catalog duration must
    # not keep a finished instance alive.
    assert status["has_current"] is False
    assert status["reason"] == "playback_stalled"
    assert playback is not None and playback["duration"] == pytest.approx(120.0, abs=2.0)


# ---------------------------------------------------------------------------
# Export transfers (X01)
# ---------------------------------------------------------------------------


def _ready_export(env, track_ids):
    conn = _conn(env)
    try:
        status, payload = exports.create_export(
            conn,
            env.settings,
            {"scope": "tracks", "ids": track_ids, "format": "zip", "metadata": "original"},
            env.clock.now(),
        )
        assert status == 202
        job_id = payload["job"]["id"]
    finally:
        conn.close()
    exports.process_job(env.settings, job_id, env.clock.now())
    conn = _conn(env)
    try:
        row = conn.execute("SELECT * FROM export_jobs WHERE id = ?", (job_id,)).fetchone()
    finally:
        conn.close()
    assert row["state"] == "ready", dict(row)
    return job_id, Path(row["archive_path"])


def test_two_parallel_downloads_survive_expiry_until_both_finish(env, admin):
    track = _upload(env, "exp-par", 1.0, title="Parallel", artist="Artist")
    job_id, archive = _ready_export(env, [track["id"]])
    conn = _conn(env)
    try:
        conn.execute(
            "UPDATE export_jobs SET expires_at = ? WHERE id = ?",
            ("2020-01-01T00:00:00.000Z", job_id),
        )
        conn.commit()
        assert exports.mark_downloading(conn, job_id, env.clock.now()) == 1
        assert exports.mark_downloading(conn, job_id, env.clock.now()) == 2
        env.clock.advance(31 * 60)
        exports.cleanup_exports(conn, env.settings, env.clock.now())
        assert exports.get_job(conn, job_id)["state"] == "downloading"
        assert exports.get_job(conn, job_id)["active_downloads"] == 2
        assert archive.exists()
    finally:
        conn.close()

    exports.finish_download(env.settings, job_id)
    conn = _conn(env)
    try:
        env.clock.advance(6 * 60 * 60)
        exports.cleanup_exports(conn, env.settings, env.clock.now())
        job = exports.get_job(conn, job_id)
        assert job["state"] == "downloading"
        assert job["active_downloads"] == 1
        assert archive.exists()
    finally:
        conn.close()

    exports.finish_download(env.settings, job_id)
    conn = _conn(env)
    try:
        exports.cleanup_exports(conn, env.settings, env.clock.now())
    finally:
        conn.close()
    assert not archive.exists()
    conn = _conn(env)
    try:
        assert conn.execute(
            "SELECT 1 FROM export_jobs WHERE id = ?", (job_id,)
        ).fetchone() is None
    finally:
        conn.close()


def test_finishing_one_job_does_not_release_another(env, admin):
    first = _upload(env, "exp-a", 1.0, title="A", artist="Artist")
    second = _upload(env, "exp-b", 1.0, title="B", artist="Artist")
    job_a, archive_a = _ready_export(env, [first["id"]])
    job_b, archive_b = _ready_export(env, [second["id"]])
    conn = _conn(env)
    try:
        conn.execute(
            "UPDATE export_jobs SET expires_at = ? WHERE id IN (?, ?)",
            ("2020-01-01T00:00:00.000Z", job_a, job_b),
        )
        conn.commit()
        exports.mark_downloading(conn, job_a, env.clock.now())
        exports.mark_downloading(conn, job_b, env.clock.now())
    finally:
        conn.close()

    exports.finish_download(env.settings, job_b)
    conn = _conn(env)
    try:
        assert exports.get_job(conn, job_b)["state"] == "ready"
        exports.cleanup_exports(conn, env.settings, env.clock.now())
        assert exports.get_job(conn, job_a)["state"] == "downloading"
        assert archive_a.exists()
        assert conn.execute(
            "SELECT 1 FROM export_jobs WHERE id = ?", (job_b,)
        ).fetchone() is None
    finally:
        conn.close()
    assert not archive_b.exists()

    exports.finish_download(env.settings, job_a)
    conn = _conn(env)
    try:
        exports.cleanup_exports(conn, env.settings, env.clock.now())
    finally:
        conn.close()
    assert not archive_a.exists()


def test_startup_reconciles_crashed_transfer_counter(env, admin):
    track = _upload(env, "exp-crash", 1.0, title="Crash", artist="Artist")
    job_id, archive = _ready_export(env, [track["id"]])
    conn = _conn(env)
    try:
        exports.mark_downloading(conn, job_id, env.clock.now())
        assert exports.get_job(conn, job_id)["active_downloads"] == 1
        exports.startup_cleanup(conn, env.settings, env.clock.now())
        job = exports.get_job(conn, job_id)
        assert job["active_downloads"] == 0
        assert job["state"] == "ready"
        assert archive.exists()
    finally:
        conn.close()


def _run_file_response(response, headers=()):
    messages = []

    async def send(message):
        messages.append(message)

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    scope = {
        "type": "http",
        "method": "GET",
        "headers": list(headers),
        "extensions": {},
        "asgi": {"spec_version": "2.4"},
    }
    asyncio.run(response(scope, receive, send))
    return messages


def test_archive_lease_releases_on_malformed_range_400(env, admin):
    track = _upload(env, "lease-400", 1.0, title="Lease400", artist="Artist")
    job_id, archive = _ready_export(env, [track["id"]])
    lease = exports.archive_lease(env.settings, job_id, env.clock.now())
    response = util.LeasedFileResponse(
        archive, media_type="application/zip", lease=lease
    )
    messages = _run_file_response(response, [(b"range", b"bytes=abc")])
    assert any(message.get("status") == 400 for message in messages)
    conn = _conn(env)
    try:
        job = exports.get_job(conn, job_id)
        assert job["active_downloads"] == 0
        assert job["state"] == "ready"
        assert archive.exists()
    finally:
        conn.close()


def test_archive_lease_releases_on_unsatisfiable_range_416(env, admin):
    track = _upload(env, "lease-416", 1.0, title="Lease416", artist="Artist")
    job_id, archive = _ready_export(env, [track["id"]])
    lease = exports.archive_lease(env.settings, job_id, env.clock.now())
    response = util.LeasedFileResponse(
        archive, media_type="application/zip", lease=lease
    )
    messages = _run_file_response(response, [(b"range", b"bytes=999999999-")])
    assert any(message.get("status") == 416 for message in messages)
    conn = _conn(env)
    try:
        job = exports.get_job(conn, job_id)
        assert job["active_downloads"] == 0
        assert job["state"] == "ready"
    finally:
        conn.close()


def test_leased_archive_response_factory_success_and_disconnect(env, admin):
    track = _upload(env, "factory-ok", 1.0, title="FactoryOk", artist="Artist")
    job_id, archive = _ready_export(env, [track["id"]])
    response = exports.leased_archive_response(
        env.settings, job_id, env.clock.now(), archive, "archive.zip"
    )
    messages = _run_file_response(response)
    assert any(message.get("status") == 200 for message in messages)
    conn = _conn(env)
    try:
        assert exports.get_job(conn, job_id)["active_downloads"] == 0
        assert exports.get_job(conn, job_id)["state"] == "ready"
    finally:
        conn.close()

    response = exports.leased_archive_response(
        env.settings, job_id, env.clock.now(), archive, "archive.zip"
    )

    async def send(message):
        if message.get("type") == "http.response.body":
            raise ConnectionResetError("disconnect")
        return None

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    scope = {
        "type": "http",
        "method": "GET",
        "headers": [],
        "extensions": {},
        "asgi": {"spec_version": "2.4"},
    }
    with pytest.raises(ConnectionResetError):
        asyncio.run(response(scope, receive, send))
    conn = _conn(env)
    try:
        assert exports.get_job(conn, job_id)["active_downloads"] == 0
        assert exports.get_job(conn, job_id)["state"] == "ready"
    finally:
        conn.close()


def test_leased_archive_response_factory_releases_on_416(env, admin):
    track = _upload(env, "factory-416", 1.0, title="Factory416", artist="Artist")
    job_id, archive = _ready_export(env, [track["id"]])
    response = exports.leased_archive_response(
        env.settings, job_id, env.clock.now(), archive, "archive.zip"
    )
    messages = _run_file_response(response, [(b"range", b"bytes=999999999-")])
    assert any(message.get("status") == 416 for message in messages)
    conn = _conn(env)
    try:
        job = exports.get_job(conn, job_id)
        assert job["active_downloads"] == 0
        assert job["state"] == "ready"
    finally:
        conn.close()


def test_leased_preview_response_factory_holds_and_releases(env, admin):
    track = _upload(env, "factory-preview", 1.0, title="FactoryPreview", artist="Artist")
    row = _row(env, track["id"])
    old_path = _track_path(env, row)
    conn = _conn(env)
    try:
        response = media.leased_file_response(
            conn,
            env.settings,
            old_path,
            "preview",
            env.clock.now(),
            media_type="audio/mpeg",
            headers={"Accept-Ranges": "bytes"},
        )
    finally:
        conn.close()
    _replace(env, track["id"], "factory-preview-new", 2.0, "FactoryPreview", "Artist")
    conn = _conn(env)
    try:
        assert media.cleanup_retained_files(conn, env.settings) == 0
        assert old_path.exists()
    finally:
        conn.close()
    messages = _run_file_response(response)
    assert any(message.get("status") == 200 for message in messages)
    conn = _conn(env)
    try:
        assert media.cleanup_retained_files(conn, env.settings) == 1
    finally:
        conn.close()
    assert not old_path.exists()


def test_archive_lease_releases_on_early_exception_and_is_idempotent(env, admin):
    track = _upload(env, "lease-err", 1.0, title="LeaseErr", artist="Artist")
    job_id, archive = _ready_export(env, [track["id"]])
    lease = exports.archive_lease(env.settings, job_id, env.clock.now())
    response = util.LeasedFileResponse(
        archive.with_name("missing-archive.zip"), media_type="application/zip", lease=lease
    )
    with pytest.raises(RuntimeError):
        _run_file_response(response)
    lease.release()
    lease.release()
    conn = _conn(env)
    try:
        job = exports.get_job(conn, job_id)
        assert job["active_downloads"] == 0
        assert job["state"] == "ready"
    finally:
        conn.close()


def test_preview_version_hold_blocks_early_unlink_and_releases(env, admin):
    track = _upload(env, "preview-hold", 1.0, title="Preview", artist="Artist")
    row = _row(env, track["id"])
    old_path = _track_path(env, row)
    conn = _conn(env)
    try:
        lease = media.hold_version(
            conn, env.settings, old_path, "preview", env.clock.now()
        )
    finally:
        conn.close()
    _replace(env, track["id"], "preview-new", 2.0, "Preview", "Artist")
    conn = _conn(env)
    try:
        assert media.cleanup_retained_files(conn, env.settings) == 0
        assert old_path.exists()
    finally:
        conn.close()
    lease.release()
    conn = _conn(env)
    try:
        assert media.cleanup_retained_files(conn, env.settings) == 1
    finally:
        conn.close()
    assert not old_path.exists()


def test_export_files_reports_available_and_missing(env, admin):
    first = _upload(env, "files-miss-a", 1.0, title="Files A", artist="Artist")
    second = _upload(env, "files-miss-b", 1.0, title="Files B", artist="Artist")
    second_path = _track_path(env, _row(env, second["id"]))
    second_path.unlink()
    response = env.client.post(
        "/api/admin/exports",
        json={
            "scope": "tracks",
            "ids": [first["id"], second["id"], "missing-id"],
            "format": "files",
        },
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert len(body["files"]) == 1
    assert body["total"] == 1
    assert body["requested"] == 3
    assert body["complete"] is False
    by_id = {item["track_id"]: item for item in body["missing"]}
    assert by_id[second["id"]]["reason"] == "file_not_found"
    assert by_id["missing-id"]["reason"] == "track_not_found"


def test_zip_partial_archive_reports_missing_positions(env, admin):
    first = _upload(env, "zip-miss-a", 1.0, title="Zip A", artist="Artist")
    second = _upload(env, "zip-miss-b", 1.0, title="Zip B", artist="Artist")
    conn = _conn(env)
    try:
        status, payload = exports.create_export(
            conn,
            env.settings,
            {"scope": "tracks", "ids": [first["id"], second["id"]], "format": "zip"},
            env.clock.now(),
        )
        assert status == 202
        job_id = payload["job"]["id"]
    finally:
        conn.close()
    _track_path(env, _row(env, second["id"])).unlink()
    exports.process_job(env.settings, job_id, env.clock.now())
    conn = _conn(env)
    try:
        job = exports.get_job(conn, job_id)
    finally:
        conn.close()
    assert job["state"] == "ready", job
    assert job["complete"] is False
    assert [item["track_id"] for item in job["missing"]] == [second["id"]]
    archive = env.client.get(f"/api/admin/exports/{job_id}/archive")
    with zipfile.ZipFile(io.BytesIO(archive.content)) as zf:
        names = zf.namelist()
        assert any(name.endswith(".mp3") for name in names)
        assert "Zip A" in "".join(names)
        assert "Zip B" not in "".join(names)
        playlist = zf.read("playlist.m3u8").decode("utf-8")
        assert "Zip A" in playlist and "Zip B" not in playlist


def test_export_snapshot_keeps_original_cover_after_later_edit(env, admin):
    from tests.helpers import jpeg_bytes

    path = write_mp3(
        env.settings.music_dir.parent / "exp-cover-orig.mp3",
        seconds=1.0,
        title="Cover original",
        artist="Artist",
        cover=True,
    )
    response = env.client.post(
        "/api/admin/tracks/upload",
        files={"file": (path.name, path.read_bytes(), "audio/mpeg")},
    )
    assert response.status_code == 201, response.text
    track = response.json()["track"]
    row = _row(env, track["id"])
    original_cover = (env.settings.cover_dir / row["cover_path"]).read_bytes()

    conn = _conn(env)
    try:
        status, payload = exports.create_export(
            conn,
            env.settings,
            {"scope": "tracks", "ids": [track["id"]], "format": "zip", "metadata": "tags"},
            env.clock.now(),
        )
        assert status == 202
        job_id = payload["job"]["id"]
    finally:
        conn.close()

    changed = env.client.put(
        f"/api/admin/tracks/{track['id']}",
        data={"cover_action": "replace"},
        files={
            "cover": ("new.jpg", jpeg_bytes(color=(10, 20, 30)), "image/jpeg"),
        },
    )
    assert changed.status_code == 200, changed.text

    exports.process_job(env.settings, job_id, env.clock.now())
    archive = env.client.get(f"/api/admin/exports/{job_id}/archive")
    assert archive.status_code == 200, archive.text
    with zipfile.ZipFile(io.BytesIO(archive.content)) as zf:
        name = [n for n in zf.namelist() if n.endswith(".mp3")][0]
        audio = mutagen.File(io.BytesIO(zf.read(name)))
        assert audio is not None
        assert audio.tags.getall("APIC")[0].data == original_cover


def test_export_snapshot_uses_cover_file_not_base64(env, admin):
    from tests.helpers import jpeg_bytes

    path = write_mp3(
        env.settings.music_dir.parent / "exp-cover.mp3",
        seconds=1.0,
        title="Cover",
        artist="Artist",
        cover=True,
    )
    response = env.client.post(
        "/api/admin/tracks/upload",
        files={"file": (path.name, path.read_bytes(), "audio/mpeg")},
    )
    assert response.status_code == 201, response.text
    track = response.json()["track"]
    conn = _conn(env)
    try:
        status, payload = exports.create_export(
            conn,
            env.settings,
            {"scope": "tracks", "ids": [track["id"]], "format": "zip", "metadata": "tags"},
            env.clock.now(),
        )
        assert status == 202
        job = conn.execute(
            "SELECT * FROM export_jobs WHERE id = ?", (payload["job"]["id"],)
        ).fetchone()
        item = json.loads(job["snapshot"])[0]
        assert "cover_data" not in item
        assert item["cover_snapshot"]
        assert Path(item["cover_snapshot"]).exists()
        assert Path(item["cover_snapshot"]).stat().st_size < 100_000
        assert jpeg_bytes()
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# Concrete file-version protection (M04/M05)
# ---------------------------------------------------------------------------


def test_old_file_version_kept_while_current_instance_plays(env, admin):
    track = _upload(env, "hold-cur", 60.0, title="Hold", artist="Artist")
    _start_current(env)
    old = _row(env, track["id"])
    old_path = _track_path(env, old)
    _replace(env, track["id"], "hold-cur-new", 2.0, "Hold", "Artist")
    conn = _conn(env)
    try:
        assert media.cleanup_retained_files(conn, env.settings) == 0
        assert old_path.exists()
    finally:
        conn.close()

    _clear_playback_and_links(env)
    conn = _conn(env)
    try:
        assert media.cleanup_retained_files(conn, env.settings) == 1
    finally:
        conn.close()
    assert not old_path.exists()


def test_direct_download_hold_blocks_early_unlink(env, admin):
    track = _upload(env, "hold-dl", 1.0, title="Download", artist="Artist")
    old = _row(env, track["id"])
    old_path = _track_path(env, old)
    conn = _conn(env)
    try:
        _path, _type, _disposition, release = exports.single_download(
            conn, env.settings, track["id"], "original", env.clock.now()
        )
        assert release is not None
    finally:
        conn.close()

    _replace(env, track["id"], "hold-dl-new", 2.0, "Download", "Artist")
    conn = _conn(env)
    try:
        holds = conn.execute("SELECT * FROM file_holds").fetchall()
        assert holds, "download hold disappeared"
        assert media.path_is_held(conn, old_path), (holds, old_path)
        assert media.cleanup_retained_files(conn, env.settings) == 0
        assert old_path.exists()
    finally:
        conn.close()

    release.unlink(missing_ok=True)
    conn = _conn(env)
    try:
        assert media.cleanup_retained_files(conn, env.settings) == 1
    finally:
        conn.close()
    assert not old_path.exists()


# ---------------------------------------------------------------------------
# Engine recovery (R01/R02)
# ---------------------------------------------------------------------------


def _status(env) -> dict:
    conn = _conn(env)
    try:
        return env.station.status(conn, env.clock.now())
    finally:
        conn.close()


def _auto(env) -> bool:
    conn = _conn(env)
    try:
        return env.station.auto_start_if_needed(conn, env.clock.now(), _status(env))
    finally:
        conn.close()


def _auto_with_status(env, status: dict) -> bool:
    conn = _conn(env)
    try:
        return env.station.auto_start_if_needed(conn, env.clock.now(), status)
    finally:
        conn.close()


def _controls(env, action: str) -> list[list[str]]:
    return [
        call
        for call in env.runner.calls
        if call[0] == "sudo"
        and call[-2] == action
        and call[-1] == UNIT_LIQUIDSOAP
    ]


def _playing_station(env) -> None:
    _upload(env, "recover", 300.0, title="Recover", artist="Artist")
    _mount(env)
    _start_current(env)
    env.runner.units[UNIT_LIQUIDSOAP] = "active"
    conn = _conn(env)
    try:
        env.station._clear_recovery_state(conn)
        conn.commit()
    finally:
        conn.close()


def test_recovery_does_not_restart_healthy_playing_station(env, admin):
    _playing_station(env)
    env.station.audio_probe = lambda *_: True
    before = len(_controls(env, "restart"))
    assert _auto(env) is False
    assert _auto(env) is False
    assert len(_controls(env, "restart")) == before


def test_recovery_does_not_restart_stopped_or_empty_source(env, admin):
    conn = _conn(env)
    try:
        db.set_setting(conn, "desired_state", "stopped")
        conn.commit()
    finally:
        conn.close()
    mount = _mount(env)
    env.runner.units[UNIT_LIQUIDSOAP] = "active"
    env.station.audio_probe = lambda *_: False
    before = len(_controls(env, "restart"))
    assert _auto(env) is False
    assert len(_controls(env, "restart")) == before

    conn = _conn(env)
    try:
        db.set_setting(conn, "desired_state", "playing")
        conn.commit()
    finally:
        conn.close()
    env.station.invalidate_unit_cache()
    assert _auto(env) is False
    assert len(_controls(env, "restart")) == before


def test_recovery_does_not_restart_exhausted_repeat_off_source(env, admin):
    _upload(env, "exhausted", 60.0, title="Exhausted", artist="Artist")
    env.runner.units[UNIT_LIQUIDSOAP] = "active"
    env.station.audio_probe = lambda *_: False
    status = {
        "desired": "playing",
        "unit_active": True,
        "unit_state": "active",
        "mount_present": True,
        "stats_available": True,
        "has_current": False,
        "state": "no_music",
        "reason": "playlist_exhausted",
        "source_has_tracks": True,
        "future_count": 0,
    }
    before = len(_controls(env, "restart"))
    conn = _conn(env)
    try:
        assert env.station.auto_start_if_needed(conn, env.clock.now(), status) is False
        env.clock.advance(120)
        assert env.station.auto_start_if_needed(conn, env.clock.now(), status) is False
    finally:
        conn.close()
    assert len(_controls(env, "restart")) == before


def test_recovery_restarts_proven_engine_error_even_with_empty_window(env, admin):
    _upload(env, "empty-error", 60.0, title="EmptyError", artist="Artist")
    env.runner.units[UNIT_LIQUIDSOAP] = "active"
    env.station.audio_probe = lambda *_: False
    status = {
        "desired": "playing",
        "unit_active": True,
        "unit_state": "active",
        "mount_present": True,
        "stats_available": True,
        "has_current": False,
        "state": "error",
        "reason": "engine_sync_failed",
        "source_has_tracks": True,
        "future_count": 0,
    }
    before = len(_controls(env, "restart"))
    assert _auto_with_status(env, status) is False
    env.clock.advance(46)
    assert _auto_with_status(env, status) is True
    assert len(_controls(env, "restart")) == before + 1


def test_recovery_restarts_proven_hung_engine_after_soft_measures(env, admin):
    _playing_station(env)
    env.station.audio_probe = lambda *_: False
    before = len(_controls(env, "restart"))

    assert _auto(env) is False  # first suspicion, soft reconciliation only
    assert len(_controls(env, "restart")) == before
    env.clock.advance(46)
    assert _auto(env) is True
    assert len(_controls(env, "restart")) == before + 1

    # Immediate retry is suppressed by the recovery cooldown.
    env.station.invalidate_unit_cache()
    env.runner.units[UNIT_LIQUIDSOAP] = "active"
    assert _auto(env) is False
    assert len(_controls(env, "restart")) == before + 1


def test_recovery_has_finite_restart_attempts(env, admin):
    _playing_station(env)
    env.station.audio_probe = lambda *_: False
    env.runner.fail_actions.add("restart")
    before = len(_controls(env, "restart"))

    for _ in range(3):
        env.station.invalidate_unit_cache()
        env.runner.units[UNIT_LIQUIDSOAP] = "active"
        _auto(env)  # first call only starts suspicion
        env.clock.advance(46)
        _auto(env)
        env.clock.advance(61)

    attempts = len(_controls(env, "restart")) - before
    assert attempts == 3
    env.station.invalidate_unit_cache()
    env.runner.units[UNIT_LIQUIDSOAP] = "active"
    env.clock.advance(61)
    assert _auto(env) is False
    assert len(_controls(env, "restart")) - before == 3
    assert _status(env)["recovery_blocked"] is True
