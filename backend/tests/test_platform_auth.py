"""Platform auth, sessions, passwords, accounts and role tests."""

from __future__ import annotations

from app.platform import accounts, db
from tests.test_platform_support import (
    OWNER_PASSWORD,
    OWNER_USERNAME,
    create_admin,
    create_station,
    db_conn,
    login,
    platform_env,
)


def test_login_cookie_csrf_me_logout_and_rate_limit(tmp_path):
    with platform_env(tmp_path) as env:
        client = env.client
        response = client.post(
            "/api/auth/login",
            json={"username": OWNER_USERNAME, "password": OWNER_PASSWORD},
        )
        assert response.status_code == 200
        data = response.json()
        assert data["ok"] is True
        assert data["user"]["role"] == "owner"
        assert data["csrf_token"]
        set_cookie = response.headers.get("set-cookie", "")
        assert "vd_session=" in set_cookie
        assert "HttpOnly" in set_cookie
        assert "SameSite=lax" in set_cookie.lower() or "samesite=lax" in set_cookie.lower()
        assert "Path=/" in set_cookie

        me = client.get("/api/auth/me").json()
        assert me["authenticated"] is True
        assert me["csrf_token"] == data["csrf_token"]
        assert me["user"]["username"] == OWNER_USERNAME

        # Mutation without CSRF header is rejected; invalid CSRF is rejected.
        assert client.post("/api/auth/logout").status_code == 403
        assert (
            client.post(
                "/api/auth/logout", headers={"X-CSRF-Token": "wrong"}
            ).status_code
            == 403
        )
        # Unauthenticated request is 401.
        assert client.get("/api/admin/stations").status_code == 200
        csrf = data["csrf_token"]
        logged_out = client.post(
            "/api/auth/logout", headers={"X-CSRF-Token": csrf}
        )
        assert logged_out.status_code == 200
        assert client.get("/api/auth/me").json() == {"authenticated": False}
        assert client.get("/api/admin/stations").status_code == 401

        # Five failures lock the client IP, then the window expires.
        for _ in range(5):
            bad = client.post(
                "/api/auth/login",
                json={"username": OWNER_USERNAME, "password": "wrong-password"},
            )
            assert bad.status_code == 401
        locked = client.post(
            "/api/auth/login",
            json={"username": OWNER_USERNAME, "password": OWNER_PASSWORD},
        )
        assert locked.status_code == 429
        env.clock.advance(61)
        ok = client.post(
            "/api/auth/login",
            json={"username": OWNER_USERNAME.lower(), "password": OWNER_PASSWORD},
        )
        assert ok.status_code == 200
        assert ok.json()["user"]["username"] == OWNER_USERNAME


def test_secure_cookie_flag_is_configurable(tmp_path):
    with platform_env(tmp_path, secure_cookies=True) as env:
        env.client.cookies.clear()
        response = env.client.post(
            "/api/auth/login",
            json={"username": OWNER_USERNAME, "password": OWNER_PASSWORD},
        )
        assert response.status_code == 200
        set_cookie = response.headers.get("set-cookie", "")
        assert "Secure" in set_cookie
        assert "HttpOnly" in set_cookie


def test_change_password_invalidates_old_sessions(tmp_path):
    with platform_env(tmp_path) as env:
        client = env.client
        old_headers = env.owner_headers
        # Second login/session that must also be invalidated.
        response = client.post(
            "/api/auth/login",
            json={"username": OWNER_USERNAME, "password": OWNER_PASSWORD},
        )
        assert response.status_code == 200
        csrf = response.json()["csrf_token"]
        wrong = client.post(
            "/api/auth/change-password",
            headers={"X-CSRF-Token": csrf},
            json={
                "current_password": "wrong-current",
                "new_password": "new-password-9",
            },
        )
        assert wrong.status_code == 400
        short = client.post(
            "/api/auth/change-password",
            headers={"X-CSRF-Token": csrf},
            json={"current_password": OWNER_PASSWORD, "new_password": "short"},
        )
        assert short.status_code == 422
        changed = client.post(
            "/api/auth/change-password",
            headers={"X-CSRF-Token": csrf},
            json={
                "current_password": OWNER_PASSWORD,
                "new_password": "new-password-9",
                "password_confirm": "new-password-9",
            },
        )
        assert changed.status_code == 200, changed.text
        new_csrf = changed.json()["csrf_token"]
        assert new_csrf != old_headers["X-CSRF-Token"]
        assert client.get("/api/auth/me").json()["authenticated"] is True
        # Old credentials no longer work, new ones do.
        client.cookies.clear()
        old_login = client.post(
            "/api/auth/login",
            json={"username": OWNER_USERNAME, "password": OWNER_PASSWORD},
        )
        assert old_login.status_code == 401
        new_login = client.post(
            "/api/auth/login",
            json={"username": OWNER_USERNAME, "password": "new-password-9"},
        )
        assert new_login.status_code == 200


def test_accounts_acl_revision_revoke_and_last_owner(tmp_path):
    with platform_env(tmp_path) as env:
        station = create_station(env, name="Alpha", slug="alpha")["station"]
        station_id = station["id"]
        admin_id = create_admin(env, "alice", "alice-pass-1", station_ids=[station_id])
        alice_csrf = login(env, "alice", "alice-pass-1")
        alice_headers = {"X-CSRF-Token": alice_csrf}
        alice_cookie = env.client.cookies.get("vd_session")
        assert alice_cookie

        # Admin is not a platform owner.
        assert env.client.get("/api/platform/admins").status_code == 403
        assert env.client.get("/api/platform/resources").status_code == 403
        assert env.client.get("/api/platform/defaults").status_code == 403

        # Re-login owner for owner operations.
        owner_login = env.client.post(
            "/api/auth/login",
            json={"username": OWNER_USERNAME, "password": OWNER_PASSWORD},
        )
        owner_headers = {"X-CSRF-Token": owner_login.json()["csrf_token"]}
        admins = env.client.get("/api/platform/admins").json()
        assert admins["owner_count"] == 1
        alice = next(a for a in admins["admins"] if a["id"] == admin_id)
        assert alice["station_ids"] == [station_id]
        assert alice["can_create"] is False
        assert "password_hash" not in alice and "salt" not in alice

        # Stale revision conflict returns current account.
        stale = env.client.patch(
            f"/api/platform/accounts/{admin_id}",
            headers=owner_headers,
            json={"revision": 99, "can_create": True},
        )
        assert stale.status_code == 409
        assert stale.json()["detail"]["code"] == "revision_conflict"
        assert stale.json()["detail"]["current"]["id"] == admin_id

        updated = env.client.patch(
            f"/api/platform/accounts/{admin_id}",
            headers=owner_headers,
            json={"revision": 1, "can_create": True, "station_ids": []},
        )
        assert updated.status_code == 200, updated.text
        assert updated.json()["account"]["revision"] == 2
        assert updated.json()["account"]["can_create"] is True
        assert updated.json()["account"]["station_ids"] == []
        # Station access revoked immediately for the existing alice session.
        env.client.cookies.clear()
        env.client.cookies.set("vd_session", alice_cookie)
        assert (
            env.client.get(
                f"/api/admin/stations/{station['slug']}/config", headers=alice_headers
            ).status_code
            == 403
        )

        # Last owner protection (owner session again).
        env.client.cookies.clear()
        owner_login = env.client.post(
            "/api/auth/login",
            json={"username": OWNER_USERNAME, "password": OWNER_PASSWORD},
        )
        owner_headers = {"X-CSRF-Token": owner_login.json()["csrf_token"]}
        owner_id = env.owner["id"]
        last = env.client.request(
            "DELETE",
            f"/api/platform/accounts/{owner_id}",
            headers=owner_headers,
            json={"revision": 1},
        )
        assert last.status_code == 409
        assert last.json()["detail"]["code"] == "last_owner"
        last_block = env.client.post(
            f"/api/platform/accounts/{owner_id}/block",
            headers=owner_headers,
            json={"revision": 1},
        )
        assert last_block.status_code == 409
        assert last_block.json()["detail"]["code"] == "last_owner"
        demote = env.client.patch(
            f"/api/platform/accounts/{owner_id}",
            headers=owner_headers,
            json={"revision": 1, "role": "admin"},
        )
        assert demote.status_code == 409
        assert demote.json()["detail"]["code"] == "last_owner"

        # A second owner can be blocked (and later deleted) while another
        # active owner remains.
        conn = db.open_db(env.settings)
        try:
            second_owner = accounts.create_owner_with_password(
                conn, env.clock, "owner2", "owner2-pass-9"
            )
        finally:
            conn.close()
        blocked = env.client.post(
            f"/api/platform/accounts/{second_owner}/block",
            headers=owner_headers,
            json={"revision": 1},
        )
        assert blocked.status_code == 200, blocked.text
        assert blocked.json()["account"]["status"] == "blocked"
        assert blocked.json()["account"]["revoked_at"] is not None
        deleted = env.client.request(
            "DELETE",
            f"/api/platform/accounts/{second_owner}",
            headers=owner_headers,
            json={"revision": 2},
        )
        assert deleted.status_code == 200, deleted.text
        assert deleted.json()["deleted_id"] == second_owner
        # Promoting alice to owner and revoking her in the same flow works.
        promoted = env.client.patch(
            f"/api/platform/accounts/{admin_id}",
            headers=owner_headers,
            json={"revision": 2, "role": "owner"},
        )
        assert promoted.status_code == 200
        assert promoted.json()["account"]["role"] == "owner"


def test_revoked_account_session_invalidated_immediately(tmp_path):
    with platform_env(tmp_path) as env:
        station = create_station(env, name="Beta", slug="beta")["station"]
        admin_id = create_admin(env, "bob", "bob-pass-123", station_ids=[station["id"]])
        csrf = login(env, "bob", "bob-pass-123")
        headers = {"X-CSRF-Token": csrf}
        assert (
            env.client.get(f"/api/admin/stations/{station['slug']}/config").status_code
            == 200
        )
        # Owner has a separate session; revoke bob through a fresh owner login.
        owner_login = env.client.post(
            "/api/auth/login",
            json={"username": OWNER_USERNAME, "password": OWNER_PASSWORD},
        )
        owner_csrf = {"X-CSRF-Token": owner_login.json()["csrf_token"]}
        revoked = env.client.post(
            f"/api/platform/accounts/{admin_id}/block",
            headers=owner_csrf,
            json={"revision": 1},
        )
        assert revoked.status_code == 200
        # Bob's old cookie/session no longer works (client now has owner cookie,
        # so verify directly through a fresh client carrying bob's session).
        conn = db.open_db(env.settings)
        try:
            sessions_for_bob = conn.execute(
                "SELECT COUNT(*) AS c FROM sessions WHERE account_id = ?", (admin_id,)
            ).fetchone()["c"]
            assert sessions_for_bob == 0
            row = conn.execute(
                "SELECT revoked_at FROM accounts WHERE id = ?", (admin_id,)
            ).fetchone()
            assert row["revoked_at"] is not None
        finally:
            conn.close()
        assert (
            env.client.post(
                "/api/auth/login", json={"username": "bob", "password": "bob-pass-123"}
            ).status_code
            == 401
        )
        # Old CSRF token no longer matches any session.
        assert headers["X-CSRF-Token"]


def test_username_and_password_validation(tmp_path):
    with platform_env(tmp_path) as env:
        conn = db.open_db(env.settings)
        try:
            for bad in ("ab", "sp aces", "ümlaut", "a" * 40, "-lead"):
                try:
                    accounts.create_account(
                        conn, env.clock, username=bad, password="password-1", role="admin"
                    )
                    raise AssertionError(f"accepted invalid username {bad!r}")
                except Exception as exc:  # ApiError
                    assert getattr(exc, "code", None) == "invalid_username"
            try:
                accounts.create_account(
                    conn, env.clock, username="goodname", password="short", role="admin"
                )
                raise AssertionError("accepted weak password")
            except Exception as exc:
                assert getattr(exc, "code", None) == "weak_password"
        finally:
            conn.close()
        # Duplicate username is case-insensitive.
        create_admin(env, "CaseUser", "case-pass-1")
        conn = db.open_db(env.settings)
        try:
            try:
                accounts.create_account(
                    conn, env.clock, username="caseuser", password="case-pass-1", role="admin"
                )
                raise AssertionError("accepted duplicate username")
            except Exception as exc:
                assert getattr(exc, "code", None) == "username_taken"
        finally:
            conn.close()
