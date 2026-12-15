"""Bounded DNS/HTTPS/topology monitor with an atomic, secret-free snapshot."""

from __future__ import annotations

import asyncio
import hashlib
import ipaddress
import json
import os
import re
import stat
from datetime import timedelta
from pathlib import Path

from . import dns_probes, dnshe
from .util import ApiError, atomic_write_text, parse_iso, to_iso

CHECK_TIMEOUT = 18.0
MAX_AGE = timedelta(minutes=15)
MIN_INTERVAL = timedelta(seconds=30)
_SERIAL = re.compile(r"^[0-9]{1,10}$")
_REASONS = {
    "query_failed", "not_authoritative", "primary_serial_unknown", "serial_mismatch",
    "ns_rrset_mismatch", "apex_a_mismatch", "apex_address_unconfigured", "ns_rrset_missing",
    "soa_owner_mismatch", "service_inactive", "zone_file_unavailable", "check_timeout",
    "check_failed", "cancelled", "https_probe_failed", "dns_resolver_failed",
}


def _utc_timestamp(value, now) -> str | None:
    if not isinstance(value, str) or not _is_fresh(value, now):
        return None
    parsed = parse_iso(value)
    return to_iso(parsed) if parsed else None


def _safe_serial(value) -> str | None:
    text = str(value) if isinstance(value, (int, str)) and not isinstance(value, bool) else ""
    return text if _SERIAL.fullmatch(text) and int(text) < 2**32 else None


def _historical_timestamp(value, now) -> str | None:
    """Validate a last-success timestamp without confusing it with freshness."""

    parsed = parse_iso(value) if isinstance(value, str) else None
    return to_iso(parsed) if parsed is not None and parsed <= now else None


def _is_ipv4(value: str) -> bool:
    try:
        return isinstance(ipaddress.ip_address(value), ipaddress.IPv4Address)
    except ValueError:
        return False


def _safe_detail(value) -> dict:
    if not isinstance(value, dict):
        return {}
    result: dict = {}
    for family in ("A", "AAAA"):
        record = value.get(family)
        if not isinstance(record, dict):
            continue
        status = record.get("status")
        if status not in {"online", "offline", "unknown"}:
            status = "unknown"
        addresses = []
        for candidate in record.get("addresses", []):
            if not isinstance(candidate, str):
                continue
            try:
                parsed = ipaddress.ip_address(candidate)
            except ValueError:
                continue
            if (family == "A") == (parsed.version == 4):
                addresses.append(str(parsed))
        result[family] = {"status": status, "addresses": sorted(set(addresses))}
    https = value.get("https")
    if isinstance(https, dict):
        result["https"] = {}
        for field in ("http_status", "page_status"):
            code = https.get(field)
            result["https"][field] = code if isinstance(code, int) and 100 <= code <= 599 else None
        expiry = https.get("certificate_expires_at")
        result["https"]["certificate_expires_at"] = to_iso(parse_iso(expiry)) if isinstance(expiry, str) else None
        state = https.get("certificate_status")
        result["https"]["certificate_status"] = (
            state if state in {"valid", "expiring", "expired", "invalid", "unknown"} else None
        )
        if "connection_status" in https:
            connection = https.get("connection_status")
            result["https"]["connection_status"] = (
                connection if connection in {"ok", "error", "timeout", "unknown"} else "unknown"
            )
        if "error" in https:
            error = https.get("error")
            result["https"]["error"] = (
                error if error in {
                    "certificate_expired", "certificate_invalid",
                    "connection_failed", "connection_timeout",
                } else None
            )
    dns = value.get("dns")
    if isinstance(dns, dict):
        state = dns.get("status")
        mismatch = dns.get("mismatch")
        expected_ipv4 = dns.get("expected_ipv4")
        result["dns"] = {
            "status": state if state in {"ok", "mismatch", "unconfigured", "unknown"} else "unknown",
            "mismatch": mismatch if isinstance(mismatch, bool) else None,
            "expected_ipv4": (
                expected_ipv4
                if isinstance(expected_ipv4, str) and _is_ipv4(expected_ipv4)
                else None
            ),
        }
    for field in ("page", "api"):
        check = value.get(field)
        if not isinstance(check, dict):
            continue
        state = check.get("status")
        code = check.get("http_status")
        result[field] = {
            "status": (
                state
                if state in {"ok", "http_error", "invalid", "unavailable", "unknown"}
                else "unknown"
            ),
            "http_status": code if isinstance(code, int) and 100 <= code <= 599 else None,
        }
    broadcast = value.get("broadcast")
    if isinstance(broadcast, dict):
        state = broadcast.get("state")
        desired = broadcast.get("desired")
        status = broadcast.get("status")
        stream = broadcast.get("stream_ok")
        result["broadcast"] = {
            "state": state if state in {
                "no_stations", "on_air", "stopped", "unavailable", "degraded", "unknown",
            } else "unknown",
            "desired": desired if desired in {"playing", "stopped"} else None,
            "status": status if status in dns_probes.BROADCAST_STATUSES else None,
            "stream_ok": stream if isinstance(stream, bool) else None,
        }
        if any(
            key in broadcast
            for key in ("stations_total", "on_air", "stopped", "unavailable", "unknown")
        ):
            for field in ("stations_total", "on_air", "stopped", "unavailable", "unknown"):
                count = broadcast.get(field)
                result["broadcast"][field] = (
                    count
                    if isinstance(count, int) and not isinstance(count, bool) and 0 <= count <= 1_000_000
                    else 0
                )
        raw_streams = broadcast.get("streams")
        if isinstance(raw_streams, dict):
            result["broadcast"]["streams"] = {}
            for field in ("checked", "ok", "failed", "unavailable", "not_checked"):
                count = raw_streams.get(field)
                result["broadcast"]["streams"][field] = (
                    count
                    if isinstance(count, int)
                    and not isinstance(count, bool)
                    and 0 <= count <= 1_000_000
                    else 0
                )
        raw_stations = broadcast.get("stations")
        if isinstance(raw_stations, list):
            safe_stations = []
            for item in raw_stations[:1000]:
                if not isinstance(item, dict):
                    continue
                slug = item.get("slug")
                if not (
                    isinstance(slug, str)
                    and re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,30}[a-z0-9])?", slug)
                ):
                    slug = None
                station_desired = item.get("desired")
                station_status = item.get("status")
                stream_ok = item.get("stream_ok")
                stream_status = item.get("stream_status")
                if stream_ok is not True and stream_ok is not False:
                    stream_ok = None
                if stream_status not in {"ok", "failed", "unavailable", "not_checked"}:
                    stream_status = "not_checked"
                visible = item.get("visible")
                safe_stations.append(
                    {
                        "slug": slug,
                        "visible": visible if isinstance(visible, bool) else False,
                        "desired": (
                            station_desired
                            if station_desired in {"playing", "stopped"}
                            else None
                        ),
                        "status": (
                            station_status
                            if station_status in dns_probes.BROADCAST_STATUSES
                            else None
                        ),
                        "stream_ok": stream_ok,
                        "stream_status": stream_status,
                    }
                )
            result["broadcast"]["stations"] = safe_stations
    observers = value.get("observers")
    if isinstance(observers, list):
        result["observers"] = [_safe_observer(item) for item in observers]
    return result


def _safe_observer(value) -> dict:
    """Keep the configured resolver identity next to its A/AAAA answers."""

    result = _safe_detail(value)
    if isinstance(value, dict):
        server = value.get("server")
        if isinstance(server, str):
            try:
                result["server"] = str(ipaddress.ip_address(server))
            except ValueError:
                if dns_probes.valid_hostname(server):
                    result["server"] = server.rstrip(".").lower()
    return result


def _safe_topology(data, settings, now) -> dict:
    fallback = _empty_topology(settings)
    hidden = data.get("hidden_primary") if isinstance(data.get("hidden_primary"), dict) else {}
    hidden_stamp = _utc_timestamp(hidden.get("checked_at"), now)
    hidden_status = hidden.get("status") if hidden.get("status") in {"online", "offline", "unknown"} else "unknown"
    fallback["hidden_primary"] = {
        "status": hidden_status if hidden_stamp else None,
        "serial": _safe_serial(hidden.get("serial")) if hidden_stamp else None,
        "checked_at": hidden_stamp,
        "zone_modified_at": _historical_timestamp(hidden.get("zone_modified_at"), now),
    }
    for field in ("service_active", "zone_valid"):
        value = hidden.get(field)
        fallback["hidden_primary"][field] = value if hidden_stamp and isinstance(value, bool) else None

    raw_delegation = data.get("delegation") if isinstance(data.get("delegation"), dict) else {}
    delegation_stamp = _utc_timestamp(raw_delegation.get("checked_at"), now)
    ns = []
    if isinstance(raw_delegation.get("ns"), list):
        for name in raw_delegation["ns"]:
            if isinstance(name, str) and dns_probes.valid_hostname(name):
                canonical = name.rstrip(".").lower()
                if canonical not in ns:
                    ns.append(canonical)
    configured_ns = {
        str(server.get("name", "")).rstrip(".").lower()
        for provider in settings.dns_providers
        if not provider.get("pending")
        for server in provider.get("servers", ())
        if isinstance(server, dict)
    }
    # ``parent_consensus`` is a fact recorded by the boundary probe. It means
    # every configured parent observer returned the same exact-owner RRset;
    # it does not mean that RRset contains every configured secondary.
    parent_consensus = raw_delegation.get("parent_consensus") is True
    ds_known = (raw_delegation.get('ds_consensus') is True
                and isinstance(raw_delegation.get('ds_present'), bool))
    disagreement = raw_delegation.get("disagreement") is True
    if delegation_stamp and disagreement:
        delegation_status = "partial"
    elif not delegation_stamp or not parent_consensus or not ds_known:
        delegation_status = "unknown"
    elif not ns:
        delegation_status = "offline"
    elif configured_ns and set(ns) == configured_ns:
        delegation_status = "synchronized"
    elif configured_ns and set(ns) & configured_ns:
        delegation_status = "partial"
    elif configured_ns:
        delegation_status = "undelegated"
    else:
        delegation_status = "unknown"
    fallback["delegation"] = {
        "status": delegation_status if delegation_stamp else "unknown",
        "ns": ns if delegation_stamp else [],
        "ds_present": raw_delegation.get("ds_present") if delegation_stamp and ds_known else None,
        "checked_at": delegation_stamp,
    }

    configured = {provider["name"]: provider for provider in fallback["providers"]}
    raw_providers = data.get("providers") if isinstance(data.get("providers"), list) else []
    observed = {item.get("name"): item for item in raw_providers if isinstance(item, dict)}
    delegation_ready = parent_consensus and delegation_stamp is not None
    primary_serial = fallback["hidden_primary"]["serial"]
    primary_ready = fallback["hidden_primary"]["status"] == "online" and primary_serial is not None
    parent_known = delegation_ready and bool(ns)
    for name, provider in configured.items():
        raw_provider = observed.get(name, {})
        raw_servers = {server.get("name"): server for server in raw_provider.get("servers", []) if isinstance(server, dict)}
        safe_servers = []
        for server in provider["servers"]:
            raw = raw_servers.get(server["name"], {})
            stamp = _utc_timestamp(raw.get("checked_at"), now)
            state = raw.get("status") if raw.get("status") in {"online", "offline", "lagging", "partial", "unknown"} else None
            serial = _safe_serial(raw.get("serial"))
            last_success = _historical_timestamp(raw.get("last_success_at"), now)
            reason = raw.get("reason") if raw.get("reason") in _REASONS else None
            safe_servers.append({
                "name": server["name"],
                "status": state if stamp else None,
                "serial": serial if stamp else None,
                "checked_at": stamp,
                "last_success_at": last_success,
                "reason": reason,
            })
        names = {server["name"].rstrip(".").lower() for server in safe_servers}
        overlap = names & set(ns)
        delegated = (
            True if names and names <= set(ns) and parent_known
            else False if names and parent_known and not overlap
            else None
        )
        states = {server["status"] for server in safe_servers}
        if provider["status"] == "pending":
            status = "pending"
        elif delegated is False:
            status = "undelegated"
        elif not names:
            status = "unknown"
        elif states == {"offline"}:
            status = "offline"
        elif "partial" in states or ("offline" in states and states != {"offline"}):
            status = "partial"
        elif not primary_ready:
            # Servers can be serving the last copy while current primary
            # health/serial is unknown. Preserve server facts, not sync status.
            status = "unknown"
        elif not parent_known:
            status = "partial" if "online" in states else "unknown"
        elif delegated is not True:
            status = "partial" if overlap else "unknown"
        elif states == {"lagging"}:
            status = "lagging"
        elif ds_known and not disagreement and states == {"online"} and all(
            s["serial"] == primary_serial and not s["reason"] for s in safe_servers
        ):
            status = "synchronized"
        elif "online" in states or "lagging" in states:
            status = "partial"
        else:
            status = "unknown"
        provider.update(status=status, delegated=delegated, servers=safe_servers)
    return fallback


def _path(settings):
    return settings.db_path.parent / "dns-observations.json"


def _profile(settings) -> str:
    values = {
        "domain": settings.dns_domain,
        "ipv4": settings.dns_ipv4,
        "parents": settings.dns_parent_servers,
        "providers": settings.dns_providers,
        "primary_address": settings.dns_primary_address,
        "primary_unit": settings.dns_primary_unit,
        "zone_file": str(settings.dns_zone_file) if settings.dns_zone_file else None,
        "resolvers": settings.dns_resolvers,
        "origins": settings.public_origins,
    }
    serialized = json.dumps(values, sort_keys=True, separators=(",", ":"), default=list)
    return hashlib.sha256(serialized.encode("utf-8")).hexdigest()


def _load(settings) -> dict:
    try:
        raw = json.loads(_path(settings).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if isinstance(raw, dict) and raw.get("profile") == _profile(settings):
        return raw
    return {}


def _is_fresh(stamp, now, maximum=MAX_AGE) -> bool:
    parsed = parse_iso(stamp) if isinstance(stamp, str) else None
    return parsed is not None and timedelta() <= now - parsed <= maximum


def _empty_topology(settings) -> dict:
    return {
        "hidden_primary": {"status": None, "serial": None, "checked_at": None},
        "delegation": {"status": "unknown", "ns": [], "ds_present": None, "checked_at": None},
        "providers": [
            {
                "name": provider["name"],
                "status": "pending" if provider.get("pending") else "unknown",
                "delegated": None,
                "servers": [
                    {
                        "name": server["name"],
                        "status": None,
                        "serial": None,
                        "checked_at": None,
                        "last_success_at": None,
                        "reason": None,
                    }
                    for server in provider.get("servers", ())
                ],
            }
            for provider in settings.dns_providers
        ],
    }


def primary_verified(settings, origin: str, now) -> bool | None:
    """Whether a configured monitor confirms this origin as a healthy HTTPS site.

    ``None`` means the monitor is not configured at all, so the request cannot be
    judged here and the UI remains responsible for hiding the action. Any
    partial configuration is treated as active and fails closed: only a fresh
    online observation with explicit, valid DNS, API, page and TLS/HTTPS
    checks at 200 and a verified certificate is eligible. Missing or legacy
    partial detail fields are never treated as verified.
    """

    if not settings.dns_domain and not settings.dns_ipv4:
        return None
    data = _load(settings)
    observation = (data.get("origins") or {}).get(origin)
    if not isinstance(observation, dict) or not _is_fresh(observation.get("checked_at"), now):
        return False
    if observation.get("status") != "online":
        return False
    raw_detail = observation.get("detail")
    if not isinstance(raw_detail, dict):
        return False
    raw_https = raw_detail.get("https")
    if not isinstance(raw_https, dict):
        return False
    raw_error = raw_https.get("error")
    if raw_error is not None and raw_error not in {
        "certificate_expired",
        "certificate_invalid",
        "connection_failed",
        "connection_timeout",
    }:
        return False
    detail = _safe_detail(raw_detail)
    https = detail.get("https")
    if not isinstance(https, dict):
        return False
    if https.get("http_status") != 200 or https.get("page_status") != 200:
        return False
    if https.get("connection_status") != "ok":
        return False
    if https.get("certificate_status") not in {"valid", "expiring"}:
        return False
    if "error" not in https or https.get("error") is not None:
        return False
    expiry_text = https.get("certificate_expires_at")
    expiry = parse_iso(expiry_text) if isinstance(expiry_text, str) else None
    if expiry is None or expiry <= now:
        return False
    dns = detail.get("dns")
    if not isinstance(dns, dict) or dns.get("status") != "ok":
        return False
    if dns.get("mismatch") is not False:
        return False
    expected = dns.get("expected_ipv4")
    if not isinstance(expected, str) or not _is_ipv4(expected):
        return False
    for field in ("page", "api"):
        check = detail.get(field)
        if not isinstance(check, dict):
            return False
        if check.get("status") != "ok" or check.get("http_status") != 200:
            return False
    return True

def snapshot(settings, entries, now) -> dict:
    """Build the frontend DTO from fresh observations only; never probe on GET."""

    data = _load(settings)
    result = _safe_topology(data, settings, now)
    origins = []
    observed_origins = data.get("origins", {}) if isinstance(data.get("origins"), dict) else {}
    for entry in entries:
        observation = observed_origins.get(str(entry["origin"]), {})
        if not isinstance(observation, dict):
            observation = {}
        checked_at = _historical_timestamp(observation.get("checked_at"), now)
        status = observation.get("status", "unknown") if checked_at else "unknown"
        if checked_at and not _is_fresh(checked_at, now):
            status = "stale"
        if status not in {
            "online", "dns_error", "https_error", "page_error", "api_error",
            "degraded", "offline", "unknown", "stale",
        }:
            status = "unknown"
        origins.append({**entry, "status": status, "checked_at": checked_at,
                        "last_success_at": _historical_timestamp(observation.get("last_success_at"), now),
                        "detail": _safe_detail(observation.get("detail", {}))})
    result["origins"] = origins
    result["registration"] = dnshe.registration(
        settings.dns_domain, settings.dns_registration_file, now
    )
    return result


def _answers(value: dict) -> dict:
    """Compare the required IPv4 answer without the observer identity wrapper.

    Observers may legitimately disagree about optional AAAA data on an
    IPv4-only installation; that is shown in the detail but is not an outage.
    """

    return {"A": value.get("A")}


async def _check_origin(origin: str, settings, semaphore) -> dict:
    host = origin.removeprefix("https://")
    local, *observers = await asyncio.gather(*(
        dns_probes.addresses(host, server, semaphore)
        for server in (None, *settings.dns_resolvers)
    ))
    details = {**local, "observers": observers,
               "broadcast": {"state": "unknown", "desired": None, "status": None, "stream_ok": None}}
    expected = settings.dns_ipv4
    addresses = local["A"]["addresses"]
    if local["A"]["status"] == "unknown":
        status = "unknown"
    elif not addresses or (expected and expected not in addresses):
        status = "dns_error"
    elif not expected:
        status = "unknown"
    else:
        status, website_detail = await dns_probes.website(host, expected, semaphore)
        details["broadcast"] = website_detail.pop(
            "broadcast", {"state": "unknown", "desired": None, "status": None, "stream_ok": None}
        )
        details["https"] = website_detail
        if status == "online" and addresses != [expected]:
            status = "degraded"
    # A blank AAAA RRset is normal for an IPv4-only installation. Only the
    # configured IPv4 answer is required, so optional IPv6 observations stay
    # visible in the detail without changing availability.
    if any(_answers(observer) != _answers(local) for observer in observers):
        status = "degraded"
    return {"status": status, "detail": details}



def write_snapshot(path, text: str) -> None:
    """Persist the observation snapshot atomically as a 0600 regular file.

    ``atomic_write_text`` preserves an existing file's mode; a legacy snapshot
    created with looser permissions must still end up private. Symlinked or
    non-regular targets are refused instead of followed.
    """

    path = Path(path)
    try:
        before = os.lstat(path)
    except FileNotFoundError:
        before = None
    if before is not None and (
        stat.S_ISLNK(before.st_mode) or not stat.S_ISREG(before.st_mode)
    ):
        raise OSError("observation snapshot path is not a regular file")
    atomic_write_text(path, text, default_mode=0o600)
    flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(path, flags)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise OSError("observation snapshot path is not a regular file")
        os.fchmod(fd, 0o600)
    finally:
        os.close(fd)

async def collect(settings, now) -> None:
    """Take one locked, bounded pass and atomically persist completed observations."""
    import fcntl

    path = _path(settings)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.with_suffix(".lock").open("a", encoding="ascii") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ApiError(409, "check_in_progress", "Проверка уже идёт.") from None
        previous = _load(settings)
        if _is_fresh(previous.get("checked_at"), now, MIN_INTERVAL):
            return
        origins = settings.public_origins if settings.public_base_url.startswith("https://") else ()
        semaphore = asyncio.Semaphore(8)
        jobs = {
            origin: asyncio.create_task(_check_origin(origin, settings, semaphore))
            for origin in origins
        }
        topology = _empty_topology(settings)
        jobs["_topology"] = asyncio.create_task(
            dns_probes.topology(settings, now, semaphore, observations=topology)
        )
        try:
            await asyncio.wait(jobs.values(), timeout=CHECK_TIMEOUT)
        finally:
            for task in jobs.values():
                if not task.done():
                    task.cancel()
            await asyncio.gather(*jobs.values(), return_exceptions=True)
        results = {}
        for key, task in jobs.items():
            if key == '_topology':
                if not task.cancelled() and task.exception() is None:
                    topology = task.result()
                continue
            if task.cancelled():
                result = {"status": "unknown", "detail": {"reason": "check_timeout"}}
            else:
                try:
                    result = task.result()
                except Exception:  # noqa: BLE001 - never advertise a failed probe as healthy.
                    result = {"status": "unknown", "detail": {"reason": "check_failed"}}
            old = previous.get("origins", {}).get(key, {})
            last = to_iso(now) if result["status"] == "online" else _historical_timestamp(old.get("last_success_at"), now)
            results[key] = {**result, "checked_at": to_iso(now), "last_success_at": last}
        # Preserve history only. Never reuse a previous success as a fresh probe.
        previous_providers = {item["name"]: item for item in _safe_topology(previous, settings, now)["providers"]}
        for provider in topology.get("providers", []):
            old = previous_providers.get(provider.get("name"), {})
            old_servers = {server.get("name"): server for server in old.get("servers", [])}
            for server in provider.get("servers", []):
                if not server.get("last_success_at"):
                    server["last_success_at"] = old_servers.get(server["name"], {}).get("last_success_at")
        data = {
            "profile": _profile(settings),
            "checked_at": to_iso(now),
            "origins": results,
            **topology,
        }
        write_snapshot(path, json.dumps(data, separators=(",", ":")))


if __name__ == "__main__":
    from .config import Settings
    from .util import utcnow

    asyncio.run(collect(Settings.from_env(), utcnow()))
