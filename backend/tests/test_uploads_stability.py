"""VD-RADIO-STABILITY-05: upload staging, duplicate and cleanup integrity.

These tests cover the upload lane only: duplicates must be rejected before an
expensive library copy, one unique file must appear exactly once, identical
uploads must keep the pending/copy contract, failures and cancellation must not
leave orphan files or file-less library rows, and the Russian messages must be
readable.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import threading
import uuid
from datetime import timedelta
from pathlib import Path

import pytest

from app import db, uploads
from app.config import SYSTEM_PLAYLIST_ID
from tests.helpers import write_mp3


def _music_files(settings) -> list[Path]:
    return sorted(
        path for path in settings.music_dir.iterdir() if path.is_file()
    )


def _pending_files(settings) -> list[Path]:
    if not settings.pending_dir.is_dir():
        return []
    return sorted(
        path for path in settings.pending_dir.iterdir() if path.is_file()
    )


def _row(env, query: str, params: tuple = ()):
    conn = db.open_db(env.settings)
    try:
        return conn.execute(query, params).fetchone()
    finally:
        conn.close()


def _post_upload(env, filename: str, data: bytes, batch_id: str | None = None):
    form = {"batch_id": batch_id} if batch_id else None
    return env.client.post(
        "/api/admin/tracks/upload",
        files={"file": (filename, data, "audio/mpeg")},
        data=form,
    )


def _added(env, path: Path) -> dict:
    response = _post_upload(env, path.name, path.read_bytes())
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["status"] == "added"
    return body["track"]


def _pending(env, path: Path, batch_id: str | None = None) -> dict:
    response = _post_upload(env, path.name, path.read_bytes(), batch_id)
    assert response.status_code == 202, response.text
    body = response.json()
    assert body["status"] == "pending"
    return body["pending"]


def _decide(env, pending_id: str, action: str):
    return env.client.post(
        f"/api/admin/uploads/{pending_id}/decide", json={"action": action}
    )


def test_duplicate_is_detected_before_library_copy(env, admin, monkeypatch):
    source = write_mp3(
        env.settings.music_dir.parent / "copy-origin.mp3",
        title="Оригинал",
        artist="Автор",
    )
    original = _added(env, source)
    assert len(_music_files(env.settings)) == 1

    copies: list[int] = []
    real_copy = uploads.shutil.copyfileobj

    def counting_copy(*args, **kwargs):
        copies.append(1)
        return real_copy(*args, **kwargs)

    monkeypatch.setattr(uploads.shutil, "copyfileobj", counting_copy)

    pending = _pending(env, source)
    assert pending["reason"] == "content"
    assert pending["match_track_id"] == original["id"]
    # The duplicate never reaches the expensive staged library copy.
    assert copies == []
    assert len(_music_files(env.settings)) == 1
    assert _row(env, "SELECT COUNT(*) AS c FROM tracks")["c"] == 1


def test_tag_duplicate_is_detected_before_library_copy(env, admin, monkeypatch):
    original = _added(
        env,
        write_mp3(
            env.settings.music_dir.parent / "tag-origin.mp3",
            title="Ночь",
            artist="Луна",
            album="Сиреневый",
        ),
    )
    copies: list[int] = []
    real_copy = uploads.shutil.copyfileobj

    def counting_copy(*args, **kwargs):
        copies.append(1)
        return real_copy(*args, **kwargs)

    monkeypatch.setattr(uploads.shutil, "copyfileobj", counting_copy)

    similar = write_mp3(
        env.settings.music_dir.parent / "tag-similar.mp3",
        title="Ночь",
        artist="Луна",
        album="Сиреневый",
        seconds=2.0,
    )
    pending = _pending(env, similar)
    assert pending["reason"] == "tags"
    assert pending["match_track_id"] == original["id"]
    assert copies == []
    assert len(_music_files(env.settings)) == 1


def test_unique_upload_appears_once(env, admin):
    source = write_mp3(
        env.settings.music_dir.parent / "unique-once.mp3",
        title="Единственный",
        artist="Автор",
    )
    track = _added(env, source)

    assert _row(env, "SELECT COUNT(*) AS c FROM tracks")["c"] == 1
    assert _row(
        env, "SELECT COUNT(*) AS c FROM tracks WHERE id = ?", (track["id"],)
    )["c"] == 1
    assert len(_music_files(env.settings)) == 1

    listing = env.client.get("/api/admin/tracks").json()
    assert listing["total"] == 1
    assert [item["id"] for item in listing["items"]] == [track["id"]]
    playlist = env.client.get(
        f"/api/admin/playlists/{SYSTEM_PLAYLIST_ID}"
    ).json()["playlist"]
    assert playlist["track_count"] == 1


def test_concurrent_identical_uploads_one_source_one_pending(env, admin):
    data = write_mp3(
        env.settings.music_dir.parent / "concurrent-source.mp3",
        title="Параллель",
        artist="Автор",
    ).read_bytes()
    digest = hashlib.sha256(data).hexdigest()
    outcomes: list[str] = []
    errors: list[BaseException] = []

    def upload_once() -> None:
        conn = db.open_db(env.settings)
        try:
            result = uploads.receive_upload(
                conn,
                env.settings,
                io.BytesIO(data),
                "concurrent-source.mp3",
                env.clock.now(),
            )
            outcomes.append(result["status"])
        except BaseException as exc:  # noqa: BLE001 - captured for the assertion
            errors.append(exc)
        finally:
            conn.close()

    threads = [threading.Thread(target=upload_once) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=20)

    assert not errors
    assert sorted(outcomes) == ["added", "pending"]
    assert _row(
        env, "SELECT COUNT(*) AS c FROM tracks WHERE sha256 = ?", (digest,)
    )["c"] == 1
    assert _row(
        env,
        "SELECT COUNT(*) AS c FROM pending_uploads WHERE state = 'pending'",
    )["c"] == 1
    assert len(_music_files(env.settings)) == 1

    source_id = _row(
        env, "SELECT id FROM tracks WHERE sha256 = ?", (digest,)
    )["id"]
    pending_row = _row(
        env, "SELECT * FROM pending_uploads WHERE state = 'pending'"
    )
    saved = _decide(env, pending_row["id"], "save")
    assert saved.status_code == 200, saved.text
    copy = saved.json()["track"]
    assert copy["id"] != source_id
    assert len(_music_files(env.settings)) == 2


def test_same_batch_pending_is_reused_but_other_batches_stay_independent(
    env, admin
):
    source = _added(
        env,
        write_mp3(
            env.settings.music_dir.parent / "reuse-origin.mp3",
            title="База",
            artist="Автор",
        ),
    )
    duplicate = write_mp3(
        env.settings.music_dir.parent / "reuse-dup.mp3",
        title="База",
        artist="Автор",
    )

    first = _pending(env, duplicate, "reuse-batch")
    files_after_first = _pending_files(env.settings)
    again = _pending(env, duplicate, "reuse-batch")
    assert again["id"] == first["id"]
    assert _pending_files(env.settings) == files_after_first
    assert _row(
        env,
        "SELECT COUNT(*) AS c FROM pending_uploads WHERE state = 'pending'",
    )["c"] == 1

    other = _pending(env, duplicate, "independent-batch")
    assert other["id"] != first["id"]
    assert _row(
        env,
        "SELECT COUNT(*) AS c FROM pending_uploads WHERE state = 'pending'",
    )["c"] == 2

    saved_first = _decide(env, first["id"], "save")
    saved_other = _decide(env, other["id"], "save")
    assert saved_first.status_code == 200, saved_first.text
    assert saved_other.status_code == 200, saved_other.text
    first_track = saved_first.json()["track"]
    other_track = saved_other.json()["track"]
    assert first_track["id"] != other_track["id"]
    assert first_track["duplicate_of"] == source["id"]
    assert other_track["duplicate_of"] == source["id"]
    assert _row(env, "SELECT path FROM tracks WHERE id = ?", (first_track["id"],))[
        "path"
    ] != _row(env, "SELECT path FROM tracks WHERE id = ?", (other_track["id"],))[
        "path"
    ]
    assert len(_music_files(env.settings)) == 3
    assert _pending_files(env.settings) == []


def test_pending_skip_leaves_no_library_row(env, admin):
    source = _added(
        env,
        write_mp3(
            env.settings.music_dir.parent / "skip-origin.mp3",
            title="Пропуск",
            artist="Автор",
        ),
    )
    pending = _pending(
        env,
        write_mp3(
            env.settings.music_dir.parent / "skip-dup.mp3",
            title="Пропуск",
            artist="Автор",
        ),
        "skip-batch",
    )
    assert _pending_files(env.settings)

    skipped = _decide(env, pending["id"], "skip")
    assert skipped.status_code == 200, skipped.text
    assert skipped.json()["status"] == "skipped"
    assert _row(env, "SELECT COUNT(*) AS c FROM tracks")["c"] == 1
    assert _row(env, "SELECT id FROM tracks WHERE id = ?", (source["id"],)) is not None
    assert _pending_files(env.settings) == []


def test_failed_staging_leaves_no_library_row_or_orphan(env, admin, monkeypatch):
    source = write_mp3(
        env.settings.music_dir.parent / "fail-origin.mp3",
        title="Сбой",
        artist="Автор",
        cover=True,
    )

    def failing_stage(*args, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(uploads, "_stage_track_file", failing_stage)
    response = _post_upload(env, source.name, source.read_bytes(), "failure-batch")
    assert response.status_code == 507, response.text
    assert response.json()["detail"]["code"] == "not_enough_space"

    assert _row(env, "SELECT COUNT(*) AS c FROM tracks")["c"] == 0
    assert _music_files(env.settings) == []
    assert _pending_files(env.settings) == []
    assert _row(
        env,
        "SELECT COUNT(*) AS c FROM pending_uploads WHERE state = 'pending'",
    )["c"] == 0
    batch = env.client.get("/api/admin/uploads/failure-batch").json()["batch"]
    assert batch["counts"]["errors"] == 1


def test_interrupted_staging_cleans_temp_and_stable_files(env, monkeypatch):
    source = write_mp3(
        env.settings.music_dir.parent / "interrupt-origin.mp3",
        title="Прерывание",
        artist="Автор",
        cover=True,
    )
    data = source.read_bytes()

    def interrupted_stage(*args, **kwargs):
        raise KeyboardInterrupt

    monkeypatch.setattr(uploads, "_stage_track_file", interrupted_stage)
    conn = db.open_db(env.settings)
    try:
        with pytest.raises(KeyboardInterrupt):
            uploads.receive_upload(
                conn,
                env.settings,
                io.BytesIO(data),
                source.name,
                env.clock.now(),
            )
    finally:
        conn.close()

    assert _row(env, "SELECT COUNT(*) AS c FROM tracks")["c"] == 0
    assert _music_files(env.settings) == []
    assert _pending_files(env.settings) == []
    assert _row(
        env,
        "SELECT COUNT(*) AS c FROM pending_uploads WHERE state = 'pending'",
    )["c"] == 0


def test_cancelling_pending_duplicate_removes_only_its_files(env, admin):
    _added(
        env,
        write_mp3(
            env.settings.music_dir.parent / "cancel-origin.mp3",
            title="Отмена",
            artist="Автор",
        ),
    )
    pending = _pending(
        env,
        write_mp3(
            env.settings.music_dir.parent / "cancel-dup.mp3",
            title="Отмена",
            artist="Автор",
        ),
        "cancel-batch",
    )
    assert _pending_files(env.settings)
    assert len(_music_files(env.settings)) == 1

    cancelled = env.client.post("/api/admin/uploads/batch/cancel-batch/cancel")
    assert cancelled.status_code == 200, cancelled.text
    assert cancelled.json()["batch"]["status"] == "cancelled"
    assert _pending_files(env.settings) == []
    assert len(_music_files(env.settings)) == 1
    assert _row(
        env,
        "SELECT COUNT(*) AS c FROM pending_uploads WHERE state = 'pending'",
    )["c"] == 0
    assert _decide(env, pending["id"], "save").status_code == 409


def test_upload_error_and_log_messages_are_readable_russian(env, admin):
    source = write_mp3(
        env.settings.music_dir.parent / "messages-origin.mp3",
        title="Сообщения",
        artist="Автор",
    )
    _added(env, source)

    unknown = _decide(env, "missing-upload", "save")
    assert unknown.status_code == 404
    assert unknown.json()["detail"]["message"] == "Загрузка не найдена."

    pending = _pending(
        env,
        write_mp3(
            env.settings.music_dir.parent / "messages-dup.mp3",
            title="Сообщения",
            artist="Автор",
        ),
    )
    invalid = _decide(env, pending["id"], "bogus")
    assert invalid.status_code == 422
    assert invalid.json()["detail"]["message"] == (
        "Решение должно быть save или skip."
    )

    row = _row(env, "SELECT * FROM pending_uploads WHERE id = ?", (pending["id"],))
    Path(row["temp_path"]).unlink()
    missing = _decide(env, pending["id"], "save")
    assert missing.status_code == 409
    assert missing.json()["detail"]["message"] == (
        "Файл ожидает решения, но был удалён. Загрузите его снова."
    )

    conn = db.open_db(env.settings)
    try:
        messages = [
            row["message"]
            for row in conn.execute(
                "SELECT message FROM events WHERE kind = 'media' ORDER BY rowid ASC"
            ).fetchall()
        ]
    finally:
        conn.close()
    assert "Трек загружен" in messages
    for message in messages:
        assert "?" not in message
        assert any("\u0400" <= char <= "\u04ff" for char in message)


# ---------------------------------------------------------------------------
# F1: the commit is the ownership boundary
# ---------------------------------------------------------------------------


class _InterruptingCommit:
    """Delegate to a real connection but raise right after one commit.

    The real commit has already been applied, which is exactly the post-commit
    window in which the old code used to delete an owned artifact.
    """

    def __init__(self, conn, fire_on: int) -> None:
        self._conn = conn
        self._fire_on = fire_on
        self._count = 0
        self.fired = False

    @property
    def in_transaction(self) -> bool:
        return self._conn.in_transaction

    def __getattr__(self, name):
        return getattr(self._conn, name)

    def commit(self) -> None:
        self._conn.commit()
        self._count += 1
        if not self.fired and self._count == self._fire_on:
            self.fired = True
            raise KeyboardInterrupt

    def rollback(self) -> None:
        self._conn.rollback()


def _interrupting_conn(env, fire_on: int):
    conn = db.open_db(env.settings)
    return conn, _InterruptingCommit(conn, fire_on)


def test_post_commit_interrupt_keeps_added_track_file(env):
    source = write_mp3(
        env.settings.music_dir.parent / "commit-added.mp3",
        title="Коммит",
        artist="Автор",
    )
    data = source.read_bytes()
    # Commit 1 persists the batch row before the ffmpeg decode; commit 2 is the
    # authoritative track insert that owns the promoted file.
    conn, guarded = _interrupting_conn(env, fire_on=3)
    try:
        with pytest.raises(KeyboardInterrupt):
            uploads.receive_upload(
                guarded,
                env.settings,
                io.BytesIO(data),
                source.name,
                env.clock.now(),
            )
        row = conn.execute("SELECT * FROM tracks").fetchone()
        assert row is not None
        track_file = env.settings.music_dir / row["path"]
        assert track_file.exists()
        assert track_file.read_bytes() == data
        added = conn.execute(
            "SELECT COUNT(*) AS c FROM pending_uploads WHERE state = 'added'"
        ).fetchone()
        assert added["c"] == 1
    finally:
        conn.close()
    assert guarded.fired is True


def test_post_commit_interrupt_keeps_pending_stable_file(env, admin):
    origin = write_mp3(
        env.settings.music_dir.parent / "commit-pending-origin.mp3",
        title="Ожидание",
        artist="Автор",
    )
    _added(env, origin)
    duplicate = origin.read_bytes()
    # Commit 1 persists the batch row before the ffmpeg decode; commit 2 is the
    # authoritative pending row that owns the stable file.
    conn, guarded = _interrupting_conn(env, fire_on=3)
    try:
        with pytest.raises(KeyboardInterrupt):
            uploads.receive_upload(
                guarded,
                env.settings,
                io.BytesIO(duplicate),
                origin.name,
                env.clock.now(),
            )
        row = conn.execute(
            "SELECT * FROM pending_uploads WHERE state = 'pending'"
        ).fetchone()
        assert row is not None
        stable = Path(row["temp_path"])
        assert stable.exists()
        assert stable.parent == env.settings.pending_dir
    finally:
        conn.close()
    assert guarded.fired is True

    # The pending decision is still usable: saving it reaches the stable file.
    conn = db.open_db(env.settings)
    try:
        saved = uploads.decide(
            conn, env.settings, row["id"], "save", env.clock.now()
        )
        saved_row = conn.execute(
            "SELECT path FROM tracks WHERE id = ?", (saved["track"]["id"],)
        ).fetchone()
        assert (env.settings.music_dir / saved_row["path"]).exists()
    finally:
        conn.close()


def test_post_commit_interrupt_keeps_saved_copy_file(env, admin):
    _added(
        env,
        write_mp3(
            env.settings.music_dir.parent / "commit-copy-origin.mp3",
            title="Копия коммита",
            artist="Автор",
        ),
    )
    pending = _pending(
        env,
        write_mp3(
            env.settings.music_dir.parent / "commit-copy-dup.mp3",
            title="Копия коммита",
            artist="Автор",
            seconds=2.0,
        ),
    )
    conn, guarded = _interrupting_conn(env, fire_on=2)
    try:
        with pytest.raises(KeyboardInterrupt):
            uploads.decide(
                guarded, env.settings, pending["id"], "save", env.clock.now()
            )
        row = conn.execute(
            "SELECT * FROM pending_uploads WHERE id = ?", (pending["id"],)
        ).fetchone()
        assert row["state"] == "saved"
        saved_id = json.loads(row["metadata"])["saved_track_id"]
        track = conn.execute(
            "SELECT * FROM tracks WHERE id = ?", (saved_id,)
        ).fetchone()
        assert track is not None
        assert (env.settings.music_dir / track["path"]).exists()
    finally:
        conn.close()
    assert guarded.fired is True

    conn = db.open_db(env.settings)
    try:
        again = uploads.decide(
            conn, env.settings, pending["id"], "save", env.clock.now()
        )
        assert again["status"] == "saved"
        assert again["track"]["id"] == saved_id
        again_row = conn.execute(
            "SELECT path FROM tracks WHERE id = ?", (saved_id,)
        ).fetchone()
        assert (env.settings.music_dir / again_row["path"]).exists()
    finally:
        conn.close()


def test_post_commit_interrupt_keeps_replaced_file(env, admin):
    target = _added(
        env,
        write_mp3(
            env.settings.music_dir.parent / "commit-replace-origin.mp3",
            title="Замена коммита",
            artist="Автор",
            seconds=1.0,
        ),
    )
    old_row = _row(env, "SELECT * FROM tracks WHERE id = ?", (target["id"],))
    pending = _pending(
        env,
        write_mp3(
            env.settings.music_dir.parent / "commit-replace-new.mp3",
            title="Замена коммита",
            artist="Автор",
            seconds=2.5,
        ),
    )
    conn, guarded = _interrupting_conn(env, fire_on=1)
    try:
        with pytest.raises(KeyboardInterrupt):
            uploads.decide(
                guarded, env.settings, pending["id"], "replace", env.clock.now()
            )
        row = conn.execute(
            "SELECT * FROM tracks WHERE id = ?", (target["id"],)
        ).fetchone()
        assert row["sha256"] != old_row["sha256"]
        assert row["path"] != old_row["path"]
        assert (env.settings.music_dir / row["path"]).exists()
        pending_row = conn.execute(
            "SELECT * FROM pending_uploads WHERE id = ?", (pending["id"],)
        ).fetchone()
        assert pending_row["state"] == "replaced"
    finally:
        conn.close()
    assert guarded.fired is True

    conn = db.open_db(env.settings)
    try:
        again = uploads.decide(
            conn, env.settings, pending["id"], "replace", env.clock.now()
        )
        assert again["status"] == "replaced"
        again_row = conn.execute(
            "SELECT path FROM tracks WHERE id = ?", (again["track_id"],)
        ).fetchone()
        assert (env.settings.music_dir / again_row["path"]).exists()
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# F2: staging never lands in the library before commit; reconciliation
# ---------------------------------------------------------------------------


def test_staging_never_lands_in_library_and_startup_reclaims(env):
    source = write_mp3(
        env.settings.music_dir.parent / "stage-source.mp3",
        title="Стадия",
        artist="Автор",
    )
    staged = uploads._stage_track_file(env.settings, source, ".mp3", None)
    assert Path(staged["target"]).exists()
    assert Path(staged["target"]).parent == (
        env.settings.music_dir / ".upload-staging"
    )
    assert not Path(staged["final_target"]).exists()
    assert _music_files(env.settings) == []

    # Simulate a hard kill after the atomic promotion, before the DB commit.
    uploads._promote_staged_file(env.settings, staged)
    assert Path(staged["final_target"]).exists()
    assert _music_files(env.settings) == [Path(staged["final_target"])]

    conn = db.open_db(env.settings)
    try:
        uploads.startup_cleanup(conn, env.settings)
    finally:
        conn.close()
    assert not Path(staged["final_target"]).exists()
    assert _music_files(env.settings) == []
    assert not list((env.settings.music_dir / ".upload-staging").iterdir())


def test_reconciliation_keeps_referenced_and_foreign_files(env, admin):
    track = _added(
        env,
        write_mp3(
            env.settings.music_dir.parent / "reconcile-origin.mp3",
            title="Ссылка",
            artist="Автор",
        ),
    )
    row = _row(env, "SELECT * FROM tracks WHERE id = ?", (track["id"],))
    referenced = env.settings.music_dir / row["path"]
    assert referenced.exists()

    orphan = env.settings.music_dir / f"{uuid.uuid4().hex}.mp3"
    orphan.write_bytes(b"orphan")
    replacement_orphan = (
        env.settings.music_dir / f"{uuid.uuid4().hex}.{uuid.uuid4().hex}.mp3"
    )
    replacement_orphan.write_bytes(b"orphan")
    foreign = env.settings.music_dir / "user-owned.mp3"
    foreign.write_bytes(b"user-owned")

    retained = env.settings.music_dir / f"{uuid.uuid4().hex}.mp3"
    retained.write_bytes(b"retained")

    cover_name = f"{uuid.uuid4().hex}.jpg"
    orphan_cover = env.settings.cover_dir / f"{uuid.uuid4().hex}.jpg"
    referenced_cover = env.settings.cover_dir / cover_name
    env.settings.cover_dir.mkdir(parents=True, exist_ok=True)
    referenced_cover.write_bytes(b"cover")
    orphan_cover.write_bytes(b"cover")

    conn = db.open_db(env.settings)
    try:
        conn.execute(
            "INSERT INTO retained_files(track_id, path, reason, created_at) "
            "VALUES(?, ?, 'replace', NULL)",
            (track["id"], retained.name),
        )
        conn.execute(
            "UPDATE tracks SET cover_path = ? WHERE id = ?",
            (cover_name, track["id"]),
        )
        conn.commit()
    finally:
        conn.close()

    conn = db.open_db(env.settings)
    try:
        uploads.startup_cleanup(conn, env.settings)
    finally:
        conn.close()

    assert referenced.exists()
    assert retained.exists()
    assert foreign.exists()
    assert referenced_cover.exists()
    assert not orphan.exists()
    assert not replacement_orphan.exists()
    assert not orphan_cover.exists()


def test_periodic_reconciliation_removes_only_stale_app_orphans(env, monkeypatch):
    # The scheduler calls cleanup_pending every tick; reconciliation itself is
    # throttled. Reset the throttle so this test exercises the real periodic
    # path deterministically.
    monkeypatch.setattr(uploads, "_last_reconcile_monotonic", None)
    env.settings.music_dir.mkdir(parents=True, exist_ok=True)
    fresh = env.settings.music_dir / f"{uuid.uuid4().hex}.mp3"
    fresh.write_bytes(b"fresh")
    stale = env.settings.music_dir / f"{uuid.uuid4().hex}.mp3"
    stale.write_bytes(b"stale")
    foreign = env.settings.music_dir / "keep-me.mp3"
    foreign.write_bytes(b"foreign")

    now = env.clock.now()
    fresh_ts = now.timestamp()
    stale_ts = (now - timedelta(hours=25)).timestamp()
    os.utime(fresh, (fresh_ts, fresh_ts))
    os.utime(stale, (stale_ts, stale_ts))
    os.utime(foreign, (stale_ts, stale_ts))

    conn = db.open_db(env.settings)
    try:
        uploads.cleanup_pending(conn, env.settings, now)
    finally:
        conn.close()

    assert fresh.exists()
    assert not stale.exists()
    assert foreign.exists()


# ---------------------------------------------------------------------------
# F3: a concurrent first upload of the same batch id must not raise
# ---------------------------------------------------------------------------


def test_ensure_batch_concurrent_same_id_is_race_safe(env, monkeypatch):
    barrier = threading.Barrier(2)
    real_batch_row = uploads._batch_row

    def gated_batch_row(conn, batch_id):
        row = real_batch_row(conn, batch_id)
        if batch_id == "race-batch" and row is None:
            try:
                barrier.wait(timeout=5)
            except threading.BrokenBarrierError:
                pass
        return row

    monkeypatch.setattr(uploads, "_batch_row", gated_batch_row)
    errors: list[BaseException] = []

    def worker() -> None:
        conn = db.open_db(env.settings)
        try:
            uploads._ensure_batch(conn, "race-batch", env.clock.now())
            conn.commit()
        except BaseException as exc:  # noqa: BLE001 - captured for the assertion
            errors.append(exc)
        finally:
            conn.close()

    threads = [threading.Thread(target=worker) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=20)

    assert not errors
    assert _row(
        env,
        "SELECT COUNT(*) AS c FROM upload_batches WHERE id = 'race-batch'",
    )["c"] == 1
