"""Public proxy/stream and station-admin proxy ACL tests."""

from __future__ import annotations

import json
import threading
import time

from app.platform import accounts, db
from app.platform.routes_admin import _acl_still_allowed
from tests.test_platform_support import (
    OWNER_PASSWORD,
    OWNER_USERNAME,
    create_admin,
    create_station,
    login,
    platform_env,
    station_token,
)


def as_user(env, username: str, password: str) -> dict:
    csrf = login(env, username, password)
    return {"X-CSRF-Token": csrf}


def test_public_catalog_rewrite_origins_sse_cover_and_streams(tmp_path):
    with platform_env(tmp_path) as env:
        created = create_station(
            env,
            name="Public One",
            slug="public-one",
            description="Описание станции",
            genre="Jazz",
            stream_name="ICY Public",
            icon="Radio",
            color="#8ED6E8",
        )
        station = created["station"]
        slug = station["slug"]

        now_playing = env.client.get(f"/api/public/stations/{slug}/now-playing")
        assert now_playing.status_code == 200, now_playing.text
        data = now_playing.json()
        assert data["station"]["id"] == station["id"]
        assert data["station"]["slug"] == slug
        assert data["station"]["name"] == "Public One"
        assert data["station"]["description"] == "Описание станции"
        assert data["station"]["genre"] == "Jazz"
        assert data["station"]["icon"] == "Radio"
        assert data["station"]["color"] == "#8ED6E8"
        assert data["station"]["stream_name"] == "ICY Public"
        assert data["station"]["stream_url"] == "https://radio.example.test/public-one/radio.mp3"
        assert data["station"]["m3u_url"] == "https://radio.example.test/public-one/radio.m3u"
        assert data["station"]["pls_url"] == "https://radio.example.test/public-one/radio.pls"
        assert data["station"]["base_url"] == "https://radio.example.test"
        assert data["station"]["urls"]["player"] == "https://radio.example.test/public-one/"
        assert len(data["station"]["origins"]) == 2
        assert data["track"]["cover_url"] == (
            "https://radio.example.test/api/public/stations/public-one/cover/trk1?v=2"
        )
        assert data["next_track"]["cover_url"] == (
            "https://radio.example.test/api/public/stations/public-one/cover/trk2"
        )
        assert data["listeners"]["count"] == 3
        assert env.station.calls == []  # public proxy does not hit admin API

        # Requesting through the reserve host produces reserve-origin URLs.
        reserve = env.client.get(
            f"/api/public/stations/{slug}/now-playing",
            headers={"Host": "reserve.example.test"},
        )
        assert reserve.status_code == 200, reserve.text
        rdata = reserve.json()
        assert rdata["station"]["stream_url"] == (
            "https://reserve.example.test/public-one/radio.mp3"
        )
        assert rdata["track"]["cover_url"].startswith(
            "https://reserve.example.test/api/public/stations/public-one/cover/"
        )

        history = env.client.get(f"/api/public/stations/{slug}/history").json()
        assert history["items"][0]["cover_url"] == (
            "https://radio.example.test/api/public/stations/public-one/cover/trk1?v=1"
        )

        events = env.client.get(f"/api/public/stations/{slug}/events")
        assert events.status_code == 200
        assert "text/event-stream" in events.headers["content-type"]
        lines = [line for line in events.text.splitlines() if line.startswith("data: ")]
        first = json.loads(lines[0][len("data: "):])
        assert first["station"]["name"] == "Public One"
        assert first["station"]["stream_url"] == "https://radio.example.test/public-one/radio.mp3"
        assert first["track"]["cover_url"].startswith(
            "https://radio.example.test/api/public/stations/public-one/cover/"
        )
        assert ": heartbeat" in events.text

        cover = env.client.get(
            f"/api/public/stations/{slug}/cover/trk1?source=original"
        )
        assert cover.status_code == 200
        assert cover.content == env.station.cover_bytes
        assert cover.headers["content-type"].startswith("image/jpeg")
        assert cover.headers["cache-control"] == "public, max-age=300"
        assert cover.headers["etag"] == '"cover1"'
        # Last fake station call is not admin; verify public endpoint tracked indirectly
        playlist_cover = env.client.get(
            f"/api/public/stations/{slug}/playlist-cover/pl1"
        )
        assert playlist_cover.status_code == 200
        assert playlist_cover.content == env.station.cover_bytes

        # Unknown public sub-path returns 404, never proxies arbitrary paths.
        assert (
            env.client.get(f"/api/public/stations/{slug}/settings").status_code == 404
        )

        # M3U/PLS use requested allowed origin and canonical station path.
        m3u_primary = env.client.get(f"/{slug}/radio.m3u")
        assert m3u_primary.status_code == 200
        assert m3u_primary.headers["content-type"].startswith("audio/x-mpegurl")
        assert (
            "#EXTINF:-1,ICY Public\nhttps://radio.example.test/public-one/radio.mp3\n"
            in m3u_primary.text
        )
        m3u_reserve = env.client.get(
            f"/{slug}/radio.m3u", headers={"Host": "reserve.example.test"}
        )
        assert "https://reserve.example.test/public-one/radio.mp3" in m3u_reserve.text
        pls = env.client.get(
            f"/{slug}/radio.pls", headers={"Host": "reserve.example.test"}
        )
        assert pls.status_code == 200
        assert pls.headers["content-type"].startswith("audio/x-scpls")
        assert "File1=https://reserve.example.test/public-one/radio.mp3" in pls.text
        assert "Title1=ICY Public" in pls.text

        # Direct MP3 is streamed from the immutable-id mount.
        stream = env.client.get(f"/{slug}/radio.mp3")
        assert stream.status_code == 200, stream.text
        assert stream.headers["content-type"] == "audio/mpeg"
        assert stream.headers["icy-name"] == "Test Stream"
        assert stream.headers["icy-br"] == "128"
        assert stream.content == b"".join(env.icecast.chunks)
        assert env.icecast.paths[-1] == f"/s-{station['id']}.mp3"
        # Unknown slug is an honest JSON 404, not HTML or another station.
        unknown = env.client.get("/missing-radio/radio.mp3")
        assert unknown.status_code == 404
        assert unknown.headers["content-type"].startswith("application/json")
        # Legacy single-station root routes are not registered at all.
        for legacy in (
            "/radio.mp3",
            "/radio.m3u",
            "/radio.pls",
            "/api/public/now-playing",
            "/api/public/history",
        ):
            assert env.client.get(legacy).status_code == 404, legacy
        # Stopped/unavailable mount returns JSON error, not HTML redirect.
        env.icecast.available = False
        gone = env.client.get(f"/{slug}/radio.mp3")
        assert gone.status_code in (404, 503)
        assert gone.headers["content-type"].startswith("application/json")
        env.icecast.available = True
        # Hidden direct link still serves public data and playlists.
        hidden = env.client.put(
            f"/api/admin/stations/{slug}/config",
            headers=env.owner_headers,
            json={"revision": 1, "visible": False},
        )
        assert hidden.status_code == 200
        assert env.client.get("/api/public/stations").json()["stations"] == []
        assert env.client.get(f"/api/public/stations/{slug}").status_code == 200
        assert env.client.get(f"/api/public/stations/{slug}/now-playing").status_code == 200
        assert env.client.get(f"/{slug}/radio.m3u").status_code == 200


def test_admin_proxy_acl_csrf_headers_streaming_and_blocked_global(tmp_path):
    with platform_env(tmp_path) as env:
        station = create_station(
            env, name="Proxy Radio", slug="proxy-radio", icon="Orbit", color="#B9A5E8"
        )["station"]
        other = create_station(
            env, name="Other Radio", slug="other-radio", icon="Star", color="#93D18D"
        )["station"]
        admin_id = create_admin(
            env, "proxyadmin", "proxy-pass-1", station_ids=[station["id"]]
        )
        headers = as_user(env, "proxyadmin", "proxy-pass-1")

        # GET forwards query string, method and authenticated platform token.
        response = env.client.get(
            f"/api/admin/stations/{station['slug']}/tracks?limit=5&sort=asc",
            headers=headers,
        )
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["path"] == "/api/admin/tracks"
        assert body["query"] == "limit=5&sort=asc"
        call = env.station.calls[-1]
        expected_token = station_token(env, station["id"])
        assert expected_token != env.internal_token
        assert call["headers"].get("x-vd-platform-token") == expected_token
        assert call["headers"].get("x-vd-account-id") == admin_id
        assert call["headers"].get("x-vd-station-slug") == "proxy-radio"
        assert "cookie" not in call["headers"]
        assert "x-csrf-token" not in call["headers"]

        # Mutation requires platform CSRF; once provided, JSON body is forwarded
        # and client cookie/CSRF never reach the station backend.
        no_csrf = env.client.post(
            f"/api/admin/stations/{station['slug']}/mutate?q=1",
            json={"hello": "world"},
        )
        assert no_csrf.status_code == 403
        mutated = env.client.post(
            f"/api/admin/stations/{station['slug']}/mutate?q=1",
            headers=headers,
            json={"hello": "world"},
        )
        assert mutated.status_code == 200, mutated.text
        mdata = mutated.json()
        assert mdata["method"] == "POST"
        assert mdata["path"] == "/api/admin/mutate"
        assert mdata["query"] == "q=1"
        assert mdata["json"] == {"hello": "world"}
        assert mdata["saw_cookie"] is False
        assert mdata["saw_csrf"] is False
        assert mdata["saw_platform_token"] == expected_token
        assert mdata["account_id"] == admin_id
        assert mdata["station_slug"] == "proxy-radio"

        # Export/download streaming keeps content type and disposition.
        download = env.client.get(
            f"/api/admin/stations/{station['slug']}/tracks/trk1/download",
            headers=headers,
        )
        assert download.status_code == 200
        assert download.content == b"ID3-download-bytes"
        assert download.headers["content-type"].startswith("audio/mpeg")
        assert "attachment" in download.headers["content-disposition"]

        # SSE stream semantics are preserved through the proxy.
        events = env.client.get(
            f"/api/admin/stations/{station['slug']}/items/events", headers=headers
        )
        assert events.status_code == 200
        assert "text/event-stream" in events.headers["content-type"]
        assert "data: first" in events.text and "data: second" in events.text

        # Admin has no access to stations not assigned (any method).
        assert (
            env.client.get(
                f"/api/admin/stations/{other['slug']}/tracks", headers=headers
            ).status_code
            == 403
        )
        assert (
            env.client.post(
                f"/api/admin/stations/{other['slug']}/mutate",
                headers=headers,
                json={},
            ).status_code
            == 403
        )
        assert (
            env.client.delete(
                f"/api/admin/stations/{other['slug']}/tracks/x", headers=headers
            ).status_code
            == 403
        )
        # Unknown slug and direct station-id tampering are rejected.
        assert env.client.get("/api/admin/stations/st_000000000000/config", headers=headers).status_code == 404
        assert (
            env.client.get(
                f"/api/admin/stations/{station['slug']}/../other-radio/config",
                headers=headers,
            ).status_code
            in (403, 404)
        )

        # Global/platform-only endpoints in the old station backend are blocked
        # for ordinary admins but remain available to the platform owner.
        before_calls = len(env.station.calls)
        for blocked in (
            "settings/origins",
            "settings/anu",
            "settings/qrng",
        ):
            denied = env.client.get(
                f"/api/admin/stations/{station['slug']}/{blocked}", headers=headers
            )
            assert denied.status_code == 403, blocked
            assert denied.json()["detail"]["code"] == "platform_endpoint_forbidden"
        assert len(env.station.calls) == before_calls
        owner_headers = as_user(env, OWNER_USERNAME, OWNER_PASSWORD)
        owner_proxy = env.client.get(
            f"/api/admin/stations/{station['slug']}/settings/origins",
            headers=owner_headers,
        )
        assert owner_proxy.status_code == 200
        assert owner_proxy.json()["owner_only"] is True

        # Revocation removes access immediately (new requests 403) and active
        # SSE checks fail as soon as the ACL changes.
        assert _acl_still_allowed(env.settings, admin_id, station["id"]) is True
        headers = as_user(env, "proxyadmin", "proxy-pass-1")
        assert (
            env.client.get(
                f"/api/admin/stations/{station['slug']}/tracks", headers=headers
            ).status_code
            == 200
        )

        # Slow SSE: revoke the assignment while the request is in flight.
        admin_cookie = env.client.cookies.get("vd_session")
        assert admin_cookie
        result_holder = {}

        def revoke_soon():
            time.sleep(0.25)
            conn = db.open_db(env.settings)
            try:
                with db.transaction(conn):
                    conn.execute(
                        "DELETE FROM station_admins WHERE account_id = ? AND station_id = ?",
                        (admin_id, station["id"]),
                    )
            finally:
                conn.close()

        timer = threading.Thread(target=revoke_soon, daemon=True)
        timer.start()
        streamed = env.client.get(
            f"/api/admin/stations/{station['slug']}/slow-events", headers=headers
        )
        timer.join(timeout=3)
        result_holder["text"] = streamed.text
        assert streamed.status_code == 200
        # The stream ends at the next ACL check; no post-revocation data is sent.
        assert "data: second" not in result_holder["text"]
        assert _acl_still_allowed(env.settings, admin_id, station["id"]) is False
        assert (
            env.client.get(
                f"/api/admin/stations/{station['slug']}/tracks", headers=headers
            ).status_code
            == 403
        )

        # Account revocation invalidates sessions entirely.
        conn = db.open_db(env.settings)
        try:
            # Reassign so this checks session revocation, not station ACL.
            now = env.clock.now().isoformat().replace("+00:00", "Z")
            conn.execute(
                "INSERT OR IGNORE INTO station_admins(account_id, station_id, granted_at) "
                "VALUES(?, ?, ?)",
                (admin_id, station["id"], now),
            )
            conn.commit()
        finally:
            conn.close()
        owner_headers = as_user(env, OWNER_USERNAME, OWNER_PASSWORD)
        # Account block invalidates sessions entirely.
        conn = db.open_db(env.settings)
        try:
            admin_revision = int(
                conn.execute(
                    "SELECT revision FROM accounts WHERE id = ?", (admin_id,)
                ).fetchone()["revision"]
            )
        finally:
            conn.close()
        revoked = env.client.post(
            f"/api/platform/accounts/{admin_id}/block",
            headers=owner_headers,
            json={"revision": admin_revision},
        )
        assert revoked.status_code == 200
        # Reuse the revoked admin's original session cookie explicitly.
        env.client.cookies.clear()
        env.client.cookies.set("vd_session", admin_cookie)
        assert (
            env.client.get(
                f"/api/admin/stations/{station['slug']}/tracks", headers=headers
            ).status_code
            == 401
        )


def test_public_proxy_rejects_encoded_traversal_and_unsafe_paths(tmp_path):
    from app.platform.routes_public import _public_proxy_path

    with platform_env(tmp_path) as env:
        station = create_station(
            env, name="Safe Public", slug="safe-public",
            icon="Orbit", color="#B9A5E8"
        )["station"]
        slug = station["slug"]
        # Direct validation rejects dot/encoded/empty/extra segments.
        for bad in (
            "",
            "now-playing/",
            "/now-playing",
            "settings",
            "cover/../api/admin/tracks",
            "cover/%2e%2e/server",
            "cover/.",
            "cover/..",
            "cover/trk.1",
            "cover/trk1/extra",
            "cover//trk1",
            "cover/trk%2f1",
            "playlist-cover/../x",
            "cover/trk1\\..",
        ):
            assert _public_proxy_path(bad) is None, bad
        assert _public_proxy_path("now-playing") == "now-playing"
        assert _public_proxy_path("cover/trk_1-a") == "cover/trk_1-a"

        env.station.calls.clear()
        encoded_paths = (
            f"/api/public/stations/{slug}/cover/%2e%2e/%2e%2e/api/admin/tracks",
            f"/api/public/stations/{slug}/cover/%2e%2e%2f%2e%2e%2fapi%2fadmin%2ftracks",
            f"/api/public/stations/{slug}/cover/%2E%2E%2Fapi%2Fadmin%2Fsettings",
            f"/api/public/stations/{slug}/cover/..%2f..%2fapi%2fadmin%2ftracks",
            f"/api/public/stations/{slug}/cover/%5c..%5capi%5cadmin%5ctracks",
            f"/api/public/stations/{slug}/cover/%2e",
            f"/api/public/stations/{slug}/cover/trk1%2f..%2fadmin",
            f"/api/public/stations/{slug}/playlist-cover/%2e%2e/%2e%2e/api/admin/tracks",
            f"/api/public/stations/{slug}/events%2f..%2f..",
        )
        for path in encoded_paths:
            response = env.client.get(path)
            assert response.status_code in (404, 403), (path, response.status_code)
            assert response.headers.get("content-type", "").startswith("application/json") or response.status_code == 404
        # No traversal ever reached the station admin catch-all.
        assert env.station.calls == []
        # Valid public cover still works.
        ok = env.client.get(f"/api/public/stations/{slug}/cover/trk1")
        assert ok.status_code == 200
        assert ok.content == env.station.cover_bytes


def test_admin_proxy_rejects_encoded_traversal_and_settings_bypass(tmp_path):
    from app.platform.urls import safe_relative_rest

    for bad in (
        "%73ettings",
        "%2573ettings",
        "%2573ettings%252Fanu",
        "settings%2fanu",
        "cover/../settings",
        "cover//track",
        "/settings",
        "settings/",
        "a/./b",
        "track\\evil",
        "track\x00evil",
        "x%2e%2e/y",
    ):
        try:
            safe_relative_rest(bad)
        except ValueError:
            pass
        else:
            raise AssertionError(f"unsafe rest accepted: {bad!r}")
    assert safe_relative_rest("tracks/trk1") == "tracks/trk1"
    assert safe_relative_rest("settings/origins") == "settings/origins"

    with platform_env(tmp_path) as env:
        station = create_station(
            env, name="Admin Bypass", slug="admin-bypass",
            icon="Orbit", color="#B9A5E8"
        )["station"]
        slug = station["slug"]
        create_admin(
            env, "bypassadmin", "bypass-pass-1", station_ids=[station["id"]]
        )
        admin_headers = as_user(env, "bypassadmin", "bypass-pass-1")
        env.station.calls.clear()
        encoded_paths = (
            f"/api/admin/stations/{slug}/%2573ettings",
            f"/api/admin/stations/{slug}/%73ettings",
            f"/api/admin/stations/{slug}/%2573ettings%252Fanu",
            f"/api/admin/stations/{slug}/%73ettings%2Fanu",
            f"/api/admin/stations/{slug}/%2573ettings%252Forigins",
            f"/api/admin/stations/{slug}/..%2fsettings",
            f"/api/admin/stations/{slug}/%2e%2e%2f%2e%2e%2fsettings",
            f"/api/admin/stations/{slug}/%5csettings",
            f"/api/admin/stations/{slug}/tracks%2f..%2fsettings",
        )
        for path in encoded_paths:
            for method, headers in (
                ("get", admin_headers),
                ("put", admin_headers),
                ("post", admin_headers),
                ("patch", admin_headers),
            ):
                kwargs = {"headers": admin_headers}
                if method != "get":
                    kwargs["json"] = {"bitrate": 320}
                response = getattr(env.client, method)(path, **kwargs)
                assert 400 <= response.status_code < 500, (
                    method,
                    path,
                    response.status_code,
                    response.text,
                )
        # No encoded path ever reached the station runtime.
        assert env.station.calls == []

        # Normalized case/obfuscation without percent encoding is checked on
        # the decoded rest: settings subtree mutations are blocked for every
        # role; owner GET remains available for legacy read-only origins.
        env.owner_headers = as_user(env, OWNER_USERNAME, OWNER_PASSWORD)
        for method in ("put", "post", "patch"):
            blocked = getattr(env.client, method)(
                f"/api/admin/stations/{slug}/SETTINGS",
                headers=env.owner_headers,
                json={"bitrate": 320},
            )
            assert blocked.status_code == 403
            assert blocked.json()["detail"]["code"] == "settings_managed_by_platform"
        nested_blocked = env.client.put(
            f"/api/admin/stations/{slug}/settings/default_playlist_id",
            headers=env.owner_headers,
            json={"default_playlist_id": "library"},
        )
        assert nested_blocked.status_code == 403
        assert nested_blocked.json()["detail"]["code"] == "settings_managed_by_platform"
        owner_read = env.client.get(
            f"/api/admin/stations/{slug}/SETTINGS/origins",
            headers=env.owner_headers,
        )
        assert owner_read.status_code == 200
        # The blocked mutations never reach the catch-all station backend.
        assert all(call["path"] != "/api/admin/settings" for call in env.station.calls)
        # Valid admin path still proxies.
        env.station.calls.clear()
        ok = env.client.get(
            f"/api/admin/stations/{slug}/tracks", headers=env.owner_headers
        )
        assert ok.status_code == 200
        assert env.station.calls[-1]["path"] == "/api/admin/tracks"
