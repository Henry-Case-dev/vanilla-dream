import { createContext, useCallback, useContext, useMemo, useRef } from 'react';
import type { ReactNode } from 'react';
import { useNavigate } from 'react-router-dom';
import { api, errorMessage } from './api';
import { LAST_ADMIN_STATION_KEY, useAuth } from './auth';
import { useToast } from '../components/Toasts';
import { clearStationOnboardingState } from './onboarding';
import {
  beginStationDeleting,
  endStationDeleting,
  getStationDeletionPin,
  updateStationDeletionPin,
} from './station-deletion-state';

export interface StationDeletionRequest {
  slug: string;
  confirmName: string;
  stationId?: string | null;
  revision?: number | null;
}

interface StationDeletionContextValue {
  /**
   * Удаляет станцию и при подтверждённом успехе централизованно завершает
   * сценарий: очищает onboarding/session, обновляет список станций, показывает
   * уведомление и переходит на `/admin/all-stations`. Ошибка пробрасывается
   * вызывающему диалогу без очистки и навигации; pin контекста диалога
   * удерживает страницу смонтированной, пока пользователь видит ошибку/повтор.
   */
  removeStation: (request: StationDeletionRequest) => Promise<void>;
}

const StationDeletionContext = createContext<StationDeletionContextValue | null>(null);

export function StationDeletionProvider({ children }: { children: ReactNode }) {
  const navigate = useNavigate();
  const auth = useAuth();
  const toast = useToast();
  const authRef = useRef(auth);
  authRef.current = auth;
  const navigateRef = useRef(navigate);
  navigateRef.current = navigate;
  const toastRef = useRef(toast);
  toastRef.current = toast;

  const removeStation = useCallback(async (request: StationDeletionRequest) => {
    const { slug, confirmName, stationId, revision } = request;
    const currentAuth = authRef.current;
    const pinned = getStationDeletionPin(slug);
    const knownStation =
      currentAuth.stations.find(
        (station) =>
          station.slug === slug || (Boolean(stationId) && station.id === stationId),
      ) ?? null;
    const knownId = stationId ?? knownStation?.id ?? pinned?.stationId ?? null;
    const knownName = pinned?.name ?? knownStation?.name ?? null;
    beginStationDeleting(slug);
    updateStationDeletionPin(slug, {
      phase: 'deleting',
      error: null,
      stationId: knownId,
      name: knownName,
    });
    let deletedId: string | null = knownId;
    try {
      let result: Awaited<ReturnType<typeof api.stations.remove>>;
      try {
        result = await api.stations.remove(slug, confirmName, {
          stationId,
          revision,
        });
      } catch (caught) {
        updateStationDeletionPin(slug, {
          phase: 'error',
          error: errorMessage(caught),
        });
        // Не блокируем сброс busy/показ ошибки фоновым обновлением списка:
        // при зависшем/оборванном соединении GET списка тоже может не ответить.
        // Pin контекста диалога удерживает страницу до исхода сценария.
        void authRef.current.refreshStations();
        throw caught;
      }
      deletedId = result.stationId ?? deletedId ?? knownStation?.id ?? null;
      const resolvedId =
        deletedId ??
        authRef.current.stations.find(
          (station) => station.slug === slug || (Boolean(stationId) && station.id === stationId),
        )?.id ??
        getStationDeletionPin(slug)?.stationId ??
        null;
      if (resolvedId) clearStationOnboardingState(resolvedId);
      try {
        const stored = window.sessionStorage.getItem(LAST_ADMIN_STATION_KEY);
        if (stored === slug) window.sessionStorage.removeItem(LAST_ADMIN_STATION_KEY);
      } catch {
        /* приватный режим */
      }
      authRef.current.forgetStation(slug, resolvedId);
      toastRef.current.notify('success', 'Радио удалено');
      await authRef.current.refreshStations();
      navigateRef.current('/admin/all-stations', { replace: true });
    } finally {
      endStationDeleting(slug);
    }
  }, []);

  const value = useMemo<StationDeletionContextValue>(
    () => ({ removeStation }),
    [removeStation],
  );

  return (
    <StationDeletionContext.Provider value={value}>
      {children}
    </StationDeletionContext.Provider>
  );
}

export function useStationDeletion(): StationDeletionContextValue {
  const context = useContext(StationDeletionContext);
  if (!context) throw new Error('StationDeletionProvider отсутствует в дереве компонентов');
  return context;
}
