"""Quantum / local random bytes for backend track shuffling.

The module owns two small, independent byte buffers (ANU and LfDR).  Bytes are
issued atomically and at most once; a source is pinned to one shuffle operation
and a failed operation restarts from the original list on the next source.  No
external I/O happens in a shuffle operation: a background refill worker fills
the buffers outside the queue lock and SQLite transactions.

Provider bytes are used directly by an unbiased Fisher-Yates implementation.
They are never used as a seed for a pseudo-random generator.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import random
import socket
import ssl
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlparse
from urllib.request import HTTPRedirectHandler, Request, build_opener


LOGGER = logging.getLogger("vdradio.randomness")

MAX_PROVIDER_BYTES = 1024
DEFAULT_TIMEOUT = 2.0
MAX_RESPONSE_BYTES = 65536

ANU_BLOCK_BYTES = 1024
LFDR_BLOCK_BYTES = 1024
ANU_TARGET_BYTES = 2048
LFDR_TARGET_BYTES = 4096
ANU_LOW_WATER = 512
LFDR_LOW_WATER = 512
MIN_BUFFER_BYTES = 32768
# Process memory safety bound only.  It is intentionally generous and is never
# used as a playlist-size limit; the operation target drives the real size.
MAX_BUFFER_BYTES = 8 * 1024 * 1024
# Hard safety bound for one refill; the practical limit is the target, the ANU
# quota and the refill time budget.
MAX_REFILL_BLOCKS = MAX_BUFFER_BYTES // min(ANU_BLOCK_BYTES, LFDR_BLOCK_BYTES)
ANU_WARMUP_MAX_BYTES = 4096
REFILL_TIME_BUDGET = 20.0

ANU_MONTHLY_QUOTA_DEFAULT = 100
QUOTA_FILE_NAME = "qrng-quota.json"
CHECK_TTL_SECONDS = 300.0

ANU_KEY_SETTING = "_qrng_anu_api_key"
ANU_KEY_UI_SETTING = "_qrng_anu_key_ui"
PENDING_CHECK_KEY = "_qrng_anu_pending_check"

SOURCE_ANU = "anu"
SOURCE_LFDR = "lfdr"
SOURCE_LOCAL = "local"
SOURCES = (SOURCE_ANU, SOURCE_LFDR)


class RandomSourceError(RuntimeError):
    """A random source could not provide valid bytes."""

    def __init__(self, message: str, category: str = "error") -> None:
        super().__init__(message)
        self.category = category


class _SourceExhausted(Exception):
    """The pinned source had no more buffered bytes for this operation."""


# ---------------------------------------------------------------------------
# Module state
# ---------------------------------------------------------------------------


@dataclass
class _SourceBuffer:
    name: str
    data: bytearray = field(default_factory=bytearray)
    key_digest: bytes = b""
    provider_url: str = ""
    generation: int = 0
    refill_active: bool = False
    refill_token: int = 0
    retry_at: float = 0.0
    consecutive_failures: int = 0
    last_success_at: str | None = None
    last_error: str | None = None
    last_error_at: str | None = None
    last_fallback: str | None = None
    last_fallback_at: str | None = None
    last_warmup: str | None = None
    last_warmup_at: str | None = None
    last_used_at: str | None = None


_LOCK = threading.RLock()
_QUOTA_IO_LOCK = threading.Lock()
_BUFFERS: dict[str, _SourceBuffer] = {
    SOURCE_ANU: _SourceBuffer(SOURCE_ANU),
    SOURCE_LFDR: _SourceBuffer(SOURCE_LFDR),
}
_LAST_USED: dict[str, str | None] = {"source": None, "at": None}
_LAST_ERROR: dict[str, str | None] = {
    "source": None,
    "category": None,
    "at": None,
}
_LAST_WARMUP: dict[str, str | None] = {
    "source": None,
    "category": None,
    "at": None,
}
_QUOTA_CACHE: dict[str, dict] = {}
_PENDING_CHECK: dict = {
    "digest": b"",
    "data": b"",
    "url": "",
    "at": 0.0,
    "at_iso": None,
}
_OPENER = None


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _digest(value: str) -> bytes:
    return hashlib.sha256(value.encode("utf-8")).digest()


def _anu_config(settings) -> tuple[str, str]:
    key = str(getattr(settings, "anu_api_key", "") or "")
    url = str(getattr(settings, "anu_api_url", "") or "")
    return (key, url) if key and url else ("", "")


def _lfdr_config(settings) -> str:
    return str(getattr(settings, "lfdr_api_url", "") or "")


def _anu_limit(settings=None) -> int:
    raw = getattr(settings, "anu_monthly_quota", None)
    if raw is not None:
        try:
            return max(1, int(raw))
        except (TypeError, ValueError):
            pass
    try:
        return max(1, int(os.environ.get("VD_ANU_MONTHLY_QUOTA", ANU_MONTHLY_QUOTA_DEFAULT)))
    except (TypeError, ValueError):
        return ANU_MONTHLY_QUOTA_DEFAULT


def _month_key() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m")


def _quota_path(settings) -> Path | None:
    db_path = getattr(settings, "db_path", None)
    if not db_path:
        return None
    try:
        path = Path(db_path)
    except TypeError:
        return None
    return path.parent / QUOTA_FILE_NAME


def _quota_limit(settings) -> int:
    return _anu_limit(settings)


def _read_quota(settings) -> dict:
    month = _month_key()
    path = _quota_path(settings)
    if path is None:
        return {"month": month, "used": 0}
    key = str(path)
    with _LOCK:
        cached = _QUOTA_CACHE.get(key)
        if cached is not None and cached.get("month") == month:
            return dict(cached)
    payload = {"month": month, "used": 0}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(raw, dict) and raw.get("month") == month:
            payload["used"] = max(0, int(raw.get("used") or 0))
    except (OSError, ValueError, TypeError):
        pass
    with _LOCK:
        _QUOTA_CACHE[key] = dict(payload)
    return payload


def _persist_quota(settings) -> None:
    path = _quota_path(settings)
    if path is None:
        return
    cache_key = str(path)
    # The snapshot and the write must be serialized with reservations: taking
    # the snapshot only under _LOCK and writing later could persist an older
    # used count after a newer reservation.  Lock order is always
    # _QUOTA_IO_LOCK -> _LOCK; reservations release _LOCK before persisting.
    with _QUOTA_IO_LOCK:
        with _LOCK:
            payload = _QUOTA_CACHE.get(cache_key)
            if payload is None:
                return
            snapshot = dict(payload)
            try:
                existing = json.loads(path.read_text(encoding="utf-8"))
                if (
                    isinstance(existing, dict)
                    and existing.get("month") == snapshot.get("month")
                ):
                    persisted_used = max(0, int(existing.get("used") or 0))
                    if persisted_used > int(snapshot.get("used") or 0):
                        snapshot["used"] = persisted_used
                        _QUOTA_CACHE[cache_key] = dict(snapshot)
            except (OSError, ValueError, TypeError):
                pass
            tmp = path.with_name(
                f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp"
            )
            try:
                path.parent.mkdir(parents=True, exist_ok=True)
                tmp.write_text(
                    json.dumps(snapshot, separators=(",", ":")), encoding="utf-8"
                )
                os.replace(tmp, path)
            except OSError:
                LOGGER.warning("could not persist QRNG quota counter")
                try:
                    tmp.unlink(missing_ok=True)
                except OSError:
                    pass


def _reserve_anu_request(settings) -> bool:
    """Consume one ANU request from the local monthly budget."""

    limit = _quota_limit(settings)
    month = _month_key()
    path = _quota_path(settings)
    cache_key = str(path) if path is not None else ""
    with _LOCK:
        if path is None:
            payload = _QUOTA_CACHE.get(cache_key)
            if payload is None or payload.get("month") != month:
                payload = {"month": month, "used": 0}
                _QUOTA_CACHE[cache_key] = payload
        else:
            payload = _QUOTA_CACHE.get(cache_key)
            if payload is None or payload.get("month") != month:
                payload = dict(_read_quota(settings))
                _QUOTA_CACHE[cache_key] = payload
        if int(payload.get("used") or 0) >= limit:
            return False
        payload["used"] = int(payload.get("used") or 0) + 1
        _QUOTA_CACHE[cache_key] = payload
    _persist_quota(settings)
    return True


def _quota_snapshot(settings) -> dict:
    limit = _quota_limit(settings)
    payload = _read_quota(settings)
    used = int(payload.get("used") or 0)
    return {
        "provider": SOURCE_ANU,
        "limit": limit,
        "used": used,
        "remaining": max(0, limit - used),
        "month": payload.get("month") or _month_key(),
        "persisted": _quota_path(settings) is not None,
    }


def _reset_buffer_locked(buf: _SourceBuffer, key_digest: bytes = b"", url: str = "") -> None:
    buf.data.clear()
    buf.key_digest = key_digest
    buf.provider_url = url
    buf.generation += 1
    buf.refill_active = False
    buf.refill_token += 1
    buf.retry_at = 0.0
    buf.consecutive_failures = 0
    buf.last_success_at = None
    buf.last_error = None
    buf.last_error_at = None
    buf.last_fallback = None
    buf.last_fallback_at = None
    buf.last_warmup = None
    buf.last_warmup_at = None
    buf.last_used_at = None


def _ensure_buffer(source: str, settings) -> _SourceBuffer:
    """Synchronise a buffer with its current configuration (no I/O)."""

    with _LOCK:
        buf = _BUFFERS[source]
        if source == SOURCE_ANU:
            key, url = _anu_config(settings)
            digest = _digest(key) if key else b""
            if buf.key_digest != digest or (url and buf.provider_url != url):
                _reset_buffer_locked(buf, digest, url)
        else:
            url = _lfdr_config(settings)
            if buf.provider_url != url:
                _reset_buffer_locked(buf, b"", url)
        return buf


# ---------------------------------------------------------------------------
# Provider HTTP clients
# ---------------------------------------------------------------------------


class _SameHostRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: ANN001
        if urlparse(req.full_url).netloc.lower() != urlparse(newurl).netloc.lower():
            raise RandomSourceError("random provider redirect blocked", "redirect")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _opener():
    global _OPENER
    if _OPENER is None:
        _OPENER = build_opener(_SameHostRedirect())
    return _OPENER


def _urlopen(request, timeout):
    """Indirection point used by contract tests to avoid real networking."""

    return _opener().open(request, timeout=timeout)


def _read_limited(response) -> bytes:
    body = response.read(MAX_RESPONSE_BYTES + 1)
    if len(body) > MAX_RESPONSE_BYTES:
        raise RandomSourceError("random provider response too large", "invalid_response")
    return body


def _status_code(response) -> int | None:
    try:
        return int(response.status)  # type: ignore[attr-defined]
    except (AttributeError, TypeError, ValueError):
        getcode = getattr(response, "getcode", None)
        if callable(getcode):
            try:
                return int(getcode())
            except (TypeError, ValueError):
                return None
    return None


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


def _classify_http_error(exc: HTTPError) -> RandomSourceError:
    code = int(getattr(exc, "code", 0) or 0)
    if code in (401, 403):
        return RandomSourceError("random provider rejected the key", "auth")
    if code == 429:
        error = RandomSourceError("random provider quota/rate limit", "rate_limited")
        error.retry_after = _retry_after_seconds(getattr(exc, "headers", None))
        return error
    if 500 <= code < 600:
        return RandomSourceError("random provider server error", "server")
    return RandomSourceError("random provider HTTP error", "http_error")


def _classify_exception(exc: BaseException) -> RandomSourceError:
    if isinstance(exc, RandomSourceError):
        return exc
    if isinstance(exc, HTTPError):
        return _classify_http_error(exc)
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


def _fetch_anu(key: str, url: str, length: int) -> bytes:
    if not (1 <= length <= MAX_PROVIDER_BYTES):
        raise RandomSourceError("invalid ANU request length", "invalid_request")
    query = urlencode({"length": length, "type": "uint8"})
    separator = "&" if "?" in url else "?"
    request = Request(
        f"{url}{separator}{query}",
        headers={"x-api-key": key, "Accept": "application/json"},
    )
    try:
        with _urlopen(request, DEFAULT_TIMEOUT) as response:
            status = _status_code(response)
            if status is not None and status != 200:
                raise RandomSourceError(
                    f"random provider HTTP {status}", "auth" if status in (401, 403) else "http_error"
                )
            body = _read_limited(response)
    except RandomSourceError:
        raise
    except BaseException as exc:  # noqa: BLE001 - external source must fail over
        raise _classify_exception(exc) from exc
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


def _fetch_lfdr(url: str, length: int) -> bytes:
    if not (1 <= length <= MAX_PROVIDER_BYTES):
        raise RandomSourceError("invalid LfDR request length", "invalid_request")
    query = urlencode({"length": length, "format": "HEX"})
    separator = "&" if "?" in url else "?"
    request = Request(f"{url}{separator}{query}", headers={"Accept": "application/json"})
    try:
        with _urlopen(request, DEFAULT_TIMEOUT) as response:
            status = _status_code(response)
            if status is not None and status != 200:
                raise RandomSourceError(f"random provider HTTP {status}", "http_error")
            body = _read_limited(response)
    except RandomSourceError:
        raise
    except BaseException as exc:  # noqa: BLE001 - external source must fail over
        raise _classify_exception(exc) from exc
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
    declared = payload.get("length")
    if declared is not None:
        if isinstance(declared, bool):
            raise RandomSourceError("invalid LfDR length field", "invalid_response")
        try:
            if int(declared) != length:
                raise RandomSourceError("invalid LfDR length field", "invalid_response")
        except (TypeError, ValueError) as exc:
            raise RandomSourceError("invalid LfDR length field", "invalid_response") from exc
    return result


# ---------------------------------------------------------------------------
# Byte buffers / refill
# ---------------------------------------------------------------------------


def _source_block_size(source: str) -> int:
    return ANU_BLOCK_BYTES if source == SOURCE_ANU else LFDR_BLOCK_BYTES


def _source_target(source: str) -> int:
    return ANU_TARGET_BYTES if source == SOURCE_ANU else LFDR_TARGET_BYTES


def _source_low_water(source: str) -> int:
    return ANU_LOW_WATER if source == SOURCE_ANU else LFDR_LOW_WATER


def _record_source_error(source: str, category: str, retry_after: float | None = None) -> None:
    at = _now_iso()
    with _LOCK:
        buf = _BUFFERS[source]
        buf.last_error = category
        buf.last_error_at = at
        buf.consecutive_failures += 1
        now = time.monotonic()
        if category == "auth":
            buf.retry_at = float("inf")
        elif category == "rate_limited":
            buf.retry_at = now + (retry_after if retry_after is not None else 3600.0)
        elif category == "quota":
            buf.retry_at = now + (retry_after if retry_after is not None else 3600.0)
        elif category == "invalid_response":
            buf.retry_at = now + 300.0
        else:
            backoff = min(600.0, 15.0 * (2 ** max(0, buf.consecutive_failures - 1)))
            buf.retry_at = now + backoff
        _LAST_ERROR.update({"source": source, "category": category, "at": at})


def _record_source_success(source: str) -> None:
    at = _now_iso()
    with _LOCK:
        buf = _BUFFERS[source]
        buf.last_success_at = at
        buf.consecutive_failures = 0
        buf.retry_at = 0.0


def _note_fallback(source: str, category: str) -> None:
    """Record why an operation moved on without scheduling a network retry."""

    at = _now_iso()
    with _LOCK:
        buf = _BUFFERS[source]
        buf.last_fallback = category
        buf.last_fallback_at = at
        _LAST_ERROR.update({"source": source, "category": category, "at": at})


def _record_warmup_result(source: str, result: dict, target: int) -> None:
    """Expose a bounded/partial startup prefetch as an explicit reason."""

    available = int(result.get("available") or 0)
    category = result.get("category")
    at = _now_iso()
    with _LOCK:
        buf = _BUFFERS[source]
        if available >= target:
            buf.last_warmup = None
            buf.last_warmup_at = None
            if buf.last_fallback in ("warmup_time_budget", "partial_warmup"):
                buf.last_fallback = None
                buf.last_fallback_at = None
            if _LAST_WARMUP.get("source") == source:
                _LAST_WARMUP.update({"source": None, "category": None, "at": None})
            if (
                _LAST_ERROR.get("source") == source
                and _LAST_ERROR.get("category")
                in ("warmup_time_budget", "partial_warmup")
            ):
                _LAST_ERROR.update({"source": None, "category": None, "at": None})
            return
        reason = (
            "warmup_time_budget"
            if category == "time_budget"
            else "partial_warmup"
        )
        buf.last_warmup = reason
        buf.last_warmup_at = at
        buf.last_fallback = reason
        buf.last_fallback_at = at
        _LAST_WARMUP.update({"source": source, "category": reason, "at": at})
        _LAST_ERROR.update({"source": source, "category": reason, "at": at})


def _record_used(source: str) -> None:
    at = _now_iso()
    with _LOCK:
        _LAST_USED.update({"source": source, "at": at})
        if source in _BUFFERS:
            _BUFFERS[source].last_used_at = at


def _buffer_limit(target: int) -> int:
    """Memory safety ceiling proportional to the operation target."""

    return min(
        MAX_BUFFER_BYTES,
        max(MIN_BUFFER_BYTES, int(target) * 2 + 1024),
    )


def _append_block_locked(
    buf: _SourceBuffer, data: bytes, limit: int | None = None
) -> bool:
    ceiling = MAX_BUFFER_BYTES if limit is None else max(0, int(limit))
    if len(buf.data) + len(data) > ceiling:
        data = data[: max(0, ceiling - len(buf.data))]
    if not data:
        return False
    buf.data.extend(data)
    return True


def _refill_source(
    settings,
    source: str,
    target: int | None = None,
    *,
    max_blocks: int | None = None,
    time_budget: float | None = None,
) -> dict:
    """Fetch provider blocks into the buffer.  Must run outside ``QUEUE_LOCK``."""

    if settings is None:
        return {"ok": False, "source": source, "category": "not_configured"}
    target = max(_source_target(source) if target is None else int(target), 0)
    limit = _buffer_limit(target)
    block = _source_block_size(source)

    if source == SOURCE_ANU:
        key, url = _anu_config(settings)
        if not key or not url:
            return {"ok": False, "source": source, "category": "not_configured"}
        digest = _digest(key)
    else:
        key, url = "", _lfdr_config(settings)
        if not url:
            return {"ok": False, "source": source, "category": "not_configured"}
        digest = b""

    buf = _ensure_buffer(source, settings)
    with _LOCK:
        if time.monotonic() < buf.retry_at:
            return {"ok": False, "source": source, "category": "cooldown"}
        buffered = len(buf.data)
        if buffered >= target:
            return {"ok": True, "source": source, "filled": 0, "available": buffered}
        generation = buf.generation
        if digest and buf.key_digest != digest:
            return {"ok": False, "source": source, "category": "stale"}
        if not digest and buf.provider_url != url:
            return {"ok": False, "source": source, "category": "stale"}
        remaining = max(0, target - buffered)
        needed_blocks = (remaining + block - 1) // block
        if max_blocks is None:
            # Small headroom in case a concurrent consumer drains bytes while
            # this refill is in flight; the target check still stops the loop.
            blocks_limit = min(needed_blocks + 2, MAX_REFILL_BLOCKS)
        else:
            blocks_limit = min(max(0, int(max_blocks)), MAX_REFILL_BLOCKS)

    deadline = (
        None
        if time_budget is None
        else time.monotonic() + max(0.0, float(time_budget))
    )
    filled = 0
    category = None
    for _ in range(blocks_limit):
        if deadline is not None and time.monotonic() >= deadline:
            category = "time_budget"
            break
        if source == SOURCE_ANU and not _reserve_anu_request(settings):
            category = "quota"
            _record_source_error(source, category)
            break
        try:
            if source == SOURCE_ANU:
                data = _fetch_anu(key, url, block)
            else:
                data = _fetch_lfdr(url, block)
        except RandomSourceError as exc:
            category = exc.category
            _record_source_error(source, category, getattr(exc, "retry_after", None))
            break
        except BaseException as exc:  # noqa: BLE001 - external source must fail over
            mapped = _classify_exception(exc)
            category = mapped.category
            _record_source_error(source, category, getattr(mapped, "retry_after", None))
            break
        with _LOCK:
            if buf.generation != generation:
                category = "stale"
                break
            if source == SOURCE_ANU and buf.key_digest != digest:
                category = "stale"
                break
            if source == SOURCE_LFDR and buf.provider_url != url:
                category = "stale"
                break
            if not _append_block_locked(buf, data, limit):
                category = "buffer_full"
                break
            available = len(buf.data)
        filled += len(data)
        _record_source_success(source)
        if available >= target:
            break

    with _LOCK:
        available = len(buf.data)
    return {
        "ok": filled > 0,
        "source": source,
        "filled": filled,
        "available": available,
        "category": category,
    }


def refill_now(
    settings,
    source: str,
    target: int | None = None,
    *,
    max_blocks: int | None = None,
    time_budget: float | None = None,
) -> dict:
    """Synchronous refill used by startup warmup, checks and tests."""

    return _refill_source(
        settings,
        source,
        target,
        max_blocks=max_blocks,
        time_budget=time_budget,
    )


def _refill_worker(settings, source: str, target: int, token: int) -> None:
    try:
        _refill_source(
            settings,
            source,
            target,
            time_budget=REFILL_TIME_BUDGET,
        )
    except BaseException:  # noqa: BLE001 - background work must never crash the app
        LOGGER.warning("QRNG refill worker failed", extra={"source": source})
    finally:
        with _LOCK:
            buf = _BUFFERS[source]
            if buf.refill_token == token:
                buf.refill_active = False


def _group_bytes(count: int) -> int:
    total = 0
    for index in range(1, count):
        upper = index + 1
        total += ((upper - 1).bit_length() + 7) // 8
    return total


def _needed_bytes(groups) -> int:
    total = sum(_group_bytes(len(group)) for group in groups)
    return int(total * 1.25) + 32


def needed_bytes_for_tracks(count: int) -> int:
    """Conservative byte budget for one Fisher-Yates pass over ``count`` ids."""

    return int(_group_bytes(max(0, int(count))) * 1.25) + 32


def _schedule_refill(settings, source: str, need: int = 0) -> None:
    """Demand-driven, non-blocking refill admission (no I/O in the caller)."""

    if settings is None:
        return
    with _LOCK:
        buf = _BUFFERS[source]
        if buf.refill_active:
            return
        now = time.monotonic()
        if now < buf.retry_at:
            return
        if source == SOURCE_ANU:
            key, url = _anu_config(settings)
            if not key or not url:
                return
            digest = _digest(key)
            if buf.key_digest != digest or buf.provider_url != url:
                # A newer key/URL owns the buffer; never revert it from a
                # stale settings snapshot.
                return
        else:
            url = _lfdr_config(settings)
            if not url:
                return
            if buf.provider_url != url:
                return
        target = max(_source_target(source), int(need))
        required = min(target, max(_source_low_water(source), int(need)))
        if len(buf.data) >= required:
            return
        token = buf.refill_token + 1
        buf.refill_token = token
        buf.refill_active = True
    thread = threading.Thread(
        target=_refill_worker,
        args=(settings, source, target, token),
        name=f"vdradio-{source}-refill",
        daemon=True,
    )
    try:
        thread.start()
    except BaseException:  # noqa: BLE001 - admission must never affect playback
        with _LOCK:
            if buf.refill_token == token:
                buf.refill_active = False


def prefetch(settings, target: int = 0) -> None:
    """Non-blocking demand prefetch for an upcoming shuffle target."""

    if settings is None:
        return
    need = max(0, int(target))
    if need <= 0:
        return
    if not (
        getattr(settings, "anu_api_key", "")
        or getattr(settings, "lfdr_api_url", "")
    ):
        return
    _schedule_refill(settings, SOURCE_ANU, need)
    _schedule_refill(settings, SOURCE_LFDR, need)


# ---------------------------------------------------------------------------
# Unbiased Fisher-Yates
# ---------------------------------------------------------------------------


def _randbelow(m: int, read_exact) -> int:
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
            raise _SourceExhausted()
        value = int.from_bytes(raw, "big")
        if value < limit:
            return value % m
        # Rejected bytes are consumed and never returned to the buffer.


def _fisher_yates(values: list[object], read_exact) -> None:
    for index in range(len(values) - 1, 0, -1):
        chosen = _randbelow(index + 1, read_exact)
        values[index], values[chosen] = values[chosen], values[index]


def _make_buffer_take(buf: _SourceBuffer, generation: int):
    def take(length: int) -> bytes:
        with _LOCK:
            if buf.generation != generation:
                raise _SourceExhausted()
            if len(buf.data) < length:
                raise _SourceExhausted()
            chunk = bytes(buf.data[:length])
            del buf.data[:length]
            return chunk

    return take


def _local_take(factory):
    generator = factory()
    randbytes = getattr(generator, "randbytes", None)
    if callable(randbytes):
        def take(length: int) -> bytes:
            data = randbytes(length)
            if not isinstance(data, (bytes, bytearray)) or len(data) != length:
                raise RandomSourceError("local random source returned invalid data", "local_error")
            return bytes(data)
    else:
        getrandbits = getattr(generator, "getrandbits", None)
        if not callable(getrandbits):
            raise RandomSourceError("local random source has no byte interface", "local_error")

        def take(length: int) -> bytes:
            return bytes(int(getrandbits(8)) & 0xFF for _ in range(length))

    return take


def _shuffle_with_buffer(source: str, original, settings) -> list[list]:
    buf = _ensure_buffer(source, settings)
    with _LOCK:
        if source == SOURCE_ANU:
            key, url = _anu_config(settings)
            if not key or not url or buf.key_digest != _digest(key) or buf.provider_url != url:
                raise RandomSourceError("ANU is not configured", "not_configured")
        else:
            url = _lfdr_config(settings)
            if not url or buf.provider_url != url:
                raise RandomSourceError("LfDR is not configured", "not_configured")
        generation = buf.generation
        if not buf.data:
            raise _SourceExhausted()
    take = _make_buffer_take(buf, generation)
    candidates = [list(group) for group in original]
    for candidate in candidates:
        if len(candidate) > 1:
            _fisher_yates(candidate, take)
    return candidates


def _shuffle_with_local(original, local_factory) -> list[list]:
    take = _local_take(local_factory)
    candidates = [list(group) for group in original]
    for candidate in candidates:
        if len(candidate) > 1:
            _fisher_yates(candidate, take)
    return candidates


# ---------------------------------------------------------------------------
# Public shuffle entry points
# ---------------------------------------------------------------------------


def shuffle_many(
    groups: list[list[object]],
    settings=None,
    *,
    local_factory=random.SystemRandom,
) -> str:
    """Shuffle related lists with one pinned source and whole-operation failover.

    ANU buffer -> LfDR buffer -> local PRNG.  ``groups`` are only modified after
    a complete operation succeeds, so a partial result is never applied.
    """

    if not any(len(group) > 1 for group in groups):
        return "none"

    original = [list(group) for group in groups]
    attempts: list[tuple[str, str, str]] = []
    if settings is not None:
        anu_key, anu_url = _anu_config(settings)
        if anu_key and anu_url:
            attempts.append((SOURCE_ANU, anu_key, anu_url))
        lfdr_url = _lfdr_config(settings)
        if lfdr_url:
            attempts.append((SOURCE_LFDR, "", lfdr_url))

    for source, _key, _url in attempts:
        try:
            candidates = _shuffle_with_buffer(source, original, settings)
        except _SourceExhausted:
            _note_fallback(source, "buffer_empty")
            continue
        except RandomSourceError as exc:
            _note_fallback(source, exc.category)
            continue
        for group, candidate in zip(groups, candidates):
            group[:] = candidate
        _record_used(source)
        _schedule_refill(settings, SOURCE_ANU, _needed_bytes(original))
        _schedule_refill(settings, SOURCE_LFDR, _needed_bytes(original))
        return source

    try:
        candidates = _shuffle_with_local(original, local_factory)
    except RandomSourceError as exc:
        raise RandomSourceError("all random sources unavailable", exc.category) from exc
    for group, candidate in zip(groups, candidates):
        group[:] = candidate
    _record_used(SOURCE_LOCAL)
    _schedule_refill(settings, SOURCE_ANU, _needed_bytes(original))
    _schedule_refill(settings, SOURCE_LFDR, _needed_bytes(original))
    return SOURCE_LOCAL


def shuffle_many_nonblocking(
    groups: list[list[object]],
    settings=None,
    *,
    local_factory=random.SystemRandom,
) -> str:
    """Backwards-compatible alias for :func:`shuffle_many`."""

    return shuffle_many(groups, settings, local_factory=local_factory)


def shuffle(
    values: list[object],
    settings=None,
    *,
    local_factory=random.SystemRandom,
) -> str:
    return shuffle_many([values], settings, local_factory=local_factory)


# ---------------------------------------------------------------------------
# Status and ANU key control
# ---------------------------------------------------------------------------


def _configured(settings, source: str) -> bool:
    if source == SOURCE_ANU:
        key, url = _anu_config(settings)
        return bool(key and url)
    return bool(_lfdr_config(settings))


def _source_state(buf: _SourceBuffer, configured: bool, quota: dict | None) -> str:
    if not configured:
        return "not_configured"
    if quota is not None and quota.get("remaining", 1) <= 0:
        return "quota_exhausted"
    if buf.last_error and (
        not buf.last_success_at or (buf.last_error_at or "") >= buf.last_success_at
    ):
        if buf.last_error == "auth":
            return "auth_error"
        if buf.last_error in ("rate_limited", "quota"):
            return "rate_limited"
        return "error"
    if buf.last_success_at:
        return "connected"
    return "unknown"


def status(settings=None) -> dict:
    """Safe status payload for the ANU settings card; never returns the key."""

    quota = _quota_snapshot(settings) if settings is not None else None
    with _LOCK:
        anu = _BUFFERS[SOURCE_ANU]
        lfdr = _BUFFERS[SOURCE_LFDR]
        anu_configured = _configured(settings, SOURCE_ANU) if settings is not None else bool(anu.key_digest)
        lfdr_configured = _configured(settings, SOURCE_LFDR) if settings is not None else bool(lfdr.provider_url)
        anu_payload = {
            "configured": anu_configured,
            "state": _source_state(anu, anu_configured, quota),
            "buffered_bytes": len(anu.data),
            "last_error": anu.last_error,
            "last_error_at": anu.last_error_at,
            "last_fallback": anu.last_fallback,
            "last_fallback_at": anu.last_fallback_at,
            "last_warmup": anu.last_warmup,
            "last_warmup_at": anu.last_warmup_at,
            "last_success_at": anu.last_success_at,
            "last_used_at": anu.last_used_at,
        }
        lfdr_payload = {
            "configured": lfdr_configured,
            "state": _source_state(lfdr, lfdr_configured, None),
            "buffered_bytes": len(lfdr.data),
            "last_error": lfdr.last_error,
            "last_error_at": lfdr.last_error_at,
            "last_fallback": lfdr.last_fallback,
            "last_fallback_at": lfdr.last_fallback_at,
            "last_warmup": lfdr.last_warmup,
            "last_warmup_at": lfdr.last_warmup_at,
            "last_success_at": lfdr.last_success_at,
            "last_used_at": lfdr.last_used_at,
        }
        last_used = dict(_LAST_USED)
        last_error = dict(_LAST_ERROR)
        last_warmup = dict(_LAST_WARMUP)
        if anu.data:
            active = SOURCE_ANU
        elif lfdr.data:
            active = SOURCE_LFDR
        else:
            active = None
    return {
        "sources": {SOURCE_ANU: anu_payload, SOURCE_LFDR: lfdr_payload},
        "last_used": last_used,
        "last_error": last_error,
        "last_warmup": last_warmup,
        "active_source": active,
        "quota": quota,
    }


def _pending_valid(digest: bytes) -> bool:
    with _LOCK:
        if not digest or _PENDING_CHECK.get("digest") != digest:
            return False
        return (time.monotonic() - float(_PENDING_CHECK.get("at") or 0.0)) <= CHECK_TTL_SECONDS


def pending_check_matches(key: str) -> bool:
    return _pending_valid(_digest(key) if key else b"")


def _store_pending_check(digest: bytes, data: bytes, url: str) -> None:
    with _LOCK:
        _PENDING_CHECK.update(
            {
                "digest": digest,
                "data": bytes(data),
                "url": url,
                "at": time.monotonic(),
                "at_iso": _now_iso(),
            }
        )


def clear_pending_check() -> None:
    with _LOCK:
        _PENDING_CHECK.update(
            {"digest": b"", "data": b"", "url": "", "at": 0.0, "at_iso": None}
        )


def validate_anu_key(settings, candidate: str, *, use_pending: bool = True) -> dict:
    """Validate an ANU key without changing the saved key or musical state."""

    candidate = str(candidate or "").strip()
    if not candidate:
        return {"ok": False, "category": "not_configured"}
    url = str(getattr(settings, "anu_api_url", "") or "")
    if not url:
        return {"ok": False, "category": "not_configured"}
    digest = _digest(candidate)
    if (
        use_pending
        and _pending_valid(digest)
        and _PENDING_CHECK.get("url") == url
    ):
        return {"ok": True, "category": None, "cached": True}
    if not _reserve_anu_request(settings):
        # A candidate verification must never poison the saved source's
        # status/retry/refill state with a candidate-only failure.
        return {"ok": False, "category": "quota"}
    try:
        data = _fetch_anu(candidate, url, ANU_BLOCK_BYTES)
    except RandomSourceError as exc:
        return {"ok": False, "category": exc.category}
    except BaseException as exc:  # noqa: BLE001 - a check must not crash the API
        mapped = _classify_exception(exc)
        return {"ok": False, "category": mapped.category}
    _store_pending_check(digest, data, url)
    current_key, current_url = _anu_config(settings)
    matches_current = bool(
        current_key
        and _digest(current_key) == digest
        and current_url == url
    )
    if matches_current:
        # Checking the already saved key is a successful observation of that
        # same source and may refresh its buffer/status.
        _record_source_success(SOURCE_ANU)
        with _LOCK:
            buf = _BUFFERS[SOURCE_ANU]
            if buf.key_digest == digest and buf.provider_url == url:
                _append_block_locked(buf, data)
                buf.retry_at = 0.0
    return {"ok": True, "category": None, "cached": False}


def activate_anu_key(settings, key: str) -> None:
    """Install the configured ANU key, clearing any previous bytes/status."""

    key = str(key or "")
    url = str(getattr(settings, "anu_api_url", "") or "")
    digest = _digest(key) if key else b""
    with _LOCK:
        buf = _BUFFERS[SOURCE_ANU]
        _reset_buffer_locked(buf, digest, url if key else "")
        if key and _PENDING_CHECK.get("digest") == digest:
            data = bytes(_PENDING_CHECK.get("data") or b"")
            if data:
                _append_block_locked(buf, data)
                buf.last_success_at = _PENDING_CHECK.get("at_iso")
            clear_pending_check()
        elif not key:
            clear_pending_check()


def deactivate_anu_key() -> None:
    with _LOCK:
        _reset_buffer_locked(_BUFFERS[SOURCE_ANU], b"", "")
        clear_pending_check()


def read_saved_key(conn) -> str:
    row = conn.execute(
        "SELECT value FROM settings WHERE key = ?", (ANU_KEY_SETTING,)
    ).fetchone()
    if row is None or not row["value"]:
        return ""
    return str(row["value"])


def saved_key_ui_owned(conn) -> bool:
    row = conn.execute(
        "SELECT value FROM settings WHERE key = ?", (ANU_KEY_UI_SETTING,)
    ).fetchone()
    return bool(row is not None and str(row["value"]) == "1")


def warmup(settings, need: int = 0, *, include_anu: bool = True) -> dict:
    """Bounded synchronous prefetch for process startup (outside queue locks)."""

    results: dict[str, dict] = {}
    if settings is None:
        return results
    for source in SOURCES:
        if source == SOURCE_ANU and not include_anu:
            continue
        if not _configured(settings, source):
            continue
        target = max(_source_target(source), int(need))
        if source == SOURCE_ANU:
            # Keep startup quota-friendly; LfDR can carry a large first pass.
            target = min(target, ANU_WARMUP_MAX_BYTES)
            budget = 1.5
        else:
            budget = 5.0
        try:
            result = refill_now(settings, source, target, time_budget=budget)
        except BaseException:  # noqa: BLE001 - QRNG availability must not block start
            LOGGER.warning("QRNG warmup failed", extra={"source": source})
            result = {"ok": False, "source": source, "available": 0, "category": "error"}
        results[source] = result
        _record_warmup_result(source, result, target)
    return results


def reset_state() -> None:
    """Reset all in-process buffers/status.  Used by tests and restart paths."""

    with _LOCK:
        for buf in _BUFFERS.values():
            _reset_buffer_locked(buf)
        _LAST_USED.update({"source": None, "at": None})
        _LAST_ERROR.update({"source": None, "category": None, "at": None})
        _LAST_WARMUP.update({"source": None, "category": None, "at": None})
        clear_pending_check()
        _QUOTA_CACHE.clear()
