import { useEffect, useRef, useState } from 'react';
import type { DragEvent } from 'react';
import { Link, useSearchParams } from 'react-router-dom';
import {
  ArrowDown,
  ArrowUp,
  ArrowUpDown,
  Download,
  ListPlus,
  Music4,
  Pause,
  Play,
  RefreshCw,
  Search,
  Tags,
  Trash2,
  Upload,
  X,
} from 'lucide-react';
import type { ExportComposition, Track, TrackSortField } from '../lib/types';
import {
  Button,
  Equalizer,
  IconButton,
  PageHeader,
  Panel,
  SelectField,
  TextField,
} from '../components/ui';
import { Cover } from '../components/Cover';
import { Modal } from '../components/Modal';
import { EmptyState, ErrorState, LoadingState } from '../components/States';
import { MenuButton } from '../components/Menu';
import { DuplicateBadge } from '../components/DuplicateBadge';
import { TrackMenu } from '../components/TrackMenu';
import { DeleteTrackDialog } from '../components/DeleteTrackDialog';
import { useToast } from '../components/Toasts';
import { useDebounced, useResource } from '../lib/hooks';
import { useAudio } from '../lib/audio';
import { useAuth } from '../lib/auth';
import { useLive } from '../lib/live';
import { stationUrl } from '../lib/routes';
import {
  resumeStationOnboarding,
  shouldShowStationOnboarding,
  skipStationOnboarding,
  useOnboardingRevision,
} from '../lib/onboarding';
import { useStationRevisionBaseline } from '../lib/station-lifecycle';
import { isStaleStateError } from '../lib/apply-result';
import { ApiError, api, errorMessage, stationAdminPath } from '../lib/api';
import { formatBytes, formatCount, formatDuration, tracksLabel } from '../lib/format';
import { isAcceptedAudioFile } from '../lib/upload';
import { useUploads } from '../lib/uploads';
import { notifyDataChanged, useDataChanged } from '../lib/refresh';
import {
  bulkDeleteItemStateLabel,
  summarizeBulkDelete,
  summarizeBulkDeleteFailure,
} from '../lib/delete-feedback';
import type { BulkDeleteSummary } from '../lib/delete-feedback';
import { UploadDialog } from './UploadDialog';
import { DecisionsDialog } from './DecisionsDialog';
import { TrackEditorDialog } from './TrackEditorDialog';
import {
  TrackEnrichmentDialog,
  enrichmentButtonLabel,
} from './TrackEnrichmentDialog';
import type { EnrichmentResolveInfo } from './TrackEnrichmentDialog';
import { ExportDialog } from './ExportDialog';

const PAGE_SIZE = 50;

function HeaderCheckbox({
  checked,
  indeterminate,
  onChange,
}: {
  checked: boolean;
  indeterminate: boolean;
  onChange: (checked: boolean) => void;
}) {
  const ref = useRef<HTMLInputElement | null>(null);
  useEffect(() => {
    if (ref.current) ref.current.indeterminate = indeterminate;
  }, [indeterminate]);
  return (
    <input
      ref={ref}
      type="checkbox"
      checked={checked}
      aria-label="Выбрать все треки на странице"
      onChange={(event) => onChange(event.target.checked)}
    />
  );
}

export function LibraryPage() {
  const toast = useToast();
  const [searchParams, setSearchParams] = useSearchParams();
  const audio = useAudio();
  const auth = useAuth();
  const live = useLive();
  const { now } = live;
  const revisionBaseline = useStationRevisionBaseline();
  useOnboardingRevision();
  const stationSlug = live.stationSlug;
  const stationId =
    live.now?.station.id ??
    live.stationInfo?.id ??
    auth.stations.find((station) => station.slug === live.stationSlug)?.id ??
    null;
  const accountId = auth.user?.id ?? null;

  const [searchInput, setSearchInput] = useState('');
  const query = useDebounced(searchInput, 350);
  const [sort, setSort] = useState<TrackSortField>('created');
  const [order, setOrder] = useState<'asc' | 'desc'>('desc');
  const [pageIndex, setPageIndex] = useState(0);
  const [hasProposalFilter, setHasProposalFilter] = useState(false);

  const tracks = useResource(
    () =>
      api.admin.tracks.list({
        q: query || undefined,
        sort,
        order,
        limit: PAGE_SIZE,
        offset: pageIndex * PAGE_SIZE,
        hasProposal: hasProposalFilter || undefined,
      }),
    [query, sort, order, pageIndex, hasProposalFilter],
  );
  const reloadTracks = useRef(tracks.reload);
  reloadTracks.current = tracks.reload;

  const settings = useResource(() => api.admin.settings.get(), []);
  const playlists = useResource(() => api.admin.playlists.list(), []);

  const [selected, setSelected] = useState<Set<string>>(new Set());
  useEffect(() => {
    setSelected(new Set());
  }, [query, sort, order, pageIndex, hasProposalFilter]);
  useEffect(() => {
    setPageIndex(0);
  }, [query, sort, order, hasProposalFilter]);

  const [editTrack, setEditTrack] = useState<Track | null>(null);
  const [enrichmentTrack, setEnrichmentTrack] = useState<Track | null>(null);
  const lastEnrichmentTrackId = useRef<string | null>(null);
  const openEnrichment = (track: Track) => {
    lastEnrichmentTrackId.current = track.id;
    setEnrichmentTrack(track);
  };
  const enrichmentFallbackFocus = () => {
    const id = lastEnrichmentTrackId.current;
    if (id) {
      try {
        const row = document.querySelector<HTMLElement>(
          `.track-table tr[data-track-id="${CSS.escape(id)}"]`,
        );
        const neighbor =
          row?.querySelector<HTMLElement>('.col-menu .icon-btn') ??
          row?.querySelector<HTMLElement>('.track-enrich-btn');
        if (neighbor) return neighbor;
      } catch {
        /* fallback ниже */
      }
    }
    return (
      document.querySelector<HTMLElement>('.library-filter') ??
      document.querySelector<HTMLElement>('.toolbar .search-field input')
    );
  };
  const handleEnrichmentResolved = async (info: EnrichmentResolveInfo) => {
    if (info.kind === 'stale') {
      void tracks.reload(true);
      return;
    }
    await tracks.reload(true);
    if (info.kind === 'applied') toast.notify('success', 'Трек обновлён');
    setEnrichmentTrack(null);
  };
  const [deleteTarget, setDeleteTarget] = useState<Track | null>(null);
  const [bulkDeleteOpen, setBulkDeleteOpen] = useState(false);
  const [bulkMode, setBulkMode] = useState<'after' | 'now'>('after');
  const [bulkBusy, setBulkBusy] = useState(false);
  const [bulkResult, setBulkResult] = useState<BulkDeleteSummary | null>(null);
  const [bulkTitles, setBulkTitles] = useState<Record<string, string>>({});
  const [bulkError, setBulkError] = useState<string | null>(null);
  const [bulkErrorHint, setBulkErrorHint] = useState<string | null>(null);
  const bulkBusyRef = useRef(false);
  const bulkSeq = useRef(0);
  const bulkResultRef = useRef<HTMLDivElement | null>(null);
  const mounted = useRef(true);
  const [addToPlaylistOpen, setAddToPlaylistOpen] = useState(false);
  const [addTargetPlaylist, setAddTargetPlaylist] = useState('');
  const [addToPlaylistError, setAddToPlaylistError] = useState<string | null>(null);

  const [previewTrack, setPreviewTrack] = useState<Track | null>(null);
  const [previewPlaying, setPreviewPlaying] = useState(false);
  const previewRef = useRef<HTMLAudioElement | null>(null);

  const [uploadOpen, setUploadOpen] = useState(false);
  const [decisionsOpen, setDecisionsOpen] = useState(false);
  const [decisionPendingId, setDecisionPendingId] = useState<string | null>(null);
  const [exportComposition, setExportComposition] = useState<ExportComposition | null>(null);
  const { batch, localItems, uploading, preflight, addFiles, refresh: refreshBatch } = useUploads();

  useEffect(() => {
    if (searchParams.get('upload') !== '1') return;
    setUploadOpen(true);
    const next = new URLSearchParams(searchParams);
    next.delete('upload');
    setSearchParams(next, { replace: true });
  }, [searchParams, setSearchParams]);

  const [dragActive, setDragActive] = useState(false);
  const dragCounter = useRef(0);

  const maxUploadMb = settings.data?.maxUploadMb ?? 300;

  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
      bulkSeq.current += 1;
    };
  }, []);

  useEffect(() => {
    if (bulkDeleteOpen) {
      setBulkResult(null);
      setBulkError(null);
      setBulkErrorHint(null);
      return;
    }
    bulkSeq.current += 1;
    bulkBusyRef.current = false;
    setBulkBusy(false);
    setBulkResult(null);
    setBulkTitles({});
    setBulkError(null);
    setBulkErrorHint(null);
  }, [bulkDeleteOpen]);

  useEffect(() => {
    if (bulkResultRef.current) bulkResultRef.current.focus();
  }, [bulkResult]);

  useDataChanged(() => {
    void reloadTracks.current(true);
    void playlists.reload(true);
  });

  /* ------------------------------ загрузка ------------------------------ */

  const enqueueFiles = (files: File[]) => {
    if (files.length === 0) return;
    const accepted: File[] = [];
    let rejected = 0;
    let tooBig = 0;
    files.forEach((file) => {
      if (!isAcceptedAudioFile(file)) {
        rejected += 1;
        return;
      }
      if (file.size > maxUploadMb * 1024 * 1024) {
        tooBig += 1;
        return;
      }
      accepted.push(file);
    });
    if (rejected > 0) {
      toast.notify('error', `Пропущено файлов: ${rejected}. Поддерживаются MP3, FLAC, OGG, M4A`);
    }
    if (tooBig > 0) {
      toast.notify(
        'error',
        `Файлов больше ${maxUploadMb} МБ: ${tooBig}. Увеличьте лимит в настройках.`,
      );
    }
    if (accepted.length === 0) return;
    addFiles(accepted);
    setUploadOpen(true);
  };

  /* ---------------------------- drag-and-drop --------------------------- */

  const onDragEnter = (event: DragEvent<HTMLDivElement>) => {
    if (!Array.from(event.dataTransfer.types).includes('Files')) return;
    event.preventDefault();
    dragCounter.current += 1;
    setDragActive(true);
  };

  const onDragOver = (event: DragEvent<HTMLDivElement>) => {
    if (!Array.from(event.dataTransfer.types).includes('Files')) return;
    event.preventDefault();
  };

  const onDragLeave = (event: DragEvent<HTMLDivElement>) => {
    if (!Array.from(event.dataTransfer.types).includes('Files')) return;
    dragCounter.current = Math.max(0, dragCounter.current - 1);
    if (dragCounter.current === 0) setDragActive(false);
  };

  const onDrop = (event: DragEvent<HTMLDivElement>) => {
    if (!Array.from(event.dataTransfer.types).includes('Files')) return;
    event.preventDefault();
    dragCounter.current = 0;
    setDragActive(false);
    enqueueFiles(Array.from(event.dataTransfer.files));
  };

  /* ------------------------------ действия ------------------------------ */

  const toggleSelected = (id: string, checked: boolean) => {
    setSelected((current) => {
      const next = new Set(current);
      if (checked) next.add(id);
      else next.delete(id);
      return next;
    });
  };

  const pageItems = tracks.data?.items ?? [];
  const allSelected = pageItems.length > 0 && pageItems.every((track) => selected.has(track.id));
  const someSelected = pageItems.some((track) => selected.has(track.id));
  const selectedIds = Array.from(selected);
  const currentSelected = Boolean(now?.track?.id && selected.has(now.track.id));

  const openExport = (composition: ExportComposition) => {
    setExportComposition(composition);
  };

  const libraryComposition = (): ExportComposition => ({
    scope: 'library',
    title: 'Вся медиатека',
    coverUrl: null,
    count: tracks.data?.library.count ?? 0,
    size: tracks.data?.library.bytes ?? null,
  });

  const selectionComposition = (): ExportComposition => {
    const items = pageItems.filter((track) => selected.has(track.id));
    return {
      scope: 'tracks',
      ids: items.map((track) => track.id),
      title: 'Выбранные треки',
      coverUrl: items[0]?.coverUrl ?? null,
      count: items.length,
      size: items.reduce((sum, track) => sum + (track.size ?? 0), 0),
    };
  };

  const confirmBulkDelete = async () => {
    if (selectedIds.length === 0 || bulkBusyRef.current || bulkBusy) return;
    const ids = Array.from(new Set(selectedIds));
    const titleMap: Record<string, string> = {};
    for (const item of pageItems) {
      if (selected.has(item.id)) titleMap[item.id] = item.title;
    }
    if (Object.keys(titleMap).length > 0) {
      setBulkTitles((current) => ({ ...current, ...titleMap }));
    }
    const seq = ++bulkSeq.current;
    bulkBusyRef.current = true;
    setBulkBusy(true);
    setBulkError(null);
    setBulkErrorHint(null);
    setBulkResult(null);
    try {
      const response = await api.admin.tracks.bulkDelete(ids, bulkMode);
      if (!mounted.current || seq !== bulkSeq.current) return;
      const summary = summarizeBulkDelete(response, ids);
      setBulkResult(summary);
      clearPreviewIfDeleted(ids);
      setSelected(new Set());
      notifyDataChanged();
      toast.notify(summary.toastKind, summary.toastMessage);
    } catch (caught) {
      if (!mounted.current || seq !== bulkSeq.current) return;
      const message = errorMessage(caught);
      const pendingFailure =
        caught instanceof ApiError
          ? summarizeBulkDeleteFailure({
              detail: caught.detail,
              status: caught.status,
              code: caught.code,
              message: caught.message,
              mode: bulkMode,
              requestedIds: ids,
            })
          : null;
      if (pendingFailure) {
        setBulkResult(pendingFailure);
        setBulkError(message);
        setBulkErrorHint(
          'Треки исключены из медиатеки и ожидают удаления после подтверждения движка. Повторите попытку или остановите эфир — очистка завершится автоматически.',
        );
        clearPreviewIfDeleted(
          pendingFailure.items
            .filter((item) => item.state === 'pending' || item.state === 'shared_preserved')
            .map((item) => item.id),
        );
        notifyDataChanged();
        toast.notify(pendingFailure.toastKind, pendingFailure.toastMessage);
        return;
      }
      setBulkError(message);
      if (caught instanceof ApiError) {
        const code = caught.code.toLowerCase();
        if (code.includes('unlink') || code.includes('cleanup') || code.includes('purge')) {
          setBulkErrorHint(
            'Часть файлов не удалось удалить с диска. Намерение удаления сохранено — повторите попытку.',
          );
        } else if (caught.status === 403) {
          setBulkErrorHint('Действие отклонено сервером; файлы не удалены.');
        } else if (caught.status === 409) {
          setBulkErrorHint('Состояние изменилось. Список и данные обновлены; проверьте фактическое состояние и повторите попытку.');
        } else if (caught.status >= 500) {
          setBulkErrorHint(
            'Массовое удаление не завершено. Проверьте диагностику и повторите попытку; часть файлов могла остаться на диске.',
          );
        }
        if (
          caught.status === 409 ||
          caught.status === 502 ||
          caught.status === 503 ||
          code.includes('sync')
        ) {
          notifyDataChanged();
        }
      }
      toast.notify('error', message);
    } finally {
      if (mounted.current && seq === bulkSeq.current) {
        bulkBusyRef.current = false;
        setBulkBusy(false);
      }
    }
  };

  const addSelectionToPlaylist = async () => {
    if (!addTargetPlaylist || selectedIds.length === 0) return;
    setBulkBusy(true);
    setAddToPlaylistError(null);
    try {
      const result = await api.admin.playlists.addTracks(addTargetPlaylist, selectedIds, {
        revision: revisionBaseline.current(),
      });
      revisionBaseline.record(result.stateRevision);
      if (result.added > 0) {
        toast.notify('success', `Добавлено треков: ${result.added}`);
      } else if (result.skipped > 0 && result.unavailable === 0) {
        toast.notify('info', 'Все выбранные треки уже в плейлисте');
      } else {
        toast.notify(
          'info',
          `Добавлено: ${result.added} · пропущено: ${result.skipped} · недоступно: ${result.unavailable}`,
        );
      }
      if (result.application === 'error' || result.error) {
        toast.notify(
          'error',
          `Треки добавлены, но движок не подтвердил применение${result.error ? `: ${result.error}` : ''}`,
        );
      }
      setAddToPlaylistOpen(false);
      setAddToPlaylistError(null);
      setSelected(new Set());
      void playlists.reload(true);
      notifyDataChanged();
    } catch (caught) {
      const message = errorMessage(caught);
      if (isStaleStateError(caught)) {
        await revisionBaseline.refresh();
        const conflict = `${message} Данные обновлены — проверьте выбор и повторите добавление.`;
        setAddToPlaylistError(conflict);
        toast.notify('error', conflict);
      } else {
        setAddToPlaylistError(message);
        toast.notify('error', message);
      }
    } finally {
      setBulkBusy(false);
    }
  };

  const togglePreview = (track: Track) => {
    const element = previewRef.current;
    if (!element) return;
    if (previewTrack?.id === track.id) {
      if (previewPlaying) element.pause();
      else void element.play().catch(() => toast.notify('error', 'Не удалось воспроизвести трек'));
      return;
    }
    audio.stop();
    setPreviewTrack(track);
    element.src = stationAdminPath(`/tracks/${encodeURIComponent(track.id)}/stream`);
    element.load();
    void element.play().catch(() => {
      toast.notify('error', 'Не удалось воспроизвести трек');
      setPreviewTrack(null);
    });
  };

  const stopPreview = () => {
    const element = previewRef.current;
    if (element) {
      element.pause();
      element.removeAttribute('src');
      element.load();
    }
    setPreviewTrack(null);
    setPreviewPlaying(false);
  };

  function clearPreviewIfDeleted(ids: string[]) {
    const deleted = new Set(ids);
    if (previewTrack && deleted.has(previewTrack.id)) {
      stopPreview();
    }
  }

  const sortHeader = (field: TrackSortField, label: string) => {
    const active = sort === field;
    const Icon = !active ? ArrowUpDown : order === 'asc' ? ArrowUp : ArrowDown;
    return (
      <button
        type="button"
        className={`th-sort ${active ? 'is-active' : ''}`.trim()}
        onClick={() => {
          if (active) setOrder(order === 'asc' ? 'desc' : 'asc');
          else {
            setSort(field);
            setOrder('asc');
          }
        }}
        aria-sort={active ? (order === 'asc' ? 'ascending' : 'descending') : 'none'}
      >
        {label}
        <Icon size={12} aria-hidden="true" />
      </button>
    );
  };

  const total = tracks.data?.total ?? 0;
  const proposalTracksTotal = tracks.data?.proposalTracksTotal ?? 0;
  const showProposalFilter = hasProposalFilter || proposalTracksTotal > 0;
  const shownFrom = total === 0 ? 0 : pageIndex * PAGE_SIZE + 1;
  const shownTo = Math.min(pageIndex * PAGE_SIZE + pageItems.length, total);
  const hasNext = pageIndex * PAGE_SIZE + PAGE_SIZE < total;
  const libraryCount = tracks.data ? tracks.data.library.count : null;
  const libraryKnownEmpty =
    tracks.data !== null && tracks.data.library.count === 0 && !query;
  const hasConfirmedMusic = typeof libraryCount === 'number' && libraryCount > 0;
  const showGuidedOnboarding = shouldShowStationOnboarding(accountId, stationId);
  const canResumeOnboarding = Boolean(accountId && stationId) && !showGuidedOnboarding;
  const dismissOnboarding = () => {
    if (accountId && stationId) skipStationOnboarding(accountId, stationId);
  };
  const resumeOnboarding = () => {
    if (accountId && stationId) resumeStationOnboarding(accountId, stationId);
  };

  return (
    <div
      className="page page--library"
      onDragEnter={onDragEnter}
      onDragOver={onDragOver}
      onDragLeave={onDragLeave}
      onDrop={onDrop}
    >
      <PageHeader
        title="Медиатека"
        subtitle={
          tracks.data
            ? `${tracksLabel(tracks.data.library.count)} · ${formatBytes(tracks.data.library.bytes)}`
            : 'Музыка станции'
        }
        actions={
          <>
            <IconButton
              icon={RefreshCw}
              label="Обновить список"
              title="Обновить список"
              onClick={() => void tracks.reload()}
            />
            {!libraryKnownEmpty && (
              <>
                <MenuButton
                  label="Скачать"
                  trigger="button"
                  buttonLabel="Скачать"
                  icon={Download}
                  items={[
                    {
                      label: 'Скачать всю медиатеку',
                      icon: Download,
                      onSelect: () => openExport(libraryComposition()),
                    },
                    {
                      label: 'Скачать выбранные треки',
                      icon: Download,
                      disabled: selectedIds.length === 0,
                      hint: 'Сначала выберите треки в списке',
                      onSelect: () => openExport(selectionComposition()),
                    },
                  ]}
                />
                {(batch || localItems.length > 0) && !uploadOpen && (
                  <Button
                    variant="secondary"
                    icon={Upload}
                    onClick={() => setUploadOpen(true)}
                    aria-label="Открыть загрузку музыки"
                  >
                    {uploading
                      ? 'Загрузка идёт'
                      : preflight.phase === 'held'
                        ? `Подтвердить загрузку: ${localItems.length}`
                        : (batch?.counts.pending ?? 0) > 0
                          ? `Совпадения: ${batch?.counts.pending}`
                          : `Загрузка: ${batch?.total ?? localItems.length}`}
                  </Button>
                )}
                <Button variant="primary" icon={Upload} onClick={() => setUploadOpen(true)}>
                  Загрузить
                </Button>
              </>
            )}
          </>
        }
      />

      {showGuidedOnboarding && (
        <section className="first-broadcast first-broadcast--library" aria-label="Первый эфир">
          <div className="first-broadcast__main">
            <div className="first-broadcast__meta">
              <span className="first-broadcast__tag">Первый эфир</span>
              <span className="first-broadcast__step">
                {hasConfirmedMusic ? 'Шаг 3 из 3' : 'Шаг 2 из 3'}
              </span>
            </div>
            {hasConfirmedMusic && (
              <>
                <p className="first-broadcast__title">Музыка добавлена</p>
                <p className="first-broadcast__desc">
                  Перейдите к запуску эфира. Он начнётся только после вашего подтверждения.
                </p>
              </>
            )}
          </div>
          <div className="first-broadcast__actions">
            {hasConfirmedMusic && stationSlug && (
              <Link className="btn btn--primary btn--sm" to={stationUrl(stationSlug)}>
                Перейти к запуску эфира
              </Link>
            )}
            <IconButton
              icon={X}
              size="sm"
              label="Закрыть подсказку «Первый эфир»"
              onClick={dismissOnboarding}
            />
          </div>
        </section>
      )}

      {!libraryKnownEmpty && (
      <div className="toolbar">
        <div className="search-field">
          <Search size={15} aria-hidden="true" />
          <TextField
            label="Поиск по медиатеке"
            hideLabel
            placeholder="Поиск по названию, исполнителю, альбому"
            value={searchInput}
            onChange={(event) => setSearchInput(event.target.value)}
          />
        </div>
        <div className="toolbar__sort">
          {showProposalFilter && (
            <Button
              variant="ghost"
              size="sm"
              icon={Tags}
              className={`library-filter ${hasProposalFilter ? 'is-selected' : ''}`.trim()}
              aria-pressed={hasProposalFilter}
              onClick={() => setHasProposalFilter((value) => !value)}
            >
              С вариантами
              {proposalTracksTotal > 0 && (
                <span className="library-filter__count">{formatCount(proposalTracksTotal)}</span>
              )}
            </Button>
          )}
          <SelectField
            label="Сортировка"
            hideLabel
            value={sort}
            onChange={(event) => setSort(event.target.value as TrackSortField)}
          >
            <option value="created">По дате добавления</option>
            <option value="title">По названию</option>
            <option value="artist">По исполнителю</option>
            <option value="album">По альбому</option>
            <option value="duration">По длительности</option>
          </SelectField>
          <IconButton
            icon={order === 'asc' ? ArrowUp : ArrowDown}
            label={order === 'asc' ? 'По возрастанию' : 'По убыванию'}
            onClick={() => setOrder(order === 'asc' ? 'desc' : 'asc')}
          />
        </div>
      </div>
      )}

      {selectedIds.length > 0 && (
        <div className="bulk-bar" role="region" aria-label="Действия с выбранными треками">
          <span className="bulk-bar__count">
            Выбрано: <strong>{selectedIds.length}</strong>
          </span>
          <div className="bulk-bar__actions">
            <Button
              variant="secondary"
              size="sm"
              icon={ListPlus}
              onClick={() => {
                setAddTargetPlaylist(playlists.data?.[0]?.id ?? '');
                setAddToPlaylistError(null);
                setAddToPlaylistOpen(true);
              }}
            >
              В плейлист
            </Button>
            <Button
              variant="secondary"
              size="sm"
              icon={Download}
              onClick={() => openExport(selectionComposition())}
            >
              Скачать
            </Button>
            <Button
              variant="danger"
              size="sm"
              icon={Trash2}
              onClick={() => {
                setBulkMode('after');
                setBulkDeleteOpen(true);
              }}
            >
              Удалить
            </Button>
            <Button variant="ghost" size="sm" onClick={() => setSelected(new Set())}>
              Снять выделение
            </Button>
          </div>
        </div>
      )}

      <Panel className="table-panel">
        {tracks.loading && !tracks.data ? (
          <LoadingState label="Загружаем медиатеку…" rows={6} />
        ) : tracks.error && !tracks.data ? (
          <ErrorState message={tracks.error} onRetry={() => void tracks.reload()} />
        ) : pageItems.length === 0 ? (
          hasProposalFilter ? (
            <EmptyState
              icon={Tags}
              title="Нет треков с вариантами"
              description={query ? `По запросу «${query}» ничего не найдено.` : undefined}
              action={
                <Button
                  variant="secondary"
                  size="sm"
                  onClick={() => setHasProposalFilter(false)}
                >
                  Сбросить фильтр
                </Button>
              }
            />
          ) : query ? (
            <EmptyState
              icon={Search}
              title="Ничего не найдено"
              description={`По запросу «${query}» нет треков.`}
              action={
                <Button variant="secondary" size="sm" onClick={() => setSearchInput('')}>
                  Сбросить фильтр
                </Button>
              }
            />
          ) : libraryKnownEmpty ? (
            <div className="library-empty">
              <EmptyState
                icon={Music4}
                title="Добавьте музыку"
                description="Загрузите хотя бы один трек, чтобы запустить эфир"
                action={
                  <Button variant="primary" size="sm" icon={Upload} onClick={() => setUploadOpen(true)}>
                    Загрузить музыку
                  </Button>
                }
              />
              <div className="library-empty__dropzone" aria-label="Перетащите аудиофайлы сюда">
                <Upload size={20} aria-hidden="true" />
                <span className="library-empty__dropzone-title">Перетащите аудиофайлы сюда</span>
                <span className="library-empty__dropzone-hint">MP3, FLAC, OGG, M4A</span>
              </div>
              {canResumeOnboarding && (
                <button type="button" className="first-broadcast__link" onClick={resumeOnboarding}>
                  Первый запуск
                </button>
              )}
            </div>
          ) : (
            <EmptyState
              icon={Music4}
              title="Медиатека пуста"
              description="Загрузите первые треки — они появятся в эфире и плейлистах."
              action={
                <Button variant="primary" size="sm" icon={Upload} onClick={() => setUploadOpen(true)}>
                  Загрузить музыку
                </Button>
              }
            />
          )
        ) : (
          <>
            <div className="table-scroll">
              <table className="table track-table">
                <thead>
                  <tr>
                    <th className="col-check">
                      <HeaderCheckbox
                        checked={allSelected}
                        indeterminate={!allSelected && someSelected}
                        onChange={(checked) => {
                          setSelected((current) => {
                            const next = new Set(current);
                            pageItems.forEach((track) => {
                              if (checked) next.add(track.id);
                              else next.delete(track.id);
                            });
                            return next;
                          });
                        }}
                      />
                    </th>
                    <th className="col-cover" aria-label="Обложка" />
                    <th>{sortHeader('title', 'Название')}</th>
                    <th className="col-artist">{sortHeader('artist', 'Исполнитель')}</th>
                    <th className="col-album">{sortHeader('album', 'Альбом')}</th>
                    <th className="col-duration">{sortHeader('duration', 'Длительность')}</th>
                    <th className="col-menu" aria-label="Действия" />
                  </tr>
                </thead>
                <tbody>
                  {pageItems.map((track) => {
                    const isSelected = selected.has(track.id);
                    const isPreview = previewTrack?.id === track.id;
                    const proposalActions = track.proposal?.actions ?? [];
                    const proposalLabel =
                      proposalActions.length > 0 ? enrichmentButtonLabel(proposalActions) : null;
                    return (
                      <tr
                        key={track.id}
                        data-track-id={track.id}
                        className={isSelected ? 'is-selected' : undefined}
                      >
                        <td className="col-check">
                          <input
                            type="checkbox"
                            checked={isSelected}
                            aria-label={`Выбрать трек ${track.title}`}
                            onChange={(event) => toggleSelected(track.id, event.target.checked)}
                          />
                        </td>
                        <td className="col-cover">
                          <button
                            type="button"
                            className="thumb-btn"
                            onClick={() => togglePreview(track)}
                            title={isPreview && previewPlaying ? 'Приостановить прослушивание' : 'Прослушать трек'}
                            aria-label={
                              isPreview && previewPlaying
                                ? `Приостановить ${track.title}`
                                : `Прослушать ${track.title}`
                            }
                          >
                            <Cover src={track.coverUrl} alt="" size="xs" />
                            <span className="thumb-btn__overlay" aria-hidden="true">
                              {isPreview && previewPlaying ? <Pause size={12} /> : <Play size={12} />}
                            </span>
                          </button>
                        </td>
                        <td>
                          <div className="track-cell">
                            <span className="track-cell__title-row">
                              <span className="track-cell__title" title={track.title}>
                                {track.title}
                              </span>
                              {track.isDuplicate && <DuplicateBadge kind={track.duplicateKind} />}
                              {proposalLabel && (
                                <button
                                  type="button"
                                  className="track-enrich-btn"
                                  aria-label={proposalLabel}
                                  title={proposalLabel}
                                  onClick={(event) => {
                                    event.stopPropagation();
                                    openEnrichment(track);
                                  }}
                                >
                                  <Tags size={14} aria-hidden="true" />
                                </button>
                              )}
                            </span>
                            <span className="track-cell__sub">
                              {track.artist ?? '—'}
                              {track.album ? ` · ${track.album}` : ''}
                            </span>
                          </div>
                        </td>
                        <td className="col-artist">{track.artist ?? '—'}</td>
                        <td className="col-album" title={track.album ?? undefined}>
                          {track.album ?? '—'}
                        </td>
                        <td className="col-duration">{formatDuration(track.duration)}</td>
                        <td className="col-menu">
                          <TrackMenu
                            track={track}
                            onEdit={setEditTrack}
                            onDelete={setDeleteTarget}
                          />
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>

            <div className="table-footer">
              <span className="muted">
                Показано {formatCount(shownFrom)}–{formatCount(shownTo)} из {formatCount(total)}
              </span>
              <div className="table-footer__pages">
                <Button
                  variant="ghost"
                  size="sm"
                  disabled={pageIndex === 0}
                  onClick={() => setPageIndex((index) => Math.max(0, index - 1))}
                >
                  Назад
                </Button>
                <Button
                  variant="ghost"
                  size="sm"
                  disabled={!hasNext}
                  onClick={() => setPageIndex((index) => index + 1)}
                >
                  Вперёд
                </Button>
              </div>
            </div>
          </>
        )}
      </Panel>

      {previewTrack && (
        <div className="preview-chip" role="status">
          <span className="preview-chip__icon">
            <Equalizer active={previewPlaying} />
          </span>
          <span className="preview-chip__text">
            <strong>{previewTrack.title}</strong>
            <span>{previewTrack.artist ?? '—'}</span>
          </span>
          <IconButton
            icon={previewPlaying ? Pause : Play}
            label={previewPlaying ? 'Пауза' : 'Продолжить прослушивание'}
            size="sm"
            onClick={() => togglePreview(previewTrack)}
          />
          <IconButton icon={X} label="Закрыть прослушивание" size="sm" onClick={stopPreview} />
        </div>
      )}

      {dragActive && (
        <div className="drop-overlay" aria-hidden="true">
          <div className="drop-overlay__card">
            <Upload size={28} />
            <span>Отпустите файлы, чтобы загрузить их в медиатеку</span>
            <span className="muted">MP3, FLAC, OGG, M4A</span>
          </div>
        </div>
      )}

      <audio
        ref={previewRef}
        preload="none"
        onPlay={() => setPreviewPlaying(true)}
        onPause={() => setPreviewPlaying(false)}
        onEnded={() => setPreviewPlaying(false)}
      />

      <TrackEditorDialog
        open={editTrack !== null}
        track={editTrack}
        onClose={() => setEditTrack(null)}
        onSaved={() => {
          toast.notify('success', 'Трек сохранён');
          setEditTrack(null);
          void tracks.reload(true);
          notifyDataChanged();
        }}
        onEnrichmentChanged={(kind, updated) => {
          if (kind === 'stale' || kind === 'applied' || kind === 'rejected') {
            void tracks.reload(true);
          }
          if (kind === 'applied' && updated) {
            setEditTrack(updated);
          }
          if (kind === 'rejected' || kind === 'stale') {
            setEditTrack((current) => (current ? { ...current, proposal: null } : current));
          }
        }}
        enrichmentFallbackFocus={enrichmentFallbackFocus}
      />

      <TrackEnrichmentDialog
        open={enrichmentTrack !== null}
        track={enrichmentTrack}
        onClose={() => setEnrichmentTrack(null)}
        onResolved={handleEnrichmentResolved}
        fallbackFocus={enrichmentFallbackFocus}
      />

      <UploadDialog
        open={uploadOpen}
        onClose={() => setUploadOpen(false)}
        onOpenDecisions={(pendingId) => {
          setDecisionPendingId(pendingId ?? null);
          setDecisionsOpen(true);
        }}
        maxUploadMb={maxUploadMb}
        settingsUnavailable={Boolean(settings.error)}
      />

      <DecisionsDialog
        open={decisionsOpen}
        items={batch?.items ?? []}
        uploading={uploading}
        initialPendingId={decisionPendingId}
        onClose={() => setDecisionsOpen(false)}
        onBack={() => {
          setDecisionsOpen(false);
          setUploadOpen(true);
        }}
        onChanged={refreshBatch}
      />

      <ExportDialog
        open={exportComposition !== null}
        composition={exportComposition}
        onClose={() => setExportComposition(null)}
      />

      <DeleteTrackDialog
        open={deleteTarget !== null}
        track={deleteTarget}
        onClose={() => setDeleteTarget(null)}
        onDeleted={(trackId) => {
          if (trackId) {
            clearPreviewIfDeleted([trackId]);
            setSelected((current) => {
              if (!current.has(trackId)) return current;
              const next = new Set(current);
              next.delete(trackId);
              return next;
            });
          }
        }}
      />

      <Modal
        open={bulkDeleteOpen}
        onClose={() => (bulkBusy ? undefined : setBulkDeleteOpen(false))}
        title="Удалить выбранные треки?"
        size="sm"
        footer={
          bulkResult ? (
            bulkResult.retryable ? (
              <>
                <Button
                  variant="ghost"
                  onClick={() => setBulkDeleteOpen(false)}
                  disabled={bulkBusy}
                >
                  Закрыть
                </Button>
                <Button
                  variant="danger"
                  onClick={() => void confirmBulkDelete()}
                  loading={bulkBusy}
                  disabled={bulkBusy || selectedIds.length === 0}
                >
                  Повторить
                </Button>
              </>
            ) : (
              <Button variant="primary" onClick={() => setBulkDeleteOpen(false)}>
                Закрыть
              </Button>
            )
          ) : (
            <>
              <Button variant="ghost" onClick={() => setBulkDeleteOpen(false)} disabled={bulkBusy}>
                Отмена
              </Button>
              <Button
                variant="danger"
                onClick={() => void confirmBulkDelete()}
                loading={bulkBusy}
                disabled={bulkBusy || selectedIds.length === 0}
              >
                {bulkError ? 'Повторить' : `Удалить (${selectedIds.length})`}
              </Button>
            </>
          )
        }
      >
        {bulkResult ? (
          <div
            ref={bulkResultRef}
            className="delete-result delete-result--bulk"
            role="status"
            tabIndex={-1}
          >
            <div className="delete-result__text">
              <strong className="delete-result__title">
                {bulkResult.allRemoved
                  ? 'Треки удалены с диска'
                  : bulkResult.pending > 0 && bulkResult.purged > 0
                    ? 'Часть файлов ожидает удаления'
                    : bulkResult.pending > 0
                      ? 'Файлы ожидают удаления'
                      : bulkResult.sharedPreserved > 0
                        ? 'Треки исключены из медиатеки'
                        : bulkResult.purged > 0
                          ? 'Треки обработаны'
                          : 'Треки не удалены'}
              </strong>
              <dl className="delete-summary">
                <div>
                  <dt>Исключено из медиатеки</dt>
                  <dd>{formatCount(bulkResult.marked)}</dd>
                </div>
                <div>
                  <dt>Удалено с диска</dt>
                  <dd>{formatCount(bulkResult.purged)}</dd>
                </div>
                <div>
                  <dt>Ожидает удаления</dt>
                  <dd>{formatCount(bulkResult.pending)}</dd>
                </div>
                <div>
                  <dt>Не найдено</dt>
                  <dd>{formatCount(bulkResult.notFound)}</dd>
                </div>
                {bulkResult.current > 0 && (
                  <div>
                    <dt>Из них текущий трек в эфире</dt>
                    <dd>{formatCount(bulkResult.current)}</dd>
                  </div>
                )}
              </dl>
              {bulkResult.pending > 0 && (
                <p className="delete-result__detail">
                  Файлы, ожидающие удаления, ещё занимают место на диске и удалятся после освобождения
                  движком.
                </p>
              )}
              {bulkResult.pendingReason && (
                <p className="delete-result__reason">Причина: {bulkResult.pendingReason}</p>
              )}
              {bulkResult.items.length > 0 && (
                <ul className="delete-track-results">
                  {bulkResult.items.map((item) => (
                    <li key={item.id} className={`delete-track-results__item is-${item.state}`}>
                      <span className="delete-track-results__title">
                        {bulkTitles[item.id] ?? item.id}
                      </span>
                      <span className="delete-track-results__state">
                        {bulkDeleteItemStateLabel(item.state)}
                      </span>
                      {item.reason && (
                        <span className="delete-track-results__reason">{item.reason}</span>
                      )}
                    </li>
                  ))}
                </ul>
              )}
              {bulkResult.skipped && (
                <p className="delete-result__detail">
                  Эфир переключён на следующий доступный трек.
                </p>
              )}
              {bulkError && (
                <div className="delete-error" role="alert">
                  <strong>Очередь движка ещё не подтверждена</strong>
                  <p className="delete-error__message">{bulkError}</p>
                  {bulkErrorHint && <p className="delete-error__hint">{bulkErrorHint}</p>}
                </div>
              )}
            </div>
          </div>
        ) : (
          <>
            <p className="confirm-text">
              Треки исчезнут из медиатеки, «Всей медиатеки» и плейлистов. Действие необратимо. Файлы
              на диске удаляются только после подтверждения движком.
            </p>
            {currentSelected && (
              <p className="delete-track__note">Среди выбранных есть текущий трек в эфире.</p>
            )}
            <div className="delete-mode" role="radiogroup" aria-label="Когда удалить выбранные треки">
              <button
                type="button"
                role="radio"
                aria-checked={bulkMode === 'after'}
                className={`delete-mode__option ${bulkMode === 'after' ? 'is-active' : ''}`.trim()}
                onClick={() => setBulkMode('after')}
                disabled={bulkBusy}
              >
                <strong>После эфира</strong>
                <span>
                  После завершения трека эфир не прервётся; текущий трек доиграет, файлы удалятся
                  после освобождения движком.
                </span>
              </button>
              <button
                type="button"
                role="radio"
                aria-checked={bulkMode === 'now'}
                className={`delete-mode__option ${bulkMode === 'now' ? 'is-active' : ''}`.trim()}
                onClick={() => setBulkMode('now')}
                disabled={bulkBusy}
              >
                <strong>Сейчас</strong>
                <span>
                  Сразу после подтверждения текущий трек будет заменён следующим доступным, затем
                  файлы удалятся, если движок их не использует.
                </span>
              </button>
            </div>
            {bulkError && (
              <div className="delete-error" role="alert">
                <strong>Не удалось удалить выбранные треки</strong>
                <p className="delete-error__message">{bulkError}</p>
                {bulkErrorHint && <p className="delete-error__hint">{bulkErrorHint}</p>}
              </div>
            )}
          </>
        )}
      </Modal>

      <Modal
        open={addToPlaylistOpen}
        onClose={() => {
          if (bulkBusy) return;
          setAddToPlaylistError(null);
          setAddToPlaylistOpen(false);
        }}
        title="Добавить в плейлист"
        description={`Выбрано треков: ${selectedIds.length}`}
        footer={
          <>
            <Button
              variant="ghost"
              onClick={() => {
                setAddToPlaylistError(null);
                setAddToPlaylistOpen(false);
              }}
              disabled={bulkBusy}
            >
              Отмена
            </Button>
            <Button
              variant="primary"
              onClick={() => void addSelectionToPlaylist()}
              loading={bulkBusy}
              disabled={!addTargetPlaylist}
            >
              Добавить
            </Button>
          </>
        }
      >
        {playlists.loading && !playlists.data ? (
          <LoadingState label="Загружаем плейлисты…" rows={2} />
        ) : playlists.data && playlists.data.length > 0 ? (
          <SelectField
            label="Плейлист"
            value={addTargetPlaylist}
            onChange={(event) => setAddTargetPlaylist(event.target.value)}
          >
            <option value="">Выберите плейлист</option>
            {playlists.data.map((playlist) => (
              <option key={playlist.id} value={playlist.id}>
                {playlist.name}
              </option>
            ))}
          </SelectField>
        ) : (
          <EmptyState compact title="Плейлистов нет" description="Создайте плейлист в разделе «Плейлисты»." />
        )}
        {addToPlaylistError && (
          <p className="form-error" role="alert">
            {addToPlaylistError}
          </p>
        )}
      </Modal>
    </div>
  );
}
