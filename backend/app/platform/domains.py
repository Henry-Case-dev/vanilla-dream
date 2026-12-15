"""Platform domains/availability monitor.

Reuses the existing DNS/topology probes and the sanitized DTO from
``app.dns_status``, but checks the platform origin (SPA + public station list)
instead of the removed single-station root endpoints. It therefore works with
zero stations configured.
"""

from __future__ import annotations

import asyncio
import http.client
import json
import os
import socket
import ssl
from datetime import datetime

from app import dns_probes, dns_status, dnshe
from app.util import ApiError, atomic_write_text, to_iso

from . import db, origins

PAGE_PATHS = ("/", "/api/public/stations")


def _path(settings):
    return settings.db_path.parent / "dns-observations.json"


def _resolved_for_snapshot(settings, conn=None) -> dict:
    if conn is not None:
        return origins.resolve(conn, settings)
    opened = db.open_db(settings)
    try:
        return origins.resolve(opened, settings)
    finally:
        opened.close()


def _entries_for_snapshot(settings, conn=None):
    resolved = _resolved_for_snapshot(settings, conn)
    return resolved["primary_id"], resolved["origins"], resolved


def snapshot(settings, now: datetime, conn=None) -> dict:
    try:
        primary_id, entries, resolved = _entries_for_snapshot(settings, conn)
    except Exception:  # noqa: BLE001 - configuration fallback must not break GET
        resolved = origins.resolve(None, settings)
        primary_id, entries = resolved["primary_id"], resolved["origins"]
    data = dns_status.snapshot(settings, entries, now)
    return {
        "primary_id": primary_id,
        "primary": resolved["primary"],
        "primary_url": resolved["primary_url"],
        "reserve": resolved["reserve"],
        "reserve_url": resolved["reserve_url"],
        "allowlist": list(resolved["allowlist"]),
        "roles": resolved["origins"],
        "config_only": True,
        **data,
        "configured": {
            "public_base_url": resolved["primary"],
            "public_primary_url": resolved["primary"],
            "public_origins": list(resolved["allowlist"]),
            "dns_domain": settings.dns_domain or None,
            "monitoring_configured": bool(settings.dns_domain or settings.dns_ipv4),
            "requires_station": False,
        },
    }


async def _get_site(host: str, address: str, path: str, limit: int, semaphore):
    async with semaphore:
        return await asyncio.wait_for(
            asyncio.to_thread(dns_probes._fetch, host, address, path, limit),
            dns_probes.DNS_TIMEOUT + 1,
        )


def _certificate_state(expiry: str | None) -> str:
    return dns_probes.certificate_status(expiry)


async def _probe(host: str, address: str, path: str, limit: int, semaphore) -> dict:
    """Observe one HTTPS path, separating certificate, connection and HTTP facts."""

    try:
        code, mime, body, expiry = await _get_site(host, address, path, limit, semaphore)
    except ssl.SSLCertVerificationError as exc:
        expired = getattr(exc, "verify_code", None) == 10 or "expired" in str(exc).lower()
        return {
            "kind": "certificate",
            "connection_status": "error",
            "certificate_status": "expired" if expired else "invalid",
            "certificate_expires_at": None,
            "error": "certificate_expired" if expired else "certificate_invalid",
            "http_status": None,
        }
    except (asyncio.TimeoutError, TimeoutError, socket.timeout):
        return {
            "kind": "timeout",
            "connection_status": "timeout",
            "certificate_status": "unknown",
            "certificate_expires_at": None,
            "error": "connection_timeout",
            "http_status": None,
        }
    except (ssl.SSLError, OSError):
        return {
            "kind": "connection",
            "connection_status": "error",
            "certificate_status": "unknown",
            "certificate_expires_at": None,
            "error": "connection_failed",
            "http_status": None,
        }
    except (http.client.HTTPException, ValueError):
        return {
            "kind": "invalid",
            "connection_status": "unknown",
            "certificate_status": "unknown",
            "certificate_expires_at": None,
            "error": None,
            "http_status": None,
        }
    certificate_status = _certificate_state(expiry)
    return {
        "kind": "response",
        "connection_status": "ok",
        "certificate_status": certificate_status,
        "certificate_expires_at": expiry if isinstance(expiry, str) else None,
        "error": "certificate_expired" if certificate_status == "expired" else None,
        "http_status": code,
        "mime": mime,
        "body": body,
    }


def _page_result(probe: dict) -> dict:
    if probe["kind"] != "response":
        status = "invalid" if probe["kind"] == "invalid" else "unavailable"
        return {"status": status, "http_status": None}
    code = probe.get("http_status")
    if code != 200:
        return {"status": "http_error", "http_status": code}
    mime = probe.get("mime")
    body = probe.get("body")
    if mime != "text/html" or not isinstance(body, (bytes, bytearray)) or b'id="root"' not in body:
        return {"status": "invalid", "http_status": code}
    return {"status": "ok", "http_status": code}


def _broadcast_summary(stations: list) -> dict:
    on_air = stopped = unavailable = unknown = 0
    for station in stations:
        if not isinstance(station, dict):
            unknown += 1
            continue
        desired = station.get("desired") if station.get("desired") in {"playing", "stopped"} else None
        status = station.get("status") if station.get("status") in dns_probes.BROADCAST_STATUSES else None
        if desired == "stopped" or status == "off":
            stopped += 1
        elif status == "on_air":
            on_air += 1
        elif status in {"starting", "no_music", "reconnecting", "error"}:
            unavailable += 1
        else:
            unknown += 1
    total = on_air + stopped + unavailable + unknown
    if total == 0:
        state = "no_stations"
    elif unavailable > 0:
        state = "degraded" if (on_air > 0 or stopped > 0) else "unavailable"
    elif on_air > 0:
        state = "on_air"
    elif stopped > 0:
        state = "stopped"
    else:
        state = "unknown"
    return {
        "state": state,
        "stations_total": total,
        "on_air": on_air,
        "stopped": stopped,
        "unavailable": unavailable,
        "unknown": unknown,
        "desired": None,
        "status": None,
        "stream_ok": None,
    }


def _api_result(probe: dict) -> tuple[dict, dict]:
    unknown_broadcast = {
        "state": "unknown",
        "stations_total": 0,
        "on_air": 0,
        "stopped": 0,
        "unavailable": 0,
        "unknown": 0,
        "desired": None,
        "status": None,
        "stream_ok": None,
    }
    if probe["kind"] != "response":
        status = "invalid" if probe["kind"] == "invalid" else "unavailable"
        return {"status": status, "http_status": None}, unknown_broadcast
    code = probe.get("http_status")
    if code != 200:
        return {"status": "http_error", "http_status": code}, unknown_broadcast
    if probe.get("mime") != "application/json":
        return {"status": "invalid", "http_status": code}, unknown_broadcast
    try:
        body = probe.get("body")
        if isinstance(body, (bytes, bytearray)):
            parsed = json.loads(body)
        else:
            raise ValueError("invalid payload")
    except (ValueError, TypeError):
        return {"status": "invalid", "http_status": code}, unknown_broadcast
    if not isinstance(parsed, dict) or not isinstance(parsed.get("stations"), list):
        return {"status": "invalid", "http_status": code}, unknown_broadcast
    return {"status": "ok", "http_status": code}, _broadcast_summary(parsed["stations"])


def _combine_https(page_probe: dict, api_probe: dict) -> dict:
    probes = (page_probe, api_probe)
    expiry = next(
        (
            probe.get("certificate_expires_at")
            for probe in probes
            if isinstance(probe.get("certificate_expires_at"), str)
        ),
        None,
    )
    certificate_status = "unknown"
    for state in ("invalid", "expired"):
        if any(probe.get("certificate_status") == state for probe in probes):
            certificate_status = state
            break
    if certificate_status == "unknown":
        for probe in probes:
            state = probe.get("certificate_status")
            if state in {"valid", "expiring"}:
                certificate_status = state
                break
        if certificate_status == "unknown" and expiry is not None:
            certificate_status = _certificate_state(expiry)
    error = None
    if certificate_status in {"invalid", "expired"}:
        error = "certificate_expired" if certificate_status == "expired" else "certificate_invalid"
    elif any(probe.get("error") == "connection_timeout" for probe in probes):
        error = "connection_timeout"
    elif any(probe.get("error") == "connection_failed" for probe in probes):
        error = "connection_failed"
    connection_statuses = {probe.get("connection_status", "unknown") for probe in probes}
    if "error" in connection_statuses:
        connection_status = "error"
    elif "timeout" in connection_statuses:
        connection_status = "timeout"
    elif connection_statuses == {"ok"}:
        connection_status = "ok"
    else:
        connection_status = "unknown"
    return {
        "connection_status": connection_status,
        "certificate_status": certificate_status,
        "certificate_expires_at": expiry,
        "error": error,
        "http_status": api_probe.get("http_status"),
        "page_status": page_probe.get("http_status"),
    }


async def _check_origin(origin: str, settings, semaphore) -> dict:
    host = origin.removeprefix("https://")
    local, *observers = await asyncio.gather(
        *(
            dns_probes.addresses(host, server, semaphore)
            for server in (None, *settings.dns_resolvers)
        )
    )
    expected = settings.dns_ipv4
    addresses = local["A"]["addresses"]
    observer_mismatch = any(
        dns_status._answers(observer) != dns_status._answers(local)
        for observer in observers
    )
    if local["A"]["status"] == "unknown":
        dns_state = "unknown"
    elif not expected:
        dns_state = "unconfigured"
    elif not addresses or expected not in addresses or addresses != [expected] or observer_mismatch:
        dns_state = "mismatch"
    else:
        dns_state = "ok"
    detail: dict = {
        "http_status": None,
        "page_status": None,
        "A": local["A"],
        "AAAA": local["AAAA"],
        "observers": observers,
        "dns": {
            "status": dns_state,
            "mismatch": dns_state == "mismatch",
            "expected_ipv4": expected or None,
        },
        "https": {
            "connection_status": "unknown",
            "error": None,
            "http_status": None,
            "page_status": None,
            "certificate_expires_at": None,
            "certificate_status": "unknown",
        },
        "page": {"status": "unknown", "http_status": None},
        "api": {"status": "unknown", "http_status": None},
        "broadcast": _broadcast_summary([]),
    }
    detail["broadcast"]["state"] = "unknown"
    if local["A"]["status"] == "unknown" or not expected:
        status = "unknown"
    elif not addresses or expected not in addresses:
        status = "dns_error"
    else:
        page_probe, api_probe = await asyncio.gather(
            _probe(host, expected, "/", 4096, semaphore),
            _probe(host, expected, "/api/public/stations", 1024 * 1024, semaphore),
        )
        https = _combine_https(page_probe, api_probe)
        page = _page_result(page_probe)
        api, broadcast = _api_result(api_probe)
        detail["https"] = https
        detail["page"] = page
        detail["api"] = api
        detail["broadcast"] = broadcast
        detail["http_status"] = https["http_status"]
        detail["page_status"] = https["page_status"]
        if (
            https["connection_status"] in {"error", "timeout"}
            or https["certificate_status"] in {"invalid", "expired"}
            or https["error"] in {
                "certificate_expired",
                "certificate_invalid",
                "connection_failed",
                "connection_timeout",
            }
        ):
            status = "https_error"
        elif page["status"] != "ok":
            status = "page_error"
        elif api["status"] != "ok":
            status = "api_error"
        else:
            status = "online"
        if status == "online" and dns_state == "mismatch":
            status = "degraded"
    # Optional AAAA answers are shown in the detail but are not an outage.
    if status == "online" and any(
        dns_status._answers(observer) != dns_status._answers(local)
        for observer in observers
    ):
        status = "degraded"
    return {"status": status, "detail": detail}


def _open_lock(path):
    """Open the lock inode as 0600 without following symlinks."""

    fd = os.open(
        path,
        os.O_CREAT | os.O_APPEND | os.O_WRONLY | getattr(os, "O_NOFOLLOW", 0),
        0o600,
    )
    try:
        os.fchmod(fd, 0o600)
    except OSError:
        pass
    return os.fdopen(fd, "a", encoding="ascii")


async def collect(settings, now: datetime) -> None:
    """One bounded, locked pass; persists completed observations atomically."""

    import fcntl

    path = _path(settings)
    path.parent.mkdir(parents=True, exist_ok=True)
    with _open_lock(path.with_suffix(".lock")) as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ApiError(409, "check_in_progress", "Проверка уже идёт.") from None
        previous = dns_status._load(settings)
        if dns_status._is_fresh(previous.get("checked_at"), now, dns_status.MIN_INTERVAL):
            return
        resolved = _resolved_for_snapshot(settings)
        origins = (
            tuple(resolved["allowlist"])
            if resolved["primary"].startswith("https://")
            else ()
        )
        semaphore = asyncio.Semaphore(8)
        jobs = {
            origin: asyncio.create_task(_check_origin(origin, settings, semaphore))
            for origin in origins
        }
        topology = dns_status._empty_topology(settings)
        jobs["_topology"] = asyncio.create_task(
            dns_probes.topology(settings, now, semaphore, observations=topology)
        )
        try:
            await asyncio.wait(jobs.values(), timeout=dns_status.CHECK_TIMEOUT)
        finally:
            for task in jobs.values():
                if not task.done():
                    task.cancel()
            await asyncio.gather(*jobs.values(), return_exceptions=True)
        results = {}
        for key, task in jobs.items():
            if key == "_topology":
                if not task.cancelled() and task.exception() is None:
                    topology = task.result()
                continue
            if task.cancelled():
                result = {"status": "unknown", "detail": {"reason": "check_timeout"}}
            else:
                try:
                    result = task.result()
                except Exception:  # noqa: BLE001
                    result = {"status": "unknown", "detail": {"reason": "check_failed"}}
            old = previous.get("origins", {}).get(key, {})
            last = (
                to_iso(now)
                if result["status"] == "online"
                else dns_status._historical_timestamp(old.get("last_success_at"), now)
            )
            results[key] = {
                **result,
                "checked_at": to_iso(now),
                "last_success_at": last,
            }
        previous_providers = {
            item["name"]: item
            for item in dns_status._safe_topology(previous, settings, now)["providers"]
        }
        for provider in topology.get("providers", []):
            old = previous_providers.get(provider.get("name"), {})
            old_servers = {server.get("name"): server for server in old.get("servers", [])}
            for server in provider.get("servers", []):
                if not server.get("last_success_at"):
                    server["last_success_at"] = old_servers.get(server["name"], {}).get(
                        "last_success_at"
                    )
        data = {
            "profile": dns_status._profile(settings),
            "checked_at": to_iso(now),
            "origins": results,
            **topology,
        }
        atomic_write_text(path, json.dumps(data, separators=(",", ":")), default_mode=0o600)
