import { useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { Link } from 'react-router-dom';
import {
  ArrowUpToLine,
  ChevronDown,
  ChevronUp,
  GripVertical,
  Link2,
  ListMusic,
  Shuffle,
  Trash2,
} from 'lucide-react';
import { PageHeader, Panel, ProgressBar, Button, IconButton, Chip, MetaRow } from '../components/ui';
import { Cover } from '../components/Cover';
import { StatusPill } from '../components/StatusPill';
import { LinkList } from '../components/LinkList';
import { EmptyState, ErrorState, LoadingState } from '../components/States';
import { ConfirmDialog } from '../components/Modal';
import { SourceControl } from '../components/SourceControl';
import { effectiveSourceName } from '../lib/format';
import { BroadcastAction } from '../components/BroadcastAction';
import { OverviewOnboarding } from '../components/OverviewOnboarding';
import { useToast } from '../components/Toasts';
import { useLive } from '../lib/live';
import { useStationLifecycle } from '../lib/station-lifecycle';
import { usePlaylistSettings } from '../lib/playlist-settings';
import { useResource, useTick } from '../lib/hooks';
import { api, ApiError, errorMessage, linksByOrigin } from '../lib/api';
import {
  formatBytes,
  formatCount,
  formatDuration,
  formatRelativeMoment,
  formatTime,
  sourceDisplayName,
  sourceKindLabel,
  tracksLabel,
} from '../lib/format';
import { describeStationStatus } from '../lib/status';
import { compactDiagnosticIds } from '../lib/service-diagnostics';
import { useDataChanged } from '../lib/refresh';
import { ManualOverrideBanner } from '../components/ManualOverrideBanner';
import type { HistoryEntry, PassRemainderItem, PublicOrigin, QueueItem } from '../lib/types';

function Metric({
  label,
  value,
  hint,
}: {
  label: string;
  value: string;
  hint?: string;
}) {
  return (
    <div className="metric">
      <div className="metric__text">
        <span className="metric__label">{label}</span>
        <span className="metric__value">{value}</span>
        {hint && <span className="metric__hint">{hint}</span>}
      </div>
    </div>
  );
}

function queueSourceLabel(item: QueueItem): string {
  if (item.manual || item.sourceKind === 'manual') return 'Ручная вставка';
  if (item.sourceKind === 'override') return 'Временное переключение';
  if (item.sourceKind === 'library' || item.sourceLabel === 'library') return 'Вся медиатека';
  if (item.sourceKind === 'rotation') return 'Ротация';
  if (item.sourceKind === 'schedule') return item.sourceLabel || 'Расписание';
  if (item.sourceKind === 'playlist') {
    return item.sourceLabel || sourceDisplayName({ kind: 'playlist', name: item.sourceLabel }) || 'Плейлист';
  }
  return item.sourceLabel || (item.sourceKind ? sourceKindLabel(item.sourceKind) : 'Источник');
}

function QueueRow({
  item,
  index,
  total,
  current = false,
  timeZone,
  busy,
  onMove,
  onMoveNext,
  onRemove,
  dragFrom,
  onDragFrom,
  onDropAt,
  dropIndex,
  setDropIndex,
}: {
  item: QueueItem;
  index: number;
  total: number;
  current?: boolean;
  timeZone?: string;
  busy: boolean;
  onMove: (id: string, target: number) => void;
  onMoveNext: (id: string) => void;
  onRemove: (item: QueueItem) => void;
  dragFrom: number | null;
  onDragFrom: (index: number | null) => void;
  onDropAt: (index: number) => void;
  dropIndex: number | null;
  setDropIndex: (index: number | null) => void;
}) {
  const canDrag = !current && !busy;
  return (
    <div
      className={`queue-row ${current ? 'queue-row--current' : ''} ${
        dropIndex === index && !current ? 'is-drop-target' : ''
      }`.trim()}
      draggable={canDrag}
      onDragStart={(event) => {
        if (!canDrag) return;
        event.dataTransfer.effectAllowed = 'move';
        onDragFrom(index);
      }}
      onDragEnd={() => {
        onDragFrom(null);
        setDropIndex(null);
      }}
      onDragOver={(event) => {
        if (!canDrag || dragFrom === null) return;
        event.preventDefault();
        if (dropIndex !== index) setDropIndex(index);
      }}
      onDrop={(event) => {
        if (!canDrag || dragFrom === null) return;
        event.preventDefault();
        onDropAt(index);
      }}
    >
      <span className="queue-row__index">
        {current ? 'Сейчас' : canDrag ? <GripVertical size={12} className="queue-row__grip" aria-hidden="true" /> : null}
        {!current && index + 1}
      </span>
      <Cover src={item.track?.coverUrl} alt={item.track ? `Обложка: ${item.track.title}` : 'Обложка'} size="xs" />
      <div className="queue-row__text">
        <span className="queue-row__title">{item.track?.title ?? 'Трек удалён'}</span>
        <span className="queue-row__sub">
          {item.track?.artist ?? '—'} · {queueSourceLabel(item)}
        </span>
      </div>
      <span className="queue-row__time">
        {item.estimatedStart ? formatTime(item.estimatedStart, timeZone) : '—'}
      </span>
      {!current && (
        <div className="queue-row__actions">
          <IconButton
            icon={ChevronUp}
            label="Переместить выше"
            title="Переместить выше"
            size="sm"
            disabled={busy || index === 0}
            onClick={() => onMove(item.id, index - 1)}
          />
          <IconButton
            icon={ChevronDown}
            label="Переместить ниже"
            title="Переместить ниже"
            size="sm"
            disabled={busy || index === total - 1}
            onClick={() => onMove(item.id, index + 1)}
          />
          <IconButton
            icon={ArrowUpToLine}
            label="Поставить следующим"
            title="Поставить следующим"
            size="sm"
            disabled={busy || index === 0}
            onClick={() => onMoveNext(item.id)}
          />
          <IconButton
            icon={Trash2}
            label="Убрать из очереди"
            title="Убрать из очереди"
            size="sm"
            tone="danger"
            disabled={busy}
            onClick={() => onRemove(item)}
          />
        </div>
      )}
    </div>
  );
}

function HistoryList({ entries }: { entries: HistoryEntry[] }) {
  if (entries.length === 0) {
    return <EmptyState compact title="История пуста" description="Записи появятся после первых треков в эфире." />;
  }
  return (
    <ul className="history-list">
      <li className="history-row history-row--head" aria-hidden="true">
        <span className="history-row__time">Время</span>
        <span className="history-row__title">Трек</span>
        <span className="history-row__artist">Исполнитель</span>
        <span className="history-row__source">Источник</span>
      </li>
      {entries.map((entry, index) => (
        <li key={`${entry.trackId ?? entry.title}-${entry.startedAt ?? index}`} className="history-row">
          <span className="history-row__time">{formatTime(entry.startedAt)}</span>
          <span className="history-row__title">{entry.title}</span>
          <span className="history-row__artist">{entry.artist ?? '—'}</span>
          <span className="history-row__source">
            {entry.sourceKind ? sourceKindLabel(entry.sourceKind) : '—'}
          </span>
        </li>
      ))}
    </ul>
  );
}

function RemainderRow({ item }: { item: PassRemainderItem }) {
  return (
    <div className="pass-remainder__row">
      <Cover
        src={item.track.coverUrl}
        alt={item.track ? `Обложка: ${item.track.title}` : 'Обложка'}
        size="xs"
      />
      <div className="pass-remainder__text">
        <span className="pass-remainder__track-title">{item.track.title}</span>
        <span className="pass-remainder__sub">{item.track.artist ?? '—'}</span>
      </div>
      <span className="pass-remainder__time">{formatDuration(item.track.duration)}</span>
    </div>
  );
}

const REMAINDER_PAGE = 40;
/** Backend caps a single remainder page; never request more. */
const REMAINDER_MAX_LIMIT = 200;

/** Append new rows without duplicating a track already loaded from another page. */
function mergeRemainderItems(
  current: PassRemainderItem[],
  incoming: PassRemainderItem[],
): PassRemainderItem[] {
  if (incoming.length === 0) return current;
  const seen = new Set(current.map((item) => item.trackId));
  const merged = [...current];
  for (const item of incoming) {
    if (seen.has(item.trackId)) continue;
    seen.add(item.trackId);
    merged.push(item);
  }
  return merged;
}

export function OverviewPage() {
  const { now, loading, error, reload, queueRevision, historyRevision, stationSlug, stationInfo } = useLive();
  const lifecycle = useStationLifecycle();
  const toast = useToast();
  const settingsStore = usePlaylistSettings();
  useTick(30000);

  const queue = useResource(() => api.admin.queue.get(), [], { pollMs: 30000 });
  const links = useResource(api.admin.links, []);
  const history = useResource(() => api.admin.history(8), [], { pollMs: 60000 });
  const library = useResource(() => api.admin.tracks.list({ limit: 1 }), [], { pollMs: 60000 });
  const settings = useResource(() => api.admin.settings.get(), []);

  const [busyQueue, setBusyQueue] = useState(false);
  const [clearManualOpen, setClearManualOpen] = useState(false);
  const [dragFrom, setDragFrom] = useState<number | null>(null);
  const [dropIndex, setDropIndex] = useState<number | null>(null);

  const [remainderOpen, setRemainderOpen] = useState(false);
  const [remainderItems, setRemainderItems] = useState<PassRemainderItem[]>([]);
  const [remainderTotal, setRemainderTotal] = useState(0);
  const [remainderNextOffset, setRemainderNextOffset] = useState(0);
  const [remainderRepeatOne, setRemainderRepeatOne] = useState(false);
  const [remainderLoading, setRemainderLoading] = useState(false);
  const [remainderError, setRemainderError] = useState<string | null>(null);
  const remainderViewportRef = useRef<HTMLDivElement | null>(null);
  const remainderScrollRef = useRef(0);
  const remainderOpenRef = useRef(false);
  const remainderItemsRef = useRef<PassRemainderItem[]>([]);
  const remainderNextOffsetRef = useRef(0);
  const remainderRequestRef = useRef(0);
  const remainderMountedRef = useRef(true);
  remainderOpenRef.current = remainderOpen;
  remainderItemsRef.current = remainderItems;
  remainderNextOffsetRef.current = remainderNextOffset;

  useEffect(() => {
    remainderMountedRef.current = true;
    return () => {
      remainderMountedRef.current = false;
    };
  }, []);

  const timeZone = settings.data?.timezone ?? undefined;
  const station = now?.station ?? null;
  const track = now?.track ?? null;
  const controlKind = lifecycle.control.kind;
  const unknownState =
    controlKind === 'unknown' || controlKind === 'forbidden' || controlKind === 'missing';
  const stationStopped = !unknownState && (controlKind === 'stopped' || controlKind === 'empty_source');
  const maintenance = controlKind === 'maintenance';
  const starting = controlKind === 'starting' || controlKind === 'stopping';
  const displayStatus = lifecycle.displayStatus;
  const displayReason = lifecycle.displayReason;
  const statusView = lifecycle.statusView ?? describeStationStatus('unknown', null);
  const statusError = displayStatus === 'error';
  const errorLastError = statusError
    ? lifecycle.errorLastError ?? (settings.data?.engineLastError || null)
    : null;
  const errorIds = statusError
    ? lifecycle.errorIds ??
      compactDiagnosticIds(
        settings.data?.engineLastErrorId || null,
        settings.data?.engineLastErrorCorrelationId || null,
      )
    : null;
  // На Обзоре основной постоянный inline-источник ошибки — блок действия:
  // BroadcastAction для broadcast, SourceControl для source. Hero и шапка в
  // этом случае показывают только краткий статус/причину без второго блока и
  // повторного ID. Если lifecycle.error нет (серверный статус error сам по
  // себе), диагностику с ID показывает компактный hero-блок.
  const actionErrorShown =
    Boolean(lifecycle.error && lifecycle.error.scope === 'broadcast') &&
    !lifecycle.forbidden &&
    !lifecycle.missing &&
    controlKind !== 'forbidden' &&
    controlKind !== 'missing';
  const sourceErrorShown = lifecycle.error?.scope === 'source';
  const primaryInlineErrorShown = actionErrorShown || sourceErrorShown;
  const primaryErrorHasIds = Boolean(
    lifecycle.error && lifecycle.error.diagnosticIds.length > 0,
  );
  const heroErrorVisible =
    statusError && !primaryInlineErrorShown && Boolean(errorLastError || errorIds);
  const headerFallbackIds =
    primaryInlineErrorShown && !primaryErrorHasIds && errorIds ? errorIds : null;
  const recoveryNote = lifecycle.recoveryNote;
  const state = lifecycle.state;
  const program = settingsStore.get(state?.programPlaylistId ?? null);
  const repeatOne = program?.repeatMode === 'one';
  const activeSource = state?.effectiveSource ?? station?.effectiveSource ?? null;
  const overrideActive = Boolean(state?.override?.active ?? station?.override?.active);
  const asideSource =
    !overrideActive && state?.mode !== 'auto' ? effectiveSourceName(activeSource) : null;
  const statusMode = unknownState || statusError || maintenance || starting || stationStopped;
  const trackActive = Boolean(track) && !statusMode;
  const heroIcon = stationInfo?.icon ?? station?.icon ?? null;
  const heroColor = stationInfo?.color ?? station?.color ?? null;

  const snapshotRemainder = queue.data?.remainder ?? null;
  const collapsedRemainderTotal = snapshotRemainder?.total ?? 0;
  const remainderVisibleTotal = remainderOpen ? remainderTotal : collapsedRemainderTotal;
  const remainderLoadedAll = remainderTotal > 0 && remainderItems.length >= remainderTotal;
  const remainderHasMore = remainderOpen && remainderNextOffset < remainderTotal;
  const remainderCountLabel =
    remainderTotal === 0
      ? '0 треков'
      : remainderLoadedAll
        ? tracksLabel(remainderTotal)
        : `Показано ${formatCount(remainderItems.length)} из ${formatCount(remainderTotal)}`;

  const loadRemainderPage = async (
    offset: number,
    options: { replace?: boolean; silent?: boolean } = {},
  ) => {
    const { replace = false, silent = false } = options;
    const requestId = ++remainderRequestRef.current;
    if (!silent) setRemainderLoading(true);
    setRemainderError(null);
    const limit = Math.min(REMAINDER_PAGE, REMAINDER_MAX_LIMIT);
    try {
      const page = await api.admin.queue.remainder(offset, limit);
      if (!remainderMountedRef.current || requestId !== remainderRequestRef.current) return;
      setRemainderTotal(page.total);
      setRemainderRepeatOne(page.repeatOne);
      setRemainderItems((current) =>
        replace ? mergeRemainderItems([], page.items) : mergeRemainderItems(current, page.items),
      );
      setRemainderNextOffset(offset + (page.limit ?? limit));
    } catch (caught) {
      if (!remainderMountedRef.current || requestId !== remainderRequestRef.current) return;
      // The queue snapshot already carries the first page. If the dedicated
      // endpoint fails, keep those rows visible instead of dropping them.
      if (replace && offset === 0 && snapshotRemainder && snapshotRemainder.items.length > 0) {
        setRemainderItems(mergeRemainderItems([], snapshotRemainder.items));
        setRemainderTotal(snapshotRemainder.total);
        setRemainderRepeatOne(snapshotRemainder.repeatOne);
        setRemainderNextOffset(snapshotRemainder.items.length);
      }
      setRemainderError(errorMessage(caught));
    } finally {
      if (remainderMountedRef.current && requestId === remainderRequestRef.current) {
        setRemainderLoading(false);
      }
    }
  };

  // Обновляет уже загруженный диапазон, не сбрасывая раскрытие и scroll.
  const refreshRemainder = async (silent = true) => {
    if (!remainderOpenRef.current) return;
    // Не отменяем пользовательскую загрузку страницы фоновым обновлением.
    if (silent && remainderLoading) return;
    const target = Math.max(remainderItemsRef.current.length, REMAINDER_PAGE);
    const requestId = ++remainderRequestRef.current;
    if (!silent) setRemainderLoading(true);
    try {
      let offset = 0;
      let merged: PassRemainderItem[] = [];
      let total = 0;
      let repeatOne = false;
      while (offset < target) {
        const limit = Math.min(REMAINDER_MAX_LIMIT, target - offset);
        const page = await api.admin.queue.remainder(offset, limit);
        if (!remainderMountedRef.current || requestId !== remainderRequestRef.current) return;
        total = page.total;
        repeatOne = page.repeatOne;
        merged = mergeRemainderItems(merged, page.items);
        const next = offset + (page.limit ?? limit);
        if (next <= offset) break;
        offset = next;
        if (total <= offset) break;
      }
      if (!remainderMountedRef.current || requestId !== remainderRequestRef.current) return;
      setRemainderItems(merged);
      setRemainderTotal(total);
      setRemainderRepeatOne(repeatOne);
      setRemainderNextOffset(Math.min(offset, total));
      setRemainderError(null);
    } catch (caught) {
      if (!remainderMountedRef.current || requestId !== remainderRequestRef.current) return;
      setRemainderError(errorMessage(caught));
    } finally {
      if (remainderMountedRef.current && requestId === remainderRequestRef.current) {
        setRemainderLoading(false);
      }
    }
  };

  const refreshRemainderRef = useRef(refreshRemainder);
  refreshRemainderRef.current = refreshRemainder;

  const openRemainder = () => {
    remainderScrollRef.current = 0;
    setRemainderItems([]);
    setRemainderTotal(snapshotRemainder?.total ?? 0);
    setRemainderNextOffset(0);
    setRemainderRepeatOne(snapshotRemainder?.repeatOne ?? false);
    setRemainderError(null);
    setRemainderOpen(true);
    void loadRemainderPage(0, { replace: true });
  };

  const closeRemainder = () => {
    remainderRequestRef.current += 1;
    remainderScrollRef.current = 0;
    setRemainderOpen(false);
    setRemainderError(null);
  };

  const continueRemainder = () => {
    if (remainderError && !remainderHasMore) {
      void refreshRemainder(false);
    } else {
      void loadRemainderPage(remainderNextOffsetRef.current, { replace: false });
    }
  };

  useEffect(() => {
    if (queueRevision === null) return;
    void queue.reload(true);
    if (remainderOpenRef.current) void refreshRemainderRef.current(true);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [queueRevision]);

  useLayoutEffect(() => {
    if (!remainderOpen) return;
    const viewport = remainderViewportRef.current;
    if (viewport) viewport.scrollTop = remainderScrollRef.current;
  }, [remainderItems, remainderOpen]);

  useEffect(() => {
    if (historyRevision === null && !track?.startedAt) return;
    void history.reload(true);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [historyRevision, track?.startedAt]);

  useDataChanged(() => {
    reload();
    void queue.reload(true);
    if (remainderOpenRef.current) void refreshRemainderRef.current(true);
    void library.reload(true);
    void history.reload(true);
    void links.reload(true);
    void settings.reload(true);
  });

  const progress = useMemo(() => {
    if (!track) return null;
    if (typeof track.progress === 'number' && track.progress >= 0) {
      return Math.min(1, track.progress > 1 ? track.progress / 100 : track.progress);
    }
    if (track.elapsed !== null && track.duration) return Math.min(1, track.elapsed / track.duration);
    return null;
  }, [track]);

  const radioLinks = links.data?.links ?? [];
  const origins: PublicOrigin[] = station?.publicOrigins ?? [];
  const adminGroups = links.data?.origins ?? [];
  const groups = origins.length ? linksByOrigin(origins, radioLinks, stationSlug ?? station?.slug).map((group) => {
    const saved = adminGroups.find(({ origin }) => origin.origin === group.origin.origin);
    return saved ? { origin: group.origin, links: saved.links } : group;
  }) : adminGroups;
  const queueItems = queue.data?.items ?? [];
  const hasManual = queueItems.some((item) => item.manual);
  const shuffleableQueue =
    queue.data === null || queueItems.filter((item) => !item.manual).length > 1;
  const shuffleQueueTitle = repeatOne
    ? 'При повторе трека разовое перемешивание недоступно'
    : !shuffleableQueue
      ? 'В очереди нет нескольких будущих автоматических треков'
      : 'Перемешать ближайшие автоматические треки один раз';

  // Позиция могла фактически начаться между снимком и действием: освежаем
  // очередь и сообщаем коротко, а не показываем устаревшую ошибку.
  const handleQueueRace = async (caught: unknown): Promise<boolean> => {
    if (caught instanceof ApiError && caught.code === 'position_started') {
      toast.notify('info', 'Трек уже в эфире');
      await queue.reload(true);
      return true;
    }
    return false;
  };

  const moveItem = async (id: string, target: number) => {
    if (target < 0 || target >= queueItems.length) return;
    setBusyQueue(true);
    try {
      const result = await api.admin.queue.move(id, target);
      await queue.reload(true);
      if (result.engineSynced === false) {
        toast.notify('info', 'Порядок сохранён, применяется движком…');
      }
    } catch (caught) {
      if (await handleQueueRace(caught)) return;
      toast.notify('error', errorMessage(caught));
    } finally {
      setBusyQueue(false);
    }
  };

  const moveNext = async (id: string) => {
    setBusyQueue(true);
    try {
      const result = await api.admin.queue.moveNext(id);
      await queue.reload(true);
      if (result.engineSynced === false) {
        toast.notify('info', 'Позиция сохранена, применяется движком…');
      }
    } catch (caught) {
      if (await handleQueueRace(caught)) return;
      toast.notify('error', errorMessage(caught));
    } finally {
      setBusyQueue(false);
    }
  };

  const removeItem = async (item: QueueItem) => {
    setBusyQueue(true);
    try {
      const result = await api.admin.queue.remove(item.id);
      toast.notify(
        result.engineSynced === false ? 'info' : 'success',
        result.engineSynced === false
          ? 'Удаление сохранено, применяется движком…'
          : 'Трек убран из очереди',
      );
      await queue.reload(true);
    } catch (caught) {
      if (await handleQueueRace(caught)) return;
      toast.notify('error', errorMessage(caught));
    } finally {
      setBusyQueue(false);
    }
  };

  const shuffleQueue = async () => {
    if (repeatOne) {
      toast.notify('info', 'При повторе трека разовое перемешивание недоступно');
      return;
    }
    setBusyQueue(true);
    try {
      const result = await api.admin.queue.shuffle();
      toast.notify(
        result.engineSynced === false ? 'info' : 'success',
        result.engineSynced === false
          ? 'Порядок сохранён, применяется движком…'
          : 'Ближайшие автоматические треки перемешаны',
      );
      await queue.reload(true);
    } catch (caught) {
      toast.notify('error', errorMessage(caught));
    } finally {
      setBusyQueue(false);
    }
  };

  const clearManual = async () => {
    setBusyQueue(true);
    try {
      const result = await api.admin.queue.clearManual();
      toast.notify(
        result.engineSynced === false ? 'info' : 'success',
        result.engineSynced === false
          ? 'Очистка сохранена, применяется движком…'
          : 'Ручные добавления удалены из очереди',
      );
      setClearManualOpen(false);
      await queue.reload(true);
    } catch (caught) {
      toast.notify('error', errorMessage(caught));
    } finally {
      setBusyQueue(false);
    }
  };

  const dropAt = (index: number) => {
    const from = dragFrom;
    setDragFrom(null);
    setDropIndex(null);
    if (from === null || from === index) return;
    const item = queueItems[from];
    if (!item) return;
    void moveItem(item.id, index);
  };

  const pageTitle = stationInfo?.name ?? now?.station.name ?? 'Радиостанция';

  const publicPlayerLink = (
    <Link
      className="btn btn--ghost btn--md overview-public-link"
      to={stationSlug ? `/${encodeURIComponent(stationSlug)}/` : '/'}
      title="Публичный плеер"
      data-testid="overview-public-link"
    >
      Публичный плеер
    </Link>
  );

  if (loading && !now) {
    return (
      <div className="page">
        <PageHeader
          title={pageTitle}
          subtitle={
            <span className="page-header__status">
              <StatusPill status="unknown" reason={null} />
            </span>
          }
          actions={
            <div className="overview-actions">
              <BroadcastAction />
              {publicPlayerLink}
            </div>
          }
        />
        <LoadingState label="Загружаем состояние эфира…" rows={4} />
      </div>
    );
  }

  if (error && !now) {
    return (
      <div className="page">
        <PageHeader
          title={pageTitle}
          subtitle={
            <span className="page-header__status">
              <StatusPill status="unknown" reason={null} />
            </span>
          }
          actions={
            lifecycle.missing ? (
              <div className="overview-actions">
                <Link className="btn btn--primary btn--md" to="/admin/all-stations">
                  Доступные станции
                </Link>
              </div>
            ) : (
              <div className="overview-actions">
                <BroadcastAction />
                {publicPlayerLink}
              </div>
            )
          }
        />
        <ErrorState message={error} onRetry={() => void lifecycle.refresh()} />
      </div>
    );
  }

  return (
    <div className="page">
      <PageHeader
        title={pageTitle}
        subtitle={
          <span className="page-header__status">
            <StatusPill status={displayStatus} reason={displayReason} />
            {recoveryNote ? (
              <span className="muted">{recoveryNote}</span>
            ) : statusView.tone === 'error' ? (
              <span className="muted">
                {statusView.detail}
                {headerFallbackIds ? ` · ID ошибки: ${headerFallbackIds}` : ''}
              </span>
            ) : null}
          </span>
        }
        actions={
          <div className="overview-actions">
            <BroadcastAction />
            {publicPlayerLink}
          </div>
        }
      />

      <OverviewOnboarding
        stationSlug={stationSlug}
        hasMusic={library.data ? library.data.library.count > 0 : null}
        libraryError={library.error}
        links={links.data}
      />

      <ManualOverrideBanner />
      <SourceControl />

      <Panel className="np-hero">
        <div className="np-hero__cover">
          <Cover
            src={trackActive ? track?.coverUrl : null}
            alt={
              trackActive && track
                ? `Обложка: ${track.title}`
                : `Логотип станции ${pageTitle}`
            }
            size="hero"
            rounded="lg"
            fallbackIcon={heroIcon}
            fallbackColor={heroColor}
          />
        </div>
        <div className="np-hero__info">
          <div className="np-hero__body">
            <div className="np-hero__main">
              <span className="eyebrow">
                {unknownState
                  ? 'Состояние эфира'
                  : maintenance
                    ? 'Обслуживание'
                    : stationStopped
                      ? 'Состояние эфира'
                      : statusError
                        ? 'Ошибка эфира'
                        : starting
                          ? displayReason === 'recovering'
                            ? 'Восстановление эфира'
                            : 'Запуск эфира'
                          : displayReason === 'audio_silent'
                            ? 'Тишина в эфире'
                            : 'Сейчас в эфире'}
              </span>
              <h2 className="np-hero__title">
                {unknownState
                  ? controlKind === 'forbidden'
                    ? 'Доступ отозван'
                    : controlKind === 'missing'
                      ? 'Станция не найдена'
                      : 'Состояние уточняется'
                  : statusMode
                    ? statusView.label
                    : track?.title ?? statusView.label}
              </h2>
              <p className="np-hero__artist">
                {unknownState
                  ? 'Нет подтверждённых данных об эфире. Обновите состояние.'
                  : statusMode
                    ? statusView.detail
                    : track?.artist ?? statusView.detail}
              </p>
              {trackActive && track?.album && (
                <p className="np-hero__album">{track.album}</p>
              )}

              {trackActive && track && (
                <div className="np-hero__progress">
                  <ProgressBar value={progress ?? 0} label="Прогресс трека" />
                  <div className="np-hero__times">
                    <span>{formatDuration(track.elapsed)}</span>
                    <span>{formatDuration(track.duration)}</span>
                  </div>
                </div>
              )}

              {heroErrorVisible && (
                <div className="np-hero__error" role="status">
                  {errorLastError && (
                    <span className="np-hero__error-text">Ошибка: {errorLastError}</span>
                  )}
                  {errorIds && <span className="np-hero__error-id">ID ошибки: {errorIds}</span>}
                </div>
              )}

              <MetaRow>
                <Chip
                  tone={
                    displayReason === 'audio_silent' || statusError || unknownState
                      ? 'warning'
                      : 'accent'
                  }
                >
                  {unknownState
                    ? 'Нет данных'
                    : statusError
                      ? 'Эфир недоступен'
                      : maintenance
                        ? 'Обслуживание'
                        : starting
                          ? displayReason === 'recovering'
                            ? 'Восстановление'
                            : 'Запуск эфира'
                          : stationStopped
                            ? controlKind === 'empty_source'
                              ? 'Нет музыки'
                              : 'Эфир остановлен'
                            : displayReason === 'audio_silent'
                              ? 'Звук не подтверждён'
                              : track
                                ? 'Трек в эфире'
                                : 'Нет трека'}
                </Chip>
                {station?.bitrate ? (
                  <span className="meta-item">{station.bitrate} кбит/с</span>
                ) : null}
              </MetaRow>
            </div>

            {!statusMode && (asideSource || track?.startedAt) && (
              <div className="np-hero__aside" aria-label="Параметры текущего эфира">
                {asideSource && (
                  <span className="meta-item np-hero__aside-item" title={asideSource}>
                    Источник: {asideSource}
                  </span>
                )}
                {track?.startedAt && (
                  <span className="meta-item">Начало: {formatTime(track.startedAt)}</span>
                )}
              </div>
            )}
          </div>

          {!statusMode && now?.nextTrack && (
            <div className="np-hero__next">
              <span className="np-hero__next-label">Далее</span>
              <span className="np-hero__next-title">{now.nextTrack.title}</span>
              <span className="muted">{now.nextTrack.artist ?? '—'}</span>
              <span className="muted">{formatDuration(now.nextTrack.duration)}</span>
            </div>
          )}
        </div>
      </Panel>

      <div className="metrics">
        <Metric
          label="Слушатели"
          value={
            now
              ? now.listeners.available
                ? formatCount(now.listeners.count ?? 0)
                : 'Нет данных'
              : '—'
          }
          hint={
            now?.listeners.available
              ? 'Icecast, текущее подключение'
              : 'Статистика Icecast недоступна'
          }
        />
        <Metric
          label="Треков в медиатеке"
          value={
            library.loading && !library.data
              ? '…'
              : library.data
                ? formatCount(library.data.total)
                : 'Нет данных'
          }
          hint={library.data ? formatBytes(library.data.library.bytes) : 'Данные недоступны'}
        />
        <Metric
          label="Следующее переключение"
          value={
            settings.data && !settings.data.scheduleEnabled
              ? 'Расписание выключено'
              : now?.nextScheduleChange
                ? formatRelativeMoment(now.nextScheduleChange.at, timeZone)
                : now?.track
                  ? 'После текущего трека'
                  : 'Нет переключений'
          }
          hint={
            settings.data && !settings.data.scheduleEnabled
              ? 'Эфир идёт по ротации или плейлисту по умолчанию'
              : now?.nextScheduleChange?.ruleName ?? 'Ближайших границ расписания нет'
          }
        />
      </div>

      <div className="overview-grid">
        <Panel className="queue-panel">
          <div className="panel-head">
            <div>
              <h2 className="panel-title">Следующие треки эфира</h2>
              <p className="panel-subtitle">Порядок будущих позиций; ручные вставки сохраняются</p>
            </div>
            <div className="panel-head__actions">
              <Button
                variant="ghost"
                size="sm"
                icon={Shuffle}
                onClick={() => void shuffleQueue()}
                disabled={busyQueue || repeatOne || !shuffleableQueue}
                title={shuffleQueueTitle}
              >
                Перемешать
              </Button>
              {hasManual && (
                <Button variant="ghost" size="sm" onClick={() => setClearManualOpen(true)} disabled={busyQueue}>
                  Очистить ручные добавления
                </Button>
              )}
            </div>
          </div>

          {queue.loading && !queue.data ? (
            <LoadingState label="Загружаем очередь…" rows={3} />
          ) : queue.error && !queue.data ? (
            <ErrorState message={queue.error} onRetry={() => void queue.reload()} />
          ) : queue.data && (queue.data.current || queueItems.length > 0) ? (
            <div className="queue-list">
              {queue.data.current && !stationStopped && station?.status !== 'off' && (
                <QueueRow
                  item={queue.data.current}
                  index={0}
                  total={1}
                  current
                  timeZone={timeZone}
                  onMove={moveItem}
                  onMoveNext={moveNext}
                  onRemove={removeItem}
                  busy
                  dragFrom={dragFrom}
                  onDragFrom={setDragFrom}
                  onDropAt={dropAt}
                  dropIndex={dropIndex}
                  setDropIndex={setDropIndex}
                />
              )}
              {queueItems.map((item, index) => (
                <QueueRow
                  key={item.id}
                  item={item}
                  index={index}
                  total={queueItems.length}
                  timeZone={timeZone}
                  onMove={moveItem}
                  onMoveNext={moveNext}
                  onRemove={removeItem}
                  busy={busyQueue}
                  dragFrom={dragFrom}
                  onDragFrom={setDragFrom}
                  onDropAt={dropAt}
                  dropIndex={dropIndex}
                  setDropIndex={setDropIndex}
                />
              ))}
            </div>
          ) : (
            <EmptyState
              compact
              icon={ListMusic}
              title="Очередь пуста"
              description="Запустите эфир или добавьте треки из медиатеки."
            />
          )}

          {queue.data && (remainderVisibleTotal > 0 || remainderOpen) && (
            remainderOpen ? (
              <div className="pass-remainder pass-remainder--open">
                <div className="pass-remainder__head">
                  <span className="pass-remainder__title">Остаток прохода</span>
                  <span className="pass-remainder__count">{remainderCountLabel}</span>
                  {remainderRepeatOne && (
                    <span className="pass-remainder__note">После выхода из повтора трека</span>
                  )}
                  <button
                    type="button"
                    className="pass-remainder__action"
                    onClick={closeRemainder}
                  >
                    Свернуть
                    <ChevronUp size={14} aria-hidden="true" />
                  </button>
                </div>
                {remainderItems.length === 0 && remainderError ? (
                  <ErrorState
                    message={remainderError}
                    onRetry={() => void loadRemainderPage(0, { replace: true })}
                  />
                ) : remainderItems.length === 0 && remainderTotal > 0 ? (
                  <LoadingState label="Загружаем остаток прохода…" rows={2} />
                ) : remainderItems.length === 0 ? (
                  <p className="pass-remainder__empty">В текущем проходе не осталось треков.</p>
                ) : (
                  <>
                    <div
                      className="pass-remainder__viewport"
                      ref={remainderViewportRef}
                      tabIndex={0}
                      role="region"
                      aria-label={`Остаток прохода: показано ${formatCount(
                        remainderItems.length,
                      )} из ${formatCount(remainderTotal)}. Используйте стрелки для прокрутки.`}
                      onScroll={(event) => {
                        remainderScrollRef.current = event.currentTarget.scrollTop;
                      }}
                      onKeyDown={(event) => {
                        const viewport = event.currentTarget;
                        const step = 40;
                        if (event.key === 'ArrowDown') {
                          viewport.scrollBy({ top: step });
                          event.preventDefault();
                        } else if (event.key === 'ArrowUp') {
                          viewport.scrollBy({ top: -step });
                          event.preventDefault();
                        } else if (event.key === 'PageDown') {
                          viewport.scrollBy({ top: viewport.clientHeight * 0.9 });
                          event.preventDefault();
                        } else if (event.key === 'PageUp') {
                          viewport.scrollBy({ top: -viewport.clientHeight * 0.9 });
                          event.preventDefault();
                        } else if (event.key === 'Home') {
                          viewport.scrollTo({ top: 0 });
                          event.preventDefault();
                        } else if (event.key === 'End') {
                          viewport.scrollTo({ top: viewport.scrollHeight });
                          event.preventDefault();
                        }
                      }}
                    >
                      {remainderItems.map((item) => (
                        <RemainderRow key={item.trackId} item={item} />
                      ))}
                    </div>
                    {remainderError && (
                      <p className="pass-remainder__error" role="alert">
                        Не удалось загрузить часть остатка. Показано{' '}
                        {formatCount(remainderItems.length)} из {formatCount(remainderTotal)}.
                      </p>
                    )}
                    {remainderHasMore || remainderError ? (
                      <div className="pass-remainder__more">
                        <Button
                          variant="ghost"
                          size="sm"
                          loading={remainderLoading}
                          onClick={continueRemainder}
                        >
                          {remainderError ? 'Повторить' : 'Показать ещё'}
                        </Button>
                      </div>
                    ) : (
                      <p className="pass-remainder__complete">
                        Показано все {tracksLabel(remainderTotal)}
                      </p>
                    )}
                  </>
                )}
              </div>
            ) : (
              <div className="pass-remainder">
                <button
                  type="button"
                  className="pass-remainder__toggle"
                  aria-expanded={false}
                  onClick={openRemainder}
                >
                  <span className="pass-remainder__label">
                    Ещё {tracksLabel(remainderVisibleTotal)} в текущем проходе
                  </span>
                  <span className="pass-remainder__action">
                    Показать все
                    <ChevronDown size={14} aria-hidden="true" />
                  </span>
                </button>
              </div>
            )
          )}
        </Panel>

        <Panel className="links-panel">
          <div className="panel-head">
            <div>
              <h2 className="panel-title">
                <Link2 size={16} aria-hidden="true" /> Ссылки на трансляцию
              </h2>
            </div>
          </div>
          {links.loading && !links.data ? (
            <LoadingState label="Загружаем ссылки…" rows={2} />
          ) : links.error && !links.data ? (
            <ErrorState message={links.error} onRetry={() => void links.reload()} />
          ) : radioLinks.length > 0 || groups.length > 0 ? (
            <LinkList links={radioLinks} groups={groups} />
          ) : (
            <EmptyState compact icon={Link2} title="Ссылки недоступны" description="Сервер ещё не сообщил адреса трансляции." />
          )}
        </Panel>
      </div>

      <Panel className="history-panel">
        <div className="panel-head">
          <div>
            <h2 className="panel-title">История эфира</h2>
            <p className="panel-subtitle">Последние треки и источники</p>
          </div>
        </div>
        {history.loading && !history.data ? (
          <LoadingState label="Загружаем историю…" rows={3} />
        ) : history.error && !history.data ? (
          <ErrorState message={history.error} onRetry={() => void history.reload()} />
        ) : (
          <HistoryList entries={history.data ?? []} />
        )}
      </Panel>

      <ConfirmDialog
        open={clearManualOpen}
        title="Очистить ручные добавления?"
        description="Из будущей очереди будут удалены все треки, добавленные вручную. Текущий трек продолжит играть."
        confirmLabel="Очистить"
        danger
        busy={busyQueue}
        onConfirm={() => void clearManual()}
        onCancel={() => setClearManualOpen(false)}
      />
    </div>
  );
}
