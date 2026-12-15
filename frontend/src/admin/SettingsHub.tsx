import { useState } from 'react';
import { Navigate, useNavigate } from 'react-router-dom';
import { Plus, Radio } from 'lucide-react';
import { Button, Panel } from '../components/ui';
import { EmptyState } from '../components/States';
import { useToast } from '../components/Toasts';
import { LAST_ADMIN_STATION_KEY, useAuth } from '../lib/auth';
import { useLive } from '../lib/live';
import { stationUrl } from '../lib/routes';
import { CreateStationDialog } from './CreateStationDialog';
import { SettingsLayout, useSettingsStationSlug } from './SettingsLayout';

function SettingsRouteLoader() {
  return (
    <div className="page-loader" role="status" aria-live="polite">
      <span className="spinner" aria-hidden="true" />
      <span>Открываем настройки…</span>
    </div>
  );
}

/**
 * `/admin/settings` — корневой вход в объединённые настройки. Выбор вкладки
 * всегда фиксируется в URL, чтобы работали обновление, прямые ссылки и
 * история браузера.
 */
export function SettingsIndexRedirect() {
  const auth = useAuth();
  const stationSlug = useSettingsStationSlug();
  if (auth.stationsLoading && auth.stations.length === 0) {
    return <SettingsRouteLoader />;
  }
  if (stationSlug) {
    return <Navigate to={stationUrl(stationSlug, '/settings')} replace />;
  }
  if (auth.isOwner) {
    return <Navigate to="/admin/settings/platform" replace />;
  }
  return <Navigate to="/admin/settings/station" replace />;
}

/** `/admin/settings/station` — вкладка станции или пустое состояние без станций. */
export function StationSettingsRoute() {
  const auth = useAuth();
  const stationSlug = useSettingsStationSlug();
  if (auth.stationsLoading && auth.stations.length === 0) {
    return <SettingsRouteLoader />;
  }
  if (stationSlug) {
    return <Navigate to={stationUrl(stationSlug, '/settings')} replace />;
  }
  return <StationEmptySettings />;
}

function StationEmptySettings() {
  const auth = useAuth();
  const live = useLive();
  const navigate = useNavigate();
  const toast = useToast();
  const [createOpen, setCreateOpen] = useState(false);

  return (
    <SettingsLayout activeTab="station" subtitle="Параметры радиостанции">
      <Panel>
        <EmptyState
          icon={Radio}
          title="Нет доступных радиостанций"
          description={
            auth.canCreate
              ? 'Выберите радио в переключателе или создайте новое. Настройки появятся здесь.'
              : 'Владелец может предоставить доступ к радиостанциям.'
          }
          action={
            auth.canCreate ? (
              <Button variant="primary" size="sm" icon={Plus} onClick={() => setCreateOpen(true)}>
                Создать радио
              </Button>
            ) : undefined
          }
        />
      </Panel>
      <CreateStationDialog
        open={createOpen}
        existingSlugs={auth.stations.map((station) => station.slug)}
        onClose={() => setCreateOpen(false)}
        onCreated={(station) => {
          toast.notify('success', 'Радио создано');
          void auth.refreshStations();
          live.reload();
          setCreateOpen(false);
          try {
            window.sessionStorage.setItem(LAST_ADMIN_STATION_KEY, station.slug);
          } catch {
            /* приватный режим */
          }
          navigate(stationUrl(station.slug, '/settings'));
        }}
        onOpenCreatedInNewTab={(station) => {
          window.open(stationUrl(station.slug), '_blank', 'noopener,noreferrer');
        }}
      />
    </SettingsLayout>
  );
}
