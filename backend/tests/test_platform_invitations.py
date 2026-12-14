"""Invitation and password-reset lifecycle tests."""

from __future__ import annotations

from app.platform import db
from tests.test_platform_support import (
    OWNER_PASSWORD,
    OWNER_USERNAME,
    create_admin,
    create_station,
    login,
    platform_env,
)


def _create_invitation(env, **body):
    response = env.client.post(
        "/api/platform/invitations", headers=env.owner_headers, json=body
    )
    assert response.status_code == 201, response.text
    return response.json()


def test_invitation_links_validation_and_public_info(tmp_path):
    with platform_env(tmp_path) as env:
        station = create_station(env, name="Gamma", slug="gamma")["station"]
        payload = _create_invitation(
            env,
            station_ids=[station["id"]],
            can_create=False,
            ttl_hours=24,
        )
        token = payload["token"]
        links = payload["links"]
        assert len(links["all"]) == 2
        origins = {item["origin"] for item in links["all"]}
        assert origins == {"https://radio.example.test", "https://reserve.example.test"}
        assert all(token in item["url"] for item in links["all"])
        assert links["primary"].startswith("https://radio.example.test/invite/")
        assert links["reserve"].startswith("https://reserve.example.test/invite/")
        assert payload["url"] == links["primary"]
        assert payload["primary_url"] == links["primary"]
        assert payload["reserve_url"] == links["reserve"]
        assert payload["expires_at"] == payload["invitation"]["expires_at"]
        assert links["primary_link"]["api_url"].endswith(f"/api/invitations/{token}")
        assert links["reserve_link"]["api_url"].endswith(f"/api/invitations/{token}")
        assert payload["invitation"]["state"] == "pending"
        assert payload["invitation"]["station_ids"] == [station["id"]]
        assert payload["invitation"]["ttl_hours"] == 24

        # Token is stored only as a hash and is not in invitation lists.
        conn = db.open_db(env.settings)
        try:
            row = conn.execute(
                "SELECT * FROM invitations WHERE id = ?",
                (payload["invitation"]["id"],),
            ).fetchone()
            assert row["token_hash"] != token
            assert token not in row["token_hash"]
        finally:
            conn.close()
        listing = env.client.get("/api/platform/invitations").json()
        assert len(listing["invitations"]) == 1
        assert "token" not in listing["invitations"][0]
        assert "token_hash" not in listing["invitations"][0]

        public = env.client.get(f"/api/invitations/{token}")
        assert public.status_code == 200
        assert public.json()["state"] == "pending"
        assert public.json()["stations"][0]["slug"] == "gamma"
        assert env.client.get("/api/invitations/not-a-token").status_code == 404

        # Invalid TTL and an empty invitation without create permission fail.
        bad_ttl = env.client.post(
            "/api/platform/invitations",
            headers=env.owner_headers,
            json={"station_ids": [station["id"]], "ttl_hours": 12},
        )
        assert bad_ttl.status_code == 422
        empty = env.client.post(
            "/api/platform/invitations",
            headers=env.owner_headers,
            json={"station_ids": [], "can_create": False},
        )
        assert empty.status_code == 422
        unknown = env.client.post(
            "/api/platform/invitations",
            headers=env.owner_headers,
            json={"station_ids": ["st_missing"], "can_create": False},
        )
        assert unknown.status_code == 422

        # Default TTL is 72 hours; invite with create permission but no stations.
        create_only = _create_invitation(env, station_ids=[], can_create=True)
        assert create_only["invitation"]["ttl_hours"] == 72
        assert create_only["invitation"]["can_create"] is True
        # Seven days is accepted.
        long_inv = _create_invitation(
            env, station_ids=[station["id"]], can_create=True, ttl_hours=168
        )
        assert long_inv["invitation"]["ttl_hours"] == 168


def test_invitation_accept_is_atomic_single_use_and_grants_acl(tmp_path):
    with platform_env(tmp_path) as env:
        station = create_station(env, name="Delta", slug="delta")["station"]
        payload = _create_invitation(
            env, station_ids=[station["id"]], can_create=True, ttl_hours=72
        )
        token = payload["token"]
        # Existing username: conflict must NOT consume the invitation.
        create_admin(env, "taken", "taken-pass-1")
        conflict = env.client.post(
            f"/api/invitations/{token}/accept",
            json={"username": "taken", "password": "new-pass-123"},
        )
        assert conflict.status_code == 409
        assert env.client.get(f"/api/invitations/{token}").status_code == 200

        mismatch = env.client.post(
            f"/api/invitations/{token}/accept",
            json={
                "username": "newadmin",
                "password": "new-pass-123",
                "password_confirm": "other-pass-123",
            },
        )
        assert mismatch.status_code == 422
        assert env.client.get(f"/api/invitations/{token}").status_code == 200

        accepted = env.client.post(
            f"/api/invitations/{token}/accept",
            json={
                "username": "newadmin",
                "password": "new-pass-123",
                "password_confirm": "new-pass-123",
            },
        )
        assert accepted.status_code == 201, accepted.text
        body = accepted.json()
        assert body["user"]["role"] == "admin"
        assert body["user"]["can_create"] is True
        assert body["stations"][0]["id"] == station["id"]
        assert "vd_session=" in accepted.headers.get("set-cookie", "")
        me = env.client.get("/api/auth/me").json()
        assert me["authenticated"] is True
        assert me["user"]["username"] == "newadmin"
        # Creator has ACL to the station.
        cfg = env.client.get(f"/api/admin/stations/{station['slug']}/config")
        assert cfg.status_code == 200
        # Token is single-use.
        replay = env.client.post(
            f"/api/invitations/{token}/accept",
            json={"username": "otheruser", "password": "new-pass-123"},
        )
        assert replay.status_code == 410
        assert env.client.get(f"/api/invitations/{token}").status_code == 410
        state = env.client.get("/api/platform/invitations").json()
        # Current session is admin, not owner; use owner re-login.
        env.client.cookies.clear()
        owner_login = env.client.post(
            "/api/auth/login",
            json={"username": OWNER_USERNAME, "password": OWNER_PASSWORD},
        )
        assert owner_login.status_code == 200
        owner_headers = {"X-CSRF-Token": owner_login.json()["csrf_token"]}
        env.owner_headers = owner_headers
        listing = env.client.get("/api/platform/invitations", headers=owner_headers).json()
        assert listing["invitations"][0]["state"] == "accepted"
        assert listing["invitations"][0]["accepted_by"] == "newadmin"

        # Short POST /api/invitations/{token} alias works for a create-only invite.
        second = _create_invitation(env, station_ids=[], can_create=True)
        created = env.client.post(
            f"/api/invitations/{second['token']}",
            json={"username": "creator2", "password": "creator2-pass"},
        )
        assert created.status_code == 201
        assert created.json()["user"]["can_create"] is True
        assert created.json()["stations"] == []
        # And that account may create a station, gaining its ACL.
        csrf = created.json()["csrf_token"]
        new_station = env.client.post(
            "/api/admin/stations",
            headers={"X-CSRF-Token": csrf},
            json={"name": "Created By Admin", "icon": "Wave" if False else "Waves", "color": "#9BB8F5"},
        )
        assert new_station.status_code == 201, new_station.text
        assert new_station.json()["station"]["slug"] == "created-by-admin"


def test_invitation_expiry_and_revocation(tmp_path):
    with platform_env(tmp_path) as env:
        station = create_station(env, name="Epsilon", slug="epsilon")["station"]
        payload = _create_invitation(env, station_ids=[station["id"]], ttl_hours=24)
        token = payload["token"]
        env.clock.advance(24 * 3600 + 1)
        expired = env.client.get(f"/api/invitations/{token}")
        assert expired.status_code == 410
        assert expired.json()["detail"]["state"] == "expired"
        accept = env.client.post(
            f"/api/invitations/{token}/accept",
            json={"username": "late", "password": "late-pass-123"},
        )
        assert accept.status_code == 410

        active = _create_invitation(env, station_ids=[station["id"]], ttl_hours=72)
        revoked = env.client.delete(
            f"/api/platform/invitations/{active['invitation']['id']}",
            headers=env.owner_headers,
        )
        assert revoked.status_code == 200
        assert revoked.json()["invitation"]["state"] == "revoked"
        assert env.client.get(f"/api/invitations/{active['token']}").status_code == 410
        # Revoking twice is a conflict, not silent success.
        again = env.client.delete(
            f"/api/platform/invitations/{active['invitation']['id']}",
            headers=env.owner_headers,
        )
        assert again.status_code == 409


def test_password_reset_single_use_expiry_and_session_invalidation(tmp_path):
    with platform_env(tmp_path) as env:
        station = create_station(env, name="Zeta", slug="zeta")["station"]
        admin_id = create_admin(
            env, "resetme", "old-pass-123", station_ids=[station["id"]]
        )
        # Admin logs in (session must be invalidated by the reset).
        admin_csrf = login(env, "resetme", "old-pass-123")
        assert admin_csrf
        env.client.cookies.clear()
        owner_login = env.client.post(
            "/api/auth/login",
            json={"username": OWNER_USERNAME, "password": OWNER_PASSWORD},
        )
        owner_headers = {"X-CSRF-Token": owner_login.json()["csrf_token"]}
        created = env.client.post(
            f"/api/platform/accounts/{admin_id}/reset-password", headers=owner_headers
        )
        assert created.status_code == 201, created.text
        payload = created.json()
        token = payload["token"]
        links = payload["links"]
        assert len(links["all"]) == 2
        assert all(token in item["url"] for item in links["all"])
        assert links["primary"].startswith("https://radio.example.test/reset/")
        assert links["reserve"].startswith("https://reserve.example.test/reset/")
        assert payload["primary_url"] == links["primary"]
        assert payload["reserve_url"] == links["reserve"]
        assert payload["expires_at"] == payload["reset"]["expires_at"]
        assert token not in str(payload["reset"])
        conn = db.open_db(env.settings)
        try:
            row = conn.execute(
                "SELECT * FROM password_reset_tokens WHERE id = ?",
                (payload["reset"]["id"],),
            ).fetchone()
            assert row["token_hash"] != token
            live_sessions = conn.execute(
                "SELECT COUNT(*) AS c FROM sessions WHERE account_id = ?", (admin_id,)
            ).fetchone()["c"]
            assert live_sessions >= 1
        finally:
            conn.close()

        info = env.client.get(f"/api/password-reset/{token}")
        assert info.status_code == 200
        assert info.json()["username"] == "resetme"

        mismatch = env.client.post(
            f"/api/password-reset/{token}",
            json={"password": "new-pass-456", "password_confirm": "different-456"},
        )
        assert mismatch.status_code == 422
        assert env.client.get(f"/api/password-reset/{token}").status_code == 200

        consumed = env.client.post(
            f"/api/password-reset/{token}",
            json={"password": "new-pass-456", "password_confirm": "new-pass-456"},
        )
        assert consumed.status_code == 200, consumed.text
        assert consumed.json()["ok"] is True
        # Single-use.
        assert env.client.get(f"/api/password-reset/{token}").status_code == 410
        assert (
            env.client.post(
                f"/api/password-reset/{token}", json={"password": "another-789"}
            ).status_code
            == 410
        )
        # Prior sessions invalidated.
        conn = db.open_db(env.settings)
        try:
            remaining = conn.execute(
                "SELECT COUNT(*) AS c FROM sessions WHERE account_id = ?", (admin_id,)
            ).fetchone()["c"]
            assert remaining == 0
        finally:
            conn.close()
        env.client.cookies.clear()
        assert (
            env.client.post(
                "/api/auth/login",
                json={"username": "resetme", "password": "old-pass-123"},
            ).status_code
            == 401
        )
        assert (
            env.client.post(
                "/api/auth/login",
                json={"username": "resetme", "password": "new-pass-456"},
            ).status_code
            == 200
        )

        # Expired reset link (1 hour TTL).
        env.client.cookies.clear()
        owner_login = env.client.post(
            "/api/auth/login",
            json={"username": OWNER_USERNAME, "password": OWNER_PASSWORD},
        )
        owner_headers = {"X-CSRF-Token": owner_login.json()["csrf_token"]}
        env.owner_headers = owner_headers
        second = env.client.post(
            f"/api/platform/accounts/{admin_id}/reset-password", headers=owner_headers
        ).json()
        env.clock.advance(3600 + 1)
        expired = env.client.get(f"/api/password-reset/{second['token']}")
        assert expired.status_code == 410
        assert expired.json()["detail"]["state"] == "expired"
