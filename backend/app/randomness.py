"""Random bytes for backend shuffle operations."""

from __future__ import annotations

import json
import logging
import random
import threading
import time
from dataclasses import dataclass
from collections.abc import Callable
from urllib.parse import urlencode
from urllib.request import Request, urlopen


LOGGER = logging.getLogger("vdradio.randomness")
MAX_PROVIDER_BYTES = 1024
DEFAULT_TIMEOUT = 2.0


class RandomSourceError(RuntimeError):
    """The selected random source could not provide valid bytes."""


@dataclass(frozen=True)
class _Snapshot:
    source: str
    data: bytes
    provider_url: str
    key_digest: bytes


_SNAPSHOT_LOCK = threading.RLock()
_SNAPSHOT: _Snapshot | None = None
_REFRESH_ACTIVE = False
_NEXT_REFRESH_AT = 0.0
REFRESH_COOLDOWN = 30.0


def _key_digest(value: str) -> bytes:
    import hashlib

    return hashlib.sha256(value.encode()).digest()


def _provider_specs(settings) -> list[tuple[str, Callable[[], bytes], str, bytes]]:
    specs: list[tuple[str, Callable[[], bytes], str, bytes]] = []
    key = str(getattr(settings, "anu_api_key", "") or "")
    anu_url = str(getattr(settings, "anu_api_url", "") or "")
    if key and anu_url:
        def fetch_anu() -> bytes:
            return _anu_reader(settings, DEFAULT_TIMEOUT)(MAX_PROVIDER_BYTES)

        specs.append(("anu", fetch_anu, anu_url, _key_digest(key)))
    lfdr_url = str(getattr(settings, "lfdr_api_url", "") or "")
    if lfdr_url:
        def fetch_lfdr() -> bytes:
            return _lfdr_reader(settings, DEFAULT_TIMEOUT)(MAX_PROVIDER_BYTES)

        specs.append(("lfdr", fetch_lfdr, lfdr_url, b""))
    return specs


def _snapshot_for(settings) -> _Snapshot | None:
    specs = _provider_specs(settings)
    with _SNAPSHOT_LOCK:
        snapshot = _SNAPSHOT
    if snapshot is None:
        return None
    for source, _fetch, url, digest in specs:
        if (snapshot.source, snapshot.provider_url, snapshot.key_digest) == (
            source,
            url,
            digest,
        ):
            return snapshot
    return None


def _refresh_snapshot(settings) -> None:
    global _SNAPSHOT, _REFRESH_ACTIVE
    try:
        for source, fetch, url, digest in _provider_specs(settings):
            try:
                data = fetch()
                if data:
                    with _SNAPSHOT_LOCK:
                        _SNAPSHOT = _Snapshot(source, data, url, digest)
                    return
            except Exception:  # noqa: BLE001 - refresh is best effort
                LOGGER.warning("random snapshot refresh failed", extra={"source": source})
    finally:
        with _SNAPSHOT_LOCK:
            _REFRESH_ACTIVE = False


def _schedule_refresh(settings) -> None:
    global _REFRESH_ACTIVE, _NEXT_REFRESH_AT
    if not _provider_specs(settings):
        return
    now = time.monotonic()
    with _SNAPSHOT_LOCK:
        if _REFRESH_ACTIVE or now < _NEXT_REFRESH_AT:
            return
        _REFRESH_ACTIVE = True
        _NEXT_REFRESH_AT = now + REFRESH_COOLDOWN
    try:
        thread = threading.Thread(
            target=_refresh_snapshot,
            args=(settings,),
            name="vdradio-random-refresh",
            daemon=True,
        )
        thread.start()
    except Exception:  # noqa: BLE001 - admission must never affect playback
        # The cooldown remains in force, but no worker owns the admission flag
        # when construction or start fails before the worker can run.
        with _SNAPSHOT_LOCK:
            _REFRESH_ACTIVE = False


class _ByteStream:
    def __init__(self, read: Callable[[int], bytes]) -> None:
        self._read = read
        self._buffer = bytearray()

    def byte(self) -> int:
        if not self._buffer:
            chunk = self._read(MAX_PROVIDER_BYTES)
            if not chunk:
                raise RandomSourceError("random source returned no bytes")
            self._buffer.extend(chunk)
        return self._buffer.pop(0)


def _response_bytes(response: object) -> bytes:
    try:
        payload = json.loads(response.read())  # type: ignore[attr-defined]
    except (AttributeError, OSError, ValueError, TypeError) as exc:
        raise RandomSourceError("invalid random source response") from exc
    if not isinstance(payload, dict):
        raise RandomSourceError("invalid random source response")
    values = payload.get("data")
    if not isinstance(values, list) or not values:
        raise RandomSourceError("random source returned no data")
    try:
        result = bytes(int(value) for value in values)
    except (TypeError, ValueError, OverflowError) as exc:
        raise RandomSourceError("random source returned invalid data") from exc
    return result if len(result) == len(values) else _invalid()


def _invalid() -> bytes:
    raise RandomSourceError("random source returned invalid data")


def _anu_reader(settings, timeout: float) -> Callable[[int], bytes]:
    def read(length: int) -> bytes:
        query = urlencode({"length": min(length, MAX_PROVIDER_BYTES), "type": "uint8"})
        request = Request(
            f"{settings.anu_api_url}?{query}",
            headers={"x-api-key": settings.anu_api_key},
        )
        try:
            with urlopen(request, timeout=timeout) as response:  # noqa: S310 - configured endpoint
                return _response_bytes(response)
        except RandomSourceError:
            raise
        except Exception as exc:  # noqa: BLE001 - external source must fail over
            raise RandomSourceError("ANU random source unavailable") from exc

    return read


def _lfdr_reader(settings, timeout: float) -> Callable[[int], bytes]:
    def read(length: int) -> bytes:
        query = urlencode({"length": min(length, MAX_PROVIDER_BYTES), "format": "HEX"})
        request = Request(f"{settings.lfdr_api_url}?{query}")
        try:
            with urlopen(request, timeout=timeout) as response:  # noqa: S310 - configured endpoint
                payload = json.loads(response.read())
            raw = payload.get("qrn") if isinstance(payload, dict) else None
            if not isinstance(raw, str) or len(raw) % 2:
                raise RandomSourceError("invalid LfDR response")
            result = bytes.fromhex(raw)
            if not result:
                raise RandomSourceError("LfDR returned no bytes")
            return result
        except RandomSourceError:
            raise
        except Exception as exc:  # noqa: BLE001 - external source must fail over
            raise RandomSourceError("LfDR random source unavailable") from exc

    return read


def _local_reader(factory: Callable[[], object]) -> Callable[[int], bytes]:
    generator = factory()

    def read(length: int) -> bytes:
        randbytes = getattr(generator, "randbytes", None)
        if callable(randbytes):
            return bytes(randbytes(length))
        getrandbits = getattr(generator, "getrandbits", None)
        if callable(getrandbits):
            return bytes(getrandbits(8) for _ in range(length))
        raise RandomSourceError("local random source has no byte interface")

    return read


def _fisher_yates(values: list[object], stream: _ByteStream) -> None:
    for index in range(len(values) - 1, 0, -1):
        upper = index + 1
        byte_count = max(1, (upper.bit_length() + 7) // 8)
        space = 1 << (byte_count * 8)
        limit = space - (space % upper)
        while True:
            value = int.from_bytes(bytes(stream.byte() for _ in range(byte_count)), "big")
            if value < limit:
                break
        chosen = value % upper
        values[index], values[chosen] = values[chosen], values[index]


def shuffle_many(
    groups: list[list[object]],
    settings=None,
    *,
    local_factory: Callable[[], object] = random.SystemRandom,
) -> str:
    """Shuffle related lists with one source and whole-operation failover."""

    if not any(len(group) > 1 for group in groups):
        return "none"
    sources: list[tuple[str, Callable[[], Callable[[int], bytes]]]] = []
    if settings is not None and getattr(settings, "anu_api_key", ""):
        sources.append(("anu", lambda: _anu_reader(settings, DEFAULT_TIMEOUT)))
    if settings is not None and getattr(settings, "lfdr_api_url", ""):
        sources.append(("lfdr", lambda: _lfdr_reader(settings, DEFAULT_TIMEOUT)))
    sources.append(("local", lambda: _local_reader(local_factory)))

    original = [list(group) for group in groups]
    for name, reader_factory in sources:
        try:
            candidates = [list(group) for group in original]
            reader = reader_factory()
            stream = _ByteStream(reader)
            for candidate in candidates:
                if len(candidate) > 1:
                    _fisher_yates(candidate, stream)
            for group, candidate in zip(groups, candidates):
                group[:] = candidate
            return name
        except Exception:  # noqa: BLE001 - every source failure must fail over
            LOGGER.warning("random source failed; trying fallback", extra={"source": name})
    for group, source in zip(groups, original):
        group[:] = source
    raise RandomSourceError("all random sources unavailable")


def shuffle_many_nonblocking(
    groups: list[list[object]],
    settings=None,
    *,
    local_factory: Callable[[], object] = random.SystemRandom,
) -> str:
    """Shuffle without external I/O in the caller's critical path.

    A completed provider snapshot is consumed as one source for the whole
    operation. If it is absent or too short, the complete operation restarts
    from local PRNG. A refresh is scheduled for a later operation only.
    """

    if not any(len(group) > 1 for group in groups):
        return "none"
    snapshot = _snapshot_for(settings) if settings is not None else None
    _schedule_refresh(settings) if settings is not None else None
    original = [list(group) for group in groups]
    if snapshot is not None:
        try:
            candidates = [list(group) for group in original]
            offset = 0

            def read_snapshot(length: int) -> bytes:
                nonlocal offset
                chunk = snapshot.data[offset : offset + length]
                offset += len(chunk)
                return chunk

            stream = _ByteStream(read_snapshot)
            for candidate in candidates:
                if len(candidate) > 1:
                    _fisher_yates(candidate, stream)
            for group, candidate in zip(groups, candidates):
                group[:] = candidate
            return snapshot.source
        except Exception:  # noqa: BLE001 - restart the operation locally
            pass
    candidates = [list(group) for group in original]
    stream = _ByteStream(_local_reader(local_factory))
    for candidate in candidates:
        if len(candidate) > 1:
            _fisher_yates(candidate, stream)
    for group, candidate in zip(groups, candidates):
        group[:] = candidate
    return "local"


def shuffle(
    values: list[object],
    settings=None,
    *,
    local_factory: Callable[[], object] = random.SystemRandom,
) -> str:
    return shuffle_many([values], settings, local_factory=local_factory)
