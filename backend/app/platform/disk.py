"""Shared, in-process disk reservation ledger for station runtimes.

The gateway runs as a single worker process. Station runtimes ask the gateway
to reserve space before uploading, copying or exporting audio so that one
station cannot consume the filesystem space promised to another station or
the OS/Adminbot reserve floor. Claims are process-local: a gateway restart
drops every claim together with the running operations that owned them; each
operation releases its claim on completion or error.
"""

from __future__ import annotations

import shutil
import threading
from pathlib import Path


class DiskLedger:
    """Atomic per-station reservation accounting over real free space."""

    def __init__(self, disk_usage=None) -> None:
        self._lock = threading.Lock()
        self._reserved: dict[str, int] = {}
        self._disk_usage = disk_usage

    def _usage_fn(self, settings):
        return (
            self._disk_usage
            or getattr(settings, "disk_usage", None)
            or shutil.disk_usage
        )

    def floor_bytes(self, settings) -> int:
        configured = getattr(settings, "disk_reserve_bytes", None)
        if configured is not None:
            return max(0, int(configured))
        return max(0, int(getattr(settings, "min_free_bytes", 0) or 0))

    def _usage(self, settings) -> tuple[int, int]:
        target = Path(settings.data_dir)
        usage_fn = self._usage_fn(settings)
        try:
            usage = usage_fn(target)
        except OSError:
            # The station root is normally present; in constrained test or
            # bootstrap environments fall back to the existing DB directory.
            fallback = Path(settings.db_path).parent
            usage = usage_fn(fallback)
        return int(usage.free), int(usage.total)

    def reserved_bytes(self, station_id: str | None = None) -> int:
        with self._lock:
            if station_id is not None:
                return int(self._reserved.get(station_id, 0))
            return int(sum(self._reserved.values()))

    def available_bytes(self, settings) -> int:
        with self._lock:
            free, _total = self._usage(settings)
            floor = self.floor_bytes(settings)
            reserved = sum(self._reserved.values())
            return max(0, free - floor - reserved)

    def reserve(self, settings, station_id: str, amount: int) -> dict:
        with self._lock:
            free, total = self._usage(settings)
            floor = self.floor_bytes(settings)
            reserved_total = int(sum(self._reserved.values()))
            current = int(self._reserved.get(station_id, 0))
            available = free - floor - reserved_total
            if amount == 0:
                result = {
                    "ok": available >= 0,
                    "station_id": station_id,
                    "reserved_bytes": current,
                    "total_reserved_bytes": reserved_total,
                    "available_bytes": max(0, available),
                    "free_bytes": free,
                    "total_bytes": total,
                    "floor_bytes": floor,
                }
                if not result["ok"]:
                    result["code"] = "insufficient_space"
                return result
            if amount > available:
                return {
                    "ok": False,
                    "code": "insufficient_space",
                    "station_id": station_id,
                    "requested_bytes": amount,
                    "reserved_bytes": current,
                    "total_reserved_bytes": reserved_total,
                    "available_bytes": max(0, available),
                    "free_bytes": free,
                    "total_bytes": total,
                    "floor_bytes": floor,
                }
            current += amount
            self._reserved[station_id] = current
            reserved_total += amount
            available_after = free - floor - reserved_total
            return {
                "ok": True,
                "station_id": station_id,
                "reserved_bytes": current,
                "total_reserved_bytes": reserved_total,
                "available_bytes": max(0, available_after),
                "free_bytes": free,
                "total_bytes": total,
                "floor_bytes": floor,
            }

    def release(self, settings, station_id: str, amount: int) -> dict:
        with self._lock:
            current = int(self._reserved.get(station_id, 0))
            released = min(current, amount)
            current -= released
            if current > 0:
                self._reserved[station_id] = current
            else:
                current = 0
                self._reserved.pop(station_id, None)
            reserved_total = int(sum(self._reserved.values()))
            available = None
            free = None
            total = None
            floor = self.floor_bytes(settings)
            try:
                free, total = self._usage(settings)
                available = max(0, free - floor - reserved_total)
            except OSError:
                # Releasing must always succeed and drop the local claim even
                # when the filesystem probe is temporarily unavailable.
                pass
            return {
                "ok": True,
                "station_id": station_id,
                "released_bytes": released,
                "reserved_bytes": current,
                "total_reserved_bytes": reserved_total,
                "available_bytes": available,
                "free_bytes": free,
                "total_bytes": total,
                "floor_bytes": floor,
            }
