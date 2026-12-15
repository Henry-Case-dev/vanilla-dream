"""STABILITY-05 queue revisions: every real deletion changes the visible queue.

The tests exercise the real deletion helpers on a real SQLite database. They
assert the two halves of the contract:

* a deletion that removes queue rows bumps ``queue_revision`` exactly once;
* a call that changes nothing (no matching rows) must not inflate it.
"""

from __future__ import annotations

from tests.helpers import live_revision

from pathlib import Path

from app import db, queue_engine
from tests.helpers import make_playlist, upload_and_get, write_mp3


def _upload(env, name: str) -> dict:
    return upload_and_get(
        env.client,
        write_mp3(env.settings.music_dir.parent / f"{name}.mp3", title=name),
    )


def _open(env):
    return db.open_db(env.settings)


def _queue_count(conn, state: str = "pending") -> int:
    return conn.execute(
        "SELECT COUNT(*) FROM queue_positions WHERE state = ?", (state,)
    ).fetchone()[0]


def test_ensure_queue_without_source_bumps_revision_once(env, admin, monkeypatch):
    tracks = [_upload(env, f"rev-none-{index}") for index in range(2)]
    conn = _open(env)
    try:
        now = env.clock.now()
        for track in tracks:
            queue_engine._insert_position(
                conn,
                track["id"],
                "library",
                "library:cycle:1",
                manual=False,
                now=now,
            )
        conn.commit()
        before = queue_engine.queue_revision(conn)

        # The defensive no-source branch is unreachable through the normal
        # resolver (it falls back to the system playlist); force the input so
        # the real deletion branch in ensure_queue is exercised.
        monkeypatch.setattr(queue_engine, "resolve_source", lambda *args, **kwargs: None)
        assert queue_engine.ensure_queue(conn, env.settings, now) == []
        after = queue_engine.queue_revision(conn)
        assert after == before + 1
        assert _queue_count(conn) == 0

        # No rows left: a repeated call is a no-op and must not inflate.
        queue_engine.ensure_queue(conn, env.settings, now)
        assert queue_engine.queue_revision(conn) == after
    finally:
        conn.close()


def test_drop_unplayable_deletion_bumps_revision_once(env, admin):
    track = _upload(env, "rev-missing")
    conn = _open(env)
    try:
        now = env.clock.now()
        queue_engine._insert_position(
            conn,
            track["id"],
            "playlist",
            "playlist:rev:cycle:1",
            manual=False,
            now=now,
        )
        conn.commit()
        row = conn.execute(
            "SELECT path FROM tracks WHERE id = ?", (track["id"],)
        ).fetchone()
        Path(env.settings.music_dir / row["path"]).unlink()
        before = queue_engine.queue_revision(conn)

        assert queue_engine._drop_unplayable_positions(conn, env.settings) == 1
        after = queue_engine.queue_revision(conn)
        assert after == before + 1
        assert _queue_count(conn) == 0

        assert queue_engine._drop_unplayable_positions(conn, env.settings) == 0
        assert queue_engine.queue_revision(conn) == after
    finally:
        conn.close()


def test_remove_cycle_tracks_bumps_only_when_rows_change(env, admin):
    track = _upload(env, "rev-cycle")
    source = queue_engine.Source(
        kind="playlist", key="playlist:rev", playlist_id="rev", name="Rev"
    )
    conn = _open(env)
    try:
        now = env.clock.now()
        queue_engine._insert_position(
            conn,
            track["id"],
            "playlist",
            f"{source.key}:cycle:1",
            manual=False,
            now=now,
        )
        db.set_json_setting(
            conn,
            queue_engine._cycle_setting_key(source.key),
            {
                "cycle": 1,
                "order": [track["id"]],
                "remaining": [track["id"]],
                "started": False,
                "started_ids": [],
                "planned": [],
            },
        )
        conn.commit()
        before = queue_engine.queue_revision(conn)

        queue_engine._remove_cycle_tracks(conn, source, {track["id"]})
        after = queue_engine.queue_revision(conn)
        assert after == before + 1
        assert _queue_count(conn) == 0
        state = db.get_json_setting(conn, queue_engine._cycle_setting_key(source.key), {})
        assert track["id"] not in (state.get("order") or [])

        # A membership removal can target the pass remainder without a queued
        # instance. That changes the visible remainder, so it must bump once.
        db.set_json_setting(
            conn,
            queue_engine._cycle_setting_key(source.key),
            {
                "cycle": 1,
                "order": ["remainder-only"],
                "remaining": ["remainder-only"],
                "started": False,
                "started_ids": [],
            },
        )
        queue_engine._remove_cycle_tracks(conn, source, {"remainder-only"})
        remainder_after = queue_engine.queue_revision(conn)
        assert remainder_after == after + 1
        state = db.get_json_setting(conn, queue_engine._cycle_setting_key(source.key), {})
        assert "remainder-only" not in (state.get("remaining") or [])

        # A removed id that is neither queued nor part of the pass is a no-op.
        queue_engine._remove_cycle_tracks(conn, source, {"not-queued"})
        assert queue_engine.queue_revision(conn) == remainder_after

        # Empty removal set is the explicit no-op.
        queue_engine._remove_cycle_tracks(conn, source, set())
        assert queue_engine.queue_revision(conn) == remainder_after
    finally:
        conn.close()


def test_invalidate_source_key_bumps_only_when_rows_change(env, admin):
    track = _upload(env, "rev-source")
    key = "playlist:rev-source"
    conn = _open(env)
    try:
        now = env.clock.now()
        queue_engine._insert_position(
            conn,
            track["id"],
            "playlist",
            f"{key}:cycle:1",
            manual=False,
            now=now,
        )
        db.set_json_setting(
            conn, queue_engine._cycle_setting_key(key), {"cycle": 1, "order": [track["id"]]}
        )
        conn.commit()
        before = queue_engine.queue_revision(conn)

        assert queue_engine._invalidate_source_key(conn, key) == 1
        after = queue_engine.queue_revision(conn)
        assert after == before + 1
        assert _queue_count(conn) == 0
        assert db.get_json_setting(conn, queue_engine._cycle_setting_key(key), None) is None

        # No queued row, but a stored pass remainder is still visible through
        # the queue snapshot: invalidating it must bump once.
        db.set_json_setting(
            conn,
            queue_engine._cycle_setting_key(key),
            {"cycle": 1, "order": ["remainder-only"], "remaining": ["remainder-only"]},
        )
        assert queue_engine._invalidate_source_key(conn, key) == 0
        remainder_after = queue_engine.queue_revision(conn)
        assert remainder_after == after + 1

        # No rows and no pass state: nothing visible changed.
        assert queue_engine._invalidate_source_key(conn, key) == 0
        assert queue_engine.queue_revision(conn) == remainder_after
    finally:
        conn.close()


def test_invalidate_position_refs_bumps_only_when_rows_change(env, admin):
    first = _upload(env, "rev-ref-a")
    second = _upload(env, "rev-ref-b")
    conn = _open(env)
    try:
        now = env.clock.now()
        queue_engine._insert_position(
            conn,
            first["id"],
            "override",
            "override:o1:playlist:rev:cycle:1",
            manual=False,
            now=now,
        )
        queue_engine._insert_position(
            conn,
            second["id"],
            "playlist",
            "playlist:rev:cycle:1",
            manual=False,
            now=now,
        )
        conn.commit()
        before = queue_engine.queue_revision(conn)

        assert queue_engine.invalidate_position_refs(conn, ["override:o1:"]) == 1
        after = queue_engine.queue_revision(conn)
        assert after == before + 1
        assert _queue_count(conn) == 1

        # The fragment no longer matches; no rows change, no revision bump.
        assert queue_engine.invalidate_position_refs(conn, ["override:o1:"]) == 0
        assert queue_engine.queue_revision(conn) == after
        # Empty fragment list is a no-op as well.
        assert queue_engine.invalidate_position_refs(conn, []) == 0
        assert queue_engine.queue_revision(conn) == after
    finally:
        conn.close()


def test_deleting_playlist_bumps_revision_when_queued_rows_are_removed(env, admin):
    tracks = [_upload(env, f"rev-playlist-{index}") for index in range(2)]
    playlist = make_playlist(
        env.client, "Revision playlist", [track["id"] for track in tracks]
    )
    played = env.client.post(
        f"/api/admin/playlists/{playlist['id']}/play", json={"mode": "now", "state_revision": live_revision(env.client)}
    )
    assert played.status_code == 200, played.text
    env.app.state.scheduler.tick()

    conn = _open(env)
    try:
        before = queue_engine.queue_revision(conn)
        removed = conn.execute(
            "SELECT COUNT(*) FROM queue_positions WHERE source_ref LIKE ?",
            (f"%playlist:{playlist['id']}:%",),
        ).fetchone()[0]
        assert removed > 0
    finally:
        conn.close()

    response = env.client.request("DELETE", f"/api/admin/playlists/{playlist['id']}", json={"state_revision": live_revision(env.client)})
    assert response.status_code == 200, response.text

    conn = _open(env)
    try:
        assert queue_engine.queue_revision(conn) > before
    finally:
        conn.close()
