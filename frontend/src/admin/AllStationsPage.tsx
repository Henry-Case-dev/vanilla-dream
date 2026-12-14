import { useEffect, useMemo, useState } from 'react';
import { Link, useNavigate } from 'react-router-dom';
import {
  ExternalLink,
  EyeOff,
  Plus,
  Radio,
  Search,
  Trash2,
  Users,
  Music4,
} from 'lucide-react';
import { Button, PageHeader, Panel, TextField } from '../components/ui';
import { MenuButton } from '../components/Menu';
import { StationLogo } from '../components/StationLogo';
import { EmptyState, LoadingState } from '../components/States';
import { useToast } from '../components/Toasts';
import { api } from '../lib/api';
import { useAuth } from '../lib/auth';
import { useLive } from '../lib/live';
import { describeStationStatus, statusDotClass } from '../lib/status';
import { formatCount } from '../lib/format';
import { stationUrl } from '../lib/routes';
import { CreateStationDialog } from './CreateStationDialog';
import { DeleteStationDialog } from './DeleteStationDialog';
import type { StationSummary } from '../lib/types';

export function AllStationsPage() {
  const navigate = useNavigate();
  const toast = useToast();
  const auth = useAuth();
  const { stationSlug, reload } = useLive();
  const [query, setQuery] = useState('');
  const [createOpen, setCreateOpen] = useState(false);
  const [deleteTarget, setDeleteTarget] = useState<StationSummary | null>(null);
  const [trackCounts, setTrackCounts] = useState<Record<string, number | null>>({});

  useEffect(() => {
    void auth.refreshStations();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const stations = auth.stations;
  const stationKeys = stations.map((station) => station.slug).join('|');
  useEffect(() => {
    let cancelled = false;
    const missing = stations.filter(
      (station) => station.trackCount === null && trackCounts[station.slug] === undefined,
    );
    if (missing.length === 0) return;
    missing.forEach((station) => {
      api.stations
        .trackCount(station.slug)
        .then((total) => {
          if (!cancelled) {
            setTrackCounts((previous) => ({ ...previous, [station.slug]: total }));
          }
        })
        .catch(() => {
          if (!cancelled) {
            setTrackCounts((previous) => ({ ...previous, [station.slug]: null }));
          }
        });
    });
    return () => {
      cancelled = true;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [stationKeys]);

  const filtered = useMemo(() => {
    const needle = query.trim().toLowerCase();
    if (!needle) return stations;
    return stations.filter(
      (station) =>
        station.name.toLowerCase().includes(needle) ||
        station.slug.toLowerCase().includes(needle) ||
        (station.description ?? '').toLowerCase().includes(needle),
    );
  }, [stations, query]);

  const openInNewTab = (station: StationSummary) => {
    window.open(stationUrl(station.slug), '_blank', 'noopener,noreferrer');
  };

  const handleDeleted = (slug: string) => {
    setDeleteTarget(null);
    toast.notify('success', 'Радио удалено');
    try {
      if (window.sessionStorage.getItem('vd.admin.station') === slug) {
        window.sessionStorage.removeItem('vd.admin.station');
      }
    } catch {
      /* приватный режим */
    }
    void auth.refreshStations();
    if (stationSlug === slug) {
      void reload();
    }
  };

  return (
    <div className="page page--all-stations">
      <PageHeader
        title="Все станции"
        subtitle="Радиостанции, доступные для управления"
        actions={
          auth.canCreate ? (
            <Button variant="primary" icon={Plus} onClick={() => setCreateOpen(true)}>
              Создать радио
            </Button>
          ) : undefined
        }
      />

      {stations.length > 5 && (
        <div className="list-search">
          <Search size={16} aria-hidden="true" />
          <TextField
            label="Поиск станций"
            hideLabel
            type="search"
            value={query}
            placeholder="Поиск по названию, адресу или описанию"
            onChange={(event) => setQuery(event.target.value)}
          />
        </div>
      )}

      {auth.stationsLoading && stations.length === 0 ? (
        <Panel>
          <LoadingState label="Загружаем радиостанции…" rows={3} />
        </Panel>
      ) : stations.length === 0 ? (
        <Panel>
          <EmptyState
            icon={Radio}
            title="Нет доступных станций"
            description={
              auth.canCreate
                ? 'Создайте первое радио — оно появится пустым и остановленным.'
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
      ) : filtered.length === 0 ? (
        <Panel>
          <EmptyState compact icon={Search} title="Ничего не найдено" description="Измените поисковый запрос." />
        </Panel>
      ) : (
        <div className="station-list">
          {filtered.map((station) => {
            const statusView = describeStationStatus(
              station.status ?? (station.desired === 'stopped' ? 'off' : station.desired === 'playing' ? 'on_air' : 'unknown'),
              null,
            );
            const menuItems = [
              {
                label: 'Открыть в новой вкладке',
                icon: ExternalLink,
                onSelect: () => openInNewTab(station),
              },
              {
                label: 'Публичный плеер',
                icon: Radio,
                onSelect: () => navigate(`/${encodeURIComponent(station.slug)}/`),
              },
              ...(auth.isOwner
                ? [
                    {
                      label: 'Удалить',
                      icon: Trash2,
                      danger: true,
                      separatorBefore: true,
                      onSelect: () => setDeleteTarget(station),
                    },
                  ]
                : []),
            ];
            return (
              <Panel key={station.slug} className="station-row">
                <div className="station-row__main">
                  <Link to={stationUrl(station.slug)} className="station-row__link">
                    <StationLogo icon={station.icon} color={station.color} size={44} />
                    <span className="station-row__body">
                      <span className="station-row__title-line">
                        <span className="station-row__name">{station.name}</span>
                        {!station.visible && (
                          <span className="station-row__hidden">
                            <EyeOff size={12} aria-hidden="true" /> Скрыто
                          </span>
                        )}
                      </span>
                      {station.description && (
                        <span className="station-row__desc" title={station.description}>
                          {station.description}
                        </span>
                      )}
                      <span className="station-row__meta">
                        <span className="station-row__status" title={statusView.detail}>
                          <span className={`dot ${statusDotClass(statusView.tone)}`} aria-hidden="true" />
                          {statusView.shortLabel}
                        </span>
                        {(() => {
                          const count = station.trackCount ?? trackCounts[station.slug] ?? null;
                          return count !== null ? (
                            <span className="station-row__metric">
                              <Music4 size={13} aria-hidden="true" />
                              {formatCount(count)}
                            </span>
                          ) : null;
                        })()}
                        {station.listeners !== null && (
                          <span className="station-row__metric">
                            <Users size={13} aria-hidden="true" />
                            {formatCount(station.listeners)}
                          </span>
                        )}
                      </span>
                    </span>
                  </Link>
                  <MenuButton label={`Действия со станцией ${station.name}`} items={menuItems} />
                </div>
              </Panel>
            );
          })}
        </div>
      )}

      <CreateStationDialog
        open={createOpen}
        existingSlugs={stations.map((station) => station.slug)}
        onClose={() => setCreateOpen(false)}
        onCreated={(station) => {
          toast.notify('success', 'Радио создано');
          void auth.refreshStations();
          void reload();
          setCreateOpen(false);
          navigate(stationUrl(station.slug));
        }}
        onOpenCreatedInNewTab={(station) => {
          window.open(stationUrl(station.slug), '_blank', 'noopener,noreferrer');
        }}
      />

      {deleteTarget && (
        <DeleteStationDialog
          open={Boolean(deleteTarget)}
          slug={deleteTarget.slug}
          name={deleteTarget.name}
          onClose={() => setDeleteTarget(null)}
          onDeleted={handleDeleted}
        />
      )}
    </div>
  );
}
