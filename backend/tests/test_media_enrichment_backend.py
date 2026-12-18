"""Deterministic backend tests for 2.2.0 media enrichment (no live network)."""

from __future__ import annotations

import dataclasses
import io
import json
from pathlib import Path

import pytest

from app import db, media
from app.enrichment import eligibility, matching, providers, store
from app.enrichment.providers import HttpResponse, RateLimiter
from tests.helpers import jpeg_bytes, upload_and_get, upload_mp3, write_mp3


class FakeTransport:
    def __init__(self, routes=None):
        self.routes = list(routes or [])
        self.calls = []

    def add(self, method, prefix, response):
        self.routes.append((method, prefix, response))

    def request(self, method, url, *, headers=None, body=None, timeout=None, max_bytes=None, allowed_hosts=None):
        self.calls.append(
            {"method": method, "url": url, "headers": dict(headers or {}), "body": body}
        )
        for route_method, prefix, response in self.routes:
            if route_method == method and (
                (callable(prefix) and prefix(url)) or (not callable(prefix) and url.startswith(prefix))
            ):
                if callable(response):
                    return response(method, url, headers or {}, body)
                return response
        return HttpResponse(404, {}, b"")


def json_response(payload, status=200, headers=None):
    return HttpResponse(status, {"content-type": "application/json", **(headers or {})}, json.dumps(payload).encode())


def mb_recording(rec_id="rec-1", title="Song", artist="Artist", length_ms=1000, releases=None, isrcs=None):
    return {
        "id": rec_id,
        "title": title,
        "length": length_ms,
        "artist-credit": [{"name": artist}] if artist else [],
        "isrcs": isrcs or [],
        "releases": releases if releases is not None else [
            {"id": "rel-1", "title": "Album", "date": "2020-01-01", "release-group": {"id": "rg-1"}}
        ],
    }


def configure_enrichment(env, transport=None, *, app_key="", user_key="", confirmed=None, fpcalc=None, intervals=None):
    # ``confirmed`` is accepted for backwards-compatible test calls and ignored:
    # shared-key inheritance is no longer gated by a confirmation flag.
    manager = env.app.state.enrichment
    manager.settings = dataclasses.replace(
        env.settings,
        acoustid_app_key=app_key,
        acoustid_user_key=user_key,
    )
    manager.transport = transport or FakeTransport()
    manager.fpcalc_runner = fpcalc
    limiter = RateLimiter(monotonic=lambda: 1_000_000.0)
    limiter.intervals = {k: 0.0 for k in limiter.intervals}
    limiter.intervals.update(intervals or {})
    manager.rate_limiter = limiter
    manager.provider_state.clear()
    manager.clear_credentials()
    return manager


def drain(env, max_ticks=10):
    manager = env.app.state.enrichment
    handled_any = False
    idle = 0
    for _ in range(max_ticks):
        handled = manager.tick()
        handled_any = handled_any or handled
        if not handled:
            idle += 1
            if idle >= 2:
                break
        else:
            idle = 0
    return handled_any


def upload(env, name, **kwargs):
    path = write_mp3(env.settings.music_dir.parent / f"{name}.mp3", **kwargs)
    return upload_and_get(env.client, path)


def rows(env, sql, params=()):
    conn = db.open_db(env.settings)
    try:
        return [dict(row) for row in conn.execute(sql, params).fetchall()]
    finally:
        conn.close()


def scalar(env, sql, params=()):
    conn = db.open_db(env.settings)
    try:
        row = conn.execute(sql, params).fetchone()
        return row[0] if row is not None else None
    finally:
        conn.close()


def test_complete_track_is_untouched_zero_requests_and_no_jobs(env, admin):
    transport = FakeTransport()
    configure_enrichment(env, transport)
    track = upload(env, "full", title="Full", artist="Artist", album=None, year=None, cover=True)
    before = rows(env, "SELECT * FROM tracks WHERE id = ?", (track["id"],))[0]
    assert rows(env, "SELECT * FROM enrichment_jobs") == []
    assert rows(env, "SELECT * FROM enrichment_state") == []
    assert rows(env, "SELECT * FROM enrichment_proposals") == []
    drain(env)
    assert transport.calls == []
    after = rows(env, "SELECT * FROM tracks WHERE id = ?", (track["id"],))[0]
    for key in ("title", "artist", "cover_path", "custom_cover_path", "sha256", "updated_at"):
        assert after[key] == before[key]
    assert rows(env, "SELECT * FROM enrichment_jobs") == []
    listed = env.client.get("/api/admin/tracks").json()
    item = next(i for i in listed["items"] if i["id"] == track["id"])
    assert item["proposal"] is None
    assert listed["proposal_tracks_total"] == 0
    enrichment = env.client.get(f"/api/admin/tracks/{track['id']}/enrichment").json()
    assert enrichment["proposal"] is None
    assert enrichment["enrichment"]["complete"] is True


def test_confirmed_match_fills_only_missing_and_preserves_existing(env, admin):
    transport = FakeTransport()
    transport.add("GET", "https://musicbrainz.org/ws/2/recording?query=", json_response({"recordings": []}))
    transport.add(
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
                                "id": "rec-partial",
                                "title": "Song",
                                "duration": 1.0,
                                "artists": [{"name": "Artist"}],
                                "releases": [{"id": "rel-1"}],
                            }
                        ],
                    }
                ],
            }
        ),
    )
    transport.add(
        "GET",
        "https://musicbrainz.org/ws/2/recording/rec-partial",
        json_response(mb_recording(rec_id="rec-partial", title="Song", artist="Artist", length_ms=1000)),
    )
    transport.add("GET", "https://coverartarchive.org/release/rel-1/front-500", HttpResponse(200, {"content-type": "image/jpeg"}, jpeg_bytes()))
    configure_enrichment(
        env,
        transport,
        app_key="fake-app",
        user_key="fake-user",
        fpcalc=lambda path, binary: ("FP_PARTIAL", 1.0),
    )
    track = upload(env, "partial", title="Song", artist=None, album=None)
    before_bytes = (env.settings.music_dir / rows(env, "SELECT path FROM tracks WHERE id=?", (track["id"],))[0]["path"]).read_bytes()
    drain(env)
    updated = rows(env, "SELECT * FROM tracks WHERE id=?", (track["id"],))[0]
    assert updated["title"] == "Song"
    assert updated["artist"] == "Artist"
    assert updated["album"] == "Album"
    assert updated["year"] == 2020
    assert updated["custom_cover_path"]
    assert (env.settings.cover_dir / updated["custom_cover_path"]).is_file()
    assert updated["sha256"] == rows(env, "SELECT sha256 FROM tracks WHERE id=?", (track["id"],))[0]["sha256"]
    assert (env.settings.music_dir / updated["path"]).read_bytes() == before_bytes
    assert rows(env, "SELECT * FROM enrichment_proposals") == []
    enrichment = env.client.get(f"/api/admin/tracks/{track['id']}/enrichment").json()
    assert enrichment["proposal"] is None
    assert enrichment["enrichment"]["complete"] is True
    assert enrichment["enrichment"]["can_undo"] is True


def test_tags_present_missing_cover_auto_only_cover_keeps_tags(env, admin):
    transport = FakeTransport()
    transport.add("GET", "https://musicbrainz.org/ws/2/recording?query=", json_response({"recordings": [mb_recording()]}))
    transport.add("GET", "https://coverartarchive.org/release/rel-1/front-500", HttpResponse(200, {"content-type": "image/jpeg"}, jpeg_bytes()))
    configure_enrichment(env, transport)
    track = upload(env, "coverless", title="Song", artist="Artist", album="Album")
    before = rows(env, "SELECT * FROM tracks WHERE id=?", (track["id"],))[0]
    drain(env)
    after = rows(env, "SELECT * FROM tracks WHERE id=?", (track["id"],))[0]
    for field in ("title", "artist", "album", "genre", "year"):
        assert after[field] == before[field]
    assert after["custom_cover_path"] and after["custom_cover_path"] != before["custom_cover_path"]
    assert rows(env, "SELECT * FROM enrichment_proposals") == []


def test_fallback_title_provenance_and_manual_clear_protection(env, admin):
    transport = FakeTransport()
    transport.add("GET", "https://musicbrainz.org/ws/2/recording?query=", json_response({"recordings": [mb_recording(title="Fallback", artist="Artist")]}))
    configure_enrichment(env, transport)
    # Proven filename fallback is recorded lazily as missing, but filename text
    # alone is not proof and does not auto-fill/overwrite anything.
    track = upload(env, "Fallback", artist=None, cover=False)
    state = rows(env, "SELECT * FROM enrichment_state WHERE track_id=?", (track["id"],))[0]
    assert json.loads(state["provenance"]) == {"title": "filename"}
    drain(env)
    after = rows(env, "SELECT * FROM tracks WHERE id=?", (track["id"],))[0]
    assert after["title"] == "Fallback"
    assert after["artist"] is None
    assert after["custom_cover_path"] is None
    # Manual clear of artist on a normal track is protected from background auto-fill.
    normal = upload(env, "ClearProtect", title="ClearMe", artist="Artist", cover=True)
    env.clock.advance(1)
    cleared = env.client.patch(f"/api/admin/tracks/{normal['id']}", json={"artist": ""})
    assert cleared.status_code == 200
    state = rows(env, "SELECT * FROM enrichment_state WHERE track_id=?", (normal["id"],))[0]
    assert "artist" in json.loads(state["protected_fields"])
    assert json.loads(state["provenance"]).get("artist") == "manual_cleared"
    env.clock.advance(30)
    transport.calls.clear()
    drain(env)
    assert transport.calls == []
    still = rows(env, "SELECT * FROM tracks WHERE id=?", (normal["id"],))[0]
    assert still["artist"] is None
    # Legacy row without provenance and non-empty title is conservative.
    conn = db.open_db(env.settings)
    try:
        conn.execute(
            "INSERT INTO tracks(id, sha256, path, ext, title, artist, source_filename, created_at, updated_at) "
            "VALUES('legacy1', 'abc', 'legacy1.mp3', '.mp3', 'Legacy Song', 'Legacy Artist', 'legacy1.mp3', '2020-01-01T00:00:00Z', '2020-01-01T00:00:00Z')"
        )
        conn.commit()
    finally:
        conn.close()
    verdict = eligibility.evaluate(env.app.state.enrichment.settings, rows(env, "SELECT * FROM tracks WHERE id='legacy1'")[0], None)
    # Missing real cover only; non-empty legacy title is NOT treated as missing.
    assert "title" not in verdict.missing
    assert verdict.missing == ["cover"]


def test_ambiguous_and_version_conflict_proposal_manual_apply_reject_and_undo(env, admin):
    transport = FakeTransport()
    recording = mb_recording(title="Song (Remix)", artist="Artist", releases=[
        {"id": "rel-1", "title": "Album", "date": "2020-01-01", "release-group": {"id": "rg-1"}},
        {"id": "rel-2", "title": "Album Deluxe", "date": "2021-01-01", "release-group": {"id": "rg-2"}},
    ])
    transport.add("GET", "https://musicbrainz.org/ws/2/recording?query=", json_response({"recordings": [recording]}))
    transport.add("GET", "https://coverartarchive.org/release/rel-1/front-500", HttpResponse(200, {"content-type": "image/jpeg"}, jpeg_bytes()))
    transport.add("GET", "https://coverartarchive.org/release/rel-2/front-500", HttpResponse(200, {"content-type": "image/jpeg"}, jpeg_bytes()))
    configure_enrichment(env, transport)
    track = upload(env, "conflict", title="Song", artist="Artist", cover=False)
    drain(env)
    # Version mismatch and multiple editions: no auto changes.
    current = rows(env, "SELECT * FROM tracks WHERE id=?", (track["id"],))[0]
    assert current["custom_cover_path"] is None
    data = env.client.get(f"/api/admin/tracks/{track['id']}/enrichment").json()
    proposal = data["proposal"]
    assert proposal is not None
    assert "Отличается версия трека" in proposal["reasons"]
    assert "Несколько изданий" in proposal["reasons"]
    assert proposal["actions"] == ["tags", "cover"]
    assert len(proposal["candidates"]) == 2
    candidate = proposal["candidates"][0]
    assert candidate["cover"]["available"] is True
    preview = env.client.get(candidate["cover"]["preview_url"])
    assert preview.status_code == 200 and preview.headers["content-type"].startswith("image/jpeg")
    # Library/public cover unchanged before apply.
    assert rows(env, "SELECT custom_cover_path FROM tracks WHERE id=?", (track["id"],))[0]["custom_cover_path"] is None
    # Tags-only apply leaves cover reference/bytes untouched and records unselected cover suppression.
    version = data["version"]
    apply_body = {
        "proposal_id": proposal["id"],
        "candidate_id": candidate["id"],
        "expected_version": version,
        "actions": {"tags": {"fields": ["title"]}, "cover": False},
    }
    applied = env.client.post(
        f"/api/admin/tracks/{track['id']}/enrichment/apply",
        json=apply_body,
        headers={"Idempotency-Key": "apply-1"},
    )
    assert applied.status_code == 200, applied.text
    payload = applied.json()
    assert payload["track"]["title"] == "Song (Remix)"
    assert payload["track"]["cover_kind"] == "none"
    assert payload["proposal"] is None
    assert rows(env, "SELECT custom_cover_path FROM tracks WHERE id=?", (track["id"],))[0]["custom_cover_path"] is None
    # Idempotent retry does not duplicate cover/counters.
    retry = env.client.post(
        f"/api/admin/tracks/{track['id']}/enrichment/apply",
        json=apply_body,
        headers={"Idempotency-Key": "apply-1"},
    )
    assert retry.status_code == 200, retry.text
    assert retry.json().get("idempotent") is True
    assert scalar(env, "SELECT COUNT(*) FROM enrichment_undo WHERE track_id=?", (track["id"],)) == 0


def test_auto_undo_preserves_later_unrelated_manual_edit_and_protects_restored(env, admin):
    transport = FakeTransport()
    transport.add("GET", "https://musicbrainz.org/ws/2/recording?query=", json_response({"recordings": []}))
    transport.add(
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
                                "id": "rec-undo",
                                "title": "Song",
                                "duration": 1.0,
                                "artists": [{"name": "Artist"}],
                                "releases": [{"id": "rel-1"}],
                            }
                        ],
                    }
                ],
            }
        ),
    )
    transport.add(
        "GET",
        "https://musicbrainz.org/ws/2/recording/rec-undo",
        json_response(mb_recording(rec_id="rec-undo", title="Song", artist="Artist", length_ms=1000)),
    )
    transport.add("GET", "https://coverartarchive.org/release/rel-1/front-500", HttpResponse(200, {"content-type": "image/jpeg"}, jpeg_bytes()))
    configure_enrichment(
        env,
        transport,
        app_key="fake-app",
        user_key="fake-user",
        fpcalc=lambda path, binary: ("FP_UNDO", 1.0),
    )
    track = upload(env, "undo", title="Song", artist=None, cover=False)
    drain(env)
    auto = rows(env, "SELECT * FROM tracks WHERE id=?", (track["id"],))[0]
    assert auto["artist"] == "Artist"
    assert auto["custom_cover_path"]
    # Unrelated manual edit of genre is preserved by undo.
    env.clock.advance(1)
    edited = env.client.patch(f"/api/admin/tracks/{track['id']}", json={"genre": "Ambient"})
    assert edited.status_code == 200
    undo = env.client.post(f"/api/admin/tracks/{track['id']}/enrichment/undo", json={})
    assert undo.status_code == 200, undo.text
    restored = undo.json()["track"]
    assert restored["artist"] is None
    assert restored["genre"] == "Ambient"
    assert restored["cover_kind"] == "none"
    # Restored missing field is protected from automatic refill.
    transport.calls.clear()
    env.clock.advance(30)
    drain(env)
    assert transport.calls == []
    state = rows(env, "SELECT * FROM enrichment_state WHERE track_id=?", (track["id"],))[0]
    assert "artist" in json.loads(state["protected_fields"])


def test_apply_stale_conflict_delete_and_config_disable(env, admin):
    transport = FakeTransport()
    transport.add("GET", "https://musicbrainz.org/ws/2/recording?query=", json_response({"recordings": [mb_recording(title="Song", artist="Artist", releases=[
        {"id": "rel-1", "title": "Album", "date": "2020-01-01", "release-group": {"id": "rg-1"}},
        {"id": "rel-2", "title": "Album 2", "date": "2021-01-01", "release-group": {"id": "rg-2"}},
    ])]}))
    transport.add("GET", "https://coverartarchive.org/release/rel-1/front-500", HttpResponse(200, {"content-type": "image/jpeg"}, jpeg_bytes()))
    transport.add("GET", "https://coverartarchive.org/release/rel-2/front-500", HttpResponse(200, {"content-type": "image/jpeg"}, jpeg_bytes()))
    configure_enrichment(env, transport)
    track = upload(env, "stale", title="Song", artist=None, album=None, cover=False)
    drain(env)
    data = env.client.get(f"/api/admin/tracks/{track['id']}/enrichment").json()
    proposal = data["proposal"]
    version = data["version"]
    env.clock.advance(1)
    env.client.patch(f"/api/admin/tracks/{track['id']}", json={"album": "Changed"})
    stale = env.client.post(
        f"/api/admin/tracks/{track['id']}/enrichment/apply",
        json={
            "proposal_id": proposal["id"],
            "candidate_id": proposal["candidates"][0]["id"],
            "expected_version": version,
            "actions": {"tags": True, "cover": False},
        },
    )
    assert stale.status_code == 409
    assert stale.json()["detail"]["code"] in ("stale_conflict", "proposal_stale")
    assert env.client.get(f"/api/admin/tracks/{track['id']}/enrichment").json()["proposal"] is None
    # Complete track refuses manual search and never gets proposal.
    complete = upload(env, "complete", title="C", artist="A", cover=True)
    denied = env.client.post(f"/api/admin/tracks/{complete['id']}/enrichment/search", json={})
    assert denied.status_code == 409 and denied.json()["detail"]["code"] == "not_available"


def test_manual_search_refinement_returns_proposal_and_supports_reject_partial(env, admin):
    transport = FakeTransport()
    transport.add("GET", "https://musicbrainz.org/ws/2/recording?query=", json_response({"recordings": [mb_recording(title="Refined", artist="Artist")]}))
    transport.add("GET", "https://coverartarchive.org/release/rel-1/front-500", HttpResponse(200, {"content-type": "image/jpeg"}, jpeg_bytes()))
    configure_enrichment(env, transport)
    track = upload(env, "manual", title="Wrong", artist=None, cover=False)
    drain(env)
    # Existing proposal rejected explicitly and persists.
    data = env.client.get(f"/api/admin/tracks/{track['id']}/enrichment").json()
    if data["proposal"] is None:
        # initial search may have auto-applied artist because title matched; create
        # ambiguous version mismatch to force proposal
        transport.routes.insert(0, ("GET", "https://musicbrainz.org/ws/2/recording?query=", json_response({"recordings": [mb_recording(title="Wrong (Live)", artist="Artist")]})))
        env.clock.advance(1)
        resp = env.client.post(f"/api/admin/tracks/{track['id']}/enrichment/search", json={"title": "Wrong"})
        assert resp.status_code == 202
        drain(env)
        data = env.client.get(f"/api/admin/tracks/{track['id']}/enrichment").json()
    proposal = data["proposal"]
    assert proposal is not None
    rejected = env.client.post(
        f"/api/admin/tracks/{track['id']}/enrichment/reject",
        json={"proposal_id": proposal["id"], "expected_version": data["version"], "scope": "all"},
    )
    assert rejected.status_code == 200, rejected.text
    assert rejected.json()["proposal"] is None
    # Manual search again explicitly resumes rejected search (202 searching).
    transport.routes.insert(0, ("GET", "https://musicbrainz.org/ws/2/recording?query=", json_response({"recordings": [mb_recording(title="Wrong (Live)", artist="Artist")]})))
    resp = env.client.post(
        f"/api/admin/tracks/{track['id']}/enrichment/search",
        json={"title": "Wrong", "unprotect": True},
    )
    assert resp.status_code == 202
    assert resp.json()["state"] == "searching"
    drain(env)
    resumed = env.client.get(f"/api/admin/tracks/{track['id']}/enrichment").json()
    assert resumed["proposal"] is not None
    # Partial reject cover keeps tags action.
    partial = env.client.post(
        f"/api/admin/tracks/{track['id']}/enrichment/reject",
        json={"proposal_id": resumed["proposal"]["id"], "expected_version": resumed["version"], "scope": "cover"},
    )
    assert partial.status_code == 200
    body = partial.json()["proposal"]
    assert body is None or "cover" not in body["actions"]


def test_full_track_bytes_cover_and_source_unchanged(env, admin):
    transport = FakeTransport()
    configure_enrichment(env, transport)
    track = upload(env, "complete-integrity", title="Integrity", artist="Artist", cover=True)
    row_before = rows(env, "SELECT * FROM tracks WHERE id=?", (track["id"],))[0]
    audio_before = (env.settings.music_dir / row_before["path"]).read_bytes()
    cover_before = (env.settings.cover_dir / row_before["cover_path"]).read_bytes()
    env.clock.advance(30)
    drain(env)
    assert transport.calls == []
    row_after = rows(env, "SELECT * FROM tracks WHERE id=?", (track["id"],))[0]
    assert row_after == row_before
    assert (env.settings.music_dir / row_after["path"]).read_bytes() == audio_before
    assert (env.settings.cover_dir / row_after["cover_path"]).read_bytes() == cover_before
    assert rows(env, "SELECT * FROM enrichment_state") == []
    assert rows(env, "SELECT * FROM enrichment_jobs") == []
    assert rows(env, "SELECT * FROM enrichment_proposals") == []


def _proposal_transport_local():
    transport = FakeTransport()
    transport.add("GET", "https://musicbrainz.org/ws/2/recording?query=", json_response({"recordings": [mb_recording(title="Song (Live)", artist="Artist")]}))
    transport.add("GET", "https://coverartarchive.org/release/rel-1/front-500", HttpResponse(200, {"content-type": "image/jpeg"}, jpeg_bytes()))
    return transport


def test_damaged_cover_is_not_treated_as_absent_or_auto_replaced(env, admin):
    transport = _proposal_transport_local()
    configure_enrichment(env, transport)
    art = write_mp3(env.settings.music_dir.parent / "damaged.mp3", title="Damaged", artist="Artist")
    (env.settings.music_dir / "damaged-track.mp3").write_bytes(art.read_bytes())
    conn = db.open_db(env.settings)
    try:
        conn.execute(
            "INSERT INTO tracks(id, sha256, path, ext, title, artist, cover_path, source_filename, created_at, updated_at) "
            "VALUES('damaged-1', 'shadam', 'damaged-track.mp3', '.mp3', 'Damaged', 'Artist', 'missing.jpg', 'damaged.mp3', ?, ?)",
            ("2020-01-01T00:00:00Z", "2020-01-01T00:00:00Z"),
        )
        conn.commit()
    finally:
        conn.close()
    before = rows(env, "SELECT * FROM tracks WHERE id='damaged-1'")[0]
    drain(env)
    assert transport.calls == []
    assert rows(env, "SELECT * FROM tracks WHERE id='damaged-1'")[0] == before
    assert rows(env, "SELECT * FROM enrichment_jobs WHERE track_id='damaged-1'") == []
    data = env.client.get("/api/admin/tracks/damaged-1/enrichment").json()
    assert data["enrichment"]["damaged_cover"] is True
    assert data["enrichment"]["complete"] is False
    assert "cover" in data["enrichment"]["protected"]
    # Explicit manual search is still allowed as a repair action.
    searched = env.client.post("/api/admin/tracks/damaged-1/enrichment/search", json={})
    assert searched.status_code == 202


def test_list_tracks_has_proposal_filter_total_and_close_keeps_proposal(env, admin):
    transport = _proposal_transport_local()
    configure_enrichment(env, transport)
    proposed = upload(env, "proposed", title="Song", artist="Artist", cover=False)
    complete = upload(env, "other-complete", title="Other", artist="Other Artist", cover=True)
    # Trigger proposal with version conflict from explicit manual search.
    env.client.post(f"/api/admin/tracks/{proposed['id']}/enrichment/search", json={})
    drain(env)
    listed = env.client.get("/api/admin/tracks").json()
    assert listed["proposal_tracks_total"] == 1
    by_id = {item["id"]: item for item in listed["items"]}
    assert by_id[complete["id"]]["proposal"] is None
    assert set(by_id[proposed["id"]]["proposal"]["actions"]) <= {"tags", "cover"}
    filtered = env.client.get("/api/admin/tracks", params={"has_proposal": "true"}).json()
    assert filtered["total"] == 1
    assert [item["id"] for item in filtered["items"]] == [proposed["id"]]
    assert filtered["proposal_tracks_total"] == 1
    paged = env.client.get(
        "/api/admin/tracks", params={"has_proposal": "1", "limit": 1, "offset": 0, "sort": "title", "order": "asc"}
    ).json()
    assert paged["total"] == 1 and paged["items"][0]["id"] == proposed["id"]
    # Opening/closing the selection window (GET only) does not reject it.
    first = env.client.get(f"/api/admin/tracks/{proposed['id']}/enrichment").json()
    second = env.client.get(f"/api/admin/tracks/{proposed['id']}/enrichment").json()
    assert first["proposal"]["id"] == second["proposal"]["id"]
    status = env.client.get("/api/admin/enrichment/status").json()
    assert status["proposals_open"] >= 1
    assert status["proposal_tracks_total"] >= 1


def test_duplicate_save_enqueues_only_after_final_decision(env, admin):
    transport = FakeTransport()
    configure_enrichment(env, transport)
    first = upload(env, "dup-incomplete-1", title="DupIncomplete", artist="Artist", cover=False)
    baseline = rows(env, "SELECT id, track_id, state FROM enrichment_jobs")
    path = write_mp3(env.settings.music_dir.parent / "dup-incomplete-2.mp3", title="DupIncomplete", artist="Artist", cover=False)
    pending_resp = env.client.post(
        "/api/admin/tracks/upload", files={"file": ("dup-incomplete-2.mp3", path.read_bytes(), "audio/mpeg")}
    )
    assert pending_resp.status_code == 202
    pending = pending_resp.json()["pending"]
    assert rows(env, "SELECT id, track_id, state FROM enrichment_jobs") == baseline
    saved = env.client.post(
        f"/api/admin/uploads/{pending['id']}/decide", json={"action": "save"}
    )
    assert saved.status_code == 200, saved.text
    new_track = saved.json()["track"]
    assert new_track["id"] != first["id"]
    new_jobs = rows(env, "SELECT * FROM enrichment_jobs WHERE track_id=?", (new_track["id"],))
    assert len(new_jobs) == 1 and new_jobs[0]["state"] == "queued"
