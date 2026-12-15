"""SCHED-01..07: station timezone, overnight windows, priority, conflicts, overrides."""

from __future__ import annotations

from tests.helpers import live_revision

import uuid
from datetime import datetime, timedelta, timezone

import pytest

from app import db, scheduler
from tests.helpers import make_playlist, play_next, upload_and_get, write_mp3


@pytest.fixture(autouse=True)
def _auto_mode(env):
    conn = db.open_db(env.settings)
    try:
        db.set_setting(conn, "playback_mode", "auto")
        conn.commit()
    finally:
        conn.close()


def _upload(env, name: str) -> dict:
    return upload_and_get(env.client, write_mp3(env.settings.music_dir.parent / f"{name}.mp3", title=name))


def _rule(days, start, end, priority=0, enabled=1, name="Rule", rotation=1, playlist_id=None):
    return {
        "id": uuid.uuid4().hex,
        "name": name,
        "playlist_id": playlist_id,
        "rotation": rotation,
        "days": scheduler.encode_days(days),
        "start_min": start,
        "end_min": end,
        "enabled": enabled,
        "priority": priority,
        "transition": "after_track",
    }


def _insert_rule(conn, rule):
    conn.execute(
        "INSERT INTO schedule_rules(id, name, playlist_id, rotation, days, start_min, end_min, "
        "enabled, priority, transition, created_at, updated_at) "
        "VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            rule["id"],
            rule["name"],
            rule["playlist_id"],
            rule["rotation"],
            rule["days"],
            rule["start_min"],
            rule["end_min"],
            rule["enabled"],
            rule["priority"],
            rule["transition"],
            "2026-01-01T00:00:00Z",
            "2026-01-01T00:00:00Z",
        ),
    )
    conn.commit()


def _local(zone_name: str, text: str) -> datetime:
    from zoneinfo import ZoneInfo

    local = datetime.fromisoformat(text).replace(tzinfo=ZoneInfo(zone_name))
    return local


def test_overnight_window_uses_start_day(env):
    rule = _rule([0], 22 * 60, 8 * 60)  # Monday 22:00 -> Tuesday 08:00
    assert scheduler.rule_matches(rule, _local("Asia/Magadan", "2026-11-23T23:00")) is True
    assert scheduler.rule_matches(rule, _local("Asia/Magadan", "2026-11-24T07:59")) is True
    assert scheduler.rule_matches(rule, _local("Asia/Magadan", "2026-11-24T08:00")) is False
    assert scheduler.rule_matches(rule, _local("Asia/Magadan", "2026-11-24T21:00")) is False
    assert scheduler.rule_matches(rule, _local("Asia/Magadan", "2026-11-22T23:00")) is False
    # A non-overnight rule is limited to its own day.
    daytime = _rule([0], 9 * 60, 17 * 60)
    assert scheduler.rule_matches(daytime, _local("Asia/Magadan", "2026-11-23T12:00")) is True
    assert scheduler.rule_matches(daytime, _local("Asia/Magadan", "2026-11-24T12:00")) is False


def test_dst_offsets_are_interpreted_in_station_zone(env):
    conn = db.open_db(env.settings)
    try:
        db.set_setting(conn, "timezone", "Europe/Berlin")
        early = _rule([6], 1 * 60 + 30, 2 * 60, name="Early")
        late = _rule([6], 3 * 60 + 30, 4 * 60, name="Late")
        _insert_rule(conn, early)
        _insert_rule(conn, late)
        before = datetime(2026, 3, 28, 12, 0, tzinfo=timezone.utc)
        changes = scheduler.upcoming_changes(conn, before, limit=10)
        starts = {}
        for change in changes:
            if change["event"] == "start":
                starts.setdefault(change["rule_name"], change["at"])
        # 2026-03-29 is the European DST switch: 01:30 CET is 00:30 UTC,
        # 03:30 CEST is 01:30 UTC (one UTC hour later, two wall-clock hours later).
        assert starts["Early"] == datetime(2026, 3, 29, 0, 30, tzinfo=timezone.utc)
        assert starts["Late"] == datetime(2026, 3, 29, 1, 30, tzinfo=timezone.utc)
    finally:
        conn.close()


def test_priority_and_tie_breakers(env):
    conn = db.open_db(env.settings)
    try:
        db.set_setting(conn, "timezone", "UTC")
        low = _rule([0], 9 * 60, 12 * 60, priority=1, name="Low")
        high = _rule([0], 10 * 60, 11 * 60, priority=9, name="High")
        _insert_rule(conn, low)
        _insert_rule(conn, high)
        moment = datetime(2026, 11, 23, 10, 30, tzinfo=timezone.utc)
        assert scheduler.active_rule(conn, moment)["name"] == "High"

        conn.execute("DELETE FROM schedule_rules")
        early = _rule([0], 9 * 60, 12 * 60, priority=5, name="Early")
        late = _rule([0], 10 * 60, 12 * 60, priority=5, name="Late")
        _insert_rule(conn, early)
        _insert_rule(conn, late)
        assert scheduler.active_rule(conn, moment)["name"] == "Early"

        conn.execute("DELETE FROM schedule_rules")
        first = _rule([0], 10 * 60, 12 * 60, priority=5, name="First")
        first["id"] = "aaa"
        second = _rule([0], 10 * 60, 12 * 60, priority=5, name="Second")
        second["id"] = "bbb"
        _insert_rule(conn, first)
        _insert_rule(conn, second)
        assert scheduler.active_rule(conn, moment)["id"] == "aaa"

        disabled = _rule([0], 9 * 60, 12 * 60, priority=99, enabled=0, name="Off")
        _insert_rule(conn, disabled)
        assert scheduler.active_rule(conn, moment)["id"] == "aaa"

        db.set_setting(conn, "schedule_enabled", "0")
        conn.commit()
        assert scheduler.active_rule(conn, moment) is None
    finally:
        conn.close()


def test_conflicts_detection(env):
    conn = db.open_db(env.settings)
    try:
        db.set_setting(conn, "timezone", "UTC")
        conn.execute("DELETE FROM schedule_rules")
        night = _rule([0], 22 * 60, 8 * 60, priority=2, name="Night")
        morning = _rule([0, 1], 7 * 60, 9 * 60, priority=1, name="Morning")
        _insert_rule(conn, night)
        _insert_rule(conn, morning)
        conflicts = scheduler.conflicts(conn)
        assert len(conflicts) == 1
        conflict = conflicts[0]
        assert {conflict["a_name"], conflict["b_name"]} == {"Night", "Morning"}
        assert 1 in conflict["days"]  # Tuesday morning overlaps the overnight tail
        assert conflict["winner_id"] == night["id"]
        assert "пересекаются" in conflict["message"]

        conn.execute("DELETE FROM schedule_rules")
        _insert_rule(conn, _rule([2], 9 * 60, 10 * 60, name="A"))
        _insert_rule(conn, _rule([3], 9 * 60, 10 * 60, name="B"))
        assert scheduler.conflicts(conn) == []
    finally:
        conn.close()


def test_next_change_and_upcoming(env):
    conn = db.open_db(env.settings)
    try:
        db.set_setting(conn, "timezone", "UTC")
        _insert_rule(conn, _rule([0], 10 * 60, 12 * 60, name="Morning block"))
        now = datetime(2026, 11, 23, 9, 30, tzinfo=timezone.utc)
        at, name = scheduler.next_schedule_change(conn, now)
        assert at == datetime(2026, 11, 23, 10, 0, tzinfo=timezone.utc)
        assert name == "Morning block"
        upcoming = scheduler.upcoming_changes(conn, now, limit=3)
        assert upcoming[0]["event"] == "start"
        assert upcoming[1]["event"] == "end"
    finally:
        conn.close()


def test_schedule_api_validation(env, admin):
    track = _upload(env, "apl")
    playlist = make_playlist(env.client, "API", [track["id"]])
    base = {
        "name": "Test",
        "playlist_id": playlist["id"],
        "days": [0, 1],
        "start": "10:00",
        "end": "12:00",
    }
    assert env.client.post("/api/admin/schedule", json={**base, "days": [], "state_revision": live_revision(env.client)}).status_code == 422
    assert env.client.post("/api/admin/schedule", json={**base, "days": [7], "state_revision": live_revision(env.client)}).status_code == 422
    assert env.client.post("/api/admin/schedule", json={**base, "start": "25:00", "state_revision": live_revision(env.client)}).status_code == 422
    assert env.client.post("/api/admin/schedule", json={**base, "start": "10:00", "end": "10:00", "state_revision": live_revision(env.client)}).status_code == 422
    assert (
        env.client.post("/api/admin/schedule", json={**base, "transition": "teleport", "state_revision": live_revision(env.client)}).status_code
        == 422
    )
    created = env.client.post("/api/admin/schedule", json={"state_revision": live_revision(env.client), **(base)})
    assert created.status_code == 201
    rule = created.json()["rule"]
    assert rule["days"] == [0, 1]
    patched = env.client.patch(
        f"/api/admin/schedule/{rule['id']}", json={"enabled": False, "priority": 7, "state_revision": live_revision(env.client)}
    )
    assert patched.status_code == 200
    assert patched.json()["rule"]["enabled"] is False
    assert patched.json()["rule"]["priority"] == 7
    listing = env.client.get("/api/admin/schedule").json()
    assert listing["schedule_enabled"] is True
    assert listing["timezone"] == "Asia/Magadan"
    disabled = env.client.put("/api/admin/settings", json={"schedule_enabled": False})
    assert disabled.status_code == 200
    assert env.client.get("/api/admin/schedule").json()["schedule_enabled"] is False
    env.client.put("/api/admin/settings", json={"schedule_enabled": True})
    assert env.client.request("DELETE", f"/api/admin/schedule/{rule['id']}", json={"state_revision": live_revision(env.client)}).status_code == 200
    assert env.client.get("/api/admin/schedule").json()["rules"] == []


def test_override_one_track_returns_to_default(env, admin):
    a_track = _upload(env, "ova")
    b_track = _upload(env, "ovb")
    playlist_a = make_playlist(env.client, "Default", [a_track["id"]])
    playlist_b = make_playlist(env.client, "Override", [b_track["id"]])
    env.client.put("/api/admin/settings", json={"default_playlist_id": playlist_a["id"]})
    env.app.state.scheduler.tick()

    response = env.client.post(
        "/api/admin/station/override",
        json={"kind": "playlist", "scope": "one_track", "playlist_id": playlist_b["id"], "state_revision": live_revision(env.client)},
    )
    assert response.status_code == 200
    override = response.json()["override"]
    assert override["scope"] == "one_track"
    assert response.json()["queue"]["items"][0]["track"]["id"] == b_track["id"]

    started = play_next(env)
    assert started["track"]["id"] == b_track["id"]
    conn = db.open_db(env.settings)
    try:
        active = conn.execute("SELECT COUNT(*) FROM overrides WHERE active = 1").fetchone()[0]
    finally:
        conn.close()
    # The one-track override still owns its factual instance while it plays.
    assert active == 1
    env.app.state.scheduler.tick()
    items = env.client.get("/api/admin/queue").json()["items"]
    assert items[0]["track"]["id"] == a_track["id"]

    following = play_next(env)
    assert following["track"]["id"] == a_track["id"]
    conn = db.open_db(env.settings)
    try:
        active = conn.execute("SELECT COUNT(*) FROM overrides WHERE active = 1").fetchone()[0]
    finally:
        conn.close()
    # Only the factual end of the override instance releases the temporary mode.
    assert active == 0


def test_override_until_time_and_schedule_change(env, admin):
    default_track = _upload(env, "ovd")
    override_track = _upload(env, "ovt")
    default_playlist = make_playlist(env.client, "Default", [default_track["id"]])
    override_playlist = make_playlist(env.client, "Timed", [override_track["id"]])
    env.client.put("/api/admin/settings", json={"default_playlist_id": default_playlist["id"]})

    until = (env.clock.now() + timedelta(minutes=30)).isoformat()
    timed = env.client.post(
        "/api/admin/station/override",
        json={
            "kind": "playlist",
            "scope": "until_time",
            "playlist_id": override_playlist["id"],
            "until": until, "state_revision": live_revision(env.client)},
    )
    assert timed.status_code == 200, timed.text
    assert timed.json()["override"]["expires_at"]
    env.app.state.scheduler.tick()
    assert env.client.get("/api/admin/queue").json()["items"][0]["track"]["id"] == override_track["id"]

    env.clock.advance(31 * 60)
    env.app.state.scheduler.tick()
    conn = db.open_db(env.settings)
    try:
        assert conn.execute("SELECT COUNT(*) FROM overrides WHERE active = 1").fetchone()[0] == 0
    finally:
        conn.close()
    assert env.client.get("/api/admin/queue").json()["items"][0]["track"]["id"] == default_track["id"]

    # until_schedule_change expires at the next rule boundary.
    conn = db.open_db(env.settings)
    try:
        _insert_rule(conn, _rule([0], 19 * 60, 23 * 60, name="Evening"))
    finally:
        conn.close()
    boundary = env.client.post(
        "/api/admin/station/override",
        json={
            "kind": "playlist",
            "scope": "until_schedule_change",
            "playlist_id": override_playlist["id"], "state_revision": live_revision(env.client)},
    )
    assert boundary.status_code == 200, boundary.text
    expires = boundary.json()["override"]["expires_at"]
    assert expires.startswith("2026-11-23T12:00:00")
    env.clock.advance(3 * 3600)
    env.app.state.scheduler.tick()
    conn = db.open_db(env.settings)
    try:
        assert conn.execute("SELECT COUNT(*) FROM overrides WHERE active = 1").fetchone()[0] == 0
    finally:
        conn.close()


def test_override_indefinite_and_clear(env, admin):
    a_track = _upload(env, "indA")
    b_track = _upload(env, "indB")
    playlist_a = make_playlist(env.client, "Default", [a_track["id"]])
    playlist_b = make_playlist(env.client, "Forever", [b_track["id"]], repeat_mode="all")
    env.client.put("/api/admin/settings", json={"default_playlist_id": playlist_a["id"]})
    created = env.client.post(
        "/api/admin/station/override",
        json={"kind": "playlist", "scope": "indefinite", "playlist_id": playlist_b["id"], "state_revision": live_revision(env.client)},
    )
    assert created.status_code == 200
    assert created.json()["override"]["expires_at"] is None
    for _ in range(3):
        assert play_next(env)["track"]["id"] == b_track["id"]

    cleared = env.client.request("DELETE", "/api/admin/station/override", json={"state_revision": live_revision(env.client)})
    assert cleared.status_code == 200
    env.app.state.scheduler.tick()
    assert env.client.get("/api/admin/queue").json()["items"][0]["track"]["id"] == a_track["id"]


def test_expired_override_is_not_restored(env, admin):
    track = _upload(env, "exp")
    playlist = make_playlist(env.client, "Expired", [track["id"]])
    conn = db.open_db(env.settings)
    try:
        conn.execute(
            "INSERT INTO overrides(id, kind, playlist_id, scope, expires_at, active, created_at, note) "
            "VALUES('old', 'playlist', ?, 'until_time', ?, 1, '2026-01-01T00:00:00Z', NULL)",
            (playlist["id"], "2026-01-01T00:00:00Z"),
        )
        conn.commit()
    finally:
        conn.close()
    env.app.state.scheduler.tick()
    conn = db.open_db(env.settings)
    try:
        row = conn.execute("SELECT active FROM overrides WHERE id = 'old'").fetchone()
    finally:
        conn.close()
    assert row["active"] == 0
    env.client.get("/api/admin/queue")


def test_override_validation(env, admin):
    track = _upload(env, "val")
    playlist = make_playlist(env.client, "Val", [track["id"]])
    bad_kind = env.client.post(
        "/api/admin/station/override", json={"kind": "chaos", "scope": "indefinite", "state_revision": live_revision(env.client)}
    )
    assert bad_kind.status_code == 422
    bad_scope = env.client.post(
        "/api/admin/station/override",
        json={"kind": "playlist", "scope": "forever", "playlist_id": playlist["id"], "state_revision": live_revision(env.client)},
    )
    assert bad_scope.status_code == 422
    no_playlist = env.client.post(
        "/api/admin/station/override", json={"kind": "playlist", "scope": "indefinite", "state_revision": live_revision(env.client)}
    )
    assert no_playlist.status_code == 422
    missing_playlist = env.client.post(
        "/api/admin/station/override",
        json={"kind": "playlist", "scope": "indefinite", "playlist_id": "missing", "state_revision": live_revision(env.client)},
    )
    assert missing_playlist.status_code == 404
    past = env.client.post(
        "/api/admin/station/override",
        json={
            "kind": "playlist",
            "scope": "until_time",
            "playlist_id": playlist["id"],
            "until": "2020-01-01T00:00:00Z", "state_revision": live_revision(env.client)},
    )
    assert past.status_code == 422


def _pending_immediate(env) -> dict | None:
    conn = db.open_db(env.settings)
    try:
        raw = db.get_setting(conn, scheduler.PENDING_IMMEDIATE_SETTING)
    finally:
        conn.close()
    if not raw:
        return None
    import json

    return json.loads(raw)


def test_immediate_transition_skips_current_track(env, admin):
    old_track = _upload(env, "immediate-old")
    new_track = _upload(env, "immediate-new")
    old_playlist = make_playlist(env.client, "Old", [old_track["id"]])
    new_playlist = make_playlist(env.client, "Immediate", [new_track["id"]])
    env.client.put("/api/admin/settings", json={"default_playlist_id": old_playlist["id"]})
    env.client.post("/api/admin/station/start")
    env.app.state.scheduler.tick()
    current = play_next(env)
    assert current["track"]["id"] == old_track["id"]

    env.client.post(
        "/api/admin/schedule",
        json={
            "name": "Switch now",
            "playlist_id": new_playlist["id"],
            "days": [0, 1, 2, 3, 4, 5, 6],
            "start": "00:00",
            "end": "23:59",
            "priority": 10,
            "transition": "immediate", "state_revision": live_revision(env.client)},
    )
    env.app.state.scheduler.tick()
    assert env.engine.skip_calls == 1
    assert _pending_immediate(env) is None
    env.app.state.scheduler.tick()
    assert env.engine.skip_calls == 1

    # A same-priority after_track rule taking over must not force a skip.
    env.client.post(
        "/api/admin/schedule",
        json={
            "name": "Later",
            "playlist_id": new_playlist["id"],
            "days": [0, 1, 2, 3, 4, 5, 6],
            "start": "00:00",
            "end": "23:59",
            "priority": 20,
            "transition": "after_track", "state_revision": live_revision(env.client)},
    )
    env.app.state.scheduler.tick()
    assert env.engine.skip_calls == 1


def test_immediate_transition_waits_for_confirmed_replacement(env, admin):
    old_track = _upload(env, "confirm-old")
    new_track = _upload(env, "confirm-new")
    old_playlist = make_playlist(env.client, "ConfirmOld", [old_track["id"]])
    new_playlist = make_playlist(env.client, "ConfirmNew", [new_track["id"]])
    env.client.put("/api/admin/settings", json={"default_playlist_id": old_playlist["id"]})
    env.client.post("/api/admin/station/start")
    env.app.state.scheduler.tick()
    play_next(env)

    env.client.post(
        "/api/admin/schedule",
        json={
            "name": "Confirm now",
            "playlist_id": new_playlist["id"],
            "days": [0, 1, 2, 3, 4, 5, 6],
            "start": "00:00",
            "end": "23:59",
            "priority": 10,
            "transition": "immediate", "state_revision": live_revision(env.client)},
    )
    # An unconfirmed sync must never skip the healthy current track.
    env.engine.sync_ok = False
    env.app.state.scheduler.tick()
    assert env.engine.skip_calls == 0
    assert _pending_immediate(env) is not None

    env.engine.sync_ok = True
    env.app.state.scheduler.tick()
    assert env.engine.skip_calls == 1
    assert _pending_immediate(env) is None


def test_immediate_transition_requires_confirmed_head_not_any_ack(env, admin):
    old_track = _upload(env, "head-old")
    new_track = _upload(env, "head-new")
    old_playlist = make_playlist(env.client, "HeadOld", [old_track["id"]])
    new_playlist = make_playlist(env.client, "HeadNew", [new_track["id"]])
    env.client.put("/api/admin/settings", json={"default_playlist_id": old_playlist["id"]})
    env.client.post("/api/admin/station/start")
    env.app.state.scheduler.tick()
    play_next(env)

    def partial_head(expected_ids=None):
        ids = list(expected_ids or [])
        lines = ["OK"]
        for index, identifier in enumerate(ids):
            lines.append(("fail " if index == 0 else "ok ") + identifier)
        lines.append("END")
        return {
            "ok": True,
            "resolved": max(0, len(ids) - 1),
            "failed": 1 if ids else 0,
            "reply": "\n".join(lines),
        }

    env.client.post(
        "/api/admin/schedule",
        json={
            "name": "Head confirm",
            "playlist_id": new_playlist["id"],
            "days": [0, 1, 2, 3, 4, 5, 6],
            "start": "00:00",
            "end": "23:59",
            "priority": 10,
            "transition": "immediate", "state_revision": live_revision(env.client)},
    )
    # The engine accepted the sync but failed the new head: a true boolean is
    # not enough, so the healthy current track must not be skipped.
    env.engine.sync_report = partial_head
    env.app.state.scheduler.tick()
    assert env.engine.skip_calls == 0
    assert _pending_immediate(env) is not None

    del env.engine.sync_report
    env.clock.advance(5.1)
    env.app.state.scheduler.tick()
    assert env.engine.skip_calls == 1
    assert _pending_immediate(env) is None
    env.app.state.scheduler.tick()
    assert env.engine.skip_calls == 1


def test_immediate_transition_does_nothing_during_override(env, admin):
    old_track = _upload(env, "ovr-old")
    override_track = _upload(env, "ovr-temp")
    schedule_track = _upload(env, "ovr-day")
    old_playlist = make_playlist(env.client, "OvrOld", [old_track["id"]])
    override_playlist = make_playlist(env.client, "OvrTemp", [override_track["id"]])
    schedule_playlist = make_playlist(env.client, "OvrDay", [schedule_track["id"]])
    env.client.put("/api/admin/settings", json={"default_playlist_id": old_playlist["id"]})
    env.client.post("/api/admin/station/start")
    env.app.state.scheduler.tick()
    play_next(env)

    created = env.client.post(
        "/api/admin/station/override",
        json={"kind": "playlist", "scope": "indefinite", "playlist_id": override_playlist["id"], "state_revision": live_revision(env.client)},
    )
    assert created.status_code == 200, created.text
    env.app.state.scheduler.tick()
    started = play_next(env)
    assert started["track"]["id"] == override_track["id"]

    response = env.client.post(
        "/api/admin/schedule",
        json={
            "name": "Override clash",
            "playlist_id": schedule_playlist["id"],
            "days": [0, 1, 2, 3, 4, 5, 6],
            "start": "00:00",
            "end": "23:59",
            "priority": 10,
            "transition": "immediate", "state_revision": live_revision(env.client)},
    )
    assert response.status_code == 201, response.text
    env.app.state.scheduler.tick()
    assert env.engine.skip_calls == 0
    assert _pending_immediate(env) is None
    conn = db.open_db(env.settings)
    try:
        current = conn.execute(
            "SELECT source_ref FROM playback_state WHERE singleton = 1"
        ).fetchone()
    finally:
        conn.close()
    assert ":playlist:" + override_playlist["id"] in current["source_ref"]


def test_stale_immediate_pending_is_cancelled_by_mode_and_override(env, admin):
    old_track = _upload(env, "stale-old")
    new_track = _upload(env, "stale-new")
    other_track = _upload(env, "stale-other")
    old_playlist = make_playlist(env.client, "StaleOld", [old_track["id"]])
    new_playlist = make_playlist(env.client, "StaleNew", [new_track["id"]])
    other_playlist = make_playlist(env.client, "StaleOther", [other_track["id"]])
    env.client.put("/api/admin/settings", json={"default_playlist_id": old_playlist["id"]})
    env.client.post("/api/admin/station/start")
    env.app.state.scheduler.tick()
    play_next(env)

    env.client.post(
        "/api/admin/schedule",
        json={
            "name": "Armed then changed",
            "playlist_id": new_playlist["id"],
            "days": [0, 1, 2, 3, 4, 5, 6],
            "start": "00:00",
            "end": "23:59",
            "priority": 10,
            "transition": "immediate", "state_revision": live_revision(env.client)},
    )
    env.engine.sync_ok = False
    env.app.state.scheduler.tick()
    assert _pending_immediate(env) is not None

    # Leaving auto mode invalidates the armed transition.
    env.client.put("/api/admin/station/mode", json={"mode": "playlist", "state_revision": live_revision(env.client)})
    env.engine.sync_ok = True
    env.app.state.scheduler.tick()
    assert _pending_immediate(env) is None
    assert env.engine.skip_calls == 0

    # Re-arm and supersede it with a higher-priority override.
    env.client.put("/api/admin/station/mode", json={"mode": "auto", "state_revision": live_revision(env.client)})
    env.client.put(
        "/api/admin/schedule",
        json={
            "name": "Armed then overridden",
            "playlist_id": new_playlist["id"],
            "days": [0, 1, 2, 3, 4, 5, 6],
            "start": "00:00",
            "end": "23:59",
            "priority": 20,
            "transition": "immediate",
        },
    )
    env.engine.sync_ok = False
    env.app.state.scheduler.tick()
    assert _pending_immediate(env) is not None
    created = env.client.post(
        "/api/admin/station/override",
        json={"kind": "playlist", "scope": "indefinite", "playlist_id": other_playlist["id"], "state_revision": live_revision(env.client)},
    )
    assert created.status_code == 200, created.text
    env.engine.sync_ok = True
    env.app.state.scheduler.tick()
    assert env.engine.skip_calls == 0
    assert _pending_immediate(env) is None


def test_one_track_override_owns_current_instance_until_it_ends(env, admin):
    old_track = _upload(env, "one-old")
    temp_track = _upload(env, "one-temp")
    day_track = _upload(env, "one-day")
    old_playlist = make_playlist(env.client, "OneOld", [old_track["id"]])
    temp_playlist = make_playlist(env.client, "OneTemp", [temp_track["id"]])
    day_playlist = make_playlist(env.client, "OneDay", [day_track["id"]])
    env.client.put("/api/admin/settings", json={"default_playlist_id": old_playlist["id"]})
    env.client.post("/api/admin/station/start")
    env.app.state.scheduler.tick()
    play_next(env)

    created = env.client.post(
        "/api/admin/station/override",
        json={"kind": "playlist", "scope": "one_track", "playlist_id": temp_playlist["id"], "state_revision": live_revision(env.client)},
    )
    assert created.status_code == 200, created.text
    started = play_next(env)
    assert started["track"]["id"] == temp_track["id"]

    env.client.post(
        "/api/admin/schedule",
        json={
            "name": "Day program",
            "playlist_id": day_playlist["id"],
            "days": [0, 1, 2, 3, 4, 5, 6],
            "start": "00:00",
            "end": "23:59",
            "priority": 10,
            "transition": "immediate", "state_revision": live_revision(env.client)},
    )
    env.app.state.scheduler.tick()
    # The row is inactive because the override already started, but its
    # instance still owns the station; the schedule must not cut it short.
    assert env.engine.skip_calls == 0
    assert _pending_immediate(env) is None
    conn = db.open_db(env.settings)
    try:
        current = conn.execute(
            "SELECT source_ref FROM playback_state WHERE singleton = 1"
        ).fetchone()
    finally:
        conn.close()
    assert ":playlist:" + temp_playlist["id"] in current["source_ref"]

    # The temporary instance ends: the schedule becomes effective naturally,
    # without executing the expired pending transition.
    next_position = play_next(env)
    assert next_position["track"]["id"] == day_track["id"]
    env.app.state.scheduler.tick()
    assert env.engine.skip_calls == 0


def test_rule_without_source_is_rejected(env, admin):
    response = env.client.post(
        "/api/admin/schedule",
        json={
            "name": "e2e all day",
            "playlist_id": None,
            "use_rotation": False,
            "days": [0, 1, 2, 3, 4, 5, 6],
            "start": "00:00",
            "end": "23:59",
            "enabled": True,
            "priority": 5,
            "transition": "after_track", "state_revision": live_revision(env.client)},
    )
    assert response.status_code == 422
    detail = response.json()["detail"]
    assert detail["code"] == "invalid_rule_source"
    assert "плейлист" in detail["message"]
    assert env.client.get("/api/admin/schedule").json()["rules"] == []


def test_empty_scheduled_playlist_falls_back_to_library(env, admin):
    track = _upload(env, "fallback-a")
    _upload(env, "fallback-b")
    playlist = make_playlist(env.client, "Will empty", [track["id"]])
    rule = env.client.post(
        "/api/admin/schedule",
        json={
            "name": "All day",
            "playlist_id": playlist["id"],
            "use_rotation": False,
            "days": [0, 1, 2, 3, 4, 5, 6],
            "start": "00:00",
            "end": "23:59",
            "enabled": True,
            "priority": 10,
            "transition": "after_track", "state_revision": live_revision(env.client)},
    )
    assert rule.status_code == 201, rule.text
    removed = env.client.request("DELETE",
        f"/api/admin/playlists/{playlist['id']}/tracks/{track['id']}"
    , json={"state_revision": live_revision(env.client)})
    assert removed.status_code == 200

    env.client.post("/api/admin/station/start")
    env.icecast.payload = {
        "available": True,
        "mount_present": True,
        "listeners": 1,
        "bitrate": 128,
        "title": None,
        "error": None,
    }
    started = play_next(env)
    assert started is not None
    env.app.state.scheduler.tick()
    payload = env.client.get("/api/public/now-playing").json()
    assert payload["track"] is not None
    assert payload["station"]["status"] != "no_music"
    items = env.client.get("/api/admin/queue").json()["items"]
    assert any(item["source"]["kind"] == "library" for item in items)
    assert not any(item["source"]["kind"] == "schedule" for item in items)

    conn = db.open_db(env.settings)
    try:
        warnings = conn.execute(
            "SELECT COUNT(*) FROM events WHERE message LIKE '%Правило расписания пропущено%'"
        ).fetchone()[0]
    finally:
        conn.close()
    assert warnings >= 1


def test_rule_without_rotation_sources_falls_back(env, admin):
    _upload(env, "rot-fallback-a")
    _upload(env, "rot-fallback-b")
    rule = env.client.post(
        "/api/admin/schedule",
        json={
            "name": "Rotation empty",
            "playlist_id": None,
            "use_rotation": True,
            "days": [0, 1, 2, 3, 4, 5, 6],
            "start": "00:00",
            "end": "23:59",
            "enabled": True,
            "priority": 9, "state_revision": live_revision(env.client)},
    )
    assert rule.status_code == 201, rule.text
    env.app.state.scheduler.tick()
    items = env.client.get("/api/admin/queue").json()["items"]
    assert items
    assert all(item["source"]["kind"] == "library" for item in items)
    conn = db.open_db(env.settings)
    try:
        warnings = conn.execute(
            "SELECT COUNT(*) FROM events WHERE message LIKE '%Правило расписания пропущено%'"
        ).fetchone()[0]
    finally:
        conn.close()
    assert warnings >= 1


def test_stopped_station_is_not_started_by_schedule(env, admin):
    track = _upload(env, "stop")
    playlist = make_playlist(env.client, "Stop", [track["id"]])
    env.client.post(
        "/api/admin/schedule",
        json={
            "name": "Always",
            "playlist_id": playlist["id"],
            "days": [0, 1, 2, 3, 4, 5, 6],
            "start": "00:00",
            "end": "23:59",
            "priority": 10, "state_revision": live_revision(env.client)},
    )
    env.client.post("/api/admin/station/stop")
    starts_before = [call for call in env.runner.calls if call[-2] == "start"]
    env.app.state.scheduler.tick()
    starts_after = [call for call in env.runner.calls if call[-2] == "start"]
    assert len(starts_after) == len(starts_before)
    status = env.client.get("/api/admin/station/status").json()
    assert status["desired"] == "stopped"
    assert status["state"] == "off"
