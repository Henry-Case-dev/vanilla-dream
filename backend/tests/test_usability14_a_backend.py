"""VD-RADIO-USABILITY-14 direction A backend contracts.

Covers owner-only technical services, durable maintenance, global platform
recovery operation/status/executor, pending-switch cancellation, product stop
synchronization and migration/allow-list safety.
"""

from __future__ import annotations

from tests.helpers import live_revision

import dataclasses
import importlib.util
import json
import os
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import db as station_db
from app.main import create_app
from app.platform import db as platform_db
from app.platform.config import PlatformSettings
from app.platform.runtime import RuntimeRunner
from tests.conftest import FakeEngine, FakeIcecast, FakeRunner as StationFakeRunner
from tests.helpers import make_playlist, play_next, upload_and_get, write_mp3
from tests.test_platform_support import (
    OWNER_PASSWORD,
    OWNER_USERNAME,
    FakeRunner as PlatformFakeRunner,
    create_admin,
    create_station,
    login,
    make_settings,
    platform_env,
    station_token,
)


def as_user(env, username: str, password: str) -> dict:
    return {"X-CSRF-Token": login(env, username, password)}


def owner_headers(env) -> dict:
    return as_user(env, OWNER_USERNAME, OWNER_PASSWORD)


class RecoveryRunner(PlatformFakeRunner):
    def __init__(self, *, fail: bool = False) -> None:
        super().__init__()
        self.platform_calls: list[tuple[str, str | None]] = []
        self.fail = fail

    def request_platform_restart(self, operation_id: str, *, correlation_id=None):
        self.platform_calls.append((operation_id, correlation_id))
        if self.fail:
            raise RuntimeError("recovery queue boom secret-free")
        return {
            "ok": True,
            "action": "platform_restart",
            "operation_id": operation_id,
            "correlation_id": correlation_id or "corr",
        }


def _station_rows(env) -> dict[str, dict]:
    conn = platform_db.open_db(env.settings)
    try:
        return {
            row["id"]: dict(row)
            for row in conn.execute("SELECT * FROM stations").fetchall()
        }
    finally:
        conn.close()


def _write_operation_status(env, operation_id: str, payload: dict) -> Path:
    directory = env.settings.db_path.parent / "operations"
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{operation_id}.json"
    path.write_text(
        json.dumps({"operation_id": operation_id, **payload}, ensure_ascii=False),
        encoding="utf-8",
    )
    return path


# ---------------------------------------------------------------------------
# 1. Owner-only restart aliases and product start/stop
# ---------------------------------------------------------------------------


def test_restart_aliases_are_owner_only_and_product_aliases_stay_working(tmp_path):
    with platform_env(tmp_path) as env:
        station = create_station(
            env, name="Alias Radio", slug="alias-radio",
            icon="Orbit", color="#B9A5E8"
        )["station"]
        sid, slug = station["id"], station["slug"]
        admin_id = create_admin(
            env, "alias-admin", "alias-pass-1",
            can_create=True, station_ids=[sid]
        )
        admin_headers = as_user(env, "alias-admin", "alias-pass-1")

        # Admin + can_create + station access still cannot restart the engine
        # or services through any alias, and an anonymous caller is rejected.
        env.runner.calls.clear()
        for path in (
            f"/api/admin/stations/{slug}/restart",
            f"/api/admin/stations/{slug}/station/restart",
        ):
            denied = env.client.post(path, headers=admin_headers)
            assert denied.status_code == 403, (path, denied.text)
            anon = env.client.post(path)
            assert anon.status_code in (401, 403), (path, anon.text)
            no_csrf = env.client.post(path, headers={"X-CSRF-Token": "wrong"})
            assert no_csrf.status_code == 403
            assert no_csrf.json()["detail"]["code"] == "csrf_failed"
        # Owner still needs CSRF for the legacy alias.
        owner = owner_headers(env)
        no_csrf = env.client.post(
            f"/api/admin/stations/{slug}/restart",
            headers={"X-CSRF-Token": "wrong"},
        )
        assert no_csrf.status_code == 403
        assert no_csrf.json()["detail"]["code"] == "csrf_failed"
        assert env.runner.calls == []

        # Product start/stop aliases stay available to the assigned admin.
        admin_headers = as_user(env, "alias-admin", "alias-pass-1")
        for start_path in (
            f"/api/admin/stations/{slug}/start",
            f"/api/admin/stations/{slug}/station/start",
        ):
            started = env.client.post(start_path, headers=admin_headers)
            assert started.status_code == 200, started.text
            assert ("start", sid) in env.runner.calls
            row = _station_rows(env)[sid]
            assert row["desired_state"] == "playing"
            assert row["observed_state"] == "running"

            stopped = env.client.post(
                start_path.replace("/start", "/stop"), headers=admin_headers
            )
            assert stopped.status_code == 200, stopped.text
            assert ("stop", sid) in env.runner.calls
            row = _station_rows(env)[sid]
            assert row["desired_state"] == "stopped"
            assert row["observed_state"] == "stopped"
        # Product stop asked the running station backend to converge its local
        # state/queue and purge deferred deletions.
        assert env.station.finalize_calls >= 2

        # Owner restart alias is an owner-only technical restart preserving the
        # stopped desired intent (does not switch the broadcast on).
        owner = owner_headers(env)
        env.runner.calls.clear()
        restarted = env.client.post(
            f"/api/admin/stations/{slug}/restart", headers=owner
        )
        assert restarted.status_code == 200, restarted.text
        assert ("restart_backend", sid) in env.runner.calls
        assert not any(call[0] in ("start", "restart") for call in env.runner.calls)
        row = _station_rows(env)[sid]
        assert row["desired_state"] == "stopped"
        assert row["observed_state"] == "stopped"
        assert restarted.json()["operation_id"].startswith("op_")

        # Legacy station/restart alias has the same owner-only contract.
        env.runner.calls.clear()
        env.client.post(
            f"/api/admin/stations/{slug}/start", headers=owner
        )
        restarted2 = env.client.post(
            f"/api/admin/stations/{slug}/station/restart", headers=owner
        )
        assert restarted2.status_code == 200, restarted2.text
        assert ("restart", sid) in env.runner.calls
        assert _station_rows(env)[sid]["desired_state"] == "playing"


def test_platform_gateway_blocks_admin_restart_through_proxy_paths(tmp_path):
    with platform_env(tmp_path) as env:
        station = create_station(
            env, name="Proxy Restart", slug="proxy-restart",
            icon="Orbit", color="#B9A5E8"
        )["station"]
        sid, slug = station["id"], station["slug"]
        create_admin(env, "proxy-admin", "proxy-pass-1", station_ids=[sid])
        admin_headers = as_user(env, "proxy-admin", "proxy-pass-1")
        env.runner.calls.clear()
        env.station.calls.clear()
        # Catch-all is only a fallback; even a non-canonical spelling must not
        # proxy an engine restart to the station backend.
        for path in (
            f"/api/admin/stations/{slug}/station/restart/",
            f"/api/admin/stations/{slug}/station/restart",
            f"/api/admin/stations/{slug}/restart",
        ):
            response = env.client.post(path, headers=admin_headers, follow_redirects=True)
            assert response.status_code in (403, 404, 405), (path, response.status_code, response.text)
        assert env.station.calls == []
        assert env.runner.calls == []


# ---------------------------------------------------------------------------
# 2. Owner-only station technical services and durable maintenance
# ---------------------------------------------------------------------------


def test_owner_station_services_maintenance_start_stop_restart_semantics(tmp_path):
    with platform_env(tmp_path) as env:
        station = create_station(
            env, name="Services Radio", slug="services-radio",
            icon="Orbit", color="#B9A5E8"
        )["station"]
        sid, slug = station["id"], station["slug"]
        create_admin(
            env, "svc-admin", "svc-pass-1", can_create=True, station_ids=[sid]
        )
        owner = env.owner_headers

        # Product start makes the station intent playing.
        assert env.client.post(
            f"/api/admin/stations/{slug}/start", headers=owner
        ).status_code == 200
        assert _station_rows(env)[sid]["desired_state"] == "playing"

        # Admin/anon cannot use the owner technical service API.
        admin_headers = as_user(env, "svc-admin", "svc-pass-1")
        for action in ("start", "stop", "restart"):
            path = f"/api/platform/stations/{sid}/services/{action}"
            denied = env.client.post(path, headers=admin_headers)
            assert denied.status_code == 403, (action, denied.text)
            anon = env.client.post(path)
            assert anon.status_code in (401, 403)
            no_csrf = env.client.post(path, headers={"X-CSRF-Token": "wrong"})
            assert no_csrf.status_code == 403

        owner = owner_headers(env)
        # Technical stop: durable maintenance, engine+backend stopped,
        # desired_state intent preserved, no false on_air anywhere.
        env.runner.calls.clear()
        stopped = env.client.post(
            f"/api/platform/stations/{sid}/services/stop", headers=owner
        )
        assert stopped.status_code == 200, stopped.text
        body = stopped.json()
        assert body["ok"] is True
        assert body["operation_id"].startswith("op_")
        assert body["correlation_id"]
        assert body["action"] == "stop"
        assert body["station_id"] == sid
        assert body["maintenance"] is True
        assert body["maintenance_state"] == "maintenance"
        assert body["runtime"]["desired_state"] == "playing"
        assert body["runtime"]["observed_state"] == "stopped"
        assert body["station"]["maintenance"] is True
        assert body["station"]["maintenance_state"] == "maintenance"
        assert "backend" in body["services"] and "engine" in body["services"]
        assert ("stop_engine", sid) in env.runner.calls
        assert ("stop_backend", sid) in env.runner.calls
        row = _station_rows(env)[sid]
        assert row["maintenance"] == 1
        assert row["maintenance_since"]
        assert row["desired_state"] == "playing"
        assert row["observed_state"] == "stopped"

        # Admin station list/public payload expose maintenance and status off.
        admin_headers = as_user(env, "svc-admin", "svc-pass-1")
        listing = env.client.get("/api/admin/stations", headers=admin_headers).json()
        item = next(s for s in listing["stations"] if s["id"] == sid)
        assert item["maintenance"] is True
        assert item["maintenance_state"] == "maintenance"
        assert item["status"] == "off"
        assert item["reason"] == "maintenance"
        public = env.client.get(f"/api/public/stations/{slug}").json()
        assert public["maintenance"] is True
        assert public["maintenance_state"] == "maintenance"
        assert public["status"] == "off"
        assert public["desired"] == "playing"
        now = env.client.get(f"/api/public/stations/{slug}/now-playing").json()
        assert now["station"]["maintenance"] is True
        assert now["station"]["maintenance_state"] == "maintenance"
        assert now["station"]["status"] == "off"
        # Admin station state/status proxy also exposes maintenance and never
        # presents a false on-air status.
        state_proxy = env.client.get(
            f"/api/admin/stations/{slug}/station/state", headers=admin_headers
        ).json()
        assert state_proxy["maintenance"] is True
        assert state_proxy["status"] == "off"
        assert state_proxy["reason"] == "maintenance"
        owner = owner_headers(env)
        services = env.client.get("/api/platform/services").json()
        svc_entry = next(s for s in services["stations"] if s["id"] == sid)
        assert svc_entry["maintenance"] is True
        assert sid in services["maintenance"]["station_ids"]

        # Product start is rejected with a clear 409 during maintenance, for
        # both the assigned admin and the owner.
        for username, password in (
            ("svc-admin", "svc-pass-1"),
            (OWNER_USERNAME, OWNER_PASSWORD),
        ):
            headers = as_user(env, username, password)
            rejected = env.client.post(
                f"/api/admin/stations/{slug}/start", headers=headers
            )
            assert rejected.status_code == 409, rejected.text
            assert rejected.json()["detail"]["code"] == "maintenance_active"
            assert rejected.json()["detail"]["maintenance_state"] == "maintenance"
        admin_headers = as_user(env, "svc-admin", "svc-pass-1")
        owner = owner_headers(env)

        # Internal engine start/restart via the per-station token is blocked by
        # maintenance; the per-station token is not an owner credential.
        internal_headers = {
            "X-VD-Platform-Token": station_token(env, sid),
            "X-VD-Station-Id": sid,
        }
        for action in ("start_engine", "restart_engine"):
            blocked = env.client.post(
                "/internal/platform/engine/lifecycle",
                headers=internal_headers,
                json={"station_id": sid, "action": action},
            )
            assert blocked.status_code == 409, (action, blocked.text)
            assert blocked.json()["detail"]["code"] == "maintenance_active"

        # Product stop remains available during maintenance and updates intent.
        admin_headers = as_user(env, "svc-admin", "svc-pass-1")
        stopped_product = env.client.post(
            f"/api/admin/stations/{slug}/stop", headers=admin_headers
        )
        assert stopped_product.status_code == 200, stopped_product.text
        assert _station_rows(env)[sid]["desired_state"] == "stopped"
        assert _station_rows(env)[sid]["maintenance"] == 1

        # Technical start with desired=stopped brings up the backend only and
        # clears maintenance explicitly.
        owner = owner_headers(env)
        env.runner.calls.clear()
        started_backend = env.client.post(
            f"/api/platform/stations/{sid}/services/start", headers=owner
        )
        assert started_backend.status_code == 200, started_backend.text
        assert env.runner.calls == [("start_backend", sid)]
        assert started_backend.json()["maintenance"] is False
        row = _station_rows(env)[sid]
        assert row["maintenance"] == 0
        assert row["desired_state"] == "stopped"
        assert row["observed_state"] == "stopped"

        # Technical start with desired=playing restores the broadcast engine.
        assert env.client.post(
            f"/api/admin/stations/{slug}/start", headers=owner
        ).status_code == 200
        row = _station_rows(env)[sid]
        row_conn = platform_db.open_db(env.settings)
        try:
            with platform_db.transaction(row_conn):
                row_conn.execute(
                    "UPDATE stations SET maintenance = 1, maintenance_since = ? WHERE id = ?",
                    ("2026-12-14T10:00:00Z", sid),
                )
        finally:
            row_conn.close()
        env.runner.calls.clear()
        restored = env.client.post(
            f"/api/platform/stations/{sid}/services/start", headers=owner
        )
        assert restored.status_code == 200, restored.text
        assert env.runner.calls == [("start", sid)]
        assert restored.json()["runtime"]["desired_state"] == "playing"
        assert restored.json()["runtime"]["observed_state"] == "running"
        assert restored.json()["maintenance"] is False

        # Technical restart preserves intent; stopped stations never start the
        # air engine.
        env.runner.calls.clear()
        restarted = env.client.post(
            f"/api/platform/stations/{sid}/services/restart", headers=owner
        )
        assert restarted.status_code == 200, restarted.text
        assert env.runner.calls == [("restart", sid)]
        assert env.client.post(
            f"/api/admin/stations/{slug}/stop", headers=owner
        ).status_code == 200
        env.runner.calls.clear()
        restarted_stopped = env.client.post(
            f"/api/platform/stations/{sid}/services/restart", headers=owner
        )
        assert restarted_stopped.status_code == 200, restarted_stopped.text
        assert env.runner.calls == [("restart_backend", sid)]
        assert _station_rows(env)[sid]["desired_state"] == "stopped"
        assert restarted_stopped.json()["maintenance"] is False


def test_station_service_errors_ids_station_readiness_and_failure_record(tmp_path):
    with platform_env(tmp_path) as env:
        station = create_station(
            env, name="Error Radio", slug="error-radio",
            icon="Orbit", color="#B9A5E8"
        )["station"]
        sid = station["id"]
        owner = env.owner_headers
        # Unknown/malformed station, action and deleting/not-ready states.
        assert env.client.post(
            "/api/platform/stations/st_ffffffffffff/services/start", headers=owner
        ).status_code == 404
        assert env.client.post(
            "/api/platform/stations/not-an-id/services/start", headers=owner
        ).status_code == 404
        invalid_action = env.client.post(
            f"/api/platform/stations/{sid}/services/shell", headers=owner
        )
        assert invalid_action.status_code == 422
        conn = platform_db.open_db(env.settings)
        try:
            with platform_db.transaction(conn):
                conn.execute("UPDATE stations SET deleting = 1 WHERE id = ?", (sid,))
        finally:
            conn.close()
        deleting = env.client.post(
            f"/api/platform/stations/{sid}/services/start", headers=owner
        )
        assert deleting.status_code == 409
        assert deleting.json()["detail"]["code"] == "station_unavailable"
        conn = platform_db.open_db(env.settings)
        try:
            with platform_db.transaction(conn):
                conn.execute("UPDATE stations SET deleting = 0 WHERE id = ?", (sid,))
        finally:
            conn.close()

        # Worker failure returns sanitized 502 with diagnostics and durable
        # failed operation.
        env.runner.fail_actions.add("stop_backend")
        failed = env.client.post(
            f"/api/platform/stations/{sid}/services/stop", headers=owner
        )
        assert failed.status_code == 502, failed.text
        detail = failed.json()["detail"]
        assert detail["code"] == "station_service_failed"
        assert detail["error_id"]
        assert detail["operation_id"].startswith("op_")
        assert detail["correlation_id"]
        assert "runner failed" not in json.dumps(detail)
        assert _station_rows(env)[sid]["maintenance"] == 1
        op = env.client.get(
            f"/api/platform/services/operations/{detail['operation_id']}",
            headers=owner,
        )
        assert op.status_code == 200, op.text
        assert op.json()["status"] == "failed"
        assert op.json()["error"]
        assert op.json()["error_id"] == detail["error_id"]

        # A subsequent explicit owner start recovers from maintenance failure.
        env.runner.fail_actions.clear()
        recovered = env.client.post(
            f"/api/platform/stations/{sid}/services/start", headers=owner
        )
        assert recovered.status_code == 200, recovered.text
        assert _station_rows(env)[sid]["maintenance"] == 0


def test_owner_role_is_rechecked_and_revoked_account_fails_closed(tmp_path):
    with platform_env(tmp_path) as env:
        station = create_station(
            env, name="Role Radio", slug="role-radio",
            icon="Orbit", color="#B9A5E8"
        )["station"]
        admin_id = create_admin(
            env, "fresh-admin", "fresh-pass-1", station_ids=[station["id"]]
        )
        headers = as_user(env, "fresh-admin", "fresh-pass-1")
        # Demote in the DB after login: the session role is checked fresh by
        # dependencies and the side-effect lock.
        conn = platform_db.open_db(env.settings)
        try:
            with platform_db.transaction(conn):
                conn.execute(
                    "UPDATE accounts SET role = 'owner' WHERE id = ?", (admin_id,)
                )
                conn.execute(
                    "UPDATE accounts SET role = 'admin' WHERE id = ?", (admin_id,)
                )
        finally:
            conn.close()
        denied = env.client.post(
            f"/api/platform/stations/{station['id']}/services/stop",
            headers=headers,
        )
        assert denied.status_code == 403


# ---------------------------------------------------------------------------
# 3. Global platform restart operation, idempotency and status
# ---------------------------------------------------------------------------


def test_global_radio_restart_is_owner_only_idempotent_and_reconciled(tmp_path):
    with platform_env(tmp_path) as env:
        first = create_station(
            env, name="Global One", slug="global-one",
            icon="Orbit", color="#B9A5E8"
        )["station"]
        second = create_station(
            env, name="Global Two", slug="global-two",
            icon="Star", color="#93D18D"
        )["station"]
        assert env.client.post(
            f"/api/admin/stations/{first['slug']}/start", headers=env.owner_headers
        ).status_code == 200
        runner = RecoveryRunner()
        env.app.state.runtime_runner = runner
        create_admin(
            env, "global-admin", "global-pass-1",
            can_create=True, station_ids=[first["id"], second["id"]]
        )
        admin_headers = as_user(env, "global-admin", "global-pass-1")

        path = "/api/platform/services/radio/restart"
        assert env.client.post(path, headers=admin_headers).status_code == 403
        assert env.client.post(path).status_code in (401, 403)
        assert env.client.post(path, headers={"X-CSRF-Token": "bad"}).status_code in (401, 403)
        owner = owner_headers(env)
        first_response = env.client.post(path, headers=owner)
        assert first_response.status_code == 202, first_response.text
        data = first_response.json()
        assert data["scope"] == "all_radio"
        assert data["status"] in ("queued", "running")
        assert data["operation_id"].startswith("op_")
        assert {item["id"] for item in data["affected_stations"]} == {
            first["id"], second["id"]
        }
        assert len(runner.platform_calls) == 1
        op_id = data["operation_id"]
        assert runner.platform_calls[0][0] == op_id

        # Concurrent/duplicate request returns the existing operation and does
        # not queue a second parallel recovery.
        duplicate = env.client.post(path, headers=owner)
        assert duplicate.status_code == 202
        assert duplicate.json()["operation_id"] == op_id
        assert duplicate.json().get("reused") is True
        assert len(runner.platform_calls) == 1

        # Status file reconciliation: running -> completed.
        _write_operation_status(
            env,
            op_id,
            {
                "scope": "all_radio",
                "status": "running",
                "started_at": "2026-12-14T10:00:01Z",
                "finished_at": None,
                "current_step": "restarting_gateway",
                "error_id": None,
                "error": None,
                "stations": [],
            },
        )
        running = env.client.get(
            f"/api/platform/services/operations/{op_id}", headers=owner
        )
        assert running.status_code == 200, running.text
        assert running.json()["status"] == "running"
        assert running.json()["current_step"] == "restarting_gateway"
        admin_headers = as_user(env, "global-admin", "global-pass-1")
        assert env.client.get(
            f"/api/platform/services/operations/{op_id}", headers=admin_headers
        ).status_code == 403
        owner = owner_headers(env)

        stations_result = [
            {"id": first["id"], "status": "broadcast_restored"},
            {"id": second["id"], "status": "backend_started_stopped"},
        ]
        _write_operation_status(
            env,
            op_id,
            {
                "scope": "all_radio",
                "status": "completed",
                "started_at": "2026-12-14T10:00:01Z",
                "finished_at": "2026-12-14T10:00:20Z",
                "current_step": "completed",
                "error_id": None,
                "error": None,
                "stations": stations_result,
            },
        )
        completed = env.client.get(
            f"/api/platform/services/operations/{op_id}", headers=owner
        )
        assert completed.status_code == 200, completed.text
        payload = completed.json()
        assert payload["status"] == "completed"
        assert payload["finished_at"] == "2026-12-14T10:00:20Z"
        assert payload["stations"] == stations_result

        services = env.client.get("/api/platform/services").json()
        assert services["platform_operation"]["operation_id"] == op_id
        assert services["platform_operation"]["status"] == "completed"
        assert services["station_count"] == 2
        assert services["services"]
        for item in services["stations"]:
            assert "maintenance" in item and "maintenance_state" in item

        # A new operation is allowed once the previous one is terminal.
        again = env.client.post(path, headers=owner)
        assert again.status_code == 202
        assert again.json()["operation_id"] != op_id
        assert len(runner.platform_calls) == 2

        # Unknown operation id is an honest 404 (owner read).
        assert env.client.get(
            "/api/platform/services/operations/op_ffffffffffffffff",
            headers=owner,
        ).status_code == 404
        assert env.client.get(
            "/api/platform/services/operations/bad", headers=owner
        ).status_code == 404


def test_global_recovery_queue_failure_is_recorded_without_secrets(tmp_path):
    with platform_env(tmp_path) as env:
        runner = RecoveryRunner(fail=True)
        env.app.state.runtime_runner = runner
        response = env.client.post(
            "/api/platform/services/radio/restart", headers=env.owner_headers
        )
        assert response.status_code == 202, response.text
        op_id = response.json()["operation_id"]
        status = env.client.get(
            f"/api/platform/services/operations/{op_id}", headers=env.owner_headers
        ).json()
        assert status["status"] == "failed"
        assert status["error_id"]
        assert "secret-free" not in json.dumps(status)
        # A failed queueing attempt no longer blocks a fresh recovery request.
        runner.fail = False
        retried = env.client.post(
            "/api/platform/services/radio/restart", headers=env.owner_headers
        )
        assert retried.status_code == 202
        assert retried.json()["operation_id"] != op_id
        assert len(runner.platform_calls) == 2


# ---------------------------------------------------------------------------
# 4. Global recovery executor + migration + pending cancel + product stop
# ---------------------------------------------------------------------------


def _load_deploy_module(name: str, filename: str):
    deploy = Path(__file__).resolve().parents[2] / "deploy"
    spec = importlib.util.spec_from_file_location(name, deploy / filename)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def test_platform_recovery_executor_restarts_only_radio_units_and_preserves_intent(tmp_path):
    module = _load_deploy_module("platform_recovery_u14", "platform_recovery.py")
    db_path = tmp_path / "platform.db"
    schema = (
        Path(__file__).resolve().parents[2] / "deploy" / "platform_schema.sql"
    ).read_text(encoding="utf-8")
    conn = sqlite3.connect(str(db_path))
    try:
        conn.executescript(schema)
        station_specs = [
            ("st_000000000001", "playing-lib", "playing", 0, 2),
            ("st_000000000002", "playing-empty", "playing", 0, 0),
            ("st_000000000003", "stopped-lib", "stopped", 0, 1),
            ("st_000000000004", "maint-playing", "playing", 1, 1),
        ]
        affected = []
        for index, (sid, slug, desired, maintenance, track_count) in enumerate(
            station_specs, start=1
        ):
            data_dir = tmp_path / "stations" / sid
            data_dir.mkdir(parents=True)
            sconn = sqlite3.connect(str(data_dir / "app.db"))
            try:
                sconn.execute(
                    "CREATE TABLE tracks(id TEXT PRIMARY KEY, pending_delete INTEGER DEFAULT 0)"
                )
                for track_index in range(track_count):
                    sconn.execute(
                        "INSERT INTO tracks(id, pending_delete) VALUES(?, 0)",
                        (f"t{track_index}",),
                    )
                sconn.commit()
            finally:
                sconn.close()
            now = "2026-12-14T10:00:00Z"
            conn.execute(
                "INSERT INTO stations(id, slug, name, icon, color, order_index, port, data_dir, "
                "created_at, updated_at, desired_state, maintenance) "
                "VALUES(?, ?, ?, 'Orbit', '#B9A5E8', ?, ?, ?, ?, ?, ?, ?)",
                (
                    sid,
                    slug,
                    f"Station {index}",
                    index,
                    8200 + index,
                    str(data_dir),
                    now,
                    now,
                    desired,
                    maintenance,
                ),
            )
            affected.append(
                {
                    "id": sid,
                    "slug": slug,
                    "name": f"Station {index}",
                    "desired_state": desired,
                    "maintenance": bool(maintenance),
                }
            )
        op_id = "op_0123456789abcdef"
        conn.execute(
            "INSERT INTO platform_operations(id, scope, action, status, affected_stations, "
            "created_at, updated_at) VALUES(?, 'all_radio', 'restart', 'queued', ?, ?, ?)",
            (op_id, json.dumps(affected), now, now),
        )
        conn.commit()
    finally:
        conn.close()

    calls: list[tuple[str, str]] = []
    active: set[str] = set()

    class FakeSystemctl:
        def __call__(self, verb: str, unit: str):
            calls.append((verb, unit))
            if verb in ("start", "restart"):
                active.add(unit)
            elif verb == "stop":
                active.discard(unit)
            return True, "ok"

        def active(self, unit: str) -> bool:
            return unit in active

    status_dir = tmp_path / "operations"
    cfg = module.RecoveryConfig(
        operation_id=op_id,
        platform_db=db_path,
        status_dir=status_dir,
        platform_secret=tmp_path / "platform.secret",
        systemctl=tmp_path / "fake-systemctl",
        gateway_url="http://127.0.0.1:8100/api/public/stations",
        gateway_timeout=0.0,
        service_timeout=1.0,
        poll_interval=0.01,
    )
    rc = module.run_recovery(
        cfg,
        systemctl=FakeSystemctl(),
        gateway_healthy=lambda: True,
    )
    assert rc == 0
    status = json.loads((status_dir / f"{op_id}.json").read_text(encoding="utf-8"))
    assert status["status"] == "completed"
    assert status["finished_at"]
    by_id = {item["id"]: item for item in status["stations"]}
    assert by_id["st_000000000001"]["status"] == "broadcast_restored"
    assert by_id["st_000000000002"]["status"] == "backend_started_empty"
    assert by_id["st_000000000003"]["status"] == "backend_started_stopped"
    assert by_id["st_000000000004"]["status"] == "maintenance_kept"

    units = [unit for _verb, unit in calls]
    assert all(unit.startswith("vanilla-dream-radio-") for unit in units), units
    # Shared recovery order: provision worker -> Icecast -> gateway.
    restart_units = [unit for verb, unit in calls if verb == "restart"]
    assert restart_units == [
        "vanilla-dream-radio-provision.service",
        "vanilla-dream-radio-icecast.service",
        "vanilla-dream-radio-api.service",
    ]
    # Engine starts only for the non-empty desired=playing, non-maintenance one.
    engine_starts = [
        unit
        for verb, unit in calls
        if verb == "start" and "liquidsoap@" in unit
    ]
    assert engine_starts == [
        "vanilla-dream-radio-liquidsoap@st_000000000001.service"
    ]
    # Maintenance station backend is never started.
    started_backends = {
        unit
        for verb, unit in calls
        if verb == "start" and "-station@" in unit
    }
    assert "vanilla-dream-radio-station@st_000000000004.service" not in started_backends
    assert "vanilla-dream-radio-station@st_000000000001.service" in started_backends
    assert "vanilla-dream-radio-station@st_000000000002.service" in started_backends
    assert "vanilla-dream-radio-station@st_000000000003.service" in started_backends


def test_platform_recovery_executor_failure_is_reported(tmp_path):
    module = _load_deploy_module("platform_recovery_fail_u14", "platform_recovery.py")
    db_path = tmp_path / "platform.db"
    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute(
            "CREATE TABLE platform_operations(id TEXT PRIMARY KEY, scope TEXT, status TEXT, "
            "affected_stations TEXT)"
        )
        op_id = "op_abcdef0123456789"
        conn.execute(
            "INSERT INTO platform_operations VALUES(?, 'all_radio', 'queued', '[]')",
            (op_id,),
        )
        conn.commit()
    finally:
        conn.close()

    def failing(verb: str, unit: str):
        return (False, "boom") if (verb == "restart" and "icecast" in unit) else (True, "ok")

    status_dir = tmp_path / "operations"
    cfg = module.RecoveryConfig(
        operation_id=op_id,
        platform_db=db_path,
        status_dir=status_dir,
        platform_secret=tmp_path / "secret",
        systemctl=tmp_path / "systemctl",
        gateway_url="http://invalid",
        gateway_timeout=0.0,
        service_timeout=0.1,
        poll_interval=0.01,
    )
    assert module.run_recovery(cfg, systemctl=failing, gateway_healthy=lambda: True) == 1
    status = json.loads((status_dir / f"{op_id}.json").read_text(encoding="utf-8"))
    assert status["status"] == "failed"
    assert status["error_id"]
    assert status["error"] == "icecast_restart_failed"


def test_provision_worker_platform_restart_allowlist_and_runner_validation(tmp_path):
    module = _load_deploy_module("provision_worker_u14", "provision_worker.py")
    secret = bytes(range(32))
    secret_path = tmp_path / "platform.secret"
    secret_path.write_bytes(secret)
    log = tmp_path / "systemctl.log"
    fake = tmp_path / "fake-systemctl"
    fake.write_text(
        "#!/usr/bin/env bash\n"
        f"printf '%s\\n' \"$*\" >> {str(log)!r}\n"
        "exit 0\n",
        encoding="utf-8",
    )
    os.chmod(fake, 0o755)
    cfg = module.WorkerConfig(
        socket_path=tmp_path / "provision.sock",
        secret_path=secret_path,
        prefix=None,
        release_dir=tmp_path,
        stationctl=tmp_path / "stationctl",
        systemctl=fake,
        python=Path(sys.executable),
        timeout=5.0,
    )
    token = module.provision_worker_token(secret)
    op_id = "op_0123456789abcdef"

    def request(payload: dict) -> dict:
        raw = json.dumps({"token": token, **payload}).encode("utf-8")
        req, _ = module.validate_request(raw, cfg)
        return module.execute_request(cfg, req)

    response = request(
        {"action": "platform_restart", "operation_id": op_id, "correlation_id": "c1"}
    )
    assert response["ok"] is True
    assert response["code"] == "queued"
    assert response["correlation_id"] == "c1"
    assert log.read_text(encoding="utf-8").strip() == (
        f"start --no-block vanilla-dream-radio-platform-recovery@{op_id}.service"
    )

    bad_payloads = [
        {"action": "platform_restart", "operation_id": "op_bad", "correlation_id": "c"},
        {"action": "platform_restart", "operation_id": op_id, "station_id": "st_abcdef123456"},
        {"action": "platform_restart", "operation_id": op_id, "path": "/etc/passwd"},
        {"action": "platform_restart"},
        {"action": "start", "station_id": "st_abcdef123456", "operation_id": op_id},
    ]
    for payload in bad_payloads:
        raw = json.dumps({"token": token, **payload}).encode("utf-8")
        with pytest.raises(module.RequestError):
            module.validate_request(raw, cfg)

    # RuntimeRunner validates operation ids and exposes the fixed action.
    runner = RuntimeRunner(
        str(fake), platform_secret=secret, socket_path=""
    )
    # Without a worker socket it falls back to the fixed CLI verb; the stub
    # fake-systemctl is not stationctl, so validate the id before any spawn.
    from app.platform.runtime import RuntimeCommandError

    with pytest.raises(RuntimeCommandError):
        runner.request_platform_restart("bad")


def test_stationctl_platform_recovery_verb_is_fixed_and_validated(tmp_path):
    import shutil

    bash = shutil.which("bash")
    if bash is None:
        pytest.skip("bash is not available")
    stationctl = Path(__file__).resolve().parents[2] / "deploy" / "stationctl.sh"
    log = tmp_path / "systemctl.log"
    fake = tmp_path / "fake-systemctl"
    fake.write_text(
        "#!/usr/bin/env bash\n"
        f"printf '%s\\n' \"$*\" >> {str(log)!r}\n"
        "exit 0\n",
        encoding="utf-8",
    )
    os.chmod(fake, 0o755)
    env = {
        **os.environ,
        "VDR_PREFIX": str(tmp_path),
        "VDR_SYSTEMCTL": str(fake),
    }
    op_id = "op_0123456789abcdef"
    result = subprocess.run(
        [bash, str(stationctl), "platform-recovery", op_id],
        env=env, capture_output=True, text=True, check=False,
    )
    assert result.returncode == 0, result.stderr
    assert log.read_text(encoding="utf-8").strip() == (
        f"start --no-block vanilla-dream-radio-platform-recovery@{op_id}.service"
    )
    for bad in ("op_bad", "op_0123456789abcde", "../op_0123456789abcdef", ""):
        before = log.read_text(encoding="utf-8") if log.exists() else ""
        failed = subprocess.run(
            [bash, str(stationctl), "platform-recovery", bad],
            env=env, capture_output=True, text=True, check=False,
        )
        assert failed.returncode != 0, bad
        assert (log.read_text(encoding="utf-8") if log.exists() else "") == before


def test_platform_db_migration_adds_maintenance_and_operations_without_touching_data(tmp_path):
    settings = make_settings(tmp_path)
    conn = sqlite3.connect(str(settings.db_path))
    try:
        conn.executescript(
            """
            CREATE TABLE stations (
                id TEXT PRIMARY KEY, slug TEXT NOT NULL UNIQUE, name TEXT NOT NULL,
                description TEXT NOT NULL DEFAULT '', genre TEXT NOT NULL DEFAULT '',
                stream_name TEXT, icon TEXT NOT NULL, color TEXT NOT NULL,
                visible INTEGER NOT NULL DEFAULT 1, order_index INTEGER NOT NULL,
                port INTEGER NOT NULL UNIQUE, data_dir TEXT NOT NULL,
                created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
                revision INTEGER NOT NULL DEFAULT 1, deleting INTEGER NOT NULL DEFAULT 0,
                provision_state TEXT NOT NULL DEFAULT 'ready', desired_state TEXT NOT NULL DEFAULT 'stopped',
                observed_state TEXT NOT NULL DEFAULT 'stopped', last_lifecycle_error TEXT
            );
            CREATE TABLE slug_history (
                slug TEXT PRIMARY KEY, station_id TEXT NOT NULL,
                first_used_at TEXT NOT NULL, last_used_at TEXT NOT NULL
            );
            CREATE TABLE platform_settings (key TEXT PRIMARY KEY, value TEXT NOT NULL, updated_at TEXT NOT NULL);
            INSERT INTO stations(id, slug, name, icon, color, order_index, port, data_dir,
                created_at, updated_at, desired_state, observed_state)
            VALUES('st_abcdef123456','legacy-radio','Legacy','Orbit','#B9A5E8',0,8201,
                '/tmp/legacy','2026-01-01T00:00:00Z','2026-01-01T00:00:00Z','playing','running');
            INSERT INTO platform_settings(key, value, updated_at)
            VALUES('disk_reserve_bytes','3221225472','2026-01-01T00:00:00Z');
            """
        )
        conn.commit()
    finally:
        conn.close()
    platform_db.init_db(settings)
    platform_db.init_db(settings)
    conn = sqlite3.connect(str(settings.db_path))
    conn.row_factory = sqlite3.Row
    try:
        columns = {r["name"] for r in conn.execute("PRAGMA table_info(stations)")}
        assert {"maintenance", "maintenance_since", "maintenance_reason"} <= columns
        tables = {
            r["name"]
            for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
        }
        assert "platform_operations" in tables
        row = conn.execute("SELECT * FROM stations WHERE id='st_abcdef123456'").fetchone()
        assert row["desired_state"] == "playing"
        assert row["maintenance"] == 0
        reserve = conn.execute(
            "SELECT value FROM platform_settings WHERE key='disk_reserve_bytes'"
        ).fetchone()["value"]
        assert reserve == "3221225472"
    finally:
        conn.close()


def test_pending_switch_cancel_contract_and_gateway_proxy(tmp_path, env, admin):
    """Cancel removes only the prepared switch; stream/current/queue stay."""
    a = upload_and_get(
        env.client, write_mp3(env.settings.music_dir.parent / "cancel-a.mp3", title="Cancel A")
    )
    b = upload_and_get(
        env.client, write_mp3(env.settings.music_dir.parent / "cancel-b.mp3", title="Cancel B")
    )
    playlist_a = make_playlist(env.client, "Cancel A", [a["id"]], repeat_mode="all")
    playlist_b = make_playlist(env.client, "Cancel B", [b["id"]], repeat_mode="all")
    played = env.client.post(
        f"/api/admin/playlists/{playlist_a['id']}/play", json={"mode": "now", "state_revision": live_revision(env.client)}
    )
    assert played.status_code == 200, played.text
    current_position = play_next(env)
    assert current_position is not None
    playing = env.client.get("/api/admin/station/status").json()
    assert playing["desired"] == "playing"
    assert playing["state"] in ("on_air", "starting", "no_music", "reconnecting", "error")

    switched = env.client.post(
        f"/api/admin/playlists/{playlist_b['id']}/play", json={"mode": "next", "state_revision": live_revision(env.client)}
    )
    assert switched.status_code == 200, switched.text
    state_before = env.client.get("/api/admin/station/state").json()
    assert state_before["pending_source"]["playlist_id"] == playlist_b["id"]
    revision = state_before["state_revision"]

    # Stale revision is rejected with the current application state and does
    # not cancel the pending switch.
    stale = env.client.post(
        "/api/admin/station/pending-source/cancel",
        json={"expected_revision": revision - 1},
    )
    assert stale.status_code == 409, stale.text
    detail = stale.json()["detail"]
    assert detail["code"] == "stale_state"
    assert detail["state"]["pending_source"]["playlist_id"] == playlist_b["id"]
    assert env.client.get("/api/admin/station/state").json()["pending_source"] is not None

    # Mismatched target playlist is also a stale state.
    mismatch = env.client.post(
        "/api/admin/station/pending-source/cancel",
        json={"expected_revision": revision, "playlist_id": playlist_a["id"]},
    )
    assert mismatch.status_code == 409
    assert mismatch.json()["detail"]["code"] == "stale_state"

    # Invalid revision is a schema error; missing CSRF is rejected.
    invalid = env.client.post(
        "/api/admin/station/pending-source/cancel",
        json={"expected_revision": "not-a-number"},
    )
    assert invalid.status_code == 422
    env.client.headers.pop("X-CSRF-Token", None)
    no_csrf = env.client.post(
        "/api/admin/station/pending-source/cancel",
        json={"expected_revision": str(revision), "playlist_id": playlist_b["id"]},
    )
    assert no_csrf.status_code == 403
    # Restore CSRF via a fresh token from /me.
    me = env.client.get("/api/auth/me").json()
    env.client.headers.update({"X-CSRF-Token": me["csrf_token"]})

    cancelled = env.client.post(
        "/api/admin/station/pending-source/cancel",
        json={"expected_revision": str(revision), "playlist_id": playlist_b["id"]},
    )
    assert cancelled.status_code == 200, cancelled.text
    body = cancelled.json()
    assert body["cancelled"] is True
    assert body["engine_synced"] is True
    assert body["application"] == "applied"
    assert body["state"]["pending_source"] is None
    assert body["state"]["program_playlist_id"] == playlist_a["id"]
    assert body["station"]["desired"] == "playing"
    # Current stream/playback stays untouched; queue restores source A.
    playback = env.client.get("/api/admin/queue").json()
    assert playback["current"]["id"] == current_position["id"]
    assert all(item["track"]["id"] == a["id"] for item in playback["items"])
    assert env.client.get("/api/admin/station/state").json()["pending_source"] is None

    # Idempotent no-pending answer.
    none = env.client.post(
        "/api/admin/station/pending-source/cancel",
        json={"expected_revision": body["state"]["state_revision"]},
    )
    assert none.status_code == 200, none.text
    assert none.json()["cancelled"] is False
    assert none.json()["state"]["pending_source"] is None

    # Gateway proxy path + ACL/revocation/foreign station.
    with platform_env(tmp_path / "platform") as penv:
        station = create_station(
            penv, name="Cancel Proxy", slug="cancel-proxy",
            icon="Orbit", color="#B9A5E8"
        )["station"]
        other = create_station(
            penv, name="Other Radio", slug="other-radio",
            icon="Star", color="#93D18D"
        )["station"]
        admin_id = create_admin(
            penv, "cancel-admin", "cancel-pass-1", station_ids=[station["id"]]
        )
        headers = as_user(penv, "cancel-admin", "cancel-pass-1")
        proxied = penv.client.post(
            f"/api/admin/stations/{station['slug']}/station/pending-source/cancel",
            headers=headers,
            json={"expected_revision": 1, "playlist_id": "pl"},
        )
        assert proxied.status_code == 200, proxied.text
        last = penv.station.calls[-1]
        assert last["path"] == "/api/admin/station/pending-source/cancel"
        assert last["headers"].get("x-vd-account-id") == admin_id
        foreign = penv.client.post(
            f"/api/admin/stations/{other['slug']}/station/pending-source/cancel",
            headers=headers,
            json={},
        )
        assert foreign.status_code == 403
        assert penv.client.post(
            f"/api/admin/stations/{station['slug']}/station/pending-source/cancel",
            json={},
        ).status_code in (401, 403)
        missing_csrf = penv.client.post(
            f"/api/admin/stations/{station['slug']}/station/pending-source/cancel",
            json={},
        )
        assert missing_csrf.status_code in (401, 403)


def test_station_platform_stop_finalizes_desired_queue_and_pending_purge(tmp_path, env, admin):
    """The platform-stop local finalizer persists stopped state and purges."""

    track = upload_and_get(
        env.client,
        write_mp3(env.settings.music_dir.parent / "purge-me.mp3", title="Purge Me"),
    )
    playlist = make_playlist(env.client, "Purge List", [track["id"]], repeat_mode="one")
    assert env.client.post(
        f"/api/admin/playlists/{playlist['id']}/play", json={"mode": "now", "state_revision": live_revision(env.client)}
    ).status_code == 200
    position = play_next(env)
    assert position is not None
    # Mark as pending delete while it is current: it must survive until stop.
    deleted = env.client.post(
        "/api/admin/tracks/bulk-delete",
        json={"ids": [track["id"]], "mode": "after"},
    )
    assert deleted.status_code == 200, deleted.text
    assert track["id"] in deleted.json()["pending"]
    path = Path(env.settings.music_dir) / track["path"]
    assert path.exists()

    # Authenticate the platform -> station finalize endpoint.
    token = "platform-stop-token-for-test"
    updated = dataclasses.replace(
        env.app.state.settings,
        platform_mode=True,
        platform_internal_token=token,
        station_id="st_abcdef123456",
    )
    env.app.state.settings = updated
    env.app.state.station.settings = updated
    env.app.state.scheduler.settings = updated
    finalize = env.client.post(
        "/api/internal/platform/station-stop",
        headers={
            "X-VD-Platform-Token": token,
            "X-VD-Station-Id": "st_abcdef123456",
        },
        json={},
    )
    assert finalize.status_code == 200, finalize.text
    assert finalize.json()["status"]["desired"] == "stopped"

    conn = station_db.open_db(updated)
    try:
        assert station_db.get_setting(conn, "desired_state") == "stopped"
        assert station_db.get_setting(conn, "_stopping") == "1"
        assert not station_db.get_setting(conn, "_engine_sync_error")
        assert conn.execute("SELECT COUNT(*) FROM playback_state").fetchone()[0] == 0
        assert conn.execute(
            "SELECT COUNT(*) FROM queue_positions WHERE state = 'current'"
        ).fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM tracks WHERE id = ?", (track["id"],)).fetchone()[0] == 0
    finally:
        conn.close()
    assert not path.exists()
