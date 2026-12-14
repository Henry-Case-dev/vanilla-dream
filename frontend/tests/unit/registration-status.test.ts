import { describe, expect, it } from 'vitest';
import { renewalCopy } from '../../src/admin/DomainsCard';
import type { DomainRegistration } from '../../src/lib/types';

function registration(patch: Partial<DomainRegistration> = {}): DomainRegistration {
  return {
    domain: 'radio.example',
    expiresAt: '2027-12-14T00:00:00.000Z',
    observedExpiresAt: null,
    neverExpires: false,
    autoRenew: null,
    checkedAt: '2026-12-14T10:00:00.000Z',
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

  it('reports a permanent registration as not requiring renewal', () => {
    expect(renewalCopy(registration({
      state: 'not_required', neverExpires: true, autoRenew: null, checkedAt: null,
    }), false).label).toBe('Продление не требуется');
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
});
