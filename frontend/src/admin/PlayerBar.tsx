import { useEffect, useRef } from 'react';
import { Link } from 'react-router-dom';
import {
  Pause,
  Play,
  Repeat,
  Repeat1,
  RotateCw,
  Shuffle,
  SkipForward,
  Square,
  X,
} from 'lucide-react';
import { Cover } from '../components/Cover';
import { Equalizer, IconButton } from '../components/ui';
import { VolumeControl } from '../components/VolumeControl';
import { useToast } from '../components/Toasts';
import { useAudio } from '../lib/audio';
import { useAuth } from '../lib/auth';
import { useLive } from '../lib/live';
import { useStationLifecycle } from '../lib/station-lifecycle';
import { usePlaylistSettings } from '../lib/playlist-settings';
import { describeStationStatus, statusDotClass } from '../lib/status';
import { stationUrl } from '../lib/routes';
import type { RepeatMode } from '../lib/types';
import { OwnerEngineControls } from './OwnerEngineControls';

function repeatStateLabel(mode: RepeatMode): string {
  if (mode === 'all') return 'Повтор плейлиста';
  if (mode === 'one') return 'Повтор трека';
  return 'Без повтора';
}

function repeatActionTitle(mode: RepeatMode): string {
  if (mode === 'none') return 'Включить повтор плейлиста';
  if (mode === 'all') return 'Включить повтор трека';
  return 'Выключить повтор';
}

function localStatusText(audio: ReturnType<typeof useAudio>): string {
  switch (audio.state) {
    case 'connecting':
      return 'Подключение…';
    case 'buffering':
      return 'Буферизация…';
    case 'reconnecting':
      return 'Переподключение…';
    case 'station_off':
      return 'Эфир остановлен';
    case 'blocked':
      return 'Нажмите Play';
    case 'unavailable':
      return 'Поток недоступен';
    default:
      return '';
  }
}

function localUnavailableLabel(reason: string | null): string {
  if (reason) {
    if (reason.includes('отозван')) return 'Доступ к станции отозван';
    if (reason.includes('удалена') || reason.includes('недоступна')) return 'Станция недоступна';
    if (reason.includes('запустите')) return 'Сначала запустите эфир';
    if (reason.includes('ссылка') || reason.includes('поток')) return 'Поток недоступен';
    if (reason.includes('данные')) return 'Нет данных об эфире';
  }
  return 'Поток недоступен';
}

/**
 * Нижняя панель. Для обычного администратора станции — текущий трек,
 * локальное прослушивание и компактный неинтерактивный статус эфира.
 * Технический блок движка/служб рендерится только владельцу платформы.
 */
export function PlayerBar({ showStationName = false }: { showStationName?: boolean }) {
  const { now, stationSlug } = useLive();
  const lifecycle = useStationLifecycle();
  const { isOwner } = useAuth();
  const audio = useAudio();
  const toast = useToast();
  const settings = usePlaylistSettings();

  const station = now?.station ?? null;
  const track = now?.track ?? null;
  const desired = station?.desired ?? 'stopped';
  const state = lifecycle.state ?? null;
  const statusView =
    lifecycle.statusView ??
    describeStationStatus(station?.status, station?.reason);

  const programId =
    state?.programPlaylistId ?? state?.selectedPlaylistId ?? null;
  const program = settings.get(programId);
  const repeatMode: RepeatMode = program?.repeatMode ?? 'none';
  const shuffle = program?.shuffle ?? false;
  const repeatGovernedBy = program?.repeatGovernedBy ?? state?.repeatGovernedBy ?? null;

  const globalBlockReason = lifecycle.forbidden
    ? 'Доступ к станции отозван'
    : lifecycle.missing
      ? 'Станция не найдена'
      : null;
  const pendingReason =
    lifecycle.pending !== null || lifecycle.commandBusy('skip')
      ? 'Состояние уточняется'
      : null;
  const settingsDataReason = !state
    ? 'Нет данных об эфире'
    : !programId
      ? 'Источник не выбран'
      : !program
        ? 'Загружаем настройки…'
        : null;
  const repeatDisabledReason =
    globalBlockReason ??
    (repeatGovernedBy === 'rotation' ? 'Повтор задаёт ротация' : settingsDataReason) ??
    pendingReason;
  const shuffleDisabledReason = globalBlockReason ?? settingsDataReason ?? pendingReason;

  const lastAudioError = useRef<string | null>(null);
  useEffect(() => {
    if (audio.error && audio.error !== lastAudioError.current) {
      const isStatus = audio.state === 'reconnecting' || audio.state === 'buffering';
      if (!isStatus) toast.notify('error', audio.error);
      lastAudioError.current = audio.error;
    }
    if (!audio.error) lastAudioError.current = null;
  }, [audio.error, audio.state, toast]);

  // Настройки shuffle/repeat относятся к программному плейлисту и остаются
  // доступными и владельцу, и обычному администратору станции.
  const toggleShuffle = async () => {
    if (!programId) return;
    const current = settings.get(programId)?.shuffle ?? false;
    await settings.setShuffle(programId, !current);
  };

  const cycleRepeat = async () => {
    if (!programId || !program) return;
    await settings.cycleRepeat(programId);
  };

  const localBusy = audio.state === 'connecting' || audio.state === 'reconnecting';
  const localFailure = audio.state === 'unavailable';
  const canPressLocal = audio.canPlay || audio.state === 'station_off';
  const localUnavailable =
    !audio.canPlay && audio.intent === 'idle'
      ? localUnavailableLabel(audio.unavailableReason)
      : null;
  const localTitle =
    localUnavailable ??
    ((audio.state === 'station_off' || audio.state === 'buffering') && audio.intent !== 'idle'
      ? 'Остановить прослушивание'
      : audio.state === 'blocked'
        ? 'Продолжить воспроизведение'
        : localBusy
          ? 'Отменить подключение'
          : localFailure
            ? 'Повторить подключение'
            : audio.playing
              ? 'Остановить прослушивание'
              : 'Слушать эфир');

  const localClick = () => {
    if (localBusy) {
      audio.cancel();
      return;
    }
    if (localFailure || audio.state === 'blocked') {
      audio.reconnect();
      return;
    }
    void audio.toggle();
  };

  // Пропуск реально возможен только для подтверждённого текущего трека:
  // желаемое состояние «playing» само по себе ещё не доказывает вещание.
  const canSkip = desired === 'playing' && station?.status === 'on_air';
  const skipBusy = lifecycle.commandBusy('skip');
  const controlBlocked =
    lifecycle.forbidden || lifecycle.missing || lifecycle.pending !== null;
  const skipReason = globalBlockReason
    ? globalBlockReason
    : !canSkip
      ? desired === 'playing'
        ? 'Эфир ещё не подтверждён'
        : 'Сначала запустите эфир'
      : lifecycle.control.kind === 'unknown' || pendingReason
        ? 'Состояние уточняется'
        : skipBusy
          ? 'Состояние уточняется'
          : null;
  const skipLabel = skipReason ?? 'Следующий трек';

  const shuffleLabel =
    shuffleDisabledReason ?? (shuffle ? 'Выключить перемешивание' : 'Включить перемешивание');
  const repeatLabel = repeatDisabledReason ?? repeatStateLabel(repeatMode);
  const repeatTitle = repeatDisabledReason ?? repeatActionTitle(repeatMode);
  const localStatus = localStatusText(audio);

  return (
    <footer
      className={`player-bar ${isOwner ? 'player-bar--owner' : 'player-bar--admin'}`.trim()}
      aria-label="Панель прослушивания и управления эфиром"
    >
      <div className="pb-track">
        <Link
          to={stationSlug ? stationUrl(stationSlug) : '/admin/all-stations'}
          className="pb-track__cover"
          aria-label="Обзор станции"
        >
          <Cover src={track?.coverUrl} alt={track ? `Обложка: ${track.title}` : 'Нет текущего трека'} size="sm" />
        </Link>
        <div className="pb-track__text">
          <span className="pb-track__title" title={track?.title ?? statusView.shortLabel}>
            {track?.title ?? statusView.label}
          </span>
          <span className="pb-track__artist" title={track?.artist ?? statusView.shortLabel}>
            {showStationName && station?.name ? `${station.name} · ` : ''}
            {track?.artist ?? statusView.shortLabel}
          </span>
        </div>
        {audio.playing && (
          <span className="pb-track__eq" title="Играет локально">
            <Equalizer />
          </span>
        )}
      </div>

      <div className="pb-center">
        <div className="pb-controls">
          <IconButton
            icon={Shuffle}
            label={shuffleLabel}
            title={shuffleLabel}
            active={shuffle && Boolean(program)}
            disabled={
              Boolean(shuffleDisabledReason) ||
              controlBlocked ||
              skipBusy
            }
            loading={Boolean(programId && settings.busy(programId, 'shuffle'))}
            onClick={() => void toggleShuffle()}
          />
          <IconButton
            icon={repeatMode === 'one' ? Repeat1 : Repeat}
            label={repeatLabel}
            title={repeatTitle}
            active={repeatMode !== 'none' && Boolean(program) && repeatGovernedBy !== 'rotation'}
            disabled={
              Boolean(repeatDisabledReason) ||
              controlBlocked ||
              skipBusy
            }
            loading={Boolean(programId && settings.busy(programId, 'repeat'))}
            onClick={() => void cycleRepeat()}
          />
          <IconButton
            icon={SkipForward}
            label={skipLabel}
            title={skipLabel}
            loading={skipBusy}
            disabled={!canSkip || skipBusy || controlBlocked}
            onClick={() => void lifecycle.skipTrack()}
          />
        </div>

        <div className="pb-local">
          <IconButton
            icon={
              localBusy
                ? X
                : audio.state === 'station_off' && audio.intent !== 'idle'
                  ? Square
                  : localFailure
                    ? RotateCw
                    : audio.playing || audio.state === 'buffering'
                      ? Pause
                      : Play
            }
            label={localTitle}
            title={localTitle}
            tone="accent"
            active={audio.playing}
            disabled={!canPressLocal && !audio.playing && audio.state !== 'station_off'}
            onClick={localClick}
          />
          <span
            className="pb-local__status"
            role="status"
            aria-live="polite"
            aria-atomic="true"
          >
            {localStatus}
          </span>
          <VolumeControl
            className="pb-volume"
            value={audio.volume}
            onChange={audio.setVolume}
            disabled={!audio.canPlay}
          />
        </div>
      </div>

      <div className={`pb-air ${isOwner ? 'pb-air--owner' : 'pb-air--status-only'}`.trim()}>
        <span
          className="pb-air__label"
          title={statusView.shortLabel}
          aria-live="polite"
        >
          <span className={`dot ${statusDotClass(statusView.tone)}`} aria-hidden="true" />
          <span className="pb-air__text">{statusView.shortLabel}</span>
        </span>
        {isOwner && (
          <OwnerEngineControls
            stationId={lifecycle.stationId}
            stationName={lifecycle.stationName}
          />
        )}
      </div>
    </footer>
  );
}
