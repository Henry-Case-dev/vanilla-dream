import { describe, expect, it } from 'vitest';
import {
  normalizeStationRuntimeStatus,
  normalizeStationState,
} from '../../src/lib/api';
import {
  normalizePlaybackOperation,
  normalizeStationSyncInfo,
  normalizeSyncMutation,
} from '../../src/lib/apply-result';
import { deriveBroadcastControl } from '../../src/lib/station-lifecycle';
import { playlistAirState } from '../../src/lib/playlist-air';
import { describeStationStatus } from '../../src/lib/status';
import type { StationRuntimeStatus, StationState } from '../../src/lib/types';

const operationPayload = {
  operation_id: 'op_abc123',
  kind: 'playlist_play',
  phase: 'preparing_queue',
  desired: 'playing',
  playlist_id: 'p1',
  playlist_mode: 'now',
  started_from_stopped: true,
  accepted_revision: 7,
  required_applied_revision: 8,
  result_revision: null,
  outcome: null,
  created_at: '2026-12-16T02:50:06+00:00',
  updated_at: '2026-12-16T02:50:06+00:00',
  completed_at: null,
  error: null,
  superseded_by: null,
};

function state(patch: Partial<StationState> = {}): StationState {
  return {
    mode: 'playlist',
    selectedPlaylistId: 'p1',
    programPlaylistId: 'p1',
    effectiveSource: { kind: 'playlist', playlistId: 'p1', name: 'P1', reason: null },
    pendingSource: null,
    override: null,
    desired: 'playing',
    status: 'starting',
    reason: 'engine_starting',
    repeatGovernedBy: 'playlist',
    engineInstance: null,
    revision: 8,
    appliedRevision: 7,
    notice: null,
    diagnosticReason: null,
    ...patch,
  };
}

function runtime(patch: Partial<StationRuntimeStatus> = {}): StationRuntimeStatus {
  return {
    state: 'starting',
    status: 'starting',
    label: 'Запуск',
    reason: 'engine_starting',
    desired: 'playing',
    unitActive: true,
    unitState: 'active',
    mountPresent: true,
    statsAvailable: true,
    listeners: 0,
    bitrate: 128,
    hasCurrent: false,
    currentDuration: null,
    sourceHasTracks: true,
    futureCount: 2,
    audioReality: null,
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

function derive(patch: Partial<Parameters<typeof deriveBroadcastControl>[0]> = {}) {
  return deriveBroadcastControl({
    state: state(),
    hasNow: true,
    runtime: runtime(),
    pendingKind: null,
    forbidden: false,
    missing: false,
    connectionLost: false,
    loading: false,
    ...patch,
  });
}

describe('POLISH-16 playback operation normalization', () => {
  it('parses correlated operation phases, errors and supersede links', () => {
    const preparing = normalizePlaybackOperation(operationPayload);
    expect(preparing).toMatchObject({
      operationId: 'op_abc123',
      kind: 'playlist_play',
      phase: 'preparing_queue',
      playlistId: 'p1',
      startedFromStopped: true,
      acceptedRevision: 7,
      requiredAppliedRevision: 8,
    });
    expect(preparing?.error).toBeNull();

    const failed = normalizePlaybackOperation({
      ...operationPayload,
      phase: 'failed',
      outcome: 'failed',
      error: {
        code: 'engine_start_failed',
        message: 'Не удалось запустить движок. Проверьте службу и журнал.',
        retryable: true,
        error_id: 'err_1',
        correlation_id: 'req_1',
      },
      superseded_by: 'op_next',
    });
    expect(failed?.error).toMatchObject({
      code: 'engine_start_failed',
      retryable: true,
      errorId: 'err_1',
      correlationId: 'req_1',
    });
    expect(failed?.supersededBy).toBe('op_next');
    // Non-terminal operations never expose a terminal error.
    expect(
      normalizePlaybackOperation({
        ...operationPayload,
        phase: 'preparing_queue',
        error: { code: 'engine_sync_failed', message: 'x' },
      })?.error,
    ).toBeNull();
  });

  it('keeps operation fields on mutation/state/runtime snapshots and pending source', () => {
    const mutation = normalizeSyncMutation({
      engine_synced: false,
      application: 'pending',
      operation_id: 'op_abc123',
      phase: 'preparing_queue',
      active_operation: operationPayload,
      last_operation: operationPayload,
      server_time: '2026-12-16T02:50:06+00:00',
      sync: { pending: true, reason: 'engine_socket_pending', synced: false },
      state_revision: 9,
      applied_revision: 8,
    });
    expect(mutation.operationId).toBe('op_abc123');
    expect(mutation.phase).toBe('preparing_queue');
    expect(mutation.operation?.operationId).toBe('op_abc123');
    expect(mutation.activeOperation?.phase).toBe('preparing_queue');
    expect(mutation.sync?.pending).toBe(true);
    expect(mutation.sync?.reason).toBe('engine_socket_pending');
    expect(mutation.serverTime).toBe('2026-12-16T02:50:06+00:00');
    expect(isPendingApplication(mutation.application)).toBe(true);

    const normalizedState = normalizeStationState({
      ...state(),
      state_revision: 9,
      applied_revision: 8,
      server_time: '2026-12-16T02:50:06+00:00',
      pending_source: {
        playlist_id: 'p2',
        mode: 'playlist',
        requested_at: '2026-12-16T02:50:06+00:00',
        operation_id: 'op_next',
      },
      active_operation: operationPayload,
      last_operation: operationPayload,
      phase: 'preparing_queue',
      operation_id: 'op_abc123',
      sync: { pending: true, reason: 'preparing_queue' },
    });
    expect(normalizedState.activeOperation?.operationId).toBe('op_abc123');
    expect(normalizedState.lastOperation?.phase).toBe('preparing_queue');
    expect(normalizedState.pendingSource?.operationId).toBe('op_next');
    expect(normalizedState.sync?.pending).toBe(true);
    expect(normalizedState.serverTime).toBe('2026-12-16T02:50:06+00:00');

    const normalizedRuntime = normalizeStationRuntimeStatus({
      state: 'starting',
      status: 'starting',
      desired: 'playing',
      reason: 'engine_starting',
      state_revision: 9,
      applied_revision: 8,
      server_time: '2026-12-16T02:50:06+00:00',
      active_operation: operationPayload,
      sync: { pending: true },
    });
    expect(normalizedRuntime.stateRevision).toBe(9);
    expect(normalizedRuntime.activeOperation?.phase).toBe('preparing_queue');
    expect(normalizedRuntime.sync?.pending).toBe(true);
    expect(normalizeStationSyncInfo(null)).toBeNull();
  });
});

function isPendingApplication(value: string | null | undefined): boolean {
  return value === 'pending';
}

describe('POLISH-16 broadcast control phases', () => {
  it('does not turn a transient preparing/recovering operation error into fault', () => {
    const preparing = derive({
      state: state({
        status: 'error',
        reason: 'engine_sync_failed',
        activeOperation: normalizePlaybackOperation(operationPayload),
      }),
      runtime: runtime({ state: 'error', reason: 'engine_sync_failed' }),
      pendingKind: 'start',
      pendingStartedFromStopped: true,
      operationPhase: 'preparing_queue',
      syncPending: true,
    });
    expect(preparing.kind).toBe('starting');
    expect(preparing.mainLabel).toBe('Запускается…');
    expect(preparing.hint).toContain('подтверждения');

    const recovering = derive({
      state: state({
        status: 'error',
        reason: 'engine_unavailable',
        activeOperation: { ...normalizePlaybackOperation(operationPayload)!, phase: 'recovering' },
      }),
      runtime: runtime({ state: 'error', reason: 'engine_unavailable' }),
      operationPhase: 'recovering',
    });
    expect(recovering.kind).toBe('starting');
    expect(recovering.mainLabel).toBe('Восстанавливается…');
  });

  it('shows unknown with refresh for lost/unconfirmed results, never a false error', () => {
    const unknown = derive({
      pendingKind: 'start',
      pendingUnknown: true,
      operationPhase: 'unknown',
    });
    expect(unknown.kind).toBe('unknown');
    expect(unknown.mainLabel).toBe('Состояние уточняется');
    expect(unknown.showRefresh).toBe(true);
    expect(unknown.mainAction).toBe('none');
  });

  it('shows a real failed operation as fault with retry and stop', () => {
    const failed = derive({
      state: state({ status: 'error', reason: 'engine_unavailable' }),
      runtime: runtime({ state: 'error', reason: 'engine_unavailable' }),
      operationPhase: 'recovering',
      syncPending: false,
    });
    // Recovering without terminal failure stays non-final.
    expect(failed.kind).toBe('starting');

    const terminal = derive({
      state: state({ status: 'error', reason: 'engine_unavailable' }),
      runtime: runtime({ state: 'error', reason: 'engine_unavailable' }),
      operationPhase: null,
      syncPending: false,
    });
    expect(terminal.kind).toBe('fault');
    expect(terminal.mainAction).toBe('retry');
    expect(terminal.showSecondaryStop).toBe(true);
  });

  it('treats an active server operation phase unknown as non-final recovery, not client unknown', () => {
    const unknownOp = {
      ...normalizePlaybackOperation(operationPayload)!,
      phase: 'unknown' as const,
    };
    const serverRecovering = derive({
      state: state({
        status: 'starting',
        reason: 'recovering',
        activeOperation: unknownOp,
      }),
      runtime: runtime({ state: 'starting', reason: 'recovering' }),
      operationPhase: 'unknown',
      pendingUnknown: false,
    });
    expect(serverRecovering.kind).toBe('starting');
    expect(serverRecovering.mainLabel).toBe('Восстанавливается…');
    expect(serverRecovering.mainDisabled).toBe(true);
    expect(serverRecovering.mainAction).toBe('none');
    expect(serverRecovering.showSecondaryStop).toBe(true);
    expect(serverRecovering.showRefresh).toBe(false);
    expect(serverRecovering.hintKind).toBe('starting');
    expect(serverRecovering.hint).toContain('восстанавливается');

    // Legacy/raw error snapshot with an active unknown operation is still
    // non-terminal recovery, never a final fault or on-air.
    const rawErrorUnknown = derive({
      state: state({
        status: 'error',
        reason: 'engine_sync_failed',
        activeOperation: unknownOp,
      }),
      runtime: runtime({ state: 'error', reason: 'engine_sync_failed' }),
      operationPhase: 'unknown',
      pendingUnknown: false,
    });
    expect(rawErrorUnknown.kind).toBe('starting');
    expect(rawErrorUnknown.mainLabel).toBe('Восстанавливается…');

    const serverStarting = derive({
      state: state({
        status: 'starting',
        reason: 'engine_starting',
        activeOperation: unknownOp,
      }),
      runtime: runtime({ state: 'starting', reason: 'engine_starting' }),
      operationPhase: 'unknown',
      pendingUnknown: false,
    });
    expect(serverStarting.kind).toBe('starting');
    expect(serverStarting.mainLabel).toBe('Запускается…');
    expect(serverStarting.showRefresh).toBe(false);

    // Client-side unknown result (lost response/timeout) keeps the honest
    // neutral unknown state even when the server snapshot is non-final.
    const clientUnknown = derive({
      state: state({
        status: 'starting',
        reason: 'recovering',
        activeOperation: unknownOp,
      }),
      runtime: runtime({ state: 'starting', reason: 'recovering' }),
      pendingKind: 'start',
      pendingUnknown: true,
      operationPhase: 'unknown',
    });
    expect(clientUnknown.kind).toBe('unknown');
    expect(clientUnknown.mainLabel).toBe('Состояние уточняется');
    expect(clientUnknown.showRefresh).toBe(true);

    // No active operation + real terminal error stays a fault with retry.
    const terminal = derive({
      state: state({ status: 'error', reason: 'engine_sync_failed' }),
      runtime: runtime({ state: 'error', reason: 'engine_sync_failed' }),
      operationPhase: null,
      pendingUnknown: false,
    });
    expect(terminal.kind).toBe('fault');
    expect(terminal.mainAction).toBe('retry');
  });

  it('keeps playlist air starting/recovering for an active unknown operation snapshot', () => {
    const op = normalizePlaybackOperation({ ...operationPayload, phase: 'unknown' })!;
    expect(
      playlistAirState({
        playlistId: 'p1',
        state: state({
          status: 'starting',
          reason: 'recovering',
          activeOperation: op,
          sync: { pending: true, reason: 'unknown', since: null, attempts: 0, nextRetry: null, synced: false },
        }),
        now: null,
      }),
    ).toBe('starting');
  });

  it('uses a neutral recovering copy without exposing a final error reason', () => {
    const view = describeStationStatus('starting', 'recovering');
    expect(view.label).toBe('Эфир восстанавливается…');
    expect(view.tone).toBe('pending');
    expect(view.isProblem).toBe(false);
  });

  it('keeps a recovering operation on the playlist page non-terminal even if status briefly reports error', () => {
    const op = normalizePlaybackOperation(operationPayload);
    expect(op).not.toBeNull();
    const recovering = state({
      status: 'error',
      reason: 'engine_sync_failed',
      activeOperation: { ...op!, phase: 'recovering' },
      sync: { pending: true, reason: 'recovering', since: null, attempts: 1, nextRetry: null, synced: false },
    });
    expect(playlistAirState({ playlistId: 'p1', state: recovering, now: null })).toBe('starting');
    expect(
      playlistAirState({
        playlistId: 'p1',
        state: state({ status: 'error', reason: 'engine_unavailable' }),
        now: null,
      }),
    ).toBe('error');
  });
});
