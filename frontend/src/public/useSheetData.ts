import { useCallback, useEffect, useRef, useState } from 'react';
import { api, errorMessage } from '../lib/api';
import { feedCandidates, loadPublicWithFallback } from '../lib/live';
import { platformAllowedOrigins } from '../lib/origins';
import type { FeedState } from '../lib/live';
import type { HistoryEntry, NowStation, PublicQueue } from '../lib/types';

interface QueueState {
  slug: string | null;
  data: PublicQueue | null;
  error: string | null;
  loading: boolean;
  refreshing: boolean;
}

interface HistoryState {
  slug: string | null;
  items: HistoryEntry[];
  error: string | null;
  loading: boolean;
  refreshing: boolean;
  loadedLimit: number;
}

export function usePublicQueue({
  slug,
  active,
  station,
  stationStopped,
  publicOrigin,
  workingOrigin,
  onOrigin,
  queueRevision,
  feed,
}: {
  slug: string;
  active: boolean;
  station: NowStation | null;
  stationStopped: boolean;
  publicOrigin: string;
  workingOrigin: string;
  onOrigin?: (origin: string) => void;
  queueRevision: number | null;
  feed: FeedState;
}) {
  const [state, setState] = useState<QueueState>({
    slug: null,
    data: null,
    error: null,
    loading: false,
    refreshing: false,
  });
  const requestIdRef = useRef(0);
  const abortRef = useRef<AbortController | null>(null);
  const stateSlug = state.slug === slug ? state.data : null;
  const originsKey = station?.publicOrigins.map((item) => item.origin).join('|') ?? '';
  const stationReady = Boolean(station);
  const originsRef = useRef(station?.publicOrigins ?? []);
  originsRef.current = station?.publicOrigins ?? [];
  const publicOriginRef = useRef(publicOrigin);
  publicOriginRef.current = publicOrigin;
  const workingOriginRef = useRef(workingOrigin);
  workingOriginRef.current = workingOrigin;
  const onOriginRef = useRef(onOrigin);
  onOriginRef.current = onOrigin;

  const load = useCallback(
    async (silent = false) => {
      if (!slug) return;
      const requestId = ++requestIdRef.current;
      abortRef.current?.abort();
      const controller = new AbortController();
      abortRef.current = controller;
      setState((previous) => {
        const sameSlug = previous.slug === slug;
        return {
          slug,
          data: sameSlug ? previous.data : null,
          error: sameSlug ? previous.error : null,
          loading: !silent && !(sameSlug && previous.data),
          refreshing: silent || Boolean(sameSlug && previous.data),
        };
      });
      try {
        const workingArg =
          workingOriginRef.current && workingOriginRef.current !== window.location.origin
            ? workingOriginRef.current
            : '';
        const candidates = feedCandidates(
          publicOriginRef.current || workingArg,
          platformAllowedOrigins(originsRef.current.map((item) => item.origin)),
          window.location.origin,
        );
        const data = await loadPublicWithFallback(candidates, controller.signal, {
          load: (origin, signal) =>
            api.public.queue(slug, origin || window.location.origin, signal),
          onOrigin: (origin) => onOriginRef.current?.(origin),
        });
        if (controller.signal.aborted || requestId !== requestIdRef.current) return;
        setState({
          slug,
          data,
          error: null,
          loading: false,
          refreshing: false,
        });
      } catch (caught) {
        if (controller.signal.aborted || requestId !== requestIdRef.current) return;
        const aborted =
          caught instanceof DOMException
            ? caught.name === 'AbortError'
            : caught instanceof Error && caught.name === 'AbortError';
        if (aborted) return;
        setState((previous) => ({
          slug,
          data: previous.slug === slug ? previous.data : null,
          error: errorMessage(caught),
          loading: false,
          refreshing: false,
        }));
      } finally {
        if (abortRef.current === controller) abortRef.current = null;
      }
    },
    [slug],
  );

  // Смена станции сбрасывает данные и отменяет старый запрос.
  useEffect(() => {
    abortRef.current?.abort();
    abortRef.current = null;
    requestIdRef.current += 1;
    setState({ slug, data: null, error: null, loading: false, refreshing: false });
  }, [slug]);

  // Загрузка только когда открыт раздел «Очередь» и шторка не свёрнута.
  useEffect(() => {
    if (!active || !slug || !stationReady || stationStopped) {
      abortRef.current?.abort();
      requestIdRef.current += 1;
      setState((previous) => ({ ...previous, loading: false, refreshing: false }));
      return;
    }
    void load(false);
    return () => {
      abortRef.current?.abort();
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [active, slug, queueRevision, stationReady, stationStopped, originsKey, publicOrigin, workingOrigin, load]);

  // При обрыве live-подписки или ошибке очереди — ограниченный polling с origin fallback.
  useEffect(() => {
    if (!active || !slug || !stationReady || stationStopped) return;
    if (feed !== 'polling' && !state.error) return;
    const delay = state.error ? 8000 : 12000;
    const timer = window.setTimeout(() => {
      if (document.visibilityState === 'hidden') return;
      void load(true);
    }, delay);
    return () => window.clearTimeout(timer);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [active, slug, stationReady, stationStopped, feed, state.error, state.data?.queueRevision, load]);

  return {
    slug,
    data: stateSlug,
    error: state.error,
    loading: state.loading,
    refreshing: state.refreshing,
    reload: () => load(Boolean(stateSlug)),
  };
}

export function usePublicHistory({
  slug,
  active,
  station,
  publicOrigin,
  workingOrigin,
  onOrigin,
  historyRevision,
}: {
  slug: string;
  active: boolean;
  station: NowStation | null;
  publicOrigin: string;
  workingOrigin: string;
  onOrigin?: (origin: string) => void;
  historyRevision: number | null;
}) {
  const [state, setState] = useState<HistoryState>({
    slug: null,
    items: [],
    error: null,
    loading: false,
    refreshing: false,
    loadedLimit: 0,
  });
  const [limit, setLimit] = useState(6);
  const requestIdRef = useRef(0);
  const abortRef = useRef<AbortController | null>(null);
  const stateSlug = state.slug === slug ? state : null;
  const items = stateSlug?.items ?? [];
  const error = stateSlug?.error ?? null;
  const loading = stateSlug?.loading ?? false;
  const refreshing = stateSlug?.refreshing ?? false;
  const originsKey = station?.publicOrigins.map((item) => item.origin).join('|') ?? '';
  const stationReady = Boolean(station);
  const originsRef = useRef(station?.publicOrigins ?? []);
  originsRef.current = station?.publicOrigins ?? [];
  const publicOriginRef = useRef(publicOrigin);
  publicOriginRef.current = publicOrigin;
  const workingOriginRef = useRef(workingOrigin);
  workingOriginRef.current = workingOrigin;
  const onOriginRef = useRef(onOrigin);
  onOriginRef.current = onOrigin;
  const requestLimit = state.slug === slug ? limit : 6;
  const limitRef = useRef(requestLimit);
  limitRef.current = requestLimit;

  const load = useCallback(
    async (requestedLimit: number, silent = false) => {
      if (!slug) return;
      const requestId = ++requestIdRef.current;
      abortRef.current?.abort();
      const controller = new AbortController();
      abortRef.current = controller;
      setState((previous) => {
        const sameSlug = previous.slug === slug;
        return {
          slug,
          items: sameSlug ? previous.items : [],
          error: sameSlug ? previous.error : null,
          loading: !silent && !(sameSlug && previous.items.length > 0),
          refreshing: silent || Boolean(sameSlug && previous.items.length > 0),
          loadedLimit: sameSlug ? previous.loadedLimit : 0,
        };
      });
      try {
        const workingArg =
          workingOriginRef.current && workingOriginRef.current !== window.location.origin
            ? workingOriginRef.current
            : '';
        const candidates = feedCandidates(
          publicOriginRef.current || workingArg,
          platformAllowedOrigins(originsRef.current.map((item) => item.origin)),
          window.location.origin,
        );
        const nextItems = await loadPublicWithFallback(candidates, controller.signal, {
          load: (origin, signal) =>
            api.public.history(
              slug,
              requestedLimit,
              origin || window.location.origin,
              signal,
            ),
          onOrigin: (origin) => onOriginRef.current?.(origin),
        });
        if (controller.signal.aborted || requestId !== requestIdRef.current) return;
        setState({
          slug,
          items: nextItems,
          error: null,
          loading: false,
          refreshing: false,
          loadedLimit: requestedLimit,
        });
      } catch (caught) {
        if (controller.signal.aborted || requestId !== requestIdRef.current) return;
        const aborted =
          caught instanceof DOMException
            ? caught.name === 'AbortError'
            : caught instanceof Error && caught.name === 'AbortError';
        if (aborted) return;
        setState((previous) => ({
          slug,
          items: previous.slug === slug ? previous.items : [],
          error: errorMessage(caught),
          loading: false,
          refreshing: false,
          loadedLimit: previous.slug === slug ? previous.loadedLimit : 0,
        }));
      } finally {
        if (abortRef.current === controller) abortRef.current = null;
      }
    },
    [slug],
  );

  useEffect(() => {
    abortRef.current?.abort();
    abortRef.current = null;
    requestIdRef.current += 1;
    setLimit(6);
    setState({ slug, items: [], error: null, loading: false, refreshing: false, loadedLimit: 0 });
  }, [slug]);

  useEffect(() => {
    if (!active || !slug || !stationReady) {
      abortRef.current?.abort();
      requestIdRef.current += 1;
      setState((previous) => ({ ...previous, loading: false, refreshing: false }));
      return;
    }
    void load(limitRef.current, Boolean(stateSlug && stateSlug.items.length > 0));
    return () => {
      abortRef.current?.abort();
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [active, slug, historyRevision, requestLimit, stationReady, originsKey, publicOrigin, workingOrigin, load]);

  const loadMore = useCallback(() => {
    if (requestLimit >= 100) return;
    const next = Math.min(100, Math.max(requestLimit + 12, requestLimit * 2));
    setLimit(next);
  }, [requestLimit]);

  const exhausted = Boolean(stateSlug) && stateSlug!.items.length < stateSlug!.loadedLimit && stateSlug!.loadedLimit >= 6;
  const hasMore = Boolean(stateSlug) && !error && stateSlug!.loadedLimit < 100 && stateSlug!.items.length >= stateSlug!.loadedLimit && !exhausted;

  return {
    slug,
    items,
    error,
    loading,
    refreshing,
    loadedLimit: stateSlug?.loadedLimit ?? 0,
    currentLimit: requestLimit,
    hasMore,
    loadMore,
    reload: () => load(limitRef.current, items.length > 0),
  };
}

