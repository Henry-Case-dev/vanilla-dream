"""Platform domains monitor: unified periodic/manual collector and separated states."""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import ssl
import stat
import subprocess
import sys
from pathlib import Path

import pytest

from app import dns_probes, dns_status
from app.platform import db, domains
from app.util import to_iso
from tests.test_platform_support import (
    create_admin,
    create_station,
    login,
    make_settings,
    platform_env,
)

DEPLOY = Path(__file__).resolve().parents[2] / "deploy"
VALID_EXPIRY = "2099-01-01T00:00:00Z"


def _origin_settings(tmp_path, **overrides):
    values = dict(
        dns_domain="radio.example.test",
        dns_ipv4="8.8.8.8",
        dns_resolvers=(),
        dns_parent_servers=(),
        dns_providers=(),
    )
    values.update(overrides)
    return make_settings(tmp_path, **values)


def _run_origin(settings, monkeypatch, *, page=None, api=None, addresses=None, fetch=None):
    calls = []
    page_result = page or (
        200, "text/html", b'<!doctype html><html><div id="root"></div></html>', VALID_EXPIRY
    )
    api_result = api or (
        200, "application/json", b'{"stations": []}', VALID_EXPIRY
    )

    async def fake_addresses(host, server, semaphore):
        if addresses is not None:
            return addresses(host, server)
        return {
            "A": {"status": "online", "addresses": [settings.dns_ipv4 or "8.8.8.8"]},
            "AAAA": {"status": "offline", "addresses": []},
        }

    async def fake_topology(settings_arg, now, semaphore, *, observations=None):
        return observations

    def fake_fetch(host, address, path, limit):
        calls.append((host, address, path, limit))
        if fetch is not None:
            return fetch(host, address, path, limit)
        if path == "/":
            return page_result
        if path == "/api/public/stations":
            return api_result
        raise AssertionError(f"unexpected platform probe path {path}")

    monkeypatch.setattr(dns_probes, "addresses", fake_addresses)
    monkeypatch.setattr(dns_probes, "topology", fake_topology)
    monkeypatch.setattr(dns_probes, "_fetch", fake_fetch)
    result = asyncio.run(
        domains._check_origin("https://radio.example.test", settings, asyncio.Semaphore(4))
    )
    return result, calls


def _stations_probe(stations, status=200, mime="application/json", body=None):
    if body is None:
        body = json.dumps({"stations": stations}).encode()
    return status, mime, body, VALID_EXPIRY


@pytest.mark.parametrize(
    "stations,expected",
    [
        ([], {"state": "no_stations", "stations_total": 0, "on_air": 0, "stopped": 0, "unavailable": 0}),
        ([{"desired": "stopped", "status": "off"}],
         {"state": "stopped", "stations_total": 1, "on_air": 0, "stopped": 1, "unavailable": 0}),
        ([{"desired": "playing", "status": "on_air"}],
         {"state": "on_air", "stations_total": 1, "on_air": 1, "stopped": 0, "unavailable": 0}),
        ([{"desired": "playing", "status": "error"}],
         {"state": "unavailable", "stations_total": 1, "on_air": 0, "stopped": 0, "unavailable": 1}),
        (
            [{"desired": "playing", "status": "on_air"}, {"desired": "playing", "status": "error"}],
            {"state": "degraded", "stations_total": 2, "on_air": 1, "stopped": 0, "unavailable": 1},
        ),
    ],
)
def test_origin_stays_online_for_every_broadcast_state(tmp_path, monkeypatch, stations, expected):
    settings = _origin_settings(tmp_path)
    result, calls = _run_origin(
        settings, monkeypatch, api=_stations_probe(stations)
    )
    assert result["status"] == "online"
    detail = result["detail"]
    assert detail["dns"]["status"] == "ok"
    assert detail["https"]["connection_status"] == "ok"
    assert detail["https"]["certificate_status"] == "valid"
    assert detail["page"] == {"status": "ok", "http_status": 200}
    assert detail["api"] == {"status": "ok", "http_status": 200}
    assert detail["broadcast"]["state"] == expected["state"]
    for field in ("stations_total", "on_air", "stopped", "unavailable"):
        assert detail["broadcast"][field] == expected[field]
    assert {path for _h, _a, path, _l in calls} == {"/", "/api/public/stations"}


def test_api_failure_is_not_a_certificate_or_https_failure(tmp_path, monkeypatch):
    settings = _origin_settings(tmp_path)
    result, _ = _run_origin(
        settings,
        monkeypatch,
        api=_stations_probe([], status=500, mime="text/html", body=b"error"),
    )
    assert result["status"] == "api_error"
    detail = result["detail"]
    assert detail["https"]["certificate_status"] == "valid"
    assert detail["https"]["connection_status"] == "ok"
    assert detail["https"]["error"] is None
    assert detail["https"]["http_status"] == 500
    assert detail["https"]["page_status"] == 200
    assert detail["page"] == {"status": "ok", "http_status": 200}
    assert detail["api"] == {"status": "http_error", "http_status": 500}
    assert detail["broadcast"]["state"] == "unknown"
    safe = dns_status._safe_detail(detail)
    assert safe["https"]["certificate_status"] == "valid"
    assert safe["api"] == {"status": "http_error", "http_status": 500}
    assert safe["page"] == {"status": "ok", "http_status": 200}

    invalid_payload, _ = _run_origin(
        settings,
        monkeypatch,
        api=(200, "application/json", b'{"stations": "not-a-list"}', VALID_EXPIRY),
    )
    assert invalid_payload["status"] == "api_error"
    assert invalid_payload["detail"]["api"] == {"status": "invalid", "http_status": 200}
    assert invalid_payload["detail"]["https"]["certificate_status"] == "valid"

    missing, _ = _run_origin(
        settings,
        monkeypatch,
        api=_stations_probe([], status=404, mime="text/html", body=b"not found"),
    )
    assert missing["status"] == "api_error"
    assert missing["detail"]["api"]["status"] == "http_error"
    assert missing["detail"]["https"]["certificate_status"] == "valid"


def test_page_failure_is_separate_from_api_and_certificate(tmp_path, monkeypatch):
    settings = _origin_settings(tmp_path)
    for status_code in (500, 503, 404):
        result, _ = _run_origin(
            settings,
            monkeypatch,
            page=(status_code, "text/html", b"<html>error</html>", VALID_EXPIRY),
        )
        assert result["status"] == "page_error"
        detail = result["detail"]
        assert detail["https"]["certificate_status"] == "valid"
        assert detail["https"]["connection_status"] == "ok"
        assert detail["page"] == {"status": "http_error", "http_status": status_code}
        assert detail["api"] == {"status": "ok", "http_status": 200}
        assert detail["https"]["page_status"] == status_code
        assert detail["https"]["http_status"] == 200

    wrong_page, _ = _run_origin(
        settings,
        monkeypatch,
        page=(200, "text/html", b"<html>no app root</html>", VALID_EXPIRY),
    )
    assert wrong_page["status"] == "page_error"
    assert wrong_page["detail"]["page"] == {"status": "invalid", "http_status": 200}
    assert wrong_page["detail"]["https"]["certificate_status"] == "valid"


def test_invalid_and_expired_certificates_are_https_errors(tmp_path, monkeypatch):
    settings = _origin_settings(tmp_path)

    def invalid_certificate(host, address, path, limit):
        raise ssl.SSLCertVerificationError("certificate verify failed")

    invalid, _ = _run_origin(settings, monkeypatch, fetch=invalid_certificate)
    assert invalid["status"] == "https_error"
    detail = invalid["detail"]
    assert detail["https"]["certificate_status"] == "invalid"
    assert detail["https"]["connection_status"] == "error"
    assert detail["https"]["error"] == "certificate_invalid"
    assert detail["page"]["status"] == "unavailable"
    assert detail["api"]["status"] == "unavailable"
    assert detail["broadcast"]["state"] == "unknown"

    # The fake server returns a response with an expired certificate.
    expired_result, _ = _run_origin(
        settings,
        monkeypatch,
        page=(200, "text/html", b'<div id="root"></div>', "2000-01-01T00:00:00Z"),
        api=(200, "application/json", b'{"stations": []}', "2000-01-01T00:00:00Z"),
    )
    assert expired_result["status"] == "https_error"
    assert expired_result["detail"]["https"]["certificate_status"] == "expired"
    assert expired_result["detail"]["https"]["error"] == "certificate_expired"
    assert expired_result["detail"]["https"]["certificate_status"] != "valid"


def test_connection_error_and_timeout_are_https_errors_without_certificate_invalid(
    tmp_path, monkeypatch
):
    settings = _origin_settings(tmp_path)

    def timed_out(host, address, path, limit):
        raise TimeoutError("timed out")

    timeout_result, _ = _run_origin(settings, monkeypatch, fetch=timed_out)
    assert timeout_result["status"] == "https_error"
    detail = timeout_result["detail"]
    assert detail["https"]["connection_status"] == "timeout"
    assert detail["https"]["error"] == "connection_timeout"
    assert detail["https"]["certificate_status"] == "unknown"
    assert detail["https"]["certificate_status"] not in {"invalid", "expired"}

    def connection_failed(host, address, path, limit):
        raise ConnectionResetError("reset")

    failed, _ = _run_origin(settings, monkeypatch, fetch=connection_failed)
    assert failed["status"] == "https_error"
    detail = failed["detail"]
    assert detail["https"]["connection_status"] == "error"
    assert detail["https"]["error"] == "connection_failed"
    assert detail["https"]["certificate_status"] == "unknown"


def test_dns_states_mismatch_unconfigured_and_optional_aaaa(tmp_path, monkeypatch):
    unconfigured = _origin_settings(tmp_path, dns_ipv4="")
    result, calls = _run_origin(unconfigured, monkeypatch)
    assert result["status"] == "unknown"
    assert result["detail"]["dns"]["status"] == "unconfigured"
    assert result["detail"]["https"]["connection_status"] == "unknown"
    assert result["detail"]["page"]["status"] == "unknown"
    assert result["detail"]["api"]["status"] == "unknown"
    assert calls == []

    settings = _origin_settings(tmp_path)

    def wrong(_host, _server):
        return {
            "A": {"status": "online", "addresses": ["9.9.9.9"]},
            "AAAA": {"status": "online", "addresses": []},
        }

    mismatch, calls = _run_origin(settings, monkeypatch, addresses=wrong)
    assert mismatch["status"] == "dns_error"
    assert mismatch["detail"]["dns"] == {
        "status": "mismatch",
        "mismatch": True,
        "expected_ipv4": "8.8.8.8",
    }
    assert calls == []

    observer_settings = _origin_settings(tmp_path, dns_resolvers=("1.1.1.1",))

    def optional_aaaa(host, server):
        if server is None:
            return {
                "A": {"status": "online", "addresses": ["8.8.8.8"]},
                "AAAA": {"status": "offline", "addresses": []},
            }
        return {
            "server": server,
            "A": {"status": "online", "addresses": ["8.8.8.8"]},
            "AAAA": {"status": "online", "addresses": ["2001:db8::8"]},
        }

    same, _ = _run_origin(observer_settings, monkeypatch, addresses=optional_aaaa)
    assert same["status"] == "online"
    assert same["detail"]["dns"]["status"] == "ok"
    assert same["detail"]["AAAA"]["status"] == "offline"
    assert same["detail"]["observers"][0]["AAAA"]["status"] == "online"

    def diverging_a(host, server):
        answer = optional_aaaa(host, server)
        if server is not None:
            answer["A"] = {"status": "online", "addresses": ["8.8.4.4"]}
        return answer

    degraded, _ = _run_origin(observer_settings, monkeypatch, addresses=diverging_a)
    assert degraded["status"] == "degraded"
    assert degraded["detail"]["dns"]["status"] == "mismatch"
    assert degraded["detail"]["dns"]["mismatch"] is True

    def extra_a(host, server):
        return {
            "A": {"status": "online", "addresses": ["8.8.8.8", "8.8.4.4"]},
            "AAAA": {"status": "offline", "addresses": []},
        }

    extra, _ = _run_origin(settings, monkeypatch, addresses=extra_a)
    assert extra["status"] == "degraded"
    assert extra["detail"]["dns"]["status"] == "mismatch"
    assert extra["detail"]["page"]["status"] == "ok"


def test_manual_and_periodic_checks_use_one_collector_and_refresh_snapshot(
    tmp_path, monkeypatch
):
    with platform_env(
        tmp_path,
        dns_domain="radio.example.test",
        dns_ipv4="8.8.8.8",
        dns_resolvers=(),
        dns_parent_servers=(),
        dns_providers=(),
    ) as env:
        fetched = []

        async def fake_addresses(host, server, semaphore):
            return {
                "A": {"status": "online", "addresses": ["8.8.8.8"]},
                "AAAA": {"status": "offline", "addresses": []},
            }

        async def fake_topology(settings, now, semaphore, *, observations=None):
            return observations

        def fake_fetch(host, address, path, limit):
            fetched.append(path)
            expiry = "2027-12-01T00:00:00Z"
            if path == "/":
                return 200, "text/html", b'<html><div id="root"></div></html>', expiry
            if path == "/api/public/stations":
                return 200, "application/json", b'{"stations": []}', expiry
            raise AssertionError(f"unexpected platform probe path {path}")

        monkeypatch.setattr(dns_probes, "addresses", fake_addresses)
        monkeypatch.setattr(dns_probes, "topology", fake_topology)
        monkeypatch.setattr(dns_probes, "_fetch", fake_fetch)

        first_stamp = to_iso(env.clock.now())
        checked = env.client.post(
            "/api/platform/domains/check", headers=env.owner_headers
        )
        assert checked.status_code == 200, checked.text
        first = checked.json()
        assert first["origins"][0]["checked_at"] == first_stamp
        assert first["origins"][0]["last_success_at"] == first_stamp
        assert first["origins"][0]["status"] == "online"
        assert first["origins"][0]["detail"]["broadcast"]["state"] == "no_stations"
        assert set(fetched) == {"/", "/api/public/stations"}
        first_count = len(fetched)

        # Manual GET and a repeated fresh collect reuse the snapshot without probes.
        again = env.client.get("/api/platform/domains").json()
        assert again["origins"][0]["checked_at"] == first_stamp
        env.clock.advance(10)
        fresh_check = env.client.post(
            "/api/platform/domains/check", headers=env.owner_headers
        )
        assert fresh_check.status_code == 200
        assert fresh_check.json()["origins"][0]["checked_at"] == first_stamp
        assert len(fetched) == first_count

        # Two periodic collector cycles after the minimum interval update the snapshot.
        for seconds in (31, 31):
            env.clock.advance(seconds)
            asyncio.run(domains.collect(env.settings, env.clock.now()))
            snapshot = env.client.get("/api/platform/domains").json()
            assert snapshot["origins"][0]["checked_at"] == to_iso(env.clock.now())
            assert snapshot["origins"][0]["status"] == "online"
            assert len(fetched) > first_count
            first_count = len(fetched)
        assert env.client.get("/api/platform/domains").json()["origins"][0][
            "last_success_at"
        ] == to_iso(env.clock.now())


def test_periodic_cli_module_runs_in_isolated_tmp_platform_env(tmp_path):
    settings = _origin_settings(tmp_path)
    settings.ensure_directories()
    db.init_db(settings)
    site_dir = tmp_path / "site"
    site_dir.mkdir()
    (site_dir / "sitecustomize.py").write_text(
        "from app import dns_probes\n"
        "async def _addresses(host, server, semaphore):\n"
        "    return {'A': {'status': 'online', 'addresses': ['8.8.8.8']},\n"
        "            'AAAA': {'status': 'offline', 'addresses': []}}\n"
        "async def _topology(settings, now, semaphore, *, observations=None):\n"
        "    return observations\n"
        "def _fetch(host, address, path, limit):\n"
        "    if path not in ('/', '/api/public/stations'):\n"
        "        raise AssertionError('legacy path: ' + path)\n"
        "    expiry = '2099-01-01T00:00:00Z'\n"
        "    if path == '/':\n"
        "        return 200, 'text/html', b'<html><div id=\"root\"></div></html>', expiry\n"
        "    return 200, 'application/json', b'{\"stations\": []}', expiry\n"
        "dns_probes.addresses = _addresses\n"
        "dns_probes.topology = _topology\n"
        "dns_probes._fetch = _fetch\n",
        encoding="utf-8",
    )
    env = os.environ.copy()
    env.update(
        {
            "PYTHONPATH": f"{site_dir}:{DEPLOY.parent / 'backend'}",
            "VD_PLATFORM_DB": str(settings.db_path),
            "VD_PLATFORM_DATA_DIR": str(settings.data_dir),
            "VD_PLATFORM_BACKUPS_DIR": str(settings.backups_dir),
            "VD_PUBLIC_BASE_URL": "https://radio.example.test",
            "VD_PUBLIC_ORIGINS": (
                "https://radio.example.test,https://reserve.example.test"
            ),
            "VD_DNS_DOMAIN": "radio.example.test",
            "VD_DNS_IPV4": "8.8.8.8",
            "VD_DNS_RESOLVERS": "",
            "VD_DNS_PARENT_SERVERS": "[]",
            "VD_DNS_PROVIDERS": "[]",
            "VD_DNS_REGISTRATION_FILE": str(tmp_path / "registration.json"),
        }
    )
    result = subprocess.run(
        [sys.executable, "-B", "-m", "app.platform.dns_monitor"],
        cwd=DEPLOY.parent / "backend",
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 0, (result.stdout, result.stderr)
    snapshot_path = tmp_path / "dns-observations.json"
    assert snapshot_path.is_file()
    assert stat.S_IMODE(snapshot_path.stat().st_mode) == 0o600
    assert stat.S_IMODE((tmp_path / "dns-observations.lock").stat().st_mode) == 0o600
    snapshot = json.loads(snapshot_path.read_text(encoding="utf-8"))
    origin = snapshot["origins"]["https://radio.example.test"]
    assert origin["status"] == "online"
    assert origin["detail"]["dns"]["status"] == "ok"
    assert origin["detail"]["https"]["connection_status"] == "ok"
    assert origin["detail"]["page"]["status"] == "ok"
    assert origin["detail"]["api"]["status"] == "ok"
    assert origin["detail"]["broadcast"]["state"] == "no_stations"


def test_platform_collect_forces_legacy_snapshot_and_lock_to_0600(tmp_path, monkeypatch):
    with platform_env(
        tmp_path,
        dns_domain="radio.example.test",
        dns_ipv4="8.8.8.8",
        dns_resolvers=(),
        dns_parent_servers=(),
        dns_providers=(),
    ) as env:
        async def fake_addresses(host, server, semaphore):
            return {
                "A": {"status": "online", "addresses": ["8.8.8.8"]},
                "AAAA": {"status": "offline", "addresses": []},
            }

        async def fake_topology(settings, now, semaphore, *, observations=None):
            return observations

        def fake_fetch(host, address, path, limit):
            expiry = "2099-01-01T00:00:00Z"
            if path == "/":
                return 200, "text/html", b'<html><div id="root"></div></html>', expiry
            if path == "/api/public/stations":
                return 200, "application/json", b'{"stations": []}', expiry
            raise AssertionError(f"unexpected platform probe path {path}")

        monkeypatch.setattr(dns_probes, "addresses", fake_addresses)
        monkeypatch.setattr(dns_probes, "topology", fake_topology)
        monkeypatch.setattr(dns_probes, "_fetch", fake_fetch)

        snapshot_path = env.settings.db_path.parent / "dns-observations.json"
        lock_path = snapshot_path.with_suffix(".lock")
        snapshot_path.write_text("{}", encoding="utf-8")
        lock_path.write_text("", encoding="ascii")
        os.chmod(snapshot_path, 0o644)
        os.chmod(lock_path, 0o644)

        asyncio.run(domains.collect(env.settings, env.clock.now()))

        assert snapshot_path.is_file() and not snapshot_path.is_symlink()
        assert stat.S_IMODE(snapshot_path.stat().st_mode) == 0o600
        assert stat.S_IMODE(lock_path.stat().st_mode) == 0o600

        # A symlinked snapshot path is refused and its target is not touched.
        target = tmp_path / "outside.json"
        target.write_text("keep", encoding="utf-8")
        snapshot_path.unlink()
        snapshot_path.symlink_to(target)
        with pytest.raises(OSError):
            asyncio.run(domains.collect(env.settings, env.clock.now()))
        assert target.read_text(encoding="utf-8") == "keep"


def _write_snapshot(settings, stamp, status="online", detail=None):
    origin = "https://reserve.example.test"
    path = settings.db_path.parent / "dns-observations.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(
            {
                "profile": dns_status._profile(settings),
                "checked_at": stamp,
                "origins": {
                    origin: {
                        "status": status,
                        "checked_at": stamp,
                        "last_success_at": stamp,
                        "detail": detail or {},
                    }
                },
                "hidden_primary": {"status": "unknown", "serial": None, "checked_at": None},
                "providers": [],
                "delegation": {
                    "status": "unknown",
                    "ns": [],
                    "ds_present": None,
                    "checked_at": None,
                },
            }
        ),
        encoding="utf-8",
    )
    return origin


def test_primary_verified_requires_online_tls_page_and_api(tmp_path):
    from datetime import datetime, timedelta, timezone

    now = datetime(2026, 12, 15, 12, 0, tzinfo=timezone.utc)
    settings = _origin_settings(tmp_path)
    stamp = to_iso(now)
    healthy = {
        "A": {"status": "online", "addresses": ["8.8.8.8"]},
        "AAAA": {"status": "offline", "addresses": []},
        "dns": {"status": "ok", "mismatch": False, "expected_ipv4": "8.8.8.8"},
        "https": {
            "http_status": 200,
            "page_status": 200,
            "connection_status": "ok",
            "certificate_status": "valid",
            "certificate_expires_at": "2099-01-01T00:00:00Z",
            "error": None,
        },
        "page": {"status": "ok", "http_status": 200},
        "api": {"status": "ok", "http_status": 200},
        "broadcast": {
            "state": "no_stations",
            "stations_total": 0,
            "on_air": 0,
            "stopped": 0,
            "unavailable": 0,
            "unknown": 0,
            "desired": None,
            "status": None,
            "stream_ok": None,
        },
    }
    origin = _write_snapshot(settings, stamp, detail=healthy)
    assert dns_status.primary_verified(settings, origin, now) is True

    # API/page/DNS/connection/certificate faults are never eligible even if
    # the overall status was forged as online.
    mutations = [
        ("api", {"status": "http_error", "http_status": 500}),
        ("page", {"status": "http_error", "http_status": 503}),
        ("dns", {"status": "mismatch", "mismatch": True, "expected_ipv4": "8.8.8.8"}),
    ]
    for field, value in mutations:
        detail = json.loads(json.dumps(healthy))
        detail[field] = value
        _write_snapshot(settings, stamp, detail=detail)
        assert dns_status.primary_verified(settings, origin, now) is False, field
    for field, value in (
        ("connection_status", "error"),
        ("certificate_status", "invalid"),
        ("certificate_status", "expired"),
        ("error", "connection_failed"),
    ):
        detail = json.loads(json.dumps(healthy))
        detail["https"][field] = value
        _write_snapshot(settings, stamp, detail=detail)
        assert dns_status.primary_verified(settings, origin, now) is False, field

    _write_snapshot(settings, stamp, status="api_error", detail=healthy)
    assert dns_status.primary_verified(settings, origin, now) is False
    _write_snapshot(settings, to_iso(now - timedelta(minutes=20)), detail=healthy)
    assert dns_status.primary_verified(settings, origin, now) is False

    # Missing or legacy partial check fields fail closed even when the
    # top-level status/codes/certificate look healthy.
    legacy_partial = {
        "A": {"status": "online", "addresses": ["8.8.8.8"]},
        "https": {
            "http_status": 200,
            "page_status": 200,
            "certificate_status": "valid",
            "certificate_expires_at": "2099-01-01T00:00:00Z",
        },
    }
    _write_snapshot(settings, stamp, detail=legacy_partial)
    assert dns_status.primary_verified(settings, origin, now) is False
    for field in ("dns", "page", "api"):
        detail = json.loads(json.dumps(healthy))
        detail.pop(field)
        _write_snapshot(settings, stamp, detail=detail)
        assert dns_status.primary_verified(settings, origin, now) is False, field
    for field in (
        "connection_status",
        "certificate_status",
        "certificate_expires_at",
        "error",
    ):
        detail = json.loads(json.dumps(healthy))
        detail["https"].pop(field)
        _write_snapshot(settings, stamp, detail=detail)
        assert dns_status.primary_verified(settings, origin, now) is False, field
    detail = json.loads(json.dumps(healthy))
    detail["dns"] = {"status": "ok", "mismatch": False}
    _write_snapshot(settings, stamp, detail=detail)
    assert dns_status.primary_verified(settings, origin, now) is False
    # A healthy-looking DNS snapshot without an explicit boolean mismatch flag
    # (or with a non-boolean value) is legacy/partial and must fail closed.
    for invalid_mismatch in (None, "false", 0, 1, True):
        detail = json.loads(json.dumps(healthy))
        if invalid_mismatch is True:
            detail["dns"]["mismatch"] = True
        elif invalid_mismatch is None:
            detail["dns"].pop("mismatch")
        else:
            detail["dns"]["mismatch"] = invalid_mismatch
        _write_snapshot(settings, stamp, detail=detail)
        assert (
            dns_status.primary_verified(settings, origin, now) is False
        ), invalid_mismatch
    for field in ("page", "api"):
        detail = json.loads(json.dumps(healthy))
        detail[field] = {"status": "ok"}
        _write_snapshot(settings, stamp, detail=detail)
        assert dns_status.primary_verified(settings, origin, now) is False, field
    detail = json.loads(json.dumps(healthy))
    detail["https"]["certificate_expires_at"] = "2000-01-01T00:00:00Z"
    _write_snapshot(settings, stamp, detail=detail)
    assert dns_status.primary_verified(settings, origin, now) is False
    detail = json.loads(json.dumps(healthy))
    detail["https"]["error"] = "raw invalid error"
    _write_snapshot(settings, stamp, detail=detail)
    assert dns_status.primary_verified(settings, origin, now) is False

    # Snapshot sanitization preserves the separate fields and rejects unsafe values.
    safe = dns_status._safe_detail(
        {
            **healthy,
            "dns": {"status": "forged", "mismatch": "yes", "expected_ipv4": "not-an-ip"},
            "page": {"status": "forged", "http_status": 999},
            "api": {"status": "invalid", "http_status": 500},
            "https": {**healthy["https"], "connection_status": "forged", "error": "raw text"},
            "broadcast": {
                **healthy["broadcast"],
                "state": "forged",
                "stations_total": -1,
                "on_air": "1",
            },
        }
    )
    assert safe["dns"] == {"status": "unknown", "mismatch": None, "expected_ipv4": None}
    for raw_dns in ({}, {"status": "ok"}, {"mismatch": None}, {"mismatch": "false"}, {"mismatch": 0}):
        assert dns_status._safe_detail({"dns": raw_dns})["dns"]["mismatch"] is None
    assert dns_status._safe_detail({"dns": {"mismatch": True}})["dns"]["mismatch"] is True
    assert dns_status._safe_detail({"dns": {"mismatch": False}})["dns"]["mismatch"] is False
    assert safe["page"] == {"status": "unknown", "http_status": None}
    assert safe["api"] == {"status": "invalid", "http_status": 500}
    assert safe["https"]["connection_status"] == "unknown"
    assert safe["https"]["error"] is None
    assert safe["broadcast"]["state"] == "unknown"
    assert safe["broadcast"]["stations_total"] == 0
    assert safe["broadcast"]["on_air"] == 0


def test_snapshot_keeps_api_and_page_error_statuses(tmp_path):
    from datetime import datetime, timezone

    settings = _origin_settings(tmp_path)
    now = datetime(2026, 12, 15, 12, 0, tzinfo=timezone.utc)
    stamp = to_iso(now)
    detail = {
        "A": {"status": "online", "addresses": ["8.8.8.8"]},
        "https": {
            "http_status": 500,
            "page_status": 200,
            "connection_status": "ok",
            "certificate_status": "valid",
            "certificate_expires_at": "2099-01-01T00:00:00Z",
            "error": None,
        },
        "page": {"status": "ok", "http_status": 200},
        "api": {"status": "http_error", "http_status": 500},
        "broadcast": {"state": "unknown"},
    }
    origin = _write_snapshot(settings, stamp, status="api_error", detail=detail)
    entries = [
        {"id": "reserve.example.test", "label": "reserve.example.test",
         "origin": origin, "primary": True}
    ]
    snapshot = dns_status.snapshot(settings, entries, now)
    observed = snapshot["origins"][0]
    assert observed["status"] == "api_error"
    assert observed["detail"]["api"] == {"status": "http_error", "http_status": 500}
    assert observed["detail"]["https"]["certificate_status"] == "valid"

    stale = dns_status.snapshot(
        settings, entries, datetime.fromtimestamp(now.timestamp() + 3600, tz=timezone.utc)
    )["origins"][0]
    assert stale["status"] == "stale"


def test_platform_primary_change_requires_verified_origin_when_monitoring_enabled(
    tmp_path, monkeypatch
):
    with platform_env(
        tmp_path,
        dns_domain="radio.example.test",
        dns_ipv4="8.8.8.8",
        dns_resolvers=(),
        dns_parent_servers=(),
        dns_providers=(),
    ) as env:
        target = "https://reserve.example.test"
        denied = env.client.put(
            "/api/platform/domains/primary",
            headers=env.owner_headers,
            json={"primary_url": target},
        )
        assert denied.status_code == 409
        assert denied.json()["detail"]["code"] == "primary_not_verified"

        detail = {
            "A": {"status": "online", "addresses": ["8.8.8.8"]},
            "dns": {"status": "ok", "mismatch": False, "expected_ipv4": "8.8.8.8"},
            "https": {
                "http_status": 200,
                "page_status": 200,
                "connection_status": "ok",
                "certificate_status": "valid",
                "certificate_expires_at": "2099-01-01T00:00:00Z",
                "error": None,
            },
            "page": {"status": "ok", "http_status": 200},
            "api": {"status": "ok", "http_status": 200},
        }
        _write_snapshot(env.settings, to_iso(env.clock.now()), detail=detail)
        # A fresh verified observation allows the owner to switch primary.
        path = env.settings.db_path.parent / "dns-observations.json"
        snapshot = json.loads(path.read_text(encoding="utf-8"))
        assert "https://reserve.example.test" in snapshot["origins"]
        allowed = env.client.put(
            "/api/platform/domains/primary",
            headers=env.owner_headers,
            json={"primary_url": target},
        )
        assert allowed.status_code == 200, allowed.text
        assert allowed.json()["primary_url"] == target


def test_service_unit_timer_and_deploy_wiring_use_platform_monitor():
    service = (
        DEPLOY / "systemd" / "vanilla-dream-radio-dns-monitor.service"
    ).read_text(encoding="utf-8")
    assert "ExecStart=/opt/vanilla-dream-radio/venv/bin/python -B -m app.platform.dns_monitor" in service
    assert "app.dns_status" not in service
    assert "User=vdradio" in service and "Group=vdradio" in service
    assert "Type=oneshot" in service
    assert "EnvironmentFile=/etc/vanilla-dream-radio/env" in service
    assert "WorkingDirectory=/opt/vanilla-dream-radio/current/backend" in service
    assert "ProtectSystem=strict" in service
    assert "ReadWritePaths=/var/lib/vanilla-dream-radio" in service
    assert "NoNewPrivileges=yes" in service
    assert "UMask=0077" in service
    timer = (
        DEPLOY / "systemd" / "vanilla-dream-radio-dns-monitor.timer"
    ).read_text(encoding="utf-8")
    assert "OnCalendar=*-*-* *:00/5:00" in timer
    assert "Persistent=true" in timer
    assert "WantedBy=timers.target" in timer
    timers = (DEPLOY / "dns" / "timers.sh").read_text(encoding="utf-8")
    assert "DNS_UNITS=(dns-monitor.service dns-monitor.timer dnshe-renew.service dnshe-renew.timer)" in timers
    assert "DNS_TIMERS=(vanilla-dream-radio-dns-monitor.timer)" in timers
    assert "activate_dns_timers" in timers and "restore_dns_timers" in timers
    install = (DEPLOY / "install.sh").read_text(encoding="utf-8")
    update = (DEPLOY / "update.sh").read_text(encoding="utf-8")
    for text in (install, update):
        assert "copy_dns_units" in text
        assert "activate_dns_timers" in text
        assert "systemctl daemon-reload" in text
    assert 'for unit in "${DNS_UNITS[@]}"' in update
    assert "restore_config || restore_errors=1" in update
    assert "restore_dns_timers" in update
    monitor_module = DEPLOY.parent / "backend" / "app" / "platform" / "dns_monitor.py"
    assert monitor_module.is_file()
    assert "domains.collect" in monitor_module.read_text(encoding="utf-8")


def test_dns_timers_copy_units_and_activate_monitor_timer(tmp_path):
    bash = shutil.which("bash")
    if bash is None:
        pytest.skip("bash is not available")
    program = r'''set -euo pipefail
. "$1/dns/timers.sh"
src="$2/src"
dst="$2/dst"
system="$1/systemd"
mkdir -p "$src" "$dst"
for unit in "${DNS_UNITS[@]}"; do
  cp "$system/vanilla-dream-radio-$unit" "$src/"
done
install() {
  local mode=0644
  while [[ $# -gt 2 ]]; do
    case "$1" in
      -m) mode="$2"; shift 2 ;;
      -o|-g) shift 2 ;;
      *) return 1 ;;
    esac
  done
  cp "$1" "$2"
  chmod "$mode" "$2"
}
copy_dns_units "$src" "$dst"
systemctl() {
  case "$1" in
    is-enabled) test -f "$3.enabled" ;;
    is-active) test -f "$3.active" ;;
    enable) touch "$2.enabled"; echo "enable $2" >> calls ;;
    start) touch "$2.active"; echo "start $2" >> calls ;;
    *) return 1 ;;
  esac
}
activate_dns_timers
grep -q 'app.platform.dns_monitor' "$dst/vanilla-dream-radio-dns-monitor.service"
test ! -e "$dst/vanilla-dream-radio-dns-primary.service"
'''
    result = subprocess.run(
        [bash, "-s", "--", DEPLOY, tmp_path],
        input=program,
        cwd=tmp_path,
        text=True,
        capture_output=True,
        timeout=20,
    )
    assert result.returncode == 0, result.stderr
    assert (tmp_path / "dst" / "vanilla-dream-radio-dns-monitor.service").is_file()
    assert (tmp_path / "dst" / "vanilla-dream-radio-dns-monitor.timer").is_file()
    assert (tmp_path / "dst" / "vanilla-dream-radio-dnshe-renew.service").is_file()
    assert (tmp_path / "vanilla-dream-radio-dns-monitor.timer.enabled").is_file()
    assert (tmp_path / "vanilla-dream-radio-dns-monitor.timer.active").is_file()
    calls = (tmp_path / "calls").read_text(encoding="utf-8").splitlines()
    assert calls == [
        "enable vanilla-dream-radio-dns-monitor.timer",
        "start vanilla-dream-radio-dns-monitor.timer",
    ]


def test_existing_acl_owner_only_contract_for_domains(tmp_path):
    with platform_env(tmp_path) as env:
        assert env.client.get(
            "/api/platform/domains", headers=env.owner_headers
        ).status_code == 200
        create_admin(env, "plainadmin", "plain-pass-1")
        csrf = login(env, "plainadmin", "plain-pass-1")
        headers = {"X-CSRF-Token": csrf}
        assert env.client.get("/api/platform/domains", headers=headers).status_code == 403
        assert env.client.post(
            "/api/platform/domains/check", headers=headers
        ).status_code == 403


def test_hidden_station_counts_in_owner_summary_but_not_public_catalog(
    tmp_path, monkeypatch
):
    with platform_env(
        tmp_path,
        dns_domain="radio.example.test",
        dns_ipv4="8.8.8.8",
        dns_resolvers=(),
        dns_parent_servers=(),
        dns_providers=(),
    ) as env:
        live = create_station(
            env, name="Hidden Live", slug="hidden-live", icon="Orbit", color="#B9A5E8"
        )["station"]
        stopped = create_station(
            env, name="Hidden Stopped", slug="hidden-stop", icon="Star", color="#93D18D"
        )["station"]
        conn = db.open_db(env.settings)
        try:
            conn.execute("UPDATE stations SET visible = 0 WHERE id IN (?, ?)", (live["id"], stopped["id"]))
            conn.commit()
        finally:
            conn.close()

        # Hidden stations are absent from the public catalog but still directly
        # reachable, which must remain unchanged by the owner summary fix.
        assert env.client.get("/api/public/stations").json() == {"stations": []}
        assert (
            env.client.get(f"/api/public/stations/{live['slug']}").status_code == 200
        )

        calls = []
        expiry = "2099-01-01T00:00:00Z"

        async def fake_addresses(host, server, semaphore):
            return {
                "A": {"status": "online", "addresses": ["8.8.8.8"]},
                "AAAA": {"status": "offline", "addresses": []},
            }

        async def fake_topology(settings, now, semaphore, *, observations=None):
            return observations

        def fake_fetch(host, address, path, limit):
            calls.append(path)
            if path == "/":
                return 200, "text/html", b'<div id="root"></div>', expiry
            if path == "/api/public/stations":
                return 200, "application/json", b'{"stations": []}', expiry
            if path == "/api/public/stations/hidden-live/now-playing":
                payload = {"station": {"desired": "playing", "status": "on_air"}}
                return 200, "application/json", json.dumps(payload).encode(), expiry
            if path == "/api/public/stations/hidden-stop/now-playing":
                payload = {"station": {"desired": "stopped", "status": "off"}}
                return 200, "application/json", json.dumps(payload).encode(), expiry
            if path == "/hidden-live/radio.mp3":
                return 200, "audio/mpeg", b"\xff\xfb\x90\x00" + b"\x00" * 64, expiry
            raise AssertionError(f"unexpected platform probe path {path}")

        monkeypatch.setattr(dns_probes, "addresses", fake_addresses)
        monkeypatch.setattr(dns_probes, "topology", fake_topology)
        monkeypatch.setattr(dns_probes, "_fetch", fake_fetch)

        checked = env.client.post(
            "/api/platform/domains/check", headers=env.owner_headers
        )
        assert checked.status_code == 200, checked.text
        for origin in checked.json()["origins"]:
            assert origin["status"] == "online"
            broadcast = origin["detail"]["broadcast"]
            assert broadcast["stations_total"] == 2
            assert broadcast["on_air"] == 1
            assert broadcast["stopped"] == 1
            assert broadcast["state"] == "on_air"
            assert broadcast["stream_ok"] is True
            assert broadcast["streams"] == {
                "checked": 1,
                "ok": 1,
                "failed": 0,
                "unavailable": 0,
                "not_checked": 1,
            }
            by_slug = {item["slug"]: item for item in broadcast["stations"]}
            assert by_slug["hidden-live"]["visible"] is False
            assert by_slug["hidden-live"]["stream_status"] == "ok"
            assert by_slug["hidden-stop"]["stream_status"] == "not_checked"
            assert by_slug["hidden-stop"]["stream_ok"] is None
        assert "/hidden-live/radio.mp3" in calls
        assert "/hidden-stop/radio.mp3" not in calls
        # Snapshot sanitization keeps the new structured fields.
        again = env.client.get(
            "/api/platform/domains", headers=env.owner_headers
        ).json()
        again_broadcast = again["origins"][0]["detail"]["broadcast"]
        assert again_broadcast["stream_ok"] is True
        assert len(again_broadcast["stations"]) == 2


def test_stream_probe_distinguishes_ok_failed_unavailable_and_stopped(
    tmp_path, monkeypatch
):
    settings = _origin_settings(tmp_path)
    catalog = _stations_probe(
        [
            {
                "slug": "live",
                "visible": True,
                "desired": "playing",
                "status": "on_air",
            }
        ]
    )

    def fetch_ok(host, address, path, limit):
        if path == "/":
            return 200, "text/html", b'<div id="root"></div>', VALID_EXPIRY
        if path == "/api/public/stations":
            return catalog
        if path == "/live/radio.mp3":
            assert limit <= 8192
            return 200, "audio/mpeg", b"\xff\xfb\x90\x00" + b"\x00" * 32, VALID_EXPIRY
        raise AssertionError(path)

    ok, calls = _run_origin(settings, monkeypatch, api=catalog, fetch=fetch_ok)
    assert ok["status"] == "online"
    assert ok["detail"]["broadcast"]["state"] == "on_air"
    assert ok["detail"]["broadcast"]["stream_ok"] is True
    assert ok["detail"]["broadcast"]["streams"]["ok"] == 1
    assert ok["detail"]["broadcast"]["stations"][0]["stream_status"] == "ok"
    assert "/live/radio.mp3" in {path for _h, _a, path, _l in calls}

    def fetch_failed(host, address, path, limit):
        if path == "/":
            return 200, "text/html", b'<div id="root"></div>', VALID_EXPIRY
        if path == "/api/public/stations":
            return catalog
        if path == "/live/radio.mp3":
            return 503, "text/html", b"not on air", VALID_EXPIRY
        raise AssertionError(path)

    failed, _ = _run_origin(settings, monkeypatch, api=catalog, fetch=fetch_failed)
    assert failed["status"] == "online"
    assert failed["detail"]["broadcast"]["stream_ok"] is False
    assert failed["detail"]["broadcast"]["state"] == "unavailable"
    assert failed["detail"]["broadcast"]["streams"]["failed"] == 1
    assert failed["detail"]["broadcast"]["stations"][0]["stream_ok"] is False

    def fetch_unavailable(host, address, path, limit):
        if path == "/":
            return 200, "text/html", b'<div id="root"></div>', VALID_EXPIRY
        if path == "/api/public/stations":
            return catalog
        if path == "/live/radio.mp3":
            raise TimeoutError("stream probe timeout")
        raise AssertionError(path)

    unavailable, _ = _run_origin(
        settings, monkeypatch, api=catalog, fetch=fetch_unavailable
    )
    assert unavailable["status"] == "online"
    assert unavailable["detail"]["broadcast"]["stream_ok"] is None
    assert unavailable["detail"]["broadcast"]["state"] == "unavailable"
    assert unavailable["detail"]["broadcast"]["streams"]["unavailable"] == 1
    assert unavailable["detail"]["broadcast"]["stations"][0]["stream_ok"] is None
    assert (
        unavailable["detail"]["broadcast"]["stations"][0]["stream_status"]
        == "unavailable"
    )

    stopped_catalog = _stations_probe(
        [
            {"slug": "rest", "desired": "stopped", "status": "off"},
            {"slug": "broken", "desired": "playing", "status": "error"},
        ]
    )
    stopped, calls = _run_origin(
        settings,
        monkeypatch,
        api=stopped_catalog,
        fetch=lambda host, address, path, limit: (
            (200, "text/html", b'<div id="root"></div>', VALID_EXPIRY)
            if path == "/"
            else stopped_catalog
            if path == "/api/public/stations"
            else (_ for _ in ()).throw(AssertionError(path))
        ),
    )
    assert stopped["status"] == "online"
    broadcast = stopped["detail"]["broadcast"]
    assert broadcast["state"] == "degraded"
    assert broadcast["stream_ok"] is None
    assert broadcast["streams"]["not_checked"] == 2
    assert broadcast["streams"]["checked"] == 0
    assert {item["stream_status"] for item in broadcast["stations"]} == {
        "not_checked"
    }
    assert {path for _h, _a, path, _l in calls} == {"/", "/api/public/stations"}


def test_domain_broadcast_sanitizer_rejects_forged_stream_fields():
    safe = dns_status._safe_detail(
        {
            "broadcast": {
                "state": "on_air",
                "stream_ok": True,
                "streams": {
                    "checked": -5,
                    "ok": "3",
                    "failed": 2,
                    "unavailable": True,
                },
                "stations": [
                    {
                        "slug": "../bad",
                        "visible": "yes",
                        "desired": "forged",
                        "status": "forged",
                        "stream_ok": "true",
                        "stream_status": "forged",
                    },
                    {
                        "slug": "valid-slug",
                        "visible": False,
                        "desired": "playing",
                        "status": "on_air",
                        "stream_ok": True,
                        "stream_status": "ok",
                    },
                ],
            }
        }
    )
    broadcast = safe["broadcast"]
    assert broadcast["streams"] == {
        "checked": 0,
        "ok": 0,
        "failed": 2,
        "unavailable": 0,
        "not_checked": 0,
    }
    assert broadcast["stations"][0] == {
        "slug": None,
        "visible": False,
        "desired": None,
        "status": None,
        "stream_ok": None,
        "stream_status": "not_checked",
    }
    assert broadcast["stations"][1] == {
        "slug": "valid-slug",
        "visible": False,
        "desired": "playing",
        "status": "on_air",
        "stream_ok": True,
        "stream_status": "ok",
    }
