"""Exercise the real worker against an isolated, stateful domain_hub transport.

The transport mirrors the documented DNSHE responses: GET/list need no price
fields, a normal renewal of an active domain inside the 180-day window is free,
and only the POST response carries ``charged_amount``. No test reaches the
network or performs a real write.
"""

import json
import os
import subprocess
import sys
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from app import dnshe, dnshe_renew as worker
from app.util import to_iso


NOW = datetime(2027, 1, 1, tzinfo=timezone.utc)
EXPIRY = NOW + timedelta(days=60)
POLICY = worker.Policy('radio.example.test', 42, ZoneInfo('UTC'), 180, None)
NEW_EXPIRY = EXPIRY + timedelta(days=365)


def stamp(value):
    return value.strftime('%Y-%m-%d %H:%M:%S')


@pytest.fixture
def registrar(tmp_path, monkeypatch):
    class Transport:
        path = tmp_path / 'registration.json'
        calls = []
        domain = dict(id=42, full_domain=POLICY.domain, status='active', never_expires=0,
                      expires_at=stamp(EXPIRY))
        http_status = 200
        write_status = 200
        charge = '0.00'
        omit_charge = False
        lost = False
        apply_lost_write = True
        advance_on_success = True
        stale_after_post = 0
        stale_reads = 0
        previous_expiry = None
        listed = None
        extra_rows = ()
        paginated = False
        elapsed = timedelta()
        response_delay = timedelta()
        get_fields = {}
        list_fields = {}
        post_fields = {}
        post_subdomain_id = 42
        post_status = 'active'

        def next_expiry(self):
            local = datetime.strptime(self.previous_expiry, '%Y-%m-%d %H:%M:%S')
            return (local + timedelta(days=365)).strftime('%Y-%m-%d %H:%M:%S')

        def view(self):
            fields = self.domain.copy()
            if self.stale_reads > 0:
                self.stale_reads -= 1
                assert self.previous_expiry is not None
                fields['expires_at'] = self.previous_expiry
            return fields

        def request(self, method, url, body=None, headers=None):
            assert headers['X-API-Key'] and headers['X-API-Secret']
            self.calls.append(method)
            self.url = url
            if method == 'POST':
                assert url.endswith('&action=renew') and json.loads(body) == {'subdomain_id': 42}
                assert json.loads(self.path.read_text())['pending']['previous']
                with pytest.raises(BlockingIOError):
                    self.run()
                self.previous_expiry = self.domain['expires_at']
                if self.write_status != 200:
                    self.data = dict(success=False, message='private upstream message')
                    if self.write_status == 422:
                        self.data['error_code'] = 'renewal_not_yet_available'
                    return
                if ((not self.lost and self.advance_on_success)
                        or (self.lost and self.apply_lost_write)):
                    self.domain['expires_at'] = self.next_expiry()
                self.stale_reads = self.stale_after_post
                self.data = dict(success=True, subdomain_id=self.post_subdomain_id,
                                 status=self.post_status, never_expires=0,
                                 previous_expires_at=self.previous_expiry,
                                 new_expires_at=self.domain['expires_at'])
                if not self.omit_charge:
                    self.data['charged_amount'] = self.charge
                self.data.update(self.post_fields)
            elif '&action=list&' in url:
                more = self.paginated and 'cursor_id=0&' in url
                row = self.listed if self.listed is not None else self.view()
                self.data = dict(success=True, subdomains=[] if more else [*self.extra_rows, row],
                                 pagination=dict(has_more=more, next_cursor_id=14))
                self.data.update(self.list_fields)
            else:
                assert url.endswith('&action=get&subdomain_id=42')
                fields = self.view()
                if self.paginated:
                    fields.pop('expires_at', None)
                self.data = dict(success=True, subdomain=fields, message='private upstream message')
                self.data.update(self.get_fields)

        def getresponse(self):
            self.elapsed += self.response_delay
            if self.lost and self.calls[-1] == 'POST':
                raise TimeoutError
            self.status = self.write_status if self.calls[-1] == 'POST' else self.http_status
            return self

        def getheader(self, name):
            assert name == 'Retry-After'
            return '172800'

        def read(self, size):
            return json.dumps(self.data).encode()[:size]

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def close(self):
            pass

        def run(self, now=NOW, policy=POLICY, timer=True):
            return worker.run(self.path, policy, lambda: now + self.elapsed, timer)

        def resolve(self, decision, now=NOW, policy=POLICY, expires=None, charge_confirmed=False,
                    timer=True):
            return worker.resolve(self.path, policy, lambda: now + self.elapsed, decision,
                                  expires=expires, charge_confirmed=charge_confirmed,
                                  timer_active=timer)

    fake = Transport()
    monkeypatch.setenv('DNSHE_API_KEY', 'synthetic')
    monkeypatch.setenv('DNSHE_API_SECRET', 'synthetic')
    monkeypatch.setattr(worker.http.client, 'HTTPSConnection', lambda host, timeout: fake)
    return fake


def read_state(registrar):
    return json.loads(registrar.path.read_text())


def dto(registrar, now=NOW):
    return dnshe.registration(POLICY.domain, registrar.path, now)


def test_free_window_renewal_without_price_fields(registrar):
    assert 'renewal_price' not in registrar.domain and 'renewal_cost' not in registrar.domain
    state = registrar.run()
    assert state['action'] == 'renewed'
    assert state['error_code'] is None
    assert state['charged_amount'] == 0 and state['charge_unconfirmed'] is False
    assert state['renewed_until'] == to_iso(NEW_EXPIRY)
    assert registrar.calls == ['GET', 'GET', 'POST', 'GET']
    assert registrar.run()['action'] == 'not_due'
    assert registrar.calls.count('POST') == 1
    registration = dto(registrar)
    assert registration['expires_at'] == to_iso(NEW_EXPIRY)
    assert registration['auto_renew'] is True and registration['state'] == 'automatic'
    assert registration['charge_unconfirmed'] is False
    assert registration['last_renewal']['charge_confirmed'] is True
    assert registration['renewal_window_days'] == 180
    assert dnshe.registration(POLICY.domain, registrar.path, NOW + timedelta(days=2))['auto_renew'] is None
    assert 'synthetic' not in registrar.path.read_text() and 'private upstream' not in registrar.path.read_text()


def test_outside_window_is_not_due(registrar):
    registrar.domain['expires_at'] = stamp(NOW + timedelta(days=200))
    state = registrar.run()
    assert state['action'] == 'not_due' and state['error_code'] is None
    assert registrar.calls == ['GET']


def test_last_day_still_renews(registrar):
    registrar.domain['expires_at'] = stamp(NOW + timedelta(hours=12))
    state = registrar.run()
    assert state['action'] == 'renewed'
    assert registrar.calls.count('POST') == 1


def test_expired_domain_is_never_renewed(registrar):
    registrar.domain['expires_at'] = stamp(NOW - timedelta(hours=1))
    state = registrar.run()
    assert state['error_code'] == 'state' and 'POST' not in registrar.calls


def test_redemption_status_is_never_renewed(registrar):
    registrar.domain['status'] = 'RedemptionPeriod'
    state = registrar.run()
    assert state['error_code'] == 'state' and 'POST' not in registrar.calls
    registration = dto(registrar)
    assert registration['state'] == 'attention' and registration['auto_renew'] is None


@pytest.mark.parametrize('verified_until', [None, NOW - timedelta(days=1), NOW + timedelta(days=10)])
def test_local_policy_expiry_does_not_gate_renewal(registrar, verified_until):
    state = registrar.run(policy=replace(POLICY, verified_until=verified_until))
    assert state['action'] == 'renewed' and state['error_code'] is None
    assert registrar.calls.count('POST') == 1


def test_window_uses_free_days_without_90_day_cap(registrar):
    registrar.domain['expires_at'] = stamp(NOW + timedelta(days=150))
    assert registrar.run(policy=replace(POLICY, free_days=180))['action'] == 'renewed'
    assert registrar.calls.count('POST') == 1


def test_unset_free_window_defaults_to_documented_180_days(registrar):
    registrar.domain['expires_at'] = stamp(NOW + timedelta(days=150))
    state = registrar.run(policy=replace(POLICY, free_days=0))
    assert state['action'] == 'renewed' and state['free_days'] == 180


def test_smaller_configured_window_blocks_write(registrar):
    assert registrar.run(policy=replace(POLICY, free_days=30))['action'] == 'not_due'
    assert 'POST' not in registrar.calls


def test_zero_price_fields_are_allowed(registrar):
    registrar.domain.update(renewal_price='0.00', renewal_cost='0.00', charged_amount='0.00')
    state = registrar.run()
    assert state['action'] == 'renewed' and state['charged_amount'] == 0


@pytest.mark.parametrize('source,field,value', [
    ('domain', 'renewal_price', '0.01'),
    ('domain', 'renewal_cost', '0.01'),
    ('domain', 'charged_amount', '0.01'),
    ('domain', 'renewal_price', 'unknown'),
    ('get_fields', 'renewal_cost', '0.01'),
    ('get_fields', 'charged_amount', 'unknown'),
])
def test_price_conflicts_block_post(registrar, source, field, value):
    if source == 'domain':
        registrar.domain[field] = value
    else:
        getattr(registrar, source)[field] = value
    state = registrar.run()
    assert state['error_code'] == 'paid'
    assert 'POST' not in registrar.calls
    assert dto(registrar)['state'] == 'attention'


def test_list_envelope_price_conflict_blocks_post(registrar):
    registrar.paginated = True
    registrar.list_fields = {'renewal_price': '0.01'}
    assert registrar.run()['error_code'] == 'paid'
    assert 'POST' not in registrar.calls


def test_other_domain_price_is_not_our_quote(registrar):
    registrar.paginated = True
    registrar.extra_rows = [dict(id=7, full_domain='other.example.test', status='active',
                                 never_expires=0, expires_at=stamp(NOW + timedelta(days=30)),
                                 renewal_price='5.00')]
    state = registrar.run()
    assert state['action'] == 'renewed'
    assert registrar.calls.count('POST') == 1


def test_list_identity_requires_consistent_fields(registrar):
    registrar.paginated = True
    registrar.listed = dict(registrar.domain, subdomain='other', rootdomain='example.test')
    assert registrar.run()['error_code'] == 'domain_mismatch'
    registrar.listed.pop('full_domain')
    registrar.listed['subdomain'] = 'radio'
    assert registrar.run(NOW + timedelta(hours=2), replace(POLICY, free_days=30))['action'] == 'not_due'
    assert 'POST' not in registrar.calls


def test_lost_response_with_extended_term_reconciles(registrar):
    registrar.lost = True
    state = registrar.run()
    assert state['action'] == 'renewed' and state['error_code'] is None
    assert state['charge_unconfirmed'] is True and state['charged_amount'] is None
    assert 'pending' not in state
    assert state['renewed_until'] == to_iso(NEW_EXPIRY)
    assert registrar.calls == ['GET', 'GET', 'POST', 'GET']
    registration = dto(registrar)
    assert registration['charge_unconfirmed'] is True
    assert registration['warning'] and 'DNSHE' in registration['warning']
    assert registration['last_renewal']['charge_confirmed'] is False
    assert registrar.run(NOW + timedelta(days=1))['action'] == 'not_due'
    assert registrar.calls.count('POST') == 1


def test_stale_read_keeps_pending_then_reconciles_on_growth(registrar):
    registrar.lost = True
    registrar.stale_after_post = 1
    state = registrar.run()
    assert state['error_code'] == 'ambiguous' and state['pending']
    assert state['expires_at'] == to_iso(EXPIRY)
    assert registrar.calls == ['GET', 'GET', 'POST', 'GET']
    registration = dto(registrar)
    assert registration['pending'] is True and registration['state'] == 'attention'
    state = registrar.run(NOW + timedelta(hours=2))
    assert state['action'] == 'renewed' and state['error_code'] is None
    assert 'pending' not in state and state['expires_at'] == to_iso(NEW_EXPIRY)
    assert registrar.calls.count('POST') == 1


def test_confirmed_zero_charge_survives_a_stale_read(registrar):
    registrar.stale_after_post = 1
    state = registrar.run()
    assert state['error_code'] == 'ambiguous' and state['pending']
    assert state['pending']['charge_confirmed'] is True
    state = registrar.run(NOW + timedelta(hours=2))
    assert state['action'] == 'renewed' and state['error_code'] is None
    assert state['charge_unconfirmed'] is False and state['charged_amount'] == 0
    assert registrar.calls.count('POST') == 1


def test_ambiguous_without_growth_never_reposts(registrar):
    registrar.lost = True
    registrar.apply_lost_write = False
    state = registrar.run()
    assert state['error_code'] == 'ambiguous' and state['pending']
    state = registrar.run(NOW + timedelta(hours=2))
    assert state['error_code'] == 'ambiguous' and state['pending']
    state = registrar.run(NOW + timedelta(days=2))
    assert state['error_code'] == 'ambiguous' and state['pending']
    assert registrar.calls.count('POST') == 1


def test_hard_crash_after_provider_write_recovers_on_restart(tmp_path, registrar):
    backend = Path(__file__).resolve().parents[1]
    initial = stamp(EXPIRY)
    new = stamp(NEW_EXPIRY)
    remote = tmp_path / 'remote.txt'
    script = tmp_path / 'crash_worker.py'
    script.write_text('''
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo
from app import dnshe_renew as worker

path, remote, initial, new = Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3], sys.argv[4]
now = datetime(2027, 1, 1, tzinfo=timezone.utc)
policy = worker.Policy('radio.example.test', 42, ZoneInfo('UTC'), 180, None)

class Wire:
    def __init__(self, host, timeout):
        pass
    def request(self, method, url, body=None, headers=None):
        self.status = 200
        row = dict(id=42, full_domain=policy.domain, status='active', never_expires=0,
                   expires_at=initial)
        if 'action=list' in url:
            self.data = dict(success=True, subdomains=[row], pagination={'has_more': False})
        elif 'action=get' in url:
            self.data = dict(success=True, subdomain=row)
        else:
            assert json.loads(path.read_text())['pending']['previous']
            remote.write_text(new)
            os._exit(44)
    def getresponse(self):
        return self
    def getheader(self, name):
        return '60'
    def read(self, size):
        return json.dumps(self.data).encode()
    def close(self):
        pass
    def __enter__(self):
        return self
    def __exit__(self, *args):
        pass

worker.http.client.HTTPSConnection = lambda host, timeout: Wire(host, timeout)
worker.run(path, policy, lambda: now, True)
os._exit(2)
''')
    env = {
        'DNSHE_API_KEY': 'synthetic',
        'DNSHE_API_SECRET': 'synthetic',
        'PYTHONPATH': str(backend),
        'PATH': os.environ.get('PATH', ''),
        'LANG': 'C.UTF-8',
    }
    result = subprocess.run([sys.executable, '-B', str(script), str(registrar.path), str(remote),
                             initial, new], env=env, cwd=backend, capture_output=True, text=True,
                            timeout=20)
    assert result.returncode == 44, result.stderr
    persisted = read_state(registrar)
    assert persisted['pending']['previous'] == to_iso(EXPIRY)
    assert remote.read_text() == new
    registrar.domain['expires_at'] = new
    state = registrar.run(NOW + timedelta(hours=1))
    assert state['action'] == 'renewed' and 'pending' not in state
    assert state['charge_unconfirmed'] is True
    assert registrar.calls == ['GET']


def test_operator_resolve_renewed_requires_later_term(registrar):
    registrar.lost = True
    registrar.apply_lost_write = False
    assert registrar.run()['error_code'] == 'ambiguous'
    with pytest.raises(ValueError):
        registrar.resolve('renewed')
    assert 'pending' in read_state(registrar)
    state = registrar.resolve('renewed', expires=stamp(NEW_EXPIRY))
    assert state['action'] == 'renewed' and 'pending' not in state
    assert state['renewed_until'] == to_iso(NEW_EXPIRY)
    assert state['charge_unconfirmed'] is True
    registration = dto(registrar)
    assert registration['expires_at'] == to_iso(NEW_EXPIRY)
    assert registration['observed_expires_at'] == to_iso(EXPIRY)
    state = registrar.run(NOW + timedelta(hours=2))
    assert state['action'] == 'renewed' and state['provider_stale'] is True
    assert registrar.calls.count('POST') == 1
    registrar.domain['expires_at'] = stamp(NEW_EXPIRY)
    assert registrar.run(NOW + timedelta(days=2))['action'] == 'not_due'


def test_operator_charge_confirmed_clears_warning(registrar):
    registrar.lost = True
    registrar.apply_lost_write = False
    assert registrar.run()['error_code'] == 'ambiguous'
    state = registrar.resolve('renewed', expires=stamp(NEW_EXPIRY), charge_confirmed=True)
    assert state['charge_unconfirmed'] is False and state['charged_amount'] == 0
    assert dto(registrar)['warning'] is None


def test_operator_confirms_charge_after_automatic_reconcile(registrar):
    registrar.lost = True
    state = registrar.run()
    assert state['action'] == 'renewed' and 'pending' not in state
    assert state['charge_unconfirmed'] is True
    calls = list(registrar.calls)
    state = registrar.resolve('renewed', charge_confirmed=True)
    assert state['charge_unconfirmed'] is False and state['charged_amount'] == 0
    assert state['last_renewal']['charge_confirmed'] is True
    assert state['last_renewal']['charged_amount'] == 0
    assert state['error_code'] is None and state['auto_renew'] is True
    assert registrar.calls == calls
    registration = dto(registrar)
    assert registration['warning'] is None and registration['charge_unconfirmed'] is False
    assert registration['charged_amount'] == 0 and registration['state'] == 'automatic'


def test_operator_charge_confirmation_clears_charge_error(registrar):
    registrar.charge = '2.00'
    state = registrar.run()
    assert state['error_code'] == 'charge' and state['charge_unconfirmed'] is True
    assert 'pending' not in state
    state = registrar.resolve('renewed', charge_confirmed=True)
    assert state['error_code'] is None and state['retry_at'] is None
    assert state['charged_amount'] == 0 and state['charge_unconfirmed'] is False
    assert state['last_renewal']['charge_confirmed'] is True
    registration = dto(registrar)
    assert registration['error'] is None and registration['warning'] is None


def test_operator_does_not_confirm_charge_without_the_flag(registrar):
    registrar.lost = True
    assert registrar.run()['charge_unconfirmed'] is True
    state = registrar.resolve('renewed')
    assert state['charge_unconfirmed'] is True
    assert state['last_renewal']['charge_confirmed'] is False
    assert dto(registrar)['warning']


def test_operator_charge_confirmation_accepts_a_later_term(registrar):
    registrar.lost = True
    assert registrar.run()['charge_unconfirmed'] is True
    later = NEW_EXPIRY + timedelta(days=365)
    with pytest.raises(ValueError):
        registrar.resolve('renewed', charge_confirmed=True, expires=stamp(EXPIRY))
    assert read_state(registrar)['charge_unconfirmed'] is True
    state = registrar.resolve('renewed', charge_confirmed=True, expires=stamp(later))
    assert state['renewed_until'] == to_iso(later)
    assert state['last_renewal']['expires_at'] == to_iso(later)
    assert state['provider_stale'] is True
    registration = dto(registrar)
    assert registration['expires_at'] == to_iso(later)
    assert registration['observed_expires_at'] == to_iso(NEW_EXPIRY)
    assert registration['warning'] is None


def test_operator_charge_confirmation_respects_an_inactive_timer(registrar):
    registrar.lost = True
    assert registrar.run()['charge_unconfirmed'] is True
    state = registrar.resolve('renewed', charge_confirmed=True, timer=False)
    assert state['charge_unconfirmed'] is False and state['auto_renew'] is False
    assert dto(registrar)['state'] == 'manual'


def test_cli_confirms_charge_after_automatic_reconcile(registrar, monkeypatch):
    registrar.lost = True
    assert registrar.run()['charge_unconfirmed'] is True
    monkeypatch.setenv('VD_DNS_DOMAIN', POLICY.domain)
    monkeypatch.setenv('VD_DNSHE_DOMAIN_ID', '42')
    monkeypatch.setenv('VD_DNSHE_TIMEZONE', 'UTC')
    monkeypatch.setenv('VD_DNS_REGISTRATION_FILE', str(registrar.path))
    monkeypatch.setattr(worker, '_timer_active', lambda: True)
    assert worker.main(['--resolve', 'renewed', '--charge-confirmed']) == 0
    state = read_state(registrar)
    assert state['charge_unconfirmed'] is False and state['charged_amount'] == 0
    assert state['last_renewal']['charge_confirmed'] is True
    assert dto(registrar)['warning'] is None


def test_not_performed_without_pending_keeps_the_charge_warning(registrar):
    registrar.lost = True
    assert registrar.run()['charge_unconfirmed'] is True
    calls = list(registrar.calls)
    state = registrar.resolve('not-performed')
    assert state['charge_unconfirmed'] is True and 'pending' not in state
    assert registrar.calls == calls
    assert dto(registrar)['warning']


def test_operator_can_finish_a_confirmed_ack_with_a_stale_read(registrar):
    registrar.stale_after_post = 1000
    assert registrar.run()['error_code'] == 'ambiguous'
    state = registrar.resolve('renewed', expires=stamp(NEW_EXPIRY))
    assert state['action'] == 'renewed' and 'pending' not in state
    assert state['provider_stale'] is True
    assert state['charge_unconfirmed'] is False and state['charged_amount'] == 0
    registration = dto(registrar)
    assert registration['expires_at'] == to_iso(NEW_EXPIRY)
    assert registration['observed_expires_at'] == to_iso(EXPIRY)
    assert registration['warning'] is None
    assert registrar.calls.count('POST') == 1


def test_operator_not_performed_allows_one_explicit_retry(registrar):
    registrar.lost = True
    registrar.apply_lost_write = False
    assert registrar.run()['error_code'] == 'ambiguous'
    state = registrar.resolve('not-performed')
    assert state['action'] == 'manual_retry' and 'pending' not in state
    registrar.lost = False
    state = registrar.run(NOW + timedelta(hours=2))
    assert state['action'] == 'renewed'
    assert registrar.calls.count('POST') == 2


def test_operator_not_performed_refuses_when_term_already_grew(registrar):
    registrar.lost = True
    registrar.stale_after_post = 1
    assert registrar.run()['error_code'] == 'ambiguous'
    with pytest.raises(ValueError):
        registrar.resolve('not-performed')
    assert 'pending' in read_state(registrar)
    state = registrar.resolve('renewed')
    assert state['action'] == 'renewed' and 'pending' not in state
    assert registrar.calls.count('POST') == 1


@pytest.mark.parametrize('charge,omit', [('2.00', False), (None, True)])
def test_nonzero_or_missing_charge_never_replays(registrar, charge, omit):
    registrar.charge, registrar.omit_charge = charge, omit
    state = registrar.run()
    assert state['action'] == 'renewed' and state['error_code'] == 'charge'
    assert state['charge_unconfirmed'] is True and 'pending' not in state
    assert registrar.calls.count('POST') == 1
    registration = dto(registrar)
    assert registration['error_code'] == 'charge' and registration['state'] == 'attention'
    assert registration['charged_amount'] == ('2.00' if charge else None)
    state = registrar.run(NOW + timedelta(hours=2))
    assert state['error_code'] is None
    assert registrar.calls.count('POST') == 1


def test_nonzero_charge_without_extension_keeps_the_fence(registrar):
    registrar.charge = '2.00'
    registrar.advance_on_success = False
    state = registrar.run()
    assert state['error_code'] == 'charge' and state['pending']
    assert registrar.calls == ['GET', 'GET', 'POST', 'GET']
    state = registrar.run(NOW + timedelta(hours=2))
    assert state['error_code'] == 'charge' and state['pending']
    assert registrar.calls.count('POST') == 1
    with pytest.raises(ValueError):
        registrar.resolve('not-performed')


def test_malformed_ack_uses_read_confirmation(registrar):
    registrar.post_fields = {'new_expires_at': 'not-a-date'}
    state = registrar.run()
    assert state['action'] == 'renewed' and state['error_code'] is None
    assert state['charge_unconfirmed'] is False
    assert registrar.calls.count('POST') == 1


def test_ack_for_another_domain_does_not_confirm_charge(registrar):
    registrar.post_subdomain_id = 99
    state = registrar.run()
    assert state['action'] == 'renewed' and state['error_code'] is None
    assert state['charge_unconfirmed'] is True and state['charged_amount'] is None
    assert registrar.calls.count('POST') == 1


def test_retry_after_survives_restart(registrar):
    registrar.http_status = 429
    assert registrar.run()['retry_at'] == to_iso(NOW + timedelta(days=2))
    assert registrar.run(NOW + timedelta(days=1))['error_code'] == 'limited'
    assert registrar.calls == ['GET']
    registrar.http_status = 200
    assert registrar.run(NOW + timedelta(days=2))['action'] == 'renewed'


@pytest.mark.parametrize('status,reason', [(402, 'paid'), (403, 'state'), (404, 'domain_mismatch'),
                                           (429, 'limited')])
def test_explicit_refusal_preserves_term_and_reason(registrar, status, reason):
    registrar.write_status = status
    result = registrar.run()
    assert result['error_code'] == reason and 'pending' not in result
    assert result['action'] == ('limited' if reason == 'limited' else 'refused')
    registration = dto(registrar)
    assert registration['expires_at'] == to_iso(EXPIRY)
    assert registration['auto_renew'] is None and registration['error'] and 'private' not in registration['error']
    registrar.run(NOW + timedelta(minutes=30))
    assert registrar.calls == ['GET', 'GET', 'POST']
    if status == 402:
        registrar.write_status = 200
        result = registrar.run(NOW + timedelta(days=1))
        assert result['error_code'] == 'paid'
        assert registrar.calls == ['GET', 'GET', 'POST', 'GET']
        assert registrar.calls.count('POST') == 1


def test_paid_refusal_can_be_cleared_by_operator(registrar):
    registrar.write_status = 402
    assert registrar.run()['error_code'] == 'paid'
    state = registrar.resolve('retry-refused')
    assert 'refused' not in state
    registrar.write_status = 200
    assert registrar.run(NOW + timedelta(hours=2))['action'] == 'renewed'
    assert registrar.calls.count('POST') == 2


def test_paid_refusal_survives_a_stale_earlier_read(registrar):
    registrar.write_status = 402
    assert registrar.run()['error_code'] == 'paid'
    registrar.write_status = 200
    registrar.domain['expires_at'] = stamp(EXPIRY - timedelta(hours=1))
    state = registrar.run(NOW + timedelta(days=1))
    assert state['error_code'] == 'paid'
    assert registrar.calls.count('POST') == 1


def test_window_refusal_is_a_normal_schedule_boundary(registrar):
    registrar.write_status = 422
    state = registrar.run()
    assert state['error_code'] is None and state['action'] == 'not_due'
    assert 'pending' not in state
    assert registrar.calls == ['GET', 'GET', 'POST']
    assert dto(registrar)['error'] is None
    assert dto(registrar)['auto_renew'] is True


def test_double_post_prevented_by_worker_lock(registrar):
    import fcntl
    lock = registrar.path.with_suffix('.lock')
    with lock.open('a') as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        with pytest.raises(BlockingIOError):
            registrar.run()
    assert registrar.calls == []


def test_window_revalidation_after_pending_is_benign(registrar, monkeypatch):
    save = worker._save

    def delayed(path, state):
        save(path, state)
        if state.get('pending'):
            registrar.elapsed = timedelta(seconds=-1)

    monkeypatch.setattr(worker, '_save', delayed)
    state = registrar.run(policy=replace(POLICY, free_days=60))
    assert state['error_code'] is None and state['action'] == 'not_due'
    assert 'pending' not in state
    assert registrar.calls == ['GET', 'GET']


def test_expiry_passed_between_decision_and_post(registrar, monkeypatch):
    registrar.domain['expires_at'] = stamp(NOW + timedelta(seconds=3))
    save = worker._save

    def delayed(path, state):
        save(path, state)
        if state.get('pending'):
            registrar.elapsed = timedelta(seconds=4)

    monkeypatch.setattr(worker, '_save', delayed)
    state = registrar.run()
    assert state['error_code'] == 'state' and 'pending' not in state
    assert registrar.calls == ['GET', 'GET']
    assert 'POST' not in registrar.calls


def test_confirmed_renewal_does_not_block_the_next_period(registrar):
    first = registrar.run()
    assert first['action'] == 'renewed'
    next_now = NEW_EXPIRY - timedelta(days=100)
    state = registrar.run(next_now)
    assert state['action'] == 'renewed'
    assert state['renewed_until'] == to_iso(NEW_EXPIRY + timedelta(days=365))
    assert registrar.calls.count('POST') == 2


def test_unreadable_confirmed_term_never_authorizes_another_post(registrar):
    assert registrar.run()['action'] == 'renewed'
    state = read_state(registrar)
    state['renewed_until'] = 'broken'
    state['expires_at'] = to_iso(EXPIRY)
    worker._save(registrar.path, state)
    registrar.domain['expires_at'] = stamp(EXPIRY)
    result = registrar.run(NOW + timedelta(days=1))
    assert result['error_code'] == 'unverified'
    assert registrar.calls.count('POST') == 1


def test_stale_provider_read_after_confirmed_renewal_never_reposts(registrar):
    assert registrar.run()['action'] == 'renewed'
    registrar.domain['expires_at'] = stamp(EXPIRY)
    state = registrar.run(NOW + timedelta(days=1))
    assert state['action'] == 'renewed' and state['provider_stale'] is True
    assert registrar.calls.count('POST') == 1
    registration = dto(registrar, NOW + timedelta(days=1))
    assert registration['expires_at'] == to_iso(NEW_EXPIRY)
    assert registration['observed_expires_at'] == to_iso(EXPIRY)
    registrar.domain['expires_at'] = stamp(NEW_EXPIRY)
    state = registrar.run(NOW + timedelta(days=2))
    assert state['action'] == 'not_due' and 'provider_stale' not in state


def test_retry_after_starts_at_receipt(registrar):
    registrar.response_delay = timedelta(seconds=5)
    registrar.write_status = 429
    assert registrar.run()['retry_at'] == '2027-01-03T00:00:15.000Z'
    registrar.elapsed = timedelta()
    registrar.run(NOW + timedelta(days=2, seconds=14))
    assert registrar.calls == ['GET', 'GET', 'POST']


def test_admin_registration_visible_without_local_policy_gate(registrar, env, admin, clock, monkeypatch):
    monkeypatch.setattr(env.app.state, 'settings', replace(env.settings, dns_domain=POLICY.domain,
                                                         dns_registration_file=registrar.path))
    state = registrar.run(clock.now(), replace(POLICY, verified_until=None))
    assert state['action'] == 'renewed' and state['error_code'] is None
    response = env.client.get('/api/admin/settings/origins')
    assert response.status_code == 200
    registration = response.json()['registration']
    assert registration['error'] is None and registration['error_code'] is None
    assert registration['state'] == 'automatic'
    assert registration['auto_renew'] is True
    assert registration['expires_at'] == to_iso(NEW_EXPIRY)
    assert registrar.calls.count('POST') == 1


def test_auto_renew_requires_an_active_timer(registrar):
    state = registrar.run(timer=False)
    assert state['action'] == 'renewed' and state['auto_renew'] is False
    registration = dto(registrar, NOW)
    assert registration['auto_renew'] is False and registration['state'] == 'manual'


def test_config_defaults_to_documented_window(monkeypatch):
    monkeypatch.setenv('VD_DNS_DOMAIN', POLICY.domain)
    monkeypatch.setenv('VD_DNSHE_DOMAIN_ID', '42')
    monkeypatch.setenv('VD_DNSHE_TIMEZONE', 'UTC')
    monkeypatch.delenv('VD_DNSHE_FREE_WINDOW_DAYS', raising=False)
    monkeypatch.delenv('VD_DNSHE_FREE_POLICY_UNTIL', raising=False)
    policy, path = worker._config()
    assert policy.free_days == 180
    assert policy.verified_until is None
    assert path.name == 'registration.json'
    monkeypatch.setenv('VD_DNSHE_FREE_WINDOW_DAYS', '120')
    assert worker._config()[0].free_days == 120


def test_dto_distinguishes_states(tmp_path):
    now = NOW
    path = tmp_path / 'registration.json'
    base = dict(domain=POLICY.domain, domain_id=42, version=1, checked_at=to_iso(now),
                last_success_at=to_iso(now), expires_at=to_iso(EXPIRY), never_expires=False,
                auto_renew=True)
    worker._save(path, base)
    registration = dnshe.registration(POLICY.domain, path, now)
    assert registration['state'] == 'automatic' and registration['error'] is None
    assert registration['expires_at'] == to_iso(EXPIRY)
    base.update(auto_renew=False)
    worker._save(path, base)
    assert dnshe.registration(POLICY.domain, path, now)['state'] == 'manual'
    base.update(never_expires=True, expires_at=None, auto_renew=None)
    worker._save(path, base)
    registration = dnshe.registration(POLICY.domain, path, now)
    assert registration['state'] == 'not_required' and registration['auto_renew'] is None
    base.update(never_expires=False, expires_at=to_iso(EXPIRY), auto_renew=True, error_code='paid')
    worker._save(path, base)
    registration = dnshe.registration(POLICY.domain, path, now)
    assert registration['state'] == 'attention' and registration['auto_renew'] is None
    assert registration['error_code'] == 'paid'
    base.update(checked_at=to_iso(now - timedelta(hours=37)), last_success_at=to_iso(now - timedelta(hours=37)),
                error_code=None)
    worker._save(path, base)
    registration = dnshe.registration(POLICY.domain, path, now)
    assert registration['state'] == 'stale' and registration['error_code'] == 'unavailable'
    assert dnshe.registration(POLICY.domain, tmp_path / 'missing.json', now)['state'] == 'no_data'
    assert dnshe.registration('', None, now)['state'] == 'unconfigured'


def test_dto_treats_legacy_policy_and_window_as_benign(tmp_path):
    now = NOW
    path = tmp_path / 'registration.json'
    worker._save(path, dict(domain=POLICY.domain, domain_id=42, version=1, checked_at=to_iso(now),
                            last_success_at=to_iso(now), expires_at=to_iso(EXPIRY),
                            never_expires=False, auto_renew=True, error_code='window'))
    registration = dnshe.registration(POLICY.domain, path, now)
    assert registration['error'] is None and registration['error_code'] is None
    assert registration['state'] == 'automatic'


def test_dto_exposes_pending_and_charge_state(tmp_path):
    now = NOW
    path = tmp_path / 'registration.json'
    worker._save(path, dict(domain=POLICY.domain, domain_id=42, version=1, checked_at=to_iso(now),
                            last_success_at=to_iso(now), expires_at=to_iso(EXPIRY),
                            never_expires=False, auto_renew=True,
                            pending={'previous': to_iso(EXPIRY)}))
    registration = dnshe.registration(POLICY.domain, path, now)
    assert registration['pending'] is True and registration['state'] == 'attention'
    assert registration['error_code'] == 'ambiguous'
    worker._save(path, dict(domain=POLICY.domain, domain_id=42, version=1, checked_at=to_iso(now),
                            last_success_at=to_iso(now), expires_at=to_iso(NEW_EXPIRY),
                            never_expires=False, auto_renew=True, charge_unconfirmed=True,
                            last_renewal={'at': to_iso(now), 'previous_expires_at': to_iso(EXPIRY),
                                          'expires_at': to_iso(NEW_EXPIRY), 'charged_amount': None,
                                          'charge_confirmed': False}))
    registration = dnshe.registration(POLICY.domain, path, now)
    assert registration['charge_unconfirmed'] is True and registration['warning']
    assert registration['last_renewal']['charge_confirmed'] is False
    assert registration['state'] == 'attention' and registration['auto_renew'] is True
