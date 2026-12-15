import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import type { CSSProperties, ReactNode } from 'react';
import { createPortal } from 'react-dom';
import { Link, useLocation, useNavigate } from 'react-router-dom';
import {
  Check,
  ChevronDown,
  Radio,
  RotateCw,
  Search,
} from 'lucide-react';
import { Logo } from '../components/Logo';
import { StationLogo } from '../components/StationLogo';
import { StatusPill } from '../components/StatusPill';
import { useAudio } from '../lib/audio';
import { useLive } from '../lib/live';
import { useMediaQuery } from '../lib/hooks';
import { describeStationStatus } from '../lib/status';
import type { NowStation, StationStatus, StationSummary } from '../lib/types';
import { PlayerBackground } from './player-artwork';
import { PlayerDeck } from './PlayerDeck';
import type { HeroModel } from './PlayerHeroCard';
import { DetailsSheet } from './DetailsSheet';
import { localPlaybackView } from './PlayerPlayback';
import { useSheetController } from './useSheetController';
import { buildArtworkDescriptor } from './player-utils';

function StationSwitcher({
  visible,
  currentSlug,
  currentName,
  currentIcon,
  currentColor,
  currentDescription,
  isHiddenDirect,
  nowStatus,
  sheetFull,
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
  sheetFull?: boolean;
  onSelect: (slug: string) => void;
}) {
  const [open, setOpen] = useState(false);
  const [query, setQuery] = useState('');
  const [menuStyle, setMenuStyle] = useState<CSSProperties>({});
  const rootRef = useRef<HTMLDivElement | null>(null);
  const buttonRef = useRef<HTMLButtonElement | null>(null);
  const menuRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    if (sheetFull && open) setOpen(false);
  }, [sheetFull, open]);

  // Меню рендерится в portal поверх hero/шторки, позиционируется от trigger
  // и не обрезается overflow/stacking-контекстом шапки или плеера.
  useLayoutEffect(() => {
    if (!open) return;
    const updatePosition = () => {
      const trigger = buttonRef.current;
      if (!trigger) return;
      const rect = trigger.getBoundingClientRect();
      const width = Math.max(220, Math.min(380, window.innerWidth - 24));
      const left = Math.max(
        12,
        Math.min(rect.left, Math.max(12, window.innerWidth - width - 12)),
      );
      const top = Math.min(rect.bottom + 6, Math.max(12, window.innerHeight - 160));
      const maxHeight = Math.max(160, Math.min(430, window.innerHeight - top - 12));
      setMenuStyle({
        position: 'fixed',
        top: Math.round(top),
        left: Math.round(left),
        width: Math.round(width),
        maxHeight: Math.round(maxHeight),
        zIndex: 100,
      });
    };
    updatePosition();
    window.addEventListener('resize', updatePosition);
    window.addEventListener('orientationchange', updatePosition);
    window.visualViewport?.addEventListener('resize', updatePosition);
    return () => {
      window.removeEventListener('resize', updatePosition);
      window.removeEventListener('orientationchange', updatePosition);
      window.visualViewport?.removeEventListener('resize', updatePosition);
    };
  }, [open]);

  useEffect(() => {
    if (!open) return;
    const onPointerDown = (event: MouseEvent | globalThis.TouchEvent) => {
      const target = event.target as Node;
      if (rootRef.current?.contains(target) || menuRef.current?.contains(target)) return;
      setOpen(false);
    };
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key !== 'Escape') return;
      event.stopPropagation();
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
        <StationLogo icon={currentIcon} color={currentColor} size={38} />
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

      {open && typeof document !== 'undefined' && createPortal(
        <div
          className="public-switcher__menu public-switcher__menu--portal"
          role="listbox"
          aria-label="Список радиостанций"
          ref={menuRef}
          style={menuStyle}
        >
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
                const status = describeStationStatus(
                  active && nowStatus ? (nowStatus as StationStatus) : station.status ?? 'unknown',
                  null,
                  'public',
                );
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
        </div>,
        document.body,
      )}
    </div>
  );
}

function StateBlock({
  title,
  description,
  action,
  busy = false,
  icon,
}: {
  title: string;
  description?: string | null;
  action?: ReactNode;
  busy?: boolean;
  icon?: ReactNode;
}) {
  return (
    <div className="player-state" role={busy ? 'status' : undefined} aria-live={busy ? 'polite' : undefined}>
      {busy ? (
        <span className="player-state__spinner" aria-hidden="true" />
      ) : (
        icon && <span className="player-state__icon" aria-hidden="true">{icon}</span>
      )}
      <h1 className="player-state__title">{title}</h1>
      {description && <p className="player-state__description">{description}</p>}
      {action && <div className="player-state__action">{action}</div>}
    </div>
  );
}

/**
 * Публичный плеер 2.1.0: полноэкранная композиция, deck станций и нижняя шторка.
 * Только чтение и локальное прослушивание; не управляет серверным эфиром.
 */
export function PublicPlayerPage() {
  const location = useLocation();
  const navigate = useNavigate();
  const live = useLive();
  const audio = useAudio();
  const reducedMotion = useMediaQuery('(prefers-reduced-motion: reduce)');
  const rootRef = useRef<HTMLDivElement | null>(null);
  const headerRef = useRef<HTMLElement | null>(null);
  const mainRef = useRef<HTMLElement | null>(null);
  const controller = useSheetController({ rootRef, reducedMotion });
  const { snap } = controller;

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
    queueRevision,
    historyRevision,
    feed,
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

  const station: NowStation | null = now?.station ?? null;
  const stationStopped = Boolean(
    station
      ? station.desired === 'stopped' || station.status === 'off'
      : stationInfo
        ? stationInfo.desired === 'stopped' || stationInfo.status === 'off'
        : false,
  );
  const track = station?.desired === 'playing' && !stationStopped ? now?.track ?? null : null;
  const stationTitle =
    stationInfo?.name ??
    station?.name ??
    (currentSlug ? currentSlug : 'Vanilla Dream Radio');
  const stationIcon = station?.icon ?? stationInfo?.icon ?? null;
  const stationColor = station?.color ?? stationInfo?.color ?? null;
  const stationDescription = station?.description ?? stationInfo?.description ?? null;

  const effectiveStatus: StationStatus = stationStopped
    ? 'off'
    : station?.status ?? (error && !station ? 'unknown' : stationInfo?.status ?? 'unknown');
  const effectiveReason = stationStopped
    ? 'stopped_by_owner'
    : station?.reason ?? null;
  const statusView = describeStationStatus(effectiveStatus, effectiveReason, 'public');
  const stale = Boolean(error && now);

  const artwork = useMemo(
    () =>
      buildArtworkDescriptor({
        station,
        stationInfo,
        slug: currentSlug,
        track,
        stopped: stationStopped,
      }),
    [station, stationInfo, currentSlug, track, stationStopped],
  );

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
      return Math.max(0, Math.min(1, value));
    }
    if (track.elapsed !== null && track.duration) {
      return Math.max(0, Math.min(1, track.elapsed / track.duration));
    }
    return null;
  }, [track]);

  const heroModel: HeroModel = useMemo(() => {
    const localView = localPlaybackView(audio, stationStopped);
    const isLoading = loading && !now;
    let title: string;
    let subtitle: string;
    if (isLoading && !stationInfo) {
      title = 'Подключаемся к эфиру…';
      subtitle = 'Получаем данные эфира.';
    } else if (isLoading && !station && !now) {
      title = 'Подключаемся к эфиру…';
      subtitle = stationTitle;
    } else if (stationStopped) {
      title = 'Не в эфире';
      subtitle = statusView.detail;
    } else if (statusView.tone === 'error') {
      // Ошибка эфира важнее устаревшего/последнего трека: слушатель не должен
      // видеть техническую причину или текущий трек как признак вещания.
      title = statusView.label;
      subtitle = statusView.detail;
    } else if (track) {
      title = track.title || 'Без названия';
      subtitle = track.artist || 'Без исполнителя';
    } else {
      title = statusView.label;
      subtitle = statusView.detail;
    }
    return {
      slug: currentSlug,
      stationName: stationTitle,
      artwork,
      title,
      subtitle,
      progress: track ? progress : null,
      localView,
      audioError: audio.error,
      audioHint: localView.hint,
      stationStopped,
      unavailable: !stationStopped && statusView.tone === 'error',
      loading: isLoading,
      error: stale ? error : null,
      stale,
    };
  }, [
    artwork,
    audio,
    currentSlug,
    error,
    loading,
    now,
    progress,
    stale,
    station,
    stationInfo,
    stationStopped,
    stationTitle,
    statusView.detail,
    statusView.label,
    statusView.tone,
    track,
  ]);

  // Full mode: hero/header inert, модальный фокус только внутри шторки.
  useEffect(() => {
    const full = snap === 'full';
    for (const element of [headerRef.current, mainRef.current]) {
      if (!element) continue;
      if (full) element.setAttribute('inert', '');
      else element.removeAttribute('inert');
    }
  }, [snap]);

  useEffect(() => {
    const root = rootRef.current;
    if (root) root.dataset.reducedMotion = reducedMotion ? '1' : '0';
  }, [reducedMotion]);

  const goToSlug = useCallback(
    (slug: string) => {
      if (!slug || slug === currentSlug) return;
      navigate(`/${encodeURIComponent(slug)}/`);
    },
    [currentSlug, navigate],
  );

  const rootCatalogLoading =
    isRoot && catalogLoading && catalog.length === 0 && !stationSlug && !currentSlug;
  const rootCatalogError =
    isRoot && catalogError && catalog.length === 0 && !stationSlug && !currentSlug;
  const rootEmpty =
    isRoot &&
    !catalogLoading &&
    !catalogError &&
    visible.length === 0 &&
    !currentSlug &&
    !stationInfo;
  const noStreamData = Boolean(error && !now && currentSlug && !notFound);
  const showPlayerDeck =
    !rootCatalogLoading &&
    !rootCatalogError &&
    !rootEmpty &&
    !notFound &&
    !noStreamData &&
    Boolean(currentSlug || station || now || stationInfo);
  const showSheet = Boolean(currentSlug) && !notFound && !noStreamData;
  const showStationSwitcher =
    Boolean(currentSlug) && !notFound && !rootEmpty && (Boolean(station || stationInfo) || visible.length > 0);
  const showStatusPill = Boolean(station || stationInfo) && !notFound;

  let mainContent: ReactNode;
  if (rootCatalogLoading) {
    mainContent = <StateBlock title="Подключаемся к эфиру…" busy />;
  } else if (rootCatalogError) {
    mainContent = (
      <StateBlock
        title="Не удалось загрузить список радиостанций"
        description={catalogError}
        action={
          <button type="button" className="btn btn--primary btn--md" onClick={reloadCatalog}>
            <span className="btn__label">Попробовать снова</span>
          </button>
        }
      />
    );
  } else if (rootEmpty) {
    mainContent = (
      <StateBlock
        icon={<Radio size={28} />}
        title="Пока нет радиостанций"
        description="Скоро здесь появятся эфиры."
        action={
          <Link className="btn btn--ghost btn--md" to="/admin">
            <span className="btn__label">Панель управления</span>
          </Link>
        }
      />
    );
  } else if (notFound) {
    mainContent = (
      <StateBlock
        icon={<Radio size={28} />}
        title="Станция не найдена"
        description="Такой радиостанции нет или ссылка устарела."
        action={
          <Link className="btn btn--primary btn--md" to="/">
            <span className="btn__label">К общему плееру</span>
          </Link>
        }
      />
    );
  } else if (noStreamData) {
    mainContent = (
      <StateBlock
        icon={<Radio size={28} />}
        title="Эфир временно недоступен"
        description={error}
        action={
          <button type="button" className="btn btn--primary btn--md" onClick={reload}>
            <RotateCw size={16} aria-hidden="true" />
            <span className="btn__label">Попробовать снова</span>
          </button>
        }
      />
    );
  } else if (!showPlayerDeck) {
    mainContent = (
      <StateBlock
        icon={<Radio size={28} />}
        title="Пока нет радиостанций"
        description="Скоро здесь появятся эфиры."
        action={
          <Link className="btn btn--ghost btn--md" to="/admin">
            <span className="btn__label">Панель управления</span>
          </Link>
        }
      />
    );
  } else {
    mainContent = (
      <div className="player__deck-shell">
        <PlayerDeck
          currentModel={heroModel}
          currentSlug={currentSlug}
          visible={visible}
          audio={audio}
          reducedMotion={reducedMotion}
          onSelectStation={goToSlug}
          sheetOpen={snap !== 'collapsed'}
        />
      </div>
    );
  }

  return (
    <div
      className="public player"
      ref={rootRef}
      data-reduced-motion={reducedMotion ? '1' : '0'}
    >
      <PlayerBackground descriptor={artwork} reducedMotion={reducedMotion} />
      <div className="player__bottom-vignette" aria-hidden="true" />

      <header className="public__top player__top" ref={headerRef}>
        <Logo />
        <div className="player__station-identity">
          {showStationSwitcher ? (
            <StationSwitcher
              visible={visible}
              currentSlug={currentSlug}
              currentName={stationTitle}
              currentIcon={stationIcon}
              currentColor={stationColor}
              currentDescription={stationDescription}
              isHiddenDirect={isHiddenDirect}
              nowStatus={station?.status ?? null}
              sheetFull={snap === 'full'}
              onSelect={goToSlug}
            />
          ) : null}
        </div>
        <div className="public__top-right player__top-right">
          {stale && <span className="player__stale-badge">Нет связи</span>}
          {connectedViaReserve && (
            <span className="public-connection-note player__connection-note" role="status">
              Подключено через резервный адрес
            </span>
          )}
          {showStatusPill && (
            <StatusPill
              surface="public"
              status={effectiveStatus}
              reason={effectiveReason}
            />
          )}
        </div>
      </header>

      <main className="player__main" ref={mainRef}>
        {mainContent}
      </main>

      {showSheet && (
        <DetailsSheet
          controller={controller}
          slug={currentSlug}
          station={station}
          stationInfo={stationInfo}
          now={now}
          track={track}
          stationStopped={stationStopped}
          statusView={statusView}
          audio={audio}
          publicOrigin={publicOrigin}
          workingOrigin={workingOrigin}
          connectionOrigin={connectionOrigin}
          noteWorkingOrigin={noteWorkingOrigin}
          originPool={originPool}
          queueRevision={queueRevision}
          historyRevision={historyRevision}
          feed={feed}
          stationTitle={stationTitle}
          stationIcon={stationIcon}
          stationColor={stationColor}
        />
      )}
    </div>
  );
}
