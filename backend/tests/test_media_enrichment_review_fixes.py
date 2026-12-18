"""Regression tests for independent review findings on enrichment backend."""

from __future__ import annotations

import dataclasses
import json
import re
import sqlite3
import urllib.parse
from datetime import timedelta
from pathlib import Path

import pytest

from app import db, media
from app.config import Settings
from app.enrichment import eligibility, matching, providers, service, store
from app.enrichment import worker as worker_module
from app.enrichment.matching import TrackInfo
from app.enrichment.providers import HttpResponse
from tests.helpers import jpeg_bytes, upload_and_get, write_mp3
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


def _query_title(url: str, default: str = "Song") -> str:
    parsed = urllib.parse.urlsplit(url)
    values = urllib.parse.parse_qs(parsed.query).get("query", [])
    if values:
        found = re.search(r'recording:"([^"]+)"', values[0])
        if found:
            return found.group(1)
    return default


def _settings_for_provider(tmp_path: Path) -> Settings:
    return Settings(
        db_path=tmp_path / "app.db",
        music_dir=tmp_path / "music",
        cover_dir=tmp_path / "covers",
        engine_dir=tmp_path / "run",
        engine_queue_file=tmp_path / "run" / "q",
        engine_socket=tmp_path / "run" / "s",
        queue_link_dir=tmp_path / "run" / "queue",
        encoder_file=tmp_path / "e",
        station_file=tmp_path / "st",
        internal_token="x",
        public_base_url="https://radio.test",
        public_origins=("https://radio.test",),
        backend_url="http://127.0.0.1",
        icecast_stats_url="http://127.0.0.1",
        icecast_admin_user="a",
        icecast_admin_password="b",
        secure_cookies=False,
        scheduler_tick=1,
        frontend_dist=tmp_path / "f",
        log_dir=tmp_path / "l",
        min_free_bytes=0,
        scheduler_enabled=False,
        lfdr_api_url="",
    )


def _platform_manager(env, state: dict):
    manager = env.app.state.enrichment
    manager.settings = dataclasses.replace(
        env.settings,
        platform_mode=True,
        station_id="st_reviewfix001",
        platform_internal_token="",
        platform_base_url="",
        enrichment_credentials_ttl=30.0,
    )
    calls: list[str] = []

    def fetcher(config):
        calls.append(config.config_epoch)
        if state.get("error"):
            return {"error": "unavailable"}
        return {
            "ok": True,
            "config_epoch": state["epoch"],
            "app_key": state.get("app_key", "app-fake"),
            "user_key": state.get("user_key", ""),
            "key_source": state.get("key_source", "none"),
            "global_auto_enabled": state.get("global_auto_enabled", True),
            "global_audio_enabled": state.get("global_audio_enabled", True),
            "station_auto_enabled": state.get("station_auto_enabled", True),
            "station_audio_enabled": state.get("station_audio_enabled", True),
            "inherit_global": state.get("inherit_global", True),
            "inheritance_confirmed": state.get("inheritance_confirmed", True),
            "global_user_key_configured": state.get("global_user_key_configured", True),
            "own_key_configured": state.get("own_key_configured", False),
            "inheritance_effective": state.get("inheritance_effective", True),
            "app_key_configured": True,
            "audio_recognition_enabled": state.get("audio_recognition_enabled", True),
            "audio_available": state.get("audio_available", True),
        }

    manager.credentials_fetcher = fetcher
    manager.provider_state.clear()
    manager.clear_credentials()
    payload = {
        "config_epoch": state["epoch"],
        "station_auto_enabled": True,
        "station_audio_enabled": True,
        "station_inherit_key": True,
        "global_auto_enabled": state.get("global_auto_enabled", True),
        "global_audio_enabled": True,
        "inherit_global": state.get("inherit_global", True),
        "inheritance_confirmed": state.get("inheritance_confirmed", True),
        "global_user_key_configured": state.get("global_user_key_configured", True),
        "own_key_configured": False,
        "key_source": "none",
        "app_key_configured": True,
        "audio_available": True,
    }
    conn = db.open_db(env.settings)
    try:
        manager.apply_platform_payload(
            conn, payload, env.clock.now(), settings=manager.settings
        )
        conn.commit()
    finally:
        conn.close()
    return manager, calls


def test_credentials_cache_force_ttl_error_and_policy_disable_without_push(env, admin):
    state = {
        "epoch": "1:0",
        "error": False,
        "user_key": "key-one",
        "key_source": "inherited",
        "inheritance_effective": True,
    }
    manager, calls = _platform_manager(env, state)
    conn = db.open_db(env.settings)
    try:
        config1 = manager.resolve_config(conn, manager.settings)
        assert calls == ["1:0"]
        assert config1.user_key == "key-one" and config1.key_source == "inherited"
        config2 = manager.resolve_config(conn, manager.settings)
        assert calls == ["1:0"]  # cached within TTL
        state["user_key"] = "key-two"
        config3 = manager.resolve_config(conn, manager.settings, force_credentials=True)
        assert calls == ["1:0", "1:0"]
        assert config3.user_key == "key-two"
        # Transient errors are never cached indefinitely.
        state["error"] = True
        config4 = manager.resolve_config(conn, manager.settings, force_credentials=True)
        assert config4.credentials_error == "unavailable"
        assert config4.user_key == ""
        state["error"] = False
        state["user_key"] = "key-three"
        config5 = manager.resolve_config(conn, manager.settings)
        assert config5.user_key == "key-three"
        assert len(calls) == 4
        # Short TTL expires successful cache.
        env.clock.advance(31)
        state["user_key"] = "key-four"
        config6 = manager.resolve_config(conn, manager.settings)
        assert config6.user_key == "key-four"
        assert len(calls) == 5
        # Policy disable arriving only via credentials response (push missed).
        state.update(
            {
                "epoch": "2:0",
                "global_auto_enabled": False,
                "inherit_global": False,
                "inheritance_confirmed": False,
                "global_user_key_configured": False,
                "inheritance_effective": False,
                "user_key": "",
                "key_source": "none",
            }
        )
        config7 = manager.resolve_config(
            conn, manager.settings, force_credentials=True
        )
        assert config7.auto_enabled is False
        assert config7.user_key == "" and config7.key_source == "none"
        stored_epoch = scalar(
            env, "SELECT value FROM settings WHERE key='_platform_enrichment_config'"
        )
        assert json.loads(stored_epoch)["config_epoch"] == "2:0"
    finally:
        conn.close()


def test_platform_disable_immediate_without_push_and_recovery_after_outage(env, admin):
    state = {
        "epoch": "1:0",
        "error": False,
        "user_key": "inherited-key",
        "key_source": "inherited",
        "inheritance_effective": True,
    }
    manager, _calls = _platform_manager(env, state)
    handler_title = {"value": None}

    def mb_handler(method, url, headers, body):
        title = _query_title(url)
        handler_title["value"] = title
        return json_response(
            {"recordings": [mb_recording(title=title, artist="Artist")]}
        )

    transport = FakeTransport()
    transport.add("GET", "https://musicbrainz.org/ws/2/recording?query=", mb_handler)
    transport.add(
        "GET",
        "https://coverartarchive.org/release/rel-1/front-500",
        HttpResponse(200, {"content-type": "image/jpeg"}, jpeg_bytes()),
    )
    manager.transport = transport
    track = upload(env, "disable-now", title="DisableMe", artist=None, cover=False)
    # Global auto is disabled at the gateway, but effective-settings push was missed.
    state.update(
        {
            "epoch": "2:0",
            "global_auto_enabled": False,
            "inherit_global": False,
            "inheritance_confirmed": False,
            "global_user_key_configured": False,
            "inheritance_effective": False,
            "user_key": "",
            "key_source": "none",
        }
    )
    drain(env)
    job = rows(env, "SELECT * FROM enrichment_jobs WHERE track_id=?", (track["id"],))[0]
    assert job["state"] == "deferred"
    assert job["error_code"] == "auto_disabled"
    assert transport.calls == []
    assert rows(env, "SELECT * FROM tracks WHERE id=?", (track["id"],))[0]["artist"] is None

    # Temporary platform error must not stick forever; recover without epoch push.
    state.update(
        {
            "epoch": "3:0",
            "error": True,
            "global_auto_enabled": True,
            "inherit_global": True,
            "inheritance_confirmed": True,
            "global_user_key_configured": True,
            "inheritance_effective": True,
            "user_key": "inherited-key",
            "key_source": "inherited",
        }
    )
    recovering = upload(env, "recover-now", title="RecoverMe", artist="Artist", cover=False)
    drain(env)
    job2 = rows(env, "SELECT * FROM enrichment_jobs WHERE track_id=?", (recovering["id"],))[0]
    assert job2["state"] in ("queued", "deferred")
    assert job2["error_code"] == "credentials_unavailable"
    assert job2["state"] != "processing"
    assert transport.calls == []
    state["error"] = False
    env.clock.advance(10)
    drain(env)
    updated = rows(env, "SELECT * FROM tracks WHERE id=?", (recovering["id"],))[0]
    assert updated["artist"] == "Artist"
    assert updated["custom_cover_path"]
    recovered_job = rows(
        env, "SELECT * FROM enrichment_jobs WHERE track_id=?", (recovering["id"],)
    )[0]
    assert recovered_job["state"] in ("complete", "no_match")
    assert transport.calls


def test_fallback_filename_title_ignored_with_fingerprint_and_mb_detail(env, admin):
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
                                "id": "rec-real",
                                "title": "RealSong",
                                "artists": [{"name": "RealArtist"}],
                                "releaseids": ["rel-real"],
                            }
                        ],
                    }
                ],
            }
        ),
    )
    transport.add(
        "GET",
        "https://musicbrainz.org/ws/2/recording/rec-real",
        json_response(
            mb_recording(
                rec_id="rec-real",
                title="RealSong",
                artist="RealArtist",
                length_ms=1000,
                releases=[
                    {
                        "id": "rel-real",
                        "title": "Real Album",
                        "date": "2024-01-01",
                        "release-group": {"id": "rg-real"},
                    }
                ],
            )
        ),
    )
    transport.add(
        "GET",
        "https://coverartarchive.org/release/rel-real/front-500",
        HttpResponse(200, {"content-type": "image/jpeg"}, jpeg_bytes()),
    )
    configure_enrichment(
        env,
        transport,
        app_key="fake-app",
        user_key="fake-user",
        confirmed=True,
        fpcalc=lambda path, binary: ("FP", 1.0),
    )
    track = upload(env, "track01", title=None, artist=None, cover=False)
    assert track["title"] == "track01"
    drain(env)
    updated = rows(env, "SELECT * FROM tracks WHERE id=?", (track["id"],))[0]
    assert updated["title"] == "RealSong"
    assert updated["artist"] == "RealArtist"
    assert updated["custom_cover_path"]
    urls = [call["url"] for call in transport.calls]
    assert any("/ws/2/recording/rec-real" in url for url in urls)
    assert rows(env, "SELECT * FROM enrichment_proposals") == []
    state = rows(env, "SELECT * FROM enrichment_state WHERE track_id=?", (track["id"],))[0]
    assert json.loads(state["provenance"]).get("title") == "enrichment"


def test_fallback_filename_title_ignored_with_isrc_identifier(env, admin):
    from mutagen.id3 import ID3, TSRC

    transport = FakeTransport()
    transport.add(
        "GET",
        "https://musicbrainz.org/ws/2/recording?isrc=",
        json_response(
            {
                "recordings": [
                    mb_recording(
                        rec_id="rec-isrc-fb",
                        title="ISRC Title",
                        artist="ISRC Artist",
                        isrcs=["USABC1234567"],
                        releases=[
                            {
                                "id": "rel-isrc",
                                "title": "ISRC Album",
                                "date": "2024-01-01",
                                "release-group": {"id": "rg-isrc"},
                            }
                        ],
                    )
                ]
            }
        ),
    )
    transport.add(
        "GET",
        "https://coverartarchive.org/release/rel-isrc/front-500",
        HttpResponse(200, {"content-type": "image/jpeg"}, jpeg_bytes()),
    )
    configure_enrichment(env, transport)
    path = write_mp3(env.settings.music_dir.parent / "track02.mp3")
    tags = ID3(str(path))
    tags.add(TSRC(encoding=3, text=["USABC1234567"]))
    tags.save(str(path), v2_version=3)
    track = upload_and_get(env.client, path)
    assert track["title"] == "track02"
    drain(env)
    updated = rows(env, "SELECT * FROM tracks WHERE id=?", (track["id"],))[0]
    assert updated["title"] == "ISRC Title"
    assert updated["artist"] == "ISRC Artist"
    assert updated["custom_cover_path"]


def test_weak_acoustid_result_not_promoted_by_other_strong_result(env, admin):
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
                        "duration": 5.0,
                        "recordings": [
                            {
                                "id": "rec-strong",
                                "title": "Real Song (Live)",
                                "artists": [{"name": "Artist"}],
                                "releaseids": ["rel-strong"],
                            }
                        ],
                    },
                    {
                        "score": 0.20,
                        "duration": 1.0,
                        "recordings": [
                            {
                                "id": "rec-weak",
                                "title": "Real Song",
                                "artists": [{"name": "Artist"}],
                                "releaseids": ["rel-weak"],
                            }
                        ],
                    },
                ],
            }
        ),
    )
    transport.add(
        "GET",
        "https://musicbrainz.org/ws/2/recording/rec-strong",
        json_response(
            mb_recording(
                rec_id="rec-strong",
                title="Real Song (Live)",
                artist="Artist",
                length_ms=5000,
                releases=[
                    {
                        "id": "rel-strong",
                        "title": "Strong Album",
                        "date": "2020-01-01",
                        "release-group": {"id": "rg-strong"},
                    }
                ],
            )
        ),
    )
    transport.add(
        "GET",
        "https://musicbrainz.org/ws/2/recording/rec-weak",
        json_response(
            mb_recording(
                rec_id="rec-weak",
                title="Real Song",
                artist="Artist",
                length_ms=1000,
                releases=[
                    {
                        "id": "rel-weak",
                        "title": "Weak Album",
                        "date": "2020-01-01",
                        "release-group": {"id": "rg-weak"},
                    }
                ],
            )
        ),
    )
    configure_enrichment(
        env,
        transport,
        app_key="fake-app",
        user_key="fake-user",
        confirmed=True,
        fpcalc=lambda path, binary: ("FP", 1.0),
    )
    track = upload(env, "track03", title=None, artist=None, cover=False)
    drain(env)
    updated = rows(env, "SELECT * FROM tracks WHERE id=?", (track["id"],))[0]
    # Strong result has a duration conflict and weak result must not auto-confirm.
    assert updated["title"] == "track03"
    assert updated["artist"] is None
    assert updated["custom_cover_path"] is None
    assert rows(env, "SELECT COUNT(*) AS c FROM enrichment_undo WHERE track_id=?", (track["id"],))[0]["c"] == 0
    mb_details = [
        call["url"]
        for call in transport.calls
        if "/ws/2/recording/rec-" in call["url"]
    ]
    assert len(mb_details) == 1
    assert "rec-strong" in mb_details[0]
    assert all("rec-weak" not in url for url in mb_details)


def test_matching_per_recording_fingerprint_scores():
    track = TrackInfo(
        title="",
        artist="",
        album="",
        genre="",
        year=None,
        duration=100.0,
        title_missing=True,
    )
    strong = {
        "recording_mbid": "strong",
        "title": "Other (Live)",
        "artist": "A",
        "duration": 500.0,
        "score": 0.95,
        "releases": [{"release_mbid": "r1", "title": "X", "year": 2020}],
    }
    weak = {
        "recording_mbid": "weak",
        "title": "Real",
        "artist": "A",
        "duration": 100.0,
        "score": 0.2,
        "releases": [{"release_mbid": "r2", "title": "Y", "year": 2020}],
    }
    result = matching.match(
        track,
        [],
        fingerprint_recordings=[strong, weak],
        fingerprint_score=0.95,  # legacy aggregate must not promote weak entry
        fingerprint_duration=100.0,
    )
    assert not result.recording_confirmed


def test_release_only_ambiguity_does_not_run_fingerprint(env, admin):
    fp_called = {"count": 0}

    def fpcalc(path, binary):
        fp_called["count"] += 1
        return ("FP", 1.0)

    transport = FakeTransport()
    transport.add(
        "GET",
        "https://musicbrainz.org/ws/2/recording?query=",
        json_response(
            {
                "recordings": [
                    mb_recording(
                        title="ReleaseAmb",
                        artist="Artist",
                        releases=[
                            {
                                "id": "rel-1",
                                "title": "Album A",
                                "date": "2020-01-01",
                                "release-group": {"id": "rg-1"},
                            },
                            {
                                "id": "rel-2",
                                "title": "Album B",
                                "date": "2021-01-01",
                                "release-group": {"id": "rg-2"},
                            },
                        ],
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
    transport.add(
        "GET",
        "https://coverartarchive.org/release/rel-2/front-500",
        HttpResponse(200, {"content-type": "image/jpeg"}, jpeg_bytes()),
    )
    configure_enrichment(
        env,
        transport,
        app_key="fake-app",
        user_key="fake-user",
        confirmed=True,
        fpcalc=fpcalc,
    )
    track = upload(env, "release-amb", title="ReleaseAmb", artist="Artist", cover=False)
    drain(env)
    assert fp_called["count"] == 0
    assert all("acoustid" not in call["url"] for call in transport.calls)
    data = env.client.get(f"/api/admin/tracks/{track['id']}/enrichment").json()
    assert data["proposal"] is not None
    assert data["proposal"]["actions"] == ["cover"]
    assert rows(env, "SELECT * FROM tracks WHERE id=?", (track["id"],))[0]["custom_cover_path"] is None


def test_local_cover_reuse_requires_active_cover_release_provenance(env, admin):
    release_cover_enabled = {"value": True}

    def caa_handler(method, url, headers, body):
        if release_cover_enabled["value"]:
            return HttpResponse(200, {"content-type": "image/jpeg"}, jpeg_bytes())
        return HttpResponse(404, {}, b"")

    transport = FakeTransport()
    transport.add(
        "GET",
        "https://musicbrainz.org/ws/2/recording?query=",
        lambda method, url, headers, body: json_response(
            {
                "recordings": [
                    mb_recording(
                        title=_query_title(url),
                        artist="Artist",
                        releases=[
                            {
                                "id": "rel-shared",
                                "title": "Shared Album",
                                "date": "2020-01-01",
                                "release-group": {"id": "rg-shared"},
                            }
                        ],
                    )
                ]
            }
        ),
    )
    transport.add(
        "GET",
        "https://coverartarchive.org/release/rel-shared/front-500",
        caa_handler,
    )
    configure_enrichment(env, transport)
    first = upload(env, "provenance-a", title="SharedSong", artist="Artist", cover=False)
    drain(env)
    state1 = rows(env, "SELECT * FROM enrichment_state WHERE track_id=?", (first["id"],))[0]
    assert state1["last_release_mbid"] == "rel-shared"
    # Manual cover replacement invalidates release cover provenance.
    env.clock.advance(1)
    replaced = env.client.post(
        f"/api/admin/tracks/{first['id']}/cover",
        files={"file": ("new.jpg", jpeg_bytes((48, 48), (20, 30, 40)), "image/jpeg")},
    )
    assert replaced.status_code == 200, replaced.text
    state1 = rows(env, "SELECT * FROM enrichment_state WHERE track_id=?", (first["id"],))[0]
    assert state1["last_release_mbid"] is None
    # CAA 404 on a second track must NOT reuse first track's (manual) cover now.
    release_cover_enabled["value"] = False
    second = upload(env, "provenance-b", title="SharedSong2", artist="Artist", cover=False)
    drain(env)
    second_row = rows(env, "SELECT * FROM tracks WHERE id=?", (second["id"],))[0]
    assert second_row["custom_cover_path"] is None
    # Manual delete also keeps provenance cleared.
    env.clock.advance(1)
    deleted = env.client.delete(f"/api/admin/tracks/{first['id']}/cover")
    assert deleted.status_code == 200
    state1 = rows(env, "SELECT * FROM enrichment_state WHERE track_id=?", (first["id"],))[0]
    assert state1["last_release_mbid"] is None

    # Audio replacement also invalidates cover release provenance.
    release_cover_enabled["value"] = True
    transport_repl = FakeTransport()
    transport_repl.add(
        "GET",
        "https://musicbrainz.org/ws/2/recording?query=",
        lambda method, url, headers, body: json_response(
            {
                "recordings": [
                    mb_recording(
                        title=_query_title(url),
                        artist="Artist",
                        releases=[
                            {
                                "id": "rel-shared",
                                "title": "Shared Album",
                                "date": "2020-01-01",
                                "release-group": {"id": "rg-shared"},
                            }
                        ],
                    )
                ]
            }
        ),
    )
    transport_repl.add(
        "GET",
        "https://coverartarchive.org/release/rel-shared/front-500",
        caa_handler,
    )
    configure_enrichment(env, transport_repl)
    repl_track = upload(env, "provenance-repl", title="ReplaceProv", artist="Artist", cover=False)
    drain(env)
    state_repl = rows(env, "SELECT * FROM enrichment_state WHERE track_id=?", (repl_track["id"],))[0]
    assert state_repl["last_release_mbid"] == "rel-shared"
    conn = db.open_db(env.settings)
    try:
        store.on_track_replaced(
            conn, env.app.state.enrichment.settings, repl_track["id"], env.clock.now()
        )
        conn.commit()
    finally:
        conn.close()
    state_repl = rows(env, "SELECT * FROM enrichment_state WHERE track_id=?", (repl_track["id"],))[0]
    assert state_repl["last_release_mbid"] is None

    # Tags-only manual apply does not establish release cover provenance.
    release_cover_enabled["value"] = False
    transport2 = FakeTransport()
    transport2.add(
        "GET",
        "https://musicbrainz.org/ws/2/recording?query=",
        lambda method, url, headers, body: json_response(
            {
                "recordings": [
                    mb_recording(
                        title=f"{_query_title(url)} (Live)",
                        artist="Artist",
                        releases=[
                            {
                                "id": "rel-shared",
                                "title": "Shared Album",
                                "date": "2020-01-01",
                                "release-group": {"id": "rg-shared"},
                            }
                        ],
                    )
                ]
            }
        ),
    )
    transport2.add(
        "GET",
        "https://coverartarchive.org/release/rel-shared/front-500",
        caa_handler,
    )
    configure_enrichment(env, transport2)
    tag_track = upload(env, "provenance-tags", title="TagsOnly", artist="Artist", cover=True)
    env.client.patch(f"/api/admin/tracks/{tag_track['id']}", json={"artist": ""})
    env.clock.advance(1)
    assert env.client.post(
        f"/api/admin/tracks/{tag_track['id']}/enrichment/search", json={}
    ).status_code == 202
    drain(env)
    data = env.client.get(f"/api/admin/tracks/{tag_track['id']}/enrichment").json()
    proposal = data["proposal"]
    assert proposal is not None
    candidate = proposal["candidates"][0]
    applied = env.client.post(
        f"/api/admin/tracks/{tag_track['id']}/enrichment/apply",
        json={
            "proposal_id": proposal["id"],
            "candidate_id": candidate["id"],
            "expected_version": data["version"],
            "actions": {"tags": {"fields": ["title"]}},
        },
    )
    assert applied.status_code == 200, applied.text
    tag_state = rows(env, "SELECT * FROM enrichment_state WHERE track_id=?", (tag_track["id"],))[0]
    assert tag_state["last_release_mbid"] is None



def test_partial_tag_selection_suppresses_unselected_fields(env, admin):
    transport = FakeTransport()
    transport.add(
        "GET",
        "https://musicbrainz.org/ws/2/recording?query=",
        json_response(
            {
                "recordings": [
                    mb_recording(
                        title="PartialSong (Live)",
                        artist="Artist",
                        releases=[
                            {
                                "id": "rel-part",
                                "title": "Album",
                                "date": "2020-01-01",
                                "release-group": {"id": "rg-part"},
                            }
                        ],
                    )
                ]
            }
        ),
    )
    configure_enrichment(env, transport)
    track = upload(env, "partial-fields", title="PartialSong", artist=None, cover=True)
    drain(env)
    data = env.client.get(f"/api/admin/tracks/{track['id']}/enrichment").json()
    proposal = data["proposal"]
    assert proposal is not None
    assert "artist" in proposal["candidates"][0]["changes"]
    assert "title" in proposal["candidates"][0]["changes"]
    applied = env.client.post(
        f"/api/admin/tracks/{track['id']}/enrichment/apply",
        json={
            "proposal_id": proposal["id"],
            "candidate_id": proposal["candidates"][0]["id"],
            "expected_version": data["version"],
            "actions": {"tags": {"fields": ["title"]}},
        },
    )
    assert applied.status_code == 200, applied.text
    state = rows(env, "SELECT * FROM enrichment_state WHERE track_id=?", (track["id"],))[0]
    protected = set(json.loads(state["protected_fields"]))
    assert "artist" in protected
    assert state["processing"] == "rejected"
    env.clock.advance(30)
    transport.calls.clear()
    drain(env)
    assert transport.calls == []
    after = rows(env, "SELECT * FROM tracks WHERE id=?", (track["id"],))[0]
    assert after["title"] == "PartialSong (Live)"
    assert after["artist"] is None
    new_ver = data["version"]
    # No queued/processing auto job was started for the new input version.
    active = rows(
        env,
        "SELECT * FROM enrichment_jobs WHERE track_id=? AND state IN ('queued','leased','processing','staging')",
        (track["id"],),
    )
    assert active == []


def test_mb_auth_suppressed_without_disabling_acoustid_and_resumes_on_epoch(env, admin):
    auth_fail = {"value": True}
    transport = FakeTransport()

    def mb_handler(method, url, headers, body):
        if auth_fail["value"]:
            return HttpResponse(401, {}, b"")
        title = _query_title(url)
        return json_response(
            {"recordings": [mb_recording(title=title, artist="Artist")]}
        )

    transport.add("GET", "https://musicbrainz.org/ws/2/recording?query=", mb_handler)
    configure_enrichment(env, transport)
    first = upload(env, "mbauth-1", title="MBFail", artist="Artist", cover=False)
    drain(env)
    calls1 = len(transport.calls)
    assert calls1 == 1
    job1 = rows(env, "SELECT * FROM enrichment_jobs WHERE track_id=?", (first["id"],))[0]
    assert job1["state"] == "deferred"
    assert job1["error_class"] == "auth"
    manager = env.app.state.enrichment
    epoch = f"local:{scalar(env, 'SELECT value FROM settings WHERE key=?', ('_enrichment_local_epoch',)) or '0'}"
    assert manager.provider_unavailable_state("musicbrainz", epoch) is not None
    assert manager.provider_unavailable_state("acoustid", epoch) is None
    second = upload(env, "mbauth-2", title="MBFail2", artist="Artist", cover=False)
    drain(env)
    assert len(transport.calls) == calls1  # no second MB request
    job2 = rows(env, "SELECT * FROM enrichment_jobs WHERE track_id=?", (second["id"],))[0]
    assert job2["state"] == "deferred" and job2["error_class"] == "auth"
    # Config epoch change clears provider suppression and resumes.
    auth_fail["value"] = False
    changed = env.client.put(
        "/api/admin/enrichment/settings",
        json={"auto_enabled": True, "audio_recognition_enabled": True},
    )
    assert changed.status_code == 200
    env.clock.advance(1)
    drain(env)
    assert len(transport.calls) > calls1
    assert rows(env, "SELECT artist FROM tracks WHERE id=?", (second["id"],))[0]["artist"] == "Artist"
    job2_after = rows(env, "SELECT * FROM enrichment_jobs WHERE track_id=?", (second["id"],))[0]
    assert job2_after["state"] in ("no_match", "complete", "proposal")


def test_caa_auth_suppressed_without_disabling_mb_or_acoustid_and_resumes(env, admin):
    caa_fail = {"value": True}
    transport = FakeTransport()

    def mb_handler(method, url, headers, body):
        title = _query_title(url)
        return json_response(
            {
                "recordings": [
                    mb_recording(
                        title=title,
                        artist="Artist",
                        releases=[
                            {
                                "id": "rel-auth",
                                "title": "Album",
                                "date": "2020-01-01",
                                "release-group": {"id": "rg-auth"},
                            }
                        ],
                    )
                ]
            }
        )

    def caa_handler(method, url, headers, body):
        if caa_fail["value"]:
            return HttpResponse(403, {}, b"")
        return HttpResponse(200, {"content-type": "image/jpeg"}, jpeg_bytes())

    transport.add("GET", "https://musicbrainz.org/ws/2/recording?query=", mb_handler)
    transport.add("GET", "https://coverartarchive.org/release/rel-auth/front-500", caa_handler)
    configure_enrichment(env, transport)
    first = upload(env, "caa-auth-1", title="CoverAuth", artist="Artist", cover=False)
    drain(env)
    urls1 = [call["url"] for call in transport.calls]
    assert any("/ws/2/recording?query=" in url for url in urls1)
    assert any("coverartarchive.org/release/rel-auth" in url for url in urls1)
    caa_calls = sum("coverartarchive.org" in url for url in urls1)
    assert caa_calls == 1
    job1 = rows(env, "SELECT * FROM enrichment_jobs WHERE track_id=?", (first["id"],))[0]
    assert job1["state"] == "deferred" and job1["error_class"] == "auth"
    manager = env.app.state.enrichment
    epoch = f"local:{scalar(env, 'SELECT value FROM settings WHERE key=?', ('_enrichment_local_epoch',)) or '0'}"
    assert manager.provider_unavailable_state("coverart", epoch) is not None
    assert manager.provider_unavailable_state("acoustid", epoch) is None
    second = upload(env, "caa-auth-2", title="CoverAuth2", artist="Artist", cover=False)
    drain(env)
    urls2 = [call["url"] for call in transport.calls]
    # MB still called for the second track, CAA is suppressed for the epoch.
    assert sum("/ws/2/recording?query=" in url for url in urls2) >= 2
    assert sum("coverartarchive.org" in url for url in urls2) == 1
    job2 = rows(env, "SELECT * FROM enrichment_jobs WHERE track_id=?", (second["id"],))[0]
    assert job2["state"] == "deferred" and job2["error_class"] == "auth"
    caa_fail["value"] = False
    changed = env.client.put(
        "/api/admin/enrichment/settings",
        json={"auto_enabled": True, "audio_recognition_enabled": True},
    )
    assert changed.status_code == 200
    env.clock.advance(1)
    drain(env)
    updated = rows(env, "SELECT * FROM tracks WHERE id=?", (second["id"],))[0]
    assert updated["custom_cover_path"]


def test_list_proposal_counts_filter_match_validity(env, admin):
    transport = FakeTransport()

    def mb_handler(method, url, headers, body):
        title = _query_title(url)
        return json_response(
            {
                "recordings": [
                    mb_recording(
                        title=title,
                        artist="Artist",
                        releases=[
                            {
                                "id": "rel-list",
                                "title": "Album",
                                "date": "2020-01-01",
                                "release-group": {"id": "rg-list"},
                            }
                        ],
                    )
                ]
            }
        )

    def mb_conflict_handler(method, url, headers, body):
        title = _query_title(url)
        return json_response(
            {
                "recordings": [
                    mb_recording(
                        title=f"{title} (Live)",
                        artist="Artist",
                        releases=[
                            {
                                "id": "rel-list",
                                "title": "Album",
                                "date": "2020-01-01",
                                "release-group": {"id": "rg-list"},
                            }
                        ],
                    )
                ]
            }
        )

    transport.add(
        "GET",
        "https://musicbrainz.org/ws/2/recording?query=",
        lambda method, url, headers, body: (
            mb_conflict_handler(method, url, headers, body)
            if any(name in url for name in ("ValidProp", "StaleProp", "EpochProp", "RejectedProp"))
            else mb_handler(method, url, headers, body)
        ),
    )
    transport.add(
        "GET",
        "https://coverartarchive.org/release/rel-list/front-500",
        HttpResponse(200, {"content-type": "image/jpeg"}, jpeg_bytes()),
    )
    configure_enrichment(env, transport)
    valid = upload(env, "valid-prop", title="ValidProp", artist="Artist", cover=False)
    stale = upload(env, "stale-prop", title="StaleProp", artist="Artist", cover=False)
    epoch_stale = upload(env, "epoch-prop", title="EpochProp", artist="Artist", cover=False)
    rejected = upload(env, "rejected-prop", title="RejectedProp", artist="Artist", cover=False)
    drain(env, max_ticks=12)
    # Direct fixture for cover-missing action on a complete track.
    cover_missing = upload(
        env, "cover-missing-prop", title="CoverMissingProp", artist="Artist", cover=True
    )
    conn = db.open_db(env.settings)
    try:
        c_row = conn.execute("SELECT * FROM tracks WHERE id=?", (cover_missing["id"],)).fetchone()
        version = eligibility.compute_version(c_row, None)
        stamp = "2026-11-23T09:00:00.000Z"
        conn.execute(
            "INSERT INTO enrichment_proposals(id, track_id, input_version, config_epoch, state, "
            "reasons, source_label, release_url, actions, rejected_parts, conflicts, created_at, updated_at) "
            "VALUES('p_cover_missing', ?, ?, 'local:0', 'open', '[]', 'MusicBrainz', NULL, "
            "'[\"cover\"]', '[]', '[]', ?, ?)",
            (cover_missing["id"], version, stamp, stamp),
        )
        conn.execute(
            "INSERT INTO enrichment_candidates(id, proposal_id, track_id, position, title, cover_rel_path, "
            "cover_kind, cover_available, data, created_at) VALUES("
            "'c_missing', 'p_cover_missing', ?, 0, 'CoverMissingProp', 'p_cover_missing/missing.jpg', "
            "'release', 1, '{}', ?)",
            (cover_missing["id"], stamp),
        )
        conn.execute(
            "UPDATE enrichment_proposals SET input_version='stale' WHERE track_id=?",
            (stale["id"],),
        )
        conn.execute(
            "UPDATE enrichment_proposals SET config_epoch='old:0' WHERE track_id=?",
            (epoch_stale["id"],),
        )
        conn.commit()
    finally:
        conn.close()
    # Reject one proposal completely.
    rejected_data = env.client.get(f"/api/admin/tracks/{rejected['id']}/enrichment").json()
    assert rejected_data["proposal"] is not None
    rejected_resp = env.client.post(
        f"/api/admin/tracks/{rejected['id']}/enrichment/reject",
        json={
            "proposal_id": rejected_data["proposal"]["id"],
            "expected_version": rejected_data["version"],
            "scope": "all",
        },
    )
    assert rejected_resp.status_code == 200
    filtered = env.client.get("/api/admin/tracks", params={"has_proposal": "true"}).json()
    assert filtered["total"] == 1
    assert [item["id"] for item in filtered["items"]] == [valid["id"]]
    assert filtered["proposal_tracks_total"] == 1
    assert filtered["items"][0]["proposal"] is not None
    assert filtered["items"][0]["proposal"]["actions"]
    all_items = env.client.get("/api/admin/tracks", params={"limit": 100}).json()
    assert all_items["proposal_tracks_total"] == 1
    by_id = {item["id"]: item for item in all_items["items"]}
    for hidden in (stale["id"], epoch_stale["id"], rejected["id"], cover_missing["id"]):
        assert by_id[hidden]["proposal"] is None
    # Explicit false/0 filters must not append proposal ids to a query that
    # does not use them, and true/1 must keep returning the same valid set.
    for raw_false in ("0", "false"):
        response = env.client.get(
            "/api/admin/tracks",
            params={"limit": 100, "has_proposal": raw_false},
        )
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["total"] == all_items["total"]
        assert len(body["items"]) == len(all_items["items"])
        assert body["proposal_tracks_total"] == all_items["proposal_tracks_total"]
    for raw_true in ("1", "true"):
        response = env.client.get(
            "/api/admin/tracks", params={"has_proposal": raw_true}
        )
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["total"] == filtered["total"] == 1
        assert [item["id"] for item in body["items"]] == [valid["id"]]
        assert body["items"][0]["proposal"] is not None


def test_can_undo_reflects_manual_overwrite(env, admin):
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
                        "recordings": [
                            {
                                "id": "rec-undocur",
                                "title": "UndoCur",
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
        "https://musicbrainz.org/ws/2/recording/rec-undocur",
        json_response(
            mb_recording(rec_id="rec-undocur", title="UndoCur", artist="Artist", length_ms=1000)
        ),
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
        fpcalc=lambda path, binary: ("FP_UNDOCUR", 1.0),
    )
    track = upload(env, "undo-cur", title="UndoCur", artist=None, cover=False)
    drain(env)
    info = env.client.get(f"/api/admin/tracks/{track['id']}/enrichment").json()
    assert info["enrichment"]["can_undo"] is True
    env.client.patch(f"/api/admin/tracks/{track['id']}", json={"artist": "Manual Artist"})
    info2 = env.client.get(f"/api/admin/tracks/{track['id']}/enrichment").json()
    assert info2["enrichment"]["can_undo"] is False
    undo = env.client.post(f"/api/admin/tracks/{track['id']}/enrichment/undo", json={})
    assert undo.status_code == 409
    assert undo.json()["detail"]["code"] == "stale_conflict"


def test_unexpected_exception_recovered_expired_lease_and_optimistic_stale_worker(
    env, admin, monkeypatch
):
    transport = FakeTransport()

    def mb_handler(method, url, headers, body):
        title = _query_title(url)
        return json_response(
            {"recordings": [mb_recording(title=title, artist="Artist")]}
        )

    transport.add("GET", "https://musicbrainz.org/ws/2/recording?query=", mb_handler)
    transport.add(
        "GET",
        "https://coverartarchive.org/release/rel-1/front-500",
        HttpResponse(200, {"content-type": "image/jpeg"}, jpeg_bytes()),
    )
    configure_enrichment(env, transport)
    manager = env.app.state.enrichment
    track = upload(env, "crash-recover", title="CrashRecover", artist="Artist", cover=False)
    original_match = matching.match

    def boom(*args, **kwargs):
        raise ValueError("simulated worker bug")

    monkeypatch.setattr(worker_module.matching, "match", boom)
    assert manager.tick() is True
    job = rows(env, "SELECT * FROM enrichment_jobs WHERE track_id=?", (track["id"],))[0]
    assert job["state"] in ("queued", "deferred", "error")
    assert job["state"] not in ("processing", "leased", "staging")
    monkeypatch.setattr(worker_module.matching, "match", original_match)
    env.clock.advance(10)
    drain(env)
    recovered = rows(env, "SELECT * FROM tracks WHERE id=?", (track["id"],))[0]
    assert recovered["artist"] == "Artist"
    assert recovered["custom_cover_path"]
    recovered_job = rows(env, "SELECT * FROM enrichment_jobs WHERE track_id=?", (track["id"],))[0]
    assert recovered_job["state"] in ("complete", "no_match")

    # Expired lease owned by this same manager must be recovered.
    lease_track = upload(env, "lease-expire", title="LeaseExpire", artist="Artist", cover=False)
    lease_job = rows(env, "SELECT * FROM enrichment_jobs WHERE track_id=?", (lease_track["id"],))[0]
    conn = db.open_db(env.settings)
    try:
        conn.execute(
            "UPDATE enrichment_jobs SET state='processing', lease_owner=?, "
            "lease_expires_at='2000-01-01T00:00:00.000Z', next_run_at=NULL WHERE id=?",
            (manager.instance_id, lease_job["id"]),
        )
        conn.commit()
    finally:
        conn.close()
    drain(env)
    lease_after = rows(env, "SELECT * FROM tracks WHERE id=?", (lease_track["id"],))[0]
    assert lease_after["artist"] == "Artist"
    assert lease_after["custom_cover_path"]

    # A stale worker losing its lease must not cancel the job now owned by another worker.
    stale_track = upload(env, "stale-owner", title="StaleOwner", artist="Artist", cover=False)
    stale_job = rows(env, "SELECT * FROM enrichment_jobs WHERE track_id=?", (stale_track["id"],))[0]

    def steal_lease_handler(method, url, headers, body):
        conn2 = db.open_db(env.settings)
        try:
            conn2.execute(
                "UPDATE enrichment_jobs SET state='processing', lease_owner='other-worker', "
                "lease_expires_at='2099-01-01T00:00:00.000Z' WHERE id=?",
                (stale_job["id"],),
            )
            conn2.commit()
        finally:
            conn2.close()
        return json_response(
            {"recordings": [mb_recording(title="StaleOwner", artist="Artist")]}
        )

    transport.routes[0] = (
        "GET",
        "https://musicbrainz.org/ws/2/recording?query=",
        steal_lease_handler,
    )
    manager.tick()
    job_after = rows(env, "SELECT * FROM enrichment_jobs WHERE id=?", (stale_job["id"],))[0]
    assert job_after["state"] == "processing"
    assert job_after["lease_owner"] == "other-worker"
    stale_after = rows(env, "SELECT * FROM tracks WHERE id=?", (stale_track["id"],))[0]
    assert stale_after["artist"] == "Artist"
    assert stale_after["custom_cover_path"] is None


def test_cleanup_staging_preserves_open_proposal_previews(env):
    settings = env.settings
    root = store.staging_root(settings)
    (root / "keep").mkdir(parents=True, exist_ok=True)
    (root / "stale").mkdir(parents=True, exist_ok=True)
    keep_file = root / "keep" / "pic.jpg"
    stale_file = root / "stale" / "pic.jpg"
    keep_file.write_bytes(jpeg_bytes())
    stale_file.write_bytes(jpeg_bytes())
    conn = db.open_db(settings)
    try:
        proposal_id = store.create_proposal(
            conn,
            track_id="t_keep",
            input_version="v",
            config_epoch="local:0",
            reasons=[],
            source_label="MusicBrainz",
            release_url=None,
            actions=["cover"],
            conflicts=[],
            candidates=[
                {
                    "title": "X",
                    "cover_rel_path": "keep/pic.jpg",
                    "cover_kind": "release",
                    "cover_available": True,
                }
            ],
            now=env.clock.now(),
        )
        conn.commit()
        assert proposal_id
        future = env.clock.now() + timedelta(days=30)
        store.cleanup_staging(settings, future, ttl_days=1, conn=conn)
        conn.commit()
    finally:
        conn.close()
    assert keep_file.exists()
    assert not stale_file.exists()


def test_matching_radio_token_context_and_provider_failures(tmp_path):
    assert matching.title_parts("Radio Ga Ga") == ("radio ga ga", frozenset())
    assert matching.title_parts("Radioactive") == ("radioactive", frozenset())
    assert matching.title_parts("Song (Radio Edit)") == (
        "song",
        frozenset({"radio_edit"}),
    )
    assert matching.title_parts("Radio Ga Ga (Radio Edit)") == (
        "radio ga ga",
        frozenset({"radio_edit"}),
    )
    assert matching.title_parts("Песня (Radio Edit)")[1] == {"radio_edit"}
    assert matching.title_parts("曲 (ラジオ)")[1] == frozenset()
    # Japanese/Cyrillic title matching and same-title-different-artist separation.
    result = matching.match(
        TrackInfo(title="夜曲", artist="歌手", album="", genre="", year=None, duration=200.0),
        [
            {
                "recording_mbid": "r-jp",
                "title": "夜曲",
                "artist": "歌手",
                "duration": 200.0,
                "releases": [
                    {
                        "release_mbid": "rel-jp",
                        "title": "アルバム",
                        "year": 2022,
                        "release_group_mbid": "rg-jp",
                    }
                ],
            }
        ],
    )
    assert result.recording_confirmed and result.release_confirmed
    separated = matching.match(
        TrackInfo(title="Песня", artist="Исполнитель А", album="", genre="", year=None, duration=200.0),
        [
            {
                "recording_mbid": "r-a",
                "title": "Песня",
                "artist": "Исполнитель Б",
                "duration": 200.0,
                "releases": [],
            }
        ],
    )
    assert not separated.recording_confirmed
    assert "artist_mismatch" in separated.conflicts

    class ErrorTransport:
        def __init__(self, action):
            self.action = action
        def request(self, method, url, **kwargs):
            if self.action == "timeout":
                raise TimeoutError("timed out")
            if self.action == "oversize":
                return HttpResponse(200, {}, b"x" * 100)
            return HttpResponse(int(self.action), {}, b"")

    settings = _settings_for_provider(tmp_path)
    for status, category in ((503, "transient"), (429, "transient"), (401, "auth")):
        client = providers.ProviderClient(
            settings, transport=ErrorTransport(status), app_key="a", user_key="u"
        )
        with pytest.raises(providers.ProviderError) as excinfo:
            client.search_recordings(title="x")
        assert excinfo.value.category == category
    client = providers.ProviderClient(
        settings, transport=ErrorTransport("timeout"), app_key="a", user_key="u"
    )
    with pytest.raises(providers.ProviderError) as excinfo:
        client.search_recordings(title="x")
    assert excinfo.value.category == "transient"
    with pytest.raises(providers.ProviderError) as excinfo:
        providers.fetch_with_redirects(
            ErrorTransport("oversize"),
            "GET",
            "https://coverartarchive.org/release/x/front-500",
            max_bytes=10,
            allowed_hosts=("coverartarchive.org",),
        )
    assert excinfo.value.category == "permanent"
    # AcoustID request-parameter errors are permanent, not rate limits.
    for code in (2, 3, 8, 9, 10, 11):
        acoustid_transport = FakeTransport(
            [
                (
                    "POST",
                    "https://api.acoustid.org/v2/lookup",
                    json_response({"status": "fail", "error": {"code": code}}),
                )
            ]
        )
        client = providers.ProviderClient(
            settings,
            transport=acoustid_transport,
            app_key="a",
            user_key="u",
        )
        with pytest.raises(providers.ProviderError) as excinfo:
            client.lookup_fingerprint("FP", 100.0)
        assert excinfo.value.category == "permanent"
        assert excinfo.value.code == "provider_invalid_response"
    # Invalid application/user key codes are auth-class key rejections (live
    # AcoustID returns them as HTTP 400 JSON error bodies).
    for code in (4, 6):
        acoustid_transport = FakeTransport(
            [
                (
                    "POST",
                    "https://api.acoustid.org/v2/lookup",
                    HttpResponse(
                        400,
                        {"content-type": "application/json"},
                        json.dumps({"status": "error", "error": {"code": code}}).encode(),
                    ),
                )
            ]
        )
        client = providers.ProviderClient(
            settings,
            transport=acoustid_transport,
            app_key="a",
            user_key="u",
        )
        with pytest.raises(providers.ProviderError) as excinfo:
            client.lookup_fingerprint("FP", 100.0)
        assert excinfo.value.category == "auth"
        assert excinfo.value.code == "invalid_key"


def test_missed_push_station_opt_out_and_stored_own_key_status(tmp_path):
    from app import db as station_db
    from app.enrichment.runtime import EnrichmentManager
    from app.platform import db as platform_db, enrichment as platform_enrichment
    from tests.test_platform_support import create_station, platform_env

    with platform_env(
        tmp_path,
        acoustid_app_key="app-key-fake",
        acoustid_inheritance_confirmed=True,
    ) as penv:
        station = create_station(penv, name="OptOut", slug="optout")["station"]
        saved = penv.client.put(
            "/api/platform/enrichment/user-key",
            headers=penv.owner_headers,
            json={"user_key": "global-fake-key"},
        )
        assert saved.status_code == 200, saved.text
        cfg = penv.client.get(
            f"/api/admin/stations/{station['slug']}/config"
        ).json()
        assert cfg["enrichment"]["inheritance_effective"] is True
        optout = penv.client.put(
            f"/api/admin/stations/{station['slug']}/config",
            headers=penv.owner_headers,
            json={
                "revision": cfg["revision"],
                "enrichment": {"inherit_user_key": False},
            },
        )
        assert optout.status_code == 200, optout.text
        conn = platform_db.open_db(penv.settings)
        try:
            row = conn.execute(
                "SELECT * FROM stations WHERE id=?", (station["id"],)
            ).fetchone()
            creds = platform_enrichment.resolve_credentials(
                conn, penv.settings, row
            )
            assert creds["station_inherit_key"] is False
            assert creds["key_source"] == "none"
            assert creds["user_key"] == ""
            assert creds["inheritance_effective"] is False
            assert creds["own_key_configured"] is False
        finally:
            conn.close()
        # Simulate a station runtime that missed the effective-settings push:
        # it still stores station_inherit_key=true from an older epoch.
        runtime_root = tmp_path / "station_runtime"
        runtime_root.mkdir()
        runtime_settings = dataclasses.replace(
            _settings_for_provider(runtime_root),
            platform_mode=True,
            station_id=station["id"],
            enrichment_credentials_ttl=30.0,
        )
        station_db.init_db(runtime_settings)
        manager = EnrichmentManager(runtime_settings, clock=penv.clock)
        manager.credentials_fetcher = lambda config: creds
        conn = station_db.open_db(runtime_settings)
        try:
            stale_payload = {
                "config_epoch": "0:0",
                "station_auto_enabled": True,
                "station_audio_enabled": True,
                "station_inherit_key": True,
                "global_auto_enabled": True,
                "global_audio_enabled": True,
                "inherit_global": True,
                "inheritance_confirmed": True,
                "global_user_key_configured": True,
                "own_key_configured": False,
                "key_source": "inherited",
                "app_key_configured": True,
                "audio_available": True,
            }
            manager.apply_platform_payload(
                conn, stale_payload, penv.clock.now(), settings=runtime_settings
            )
            resolved = manager.resolve_config(
                conn, runtime_settings, force_credentials=True
            )
            assert resolved.station_inherit_key is False
            assert resolved.inheritance_effective is False
            assert resolved.key_source == "none"
            assert resolved.user_key == ""
            stored = json.loads(
                station_db.get_setting(conn, "_platform_enrichment_config")
            )
            assert stored["station_inherit_key"] is False
            assert stored["own_key_configured"] is False
            assert stored["config_epoch"] == creds["config_epoch"]
            view = manager.public_config_view(conn, runtime_settings)
            assert view["station_inherit_key"] is False
            assert view["inherit_user_key"] is False
            assert view["inheritance_effective"] is False
            assert view["key_source"] == "none"
            assert view["key_status"] == "not_connected"
            assert view["audio_available"] is False
        finally:
            conn.close()
        # A stored own-key token remains configured even when decryption fails;
        # runtime must persist that status returned by the gateway.
        conn = platform_db.open_db(penv.settings)
        try:
            # Even with inheritance explicitly enabled, an unreadable own key
            # must not silently fall back to the shared key or report audio
            # recognition as available.
            conn.execute(
                "UPDATE stations SET acoustid_user_key_encrypted=?, "
                "enrichment_inherit_key=1, "
                "enrichment_config_epoch=COALESCE(enrichment_config_epoch, 0) + 1 "
                "WHERE id=?",
                ("not-a-valid-encrypted-token", station["id"]),
            )
            conn.commit()
            row = conn.execute(
                "SELECT * FROM stations WHERE id=?", (station["id"],)
            ).fetchone()
            view_invalid_own = platform_enrichment.station_view(
                conn, penv.settings, row
            )
            assert view_invalid_own["own_key_configured"] is True
            assert view_invalid_own["inheritance_effective"] is True
            assert view_invalid_own["key_source"] == "own"
            assert view_invalid_own["audio_available"] is False
            creds_own = platform_enrichment.resolve_credentials(
                conn, penv.settings, row
            )
            assert creds_own["own_key_configured"] is True
            assert creds_own["key_source"] == "own"
            assert creds_own["user_key"] == ""
            assert creds_own["inheritance_effective"] is True
            assert creds_own["audio_available"] is False
            push_view = platform_enrichment.station_view(
                conn, penv.settings, row
            )
            assert push_view["audio_available"] is False
        finally:
            conn.close()
        # A normal push at the same epoch must preserve the honest False
        # instead of recomputing True from own_key_configured + inheritance.
        conn = station_db.open_db(runtime_settings)
        try:
            stored_push = manager.apply_platform_payload(
                conn, push_view, penv.clock.now(), settings=runtime_settings
            )
            assert stored_push["audio_available"] is False
            view_after_push = manager.public_config_view(conn, runtime_settings)
            assert view_after_push["own_key_configured"] is True
            assert view_after_push["inheritance_effective"] is True
            assert view_after_push["key_source"] == "own"
            assert view_after_push["audio_available"] is False
            assert view_after_push["effective"]["audio_available"] is False
        finally:
            conn.close()
        manager.credentials_fetcher = lambda config: creds_own
        manager.clear_credentials()
        conn = station_db.open_db(runtime_settings)
        try:
            resolved_own = manager.resolve_config(
                conn, runtime_settings, force_credentials=True
            )
            assert resolved_own.own_key_configured is True
            assert resolved_own.key_source == "own"
            stored_own = json.loads(
                station_db.get_setting(conn, "_platform_enrichment_config")
            )
            assert stored_own["own_key_configured"] is True
            assert stored_own["key_source"] == "own"
            view_own = manager.public_config_view(conn, runtime_settings)
            assert view_own["own_key_configured"] is True
            assert view_own["key_source"] == "own"
            assert view_own["audio_available"] is False
        finally:
            conn.close()


def test_removed_inherited_key_stops_fingerprint_mid_job_without_push(env, admin):
    state = {
        "epoch": "1:0",
        "error": False,
        "user_key": "inherited-key",
        "key_source": "inherited",
        "inheritance_effective": True,
    }
    manager, _calls = _platform_manager(env, state)
    fp_called = {"count": 0}

    def fpcalc(path, binary):
        fp_called["count"] += 1
        return ("FP", 1.0)

    transport = FakeTransport()

    def mb_handler(method, url, headers, body):
        # Gateway policy changes while the job is in flight (push missed).
        state.update(
            {
                "epoch": "2:0",
                "inherit_global": False,
                "inheritance_confirmed": False,
                "global_user_key_configured": False,
                "inheritance_effective": False,
                "user_key": "",
                "key_source": "none",
            }
        )
        return json_response({"recordings": []})

    transport.add("GET", "https://musicbrainz.org/ws/2/recording?query=", mb_handler)
    transport.add(
        "POST",
        "https://api.acoustid.org/v2/lookup",
        json_response({"status": "ok", "results": []}),
    )
    manager.transport = transport
    manager.fpcalc_runner = fpcalc
    track = upload(env, "inherited-mid", title="MidJob", artist=None, cover=False)
    env.clock.advance(1)
    drain(env)
    assert fp_called["count"] == 0
    assert all("acoustid" not in call["url"] for call in transport.calls)
    updated = rows(env, "SELECT * FROM tracks WHERE id=?", (track["id"],))[0]
    assert updated["artist"] is None
    job = rows(env, "SELECT * FROM enrichment_jobs WHERE track_id=?", (track["id"],))[0]
    assert job["state"] in ("deferred", "queued")
    assert job["state"] != "processing"


def test_undo_clears_release_cover_provenance(env, admin):
    transport = FakeTransport()
    transport.add(
        "GET",
        "https://musicbrainz.org/ws/2/recording?query=",
        json_response(
            {
                "recordings": [
                    mb_recording(
                        title="UndoProv",
                        artist="Artist",
                        releases=[
                            {
                                "id": "rel-undo",
                                "title": "Undo Album",
                                "date": "2020-01-01",
                                "release-group": {"id": "rg-undo"},
                            }
                        ],
                    )
                ]
            }
        ),
    )
    transport.add(
        "GET",
        "https://coverartarchive.org/release/rel-undo/front-500",
        HttpResponse(200, {"content-type": "image/jpeg"}, jpeg_bytes()),
    )
    configure_enrichment(env, transport)
    track = upload(env, "undo-prov", title="UndoProv", artist="Artist", cover=False)
    drain(env)
    row = rows(env, "SELECT * FROM tracks WHERE id=?", (track["id"],))[0]
    state = rows(env, "SELECT * FROM enrichment_state WHERE track_id=?", (track["id"],))[0]
    assert row["artist"] == "Artist"
    assert row["custom_cover_path"]
    assert state["last_release_mbid"] == "rel-undo"
    undo = env.client.post(f"/api/admin/tracks/{track['id']}/enrichment/undo", json={})
    assert undo.status_code == 200, undo.text
    row = rows(env, "SELECT * FROM tracks WHERE id=?", (track["id"],))[0]
    state = rows(env, "SELECT * FROM enrichment_state WHERE track_id=?", (track["id"],))[0]
    assert row["artist"] == "Artist"
    assert row["custom_cover_path"] is None
    assert state["last_release_mbid"] is None

def test_platform_inheritance_disable_stops_queued_lookup_and_reenable_resumes(env, admin):
    state = {
        "epoch": "1:0",
        "error": False,
        "user_key": "inherited-key",
        "key_source": "inherited",
        "inheritance_effective": True,
    }
    manager, _calls = _platform_manager(env, state)
    fp_calls = {"count": 0}

    def fpcalc(path, binary):
        fp_calls["count"] += 1
        return ("FP_INHERIT", 1.0)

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
                        "recordings": [
                            {
                                "id": "rec-inherit",
                                "title": "InheritSong",
                                "duration": 1.0,
                                "artists": [{"name": "InheritArtist"}],
                                "releases": [{"id": "rel-inherit"}],
                            }
                        ],
                    }
                ],
            }
        ),
    )
    transport.add(
        "GET",
        "https://musicbrainz.org/ws/2/recording/rec-inherit",
        json_response(
            mb_recording(
                rec_id="rec-inherit",
                title="InheritSong",
                artist="InheritArtist",
                length_ms=1000,
                releases=[
                    {
                        "id": "rel-inherit",
                        "title": "Inherit Album",
                        "date": "2024-01-01",
                        "release-group": {"id": "rg-inherit"},
                    }
                ],
            )
        ),
    )
    transport.add(
        "GET",
        "https://coverartarchive.org/release/rel-inherit/front-500",
        HttpResponse(200, {"content-type": "image/jpeg"}, jpeg_bytes()),
    )
    manager.transport = transport
    manager.fpcalc_runner = fpcalc
    track = upload(env, "inherit-disable", title="InheritSong", artist=None, cover=False)
    # Gateway disables shared inheritance while the job is queued (missed push).
    state.update(
        {
            "epoch": "2:0",
            "inherit_global": False,
            "global_user_key_configured": False,
            "inheritance_effective": False,
            "user_key": "",
            "key_source": "none",
        }
    )
    drain(env)
    acoustid_calls = [
        c for c in transport.calls if c["url"] == "https://api.acoustid.org/v2/lookup"
    ]
    assert acoustid_calls == []
    assert fp_calls["count"] == 0
    job = rows(env, "SELECT * FROM enrichment_jobs WHERE track_id=?", (track["id"],))[0]
    assert job["state"] == "deferred"
    assert job["error_code"] == "user_key_required"
    assert job["error_class"] == "auth"
    status = env.client.get("/api/admin/enrichment/status").json()
    assert status["providers"]["acoustid"]["state"] == "no_key"
    assert rows(env, "SELECT artist FROM tracks WHERE id=?", (track["id"],))[0]["artist"] is None
    # Re-enabling inheritance resumes automatically without manual reconnect.
    state.update(
        {
            "epoch": "3:0",
            "inherit_global": True,
            "global_user_key_configured": True,
            "inheritance_effective": True,
            "user_key": "inherited-key",
            "key_source": "inherited",
        }
    )
    # Missed-push recovery happens automatically after the short credentials
    # cache TTL expires (no manual reconnect needed).
    env.clock.advance(31)
    drain(env)
    acoustid_calls = [
        c for c in transport.calls if c["url"] == "https://api.acoustid.org/v2/lookup"
    ]
    assert len(acoustid_calls) == 1
    assert acoustid_calls[0]["headers"]["Acoustid-User-Key"] == "inherited-key"
    assert fp_calls["count"] == 1
    updated = rows(env, "SELECT * FROM tracks WHERE id=?", (track["id"],))[0]
    assert updated["artist"] == "InheritArtist"
    assert updated["custom_cover_path"]
    assert env.client.get("/api/admin/enrichment/status").json()["providers"]["acoustid"][
        "state"
    ] == "ok"


def test_platform_shared_key_revoked_during_fpcalc_blocks_acoustid_lookup(env, admin):
    state = {
        "epoch": "1:0",
        "error": False,
        "user_key": "inherited-key",
        "key_source": "inherited",
        "inheritance_effective": True,
    }
    manager, _calls = _platform_manager(env, state)
    fp_calls = {"count": 0}

    def fpcalc(path, binary):
        fp_calls["count"] += 1
        # Gateway revokes shared inheritance/global key while fpcalc runs
        # (effective-settings push may be missed).
        state.update(
            {
                "epoch": "2:0",
                "inherit_global": False,
                "global_user_key_configured": False,
                "inheritance_effective": False,
                "user_key": "",
                "key_source": "none",
            }
        )
        return ("FP_REVOKED", 1.0)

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
                                "id": "rec-revoked",
                                "title": "Revoked",
                                "duration": 1.0,
                                "artists": [{"name": "Revoked Artist"}],
                                "releases": [{"id": "rel-revoked"}],
                            }
                        ],
                    }
                ],
            }
        ),
    )
    manager.transport = transport
    manager.fpcalc_runner = fpcalc
    track = upload(env, "revoke-fp", title="RevokeFp", artist=None, cover=False)
    assert manager.tick() is True
    acoustid_calls = [
        c for c in transport.calls if c["url"] == "https://api.acoustid.org/v2/lookup"
    ]
    assert acoustid_calls == []
    assert fp_calls["count"] == 1
    job = rows(env, "SELECT * FROM enrichment_jobs WHERE track_id=?", (track["id"],))[0]
    assert job["state"] == "queued"
    assert job["lease_owner"] is None
    assert job["config_epoch"] == "2:0"
    assert rows(env, "SELECT artist FROM tracks WHERE id=?", (track["id"],))[0]["artist"] is None
    assert rows(env, "SELECT * FROM enrichment_proposals WHERE track_id=?", (track["id"],)) == []
    staging_root = store.staging_root(env.settings)
    if staging_root.exists():
        assert [p for p in staging_root.rglob("*") if p.is_file()] == []
    # The requeued job re-runs with the revoked config and still never calls
    # AcoustID; it degrades only the fingerprint step.
    drain(env)
    acoustid_after = [
        c for c in transport.calls if c["url"] == "https://api.acoustid.org/v2/lookup"
    ]
    assert acoustid_after == []
    job2 = rows(env, "SELECT * FROM enrichment_jobs WHERE track_id=?", (track["id"],))[0]
    assert job2["state"] == "deferred"
    assert job2["error_code"] == "user_key_required"
    assert job2["error_class"] == "auth"


def test_provider_transient_503_timeout_quota_and_invalid_json_classification(tmp_path):
    class ErrorTransport:
        def __init__(self, action):
            self.action = action

        def request(self, method, url, **kwargs):
            if self.action == "timeout":
                raise TimeoutError("timed out")
            if self.action == "badjson":
                return HttpResponse(200, {"content-type": "application/json"}, b"not-json")
            return HttpResponse(int(self.action), {"retry-after": "7"}, b"")

    settings = _settings_for_provider(tmp_path)
    for status, code, retry in (
        (429, "provider_rate_limited", 7.0),
        (503, "provider_rate_limited", 7.0),
        (500, "provider_unavailable", None),
    ):
        client = providers.ProviderClient(settings, transport=ErrorTransport(status))
        with pytest.raises(providers.ProviderError) as excinfo:
            client.search_recordings(title="x")
        assert excinfo.value.category == "transient"
        assert excinfo.value.code == code
        assert excinfo.value.retry_after == retry
    client = providers.ProviderClient(settings, transport=ErrorTransport("timeout"))
    with pytest.raises(providers.ProviderError) as excinfo:
        client.search_recordings(title="x")
    assert excinfo.value.category == "transient"
    assert excinfo.value.code == "provider_unavailable"
    client = providers.ProviderClient(settings, transport=ErrorTransport("badjson"))
    with pytest.raises(providers.ProviderError) as excinfo:
        client.search_recordings(title="x")
    assert excinfo.value.category == "permanent"
    # AcoustID HTTP 400 JSON error code 14 is a transient quota/rate limit;
    # code 21 requires auth.
    for code in (14, 21):
        transport = FakeTransport(
            [
                (
                    "POST",
                    "https://api.acoustid.org/v2/lookup",
                    HttpResponse(
                        400,
                        {"content-type": "application/json"},
                        json.dumps({"status": "error", "error": {"code": code}}).encode(),
                    ),
                )
            ]
        )
        client = providers.ProviderClient(
            settings, transport=transport, app_key="a", user_key="u"
        )
        with pytest.raises(providers.ProviderError) as excinfo:
            client.lookup_fingerprint("FP", 10.0)
        if code == 14:
            assert excinfo.value.category == "transient"
            assert excinfo.value.code == "provider_rate_limited"
        else:
            assert excinfo.value.category == "auth"
            assert excinfo.value.code == "user_key_required"
