import { useCallback } from 'react';
import { useNavigate } from 'react-router-dom';
import type { StationSummary } from './types';
import { useAuth, LAST_ADMIN_STATION_KEY } from './auth';
import { useLive } from './live';
import { useToast } from '../components/Toasts';
import { stationUrl } from './routes';
import {
  activateCreatedStationOnboarding,
  clearAccountAutoOpen,
  getAccountOnboarding,
  isLatestStationCreateAttempt,
} from './onboarding';

export interface StationCreateMeta {
  attemptId?: number;
}

/**
 * Единый обработчик завершения создания станции для всех точек входа
 * (переключатель, «Все станции», настройки, owner/admin). После
 * подтверждённого сервером создания выбирает именно созданную станцию по её
 * id/slug и ведёт в её медиатеку с однократным штатным `?upload=1`.
 */
export function useStationCreationFlow(): {
  onCreated: (station: StationSummary, meta?: StationCreateMeta) => void;
  onOpenCreatedInNewTab: (station: StationSummary) => void;
} {
  const navigate = useNavigate();
  const auth = useAuth();
  const live = useLive();
  const toast = useToast();

  const onCreated = useCallback(
    (station: StationSummary, meta?: StationCreateMeta) => {
      if (meta?.attemptId !== undefined && !isLatestStationCreateAttempt(meta.attemptId)) {
        // Поздний ответ старого запроса не переключает текущую станцию.
        void auth.refreshStations();
        return;
      }
      const accountId = auth.user?.id ?? null;
      const account = getAccountOnboarding(accountId);
      const skippedGuided = account?.status === 'skipped';
      if (accountId) {
        clearAccountAutoOpen(accountId);
        const canActivate =
          account?.status === 'active' &&
          (auth.user?.role !== 'owner' || account.resumed === true);
        if (canActivate) {
          activateCreatedStationOnboarding(accountId, station.id);
        }
      }
      toast.notify('success', 'Радио создано');
      void auth.refreshStations();
      try {
        window.sessionStorage.setItem(LAST_ADMIN_STATION_KEY, station.slug);
      } catch {
        /* приватный режим */
      }
      const target = skippedGuided
        ? stationUrl(station.slug)
        : stationUrl(station.slug, '/library?upload=1');
      if (live.stationSlug && live.stationSlug !== station.slug) {
        // LiveProvider сам переключится по новому URL; старый reload не нужен.
      }
      navigate(target, { replace: true });
    },
    [auth, live.stationSlug, navigate, toast],
  );

  const onOpenCreatedInNewTab = useCallback((station: StationSummary) => {
    window.open(stationUrl(station.slug, '/library'), '_blank', 'noopener,noreferrer');
  }, []);

  return { onCreated, onOpenCreatedInNewTab };
}
