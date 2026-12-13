"""Exercise the real worker against an isolated, stateful domain_hub transport."""

import json
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

from app import dnshe, dnshe_renew as worker
from app.util import to_iso


NOW = datetime(2027, 1, 1, tzinfo=timezone.utc)
POLICY = worker.Policy('radio.example.test', 42, ZoneInfo('UTC'), 60, NOW + timedelta(days=200))


@pytest.fixture
def registrar(tmp_path, monkeypatch):
    class Transport:
        path = tmp_path / 'registration.json'
        calls = []
        domain = dict(id=42, full_domain=POLICY.domain, status='active', never_expires=0,
                      expires_at='2027-03-02 00:00:00', renewal_price='0.00')
        http_status = 200
        write_status = 200
        charge = '0.00'
        lost = False
        paginated = False
        listed = None
        elapsed = timedelta()
        response_delay = timedelta()
        get_fields = {}
        list_fields = {}

        def request(self, method, url, body=None, headers=None):
            assert headers['X-API-Key'] and headers['X-API-Secret']
            self.calls.append(method)
            self.url = url
            if method == 'POST':
                assert url.endswith('&action=renew') and json.loads(body) == {'subdomain_id': 42}
                assert json.loads(self.path.read_text())['pending']['previous']
                with pytest.raises(BlockingIOError):
                    self.run()
                if self.write_status != 200:
                    self.data = dict(success=False, message='private upstream message')
                    if self.write_status == 422:
                        self.data['error_code'] = 'renewal_not_yet_available'
                    return
                previous = self.domain['expires_at']
                self.domain['expires_at'] = '2028-03-02 00:00:00'
                self.data = dict(success=True, subdomain_id=42, status='active', never_expires=0,
                                 previous_expires_at=previous, new_expires_at=self.domain['expires_at'],
                                 charged_amount=self.charge)
            elif '&action=list&' in url:
                more = self.paginated and 'cursor_id=0&' in url
                self.data = dict(success=True, subdomains=[] if more else [self.listed or self.domain],
                                 pagination=dict(has_more=more, next_cursor_id=14))
                self.data.update(self.list_fields)
            else:
                assert url.endswith('&action=get&subdomain_id=42')
                fields = self.domain.copy()
                if self.paginated:
                    fields.pop('expires_at')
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

        def run(self, now=NOW, policy=POLICY):
            return worker.run(self.path, policy, lambda: now + self.elapsed, True)

    fake = Transport()
    monkeypatch.setenv('DNSHE_API_KEY', 'synthetic')
    monkeypatch.setenv('DNSHE_API_SECRET', 'synthetic')
    monkeypatch.setattr(worker.http.client, 'HTTPSConnection', lambda host, timeout: fake)
    return fake


def test_free_window_reread_and_restart(registrar):
    registrar.path.parent.chmod(0o2750)
    registrar.paginated = True
    assert registrar.run(NOW - timedelta(seconds=1))['action'] == 'not_due'
    assert registrar.calls == ['GET'] * 3
    state = registrar.run()
    assert state['action'] == 'renewed' and state['charged_amount'] == 0
    assert registrar.calls[-4:] == ['POST', 'GET', 'GET', 'GET']
    assert registrar.run()['action'] == 'not_due'
    assert registrar.calls.count('POST') == 1
    assert registrar.path.stat().st_mode & 0o777 == 0o640
    assert registrar.path.stat().st_gid == registrar.path.parent.stat().st_gid
    dto = dnshe.registration(POLICY.domain, registrar.path, NOW)
    assert dto['expires_at'] == '2028-03-02T00:00:00.000Z' and dto['auto_renew'] is True
    assert dnshe.registration(POLICY.domain, registrar.path, NOW + timedelta(days=2))['auto_renew'] is None
    assert 'synthetic' not in registrar.path.read_text() and 'private upstream' not in registrar.path.read_text()


@pytest.mark.parametrize('fields,code', [({'status': 'RedemptionPeriod'}, 'state'),
    ({'renewal_price': '0.01'}, 'paid'), ({'never_expires': 1}, None),
    ({'full_domain': 'other.example.test'}, 'domain_mismatch'), ({'id': 43}, 'domain_mismatch'),
    ({'expires_at': '2026-12-31 23:59:59'}, 'state'), ({'never_expires': 'unknown'}, 'unverified')])
def test_never_send_unsafe_renewal(registrar, fields, code):
    registrar.domain.update(fields)
    assert registrar.run()['error_code'] == code
    assert registrar.calls == ['GET']


def test_no_verified_window_no_write(registrar):
    assert registrar.run(policy=replace(POLICY, verified_until=NOW))['error_code'] == 'policy'
    assert registrar.calls == ['GET']


def test_missing_policy_keeps_registration_visible_in_admin(registrar, env, admin, clock, monkeypatch):
    monkeypatch.setattr(env.app.state, 'settings', replace(env.settings, dns_domain=POLICY.domain,
                                                         dns_registration_file=registrar.path))
    assert registrar.run(clock.now(), replace(POLICY, verified_until=None))['error_code'] == 'policy'
    response = env.client.get('/api/admin/settings/origins')
    assert response.status_code == 200
    registration = response.json()['registration']
    assert registration['auto_renew'] is None
    assert registration['error'] == 'Условия бесплатного продления не подтверждены.'
    assert registration['expires_at'] == '2027-03-02T00:00:00.000Z'
    assert registrar.calls == ['GET']


def test_list_identity_requires_consistent_fields(registrar):
    registrar.paginated = True
    registrar.listed = dict(registrar.domain, subdomain='other', rootdomain='example.test')
    assert registrar.run()['error_code'] == 'domain_mismatch'
    registrar.listed.pop('full_domain')
    registrar.listed['subdomain'] = 'radio'
    assert registrar.run(NOW + timedelta(hours=2), replace(POLICY, free_days=30))['action'] == 'not_due'
    assert 'POST' not in registrar.calls


@pytest.mark.parametrize('lost,charge,code', [(True, 0, 'ambiguous'), (False, None, 'charge'), (False, 2, 'charge')])
def test_unconfirmed_cost_never_replays(registrar, lost, charge, code):
    registrar.lost, registrar.charge = lost, charge
    state = registrar.run()
    assert state['error_code'] == code and state['expires_at'].startswith('2028-03-02')
    assert registrar.calls == ['GET', 'GET', 'POST', 'GET']
    assert registrar.run(NOW + timedelta(days=1))['error_code'] == code
    assert registrar.calls == ['GET', 'GET', 'POST', 'GET', 'GET']


def test_retry_after_survives_restart(registrar):
    registrar.http_status = 429
    assert registrar.run()['retry_at'] == to_iso(NOW + timedelta(days=2))
    assert registrar.run(NOW + timedelta(days=1))['error_code'] == 'limited'
    assert registrar.calls == ['GET']
    registrar.http_status = 200
    assert registrar.run(NOW + timedelta(days=2))['action'] == 'renewed'


@pytest.mark.parametrize('status,reason', [(402, 'paid'), (403, 'state'), (422, 'window'), (429, 'limited')])
def test_renewal_refusal_preserves_term_and_reason(registrar, status, reason):
    registrar.write_status = status
    result = registrar.run()
    assert result['error_code'] == reason and 'pending' not in result
    dto = dnshe.registration(POLICY.domain, registrar.path, NOW)
    assert dto['expires_at'] == '2027-03-02T00:00:00.000Z'
    assert dto['auto_renew'] is None and dto['error'] and 'private' not in dto['error']
    registrar.run(NOW + timedelta(minutes=30))
    assert registrar.calls == ['GET', 'GET', 'POST']
    if status == 402:
        registrar.write_status = 200
        assert registrar.run(NOW + timedelta(days=1))['error_code'] == 'paid'
        assert registrar.calls == ['GET', 'GET', 'POST', 'GET']


@pytest.mark.parametrize('source', ['domain', 'listed', 'get_fields', 'list_fields'])
@pytest.mark.parametrize('field', ['renewal_price', 'renewal_cost', 'charged_amount'])
def test_cost_conflicts_in_each_response_block_post(registrar, source, field):
    registrar.paginated = True
    registrar.domain[field] = 0
    registrar.listed = registrar.domain.copy()
    getattr(registrar, source)[field] = '0.01'
    assert registrar.run()['error_code'] == 'paid'
    assert 'POST' not in registrar.calls


def test_complete_get_does_not_hide_list_cost(registrar):
    registrar.listed = dict(registrar.domain, renewal_price='unknown')
    assert registrar.run()['error_code']
    assert registrar.calls == ['GET', 'GET']


def test_no_quote_despite_previous_zero_charge(registrar):
    registrar.domain.pop('renewal_price')
    registrar.domain['charged_amount'] = 0
    assert registrar.run()['error_code'] == 'policy'
    assert registrar.calls == ['GET', 'GET']


@pytest.mark.parametrize('reason', ['state', 'policy', 'window'])
def test_revalidate_after_pending_saved(registrar, monkeypatch, reason):
    save = worker._save
    def delayed(path, state):
        save(path, state)
        if state.get('pending'):
            registrar.elapsed = timedelta(seconds=-1 if reason == 'window' else 2)

    monkeypatch.setattr(worker, '_save', delayed)
    if reason == 'state':
        registrar.domain['expires_at'] = '2027-01-02 00:00:02'
    policy = replace(POLICY, verified_until=NOW + timedelta(seconds=2)) if reason == 'policy' else POLICY
    result = registrar.run(policy=policy)
    assert result['error_code'] == reason and 'pending' not in result
    assert registrar.calls == ['GET', 'GET']


def test_retry_after_starts_at_receipt(registrar):
    registrar.response_delay = timedelta(seconds=5)
    registrar.write_status = 429
    assert registrar.run()['retry_at'] == '2027-01-03T00:00:15.000Z'
    registrar.elapsed = timedelta()
    registrar.run(NOW + timedelta(days=2, seconds=14))
    assert registrar.calls == ['GET', 'GET', 'POST']
