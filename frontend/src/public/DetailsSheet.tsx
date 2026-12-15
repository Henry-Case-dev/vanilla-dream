import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import type { KeyboardEvent as ReactKeyboardEvent } from 'react';
import {
  ChevronsDown,
  ChevronsUp,
  ExternalLink,
  History as HistoryIcon,
  Info,
  Link2,
  ListMusic,
} from 'lucide-react';
import type { AudioApi } from '../lib/audio';
import type { FeedState } from '../lib/live';
import {
  effectiveSourceName,
  formatDuration,
  formatTime,
  pluralRu,
} from '../lib/format';
import { describeStationStatus } from '../lib/status';
import type {
  HistoryEntry,
  NowPlaying,
  NowStation,
  NowTrack,
  PublicQueueItem,
  StationSummary,
} from '../lib/types';
import { StationLogo } from '../components/StationLogo';
import { CopyButton } from '../components/CopyButton';
import { ArtworkVisual } from './player-artwork';
import { LocalPlaybackButton } from './PlayerPlayback';
import { PlayerVolume } from './PlayerVolume';
import type { useSheetController } from './useSheetController';
import { usePublicHistory, usePublicQueue } from './useSheetData';
import { publicSheetLinkGroups, formatOriginHost, buildArtworkDescriptor } from './player-utils';
import type { SheetTab } from './player-utils';
import { resolveOriginRole } from '../lib/origins';
import type { OriginPool } from '../lib/origins';

const TAB_STORAGE_KEY = 'vd-radio:public-sheet-tab';
const SHEET_TABS: Array<{ key: SheetTab; label: string; Icon: typeof Link2 }> = [
  { key: 'links', label: 'Ссылки', Icon: Link2 },
  { key: 'queue', label: 'Очередь', Icon: ListMusic },
  { key: 'history', label: 'История', Icon: HistoryIcon },
  { key: 'about', label: 'О станции', Icon: Info },
];

function readStoredTab(): SheetTab {
  try {
    const raw = window.sessionStorage.getItem(TAB_STORAGE_KEY);
    if (raw === 'links' || raw === 'queue' || raw === 'history' || raw === 'about') return raw;
  } catch {
    /* приватный режим */
  }
  return 'links';
}

function TitleWithCover({
  descriptor,
  title,
  artist,
  meta,
  position,
  className = '',
}: {
  descriptor: Parameters<typeof ArtworkVisual>[0]['descriptor'];
  title: string;
  artist: string | null;
  meta?: string;
  position?: string;
  className?: string;
}) {
  return (
    <div className={`sheet-track-row ${className}`.trim()}>
      {position && <span className="sheet-track-row__position">{position}</span>}
      <span className="sheet-track-row__cover">
        <ArtworkVisual descriptor={descriptor} variant="thumb" />
      </span>
      <span className="sheet-track-row__text">
        <span className="sheet-track-row__title" title={title}>{title}</span>
        <span className="sheet-track-row__artist" title={artist ?? ''}>{artist || 'Без исполнителя'}</span>
      </span>
      {meta && <span className="sheet-track-row__meta">{meta}</span>}
    </div>
  );
}

function SheetLinksPanel({
  slug,
  station,
  stationStopped,
  metadataOrigin,
  audioOrigin,
  originPool,
}: {
  slug: string;
  station: NowStation | null;
  stationStopped: boolean;
  metadataOrigin: string;
  audioOrigin: string;
  originPool: OriginPool;
}) {
  const groups = useMemo(
    () => publicSheetLinkGroups(station, slug, { metadataOrigin, audioOrigin }, originPool),
    [station, slug, metadataOrigin, audioOrigin, originPool],
  );
  if (!station) {
    return (
      <div className="sheet-state">
        <p className="sheet-state__title">Ссылки ещё не получены</p>
        <p className="sheet-state__text">Дождитесь данных станции или повторите попытку позже.</p>
      </div>
    );
  }
  if (groups.length === 0) {
    return (
      <div className="sheet-state">
        <p className="sheet-state__title">Ссылки недоступны</p>
        <p className="sheet-state__text">Сервер ещё не сообщил адреса трансляции.</p>
      </div>
    );
  }
  const primaryGroups = groups.filter((group) => group.role !== 'reserve');
  const reserveGroups = groups.filter((group) => group.role === 'reserve');
  const connectedReserve = reserveGroups.some((group) => group.connected);
  const roleLabel = (role: 'primary' | 'reserve' | 'station') =>
    role === 'primary' ? 'Основной адрес' : role === 'reserve' ? 'Резервный адрес' : 'Адрес станции';
  const renderGroup = (group: (typeof groups)[number]) => (
    <div
      key={`${group.role}-${group.origin?.origin ?? group.label}`}
      className="link-group"
      data-origin-role={group.role}
      data-current-connection={group.connected ? 'true' : undefined}
    >
      <div className="link-group__head">
        <div className="link-group__role">{roleLabel(group.role)}</div>
        <div className="link-group__origin">{group.label}</div>
      </div>
      <div className="link-list">
        {group.links.map((link) => (
          <div
            key={`${link.key}-${link.url}`}
            className={`link-row ${link.key === 'mp3' ? 'link-row--primary' : ''}`.trim()}
          >
            <div className="link-row__text">
              <span className="link-row__label">{link.label}</span>
            </div>
            <span className="link-row__url" title={link.url}>{link.url}</span>
            <div className="link-row__actions">
              <CopyButton value={link.url} label={`Скопировать ${link.label}`} showLabel={link.key === 'mp3'} />
              <a
                className="icon-btn icon-btn--sm"
                href={link.url}
                target="_blank"
                rel="noreferrer noopener"
                aria-label={`Открыть ${link.label} в новой вкладке`}
                title="Открыть"
              >
                <ExternalLink size={14} aria-hidden="true" />
              </a>
            </div>
          </div>
        ))}
      </div>
    </div>
  );
  return (
    <div className="link-groups player-links">
      {stationStopped && (
        <p className="player-links__note">Эфир остановлен — ссылки остаются доступны.</p>
      )}
      {connectedReserve && (
        <p className="player-links__connected">Подключено через резервный адрес</p>
      )}
      {primaryGroups.map((group) => (
        <section key={`${group.role}-${group.origin?.origin ?? group.label}`} aria-label={roleLabel(group.role)}>
          {renderGroup(group)}
        </section>
      ))}
      {reserveGroups.length > 0 && (
        <details key="reserves" className="link-groups__details">
          <summary>Резервные ссылки</summary>
          {reserveGroups.map((group) => renderGroup(group))}
        </details>
      )}
      <footer className="public__footer player-links__footer">
        <span>Vanilla Dream Radio</span>
        <a className="public__footer-link" href="/admin">
          Панель управления
        </a>
      </footer>
    </div>
  );
}

function SheetQueuePanel({
  slug,
  station,
  stationInfo,
  stationStopped,
  now,
  track,
  publicOrigin,
  lastWorkingOrigin,
  noteMetadataOrigin,
  queueRevision,
  feed,
  active,
}: {
  slug: string;
  station: NowStation | null;
  stationInfo: StationSummary | null;
  stationStopped: boolean;
  now: NowPlaying | null;
  track: NowTrack | null;
  publicOrigin: string;
  lastWorkingOrigin: string;
  noteMetadataOrigin: (origin: string) => void;
  queueRevision: number | null;
  feed: FeedState;
  active: boolean;
}) {
  const queue = usePublicQueue({
    slug,
    active,
    station,
    stationStopped,
    publicOrigin,
    workingOrigin: lastWorkingOrigin,
    onOrigin: noteMetadataOrigin,
    queueRevision,
    feed,
  });
  if (stationStopped || queue.data?.stopped) {
    return (
      <div className="sheet-state">
        <p className="sheet-state__title">Эфир остановлен</p>
        <p className="sheet-state__text">Следующие треки появятся после запуска эфира.</p>
      </div>
    );
  }
  const currentDescriptor =
    station || stationInfo
      ? buildArtworkDescriptor({
          station,
          stationInfo,
          slug,
          track,
          stopped: stationStopped,
        })
      : null;
  const data = queue.data;
  const items: PublicQueueItem[] = data?.items ?? [];
  const coverDescriptor = (item: PublicQueueItem, index: number) => ({
    key: `${slug}|queue|${item.position}|${index}|${item.coverUrl ?? 'no-cover'}`,
    src: item.coverUrl,
    alt: '',
    stationName: station?.name ?? stationInfo?.name ?? slug,
    stationIcon: station?.icon ?? stationInfo?.icon ?? null,
    stationColor: station?.color ?? stationInfo?.color ?? null,
  });
  return (
    <div className="sheet-queue">
      {now?.track && track && currentDescriptor && (
        <div className="sheet-queue__current">
          <div className="sheet-section-label">Сейчас в эфире</div>
          <TitleWithCover
            descriptor={currentDescriptor}
            title={track.title}
            artist={track.artist}
            meta={formatDuration(track.duration)}
            className="sheet-track-row--current"
          />
        </div>
      )}
      {queue.loading && !data ? (
        <div className="sheet-state" role="status" aria-live="polite">
          <span className="player-sheet__spinner" aria-hidden="true" />
          <span>Загружаем очередь…</span>
        </div>
      ) : queue.error && !data ? (
        <div className="sheet-state sheet-state--error" role="alert">
          <p className="sheet-state__title">Очередь временно недоступна</p>
          <p className="sheet-state__text">{queue.error}</p>
          <button type="button" className="btn btn--secondary btn--sm" onClick={() => void queue.reload()}>
            <span className="btn__label">Повторить</span>
          </button>
        </div>
      ) : (
        <>
          {queue.error && data && (
            <div className="sheet-stale" role="status">
              <span>Не удалось обновить очередь. Показаны последние данные.</span>
              <button type="button" className="link-action" onClick={() => void queue.reload()}>
                Повторить
              </button>
            </div>
          )}
          {items.length === 0 ? (
            <div className="sheet-state">
              <p className="sheet-state__text">Следующие треки пока не запланированы.</p>
            </div>
          ) : (
            <>
              <div className="sheet-queue__list" role="list" aria-label="Следующие треки">
                {items.map((item, index) => (
                  <div role="listitem" key={`${item.position}-${item.title}-${index}`}>
                    <TitleWithCover
                      descriptor={coverDescriptor(item, index)}
                      position={`${item.position + 1}`}
                      title={item.title}
                      artist={item.artist}
                      meta={formatDuration(item.duration)}
                    />
                  </div>
                ))}
              </div>
              <p className="sheet-footnote">Порядок может измениться</p>
            </>
          )}
          {queue.refreshing && data && (
            <p className="sheet-footnote" role="status">Обновляем очередь…</p>
          )}
        </>
      )}
    </div>
  );
}

function SheetHistoryPanel({
  slug,
  station,
  stationInfo,
  publicOrigin,
  lastWorkingOrigin,
  noteMetadataOrigin,
  historyRevision,
  active,
}: {
  slug: string;
  station: NowStation | null;
  stationInfo: StationSummary | null;
  publicOrigin: string;
  lastWorkingOrigin: string;
  noteMetadataOrigin: (origin: string) => void;
  historyRevision: number | null;
  active: boolean;
}) {
  const history = usePublicHistory({
    slug,
    active,
    station,
    publicOrigin,
    workingOrigin: lastWorkingOrigin,
    onOrigin: noteMetadataOrigin,
    historyRevision,
  });
  const makeDescriptor = (entry: HistoryEntry, index: number) => ({
    key: `${slug}|history|${entry.id ?? entry.trackId ?? index}|${entry.coverUrl ?? 'no-cover'}`,
    src: entry.coverUrl,
    alt: '',
    stationName: station?.name ?? stationInfo?.name ?? slug,
    stationIcon: station?.icon ?? stationInfo?.icon ?? null,
    stationColor: station?.color ?? stationInfo?.color ?? null,
  });
  return (
    <section className="sheet-history" aria-labelledby="history-title">
      <h3 id="history-title" className="sheet-heading">Недавно в эфире</h3>
      {history.loading && history.items.length === 0 ? (
        <div className="sheet-state" role="status" aria-live="polite">
          <span className="player-sheet__spinner" aria-hidden="true" />
          <span>Загружаем историю…</span>
        </div>
      ) : history.error && history.items.length === 0 ? (
        <div className="sheet-state sheet-state--error" role="alert">
          <p className="sheet-state__title">История временно недоступна</p>
          <p className="sheet-state__text">{history.error}</p>
          <button type="button" className="btn btn--secondary btn--sm" onClick={() => void history.reload()}>
            <span className="btn__label">Повторить</span>
          </button>
        </div>
      ) : history.items.length === 0 ? (
        <div className="sheet-state">
          <p className="sheet-state__text">История пока пуста</p>
        </div>
      ) : (
        <>
          {history.error && (
            <div className="sheet-stale" role="status">
              <span>Не удалось обновить историю. Показаны последние данные.</span>
              <button type="button" className="link-action" onClick={() => void history.reload()}>
                Повторить
              </button>
            </div>
          )}
          <ul className="public-history">
            {history.items.map((entry, index) => (
              <li
                key={`${entry.id ?? entry.trackId ?? entry.title}-${entry.startedAt ?? index}`}
                className="public-history__row"
              >
                <span className="public-history__cover">
                  <ArtworkVisual descriptor={makeDescriptor(entry, index)} variant="thumb" />
                </span>
                <span className="public-history__time">{formatTime(entry.startedAt)}</span>
                <span className="public-history__title" title={entry.title}>{entry.title}</span>
                <span className="public-history__artist" title={entry.artist ?? ''}>{entry.artist || '—'}</span>
              </li>
            ))}
          </ul>
          {history.hasMore && (
            <button
              type="button"
              className="btn btn--ghost btn--sm sheet-history__more"
              disabled={history.loading || history.refreshing}
              onClick={history.loadMore}
            >
              <span className="btn__label">Показать ещё</span>
            </button>
          )}
        </>
      )}
    </section>
  );
}

function SheetAboutPanel({
  slug,
  station,
  stationInfo,
  now,
  stationStopped,
  statusView,
  metadataOrigin,
  audioOrigin,
  lastWorkingOrigin,
  originPool,
  stationTitle,
  stationIcon,
  stationColor,
}: {
  slug: string;
  station: NowStation | null;
  stationInfo: StationSummary | null;
  now: NowPlaying | null;
  stationStopped: boolean;
  statusView: ReturnType<typeof describeStationStatus>;
  metadataOrigin: string;
  audioOrigin: string;
  lastWorkingOrigin: string;
  originPool: OriginPool;
  stationTitle: string;
  stationIcon: string | null;
  stationColor: string | null;
}) {
  const description = station?.description ?? stationInfo?.description ?? null;
  const genre = station?.genre ?? stationInfo?.genre ?? null;
  const source = effectiveSourceName(now?.source);
  const listeners = now?.listeners;
  const listenerKnown = Boolean(listeners?.available && listeners.count !== null);
  const roleStation = station;
  const metadataRole = metadataOrigin
    ? resolveOriginRole(metadataOrigin, roleStation, originPool)
    : null;
  const audioRole = audioOrigin
    ? resolveOriginRole(audioOrigin, roleStation, originPool)
    : null;
  const roleSuffix = (role: 'primary' | 'reserve' | null) =>
    role === 'primary' ? ' · основной' : role === 'reserve' ? ' · резервный' : '';
  const statusLabel = stationStopped ? 'Эфир остановлен' : statusView.label;
  const statusDetail = stationStopped ? 'Вещание приостановлено.' : statusView.detail;
  return (
    <div
      className="station-about"
      data-metadata-origin={metadataOrigin}
      data-metadata-origin-role={metadataRole ?? ''}
      data-audio-origin={audioOrigin}
      data-audio-origin-role={audioRole ?? ''}
      data-last-working-origin={lastWorkingOrigin}
    >
      <div className="station-about__head">
        <StationLogo icon={stationIcon} color={stationColor} size={68} />
        <div className="station-about__title-text">
          <h3 className="sheet-heading station-about__name">{stationTitle}</h3>
          {genre && <p className="station-about__genre">{genre}</p>}
        </div>
      </div>
      {description && <p className="station-about__description">{description}</p>}
      <dl className="station-about__facts">
        <div className="station-about__fact">
          <dt>Состояние эфира</dt>
          <dd title={statusDetail}>{statusLabel}</dd>
        </div>
        {source && !stationStopped && (
          <div className="station-about__fact">
            <dt>Текущий источник</dt>
            <dd>{source}</dd>
          </div>
        )}
        {station?.bitrate && station.bitrate > 0 ? (
          <div className="station-about__fact">
            <dt>Битрейт</dt>
            <dd>{station.bitrate} кбит/с</dd>
          </div>
        ) : null}
        <div className="station-about__fact">
          <dt>Слушатели</dt>
          <dd>
            {listenerKnown
              ? `${listeners?.count ?? 0} ${pluralRu(listeners?.count ?? 0, ['слушатель', 'слушателя', 'слушателей'])}`
              : 'нет данных'}
          </dd>
        </div>
        {metadataOrigin && (
          <div
            className="station-about__fact"
            data-origin-kind="metadata"
            data-origin-role={metadataRole ?? undefined}
            data-metadata-origin={metadataOrigin}
            data-current-connection="true"
          >
            <dt>Метаданные</dt>
            <dd>
              {formatOriginHost(metadataOrigin)}
              {roleSuffix(metadataRole)}
            </dd>
          </div>
        )}
        {audioOrigin && (
          <div
            className="station-about__fact"
            data-origin-kind="audio"
            data-origin-role={audioRole ?? undefined}
            data-audio-origin={audioOrigin}
            data-current-connection="true"
          >
            <dt>Аудиопоток</dt>
            <dd>
              {formatOriginHost(audioOrigin)}
              {roleSuffix(audioRole)}
            </dd>
          </div>
        )}
      </dl>
      <p className="sheet-footnote station-about__slug">Адрес станции: /{encodeURIComponent(slug)}/</p>
    </div>
  );
}

export function DetailsSheet({
  controller,
  slug,
  station,
  stationInfo,
  now,
  track,
  stationStopped,
  statusView,
  audio,
  publicOrigin,
  lastWorkingOrigin,
  metadataOrigin,
  audioOrigin,
  noteMetadataOrigin,
  originPool,
  queueRevision,
  historyRevision,
  feed,
  stationTitle,
  stationIcon,
  stationColor,
}: {
  controller: ReturnType<typeof useSheetController>;
  slug: string;
  station: NowStation | null;
  stationInfo: StationSummary | null;
  now: NowPlaying | null;
  track: NowTrack | null;
  stationStopped: boolean;
  statusView: ReturnType<typeof describeStationStatus>;
  audio: AudioApi;
  publicOrigin: string;
  lastWorkingOrigin: string;
  metadataOrigin: string;
  audioOrigin: string;
  noteMetadataOrigin: (origin: string) => void;
  originPool: OriginPool;
  queueRevision: number | null;
  historyRevision: number | null;
  feed: FeedState;
  stationTitle: string;
  stationIcon: string | null;
  stationColor: string | null;
}) {
  const { snap, canHalf, handleRef, onGrabPointerDown, onHandleClick, toggleFull, closeSheet } = controller;
  const sheetOpen = snap !== 'collapsed';
  const [tab, setTabState] = useState<SheetTab>(readStoredTab);
  const panelRef = useRef<HTMLDivElement | null>(null);
  const contentRef = useRef<HTMLDivElement | null>(null);
  const scrollRef = useRef<HTMLDivElement | null>(null);
  const previousSnapRef = useRef(snap);
  const openerRef = useRef<HTMLElement | null>(null);
  const tabRefs = useRef(new Map<SheetTab, HTMLButtonElement>());

  const setTab = useCallback((next: SheetTab) => {
    setTabState(next);
    try {
      window.sessionStorage.setItem(TAB_STORAGE_KEY, next);
    } catch {
      /* приватный режим */
    }
  }, []);

  // Collapsed content не focusable и скрыт от accessibility tree.
  useEffect(() => {
    const content = contentRef.current;
    if (!content) return;
    if (snap === 'collapsed') {
      content.setAttribute('inert', '');
      content.setAttribute('aria-hidden', 'true');
    } else {
      content.removeAttribute('inert');
      content.removeAttribute('aria-hidden');
    }
  }, [snap]);

  // Сброс scroll при смене станции или раздела; обновление данных не сбрасывает.
  useEffect(() => {
    const scroll = scrollRef.current;
    if (scroll) scroll.scrollTop = 0;
  }, [slug, tab]);

  // Focus: full modal focus, возврат фокуса при сворачивании.
  useEffect(() => {
    const previous = previousSnapRef.current;
    previousSnapRef.current = snap;
    const panel = panelRef.current;
    if (snap === 'full' && previous !== 'full') {
      const active = document.activeElement as HTMLElement | null;
      if (active && !panel?.contains(active)) openerRef.current = active;
      const frame = window.requestAnimationFrame(() => {
        panel?.focus({ preventScroll: true });
      });
      return () => window.cancelAnimationFrame(frame);
    }
    if (snap !== 'full' && previous === 'full') {
      const target = openerRef.current;
      const frame = window.requestAnimationFrame(() => {
        if (target && target.isConnected && !panel?.contains(target)) {
          target.focus({ preventScroll: true });
        } else {
          handleRef.current?.focus({ preventScroll: true });
        }
      });
      return () => window.cancelAnimationFrame(frame);
    }
    if (snap === 'collapsed' && previous !== 'collapsed') {
      const active = document.activeElement as HTMLElement | null;
      const shouldRestore = Boolean(active && panel?.contains(active)) || previous === 'full';
      if (shouldRestore) {
        const frame = window.requestAnimationFrame(() => {
          handleRef.current?.focus({ preventScroll: true });
        });
        return () => window.cancelAnimationFrame(frame);
      }
    }
    return undefined;
  }, [snap, handleRef]);

  // Escape закрывает раскрытую шторку; full mode — focus trap.
  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape' && !event.defaultPrevented) {
        if (document.querySelector('.public-switcher__menu')) return;
        if (document.querySelector('.player-volume__popover')) return;
        if (snap !== 'collapsed') {
          event.preventDefault();
          closeSheet();
        }
        return;
      }
      if (snap !== 'full' || event.key !== 'Tab') return;
      const panel = panelRef.current;
      if (!panel) return;
      const focusables = Array.from(
        panel.querySelectorAll<HTMLElement>(
          'button:not([disabled]), a[href], input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])',
        ),
      ).filter((element) => element.offsetParent !== null && !element.closest('[inert]'));
      if (focusables.length === 0) {
        event.preventDefault();
        panel.focus({ preventScroll: true });
        return;
      }
      const first = focusables[0];
      const last = focusables[focusables.length - 1];
      if (!first || !last) return;
      const active = document.activeElement as HTMLElement | null;
      if (event.shiftKey) {
        if (!active || active === first || !panel.contains(active)) {
          event.preventDefault();
          last.focus();
        }
      } else if (!active || active === last || !panel.contains(active)) {
        event.preventDefault();
        first.focus();
      }
    };
    document.addEventListener('keydown', onKeyDown);
    return () => document.removeEventListener('keydown', onKeyDown);
  }, [closeSheet, snap]);

  const onTabKeyDown = (event: ReactKeyboardEvent<HTMLButtonElement>, index: number) => {
    let nextIndex: number | null = null;
    if (event.key === 'ArrowRight') nextIndex = (index + 1) % SHEET_TABS.length;
    else if (event.key === 'ArrowLeft') nextIndex = (index - 1 + SHEET_TABS.length) % SHEET_TABS.length;
    else if (event.key === 'Home') nextIndex = 0;
    else if (event.key === 'End') nextIndex = SHEET_TABS.length - 1;
    if (nextIndex === null) return;
    event.preventDefault();
    const nextTab = SHEET_TABS[nextIndex];
    if (!nextTab) return;
    setTab(nextTab.key);
    window.requestAnimationFrame(() => tabRefs.current.get(nextTab.key)?.focus());
  };

  const headerTrack =
    stationStopped
      ? 'Эфир остановлен'
      : statusView.tone === 'error'
        ? statusView.label
        : track
          ? `${track.title}${track.artist ? ` — ${track.artist}` : ''}`
          : statusView.label;
  const panelRole = snap === 'full' ? 'dialog' : 'region';

  return (
    <aside
      className={`player-sheet player-sheet--${snap}`}
      ref={panelRef}
      data-sheet="true"
      data-sheet-tab={tab}
      data-can-half={canHalf ? 'true' : 'false'}
      role={panelRole}
      aria-modal={snap === 'full' ? 'true' : undefined}
      aria-label="Подробности станции"
      tabIndex={-1}
    >
      <div className="player-sheet__surface" aria-hidden="true" />
      <div className="player-sheet__inner">
        <div
          className="player-sheet__grab"
          onPointerDown={onGrabPointerDown}
        >
          <button
            ref={handleRef}
            type="button"
            className="player-sheet__handle"
            aria-label={snap === 'collapsed' ? 'Открыть подробности' : 'Свернуть подробности'}
            aria-expanded={sheetOpen}
            aria-controls="player-sheet-content"
            onClick={onHandleClick}
          >
            <span className="player-sheet__handle-bar" aria-hidden="true" />
          </button>
          {sheetOpen && (
            <button
              type="button"
              className="icon-btn icon-btn--sm player-sheet__expand"
              aria-label={snap === 'full' ? 'Свернуть до половины' : 'Развернуть подробности'}
              title={snap === 'full' ? 'Свернуть до половины' : 'Развернуть подробности'}
              onClick={toggleFull}
            >
              {snap === 'full' ? (
                <ChevronsDown size={18} aria-hidden="true" />
              ) : (
                <ChevronsUp size={18} aria-hidden="true" />
              )}
            </button>
          )}
        </div>

        <div className="player-sheet__content" id="player-sheet-content" ref={contentRef}>
          {sheetOpen && (
            <div className="player-sheet__header">
              <StationLogo icon={stationIcon} color={stationColor} size={38} />
              <div className="player-sheet__header-text">
                <span className="player-sheet__header-name">{stationTitle}</span>
                <span className="player-sheet__header-track" title={headerTrack}>{headerTrack}</span>
              </div>
              <div className="player-sheet__header-actions">
                <LocalPlaybackButton audio={audio} stationStopped={stationStopped} compact />
                <PlayerVolume
                  volume={audio.volume}
                  onChange={audio.setVolume}
                  disabled={!audio.canPlay && audio.intent === 'idle'}
                  compact
                />
              </div>
            </div>
          )}

          <div className="player-sheet__tabs" role="tablist" aria-label="Разделы подробностей">
            {SHEET_TABS.map(({ key, label, Icon }, index) => {
              const active = key === tab;
              return (
                <button
                  key={key}
                  ref={(element) => {
                    if (element) tabRefs.current.set(key, element);
                    else tabRefs.current.delete(key);
                  }}
                  type="button"
                  role="tab"
                  id={`player-sheet-tab-${key}`}
                  aria-selected={active}
                  aria-controls={`player-sheet-panel-${key}`}
                  tabIndex={active ? 0 : -1}
                  className={`player-sheet__tab ${active ? 'is-active' : ''}`.trim()}
                  onClick={() => setTab(key)}
                  onKeyDown={(event) => onTabKeyDown(event, index)}
                >
                  <Icon size={16} aria-hidden="true" />
                  <span>{label}</span>
                </button>
              );
            })}
          </div>

          <div
            className="player-sheet__body"
            id={`player-sheet-panel-${tab}`}
            role="tabpanel"
            aria-labelledby={`player-sheet-tab-${tab}`}
            tabIndex={0}
            ref={scrollRef}
          >
            {tab === 'links' && (
              <SheetLinksPanel
                key={`links-${slug}`}
                slug={slug}
                station={station}
                stationStopped={stationStopped}
                metadataOrigin={metadataOrigin}
                audioOrigin={audioOrigin}
                originPool={originPool}
              />
            )}
            {tab === 'queue' && (
              <SheetQueuePanel
                key={`queue-${slug}`}
                slug={slug}
                station={station}
                stationInfo={stationInfo}
                stationStopped={stationStopped}
                now={now}
                track={track}
                publicOrigin={publicOrigin}
                lastWorkingOrigin={lastWorkingOrigin}
                noteMetadataOrigin={noteMetadataOrigin}
                queueRevision={queueRevision}
                feed={feed}
                active={sheetOpen && tab === 'queue'}
              />
            )}
            {tab === 'history' && (
              <SheetHistoryPanel
                key={`history-${slug}`}
                slug={slug}
                station={station}
                stationInfo={stationInfo}
                publicOrigin={publicOrigin}
                lastWorkingOrigin={lastWorkingOrigin}
                noteMetadataOrigin={noteMetadataOrigin}
                historyRevision={historyRevision}
                active={sheetOpen && tab === 'history'}
              />
            )}
            {tab === 'about' && (
              <SheetAboutPanel
                key={`about-${slug}`}
                slug={slug}
                station={station}
                stationInfo={stationInfo}
                now={now}
                stationStopped={stationStopped}
                statusView={statusView}
                metadataOrigin={metadataOrigin}
                audioOrigin={audioOrigin}
                lastWorkingOrigin={lastWorkingOrigin}
                originPool={originPool}
                stationTitle={stationTitle}
                stationIcon={stationIcon}
                stationColor={stationColor}
              />
            )}
          </div>
        </div>
      </div>
    </aside>
  );
}
