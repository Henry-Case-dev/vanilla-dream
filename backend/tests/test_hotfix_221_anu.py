"""HOTFIX-221: honest ANU status, quota period metadata and automatic recovery.

All provider calls are deterministic in-process fakes; no test reaches ANU or
consumes real provider quota.
"""

from __future__ import annotations

import base64
import io
import json
from dataclasses import replace
from datetime import datetime, timezone
from types import SimpleNamespace
from urllib.error import HTTPError

import pytest

from app import randomness
from app.platform import db as platform_db
from app.platform import qrng as qrng_module
from app.platform.crypto import key_digest, key_identifier
from app.platform.qrng import (
    QRNGService,
    RandomSourceError,
    SOURCE_ANU,
    SOURCE_LFDR,
    SOURCE_SYSTEM,
)
from tests.test_platform_support import (
    OWNER_PASSWORD,
    OWNER_USERNAME,
    create_station,
    login,
    platform_env,
    station_token,
)

ANU_URL = "https://anu.test/qrng"
LFDR_URL = "https://lfdr.test/qrng"
SOURCE_LOCAL = randomness.SOURCE_LOCAL
DEC_RESET = "2027-01-01T00:00:00+00:00"
DEC_START = "2026-12-01T00:00:00+00:00"
JAN_RESET = "2027-02-01T00:00:00+00:00"
JAN_START = "2027-01-01T00:00:00+00:00"


class Providers:
    def __init__(self) -> None:
        self.anu_calls: list[tuple[str, int]] = []
        self.lfdr_calls: list[int] = []
        self.anu_error: BaseException | None = None
        self.lfdr_error: BaseException | None = None
        self.counter = 0

    def anu(self, key: str, url: str, length: int) -> bytes:
        self.anu_calls.append((key, length))
        if self.anu_error is not None:
            raise self.anu_error
        self.counter += 1
        return bytes(((self.counter * 7 + i) % 256) for i in range(length))

    def lfdr(self, url: str, length: int) -> bytes:
        self.lfdr_calls.append(length)
        if self.lfdr_error is not None:
            raise self.lfdr_error
        return b"\x2a" * length


class Response:
    def __init__(
        self,
        payload: dict | bytes,
        *,
        status: int = 200,
        headers: dict | None = None,
    ) -> None:
        if isinstance(payload, (bytes, bytearray)):
            self._body = bytes(payload)
        else:
            self._body = json.dumps(payload).encode("utf-8")
        self.status = status
        self.headers = headers or {}

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def read(self, limit: int = -1) -> bytes:
        if limit is None or limit < 0:
            data, self._body = self._body, b""
            return data
        data, self._body = self._body[:limit], self._body[limit:]
        return data

    def getcode(self) -> int:
        return self.status


class Opener:
    def __init__(self, handler) -> None:
        self.handler = handler
        self.requests = []

    def open(self, request, timeout=None):  # noqa: ANN001
        self.requests.append(request)
        return self.handler(request)


def _install_service(env, *, quota: int = 100, providers: Providers | None = None):
    settings = replace(
        env.settings,
        anu_api_url=ANU_URL,
        lfdr_api_url=LFDR_URL,
        anu_monthly_quota=quota,
    )
    env.settings = settings
    env.app.state.settings = settings
    providers = providers or Providers()
    service = QRNGService(
        settings,
        env.clock,
        fetch_anu=providers.anu,
        fetch_lfdr=providers.lfdr,
    )
    env.app.state.qrng = service
    return service, providers


def _set_global_key(env, service: QRNGService, key: str) -> None:
    conn = platform_db.open_db(env.settings)
    try:
        service.set_global_key(key, conn)
    finally:
        conn.close()


def _http_error(status: int, body: bytes = b"", headers: dict | None = None):
    return HTTPError(ANU_URL, status, "provider error", headers or {}, io.BytesIO(body))


# ---------------------------------------------------------------------------
# Provider response classification
# ---------------------------------------------------------------------------


def test_platform_429_limit_exceeded_is_quota_exhausted_not_rate_limited(
    tmp_path, monkeypatch
):
    def handler(_request):
        raise _http_error(
            429,
            b'{"message":"Limit Exceeded"}',
            {"Retry-After": "900"},
        )

    opener = Opener(handler)
    monkeypatch.setattr(qrng_module, "_default_opener", lambda: opener)

    with platform_env(tmp_path) as env:
        settings = replace(
            env.settings,
            anu_api_url=ANU_URL,
            lfdr_api_url="",
            anu_monthly_quota=100,
        )
        env.settings = settings
        env.app.state.settings = settings
        service = QRNGService(settings, env.clock)
        env.app.state.qrng = service
        _set_global_key(env, service, "anu-limit-key")

        # Provider reports monthly Limit Exceeded; fallback completes locally.
        result = service.read_bytes(4)
        assert result["source"] == SOURCE_SYSTEM
        assert len(opener.requests) == 1
        status = service.status(None, platform_db.open_db(settings))
        assert status["configured"] is True
        assert status["has_key"] is True
        assert "anu-limit-key" not in json.dumps(status)
        assert status["key_status"] == "unknown"  # configured, never validated
        assert status["availability"] == "quota_exhausted"
        assert status["source_availability"] == "quota_exhausted"
        assert status["state"] == "quota_exhausted"
        assert status["last_error"] == "quota_exhausted"
        assert status["sources"][SOURCE_ANU]["availability"] == "quota_exhausted"
        assert status["sources"][SOURCE_ANU]["last_error"] == "quota_exhausted"
        assert status["sources"][SOURCE_ANU]["label"] == "ANU Quantum Numbers"
        assert status["sources"][SOURCE_LFDR]["availability"] == "not_configured"
        assert status["sources"][SOURCE_SYSTEM]["availability"] == "available"
        assert status["last_used_source"] == SOURCE_SYSTEM
        assert status["last_used_source_label"] == "SystemRandom"
        quota = status["quota"]
        assert quota["used"] == 1
        assert quota["limit"] == 100
        assert quota["remaining"] == 99
        assert quota["month"] == "2026-12"
        assert quota["reset_at"] == DEC_RESET
        assert quota["period_start"] == DEC_START
        assert quota["period"] == "monthly"
        assert quota["period_timezone"] == "UTC"
        assert quota["scope"] == "key"
        assert quota["scope_mode"] == "global"
        assert quota["shared"] is True
        assert quota["per_station"] is False
        assert quota["authoritative"] is True
        assert quota["fill_percent"] == 1
        assert quota["fill_ratio"] == pytest.approx(0.01)

        # A repeated request does not hot-loop the provider while cooling down.
        again = service.read_bytes(4)
        assert again["source"] == SOURCE_SYSTEM
        assert len(opener.requests) == 1


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        (b'{"message":"Limit Exceeded"}', True),
        (b'{"message":"  limit   exceeded "}', True),
        (b'{"message":"Monthly limit reached"}', True),
        (b'{"error":{"message":"Quota exhausted"}}', True),
        (b"Limit Exceeded", True),
        (b'{"message":"Rate limit exceeded"}', False),
        (b'{"message":"rate-limit exceeded"}', False),
        (b'{"message":"Too Many Requests"}', False),
        (b'{"message":"RateLimitExceeded"}', False),
        (b'{"message":"Request limit exceeded"}', False),
        (b"Rate limit exceeded", False),
        (b'{"message":""}', False),
        (b"", False),
    ],
)
def test_monthly_quota_body_matcher_is_exact_and_excludes_rate_limits(
    body, expected
):
    assert qrng_module._looks_like_quota_body(body.decode()) is expected
    assert randomness._looks_like_quota_body(body.decode()) is expected


def test_platform_rate_limit_exceeded_validate_and_save_not_monthly_quota(
    tmp_path, monkeypatch
):
    fake_time = {"now": 100.0}
    calls = {"count": 0}

    def handler(_request):
        calls["count"] += 1
        raise _http_error(
            429,
            b'{"message":"Rate limit exceeded"}',
            {"Retry-After": "60"},
        )

    opener = Opener(handler)
    monkeypatch.setattr(qrng_module, "_default_opener", lambda: opener)
    monkeypatch.setattr(
        qrng_module, "time", SimpleNamespace(monotonic=lambda: fake_time["now"])
    )
    with platform_env(tmp_path) as env:
        settings = replace(
            env.settings,
            anu_api_url=ANU_URL,
            lfdr_api_url="",
            anu_monthly_quota=100,
        )
        env.settings = settings
        env.app.state.settings = settings
        service = QRNGService(settings, env.clock)
        env.app.state.qrng = service
        _set_global_key(env, service, "saved-key")

        check = service.validate_key("saved-key")
        assert check == {
            "ok": False,
            "category": "rate_limited",
            "cached": False,
            "retryable": True,
        }
        assert calls["count"] == 1
        status = service.status(None, platform_db.open_db(settings))
        assert status["availability"] == "rate_limited"
        assert status["state"] == "rate_limited"
        assert status["last_error"] == "rate_limited"
        assert status["key_status"] == "unknown"
        assert status["quota"]["used"] == 1
        assert status["quota"]["remaining"] == 99

        # Saving/validating through the owner route returns a transient
        # unavailable error, never anu_quota_exhausted, and keeps the old key.
        response = env.client.put(
            "/api/platform/anu",
            headers=env.owner_headers,
            json={"api_key": "candidate-key"},
        )
        assert response.status_code == 503
        assert response.json()["detail"]["code"] == "anu_unavailable"
        conn = platform_db.open_db(settings)
        try:
            assert service.get_global_key(conn) == "saved-key"
        finally:
            conn.close()

        # A rate limit is NOT a month-scoped quota error: rolling the calendar
        # month must not clear the temporary error/cooldown.
        env.clock.current = datetime(2027, 1, 4, 12, 0, tzinfo=timezone.utc)
        status = service.status(None, platform_db.open_db(settings))
        assert status["availability"] == "rate_limited"
        assert status["last_error"] == "rate_limited"
        assert status["quota"]["month"] == "2027-01"

        # Retry-After is honoured for source operations (no request before it).
        fake_time["now"] = 150.0
        local = service.read_bytes(4)
        assert local["source"] == SOURCE_SYSTEM
        assert calls["count"] == 2
        fake_time["now"] = 161.0
        after = service.read_bytes(4)
        assert after["source"] == SOURCE_SYSTEM
        assert calls["count"] == 3
        assert service.status(None, platform_db.open_db(settings))["last_error"] == (
            "rate_limited"
        )


def test_platform_429_rate_limit_is_distinct_and_recovers_automatically(
    tmp_path, monkeypatch
):
    anu_calls = {"count": 0}
    fake_time = {"now": 100.0}

    def handler(request):
        if "lfdr.test" in request.full_url:
            return Response({"qrn": "00" * 1024, "length": 1024})
        anu_calls["count"] += 1
        if anu_calls["count"] == 1:
            raise _http_error(
                429,
                b'{"message":"Rate limit exceeded"}',
                {"Retry-After": "30"},
            )
        return Response({"data": [7] * 1024})

    opener = Opener(handler)
    monkeypatch.setattr(qrng_module, "_default_opener", lambda: opener)
    monkeypatch.setattr(
        qrng_module, "time", SimpleNamespace(monotonic=lambda: fake_time["now"])
    )

    with platform_env(tmp_path) as env:
        settings = replace(
            env.settings,
            anu_api_url=ANU_URL,
            lfdr_api_url=LFDR_URL,
            anu_monthly_quota=100,
        )
        env.settings = settings
        env.app.state.settings = settings
        service = QRNGService(settings, env.clock)
        env.app.state.qrng = service
        _set_global_key(env, service, "rate-key")

        first = service.read_bytes(4)
        # ANU is rate limited -> LfDR serves the operation.
        assert first["source"] == SOURCE_LFDR
        status = service.status(None, platform_db.open_db(settings))
        assert status["state"] == "rate_limited"
        assert status["availability"] == "rate_limited"
        assert status["last_error"] == "rate_limited"
        assert status["quota"]["remaining"] == 99
        assert status["sources"][SOURCE_ANU]["availability"] == "rate_limited"
        assert status["last_used_source"] == SOURCE_LFDR
        assert anu_calls["count"] == 1

        # Before Retry-After elapses the cooldown prevents another ANU call.
        fake_time["now"] = 120.0
        second = service.read_bytes(4)
        assert second["source"] == SOURCE_LFDR
        assert anu_calls["count"] == 1

        # After Retry-After ANU is tried again without manual action/restart.
        fake_time["now"] = 131.0
        third = service.read_bytes(4)
        assert third["source"] == SOURCE_ANU
        status = service.status(None, platform_db.open_db(settings))
        assert status["state"] == "connected"
        assert status["availability"] == "active_connected"
        assert status["key_status"] == "connected"
        assert status["last_error"] is None
        assert status["last_error_at"] is None
        assert status["quota"]["used"] == 2
        assert status["last_used_source"] == SOURCE_ANU
        assert anu_calls["count"] == 2


def test_station_429_limit_exceeded_is_quota_exhausted(tmp_path, monkeypatch):
    settings = SimpleNamespace(
        db_path=tmp_path / "app.db",
        anu_api_key="station-key",
        anu_api_url=ANU_URL,
        lfdr_api_url=LFDR_URL,
        anu_monthly_quota=100,
    )
    randomness.reset_state()
    monkeypatch.setattr(
        randomness,
        "_now_utc",
        lambda: datetime(2026, 12, 18, 3, 0, tzinfo=timezone.utc),
    )
    monkeypatch.setattr(randomness, "_schedule_refill", lambda *_a, **_k: None)

    def opener(request, _timeout):
        if "anu.test" in request.full_url:
            raise _http_error(429, b'{"message":"Limit Exceeded"}')
        return Response(
            {
                "qrn": "ab" * randomness.LFDR_BLOCK_BYTES,
                "length": randomness.LFDR_BLOCK_BYTES,
            }
        )

    monkeypatch.setattr(randomness, "_urlopen", opener)
    try:
        result = randomness.refill_now(
            settings, randomness.SOURCE_ANU, target=1024, max_blocks=1
        )
        assert result["ok"] is False
        assert result["category"] == "quota_exhausted"
        status = randomness.status(settings)
        anu = status["sources"]["anu"]
        assert anu["state"] == "quota_exhausted"
        assert anu["availability"] == "quota_exhausted"
        assert anu["last_error"] == "quota_exhausted"
        assert anu["label"] == "ANU Quantum Numbers"
        assert status["key_status"] == "unknown"
        assert status["availability"] == "quota_exhausted"
        assert status["last_used_source"] is None
        quota = status["quota"]
        assert quota["used"] == 1
        assert quota["limit"] == 100
        assert quota["reset_at"] == DEC_RESET
        assert quota["period_start"] == DEC_START
        assert quota["period"] == "monthly"
        assert quota["period_timezone"] == "UTC"
        assert quota["scope"] == "connection"
        assert quota["scope_mode"] == "own"
        assert quota["per_station"] is False
        assert quota["shared"] is False
        assert quota["authoritative"] is True
        assert quota["fill_percent"] == 1

        # LfDR still serves shuffle operations; fallback source is recorded.
        lfdr = randomness.refill_now(
            settings, randomness.SOURCE_LFDR, target=1024, max_blocks=1
        )
        assert lfdr["ok"] is True
        values = ["a", "b", "c"]
        source = randomness.shuffle(values, settings)
        assert source == "lfdr"
        status = randomness.status(settings)
        assert status["last_used_source"] == "lfdr"
        assert status["last_used_source_label"] == "LfDR"
        assert status["sources"]["lfdr"]["availability"] == "active_connected"
    finally:
        randomness.reset_state()


def test_station_rate_limit_exceeded_validate_and_status_are_rate_limited(
    tmp_path, monkeypatch
):
    settings = SimpleNamespace(
        db_path=tmp_path / "app.db",
        anu_api_key="station-key",
        anu_api_url=ANU_URL,
        lfdr_api_url=LFDR_URL,
        anu_monthly_quota=100,
    )
    randomness.reset_state()
    monkeypatch.setattr(
        randomness,
        "time",
        SimpleNamespace(monotonic=lambda: 50.0),
    )
    monkeypatch.setattr(randomness, "_schedule_refill", lambda *_a, **_k: None)

    def opener(request, _timeout):
        if "anu.test" in request.full_url:
            raise _http_error(
                429, b'{"message":"Rate limit exceeded"}', {"Retry-After": "10"}
            )
        return Response(
            {
                "qrn": "ab" * randomness.LFDR_BLOCK_BYTES,
                "length": randomness.LFDR_BLOCK_BYTES,
            }
        )

    monkeypatch.setattr(randomness, "_urlopen", opener)
    try:
        check = randomness.validate_anu_key(settings, "station-key")
        assert check == {"ok": False, "category": "rate_limited"}
        result = randomness.refill_now(
            settings, randomness.SOURCE_ANU, target=1024, max_blocks=1
        )
        assert result["category"] == "rate_limited"
        with randomness._LOCK:
            assert randomness._BUFFERS[randomness.SOURCE_ANU].error_month == ""
            assert randomness._BUFFERS[randomness.SOURCE_ANU].retry_at == 60.0
        status = randomness.status(settings)
        assert status["availability"] == "rate_limited"
        assert status["state"] == "rate_limited"
        assert status["sources"]["anu"]["availability"] == "rate_limited"
        assert status["sources"]["anu"]["last_error"] == "rate_limited"
    finally:
        randomness.reset_state()


def test_station_generic_429_rate_limit_distinct_and_network_recovers(
    tmp_path, monkeypatch
):
    fake_time = {"now": 50.0}
    monkeypatch.setattr(
        randomness, "time", SimpleNamespace(monotonic=lambda: fake_time["now"])
    )
    settings = SimpleNamespace(
        db_path=tmp_path / "app.db",
        anu_api_key="station-key",
        anu_api_url=ANU_URL,
        lfdr_api_url=LFDR_URL,
        anu_monthly_quota=100,
    )
    randomness.reset_state()
    monkeypatch.setattr(randomness, "_schedule_refill", lambda *_a, **_k: None)
    calls = {"anu": 0}

    def opener(request, _timeout):
        if "anu.test" in request.full_url:
            calls["anu"] += 1
            raise _http_error(
                429, b'{"message":"Rate limit exceeded"}', {"Retry-After": "10"}
            )
        return Response(
            {
                "qrn": "cd" * randomness.LFDR_BLOCK_BYTES,
                "length": randomness.LFDR_BLOCK_BYTES,
            }
        )

    monkeypatch.setattr(randomness, "_urlopen", opener)
    try:
        result = randomness.refill_now(
            settings, randomness.SOURCE_ANU, target=1024, max_blocks=1
        )
        assert result["category"] == "rate_limited"
        with randomness._LOCK:
            assert randomness._BUFFERS[randomness.SOURCE_ANU].error_month == ""
        status = randomness.status(settings)
        assert status["sources"]["anu"]["state"] == "rate_limited"
        assert status["sources"]["anu"]["availability"] == "rate_limited"
        assert status["availability"] == "rate_limited"
        assert status["key_status"] == "unknown"

        # After Retry-After the source is retried and recovers to ANU.
        fake_time["now"] = 61.0

        def recovered(request, _timeout):
            if "anu.test" in request.full_url:
                calls["anu"] += 1
                return Response({"data": [9] * randomness.ANU_BLOCK_BYTES})
            return Response(
                {
                    "qrn": "cd" * randomness.LFDR_BLOCK_BYTES,
                    "length": randomness.LFDR_BLOCK_BYTES,
                }
            )

        monkeypatch.setattr(randomness, "_urlopen", recovered)
        ok = randomness.refill_now(
            settings, randomness.SOURCE_ANU, target=1024, max_blocks=1
        )
        assert ok["ok"] is True
        assert ok["category"] is None
        status = randomness.status(settings)
        assert status["sources"]["anu"]["state"] == "connected"
        assert status["sources"]["anu"]["availability"] == "active_connected"
        assert status["availability"] == "active_connected"
        assert status["key_status"] == "connected"
        assert status["sources"]["anu"]["last_error"] is None
        assert status["sources"]["anu"]["last_error_at"] is None
        assert calls["anu"] == 2
    finally:
        randomness.reset_state()


# ---------------------------------------------------------------------------
# Quota period, exhaustion and month rollover
# ---------------------------------------------------------------------------


def test_quota_snapshot_period_rollover_and_no_requests_while_exhausted(
    tmp_path, monkeypatch
):
    with platform_env(tmp_path) as env:
        service, providers = _install_service(env, quota=2)
        _set_global_key(env, service, "global-quota-key")

        first = service.read_bytes(4)
        assert first["source"] == SOURCE_ANU
        status = service.status(None, platform_db.open_db(env.settings))
        assert status["quota"] == {
            **status["quota"],
            "provider": "anu",
            "scope": "key",
            "scope_mode": "global",
            "per_station": False,
            "shared": True,
            "limit": 2,
            "used": 1,
            "remaining": 1,
            "fill_ratio": 0.5,
            "fill_percent": 50,
            "month": "2026-12",
            "persisted": True,
            "authoritative": True,
            "period": "monthly",
            "period_timezone": "UTC",
            "period_start": DEC_START,
            "reset_at": DEC_RESET,
        }
        assert status["key_status"] == "connected"

        # Consume the remaining local quota block.
        service.read_bytes(1024)
        assert len(providers.anu_calls) == 2
        status = service.status(None, platform_db.open_db(env.settings))
        assert status["quota"]["used"] == 2
        assert status["quota"]["remaining"] == 0
        assert status["quota"]["fill_ratio"] == 1.0
        assert status["quota"]["fill_percent"] == 100
        assert status["availability"] == "quota_exhausted"
        assert status["key_status"] == "connected"

        # Operation needing more ANU bytes falls back to LfDR, then local, and
        # never calls ANU while the local monthly ledger is exhausted.
        fallback = service.read_bytes(2048)
        assert fallback["source"] == SOURCE_LFDR
        assert len(providers.anu_calls) == 2
        another = service.read_bytes(4)
        assert another["source"] == SOURCE_LFDR
        assert len(providers.anu_calls) == 2
        status = service.status(None, platform_db.open_db(env.settings))
        assert status["availability"] == "quota_exhausted"
        assert status["last_used_source"] == SOURCE_LFDR
        assert status["sources"][SOURCE_ANU]["availability"] == "quota_exhausted"
        assert status["key_status"] == "connected"  # key remains configured/valid

        # Validation also skips the provider while local quota is exhausted.
        check = service.validate_key("global-quota-key")
        assert check == {
            "ok": False,
            "category": "quota_exhausted",
            "cached": False,
            "retryable": True,
        }
        assert len(providers.anu_calls) == 2

        # New calendar month: ledger rolls over, stale quota error clears and
        # the next operation resumes ANU automatically (no restart/reconnect).
        env.clock.current = datetime(2027, 1, 4, 12, 0, tzinfo=timezone.utc)
        status = service.status(None, platform_db.open_db(env.settings))
        assert status["quota"]["month"] == "2027-01"
        assert status["quota"]["used"] == 0
        assert status["quota"]["remaining"] == 2
        assert status["quota"]["fill_ratio"] == 0.0
        assert status["quota"]["fill_percent"] == 0
        assert status["quota"]["period_start"] == JAN_START
        assert status["quota"]["reset_at"] == JAN_RESET
        assert status["availability"] != "quota_exhausted"

        resumed = service.read_bytes(4)
        assert resumed["source"] == SOURCE_ANU
        assert len(providers.anu_calls) == 3
        assert providers.anu_calls[-1][0] == "global-quota-key"
        status = service.status(None, platform_db.open_db(env.settings))
        assert status["availability"] == "active_connected"
        assert status["state"] == "connected"
        assert status["key_status"] == "connected"
        assert status["quota"]["used"] == 1
        assert status["last_used_source"] == SOURCE_ANU
        assert status["last_used_source_label"] == "ANU Quantum Numbers"

        # Ledger history is preserved per month; old row is not reset/deleted.
        conn = platform_db.open_db(env.settings)
        try:
            rows = {
                row["month"]: int(row["used"])
                for row in conn.execute(
                    "SELECT month, used FROM quota_ledger WHERE key_digest = ?",
                    (key_digest("global-quota-key"),),
                ).fetchall()
            }
        finally:
            conn.close()
        assert rows == {"2026-12": 2, "2027-01": 1}


def test_station_quota_month_rollover_resumes_anu(tmp_path, monkeypatch):
    clock = {"now": datetime(2026, 12, 18, 3, 0, tzinfo=timezone.utc)}
    monkeypatch.setattr(randomness, "_now_utc", lambda: clock["now"])
    monkeypatch.setattr(
        randomness,
        "time",
        SimpleNamespace(monotonic=lambda: 100.0),
    )
    monkeypatch.setattr(randomness, "_schedule_refill", lambda *_a, **_k: None)
    settings = SimpleNamespace(
        db_path=tmp_path / "app.db",
        anu_api_key="station-quota-key",
        anu_api_url=ANU_URL,
        lfdr_api_url=LFDR_URL,
        anu_monthly_quota=2,
    )
    randomness.reset_state()
    calls = {"anu": 0}

    def opener(request, _timeout):
        if "anu.test" in request.full_url:
            calls["anu"] += 1
            return Response({"data": [5] * randomness.ANU_BLOCK_BYTES})
        return Response(
            {
                "qrn": "ef" * randomness.LFDR_BLOCK_BYTES,
                "length": randomness.LFDR_BLOCK_BYTES,
            }
        )

    monkeypatch.setattr(randomness, "_urlopen", opener)
    try:
        first = randomness.refill_now(
            settings, randomness.SOURCE_ANU, target=2048, max_blocks=2
        )
        assert first["ok"] is True
        assert first["category"] is None
        assert calls["anu"] == 2
        status = randomness.status(settings)
        assert status["quota"]["used"] == 2
        assert status["quota"]["remaining"] == 0
        assert status["quota"]["fill_ratio"] == 1.0
        assert status["quota"]["fill_percent"] == 100
        assert status["sources"]["anu"]["state"] == "quota_exhausted"
        assert status["sources"]["anu"]["availability"] == "quota_exhausted"
        assert status["availability"] == "quota_exhausted"
        assert status["quota"]["reset_at"] == DEC_RESET
        # Local quota exhaustion skips the provider without another call.
        again = randomness.refill_now(
            settings, randomness.SOURCE_ANU, target=4096, max_blocks=1
        )
        assert again["category"] in ("quota", "cooldown")
        assert calls["anu"] == 2
        validate = randomness.validate_anu_key(settings, "station-quota-key")
        assert validate == {"ok": False, "category": "quota_exhausted"}
        assert calls["anu"] == 2

        # New month: stale quota error clears; ANU resumes automatically.
        clock["now"] = datetime(2027, 1, 2, 3, 0, tzinfo=timezone.utc)
        status = randomness.status(settings)
        assert status["quota"]["month"] == "2027-01"
        assert status["quota"]["used"] == 0
        assert status["quota"]["remaining"] == 2
        assert status["quota"]["reset_at"] == JAN_RESET
        assert status["availability"] != "quota_exhausted"

        resumed = randomness.refill_now(
            settings, randomness.SOURCE_ANU, target=3072, max_blocks=1
        )
        assert resumed["ok"] is True
        assert calls["anu"] == 3
        status = randomness.status(settings)
        assert status["availability"] == "active_connected"
        assert status["sources"]["anu"]["state"] == "connected"
        assert status["sources"]["anu"]["availability"] == "active_connected"
        assert status["quota"]["used"] == 1
        assert status["quota"]["remaining"] == 1
    finally:
        randomness.reset_state()


# ---------------------------------------------------------------------------
# Fallback chain and automatic recovery
# ---------------------------------------------------------------------------


def test_platform_fallback_chain_tracks_source_and_returns_to_anu(tmp_path, monkeypatch):
    fake_time = {"now": 0.0}
    monkeypatch.setattr(
        qrng_module, "time", SimpleNamespace(monotonic=lambda: fake_time["now"])
    )
    with platform_env(tmp_path) as env:
        service, providers = _install_service(env, quota=100)
        _set_global_key(env, service, "fallback-key")

        providers.anu_error = RandomSourceError("network down", "network")
        first = service.read_bytes(4)
        assert first["source"] == SOURCE_LFDR
        status = service.status(None, platform_db.open_db(env.settings))
        assert status["state"] == "temporarily_unavailable"
        assert status["availability"] == "temporarily_unavailable"
        assert status["key_status"] == "unknown"
        assert status["last_error"] == "network"
        assert status["sources"][SOURCE_ANU]["availability"] == "temporarily_unavailable"
        assert status["sources"][SOURCE_LFDR]["availability"] == "active_connected"
        assert status["last_used_source"] == SOURCE_LFDR
        assert status["last_used_source_label"] == "LfDR"
        assert len(providers.anu_calls) == 1

        # Second failure (>15s backoff) plus LfDR down -> SystemRandom fallback.
        providers.lfdr_error = RandomSourceError("lfdr down", "network")
        fake_time["now"] = 16.0
        second = service.read_bytes(1024)
        assert second["source"] == SOURCE_SYSTEM
        status = service.status(None, platform_db.open_db(env.settings))
        assert status["last_used_source"] == SOURCE_SYSTEM
        assert status["last_used_source_label"] == "SystemRandom"
        assert status["sources"][SOURCE_ANU]["availability"] == "temporarily_unavailable"
        assert status["sources"][SOURCE_LFDR]["availability"] == "temporarily_unavailable"
        assert status["sources"][SOURCE_SYSTEM]["availability"] == "available"
        assert len(providers.anu_calls) == 2

        # Transient outage ends; next allowed retry returns to ANU with no
        # manual key reconnect or process restart.
        providers.anu_error = None
        providers.lfdr_error = None
        fake_time["now"] = 60.0
        third = service.read_bytes(4)
        assert third["source"] == SOURCE_ANU
        status = service.status(None, platform_db.open_db(env.settings))
        assert status["state"] == "connected"
        assert status["availability"] == "active_connected"
        assert status["key_status"] == "connected"
        assert status["last_error"] is None
        assert status["last_used_source"] == SOURCE_ANU
        assert status["last_used_source_label"] == "ANU Quantum Numbers"
        assert status["sources"][SOURCE_LFDR]["availability"] == "temporarily_unavailable"
        assert len(providers.anu_calls) == 3


# ---------------------------------------------------------------------------
# Key status distinct from source availability
# ---------------------------------------------------------------------------


def test_key_rejected_and_no_key_states_are_distinct(tmp_path):
    with platform_env(tmp_path) as env:
        # No configured key: key not configured, source not configured.
        response = env.client.get("/api/platform/anu")
        assert response.status_code == 200, response.text
        body = response.json()
        status = body["status"]
        for view in (status, body):
            assert view["configured"] is False
            assert view["has_key"] is False
            assert view["key_status"] == "not_configured"
            assert view["availability"] == "not_configured"
            assert view["state"] == "not_configured"
            assert view["last_used_source"] is None
            assert view["last_used_source_label"] is None
            assert view["quota"]["used"] == 0
            assert view["quota"]["limit"] == 100
            assert view["quota"]["remaining"] == 100
            assert view["quota"]["fill_ratio"] == 0.0
            assert view["quota"]["fill_percent"] == 0
            assert view["quota"]["reset_at"] == DEC_RESET
        assert status["sources"][SOURCE_ANU]["availability"] == "not_configured"
        assert status["sources"][SOURCE_LFDR]["availability"] == "not_configured"
        assert status["sources"][SOURCE_SYSTEM]["availability"] == "available"

        service, providers = _install_service(env, quota=100)
        _set_global_key(env, service, "rejected-key")
        providers.anu_error = RandomSourceError("rejected", "auth")
        check = service.validate_key("rejected-key")
        assert check["ok"] is False
        assert check["category"] == "auth"
        assert check["retryable"] is False
        status = service.status(None, platform_db.open_db(env.settings))
        assert status["configured"] is True
        assert status["key_status"] == "key_rejected"
        assert status["state"] == "auth_error"
        assert status["availability"] == "key_rejected"
        assert status["last_error"] == "auth"
        assert status["sources"][SOURCE_ANU]["availability"] == "key_rejected"
        # Playback still falls back; a rejected key does not block shuffle.
        result = service.read_bytes(4)
        assert result["source"] == SOURCE_LFDR
        assert status["key_digest"] == key_identifier(
            env.platform_secret, "rejected-key"
        )
        assert "rejected-key" not in json.dumps(status)

        # Rejected key replacement is explicit and keeps the saved key intact.
        providers.anu_error = RandomSourceError("bad replacement", "auth")
        rejected = env.client.put(
            "/api/platform/anu",
            headers=env.owner_headers,
            json={"api_key": "new-bad-key"},
        )
        assert rejected.status_code == 422
        assert rejected.json()["detail"]["code"] == "anu_key_rejected"
        conn = platform_db.open_db(env.settings)
        try:
            assert service.get_global_key(conn) == "rejected-key"
        finally:
            conn.close()


def test_platform_quota_put_route_is_explicit_not_generic_unavailable(tmp_path):
    with platform_env(tmp_path) as env:
        service, providers = _install_service(env, quota=100)
        _set_global_key(env, service, "saved-key")
        providers.anu_error = RandomSourceError(
            "monthly quota exhausted", "quota_exhausted"
        )
        response = env.client.put(
            "/api/platform/anu",
            headers=env.owner_headers,
            json={"api_key": "candidate-key"},
        )
        assert response.status_code == 503
        assert response.json()["detail"]["code"] == "anu_quota_exhausted"
        conn = platform_db.open_db(env.settings)
        try:
            assert service.get_global_key(conn) == "saved-key"
        finally:
            conn.close()
        # No real provider call was made: the service uses the fake override.
        assert len(providers.anu_calls) == 1


# ---------------------------------------------------------------------------
# Station config/effective payloads and shared quota scope
# ---------------------------------------------------------------------------


def test_station_config_exposes_key_status_source_availability_and_quota(tmp_path):
    with platform_env(tmp_path) as env:
        service, providers = _install_service(env, quota=2)
        _set_global_key(env, service, "shared-platform-key")
        station = create_station(
            env,
            name="ANOO Radio",
            slug="anoo-radio",
            icon="Orbit",
            color="#B9A5E8",
        )["station"]
        station_id = station["id"]
        token = station_token(env, station_id)

        # First music shuffle byte request succeeds via ANU and records this
        # station's truthful last source.
        first = env.client.post(
            "/internal/platform/qrng/bytes",
            headers={"X-VD-Platform-Token": token},
            json={"length": 4},
        )
        assert first.status_code == 200, first.text
        assert first.json()["source"] == SOURCE_ANU

        cfg = env.client.get(f"/api/admin/stations/{station['slug']}/config").json()
        anu = cfg["effective"]["anu"]
        assert anu["configured"] is True
        assert anu["has_key"] is True
        assert anu["mode"] == "inherit"
        assert anu["key_status"] == "connected"
        assert anu["state"] == "connected"
        assert anu["availability"] == "active_connected"
        assert anu["source_availability"] == "active_connected"
        assert anu["last_error"] is None
        assert anu["last_used_source"] == SOURCE_ANU
        assert anu["last_used_source_label"] == "ANU Quantum Numbers"
        assert anu["quota"]["used"] == 1
        assert anu["quota"]["limit"] == 2
        assert anu["quota"]["remaining"] == 1
        assert anu["quota"]["fill_ratio"] == 0.5
        assert anu["quota"]["fill_percent"] == 50
        assert anu["quota"]["reset_at"] == DEC_RESET
        assert anu["quota"]["period_start"] == DEC_START
        assert anu["quota"]["scope"] == "key"
        assert anu["quota"]["scope_mode"] == "inherit"
        assert anu["quota"]["shared"] is True
        assert anu["quota"]["per_station"] is False
        assert anu["sources"][SOURCE_ANU]["label"] == "ANU Quantum Numbers"
        assert anu["sources"][SOURCE_ANU]["availability"] == "active_connected"
        assert anu["sources"][SOURCE_LFDR]["label"] == "LfDR"
        assert anu["sources"][SOURCE_SYSTEM]["label"] == "SystemRandom"
        # Config aliases expose the same fields.
        assert cfg["station"]["anu"]["key_status"] == "connected"
        assert cfg["station"]["effective"]["anu"]["availability"] == "active_connected"
        assert cfg["anu"]["quota"]["reset_at"] == DEC_RESET

        # Next operation needs a provider block; local quota is exhausted after
        # this block, so the operation falls back to LfDR, updates the
        # station's last source, and keeps the key configured/valid.
        second = env.client.post(
            "/internal/platform/qrng/bytes",
            headers={"X-VD-Platform-Token": token},
            json={"length": 2048},
        )
        assert second.status_code == 200, second.text
        assert second.json()["source"] == SOURCE_LFDR
        assert len(providers.anu_calls) == 2
        cfg = env.client.get(f"/api/admin/stations/{station['slug']}/config").json()
        anu = cfg["effective"]["anu"]
        assert anu["key_status"] == "connected"
        assert anu["state"] == "quota_exhausted"
        assert anu["availability"] == "quota_exhausted"
        assert anu["last_error"] == "quota"
        assert anu["last_used_source"] == SOURCE_LFDR
        assert anu["last_used_source_label"] == "LfDR"
        assert anu["quota"]["used"] == 2
        assert anu["quota"]["remaining"] == 0
        assert anu["quota"]["fill_ratio"] == 1.0
        assert anu["quota"]["fill_percent"] == 100
        assert anu["sources"][SOURCE_ANU]["availability"] == "quota_exhausted"
        assert anu["sources"][SOURCE_LFDR]["availability"] == "active_connected"

        # Station check endpoint returns explicit quota_exhausted (not
        # generic unavailable) and spends no provider request.
        checked = env.client.post(
            f"/api/admin/stations/{station['slug']}/anu/check",
            headers=env.owner_headers,
            json={},
        )
        assert checked.status_code == 200, checked.text
        body = checked.json()
        assert body["ok"] is False
        assert body["category"] == "quota_exhausted"
        assert body["retryable"] is True
        assert body["status"]["availability"] == "quota_exhausted"
        assert body["status"]["quota"]["used"] == 2
        assert len(providers.anu_calls) == 2

        # Platform status endpoint exposes the same additive shape.
        platform_status = env.client.get("/api/platform/anu").json()
        status = platform_status["status"]
        assert platform_status["key_status"] == status["key_status"] == "connected"
        assert (
            platform_status["availability"]
            == status["availability"]
            == "quota_exhausted"
        )
        assert status["quota"]["scope_mode"] == "global"
        assert status["quota"]["shared"] is True
        assert status["quota"]["per_station"] is False
        assert status["quota"]["reset_at"] == DEC_RESET
        assert status["last_used_source"] == SOURCE_LFDR


def test_station_own_key_quota_scope_is_independent(tmp_path):
    with platform_env(tmp_path) as env:
        service, providers = _install_service(env, quota=100)
        providers.anu_error = None
        _set_global_key(env, service, "global-scope-key")
        station = create_station(
            env,
            name="Own Quota",
            slug="own-quota",
            icon="Orbit",
            color="#B9A5E8",
        )["station"]
        conn = platform_db.open_db(env.settings)
        try:
            conn.execute(
                "UPDATE stations SET anu_mode = 'own', anu_key_encrypted = ? WHERE id = ?",
                (service.encrypt_key("own-scope-key"), station["id"]),
            )
            conn.commit()
        finally:
            conn.close()
        anu = env.client.get(
            f"/api/admin/stations/{station['slug']}/config"
        ).json()["effective"]["anu"]
        assert anu["mode"] == "own"
        assert anu["has_own_key"] is True
        assert anu["configured"] is True
        assert anu["key_status"] == "unknown"
        assert anu["availability"] == "unknown"
        assert anu["quota"]["scope"] == "key"
        assert anu["quota"]["scope_mode"] == "own"
        assert anu["quota"]["shared"] is False
        assert anu["quota"]["per_station"] is False
        assert anu["quota"]["used"] == 0
        # Own key uses its own quota ledger bucket, separate from the global one.
        assert anu["key_digest"] == key_identifier(
            env.platform_secret, "own-scope-key"
        )
        token = station_token(env, station["id"])
        served = env.client.post(
            "/internal/platform/qrng/bytes",
            headers={"X-VD-Platform-Token": token},
            json={"length": 4},
        )
        assert served.json()["source"] == SOURCE_ANU
        assert providers.anu_calls[-1][0] == "own-scope-key"
        own_after = env.client.get(
            f"/api/admin/stations/{station['slug']}/config"
        ).json()["effective"]["anu"]
        assert own_after["quota"]["used"] == 1
        global_status = env.client.get("/api/platform/anu").json()["status"]
        assert global_status["quota"]["used"] == 0


# ---------------------------------------------------------------------------
# Settings / key / ledger persistence across restart/bootstrap
# ---------------------------------------------------------------------------


def test_global_key_settings_digest_and_ledger_survive_restart(tmp_path):
    with platform_env(tmp_path) as env:
        service, providers = _install_service(env, quota=5)
        _set_global_key(env, service, "persist-key")
        service.read_bytes(4)
        assert len(providers.anu_calls) == 1
        conn = platform_db.open_db(env.settings)
        try:
            settings_before = {
                row["key"]: row["value"]
                for row in conn.execute(
                    "SELECT key, value FROM platform_settings WHERE key IN (?, ?)",
                    (
                        "anu_global_key_encrypted",
                        "anu_global_key_digest",
                    ),
                ).fetchall()
            }
            ledger_before = dict(
                conn.execute(
                    "SELECT month, used FROM quota_ledger WHERE key_digest = ?",
                    (key_digest("persist-key"),),
                ).fetchone()
            )
        finally:
            conn.close()
        assert settings_before["anu_global_key_encrypted"].startswith("v1:")
        assert "persist-key" not in settings_before["anu_global_key_encrypted"]
        assert settings_before["anu_global_key_digest"] == key_identifier(
            env.platform_secret, "persist-key"
        )
        assert ledger_before == {"month": "2026-12", "used": 1}

        # Simulate process/update restart: fresh QRNGService instance reading the
        # same platform DB and platform.secret.
        restarted = QRNGService(
            env.settings,
            env.clock,
            fetch_anu=providers.anu,
            fetch_lfdr=providers.lfdr,
        )
        conn = platform_db.open_db(env.settings)
        try:
            assert restarted.get_global_key(conn) == "persist-key"
            assert restarted.get_global_key(conn) == service.get_global_key(conn)
        finally:
            conn.close()
        restarted_status = restarted.status(None, platform_db.open_db(env.settings))
        assert restarted_status["configured"] is True
        assert restarted_status["has_key"] is True
        assert restarted_status["key_status"] == "unknown"
        assert restarted_status["quota"]["used"] == 1
        assert restarted_status["quota"]["limit"] == 5
        assert restarted_status["quota"]["remaining"] == 4
        assert restarted_status["quota"]["reset_at"] == DEC_RESET

        # Deployment env seed must never overwrite the already stored key.
        env_seeded = replace(env.settings, anu_api_key="env-other-key")
        bootstrap = QRNGService(
            env_seeded,
            env.clock,
            fetch_anu=providers.anu,
            fetch_lfdr=providers.lfdr,
        )
        bootstrap.bootstrap_global_key()
        conn = platform_db.open_db(env.settings)
        try:
            assert bootstrap.get_global_key(conn) == "persist-key"
            settings_after = {
                row["key"]: row["value"]
                for row in conn.execute(
                    "SELECT key, value FROM platform_settings WHERE key IN (?, ?)",
                    (
                        "anu_global_key_encrypted",
                        "anu_global_key_digest",
                    ),
                ).fetchall()
            }
        finally:
            conn.close()
        assert settings_after == settings_before

        # Restart preserves usability: next request uses the decrypted key and
        # continues the same monthly ledger without resetting it.
        restarted.status(None, platform_db.open_db(env.settings))
        served = restarted.read_bytes(4)
        assert served["source"] == SOURCE_ANU
        assert providers.anu_calls[-1][0] == "persist-key"
        final_status = restarted.status(None, platform_db.open_db(env.settings))
        assert final_status["quota"]["used"] == 2
        assert final_status["quota"]["remaining"] == 3
        assert final_status["availability"] == "active_connected"
        assert final_status["key_status"] == "connected"
        conn = platform_db.open_db(env.settings)
        try:
            assert restarted.get_global_key(conn) == "persist-key"
        finally:
            conn.close()
        assert "persist-key" not in json.dumps(final_status)


def _platform_station_settings(tmp_path):
    return SimpleNamespace(
        db_path=tmp_path / "app.db",
        platform_mode=True,
        platform_qrng_url="http://gateway.test/api/internal/platform/qrng",
        platform_internal_token="test-platform-token",
        station_id="st_test000000001",
        station_slug="test-station",
        anu_api_key="platform-shared:marker",
        anu_api_url="",
        lfdr_api_url="",
        anu_monthly_quota=100,
    )


def _gateway_source_payload(
    source: str,
    availability: str,
    key_status: str,
    quota: dict,
    *,
    last_used_source: str,
    last_error: str | None,
):
    states = {
        "active_connected": "connected",
        "quota_exhausted": "quota_exhausted",
        "rate_limited": "rate_limited",
        "temporarily_unavailable": "temporarily_unavailable",
        "key_rejected": "auth_error",
        "not_configured": "not_configured",
    }
    labels = {
        SOURCE_ANU: "ANU Quantum Numbers",
        SOURCE_LFDR: "LfDR",
        SOURCE_LOCAL: "SystemRandom",
    }
    anu_state = states.get(availability, "unknown")
    anu_availability = availability
    sources = {
        SOURCE_ANU: {
            "source": SOURCE_ANU,
            "label": "ANU Quantum Numbers",
            "configured": True,
            "state": anu_state,
            "availability": anu_availability,
            "last_error": last_error,
            "last_error_at": "2026-12-18T03:00:00+00:00" if last_error else None,
            "last_success_at": "2026-12-18T02:00:00+00:00"
            if anu_availability == "active_connected"
            else "2026-12-17T02:00:00+00:00",
            "last_used_at": "2026-12-18T03:00:00+00:00",
        },
        SOURCE_LFDR: {
            "source": SOURCE_LFDR,
            "label": "LfDR",
            "configured": True,
            "state": "connected",
            "availability": "active_connected",
            "last_error": None,
            "last_error_at": None,
            "last_success_at": "2026-12-18T03:00:00+00:00",
            "last_used_at": "2026-12-18T03:00:00+00:00",
        },
        SOURCE_LOCAL: {
            "source": SOURCE_LOCAL,
            "label": "SystemRandom",
            "configured": True,
            "state": "available",
            "availability": "available",
        },
    }
    return {
        "ok": True,
        "station_id": "st_test000000001",
        "source": source,
        "source_label": labels[source],
        "length": 1024,
        "encoding": "base64",
        "bytes": base64.b64encode(b"\x2a" * 1024).decode("ascii"),
        "availability": availability,
        "source_availability": availability,
        "key_status": key_status,
        "state": anu_state,
        "configured": True,
        "has_key": True,
        "quota": quota,
        "sources": sources,
        "last_used_source": last_used_source,
        "last_used_source_label": labels[last_used_source],
        "last_used_at": "2026-12-18T03:00:00+00:00",
        "last_used": {
            "source": last_used_source,
            "at": "2026-12-18T03:00:00+00:00",
        },
        "last_error": last_error,
        "last_error_at": "2026-12-18T03:00:00+00:00" if last_error else None,
        "last_check_at": "2026-12-18T03:00:00+00:00",
    }


def test_station_platform_diagnostics_follow_gateway_fallback_quota_and_recovery(
    tmp_path, monkeypatch
):
    settings = _platform_station_settings(tmp_path)
    randomness.reset_state()
    monkeypatch.setattr(randomness, "_schedule_refill", lambda *_a, **_k: None)
    exhausted_quota = {
        "provider": SOURCE_ANU,
        "scope": "key",
        "scope_mode": "inherit",
        "per_station": False,
        "shared": True,
        "limit": 100,
        "used": 100,
        "remaining": 0,
        "fill_ratio": 1.0,
        "fill_percent": 100,
        "month": "2026-12",
        "persisted": True,
        "authoritative": True,
        "period": "monthly",
        "period_timezone": "UTC",
        "period_start": DEC_START,
        "reset_at": DEC_RESET,
    }
    current = {
        "payload": _gateway_source_payload(
            SOURCE_LFDR,
            "quota_exhausted",
            "connected",
            exhausted_quota,
            last_used_source=SOURCE_LFDR,
            last_error="quota",
        )
    }

    def opener(request, _timeout):
        return Response(current["payload"])

    monkeypatch.setattr(randomness, "_urlopen", opener)
    try:
        result = randomness.refill_now(
            settings, randomness.SOURCE_ANU, target=1024, max_blocks=1
        )
        assert result["ok"] is True
        with randomness._LOCK:
            # Gateway fallback is not counted as a local ANU success.
            assert randomness._BUFFERS[randomness.SOURCE_ANU].last_success_at is None
        status = randomness.status(settings)
        assert status["availability"] == "quota_exhausted"
        assert status["source_availability"] == "quota_exhausted"
        assert status["state"] == "quota_exhausted"
        assert status["key_status"] == "connected"
        assert status["last_used_source"] == SOURCE_LFDR
        assert status["last_used_source_label"] == "LfDR"
        assert status["last_used"] == {
            "source": SOURCE_LFDR,
            "at": "2026-12-18T03:00:00+00:00",
        }
        assert status["last_error"] == {
            "source": SOURCE_ANU,
            "category": "quota",
            "at": "2026-12-18T03:00:00+00:00",
        }
        quota = status["quota"]
        assert quota["used"] == 100
        assert quota["limit"] == 100
        assert quota["remaining"] == 0
        assert quota["fill_percent"] == 100
        assert quota["fill_ratio"] == 1.0
        assert quota["reset_at"] == DEC_RESET
        assert quota["scope"] == "key"
        assert quota["scope_mode"] == "inherit"
        assert quota["per_station"] is False
        assert quota["shared"] is True
        assert quota["authoritative"] is True
        assert status["sources"][SOURCE_ANU]["availability"] == "quota_exhausted"
        assert status["sources"][SOURCE_ANU]["state"] == "quota_exhausted"
        assert status["sources"][SOURCE_ANU]["last_error"] == "quota"
        assert status["sources"][SOURCE_LFDR]["availability"] == "active_connected"
        assert status["sources"][SOURCE_LOCAL]["availability"] == "available"

        # Gateway recovery to ANU clears stale error and returns active_connected.
        current["payload"] = _gateway_source_payload(
            SOURCE_ANU,
            "active_connected",
            "connected",
            {
                **exhausted_quota,
                "used": 1,
                "remaining": 99,
                "fill_ratio": 0.01,
                "fill_percent": 1,
            },
            last_used_source=SOURCE_ANU,
            last_error=None,
        )
        recovered = randomness.refill_now(
            settings, randomness.SOURCE_ANU, target=2048, max_blocks=1
        )
        assert recovered["ok"] is True
        status = randomness.status(settings)
        assert status["availability"] == "active_connected"
        assert status["source_availability"] == "active_connected"
        assert status["state"] == "connected"
        assert status["key_status"] == "connected"
        assert status["last_used_source"] == SOURCE_ANU
        assert status["last_used_source_label"] == "ANU Quantum Numbers"
        assert status["last_used"]["source"] == SOURCE_ANU
        assert status["last_error"]["category"] is None
        assert status["sources"][SOURCE_ANU]["availability"] == "active_connected"
        assert status["sources"][SOURCE_ANU]["last_error"] is None
        assert status["quota"]["used"] == 1
        assert status["quota"]["limit"] == 100
        assert status["quota"]["remaining"] == 99
        assert status["quota"]["fill_percent"] == 1
        assert status["quota"]["reset_at"] == DEC_RESET
        assert status["quota"]["scope"] == "key"
        with randomness._LOCK:
            assert randomness._BUFFERS[randomness.SOURCE_ANU].last_success_at is not None

        # SystemRandom fallback from the gateway is also reported truthfully.
        randomness.reset_state()
        current["payload"] = _gateway_source_payload(
            SOURCE_LOCAL,
            "quota_exhausted",
            "connected",
            exhausted_quota,
            last_used_source=SOURCE_LOCAL,
            last_error="quota",
        )
        local_result = randomness.refill_now(
            settings, randomness.SOURCE_ANU, target=1024, max_blocks=1
        )
        assert local_result["ok"] is True
        status = randomness.status(settings)
        assert status["availability"] == "quota_exhausted"
        assert status["last_used_source"] == SOURCE_LOCAL
        assert status["last_used_source_label"] == "SystemRandom"
        assert status["last_used"]["source"] == SOURCE_LOCAL
        assert status["quota"]["used"] == 100
        assert status["quota"]["limit"] == 100
        assert status["quota"]["reset_at"] == DEC_RESET
        assert status["quota"]["scope"] == "key"
        assert status["sources"][SOURCE_LOCAL]["availability"] == "available"
        with randomness._LOCK:
            assert randomness._BUFFERS[randomness.SOURCE_ANU].last_success_at is None
    finally:
        randomness.reset_state()


def test_platform_internal_qrng_response_exposes_authoritative_diagnostics(tmp_path):
    with platform_env(tmp_path) as env:
        service, providers = _install_service(env, quota=2)
        _set_global_key(env, service, "shared-diag-key")
        station = create_station(
            env,
            name="Diag Radio",
            slug="diag-radio",
            icon="Orbit",
            color="#B9A5E8",
        )["station"]
        token = station_token(env, station["id"])

        first = env.client.post(
            "/internal/platform/qrng/bytes",
            headers={"X-VD-Platform-Token": token},
            json={"length": 4},
        )
        assert first.status_code == 200, first.text
        payload = first.json()
        assert payload["source"] == SOURCE_ANU
        assert payload["availability"] == "active_connected"
        assert payload["source_availability"] == "active_connected"
        assert payload["key_status"] == "connected"
        assert payload["state"] == "connected"
        assert payload["last_used_source"] == SOURCE_ANU
        assert payload["last_used_source_label"] == "ANU Quantum Numbers"
        assert payload["quota"]["used"] == 1
        assert payload["quota"]["limit"] == 2
        assert payload["quota"]["remaining"] == 1
        assert payload["quota"]["fill_percent"] == 50
        assert payload["quota"]["reset_at"] == DEC_RESET
        assert payload["quota"]["scope"] == "key"
        assert payload["sources"][SOURCE_ANU]["label"] == "ANU Quantum Numbers"
        assert payload["sources"][SOURCE_LFDR]["label"] == "LfDR"
        assert "shared-diag-key" not in first.text

        second = env.client.post(
            "/internal/platform/qrng/bytes",
            headers={"X-VD-Platform-Token": token},
            json={"length": 2048},
        )
        assert second.status_code == 200, second.text
        fallback = second.json()
        assert fallback["source"] == SOURCE_LFDR
        assert fallback["last_used_source"] == SOURCE_LFDR
        assert fallback["last_used_source_label"] == "LfDR"
        assert fallback["availability"] == "quota_exhausted"
        assert fallback["state"] == "quota_exhausted"
        assert fallback["key_status"] == "connected"
        assert fallback["quota"]["used"] == 2
        assert fallback["quota"]["limit"] == 2
        assert fallback["quota"]["remaining"] == 0
        assert fallback["quota"]["fill_percent"] == 100
        assert fallback["quota"]["reset_at"] == DEC_RESET
        assert fallback["quota"]["scope"] == "key"
        assert fallback["sources"][SOURCE_ANU]["availability"] == "quota_exhausted"
        assert "shared-diag-key" not in second.text


def test_platform_env_defaults_for_provider_urls_and_quota(monkeypatch, tmp_path):
    from app.platform.config import PlatformSettings

    monkeypatch.setenv("VD_PLATFORM_DB", str(tmp_path / "platform.db"))
    monkeypatch.setenv("VD_PLATFORM_DATA_DIR", str(tmp_path / "stations"))
    monkeypatch.setenv("VD_PLATFORM_BACKUPS_DIR", str(tmp_path / "backups"))
    monkeypatch.setenv("VD_PLATFORM_INTERNAL_TOKEN", "test-token")
    monkeypatch.setenv("VD_PUBLIC_BASE_URL", "https://radio.example.test")
    monkeypatch.setenv("VD_SECURE_COOKIES", "0")
    for name in (
        "VD_PLATFORM_ANU_API_KEY",
        "VD_ANU_API_KEY",
        "VD_ANU_API_URL",
        "VD_LFDR_API_URL",
        "VD_PLATFORM_ANU_MONTHLY_QUOTA",
        "VD_ANU_MONTHLY_QUOTA",
    ):
        monkeypatch.delenv(name, raising=False)
    settings = PlatformSettings.from_env()
    assert settings.anu_api_url == "https://api.quantumnumbers.anu.edu.au"
    assert settings.lfdr_api_url == "https://lfdr.de/qrng_api/qrng"
    assert settings.anu_monthly_quota == 100
    assert settings.anu_api_key == ""
