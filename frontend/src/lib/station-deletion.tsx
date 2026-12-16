import { createContext, useCallback, useContext, useMemo, useRef } from 'react';
import type { ReactNode } from 'react';
import { useNavigate } from 'react-router-dom';
import { api } from './api';
import { LAST_ADMIN_STATION_KEY, useAuth } from './auth';
import { useToast } from '../components/Toasts';
import { clearStationOnboardingState } from './onboarding';
import { beginStationDeleting, endStationDeleting } from './station-deletion-state';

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
   * вызывающему диалогу без очистки и навигации.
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
    const knownStation =
      currentAuth.stations.find(
        (station) =>
          station.slug === slug || (Boolean(stationId) && station.id === stationId),
      ) ?? null;
    beginStationDeleting(slug);
    let deletedId: string | null = stationId ?? null;
    try {
      const result = await api.stations.remove(slug, confirmName, {
        stationId,
        revision,
      });
      deletedId = result.stationId ?? deletedId ?? knownStation?.id ?? null;
    } catch (caught) {
      // Пока станция ещё в состоянии «удаляется», восстанавливаем список
      // станций сервера: после ошибки станция обычно доступна снова, и
      // SettingsPage/диалог не должны размонтироваться из-за промежуточного
      // списка без неё. Терминальное состояние не включается.
      try {
        await authRef.current.refreshStations();
      } finally {
        endStationDeleting(slug);
      }
      throw caught;
    }

    try {
      const resolvedId =
        deletedId ??
        authRef.current.stations.find(
          (station) => station.slug === slug || (Boolean(stationId) && station.id === stationId),
        )?.id ??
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
