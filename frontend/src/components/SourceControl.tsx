import { useEffect, useState } from 'react';
import { Hand, Radio } from 'lucide-react';
import { Button } from './ui';
import { Modal } from './Modal';
import { SearchableSelect } from './SearchableSelect';
import { PendingSwitchPanel } from './PendingSwitchPanel';
import { useLive } from '../lib/live';
import { useStationLifecycle } from '../lib/station-lifecycle';
import { usePlaylistSettings } from '../lib/playlist-settings';
import { effectiveSourceName, effectiveSourceWhy } from '../lib/format';
import type { PlaybackMode } from '../lib/types';

export function TemporarySwitchDialog({
  open,
  onClose,
  defaultPlaylistId,
}: {
  open: boolean;
  onClose: () => void;
  defaultPlaylistId: string;
}) {
  const lifecycle = useStationLifecycle();
  const settings = usePlaylistSettings();
  const [playlistId, setPlaylistId] = useState(defaultPlaylistId);
  const [scope, setScope] = useState<'until_schedule_change' | 'indefinite'>(
    'until_schedule_change',
  );
  const busy = lifecycle.commandBusy('override');

  useEffect(() => {
    if (!open) return;
    setPlaylistId(defaultPlaylistId);
    setScope('until_schedule_change');
    lifecycle.clearError();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open, defaultPlaylistId]);

  const submit = async () => {
    if (!playlistId) return;
    const ok = await lifecycle.setOverride(playlistId, scope);
    if (ok) onClose();
  };

  const error = lifecycle.error?.scope === 'source' ? lifecycle.error : null;

  return (
    <Modal
      open={open}
      onClose={() => (busy ? undefined : onClose())}
      title="Временное переключение"
      description="Эфир временно пойдёт по выбранному плейлисту. Режим и выбранный источник сохранятся."
      footer={
        <>
          <Button variant="ghost" onClick={onClose} disabled={busy}>
            Отмена
          </Button>
          <Button variant="primary" onClick={() => void submit()} loading={busy} disabled={!playlistId}>
            Включить
          </Button>
        </>
      }
    >
      <div className="form-grid">
        <SearchableSelect
          label="Плейлист"
          value={playlistId}
          onChange={setPlaylistId}
          options={[
            { value: '', label: 'Выберите плейлист' },
            ...(settings.playlists ?? []).map((playlist) => ({
              value: playlist.id,
              label: playlist.name,
              aliases: [playlist.id],
            })),
          ]}
        />
        <div className="source-scope" role="radiogroup" aria-label="Длительность переключения">
          <button
            type="button"
            role="radio"
            aria-checked={scope === 'until_schedule_change'}
            className={`source-scope__option ${scope === 'until_schedule_change' ? 'is-active' : ''}`.trim()}
            onClick={() => setScope('until_schedule_change')}
          >
            До ближайшей смены расписания
          </button>
          <button
            type="button"
            role="radio"
            aria-checked={scope === 'indefinite'}
            className={`source-scope__option ${scope === 'indefinite' ? 'is-active' : ''}`.trim()}
            onClick={() => setScope('indefinite')}
          >
            До отмены
          </button>
        </div>
        {error && (
          <p className="form-error" role="alert">
            {error.message}
            {error.diagnosticIds.length > 0 && (
              <>
                {' '}
                <span className="source-control__error-id">
                  ID: {Array.from(new Set(error.diagnosticIds)).join(' / ')}
                </span>
              </>
            )}
          </p>
        )}
      </div>
    </Modal>
  );
}

export function SourceControl({ compact = false }: { compact?: boolean }) {
  const { controlError } = useLive();
  const lifecycle = useStationLifecycle();
  const settings = usePlaylistSettings();
  const state = lifecycle.state;
  const [tempOpen, setTempOpen] = useState(false);

  const targetId =
    state?.mode === 'auto'
      ? state.programPlaylistId ?? ''
      : state?.selectedPlaylistId ?? state?.programPlaylistId ?? '';
  const options = settings.playlists ?? [];
  const effectiveName = effectiveSourceName(state?.effectiveSource);
  const effectiveWhy = effectiveSourceWhy(state?.effectiveSource, state?.mode);

  const setMode = async (mode: PlaybackMode, playlistId?: string) => {
    await lifecycle.setSourceMode(mode, playlistId);
  };

  const choosePlaylist = (id: string) => {
    if (!id) return;
    void setMode('playlist', id);
  };

  const blocked = lifecycle.forbidden || lifecycle.missing;
  const pendingBusy = lifecycle.pending !== null;
  const disabled =
    !state ||
    settings.loading ||
    lifecycle.commandBusy('source-mode') ||
    lifecycle.commandBusy('override') ||
    pendingBusy ||
    blocked;
  const sourceError = lifecycle.error?.scope === 'source' ? lifecycle.error : null;
  const stoppedHint =
    lifecycle.control.kind === 'stopped' || lifecycle.control.kind === 'empty_source';

  return (
    <div
      id="source-control"
      className={`source-control ${compact ? 'source-control--compact' : ''}`.trim()}
    >
      <div className="source-control__row">
        <div className="source-control__field">
          <span className="source-control__label">
            <Radio size={14} aria-hidden="true" /> Плейлист
          </span>
          <SearchableSelect
            label="Источник эфира"
            hideLabel
            selectClassName="source-control__select"
            value={targetId}
            onChange={(value) => choosePlaylist(value)}
            disabled={disabled || options.length === 0}
            options={
              !state
                ? [{ value: '', label: 'Загрузка состояния…' }]
                : options.length === 0
                  ? [
                      {
                        value: '',
                        label: settings.loading ? 'Загрузка плейлистов…' : 'Плейлисты недоступны',
                      },
                    ]
                  : options.map((playlist) => ({
                      value: playlist.id,
                      label: playlist.name,
                      aliases: [playlist.id],
                    }))
            }
          />
        </div>

        <div className="source-control__field">
          <span className="source-control__label" aria-hidden="true">
            Режим
          </span>
          <div className="segmented" role="group" aria-label="Режим источника">
            <button
              type="button"
              className={`segmented__item ${state?.mode === 'playlist' ? 'is-active' : ''}`.trim()}
              aria-pressed={state?.mode === 'playlist'}
              disabled={disabled || !targetId}
              onClick={() => void setMode('playlist', targetId || undefined)}
            >
              Плейлист
            </button>
            <button
              type="button"
              className={`segmented__item ${state?.mode === 'auto' ? 'is-active' : ''}`.trim()}
              aria-pressed={state?.mode === 'auto'}
              disabled={disabled}
              onClick={() => void setMode('auto')}
            >
              Автоматически
            </button>
          </div>
        </div>

        <Button
          variant="ghost"
          size="sm"
          icon={Hand}
          className="source-control__temp"
          disabled={!state || options.length === 0 || blocked || pendingBusy}
          onClick={() => setTempOpen(true)}
        >
          Временное переключение
        </Button>
      </div>

      {stoppedHint && (
        <p className="source-control__stopped-hint">
          Эфир остановлен. Выбор источника сохранится, но не запустит эфир. Запустите его
          кнопкой запуска на странице плейлиста или в Обзоре.
        </p>
      )}
      {state?.mode === 'auto' && effectiveName && (
        <p className="source-control__effective">
          Сейчас: <strong>{effectiveName}</strong>
          {effectiveWhy ? ` · ${effectiveWhy}` : ''}
        </p>
      )}
      <PendingSwitchPanel compact={compact} />
      {state?.notice && <p className="source-control__notice">{state.notice}</p>}
      {lifecycle.notice && <p className="source-control__notice" role="status">{lifecycle.notice}</p>}
      {controlError && <p className="source-control__error">{controlError}</p>}
      {sourceError && (
        <div className="source-control__error" role="alert">
          <span>{sourceError.message}</span>
          {sourceError.diagnosticIds.length > 0 && (
            <span className="source-control__error-id">
              ID: {Array.from(new Set(sourceError.diagnosticIds)).join(' / ')}
            </span>
          )}
          <Button
            variant="ghost"
            size="sm"
            onClick={() => void lifecycle.refresh()}
          >
            {sourceError.actionLabel}
          </Button>
        </div>
      )}

      <TemporarySwitchDialog
        open={tempOpen}
        onClose={() => setTempOpen(false)}
        defaultPlaylistId={targetId || options[0]?.id || ''}
      />
    </div>
  );
}
