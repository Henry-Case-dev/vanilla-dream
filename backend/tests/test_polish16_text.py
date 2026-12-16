"""POLISH-16: user-facing error sanitization at the station boundary."""

from __future__ import annotations

from app import db, queue_engine
from app.error_text import DEFAULT_ENGINE_ERROR, sanitize_user_error
from app.playback_operations import safe_message
from tests.helpers import upload_and_get, write_mp3


def _upload(env, name: str) -> dict:
    return upload_and_get(
        env.client,
        write_mp3(env.settings.music_dir.parent / f"{name}.mp3", title=name),
    )


def test_lifecycle_failure_keeps_short_reason_and_diagnostic_ids(env, admin):
    _upload(env, "sanitize-start")
    env.runner.fail_actions.add("start")
    response = env.client.post("/api/admin/station/start")
    assert response.status_code == 502
    detail = response.json()["detail"]
    assert detail["code"] == "engine_start_failed"
    assert detail["error_id"].startswith("err_")
    assert detail["correlation_id"].startswith("req_")
    assert "boom" not in response.text

    conn = db.open_db(env.settings)
    try:
        last_error = db.get_setting(conn, "engine_last_error")
        assert last_error == "Не удалось запустить движок. Проверьте службу и журнал."
        assert "boom" not in last_error
        assert db.get_setting(conn, "_engine_last_error_id") == detail["error_id"]
        assert (
            db.get_setting(conn, "_engine_last_error_correlation_id")
            == detail["correlation_id"]
        )
    finally:
        conn.close()


def test_legacy_raw_engine_error_is_sanitized_in_all_api_surfaces(env, admin):
    raw = 'Traceback (most recent call last):\nFile "/etc/secret" stderr RAW_SECRET /usr/bin/systemctl'
    conn = db.open_db(env.settings)
    try:
        db.set_setting(conn, "engine_last_error", raw)
        db.set_setting(conn, "_engine_last_error_id", "err_raw_1")
        db.set_setting(conn, "_engine_last_error_correlation_id", "req_raw_2")
        conn.commit()
    finally:
        conn.close()

    status = env.client.get("/api/admin/station/status")
    assert status.status_code == 200
    body = status.json()
    assert body["last_error"] == DEFAULT_ENGINE_ERROR
    assert body["last_error_id"] == "err_raw_1"
    assert body["last_error_correlation_id"] == "req_raw_2"
    assert "RAW_SECRET" not in status.text
    assert "Traceback" not in status.text

    services = env.client.get("/api/admin/services")
    assert services.status_code == 200
    liquid = next(
        item for item in services.json()["services"] if item["id"] == "liquidsoap"
    )
    assert liquid["last_error"] == DEFAULT_ENGINE_ERROR
    assert liquid["last_error_id"] == "err_raw_1"
    assert "RAW_SECRET" not in services.text
    assert "Traceback" not in services.text
    assert "/etc/secret" not in services.text

    settings = env.client.get("/api/admin/settings")
    assert settings.status_code == 200
    assert settings.json()["engine_last_error"] == DEFAULT_ENGINE_ERROR
    assert "RAW_SECRET" not in settings.text
    assert "Traceback" not in settings.text


def test_queue_sync_exception_and_unknown_apply_fallback_are_safe():
    class BrokenEngine:
        def sync_report(self, _expected_ids=None):
            raise RuntimeError("stderr RAW_SECRET /etc/vdradio/secret")

    result = queue_engine._call_engine_sync(BrokenEngine(), ["pos-1"])
    assert result["ok"] is False
    assert result["error"] == "engine_unavailable"
    assert "RAW_SECRET" not in str(result)
    assert "secret" not in str(result)

    raw_fallback = "Traceback: /etc/vdradio/secret stderr"
    safe = safe_message("engine_sync_failed", raw_fallback)
    assert safe == "Движок не принял подготовленную очередь."
    assert "secret" not in safe
    assert safe_message("unexpected_code", raw_fallback) == "Не удалось выполнить операцию эфира."


def test_sanitize_user_error_keeps_human_copy_and_rejects_raw_details():
    assert sanitize_user_error("Не удалось запустить движок.") == "Не удалось запустить движок."
    assert sanitize_user_error("Нет доступа") == "Нет доступа"
    assert sanitize_user_error("") is None
    for raw in (
        "Traceback (most recent call last): boom",
        "Permission denied: /etc/secret",
        "line1\nline2",
        "x" * 400,
        "stderr: failed to start unit",
    ):
        assert sanitize_user_error(raw, fallback="Не удалось выполнить действие.") == (
            "Не удалось выполнить действие."
        )
