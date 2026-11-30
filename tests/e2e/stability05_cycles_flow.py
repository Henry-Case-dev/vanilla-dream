#!/usr/bin/env python3
"""VD-RADIO-STABILITY-05: pass cycles, rotations, remainder and batching.

Runs against the isolated, real-Liquidsoap stand created by
``harness_setup.sh``.  Every scenario drives the real engine (``station/skip``)
and verifies the real ``on_track`` history, not only API list mutations:

* Q04  a newly added track joins the actual pass before the planned replay
* Q05  Repeat Off cancels the planned pass but keeps the unplayed actual track
* Q06  Repeat One add / skip / delete / exit
* rotation by_count quota 1, 2 and N (N=3) with a real A-block then B track
* pass remainder total/order is read-only and consumes no entropy
* one batch membership add is one queue application with no duplicate positions
* normal passes never duplicate a track in the real history

    python tests/e2e/stability05_cycles_flow.py --base http://127.0.0.1:18080 \
        --password e2e-owner-password --fixtures /srv/vdr-e2e/fixtures

Cleanup removes only the playlists/tracks this run created (or leaves tracks
that already existed) and restores the entry mode/desired state.  Production and
Adminbot are never touched.
"""

from __future__ import annotations

import argparse
import sys
import time
import uuid
from pathlib import Path
from typing import Any
from urllib.parse import quote

try:
    from rng_runtime_flow import (
        RESULTS,
        Client,
        check,
        create_playlist,
        fetch_queue,
        history_for,
        now_playing,
        provider_status,
        queue_item_ids,
        reconcile_created_tracks,
        resolve_upload,
        source_consumed,
        station_state_ready,
        upload_fixtures,
    )
except ImportError:  # pragma: no cover - only when run from another directory
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from rng_runtime_flow import (  # type: ignore[no-redef]
        RESULTS,
        Client,
        check,
        create_playlist,
        fetch_queue,
        history_for,
        now_playing,
        provider_status,
        queue_item_ids,
        reconcile_created_tracks,
        resolve_upload,
        source_consumed,
        station_state_ready,
        upload_fixtures,
    )


# ---------------------------------------------------------------------------
# Small live helpers
# ---------------------------------------------------------------------------


def set_queue_depth(api: Client, depth: int) -> None:
    status, payload = api.json("PUT", "/api/admin/settings", {"queue_depth": depth})
    if status != 200:
        raise RuntimeError(f"queue_depth={depth} failed: {status} {payload}")


def play_now(api: Client, playlist_id: str) -> None:
    status, payload = api.json(
        "POST", f"/api/admin/playlists/{playlist_id}/play", {"mode": "now"}
    )
    if status >= 400:
        raise RuntimeError(f"play now failed: {status} {payload}")


def add_tracks(api: Client, playlist_id: str, track_ids: list[str]) -> dict:
    status, payload = api.json(
        "POST",
        f"/api/admin/playlists/{playlist_id}/tracks",
        {"track_ids": track_ids},
    )
    if status >= 400:
        raise RuntimeError(f"add tracks failed: {status} {payload}")
    return payload


def wait_started(
    api: Client, playlist_id: str, track_ids: set[str], timeout: float = 45.0
) -> dict | None:
    def predicate(deadline: float):
        snapshot = now_playing(api, deadline)
        if not snapshot:
            return None
        if (snapshot.get("source") or {}).get("playlist_id") != playlist_id:
            return None
        if (snapshot.get("track") or {}).get("id") not in track_ids:
            return None
        history = history_for(api, playlist_id, track_ids, deadline)
        if not history:
            return None
        return {"snapshot": snapshot, "history": history}

    return api.wait(predicate, timeout=timeout)


def post_skip(api: Client, timeout: float = 15.0) -> tuple[int, Any]:
    status, payload = api.json("POST", "/api/admin/station/skip", timeout=timeout)
    if status in (502, 503):
        # A just-created queue may not be confirmed yet; one honest retry.
        time.sleep(1.0)
        status, payload = api.json("POST", "/api/admin/station/skip", timeout=timeout)
    return status, payload


def provider_idle(api: Client, source: str, timeout: float = 10.0) -> dict:
    """Wait until the provider reports no in-flight request for ``source``."""

    deadline = time.monotonic() + timeout
    last: Any = None
    while time.monotonic() < deadline:
        try:
            entry = (
                provider_status(api, "/e2e/rng-status").get("sources") or {}
            ).get(source) or {}
        except Exception as exc:  # noqa: BLE001 - surfaced by the caller
            last = repr(exc)
        else:
            if int(entry.get("in_flight") or 0) == 0:
                return entry
            last = entry
        time.sleep(0.05)
    raise RuntimeError(f"provider {source} never became idle: {last}")


def skip_and_wait(
    api: Client,
    playlist_id: str,
    track_ids: set[str],
    previous_count: int,
    timeout: float = 45.0,
) -> tuple[dict | None, str]:
    status, payload = post_skip(api)
    if status >= 400:
        return None, f"skip failed {status} {payload}"

    def predicate(deadline: float):
        history = history_for(api, playlist_id, track_ids, deadline)
        if len(history) <= previous_count:
            return None
        snapshot = now_playing(api, deadline)
        if not snapshot:
            return None
        return {"snapshot": snapshot, "history": history}

    result = api.wait(predicate, timeout=timeout)
    return result, "" if result else "engine did not start the next track"


def skip_to_new_track(
    api: Client, previous_track_id: str | None, timeout: float = 30.0
) -> tuple[dict | None, str]:
    status, payload = post_skip(api)
    if status >= 400:
        return None, f"skip failed {status} {payload}"

    def predicate(deadline: float):
        snapshot = now_playing(api, deadline)
        if not snapshot:
            return None
        track_id = (snapshot.get("track") or {}).get("id")
        if (
            track_id
            and track_id != previous_track_id
            and (snapshot.get("station") or {}).get("status") == "on_air"
        ):
            return snapshot
        return None

    result = api.wait(predicate, timeout=timeout)
    return result, "" if result else "engine did not start a different track"


def history_ids(api: Client, playlist_id: str, track_ids: set[str]) -> list[str]:
    return [
        str(row.get("track_id"))
        for row in history_for(api, playlist_id, track_ids)
    ]


def assert_unique_history(label: str, ids: list[str]) -> None:
    check(f"{label}: real history has no duplicate track", len(ids) == len(set(ids)), str(ids))


def playlist_track_ids(api: Client, playlist_id: str) -> list[str]:
    status, payload = api.json("GET", f"/api/admin/playlists/{playlist_id}")
    if status != 200 or not isinstance(payload, dict):
        return []
    tracks = (payload.get("playlist") or {}).get("tracks") or []
    return [str(item.get("id")) for item in tracks if isinstance(item, dict)]


def list_track_ids(api: Client, query: str) -> list[str]:
    """All library ids matching a title/artist/album query (unpaginated route)."""

    status, payload = api.json(
        "GET", f"/api/admin/tracks/ids?q={quote(query)}"
    )
    if status != 200 or not isinstance(payload, dict):
        raise RuntimeError(f"tracks/ids failed: {status} {payload}")
    return [str(item) for item in payload.get("ids") or []]


# ---------------------------------------------------------------------------
# Scenarios
# ---------------------------------------------------------------------------


def scenario_q04(api: Client, tracks: list[str], name: str) -> None:
    """A new D joins the actual pass before any planned replay position."""

    subset = tracks[:3]
    added = tracks[3]
    playlist = create_playlist(api, name, subset, shuffle=False, repeat="all")
    set_queue_depth(api, 3)
    play_now(api, playlist)
    started = wait_started(api, playlist, set(subset) | {added})
    if not started:
        check("Q04 initial track really starts", False)
        return
    check("Q04 initial track really starts", True)
    count = len(started["history"])

    # Start the rest of the actual pass.  With three tracks and depth three the
    # next pass is then only planned, never actually started.
    for index in range(2):
        result, detail = skip_and_wait(
            api, playlist, set(subset) | {added}, count
        )
        if not result:
            check(f"Q04 actual start {index + 2} really happens", False, detail)
            return
        count = len(result["history"])
    started_ids = history_ids(api, playlist, set(subset) | {added})
    check(
        "Q04 the whole actual pass really started",
        len(started_ids) == 3 and set(started_ids[:3]) == set(subset),
        str(started_ids),
    )
    remainder_before = fetch_queue(api).get("remainder") or {}
    check(
        "Q04 the replay is only planned, not in the actual remainder",
        int(remainder_before.get("total") or 0) == 0,
        str(remainder_before.get("total")),
    )

    payload = add_tracks(api, playlist, [added])
    check("Q04 new track is accepted into the playlist", payload.get("added") == 1, str(payload))
    queue = fetch_queue(api)
    future = queue_item_ids(queue)
    check(
        "Q04 new D is queued before the planned replay",
        bool(future) and future[0] == added,
        str(future[:5]),
    )
    check(
        "Q04 no already-started track is queued before D",
        added in future and not any(item in future[: future.index(added)] for item in started_ids[:3]),
        str(future[:5]),
    )

    result, detail = skip_and_wait(api, playlist, set(subset) | {added}, count)
    check(
        "Q04 new D really starts on air",
        bool(result)
        and str(result["history"][-1].get("track_id")) == added,
        detail or str((result or {}).get("history", [])[-1:]),
    )
    final_ids = history_ids(api, playlist, set(subset) | {added})
    check(
        "Q04 D starts after the actual pass, not after a replay",
        final_ids[:4] == [*started_ids[:3], added],
        str(final_ids[:5]),
    )
    assert_unique_history("Q04 actual pass", final_ids[:4])

    api.json("DELETE", f"/api/admin/playlists/{playlist}")


def scenario_q05(api: Client, tracks: list[str], name: str) -> None:
    """Repeat Off cancels the planned pass but keeps the unplayed actual track."""

    subset = tracks[:3]
    added = tracks[3]
    playlist = create_playlist(api, name, subset, shuffle=False, repeat="all")
    set_queue_depth(api, 3)
    play_now(api, playlist)
    started = wait_started(api, playlist, set(subset) | {added})
    if not started:
        check("Q05 initial track really starts", False)
        return
    count = len(started["history"])
    for index in range(2):
        result, detail = skip_and_wait(api, playlist, set(subset) | {added}, count)
        if not result:
            check(f"Q05 actual start {index + 2} really happens", False, detail)
            return
        count = len(result["history"])

    add_tracks(api, playlist, [added])
    toggled = api.json(
        "PATCH", f"/api/admin/playlists/{playlist}", {"repeat_mode": "none"}
    )
    check("Q05 Repeat Off is accepted", toggled[0] == 200, str(toggled[0]))
    queue = fetch_queue(api)
    future = queue_item_ids(queue)
    check(
        "Q05 planned replay is cancelled and only the new actual track remains",
        future == [added],
        str(future),
    )

    result, detail = skip_and_wait(api, playlist, set(subset) | {added}, count)
    check(
        "Q05 the surviving actual track really starts",
        bool(result) and str(result["history"][-1].get("track_id")) == added,
        detail,
    )
    queue_after = fetch_queue(api)
    check(
        "Q05 no replay is queued after the final actual track",
        queue_item_ids(queue_after) == [],
        str(queue_item_ids(queue_after)),
    )
    remainder = queue_after.get("remainder") or {}
    check(
        "Q05 actual pass remainder is exhausted",
        int(remainder.get("total") or 0) == 0,
        str(remainder.get("total")),
    )
    final_ids = history_ids(api, playlist, set(subset) | {added})
    check(
        "Q05 planned pass never played on air",
        len(final_ids) == 4 and len(set(final_ids)) == 4 and final_ids[-1] == added,
        str(final_ids),
    )
    assert_unique_history("Q05 actual pass", final_ids)

    api.json("DELETE", f"/api/admin/playlists/{playlist}")


def scenario_q06(
    api: Client, tracks: list[str], name: str
) -> None:
    """Repeat One: add keeps the target, skip moves it, delete is safe, exit resumes."""

    subset = tracks[:3]
    added = tracks[3]
    extra = tracks[4]
    playlist = create_playlist(api, name, subset, shuffle=False, repeat="one")
    set_queue_depth(api, 3)
    play_now(api, playlist)
    started = wait_started(api, playlist, set(subset) | {added, extra})
    if not started:
        check("Q06 Repeat One target really starts", False)
        return
    first_target = str(started["history"][-1].get("track_id"))
    remainder = (fetch_queue(api).get("remainder") or {})
    check("Q06 Repeat One is reported by the remainder projection", remainder.get("repeat_one") is True, str(remainder.get("repeat_one")))

    payload = add_tracks(api, playlist, [added, extra])
    check(
        "Q06 adding tracks keeps the playlist usable",
        payload.get("added") == 2,
        str(payload),
    )
    current = (now_playing(api) or {}).get("track") or {}
    check(
        "Q06 Repeat One target is not replaced by an added track",
        current.get("id") == first_target,
        f"target={first_target} current={current.get('id')}",
    )

    before_skip_count = len(started["history"])
    result, detail = skip_and_wait(api, playlist, set(subset) | {added, extra}, before_skip_count)
    second_target = (
        str(result["history"][-1].get("track_id")) if result else first_target
    )
    check(
        "Q06 explicit skip advances to a different real target",
        bool(result)
        and second_target != first_target
        and len(result["history"]) == before_skip_count + 1,
        detail
        or f"first={first_target} second={second_target} "
        f"history={len((result or {}).get('history') or [])}",
    )
    check(
        "Q06 skipped target is a real member of the playlist",
        bool(result) and second_target in subset,
        f"first={first_target} second={second_target}",
    )
    target = second_target

    # Delete an added track and a queued position; neither may break the target.
    removed = api.json(
        "DELETE", f"/api/admin/playlists/{playlist}/tracks/{extra}"
    )
    remaining = playlist_track_ids(api, playlist)
    check(
        "Q06 deleting an added playlist track succeeds",
        removed[0] == 200 and extra not in remaining,
        f"{removed[0]} remaining={remaining}",
    )
    future = fetch_queue(api).get("items") or []
    victim_item = next(
        (item for item in future if not item.get("prepared")), None
    )
    if victim_item is not None:
        victim = str(victim_item.get("id"))
        deleted = api.json("DELETE", f"/api/admin/queue/{victim}")
        check(
            "Q06 deleting a queued position succeeds",
            deleted[0] == 200 and victim not in queue_item_ids(fetch_queue(api)),
            f"{deleted[0]}",
        )
    else:
        check(
            "Q06 deleting a queued position succeeds",
            True,
            "no pending future position to delete",
        )

    exited = api.json(
        "PATCH", f"/api/admin/playlists/{playlist}", {"repeat_mode": "all"}
    )
    check("Q06 exiting Repeat One to repeat-all is accepted", exited[0] == 200, str(exited[0]))
    queue = fetch_queue(api)
    remainder = queue.get("remainder") or {}
    future_ids = queue_item_ids(queue)
    remainder_ids = [
        str(item.get("track_id")) for item in (remainder.get("items") or [])
    ]
    check(
        "Q06 exit restores the ordinary remainder without replaying the target",
        remainder.get("repeat_one") is False
        and added in (future_ids + remainder_ids)
        and first_target not in remainder_ids
        and target not in remainder_ids,
        f"future={future_ids} remainder={remainder_ids} first={first_target} target={target}",
    )

    before_ids = history_ids(api, playlist, set(subset) | {added, extra})
    result, detail = skip_and_wait(
        api, playlist, set(subset) | {added, extra}, len(before_ids)
    )
    third_target = (
        str(result["history"][-1].get("track_id")) if result else ""
    )
    check(
        "Q06 exit starts a third distinct real instance",
        bool(result)
        and third_target not in {first_target, second_target}
        and len(result["history"]) == len(before_ids) + 1,
        detail
        or f"first={first_target} second={second_target} third={third_target}",
    )
    final_ids = history_ids(api, playlist, set(subset) | {added, extra})
    check(
        "Q06 history is the exact three started instances",
        final_ids == [first_target, second_target, third_target],
        str(final_ids),
    )

    api.json("DELETE", f"/api/admin/playlists/{playlist}")


def scenario_rotation(
    api: Client, tracks: list[str], name: str, quota: int
) -> None:
    """Rotation by_count must play exactly quota A tracks, then B."""

    a_tracks = tracks[:5]
    b_track = tracks[5]
    playlist_a = create_playlist(api, f"{name} A{quota}", a_tracks, shuffle=False, repeat="all")
    playlist_b = create_playlist(api, f"{name} B{quota}", [b_track], shuffle=False, repeat="all")
    try:
        set_queue_depth(api, quota + 1)
        status, payload = api.json(
            "PUT",
            "/api/admin/rotation",
            {
                "mode": "by_count",
                "items": [
                    {"playlist_id": playlist_a, "position": 0, "track_count": quota},
                    {"playlist_id": playlist_b, "position": 1, "track_count": 1},
                ],
            },
        )
        check(f"E05 quota {quota}: rotation saved", status == 200, f"{status} {payload}")
        mode = api.json("PUT", "/api/admin/station/mode", {"mode": "auto"})
        check(f"E05 quota {quota}: auto mode accepted", mode[0] == 200, str(mode[0]))
        api.json("POST", "/api/admin/station/start", timeout=30)

        def queue_ready(deadline: float):
            queue = fetch_queue(api, deadline)
            items = queue.get("items") or []
            return queue if items else None

        queue = api.wait(queue_ready, timeout=30)
        if not queue:
            check(f"E05 quota {quota}: rotation queue is populated", False)
            return
        sources = [
            str(((item.get("source") or {}).get("playlist_id")) or "")
            for item in queue.get("items") or []
        ]
        check(
            f"E05 quota {quota}: prefetch does not exceed the quota block",
            sources[:quota] == [playlist_a] * quota
            and (len(sources) <= quota or sources[quota] == playlist_b),
            str(sources[: quota + 2]),
        )

        # Real playback: wait for the rotation source, then skip through the
        # block and verify every start's real source, ending on B.
        current = api.wait(
            lambda deadline: (
                snapshot
                if (snapshot := now_playing(api, deadline))
                and (snapshot.get("source") or {}).get("playlist_id") == playlist_a
                and (snapshot.get("station") or {}).get("status") == "on_air"
                else None
            ),
            timeout=45,
        )
        if not current:
            check(f"E05 quota {quota}: rotation source reaches the air", False)
            return
        played_sources = [
            str(((current.get("source") or {}).get("playlist_id")) or "")
        ]
        previous_track = (current.get("track") or {}).get("id")
        for _ in range(quota):
            snapshot, detail = skip_to_new_track(api, previous_track)
            if not snapshot:
                check(f"E05 quota {quota}: block track really starts", False, detail)
                return
            played_sources.append(
                str(((snapshot.get("source") or {}).get("playlist_id")) or "")
            )
            previous_track = (snapshot.get("track") or {}).get("id")
        check(
            f"E05 quota {quota}: real playback is exactly {quota} A then B",
            played_sources == [playlist_a] * quota + [playlist_b],
            str(played_sources),
        )
        b_history = api.wait(
            lambda deadline: (
                history
                if (
                    history := history_for(
                        api, playlist_b, {b_track}, deadline
                    )
                )
                else None
            ),
            timeout=20,
        )
        check(
            f"E05 quota {quota}: the B start is recorded in real on_track history",
            bool(b_history),
        )
        a_ids = history_ids(api, playlist_a, set(a_tracks))
        check(
            f"E05 quota {quota}: the A block history has no duplicate",
            len(a_ids) >= quota and len(a_ids[:quota]) == len(set(a_ids[:quota])),
            str(a_ids),
        )
    finally:
        try:
            api.json("PUT", "/api/admin/rotation", {"mode": "sequential", "items": []})
        except Exception:
            pass
        for playlist_id in (playlist_a, playlist_b):
            try:
                api.json("DELETE", f"/api/admin/playlists/{playlist_id}")
            except Exception:
                pass


def scenario_remainder(api: Client, tracks: list[str], name: str) -> None:
    """Remainder total/order is read-only, paginated and consumes no entropy."""

    subset = tracks[:5]
    playlist = create_playlist(api, name, subset, shuffle=False, repeat="all")
    set_queue_depth(api, 2)
    play_now(api, playlist)
    started = wait_started(api, playlist, set(subset))
    if not started:
        check("Remainder: initial track really starts", False)
        return
    # One real start plus depth two leaves two unplayed, not-yet-visible tracks
    # for a genuine first/second page comparison.
    started_ids = history_ids(api, playlist, set(subset))
    queued_ids = queue_item_ids(fetch_queue(api))
    before_consumed: int | None = None
    try:
        provider_idle(api, "lfdr")
        before_consumed = source_consumed(api, "/e2e/rng-status", "lfdr")
    except Exception as exc:  # noqa: BLE001 - recorded as a real failure below
        check(
            "Remainder: QRNG status/counters reachable for the no-entropy proof",
            False,
            repr(exc),
        )

    status, first_page = api.json(
        "GET", "/api/admin/queue/remainder?offset=0&limit=1"
    )
    status2, first_page_full = api.json(
        "GET", "/api/admin/queue/remainder?offset=0&limit=50"
    )
    status3, second_page = api.json(
        "GET", "/api/admin/queue/remainder?offset=1&limit=1"
    )
    check(
        "Remainder: dedicated endpoint answers the first page",
        status == 200 and status2 == 200 and status3 == 200,
        f"{status}/{status2}/{status3}",
    )
    total = int(first_page_full.get("total") or 0)
    ids_full = [
        str(item.get("track_id")) for item in first_page_full.get("items") or []
    ]
    ids_first = [str(item.get("track_id")) for item in first_page.get("items") or []]
    ids_second = [str(item.get("track_id")) for item in second_page.get("items") or []]
    check(
        "Remainder: total equals the explicit full item list",
        total == len(ids_full) and total > 0,
        f"total={total} items={len(ids_full)}",
    )
    check(
        "Remainder: excludes already started tracks",
        not (set(ids_full) & set(started_ids)),
        f"items={ids_full} started={started_ids}",
    )
    check(
        "Remainder: excludes positions already visible in the queue",
        not (set(ids_full) & set(queued_ids)),
        f"items={ids_full} queue={queued_ids}",
    )
    check(
        "Remainder: order follows the unplayed playlist order",
        ids_full == [track_id for track_id in subset if track_id in set(ids_full)],
        str(ids_full),
    )
    check(
        "Remainder: explicit pagination returns the expected slices",
        ids_first == ids_full[:1]
        and ids_second == ids_full[1:2]
        and int(first_page.get("offset") or 0) == 0
        and int(first_page.get("limit") or 0) == 1
        and int(second_page.get("offset") or 0) == 1
        and int(second_page.get("total") or 0) == total,
        f"full={ids_full} first={ids_first} second={ids_second}",
    )
    check(
        "Remainder: projection does not report Repeat One",
        first_page_full.get("repeat_one") is False,
        str(first_page_full.get("repeat_one")),
    )
    snapshot_remainder = fetch_queue(api).get("remainder") or {}
    check(
        "Remainder: queue snapshot stays compatible with the endpoint",
        snapshot_remainder.get("total") == total
        and [
            str(item.get("track_id"))
            for item in snapshot_remainder.get("items") or []
        ]
        == ids_full,
        f"snapshot_total={snapshot_remainder.get('total')}",
    )
    for params, label in (
        ("offset=-1&limit=1", "negative offset"),
        ("offset=0&limit=0", "zero limit"),
        ("offset=0&limit=201", "oversized limit"),
    ):
        status, body = api.json("GET", f"/api/admin/queue/remainder?{params}")
        check(
            f"Remainder: {label} is rejected",
            status == 422
            and ((body or {}).get("detail") or {}).get("code") == "invalid_pagination",
            f"{status} {body}",
        )
    status4, second_page_again = api.json(
        "GET", "/api/admin/queue/remainder?offset=1&limit=1"
    )
    check(
        "Remainder: repeated GET is stable (no shuffle)",
        status4 == 200
        and int(second_page_again.get("total") or 0) == total
        and [
            str(item.get("track_id"))
            for item in second_page_again.get("items") or []
        ]
        == ids_second,
        f"{ids_second}",
    )
    if before_consumed is None:
        check(
            "Remainder: GET consumed no QRNG entropy",
            False,
            "baseline provider/counters unavailable; no-entropy cannot be proven",
        )
    else:
        try:
            provider_idle(api, "lfdr")
            after_consumed = source_consumed(api, "/e2e/rng-status", "lfdr")
        except Exception as exc:  # noqa: BLE001 - recorded, never skipped
            check(
                "Remainder: QRNG counters readable after the GET",
                False,
                repr(exc),
            )
        else:
            check(
                "Remainder: GET consumed no QRNG entropy",
                int(after_consumed) == int(before_consumed),
                f"before={before_consumed} after={after_consumed}",
            )

    api.json("DELETE", f"/api/admin/playlists/{playlist}")


def scenario_duplicate_upload(
    api: Client, fixtures: Path, tracks: list[str], name: str
) -> tuple[list[str], str]:
    """Force the 202 duplicate -> decide(save) path and prove one owned copy."""

    fixture = fixtures / "tone-1.mp3"
    # The harness tags every fixture; the ids route is unpaginated and matches
    # title/artist/album, so this is a reliable library count for the copy.
    title_query = "Tone 1"
    original = tracks[0]
    batch = f"stability05-dup-{uuid.uuid4().hex}"
    before_ids = list_track_ids(api, title_query)
    check(
        "Duplicate baseline lists the original track",
        original in before_ids,
        f"original={original} before={len(before_ids)}",
    )
    status, payload = api.upload(fixture, batch)
    no_copy: list[str] = []
    check(
        "Duplicate upload is detected as 202 pending",
        status == 202 and isinstance((payload or {}).get("pending"), dict),
        f"{status} {payload}",
    )
    if status != 202:
        return no_copy, batch
    pending_id = str(((payload or {}).get("pending") or {}).get("id") or "")
    copy_id, created, uncertain = resolve_upload(api, status, payload)
    after_ids = list_track_ids(api, title_query)
    check(
        "Duplicate decide(save) yields exactly one owned copy",
        bool(copy_id)
        and created
        and copy_id != original
        and not uncertain
        and copy_id in after_ids
        and len(after_ids) == len(before_ids) + 1
        and set(before_ids).issubset(set(after_ids)),
        f"copy={copy_id} original={original} "
        f"before={len(before_ids)} after={len(after_ids)}",
    )
    if not copy_id:
        return no_copy, batch
    # Re-deciding the same pending must not produce a second copy.
    again_status, again = api.json(
        "POST",
        f"/api/admin/uploads/{pending_id}/decide",
        {"action": "save"},
        timeout=30.0,
    )
    again_track = str(((again or {}).get("track") or {}).get("id") or "")
    repeat_ids = list_track_ids(api, title_query)
    check(
        "Re-deciding the same pending creates no second copy",
        again_status in (200, 409)
        and again_track in ("", copy_id)
        and len(repeat_ids) == len(after_ids)
        and set(repeat_ids) == set(after_ids),
        f"{again_status} track={again_track} "
        f"after={len(after_ids)} repeat={len(repeat_ids)}",
    )
    check(
        "Duplicate copy did not replace the original track",
        original in after_ids and copy_id in after_ids and copy_id != original,
        f"original={original} copy={copy_id}",
    )
    return [copy_id], batch


def scenario_batch(api: Client, tracks: list[str], name: str) -> None:
    """One membership POST is one queue application and creates no duplicates."""

    base = tracks[:4]
    batch = tracks[4:8]
    playlist = create_playlist(api, name, base, shuffle=True, repeat="all")
    set_queue_depth(api, 2)
    play_now(api, playlist)
    started = wait_started(api, playlist, set(base) | set(batch))
    if not started:
        check("Batch: initial track really starts", False)
        return
    before_revision = int((fetch_queue(api).get("state_revision") or 0))

    payload = add_tracks(api, playlist, batch)
    check("Batch: all four tracks are added in one request", payload.get("added") == 4, str(payload))
    check(
        "Batch: one coalesced queue application advances the state revision once",
        int(payload.get("state_revision") or 0) == before_revision + 1,
        f"before={before_revision} after={payload.get('state_revision')}",
    )
    check(
        "Batch: application is reported honestly",
        payload.get("application") in ("applied", "pending", "saved"),
        str(payload.get("application")),
    )

    queue = fetch_queue(api)
    visible = queue_item_ids(queue) + [
        str(item.get("track_id")) for item in (queue.get("remainder") or {}).get("items") or []
    ]
    counts = {track_id: visible.count(track_id) for track_id in batch}
    check(
        "Batch: each added track appears at most once in queue/remainder",
        all(count <= 1 for count in counts.values()),
        str(counts),
    )
    check(
        "Batch: all added tracks are represented exactly once",
        all(count == 1 for count in counts.values()),
        str(counts),
    )

    count = len(started["history"])
    result, detail = skip_and_wait(api, playlist, set(base) | set(batch), count)
    check("Batch: post-add playback continues", result is not None, detail)
    final_ids = history_ids(api, playlist, set(base) | set(batch))
    assert_unique_history("Batch pass", final_ids)

    api.json("DELETE", f"/api/admin/playlists/{playlist}")


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base", default="http://127.0.0.1:18080")
    parser.add_argument("--password", default="e2e-owner-password")
    parser.add_argument("--fixtures", required=True)
    args = parser.parse_args()

    api = Client(args.base)
    created_tracks: list[str] = []
    uncertain: set[str] = set()
    batch = f"stability05-cycles-{uuid.uuid4().hex}"
    prefix = f"VD-CY05-{uuid.uuid4().hex[:8]}"
    initial_desired: str | None = None
    initial_status: str | None = None
    initial_mode: str | None = None
    initial_selected: str | None = None
    initial_depth: int | None = None
    duplicate_batch: str | None = None

    try:
        api.login(args.password)
        check("admin login", bool(api.csrf))

        status, state = api.json("GET", "/api/admin/station/state")
        if status == 200 and isinstance(state, dict):
            initial_mode = state.get("mode")
            initial_selected = state.get("selected_playlist_id")
        status, current = api.json("GET", "/api/public/now-playing")
        if status == 200 and isinstance(current, dict):
            initial_desired = (current.get("station") or {}).get("desired")
            initial_status = (current.get("station") or {}).get("status")
        try:
            initial_depth = int(fetch_queue(api).get("depth") or 0) or None
        except Exception:
            initial_depth = None
        check(
            "entry station state recorded",
            initial_desired in ("playing", "stopped"),
            f"desired={initial_desired} status={initial_status} mode={initial_mode}",
        )

        tracks, created_tracks, uncertain = upload_fixtures(
            api, Path(args.fixtures), batch, count=8
        )
        check("eight controlled tracks available", len(tracks) == 8, str(tracks))
        if len(tracks) != 8:
            raise RuntimeError("not enough fixtures for the cycle scenarios")
        duplicate_copies, duplicate_batch = scenario_duplicate_upload(
            api, Path(args.fixtures), tracks, f"{prefix} DUP"
        )
        created_tracks.extend(duplicate_copies)

        scenario_q04(api, tracks, f"{prefix} Q04")
        scenario_q05(api, tracks, f"{prefix} Q05")
        scenario_q06(api, tracks, f"{prefix} Q06")
        for quota in (1, 2, 3):
            scenario_rotation(api, tracks, f"{prefix} E05", quota)
        scenario_remainder(api, tracks, f"{prefix} REM")
        scenario_batch(api, tracks, f"{prefix} BATCH")
    except Exception as exc:  # noqa: BLE001 - report a failed E2E with cleanup
        check("cycle flow completed", False, repr(exc))
    finally:
        try:
            api.json("PUT", "/api/admin/rotation", {"mode": "sequential", "items": []})
        except Exception:
            pass
        owned_ids: set[str] = set()
        try:
            status, payload = api.json("GET", "/api/admin/playlists")
            for item in (payload or {}).get("items") or []:
                if str(item.get("name") or "").startswith(prefix):
                    owned_ids.add(str(item.get("id")))
        except Exception as exc:
            print(f"cleanup playlist discovery warning: {exc}", file=sys.stderr)
        try:
            current = api.json("GET", "/api/public/now-playing")[1] or {}
            desired = (current.get("station") or {}).get("desired")
            source = (current.get("source") or {}).get("playlist_id")
            current_track = (current.get("track") or {}).get("id")
            if desired == "playing" and (
                source in owned_ids or current_track in set(created_tracks)
            ):
                api.json("POST", "/api/admin/station/stop", timeout=15)
        except Exception as exc:
            print(f"cleanup stop warning: {exc}", file=sys.stderr)
        for playlist_id in owned_ids:
            try:
                api.json("DELETE", f"/api/admin/playlists/{playlist_id}")
            except Exception:
                pass
        try:
            for track_id in reconcile_created_tracks(api, batch, uncertain):
                created_tracks.append(track_id)
        except Exception as exc:
            print(f"cleanup upload reconciliation warning: {exc}", file=sys.stderr)
        if duplicate_batch:
            try:
                for track_id in reconcile_created_tracks(
                    api, duplicate_batch, {"tone-1.mp3"}
                ):
                    created_tracks.append(track_id)
            except Exception as exc:
                print(
                    f"cleanup duplicate reconciliation warning: {exc}",
                    file=sys.stderr,
                )
        for track_id in set(created_tracks):
            try:
                api.json("DELETE", f"/api/admin/tracks/{track_id}", {"mode": "now"})
            except Exception:
                pass
        if initial_depth is not None:
            try:
                set_queue_depth(api, initial_depth)
            except Exception:
                pass
        if initial_mode == "playlist" and initial_selected:
            try:
                api.json(
                    "PUT",
                    "/api/admin/station/mode",
                    {"mode": "playlist", "playlist_id": initial_selected},
                )
            except Exception:
                pass
        if initial_desired is not None:
            try:
                status, now = api.json("GET", "/api/public/now-playing")
                current_desired = (now.get("station") or {}).get("desired") if status == 200 else None
                if initial_desired == "playing" and current_desired != "playing":
                    api.json("POST", "/api/admin/station/start", timeout=15)
                elif initial_desired == "stopped" and current_desired != "stopped":
                    api.json("POST", "/api/admin/station/stop", timeout=15)
                restored = api.wait(
                    lambda deadline: station_state_ready(
                        api,
                        initial_desired or "stopped",
                        initial_status == "on_air",
                        deadline,
                    ),
                    timeout=45,
                )
                check(
                    "restore entry station desired and playback state",
                    bool(restored),
                    f"desired={initial_desired} status={initial_status}",
                )
            except Exception as exc:
                check("restore entry station desired and playback state", False, repr(exc))

    failed = [name for name, ok, _detail in RESULTS if not ok]
    print(f"\n{len(RESULTS) - len(failed)}/{len(RESULTS)} stability-05 cycle checks passed")
    if failed:
        print("FAILED:")
        for name in failed:
            print(f" - {name}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
