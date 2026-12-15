import { describe, expect, it } from 'vitest';
import {
  domainStatus,
  primaryEligible,
  renewalCopy,
  safeReason,
} from '../../src/admin/DomainsCard';
import type { DomainRegistration, PublicOrigin } from '../../src/lib/types';

function registration(patch: Partial<DomainRegistration> = {}): DomainRegistration {
  return {
    domain: 'radio.example',
    expiresAt: '2027-12-14T00:00:00.000Z',
    observedExpiresAt: null,
    neverExpires: false,
    autoRenew: null,
    checkedAt: new Date().toISOString(),
    lastSuccessAt: '2026-12-14T10:00:00.000Z',
    error: null,
    errorCode: null,
    state: 'automatic',
    renewedUntil: null,
    renewalWindowDays: null,
    pending: false,
    chargeUnconfirmed: false,
    warning: null,
    ...patch,
  };
}

describe('registration auto-renew copy', () => {
  it('shows an unconfigured or manual registration as not configured', () => {
    expect(renewalCopy(null, false).label).toBe('Не настроено');
    expect(renewalCopy(registration({ state: 'unconfigured', checkedAt: null }), false).label)
      .toBe('Не настроено');
    expect(renewalCopy(registration({ state: null, error: 'unconfigured', checkedAt: null }), false)
      .label).toBe('Не настроено');
    expect(renewalCopy(registration({ domain: null, state: null, checkedAt: null }), false).label)
      .toBe('Не настроено');
    expect(renewalCopy(registration({ state: 'manual', autoRenew: false, checkedAt: null }), false)
      .label).toBe('Не настроено');
  });

  it('does not present missing or stale observations as a current fact', () => {
    expect(renewalCopy(registration({ state: 'no_data', checkedAt: null }), false).label)
      .toBe('Нет свежих данных');
    expect(renewalCopy(registration({ checkedAt: null }), false).label)
      .toBe('Нет свежих данных');
    expect(renewalCopy(registration(), true).label).toBe('Нет свежих данных');
    expect(renewalCopy(registration({ state: 'stale' }), false).label)
      .toBe('Нет свежих данных');
  });

  it('keeps the real no_data DTO neutral instead of raising an alert', () => {
    const result = renewalCopy(registration({
      state: 'no_data',
      checkedAt: null,
      lastSuccessAt: null,
      error: 'Нет свежих данных DNSHE.',
      errorCode: 'unavailable',
      autoRenew: null,
    }), false);
    expect(result.label).toBe('Нет свежих данных');
    expect(result.error).toBeNull();
    expect(result.note).toBeNull();
  });

  it('reports a permanent registration as not requiring renewal', () => {
    expect(renewalCopy(registration({
      state: 'not_required', neverExpires: true, autoRenew: null,
    }), false).label).toBe('Продление не требуется');
    expect(renewalCopy(registration({
      state: 'not_required', neverExpires: true, autoRenew: null, checkedAt: null,
    }), false).label).toBe('Нет свежих данных');
  });

  it('reports an unconfirmed charge as attention with its concrete warning', () => {
    const warning = 'Продление выполнено, но бесплатность не подтверждена ответом DNSHE.';
    const result = renewalCopy(registration({
      state: 'attention', chargeUnconfirmed: true, warning,
    }), false);
    expect(result.label).toBe('Требует внимания');
    expect(result.note).toBe(warning);
    expect(result.error).toBeNull();

    const fallback = renewalCopy(registration({
      state: 'attention', chargeUnconfirmed: true, warning: null,
    }), false);
    expect(fallback.note).toContain('Бесплатность');
    expect(fallback.error).toBeNull();
  });

  it('surfaces a real registration error instead of the charge warning', () => {
    const result = renewalCopy(registration({
      state: 'attention',
      errorCode: 'credentials',
      error: 'DNSHE отклонил запрос. Проверьте доступ к API.',
      warning: 'Продление выполнено, но бесплатность не подтверждена ответом DNSHE.',
    }), false);
    expect(result.label).toBe('Требует внимания');
    expect(result.error).toContain('доступ к API');
  });

  it('treats a closed renewal window as enabled, not as an error', () => {
    for (const legacy of [
      { errorCode: 'window', error: null },
      { errorCode: null, error: 'window' },
      { errorCode: null, error: 'DNSHE пока не разрешает продление.' },
    ]) {
      const result = renewalCopy(registration({ state: 'automatic', ...legacy }), false);
      expect(result.label).toBe('Автопродление включено');
      expect(result.error).toBeNull();
    }
  });

  it('keeps the legacy enabled/disabled fallback', () => {
    expect(renewalCopy(registration({ state: null, autoRenew: true }), false).label)
      .toBe('Автопродление включено');
    expect(renewalCopy(registration({ state: null, autoRenew: false }), false).label)
      .toBe('Не настроено');
    const unsupported = renewalCopy(registration({
      state: null, error: 'renewal_unsupported', autoRenew: null,
    }), false);
    expect(unsupported.label).toBe('Не настроено');
    expect(unsupported.note).toContain('не поддерживается');
  });

  it('never lets a permanent domain hide a stale or failed read', () => {
    const attention = renewalCopy(registration({
      state: 'attention', neverExpires: true, errorCode: 'credentials',
      error: 'DNSHE отклонил запрос. Проверьте доступ к API.',
    }), false);
    expect(attention.label).toBe('Требует внимания');
    expect(attention.error).toContain('доступ к API');

    const stale = renewalCopy(registration({
      state: 'stale', neverExpires: true, checkedAt: null,
    }), false);
    expect(stale.label).toBe('Нет свежих данных');

    const legacyError = renewalCopy(registration({
      state: null, neverExpires: true, error: 'DNSHE отклонил запрос. Проверьте доступ к API.',
    }), false);
    expect(legacyError.label).toBe('Требует внимания');
  });
});

function origin(patch: Partial<PublicOrigin> = {}): PublicOrigin {
  return {
    id: 'radio.example',
    label: 'radio.example',
    origin: 'https://radio.example',
    primary: false,
    status: 'online',
    checkedAt: new Date().toISOString(),
    records: [
      { name: 'A', status: 'online', addresses: ['192.0.2.10'] },
      { name: 'AAAA', status: 'offline', addresses: [] },
    ],
    observers: [],
    httpsChecked: true,
    httpsStatusCode: 200,
    pageStatusCode: 200,
    dnsChecked: true,
    pageChecked: true,
    apiChecked: true,
    connectionChecked: true,
    httpsStatusChecked: true,
    certificateChecked: true,
    connectionStatus: 'ok',
    httpsError: null,
    dnsStatus: 'ok',
    dnsExpectedIpv4: '192.0.2.10',
    pageState: 'ok',
    apiState: 'ok',
    certificateExpiresAt: '2030-12-14T00:00:00.000Z',
    certificateStatus: 'valid',
    broadcast: null,
    ...patch,
  };
}

describe('origin status helpers', () => {
  it('allows promotion only for a fresh verified HTTPS page', () => {
    expect(primaryEligible(origin(), false)).toBe(true);
    expect(primaryEligible(origin({ checkedAt: null, status: 'unknown' }), false)).toBe(false);
    expect(primaryEligible(origin({ status: 'https_error' }), false)).toBe(false);
    expect(primaryEligible(origin({ pageStatusCode: 503, status: 'https_error' }), false)).toBe(false);
    expect(primaryEligible(origin({ httpsStatusCode: 502 }), false)).toBe(false);
    expect(primaryEligible(origin(), true)).toBe(false);
    expect(primaryEligible(origin({ certificateStatus: 'expiring' }), false)).toBe(true);
    expect(primaryEligible(origin({ certificateStatus: 'invalid' }), false)).toBe(false);
    expect(primaryEligible(origin({ certificateStatus: 'expired' }), false)).toBe(false);
    expect(primaryEligible(origin({ certificateStatus: null }), false)).toBe(false);
    expect(primaryEligible(origin({ certificateStatus: 'unknown' }), false)).toBe(false);
    expect(primaryEligible(origin({ checkedAt: '2020-01-01T00:00:00.000Z' }), false)).toBe(false);
    expect(primaryEligible(origin({ status: 'api_error', apiState: 'http_error' }), false)).toBe(false);
    expect(primaryEligible(origin({ apiState: 'http_error' }), false)).toBe(false);
    expect(primaryEligible(origin({ status: 'page_error', pageState: 'http_error' }), false)).toBe(false);
    expect(primaryEligible(origin({ pageState: 'unavailable' }), false)).toBe(false);
    expect(primaryEligible(origin({ dnsStatus: 'mismatch' }), false)).toBe(false);
    expect(primaryEligible(origin({ connectionStatus: 'error' }), false)).toBe(false);
    expect(primaryEligible(origin({ httpsError: 'certificate_invalid' }), false)).toBe(false);
  });

  it('fails closed when any structured probe is absent, damaged or unknown', () => {
    expect(primaryEligible(origin({ dnsChecked: false }), false)).toBe(false);
    expect(primaryEligible(origin({ pageChecked: false }), false)).toBe(false);
    expect(primaryEligible(origin({ apiChecked: false }), false)).toBe(false);
    expect(primaryEligible(origin({ connectionChecked: false }), false)).toBe(false);
    expect(primaryEligible(origin({ httpsStatusChecked: false }), false)).toBe(false);
    expect(primaryEligible(origin({ certificateChecked: false }), false)).toBe(false);
    expect(primaryEligible(origin({ connectionStatus: null }), false)).toBe(false);
    expect(primaryEligible(origin({ connectionStatus: 'unknown' }), false)).toBe(false);
    expect(primaryEligible(origin({ dnsStatus: 'unknown' }), false)).toBe(false);
    expect(primaryEligible(origin({ dnsExpectedIpv4: null }), false)).toBe(false);
    expect(primaryEligible(origin({ pageState: 'unknown' }), false)).toBe(false);
    expect(primaryEligible(origin({ apiState: 'unknown' }), false)).toBe(false);
    expect(primaryEligible(origin({ pageStatusCode: null }), false)).toBe(false);
    expect(primaryEligible(origin({ httpsStatusCode: null }), false)).toBe(false);
    expect(primaryEligible(origin({ certificateExpiresAt: null }), false)).toBe(false);
    expect(primaryEligible(origin({ certificateExpiresAt: '2020-01-01T00:00:00.000Z' }), false)).toBe(false);
  });

  it('names every provider failure reason instead of a generic line', () => {
    expect(safeReason('apex_a_mismatch')).toContain('apex');
    expect(safeReason('apex_address_unconfigured')).toContain('IPv4');
    expect(safeReason('ns_rrset_missing')).toContain('NS');
    expect(safeReason('soa_owner_mismatch')).toContain('SOA');
    expect(safeReason('unknown_reason')).toBe('Подробности проверки недоступны.');
  });

  it('shows an unknown result as not checked, not as a finished result', () => {
    expect(domainStatus(origin({ status: 'unknown' }), false)).toBe('Не проверено');
  });

  it('names page and API failures separately from HTTPS/certificate failures', () => {
    expect(domainStatus(origin({ status: 'page_error' }), false)).toBe('Ошибка страницы');
    expect(domainStatus(origin({ status: 'api_error' }), false)).toBe('Ошибка API');
    expect(domainStatus(origin({ status: 'https_error' }), false)).toBe('Ошибка HTTPS');
    expect(domainStatus(origin({ status: 'api_error' }), true)).toBe('Нет свежих данных');
  });
});
