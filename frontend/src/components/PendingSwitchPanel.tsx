import { Clock, RefreshCw, Wand2 } from 'lucide-react';
import { Button } from './ui';
import { useStationLifecycle } from '../lib/station-lifecycle';
import { usePlaylistSettings } from '../lib/playlist-settings';
import { effectiveSourceName, formatTime } from '../lib/format';

/**
 * Отложенное переключение источника: показывает текущий и целевой источник,
 * момент перехода и отдельную отмену, которая не останавливает эфир.
 */
export function PendingSwitchPanel({ compact = false }: { compact?: boolean }) {
  const lifecycle = useStationLifecycle();
  const settings = usePlaylistSettings();
  const state = lifecycle.state;
  const pending = state?.pendingSource ?? null;
  if (!pending || lifecycle.forbidden || lifecycle.missing) return null;

  const targetName =
    settings.playlists?.find((playlist) => playlist.id === pending.playlistId)?.name ??
    (state?.effectiveSource?.playlistId === pending.playlistId
      ? effectiveSourceName(state.effectiveSource)
      : null) ??
    'Выбранный плейлист';
  const currentName =
    effectiveSourceName(state?.effectiveSource) ??
    (state?.mode === 'auto' ? 'Расписание / ротация' : 'Текущий источник');
  const requestTime = pending.requestedAt ? formatTime(pending.requestedAt) : null;
  const cancelBusy =
    lifecycle.command?.kind === 'pending-cancel' &&
    lifecycle.command.playlistId === pending.playlistId;
  const error = lifecycle.error?.scope === 'pending-cancel' ? lifecycle.error : null;

  return (
    <div
      className={`pending-switch ${compact ? 'pending-switch--compact' : ''}`.trim()}
      role="status"
      data-testid="pending-switch"
    >
      <Wand2 size={15} aria-hidden="true" />
      <div className="pending-switch__body">
        <strong className="pending-switch__title">Ожидается переключение источника</strong>
        <p className="pending-switch__line">
          Сейчас: <b>{currentName}</b>. После текущего трека: <b>{targetName}</b>.
        </p>
        <p className="pending-switch__meta">
          <Clock size={12} aria-hidden="true" />
          Переход после завершения текущего трека. Текущий эфир не прерывается.
          {requestTime ? ` Запрошено в ${requestTime}.` : ''}
        </p>
        {error && (
          <p className="pending-switch__error" role="alert">
            {error.message}
            {error.diagnosticIds.length > 0 && (
              <span className="source-control__error-id">
                {' '}
                ID: {Array.from(new Set(error.diagnosticIds)).join(' / ')}
              </span>
            )}
          </p>
        )}
      </div>
      <div className="pending-switch__actions">
        {error && (
          <Button
            variant="ghost"
            size="sm"
            icon={RefreshCw}
            onClick={() => void lifecycle.refresh()}
          >
            Обновить состояние
          </Button>
        )}
        <Button
          variant="secondary"
          size="sm"
          loading={cancelBusy}
          disabled={
            lifecycle.forbidden ||
            lifecycle.missing ||
            cancelBusy ||
            (lifecycle.command !== null && !cancelBusy)
          }
          onClick={() => void lifecycle.cancelPendingSwitch()}
        >
          Отменить переключение
        </Button>
      </div>
    </div>
  );
}
