"""STABILITY-05 X01/D01/M05: HTTP wiring for archive leases and preview holds.

These tests exercise the real admin routes and response classes, not only the
helpers, so a missing ``lease=`` or a manual mark/background pair is caught.
"""

from __future__ import annotations

import asyncio
import threading
from pathlib import Path

import pytest

from app import db, exports, media
from tests.helpers import write_mp3


def _conn(env):
    return db.open_db(env.settings)


def _job(env, job_id: str):
    conn = _conn(env)
    try:
        return conn.execute(
            "SELECT * FROM export_jobs WHERE id = ?", (job_id,)
        ).fetchone()
    finally:
        conn.close()


def _hold_count(env) -> int:
    conn = _conn(env)
    try:
        return int(conn.execute("SELECT COUNT(*) AS count FROM file_holds").fetchone()["count"])
    finally:
        conn.close()


def _upload(env, name: str, seconds: float = 1.0, title: str = "Track") -> dict:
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


def _replace(env, track_id: str, name: str, seconds: float, title: str) -> None:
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


def _ready_export(env, track_ids: list[str]) -> str:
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
    row = _job(env, job_id)
    assert row is not None and row["state"] == "ready", dict(row) if row else None
    return job_id


def _assert_released(env, job_id: str, archive: Path) -> None:
    row = _job(env, job_id)
    assert row is not None
    assert int(row["active_downloads"] or 0) == 0
    assert str(row["state"]) == "ready"
    assert archive.exists()


def _cookie_header(env) -> tuple[bytes, bytes]:
    token = env.client.cookies.get("vd_session")
    assert token, "admin login did not leave a session cookie"
    return b"cookie", f"vd_session={token}".encode("ascii")


def _scope(env, path: str, headers=()) -> dict:
    return {
        "type": "http",
        "asgi": {"version": "3.0", "spec_version": "2.4"},
        "http_version": "1.1",
        "method": "GET",
        "scheme": "http",
        "path": path,
        "raw_path": path.encode("ascii"),
        "query_string": b"",
        "root_path": "",
        "headers": [(b"host", b"testserver"), _cookie_header(env), *headers],
        "client": ("testclient", 50000),
        "server": ("testserver", 80),
        "app": env.app,
        "state": {},
        "extensions": {},
    }


def _invoke(env, path: str, send, receive, headers=()):
    async def run():
        await env.app(_scope(env, path, headers), receive, send)

    asyncio.run(asyncio.wait_for(run(), timeout=10))


# ---------------------------------------------------------------------------
# Archive route: lease per transfer, released on every exit
# ---------------------------------------------------------------------------


def test_archive_http_200_releases_lease(env, admin):
    track = _upload(env, "lease-http-200", title="HTTP 200")
    job_id = _ready_export(env, [track["id"]])
    archive = Path(str(_job(env, job_id)["archive_path"]))

    response = env.client.get(f"/api/admin/exports/{job_id}/archive")
    assert response.status_code == 200, response.text
    assert response.headers["content-type"].startswith("application/zip")
    assert response.content
    _assert_released(env, job_id, archive)

    # Re-download uses a fresh independent lease and releases it too.
    again = env.client.get(f"/api/admin/exports/{job_id}/archive")
    assert again.status_code == 200, again.text
    _assert_released(env, job_id, archive)


def test_archive_http_bad_range_releases_lease(env, admin):
    track = _upload(env, "lease-http-range", title="HTTP Range")
    job_id = _ready_export(env, [track["id"]])
    archive = Path(str(_job(env, job_id)["archive_path"]))

    malformed = env.client.get(
        f"/api/admin/exports/{job_id}/archive", headers={"Range": "bytes=abc"}
    )
    assert malformed.status_code == 400, malformed.text
    _assert_released(env, job_id, archive)

    unsatisfiable = env.client.get(
        f"/api/admin/exports/{job_id}/archive",
        headers={"Range": "bytes=999999999-"},
    )
    assert unsatisfiable.status_code == 416, unsatisfiable.text
    _assert_released(env, job_id, archive)


def test_archive_http_disconnect_releases_lease(env, admin):
    track = _upload(env, "lease-http-drop", title="HTTP Drop")
    job_id = _ready_export(env, [track["id"]])
    archive = Path(str(_job(env, job_id)["archive_path"]))

    messages: list[dict] = []
    started = asyncio.Event()
    disconnected = asyncio.Event()

    async def send(message):
        messages.append(message)
        if message["type"] == "http.response.start":
            started.set()
        elif message["type"] == "http.response.body":
            # Hold the body until the peer disappears, then let cancellation
            # unwind the response’s finally block.
            await disconnected.wait()

    async def receive():
        await started.wait()
        disconnected.set()
        return {"type": "http.disconnect"}

    scope = _scope(env, f"/api/admin/exports/{job_id}/archive")
    scope["asgi"]["spec_version"] = "2.3"

    async def run():
        await env.app(scope, receive, send)

    asyncio.run(asyncio.wait_for(run(), timeout=10))
    start = next(
        message for message in messages if message["type"] == "http.response.start"
    )
    assert start["status"] == 200
    _assert_released(env, job_id, archive)


def test_archive_http_early_exception_releases_lease(env, admin, monkeypatch):
    track = _upload(env, "lease-http-early", title="HTTP Early")
    job_id = _ready_export(env, [track["id"]])
    archive = Path(str(_job(env, job_id)["archive_path"]))

    # Make the response fail after the route resolved the job and took its
    # lease: FileResponse rejects a non-regular path during the ASGI call.
    broken = archive.with_name("broken-archive")
    broken.mkdir(exist_ok=True)
    real_archive_file = exports.archive_file
    monkeypatch.setattr(
        exports,
        "archive_file",
        lambda conn, settings, requested: (broken, "broken.zip"),
    )
    try:
        with pytest.raises(RuntimeError):
            env.client.get(f"/api/admin/exports/{job_id}/archive")
    finally:
        monkeypatch.setattr(exports, "archive_file", real_archive_file)

    # The lease was acquired against the healthy archive row, then released by
    # the response wrapper even though no file body was served.
    row = _job(env, job_id)
    assert row is not None and int(row["active_downloads"] or 0) == 0
    assert str(row["state"]) == "ready"
    assert archive.exists()


def test_archive_http_two_parallel_downloads_are_independent(env, admin):
    first = _upload(env, "lease-http-par-a", title="Parallel A")
    second = _upload(env, "lease-http-par-b", title="Parallel B")
    job_a = _ready_export(env, [first["id"]])
    job_b = _ready_export(env, [second["id"]])
    archive_a = Path(str(_job(env, job_a)["archive_path"]))
    archive_b = Path(str(_job(env, job_b)["archive_path"]))

    started = [asyncio.Event(), asyncio.Event()]
    release = asyncio.Event()

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    def sender(index: int):
        async def send(message):
            if message["type"] == "http.response.start":
                started[index].set()
            elif message["type"] == "http.response.body":
                await release.wait()

        return send

    async def run(index: int, job_id: str):
        await env.app(
            _scope(env, f"/api/admin/exports/{job_id}/archive"),
            receive,
            sender(index),
        )

    async def main():
        tasks = [
            asyncio.create_task(run(0, job_a)),
            asyncio.create_task(run(1, job_b)),
        ]
        try:
            await asyncio.gather(*(event.wait() for event in started))
            assert int(_job(env, job_a)["active_downloads"] or 0) == 1
            assert int(_job(env, job_b)["active_downloads"] or 0) == 1
            assert str(_job(env, job_a)["state"]) == "downloading"
            assert str(_job(env, job_b)["state"]) == "downloading"
        finally:
            release.set()
        await asyncio.gather(*tasks)

    asyncio.run(asyncio.wait_for(main(), timeout=15))
    _assert_released(env, job_a, archive_a)
    _assert_released(env, job_b, archive_b)


# ---------------------------------------------------------------------------
# Preview route: concrete version held for the whole response
# ---------------------------------------------------------------------------


def _start_held_preview(env, track_id: str):
    started = threading.Event()
    release = threading.Event()
    errors: list[BaseException] = []

    def worker():
        async def send(message):
            if message["type"] == "http.response.start":
                started.set()
            elif message["type"] == "http.response.body":
                await asyncio.to_thread(release.wait)

        async def receive():
            return {"type": "http.request", "body": b"", "more_body": False}

        try:
            asyncio.run(
                env.app(
                    _scope(env, f"/api/admin/tracks/{track_id}/stream"),
                    receive,
                    send,
                )
            )
        except BaseException as exc:  # noqa: BLE001 - surfaced to the test
            errors.append(exc)
        finally:
            started.set()

    thread = threading.Thread(target=worker, daemon=True)
    thread.start()
    assert started.wait(10), "preview response never started"
    return thread, release, errors


def _finish_held_preview(thread, release, errors) -> None:
    release.set()
    thread.join(timeout=10)
    assert not thread.is_alive(), "preview response did not finish"
    assert errors == []


def test_preview_hold_survives_replacement_and_release_enables_cleanup(env, admin):
    track = _upload(env, "preview-http-hold", seconds=1.0, title="Preview Hold")
    conn = _conn(env)
    try:
        old_path = media.resolve_track_path(
            env.settings,
            conn.execute("SELECT * FROM tracks WHERE id = ?", (track["id"],)).fetchone(),
        )
    finally:
        conn.close()

    thread, release, errors = _start_held_preview(env, track["id"])
    try:
        assert _hold_count(env) == 1
        _replace(env, track["id"], "preview-http-new", 2.0, "Preview Hold")

        conn = _conn(env)
        try:
            # The preview lease names the old concrete version, not the track.
            assert media.cleanup_retained_files(conn, env.settings) == 0
        finally:
            conn.close()
        assert old_path.exists()
    finally:
        _finish_held_preview(thread, release, errors)

    assert _hold_count(env) == 0
    conn = _conn(env)
    try:
        assert media.cleanup_retained_files(conn, env.settings) == 1
    finally:
        conn.close()
    assert not old_path.exists()


def test_preview_hold_survives_delete_and_release_enables_purge(env, admin):
    track = _upload(env, "preview-http-del", seconds=1.0, title="Preview Delete")
    conn = _conn(env)
    try:
        path = media.resolve_track_path(
            env.settings,
            conn.execute("SELECT * FROM tracks WHERE id = ?", (track["id"],)).fetchone(),
        )
    finally:
        conn.close()

    thread, release, errors = _start_held_preview(env, track["id"])
    try:
        response = env.client.delete(f"/api/admin/tracks/{track['id']}")
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["deleted"] is False
        assert body["pending"] is True
        assert path.exists()
        assert _hold_count(env) == 1
    finally:
        _finish_held_preview(thread, release, errors)

    retry = env.client.delete(f"/api/admin/tracks/{track['id']}")
    assert retry.status_code == 200, retry.text
    assert retry.json()["deleted"] is True
    assert not path.exists()


def test_preview_range_retry_with_old_validator_is_rejected(env, admin):
    track = _upload(env, "preview-http-etag", seconds=1.0, title="Preview ETag")
    full = env.client.get(f"/api/admin/tracks/{track['id']}/stream")
    assert full.status_code == 200, full.text
    old_etag = full.headers.get("etag")
    assert old_etag
    assert full.headers.get("accept-ranges") == "bytes"

    _replace(env, track["id"], "preview-http-etag-new", 2.0, "Preview ETag")

    stale = env.client.get(
        f"/api/admin/tracks/{track['id']}/stream",
        headers={"Range": "bytes=0-99", "If-Range": old_etag},
    )
    assert stale.status_code == 409, stale.text
    assert stale.json()["detail"]["code"] == "preview_version_changed"
    assert _hold_count(env) == 0

    current = env.client.get(f"/api/admin/tracks/{track['id']}/stream")
    assert current.status_code == 200, current.text
    new_etag = current.headers.get("etag")
    assert new_etag and new_etag != old_etag

    partial = env.client.get(
        f"/api/admin/tracks/{track['id']}/stream",
        headers={"Range": "bytes=0-99", "If-Range": new_etag},
    )
    assert partial.status_code == 206, partial.text
    assert len(partial.content) == 100
    assert partial.headers["content-range"].startswith("bytes 0-99/")

    # A plain Range request (initial seek, no validator) still resolves the
    # current version and is served from the same pinned file.
    plain = env.client.get(
        f"/api/admin/tracks/{track['id']}/stream",
        headers={"Range": "bytes=0-99"},
    )
    assert plain.status_code == 206, plain.text
    assert plain.headers["content-range"] == partial.headers["content-range"]
    assert _hold_count(env) == 0
