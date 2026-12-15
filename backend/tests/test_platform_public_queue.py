"""UX-03: platform public queue proxy allowlist, origins and isolation."""

from __future__ import annotations

from tests.test_platform_support import create_station, db_conn, platform_env


QUEUE_KEYS = {"queue_revision", "server_time", "stopped", "items"}
ITEM_KEYS = {"position", "title", "artist", "duration", "cover_url"}


def _queue_payload(slug: str, titles: list[str], revision: int = 3) -> dict:
    return {
        "queue_revision": revision,
        "server_time": "2026-12-14T10:00:00Z",
        "stopped": False,
        "items": [
            {
                "position": index,
                "title": title,
                "artist": f"{slug} artist {index}",
                "duration": 100.0 + index,
                "cover_url": f"https://old.example/api/public/cover/{slug}-t{index}?v={index + 1}",
            }
            for index, title in enumerate(titles)
        ],
    }


def test_public_queue_proxy_rewrite_origins_cors_and_no_store(tmp_path):
    with platform_env(tmp_path) as env:
        station = create_station(
            env,
            name="Queue One",
            slug="queue-one",
            icon="Orbit",
            color="#B9A5E8",
        )["station"]
        slug = station["slug"]
        env.station.public_queue_payload = {
            "queue_revision": 7,
            "server_time": "2026-12-14T10:00:00Z",
            "stopped": False,
            "items": [
                {
                    "position": 0,
                    "title": "Queue One Track",
                    "artist": "Artist",
                    "duration": 120.0,
                    "cover_url": "https://old.example/api/public/cover/trk2?v=3",
                },
                {
                    "position": 1,
                    "title": "Queue Two Track",
                    "artist": None,
                    "duration": 180.0,
                    "cover_url": "/api/public/cover/trk3",
                },
                {
                    "position": 2,
                    "title": "Queue Three Track",
                    "artist": "Third",
                    "duration": 60.0,
                    "cover_url": (
                        "https://old.example/api/public/stations/"
                        "old-slug/cover/trk4?v=5"
                    ),
                },
            ],
        }
        quota_before = db_conn(env)["quota"]

        response = env.client.get(
            f"/api/public/stations/{slug}/queue?probe=1"
        )
        assert response.status_code == 200, response.text
        assert response.headers["cache-control"] == "no-store"
        assert response.headers["content-type"].startswith("application/json")
        data = response.json()
        assert set(data) == QUEUE_KEYS
        assert data["queue_revision"] == 7
        assert data["stopped"] is False
        assert data["items"][0] == {
            "position": 0,
            "title": "Queue One Track",
            "artist": "Artist",
            "duration": 120.0,
            "cover_url": (
                "https://radio.example.test/api/public/stations/"
                "queue-one/cover/trk2?v=3"
            ),
        }
        assert data["items"][1]["cover_url"] == (
            "https://radio.example.test/api/public/stations/"
            "queue-one/cover/trk3"
        )
        assert data["items"][2]["cover_url"] == (
            "https://radio.example.test/api/public/stations/"
            "queue-one/cover/trk4?v=5"
        )
        for item in data["items"]:
            assert set(item) == ITEM_KEYS
        assert env.station.calls == []
        assert db_conn(env)["quota"] == quota_before
        call = env.station.public_queue_calls[-1]
        assert call["method"] == "GET"
        assert call["slug"] == slug
        assert call["path"] == "/api/public/queue"
        assert call["query"] == "probe=1"

        # HEAD is supported with the same no-store headers and no body.
        head = env.client.head(f"/api/public/stations/{slug}/queue")
        assert head.status_code == 200
        assert head.content == b""
        assert head.headers["cache-control"] == "no-store"
        assert env.station.public_queue_calls[-1]["method"] == "HEAD"

        # The reserve origin keeps the same slug and rewrites covers to reserve.
        reserve = env.client.get(
            f"/api/public/stations/{slug}/queue",
            headers={"Host": "reserve.example.test"},
        )
        assert reserve.status_code == 200, reserve.text
        reserve_data = reserve.json()
        assert reserve_data["items"][0]["cover_url"].startswith(
            "https://reserve.example.test/api/public/stations/queue-one/cover/"
        )
        assert reserve_data["items"][0]["title"] == "Queue One Track"

        # Hidden stations stay available through the direct public URL.
        hidden = env.client.put(
            f"/api/admin/stations/{slug}/config",
            headers=env.owner_headers,
            json={"revision": 1, "visible": False},
        )
        assert hidden.status_code == 200, hidden.text
        hidden_queue = env.client.get(f"/api/public/stations/{slug}/queue")
        assert hidden_queue.status_code == 200
        assert hidden_queue.json()["items"][0]["title"] == "Queue One Track"

        # Cross-origin public read from another allowed origin is narrow CORS.
        env.client.cookies.clear()
        cross = env.client.get(
            f"/api/public/stations/{slug}/queue",
            headers={
                "Host": "reserve.example.test",
                "Origin": "https://radio.example.test",
            },
        )
        assert cross.status_code == 200, cross.text
        assert cross.headers["access-control-allow-origin"] == "https://radio.example.test"
        assert "access-control-allow-credentials" not in cross.headers
        assert "Origin" in cross.headers.get("vary", "")
        assert cross.headers["cache-control"] == "no-store"
        assert cross.json()["items"][0]["cover_url"].startswith(
            "https://reserve.example.test/api/public/stations/queue-one/cover/"
        )

        untrusted_origin = env.client.get(
            f"/api/public/stations/{slug}/queue",
            headers={
                "Host": "reserve.example.test",
                "Origin": "https://attacker.example.test",
            },
        )
        assert untrusted_origin.status_code == 403
        assert untrusted_origin.json()["detail"]["code"] == "untrusted_origin"

        untrusted_host = env.client.get(
            f"/api/public/stations/{slug}/queue",
            headers={"Host": "attacker.example.test"},
        )
        assert untrusted_host.status_code == 421

        # Unknown slug is an honest 404, never another station's queue.
        assert env.client.get("/api/public/stations/nope/queue").status_code == 404


def test_public_queue_forbidden_paths_and_allowlist():
    from app.platform.routes_public import _public_proxy_path

    for bad in (
        "",
        "queue/",
        "/queue",
        "queue/extra",
        "queue/../api/admin/tracks",
        "queue/%2e%2e/server",
        "queue%2f..%2fnow-playing",
        "queue?x=1",
        "queue#frag",
        "queue\\..\\admin",
        "queue//next",
    ):
        assert _public_proxy_path(bad) is None, bad
    assert _public_proxy_path("queue") == "queue"


def test_public_queue_rejects_encoded_traversal_without_touching_station(tmp_path):
    with platform_env(tmp_path) as env:
        station = create_station(
            env,
            name="Safe Queue",
            slug="safe-queue",
            icon="Orbit",
            color="#B9A5E8",
        )["station"]
        slug = station["slug"]
        env.station.calls.clear()
        env.station.public_queue_calls.clear()
        paths = (
            f"/api/public/stations/{slug}/queue/extra",
            f"/api/public/stations/{slug}/queue/%2e%2e/%2e%2e/api/admin/tracks",
            f"/api/public/stations/{slug}/queue/%2e%2e%2fapi%2fadmin%2fsettings",
            f"/api/public/stations/{slug}/queue/..%2f..%2fapi%2fadmin%2ftracks",
            f"/api/public/stations/{slug}/queue%2f..%2fnow-playing",
            f"/api/public/stations/{slug}/queue/%5c..%5capi%5cadmin%5ctracks",
        )
        for path in paths:
            response = env.client.get(path)
            assert response.status_code in (404, 403), (path, response.status_code)
        assert env.station.public_queue_calls == []
        assert env.station.calls == []
        assert env.client.get(f"/api/public/stations/{slug}/queue").status_code == 200


def test_public_queue_isolated_between_stations_and_reserve_fallback(tmp_path):
    with platform_env(tmp_path) as env:
        alpha = create_station(
            env,
            name="Alpha Radio",
            slug="alpha",
            icon="Orbit",
            color="#B9A5E8",
        )["station"]
        beta = create_station(
            env,
            name="Beta Radio",
            slug="beta",
            icon="Star",
            color="#93D18D",
        )["station"]
        env.station.public_queue_by_slug = {
            "alpha": _queue_payload("alpha", ["Alpha One", "Alpha Two"], revision=11),
            "beta": _queue_payload("beta", ["Beta One"], revision=22),
        }

        alpha_queue = env.client.get("/api/public/stations/alpha/queue")
        assert alpha_queue.status_code == 200, alpha_queue.text
        alpha_data = alpha_queue.json()
        assert [item["title"] for item in alpha_data["items"]] == [
            "Alpha One",
            "Alpha Two",
        ]
        assert alpha_data["queue_revision"] == 11
        assert all(
            "/api/public/stations/alpha/cover/" in item["cover_url"]
            for item in alpha_data["items"]
        )
        assert "Beta" not in alpha_queue.text
        assert beta["slug"] not in alpha_queue.text

        beta_queue = env.client.get("/api/public/stations/beta/queue")
        assert beta_queue.status_code == 200, beta_queue.text
        beta_data = beta_queue.json()
        assert [item["title"] for item in beta_data["items"]] == ["Beta One"]
        assert beta_data["queue_revision"] == 22
        assert beta_data["items"][0]["cover_url"].startswith(
            "https://radio.example.test/api/public/stations/beta/cover/"
        )
        assert "Alpha" not in beta_queue.text
        assert alpha["slug"] not in beta_queue.text

        # Simulate the primary origin failing while the reserve origin serves
        # the same station slug with reserve-scoped covers.
        env.station.public_queue_fail_origins.add("https://radio.example.test")
        primary_failed = env.client.get(
            "/api/public/stations/alpha/queue",
            headers={"Host": "radio.example.test"},
        )
        assert primary_failed.status_code == 503
        assert primary_failed.headers["cache-control"] == "no-store"
        assert "Alpha One" not in primary_failed.text

        reserve = env.client.get(
            "/api/public/stations/alpha/queue",
            headers={"Host": "reserve.example.test"},
        )
        assert reserve.status_code == 200, reserve.text
        reserve_data = reserve.json()
        assert reserve_data["queue_revision"] == 11
        assert [item["title"] for item in reserve_data["items"]] == [
            "Alpha One",
            "Alpha Two",
        ]
        assert all(
            item["cover_url"].startswith(
                "https://reserve.example.test/api/public/stations/alpha/cover/"
            )
            for item in reserve_data["items"]
        )
        assert "Beta One" not in reserve.text
        requested_slugs = [call["slug"] for call in env.station.public_queue_calls]
        assert requested_slugs[-1] == "alpha"
        assert set(requested_slugs) == {"alpha", "beta"}
