"""Focused regression tests for trusted radio origins and DNS DTO freshness."""

from __future__ import annotations

import asyncio
import json
from datetime import timedelta

import pytest

from app import api_admin, db, dns_probes, dns_status, dnshe
from app.config import Settings
from app.public_origins import (
    DEFAULT_PUBLIC_ORIGINS,
    configured_origins,
    normalize_origin,
    origin_entries,
)
from app.util import to_iso


def test_origin_normalization_and_allowlist_reject_url_components(settings):
    assert normalize_origin("HTTPS://Radio.Example.Test:443/") == "https://radio.example.test"
    for invalid in (
        "http://radio.example.test",
        "https://user@radio.example.test",
        "https://radio.example.test/path",
        "https://radio.example.test/?token=x",
        "https://192.0.2.1",
    ):
        assert normalize_origin(invalid) is None
    assert "https://vanilladream.duckdns.org" in configured_origins(settings.public_origins)


def test_explicit_origin_pool_never_adds_the_duckdns_default():
    duck = "https://vanilladream.duckdns.org"
    main = "https://vanilla-dream.cc.cd"
    # No explicit configuration: the historical DuckDNS installation keeps
    # working, including an explicitly configured HTTPS seed.
    assert configured_origins(None) == (duck,)
    assert configured_origins(None, main) == (duck, main)
    # An explicit list is the only source of truth, in deployment order.
    assert configured_origins(f" {main} , {duck} ", main) == (main, duck)
    assert configured_origins((main, duck), main) == (main, duck)
    assert configured_origins(main, main) == (main,)
    assert configured_origins("https://one.example.test,https://two.example.test",
                              "https://two.example.test") == (
        "https://one.example.test", "https://two.example.test")
    # A seed outside the explicit pool is a configuration error, not a reason
    # to silently re-add DuckDNS or an arbitrary host.
    with pytest.raises(ValueError, match="VD_PUBLIC_BASE_URL"):
        configured_origins(main, duck)
    with pytest.raises(ValueError, match="VD_PUBLIC_BASE_URL"):
        configured_origins((main,), duck)
    # Empty and whitespace-only are the same as an absent EnvironmentFile key.
    assert configured_origins("", main) == (duck, main)
    assert configured_origins("   ", main) == (duck, main)
    assert configured_origins(" , ", main) == (duck, main)
    assert configured_origins((), main) == (duck, main)
    with pytest.raises(ValueError):
        configured_origins("http://radio.example.test", "http://radio.example.test")
    with pytest.raises(ValueError):
        configured_origins("https://radio.example.test/path", "https://radio.example.test")


def test_settings_from_env_distinguishes_absent_and_explicit_origin_pools(monkeypatch):
    duck = "https://vanilladream.duckdns.org"
    main = "https://vanilla-dream.cc.cd"
    monkeypatch.setenv("VD_PUBLIC_BASE_URL", duck)
    monkeypatch.delenv("VD_PUBLIC_ORIGINS", raising=False)
    assert Settings.from_env().public_origins == (duck,)
    monkeypatch.setenv("VD_PUBLIC_BASE_URL", main)
    monkeypatch.setenv("VD_PUBLIC_ORIGINS", f"{main},{duck}")
    assert Settings.from_env().public_origins == (main, duck)
    # An explicit single-host pool must not re-add DuckDNS behind the operator's back.
    monkeypatch.setenv("VD_PUBLIC_ORIGINS", main)
    assert Settings.from_env().public_origins == (main,)
    # An empty EnvironmentFile assignment behaves like an absent variable in
    # both the backend and the Caddy helper.
    monkeypatch.setenv("VD_PUBLIC_ORIGINS", "   ")
    monkeypatch.setenv("VD_PUBLIC_BASE_URL", main)
    assert Settings.from_env().public_origins == (duck, main)
    monkeypatch.setenv("VD_PUBLIC_BASE_URL", duck)
    monkeypatch.setenv("VD_PUBLIC_ORIGINS", main)
    with pytest.raises(ValueError, match="VD_PUBLIC_BASE_URL"):
        Settings.from_env()


def test_multiple_origins_work_without_any_provider_configuration(settings, clock):
    from dataclasses import replace

    duck = "https://vanilladream.duckdns.org"
    pool = ("https://radio.example.test", "https://reserve.example.test",
            "https://third.example.test", duck)
    settings = replace(settings, public_base_url="https://radio.example.test", public_origins=pool)
    primary, entries = origin_entries(settings.public_origins, settings.public_base_url)
    assert primary == "radio.example.test"
    assert [entry["origin"] for entry in entries] == [pool[0], pool[1], pool[2], pool[3]]
    result = dns_status.snapshot(settings, entries, clock.now())
    assert [origin["status"] for origin in result["origins"]] == ["unknown"] * 4
    assert result["providers"] == []
    assert result["registration"]["auto_renew"] is False


def test_dns_answer_owner_filter_rejects_glue_and_unrelated_rrs():
    records = [
        {"name": "ns1.authority.example", "type": "A", "class": 1, "data": "203.0.113.9"},
        {"name": "radio.example.test", "type": "A", "class": 1, "data": "192.0.2.10"},
        {"name": "radio.example.test", "type": "A", "class": 3, "data": "192.0.2.11"},
    ]
    assert dns_probes._answer_owner(records, "radio.example.test", "A") == ["192.0.2.10"]


def test_dns_authoritative_rr_filter_rejects_referral_and_wrong_owner():
    response = {
        "aa": False,
        "rcode": 0,
        "questions": [{"name": "radio.example.test", "type": "NS", "class": 1}],
        "answers": [],
        "authority": [{"name": "other.example", "type": "NS", "class": 1, "data": "ns.example"}],
        "additional": [],
    }
    assert dns_probes._parent_ns(response, "radio.example.test") is None


def test_recursive_address_results_ignore_unrelated_answers_and_conflicting_cnames():
    response = {
        "answers": [
            {"name": "outside.example", "type": "A", "class": 1, "data": "192.0.2.20"},
            {"name": "radio.example.test", "type": "CNAME", "class": 1, "data": "alias.example.test"},
            {"name": "alias.example.test", "type": "A", "class": 1, "data": "192.0.2.21"},
        ]
    }
    assert dns_probes.answer_addresses(response, "radio.example.test", "A") == ["192.0.2.21"]
    response["answers"].append({"name": "radio.example.test", "type": "CNAME", "class": 1,
                                "data": "other.example.test"})
    import pytest
    with pytest.raises(ValueError, match="conflicting"):
        dns_probes.answer_addresses(response, "radio.example.test", "A")


def test_https_probe_separates_origin_availability_from_broadcast(monkeypatch):
    requests = []

    def fake_fetch(host, address, path, limit):
        requests.append(path)
        if path == "/api/public/now-playing":
            state = {"desired": "stopped", "status": "off"}
            return 200, "application/json", json.dumps({"station": state}).encode(), "2027-12-01T00:00:00Z"
        if path == "/":
            return 200, "text/html", b'<!doctype html><html><div id="root"></div></html>', None
        raise AssertionError("stopped station must not open the stream")

    monkeypatch.setattr(dns_probes, "_fetch", fake_fetch)
    status, detail = asyncio.run(dns_probes.website("radio.example.test", "8.8.8.8", asyncio.Semaphore(2)))
    assert status == "online"
    assert detail["broadcast"] == {
        "state": "stopped", "desired": "stopped", "status": "off", "stream_ok": None,
    }
    assert detail["certificate_status"] in {"valid", "expiring"}
    assert requests == ["/api/public/now-playing", "/"]

    requests.clear()
    def live_fetch(host, address, path, limit):
        requests.append(path)
        if path == "/api/public/now-playing":
            return 200, "application/json", b'{"station":{"desired":"playing","status":"on_air"}}', "2027-12-01T00:00:00Z"
        if path == "/":
            return 200, "text/html", b'<html><div id="root"></div></html>', None
        return 200, "audio/mpeg", b"\xff\xfb\x90\x00" + bytes(413), None

    monkeypatch.setattr(dns_probes, "_fetch", live_fetch)
    status, detail = asyncio.run(dns_probes.website("radio.example.test", "8.8.8.8", asyncio.Semaphore(2)))
    assert status == "online"
    assert detail["broadcast"]["state"] == "on_air" and detail["broadcast"]["stream_ok"] is True
    assert requests == ["/api/public/now-playing", "/", "/radio.mp3"]


def test_broadcast_faults_do_not_change_domain_availability(monkeypatch):
    """A reachable origin stays online when the stream or engine is broken."""

    def broken_stream(host, address, path, limit):
        if path == "/api/public/now-playing":
            return (200, "application/json",
                    b'{"station":{"desired":"playing","status":"on_air"}}', "2030-01-01T00:00:00Z")
        if path == "/":
            return 200, "text/html", b'<html><div id="root"></div></html>', None
        return 200, "text/html", b"<html>error</html>", None

    monkeypatch.setattr(dns_probes, "_fetch", broken_stream)
    status, detail = asyncio.run(dns_probes.website("radio.example.test", "8.8.8.8", asyncio.Semaphore(1)))
    assert status == "online"
    assert detail["broadcast"] == {
        "state": "degraded", "desired": "playing", "status": "on_air", "stream_ok": False,
    }

    requests = []

    def engine_error(host, address, path, limit):
        requests.append(path)
        if path == "/api/public/now-playing":
            return (200, "application/json",
                    b'{"station":{"desired":"playing","status":"error"}}', "2030-01-01T00:00:00Z")
        return 200, "text/html", b'<html><div id="root"></div></html>', None

    monkeypatch.setattr(dns_probes, "_fetch", engine_error)
    status, detail = asyncio.run(dns_probes.website("radio.example.test", "8.8.8.8", asyncio.Semaphore(1)))
    assert status == "online"
    assert detail["broadcast"]["state"] == "unavailable"
    assert detail["broadcast"]["status"] == "error"
    assert "/radio.mp3" not in requests

    def unreachable(host, address, path, limit):
        raise OSError("connection refused")

    monkeypatch.setattr(dns_probes, "_fetch", unreachable)
    status, detail = asyncio.run(dns_probes.website("radio.example.test", "8.8.8.8", asyncio.Semaphore(1)))
    assert status == "https_error"
    assert detail["broadcast"]["state"] == "unknown"


def test_missing_registration_state_is_no_data_without_a_problem(tmp_path, clock):
    result = dnshe.registration(
        "radio.example.test", tmp_path / "missing-registration.json", clock.now()
    )
    assert result["state"] == "no_data"
    assert result["checked_at"] is None
    assert result["error_code"] == "unavailable"
    assert result["error"] == "Нет свежих данных DNSHE."


def test_never_expires_can_still_report_attention_or_stale(tmp_path, clock):
    path = tmp_path / "registration.json"
    now = clock.now()

    def state(**patch):
        payload = {
            "domain": "radio.example.test",
            "checked_at": now.isoformat(),
            "last_success_at": now.isoformat(),
            "never_expires": True,
            "auto_renew": None,
            "error_code": None,
        }
        payload.update(patch)
        path.write_text(json.dumps(payload))

    state(error_code="credentials")
    attention = dnshe.registration("radio.example.test", path, now)
    assert attention["state"] == "attention"
    assert attention["error_code"] == "credentials"
    assert attention["never_expires"] is True

    old = (now - timedelta(hours=40)).isoformat()
    state(checked_at=old, last_success_at=old)
    stale = dnshe.registration("radio.example.test", path, now)
    assert stale["state"] == "stale"
    assert stale["error_code"] == "unavailable"
    assert stale["never_expires"] is True


def test_certificate_status_distinguishes_valid_expiring_and_expired():
    from datetime import datetime, timezone

    now = datetime.now(timezone.utc)
    assert dns_probes.certificate_status(None) == "unknown"
    assert dns_probes.certificate_status(to_iso(now + timedelta(days=90))) == "valid"
    assert dns_probes.certificate_status(to_iso(now + timedelta(days=5))) == "expiring"
    assert dns_probes.certificate_status(to_iso(now - timedelta(days=1))) == "expired"


def test_page_failure_is_not_reported_as_successful_https(monkeypatch):
    def broken_page(host, address, path, limit):
        if path == "/api/public/now-playing":
            return (200, "application/json",
                    b'{"station":{"desired":"stopped","status":"off"}}',
                    "2030-01-01T00:00:00Z")
        return 503, "text/html", b"<html>maintenance</html>", None

    monkeypatch.setattr(dns_probes, "_fetch", broken_page)
    status, detail = asyncio.run(
        dns_probes.website("radio.example.test", "8.8.8.8", asyncio.Semaphore(1))
    )
    assert status == "https_error"
    assert detail["http_status"] == 200
    assert detail["page_status"] == 503
    assert detail["certificate_status"] == "valid"
    # The DTO keeps both statuses so the UI can name the failed page instead
    # of showing a green HTTPS: 200.
    safe = dns_status._safe_detail({"https": detail})
    assert safe["https"]["http_status"] == 200
    assert safe["https"]["page_status"] == 503


def test_invalid_certificate_is_reported_without_inventing_broadcast_state(monkeypatch):
    import ssl

    def invalid_certificate(host, address, path, limit):
        raise ssl.SSLCertVerificationError("certificate verify failed")

    monkeypatch.setattr(dns_probes, "_fetch", invalid_certificate)
    status, detail = asyncio.run(dns_probes.website("radio.example.test", "8.8.8.8", asyncio.Semaphore(1)))
    assert status == "https_error"
    assert detail["certificate_status"] == "invalid"
    assert detail["broadcast"]["state"] == "unknown"


def test_topology_keeps_healthy_provider_when_peer_ns_times_out(settings, monkeypatch, clock):
    from dataclasses import replace

    from app.dns_probes import topology

    zone = "radio.example.test"
    names = {"ns1.good.example", "ns1.down.example"}
    settings = replace(settings, dns_domain=zone, dns_primary_address="8.8.8.8",
                       dns_primary_unit="radio-dns.service", dns_zone_file=None,
                       dns_parent_servers=("1.1.1.1",), dns_ipv4="8.8.4.4",
                       dns_providers=(
                           {"name": "Good", "servers": [{"name": "ns1.good.example", "address": "8.8.8.8"}]},
                           {"name": "Down", "servers": [{"name": "ns1.down.example", "address": "9.9.9.9"}]},
                       ))

    def response(name, kind, *, aa=True, answers=(), authority=(), rcode=0):
        return {"questions": [{"name": name, "type": kind, "class": 1}], "rcode": rcode,
                "aa": aa, "truncated": False, "answers": list(answers),
                "authority": list(authority), "additional": []}

    serial = {"name": zone, "type": "SOA", "class": 1, "serial": 22}
    ns_records = [
        {"name": zone, "type": "NS", "class": 1, "data": name}
        for name in names
    ]
    apex = {"name": zone, "type": "A", "class": 1, "data": "8.8.4.4"}

    async def fake_query(name, kind, server, _semaphore, recursive=False):
        if server == "8.8.8.8" and name == zone and kind == "SOA":
            return response(name, kind, answers=[serial])
        if server == "1.1.1.1" and kind == "NS":
            return response(name, kind, aa=False, authority=ns_records)
        if server == "1.1.1.1" and kind == "DS":
            raise TimeoutError
        if server == "8.8.8.8":
            records = {"SOA": [serial], "NS": ns_records, "A": [apex]}[kind]
            return response(name, kind, answers=records)
        raise OSError("secondary NS did not answer")

    monkeypatch.setattr(dns_probes, "_query", fake_query)
    monkeypatch.setattr(dns_probes, "_unit_active", lambda unit: True)
    monkeypatch.setattr(dns_probes, "_zone_valid", lambda zone, path: True)
    result = asyncio.run(topology(settings, clock.now(), asyncio.Semaphore(8)))
    assert result["delegation"]["parent_consensus"] is True
    result = dns_status._safe_topology(result, settings, clock.now())
    assert result["delegation"]["ds_present"] is None
    assert result["hidden_primary"]["status"] == "online"
    assert result['delegation']['status'] == 'unknown'
    assert [provider["status"] for provider in result["providers"]] == ["partial", "offline"]
    assert result['providers'][0]['servers'][0]['status'] == 'online'
    assert result["providers"][1]["delegated"] is True
    assert result["providers"][0]["servers"][0]["last_success_at"] == to_iso(clock.now())


def test_untrusted_host_and_origin_are_rejected(env):
    bad_host = env.client.get("/radio.m3u", headers={"Host": "attacker.example.test"})
    assert bad_host.status_code == 421
    env.client.cookies.clear()
    env.client.headers.pop("X-CSRF-Token", None)
    bad_origin = env.client.get(
        "/api/public/now-playing",
        headers={"Host": "reserve.example.test", "Origin": "https://attacker.example.test"},
    )
    assert bad_origin.status_code == 403
    assert bad_origin.json()["detail"]["code"] == "untrusted_origin"


def test_public_cross_origin_read_has_narrow_cors_without_credentials(env):
    env.client.cookies.clear()
    env.client.headers.pop("X-CSRF-Token", None)
    response = env.client.get(
        "/api/public/now-playing",
        headers={"Host": "reserve.example.test", "Origin": "https://radio.example.test"},
    )
    assert response.status_code == 200
    assert response.headers["access-control-allow-origin"] == "https://radio.example.test"
    assert "access-control-allow-credentials" not in response.headers
    assert len(response.json()["station"]["public_origins"]) == 3

    denied = env.client.post(
        "/api/auth/logout",
        headers={"Host": "reserve.example.test", "Origin": "https://radio.example.test"},
    )
    assert denied.status_code == 403


def test_link_files_use_the_trusted_request_host(env):
    for path, marker in (("/radio.m3u", "https://reserve.example.test/radio.mp3"),
                         ("/radio.pls", "File1=https://reserve.example.test/radio.mp3")):
        response = env.client.get(path, headers={"Host": "reserve.example.test"})
        assert response.status_code == 200
        assert marker in response.text

    # Host input cannot inject a different origin into either file.
    rejected = env.client.get("/radio.pls", headers={"Host": "evil.example.test"})
    assert rejected.status_code == 421


def test_primary_url_update_has_no_queue_or_engine_side_effects(env, admin, monkeypatch):
    before_syncs = env.engine.sync_calls
    before_queue_revision = env.client.get("/api/public/now-playing").json()["queue_revision"]

    def unexpected(*_args, **_kwargs):
        raise AssertionError("primary URL update touched queue or engine")

    monkeypatch.setattr(api_admin.queue_engine, "ensure_queue", unexpected)
    monkeypatch.setattr(api_admin, "_sync", unexpected)
    response = env.client.put(
        "/api/admin/settings", json={"public_base_url": "https://radio.example.test"}
    )
    assert response.status_code == 200, response.text
    assert env.engine.sync_calls == before_syncs
    assert env.client.get("/api/public/now-playing").json()["queue_revision"] == before_queue_revision
    assert env.app.state.settings.public_base_url == "https://radio.example.test"


def test_unknown_primary_is_rejected_before_database_or_runtime_change(env, admin):
    original = env.app.state.settings.public_base_url
    response = env.client.put(
        "/api/admin/settings", json={"public_base_url": "https://not-configured.example.test"}
    )
    assert response.status_code == 422
    assert env.app.state.settings.public_base_url == original
    conn = db.open_db(env.settings)
    try:
        assert db.get_setting(conn, "public_base_url") == original
    finally:
        conn.close()


def test_primary_switch_requires_a_fresh_verified_https_observation(
    env, admin, monkeypatch, clock
):
    from dataclasses import replace

    settings = replace(env.settings, dns_domain="radio.example.test", dns_ipv4="8.8.4.4")
    monkeypatch.setattr(env.app.state, "settings", settings)
    target = "https://reserve.example.test"

    def switch(origin):
        return env.client.put("/api/admin/settings", json={"public_base_url": origin})

    denied = switch(target)
    assert denied.status_code == 409
    assert denied.json()["detail"]["code"] == "primary_not_verified"

    path = env.settings.db_path.parent / "dns-observations.json"

    def observe(status, checked, http=200, page=200):
        path.write_text(json.dumps({
            "profile": dns_status._profile(settings),
            "checked_at": checked,
            "origins": {target: {
                "status": status, "checked_at": checked,
                "detail": {
                    "A": {"status": "online", "addresses": ["8.8.4.4"]},
                    "dns": {
                        "status": "ok", "mismatch": False,
                        "expected_ipv4": "8.8.4.4",
                    },
                    "https": {
                        "http_status": http, "page_status": page,
                        "connection_status": "ok",
                        "certificate_status": "valid",
                        "certificate_expires_at": "2030-01-01T00:00:00.000Z",
                        "error": None,
                    },
                    "page": {
                        "status": "ok" if page == 200 else "http_error",
                        "http_status": page,
                    },
                    "api": {
                        "status": "ok" if http == 200 else "http_error",
                        "http_status": http,
                    },
                },
            }},
            "hidden_primary": {"status": "unknown", "serial": None, "checked_at": None},
            "providers": [],
            "delegation": {"status": "unknown", "ns": [], "ds_present": None, "checked_at": None},
        }))

    stamp = clock.now().isoformat()
    # A fresh page error and a stale healthy record are both rejected.
    observe("https_error", stamp, page=503)
    assert switch(target).json()["detail"]["code"] == "primary_not_verified"
    observe("online", (clock.now() - timedelta(minutes=20)).isoformat())
    assert switch(target).json()["detail"]["code"] == "primary_not_verified"

    observe("online", stamp)
    allowed = switch(target)
    assert allowed.status_code == 200, allowed.text
    conn = db.open_db(env.settings)
    try:
        assert db.get_setting(conn, "public_base_url") == target
    finally:
        conn.close()


@pytest.mark.parametrize(
    "dns_domain,dns_ipv4",
    [("radio.example.test", ""), ("", "8.8.4.4")],
)
def test_primary_switch_partial_monitor_configuration_fails_closed(
    env, admin, monkeypatch, clock, dns_domain, dns_ipv4
):
    from dataclasses import replace

    settings = replace(
        env.settings, dns_domain=dns_domain, dns_ipv4=dns_ipv4
    )
    monkeypatch.setattr(env.app.state, "settings", settings)
    target = "https://reserve.example.test"
    path = env.settings.db_path.parent / "dns-observations.json"

    def switch(origin):
        return env.client.put("/api/admin/settings", json={"public_base_url": origin})

    def expect_denied():
        response = switch(target)
        assert response.status_code == 409
        assert response.json()["detail"]["code"] == "primary_not_verified"

    def observe(status, checked, page=200):
        path.write_text(json.dumps({
            "profile": dns_status._profile(settings),
            "checked_at": checked,
            "origins": {target: {
                "status": status, "checked_at": checked,
                "detail": {
                    "A": {"status": "online", "addresses": ["8.8.4.4"]},
                    "dns": {
                        "status": "ok", "mismatch": False,
                        "expected_ipv4": "8.8.4.4",
                    },
                    "https": {
                        "http_status": 200, "page_status": page,
                        "connection_status": "ok",
                        "certificate_status": "valid",
                        "certificate_expires_at": "2030-01-01T00:00:00.000Z",
                        "error": None,
                    },
                    "page": {
                        "status": "ok" if page == 200 else "http_error",
                        "http_status": page,
                    },
                    "api": {"status": "ok", "http_status": 200},
                },
            }},
            "hidden_primary": {"status": "unknown", "serial": None, "checked_at": None},
            "providers": [],
            "delegation": {"status": "unknown", "ns": [], "ds_present": None, "checked_at": None},
        }))

    stamp = clock.now().isoformat()
    # A partial configuration is active, not disabled: no observation or a
    # broken page must never be promoted.
    expect_denied()
    observe("https_error", stamp, page=503)
    expect_denied()
    observe("unknown", stamp)
    expect_denied()

    observe("online", stamp)
    allowed = switch(target)
    assert allowed.status_code == 200, allowed.text


def test_primary_verified_is_disabled_only_without_any_monitor_configuration(
    settings, clock
):
    from dataclasses import replace

    target = "https://reserve.example.test"
    origin = dns_status.primary_verified
    assert origin(replace(settings, dns_domain="", dns_ipv4=""), target, clock.now()) is None
    assert origin(
        replace(settings, dns_domain="radio.example.test", dns_ipv4=""), target, clock.now()
    ) is False
    assert origin(
        replace(settings, dns_domain="", dns_ipv4="8.8.4.4"), target, clock.now()
    ) is False


def test_dns_domain_only_origin_check_stays_unverified(settings, monkeypatch):
    from dataclasses import replace

    settings = replace(settings, dns_domain="radio.example.test", dns_ipv4="",
                       dns_resolvers=())

    async def fake_addresses(_host, _server, _semaphore):
        return {"A": {"status": "online", "addresses": ["192.0.2.15"]},
                "AAAA": {"status": "offline", "addresses": []}}

    async def unexpected(*_args):
        raise AssertionError("HTTPS cannot be verified without VD_DNS_IPV4")

    monkeypatch.setattr(dns_probes, "addresses", fake_addresses)
    monkeypatch.setattr(dns_probes, "website", unexpected)
    result = asyncio.run(
        dns_status._check_origin("https://radio.example.test", settings, asyncio.Semaphore(2))
    )
    assert result["status"] == "unknown"
    assert result["detail"]["broadcast"]["state"] == "unknown"
    assert "https" not in result["detail"]


def test_dns_addresses_carry_configured_resolver_identity(monkeypatch):
    async def fake_query(name, kind, server, _semaphore, recursive=False):
        assert server == "1.1.1.1" and recursive
        return {
            "questions": [{"name": name, "type": kind, "class": 1}],
            "rcode": 0, "aa": False, "truncated": False,
            "answers": ([{"name": name, "type": "A", "class": 1, "data": "192.0.2.15"}]
                        if kind == "A" else []),
            "authority": [], "additional": [],
        }

    monkeypatch.setattr(dns_probes, "_query", fake_query)
    result = asyncio.run(dns_probes.addresses("radio.example.test", "1.1.1.1", asyncio.Semaphore(1)))
    assert result["server"] == "1.1.1.1"
    assert result["A"] == {"status": "online", "addresses": ["192.0.2.15"]}


def test_origin_check_keeps_observer_identity_and_degraded_semantics(settings, monkeypatch):
    from dataclasses import replace

    settings = replace(settings, dns_ipv4="8.8.4.4", dns_resolvers=("1.1.1.1", "8.8.8.8"))

    async def fake_addresses(host, server, _semaphore):
        answer = {"A": {"status": "online", "addresses": ["8.8.4.4"]},
                  "AAAA": {"status": "offline", "addresses": []}}
        if server is None:
            return answer
        if server == "8.8.8.8":
            answer["A"] = {"status": "offline", "addresses": []}
        return {"server": server, **answer}

    async def fake_website(_host, _address, _semaphore):
        return "online", {"http_status": 200, "page_status": 200, "stream_ok": None}

    monkeypatch.setattr(dns_probes, "addresses", fake_addresses)
    monkeypatch.setattr(dns_probes, "website", fake_website)
    matching = replace(settings, dns_resolvers=("1.1.1.1",))
    same = asyncio.run(
        dns_status._check_origin("https://radio.example.test", matching, asyncio.Semaphore(4))
    )
    assert same["status"] == "online" and same["detail"]["observers"][0]["server"] == "1.1.1.1"
    result = asyncio.run(
        dns_status._check_origin("https://radio.example.test", settings, asyncio.Semaphore(4))
    )
    assert result["status"] == "degraded"
    assert [observer["server"] for observer in result["detail"]["observers"]] == ["1.1.1.1", "8.8.8.8"]


def test_origin_check_does_not_treat_optional_aaaa_or_broadcast_as_domain_fault(
    settings, monkeypatch
):
    from dataclasses import replace

    settings = replace(settings, dns_ipv4="8.8.4.4", dns_resolvers=("1.1.1.1",))

    async def fake_addresses(host, server, _semaphore):
        if server is None:
            return {"A": {"status": "online", "addresses": ["8.8.4.4"]},
                    "AAAA": {"status": "offline", "addresses": []}}
        # A second resolver sees an optional AAAA record; this is not an outage.
        return {"server": server,
                "A": {"status": "online", "addresses": ["8.8.4.4"]},
                "AAAA": {"status": "online", "addresses": ["2001:db8::4"]}}

    async def fake_website(_host, _address, _semaphore):
        return "online", {
            "http_status": 200, "page_status": 200,
            "certificate_expires_at": "2030-01-01T00:00:00.000Z",
            "certificate_status": "valid",
            "broadcast": {"state": "degraded", "desired": "playing",
                          "status": "on_air", "stream_ok": False},
        }

    monkeypatch.setattr(dns_probes, "addresses", fake_addresses)
    monkeypatch.setattr(dns_probes, "website", fake_website)
    result = asyncio.run(
        dns_status._check_origin("https://radio.example.test", settings, asyncio.Semaphore(4))
    )
    assert result["status"] == "online"
    assert result["detail"]["broadcast"]["state"] == "degraded"
    assert result["detail"]["https"]["certificate_status"] == "valid"
    assert result["detail"]["AAAA"]["status"] == "offline"
    assert result["detail"]["observers"][0]["AAAA"]["status"] == "online"


def test_origin_check_keeps_broadcast_unknown_when_dns_is_unknown(settings, monkeypatch):
    from dataclasses import replace

    settings = replace(settings, dns_ipv4="8.8.4.4", dns_resolvers=())

    async def fake_addresses(_host, _server, _semaphore):
        return {"A": {"status": "unknown", "addresses": []},
                "AAAA": {"status": "unknown", "addresses": []}}

    async def unexpected(*_args):
        raise AssertionError("HTTPS cannot be observed without a resolved address")

    monkeypatch.setattr(dns_probes, "addresses", fake_addresses)
    monkeypatch.setattr(dns_probes, "website", unexpected)
    result = asyncio.run(
        dns_status._check_origin("https://radio.example.test", settings, asyncio.Semaphore(2))
    )
    assert result["status"] == "unknown"
    assert result["detail"]["broadcast"]["state"] == "unknown"
    assert "https" not in result["detail"]


def test_origins_dto_keeps_certificate_and_broadcast_facts(settings, clock):
    from dataclasses import replace

    settings = replace(settings, dns_resolvers=("1.1.1.1",))
    _primary, entries = origin_entries(settings.public_origins, settings.public_base_url)
    stamp = clock.now().isoformat()
    path = settings.db_path.parent / "dns-observations.json"
    path.write_text(json.dumps({
        "profile": dns_status._profile(settings),
        "checked_at": stamp,
        "origins": {entries[0]["origin"]: {
            "status": "online", "checked_at": stamp,
            "detail": {
                "A": {"status": "online", "addresses": ["192.0.2.15"]},
                "AAAA": {"status": "offline", "addresses": []},
                "https": {
                    "http_status": 200, "page_status": 200,
                    "certificate_expires_at": "2030-01-01T00:00:00.000Z",
                    "certificate_status": "expiring",
                },
                "broadcast": {"state": "on_air", "desired": "playing",
                              "status": "on_air", "stream_ok": True},
            },
        }},
        "hidden_primary": {"status": "unknown", "serial": None, "checked_at": None},
        "providers": [],
        "delegation": {"status": "unknown", "ns": [], "ds_present": None, "checked_at": None},
    }))
    origin = dns_status.snapshot(settings, entries, clock.now())["origins"][0]
    assert origin["status"] == "online"
    assert origin["detail"]["https"]["certificate_status"] == "expiring"
    assert origin["detail"]["https"]["certificate_expires_at"] == "2030-01-01T00:00:00.000Z"
    assert origin["detail"]["broadcast"] == {
        "state": "on_air", "desired": "playing", "status": "on_air", "stream_ok": True,
    }


def test_unsafe_broadcast_and_certificate_values_are_dropped(settings, clock):
    from dataclasses import replace

    settings = replace(settings, dns_resolvers=())
    _primary, entries = origin_entries(settings.public_origins, settings.public_base_url)
    stamp = clock.now().isoformat()
    path = settings.db_path.parent / "dns-observations.json"
    path.write_text(json.dumps({
        "profile": dns_status._profile(settings),
        "checked_at": stamp,
        "origins": {entries[0]["origin"]: {
            "status": "online", "checked_at": stamp,
            "detail": {
                "https": {"http_status": 200, "certificate_status": "forged"},
                "broadcast": {"state": "healthy", "desired": "on", "status": "custom",
                              "stream_ok": "yes"},
            },
        }},
        "hidden_primary": {"status": "unknown", "serial": None, "checked_at": None},
        "providers": [],
        "delegation": {"status": "unknown", "ns": [], "ds_present": None, "checked_at": None},
    }))
    origin = dns_status.snapshot(settings, entries, clock.now())["origins"][0]
    assert origin["detail"]["https"]["certificate_status"] is None
    assert origin["detail"]["broadcast"] == {
        "state": "unknown", "desired": None, "status": None, "stream_ok": None,
    }


def test_origins_dto_keeps_observer_resolver_and_drops_invalid_identity(settings, clock):
    from dataclasses import replace

    settings = replace(settings, dns_resolvers=("1.1.1.1",))
    _primary, entries = origin_entries(settings.public_origins, settings.public_base_url)
    stamp = clock.now().isoformat()
    path = settings.db_path.parent / "dns-observations.json"
    path.write_text(json.dumps({
        "profile": dns_status._profile(settings),
        "checked_at": stamp,
        "origins": {entries[0]["origin"]: {
            "status": "degraded", "checked_at": stamp,
            "detail": {
                "A": {"status": "online", "addresses": ["192.0.2.15"]},
                "AAAA": {"status": "offline", "addresses": []},
                "observers": [
                    {"server": "1.1.1.1",
                     "A": {"status": "online", "addresses": ["192.0.2.15"]},
                     "AAAA": {"status": "offline", "addresses": []}},
                    {"server": "resolver.example.test",
                     "A": {"status": "offline", "addresses": []},
                     "AAAA": {"status": "offline", "addresses": []}},
                    {"server": "not a resolver",
                     "A": {"status": "unknown", "addresses": []},
                     "AAAA": {"status": "unknown", "addresses": []}},
                ],
            },
        }},
        "hidden_primary": {"status": "unknown", "serial": None, "checked_at": None},
        "providers": [],
        "delegation": {"status": "unknown", "ns": [], "ds_present": None, "checked_at": None},
    }))
    result = dns_status.snapshot(settings, entries, clock.now())
    origin = result["origins"][0]
    assert origin["status"] == "degraded"
    assert [observer.get("server") for observer in origin["detail"]["observers"]] == [
        "1.1.1.1", "resolver.example.test", None,
    ]


def test_origins_diagnostics_are_unknown_until_a_fake_check(env, admin, monkeypatch):
    initial = env.client.get("/api/admin/settings/origins")
    assert initial.status_code == 200
    body = initial.json()
    assert {key for key in ("origins", "registration", "hidden_primary", "providers", "delegation")} <= body.keys()
    assert all(origin["status"] == "unknown" for origin in body["origins"])
    assert body["registration"]["auto_renew"] is False
    assert body["registration"]["expires_at"] is None
    assert all(provider["status"] in {"pending", "unknown"} for provider in body["providers"])

    async def fake_collect(_settings, now):
        path = _settings.db_path.parent / "dns-observations.json"
        path.write_text(json.dumps({
            "profile": dns_status._profile(_settings),
            "checked_at": now.isoformat(),
            "origins": {
                "https://vanilladream.duckdns.org": {
                    "status": "online", "checked_at": now.isoformat(),
                    "detail": {
                        "A": {"status": "online", "addresses": ["8.8.4.4"]},
                        "AAAA": {"status": "offline", "addresses": []},
                        "observers": [{
                            "server": "1.1.1.1",
                            "A": {"status": "offline", "addresses": []},
                            "AAAA": {"status": "offline", "addresses": []},
                        }],
                    },
                }
            },
            "hidden_primary": {"status": "unknown", "serial": None, "checked_at": None},
            "providers": [],
            "delegation": {"status": "unknown", "ns": [], "ds_present": None, "checked_at": None},
        }))

    monkeypatch.setattr(api_admin.dns_status, "collect", fake_collect)
    no_csrf = env.client.post("/api/admin/settings/origins/check", headers={"X-CSRF-Token": "wrong"})
    assert no_csrf.status_code == 403
    env.client.headers["X-CSRF-Token"] = admin
    checked = env.client.post("/api/admin/settings/origins/check")
    assert checked.status_code == 200, checked.text
    primary = next(item for item in checked.json()["origins"] if item["primary"])
    assert primary["status"] == "online"
    assert primary["detail"]["observers"][0]["server"] == "1.1.1.1"
    assert checked.json()["registration"]["auto_renew"] is False


def test_dns_collect_fake_topology_preserves_provider_contract(settings, tmp_path, monkeypatch, clock):
    from dataclasses import replace

    settings = replace(
        settings,
        dns_domain="radio.example.test",
        dns_primary_address="1.1.1.1",
        dns_parent_servers=("8.8.8.8",),
        dns_providers=({"name": "Test secondary", "servers": [
            {"name": "ns1.secondary.example", "address": "9.9.9.9"}
        ]},),
    )
    # The fake query path is local to dns_probes; no socket or provider calls.
    async def fake_origin(origin, configured, semaphore):
        return {"status": "online", "detail": {"https": {"http_status": 200}}}

    async def fake_topology(configured, now, semaphore, *, observations):
        stamp = now.isoformat()
        return {
            "hidden_primary": {"status": "unknown", "serial": None, "checked_at": stamp},
            "delegation": {"parent_consensus": True, "status": "synchronized", "ns": ["ns1.secondary.example"], "ds_present": False, "checked_at": stamp},
            "providers": [{"name": "Test secondary", "status": "synchronized", "delegated": True,
                           "servers": [{"name": "ns1.secondary.example", "status": "online", "serial": "12",
                                        "checked_at": stamp, "last_success_at": stamp, "reason": None}]}],
        }

    monkeypatch.setattr(dns_status, "_check_origin", fake_origin)
    monkeypatch.setattr(dns_probes, "topology", fake_topology)
    asyncio.run(dns_status.collect(settings, clock.now()))
    conn = db.open_db(settings)
    try:
        from app.public_origins import origin_entries
        _primary, entries = origin_entries(settings.public_origins, settings.public_base_url)
    finally:
        conn.close()
    result = dns_status.snapshot(settings, entries, clock.now())
    # The directly observed copy is available; sync is unknown without a
    # current primary serial. Its prior successful service observation remains.
    assert result["providers"][0]["status"] == "unknown"
    assert result["providers"][0]["delegated"] is True
    assert result["providers"][0]["servers"][0]["serial"] == "12"
    assert result["providers"][0]["servers"][0]["last_success_at"] == to_iso(clock.now())


def test_provider_synchronization_requires_complete_delegation_and_primary_serial(
    settings, clock
):
    from dataclasses import replace
    from app.public_origins import origin_entries

    settings = replace(
        settings,
        dns_domain="radio.example.test",
        dns_providers=(
            {"name": "First", "servers": [{"name": "ns1.secondary.example", "address": "9.9.9.9"}]},
            {"name": "Second", "servers": [{"name": "ns2.secondary.example", "address": "1.1.1.1"}]},
        ),
    )
    _primary, entries = origin_entries(settings.public_origins, settings.public_base_url)
    stamp = clock.now().isoformat()
    providers = [
        {"name": name, "status": "synchronized", "delegated": True,
         "servers": [{"name": ns, "status": "online", "serial": "12",
                      "checked_at": stamp, "last_success_at": stamp, "reason": None}]}
        for name, ns in (("First", "ns1.secondary.example"),
                         ("Second", "ns2.secondary.example"))
    ]
    path = settings.db_path.parent / "dns-observations.json"
    profile = dns_status._profile(settings)
    path.write_text(json.dumps({
        "profile": profile, "checked_at": stamp,
        "origins": {},
        "hidden_primary": {"status": "unknown", "serial": None, "checked_at": stamp},
        "delegation": {"parent_consensus": True, "ds_consensus": True, "status": "synchronized", "ns": ["ns1.secondary.example", "ns2.secondary.example"], "ds_present": False, "checked_at": stamp},
        "providers": providers,
    }))
    result = dns_status.snapshot(settings, entries, clock.now())
    assert [provider["status"] for provider in result["providers"]] == ["unknown", "unknown"]

    # A matching primary serial must not prevent retaining a healthy provider
    # when an independent configured NS is absent from the observed delegation.
    cache = json.loads(path.read_text())
    cache["hidden_primary"] = {"status": "online", "serial": "12", "checked_at": stamp}
    cache["delegation"]["ns"] = ["ns1.secondary.example"]
    path.write_text(json.dumps(cache))
    result = dns_status.snapshot(settings, entries, clock.now())
    assert [provider["status"] for provider in result["providers"]] == ["synchronized", "undelegated"]
    assert result["providers"][1]["delegated"] is False


def test_all_direct_ns_online_without_primary_serial_stays_unknown(settings, clock):
    from dataclasses import replace
    from app.public_origins import origin_entries

    settings = replace(
        settings,
        dns_domain="radio.example.test",
        dns_providers=({"name": "Complete secondary", "servers": [
            {"name": "ns1.secondary.example", "address": "9.9.9.9"},
            {"name": "ns2.secondary.example", "address": "1.1.1.1"},
        ]},),
    )
    _primary, entries = origin_entries(settings.public_origins, settings.public_base_url)
    stamp = clock.now().isoformat()
    path = settings.db_path.parent / "dns-observations.json"
    path.write_text(json.dumps({
        "profile": dns_status._profile(settings), "checked_at": stamp, "origins": {},
        "hidden_primary": {"status": "unknown", "serial": None, "checked_at": stamp},
        "delegation": {
            "parent_consensus": True,
            "status": "synchronized",
            "ns": ["ns1.secondary.example", "ns2.secondary.example"],
            "ds_present": False,
            "checked_at": stamp,
        },
        "providers": [{
            "name": "Complete secondary", "status": "synchronized", "delegated": True,
            "servers": [
                {"name": name, "status": "online", "serial": "12", "checked_at": stamp,
                 "last_success_at": stamp, "reason": None}
                for name in ("ns1.secondary.example", "ns2.secondary.example")
            ],
        }],
    }))
    result = dns_status.snapshot(settings, entries, clock.now())
    provider = result["providers"][0]
    assert [server["status"] for server in provider["servers"]] == ["online", "online"]
    assert provider["delegated"] is True
    assert provider["status"] == "unknown"


def test_provider_status_preserves_partial_when_one_verified_ns_is_offline(settings, clock):
    from dataclasses import replace
    from app.public_origins import origin_entries

    settings = replace(settings, dns_domain="radio.example.test", dns_providers=(
        {"name": "Shared secondary", "servers": [
            {"name": "ns1.secondary.example", "address": "9.9.9.9"},
            {"name": "ns2.secondary.example", "address": "1.1.1.1"},
        ]},
    ))
    _primary, entries = origin_entries(settings.public_origins, settings.public_base_url)
    stamp = clock.now().isoformat()
    path = settings.db_path.parent / "dns-observations.json"
    path.write_text(json.dumps({
        "profile": dns_status._profile(settings), "checked_at": stamp, "origins": {},
        "hidden_primary": {"status": "online", "serial": "12", "checked_at": stamp},
        "delegation": {"parent_consensus": True, "status": "synchronized", "ns": ["ns1.secondary.example", "ns2.secondary.example"], "ds_present": False, "checked_at": stamp},
        "providers": [{"name": "Shared secondary", "status": "partial", "delegated": True,
                       "servers": [
                           {"name": "ns1.secondary.example", "status": "online", "serial": "12", "checked_at": stamp, "last_success_at": stamp, "reason": None},
                           {"name": "ns2.secondary.example", "status": "offline", "serial": None, "checked_at": stamp, "last_success_at": None, "reason": "query_failed"},
                       ]}],
    }))
    result = dns_status.snapshot(settings, entries, clock.now())
    assert result["providers"][0]["status"] == "partial"
    assert result["providers"][0]["servers"][1]["status"] == "offline"


def test_two_healthy_providers_keep_ready_when_third_is_down(settings, clock):
    from dataclasses import replace
    from app.public_origins import origin_entries

    names = ["ns1.secondary.example", "ns2.secondary.example", "ns3.secondary.example"]
    settings = replace(settings, dns_domain="radio.example.test", dns_providers=tuple(
        {"name": f"Provider {index}", "servers": [{"name": name, "address": address}]}
        for index, (name, address) in enumerate(zip(names, ("9.9.9.9", "1.1.1.1", "8.8.8.8")), 1)
    ))
    _primary, entries = origin_entries(settings.public_origins, settings.public_base_url)
    stamp = clock.now().isoformat()
    path = settings.db_path.parent / "dns-observations.json"
    path.write_text(json.dumps({
        "profile": dns_status._profile(settings), "checked_at": stamp, "origins": {},
        "hidden_primary": {"status": "online", "serial": "22", "checked_at": stamp},
        "delegation": {"parent_consensus": True, "ds_consensus": True, "status": "synchronized", "ns": names, "ds_present": False, "checked_at": stamp},
        "providers": [
            {"name": "Provider 1", "servers": [{"name": names[0], "status": "online", "serial": "22", "checked_at": stamp, "last_success_at": stamp, "reason": None}]},
            {"name": "Provider 2", "servers": [{"name": names[1], "status": "online", "serial": "22", "checked_at": stamp, "last_success_at": stamp, "reason": None}]},
            {"name": "Provider 3", "servers": [{"name": names[2], "status": "offline", "serial": None, "checked_at": stamp, "last_success_at": None, "reason": "query_failed"}]},
        ],
    }))
    result = dns_status.snapshot(settings, entries, clock.now())
    assert [provider["status"] for provider in result["providers"]] == [
        "synchronized", "synchronized", "offline"
    ]


def test_pending_provider_is_not_part_of_required_delegation(settings, clock):
    from dataclasses import replace
    from app.public_origins import origin_entries

    settings = replace(settings, dns_domain="radio.example.test", dns_providers=(
        {"name": "Ready provider", "servers": [{"name": "ns1.secondary.example", "address": "9.9.9.9"}]},
        {"name": "Pending provider", "pending": True, "servers": []},
    ))
    _primary, entries = origin_entries(settings.public_origins, settings.public_base_url)
    stamp = clock.now().isoformat()
    path = settings.db_path.parent / "dns-observations.json"
    path.write_text(json.dumps({
        "profile": dns_status._profile(settings), "checked_at": stamp, "origins": {},
        "hidden_primary": {"status": "online", "serial": "22", "checked_at": stamp},
        "delegation": {"parent_consensus": True, "ds_consensus": True, "status": "synchronized", "ns": ["ns1.secondary.example"], "ds_present": False, "checked_at": stamp},
        "providers": [{"name": "Ready provider", "servers": [
            {"name": "ns1.secondary.example", "status": "online", "serial": "22", "checked_at": stamp, "last_success_at": stamp, "reason": None}
        ]}],
    }))
    result = dns_status.snapshot(settings, entries, clock.now())
    assert result["providers"][0]["status"] == "synchronized"
    assert result["providers"][1]["status"] == "pending"


def test_stale_dns_snapshot_does_not_report_online(settings, clock):
    from dataclasses import replace
    from app.public_origins import origin_entries

    settings = replace(settings, dns_domain="radio.example.test")
    _primary, entries = origin_entries(settings.public_origins, settings.public_base_url)
    cache_path = settings.db_path.parent / "dns-observations.json"
    cache_path.write_text(json.dumps({
        "profile": dns_status._profile(settings),
        "checked_at": (clock.now() - timedelta(hours=1)).isoformat(),
        "origins": {entries[0]["origin"]: {"status": "online", "checked_at": (clock.now() - timedelta(hours=1)).isoformat()}},
        "hidden_primary": {"status": "online", "serial": "1", "checked_at": (clock.now() - timedelta(hours=1)).isoformat()},
        "providers": [],
        "delegation": {"status": "synchronized", "ns": [], "ds_present": False, "checked_at": (clock.now() - timedelta(hours=1)).isoformat()},
    }))
    result = dns_status.snapshot(settings, entries, clock.now())
    assert result["origins"][0]["status"] == "stale"
    assert result["hidden_primary"]["status"] is None
    assert result["delegation"]["status"] == "unknown"


def test_collect_independent_authorities_and_history(env, admin, clock, monkeypatch):
    from dataclasses import replace

    settings = env.settings
    servers = dict(zip(('one.example', 'two.example', 'three.example'), ('1.1.1.1', '8.8.8.8', '9.9.9.9')))
    settings = replace(settings, dns_domain='radio.example.test', dns_ipv4='8.8.4.4',
                       dns_parent_servers=('1.0.0.1', '8.8.4.4'), dns_primary_address='127.0.0.1',
                       dns_providers=tuple({'name': name, 'servers': [{'name': name, 'address': ip}]}
                                           for name, ip in servers.items()))
    down = set()
    extra = []
    ds = {ip: [] for ip in settings.dns_parent_servers}
    monkeypatch.setattr(env.app.state, 'settings', settings)

    def query(zone, kind, address, recursive):
        assert not recursive
        if address in down:
            raise TimeoutError
        question = {'name': zone, 'type': kind, 'class': 1}
        answer = dict(questions=[question], rcode=0, aa=True, authority=[], answers=[])
        if kind == 'NS':
            referral = address in settings.dns_parent_servers
            answer['aa'] = not referral
            answer['authority' if referral else 'answers'] = [dict(question, data=name) for name in servers]
        elif kind == 'DS':
            if ds[address] is None:
                raise TimeoutError
            if ds[address]:
                answer['answers'] = [dict(question, data=data) for data in ds[address]]
            else:
                answer['authority'] = [dict(question, name='example.test', type='SOA', serial=7)]
        elif kind == 'SOA':
            answer['answers'] = [dict(question, serial=12)]
        elif kind == 'A':
            answer['answers'] = [dict(question, data=settings.dns_ipv4)]
            if address == '8.8.8.8':
                answer['answers'].extend(dict(question, data=ip) for ip in extra)
        return answer

    async def addresses(*args):
        return {'A': {'addresses': [], 'status': 'unknown'}}

    monkeypatch.setattr(dns_probes, 'addresses', addresses)
    monkeypatch.setattr(dns_probes, 'query', query)
    monkeypatch.setattr(dns_probes, '_zone_valid', lambda *_: True)
    monkeypatch.setattr(dns_probes, '_unit_active', lambda *_: True)

    start = clock.now()
    def observe(minutes):
        clock.set(start + timedelta(minutes=minutes))
        url = '/api/admin/settings/origins'
        response = env.client.post(url + '/check')
        assert response.status_code == 200
        snapshot = dns_status.snapshot(settings, [], clock.now())
        cached = env.client.get(url).json()
        for key in ('delegation', 'providers', 'hidden_primary'):
            assert response.json()[key] == cached[key] == snapshot[key]
        return snapshot

    first = observe(0)
    assert first['delegation']['ds_present'] is False
    assert all(p['status'] == 'synchronized' for p in first['providers'])
    down.add('9.9.9.9')
    second = observe(2)['providers']
    assert [p['status'] for p in second] == ['synchronized', 'synchronized', 'offline']
    assert second[2]['servers'][0]['last_success_at'] == to_iso(start)
    down.clear()
    extra.append('192.0.2.10')
    assert observe(4)['providers'][1]['status'] == 'partial'
    extra.clear()
    down.add('127.0.0.1')
    missing = observe(6)
    assert missing['hidden_primary']['service_active'] is True
    assert missing['hidden_primary']['zone_valid'] is True
    assert missing['hidden_primary']['serial'] is None
    copies = missing['providers']
    assert all(p['status'] == 'unknown' and p['servers'][0]['status'] == 'online' for p in copies)
    monkeypatch.setattr(dns_probes, '_unit_active', lambda *_: False)
    assert observe(8)['hidden_primary']['status'] == 'offline'
    down.clear()
    monkeypatch.setattr(dns_probes, '_unit_active', lambda *_: True)
    a = dict(key_tag=42, algorithm=8, digest_type=2, digest='ab' * 32)
    b = dict(a, key_tag=43)
    left, right = settings.dns_parent_servers
    ds[left], ds[right] = [a, b], [b, dict(a, digest='AB' * 32)]
    matching = observe(10)
    assert matching['delegation']['ds_present'] is True
    assert matching['delegation']['status'] == 'synchronized'
    for minute, records in enumerate(([a], [a, dict(b, algorithm=13)], [a, dict(b, digest='cd'*32)],
                                      [a, dict(b, digest_type=3)], [], None, [a, dict(b, digest='')]), 11):
        ds[right] = records
        result = observe(minute)
        assert result['delegation']['status'] != 'synchronized'
        assert result['delegation']['ds_present'] is None
        assert all(p['status'] != 'synchronized' for p in result['providers'])

    ds[right] = [a, b]
    original = dns_probes._query
    stalled = {'9.9.9.9'}
    async def stall(zone, kind, server, semaphore, recursive=False):
        if server in stalled:
            await asyncio.Event().wait()
        return await original(zone, kind, server, semaphore, recursive)

    monkeypatch.setattr(dns_probes, '_query', stall)
    monkeypatch.setattr(dns_status, 'CHECK_TIMEOUT', 0.25)
    latest = observe(18)['providers']
    assert [p['status'] for p in latest] == ['synchronized', 'synchronized', 'unknown']
    assert latest[0]['servers'][0]['last_success_at'] == to_iso(clock.now())
    pending = latest[2]['servers'][0]
    assert pending['reason'] == 'check_timeout' and pending['serial'] is None
    assert pending['last_success_at'] == to_iso(start + timedelta(minutes=17))
    clock.advance(901)
    stale = env.client.get('/api/admin/settings/origins').json()
    assert stale['delegation']['status'] == 'unknown'
    assert all(p['status'] == 'unknown' for p in stale['providers'])
    assert stale['providers'][0]['servers'][0]['last_success_at'] == to_iso(start + timedelta(minutes=18))
    stalled.clear()
    stalled.add(right)
    incomplete = observe(35)
    assert incomplete['delegation']['status'] == 'unknown'
    assert incomplete['delegation']['ns'] == sorted(servers)
    assert all(p['status'] == 'partial' and p['servers'][0]['status'] == 'online'
               for p in incomplete['providers'])
    stalled.clear()
    assert all(p['status'] == 'synchronized' for p in observe(36)['providers'])


def test_https_stopped_station_and_short_stream(monkeypatch):
    station = {'desired': 'stopped', 'status': 'off'}
    paths = []
    audio = b'html error'

    def fetch(host, ip, path, limit):
        assert host == 'radio.example.test' and ip == '8.8.4.4'
        paths.append(path)
        mime, body = {
            '/api/public/now-playing': ('application/json', json.dumps({'station': station}).encode()),
            '/': ('text/html', b'<html><div id="root"></div></html>'),
            '/radio.mp3': ('audio/mpeg', audio),
        }[path]
        if path == '/radio.mp3':
            assert limit <= 4096
        return 200, mime, body, '2030-01-01T00:00:00.000Z'

    monkeypatch.setattr(dns_probes, '_fetch', fetch)

    def probe():
        return asyncio.run(dns_probes.website('radio.example.test', '8.8.4.4', asyncio.Semaphore(1)))

    status, detail = probe()
    assert status == 'online' and detail['broadcast']['stream_ok'] is None and '/radio.mp3' not in paths
    assert detail['certificate_expires_at'] == '2030-01-01T00:00:00.000Z'
    assert detail['certificate_status'] == 'valid'
    station.update(desired='playing', status='on_air')
    # The origin remains available; only the broadcast observation degrades.
    assert probe()[0] == 'online'
    assert probe()[1]['broadcast']['state'] == 'degraded'
    audio = b'\xff\xfb\x90\x00' + bytes(413)
    assert probe()[1]['broadcast'] == {
        'state': 'on_air', 'desired': 'playing', 'status': 'on_air', 'stream_ok': True,
    }


def test_dns_peer_and_question_match():
    import pytest

    assert not dns_probes._peer_matches('192.0.2.10', ('192.0.2.11', 53))
    assert not dns_probes._peer_matches('192.0.2.10', ('192.0.2.10', 123))
    with pytest.raises(ValueError):
        dns_probes._validate_question({'questions': [{'name': 'other.example', 'type': 'A', 'class': 1}]},
                                      'radio.example.test', 'A')
