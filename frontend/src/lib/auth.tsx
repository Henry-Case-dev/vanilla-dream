import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState } from 'react';
import type { ReactNode } from 'react';
import { Navigate, useLocation } from 'react-router-dom';
import {
  ApiError,
  STATION_FORBIDDEN_EVENT,
  STATION_REMOVED_EVENT,
  api,
  errorMessage,
  onUnauthorized,
  setCsrfToken,
} from './api';
import type { AuthStation, AuthUser, MeResult } from './types';
import { clearAccountAutoOpen, primeAccountOnboarding } from './onboarding';

type AuthState = 'loading' | 'authenticated' | 'guest';

export const LAST_ADMIN_STATION_KEY = 'vd.admin.station';

interface AuthContextValue {
  state: AuthState;
  bootError: string | null;
  user: AuthUser | null;
  stations: AuthStation[];
  stationsLoading: boolean;
  isOwner: boolean;
  canCreate: boolean;
  login: (username: string, password: string) => Promise<void>;
  logout: () => Promise<void>;
  refresh: () => Promise<MeResult | null>;
  refreshStations: () => Promise<void>;
  forgetStation: (slug: string, stationId?: string | null) => void;
}

const AuthContext = createContext<AuthContextValue | null>(null);

export function AuthProvider({ children }: { children: ReactNode }) {
  const [state, setState] = useState<AuthState>('loading');
  const [bootError, setBootError] = useState<string | null>(null);
  const [user, setUser] = useState<AuthUser | null>(null);
  const [stations, setStations] = useState<AuthStation[]>([]);
  const [stationsLoading, setStationsLoading] = useState(false);
  const mounted = useRef(true);
  const authEpoch = useRef(0);
  const stationsReq = useRef(0);

  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
    };
  }, []);

  const clearLocalSession = useCallback(() => {
    setUser(null);
    setStations([]);
    setStationsLoading(false);
    setCsrfToken(null);
    try {
      const keys: string[] = [];
      for (let index = 0; index < window.localStorage.length; index += 1) {
        const key = window.localStorage.key(index);
        if (
          key &&
          (key.startsWith('vd.upload.batch') ||
            key.startsWith('vd.export.job') ||
            key.startsWith('vd.onboarding.v1'))
        ) {
          keys.push(key);
        }
      }
      keys.forEach((key) => window.localStorage.removeItem(key));
      window.sessionStorage.removeItem(LAST_ADMIN_STATION_KEY);
    } catch {
      /* приватный режим */
    }
  }, []);

  useEffect(() => {
    onUnauthorized(() => {
      authEpoch.current += 1;
      clearLocalSession();
      setState('guest');
    });
    return () => onUnauthorized(null);
  }, [clearLocalSession]);

  const refreshStations = useCallback(async () => {
    const epoch = authEpoch.current;
    const requestId = ++stationsReq.current;
    setStationsLoading(true);
    try {
      const list = await api.stations.list();
      if (!mounted.current || epoch !== authEpoch.current || requestId !== stationsReq.current) return;
      setStations(list);
    } catch {
      if (!mounted.current || epoch !== authEpoch.current || requestId !== stationsReq.current) return;
      /* Список станций — отдельный ресурс; ошибка не должна завершать сессию. */
    } finally {
      if (mounted.current && requestId === stationsReq.current) setStationsLoading(false);
    }
  }, []);

  const forgetStation = useCallback((slug: string, stationId?: string | null) => {
    // Отменяем ответы ранее начатых списков, чтобы поздний снимок до удаления
    // не вернул уже удалённую станцию.
    stationsReq.current += 1;
    setStationsLoading(false);
    setStations((previous) =>
      previous.filter(
        (station) =>
          station.slug !== slug && (!stationId || station.id !== stationId),
      ),
    );
  }, []);

  const refresh = useCallback(async (): Promise<MeResult | null> => {
    const epoch = authEpoch.current;
    try {
      const result = await api.auth.me();
      if (!mounted.current || epoch !== authEpoch.current) return null;
      if (result.authenticated) {
        setCsrfToken(result.csrfToken);
        setUser(result.user);
        setStations(result.stations);
        setState('authenticated');
        setBootError(null);
        // /api/auth/me возвращает краткие ссылки на станции; полный список с
        // логотипами и статусами приходит из /api/admin/stations.
        void refreshStations();
        return result;
      }
      clearLocalSession();
      setState('guest');
      setBootError(null);
      return result;
    } catch (caught) {
      if (!mounted.current || epoch !== authEpoch.current) return null;
      clearLocalSession();
      setState('guest');
      setBootError(caught instanceof ApiError && caught.status === 401 ? null : errorMessage(caught));
      return null;
    }
  }, [clearLocalSession, refreshStations]);

  useEffect(() => {
    void refresh();
  }, [refresh]);

  // Blocked/deleted accounts lose access immediately on the server; an idle
  // open tab re-checks the session when focused or visible and periodically
  // so it drops to the login screen without waiting for the next mutation.
  useEffect(() => {
    if (state !== 'authenticated') return;
    let cancelled = false;
    const probe = async () => {
      if (cancelled || document.visibilityState === 'hidden') return;
      const epoch = authEpoch.current;
      try {
        const result = await api.auth.me();
        if (cancelled || !mounted.current || epoch !== authEpoch.current) return;
        if (!result.authenticated) {
          authEpoch.current += 1;
          clearLocalSession();
          setState('guest');
          setBootError(null);
        }
      } catch (caught) {
        if (cancelled || !mounted.current || epoch !== authEpoch.current) return;
        if (caught instanceof ApiError && (caught.status === 401 || caught.status === 403)) {
          authEpoch.current += 1;
          clearLocalSession();
          setState('guest');
          setBootError(null);
        }
        /* Сетевая ошибка не завершает сессию. */
      }
    };
    const timer = window.setInterval(() => void probe(), 15_000);
    const onVisible = () => void probe();
    const onFocus = () => void probe();
    document.addEventListener('visibilitychange', onVisible);
    window.addEventListener('focus', onFocus);
    return () => {
      cancelled = true;
      window.clearInterval(timer);
      document.removeEventListener('visibilitychange', onVisible);
      window.removeEventListener('focus', onFocus);
    };
  }, [state, clearLocalSession]);

  useEffect(() => {
    const onStationsChanged = () => {
      if (state === 'authenticated') void refreshStations();
    };
    window.addEventListener(STATION_FORBIDDEN_EVENT, onStationsChanged);
    window.addEventListener(STATION_REMOVED_EVENT, onStationsChanged);
    return () => {
      window.removeEventListener(STATION_FORBIDDEN_EVENT, onStationsChanged);
      window.removeEventListener(STATION_REMOVED_EVENT, onStationsChanged);
    };
  }, [refreshStations, state]);

  const login = useCallback(
    async (username: string, password: string) => {
      const result = await api.auth.login(username, password);
      authEpoch.current += 1;
      setCsrfToken(result.csrfToken);
      setUser(result.user);
      setStations(result.stations);
      setState('authenticated');
      setBootError(null);
      // Полный список станций (логотип, видимость, статус) всегда берём из
      // /api/admin/stations, а не из кратких ссылок ответа входа.
      void refreshStations();
      if (result.user) {
        // Шаг создания для нового приглашённого администратора; владельцу и
        // опытным админам курс автоматически не навязываем.
        const invitedAdmin = result.user.role !== 'owner' && result.user.canCreate;
        if (result.stations.length === 0 && invitedAdmin) {
          primeAccountOnboarding(result.user.id);
        } else {
          clearAccountAutoOpen(result.user.id);
        }
      }
      if (!result.user) {
        // Уточняем профиль (роль, права), если вход вернул только сессию.
        try {
          const me = await api.auth.me();
          if (mounted.current && me.authenticated) {
            setCsrfToken(me.csrfToken ?? result.csrfToken);
            if (me.user) setUser(me.user);
            if (me.stations.length > 0) setStations(me.stations);
          }
        } catch {
          /* уже авторизованы; профиль обновится при следующем запросе */
        }
      }
    },
    [refreshStations],
  );

  const logout = useCallback(async () => {
    try {
      await api.auth.logout();
    } catch {
      /* даже при сетевой ошибке локально завершаем сессию */
    }
    authEpoch.current += 1;
    clearLocalSession();
    setState('guest');
    setBootError(null);
    try {
      window.sessionStorage.removeItem(LAST_ADMIN_STATION_KEY);
    } catch {
      /* приватный режим */
    }
    // Полная навигация очищает данные всех провайдеров (live/audio/query-состояния).
    window.location.replace('/admin');
  }, [clearLocalSession]);

  const value = useMemo<AuthContextValue>(
    () => ({
      state,
      bootError,
      user,
      stations,
      stationsLoading,
      isOwner: user?.role === 'owner',
      canCreate: Boolean(user && (user.role === 'owner' || user.canCreate)),
      login,
      logout,
      refresh,
      refreshStations,
      forgetStation,
    }),
    [
      state,
      bootError,
      user,
      stations,
      stationsLoading,
      login,
      logout,
      refresh,
      refreshStations,
      forgetStation,
    ],
  );

  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
}

export function useAuth(): AuthContextValue {
  const context = useContext(AuthContext);
  if (!context) throw new Error('AuthProvider отсутствует в дереве компонентов');
  return context;
}

export function RequireAuth({ children }: { children: ReactNode }) {
  const { state } = useAuth();
  const location = useLocation();

  if (state === 'loading') {
    return (
      <div className="page-loader" role="status" aria-live="polite">
        <span className="spinner" aria-hidden="true" />
        <span>Проверка сессии…</span>
      </div>
    );
  }

  if (state === 'guest') {
    return (
      <Navigate
        to="/admin"
        replace
        state={{ from: `${location.pathname}${location.search}` }}
      />
    );
  }

  return <>{children}</>;
}

export function RequireOwner({ children }: { children: ReactNode }) {
  const { state, isOwner } = useAuth();
  if (state !== 'authenticated') return null;
  if (!isOwner) {
    return (
      <div className="page">
        <div className="state state--error" role="alert">
          <div className="state__text">
            <p className="state__title">Недоступно</p>
            <p className="state__desc">Раздел доступен только владельцу платформы.</p>
          </div>
        </div>
      </div>
    );
  }
  return <>{children}</>;
}
