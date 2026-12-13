"""Daily DNSHE domain_hub worker. No registrar credentials in the web service."""

from __future__ import annotations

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


@dataclass(frozen=True)
class Policy:
    domain: str
    domain_id: int
    zone: ZoneInfo
    free_days: int
    verified_until: datetime | None

    def valid(self, now):
        return self.free_days > 0 and self.verified_until is not None and now < self.verified_until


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
    except InvalidOperation:
        return False


def _listed(policy, clock):
    cursor = 0
    while True:
        page = _request(policy, "list", clock, cursor)
        # Even a page before the matching row may contradict a free quote.
        # Page-level amounts alone cannot establish this domain's price.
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


def _due(policy, expiry, now):
    if not policy.valid(now):
        raise Failure("policy")
    remaining = expiry - now
    if remaining <= timedelta(days=1):
        raise Failure("state")
    return remaining <= timedelta(days=min(90, policy.free_days))


def _check_prices(*sources):
    # A past zero charge is not a quote for the next renewal. A conflicting
    # or malformed amount in any source vetoes the write.
    quoted = False
    for source in sources:
        for key in ("renewal_price", "renewal_cost", "charged_amount"):
            if key in source:
                if not _zero(source[key]):
                    raise Failure("paid")
                if key != "charged_amount":
                    quoted = True
    return quoted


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
    quoted = _check_prices(payload, *sources)
    return expiry, domain, missing_term, quoted


def _save(path, state):
    # The service owns a writable directory, with read-only group access for the API.
    atomic_write_text(path, json.dumps(state, sort_keys=True), default_mode=0o640)
    directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)


def _reconcile(state, expiry):
    pending = state["pending"]
    if pending.get("charge_error"):
        raise Failure("charge")
    if not expiry or not pending.get("confirmed_expiry") or to_iso(expiry) != pending["confirmed_expiry"]:
        # The GET route cannot prove a missing charged_amount. Keep the write
        # fence even after an ambiguous timeout with no immediate expiry change.
        raise Failure("ambiguous")
    state.pop("pending")
    state.update(action="renewed", charged_amount=0, renewed_until=to_iso(expiry))


def _check(path, policy, clock, state):
    expiry, domain, used_list, quoted = _observe(policy, clock, state)
    if state.get("pending"):
        return _reconcile(state, expiry)
    if expiry is None:
        state.update(action="permanent", auto_renew=False)
        return
    # Only normal, unexpired renewals are documented as free. Require a
    # deployment-confirmed account window and policy expiry, never redemption.
    # A price rejection invalidates the previous free-policy confirmation.
    if policy.verified_until and state.get("paid_policy_until") == to_iso(policy.verified_until):
        raise Failure("paid")
    if state.get("renewed_until") and expiry < parse_iso(state["renewed_until"]):
        raise Failure("ambiguous")
    if not _due(policy, expiry, clock()):
        state["action"] = "not_due"
        return
    if not used_list:
        listed = _listed(policy, clock)
        if any(domain[k] != listed.get(k) for k in ("status", "never_expires", "expires_at")):
            raise Failure("unverified")
        quoted = _check_prices(listed) or quoted
    if not quoted:
        raise Failure("policy")
    state.update(action="renew_requested", pending={"previous": to_iso(expiry)}, auto_renew=None,
                 charged_amount=None)
    _save(path, state)
    try:
        response = _request(policy, "renew", clock, expiry=expiry)
    except Failure as exc:
        if exc.code in ("limited", "window", "credentials", "paid", "domain_mismatch", "state", "policy"):
            state.pop("pending")
            raise
        # A write may have completed even when its response was lost.
    else:
        if not _zero(response.get("charged_amount")):
            state["pending"]["charge_error"] = True
        elif (str(response.get("subdomain_id")) == str(policy.domain_id)
              and response.get("never_expires") in (0, "0")):
            try:
                before = _date(response.get("previous_expires_at"), policy)
                after = _date(response.get("new_expires_at"), policy)
            except Failure:
                pass
            else:
                if before == expiry and after > before and response.get("status") in ("active", "Registered"):
                    state["pending"]["confirmed_expiry"] = to_iso(after)
        _save(path, state)
    expiry, *_ = _observe(policy, clock, state)
    _reconcile(state, expiry)


def run(path, policy, clock, timer_active):
    """One read/decision cycle. The durable pending marker precedes every POST."""
    if policy.domain_id <= 0 or normalize_origin("https://" + policy.domain) != "https://" + policy.domain:
        raise ValueError("Invalid DNSHE registration")
    with path.with_suffix(".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            state = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            state = {"domain": policy.domain, "domain_id": policy.domain_id, "version": 1}
        if (not isinstance(state, dict) or state.get("version") != 1 or state.get("domain") != policy.domain
                or state.get("domain_id") != policy.domain_id):
            raise ValueError("Unexpected registration state")
        now = clock()
        retry_at = parse_iso(state.get("retry_at")) if isinstance(state.get("retry_at"), str) else None
        if retry_at is not None and retry_at > now:
            return state
        state.update(checked_at=to_iso(now), error_code=None, retry_at=None, auto_renew=None,
                     policy_until=to_iso(policy.verified_until))
        try:
            _check(path, policy, clock, state)
        except Failure as exc:
            now = clock()
            if exc.code == "paid":
                state["paid_policy_until"] = to_iso(policy.verified_until)
            state.update(error_code=exc.code, retry_at=to_iso(max(exc.retry or now, now + timedelta(hours=1))))
        else:
            if not state["never_expires"]:
                state["auto_renew"] = timer_active if policy.valid(clock()) else None
        _save(path, state)
        return state


def main():
    env = os.environ
    try:
        policy = Policy(env["VD_DNS_DOMAIN"], int(env["VD_DNSHE_DOMAIN_ID"]),
                        ZoneInfo(env["VD_DNSHE_TIMEZONE"]), int(env.get("VD_DNSHE_FREE_WINDOW_DAYS", 0)),
                        parse_iso(env.get("VD_DNSHE_FREE_POLICY_UNTIL")))
        path = Path(env.get("VD_DNS_REGISTRATION_FILE", "/var/lib/vanilla-dream-dns/registration.json"))
        active = subprocess.run(["systemctl", "is-active", "--quiet", TIMER], timeout=3,
                                capture_output=True, check=False).returncode == 0
        state = run(path, policy, utcnow, active)
    except (OSError, ValueError, TypeError, KeyError, ZoneInfoNotFoundError, subprocess.TimeoutExpired):
        print("Проверьте настройки и доступ службы продления DNSHE.", file=sys.stderr)
        return 1
    if state.get("error_code"):
        print("Проверка DNSHE не завершена. Подробности в настройках станции.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
