import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
} from 'react';
import type { ReactNode } from 'react';
import { useLive, effectiveControl } from './live';
import { useAuth } from './auth';
import { useAudio } from './audio';
import { useToast } from '../components/Toasts';
import {
  ApiError,
  api,
  apiErrorDiagnosticIds,
  errorMessage,
} from './api';
import { notifyDataChanged, useDataChanged } from './refresh';
import { safeErrorText } from './error-text';
import { isFailedSync, isPendingSync } from './apply-result';
import { describeStationStatus } from './status';
import type { StatusPresentation } from './status';
import { playlistRecoveryNotice } from './playlist-air';
import type {
  PlaybackMode,
  PlaybackOperation,
  PlaybackOperationPhase,
  StationRuntimeStatus,
  StationState,
  StationStatus,
  StationActionResult,
  SyncMutationResult,
} from './types';

export type BroadcastKind =
  | 'forbidden'
  | 'missing'
  | 'unknown'
  | 'maintenance'
  | 'stopped'
  | 'empty_source'
  | 'starting'
  | 'on_air'
  | 'stopping'
  | 'fault';

export type BroadcastMainAction = 'start' | 'stop' | 'retry' | 'none';
export type BroadcastMainIcon = 'play' | 'square' | 'loader' | 'refresh' | 'rotate' | 'shield';

export interface BroadcastControl {
  kind: BroadcastKind;
  mainAction: BroadcastMainAction;
  mainLabel: string;
  mainIcon: BroadcastMainIcon;
  mainTone: 'start' | 'stop' | 'neutral' | 'warning';
  mainDisabled: boolean;
  mainLoading: boolean;
  /** Дополнительная остановка/отмена запуска рядом с основной кнопкой. */
  showSecondaryStop: boolean;
  secondaryStopLabel: string;
  /** Кнопка «Обновить» для неизвестного/потерянного состояния. */
  showRefresh: boolean;
  hint: string | null;
  hintKind: 'empty' | 'fault' | 'maintenance' | 'unknown' | 'starting' | 'source-empty' | 'auto' | null;
  showSourceLinks: boolean;
}

export interface BroadcastControlInput {
  state: StationState | null;
  hasNow: boolean;
  runtime: StationRuntimeStatus | null;
  pendingKind: PendingKind | null;
  pendingStartedFromStopped?: boolean;
  pendingUnknown?: boolean;
  operationPhase?: PlaybackOperationPhase | null;
  syncPending?: boolean;
  forbidden: boolean;
  missing: boolean;
  connectionLost: boolean;
  loading: boolean;
}

const EMPTY_SOURCE_REASONS = new Set([
  'library_empty',
  'playlist_empty',
  'playlist_exhausted',
  'no_source',
]);
const FAULT_REASONS = new Set([
  'engine_unavailable',
  'engine_sync_failed',
  'playback_stalled',
  'audio_silent',
]);

function isFaultState(
  status: StationStatus,
  reason: string | null,
  runtime: StationRuntimeStatus | null,
  audioSilent: boolean,
  recoveryBlocked: boolean,
): boolean {
  if (status === 'error') return true;
  if (recoveryBlocked || audioSilent) return true;
  if (reason && FAULT_REASONS.has(reason)) return true;
  if (
    status === 'no_music' &&
    reason &&
    !EMPTY_SOURCE_REASONS.has(reason) &&
    reason !== 'engine_starting'
  ) {
    return true;
  }
  if (runtime?.state === 'error') return true;
  return false;
}

/**
 * Единая матрица основного действия эфира (§2.2) для Обзора и страницы
 * плейлиста. Опирается на серверное состояние, runtime и активную операцию;
 * не выводит on_air/stopped из одного HTTP-ответа.
 */
export function deriveBroadcastControl(input: BroadcastControlInput): BroadcastControl {
  const {
    state,
    hasNow,
    runtime,
    pendingKind,
    pendingStartedFromStopped = false,
    pendingUnknown = false,
    operationPhase = null,
    syncPending = false,
    forbidden,
    missing,
    connectionLost,
    loading,
  } = input;

  if (forbidden) {
    return {
      kind: 'forbidden',
      mainAction: 'none',
      mainLabel: 'Доступ отозван',
      mainIcon: 'shield',
      mainTone: 'neutral',
      mainDisabled: true,
      mainLoading: false,
      showSecondaryStop: false,
      secondaryStopLabel: '',
      showRefresh: false,
      hint: null,
      hintKind: null,
      showSourceLinks: false,
    };
  }
  if (missing) {
    return {
      kind: 'missing',
      mainAction: 'none',
      mainLabel: 'Станция недоступна',
      mainIcon: 'shield',
      mainTone: 'neutral',
      mainDisabled: true,
      mainLoading: false,
      showSecondaryStop: false,
      secondaryStopLabel: '',
      showRefresh: false,
      hint: null,
      hintKind: null,
      showSourceLinks: false,
    };
  }
  if (!state && !hasNow) {
    return {
      kind: 'unknown',
      mainAction: 'none',
      mainLabel: 'Состояние уточняется',
      mainIcon: loading ? 'loader' : 'refresh',
      mainTone: 'neutral',
      mainDisabled: true,
      mainLoading: loading,
      showSecondaryStop: false,
      secondaryStopLabel: '',
      showRefresh: true,
      hint: loading
        ? 'Получаем состояние эфира от сервера…'
        : 'Состояние эфира не получено. Обновите данные или проверьте связь.',
      hintKind: 'unknown',
      showSourceLinks: false,
    };
  }

  if (connectionLost || (!state && !hasNow)) {
    return {
      kind: 'unknown',
      mainAction: 'none',
      mainLabel: 'Состояние уточняется',
      mainIcon: 'refresh',
      mainTone: 'neutral',
      mainDisabled: true,
      mainLoading: false,
      showSecondaryStop: false,
      secondaryStopLabel: '',
      showRefresh: true,
      hint: 'Связь с сервером потеряна. Подтверждённое состояние эфира сейчас неизвестно.',
      hintKind: 'unknown',
      showSourceLinks: false,
    };
  }

  if (pendingUnknown) {
    return {
      kind: 'unknown',
      mainAction: 'none',
      mainLabel: 'Состояние уточняется',
      mainIcon: 'refresh',
      mainTone: 'neutral',
      mainDisabled: true,
      mainLoading: false,
      showSecondaryStop: false,
      secondaryStopLabel: '',
      showRefresh: true,
      hint: 'Команда отправлена, но результат ещё не подтверждён сервером. Обновите состояние.',
      hintKind: 'unknown',
      showSourceLinks: false,
    };
  }

  const effectiveState = state;
  const desired = effectiveState?.desired ?? 'stopped';
  const statusRaw = effectiveState?.status ?? 'unknown';
  const reason = effectiveState?.reason ?? null;

  const runtimeStaleStop = Boolean(
    effectiveState &&
      statusRaw !== 'unknown' &&
      statusRaw !== 'off' &&
      runtime?.state === 'off',
  );
  const runtimeCurrent = !runtimeStaleStop;
  // Админское состояние/SSE свежее фонового runtime-опроса. Runtime остаётся
  // источником фактов о звуке/источнике и fallback, если статус ещё неизвестен.
  const effectiveRuntimeStatus: StationStatus =
    statusRaw !== 'unknown'
      ? statusRaw
      : runtimeCurrent && runtime?.state && runtime.state !== 'unknown'
        ? runtime.state
        : 'unknown';
  const audioSilent =
    desired === 'playing' &&
    effectiveRuntimeStatus !== 'off' &&
    runtimeCurrent &&
    runtime?.audioReality === false;
  const recoveryBlocked =
    desired === 'playing' && runtimeCurrent && (runtime?.recoveryBlocked ?? false);
  const recoveryPending =
    desired === 'playing' && runtimeCurrent && (runtime?.recoveryPending ?? false);
  const sourceEmptyActive =
    desired === 'playing' &&
    runtimeCurrent &&
    runtime?.sourceHasTracks === false;
  const maintenance =
    effectiveState?.maintenance === true ||
    (effectiveState?.maintenanceState != null &&
      ['active', 'maintenance', 'stopped', 'stopping'].includes(
        effectiveState.maintenanceState.toLowerCase(),
      )) ||
    runtime?.maintenance === true ||
    reason === 'maintenance' ||
    reason === 'maintenance_stop' ||
    (runtime?.maintenanceState != null &&
      ['active', 'maintenance', 'stopped', 'stopping'].includes(
        runtime.maintenanceState.toLowerCase(),
      ));

  const stoppingByState =
    desired === 'stopped' && statusRaw !== 'unknown' && statusRaw !== 'off';
  if (pendingKind === 'stop' || stoppingByState) {
    return {
      kind: 'stopping',
      mainAction: 'none',
      mainLabel: 'Останавливается…',
      mainIcon: 'loader',
      mainTone: 'stop',
      mainDisabled: true,
      mainLoading: true,
      showSecondaryStop: false,
      secondaryStopLabel: '',
      showRefresh: false,
      hint: 'Подтверждаем остановку эфира на сервере…',
      hintKind: null,
      showSourceLinks: false,
    };
  }

  if (maintenance) {
    const desiredPlaying = desired === 'playing';
    return {
      kind: 'maintenance',
      mainAction: 'none',
      mainLabel: 'Обслуживание',
      mainIcon: 'shield',
      mainTone: 'warning',
      mainDisabled: true,
      mainLoading: false,
      showSecondaryStop: desiredPlaying,
      secondaryStopLabel: 'Остановить эфир',
      showRefresh: true,
      hint: desiredPlaying
        ? 'Станция на обслуживании. Эфир не вещает, намерение сохранено.'
        : 'Станция на обслуживании. Управление вернётся после восстановления.',
      hintKind: 'maintenance',
      showSourceLinks: false,
    };
  }

  const pendingStarting =
    pendingKind === 'start' ||
    pendingKind === 'retry' ||
    (pendingKind === 'playlist' && pendingStartedFromStopped);
  if (pendingStarting) {
    return {
      kind: 'starting',
      mainAction: 'none',
      mainLabel: 'Запускается…',
      mainIcon: 'loader',
      mainTone: 'start',
      mainDisabled: true,
      mainLoading: true,
      showSecondaryStop: true,
      secondaryStopLabel: 'Остановить запуск',
      showRefresh: false,
      hint:
        operationPhase === 'recovering' || operationPhase === 'unknown'
          ? 'Эфир восстанавливается. Ждём подтверждения сервера.'
          : 'Ждём подтверждения эфира от сервера. Повторный запуск не требуется.',
      hintKind: 'starting',
      showSourceLinks: false,
    };
  }

  const operationTransient =
    operationPhase === 'accepted' ||
    operationPhase === 'executing' ||
    operationPhase === 'preparing_queue' ||
    operationPhase === 'recovering' ||
    syncPending;
  // Серверная активная операция в фазе unknown при desired=playing — это
  // неокончательное восстановление/подготовка (сервер уже отдаёт
  // starting/recovering), а не клиентское ожидание неизвестного результата.
  // Клиентский pendingUnknown обработан выше и остаётся честным unknown.
  const serverUnknownActive = operationPhase === 'unknown';
  const recoveringOperation =
    operationPhase === 'recovering' ||
    reason === 'recovering' ||
    (serverUnknownActive &&
      (statusRaw === 'error' ||
        reason === 'engine_sync_failed' ||
        reason === 'engine_unavailable' ||
        reason === 'playback_stalled'));
  if (
    desired === 'playing' &&
    (operationTransient || serverUnknownActive) &&
    !(statusRaw === 'on_air' && reason === 'playing')
  ) {
    return {
      kind: 'starting',
      mainAction: 'none',
      mainLabel: recoveringOperation ? 'Восстанавливается…' : 'Запускается…',
      mainIcon: 'loader',
      mainTone: 'start',
      mainDisabled: true,
      mainLoading: true,
      showSecondaryStop: true,
      secondaryStopLabel: 'Остановить запуск',
      showRefresh: false,
      hint: recoveringOperation
        ? 'Эфир восстанавливается. Ждём подтверждения сервера.'
        : 'Готовим очередь и ждём подтверждения эфира от сервера.',
      hintKind: 'starting',
      showSourceLinks: false,
    };
  }

  if (desired === 'stopped' || statusRaw === 'off') {
    if (runtimeCurrent && runtime && runtime.sourceHasTracks === false) {
      return {
        kind: 'empty_source',
        mainAction: 'start',
        mainLabel: 'Запустить эфир',
        mainIcon: 'play',
        mainTone: 'start',
        mainDisabled: true,
        mainLoading: false,
        showSecondaryStop: false,
        secondaryStopLabel: '',
        showRefresh: false,
        hint: 'Нет доступной музыки в выбранном источнике. Загрузите треки или выберите непустой плейлист.',
        hintKind: 'empty',
        showSourceLinks: true,
      };
    }
    return {
      kind: 'stopped',
      mainAction: 'start',
      mainLabel: 'Запустить эфир',
      mainIcon: 'play',
      mainTone: 'start',
      mainDisabled: false,
      mainLoading: false,
      showSecondaryStop: false,
      secondaryStopLabel: '',
      showRefresh: false,
      hint: null,
      hintKind: null,
      showSourceLinks: false,
    };
  }

  const fault = isFaultState(
    statusRaw,
    reason,
    runtimeCurrent ? runtime : null,
    audioSilent,
    recoveryBlocked,
  );
  if (fault) {
    return {
      kind: 'fault',
      mainAction: 'retry',
      mainLabel: 'Повторить запуск',
      mainIcon: 'rotate',
      mainTone: 'start',
      mainDisabled: false,
      mainLoading: false,
      showSecondaryStop: true,
      secondaryStopLabel: 'Остановить эфир',
      showRefresh: false,
      hint: 'Станция должна вещать, но сервер сообщает о неисправности. Повторный запуск выполняет продуктовую операцию, а не перезапуск служб.',
      hintKind: 'fault',
      showSourceLinks: false,
    };
  }

  const startingByState =
    effectiveRuntimeStatus === 'starting' ||
    effectiveRuntimeStatus === 'reconnecting' ||
    (effectiveRuntimeStatus === 'no_music' && reason === 'engine_starting') ||
    recoveryPending;

  if (startingByState) {
    return {
      kind: 'starting',
      mainAction: 'none',
      mainLabel: 'Запускается…',
      mainIcon: 'loader',
      mainTone: 'start',
      mainDisabled: true,
      mainLoading: true,
      showSecondaryStop: true,
      secondaryStopLabel: 'Остановить запуск',
      showRefresh: false,
      hint: recoveryPending
        ? 'Эфир восстанавливается. Ждём подтверждения сервера.'
        : 'Эфир запускается. Ждём подтверждения сервера, «В эфире» появится только после готовности потока.',
      hintKind: 'starting',
      showSourceLinks: false,
    };
  }

  if (effectiveRuntimeStatus === 'on_air' || effectiveRuntimeStatus === 'no_music') {
    const noMusic = effectiveRuntimeStatus === 'no_music' || sourceEmptyActive;
    return {
      kind: 'on_air',
      mainAction: 'stop',
      mainLabel: 'Остановить эфир',
      mainIcon: 'square',
      mainTone: 'stop',
      mainDisabled: false,
      mainLoading: false,
      showSecondaryStop: false,
      secondaryStopLabel: '',
      showRefresh: false,
      hint: noMusic
        ? sourceEmptyActive || (reason && EMPTY_SOURCE_REASONS.has(reason))
          ? 'Эфир включён, но источник не даёт доступной музыки. Остановить эфир можно этой кнопкой.'
          : 'Источник временно не даёт музыки. Эфир можно остановить этой кнопкой.'
        : null,
      hintKind: noMusic ? 'source-empty' : null,
      showSourceLinks: noMusic,
    };
  }

  return {
    kind: 'unknown',
    mainAction: 'none',
    mainLabel: 'Состояние уточняется',
    mainIcon: 'refresh',
    mainTone: 'neutral',
    mainDisabled: true,
    mainLoading: false,
    showSecondaryStop: false,
    secondaryStopLabel: '',
    showRefresh: true,
    hint: 'Сервер не сообщил подтверждённое состояние эфира. Обновите данные.',
    hintKind: 'unknown',
    showSourceLinks: false,
  };
}

export type PendingKind = 'start' | 'stop' | 'retry' | 'playlist';

export interface LifecyclePending {
  kind: PendingKind;
  stationSlug: string;
  stationId: string | null;
  playlistId?: string;
  playlistMode?: 'now' | 'next';
  restart?: boolean;
  startedFromStopped?: boolean;
  expectedRevision?: number | null;
  baselineRevision?: number | null;
  baselineServerTime?: string | null;
  startedAt: number;
  operationId?: string | null;
  operationPhase?: PlaybackOperationPhase | null;
  serverOperation?: PlaybackOperation | null;
  unknown?: boolean;
}

export type LifecycleErrorScope = 'broadcast' | 'pending-cancel' | 'source' | 'command';

export interface LifecycleError {
  message: string;
  scope: LifecycleErrorScope;
  kind:
    | 'forbidden'
    | 'not_found'
    | 'conflict'
    | 'validation'
    | 'disk'
    | 'network'
    | 'server'
    | 'recovery'
    | 'unknown';
  retryable: boolean;
  actionLabel: string;
  staleState?: boolean;
  diagnosticIds: string[];
  operationId?: string | null;
}

const TRANSIENT_OPERATION_PHASES: ReadonlySet<PlaybackOperationPhase> = new Set([
  'accepted',
  'executing',
  'preparing_queue',
  'recovering',
]);

function newOperationId(): string {
  const random =
    typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function'
      ? crypto.randomUUID().replace(/-/g, '')
      : Array.from({ length: 24 }, () => Math.floor(Math.random() * 16).toString(16)).join('');
  return `op_${random.slice(0, 24)}`;
}

function operationScope(kind: PendingKind): LifecycleErrorScope {
  if (kind === 'playlist' || kind === 'start' || kind === 'retry' || kind === 'stop') {
    return 'broadcast';
  }
  return 'command';
}

function operationToastKey(scope: LifecycleErrorScope): string {
  return `lifecycle:${scope}`;
}

/**
 * Ошибки broadcast/source/pending-cancel показываются постоянным inline-блоком
 * на странице действия (BroadcastAction, playlist-action-error, SourceControl,
 * PendingSwitchPanel). Toast остаётся только для коротких команд без
 * постоянного inline-места (skip, снятие override), чтобы не дублировать одну
 * ошибку в двух местах.
 */
function shouldToastLifecycleError(
  scope: LifecycleErrorScope,
  kind: LifecycleError['kind'],
): boolean {
  return scope === 'command' && kind !== 'forbidden';
}

function lifecycleErrorToastText(error: LifecycleError): string {
  const ids = Array.from(new Set(error.diagnosticIds.filter(Boolean)));
  return ids.length > 0 ? `${error.message} (ID: ${ids.join(' / ')})` : error.message;
}

const OPERATION_ERROR_FALLBACKS: Record<string, string> = {
  engine_start_failed: 'Не удалось запустить движок. Проверьте службу и журнал.',
  engine_stop_failed: 'Не удалось остановить движок. Проверьте службу и журнал.',
  engine_restart_failed: 'Не удалось перезапустить движок. Проверьте службу и журнал.',
  engine_sync_failed: 'Движок не принял подготовленную очередь.',
  engine_unavailable: 'Движок недоступен.',
  playback_stalled: 'Эфир остановился: движок не подтверждает воспроизведение.',
  library_empty: 'В медиатеке нет доступных треков.',
  playlist_empty: 'В выбранном плейлисте нет доступных треков.',
  engine_starting: 'Движок запускается, очередь ещё не подтверждена.',
};

function mapOperationFailure(
  operation: PlaybackOperation,
  scope: LifecycleErrorScope,
): LifecycleError {
  const code = operation.error?.code ?? 'engine_error';
  const message =
    safeErrorText(operation.error?.message) ||
    OPERATION_ERROR_FALLBACKS[code] ||
    'Не удалось выполнить операцию эфира.';
  const diagnosticIds = [
    operation.error?.errorId ?? null,
    operation.error?.correlationId ?? null,
  ].filter((value): value is string => Boolean(value));
  const kind: LifecycleError['kind'] =
    code === 'forbidden' || code === 'station_forbidden'
      ? 'forbidden'
      : code === 'not_found' || code === 'station_not_found'
        ? 'not_found'
        : code.startsWith('engine') || code === 'playback_stalled'
          ? 'recovery'
          : 'server';
  return {
    message,
    scope,
    kind,
    retryable: operation.error?.retryable ?? true,
    actionLabel: 'Повторить',
    diagnosticIds,
    operationId: operation.operationId,
  };
}

function pickMatchingOperation(
  pending: LifecyclePending,
  state: StationState | null,
  runtime: StationRuntimeStatus | null,
): PlaybackOperation | null {
  const operationId = pending.operationId;
  if (!operationId) return pending.serverOperation ?? null;
  const candidates = [
    state?.activeOperation ?? null,
    state?.lastOperation ?? null,
    runtime?.activeOperation ?? null,
    runtime?.lastOperation ?? null,
    pending.serverOperation ?? null,
  ].filter(
    (entry): entry is PlaybackOperation =>
      Boolean(entry) && entry!.operationId === operationId,
  );
  if (candidates.length === 0) return null;
  const terminal = candidates.find(
    (entry) => entry.phase === 'confirmed' || entry.phase === 'failed',
  );
  if (terminal) return terminal;
  return candidates.sort((a, b) =>
    (b.updatedAt ?? '').localeCompare(a.updatedAt ?? ''),
  )[0] ?? null;
}

function isOperationKnown(value: unknown): value is PlaybackOperation {
  return (
    typeof value === 'object' &&
    value !== null &&
    typeof (value as PlaybackOperation).operationId === 'string' &&
    typeof (value as PlaybackOperation).phase === 'string'
  );
}

type CommandKind =
  | 'pending-cancel'
  | 'source-mode'
  | 'override'
  | 'clear-override'
  | 'skip';

interface StationLifecycleValue {
  stationSlug: string | null;
  stationId: string | null;
  stationName: string;
  state: StationState | null;
  runtime: StationRuntimeStatus | null;
  runtimeLoading: boolean;
  runtimeError: string | null;
  forbidden: boolean;
  missing: boolean;
  loading: boolean;
  refreshing: boolean;
  connectionLost: boolean;
  statusView: StatusPresentation | null;
  displayStatus: StationStatus;
  displayReason: string | null;
  recoveryNote: string | null;
  errorLastError: string | null;
  errorIds: string | null;
  control: BroadcastControl;
  pending: LifecyclePending | null;
  command: { kind: CommandKind; playlistId?: string } | null;
  error: LifecycleError | null;
  notice: string | null;
  clearError: () => void;
  refresh: () => Promise<void>;
  startBroadcast: () => Promise<void>;
  retryBroadcast: () => Promise<void>;
  stopBroadcast: () => Promise<void>;
  startPlaylist: (
    playlistId: string,
    mode?: 'now' | 'next',
    restart?: boolean,
  ) => Promise<void>;
  cancelPendingSwitch: () => Promise<void>;
  setSourceMode: (mode: PlaybackMode, playlistId?: string) => Promise<boolean>;
  setOverride: (
    playlistId: string,
    scope?: 'until_schedule_change' | 'indefinite',
  ) => Promise<boolean>;
  clearOverride: () => Promise<boolean>;
  skipTrack: () => Promise<boolean>;
  commandBusy: (kind: CommandKind) => boolean;
  pendingPlaylistTarget: (
    playlistId: string,
  ) => { pending: boolean; mode: 'now' | 'next' | null; startedFromStopped: boolean };
}

const StationLifecycleContext = createContext<StationLifecycleValue | null>(null);

function isTimeoutAbort(caught: unknown): boolean {
  return caught instanceof DOMException && caught.name === 'AbortError';
}

function mapLifecycleError(
  caught: unknown,
  scope: LifecycleErrorScope,
  options: { retryable?: boolean; stalePending?: boolean } = {},
): LifecycleError {
  const ids = apiErrorDiagnosticIds(caught);
  if (caught instanceof ApiError) {
    if (caught.status === 403) {
      return {
        message:
          'Доступ к станции отозван.',
        scope,
        kind: 'forbidden',
        retryable: false,
        actionLabel: 'Доступные станции',
        diagnosticIds: ids,
      };
    }
    if (caught.status === 404) {
      return {
        message: 'Станция не найдена или удалена. Обновите страницу и проверьте доступные станции.',
        scope,
        kind: 'not_found',
        retryable: false,
        actionLabel: 'Обновить состояние',
        diagnosticIds: ids,
      };
    }
    if (caught.status === 409) {
      if (caught.code === 'maintenance_active') {
        return {
          message:
            'Станция остановлена на техническом обслуживании. Запуск эфира временно недоступен.',
          scope,
          kind: 'conflict',
          retryable: false,
          actionLabel: 'Обновить состояние',
          diagnosticIds: ids,
        };
      }
      if (options.stalePending || caught.code === 'stale_state') {
        return {
          message:
            'Состояние станции изменилось. Показано актуальное, текущий эфир не останавливался.',
          scope,
          kind: 'conflict',
          retryable: false,
          actionLabel: 'Обновить состояние',
          staleState: true,
          diagnosticIds: ids,
        };
      }
      return {
        message:
          'Состояние станции изменилось. Мы обновили данные, проверьте актуальный статус и повторите действие.',
        scope,
        kind: 'conflict',
        retryable: Boolean(options.retryable),
        actionLabel: options.retryable ? 'Повторить' : 'Обновить состояние',
        diagnosticIds: ids,
      };
    }
    if (caught.status === 422) {
      return {
        message: safeErrorText(caught.message) || 'Данные не прошли проверку',
        scope,
        kind: 'validation',
        retryable: false,
        actionLabel: 'Обновить состояние',
        diagnosticIds: ids,
      };
    }
    if (caught.status === 507) {
      return {
        message: 'Недостаточно свободного места на диске.',
        scope,
        kind: 'disk',
        retryable: Boolean(options.retryable),
        actionLabel: options.retryable ? 'Повторить' : 'Обновить состояние',
        diagnosticIds: ids,
      };
    }
    if (caught.status === 0 || caught.code === 'network') {
      return {
        message:
          'Нет связи с сервером. Команда не подтверждена; состояние сверяется с сервером.',
        scope,
        kind: 'network',
        retryable: true,
        actionLabel: 'Обновить состояние',
        diagnosticIds: ids,
      };
    }
    return {
      message: safeErrorText(caught.message) || 'Не удалось выполнить операцию эфира.',
      scope,
      kind: 'server',
      retryable: Boolean(options.retryable),
      actionLabel: options.retryable ? 'Повторить' : 'Обновить состояние',
      diagnosticIds: ids,
    };
  }
  if (isTimeoutAbort(caught)) {
    return {
      message:
        'Сервер не ответил вовремя. Команда не подтверждена; состояние сверяется с сервером.',
      scope,
      kind: 'network',
      retryable: true,
      actionLabel: 'Обновить состояние',
      diagnosticIds: [],
    };
  }
  if (caught instanceof TypeError) {
    return {
      message:
        'Нет связи с сервером. Команда не подтверждена; состояние сверяется с сервером.',
      scope,
      kind: 'network',
      retryable: true,
      actionLabel: 'Обновить состояние',
      diagnosticIds: [],
    };
  }
  return {
    message: errorMessage(caught),
    scope,
    kind: 'unknown',
    retryable: Boolean(options.retryable),
    actionLabel: 'Обновить состояние',
    diagnosticIds: [],
  };
}

const MUTATION_TIMEOUT_MS = 15_000;
const CONFIRMATION_TIMEOUT_MS = 20_000;

export function StationLifecycleProvider({ children }: { children: ReactNode }) {
  const live = useLive();
  const auth = useAuth();
  const audio = useAudio();
  const toast = useToast();

  const activeStation = Boolean(
    auth.state === 'authenticated' &&
      (live.mode === 'admin-station' || live.mode === 'admin-global') &&
      live.stationSlug,
  );
  const stationSlug = activeStation ? live.stationSlug : null;
  const stationSlugRef = useRef<string | null>(stationSlug);
  stationSlugRef.current = stationSlug;

  const stationId = live.now?.station.id ?? live.stationInfo?.id ?? null;
  const stationIdRef = useRef<string | null>(stationId);
  stationIdRef.current = stationId;
  const stationName =
    live.now?.station.name ??
    live.stationInfo?.name ??
    auth.stations.find((station) => station.slug === stationSlug)?.name ??
    'Радиостанция';

  const state = effectiveControl(live.control, live.now);
  const stateRef = useRef<StationState | null>(state);
  stateRef.current = state;

  const [terminal, setTerminal] = useState<'forbidden' | 'missing' | null>(null);
  const [pending, setPendingState] = useState<LifecyclePending | null>(null);
  const pendingRef = useRef<LifecyclePending | null>(null);
  const updatePending = useCallback((next: LifecyclePending | null) => {
    pendingRef.current = next;
    setPendingState(next);
  }, []);
  const [command, setCommandState] = useState<{
    kind: CommandKind;
    playlistId?: string;
  } | null>(null);
  const commandRef = useRef<{ kind: CommandKind; playlistId?: string } | null>(null);
  const updateCommand = useCallback(
    (next: { kind: CommandKind; playlistId?: string } | null) => {
      commandRef.current = next;
      setCommandState(next);
    },
    [],
  );
  const knownRevisionRef = useRef<number | null>(null);
  const mutationRevision = useCallback(
    () => knownRevisionRef.current ?? stateRef.current?.revision ?? 0,
    [],
  );
  const recordRevision = useCallback((value: number | null | undefined) => {
    if (typeof value === 'number' && Number.isFinite(value)) {
      knownRevisionRef.current = value;
    }
  }, []);
  const recordConflictRevision = useCallback(
    (caught: unknown) => {
      if (!(caught instanceof ApiError) || caught.status !== 409 || !caught.detail) return;
      const detail = caught.detail;
      const direct = detail.state_revision ?? detail.stateRevision;
      if (typeof direct === 'number' && Number.isFinite(direct)) {
        recordRevision(direct);
        return;
      }
      const nested = detail.state;
      if (typeof nested === 'object' && nested !== null) {
        const value = (nested as Record<string, unknown>).state_revision ?? (nested as Record<string, unknown>).revision;
        if (typeof value === 'number' && Number.isFinite(value)) recordRevision(value);
      }
    },
    [recordRevision],
  );
  const [error, setErrorState] = useState<LifecycleError | null>(null);
  const errorRef = useRef<LifecycleError | null>(null);
  const updateError = useCallback((next: LifecycleError | null) => {
    errorRef.current = next;
    setErrorState(next);
  }, []);
  const [notice, setNotice] = useState<string | null>(null);
  const [refreshing, setRefreshing] = useState(false);

  // Runtime-статус станции: единый опрос для Обзора, плейлистов и lifecycle.
  const [runtimeState, setRuntimeState] = useState<{
    slug: string | null;
    data: StationRuntimeStatus | null;
    loading: boolean;
    error: string | null;
  }>({ slug: null, data: null, loading: false, error: null });
  const runtimeRequestRef = useRef(0);
  const runtimeAbortRef = useRef<AbortController | null>(null);

  const loadRuntime = useCallback(async (silent = false, forSlug?: string | null) => {
    const slug = forSlug ?? stationSlugRef.current;
    if (!slug) return;
    const requestId = ++runtimeRequestRef.current;
    runtimeAbortRef.current?.abort();
    const controller = new AbortController();
    runtimeAbortRef.current = controller;
    if (!silent) {
      setRuntimeState((previous) =>
        previous.slug === slug
          ? { ...previous, loading: true }
          : { slug, data: null, loading: true, error: null },
      );
    }
    try {
      const data = await api.admin.station.status({ slug, signal: controller.signal });
      if (
        controller.signal.aborted ||
        requestId !== runtimeRequestRef.current ||
        stationSlugRef.current !== slug
      ) {
        return;
      }
      setRuntimeState({ slug, data, loading: false, error: null });
    } catch (caught) {
      if (
        controller.signal.aborted ||
        requestId !== runtimeRequestRef.current ||
        stationSlugRef.current !== slug
      ) {
        return;
      }
      if (isTimeoutAbort(caught)) return;
      setRuntimeState((previous) => ({
        slug,
        data: previous.slug === slug ? previous.data : null,
        loading: false,
        error: errorMessage(caught),
      }));
    }
  }, []);

  useEffect(() => {
    runtimeAbortRef.current?.abort();
    runtimeRequestRef.current += 1;
    if (!stationSlug) {
      setRuntimeState({ slug: null, data: null, loading: false, error: null });
      return;
    }
    setRuntimeState({ slug: stationSlug, data: null, loading: true, error: null });
    void loadRuntime(false, stationSlug);
    const timer = window.setInterval(() => {
      if (document.visibilityState === 'visible') void loadRuntime(true, stationSlug);
    }, 15000);
    return () => {
      window.clearInterval(timer);
      runtimeAbortRef.current?.abort();
    };
  }, [stationSlug, loadRuntime]);

  useEffect(() => {
    if (!stationSlug || live.queueRevision === null) return;
    void loadRuntime(true, stationSlug);
  }, [stationSlug, live.queueRevision, loadRuntime]);

  useDataChanged(() => {
    if (stationSlug && stationSlugRef.current === stationSlug) {
      void loadRuntime(true, stationSlug);
    }
  });

  const runtime =
    runtimeState.slug === stationSlug ? runtimeState.data : null;
  const runtimeLoading =
    runtimeState.slug === stationSlug ? runtimeState.loading : Boolean(stationSlug);
  const runtimeError = runtimeState.slug === stationSlug ? runtimeState.error : null;

  const controllersRef = useRef<Set<AbortController>>(new Set());
  const generationRef = useRef(0);
  const confirmationTimerRef = useRef<number | null>(null);

  const abortControllers = useCallback(() => {
    for (const controller of controllersRef.current) {
      try {
        controller.abort();
      } catch {
        /* уже отменён */
      }
    }
    controllersRef.current.clear();
  }, []);

  const releaseController = useCallback((controller: AbortController) => {
    controllersRef.current.delete(controller);
  }, []);

  const newController = useCallback(() => {
    const controller = new AbortController();
    controllersRef.current.add(controller);
    return controller;
  }, []);

  const isCurrentTarget = useCallback(
    (targetSlug: string, targetId: string | null, generation: number): boolean => {
      if (stationSlugRef.current !== targetSlug) return false;
      if (generation !== generationRef.current) return false;
      const currentId = stationIdRef.current;
      if (targetId && currentId && targetId !== currentId) return false;
      return true;
    },
    [],
  );

  // Смена станции: отменяем запросы и операции старой станции, не применяем
  // поздние ответы к новой станции.
  useEffect(() => {
    generationRef.current += 1;
    knownRevisionRef.current = null;
    abortControllers();
    if (confirmationTimerRef.current !== null) {
      window.clearTimeout(confirmationTimerRef.current);
      confirmationTimerRef.current = null;
    }
    updatePending(null);
    updateCommand(null);
    updateError(null);
    setTerminal(null);
    setNotice(null);
    setRefreshing(false);
  }, [stationSlug, abortControllers, updatePending, updateCommand, updateError]);

  useEffect(() => {
    if (typeof state?.revision === 'number' && Number.isFinite(state.revision)) {
      knownRevisionRef.current = state.revision;
    }
  }, [state?.revision, stationSlug]);

  const forbidden = live.stationForbidden || terminal === 'forbidden';
  const missing = live.notFound || terminal === 'missing';
  const connectionLost = Boolean(live.error) && live.feed !== 'live';
  const loading = live.loading && !live.now && !state;

  const stopLocal = audio.stop;
  useEffect(() => {
    if (!forbidden && !missing) return;
    abortControllers();
    updatePending(null);
    updateCommand(null);
    stopLocal();
  }, [forbidden, missing, abortControllers, updatePending, updateCommand, stopLocal]);

  const pendingKind = pending?.stationSlug === stationSlug ? pending.kind : null;
  const operationPhase: PlaybackOperationPhase | null =
    (pending?.stationSlug === stationSlug
      ? pending?.operationPhase ?? pending?.serverOperation?.phase ?? null
      : null) ??
    state?.activeOperation?.phase ??
    runtime?.activeOperation?.phase ??
    null;
  const syncPending =
    state?.sync?.pending === true ||
    runtime?.sync?.pending === true ||
    (operationPhase != null && TRANSIENT_OPERATION_PHASES.has(operationPhase));

  const control = useMemo(
    () =>
      deriveBroadcastControl({
        state,
        hasNow: Boolean(live.now),
        runtime,
        pendingKind,
        pendingStartedFromStopped: pending?.startedFromStopped,
        pendingUnknown: Boolean(pending?.unknown),
        operationPhase,
        syncPending,
        forbidden,
        missing,
        connectionLost,
        loading,
      }),
    [
      state,
      live.now,
      runtime,
      pendingKind,
      pending?.startedFromStopped,
      pending?.unknown,
      operationPhase,
      syncPending,
      forbidden,
      missing,
      connectionLost,
      loading,
    ],
  );

  const displayStatus: StationStatus = useMemo(() => {
    if (forbidden || missing) return 'unknown';
    if (control.kind === 'unknown') return 'unknown';
    if (control.kind === 'stopped' || control.kind === 'empty_source') return 'off';
    if (control.kind === 'starting') {
      const status = state?.status ?? live.now?.station.status ?? 'starting';
      if (status === 'reconnecting') return 'reconnecting';
      if (status === 'no_music') return 'no_music';
      return 'starting';
    }
    if (control.kind === 'on_air' || control.kind === 'fault') {
      const runtimeStaleStop = Boolean(
        state &&
          state.status !== 'unknown' &&
          state.status !== 'off' &&
          runtime?.state === 'off',
      );
      const desired = state?.desired ?? live.now?.station.desired;
      const audioSilent =
        desired === 'playing' &&
        runtime &&
        !runtimeStaleStop &&
        runtime.state !== 'unknown' &&
        runtime.state !== 'off' &&
        runtime.audioReality === false;
      if (audioSilent) return 'no_music';
      const base = state?.status ?? live.now?.station.status ?? 'unknown';
      if (base !== 'unknown') return base;
      if (
        runtime &&
        !runtimeStaleStop &&
        runtime.state !== 'unknown' &&
        runtime.state !== 'off'
      ) {
        return runtime.state;
      }
      return 'unknown';
    }
    return state?.status ?? live.now?.station.status ?? 'unknown';
  }, [forbidden, missing, control.kind, state, live.now, runtime]);

  const displayReason: string | null = useMemo(() => {
    if (forbidden) return null;
    if (missing) return null;
    if (control.kind === 'maintenance') return 'maintenance';
    if (control.kind === 'unknown') return null;
    if (control.kind === 'starting' && pending?.unknown) return null;
    if (control.kind === 'starting') {
      const rawReason = state?.reason ?? live.now?.station.reason ?? null;
      if (rawReason === 'mount_missing') return 'mount_missing';
      if (operationPhase === 'recovering' || rawReason === 'recovering') return 'recovering';
      if (rawReason === 'engine_starting') return 'engine_starting';
      const rawStatus = state?.status ?? live.now?.station.status ?? null;
      if (rawStatus === 'reconnecting') return rawReason ?? 'mount_missing';
      if (rawStatus === 'no_music' && rawReason && EMPTY_SOURCE_REASONS.has(rawReason)) {
        return rawReason;
      }
      // Активная серверная операция unknown без явной причины подготовки —
      // неокончательное восстановление (backend отдаёт starting/recovering).
      if (operationPhase === 'unknown') return 'recovering';
      const transientPhase =
        operationPhase === 'accepted' ||
        operationPhase === 'executing' ||
        operationPhase === 'preparing_queue' ||
        state?.activeOperation != null ||
        state?.sync?.pending === true;
      if (transientPhase) return 'engine_starting';
    }
    if (control.kind === 'stopped' || control.kind === 'empty_source') {
      const desired = state?.desired ?? live.now?.station.desired;
      const status = state?.status ?? live.now?.station.status;
      if (desired === 'stopped' || status === 'off') return 'stopped_by_owner';
    }
    if (control.kind === 'on_air' || control.kind === 'fault') {
      const runtimeStaleStop = Boolean(
        state &&
          state.status !== 'unknown' &&
          state.status !== 'off' &&
          runtime?.state === 'off',
      );
      if (
        runtime &&
        !runtimeStaleStop &&
        runtime.state !== 'unknown' &&
        runtime.state !== 'off' &&
        runtime.audioReality === false
      ) {
        return 'audio_silent';
      }
    }
    return state?.reason ?? live.now?.station.reason ?? null;
  }, [
    forbidden,
    missing,
    control.kind,
    state,
    live.now,
    runtime,
    operationPhase,
    pending?.unknown,
  ]);

  const statusView = useMemo(
    () => describeStationStatus(displayStatus, displayReason),
    [displayStatus, displayReason],
  );

  const recoveryNote = useMemo(() => {
    const runtimeCurrent = Boolean(
      runtime &&
        !(
          state &&
          state.status !== 'unknown' &&
          state.status !== 'off' &&
          runtime.state === 'off'
        ),
    );
    if (!runtime || !runtimeCurrent || control.kind === 'on_air') return null;
    if (runtime.recoveryBlocked) {
      return 'Восстановление остановлено: проверьте службу вещания.';
    }
    if (runtime.recoveryPending) return 'Эфир восстанавливается…';
    if (runtime.audioReality === false && (state?.desired ?? live.now?.station.desired) === 'playing') {
      return runtime.sourceHasTracks === false
        ? 'Источник пуст: нет доступной музыки.'
        : 'Звук не подтверждён — проверяем эфир.';
    }
    return null;
  }, [runtime, state, live.now, control.kind]);

  const errorLastError =
    displayStatus === 'error'
      ? safeErrorText(runtime?.lastError) ?? safeErrorText(runtimeError)
      : null;

  const errorIds = useMemo(() => {
    if (displayStatus !== 'error') return null;
    const idA = runtime?.lastErrorId ?? null;
    const idB = runtime?.lastErrorCorrelationId ?? null;
    const ids = [idA, idB].filter((value): value is string => Boolean(value));
    if (ids.length === 0) return null;
    return Array.from(new Set(ids)).join(' / ');
  }, [displayStatus, runtime]);

  const triggerReload = useCallback(
    (targetSlug: string, targetId: string | null) => {
      if (stationSlugRef.current !== targetSlug) return;
      live.reloadControl();
      live.reload();
      void loadRuntime(true, targetSlug);
      notifyDataChanged();
      void targetId;
    },
    [live, loadRuntime],
  );

  const reconcile = useCallback(
    (targetSlug: string, targetId: string | null) => {
      if (stationSlugRef.current !== targetSlug) return;
      live.reloadControl();
      live.reload();
      void loadRuntime(true, targetSlug);
      notifyDataChanged();
      void targetId;
    },
    [live, loadRuntime],
  );

  const refresh = useCallback(async () => {
    if (!stationSlugRef.current) return;
    const slug = stationSlugRef.current;
    setRefreshing(true);
    updateError(null);
    if (pendingRef.current?.unknown) {
      updatePending(null);
    }
    try {
      live.reload();
      live.reloadControl();
      await loadRuntime(false, slug);
      notifyDataChanged();
    } finally {
      setRefreshing(false);
    }
  }, [live, loadRuntime, updateError, updatePending]);

  const clearError = useCallback(() => updateError(null), [updateError]);

  const handleMutationFailure = useCallback(
    (
      caught: unknown,
      scope: LifecycleErrorScope,
      targetSlug: string,
      targetId: string | null,
      generation: number,
      options: {
        retryable?: boolean;
        stalePending?: boolean;
        reconcile?: boolean;
        staleMessage?: string;
        operationId?: string | null;
      } = {},
    ): LifecycleError | null => {
      if (!isCurrentTarget(targetSlug, targetId, generation)) return null;
      recordConflictRevision(caught);
      let mapped = mapLifecycleError(caught, scope, {
        retryable: options.retryable,
        stalePending: options.stalePending,
      });
      if (mapped.staleState && options.staleMessage) {
        mapped = { ...mapped, message: options.staleMessage };
      }
      if (options.operationId) {
        mapped = { ...mapped, operationId: options.operationId };
      }
      setNotice(null);
      if (mapped.kind === 'forbidden') setTerminal('forbidden');
      if (mapped.kind === 'not_found') setTerminal('missing');
      const shouldReconcile =
        options.reconcile ??
        (mapped.kind === 'network' ||
          mapped.kind === 'conflict' ||
          mapped.kind === 'server' ||
          mapped.kind === 'validation' ||
          mapped.kind === 'not_found' ||
          mapped.kind === 'forbidden' ||
          isTimeoutAbort(caught));
      if (shouldReconcile) reconcile(targetSlug, targetId);
      updateError(mapped);
      if (shouldToastLifecycleError(scope, mapped.kind)) {
        toast.notify('error', lifecycleErrorToastText(mapped), {
          key: operationToastKey(scope),
        });
      }
      return mapped;
    },
    [isCurrentTarget, recordConflictRevision, reconcile, toast, updateError],
  );

  // Подтверждение операции по operation_id + серверной фазе. Глобальная
  // state_revision и промежуточный status=error сами по себе не доказывают
  // результат конкретной операции.
  useEffect(() => {
    if (!pending || pending.stationSlug !== stationSlug) return;
    if (!isCurrentTarget(pending.stationSlug, pending.stationId, generationRef.current)) {
      updatePending(null);
      return;
    }
    const operation = pickMatchingOperation(pending, state, runtime);
    const scope = operationScope(pending.kind);
    const desired = state?.desired;
    const status = state?.status;
    const effectivePlaylistId = state?.effectiveSource?.playlistId ?? null;
    const pendingSourceId = state?.pendingSource?.playlistId ?? null;

    const clearTimer = () => {
      if (confirmationTimerRef.current !== null) {
        window.clearTimeout(confirmationTimerRef.current);
        confirmationTimerRef.current = null;
      }
    };

    const settleSuccess = (verifiedOperation?: PlaybackOperation | null) => {
      clearTimer();
      updatePending(null);
      const opId = verifiedOperation?.operationId ?? pending.operationId ?? null;
      const currentError = errorRef.current;
      if (currentError && currentError.scope === scope) {
        updateError(null);
      }
      void opId;
      toast.dismissKey(operationToastKey(scope));
      reconcile(pending.stationSlug, pending.stationId);
    };

    const settleFailed = (failedOperation: PlaybackOperation) => {
      clearTimer();
      updatePending(null);
      const mapped = mapOperationFailure(failedOperation, scope);
      updateError(mapped);
      if (shouldToastLifecycleError(scope, mapped.kind)) {
        toast.notify('error', lifecycleErrorToastText(mapped), {
          key: operationToastKey(scope),
        });
      }
      reconcile(pending.stationSlug, pending.stationId);
    };

    const snapshotOp =
      state?.activeOperation ??
      state?.lastOperation ??
      runtime?.activeOperation ??
      runtime?.lastOperation ??
      null;
    if (
      snapshotOp &&
      pending.operationId &&
      snapshotOp.operationId !== pending.operationId
    ) {
      const baseline = pending.baselineServerTime ?? null;
      const snapshotStamp = snapshotOp.updatedAt ?? snapshotOp.completedAt ?? null;
      const newer =
        !baseline ||
        !snapshotStamp ||
        snapshotStamp > baseline;
      const supersedes =
        newer &&
        ((desired === 'stopped' && status === 'off' && snapshotOp.kind === 'stop') ||
          snapshotOp.supersededBy === pending.operationId ||
          (snapshotOp.kind === 'stop' && pending.kind !== 'stop'));
      if (supersedes) {
        // Другая вкладка/команда уже установила актуальное состояние;
        // старую операцию не подтверждаем как успех и не показываем ошибку.
        clearTimer();
        updatePending(null);
        reconcile(pending.stationSlug, pending.stationId);
        return;
      }
    }

    if (operation) {
      if (operation.supersededBy && operation.phase !== 'confirmed' && operation.phase !== 'failed') {
        // Новая команда (другая вкладка/пользователь) заменила эту операцию;
        // не завершаем её выдуманным успехом/ошибкой и показываем актуальное.
        clearTimer();
        updatePending(null);
        reconcile(pending.stationSlug, pending.stationId);
        return;
      }
      if (operation.phase === 'confirmed') {
        settleSuccess(operation);
        return;
      }
      if (operation.phase === 'failed') {
        settleFailed(operation);
        return;
      }
      if (operation.phase === 'unknown') {
        if (pending.unknown) return;
        if (pending.operationPhase !== 'unknown' || pending.serverOperation !== operation) {
          updatePending({
            ...pending,
            operationPhase: 'unknown',
            unknown: false,
            serverOperation: operation,
          });
        }
        return;
      }
      if (TRANSIENT_OPERATION_PHASES.has(operation.phase)) {
        if (pending.unknown) {
          // После таймаута исход остаётся неизвестным, пока сервер не
          // подтвердит или окончательно не отклонит операцию.
          return;
        }
        if (pending.operationPhase !== operation.phase || pending.serverOperation !== operation) {
          updatePending({
            ...pending,
            operationPhase: operation.phase,
            unknown: false,
            serverOperation: operation,
          });
        }
        return;
      }
    }

    if (pending.unknown) {
      // Исход всё ещё неизвестен; не подменяем его статусом error/on_air и
      // ждём серверный снимок/ручное обновление.
      return;
    }

    // Legacy/fallback без operation-полей: опираемся на подтверждённый
    // серверный статус, но не на одно изменение revision.
    if (pending.kind === 'stop') {
      if (desired === 'stopped' && status === 'off') settleSuccess(null);
      return;
    }
    if (pending.kind === 'start' || pending.kind === 'retry') {
      if (desired === 'playing' && status === 'on_air') {
        settleSuccess(null);
        return;
      }
      if (
        desired === 'playing' &&
        status === 'no_music' &&
        state?.reason &&
        EMPTY_SOURCE_REASONS.has(state.reason)
      ) {
        settleSuccess(null);
        return;
      }
      const transientError =
        state?.sync?.pending === true ||
        runtime?.recoveryPending === true ||
        state?.reason === 'engine_starting' ||
        Boolean(state?.activeOperation);
      if (
        desired === 'playing' &&
        status === 'error' &&
        !transientError &&
        (state?.reason === 'engine_unavailable' || state?.reason === 'engine_sync_failed')
      ) {
        const message =
          safeErrorText(runtime?.lastError) ||
          'Сервер сообщил об ошибке запуска эфира. Проверьте статус и повторите запуск.';
        const mapped: LifecycleError = {
          message,
          scope,
          kind: 'recovery',
          retryable: true,
          actionLabel: 'Повторить',
          diagnosticIds: [runtime?.lastErrorId, runtime?.lastErrorCorrelationId].filter(
            (value): value is string => Boolean(value),
          ),
          operationId: pending.operationId ?? null,
        };
        clearTimer();
        updatePending(null);
        updateError(mapped);
        if (shouldToastLifecycleError(scope, mapped.kind)) {
          toast.notify('error', lifecycleErrorToastText(mapped), {
            key: operationToastKey(scope),
          });
        }
        reconcile(pending.stationSlug, pending.stationId);
      }
      return;
    }
    if (pending.kind === 'playlist') {
      const targetId = pending.playlistId;
      if (!targetId) {
        settleSuccess(null);
        return;
      }
      if (pending.playlistMode === 'next') {
        if (pendingSourceId === targetId) {
          settleSuccess(null);
          return;
        }
        if (desired === 'playing' && effectivePlaylistId === targetId && status === 'on_air') {
          settleSuccess(null);
          return;
        }
      } else {
        if (
          desired === 'playing' &&
          effectivePlaylistId === targetId &&
          (status === 'on_air' ||
            (status === 'no_music' && state?.reason && EMPTY_SOURCE_REASONS.has(state.reason)))
        ) {
          settleSuccess(null);
          return;
        }
        if (
          pending.restart &&
          pending.expectedRevision != null &&
          desired === 'playing' &&
          effectivePlaylistId === targetId &&
          state?.appliedRevision != null &&
          state.appliedRevision >= pending.expectedRevision
        ) {
          settleSuccess(null);
          return;
        }
      }
      const transientError =
        state?.sync?.pending === true ||
        runtime?.recoveryPending === true ||
        state?.reason === 'engine_starting' ||
        Boolean(state?.activeOperation);
      if (
        desired === 'playing' &&
        status === 'error' &&
        !transientError &&
        effectivePlaylistId === targetId &&
        (state?.reason === 'engine_unavailable' || state?.reason === 'engine_sync_failed')
      ) {
        const message =
          safeErrorText(runtime?.lastError) ||
          'Плейлист не удалось подтвердить в эфире: сервер сообщает об ошибке. Повторите запуск.';
        const mapped: LifecycleError = {
          message,
          scope,
          kind: 'recovery',
          retryable: true,
          actionLabel: 'Повторить',
          diagnosticIds: [runtime?.lastErrorId, runtime?.lastErrorCorrelationId].filter(
            (value): value is string => Boolean(value),
          ),
          operationId: pending.operationId ?? null,
        };
        clearTimer();
        updatePending(null);
        updateError(mapped);
        if (shouldToastLifecycleError(scope, mapped.kind)) {
          toast.notify('error', lifecycleErrorToastText(mapped), {
            key: operationToastKey(scope),
          });
        }
        reconcile(pending.stationSlug, pending.stationId);
      }
    }
  }, [pending, stationSlug, state, runtime, isCurrentTarget, updatePending, updateError, toast, reconcile]);

  // Пока операция подтверждается, обновляем серверное состояние; таймаут
  // переводит исход в unknown (не ошибка и не успех), не скрывая реальные
  // ошибки и не оставляя вечный spinner.
  const pendingOperationId = pending?.operationId ?? null;
  useEffect(() => {
    if (!pending || pending.stationSlug !== stationSlug || !pendingOperationId) return;
    const slug = pending.stationSlug;
    const opId = pendingOperationId;
    const poll = window.setInterval(() => {
      if (stationSlugRef.current !== slug) return;
      if (pendingRef.current?.operationId !== opId) return;
      live.reloadControl();
      live.reload();
      void loadRuntime(true, slug);
    }, 600);
    if (confirmationTimerRef.current !== null) {
      window.clearTimeout(confirmationTimerRef.current);
      confirmationTimerRef.current = null;
    }
    confirmationTimerRef.current = window.setTimeout(() => {
      confirmationTimerRef.current = null;
      const current = pendingRef.current;
      if (!current || current.operationId !== opId) return;
      if (!isCurrentTarget(current.stationSlug, current.stationId, generationRef.current)) {
        updatePending(null);
        return;
      }
      if (current.unknown) return;
      updatePending({
        ...current,
        operationPhase: 'unknown',
        unknown: true,
      });
      reconcile(current.stationSlug, current.stationId);
    }, CONFIRMATION_TIMEOUT_MS);
    return () => {
      window.clearInterval(poll);
      if (confirmationTimerRef.current !== null) {
        window.clearTimeout(confirmationTimerRef.current);
        confirmationTimerRef.current = null;
      }
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [pendingOperationId, stationSlug]);

  const markOperationUnknown = useCallback(
    (
      pendingOp: LifecyclePending,
      scope: LifecycleErrorScope,
      targetSlug: string,
      targetId: string | null,
      generation: number,
    ) => {
      if (!isCurrentTarget(targetSlug, targetId, generation)) return;
      if (pendingRef.current?.operationId !== pendingOp.operationId) return;
      updatePending({
        ...pendingOp,
        operationPhase: 'unknown',
        unknown: true,
      });
      reconcile(targetSlug, targetId);
      void scope;
    },
    [isCurrentTarget, updatePending, reconcile],
  );

  const handleOperationResult = useCallback(
    (
      pendingOp: LifecyclePending,
      result: StationActionResult | SyncMutationResult | null,
      scope: LifecycleErrorScope,
      targetSlug: string,
      targetId: string | null,
      generation: number,
    ): boolean => {
      if (!isCurrentTarget(targetSlug, targetId, generation)) return false;
      if (pendingRef.current?.operationId !== pendingOp.operationId) return false;
      if (!result) return true;
      recordRevision(result.stateRevision);
      const foreignOperation =
        typeof result.operationId === 'string' &&
        result.operationId.length > 0 &&
        result.operationId !== pendingOp.operationId;
      const op =
        !foreignOperation &&
        result.operation &&
        isOperationKnown(result.operation) &&
        result.operation.operationId === pendingOp.operationId
          ? result.operation
          : null;
      const phase = foreignOperation ? null : result.phase ?? op?.phase ?? null;
      if (phase === 'failed') {
        const failedOp: PlaybackOperation = op ?? {
          operationId: pendingOp.operationId ?? result.operationId ?? newOperationId(),
          kind: pendingOp.kind,
          phase: 'failed',
          desired: pendingOp.kind === 'stop' ? 'stopped' : 'playing',
          playlistId: pendingOp.playlistId ?? null,
          playlistMode: pendingOp.playlistMode ?? null,
          restart: Boolean(pendingOp.restart),
          startedFromStopped: Boolean(pendingOp.startedFromStopped),
          acceptedRevision: null,
          requiredAppliedRevision: null,
          resultRevision: result.stateRevision,
          outcome: null,
          createdAt: null,
          updatedAt: null,
          completedAt: null,
          error: {
            code: result.error ?? 'engine_error',
            message:
              result.error && OPERATION_ERROR_FALLBACKS[result.error]
                ? OPERATION_ERROR_FALLBACKS[result.error]
                : 'Не удалось выполнить операцию эфира.',
            retryable: true,
            errorId: null,
            correlationId: null,
          },
          supersededBy: null,
        };
        updatePending(null);
        const mapped = mapOperationFailure(failedOp, scope);
        updateError(mapped);
        if (shouldToastLifecycleError(scope, mapped.kind)) {
          toast.notify('error', lifecycleErrorToastText(mapped), {
            key: operationToastKey(scope),
          });
        }
        reconcile(targetSlug, targetId);
        return false;
      }
      if (phase === 'unknown') {
        updatePending({
          ...pendingOp,
          operationId: pendingOp.operationId ?? null,
          operationPhase: 'unknown',
          unknown: true,
          serverOperation: op ?? pendingOp.serverOperation ?? null,
        });
        reconcile(targetSlug, targetId);
        return false;
      }
      updatePending({
        ...pendingOp,
        operationId: pendingOp.operationId ?? null,
        operationPhase: phase,
        unknown: false,
        serverOperation: op ?? pendingOp.serverOperation ?? null,
      });
      return true;
    },
    [
      isCurrentTarget,
      recordRevision,
      updatePending,
      updateError,
      toast,
      reconcile,
    ],
  );

  const beginPending = useCallback(
    async (
      pendingOp: LifecyclePending,
      action: (signal: AbortSignal) => Promise<StationActionResult | SyncMutationResult | void>,
      options: { scope?: LifecycleErrorScope } = {},
    ): Promise<boolean> => {
      const targetSlug = pendingOp.stationSlug;
      const targetId = pendingOp.stationId;
      const generation = generationRef.current;
      const scope = options.scope ?? operationScope(pendingOp.kind);
      const currentError = errorRef.current;
      if (currentError && currentError.scope === scope) {
        updateError(null);
        toast.dismissKey(operationToastKey(scope));
      }
      updatePending(pendingOp);
      const controller = newController();
      let timedOut = false;
      const timeout = window.setTimeout(() => {
        timedOut = true;
        try {
          controller.abort();
        } catch {
          /* already aborted */
        }
      }, MUTATION_TIMEOUT_MS);
      try {
        const result = await action(controller.signal);
        if (!isCurrentTarget(targetSlug, targetId, generation)) return false;
        const accepted = handleOperationResult(
          pendingOp,
          (result as StationActionResult | SyncMutationResult | void) ?? null,
          scope,
          targetSlug,
          targetId,
          generation,
        );
        if (accepted) {
          // HTTP-ответ лишь принятие команды; итог подтверждается серверным
          // снимком/фазой операции в эффекте подтверждения.
          triggerReload(targetSlug, targetId);
        }
        return accepted;
      } catch (caught) {
        if (!isCurrentTarget(targetSlug, targetId, generation)) return false;
        if (pendingRef.current?.operationId !== pendingOp.operationId) return false;
        const startPending =
          caught instanceof ApiError && caught.status === 409 && caught.code === 'engine_starting';
        if (startPending) {
          updatePending({
            ...pendingOp,
            operationPhase: 'preparing_queue',
            unknown: false,
          });
          reconcile(targetSlug, targetId);
          return true;
        }
        const unknownFailure =
          timedOut ||
          isTimeoutAbort(caught) ||
          caught instanceof TypeError ||
          (caught instanceof ApiError && (caught.status === 0 || caught.code === 'network'));
        if (unknownFailure) {
          markOperationUnknown(pendingOp, scope, targetSlug, targetId, generation);
          return false;
        }
        updatePending(null);
        handleMutationFailure(
          caught,
          scope,
          targetSlug,
          targetId,
          generation,
          { retryable: true, operationId: pendingOp.operationId ?? null },
        );
        return false;
      } finally {
        window.clearTimeout(timeout);
        releaseController(controller);
      }
    },
    [
      newController,
      releaseController,
      isCurrentTarget,
      updateError,
      updatePending,
      triggerReload,
      handleMutationFailure,
      handleOperationResult,
      markOperationUnknown,
      reconcile,
    ],
  );

  const startBroadcast = useCallback(async () => {
    if (!stationSlug) return;
    if (forbidden || missing) return;
    if (pendingRef.current) return;
    const targetSlug = stationSlug;
    const targetId = stationIdRef.current;
    const operationId = newOperationId();
    const op: LifecyclePending = {
      kind: 'start',
      stationSlug: targetSlug,
      stationId: targetId,
      baselineRevision: mutationRevision(),
      baselineServerTime: stateRef.current?.serverTime ?? null,
      startedAt: Date.now(),
      operationId,
    };
    await beginPending(op, (signal) =>
      api.admin.station.start({
        slug: targetSlug,
        signal,
        operationId,
        idempotencyKey: operationId,
      }),
    );
  }, [stationSlug, forbidden, missing, beginPending, mutationRevision]);

  const retryBroadcast = useCallback(async () => {
    if (!stationSlug) return;
    if (forbidden || missing) return;
    if (pendingRef.current) return;
    const targetSlug = stationSlug;
    const targetId = stationIdRef.current;
    const operationId = newOperationId();
    const op: LifecyclePending = {
      kind: 'retry',
      stationSlug: targetSlug,
      stationId: targetId,
      baselineRevision: mutationRevision(),
      baselineServerTime: stateRef.current?.serverTime ?? null,
      startedAt: Date.now(),
      operationId,
    };
    await beginPending(op, (signal) =>
      api.admin.station.start({
        slug: targetSlug,
        signal,
        operationId,
        idempotencyKey: operationId,
      }),
    );
  }, [stationSlug, forbidden, missing, beginPending, mutationRevision]);

  const stopBroadcast = useCallback(async () => {
    if (!stationSlug) return;
    if (forbidden || missing) return;
    const current = pendingRef.current;
    if (current && current.kind === 'stop' && !current.unknown) return;
    if (current) {
      // Отмена запуска: прерываем ожидание старой команды и явно
      // останавливаем намерение вещать на сервере.
      abortControllers();
      updatePending(null);
    }
    const targetSlug = stationSlug;
    const targetId = stationIdRef.current;
    const operationId = newOperationId();
    const op: LifecyclePending = {
      kind: 'stop',
      stationSlug: targetSlug,
      stationId: targetId,
      baselineRevision: mutationRevision(),
      baselineServerTime: stateRef.current?.serverTime ?? null,
      startedAt: Date.now(),
      operationId,
    };
    await beginPending(op, (signal) =>
      api.admin.station.stop({
        slug: targetSlug,
        signal,
        operationId,
        idempotencyKey: operationId,
      }),
    );
  }, [stationSlug, forbidden, missing, abortControllers, updatePending, beginPending, mutationRevision]);

  const startPlaylistInner = useCallback(
    async (
      playlistId: string,
      mode: 'now' | 'next',
      restart: boolean,
      targetSlug: string,
      targetId: string | null,
    ): Promise<void> => {
      const wasStopped =
        (stateRef.current?.desired ?? 'stopped') === 'stopped' ||
        stateRef.current?.status === 'off' ||
        control.kind === 'stopped' ||
        control.kind === 'empty_source';
      const generation = generationRef.current;
      const baselineRevision = mutationRevision();
      const operationId = newOperationId();
      const op: LifecyclePending = {
        kind: 'playlist',
        stationSlug: targetSlug,
        stationId: targetId,
        playlistId,
        playlistMode: mode,
        restart,
        startedFromStopped: wasStopped && mode === 'now',
        baselineRevision,
        baselineServerTime: stateRef.current?.serverTime ?? null,
        startedAt: Date.now(),
        operationId,
      };
      const currentError = errorRef.current;
      if (currentError && currentError.scope === 'broadcast') {
        updateError(null);
        toast.dismissKey(operationToastKey('broadcast'));
      }
      updatePending(op);
      const controller = newController();
      let timedOut = false;
      const timeout = window.setTimeout(() => {
        timedOut = true;
        try {
          controller.abort();
        } catch {
          /* already aborted */
        }
      }, MUTATION_TIMEOUT_MS);
      try {
        const result = await api.admin.playlists.play(playlistId, mode, restart, {
          slug: targetSlug,
          signal: controller.signal,
          revision: baselineRevision,
          operationId,
          idempotencyKey: operationId,
        });
        if (!isCurrentTarget(targetSlug, targetId, generation)) return;
        if (pendingRef.current?.operationId !== operationId) return;
        recordRevision(result.stateRevision ?? result.appliedRevision);
        // Never adopt an operation belonging to another command (for example
        // a previous failed playlist_play) as the result of this request.
        const foreignOperation =
          typeof result.operationId === 'string' &&
          result.operationId.length > 0 &&
          result.operationId !== operationId;
        const serverOp =
          !foreignOperation &&
          isOperationKnown(result.operation) &&
          result.operation.operationId === operationId
            ? result.operation
            : !foreignOperation &&
                isOperationKnown(result.activeOperation) &&
                result.activeOperation.operationId === operationId
              ? result.activeOperation
              : !foreignOperation &&
                  isOperationKnown(result.lastOperation) &&
                  result.lastOperation.operationId === operationId
                ? result.lastOperation
                : null;
        const phase = foreignOperation ? null : result.phase ?? serverOp?.phase ?? null;
        const responseOperationId = foreignOperation
          ? operationId
          : result.operationId ?? operationId;
        updatePending({
          ...op,
          operationId: responseOperationId,
          operationPhase: phase,
          serverOperation: serverOp,
        });
        const recoveryNotice = playlistRecoveryNotice(result.recovery);
        if (recoveryNotice) {
          if (recoveryNotice.kind === 'error') {
            const mapped: LifecycleError = {
              message: recoveryNotice.message,
              scope: 'broadcast',
              kind: 'recovery',
              retryable: true,
              actionLabel: 'Повторить',
              diagnosticIds: [],
              operationId: responseOperationId,
            };
            updatePending(null);
            updateError(mapped);
          } else {
            toast.notify(recoveryNotice.kind, recoveryNotice.message, {
              key: operationToastKey('broadcast'),
            });
            updatePending(null);
          }
          reconcile(targetSlug, targetId);
          return;
        }
        if (result.status === 'already_active' && !restart) {
          toast.notify('info', 'Плейлист уже является источником эфира');
          updatePending(null);
          reconcile(targetSlug, targetId);
          return;
        }
        if (phase === 'failed') {
          const failedOp: PlaybackOperation = serverOp ?? {
            operationId: responseOperationId,
            kind: restart ? 'playlist_restart' : 'playlist_play',
            phase: 'failed',
            desired: 'playing',
            playlistId,
            playlistMode: mode,
            restart,
            startedFromStopped: wasStopped && mode === 'now',
            acceptedRevision: baselineRevision,
            requiredAppliedRevision: null,
            resultRevision: result.stateRevision,
            outcome: null,
            createdAt: null,
            updatedAt: null,
            completedAt: null,
            error: {
              code: result.error ?? 'engine_sync_failed',
              message:
                result.error && OPERATION_ERROR_FALLBACKS[result.error]
                  ? OPERATION_ERROR_FALLBACKS[result.error]
                  : 'Не удалось применить плейлист в эфире.',
              retryable: true,
              errorId: null,
              correlationId: null,
            },
            supersededBy: null,
          };
          updatePending(null);
          const mapped = mapOperationFailure(failedOp, 'broadcast');
          updateError(mapped);
          reconcile(targetSlug, targetId);
          return;
        }
        if (phase === 'unknown') {
          updatePending({
            ...op,
            operationId: responseOperationId,
            operationPhase: 'unknown',
            unknown: true,
            serverOperation: serverOp,
          });
          reconcile(targetSlug, targetId);
          return;
        }
        if (phase && TRANSIENT_OPERATION_PHASES.has(phase)) {
          triggerReload(targetSlug, targetId);
          return;
        }
        if (isFailedSync(result) && !isPendingSync(result) && !result.sync?.pending) {
          const message = `Плейлист выбран, но движок не подтвердил применение${result.error ? `: ${result.error}` : ''}`;
          const mapped: LifecycleError = {
            message,
            scope: 'broadcast',
            kind: 'server',
            retryable: true,
            actionLabel: 'Повторить',
            diagnosticIds: [],
            operationId: responseOperationId,
          };
          updatePending(null);
          updateError(mapped);
          reconcile(targetSlug, targetId);
          return;
        }
        // Сохраняем ожидаемую ревизию применения для restart-режима и
        // дожидаемся подтверждения серверным состоянием/фазой операции.
        const expectedRevision = result.appliedRevision ?? result.stateRevision ?? null;
        if (expectedRevision != null) {
          updatePending({
            ...op,
            operationId: responseOperationId,
            operationPhase: phase,
            serverOperation: serverOp,
            expectedRevision,
          });
        }
        triggerReload(targetSlug, targetId);
      } catch (caught) {
        if (!isCurrentTarget(targetSlug, targetId, generation)) return;
        if (pendingRef.current?.operationId !== operationId) return;
        const startingConflict =
          caught instanceof ApiError && caught.status === 409 && caught.code === 'engine_starting';
        if (startingConflict) {
          updatePending({
            ...op,
            operationPhase: 'preparing_queue',
            unknown: false,
          });
          reconcile(targetSlug, targetId);
          return;
        }
        const unknownFailure =
          timedOut ||
          isTimeoutAbort(caught) ||
          caught instanceof TypeError ||
          (caught instanceof ApiError && (caught.status === 0 || caught.code === 'network'));
        if (unknownFailure) {
          updatePending({
            ...op,
            operationPhase: 'unknown',
            unknown: true,
          });
          reconcile(targetSlug, targetId);
          return;
        }
        updatePending(null);
        handleMutationFailure(caught, 'broadcast', targetSlug, targetId, generation, {
          retryable: true,
          operationId,
        });
      } finally {
        window.clearTimeout(timeout);
        releaseController(controller);
      }
    },
    [
      control.kind,
      newController,
      releaseController,
      isCurrentTarget,
      updateError,
      updatePending,
      toast,
      reconcile,
      triggerReload,
      handleMutationFailure,
      mutationRevision,
      recordRevision,
    ],
  );

  const startPlaylistStable = useCallback(
    async (playlistId: string, mode: 'now' | 'next' = 'now', restart = false) => {
      if (!stationSlug) return;
      if (forbidden || missing) return;
      if (pendingRef.current) return;
      if (commandRef.current) return;
      const targetSlug = stationSlug;
      const targetId = stationIdRef.current;
      await startPlaylistInner(playlistId, mode, restart, targetSlug, targetId);
    },
    [stationSlug, forbidden, missing, startPlaylistInner],
  );

  const cancelPendingSwitch = useCallback(async () => {
    if (!stationSlug) return;
    if (forbidden || missing) return;
    const currentState = stateRef.current;
    const pendingSource = currentState?.pendingSource ?? null;
    if (!pendingSource || currentState?.revision == null) return;
    if (commandRef.current) return;
    const targetSlug = stationSlug;
    const targetId = stationIdRef.current;
    const generation = generationRef.current;
    const playlistId = pendingSource.playlistId;
    const expectedRevision = mutationRevision();
    updateError(null);
    updateCommand({ kind: 'pending-cancel', playlistId });
    const controller = newController();
    const timeout = window.setTimeout(() => {
      try {
        controller.abort();
      } catch {
        /* already aborted */
      }
    }, MUTATION_TIMEOUT_MS);
    try {
      const result = await api.admin.station.cancelPendingSource(
        { playlistId, expectedRevision },
        { slug: targetSlug, signal: controller.signal },
      );
      if (!isCurrentTarget(targetSlug, targetId, generation)) return;
      recordRevision(result.stateRevision ?? result.appliedRevision);
      reconcile(targetSlug, targetId);
      if (result.cancelled === false) {
        toast.notify('info', 'Отложенное переключение уже неактивно.');
      } else {
        toast.notify('info', 'Отложенное переключение отменено. Эфир продолжает играть.');
      }
    } catch (caught) {
      if (!isCurrentTarget(targetSlug, targetId, generation)) return;
      recordConflictRevision(caught);
      const stale = caught instanceof ApiError && (caught.status === 409 || caught.code === 'stale_state');
      const mapped = mapLifecycleError(caught, 'pending-cancel', {
        retryable: false,
        stalePending: stale,
      });
      if (mapped.kind === 'forbidden') setTerminal('forbidden');
      if (mapped.kind === 'not_found') setTerminal('missing');
      if (mapped.kind === 'conflict' && mapped.staleState) {
        await live.reloadControl();
        if (!isCurrentTarget(targetSlug, targetId, generation)) return;
        live.reload();
      }
      reconcile(targetSlug, targetId);
      updateError(mapped);
    } finally {
      window.clearTimeout(timeout);
      releaseController(controller);
      if (isCurrentTarget(targetSlug, targetId, generation)) {
        updateCommand(null);
      }
    }
  }, [stationSlug, forbidden, missing, live, newController, releaseController, isCurrentTarget, reconcile, updateCommand, updateError, toast, mutationRevision, recordRevision, recordConflictRevision]);

  const runSimpleCommand = useCallback(
    async (
      kind: Exclude<CommandKind, 'pending-cancel'>,
      action: (signal: AbortSignal) => Promise<SyncMutationResult | void>,
      options: {
        scope: LifecycleErrorScope;
        successMessage?: string;
        successKind?: 'success' | 'info';
        clearError?: boolean;
        pendingMessage?: string;
        failedMessage?: string;
        staleMessage?: string;
        notice?: boolean;
      },
    ): Promise<boolean> => {
      if (!stationSlug) return false;
      if (forbidden || missing) return false;
      if (commandRef.current) return false;
      const targetSlug = stationSlug;
      const targetId = stationIdRef.current;
      const generation = generationRef.current;
      if (options.clearError !== false) {
        const currentError = errorRef.current;
        if (currentError && currentError.scope === options.scope) {
          updateError(null);
        }
      }
      setNotice(null);
      updateCommand({ kind });
      const controller = newController();
      const timeout = window.setTimeout(() => {
        try {
          controller.abort();
        } catch {
          /* already aborted */
        }
      }, MUTATION_TIMEOUT_MS);
      let ok = false;
      try {
        const result = await action(controller.signal);
        if (!isCurrentTarget(targetSlug, targetId, generation)) return false;
        if (result) recordRevision(result.stateRevision);
        if (result && isFailedSync(result)) {
          const message =
            options.failedMessage ??
            'Изменение сохранено, но движок не подтвердил применение';
          const mapped: LifecycleError = {
            message,
            scope: options.scope,
            kind: 'server',
            retryable: true,
            actionLabel: 'Обновить состояние',
            diagnosticIds: [],
            operationId: result.operationId ?? null,
          };
          updateError(mapped);
          if (shouldToastLifecycleError(options.scope, mapped.kind)) {
            toast.notify('error', lifecycleErrorToastText(mapped), {
              key: operationToastKey(options.scope),
            });
          }
          reconcile(targetSlug, targetId);
          return false;
        }
        if (result && isPendingSync(result)) {
          const message =
            options.pendingMessage ??
            options.successMessage ??
            'Изменение сохранено, применяется движком…';
          if (options.notice) setNotice(message);
          toast.notify('info', message, { key: operationToastKey(options.scope) });
          reconcile(targetSlug, targetId);
          ok = true;
          return true;
        }
        if (options.successMessage) {
          toast.notify(options.successKind ?? 'success', options.successMessage);
        }
        reconcile(targetSlug, targetId);
        ok = true;
      } catch (caught) {
        if (!isCurrentTarget(targetSlug, targetId, generation)) return false;
        handleMutationFailure(caught, options.scope, targetSlug, targetId, generation, {
          retryable: false,
          staleMessage: options.staleMessage,
        });
      } finally {
        window.clearTimeout(timeout);
        releaseController(controller);
        if (isCurrentTarget(targetSlug, targetId, generation)) {
          updateCommand(null);
        }
      }
      return ok;
    },
    [
      stationSlug,
      forbidden,
      missing,
      newController,
      releaseController,
      isCurrentTarget,
      updateError,
      updateCommand,
      toast,
      reconcile,
      handleMutationFailure,
      recordRevision,
    ],
  );

  const setSourceMode = useCallback(
    async (mode: PlaybackMode, playlistId?: string): Promise<boolean> => {
      const targetSlug = stationSlug;
      if (!targetSlug) return false;
      const revision = mutationRevision();
      return runSimpleCommand(
        'source-mode',
        (signal) =>
          api.admin.station.setMode(mode, playlistId, { slug: targetSlug, signal, revision }),
        {
          scope: 'source',
          pendingMessage: 'Источник сохранён, применяется движком…',
          failedMessage: 'Источник сохранён, но движок не подтвердил применение',
          staleMessage: 'Состояние источника обновлено — повторите выбор.',
          notice: true,
        },
      );
    },
    [stationSlug, runSimpleCommand, mutationRevision],
  );

  const setOverride = useCallback(
    async (playlistId: string, scope: 'until_schedule_change' | 'indefinite' = 'until_schedule_change'): Promise<boolean> => {
      const targetSlug = stationSlug;
      if (!targetSlug) return false;
      const revision = mutationRevision();
      return runSimpleCommand(
        'override',
        (signal) =>
          api.admin.station.setOverride(
            { playlistId, scope },
            { slug: targetSlug, signal, revision },
          ),
        {
          scope: 'source',
          successMessage: 'Временное переключение включено',
          pendingMessage: 'Временное переключение сохранено, применяется движком…',
          failedMessage: 'Временное переключение сохранено, но движок не подтвердил применение',
          staleMessage: 'Состояние источника обновлено — повторите переключение.',
        },
      );
    },
    [stationSlug, runSimpleCommand, mutationRevision],
  );

  const clearOverride = useCallback(async (): Promise<boolean> => {
    const targetSlug = stationSlug;
    if (!targetSlug) return false;
    const revision = mutationRevision();
    return runSimpleCommand(
      'clear-override',
      (signal) => api.admin.station.clearOverride({ slug: targetSlug, signal, revision }),
      {
        // Снятие override не имеет постоянного inline-блока на всех страницах
        // (ManualOverrideBanner есть и в плейлисте), поэтому остаётся toast.
        scope: 'command',
        successMessage: 'Временное переключение завершено',
        pendingMessage: 'Завершение переключения сохранено, применяется движком…',
        failedMessage: 'Завершение переключения сохранено, но движок не подтвердил применение',
        staleMessage: 'Состояние источника обновлено — повторите действие.',
      },
    );
  }, [stationSlug, runSimpleCommand, mutationRevision]);

  const skipTrack = useCallback(async (): Promise<boolean> => {
    const targetSlug = stationSlug;
    if (!targetSlug) return false;
    return runSimpleCommand(
      'skip',
      (signal) => api.admin.station.skip({ slug: targetSlug, signal }),
      { scope: 'command', successMessage: 'Пропуск передан движку' },
    );
  }, [stationSlug, runSimpleCommand]);

  const commandBusy = useCallback(
    (kind: CommandKind) => command?.kind === kind,
    [command],
  );

  const pendingPlaylistTarget = useCallback(
    (playlistId: string) => {
      if (!pending || pending.stationSlug !== stationSlug || pending.kind !== 'playlist') {
        return { pending: false, mode: null, startedFromStopped: false };
      }
      if (pending.playlistId !== playlistId) {
        return { pending: false, mode: null, startedFromStopped: false };
      }
      return {
        pending: true,
        mode: pending.playlistMode ?? 'now',
        startedFromStopped: Boolean(pending.startedFromStopped),
      };
    },
    [pending, stationSlug],
  );

  const value = useMemo<StationLifecycleValue>(
    () => ({
      stationSlug,
      stationId,
      stationName,
      state,
      runtime,
      runtimeLoading,
      runtimeError,
      forbidden,
      missing,
      loading,
      refreshing,
      connectionLost,
      statusView,
      displayStatus,
      displayReason,
      recoveryNote,
      errorLastError,
      errorIds,
      control,
      pending: pending && pending.stationSlug === stationSlug ? pending : null,
      command,
      error,
      notice,
      clearError,
      refresh,
      startBroadcast,
      retryBroadcast,
      stopBroadcast,
      startPlaylist: startPlaylistStable,
      cancelPendingSwitch,
      setSourceMode,
      setOverride,
      clearOverride,
      skipTrack,
      commandBusy,
      pendingPlaylistTarget,
    }),
    [
      stationSlug,
      stationId,
      stationName,
      state,
      runtime,
      runtimeLoading,
      runtimeError,
      forbidden,
      missing,
      loading,
      refreshing,
      connectionLost,
      statusView,
      displayStatus,
      displayReason,
      recoveryNote,
      errorLastError,
      errorIds,
      control,
      pending,
      command,
      error,
      notice,
      clearError,
      refresh,
      startBroadcast,
      retryBroadcast,
      stopBroadcast,
      startPlaylistStable,
      cancelPendingSwitch,
      setSourceMode,
      setOverride,
      clearOverride,
      skipTrack,
      commandBusy,
      pendingPlaylistTarget,
    ],
  );

  return (
    <StationLifecycleContext.Provider value={value}>
      {children}
    </StationLifecycleContext.Provider>
  );
}

export function useStationLifecycle(): StationLifecycleValue {
  const context = useContext(StationLifecycleContext);
  if (!context) throw new Error('StationLifecycleProvider отсутствует в дереве компонентов');
  return context;
}

/**
 * Локальный baseline state_revision для playlist CRUD и других UI-мутаций.
 * Принимает актуальную серверную ревизию, включая понижение после rollback,
 * и обновляется после успешного ответа/409 без вечного сохранения старшего числа.
 */
export function useStationRevisionBaseline(): {
  current: () => number;
  record: (value: number | null | undefined) => void;
  refresh: () => Promise<number | null>;
  revision: number;
} {
  const lifecycle = useStationLifecycle();
  const live = useLive();
  const serverRevision = lifecycle.state?.revision ?? live.revision ?? 0;
  const baselineRef = useRef<number | null>(null);
  useEffect(() => {
    baselineRef.current = serverRevision;
  }, [serverRevision]);
  const current = useCallback(
    () => baselineRef.current ?? serverRevision,
    [serverRevision],
  );
  const record = useCallback((value: number | null | undefined) => {
    if (typeof value === 'number' && Number.isFinite(value)) {
      baselineRef.current = value;
    }
  }, []);
  const refresh = useCallback(async (): Promise<number | null> => {
    try {
      const fresh = await api.admin.station.state();
      baselineRef.current = fresh.revision;
      return fresh.revision;
    } catch {
      return null;
    }
  }, []);
  return useMemo(
    () => ({ current, record, refresh, revision: current() }),
    [current, record, refresh],
  );
}
