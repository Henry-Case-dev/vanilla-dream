"""VD-RADIO-CORRECTIVE-06: entropy ownership, per-connection quota, config races.

These tests use only controlled in-process providers: ``_fetch_anu`` is
monkeypatched and ``_urlopen`` is never called, so no real ANU quota is spent.
"""

from __future__ import annotations

import json
import threading
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from app import randomness

ANU_URL = "https://anu.test/q"
LFDR_URL = "https://lfdr.test/qrng_api/qrng"


@pytest.fixture(autouse=True)
def _clean_randomness(monkeypatch):
    randomness.reset_state()
    monkeypatch.setattr(randomness, "_schedule_refill", lambda *_a, **_k: None)
    yield
    randomness.reset_state()


def _settings(tmp_path, *, key: str = "anu-key", quota: int = 100):
    return SimpleNamespace(
        db_path=tmp_path / "app.db",
        anu_api_key=key,
        anu_api_url=ANU_URL,
        lfdr_api_url=LFDR_URL,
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


def _buffer(source: str):
    with randomness._LOCK:
        buf = randomness._BUFFERS[source]
        return bytes(buf.data), buf.key_digest, buf.provider_url, buf.configured


def _pending() -> dict:
    with randomness._LOCK:
        return dict(randomness._PENDING_CHECK)


def _quota_file(tmp_path):
    return tmp_path / randomness.QUOTA_FILE_NAME


def _month() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m")


# ---------------------------------------------------------------------------
# QRNG-01: a fetched block is owned by exactly one consumable store
# ---------------------------------------------------------------------------


def test_qrng01_saved_key_check_consumes_once_and_keeps_existing_bytes(
    tmp_path, monkeypatch
):
    settings = _settings(tmp_path, key="saved-key")
    _prime(settings, randomness.SOURCE_ANU, b"\x05" * 500)
    monkeypatch.setattr(
        randomness, "_fetch_anu", lambda *_a, **_k: b"\x07" * randomness.ANU_BLOCK_BYTES
    )

    result = randomness.validate_anu_key(settings, "saved-key")

    assert result == {"ok": True, "category": None, "cached": False}
    data, digest, url, configured = _buffer(randomness.SOURCE_ANU)
    assert configured is True
    assert digest == randomness._digest("saved-key")
    # The checked block is appended once; pre-existing buffered entropy stays.
    assert len(data) == 500 + randomness.ANU_BLOCK_BYTES
    assert data[:500] == b"\x05" * 500
    assert data.count(b"\x07") == randomness.ANU_BLOCK_BYTES
    # A saved-key check leaves no second copy in the hand-off slot.
    assert _pending()["data"] == b""

    # Re-saving the same key is idempotent for configuration and entropy.
    randomness.activate_anu_key(settings, "saved-key")
    data, digest, url, configured = _buffer(randomness.SOURCE_ANU)
    assert configured is True
    assert digest == randomness._digest("saved-key")
    assert len(data) == 500 + randomness.ANU_BLOCK_BYTES
    assert data[:500] == b"\x05" * 500
    assert data.count(b"\x07") == randomness.ANU_BLOCK_BYTES
    assert _pending()["data"] == b""


def test_qrng01_new_key_block_moves_from_pending_to_buffer_exactly_once(
    tmp_path, monkeypatch
):
    settings = _settings(tmp_path, key="old-key")
    _prime(settings, randomness.SOURCE_ANU, b"\x01" * 128)
    monkeypatch.setattr(
        randomness, "_fetch_anu", lambda *_a, **_k: b"\x09" * randomness.ANU_BLOCK_BYTES
    )

    assert randomness.validate_anu_key(settings, "new-key")["ok"] is True
    # A candidate check may hold entropy temporarily but must not touch the
    # live buffer of the previous connection.
    data, digest, _url, _configured = _buffer(randomness.SOURCE_ANU)
    assert data == b"\x01" * 128
    assert digest == randomness._digest("old-key")
    assert _pending()["data"] == b"\x09" * randomness.ANU_BLOCK_BYTES

    new_settings = SimpleNamespace(**{**vars(settings), "anu_api_key": "new-key"})
    randomness.activate_anu_key(new_settings, "new-key")

    data, digest, _url, _configured = _buffer(randomness.SOURCE_ANU)
    assert digest == randomness._digest("new-key")
    assert data == b"\x09" * randomness.ANU_BLOCK_BYTES
    assert _pending()["data"] == b""

    # The transfer already happened; a second save must not duplicate or clear.
    randomness.activate_anu_key(new_settings, "new-key")
    data, digest, _url, _configured = _buffer(randomness.SOURCE_ANU)
    assert data == b"\x09" * randomness.ANU_BLOCK_BYTES
    assert digest == randomness._digest("new-key")


def test_qrng01_pending_block_is_not_reused_after_activation(tmp_path, monkeypatch):
    settings = _settings(tmp_path, key="")
    monkeypatch.setattr(
        randomness, "_fetch_anu", lambda *_a, **_k: b"\x0a" * randomness.ANU_BLOCK_BYTES
    )

    assert randomness.validate_anu_key(settings, "fresh-key")["ok"] is True
    assert len(_pending()["data"]) == randomness.ANU_BLOCK_BYTES

    fresh = SimpleNamespace(**{**vars(settings), "anu_api_key": "fresh-key"})
    randomness.activate_anu_key(fresh, "fresh-key")
    assert _pending()["data"] == b""

    # Deactivate and re-activate without a fresh check: spent entropy never
    # comes back.
    randomness.deactivate_anu_key()
    randomness.activate_anu_key(fresh, "fresh-key")
    data, _digest_value, _url, _configured = _buffer(randomness.SOURCE_ANU)
    assert data == b""


# ---------------------------------------------------------------------------
# QRNG-02: quota is scoped to the provider connection
# ---------------------------------------------------------------------------


def test_qrng02_quota_is_per_connection_and_survives_restart(tmp_path):
    settings_a = _settings(tmp_path, key="key-a", quota=2)
    settings_b = _settings(tmp_path, key="key-b", quota=2)

    assert randomness._reserve_anu_request(settings_a) is True
    assert randomness._reserve_anu_request(settings_a) is True
    assert randomness._reserve_anu_request(settings_a) is False

    # A different key is not blocked by the previous connection's counter.
    assert randomness._reserve_anu_request(settings_b) is True
    assert randomness._reserve_anu_request(settings_b) is True
    assert randomness._reserve_anu_request(settings_b) is False

    assert randomness.status(settings_a)["quota"]["used"] == 2
    assert randomness.status(settings_a)["quota"]["remaining"] == 0
    assert randomness.status(settings_b)["quota"]["used"] == 2

    # Simulate a process restart: drop the in-process cache and re-read disk.
    with randomness._LOCK:
        randomness._QUOTA_CACHE.clear()
    assert randomness.status(settings_a)["quota"]["used"] == 2
    assert randomness.status(settings_b)["quota"]["used"] == 2

    # Re-saving the same key keeps the accumulated usage.
    randomness.activate_anu_key(settings_a, "key-a")
    assert randomness.status(settings_a)["quota"]["used"] == 2

    text = _quota_file(tmp_path).read_text(encoding="utf-8")
    assert "key-a" not in text and "key-b" not in text
    payload = json.loads(text)
    assert payload["version"] == randomness.QUOTA_VERSION
    assert payload["buckets"][randomness._quota_bucket("key-a")] == 2
    assert payload["buckets"][randomness._quota_bucket("key-b")] == 2


def test_qrng02_legacy_counter_is_migrated_to_the_current_connection(tmp_path):
    legacy = {"month": _month(), "used": 5}
    _quota_file(tmp_path).write_text(json.dumps(legacy), encoding="utf-8")

    settings_a = _settings(tmp_path, key="key-a", quota=10)
    assert randomness.status(settings_a)["quota"]["used"] == 5
    assert randomness.status(settings_a)["quota"]["remaining"] == 5

    payload = json.loads(_quota_file(tmp_path).read_text(encoding="utf-8"))
    assert payload["version"] == randomness.QUOTA_VERSION
    assert payload["buckets"][randomness._quota_bucket("key-a")] == 5
    assert "key-a" not in json.dumps(payload)

    # Another connection starts with its own, empty scope.
    settings_b = _settings(tmp_path, key="key-b", quota=10)
    assert randomness.status(settings_b)["quota"]["used"] == 0


def test_qrng02_legacy_counter_without_key_never_blocks_a_new_key(tmp_path):
    legacy = {"month": _month(), "used": 5}
    _quota_file(tmp_path).write_text(json.dumps(legacy), encoding="utf-8")

    unconfigured = _settings(tmp_path, key="", quota=5)
    # Without a configured key the usage lives in the legacy bucket only.
    assert randomness.status(unconfigured)["quota"]["used"] == 5

    payload = json.loads(_quota_file(tmp_path).read_text(encoding="utf-8"))
    assert payload["buckets"][randomness.LEGACY_QUOTA_BUCKET] == 5

    fresh = _settings(tmp_path, key="fresh-key", quota=5)
    assert randomness.status(fresh)["quota"]["used"] == 0
    assert randomness._reserve_anu_request(fresh) is True
    assert randomness.status(fresh)["quota"]["used"] == 1


def test_qrng02_candidate_check_spends_only_the_candidate_bucket(
    tmp_path, monkeypatch
):
    settings = _settings(tmp_path, key="key-a", quota=1)
    monkeypatch.setattr(
        randomness,
        "_fetch_anu",
        lambda *_a, **_k: b"\x00" * randomness.ANU_BLOCK_BYTES,
    )

    assert randomness.validate_anu_key(settings, "key-b")["ok"] is True
    # The saved connection's budget is untouched by a candidate check.
    assert randomness.status(settings)["quota"]["used"] == 0

    settings_b = SimpleNamespace(**{**vars(settings), "anu_api_key": "key-b"})
    assert randomness.status(settings_b)["quota"]["used"] == 1
    assert randomness._reserve_anu_request(settings_b) is False


def test_qrng02_exhausted_anu_quota_still_serves_shuffle_from_lfdr(
    tmp_path, monkeypatch
):
    settings = _settings(tmp_path, key="key-a", quota=1)
    _prime(settings, randomness.SOURCE_LFDR, bytes([255, 1, 0]))
    assert randomness._reserve_anu_request(settings) is True
    assert randomness._reserve_anu_request(settings) is False
    monkeypatch.setattr(
        randomness,
        "_fetch_anu",
        lambda *_a, **_k: (_ for _ in ()).throw(AssertionError("ANU must not be called")),
    )

    values = ["a", "b", "c"]
    source = randomness.shuffle(
        values, settings, local_factory=lambda: (_ for _ in ()).throw(AssertionError())
    )

    assert source == randomness.SOURCE_LFDR
    assert sorted(values) == ["a", "b", "c"]


# ---------------------------------------------------------------------------
# QRNG-03: stale snapshots and late responses never own the live buffer
# ---------------------------------------------------------------------------


def test_qrng03_stale_refill_never_restores_a_replaced_key(tmp_path, monkeypatch):
    old_settings = _settings(tmp_path, key="old-key")
    new_settings = SimpleNamespace(**{**vars(old_settings), "anu_api_key": "new-key"})
    randomness.activate_anu_key(new_settings, "new-key")

    calls: list[tuple] = []

    def fetch(*args):
        calls.append(args)
        return b"\x03" * randomness.ANU_BLOCK_BYTES

    monkeypatch.setattr(randomness, "_fetch_anu", fetch)

    result = randomness.refill_now(
        old_settings, randomness.SOURCE_ANU, target=1024, max_blocks=1
    )

    assert result["ok"] is False
    assert result["category"] == "stale"
    assert calls == []  # no quota spent for the obsolete connection
    data, digest, url, configured = _buffer(randomness.SOURCE_ANU)
    assert configured is True
    assert digest == randomness._digest("new-key")
    assert url == ANU_URL
    assert data == b""


def test_qrng03_disable_during_request_discards_late_bytes(tmp_path, monkeypatch):
    settings = _settings(tmp_path, key="live-key")
    randomness.activate_anu_key(settings, "live-key")

    def fetch(*_args):
        randomness.deactivate_anu_key()
        return b"\x02" * randomness.ANU_BLOCK_BYTES

    monkeypatch.setattr(randomness, "_fetch_anu", fetch)

    result = randomness.refill_now(
        settings, randomness.SOURCE_ANU, target=1024, max_blocks=1
    )

    assert result["ok"] is False
    assert result["category"] == "stale"
    data, digest, url, configured = _buffer(randomness.SOURCE_ANU)
    assert configured is True  # deactivation is an authoritative configuration
    assert digest == b""
    assert url == ""
    assert data == b""
    with randomness._LOCK:
        buf = randomness._BUFFERS[randomness.SOURCE_ANU]
        assert buf.last_error is None
        assert buf.retry_at == 0.0


def test_qrng03_late_failure_does_not_poison_the_new_connection(
    tmp_path, monkeypatch
):
    old_settings = _settings(tmp_path, key="old-key")
    randomness.activate_anu_key(old_settings, "old-key")
    new_settings = SimpleNamespace(**{**vars(old_settings), "anu_api_key": "new-key"})

    def fetch(*_args):
        randomness.activate_anu_key(new_settings, "new-key")
        raise OSError("provider down")

    monkeypatch.setattr(randomness, "_fetch_anu", fetch)

    result = randomness.refill_now(
        old_settings, randomness.SOURCE_ANU, target=1024, max_blocks=1
    )

    assert result["ok"] is False
    assert result["category"] == "network"
    with randomness._LOCK:
        buf = randomness._BUFFERS[randomness.SOURCE_ANU]
        assert buf.key_digest == randomness._digest("new-key")
        assert buf.last_error is None
        assert buf.last_error_at is None
        assert buf.consecutive_failures == 0
        assert buf.retry_at == 0.0
        assert buf.last_success_at is None
    assert randomness.status(new_settings)["sources"]["anu"]["state"] == "unknown"


def test_qrng03_many_stale_workers_cannot_revert_the_live_configuration(
    tmp_path, monkeypatch
):
    old_settings = _settings(tmp_path, key="old-key")
    new_settings = SimpleNamespace(**{**vars(old_settings), "anu_api_key": "new-key"})
    randomness.activate_anu_key(new_settings, "new-key")
    calls: list[tuple] = []

    def fetch(*args):
        calls.append(args)
        return b"\x04" * randomness.ANU_BLOCK_BYTES

    monkeypatch.setattr(randomness, "_fetch_anu", fetch)

    barrier = threading.Barrier(8)
    results: list[dict] = []

    def worker():
        barrier.wait()
        results.append(
            randomness.refill_now(
                old_settings, randomness.SOURCE_ANU, target=1024, max_blocks=2
            )
        )

    threads = [threading.Thread(target=worker) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert len(results) == 8
    assert all(result["category"] == "stale" for result in results)
    assert calls == []
    data, digest, url, _configured = _buffer(randomness.SOURCE_ANU)
    assert digest == randomness._digest("new-key")
    assert url == ANU_URL
    assert data == b""

    # The live configuration itself still refills normally.
    assert randomness.refill_now(
        new_settings, randomness.SOURCE_ANU, target=1024, max_blocks=1
    )["ok"] is True
    data, _digest_value, _url, _configured = _buffer(randomness.SOURCE_ANU)
    assert data == b"\x04" * randomness.ANU_BLOCK_BYTES


def test_qrng03_key_replacement_keeps_lfdr_buffer_independent(tmp_path, monkeypatch):
    settings = _settings(tmp_path, key="old-key")
    _prime(settings, randomness.SOURCE_LFDR, b"\x06" * 64)
    randomness.activate_anu_key(
        SimpleNamespace(**{**vars(settings), "anu_api_key": "new-key"}), "new-key"
    )

    data, digest, url, configured = _buffer(randomness.SOURCE_LFDR)
    assert configured is True
    assert data == b"\x06" * 64
    assert digest == b""
    assert url == LFDR_URL
