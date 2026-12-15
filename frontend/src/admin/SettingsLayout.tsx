import type { ReactNode } from 'react';
import { Link, useNavigate } from 'react-router-dom';
import { PageHeader } from '../components/ui';
import { useAuth } from '../lib/auth';
import { useLive } from '../lib/live';
import { stationUrl } from '../lib/routes';
import { useUnsavedGuard } from '../lib/unsaved';

export type SettingsTabKey = 'station' | 'admins' | 'platform';

interface SettingsTab {
  key: SettingsTabKey;
  label: string;
  to: string;
}

interface SettingsLayoutProps {
  activeTab: SettingsTabKey;
  /** Явный slug вкладки «Станция» на станционных маршрутах. */
  stationSlug?: string;
  subtitle?: ReactNode;
  actions?: ReactNode;
  children: ReactNode;
}

/**
 * Выбранная станция для вкладки «Станция». На станционном маршруте берётся
 * slug из URL, на глобальных — сохранённая в LiveProvider станция, а при
 * прямом входе без сохранённого выбора — первая доступная.
 */
export function useSettingsStationSlug(explicitSlug?: string | null): string | null {
  const auth = useAuth();
  const live = useLive();
  if (explicitSlug) return explicitSlug;
  if (live.stationSlug && auth.stations.some((station) => station.slug === live.stationSlug)) {
    return live.stationSlug;
  }
  return auth.stations[0]?.slug ?? null;
}

export function settingsTabsFor(
  isOwner: boolean,
  stationSlug: string | null,
): SettingsTab[] {
  const stationTo = stationSlug
    ? stationUrl(stationSlug, '/settings')
    : '/admin/settings/station';
  return [
    { key: 'station', label: 'Станция', to: stationTo },
    ...(isOwner
      ? [
          { key: 'admins' as const, label: 'Администраторы', to: '/admin/settings/admins' },
          { key: 'platform' as const, label: 'Платформа', to: '/admin/settings/platform' },
        ]
      : []),
  ];
}

export function SettingsLayout({
  activeTab,
  stationSlug,
  subtitle,
  actions,
  children,
}: SettingsLayoutProps) {
  const auth = useAuth();
  const navigate = useNavigate();
  const guard = useUnsavedGuard();
  const selectedSlug = useSettingsStationSlug(stationSlug);
  const tabs = settingsTabsFor(auth.isOwner, selectedSlug);

  return (
    <div className="page page--settings">
      <PageHeader title="Настройки" subtitle={subtitle} actions={actions} />
      {tabs.length > 1 && (
        <div className="tabs settings-tabs" role="tablist" aria-label="Настройки">
          {tabs.map((tab) => {
            const active = tab.key === activeTab;
            return (
              <Link
                key={tab.key}
                to={tab.to}
                role="tab"
                aria-selected={active}
                className={`tab ${active ? 'is-active' : ''}`.trim()}
                onClick={(event) => {
                  if (
                    event.metaKey ||
                    event.ctrlKey ||
                    event.shiftKey ||
                    event.altKey ||
                    event.button !== 0
                  ) {
                    return;
                  }
                  if (active) {
                    event.preventDefault();
                    return;
                  }
                  if (guard?.hasDirty) {
                    event.preventDefault();
                    guard.requestNavigation(() => navigate(tab.to));
                  }
                }}
              >
                {tab.label}
              </Link>
            );
          })}
        </div>
      )}
      {children}
    </div>
  );
}
