"""VD-RADIO-USABILITY-14 direction C: backend contracts and race regressions."""

from __future__ import annotations

import asyncio
from dataclasses import replace
from types import SimpleNamespace

import pytest

from app import db, media, upload_space
from app.platform import db as platform_db
from app.platform.disk import MIN_SYSTEM_RESERVE_BYTES
from app.upload_space import UploadSpaceMiddleware
from app.util import ApiError
from tests.helpers import (
    make_playlist,
    play_next,
    silent_mp3_bytes,
    upload_and_get,
    upload_bytes,
    write_mp3,
)
from tests.test_platform_support import (
    adjust_settings,
    create_admin,
    create_station,
    login,
    platform_env,
    wait_backup,
)


# ---------------------------------------------------------------------------
# R13-01: safe minimum system reserve
# ---------------------------------------------------------------------------


def test_r13_01_minimum_boundaries_migration_and_legacy_fail_safe(tmp_path):
    minimum = MIN_SYSTEM_RESERVE_BYTES
    with platform_env(
        tmp_path, min_free_bytes=minimum, disk_reserve_bytes=None
    ) as env:
        free = minimum + 100_000
        total = minimum + 500_000
        adjust_settings(
            env,
            disk_usage=lambda path: SimpleNamespace(
                total=total, free=free, used=total - free
            ),
            min_free_bytes=minimum,
            disk_reserve_bytes=None,
        )
        initial = env.client.get("/api/platform/disk").json()
        assert initial["reserve_bytes"] == minimum
        assert initial["min_reserve_bytes"] == minimum
        assert initial["default_reserve_bytes"] == minimum

        below = env.client.put(
            "/api/platform/disk/reserve",
            headers=env.owner_headers,
            json={"reserve_bytes": minimum - 1},
        )
        assert below.status_code == 422
        assert below.json()["detail"]["min_reserve_bytes"] == minimum
        at_min = env.client.put(
            "/api/platform/disk/reserve",
            headers=env.owner_headers,
            json={"reserve_bytes": minimum},
        )
        assert at_min.status_code == 200, at_min.text
        assert at_min.json()["reserve_bytes"] == minimum
        above = env.client.put(
            "/api/platform/disk/reserve",
            headers=env.owner_headers,
            json={"reserve_bytes": minimum + 1},
        )
        assert above.status_code == 200, above.text
        huge_value = 10 * 1024**3
        huge = env.client.put(
            "/api/platform/disk/reserve",
            headers=env.owner_headers,
            json={"reserve_bytes": huge_value},
        )
        assert huge.status_code == 200, huge.text
        assert huge.json()["reserve_bytes"] == huge_value

        # Existing 3 GiB settings are read and kept unchanged (no migration
        # rewrite). A legacy below-minimum row is applied fail-safe as the
        # minimum without silently rewriting the stored value.
        conn = platform_db.open_db(env.settings)
        try:
            three_gib = 3 * 1024**3
            platform_db.set_setting(
                conn,
                "disk_reserve_bytes",
                str(three_gib),
                "2026-01-01T00:00:00Z",
            )
            conn.commit()
        finally:
            conn.close()
        migrated = env.client.get("/api/platform/disk").json()
        assert migrated["reserve_bytes"] == three_gib
        assert migrated["min_reserve_bytes"] == minimum
        conn = platform_db.open_db(env.settings)
        try:
            stored = conn.execute(
                "SELECT value FROM platform_settings WHERE key = 'disk_reserve_bytes'"
            ).fetchone()[0]
            assert stored == str(three_gib)
            conn.execute(
                "UPDATE platform_settings SET value = '0' WHERE key = 'disk_reserve_bytes'"
            )
            conn.commit()
        finally:
            conn.close()
        legacy = env.client.get("/api/platform/disk").json()
        assert legacy["persisted"] is True
        assert legacy["reserve_bytes"] == minimum
        assert env.app.state.disk_ledger.floor_bytes(env.settings) == minimum
        conn = platform_db.open_db(env.settings)
        try:
            assert (
                conn.execute(
                    "SELECT value FROM platform_settings WHERE key = 'disk_reserve_bytes'"
                ).fetchone()[0]
                == "0"
            )
        finally:
            conn.close()

        # Only the owner can read/change the value.
        create_admin(env, "disk-admin", "disk-pass-1")
        csrf = login(env, "disk-admin", "disk-pass-1")
        admin_headers = {"X-CSRF-Token": csrf}
        assert env.client.get("/api/platform/disk", headers=admin_headers).status_code == 403
        assert (
            env.client.put(
                "/api/platform/disk/reserve",
                headers=admin_headers,
                json={"reserve_bytes": minimum},
            ).status_code
            == 403
        )


def test_r13_01_upload_denied_at_minimum_but_free_operations_work(
    env, admin, monkeypatch
):
    track = upload_and_get(
        env.client,
        write_mp3(
            env.settings.music_dir.parent / "r13-01-keep.mp3",
            title="Keep",
            artist="Artist",
        ),
    )
    updated = replace(env.settings, min_free_bytes=MIN_SYSTEM_RESERVE_BYTES)
    env.settings = updated
    env.app.state.settings = updated
    env.station.settings = updated
    env.app.state.station.settings = updated
    scheduler = getattr(env.app.state, "scheduler", None)
    if scheduler is not None:
        scheduler.settings = updated
    monkeypatch.setattr(
        media, "disk_free_bytes", lambda directory: MIN_SYSTEM_RESERVE_BYTES + 100
    )
    refused = upload_bytes(env.client, "r13-01-blocked.mp3", silent_mp3_bytes(), expect=None)
    assert refused.status_code == 507, refused.text
    detail = refused.json()["detail"]
    assert detail["code"] == "not_enough_space"
    assert detail["min_free_bytes"] == MIN_SYSTEM_RESERVE_BYTES
    # Deleting/freeing music is never blocked by the reserve floor.
    deleted = env.client.request(
        "DELETE", f"/api/admin/tracks/{track['id']}", json={"mode": "now"}
    )
    assert deleted.status_code == 200, deleted.text


# ---------------------------------------------------------------------------
# R13-02: multipart upload accounting holds the claim until bytes are written
# ---------------------------------------------------------------------------


def _middleware_scope(settings, *, content_length=None):
    headers = [(b"content-type", b"multipart/form-data; boundary=----test")]
    if content_length is not None:
        headers.append((b"content-length", str(content_length).encode()))
    return {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": "/api/admin/tracks/upload",
        "raw_path": b"/api/admin/tracks/upload",
        "query_string": b"",
        "headers": headers,
        "client": ("testclient", 123),
        "server": ("testserver", 80),
        "app": SimpleNamespace(state=SimpleNamespace(settings=settings)),
    }


@pytest.mark.parametrize("content_length", [1000, None])
def test_r13_02_claim_is_held_until_final_chunk_is_actually_written(
    tmp_path, monkeypatch, content_length
):
    pending = tmp_path / "pending"
    pending.mkdir()
    state = {"free": 1000}
    monkeypatch.setattr(media, "disk_free_bytes", lambda directory: state["free"])
    monkeypatch.setattr(upload_space, "UPLOAD_SPACE_BATCH_BYTES", 8)
    events = []
    real_reserve_space = media.reserve_space

    def wrapped_reserve_space(*args, **kwargs):
        space = real_reserve_space(*args, **kwargs)
        original_note = space.note_written

        def note(written):
            events.append(("note_written", int(written), state["free"]))
            return original_note(written)

        space.note_written = note
        return space

    monkeypatch.setattr(media, "reserve_space", wrapped_reserve_space)
    settings = SimpleNamespace(
        pending_dir=pending,
        music_dir=tmp_path,
        min_free_bytes=0,
        platform_base_url=None,
        platform_internal_token="",
        station_id="",
    )
    scope = _middleware_scope(settings, content_length=content_length)
    got_chunk = asyncio.Event()
    probe_result = {}

    async def receive():
        return {"type": "http.request", "body": b"a" * 1000, "more_body": False}

    async def downstream(scope, receive, send):
        message = await receive()
        events.append(("received_chunk", len(message["body"]), message.get("more_body")))
        got_chunk.set()
        await asyncio.sleep(0.05)  # pause before spool/write reaches the filesystem
        events.append(("writes_chunk", len(message["body"]), state["free"]))
        state["free"] = 0
        tail = await receive()
        assert tail["body"] == b""
        assert tail["more_body"] is False
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"{}"})

    async def run():
        task = asyncio.create_task(
            UploadSpaceMiddleware(downstream)(
                scope, receive, lambda message: asyncio.sleep(0)
            )
        )
        await got_chunk.wait()
        probe = media.reserve_space(tmp_path, floor_bytes=0)
        try:
            probe.ensure(1000)
            probe_result.update(ok=True, reserved=probe.reserved)
        except ApiError as exc:
            probe_result.update(
                ok=False,
                code=exc.code,
                available=exc.extra.get("available_bytes"),
            )
        finally:
            probe.release()
        await task

    asyncio.run(run())
    assert got_chunk.is_set()
    assert probe_result["ok"] is False
    assert probe_result["code"] == "not_enough_space"
    assert probe_result["available"] == 0
    write_index = next(
        index for index, event in enumerate(events) if event[0] == "writes_chunk"
    )
    noted = [index for index, event in enumerate(events) if event[0] == "note_written"]
    assert noted and all(index > write_index for index in noted)
    assert media.reserved_bytes(pending) == 0


def test_r13_02_chunked_batches_no_double_accounting_and_releases_on_cancel(
    tmp_path, monkeypatch
):
    pending = tmp_path / "pending"
    pending.mkdir()
    state = {"free": 3000, "written": 0}
    monkeypatch.setattr(media, "disk_free_bytes", lambda directory: state["free"])
    monkeypatch.setattr(upload_space, "UPLOAD_SPACE_BATCH_BYTES", 8)
    notes = []
    real_reserve_space = media.reserve_space

    def wrapped_reserve_space(*args, **kwargs):
        space = real_reserve_space(*args, **kwargs)
        original_note = space.note_written

        def note(written):
            notes.append((int(written), state["written"]))
            return original_note(written)

        space.note_written = note
        return space

    monkeypatch.setattr(media, "reserve_space", wrapped_reserve_space)
    settings = SimpleNamespace(
        pending_dir=pending,
        music_dir=tmp_path,
        min_free_bytes=0,
        platform_base_url=None,
        platform_internal_token="",
        station_id="",
    )
    chunks = [b"a" * 1000, b"b" * 1000, b"c" * 1000]
    index = {"i": 0}

    async def receive():
        if index["i"] >= len(chunks):
            return {"type": "http.request", "body": b"", "more_body": False}
        chunk = chunks[index["i"]]
        index["i"] += 1
        return {
            "type": "http.request",
            "body": chunk,
            "more_body": index["i"] < len(chunks),
        }

    async def downstream(scope, receive, send):
        while True:
            message = await receive()
            if message["type"] != "http.request":
                break
            body = message.get("body") or b""
            if body:
                await asyncio.sleep(0.002)
                state["written"] += len(body)
                state["free"] = max(0, state["free"] - len(body))
            if not message.get("more_body", False):
                break
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"{}"})

    sent = []

    async def send(message):
        sent.append(message)

    asyncio.run(
        UploadSpaceMiddleware(downstream)(
            _middleware_scope(settings), receive, send
        )
    )
    assert next(m for m in sent if m["type"] == "http.response.start")["status"] == 200
    assert sum(amount for amount, _written in notes) == 3000
    cumulative_noted = 0
    for amount, written_at_note in notes:
        cumulative_noted += amount
        assert cumulative_noted <= written_at_note
        assert state["written"] >= cumulative_noted
    assert state["free"] == 0
    assert media.reserved_bytes(pending) == 0

    # Cancellation after receiving one chunk releases the remaining claim and
    # never notes unwritten bytes.
    notes.clear()
    state["free"] = 2000
    state["written"] = 0
    cancel_index = {"i": 0}

    async def receive_cancel():
        chunk = chunks[cancel_index["i"]] if cancel_index["i"] < len(chunks) else b""
        cancel_index["i"] += 1
        return {
            "type": "http.request",
            "body": chunk,
            "more_body": cancel_index["i"] < len(chunks),
        }

    async def cancelled(scope, receive, send):
        message = await receive()
        assert message["body"] == b"a" * 1000
        raise asyncio.CancelledError()

    with pytest.raises(asyncio.CancelledError):
        asyncio.run(
            UploadSpaceMiddleware(cancelled)(
                _middleware_scope(settings), receive_cancel, send
            )
        )
    assert notes == []
    assert media.reserved_bytes(pending) == 0

    # A downstream exception after consuming a chunk also releases everything.
    cancel_index["i"] = 0

    async def failing(scope, receive, send):
        await receive()
        raise RuntimeError("parser failed")

    with pytest.raises(RuntimeError):
        asyncio.run(
            UploadSpaceMiddleware(failing)(
                _middleware_scope(settings), receive_cancel, send
            )
        )
    assert media.reserved_bytes(pending) == 0


# ---------------------------------------------------------------------------
# C-4: explicit sync application result and optimistic revision conflicts
# ---------------------------------------------------------------------------


def _upload(env, name: str) -> dict:
    return upload_and_get(
        env.client,
        write_mp3(
            env.settings.music_dir.parent / f"{name}.mp3",
            title=name,
        ),
    )


def _state(env) -> dict:
    response = env.client.get("/api/admin/station/state")
    assert response.status_code == 200, response.text
    return response.json()


def _mode(env, body: dict):
    return env.client.put("/api/admin/station/mode", json=body)


def test_c4_mode_override_schedule_rotation_report_actual_sync_result(env, admin):
    first = _upload(env, "c4-first")
    second = _upload(env, "c4-second")
    playlist_a = make_playlist(env.client, "C4 A", [first["id"]])
    playlist_b = make_playlist(env.client, "C4 B", [second["id"]])
    started = env.client.post("/api/admin/station/start")
    assert started.status_code == 200, started.text
    assert _state(env)["desired"] == "playing"

    env.engine.sync_ok = False
    mode_pending = _mode(
        env, {"mode": "playlist", "playlist_id": playlist_a["id"]}
    )
    assert mode_pending.status_code == 200, mode_pending.text
    body = mode_pending.json()
    assert body["engine_synced"] is False
    assert body["application"] == "pending"
    assert isinstance(body["state_revision"], int)
    assert "applied_revision" in body
    assert body["mode"] == "playlist"

    override_pending = env.client.post(
        "/api/admin/station/override",
        json={
            "kind": "playlist",
            "scope": "indefinite",
            "playlist_id": playlist_b["id"],
        },
    )
    assert override_pending.status_code == 200, override_pending.text
    override_body = override_pending.json()
    assert override_body["engine_synced"] is False
    assert override_body["application"] == "pending"
    assert isinstance(override_body["state_revision"], int)
    assert "applied_revision" in override_body
    assert override_body["override"]["active"] is True

    cleared_pending = env.client.delete("/api/admin/station/override")
    assert cleared_pending.status_code == 200, cleared_pending.text
    cleared_body = cleared_pending.json()
    assert cleared_body["engine_synced"] is False
    assert cleared_body["application"] == "pending"
    assert cleared_body["cleared"] is True

    rule_payload = {
        "name": "C4 rule",
        "playlist_id": playlist_a["id"],
        "days": [0, 1, 2, 3, 4, 5, 6],
        "start": "10:00",
        "end": "12:00",
        "transition": "after_track",
    }
    schedule_pending = env.client.post("/api/admin/schedule", json=rule_payload)
    assert schedule_pending.status_code == 201, schedule_pending.text
    schedule_body = schedule_pending.json()
    assert schedule_body["engine_synced"] is False
    assert schedule_body["application"] == "pending"
    assert isinstance(schedule_body["state_revision"], int)
    assert "applied_revision" in schedule_body
    rule_id = schedule_body["rule"]["id"]

    patched = env.client.patch(
        f"/api/admin/schedule/{rule_id}",
        json={"enabled": False, "state_revision": _state(env)["state_revision"]},
    )
    assert patched.status_code == 200, patched.text
    assert patched.json()["application"] == "pending"
    assert patched.json()["engine_synced"] is False
    assert patched.json()["rule"]["enabled"] is False

    deleted_rule = env.client.request(
        "DELETE",
        f"/api/admin/schedule/{rule_id}",
        json={"state_revision": _state(env)["state_revision"]},
    )
    assert deleted_rule.status_code == 200, deleted_rule.text
    assert deleted_rule.json()["deleted"] is True
    assert deleted_rule.json()["application"] == "pending"
    assert deleted_rule.json()["engine_synced"] is False

    rotation = env.client.put(
        "/api/admin/rotation",
        json={
            "mode": "sequential",
            "items": [{"playlist_id": playlist_a["id"], "position": 0}],
        },
    )
    assert rotation.status_code == 200, rotation.text
    rotation_body = rotation.json()
    assert rotation_body["engine_synced"] is False
    assert rotation_body["application"] == "pending"
    assert isinstance(rotation_body["state_revision"], int)
    assert "applied_revision" in rotation_body
    assert rotation_body["rotation"]["mode"] == "sequential"

    # Once the engine acknowledges, the same contract reports applied.
    env.engine.sync_ok = True
    mode_applied = _mode(env, {"mode": "auto"})
    assert mode_applied.status_code == 200, mode_applied.text
    assert mode_applied.json()["engine_synced"] is True
    assert mode_applied.json()["application"] == "applied"

    # A stopped station saves intent without claiming an engine sync.
    env.client.post("/api/admin/station/stop")
    stopped_mode = _mode(env, {"mode": "playlist", "playlist_id": playlist_a["id"]})
    assert stopped_mode.status_code == 200, stopped_mode.text
    assert stopped_mode.json()["engine_synced"] is False
    assert stopped_mode.json()["application"] == "saved"


def test_c4_stale_revision_conflict_returns_state_and_has_no_side_effects(env, admin):
    first = _upload(env, "c4-stale-a")
    second = _upload(env, "c4-stale-b")
    playlist_a = make_playlist(env.client, "C4 SA", [first["id"]], repeat_mode="all")
    playlist_b = make_playlist(env.client, "C4 SB", [second["id"]], repeat_mode="all")
    assert _mode(env, {"mode": "playlist", "playlist_id": playlist_a["id"]}).status_code == 200
    started = env.client.post("/api/admin/station/start")
    assert started.status_code == 200, started.text
    play_next(env)
    pending = env.client.post(
        f"/api/admin/playlists/{playlist_b['id']}/play", json={"mode": "next"}
    )
    assert pending.status_code == 200, pending.text
    assert _state(env)["pending_source"]["playlist_id"] == playlist_b["id"]
    stale_revision = _state(env)["state_revision"]

    stale_mode = _mode(
        env,
        {
            "mode": "playlist",
            "playlist_id": playlist_b["id"],
            "state_revision": stale_revision - 1,
        },
    )
    assert stale_mode.status_code == 409
    detail = stale_mode.json()["detail"]
    assert detail["code"] == "stale_state"
    assert detail["state_revision"] == stale_revision
    assert detail["state"]["state_revision"] == stale_revision
    # Destructive pending cancellation must not happen on stale revision.
    assert _state(env)["pending_source"]["playlist_id"] == playlist_b["id"]
    assert _state(env)["selected_playlist_id"] == playlist_a["id"]

    active_override = env.client.post(
        "/api/admin/station/override",
        json={"kind": "playlist", "scope": "indefinite", "playlist_id": playlist_b["id"]},
    )
    assert active_override.status_code == 200, active_override.text
    override_id = active_override.json()["override"]["id"]
    override_revision = _state(env)["state_revision"]
    # Another compatible mutation advances state_revision.
    assert _mode(env, {"mode": "auto"}).status_code == 200
    stale_override = env.client.post(
        "/api/admin/station/override",
        json={
            "kind": "playlist",
            "scope": "indefinite",
            "playlist_id": playlist_a["id"],
            "state_revision": override_revision,
        },
    )
    assert stale_override.status_code == 409
    conflict = stale_override.json()["detail"]
    assert conflict["code"] == "stale_state"
    assert conflict["state"]["state_revision"] > override_revision
    assert conflict["state"]["override"]["id"] == override_id

    stale_clear = env.client.request(
        "DELETE",
        "/api/admin/station/override",
        json={"state_revision": override_revision},
    )
    assert stale_clear.status_code == 409
    assert stale_clear.json()["detail"]["code"] == "stale_state"
    conn = db.open_db(env.settings)
    try:
        active_rows = conn.execute(
            "SELECT id FROM overrides WHERE active = 1"
        ).fetchall()
        assert [row["id"] for row in active_rows] == [override_id]
    finally:
        conn.close()

    rule_payload = {
        "name": "C4 stable",
        "playlist_id": playlist_a["id"],
        "days": [0, 1, 2, 3, 4, 5, 6],
        "start": "10:00",
        "end": "12:00",
    }
    created = env.client.post("/api/admin/schedule", json=rule_payload)
    assert created.status_code == 201, created.text
    rule_id = created.json()["rule"]["id"]
    schedule_revision = _state(env)["state_revision"]
    # A second schedule mutation bumps the revision.
    other = env.client.post(
        "/api/admin/schedule",
        json={**rule_payload, "name": "C4 other", "state_revision": schedule_revision},
    )
    assert other.status_code == 201, other.text
    stale_patch = env.client.patch(
        f"/api/admin/schedule/{rule_id}",
        json={"name": "Should not apply", "state_revision": schedule_revision},
    )
    assert stale_patch.status_code == 409
    patch_detail = stale_patch.json()["detail"]
    assert patch_detail["code"] == "stale_state"
    assert patch_detail["current"]["rules"]
    assert patch_detail["state"]["state_revision"] > schedule_revision
    stale_delete = env.client.request(
        "DELETE",
        f"/api/admin/schedule/{rule_id}",
        json={"state_revision": schedule_revision},
    )
    assert stale_delete.status_code == 409
    assert env.client.get("/api/admin/schedule").json()["rules"]
    conn = db.open_db(env.settings)
    try:
        row = conn.execute(
            "SELECT name FROM schedule_rules WHERE id = ?", (rule_id,)
        ).fetchone()
        assert row["name"] == "C4 stable"
    finally:
        conn.close()

    rotation_revision = _state(env)["state_revision"]
    first_rotation = env.client.put(
        "/api/admin/rotation",
        json={
            "mode": "sequential",
            "items": [{"playlist_id": playlist_a["id"], "position": 0}],
            "state_revision": rotation_revision,
        },
    )
    assert first_rotation.status_code == 200, first_rotation.text
    stale_rotation = env.client.put(
        "/api/admin/rotation",
        json={
            "mode": "random",
            "items": [{"playlist_id": playlist_b["id"], "position": 0}],
            "state_revision": rotation_revision,
        },
    )
    assert stale_rotation.status_code == 409
    rotation_detail = stale_rotation.json()["detail"]
    assert rotation_detail["code"] == "stale_state"
    assert rotation_detail["current"]["items"][0]["playlist_id"] == playlist_a["id"]
    current_rotation = env.client.get("/api/admin/rotation").json()
    assert current_rotation["mode"] == "sequential"
    assert [item["playlist_id"] for item in current_rotation["items"]] == [playlist_a["id"]]

    # Deleting a playlist is destructive: a stale revision must leave it intact.
    playlist_revision = _state(env)["state_revision"]
    assert _mode(env, {"mode": "playlist", "playlist_id": playlist_a["id"]}).status_code == 200
    stale_delete_playlist = env.client.request(
        "DELETE",
        f"/api/admin/playlists/{playlist_b['id']}",
        json={"state_revision": playlist_revision},
    )
    assert stale_delete_playlist.status_code == 409
    assert stale_delete_playlist.json()["detail"]["code"] == "stale_state"
    assert (
        env.client.get(f"/api/admin/playlists/{playlist_b['id']}").status_code == 200
    )

    invalid_revision = _mode(
        env, {"mode": "auto", "state_revision": "not-a-revision"}
    )
    assert invalid_revision.status_code == 422
    assert invalid_revision.json()["detail"]["code"] == "invalid_revision"


def test_c2_c5_backend_reports_partial_apply_and_restore_runtime_failure(tmp_path):
    with platform_env(tmp_path) as env:
        station = create_station(
            env,
            name="C2 Radio",
            slug="c2-radio",
            icon="Orbit",
            color="#B9A5E8",
        )["station"]
        slug = station["slug"]
        cfg = env.client.get(f"/api/admin/stations/{slug}/config").json()
        # Station backend rejects the effective settings push: config is saved
        # but runtime_apply must honestly report that it was not applied.
        env.station.effective_status = 500
        rejected = env.client.put(
            f"/api/admin/stations/{slug}/config",
            headers=env.owner_headers,
            json={"revision": cfg["revision"], "name": "C2 Renamed"},
        )
        assert rejected.status_code == 200, rejected.text
        body = rejected.json()
        assert body["metadata"]["name"] == "C2 Renamed"
        assert body["runtime_apply"]["applied"] is False
        assert body["runtime_apply"]["error"] == "rejected"
        saved = env.client.get(f"/api/admin/stations/{slug}/config").json()
        assert saved["metadata"]["name"] == "C2 Renamed"

        # Defaults push failure is visible in apply_results and must not be
        # advertised as a station needing restart when nothing was applied.
        env.station.effective_restart_required = True
        defaults = env.client.put(
            "/api/platform/defaults",
            headers=env.owner_headers,
            json={"bitrate": 192},
        )
        assert defaults.status_code == 200, defaults.text
        defaults_body = defaults.json()
        assert defaults_body["apply_results"][0]["applied"] is False
        assert defaults_body["apply_results"][0]["error"] == "rejected"
        assert defaults_body["restart_stations"] == []
        assert defaults_body["restart_required"] is False
        env.station.effective_status = 200

        # Backup delete of an active job reports 202 cancelling (not deleted).
        backup = env.client.post(
            "/api/platform/backups",
            headers=env.owner_headers,
            json={"station_id": station["id"], "type": "settings_data"},
        )
        assert backup.status_code == 202, backup.text
        backup_id = backup.json()["backup"]["id"]
        row = wait_backup(env, backup_id)
        assert row["state"] == "success"
        running_id = "bk_c5_running"
        conn = platform_db.open_db(env.settings)
        try:
            conn.execute(
                "INSERT INTO backups(id, station_id, type, trigger_type, state, "
                "cancel_requested, created_by, created_at) VALUES(?, ?, ?, 'manual', "
                "'running', 0, ?, ?)",
                (
                    running_id,
                    station["id"],
                    "settings_data",
                    "owner",
                    "2026-12-15T12:00:00Z",
                ),
            )
            conn.commit()
        finally:
            conn.close()
        deleting = env.client.delete(
            f"/api/platform/backups/{running_id}",
            headers=env.owner_headers,
        )
        assert deleting.status_code == 202, deleting.text
        assert deleting.json()["cancelling"] is True
        assert deleting.json()["backup"]["state"] == "cancelling"

        # Restore still returns 200 after files/DB are restored, but reports
        # the failed runtime restart honestly instead of claiming success.
        started = env.client.post(
            f"/api/admin/stations/{slug}/start", headers=env.owner_headers
        )
        assert started.status_code == 200, started.text
        env.runner.fail_actions.add("start")
        restored = env.client.post(
            f"/api/platform/backups/{backup_id}/restore",
            headers=env.owner_headers,
            json={"confirm": True},
        )
        assert restored.status_code == 200, restored.text
        restored_body = restored.json()
        assert restored_body["runtime"] == {
            "applied": False,
            "error": "restart_failed",
        }
        assert restored_body["effective_settings_push"]["applied"] is True
        assert restored_body["station"]["runtime"]["observed_state"] == "stopped"


def test_c4_playlist_play_stale_revision_does_not_switch_source(env, admin):
    first = _upload(env, "c4-play-a")
    second = _upload(env, "c4-play-b")
    playlist_a = make_playlist(env.client, "C4 PA", [first["id"]])
    playlist_b = make_playlist(env.client, "C4 PB", [second["id"]])
    started = env.client.post("/api/admin/station/start")
    assert started.status_code == 200, started.text
    play = env.client.post(
        f"/api/admin/playlists/{playlist_a['id']}/play", json={"mode": "now"}
    )
    assert play.status_code == 200, play.text
    assert "application" in play.json()
    current_revision = _state(env)["state_revision"]
    assert _mode(env, {"mode": "playlist", "playlist_id": playlist_a["id"]}).status_code == 200
    stale_play = env.client.post(
        f"/api/admin/playlists/{playlist_b['id']}/play",
        json={"mode": "now", "state_revision": current_revision},
    )
    assert stale_play.status_code == 409
    assert stale_play.json()["detail"]["code"] == "stale_state"
    state = _state(env)
    assert state["selected_playlist_id"] == playlist_a["id"]
    assert state["program_playlist_id"] == playlist_a["id"]
