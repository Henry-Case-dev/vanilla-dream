"""Worker lifecycle, providers, safety and API contracts for media enrichment."""

from __future__ import annotations

import dataclasses
import io
import json
import logging
import threading
import time
from pathlib import Path

import pytest

from app import db, media
from app.enrichment import providers, store
from app.enrichment.providers import HttpResponse, RateLimiter
from tests.helpers import jpeg_bytes, upload_and_get, upload_mp3, write_mp3
from tests.test_media_enrichment_backend import (
    FakeTransport,
    configure_enrichment,
    drain,
    json_response,
    mb_recording,
    rows,
    scalar,
    upload,
)


def _proposal_transport(recordings=None):
    transport = FakeTransport()
    transport.add(
        "GET",
        "https://musicbrainz.org/ws/2/recording?query=",
        json_response({"recordings": recordings or [mb_recording(title="Song (Live)", artist="Artist")]}),
    )
    transport.add(
        "GET",
        "https://coverartarchive.org/release/rel-1/front-500",
        HttpResponse(200, {"content-type": "image/jpeg"}, jpeg_bytes()),
    )
    return transport


def test_cover_only_and_tags_only_applications_are_independent(env, admin):
    transport = _proposal_transport()
    configure_enrichment(env, transport)
    # Cover-only leaves tags untouched.
    track = upload(env, "coveronly", title="Song", artist="Artist", cover=False)
    drain(env)
    data = env.client.get(f"/api/admin/tracks/{track['id']}/enrichment").json()
    proposal = data["proposal"]
    assert proposal is not None and "cover" in proposal["actions"]
    candidate = next(c for c in proposal["candidates"] if c["cover"]["available"])
    before = rows(env, "SELECT title, artist, album, genre, year, custom_cover_path FROM tracks WHERE id=?", (track["id"],))[0]
    applied = env.client.post(
        f"/api/admin/tracks/{track['id']}/enrichment/apply",
        json={
            "proposal_id": proposal["id"],
            "candidate_id": candidate["id"],
            "expected_version": data["version"],
            "actions": {"cover": True},
        },
    )
    assert applied.status_code == 200, applied.text
    after = rows(env, "SELECT title, artist, album, genre, year, custom_cover_path FROM tracks WHERE id=?", (track["id"],))[0]
    for field in ("title", "artist", "album", "genre", "year"):
        assert after[field] == before[field]
    assert after["custom_cover_path"] and after["custom_cover_path"] != before["custom_cover_path"]
    assert applied.json()["track"]["cover_kind"] == "custom"
    # No automatic re-proposal of unselected tags.
    env.clock.advance(30)
    transport.calls.clear()
    drain(env)
    assert env.client.get(f"/api/admin/tracks/{track['id']}/enrichment").json()["proposal"] is None

    # Tags-only leaves cover bytes/reference untouched.
    cover_track = upload(env, "tagsonly", title="TagOnly", artist="Artist", cover=True)
    # existing cover means complete, so make artist missing to trigger search
    env.client.patch(f"/api/admin/tracks/{cover_track['id']}", json={"artist": ""})
    env.clock.advance(1)
    transport.routes[0] = (
        "GET",
        "https://musicbrainz.org/ws/2/recording?query=",
        json_response({"recordings": [mb_recording(title="TagOnly (Live)", artist="Artist")]}),
    )
    resp = env.client.post(
        f"/api/admin/tracks/{cover_track['id']}/enrichment/search", json={}
    )
    assert resp.status_code == 202
    drain(env)
    data2 = env.client.get(f"/api/admin/tracks/{cover_track['id']}/enrichment").json()
    proposal2 = data2["proposal"]
    assert proposal2 is not None and proposal2["actions"] == ["tags"]
    before2 = rows(env, "SELECT cover_path, custom_cover_path FROM tracks WHERE id=?", (cover_track["id"],))[0]
    cover_before = (env.settings.cover_dir / before2["cover_path"]).read_bytes()
    cand2 = proposal2["candidates"][0]
    applied2 = env.client.post(
        f"/api/admin/tracks/{cover_track['id']}/enrichment/apply",
        json={
            "proposal_id": proposal2["id"],
            "candidate_id": cand2["id"],
            "expected_version": data2["version"],
            "actions": {"tags": {"fields": ["title"]}},
        },
    )
    assert applied2.status_code == 200, applied2.text
    after2 = rows(env, "SELECT cover_path, custom_cover_path FROM tracks WHERE id=?", (cover_track["id"],))[0]
    assert after2 == before2
    assert (env.settings.cover_dir / after2["cover_path"]).read_bytes() == cover_before
    assert applied2.json()["track"]["title"] == "TagOnly (Live)"


def test_fingerprint_lookup_uses_fpcalc_acoustid_headers_and_no_secret_logs(env, admin, caplog):
    transport = FakeTransport()
    transport.add(
        "GET",
        "https://musicbrainz.org/ws/2/recording?query=",
        json_response({"recordings": []}),
    )
    transport.add(
        "POST",
        "https://api.acoustid.org/v2/lookup",
        json_response(
            {
                "status": "ok",
                "results": [
                    {
                        "score": 0.95,
                        "duration": 1.0,
                        "recordings": [
                            {
                                "id": "rec-fp",
                                "title": "Real Song",
                                "artists": [{"name": "Artist"}],
                                "releaseids": ["rel-fp"],
                            }
                        ],
                    }
                ],
            }
        ),
    )
    transport.add(
        "GET",
        "https://musicbrainz.org/ws/2/recording/rec-fp",
        json_response(
            mb_recording(
                rec_id="rec-fp",
                title="Real Song",
                artist="Artist",
                length_ms=1000,
                releases=[{"id": "rel-fp", "title": "FP Album", "date": "2022-01-01", "release-group": {"id": "rg-fp"}}],
            )
        ),
    )
    transport.add(
        "GET",
        "https://coverartarchive.org/release/rel-fp/front-500",
        HttpResponse(200, {"content-type": "image/jpeg"}, jpeg_bytes()),
    )
    fp_secret = "FAKE_FINGERPRINT_VALUE_DO_NOT_LOG"
    configure_enrichment(
        env,
        transport,
        app_key="fake-app-key-123",
        user_key="fake-user-key-456",
        confirmed=True,
        fpcalc=lambda path, binary: (fp_secret, 1.0),
    )
    caplog.set_level(logging.DEBUG)
    track = upload(env, "fptrack", title="Real Song", artist=None, cover=False)
    drain(env)
    updated = rows(env, "SELECT * FROM tracks WHERE id=?", (track["id"],))[0]
    assert updated["artist"] == "Artist"
    assert updated["custom_cover_path"]
    acoustid_calls = [c for c in transport.calls if c["url"] == "https://api.acoustid.org/v2/lookup"]
    assert len(acoustid_calls) == 1
    call = acoustid_calls[0]
    assert call["method"] == "POST"
    assert call["headers"]["Acoustid-App-Key"] == "fake-app-key-123"
    assert call["headers"]["Acoustid-User-Key"] == "fake-user-key-456"
    body = call["body"].decode()
    assert "duration=1" in body and fp_secret in body
    assert "fake-app-key-123" not in body and "fake-user-key-456" not in body
    log_text = caplog.text
    assert fp_secret not in log_text
    assert "fake-app-key-123" not in log_text
    assert "fake-user-key-456" not in log_text
    # Fingerprint is not persisted.
    for table in ("enrichment_state", "enrichment_jobs", "enrichment_proposals", "enrichment_candidates", "enrichment_decisions"):
        dump = json.dumps(rows(env, f"SELECT * FROM {table}"), ensure_ascii=False)
        assert fp_secret not in dump


def test_fpcalc_missing_degrades_only_fingerprint_and_text_still_works(env, admin, monkeypatch):
    monkeypatch.chdir(Path("/"))  # no accidental local files
    transport = FakeTransport()
    transport.add(
        "GET",
        "https://musicbrainz.org/ws/2/recording?query=",
        json_response({"recordings": [mb_recording(title="TextSong", artist="TextArtist", length_ms=1000)]}),
    )
    transport.add(
        "GET",
        "https://coverartarchive.org/release/rel-1/front-500",
        HttpResponse(200, {"content-type": "image/jpeg"}, jpeg_bytes()),
    )
    configure_enrichment(
        env,
        transport,
        app_key="fake-app",
        user_key="fake-user",
        confirmed=True,
        fpcalc=None,
    )
    monkeypatch.setenv("VD_FPCALC_PATH", "/nonexistent/fpcalc")
    track = upload(env, "textonly", title="TextSong", artist=None, cover=False)
    drain(env)
    updated = rows(env, "SELECT * FROM tracks WHERE id=?", (track["id"],))[0]
    # Without fpcalc the title-only recording is not auto-confirmed; text
    # metadata/CAA still produce a conservative proposal.
    assert updated["artist"] is None
    assert updated["custom_cover_path"] is None
    data = env.client.get(f"/api/admin/tracks/{track['id']}/enrichment").json()
    proposal = data["proposal"]
    assert proposal is not None
    assert "tags" in proposal["actions"] and "cover" in proposal["actions"]
    assert any(c["tags"]["artist"] == "TextArtist" for c in proposal["candidates"])
    assert any("coverartarchive.org" in c["url"] for c in transport.calls)
    assert all("acoustid" not in c["url"] for c in transport.calls)
    status = env.client.get("/api/admin/enrichment/status").json()
    assert status["providers"]["acoustid"]["state"] == "unavailable"
    assert status["providers"]["acoustid"]["code"] == "fpcalc_unavailable"


def test_acoustid_error_21_defers_without_hot_loop_and_recovers_after_config_change(env, admin):
    transport = FakeTransport()
    transport.add(
        "GET",
        "https://musicbrainz.org/ws/2/recording?query=",
        json_response({"recordings": []}),
    )
    transport.add(
        "POST",
        "https://api.acoustid.org/v2/lookup",
        json_response({"status": "error", "error": {"code": 21, "message": "user_key_required"}}),
    )
    configure_enrichment(
        env,
        transport,
        app_key="fake-app",
        user_key="fake-user",
        confirmed=True,
        fpcalc=lambda path, binary: ("FP", 1.0),
    )
    track = upload(env, "err21", title="NeedAudio", artist=None, cover=False)
    drain(env)
    job = rows(env, "SELECT * FROM enrichment_jobs WHERE track_id=?", (track["id"],))[0]
    assert job["state"] == "deferred"
    assert job["error_code"] == "user_key_required"
    assert job["error_class"] == "auth"
    calls_after_error = len(transport.calls)
    env.clock.advance(5)
    drain(env)
    assert len(transport.calls) == calls_after_error  # no hot loop
    assert rows(env, "SELECT * FROM tracks WHERE id=?", (track["id"],))[0]["artist"] is None
    # Settings change invalidates the old epoch and resumes deferred work.
    transport.routes[1] = (
        "POST",
        "https://api.acoustid.org/v2/lookup",
        json_response(
            {
                "status": "ok",
                "results": [
                    {
                        "score": 0.96,
                        "duration": 1.0,
                        "recordings": [
                            {
                                "id": "rec-ok",
                                "title": "NeedAudio",
                                "artists": [{"name": "Recovered"}],
                                "releaseids": ["rel-ok"],
                            }
                        ],
                    }
                ],
            }
        ),
    )
    transport.add(
        "GET",
        "https://musicbrainz.org/ws/2/recording/rec-ok",
        json_response(
            mb_recording(
                rec_id="rec-ok",
                title="NeedAudio",
                artist="Recovered",
                length_ms=1000,
                releases=[{"id": "rel-ok", "title": "Recovered Album", "date": "2023-01-01", "release-group": {"id": "rg-ok"}}],
            )
        ),
    )
    transport.add(
        "GET",
        "https://coverartarchive.org/release/rel-ok/front-500",
        HttpResponse(200, {"content-type": "image/jpeg"}, jpeg_bytes()),
    )
    changed = env.client.put(
        "/api/admin/enrichment/settings",
        json={"auto_enabled": True, "audio_recognition_enabled": True},
    )
    assert changed.status_code == 200, changed.text
    env.clock.advance(1)
    drain(env)
    recovered = rows(env, "SELECT * FROM tracks WHERE id=?", (track["id"],))[0]
    assert recovered["artist"] == "Recovered"
    assert recovered["custom_cover_path"]


def test_config_disable_stops_queued_jobs_and_late_response_not_applied(env, admin):
    transport = FakeTransport()
    transport.add(
        "GET",
        "https://musicbrainz.org/ws/2/recording?query=",
        json_response({"recordings": [mb_recording(title="Song", artist="Artist")]}),
    )
    configure_enrichment(env, transport)
    track = upload(env, "disabled", title="Song", artist=None, cover=False)
    disabled = env.client.put("/api/admin/enrichment/settings", json={"auto_enabled": False})
    assert disabled.status_code == 200
    drain(env)
    assert transport.calls == []
    job = rows(env, "SELECT * FROM enrichment_jobs WHERE track_id=?", (track["id"],))[0]
    assert job["state"] == "deferred" and job["error_code"] == "auto_disabled"
    assert rows(env, "SELECT * FROM tracks WHERE id=?", (track["id"],))[0]["artist"] is None

    # Late response from an old config epoch must not be applied.
    env.client.put("/api/admin/enrichment/settings", json={"auto_enabled": True})
    env.clock.advance(1)
    manager = env.app.state.enrichment

    def change_config_during_request(method, url, headers, body):
        conn = db.open_db(env.settings)
        try:
            db.set_setting(conn, "_enrichment_local_epoch", "999")
            db.set_setting(conn, "enrichment_auto_enabled", "0")
            conn.commit()
        finally:
            conn.close()
        return json_response({"recordings": [mb_recording(title="Song", artist="Artist")]})

    transport.routes[0] = (
        "GET",
        "https://musicbrainz.org/ws/2/recording?query=",
        change_config_during_request,
    )
    drain(env)
    unchanged = rows(env, "SELECT * FROM tracks WHERE id=?", (track["id"],))[0]
    assert unchanged["artist"] is None
    assert unchanged["custom_cover_path"] is None


def test_rate_limit_retry_after_backoff_and_invalid_json_no_hot_loop(env, admin):
    transport = FakeTransport()
    transport.add(
        "GET",
        "https://musicbrainz.org/ws/2/recording?query=",
        HttpResponse(429, {"retry-after": "30"}, b""),
    )
    configure_enrichment(env, transport)
    track = upload(env, "backoff", title="Song", artist=None, cover=False)
    manager = env.app.state.enrichment
    assert manager.tick() is True
    job = rows(env, "SELECT * FROM enrichment_jobs WHERE track_id=?", (track["id"],))[0]
    assert job["state"] == "queued" and job["attempts"] == 1
    assert job["next_run_at"] and job["next_run_at"] > "2026-11-23T09:00:00"
    calls = len(transport.calls)
    assert manager.tick() is False  # next_run_at not due yet
    assert len(transport.calls) == calls
    assert rows(env, "SELECT * FROM tracks WHERE id=?", (track["id"],))[0]["artist"] is None
    # Exhausted retries become deferred without hot looping.
    for _ in range(3):
        env.clock.advance(60)
        manager.tick()
    job = rows(env, "SELECT * FROM enrichment_jobs WHERE track_id=?", (track["id"],))[0]
    assert job["state"] == "deferred" and job["error_class"] == "transient"
    assert job["error_code"] == "provider_rate_limited"
    assert job["attempts"] == 0
    assert job["next_run_at"] and job["next_run_at"] > "2026-11-23T09:00:00"
    calls = len(transport.calls)
    # No retry before the bounded cooldown expires.
    env.clock.advance(60)
    manager.tick()
    assert len(transport.calls) == calls
    # After the cooldown a new bounded cycle starts.
    env.clock.advance(300)
    manager.tick()
    assert len(transport.calls) == calls + 1
    # Clean up the transient test track before the permanent-error assertions.
    assert env.client.delete(f"/api/admin/tracks/{track['id']}").status_code == 200
    # Bad JSON is permanent and does not retry/change the library.
    bad_transport = FakeTransport()
    bad_transport.add(
        "GET",
        "https://musicbrainz.org/ws/2/recording?query=",
        HttpResponse(200, {"content-type": "application/json"}, b"not-json"),
    )
    configure_enrichment(env, bad_transport)
    track2 = upload(env, "badjson", title="Bad", artist=None, cover=False)
    drain(env)
    job2 = rows(env, "SELECT * FROM enrichment_jobs WHERE track_id=?", (track2["id"],))[0]
    assert job2["state"] == "error" and job2["error_class"] == "permanent"
    calls = len(bad_transport.calls)
    env.clock.advance(600)
    drain(env)
    assert len(bad_transport.calls) == calls
    assert rows(env, "SELECT * FROM tracks WHERE id=?", (track2["id"],))[0]["artist"] is None


def test_transient_rate_limit_cycle_recovers_automatically_without_hot_loop(env, admin):
    transport = FakeTransport()
    transport.add(
        "GET",
        "https://musicbrainz.org/ws/2/recording?query=",
        HttpResponse(429, {"retry-after": "10"}, b""),
    )
    manager = configure_enrichment(env, transport)
    manager.settings = dataclasses.replace(
        manager.settings, enrichment_retry_cycle_seconds=120.0
    )
    track = upload(env, "cycle-retry", title="CycleSong", artist="CycleArtist", cover=False)
    # Three bounded attempts with Retry-After spacing, then a delayed cycle.
    assert manager.tick() is True
    job = rows(env, "SELECT * FROM enrichment_jobs WHERE track_id=?", (track["id"],))[0]
    assert job["state"] == "queued" and job["attempts"] == 1
    for _ in range(2):
        env.clock.advance(11)
        assert manager.tick() is True
    job = rows(env, "SELECT * FROM enrichment_jobs WHERE track_id=?", (track["id"],))[0]
    assert job["state"] == "deferred"
    assert job["error_code"] == "provider_rate_limited"
    assert job["error_class"] == "transient"
    assert job["attempts"] == 0
    assert job["next_run_at"]
    # Diagnostics preserved; backfill/reconciliation does not duplicate the job.
    state = rows(env, "SELECT * FROM enrichment_state WHERE track_id=?", (track["id"],))[0]
    assert state["processing"] == "deferred"
    assert state["last_error"] == "provider_rate_limited"
    calls_after_failure = len(transport.calls)
    env.clock.advance(60)  # still before the 120s cooldown
    assert manager.tick() is False
    assert rows(env, "SELECT COUNT(*) AS c FROM enrichment_jobs WHERE track_id=?", (track["id"],))[0]["c"] == 1
    assert state == rows(env, "SELECT * FROM enrichment_state WHERE track_id=?", (track["id"],))[0]
    assert len(transport.calls) == calls_after_failure
    # Provider recovers: the delayed cycle is picked up and completes silently.
    transport.routes[0] = (
        "GET",
        "https://musicbrainz.org/ws/2/recording?query=",
        json_response({"recordings": [mb_recording(title="CycleSong", artist="CycleArtist")]}),
    )
    transport.add(
        "GET",
        "https://coverartarchive.org/release/rel-1/front-500",
        HttpResponse(200, {"content-type": "image/jpeg"}, jpeg_bytes()),
    )
    env.clock.advance(61)  # cycle due
    drain(env)
    updated = rows(env, "SELECT * FROM tracks WHERE id=?", (track["id"],))[0]
    assert updated["artist"] == "CycleArtist"
    assert updated["custom_cover_path"]
    job = rows(env, "SELECT * FROM enrichment_jobs WHERE track_id=?", (track["id"],))[0]
    assert job["state"] == "complete"
    assert transport.calls and len(transport.calls) > calls_after_failure
    # No immediate repeat after completion.
    calls_done = len(transport.calls)
    env.clock.advance(3600)
    drain(env)
    assert len(transport.calls) == calls_done
    # Auth failures stay deferred until an explicit config epoch change.
    auth_transport = FakeTransport()
    auth_transport.add(
        "GET",
        "https://musicbrainz.org/ws/2/recording?query=",
        HttpResponse(401, {}, b""),
    )
    configure_enrichment(env, auth_transport)
    auth_track = upload(env, "auth-no-cycle", title="AuthSong", artist="AuthArtist", cover=False)
    drain(env)
    auth_job = rows(env, "SELECT * FROM enrichment_jobs WHERE track_id=?", (auth_track["id"],))[0]
    assert auth_job["state"] == "deferred"
    assert auth_job["error_class"] == "auth"
    assert auth_job["next_run_at"] in (None, "")
    auth_calls = len(auth_transport.calls)
    env.clock.advance(3600)
    drain(env)
    assert len(auth_transport.calls) == auth_calls


def test_cover_404_is_no_cover_not_error_and_disk_ledger_abort_is_clean(env, admin, monkeypatch):
    transport = FakeTransport()
    transport.add(
        "GET",
        "https://musicbrainz.org/ws/2/recording?query=",
        json_response({"recordings": [mb_recording(title="Song", artist="Artist")]}),
    )
    configure_enrichment(env, transport)
    track = upload(env, "no404cover", title="Song", artist="Artist", cover=False)
    drain(env)
    updated = rows(env, "SELECT * FROM tracks WHERE id=?", (track["id"],))[0]
    assert updated["artist"] == "Artist"
    assert updated["custom_cover_path"] is None
    job = rows(env, "SELECT * FROM enrichment_jobs WHERE track_id=?", (track["id"],))[0]
    assert job["state"] in ("complete", "no_match")
    assert job["error_code"] is None
    assert env.client.delete(f"/api/admin/tracks/{track['id']}").status_code == 200

    # Disk ledger rejects staging without corrupting library or leaving claims.
    transport2 = _proposal_transport()
    configure_enrichment(env, transport2)
    track2 = upload(env, "diskfull", title="Song", artist="Artist", cover=False)
    monkeypatch.setattr(media, "disk_free_bytes", lambda directory: 0)
    drain(env)
    after = rows(env, "SELECT * FROM tracks WHERE id=?", (track2["id"],))[0]
    assert after["custom_cover_path"] is None
    assert media.reserved_bytes(env.settings.cover_dir.parent / "enrichment" / "staging") == 0
    job2 = rows(env, "SELECT * FROM enrichment_jobs WHERE track_id=?", (track2["id"],))[0]
    assert job2["error_code"] == "disk_full"
    assert rows(env, "SELECT COUNT(*) AS c FROM enrichment_proposals WHERE track_id=?", (track2["id"],))[0]["c"] == 0


def test_upload_does_not_wait_for_external_network_and_duplicate_lifecycle(env, admin):
    transport = FakeTransport()
    release_gate = threading.Event()
    started = threading.Event()

    def slow_mb(method, url, headers, body):
        started.set()
        release_gate.wait(timeout=5.0)
        return json_response({"recordings": [mb_recording(title="Slow", artist="Artist")]})

    transport.add("GET", "https://musicbrainz.org/ws/2/recording?query=", slow_mb)
    configure_enrichment(env, transport)
    manager = env.app.state.enrichment
    manager.settings = dataclasses.replace(
        manager.settings, enrichment_worker_enabled=True, enrichment_poll_seconds=0.05
    )
    manager.start()
    try:
        start = time.monotonic()
        track = upload(env, "slow", title="Slow", artist=None, cover=False)
        elapsed = time.monotonic() - start
        assert elapsed < 1.0
        assert started.wait(timeout=2.0)
        assert rows(env, "SELECT * FROM tracks WHERE id=?", (track["id"],))[0]["artist"] is None
    finally:
        release_gate.set()
        manager.stop()

    # Pending duplicate is not enqueued; skip stays unprocessed, save enqueues new track.
    configure_enrichment(env, transport)
    first = upload(env, "dupe1", title="Dup", artist="Artist", cover=True)
    assert rows(env, "SELECT COUNT(*) AS c FROM enrichment_jobs WHERE track_id=?", (first["id"],))[0]["c"] == 0
    path = write_mp3(env.settings.music_dir.parent / "dupe2.mp3", title="Dup", artist="Artist", cover=True)
    pending_resp = env.client.post(
        "/api/admin/tracks/upload", files={"file": ("dupe2.mp3", path.read_bytes(), "audio/mpeg")}
    )
    assert pending_resp.status_code == 202
    pending = pending_resp.json()["pending"]
    baseline_jobs = rows(env, "SELECT COUNT(*) AS c FROM enrichment_jobs")[0]["c"]
    skipped = env.client.post(f"/api/admin/uploads/{pending['id']}/decide", json={"action": "skip"})
    assert skipped.status_code == 200
    assert rows(env, "SELECT COUNT(*) AS c FROM enrichment_jobs")[0]["c"] == baseline_jobs


def test_backfill_legacy_read_only_batches_restart_recovery_and_delete_cleanup(env, admin):
    transport = FakeTransport()
    configure_enrichment(env, transport)
    settings = env.settings
    # Legacy incomplete row: missing real cover only -> backfill enqueues it.
    art = write_mp3(settings.music_dir.parent / "legacy.mp3", title="Legacy", artist="Artist", cover=True)
    # Create complete legacy track directly in DB with valid cover.
    cover_name = "legacycover.jpg"
    (settings.cover_dir / cover_name).write_bytes(jpeg_bytes())
    (settings.music_dir / "legacy-track.mp3").write_bytes(art.read_bytes())
    conn = db.open_db(settings)
    try:
        conn.execute(
            "INSERT INTO tracks(id, sha256, path, ext, title, artist, cover_path, source_filename, created_at, updated_at) "
            "VALUES('legacy-incomplete', 'sha1', 'legacy-track.mp3', '.mp3', 'Legacy', 'Artist', NULL, 'legacy.mp3', ?, ?)",
            ("2020-01-01T00:00:00Z", "2020-01-01T00:00:00Z"),
        )
        conn.execute(
            "INSERT INTO tracks(id, sha256, path, ext, title, artist, cover_path, source_filename, created_at, updated_at) "
            "VALUES('legacy-complete', 'sha2', 'legacy-track.mp3', '.mp3', 'Legacy Complete', 'Artist', ?, 'legacy.mp3', ?, ?)",
            (cover_name, "2020-01-01T00:00:00Z", "2020-01-01T00:00:00Z"),
        )
        conn.commit()
    finally:
        conn.close()
    before_complete = rows(env, "SELECT * FROM tracks WHERE id='legacy-complete'")[0]
    transport.routes.append(
        ("GET", "https://musicbrainz.org/ws/2/recording?query=", json_response({"recordings": []}))
    )
    drain(env)
    assert rows(env, "SELECT * FROM enrichment_jobs WHERE track_id='legacy-complete'") == []
    assert rows(env, "SELECT * FROM enrichment_state WHERE track_id='legacy-complete'") == []
    after_complete = rows(env, "SELECT * FROM tracks WHERE id='legacy-complete'")[0]
    assert after_complete == before_complete
    assert rows(env, "SELECT * FROM enrichment_jobs WHERE track_id='legacy-incomplete'")
    # Restart recovery requeues an abandoned lease without creating duplicates.
    transport2 = FakeTransport()
    transport2.add(
        "GET",
        "https://musicbrainz.org/ws/2/recording?query=",
        json_response({"recordings": []}),
    )
    configure_enrichment(env, transport2)
    conn = db.open_db(settings)
    try:
        conn.execute(
            "UPDATE enrichment_jobs SET state='leased', lease_owner='dead-worker', lease_expires_at='2099-01-01T00:00:00Z'"
        )
        conn.commit()
    finally:
        conn.close()
    drain(env)
    jobs = rows(env, "SELECT * FROM enrichment_jobs")
    assert len(jobs) == 1
    assert jobs[0]["state"] in ("no_match", "complete", "proposal", "deferred", "error")
    assert store.job_key("local", jobs[0]["track_id"], jobs[0]["input_version"]).startswith("local:")

    # Proposal staging cleanup on delete and no resurrection.
    transport3 = _proposal_transport()
    configure_enrichment(env, transport3)
    live = upload(env, "delete-me", title="Song", artist="Artist", cover=False)
    drain(env)
    data = env.client.get(f"/api/admin/tracks/{live['id']}/enrichment").json()
    proposal = data["proposal"]
    assert proposal is not None
    candidate = next(c for c in proposal["candidates"] if c["cover"]["available"])
    preview_url = candidate["cover"]["preview_url"]
    assert env.client.get(preview_url).status_code == 200
    env.client.delete(f"/api/admin/tracks/{live['id']}")
    assert env.client.get(preview_url).status_code == 404
    assert rows(env, "SELECT COUNT(*) AS c FROM enrichment_proposals WHERE track_id=?", (live["id"],))[0]["c"] == 0
    transport3.calls.clear()
    env.clock.advance(30)
    drain(env)
    assert rows(env, "SELECT COUNT(*) AS c FROM tracks WHERE id=?", (live["id"],))[0]["c"] == 0
    assert transport3.calls == []


def test_replace_invalidates_old_proposal_and_enqueues_new_version(env, admin):
    transport = _proposal_transport()
    configure_enrichment(env, transport)
    original = upload(env, "replaceable", title="Song", artist="Artist", cover=False)
    drain(env)
    data = env.client.get(f"/api/admin/tracks/{original['id']}/enrichment").json()
    assert data["proposal"] is not None
    old_version = data["version"]
    # Upload replacement (tag duplicate pending -> replace).
    replacement = write_mp3(
        env.settings.music_dir.parent / "replacement.mp3",
        title="Song",
        artist="Artist",
        cover=True,
        seconds=2.0,
    )
    pending = env.client.post(
        "/api/admin/tracks/upload",
        files={"file": ("replacement.mp3", replacement.read_bytes(), "audio/mpeg")},
    )
    assert pending.status_code == 202
    decided = env.client.post(
        f"/api/admin/uploads/{pending.json()['pending']['id']}/decide",
        json={"action": "replace", "track_id": original["id"]},
    )
    assert decided.status_code == 200, decided.text
    assert rows(env, "SELECT COUNT(*) AS c FROM enrichment_proposals WHERE track_id=? AND state='open'", (original["id"],))[0]["c"] == 0
    new_data = env.client.get(f"/api/admin/tracks/{original['id']}/enrichment").json()
    assert new_data["version"] != old_version
    assert new_data["enrichment"]["complete"] is True
    assert rows(env, "SELECT COUNT(*) AS c FROM enrichment_jobs WHERE track_id=? AND state IN ('queued','processing')", (original["id"],))[0]["c"] == 0


def test_standalone_settings_key_storage_status_and_diagnostics_no_secret(env, admin):
    secret = "own-secret-key-xyz"
    saved = env.client.put(
        "/api/admin/enrichment/settings",
        json={"auto_enabled": False, "audio_recognition_enabled": True, "acoustid_user_key": secret},
    )
    assert saved.status_code == 200, saved.text
    assert secret not in saved.text
    body = saved.json()["enrichment"]
    assert body["station_auto_enabled"] is False
    assert body["own_key_configured"] is True
    assert body["key_status"] == "own"
    stored = scalar(env, "SELECT value FROM settings WHERE key='enrichment_own_key_encrypted'")
    assert stored and stored != secret and secret not in stored
    status = env.client.get("/api/admin/enrichment/status")
    assert status.status_code == 200
    assert secret not in status.text
    settings_view = env.client.get("/api/admin/enrichment/settings")
    assert secret not in settings_view.text
    # Explicit switch to inherit clears own key and enables inheritance preference.
    switched = env.client.put(
        "/api/admin/enrichment/settings",
        json={"acoustid_user_key_action": "inherit", "inherit_user_key": True},
    )
    assert switched.status_code == 200
    view = switched.json()["enrichment"]
    assert view["own_key_configured"] is False
    assert view["station_inherit_key"] is True

    # Standalone inheritance effectiveness is station-scoped and cleared by
    # the station opt-out; own key still works with inheritance off.
    manager = env.app.state.enrichment
    env.app.state.settings = dataclasses.replace(
        env.settings,
        acoustid_app_key="fake-app",
        acoustid_user_key="shared-env-key",
    )
    manager.settings = env.app.state.settings
    disabled = env.client.put(
        "/api/admin/enrichment/settings",
        json={"inherit_user_key": False},
    )
    assert disabled.status_code == 200, disabled.text
    disabled_view = disabled.json()["enrichment"]
    assert disabled_view["station_inherit_key"] is False
    assert disabled_view["inherit_user_key_effective"] is False
    assert disabled_view["inheritance_effective"] is False
    assert disabled_view["effective"]["inherit_user_key_effective"] is False
    assert disabled_view["key_source"] == "none"
    assert disabled_view["key_status"] == "not_connected"
    assert disabled_view["audio_available"] is False

    enabled = env.client.put(
        "/api/admin/enrichment/settings",
        json={"inherit_user_key": True},
    )
    assert enabled.status_code == 200, enabled.text
    enabled_view = enabled.json()["enrichment"]
    assert enabled_view["station_inherit_key"] is True
    assert enabled_view["inherit_user_key_effective"] is True
    assert enabled_view["inheritance_effective"] is True
    assert enabled_view["key_source"] == "inherited"
    assert enabled_view["key_status"] == "inherited"
    assert enabled_view["audio_available"] is True

    own_with_inherit_off = env.client.put(
        "/api/admin/enrichment/settings",
        json={"inherit_user_key": False, "acoustid_user_key": "standalone-own-key"},
    )
    assert own_with_inherit_off.status_code == 200, own_with_inherit_off.text
    own_view = own_with_inherit_off.json()["enrichment"]
    assert own_view["station_inherit_key"] is False
    assert own_view["own_key_configured"] is True
    assert own_view["key_source"] == "own"
    assert own_view["key_status"] == "own"
    assert own_view["inherit_user_key_effective"] is False
    assert own_view["inheritance_effective"] is False
    assert own_view["audio_available"] is True


def test_standalone_user_key_validation_rejects_control_chars_and_headers_safe(env, admin):
    bad_keys = [
        "bad\nX-Injected: 1",
        "bad\rkey",
        "bad\tkey",
        "bad\x00key",
        "k" * 257,
    ]
    for bad in bad_keys:
        response = env.client.put(
            "/api/admin/enrichment/settings",
            json={"acoustid_user_key": bad},
        )
        assert response.status_code == 422, response.text
        assert response.json()["detail"]["code"] in (
            "invalid_acoustid_key",
            "acoustid_key_missing",
        )
        assert "X-Injected" not in response.text
        view = env.client.get("/api/admin/enrichment/settings").json()["enrichment"]
        assert view["own_key_configured"] is False
        stored = scalar(
            env,
            "SELECT value FROM settings WHERE key='enrichment_own_key_encrypted'",
        )
        assert not stored
    for empty in ("", "   ", "\n\t "):
        response = env.client.put(
            "/api/admin/enrichment/settings",
            json={"acoustid_user_key": empty},
        )
        assert response.status_code == 422
        assert response.json()["detail"]["code"] == "acoustid_key_missing"
    non_string = env.client.put(
        "/api/admin/enrichment/settings",
        json={"acoustid_user_key": 12345},
    )
    assert non_string.status_code == 422
    assert non_string.json()["detail"]["code"] == "invalid_acoustid_key"
    # Surrounding whitespace is stripped; stored key is usable and safe.
    ok = env.client.put(
        "/api/admin/enrichment/settings",
        json={"acoustid_user_key": "  valid-trimmed-key  "},
    )
    assert ok.status_code == 200, ok.text
    assert "valid-trimmed-key" not in ok.text
    manager = env.app.state.enrichment
    conn = db.open_db(env.settings)
    try:
        resolved = manager.resolve_config(conn, env.app.state.settings)
        assert resolved.user_key == "valid-trimmed-key"
        assert not any(ord(ch) < 32 for ch in resolved.user_key)
    finally:
        conn.close()


def test_config_change_during_fpcalc_blocks_acoustid_lookup_and_cleans_lease(env, admin):
    transport = FakeTransport()
    transport.add(
        "GET",
        "https://musicbrainz.org/ws/2/recording?query=",
        json_response({"recordings": []}),
    )
    transport.add(
        "POST",
        "https://api.acoustid.org/v2/lookup",
        json_response(
            {
                "status": "ok",
                "results": [
                    {
                        "score": 0.99,
                        "recordings": [
                            {
                                "id": "rec-race",
                                "title": "Race",
                                "duration": 1.0,
                                "artists": [{"name": "Race Artist"}],
                                "releases": [{"id": "rel-race"}],
                            }
                        ],
                    }
                ],
            }
        ),
    )
    fp_calls = {"count": 0}

    def fpcalc(path, binary):
        fp_calls["count"] += 1
        # Simulate config disable + epoch bump while fpcalc is running.
        conn = db.open_db(env.settings)
        try:
            db.set_setting(conn, "enrichment_inherit_key", "0")
            db.set_setting(conn, "_enrichment_local_epoch", "1")
            conn.commit()
        finally:
            conn.close()
        return ("FP_RACE", 1.0)

    configure_enrichment(
        env,
        transport,
        app_key="fake-app",
        user_key="fake-user",
        fpcalc=fpcalc,
    )
    manager = env.app.state.enrichment
    track = upload(env, "fp-race", title="FpRace", artist=None, cover=False)
    assert manager.tick() is True
    acoustid_calls = [
        c for c in transport.calls if c["url"] == "https://api.acoustid.org/v2/lookup"
    ]
    assert acoustid_calls == []
    assert fp_calls["count"] == 1
    job = rows(env, "SELECT * FROM enrichment_jobs WHERE track_id=?", (track["id"],))[0]
    assert job["state"] == "queued"
    assert job["lease_owner"] is None
    assert job["config_epoch"] == "local:1"
    assert rows(env, "SELECT artist FROM tracks WHERE id=?", (track["id"],))[0]["artist"] is None
    assert rows(env, "SELECT * FROM enrichment_proposals WHERE track_id=?", (track["id"],)) == []
    staging_root = store.staging_root(env.settings)
    if staging_root.exists():
        assert [p for p in staging_root.rglob("*") if p.is_file()] == []
    # Next pass sees inherited key disabled: no fpcalc re-run and no lookup.
    assert manager.tick() is True
    assert fp_calls["count"] == 1
    queued_after = [
        c for c in transport.calls if c["url"] == "https://api.acoustid.org/v2/lookup"
    ]
    assert queued_after == []
    job2 = rows(env, "SELECT * FROM enrichment_jobs WHERE track_id=?", (track["id"],))[0]
    assert job2["state"] == "deferred"
    assert job2["error_code"] == "user_key_required"


def test_config_change_during_cover_fetch_does_not_apply_or_leave_staging(env, admin):
    transport = FakeTransport()
    transport.add(
        "GET",
        "https://musicbrainz.org/ws/2/recording?query=",
        json_response({"recordings": [mb_recording(title="CaaSong", artist="Artist")]}),
    )

    def caa_handler(method, url, headers, body):
        conn = db.open_db(env.settings)
        try:
            db.set_setting(conn, "enrichment_auto_enabled", "0")
            db.set_setting(conn, "_enrichment_local_epoch", "9")
            conn.commit()
        finally:
            conn.close()
        return HttpResponse(200, {"content-type": "image/jpeg"}, jpeg_bytes())

    transport.add(
        "GET",
        "https://coverartarchive.org/release/rel-1/front-500",
        caa_handler,
    )
    configure_enrichment(env, transport)
    manager = env.app.state.enrichment
    track = upload(env, "caa-race", title="CaaSong", artist=None, cover=False)
    assert manager.tick() is True
    unchanged = rows(env, "SELECT * FROM tracks WHERE id=?", (track["id"],))[0]
    assert unchanged["artist"] is None
    assert unchanged["custom_cover_path"] is None
    assert rows(env, "SELECT * FROM enrichment_proposals WHERE track_id=?", (track["id"],)) == []
    staging_root = store.staging_root(env.settings)
    if staging_root.exists():
        assert [p for p in staging_root.rglob("*") if p.is_file()] == []
    job = rows(env, "SELECT * FROM enrichment_jobs WHERE track_id=?", (track["id"],))[0]
    assert job["state"] == "queued"
    assert job["lease_owner"] is None
    assert job["config_epoch"] == "local:9"


def test_release_group_front_is_separate_candidate_not_auto_surrogate(env, admin):
    transport = FakeTransport()
    transport.add(
        "GET",
        "https://musicbrainz.org/ws/2/recording?query=",
        json_response(
            {
                "recordings": [
                    mb_recording(
                        title="Song (Live)",
                        artist="Artist",
                        releases=[
                            {
                                "id": "rel-1",
                                "title": "Album",
                                "date": "2020-01-01",
                                "release-group": {"id": "rg-1"},
                            }
                        ],
                    )
                ]
            }
        ),
    )
    transport.add(
        "GET",
        "https://coverartarchive.org/release/rel-1/front-500",
        HttpResponse(404, {}, b""),
    )
    transport.add(
        "GET",
        "https://coverartarchive.org/release-group/rg-1/front-500",
        HttpResponse(200, {"content-type": "image/jpeg"}, jpeg_bytes()),
    )
    configure_enrichment(env, transport)
    track = upload(env, "grouptrack", title="Song", artist="Artist", cover=False)
    drain(env)
    data = env.client.get(f"/api/admin/tracks/{track['id']}/enrichment").json()
    proposal = data["proposal"]
    assert proposal is not None
    cover_candidates = [
        c for c in proposal["candidates"] if c["cover"]["available"]
    ]
    assert len(cover_candidates) == 1
    assert cover_candidates[0]["cover"]["kind"] == "release_group"
    assert "Отличается версия трека" in proposal["reasons"]
    assert "Несколько изданий" in proposal["reasons"]
    # Nothing auto-applied for the conflicting release.
    row = rows(env, "SELECT * FROM tracks WHERE id=?", (track["id"],))[0]
    assert row["custom_cover_path"] is None
    assert row["title"] == "Song"


def test_manual_search_priority_over_backfill_queue(env, admin):
    transport = FakeTransport()
    transport.add(
        "GET",
        "https://musicbrainz.org/ws/2/recording?query=",
        json_response({"recordings": []}),
    )
    configure_enrichment(env, transport)
    settings = env.settings
    art = write_mp3(settings.music_dir.parent / "backfill-prio.mp3", title="BackfillPrio", artist=None)
    (settings.music_dir / "bf-prio.mp3").write_bytes(art.read_bytes())
    conn = db.open_db(settings)
    try:
        conn.execute(
            "INSERT INTO tracks(id, sha256, path, ext, title, artist, source_filename, created_at, updated_at) "
            "VALUES('bf-prio', 'shabf', 'bf-prio.mp3', '.mp3', 'BackfillPrio', NULL, 'backfill-prio.mp3', ?, ?)",
            ("2020-01-01T00:00:00Z", "2020-01-01T00:00:00Z"),
        )
        conn.commit()
    finally:
        conn.close()
    track = upload(env, "manual-prio", title="ManualPrio", artist=None, cover=False)
    revision = env.client.get(f"/api/admin/tracks/{track['id']}/enrichment").json()["version"]
    resp = env.client.post(f"/api/admin/tracks/{track['id']}/enrichment/search", json={"title": "ManualPrio"})
    assert resp.status_code == 202
    manager = env.app.state.enrichment
    assert manager.tick() is True
    jobs = rows(env, "SELECT track_id, kind, priority, state FROM enrichment_jobs ORDER BY priority DESC")
    assert jobs[0]["track_id"] == track["id"]
    assert jobs[0]["kind"] == "manual" and jobs[0]["priority"] > 10


def test_isrc_identifier_is_read_from_tags_and_used_for_lookup(env, admin):
    from mutagen.id3 import ID3, TSRC

    transport = FakeTransport()
    transport.add(
        "GET",
        "https://musicbrainz.org/ws/2/recording?isrc=",
        json_response(
            {
                "recordings": [
                    mb_recording(
                        rec_id="rec-isrc",
                        title="ISRC Song",
                        artist="ISRC Artist",
                        length_ms=1000,
                        isrcs=["USABC1234567"],
                    )
                ]
            }
        ),
    )
    transport.add(
        "GET",
        "https://coverartarchive.org/release/rel-1/front-500",
        HttpResponse(200, {"content-type": "image/jpeg"}, jpeg_bytes()),
    )
    configure_enrichment(env, transport)
    path = write_mp3(env.settings.music_dir.parent / "isrc-track.mp3", title="ISRC Song", artist=None)
    tags = ID3(str(path))
    tags.add(TSRC(encoding=3, text=["USABC1234567"]))
    tags.save(str(path), v2_version=3)
    track = upload_and_get(env.client, path)
    drain(env)
    calls = [c["url"] for c in transport.calls]
    assert any("/ws/2/recording?isrc=USABC1234567" in url for url in calls)
    assert not any("/recording?query=" in url for url in calls)
    updated = rows(env, "SELECT * FROM tracks WHERE id=?", (track["id"],))[0]
    assert updated["artist"] == "ISRC Artist"
    assert updated["custom_cover_path"]

def test_real_shape_acoustid_result_with_mb_detail_autofills_missing_data(env, admin):
    transport = FakeTransport()
    transport.add(
        "GET",
        "https://musicbrainz.org/ws/2/recording?query=",
        json_response({"recordings": []}),
    )
    # Shape observed from a real AcoustID meta=recordings releaseids response:
    # releases contain only ids, no `releaseids` key and no result duration.
    transport.add(
        "POST",
        "https://api.acoustid.org/v2/lookup",
        json_response(
            {
                "status": "ok",
                "results": [
                    {
                        "id": "9ff43b6a-4f16-427c-93c2-92307ca505e0",
                        "score": 0.95,
                        "recordings": [
                            {
                                "id": "rec-shape",
                                "title": "Shape Song",
                                "duration": 1.0,
                                "artists": [{"id": "a1", "name": "Shape Artist"}],
                                "releases": [{"id": "rel-shape"}],
                            }
                        ],
                    }
                ],
            }
        ),
    )
    transport.add(
        "GET",
        "https://musicbrainz.org/ws/2/recording/rec-shape",
        json_response(
            mb_recording(
                rec_id="rec-shape",
                title="Shape Song",
                artist="Shape Artist",
                length_ms=1000,
                releases=[
                    {
                        "id": "rel-shape",
                        "title": "Shape Album",
                        "date": "2024-05-01",
                        "release-group": {"id": "rg-shape"},
                    }
                ],
            )
        ),
    )
    transport.add(
        "GET",
        "https://coverartarchive.org/release/rel-shape/front-500",
        HttpResponse(200, {"content-type": "image/jpeg"}, jpeg_bytes()),
    )
    configure_enrichment(
        env,
        transport,
        app_key="fake-app",
        user_key="fake-user",
        fpcalc=lambda path, binary: ("FP_SHAPE", 1.0),
    )
    track = upload(env, "shape-auto", title=None, artist=None, cover=False)
    drain(env)
    updated = rows(env, "SELECT * FROM tracks WHERE id=?", (track["id"],))[0]
    assert updated["title"] == "Shape Song"
    assert updated["artist"] == "Shape Artist"
    assert updated["album"] == "Shape Album"
    assert updated["year"] == 2024
    assert updated["custom_cover_path"]
    assert rows(env, "SELECT * FROM enrichment_proposals WHERE track_id=?", (track["id"],)) == []
    urls = [call["url"] for call in transport.calls]
    assert any("/ws/2/recording/rec-shape" in url for url in urls)
    assert any("coverartarchive.org/release/rel-shape" in url for url in urls)
    status = env.client.get("/api/admin/enrichment/status").json()
    assert status["providers"]["acoustid"]["state"] == "ok"
    assert status["providers"]["musicbrainz"]["state"] == "ok"
    assert "FP_SHAPE" not in json.dumps(status)


def test_title_only_carefree_does_not_autofill_wrong_text_artist(env, admin):
    transport = FakeTransport()
    transport.add(
        "GET",
        "https://musicbrainz.org/ws/2/recording?query=",
        json_response(
            {
                "recordings": [
                    mb_recording(
                        rec_id="rec-nick",
                        title="Carefree",
                        artist="Nick Sargent",
                        length_ms=1000,
                        releases=[
                            {
                                "id": "rel-leisure",
                                "title": "Leisure",
                                "date": "2020-01-01",
                                "release-group": {"id": "rg-leisure"},
                            }
                        ],
                    )
                ]
            }
        ),
    )
    transport.add(
        "POST",
        "https://api.acoustid.org/v2/lookup",
        json_response(
            {
                "status": "ok",
                "results": [
                    {
                        "score": 0.96,
                        "recordings": [
                            {
                                "id": "rec-kevin",
                                "title": "Carefree",
                                "duration": 1.0,
                                "artists": [{"name": "Kevin MacLeod"}],
                                "releases": [{"id": "rel-kevin"}],
                            }
                        ],
                    }
                ],
            }
        ),
    )
    transport.add(
        "GET",
        "https://musicbrainz.org/ws/2/recording/rec-kevin",
        json_response(
            mb_recording(
                rec_id="rec-kevin",
                title="Carefree",
                artist="Kevin MacLeod",
                length_ms=1000,
                releases=[
                    {
                        "id": "rel-kevin",
                        "title": "Carefree",
                        "date": "2014-01-01",
                        "release-group": {"id": "rg-kevin"},
                    }
                ],
            )
        ),
    )
    transport.add(
        "GET",
        "https://coverartarchive.org/release/rel-kevin/front-500",
        HttpResponse(200, {"content-type": "image/jpeg"}, jpeg_bytes()),
    )
    configure_enrichment(
        env,
        transport,
        app_key="fake-app",
        user_key="fake-user",
        fpcalc=lambda path, binary: ("FP_CAREFREE", 1.0),
    )
    track = upload(env, "carefree", title="Carefree", artist=None, album=None, cover=False)
    drain(env)
    updated = rows(env, "SELECT * FROM tracks WHERE id=?", (track["id"],))[0]
    # Wrong text-search artist/album must never be applied; strong AcoustID
    # fingerprint identifies Kevin MacLeod and fills only missing fields.
    assert updated["artist"] != "Nick Sargent"
    assert updated["album"] != "Leisure"
    assert updated["artist"] == "Kevin MacLeod"
    assert updated["custom_cover_path"]
    assert any("api.acoustid.org" in c["url"] for c in transport.calls)
    assert env.client.delete(f"/api/admin/tracks/{track['id']}").status_code == 200
    # Without strong evidence the same title-only track stays unmodified.
    transport_no_fp = FakeTransport()
    transport_no_fp.add(
        "GET",
        "https://musicbrainz.org/ws/2/recording?query=",
        json_response(
            {
                "recordings": [
                    mb_recording(
                        rec_id="rec-nick-2",
                        title="Carefree",
                        artist="Nick Sargent",
                        length_ms=1000,
                        releases=[
                            {
                                "id": "rel-leisure",
                                "title": "Leisure",
                                "date": "2020-01-01",
                                "release-group": {"id": "rg-leisure"},
                            }
                        ],
                    )
                ]
            }
        ),
    )
    transport_no_fp.add(
        "POST",
        "https://api.acoustid.org/v2/lookup",
        json_response({"status": "ok", "results": []}),
    )
    configure_enrichment(
        env,
        transport_no_fp,
        app_key="fake-app",
        user_key="fake-user",
        fpcalc=lambda path, binary: ("FP_NOMATCH", 1.0),
    )
    second = upload(env, "carefree-unknown", title="Carefree", artist=None, album=None, cover=False)
    drain(env)
    unchanged = rows(env, "SELECT * FROM tracks WHERE id=?", (second["id"],))[0]
    assert unchanged["artist"] is None
    assert unchanged["album"] is None
    assert unchanged["custom_cover_path"] is None
    data = env.client.get(f"/api/admin/tracks/{second['id']}/enrichment").json()
    assert data["proposal"] is not None


def test_real_shape_acoustid_ambiguous_release_yields_proposal_not_auto(env, admin):
    transport = FakeTransport()
    transport.add(
        "GET",
        "https://musicbrainz.org/ws/2/recording?query=",
        json_response({"recordings": []}),
    )
    transport.add(
        "POST",
        "https://api.acoustid.org/v2/lookup",
        json_response(
            {
                "status": "ok",
                "results": [
                    {
                        "id": "fingerprint-result-1",
                        "score": 0.94,
                        "recordings": [
                            {
                                "id": "rec-shape-amb",
                                "title": "Shape Song",
                                "duration": 1.0,
                                "artists": [{"name": "Shape Artist"}],
                                "releases": [{"id": "rel-a"}, {"id": "rel-b"}],
                            }
                        ],
                    }
                ],
            }
        ),
    )
    transport.add(
        "GET",
        "https://musicbrainz.org/ws/2/recording/rec-shape-amb",
        json_response(
            mb_recording(
                rec_id="rec-shape-amb",
                title="Shape Song",
                artist="Shape Artist",
                length_ms=1000,
                releases=[
                    {
                        "id": "rel-a",
                        "title": "Shape Album",
                        "date": "2024-05-01",
                        "release-group": {"id": "rg-a"},
                    },
                    {
                        "id": "rel-b",
                        "title": "Shape Album Deluxe",
                        "date": "2025-05-01",
                        "release-group": {"id": "rg-b"},
                    },
                ],
            )
        ),
    )
    for rel in ("rel-a", "rel-b"):
        transport.add(
            "GET",
            f"https://coverartarchive.org/release/{rel}/front-500",
            HttpResponse(200, {"content-type": "image/jpeg"}, jpeg_bytes()),
        )
    configure_enrichment(
        env,
        transport,
        app_key="fake-app",
        user_key="fake-user",
        fpcalc=lambda path, binary: ("FP_SHAPE", 1.0),
    )
    track = upload(env, "shape-proposal", title="Shape Song", artist="Shape Artist", cover=False)
    drain(env)
    updated = rows(env, "SELECT * FROM tracks WHERE id=?", (track["id"],))[0]
    assert updated["custom_cover_path"] is None
    data = env.client.get(f"/api/admin/tracks/{track['id']}/enrichment").json()
    proposal = data["proposal"]
    assert proposal is not None
    assert "cover" in proposal["actions"]
    assert "Несколько изданий" in proposal["reasons"]
    assert len(proposal["candidates"]) == 2
    assert "AcoustID" in proposal["source_label"]


def test_invalid_own_key_is_rejected_without_silent_shared_fallback(env, admin):
    from app import db as station_db
    from app.platform.crypto import encrypt_secret, load_platform_secret

    transport = FakeTransport()
    transport.add(
        "GET",
        "https://musicbrainz.org/ws/2/recording?query=",
        json_response({"recordings": []}),
    )
    transport.add(
        "POST",
        "https://api.acoustid.org/v2/lookup",
        HttpResponse(
            400,
            {"content-type": "application/json"},
            json.dumps(
                {
                    "status": "error",
                    "error": {
                        "code": 6,
                        "message": "invalid user API key (user does not exist)",
                    },
                }
            ).encode(),
        ),
    )
    configure_enrichment(
        env,
        transport,
        app_key="fake-app",
        user_key="shared-global-key",
        fpcalc=lambda path, binary: ("FP_OWN", 1.0),
    )
    env.app.state.settings = env.app.state.enrichment.settings
    conn = station_db.open_db(env.settings)
    try:
        station_db.set_setting(
            conn,
            "enrichment_own_key_encrypted",
            encrypt_secret(load_platform_secret(env.settings), "own-invalid-key"),
        )
        conn.commit()
    finally:
        conn.close()
    track = upload(env, "invalid-own", title="OwnKeySong", artist=None, cover=False)
    drain(env)
    acoustid_calls = [c for c in transport.calls if c["url"] == "https://api.acoustid.org/v2/lookup"]
    assert len(acoustid_calls) == 1
    assert acoustid_calls[0]["headers"]["Acoustid-User-Key"] == "own-invalid-key"
    assert all(
        c["headers"].get("Acoustid-User-Key") != "shared-global-key"
        for c in acoustid_calls
    )
    job = rows(env, "SELECT * FROM enrichment_jobs WHERE track_id=?", (track["id"],))[0]
    assert job["state"] == "deferred"
    assert job["error_code"] == "invalid_key"
    assert job["error_class"] == "auth"
    status = env.client.get("/api/admin/enrichment/status").json()
    assert status["providers"]["acoustid"]["state"] == "key_rejected"
    assert status["providers"]["acoustid"]["code"] == "invalid_key"
    assert status["providers"]["acoustid"]["category"] == "auth"
    # No hot loop on the rejected own key.
    calls_before = len(transport.calls)
    env.clock.advance(5)
    drain(env)
    assert len(transport.calls) == calls_before
    # Explicit delete switches to inherited shared key and resumes deferred work.
    transport.routes[1] = (
        "POST",
        "https://api.acoustid.org/v2/lookup",
        json_response(
            {
                "status": "ok",
                "results": [
                    {
                        "score": 0.95,
                        "recordings": [
                            {
                                "id": "rec-own-recovered",
                                "title": "OwnKeySong",
                                "duration": 1.0,
                                "artists": [{"name": "OwnKeyArtist"}],
                                "releases": [{"id": "rel-own"}],
                            }
                        ],
                    }
                ],
            }
        ),
    )
    transport.add(
        "GET",
        "https://musicbrainz.org/ws/2/recording/rec-own-recovered",
        json_response(
            mb_recording(
                rec_id="rec-own-recovered",
                title="OwnKeySong",
                artist="OwnKeyArtist",
                length_ms=1000,
                releases=[
                    {
                        "id": "rel-own",
                        "title": "Own Album",
                        "date": "2024-01-01",
                        "release-group": {"id": "rg-own"},
                    }
                ],
            )
        ),
    )
    transport.add(
        "GET",
        "https://coverartarchive.org/release/rel-own/front-500",
        HttpResponse(200, {"content-type": "image/jpeg"}, jpeg_bytes()),
    )
    # Use the documented explicit delete action.
    switched = env.client.put(
        "/api/admin/enrichment/settings",
        json={"acoustid_user_key_action": "delete"},
    )
    assert switched.status_code == 200, switched.text
    view = switched.json()["enrichment"]
    assert view["own_key_configured"] is False
    assert view["key_source"] == "inherited"
    assert view["key_status"] == "inherited"
    env.clock.advance(1)
    drain(env)
    acoustid_calls = [c for c in transport.calls if c["url"] == "https://api.acoustid.org/v2/lookup"]
    assert len(acoustid_calls) == 2
    assert acoustid_calls[1]["headers"]["Acoustid-User-Key"] == "shared-global-key"
    updated = rows(env, "SELECT * FROM tracks WHERE id=?", (track["id"],))[0]
    assert updated["artist"] == "OwnKeyArtist"
    assert updated["custom_cover_path"]


def test_acoustid_429_retry_after_preserves_settings_and_recovers(env, admin):
    transport = FakeTransport()
    transport.add(
        "GET",
        "https://musicbrainz.org/ws/2/recording?query=",
        json_response({"recordings": []}),
    )
    transport.add(
        "POST",
        "https://api.acoustid.org/v2/lookup",
        HttpResponse(429, {"retry-after": "30"}, b""),
    )
    configure_enrichment(
        env,
        transport,
        app_key="fake-app",
        user_key="fake-user",
        fpcalc=lambda path, binary: ("FP_429", 1.0),
    )
    env.app.state.settings = env.app.state.enrichment.settings
    # Saved station toggles must survive provider 429 without mutation.
    saved = env.client.put(
        "/api/admin/enrichment/settings",
        json={
            "auto_enabled": True,
            "audio_recognition_enabled": True,
            "inherit_user_key": True,
        },
    )
    assert saved.status_code == 200, saved.text

    def user_settings_snapshot():
        all_rows = rows(env, "SELECT key, value FROM settings ORDER BY key")
        return [
            row
            for row in all_rows
            if str(row["key"]).startswith("enrichment_")
            or str(row["key"]) == "_platform_enrichment_config"
        ]

    snapshot_before = user_settings_snapshot()
    manager = env.app.state.enrichment
    manager.transport = transport
    manager.fpcalc_runner = lambda path, binary: ("FP_429", 1.0)
    track = upload(env, "rate429", title="RateSong", artist=None, cover=False)
    assert manager.tick() is True
    job = rows(env, "SELECT * FROM enrichment_jobs WHERE track_id=?", (track["id"],))[0]
    assert job["state"] == "queued"
    assert job["attempts"] == 1
    assert job["error_code"] == "provider_rate_limited"
    assert job["error_class"] == "transient"
    assert job["next_run_at"] and job["next_run_at"] >= "2026-11-23T09:00:30"
    assert user_settings_snapshot() == snapshot_before
    status = env.client.get("/api/admin/enrichment/status").json()
    assert status["providers"]["acoustid"]["state"] == "rate_limited"
    assert status["providers"]["acoustid"]["category"] == "transient"
    calls_after = len(transport.calls)
    env.clock.advance(5)
    assert manager.tick() is False
    assert len(transport.calls) == calls_after
    # Provider recovers after backoff and the same saved settings work again.
    transport.routes[1] = (
        "POST",
        "https://api.acoustid.org/v2/lookup",
        json_response(
            {
                "status": "ok",
                "results": [
                    {
                        "score": 0.96,
                        "recordings": [
                            {
                                "id": "rec-429-ok",
                                "title": "RateSong",
                                "duration": 1.0,
                                "artists": [{"name": "RateArtist"}],
                                "releases": [{"id": "rel-429"}],
                            }
                        ],
                    }
                ],
            }
        ),
    )
    transport.add(
        "GET",
        "https://musicbrainz.org/ws/2/recording/rec-429-ok",
        json_response(
            mb_recording(
                rec_id="rec-429-ok",
                title="RateSong",
                artist="RateArtist",
                length_ms=1000,
                releases=[
                    {
                        "id": "rel-429",
                        "title": "Rate Album",
                        "date": "2024-01-01",
                        "release-group": {"id": "rg-429"},
                    }
                ],
            )
        ),
    )
    transport.add(
        "GET",
        "https://coverartarchive.org/release/rel-429/front-500",
        HttpResponse(200, {"content-type": "image/jpeg"}, jpeg_bytes()),
    )
    env.clock.advance(31)
    drain(env)
    updated = rows(env, "SELECT * FROM tracks WHERE id=?", (track["id"],))[0]
    assert updated["artist"] == "RateArtist"
    assert updated["custom_cover_path"]
    assert user_settings_snapshot() == snapshot_before
    status = env.client.get("/api/admin/enrichment/status").json()
    assert status["providers"]["acoustid"]["state"] == "ok"
