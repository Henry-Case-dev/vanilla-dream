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
import ssl
from datetime import datetime

from app import dns_probes, dns_status, dnshe
from app.util import ApiError, atomic_write_text, parse_iso, to_iso

from . import db, origins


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


async def _check_origin(origin: str, settings, semaphore) -> dict:
    host = origin.removeprefix("https://")
    local, *observers = await asyncio.gather(
        *(
            dns_probes.addresses(host, server, semaphore)
            for server in (None, *settings.dns_resolvers)
        )
    )
    detail: dict = {
        "http_status": None,
        "page_status": None,
        "https": {
            "http_status": None,
            "page_status": None,
            "certificate_expires_at": None,
            "certificate_status": "unknown",
        },
        "broadcast": {
            "state": "unknown",
            "desired": None,
            "status": None,
            "stream_ok": None,
        },
        "observers": observers,
    }
    expected = settings.dns_ipv4
    addresses = local["A"]["addresses"]
    if local["A"]["status"] == "unknown":
        status = "unknown"
    elif not addresses or (expected and expected not in addresses):
        status = "dns_error"
    elif not expected:
        status = "unknown"
    else:
        try:
            code, mime, page, expiry = await _get_site(host, expected, "/", 4096, semaphore)
            detail["http_status"] = code
            detail["page_status"] = code
            detail["https"]["http_status"] = code
            detail["https"]["page_status"] = code
            detail["https"]["certificate_expires_at"] = expiry
            detail["https"]["certificate_status"] = dns_probes.certificate_status(expiry)
            if code != 200 or mime != "text/html" or b'id="root"' not in page:
                raise ValueError("page check failed")
            api_code, api_mime, api_body, api_expiry = await _get_site(
                host, expected, "/api/public/stations", 1024 * 1024, semaphore
            )
            detail["http_status"] = api_code
            detail["https"]["http_status"] = api_code
            if api_expiry and not detail["https"]["certificate_expires_at"]:
                detail["https"]["certificate_expires_at"] = api_expiry
                detail["https"]["certificate_status"] = dns_probes.certificate_status(api_expiry)
            if api_code != 200 or api_mime != "application/json":
                raise ValueError("api check failed")
            parsed = json.loads(api_body)
            if not isinstance(parsed, dict) or not isinstance(parsed.get("stations"), list):
                raise ValueError("api payload invalid")
            status = "online"
            if addresses != [expected]:
                status = "degraded"
        except ssl.SSLCertVerificationError:
            detail["https"]["certificate_status"] = "invalid"
            status = "https_error"
        except (
            OSError,
            ValueError,
            http.client.HTTPException,
            asyncio.TimeoutError,
            TimeoutError,
        ):
            status = "https_error"
    if any(
        {"A": observer.get("A")} != {"A": local.get("A")}
        for observer in observers
    ):
        status = "degraded"
    return {"status": status, "detail": detail}


async def collect(settings, now: datetime) -> None:
    """One bounded, locked pass; persists completed observations atomically."""

    import fcntl

    path = _path(settings)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.with_suffix(".lock").open("a", encoding="ascii") as lock:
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
