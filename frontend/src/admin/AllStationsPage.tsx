import { useEffect, useMemo, useRef, useState } from 'react';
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
  X,
} from 'lucide-react';
import { Button, IconButton, PageHeader, Panel, TextField } from '../components/ui';
import { MenuButton } from '../components/Menu';
import { StationLogo } from '../components/StationLogo';
import { EmptyState, LoadingState } from '../components/States';
import { useToast } from '../components/Toasts';
import { ApiError, api } from '../lib/api';
import { useAuth } from '../lib/auth';
import { useLive } from '../lib/live';
import { describeStationStatus, statusDotClass } from '../lib/status';
import { formatCount } from '../lib/format';
import { useDataChanged } from '../lib/refresh';
import { stationUrl } from '../lib/routes';
import { useStationCreationFlow } from '../lib/create-station-flow';
import {
  clearAccountAutoOpen,
  clearStationOnboardingState,
  consumeAccountAutoOpen,
  getAccountOnboarding,
  hasStationOnboardingRecords,
  resumeAccountOnboarding,
  skipAccountOnboarding,
  useOnboardingRevision,
} from '../lib/onboarding';
import { CreateStationDialog } from './CreateStationDialog';
import { DeleteStationDialog } from './DeleteStationDialog';
import type { StationSummary } from '../lib/types';

interface TrackCountEntry {
  value: number | null;
  error: boolean;
  loading: boolean;
}

export function AllStationsPage() {
  const navigate = useNavigate();
  const toast = useToast();
  const auth = useAuth();
  const { stationSlug, reload } = useLive();
  const creationFlow = useStationCreationFlow();
  useOnboardingRevision();
  const [query, setQuery] = useState('');
  const [createOpen, setCreateOpen] = useState(false);
  const [createAutoOpened, setCreateAutoOpened] = useState(false);
  const autoOpenConsumed = useRef(false);
  const [deleteTarget, setDeleteTarget] = useState<StationSummary | null>(null);
  const [trackCounts, setTrackCounts] = useState<Record<string, TrackCountEntry>>({});
  const [countsTick, setCountsTick] = useState(0);
  const countRun = useRef(0);

  useEffect(() => {
    void auth.refreshStations();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const stations = auth.stations;
  const stationKeys = stations.map((station) => station.slug).join('|');
  const accountId = auth.user?.id ?? null;
  const isOwner = auth.user?.role === 'owner';
  const accountOnboarding = accountId ? getAccountOnboarding(accountId) : null;
  const guidedResumed = accountOnboarding?.resumed === true;
  const showCreateOnboarding = Boolean(
    accountId &&
      auth.state === 'authenticated' &&
      auth.canCreate &&
      !auth.stationsLoading &&
      stations.length === 0 &&
      accountOnboarding?.status === 'active' &&
      (!isOwner || guidedResumed) &&
      (guidedResumed || !hasStationOnboardingRecords(accountId)),
  );

  useEffect(() => {
    if (autoOpenConsumed.current) return;
    if (!accountId || isOwner || !auth.canCreate || auth.stationsLoading || stations.length > 0) return;
    if (!consumeAccountAutoOpen(accountId)) return;
    autoOpenConsumed.current = true;
    setCreateAutoOpened(true);
    setCreateOpen(true);
  }, [accountId, isOwner, auth.canCreate, auth.stationsLoading, stations.length]);

  const closeCreateDialog = () => {
    setCreateOpen(false);
    if (createAutoOpened && showCreateOnboarding && accountId) {
      skipAccountOnboarding(accountId);
    }
    setCreateAutoOpened(false);
  };

  const dismissCreateOnboarding = () => {
    if (accountId) skipAccountOnboarding(accountId);
    if (createAutoOpened) setCreateOpen(false);
    setCreateAutoOpened(false);
  };

  const resumeOnboardingVoluntarily = () => {
    if (!accountId) return;
    resumeAccountOnboarding(accountId);
    clearAccountAutoOpen(accountId);
    setCreateAutoOpened(false);
    setCreateOpen(true);
  };

  const refreshCounts = () => {
    setTrackCounts({});
    setCountsTick((value) => value + 1);
  };

  useDataChanged(() => {
    void auth.refreshStations();
    refreshCounts();
  });

  useEffect(() => {
    const onFocus = () => {
      if (document.visibilityState === 'hidden') return;
      void auth.refreshStations();
      refreshCounts();
    };
    const onVisibility = () => {
      if (document.visibilityState === 'visible') onFocus();
    };
    window.addEventListener('focus', onFocus);
    document.addEventListener('visibilitychange', onVisibility);
    return () => {
      window.removeEventListener('focus', onFocus);
      document.removeEventListener('visibilitychange', onVisibility);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  useEffect(() => {
    const run = ++countRun.current;
    let cancelled = false;
    if (stations.length === 0) {
      setTrackCounts({});
      return;
    }
    // Устаревшие числа не показываем: пока идёт свежий запрос, счётчик скрыт.
    setTrackCounts(
      Object.fromEntries(
        stations.map((station) => [
          station.slug,
          { value: null, error: false, loading: true } satisfies TrackCountEntry,
        ]),
      ),
    );
    stations.forEach((station) => {
      api.stations
        .trackCount(station.slug)
        .then((total) => {
          if (cancelled || run !== countRun.current) return;
          if (!stations.some((item) => item.slug === station.slug)) return;
          setTrackCounts((previous) => ({
            ...previous,
            [station.slug]: { value: total, error: false, loading: false },
          }));
        })
        .catch((caught) => {
          if (cancelled || run !== countRun.current) return;
          setTrackCounts((previous) => ({
            ...previous,
            [station.slug]: { value: null, error: true, loading: false },
          }));
          if (caught instanceof ApiError && caught.status === 404) {
            void auth.refreshStations();
          }
        });
    });
    return () => {
      cancelled = true;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [stationKeys, countsTick]);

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

  const handleDeleted = (slug: string, stationId?: string | null) => {
    clearStationOnboardingState(stationId ?? deleteTarget?.id ?? stations.find((station) => station.slug === slug)?.id);
    setDeleteTarget(null);
    toast.notify('success', 'Радио удалено');
    try {
      if (window.sessionStorage.getItem('vd.admin.station') === slug) {
        window.sessionStorage.removeItem('vd.admin.station');
      }
    } catch {
      /* приватный режим */
    }
    setTrackCounts((previous) => {
      if (!(slug in previous)) return previous;
      const next = { ...previous };
      delete next[slug];
      return next;
    });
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
          auth.canCreate && stations.length > 0 ? (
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
        showCreateOnboarding ? (
          <Panel>
            <section className="first-broadcast first-broadcast--create" aria-label="Первый эфир">
              <div className="first-broadcast__main">
                <div className="first-broadcast__meta">
                  <span className="first-broadcast__tag">Первый эфир</span>
                  <span className="first-broadcast__step">Шаг 1 из 3</span>
                </div>
                <p className="first-broadcast__title">Создайте своё радио</p>
                <p className="first-broadcast__desc">
                  Укажите название и адрес. Остальные настройки уже применены по умолчанию.
                </p>
                <div className="first-broadcast__inline-actions">
                  <Button
                    variant="primary"
                    size="sm"
                    icon={Plus}
                    onClick={() => {
                      setCreateAutoOpened(false);
                      setCreateOpen(true);
                    }}
                  >
                    Создать радио
                  </Button>
                </div>
              </div>
              <IconButton
                icon={X}
                size="sm"
                label="Закрыть подсказку «Первый эфир»"
                onClick={dismissCreateOnboarding}
              />
            </section>
          </Panel>
        ) : (
          <Panel>
            <EmptyState
              icon={Radio}
              title={auth.canCreate ? 'Нет доступных станций' : 'У вас пока нет доступных радиостанций'}
              description={
                auth.canCreate
                  ? 'Создайте первое радио — оно появится пустым и остановленным.'
                  : 'Доступ к радиостанциям назначает владелец платформы.'
              }
              action={
                auth.canCreate ? (
                  <div className="first-broadcast__empty-actions">
                    <Button
                      variant="primary"
                      size="sm"
                      icon={Plus}
                      onClick={() => {
                        setCreateAutoOpened(false);
                        setCreateOpen(true);
                      }}
                    >
                      Создать радио
                    </Button>
                    {accountId && (
                      <button
                        type="button"
                        className="first-broadcast__link"
                        onClick={resumeOnboardingVoluntarily}
                      >
                        Первый запуск
                      </button>
                    )}
                  </div>
                ) : undefined
              }
            />
          </Panel>
        )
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
                          const entry = trackCounts[station.slug];
                          if (!entry || entry.loading) {
                            return (
                              <span
                                className="station-row__metric station-row__metric--loading"
                                title="Уточняем число треков"
                                aria-label="Число треков загружается"
                              >
                                <Music4 size={13} aria-hidden="true" />
                                …
                              </span>
                            );
                          }
                          if (entry.error || entry.value === null) {
                            return (
                              <span
                                className="station-row__metric station-row__metric--unavailable"
                                title="Число треков недоступно. Обновите страницу или вернитесь на вкладку позже"
                                aria-label="Число треков недоступно"
                              >
                                <Music4 size={13} aria-hidden="true" />
                                —
                              </span>
                            );
                          }
                          return (
                            <span className="station-row__metric" title={`Треков: ${formatCount(entry.value)}`}>
                              <Music4 size={13} aria-hidden="true" />
                              {formatCount(entry.value)}
                            </span>
                          );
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
        onClose={closeCreateDialog}
        onCreated={(station, meta) => {
          setCreateOpen(false);
          setCreateAutoOpened(false);
          creationFlow.onCreated(station, meta);
        }}
        onOpenCreatedInNewTab={creationFlow.onOpenCreatedInNewTab}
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
