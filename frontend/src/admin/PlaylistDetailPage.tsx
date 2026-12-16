import { useEffect, useMemo, useRef, useState } from 'react';
import { Link, useNavigate, useParams } from 'react-router-dom';
import {
  ChevronLeft,
  Download,
  GripVertical,
  Hourglass,
  ImageOff,
  MoreHorizontal,
  Pencil,
  Play,
  Plus,
  RefreshCw,
  Repeat,
  Repeat1,
  RotateCw,
  Shuffle,
  ShieldAlert,
  Square,
  Trash2,
  Upload,
  X,
} from 'lucide-react';
import {
  Button,
  Chip,
  IconButton,
  MetaRow,
  Panel,
  TextAreaField,
  TextField,
} from '../components/ui';
import { Cover } from '../components/Cover';
import { ConfirmDialog, Modal } from '../components/Modal';
import { EmptyState, ErrorState, LoadingState } from '../components/States';
import { MenuButton } from '../components/Menu';
import { DuplicateBadge } from '../components/DuplicateBadge';
import { TrackMenu } from '../components/TrackMenu';
import { DeleteTrackDialog } from '../components/DeleteTrackDialog';
import { ManualOverrideBanner } from '../components/ManualOverrideBanner';
import { TemporarySwitchDialog } from '../components/SourceControl';
import { PendingSwitchPanel } from '../components/PendingSwitchPanel';
import { InlineError } from '../components/States';
import { useToast } from '../components/Toasts';
import { useResource } from '../lib/hooks';
import { useLive } from '../lib/live';
import { useStationLifecycle, useStationRevisionBaseline } from '../lib/station-lifecycle';
import { playlistAirMarker, playlistAirState } from '../lib/playlist-air';
import { usePlaylistSettings } from '../lib/playlist-settings';
import { useDataChanged, notifyDataChanged } from '../lib/refresh';
import { describeStationStatus } from '../lib/status';
import { api, ApiError, errorMessage } from '../lib/api';
import { isStaleStateError } from '../lib/apply-result';
import { formatDuration, formatLongDuration, repeatLabel, tracksLabel } from '../lib/format';
import { useStationPath } from '../lib/routes';
import type { AddTracksResult, ExportComposition, Track } from '../lib/types';
import { AddTracksDialog } from './AddTracksDialog';
import { TrackEditorDialog } from './TrackEditorDialog';
import { ExportDialog } from './ExportDialog';

const COVER_MAX_BYTES = 8 * 1024 * 1024;
const COVER_TYPES = ['image/jpeg', 'image/png', 'image/webp'];

export function PlaylistDetailPage() {
  const { id } = useParams<{ id: string }>();
  const navigate = useNavigate();
  const stationPath = useStationPath();
  const toast = useToast();
  const { now, revision, reloadControl } = useLive();
  const lifecycle = useStationLifecycle();
  const revisionBaseline = useStationRevisionBaseline();
  const settingsStore = usePlaylistSettings();

  const detail = useResource(
    () => (id ? api.admin.playlists.get(id) : Promise.reject(new ApiError(0, 'no_playlist', 'Плейлист не выбран'))),
    [id],
  );
  useDataChanged(() => void detail.reload(true));

  const playlist = detail.data?.playlist ?? null;
  const stored = settingsStore.get(playlist?.id);
  const shuffle = stored?.shuffle ?? playlist?.shuffle ?? false;
  const repeatMode = stored?.repeatMode ?? playlist?.repeatMode ?? 'none';
  const repeatGovernedBy = stored?.repeatGovernedBy ?? playlist?.repeatGovernedBy ?? null;
  const state = lifecycle.state;
  const [ordered, setOrdered] = useState<Track[]>([]);
  const [actionBusy, setActionBusy] = useState<string | null>(null);
  const [removingId, setRemovingId] = useState<string | null>(null);
  const [addOpen, setAddOpen] = useState(false);
  const [editOpen, setEditOpen] = useState(false);
  const [editTrack, setEditTrack] = useState<Track | null>(null);
  const [deleteTrack, setDeleteTrack] = useState<Track | null>(null);
  const [exportComposition, setExportComposition] = useState<ExportComposition | null>(null);
  const [deleteOpen, setDeleteOpen] = useState(false);
  const [tempOpen, setTempOpen] = useState(false);
  const [cyclePending, setCyclePending] = useState<number | null>(null);
  const [editName, setEditName] = useState('');
  const [editDescription, setEditDescription] = useState('');
  const [editError, setEditError] = useState<string | null>(null);
  const [deleteError, setDeleteError] = useState<string | null>(null);
  const [formBusy, setFormBusy] = useState(false);
  const [coverBusy, setCoverBusy] = useState(false);
  const [savingOrder, setSavingOrder] = useState(false);
  const [dragOver, setDragOver] = useState<number | null>(null);
  const dragFrom = useRef<number | null>(null);
  const coverInputRef = useRef<HTMLInputElement | null>(null);
  const [canDrag] = useState(() => window.matchMedia('(pointer: fine)').matches);

  useEffect(() => {
    if (detail.data) setOrdered(detail.data.tracks);
  }, [detail.data]);

  useEffect(() => {
    if (revision > 0) void detail.reload(true);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [revision]);

  useEffect(() => {
    if (cyclePending === null || !state) return;
    if (state.appliedRevision !== null && state.appliedRevision >= cyclePending) {
      toast.notify('success', 'Новые треки включены в текущий цикл');
      setCyclePending(null);
      refresh();
      void settingsStore.refresh();
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [cyclePending, state?.appliedRevision, toast]);

  // applied_revision может измениться без нового state_revision. Пока
  // применение не подтверждено, перечитываем состояние, не дожидаясь SSE.
  useEffect(() => {
    if (cyclePending === null) return;
    const timer = window.setInterval(() => reloadControl(), 1000);
    return () => window.clearInterval(timer);
  }, [cyclePending, reloadControl]);

  const existingIds = useMemo(() => new Set(ordered.map((track) => track.id)), [ordered]);
  const totalDuration = useMemo(() => {
    if (playlist) return playlist.duration;
    return ordered.reduce((sum, track) => sum + (track.duration ?? 0), 0);
  }, [ordered, playlist]);

  const refresh = () => {
    void detail.reload(true);
    notifyDataChanged();
  };

  const recoverStaleState = async () => {
    await revisionBaseline.refresh();
    reloadControl();
    void detail.reload(true);
    void settingsStore.refresh();
    notifyDataChanged();
  };

  const reportPlaylistError = async (
    caught: unknown,
    onError?: (message: string | null) => void,
  ): Promise<void> => {
    const message = errorMessage(caught);
    if (isStaleStateError(caught)) {
      await recoverStaleState();
      const conflict = `${message} Данные обновлены — проверьте изменения и повторите действие.`;
      onError?.(conflict);
      toast.notify('error', conflict);
      return;
    }
    onError?.(message);
    toast.notify('error', message);
  };

  const startPlaylistAction = async (mode: 'now' | 'next' = 'now', restart = false) => {
    if (!playlist || playlist.trackCount === 0) return;
    await lifecycle.startPlaylist(playlist.id, mode, restart);
  };

  const cycleRepeat = async () => {
    if (!playlist) return;
    await settingsStore.cycleRepeat(playlist.id);
  };

  const toggleShuffle = async () => {
    if (!playlist) return;
    const current = settingsStore.get(playlist.id)?.shuffle ?? false;
    await settingsStore.setShuffle(playlist.id, !current);
  };

  const addToRotation = async () => {
    if (!playlist) return;
    setActionBusy('rotation');
    try {
      const result = await api.admin.playlists.toRotation(playlist.id, {
        revision: revisionBaseline.current(),
      });
      revisionBaseline.record(result.stateRevision);
      if (result.application === 'error' || result.error) {
        toast.notify(
          'error',
          `Плейлист добавлен в ротацию, но движок не подтвердил применение${result.error ? `: ${result.error}` : ''}`,
        );
      } else {
        toast.notify('success', 'Плейлист добавлен в ротацию');
      }
      notifyDataChanged();
    } catch (caught) {
      await reportPlaylistError(caught);
    } finally {
      setActionBusy(null);
    }
  };

  const persistOrder = async (next: Track[]) => {
    if (!playlist || playlist.system) return;
    if ((detail.data?.tracksTotal ?? ordered.length) > ordered.length) return;
    const previous = ordered;
    setOrdered(next);
    setSavingOrder(true);
    try {
      const result = await api.admin.playlists.reorder(
        playlist.id,
        next.map((track) => track.id),
        { revision: revisionBaseline.current() },
      );
      revisionBaseline.record(result.stateRevision);
      if (result.application === 'error' || result.error) {
        toast.notify(
          'error',
          `Порядок сохранён, но движок не подтвердил применение${result.error ? `: ${result.error}` : ''}`,
        );
      } else {
        toast.notify('success', 'Порядок треков сохранён');
      }
      refresh();
    } catch (caught) {
      setOrdered(previous);
      await reportPlaylistError(caught);
    } finally {
      setSavingOrder(false);
    }
  };

  const handleDrop = (index: number) => {
    const from = dragFrom.current;
    dragFrom.current = null;
    setDragOver(null);
    if (from === null || from === index || savingOrder) return;
    const next = [...ordered];
    const [moved] = next.splice(from, 1);
    if (!moved) return;
    next.splice(index, 0, moved);
    void persistOrder(next);
  };

  const moveByButtons = (index: number, direction: -1 | 1) => {
    const target = index + direction;
    if (target < 0 || target >= ordered.length || savingOrder) return;
    const next = [...ordered];
    const [moved] = next.splice(index, 1);
    if (!moved) return;
    next.splice(target, 0, moved);
    void persistOrder(next);
  };

  const playTrackInAir = async (track: Track) => {
    if (state?.desired !== 'playing') {
      toast.notify('info', 'Сначала запустите эфир');
      return;
    }
    try {
      await api.admin.tracks.playNow(track.id);
      toast.notify('success', 'Трек отправлен в эфир');
      notifyDataChanged();
    } catch (caught) {
      toast.notify('error', errorMessage(caught));
    }
  };

  const removeTrack = async (track: Track) => {
    if (!playlist || playlist.system) return;
    setRemovingId(track.id);
    try {
      const result = await api.admin.playlists.removeTrack(playlist.id, track.id, {
        revision: revisionBaseline.current(),
      });
      revisionBaseline.record(result.stateRevision);
      setOrdered((current) => current.filter((item) => item.id !== track.id));
      if (result.application === 'error' || result.error) {
        toast.notify(
          'error',
          `Трек убран из плейлиста, но движок не подтвердил применение${result.error ? `: ${result.error}` : ''}`,
        );
      } else {
        toast.notify('success', 'Трек убран из плейлиста');
      }
      refresh();
    } catch (caught) {
      await reportPlaylistError(caught);
    } finally {
      setRemovingId(null);
    }
  };

  const onTracksAdded = (result: AddTracksResult) => {
    revisionBaseline.record(result.stateRevision);
    if (result.added === 0) return;
    void detail.reload(true);
    void settingsStore.refresh();
    if (!result.inCurrentCycle) {
      setCyclePending(null);
      return;
    }
    if (result.application === 'applied') {
      setCyclePending(null);
      toast.notify('success', 'Новые треки включены в текущий цикл');
      return;
    }
    if (result.application === 'pending') {
      setCyclePending(result.stateRevision ?? state?.revision ?? -1);
      return;
    }
    if (result.application === 'error' || result.error) {
      setCyclePending(null);
      toast.notify(
        'error',
        `Треки добавлены, но движок не подтвердил применение${result.error ? `: ${result.error}` : ''}`,
      );
      return;
    }
    setCyclePending(null);
  };

  const openEdit = () => {
    if (!playlist) return;
    setEditName(playlist.name);
    setEditDescription(playlist.description ?? '');
    setEditError(null);
    setEditOpen(true);
  };

  const saveEdit = async () => {
    if (!playlist) return;
    if (playlist.system) {
      setEditOpen(false);
      return;
    }
    if (!editName.trim()) {
      toast.notify('error', 'Название не может быть пустым');
      return;
    }
    setFormBusy(true);
    setEditError(null);
    try {
      const result = await api.admin.playlists.update(
        playlist.id,
        {
          name: editName.trim(),
          description: editDescription.trim() || null,
        },
        { revision: revisionBaseline.current() },
      );
      revisionBaseline.record(result.stateRevision);
      if (result.application === 'error' || result.error) {
        toast.notify(
          'error',
          `Плейлист обновлён, но движок не подтвердил применение${result.error ? `: ${result.error}` : ''}`,
        );
      } else {
        toast.notify('success', 'Плейлист обновлён');
      }
      setEditOpen(false);
      setEditError(null);
      refresh();
    } catch (caught) {
      await reportPlaylistError(caught, setEditError);
    } finally {
      setFormBusy(false);
    }
  };

  const confirmDelete = async () => {
    if (!playlist || playlist.system) return;
    setFormBusy(true);
    setDeleteError(null);
    try {
      const result = await api.admin.playlists.remove(playlist.id, {
        revision: revisionBaseline.current(),
      });
      revisionBaseline.record(result.stateRevision);
      if (result.application === 'error' || result.error) {
        toast.notify(
          'error',
          `Плейлист удалён, но движок не подтвердил применение${result.error ? `: ${result.error}` : ''}`,
        );
      } else {
        toast.notify('success', 'Плейлист удалён');
      }
      notifyDataChanged();
      navigate(stationPath('/playlists'));
    } catch (caught) {
      await reportPlaylistError(caught, setDeleteError);
      setFormBusy(false);
    }
  };

  const uploadCover = async (file: File) => {
    if (!playlist) return;
    if (!COVER_TYPES.includes(file.type)) {
      toast.notify('error', 'Поддерживаются JPEG, PNG и WebP');
      if (coverInputRef.current) coverInputRef.current.value = '';
      return;
    }
    if (file.size > COVER_MAX_BYTES) {
      toast.notify('error', 'Обложка больше 8 МБ');
      if (coverInputRef.current) coverInputRef.current.value = '';
      return;
    }
    setCoverBusy(true);
    try {
      await api.admin.playlists.uploadCover(playlist.id, file);
      toast.notify('success', 'Обложка обновлена');
      await detail.reload(true);
      notifyDataChanged();
    } catch (caught) {
      toast.notify('error', errorMessage(caught));
    } finally {
      setCoverBusy(false);
      if (coverInputRef.current) coverInputRef.current.value = '';
    }
  };

  const resetCover = async () => {
    if (!playlist) return;
    setCoverBusy(true);
    try {
      await api.admin.playlists.resetCover(playlist.id);
      toast.notify('success', 'Вернули автоматическую обложку');
      await detail.reload(true);
      notifyDataChanged();
    } catch (caught) {
      toast.notify('error', errorMessage(caught));
    } finally {
      setCoverBusy(false);
    }
  };

  if (detail.loading && !detail.data) {
    return (
      <div className="page">
        <LoadingState label="Загружаем плейлист…" rows={4} />
      </div>
    );
  }

  if (detail.error && !detail.data) {
    return (
      <div className="page">
        <Link to={stationPath('/playlists')} className="back-link">
          <ChevronLeft size={16} aria-hidden="true" /> Все плейлисты
        </Link>
        <ErrorState message={detail.error} onRetry={() => void detail.reload()} />
      </div>
    );
  }

  if (!playlist) {
    return (
      <div className="page">
        <EmptyState title="Плейлист не найден" description="Возможно, он был удалён." />
      </div>
    );
  }

  const isSystem = playlist.system;
  const isEmpty = playlist.trackCount === 0;
  const tracksTotal = detail.data?.tracksTotal ?? ordered.length;
  const limited = tracksTotal > ordered.length;
  const canReorder = !isSystem && !savingOrder && !limited;
  const pendingTarget = lifecycle.pendingPlaylistTarget(playlist.id);
  const pendingSourceSelected = state?.pendingSource?.playlistId === playlist.id;
  const switchPending = pendingTarget.pending;
  const air = playlistAirState({
    playlistId: playlist.id,
    state,
    now,
    awaiting: switchPending && pendingTarget.mode === 'next',
  });
  const marker = playlistAirMarker(air);
  const isLive = air === 'live';
  const isSilent = air === 'silent';
  const isPending = air === 'pending';
  const isStartingAir = air === 'starting' || air === 'reconnecting';
  const isErrorAir = air === 'error';
  const controlKind = lifecycle.control.kind;
  const blocked = lifecycle.forbidden || lifecycle.missing;
  const dataUnknown = controlKind === 'unknown' || blocked;
  const maintenance = controlKind === 'maintenance';
  const stopping = controlKind === 'stopping';
  const starting = controlKind === 'starting';
  const fault = controlKind === 'fault';
  const stopped = controlKind === 'stopped' || controlKind === 'empty_source';
  const effectiveSource = state?.effectiveSource?.playlistId === playlist.id;
  const markerClass = dataUnknown
    ? 'playlist-selected-marker'
    : maintenance || stopping
      ? 'playlist-awaiting-marker'
      : isLive
        ? 'playlist-live-marker'
        : isPending || isStartingAir
          ? 'playlist-awaiting-marker'
          : isErrorAir
            ? 'playlist-error-marker'
            : 'playlist-selected-marker';
  const markerText = dataUnknown
    ? null
    : maintenance
      ? 'Обслуживание'
      : stopping
        ? 'Останавливается…'
        : marker ?? (isSilent ? describeStationStatus(state?.status, state?.reason).shortLabel : null);
  const otherOperationPending = lifecycle.pending !== null && !switchPending;

  let mainLabel = 'Запустить эфир';
  let mainIcon = Play;
  let mainTone: 'start' | 'stop' | 'neutral' | 'warning' = 'start';
  let mainDisabled = false;
  let mainLoading = false;
  let mainTitle = 'Запустить эфир с выбранного плейлиста';
  let mainAction: (() => void) | null = null;
  let showStopSecondary = false;
  let stopSecondaryLabel = 'Остановить эфир';
  let showAfterSecondary = false;
  let showRefresh = false;
  let hint: string | null = null;
  let hintKind: string | null = null;
  let showEmptyActions = false;

  if (blocked) {
    mainLabel = 'Недоступно';
    mainIcon = ShieldAlert;
    mainTone = 'neutral';
    mainDisabled = true;
    mainTitle = 'Управление эфиром недоступно';
  } else if (dataUnknown) {
    mainLabel = 'Состояние уточняется';
    mainIcon = RefreshCw;
    mainTone = 'neutral';
    mainDisabled = true;
    showRefresh = true;
    hint = 'Состояние эфира уточняется. Обновите данные.';
    hintKind = 'unknown';
  } else if (maintenance) {
    mainLabel = 'Обслуживание';
    mainIcon = ShieldAlert;
    mainTone = 'warning';
    mainDisabled = true;
    showRefresh = true;
    showStopSecondary = state?.desired === 'playing';
    stopSecondaryLabel = 'Остановить эфир';
    hint =
      state?.desired === 'playing'
        ? 'Станция на обслуживании. Эфир не вещает, намерение сохранено.'
        : 'Станция на обслуживании. Управление вернётся после восстановления.';
    hintKind = 'maintenance';
  } else if (stopping) {
    mainLabel = 'Останавливается…';
    mainIcon = Square;
    mainTone = 'stop';
    mainDisabled = true;
    mainLoading = true;
    hint = 'Подтверждаем остановку эфира на сервере…';
  } else if (stopped) {
    if (isEmpty) {
      mainLabel = 'Запустить эфир';
      mainIcon = Play;
      mainTone = 'start';
      mainDisabled = true;
      hint = isSystem
        ? 'Медиатека пуста. Загрузите музыку, чтобы запустить «Всю медиатеку» в эфир.'
        : 'В плейлисте нет доступных треков. Добавьте треки, чтобы запустить эфир.';
      hintKind = 'empty';
      showEmptyActions = true;
      mainTitle = 'В плейлисте нет доступных треков';
    } else {
      mainLabel = 'Запустить эфир';
      mainIcon = Play;
      mainTone = 'start';
      mainDisabled = otherOperationPending;
      mainLoading = switchPending && pendingTarget.mode === 'now';
      mainTitle = 'Запустить эфир с выбранного плейлиста';
      mainAction = () => void startPlaylistAction('now');
    }
  } else if (effectiveSource) {
    if (starting) {
      const recovering = lifecycle.displayReason === 'recovering';
      mainLabel = recovering ? 'Восстанавливается…' : 'Запускается…';
      mainIcon = Play;
      mainTone = 'start';
      mainDisabled = true;
      mainLoading = true;
      showStopSecondary = true;
      stopSecondaryLabel = 'Остановить запуск';
      hint = recovering
        ? 'Эфир восстанавливается. Ждём подтверждения сервера.'
        : 'Ждём подтверждения эфира от сервера. Повторный запуск не требуется.';
      hintKind = 'starting';
    } else if (fault) {
      mainLabel = 'Повторить запуск';
      mainIcon = RotateCw;
      mainTone = 'start';
      mainDisabled = lifecycle.pending?.kind === 'stop';
      mainLoading = switchPending;
      mainTitle = 'Повторить запуск';
      mainAction = () => void startPlaylistAction('now');
      showStopSecondary = true;
      stopSecondaryLabel = 'Остановить эфир';
      hint = 'Сервер сообщает об ошибке эфира. Повторите запуск или остановите эфир.';
      hintKind = 'fault';
    } else {
      mainLabel = 'Остановить эфир';
      mainIcon = Square;
      mainTone = 'stop';
      mainDisabled = blocked;
      mainTitle =
        state?.mode === 'auto'
          ? 'Остановить вещание всей станции, включая расписание'
          : 'Остановить эфир всей выбранной станции';
      mainAction = () => void lifecycle.stopBroadcast();
      if (isEmpty) {
        hint = 'Плейлист пуст, но эфир станции включён. Остановить его можно этой кнопкой.';
        hintKind = 'source-empty';
      } else if (lifecycle.control.hint) {
        hint = lifecycle.control.hint;
        hintKind = lifecycle.control.hintKind;
      }
    }
  } else {
    // Станция вещает другой источник: включаем этот плейлист сразу или после трека.
    if (isEmpty) {
      mainLabel = 'Включить в эфир';
      mainIcon = Play;
      mainTone = 'start';
      mainDisabled = true;
      hint = isSystem
        ? 'Медиатека пуста. Загрузите музыку, чтобы включить «Всю медиатеку» в эфир.'
        : 'В плейлисте нет доступных треков. Добавьте треки, чтобы включить его в эфир.';
      hintKind = 'empty';
      showEmptyActions = true;
      mainTitle = 'В плейлисте нет доступных треков';
    } else if (starting) {
      mainLabel = 'Включить в эфир';
      mainIcon = Play;
      mainTone = 'start';
      mainDisabled = true;
      hint = 'Сначала дождитесь подтверждения запуска текущего эфира.';
      hintKind = 'starting';
    } else if (isPending && pendingSourceSelected) {
      mainLabel = 'Ожидает переключения';
      mainIcon = Hourglass;
      mainTone = 'warning';
      mainDisabled = true;
    } else {
      mainLabel = 'Включить в эфир';
      mainIcon = Play;
      mainTone = 'start';
      mainDisabled = otherOperationPending;
      mainLoading = switchPending && pendingTarget.mode === 'now';
      mainTitle = 'Сразу переключить эфир станции на этот плейлист';
      mainAction = () => void startPlaylistAction('now');
      showAfterSecondary = true;
    }
  }

  const broadcastError =
    lifecycle.error && lifecycle.error.scope === 'broadcast' ? lifecycle.error : null;
  const autoModeNote =
    state?.mode === 'auto' && effectiveSource && (isLive || fault || starting) && !dataUnknown;
  const pendingNote =
    switchPending &&
    !(pendingTarget.mode === 'next' && pendingSourceSelected) &&
    !dataUnknown
      ? pendingTarget.mode === 'next'
        ? `Отправляем переключение после текущего трека: ${playlist.name}…`
        : `Переключаем на «${playlist.name}»…`
      : null;

  const openPlaylistExport = () => {
    const sizeKnown = ordered.every((track) => track.size !== null);
    setExportComposition({
      scope: isSystem ? 'library' : 'playlist',
      playlistId: isSystem ? undefined : playlist.id,
      title: playlist.name,
      coverUrl: playlist.coverUrl,
      count: playlist.trackCount,
      size: sizeKnown ? ordered.reduce((sum, track) => sum + (track.size ?? 0), 0) : null,
      partialSize: limited,
    });
  };

  return (
    <div className="page page--playlist-detail">
      <Link to={stationPath('/playlists')} className="back-link">
        <ChevronLeft size={16} aria-hidden="true" /> Все плейлисты
      </Link>

      <ManualOverrideBanner />

      <Panel className="playlist-head">
        <div className="playlist-head__cover">
          <button
            type="button"
            className="playlist-head__cover-button"
            onClick={openEdit}
            title="Изменить обложку плейлиста"
            aria-label="Изменить обложку плейлиста"
          >
            <Cover
              src={playlist.coverUrl}
              alt={`Обложка плейлиста ${playlist.name}`}
              size="lg"
              rounded="lg"
            />
          </button>
        </div>
        <div className="playlist-head__info">
          <div className="playlist-head__eyebrow">
            <span className="eyebrow">Плейлист</span>
            {isSystem && <span className="playlist-system-label">Системный</span>}
            {markerText && <span className={markerClass}>{markerText}</span>}
          </div>
          <h1 className="playlist-head__name">{playlist.name}</h1>
          <p className="playlist-head__desc">{playlist.description || 'Без описания'}</p>
          <MetaRow>
            <span className="meta-item">{tracksLabel(playlist.trackCount)}</span>
            <span className="meta-item">{formatLongDuration(totalDuration)}</span>
            {shuffle && <Chip tone="accent">Перемешивание</Chip>}
            <Chip tone="neutral">{repeatLabel(repeatMode)}</Chip>
            {repeatGovernedBy === 'rotation' && (
              <Chip tone="warning">Повтор определяется ротацией</Chip>
            )}
            {playlist.pendingDeleteCount ? (
              <Chip tone="warning">
                {playlist.pendingDeleteCount} ждут удаления после эфира
              </Chip>
            ) : null}
          </MetaRow>

          <div className="playlist-head__actions">
            <Button
              variant="secondary"
              size="lg"
              icon={mainIcon}
              className={`playlist-air-btn broadcast-btn broadcast-btn--${mainTone}`}
              onClick={() => mainAction?.()}
              loading={mainLoading}
              disabled={mainDisabled}
              title={mainTitle}
              data-testid="playlist-broadcast-main"
            >
              {mainLabel}
            </Button>
            {showStopSecondary && (
              <Button
                variant="secondary"
                size="md"
                icon={Square}
                className="broadcast-btn broadcast-btn--stop-secondary"
                onClick={() => void lifecycle.stopBroadcast()}
                loading={lifecycle.pending?.kind === 'stop'}
                disabled={blocked || lifecycle.pending?.kind === 'stop'}
                title="Остановить эфир"
              >
                {stopSecondaryLabel}
              </Button>
            )}
            {showAfterSecondary && (
              <Button
                variant="secondary"
                size="md"
                icon={Hourglass}
                className="playlist-after-btn"
                onClick={() => void startPlaylistAction('next')}
                loading={switchPending && pendingTarget.mode === 'next'}
                disabled={blocked || lifecycle.pending !== null}
                title="Играть следующим"
              >
                После текущего трека
              </Button>
            )}
            {showRefresh && (
              <Button
                variant="ghost"
                size="md"
                icon={RefreshCw}
                loading={lifecycle.refreshing}
                onClick={() => void lifecycle.refresh()}
              >
                Обновить
              </Button>
            )}
            <MenuButton
              label="Варианты запуска плейлиста"
              items={[
                {
                  label: 'Начать сначала',
                  onSelect: () => void startPlaylistAction('now', true),
                  disabled:
                    isEmpty ||
                    blocked ||
                    dataUnknown ||
                    maintenance ||
                    lifecycle.pending !== null,
                },
                {
                  label: 'Временное переключение',
                  onSelect: () => setTempOpen(true),
                  disabled: blocked || dataUnknown || maintenance || lifecycle.pending !== null,
                },
              ]}
              align="start"
            />
            <Button
              variant="secondary"
              icon={Download}
              onClick={openPlaylistExport}
              disabled={isEmpty}
              title={isEmpty ? 'В плейлисте нет треков' : 'Скачать плейлист'}
            >
              Скачать
            </Button>
            <Button
              variant={shuffle ? 'secondary' : 'ghost'}
              icon={Shuffle}
              onClick={() => void toggleShuffle()}
              className={shuffle ? 'is-selected' : ''}
              title="Перемешать остаток"
            >
              {shuffle ? 'Перемешивание вкл.' : 'Перемешивание выкл.'}
            </Button>
            <Button
              variant={repeatMode !== 'none' ? 'secondary' : 'ghost'}
              icon={repeatMode === 'one' ? Repeat1 : Repeat}
              onClick={() => void cycleRepeat()}
              className={repeatMode !== 'none' ? 'is-selected' : ''}
              title="Сменить повтор"
            >
              {repeatLabel(repeatMode)}
            </Button>
            {!isSystem && (
              <Button variant="secondary" icon={Plus} onClick={() => setAddOpen(true)}>
                Добавить треки
              </Button>
            )}
            <MenuButton
              label="Другие действия с плейлистом"
              icon={MoreHorizontal}
              items={[
                ...(isSystem
                  ? []
                  : [
                      {
                        label: 'Изменить плейлист',
                        icon: Pencil,
                        onSelect: openEdit,
                      },
                    ]),
                {
                  label: 'Добавить в ротацию',
                  icon: RotateCw,
                  onSelect: () => void addToRotation(),
                  disabled: actionBusy === 'rotation',
                },
                ...(isSystem
                  ? []
                  : [
                      {
                        label: 'Удалить плейлист',
                        icon: Trash2,
                        danger: true,
                        separatorBefore: true,
                        onSelect: () => {
                          setDeleteError(null);
                          setDeleteOpen(true);
                        },
                      },
                    ]),
              ]}
            />
          </div>

          {pendingNote && (
            <p className="playlist-switch-note" role="status">
              {pendingNote}
            </p>
          )}
          <PendingSwitchPanel />
          {hint && (
            <p className={`playlist-air-hint playlist-air-hint--${hintKind ?? 'unknown'}`}>
              {hint}
            </p>
          )}
          {showEmptyActions && (
            <div className="playlist-air-links">
              {isSystem ? (
                <Link className="btn btn--secondary btn--sm" to={stationPath('/library?upload=1')}>
                  <Upload size={14} aria-hidden="true" />
                  <span className="btn__label">Загрузить музыку</span>
                </Link>
              ) : (
                <Button
                  variant="secondary"
                  size="sm"
                  icon={Plus}
                  onClick={() => setAddOpen(true)}
                >
                  Добавить треки
                </Button>
              )}
            </div>
          )}
          {autoModeNote && (
            <p className="playlist-air-hint playlist-air-hint--auto">
              Автоматический режим: «Остановить эфир» останавливает вещание всей станции, а не
              только текущий элемент расписания.
            </p>
          )}
          {broadcastError && (
            <div className="playlist-action-error" role="alert">
              <span>{broadcastError.message}</span>
              {broadcastError.diagnosticIds.length > 0 && (
                <span className="playlist-action-error__id">
                  ID: {Array.from(new Set(broadcastError.diagnosticIds)).join(' / ')}
                </span>
              )}
              {broadcastError.kind === 'forbidden' ? (
                <Link className="btn btn--ghost btn--sm" to="/admin/all-stations">
                  Доступные станции
                </Link>
              ) : (
                <Button
                  variant="ghost"
                  size="sm"
                  icon={RefreshCw}
                  onClick={() => void lifecycle.refresh()}
                >
                  {broadcastError.actionLabel}
                </Button>
              )}
            </div>
          )}
          {cyclePending !== null && (
            <p className="playlist-sync-note" role="status">
              Очередь обновится после подтверждения движка…
            </p>
          )}
          {settingsStore.application(playlist.id) === 'pending' && (
            <p className="playlist-sync-note" role="status">
              Настройка сохранена, применяется…
            </p>
          )}
          {settingsStore.error && <InlineError message={settingsStore.error} />}
        </div>
      </Panel>

      <Panel className="playlist-tracks">
        <div className="panel-head">
          <div>
            <h2 className="panel-title">Состав плейлиста</h2>
            <p className="panel-subtitle">
              {isSystem
                ? 'Состав меняется автоматически вместе с медиатекой'
                : savingOrder
                  ? 'Сохраняем порядок…'
                  : limited
                    ? 'Полный состав не загружен — изменение порядка недоступно'
                    : (
                      <>
                        <span className="only-desktop">
                          Перетащите трек за строку, чтобы изменить порядок воспроизведения
                        </span>
                        <span className="only-mobile">Стрелки меняют порядок треков</span>
                      </>
                    )}
            </p>
          </div>
          <span className="muted">{tracksLabel(playlist.trackCount)}</span>
        </div>

        {limited && (
          <p className="panel-note">
            Показаны первые {ordered.length} из {tracksTotal} треков. Полный состав доступен
            движку и учитывается в длительности.
          </p>
        )}

        {ordered.length === 0 ? (
          isSystem ? (
            <EmptyState
              icon={Upload}
              title="Медиатека пуста"
              description="Загрузите музыку — системный плейлист «Вся медиатека» наполнится автоматически."
              action={
                <Link className="btn btn--primary btn--sm" to={stationPath('/library?upload=1')}>
                  <Upload size={14} aria-hidden="true" />
                  <span className="btn__label">Загрузить музыку</span>
                </Link>
              }
            />
          ) : (
            <EmptyState
              icon={Plus}
              title="В плейлисте пока нет треков"
              description="Добавьте музыку из медиатеки, чтобы запустить плейлист в эфир."
              action={
                <Button variant="primary" size="sm" icon={Plus} onClick={() => setAddOpen(true)}>
                  Добавить треки
                </Button>
              }
            />
          )
        ) : (
          <div className="playlist-rows">
            <div className="playlist-row playlist-row--head" aria-hidden="true">
              <span className="playlist-row__index">№</span>
              <span />
              <span>Название</span>
              <span className="playlist-row__album">Альбом</span>
              <span className="playlist-row__duration">Время</span>
              <span />
            </div>
            {ordered.map((track, index) => (
              <div
                key={track.id}
                className={`playlist-row ${dragOver === index ? 'is-drop-target' : ''} ${
                  removingId === track.id ? 'is-removing' : ''
                } ${isSystem ? 'playlist-row--system' : ''}`.trim()}
                draggable={canDrag && !savingOrder && !isSystem && !limited}
                onDragStart={() => {
                  if (!canReorder) return;
                  dragFrom.current = index;
                }}
                onDragEnd={() => {
                  dragFrom.current = null;
                  setDragOver(null);
                }}
                onDragOver={(event) => {
                  if (!canReorder) return;
                  event.preventDefault();
                  if (dragFrom.current !== null && dragFrom.current !== index) setDragOver(index);
                }}
                onDrop={(event) => {
                  if (!canReorder) return;
                  event.preventDefault();
                  handleDrop(index);
                }}
              >
                <span className="playlist-row__index">
                  {!isSystem && <GripVertical size={13} className="playlist-row__grip" aria-hidden="true" />}
                  <button
                    type="button"
                    className="row-play"
                    title="Воспроизвести в эфире"
                    aria-label={`Воспроизвести в эфире: ${track.title}`}
                    disabled={state?.desired !== 'playing' || dataUnknown || maintenance || blocked}
                    onClick={() => void playTrackInAir(track)}
                  >
                    <span className="row-play__number">{index + 1}</span>
                    <Play size={12} className="row-play__icon" aria-hidden="true" />
                  </button>
                </span>
                <Cover src={track.coverUrl} alt="" size="xs" />
                <div className="playlist-row__text">
                  <span className="playlist-row__title-row">
                    <span className="playlist-row__title" title={track.title}>
                      {track.title}
                    </span>
                    {track.isDuplicate && <DuplicateBadge kind={track.duplicateKind} />}
                  </span>
                  <span className="playlist-row__artist">{track.artist ?? '—'}</span>
                </div>
                <span className="playlist-row__album" title={track.album ?? undefined}>
                  {track.album ?? '—'}
                </span>
                <span className="playlist-row__duration">{formatDuration(track.duration)}</span>
                <div className="playlist-row__actions">
                  <TrackMenu
                    track={track}
                    playlistId={playlist.id}
                    systemPlaylist={isSystem}
                    onEdit={setEditTrack}
                    onDelete={setDeleteTrack}
                    onRemoved={refresh}
                  />
                  {!isSystem && (
                    <>
                      <IconButton
                        icon={X}
                        label={`Убрать «${track.title}» из плейлиста`}
                        size="sm"
                        onClick={() => void removeTrack(track)}
                        disabled={removingId !== null}
                      />
                      <span className="playlist-row__move">
                        <IconButton
                          icon={ChevronLeft}
                          label="Переместить выше"
                          size="sm"
                          className="rotate-up"
                          disabled={index === 0 || !canReorder}
                          onClick={() => moveByButtons(index, -1)}
                        />
                        <IconButton
                          icon={ChevronLeft}
                          label="Переместить ниже"
                          size="sm"
                          className="rotate-down"
                          disabled={index === ordered.length - 1 || !canReorder}
                          onClick={() => moveByButtons(index, 1)}
                        />
                      </span>
                    </>
                  )}
                </div>
              </div>
            ))}
          </div>
        )}
      </Panel>

      {!isSystem && (
        <AddTracksDialog
          open={addOpen}
          playlistId={playlist.id}
          existingIds={existingIds}
          onClose={() => setAddOpen(false)}
          onAdded={onTracksAdded}
        />
      )}

      <Modal
        open={editOpen}
        onClose={() => {
          if (formBusy || coverBusy) return;
          setEditError(null);
          setEditOpen(false);
        }}
        title={isSystem ? 'Обложка системного плейлиста' : 'Изменить плейлист'}
        description={
          isSystem
            ? 'Название и состав «Всей медиатеки» фиксированы, обложку можно сменить.'
            : 'Название, описание и обложку можно изменить.'
        }
        footer={
          <>
            <Button
              variant="ghost"
              onClick={() => {
                setEditError(null);
                setEditOpen(false);
              }}
              disabled={formBusy || coverBusy}
            >
              {isSystem ? 'Закрыть' : 'Отмена'}
            </Button>
            {!isSystem && (
              <Button variant="primary" onClick={() => void saveEdit()} loading={formBusy}>
                Сохранить
              </Button>
            )}
          </>
        }
      >
        <div className="form-grid">
          <div className="cover-editor">
            <Cover
              src={playlist.coverUrl}
              alt={`Обложка плейлиста ${playlist.name}`}
              size="lg"
              rounded="lg"
              className="cover-editor__preview"
            />
            <div className="cover-editor__body">
              <span className="cover-editor__title">Обложка плейлиста</span>
              <span className="cover-editor__hint">
                JPEG, PNG или WebP до 8 МБ. Квадратная обложка обрезается автоматически.
              </span>
              <div className="cover-editor__actions">
                <Button
                  variant="secondary"
                  size="sm"
                  icon={Upload}
                  onClick={() => coverInputRef.current?.click()}
                  loading={coverBusy}
                >
                  {playlist.coverKind === 'custom' ? 'Заменить обложку' : 'Загрузить обложку'}
                </Button>
                <Button
                  variant="ghost"
                  size="sm"
                  icon={ImageOff}
                  onClick={() => void resetCover()}
                  disabled={coverBusy || playlist.coverKind !== 'custom'}
                  title={
                    playlist.coverKind === 'custom'
                      ? 'Удалить пользовательскую обложку'
                      : 'Сейчас используется автоматическая обложка'
                  }
                >
                  Вернуть автоматическую обложку
                </Button>
              </div>
            </div>
          </div>
          <input
            ref={coverInputRef}
            type="file"
            accept="image/jpeg,image/png,image/webp"
            className="visually-hidden"
            tabIndex={-1}
            onChange={(event) => {
              const file = event.target.files?.[0];
              if (file) void uploadCover(file);
            }}
          />
          {!isSystem && (
            <>
              <TextField
                label="Название"
                value={editName}
                onChange={(event) => setEditName(event.target.value)}
              />
              <TextAreaField
                label="Описание"
                rows={3}
                value={editDescription}
                onChange={(event) => setEditDescription(event.target.value)}
              />
            </>
          )}
          {editError && (
            <p className="form-error" role="alert">
              {editError}
            </p>
          )}
        </div>
      </Modal>

      {!isSystem && (
        <ConfirmDialog
          open={deleteOpen}
          title="Удалить плейлист?"
          description={
            <>
              Плейлист «{playlist.name}» будет удалён. Треки останутся в медиатеке, но исчезнут из
              плейлиста и будущей очереди, собранной из него.
              {deleteError && (
                <span className="form-error" role="alert" style={{ display: 'block', marginTop: 8 }}>
                  {deleteError}
                </span>
              )}
            </>
          }
          confirmLabel="Удалить"
          danger
          busy={formBusy}
          onConfirm={() => void confirmDelete()}
          onCancel={() => {
            setDeleteError(null);
            setDeleteOpen(false);
          }}
        />
      )}

      <TrackEditorDialog
        open={editTrack !== null}
        track={editTrack}
        onClose={() => setEditTrack(null)}
        onSaved={() => {
          toast.notify('success', 'Трек сохранён');
          setEditTrack(null);
          void detail.reload(true);
          notifyDataChanged();
        }}
      />

      <ExportDialog
        open={exportComposition !== null}
        composition={exportComposition}
        onClose={() => setExportComposition(null)}
      />

      <TemporarySwitchDialog
        open={tempOpen}
        onClose={() => setTempOpen(false)}
        defaultPlaylistId={playlist.id}
      />

      <DeleteTrackDialog
        open={deleteTrack !== null}
        track={deleteTrack}
        onClose={() => setDeleteTrack(null)}
        onDeleted={refresh}
      />
    </div>
  );
}
