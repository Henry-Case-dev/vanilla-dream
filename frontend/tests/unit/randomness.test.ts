import { describe, expect, it } from 'vitest';
import { normalizeAnuCheckResult, normalizeRandomnessStatus } from '../../src/lib/api';

const qrngPayload = {
  sources: {
    anu: {
      configured: true,
      state: 'rate_limited',
      availability: 'rate_limited',
      key_status: 'connected',
      buffered_bytes: 128,
      last_error: 'rate_limited',
      last_error_at: '2026-11-30T09:45:00+00:00',
      last_fallback: 'rate_limited',
      last_fallback_at: '2026-11-30T09:45:00+00:00',
      last_success_at: '2026-11-30T09:40:00+00:00',
      last_used_at: '2026-11-30T09:41:00+00:00',
    },
    lfdr: {
      configured: true,
      state: 'connected',
      availability: 'active_connected',
      buffered_bytes: 64,
      last_error: null,
      last_error_at: null,
      last_fallback: null,
      last_fallback_at: null,
      last_success_at: '2026-11-30T09:39:00+00:00',
      last_used_at: '2026-11-30T09:45:00+00:00',
    },
    local: {
      source: 'local',
      label: 'SystemRandom',
      configured: true,
      state: 'available',
      availability: 'available',
    },
  },
  key_status: 'connected',
  state: 'rate_limited',
  availability: 'rate_limited',
  last_used: { source: 'lfdr', at: '2026-11-30T09:45:00+00:00' },
  last_used_source: 'lfdr',
  last_used_source_label: 'LfDR',
  last_error: { source: 'anu', category: 'rate_limited', at: '2026-11-30T09:45:00+00:00' },
  active_source: 'lfdr',
  quota: {
    provider: 'anu',
    scope: 'key',
    scope_mode: 'global',
    per_station: false,
    shared: true,
    authoritative: true,
    limit: 100,
    used: 100,
    remaining: 0,
    fill_ratio: 1,
    fill_percent: 100,
    month: '2026-11',
    persisted: true,
    period: 'monthly',
    period_timezone: 'UTC',
    period_start: '2026-11-01T00:00:00+00:00',
    reset_at: '2026-12-01T00:00:00+00:00',
  },
  // Сервер не должен присылать ключ; нормализатор обязан его игнорировать.
  api_key: 'anu-secret-must-not-leak',
};

describe('normalizeRandomnessStatus', () => {
  it('maps the full QRNG status contract without exposing a key', () => {
    const status = normalizeRandomnessStatus(qrngPayload);
    expect(status.sources.anu).toEqual({
      configured: true,
      state: 'rate_limited',
      availability: 'rate_limited',
      keyStatus: 'connected',
      label: null,
      bufferedBytes: 128,
      lastError: 'rate_limited',
      lastErrorAt: '2026-11-30T09:45:00+00:00',
      lastFallback: 'rate_limited',
      lastFallbackAt: '2026-11-30T09:45:00+00:00',
      lastSuccessAt: '2026-11-30T09:40:00+00:00',
      lastUsedAt: '2026-11-30T09:41:00+00:00',
    });
    expect(status.sources.lfdr.state).toBe('connected');
    expect(status.keyStatus).toBe('connected');
    expect(status.availability).toBe('rate_limited');
    expect(status.lastUsed).toEqual({ source: 'lfdr', at: '2026-11-30T09:45:00+00:00' });
    expect(status.lastUsedSource).toBe('lfdr');
    expect(status.lastUsedSourceLabel).toBe('LfDR');
    expect(status.lastError).toEqual({
      source: 'anu',
      category: 'rate_limited',
      at: '2026-11-30T09:45:00+00:00',
    });
    expect(status.activeSource).toBe('lfdr');
    expect(status.quota).toEqual({
      provider: 'anu',
      scope: 'key',
      scopeMode: 'global',
      perStation: false,
      shared: true,
      authoritative: true,
      limit: 100,
      used: 100,
      remaining: 0,
      fillRatio: 1,
      fillPercent: 100,
      month: '2026-11',
      persisted: true,
      period: 'monthly',
      periodTimezone: 'UTC',
      periodStart: '2026-11-01T00:00:00+00:00',
      resetAt: '2026-12-01T00:00:00+00:00',
    });
    expect(JSON.stringify(status)).not.toContain('anu-secret-must-not-leak');
  });

  it('keeps an unknown state honest and rejects an unknown last source', () => {
    const status = normalizeRandomnessStatus({
      ...qrngPayload,
      last_used: { source: 'something_new', at: null },
      active_source: 'something_new',
      sources: {
        ...qrngPayload.sources,
        anu: { ...qrngPayload.sources.anu, configured: false, state: 'something_new' },
      },
    });
    expect(status.sources.anu.state).toBe('not_configured');
    expect(status.lastUsed.source).toBeNull();
    expect(status.activeSource).toBeNull();
    expect(
      normalizeRandomnessStatus({
        ...qrngPayload,
        sources: {
          ...qrngPayload.sources,
          anu: { ...qrngPayload.sources.anu, configured: true, state: 'something_new' },
        },
      }).sources.anu.state,
    ).toBe('unknown');
  });

  it('accepts a missing quota as null', () => {
    expect(normalizeRandomnessStatus({ ...qrngPayload, quota: null }).quota).toBeNull();
  });
});

describe('normalizeAnuCheckResult', () => {
  it('keeps the check outcome separate from the saved connection status', () => {
    const result = normalizeAnuCheckResult({
      ok: false,
      category: 'auth',
      cached: false,
      retryable: false,
      status: qrngPayload,
    });
    expect(result.ok).toBe(false);
    expect(result.category).toBe('auth');
    expect(result.retryable).toBe(false);
    expect(result.status.sources.anu.configured).toBe(true);
    expect(JSON.stringify(result)).not.toContain('anu-secret-must-not-leak');
  });
});
