import { Pause, Play, RotateCw, Square, X } from 'lucide-react';
import type { AudioApi } from '../lib/audio';

export interface LocalPlaybackView {
  busy: boolean;
  failed: boolean;
  blocked: boolean;
  stopping: boolean;
  label: string;
  actionLabel: string;
  icon: 'play' | 'pause' | 'square' | 'cancel' | 'retry';
  disabled: boolean;
  showError: boolean;
  hint: string | null;
}

/** Локальное прослушивание отделено от серверного статуса станции. */
export function localPlaybackView(audio: AudioApi, stationStopped: boolean): LocalPlaybackView {
  const busy = audio.state === 'connecting' || audio.state === 'reconnecting';
  const failed = audio.state === 'unavailable';
  const blocked = audio.state === 'blocked';
  const stopping =
    audio.playing || (audio.state === 'station_off' && audio.intent !== 'idle');
  const disabled =
    !audio.canPlay && audio.intent === 'idle' && audio.state !== 'station_off';

  let label: string;
  if (busy) {
    label =
      audio.state === 'connecting'
        ? 'Подключение…'
        : 'Переподключение…';
  } else if (audio.state === 'buffering') {
    label = 'Буферизация…';
  } else if (failed) {
    label = 'Поток недоступен';
  } else if (blocked) {
    label = 'Нажмите, чтобы продолжить';
  } else if (audio.state === 'station_off' && audio.intent !== 'idle') {
    label = 'Ожидание эфира';
  } else if (stationStopped && !stopping) {
    label = 'Не в эфире';
  } else if (stopping) {
    label = audio.playing ? 'Слушаете эфир' : 'Ожидание эфира';
  } else if (audio.canPlay) {
    label = 'Слушать эфир';
  } else {
    label = 'Прослушивание недоступно';
  }

  let actionLabel: string;
  if (busy) actionLabel = 'Отменить подключение';
  else if (failed) actionLabel = 'Переподключиться к потоку';
  else if (blocked) actionLabel = 'Запустить воспроизведение';
  else if (stopping) actionLabel = 'Прекратить прослушивание';
  else if (!audio.canPlay) actionLabel = stationStopped ? 'Не в эфире' : 'Прослушивание недоступно';
  else actionLabel = 'Слушать эфир';

  let icon: LocalPlaybackView['icon'];
  if (busy) icon = 'cancel';
  else if (failed) icon = 'retry';
  else if (audio.state === 'station_off' && audio.intent !== 'idle') icon = 'square';
  else if (audio.playing) icon = 'pause';
  else if (audio.state === 'buffering') icon = 'pause';
  else icon = 'play';

  const hint =
    !audio.canPlay && audio.intent === 'idle' && !stationStopped && audio.unavailableReason
      ? audio.unavailableReason
      : audio.state === 'reconnecting' && !audio.error
        ? 'Переподключаемся к потоку…'
        : null;
  return {
    busy,
    failed,
    blocked,
    stopping,
    label,
    actionLabel,
    icon,
    disabled,
    showError: Boolean(audio.error) && (blocked || failed),
    hint,
  };
}

export function activateLocalPlayback(audio: AudioApi, view: LocalPlaybackView): void {
  if (view.busy) {
    audio.cancel();
    return;
  }
  if (view.failed || view.blocked) {
    audio.reconnect();
    return;
  }
  if (view.stopping) {
    audio.stop();
    return;
  }
  if (!view.disabled) void audio.toggle();
}

export function PlaybackIcon({ icon }: { icon: LocalPlaybackView['icon'] }) {
  if (icon === 'cancel') return <X size={24} aria-hidden="true" />;
  if (icon === 'retry') return <RotateCw size={22} aria-hidden="true" />;
  if (icon === 'square') return <Square size={20} aria-hidden="true" />;
  if (icon === 'pause') return <Pause size={22} aria-hidden="true" />;
  return <Play size={24} aria-hidden="true" />;
}

/** Компактная primary-кнопка локального прослушивания. */
export function LocalPlaybackButton({
  audio,
  stationStopped,
  compact = false,
}: {
  audio: AudioApi;
  stationStopped: boolean;
  compact?: boolean;
}) {
  const view = localPlaybackView(audio, stationStopped);
  return (
    <div className={`player-playback ${compact ? 'player-playback--compact' : ''}`.trim()}>
      <button
        type="button"
        className={`play-fab ${audio.playing ? 'is-playing' : ''} ${compact ? 'play-fab--compact' : ''}`.trim()}
        onClick={() => activateLocalPlayback(audio, view)}
        disabled={view.disabled}
        aria-label={view.actionLabel}
        title={view.actionLabel}
        aria-pressed={audio.playing || undefined}
      >
        <PlaybackIcon icon={view.icon} />
      </button>
      {!compact && (
        <div className="public-hero__controls-text">
          <span className="public-hero__controls-title">{view.label}</span>
        </div>
      )}
    </div>
  );
}
