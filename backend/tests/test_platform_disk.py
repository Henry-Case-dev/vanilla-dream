"""Shared platform disk reservation ledger tests."""

from __future__ import annotations

import threading
import time
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

from app.platform.config import PlatformSettings
from tests.test_platform_support import (
    adjust_settings,
    create_station,
    platform_env,
    station_token,
)


def _usage(paths: list, *, total: int = 20000, free: int = 10000, delay: float = 0.0):
    def fake(path):
        paths.append(path)
        if delay:
            time.sleep(delay)
        return SimpleNamespace(total=total, free=free, used=total - free)

    return fake


def test_disk_reserve_release_auth_validation_and_shared_ledger(tmp_path):
    with platform_env(tmp_path) as env:
        station_a = create_station(
            env, name="Disk A", slug="disk-a", icon="Orbit", color="#B9A5E8"
        )["station"]
        station_b = create_station(
            env, name="Disk B", slug="disk-b", icon="Star", color="#93D18D"
        )["station"]
        id_a, id_b = station_a["id"], station_b["id"]
        token_a = station_token(env, id_a)
        token_b = station_token(env, id_b)
        paths: list = []
        adjust_settings(
            env,
            disk_usage=_usage(paths),
            min_free_bytes=0,
            disk_reserve_bytes=1000,
        )
        ledger = env.app.state.disk_ledger

        # Authentication: per-station derived token only, body/header/claim
        # must all identify the same verified station.
        for path in (
            "/internal/platform/disk/reserve",
            "/api/internal/platform/disk/release",
        ):
            missing = env.client.post(path, json={"station_id": id_a, "bytes": 10})
            assert missing.status_code == 403, (path, missing.text)
            master = env.client.post(
                path,
                headers={
                    "X-VD-Platform-Token": env.internal_token,
                    "X-VD-Station-Id": id_a,
                },
                json={"station_id": id_a, "bytes": 10},
            )
            assert master.status_code == 403
            wrong = env.client.post(
                path,
                headers={"X-VD-Platform-Token": "wrong", "X-VD-Station-Id": id_a},
                json={"station_id": id_a, "bytes": 10},
            )
            assert wrong.status_code == 403
            foreign_body = env.client.post(
                path,
                headers={"X-VD-Platform-Token": token_a},
                json={"station_id": id_b, "bytes": 10},
            )
            assert foreign_body.status_code == 403
            mismatch_header = env.client.post(
                path,
                headers={"X-VD-Platform-Token": token_a, "X-VD-Station-Id": id_b},
                json={"station_id": id_a, "bytes": 10},
            )
            assert mismatch_header.status_code == 403
            mismatch_body = env.client.post(
                path,
                headers={"X-VD-Platform-Token": token_a, "X-VD-Station-Id": id_a},
                json={"station_id": id_b, "bytes": 10},
            )
            assert mismatch_body.status_code == 403
            unknown = env.client.post(
                path,
                headers={"X-VD-Platform-Token": token_a},
                json={"station_id": "st_000000000000", "bytes": 10},
            )
            assert unknown.status_code == 403
            missing_station = env.client.post(
                path,
                headers={"X-VD-Platform-Token": token_a},
                json={"bytes": 10},
            )
            assert missing_station.status_code == 403
        assert ledger.reserved_bytes() == 0

        auth_a = {
            "X-VD-Platform-Token": token_a,
            "X-VD-Station-Id": id_a,
        }
        auth_b = {
            "X-VD-Platform-Token": token_b,
            "X-VD-Station-Id": id_b,
        }
        for bad_amount in (-1, 1.5, "10", True, None):
            body = {"station_id": id_a}
            if bad_amount is not None:
                body["bytes"] = bad_amount
            invalid = env.client.post(
                "/internal/platform/disk/reserve", headers=auth_a, json=body
            )
            assert invalid.status_code == 422, (bad_amount, invalid.text)
        assert ledger.reserved_bytes() == 0

        # Reserve A (3000), then B (6000): shared capacity is free-floor=9000.
        first = env.client.post(
            "/internal/platform/disk/reserve",
            headers=auth_a,
            json={"station_id": id_a, "bytes": 3000},
        )
        assert first.status_code == 200, first.text
        assert paths and paths[-1] == env.settings.data_dir
        data = first.json()
        assert data["ok"] is True
        assert data["reserved_bytes"] == 3000
        assert data["total_reserved_bytes"] == 3000
        assert data["available_bytes"] == 6000
        assert data["floor_bytes"] == 1000

        second = env.client.post(
            "/api/internal/platform/disk/reserve",
            headers={"X-VD-Platform-Token": token_b},
            json={"station_id": id_b, "bytes": 6000},
        )
        assert second.status_code == 200, second.text
        data = second.json()
        assert data["ok"] is True
        assert data["reserved_bytes"] == 6000
        assert data["total_reserved_bytes"] == 9000
        assert data["available_bytes"] == 0
        assert ledger.reserved_bytes(id_a) == 3000
        assert ledger.reserved_bytes(id_b) == 6000

        # Insufficient space leaves every station's claim unchanged.
        denied = env.client.post(
            "/internal/platform/disk/reserve",
            headers=auth_b,
            json={"station_id": id_b, "bytes": 1},
        )
        assert denied.status_code == 507, denied.text
        detail = denied.json()["detail"]
        assert detail["code"] == "insufficient_space"
        assert detail["available_bytes"] == 0
        assert ledger.reserved_bytes(id_a) == 3000
        assert ledger.reserved_bytes(id_b) == 6000

        # bytes=0 checks availability without changing claims.
        check = env.client.post(
            "/internal/platform/disk/reserve",
            headers=auth_a,
            json={"station_id": id_a, "bytes": 0},
        )
        assert check.status_code == 200, check.text
        assert check.json()["ok"] is True
        assert check.json()["reserved_bytes"] == 3000
        assert check.json()["available_bytes"] == 0
        assert ledger.reserved_bytes(id_a) == 3000

        # Release A partially via alias, then over-release clamps at zero.
        released = env.client.post(
            "/api/internal/platform/disk/release",
            headers={"X-VD-Platform-Token": token_a},
            json={"station_id": id_a, "bytes": 1000},
        )
        assert released.status_code == 200, released.text
        rdata = released.json()
        assert rdata["ok"] is True
        assert rdata["released_bytes"] == 1000
        assert rdata["reserved_bytes"] == 2000
        assert rdata["total_reserved_bytes"] == 8000
        assert rdata["available_bytes"] == 1000
        clamped = env.client.post(
            "/internal/platform/disk/release",
            headers=auth_a,
            json={"station_id": id_a, "bytes": 99999},
        )
        assert clamped.status_code == 200
        assert clamped.json()["ok"] is True
        assert clamped.json()["released_bytes"] == 2000
        assert clamped.json()["reserved_bytes"] == 0
        assert clamped.json()["total_reserved_bytes"] == 6000
        assert clamped.json()["available_bytes"] == 3000
        assert ledger.reserved_bytes(id_a) == 0
        assert ledger.reserved_bytes(id_b) == 6000

        # Releasing B returns the whole shared capacity; repeated release ok.
        final = env.client.post(
            "/internal/platform/disk/release",
            headers=auth_b,
            json={"station_id": id_b, "bytes": 6000},
        )
        assert final.status_code == 200
        assert final.json()["reserved_bytes"] == 0
        assert final.json()["total_reserved_bytes"] == 0
        assert final.json()["available_bytes"] == 9000
        again = env.client.post(
            "/internal/platform/disk/release",
            headers=auth_b,
            json={"station_id": id_b, "bytes": 500},
        )
        assert again.status_code == 200
        assert again.json()["reserved_bytes"] == 0
        assert again.json()["released_bytes"] == 0


def test_disk_ledger_floor_fallback_and_disk_check_failure(tmp_path):
    with platform_env(tmp_path) as env:
        station = create_station(
            env, name="Floor Radio", slug="floor-radio",
            icon="Orbit", color="#B9A5E8"
        )["station"]
        sid = station["id"]
        headers = {
            "X-VD-Platform-Token": station_token(env, sid),
            "X-VD-Station-Id": sid,
        }
        adjust_settings(
            env,
            disk_usage=_usage([], total=15000, free=5000),
            min_free_bytes=2000,
            disk_reserve_bytes=None,
        )
        ledger = env.app.state.disk_ledger
        # No explicit disk_reserve_bytes -> existing min_free floor applies.
        too_much = env.client.post(
            "/internal/platform/disk/reserve",
            headers=headers,
            json={"station_id": sid, "bytes": 3001},
        )
        assert too_much.status_code == 507
        assert too_much.json()["detail"]["floor_bytes"] == 2000
        assert too_much.json()["detail"]["available_bytes"] == 3000
        exact = env.client.post(
            "/internal/platform/disk/reserve",
            headers=headers,
            json={"station_id": sid, "bytes": 3000},
        )
        assert exact.status_code == 200
        assert exact.json()["available_bytes"] == 0

        # Explicit disk_reserve_bytes overrides the floor.
        released = env.client.post(
            "/internal/platform/disk/release",
            headers=headers,
            json={"station_id": sid, "bytes": 3000},
        )
        assert released.status_code == 200
        adjust_settings(env, disk_reserve_bytes=4000, min_free_bytes=2000)
        assert ledger.floor_bytes(env.settings) == 4000
        small_denied = env.client.post(
            "/internal/platform/disk/reserve",
            headers=headers,
            json={"station_id": sid, "bytes": 1001},
        )
        assert small_denied.status_code == 507
        assert small_denied.json()["detail"]["available_bytes"] == 1000
        small_ok = env.client.post(
            "/internal/platform/disk/reserve",
            headers=headers,
            json={"station_id": sid, "bytes": 1000},
        )
        assert small_ok.status_code == 200
        assert ledger.reserved_bytes(sid) == 1000

        # Filesystem probe failure must fail closed for reserve (no claim),
        # but release still drops the local claim and reports ok.
        def failing_usage(_path):
            raise OSError("statvfs failed")

        adjust_settings(env, disk_usage=failing_usage)
        unavailable = env.client.post(
            "/internal/platform/disk/reserve",
            headers=headers,
            json={"station_id": sid, "bytes": 1},
        )
        assert unavailable.status_code == 507
        assert unavailable.json()["detail"]["code"] == "disk_reserve_failed"
        assert ledger.reserved_bytes(sid) == 1000
        release_ok = env.client.post(
            "/internal/platform/disk/release",
            headers=headers,
            json={"station_id": sid, "bytes": 1000},
        )
        assert release_ok.status_code == 200, release_ok.text
        assert release_ok.json()["ok"] is True
        assert release_ok.json()["reserved_bytes"] == 0
        assert release_ok.json()["total_reserved_bytes"] == 0
        assert release_ok.json()["available_bytes"] is None
        assert ledger.reserved_bytes(sid) == 0


def test_disk_ledger_concurrent_reserve_never_exceeds_limit(tmp_path):
    with platform_env(tmp_path) as env:
        # free=4000, floor=1000 -> 3000 usable shared bytes; each worker asks
        # for 1000 so exactly three reservations can succeed.
        adjust_settings(
            env,
            disk_usage=_usage([], total=10000, free=4000, delay=0.002),
            min_free_bytes=0,
            disk_reserve_bytes=1000,
        )
        ledger = env.app.state.disk_ledger
        workers = 20
        barrier = threading.Barrier(workers)

        def reserve(index: int) -> dict:
            station_id = f"st_{index:012d}"
            barrier.wait(timeout=5)
            return ledger.reserve(env.settings, station_id, 1000)

        with ThreadPoolExecutor(max_workers=workers) as pool:
            results = list(pool.map(reserve, range(workers)))
        successes = [item for item in results if item["ok"]]
        failures = [item for item in results if not item["ok"]]
        assert len(successes) == 3
        assert len(failures) == workers - 3
        assert all(item["code"] == "insufficient_space" for item in failures)
        assert ledger.reserved_bytes() == 3000
        assert ledger.available_bytes(env.settings) == 0

        # Concurrent release is equally safe and clamps at zero.
        def release(index: int) -> dict:
            station_id = f"st_{index:012d}"
            barrier.wait(timeout=5)
            return ledger.release(env.settings, station_id, 1000)

        # Re-use a fresh barrier for the release wave.
        barrier = threading.Barrier(workers)
        with ThreadPoolExecutor(max_workers=workers) as pool:
            released = list(pool.map(release, range(workers)))
        assert all(item["ok"] is True for item in released)
        assert ledger.reserved_bytes() == 0
        assert ledger.available_bytes(env.settings) == 3000


def test_platform_settings_env_disk_reserve_bytes(monkeypatch, tmp_path):
    monkeypatch.setenv("VD_PLATFORM_DB", str(tmp_path / "platform.db"))
    monkeypatch.setenv("VD_PLATFORM_DISK_RESERVE_BYTES", "1234567")
    monkeypatch.delenv("VD_MIN_FREE_BYTES", raising=False)
    settings = PlatformSettings.from_env()
    assert settings.disk_reserve_bytes == 1234567
    monkeypatch.delenv("VD_PLATFORM_DISK_RESERVE_BYTES")
    monkeypatch.setenv("VD_MIN_FREE_BYTES", "2048")
    fallback = PlatformSettings.from_env()
    assert fallback.disk_reserve_bytes == 2048
