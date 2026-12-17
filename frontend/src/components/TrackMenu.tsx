import { useEffect, useState } from 'react';
import {
  Download,
  ListPlus,
  Music4,
  Pencil,
  Play,
  SkipForward,
  Trash2,
  X,
} from 'lucide-react';
import { Button } from './ui';
import { MenuButton } from './Menu';
import { SearchableSelect } from './SearchableSelect';
import { Modal } from './Modal';
import { useToast } from './Toasts';
import { useLive } from '../lib/live';
import { useStationLifecycle, useStationRevisionBaseline } from '../lib/station-lifecycle';
import { useResource } from '../lib/hooks';
import { api, errorMessage, trackDownloadUrl } from '../lib/api';
import { isStaleStateError } from '../lib/apply-result';
import { triggerDownload } from '../lib/download';
import { notifyDataChanged } from '../lib/refresh';
import type { Track } from '../lib/types';

interface TrackMenuProps {
  track: Track;
  playlistId?: string | null;
  systemPlaylist?: boolean;
  onEdit: (track: Track) => void;
  onDelete: (track: Track) => void;
  onRemoved?: () => void;
}

function AddToPlaylistDialog({
  track,
  open,
  onClose,
}: {
  track: Track | null;
  open: boolean;
  onClose: () => void;
}) {
  const toast = useToast();
  const revisionBaseline = useStationRevisionBaseline();
  const playlists = useResource(() => api.admin.playlists.list(), []);
  const [target, setTarget] = useState('');
  const [busy, setBusy] = useState(false);
  const [submitError, setSubmitError] = useState<string | null>(null);

  useEffect(() => {
    if (open) {
      setTarget('');
      setSubmitError(null);
    }
  }, [open]);

  const submit = async () => {
    if (!track || !target) return;
    setBusy(true);
    setSubmitError(null);
    try {
      const result = await api.admin.playlists.addTracks(target, [track.id], {
        revision: revisionBaseline.current(),
      });
      revisionBaseline.record(result.stateRevision);
      if (result.added > 0) toast.notify('success', 'Трек добавлен в плейлист');
      else if (result.skipped > 0) toast.notify('info', 'Трек уже есть в этом плейлисте');
      else toast.notify('info', 'Трек недоступен для добавления');
      if (result.application === 'error' || result.error) {
        toast.notify(
          'error',
          `Трек добавлен, но движок не подтвердил применение${result.error ? `: ${result.error}` : ''}`,
        );
      }
      notifyDataChanged();
      onClose();
    } catch (caught) {
      const message = errorMessage(caught);
      if (isStaleStateError(caught)) {
        await revisionBaseline.refresh();
        const conflict = `${message} Данные обновлены — проверьте выбор и повторите действие.`;
        setSubmitError(conflict);
        toast.notify('error', conflict);
      } else {
        setSubmitError(message);
        toast.notify('error', message);
      }
    } finally {
      setBusy(false);
    }
  };

  return (
    <Modal
      open={open}
      onClose={() => (busy ? undefined : onClose())}
      title="Добавить в плейлист"
      size="sm"
      description={track ? `${track.title} · ${track.artist ?? '—'}` : undefined}
      footer={
        <>
          <Button variant="ghost" onClick={onClose} disabled={busy}>
            Отмена
          </Button>
          <Button variant="primary" onClick={() => void submit()} loading={busy} disabled={!target}>
            Добавить
          </Button>
        </>
      }
    >
      {playlists.loading && !playlists.data ? (
        <p className="muted">Загружаем плейлисты…</p>
      ) : (
        <SearchableSelect
          label="Плейлист"
          value={target}
          onChange={setTarget}
          options={[
            { value: '', label: 'Выберите плейлист' },
            ...(playlists.data ?? []).map((playlist) => ({
              value: playlist.id,
              label: playlist.name,
              aliases: [playlist.id],
            })),
          ]}
        />
      )}
      {submitError && (
        <p className="form-error" role="alert">
          {submitError}
        </p>
      )}
    </Modal>
  );
}

/** Единое контекстное меню трека для медиатеки и плейлистов. */
export function TrackMenu({
  track,
  playlistId = null,
  systemPlaylist = false,
  onEdit,
  onDelete,
  onRemoved,
}: TrackMenuProps) {
  const toast = useToast();
  const { now } = useLive();
  const lifecycle = useStationLifecycle();
  const revisionBaseline = useStationRevisionBaseline();
  const desired = lifecycle.state?.desired ?? now?.station.desired ?? 'stopped';
  const airBlocked =
    lifecycle.forbidden ||
    lifecycle.missing ||
    lifecycle.control.kind === 'unknown' ||
    lifecycle.control.kind === 'maintenance';
  const playDisabledHint = airBlocked ? 'Состояние эфира уточняется' : 'Сначала запустите эфир';
  const [addOpen, setAddOpen] = useState(false);
  const [busy, setBusy] = useState(false);

  const action = async (request: () => Promise<void>, message: string) => {
    setBusy(true);
    try {
      await request();
      toast.notify('success', message);
      notifyDataChanged();
    } catch (caught) {
      toast.notify('error', errorMessage(caught));
    } finally {
      setBusy(false);
    }
  };

  const removeFromPlaylist = async () => {
    if (!playlistId || systemPlaylist) return;
    setBusy(true);
    try {
      const result = await api.admin.playlists.removeTrack(playlistId, track.id, {
        revision: revisionBaseline.current(),
      });
      revisionBaseline.record(result.stateRevision);
      if (result.application === 'error' || result.error) {
        toast.notify(
          'error',
          `Трек убран из плейлиста, но движок не подтвердил применение${result.error ? `: ${result.error}` : ''}`,
        );
      } else {
        toast.notify('success', 'Трек убран из плейлиста');
      }
      notifyDataChanged();
      onRemoved?.();
    } catch (caught) {
      const message = errorMessage(caught);
      if (isStaleStateError(caught)) {
        await revisionBaseline.refresh();
        const conflict = `${message} Данные обновлены — проверьте состояние и повторите действие.`;
        toast.notify('error', conflict);
        notifyDataChanged();
      } else {
        toast.notify('error', message);
      }
    } finally {
      setBusy(false);
    }
  };

  return (
    <>
      <MenuButton
        label={`Действия с треком ${track.title}`}
        items={[
          {
            label: 'Воспроизвести сейчас',
            icon: Play,
            disabled: desired !== 'playing' || airBlocked,
            hint: playDisabledHint,
            onSelect: () =>
              void action(() => api.admin.tracks.playNow(track.id), 'Трек отправлен в эфир'),
          },
          {
            label: 'Воспроизвести следующим',
            icon: SkipForward,
            disabled: desired !== 'playing' || airBlocked,
            hint: playDisabledHint,
            onSelect: () =>
              void action(() => api.admin.tracks.playNext(track.id), 'Трек поставлен следующим'),
          },
          {
            label: 'Добавить в очередь',
            icon: Music4,
            onSelect: () =>
              void action(() => api.admin.tracks.enqueue(track.id), 'Трек добавлен в очередь'),
          },
          {
            label: 'Добавить в плейлист',
            icon: ListPlus,
            separatorBefore: true,
            onSelect: () => setAddOpen(true),
          },
          {
            label: 'Изменить трек',
            icon: Pencil,
            onSelect: () => onEdit(track),
          },
          {
            label: 'Скачать трек',
            icon: Download,
            onSelect: () => triggerDownload(trackDownloadUrl(track.id, 'tags')),
          },
          {
            label: 'Скачать оригинал',
            icon: Download,
            onSelect: () => triggerDownload(trackDownloadUrl(track.id, 'original')),
          },
          ...(playlistId && !systemPlaylist
            ? [
                {
                  label: 'Убрать из плейлиста',
                  icon: X,
                  separatorBefore: true,
                  disabled: busy,
                  onSelect: () => void removeFromPlaylist(),
                },
              ]
            : []),
          {
            label: 'Удалить из медиатеки',
            icon: Trash2,
            danger: true,
            separatorBefore: true,
            onSelect: () => onDelete(track),
          },
        ]}
      />
      <AddToPlaylistDialog track={track} open={addOpen} onClose={() => setAddOpen(false)} />
    </>
  );
}
