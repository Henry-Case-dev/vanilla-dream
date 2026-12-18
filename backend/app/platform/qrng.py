"""Shared platform QRNG service: ANU -> LfDR -> SystemRandom.

This module owns the gateway-side entropy buffers and the shared, atomic
monthly ANU quota ledger. It is independent of the music queue/shuffle state
inside individual station runtimes: symbols used for station logos never
mutate playback state, and raw bytes are never issued twice.
"""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import random
import socket
import sqlite3
import ssl
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import HTTPRedirectHandler, Request, build_opener

from app.util import ApiError, Clock

from . import db
from .constants import COLOR_ALLOWLIST, COLOR_SET, ICON_ALLOWLIST, ICON_SET
from .crypto import decrypt_secret, key_digest, key_identifier, load_platform_secret

LOGGER = logging.getLogger("vdradio.platform.qrng")

SOURCE_ANU = "anu"
SOURCE_LFDR = "lfdr"
SOURCE_SYSTEM = "local"
SOURCE_LABELS = {
    SOURCE_ANU: "ANU Quantum Numbers",
    SOURCE_LFDR: "LfDR",
    SOURCE_SYSTEM: "SystemRandom",
}
ANU_BLOCK_BYTES = 1024
LFDR_BLOCK_BYTES = 1024
DEFAULT_TIMEOUT = 2.0
MAX_RESPONSE_BYTES = 65536
MAX_REQUEST_BYTES = 65536
VALIDATION_BYTES = 64
MAX_BUFFER_BYTES = 65536

GLOBAL_KEY_SETTING = "anu_global_key_encrypted"
GLOBAL_KEY_DIGEST_SETTING = "anu_global_key_digest"


class RandomSourceError(RuntimeError):
    def __init__(self, message: str, category: str = "error") -> None:
        super().__init__(message)
        self.category = category


@dataclass
class _SourceState:
    source: str
    identity: str
    url: str
    key_digest: str = ""
    data: bytearray = field(default_factory=bytearray)
    retry_at: float = 0.0
    consecutive_failures: int = 0
    last_error: str | None = None
    last_error_at: str | None = None
    last_success_at: str | None = None
    last_used_at: str | None = None
    error_month: str = ""
    generation: int = 0


class _SameHostRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: ANN001
        from urllib.parse import urlparse

        if urlparse(req.full_url).netloc.lower() != urlparse(newurl).netloc.lower():
            raise RandomSourceError("random provider redirect blocked", "redirect")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _default_opener():
    return build_opener(_SameHostRedirect())


def _read_limited(response) -> bytes:
    body = response.read(MAX_RESPONSE_BYTES + 1)
    if len(body) > MAX_RESPONSE_BYTES:
        raise RandomSourceError("random provider response too large", "invalid_response")
    return body


def _retry_after_seconds(headers) -> float | None:
    raw = headers.get("Retry-After") if headers is not None else None
    if not raw:
        return None
    try:
        return max(0.0, float(raw))
    except (TypeError, ValueError):
        pass
    try:
        when = parsedate_to_datetime(str(raw))
        if when.tzinfo is None:
            when = when.replace(tzinfo=timezone.utc)
        return max(0.0, (when - datetime.now(timezone.utc)).total_seconds())
    except (TypeError, ValueError, OverflowError):
        return None


def _body_text(raw: object) -> str:
    if isinstance(raw, (bytes, bytearray)):
        return bytes(raw[:MAX_RESPONSE_BYTES]).decode("utf-8", "replace")
    return ""


_QUOTA_MESSAGES = frozenset(
    {
        "limit exceeded",
        "quota exceeded",
        "quota exhausted",
        "monthly limit exceeded",
        "monthly limit reached",
        "monthly quota exceeded",
        "monthly quota exhausted",
        "quota limit exceeded",
        "quota limit reached",
    }
)
_RATE_LIMIT_MARKERS = (
    "rate limit",
    "rate-limit",
    "ratelimit",
    "too many requests",
    "throttl",
    "requests per second",
)


def _normalize_error_message(value: object) -> str:
    if not isinstance(value, str):
        return ""
    normalized = " ".join(value.strip().lower().split())
    return normalized.rstrip(".!;:")


def _message_indicates_monthly_quota(value: object) -> bool:
    normalized = _normalize_error_message(value)
    if not normalized:
        return False
    if any(marker in normalized for marker in _RATE_LIMIT_MARKERS):
        return False
    if normalized in _QUOTA_MESSAGES:
        return True
    has_period = any(word in normalized for word in ("quota", "monthly"))
    has_limit = any(
        word in normalized
        for word in ("limit", "exceed", "exhaust", "reached")
    )
    return has_period and has_limit


def _iter_error_messages(value: object):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for key in ("message", "error", "detail", "title", "code", "status"):
            if key in value:
                yield from _iter_error_messages(value[key])
    elif isinstance(value, list):
        for item in value:
            yield from _iter_error_messages(item)


def _looks_like_quota_body(text: str) -> bool:
    """Recognise ANU's exact monthly quota response ("Limit Exceeded").

    Production ANU returns HTTP 429 with ``{"message": "Limit Exceeded"}``
    when the free plan's 100 requests per calendar month are spent. This is
    deliberately matched against normalized message values, never a raw
    substring: ``{"message": "Rate limit exceeded"}`` (and generic 429 rate
    limits) must stay a temporary ``rate_limited`` error.
    """

    if not text or not text.strip():
        return False
    try:
        parsed = json.loads(text)
    except (TypeError, ValueError):
        return _message_indicates_monthly_quota(text)
    candidates = list(_iter_error_messages(parsed))
    if not candidates:
        return False
    return any(_message_indicates_monthly_quota(item) for item in candidates)


def _http_error_body(exc: HTTPError) -> bytes:
    reader = getattr(exc, "read", None)
    if not callable(reader):
        return b""
    try:
        raw = reader(MAX_RESPONSE_BYTES + 1)
    except Exception:  # noqa: BLE001 - an error body is best-effort metadata
        return b""
    if isinstance(raw, (bytes, bytearray)):
        return bytes(raw[:MAX_RESPONSE_BYTES])
    return b""


def _classify_status(status: int, body: bytes, headers=None) -> RandomSourceError:
    if status in (401, 403):
        return RandomSourceError("random provider rejected the key", "auth")
    if status == 429:
        quota = _looks_like_quota_body(_body_text(body))
        error = RandomSourceError(
            "random provider monthly quota exhausted"
            if quota
            else "random provider rate limited",
            "quota_exhausted" if quota else "rate_limited",
        )
        error.retry_after = _retry_after_seconds(headers)  # type: ignore[attr-defined]
        return error
    if 500 <= status < 600:
        return RandomSourceError("random provider server error", "server")
    return RandomSourceError("random provider HTTP error", "http_error")


def _classify(exc: BaseException) -> RandomSourceError:
    if isinstance(exc, RandomSourceError):
        return exc
    if isinstance(exc, HTTPError):
        code = int(getattr(exc, "code", 0) or 0)
        body = _http_error_body(exc) if code == 429 else b""
        return _classify_status(code, body, getattr(exc, "headers", None))
    if isinstance(exc, (TimeoutError, socket.timeout)):
        return RandomSourceError("random provider timeout", "timeout")
    if isinstance(exc, ssl.SSLError):
        return RandomSourceError("random provider TLS error", "tls")
    if isinstance(exc, URLError):
        reason = getattr(exc, "reason", None)
        if isinstance(reason, (TimeoutError, socket.timeout)):
            return RandomSourceError("random provider timeout", "timeout")
        if isinstance(reason, ssl.SSLError):
            return RandomSourceError("random provider TLS error", "tls")
        return RandomSourceError("random provider network error", "network")
    return RandomSourceError("random provider request failed", "network")


def _now_iso(clock: Clock | None = None) -> str:
    now = clock.now() if clock is not None else datetime.now(timezone.utc)
    return now.isoformat(timespec="seconds")


class QRNGService:
    """Platform-owned entropy, provider validation, buffers and quota ledger."""

    def __init__(
        self,
        settings,
        clock: Clock | None = None,
        *,
        fetch_anu=None,
        fetch_lfdr=None,
        local_factory=random.SystemRandom,
    ) -> None:
        self.settings = settings
        self.clock = clock or Clock()
        self._fetch_anu_override = fetch_anu
        self._fetch_lfdr_override = fetch_lfdr
        self._local_factory = local_factory
        self._lock = threading.RLock()
        self._states: dict[tuple[str, str], _SourceState] = {}
        self._last_used = {"source": None, "at": None}
        self._validation_cache: dict[str, float] = {}
        self._secret = load_platform_secret(settings)

    # ------------------------------------------------------------------
    # Provider transport
    # ------------------------------------------------------------------
    def fetch_anu(self, key: str, url: str, length: int) -> bytes:
        if self._fetch_anu_override is not None:
            data = self._fetch_anu_override(key, url, length)
        else:
            data = self._default_fetch_anu(key, url, length)
        if not isinstance(data, (bytes, bytearray)) or len(data) != length:
            raise RandomSourceError("invalid ANU data length", "invalid_response")
        return bytes(data)

    def _default_fetch_anu(self, key: str, url: str, length: int) -> bytes:
        if not (1 <= length <= 1024):
            raise RandomSourceError("invalid ANU request length", "invalid_request")
        query = urlencode({"length": length, "type": "uint8"})
        separator = "&" if "?" in url else "?"
        request = Request(
            f"{url}{separator}{query}",
            headers={"x-api-key": key, "Accept": "application/json"},
        )
        try:
            with _default_opener().open(request, timeout=DEFAULT_TIMEOUT) as response:
                status = int(getattr(response, "status", 200) or 200)
                if status != 200:
                    body = _read_limited(response)
                    raise _classify_status(
                        status, body, getattr(response, "headers", None)
                    )
                body = _read_limited(response)
        except RandomSourceError:
            raise
        except BaseException as exc:  # noqa: BLE001
            raise _classify(exc) from exc
        try:
            payload = json.loads(body)
        except (TypeError, ValueError) as exc:
            raise RandomSourceError("invalid ANU JSON", "invalid_response") from exc
        if not isinstance(payload, dict):
            raise RandomSourceError("invalid ANU response", "invalid_response")
        data = payload.get("data")
        if not isinstance(data, list) or len(data) != length:
            raise RandomSourceError("invalid ANU data length", "invalid_response")
        result = bytearray()
        for value in data:
            if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= 255:
                raise RandomSourceError("invalid ANU data value", "invalid_response")
            result.append(value)
        return bytes(result)

    def fetch_lfdr(self, url: str, length: int) -> bytes:
        if self._fetch_lfdr_override is not None:
            data = self._fetch_lfdr_override(url, length)
        else:
            data = self._default_fetch_lfdr(url, length)
        if not isinstance(data, (bytes, bytearray)) or len(data) != length:
            raise RandomSourceError("invalid LfDR data length", "invalid_response")
        return bytes(data)

    def _default_fetch_lfdr(self, url: str, length: int) -> bytes:
        if not (1 <= length <= 1024):
            raise RandomSourceError("invalid LfDR request length", "invalid_request")
        query = urlencode({"length": length, "format": "HEX"})
        separator = "&" if "?" in url else "?"
        request = Request(
            f"{url}{separator}{query}", headers={"Accept": "application/json"}
        )
        try:
            with _default_opener().open(request, timeout=DEFAULT_TIMEOUT) as response:
                status = int(getattr(response, "status", 200) or 200)
                if status != 200:
                    body = _read_limited(response)
                    raise _classify_status(
                        status, body, getattr(response, "headers", None)
                    )
                body = _read_limited(response)
        except RandomSourceError:
            raise
        except BaseException as exc:  # noqa: BLE001
            raise _classify(exc) from exc
        try:
            payload = json.loads(body)
        except (TypeError, ValueError) as exc:
            raise RandomSourceError("invalid LfDR JSON", "invalid_response") from exc
        if not isinstance(payload, dict):
            raise RandomSourceError("invalid LfDR response", "invalid_response")
        raw = payload.get("qrn")
        if not isinstance(raw, str) or len(raw) != length * 2:
            raise RandomSourceError("invalid LfDR data length", "invalid_response")
        try:
            result = bytes.fromhex(raw)
        except ValueError as exc:
            raise RandomSourceError("invalid LfDR hex", "invalid_response") from exc
        if len(result) != length:
            raise RandomSourceError("invalid LfDR data length", "invalid_response")
        return result

    # ------------------------------------------------------------------
    # Shared quota ledger (atomic across processes/threads)
    # ------------------------------------------------------------------
    def _now_utc(self) -> datetime:
        now = self.clock.now() if self.clock is not None else datetime.now(timezone.utc)
        if now.tzinfo is None:
            return now.replace(tzinfo=timezone.utc)
        return now.astimezone(timezone.utc)

    def _month_key(self) -> str:
        return self._now_utc().strftime("%Y-%m")

    def _quota_period(self) -> dict:
        """Return the ANU calendar-month quota period (UTC) from the clock.

        ANU's free plan is documented as 100 requests per calendar month. The
        ledger uses UTC calendar months; the next reset is the first day of
        the following month at 00:00 UTC.
        """

        now = self._now_utc()
        month = now.strftime("%Y-%m")
        if now.month == 12:
            next_year, next_month = now.year + 1, 1
        else:
            next_year, next_month = now.year, now.month + 1
        period_start = datetime(now.year, now.month, 1, tzinfo=timezone.utc)
        reset_at = datetime(next_year, next_month, 1, tzinfo=timezone.utc)
        return {
            "month": month,
            "period": "monthly",
            "period_timezone": "UTC",
            "period_start": period_start.isoformat(timespec="seconds"),
            "reset_at": reset_at.isoformat(timespec="seconds"),
        }

    def _platform_setting(self, key: str) -> str:
        conn = None
        try:
            conn = db.open_db(self.settings)
            value = db.get_setting(conn, key)
            return str(value) if value not in (None, "") else ""
        except sqlite3.Error:
            return ""
        finally:
            if conn is not None:
                conn.close()

    def _anu_url(self) -> str:
        return self._platform_setting("anu_api_url") or str(
            getattr(self.settings, "anu_api_url", "") or ""
        )

    def _lfdr_url(self) -> str:
        return self._platform_setting("lfdr_api_url") or str(
            getattr(self.settings, "lfdr_api_url", "") or ""
        )

    def quota_limit(self) -> int:
        stored = self._platform_setting("anu_monthly_quota")
        try:
            if stored:
                return max(1, int(stored))
            return max(1, int(getattr(self.settings, "anu_monthly_quota", 100)))
        except (TypeError, ValueError):
            return 100

    def reserve_anu_request(self, key: str) -> bool:
        digest = key_digest(key)
        month = self._month_key()
        limit = self.quota_limit()
        stamp = _now_iso(self.clock)
        conn = db.open_db(self.settings)
        try:
            with db.transaction(conn):
                row = conn.execute(
                    "SELECT used FROM quota_ledger WHERE key_digest = ? AND month = ?",
                    (digest, month),
                ).fetchone()
                used = int(row["used"] or 0) if row is not None else 0
                if used >= limit:
                    return False
                conn.execute(
                    "INSERT INTO quota_ledger(key_digest, month, used, updated_at) "
                    "VALUES(?, ?, ?, ?) "
                    "ON CONFLICT(key_digest, month) DO UPDATE SET "
                    "used = excluded.used, updated_at = excluded.updated_at",
                    (digest, month, used + 1, stamp),
                )
            return True
        finally:
            conn.close()

    def quota_snapshot(self, key: str) -> dict:
        limit = self.quota_limit()
        period = self._quota_period()
        month = period["month"]
        used = 0
        if key:
            digest = key_digest(key)
            conn = db.open_db(self.settings)
            try:
                row = conn.execute(
                    "SELECT used FROM quota_ledger WHERE key_digest = ? AND month = ?",
                    (digest, month),
                ).fetchone()
                used = int(row["used"] or 0) if row is not None else 0
            finally:
                conn.close()
        ratio = min(max(used / limit, 0.0), 1.0) if limit > 0 else 0.0
        return {
            "provider": SOURCE_ANU,
            "scope": "key",
            "scope_mode": "global",
            "per_station": False,
            "shared": True,
            "limit": limit,
            "used": used,
            "remaining": max(0, limit - used),
            "fill_ratio": round(ratio, 4),
            "fill_percent": int(round(ratio * 100)),
            "month": month,
            "persisted": True,
            "authoritative": True,
            "period": period["period"],
            "period_timezone": period["period_timezone"],
            "period_start": period["period_start"],
            "reset_at": period["reset_at"],
        }

    # ------------------------------------------------------------------
    # Global / station key resolution and encrypted storage
    # ------------------------------------------------------------------
    def bootstrap_global_key(self) -> None:
        """Persist a deployment-provided key once; never overwrite stored key."""

        conn = db.open_db(self.settings)
        try:
            row = conn.execute(
                "SELECT value FROM platform_settings WHERE key = ?",
                (GLOBAL_KEY_SETTING,),
            ).fetchone()
            if row is not None:
                return
            seed = str(getattr(self.settings, "anu_api_key", "") or "").strip()
            stamp = _now_iso(self.clock)
            if seed:
                db.set_setting(conn, GLOBAL_KEY_SETTING, self.encrypt_key(seed), stamp)
                db.set_setting(
                    conn, GLOBAL_KEY_DIGEST_SETTING, self.key_identifier(seed), stamp
                )
            else:
                db.set_setting(conn, GLOBAL_KEY_SETTING, "", stamp)
            conn.commit()
        finally:
            conn.close()

    def key_identifier(self, value: str) -> str:
        """Opaque public identifier for an ANU key (never raw SHA-256)."""

        if not value:
            return ""
        return key_identifier(self._secret, value)

    def encrypt_key(self, value: str) -> str:
        from .crypto import encrypt_secret

        return encrypt_secret(self._secret, value)

    def decrypt_key(self, ciphertext: str | None) -> str:
        return decrypt_secret(self._secret, ciphertext)

    def get_global_key(self, conn=None) -> str:
        own_conn = conn is None
        conn = conn or db.open_db(self.settings)
        try:
            ciphertext = db.get_setting(conn, GLOBAL_KEY_SETTING)
            if not ciphertext:
                return ""
            decrypted = self.decrypt_key(ciphertext)
            return decrypted or ""
        finally:
            if own_conn:
                conn.close()

    def _bump_generation(self, conn, stamp: str) -> int:
        try:
            current = int(db.get_setting(conn, "anu_generation", "1") or 1)
        except (TypeError, ValueError):
            current = 1
        new_value = max(1, current) + 1
        db.set_setting(conn, "anu_generation", str(new_value), stamp)
        return new_value

    def global_generation(self, conn=None) -> int:
        raw = self._platform_setting("anu_generation")
        if not raw and conn is not None:
            raw = db.get_setting(conn, "anu_generation", "") or ""
        try:
            return max(1, int(raw)) if raw else 1
        except (TypeError, ValueError):
            return 1

    def invalidate_key(self, key: str | None) -> None:
        """Drop buffered bytes and bump generation for a changed key identity."""

        if not key:
            return
        digest = key_digest(key)
        with self._lock:
            for state in self._states.values():
                if state.key_digest == digest:
                    state.data.clear()
                    state.generation += 1
            for identity in list(self._validation_cache):
                if identity.startswith(digest):
                    self._validation_cache.pop(identity, None)

    def set_global_key(self, key: str, conn=None) -> None:
        key = str(key or "").strip()
        if not key:
            raise ApiError(422, "anu_key_missing", "Введите ключ ANU.")
        own_conn = conn is None
        conn = conn or db.open_db(self.settings)
        try:
            old_key = self.get_global_key(conn)
            stamp = _now_iso(self.clock)
            ciphertext = self.encrypt_key(key)
            db.set_setting(conn, GLOBAL_KEY_SETTING, ciphertext, stamp)
            db.set_setting(conn, GLOBAL_KEY_DIGEST_SETTING, self.key_identifier(key), stamp)
            self._bump_generation(conn, stamp)
            conn.commit()
            self.invalidate_key(old_key)
            self.invalidate_key(key)
        finally:
            if own_conn:
                conn.close()

    def clear_global_key(self) -> None:
        conn = db.open_db(self.settings)
        try:
            old_key = self.get_global_key(conn)
            stamp = _now_iso(self.clock)
            db.set_setting(conn, GLOBAL_KEY_SETTING, "", stamp)
            db.delete_setting(conn, GLOBAL_KEY_DIGEST_SETTING)
            self._bump_generation(conn, stamp)
            conn.commit()
            self.invalidate_key(old_key)
        finally:
            conn.close()

    def station_effective_key(self, station_row, conn=None) -> tuple[str, str]:
        """Return (mode, effective_key) for a station row; never borrows global for own."""

        if station_row is None:
            return "global", self.get_global_key(conn)
        mode = str(station_row["anu_mode"] or "inherit")
        if mode == "own":
            return "own", self.decrypt_key(station_row["anu_key_encrypted"])
        return "inherit", self.get_global_key(conn)

    def station_has_own_key(self, station_row) -> bool:
        return bool(self.decrypt_key(station_row["anu_key_encrypted"])) if station_row is not None else False

    def global_has_key(self, conn=None) -> bool:
        return bool(self.get_global_key(conn))

    # ------------------------------------------------------------------
    # Buffers / provider refill
    # ------------------------------------------------------------------
    def _state_for(self, source: str, identity: str, url: str, digest: str = "") -> _SourceState:
        key = (source, identity)
        state = self._states.get(key)
        if state is None:
            state = _SourceState(source=source, identity=identity, url=url, key_digest=digest)
            self._states[key] = state
        return state

    def _record_error(self, state: _SourceState, category: str, retry_after=None) -> None:
        at = _now_iso(self.clock)
        state.last_error = category
        state.last_error_at = at
        state.error_month = (
            self._month_key()
            if category in ("quota", "quota_exhausted")
            else ""
        )
        state.consecutive_failures += 1
        now = time.monotonic()
        if category == "auth":
            state.retry_at = float("inf")
        elif category in ("rate_limited", "quota", "quota_exhausted"):
            state.retry_at = now + (retry_after if retry_after is not None else 3600.0)
        elif category == "invalid_response":
            state.retry_at = now + 300.0
        else:
            state.retry_at = now + min(
                600.0, 15.0 * (2 ** max(0, state.consecutive_failures - 1))
            )

    def _record_success(self, state: _SourceState) -> None:
        at = _now_iso(self.clock)
        state.last_success_at = at
        state.consecutive_failures = 0
        state.retry_at = 0.0
        state.last_error = None
        state.last_error_at = None
        state.error_month = ""

    def _clear_stale_quota_error(self, state: _SourceState) -> None:
        """Drop a previous month's quota cooldown when the ledger rolls over."""

        if state.error_month and state.error_month != self._month_key():
            state.last_error = None
            state.last_error_at = None
            state.error_month = ""
            state.consecutive_failures = 0
            state.retry_at = 0.0

    def _record_used(self, source: str) -> None:
        with self._lock:
            self._last_used = {"source": source, "at": _now_iso(self.clock)}

    def _read_exact_source(self, source: str, key: str, url: str, length: int) -> bytes:
        """Read exactly ``length`` bytes from one source without mixing sources."""

        if source == SOURCE_ANU:
            digest = key_digest(key)
            identity = f"{digest}:{url}"
            block = ANU_BLOCK_BYTES
        else:
            digest = ""
            identity = url
            block = LFDR_BLOCK_BYTES
        state = self._state_for(source, identity, url, digest)
        with self._lock:
            self._clear_stale_quota_error(state)
            if time.monotonic() < state.retry_at:
                raise RandomSourceError(
                    "random source cooling down", state.last_error or "cooldown"
                )
            if len(state.data) >= length:
                chunk = bytes(state.data[:length])
                del state.data[:length]
                state.last_used_at = _now_iso(self.clock)
                return chunk
            collected = bytearray()
            while len(collected) < length:
                buffered = len(state.data)
                if buffered:
                    take = min(buffered, length - len(collected))
                    collected.extend(state.data[:take])
                    del state.data[:take]
                    continue
                if time.monotonic() < state.retry_at:
                    raise RandomSourceError(
                        "random source cooling down", state.last_error or "cooldown"
                    )
                try:
                    if source == SOURCE_ANU:
                        if not self.reserve_anu_request(key):
                            self._record_error(state, "quota")
                            raise RandomSourceError("ANU monthly quota exhausted", "quota")
                        data = self.fetch_anu(key, url, block)
                    else:
                        data = self.fetch_lfdr(url, block)
                except RandomSourceError as exc:
                    self._record_error(state, exc.category, getattr(exc, "retry_after", None))
                    raise
                except BaseException as exc:  # noqa: BLE001
                    mapped = _classify(exc)
                    self._record_error(
                        state, mapped.category, getattr(mapped, "retry_after", None)
                    )
                    raise mapped from exc
                self._record_success(state)
                if len(data) > MAX_BUFFER_BYTES:
                    data = data[:MAX_BUFFER_BYTES]
                state.data.extend(data)
            state.last_used_at = _now_iso(self.clock)
            return bytes(collected)

    # ------------------------------------------------------------------
    # SystemRandom fallback
    # ------------------------------------------------------------------
    def _local_take(self, length: int) -> bytes:
        generator = self._local_factory()
        randbytes = getattr(generator, "randbytes", None)
        if callable(randbytes):
            data = randbytes(length)
            if isinstance(data, (bytes, bytearray)) and len(data) == length:
                return bytes(data)
        getrandbits = getattr(generator, "getrandbits", None)
        if callable(getrandbits):
            return bytes(int(getrandbits(8)) & 0xFF for _ in range(length))
        raise RandomSourceError("local random source unavailable", "local_error")

    @staticmethod
    def _randbelow_with(m: int, read_exact) -> int:
        if m < 1:
            raise ValueError("m must be positive")
        if m == 1:
            return 0
        byte_count = ((m - 1).bit_length() + 7) // 8
        universe = 1 << (8 * byte_count)
        limit = universe - (universe % m)
        while True:
            raw = read_exact(byte_count)
            if raw is None or len(raw) != byte_count:
                raise RandomSourceError("random source exhausted", "buffer_empty")
            value = int.from_bytes(raw, "big")
            if value < limit:
                return value % m
            # Rejected bytes are consumed and never returned to any buffer.

    def _chain(self, mode: str, key: str) -> list[tuple[str, str, str]]:
        attempts: list[tuple[str, str, str]] = []
        anu_url = self._anu_url()
        lfdr_url = self._lfdr_url()
        if key and anu_url:
            attempts.append((SOURCE_ANU, key, anu_url))
        if lfdr_url:
            attempts.append((SOURCE_LFDR, "", lfdr_url))
        return attempts

    def _run_operation(self, operation, station_row=None, conn=None):
        mode, key = self.station_effective_key(station_row, conn)
        for source, key_value, url in self._chain(mode, key):
            try:
                if source == SOURCE_ANU:
                    result = operation(source, lambda n: self._read_exact_source(
                        SOURCE_ANU, key_value, url, n
                    ))
                else:
                    result = operation(source, lambda n: self._read_exact_source(
                        SOURCE_LFDR, "", url, n
                    ))
                return result, source
            except (RandomSourceError, OSError) as exc:
                LOGGER.debug("QRNG source %s failed: %s", source, type(exc).__name__)
                state = self._state_for(
                    source,
                    f"{key_digest(key_value)}:{url}" if source == SOURCE_ANU else url,
                    url,
                    key_digest(key_value) if source == SOURCE_ANU else "",
                )
                if isinstance(exc, RandomSourceError):
                    # Preserve auth backoff for the candidate; transient errors
                    # during a failed operation are already recorded.
                    if state.last_error is None:
                        self._record_error(state, exc.category)
                continue
        # SystemRandom always completes the operation from a single source.
        result = operation(SOURCE_SYSTEM, self._local_take)
        return result, SOURCE_SYSTEM

    # ------------------------------------------------------------------
    # Public operations
    # ------------------------------------------------------------------
    def _record_music_source(self, source: str, station_row=None) -> None:
        """Record the last source used for a music-shuffle byte request.

        Logo generation never calls this method, so draft/station logo clicks
        do not affect music shuffle diagnostics.
        """

        stamp = _now_iso(self.clock)
        self._record_used(source)
        if station_row is None:
            return
        station_id = str(station_row["id"])
        conn = None
        try:
            conn = db.open_db(self.settings)
            with db.transaction(conn):
                conn.execute(
                    "INSERT INTO station_anu_state(station_id, last_used_source, last_used_at) "
                    "VALUES(?, ?, ?) "
                    "ON CONFLICT(station_id) DO UPDATE SET "
                    "last_used_source = excluded.last_used_source, "
                    "last_used_at = excluded.last_used_at",
                    (station_id, source, stamp),
                )
        except (sqlite3.Error, KeyError):
            pass
        finally:
            if conn is not None:
                conn.close()

    def _station_last_used(self, conn, station_id: str) -> dict:
        own_conn = conn is None
        conn = conn or db.open_db(self.settings)
        try:
            row = conn.execute(
                "SELECT last_used_source, last_used_at FROM station_anu_state WHERE station_id = ?",
                (station_id,),
            ).fetchone()
            if row is None:
                return {"source": None, "at": None}
            return {"source": row["last_used_source"], "at": row["last_used_at"]}
        except sqlite3.Error:
            return {"source": None, "at": None}
        finally:
            if own_conn:
                conn.close()

    def read_bytes(
        self, length: int, station_row=None, conn=None
    ) -> dict:
        try:
            length = int(length)
        except (TypeError, ValueError):
            raise ApiError(422, "invalid_length", "Некорректная длина запроса случайных байт.")
        if not 1 <= length <= MAX_REQUEST_BYTES:
            raise ApiError(
                422,
                "invalid_length",
                f"Длина должна быть от 1 до {MAX_REQUEST_BYTES} байт.",
            )

        def operation(source, read_exact):
            return read_exact(length)

        data, source = self._run_operation(operation, station_row, conn)
        self._record_music_source(source, station_row)
        return {
            "bytes": data,
            "source": source,
            "source_label": SOURCE_LABELS[source],
            "length": len(data),
        }

    def select_logo(
        self,
        station_row=None,
        conn=None,
        exclude: set[tuple[str, str]] | None = None,
    ) -> dict:
        excluded = {combo for combo in (exclude or set()) if combo in {
            (i, c) for i in ICON_ALLOWLIST for c in COLOR_ALLOWLIST
        }}
        all_combos = [(icon, color) for icon in ICON_ALLOWLIST for color in COLOR_ALLOWLIST]
        available = [combo for combo in all_combos if combo not in excluded]
        if not available:
            available = all_combos

        def operation(source, read_exact):
            index = self._randbelow_with(len(available), read_exact)
            icon, color = available[index]
            if icon not in ICON_SET or color not in COLOR_SET:  # defensive
                raise RandomSourceError("invalid logo choice", "invalid_response")
            return icon, color

        (icon, color), source = self._run_operation(operation, station_row, conn)
        return {"icon": icon, "color": color, "source": source}

    def validate_key(self, candidate: str, station_row=None) -> dict:
        """Validate an ANU key without mutating saved config or buffers."""

        candidate = str(candidate or "").strip()
        if not candidate:
            return {"ok": False, "category": "not_configured", "cached": False}
        url = self._anu_url()
        if not url:
            return {"ok": False, "category": "not_configured", "cached": False}
        identity = f"{key_digest(candidate)}:{url}"
        cached_at = self._validation_cache.get(identity)
        if cached_at is not None and (time.monotonic() - cached_at) <= 300.0:
            return {"ok": True, "category": None, "cached": True, "retryable": False}
        state = self._state_for(
            SOURCE_ANU,
            identity,
            url,
            key_digest(candidate),
        )
        with self._lock:
            self._clear_stale_quota_error(state)
        if not self.reserve_anu_request(candidate):
            with self._lock:
                self._record_error(state, "quota")
            return {
                "ok": False,
                "category": "quota_exhausted",
                "cached": False,
                "retryable": True,
            }
        try:
            self.fetch_anu(candidate, url, VALIDATION_BYTES)
        except RandomSourceError as exc:
            with self._lock:
                self._validation_cache.pop(identity, None)
                self._record_error(state, exc.category, getattr(exc, "retry_after", None))
            return {
                "ok": False,
                "category": exc.category,
                "cached": False,
                "retryable": exc.category
                in (
                    "network",
                    "timeout",
                    "server",
                    "tls",
                    "rate_limited",
                    "quota",
                    "quota_exhausted",
                ),
            }
        except BaseException as exc:  # noqa: BLE001
            mapped = _classify(exc)
            with self._lock:
                self._validation_cache.pop(identity, None)
                self._record_error(state, mapped.category, getattr(mapped, "retry_after", None))
            return {
                "ok": False,
                "category": mapped.category,
                "cached": False,
                "retryable": mapped.category
                in (
                    "network",
                    "timeout",
                    "server",
                    "tls",
                    "rate_limited",
                    "quota",
                    "quota_exhausted",
                ),
            }
        with self._lock:
            self._record_success(state)
            self._validation_cache[identity] = time.monotonic()
        return {"ok": True, "category": None, "cached": False, "retryable": False}

    # ------------------------------------------------------------------
    # Status diagnostics (never contains keys or raw digests)
    # ------------------------------------------------------------------
    @staticmethod
    def _classify_source_state(
        configured: bool,
        active_error: str | None,
        last_success_at: str | None,
        quota: dict | None,
    ) -> tuple[str, str]:
        """Return ``(state, availability)`` for one random source.

        ``state`` keeps the historical public values where possible; the
        additive ``availability`` separates provider limits from app errors:
        active_connected, quota_exhausted, rate_limited,
        temporarily_unavailable, key_rejected, not_configured, unknown.
        """

        if not configured:
            return "not_configured", "not_configured"
        if (
            quota is not None
            and quota.get("remaining") is not None
            and quota.get("remaining") <= 0
        ):
            return "quota_exhausted", "quota_exhausted"
        if active_error:
            if active_error in ("quota", "quota_exhausted"):
                return "quota_exhausted", "quota_exhausted"
            if active_error == "auth":
                return "auth_error", "key_rejected"
            if active_error == "rate_limited":
                return "rate_limited", "rate_limited"
            return "temporarily_unavailable", "temporarily_unavailable"
        if last_success_at:
            return "connected", "active_connected"
        return "unknown", "unknown"

    @staticmethod
    def _key_status(
        configured: bool,
        key_present: bool,
        active_error: str | None,
        last_success_at: str | None,
    ) -> str:
        if not configured or not key_present:
            return "not_configured"
        if active_error == "auth":
            return "key_rejected"
        if last_success_at:
            return "connected"
        return "unknown"

    def _source_payload(self, source: str, key: str, url: str, quota: dict | None) -> dict:
        if source == SOURCE_ANU:
            configured = bool(key and url)
            identity = f"{key_digest(key)}:{url}" if configured else ""
            digest = key_digest(key) if configured else ""
        else:
            configured = bool(url)
            identity = url if configured else ""
            digest = ""
        with self._lock:
            state = self._states.get((source, identity))
            if state is not None:
                self._clear_stale_quota_error(state)
            active_error = None
            if state is not None and state.last_error and (
                not state.last_success_at
                or (state.last_error_at or "") >= state.last_success_at
            ):
                active_error = state.last_error
            last_success_at = state.last_success_at if state is not None else None
            status, availability = self._classify_source_state(
                configured, active_error, last_success_at, quota
            )
            key_status = self._key_status(
                configured, bool(key), active_error, last_success_at
            ) if source == SOURCE_ANU else None
            payload = {
                "source": source,
                "label": SOURCE_LABELS.get(source, source),
                "configured": configured,
                "state": status,
                "availability": availability,
                "buffered_bytes": len(state.data) if state is not None else 0,
                "last_error": state.last_error if state is not None else None,
                "last_error_at": state.last_error_at if state is not None else None,
                "last_success_at": state.last_success_at if state is not None else None,
                "last_used_at": state.last_used_at if state is not None else None,
            }
        if source == SOURCE_ANU:
            payload["key_status"] = key_status
        return payload

    def status(self, station_row=None, conn=None) -> dict:
        mode, key = self.station_effective_key(station_row, conn)
        if station_row is None:
            mode_label = "global"
            has_own = False
        else:
            mode_label = mode
            has_own = mode == "own"
        anu_url = self._anu_url()
        lfdr_url = self._lfdr_url()
        quota = self.quota_snapshot(key)
        quota["scope_mode"] = mode_label
        quota["shared"] = mode_label != "own"
        anu_payload = self._source_payload(SOURCE_ANU, key, anu_url, quota)
        lfdr_payload = self._source_payload(SOURCE_LFDR, "", lfdr_url, None)
        if station_row is not None:
            last_used = self._station_last_used(conn, str(station_row["id"]))
        else:
            with self._lock:
                last_used = dict(self._last_used)
        configured = bool(key and anu_url)
        state = anu_payload["state"]
        availability = anu_payload["availability"]
        key_status = anu_payload.get("key_status") or "not_configured"
        last_check_at = (
            anu_payload.get("last_success_at")
            or anu_payload.get("last_error_at")
        )
        last_source = last_used.get("source")
        payload = {
            "mode": mode_label,
            "configured": configured,
            "has_key": bool(key),
            "has_own_key": has_own,
            "own_configured": bool(has_own and key),
            "shared_configured": bool(mode != "own" and key),
            "effective_configured": configured,
            "key_status": key_status,
            "state": state,
            "availability": availability,
            "source_availability": availability,
            "last_check_at": last_check_at,
            "last_error": anu_payload.get("last_error"),
            "last_error_at": anu_payload.get("last_error_at"),
            "last_used_source": last_source,
            "last_used_source_label": SOURCE_LABELS.get(last_source) if last_source else None,
            "last_used_at": last_used.get("at"),
            "provider": SOURCE_ANU,
            "provider_label": "ANU Quantum Numbers",
            "key_masked": "••••••••" if key else None,
            "key_digest": self.key_identifier(key) if key else None,
            "generation": self.global_generation(conn),
            "sources": {
                SOURCE_ANU: anu_payload,
                SOURCE_LFDR: lfdr_payload,
                SOURCE_SYSTEM: {
                    "source": SOURCE_SYSTEM,
                    "label": SOURCE_LABELS[SOURCE_SYSTEM],
                    "configured": True,
                    "state": "available",
                    "availability": "available",
                },
            },
            "quota": quota,
            "last_used": last_used,
            "last_source": last_source,
            "retry": {
                "chain": [SOURCE_ANU, SOURCE_LFDR, SOURCE_SYSTEM],
                "labels": SOURCE_LABELS,
            },
        }
        return payload

    def reset_state(self) -> None:
        with self._lock:
            self._states.clear()
            self._validation_cache.clear()
            self._last_used = {"source": None, "at": None}
