import { describe, expect, it } from 'vitest';
import {
  normalizePlatformOperation,
  normalizePlatformServices,
  normalizeStationRuntimeStatus,
} from '../../src/lib/api';
import { deriveBroadcastControl } from '../../src/lib/station-lifecycle';
import { operationStatusKind } from '../../src/lib/platform-ops';
import type { StationRuntimeStatus, StationState } from '../../src/lib/types';

function state(patch: Partial<StationState> = {}): StationState {
  return {
    mode: 'playlist',
    selectedPlaylistId: 'p1',
    programPlaylistId: 'p1',
    effectiveSource: { kind: 'playlist', playlistId: 'p1', name: 'P1', reason: null },
    pendingSource: null,
    override: null,
    desired: 'playing',
    status: 'on_air',
    reason: 'playing',
    repeatGovernedBy: 'playlist',
    engineInstance: null,
    revision: 1,
    appliedRevision: 1,
    notice: null,
    diagnosticReason: null,
    ...patch,
  };
}

function runtime(patch: Partial<StationRuntimeStatus> = {}): StationRuntimeStatus {
  return {
    state: 'on_air',
    status: 'on_air',
    label: 'В эфире',
    reason: 'playing',
    desired: 'playing',
    unitActive: true,
    unitState: 'active',
    mountPresent: true,
    statsAvailable: true,
    listeners: 0,
    bitrate: 128,
    hasCurrent: true,
    currentDuration: 120,
    sourceHasTracks: true,
    futureCount: 2,
    audioReality: true,
    recoveryPending: false,
    recoveryBlocked: false,
    maintenance: false,
    maintenanceState: 'normal',
    maintenanceSince: null,
    maintenanceReason: null,
    since: null,
    lastStart: null,
    lastError: null,
    lastErrorId: null,
    lastErrorCorrelationId: null,
    queue: null,
    ...patch,
  };
}

function derive(patch: {
  state?: StationState | null;
  runtime?: StationRuntimeStatus | null;
  pendingKind?: 'start' | 'stop' | 'retry' | 'playlist' | null;
  pendingStartedFromStopped?: boolean;
  forbidden?: boolean;
  missing?: boolean;
  connectionLost?: boolean;
  loading?: boolean;
} = {}) {
  const resolvedState = 'state' in patch ? patch.state ?? null : state();
  return deriveBroadcastControl({
    state: resolvedState,
    hasNow: resolvedState !== null,
    runtime: 'runtime' in patch ? patch.runtime ?? null : runtime(),
    pendingKind: patch.pendingKind ?? null,
    pendingStartedFromStopped: patch.pendingStartedFromStopped,
    forbidden: patch.forbidden ?? false,
    missing: patch.missing ?? false,
    connectionLost: patch.connectionLost ?? false,
    loading: patch.loading ?? false,
  });
}

describe('USABILITY-14 broadcast control matrix', () => {
  it('starts when stopped with an available source and stops when on air', () => {
    const stopped = derive({
      state: state({ desired: 'stopped', status: 'off', reason: 'stopped_by_owner' }),
      runtime: runtime({ state: 'off', desired: 'stopped', sourceHasTracks: true }),
    });
    expect(stopped.kind).toBe('stopped');
    expect(stopped.mainLabel).toBe('Запустить эфир');
    expect(stopped.mainTone).toBe('start');
    expect(stopped.mainDisabled).toBe(false);

    const live = derive();
    expect(live.kind).toBe('on_air');
    expect(live.mainLabel).toBe('Остановить эфир');
    expect(live.mainTone).toBe('stop');
    expect(live.mainDisabled).toBe(false);
  });

  it('disables start for an empty source with concrete links, but keeps stop for active empty source', () => {
    const stoppedEmpty = derive({
      state: state({ desired: 'stopped', status: 'off', reason: 'stopped_by_owner' }),
      runtime: runtime({ state: 'off', desired: 'stopped', sourceHasTracks: false }),
    });
    expect(stoppedEmpty.kind).toBe('empty_source');
    expect(stoppedEmpty.mainDisabled).toBe(true);
    expect(stoppedEmpty.hintKind).toBe('empty');
    expect(stoppedEmpty.showSourceLinks).toBe(true);

    const activeEmpty = derive({
      state: state({ status: 'no_music', reason: 'playlist_empty' }),
      runtime: runtime({ state: 'no_music', reason: 'playlist_empty', sourceHasTracks: false }),
    });
    expect(activeEmpty.kind).toBe('on_air');
    expect(activeEmpty.mainLabel).toBe('Остановить эфир');
    expect(activeEmpty.mainDisabled).toBe(false);
    expect(activeEmpty.hintKind).toBe('source-empty');
  });

  it('shows starting and stopping with secondary stop/cancel and no duplicate start', () => {
    const starting = derive({
      state: state({ status: 'starting', reason: 'engine_starting' }),
      runtime: runtime({ state: 'starting', reason: 'engine_starting' }),
      pendingKind: 'start',
    });
    expect(starting.kind).toBe('starting');
    expect(starting.mainLabel).toBe('Запускается…');
    expect(starting.mainDisabled).toBe(true);
    expect(starting.showSecondaryStop).toBe(true);

    const stopping = derive({
      state: state(),
      pendingKind: 'stop',
    });
    expect(stopping.kind).toBe('stopping');
    expect(stopping.mainLabel).toBe('Останавливается…');
    expect(stopping.mainDisabled).toBe(true);
    expect(stopping.showSecondaryStop).toBe(false);
  });

  it('offers product retry and stop for a fault with desired=playing', () => {
    const fault = derive({
      state: state({ status: 'error', reason: 'engine_unavailable' }),
      runtime: runtime({ state: 'error', reason: 'engine_unavailable' }),
    });
    expect(fault.kind).toBe('fault');
    expect(fault.mainAction).toBe('retry');
    expect(fault.mainLabel).toBe('Повторить запуск');
    expect(fault.showSecondaryStop).toBe(true);
    expect(fault.secondaryStopLabel).toBe('Остановить эфир');
  });

  it('does not invent stopped/on_air when data is missing, connection is lost, or access is closed', () => {
    const noData = derive({ state: null, runtime: null, loading: true });
    expect(noData.kind).toBe('unknown');
    expect(noData.mainLabel).toBe('Состояние уточняется');
    expect(noData.mainDisabled).toBe(true);

    const lost = derive({ connectionLost: true });
    expect(lost.kind).toBe('unknown');
    expect(lost.showRefresh).toBe(true);
    expect(lost.mainLabel).not.toBe('Остановить эфир');
    expect(lost.mainLabel).not.toBe('Запустить эфир');

    const forbidden = derive({ forbidden: true });
    expect(forbidden.kind).toBe('forbidden');
    expect(forbidden.mainAction).toBe('none');

    const missing = derive({ missing: true });
    expect(missing.kind).toBe('missing');
    expect(missing.mainAction).toBe('none');
  });

  it('shows maintenance instead of a false on_air or stopped control', () => {
    const maintenance = derive({
      runtime: runtime({ maintenance: true, maintenanceState: 'maintenance' }),
    });
    expect(maintenance.kind).toBe('maintenance');
    expect(maintenance.mainDisabled).toBe(true);
    expect(maintenance.mainLabel).toBe('Обслуживание');
    expect(maintenance.showSecondaryStop).toBe(true);

    const fromState = derive({
      state: state({
        status: 'off',
        reason: 'maintenance',
        desired: 'playing',
        maintenance: true,
        maintenanceState: 'maintenance',
      }),
      runtime: runtime({
        state: 'off',
        reason: 'maintenance',
        maintenance: true,
        maintenanceState: 'maintenance',
      }),
    });
    expect(fromState.kind).toBe('maintenance');
    expect(fromState.showSecondaryStop).toBe(true);
  });
});

describe('USABILITY-14 platform services normalizer', () => {
  it('reads stations, maintenance and platform operation', () => {
    const payload = normalizePlatformServices({
      services: [
        {
          id: 'icecast',
          label: 'Icecast',
          state: 'active',
          state_label: 'Работает',
        },
      ],
      stations: [
        {
          id: 'st_abc',
          slug: 'alpha',
          name: 'Alpha',
          desired_state: 'playing',
          observed_state: 'on_air',
          backend: { unit: 'be.service', status: 'active' },
          engine: { unit: 'lq.service', status: 'inactive' },
          maintenance: true,
          maintenance_state: 'active',
        },
      ],
      maintenance: { active: true, station_ids: ['st_abc'] },
      platform_operation: {
        operation_id: 'op_1',
        scope: 'all_radio',
        action: 'restart_radio',
        status: 'running',
        affected_stations: ['Alpha'],
        started_at: '2026-12-15T10:00:00Z',
      },
    });
    expect(payload.services).toHaveLength(1);
    expect(payload.stations).toHaveLength(1);
    expect(payload.stations[0]).toMatchObject({
      id: 'st_abc',
      name: 'Alpha',
      backend: { status: 'active' },
      engine: { status: 'inactive' },
      maintenance: true,
      maintenanceState: 'active',
    });
    expect(payload.maintenance).toBe(true);
    expect(payload.maintenanceStationIds).toEqual(['st_abc']);
    expect(payload.platformOperation?.operationId).toBe('op_1');
    expect(payload.platformOperation?.status).toBe('running');
  });

  it('keeps legacy services payload valid without stations or operation', () => {
    const payload = normalizePlatformServices({
      services: [
        { id: 'gateway', label: 'Gateway', state: 'active', state_label: 'Работает' },
      ],
      last_start: '2026-12-15T10:00:00Z',
      last_error: null,
    });
    expect(payload.stations).toEqual([]);
    expect(payload.maintenance).toBe(false);
    expect(payload.maintenanceStationIds).toEqual([]);
    expect(payload.platformOperation).toBeNull();
    expect(payload.services[0]?.id).toBe('gateway');
  });

  it('normalizes operation status kinds and runtime maintenance fields', () => {
    expect(operationStatusKind('running')).toBe('active');
    expect(operationStatusKind('completed')).toBe('success');
    expect(operationStatusKind('failed')).toBe('failure');
    expect(
      normalizePlatformOperation({
        operation_id: 'op_2',
        status: 'failed',
        error: 'err',
        error_id: 'err_1',
        affected_stations: [{ name: 'Beta' }],
      }),
    ).toMatchObject({
      operationId: 'op_2',
      status: 'failed',
      errorId: 'err_1',
      affectedStations: ['Beta'],
    });
    const status = normalizeStationRuntimeStatus({
      state: 'off',
      status: 'off',
      desired: 'stopped',
      maintenance: true,
      maintenance_state: 'active',
    });
    expect(status.maintenance).toBe(true);
    expect(status.maintenanceState).toBe('active');
  });
});
