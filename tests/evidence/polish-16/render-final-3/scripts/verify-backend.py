"""Independent backend probe for VD-RADIO-POLISH-16-RENDER-VERIFY (candidate e021b15, 2.1.4).

Exercises the real FastAPI platform gateway + station controller/streaming proxy
with isolated SQLite/DBs and deterministic fake station transport. Does not
modify repository files. Covers accounts block/unblock/delete, last-owner,
ACL/CSRF/revision, immediate revocation on SSE/download/upload/password/direct
API, migration/schema parity, and backend error sanitization.
"""

from __future__ import annotations

import asyncio
import json
import shutil
import sqlite3
import sys
import tempfile
import threading
import time
import traceback
from pathlib import Path

BACKEND = Path("/scratch/vdr-p16-render/backend")
sys.path.insert(0, str(BACKEND))

import httpx  # noqa: E402

from app.platform import accounts, db, security  # noqa: E402
from app.platform.routes_admin import _acl_still_allowed  # noqa: E402
from app.util import to_iso  # noqa: E402
from app.error_text import sanitize_log_detail, sanitize_user_error  # noqa: E402
from tests.test_platform_support import (  # noqa: E402
    OWNER_PASSWORD,
    OWNER_USERNAME,
    create_admin,
    create_station,
    login,
    platform_env,
)

EVIDENCE = Path("/scratch/vdr-p16-render/tests/evidence/polish-16/render-final-3")
TMP_ROOT = Path("/tmp/opencode/p16-render-3")
RESULTS = {
    "task": "VD-RADIO-POLISH-16-RENDER-VERIFY independent backend probe",
    "candidate": "e021b1532c1179862453929609ddd619efdf42c9",
    "version": "2.1.4",
    "environment": "FastAPI platform gateway + real station/queue/lifecycle/accounts code; isolated temp DB; deterministic fake station transport and fake systemctl (no production/VPS/Adminbot)",
    "scenarios": [],
}


def check(cond, msg):
    if not cond:
        raise AssertionError(msg)


def owner_headers(env):
    csrf = login(env, OWNER_USERNAME, OWNER_PASSWORD)
    return {"X-CSRF-Token": csrf}


def account_revision(env, account_id):
    conn = db.open_db(env.settings)
    try:
        row = conn.execute("SELECT revision FROM accounts WHERE id = ?", (account_id,)).fetchone()
        check(row is not None, f"account {account_id} missing")
        return int(row["revision"])
    finally:
        conn.close()


def audit_rows(env, action=None):
    conn = db.open_db(env.settings)
    try:
        if action:
            rows = conn.execute("SELECT * FROM audit_log WHERE action = ? ORDER BY id", (action,)).fetchall()
        else:
            rows = conn.execute("SELECT * FROM audit_log ORDER BY id").fetchall()
        return [dict(row) for row in rows]
    finally:
        conn.close()


def set_station_on_air(env, station_id):
    conn = db.open_db(env.settings)
    try:
        with db.transaction(conn):
            conn.execute(
                "UPDATE stations SET desired_state='playing', observed_state='on_air' WHERE id=?",
                (station_id,),
            )
    finally:
        conn.close()


def station_snapshot(env, station_id):
    conn = db.open_db(env.settings)
    try:
        row = conn.execute("SELECT * FROM stations WHERE id=?", (station_id,)).fetchone()
        check(row is not None, "station row missing")
        return dict(row)
    finally:
        conn.close()


def no_secrets_in_rows(rows, forbidden=("password_hash", "salt", "token_hash", "probe-pass", "probe-del-pass")):
    for row in rows:
        text = json.dumps(row, ensure_ascii=False, default=str)
        for secret in forbidden:
            check(secret not in text, f"credential material leaked in row: {secret}")


def scenario_block_unblock(tmp_root: Path):
    name = "block-unblock-preserve-rights-revoke-old-session"
    errors = []
    metrics = {}
    try:
        with platform_env(tmp_root) as env:
            station = create_station(env, name="Probe Alpha", slug="probe-alpha")["station"]
            station_id = station["id"]
            set_station_on_air(env, station_id)
            before = station_snapshot(env, station_id)
            data_dir = Path(before["data_dir"])
            music = data_dir / "music" / "probe-alpha.mp3"
            music.parent.mkdir(parents=True, exist_ok=True)
            music.write_bytes(b"ID3-probe-alpha-audio")
            admin_id = create_admin(
                env, "probe_alpha", "probe-pass-alpha-1", can_create=True, station_ids=[station_id]
            )
            oh = owner_headers(env)
            reset = env.client.post(f"/api/platform/accounts/{admin_id}/reset-password", headers=oh, json={})
            check(reset.status_code == 201, f"reset issue: {reset.status_code} {reset.text}")
            reset_token = reset.json()["token"]
            csrf = login(env, "probe_alpha", "probe-pass-alpha-1")
            admin_headers = {"X-CSRF-Token": csrf}
            admin_cookie = env.client.cookies.get("vd_session")
            check(bool(admin_cookie), "admin cookie missing")
            check(env.client.get("/api/admin/stations/probe-alpha/config", headers=admin_headers).status_code == 200, "admin config not accessible before block")
            check(env.client.get("/api/admin/stations/probe-alpha/tracks", headers=admin_headers).status_code == 200, "admin tracks not accessible before block")
            check(env.client.get("/api/platform/admins").status_code == 403, "admin reached owner API")

            oh = owner_headers(env)
            stale = env.client.post(
                f"/api/platform/accounts/{admin_id}/block", headers=oh, json={"revision": 99}
            )
            check(stale.status_code == 409 and stale.json()["detail"]["code"] == "revision_conflict", "stale block not rejected")
            check(stale.json()["detail"]["current"]["revision"] == 1, "stale block current payload missing")
            blocked = env.client.post(
                f"/api/platform/accounts/{admin_id}/block", headers=oh, json={"revision": 1}
            )
            check(blocked.status_code == 200, f"block failed: {blocked.status_code} {blocked.text}")
            acc = blocked.json()["account"]
            check(acc["status"] == "blocked" and acc["blocked"] is True and acc["active"] is False, "block payload flags")
            check(acc["blocked_at"] and acc["revoked_at"] == acc["blocked_at"], "block time fields")
            check(acc["role"] == "admin" and acc["can_create"] is True, "block changed role/can_create")
            check(acc["station_ids"] == [station_id], "block changed assignments")
            check(acc["revision"] == 2, "block revision")
            retry = env.client.post(
                f"/api/platform/accounts/{admin_id}/block", headers=oh, json={"revision": 1}
            )
            check(retry.status_code == 200 and retry.json()["account"]["revision"] == 2, "block retry not idempotent")

            conn = db.open_db(env.settings)
            try:
                check(conn.execute("SELECT COUNT(*) c FROM sessions WHERE account_id=?", (admin_id,)).fetchone()["c"] == 0, "sessions not deleted on block")
                check(conn.execute("SELECT COUNT(*) c FROM station_admins WHERE account_id=?", (admin_id,)).fetchone()["c"] == 1, "assignments not preserved")
                reset_row = conn.execute("SELECT revoked_at, used_at FROM password_reset_tokens WHERE account_id=?", (admin_id,)).fetchone()
                check(reset_row["revoked_at"] is not None and reset_row["used_at"] is None, "pending reset not revoked/kept unused")
            finally:
                conn.close()
            check(_acl_still_allowed(env.settings, admin_id, station_id) is False, "blocked account still ACL-allowed")

            env.client.cookies.clear()
            env.client.cookies.set("vd_session", admin_cookie)
            check(env.client.get("/api/auth/me").json() == {"authenticated": False}, "old cookie still authenticated")
            statuses = {}
            statuses["admin_stations"] = env.client.get("/api/admin/stations", headers=admin_headers).status_code
            statuses["station_config"] = env.client.get("/api/admin/stations/probe-alpha/config", headers=admin_headers).status_code
            statuses["station_tracks"] = env.client.get("/api/admin/stations/probe-alpha/tracks", headers=admin_headers).status_code
            statuses["platform_admins"] = env.client.get("/api/platform/admins").status_code
            statuses["change_password"] = env.client.post(
                "/api/auth/change-password",
                headers=admin_headers,
                json={"current_password": "probe-pass-alpha-1", "new_password": "probe-pass-alpha-2", "password_confirm": "probe-pass-alpha-2"},
            ).status_code
            statuses["password_reset_get"] = env.client.get(f"/api/password-reset/{reset_token}").status_code
            statuses["login"] = env.client.post(
                "/api/auth/login", json={"username": "probe_alpha", "password": "probe-pass-alpha-1"}
            ).status_code
            statuses["upload"] = env.client.post(
                "/api/admin/stations/probe-alpha/tracks",
                headers=admin_headers,
                files={"file": ("x.mp3", b"ID3blocked", "audio/mpeg")},
            ).status_code
            check(statuses["admin_stations"] == 401, f"admin_stations {statuses['admin_stations']}")
            for key in ("station_config", "station_tracks", "platform_admins", "change_password"):
                check(statuses[key] == 401, f"{key} {statuses[key]}")
            check(statuses["upload"] in (401, 403), f"blocked upload {statuses['upload']}")
            statuses["upload"] = statuses["upload"]
            check(statuses["password_reset_get"] == 410, f"reset token after block {statuses['password_reset_get']}")
            check(statuses["login"] == 401, f"blocked login {statuses['login']}")
            check(statuses["upload"] == 401, f"blocked upload {statuses['upload']}")
            public = env.client.get("/api/public/stations/probe-alpha/now-playing")
            check(public.status_code == 200, f"public playback affected by account block: {public.status_code}")
            after = station_snapshot(env, station_id)
            check(after["desired_state"] == before["desired_state"] == "playing", "station desired changed")
            check(after["observed_state"] == before["observed_state"] == "on_air", "station observed changed")
            check(music.read_bytes() == b"ID3-probe-alpha-audio", "music file changed")

            oh = owner_headers(env)
            reset_blocked = env.client.post(f"/api/platform/accounts/{admin_id}/reset-password", headers=oh, json={})
            check(reset_blocked.status_code == 409 and reset_blocked.json()["detail"]["code"] == "account_blocked", "blocked reset issue code")
            patch_blocked = env.client.patch(
                f"/api/platform/accounts/{admin_id}", headers=oh, json={"revision": 2, "can_create": False}
            )
            check(patch_blocked.status_code == 409 and patch_blocked.json()["detail"]["code"] == "account_blocked", "blocked patch code")
            stale_unblock = env.client.post(
                f"/api/platform/accounts/{admin_id}/unblock", headers=oh, json={"revision": 99}
            )
            check(stale_unblock.status_code == 409 and stale_unblock.json()["detail"]["code"] == "revision_conflict", "stale unblock")
            unblocked = env.client.post(
                f"/api/platform/accounts/{admin_id}/unblock", headers=oh, json={"revision": 2}
            )
            check(unblocked.status_code == 200, f"unblock failed: {unblocked.text}")
            restored = unblocked.json()["account"]
            check(restored["status"] == "active" and restored["blocked"] is False and restored["blocked_at"] is None, "unblock flags")
            check(restored["can_create"] is True and restored["station_ids"] == [station_id] and restored["revision"] == 3, "unblock lost rights/revision")

            env.client.cookies.clear()
            env.client.cookies.set("vd_session", admin_cookie)
            check(env.client.get("/api/auth/me").json() == {"authenticated": False}, "old cookie revived after unblock")
            check(env.client.get(f"/api/password-reset/{reset_token}").status_code == 410, "old reset token revived after unblock")
            env.client.cookies.clear()
            new_csrf = login(env, "probe_alpha", "probe-pass-alpha-1")
            check(env.client.get("/api/admin/stations/probe-alpha/config", headers={"X-CSRF-Token": new_csrf}).status_code == 200, "new login no access after unblock")
            check(env.client.get("/api/auth/me").json()["authenticated"] is True, "new login not authenticated")
            oh = owner_headers(env)
            again = env.client.post(f"/api/platform/accounts/{admin_id}/unblock", headers=oh, json={"revision": 3})
            check(again.status_code == 409 and again.json()["detail"]["code"] == "account_not_blocked", "unblock active not 409")
            audit = audit_rows(env, "account.block") + audit_rows(env, "account.unblock")
            check(len(audit) == 2, f"audit count {len(audit)}")
            no_secrets_in_rows(audit)
            conn = db.open_db(env.settings)
            try:
                active_row = conn.execute("SELECT revoked_at FROM accounts WHERE id=?", (admin_id,)).fetchone()
                check(active_row is not None and active_row["revoked_at"] is None, "unblocked row not active")
            finally:
                conn.close()
            metrics = {"blocked_statuses": statuses, "revision": restored["revision"], "audit_rows": len(audit), "acl_after_block": False}
        RESULTS["scenarios"].append({"name": name, "passed": True, "metrics": metrics})
    except Exception as exc:
        errors.append(str(exc))
        RESULTS["scenarios"].append({"name": name, "passed": False, "failure": str(exc), "trace": traceback.format_exc()[-2000:], "metrics": metrics})
    return errors


def scenario_delete(tmp_root: Path):
    name = "delete-hard-cleanup-free-username-preserve-station-audit"
    try:
        with platform_env(tmp_root) as env:
            station = create_station(env, name="Probe Delete", slug="probe-delete")["station"]
            station_id = station["id"]
            set_station_on_air(env, station_id)
            before = station_snapshot(env, station_id)
            music = Path(before["data_dir"]) / "music" / "probe-delete.mp3"
            music.parent.mkdir(parents=True, exist_ok=True)
            music.write_bytes(b"ID3-probe-delete-audio")
            admin_id = create_admin(env, "probe_del", "probe-del-pass-1", can_create=True, station_ids=[station_id])
            oh = owner_headers(env)
            reset = env.client.post(f"/api/platform/accounts/{admin_id}/reset-password", headers=oh, json={})
            check(reset.status_code == 201, f"reset issue {reset.status_code}")
            del_reset_token = reset.json()["token"]
            csrf = login(env, "probe_del", "probe-del-pass-1")
            del_cookie = env.client.cookies.get("vd_session")
            check(bool(del_cookie), "admin cookie missing")
            check(env.client.get("/api/admin/stations/probe-delete/config", headers={"X-CSRF-Token": csrf}).status_code == 200, "admin config before delete")
            oh = owner_headers(env)

            conn = db.open_db(env.settings)
            try:
                stamp = to_iso(env.clock.now())
                with db.transaction(conn):
                    conn.execute(
                        "INSERT INTO idempotency_keys(scope, idempotency_key, account_id, request_hash, status_code, response_json, created_at, expires_at) "
                        "VALUES('station_create','probe-key',?,'h',200,'{}',?,?)",
                        (admin_id, stamp, stamp),
                    )
                    conn.execute(
                        "INSERT INTO invitations(id, token_hash, created_by, station_ids, can_create, ttl_hours, created_at, expires_at) "
                        "VALUES('inv_probe_pending','probe-pending-hash',?,'[]',0,72,?,?)",
                        (admin_id, stamp, stamp),
                    )
                    conn.execute(
                        "INSERT INTO invitations(id, token_hash, created_by, station_ids, can_create, ttl_hours, created_at, expires_at, accepted_at, accepted_by) "
                        "VALUES('inv_probe_accepted','probe-accepted-hash',?,'[]',0,72,?,?,?,?)",
                        (env.owner["id"], stamp, stamp, stamp, admin_id),
                    )
                    conn.execute(
                        "INSERT INTO backups(id, station_id, type, state, created_by, created_at) VALUES('bak_probe', ?, 'settings_data','success', ?, ?)",
                        (station_id, admin_id, stamp),
                    )
                    conn.execute(
                        "INSERT INTO platform_operations(id, scope, created_by, created_at, updated_at) VALUES('op_probe','platform',?,?,?)",
                        (admin_id, stamp, stamp),
                    )
                    conn.execute(
                        "UPDATE stations SET create_account_id=?, provision_state='pending' WHERE id=?",
                        (admin_id, station_id),
                    )
            finally:
                conn.close()

            busy = env.client.request("DELETE", f"/api/platform/accounts/{admin_id}", headers=oh, json={"revision": 1})
            check(busy.status_code == 409 and busy.json()["detail"]["code"] == "account_busy", f"busy delete {busy.status_code} {busy.text}")
            conn = db.open_db(env.settings)
            try:
                with db.transaction(conn):
                    conn.execute("UPDATE stations SET provision_state='ready' WHERE id=?", (station_id,))
            finally:
                conn.close()
            missing = env.client.request("DELETE", f"/api/platform/accounts/{admin_id}", headers=oh, json={})
            check(missing.status_code == 422 and missing.json()["detail"]["code"] == "revision_required", f"missing revision {missing.status_code}")
            stale = env.client.request("DELETE", f"/api/platform/accounts/{admin_id}", headers=oh, json={"revision": 99})
            check(stale.status_code == 409 and stale.json()["detail"]["code"] == "revision_conflict", f"stale delete {stale.status_code}")
            deleted = env.client.request("DELETE", f"/api/platform/accounts/{admin_id}", headers=oh, json={"revision": 1})
            check(deleted.status_code == 200, f"delete failed {deleted.status_code} {deleted.text}")
            check(deleted.json() == {"ok": True, "deleted_id": admin_id}, f"delete payload {deleted.json()}")

            conn = db.open_db(env.settings)
            try:
                check(conn.execute("SELECT COUNT(*) c FROM accounts WHERE id=?", (admin_id,)).fetchone()["c"] == 0, "account row remains")
                for table in ("sessions", "password_reset_tokens", "station_admins", "idempotency_keys"):
                    check(conn.execute(f"SELECT COUNT(*) c FROM {table} WHERE account_id=?", (admin_id,)).fetchone()["c"] == 0, f"{table} not cleaned")
                pending = conn.execute("SELECT revoked_at, accepted_at FROM invitations WHERE id='inv_probe_pending'").fetchone()
                check(pending["revoked_at"] is not None and pending["accepted_at"] is None, "pending invitation by deleted not revoked")
                accepted = conn.execute("SELECT accepted_at, accepted_by FROM invitations WHERE id='inv_probe_accepted'").fetchone()
                check(accepted["accepted_at"] is not None and accepted["accepted_by"] == admin_id, "accepted invitation history not preserved")
                row = conn.execute("SELECT * FROM stations WHERE id=?", (station_id,)).fetchone()
                check(row is not None and row["create_account_id"] is None, "station create_account_id not detached")
                check(row["desired_state"] == "playing" and row["observed_state"] == "on_air", "station playback state changed by delete")
                check(conn.execute("SELECT COUNT(*) c FROM backups WHERE id='bak_probe' AND created_by=?", (admin_id,)).fetchone()["c"] == 1, "backup audit lost")
                check(conn.execute("SELECT COUNT(*) c FROM platform_operations WHERE id='op_probe' AND created_by=?", (admin_id,)).fetchone()["c"] == 1, "platform operation audit lost")
                check(list(conn.execute("PRAGMA foreign_key_check").fetchall()) == [], "foreign key violation after delete")
                no_secrets_in_rows(conn.execute("SELECT * FROM audit_log").fetchall())
                no_secrets_in_rows(conn.execute("SELECT * FROM backups").fetchall())
                no_secrets_in_rows(conn.execute("SELECT * FROM platform_operations").fetchall())
            finally:
                conn.close()
            check(music.read_bytes() == b"ID3-probe-delete-audio", "music file deleted")
            env.client.cookies.clear()
            env.client.cookies.set("vd_session", del_cookie)
            check(env.client.get("/api/auth/me").json() == {"authenticated": False}, "deleted account old cookie works")
            deleted_reset_status = env.client.get(f"/api/password-reset/{del_reset_token}").status_code
            check(deleted_reset_status in (404, 410), f"deleted account reset token still valid: {deleted_reset_status}")
            env.client.cookies.clear()
            check(env.client.post("/api/auth/login", json={"username": "probe_del", "password": "probe-del-pass-1"}).status_code == 401, "deleted login works")
            oh = owner_headers(env)
            repeat = env.client.request("DELETE", f"/api/platform/accounts/{admin_id}", headers=oh, json={"revision": 2})
            check(repeat.status_code == 404 and repeat.json()["detail"]["code"] == "account_not_found", "repeat delete not 404")
            inv = env.client.get("/api/platform/invitations", headers=oh).json()["invitations"]
            accepted_payload = next(i for i in inv if i["id"] == "inv_probe_accepted")
            check(accepted_payload["state"] == "accepted" and accepted_payload["accepted_by"] is None, "accepted invitation payload after delete")
            invite = env.client.post(
                "/api/platform/invitations", headers=oh,
                json={"station_ids": [station_id], "can_create": False, "ttl_hours": 72},
            )
            check(invite.status_code == 201, f"new invite after delete {invite.status_code}")
            token = invite.json()["token"]
            accepted_new = env.client.post(f"/api/invitations/{token}/accept", json={"username": "probe_del", "password": "probe-del-pass-2"})
            check(accepted_new.status_code == 201, f"freed username accept failed {accepted_new.status_code} {accepted_new.text}")
            env.client.cookies.clear()
            login(env, "probe_del", "probe-del-pass-2")
            audit = audit_rows(env, "account.delete")
            check(len(audit) == 1 and audit[0]["actor_id"] == env.owner["id"], "delete audit actor")
            details = json.loads(audit[0]["details"])
            check(details["account_id"] == admin_id, "delete audit details")
            no_secrets_in_rows(audit)
        RESULTS["scenarios"].append({"name": name, "passed": True, "metrics": {"deleted_id_prefix": admin_id.split("_")[0], "username_reaccepted": True, "station_state_preserved": True}})
        return []
    except Exception as exc:
        RESULTS["scenarios"].append({"name": name, "passed": False, "failure": str(exc), "trace": traceback.format_exc()[-2000:]})
        return [str(exc)]


def scenario_last_owner_and_acl(tmp_root: Path):
    name = "last-owner-acl-csrf-revision-concurrency"
    try:
        with platform_env(tmp_root) as env:
            owner_id = env.owner["id"]
            no_csrf = env.client.post(f"/api/platform/accounts/{owner_id}/block", json={"revision": 1})
            check(no_csrf.status_code == 403, f"missing csrf block {no_csrf.status_code}")
            oh = owner_headers(env)
            for method, url, body in (
                ("DELETE", f"/api/platform/accounts/{owner_id}", {"revision": 1}),
                ("POST", f"/api/platform/accounts/{owner_id}/block", {"revision": 1}),
            ):
                r = env.client.request(method, url, headers=oh, json=body)
                check(r.status_code == 409 and r.json()["detail"]["code"] == "last_owner", f"{method} {url} last owner {r.status_code} {r.text}")
            admin_id = create_admin(env, "probe_carol", "probe-carol-pass-1")
            oh = owner_headers(env)
            carol_csrf = login(env, "probe_carol", "probe-carol-pass-1")
            blocked_owner = env.client.post(
                f"/api/platform/accounts/{owner_id}/block", headers={"X-CSRF-Token": carol_csrf}, json={"revision": 1}
            )
            check(blocked_owner.status_code == 403, f"admin platform mutation {blocked_owner.status_code}")
            oh = owner_headers(env)
            stale = env.client.request("DELETE", f"/api/platform/accounts/{admin_id}", headers=oh, json={"revision": 7})
            check(stale.status_code == 409 and stale.json()["detail"]["code"] == "revision_conflict", "stale delete revision")
            conn = db.open_db(env.settings)
            try:
                second_owner = accounts.create_owner_with_password(conn, env.clock, "probe_owner2", "probe-owner2-pass-9")
            finally:
                conn.close()
            barrier = threading.Barrier(2)
            results = []
            lock = threading.Lock()

            def attempt(target_id, actor_id):
                connection = db.open_db(env.settings)
                try:
                    barrier.wait(timeout=3)
                    result = accounts.block_account(connection, env.clock, target_id, {"revision": 1}, actor_id)
                    with lock:
                        results.append(("ok", result["account"]["id"]))
                except Exception as exc:
                    with lock:
                        results.append(("error", getattr(exc, "code", type(exc).__name__)))
                finally:
                    connection.close()

            t1 = threading.Thread(target=attempt, args=(second_owner, owner_id))
            t2 = threading.Thread(target=attempt, args=(owner_id, second_owner))
            t1.start(); t2.start(); t1.join(timeout=5); t2.join(timeout=5)
            oks = [r for r in results if r[0] == "ok"]
            errs = [r for r in results if r[0] == "error"]
            check(len(oks) == 1 and len(errs) == 1 and errs[0][1] == "last_owner", f"concurrent owner block race {results}")
            conn = db.open_db(env.settings)
            try:
                active_owners = conn.execute("SELECT COUNT(*) c FROM accounts WHERE role='owner' AND revoked_at IS NULL").fetchone()["c"]
                check(active_owners == 1, f"active owners after race {active_owners}")
            finally:
                conn.close()
            conn = db.open_db(env.settings)
            try:
                active_owner_row = conn.execute(
                    "SELECT username FROM accounts WHERE role='owner' AND revoked_at IS NULL"
                ).fetchone()
                check(active_owner_row is not None, "no active owner after race")
                active_owner_name = active_owner_row["username"]
            finally:
                conn.close()
            active_owner_password = OWNER_PASSWORD if active_owner_name == OWNER_USERNAME else "probe-owner2-pass-9"
            active_owner_csrf = login(env, active_owner_name, active_owner_password)
            oh = {"X-CSRF-Token": active_owner_csrf}
            listing = env.client.get("/api/platform/admins", headers=oh).json()
            check(listing["owner_count"] == 1, f"owner_count {listing['owner_count']}")
            active_owner = next(a for a in listing["admins"] if a["role"] == "owner")
            demote = env.client.patch(
                f"/api/platform/accounts/{active_owner['id']}", headers=oh, json={"role": "admin", "revision": active_owner["revision"]}
            )
            check(demote.status_code == 409 and demote.json()["detail"]["code"] == "last_owner", f"demote last owner {demote.status_code} {demote.text}")
            # Delete the blocked second owner while an active owner remains is allowed.
            blocked_owner_payload = next(a for a in listing["blocked_admins"] if a["role"] == "owner")
            removed = env.client.request(
                "DELETE", f"/api/platform/accounts/{blocked_owner_payload['id']}", headers=oh,
                json={"revision": blocked_owner_payload["revision"]},
            )
            check(removed.status_code == 200, f"delete blocked second owner {removed.status_code} {removed.text}")
        RESULTS["scenarios"].append({"name": name, "passed": True, "metrics": {"race_results": results, "owner_count_after_race": 1, "blocked_second_owner_deleted": True}})
        return []
    except Exception as exc:
        RESULTS["scenarios"].append({"name": name, "passed": False, "failure": str(exc), "trace": traceback.format_exc()[-2000:]})
        return [str(exc)]


def scenario_revocation_streams(tmp_root: Path):
    name = "immediate-revocation-sse-download-upload-password-direct-api"
    try:
        with platform_env(tmp_root / "streams", streaming_station=True) as env:
            station = create_station(env, name="Probe Stream", slug="probe-stream")["station"]
            station_id = station["id"]
            admin_id = create_admin(env, "probe_stream", "probe-stream-pass-1", station_ids=[station_id])
            csrf = login(env, "probe_stream", "probe-stream-pass-1")
            headers = {"X-CSRF-Token": csrf}
            admin_cookie = env.client.cookies.get("vd_session")
            check(bool(admin_cookie), "stream admin cookie missing")
            check(env.client.get("/api/admin/stations/probe-stream/config", headers=headers).status_code == 200, "stream admin config pre-block")

            def block_soon():
                time.sleep(0.25)
                conn = db.open_db(env.settings)
                try:
                    accounts.block_account(conn, env.clock, admin_id, {"revision": account_revision(env, admin_id)}, env.owner["id"])
                finally:
                    conn.close()

            timer = threading.Thread(target=block_soon, daemon=True)
            timer.start()
            started = time.monotonic()
            quiet = env.client.get("/api/admin/stations/probe-stream/quiet-events", headers=headers)
            elapsed = time.monotonic() - started
            timer.join(timeout=3)
            check(quiet.status_code == 200, f"quiet SSE status {quiet.status_code}")
            check(elapsed < 4.0, f"quiet SSE did not close after revoke ({elapsed:.2f}s)")
            check("data: first" in quiet.text and "data: second" not in quiet.text, "quiet SSE leaked post-revoke data")
            reconnect = env.client.get("/api/admin/stations/probe-stream/quiet-events", headers=headers)
            check(reconnect.status_code == 401, f"revoked SSE reconnect {reconnect.status_code}")
            env.client.cookies.clear()
            env.client.cookies.set("vd_session", admin_cookie)
            check(env.client.get("/api/auth/me").json() == {"authenticated": False}, "revoked cookie authenticated after SSE block")
            check(env.client.post(
                "/api/auth/change-password", headers=headers,
                json={"current_password": "probe-stream-pass-1", "new_password": "probe-stream-pass-2", "password_confirm": "probe-stream-pass-2"},
            ).status_code == 401, "revoked password change not 401")
            check(env.client.get("/api/admin/stations/probe-stream/tracks", headers=headers).status_code == 401, "revoked direct tracks not 401")
            check(env.client.get("/api/platform/admins").status_code == 401, "revoked platform api not 401")
            public = env.client.get("/api/public/stations/probe-stream/now-playing")
            check(public.status_code == 200, f"public stream/now-playing broke on account revoke: {public.status_code}")

            # Unblock and verify old session stays dead, then new session works.
            conn = db.open_db(env.settings)
            try:
                accounts.unblock_account(conn, env.clock, admin_id, {"revision": account_revision(env, admin_id)}, env.owner["id"])
            finally:
                conn.close()
            env.client.cookies.clear()
            env.client.cookies.set("vd_session", admin_cookie)
            check(env.client.get("/api/auth/me").json() == {"authenticated": False}, "old session revived after unblock")
            env.client.cookies.clear()
            csrf = login(env, "probe_stream", "probe-stream-pass-1")
            headers = {"X-CSRF-Token": csrf}
            check(env.client.get("/api/admin/stations/probe-stream/config", headers=headers).status_code == 200, "new session after unblock not working")

            # In-flight download stream aborts after account block.
            timer = threading.Thread(target=block_soon, daemon=True)
            timer.start()
            started = time.monotonic()
            download = env.client.get("/api/admin/stations/probe-stream/slow-download", headers=headers)
            elapsed = time.monotonic() - started
            timer.join(timeout=3)
            check(download.status_code == 200, f"slow download status {download.status_code}")
            check(elapsed < 4.0, f"slow download did not abort after revoke ({elapsed:.2f}s)")
            check(download.content.startswith(b"first-chunk") and b"second-chunk" not in download.content, "download stream leaked second chunk")

        # In-flight multipart upload body is rejected before completing.
        with platform_env(tmp_root / "upload", streaming_station=True) as env:
            station = create_station(env, name="Probe Upload", slug="probe-upload")["station"]
            station_id = station["id"]
            admin_id = create_admin(env, "probe_uploader", "probe-upload-pass-1", station_ids=[station_id])
            csrf = login(env, "probe_uploader", "probe-upload-pass-1")
            token = env.client.cookies.get("vd_session")
            check(bool(token), "upload cookie missing")
            env.station.calls.clear()

            async def run_upload():
                transport = httpx.ASGITransport(app=env.app)
                chunks = [b"--probe-boundary\r\n", b"chunk-one\r\n", b"chunk-two\r\n", b"chunk-three\r\n--probe-boundary--\r\n"]

                async def body():
                    for chunk in chunks:
                        yield chunk
                        await asyncio.sleep(0.4)

                async def blocker():
                    await asyncio.sleep(0.15)
                    def do_block():
                        conn = db.open_db(env.settings)
                        try:
                            accounts.block_account(conn, env.clock, admin_id, {"revision": account_revision(env, admin_id)}, env.owner["id"])
                        finally:
                            conn.close()
                    await asyncio.to_thread(do_block)

                async with httpx.AsyncClient(transport=transport, base_url="https://radio.example.test") as client:
                    upload_task = asyncio.create_task(
                        client.post(
                            "/api/admin/stations/probe-upload/tracks",
                            headers={
                                "cookie": f"vd_session={token}",
                                "x-csrf-token": csrf,
                                "content-type": "multipart/form-data; boundary=probe-boundary",
                            },
                            content=body(),
                        )
                    )
                    block_task = asyncio.create_task(blocker())
                    response = await upload_task
                    await block_task
                    return response

            response = asyncio.run(run_upload())
            check(response.status_code in (401, 403), f"in-flight upload status {response.status_code}")
            check(
                not any(call.get("rest") == "tracks" and call.get("method") == "POST" for call in env.station.calls),
                "in-flight revoked upload reached station backend",
            )
            check(_acl_still_allowed(env.settings, admin_id, station_id) is False, "revoked uploader still ACL allowed")
        RESULTS["scenarios"].append({
            "name": name,
            "passed": True,
            "metrics": {
                "quiet_sse_elapsed_s": round(elapsed, 2),
                "quiet_sse_reconnect": 401,
                "download_aborted": True,
                "upload_status": response.status_code,
                "station_calls_after_revoked_upload": len(env.station.calls),
                "direct_api_401": True,
                "password_change_401": True,
                "public_now_playing_200": True,
            },
        })
        return []
    except Exception as exc:
        RESULTS["scenarios"].append({"name": name, "passed": False, "failure": str(exc), "trace": traceback.format_exc()[-2000:]})
        return [str(exc)]


def scenario_migration_sanitize(tmp_root: Path):
    name = "legacy-migration-schema-parity-and-error-sanitization"
    try:
        # Schema mirror parity.
        schema_sql = (BACKEND.parent / "deploy" / "platform_schema.sql").read_text(encoding="utf-8")
        a = sqlite3.connect(":memory:")
        b = sqlite3.connect(":memory:")
        try:
            a.executescript(db.SCHEMA)
            b.executescript(schema_sql)
            ta = [r[0] for r in a.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name")]
            tb = [r[0] for r in b.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name")]
            check(ta == tb, f"schema tables mismatch {ta} != {tb}")
            for table in ta:
                ca = [tuple(r) for r in a.execute(f"PRAGMA table_info({table})")]
                cb = [tuple(r) for r in b.execute(f"PRAGMA table_info({table})")]
                check(ca == cb, f"schema columns mismatch in {table}")
            ia = sorted(r[0] for r in a.execute("SELECT name FROM sqlite_master WHERE type='index' AND sql IS NOT NULL"))
            ib = sorted(r[0] for r in b.execute("SELECT name FROM sqlite_master WHERE type='index' AND sql IS NOT NULL"))
            check(ia == ib, "schema index mismatch")
        finally:
            a.close(); b.close()

        # Legacy revoked account cleanup on init, idempotent.
        with platform_env(tmp_root / "legacy") as env:
            station = create_station(env, name="Probe Legacy", slug="probe-legacy")["station"]
            station_id = station["id"]
            legacy_id = create_admin(env, "probe_legacy", "probe-legacy-pass-1", station_ids=[station_id])
            conn = db.open_db(env.settings)
            try:
                session = security.create_session(conn, legacy_id, env.clock)
                check(bool(session), "legacy session not created")
                stamp = to_iso(env.clock.now())
                conn.execute(
                    "INSERT INTO password_reset_tokens(id, token_hash, account_id, created_by, created_at, expires_at) VALUES('rst_probe_legacy', ?, ?, ?, ?, ?)",
                    (security.hash_token("probe-legacy-reset-token"), legacy_id, env.owner["id"], stamp, stamp),
                )
                conn.execute("UPDATE accounts SET revoked_at=? WHERE id=?", (stamp, legacy_id))
                conn.commit()
            finally:
                conn.close()
            db.init_db(env.settings)
            conn = db.open_db(env.settings)
            try:
                row = conn.execute("SELECT revoked_at FROM accounts WHERE id=?", (legacy_id,)).fetchone()
                check(row is not None and row["revoked_at"] == stamp, "legacy revoked account deleted/changed")
                check(conn.execute("SELECT COUNT(*) c FROM sessions WHERE account_id=?", (legacy_id,)).fetchone()["c"] == 0, "legacy sessions not cleaned")
                reset = conn.execute("SELECT revoked_at FROM password_reset_tokens WHERE id='rst_probe_legacy'").fetchone()
                check(reset["revoked_at"] is not None, "legacy reset token not revoked")
                check(conn.execute("SELECT COUNT(*) c FROM station_admins WHERE account_id=?", (legacy_id,)).fetchone()["c"] == 1, "legacy assignments deleted")
                first_revoked = row["revoked_at"]
            finally:
                conn.close()
            db.init_db(env.settings)
            conn = db.open_db(env.settings)
            try:
                row = conn.execute("SELECT revoked_at FROM accounts WHERE id=?", (legacy_id,)).fetchone()
                check(row is not None and row["revoked_at"] == first_revoked, "legacy migration not idempotent")
            finally:
                conn.close()

        # Error sanitizer boundary.
        fallback = "Не удалось запустить движок. Проверьте службу и журнал."
        check(sanitize_user_error("Не удалось запустить движок.", fallback=fallback) == "Не удалось запустить движок.", "safe short Russian changed")
        for raw in (
            "Traceback (most recent call last): boom",
            "stderr: boom",
            "/etc/vdradio/secret",
            "line1\nline2",
            "x" * 300,
            "Exception: PermissionError",
            "boom = 1",
        ):
            out = sanitize_user_error(raw, fallback=fallback)
            check(out == fallback, f"raw error not sanitized: {raw[:30]} -> {out}")
        check(sanitize_user_error("", fallback=fallback) is None, "empty error should be None")
        check(sanitize_user_error(None, fallback=fallback) is None, "None error should be None")
        detail = sanitize_log_detail("line1\nline2\x00 " + "z" * 600, limit=40)
        check("\n" not in detail and "\x00" not in detail and len(detail) <= 40, "log detail sanitation")
        RESULTS["scenarios"].append({
            "name": name,
            "passed": True,
            "metrics": {"schema_tables": len(ta), "legacy_blocked_preserved": True, "legacy_idempotent": True, "sanitizer_cases_passed": 9},
        })
        return []
    except Exception as exc:
        RESULTS["scenarios"].append({"name": name, "passed": False, "failure": str(exc), "trace": traceback.format_exc()[-2000:]})
        return [str(exc)]


def main():
    work = Path(tempfile.mkdtemp(prefix="backend-probe-", dir=TMP_ROOT))
    failures = []
    scenarios = [
        ("block", lambda: scenario_block_unblock(work / "block")),
        ("delete", lambda: scenario_delete(work / "delete")),
        ("last_owner", lambda: scenario_last_owner_and_acl(work / "owner")),
        ("revocation", lambda: scenario_revocation_streams(work / "revocation")),
        ("migration_sanitize", lambda: scenario_migration_sanitize(work / "migration")),
    ]
    try:
        for label, fn in scenarios:
            print(f"=== {label} ===", flush=True)
            failures.extend(fn())
            print(json.dumps(RESULTS["scenarios"][-1], ensure_ascii=False, indent=2), flush=True)
    finally:
        shutil.rmtree(work, ignore_errors=True)
    RESULTS["summary"] = {
        "scenarios": len(RESULTS["scenarios"]),
        "passed": sum(1 for s in RESULTS["scenarios"] if s["passed"]),
        "failed": sum(1 for s in RESULTS["scenarios"] if not s["passed"]),
    }
    (EVIDENCE / "backend-probe.json").write_text(json.dumps(RESULTS, ensure_ascii=False, indent=2), encoding="utf-8")
    print("SUMMARY:", json.dumps(RESULTS["summary"], ensure_ascii=False))
    if failures:
        print("FAILURES:", failures, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
