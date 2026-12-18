"""RNG01-RNG14: direct QRNG bytes, buffers, failover, quotas and secret safety."""

from __future__ import annotations

from tests.helpers import live_revision

import dataclasses
import json
import logging
import threading
from itertools import permutations
from types import SimpleNamespace
from urllib.error import HTTPError

import pytest

from app import db, queue_engine, randomness
from app.main import _effective_anu_key
from tests.helpers import make_playlist, upload_and_get, write_mp3

ANU_URL = "https://anu.test/q"
LFDR_URL = "https://lfdr.test/qrng_api/qrng"


# ---------------------------------------------------------------------------
# Fixtures / helpers
# ---------------------------------------------------------------------------


_ORIGINAL_SCHEDULE_REFILL = randomness._schedule_refill


@pytest.fixture(autouse=True)
def _clean_randomness(monkeypatch):
    randomness.reset_state()
    monkeypatch.setattr(randomness, "_schedule_refill", lambda *_a, **_k: None)
    yield
    randomness.reset_state()


class _Response:
    def __init__(self, payload=None, *, body: bytes | None = None, status: int = 200):
        self._body = body if body is not None else json.dumps(payload).encode()
        self.status = status

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def read(self, length: int = -1) -> bytes:
        if length is None or length < 0:
            return self._body
        return self._body[:length]

    def getcode(self) -> int:
        return self.status


class _Chunks:
    """Deterministic read_exact stream used to probe randbelow directly."""

    def __init__(self, *chunks: bytes):
        self.chunks = list(chunks)
        self.reads: list[int] = []

    def __call__(self, length: int) -> bytes:
        self.reads.append(length)
        if not self.chunks:
            raise AssertionError("randbelow read more bytes than expected")
        chunk = self.chunks.pop(0)
        assert len(chunk) == length
        return chunk


class _ZeroRandom:
    def randbytes(self, length: int) -> bytes:
        return bytes(length)


def _settings(
    tmp_path,
    *,
    key: str = "anu-key",
    anu_url: str = ANU_URL,
    lfdr_url: str = LFDR_URL,
    quota: int = 100,
):
    return SimpleNamespace(
        db_path=tmp_path / "app.db",
        anu_api_key=key,
        anu_api_url=anu_url,
        lfdr_api_url=lfdr_url,
        anu_monthly_quota=quota,
    )


def _prime(settings, source: str, data: bytes) -> None:
    with randomness._LOCK:
        buf = randomness._BUFFERS[source]
        if source == randomness.SOURCE_ANU:
            key = str(getattr(settings, "anu_api_key", "") or "")
            digest = randomness._digest(key) if key else b""
            url = str(getattr(settings, "anu_api_url", "") or "")
        else:
            digest = b""
            url = str(getattr(settings, "lfdr_api_url", "") or "")
        randomness._reset_buffer_locked(buf, digest, url)
        buf.data.extend(data)


def _buffer_len(source: str) -> int:
    with randomness._LOCK:
        return len(randomness._BUFFERS[source].data)


def _fy(values, data: bytes):
    state = {"offset": 0}

    def read_exact(length: int) -> bytes:
        end = state["offset"] + length
        if end > len(data):
            raise AssertionError("deterministic reader exhausted")
        chunk = data[state["offset"] : end]
        state["offset"] = end
        return chunk

    result = list(values)
    randomness._fisher_yates(result, read_exact)
    return result


def _forbidden_local():
    raise AssertionError("local PRNG must not be used")


def _forbid_queue_local(monkeypatch) -> None:
    class Forbidden:
        def __init__(self, *_args, **_kwargs):
            pass

        def randbytes(self, _length):
            raise AssertionError("queue Shuffle bypassed the QRNG buffer")

        def shuffle(self, _values):
            raise AssertionError("queue Shuffle bypassed the QRNG buffer")

        def choice(self, _values):
            raise AssertionError("queue Shuffle bypassed the QRNG buffer")

        def randrange(self, *_args, **_kwargs):
            raise AssertionError("queue Shuffle bypassed the QRNG buffer")

    monkeypatch.setattr(queue_engine.random, "SystemRandom", Forbidden)


def _upload(env, name: str) -> dict:
    return upload_and_get(
        env.client,
        write_mp3(env.settings.music_dir.parent / f"{name}.mp3", title=name),
    )


def _use_provider(env, monkeypatch, *, key: str = "", lfdr_url: str = LFDR_URL):
    env.app.state.settings = dataclasses.replace(
        env.app.state.settings, anu_api_key=key, lfdr_api_url=lfdr_url
    )
    env.app.state.station.settings = env.app.state.settings
    env.app.state.scheduler.settings = env.app.state.settings
    monkeypatch.setattr(randomness, "_schedule_refill", lambda *_a, **_k: None)
    return env.app.state.settings


def _play_playlist(env, playlist_id: str, mode: str = "now") -> dict:
    response = env.client.post(
        f"/api/admin/playlists/{playlist_id}/play", json={"mode": mode, "state_revision": live_revision(env.client)}
    )
    assert response.status_code == 200, response.text
    return response.json()


# ---------------------------------------------------------------------------
# RNG06: unbiased randbelow / rejection sampling
# ---------------------------------------------------------------------------


def test_rng06_randbelow_boundaries_and_rejection():
    stream = _Chunks()
    assert randomness._randbelow(1, stream) == 0
    assert stream.reads == []  # m=1 consumes no bytes

    assert randomness._randbelow(2, _Chunks(b"\xff")) == 1
    # 256 % 3 == 1, so 255 is rejected and the next byte selects index 1.
    assert randomness._randbelow(3, _Chunks(b"\xff", b"\x01")) == 1
    # 256 % 255 == 1, so 255 is rejected.
    assert randomness._randbelow(255, _Chunks(b"\xff", b"\xfe")) == 254
    # m=256 uses a full byte, no rejection.
    assert randomness._randbelow(256, _Chunks(b"\xff")) == 255
    # m=257 needs two bytes; 0xFFFF is the rejected tail value.
    assert randomness._randbelow(257, _Chunks(b"\xff\xff", b"\x00\x01")) == 1

    # Large modulus: the exact rejection limit is rejected, then 0 is accepted.
    m = 65537
    k = ((m - 1).bit_length() + 7) // 8
    limit = (1 << (8 * k)) - ((1 << (8 * k)) % m)
    assert randomness._randbelow(
        m, _Chunks(limit.to_bytes(k, "big"), (0).to_bytes(k, "big"))
    ) == 0

    with pytest.raises(ValueError):
        randomness._randbelow(0, _Chunks())


def test_rng07_all_six_permutations_for_three_items():
    base = ["a", "b", "c"]
    seen: dict[tuple[str, ...], int] = {}
    for second_index in range(3):
        for first_index in range(2):
            result = list(base)
            randomness._fisher_yates(
                result, _Chunks(bytes([second_index]), bytes([first_index]))
            )
            key = tuple(result)
            seen[key] = seen.get(key, 0) + 1
    assert set(seen) == set(permutations(base))
    assert all(count == 1 for count in seen.values())


# ---------------------------------------------------------------------------
# RNG01 / RNG02 / RNG08: direct source bytes
# ---------------------------------------------------------------------------


def test_rng01_anu_bytes_directly_drive_fisher_yates(tmp_path, monkeypatch):
    settings = _settings(tmp_path)
    monkeypatch.setattr(
        randomness,
        "_fetch_anu",
        lambda *_a, **_k: (_ for _ in ()).throw(AssertionError("network in shuffle")),
    )
    monkeypatch.setattr(
        randomness,
        "_fetch_lfdr",
        lambda *_a, **_k: (_ for _ in ()).throw(AssertionError("network in shuffle")),
    )
    _prime(settings, randomness.SOURCE_ANU, bytes([255, 1, 0]))

    values = ["a", "b", "c"]
    source = randomness.shuffle(values, settings, local_factory=_forbidden_local)

    assert source == "anu"
    assert values == ["c", "a", "b"]
    assert _buffer_len(randomness.SOURCE_ANU) == 0


def test_rng02_missing_anu_key_uses_lfdr_without_anu_request(tmp_path, monkeypatch):
    settings = _settings(tmp_path, key="", anu_url=ANU_URL)
    monkeypatch.setattr(
        randomness,
        "_fetch_anu",
        lambda *_a, **_k: (_ for _ in ()).throw(AssertionError("ANU must not be used")),
    )
    _prime(settings, randomness.SOURCE_LFDR, bytes([255, 1, 0]))

    values = ["a", "b", "c"]
    source = randomness.shuffle(values, settings, local_factory=_forbidden_local)

    assert source == "lfdr"
    assert values == _fy(["a", "b", "c"], bytes([255, 1, 0]))
    assert _buffer_len(randomness.SOURCE_ANU) == 0


def test_rng02_lfdr_reader_protocol_never_sends_a_key(tmp_path, monkeypatch):
    requests = []

    def opener(request, _timeout):
        requests.append(request)
        return _Response({"qrn": "00" * randomness.LFDR_BLOCK_BYTES, "length": randomness.LFDR_BLOCK_BYTES})

    monkeypatch.setattr(randomness, "_urlopen", opener)
    settings = _settings(tmp_path, key="")
    result = randomness.refill_now(
        settings, randomness.SOURCE_LFDR, target=randomness.LFDR_BLOCK_BYTES, max_blocks=1
    )

    assert result["ok"] is True
    assert len(requests) == 1
    assert "x-api-key" not in {header.lower() for header in requests[0].headers}


def test_rng08_boundary_coincidence_is_not_rerolled(tmp_path):
    settings = _settings(tmp_path)
    # j=2 then j=1 is the identity permutation for n=3.
    _prime(settings, randomness.SOURCE_ANU, bytes([2, 1]))
    values = ["a", "b", "c"]

    source = randomness.shuffle(values, settings, local_factory=_forbidden_local)

    assert source == "anu"
    assert values == ["a", "b", "c"]


# ---------------------------------------------------------------------------
# RNG03 / RNG04: provider failures and honest fallback
# ---------------------------------------------------------------------------


def _anu_failure_opener(failure):
    def opener(request, _timeout):
        if "anu.test" in request.full_url:
            if isinstance(failure, BaseException):
                raise failure
            return failure
        return _Response({"qrn": "00" * randomness.LFDR_BLOCK_BYTES, "length": randomness.LFDR_BLOCK_BYTES})

    return opener


@pytest.mark.parametrize(
    ("failure", "category", "state"),
    [
        (HTTPError(ANU_URL, 401, "unauthorized", {}, None), "auth", "auth_error"),
        (HTTPError(ANU_URL, 403, "forbidden", {}, None), "auth", "auth_error"),
        (
            HTTPError(ANU_URL, 429, "rate limited", {"Retry-After": "120"}, None),
            "rate_limited",
            "rate_limited",
        ),
        (TimeoutError("slow"), "timeout", "temporarily_unavailable"),
        (HTTPError(ANU_URL, 503, "unavailable", {}, None), "server", "temporarily_unavailable"),
        (_Response(body=b"not-json"), "invalid_response", "temporarily_unavailable"),
        (_Response({"data": [0] * 10}), "invalid_response", "temporarily_unavailable"),
        (
            _Response({"data": [True] * randomness.ANU_BLOCK_BYTES}),
            "invalid_response",
            "temporarily_unavailable",
        ),
    ],
)
def test_rng03_anu_failure_categories_fail_over_to_lfdr(
    tmp_path, monkeypatch, failure, category, state
):
    settings = _settings(tmp_path)
    monkeypatch.setattr(randomness, "_urlopen", _anu_failure_opener(failure))

    anu_result = randomness.refill_now(settings, randomness.SOURCE_ANU, target=1024, max_blocks=1)
    assert anu_result["ok"] is False
    assert anu_result["category"] == category
    assert randomness.status(settings)["sources"]["anu"]["state"] == state

    lfdr_result = randomness.refill_now(settings, randomness.SOURCE_LFDR, target=1024, max_blocks=1)
    assert lfdr_result["ok"] is True

    values = ["a", "b", "c"]
    source = randomness.shuffle(values, settings, local_factory=_forbidden_local)
    assert source == "lfdr"
    assert values == _fy(["a", "b", "c"], bytes([0, 0]))
    assert _buffer_len(randomness.SOURCE_ANU) == 0


def test_rng04_both_quantum_sources_fail_uses_local(tmp_path, monkeypatch):
    settings = _settings(tmp_path)

    def opener(_request, _timeout):
        raise OSError("provider down")

    monkeypatch.setattr(randomness, "_urlopen", opener)
    assert randomness.refill_now(settings, randomness.SOURCE_ANU, max_blocks=1)["ok"] is False
    assert randomness.refill_now(settings, randomness.SOURCE_LFDR, max_blocks=1)["ok"] is False

    values = ["a", "b", "c"]
    source = randomness.shuffle(values, settings, local_factory=lambda: _ZeroRandom())

    assert source == "local"
    assert values == _fy(["a", "b", "c"], bytes(2))
    assert randomness.status(settings)["last_used"]["source"] == "local"


# ---------------------------------------------------------------------------
# RNG05: mid-operation exhaustion always restarts from the original list
# ---------------------------------------------------------------------------


def test_rng05_mid_operation_exhaustion_restarts_from_original(tmp_path):
    settings = _settings(tmp_path)
    _prime(settings, randomness.SOURCE_ANU, b"\x00")
    _prime(settings, randomness.SOURCE_LFDR, b"\x00")

    values = ["a", "b", "c"]
    source = randomness.shuffle(values, settings, local_factory=lambda: _ZeroRandom())

    assert source == "local"
    assert values == _fy(["a", "b", "c"], bytes(2))
    # Partial ANU/LfDR bytes were consumed and never returned to the buffers.
    assert _buffer_len(randomness.SOURCE_ANU) == 0
    assert _buffer_len(randomness.SOURCE_LFDR) == 0
    assert randomness.status(settings)["last_error"]["category"] == "buffer_empty"


def test_rng05_lfdr_exhaustion_does_not_continue_a_partial_permutation(tmp_path):
    settings = _settings(tmp_path, key="")
    _prime(settings, randomness.SOURCE_LFDR, bytes([2]))  # identity first half only

    values = ["a", "b", "c"]
    source = randomness.shuffle(values, settings, local_factory=lambda: _ZeroRandom())

    assert source == "local"
    # If the LfDR partial result had been continued, the first swap would
    # remain and the final order would differ from a fresh local operation.
    assert values == _fy(["a", "b", "c"], bytes(2))


# ---------------------------------------------------------------------------
# RNG10: concurrency, stale refills, demand-driven admission
# ---------------------------------------------------------------------------


def test_rng10_concurrent_consumers_never_reuse_a_byte(tmp_path, monkeypatch):
    settings = _settings(tmp_path, key="")
    unique = bytes(range(256))
    _prime(settings, randomness.SOURCE_LFDR, unique)
    monkeypatch.setattr(randomness, "_schedule_refill", lambda *_a, **_k: None)

    issued: list[bytes] = []
    issued_lock = threading.Lock()
    original = randomness._make_buffer_take

    def recording(buf, generation):
        take = original(buf, generation)

        def wrapped(length):
            chunk = take(length)
            with issued_lock:
                issued.append(chunk)
            return chunk

        return wrapped

    monkeypatch.setattr(randomness, "_make_buffer_take", recording)

    barrier = threading.Barrier(20)
    errors: list[BaseException] = []

    def worker():
        barrier.wait()
        try:
            for _ in range(10):
                source = randomness.shuffle_many(
                    [["a", "b"]], settings, local_factory=_forbidden_local
                )
                assert source == "lfdr"
        except BaseException as exc:  # noqa: BLE001 - fail the test with the reason
            errors.append(exc)

    threads = [threading.Thread(target=worker) for _ in range(20)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert errors == []
    flat = b"".join(issued)
    assert len(flat) == 200
    assert len(set(flat)) == len(flat)  # no issued byte was repeated
    assert _buffer_len(randomness.SOURCE_LFDR) == len(unique) - 200


def test_rng10_stale_refill_is_discarded_after_key_change(tmp_path, monkeypatch):
    settings = _settings(tmp_path)
    _prime(settings, randomness.SOURCE_ANU, b"")

    def stale_fetch(_key, _url, length):
        randomness.activate_anu_key(
            SimpleNamespace(anu_api_url=ANU_URL), "replacement-key"
        )
        return bytes(length)

    monkeypatch.setattr(randomness, "_fetch_anu", stale_fetch)
    result = randomness.refill_now(settings, randomness.SOURCE_ANU, target=1024, max_blocks=1)

    assert result["category"] == "stale"
    assert _buffer_len(randomness.SOURCE_ANU) == 0


def test_rng10_refill_is_demand_driven_not_fixed_polling(tmp_path, monkeypatch):
    settings = _settings(tmp_path, key="")
    _prime(settings, randomness.SOURCE_LFDR, bytes(2000))
    starts: list[dict] = []

    class FakeThread:
        def __init__(self, **kwargs):
            self.kwargs = kwargs

        def start(self):
            starts.append(self.kwargs)

    monkeypatch.setattr(randomness.threading, "Thread", FakeThread)
    monkeypatch.setattr(randomness, "_schedule_refill", _ORIGINAL_SCHEDULE_REFILL)

    for _ in range(50):
        assert randomness.shuffle_many(
            [["a", "b"]], settings, local_factory=_forbidden_local
        ) == "lfdr"
    assert starts == []  # buffer still above the low-water mark

    with randomness._LOCK:
        randomness._BUFFERS[randomness.SOURCE_LFDR].data.clear()
    randomness.shuffle_many([["a", "b"]], settings, local_factory=lambda: _ZeroRandom())
    assert len(starts) == 1


def test_rng12_large_operation_uses_buffered_blocks_without_network(tmp_path, monkeypatch):
    settings = _settings(tmp_path, key="")
    _prime(settings, randomness.SOURCE_LFDR, bytes(4096))
    monkeypatch.setattr(
        randomness,
        "_fetch_lfdr",
        lambda *_a, **_k: (_ for _ in ()).throw(AssertionError("network during shuffle")),
    )
    values = list(range(500))

    source = randomness.shuffle(values, settings, local_factory=_forbidden_local)

    assert source == "lfdr"
    assert sorted(values) == list(range(500))
    assert len(set(values)) == 500
    assert _buffer_len(randomness.SOURCE_LFDR) > 0


def test_rng12_one_provider_request_fills_many_swaps(tmp_path, monkeypatch):
    settings = _settings(tmp_path, key="")
    requests = []

    def opener(request, _timeout):
        requests.append(request)
        return _Response({"qrn": "00" * randomness.LFDR_BLOCK_BYTES, "length": randomness.LFDR_BLOCK_BYTES})

    monkeypatch.setattr(randomness, "_urlopen", opener)
    result = randomness.refill_now(settings, randomness.SOURCE_LFDR, target=1024, max_blocks=1)

    assert result["ok"] is True
    assert len(requests) == 1
    for _ in range(100):
        assert randomness.shuffle_many(
            [["a", "b"]], settings, local_factory=_forbidden_local
        ) == "lfdr"


def test_rng12_anu_quota_is_persisted_and_stops_requests(tmp_path, monkeypatch):
    settings = _settings(tmp_path, quota=2)
    requests = []

    def opener(request, _timeout):
        requests.append(request)
        return _Response({"data": [0] * randomness.ANU_BLOCK_BYTES})

    monkeypatch.setattr(randomness, "_urlopen", opener)
    first = randomness.refill_now(settings, randomness.SOURCE_ANU, target=4096, max_blocks=8)

    assert first["ok"] is True
    assert len(requests) == 2
    assert randomness.status(settings)["quota"]["used"] == 2
    assert randomness.status(settings)["quota"]["remaining"] == 0

    second = randomness.refill_now(settings, randomness.SOURCE_ANU, target=4096, max_blocks=1)
    assert second["ok"] is False
    assert second["category"] in ("quota", "cooldown")
    assert len(requests) == 2

    # The counter is on disk, not only in process memory.
    randomness._QUOTA_CACHE.clear()
    persisted = randomness.status(settings)["quota"]
    assert persisted["used"] == 2
    assert persisted["remaining"] == 0
    assert persisted["persisted"] is True


def test_rng12_refill_appends_to_a_partially_used_buffer(tmp_path, monkeypatch):
    settings = _settings(tmp_path, key="")
    _prime(settings, randomness.SOURCE_LFDR, b"\x01\x02\x03")
    monkeypatch.setattr(
        randomness,
        "_urlopen",
        lambda *_a, **_k: _Response(
            {"qrn": "00" * randomness.LFDR_BLOCK_BYTES, "length": randomness.LFDR_BLOCK_BYTES}
        ),
    )
    result = randomness.refill_now(settings, randomness.SOURCE_LFDR, target=1024, max_blocks=1)

    assert result["ok"] is True
    with randomness._LOCK:
        assert bytes(randomness._BUFFERS[randomness.SOURCE_LFDR].data[:3]) == b"\x01\x02\x03"
        assert len(randomness._BUFFERS[randomness.SOURCE_LFDR].data) > 3


def test_rng12_ten_thousand_tracks_use_anu_when_quota_allows(tmp_path, monkeypatch):
    settings = _settings(tmp_path, quota=100)
    needed = randomness.needed_bytes_for_tracks(10000)
    # Regression for the old 8-block (8192-byte) refill cap.
    assert needed > 8192
    counters = {"anu": 0, "lfdr": 0}

    def opener(request, _timeout):
        if "anu.test" in request.full_url:
            counters["anu"] += 1
            return _Response({"data": [0] * randomness.ANU_BLOCK_BYTES})
        counters["lfdr"] += 1
        return _Response(
            {
                "qrn": "00" * randomness.LFDR_BLOCK_BYTES,
                "length": randomness.LFDR_BLOCK_BYTES,
            }
        )

    monkeypatch.setattr(randomness, "_urlopen", opener)
    filled = randomness.refill_now(settings, randomness.SOURCE_ANU, target=needed)

    assert filled["ok"] is True
    with randomness._LOCK:
        assert len(randomness._BUFFERS[randomness.SOURCE_ANU].data) >= needed
    assert counters["anu"] >= (needed + randomness.ANU_BLOCK_BYTES - 1) // randomness.ANU_BLOCK_BYTES
    assert counters["lfdr"] == 0

    values = list(range(10000))
    source = randomness.shuffle(values, settings, local_factory=_forbidden_local)

    assert source == "anu"
    assert sorted(values) == list(range(10000))
    assert len(set(values)) == 10000


def test_rng12_ten_thousand_tracks_fall_to_lfdr_when_anu_quota_is_small(
    tmp_path, monkeypatch
):
    settings = _settings(tmp_path, quota=1)
    needed = randomness.needed_bytes_for_tracks(10000)

    def opener(request, _timeout):
        if "anu.test" in request.full_url:
            return _Response({"data": [0] * randomness.ANU_BLOCK_BYTES})
        return _Response(
            {
                "qrn": "00" * randomness.LFDR_BLOCK_BYTES,
                "length": randomness.LFDR_BLOCK_BYTES,
            }
        )

    monkeypatch.setattr(randomness, "_urlopen", opener)
    anu = randomness.refill_now(settings, randomness.SOURCE_ANU, target=needed)
    assert anu["ok"] is True  # one block was obtained
    assert anu["category"] == "quota"
    with randomness._LOCK:
        anu_bytes = len(randomness._BUFFERS[randomness.SOURCE_ANU].data)
    assert 0 < anu_bytes <= randomness.ANU_BLOCK_BYTES

    lfdr = randomness.refill_now(settings, randomness.SOURCE_LFDR, target=needed)
    assert lfdr["ok"] is True
    with randomness._LOCK:
        assert len(randomness._BUFFERS[randomness.SOURCE_LFDR].data) >= needed

    values = list(range(10000))
    source = randomness.shuffle(values, settings, local_factory=_forbidden_local)

    assert source == "lfdr"
    assert sorted(values) == list(range(10000))
    assert len(set(values)) == 10000


@pytest.mark.parametrize("count", [13000, 17000, 25000])
def test_rng02r_large_pass_uses_anu_beyond_old_cap(tmp_path, monkeypatch, count):
    settings = _settings(tmp_path, quota=100000)
    needed = randomness.needed_bytes_for_tracks(count)
    assert needed > 30000
    if count >= 17000:
        assert needed > 32768  # beyond the old fixed buffer cap
    counters = {"anu": 0, "lfdr": 0}

    def opener(request, _timeout):
        if "anu.test" in request.full_url:
            counters["anu"] += 1
            return _Response({"data": [0] * randomness.ANU_BLOCK_BYTES})
        counters["lfdr"] += 1
        return _Response(
            {
                "qrn": "00" * randomness.LFDR_BLOCK_BYTES,
                "length": randomness.LFDR_BLOCK_BYTES,
            }
        )

    monkeypatch.setattr(randomness, "_urlopen", opener)
    filled = randomness.refill_now(settings, randomness.SOURCE_ANU, target=needed)

    assert filled["ok"] is True
    with randomness._LOCK:
        assert len(randomness._BUFFERS[randomness.SOURCE_ANU].data) >= needed
    assert counters["anu"] >= (needed + randomness.ANU_BLOCK_BYTES - 1) // randomness.ANU_BLOCK_BYTES
    assert counters["lfdr"] == 0

    values = list(range(count))
    source = randomness.shuffle(values, settings, local_factory=_forbidden_local)

    assert source == "anu"
    assert sorted(values) == list(range(count))
    assert len(set(values)) == count


@pytest.mark.parametrize("count", [10000, 17000])
def test_rng06_cold_warmup_fills_lfdr_before_first_shuffle(
    tmp_path, monkeypatch, count
):
    settings = _settings(tmp_path, quota=1)
    needed = randomness.needed_bytes_for_tracks(count)
    counters = {"anu": 0, "lfdr": 0}

    def opener(request, _timeout):
        if "anu.test" in request.full_url:
            counters["anu"] += 1
            return _Response({"data": [0] * randomness.ANU_BLOCK_BYTES})
        counters["lfdr"] += 1
        return _Response(
            {
                "qrn": "00" * randomness.LFDR_BLOCK_BYTES,
                "length": randomness.LFDR_BLOCK_BYTES,
            }
        )

    monkeypatch.setattr(randomness, "_urlopen", opener)
    assert _buffer_len(randomness.SOURCE_LFDR) == 0

    randomness.warmup(settings, needed)

    assert counters["anu"] == 1  # the single ANU quota request was spent
    assert _buffer_len(randomness.SOURCE_ANU) > 0
    with randomness._LOCK:
        assert len(randomness._BUFFERS[randomness.SOURCE_LFDR].data) >= needed

    values = list(range(count))
    source = randomness.shuffle(values, settings, local_factory=_forbidden_local)

    assert source == "lfdr"  # never an avoidable local fallback
    assert sorted(values) == list(range(count))
    assert len(set(values)) == count


def test_rev06r_post_startup_playlist_prefetch_triggers(env, admin, monkeypatch):
    _use_provider(env, monkeypatch)
    calls: list[int] = []
    monkeypatch.setattr(
        randomness, "prefetch", lambda _settings, target: calls.append(int(target))
    )

    tracks = [_upload(env, f"pref-trigger-{i}") for i in range(3)]
    playlist = make_playlist(
        env.client,
        "Prefetch triggers",
        [track["id"] for track in tracks],
        shuffle=True,
    )

    expected = randomness.needed_bytes_for_tracks(3)
    assert calls and calls[-1] == expected  # tracks added after startup

    before = len(calls)
    played = env.client.post(
        f"/api/admin/playlists/{playlist['id']}/play", json={"mode": "now", "state_revision": live_revision(env.client)}
    )
    assert played.status_code == 200, played.text
    assert len(calls) > before  # playlist selected/started

    before = len(calls)
    assert env.client.post("/api/admin/station/start").status_code == 200
    assert len(calls) > before  # station desired becomes playing

    before = len(calls)
    settings_response = env.client.put(
        "/api/admin/settings", json={"desired_state": "playing"}
    )
    assert settings_response.status_code == 200, settings_response.text
    assert len(calls) > before


def test_rev06r_slow_lfdr_warmup_records_explicit_time_budget(tmp_path, monkeypatch):
    settings = _settings(tmp_path, key="", lfdr_url=LFDR_URL)
    needed = randomness.needed_bytes_for_tracks(17000)
    clock = {"now": 0.0}
    monkeypatch.setattr(
        randomness,
        "time",
        SimpleNamespace(monotonic=lambda: clock["now"]),
    )

    def slow_lfdr(_url, length):
        clock["now"] += 1.0
        return bytes(length)

    monkeypatch.setattr(randomness, "_fetch_lfdr", slow_lfdr)
    result = randomness.warmup(settings, needed, include_anu=False)

    lfdr = result["lfdr"]
    assert lfdr["category"] == "time_budget"
    assert lfdr["available"] < needed
    status = randomness.status(settings)
    assert status["sources"]["lfdr"]["last_warmup"] == "warmup_time_budget"
    assert status["last_warmup"]["category"] == "warmup_time_budget"

    values = list(range(17000))
    source = randomness.shuffle(values, settings, local_factory=lambda: _ZeroRandom())

    assert source == "local"
    status = randomness.status(settings)
    assert status["last_used"]["source"] == "local"
    assert status["sources"]["lfdr"]["last_fallback"] == "buffer_empty"
    assert status["sources"]["lfdr"]["last_warmup"] == "warmup_time_budget"
    assert status["last_warmup"]["category"] == "warmup_time_budget"


def test_rev06r_full_warmup_clears_only_its_own_error(tmp_path, monkeypatch):
    settings = _settings(tmp_path, key="", lfdr_url=LFDR_URL)
    needed = randomness.needed_bytes_for_tracks(17000)
    clock = {"now": 0.0}
    monkeypatch.setattr(
        randomness,
        "time",
        SimpleNamespace(monotonic=lambda: clock["now"]),
    )

    def slow_lfdr(_url, length):
        clock["now"] += 1.0
        return bytes(length)

    monkeypatch.setattr(randomness, "_fetch_lfdr", slow_lfdr)
    randomness.warmup(settings, needed, include_anu=False)

    status = randomness.status(settings)
    assert status["sources"]["lfdr"]["last_warmup"] == "warmup_time_budget"
    assert status["last_error"]["category"] == "warmup_time_budget"

    monkeypatch.setattr(
        randomness, "_fetch_lfdr", lambda _url, length: bytes(length)
    )
    randomness.warmup(settings, needed, include_anu=False)

    status = randomness.status(settings)
    assert status["sources"]["lfdr"]["last_warmup"] is None
    assert status["sources"]["lfdr"]["last_fallback"] is None
    assert status["last_warmup"]["category"] is None
    assert status["last_error"]["category"] is None

    # An unrelated provider error must survive a full warmup of another source.
    randomness._record_source_error(randomness.SOURCE_ANU, "auth")
    assert randomness.status(settings)["last_error"]["category"] == "auth"

    randomness.warmup(settings, needed, include_anu=False)

    status = randomness.status(settings)
    assert status["last_error"]["category"] == "auth"
    assert status["sources"]["anu"]["last_error"] == "auth"
    assert status["sources"]["lfdr"]["last_warmup"] is None


def test_rev06r_post_startup_17k_shuffle_uses_quantum(env, admin, monkeypatch):
    count = 17000
    needed = randomness.needed_bytes_for_tracks(count)
    settings = dataclasses.replace(
        env.app.state.settings,
        anu_api_key="anu-key",
        anu_api_url=ANU_URL,
        lfdr_api_url=LFDR_URL,
    )
    env.app.state.settings = settings
    env.app.state.station.settings = settings
    env.app.state.scheduler.settings = settings
    randomness.activate_anu_key(settings, "anu-key")

    def opener(request, _timeout):
        if "anu.test" in request.full_url:
            return _Response({"data": [0] * randomness.ANU_BLOCK_BYTES})
        return _Response(
            {
                "qrn": "00" * randomness.LFDR_BLOCK_BYTES,
                "length": randomness.LFDR_BLOCK_BYTES,
            }
        )

    monkeypatch.setattr(randomness, "_urlopen", opener)
    monkeypatch.setattr(randomness, "_schedule_refill", lambda *_a, **_k: None)

    def synchronous_prefetch(cfg, target):
        randomness.refill_now(cfg, randomness.SOURCE_ANU, target)
        randomness.refill_now(cfg, randomness.SOURCE_LFDR, target)

    monkeypatch.setattr(randomness, "prefetch", synchronous_prefetch)

    playlist = make_playlist(env.client, "Post-startup 17k", [], shuffle=True)

    conn = db.open_db(env.settings)
    try:
        stamp = "2026-11-30T00:00:00+00:00"
        conn.executemany(
            "INSERT INTO tracks(id, sha256, path, title, created_at, updated_at, "
            "pending_delete) VALUES(?, ?, ?, ?, ?, ?, 0)",
            [
                (
                    f"bulk-{index}",
                    f"sha-{index}",
                    str(env.settings.music_dir / f"bulk-{index}.mp3"),
                    f"Bulk {index}",
                    stamp,
                    stamp,
                )
                for index in range(count)
            ],
        )
        conn.executemany(
            "INSERT INTO playlist_tracks(playlist_id, track_id, position) "
            "VALUES(?, ?, ?)",
            [(playlist["id"], f"bulk-{index}", index) for index in range(count)],
        )
        conn.commit()
    finally:
        conn.close()

    patched = env.client.patch(
        f"/api/admin/playlists/{playlist['id']}", json={"shuffle": True, "state_revision": live_revision(env.client)}
    )
    assert patched.status_code == 200, patched.text
    with randomness._LOCK:
        assert len(randomness._BUFFERS[randomness.SOURCE_ANU].data) >= needed
        assert len(randomness._BUFFERS[randomness.SOURCE_LFDR].data) >= needed

    class Forbidden:
        def __init__(self, *_args, **_kwargs):
            pass

        def randbytes(self, _length):
            raise AssertionError("17k shuffle fell back to local")

        def shuffle(self, _values):
            raise AssertionError("17k shuffle fell back to local")

        def choice(self, _values):
            raise AssertionError("17k shuffle fell back to local")

        def randrange(self, *_args, **_kwargs):
            raise AssertionError("17k shuffle fell back to local")

    monkeypatch.setattr(queue_engine.random, "SystemRandom", Forbidden)
    played = env.client.post(
        f"/api/admin/playlists/{playlist['id']}/play", json={"mode": "now", "state_revision": live_revision(env.client)}
    )

    assert played.status_code == 200, played.text
    assert randomness._LAST_USED["source"] in ("anu", "lfdr")
    assert randomness._LAST_USED["source"] != "local"


def test_rng_quota_concurrent_persist_never_lags_memory(tmp_path):
    settings = _settings(tmp_path, quota=10000)
    total = {"count": 0}
    total_lock = threading.Lock()
    barrier = threading.Barrier(8)

    def worker():
        barrier.wait()
        for _ in range(50):
            assert randomness._reserve_anu_request(settings) is True
            with total_lock:
                total["count"] += 1

    threads = [threading.Thread(target=worker) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert total["count"] == 400
    path = randomness._quota_path(settings)
    bucket = randomness._quota_bucket("anu-key")
    with randomness._LOCK:
        memory_used = int(randomness._QUOTA_CACHE[str(path)]["buckets"][bucket])
    persisted = json.loads(path.read_text(encoding="utf-8"))
    assert memory_used == 400
    assert int(persisted["buckets"][bucket]) >= memory_used
    assert "anu-key" not in path.read_text(encoding="utf-8")


# ---------------------------------------------------------------------------
# RNG11 / RNG13: recovery, key reset, independent buffers, secret safety
# ---------------------------------------------------------------------------


def test_rng11_priority_recovers_on_the_next_operation(tmp_path, monkeypatch):
    settings = _settings(tmp_path)

    def auth_failure(_request, _timeout):
        raise HTTPError(ANU_URL, 401, "unauthorized", {}, None)

    monkeypatch.setattr(randomness, "_urlopen", auth_failure)
    assert randomness.refill_now(settings, randomness.SOURCE_ANU, max_blocks=1)["category"] == "auth"

    def lfdr_ok(_request, _timeout):
        return _Response({"qrn": "00" * randomness.LFDR_BLOCK_BYTES, "length": randomness.LFDR_BLOCK_BYTES})

    monkeypatch.setattr(randomness, "_urlopen", lfdr_ok)
    assert randomness.refill_now(settings, randomness.SOURCE_LFDR, target=1024, max_blocks=1)["ok"]
    assert randomness.shuffle([1, 2, 3], settings, local_factory=_forbidden_local) == "lfdr"

    def anu_ok(_request, _timeout):
        return _Response({"data": [0] * randomness.ANU_BLOCK_BYTES})

    monkeypatch.setattr(randomness, "_urlopen", anu_ok)
    check = randomness.validate_anu_key(settings, "fresh-key")
    assert check["ok"] is True
    fresh = SimpleNamespace(**{**vars(settings), "anu_api_key": "fresh-key"})
    randomness.activate_anu_key(fresh, "fresh-key")

    assert randomness.shuffle([1, 2, 3], fresh, local_factory=_forbidden_local) == "anu"


@pytest.mark.parametrize(
    ("failure", "category"),
    [
        (HTTPError(ANU_URL, 401, "unauthorized", {}, None), "auth"),
        (HTTPError(ANU_URL, 403, "forbidden", {}, None), "auth"),
        (
            HTTPError(ANU_URL, 429, "rate limited", {"Retry-After": "5"}, None),
            "rate_limited",
        ),
        (TimeoutError("slow"), "timeout"),
        (OSError("network down"), "network"),
        (_Response(body=b"not-json"), "invalid_response"),
        (_Response({"data": [0] * 10}), "invalid_response"),
    ],
)
def test_rng01_failed_candidate_check_does_not_poison_saved_source(
    tmp_path, monkeypatch, failure, category
):
    settings = _settings(tmp_path, key="working-key")
    _prime(settings, randomness.SOURCE_ANU, bytes(256))
    with randomness._LOCK:
        buffer = randomness._BUFFERS[randomness.SOURCE_ANU]
        buffer.retry_at = 0.0
        buffer.last_error = None
        buffer.last_error_at = None
        buffer.last_success_at = "2026-11-30T00:00:00+00:00"
        buffer.consecutive_failures = 0

    before = randomness.status(settings)["sources"]["anu"]
    assert before["state"] == "connected"

    def rejected(_request, _timeout):
        if isinstance(failure, BaseException):
            raise failure
        return failure

    monkeypatch.setattr(randomness, "_urlopen", rejected)
    result = randomness.validate_anu_key(settings, "bad-candidate")

    assert result == {"ok": False, "category": category}
    after = randomness.status(settings)["sources"]["anu"]
    assert after["buffered_bytes"] == 256
    assert after["last_error"] is None
    assert after["last_success_at"] == before["last_success_at"]
    assert after["state"] == "connected"
    with randomness._LOCK:
        buffer = randomness._BUFFERS[randomness.SOURCE_ANU]
        assert buffer.retry_at == 0.0
        assert buffer.refill_active is False

    # The saved key's refill path still works immediately.
    def accepted(_request, _timeout):
        return _Response({"data": [0] * randomness.ANU_BLOCK_BYTES})

    monkeypatch.setattr(randomness, "_urlopen", accepted)
    refill = randomness.refill_now(
        settings, randomness.SOURCE_ANU, target=1024, max_blocks=1
    )
    assert refill["ok"] is True
    assert _buffer_len(randomness.SOURCE_ANU) > 256


def test_rng01_successful_replacement_promotes_candidate_buffer(tmp_path, monkeypatch):
    settings = _settings(tmp_path, key="old-key")
    _prime(settings, randomness.SOURCE_ANU, bytes(128))
    with randomness._LOCK:
        buffer = randomness._BUFFERS[randomness.SOURCE_ANU]
        buffer.retry_at = 0.0
        buffer.last_error = None
        buffer.last_success_at = "2026-11-30T00:00:00+00:00"

    monkeypatch.setattr(
        randomness,
        "_urlopen",
        lambda *_a, **_k: _Response({"data": [7] * randomness.ANU_BLOCK_BYTES}),
    )
    result = randomness.validate_anu_key(settings, "new-key")

    assert result["ok"] is True
    # A different candidate is pending only; the live saved buffer is intact.
    assert _buffer_len(randomness.SOURCE_ANU) == 128

    new_settings = SimpleNamespace(**{**vars(settings), "anu_api_key": "new-key"})
    randomness.activate_anu_key(new_settings, "new-key")

    assert _buffer_len(randomness.SOURCE_ANU) == randomness.ANU_BLOCK_BYTES
    with randomness._LOCK:
        assert bytes(randomness._BUFFERS[randomness.SOURCE_ANU].data) == bytes(
            [7] * randomness.ANU_BLOCK_BYTES
        )
    assert randomness.status(new_settings)["sources"]["anu"]["configured"] is True
    assert randomness.status(new_settings)["sources"]["anu"]["state"] == "connected"


def test_effective_anu_key_prefers_ui_state_over_environment(env):
    conn = db.open_db(env.settings)
    try:
        env_settings = dataclasses.replace(env.settings, anu_api_key="env-key")
        assert _effective_anu_key(conn, env_settings) == "env-key"

        db.set_setting(conn, randomness.ANU_KEY_SETTING, "")
        db.set_setting(conn, randomness.ANU_KEY_UI_SETTING, "1")
        conn.commit()
        assert _effective_anu_key(conn, env_settings) == ""

        db.set_setting(conn, randomness.ANU_KEY_SETTING, "ui-key")
        conn.commit()
        assert _effective_anu_key(conn, env_settings) == "ui-key"
    finally:
        conn.close()


def test_rng13_key_change_and_removal_clear_the_old_buffer(tmp_path):
    settings = _settings(tmp_path, key="key-a")
    _prime(settings, randomness.SOURCE_ANU, bytes(128))
    assert _buffer_len(randomness.SOURCE_ANU) == 128

    new_settings = SimpleNamespace(**{**vars(settings), "anu_api_key": "key-b"})
    randomness.activate_anu_key(new_settings, "key-b")
    assert _buffer_len(randomness.SOURCE_ANU) == 0
    assert randomness.status(new_settings)["sources"]["anu"]["configured"] is True
    assert randomness.status(new_settings)["sources"]["anu"]["state"] == "unknown"

    randomness.deactivate_anu_key()
    assert _buffer_len(randomness.SOURCE_ANU) == 0
    removed = SimpleNamespace(**{**vars(settings), "anu_api_key": ""})
    assert randomness.status(removed)["sources"]["anu"]["state"] == "not_configured"


def test_rng13_buffers_are_independent(tmp_path):
    settings = _settings(tmp_path)
    _prime(settings, randomness.SOURCE_ANU, bytes([2, 1]))
    _prime(settings, randomness.SOURCE_LFDR, bytes([0, 0]))

    values = ["a", "b", "c"]
    assert randomness.shuffle(values, settings, local_factory=_forbidden_local) == "anu"
    assert values == ["a", "b", "c"]
    assert _buffer_len(randomness.SOURCE_LFDR) == 2


def test_rng13_status_and_logs_never_expose_the_key(tmp_path, caplog):
    settings = _settings(tmp_path, key="super-secret-key")
    _prime(settings, randomness.SOURCE_ANU, bytes([2, 1]))
    with caplog.at_level(logging.DEBUG):
        randomness.shuffle(["a", "b", "c"], settings, local_factory=_forbidden_local)
        payload = json.dumps(randomness.status(settings))

    assert "super-secret-key" not in payload
    assert "super-secret-key" not in caplog.text


# ---------------------------------------------------------------------------
# RNG09: real queue/API shuffle paths
# ---------------------------------------------------------------------------


def test_rng09_starting_a_shuffle_playlist_uses_the_provider(env, admin, monkeypatch):
    tracks = [_upload(env, f"qp-start-{i}") for i in range(4)]
    playlist = make_playlist(
        env.client,
        "Quantum start",
        [track["id"] for track in tracks],
        shuffle=True,
        repeat_mode="all",
    )
    _use_provider(env, monkeypatch)
    _prime(env.app.state.settings, randomness.SOURCE_LFDR, bytes(256))
    _forbid_queue_local(monkeypatch)

    _play_playlist(env, playlist["id"])

    items = env.client.get("/api/admin/queue").json()["items"]
    assert items
    assert {item["track"]["id"] for item in items} <= {track["id"] for track in tracks}
    assert _buffer_len(randomness.SOURCE_LFDR) < 256


def test_rng09_toggling_shuffle_uses_the_provider(env, admin, monkeypatch):
    tracks = [_upload(env, f"qp-toggle-{i}") for i in range(5)]
    playlist = make_playlist(
        env.client,
        "Quantum toggle",
        [track["id"] for track in tracks],
        shuffle=False,
        repeat_mode="all",
    )
    _use_provider(env, monkeypatch)
    _play_playlist(env, playlist["id"])

    _prime(env.app.state.settings, randomness.SOURCE_LFDR, bytes(256))
    _forbid_queue_local(monkeypatch)
    response = env.client.patch(
        f"/api/admin/playlists/{playlist['id']}", json={"shuffle": True, "state_revision": live_revision(env.client)}
    )

    assert response.status_code == 200, response.text
    assert response.json()["application"] == "applied"
    assert _buffer_len(randomness.SOURCE_LFDR) < 256


def test_rng09_one_time_queue_shuffle_uses_the_provider(env, admin, monkeypatch):
    tracks = [_upload(env, f"qp-queue-{i}") for i in range(6)]
    playlist = make_playlist(
        env.client, "Quantum queue", [track["id"] for track in tracks], repeat_mode="all"
    )
    _use_provider(env, monkeypatch)
    _play_playlist(env, playlist["id"])
    before = env.client.get("/api/admin/queue").json()["items"]
    assert len(before) >= 3

    _prime(env.app.state.settings, randomness.SOURCE_LFDR, bytes(256))
    _forbid_queue_local(monkeypatch)
    response = env.client.post("/api/admin/queue/shuffle")

    assert response.status_code == 200, response.text
    assert response.json()["shuffled"] == len(before)
    assert _buffer_len(randomness.SOURCE_LFDR) < 256


def test_rng09_initial_repeat_one_with_shuffle_uses_the_provider(env, admin, monkeypatch):
    tracks = [_upload(env, f"qp-one-{i}") for i in range(3)]
    playlist = make_playlist(
        env.client, "Quantum one", [track["id"] for track in tracks], shuffle=True
    )
    _use_provider(env, monkeypatch)
    # Start the station without a confirmed current track so Repeat One must
    # choose its initial target through Shuffle.
    _play_playlist(env, playlist["id"])
    _prime(env.app.state.settings, randomness.SOURCE_LFDR, bytes([0, 0]))
    _forbid_queue_local(monkeypatch)

    response = env.client.patch(
        f"/api/admin/playlists/{playlist['id']}", json={"repeat_mode": "one", "state_revision": live_revision(env.client)}
    )

    assert response.status_code == 200, response.text
    conn = db.open_db(env.settings)
    try:
        state = db.get_json_setting(conn, f"_cycle:playlist:{playlist['id']}", {})
    finally:
        conn.close()
    shuffled = _fy([track["id"] for track in tracks], bytes([0, 0]))
    assert state.get("repeat_target_id") == shuffled[0]
    assert state.get("repeat_target_id") != tracks[0]["id"]


def test_rng09_rotation_selected_playlist_shuffle_uses_the_provider(env, admin, monkeypatch):
    tracks = [_upload(env, f"qp-rot-{i}") for i in range(3)]
    playlist = make_playlist(
        env.client,
        "Quantum rotation",
        [track["id"] for track in tracks],
        shuffle=True,
        repeat_mode="all",
    )
    response = env.client.put(
        "/api/admin/rotation",
        json={
            "mode": "sequential",
            "items": [{"playlist_id": playlist["id"], "position": 0}], "state_revision": live_revision(env.client)},
    )
    assert response.status_code == 200, response.text
    conn = db.open_db(env.settings)
    try:
        db.set_setting(conn, "playback_mode", "auto")
        conn.commit()
    finally:
        conn.close()

    _use_provider(env, monkeypatch)
    _prime(env.app.state.settings, randomness.SOURCE_LFDR, bytes(256))
    _forbid_queue_local(monkeypatch)
    env.app.state.scheduler.tick()

    items = env.client.get("/api/admin/queue").json()["items"]
    assert items
    assert all(item["source"]["playlist_id"] == playlist["id"] for item in items)
    assert _buffer_len(randomness.SOURCE_LFDR) < 256


def test_rng09_shuffle_off_and_reads_do_not_consume_entropy(env, admin, monkeypatch):
    tracks = [_upload(env, f"qp-off-{i}") for i in range(5)]
    playlist = make_playlist(
        env.client,
        "Quantum off",
        [track["id"] for track in tracks],
        shuffle=False,
        repeat_mode="all",
    )
    _use_provider(env, monkeypatch)
    _prime(env.app.state.settings, randomness.SOURCE_LFDR, bytes(64))
    _forbid_queue_local(monkeypatch)

    _play_playlist(env, playlist["id"])
    assert env.client.get("/api/admin/queue").status_code == 200
    assert env.client.get("/api/admin/station/state").status_code == 200
    assert _buffer_len(randomness.SOURCE_LFDR) == 64


def test_rng09_ensure_queue_never_performs_provider_io(env, admin, monkeypatch):
    tracks = [_upload(env, f"qp-lock-{i}") for i in range(3)]
    playlist = make_playlist(
        env.client,
        "Quantum locked",
        [track["id"] for track in tracks],
        shuffle=True,
        repeat_mode="all",
    )
    _use_provider(env, monkeypatch)
    _prime(env.app.state.settings, randomness.SOURCE_LFDR, bytes(64))
    monkeypatch.setattr(
        randomness,
        "_urlopen",
        lambda *_a, **_k: (_ for _ in ()).throw(
            AssertionError("provider I/O happened inside the queue lock")
        ),
    )
    conn = db.open_db(env.settings)
    try:
        db.set_setting(conn, "selected_playlist_id", playlist["id"])
        db.set_setting(conn, "playback_mode", "playlist")
        conn.commit()
        queue_engine.ensure_queue(conn, env.app.state.settings, env.clock.now())
        assert queue_engine.future_positions(conn)
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# ANU settings API: status, check, replace, delete
# ---------------------------------------------------------------------------


def _set_anu_endpoint(env, *, key: str = "") -> None:
    env.app.state.settings = dataclasses.replace(
        env.app.state.settings, anu_api_key=key, anu_api_url=ANU_URL
    )
    env.app.state.station.settings = env.app.state.settings
    env.app.state.scheduler.settings = env.app.state.settings
    # Runtime configuration only changes through the authorised path, exactly
    # like the settings API does after saving/deleting a key.
    if key:
        randomness.activate_anu_key(env.app.state.settings, key)
    else:
        randomness.deactivate_anu_key()


def _persist_key(env, key: str) -> None:
    conn = db.open_db(env.settings)
    try:
        db.set_setting(conn, randomness.ANU_KEY_SETTING, key)
        db.set_setting(conn, randomness.ANU_KEY_UI_SETTING, "1")
        conn.commit()
    finally:
        conn.close()


def test_api_qrng_status_never_exposes_the_anu_key(env, admin):
    _set_anu_endpoint(env, key="test-anu-secret")
    _persist_key(env, "test-anu-secret")

    response = env.client.get("/api/admin/settings/qrng")

    assert response.status_code == 200, response.text
    assert "test-anu-secret" not in response.text
    body = response.json()
    assert body["sources"]["anu"]["configured"] is True
    assert body["quota"]["limit"] >= 1


def test_api_anu_check_failure_does_not_replace_the_saved_key(env, admin, monkeypatch):
    _set_anu_endpoint(env, key="working-key")
    _persist_key(env, "working-key")

    def rejected(_request, _timeout):
        raise HTTPError(ANU_URL, 401, "unauthorized", {}, None)

    monkeypatch.setattr(randomness, "_urlopen", rejected)
    response = env.client.post(
        "/api/admin/settings/anu/check", json={"api_key": "candidate-key"}
    )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["ok"] is False
    assert body["category"] == "auth"
    assert body["retryable"] is False
    assert env.app.state.settings.anu_api_key == "working-key"
    conn = db.open_db(env.settings)
    try:
        assert db.get_setting(conn, randomness.ANU_KEY_SETTING) == "working-key"
    finally:
        conn.close()


def test_api_anu_successful_check_then_replace_keeps_checked_bytes(env, admin, monkeypatch):
    _set_anu_endpoint(env, key="")
    requests = []

    def accepted(request, _timeout):
        requests.append(request)
        return _Response({"data": [7] * randomness.ANU_BLOCK_BYTES})

    monkeypatch.setattr(randomness, "_urlopen", accepted)
    check = env.client.post(
        "/api/admin/settings/anu/check", json={"api_key": "new-key"}
    )
    assert check.status_code == 200, check.text
    assert check.json()["ok"] is True
    assert env.app.state.settings.anu_api_key == ""  # check never saves

    saved = env.client.put("/api/admin/settings/anu", json={"api_key": "new-key"})

    assert saved.status_code == 200, saved.text
    assert env.app.state.settings.anu_api_key == "new-key"
    assert len(requests) == 1  # the checked block was reused, not re-fetched
    assert _buffer_len(randomness.SOURCE_ANU) == randomness.ANU_BLOCK_BYTES
    assert "new-key" not in saved.text


def test_api_anu_invalid_save_keeps_the_previous_key(env, admin, monkeypatch):
    _set_anu_endpoint(env, key="working-key")
    _persist_key(env, "working-key")

    def rejected(_request, _timeout):
        raise HTTPError(ANU_URL, 403, "forbidden", {}, None)

    monkeypatch.setattr(randomness, "_urlopen", rejected)
    response = env.client.put(
        "/api/admin/settings/anu", json={"api_key": "broken-key"}
    )

    assert response.status_code == 422, response.text
    assert env.app.state.settings.anu_api_key == "working-key"


def test_api_anu_delete_clears_key_buffer_and_status(env, admin, monkeypatch):
    _set_anu_endpoint(env, key="delete-me")
    _persist_key(env, "delete-me")

    def accepted(_request, _timeout):
        return _Response({"data": [3] * randomness.ANU_BLOCK_BYTES})

    monkeypatch.setattr(randomness, "_urlopen", accepted)
    assert randomness.refill_now(env.app.state.settings, randomness.SOURCE_ANU, max_blocks=1)["ok"]
    assert _buffer_len(randomness.SOURCE_ANU) > 0

    response = env.client.delete("/api/admin/settings/anu")

    assert response.status_code == 200, response.text
    assert env.app.state.settings.anu_api_key == ""
    assert _buffer_len(randomness.SOURCE_ANU) == 0
    assert response.json()["status"]["sources"]["anu"]["configured"] is False
    conn = db.open_db(env.settings)
    try:
        assert db.get_setting(conn, randomness.ANU_KEY_SETTING) == ""
    finally:
        conn.close()


def test_api_anu_delete_disables_environment_fallback(env, admin, monkeypatch):
    _set_anu_endpoint(env, key="saved-key")
    _persist_key(env, "saved-key")

    response = env.client.delete("/api/admin/settings/anu")

    assert response.status_code == 200, response.text
    assert env.app.state.settings.anu_api_key == ""
    conn = db.open_db(env.settings)
    try:
        env_settings = dataclasses.replace(env.settings, anu_api_key="env-key")
        assert _effective_anu_key(conn, env_settings) == ""
    finally:
        conn.close()
    assert randomness.status(env.app.state.settings)["sources"]["anu"]["configured"] is False
