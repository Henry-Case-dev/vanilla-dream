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
import { useLocation } from 'react-router-dom';
import { useAuth } from './auth';
import {
  ApiError,
  api,
  apiErrorDiagnosticIds,
  errorMessage,
  normalizePlatformOperation,
} from './api';
import { notifyDataChanged } from './refresh';
import type {
  PlatformOperation,
  PlatformServiceStation,
  PlatformServicesPayload,
  StationServiceActionResult,
} from './types';

export type StationServiceAction = 'start' | 'stop' | 'restart';

export interface PlatformActionError {
  message: string;
  diagnosticIds: string[];
  status?: number;
  code?: string;
}

export interface StationServiceOutcome {
  ok: boolean;
  result?: StationServiceActionResult;
  error?: PlatformActionError;
}

export interface RadioRestartOutcome {
  ok: boolean;
  operation?: PlatformOperation;
  existing?: boolean;
  error?: PlatformActionError;
}

export type GlobalRestartPhase =
  | 'idle'
  | 'queued'
  | 'running'
  | 'reconnecting'
  | 'verifying'
  | 'completed'
  | 'failed';

const OPERATION_STORAGE_KEY = 'vd.platform.radio-operation';
const OPERATION_TIMEOUT_MS = 120_000;
const OPERATION_POLL_MS = 900;
const SERVICE_VERIFY_POLL_MS = 1200;

const ACTIVE_STATUSES = new Set([
  'queued',
  'pending',
  'accepted',
  'running',
  'in_progress',
  'inprogress',
  'restarting',
  'started',
  'processing',
]);
const SUCCESS_STATUSES = new Set([
  'completed',
  'complete',
  'succeeded',
  'success',
  'done',
  'finished',
  'ok',
]);
const FAILURE_STATUSES = new Set([
  'failed',
  'failure',
  'error',
  'cancelled',
  'canceled',
  'aborted',
  'timeout',
  'timed_out',
]);

export function operationStatusKind(
  status: string,
): 'active' | 'success' | 'failure' | 'unknown' {
  const normalized = status.trim().toLowerCase();
  if (SUCCESS_STATUSES.has(normalized)) return 'success';
  if (FAILURE_STATUSES.has(normalized)) return 'failure';
  if (ACTIVE_STATUSES.has(normalized)) return 'active';
  return 'unknown';
}

function operationIdOf(operation: PlatformOperation | null): string | null {
  if (!operation) return null;
  return operation.operationId ?? operation.id;
}

function readStoredOperationId(): string | null {
  try {
    const value = window.sessionStorage.getItem(OPERATION_STORAGE_KEY);
    return value && value.trim() ? value.trim() : null;
  } catch {
    return null;
  }
}

function storeOperationId(id: string | null): void {
  try {
    if (id) window.sessionStorage.setItem(OPERATION_STORAGE_KEY, id);
    else window.sessionStorage.removeItem(OPERATION_STORAGE_KEY);
  } catch {
    /* приватный режим */
  }
}

function errorIds(error: unknown): string[] {
  const ids = apiErrorDiagnosticIds(error);
  if (
    error instanceof ApiError &&
    error.detail &&
    typeof error.detail.operation_id === 'string' &&
    !ids.includes(error.detail.operation_id)
  ) {
    ids.push(error.detail.operation_id);
  }
  return ids;
}

function mapPlatformError(caught: unknown, context: string): PlatformActionError {
  if (caught instanceof ApiError) {
    if (caught.status === 403) {
      return {
        message: `${context}: требуются права владельца платформы.`,
        diagnosticIds: errorIds(caught),
        status: caught.status,
        code: caught.code,
      };
    }
    if (caught.status === 404) {
      return {
        message: `${context}: станция или операция не найдена.`,
        diagnosticIds: errorIds(caught),
        status: caught.status,
        code: caught.code,
      };
    }
    if (caught.status === 422) {
      return {
        message: errorMessage(caught),
        diagnosticIds: errorIds(caught),
        status: caught.status,
        code: caught.code,
      };
    }
    if (caught.status === 507) {
      return {
        message: `Недостаточно свободного места на диске. ${errorMessage(caught)}`,
        diagnosticIds: errorIds(caught),
        status: caught.status,
        code: caught.code,
      };
    }
    if (caught.status === 0 || caught.code === 'network') {
      return {
        message:
          'Нет связи с gateway. Команда не подтверждена; обновите состояние служб после восстановления связи.',
        diagnosticIds: errorIds(caught),
        status: caught.status,
        code: caught.code,
      };
    }
    return {
      message: errorMessage(caught),
      diagnosticIds: errorIds(caught),
      status: caught.status,
      code: caught.code,
    };
  }
  if (caught instanceof DOMException && caught.name === 'AbortError') {
    return {
      message: 'Запрос отменён или не завершился вовремя. Состояние служб требует проверки.',
      diagnosticIds: [],
    };
  }
  if (caught instanceof TypeError) {
    return {
      message:
        'Нет связи с gateway. Команда не подтверждена; обновите состояние служб после восстановления связи.',
      diagnosticIds: [],
    };
  }
  return { message: errorMessage(caught), diagnosticIds: [] };
}

interface PlatformOpsValue {
  services: PlatformServicesPayload | null;
  servicesLoading: boolean;
  servicesError: string | null;
  refreshServices: () => Promise<void>;
  stationBusy: { stationId: string; action: StationServiceAction } | null;
  runStationService: (
    station: Pick<PlatformServiceStation, 'id' | 'name'>,
    action: StationServiceAction,
  ) => Promise<StationServiceOutcome>;
  restartRadio: () => Promise<RadioRestartOutcome>;
  operation: PlatformOperation | null;
  operationPhase: GlobalRestartPhase;
  operationMessage: string | null;
  operationError: PlatformActionError | null;
  operationActive: boolean;
  clearOperationResult: () => void;
  refreshOperationNow: () => void;
}

const PlatformOpsContext = createContext<PlatformOpsValue | null>(null);

function operationFromErrorDetail(caught: unknown): PlatformOperation | null {
  if (!(caught instanceof ApiError) || caught.status !== 409) return null;
  const detail = caught.detail;
  if (!detail) return null;
  const candidates = [
    detail.operation,
    detail.active_operation,
    detail.existing_operation,
    detail.platform_operation,
  ];
  for (const candidate of candidates) {
    const normalized = normalizePlatformOperation(candidate);
    if (normalized && operationIdOf(normalized)) return normalized;
  }
  const operationId =
    (typeof detail.operation_id === 'string' && detail.operation_id) ||
    (typeof detail.active_operation_id === 'string' && detail.active_operation_id) ||
    null;
  if (operationId) {
    return {
      id: operationId,
      operationId,
      scope: typeof detail.scope === 'string' ? detail.scope : 'all_radio',
      action: typeof detail.action === 'string' ? detail.action : null,
      status: typeof detail.status === 'string' ? detail.status : 'running',
      stationId: null,
      affectedStations: [],
      startedAt: null,
      finishedAt: null,
      currentStep: null,
      error: null,
      errorId: null,
      correlationId: null,
      raw: detail,
    };
  }
  return null;
}

export function PlatformOpsProvider({ children }: { children: ReactNode }) {
  const auth = useAuth();
  const location = useLocation();
  const ownerAdmin = Boolean(
    auth.state === 'authenticated' && auth.isOwner && location.pathname.startsWith('/admin'),
  );

  const [services, setServices] = useState<PlatformServicesPayload | null>(null);
  const [servicesLoading, setServicesLoading] = useState(false);
  const [servicesError, setServicesError] = useState<string | null>(null);
  const [stationBusy, setStationBusy] = useState<{
    stationId: string;
    action: StationServiceAction;
  } | null>(null);
  const stationBusyRef = useRef<{ stationId: string; action: StationServiceAction } | null>(
    null,
  );
  const mountedRef = useRef(true);
  const servicesAbortRef = useRef<AbortController | null>(null);
  const servicesSeqRef = useRef(0);
  const [operation, setOperation] = useState<PlatformOperation | null>(null);
  const operationRef = useRef<PlatformOperation | null>(null);
  const [operationPhase, setOperationPhase] = useState<GlobalRestartPhase>('idle');
  const [operationMessage, setOperationMessage] = useState<string | null>(null);
  const [operationError, setOperationError] = useState<PlatformActionError | null>(null);
  const trackingGenerationRef = useRef(0);
  const globalSubmitRef = useRef(false);
  const trackingTimerRef = useRef<number | null>(null);
  const trackingAbortRef = useRef<AbortController | null>(null);
  const trackedOperationIdRef = useRef<string | null>(null);

  const updateOperation = useCallback((next: PlatformOperation | null) => {
    operationRef.current = next;
    setOperation(next);
  }, []);

  const stopTracking = useCallback(() => {
    trackingGenerationRef.current += 1;
    trackingAbortRef.current?.abort();
    trackingAbortRef.current = null;
    if (trackingTimerRef.current !== null) {
      window.clearTimeout(trackingTimerRef.current);
      trackingTimerRef.current = null;
    }
  }, []);

  const wait = useCallback(
    (delay: number, generation: number) =>
      new Promise<boolean>((resolve) => {
        trackingTimerRef.current = window.setTimeout(() => {
          trackingTimerRef.current = null;
          resolve(generation === trackingGenerationRef.current);
        }, delay);
      }),
    [],
  );

  const fetchServicesOnce = useCallback(
    async (signal?: AbortSignal): Promise<PlatformServicesPayload> => {
      return api.platform.services(signal);
    },
    [],
  );

  const applyServices = useCallback((payload: PlatformServicesPayload) => {
    setServices(payload);
    setServicesError(null);
  }, []);

  const refreshServices = useCallback(async () => {
    if (!ownerAdmin) return;
    const seq = ++servicesSeqRef.current;
    servicesAbortRef.current?.abort();
    const controller = new AbortController();
    servicesAbortRef.current = controller;
    setServicesLoading(true);
    try {
      const payload = await fetchServicesOnce(controller.signal);
      if (!mountedRef.current || seq !== servicesSeqRef.current) return;
      applyServices(payload);
    } catch (caught) {
      if (!mountedRef.current || seq !== servicesSeqRef.current) return;
      if (caught instanceof DOMException && caught.name === 'AbortError') return;
      setServicesError(errorMessage(caught));
    } finally {
      if (mountedRef.current && seq === servicesSeqRef.current) {
        setServicesLoading(false);
      }
    }
  }, [ownerAdmin, fetchServicesOnce, applyServices]);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      servicesAbortRef.current?.abort();
      stopTracking();
    };
  }, [stopTracking]);

  useEffect(() => {
    if (!ownerAdmin) {
      servicesAbortRef.current?.abort();
      servicesSeqRef.current += 1;
      stopTracking();
      trackedOperationIdRef.current = null;
      setServices(null);
      setServicesError(null);
      setServicesLoading(false);
      setStationBusy(null);
      stationBusyRef.current = null;
      updateOperation(null);
      setOperationPhase('idle');
      setOperationMessage(null);
      setOperationError(null);
      return;
    }
    void refreshServices();
    const timer = window.setInterval(() => {
      if (document.visibilityState === 'visible') void refreshServices();
    }, 30000);
    return () => window.clearInterval(timer);
  }, [ownerAdmin, refreshServices, stopTracking, updateOperation]);

  // При перезагрузке вкладки возобновляем опрос durable операции по
  // сохранённому operation_id.
  const finishFailure = useCallback(
    (op: PlatformOperation | null, fallbackMessage: string) => {
      const err: PlatformActionError = {
        message: op?.error
          ? `${fallbackMessage}: ${op.error}`
          : fallbackMessage,
        diagnosticIds: [op?.errorId, op?.correlationId].filter(
          (value): value is string => Boolean(value),
        ),
      };
      storeOperationId(null);
      trackedOperationIdRef.current = null;
      setOperationPhase('failed');
      setOperationError(err);
      setOperationMessage(null);
    },
    [],
  );

  const verifyServicesAfterRestart = useCallback(
    async (generation: number, startedAt: number) => {
      setOperationPhase('verifying');
      for (;;) {
        if (generation !== trackingGenerationRef.current) return;
        if (Date.now() - startedAt > OPERATION_TIMEOUT_MS) {
          finishFailure(
            operationRef.current,
            'Перезапуск завершён, но службы не подтвердили готовность вовремя. Обновите состояние служб.',
          );
          return;
        }
        try {
          const controller = new AbortController();
          trackingAbortRef.current = controller;
          const payload = await fetchServicesOnce(controller.signal);
          if (generation !== trackingGenerationRef.current) return;
          applyServices(payload);
          setServicesLoading(false);
          setServicesError(null);
          setOperationPhase('completed');
          setOperationMessage('Перезапуск радиоплатформы завершён. Службы отвечают.');
          setOperationError(null);
          storeOperationId(null);
          trackedOperationIdRef.current = null;
          notifyDataChanged();
          return;
        } catch (caught) {
          if (generation !== trackingGenerationRef.current) return;
          if (caught instanceof ApiError && caught.status === 404) {
            finishFailure(
              operationRef.current,
              'Операция перезапуска не найдена на gateway. Проверьте состояние служб.',
            );
            return;
          }
          setOperationPhase('reconnecting');
          setOperationMessage('Проверяем службы после возврата gateway…');
          const next = await wait(SERVICE_VERIFY_POLL_MS, generation);
          if (!next) return;
        }
      }
    },
    [applyServices, fetchServicesOnce, finishFailure, wait],
  );

  const trackOperation = useCallback(
    async (initial: PlatformOperation) => {
      stopTracking();
      const generation = trackingGenerationRef.current;
      const startedAt = Date.now();
      const id = operationIdOf(initial);
      trackedOperationIdRef.current = id;
      updateOperation(initial);
      setOperationError(null);
      setOperationMessage(null);
      const statusKind = operationStatusKind(initial.status);
      setOperationPhase(
        statusKind === 'success'
          ? 'verifying'
          : statusKind === 'failure'
            ? 'failed'
            : initial.status.toLowerCase() === 'queued'
              ? 'queued'
              : 'running',
      );
      if (id) storeOperationId(id);
      if (statusKind === 'success') {
        await verifyServicesAfterRestart(generation, startedAt);
        return;
      }
      if (statusKind === 'failure') {
        finishFailure(initial, 'Перезапуск радиоплатформы завершился с ошибкой');
        return;
      }
      if (!id) {
        finishFailure(initial, 'Сервер не вернул идентификатор операции перезапуска.');
        return;
      }
      let current = initial;
      for (;;) {
        if (generation !== trackingGenerationRef.current) return;
        if (Date.now() - startedAt > OPERATION_TIMEOUT_MS) {
          finishFailure(
            current,
            'Не удалось подтвердить завершение перезапуска радиоплатформы за отведённое время. Проверьте службы.',
          );
          return;
        }
        const next = await wait(OPERATION_POLL_MS, generation);
        if (!next) return;
        try {
          const controller = new AbortController();
          trackingAbortRef.current = controller;
          const updated = await api.platform.serviceOperation(id, controller.signal);
          if (generation !== trackingGenerationRef.current) return;
          current = updated;
          updateOperation(updated);
          const kind = operationStatusKind(updated.status);
          if (kind === 'success') {
            setOperationMessage('Операция завершена. Проверяем службы…');
            await verifyServicesAfterRestart(generation, startedAt);
            return;
          }
          if (kind === 'failure') {
            finishFailure(updated, 'Перезапуск радиоплатформы завершился с ошибкой');
            void refreshServices();
            return;
          }
          setOperationPhase(
            updated.status.toLowerCase() === 'queued' ? 'queued' : 'running',
          );
          setOperationMessage(null);
        } catch (caught) {
          if (generation !== trackingGenerationRef.current) return;
          if (caught instanceof ApiError && caught.status === 404) {
            finishFailure(
              operationRef.current ?? current,
              'Операция перезапуска не найдена на gateway. Проверьте состояние служб.',
            );
            return;
          }
          // Gateway может быть временно недоступен во время рестарта —
          // продолжаем опрос и показываем переподключение, не объявляя успех.
          setOperationPhase('reconnecting');
          setOperationMessage(
            'Переподключение к gateway… Ждём возвращения сервиса и подтверждения операции.',
          );
        }
      }
    },
    [
      stopTracking,
      updateOperation,
      verifyServicesAfterRestart,
      finishFailure,
      wait,
      refreshServices,
    ],
  );

  // Восстановление активной операции, сохранённой до перезагрузки страницы.
  useEffect(() => {
    if (!ownerAdmin) return;
    const storedId = readStoredOperationId();
    if (!storedId) return;
    if (trackedOperationIdRef.current === storedId) return;
    if (operationRef.current && operationIdOf(operationRef.current) === storedId) return;
    const placeholder: PlatformOperation = {
      id: storedId,
      operationId: storedId,
      scope: 'all_radio',
      action: 'restart_radio',
      status: 'running',
      stationId: null,
      affectedStations: [],
      startedAt: null,
      finishedAt: null,
      currentStep: null,
      error: null,
      errorId: null,
      correlationId: null,
    };
    void trackOperation(placeholder);
  }, [ownerAdmin, trackOperation]);

  // Подхватываем активную глобальную операцию из ответа services (например,
  // после возврата gateway или из соседней вкладки) без запуска второй.
  useEffect(() => {
    if (!ownerAdmin) return;
    const op = services?.platformOperation ?? null;
    if (!op) return;
    const id = operationIdOf(op);
    if (!id) return;
    const kind = operationStatusKind(op.status);
    if (kind === 'active') {
      if (trackedOperationIdRef.current === id) return;
      if (operationActiveRef.current) return;
      void trackOperation(op);
      return;
    }
    if (operationPhase === 'idle') {
      updateOperation(op);
    }
  }, [services, ownerAdmin, operationPhase, trackOperation, updateOperation]);

  const runStationService = useCallback(
    async (
      station: Pick<PlatformServiceStation, 'id' | 'name'>,
      action: StationServiceAction,
    ): Promise<StationServiceOutcome> => {
      if (!ownerAdmin) {
        return {
          ok: false,
          error: { message: 'Техническое управление службами доступно только владельцу.', diagnosticIds: [] },
        };
      }
      if (stationBusyRef.current) {
        return {
          ok: false,
          error: {
            message: 'Дождитесь завершения текущей технической операции со службами.',
            diagnosticIds: [],
          },
        };
      }
      const busy = { stationId: station.id, action };
      stationBusyRef.current = busy;
      setStationBusy(busy);
      try {
        const result = await api.platform.stationServiceAction(station.id, action);
        if (!mountedRef.current) return { ok: false };
        await refreshServices();
        if (!result.ok) {
          return {
            ok: false,
            result,
            error: {
              message: `Службы станции «${station.name}»: операция завершилась с ошибкой.`,
              diagnosticIds: [
                ...(result.errorId ? [result.errorId] : []),
                ...(result.correlationId ? [result.correlationId] : []),
              ],
            },
          };
        }
        notifyDataChanged();
        return { ok: true, result };
      } catch (caught) {
        if (!mountedRef.current) return { ok: false };
        const mapped = mapPlatformError(
          caught,
          `Службы станции «${station.name}»`,
        );
        await refreshServices();
        return { ok: false, error: mapped };
      } finally {
        if (mountedRef.current) {
          stationBusyRef.current = null;
          setStationBusy(null);
        }
      }
    },
    [ownerAdmin, applyServices, refreshServices],
  );

  const operationActiveRef = useRef(false);
  operationActiveRef.current = ['queued', 'running', 'reconnecting', 'verifying'].includes(
    operationPhase,
  );

  const restartRadio = useCallback(async (): Promise<RadioRestartOutcome> => {
    if (!ownerAdmin) {
      return {
        ok: false,
        error: { message: 'Перезапуск радиоплатформы доступен только владельцу.', diagnosticIds: [] },
      };
    }
    if (globalSubmitRef.current || operationActiveRef.current) {
      return {
        ok: true,
        existing: true,
        operation: operationRef.current ?? undefined,
      };
    }
    globalSubmitRef.current = true;
    try {
      const result = await api.platform.restartRadio();
      const op: PlatformOperation = {
        id: result.operationId,
        operationId: result.operationId,
        scope: result.scope,
        action: 'restart',
        status: result.status,
        stationId: null,
        affectedStations: result.affectedStations,
        startedAt: null,
        finishedAt: null,
        currentStep: result.status === 'queued' ? 'queued' : null,
        error: null,
        errorId: null,
        correlationId: null,
        reused: result.reused,
        deduplicated: result.deduplicated,
        raw: result.raw,
      };
      void trackOperation(op);
      return {
        ok: true,
        operation: op,
        existing: result.reused || result.deduplicated || undefined,
      };
    } catch (caught) {
      if (caught instanceof ApiError && caught.status === 409) {
        let existing = operationFromErrorDetail(caught);
        if (!existing) {
          try {
            const payload = await fetchServicesOnce();
            applyServices(payload);
            existing =
              payload.platformOperation ??
              normalizePlatformOperation(
                (payload.raw as Record<string, unknown> | undefined)?.platform_operation,
              );
          } catch {
            existing = null;
          }
        }
        if (existing && operationIdOf(existing)) {
          void trackOperation(existing);
          return { ok: true, existing: true, operation: existing };
        }
        return {
          ok: false,
          error: {
            message:
              'Уже выполняется другая операция перезапуска. Обновите состояние служб, чтобы увидеть её статус.',
            diagnosticIds: errorIds(caught),
            status: caught.status,
            code: caught.code,
          },
        };
      }
      return {
        ok: false,
        error: mapPlatformError(caught, 'Перезапуск радиоплатформы'),
      };
    } finally {
      globalSubmitRef.current = false;
    }
  }, [ownerAdmin, trackOperation, fetchServicesOnce, applyServices]);

  const clearOperationResult = useCallback(() => {
    if (operationActiveRef.current) return;
    trackedOperationIdRef.current = null;
    updateOperation(null);
    setOperationPhase('idle');
    setOperationMessage(null);
    setOperationError(null);
  }, [updateOperation]);

  const refreshOperationNow = useCallback(() => {
    void refreshServices();
    if (operationRef.current) {
      void trackOperation(operationRef.current);
    }
  }, [trackOperation, refreshServices]);

  const value = useMemo<PlatformOpsValue>(
    () => ({
      services,
      servicesLoading,
      servicesError,
      refreshServices,
      stationBusy,
      runStationService,
      restartRadio,
      operation,
      operationPhase,
      operationMessage,
      operationError,
      operationActive: ['queued', 'running', 'reconnecting', 'verifying'].includes(
        operationPhase,
      ),
      clearOperationResult,
      refreshOperationNow,
    }),
    [
      services,
      servicesLoading,
      servicesError,
      refreshServices,
      stationBusy,
      runStationService,
      restartRadio,
      operation,
      operationPhase,
      operationMessage,
      operationError,
      clearOperationResult,
      refreshOperationNow,
    ],
  );

  return (
    <PlatformOpsContext.Provider value={value}>{children}</PlatformOpsContext.Provider>
  );
}

export function usePlatformOps(): PlatformOpsValue {
  const context = useContext(PlatformOpsContext);
  if (!context) throw new Error('PlatformOpsProvider отсутствует в дереве компонентов');
  return context;
}
