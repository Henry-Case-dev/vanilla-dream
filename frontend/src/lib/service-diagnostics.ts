import type { ServiceInfo, StationStatus } from './types';
import { safeErrorText } from './error-text';

const SERVICE_STATE_LABELS: Record<ServiceInfo['state'], string> = {
  active: 'Работает',
  inactive: 'Остановлена',
  failed: 'Ошибка',
  starting: 'Запускается',
  unknown: 'Неизвестно',
};

export function compactDiagnosticIds(
  errorId?: string | null,
  correlationId?: string | null,
): string | null {
  const ids: string[] = [];
  for (const value of [errorId, correlationId]) {
    if (typeof value !== 'string') continue;
    const trimmed = value.trim();
    if (!trimmed || ids.includes(trimmed)) continue;
    ids.push(trimmed);
  }
  return ids.length > 0 ? ids.join(' / ') : null;
}

export interface ServiceStationContext {
  stationStatus?: StationStatus | null;
  stationReason?: string | null;
  stationStopped?: boolean;
  stationLastError?: string | null;
  stationLastErrorId?: string | null;
  stationLastErrorCorrelationId?: string | null;
}

export interface ServiceDisplay {
  state: ServiceInfo['state'];
  stateLabel: string;
  lastError: string | null;
  errorText: string | null;
  idsText: string | null;
  failed: boolean;
}

/**
 * Приводит службу станции к фактическому состоянию с учётом ошибки эфира.
 * Если Liquidsoap/Backend всё ещё «Запускается», но станция уже подтвердила
 * ошибку, показываем ошибку, а не бесконечный запуск.
 */
export function describeService(
  service: ServiceInfo,
  context: ServiceStationContext = {},
): ServiceDisplay {
  let state = service.state;
  let stateLabel = service.stateLabel || SERVICE_STATE_LABELS[state];
  let lastError = service.lastError;
  let lastErrorId = service.lastErrorId;
  let lastErrorCorrelationId = service.lastErrorCorrelationId;

  const unit = (service.unit ?? '').toLowerCase();
  const isEngine = service.id === 'liquidsoap' || unit.includes('liquidsoap');
  const isBackend = service.id === 'api' || unit.includes('api');
  const stationError = context.stationStatus === 'error';
  const stationStopped = context.stationStopped ?? context.stationStatus === 'off';

  if (isEngine || isBackend) {
    if (stationError && (state === 'starting' || state === 'unknown' || state === 'inactive')) {
      state = 'failed';
      stateLabel = SERVICE_STATE_LABELS.failed;
    } else if (stationStopped && state === 'starting') {
      state = 'inactive';
      stateLabel = SERVICE_STATE_LABELS.inactive;
    }
    if (stationError || state === 'failed') {
      lastError = lastError || context.stationLastError || null;
      lastErrorId = lastErrorId || context.stationLastErrorId || null;
      lastErrorCorrelationId =
        lastErrorCorrelationId || context.stationLastErrorCorrelationId || null;
    }
  }

  const idsText = compactDiagnosticIds(lastErrorId, lastErrorCorrelationId);
  const trimmedError = safeErrorText(lastError) ?? '';
  return {
    state,
    stateLabel,
    lastError: trimmedError || null,
    errorText: trimmedError ? `Ошибка: ${trimmedError}` : null,
    idsText,
    failed: state === 'failed',
  };
}
