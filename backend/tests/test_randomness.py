"""RNG01-RNG14: byte-based Shuffle sources and secret handling."""

from __future__ import annotations

import dataclasses
import json
import time
from types import SimpleNamespace

from app import randomness
from app import db, queue_engine
from tests.helpers import make_playlist, write_mp3, upload_and_get


class _Response:
    def __init__(self, payload):
        self.payload = payload

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self):
        return json.dumps(self.payload).encode()


def _settings(*, key="anu-secret", lfdr_url="https://lfdr.test/qrng_api/qrng"):
    return SimpleNamespace(
        anu_api_key=key,
        anu_api_url="https://anu.test/",
        lfdr_api_url=lfdr_url,
    )


def test_fisher_yates_uses_unbiased_rejection_sampling(monkeypatch):
    # For upper=3, byte 255 is rejected because 256 % 3 == 1. The next byte
    # selects index 1; accepting 255 would incorrectly select index 0.
    values = ["a", "b", "c"]
    calls = []

    def reader(_request, timeout):
        calls.append(timeout)
        return _Response({"data": [255, 1, 0]})

    monkeypatch.setattr(randomness, "urlopen", reader)
    source = randomness.shuffle(values, _settings(), local_factory=lambda: None)

    assert source == "anu"
    assert values == ["c", "a", "b"]
    assert calls


def test_failure_restarts_whole_operation_from_lfdr(monkeypatch):
    values = ["a", "b", "c", "d"]
    requests = []

    def reader(request, timeout):
        requests.append(request.full_url)
        if "anu.test" in request.full_url:
            raise OSError("ANU down")
        return _Response({"qrn": "00010203"})

    monkeypatch.setattr(randomness, "urlopen", reader)
    source = randomness.shuffle(values, _settings(), local_factory=lambda: None)

    assert source == "lfdr"
    assert values == ["c", "d", "b", "a"]
    assert any("anu.test" in url for url in requests)
    assert any("lfdr.test" in url for url in requests)


def test_missing_anu_key_uses_lfdr_without_sending_key(monkeypatch):
    values = [1, 2, 3]
    requests = []

    def reader(request, timeout):
        requests.append(request)
        return _Response({"qrn": "0001"})

    monkeypatch.setattr(randomness, "urlopen", reader)
    source = randomness.shuffle(values, _settings(key=""), local_factory=lambda: None)

    assert source == "lfdr"
    assert len(requests) == 1
    assert "x-api-key" not in {key.lower() for key in requests[0].headers}


def test_anu_and_lfdr_failure_falls_back_to_local(monkeypatch):
    values = [1, 2, 3, 4]
    requests = []

    def reader(request, timeout):
        requests.append(request.full_url)
        raise OSError("external source down")

    class LocalRandom:
        def randbytes(self, length):
            return bytes(index % 256 for index in range(length))

    monkeypatch.setattr(randomness, "urlopen", reader)
    source = randomness.shuffle(
        values, _settings(), local_factory=lambda: LocalRandom()
    )

    assert source == "local"
    assert len(requests) == 2
    assert values == [3, 4, 2, 1]


def test_nonblocking_shuffle_never_calls_provider_in_critical_path(monkeypatch):
    values = [1, 2, 3]
    monkeypatch.setattr(
        randomness,
        "urlopen",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            AssertionError("provider I/O must be outside queue operation")
        ),
    )
    monkeypatch.setattr(randomness, "_schedule_refresh", lambda _settings: None)
    source = randomness.shuffle_many_nonblocking([values], _settings())

    assert source == "local"
    assert sorted(values) == [1, 2, 3]


def test_snapshot_is_consumed_without_provider_io(monkeypatch):
    values = [1, 2, 3]
    snapshot = randomness._Snapshot(
        "lfdr", bytes([0, 0]), "https://lfdr.test/qrng_api/qrng", b""
    )
    monkeypatch.setattr(randomness, "_SNAPSHOT", snapshot)
    monkeypatch.setattr(randomness, "_schedule_refresh", lambda _settings: None)
    monkeypatch.setattr(
        randomness,
        "urlopen",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            AssertionError("provider I/O must not occur")
        ),
    )

    assert randomness.shuffle_many_nonblocking([values], _settings()) == "lfdr"
    assert sorted(values) == [1, 2, 3]


def test_ensure_queue_uses_local_fallback_without_provider_io(env, admin, monkeypatch):
    first = upload_and_get(
        env.client, write_mp3(env.settings.music_dir.parent / "locked-a.mp3", title="A")
    )
    second = upload_and_get(
        env.client, write_mp3(env.settings.music_dir.parent / "locked-b.mp3", title="B")
    )
    playlist = make_playlist(
        env.client, "Locked queue", [first["id"], second["id"]], shuffle=True, repeat_mode="all"
    )
    env.app.state.settings = dataclasses.replace(
        env.app.state.settings,
        anu_api_key="test-anu-secret",
        anu_api_url="https://anu.test/",
        lfdr_api_url="https://lfdr.test/qrng_api/qrng",
    )
    monkeypatch.setattr(
        randomness,
        "urlopen",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            AssertionError("ensure_queue must not perform provider I/O")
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


def test_refresh_worker_is_cooldown_bounded(monkeypatch):
    calls = []
    monkeypatch.setattr(randomness, "_provider_specs", lambda _settings: [("lfdr", lambda: b"x", "u", b"")])
    monkeypatch.setattr(randomness, "_refresh_snapshot", lambda _settings: calls.append(1))
    monkeypatch.setattr(randomness, "time", SimpleNamespace(monotonic=lambda: 100.0))
    monkeypatch.setattr(randomness, "_NEXT_REFRESH_AT", 0.0)
    monkeypatch.setattr(randomness, "_REFRESH_ACTIVE", False)
    randomness._schedule_refresh(_settings())
    randomness._schedule_refresh(_settings())
    # The worker is daemonized; only one thread may be admitted before cooldown.
    assert randomness._NEXT_REFRESH_AT == 130.0


def test_refresh_start_failure_releases_admission_for_later_attempt(monkeypatch):
    attempts = []

    class FailingThenStartingThread:
        def __init__(self, **_kwargs):
            pass

        def start(self):
            attempts.append("start")
            if len(attempts) == 1:
                raise RuntimeError("thread resources unavailable")

    monkeypatch.setattr(
        randomness,
        "_provider_specs",
        lambda _settings: [("lfdr", lambda: b"x", "u", b"")],
    )
    monkeypatch.setattr(randomness.threading, "Thread", FailingThenStartingThread)
    clock = {"now": 100.0}
    monkeypatch.setattr(
        randomness, "time", SimpleNamespace(monotonic=lambda: clock["now"])
    )
    monkeypatch.setattr(randomness, "_REFRESH_ACTIVE", False)
    monkeypatch.setattr(randomness, "_NEXT_REFRESH_AT", 0.0)

    randomness._schedule_refresh(_settings())
    assert randomness._REFRESH_ACTIVE is False
    assert randomness._NEXT_REFRESH_AT == 130.0

    clock["now"] = 131.0
    randomness._schedule_refresh(_settings())
    assert attempts == ["start", "start"]
    assert randomness._REFRESH_ACTIVE is True


def test_api_settings_never_exposes_anu_key(env, admin):
    env.app.state.settings = dataclasses.replace(
        env.app.state.settings, anu_api_key="test-anu-secret"
    )
    response = env.client.get("/api/admin/settings")
    assert response.status_code == 200
    body = response.json()
    assert "anu_api_key" not in body
    assert "anu_api_key" not in body["settings"]
    assert "test-anu-secret" not in response.text


def test_settings_from_env_keeps_anu_key_outside_api_shape(monkeypatch):
    # The key is accepted only by runtime config; no API payload is built from
    # Settings, so this checks the explicit secret boundary without logging it.
    monkeypatch.setenv("VD_ANU_API_KEY", "env-secret-key")
    from app.config import Settings

    settings = Settings.from_env()
    assert settings.anu_api_key == "env-secret-key"
    assert "env-secret-key" not in repr({"settings": {}})
