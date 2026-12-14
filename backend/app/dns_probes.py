"""Small bounded DNS-wire probes used by the local monitoring command/API."""

from __future__ import annotations

import asyncio
import http.client
import ipaddress
import json
import re
import secrets
import socket
import ssl
import struct
import subprocess
from datetime import datetime, timedelta, timezone
from .util import parse_iso, to_iso

DNS_TIMEOUT = 2.0
DNS_TYPES = {"A": 1, "NS": 2, "SOA": 6, "CNAME": 5, "AAAA": 28, "DS": 43}
_HOST_LABEL = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$", re.IGNORECASE)


def valid_hostname(value: str) -> bool:
    """Validate an ASCII DNS hostname without resolving it."""

    if not isinstance(value, str) or not value.isascii():
        return False
    name = value.rstrip(".")
    labels = name.split(".")
    return bool(
        len(name) <= 253
        and len(labels) >= 2
        and all(_HOST_LABEL.fullmatch(label) for label in labels)
        and labels[-1][-1:].isalpha()
    )


def _qname(name: str) -> bytes:
    labels = name.rstrip(".").split(".")
    encoded = bytearray()
    for label in labels:
        part = label.encode("idna")
        if not 0 < len(part) <= 63:
            raise ValueError("invalid DNS label")
        encoded.append(len(part))
        encoded.extend(part)
    encoded.append(0)
    return bytes(encoded)


def _read_name(packet: bytes, offset: int) -> tuple[str, int]:
    labels: list[str] = []
    cursor = offset
    consumed = None
    visited: set[int] = set()
    while True:
        if cursor >= len(packet) or cursor in visited:
            raise ValueError("invalid compressed DNS name")
        visited.add(cursor)
        size = packet[cursor]
        if size == 0:
            cursor += 1
            if consumed is None:
                consumed = cursor
            return ".".join(labels).lower(), consumed
        if size & 0xC0 == 0xC0:
            if cursor + 1 >= len(packet):
                raise ValueError("truncated DNS pointer")
            pointer = ((size & 0x3F) << 8) | packet[cursor + 1]
            if consumed is None:
                consumed = cursor + 2
            cursor = pointer
            continue
        if size & 0xC0 or size > 63 or cursor + size + 1 > len(packet):
            raise ValueError("invalid DNS label")
        labels.append(packet[cursor + 1 : cursor + size + 1].decode("ascii"))
        cursor += size + 1


def _decode(packet: bytes, identifier: int) -> dict:
    if len(packet) < 12:
        raise ValueError("truncated DNS response")
    response_id, flags, qd, an, ns, ar = struct.unpack("!HHHHHH", packet[:12])
    if response_id != identifier or not flags & 0x8000 or flags & 0x7800 or qd != 1:
        raise ValueError("invalid DNS response")
    counts = {"answers": [], "authority": [], "additional": []}
    questions = []
    offset = 12
    for _ in range(qd):
        question_name, offset = _read_name(packet, offset)
        if offset + 4 > len(packet):
            raise ValueError("truncated DNS question")
        qtype, qclass = struct.unpack("!HH", packet[offset : offset + 4])
        offset += 4
        questions.append({
            "name": question_name,
            "type": next((key for key, val in DNS_TYPES.items() if val == qtype), str(qtype)),
            "class": qclass,
        })
    for section, count in zip(counts, (an, ns, ar)):
        for _ in range(count):
            owner, offset = _read_name(packet, offset)
            if offset + 10 > len(packet):
                raise ValueError("truncated DNS RR")
            rtype, rclass, ttl, rdlength = struct.unpack("!HHIH", packet[offset : offset + 10])
            offset += 10
            end = offset + rdlength
            if end > len(packet):
                raise ValueError("truncated DNS RDATA")
            rr: dict[str, object] = {
                "name": owner,
                "type": next((key for key, val in DNS_TYPES.items() if val == rtype), str(rtype)),
                "class": rclass,
                "ttl": ttl,
            }
            if rtype == DNS_TYPES["A"] and rdlength == 4:
                rr["data"] = str(ipaddress.IPv4Address(packet[offset:end]))
            elif rtype == DNS_TYPES["AAAA"] and rdlength == 16:
                rr["data"] = str(ipaddress.IPv6Address(packet[offset:end]))
            elif rtype in (DNS_TYPES["NS"], DNS_TYPES["CNAME"]):
                rr["data"], pos = _read_name(packet, offset)
                if pos != end or not valid_hostname(rr["data"]):
                    raise ValueError("invalid DNS name RDATA")
            elif rtype == DNS_TYPES["SOA"]:
                mname, pos = _read_name(packet, offset)
                rname, pos = _read_name(packet, pos)
                if pos + 20 != end:
                    raise ValueError("invalid SOA RDATA")
                serial, refresh, retry, expire, minimum = struct.unpack("!IIIII", packet[pos:end])
                rr.update(mname=mname, rname=rname, serial=serial)
            elif rtype == DNS_TYPES["DS"] and rdlength >= 4:
                tag, algorithm, digest_type = struct.unpack("!HBB", packet[offset : offset + 4])
                rr["data"] = {"key_tag": tag, "algorithm": algorithm,
                              "digest_type": digest_type, "digest": packet[offset + 4:end].hex()}
            if rtype in (1, 28, 43) and "data" not in rr:
                raise ValueError("invalid DNS RDATA length")
            counts[section].append(rr)
            offset = end
    return {
        "aa": bool(flags & 0x0400),
        "rcode": flags & 0x000F,
        "truncated": bool(flags & 0x0200),
        "questions": questions,
        **counts,
    }


def _normal_ip(value: str) -> str:
    return str(ipaddress.ip_address(value.split("%", 1)[0]))


def _validate_question(response: dict, name: str, record_type: str) -> None:
    questions = response.get("questions", [])
    expected = (name.rstrip(".").lower(), record_type, 1)
    actual = [
        (str(item.get("name", "")).rstrip(".").lower(), item.get("type"), item.get("class"))
        for item in questions
    ]
    if actual != [expected]:
        raise ValueError("DNS response question mismatch")


def _peer_matches(server: str, peer) -> bool:
    """Reject UDP datagrams from a source other than the queried resolver."""

    try:
        return (
            len(peer) >= 2
            and _normal_ip(str(peer[0])) == _normal_ip(server)
            and int(peer[1]) == 53
        )
    except (TypeError, ValueError, OSError):
        return False


def _exchange(server: str, query: bytes, identifier: int, name: str, record_type: str) -> dict:
    address = ipaddress.ip_address(server)
    family = socket.AF_INET6 if address.version == 6 else socket.AF_INET
    endpoint = (str(address), 53, 0, 0) if family == socket.AF_INET6 else (str(address), 53)
    with socket.socket(family, socket.SOCK_DGRAM) as sock:
        sock.settimeout(DNS_TIMEOUT)
        sock.sendto(query, endpoint)
        response, peer = sock.recvfrom(65535)
        if not _peer_matches(server, peer):
            raise OSError("DNS response came from an unexpected resolver")
    decoded = _decode(response, identifier)
    _validate_question(decoded, name, record_type)
    if decoded["truncated"]:
        with socket.create_connection((str(address), 53), timeout=DNS_TIMEOUT) as stream:
            stream.sendall(struct.pack("!H", len(query)) + query)
            size = struct.unpack("!H", _receive_exact(stream, 2))[0]
            decoded = _decode(_receive_exact(stream, size), identifier)
            _validate_question(decoded, name, record_type)
    return decoded


def _receive_exact(stream, length: int) -> bytes:
    result = bytearray()
    while len(result) < length:
        part = stream.recv(length - len(result))
        if not part:
            raise OSError("short DNS TCP response")
        result.extend(part)
    return bytes(result)


def query(name: str, record_type: str, server: str, recursive=False) -> dict:
    identifier = secrets.randbelow(65536)
    packet = struct.pack("!HHHHHH", identifier, 0x0100 if recursive else 0, 1, 0, 0, 0)
    packet += _qname(name) + struct.pack("!HH", DNS_TYPES[record_type], 1)
    return _exchange(server, packet, identifier, name, record_type)


def _answer_rrs(response: dict, owner: str, record_type: str) -> list[dict]:
    """Return only IN-class answers for the exact DNS owner name."""

    normalized_owner = owner.rstrip(".").lower()
    return [
        rr for rr in response.get("answers", [])
        if isinstance(rr, dict)
        and rr.get("class") == 1
        and rr.get("type") == record_type
        and str(rr.get("name", "")).rstrip(".").lower() == normalized_owner
    ]


def _answer_soa(response: dict, owner: str) -> list[dict]:
    return _answer_rrs(response, owner, "SOA")


def _answer_ns(response: dict, owner: str) -> set[str]:
    return {
        str(rr["data"]).rstrip(".").lower()
        for rr in _answer_rrs(response, owner, "NS")
        if isinstance(rr.get("data"), str) and valid_hostname(str(rr["data"]))
    }


def _validate_response(response: dict, name: str, record_type: str, *, authoritative: bool) -> bool:
    _validate_question(response, name, record_type)
    if response.get("rcode") != 0 or response.get("truncated"):
        return False
    return not authoritative or response.get("aa") is True


def answer_addresses(response: dict, owner: str, record_type: str) -> list[str]:
    """Extract address answers for the queried owner, following bounded CNAMEs.

    Additional-section glue, authority-section referrals and unrelated owners
    are not answers for this host and can never make it appear online.
    """

    if record_type not in {"A", "AAAA"}:
        return []
    owner = owner.rstrip(".").lower()
    reachable = {owner}
    aliases: dict[str, str] = {}
    answers = response.get("answers", [])
    for rr in answers:
        if not isinstance(rr, dict) or rr.get("class") != 1:
            continue
        rr_owner = str(rr.get("name", "")).rstrip(".").lower()
        if rr.get("type") == "CNAME":
            target = str(rr.get("data", "")).rstrip(".").lower()
            if valid_hostname(target):
                if rr_owner in aliases and aliases[rr_owner] != target:
                    raise ValueError("conflicting DNS CNAME records")
                aliases[rr_owner] = target
    for _ in range(8):
        additions = {aliases[name] for name in reachable if name in aliases}
        if additions <= reachable:
            break
        reachable.update(additions)
    else:
        raise ValueError("DNS CNAME chain exceeds the supported depth")
    result: set[str] = set()
    for rr in answers:
        if not isinstance(rr, dict) or rr.get("class") != 1 or rr.get("type") != record_type:
            continue
        rr_owner = str(rr.get("name", "")).rstrip(".").lower()
        address = rr.get("data")
        if rr_owner not in reachable or not isinstance(address, str):
            continue
        try:
            parsed = ipaddress.ip_address(address)
        except ValueError:
            continue
        if (record_type == "A") == (parsed.version == 4):
            result.add(str(parsed))
    return sorted(result)


def _answer_owner(address_records: list[dict], owner: str, record_type: str) -> list[str]:
    """Small pure helper for test/synthetic transports.

    Only exact-owner IN answers are accepted; callers must not pass glue or
    authority records as if they were answers.
    """

    result = []
    normalized = owner.rstrip(".").lower()
    for record in address_records:
        if not isinstance(record, dict) or record.get("class") != 1:
            continue
        if record.get("type") != record_type or str(record.get("name", "")).rstrip(".").lower() != normalized:
            continue
        value = record.get("data")
        try:
            address = ipaddress.ip_address(value)
        except (TypeError, ValueError):
            continue
        if (record_type == "A") == (address.version == 4):
            result.append(str(address))
    return sorted(set(result))


def _negative_answer_status(response: dict) -> str:
    if response.get("rcode") == 3:
        return "offline"
    if response.get("rcode") != 0:
        return "unknown"
    # An authoritative NODATA or negative SOA is a truthful absence. A
    # referral (NS in authority, no authoritative answer) is inconclusive.
    authority = response.get("authority", [])
    if response.get("aa") or any(
        rr.get("type") == "SOA" and rr.get("class") == 1
        for rr in authority if isinstance(rr, dict)
    ):
        return "offline"
    return "unknown"


def _owner_rrs(response: dict, section: str, owner: str, record_type: str) -> list[dict]:
    normalized_owner = owner.rstrip(".").lower()
    return [
        rr for rr in response.get(section, [])
        if isinstance(rr, dict)
        and rr.get("class") == 1
        and rr.get("type") == record_type
        and str(rr.get("name", "")).rstrip(".").lower() == normalized_owner
    ]


def _parent_ns(response: dict, zone: str) -> set[str] | None:
    """Extract only an exact-owner NS delegation from a parent's referral."""

    if not _validate_response(response, zone, "NS", authoritative=False):
        return None
    # A parent normally returns a referral: NS is in AUTHORITY and AA is false.
    # A direct query to a child may return the same RRset authoritatively.
    records = _owner_rrs(response, "authority", zone, "NS")
    if not records and response.get("aa"):
        records = _owner_rrs(response, "answers", zone, "NS")
    targets = {
        str(rr["data"]).rstrip(".").lower()
        for rr in records
        if isinstance(rr.get("data"), str) and valid_hostname(str(rr["data"]))
    }
    return targets or None


def _parent_ds(response: dict, zone: str) -> frozenset | None:
    if not _validate_response(response, zone, "DS", authoritative=True):
        return None
    records = _owner_rrs(response, "answers", zone, "DS")
    if records:
        values = set()
        for record in records:
            data = record.get('data')
            if not isinstance(data, dict):
                return None
            tag, algorithm, kind, digest = (data.get(k) for k in ('key_tag', 'algorithm', 'digest_type', 'digest'))
            if (type(tag) is not int or not 0 <= tag <= 65535
                    or type(algorithm) is not int or not 1 <= algorithm <= 255
                    or type(kind) is not int or not isinstance(digest, str)
                    or len(digest) != {1: 40, 2: 64, 3: 64, 4: 96}.get(kind)
                    or not re.fullmatch('[0-9a-fA-F]+', digest)):
                return None
            values.add((tag, algorithm, kind, digest.lower()))
        return frozenset(values)
    # An authoritative NODATA/negative answer establishes no DS. A referral
    # or SERVFAIL cannot be reported as DS absence.
    if not response.get('answers') and _owner_rrs(response, "authority", zone.partition(".")[2], "SOA"):
        return frozenset()
    return None


async def _query(name: str, record_type: str, server: str, semaphore, recursive=False) -> dict:
    async with semaphore:
        return await asyncio.wait_for(
            asyncio.to_thread(query, name, record_type, server, recursive), timeout=DNS_TIMEOUT + 0.5
        )


async def addresses(host: str, server: str | None, semaphore) -> dict:
    if server is None:
        # The system resolver is a separate observer, not evidence of authority.
        values = {}
        for name, family in (("A", socket.AF_INET), ("AAAA", socket.AF_INET6)):
            try:
                async with semaphore:
                    result = await asyncio.wait_for(
                        asyncio.get_running_loop().getaddrinfo(
                            host.rstrip(".") + ".", None, family=family, type=socket.SOCK_STREAM
                        ), timeout=DNS_TIMEOUT,
                    )
                found = sorted({str(ipaddress.ip_address(row[4][0])) for row in result})
                values[name] = {"status": "online" if found else "offline", "addresses": found}
            except socket.gaierror as exc:
                status = "offline" if exc.errno in {
                    getattr(socket, "EAI_NONAME", -1), getattr(socket, "EAI_NODATA", -2)
                } else "unknown"
                values[name] = {"status": status, "addresses": []}
            except (OSError, asyncio.TimeoutError):
                values[name] = {"status": "unknown", "addresses": []}
        return values
    result = {}
    for name in ("A", "AAAA"):
        try:
            response = await _query(host, name, server, semaphore, recursive=True)
            valid = _validate_response(response, host, name, authoritative=False)
            records = answer_addresses(response, host, name) if valid else []
            result[name] = (
                {"status": "online", "addresses": records}
                if records
                else {"status": _negative_answer_status(response), "addresses": []}
            )
        except (OSError, ValueError, asyncio.TimeoutError):
            result[name] = {"status": "unknown", "addresses": []}
    # The resolver address is the observer identity: the admin card must be
    # able to name which configured resolver produced a diverging answer.
    return {"server": server, **result}


def _fetch(host, address, path, limit):
    context = ssl.create_default_context()
    with socket.create_connection((str(ipaddress.IPv4Address(address)), 443), timeout=DNS_TIMEOUT) as raw:
        with context.wrap_socket(raw, server_hostname=host) as tls:
            expiry = ssl.cert_time_to_seconds(tls.getpeercert()["notAfter"])
            connection = http.client.HTTPConnection(host, 443, timeout=DNS_TIMEOUT)
            connection.sock = tls
            connection.request("GET", path, headers={"Connection": "close"})
            with connection.getresponse() as response:
                return (response.status, response.headers.get_content_type(), response.read(limit),
                        to_iso(datetime.fromtimestamp(expiry, timezone.utc)))


CERTIFICATE_WARNING = timedelta(days=30)
BROADCAST_STATUSES = {"off", "starting", "on_air", "no_music", "reconnecting", "error"}


def certificate_status(expiry: str | None) -> str:
    """Describe the verified certificate without inventing a check that did not run."""

    parsed = parse_iso(expiry)
    if parsed is None:
        return "unknown"
    remaining = parsed - datetime.now(timezone.utc)
    if remaining <= timedelta():
        return "expired"
    return "expiring" if remaining <= CERTIFICATE_WARNING else "valid"


async def website(host: str, address: str, semaphore) -> tuple[str, dict]:
    """Pinned IP and verified SNI. Never follow redirects or retain audio.

    Availability and broadcast are separate observations: a broken page or
    stream does not make the domain unavailable, and a reachable HTTPS origin
    does not prove that the station is on air.
    """
    async def get(path, limit):
        async with semaphore:
            return await asyncio.wait_for(asyncio.to_thread(_fetch, host, address, path, limit), DNS_TIMEOUT + 1)

    detail: dict = {
        "http_status": None,
        "broadcast": {"state": "unknown", "desired": None, "status": None, "stream_ok": None},
    }
    station = None
    try:
        code, mime, data, expiry = await get("/api/public/now-playing", 1024 * 1024)
        detail.update(http_status=code, certificate_expires_at=expiry,
                      certificate_status=certificate_status(expiry))
        if code != 200 or mime != "application/json":
            return "https_error", detail
        station = json.loads(data)["station"]
        if (station["desired"] not in ("playing", "stopped")
                or station.get("status") not in BROADCAST_STATUSES):
            return "https_error", detail
        detail["broadcast"] = {
            "state": "unknown",
            "desired": station["desired"],
            "status": station["status"],
            "stream_ok": None,
        }
        code, mime, page, _ = await get("/", 4096)
        detail["page_status"] = code
        if code != 200 or mime != "text/html" or b'id="root"' not in page:
            return "https_error", detail
    except ssl.SSLCertVerificationError:
        # The handshake already rejected the certificate; this is a certificate
        # observation, not proof about the broadcast.
        if "certificate_expires_at" not in detail:
            detail["certificate_status"] = "invalid"
        return "https_error", detail
    except (OSError, http.client.HTTPException, ValueError, KeyError, TypeError, RecursionError):
        return "https_error", detail
    broadcast = detail["broadcast"]
    if station["desired"] == "stopped":
        # An intentionally stopped station is not a domain or HTTPS fault.
        broadcast["state"] = "stopped"
    elif station["status"] != "on_air":
        # Desired=playing but the engine is not on air: a real broadcast
        # fault independent of the reachable website.
        broadcast["state"] = "unavailable"
    else:
        try:
            code, mime, audio, _ = await get("/radio.mp3", 4096)
            broadcast["stream_ok"] = (
                code == 200 and mime == "audio/mpeg" and bool(re.search(rb"\xff[\xfa\xfb]", audio))
            )
        except (ssl.SSLCertVerificationError, OSError, http.client.HTTPException,
                ValueError, KeyError):
            broadcast["stream_ok"] = False
        broadcast["state"] = "on_air" if broadcast["stream_ok"] else "degraded"
    return "online", detail


async def _direct_server(zone: str, server: dict, expected_serial: int | None,
                         expected_ns: set[str], semaphore,
                         expected_apex_a: str | None = None,
                         observed_at: datetime | None = None) -> dict:
    name = server["name"]
    address = server["address"]
    checked = to_iso(observed_at or datetime.now(timezone.utc))
    try:
        soa, ns, apex = await asyncio.gather(
            _query(zone, "SOA", address, semaphore),
            _query(zone, "NS", address, semaphore),
            _query(zone, "A", address, semaphore),
        )
    except (OSError, ValueError, asyncio.TimeoutError):
        return {"name": name, "status": "offline", "serial": None,
                "checked_at": checked, "reason": "query_failed"}
    if not _validate_response(soa, zone, "SOA", authoritative=True):
        return {"name": name, "status": "offline", "serial": None,
                "checked_at": checked, "reason": "not_authoritative"}
    soa_rrs = _answer_soa(soa, zone)
    ns_names = _answer_ns(ns, zone) if _validate_response(
        ns, zone, "NS", authoritative=True
    ) else set()
    apex_addresses = _answer_owner(apex["answers"], zone, "A") if _validate_response(
        apex, zone, "A", authoritative=True
    ) else []
    if len(soa_rrs) != 1:
        return {"name": name, "status": "offline", "serial": None,
                "checked_at": checked, "reason": "soa_owner_mismatch"}
    serial = soa_rrs[0]["serial"]
    if not expected_apex_a:
        status, reason = "unknown", "apex_address_unconfigured"
    elif apex_addresses != [expected_apex_a] or _answer_rrs(apex, zone, "CNAME"):
        status, reason = "partial", "apex_a_mismatch"
    elif not ns_names:
        status, reason = "partial", "ns_rrset_missing"
    elif ns_names != expected_ns:
        status, reason = "partial", "ns_rrset_mismatch"
    elif expected_serial is None:
        # Positive per-server answer: the last authoritative copy is still
        # serving the right zone, but primary synchronization is unknown.
        status, reason = "online", "primary_serial_unknown"
    elif serial != expected_serial:
        status, reason = "lagging", "serial_mismatch"
    else:
        status, reason = "online", None
    return {"name": name, "status": status, "serial": str(serial),
            "checked_at": checked,
            "last_success_at": checked if status == "online" and not reason else None,
            "reason": reason}


async def topology(settings, now, semaphore, *, observations=None):
    """Observe each origin/provider independently; pending providers are excluded."""
    result = observations if observations is not None else {
              "hidden_primary": {"status": "unknown", "serial": None, "checked_at": None},
              "delegation": {"status": "unknown", "ns": [], "ds_present": None, "checked_at": None},
              "providers": []}
    zone = settings.dns_domain
    if not zone:
        return result
    stamp = to_iso(now)
    serial = None
    if settings.dns_primary_address:
        async def primary_serial():
            try:
                response = await _query(zone, "SOA", settings.dns_primary_address, semaphore)
                if _validate_response(response, zone, "SOA", authoritative=True):
                    records = _answer_soa(response, zone)
                    if len(records) == 1:
                        return str(records[0]["serial"])
            except (OSError, ValueError, asyncio.TimeoutError):
                pass
            return None

        serial, unit_ok, zone_check = await asyncio.gather(
            primary_serial(), asyncio.to_thread(_unit_active, settings.dns_primary_unit),
            asyncio.to_thread(_zone_valid, zone, settings.dns_zone_file),
        )
        changed = None
        try:
            if settings.dns_zone_file:
                changed = to_iso(datetime.fromtimestamp(settings.dns_zone_file.stat().st_mtime, timezone.utc))
        except (OSError, OverflowError, ValueError):
            pass
        hidden_status = (
            "offline" if unit_ok is False or zone_check is False
            else "online" if unit_ok and zone_check and serial is not None
            else "unknown"
        )
        result["hidden_primary"] = {
            "status": hidden_status, "serial": serial, "checked_at": stamp,
            "service_active": unit_ok, "zone_valid": zone_check, "zone_modified_at": changed,
        }

    active_providers = [provider for provider in settings.dns_providers if not provider.get("pending")]
    expected_ns = {
        server["name"].rstrip(".").lower()
        for provider in active_providers
        for server in provider.get("servers", ())
    }
    async def parent_query(server, kind, extract):
        try:
            return extract(await _query(zone, kind, server, semaphore), zone)
        except (OSError, ValueError, asyncio.TimeoutError):
            return None

    parents = {server: {'NS': None, 'DS': None} for server in settings.dns_parent_servers}

    async def observe_parent(server, kind, extract):
        parents[server][kind] = await parent_query(server, kind, extract)
        parent_responses = [p['NS'] for p in parents.values() if p['NS']]
        ns_sets = {frozenset(names) for names in parent_responses}
        ns_names = set().union(*parent_responses)
        ds_values = {p['DS'] for p in parents.values()}
        ds_consensus = len(ds_values) == 1 and None not in ds_values
        ds_present = bool(next(iter(ds_values))) if ds_consensus else None
        parent_complete = (
            len(parent_responses) == len(parents)
            and len(ns_sets) == 1
        )
        result["delegation"] = {
            "ns": sorted(ns_names), "ds_present": ds_present, "checked_at": stamp,
            "parent_consensus": parent_complete,
            "ds_consensus": ds_consensus,
            "disagreement": len(ns_sets) > 1 or len(ds_values - {None}) > 1,
        }

    # Readiness and history are computed once by dns_status from these facts.
    # Publish each completed server to the pass-local buffer before waiting
    # for siblings. Cancellation leaves unfinished slots explicitly unknown.
    async def observe_server(server, slot):
        slot.update(await _direct_server(zone, server, int(serial) if serial is not None else None,
                                         expected_ns, semaphore, settings.dns_ipv4 or None, now))

    result['providers'] = []
    jobs = [observe_parent(server, kind, extract) for server in parents
            for kind, extract in (("NS", _parent_ns), ("DS", _parent_ds))]
    for provider in active_providers:
        slots = []
        result['providers'].append({'name': provider['name'], 'servers': slots})
        for server in provider['servers']:
            slot = {'name': server['name'], 'status': 'unknown', 'checked_at': stamp, 'reason': 'check_timeout'}
            slots.append(slot)
            jobs.append(observe_server(server, slot))
    await asyncio.gather(*jobs)
    return result


def _zone_valid(zone: str, zone_file) -> bool | None:
    if not zone or zone_file is None:
        return None
    try:
        result = subprocess.run(
            ["named-checkzone", zone, str(zone_file)],
            capture_output=True,
            timeout=3,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    return result.returncode == 0


def _unit_active(unit: str):
    if not unit:
        return None
    try:
        result = subprocess.run(["systemctl", "is-active", "--quiet", unit],
                                capture_output=True, timeout=2, check=False)
        return result.returncode == 0 if result.returncode in (0, 3) else None
    except (OSError, subprocess.TimeoutExpired):
        return None
