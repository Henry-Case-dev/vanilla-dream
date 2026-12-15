"""Shared platform disk reservation ledger tests."""

from __future__ import annotations

import io
import sqlite3
import tarfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

from fastapi.testclient import TestClient

from app.platform import backups, db
from app.platform.app import create_platform_app
from app.platform.config import PlatformSettings
from app.platform.disk import DiskLedger, STATION_CREATE_RESERVE_BYTES
from app.util import ApiError
from tests.test_platform_support import (
    adjust_settings,
    create_station,
    db_conn,
    platform_env,
    station_token,
    wait_backup,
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
    from app.platform.disk import MIN_SYSTEM_RESERVE_BYTES

    monkeypatch.setenv("VD_PLATFORM_DB", str(tmp_path / "platform.db"))
    large = MIN_SYSTEM_RESERVE_BYTES + 1234567
    monkeypatch.setenv("VD_PLATFORM_DISK_RESERVE_BYTES", str(large))
    monkeypatch.delenv("VD_MIN_FREE_BYTES", raising=False)
    settings = PlatformSettings.from_env()
    assert settings.disk_reserve_bytes == large
    # An env value below the safe minimum is clamped fail-safe, never 0.
    monkeypatch.setenv("VD_PLATFORM_DISK_RESERVE_BYTES", "1234567")
    monkeypatch.setenv("VD_MIN_FREE_BYTES", "0")
    clamped = PlatformSettings.from_env()
    assert clamped.disk_reserve_bytes == MIN_SYSTEM_RESERVE_BYTES
    assert clamped.min_free_bytes == MIN_SYSTEM_RESERVE_BYTES
    monkeypatch.delenv("VD_PLATFORM_DISK_RESERVE_BYTES")
    monkeypatch.setenv("VD_MIN_FREE_BYTES", str(MIN_SYSTEM_RESERVE_BYTES + 2048))
    fallback = PlatformSettings.from_env()
    assert fallback.disk_reserve_bytes == MIN_SYSTEM_RESERVE_BYTES + 2048


def _station_dir(env, station_id: str) -> Path:
    conn = db.open_db(env.settings)
    try:
        row = conn.execute(
            "SELECT data_dir FROM stations WHERE id = ?", (station_id,)
        ).fetchone()
        return Path(row["data_dir"])
    finally:
        conn.close()


def _reservation_rows(env):
    conn = db.open_db(env.settings)
    try:
        return [
            dict(row)
            for row in conn.execute(
                "SELECT * FROM disk_reservations ORDER BY owner_id"
            ).fetchall()
        ]
    finally:
        conn.close()


def test_disk_ledger_persists_across_restart_and_cleans_gateway_claims(tmp_path):
    with platform_env(tmp_path) as env:
        station = create_station(
            env, name="Persist Disk", slug="persist-disk",
            icon="Orbit", color="#B9A5E8"
        )["station"]
        sid = station["id"]
        adjust_settings(
            env,
            disk_usage=_usage([], total=20000, free=10000),
            min_free_bytes=0,
            disk_reserve_bytes=1000,
        )
        headers = {
            "X-VD-Platform-Token": station_token(env, sid),
            "X-VD-Station-Id": sid,
        }
        reserved = env.client.post(
            "/internal/platform/disk/reserve",
            headers=headers,
            json={"station_id": sid, "bytes": 4000},
        )
        assert reserved.status_code == 200, reserved.text
        assert reserved.json()["reserved_bytes"] == 4000
        # Persisted state is visible to a brand-new ledger object.
        fresh = DiskLedger(settings=env.settings)
        assert fresh.reserved_bytes(sid) == 4000
        assert fresh.reserved_bytes() == 4000
        # A gateway-owned claim also persists in the same table, but is
        # orphaned when a gateway process restarts.
        gateway_claim = env.app.state.disk_ledger.reserve(
            env.settings,
            sid,
            1500,
            owner_id="backup:bk_restart_probe",
            kind="backup",
            target=env.settings.backups_dir,
        )
        assert gateway_claim["ok"] is True
        assert fresh.reserved_bytes() == 5500
        with TestClient(create_platform_app(env.settings)) as restarted:
            assert fresh.reserved_bytes(sid) == 4000
            assert fresh.reserved_bytes("backup:bk_restart_probe") == 0
            assert fresh.reserved_bytes() == 4000
            released = restarted.post(
                "/internal/platform/disk/release",
                headers=headers,
                json={"station_id": sid, "bytes": 4000},
            )
            assert released.status_code == 200, released.text
            assert released.json()["ok"] is True
            assert released.json()["reserved_bytes"] == 0
            assert released.json()["available_bytes"] == 9000
        assert fresh.reserved_bytes() == 0
        assert _reservation_rows(env) == []


def test_estimate_backup_uses_backups_dir_and_accounts_floor_and_reservations(tmp_path):
    with platform_env(tmp_path) as env:
        station = create_station(
            env, name="Estimate Disk", slug="estimate-disk",
            icon="Orbit", color="#B9A5E8"
        )["station"]
        sid = station["id"]
        directory = _station_dir(env, sid)
        conn = sqlite3.connect(str(directory / "app.db"))
        try:
            conn.execute("CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT)")
            conn.execute(
                "INSERT OR REPLACE INTO settings(key, value) VALUES('station_name', 'Stored')"
            )
            conn.commit()
        finally:
            conn.close()
        paths: list = []
        adjust_settings(
            env,
            disk_usage=_usage(paths, total=200000, free=100000),
            min_free_bytes=0,
            disk_reserve_bytes=1000,
        )
        estimate = env.client.get(
            f"/api/platform/backups/estimate?station_id={sid}&type=settings_data"
        )
        assert estimate.status_code == 200, estimate.text
        edata = estimate.json()
        assert paths and paths[-1] == env.settings.backups_dir
        assert edata["fits"] is True
        assert edata["free_bytes"] == 100000
        assert edata["min_free_bytes"] == 1000
        assert edata["floor_bytes"] == 1000
        assert edata["reserved_bytes"] == 0
        assert edata["available_bytes"] == 99000
        estimate_bytes = edata["estimate_bytes"]
        assert 0 < estimate_bytes < 99000

        # A station reservation reduces the available space for backups even
        # though raw filesystem free bytes did not change.
        reserve_amount = 100000 - 1000 - estimate_bytes + 1
        headers = {
            "X-VD-Platform-Token": station_token(env, sid),
            "X-VD-Station-Id": sid,
        }
        reserved = env.client.post(
            "/internal/platform/disk/reserve",
            headers=headers,
            json={"station_id": sid, "bytes": reserve_amount},
        )
        assert reserved.status_code == 200, reserved.text
        blocked = env.client.get(
            f"/api/platform/backups/estimate?station_id={sid}&type=settings_data"
        ).json()
        assert blocked["fits"] is False
        assert blocked["reserved_bytes"] == reserve_amount
        assert blocked["available_bytes"] == estimate_bytes - 1
        assert blocked["required_bytes"] == 1000 + reserve_amount + estimate_bytes
        refused = env.client.post(
            "/api/platform/backups",
            headers=env.owner_headers,
            json={"station_id": sid, "type": "settings_data"},
        )
        assert refused.status_code == 507, refused.text
        assert refused.json()["detail"]["code"] == "insufficient_disk"
        assert db_conn(env)["backups"] == []
        assert all(row["kind"] != "backup" for row in _reservation_rows(env))

        released = env.client.post(
            "/internal/platform/disk/release",
            headers=headers,
            json={"station_id": sid, "bytes": reserve_amount},
        )
        assert released.status_code == 200
        created = env.client.post(
            "/api/platform/backups",
            headers=env.owner_headers,
            json={"station_id": sid, "type": "settings_data"},
        )
        assert created.status_code == 202, created.text
        row = wait_backup(env, created.json()["backup"]["id"])
        assert row["state"] == "success", row
        # Backup claim is released after completion.
        assert _reservation_rows(env) == []


def test_backup_failure_releases_claim_and_concurrent_mixed_reservations_are_atomic(
    tmp_path, monkeypatch
):
    with platform_env(tmp_path) as env:
        station = create_station(
            env, name="Race Disk", slug="race-disk",
            icon="Orbit", color="#B9A5E8"
        )["station"]
        sid = station["id"]
        adjust_settings(
            env,
            disk_usage=_usage([], total=200000, free=100000),
            min_free_bytes=0,
            disk_reserve_bytes=0,
        )
        # Worker re-check failure still releases the claim reserved at create.
        def fail_check(_settings, _required):
            raise ApiError(507, "insufficient_disk", "no space")

        monkeypatch.setattr(backups, "check_disk_space", fail_check)
        created = env.client.post(
            "/api/platform/backups",
            headers=env.owner_headers,
            json={"station_id": sid, "type": "settings_data"},
        )
        assert created.status_code == 202, created.text
        row = wait_backup(env, created.json()["backup"]["id"])
        assert row["state"] == "failed"
        assert row["error"] == "insufficient_disk"
        assert _reservation_rows(env) == []
        monkeypatch.undo()

        # Concurrent backup-kind and station-kind reservations share one
        # atomic limit; exactly 5 x 1000 bytes fit in 5000 usable bytes.
        adjust_settings(
            env,
            disk_usage=_usage([], total=10000, free=5000, delay=0.002),
            min_free_bytes=0,
            disk_reserve_bytes=0,
        )
        ledger = env.app.state.disk_ledger
        workers = 10
        barrier = threading.Barrier(workers)

        def reserve_one(index: int) -> dict:
            barrier.wait(timeout=5)
            if index % 2 == 0:
                return ledger.reserve(
                    env.settings,
                    sid,
                    1000,
                    owner_id=f"backup:bk_race_{index}",
                    kind="backup",
                    target=env.settings.backups_dir,
                )
            return ledger.reserve(
                env.settings,
                sid,
                1000,
                owner_id=f"station:race_{index}",
                kind="station",
            )

        with ThreadPoolExecutor(max_workers=workers) as pool:
            results = list(pool.map(reserve_one, range(workers)))
        successes = [r for r in results if r["ok"]]
        failures = [r for r in results if not r["ok"]]
        assert len(successes) == 5
        assert len(failures) == 5
        assert all(r["code"] == "insufficient_space" for r in failures)
        assert ledger.reserved_bytes() == 5000
        assert ledger.available_bytes(env.settings) == 0
        for row in _reservation_rows(env):
            ledger.release_owner(row["owner_id"], settings=env.settings)
        assert _reservation_rows(env) == []


def test_station_create_and_restore_reserve_and_release_ledger(tmp_path):
    with platform_env(tmp_path) as env:
        # Creation reserves a small claim before layout and refuses when it
        # cannot fit above the floor.
        adjust_settings(
            env,
            disk_usage=_usage([], total=STATION_CREATE_RESERVE_BYTES * 4, free=STATION_CREATE_RESERVE_BYTES - 1),
            min_free_bytes=0,
            disk_reserve_bytes=0,
        )
        denied = env.client.post(
            "/api/admin/stations",
            headers=env.owner_headers,
            json={
                "name": "No Space Station",
                "slug": "no-space-station",
                "icon": "Orbit",
                "color": "#B9A5E8",
            },
        )
        assert denied.status_code == 507, denied.text
        assert denied.json()["detail"]["code"] == "insufficient_disk"
        assert db_conn(env)["stations"] == []
        assert _reservation_rows(env) == []
        assert not (env.settings.data_dir / "no-space-station").exists()

        adjust_settings(
            env,
            disk_usage=_usage([], total=STATION_CREATE_RESERVE_BYTES * 4, free=STATION_CREATE_RESERVE_BYTES + 10),
            min_free_bytes=0,
            disk_reserve_bytes=0,
        )
        station = create_station(
            env, name="Restore Disk", slug="restore-disk",
            icon="Orbit", color="#B9A5E8"
        )["station"]
        sid = station["id"]
        assert _reservation_rows(env) == []
        directory = _station_dir(env, sid)
        (directory / "music").mkdir(parents=True, exist_ok=True)
        (directory / "music" / "song.mp3").write_bytes(b"audio" * 100)
        conn = sqlite3.connect(str(directory / "app.db"))
        try:
            conn.execute("CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT)")
            conn.execute(
                "INSERT OR REPLACE INTO settings(key, value) VALUES('station_name', 'Stored')"
            )
            conn.commit()
        finally:
            conn.close()

        # Create a full backup under ample space, then calculate its
        # uncompressed member total to set exact restore reservation limits.
        adjust_settings(
            env,
            disk_usage=_usage([], total=10_000_000, free=9_000_000),
            min_free_bytes=0,
            disk_reserve_bytes=0,
        )
        created_backup = env.client.post(
            "/api/platform/backups",
            headers=env.owner_headers,
            json={"station_id": sid, "type": "full"},
        )
        assert created_backup.status_code == 202, created_backup.text
        backup_id = created_backup.json()["backup"]["id"]
        row = wait_backup(env, backup_id)
        assert row["state"] == "success", row
        archive_path = backups.backup_path(env.settings, row["file_name"])
        with tarfile.open(archive_path, "r:gz") as tar:
            total_size = sum(int(member.size or 0) for member in tar.getmembers() if member.isfile())
        assert total_size > 100

        # Raw free bytes pass the legacy floor check for total_size, and the
        # first (temp) reserve fits, but the target reserve does not -> 507 and
        # the temp claim is rolled back without touching station files.
        adjust_settings(
            env,
            disk_usage=_usage([], total=total_size * 4, free=total_size + 10),
            min_free_bytes=0,
            disk_reserve_bytes=0,
        )
        headers = {
            "X-VD-Platform-Token": station_token(env, sid),
            "X-VD-Station-Id": sid,
        }
        competing = env.client.post(
            "/internal/platform/disk/reserve",
            headers=headers,
            json={"station_id": sid, "bytes": 1},
        )
        assert competing.status_code == 200, competing.text
        refused = env.client.post(
            f"/api/platform/backups/{backup_id}/restore",
            headers=env.owner_headers,
            json={"confirm": True},
        )
        assert refused.status_code == 507, refused.text
        assert refused.json()["detail"]["code"] == "insufficient_disk"
        rows_after_refusal = _reservation_rows(env)
        assert len(rows_after_refusal) == 1
        assert rows_after_refusal[0]["kind"] == "station"
        assert rows_after_refusal[0]["reserved_bytes"] == 1
        assert (directory / "music" / "song.mp3").read_bytes() == b"audio" * 100

        released = env.client.post(
            "/internal/platform/disk/release",
            headers=headers,
            json={"station_id": sid, "bytes": 1},
        )
        assert released.status_code == 200
        adjust_settings(
            env,
            disk_usage=_usage([], total=10_000_000, free=9_000_000),
            min_free_bytes=0,
            disk_reserve_bytes=0,
        )
        restored = env.client.post(
            f"/api/platform/backups/{backup_id}/restore",
            headers=env.owner_headers,
            json={"confirm": True},
        )
        assert restored.status_code == 200, restored.text
        assert restored.json()["ok"] is True
        assert _reservation_rows(env) == []
        assert (directory / "music" / "song.mp3").read_bytes() == b"audio" * 100
