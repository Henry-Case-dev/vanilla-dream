import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState } from 'react';
import type { ReactNode } from 'react';
import { ApiError, api, errorMessage, normalizeNowPlaying, remapPublicCoverUrl } from './api';
import { useDataChanged } from './refresh';
import { useAuth } from './auth';
import type { HistoryEntry, NowPlaying, StationState } from './types';

export type FeedState = 'connecting' | 'live' | 'polling';

interface LiveContextValue {
  reserveEntry: string | null;
  playbackOrigin: string;
  setPlaybackOrigin: (origin: string) => void;
  publicOrigin: string;
  now: NowPlaying | null;
  control: StationState | null;
  loading: boolean;
  error: string | null;
  controlError: string | null;
  feed: FeedState;
  /** Монотонная ревизия состояния станции (SSE важнее старого HTTP). */
  revision: number;
  queueRevision: number | null;
  historyRevision: number | null;
  reload: () => void;
  reloadControl: () => void;
}

const LiveContext = createContext<LiveContextValue | null>(null);

/** Старый HTTP-ответ не должен перетирать более свежий SSE. */
export function isStaleHttp(currentRevision: number, incomingRevision: number): boolean {
  return incomingRevision < currentRevision;
}

export interface SnapshotStamp {
  revision: number;
  serverTime: string | null;
}

function serverTimeMs(value: string | null | undefined): number | null {
  if (!value) return null;
  const parsed = Date.parse(value);
  return Number.isFinite(parsed) ? parsed : null;
}

/**
 * Отбрасывает снимок старого поколения данных.
 *
 * Одной ревизии недостаточно: после восстановления резервной копии сервер
 * продолжает с меньшим номером ревизии, и все новые снимки навсегда выглядели
 * бы устаревшими. Время сервера упорядочивает поколения: более новое время
 * принимается и сбрасывает базовую ревизию, а более старое — это действительно
 * устаревший ответ (например, HTTP, пришедший после свежего SSE).
 */
export function isStaleSnapshot(current: SnapshotStamp, incoming: SnapshotStamp): boolean {
  const currentTime = serverTimeMs(current.serverTime);
  const incomingTime = serverTimeMs(incoming.serverTime);
  if (currentTime !== null && incomingTime !== null) {
    if (incomingTime < currentTime) return true;
    if (incomingTime > currentTime) return false;
    return incoming.revision < current.revision;
  }
  // Старый backend без server_time: прежняя защита по ревизии.
  return incoming.revision < current.revision;
}

/* ------------------------------------------------------------------ */
/* Публичный опрос now-playing                                         */
/* ------------------------------------------------------------------ */

/**
 * Предел одной попытки публичного API на конкретном origin.
 *
 * Основной домен может принять TCP-соединение и не ответить: без отдельного
 * таймаута такой запрос висит до отмены общим циклом, и метаданные не
 * переходят на резервный адрес. Ограничение действует на одну попытку и не
 * управляет всем циклом опроса.
 */
export const PUBLIC_API_TIMEOUT_MS = 3500;

/**
 * Пауза перед повторным обходом origins после полного отказа.
 *
 * Без неё интервал опроса (6 с) короче полного обхода зависших адресов
 * (3×3.5 с), очередь перезапусков не пустеет и цикл идёт непрерывно.
 * После успешного ответа задержка сбрасывается.
 */
export const PUBLIC_FEED_BACKOFF_MS = [1000, 2000, 4000, 8000, 15000, 30000] as const;

/** Попытка не уложилась в отведённое время; переходим к следующему origin. */
export class PublicFeedTimeoutError extends Error {
  constructor() {
    super('Сервер не ответил вовремя. Проверьте подключение и повторите попытку.');
    this.name = 'PublicFeedTimeoutError';
  }
}

export interface PublicFeedOptions {
  /** Упорядоченные кандидаты: текущий рабочий origin, затем остальные. */
  candidates: () => string[];
  load: (origin: string, signal: AbortSignal) => Promise<NowPlaying>;
  /** true — снимок принят; false — устарел, пробуем следующий origin. */
  accept: (snapshot: NowPlaying, origin: string) => boolean;
  onOrigin?: (origin: string) => void;
  onError?: (error: unknown) => void;
  timeoutMs?: number;
  setTimeout?: (handler: () => void, delay: number) => number;
  clearTimeout?: (id: number) => void;
}

/**
 * Порядок обхода адресов публичного API:
 * текущий рабочий origin, собственный origin страницы, остальные резервы.
 */
export function feedCandidates(
  publicOrigin: string,
  allowedOrigins: string[],
  selfOrigin: string,
): string[] {
  return [...new Set([
    publicOrigin,
    '',
    ...allowedOrigins.filter((origin) => origin !== selfOrigin),
  ])];
}

/**
 * Единственный цикл опроса публичного API.
 *
 * В отличие от прежнего поведения запросы не отменяют друг друга: пока цикл
 * работает, повторный запрос лишь помечает необходимость одного перезапуска
 * после завершения (последний вызов побеждает). Незавершённый fallback не
 * обрывается приходящим polling/visibility/reload. Каждая попытка ограничена
 * собственным таймаутом, а origin перебираются последовательно.
 */
export class PublicFeed {
  private readonly options: PublicFeedOptions;
  private readonly timeoutMs: number;
  private readonly schedule: (handler: () => void, delay: number) => number;
  private readonly cancel: (id: number) => void;
  private running: Promise<void> | null = null;
  private queued = false;
  private disposed = false;
  private active: AbortController | null = null;
  private backoffIndex = 0;
  private backoffTimer: number | null = null;
  private backoffResolve: (() => void) | null = null;

  constructor(options: PublicFeedOptions) {
    this.options = options;
    this.timeoutMs = options.timeoutMs ?? PUBLIC_API_TIMEOUT_MS;
    this.schedule = options.setTimeout ?? ((handler, delay) => window.setTimeout(handler, delay));
    this.cancel = options.clearTimeout ?? ((id) => window.clearTimeout(id));
  }

  busy(): boolean {
    return this.running !== null;
  }

  /** Запустить цикл; повторные вызовы не создают параллельных запросов. */
  request(): Promise<void> {
    if (this.disposed) return Promise.resolve();
    if (this.running) {
      this.queued = true;
      return this.running;
    }
    this.running = this.run();
    return this.running;
  }

  /** Остановить цикл и оборвать текущую попытку (размонтирование). */
  dispose(): void {
    this.disposed = true;
    this.queued = false;
    this.active?.abort();
    this.active = null;
    if (this.backoffTimer !== null) {
      this.cancel(this.backoffTimer);
      this.backoffTimer = null;
    }
    const resolve = this.backoffResolve;
    this.backoffResolve = null;
    resolve?.();
  }

  private waitBackoff(delay: number): Promise<void> {
    return new Promise((resolve) => {
      this.backoffResolve = resolve;
      this.backoffTimer = this.schedule(() => {
        this.backoffTimer = null;
        this.backoffResolve = null;
        resolve();
      }, delay);
    });
  }

  private async run(): Promise<void> {
    try {
      for (;;) {
        this.queued = false;
        const accepted = await this.poll();
        if (this.disposed) return;
        if (accepted) {
          this.backoffIndex = 0;
          // Успешный ответ и пришедший во время него запрос — сразу обновляемся.
          if (!this.queued) return;
          continue;
        }
        // Все origins недоступны: сохраняем снимок и выдерживаем паузу.
        // Запросы во время паузы не запускают цикл немедленно, а коалесцируются.
        const delay = PUBLIC_FEED_BACKOFF_MS[
          Math.min(this.backoffIndex, PUBLIC_FEED_BACKOFF_MS.length - 1)
        ];
        this.backoffIndex += 1;
        await this.waitBackoff(delay);
        if (this.disposed) return;
      }
    } finally {
      this.running = null;
    }
  }

  private async poll(): Promise<boolean> {
    let lastError: unknown;
    for (const origin of this.options.candidates()) {
      if (this.disposed) return false;
      const controller = new AbortController();
      this.active = controller;
      let timedOut = false;
      const timer = this.schedule(() => {
        timedOut = true;
        controller.abort();
      }, this.timeoutMs);
      try {
        const snapshot = await this.options.load(origin, controller.signal);
        if (this.disposed) return false;
        if (controller.signal.aborted) {
          if (timedOut) {
            lastError = new PublicFeedTimeoutError();
            continue;
          }
          return false;
        }
        if (this.options.accept(snapshot, origin)) {
          this.options.onOrigin?.(origin);
          return true;
        }
      } catch (caught) {
        if (this.disposed) return false;
        // Внешняя отмена — только dispose; таймаут переводит на следующий origin.
        if (!timedOut && controller.signal.aborted) return false;
        lastError = timedOut ? new PublicFeedTimeoutError() : caught;
      } finally {
        this.cancel(timer);
        if (this.active === controller) this.active = null;
      }
    }
    // Все адреса недоступны: последний снимок остаётся, цикл повторится позже.
    if (!this.disposed && lastError !== undefined) this.options.onError?.(lastError);
    return false;
  }
}

/** Ошибка отмены попытки: устаревший запрос не должен попасть в состояние. */
function feedAbortError(): DOMException {
  return new DOMException('Запрос отменён', 'AbortError');
}

export interface PublicHistoryFallbackOptions {
  timeoutMs?: number;
  load?: (origin: string, signal: AbortSignal) => Promise<HistoryEntry[]>;
  setTimeout?: (handler: () => void, delay: number) => number;
  clearTimeout?: (id: number) => void;
}

/**
 * Публичная история с последовательным fallback по тому же пулу origins.
 *
 * Каждая попытка ограничена своим таймаутом; при ошибке/зависании/невалидном
 * ответе берётся следующий origin. Внешняя отмена (новый запрос, размонтирование)
 * обрывает текущую попытку. Последний снимок хранит вызывающая сторона.
 */
export async function loadPublicHistory(
  candidates: string[],
  signal: AbortSignal,
  options: PublicHistoryFallbackOptions = {},
): Promise<HistoryEntry[]> {
  const timeoutMs = options.timeoutMs ?? PUBLIC_API_TIMEOUT_MS;
  const load = options.load ??
    ((origin, attemptSignal) =>
      api.public.history(6, origin || window.location.origin, attemptSignal));
  const schedule = options.setTimeout ?? ((handler, delay) => window.setTimeout(handler, delay));
  const cancel = options.clearTimeout ?? ((id) => window.clearTimeout(id));
  let lastError: unknown;

  for (const origin of candidates) {
    if (signal.aborted) throw feedAbortError();
    const controller = new AbortController();
    const abortAttempt = () => controller.abort();
    signal.addEventListener('abort', abortAttempt, { once: true });
    // Сигнал мог быть отменён между проверкой и подпиской.
    if (signal.aborted) controller.abort();
    let timedOut = false;
    const timer = schedule(() => {
      timedOut = true;
      controller.abort();
    }, timeoutMs);
    try {
      const data = await load(origin, controller.signal);
      if (signal.aborted) throw feedAbortError();
      if (controller.signal.aborted) {
        if (timedOut) {
          lastError = new PublicFeedTimeoutError();
          continue;
        }
        throw feedAbortError();
      }
      return data;
    } catch (caught) {
      if (signal.aborted) throw feedAbortError();
      if (!timedOut && controller.signal.aborted) throw feedAbortError();
      lastError = timedOut ? new PublicFeedTimeoutError() : caught;
    } finally {
      signal.removeEventListener('abort', abortAttempt);
      cancel(timer);
    }
  }
  throw lastError ?? new PublicFeedTimeoutError();
}

/** Единый источник текущего эфира и состояния управления. */
export function LiveProvider({ children }: { children: ReactNode }) {
  const { state: authState } = useAuth();
  const [now, setNow] = useState<NowPlaying | null>(null);
  const [playbackOrigin, setPlayback] = useState('');
  const [reserveEntry, setReserveEntry] = useState<string | null>(null);
  const [dataOrigin, setDataOrigin] = useState('');
  const allowedOrigins = useRef<string[]>([]);
  const publicOrigin = dataOrigin !== window.location.origin &&
    now?.station.publicOrigins.some((item) => item.origin === dataOrigin) ? dataOrigin : '';
  const setPlaybackOrigin = useCallback((origin: string) => {
    setPlayback(origin);
    if (origin && origin !== window.location.origin && allowedOrigins.current.includes(origin)) {
      setDataOrigin(origin);
    }
  }, []);
  const feedRef = useRef<PublicFeed | null>(null);
  const publicOriginRef = useRef(publicOrigin);
  publicOriginRef.current = publicOrigin;
  const [control, setControl] = useState<StationState | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [controlError, setControlError] = useState<string | null>(null);
  const [feed, setFeed] = useState<FeedState>('connecting');
  const disposed = useRef(false);
  const revisionRef = useRef(0);
  const serverTimeRef = useRef<string | null>(null);
  const generationRef = useRef(0);
  const controlRef = useRef<StationState | null>(null);
  const mountedControlRequest = useRef(0);

  const applySnapshot = useCallback((parsed: NowPlaying, source = ''): boolean => {
    if (
      isStaleSnapshot(
        { revision: revisionRef.current, serverTime: serverTimeRef.current },
        { revision: parsed.station.revision, serverTime: parsed.serverTime },
      )
    ) {
      return false;
    }
    const currentTime = serverTimeMs(serverTimeRef.current);
    const incomingTime = serverTimeMs(parsed.serverTime);
    if (
      currentTime !== null &&
      incomingTime !== null &&
      incomingTime > currentTime &&
      parsed.station.revision < revisionRef.current
    ) {
      // Новое поколение данных (восстановление БД с меньшей ревизией):
      // сбрасываем базовую ревизию и отбрасываем незавершённые admin-запросы
      // прошлого поколения. Намерение слушать живёт отдельно и не сбрасывается.
      generationRef.current += 1;
      controlRef.current = null;
    }
    revisionRef.current = parsed.station.revision;
    serverTimeRef.current = parsed.serverTime;
    allowedOrigins.current = parsed.station.publicOrigins.map((item) => item.origin);
    // Роль входа сохраняется до перезагрузки, в том числе при переходах внутри панели.
    if (parsed.station.publicOrigins.length) {
      const entry = parsed.station.publicOrigins.find((item) => item.origin === window.location.origin);
      setReserveEntry((previous) => previous ?? (entry && !entry.primary ? entry.origin : ''));
    }
    if (parsed.track) {
      parsed.track.coverUrl = remapPublicCoverUrl(parsed.track.coverUrl, parsed.station.baseUrl,
        parsed.station.publicOrigins, source || window.location.origin);
    }
    setNow(parsed);
    setError(null);
    setLoading(false);
    return true;
  }, []);

  const applyNow = useCallback(
    (raw: unknown) => {
      applySnapshot(normalizeNowPlaying(raw));
    },
    [applySnapshot],
  );

  const loadOnce = useCallback((): Promise<void> => {
    return feedRef.current?.request() ?? Promise.resolve();
  }, []);

  // Один живой цикл опроса на провайдер. Пересоздаётся только при
  // размонтировании (StrictMode в разработке монтирует компонент дважды).
  const acceptRef = useRef(applySnapshot);
  acceptRef.current = applySnapshot;
  useEffect(() => {
    const feed = new PublicFeed({
      candidates: () => feedCandidates(
        publicOriginRef.current,
        allowedOrigins.current,
        window.location.origin,
      ),
      load: (origin, signal) =>
        // Публичный API не должен получать cookies/CSRF даже на своём origin.
        api.public.nowPlaying(origin || window.location.origin, signal),
      accept: (snapshot, origin) => acceptRef.current(snapshot, origin),
      onOrigin: setDataOrigin,
      onError: (caught) => {
        if (disposed.current) return;
        setError((previous) => previous ?? errorMessage(caught));
        setLoading(false);
      },
    });
    feedRef.current = feed;
    return () => {
      feed.dispose();
      if (feedRef.current === feed) feedRef.current = null;
    };
  }, []);

  const reloadControl = useCallback(async () => {
    if (authState !== 'authenticated') return;
    const requestId = ++mountedControlRequest.current;
    const requestGeneration = generationRef.current;
    try {
      const next = await api.admin.station.state();
      if (disposed.current || requestId !== mountedControlRequest.current) return;
      // Ответ, начатый до смены поколения, относится к устаревшему снимку.
      if (requestGeneration !== generationRef.current) return;
      if (isStaleHttp(revisionRef.current, next.revision)) return;
      revisionRef.current = Math.max(revisionRef.current, next.revision);
      controlRef.current = next;
      setControl(next);
      setControlError(null);
    } catch (caught) {
      if (disposed.current || requestId !== mountedControlRequest.current) return;
      if (requestGeneration !== generationRef.current) return;
      if (caught instanceof ApiError && caught.status === 404) {
        // Старый backend без state endpoint: работаем по публичному station.
        setControl(null);
        setControlError(null);
        return;
      }
      setControlError(errorMessage(caught));
    }
  }, [authState]);

  useEffect(() => {
    disposed.current = false;
    let source: EventSource | null = null;
    let pollTimer: number | null = null;
    let reconnectTimer: number | null = null;
    let attempts = 0;

    const stopPolling = () => {
      if (pollTimer !== null) {
        window.clearInterval(pollTimer);
        pollTimer = null;
      }
    };

    const startPolling = () => {
      if (pollTimer !== null || disposed.current) return;
      pollTimer = window.setInterval(() => {
        void loadOnce();
      }, 6000);
    };

    const connect = () => {
      if (disposed.current) return;
      if (publicOrigin) {
        setFeed('polling');
        startPolling();
        return;
      }
      let next: EventSource;
      try {
        next = new EventSource('/api/public/events');
      } catch {
        setFeed('polling');
        startPolling();
        return;
      }
      source = next;

      next.onopen = () => {
        if (disposed.current || source !== next) return;
        attempts = 0;
        setFeed('live');
        stopPolling();
      };

      next.onmessage = (event) => {
        if (!event.data || disposed.current || source !== next) return;
        try {
          applyNow(JSON.parse(event.data) as unknown);
          setFeed('live');
          stopPolling();
        } catch {
          /* служебный комментарий или неполный кадр — пропускаем */
        }
      };

      next.onerror = () => {
        if (source !== next) return;
        next.close();
        if (source === next) source = null;
        if (disposed.current) return;
        attempts += 1;
        setFeed('polling');
        startPolling();
        void loadOnce();
        if (reconnectTimer !== null) window.clearTimeout(reconnectTimer);
        reconnectTimer = window.setTimeout(() => {
          reconnectTimer = null;
          connect();
        }, Math.min(30000, 4000 * attempts));
      };
    };

    void loadOnce();
    connect();

    const onVisibility = () => {
      if (document.visibilityState === 'visible') void loadOnce();
    };
    document.addEventListener('visibilitychange', onVisibility);

    return () => {
      disposed.current = true;
      document.removeEventListener('visibilitychange', onVisibility);
      if (source) source.close();
      source = null;
      stopPolling();
      if (reconnectTimer !== null) window.clearTimeout(reconnectTimer);
    };
  }, [applyNow, loadOnce, publicOrigin]);

  // Админское состояние (режим, pending, реальный override) — только в панели.
  useEffect(() => {
    if (authState === 'authenticated') void reloadControl();
  }, [authState, reloadControl]);

  const stationRevision = now?.station.revision ?? 0;
  useEffect(() => {
    if (authState !== 'authenticated') return;
    if (controlRef.current && controlRef.current.revision >= stationRevision) return;
    void reloadControl();
  }, [authState, stationRevision, reloadControl]);

  useEffect(() => {
    if (authState !== 'authenticated') return;
    const timer = window.setInterval(() => void reloadControl(), 15000);
    return () => window.clearInterval(timer);
  }, [authState, reloadControl]);

  const reload = useCallback(() => {
    void loadOnce();
    void reloadControl();
  }, [loadOnce, reloadControl]);
  // Consumers use this callback in effects (for example, the pending-sync
  // timer). Keep the context function identity stable while public snapshots
  // change `now`; otherwise a 1 s SSE stream recreates the interval before it
  // can fire and an applied revision is never observed.
  const reloadControlValue = useCallback(() => {
    void reloadControl();
  }, [reloadControl]);

  useDataChanged(() => {
    void loadOnce();
    void reloadControl();
  });

  const value = useMemo<LiveContextValue>(
    () => ({
      reserveEntry, playbackOrigin, setPlaybackOrigin, publicOrigin,
      now,
      control,
      loading,
      error,
      controlError,
      feed,
      revision: Math.max(revisionRef.current, now?.station.revision ?? 0),
      queueRevision: now?.queueRevision ?? null,
      historyRevision: now?.historyRevision ?? null,
      reload,
      reloadControl: reloadControlValue,
    }),
    [now, control, loading, error, controlError, feed, reload, reloadControlValue, reserveEntry, playbackOrigin, setPlaybackOrigin, publicOrigin],
  );

  return <LiveContext.Provider value={value}>{children}</LiveContext.Provider>;
}

export function useLive(): LiveContextValue {
  const context = useContext(LiveContext);
  if (!context) throw new Error('LiveProvider отсутствует в дереве компонентов');
  return context;
}

export function useNowPlaying(): NowPlaying | null {
  return useLive().now;
}

/**
 * Состояние управления с публичным fallback, когда endpoint ещё недоступен.
 *
 * Помимо fallback этот селектор снимает отставание статуса: админский снимок
 * обновляется только поллингом (раз в 15 с) или когда публичная ревизия
 * перерастает его собственную, а переходы `starting → reconnecting → error`
 * раньше не увеличивали ревизию. Публичный SSE-снимок тех же полей приходит
 * без дополнительного запроса, поэтому при равной или большей ревизии он
 * считается более свежим фактом. Поля, которых нет в публичном снимке
 * (ожидающий источник, override, applied_revision, номер движка), остаются
 * из админского состояния.
 */
export function effectiveControl(
  control: StationState | null,
  now: NowPlaying | null,
): StationState | null {
  if (!now) return control;
  const publicState = now.station;
  if (control) {
    if (publicState.revision < control.revision) return control;
    return {
      ...control,
      mode: publicState.mode,
      effectiveSource: publicState.effectiveSource,
      desired: publicState.desired,
      status: publicState.status,
      reason: publicState.reason,
      revision: Math.max(control.revision, publicState.revision),
    };
  }
  return {
    mode: now.station.mode,
    selectedPlaylistId: now.station.programPlaylistId ?? now.station.effectiveSource?.playlistId ?? null,
    programPlaylistId: now.station.programPlaylistId,
    effectiveSource: now.station.effectiveSource,
    pendingSource: now.station.pendingSource,
    override: now.station.override,
    desired: now.station.desired,
    status: now.station.status,
    reason: now.station.reason,
    repeatGovernedBy: now.station.repeatGovernedBy,
    engineInstance: null,
    revision: now.station.revision,
    appliedRevision: null,
    notice: now.station.notice,
    diagnosticReason: now.station.diagnosticReason,
  };
}
