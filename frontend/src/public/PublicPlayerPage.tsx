import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import type { TouchEvent as ReactTouchEvent } from 'react';
import { Link, useLocation, useNavigate } from 'react-router-dom';
import {
  Check,
  ChevronDown,
  ChevronLeft,
  ChevronRight,
  Headphones,
  Pause,
  Play,
  Radio,
  RotateCw,
  Search,
  Square,
  X,
} from 'lucide-react';
import { Logo } from '../components/Logo';
import { StationLogo } from '../components/StationLogo';
import { Cover } from '../components/Cover';
import { StatusPill } from '../components/StatusPill';
import { LinkList } from '../components/LinkList';
import { EmptyState, InlineError, LoadingState } from '../components/States';
import { IconButton, MetaRow, ProgressBar } from '../components/ui';
import { VolumeControl } from '../components/VolumeControl';
import { useAudio } from '../lib/audio';
import { useLive, feedCandidates, loadPublicHistory, PUBLIC_FEED_BACKOFF_MS } from '../lib/live';
import { useResource } from '../lib/hooks';
import { api, linksByOrigin, publicLinksFromStation } from '../lib/api';
import { platformAllowedOrigins } from '../lib/origins';
import { formatDuration, formatTime, formatUntil, effectiveSourceName, pluralRu } from '../lib/format';
import { describeStationStatus } from '../lib/status';
import type { HistoryEntry, StationSummary } from '../lib/types';

interface HistoryView {
  slug: string;
  items: HistoryEntry[];
}

function statusForStation(station: StationSummary, currentSlug: string | null, currentNowStatus: string | null | undefined) {
  if (currentSlug === station.slug && currentNowStatus) {
    return describeStationStatus(currentNowStatus as never, null, 'public');
  }
  return describeStationStatus(station.status ?? 'unknown', null, 'public');
}

function StationSwitcher({
  visible,
  currentSlug,
  currentName,
  currentIcon,
  currentColor,
  currentDescription,
  isHiddenDirect,
  nowStatus,
  onSelect,
}: {
  visible: StationSummary[];
  currentSlug: string;
  currentName: string;
  currentIcon: string | null | undefined;
  currentColor: string | null | undefined;
  currentDescription: string | null | undefined;
  isHiddenDirect: boolean;
  nowStatus: string | null | undefined;
  onSelect: (slug: string) => void;
}) {
  const [open, setOpen] = useState(false);
  const [query, setQuery] = useState('');
  const rootRef = useRef<HTMLDivElement | null>(null);
  const buttonRef = useRef<HTMLButtonElement | null>(null);

  useEffect(() => {
    if (!open) return;
    const onPointerDown = (event: MouseEvent | globalThis.TouchEvent) => {
      const target = event.target as Node;
      if (rootRef.current?.contains(target)) return;
      setOpen(false);
    };
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key !== 'Escape') return;
      setOpen(false);
      buttonRef.current?.focus();
    };
    document.addEventListener('mousedown', onPointerDown);
    document.addEventListener('touchstart', onPointerDown);
    document.addEventListener('keydown', onKeyDown);
    return () => {
      document.removeEventListener('mousedown', onPointerDown);
      document.removeEventListener('touchstart', onPointerDown);
      document.removeEventListener('keydown', onKeyDown);
    };
  }, [open]);

  useEffect(() => {
    if (!open) setQuery('');
  }, [open]);

  const filtered = useMemo(() => {
    const needle = query.trim().toLowerCase();
    if (!needle) return visible;
    return visible.filter(
      (station) =>
        station.name.toLowerCase().includes(needle) || station.slug.toLowerCase().includes(needle),
    );
  }, [visible, query]);

  return (
    <div className="public-switcher" ref={rootRef}>
      <button
        ref={buttonRef}
        type="button"
        className="public-switcher__trigger"
        aria-haspopup="listbox"
        aria-expanded={open}
        title="Выбрать радиостанцию"
        onClick={() => setOpen((value) => !value)}
      >
        <StationLogo icon={currentIcon} color={currentColor} size={42} />
        <span className="public-switcher__text">
          <span className="public-switcher__name">{currentName}</span>
          {currentDescription && (
            <span className="public-switcher__desc" title={currentDescription}>
              {currentDescription}
            </span>
          )}
        </span>
        <ChevronDown size={18} aria-hidden="true" />
      </button>

      {open && (
        <div className="public-switcher__menu" role="listbox" aria-label="Список радиостанций">
          {isHiddenDirect && (
            <p className="public-switcher__note">
              Станция открыта по прямой ссылке и не показывается в общем списке.
            </p>
          )}
          {visible.length > 5 && (
            <div className="public-switcher__search">
              <Search size={15} aria-hidden="true" />
              <input
                type="search"
                value={query}
                placeholder="Поиск радиостанции"
                aria-label="Поиск радиостанции"
                onChange={(event) => setQuery(event.target.value)}
              />
            </div>
          )}
          {visible.length === 0 ? (
            <p className="public-switcher__empty">Нет доступных радиостанций в списке.</p>
          ) : filtered.length === 0 ? (
            <p className="public-switcher__empty">Ничего не найдено.</p>
          ) : (
            <ul className="public-switcher__list">
              {filtered.map((station) => {
                const active = station.slug === currentSlug;
                const status = statusForStation(station, currentSlug, nowStatus);
                return (
                  <li key={station.slug}>
                    <button
                      type="button"
                      role="option"
                      aria-selected={active}
                      className={`public-switcher__item ${active ? 'is-active' : ''}`.trim()}
                      onClick={() => {
                        setOpen(false);
                        if (!active) onSelect(station.slug);
                      }}
                    >
                      <StationLogo icon={station.icon} color={station.color} size={36} />
                      <span className="public-switcher__item-text">
                        <span className="public-switcher__item-name">{station.name}</span>
                        <span className="public-switcher__item-status">{status.shortLabel}</span>
                      </span>
                      {active && <Check size={16} aria-hidden="true" />}
                    </button>
                  </li>
                );
              })}
            </ul>
          )}
        </div>
      )}
    </div>
  );
}

/**
 * Публичный плеер: без авторизации, только чтение.
 * Локальное прослушивание не меняет эфир, очередь и службы станции.
 */
export function PublicPlayerPage() {
  const location = useLocation();
  const navigate = useNavigate();
  const live = useLive();
  const audio = useAudio();
  const {
    now,
    loading,
    error,
    reload,
    publicOrigin,
    stationSlug,
    stationInfo,
    catalog,
    catalogLoading,
    catalogError,
    reloadCatalog,
    notFound,
    originPool,
    workingOrigin,
    connectionOrigin,
    noteWorkingOrigin,
  } = live;

  const visible = useMemo(
    () => catalog.filter((station) => station.visible !== false),
    [catalog],
  );
  const isRoot = location.pathname === '/';
  const currentSlug = stationSlug ?? '';
  const currentIndex = visible.findIndex((station) => station.slug === currentSlug);
  const isHiddenDirect = Boolean(currentSlug) && currentIndex < 0;

  const station = now?.station ?? null;
  const track = station?.desired === 'playing' ? now?.track ?? null : null;
  const stationTitle =
    stationInfo?.name ??
    station?.name ??
    (currentSlug ? currentSlug : 'Vanilla Dream Radio');
  const stationIcon = station?.icon ?? stationInfo?.icon ?? null;
  const stationColor = station?.color ?? stationInfo?.color ?? null;
  const stationDescription = station?.description ?? stationInfo?.description ?? null;
  const historySignal = now?.historyRevision ?? now?.track?.startedAt ?? null;
  const historyOrigins = platformAllowedOrigins(
    station?.publicOrigins.map((item) => item.origin) ?? [],
  );
  const historyOriginsKey = historyOrigins.join('|');
  const historySlug = currentSlug;
  const historyReady = Boolean(
    historySlug && (visible.some((station) => station.slug === historySlug) || stationInfo || now),
  );
  const workingArg = workingOrigin && workingOrigin !== window.location.origin ? workingOrigin : '';
  const preferredHistoryOrigin = publicOrigin || workingArg;

  // История идёт по тому же общеплатформенному пулу origins, только выбранной станции.
  const history = useResource<HistoryView>(
    async (signal) => {
      if (!historyReady) return { slug: historySlug, items: [] };
      const items = await loadPublicHistory(
        feedCandidates(preferredHistoryOrigin, historyOrigins, window.location.origin),
        signal,
        {
          slug: historySlug,
          onOrigin: (origin) => noteWorkingOrigin(origin),
          load: (origin, attemptSignal) =>
            api.public.history(historySlug, 6, origin || window.location.origin, attemptSignal),
        },
      );
      return { slug: historySlug, items };
    },
    [
      historySignal,
      publicOrigin,
      preferredHistoryOrigin,
      historyOriginsKey,
      historySlug,
      historyReady,
      noteWorkingOrigin,
    ],
    { retryMs: 6000, retryBackoff: PUBLIC_FEED_BACKOFF_MS },
  );
  const historyView = history.data && history.data.slug === currentSlug ? history.data : null;

  const sourceName = effectiveSourceName(now?.source);
  const statusView = describeStationStatus(station?.status, station?.reason, 'public');

  const links = useMemo(() => (station ? publicLinksFromStation(station) : []), [station]);
  const linkGroups = useMemo(() => {
    const origins = station?.publicOrigins ?? [];
    if (!origins.length) return undefined;
    return linksByOrigin(origins, links, station?.slug || currentSlug);
  }, [station, links, currentSlug]);
  let connectionRole: 'primary' | 'reserve' | null = null;
  if (connectionOrigin) {
    const entry = station?.publicOrigins.find((item) => item.origin === connectionOrigin);
    if (entry) {
      connectionRole = entry.primary ? 'primary' : 'reserve';
    } else if (station?.originRoles?.primary === connectionOrigin) {
      connectionRole = 'primary';
    } else if (station?.originRoles?.reserve.includes(connectionOrigin)) {
      connectionRole = 'reserve';
    } else if (originPool.primary === connectionOrigin) {
      connectionRole = 'primary';
    } else if (originPool.reserve.includes(connectionOrigin)) {
      connectionRole = 'reserve';
    }
  }
  const connectedViaReserve = connectionRole === 'reserve';

  const progress = useMemo(() => {
    if (!track) return null;
    if (typeof track.progress === 'number' && track.progress >= 0) {
      const value = track.progress > 1 ? track.progress / 100 : track.progress;
      return Math.min(1, value);
    }
    if (track.elapsed !== null && track.duration) return Math.min(1, track.elapsed / track.duration);
    return null;
  }, [track]);

  const localBusy = audio.state === 'connecting' || audio.state === 'reconnecting';
  const localFailed = audio.state === 'unavailable';
  const localStop =
    audio.playing || (audio.state === 'station_off' && audio.intent !== 'idle');
  const stationStopped = station?.desired === 'stopped' || station?.status === 'off';
  const localLabel =
    stationStopped && !localStop
      ? 'Не в эфире'
      : audio.state === 'connecting'
        ? 'Подключение…'
        : audio.state === 'buffering'
          ? 'Буферизация…'
          : audio.state === 'reconnecting'
            ? 'Переподключение…'
            : audio.state === 'station_off'
              ? localStop
                ? 'Остановить прослушивание'
                : 'Не в эфире'
              : audio.state === 'blocked'
                ? 'Нажмите Play, чтобы продолжить'
                : audio.state === 'unavailable'
                  ? 'Поток недоступен'
                  : audio.state === 'playing'
                    ? 'Слушаете эфир'
                    : audio.canPlay
                      ? 'Слушать эфир'
                      : 'Прослушивание недоступно';

  const localClick = () => {
    if (localBusy) {
      audio.cancel();
      return;
    }
    if (localFailed || audio.state === 'blocked') {
      audio.reconnect();
      return;
    }
    if (localStop) {
      audio.stop();
      return;
    }
    void audio.toggle();
  };

  const playTitle = localStop ? 'Остановить прослушивание' : localLabel;
  const footerLabel = localStop
    ? 'Остановить прослушивание'
    : audio.canPlay
      ? 'Слушать эфир'
      : 'Прослушивание недоступно';

  const goToSlug = useCallback(
    (slug: string) => {
      if (!slug || slug === currentSlug) return;
      navigate(`/${encodeURIComponent(slug)}/`);
    },
    [currentSlug, navigate],
  );

  const goPrevious = useCallback(() => {
    if (visible.length === 0) return;
    if (currentIndex >= 0) {
      const previous = visible[(currentIndex - 1 + visible.length) % visible.length];
      if (previous) goToSlug(previous.slug);
    } else {
      const target = visible[visible.length - 1];
      if (target) goToSlug(target.slug);
    }
  }, [currentIndex, goToSlug, visible]);

  const goNext = useCallback(() => {
    if (visible.length === 0) return;
    if (currentIndex >= 0) {
      const next = visible[(currentIndex + 1) % visible.length];
      if (next) goToSlug(next.slug);
    } else {
      const target = visible[0];
      if (target) goToSlug(target.slug);
    }
  }, [currentIndex, goToSlug, visible]);

  const canCycle =
    visible.length > 1 || (isHiddenDirect && visible.length > 0);

  // Свайп по зоне обложки/трека на мобильных: только явный горизонтальный жест.
  const touchRef = useRef<{ x: number; y: number; id: number } | null>(null);
  const onTouchStart = (event: ReactTouchEvent<HTMLDivElement>) => {
    if (!canCycle || event.touches.length !== 1) {
      touchRef.current = null;
      return;
    }
    const target = event.target as HTMLElement | null;
    if (
      target?.closest(
        'button, a, input, select, textarea, [role="slider"], .volume, .play-fab',
      )
    ) {
      touchRef.current = null;
      return;
    }
    const touch = event.touches[0];
    if (!touch) return;
    touchRef.current = { x: touch.clientX, y: touch.clientY, id: touch.identifier };
  };
  const onTouchEnd = (event: ReactTouchEvent<HTMLDivElement>) => {
    const start = touchRef.current;
    touchRef.current = null;
    if (!start || !canCycle) return;
    const touch = Array.from(event.changedTouches).find((item) => item.identifier === start.id);
    if (!touch) return;
    const dx = touch.clientX - start.x;
    const dy = touch.clientY - start.y;
    if (Math.abs(dx) < 56 || Math.abs(dx) <= Math.abs(dy) * 1.4) return;
    if (dx < 0) goNext();
    else goPrevious();
  };

  const header = (
    <header className="public__top">
      <Logo />
      <div className="public__top-right">
        {station && (
          <StatusPill
            surface="public"
            status={station.desired === 'stopped' ? 'off' : station.status}
            reason={station.desired === 'stopped' ? 'stopped_by_owner' : station.reason}
          />
        )}
      </div>
    </header>
  );

  const footer = (
    <footer className="public__footer">
      <span>Vanilla Dream Radio</span>
      <span className="public__footer-right">
        <IconButton
          icon={Headphones}
          label={footerLabel}
          title={footerLabel}
          size="sm"
          className="public__footer-icon"
          onClick={localClick}
          disabled={!audio.canPlay && audio.intent === 'idle' && audio.state !== 'station_off'}
          loading={localBusy}
        />
        <Link to="/admin" className="public__footer-link">
          Панель управления
        </Link>
      </span>
    </footer>
  );

  const stationBar =
    currentSlug && !notFound ? (
      <div className="public-station-bar">
        {canCycle && (
          <button
            type="button"
            className="icon-btn icon-btn--md public-station-bar__arrow"
            aria-label="Предыдущая станция"
            title="Предыдущая станция"
            onClick={goPrevious}
          >
            <ChevronLeft size={18} aria-hidden="true" />
          </button>
        )}
        <StationSwitcher
          visible={visible}
          currentSlug={currentSlug}
          currentName={stationTitle}
          currentIcon={stationIcon}
          currentColor={stationColor}
          currentDescription={stationDescription}
          isHiddenDirect={isHiddenDirect}
          nowStatus={station?.status}
          onSelect={goToSlug}
        />
        {canCycle && (
          <button
            type="button"
            className="icon-btn icon-btn--md public-station-bar__arrow"
            aria-label="Следующая станция"
            title="Следующая станция"
            onClick={goNext}
          >
            <ChevronRight size={18} aria-hidden="true" />
          </button>
        )}
      </div>
    ) : null;

  if (isRoot && catalogLoading && catalog.length === 0 && !stationSlug) {
    return (
      <div className="public">
        <div className="public__glow" aria-hidden="true" />
        {header}
        <main className="public__main">
          <LoadingState label="Подключаемся к эфиру…" rows={3} />
        </main>
      </div>
    );
  }

  if (isRoot && catalogError && catalog.length === 0) {
    return (
      <div className="public">
        <div className="public__glow" aria-hidden="true" />
        {header}
        <main className="public__main">
          <div className="public__offline">
            <EmptyState
              icon={Headphones}
              title="Не удалось загрузить список радиостанций"
              description={catalogError}
              action={
                <button type="button" className="btn btn--primary btn--md" onClick={reloadCatalog}>
                  <span className="btn__label">Попробовать снова</span>
                </button>
              }
            />
          </div>
        </main>
        {footer}
      </div>
    );
  }

  if (isRoot && !catalogLoading && !catalogError && visible.length === 0 && !stationSlug) {
    return (
      <div className="public">
        <div className="public__glow" aria-hidden="true" />
        {header}
        <main className="public__main">
          <div className="public__offline">
            <EmptyState
              icon={Radio}
              title="Нет доступных радиостанций"
              description="Скоро здесь появятся эфиры."
            />
          </div>
        </main>
        {footer}
      </div>
    );
  }

  if (notFound) {
    return (
      <div className="public">
        <div className="public__glow" aria-hidden="true" />
        {header}
        <main className="public__main">
          <div className="public__offline">
            <EmptyState
              icon={Radio}
              title="Станция не найдена"
              description="Такой радиостанции нет или ссылка устарела."
              action={
                <Link className="btn btn--primary btn--md" to="/">
                  <span className="btn__label">К общему плееру</span>
                </Link>
              }
            />
          </div>
        </main>
        {footer}
      </div>
    );
  }

  if (loading && !now) {
    return (
      <div className="public">
        <div className="public__glow" aria-hidden="true" />
        {header}
        <main className="public__main">
          {stationBar}
          <LoadingState label="Подключаемся к эфиру…" rows={3} />
        </main>
      </div>
    );
  }

  if (error && !now) {
    return (
      <div className="public">
        <div className="public__glow" aria-hidden="true" />
        {header}
        <main className="public__main">
          {stationBar}
          <div className="public__offline">
            <EmptyState
              icon={Headphones}
              title="Эфир временно недоступен"
              description={error}
              action={
                <button type="button" className="btn btn--primary btn--md" onClick={reload}>
                  <span className="btn__label">Попробовать снова</span>
                </button>
              }
            />
          </div>
        </main>
        {footer}
      </div>
    );
  }

  if (!station && !now) {
    return (
      <div className="public">
        <div className="public__glow" aria-hidden="true" />
        {header}
        <main className="public__main">
          <div className="public__offline">
            <EmptyState
              icon={Radio}
              title="Нет доступных радиостанций"
              description="Выберите радиостанцию или попробуйте позже."
            />
          </div>
        </main>
        {footer}
      </div>
    );
  }

  const visibleTitle = stationStopped ? 'Не в эфире' : track ? track.title : statusView.label;

  return (
    <div className="public">
      <div className="public__glow" aria-hidden="true" />
      {header}

      <main className="public__main">
        {stationBar}

        <section
          className="public-hero public-hero--enter"
          aria-labelledby="now-title"
          key={currentSlug || 'root'}
          onTouchStart={onTouchStart}
          onTouchEnd={onTouchEnd}
        >
          <div className="public-hero__cover">
            <Cover
              src={track?.coverUrl}
              alt={track ? `Обложка: ${track.title}` : 'Обложка эфира'}
              size="hero"
              rounded="lg"
              placeholderLogo={<StationLogo icon={stationIcon} color={stationColor} size={92} />}
            />
          </div>

          <div className="public-hero__info">
            <h1 className="public-hero__title" id="now-title">
              {visibleTitle}
            </h1>
            <p className="public-hero__artist">
              {stationStopped ? statusView.detail : track?.artist ?? statusView.detail}
              {!stationStopped && track?.album ? (
                <span className="public-hero__album"> · {track.album}</span>
              ) : null}
            </p>

            {!stationStopped && track && progress !== null && (
              <div className="public-hero__progress">
                <ProgressBar value={progress} label="Прогресс текущего трека" />
                <div className="public-hero__times">
                  <span>{formatDuration(track.elapsed)}</span>
                  <span>{formatDuration(track.duration)}</span>
                </div>
              </div>
            )}

            {error && <p role="status">Не удалось обновить данные эфира. Показаны последние сведения.</p>}
            <MetaRow className="public-hero__meta">
              {sourceName && !stationStopped && <span className="meta-item">Источник: {sourceName}</span>}
              {station?.bitrate && !stationStopped ? (
                <span className="meta-item">{station.bitrate} кбит/с</span>
              ) : null}
              {now?.listeners.available && !stationStopped ? (
                <span className="meta-item">
                  {now.listeners.count ?? 0}{' '}
                  {pluralRu(now.listeners.count ?? 0, ['слушатель', 'слушателя', 'слушателей'])}
                </span>
              ) : !stationStopped ? (
                <span className="meta-item meta-item--muted">Статистика слушателей недоступна</span>
              ) : null}
              {now?.nextScheduleChange && !stationStopped && (
                <span className="meta-item">
                  Переключение: {formatUntil(now.nextScheduleChange.at)}
                  {now.nextScheduleChange.ruleName ? ` · ${now.nextScheduleChange.ruleName}` : ''}
                </span>
              )}
            </MetaRow>

            <div className="public-hero__controls">
              <button
                type="button"
                className={`play-fab ${audio.playing ? 'is-playing' : ''}`.trim()}
                onClick={localClick}
                disabled={!audio.canPlay && audio.intent === 'idle' && audio.state !== 'station_off'}
                aria-label={
                  localBusy
                    ? 'Отменить подключение'
                    : localFailed || audio.state === 'blocked'
                      ? 'Переподключиться к потоку'
                      : localStop
                        ? 'Остановить прослушивание'
                        : audio.canPlay
                          ? 'Слушать эфир'
                          : stationStopped
                            ? 'Не в эфире'
                            : 'Прослушивание недоступно'
                }
                title={playTitle}
              >
                {localBusy ? (
                  <X size={22} />
                ) : audio.state === 'station_off' && audio.intent !== 'idle' ? (
                  <Square size={20} />
                ) : localFailed ? (
                  <RotateCw size={22} />
                ) : audio.state === 'buffering' ? (
                  <Pause size={22} />
                ) : audio.playing ? (
                  <Square size={22} />
                ) : (
                  <Play size={24} />
                )}
              </button>
              <div className="public-hero__controls-text">
                <span className="public-hero__controls-title">{localLabel}</span>
              </div>
              <VolumeControl value={audio.volume} onChange={audio.setVolume} disabled={!audio.canPlay} />
            </div>

            {audio.error && (audio.state === 'blocked' || audio.state === 'unavailable') && (
              <InlineError message={audio.error} />
            )}
            {audio.state === 'reconnecting' && !audio.error && (
              <p className="public-hero__hint">Переподключаемся к потоку…</p>
            )}
            {!audio.canPlay && audio.intent === 'idle' && station?.desired === 'playing' && (
              <p className="public-hero__hint">{audio.unavailableReason}</p>
            )}
          </div>
        </section>

        <section className="public-section" aria-labelledby="links-title">
          <div className="public-section__head">
            <h2 id="links-title">Прямые ссылки для интернет-радиоплееров и совместимых приложений</h2>
          </div>
          {connectedViaReserve && (
            <p className="public-section__hint public-connection-note" role="status">
              Подключено через резервный адрес
            </p>
          )}
          {links.length > 0 || (station?.publicOrigins.length ?? 0) > 0 ? (
            <LinkList links={links} groups={linkGroups} />
          ) : (
            <EmptyState compact title="Ссылки недоступны" description="Сервер ещё не сообщил адреса трансляции." />
          )}
        </section>

        <section className="public-section" aria-labelledby="history-title">
          <div className="public-section__head">
            <h2 id="history-title">Недавно в эфире</h2>
          </div>
          {history.loading && !historyView ? (
            <LoadingState label="Загружаем историю…" rows={2} />
          ) : history.error && !historyView ? (
            <p className="public-section__hint">История временно недоступна.</p>
          ) : historyView && historyView.items.length > 0 ? (
            <ul className="public-history">
              {history.error && <li>Не удалось обновить историю.</li>}
              {historyView.items.map((entry, index) => (
                <li key={`${entry.trackId ?? entry.title}-${entry.startedAt ?? index}`} className="public-history__row">
                  <span className="public-history__time">{formatTime(entry.startedAt)}</span>
                  <span className="public-history__title">{entry.title}</span>
                  <span className="public-history__artist">{entry.artist ?? '—'}</span>
                </li>
              ))}
            </ul>
          ) : (
            <p className="public-section__hint">История пока пуста — эфир только начинается.</p>
          )}
        </section>
      </main>

      {footer}
    </div>
  );
}
