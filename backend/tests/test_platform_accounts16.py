"""POLISH-16 accounts: block/unblock/delete, last-owner, migration, revocation."""

from __future__ import annotations

import asyncio
import importlib.util
import json
import sqlite3
import threading
import time
from pathlib import Path

import httpx

from app.platform import accounts, db, security
from app.platform.routes_admin import _acl_still_allowed, _require_fresh_station_access
from app.util import ApiError, to_iso
from tests.test_platform_support import (
    OWNER_PASSWORD,
    OWNER_USERNAME,
    create_admin,
    create_station,
    login,
    platform_env,
)


def _account_revision(env, account_id: str) -> int:
    conn = db.open_db(env.settings)
    try:
        row = conn.execute(
            "SELECT revision FROM accounts WHERE id = ?", (account_id,)
        ).fetchone()
        assert row is not None
        return int(row["revision"])
    finally:
        conn.close()


def _owner_headers(env) -> dict:
    # env.client may hold another account's cookie; log in as owner again.
    response = env.client.post(
        "/api/auth/login",
        json={"username": OWNER_USERNAME, "password": OWNER_PASSWORD},
    )
    assert response.status_code == 200, response.text
    return {"X-CSRF-Token": response.json()["csrf_token"]}


def _audit_rows(env, action: str | None = None) -> list[dict]:
    conn = db.open_db(env.settings)
    try:
        if action:
            rows = conn.execute(
                "SELECT * FROM audit_log WHERE action = ? ORDER BY id", (action,)
            ).fetchall()
        else:
            rows = conn.execute("SELECT * FROM audit_log ORDER BY id").fetchall()
        return [dict(row) for row in rows]
    finally:
        conn.close()


def _set_station_on_air(env, station_id: str) -> None:
    conn = db.open_db(env.settings)
    try:
        with db.transaction(conn):
            conn.execute(
                "UPDATE stations SET desired_state = 'playing', observed_state = 'on_air' "
                "WHERE id = ?",
                (station_id,),
            )
    finally:
        conn.close()


def _station_snapshot(env, station_id: str) -> dict:
    conn = db.open_db(env.settings)
    try:
        row = conn.execute(
            "SELECT * FROM stations WHERE id = ?", (station_id,)
        ).fetchone()
        assert row is not None
        return dict(row)
    finally:
        conn.close()


def test_block_preserves_assignments_revokes_credentials_and_unblock_restores_login(
    tmp_path,
):
    with platform_env(tmp_path) as env:
        station = create_station(env, name="Alpha", slug="alpha")["station"]
        station_id = station["id"]
        _set_station_on_air(env, station_id)
        before = _station_snapshot(env, station_id)
        admin_id = create_admin(
            env,
            "alice",
            "alice-pass-1",
            can_create=True,
            station_ids=[station_id],
        )
        owner_headers = _owner_headers(env)
        reset = env.client.post(
            f"/api/platform/accounts/{admin_id}/reset-password",
            headers=owner_headers,
            json={},
        )
        assert reset.status_code == 201, reset.text
        reset_token = reset.json()["token"]

        alice_csrf = login(env, "alice", "alice-pass-1")
        alice_headers = {"X-CSRF-Token": alice_csrf}
        alice_cookie = env.client.cookies.get("vd_session")
        assert alice_cookie
        assert (
            env.client.get(
                f"/api/admin/stations/{station['slug']}/config",
                headers=alice_headers,
            ).status_code
            == 200
        )
        assert env.client.get("/api/platform/admins").status_code == 403
        # Close alice's session on this client by logging in as owner again.
        owner_headers = _owner_headers(env)

        listing = env.client.get("/api/platform/admins").json()
        assert listing["active_count"] == 2
        assert listing["blocked_count"] == 0
        assert listing["owner_count"] == 1
        assert listing["blocked_admins"] == []
        assert all(not a["blocked"] for a in listing["admins"])
        assert all("password_hash" not in a and "salt" not in a for a in listing["admins"])

        # Stale revision is rejected with the current payload.
        stale = env.client.post(
            f"/api/platform/accounts/{admin_id}/block",
            headers=owner_headers,
            json={"revision": 99},
        )
        assert stale.status_code == 409
        assert stale.json()["detail"]["code"] == "revision_conflict"
        assert stale.json()["detail"]["current"]["revision"] == 1

        blocked = env.client.post(
            f"/api/platform/accounts/{admin_id}/block",
            headers=owner_headers,
            json={"revision": 1},
        )
        assert blocked.status_code == 200, blocked.text
        account = blocked.json()["account"]
        assert account["status"] == "blocked"
        assert account["blocked"] is True
        assert account["active"] is False
        assert account["blocked_at"] is not None
        assert account["revoked_at"] == account["blocked_at"]
        assert account["role"] == "admin"
        assert account["can_create"] is True
        assert account["station_ids"] == [station_id]
        assert account["revision"] == 2

        # Retried block is idempotent and keeps the revision.
        retried = env.client.post(
            f"/api/platform/accounts/{admin_id}/block",
            headers=owner_headers,
            json={"revision": 1},
        )
        assert retried.status_code == 200
        assert retried.json()["account"]["revision"] == 2

        conn = db.open_db(env.settings)
        try:
            assert (
                conn.execute(
                    "SELECT COUNT(*) AS c FROM sessions WHERE account_id = ?",
                    (admin_id,),
                ).fetchone()["c"]
                == 0
            )
            assert (
                conn.execute(
                    "SELECT COUNT(*) AS c FROM station_admins WHERE account_id = ?",
                    (admin_id,),
                ).fetchone()["c"]
                == 1
            )
            reset_row = conn.execute(
                "SELECT revoked_at, used_at FROM password_reset_tokens WHERE account_id = ?",
                (admin_id,),
            ).fetchone()
            assert reset_row["revoked_at"] is not None
            assert reset_row["used_at"] is None
        finally:
            conn.close()

        listing = env.client.get("/api/platform/admins").json()
        assert listing["active_count"] == 1
        assert listing["blocked_count"] == 1
        assert any(a["id"] == admin_id for a in listing["blocked_admins"])
        assert all(a["id"] != admin_id for a in listing["admins"])
        blocked_payload = next(
            a for a in listing["blocked_admins"] if a["id"] == admin_id
        )
        assert blocked_payload["station_ids"] == [station_id]
        assert blocked_payload["can_create"] is True
        assert blocked_payload["is_last_owner"] is False

        assert not _acl_still_allowed(env.settings, admin_id, station_id)
        conn = db.open_db(env.settings)
        try:
            try:
                _require_fresh_station_access(conn, admin_id, station_id)
                raise AssertionError("blocked account retained station access")
            except ApiError as exc:
                assert exc.status_code == 403
        finally:
            conn.close()

        # Old cookie and CSRF stop working across every API family.
        env.client.cookies.clear()
        env.client.cookies.set("vd_session", alice_cookie)
        assert env.client.get("/api/auth/me").json() == {"authenticated": False}
        assert env.client.get("/api/admin/stations").status_code == 401
        assert (
            env.client.get(
                f"/api/admin/stations/{station['slug']}/config",
                headers=alice_headers,
            ).status_code
            == 401
        )
        assert env.client.get("/api/platform/admins").status_code == 401
        assert (
            env.client.post(
                "/api/auth/change-password",
                headers=alice_headers,
                json={
                    "current_password": "alice-pass-1",
                    "new_password": "alice-pass-2",
                    "password_confirm": "alice-pass-2",
                },
            ).status_code
            == 401
        )
        assert (
            env.client.get(f"/api/password-reset/{reset_token}").status_code == 410
        )
        assert (
            env.client.post(
                "/api/auth/login",
                json={"username": "alice", "password": "alice-pass-1"},
            ).status_code
            == 401
        )

        owner_headers = _owner_headers(env)
        reset_blocked = env.client.post(
            f"/api/platform/accounts/{admin_id}/reset-password",
            headers=owner_headers,
            json={},
        )
        assert reset_blocked.status_code == 409
        assert reset_blocked.json()["detail"]["code"] == "account_blocked"
        patch_blocked = env.client.patch(
            f"/api/platform/accounts/{admin_id}",
            headers=owner_headers,
            json={"revision": 2, "can_create": False},
        )
        assert patch_blocked.status_code == 409
        assert patch_blocked.json()["detail"]["code"] == "account_blocked"

        # Stale unblock fails; valid unblock restores login but not old sessions.
        stale_unblock = env.client.post(
            f"/api/platform/accounts/{admin_id}/unblock",
            headers=owner_headers,
            json={"revision": 99},
        )
        assert stale_unblock.status_code == 409
        unblocked = env.client.post(
            f"/api/platform/accounts/{admin_id}/unblock",
            headers=owner_headers,
            json={"revision": 2},
        )
        assert unblocked.status_code == 200, unblocked.text
        restored = unblocked.json()["account"]
        assert restored["status"] == "active"
        assert restored["blocked"] is False
        assert restored["revoked_at"] is None
        assert restored["blocked_at"] is None
        assert restored["role"] == "admin"
        assert restored["can_create"] is True
        assert restored["station_ids"] == [station_id]
        assert restored["revision"] == 3

        env.client.cookies.clear()
        env.client.cookies.set("vd_session", alice_cookie)
        assert env.client.get("/api/auth/me").json() == {"authenticated": False}
        assert env.client.get(f"/api/password-reset/{reset_token}").status_code == 410
        env.client.cookies.clear()
        new_csrf = login(env, "alice", "alice-pass-1")
        assert (
            env.client.get(
                f"/api/admin/stations/{station['slug']}/config",
                headers={"X-CSRF-Token": new_csrf},
            ).status_code
            == 200
        )
        assert env.client.get("/api/auth/me").json()["authenticated"] is True

        owner_headers = _owner_headers(env)
        again = env.client.post(
            f"/api/platform/accounts/{admin_id}/unblock",
            headers=owner_headers,
            json={"revision": 3},
        )
        assert again.status_code == 409
        assert again.json()["detail"]["code"] == "account_not_blocked"

        # Audit exists without credentials; station state/on-air was untouched.
        block_audit = _audit_rows(env, "account.block")
        unblock_audit = _audit_rows(env, "account.unblock")
        assert block_audit and unblock_audit
        for row in block_audit + unblock_audit:
            text = json.dumps(row, ensure_ascii=False)
            assert "password_hash" not in text
            assert "salt" not in text
            assert "token_hash" not in text
            assert "alice-pass" not in text
        after = _station_snapshot(env, station_id)
        assert after["desired_state"] == before["desired_state"] == "playing"
        assert after["observed_state"] == before["observed_state"] == "on_air"


def test_delete_hard_deletes_credentials_cleans_references_and_frees_username(
    tmp_path,
):
    with platform_env(tmp_path) as env:
        station = create_station(env, name="Bravo", slug="bravo")["station"]
        station_id = station["id"]
        _set_station_on_air(env, station_id)
        data_dir = Path(_station_snapshot(env, station_id)["data_dir"])
        music = data_dir / "music" / "track.mp3"
        music.parent.mkdir(parents=True, exist_ok=True)
        music.write_bytes(b"ID3-test-audio")
        before = _station_snapshot(env, station_id)

        admin_id = create_admin(
            env,
            "dave",
            "dave-pass-123",
            can_create=True,
            station_ids=[station_id],
        )
        owner_headers = _owner_headers(env)
        reset = env.client.post(
            f"/api/platform/accounts/{admin_id}/reset-password",
            headers=owner_headers,
            json={},
        )
        assert reset.status_code == 201
        dave_csrf = login(env, "dave", "dave-pass-123")
        dave_cookie = env.client.cookies.get("vd_session")
        assert dave_cookie
        assert (
            env.client.get(
                f"/api/admin/stations/{station['slug']}/config",
                headers={"X-CSRF-Token": dave_csrf},
            ).status_code
            == 200
        )
        owner_headers = _owner_headers(env)

        conn = db.open_db(env.settings)
        try:
            stamp = to_iso(env.clock.now())
            with db.transaction(conn):
                conn.execute(
                    "INSERT INTO idempotency_keys(scope, idempotency_key, account_id, "
                    "request_hash, status_code, response_json, created_at, expires_at) "
                    "VALUES('station_create', 'k1', ?, 'h', 200, '{}', ?, ?)",
                    (admin_id, stamp, stamp),
                )
                conn.execute(
                    "INSERT INTO invitations(id, token_hash, created_by, station_ids, "
                    "can_create, ttl_hours, created_at, expires_at) "
                    "VALUES('inv_pending_by_dave', 'hash-pending', ?, '[]', 0, 72, ?, ?)",
                    (admin_id, stamp, stamp),
                )
                conn.execute(
                    "INSERT INTO invitations(id, token_hash, created_by, station_ids, "
                    "can_create, ttl_hours, created_at, expires_at, accepted_at, accepted_by) "
                    "VALUES('inv_accepted_by_dave', 'hash-accepted', ?, '[]', 0, 72, ?, ?, ?, ?)",
                    (env.owner["id"], stamp, stamp, stamp, admin_id),
                )
                conn.execute(
                    "INSERT INTO backups(id, station_id, type, state, created_by, created_at) "
                    "VALUES('bak_dave', ?, 'settings_data', 'success', ?, ?)",
                    (station_id, admin_id, stamp),
                )
                conn.execute(
                    "INSERT INTO platform_operations(id, scope, created_by, created_at, updated_at) "
                    "VALUES('op_dave', 'platform', ?, ?, ?)",
                    (admin_id, stamp, stamp),
                )
                conn.execute(
                    "UPDATE stations SET create_account_id = ?, provision_state = 'pending' "
                    "WHERE id = ?",
                    (admin_id, station_id),
                )
        finally:
            conn.close()

        # Account with an in-flight station creation cannot be deleted.
        busy = env.client.request(
            "DELETE",
            f"/api/platform/accounts/{admin_id}",
            headers=owner_headers,
            json={"revision": 1},
        )
        assert busy.status_code == 409
        assert busy.json()["detail"]["code"] == "account_busy"

        conn = db.open_db(env.settings)
        try:
            with db.transaction(conn):
                conn.execute(
                    "UPDATE stations SET provision_state = 'ready' WHERE id = ?",
                    (station_id,),
                )
        finally:
            conn.close()

        missing_revision = env.client.request(
            "DELETE",
            f"/api/platform/accounts/{admin_id}",
            headers=owner_headers,
            json={},
        )
        assert missing_revision.status_code == 422
        assert missing_revision.json()["detail"]["code"] == "revision_required"
        stale = env.client.request(
            "DELETE",
            f"/api/platform/accounts/{admin_id}",
            headers=owner_headers,
            json={"revision": 99},
        )
        assert stale.status_code == 409
        assert stale.json()["detail"]["code"] == "revision_conflict"

        deleted = env.client.request(
            "DELETE",
            f"/api/platform/accounts/{admin_id}",
            headers=owner_headers,
            json={"revision": 1},
        )
        assert deleted.status_code == 200, deleted.text
        assert deleted.json() == {"ok": True, "deleted_id": admin_id}

        conn = db.open_db(env.settings)
        try:
            assert (
                conn.execute(
                    "SELECT COUNT(*) AS c FROM accounts WHERE id = ?", (admin_id,)
                ).fetchone()["c"]
                == 0
            )
            for table in (
                "sessions",
                "password_reset_tokens",
                "station_admins",
                "idempotency_keys",
            ):
                assert (
                    conn.execute(
                        f"SELECT COUNT(*) AS c FROM {table} WHERE account_id = ?",
                        (admin_id,),
                    ).fetchone()["c"]
                    == 0
                ), table
            pending = conn.execute(
                "SELECT revoked_at, accepted_at FROM invitations WHERE id = 'inv_pending_by_dave'"
            ).fetchone()
            assert pending["revoked_at"] is not None
            assert pending["accepted_at"] is None
            accepted = conn.execute(
                "SELECT accepted_at, accepted_by FROM invitations WHERE id = 'inv_accepted_by_dave'"
            ).fetchone()
            assert accepted["accepted_at"] is not None
            assert accepted["accepted_by"] == admin_id
            station_row = conn.execute(
                "SELECT * FROM stations WHERE id = ?", (station_id,)
            ).fetchone()
            assert station_row is not None
            assert station_row["create_account_id"] is None
            assert station_row["desired_state"] == "playing"
            assert station_row["observed_state"] == "on_air"
            assert (
                conn.execute(
                    "SELECT COUNT(*) AS c FROM backups WHERE id = 'bak_dave' AND created_by = ?",
                    (admin_id,),
                ).fetchone()["c"]
                == 1
            )
            assert (
                conn.execute(
                    "SELECT COUNT(*) AS c FROM platform_operations WHERE id = 'op_dave' AND created_by = ?",
                    (admin_id,),
                ).fetchone()["c"]
                == 1
            )
            assert list(conn.execute("PRAGMA foreign_key_check").fetchall()) == []
            # No credential material leaked into technical audit/history rows.
            for table in ("audit_log", "backups", "platform_operations"):
                rows = conn.execute(f"SELECT * FROM {table}").fetchall()
                for row in rows:
                    text = json.dumps(dict(row), ensure_ascii=False, default=str)
                    assert "password_hash" not in text
                    assert "token_hash" not in text
                    assert "dave-pass" not in text
        finally:
            conn.close()

        delete_audit = _audit_rows(env, "account.delete")
        assert len(delete_audit) == 1
        assert delete_audit[0]["actor_id"] == env.owner["id"]
        details = json.loads(delete_audit[0]["details"])
        assert details["account_id"] == admin_id
        assert "password_hash" not in details and "salt" not in details

        # Old session and password no longer work.
        env.client.cookies.clear()
        env.client.cookies.set("vd_session", dave_cookie)
        assert env.client.get("/api/auth/me").json() == {"authenticated": False}
        env.client.cookies.clear()
        assert (
            env.client.post(
                "/api/auth/login",
                json={"username": "dave", "password": "dave-pass-123"},
            ).status_code
            == 401
        )
        repeat = env.client.request(
            "DELETE",
            f"/api/platform/accounts/{admin_id}",
            headers={
                "X-CSRF-Token": env.client.post(
                    "/api/auth/login",
                    json={"username": OWNER_USERNAME, "password": OWNER_PASSWORD},
                ).json()["csrf_token"]
            },
            json={"revision": 2},
        )
        assert repeat.status_code == 404
        assert repeat.json()["detail"]["code"] == "account_not_found"

        # Accepted invitation history remains visible without the deleted user.
        owner_headers = _owner_headers(env)
        invitations = env.client.get("/api/platform/invitations", headers=owner_headers).json()[
            "invitations"
        ]
        accepted_payload = next(
            item for item in invitations if item["id"] == "inv_accepted_by_dave"
        )
        assert accepted_payload["state"] == "accepted"
        assert accepted_payload["accepted_by"] is None

        # Username is free for a fresh invitation acceptance and login.
        invite_response = env.client.post(
            "/api/platform/invitations",
            headers=owner_headers,
            json={"station_ids": [station_id], "can_create": False, "ttl_hours": 72},
        )
        assert invite_response.status_code == 201, invite_response.text
        token = invite_response.json()["token"]
        accepted_new = env.client.post(
            f"/api/invitations/{token}/accept",
            json={"username": "dave", "password": "dave-new-pass-1"},
        )
        assert accepted_new.status_code == 201, accepted_new.text
        env.client.cookies.clear()
        login(env, "dave", "dave-new-pass-1")
        # Station data/music survived intact.
        assert music.read_bytes() == b"ID3-test-audio"
        after = _station_snapshot(env, station_id)
        assert after["desired_state"] == before["desired_state"]
        assert after["observed_state"] == before["observed_state"]


def test_last_owner_protection_concurrency_and_owner_csrf(tmp_path):
    with platform_env(tmp_path) as env:
        owner_id = env.owner["id"]
        # CSRF required on account mutations.
        assert (
            env.client.post(
                f"/api/platform/accounts/{owner_id}/block", json={"revision": 1}
            ).status_code
            == 403
        )
        last_delete = env.client.request(
            "DELETE",
            f"/api/platform/accounts/{owner_id}",
            headers=env.owner_headers,
            json={"revision": 1},
        )
        assert last_delete.status_code == 409
        assert last_delete.json()["detail"]["code"] == "last_owner"
        last_block = env.client.post(
            f"/api/platform/accounts/{owner_id}/block",
            headers=env.owner_headers,
            json={"revision": 1},
        )
        assert last_block.status_code == 409
        assert last_block.json()["detail"]["code"] == "last_owner"

        # Ordinary admin cannot use platform account endpoints.
        admin_id = create_admin(env, "carol", "carol-pass-1")
        _owner_headers(env)
        carol_csrf = login(env, "carol", "carol-pass-1")
        assert (
            env.client.post(
                f"/api/platform/accounts/{owner_id}/block",
                headers={"X-CSRF-Token": carol_csrf},
                json={"revision": 1},
            ).status_code
            == 403
        )
        owner_headers = _owner_headers(env)
        # Stale revision on delete is 409, not a destructive apply.
        stale = env.client.request(
            "DELETE",
            f"/api/platform/accounts/{admin_id}",
            headers=owner_headers,
            json={"revision": 7},
        )
        assert stale.status_code == 409
        assert stale.json()["detail"]["code"] == "revision_conflict"

        # Race: two owners block each other concurrently; transaction keeps one.
        conn = db.open_db(env.settings)
        try:
            second_owner = accounts.create_owner_with_password(
                conn, env.clock, "owner2", "owner2-pass-9"
            )
        finally:
            conn.close()
        barrier = threading.Barrier(2)
        results: list = []
        lock = threading.Lock()

        def attempt(account_id: str, actor_id: str) -> None:
            connection = db.open_db(env.settings)
            try:
                barrier.wait(timeout=3)
                result = accounts.block_account(
                    connection, env.clock, account_id, {"revision": 1}, actor_id
                )
                with lock:
                    results.append(("ok", result["account"]["id"]))
            except ApiError as exc:
                with lock:
                    results.append(("error", exc.code))
            finally:
                connection.close()

        t1 = threading.Thread(target=attempt, args=(second_owner, owner_id))
        t2 = threading.Thread(target=attempt, args=(owner_id, second_owner))
        t1.start()
        t2.start()
        t1.join(timeout=5)
        t2.join(timeout=5)
        ok = [item for item in results if item[0] == "ok"]
        errors = [item for item in results if item[0] == "error"]
        assert len(ok) == 1
        assert len(errors) == 1
        assert errors[0][1] == "last_owner"
        conn = db.open_db(env.settings)
        try:
            active_owners = conn.execute(
                "SELECT COUNT(*) AS c FROM accounts WHERE role = 'owner' AND revoked_at IS NULL"
            ).fetchone()["c"]
            assert active_owners == 1
        finally:
            conn.close()


def test_delete_blocked_owner_without_active_owner_is_rejected(tmp_path):
    with platform_env(tmp_path) as env:
        conn = db.open_db(env.settings)
        try:
            second_owner = accounts.create_owner_with_password(
                conn, env.clock, "owner2", "owner2-pass-9"
            )
            stamp = to_iso(env.clock.now())
            with db.transaction(conn):
                conn.execute(
                    "UPDATE accounts SET revoked_at = ? WHERE id = ?",
                    (stamp, env.owner["id"]),
                )
                conn.execute(
                    "UPDATE accounts SET revoked_at = ? WHERE id = ?",
                    (stamp, second_owner),
                )
            try:
                accounts.delete_account(
                    conn,
                    env.clock,
                    second_owner,
                    {"revision": 1},
                    env.owner["id"],
                )
                raise AssertionError("deleted owner with zero active owners")
            except ApiError as exc:
                assert exc.status_code == 409
                assert exc.code == "last_owner"
            assert accounts.account_row_by_id(conn, second_owner) is not None
        finally:
            conn.close()


def test_immediate_revocation_quiet_sse_and_export_download(tmp_path):
    with platform_env(tmp_path, streaming_station=True) as env:
        station = create_station(env, name="Delta", slug="delta")["station"]
        station_id = station["id"]
        admin_id = create_admin(
            env, "eve", "eve-pass-123", station_ids=[station_id]
        )
        csrf = login(env, "eve", "eve-pass-123")
        headers = {"X-CSRF-Token": csrf}
        admin_cookie = env.client.cookies.get("vd_session")
        assert admin_cookie
        assert (
            env.client.get(
                f"/api/admin/stations/{station['slug']}/tracks", headers=headers
            ).status_code
            == 200
        )

        def block_soon() -> None:
            time.sleep(0.25)
            conn = db.open_db(env.settings)
            try:
                accounts.block_account(
                    conn,
                    env.clock,
                    admin_id,
                    {"revision": _account_revision(env, admin_id)},
                    env.owner["id"],
                )
            finally:
                conn.close()

        # Silent SSE stream must close within a bounded check interval.
        timer = threading.Thread(target=block_soon, daemon=True)
        timer.start()
        started = time.monotonic()
        streamed = env.client.get(
            f"/api/admin/stations/{station['slug']}/quiet-events", headers=headers
        )
        elapsed = time.monotonic() - started
        timer.join(timeout=3)
        assert streamed.status_code == 200
        assert elapsed < 4.0
        assert "data: first" in streamed.text
        assert "data: second" not in streamed.text
        # Session is gone: reconnect gets 401/403, not the stream.
        assert (
            env.client.get(
                f"/api/admin/stations/{station['slug']}/quiet-events", headers=headers
            ).status_code
            == 401
        )

        # Restore owner session for follow-up checks (unblock + old session dead).
        conn = db.open_db(env.settings)
        try:
            accounts.unblock_account(
                conn,
                env.clock,
                admin_id,
                {"revision": _account_revision(env, admin_id)},
                env.owner["id"],
            )
        finally:
            conn.close()
        env.client.cookies.clear()
        env.client.cookies.set("vd_session", admin_cookie)
        assert env.client.get("/api/auth/me").json() == {"authenticated": False}
        csrf = login(env, "eve", "eve-pass-123")
        headers = {"X-CSRF-Token": csrf}

        # In-flight export/download stream aborts after block.
        timer = threading.Thread(target=block_soon, daemon=True)
        timer.start()
        started = time.monotonic()
        download = env.client.get(
            f"/api/admin/stations/{station['slug']}/slow-download", headers=headers
        )
        elapsed = time.monotonic() - started
        timer.join(timeout=3)
        assert download.status_code == 200
        assert elapsed < 4.0
        assert download.content.startswith(b"first-chunk")
        assert b"second-chunk" not in download.content

    # In-flight upload body is rejected before forwarding completed content.
    with platform_env(tmp_path / "upload", streaming_station=True) as env:
        station = create_station(env, name="Echo", slug="echo")["station"]
        station_id = station["id"]
        admin_id = create_admin(
            env, "frank", "frank-pass-123", station_ids=[station_id]
        )
        csrf = login(env, "frank", "frank-pass-123")
        admin_token = env.client.cookies.get("vd_session")
        assert admin_token
        env.station.calls.clear()

        async def run_upload() -> httpx.Response:
            transport = httpx.ASGITransport(app=env.app)
            chunks = [b"--boundary\r\n", b"chunk-one\r\n", b"chunk-two\r\n", b"chunk-three\r\n--boundary--\r\n"]

            async def body():
                for chunk in chunks:
                    yield chunk
                    await asyncio.sleep(0.4)

            async def blocker():
                await asyncio.sleep(0.15)
                def do_block():
                    conn = db.open_db(env.settings)
                    try:
                        accounts.block_account(
                            conn,
                            env.clock,
                            admin_id,
                            {"revision": _account_revision(env, admin_id)},
                            env.owner["id"],
                        )
                    finally:
                        conn.close()
                await asyncio.to_thread(do_block)

            async with httpx.AsyncClient(
                transport=transport, base_url="https://radio.example.test"
            ) as client:
                upload_task = asyncio.create_task(
                    client.post(
                        f"/api/admin/stations/{station['slug']}/tracks",
                        headers={
                            "cookie": f"vd_session={admin_token}",
                            "x-csrf-token": csrf,
                            "content-type": "multipart/form-data; boundary=boundary",
                        },
                        content=body(),
                    )
                )
                block_task = asyncio.create_task(blocker())
                response = await upload_task
                await block_task
                return response

        response = asyncio.run(run_upload())
        assert response.status_code in (401, 403), response.text
        # No completed track record reached the station backend.
        assert not any(
            call["rest"] == "tracks" and call["method"] == "POST"
            for call in env.station.calls
        )
        assert not _acl_still_allowed(env.settings, admin_id, station_id)


def test_legacy_revoked_migration_cleanup_and_schema_parity(tmp_path):
    with platform_env(tmp_path) as env:
        station = create_station(env, name="Foxtrot", slug="foxtrot")["station"]
        station_id = station["id"]
        admin_id = create_admin(
            env, "legacy", "legacy-pass-1", station_ids=[station_id]
        )
        conn = db.open_db(env.settings)
        try:
            token = security.create_session(conn, admin_id, env.clock)
            stamp = to_iso(env.clock.now())
            conn.execute(
                "INSERT INTO password_reset_tokens(id, token_hash, account_id, created_by, "
                "created_at, expires_at) VALUES('rst_legacy', ?, ?, ?, ?, ?)",
                (
                    security.hash_token("legacy-reset-token"),
                    admin_id,
                    env.owner["id"],
                    stamp,
                    stamp,
                ),
            )
            conn.execute(
                "UPDATE accounts SET revoked_at = ? WHERE id = ?",
                (stamp, admin_id),
            )
            conn.commit()
            assert token
            assert (
                conn.execute(
                    "SELECT COUNT(*) AS c FROM sessions WHERE account_id = ?",
                    (admin_id,),
                ).fetchone()["c"]
                == 1
            )
        finally:
            conn.close()

        db.init_db(env.settings)
        conn = db.open_db(env.settings)
        try:
            row = conn.execute(
                "SELECT * FROM accounts WHERE id = ?", (admin_id,)
            ).fetchone()
            assert row is not None
            assert row["revoked_at"] is not None
            assert (
                conn.execute(
                    "SELECT COUNT(*) AS c FROM sessions WHERE account_id = ?",
                    (admin_id,),
                ).fetchone()["c"]
                == 0
            )
            reset = conn.execute(
                "SELECT revoked_at FROM password_reset_tokens WHERE id = 'rst_legacy'"
            ).fetchone()
            assert reset["revoked_at"] == row["revoked_at"]
            assert (
                conn.execute(
                    "SELECT COUNT(*) AS c FROM station_admins WHERE account_id = ?",
                    (admin_id,),
                ).fetchone()["c"]
                == 1
            )
            first_revoked_at = row["revoked_at"]
        finally:
            conn.close()

        # Idempotent second migration keeps the historical account blocked.
        db.init_db(env.settings)
        conn = db.open_db(env.settings)
        try:
            row = conn.execute(
                "SELECT * FROM accounts WHERE id = ?", (admin_id,)
            ).fetchone()
            assert row is not None
            assert row["revoked_at"] == first_revoked_at
            assert (
                conn.execute(
                    "SELECT COUNT(*) AS c FROM sessions WHERE account_id = ?",
                    (admin_id,),
                ).fetchone()["c"]
                == 0
            )
        finally:
            conn.close()

        # Schema mirror parity between db.py and deploy/platform_schema.sql.
        root = Path(__file__).resolve().parents[2]
        schema_sql = (root / "deploy" / "platform_schema.sql").read_text(
            encoding="utf-8"
        )
        first = sqlite3.connect(":memory:")
        second = sqlite3.connect(":memory:")
        try:
            first.executescript(db.SCHEMA)
            second.executescript(schema_sql)
            tables_first = [
                r[0]
                for r in first.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' "
                    "AND name NOT LIKE 'sqlite_%' ORDER BY name"
                ).fetchall()
            ]
            tables_second = [
                r[0]
                for r in second.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' "
                    "AND name NOT LIKE 'sqlite_%' ORDER BY name"
                ).fetchall()
            ]
            assert tables_first == tables_second
            for table in tables_first:
                cols_first = [
                    tuple(r)
                    for r in first.execute(f"PRAGMA table_info({table})").fetchall()
                ]
                cols_second = [
                    tuple(r)
                    for r in second.execute(f"PRAGMA table_info({table})").fetchall()
                ]
                assert cols_first == cols_second, table
            indexes_first = sorted(
                r[0]
                for r in first.execute(
                    "SELECT name FROM sqlite_master WHERE type='index' AND sql IS NOT NULL"
                ).fetchall()
            )
            indexes_second = sorted(
                r[0]
                for r in second.execute(
                    "SELECT name FROM sqlite_master WHERE type='index' AND sql IS NOT NULL"
                ).fetchall()
            )
            assert indexes_first == indexes_second
        finally:
            first.close()
            second.close()

        # deploy/migrate_v2.init_platform_schema applies the same cleanup.
        migrate_path = root / "deploy" / "migrate_v2.py"
        spec = importlib.util.spec_from_file_location(
            "migrate_v2_accounts16_test", migrate_path
        )
        assert spec and spec.loader
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        legacy_conn = sqlite3.connect(":memory:")
        legacy_conn.row_factory = sqlite3.Row
        try:
            legacy_conn.executescript(schema_sql)
            legacy_conn.execute("PRAGMA foreign_keys = ON")
            stamp = to_iso(env.clock.now())
            legacy_conn.execute(
                "INSERT INTO accounts(id, username, username_lower, password_hash, salt, "
                "role, can_create, created_at, updated_at, revoked_at, revision) "
                "VALUES('acc_legacy2', 'legacy2', 'legacy2', 'h', 's', 'admin', 0, ?, ?, ?, 2)",
                (stamp, stamp, stamp),
            )
            legacy_conn.execute(
                "INSERT INTO sessions(id, account_id, token_hash, created_at, expires_at, last_seen) "
                "VALUES('ses_legacy2', 'acc_legacy2', 'th', ?, ?, ?)",
                (stamp, stamp, stamp),
            )
            legacy_conn.execute(
                "INSERT INTO password_reset_tokens(id, token_hash, account_id, created_by, "
                "created_at, expires_at) VALUES('rst_legacy2', 'rth', 'acc_legacy2', NULL, ?, ?)",
                (stamp, stamp),
            )
            legacy_conn.commit()
            module.init_platform_schema(legacy_conn)
            assert (
                legacy_conn.execute(
                    "SELECT COUNT(*) FROM accounts WHERE id = 'acc_legacy2'"
                ).fetchone()[0]
                == 1
            )
            assert (
                legacy_conn.execute(
                    "SELECT COUNT(*) FROM sessions WHERE account_id = 'acc_legacy2'"
                ).fetchone()[0]
                == 0
            )
            assert (
                legacy_conn.execute(
                    "SELECT revoked_at FROM password_reset_tokens WHERE id = 'rst_legacy2'"
                ).fetchone()[0]
                is not None
            )
        finally:
            legacy_conn.close()
