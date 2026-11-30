"""STABILITY-05 engine contract: sync filtering, status, honest skip, callback.

These tests exercise the real command-socket client, the real internal API
routes and the committed Liquidsoap script text. They do not require a running
Liquidsoap/Icecast instance.
"""

from __future__ import annotations

import socket
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from app import api_internal, db
from app.liquidsoap import (
    ALLOWED_COMMANDS,
    MAX_STATUS_BYTES,
    LiquidsoapClient,
)
from app.util import ApiError

REPO_ROOT = Path(__file__).resolve().parents[2]
LIQUIDSOAP_SCRIPT = REPO_ROOT / "radio" / "liquidsoap.liq"

ID_1 = "a" * 32
ID_2 = "b" * 32
ID_3 = "c" * 32
ID_4 = "d" * 32
QUEUE_DIR = "/run/vanilla-dream-radio/queue"


class FakeSocket:
    def __init__(self, replies: bytes) -> None:
        self.replies = replies
        self.sent = b""
        self.connected_to: str | None = None
        self.timeout = None

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False

    def settimeout(self, value):
        self.timeout = value

    def connect(self, path):
        self.connected_to = path

    def sendall(self, data):
        self.sent += data

    def recv(self, size):
        size = min(size, 27)
        chunk, self.replies = self.replies[:size], self.replies[size:]
        return chunk


class EndlessSocket(FakeSocket):
    def recv(self, size):
        return b"OK\n" + b"x" * 64


class TimeoutSocket(FakeSocket):
    def recv(self, size):
        raise socket.timeout("read timed out")


class SlowSocket(FakeSocket):
    """Returns one byte per call but stays inside a per-recv timeout."""

    def recv(self, size):
        time.sleep(0.05)
        return b"x"


def _client(replies: bytes, **kwargs):
    sock = FakeSocket(replies)
    client = LiquidsoapClient(
        "/run/vanilla-dream-radio/liquidsoap.sock",
        timeout=5,
        socket_factory=lambda: sock,
        **kwargs,
    )
    return client, sock


def _multi_client(replies_list: list[bytes]):
    sockets = [FakeSocket(replies) for replies in replies_list]
    iterator = iter(sockets)
    client = LiquidsoapClient(
        "/run/vanilla-dream-radio/liquidsoap.sock",
        timeout=5,
        socket_factory=lambda: next(iterator),
    )
    return client, sockets


def _status_reply(*, prepared_ids=(ID_1, ID_2), primary_ids=(ID_1,), **overrides) -> bytes:
    fields = {
        "instance": "vd-1700000000.5",
        "started": "1700000000.5",
        "generation": "3",
        "synced_at": "1700000000.75",
        "current": ID_2,
        "current_path": f"{QUEUE_DIR}/{ID_2}.mp3",
        "last_started": f"{QUEUE_DIR}/{ID_2}.mp3",
        "last_started_at": "1700000001.25",
        "prepared": str(len(prepared_ids)),
        "primary": str(len(primary_ids)),
        "empty": "0",
        "engine_length": str(len(prepared_ids)),
        "consistent": "1",
        "status": "partial",
    }
    fields.update({key: str(value) for key, value in overrides.items()})
    lines = ["OK"]
    lines.extend(f"{key} {value}" for key, value in fields.items())
    lines.extend(f"id {position_id}" for position_id in prepared_ids)
    lines.extend(f"primary_id {position_id}" for position_id in primary_ids)
    lines.append("END")
    return ("\n".join(lines) + "\n").encode("utf-8")


# ---------------------------------------------------------------------------
# Client protocol
# ---------------------------------------------------------------------------


def test_vd_status_is_allow_listed():
    assert "vd_status" in ALLOWED_COMMANDS
    client = LiquidsoapClient("/tmp/ls.sock")
    with pytest.raises(ValueError):
        client.command("radio.stop")


def test_status_parses_verified_queue_in_order():
    client, sock = _client(_status_reply())
    status = client.status()
    assert sock.sent == b"vd_status\n"
    assert status["available"] is True
    assert status["ok"] is True
    assert status["error"] is None
    assert status["instance"] == "vd-1700000000.5"
    assert status["generation"] == 3
    assert status["current_id"] == ID_2
    assert status["current_path"] == f"{QUEUE_DIR}/{ID_2}.mp3"
    assert status["prepared_count"] == 2
    assert status["prepared_ids"] == [ID_1, ID_2]
    assert status["primary_ids"] == [ID_1]
    assert status["empty"] is False
    assert status["engine_length"] == 2
    assert status["consistent"] is True


def test_status_ignores_anything_after_end():
    reply = _status_reply().replace(b"END\n", b"END\nOK\nid " + ID_4.encode() + b"\n")
    client, _sock = _client(reply)
    status = client.status()
    assert status["ok"] is True
    assert status["prepared_ids"] == [ID_1, ID_2]
    assert ID_4 not in status["prepared_ids"]


def test_status_rejects_extra_id_not_matching_declared_count():
    reply = _status_reply(prepared_ids=(ID_1, ID_2, ID_3)).replace(b"prepared 3", b"prepared 2")
    client, _sock = _client(reply)
    status = client.status()
    assert status["available"] is True
    assert status["ok"] is False
    assert status["error"] == "malformed_status"
    assert status["prepared_ids"] == []


def test_status_rejects_duplicate_singleton_field():
    reply = _status_reply().replace(b"engine_length 2\n", b"engine_length 2\nengine_length 1\n")
    client, _sock = _client(reply)
    status = client.status()
    assert status["ok"] is False
    assert status["error"] == "malformed_status"


def test_status_rejects_duplicate_prepared_id():
    reply = _status_reply(prepared_ids=(ID_1, ID_1))
    client, _sock = _client(reply)
    status = client.status()
    assert status["available"] is True
    assert status["ok"] is False
    assert status["error"] == "malformed_status"
    assert status["prepared_ids"] == []


def test_status_rejects_duplicate_primary_id():
    reply = _status_reply(prepared_ids=(ID_1, ID_2), primary_ids=(ID_1, ID_1))
    client, _sock = _client(reply)
    status = client.status()
    assert status["ok"] is False
    assert status["error"] == "malformed_status"
    assert status["primary_ids"] == []


def test_status_requires_primary_to_be_ordered_prefix():
    # Non-prefix primary must never look consistent.
    reply = _status_reply(prepared_ids=(ID_1, ID_2), primary_ids=(ID_2,))
    client, _sock = _client(reply)
    status = client.status()
    assert status["ok"] is True
    assert status["consistent"] is False

    reordered = _status_reply(prepared_ids=(ID_1, ID_2), primary_ids=(ID_2, ID_1))
    client, _sock = _client(reordered)
    status = client.status()
    assert status["ok"] is True
    assert status["consistent"] is False


def test_status_accepts_full_primary_prefix():
    reply = _status_reply(prepared_ids=(ID_1, ID_2), primary_ids=(ID_1, ID_2))
    client, _sock = _client(reply)
    status = client.status()
    assert status["ok"] is True
    assert status["primary_ids"] == [ID_1, ID_2]
    assert status["consistent"] is True


def test_status_rejects_unknown_or_injected_line():
    reply = _status_reply().replace(
        b"status partial\n", b"status partial\nid " + ID_4.encode() + b"\n"
    )
    client, _sock = _client(reply)
    status = client.status()
    assert status["ok"] is False

    injected = _status_reply().replace(b"status partial\n", b"evil injected\n")
    client, _sock = _client(injected)
    assert client.status()["ok"] is False


def test_status_rejects_malformed_position_id():
    reply = _status_reply(prepared_ids=(ID_1,)).replace(ID_1.encode(), b"../etc/passwd")
    client, _sock = _client(reply)
    status = client.status()
    assert status["ok"] is False
    assert status["prepared_ids"] == []


def test_status_marks_inconsistent_length():
    reply = _status_reply().replace(b"engine_length 2\n", b"engine_length 1\n")
    client, _sock = _client(reply)
    status = client.status()
    assert status["ok"] is True
    assert status["consistent"] is False


def test_status_empty_and_no_current():
    reply = _status_reply(
        prepared_ids=(),
        primary_ids=(),
        current="-",
        current_path="-",
        last_started="-",
        last_started_at="0.",
        empty="1",
        engine_length="0",
    )
    client, _sock = _client(reply)
    status = client.status()
    assert status["ok"] is True
    assert status["empty"] is True
    assert status["current_id"] is None
    assert status["current_path"] is None
    assert status["prepared_ids"] == []
    assert status["consistent"] is True


def test_status_current_track_is_not_empty_when_prepared_is_empty():
    reply = _status_reply(
        prepared_ids=(),
        primary_ids=(),
        current=ID_2,
        current_path=f"{QUEUE_DIR}/{ID_2}.mp3",
        last_started=f"{QUEUE_DIR}/{ID_2}.mp3",
        empty="0",
        engine_length="0",
    )
    client, _sock = _client(reply)
    status = client.status()
    assert status["ok"] is True
    assert status["empty"] is False
    assert status["current_id"] == ID_2
    assert status["consistent"] is True


def test_status_corrects_empty_flag_while_current_track_plays():
    # Even an old/buggy engine flag cannot make a playing track look empty.
    reply = _status_reply(
        prepared_ids=(),
        primary_ids=(),
        current=ID_2,
        current_path=f"{QUEUE_DIR}/{ID_2}.mp3",
        empty="1",
        engine_length="0",
    )
    client, _sock = _client(reply)
    status = client.status()
    assert status["ok"] is True
    assert status["empty"] is False
    assert status["current_id"] == ID_2
    assert status["consistent"] is False


def test_status_current_id_path_mismatch_is_inconsistent():
    reply = _status_reply(
        prepared_ids=(),
        primary_ids=(),
        current="-",
        current_path=f"{QUEUE_DIR}/{ID_2}.mp3",
        empty="1",
        engine_length="0",
    )
    client, _sock = _client(reply)
    status = client.status()
    assert status["ok"] is True
    assert status["current_id"] is None
    assert status["consistent"] is False


def test_status_rejects_current_path_for_different_position():
    reply = _status_reply(
        prepared_ids=(),
        primary_ids=(),
        current=ID_1,
        current_path=f"{QUEUE_DIR}/{ID_2}.mp3",
        last_started=f"{QUEUE_DIR}/{ID_1}.mp3",
        empty="0",
        engine_length="0",
    )
    client, _sock = _client(reply)
    status = client.status()
    assert status["ok"] is True
    assert status["current_id"] == ID_1
    assert status["current_path"] is None
    assert status["consistent"] is False


def test_status_rejects_non_queue_current_path():
    reply = _status_reply(
        prepared_ids=(),
        primary_ids=(),
        current=ID_1,
        current_path="/etc/passwd",
        last_started=f"{QUEUE_DIR}/{ID_1}.mp3",
        empty="0",
        engine_length="0",
    )
    client, _sock = _client(reply)
    status = client.status()
    assert status["ok"] is True
    assert status["current_id"] == ID_1
    assert status["current_path"] is None
    assert status["consistent"] is False


def test_status_rejects_correct_id_outside_queue_dir():
    reply = _status_reply(
        prepared_ids=(),
        primary_ids=(),
        current=ID_1,
        current_path=f"/etc/{ID_1}.mp3",
        last_started=f"{QUEUE_DIR}/{ID_1}.mp3",
        empty="0",
        engine_length="0",
    )
    client, _sock = _client(reply)
    status = client.status()
    assert status["ok"] is True
    assert status["current_path"] is None
    assert status["consistent"] is False


def test_status_accepts_explicit_queue_link_dir():
    path = f"/srv/radio/links/{ID_1}.mp3"
    reply = _status_reply(
        prepared_ids=(),
        primary_ids=(),
        current=ID_1,
        current_path=path,
        last_started=path,
        empty="0",
        engine_length="0",
    )
    sock = FakeSocket(reply)
    client = LiquidsoapClient(
        "/run/other/liquidsoap.sock",
        timeout=5,
        socket_factory=lambda: sock,
        queue_link_dir="/srv/radio/links",
    )
    status = client.status()
    assert status["ok"] is True
    assert status["current_path"] == path
    assert status["consistent"] is True


def test_status_is_bounded_and_never_needs_end():
    sock = EndlessSocket(b"")
    client = LiquidsoapClient(
        "/run/vanilla-dream-radio/liquidsoap.sock",
        timeout=5,
        socket_factory=lambda: sock,
    )
    status = client.status()
    assert status["available"] is True
    assert status["ok"] is False
    assert status["error"] == "malformed_status"
    assert len(status["reply"].encode("utf-8")) <= MAX_STATUS_BYTES + 4096


def test_status_timeout_is_reported_not_raised():
    sock = TimeoutSocket(b"")
    client = LiquidsoapClient(
        "/run/vanilla-dream-radio/liquidsoap.sock",
        timeout=5,
        socket_factory=lambda: sock,
        status_timeout=0.25,
    )
    status = client.status()
    assert status["available"] is False
    assert status["ok"] is False
    assert status["error"] == "unavailable"


def test_command_timeout_is_total_not_per_recv():
    sock = SlowSocket(b"")
    client = LiquidsoapClient(
        "/run/vanilla-dream-radio/liquidsoap.sock",
        timeout=0.2,
        socket_factory=lambda: sock,
    )
    started = time.monotonic()
    ok, reply = client.command("vd_sync")
    elapsed = time.monotonic() - started
    assert ok is False
    assert "END" not in reply
    assert elapsed < 2.0


def test_sync_report_expected_ids_keep_raw_reply_and_parse_statuses():
    reply = f"OK\nok {ID_1}\nfail {ID_2}\nEND\n".encode("utf-8")
    client, _sock = _client(reply)
    report = client.sync_report([ID_1, ID_2])
    assert report["reply"] == f"OK\nok {ID_1}\nfail {ID_2}\nEND"
    assert report["statuses"] == {ID_1: "ok", ID_2: "fail"}
    assert report["accepted_ids"] == [ID_1]
    assert report["failed_ids"] == [ID_2]
    assert report["missing_ids"] == []
    assert report["duplicate_ids"] == []
    assert report["extra_ids"] == []
    assert report["matches"] is True


def test_sync_report_flags_duplicate_and_missing_ids():
    reply = f"OK\nok {ID_1}\nok {ID_1}\nEND\n".encode("utf-8")
    client, _sock = _client(reply)
    report = client.sync_report([ID_1, ID_2])
    assert report["ok"] is True
    assert report["duplicate_ids"] == [ID_1]
    assert report["missing_ids"] == [ID_2]
    assert report["matches"] is False
    assert report["reply"] == f"OK\nok {ID_1}\nok {ID_1}\nEND"


def test_sync_report_flags_incomplete_reply():
    reply = f"OK\nok {ID_1}\n".encode("utf-8")
    client, _sock = _client(reply)
    report = client.sync_report([ID_1, ID_2])
    assert report["ok"] is False
    assert report["matches"] is False
    assert report["missing_ids"] == [ID_1, ID_2]


# ---------------------------------------------------------------------------
# Honest skip
# ---------------------------------------------------------------------------


def test_skip_reports_new_head_position_id():
    client, sock = _client(f"OK\nhead {ID_3}\nEND\n".encode())
    assert client.skip() is True
    assert sock.sent == b"vd_skip\n"


def test_skip_empty_queue_is_not_success_and_does_not_fall_back():
    client, sockets = _multi_client([b"EMPTY\nEND\n", b"Done.\nEND\n"])
    assert client.skip() is False
    assert sockets[1].sent == b""


def test_skip_unknown_command_falls_back_to_radio_skip():
    client, sockets = _multi_client(
        [b"ERROR: unknown command vd_skip\nEND\n", b"Done.\nEND\n"]
    )
    report = client.skip_report()
    assert report["ok"] is True
    assert report["reason"] == "fallback"
    assert report["head_id"] is None
    assert sockets[0].sent == b"vd_skip\n"
    assert sockets[1].sent == b"radio.skip\n"


def test_skip_reports_silence_after_last_track():
    client, _sock = _client(b"OK\nhead -\nEND\n")
    report = client.skip_report()
    assert report["ok"] is True
    assert report["reason"] == "ok_empty"
    assert report["head_id"] is None


def test_skip_does_not_report_unverified_head():
    client, _sock = _client(b"OK\nhead ../../etc/passwd\nEND\n")
    report = client.skip_report()
    assert report["ok"] is True
    assert report["head_id"] is None
    assert report["reason"] == "ok_unverified_head"


def test_skip_rejects_extra_status_or_unknown_lines():
    for reply in (
        f"OK\nhead {ID_3}\nstatus partial\nEND\n".encode(),
        f"OK\nhead {ID_3}\nextra line\nEND\n".encode(),
    ):
        client, _sock = _client(reply)
        report = client.skip_report()
        assert report["ok"] is False
        assert report["head_id"] is None
        assert report["reason"] == "malformed_skip"


def test_skip_rejects_non_exact_ok_marker():
    client, _sock = _client(f"OK bogus\nhead {ID_3}\nEND\n".encode())
    report = client.skip_report()
    assert report["ok"] is False
    assert report["head_id"] is None


# ---------------------------------------------------------------------------
# Internal callback and status endpoint
# ---------------------------------------------------------------------------


def test_internal_unknown_position_is_retryable_503(env):
    response = env.client.post(
        "/api/internal/engine/track-start",
        data={"vd": "nope", "ts": "1700000004"},
        headers={"X-Internal-Token": env.internal_token},
    )
    assert response.status_code == 503
    assert response.json()["detail"]["code"] == "unknown_engine_position"


def test_internal_malformed_input_remains_permanent_4xx(env):
    bad_path = env.client.post(
        "/api/internal/engine/track-start",
        data={"f": "/etc/passwd", "ts": "1"},
        headers={"X-Internal-Token": env.internal_token},
    )
    assert bad_path.status_code == 422
    assert bad_path.json()["detail"]["code"] == "invalid_engine_path"

    bad_time = env.client.post(
        "/api/internal/engine/track-start",
        data={"vd": "nope", "ts": "not-a-number"},
        headers={"X-Internal-Token": env.internal_token},
    )
    assert bad_time.status_code == 422
    assert bad_time.json()["detail"]["code"] == "invalid_timestamp"


def test_internal_track_start_local_token_reaches_handler(env):
    response = env.client.post(
        "/api/internal/engine/track-start",
        data={"vd": "nope", "ts": "1700000004"},
        headers={"X-Internal-Token": env.internal_token},
    )
    assert response.status_code == 503

    no_token = env.client.post(
        "/api/internal/engine/track-start",
        data={"vd": "nope", "ts": "1700000004"},
    )
    assert no_token.status_code == 403


def test_internal_track_start_rejects_forwarded_external_request(env):
    response = env.client.post(
        "/api/internal/engine/track-start",
        data={"vd": "nope", "ts": "1700000004"},
        headers={
            "X-Internal-Token": env.internal_token,
            "X-Forwarded-For": "203.0.113.5",
        },
    )
    assert response.status_code == 404
    assert response.json()["detail"]["code"] == "not_found"


def test_require_local_rejects_remote_host():
    request = SimpleNamespace(
        client=SimpleNamespace(host="203.0.113.5"),
        headers={},
    )
    with pytest.raises(ApiError) as excinfo:
        api_internal._require_local(request)
    assert excinfo.value.status_code == 404

    forwarded = SimpleNamespace(
        client=SimpleNamespace(host="127.0.0.1"),
        headers={"X-Forwarded-For": "203.0.113.5"},
    )
    with pytest.raises(ApiError) as excinfo:
        api_internal._require_local(forwarded)
    assert excinfo.value.status_code == 404


def test_unknown_position_warning_is_deduplicated(env):
    headers = {"X-Internal-Token": env.internal_token}
    for _ in range(5):
        response = env.client.post(
            "/api/internal/engine/track-start",
            data={"vd": "still-unknown", "ts": "1700000004"},
            headers=headers,
        )
        assert response.status_code == 503
    conn = db.open_db(env.settings)
    try:
        warnings = conn.execute(
            "SELECT COUNT(*) FROM events WHERE message LIKE '%неизвестной позиции%'"
        ).fetchone()[0]
    finally:
        conn.close()
    assert warnings == 1


def test_internal_status_requires_token_and_localhost(env):
    no_token = env.client.get("/api/internal/engine/status")
    assert no_token.status_code == 403

    forwarded = env.client.get(
        "/api/internal/engine/status",
        headers={
            "X-Internal-Token": env.internal_token,
            "X-Forwarded-For": "203.0.113.5",
        },
    )
    assert forwarded.status_code == 404


def test_internal_status_uses_engine_status(env, monkeypatch):
    payload = {
        "ok": True,
        "available": True,
        "error": None,
        "instance": "vd-1700000000.5",
        "started": 1700000000.5,
        "generation": 3,
        "current_id": ID_2,
        "current_path": f"{QUEUE_DIR}/{ID_2}.mp3",
        "last_started": f"{QUEUE_DIR}/{ID_2}.mp3",
        "last_started_at": 1700000001.25,
        "prepared_count": 2,
        "prepared_ids": [ID_1, ID_2],
        "primary_count": 1,
        "primary_ids": [ID_1],
        "empty": False,
        "engine_length": 2,
        "consistent": True,
    }
    monkeypatch.setattr(env.engine, "status", lambda: payload, raising=False)
    response = env.client.get(
        "/api/internal/engine/status",
        headers={"X-Internal-Token": env.internal_token},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["ok"] is True
    assert body["instance"] == "vd-1700000000.5"
    assert body["current"]["position_id"] == ID_2
    assert body["prepared"]["position_ids"] == [ID_1, ID_2]
    assert body["primary"]["position_ids"] == [ID_1]
    assert body["prepared"]["empty"] is False


def test_internal_status_without_engine_support_is_honest_503(env):
    assert not hasattr(env.engine, "status")
    response = env.client.get(
        "/api/internal/engine/status",
        headers={"X-Internal-Token": env.internal_token},
    )
    assert response.status_code == 503
    assert response.json()["detail"]["code"] == "engine_status_unavailable"


# ---------------------------------------------------------------------------
# Committed script contract (static)
# ---------------------------------------------------------------------------


def test_script_passes_only_resolved_requests_to_set_queue():
    script = LIQUIDSOAP_SCRIPT.read_text(encoding="utf-8")
    assert "queue.set_queue(reqs)" not in script
    assert "request.resolve(request_item)" in script
    assert "let accepted = list.filter(fun (item) -> item.resolved, items)" in script
    assert "queue.set_queue(list.map(fun (item) -> item.request, accepted))" in script
    # Backward-compatible sync reply: OK/ok <id>/fail <id>/END.
    assert '"ok " ^ item.id' in script
    assert '"fail " ^ item.id' in script
    assert 'list.append(["OK"], list.append(ok_lines, fail_lines))' in script


def test_script_registers_read_only_status_and_honest_skip():
    script = LIQUIDSOAP_SCRIPT.read_text(encoding="utf-8")
    assert '"vd_status"' in script
    assert "queue.current()" in script
    assert "queue.queue()" in script
    assert '"prepared #{string(total)}"' in script
    assert "current #{current_id}" in script
    assert "engine_length #{string(engine_length)}" in script
    assert "list.prefix(list.length(primary_ids), ids) == primary_ids" in script
    assert "let empty = (engine_length == 0) and (not null.defined(current))" in script
    assert "known_primary" not in script
    assert "status partial" in script

    assert '"vd_skip"' in script
    assert '"EMPTY\\nEND"' in script
    assert '"OK\\nhead #{head}\\nEND"' in script
    # No unconditional bare "OK" skip answer remains.
    assert 'queue.skip()\n      "OK"' not in script


def test_script_keeps_single_engine_role_and_bounded_retries():
    script = LIQUIDSOAP_SCRIPT.read_text(encoding="utf-8")
    assert script.count("request.queue(id=") == 1
    assert "source.shuffle" not in script
    assert "repeat" not in script.lower().replace("never repeats", "")
    assert "max_track_start_attempts = 60" in script
    assert "attempts >= max_track_start_attempts" in script
    assert "output.icecast(%mp3" in script
    assert "fallback(track_sensitive=false, [queue, blank()])" in script
