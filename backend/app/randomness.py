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

import base64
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
# ANU counts quota per API key/subscription, so the persisted counter is kept
# per connection.  Buckets are identified by a SHA-256 digest of the key; the
# plaintext key is never written to disk.  The legacy bucket holds usage that
# was accumulated by the old single-counter format while no key was configured
# and must never block a different connection.
LEGACY_QUOTA_BUCKET = "legacy"
QUOTA_VERSION = 2
CHECK_TTL_SECONDS = 300.0

ANU_KEY_SETTING = "_qrng_anu_api_key"
ANU_KEY_UI_SETTING = "_qrng_anu_key_ui"
PENDING_CHECK_KEY = "_qrng_anu_pending_check"

SOURCE_ANU = "anu"
SOURCE_LFDR = "lfdr"
SOURCE_LOCAL = "local"
SOURCES = (SOURCE_ANU, SOURCE_LFDR)
SOURCE_LABELS = {
    SOURCE_ANU: "ANU Quantum Numbers",
    SOURCE_LFDR: "LfDR",
    SOURCE_LOCAL: "SystemRandom",
}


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
    # False only before an authorised configuration path (activate/deactivate)
    # or an explicit buffer reset has claimed the buffer.  A pristine buffer may
    # adopt the current settings snapshot once; a claimed buffer is never
    # rewritten from a settings snapshot.
    configured: bool = False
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
    error_month: str = ""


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
_PLATFORM_STATUS: dict[str, dict] = {}
_OPENER = None


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _digest(value: str) -> bytes:
    return hashlib.sha256(value.encode("utf-8")).digest()


def _platform_mode(settings) -> bool:
    return bool(getattr(settings, "platform_mode", False))


def _platform_qrng_config(settings) -> tuple[str, str]:
    """Return ``(endpoint, service_token)`` for the shared platform QRNG."""

    if settings is None or not _platform_mode(settings):
        return "", ""
    url = str(getattr(settings, "platform_qrng_url", "") or "").strip()
    if not url:
        base = str(getattr(settings, "platform_base_url", "") or "").strip().rstrip("/")
        if base:
            url = f"{base}/api/internal/platform/qrng"
    token = str(getattr(settings, "platform_internal_token", "") or "")
    if not url or not token:
        return "", ""
    return url, token


# ---------------------------------------------------------------------------
# Authoritative gateway diagnostics in platform mode
# ---------------------------------------------------------------------------


def _platform_status_key(settings) -> str:
    if settings is None:
        return ""
    url, _token = _platform_qrng_config(settings)
    station_id = str(getattr(settings, "station_id", "") or "")
    db_path = str(getattr(settings, "db_path", "") or "")
    return f"{station_id}|{url}|{db_path}"


def _optional_text(value: object, limit: int = 200) -> str | None:
    if not isinstance(value, str):
        return None
    text = " ".join(value.split())
    if not text:
        return None
    return text[:limit]


def _optional_int(value: object) -> int | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _optional_float(value: object) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number != number or number in (float("inf"), float("-inf")):
        return None
    return number


def _valid_platform_source(value: object) -> str | None:
    return value if value in (SOURCE_ANU, SOURCE_LFDR, SOURCE_LOCAL) else None


def _normalize_platform_quota(raw: object) -> dict | None:
    if not isinstance(raw, dict):
        return None
    quota: dict = {}
    for field in (
        "provider",
        "scope",
        "scope_mode",
        "month",
        "period",
        "period_timezone",
        "period_start",
        "reset_at",
    ):
        if field in raw:
            text = _optional_text(raw.get(field))
            if text is not None:
                quota[field] = text
    for field in ("limit", "used", "remaining", "fill_percent"):
        if field in raw:
            number = _optional_int(raw.get(field))
            if number is not None:
                quota[field] = max(0, number) if field != "used" else number
    if "fill_ratio" in raw:
        ratio = _optional_float(raw.get("fill_ratio"))
        if ratio is not None:
            quota["fill_ratio"] = min(max(ratio, 0.0), 1.0)
    for field in ("persisted", "authoritative", "per_station", "shared"):
        if field in raw and isinstance(raw.get(field), bool):
            quota[field] = raw[field]
    limit = quota.get("limit")
    used = quota.get("used")
    if limit is not None and used is not None:
        if "remaining" not in quota:
            quota["remaining"] = max(0, limit - used)
        if limit > 0:
            ratio = min(max(used / limit, 0.0), 1.0)
            quota.setdefault("fill_ratio", round(ratio, 4))
            quota.setdefault("fill_percent", int(round(ratio * 100)))
    if "fill_percent" not in quota and "fill_ratio" in quota:
        quota["fill_percent"] = int(round(quota["fill_ratio"] * 100))
    if "fill_ratio" not in quota and "fill_percent" in quota:
        quota["fill_ratio"] = round(
            min(max(quota["fill_percent"] / 100.0, 0.0), 1.0), 4
        )
    return quota or None


def _state_from_availability(availability: str | None) -> str | None:
    return {
        "active_connected": "connected",
        "quota_exhausted": "quota_exhausted",
        "rate_limited": "rate_limited",
        "key_rejected": "auth_error",
        "temporarily_unavailable": "temporarily_unavailable",
        "not_configured": "not_configured",
        "unknown": "unknown",
        "available": "available",
    }.get(availability or "")


def _normalize_platform_source(name: str, raw: object) -> dict | None:
    if not isinstance(raw, dict):
        return None
    item: dict = {
        "source": name,
        "label": SOURCE_LABELS.get(name, name),
    }
    source = _valid_platform_source(raw.get("source"))
    if source is not None:
        item["source"] = source
    if "label" in raw:
        label = _optional_text(raw.get("label"), 80)
        if label:
            item["label"] = label
    if "configured" in raw:
        item["configured"] = bool(raw.get("configured"))
    if "buffered_bytes" in raw:
        buffered = _optional_int(raw.get("buffered_bytes"))
        if buffered is not None:
            item["buffered_bytes"] = max(0, buffered)
    for field in (
        "state",
        "availability",
        "key_status",
        "last_error",
        "last_error_at",
        "last_success_at",
        "last_used_at",
        "last_fallback",
        "last_fallback_at",
        "last_warmup",
        "last_warmup_at",
    ):
        if field in raw:
            item[field] = _optional_text(raw.get(field))
    if "state" not in item and item.get("availability"):
        state = _state_from_availability(item["availability"])
        if state is not None:
            item["state"] = state
    return item


def _normalize_platform_diagnostics(payload: object, *, source: str | None = None) -> dict:
    if not isinstance(payload, dict):
        return {}
    out: dict = {}
    raw_source = _valid_platform_source(payload.get("source")) or _valid_platform_source(source)
    last_used_obj = payload.get("last_used") if isinstance(payload.get("last_used"), dict) else None
    has_last_used_source = (
        "last_used_source" in payload
        or "last_source" in payload
        or "last_used" in payload
    )
    last_used_source = (
        _valid_platform_source(payload.get("last_used_source"))
        or _valid_platform_source(payload.get("last_source"))
        or (
            _valid_platform_source(last_used_obj.get("source"))
            if last_used_obj is not None
            else None
        )
    )
    if last_used_source is None and raw_source is not None and source is not None:
        # A QRNG bytes response's "source" is the source of this operation.
        last_used_source = raw_source
    if raw_source is not None:
        out["source"] = raw_source
    if has_last_used_source or last_used_source is not None:
        out["last_used_source"] = last_used_source
        if last_used_source is not None:
            label = _optional_text(payload.get("last_used_source_label"), 80)
            out["last_used_source_label"] = label or SOURCE_LABELS.get(last_used_source)
        else:
            out["last_used_source_label"] = None
    if "last_used_at" in payload:
        out["last_used_at"] = _optional_text(payload.get("last_used_at"))
    if last_used_obj is not None:
        out["last_used"] = {
            "source": _valid_platform_source(last_used_obj.get("source")),
            "at": _optional_text(last_used_obj.get("at")),
        }
    elif last_used_source is not None:
        out["last_used"] = {
            "source": last_used_source,
            "at": _optional_text(payload.get("last_used_at")),
        }
    for field in (
        "availability",
        "source_availability",
        "key_status",
        "state",
        "last_error",
        "last_error_at",
        "last_check_at",
    ):
        if field in payload:
            out[field] = _optional_text(payload.get(field))
    for field in ("configured", "has_key"):
        if field in payload and isinstance(payload.get(field), bool):
            out[field] = payload[field]
    if "availability" not in out and "source_availability" in out:
        out["availability"] = out["source_availability"]
    if "source_availability" not in out and "availability" in out:
        out["source_availability"] = out["availability"]
    if "availability" not in out:
        configured = out.get("configured")
        if configured is False:
            out["availability"] = "not_configured"
        elif raw_source == SOURCE_ANU:
            out["availability"] = "active_connected"
        elif raw_source in (SOURCE_LFDR, SOURCE_LOCAL):
            out["availability"] = "temporarily_unavailable"
    if out.get("availability") and "state" not in out:
        state = _state_from_availability(out["availability"])
        if state is not None:
            out["state"] = state
    if "key_status" not in out:
        if out.get("configured") is False:
            out["key_status"] = "not_configured"
        elif out.get("state") == "auth_error":
            out["key_status"] = "key_rejected"
    quota_source = payload.get("quota")
    if isinstance(quota_source, dict):
        quota = _normalize_platform_quota(quota_source)
        if quota is not None:
            out["quota"] = quota
    elif any(
        field in payload
        for field in (
            "limit",
            "used",
            "remaining",
            "fill_ratio",
            "fill_percent",
            "reset_at",
            "scope",
        )
    ):
        flat = {
            field: payload.get(field)
            for field in (
                "provider",
                "scope",
                "scope_mode",
                "per_station",
                "shared",
                "limit",
                "used",
                "remaining",
                "fill_ratio",
                "fill_percent",
                "month",
                "persisted",
                "authoritative",
                "period",
                "period_timezone",
                "period_start",
                "reset_at",
            )
            if field in payload
        }
        quota = _normalize_platform_quota(flat)
        if quota is not None:
            out["quota"] = quota
    sources_payload = payload.get("sources")
    if isinstance(sources_payload, dict):
        normalized_sources: dict = {}
        for name in (SOURCE_ANU, SOURCE_LFDR, SOURCE_LOCAL):
            item = _normalize_platform_source(name, sources_payload.get(name))
            if item is not None:
                normalized_sources[name] = item
        if normalized_sources:
            out["sources"] = normalized_sources
    return out


def _merge_platform_diagnostics(existing: object, incoming: dict) -> dict:
    merged = dict(existing) if isinstance(existing, dict) else {}
    for key, value in incoming.items():
        if key == "sources" and isinstance(value, dict):
            current = dict(merged.get("sources") or {})
            for name, item in value.items():
                if not isinstance(item, dict):
                    continue
                base = dict(current.get(name) or {})
                base.update(item)
                current[name] = base
            merged["sources"] = current
        elif key in ("quota", "last_used") and isinstance(value, dict):
            merged[key] = dict(value)
        else:
            merged[key] = value
    return merged


def remember_platform_status(settings, payload: object, *, source: str | None = None) -> None:
    """Store the gateway's authoritative ANU diagnostics for platform mode.

    Only whitelisted, safe fields are kept; raw provider keys and tokens are
    never accepted or persisted. The station runtime uses this snapshot for
    ``status()``/``/api/admin/settings/qrng`` so fallback sources and quota are
    reported exactly as the gateway saw them.
    """

    if settings is None or not _platform_mode(settings):
        return
    incoming = _normalize_platform_diagnostics(payload, source=source)
    if not incoming:
        return
    key = _platform_status_key(settings)
    if not key:
        return
    with _LOCK:
        _PLATFORM_STATUS[key] = _merge_platform_diagnostics(
            _PLATFORM_STATUS.get(key), incoming
        )


def _platform_snapshot(settings) -> dict | None:
    if settings is None or not _platform_mode(settings):
        return None
    key = _platform_status_key(settings)
    if not key:
        return None
    with _LOCK:
        snapshot = _PLATFORM_STATUS.get(key)
        return dict(snapshot) if isinstance(snapshot, dict) else None


def _record_platform_transport_error(settings, category: str) -> None:
    if settings is None or not _platform_mode(settings):
        return
    availability = {
        "quota": "quota_exhausted",
        "quota_exhausted": "quota_exhausted",
        "rate_limited": "rate_limited",
        "auth": "key_rejected",
    }.get(category, "temporarily_unavailable")
    payload: dict = {
        "availability": availability,
        "source_availability": availability,
        "state": {
            "quota_exhausted": "quota_exhausted",
            "rate_limited": "rate_limited",
            "key_rejected": "auth_error",
        }.get(availability, "temporarily_unavailable"),
        "last_error": category,
        "last_error_at": _now_iso(),
    }
    if category == "auth":
        payload["key_status"] = "key_rejected"
    remember_platform_status(settings, payload)


def _anu_provider_url(settings, key: str = "") -> str:
    if not key:
        return ""
    if _platform_mode(settings):
        url, _token = _platform_qrng_config(settings)
        return url
    return str(getattr(settings, "anu_api_url", "") or "")


def _anu_config(settings) -> tuple[str, str]:
    key = str(getattr(settings, "anu_api_key", "") or "")
    url = _anu_provider_url(settings, key)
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


def _now_utc() -> datetime:
    return datetime.now(timezone.utc)


def _month_key() -> str:
    return _now_utc().strftime("%Y-%m")


def _quota_period(now: datetime | None = None) -> dict:
    """ANU free-plan quota period: calendar month in UTC.

    ANU documents 100 requests per calendar month per API key; the next reset
    is the first day of the following month at 00:00 UTC.
    """

    current = now or _now_utc()
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    else:
        current = current.astimezone(timezone.utc)
    month = current.strftime("%Y-%m")
    if current.month == 12:
        next_year, next_month = current.year + 1, 1
    else:
        next_year, next_month = current.year, current.month + 1
    period_start = datetime(current.year, current.month, 1, tzinfo=timezone.utc)
    reset_at = datetime(next_year, next_month, 1, tzinfo=timezone.utc)
    return {
        "month": month,
        "period": "monthly",
        "period_timezone": "UTC",
        "period_start": period_start.isoformat(timespec="seconds"),
        "reset_at": reset_at.isoformat(timespec="seconds"),
    }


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


def _quota_bucket(key: str) -> str:
    """Stable, non-reversible identifier for a connection's quota scope."""

    if not key:
        return LEGACY_QUOTA_BUCKET
    return _digest(key).hex()


def _current_quota_bucket(settings) -> str:
    if settings is None:
        return LEGACY_QUOTA_BUCKET
    key, _url = _anu_config(settings)
    return _quota_bucket(key)


def _empty_quota(month: str) -> dict:
    return {"version": QUOTA_VERSION, "month": month, "buckets": {}}


def _copy_quota(payload: dict) -> dict:
    buckets = {}
    for bucket, used in (payload.get("buckets") or {}).items():
        if isinstance(bucket, str) and bucket:
            buckets[bucket] = _coerce_used(used)
    return {
        "version": QUOTA_VERSION,
        "month": str(payload.get("month") or ""),
        "buckets": buckets,
    }


def _coerce_used(value) -> int:
    if isinstance(value, bool):
        return 0
    try:
        return max(0, int(value or 0))
    except (TypeError, ValueError):
        return 0


def _write_quota_payload(path: Path, payload: dict) -> None:
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp.write_text(json.dumps(payload, separators=(",", ":")), encoding="utf-8")
        os.replace(tmp, path)
    except OSError:
        LOGGER.warning("could not persist QRNG quota counter")
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass


def _load_quota_payload(settings, path: Path, month: str) -> dict:
    """Read the counter file, migrating the old single-counter format once.

    The old ``{"month", "used"}`` payload cannot be attributed to a connection
    by itself.  On the first read its usage is assigned to the currently
    configured key (the connection that produced it in practice) and rewritten
    in the per-connection format.  With no configured key the usage goes to a
    legacy bucket that never applies to a different connection.
    """

    payload = _empty_quota(month)
    migrated = False
    with _QUOTA_IO_LOCK:
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError):
            raw = None
        if isinstance(raw, dict) and raw.get("month") == month:
            raw_buckets = raw.get("buckets")
            if isinstance(raw_buckets, dict):
                for bucket, used in raw_buckets.items():
                    if isinstance(bucket, str) and bucket:
                        payload["buckets"][bucket] = _coerce_used(used)
            elif "used" in raw:
                used = _coerce_used(raw.get("used"))
                if used:
                    payload["buckets"][_current_quota_bucket(settings)] = used
                migrated = True
        elif isinstance(raw, dict) and ("used" in raw or "buckets" in raw):
            # A previous month's counter is spent: provider quotas reset
            # monthly.  Normalise the file so the old value is never
            # re-attributed to a future connection.
            migrated = True
        if migrated:
            _write_quota_payload(path, payload)
    return payload


def _read_quota(settings) -> dict:
    month = _month_key()
    path = _quota_path(settings)
    cache_key = str(path) if path is not None else ""
    with _LOCK:
        cached = _QUOTA_CACHE.get(cache_key)
        if cached is not None and cached.get("month") == month:
            return _copy_quota(cached)
    if path is None:
        payload = _empty_quota(month)
    else:
        payload = _load_quota_payload(settings, path, month)
    with _LOCK:
        existing = _QUOTA_CACHE.get(cache_key)
        if existing is not None and existing.get("month") == month:
            return _copy_quota(existing)
        _QUOTA_CACHE[cache_key] = _copy_quota(payload)
        return payload


def _merge_quota_payload(primary: dict, existing, settings) -> dict:
    """Never persist a used count below what the file already records."""

    if not isinstance(existing, dict) or existing.get("month") != primary.get("month"):
        return primary
    buckets = dict(primary.get("buckets") or {})
    raw_buckets = existing.get("buckets")
    if isinstance(raw_buckets, dict):
        for bucket, used in raw_buckets.items():
            if isinstance(bucket, str) and bucket:
                buckets[bucket] = max(buckets.get(bucket, 0), _coerce_used(used))
    elif "used" in existing:
        bucket = _current_quota_bucket(settings)
        buckets[bucket] = max(buckets.get(bucket, 0), _coerce_used(existing.get("used")))
    primary["buckets"] = buckets
    return primary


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
            snapshot = _copy_quota(payload)
            try:
                existing = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError, TypeError):
                existing = None
            snapshot = _merge_quota_payload(snapshot, existing, settings)
            _QUOTA_CACHE[cache_key] = _copy_quota(snapshot)
        _write_quota_payload(path, snapshot)


def _reserve_anu_request(settings, key: str | None = None) -> bool:
    """Consume one ANU request from the connection's monthly budget.

    ANU counts usage per API key/subscription, so the reservation is recorded
    against the digest of ``key`` (defaults to the configured key).  A new key
    never inherits another connection's spent counter.
    """

    limit = _quota_limit(settings)
    month = _month_key()
    path = _quota_path(settings)
    cache_key = str(path) if path is not None else ""
    bucket = _quota_bucket(_anu_config(settings)[0] if key is None else str(key or ""))
    # Read outside _LOCK: the read path may take the quota I/O lock to migrate
    # the counter file, and persistence uses the same locks in the same order.
    _read_quota(settings)
    with _LOCK:
        payload = _QUOTA_CACHE.get(cache_key)
        if payload is None or payload.get("month") != month:
            payload = _empty_quota(month)
            _QUOTA_CACHE[cache_key] = payload
        used = int((payload.get("buckets") or {}).get(bucket) or 0)
        if used >= limit:
            return False
        payload["buckets"][bucket] = used + 1
    _persist_quota(settings)
    return True


def _quota_snapshot(settings) -> dict:
    period = _quota_period()
    if _platform_mode(settings):
        # Quota is enforced atomically by the platform shared QRNG service;
        # the station must not keep or report a separate standalone counter.
        # The gateway station config/effective payload carries the real
        # key-scoped quota numbers.
        return {
            "provider": SOURCE_ANU,
            "scope": "platform",
            "scope_mode": "platform",
            "per_station": False,
            "shared": True,
            "limit": None,
            "used": None,
            "remaining": None,
            "fill_ratio": None,
            "fill_percent": None,
            "month": period["month"],
            "persisted": False,
            "authoritative": False,
            "period": period["period"],
            "period_timezone": period["period_timezone"],
            "period_start": period["period_start"],
            "reset_at": period["reset_at"],
        }
    limit = _quota_limit(settings)
    payload = _read_quota(settings)
    bucket = _current_quota_bucket(settings)
    used = int((payload.get("buckets") or {}).get(bucket) or 0)
    ratio = min(max(used / limit, 0.0), 1.0) if limit > 0 else 0.0
    return {
        "provider": SOURCE_ANU,
        "scope": "connection",
        "scope_mode": "own",
        "per_station": False,
        "shared": False,
        "limit": limit,
        "used": used,
        "remaining": max(0, limit - used),
        "fill_ratio": round(ratio, 4),
        "fill_percent": int(round(ratio * 100)),
        "month": payload.get("month") or period["month"],
        "persisted": _quota_path(settings) is not None,
        "authoritative": True,
        "period": period["period"],
        "period_timezone": period["period_timezone"],
        "period_start": period["period_start"],
        "reset_at": period["reset_at"],
    }


def _reset_buffer_locked(
    buf: _SourceBuffer,
    key_digest: bytes = b"",
    url: str = "",
    *,
    configured: bool = True,
) -> None:
    buf.data.clear()
    buf.key_digest = key_digest
    buf.provider_url = url
    buf.configured = configured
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
    buf.error_month = ""


def _adopt_config_locked(buf: _SourceBuffer, source: str, settings) -> bool:
    """Match a buffer against a settings snapshot without destructive changes.

    A pristine buffer (never claimed by an authorised configuration path) may
    adopt the snapshot once so startup and direct callers work.  Once claimed,
    a mismatching snapshot is reported as stale and the buffer is left alone:
    only ``activate_anu_key``/``deactivate_anu_key`` may change it.  This is
    what stops a background worker holding an old settings object from
    restoring the previous key or URL.
    """

    if source == SOURCE_ANU:
        key, url = _anu_config(settings)
        digest = _digest(key) if key else b""
        provider_url = url if key else ""
    else:
        digest = b""
        provider_url = _lfdr_config(settings)
    if not buf.configured:
        buf.key_digest = digest
        buf.provider_url = provider_url
        buf.configured = True
        return True
    if source == SOURCE_ANU:
        return buf.key_digest == digest and buf.provider_url == provider_url
    return buf.provider_url == provider_url


def _snapshot_matches_locked(
    buf: _SourceBuffer, source: str, digest: bytes, url: str
) -> bool:
    if source == SOURCE_ANU:
        return buf.key_digest == digest and buf.provider_url == url
    return buf.provider_url == url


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
    """Recognise ANU's exact monthly quota response (``Limit Exceeded``).

    ``{"message": "Rate limit exceeded"}`` is a temporary rate limit, not
    monthly quota exhaustion; only normalized monthly/quota messages match.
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


def _classify_status_code(status: int, body: bytes, headers=None) -> RandomSourceError:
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
        error.retry_after = _retry_after_seconds(headers)
        return error
    if 500 <= status < 600:
        return RandomSourceError("random provider server error", "server")
    return RandomSourceError("random provider HTTP error", "http_error")


def _classify_http_error(exc: HTTPError) -> RandomSourceError:
    code = int(getattr(exc, "code", 0) or 0)
    body = _http_error_body(exc) if code == 429 else b""
    return _classify_status_code(code, body, getattr(exc, "headers", None))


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
                body = _read_limited(response)
                raise _classify_status_code(
                    status, body, getattr(response, "headers", None)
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


def _parse_platform_qrng_payload(payload, length: int) -> bytes:
    """Validate a shared-QRNG response without trusting its declared length."""

    if not isinstance(payload, dict):
        raise RandomSourceError("invalid platform QRNG response", "invalid_response")
    # Accept either byte list forms (ANU-like) or hex forms (LfDR-like). The
    # gateway service uses the same raw bytes contract; accepting both keeps the
    # station compatible with a direct ANU-shaped or hex-shaped shared service.
    raw = payload.get("data")
    if isinstance(raw, list):
        if len(raw) != length:
            raise RandomSourceError("invalid platform QRNG data length", "invalid_response")
        result = bytearray()
        for value in raw:
            if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= 255:
                raise RandomSourceError("invalid platform QRNG data value", "invalid_response")
            result.append(value)
        return bytes(result)
    b64_value = None
    for field in ("base64", "bytes_b64", "data_b64"):
        if isinstance(payload.get(field), str):
            b64_value = payload.get(field)
            break
    if b64_value is not None:
        try:
            result = base64.b64decode(b64_value, validate=True)
        except (ValueError, TypeError) as exc:
            raise RandomSourceError("invalid platform QRNG base64", "invalid_response") from exc
        if len(result) != length:
            raise RandomSourceError("invalid platform QRNG data length", "invalid_response")
        return result
    raw_bytes = payload.get("bytes")
    if isinstance(raw_bytes, str):
        # Could be hex or base64 depending on the JSON encoder.
        if len(raw_bytes) == length * 2:
            try:
                result = bytes.fromhex(raw_bytes)
                if len(result) == length:
                    return result
            except ValueError:
                pass
        try:
            result = base64.b64decode(raw_bytes, validate=True)
        except (ValueError, TypeError) as exc:
            raise RandomSourceError("invalid platform QRNG bytes", "invalid_response") from exc
        if len(result) != length:
            raise RandomSourceError("invalid platform QRNG data length", "invalid_response")
        return result
    if isinstance(raw_bytes, list):
        if len(raw_bytes) != length:
            raise RandomSourceError("invalid platform QRNG data length", "invalid_response")
        result = bytearray()
        for value in raw_bytes:
            if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= 255:
                raise RandomSourceError("invalid platform QRNG data value", "invalid_response")
            result.append(value)
        return bytes(result)
    hex_value = None
    if isinstance(payload.get("data"), str):
        hex_value = payload.get("data")
    elif isinstance(payload.get("qrn"), str):
        hex_value = payload.get("qrn")
    elif isinstance(payload.get("hex"), str):
        hex_value = payload.get("hex")
    if hex_value is not None:
        if len(hex_value) != length * 2:
            raise RandomSourceError("invalid platform QRNG data length", "invalid_response")
        try:
            result = bytes.fromhex(hex_value)
        except ValueError as exc:
            raise RandomSourceError("invalid platform QRNG hex", "invalid_response") from exc
        if len(result) != length:
            raise RandomSourceError("invalid platform QRNG data length", "invalid_response")
        return result
    raise RandomSourceError("invalid platform QRNG response", "invalid_response")


def _response_header(headers, name: str) -> str | None:
    if headers is None:
        return None
    value = None
    try:
        value = headers.get(name)
    except Exception:  # noqa: BLE001 - response headers are best-effort metadata
        value = None
    if value is None:
        try:
            value = headers.get(name.lower())
        except Exception:  # noqa: BLE001
            value = None
    return _optional_text(value, 80)


def _fetch_platform_anu(settings, key: str, length: int) -> tuple[bytes, str]:
    """Request raw bytes from the gateway and record its authoritative status.

    Returns ``(data, actual_source)`` where ``actual_source`` is the gateway's
    reported ``anu|lfdr|local`` source for this block. Legacy gateways that
    omit ``source`` retain the historical ANU-shaped compatibility path.
    """

    if not (1 <= length <= MAX_PROVIDER_BYTES):
        raise RandomSourceError("invalid ANU request length", "invalid_request")
    url, token = _platform_qrng_config(settings)
    if not url or not token:
        raise RandomSourceError("platform QRNG is not configured", "not_configured")
    station_id = str(getattr(settings, "station_id", "") or "")
    # No key material is sent: the gateway verifies the per-station token and
    # selects that station's effective ANU key itself.
    payload = {
        "station_id": station_id,
        "length": length,
    }
    headers = {
        "X-VD-Platform-Token": token,
        "Content-Type": "application/json",
        "Accept": "application/json",
    }
    if station_id:
        headers["X-VD-Station-Id"] = station_id
    slug = str(getattr(settings, "station_slug", "") or "")
    if slug:
        headers["X-VD-Station-Slug"] = slug
    candidate_urls = [url]
    parsed_path = urlparse(url).path.rstrip("/")
    if parsed_path.endswith("/api/internal/platform/qrng") or parsed_path.endswith(
        "/internal/platform/qrng"
    ):
        candidate_urls.append(url.rstrip("/") + "/bytes")
    body = None
    response_headers = None
    last_error: RandomSourceError | None = None
    for index, candidate in enumerate(candidate_urls):
        request = Request(
            candidate,
            data=json.dumps(payload).encode("utf-8"),
            method="POST",
            headers=headers,
        )
        try:
            with _urlopen(request, DEFAULT_TIMEOUT) as response:
                response_headers = getattr(response, "headers", None)
                status = _status_code(response)
                if status is not None and status != 200:
                    error_body = _read_limited(response)
                    if status in (404, 405) and index + 1 < len(candidate_urls):
                        last_error = _classify_status_code(
                            status, error_body, getattr(response, "headers", None)
                        )
                        continue
                    raise _classify_status_code(
                        status, error_body, getattr(response, "headers", None)
                    )
                body = _read_limited(response)
            break
        except HTTPError as exc:
            code = int(getattr(exc, "code", 0) or 0)
            if code in (404, 405) and index + 1 < len(candidate_urls):
                last_error = _classify_http_error(exc)
                continue
            raise _classify_http_error(exc) from exc
        except RandomSourceError:
            raise
        except BaseException as exc:  # noqa: BLE001 - external source must fail over
            raise _classify_exception(exc) from exc
    if body is None:
        raise last_error or RandomSourceError("platform QRNG request failed", "network")
    header_source = _valid_platform_source(
        _response_header(response_headers, "X-VD-QRNG-Source")
    )
    try:
        parsed = json.loads(body)
    except (TypeError, ValueError) as exc:
        # A binary shared endpoint may return raw bytes of exactly the
        # requested length; accept it without inventing padding or reuse.
        if len(body) == length:
            actual_source = header_source or SOURCE_ANU
            remember_platform_status(
                settings,
                {
                    "source": actual_source,
                    "source_label": SOURCE_LABELS.get(actual_source, actual_source),
                    "availability": _response_header(
                        response_headers, "X-VD-QRNG-Availability"
                    ),
                    "key_status": _response_header(
                        response_headers, "X-VD-QRNG-Key-Status"
                    ),
                },
                source=actual_source,
            )
            return body, actual_source
        raise RandomSourceError("invalid platform QRNG JSON", "invalid_response") from exc
    actual_source = (
        _valid_platform_source(parsed.get("source") if isinstance(parsed, dict) else None)
        or header_source
        or SOURCE_ANU
    )
    if isinstance(parsed, dict):
        remember_platform_status(settings, parsed, source=actual_source)
    else:
        remember_platform_status(settings, {"source": actual_source}, source=actual_source)
    return _parse_platform_qrng_payload(parsed, length), actual_source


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
                body = _read_limited(response)
                raise _classify_status_code(
                    status, body, getattr(response, "headers", None)
                )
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


def _record_source_error(
    source: str,
    category: str,
    retry_after: float | None = None,
    *,
    generation: int | None = None,
) -> None:
    at = _now_iso()
    with _LOCK:
        buf = _BUFFERS[source]
        if generation is not None and buf.generation != generation:
            # A late failure from an obsolete configuration must not poison the
            # status, cooldown or failure counter of the connection that now
            # owns the buffer.
            return
        buf.last_error = category
        buf.last_error_at = at
        buf.error_month = (
            _month_key() if category in ("quota", "quota_exhausted") else ""
        )
        buf.consecutive_failures += 1
        now = time.monotonic()
        if category == "auth":
            buf.retry_at = float("inf")
        elif category in ("rate_limited", "quota", "quota_exhausted"):
            buf.retry_at = now + (retry_after if retry_after is not None else 3600.0)
        elif category == "invalid_response":
            buf.retry_at = now + 300.0
        else:
            backoff = min(600.0, 15.0 * (2 ** max(0, buf.consecutive_failures - 1)))
            buf.retry_at = now + backoff
        _LAST_ERROR.update({"source": source, "category": category, "at": at})


def _record_source_success(source: str, *, generation: int | None = None) -> None:
    at = _now_iso()
    with _LOCK:
        buf = _BUFFERS[source]
        if generation is not None and buf.generation != generation:
            return
        buf.last_success_at = at
        buf.consecutive_failures = 0
        buf.retry_at = 0.0
        buf.last_error = None
        buf.last_error_at = None
        buf.error_month = ""
        if _LAST_ERROR.get("source") == source:
            _LAST_ERROR.update({"source": None, "category": None, "at": None})


def _clear_stale_quota_error_locked(buf: _SourceBuffer) -> None:
    """Drop a previous month's quota cooldown when the quota month rolls."""

    if buf.error_month and buf.error_month != _month_key():
        buf.last_error = None
        buf.last_error_at = None
        buf.error_month = ""
        buf.consecutive_failures = 0
        buf.retry_at = 0.0
        if (
            _LAST_ERROR.get("source") == buf.name
            and _LAST_ERROR.get("category") in ("quota", "quota_exhausted")
        ):
            _LAST_ERROR.update({"source": None, "category": None, "at": None})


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

    with _LOCK:
        buf = _BUFFERS[source]
        # Never rewrite the buffer from this snapshot: a worker started before
        # a key replacement/removal would otherwise restore the old connection.
        if not _adopt_config_locked(buf, source, settings):
            return {"ok": False, "source": source, "category": "stale"}
        _clear_stale_quota_error_locked(buf)
        if time.monotonic() < buf.retry_at:
            return {"ok": False, "source": source, "category": "cooldown"}
        buffered = len(buf.data)
        if buffered >= target:
            return {"ok": True, "source": source, "filled": 0, "available": buffered}
        if not _snapshot_matches_locked(buf, source, digest, url):
            return {"ok": False, "source": source, "category": "stale"}
        generation = buf.generation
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
        with _LOCK:
            # Stop before spending provider quota for a connection that no
            # longer owns the buffer.
            if buf.generation != generation or not _snapshot_matches_locked(
                buf, source, digest, url
            ):
                category = "stale"
                break
        platform_request = source == SOURCE_ANU and _platform_mode(settings)
        platform_source: str | None = None
        if source == SOURCE_ANU and not platform_request and not _reserve_anu_request(settings, key):
            category = "quota"
            _record_source_error(source, category, generation=generation)
            break
        try:
            if source == SOURCE_ANU:
                if platform_request:
                    data, platform_source = _fetch_platform_anu(settings, key, block)
                else:
                    data = _fetch_anu(key, url, block)
            else:
                data = _fetch_lfdr(url, block)
        except RandomSourceError as exc:
            category = exc.category
            if platform_request:
                _record_platform_transport_error(settings, category)
            _record_source_error(
                source,
                category,
                getattr(exc, "retry_after", None),
                generation=generation,
            )
            break
        except BaseException as exc:  # noqa: BLE001 - external source must fail over
            mapped = _classify_exception(exc)
            category = mapped.category
            if platform_request:
                _record_platform_transport_error(settings, category)
            _record_source_error(
                source,
                category,
                getattr(mapped, "retry_after", None),
                generation=generation,
            )
            break
        with _LOCK:
            # A late response from an obsolete generation is dropped whole; it
            # is never appended to the new connection's buffer.
            if buf.generation != generation or not _snapshot_matches_locked(
                buf, source, digest, url
            ):
                category = "stale"
                break
            if not _append_block_locked(buf, data, limit):
                category = "buffer_full"
                break
            available = len(buf.data)
        filled += len(data)
        if platform_source is None or platform_source == SOURCE_ANU:
            _record_source_success(source, generation=generation)
        if available >= target:
            break

    with _LOCK:
        available = len(buf.data)
    return {
        "ok": filled > 0 and category != "stale",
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
        if not _adopt_config_locked(buf, source, settings):
            # A newer key/URL owns the buffer; never revert it from a stale
            # settings snapshot.
            return
        if source == SOURCE_ANU:
            key, url = _anu_config(settings)
            if not key or not url:
                return
        else:
            if not _lfdr_config(settings):
                return
        if buf.refill_active:
            return
        _clear_stale_quota_error_locked(buf)
        now = time.monotonic()
        if now < buf.retry_at:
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
    with _LOCK:
        buf = _BUFFERS[source]
        # Shuffle never mutates configuration; a mismatch means the caller's
        # snapshot is stale and this source cannot be used for the operation.
        if not _adopt_config_locked(buf, source, settings):
            raise RandomSourceError("random source configuration changed", "not_configured")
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


def _active_error(buf: _SourceBuffer) -> str | None:
    if buf.last_error and (
        not buf.last_success_at or (buf.last_error_at or "") >= buf.last_success_at
    ):
        return buf.last_error
    return None


def _source_state_and_availability(
    buf: _SourceBuffer, configured: bool, quota: dict | None
) -> tuple[str, str]:
    if not configured:
        return "not_configured", "not_configured"
    if (
        quota is not None
        and quota.get("remaining") is not None
        and quota.get("remaining") <= 0
    ):
        return "quota_exhausted", "quota_exhausted"
    error = _active_error(buf)
    if error:
        if error in ("quota", "quota_exhausted"):
            return "quota_exhausted", "quota_exhausted"
        if error == "auth":
            return "auth_error", "key_rejected"
        if error == "rate_limited":
            return "rate_limited", "rate_limited"
        return "temporarily_unavailable", "temporarily_unavailable"
    if buf.last_success_at:
        return "connected", "active_connected"
    return "unknown", "unknown"


def _source_state(buf: _SourceBuffer, configured: bool, quota: dict | None) -> str:
    return _source_state_and_availability(buf, configured, quota)[0]


def _key_status(
    configured: bool, active_error: str | None, last_success_at: str | None
) -> str:
    if not configured:
        return "not_configured"
    if active_error == "auth":
        return "key_rejected"
    if last_success_at:
        return "connected"
    return "unknown"


def status(settings=None) -> dict:
    """Safe status payload for the ANU settings card; never returns the key.

    In platform mode the gateway owns the real key/quota/source decisions, so
    its latest authoritative diagnostics snapshot overrides local platform
    buffer guesses (fallback source, availability, key_status, quota, sources).
    """

    quota = _quota_snapshot(settings) if settings is not None else None
    snapshot = _platform_snapshot(settings)
    with _LOCK:
        anu = _BUFFERS[SOURCE_ANU]
        lfdr = _BUFFERS[SOURCE_LFDR]
        _clear_stale_quota_error_locked(anu)
        _clear_stale_quota_error_locked(lfdr)
        anu_configured = _configured(settings, SOURCE_ANU) if settings is not None else bool(anu.key_digest)
        lfdr_configured = _configured(settings, SOURCE_LFDR) if settings is not None else bool(lfdr.provider_url)
        anu_state, anu_availability = _source_state_and_availability(
            anu, anu_configured, quota
        )
        lfdr_state, lfdr_availability = _source_state_and_availability(
            lfdr, lfdr_configured, None
        )
        anu_key_status = _key_status(
            anu_configured, _active_error(anu), anu.last_success_at
        )
        anu_payload = {
            "source": SOURCE_ANU,
            "label": SOURCE_LABELS[SOURCE_ANU],
            "configured": anu_configured,
            "state": anu_state,
            "availability": anu_availability,
            "key_status": anu_key_status,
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
            "source": SOURCE_LFDR,
            "label": SOURCE_LABELS[SOURCE_LFDR],
            "configured": lfdr_configured,
            "state": lfdr_state,
            "availability": lfdr_availability,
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
    sources = {SOURCE_ANU: anu_payload, SOURCE_LFDR: lfdr_payload}
    key_status = anu_key_status
    availability = anu_availability
    state = anu_state
    last_source = last_used.get("source")
    last_source_label = SOURCE_LABELS.get(last_source) if last_source else None
    last_used_out = last_used
    last_error_out = last_error
    if snapshot:
        snap_quota = snapshot.get("quota")
        if isinstance(snap_quota, dict):
            quota = {**(quota or {}), **snap_quota}
        snap_sources = (
            snapshot.get("sources")
            if isinstance(snapshot.get("sources"), dict)
            else {}
        )
        for name, base_payload in (
            (SOURCE_ANU, anu_payload),
            (SOURCE_LFDR, lfdr_payload),
        ):
            item = snap_sources.get(name)
            if isinstance(item, dict):
                merged = dict(base_payload)
                merged.update(item)
                if "state" not in item and item.get("availability"):
                    mapped_state = _state_from_availability(item["availability"])
                    if mapped_state is not None:
                        merged["state"] = mapped_state
                merged.setdefault("source", name)
                merged.setdefault("label", SOURCE_LABELS.get(name, name))
                sources[name] = merged
        if isinstance(snap_sources.get(SOURCE_LOCAL), dict):
            local_source = dict(snap_sources[SOURCE_LOCAL])
            local_source.setdefault("source", SOURCE_LOCAL)
            local_source.setdefault("label", SOURCE_LABELS[SOURCE_LOCAL])
            sources[SOURCE_LOCAL] = local_source
        anu_payload = sources[SOURCE_ANU]
        if "key_status" in snapshot:
            key_status = snapshot.get("key_status")
        else:
            key_status = anu_payload.get("key_status", key_status)
        if "availability" in snapshot:
            availability = snapshot.get("availability")
        elif "source_availability" in snapshot:
            availability = snapshot.get("source_availability")
        else:
            availability = anu_payload.get("availability", availability)
        if "state" in snapshot:
            state = snapshot.get("state")
        else:
            state = (
                _state_from_availability(availability)
                or anu_payload.get("state", state)
            )
        if "last_used_source" in snapshot:
            last_source = snapshot.get("last_used_source")
        if _valid_platform_source(last_source) is None:
            last_source = None
        if "last_used_source_label" in snapshot:
            last_source_label = snapshot.get("last_used_source_label")
        else:
            last_source_label = (
                SOURCE_LABELS.get(last_source) if last_source else None
            )
        if isinstance(snapshot.get("last_used"), dict):
            last_used_out = {
                "source": _valid_platform_source(snapshot["last_used"].get("source")),
                "at": snapshot["last_used"].get("at"),
            }
        elif "last_used_source" in snapshot:
            last_used_out = {
                "source": last_source,
                "at": snapshot.get("last_used_at"),
            }
        if "last_error" in snapshot:
            snap_error = snapshot.get("last_error")
            last_error_out = {
                "source": SOURCE_ANU if snap_error else None,
                "category": snap_error,
                "at": snapshot.get("last_error_at") if snap_error else None,
            }
        # Keep the ANU source view aligned with the authoritative top-level
        # gateway diagnostics even when the snapshot omitted `sources`.
        if "availability" in snapshot:
            anu_payload["availability"] = availability
        if "state" in snapshot:
            anu_payload["state"] = state
        if "key_status" in snapshot:
            anu_payload["key_status"] = key_status
        if "last_error" in snapshot:
            anu_payload["last_error"] = snapshot.get("last_error")
            anu_payload["last_error_at"] = snapshot.get("last_error_at")
        sources[SOURCE_ANU] = anu_payload
        if last_source is not None:
            active = last_source
    return {
        "sources": sources,
        "key_status": key_status,
        "state": state,
        "availability": availability,
        "source_availability": availability,
        "last_used": last_used_out,
        "last_used_source": last_source,
        "last_used_source_label": last_source_label,
        "last_error": last_error_out,
        "last_warmup": last_warmup,
        "active_source": active,
        "quota": quota,
    }


def _clear_pending_locked() -> None:
    _PENDING_CHECK.update(
        {"digest": b"", "data": b"", "url": "", "at": 0.0, "at_iso": None}
    )


def _pending_valid(digest: bytes, url: str | None = None) -> bool:
    with _LOCK:
        if not digest or _PENDING_CHECK.get("digest") != digest:
            return False
        if url is not None and _PENDING_CHECK.get("url") != url:
            return False
        return (time.monotonic() - float(_PENDING_CHECK.get("at") or 0.0)) <= CHECK_TTL_SECONDS


def pending_check_matches(key: str, url: str | None = None) -> bool:
    return _pending_valid(_digest(key) if key else b"", url)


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


def _take_pending_check_locked(digest: bytes, url: str) -> tuple[bytes, str | None]:
    """Pop a pending block atomically; it can never be consumed twice.

    A block whose digest matches but whose URL differs is discarded instead of
    being carried over to another endpoint.
    """

    if not digest or _PENDING_CHECK.get("digest") != digest:
        return b"", None
    data = bytes(_PENDING_CHECK.get("data") or b"")
    at_iso = _PENDING_CHECK.get("at_iso")
    pending_url = _PENDING_CHECK.get("url")
    _clear_pending_locked()
    if pending_url != url:
        return b"", None
    return data, at_iso


def clear_pending_check() -> None:
    with _LOCK:
        _clear_pending_locked()


def validate_anu_key(settings, candidate: str, *, use_pending: bool = True) -> dict:
    """Validate an ANU key without changing the saved key or musical state."""

    candidate = str(candidate or "").strip()
    if not candidate:
        return {"ok": False, "category": "not_configured"}
    url = str(getattr(settings, "anu_api_url", "") or "")
    if not url:
        return {"ok": False, "category": "not_configured"}
    digest = _digest(candidate)
    if use_pending and _pending_valid(digest, url):
        return {"ok": True, "category": None, "cached": True}
    if not _reserve_anu_request(settings, candidate):
        # A candidate verification must never poison the saved source's
        # status/retry/refill state with a candidate-only failure.
        return {"ok": False, "category": "quota_exhausted"}
    try:
        data = _fetch_anu(candidate, url, ANU_BLOCK_BYTES)
    except RandomSourceError as exc:
        return {"ok": False, "category": exc.category}
    except BaseException as exc:  # noqa: BLE001 - a check must not crash the API
        mapped = _classify_exception(exc)
        return {"ok": False, "category": mapped.category}
    # The fetched block belongs to exactly one consumable store: the live
    # buffer when the candidate is the connection that already owns it,
    # otherwise the single pending hand-off slot.  A saved-key check never
    # leaves a second copy behind.
    with _LOCK:
        buf = _BUFFERS[SOURCE_ANU]
        _adopt_config_locked(buf, SOURCE_ANU, settings)
        live_match = (
            buf.configured
            and buf.key_digest == digest
            and buf.provider_url == url
        )
        if live_match:
            _append_block_locked(buf, data)
            buf.retry_at = 0.0
            buf.consecutive_failures = 0
            buf.last_success_at = _now_iso()
            buf.last_error = None
            buf.last_error_at = None
            buf.error_month = ""
            if (
                _PENDING_CHECK.get("digest") == digest
                and _PENDING_CHECK.get("url") == url
            ):
                _clear_pending_locked()
            return {"ok": True, "category": None, "cached": False}
    _store_pending_check(digest, data, url)
    return {"ok": True, "category": None, "cached": False}


def activate_anu_key(settings, key: str) -> None:
    """Install the configured ANU key through the only authorised path."""

    key = str(key or "")
    url = _anu_provider_url(settings, key)
    digest = _digest(key) if key else b""
    with _LOCK:
        buf = _BUFFERS[SOURCE_ANU]
        if (
            key
            and buf.configured
            and buf.key_digest == digest
            and buf.provider_url == url
        ):
            # Re-saving the live connection is idempotent for configuration and
            # entropy: keep the buffer, never reset it and never re-add the
            # checked block.
            if (
                _PENDING_CHECK.get("digest") == digest
                and _PENDING_CHECK.get("url") == url
            ):
                _clear_pending_locked()
            return
        _reset_buffer_locked(buf, digest, url if key else "")
        if key:
            data, at_iso = _take_pending_check_locked(digest, url)
            if data:
                _append_block_locked(buf, data)
                buf.last_success_at = at_iso or _now_iso()
        else:
            _clear_pending_locked()


def deactivate_anu_key() -> None:
    with _LOCK:
        _reset_buffer_locked(_BUFFERS[SOURCE_ANU], b"", "")
        _clear_pending_locked()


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
            # Back to pristine so the next settings snapshot may configure the
            # buffer once again (tests and explicit restart paths only).
            _reset_buffer_locked(buf, configured=False)
        _LAST_USED.update({"source": None, "at": None})
        _LAST_ERROR.update({"source": None, "category": None, "at": None})
        _LAST_WARMUP.update({"source": None, "category": None, "at": None})
        _PLATFORM_STATUS.clear()
        clear_pending_check()
        _QUOTA_CACHE.clear()
