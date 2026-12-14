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
# These used to be errors produced by a local policy gate. They are normal
# scheduling outcomes under the verified DNSHE contract and must not make an
# otherwise healthy registration look broken.
_LEGACY_BENIGN = {"policy", "window"}
_ACTIONS = {"renewed", "not_due", "permanent", "renew_requested", "manual_retry", "refused", "limited"}


def _timestamp(value) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    return parse_iso(value)


def _amount(value):
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return value
    if isinstance(value, str) and len(value) <= 32:
        return value
    return None


def _last_renewal(raw):
    if not isinstance(raw, dict):
        return None
    stamp = _timestamp(raw.get("at"))
    previous = _timestamp(raw.get("previous_expires_at"))
    expires = _timestamp(raw.get("expires_at"))
    if stamp is None and expires is None:
        return None
    return {
        "at": to_iso(stamp),
        "previous_expires_at": to_iso(previous),
        "expires_at": to_iso(expires),
        "charged_amount": _amount(raw.get("charged_amount")),
        "charge_confirmed": raw.get("charge_confirmed") is True,
    }


def registration(domain: str, path: Path | None, now: datetime) -> dict:
    """Return a no-secret DTO; never infer a free renewal or claim it is active."""

    result = {
        "domain": domain or None,
        "expires_at": None,
        "observed_expires_at": None,
        "never_expires": None,
        "auto_renew": None if domain else False,
        "checked_at": None,
        "last_success_at": None,
        "error": _SAFE_ERRORS["unavailable"] if domain else "unconfigured",
        "error_code": "unconfigured" if not domain else "unavailable",
        "state": "unconfigured" if not domain else "no_data",
        "action": None,
        "renewed_until": None,
        "charge_unconfirmed": False,
        "charged_amount": None,
        "last_renewal": None,
        "renewal_window_days": None,
        "pending": False,
        "warning": None,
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
        result.update(error=_SAFE_ERRORS["domain_mismatch"], error_code="domain_mismatch",
                      state="attention")
        return result
    checked = _timestamp(raw.get("checked_at"))
    if checked is None or checked > now:
        return result
    observed = _timestamp(raw.get("expires_at"))
    renewed = _timestamp(raw.get("renewed_until"))
    permanent = raw.get("never_expires")
    if isinstance(permanent, int) and not isinstance(permanent, bool) and permanent in (0, 1):
        permanent = bool(permanent)
    if not isinstance(permanent, bool):
        permanent = None
    # A temporarily stale provider read must not hide a confirmed renewal.
    effective = observed
    if renewed and (effective is None or renewed > effective):
        effective = renewed
    success = _timestamp(raw.get("last_success_at"))
    error_code = raw.get("error_code")
    if not isinstance(error_code, str) or not error_code:
        error_code = None
    elif error_code in _LEGACY_BENIGN:
        error_code = None
    elif error_code not in _SAFE_ERRORS:
        error_code = "unverified"
    pending = raw.get("pending") is not None
    if pending and not error_code:
        error_code = "ambiguous"
    if not error_code and (not success or success != checked or permanent is None
                           or (not permanent and effective is None)):
        error_code = "unverified"
    if not error_code and now - checked > timedelta(hours=36):
        error_code = "unavailable"
    if not error_code and not permanent and effective and effective <= now:
        error_code = "state"
    raw_auto = raw.get("auto_renew")
    auto_renew = raw_auto if isinstance(raw_auto, bool) else None
    if error_code:
        auto_renew = None
    last_renewal = _last_renewal(raw.get("last_renewal"))
    charge_unconfirmed = raw.get("charge_unconfirmed") is True
    if not charge_unconfirmed and last_renewal and last_renewal["charge_confirmed"] is False:
        charge_unconfirmed = True
    if error_code:
        state = "attention"
        if error_code == "unavailable" and now - checked > timedelta(hours=36):
            state = "stale"
    elif permanent:
        state = "not_required"
    elif charge_unconfirmed:
        # The renewal is confirmed but the zero charge is not; the owner
        # should check the cabinet even though automatic renewal stays ready.
        state = "attention"
    elif auto_renew is True:
        state = "automatic"
    elif auto_renew is False:
        state = "manual"
    else:
        state = "unknown"
    # UI states: unconfigured, no_data, stale, attention (error or an
    # unconfirmed charge), not_required, automatic (timer active and the last
    # read healthy), manual (timer off), unknown (no auto_renew value yet).
    action = raw.get("action")
    if action not in _ACTIONS:
        action = None
    days = raw.get("free_days")
    if not isinstance(days, int) or isinstance(days, bool) or days <= 0:
        days = None
    result.update(
        expires_at=to_iso(effective),
        observed_expires_at=to_iso(observed),
        never_expires=permanent,
        checked_at=to_iso(checked),
        last_success_at=to_iso(success) if success and success <= checked else None,
        error=_SAFE_ERRORS.get(error_code, _SAFE_ERRORS["unverified"]) if error_code else None,
        error_code=error_code,
        state=state,
        action=action,
        auto_renew=None if error_code or permanent else auto_renew,
        renewed_until=to_iso(renewed),
        charge_unconfirmed=charge_unconfirmed,
        charged_amount=_amount(raw.get("charged_amount")),
        last_renewal=last_renewal,
        renewal_window_days=days,
        pending=pending,
        warning=("Продление выполнено, но DNSHE не подтвердил отсутствие списания. "
                 "Проверьте списания в кабинете."
                 if charge_unconfirmed and not error_code else None),
    )
    return result
