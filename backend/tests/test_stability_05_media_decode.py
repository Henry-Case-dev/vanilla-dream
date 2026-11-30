"""VD-RADIO-STABILITY-05 M02: real audio decode validation on import/replace.

The fixture keeps valid MPEG frame headers while corrupting the frame payload,
which is exactly the case Mutagen's header reader accepts and ffmpeg rejects.
These tests exercise the public upload/decide entrypoints, not private helpers.
"""

from __future__ import annotations

import hashlib
import random
import sqlite3
import subprocess
from pathlib import Path

import mutagen
import pytest

from app import db, media, uploads
from tests.helpers import (
    MP3_FRAME_LENGTH,
    silent_mp3_bytes,
    upload_bytes,
    upload_and_get,
    upload_mp3,
    write_mp3,
)


def _corrupt_payload_mp3(seconds: float = 1.0, seed: int = 5) -> bytes:
    """Valid frame headers, undecodable payload (Mutagen still parses it)."""

    data = bytearray(silent_mp3_bytes(seconds))
    rng = random.Random(seed)
    for offset in range(0, len(data), MP3_FRAME_LENGTH):
        start = offset + 4  # keep the four header bytes intact
        for index in range(start, min(offset + MP3_FRAME_LENGTH, len(data))):
            data[index] = rng.randrange(256)
    return bytes(data)


def _music_files(env) -> list[str]:
    """Committed library files only (pending/staging are internal areas)."""

    result = []
    for path in env.settings.music_dir.rglob("*"):
        if not path.is_file():
            continue
        relative = path.relative_to(env.settings.music_dir)
        if any(part.startswith(".") for part in relative.parts):
            continue
        result.append(str(relative))
    return sorted(result)


def _pending_row(env, pending_id: str):
    conn = db.open_db(env.settings)
    try:
        return conn.execute(
            "SELECT * FROM pending_uploads WHERE id = ?", (pending_id,)
        ).fetchone()
    finally:
        conn.close()


def _track_row(env, track_id: str):
    conn = db.open_db(env.settings)
    try:
        return conn.execute("SELECT * FROM tracks WHERE id = ?", (track_id,)).fetchone()
    finally:
        conn.close()


def _upload(env, path: Path, batch_id: str | None = None, expect: int | None = 201):
    data = {"batch_id": batch_id} if batch_id else None
    return env.client.post(
        "/api/admin/tracks/upload",
        files={"file": (path.name, path.read_bytes(), "audio/mpeg")},
        data=data,
    )


def test_valid_mp3_passes_real_decode(env, admin):
    path = write_mp3(env.settings.music_dir.parent / "valid-decode.mp3", title="Валидный")
    assert media.validate_audio_decodes(path, ".mp3") is None
    track = upload_and_get(env.client, path)
    assert track["title"] == "Валидный"
    assert env.client.get("/api/admin/tracks").json()["total"] == 1


def test_headers_valid_payload_corrupt_is_rejected(env, admin):
    corrupt = env.settings.music_dir.parent / "header-ok-payload-bad.mp3"
    data = _corrupt_payload_mp3()
    corrupt.write_bytes(data)

    # Regression proof: the old header-only reader accepts these bytes.
    parsed = mutagen.File(str(corrupt))
    assert parsed is not None and parsed.info.length > 0

    response = upload_bytes(env.client, corrupt.name, data, expect=None)
    assert response.status_code == 422, response.text
    detail = response.json()["detail"]
    assert detail["code"] == "corrupt_audio"
    assert "повреждён" in detail["message"]
    assert "декодир" in detail["message"]

    # No committed row, no library/pending/chunk leftovers.
    assert _music_files(env) == []
    assert env.client.get("/api/admin/tracks").json()["total"] == 0
    assert list(env.settings.pending_dir.glob("*")) == []
    conn = db.open_db(env.settings)
    try:
        assert conn.execute("SELECT COUNT(*) AS c FROM tracks").fetchone()["c"] == 0
        row = conn.execute(
            "SELECT state, reason FROM pending_uploads ORDER BY rowid DESC LIMIT 1"
        ).fetchone()
        assert row["state"] == "error"
        assert row["reason"] == "corrupt_audio"
    finally:
        conn.close()


def test_upload_batch_continues_after_one_corrupt_file(env, admin):
    batch = "decode-batch"
    bad = env.settings.music_dir.parent / "batch-bad.mp3"
    bad.write_bytes(_corrupt_payload_mp3(seed=11))
    good = write_mp3(
        env.settings.music_dir.parent / "batch-good.mp3",
        title="Хороший",
        artist="Автор",
    )

    rejected = _upload(env, bad, batch, expect=None)
    assert rejected.status_code == 422
    accepted = _upload(env, good, batch)
    assert accepted.status_code == 201, accepted.text
    assert accepted.json()["status"] == "added"

    payload = env.client.get(f"/api/admin/uploads/{batch}").json()["batch"]
    assert payload["counts"]["errors"] == 1
    assert payload["counts"]["added"] == 1
    assert payload["total"] == 2
    states = {item["state"] for item in payload["items"]}
    assert states == {"error", "added"}
    assert env.client.get("/api/admin/tracks").json()["total"] == 1


def test_replace_rejects_corrupt_file_and_keeps_old_track(env, admin):
    original = write_mp3(
        env.settings.music_dir.parent / "replace-original.mp3",
        title="Общий",
        artist="Артист",
        seconds=1.0,
    )
    track = upload_and_get(env.client, original)
    old_row = _track_row(env, track["id"])
    old_path = env.settings.music_dir / old_row["path"]
    old_bytes = old_path.read_bytes()
    old_sha = hashlib.sha256(old_bytes).hexdigest()
    assert old_row["sha256"] == old_sha

    incoming = write_mp3(
        env.settings.music_dir.parent / "replace-incoming.mp3",
        title="Общий",
        artist="Артист",
        seconds=2.0,
    )
    pending_response = upload_mp3(env.client, incoming, expect=None)
    assert pending_response.status_code == 202, pending_response.text
    pending = pending_response.json()["pending"]
    assert pending["can_replace"] is True
    assert pending["match_track_id"] == track["id"]
    batch_id = pending_response.json()["batch_id"]

    # Corrupt the already-validated pending copy on disk.
    pending_row = _pending_row(env, pending["id"])
    pending_file = Path(pending_row["temp_path"])
    assert pending_file.exists()
    pending_file.write_bytes(_corrupt_payload_mp3(seconds=2.0, seed=23))

    decision = env.client.post(
        f"/api/admin/uploads/{pending['id']}/decide",
        json={"action": "replace", "track_id": track["id"]},
    )
    assert decision.status_code == 422, decision.text
    detail = decision.json()["detail"]
    assert detail["code"] == "corrupt_audio"
    assert "повреждён" in detail["message"]

    # The working track and its exact bytes were not displaced or deleted.
    after = _track_row(env, track["id"])
    assert after is not None
    assert after["sha256"] == old_sha
    assert after["path"] == old_row["path"]
    assert old_path.exists()
    assert hashlib.sha256(old_path.read_bytes()).hexdigest() == old_sha
    assert _music_files(env) == [old_row["path"]]
    assert _pending_row(env, pending["id"])["state"] == "pending"
    assert env.client.get(f"/api/admin/uploads/{batch_id}").status_code == 200


def test_replace_batch_continues_after_corrupt_item(env, admin):
    batch = "replace-decode-batch"
    first = upload_and_get(
        env.client,
        write_mp3(
            env.settings.music_dir.parent / "rb-first.mp3",
            title="Первый",
            artist="Артист",
        ),
    )
    second = upload_and_get(
        env.client,
        write_mp3(
            env.settings.music_dir.parent / "rb-second.mp3",
            title="Второй",
            artist="Артист",
        ),
    )
    first_row = _track_row(env, first["id"])
    first_path = env.settings.music_dir / first_row["path"]
    first_bytes = first_path.read_bytes()

    bad_response = _upload(
        env,
        write_mp3(
            env.settings.music_dir.parent / "rb-bad.mp3",
            title="Первый",
            artist="Артист",
            seconds=2.0,
        ),
        batch,
        expect=None,
    )
    assert bad_response.status_code == 202, bad_response.text
    bad_pending = bad_response.json()["pending"]

    good_response = _upload(
        env,
        write_mp3(
            env.settings.music_dir.parent / "rb-good.mp3",
            title="Второй",
            artist="Артист",
            seconds=3.0,
        ),
        batch,
        expect=None,
    )
    assert good_response.status_code == 202, good_response.text

    bad_row = _pending_row(env, bad_pending["id"])
    Path(bad_row["temp_path"]).write_bytes(_corrupt_payload_mp3(seconds=2.0, seed=31))

    result = env.client.post(
        f"/api/admin/uploads/batch/{batch}/decide", json={"action": "replace"}
    )
    assert result.status_code == 200, result.text
    body = result.json()
    assert body["replaced"] == 1
    assert body["failed"] == 1
    failed = [item for item in body["items"] if item["status"] == "failed"]
    assert len(failed) == 1
    assert "повреждён" in failed[0]["error"]

    # The failed item kept its old target intact; the healthy one switched.
    first_after = _track_row(env, first["id"])
    assert first_after["sha256"] == first_row["sha256"]
    assert first_path.read_bytes() == first_bytes
    second_after = _track_row(env, second["id"])
    assert second_after["sha256"] != second["sha256"]
    assert (env.settings.music_dir / second_after["path"]).exists()


def test_missing_ffmpeg_fails_closed_for_upload_and_replace(env, admin, monkeypatch):
    original = write_mp3(
        env.settings.music_dir.parent / "noff-original.mp3",
        title="Без ffmpeg",
        artist="Артист",
    )
    track = upload_and_get(env.client, original)
    old_row = _track_row(env, track["id"])
    old_path = env.settings.music_dir / old_row["path"]
    old_sha = old_row["sha256"]

    incoming = write_mp3(
        env.settings.music_dir.parent / "noff-incoming.mp3",
        title="Без ffmpeg",
        artist="Артист",
        seconds=2.0,
    )
    pending_response = upload_mp3(env.client, incoming, expect=None)
    assert pending_response.status_code == 202, pending_response.text
    pending = pending_response.json()["pending"]

    monkeypatch.setattr(media, "ffmpeg_binary", lambda: None)

    direct = env.settings.music_dir.parent / "noff-direct.mp3"
    direct.write_bytes(silent_mp3_bytes())
    with pytest.raises(media.ApiError) as ctx:
        media.validate_audio_decodes(direct, ".mp3")
    assert ctx.value.status_code == 503
    assert ctx.value.code == "audio_probe_unavailable"

    rejected = _upload(
        env,
        write_mp3(
            env.settings.music_dir.parent / "noff-upload.mp3", title="Новый"
        ),
        expect=None,
    )
    assert rejected.status_code == 503, rejected.text
    assert rejected.json()["detail"]["code"] == "audio_probe_unavailable"
    assert "ffmpeg" in rejected.json()["detail"]["message"]

    decision = env.client.post(
        f"/api/admin/uploads/{pending['id']}/decide",
        json={"action": "replace", "track_id": track["id"]},
    )
    assert decision.status_code == 503, decision.text
    assert decision.json()["detail"]["code"] == "audio_probe_unavailable"
    assert _track_row(env, track["id"])["sha256"] == old_sha
    assert old_path.exists()
    assert _pending_row(env, pending["id"])["state"] == "pending"
    assert env.client.get("/api/admin/tracks").json()["total"] == 1


def test_decode_command_uses_argv_without_shell(monkeypatch, tmp_path):
    hostile = tmp_path / "a b; rm -rf x $(id) `whoami`.mp3"
    hostile.write_bytes(silent_mp3_bytes())
    captured: dict = {}

    def fake_run(command, **kwargs):
        captured["command"] = command
        captured["kwargs"] = kwargs
        return subprocess.CompletedProcess(command, 0, "", "")

    monkeypatch.setattr(media.subprocess, "run", fake_run)
    media.validate_audio_decodes(hostile, ".mp3", ffmpeg="ffmpeg")

    command = captured["command"]
    assert isinstance(command, list)
    assert command[0] == "ffmpeg"
    assert command[command.index("-i") + 1] == str(hostile)
    assert command[-2:] == ["null", "-"]
    assert captured["kwargs"].get("shell") is not True
    assert captured["kwargs"].get("check") is False


def test_failed_decode_is_reported_and_cleanup_happens(env, admin):
    bad = env.settings.music_dir.parent / "cleanup-bad.mp3"
    bad.write_bytes(_corrupt_payload_mp3(seed=41))
    response = upload_bytes(env.client, bad.name, bad.read_bytes(), expect=None)
    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "corrupt_audio"

    # The temp input, staged copy and cover are all gone; only the error row
    # remains as the batch's record.
    assert list(env.settings.pending_dir.glob("*")) == []
    staging = env.settings.music_dir / ".upload-staging"
    assert not staging.exists() or list(staging.glob("*")) == []
    assert _music_files(env) == []


def test_decode_timeout_is_bounded_and_reported(monkeypatch, tmp_path):
    path = tmp_path / "timeout.mp3"
    path.write_bytes(silent_mp3_bytes())

    def fake_run(command, **kwargs):
        raise subprocess.TimeoutExpired(command, kwargs.get("timeout"))

    monkeypatch.setattr(media.subprocess, "run", fake_run)
    with pytest.raises(media.ApiError) as ctx:
        media.validate_audio_decodes(path, ".mp3", ffmpeg="ffmpeg")
    assert ctx.value.status_code == 422
    assert ctx.value.code == "audio_validation_timeout"
    assert "слишком много времени" in ctx.value.message


def test_decode_timeout_scales_with_size_not_a_duration_cap(tmp_path):
    small = tmp_path / "small.mp3"
    small.write_bytes(b"\x00" * 1024)
    larger = tmp_path / "larger.mp3"
    larger.write_bytes(b"\x00" * (10 * 1024 * 1024))

    small_timeout = media.decode_timeout_seconds(small)
    larger_timeout = media.decode_timeout_seconds(larger)
    assert small_timeout >= media.DECODE_TIMEOUT_BASE_SECONDS
    assert larger_timeout >= small_timeout
    assert larger_timeout <= media.DECODE_TIMEOUT_MAX_SECONDS


def test_long_valid_file_is_not_rejected(env, admin):
    path = write_mp3(
        env.settings.music_dir.parent / "ten-minutes.mp3",
        title="Длинный",
        seconds=600.0,
    )
    track = upload_and_get(env.client, path)
    assert track["duration"] > 500
    assert _music_files(env) == [f"{track['id']}.mp3"]


# ---------------------------------------------------------------------------
# decide(save): re-decode the exact staged bytes of a pending copy
# ---------------------------------------------------------------------------


def _pending_duplicate(
    env,
    name: str,
    *,
    title: str,
    artist: str = "Артист",
    seconds: float = 2.0,
    batch_id: str | None = None,
    cover: bool = False,
) -> tuple[dict, str]:
    path = write_mp3(
        env.settings.music_dir.parent / name,
        title=title,
        artist=artist,
        seconds=seconds,
        cover=cover,
    )
    response = _upload(env, path, batch_id, expect=None)
    assert response.status_code == 202, response.text
    body = response.json()
    return body["pending"], body["batch_id"]


def _save(env, pending_id: str):
    return env.client.post(
        f"/api/admin/uploads/{pending_id}/decide", json={"action": "save"}
    )


def _staging_files(env) -> list[Path]:
    staging = env.settings.music_dir / ".upload-staging"
    if not staging.exists():
        return []
    return [path for path in staging.rglob("*") if path.is_file()]


def test_decide_save_rejects_corrupt_staged_bytes_and_is_retryable(env, admin):
    base = upload_and_get(
        env.client,
        write_mp3(
            env.settings.music_dir.parent / "save-origin.mp3",
            title="Сохранение",
            artist="Артист",
        ),
    )
    pending, _ = _pending_duplicate(
        env, "save-dup-bad.mp3", title="Сохранение", cover=True
    )
    covers_before = sorted(
        path.relative_to(env.settings.cover_dir).as_posix()
        for path in env.settings.cover_dir.rglob("*")
        if path.is_file()
    )
    pending_row = _pending_row(env, pending["id"])
    pending_file = Path(pending_row["temp_path"])
    assert pending_file.exists()
    pending_file.write_bytes(_corrupt_payload_mp3(seconds=2.0, seed=53))

    first = _save(env, pending["id"])
    assert first.status_code == 422, first.text
    detail = first.json()["detail"]
    assert detail["code"] == "corrupt_audio"
    assert "повреждён" in detail["message"]

    # No new track/file, the pending item and its bytes stay retryable, and the
    # staged copy/cover created for the check were cleaned up.
    assert env.client.get("/api/admin/tracks").json()["total"] == 1
    base_row = _track_row(env, base["id"])
    assert _music_files(env) == [base_row["path"]]
    assert _pending_row(env, pending["id"])["state"] == "pending"
    assert pending_file.exists()
    assert _staging_files(env) == []
    assert sorted(
        path.relative_to(env.settings.cover_dir).as_posix()
        for path in env.settings.cover_dir.rglob("*")
        if path.is_file()
    ) == covers_before

    # A repeated decision returns the same honest error with no side effects.
    second = _save(env, pending["id"])
    assert second.status_code == 422, second.text
    assert second.json()["detail"] == detail
    assert env.client.get("/api/admin/tracks").json()["total"] == 1
    assert _music_files(env) == [base_row["path"]]
    assert _staging_files(env) == []


def test_decide_save_valid_pending_creates_one_copy_and_is_idempotent(env, admin, monkeypatch):
    base = upload_and_get(
        env.client,
        write_mp3(
            env.settings.music_dir.parent / "one-copy-origin.mp3",
            title="Одна копия",
            artist="Артист",
        ),
    )
    pending, _ = _pending_duplicate(env, "one-copy-dup.mp3", title="Одна копия")

    real = media.validate_audio_decodes
    decode_calls: list[Path] = []

    def counting(path, ext=None, **kwargs):
        decode_calls.append(Path(path))
        return real(path, ext, **kwargs)

    monkeypatch.setattr(media, "validate_audio_decodes", counting)

    first = _save(env, pending["id"])
    assert first.status_code == 200, first.text
    first_body = first.json()
    assert first_body["status"] == "saved"
    saved_id = first_body["track"]["id"]
    assert saved_id != base["id"]
    assert len(decode_calls) == 1
    assert env.client.get("/api/admin/tracks").json()["total"] == 2
    assert len(_music_files(env)) == 2
    saved_row = _track_row(env, saved_id)
    assert (env.settings.music_dir / saved_row["path"]).exists()
    assert _pending_row(env, pending["id"])["state"] == "saved"

    # A repeated decide is terminal: no second file, no second decode.
    second = _save(env, pending["id"])
    assert second.status_code == 200, second.text
    assert second.json()["status"] == "saved"
    assert second.json()["track"]["id"] == saved_id
    assert len(decode_calls) == 1
    assert env.client.get("/api/admin/tracks").json()["total"] == 2
    assert len(_music_files(env)) == 2


def test_batch_decide_save_continues_after_corrupt_item(env, admin):
    batch = "save-decode-batch"
    upload_and_get(
        env.client,
        write_mp3(
            env.settings.music_dir.parent / "batch-save-origin.mp3",
            title="Пакет сохранения",
            artist="Артист",
        ),
    )
    bad, _ = _pending_duplicate(
        env, "batch-save-bad.mp3", title="Пакет сохранения", seconds=2.0, batch_id=batch
    )
    good, _ = _pending_duplicate(
        env, "batch-save-good.mp3", title="Пакет сохранения", seconds=3.0, batch_id=batch
    )
    bad_row = _pending_row(env, bad["id"])
    bad_file = Path(bad_row["temp_path"])
    bad_file.write_bytes(_corrupt_payload_mp3(seconds=2.0, seed=67))

    response = env.client.post(
        f"/api/admin/uploads/batch/{batch}/decide", json={"action": "save"}
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["processed"] == 1
    assert body["failed"] == 1
    assert len(body["items"]) == 1
    assert body["items"][0]["id"] == bad["id"]
    assert body["items"][0]["code"] == "corrupt_audio"
    assert "повреждён" in body["items"][0]["error"]

    assert _pending_row(env, bad["id"])["state"] == "pending"
    assert bad_file.exists()
    assert _pending_row(env, good["id"])["state"] == "saved"
    assert env.client.get("/api/admin/tracks").json()["total"] == 2
    assert len(_music_files(env)) == 2


def test_decide_save_decodes_without_a_sqlite_write_lock(env, admin, monkeypatch):
    upload_and_get(
        env.client,
        write_mp3(
            env.settings.music_dir.parent / "lock-origin.mp3",
            title="Без блокировки",
            artist="Артист",
        ),
    )
    pending, _ = _pending_duplicate(env, "lock-dup.mp3", title="Без блокировки")

    real = media.validate_audio_decodes
    observed: dict[str, bool] = {}

    def lock_probe(path, ext=None, **kwargs):
        side = sqlite3.connect(str(env.settings.db_path), timeout=0.25)
        try:
            side.execute("BEGIN IMMEDIATE")
            side.rollback()
        finally:
            side.close()
        observed["write_lock_free"] = True
        return real(path, ext, **kwargs)

    monkeypatch.setattr(media, "validate_audio_decodes", lock_probe)
    response = _save(env, pending["id"])
    assert response.status_code == 200, response.text
    assert observed.get("write_lock_free") is True
    assert _pending_row(env, pending["id"])["state"] == "saved"


def test_decide_save_missing_ffmpeg_fails_closed_then_retries(env, admin, monkeypatch):
    upload_and_get(
        env.client,
        write_mp3(
            env.settings.music_dir.parent / "save-noff-origin.mp3",
            title="Без ffmpeg сохранение",
            artist="Артист",
        ),
    )
    pending, _ = _pending_duplicate(
        env, "save-noff-dup.mp3", title="Без ffmpeg сохранение"
    )
    pending_row = _pending_row(env, pending["id"])
    pending_file = Path(pending_row["temp_path"])
    original = media.ffmpeg_binary

    monkeypatch.setattr(media, "ffmpeg_binary", lambda: None)
    failed = _save(env, pending["id"])
    assert failed.status_code == 503, failed.text
    assert failed.json()["detail"]["code"] == "audio_probe_unavailable"
    assert env.client.get("/api/admin/tracks").json()["total"] == 1
    assert _pending_row(env, pending["id"])["state"] == "pending"
    assert pending_file.exists()
    assert _staging_files(env) == []

    # Restoring the decoder makes the same pending item succeed: the failure
    # left no permanent state behind.
    monkeypatch.setattr(media, "ffmpeg_binary", original)
    retried = _save(env, pending["id"])
    assert retried.status_code == 200, retried.text
    assert retried.json()["status"] == "saved"
    assert env.client.get("/api/admin/tracks").json()["total"] == 2


# ---------------------------------------------------------------------------
# decide(save): the staged hash must match the reviewed pending hash
# ---------------------------------------------------------------------------


def test_decide_save_rejects_changed_valid_pending_bytes(env, admin):
    base = upload_and_get(
        env.client,
        write_mp3(
            env.settings.music_dir.parent / "save-changed-origin.mp3",
            title="Сохранение изменено",
            artist="Артист",
        ),
    )
    pending, _ = _pending_duplicate(
        env, "save-changed-copy.mp3", title="Сохранение изменено"
    )
    pending_row = _pending_row(env, pending["id"])
    pending_file = Path(pending_row["temp_path"])
    tampered = write_mp3(
        env.settings.music_dir.parent / "save-changed-valid.mp3",
        title="Другие байты",
        seconds=2.5,
    ).read_bytes()
    assert hashlib.sha256(tampered).hexdigest() != pending_row["sha256"]
    pending_file.write_bytes(tampered)

    base_row = _track_row(env, base["id"])
    base_file = env.settings.music_dir / base_row["path"]
    base_bytes = base_file.read_bytes()
    covers_before = sorted(
        path.relative_to(env.settings.cover_dir).as_posix()
        for path in env.settings.cover_dir.rglob("*")
        if path.is_file()
    )

    first = _save(env, pending["id"])
    assert first.status_code == 409, first.text
    detail = first.json()["detail"]
    assert detail["code"] == "pending_changed"
    assert "изменился" in detail["message"]

    assert env.client.get("/api/admin/tracks").json()["total"] == 1
    assert _track_row(env, base["id"])["sha256"] == base_row["sha256"]
    assert base_file.read_bytes() == base_bytes
    assert _music_files(env) == [base_row["path"]]
    assert _pending_row(env, pending["id"])["state"] == "pending"
    assert pending_file.read_bytes() == tampered
    assert _staging_files(env) == []
    assert sorted(
        path.relative_to(env.settings.cover_dir).as_posix()
        for path in env.settings.cover_dir.rglob("*")
        if path.is_file()
    ) == covers_before

    repeat = _save(env, pending["id"])
    assert repeat.status_code == 409, repeat.text
    assert repeat.json()["detail"] == detail
    assert env.client.get("/api/admin/tracks").json()["total"] == 1
    assert _music_files(env) == [base_row["path"]]


def test_decide_save_records_hash_matching_promoted_file(env, admin, monkeypatch):
    upload_and_get(
        env.client,
        write_mp3(
            env.settings.music_dir.parent / "hash-copy-origin.mp3",
            title="Хеш копии",
            artist="Артист",
        ),
    )
    pending, _ = _pending_duplicate(env, "hash-copy-dup.mp3", title="Хеш копии")
    reviewed_sha = _pending_row(env, pending["id"])["sha256"]

    real_digest = uploads._pending_file_digest
    digest_calls: list[Path] = []

    def counting(path):
        digest_calls.append(Path(path))
        return real_digest(path)

    monkeypatch.setattr(uploads, "_pending_file_digest", counting)

    first = _save(env, pending["id"])
    assert first.status_code == 200, first.text
    saved_id = first.json()["track"]["id"]
    assert len(digest_calls) >= 1
    calls_after_first = len(digest_calls)

    saved_row = _track_row(env, saved_id)
    promoted = env.settings.music_dir / saved_row["path"]
    promoted_sha = hashlib.sha256(promoted.read_bytes()).hexdigest()
    assert saved_row["sha256"] == promoted_sha == reviewed_sha
    assert env.client.get("/api/admin/tracks").json()["total"] == 2
    assert len(_music_files(env)) == 2

    # Idempotent: terminal repeat neither copies nor re-hashes.
    again = _save(env, pending["id"])
    assert again.status_code == 200, again.text
    assert again.json()["track"]["id"] == saved_id
    assert len(digest_calls) == calls_after_first
    assert env.client.get("/api/admin/tracks").json()["total"] == 2
    assert len(_music_files(env)) == 2


def test_batch_decide_save_continues_after_changed_item(env, admin):
    batch = "save-changed-batch"
    upload_and_get(
        env.client,
        write_mp3(
            env.settings.music_dir.parent / "batch-changed-origin.mp3",
            title="Пакет изменений",
            artist="Артист",
        ),
    )
    bad, _ = _pending_duplicate(
        env,
        "batch-changed-bad.mp3",
        title="Пакет изменений",
        seconds=2.0,
        batch_id=batch,
    )
    good, _ = _pending_duplicate(
        env,
        "batch-changed-good.mp3",
        title="Пакет изменений",
        seconds=3.0,
        batch_id=batch,
    )
    bad_row = _pending_row(env, bad["id"])
    bad_file = Path(bad_row["temp_path"])
    changed_bytes = write_mp3(
        env.settings.music_dir.parent / "batch-changed-valid.mp3",
        title="Другой файл",
        seconds=4.0,
    ).read_bytes()
    bad_file.write_bytes(changed_bytes)

    response = env.client.post(
        f"/api/admin/uploads/batch/{batch}/decide", json={"action": "save"}
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["processed"] == 1
    assert body["failed"] == 1
    assert len(body["items"]) == 1
    assert body["items"][0]["id"] == bad["id"]
    assert body["items"][0]["code"] == "pending_changed"
    assert "изменился" in body["items"][0]["error"]

    assert _pending_row(env, bad["id"])["state"] == "pending"
    assert bad_file.read_bytes() == changed_bytes
    assert _pending_row(env, good["id"])["state"] == "saved"
    assert env.client.get("/api/admin/tracks").json()["total"] == 2
    assert len(_music_files(env)) == 2


def test_decide_save_staged_digest_runs_without_a_sqlite_write_lock(env, admin, monkeypatch):
    upload_and_get(
        env.client,
        write_mp3(
            env.settings.music_dir.parent / "digest-lock-origin.mp3",
            title="Хеш без блокировки",
            artist="Артист",
        ),
    )
    pending, _ = _pending_duplicate(
        env, "digest-lock-dup.mp3", title="Хеш без блокировки"
    )

    real_digest = uploads._pending_file_digest
    observed: dict[str, bool] = {}

    def lock_probe(path):
        side = sqlite3.connect(str(env.settings.db_path), timeout=0.25)
        try:
            side.execute("BEGIN IMMEDIATE")
            side.rollback()
        finally:
            side.close()
        observed["write_lock_free"] = True
        return real_digest(path)

    monkeypatch.setattr(uploads, "_pending_file_digest", lock_probe)
    response = _save(env, pending["id"])
    assert response.status_code == 200, response.text
    assert response.json()["status"] == "saved"
    assert observed.get("write_lock_free") is True


# ---------------------------------------------------------------------------
# replace: "identical" must verify the actual pending bytes
# ---------------------------------------------------------------------------


def _identical_pending(env, base_path: Path, copy_name: str):
    """Upload the exact same bytes twice so stored SHA == target SHA."""

    base = upload_and_get(env.client, base_path)
    duplicate = env.settings.music_dir.parent / copy_name
    duplicate.write_bytes(base_path.read_bytes())
    response = _upload(env, duplicate, expect=None)
    assert response.status_code == 202, response.text
    pending = response.json()["pending"]
    assert pending["identical"] is True
    return base, pending


def test_replace_identical_pending_with_corrupt_actual_bytes_is_rejected(env, admin):
    base_path = write_mp3(
        env.settings.music_dir.parent / "ident-corrupt-origin.mp3",
        title="Идентичный битый",
        artist="Артист",
        cover=True,
    )
    base, pending = _identical_pending(env, base_path, "ident-corrupt-copy.mp3")
    pending_row = _pending_row(env, pending["id"])
    pending_file = Path(pending_row["temp_path"])
    pending_file.write_bytes(_corrupt_payload_mp3(seconds=1.0, seed=71))

    base_row = _track_row(env, base["id"])
    base_file = env.settings.music_dir / base_row["path"]
    base_bytes = base_file.read_bytes()
    covers_before = sorted(
        path.relative_to(env.settings.cover_dir).as_posix()
        for path in env.settings.cover_dir.rglob("*")
        if path.is_file()
    )

    response = env.client.post(
        f"/api/admin/uploads/{pending['id']}/decide",
        json={"action": "replace", "track_id": base["id"]},
    )
    assert response.status_code == 422, response.text
    detail = response.json()["detail"]
    assert detail["code"] == "corrupt_audio"
    assert "повреждён" in detail["message"]
    assert "identical" not in response.text

    # Old track/file and the reviewed pending element are untouched.
    assert env.client.get("/api/admin/tracks").json()["total"] == 1
    after = _track_row(env, base["id"])
    assert after["sha256"] == base_row["sha256"]
    assert after["path"] == base_row["path"]
    assert base_file.read_bytes() == base_bytes
    assert _music_files(env) == [base_row["path"]]
    assert _pending_row(env, pending["id"])["state"] == "pending"
    assert pending_file.exists()
    assert _staging_files(env) == []
    assert sorted(
        path.relative_to(env.settings.cover_dir).as_posix()
        for path in env.settings.cover_dir.rglob("*")
        if path.is_file()
    ) == covers_before

    # Retryable: a healthy re-upload of the same pending row is not required to
    # observe a second distinct error; the same error is returned again.
    retry = env.client.post(
        f"/api/admin/uploads/{pending['id']}/decide",
        json={"action": "replace", "track_id": base["id"]},
    )
    assert retry.status_code == 422
    assert retry.json()["detail"] == detail

    # Retryable: restoring the reviewed bytes makes the same pending element a
    # safe identical no-op again, with no stale error state left behind.
    pending_file.write_bytes(base_path.read_bytes())
    restored = env.client.post(
        f"/api/admin/uploads/{pending['id']}/decide",
        json={"action": "replace", "track_id": base["id"]},
    )
    assert restored.status_code == 200, restored.text
    assert restored.json()["status"] == "identical"
    assert env.client.get("/api/admin/tracks").json()["total"] == 1
    assert _music_files(env) == [base_row["path"]]


def test_replace_identical_pending_with_changed_valid_bytes_is_not_identical(env, admin):
    base_path = write_mp3(
        env.settings.music_dir.parent / "ident-changed-origin.mp3",
        title="Идентичный изменённый",
        artist="Артист",
    )
    base, pending = _identical_pending(env, base_path, "ident-changed-copy.mp3")
    pending_row = _pending_row(env, pending["id"])
    pending_file = Path(pending_row["temp_path"])
    tampered = write_mp3(
        env.settings.music_dir.parent / "ident-changed-valid.mp3",
        title="Другие байты",
        seconds=1.5,
    ).read_bytes()
    assert hashlib.sha256(tampered).hexdigest() != pending_row["sha256"]
    pending_file.write_bytes(tampered)

    base_row = _track_row(env, base["id"])
    base_file = env.settings.music_dir / base_row["path"]
    base_bytes = base_file.read_bytes()

    response = env.client.post(
        f"/api/admin/uploads/{pending['id']}/decide",
        json={"action": "replace", "track_id": base["id"]},
    )
    assert response.status_code == 409, response.text
    detail = response.json()["detail"]
    assert detail["code"] == "pending_changed"
    assert "изменился" in detail["message"]
    assert "identical" not in response.text

    assert env.client.get("/api/admin/tracks").json()["total"] == 1
    after = _track_row(env, base["id"])
    assert after["sha256"] == base_row["sha256"]
    assert after["path"] == base_row["path"]
    assert base_file.read_bytes() == base_bytes
    assert _music_files(env) == [base_row["path"]]
    assert _pending_row(env, pending["id"])["state"] == "pending"
    assert pending_file.read_bytes() == tampered
    assert _staging_files(env) == []


def test_replace_rejects_tampered_pending_even_without_identical_hash(env, admin):
    base = upload_and_get(
        env.client,
        write_mp3(
            env.settings.music_dir.parent / "tamper-normal-origin.mp3",
            title="Обычная цель",
            artist="Артист",
        ),
    )
    pending, _ = _pending_duplicate(
        env, "tamper-normal-copy.mp3", title="Обычная цель", seconds=2.0
    )
    pending_row = _pending_row(env, pending["id"])
    pending_file = Path(pending_row["temp_path"])
    assert pending_row["sha256"] != _track_row(env, base["id"])["sha256"]

    replacement_bytes = write_mp3(
        env.settings.music_dir.parent / "tamper-normal-unexpected.mp3",
        title="Неожиданные байты",
        seconds=3.0,
    ).read_bytes()
    pending_file.write_bytes(replacement_bytes)

    base_row = _track_row(env, base["id"])
    base_file = env.settings.music_dir / base_row["path"]
    base_bytes = base_file.read_bytes()

    response = env.client.post(
        f"/api/admin/uploads/{pending['id']}/decide",
        json={"action": "replace", "track_id": base["id"]},
    )
    assert response.status_code == 409, response.text
    assert response.json()["detail"]["code"] == "pending_changed"
    assert "identical" not in response.text

    assert _track_row(env, base["id"])["sha256"] == base_row["sha256"]
    assert base_file.read_bytes() == base_bytes
    assert _music_files(env) == [base_row["path"]]
    assert _pending_row(env, pending["id"])["state"] == "pending"
    assert _staging_files(env) == []


def test_replace_genuine_identical_pending_is_still_a_validated_noop(env, admin, monkeypatch):
    base_path = write_mp3(
        env.settings.music_dir.parent / "ident-noop-origin.mp3",
        title="Настоящий идентичный",
        artist="Артист",
    )
    base, pending = _identical_pending(env, base_path, "ident-noop-copy.mp3")
    base_row = _track_row(env, base["id"])
    files_before = _music_files(env)

    real = media.validate_audio_decodes
    decode_calls: list[Path] = []

    def counting(path, ext=None, **kwargs):
        decode_calls.append(Path(path))
        return real(path, ext, **kwargs)

    monkeypatch.setattr(media, "validate_audio_decodes", counting)

    response = env.client.post(
        f"/api/admin/uploads/{pending['id']}/decide",
        json={"action": "replace", "track_id": base["id"]},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == "identical"
    assert body["identical"] is True
    assert body["replaced"] is False
    assert len(decode_calls) >= 1
    assert _music_files(env) == files_before
    assert env.client.get("/api/admin/tracks").json()["total"] == 1
    assert _track_row(env, base["id"])["path"] == base_row["path"]
    assert _track_row(env, base["id"])["sha256"] == base_row["sha256"]

    # Idempotent: repeating the no-op creates nothing new.
    again = env.client.post(
        f"/api/admin/uploads/{pending['id']}/decide",
        json={"action": "replace", "track_id": base["id"]},
    )
    assert again.status_code == 200, again.text
    assert again.json()["status"] == "identical"
    assert _music_files(env) == files_before
    assert env.client.get("/api/admin/tracks").json()["total"] == 1


def test_replace_actual_byte_check_decodes_without_a_sqlite_write_lock(env, admin, monkeypatch):
    base_path = write_mp3(
        env.settings.music_dir.parent / "ident-lock-origin.mp3",
        title="Идентичный без блокировки",
        artist="Артист",
    )
    base, pending = _identical_pending(env, base_path, "ident-lock-copy.mp3")

    real = media.validate_audio_decodes
    observed: dict[str, bool] = {}

    def lock_probe(path, ext=None, **kwargs):
        side = sqlite3.connect(str(env.settings.db_path), timeout=0.25)
        try:
            side.execute("BEGIN IMMEDIATE")
            side.rollback()
        finally:
            side.close()
        observed["write_lock_free"] = True
        return real(path, ext, **kwargs)

    monkeypatch.setattr(media, "validate_audio_decodes", lock_probe)
    response = env.client.post(
        f"/api/admin/uploads/{pending['id']}/decide",
        json={"action": "replace", "track_id": base["id"]},
    )
    assert response.status_code == 200, response.text
    assert response.json()["status"] == "identical"
    assert observed.get("write_lock_free") is True
