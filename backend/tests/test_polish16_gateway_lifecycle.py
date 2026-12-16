"""VD-RADIO-POLISH-16 gateway product-lifecycle operation contract.

The frontend's product start/stop path is the legacy station alias
``/api/admin/stations/{slug}/station/start|stop`` with ``operation_id`` and
``Idempotency-Key``. These tests verify the gateway proxies it to the station
backend playback-operation endpoint (without running the worker itself),
keeps session/CSRF/ACL/maintenance/effective-settings guarantees, preserves
operation fields on state/status/health responses, and keeps the honest stop
fallback plus the non-operation primary worker contract.
"""

from __future__ import annotations

import json

import httpx

from app.platform import db as platform_db
from tests.test_platform_support import (
    OWNER_PASSWORD,
    OWNER_USERNAME,
    create_admin,
    create_station,
    login,
    platform_env,
)


def as_user(env, username: str, password: str) -> dict:
    csrf = login(env, username, password)
    return {"X-CSRF-Token": csrf}


def _station_row(env, sid: str) -> dict:
    conn = platform_db.open_db(env.settings)
    try:
        return dict(
            conn.execute("SELECT * FROM stations WHERE id = ?", (sid,)).fetchone()
        )
    finally:
        conn.close()


def _set_station_row(env, sid: str, **fields) -> None:
    conn = platform_db.open_db(env.settings)
    try:
        assignments = ", ".join(f"{key} = ?" for key in fields)
        with platform_db.transaction(conn):
            conn.execute(
                f"UPDATE stations SET {assignments} WHERE id = ?",
                (*fields.values(), sid),
            )
    finally:
        conn.close()


def test_legacy_station_start_stop_proxy_operation_contract_and_preapply(tmp_path):
    with platform_env(tmp_path) as env:
        station = create_station(
            env,
            name="Legacy Operation",
            slug="legacy-operation",
            icon="Orbit",
            color="#B9A5E8",
        )["station"]
        sid, slug = station["id"], station["slug"]
        admin_id = create_admin(
            env, "legacy-admin", "legacy-pass-1", station_ids=[sid]
        )
        admin_headers = as_user(env, "legacy-admin", "legacy-pass-1")
        env.runner.calls.clear()
        env.station.lifecycle_calls.clear()
        env.station.effective_calls.clear()
        env.station.events.clear()

        headers = {
            **admin_headers,
            "Idempotency-Key": "legacy-start-key",
            "X-Operation-Id": "op_legacy_header",
        }
        started = env.client.post(
            f"/api/admin/stations/{slug}/station/start",
            headers=headers,
            json={"operation_id": "op_legacy_1"},
        )
        assert started.status_code == 200, started.text
        body = started.json()
        assert body["ok"] is True
        assert body["operation_id"] == "op_legacy_1"
        assert body["phase"] == "confirmed"
        assert body["state"] == "on_air"
        assert body["desired"] == "playing"
        assert body["application"] == "applied"
        assert body["engine_synced"] is True
        assert body["active_operation"] is None
        assert body["last_operation"]["operation_id"] == "op_legacy_1"
        assert body["last_operation"]["phase"] == "confirmed"
        assert isinstance(body["state_revision"], int)
        assert body["server_time"]

        # Gateway proxies to the station backend and never runs the worker
        # directly for the product operation path.
        assert env.runner.calls == []
        assert len(env.station.lifecycle_calls) == 1
        call = env.station.lifecycle_calls[0]
        assert call["path"] == "/api/admin/station/start"
        assert call["method"] == "POST"
        assert json.loads(call["body"]) == {"operation_id": "op_legacy_1"}
        assert call["headers"]["idempotency-key"] == "legacy-start-key"
        assert call["headers"]["x-operation-id"] == "op_legacy_header"
        assert call["headers"]["x-vd-station-id"] == sid
        assert call["headers"]["x-vd-account-id"] == admin_id

        # Effective settings are pushed before the proxied start.
        assert len(env.station.effective_calls) >= 1
        pushed = env.station.effective_calls[-1]
        assert pushed["station_id"] == sid
        assert pushed["slug"] == slug
        assert env.station.events[0][0] == "effective"
        assert env.station.events[0][1] in (
            "/api/internal/station/effective-settings",
            "/api/internal/platform/effective-settings",
        )
        assert env.station.events[-1] == ("lifecycle", "start")

        # Product stop uses the same operational proxy; the gateway never
        # substitutes its worker path while the station backend is reachable.
        stopped = env.client.post(
            f"/api/admin/stations/{slug}/station/stop",
            headers={**admin_headers, "Idempotency-Key": "legacy-stop-key"},
            json={"operation_id": "op_legacy_stop"},
        )
        assert stopped.status_code == 200, stopped.text
        stop_body = stopped.json()
        assert stop_body["operation_id"] == "op_legacy_stop"
        assert stop_body["phase"] == "confirmed"
        assert stop_body["state"] == "off"
        assert stop_body["desired"] == "stopped"
        assert stop_body["last_operation"]["operation_id"] == "op_legacy_stop"
        assert env.runner.calls == []
        stop_call = env.station.lifecycle_calls[-1]
        assert stop_call["path"] == "/api/admin/station/stop"
        assert json.loads(stop_call["body"]) == {"operation_id": "op_legacy_stop"}
        assert stop_call["headers"]["idempotency-key"] == "legacy-stop-key"


def test_legacy_and_operation_aware_start_guards_before_proxy(tmp_path):
    with platform_env(tmp_path) as env:
        station = create_station(
            env,
            name="Guard Operation",
            slug="guard-operation",
            icon="Orbit",
            color="#B9A5E8",
        )["station"]
        sid, slug = station["id"], station["slug"]
        create_admin(env, "guard-admin", "guard-pass-1", station_ids=[sid])
        create_admin(env, "outsider-admin", "outsider-pass-1")
        admin_headers = as_user(env, "guard-admin", "guard-pass-1")

        # CSRF is still required on the legacy operational endpoint.
        env.station.lifecycle_calls.clear()
        env.station.effective_calls.clear()
        env.runner.calls.clear()
        no_csrf = env.client.post(
            f"/api/admin/stations/{slug}/station/start",
            headers={"X-CSRF-Token": "wrong"},
            json={"operation_id": "op_bad_csrf"},
        )
        assert no_csrf.status_code == 403
        assert no_csrf.json()["detail"]["code"] == "csrf_failed"

        # An admin without station ACL is rejected before any proxy/push.
        outsider_headers = as_user(env, "outsider-admin", "outsider-pass-1")
        denied = env.client.post(
            f"/api/admin/stations/{slug}/station/start",
            headers=outsider_headers,
            json={"operation_id": "op_forbidden"},
        )
        assert denied.status_code == 403
        assert env.station.lifecycle_calls == []
        assert env.station.effective_calls == []
        assert env.runner.calls == []

        # Durable maintenance blocks both the legacy product path and the
        # operation-aware primary alias before effective push or proxy.
        _set_station_row(
            env,
            sid,
            maintenance=1,
            maintenance_since="2026-12-14T10:00:00.000Z",
            maintenance_reason="test",
            desired_state="stopped",
        )
        admin_headers = as_user(env, "guard-admin", "guard-pass-1")
        for path, payload, extra_headers in (
            (
                f"/api/admin/stations/{slug}/station/start",
                {"operation_id": "op_maint_legacy"},
                {"Idempotency-Key": "maint-key"},
            ),
            (
                f"/api/admin/stations/{slug}/start",
                {"operation_id": "op_maint_primary"},
                {},
            ),
            (
                f"/api/admin/stations/{slug}/start",
                None,
                {"Idempotency-Key": "maint-primary-key"},
            ),
        ):
            headers = {**admin_headers, **extra_headers}
            if payload is None:
                response = env.client.post(path, headers=headers)
            else:
                response = env.client.post(path, headers=headers, json=payload)
            assert response.status_code == 409, (path, response.text)
            detail = response.json()["detail"]
            assert detail["code"] == "maintenance_active"
            assert detail["maintenance_state"] == "maintenance"
        assert env.station.lifecycle_calls == []
        assert env.station.effective_calls == []
        assert env.runner.calls == []

        owner_headers = as_user(env, OWNER_USERNAME, OWNER_PASSWORD)
        owner_blocked = env.client.post(
            f"/api/admin/stations/{slug}/station/start",
            headers=owner_headers,
            json={"operation_id": "op_maint_owner"},
        )
        assert owner_blocked.status_code == 409
        assert owner_blocked.json()["detail"]["code"] == "maintenance_active"

        # Product stop stays allowed during maintenance and proxies the
        # station backend operation unchanged.
        admin_headers = as_user(env, "guard-admin", "guard-pass-1")
        stopped = env.client.post(
            f"/api/admin/stations/{slug}/station/stop",
            headers=admin_headers,
            json={"operation_id": "op_maint_stop"},
        )
        assert stopped.status_code == 200, stopped.text
        assert stopped.json()["operation_id"] == "op_maint_stop"
        assert stopped.json()["state"] == "off"
        assert env.runner.calls == []
        assert env.station.lifecycle_calls[-1]["path"] == "/api/admin/station/stop"

        # State proxy keeps operation fields and applies the maintenance
        # status rewrite (off/maintenance) without dropping correlation.
        state = env.client.get(
            f"/api/admin/stations/{slug}/station/state", headers=admin_headers
        )
        assert state.status_code == 200, state.text
        state_body = state.json()
        assert state_body["maintenance"] is True
        assert state_body["maintenance_state"] == "maintenance"
        assert state_body["status"] == "off"
        assert state_body["state"] == "off"
        assert state_body["reason"] == "maintenance"
        assert state_body["operation_id"]
        assert state_body["phase"] == "confirmed"
        assert state_body["last_operation"]["operation_id"] == state_body["operation_id"]


def test_operation_aware_primary_aliases_proxy_while_plain_calls_keep_worker(tmp_path):
    with platform_env(tmp_path) as env:
        station = create_station(
            env,
            name="Primary Operation",
            slug="primary-operation",
            icon="Orbit",
            color="#B9A5E8",
        )["station"]
        sid, slug = station["id"], station["slug"]
        create_admin(env, "primary-admin", "primary-pass-1", station_ids=[sid])
        admin_headers = as_user(env, "primary-admin", "primary-pass-1")
        env.runner.calls.clear()
        env.station.lifecycle_calls.clear()
        env.station.effective_calls.clear()

        # Operation-aware detection accepts Idempotency-Key, X-Operation-Id or
        # body operation_id and proxies via the station playback operation.
        cases = [
            (
                "/start",
                {},
                {"Idempotency-Key": "primary-idem-key"},
                None,
                "start",
            ),
            (
                "/start",
                {},
                {},
                {"operation_id": "op_primary_body"},
                "start",
            ),
            (
                "/start",
                {},
                {"X-Operation-Id": "op_primary_header"},
                None,
                "start",
            ),
            (
                "/stop",
                {},
                {"Idempotency-Key": "primary-stop-key"},
                {"operation_id": "op_primary_stop"},
                "stop",
            ),
        ]
        for suffix, _unused, headers, body, action in cases:
            request_headers = {**admin_headers, **headers}
            if body is None:
                response = env.client.post(
                    f"/api/admin/stations/{slug}{suffix}", headers=request_headers
                )
            else:
                response = env.client.post(
                    f"/api/admin/stations/{slug}{suffix}",
                    headers=request_headers,
                    json=body,
                )
            assert response.status_code == 200, (suffix, response.text)
            payload = response.json()
            assert payload["phase"] == "confirmed"
            assert payload["operation_id"]
            if body and "operation_id" in body:
                assert payload["operation_id"] == body["operation_id"]
            if headers.get("X-Operation-Id"):
                assert payload["operation_id"] == headers["X-Operation-Id"]
            assert payload["last_operation"]["operation_id"] == payload["operation_id"]
            last_call = env.station.lifecycle_calls[-1]
            assert last_call["path"] == f"/api/admin/station/{action}"
            if headers.get("Idempotency-Key"):
                assert (
                    last_call["headers"]["idempotency-key"]
                    == headers["Idempotency-Key"]
                )
        assert env.runner.calls == []
        assert len(env.station.lifecycle_calls) == len(cases)
        assert len(env.station.effective_calls) == 3  # starts pre-apply; stop does not

        # Older calls without any operation correlation preserve the direct
        # gateway worker lifecycle and do not invoke the station backend.
        calls_before = len(env.station.lifecycle_calls)
        plain_start = env.client.post(
            f"/api/admin/stations/{slug}/start", headers=admin_headers
        )
        assert plain_start.status_code == 200, plain_start.text
        assert ("start", sid) in env.runner.calls
        assert _station_row(env, sid)["desired_state"] == "playing"
        plain_stop = env.client.post(
            f"/api/admin/stations/{slug}/stop", headers=admin_headers
        )
        assert plain_stop.status_code == 200, plain_stop.text
        assert ("stop", sid) in env.runner.calls
        assert _station_row(env, sid)["desired_state"] == "stopped"
        assert len(env.station.lifecycle_calls) == calls_before


def test_operation_aware_start_retries_failed_preapply_after_success(tmp_path):
    with platform_env(tmp_path) as env:
        station = create_station(
            env,
            name="Retry Preapply",
            slug="retry-preapply",
            icon="Orbit",
            color="#B9A5E8",
        )["station"]
        sid, slug = station["id"], station["slug"]
        create_admin(
            env, "retry-preapply-admin", "retry-preapply-pass-1", station_ids=[sid]
        )
        admin_headers = as_user(env, "retry-preapply-admin", "retry-preapply-pass-1")
        env.runner.calls.clear()
        env.station.lifecycle_calls.clear()
        env.station.effective_calls.clear()
        env.station.events.clear()

        # The pre-apply push fails and the first post-start retry fails too;
        # the bounded retry loop must recover after the station started.
        env.station.effective_transient_failures = 2
        started = env.client.post(
            f"/api/admin/stations/{slug}/start",
            headers={**admin_headers, "Idempotency-Key": "retry-preapply-key"},
            json={"operation_id": "op_retry_preapply"},
        )
        assert started.status_code == 200, started.text
        body = started.json()
        assert body["operation_id"] == "op_retry_preapply"
        assert body["phase"] == "confirmed"
        assert body["state"] == "on_air"
        assert body["desired"] == "playing"
        assert body["active_operation"] is None
        assert body["last_operation"]["operation_id"] == "op_retry_preapply"
        assert body["last_operation"]["phase"] == "confirmed"
        assert body["application"] == "applied"
        assert body["engine_synced"] is True
        assert isinstance(body["state_revision"], int)
        assert body["server_time"]
        assert env.runner.calls == []
        assert [call["path"] for call in env.station.lifecycle_calls] == [
            "/api/admin/station/start"
        ]
        # Three pushes total: failed pre-apply, one failed retry, one success.
        assert len(env.station.effective_calls) == 3
        assert env.station.effective_calls[-1]["station_id"] == sid
        assert [event[0] for event in env.station.events] == [
            "effective",
            "lifecycle",
            "effective",
            "effective",
        ]


def test_operation_aware_failed_start_does_not_retry_effective_settings(tmp_path):
    with platform_env(tmp_path) as env:
        station = create_station(
            env,
            name="Failed Preapply",
            slug="failed-preapply",
            icon="Orbit",
            color="#B9A5E8",
        )["station"]
        sid, slug = station["id"], station["slug"]
        create_admin(
            env, "failed-preapply-admin", "failed-preapply-pass-1", station_ids=[sid]
        )
        admin_headers = as_user(
            env, "failed-preapply-admin", "failed-preapply-pass-1"
        )
        env.runner.calls.clear()
        env.station.lifecycle_calls.clear()
        env.station.effective_calls.clear()
        env.station.events.clear()
        env.station.effective_transient_failures = 3
        env.station.lifecycle_errors = {"start": (502, "engine_start_failed")}
        try:
            failed = env.client.post(
                f"/api/admin/stations/{slug}/station/start",
                headers={**admin_headers, "Idempotency-Key": "failed-preapply-key"},
                json={"operation_id": "op_failed_preapply"},
            )
        finally:
            env.station.lifecycle_errors = {}
        assert failed.status_code == 502, failed.text
        assert failed.json()["detail"]["code"] == "engine_start_failed"
        assert [call["path"] for call in env.station.lifecycle_calls] == [
            "/api/admin/station/start"
        ]
        # Only the pre-apply was attempted; a failed start is not followed by
        # a post-start settings retry and never turns into a false success.
        assert len(env.station.effective_calls) == 1
        assert [event[0] for event in env.station.events] == [
            "effective",
            "lifecycle",
        ]
        assert env.runner.calls == []


class _RaisingTransport(httpx.AsyncBaseTransport):
    def __init__(self) -> None:
        self.requests: list[str] = []

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request.url.path)
        raise httpx.ConnectError("station backend down", request=request)


def test_unavailable_backend_start_is_honest_and_stop_falls_back(tmp_path):
    with platform_env(tmp_path) as env:
        station = create_station(
            env,
            name="Offline Backend",
            slug="offline-backend",
            icon="Orbit",
            color="#B9A5E8",
        )["station"]
        sid, slug = station["id"], station["slug"]
        create_admin(env, "offline-admin", "offline-pass-1", station_ids=[sid])
        admin_headers = as_user(env, "offline-admin", "offline-pass-1")
        env.runner.calls.clear()
        env.station.lifecycle_calls.clear()

        original_transport = env.app.state.station_transport
        failing = _RaisingTransport()
        env.app.state.station_transport = failing
        try:
            started = env.client.post(
                f"/api/admin/stations/{slug}/station/start",
                headers=admin_headers,
                json={"operation_id": "op_start_down"},
            )
            assert started.status_code == 502, started.text
            detail = started.json()["detail"]
            assert detail["code"] == "station_unavailable"
            # No false success and no worker fallback for a start.
            assert env.runner.calls == []
            assert _station_row(env, sid)["desired_state"] == "stopped"
            assert env.station.lifecycle_calls == []

            # Product stop must still stop the engine/worker when the station
            # backend is unreachable and converge platform intent.
            stopped = env.client.post(
                f"/api/admin/stations/{slug}/station/stop",
                headers=admin_headers,
                json={"operation_id": "op_stop_down"},
            )
            assert stopped.status_code == 200, stopped.text
            body = stopped.json()
            assert body["ok"] is True
            assert body["action"] == "stop"
            assert ("stop", sid) in env.runner.calls
            assert _station_row(env, sid)["desired_state"] == "stopped"
            assert _station_row(env, sid)["observed_state"] == "stopped"
            assert body["station_state_synced"] is False
            assert body["station_state_sync"]["applied"] is False
            # The station backend itself was unreachable, never called.
            assert env.station.lifecycle_calls == []
        finally:
            env.app.state.station_transport = original_transport


def test_reachable_station_error_response_is_not_replaced_by_fallback(tmp_path):
    with platform_env(tmp_path) as env:
        station = create_station(
            env,
            name="Error Backend",
            slug="error-backend",
            icon="Orbit",
            color="#B9A5E8",
        )["station"]
        sid, slug = station["id"], station["slug"]
        create_admin(env, "error-admin", "error-pass-1", station_ids=[sid])
        admin_headers = as_user(env, "error-admin", "error-pass-1")
        env.runner.calls.clear()
        env.station.lifecycle_calls.clear()

        env.station.lifecycle_errors = {
            "start": (502, "custom_station_start_reject"),
            "stop": (502, "custom_station_stop_reject"),
        }
        try:
            for suffix, operation_id, code in (
                ("/start", "op_err_start", "custom_station_start_reject"),
                ("/stop", "op_err_stop", "custom_station_stop_reject"),
            ):
                response = env.client.post(
                    f"/api/admin/stations/{slug}/station{suffix}",
                    headers=admin_headers,
                    json={"operation_id": operation_id},
                )
                assert response.status_code == 502, (suffix, response.text)
                # The station backend's answer is relayed unchanged; the
                # gateway must not substitute its own worker/fallback result.
                assert response.json()["detail"]["code"] == code
                assert env.runner.calls == []
        finally:
            env.station.lifecycle_errors = {}
        assert [c["path"] for c in env.station.lifecycle_calls] == [
            "/api/admin/station/start",
            "/api/admin/station/stop",
        ]


def test_station_state_status_and_health_preserve_operation_fields(tmp_path):
    with platform_env(tmp_path) as env:
        station = create_station(
            env,
            name="Observe Operation",
            slug="observe-operation",
            icon="Orbit",
            color="#B9A5E8",
        )["station"]
        sid, slug = station["id"], station["slug"]
        create_admin(env, "observe-admin", "observe-pass-1", station_ids=[sid])
        admin_headers = as_user(env, "observe-admin", "observe-pass-1")

        for suffix in ("state", "status"):
            response = env.client.get(
                f"/api/admin/stations/{slug}/station/{suffix}",
                headers=admin_headers,
            )
            assert response.status_code == 200, (suffix, response.text)
            payload = response.json()
            assert payload["operation_id"]
            assert payload["phase"] == "confirmed"
            assert payload["active_operation"] is None
            assert payload["last_operation"]["operation_id"] == payload["operation_id"]
            assert payload["last_operation"]["phase"] == "confirmed"
            assert payload["state_revision"] >= 1
            assert payload["maintenance"] is False
            assert payload["maintenance_state"] == "normal"

        # Health enrichment exposes non-final operation phases and preserves
        # the operation fields on the admin station list.
        active = {
            "operation_id": "op_health_active",
            "kind": "start",
            "phase": "preparing_queue",
            "desired": "playing",
        }
        env.station.health_state = "error"
        env.station.health_desired = "playing"
        env.station.health_extra = {
            "reason": "engine_sync_failed",
            "operation_id": "op_health_active",
            "phase": "preparing_queue",
            "active_operation": active,
            "last_operation": active,
            "state_revision": 11,
            "detail": {
                "operation_id": "op_health_active",
                "phase": "preparing_queue",
                "active_operation": active,
                "last_operation": active,
                "state_revision": 11,
                "applied_revision": 4,
            },
        }
        listing = env.client.get("/api/admin/stations", headers=admin_headers)
        assert listing.status_code == 200, listing.text
        item = next(
            entry for entry in listing.json()["stations"] if entry["id"] == sid
        )
        assert item["status"] == "starting"
        assert item["reason"] == "engine_starting"
        assert item["operation_id"] == "op_health_active"
        assert item["phase"] == "preparing_queue"
        assert item["active_operation"]["operation_id"] == "op_health_active"
        assert item["last_operation"]["operation_id"] == "op_health_active"
        assert item["state_revision"] == 11
        assert item["applied_revision"] == 4

        # Public payloads keep the non-final phase but never expose internal
        # operation identifiers.
        public = env.client.get(f"/api/public/stations/{slug}")
        assert public.status_code == 200, public.text
        public_body = public.json()
        assert public_body["status"] == "starting"
        assert public_body["reason"] == "engine_starting"
        assert "operation_id" not in public_body
        assert "active_operation" not in public_body

        # Maintenance rewrite still applies to proxied state while keeping
        # operation correlation fields from the station snapshot.
        _set_station_row(
            env,
            sid,
            maintenance=1,
            maintenance_since="2026-12-14T10:00:00.000Z",
            maintenance_reason="test",
            desired_state="playing",
        )
        state = env.client.get(
            f"/api/admin/stations/{slug}/station/state", headers=admin_headers
        )
        assert state.status_code == 200, state.text
        state_body = state.json()
        assert state_body["maintenance"] is True
        assert state_body["status"] == "off"
        assert state_body["reason"] == "maintenance"
        assert state_body["desired"] == "playing"
        assert state_body["operation_id"]
        assert state_body["last_operation"]["operation_id"] == state_body["operation_id"]
