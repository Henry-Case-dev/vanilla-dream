import { describe, expect, it } from 'vitest';
import {
  normalizeStationConfig,
  normalizePlatformDefaults,
  normalizeBackupItem,
  normalizePlatformDiskSettings,
  ApiError,
} from '../../src/lib/api';
import {
  isFailedSync,
  isPendingSync,
  isStaleStateError,
  normalizeApplyResults,
  normalizeBackupDeleteResult,
  normalizeBackupRestoreResult,
  normalizePlatformEffectiveApply,
  normalizeRuntimeApply,
  normalizeSyncMutation,
} from '../../src/lib/apply-result';

describe('runtime_apply and apply_results normalization', () => {
  it('keeps runtime_apply failure/restart from station config', () => {
    const base = {
      slug: 'radio',
      name: 'Radio',
      revision: 2,
      effective: { bitrate: 192, timezone: 'UTC', transition: 'after_track' },
      anu: { mode: 'inherit', own_configured: false, effective_configured: false, state: 'not_configured' },
    };
    const failed = normalizeStationConfig({
      ...base,
      runtime_apply: { applied: false, error: 'unreachable', error_id: 'err_apply_1', status_code: 502 },
    });
    expect(failed.runtimeApply).toMatchObject({
      applied: false,
      error: 'unreachable',
      errorId: 'err_apply_1',
      statusCode: 502,
      restartRequired: null,
    });
    const restart = normalizeStationConfig({
      ...base,
      runtime_apply: {
        applied: true,
        status_code: 200,
        response: { ok: true, applied: true, restart_required: true },
      },
    });
    expect(restart.runtimeApply?.applied).toBe(true);
    expect(restart.runtimeApply?.restartRequired).toBe(true);
  });

  it('summarizes partial, failed and restart-required platform applies with station names', () => {
    const partial = normalizeApplyResults({
      apply_results: [
        { station_id: 'st_a', slug: 'a', name: 'Радио A', applied: true },
        { station_id: 'st_b', slug: 'b', name: 'Радио B', applied: false, error: 'unreachable' },
      ],
    });
    expect(partial?.status).toBe('partial');
    expect(partial?.appliedCount).toBe(1);
    expect(partial?.total).toBe(2);
    expect(partial?.failed[0]?.name).toBe('Радио B');
    expect(partial?.failed[0]?.error).toBe('unreachable');

    const failed = normalizeApplyResults({
      apply_results: [
        { station_id: 'st_a', slug: 'a', name: 'Радио A', applied: false, error: 'station_rejected' },
      ],
    });
    expect(failed?.status).toBe('failed');

    const restart = normalizeApplyResults({
      apply_results: [{ station_id: 'st_a', slug: 'a', name: 'Радио A', applied: true }],
      restart_stations: ['a'],
      restart_required: true,
    });
    expect(restart?.status).toBe('restart_required');
    expect(restart?.restartStations).toEqual(['a']);

    const defaults = normalizePlatformDefaults({
      bitrate: 192,
      timezone: 'UTC',
      transition: 'after_track',
      revision: 3,
      apply_results: [{ slug: 'a', name: 'Радио A', applied: false, error: 'unreachable' }],
    });
    expect(defaults.applyResults?.status).toBe('failed');
  });

  it('normalizes backup delete/restore runtime and cancelling status', () => {
    expect(normalizeBackupDeleteResult({ ok: true, cancelling: true }).cancelling).toBe(true);
    expect(normalizeBackupDeleteResult({ ok: true, cancelling: true }).deleted).toBe(false);
    expect(normalizeBackupDeleteResult({ ok: true }).deleted).toBe(true);

    const restore = normalizeBackupRestoreResult({
      ok: true,
      runtime: { applied: false, error: 'restart_failed' },
      effective_settings_push: { applied: false, error: 'unreachable' },
    });
    expect(restore.runtime?.applied).toBe(false);
    expect(restore.runtime?.error).toBe('restart_failed');
    expect(restore.effectiveSettingsPush?.error).toBe('unreachable');

    const cancelling = normalizeBackupItem({ id: 'bk1', state: 'cancelling' });
    expect(cancelling?.status).toBe('cancelling');
  });

  it('parses engine_synced/application and stale-state conflicts honestly', () => {
    expect(normalizeSyncMutation({ engine_synced: false, application: 'pending', state_revision: 4 })).toMatchObject({
      engineSynced: false,
      application: 'pending',
      stateRevision: 4,
    });
    expect(isPendingSync({ engineSynced: false, application: null })).toBe(true);
    expect(isPendingSync({ engineSynced: null, application: 'pending' })).toBe(true);
    expect(isPendingSync({ engineSynced: true, application: 'applied' })).toBe(false);
    expect(isFailedSync({ application: 'error', error: 'engine_sync_failed' })).toBe(true);
    expect(isFailedSync({ application: 'error', error: null })).toBe(true);
    expect(isPendingSync({ application: 'error', engineSynced: false })).toBe(false);
    expect(isStaleStateError(new ApiError(409, 'stale', 'stale_state'))).toBe(true);
    expect(isStaleStateError(new ApiError(409, 'other', 'other'))).toBe(false);
    expect(isStaleStateError(new ApiError(422, 'stale', 'stale_state'))).toBe(false);
  });

  it('normalizes platform effective-settings apply with applied/failed/restart lists', () => {
    const partial = normalizePlatformEffectiveApply({
      ok: false,
      apply_results: [
        { station_id: 'st_a', slug: 'a', name: 'Радио A', applied: true },
        { station_id: 'st_b', slug: 'b', name: 'Радио B', applied: false, error: 'unreachable' },
      ],
      applied_stations: ['a'],
      failed: [{ slug: 'b', name: 'Радио B', error: 'unreachable' }],
    });
    expect(partial.ok).toBe(false);
    expect(partial.applyResults?.status).toBe('partial');
    expect(partial.appliedStations).toEqual(['a']);
    expect(partial.applyResults?.failed[0]?.slug).toBe('b');

    const restart = normalizePlatformEffectiveApply({
      ok: true,
      apply_results: [
        { slug: 'a', name: 'Радио A', applied: true, restart_required: true },
        { slug: 'b', name: 'Радио B', applied: true },
      ],
      applied_stations: ['a', 'b'],
      restart_required: true,
      restart_stations: ['a'],
    });
    expect(restart.ok).toBe(true);
    expect(restart.restartRequired).toBe(true);
    expect(restart.restartStations).toEqual(['a']);
    expect(restart.applyResults?.status).toBe('restart_required');

    const failedOnly = normalizePlatformEffectiveApply({
      ok: false,
      applied_stations: [],
      failed: [{ slug: 'a', name: 'Радио A', error: 'unreachable' }],
      error_id: 'err_platform_1',
    });
    expect(failedOnly.ok).toBe(false);
    expect(failedOnly.errorId).toBe('err_platform_1');
    expect(failedOnly.applyResults?.status).toBe('failed');
  });

  it('reads minimum reserve from platform disk settings', () => {
    const settings = normalizePlatformDiskSettings({
      reserve_bytes: 3 * 1024 ** 3,
      min_reserve_bytes: 512 * 1024 ** 2,
      default_reserve_bytes: 3 * 1024 ** 3,
    });
    expect(settings.minReserveBytes).toBe(512 * 1024 ** 2);
    expect(normalizeRuntimeApply(null)).toBeNull();
  });
});
