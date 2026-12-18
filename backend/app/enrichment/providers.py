"""Thin read-only provider adapters and safe HTTPS transport.

No audio, fingerprint or API key is ever logged. Tests inject a transport and
an fpcalc runner so the suite never touches the network.
"""

from __future__ import annotations

import contextlib
import http.client
import io
import ipaddress
import json
import os
import shutil
import socket
import ssl
import subprocess
import tempfile
import threading
import time
import urllib.parse
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from .. import __version__
from ..config import Settings
from ..util import ApiError, is_relative_to
from .labels import (
    ACOUSTID_BASE,
    COVERART_BASE,
    ERROR_AUTH,
    ERROR_CONFIG,
    ERROR_PERMANENT,
    ERROR_TRANSIENT,
    MUSICBRAINZ_BASE,
)

USER_AGENT = (
    f"VanillaDreamRadio/{__version__} (https://github.com/Henry-Case-dev/vanilla-dream)"
)
MAX_JSON_BYTES = 2 * 1024 * 1024
MAX_COVER_BYTES = 8 * 1024 * 1024
MAX_COVER_PIXELS = 25_000_000
MAX_REDIRECTS = 4
HTTP_TIMEOUT = 10.0
FPCALC_TIMEOUT = 20.0

_TRUSTED_CA_A_HOSTS = ("coverartarchive.org", "archive.org")
_TRUSTED_MB_HOSTS = ("musicbrainz.org",)
_TRUSTED_ACOUSTID_HOSTS = ("api.acoustid.org",)


class ProviderError(Exception):
    def __init__(self, code: str, category: str, *, retry_after: float | None = None):
        super().__init__(code)
        self.code = code
        self.category = category
        self.retry_after = retry_after


@dataclass
class HttpResponse:
    status: int
    headers: dict[str, str] = field(default_factory=dict)
    body: bytes = b""

    def header(self, name: str, default: str = "") -> str:
        for key, value in self.headers.items():
            if key.lower() == name.lower():
                return str(value)
        return default


def _host_allowed(host: str, allowed_hosts) -> bool:
    host = host.lower().rstrip(".")
    for allowed in allowed_hosts:
        allowed = str(allowed).lower().rstrip(".")
        if host == allowed or host.endswith("." + allowed):
            return True
    return False


def _is_public_ip(address: str) -> bool:
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        return False
    return bool(
        ip.is_global
        and not ip.is_private
        and not ip.is_loopback
        and not ip.is_link_local
        and not ip.is_multicast
        and not ip.is_unspecified
        and not ip.is_reserved
    )


def validate_provider_url(url: str, allowed_hosts, *, resolve: bool = False) -> str:
    parsed = urllib.parse.urlsplit(str(url or ""))
    if parsed.scheme != "https":
        raise ProviderError("disallowed_host", ERROR_PERMANENT)
    if parsed.username or parsed.password:
        raise ProviderError("disallowed_host", ERROR_PERMANENT)
    host = (parsed.hostname or "").lower()
    if not host or not _host_allowed(host, allowed_hosts):
        raise ProviderError("disallowed_host", ERROR_PERMANENT)
    if parsed.port not in (None, 443):
        raise ProviderError("disallowed_host", ERROR_PERMANENT)
    if "." not in host and host != "localhost":
        raise ProviderError("disallowed_host", ERROR_PERMANENT)
    # Literal IP literals are never trusted provider hosts.
    try:
        ipaddress.ip_address(host)
    except ValueError:
        pass
    else:
        raise ProviderError("disallowed_host", ERROR_PERMANENT)
    if resolve:
        try:
            infos = socket.getaddrinfo(host, parsed.port or 443, proto=socket.IPPROTO_TCP)
        except OSError as exc:
            raise ProviderError("provider_unavailable", ERROR_TRANSIENT) from exc
        if not infos:
            raise ProviderError("disallowed_host", ERROR_PERMANENT)
        for info in infos:
            address = info[4][0]
            if not _is_public_ip(address):
                raise ProviderError("disallowed_host", ERROR_PERMANENT)
    return urllib.parse.urlunsplit(parsed)


class _PinnedHTTPSConnection(http.client.HTTPSConnection):
    def __init__(self, host: str, port: int, address: str, *, timeout: float) -> None:
        super().__init__(host, port, timeout=timeout)
        self._address = address

    def connect(self) -> None:  # pragma: no cover - exercised only with real HTTP
        sock = socket.create_connection((self._address, self.port or 443), self.timeout)
        self.sock = self._context.wrap_socket(sock, server_hostname=self.host)


class SafeHTTPTransport:
    """HTTPS-only transport with DNS/IP validation against SSRF targets."""

    def __init__(self, *, resolver: Callable | None = None, connection_factory=None):
        self.resolver = resolver or socket.getaddrinfo
        self.connection_factory = connection_factory or _PinnedHTTPSConnection

    def request(
        self,
        method: str,
        url: str,
        *,
        headers: dict[str, str] | None = None,
        body: bytes | None = None,
        timeout: float = HTTP_TIMEOUT,
        max_bytes: int = MAX_JSON_BYTES,
        allowed_hosts=(),
    ) -> HttpResponse:
        parsed = urllib.parse.urlsplit(url)
        host = (parsed.hostname or "").lower()
        if parsed.scheme != "https" or parsed.username or parsed.password:
            raise ProviderError("disallowed_host", ERROR_PERMANENT)
        if allowed_hosts and not _host_allowed(host, allowed_hosts):
            raise ProviderError("disallowed_host", ERROR_PERMANENT)
        try:
            ipaddress.ip_address(host)
        except ValueError:
            pass
        else:
            raise ProviderError("disallowed_host", ERROR_PERMANENT)
        port = parsed.port or 443
        try:
            infos = self.resolver(host, port, proto=socket.IPPROTO_TCP)
        except OSError as exc:
            raise ProviderError("provider_unavailable", ERROR_TRANSIENT) from exc
        addresses: list[str] = []
        seen_addresses: set[str] = set()
        for info in infos:
            if not info or not info[4]:
                continue
            address = str(info[4][0])
            if not _is_public_ip(address):
                raise ProviderError("disallowed_host", ERROR_PERMANENT)
            if address not in seen_addresses:
                seen_addresses.add(address)
                addresses.append(address)
        if not addresses:
            raise ProviderError("disallowed_host", ERROR_PERMANENT)
        # Prefer IPv4 when both families are published, but still try every
        # validated public address if one family/path is unreachable. Some
        # VPS hosts have broken or absent IPv6 egress while DNS lists AAAA.
        addresses.sort(key=lambda item: 0 if ipaddress.ip_address(item).version == 4 else 1)
        path = parsed.path or "/"
        if parsed.query:
            path += "?" + parsed.query
        request_headers = {"Host": host, "Accept-Encoding": "identity"}
        if headers:
            request_headers.update(headers)
        raw = b""
        response_headers: dict[str, str] = {}
        status = 0
        last_error: Exception | None = None
        for address in addresses:
            connection = self.connection_factory(host, port, address, timeout=timeout)
            try:
                connection.request(method.upper(), path, body=body, headers=request_headers)
                response = connection.getresponse()
                raw = response.read(max_bytes + 1)
                response_headers = {key.lower(): value for key, value in response.getheaders()}
                status = int(response.status)
                last_error = None
                break
            except ProviderError:
                raise
            except (ssl.SSLError, socket.timeout, TimeoutError, OSError) as exc:
                last_error = exc
                continue
            except http.client.HTTPException as exc:
                last_error = exc
                continue
            finally:
                try:
                    connection.close()
                except Exception:  # noqa: BLE001
                    pass
        if last_error is not None:
            raise ProviderError("provider_unavailable", ERROR_TRANSIENT) from last_error
        if len(raw) > max_bytes:
            raise ProviderError("response_too_large", ERROR_PERMANENT)
        return HttpResponse(status=status, headers=response_headers, body=raw)


class FakeTransportMixin:  # documentation helper for tests
    pass


def _request_once(
    transport,
    method: str,
    url: str,
    *,
    headers: dict[str, str] | None,
    body: bytes | None,
    timeout: float,
    max_bytes: int,
    allowed_hosts,
    error_large: str = "provider_invalid_response",
) -> HttpResponse:
    validate_provider_url(url, allowed_hosts, resolve=False)
    try:
        response = transport.request(
            method,
            url,
            headers=headers,
            body=body,
            timeout=timeout,
            max_bytes=max_bytes,
            allowed_hosts=allowed_hosts,
        )
    except ProviderError:
        raise
    except (TimeoutError, OSError, socket.timeout) as exc:
        raise ProviderError("provider_unavailable", ERROR_TRANSIENT) from exc
    except Exception as exc:  # noqa: BLE001 - transport-specific failure
        name = type(exc).__name__.lower()
        if "timeout" in name:
            raise ProviderError("provider_unavailable", ERROR_TRANSIENT) from exc
        raise ProviderError("provider_unavailable", ERROR_TRANSIENT) from exc
    if response is None:
        raise ProviderError("provider_unavailable", ERROR_TRANSIENT)
    length_header = response.header("content-length")
    if length_header:
        try:
            if int(length_header) > max_bytes:
                raise ProviderError(error_large, ERROR_PERMANENT)
        except ValueError:
            pass
    if len(response.body or b"") > max_bytes:
        raise ProviderError(error_large, ERROR_PERMANENT)
    return response


def fetch_with_redirects(
    transport,
    method: str,
    url: str,
    *,
    headers: dict[str, str] | None = None,
    body: bytes | None = None,
    timeout: float = HTTP_TIMEOUT,
    max_bytes: int = MAX_JSON_BYTES,
    allowed_hosts=(),
    follow_redirects: bool = False,
    error_large: str = "provider_invalid_response",
) -> HttpResponse:
    current_url = url
    current_method = method
    current_body = body
    for attempt in range(MAX_REDIRECTS + 1):
        response = _request_once(
            transport,
            current_method,
            current_url,
            headers=headers,
            body=current_body,
            timeout=timeout,
            max_bytes=max_bytes,
            allowed_hosts=allowed_hosts,
            error_large=error_large,
        )
        if response.status in (301, 302, 303, 307, 308):
            if not follow_redirects:
                raise ProviderError("provider_invalid_response", ERROR_PERMANENT)
            if attempt >= MAX_REDIRECTS:
                raise ProviderError("too_many_redirects", ERROR_PERMANENT)
            location = response.header("location")
            if not location:
                raise ProviderError("provider_invalid_response", ERROR_PERMANENT)
            next_url = urllib.parse.urljoin(current_url, location)
            # Every redirect destination is revalidated before any request.
            validate_provider_url(next_url, allowed_hosts, resolve=False)
            current_url = next_url
            if response.status in (301, 302, 303):
                current_method = "GET"
                current_body = None
                headers = {k: v for k, v in (headers or {}).items() if k.lower() != "content-type"}
            continue
        return response
    raise ProviderError("too_many_redirects", ERROR_PERMANENT)


def _retry_after(response: HttpResponse) -> float | None:
    header = response.header("retry-after")
    if not header:
        return None
    try:
        return max(0.0, float(header))
    except ValueError:
        pass
    try:
        from email.utils import parsedate_to_datetime
        from datetime import datetime, timezone

        parsed = parsedate_to_datetime(header)
        if parsed is not None:
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=timezone.utc)
            delta = (parsed - datetime.now(timezone.utc)).total_seconds()
            return max(0.0, delta)
    except (TypeError, ValueError, OverflowError):
        pass
    return None


def _classify_status(response: HttpResponse) -> None:
    status = int(response.status or 0)
    if status in (401, 403):
        raise ProviderError("provider_auth", ERROR_AUTH)
    if status in (429, 503):
        raise ProviderError(
            "provider_rate_limited", ERROR_TRANSIENT, retry_after=_retry_after(response)
        )
    if status >= 500:
        raise ProviderError("provider_unavailable", ERROR_TRANSIENT)
    if status >= 400 and status != 404:
        raise ProviderError("provider_invalid_response", ERROR_PERMANENT)


def _json(response: HttpResponse) -> dict:
    try:
        data = json.loads((response.body or b"").decode("utf-8"))
    except (ValueError, UnicodeDecodeError) as exc:
        raise ProviderError("provider_invalid_response", ERROR_PERMANENT) from exc
    if not isinstance(data, dict):
        raise ProviderError("provider_invalid_response", ERROR_PERMANENT)
    return data


def _artist_credit(rec: dict) -> str:
    credit = rec.get("artist-credit")
    if isinstance(credit, list):
        parts = []
        for item in credit:
            if isinstance(item, dict):
                name = item.get("name") or (item.get("artist") or {}).get("name")
                if name:
                    join = item.get("joinphrase") or ""
                    parts.append(f"{name}{join}")
            elif isinstance(item, str):
                parts.append(item)
        if parts:
            return "".join(parts).strip()
    artist = rec.get("artist")
    if isinstance(artist, dict):
        return str(artist.get("name") or "").strip()
    return str(rec.get("artist") or "").strip()


def _normalize_release(rel: dict) -> dict:
    rg = rel.get("release-group")
    if not isinstance(rg, dict):
        rg = {}
    artist = ""
    credit = rel.get("artist-credit")
    if isinstance(credit, list):
        artist = "".join(
            (item.get("name") or (item.get("artist") or {}).get("name") or "") + (item.get("joinphrase") or "")
            for item in credit
            if isinstance(item, dict)
        ).strip()
    date = str(rel.get("date") or "")
    year = None
    if date[:4].isdigit():
        year = int(date[:4])
    return {
        "release_mbid": str(rel.get("id") or rel.get("release_mbid") or ""),
        "title": str(rel.get("title") or ""),
        "date": date,
        "year": year,
        "country": rel.get("country"),
        "status": rel.get("status"),
        "release_group_mbid": str(rg.get("id") or rel.get("release_group_mbid") or ""),
        "artist": artist,
        "track_count": rel.get("track-count") or rel.get("track_count"),
    }


def parse_mb_recording(rec: dict) -> dict:
    if not isinstance(rec, dict):
        return {}
    releases_raw = rec.get("releases") or []
    if not releases_raw and isinstance(rec.get("release-list"), list):
        releases_raw = rec.get("release-list") or []
    releases = [
        _normalize_release(item)
        for item in releases_raw
        if isinstance(item, dict)
    ]
    isrcs: list[str] = []
    for item in rec.get("isrcs") or []:
        if isinstance(item, str):
            isrcs.append(item)
        elif isinstance(item, dict) and item.get("isrc"):
            isrcs.append(str(item["isrc"]))
    # MusicBrainz ``length`` is milliseconds; normalized duration is seconds.
    duration = None
    if rec.get("length") is not None:
        try:
            duration = float(rec["length"]) / 1000.0
        except (TypeError, ValueError):
            duration = None
    elif rec.get("duration") is not None:
        try:
            duration = float(rec["duration"])
        except (TypeError, ValueError):
            duration = None
    return {
        "recording_mbid": str(rec.get("id") or rec.get("recording_mbid") or ""),
        "title": str(rec.get("title") or "").strip(),
        "artist": _artist_credit(rec),
        "artists": [
            str((item.get("artist") or item).get("name") if isinstance(item, dict) else item)
            for item in (rec.get("artist-credit") or [])
        ],
        "isrcs": isrcs,
        "duration": duration,
        "releases": releases,
        "score": rec.get("score"),
    }


def parse_mb_recordings(payload: dict) -> list[dict]:
    items = payload.get("recordings")
    if not isinstance(items, list):
        items = payload.get("recording-list")
    if not isinstance(items, list):
        items = []
    return [parsed for parsed in (parse_mb_recording(item) for item in items) if parsed.get("recording_mbid") or parsed.get("title")]


class ProviderClient:
    """Read-only MusicBrainz, Cover Art Archive and AcoustID adapters."""

    def __init__(
        self,
        settings: Settings,
        *,
        transport=None,
        app_key: str = "",
        user_key: str = "",
        key_source: str = "none",
        timeout: float = HTTP_TIMEOUT,
    ) -> None:
        self.settings = settings
        self.transport = transport or SafeHTTPTransport()
        self.app_key = str(app_key or "")
        self.user_key = str(user_key or "")
        self.key_source = str(key_source or "none")
        self.timeout = float(timeout)

    # -- MusicBrainz -------------------------------------------------------

    def _mb_get(self, path: str) -> dict:
        url = MUSICBRAINZ_BASE + path.lstrip("/")
        headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
        response = fetch_with_redirects(
            self.transport,
            "GET",
            url,
            headers=headers,
            timeout=self.timeout,
            max_bytes=MAX_JSON_BYTES,
            allowed_hosts=_TRUSTED_MB_HOSTS,
            follow_redirects=False,
        )
        _classify_status(response)
        if response.status == 404:
            return {}
        return _json(response)

    def lookup_recording(self, mbid: str) -> dict | None:
        payload = self._mb_get(
            f"recording/{urllib.parse.quote(str(mbid), safe='')}"
            "?inc=releases+artist-credits+isrcs&fmt=json"
        )
        if not payload:
            return None
        parsed = parse_mb_recording(payload)
        return parsed if parsed.get("recording_mbid") or parsed.get("title") else None

    def lookup_release(self, mbid: str) -> dict | None:
        payload = self._mb_get(
            f"release/{urllib.parse.quote(str(mbid), safe='')}"
            "?inc=recordings+artist-credits+release-groups&fmt=json"
        )
        if not payload:
            return None
        return payload

    def lookup_isrc(self, isrc: str) -> list[dict]:
        payload = self._mb_get(
            f"recording?isrc={urllib.parse.quote(str(isrc), safe='')}"
            "&inc=releases+artist-credits+isrcs&fmt=json"
        )
        return parse_mb_recordings(payload)

    def search_recordings(
        self, *, title: str = "", artist: str = "", album: str = "", limit: int = 5
    ) -> list[dict]:
        terms: list[str] = []
        if title:
            escaped = str(title).replace('"', " ").strip()
            terms.append(f'recording:"{escaped}"')
        if artist:
            escaped = str(artist).replace('"', " ").strip()
            terms.append(f'artist:"{escaped}"')
        if album:
            escaped = str(album).replace('"', " ").strip()
            terms.append(f'release:"{escaped}"')
        if not terms:
            return []
        query = urllib.parse.quote(" AND ".join(terms))
        payload = self._mb_get(
            f"recording?query={query}&limit={max(1, min(int(limit), 5))}"
            "&inc=releases+artist-credits+isrcs&fmt=json"
        )
        return parse_mb_recordings(payload)

    # -- Cover Art Archive -------------------------------------------------

    def fetch_cover(self, kind: str, mbid: str, *, size: str = "500") -> bytes | None:
        if not mbid or kind not in ("release", "release-group"):
            return None
        safe_mbid = urllib.parse.quote(str(mbid), safe="")
        safe_size = "500" if str(size) not in ("250", "500", "1200") else str(size)
        url = f"{COVERART_BASE}{kind}/{safe_mbid}/front-{safe_size}"
        response = fetch_with_redirects(
            self.transport,
            "GET",
            url,
            headers={
                "Accept": "image/jpeg,image/png,image/webp",
                "User-Agent": USER_AGENT,
            },
            timeout=self.timeout,
            max_bytes=MAX_COVER_BYTES,
            allowed_hosts=_TRUSTED_CA_A_HOSTS,
            follow_redirects=True,
            error_large="cover_too_large",
        )
        if response.status == 404:
            return None
        _classify_status(response)
        if response.status != 200:
            raise ProviderError("provider_invalid_response", ERROR_PERMANENT)
        return bytes(response.body or b"")

    # -- AcoustID ----------------------------------------------------------

    @staticmethod
    def _acoustid_error(data: dict, *, retry_after: float | None = None) -> ProviderError:
        error = data.get("error")
        code: int | None = None
        if isinstance(error, dict):
            try:
                code = int(error.get("code"))
            except (TypeError, ValueError):
                code = None
        elif error is not None:
            try:
                code = int(error)
            except (TypeError, ValueError):
                code = None
        if code is None:
            try:
                code = int(data.get("code"))
            except (TypeError, ValueError):
                code = None
        if code == 14:
            return ProviderError(
                "provider_rate_limited", ERROR_TRANSIENT, retry_after=retry_after
            )
        if code == 21:
            return ProviderError("user_key_required", ERROR_AUTH)
        if code in (4, 6, 2027):
            # 4 = invalid application key, 6 = invalid user API key.
            return ProviderError("invalid_key", ERROR_AUTH)
        # Remaining codes report invalid fingerprint/duration/meta/recording/
        # release parameters (or unknown errors); retrying cannot succeed.
        return ProviderError("provider_invalid_response", ERROR_PERMANENT)

    def lookup_fingerprint(self, fingerprint: str, duration: float) -> list[dict]:
        if not self.app_key:
            raise ProviderError("app_key_missing", ERROR_CONFIG)
        if not self.user_key:
            raise ProviderError("user_key_required", ERROR_AUTH)
        fields = [
            ("duration", str(int(round(max(0.0, float(duration or 0)))))),
            ("fingerprint", str(fingerprint)),
            ("meta", "recordings releaseids"),
        ]
        body = urllib.parse.urlencode(fields).encode("utf-8")
        headers = {
            "Content-Type": "application/x-www-form-urlencoded",
            "Accept": "application/json",
            "Acoustid-App-Key": self.app_key,
            "Acoustid-User-Key": self.user_key,
        }
        response = fetch_with_redirects(
            self.transport,
            "POST",
            ACOUSTID_BASE + "lookup",
            headers=headers,
            body=body,
            timeout=self.timeout,
            max_bytes=MAX_JSON_BYTES,
            allowed_hosts=_TRUSTED_ACOUSTID_HOSTS,
            follow_redirects=False,
        )
        status_code = int(response.status or 0)
        if status_code in (429, 503) or status_code >= 500 or status_code in (401, 403):
            _classify_status(response)
        if status_code >= 400:
            # AcoustID returns structured JSON errors with HTTP 400 (e.g.
            # invalid application/user key, invalid fingerprint). Parse that
            # body before falling back to a generic permanent failure.
            data = None
            try:
                data = _json(response)
            except ProviderError:
                data = None
            if isinstance(data, dict) and (
                str(data.get("status") or "").lower() == "error"
                or isinstance(data.get("error"), dict)
            ):
                raise self._acoustid_error(data, retry_after=_retry_after(response))
            _classify_status(response)
            raise ProviderError("provider_invalid_response", ERROR_PERMANENT)
        data = _json(response)
        status = str(data.get("status") or "").lower()
        if status != "ok":
            raise self._acoustid_error(data, retry_after=_retry_after(response))
        results = data.get("results")
        if not isinstance(results, list):
            raise ProviderError("provider_invalid_response", ERROR_PERMANENT)
        recordings: list[dict] = []
        for result in results:
            if not isinstance(result, dict):
                continue
            score = result.get("score")
            try:
                score_val = float(score) if score is not None else None
            except (TypeError, ValueError):
                score_val = None
            result_duration = result.get("duration")
            for rec in result.get("recordings") or []:
                if not isinstance(rec, dict):
                    continue
                artists = []
                for item in rec.get("artists") or []:
                    if isinstance(item, dict) and item.get("name"):
                        artists.append({"name": item["name"]})
                if not artists and rec.get("artist"):
                    artists.append({"name": rec["artist"]})
                releases = []
                for rel in rec.get("releases") or []:
                    if not isinstance(rel, dict):
                        continue
                    normalized = _normalize_release(rel)
                    if not normalized.get("title") or not normalized.get("release_group_mbid"):
                        # Actual AcoustID responses with meta=recordings+
                        # releaseids return release objects containing only
                        # an id; mark them for MusicBrainz detail enrichment.
                        normalized["placeholder"] = True
                    releases.append(normalized)
                if not releases:
                    raw_ids = rec.get("releaseids") or result.get("releaseids") or []
                    if isinstance(raw_ids, list):
                        releases = [
                            {
                                "release_mbid": str(rel_id),
                                "title": "",
                                "year": None,
                                "placeholder": True,
                            }
                            for rel_id in raw_ids
                            if rel_id
                        ]
                duration_value = rec.get("duration")
                if duration_value is None:
                    duration_value = result_duration
                try:
                    duration_number = (
                        float(duration_value) if duration_value is not None else None
                    )
                except (TypeError, ValueError):
                    duration_number = None
                if duration_number is not None and duration_number <= 0:
                    duration_number = None
                recordings.append(
                    {
                        "recording_mbid": str(rec.get("id") or ""),
                        "title": str(rec.get("title") or ""),
                        "artist": " ".join(a["name"] for a in artists).strip(),
                        "artists": [a["name"] for a in artists],
                        "duration": duration_number,
                        "releases": releases,
                        "score": score_val,
                        "fingerprint": True,
                    }
                )
        return recordings


# ---------------------------------------------------------------------------
# Fingerprint helper (fpcalc)
# ---------------------------------------------------------------------------


def fpcalc_binary(settings: Settings | None = None) -> str | None:
    configured = os.environ.get("VD_FPCALC_PATH") or str(
        getattr(settings, "fpcalc_path", "") or ""
    )
    if configured:
        candidate = Path(configured)
        return str(candidate) if candidate.is_file() else None
    return shutil.which("fpcalc")


def _nice_preexec() -> None:  # pragma: no cover - process priority best effort
    try:
        os.nice(10)
    except Exception:  # noqa: BLE001
        pass


def run_fpcalc_default(path: Path, binary: str, *, timeout: float = FPCALC_TIMEOUT) -> tuple[str, float]:
    command = [binary, "-json", str(path)]
    try:
        completed = subprocess.run(
            command,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
            preexec_fn=_nice_preexec if os.name == "posix" else None,
        )
    except subprocess.TimeoutExpired as exc:
        raise ProviderError("fpcalc_timeout", ERROR_TRANSIENT) from exc
    except OSError as exc:
        raise ProviderError("fpcalc_unavailable", ERROR_CONFIG) from exc
    if completed.returncode != 0:
        # Per-file decode/fingerprint failure must not suppress fingerprinting
        # for every other track until a config change.
        raise ProviderError("fpcalc_failed", ERROR_PERMANENT)
    output = (completed.stdout or "").strip()
    if len(output) > 1024 * 1024:
        raise ProviderError("fpcalc_failed", ERROR_PERMANENT)
    fingerprint = ""
    duration = 0.0
    try:
        parsed = json.loads(output)
        if isinstance(parsed, dict):
            fingerprint = str(parsed.get("fingerprint") or "")
            duration = float(parsed.get("duration") or 0.0)
    except (ValueError, TypeError):
        for line in output.splitlines():
            if line.startswith("FINGERPRINT="):
                fingerprint = line.split("=", 1)[1].strip()
            elif line.startswith("DURATION="):
                try:
                    duration = float(line.split("=", 1)[1].strip())
                except ValueError:
                    duration = 0.0
    if not fingerprint:
        raise ProviderError("fpcalc_failed", ERROR_PERMANENT)
    return fingerprint, duration


_FINGERPRINT_SEMAPHORE = threading.BoundedSemaphore(1)


@contextlib.contextmanager
def fingerprint_slot(settings: Settings | None = None):
    """One CPU fingerprint at a time globally (process lock + best-effort flock)."""

    lock_handle = None
    lock_path = os.environ.get("VD_FINGERPRINT_LOCK_PATH") or str(
        Path(tempfile.gettempdir()) / "vanilla-dream-radio-fingerprint.lock"
    )
    with _FINGERPRINT_SEMAPHORE:
        try:
            import fcntl

            flags = os.O_CREAT | os.O_RDWR
            try:
                fd = os.open(lock_path, flags, 0o666)
            except PermissionError:
                fd = os.open(lock_path, os.O_RDONLY)
            lock_handle = os.fdopen(fd, "r+") if os.access(lock_path, os.W_OK) else os.fdopen(fd, "r")
            try:
                fcntl.flock(lock_handle.fileno(), fcntl.LOCK_EX)
            except OSError:
                pass
        except Exception:  # noqa: BLE001 - process semaphore still bounds locally
            lock_handle = None
        try:
            yield
        finally:
            if lock_handle is not None:
                try:
                    import fcntl

                    fcntl.flock(lock_handle.fileno(), fcntl.LOCK_UN)
                except Exception:  # noqa: BLE001
                    pass
                try:
                    lock_handle.close()
                except Exception:  # noqa: BLE001
                    pass


# ---------------------------------------------------------------------------
# Rate limiting
# ---------------------------------------------------------------------------


class RateLimiter:
    """Small conservative provider limiter (shared process-wide by default)."""

    def __init__(self, *, monotonic: Callable[[], float] | None = None) -> None:
        self.monotonic = monotonic or time.monotonic
        self._lock = threading.Lock()
        self._next: dict[str, float] = {}
        self.intervals = {
            "musicbrainz": 1.0,
            "acoustid": 1.0,  # conservative global cap (<= 3/s per user key)
            "coverart": 0.25,
        }

    def wait_seconds(self, provider: str) -> float:
        interval = float(self.intervals.get(provider, 0.5))
        now = float(self.monotonic())
        with self._lock:
            nxt = self._next.get(provider, 0.0)
            if now < nxt:
                return max(0.0, nxt - now)
            self._next[provider] = now + interval
            return 0.0

    def reset(self, provider: str | None = None) -> None:
        with self._lock:
            if provider is None:
                self._next.clear()
            else:
                self._next.pop(provider, None)


SHARED_RATE_LIMITER = RateLimiter()


# ---------------------------------------------------------------------------
# Candidate cover staging / validation
# ---------------------------------------------------------------------------


def validate_cover_image_bytes(data: bytes) -> bytes:
    """Validate real JPEG/PNG/WebP and normalize with the existing cover pipeline."""

    if not data:
        raise ProviderError("cover_invalid", ERROR_PERMANENT)
    if len(data) > MAX_COVER_BYTES:
        raise ProviderError("cover_too_large", ERROR_PERMANENT)
    from PIL import Image

    try:
        with Image.open(io.BytesIO(data)) as image:
            if image.format not in ("JPEG", "PNG", "WEBP"):
                raise ProviderError("cover_invalid", ERROR_PERMANENT)
            width, height = image.size
            if width <= 0 or height <= 0:
                raise ProviderError("cover_invalid", ERROR_PERMANENT)
            if width > 10000 or height > 10000 or width * height > MAX_COVER_PIXELS:
                raise ProviderError("cover_too_large", ERROR_PERMANENT)
            image.verify()
    except ProviderError:
        raise
    except Exception as exc:  # noqa: BLE001 - SVG/HTML/broken image rejected
        raise ProviderError("cover_invalid", ERROR_PERMANENT) from exc
    try:
        from .. import media

        rendered = media._render_square_cover(io.BytesIO(data))
    except ApiError as exc:
        if exc.code == "cover_too_large":
            raise ProviderError("cover_too_large", ERROR_PERMANENT) from exc
        raise ProviderError("cover_invalid", ERROR_PERMANENT) from exc
    except Exception as exc:  # noqa: BLE001
        raise ProviderError("cover_invalid", ERROR_PERMANENT) from exc
    if len(rendered) > MAX_COVER_BYTES:
        raise ProviderError("cover_too_large", ERROR_PERMANENT)
    return rendered


def stage_cover_bytes(
    settings: Settings, raw_bytes: bytes, rel_path: str
) -> Path:
    """Validate/normalize and write one preview into station staging with ledger."""

    from .. import media

    rendered = validate_cover_image_bytes(raw_bytes)
    root = settings.db_path.parent / "enrichment" / "staging"
    root.mkdir(parents=True, exist_ok=True)
    destination = root / rel_path
    if not is_relative_to(destination, root):
        raise ProviderError("cover_invalid", ERROR_PERMANENT)
    destination.parent.mkdir(parents=True, exist_ok=True)
    with media.reserve_space(
        destination.parent,
        floor_bytes=max(0, int(settings.min_free_bytes or 0)),
        code="not_enough_space",
        message="Недостаточно свободного места для обложки.",
        settings=settings,
    ) as space:
        space.ensure(len(rendered))
        fd, temp_name = tempfile.mkstemp(
            prefix=".cand-", suffix=".jpg", dir=str(destination.parent)
        )
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(rendered)
                handle.flush()
                os.fsync(handle.fileno())
                space.note_written(len(rendered))
            os.replace(temp_name, destination)
        except BaseException:
            try:
                os.unlink(temp_name)
            except OSError:
                pass
            raise
    return destination
