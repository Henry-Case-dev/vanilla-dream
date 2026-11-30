"""CORRECTIVE-06 MEDIA-01/MEDIA-02: shared space ledger and hold liveness.

MEDIA-01: every space consumer (ingest, library copy, replace, tag download,
ZIP export) claims bytes through one in-process ledger keyed by filesystem, so
two concurrent operations can never promise the same free bytes. Real
exhaustion still surfaces as a clear 507 and leaves no temporary file behind.

MEDIA-02: a hold belongs to a live consumer. A TTL sweep removes only holds
whose owner is gone; a streaming response renews the deadline and a live lease
is never swept, no matter how expired its row looks.
"""

from __future__ import annotations

import asyncio
import dataclasses
import threading
from datetime import timedelta
from pathlib import Path

import pytest

from app import db, exports, media, uploads
from app.util import ApiError, LeasedFileResponse, parse_iso
from tests.helpers import silent_mp3_bytes, upload_bytes, write_mp3


@pytest.fixture(autouse=True)
def _isolated_space_ledger():
    media.release_all_space_reservations()
    exports.release_all_space_reservations()
    yield
    media.release_all_space_reservations()
    exports.release_all_space_reservations()


def _conn(env):
    return db.open_db(env.settings)


def _music_dir(env) -> Path:
    env.settings.music_dir.mkdir(parents=True, exist_ok=True)
    return env.settings.music_dir


def _export_dir(env) -> Path:
    env.settings.export_dir.mkdir(parents=True, exist_ok=True)
    return env.settings.export_dir


def _control_free(monkeypatch, value: int) -> None:
    """One seam for every free-space probe, so no real disk is filled."""

    monkeypatch.setattr(media, "disk_free_bytes", lambda directory: int(value))


def _holds(conn) -> list:
    return conn.execute("SELECT * FROM file_holds ORDER BY created_at").fetchall()


def _hold_row(conn, hold_id: str):
    return conn.execute("SELECT * FROM file_holds WHERE id = ?", (hold_id,)).fetchone()


def _screen_file(env, name: str, size: int = 4096) -> Path:
    path = _music_dir(env) / name
    path.write_bytes(b"\0" * size)
    return path


def _count(conn, sql: str) -> int:
    return int(conn.execute(sql).fetchone()["c"])


def _pending_files(env) -> list[Path]:
    pending_dir = Path(env.settings.pending_dir)
    if not pending_dir.is_dir():
        return []
    return [entry for entry in pending_dir.iterdir() if entry.is_file()]


def _library_files(env) -> list[Path]:
    """Every file under music_dir, including staging leftovers."""

    root = _music_dir(env)
    return [entry for entry in root.rglob("*") if entry.is_file()]


# ---------------------------------------------------------------------------
# MEDIA-01: one shared space ledger
# ---------------------------------------------------------------------------


def test_parallel_reservations_never_share_the_same_free_bytes(env, monkeypatch):
    _control_free(monkeypatch, 1000)
    directory = _music_dir(env)
    first = media.reserve_space(directory)
    second = media.reserve_space(directory)
    try:
        first.ensure(600)
        assert media.reserved_bytes(directory) == 600
        assert media.available_bytes(directory) == 400

        with pytest.raises(ApiError) as caught:
            second.ensure(600)
        assert caught.value.status_code == 507
        assert caught.value.code == "not_enough_space"
        # The second operation may still claim exactly what is really left.
        second.ensure(400)
        assert media.reserved_bytes(directory) == 1000
        assert media.available_bytes(directory) == 0

        first.release()
        assert media.reserved_bytes(directory) == 400
        # Releasing a claim gives the bytes back to everyone else.
        second.ensure(600)
        assert media.reserved_bytes(directory) == 600
    finally:
        first.release()
        second.release()

    assert media.reserved_bytes(directory) == 0
    assert media.available_bytes(directory) == 1000


def test_concurrent_claims_serialize_on_one_budget(env, monkeypatch):
    _control_free(monkeypatch, 1000)
    directory = _music_dir(env)
    granted: list[media.SpaceReservation] = []
    denied: list[int] = []
    guard = threading.Lock()
    start = threading.Barrier(3)

    def worker(index: int) -> None:
        reservation = media.reserve_space(directory)
        try:
            start.wait(timeout=10)
            reservation.ensure(400)
        except ApiError:
            with guard:
                denied.append(index)
            reservation.release()
        else:
            with guard:
                granted.append(reservation)

    threads = [threading.Thread(target=worker, args=(index,)) for index in range(3)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=20)
    try:
        assert len(granted) == 2, [reservation.reserved for reservation in granted]
        assert len(denied) == 1
        assert media.reserved_bytes(directory) == 800
        assert media.available_bytes(directory) == 200
    finally:
        for reservation in granted:
            reservation.release()
    assert media.reserved_bytes(directory) == 0


def test_written_bytes_give_the_claim_back(env, monkeypatch):
    state = {"free": 1000}
    monkeypatch.setattr(media, "disk_free_bytes", lambda directory: state["free"])
    directory = _music_dir(env)
    writer = media.reserve_space(directory)
    try:
        writer.ensure(800)
        assert media.available_bytes(directory) == 200
        # 500 of those bytes reached the disk. Real free space now reflects
        # them, and the claim shrinks by the same amount instead of counting
        # them twice - availability must not change.
        state["free"] -= 500
        writer.note_written(500)
        assert writer.reserved == 300
        assert media.available_bytes(directory) == 200

        reader = media.reserve_space(directory)
        try:
            reader.ensure(200)
            assert media.reserved_bytes(directory) == 500
            with pytest.raises(ApiError):
                reader.ensure(201)
        finally:
            reader.release()
    finally:
        writer.release()
    assert media.reserved_bytes(directory) == 0


def test_library_copy_is_claimed_before_it_is_written(env, admin, monkeypatch):
    """B1: the media-library copy must hold a claim for its own bytes."""

    payload = silent_mp3_bytes(1.0)
    _control_free(monkeypatch, 10_000_000)
    claims: list[int] = []
    original = uploads._stage_track_file

    def probed(*args, **kwargs):
        claims.append(media.reserved_bytes(_music_dir(env)))
        return original(*args, **kwargs)

    monkeypatch.setattr(uploads, "_stage_track_file", probed)
    response = upload_bytes(env.client, "claimed.mp3", payload, expect=201)
    assert claims == [len(payload)], claims
    assert response.json()["track"]["size"] == len(payload)
    # The copy is real space now: the claim is gone, nothing keeps counting it.
    assert media.reserved_bytes(_music_dir(env)) == 0


def test_unique_upload_is_rejected_when_only_the_temp_chunk_fits(
    env, admin, monkeypatch
):
    """B1: a chunk-by-chunk ingest must not smuggle in an unclaimed copy."""

    payload = silent_mp3_bytes(1.0)
    assert len(payload) > 1024
    # Small chunks so the ingest claim passes while the whole file does not.
    monkeypatch.setattr(media, "CHUNK_SIZE", 1024)
    _control_free(monkeypatch, 3000)
    blocker = media.reserve_space(_music_dir(env))
    blocker.ensure(1000)
    try:
        assert media.available_bytes(_music_dir(env)) == 2000
        assert media.available_bytes(_music_dir(env)) > 1024
        assert media.available_bytes(_music_dir(env)) < len(payload)

        response = upload_bytes(env.client, "half-space.mp3", payload, expect=None)
        assert response.status_code == 507, response.text
        assert response.json()["detail"]["code"] == "not_enough_space"
        # Only the foreign blocker remains: the failed upload holds nothing.
        assert media.reserved_bytes(_music_dir(env)) == 1000
    finally:
        blocker.release()

    assert _library_files(env) == []
    assert _pending_files(env) == []
    conn = _conn(env)
    try:
        assert _count(conn, "SELECT COUNT(*) AS c FROM tracks") == 0
    finally:
        conn.close()


def test_min_free_floor_cannot_be_pierced_by_the_library_copy(
    env, admin, monkeypatch
):
    """B1: the copy may not eat the operational reserve (min_free_bytes)."""

    payload = silent_mp3_bytes(1.0)
    floor = 500_000
    env.app.state.settings = dataclasses.replace(
        env.app.state.settings, min_free_bytes=floor
    )
    # The temp chunk fits above the floor, but the whole file does not.
    _control_free(monkeypatch, len(payload) + floor - 50_000)
    response = upload_bytes(env.client, "floor.mp3", payload, expect=None)
    assert response.status_code == 507, response.text
    assert response.json()["detail"]["code"] == "not_enough_space"
    assert _library_files(env) == []
    conn = _conn(env)
    try:
        assert _count(conn, "SELECT COUNT(*) AS c FROM tracks") == 0
    finally:
        conn.close()


def test_check_space_zero_really_validates_the_floor(env, monkeypatch):
    """B1: `ensure(0)`/`check_space(..., 0, floor)` is a real floor check."""

    directory = _music_dir(env)
    state = {"free": 499}
    monkeypatch.setattr(media, "disk_free_bytes", lambda path: state["free"])
    with pytest.raises(ApiError) as caught:
        media.check_space(directory, 0, floor_bytes=500)
    assert caught.value.status_code == 507
    with pytest.raises(ApiError):
        media.check_space(directory, 1_000, floor_bytes=500)

    state["free"] = 500
    media.check_space(directory, 0, floor_bytes=500)

    conn = _conn(env)
    settings = dataclasses.replace(env.settings, min_free_bytes=500)
    try:
        state["free"] = 499
        with pytest.raises(ApiError) as caught:
            media._check_upload_limits(conn, settings, 1, already_written=True)
        assert caught.value.code == "not_enough_space"
        state["free"] = 500
        media._check_upload_limits(conn, settings, 1, already_written=True)
    finally:
        conn.close()


def test_upload_with_enough_space_still_succeeds_and_releases_the_claim(
    env, admin, monkeypatch
):
    payload = silent_mp3_bytes(1.0)
    floor = 200_000
    env.app.state.settings = dataclasses.replace(
        env.app.state.settings, min_free_bytes=floor
    )
    _control_free(monkeypatch, len(payload) + floor + 1_000_000)
    response = upload_bytes(env.client, "fits.mp3", payload, expect=201)
    assert response.json()["track"]["size"] == len(payload)
    assert media.reserved_bytes(_music_dir(env)) == 0
    assert len(_library_files(env)) == 1


def test_upload_stops_at_controlled_free_space_and_leaves_no_temp(
    env, admin, monkeypatch
):
    _control_free(monkeypatch, 0)
    response = upload_bytes(
        env.client, "no-space.mp3", silent_mp3_bytes(), expect=None
    )
    assert response.status_code == 507, response.text
    assert response.json()["detail"]["code"] == "not_enough_space"
    assert "свободного места" in response.json()["detail"]["message"]
    assert _pending_files(env) == []
    conn = _conn(env)
    try:
        assert _count(conn, "SELECT COUNT(*) AS c FROM tracks") == 0
    finally:
        conn.close()


def test_upload_sees_space_claimed_by_a_concurrent_operation(env, admin, monkeypatch):
    payload = silent_mp3_bytes(1.0)
    _control_free(monkeypatch, len(payload) + 1000)
    blocker = media.reserve_space(_music_dir(env))
    blocker.ensure(len(payload))
    try:
        blocked = upload_bytes(env.client, "blocked.mp3", payload, expect=None)
        assert blocked.status_code == 507, blocked.text
        assert blocked.json()["detail"]["code"] == "not_enough_space"
    finally:
        blocker.release()

    accepted = upload_bytes(env.client, "after-release.mp3", payload, expect=201)
    assert accepted.json()["track"]["size"] == len(payload)


def test_parallel_exports_cannot_claim_the_same_space(env, admin, monkeypatch):
    track = _upload_track(env, "ledger-export", "Ledger export", seconds=1.0)
    settings = dataclasses.replace(env.settings, export_reserve_bytes=0)
    conn = _conn(env)
    try:
        row = conn.execute("SELECT * FROM tracks WHERE id = ?", (track["id"],)).fetchone()
        source = media.resolve_track_path(settings, row)
        size = source.stat().st_size
        needed = int(size * 1.05) + size
        _control_free(monkeypatch, needed + 10)

        body = {"scope": "tracks", "ids": [track["id"]], "format": "zip", "metadata": "original"}
        status, payload = exports.create_export(conn, settings, body, env.clock.now())
        assert status == 202
        first_job = payload["job"]["id"]
        assert media.reserved_bytes(_export_dir(env)) == needed

        with pytest.raises(ApiError) as caught:
            exports.create_export(conn, settings, body, env.clock.now())
        assert caught.value.status_code == 507
        assert caught.value.code == "export_not_enough_space"
        # The failed attempt must not leave a claim of its own behind.
        assert media.reserved_bytes(_export_dir(env)) == needed
        assert _count(conn, "SELECT COUNT(*) AS c FROM export_jobs") == 1

        exports.cancel_job(conn, settings, first_job, env.clock.now())
        assert media.reserved_bytes(_export_dir(env)) == 0

        status, payload = exports.create_export(conn, settings, body, env.clock.now())
        assert status == 202
        second_job = payload["job"]["id"]
        exports.process_job(settings, second_job, env.clock.now())
        ready = conn.execute(
            "SELECT state FROM export_jobs WHERE id = ?", (second_job,)
        ).fetchone()
        assert ready["state"] == "ready"
        # The finished job hands its whole claim back.
        assert media.reserved_bytes(_export_dir(env)) == 0
    finally:
        conn.close()


def test_failed_export_releases_its_claim(env, admin, monkeypatch):
    track = _upload_track(env, "ledger-fail", "Ledger fail", seconds=1.0)
    settings = dataclasses.replace(env.settings, export_reserve_bytes=0)
    conn = _conn(env)
    try:
        row = conn.execute("SELECT * FROM tracks WHERE id = ?", (track["id"],)).fetchone()
        source = media.resolve_track_path(settings, row)
        size = source.stat().st_size
        needed = int(size * 1.05) + size
        _control_free(monkeypatch, needed + 10)
        status, payload = exports.create_export(
            conn,
            settings,
            {"scope": "tracks", "ids": [track["id"]], "format": "zip", "metadata": "original"},
            env.clock.now(),
        )
        assert status == 202
        job_id = payload["job"]["id"]
        uploads_dir = Path(settings.export_dir)

        # Real exhaustion during the archive build: the job fails with a clear
        # message and still gives the claim back.
        def full(*args, **kwargs):
            raise OSError(28, "No space left on device")

        original_write = exports.zipfile.ZipFile.write
        monkeypatch.setattr(exports.zipfile.ZipFile, "write", full)
        try:
            exports.process_job(settings, job_id, env.clock.now())
        finally:
            monkeypatch.setattr(exports.zipfile.ZipFile, "write", original_write)

        job = conn.execute(
            "SELECT state, error FROM export_jobs WHERE id = ?", (job_id,)
        ).fetchone()
        assert job["state"] == "error"
        assert "свободного места" in job["error"]
        assert media.reserved_bytes(uploads_dir) == 0
    finally:
        conn.close()


def test_real_enospc_in_tag_download_is_a_clear_507(env, admin, monkeypatch):
    track = _upload_track(env, "ledger-tags", "Ledger tags", seconds=1.0)
    conn = _conn(env)
    try:
        original = exports._rewrite_tags

        def full(*args, **kwargs):
            raise OSError(28, "No space left on device")

        monkeypatch.setattr(exports, "_rewrite_tags", full)
        try:
            with pytest.raises(ApiError) as caught:
                exports.single_download(conn, env.settings, track["id"], "tags", env.clock.now())
        finally:
            monkeypatch.setattr(exports, "_rewrite_tags", original)
        assert caught.value.status_code == 507
        assert caught.value.code == "not_enough_space"
        assert media.reserved_bytes(_export_dir(env)) == 0
        tmp_dir = Path(env.settings.export_dir) / "tmp"
        leftovers = [entry for entry in tmp_dir.iterdir() if entry.is_file()] if tmp_dir.is_dir() else []
        assert leftovers == []
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# MEDIA-02: hold lifetime follows the consumer, not the clock
# ---------------------------------------------------------------------------


def test_stalled_consumer_lease_is_never_swept(env):
    path = _screen_file(env, "stalled.mp3")
    now = env.clock.now()
    conn = _conn(env)
    try:
        lease = media.hold_version(conn, env.settings, path, "preview", now, ttl_seconds=1)
        assert media.path_is_held(conn, path)
        # A stalled client sends no chunk for an hour: the stored deadline is
        # long past, but the consumer still holds this concrete version.
        assert media.cleanup_file_holds(conn, now + timedelta(hours=1)) == 0
        assert len(_holds(conn)) == 1
        lease.release()
        assert _holds(conn) == []
        assert not media.path_is_held(conn, path)
        assert media.cleanup_file_holds(conn, now + timedelta(hours=1)) == 0
    finally:
        conn.close()


def test_orphaned_hold_is_reaped_after_its_window(env):
    path = _screen_file(env, "orphan.mp3")
    now = env.clock.now()
    conn = _conn(env)
    try:
        # A raw row without a living lease is what a crash or a previous
        # process leaves behind: the TTL is exactly for this case.
        media.hold_file(conn, path, "preview", now, ttl_seconds=1)
        assert media.cleanup_file_holds(conn, now) == 0
        assert media.cleanup_file_holds(conn, now + timedelta(seconds=2)) == 1
        assert not media.path_is_held(conn, path)
        assert _holds(conn) == []
    finally:
        conn.close()


def test_streaming_response_renews_the_hold_deadline(env, monkeypatch):
    path = _screen_file(env, "stream.mp3", size=64 * 1024)
    now = env.clock.now()
    conn = _conn(env)
    try:
        lease = media.hold_version(conn, env.settings, path, "preview", now, ttl_seconds=60)
        initial = parse_iso(_hold_row(conn, lease.hold_id)["expires_at"])
        assert initial is not None
        monkeypatch.setattr(media, "FILE_HOLD_RENEW_INTERVAL_SECONDS", 0.0)

        bodies: list[int] = []
        deadlines: list = []

        async def send(message):
            if message["type"] == "http.response.body" and message.get("body"):
                bodies.append(len(message["body"]))
                probe = db.open_db(env.settings)
                try:
                    row = _hold_row(probe, lease.hold_id)
                finally:
                    probe.close()
                deadlines.append(parse_iso(row["expires_at"]) if row is not None else None)

        async def receive():
            return {"type": "http.request", "body": b"", "more_body": False}

        scope = {
            "type": "http",
            "asgi": {"version": "3.0", "spec_version": "2.4"},
            "http_version": "1.1",
            "method": "GET",
            "scheme": "http",
            "path": "/api/admin/tracks/x/stream",
            "raw_path": b"/api/admin/tracks/x/stream",
            "query_string": b"",
            "root_path": "",
            "headers": [(b"host", b"testserver")],
            "client": ("testclient", 50000),
            "server": ("testserver", 80),
            "state": {},
        }
        response = LeasedFileResponse(path, media_type="audio/mpeg", lease=lease)
        asyncio.run(asyncio.wait_for(response(scope, receive, send), timeout=20))

        assert bodies, "the response streamed no body"
        assert deadlines and deadlines[0] is not None
        assert deadlines[0] > initial, (deadlines[0], initial)
        # A finished transfer releases immediately; nothing keeps the row.
        assert _holds(conn) == []
        assert lease.renew(force=True) is False
    finally:
        conn.close()


def test_parallel_leases_on_one_version_are_independent(env):
    path = _screen_file(env, "parallel-holds.mp3")
    now = env.clock.now()
    conn = _conn(env)
    try:
        first = media.hold_version(conn, env.settings, path, "download", now, ttl_seconds=1)
        second = media.hold_version(conn, env.settings, path, "download", now, ttl_seconds=1)
        first.release()
        # One transfer ending says nothing about the other one.
        assert media.path_is_held(conn, path)
        assert media.cleanup_file_holds(conn, now + timedelta(days=1)) == 0
        second.release()
        assert not media.path_is_held(conn, path)
        assert _holds(conn) == []
    finally:
        conn.close()


def test_restart_cleanup_drops_holds_and_space_claims(env):
    path = _screen_file(env, "restart.mp3")
    now = env.clock.now()
    conn = _conn(env)
    try:
        lease = media.hold_version(conn, env.settings, path, "preview", now, ttl_seconds=3600)
        claim = media.reserve_space(_export_dir(env))
        claim.ensure(1024)
        assert media.path_is_held(conn, path)
        assert media.reserved_bytes(_export_dir(env)) == 1024

        exports.startup_cleanup(conn, env.settings, now)

        assert _holds(conn) == []
        assert not media.path_is_held(conn, path)
        assert media.reserved_bytes(_export_dir(env)) == 0
        # Releasing after the restart sweep must stay harmless.
        lease.release()
        claim.release()
    finally:
        conn.close()


def test_expired_hold_still_protects_an_active_consumer_file(env, admin):
    track = _upload_track(env, "hold-ttl", "Hold TTL", seconds=1.0)
    conn = _conn(env)
    try:
        row = conn.execute("SELECT * FROM tracks WHERE id = ?", (track["id"],)).fetchone()
        old_path = media.resolve_track_path(env.settings, row)
    finally:
        conn.close()
    _replace_track(env, track["id"], "hold-ttl-new", "Hold TTL", seconds=2.0)
    assert old_path.exists()

    now = env.clock.now()
    conn = _conn(env)
    try:
        lease = media.hold_version(conn, env.settings, old_path, "download", now, ttl_seconds=1)
        far = now + timedelta(days=2)
        assert media.cleanup_file_holds(conn, far) == 0
        assert media.cleanup_retained_files(conn, env.settings) == 0
        assert old_path.exists()

        lease.release()
        assert _holds(conn) == []
        assert media.cleanup_retained_files(conn, env.settings) == 1
        assert not old_path.exists()
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# Helpers: real admin entrypoints
# ---------------------------------------------------------------------------


def _upload_track(env, name: str, title: str, seconds: float = 1.0) -> dict:
    path = write_mp3(
        env.settings.music_dir.parent / f"{name}.mp3",
        seconds=seconds,
        title=title,
        artist="Artist",
    )
    response = env.client.post(
        "/api/admin/tracks/upload",
        files={"file": (path.name, path.read_bytes(), "audio/mpeg")},
    )
    assert response.status_code == 201, response.text
    return response.json()["track"]


def _replace_track(
    env, track_id: str, name: str, title: str, seconds: float = 1.0
) -> None:
    path = write_mp3(
        env.settings.music_dir.parent / f"{name}.mp3",
        seconds=seconds,
        title=title,
        artist="Artist",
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
