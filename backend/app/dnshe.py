"""Read the separate worker's sanitized registration state without credentials."""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from pathlib import Path

from .util import parse_iso, to_iso

_SAFE_ERRORS = {
    "credentials": "DNSHE отклонил запрос. Проверьте доступ к API.",
    "policy": "Условия бесплатного продления не подтверждены.",
    "paid": "DNSHE указал платное продление. Проверьте условия в кабинете.",
    "charge": "Нулевая стоимость не подтверждена. Проверьте списания в DNSHE.",
    "limited": "DNSHE ограничил частоту запросов. Проверка повторится позже.",
    "state": "Проверьте срок и статус домена в DNSHE.",
    "window": "DNSHE пока не разрешает продление.",
    "ambiguous": "Проверьте срок и списания в DNSHE. Повторное продление приостановлено.",
    "unavailable": "Нет свежих данных DNSHE.",
    "unverified": "Регистрация не подтверждена.",
    "domain_mismatch": "Имя домена в наблюдении не совпадает с настройкой.",
}


def _timestamp(value) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    return parse_iso(value)


def registration(domain: str, path: Path | None, now: datetime) -> dict:
    """Return a no-secret DTO; never infer a free renewal or claim it is active."""

    result = {
        "domain": domain or None,
        "expires_at": None,
        "never_expires": None,
        "auto_renew": None if domain else False,
        "checked_at": None,
        "last_success_at": None,
        "error": _SAFE_ERRORS["unavailable"] if domain else "unconfigured",
    }
    if not domain or path is None:
        return result
    try:
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return result
    if not isinstance(raw, dict):
        return result
    if raw.get("domain") != domain:
        result["error"] = _SAFE_ERRORS["domain_mismatch"]
        return result
    checked = _timestamp(raw.get("checked_at"))
    if checked is None or checked > now:
        return result
    expires = _timestamp(raw.get("expires_at"))
    permanent = raw.get("never_expires")
    if isinstance(permanent, int) and not isinstance(permanent, bool) and permanent in (0, 1):
        permanent = bool(permanent)
    if not isinstance(permanent, bool):
        permanent = None
    success = _timestamp(raw.get("last_success_at"))
    error_code = raw.get("error_code")
    if not isinstance(error_code, str):
        error_code = None
    if raw.get("pending") and not error_code:
        error_code = "ambiguous"
    if not error_code and (not success or success != checked or permanent is None or (not permanent and not expires)):
        error_code = "unverified"
    if not error_code and now - checked > timedelta(hours=36):
        error_code = "unavailable"
    if not error_code and expires and expires <= now:
        error_code = "state"
    valid_until = _timestamp(raw.get("policy_until"))
    if not error_code and not permanent and (not valid_until or valid_until <= now):
        error_code = "policy"
    result.update(
        expires_at=to_iso(expires),
        never_expires=permanent,
        checked_at=to_iso(checked),
        last_success_at=to_iso(success) if success and success <= checked else None,
        error=_SAFE_ERRORS.get(error_code, _SAFE_ERRORS["unverified"]) if error_code else None,
        auto_renew=None if error_code else (not permanent and raw.get("auto_renew") is True),
    )
    return result
