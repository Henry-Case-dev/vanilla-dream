"""Daily DNSHE domain_hub worker. No registrar credentials in the web service.

Renewal contract (official DNSHE API and read-only production responses):

* a normal renewal of an active free domain is free inside the provider's
  180-day window; GET/list are not required to contain ``renewal_price`` or
  ``renewal_cost``, and their absence is normal;
* a non-zero or malformed price/cost/charge in a read response vetoes the
  write, because the next renewal would not be provably free;
* there is no local policy-expiry gate: the only conditions are an active,
  unexpired domain and a remaining term inside ``Policy.free_days``;
* every POST is preceded by a durable ``pending`` marker. If the response is
  lost, the next run only reads: a later ``expires_at`` proves the renewal, an
  unchanged or temporarily stale term keeps the marker and never repeats the
  POST. An operator resolves the marker explicitly after checking the cabinet:

      python -m app.dnshe_renew --resolve=renewed --expires="2028-03-02 00:00:00"
      python -m app.dnshe_renew --resolve=renewed --charge-confirmed
      python -m app.dnshe_renew --resolve=not-performed
      python -m app.dnshe_renew --resolve=retry-refused

  ``--expires`` supplies the term shown by DNSHE when its read API still
  returns a stale term. No path clears ``pending`` without that explicit
  operator decision or an independently observed later ``expires_at``.
  ``--resolve=renewed --charge-confirmed`` also clears ``charge_unconfirmed``
  after an automatic reconcile, when ``pending`` is already gone.
"""

from __future__ import annotations

import argparse
import fcntl
import http.client
import json
import os
import subprocess
import sys
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from email.utils import parsedate_to_datetime
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .public_origins import normalize_origin
from .util import atomic_write_text, parse_iso, to_iso, utcnow

HOST = "api005.dnshe.com"
ROUTE = "/index.php?m=domain_hub&endpoint=subdomains&action="
TIMER = "vanilla-dream-radio-dnshe-renew.timer"
# DNSHE documents a 180-day renewal window. The environment value stays
# configurable for providers/accounts with different terms, but an unset or
# non-positive value falls back to the documented window instead of disabling
# renewal through a local policy flag.
DEFAULT_FREE_DAYS = 180


@dataclass(frozen=True)
class Policy:
    domain: str
    domain_id: int
    zone: ZoneInfo
    free_days: int
    # Kept for state diagnostics and older deployments; it never gates a write.
    verified_until: datetime | None = None


class Failure(Exception):
    def __init__(self, code, retry=None):
        self.code = code
        self.retry = retry


def _date(value, policy):
    try:
        local = datetime.strptime(value, "%Y-%m-%d %H:%M:%S").replace(tzinfo=policy.zone)
        if local.utcoffset() != local.replace(fold=1).utcoffset():
            raise ValueError
        return local.astimezone(timezone.utc)
    except (TypeError, ValueError, OverflowError):
        raise Failure("unverified") from None


def _operator_date(value, policy):
    try:
        return _date(value, policy)
    except Failure:
        parsed = parse_iso(value)
        if parsed is None:
            raise ValueError(
                "Срок должен быть в формате DNSHE «ГГГГ-ММ-ДД ЧЧ:ММ:СС»."
            ) from None
        return parsed


def _retry_after(value, now):
    try:
        if value.isdigit():
            return now + timedelta(seconds=int(value))
        return parsedate_to_datetime(value).astimezone(timezone.utc)
    except (TypeError, AttributeError, ValueError, OverflowError):
        return now + timedelta(days=1)


def _request(policy, action, clock, cursor=0, *, expiry=None):
    # HTTPSConnection has no automatic redirects, proxy discovery or write replay.
    connection = http.client.HTTPSConnection(HOST, timeout=8)
    try:
        headers = {"X-API-Key": os.environ["DNSHE_API_KEY"],
                   "X-API-Secret": os.environ["DNSHE_API_SECRET"], "Content-Type": "application/json"}
        if not all(headers.values()):
            raise Failure("credentials")
        if action == "get":
            connection.request("GET", ROUTE + f"get&subdomain_id={policy.domain_id}", headers=headers)
        elif action == "list":
            prefix, _, root = policy.domain.partition(".")
            connection.request("GET", ROUTE + f"list&search={prefix}&rootdomain={root}&cursor_id={cursor}"
                               "&fields=all", headers=headers)
        elif action == "renew":
            if not _due(policy, expiry, clock()):
                raise Failure("window")
            connection.request("POST", ROUTE + "renew", json.dumps({"subdomain_id": policy.domain_id}), headers)
        else:
            raise ValueError
        with connection.getresponse() as response:
            status = response.status
            if status == 429:
                raise Failure("limited", _retry_after(response.getheader("Retry-After"), clock()))
            try:
                payload = json.loads(response.read(65536), parse_float=Decimal)
            except (ValueError, RecursionError):
                payload = None
            code = payload.get("error_code") if isinstance(payload, dict) else None
            if status == 402:
                raise Failure("paid")
            if status in (401, 403):
                if status == 403 and action == "renew" and code not in (
                    "auth_invalid_credentials", "auth_ip_not_allowed", "api_access_disabled"
                ):
                    raise Failure("state")
                raise Failure("credentials")
            if status == 404:
                raise Failure("domain_mismatch")
            if status == 422 and code == "renewal_not_yet_available":
                raise Failure("window")
            if status != 200 or code or not isinstance(payload, dict) or payload.get("success") is not True:
                raise Failure("unverified")
            return payload
    except KeyError:
        raise Failure("credentials") from None
    except (OSError, http.client.HTTPException, ValueError, RecursionError):
        raise Failure("unavailable") from None
    finally:
        connection.close()


def _zero(value):
    try:
        return Decimal(str(value)).is_zero()
    except (InvalidOperation, ValueError):
        return False


def _check_prices(*sources):
    # A past zero charge is not a quote for the next renewal, but a conflicting
    # or malformed amount in this domain's read response vetoes the write.
    # Absence of price fields is normal and is not treated as a free quote.
    for source in sources:
        if not isinstance(source, dict):
            continue
        for key in ("renewal_price", "renewal_cost", "charged_amount"):
            if key in source and not _zero(source[key]):
                raise Failure("paid")


def _listed(policy, clock):
    cursor = 0
    while True:
        page = _request(policy, "list", clock, cursor)
        # A page-level amount is not this domain's quote, but a conflicting
        # value still means the write cannot be proven free.
        _check_prices(page)
        rows = page.get("subdomains")
        if not isinstance(rows, list):
            raise Failure("unverified")
        for row in rows:
            if isinstance(row, dict) and str(row.get("id")) == str(policy.domain_id):
                prefix = row.get("subdomain")
                root = row.get("rootdomain")
                full_domain = row.get("full_domain")
                if prefix is not None or root is not None:
                    if not isinstance(prefix, str) or not isinstance(root, str):
                        raise Failure("unverified")
                    derived = f"{prefix}.{root}".lower()
                    if full_domain is not None and full_domain != derived:
                        raise Failure("domain_mismatch")
                    full_domain = derived
                if full_domain != policy.domain:
                    raise Failure("domain_mismatch")
                return row
        pagination = page.get("pagination")
        if not isinstance(pagination, dict) or pagination.get("has_more") is not True:
            raise Failure("domain_mismatch")
        following = pagination.get("next_cursor_id")
        if type(following) is not int or following <= cursor:
            raise Failure("unverified")
        cursor = following


def _window(policy):
    return policy.free_days if policy.free_days > 0 else DEFAULT_FREE_DAYS


def _due(policy, expiry, now):
    if expiry is None:
        raise Failure("state")
    remaining = expiry - now
    if remaining <= timedelta(0):
        raise Failure("state")
    return remaining <= timedelta(days=_window(policy))


def _observe(policy, clock, state):
    payload = _request(policy, "get", clock)
    domain = payload.get("subdomain")
    if (not isinstance(domain, dict) or str(domain.get("id")) != str(policy.domain_id)
            or domain.get("full_domain") != policy.domain):
        raise Failure("domain_mismatch")
    sources = [domain]
    missing_term = "never_expires" not in domain or (domain["never_expires"] in (0, "0") and "expires_at" not in domain)
    if missing_term:
        listed = _listed(policy, clock)
        sources.append(listed)
        if any(domain[k] != listed.get(k) for k in ("status", "never_expires", "expires_at") if k in domain):
            raise Failure("unverified")
        domain = listed
    permanent = domain.get("never_expires")
    if permanent not in (0, 1, "0", "1"):
        raise Failure("unverified")
    permanent = permanent in (1, "1")
    expiry = None if permanent else _date(domain.get("expires_at"), policy)
    stamp = to_iso(clock())
    state.update(expires_at=to_iso(expiry), never_expires=permanent, last_success_at=stamp, checked_at=stamp)
    if domain.get("status") not in ("Registered", "active"):
        raise Failure("state")
    _check_prices(payload, *sources)
    return expiry, domain, missing_term


def _save(path, state):
    # The service owns a writable directory, with read-only group access for the API.
    atomic_write_text(path, json.dumps(state, sort_keys=True), default_mode=0o640)
    directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)


def _finish_renewal(state, expiry, now, *, charge_confirmed):
    pending = state.pop("pending", None)
    if not isinstance(pending, dict):
        pending = {}
    state.pop("refused", None)
    if charge_confirmed:
        amount = 0
    else:
        amount = pending.get("charged_amount")
        if isinstance(amount, bool) or not isinstance(amount, (int, float, str)):
            amount = None
    state.update(
        action="renewed",
        renewed_until=to_iso(expiry),
        charged_amount=amount,
        charge_unconfirmed=not charge_confirmed,
        last_renewal={
            "at": to_iso(now),
            "previous_expires_at": pending.get("previous"),
            "expires_at": to_iso(expiry),
            "charged_amount": amount,
            "charge_confirmed": bool(charge_confirmed),
        },
    )


def _note_response(state, policy, response):
    pending = state["pending"]
    if not _zero(response.get("charged_amount")):
        # The provider may have charged, or omitted the amount. Never replay.
        pending["charge_error"] = True
        value = response.get("charged_amount")
        if value is not None and not isinstance(value, (dict, list, bool)):
            pending["charged_amount"] = str(value)[:32]
        return
    # The charge itself is confirmed only when the acknowledgement belongs to
    # this domain; the read still has to prove that the term actually grew.
    if (str(response.get("subdomain_id")) != str(policy.domain_id)
            or response.get("never_expires") not in (0, "0")):
        return
    pending["charge_confirmed"] = True


def _reconcile(state, expiry, now):
    pending = state.get("pending")
    if not isinstance(pending, dict):
        raise Failure("ambiguous")
    previous = parse_iso(pending.get("previous"))
    if expiry is not None and previous is not None and expiry > previous:
        _finish_renewal(state, expiry, now,
                        charge_confirmed=pending.get("charge_confirmed") is True)
        if pending.get("charge_error"):
            raise Failure("charge")
        return
    # An unchanged or stale term cannot prove either outcome. Keep the write
    # fence and wait for a later read or an explicit operator decision.
    if pending.get("charge_error"):
        raise Failure("charge")
    raise Failure("ambiguous")


def _check(path, policy, clock, state):
    expiry, domain, missing_term = _observe(policy, clock, state)
    if state.get("pending") is not None:
        _reconcile(state, expiry, clock())
        return
    if expiry is None:
        state.pop("refused", None)
        state.pop("provider_stale", None)
        state.update(action="permanent")
        return
    now = clock()
    if expiry <= now:
        raise Failure("state")
    refused = state.get("refused")
    if isinstance(refused, dict) and refused.get("code") == "paid":
        refused_expiry = parse_iso(refused.get("expires_at"))
        if refused_expiry is None or expiry <= refused_expiry:
            raise Failure("paid")
        state.pop("refused", None)
    else:
        state.pop("refused", None)
    renewed_until = parse_iso(state.get("renewed_until"))
    if state.get("renewed_until") and renewed_until is None:
        # An unreadable confirmed term must not authorize another POST.
        raise Failure("unverified")
    if renewed_until is not None and expiry < renewed_until:
        # A confirmed renewal is newer than this read. Do not POST for the
        # same period; the provider will catch up. Later periods are not blocked.
        state["provider_stale"] = True
        state.update(action="renewed")
        return
    state.pop("provider_stale", None)
    if not _due(policy, expiry, now):
        state.update(action="not_due")
        return
    if not missing_term:
        listed = _listed(policy, clock)
        if any(domain[k] != listed.get(k) for k in ("status", "never_expires", "expires_at") if k in domain):
            raise Failure("unverified")
        _check_prices(listed)
    state.update(action="renew_requested", pending={"previous": to_iso(expiry), "started_at": to_iso(now)},
                 charged_amount=None, charge_unconfirmed=None)
    _save(path, state)
    try:
        response = _request(policy, "renew", clock, expiry=expiry)
    except Failure as exc:
        if exc.code == "window":
            # The provider's not-yet-available answer is a normal scheduling
            # boundary, not an error requiring owner attention.
            state.pop("pending", None)
            state.update(action="not_due")
            return
        if exc.code in ("limited", "credentials", "paid", "domain_mismatch", "state"):
            state.pop("pending", None)
            state["action"] = "limited" if exc.code == "limited" else "refused"
            if exc.code == "paid":
                # Do not retry the same period automatically: only a provider
                # change or an explicit operator decision may clear this fence.
                state["refused"] = {"code": "paid", "expires_at": to_iso(expiry), "at": to_iso(now)}
            raise
        # A write may have completed even when its response was lost.
    else:
        _note_response(state, policy, response)
        _save(path, state)
    expiry, *_ = _observe(policy, clock, state)
    _reconcile(state, expiry, clock())


def _lock(path):
    handle = path.with_suffix(".lock").open("a")
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BaseException:
        handle.close()
        raise
    return handle


def _load(path, policy):
    try:
        state = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        state = {"domain": policy.domain, "domain_id": policy.domain_id, "version": 1}
    if (not isinstance(state, dict) or state.get("version") != 1 or state.get("domain") != policy.domain
            or state.get("domain_id") != policy.domain_id):
        raise ValueError("Unexpected registration state")
    return state


def run(path, policy, clock, timer_active):
    """One read/decision cycle. The durable pending marker precedes every POST."""
    if policy.domain_id <= 0 or normalize_origin("https://" + policy.domain) != "https://" + policy.domain:
        raise ValueError("Invalid DNSHE registration")
    with _lock(path):
        state = _load(path, policy)
        now = clock()
        retry_at = parse_iso(state.get("retry_at")) if isinstance(state.get("retry_at"), str) else None
        if retry_at is not None and retry_at > now:
            return state
        state.pop("paid_policy_until", None)
        state.update(checked_at=to_iso(now), error_code=None, retry_at=None, auto_renew=None,
                     policy_until=to_iso(policy.verified_until), free_days=_window(policy))
        try:
            _check(path, policy, clock, state)
        except Failure as exc:
            now = clock()
            state.update(error_code=exc.code, retry_at=to_iso(max(exc.retry or now, now + timedelta(hours=1))))
        if state.get("error_code"):
            state["auto_renew"] = None
        elif state.get("never_expires"):
            # Permanent domains do not need automatic renewal.
            state["auto_renew"] = None
        elif state.get("last_success_at") and state.get("last_success_at") == state.get("checked_at"):
            # A timer alone is not readiness: this cycle also proved the
            # configuration and the provider read worked without a blocking error.
            state["auto_renew"] = bool(timer_active)
        else:
            state["auto_renew"] = None
        _save(path, state)
        return state


def _charge_unconfirmed(state):
    if state.get("charge_unconfirmed") is True:
        return True
    last = state.get("last_renewal")
    return isinstance(last, dict) and last.get("charge_confirmed") is False


def resolve(path, policy, clock, decision, *, expires=None, charge_confirmed=False, timer_active=False):
    """Resolve an ambiguous pending write only with an explicit operator decision."""
    if decision not in ("renewed", "not-performed", "retry-refused"):
        raise ValueError("Неизвестное решение для состояния продления.")
    with _lock(path):
        state = _load(path, policy)
        now = clock()
        if decision == "retry-refused":
            if not state.get("refused"):
                return state
            expiry, *_ = _observe(policy, clock, state)
            state.pop("refused", None)
            state.update(action="manual_retry", error_code=None, retry_at=None)
            if state.get("never_expires"):
                state["auto_renew"] = None
            elif expiry is not None and expiry > clock():
                state["auto_renew"] = bool(timer_active)
            else:
                state["auto_renew"] = None
            _save(path, state)
            return state
        pending = state.get("pending")
        if pending is None:
            # After an automatic reconcile the pending marker is already gone,
            # but the zero charge may still be unconfirmed. Only an explicit
            # operator confirmation may clear that warning; never guess.
            if (decision != "renewed" or not charge_confirmed
                    or not _charge_unconfirmed(state)):
                return state
            observed = parse_iso(state.get("expires_at"))
            confirmed = parse_iso(state.get("renewed_until"))
            current = max((value for value in (observed, confirmed) if value is not None),
                          default=None)
            permanent = state.get("never_expires") is True
            if permanent:
                if expires:
                    raise ValueError("Для бессрочного домена срок не задаётся.")
                term = None
            else:
                if current is None:
                    raise ValueError("Нет подтверждённого срока продления. Передайте срок через --expires.")
                term = current
                if expires:
                    target = _operator_date(expires, policy)
                    if target < term:
                        raise ValueError("Срок из кабинета раньше уже подтверждённого. Проверьте дату.")
                    term = target
            if term is None:
                state.pop("provider_stale", None)
            elif observed is None or term > observed:
                state["provider_stale"] = True
            else:
                state.pop("provider_stale", None)
            state.update(charged_amount=0, charge_unconfirmed=False)
            if expires and term is not None:
                state["renewed_until"] = to_iso(term)
            elif confirmed is None and term is not None:
                state["renewed_until"] = to_iso(term)
            last = state.get("last_renewal")
            last = dict(last) if isinstance(last, dict) else {}
            last["charge_confirmed"] = True
            last["charged_amount"] = 0
            if expires and term is not None:
                last["expires_at"] = to_iso(term)
            elif "expires_at" not in last and term is not None:
                last["expires_at"] = to_iso(term)
            state["last_renewal"] = last
            if state.get("error_code") in (None, "charge"):
                state.update(error_code=None, retry_at=None)
            if state.get("error_code") or permanent:
                state["auto_renew"] = None
            elif term is not None and term > clock():
                state["auto_renew"] = bool(timer_active)
            else:
                state["auto_renew"] = None
            _save(path, state)
            return state
        if not isinstance(pending, dict) or not pending.get("previous"):
            raise ValueError("Состояние ожидания повреждено. Проверьте registration.json.")
        previous = parse_iso(pending.get("previous"))
        expiry, *_ = _observe(policy, clock, state)
        if decision == "renewed":
            target = _operator_date(expires, policy) if expires else expiry
            if expiry is not None and target is not None:
                target = max(target, expiry)
            if previous is None or target is None or target <= previous:
                raise ValueError(
                    "DNSHE не подтверждает более поздний срок. Проверьте кабинет и передайте срок через --expires."
                )
            confirmed = bool(charge_confirmed or pending.get("charge_confirmed") is True)
            _finish_renewal(state, target, now, charge_confirmed=confirmed)
            state["provider_stale"] = expiry is None or expiry < target
            term = target
        else:
            if pending.get("charge_error"):
                raise ValueError(
                    "Провайдер сообщил о возможном списании. Проверьте кабинет, прежде чем снимать ожидание."
                )
            permanent = state.get("never_expires") is True
            if (previous is None or (expiry is None and not permanent)
                    or (expiry is not None and to_iso(expiry) != to_iso(previous))):
                raise ValueError(
                    "DNSHE показывает другой срок. Если продление состоялось, используйте --resolve=renewed."
                )
            state.pop("pending", None)
            state.pop("provider_stale", None)
            state.update(action="manual_retry")
            term = expiry
        state.update(error_code=None, retry_at=None)
        if state.get("never_expires"):
            state["auto_renew"] = None
        elif term is not None and term > clock():
            state["auto_renew"] = bool(timer_active)
        else:
            state["auto_renew"] = None
        _save(path, state)
        return state


def _config():
    env = os.environ
    raw_days = env.get("VD_DNSHE_FREE_WINDOW_DAYS", "").strip()
    free_days = int(raw_days) if raw_days else DEFAULT_FREE_DAYS
    if free_days <= 0:
        free_days = DEFAULT_FREE_DAYS
    policy = Policy(env["VD_DNS_DOMAIN"], int(env["VD_DNSHE_DOMAIN_ID"]),
                    ZoneInfo(env["VD_DNSHE_TIMEZONE"]), free_days,
                    parse_iso(env.get("VD_DNSHE_FREE_POLICY_UNTIL")))
    path = Path(env.get("VD_DNS_REGISTRATION_FILE", "/var/lib/vanilla-dream-dns/registration.json"))
    return policy, path


def _timer_active():
    try:
        return subprocess.run(["systemctl", "is-active", "--quiet", TIMER], timeout=3,
                              capture_output=True, check=False).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def main(argv=None):
    parser = argparse.ArgumentParser(description="Проверка и продление домена DNSHE.")
    parser.add_argument("--resolve", choices=("renewed", "not-performed", "retry-refused"),
                        help="явно разрешить неоднозначный результат прошлого POST")
    parser.add_argument("--expires", help="срок из кабинета DNSHE для --resolve=renewed")
    parser.add_argument("--charge-confirmed", action="store_true",
                        help="оператор подтвердил отсутствие списания")
    args = parser.parse_args(argv)
    if args.charge_confirmed and args.resolve != "renewed":
        parser.error("--charge-confirmed допустим только с --resolve=renewed")
    if args.expires and args.resolve != "renewed":
        parser.error("--expires допустим только с --resolve=renewed")
    try:
        policy, path = _config()
    except (OSError, ValueError, TypeError, KeyError, ZoneInfoNotFoundError):
        print("Проверьте настройки и доступ службы продления DNSHE.", file=sys.stderr)
        return 1
    try:
        if args.resolve:
            state = resolve(path, policy, utcnow, args.resolve, expires=args.expires,
                            charge_confirmed=args.charge_confirmed, timer_active=_timer_active())
        else:
            state = run(path, policy, utcnow, _timer_active())
    except Failure:
        print("Проверка DNSHE не завершена. Подробности в настройках станции.", file=sys.stderr)
        return 1
    except (OSError, ValueError, TypeError, KeyError, ZoneInfoNotFoundError) as exc:
        print(str(exc) or "Проверьте настройки и доступ службы продления DNSHE.", file=sys.stderr)
        return 1
    if state.get("error_code"):
        print("Проверка DNSHE не завершена. Подробности в настройках станции.", file=sys.stderr)
        return 1
    if args.resolve and state.get("charge_unconfirmed"):
        print("Продление подтверждено. Отсутствие списания не подтверждено.", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
