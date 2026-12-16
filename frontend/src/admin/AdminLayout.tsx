import { useCallback, useEffect, useState } from 'react';
import { Link, NavLink, Outlet, useLocation, useNavigate } from 'react-router-dom';
import {
  CalendarClock,
  KeyRound,
  LayoutDashboard,
  Library,
  ListMusic,
  LogOut,
  Radio,
  Settings,
  UserRound,
} from 'lucide-react';
import type { LucideIcon } from 'lucide-react';
import { Logo } from '../components/Logo';
import { MenuButton } from '../components/Menu';
import { STATION_FORBIDDEN_EVENT } from '../lib/api';
import { LAST_ADMIN_STATION_KEY, useAuth } from '../lib/auth';
import { useStationCreationFlow } from '../lib/create-station-flow';
import { useLive } from '../lib/live';
import { useStationDeletionPinned } from '../lib/station-deletion-state';
import { PlaylistSettingsProvider, usePlaylistSettings } from '../lib/playlist-settings';
import { useAudio } from '../lib/audio';
import { useMediaQuery } from '../lib/hooks';
import { stationUrl } from '../lib/routes';
import { UnsavedChangesProvider, useUnsavedGuard } from '../lib/unsaved';
import { UploadProvider } from '../lib/uploads';
import { ExportProvider } from '../lib/exports';
import { PlayerBar } from './PlayerBar';
import { ExportIndicator } from './ExportIndicator';
import { StationSelector } from './StationSelector';
import { AccountPasswordDialog } from './AccountPasswordDialog';
import { CreateStationDialog } from './CreateStationDialog';

interface NavItem {
  key: string;
  path: string;
  label: string;
  icon: LucideIcon;
  end?: boolean;
}

const stationNavItems: NavItem[] = [
  { key: 'overview', path: '', label: 'Обзор', icon: LayoutDashboard, end: true },
  { key: 'library', path: '/library', label: 'Медиатека', icon: Library },
  { key: 'playlists', path: '/playlists', label: 'Плейлисты', icon: ListMusic },
  { key: 'schedule', path: '/schedule', label: 'Расписание', icon: CalendarClock },
  { key: 'settings', path: '/settings', label: 'Настройки', icon: Settings },
];

export function AdminIndex() {
  const auth = useAuth();
  const navigate = useNavigate();

  useEffect(() => {
    if (auth.state !== 'authenticated') return;
    if (auth.stationsLoading && auth.stations.length === 0) return;
    let stored: string | null = null;
    try {
      stored = window.sessionStorage.getItem(LAST_ADMIN_STATION_KEY);
    } catch {
      stored = null;
    }
    const accessible = auth.stations;
    const target =
      (stored && accessible.some((station) => station.slug === stored) ? stored : null) ??
      accessible[0]?.slug ??
      null;
    if (target) {
      try {
        window.sessionStorage.setItem(LAST_ADMIN_STATION_KEY, target);
      } catch {
        /* приватный режим */
      }
      navigate(stationUrl(target), { replace: true });
    } else if (!auth.stationsLoading) {
      navigate('/admin/all-stations', { replace: true });
    }
  }, [auth, navigate]);

  return (
    <div className="page-loader" role="status" aria-live="polite">
      <span className="spinner" aria-hidden="true" />
      <span>Открываем панель…</span>
    </div>
  );
}

export function AdminLayout() {
  const live = useLive();
  const slug = live.stationSlug;
  return (
    <UploadProvider key={`upload:${slug ?? ''}`} stationSlug={slug}>
      <ExportProvider key={`export:${slug ?? ''}`} stationSlug={slug}>
        <PlaylistSettingsProvider key={`playlists:${slug ?? ''}`}>
          <UnsavedChangesProvider key={`unsaved:${slug ?? ''}`}>
            <AdminShell key={`shell:${slug ?? ''}`} />
          </UnsavedChangesProvider>
        </PlaylistSettingsProvider>
      </ExportProvider>
    </UploadProvider>
  );
}

function AdminShell() {
  const location = useLocation();
  const navigate = useNavigate();
  const auth = useAuth();
  const live = useLive();
  const audio = useAudio();
  const playlists = usePlaylistSettings();
  const guard = useUnsavedGuard();
  const isMobile = useMediaQuery('(max-width: 900px)');
  const refreshStations = auth.refreshStations;
  const stopAudio = audio.stop;
  const creationFlow = useStationCreationFlow();

  const [accountOpen, setAccountOpen] = useState(false);
  const [createOpen, setCreateOpen] = useState(false);
  const [revokedSlug, setRevokedSlug] = useState<string | null>(null);

  const routeMatch = /^\/admin\/stations\/([^/]+)(?:\/(.*))?$/.exec(location.pathname);
  const routeSlug = routeMatch ? decodeURIComponent(routeMatch[1] ?? '') : null;
  const routeSection = routeMatch?.[2] ? `/${routeMatch[2]}` : '';
  const isStationRoute = Boolean(routeSlug);
  const isGlobalRoute = !isStationRoute;
  const activeSlug = live.stationSlug ?? routeSlug;
  const onSettingsRoute =
    location.pathname === '/admin/settings' ||
    location.pathname.startsWith('/admin/settings/') ||
    /^\/admin\/stations\/[^/]+\/settings(?:\/|$)/.test(location.pathname);

  useEffect(() => {
    if (!routeSlug) return;
    const accessible = auth.stations.some((station) => station.slug === routeSlug);
    if (!accessible) return;
    try {
      window.sessionStorage.setItem(LAST_ADMIN_STATION_KEY, routeSlug);
    } catch {
      /* приватный режим */
    }
  }, [routeSlug, auth.stations]);

  useEffect(() => {
    if (auth.state !== 'authenticated') return;
    const interval = window.setInterval(() => {
      if (document.visibilityState === 'visible') {
        void refreshStations();
      }
    }, 30000);
    return () => window.clearInterval(interval);
  }, [auth.state, refreshStations]);

  useEffect(() => {
    if (revokedSlug && revokedSlug !== routeSlug) setRevokedSlug(null);
  }, [routeSlug, revokedSlug]);

  useEffect(() => {
    const onForbidden = (event: Event) => {
      const detail = (event as CustomEvent<{ slug?: string }>).detail;
      if (detail?.slug && detail.slug === routeSlug) {
        setRevokedSlug(detail.slug);
      }
    };
    window.addEventListener(STATION_FORBIDDEN_EVENT, onForbidden);
    return () => window.removeEventListener(STATION_FORBIDDEN_EVENT, onForbidden);
  }, [routeSlug]);

  const routePinned = useStationDeletionPinned(routeSlug);
  const stationMissing = Boolean(
    auth.state === 'authenticated' &&
      routeSlug &&
      !routePinned &&
      !auth.stationsLoading &&
      !auth.stations.some((station) => station.slug === routeSlug),
  );
  const revoked = (revokedSlug !== null && revokedSlug === routeSlug) ||
    (live.stationForbidden && live.stationSlug === routeSlug);
  const stationRemoved = !revoked && (
    (!routePinned && live.notFound && live.stationSlug === routeSlug) || stationMissing
  );
  const unavailable = revoked || stationRemoved;

  useEffect(() => {
    if (!unavailable) return;
    stopAudio();
    void refreshStations();
  }, [unavailable, stopAudio, refreshStations]);

  const guardedNavigate = useCallback(
    (to: string) => {
      const action = () => navigate(to);
      if (guard) guard.requestNavigation(action);
      else action();
    },
    [guard, navigate],
  );

  const preservedSection = (() => {
    if (!isStationRoute) {
      return location.pathname.startsWith('/admin/settings') ? '/settings' : '';
    }
    const first = (routeSection || '').split('/').filter(Boolean)[0] ?? '';
    return ['library', 'playlists', 'schedule', 'settings'].includes(first) ? `/${first}` : '';
  })();

  const selectStation = (slug: string) => {
    const target = stationUrl(slug, preservedSection);
    const go = () => {
      try {
        window.sessionStorage.setItem(LAST_ADMIN_STATION_KEY, slug);
      } catch {
        /* приватный режим */
      }
      navigate(target);
    };
    if (guard) guard.requestNavigation(go);
    else go();
  };

  const openAllStations = () => guardedNavigate('/admin/all-stations');
  const openCreated = (station: Parameters<typeof creationFlow.onCreated>[0], meta?: { attemptId?: number }) => {
    setCreateOpen(false);
    creationFlow.onCreated(station, meta);
  };

  const handleLogout = async () => {
    await auth.logout();
  };

  const navLink = (
    to: string,
    label: string,
    Icon: LucideIcon,
    end = false,
    extraClass = '',
    forceActive = false,
  ) => (
    <NavLink
      key={to}
      to={to}
      end={end}
      onClick={(event) => {
        if (guard?.hasDirty) {
          event.preventDefault();
          guardedNavigate(to);
        }
      }}
      className={({ isActive }) =>
        `nav__item ${extraClass} ${isActive || forceActive ? 'is-active' : ''}`.trim()
      }
    >
      <Icon size={18} aria-hidden="true" />
      <span>{label}</span>
    </NavLink>
  );

  const stationItemTarget = (item: NavItem): string | null => {
    if (activeSlug && !unavailable) return stationUrl(activeSlug, item.path);
    if (item.key === 'settings') return '/admin/settings';
    return null;
  };

  const stationLinks = stationNavItems.map((item) => {
    const to = stationItemTarget(item);
    if (!to) {
      return (
        <span key={item.key} className="nav__item is-disabled" aria-disabled="true" title="Выберите радио">
          <item.icon size={18} aria-hidden="true" />
          <span>{item.label}</span>
        </span>
      );
    }
    return navLink(
      to,
      item.label,
      item.icon,
      item.key === 'overview',
      '',
      item.key === 'settings' && onSettingsRoute,
    );
  });

  const mobileStationLinks = stationNavItems.map((item) => {
    const to = stationItemTarget(item);
    if (!to) {
      return (
        <span key={item.key} className="nav__item nav__item--mobile is-disabled">
          <item.icon size={17} aria-hidden="true" />
          <span>{item.label}</span>
        </span>
      );
    }
    return navLink(
      to,
      item.label,
      item.icon,
      item.key === 'overview',
      'nav__item--mobile',
      item.key === 'settings' && onSettingsRoute,
    );
  });

  const showPlayer = Boolean(activeSlug && !unavailable);
  const publicHref = activeSlug ? `/${encodeURIComponent(activeSlug)}/` : '/';

  const accountItems = [
    {
      label: `Аккаунт: ${auth.user?.username ?? '—'}${auth.user?.role === 'owner' ? ' (владелец)' : ''}`,
      icon: UserRound,
      disabled: true,
      onSelect: () => undefined,
    },
    {
      label: 'Сменить пароль',
      icon: KeyRound,
      onSelect: () => setAccountOpen(true),
    },
    {
      label: 'Выйти',
      icon: LogOut,
      danger: true,
      separatorBefore: true,
      onSelect: () => void handleLogout(),
    },
  ];

  return (
    <div className={`app-shell ${showPlayer ? '' : 'app-shell--no-player'}`.trim()}>
      {isMobile && (
        <div className="mobile-bar">
          <Link to="/admin" aria-label="Vanilla Dream Radio — панель управления" className="mobile-bar__brand">
            <Logo compact />
          </Link>
          <div className="mobile-bar__selector">
            <StationSelector
              stations={auth.stations}
              currentSlug={activeSlug}
              currentStatus={live.now?.station.status}
              currentReason={live.now?.station.reason}
              loading={auth.stationsLoading}
              canCreate={auth.canCreate}
              onSelect={selectStation}
              onAllStations={openAllStations}
              onCreate={() => setCreateOpen(true)}
            />
          </div>
          <MenuButton
            label={`Меню аккаунта: ${auth.user?.username ?? ''}`}
            trigger="icon"
            icon={UserRound}
            items={accountItems}
          />
        </div>
      )}

      <aside className="sidebar">
        <div className="sidebar__brand">
          <Link to="/admin" aria-label="Vanilla Dream Radio — панель управления">
            <Logo />
          </Link>
        </div>

        {!isMobile && (
          <StationSelector
            stations={auth.stations}
            currentSlug={activeSlug}
            currentStatus={live.now?.station.status}
            currentReason={live.now?.station.reason}
            loading={auth.stationsLoading}
            canCreate={auth.canCreate}
            onSelect={selectStation}
            onAllStations={openAllStations}
            onCreate={() => setCreateOpen(true)}
          />
        )}

        {!isMobile && (
          <nav className="nav nav--desktop" aria-label="Разделы радиостанции">
            {stationLinks}
          </nav>
        )}

        {!isMobile && (
        <div className="sidebar__section">
          <div className="sidebar__section-head">
            <span>Плейлисты</span>
            {activeSlug && (
              <Link
                to={stationUrl(activeSlug, '/playlists')}
                className="sidebar__all"
                onClick={(event) => {
                  if (guard?.hasDirty) {
                    event.preventDefault();
                    guardedNavigate(stationUrl(activeSlug, '/playlists'));
                  }
                }}
              >
                Все
              </Link>
            )}
          </div>
          {!activeSlug ? (
            <p className="sidebar__note">Выберите радио</p>
          ) : playlists.loading && !playlists.playlists ? (
            <div className="sidebar__skeleton" aria-hidden="true">
              <span className="skeleton" />
              <span className="skeleton" />
            </div>
          ) : playlists.error ? (
            <p className="sidebar__note">Список недоступен</p>
          ) : playlists.playlists && playlists.playlists.length > 0 ? (
            <ul className="sidebar__playlists">
              {playlists.playlists.slice(0, 8).map((playlist) => (
                <li key={playlist.id}>
                  <NavLink
                    to={stationUrl(activeSlug, `/playlists/${playlist.id}`)}
                    title={playlist.name}
                    onClick={(event) => {
                      if (guard?.hasDirty) {
                        event.preventDefault();
                        guardedNavigate(stationUrl(activeSlug, `/playlists/${playlist.id}`));
                      }
                    }}
                    className={({ isActive }) => `sidebar__playlist ${isActive ? 'is-active' : ''}`.trim()}
                  >
                    <span className="sidebar__playlist-name">{playlist.name}</span>
                    {playlist.system && <span className="sidebar__playlist-system">Системный</span>}
                  </NavLink>
                </li>
              ))}
            </ul>
          ) : (
            <p className="sidebar__note">Плейлистов пока нет</p>
          )}
        </div>
        )}

        {!isMobile && (
        <div className="sidebar__footer">
          <div className="sidebar__account">
            <span className="sidebar__account-info">
              <span className="sidebar__account-name">{auth.user?.username ?? 'Аккаунт'}</span>
              <span className="sidebar__account-role">
                {auth.user?.role === 'owner' ? 'Владелец' : 'Администратор'}
              </span>
            </span>
            <MenuButton
              label={`Меню аккаунта: ${auth.user?.username ?? ''}`}
              trigger="button"
              buttonLabel="Аккаунт"
              icon={UserRound}
              items={accountItems}
            />
          </div>
          <div className="sidebar__footer-links">
            <Link to={publicHref} className="sidebar__footer-link">
              <Radio size={14} aria-hidden="true" />
              Публичный плеер
            </Link>
          </div>
        </div>
        )}
        {isMobile && (
          <nav className="nav nav--mobile" aria-label="Разделы панели">
            {mobileStationLinks}
          </nav>
        )}
      </aside>

      <main className="main">
        <div className="main__inner">
          {isStationRoute && !unavailable && <ExportIndicator />}
          {unavailable ? (
            <div className="state state--error" role="alert">
              <div className="state__text">
                <p className="state__title">
                  {revoked ? 'Доступ к станции отозван' : 'Станция не найдена или удалена'}
                </p>
                <p className="state__desc">
                  {revoked
                    ? 'Управление станцией больше недоступно. Звук и обновления этой станции остановлены.'
                    : 'Эта радиостанция больше недоступна или удалена. Звук и обновления остановлены.'}
                </p>
              </div>
              <div className="state__action">
                <Link className="btn btn--primary btn--md" to="/admin/all-stations">
                  <span className="btn__label">Доступные станции</span>
                </Link>
              </div>
            </div>
          ) : (
            <Outlet />
          )}
        </div>
      </main>

      {showPlayer && <PlayerBar showStationName={isGlobalRoute} />}



      <AccountPasswordDialog open={accountOpen} onClose={() => setAccountOpen(false)} />
      <CreateStationDialog
        open={createOpen}
        existingSlugs={auth.stations.map((station) => station.slug)}
        onClose={() => setCreateOpen(false)}
        onCreated={openCreated}
        onOpenCreatedInNewTab={creationFlow.onOpenCreatedInNewTab}
      />
    </div>
  );
}
