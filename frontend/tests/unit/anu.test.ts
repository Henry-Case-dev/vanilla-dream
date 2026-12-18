import { describe, expect, it } from 'vitest';
import {
  anuAvailabilityPresentation,
  anuAvailabilityReason,
  anuCurrentSource,
  anuKeyStatusPresentation,
  formatQuotaReset,
  quotaMeterModel,
} from '../../src/lib/anu';
import type { AnuSources, RandomnessQuota, StationAnuStatus } from '../../src/lib/types';

const quota: RandomnessQuota = {
  provider: 'anu',
  scope: 'key',
  scopeMode: 'global',
  perStation: false,
  shared: true,
  authoritative: true,
  limit: 100,
  used: 96,
  remaining: 4,
  fillRatio: 0.96,
  fillPercent: 96,
  month: '2026-12',
  persisted: true,
  period: 'monthly',
  periodTimezone: 'UTC',
  periodStart: '2026-12-01T00:00:00+00:00',
  resetAt: '2027-01-01T00:00:00+00:00',
};

const sources: AnuSources = {
  anu: {
    source: 'anu',
    label: 'ANU Quantum Numbers',
    configured: true,
    state: 'quota_exhausted',
    availability: 'quota_exhausted',
    bufferedBytes: 0,
    lastError: 'quota',
    lastErrorAt: null,
    lastSuccessAt: null,
    lastUsedAt: null,
    keyStatus: 'connected',
  },
  lfdr: {
    source: 'lfdr',
    label: 'LfDR',
    configured: true,
    state: 'connected',
    availability: 'active_connected',
    bufferedBytes: 0,
    lastError: null,
    lastErrorAt: null,
    lastSuccessAt: null,
    lastUsedAt: null,
    keyStatus: null,
  },
  local: {
    source: 'local',
    label: 'SystemRandom',
    configured: true,
    state: 'available',
    availability: 'available',
    bufferedBytes: 0,
    lastError: null,
    lastErrorAt: null,
    lastSuccessAt: null,
    lastUsedAt: null,
    keyStatus: null,
  },
};

describe('ANU status presentation', () => {
  it('separates key connection status from source availability', () => {
    expect(anuKeyStatusPresentation('connected')).toEqual({ label: 'Подключён', tone: 'is-live' });
    expect(anuKeyStatusPresentation('not_configured')).toEqual({ label: 'Не подключён', tone: 'is-idle' });
    expect(anuKeyStatusPresentation('key_rejected')).toEqual({ label: 'Ключ отклонён', tone: 'is-error' });
    expect(anuKeyStatusPresentation('unknown')).toEqual({ label: 'Не проверено', tone: 'is-pending' });

    expect(anuAvailabilityPresentation('active_connected')).toEqual({ label: 'Доступен', tone: 'is-live' });
    expect(anuAvailabilityPresentation('quota_exhausted')).toEqual({ label: 'Квота исчерпана', tone: 'is-warning' });
    expect(anuAvailabilityPresentation('rate_limited')).toEqual({
      label: 'Временное ограничение запроса',
      tone: 'is-warning',
    });
    expect(anuAvailabilityPresentation('temporarily_unavailable')).toEqual({
      label: 'Временно недоступен',
      tone: 'is-warning',
    });
    expect(anuAvailabilityPresentation('key_rejected')).toEqual({ label: 'Недоступен', tone: 'is-error' });
    expect(anuAvailabilityPresentation('not_configured')).toEqual({ label: 'Недоступен', tone: 'is-idle' });
    expect(anuAvailabilityReason('rate_limited')).toContain('ограничивает частоту запросов');
    expect(anuAvailabilityReason('quota_exhausted')).toContain('Месячная квота');
    expect(anuAvailabilityReason('active_connected')).toBeNull();
  });

  it('formats quota usage, reset date and full warning state', () => {
    expect(quotaMeterModel(quota)).toEqual({
      used: 96,
      limit: 100,
      text: '96/100',
      percent: 96,
      full: false,
      resetLabel: 'Сброс квоты: 1 января 2027',
    });
    expect(formatQuotaReset(quota)).toBe('Сброс квоты: 1 января 2027');
    const full = quotaMeterModel({ ...quota, used: 100, remaining: 0, fillRatio: 1, fillPercent: 100 });
    expect(full?.text).toBe('100/100');
    expect(full?.full).toBe(true);
    expect(full?.percent).toBe(100);
  });

  it('derives the current source from effective availability and fallback chain, not stale last source', () => {
    const base: StationAnuStatus = {
      mode: 'inherit',
      configured: true,
      ownConfigured: false,
      effectiveConfigured: true,
      keyStatus: 'connected',
      availability: 'quota_exhausted',
      state: 'quota_exhausted',
      lastCheckAt: null,
      lastUsedSource: 'anu',
      lastUsedSourceLabel: 'ANU Quantum Numbers',
      lastUsedAt: null,
      quota,
      sources,
      lastError: 'quota',
    };
    // Stale lastUsedSource=ANU must not claim ANU while quota is exhausted.
    expect(anuCurrentSource(base)).toBe('lfdr');
    expect(anuCurrentSource({ ...base, lastUsedSource: 'local' })).toBe('lfdr');
    expect(anuCurrentSource({ ...base, lastUsedSource: null })).toBe('lfdr');
    expect(
      anuCurrentSource({
        ...base,
        availability: 'key_rejected',
        lastUsedSource: 'anu',
      }),
    ).toBe('lfdr');
    expect(
      anuCurrentSource({
        ...base,
        availability: 'temporarily_unavailable',
        lastUsedSource: 'anu',
        sources: {
          ...sources,
          lfdr: { ...sources.lfdr, availability: 'temporarily_unavailable', state: 'error' },
        },
      }),
    ).toBe('local');
    // ANU available again wins over any stale fallback last source.
    expect(
      anuCurrentSource({
        ...base,
        availability: 'active_connected',
        lastUsedSource: 'lfdr',
      }),
    ).toBe('anu');
    // Configured local fallback can be disabled; missing/unknown data stays null.
    expect(
      anuCurrentSource({
        ...base,
        availability: 'temporarily_unavailable',
        sources: {
          ...sources,
          lfdr: { ...sources.lfdr, availability: 'temporarily_unavailable', state: 'error' },
          local: { ...sources.local, configured: false, availability: 'not_configured', state: 'not_configured' },
        },
      }),
    ).toBeNull();
    expect(
      anuCurrentSource({
        ...base,
        availability: 'unknown',
        configured: false,
        sources: null,
      }),
    ).toBeNull();
    expect(
      anuCurrentSource({
        ...base,
        availability: 'not_configured',
        configured: false,
        sources: null,
      }),
    ).toBe('local');
    expect(
      anuCurrentSource({
        ...base,
        configured: false,
        lastUsedSource: null,
        availability: 'not_configured',
      }),
    ).toBe('lfdr');
  });
});
