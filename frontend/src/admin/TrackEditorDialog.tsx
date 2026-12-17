import { useCallback, useEffect, useRef, useState } from 'react';
import { ImageOff, Tags, Undo2, Upload } from 'lucide-react';
import { Button, TextField } from '../components/ui';
import { Cover } from '../components/Cover';
import { Modal } from '../components/Modal';
import { InlineError } from '../components/States';
import { api, ApiError, errorMessage } from '../lib/api';
import { editorEnrichmentActionLabel } from '../lib/enrichment';
import { formatBytes, formatDuration } from '../lib/format';
import type { Track, TrackEnrichmentInfo } from '../lib/types';
import {
  EnrichmentDialogBody,
  EnrichmentDialogFooter,
  useEnrichmentModalFocus,
  useTrackEnrichmentSession,
} from './TrackEnrichmentDialog';
import type { EnrichmentResolveInfo } from './TrackEnrichmentDialog';

const COVER_MAX_BYTES = 8 * 1024 * 1024;
const COVER_TYPES = ['image/jpeg', 'image/png', 'image/webp'];

interface TrackEditorDialogProps {
  open: boolean;
  track: Track | null;
  onClose: () => void;
  onSaved: (track: Track) => void;
  onEnrichmentChanged?: (
    kind: 'applied' | 'rejected' | 'stale',
    track: Track | null,
  ) => void;
  enrichmentFallbackFocus?: () => HTMLElement | null;
}

export function TrackEditorDialog({
  open,
  track,
  onClose,
  onSaved,
  onEnrichmentChanged,
  enrichmentFallbackFocus,
}: TrackEditorDialogProps) {
  const [title, setTitle] = useState('');
  const [artist, setArtist] = useState('');
  const [album, setAlbum] = useState('');
  const [coverFile, setCoverFile] = useState<File | null>(null);
  const [coverPreview, setCoverPreview] = useState<string | null>(null);
  const [resetCover, setResetCover] = useState(false);
  const [coverInputKey, setCoverInputKey] = useState(0);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [enrichmentInfo, setEnrichmentInfo] = useState<TrackEnrichmentInfo | null>(null);
  const [hasProposal, setHasProposal] = useState(false);
  const [enrichmentMode, setEnrichmentMode] = useState(false);
  const [autoSearch, setAutoSearch] = useState(false);
  const [enrichmentNotice, setEnrichmentNotice] = useState<string | null>(null);
  const [undoBusy, setUndoBusy] = useState(false);
  const [undoBlocked, setUndoBlocked] = useState(false);
  const wasEnrichmentMode = useRef(false);
  const inputRef = useRef<HTMLInputElement | null>(null);
  const mounted = useRef(true);
  const trackId = track?.id ?? null;
  const draftRef = useRef({ title: '', artist: '', album: '' });
  draftRef.current = { title, artist, album };
  const trackRef = useRef<Track | null>(track);
  trackRef.current = track;

  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
    };
  }, []);

  useEffect(() => {
    if (!open) return;
    setTitle(track?.title ?? '');
    setArtist(track?.artist ?? '');
    setAlbum(track?.album ?? '');
    setCoverFile(null);
    setResetCover(false);
    setError(null);
    setEnrichmentMode(false);
    setAutoSearch(false);
    setEnrichmentNotice(null);
    setUndoBusy(false);
    setUndoBlocked(false);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open, trackId]);

  useEffect(() => {
    const was = wasEnrichmentMode.current;
    wasEnrichmentMode.current = enrichmentMode;
    if (!open || was === enrichmentMode) return;
    if (was && !enrichmentMode) {
      const timer = window.setTimeout(() => {
        if (!mounted.current) return;
        const panel = document.querySelector<HTMLElement>('.modal__panel');
        const action =
          panel?.querySelector<HTMLElement>('.track-editor__enrich button:not([disabled])') ??
          panel?.querySelector<HTMLElement>('.track-editor__fields input:not([disabled])');
        try {
          action?.focus();
        } catch {
          /* фокус не критичен для работы окна */
        }
      }, 0);
      return () => window.clearTimeout(timer);
    }
  }, [open, enrichmentMode]);

  useEffect(() => {
    if (!coverFile) {
      setCoverPreview(null);
      return;
    }
    const url = URL.createObjectURL(coverFile);
    setCoverPreview(url);
    return () => URL.revokeObjectURL(url);
  }, [coverFile]);

  const refreshEnrichmentInfo = useCallback(async () => {
    if (!trackId) return;
    try {
      const res = await api.admin.tracks.enrichment.get(trackId);
      if (!mounted.current) return;
      setEnrichmentInfo(res.enrichment);
      setHasProposal(Boolean(res.proposal));
    } catch {
      if (!mounted.current) return;
      setEnrichmentInfo(null);
      setHasProposal(Boolean(trackRef.current?.proposal));
    }
  }, [trackId]);

  useEffect(() => {
    if (!open || !trackId) return;
    setEnrichmentInfo(null);
    setHasProposal(Boolean(track?.proposal));
    setEnrichmentNotice(null);
    void refreshEnrichmentInfo();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open, trackId, refreshEnrichmentInfo]);

  const mergeAppliedTrack = (updated: Track | null) => {
    if (!updated) return;
    const old = trackRef.current;
    const oldTitle = old?.title ?? '';
    const oldArtist = old?.artist ?? '';
    const oldAlbum = old?.album ?? '';
    const draft = draftRef.current;
    // Не затираем несохранённый ввод: обновляем только поля, которые пользователь не менял.
    if (draft.title === oldTitle) setTitle(updated.title ?? '');
    if (draft.artist === oldArtist) setArtist(updated.artist ?? '');
    if (draft.album === oldAlbum) setAlbum(updated.album ?? '');
    setError(null);
  };

  const handleEnrichmentResolved = async (info: EnrichmentResolveInfo) => {
    if (info.kind === 'stale') {
      if (info.track) mergeAppliedTrack(info.track);
      setHasProposal(false);
      onEnrichmentChanged?.('stale', info.track);
      void refreshEnrichmentInfo();
      return;
    }
    const updated = info.track;
    if (info.kind === 'applied') {
      mergeAppliedTrack(updated);
      setEnrichmentNotice('Изменения применены');
    } else {
      setEnrichmentNotice(null);
    }
    setEnrichmentMode(false);
    setHasProposal(false);
    onEnrichmentChanged?.(info.kind, updated);
    void refreshEnrichmentInfo();
  };

  const session = useTrackEnrichmentSession({
    active: open && enrichmentMode,
    trackId,
    initialTrack: track,
    initialHasProposal: hasProposal,
    autoSearch,
    onResolved: handleEnrichmentResolved,
  });
  useEnrichmentModalFocus(open && enrichmentMode, session.status);

  if (!track) return null;

  const preview = coverPreview ?? (resetCover ? track.originalCoverUrl : track.coverUrl);
  const canReset = !resetCover && (Boolean(coverFile) || track.canRevertCover);

  const chooseCover = (file: File) => {
    if (!COVER_TYPES.includes(file.type)) {
      setError('Поддерживаются JPEG, PNG и WebP');
      return;
    }
    if (file.size > COVER_MAX_BYTES) {
      setError('Обложка больше 8 МБ');
      return;
    }
    setError(null);
    setResetCover(false);
    setCoverFile(file);
  };

  const revertCover = () => {
    setCoverFile(null);
    setResetCover(true);
    setCoverInputKey((key) => key + 1);
    setError(null);
  };

  const save = async () => {
    if (!title.trim()) {
      setError('Название трека не может быть пустым');
      return;
    }
    setBusy(true);
    setError(null);
    try {
      const updated = await api.admin.tracks.update(track.id, {
        title: title.trim(),
        artist: artist.trim() || null,
        album: album.trim() || null,
        coverAction: coverFile ? 'replace' : resetCover ? 'revert' : 'keep',
        cover: coverFile,
      });
      onSaved(updated);
    } catch (caught) {
      // Форма и введённые значения остаются на месте.
      setError(errorMessage(caught));
    } finally {
      setBusy(false);
    }
  };

  const openEnrichment = (search: boolean) => {
    if (busy || undoBusy) return;
    setEnrichmentNotice(null);
    setAutoSearch(search);
    setEnrichmentMode(true);
  };

  const undoAuto = async () => {
    if (!track || undoBusy || busy) return;
    setUndoBusy(true);
    setEnrichmentNotice(null);
    try {
      const res = await api.admin.tracks.enrichment.undo(track.id);
      if (!mounted.current) return;
      mergeAppliedTrack(res.track);
      setEnrichmentNotice('Изменение отменено');
      onEnrichmentChanged?.('applied', res.track);
      setUndoBlocked(true);
      setEnrichmentInfo((current) => (current ? { ...current, canUndo: false } : current));
      void refreshEnrichmentInfo();
    } catch (caught) {
      if (!mounted.current) return;
      if (caught instanceof ApiError && caught.status === 409) {
        setEnrichmentNotice('Данные уже изменились.');
        setUndoBlocked(true);
        setEnrichmentInfo((current) => (current ? { ...current, canUndo: false } : current));
        void refreshEnrichmentInfo();
      } else {
        setEnrichmentNotice('Не удалось отменить изменение. Повторить');
      }
    } finally {
      if (mounted.current) setUndoBusy(false);
    }
  };

  const handleModalClose = () => {
    if (busy || undoBusy) return;
    if (session.pending) return;
    if (enrichmentMode) {
      setEnrichmentMode(false);
      void refreshEnrichmentInfo();
      return;
    }
    onClose();
  };

  const showEnrichmentAction = (() => {
    if (!enrichmentInfo) return hasProposal;
    if (enrichmentInfo.complete) return false;
    if (hasProposal) return true;
    return enrichmentInfo.canSearch;
  })();
  const actionLabel =
    showEnrichmentAction
      ? editorEnrichmentActionLabel(enrichmentInfo?.missing ?? [], hasProposal)
      : null;
  const canUndo = Boolean(enrichmentInfo?.canUndo) && !undoBlocked;

  return (
    <Modal
      open={open}
      onClose={handleModalClose}
      title={enrichmentMode ? 'Теги и обложка' : 'Изменить трек'}
      description={
        enrichmentMode
          ? undefined
          : 'Метаданные и обложка меняются только в базе и интерфейсе — исходный аудиофайл не перезаписывается.'
      }
      size={enrichmentMode ? 'lg' : 'md'}
      fallbackFocus={enrichmentFallbackFocus}
      footer={
        enrichmentMode ? (
          <EnrichmentDialogFooter
            session={session}
            onClose={() => {
              setEnrichmentMode(false);
              void refreshEnrichmentInfo();
            }}
          />
        ) : (
          <>
            <Button variant="ghost" onClick={onClose} disabled={busy || undoBusy}>
              Отмена
            </Button>
            <Button
              variant="primary"
              onClick={() => void save()}
              loading={busy}
              disabled={undoBusy}
            >
              Сохранить
            </Button>
          </>
        )
      }
    >
      {enrichmentMode ? (
        <EnrichmentDialogBody session={session} />
      ) : (
        <div className="track-editor">
          <div className="track-editor__cover">
            <Cover src={preview} alt="" size="lg" rounded="lg" className="track-editor__preview" />
            <span className="track-editor__cover-hint">
              {resetCover
                ? 'Будет восстановлена исходная обложка'
                : coverPreview
                  ? 'Новая обложка сохранится вместе с формой'
                  : 'Обложка трека'}
            </span>
            <div className="track-editor__cover-actions">
              <Button
                variant="secondary"
                size="sm"
                icon={Upload}
                onClick={() => inputRef.current?.click()}
                disabled={busy || undoBusy}
              >
                Изменить обложку
              </Button>
              {canReset && (
                <Button
                  variant="ghost"
                  size="sm"
                  icon={ImageOff}
                  onClick={revertCover}
                  disabled={busy || undoBusy}
                  title="Удалить пользовательскую обложку при сохранении"
                >
                  Вернуть исходную
                </Button>
              )}
            </div>
            <input
              key={coverInputKey}
              ref={inputRef}
              type="file"
              accept="image/jpeg,image/png,image/webp"
              className="visually-hidden"
              tabIndex={-1}
              aria-label="Выбрать обложку трека"
              onChange={(event) => {
                const file = event.target.files?.[0];
                if (file) chooseCover(file);
              }}
            />
          </div>

          <div className="track-editor__fields">
            <TextField
              label="Название"
              value={title}
              onChange={(event) => setTitle(event.target.value)}
              disabled={busy || undoBusy}
            />
            <TextField
              label="Исполнитель"
              value={artist}
              onChange={(event) => setArtist(event.target.value)}
              disabled={busy || undoBusy}
            />
            <TextField
              label="Альбом"
              value={album}
              onChange={(event) => setAlbum(event.target.value)}
              disabled={busy || undoBusy}
            />
            <p className="track-editor__meta">
              {formatDuration(track.duration)} · {formatBytes(track.size)}
              {track.sourceFilename ? ` · ${track.sourceFilename}` : ''}
            </p>
            {(actionLabel || canUndo) && (
              <div className="track-editor__enrich">
                {actionLabel && (
                  <Button
                    variant="secondary"
                    size="sm"
                    icon={Tags}
                    onClick={() => openEnrichment(!hasProposal)}
                    disabled={busy || undoBusy}
                  >
                    {actionLabel}
                  </Button>
                )}
                {canUndo && (
                  <Button
                    variant="ghost"
                    size="sm"
                    icon={Undo2}
                    onClick={() => void undoAuto()}
                    loading={undoBusy}
                    disabled={busy || undoBusy}
                  >
                    Вернуть как было
                  </Button>
                )}
              </div>
            )}
            {enrichmentNotice && (
              <p className="track-editor__notice" role="status">
                {enrichmentNotice}
              </p>
            )}
            {error && <InlineError message={error} />}
          </div>
        </div>
      )}
    </Modal>
  );
}
