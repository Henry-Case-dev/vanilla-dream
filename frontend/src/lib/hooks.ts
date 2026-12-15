import { useCallback, useEffect, useRef, useState } from 'react';
import { errorMessage } from './api';

export interface Resource<T> {
  data: T | null;
  error: string | null;
  loading: boolean;
  reload: (silent?: boolean) => Promise<void>;
}

/** Ответ не пришёл за отведённое время: показываем ошибку, не блокируя экран. */
export const RESOURCE_TIMEOUT_MESSAGE = 'Сервер не ответил вовремя';

/**
 * Загрузка данных с ручным обновлением и опциональным экономным опросом.
 * При изменении deps запрос выполняется заново, устаревшие ответы отбрасываются.
 * `timeoutMs` ограничивает одну попытку, чтобы зависший origin не оставлял
 * раздел в вечной загрузке; `retryMs` повторяет неудачную попытку, чтобы
 * раздел сам восстановился после возврата связи.
 */
export function useResource<T>(
  loader: (signal: AbortSignal) => Promise<T>,
  deps: unknown[] = [],
  options: {
    pollMs?: number;
    timeoutMs?: number;
    retryMs?: number;
    retryBackoff?: readonly number[];
  } = {},
): Resource<T> {
  const loaderRef = useRef(loader);
  loaderRef.current = loader;
  const timeoutRef = useRef(options.timeoutMs);
  timeoutRef.current = options.timeoutMs;
  const retryRef = useRef(options.retryMs);
  retryRef.current = options.retryMs;
  const retryBackoffRef = useRef(options.retryBackoff);
  retryBackoffRef.current = options.retryBackoff;
  const retryAttempt = useRef(0);

  const [data, setData] = useState<T | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const requestId = useRef(0);
  const active = useRef<AbortController | null>(null);
  const retryTimer = useRef<number | null>(null);
  const mounted = useRef(true);
  const runRef = useRef<((silent?: boolean) => Promise<void>) | null>(null);

  const clearRetry = () => {
    if (retryTimer.current !== null) {
      window.clearTimeout(retryTimer.current);
      retryTimer.current = null;
    }
  };

  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
      active.current?.abort();
      clearRetry();
    };
  }, []);

  // eslint-disable-next-line react-hooks/exhaustive-deps
  const run = useCallback(async (silent = false) => {
    const id = ++requestId.current;
    clearRetry();
    if (!silent) {
      retryAttempt.current = 0;
      setLoading(true);
    }
    let timedOut = false;
    let timer: number | null = null;
    try {
      active.current?.abort();
      const controller = new AbortController();
      active.current = controller;
      const timeout = timeoutRef.current;
      if (timeout && timeout > 0) {
        timer = window.setTimeout(() => {
          timedOut = true;
          controller.abort();
        }, timeout);
      }
      const result = await loaderRef.current(controller.signal);
      if (id !== requestId.current || !mounted.current) return;
      retryAttempt.current = 0;
      setData(result);
      setError(null);
    } catch (caught) {
      if (id !== requestId.current || !mounted.current) return;
      setError(timedOut ? RESOURCE_TIMEOUT_MESSAGE : errorMessage(caught));
      const backoff = retryBackoffRef.current;
      let retry = retryRef.current;
      if (backoff && backoff.length > 0) {
        retry = backoff[Math.min(retryAttempt.current, backoff.length - 1)];
        retryAttempt.current += 1;
      }
      if (retry && retry > 0) {
        retryTimer.current = window.setTimeout(() => {
          retryTimer.current = null;
          void runRef.current?.(true);
        }, retry);
      }
    } finally {
      if (timer !== null) window.clearTimeout(timer);
      if (id === requestId.current && mounted.current) setLoading(false);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, deps);
  runRef.current = run;

  useEffect(() => {
    void run();
  }, [run]);

  useEffect(() => {
    if (!options.pollMs) return;
    const timer = window.setInterval(() => {
      void run(true);
    }, options.pollMs);
    return () => window.clearInterval(timer);
  }, [run, options.pollMs]);

  return { data, error, loading, reload: run };
}

/** Значение с задержкой (для поиска). */
export function useDebounced<T>(value: T, delay = 350): T {
  const [debounced, setDebounced] = useState(value);
  useEffect(() => {
    const timer = window.setTimeout(() => setDebounced(value), delay);
    return () => window.clearTimeout(timer);
  }, [value, delay]);
  return debounced;
}

/** Тик для живых часов и индикаторов. */
export function useTick(intervalMs = 15000): number {
  const [tick, setTick] = useState(0);
  useEffect(() => {
    const timer = window.setInterval(() => setTick((value) => value + 1), intervalMs);
    return () => window.clearInterval(timer);
  }, [intervalMs]);
  return tick;
}


/** Отслеживание медиазапроса для условного рендера единственного элемента. */
export function useMediaQuery(query: string): boolean {
  const [matches, setMatches] = useState(() => {
    try {
      return window.matchMedia(query).matches;
    } catch {
      return false;
    }
  });
  useEffect(() => {
    let media: MediaQueryList;
    try {
      media = window.matchMedia(query);
    } catch {
      return;
    }
    const onChange = () => setMatches(media.matches);
    onChange();
    if (typeof media.addEventListener === 'function') {
      media.addEventListener('change', onChange);
      return () => media.removeEventListener('change', onChange);
    }
    media.addListener(onChange);
    return () => media.removeListener(onChange);
  }, [query]);
  return matches;
}
