"""Shared per-station lifecycle serialization for the platform gateway.

Platform admin actions and station-backend engine IPC both invoke the root
provision worker and update the same platform lifecycle columns. Holding one
asyncio lock per station across the worker call and the DB update prevents
platform state from being written in a different order than the worker
actions (for example an admin stop racing a scheduler auto-start).
"""

from __future__ import annotations

import asyncio


def station_lifecycle_lock(app, station_id: str) -> asyncio.Lock:
    """Return the loop-local lifecycle lock for one station id."""

    locks = getattr(app.state, "station_lifecycle_locks", None)
    if locks is None:
        locks = {}
        app.state.station_lifecycle_locks = locks
    loop = asyncio.get_running_loop()
    entry = locks.get(station_id)
    if entry is None or entry[0] is not loop:
        lock = asyncio.Lock()
        locks[station_id] = (loop, lock)
        return lock
    return entry[1]
