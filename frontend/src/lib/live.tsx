import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState } from 'react';
import type { ReactNode } from 'react';
import { useLocation } from 'react-router-dom';
import {
  ApiError,
  STATION_FORBIDDEN_EVENT,
  STATION_REMOVED_EVENT,
  api,
  errorMessage,
  normalizeNowPlaying,
  remapPublicCoverUrl,
  setActiveStationSlug,
} from './api';
import { useDataChanged } from './refresh';
import { useAuth } from './auth';
import { isStationDeleting, useStationDeleting } from './station-deletion-state';
import type { HistoryEntry, NowPlaying, NowStation, StationState, StationSummary } from './types';
import { LAST_ADMIN_STATION_KEY } from './auth';
import {
  bootstrapOriginPool,
  normalizePublicOrigin,
  platformAllowedOrigins,
  resolveOriginRole,
  serverPrimaryOrigin,
  updateOriginPoolFromPayload,
  useOriginPool,
  type OriginPool,
} from './origins';

export type FeedState = 'connecting' | 'live' | 'polling';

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

/**
 * Паузы лёгкой проверки основного адреса, пока метаданные идут с резерва.
 * Проверка не прерывает текущий поток и не создаёт параллельных попыток.
 */
export const PUBLIC_ORIGIN_RECHECK_MS = [5000, 10000, 20000, 30000] as const;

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

export interface OriginFallbackOptions<T> {
  timeoutMs?: number;
  onOrigin?: (origin: string) => void;
  shouldStop?: (error: unknown) => boolean;
  setTimeout?: (handler: () => void, delay: number) => number;
  clearTimeout?: (id: number) => void;
  load: (origin: string, signal: AbortSignal) => Promise<T>;
}

/**
 * Последовательный fallback по пулу origins для любых публичных чтений.
 *
 * Каждая попытка ограничена собственным таймаутом; при ошибке/зависании
 * берётся следующий адрес. Внешняя отмена обрывает текущую попытку и не
 * превращается в ошибку сети. Порядок кандидатов задаёт вызывающая сторона
 * (рабочий origin → текущий → резервы), а не роли доменов.
 */
export async function loadPublicWithFallback<T>(
  candidates: string[],
  signal: AbortSignal,
  options: OriginFallbackOptions<T>,
): Promise<T> {
  const timeoutMs = options.timeoutMs ?? PUBLIC_API_TIMEOUT_MS;
  const schedule = options.setTimeout ?? ((handler, delay) => window.setTimeout(handler, delay));
  const cancel = options.clearTimeout ?? ((id) => window.clearTimeout(id));
  const ordered = Array.from(new Set(candidates));
  if (ordered.length === 0) ordered.push('');
  let lastError: unknown;

  for (const origin of ordered) {
    if (signal.aborted) throw feedAbortError();
    const controller = new AbortController();
    const abortAttempt = () => controller.abort();
    signal.addEventListener('abort', abortAttempt, { once: true });
    if (signal.aborted) controller.abort();
    let timedOut = false;
    const timer = schedule(() => {
      timedOut = true;
      controller.abort();
    }, timeoutMs);
    try {
      const data = await options.load(origin, controller.signal);
      if (signal.aborted) throw feedAbortError();
      if (controller.signal.aborted) {
        if (timedOut) {
          lastError = new PublicFeedTimeoutError();
          continue;
        }
        throw feedAbortError();
      }
      options.onOrigin?.(origin);
      return data;
    } catch (caught) {
      if (signal.aborted) throw feedAbortError();
      if (!timedOut && controller.signal.aborted) throw feedAbortError();
      lastError = timedOut ? new PublicFeedTimeoutError() : caught;
      if (options.shouldStop?.(lastError)) break;
    } finally {
      signal.removeEventListener('abort', abortAttempt);
      cancel(timer);
    }
  }
  throw lastError ?? new PublicFeedTimeoutError();
}

export interface PublicHistoryFallbackOptions {
  timeoutMs?: number;
  slug?: string;
  load?: (origin: string, signal: AbortSignal) => Promise<HistoryEntry[]>;
  setTimeout?: (handler: () => void, delay: number) => number;
  clearTimeout?: (id: number) => void;
  onOrigin?: (origin: string) => void;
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
  const load = options.load ??
    ((origin, attemptSignal) =>
      api.public.history(options.slug ?? '', 6, origin || window.location.origin, attemptSignal));
  return loadPublicWithFallback(candidates, signal, {
    timeoutMs: options.timeoutMs,
    onOrigin: options.onOrigin,
    load,
    setTimeout: options.setTimeout,
    clearTimeout: options.clearTimeout,
  });
}

export type LiveMode = 'public' | 'admin-station' | 'admin-global' | 'none';

interface KeyedStatus {
  slug: string | null;
  loading: boolean;
  error: string | null;
  notFound: boolean;
  forbidden: boolean;
  feed: FeedState;
  detail: StationSummary | null;
  detailResolved: boolean;
}

interface LiveContextValue {
  mode: LiveMode;
  stationSlug: string | null;
  stationKey: string;
  stationInfo: StationSummary | null;
  catalog: StationSummary[];
  catalogLoading: boolean;
  catalogError: string | null;
  reloadCatalog: () => void;
  reserveEntry: string | null;
  /** Фактический origin подтверждённого аудиопотока; пусто без локального звука. */
  audioOrigin: string;
  /** Фактический origin, откуда получены показанные метаданные станции. */
  metadataOrigin: string;
  /** Предпочтительный рабочий origin для новых запросов и health policy. */
  lastWorkingOrigin: string;
  setPlaybackOrigin: (origin: string) => void;
  /** Общеплатформенный пул разрешённых origins (primary/reserve/allowlist). */
  originPool: OriginPool;
  noteMetadataOrigin: (origin: string) => void;
  publicOrigin: string;
  now: NowPlaying | null;
  control: StationState | null;
  loading: boolean;
  error: string | null;
  controlError: string | null;
  feed: FeedState;
  notFound: boolean;
  stationForbidden: boolean;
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
 */
export function isStaleSnapshot(current: SnapshotStamp, incoming: SnapshotStamp): boolean {
  const currentTime = serverTimeMs(current.serverTime);
  const incomingTime = serverTimeMs(incoming.serverTime);
  if (currentTime !== null && incomingTime !== null) {
    if (incomingTime < currentTime) return true;
    if (incomingTime > currentTime) return false;
    return incoming.revision < current.revision;
  }
  return incoming.revision < current.revision;
}

export interface RollbackBarrier {
  timeMs: number | null;
  revision: number;
  /**
   * Верхняя граница pre-rollback поколения для legacy-ответов без server_time:
   * снимок с ревизией >= ceiling относится к старому поколению до первого
   * пост-rollback публичного обновления.
   */
  legacyCeiling?: number | null;
}

/**
 * После принятого rollback/restore старый HTTP-ответ с временем не новее
 * rollback-снимка (включая ту же миллисекунду с другой ревизией) устарел,
 * даже если его revision больше новой.
 */
export function isStaleRollbackSnapshot(
  current: SnapshotStamp,
  incoming: SnapshotStamp,
  barrier: RollbackBarrier | null,
): boolean {
  if (!barrier) return false;
  const incomingTime = serverTimeMs(incoming.serverTime);
  if (barrier.timeMs !== null && incomingTime !== null) {
    if (incomingTime < barrier.timeMs) return true;
    if (incomingTime > barrier.timeMs) return false;
    return incoming.revision !== current.revision;
  }
  if (
    barrier.legacyCeiling != null &&
    incoming.revision >= barrier.legacyCeiling &&
    incoming.revision !== current.revision
  ) {
    return true;
  }
  return false;
}

function readStoredAdminSlug(): string | null {
  try {
    const value = window.sessionStorage.getItem(LAST_ADMIN_STATION_KEY);
    return value && value.trim() ? value.trim() : null;
  } catch {
    return null;
  }
}

function mergeNowWithInfo(
  now: NowPlaying,
  info: StationSummary | null,
  slug: string,
): NowPlaying {
  const station: NowStation = { ...now.station };
  if (slug) station.slug = slug;
  else if (!station.slug && info?.slug) station.slug = info.slug;
  if (info) {
    if (!station.name || station.name === 'Vanilla Dream Radio') station.name = info.name;
    if (station.description === null) station.description = info.description;
    if (station.genre === null) station.genre = info.genre;
    if (station.icon === null) station.icon = info.icon;
    if (station.color === null) station.color = info.color;
    if (info.visible === false) station.visible = false;
  }
  return { ...now, station };
}

/**
 * Единый источник текущего эфира и состояния управления. Привязан к станции из
 * URL/маршрута вкладки; смена станции закрывает старые подписки и отбрасывает
 * поздние ответы, не используя данные другой станции.
 */
export function LiveProvider({ children }: { children: ReactNode }) {
  const location = useLocation();
  const { state: authState, stations: authStations } = useAuth();
  const pathname = location.pathname;

  const adminStationMatch = /^\/admin\/stations\/([^/]+)(?:\/|$)/.exec(pathname);
  const isAdminPath = pathname === '/admin' || pathname.startsWith('/admin/');
  const isPublicSurface = !isAdminPath && !pathname.startsWith('/invite/') && !pathname.startsWith('/reset/');
  const publicDirectMatch = isPublicSurface ? /^\/([^/]+)\/?$/.exec(pathname) : null;
  const publicDirectSlug = publicDirectMatch ? decodeURIComponent(publicDirectMatch[1] ?? '') : null;
  const isAdminGlobal = isAdminPath && !adminStationMatch;

  const originPool = useOriginPool();
  useEffect(() => {
    void bootstrapOriginPool();
  }, []);
  const [catalog, setCatalog] = useState<StationSummary[]>([]);
  const [catalogLoading, setCatalogLoading] = useState(false);
  const [catalogError, setCatalogError] = useState<string | null>(null);
  const [catalogToken, setCatalogToken] = useState(0);

  let mode: LiveMode = 'none';
  let routeSlug: string | null = null;
  let slug: string | null = null;
  const storedAdminSlug: string | null = isAdminGlobal ? readStoredAdminSlug() : null;
  const storedAdminDeleting = useStationDeleting(storedAdminSlug);

  if (adminStationMatch) {
    mode = 'admin-station';
    routeSlug = decodeURIComponent(adminStationMatch[1] ?? '');
    slug = routeSlug;
  } else if (isAdminGlobal) {
    mode = 'admin-global';
    if (
      authState === 'authenticated' &&
      storedAdminSlug &&
      (authStations.some((station) => station.slug === storedAdminSlug) ||
        storedAdminDeleting)
    ) {
      slug = storedAdminSlug;
    }
  } else if (isPublicSurface) {
    mode = 'public';
    if (pathname === '/') {
      slug = catalog.find((station) => station.visible !== false)?.slug ?? null;
    } else if (publicDirectSlug) {
      slug = publicDirectSlug;
    }
  }

  const stationKey = slug ? `station:${slug}` : '';
  // Станционные JSON-запросы всегда идут по slug из URL текущей вкладки.
  setActiveStationSlug(mode === 'admin-station' || mode === 'admin-global' ? slug : null);

  const [snapshot, setSnapshot] = useState<{ slug: string | null; now: NowPlaying | null }>({
    slug: null,
    now: null,
  });
  const [status, setStatus] = useState<KeyedStatus>({
    slug: null,
    loading: false,
    error: null,
    notFound: false,
    forbidden: false,
    feed: 'connecting',
    detail: null,
    detailResolved: false,
  });
  const [controlState, setControlState] = useState<{ slug: string | null; control: StationState | null }>({
    slug: null,
    control: null,
  });
  const [controlErrorState, setControlErrorState] = useState<{ slug: string | null; error: string | null }>({
    slug: null,
    error: null,
  });

  const [audioOrigin, setAudioOrigin] = useState('');
  const [reserveEntry, setReserveEntry] = useState<string | null>(null);
  const [metadataOrigin, setMetadataOrigin] = useState('');
  const [detailToken, setDetailToken] = useState(0);
  const initialOrigin = normalizePublicOrigin(window.location.origin) ?? window.location.origin;
  const [lastWorkingOrigin, setLastWorkingOrigin] = useState(initialOrigin);

  const activeSlugRef = useRef<string | null>(slug);
  activeSlugRef.current = slug;
  const modeRef = useRef<LiveMode>(mode);
  modeRef.current = mode;
  const lastWorkingOriginRef = useRef(lastWorkingOrigin);
  lastWorkingOriginRef.current = lastWorkingOrigin;
  const metadataOriginRef = useRef(metadataOrigin);
  metadataOriginRef.current = metadataOrigin;
  const catalogOriginRef = useRef('');
  const detailOriginRef = useRef('');
  const stationOriginsRef = useRef<string[]>([]);
  const revisionRef = useRef(0);
  const serverTimeRef = useRef<string | null>(null);
  const snapshotSeqRef = useRef(0);
  const rollbackBarrierRef = useRef<RollbackBarrier | null>(null);
  const generationRef = useRef(0);
  const controlRef = useRef<StationState | null>(null);
  const mountedControlRequest = useRef(0);
  const feedRef = useRef<PublicFeed | null>(null);
  const disposed = useRef(false);

  const currentNowRaw = snapshot.slug === slug ? snapshot.now : null;
  const catalogInfo = slug ? catalog.find((station) => station.slug === slug) ?? null : null;
  const authInfo = slug ? authStations.find((station) => station.slug === slug) ?? null : null;
  const detailInfo = status.slug === slug ? status.detail : null;
  const stationInfo = catalogInfo ?? detailInfo ?? authInfo;
  const currentNow = useMemo(
    () => (currentNowRaw && slug ? mergeNowWithInfo(currentNowRaw, stationInfo, slug) : null),
    [currentNowRaw, stationInfo, slug],
  );
  const publicOrigin = metadataOrigin && metadataOrigin !== window.location.origin &&
    currentNow?.station.publicOrigins.some((item) => item.origin === metadataOrigin)
    ? metadataOrigin
    : '';
  const publicOriginRef = useRef(publicOrigin);
  publicOriginRef.current = publicOrigin;

  const noteMetadataOrigin = useCallback((origin: string) => {
    const canonical = normalizePublicOrigin(origin || window.location.origin);
    if (!canonical) return;
    metadataOriginRef.current = canonical;
    setMetadataOrigin((previous) => (previous === canonical ? previous : canonical));
    lastWorkingOriginRef.current = canonical;
    setLastWorkingOrigin((previous) => (previous === canonical ? previous : canonical));
  }, []);

  const preferredWorkingArg = useCallback((): string => {
    const current = lastWorkingOriginRef.current;
    return current && current !== window.location.origin ? current : '';
  }, []);

  const requestCandidates = useCallback(
    (): string[] => feedCandidates(
      preferredWorkingArg(),
      platformAllowedOrigins(stationOriginsRef.current),
      window.location.origin,
    ),
    [preferredWorkingArg],
  );
  // Каталог: общеплатформенный пул origins, ограниченные попытки, single-flight
  // (новый запрос отменяет предыдущий) и backoff после полного отказа.
  useEffect(() => {
    if (!isPublicSurface) {
      setCatalog([]);
      setCatalogLoading(false);
      setCatalogError(null);
      return;
    }
    let cancelled = false;
    let active: AbortController | null = null;
    let retryTimer: number | null = null;
    let backoffIndex = 0;
    let sequence = 0;

    const run = async (initial: boolean): Promise<void> => {
      if (cancelled) return;
      if (retryTimer !== null) {
        window.clearTimeout(retryTimer);
        retryTimer = null;
      }
      const requestId = ++sequence;
      active?.abort();
      const controller = new AbortController();
      active = controller;
      if (initial) setCatalogLoading(true);
      try {
        const list = await loadPublicWithFallback(
          requestCandidates(),
          controller.signal,
          {
            load: (origin, signal) =>
              api.public.stations(origin || window.location.origin, signal),
            onOrigin: (origin) => {
              if (!cancelled && requestId === sequence) {
                catalogOriginRef.current = normalizePublicOrigin(origin || window.location.origin) ?? '';
                noteMetadataOrigin(origin);
              }
            },
          },
        );
        if (cancelled || controller.signal.aborted || requestId !== sequence) return;
        for (const station of list) {
          if (station.publicOrigins?.length) {
            updateOriginPoolFromPayload(station.publicOrigins);
          }
        }
        setCatalog(list);
        setCatalogError(null);
        setCatalogLoading(false);
        backoffIndex = 0;
      } catch (caught) {
        if (cancelled || controller.signal.aborted || requestId !== sequence) return;
        if (caught instanceof DOMException && caught.name === 'AbortError') return;
        setCatalogError(errorMessage(caught));
        setCatalogLoading(false);
        const delay = PUBLIC_FEED_BACKOFF_MS[
          Math.min(backoffIndex, PUBLIC_FEED_BACKOFF_MS.length - 1)
        ] ?? 30_000;
        backoffIndex += 1;
        retryTimer = window.setTimeout(() => {
          retryTimer = null;
          void run(false);
        }, delay);
      }
    };
    const onOnline = () => {
      if (!cancelled) void run(false);
    };
    void run(true);
    window.addEventListener('online', onOnline);
    return () => {
      cancelled = true;
      active?.abort();
      if (retryTimer !== null) window.clearTimeout(retryTimer);
      window.removeEventListener('online', onOnline);
    };
  }, [isPublicSurface, catalogToken, noteMetadataOrigin, requestCandidates]);

  const statusCurrent: KeyedStatus = status.slug === slug
    ? status
    : {
        slug,
        loading: slug !== null,
        error: null,
        notFound: false,
        forbidden: false,
        feed: 'connecting',
        detail: null,
        detailResolved: false,
      };
  const stationForbidden = statusCurrent.forbidden;
  const stationNotFound = statusCurrent.notFound;
  const needsPublicDetail =
    mode === 'public' &&
    Boolean(slug) &&
    !catalog.some((station) => station.slug === slug);
  const waitingPublicDetail =
    needsPublicDetail &&
    !(status.slug === slug && status.detailResolved) &&
    !stationNotFound;
  const control = controlState.slug === slug ? controlState.control : null;
  const controlError = controlErrorState.slug === slug ? controlErrorState.error : null;

  const patchStatus = useCallback((forSlug: string, patch: Partial<KeyedStatus>) => {
    setStatus((previous) => {
      const base: KeyedStatus = previous.slug === forSlug
        ? previous
        : {
            slug: forSlug,
            loading: true,
            error: null,
            notFound: false,
            forbidden: false,
            feed: 'connecting',
            detail: null,
            detailResolved: false,
          };
      return { ...base, ...patch };
    });
  }, []);

  const markTerminal = useCallback(
    (forSlug: string, reason: 'forbidden' | 'not_found', message: string) => {
      if (activeSlugRef.current !== forSlug) return;
      // Пока идёт подтверждённое пользователем удаление, промежуточный 404
      // фоновых запросов (SSE/polling/state) не закрывает страницу до исхода
      // DELETE. После ошибки состояние «удаляется» снимается, и обычная
      // обработка 404 снова действует.
      if (reason === 'not_found' && isStationDeleting(forSlug)) return;
      generationRef.current += 1;
      revisionRef.current = 0;
      serverTimeRef.current = null;
      rollbackBarrierRef.current = null;
      stationOriginsRef.current = [];
      mountedControlRequest.current += 1;
      controlRef.current = null;
      setSnapshot({ slug: forSlug, now: null });
      setControlState({ slug: forSlug, control: null });
      setControlErrorState({ slug: forSlug, error: null });
      patchStatus(forSlug, {
        notFound: reason === 'not_found',
        forbidden: reason === 'forbidden',
        error: message,
        loading: false,
        detailResolved: true,
        feed: 'connecting',
      });
    },
    [patchStatus],
  );

  // Аудиопоток фиксирует только собственный подтверждённый origin и не
  // подменяет origin метаданных/предпочтительный рабочий адрес.
  const setPlaybackOrigin = useCallback((origin: string) => {
    const canonical = origin ? normalizePublicOrigin(origin) : null;
    const next = canonical ?? '';
    setAudioOrigin((previous) => (previous === next ? previous : next));
  }, []);

  // Смена станции: очищаем только станционные снимки. Пул origins и
  // последний рабочий origin (health policy) остаются общеплатформенными.
  useEffect(() => {
    generationRef.current += 1;
    revisionRef.current = 0;
    serverTimeRef.current = null;
    rollbackBarrierRef.current = null;
    stationOriginsRef.current = [];
    controlRef.current = null;
    mountedControlRequest.current += 1;
    metadataOriginRef.current = '';
    setMetadataOrigin('');
    setAudioOrigin('');
    catalogOriginRef.current = '';
    detailOriginRef.current = '';
    setReserveEntry(null);
    setStatus({
      slug,
      loading: slug !== null,
      error: null,
      notFound: false,
      forbidden: false,
      feed: 'connecting',
      detail: null,
      detailResolved: false,
    });
    setSnapshot({ slug, now: null });
    setControlState({ slug, control: null });
    setControlErrorState({ slug, error: null });
  }, [slug]);

  const applySnapshot = useCallback((
    parsed: NowPlaying,
    source: string,
    forSlug: string,
    options: { stream?: boolean } = {},
  ): boolean => {
    if (activeSlugRef.current !== forSlug) return false;
    if (parsed.station.slug && parsed.station.slug !== forSlug) return false;
    const previousRevision = revisionRef.current;
    const currentTime = serverTimeMs(serverTimeRef.current);
    const incomingTime = serverTimeMs(parsed.serverTime);
    const stale = isStaleSnapshot(
      { revision: previousRevision, serverTime: serverTimeRef.current },
      { revision: parsed.station.revision, serverTime: parsed.serverTime },
    );
    const staleAfterRollback = isStaleRollbackSnapshot(
      { revision: previousRevision, serverTime: serverTimeRef.current },
      { revision: parsed.station.revision, serverTime: parsed.serverTime },
      rollbackBarrierRef.current,
    );
    // Ordered SSE stream без server_time: меньшее поколение после restore/rollback
    // является новым состоянием, а не устаревшим HTTP-ответом.
    const streamRollback =
      Boolean(options.stream) &&
      parsed.station.revision < previousRevision &&
      !parsed.serverTime &&
      !serverTimeRef.current;
    if ((stale && !streamRollback) || staleAfterRollback) {
      return false;
    }
    const rollback =
      parsed.station.revision < previousRevision &&
      ((currentTime !== null &&
        incomingTime !== null &&
        incomingTime > currentTime) ||
        streamRollback);
    if (rollback) {
      // Rollback не меняет поколение станции: активный PublicFeed должен
      // продолжать принимать последующие снимки. Инвалидируем только
      // in-flight admin-control запросы, начатые до rollback.
      mountedControlRequest.current += 1;
      controlRef.current = null;
      setControlState({ slug: forSlug, control: null });
      if (incomingTime !== null) {
        rollbackBarrierRef.current = {
          timeMs: incomingTime,
          revision: parsed.station.revision,
          legacyCeiling:
            previousRevision > parsed.station.revision ? previousRevision : null,
        };
      }
    } else {
      const barrier = rollbackBarrierRef.current;
      if (barrier && barrier.timeMs === null && parsed.station.revision > barrier.revision) {
        rollbackBarrierRef.current = null;
      }
    }
    snapshotSeqRef.current += 1;
    revisionRef.current = parsed.station.revision;
    serverTimeRef.current = parsed.serverTime;
    const stationOrigins = parsed.station.publicOrigins.map((item) => item.origin);
    stationOriginsRef.current = stationOrigins;
    if (parsed.station.publicOrigins.length) {
      updateOriginPoolFromPayload(parsed.station.publicOrigins);
      const entry = parsed.station.publicOrigins.find((item) => item.origin === window.location.origin);
      setReserveEntry((previous) => previous ?? (entry && !entry.primary ? entry.origin : ''));
    }
    if (parsed.track) {
      parsed.track.coverUrl = remapPublicCoverUrl(
        parsed.track.coverUrl,
        parsed.station.baseUrl,
        parsed.station.publicOrigins,
        source || window.location.origin,
      );
    }
    parsed.station.slug = parsed.station.slug || forSlug;
    setSnapshot({ slug: forSlug, now: parsed });
    patchStatus(forSlug, { error: null, loading: false, notFound: false, feed: 'live' });
    return true;
  }, [patchStatus]);
  const applySnapshotRef = useRef(applySnapshot);
  applySnapshotRef.current = applySnapshot;

  useEffect(() => {
    if (!slug || stationForbidden || stationNotFound || waitingPublicDetail) return;
    const forSlug = slug;
    const generation = generationRef.current;
    const feed = new PublicFeed({
      candidates: () => requestCandidates(),
      load: (origin, signal) =>
        api.public.nowPlaying(forSlug, origin || window.location.origin, signal),
      accept: (parsed, origin) => {
        if (generation !== generationRef.current) return false;
        return applySnapshotRef.current(parsed, origin, forSlug);
      },
      onOrigin: (origin) => {
        if (activeSlugRef.current !== forSlug) return;
        noteMetadataOrigin(origin);
      },
      onError: (caught) => {
        if (disposed.current || activeSlugRef.current !== forSlug) return;
        const notFound = caught instanceof ApiError && (
          caught.status === 404 || caught.status === 410 || caught.code === 'station_not_found'
        );
        if (notFound) {
          markTerminal(forSlug, 'not_found', 'Станция удалена или недоступна');
          return;
        }
        patchStatus(forSlug, {
          error: errorMessage(caught),
          loading: false,
          notFound: false,
        });
      },
    });
    feedRef.current = feed;
    void feed.request();
    const onOnline = () => {
      if (activeSlugRef.current === forSlug) feed.request();
    };
    window.addEventListener('online', onOnline);
    const onVisibility = () => {
      if (document.visibilityState === 'visible' && activeSlugRef.current === forSlug) void feed.request();
    };
    document.addEventListener('visibilitychange', onVisibility);
    return () => {
      window.removeEventListener('online', onOnline);
      document.removeEventListener('visibilitychange', onVisibility);
      feed.dispose();
      if (feedRef.current === feed) feedRef.current = null;
    };
  }, [slug, stationForbidden, stationNotFound, waitingPublicDetail, patchStatus, requestCandidates, noteMetadataOrigin, markTerminal]);

  const loadOnce = useCallback((): Promise<void> => {
    return feedRef.current?.request() ?? Promise.resolve();
  }, []);

  // SSE для same-origin; при переходе на резервный origin — polling.
  useEffect(() => {
    if (!slug || stationForbidden || stationNotFound || waitingPublicDetail) return;
    const forSlug = slug;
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
      if (pollTimer !== null || activeSlugRef.current !== forSlug) return;
      pollTimer = window.setInterval(() => {
        if (activeSlugRef.current === forSlug) void loadOnce();
      }, 6000);
    };

    const connect = () => {
      if (activeSlugRef.current !== forSlug) return;
      if (
        publicOriginRef.current ||
        (lastWorkingOriginRef.current && lastWorkingOriginRef.current !== window.location.origin)
      ) {
        patchStatus(forSlug, { feed: 'polling' });
        startPolling();
        return;
      }
      let next: EventSource;
      try {
        next = new EventSource(api.public.eventsUrl(forSlug));
      } catch {
        patchStatus(forSlug, { feed: 'polling' });
        startPolling();
        return;
      }
      source = next;
      next.onopen = () => {
        if (activeSlugRef.current !== forSlug || source !== next) return;
        attempts = 0;
        patchStatus(forSlug, { feed: 'live' });
        stopPolling();
      };
      next.onmessage = (event) => {
        if (!event.data || activeSlugRef.current !== forSlug || source !== next) return;
        try {
          const parsed = normalizeNowPlaying(JSON.parse(event.data) as unknown);
          if (applySnapshotRef.current(parsed, '', forSlug, { stream: true })) {
            noteMetadataOrigin('');
            patchStatus(forSlug, { feed: 'live' });
            stopPolling();
          }
        } catch {
          /* служебный комментарий или неполный кадр */
        }
      };
      next.onerror = () => {
        if (source !== next) return;
        next.close();
        if (source === next) source = null;
        if (activeSlugRef.current !== forSlug) return;
        attempts += 1;
        patchStatus(forSlug, { feed: 'polling' });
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

    return () => {
      if (source) source.close();
      stopPolling();
      if (reconnectTimer !== null) window.clearTimeout(reconnectTimer);
    };
  }, [slug, publicOrigin, lastWorkingOrigin, stationForbidden, stationNotFound, waitingPublicDetail, loadOnce, patchStatus, noteMetadataOrigin]);

  // Детальная карточка нужна для прямой ссылки на скрытую/неизвестную станцию.
  useEffect(() => {
    if (!slug || !needsPublicDetail) return;
    const forSlug = slug;
    let cancelled = false;
    let active: AbortController | null = null;
    let retryTimer: number | null = null;
    let backoffIndex = 0;
    let sequence = 0;

    const run = async (): Promise<void> => {
      if (cancelled) return;
      if (retryTimer !== null) {
        window.clearTimeout(retryTimer);
        retryTimer = null;
      }
      const requestId = ++sequence;
      active?.abort();
      const controller = new AbortController();
      active = controller;
      try {
        const detail = await loadPublicWithFallback(
          requestCandidates(),
          controller.signal,
          {
            load: (origin, signal) =>
              api.public.station(forSlug, origin || window.location.origin, signal),
            onOrigin: (origin) => {
              if (!cancelled && requestId === sequence) {
                detailOriginRef.current = normalizePublicOrigin(origin || window.location.origin) ?? '';
                noteMetadataOrigin(origin);
              }
            },
          },
        );
        if (cancelled || controller.signal.aborted || requestId !== sequence) return;
        if (activeSlugRef.current !== forSlug) return;
        if (detail.publicOrigins?.length) {
          stationOriginsRef.current = detail.publicOrigins.map((item) => item.origin);
          updateOriginPoolFromPayload(detail.publicOrigins);
        } else if (detail.originRoles) {
          updateOriginPoolFromPayload(detail.originRoles);
        }
        patchStatus(forSlug, { detail, detailResolved: true });
        backoffIndex = 0;
      } catch (caught) {
        if (cancelled || controller.signal.aborted || requestId !== sequence) return;
        if (caught instanceof DOMException && caught.name === 'AbortError') return;
        if (activeSlugRef.current !== forSlug) return;
        if (caught instanceof ApiError && (caught.status === 404 || caught.status === 410 || caught.code === 'station_not_found')) {
          markTerminal(forSlug, 'not_found', 'Радиостанция не найдена');
          return;
        }
        // Сетевой сбой: не блокируем now-playing и повторяем с backoff.
        patchStatus(forSlug, { detailResolved: true });
        const delay = PUBLIC_FEED_BACKOFF_MS[
          Math.min(backoffIndex, PUBLIC_FEED_BACKOFF_MS.length - 1)
        ] ?? 30_000;
        backoffIndex += 1;
        retryTimer = window.setTimeout(() => {
          retryTimer = null;
          if (!cancelled && activeSlugRef.current === forSlug) void run();
        }, delay);
      }
    };
    void run();
    return () => {
      cancelled = true;
      active?.abort();
      if (retryTimer !== null) window.clearTimeout(retryTimer);
    };
  }, [slug, needsPublicDetail, patchStatus, requestCandidates, noteMetadataOrigin, markTerminal, detailToken]);

  // Основной адрес можно восстановить, даже если текущие метаданные идут с
  // резерва: лёгкая одиночная проверка без перезапуска локального аудиопотока.
  const roleStation = currentNow?.station ?? detailInfo ?? catalogInfo ?? authInfo ?? null;
  const primaryOrigin = mode === 'public' && slug ? serverPrimaryOrigin(roleStation, originPool) : null;
  const metadataRole = metadataOrigin
    ? resolveOriginRole(metadataOrigin, roleStation, originPool)
    : null;
  const workingRole = resolveOriginRole(lastWorkingOrigin, roleStation, originPool);
  const shouldRecheckPrimary = Boolean(
    mode === 'public' &&
    slug &&
    primaryOrigin &&
    !stationForbidden &&
    !stationNotFound &&
    !waitingPublicDetail &&
    (metadataRole === 'reserve' || workingRole === 'reserve'),
  );

  useEffect(() => {
    if (!shouldRecheckPrimary || !slug || !primaryOrigin) return;
    const forSlug = slug;
    const primary = primaryOrigin;
    let cancelled = false;
    let timer: number | null = null;
    let active: AbortController | null = null;
    let inFlight = false;
    let backoffIndex = 0;

    const nextDelay = () => PUBLIC_ORIGIN_RECHECK_MS[
      Math.min(backoffIndex, PUBLIC_ORIGIN_RECHECK_MS.length - 1)
    ] ?? 5000;

    const schedule = (delay: number) => {
      if (cancelled) return;
      if (timer !== null) window.clearTimeout(timer);
      timer = window.setTimeout(() => {
        timer = null;
        void attempt();
      }, delay);
    };

    const attempt = async (): Promise<void> => {
      if (cancelled || inFlight) return;
      if (activeSlugRef.current !== forSlug) return;
      if (typeof document !== 'undefined' && document.visibilityState === 'hidden') {
        backoffIndex += 1;
        schedule(nextDelay());
        return;
      }
      inFlight = true;
      const controller = new AbortController();
      active = controller;
      const timeoutTimer = window.setTimeout(() => controller.abort(), PUBLIC_API_TIMEOUT_MS);
      try {
        const originArg = primary === window.location.origin ? '' : primary;
        const snapshot = await api.public.nowPlaying(forSlug, originArg, controller.signal);
        if (
          cancelled ||
          controller.signal.aborted ||
          activeSlugRef.current !== forSlug
        ) {
          return;
        }
        const accepted = applySnapshotRef.current(snapshot, primary, forSlug);
        if (accepted) {
          noteMetadataOrigin(primary);
          if (catalogOriginRef.current && catalogOriginRef.current !== primary) {
            setCatalogToken((value) => value + 1);
          }
          if (detailOriginRef.current && detailOriginRef.current !== primary) {
            setDetailToken((value) => value + 1);
          }
          return;
        }
        backoffIndex += 1;
        schedule(nextDelay());
      } catch {
        if (cancelled) return;
        backoffIndex += 1;
        schedule(nextDelay());
      } finally {
        window.clearTimeout(timeoutTimer);
        if (active === controller) active = null;
        inFlight = false;
      }
    };

    const onOnline = () => {
      if (cancelled || inFlight) return;
      if (timer !== null) {
        window.clearTimeout(timer);
        timer = null;
      }
      backoffIndex = 0;
      void attempt();
    };

    schedule(nextDelay());
    window.addEventListener('online', onOnline);
    return () => {
      cancelled = true;
      window.removeEventListener('online', onOnline);
      active?.abort();
      if (timer !== null) window.clearTimeout(timer);
    };
  }, [
    shouldRecheckPrimary,
    slug,
    primaryOrigin,
    noteMetadataOrigin,
  ]);

  // Отзыв доступа или удаление станции: закрыть подписки и очистить данные.
  useEffect(() => {
    const onForbidden = (event: Event) => {
      const detail = (event as CustomEvent<{ slug?: string }>).detail;
      if (!detail?.slug || detail.slug !== activeSlugRef.current) return;
      markTerminal(detail.slug, 'forbidden', 'Доступ к станции отозван');
    };
    const onRemoved = (event: Event) => {
      const detail = (event as CustomEvent<{ slug?: string }>).detail;
      if (!detail?.slug || detail.slug !== activeSlugRef.current) return;
      markTerminal(detail.slug, 'not_found', 'Станция удалена или недоступна');
    };
    window.addEventListener(STATION_FORBIDDEN_EVENT, onForbidden);
    window.addEventListener(STATION_REMOVED_EVENT, onRemoved);
    return () => {
      window.removeEventListener(STATION_FORBIDDEN_EVENT, onForbidden);
      window.removeEventListener(STATION_REMOVED_EVENT, onRemoved);
    };
  }, [markTerminal]);

  const reloadControl = useCallback(async () => {
    if (authState !== 'authenticated') return;
    if (modeRef.current !== 'admin-station' && modeRef.current !== 'admin-global') return;
    const forSlug = activeSlugRef.current;
    if (!forSlug) return;
    const requestId = ++mountedControlRequest.current;
    const requestGeneration = generationRef.current;
    const snapshotSeq = snapshotSeqRef.current;
    try {
      const next = await api.admin.station.state();
      if (disposed.current || requestId !== mountedControlRequest.current) return;
      if (requestGeneration !== generationRef.current) return;
      if (activeSlugRef.current !== forSlug) return;
      // Более свежий публичный снимок мог изменить поколение данных, пока
      // запрос был в полёте. Тогда принимаем только совпавшую с ним ревизию.
      if (snapshotSeq !== snapshotSeqRef.current && next.revision !== revisionRef.current) return;
      // Последний запрос состояния — источник истины, в том числе после
      // восстановления/rollback с меньшим поколением state_revision.
      const previousRevision = revisionRef.current;
      const nextTimeMs = serverTimeMs(next.serverTime ?? null);
      const previousTimeMs = serverTimeMs(serverTimeRef.current);
      revisionRef.current = next.revision;
      if (next.revision < previousRevision) {
        // Публичный снимок с прежней большей ревизией уже неактуален:
        // не даём effectiveControl поднять ревизию обратно до rollback-ответа.
        snapshotSeqRef.current += 1;
        setSnapshot({ slug: forSlug, now: null });
        const legacyCeiling = previousRevision > next.revision ? previousRevision : null;
        if (nextTimeMs !== null) {
          const barrierTime =
            previousTimeMs !== null ? Math.max(previousTimeMs, nextTimeMs) : nextTimeMs;
          rollbackBarrierRef.current = {
            timeMs: barrierTime,
            revision: next.revision,
            legacyCeiling,
          };
          // serverTimeRef только растёт: более старые публичные снимки не
          // должны пройти после rollback из control-ответа.
          if (previousTimeMs === null || nextTimeMs >= previousTimeMs) {
            serverTimeRef.current = next.serverTime ?? null;
          }
        } else {
          // Legacy/mock без server_time: запрещаем pre-rollback снимки с
          // ревизией из старого поколения до первого нового публичного снимка.
          rollbackBarrierRef.current = {
            timeMs: null,
            revision: next.revision,
            legacyCeiling,
          };
        }
      }
      controlRef.current = next;
      setControlState({ slug: forSlug, control: next });
      setControlErrorState({ slug: forSlug, error: null });
    } catch (caught) {
      if (disposed.current || requestId !== mountedControlRequest.current) return;
      if (requestGeneration !== generationRef.current) return;
      if (activeSlugRef.current !== forSlug) return;
      if (caught instanceof ApiError && (caught.status === 404 || caught.status === 410 || caught.code === 'station_not_found')) {
        markTerminal(forSlug, 'not_found', 'Станция удалена или недоступна');
        return;
      }
      if (caught instanceof ApiError && caught.status === 403) {
        markTerminal(forSlug, 'forbidden', 'Доступ к станции отозван');
        return;
      }
      setControlErrorState({ slug: forSlug, error: errorMessage(caught) });
    }
  }, [authState, markTerminal]);

  useEffect(() => {
    if (authState === 'authenticated' && (mode === 'admin-station' || mode === 'admin-global') && slug && !stationForbidden && !stationNotFound) {
      void reloadControl();
    }
  }, [authState, mode, slug, reloadControl, stationForbidden, stationNotFound]);

  const stationRevision = currentNow?.station.revision ?? 0;
  useEffect(() => {
    if (authState !== 'authenticated') return;
    if (mode !== 'admin-station' && mode !== 'admin-global') return;
    if (!slug || stationForbidden || stationNotFound) return;
    if (controlRef.current && controlRef.current.revision >= stationRevision) return;
    void reloadControl();
  }, [authState, mode, slug, stationRevision, reloadControl, stationForbidden, stationNotFound]);

  useEffect(() => {
    if (authState !== 'authenticated') return;
    if (mode !== 'admin-station' && mode !== 'admin-global') return;
    if (!slug || stationForbidden || stationNotFound) return;
    const timer = window.setInterval(() => void reloadControl(), 15000);
    return () => window.clearInterval(timer);
  }, [authState, mode, slug, reloadControl, stationForbidden, stationNotFound]);

  const reload = useCallback(() => {
    void loadOnce();
    void reloadControl();
  }, [loadOnce, reloadControl]);
  const reloadControlValue = useCallback(() => {
    void reloadControl();
  }, [reloadControl]);

  useDataChanged(() => {
    if (activeSlugRef.current) {
      void loadOnce();
      void reloadControl();
    }
  });

  const reloadCatalog = useCallback(() => {
    setCatalogToken((value) => value + 1);
  }, []);

  const loading = slug !== null
    ? statusCurrent.loading && currentNow === null
    : mode === 'public' && pathname === '/' && catalogLoading && catalog.length === 0;

  const value = useMemo<LiveContextValue>(
    () => ({
      mode,
      stationSlug: slug,
      stationKey,
      stationInfo,
      catalog,
      catalogLoading,
      catalogError,
      reloadCatalog,
      reserveEntry,
      audioOrigin,
      metadataOrigin,
      lastWorkingOrigin,
      setPlaybackOrigin,
      originPool,
      noteMetadataOrigin,
      publicOrigin,
      now: currentNow,
      control,
      loading,
      error: statusCurrent.error,
      controlError,
      feed: statusCurrent.feed,
      notFound: statusCurrent.notFound,
      stationForbidden,
      revision: Math.max(revisionRef.current, currentNow?.station.revision ?? 0),
      queueRevision: currentNow?.queueRevision ?? null,
      historyRevision: currentNow?.historyRevision ?? null,
      reload,
      reloadControl: reloadControlValue,
    }),
    [
      mode,
      slug,
      stationKey,
      stationInfo,
      catalog,
      catalogLoading,
      catalogError,
      reloadCatalog,
      reserveEntry,
      audioOrigin,
      metadataOrigin,
      lastWorkingOrigin,
      setPlaybackOrigin,
      originPool,
      noteMetadataOrigin,
      publicOrigin,
      currentNow,
      control,
      loading,
      statusCurrent.error,
      controlError,
      statusCurrent.feed,
      statusCurrent.notFound,
      stationForbidden,
      reload,
      reloadControlValue,
    ],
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
      maintenance: publicState.maintenance,
      maintenanceState: publicState.maintenanceState,
      maintenanceSince: publicState.maintenanceSince,
      maintenanceReason: publicState.maintenanceReason,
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
    maintenance: now.station.maintenance,
    maintenanceState: now.station.maintenanceState,
    maintenanceSince: now.station.maintenanceSince,
    maintenanceReason: now.station.maintenanceReason,
  };
}
