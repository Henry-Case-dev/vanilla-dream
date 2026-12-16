"""Independent backend STATE probe for VD-RADIO-POLISH-16-RENDER-VERIFY (candidate dfa84e3).

Runs the real FastAPI station app + StationController + queue_engine +
playback_operations + scheduler with isolated temp SQLite and deterministic
fake engine/icecast/systemctl. Covers:
  1) already_active after failed B -> own confirmed no-op correlation, stable revision
  2) non-final preparing/recovering/unknown active operation after grace across
     /station/state, /station/status, internal platform health, proxy enrichment,
     public now-playing; then terminal failed with safe sanitized error
  3) phase changes increment state_revision, repeated reads do not, SSE revision
     signal/public snapshot converge.
"""

from __future__ import annotations

import json
import shutil
import sys
import tempfile
import traceback
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

BACKEND = Path("/scratch/vdr-p16-render/backend")
sys.path.insert(0, str(BACKEND))

from fastapi.testclient import TestClient  # noqa: E402

from app import api_public, auth, db, playback_operations, queue_engine  # noqa: E402
from app.config import Settings  # noqa: E402
from app.main import create_app  # noqa: E402
from app.platform import proxy  # noqa: E402
from app.station import StationController  # noqa: E402
from app.util import to_iso  # noqa: E402
from tests.conftest import (  # noqa: E402
    ADMIN_PASSWORD,
    INTERNAL_TOKEN,
    FakeClock,
    FakeEngine,
    FakeIcecast,
    FakeRunner,
)
from tests.helpers import (  # noqa: E402
    live_revision,
    make_playlist,
    play_next,
    upload_and_get,
    write_mp3,
)

EVIDENCE = Path("/scratch/vdr-p16-render/tests/evidence/polish-16/render-final-3")
TMP_ROOT = Path("/tmp/opencode/p16-render-3")
RESULTS = {
    "task": "VD-RADIO-POLISH-16-RENDER-VERIFY final independent state backend probe",
    "candidate": "e021b1532c1179862453929609ddd619efdf42c9",
    "version": "2.1.4",
    "environment": "Real FastAPI station app, StationController, queue_engine, playback_operations, scheduler, api_public/api_internal; isolated temp SQLite and deterministic fake engine/icecast/runner (no production/VPS)",
    "scenarios": [],
}


def check(cond, msg):
    if not cond:
        raise AssertionError(msg)


def make_settings(root: Path) -> Settings:
    music = root / "music"
    covers = root / "covers"
    engine_dir = root / "run"
    values = Settings(
        db_path=root / "app.db",
        music_dir=music,
        cover_dir=covers,
        playlist_cover_dir=root / "covers" / "playlists",
        engine_dir=engine_dir,
        engine_queue_file=engine_dir / "engine-queue.txt",
        engine_socket=engine_dir / "liquidsoap.sock",
        queue_link_dir=engine_dir / "queue",
        encoder_file=root / "etc" / "encoder.liq",
        station_file=root / "etc" / "station.liq",
        internal_token=INTERNAL_TOKEN,
        public_base_url="https://vanilladream.duckdns.org",
        public_origins=(
            "https://radio.example.test",
            "https://reserve.example.test",
            "https://vanilladream.duckdns.org",
        ),
        backend_url="http://127.0.0.1:8100",
        icecast_stats_url="http://127.0.0.1:8101/status-json.xsl",
        icecast_admin_user="admin",
        icecast_admin_password="icecast-secret",
        secure_cookies=False,
        scheduler_tick=3600.0,
        frontend_dist=root / "frontend",
        log_dir=root / "logs",
        min_free_bytes=0,
        scheduler_enabled=False,
        lfdr_api_url="",
    )
    values.encoder_file.parent.mkdir(parents=True, exist_ok=True)
    values.encoder_file.write_text("encoder_bitrate = 128\n", encoding="utf-8")
    values.station_file.write_text(
        'station_name = "Probe Radio"\nstation_description = ""\nstation_genre = ""\n',
        encoding="utf-8",
    )
    return values


@contextmanager
def station_env(root: Path):
    root.mkdir(parents=True, exist_ok=True)
    settings = make_settings(root)
    clock = FakeClock()
    engine = FakeEngine()
    icecast = FakeIcecast()
    runner = FakeRunner()
    station = StationController(
        settings,
        clock,
        engine=engine,
        icecast=icecast,
        runner=runner,
        audio_probe=lambda *_: None,
    )
    app = create_app(settings=settings, clock=clock, station=station, engine=engine, icecast=icecast)
    app.state.icecast = icecast
    app.state.engine = engine
    with TestClient(app) as client:
        conn = db.open_db(settings)
        try:
            auth.set_admin_password(conn, ADMIN_PASSWORD, clock.now())
            conn.commit()
        finally:
            conn.close()
        login = client.post("/api/auth/login", json={"password": ADMIN_PASSWORD})
        check(login.status_code == 200, f"admin login failed: {login.status_code} {login.text}")
        csrf = login.json()["csrf_token"]
        client.headers.update({"X-CSRF-Token": csrf})
        yield SimpleNamespace(
            app=app,
            client=client,
            settings=settings,
            clock=clock,
            engine=engine,
            icecast=icecast,
            station=station,
            runner=runner,
            internal_token=INTERNAL_TOKEN,
        )


def upload(env, name):
    path = write_mp3(env.settings.music_dir.parent / f"{name}.mp3", title=name)
    return upload_and_get(env.client, path)


def playlist(env, name, track_ids, **kwargs):
    return make_playlist(env.client, name, track_ids, **kwargs)


def state(env):
    r = env.client.get("/api/admin/station/state")
    check(r.status_code == 200, f"state {r.status_code} {r.text}")
    return r.json()


def status(env):
    r = env.client.get("/api/admin/station/status")
    check(r.status_code == 200, f"status {r.status_code} {r.text}")
    return r.json()


def mount(env, present=True):
    env.icecast.payload = {
        "available": True,
        "mount_present": present,
        "listeners": 1 if present else 0,
        "bitrate": 128,
        "title": None,
        "error": None,
    }


def create_socket(env):
    env.settings.engine_socket.parent.mkdir(parents=True, exist_ok=True)
    env.settings.engine_socket.write_text("", encoding="utf-8")


def socket_engine(env, *, ok=True):
    attempts = []

    def sync_report(expected_ids=None):
        present = env.settings.engine_socket.exists()
        attempts.append(present)
        expected = [str(item) for item in (expected_ids or [])]
        if not present or not ok or not env.engine.sync_ok:
            return {"ok": False, "resolved": 0, "failed": 0, "reply": ""}
        return {
            "ok": True,
            "resolved": len(expected),
            "failed": 0,
            "reply": "\n".join(["OK", *(f"ok {item}" for item in expected), "END"]),
        }

    env.engine.sync_report = sync_report
    return attempts


def play(env, playlist_id, *, mode="now", operation_id=None):
    body = {"mode": mode, "state_revision": live_revision(env.client)}
    if operation_id:
        body["operation_id"] = operation_id
    return env.client.post(f"/api/admin/playlists/{playlist_id}/play", json=body)


def scenario_already_active(root: Path):
    name = "already-active-after-failed-b-real-backend"
    try:
        with station_env(root) as env:
            t1 = upload(env, "ind-a-track")
            t2 = upload(env, "ind-b-track")
            active = playlist(env, "Ind Active A", [t1["id"]], repeat_mode="all")
            failed_p = playlist(env, "Ind Failed B", [t2["id"]])
            create_socket(env)
            mount(env, True)
            first = play(env, active["id"], operation_id="op_ind_active_a")
            check(first.status_code == 200, f"first play {first.status_code} {first.text}")
            env.app.state.scheduler.tick()
            play_next(env)
            env.app.state.scheduler.tick()
            check(state(env)["status"] == "on_air", "A did not become on_air")

            env.engine.sync_ok = False
            failed = play(env, failed_p["id"], mode="next", operation_id="op_ind_failed_b")
            check(failed.status_code == 502, f"failed B status {failed.status_code} {failed.text}")
            env.engine.sync_ok = True
            env.app.state.scheduler.tick()
            before = state(env)
            check(before["status"] == "on_air", f"after failed B status {before['status']}")
            check(before["last_operation"]["operation_id"] == "op_ind_failed_b", "last op not failed B")
            check(before["last_operation"]["phase"] == "failed", f"B phase {before['last_operation']['phase']}")
            rev_before = before["state_revision"]

            req_op = "op_ind_already_prod"
            response = play(env, active["id"], operation_id=req_op)
            check(response.status_code == 200, f"already_active/{response.status_code} {response.text}")
            body = response.json()
            check(body["status"] == "already_active", f"status {body['status']}")
            check(body["started"] is False, "started not false")
            check(body["engine_synced"] is False, f"engine_synced {body['engine_synced']}")
            check(body["engine_application"] == "already_active", f"engine_application {body['engine_application']}")
            check(body["application"] == "already_active", f"application {body['application']}")
            check(body.get("error") is None and "error" not in body, f"error present {body.get('error')}")
            check(body["operation_id"] == req_op, f"operation_id {body['operation_id']}")
            check(body["phase"] == "confirmed", f"phase {body['phase']}")
            check(body["operation"]["operation_id"] == req_op and body["operation"]["phase"] == "confirmed", "operation payload")
            check(body["operation"]["outcome"] == "already_active" and body["operation"]["error"] is None, "operation outcome/error")
            check(body["last_operation"]["operation_id"] == req_op and body["last_operation"]["phase"] == "confirmed" and body["last_operation"]["error"] is None, "last_operation payload")
            check(body["state_revision"] == rev_before, f"revision changed {rev_before} -> {body['state_revision']}")
            after = state(env)
            check(after["state_revision"] == rev_before, "state revision changed after already_active")
            check(after["last_operation"]["operation_id"] == req_op and after["last_operation"]["phase"] == "confirmed" and after["last_operation"]["outcome"] == "already_active" and after["last_operation"]["error"] is None, "state last_operation mismatch")
            check(after["status"] == "on_air", f"state status {after['status']}")
            RESULTS["scenarios"].append({
                "name": name,
                "passed": True,
                "metrics": {"requestedOperationId": req_op, "status": body["status"], "phase": body["phase"], "outcome": body["operation"]["outcome"], "engineSynced": body["engine_synced"], "application": body["application"], "revisionBefore": rev_before, "revisionAfter": body["state_revision"]},
            })
            return []
    except Exception as exc:
        RESULTS["scenarios"].append({"name": name, "passed": False, "failure": str(exc), "trace": traceback.format_exc()[-2000:]})
        return [str(exc)]


def scenario_nonfinal_terminal(root: Path):
    name = "nonfinal-active-status-unknown-terminal-real-backend"
    try:
        with station_env(root) as env:
            track = upload(env, "ind-transient-track")
            pl = playlist(env, "Ind Transient", [track["id"]])
            env.settings.engine_socket.unlink(missing_ok=True)
            mount(env, True)
            socket_engine(env, ok=False)
            token = "ind-platform-state-token"
            env.settings = replace(env.settings, platform_internal_token=token)
            env.app.state.settings = env.settings
            started = env.client.post("/api/admin/station/start", json={"operation_id": "op_ind_transient_prod"})
            check(started.status_code == 200, f"start {started.status_code} {started.text}")
            check(started.json()["phase"] == "preparing_queue", f"start phase {started.json()['phase']}")
            env.clock.advance(11)
            env.app.state.scheduler.tick()
            snap = state(env)
            check(snap["active_operation"] is not None, "active operation missing after grace")
            check(snap["active_operation"]["phase"] in ("preparing_queue", "recovering"), f"active phase {snap['active_operation']['phase']}")
            check(snap["status"] == "starting", f"state status {snap['status']}")
            check(snap["reason"] in ("engine_starting", "recovering"), f"state reason {snap['reason']}")
            check(snap["sync"]["pending"] is True, "sync pending not true")
            st = status(env)
            check(st["state"] == snap["status"] and st["reason"] == snap["reason"], f"status mismatch {st['state']}/{st['reason']}")
            health = env.client.get("/api/internal/platform/health", headers={"X-VD-Platform-Token": token})
            check(health.status_code == 200, f"health {health.status_code} {health.text}")
            hb = health.json()
            check(hb["state"] == snap["status"] and hb["reason"] == snap["reason"], f"health mismatch {hb['state']}/{hb['reason']}")
            check(hb["station"]["state"] == snap["status"], "health station state mismatch")
            enriched = proxy.health_enrichment(
                {"desired_state": "playing", "maintenance": False},
                {"state": "error", "desired": "playing", "reason": "engine_sync_failed", "detail": st},
            )
            check(enriched["status"] == "starting", f"proxy enriched status {enriched['status']}")
            check(enriched["reason"] in ("engine_starting", "recovering"), f"proxy enriched reason {enriched['reason']}")
            public = env.client.get("/api/public/now-playing")
            check(public.status_code == 200, f"public {public.status_code}")
            pub_station = public.json()["station"]
            check(pub_station["status"] == snap["status"] and pub_station["reason"] == snap["reason"], f"public mismatch {pub_station['status']}/{pub_station['reason']}")
            check("operation_id" not in pub_station and "active_operation" not in pub_station, "public leaked operation")

            # Exhaust recovery budget -> proven terminal failed with safe error/message.
            conn = db.open_db(env.settings)
            try:
                db.set_setting(conn, "_engine_recovery_blocked", "1")
                db.set_setting(conn, "_engine_last_error_id", "err_ind_backend_term")
                db.set_setting(conn, "_engine_last_error_correlation_id", "req_ind_backend_term")
                conn.commit()
            finally:
                conn.close()
            terminal = state(env)
            check(terminal["status"] == "error", f"terminal status {terminal['status']}")
            check(terminal["reason"] == "engine_sync_failed", f"terminal reason {terminal['reason']}")
            check(terminal["active_operation"] is None, "terminal still active")
            op = terminal["last_operation"]
            check(op["operation_id"] == "op_ind_transient_prod" and op["phase"] == "failed", f"terminal op {op}")
            check(op["error"]["code"] == "engine_sync_failed", f"terminal code {op['error']}")
            check(bool(op["error"]["message"]) and "boom" not in op["error"]["message"], f"terminal message {op['error']['message']}")
            check(op["error"]["error_id"] == "err_ind_backend_term", f"terminal error_id {op['error'].get('error_id')}")
            check(status(env)["state"] == "error", "terminal status endpoint")
            term_health = env.client.get("/api/internal/platform/health", headers={"X-VD-Platform-Token": token}).json()
            check(term_health["state"] == "error" and term_health["reason"] == "engine_sync_failed", f"terminal health {term_health['state']}/{term_health['reason']}")
            term_pub = env.client.get("/api/public/now-playing").json()["station"]
            check(term_pub["status"] == "error" and term_pub["reason"] == "engine_sync_failed", f"terminal public {term_pub['status']}/{term_pub['reason']}")
            check("operation_id" not in term_pub and "error_id" not in term_pub, "terminal public leaked IDs")
            terminal_enriched = proxy.health_enrichment(
                {"desired_state": "playing", "maintenance": False},
                {"state": "error", "desired": "playing", "reason": "engine_sync_failed", "detail": status(env)},
            )
            check(terminal_enriched["status"] == "error" and terminal_enriched["reason"] == "engine_sync_failed", f"terminal proxy {terminal_enriched}")
            RESULTS["scenarios"].append({
                "name": name,
                "passed": True,
                "metrics": {
                    "afterGrace": {"activePhase": snap["active_operation"]["phase"], "status": snap["status"], "reason": snap["reason"], "healthState": hb["state"], "healthReason": hb["reason"], "proxyStatus": enriched["status"], "proxyReason": enriched["reason"], "publicStatus": pub_station["status"], "publicReason": pub_station["reason"]},
                    "terminal": {"status": terminal["status"], "reason": terminal["reason"], "operationPhase": op["phase"], "errorCode": op["error"]["code"], "safeMessage": op["error"]["message"], "errorId": op["error"]["error_id"], "publicStatus": term_pub["status"], "publicReason": term_pub["reason"]},
                },
            })
            return []
    except Exception as exc:
        RESULTS["scenarios"].append({"name": name, "passed": False, "failure": str(exc), "trace": traceback.format_exc()[-2000:]})
        return [str(exc)]


def scenario_unknown_active(root: Path):
    name = "unknown-active-status-endpoints-real-backend"
    try:
        with station_env(root) as env:
            track = upload(env, "ind-unknown-track")
            playlist(env, "Ind Unknown", [track["id"]])
            create_socket(env)
            env.engine.sync_ok = True
            socket_engine(env, ok=True)
            mount(env, False)
            token = "ind-platform-unknown-token"
            env.settings = replace(env.settings, platform_internal_token=token)
            env.app.state.settings = env.settings
            env.runner.units[env.settings.engine_unit] = "active"
            conn = db.open_db(env.settings)
            try:
                db.set_setting(conn, "desired_state", "playing")
                db.set_setting(conn, "_engine_active_since", to_iso(env.clock.now()))
                db.delete_setting(conn, "_engine_sync_error")
                db.delete_setting(conn, "_engine_suspect_since")
                db.delete_setting(conn, "_engine_start_at")
                playback_operations.create_operation(
                    conn, env.clock.now(), "start", desired="playing", operation_id="op_ind_unknown_prod"
                )
                playback_operations.update_operation(
                    conn, "op_ind_unknown_prod", env.clock.now(), phase="unknown"
                )
                conn.commit()
            finally:
                conn.close()
            env.clock.advance(1)
            snap = state(env)
            check(snap["active_operation"] is not None, "unknown active operation missing")
            check(snap["active_operation"]["phase"] in ("unknown", "recovering", "preparing_queue"), f"active phase {snap['active_operation']}")
            check(snap["status"] == "starting", f"unknown active state status {snap['status']}")
            check(snap["reason"] in ("engine_starting", "recovering"), f"unknown active reason {snap['reason']}")
            st = status(env)
            check(st["state"] == "starting", f"unknown active status endpoint {st['state']}")
            check(st["reason"] in ("engine_starting", "recovering"), f"unknown active status reason {st['reason']}")
            health = env.client.get("/api/internal/platform/health", headers={"X-VD-Platform-Token": token})
            check(health.status_code == 200, f"health {health.status_code}")
            hb = health.json()
            check(hb["state"] == "starting" and hb["reason"] in ("engine_starting", "recovering"), f"unknown active health {hb['state']}/{hb['reason']}")
            pub = env.client.get("/api/public/now-playing").json()["station"]
            check(pub["status"] == "starting" and pub["reason"] in ("engine_starting", "recovering"), f"unknown active public {pub['status']}/{pub['reason']}")
            check("operation_id" not in pub and "active_operation" not in pub, "public leaked operation")
            enriched = proxy.health_enrichment(
                {"desired_state": "playing", "maintenance": False},
                {"state": "error", "desired": "playing", "reason": "engine_sync_failed", "detail": st},
            )
            check(enriched["status"] == "starting" and enriched["reason"] in ("engine_starting", "recovering"), f"unknown active proxy {enriched}")
            direct_state, direct_reason = playback_operations.present_status(
                "error", "engine_sync_failed", desired="playing", active_operation={"phase": "unknown"}
            )
            check(direct_state == "starting" and direct_reason == "recovering", f"present_status unknown {direct_state}/{direct_reason}")
            RESULTS["scenarios"].append({
                "name": name,
                "passed": True,
                "metrics": {
                    "activePhase": snap["active_operation"]["phase"],
                    "status": snap["status"],
                    "reason": snap["reason"],
                    "statusEndpoint": st["state"],
                    "healthState": hb["state"],
                    "healthReason": hb["reason"],
                    "publicStatus": pub["status"],
                    "publicReason": pub["reason"],
                    "proxyStatus": enriched["status"],
                    "proxyReason": enriched["reason"],
                    "presentStatusUnknown": [direct_state, direct_reason],
                },
            })
            return []
    except Exception as exc:
        RESULTS["scenarios"].append({"name": name, "passed": False, "failure": str(exc), "trace": traceback.format_exc()[-2000:]})
        return [str(exc)]


def scenario_revision(root: Path):
    name = "phase-change-revision-and-sse-convergence-real-backend"
    try:
        with station_env(root) as env:
            track = upload(env, "ind-rev-track")
            pl = playlist(env, "Ind Revision", [track["id"]])
            env.settings.engine_socket.unlink(missing_ok=True)
            mount(env, True)
            socket_engine(env, ok=False)
            started = env.client.post("/api/admin/station/start", json={"operation_id": "op_ind_phase_rev_prod"})
            check(started.status_code == 200 and started.json()["phase"] == "preparing_queue", f"start {started.status_code} {started.text}")
            env.clock.advance(1)
            prepared = state(env)
            check(prepared["status"] == "starting" and prepared["reason"] == "engine_starting", f"prepared {prepared['status']}/{prepared['reason']}")
            check(prepared["active_operation"]["phase"] == "preparing_queue", "prepared phase")
            rev_prepared = prepared["state_revision"]
            sse_before = api_public._read_revisions(env.app)
            check(sse_before is not None and sse_before[1] == rev_prepared, f"sse before {sse_before}")
            check(state(env)["state_revision"] == rev_prepared, "repeat read changed revision")
            env.app.state.scheduler.tick()
            check(state(env)["state_revision"] == rev_prepared, "tick without change changed revision")

            conn = db.open_db(env.settings)
            try:
                db.set_setting(conn, "_engine_suspect_since", to_iso(env.clock.now()))
                conn.commit()
            finally:
                conn.close()
            recovering = state(env)
            check(recovering["active_operation"]["phase"] == "recovering", f"recovering phase {recovering['active_operation']}")
            check(recovering["status"] == "starting" and recovering["reason"] == "recovering", f"recovering status {recovering['status']}/{recovering['reason']}")
            rev_recovering = recovering["state_revision"]
            check(rev_recovering == rev_prepared + 1, f"recovering revision {rev_prepared} -> {rev_recovering}")
            check(state(env)["state_revision"] == rev_recovering, "repeated recovering read changed revision")
            sse_after = api_public._read_revisions(env.app)
            check(sse_after is not None and sse_after[1] == rev_recovering and sse_after[1] != sse_before[1], f"sse after {sse_after}")
            public_rec = env.client.get("/api/public/now-playing").json()["station"]
            check(public_rec["state_revision"] == rev_recovering and public_rec["status"] == "starting" and public_rec["reason"] == "recovering", f"public recovering {public_rec}")

            create_socket(env)
            env.engine.sync_ok = True
            socket_engine(env, ok=True)
            env.app.state.scheduler.tick()
            play_next(env)
            env.app.state.scheduler.tick()
            confirmed = state(env)
            check(confirmed["status"] == "on_air", f"confirmed status {confirmed['status']}")
            check(confirmed["active_operation"] is None, "confirmed still active")
            check(confirmed["last_operation"]["operation_id"] == "op_ind_phase_rev_prod" and confirmed["last_operation"]["phase"] == "confirmed", f"confirmed last op {confirmed['last_operation']}")
            rev_confirmed = confirmed["state_revision"]
            check(rev_confirmed > rev_recovering, f"confirmed revision {rev_recovering} -> {rev_confirmed}")
            check(state(env)["state_revision"] == rev_confirmed, "repeated confirmed read changed revision")
            sse_confirmed = api_public._read_revisions(env.app)
            check(sse_confirmed is not None and sse_confirmed[1] == rev_confirmed, f"sse confirmed {sse_confirmed}")
            public_conf = env.client.get("/api/public/now-playing").json()["station"]
            check(public_conf["state_revision"] == rev_confirmed and public_conf["status"] == "on_air", f"public confirmed {public_conf}")
            RESULTS["scenarios"].append({
                "name": name,
                "passed": True,
                "metrics": {"revPreparing": rev_prepared, "revRecovering": rev_recovering, "revConfirmed": rev_confirmed, "repeatReadStable": True, "sseRevisions": [sse_before[1], sse_after[1], sse_confirmed[1]], "publicRevisions": [public_rec["state_revision"], public_conf["state_revision"]]},
            })
            return []
    except Exception as exc:
        RESULTS["scenarios"].append({"name": name, "passed": False, "failure": str(exc), "trace": traceback.format_exc()[-2000:]})
        return [str(exc)]


def main():
    work = Path(tempfile.mkdtemp(prefix="state-probe-", dir=TMP_ROOT))
    failures = []
    try:
        for label, fn in (
            ("already_active", lambda: scenario_already_active(work / "already")),
            ("nonfinal_terminal", lambda: scenario_nonfinal_terminal(work / "nonfinal")),
            ("unknown_active", lambda: scenario_unknown_active(work / "unknown_active")),
            ("revision", lambda: scenario_revision(work / "revision")),
        ):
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
    (EVIDENCE / "state-backend-probe.json").write_text(json.dumps(RESULTS, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print("SUMMARY:", json.dumps(RESULTS["summary"], ensure_ascii=False))
    if failures:
        print("FAILURES:", failures, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
