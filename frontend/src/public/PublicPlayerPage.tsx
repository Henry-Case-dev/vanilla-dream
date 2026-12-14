import { useMemo } from 'react';
import { Link } from 'react-router-dom';
import { Headphones, Pause, Play, RotateCw, Square, X } from 'lucide-react';
import { Logo } from '../components/Logo';
import { Cover } from '../components/Cover';
import { StatusPill } from '../components/StatusPill';
import { LinkList } from '../components/LinkList';
import { EmptyState, InlineError, LoadingState } from '../components/States';
import { IconButton, MetaRow, ProgressBar } from '../components/ui';
import { VolumeControl } from '../components/VolumeControl';
import { useAudio } from '../lib/audio';
import { useLive, feedCandidates, loadPublicHistory } from '../lib/live';
import { useResource } from '../lib/hooks';
import { linksByOrigin, publicLinksFromStation } from '../lib/api';
import { formatDuration, formatTime, formatUntil, effectiveSourceName, pluralRu } from '../lib/format';
import { describeStationStatus } from '../lib/status';

/**
 * Публичный плеер: без авторизации, только чтение.
 * Локальное прослушивание не меняет эфир, очередь и службы станции.
 */
export function PublicPlayerPage() {
  const { now, loading, error, reload, publicOrigin } = useLive();
  const audio = useAudio();

  const station = now?.station ?? null;
  const track = now?.track ?? null;
  const historySignal = now?.historyRevision ?? track?.startedAt ?? null;
  const historyOrigins = now?.station.publicOrigins.map((item) => item.origin) ?? [];
  const historyOriginsKey = historyOrigins.join('|');
  // История идёт по тому же пулу адресов, что и метаданные: отказ только
  // /api/public/history не должен привязывать её к недоступному origin.
  const history = useResource(
    (signal) => loadPublicHistory(
      feedCandidates(publicOrigin, historyOrigins, window.location.origin),
      signal,
    ),
    [historySignal, publicOrigin, historyOriginsKey],
    { retryMs: 6000 },
  );
  // «Сейчас в эфире» показывает источник фактически звучащего трека, а не
  // только что выбранный/ожидающий источник, пока старый трек доигрывает.
  const sourceName = effectiveSourceName(now?.source);
  const statusView = describeStationStatus(station?.status, station?.reason, 'public');

  const links = useMemo(() => {
    if (!station) return [];
    return publicLinksFromStation(station);
  }, [station]);

  const progress = useMemo(() => {
    if (!track) return null;
    if (typeof track.progress === 'number' && track.progress >= 0) {
      const value = track.progress > 1 ? track.progress / 100 : track.progress;
      return Math.min(1, value);
    }
    if (track.elapsed !== null && track.duration) return Math.min(1, track.elapsed / track.duration);
    return null;
  }, [track]);

  const localBusy = audio.state === 'connecting' || audio.state === 'reconnecting';
  const localFailed = audio.state === 'unavailable';
  // После остановки эфира намерение слушателя сохраняется, но звука уже нет.
  // Кнопка обязана предлагать явную остановку, а не повторный запуск.
  const localStop =
    audio.playing || (audio.state === 'station_off' && audio.intent !== 'idle');
  const localLabel =
    audio.state === 'connecting'
      ? 'Подключение…'
      : audio.state === 'buffering'
        ? 'Буферизация…'
        : audio.state === 'reconnecting'
          ? 'Переподключение…'
          : audio.state === 'station_off'
            ? localStop
              ? 'Остановить прослушивание'
              : 'Эфир остановлен'
            : audio.state === 'blocked'
              ? 'Нажмите Play, чтобы продолжить'
              : audio.state === 'unavailable'
                ? 'Поток недоступен'
                : audio.state === 'playing'
                  ? 'Слушаете эфир'
                  : audio.canPlay
                    ? 'Слушать эфир'
                    : 'Прослушивание недоступно';

  const localClick = () => {
    if (localBusy) {
      audio.cancel();
      return;
    }
    if (localFailed || audio.state === 'blocked') {
      audio.reconnect();
      return;
    }
    if (localStop) {
      audio.stop();
      return;
    }
    void audio.toggle();
  };

  const playTitle = localStop ? 'Остановить прослушивание' : localLabel;
  const footerLabel = localStop
    ? 'Остановить прослушивание'
    : audio.canPlay
      ? 'Слушать эфир'
      : 'Прослушивание недоступно';

  if (loading && !now) {
    return (
      <div className="public">
        <div className="public__glow" aria-hidden="true" />
        <header className="public__top">
          <Logo />
        </header>
        <main className="public__main">
          <LoadingState label="Подключаемся к эфиру…" rows={3} />
        </main>
      </div>
    );
  }

  if (error && !now) {
    return (
      <div className="public">
        <div className="public__glow" aria-hidden="true" />
        <header className="public__top">
          <Logo />
        </header>
        <main className="public__main">
          <div className="public__offline">
            <EmptyState
              icon={Headphones}
              title="Эфир временно недоступен"
              description={error}
              action={
                <button type="button" className="btn btn--primary btn--md" onClick={reload}>
                  <span className="btn__label">Попробовать снова</span>
                </button>
              }
            />
          </div>
        </main>
      </div>
    );
  }

  return (
    <div className="public">
      <div className="public__glow" aria-hidden="true" />

      <header className="public__top">
        <Logo />
        <div className="public__top-right">
          {station && <StatusPill surface="public" status={station.status} reason={station.reason} />}
        </div>
      </header>

      <main className="public__main">
        <section className="public-hero" aria-labelledby="now-title">
          <div className="public-hero__cover">
            <Cover src={track?.coverUrl} alt={track ? `Обложка: ${track.title}` : 'Обложка эфира'} size="hero" rounded="lg" />
          </div>

          <div className="public-hero__info">
            <span className="eyebrow">{track ? 'Сейчас в эфире' : 'Состояние эфира'}</span>
            <h1 className="public-hero__title" id="now-title">
              {track ? track.title : statusView.label}
            </h1>
            <p className="public-hero__artist">
              {track?.artist ?? statusView.detail}
              {track?.album ? <span className="public-hero__album"> · {track.album}</span> : null}
            </p>

            {track && progress !== null && (
              <div className="public-hero__progress">
                <ProgressBar value={progress} label="Прогресс текущего трека" />
                <div className="public-hero__times">
                  <span>{formatDuration(track.elapsed)}</span>
                  <span>{formatDuration(track.duration)}</span>
                </div>
              </div>
            )}

            {error && <p role="status">Не удалось обновить данные эфира. Показаны последние сведения.</p>}
            <MetaRow className="public-hero__meta">
              {sourceName && <span className="meta-item">Источник: {sourceName}</span>}
              {station?.bitrate ? <span className="meta-item">{station.bitrate} кбит/с</span> : null}
              {now?.listeners.available ? (
                <span className="meta-item">
                  {now.listeners.count ?? 0} {pluralRu(now.listeners.count ?? 0, ['слушатель', 'слушателя', 'слушателей'])}
                </span>
              ) : (
                <span className="meta-item meta-item--muted">Статистика слушателей недоступна</span>
              )}
              {now?.nextScheduleChange && (
                <span className="meta-item">
                  Переключение: {formatUntil(now.nextScheduleChange.at)}
                  {now.nextScheduleChange.ruleName ? ` · ${now.nextScheduleChange.ruleName}` : ''}
                </span>
              )}
            </MetaRow>

            <div className="public-hero__controls">
              <button
                type="button"
                className={`play-fab ${audio.playing ? 'is-playing' : ''}`.trim()}
                onClick={localClick}
                disabled={!audio.canPlay && audio.intent === 'idle' && audio.state !== 'station_off'}
                aria-label={
                  localBusy
                    ? 'Отменить подключение'
                    : localFailed || audio.state === 'blocked'
                      ? 'Переподключиться к потоку'
                      : localStop
                        ? 'Остановить прослушивание'
                        : audio.canPlay
                          ? 'Слушать эфир'
                          : 'Прослушивание недоступно'
                }
                title={playTitle}
              >
                {localBusy ? (
                  <X size={22} />
                ) : audio.state === 'station_off' && audio.intent !== 'idle' ? (
                  <Square size={20} />
                ) : localFailed ? (
                  <RotateCw size={22} />
                ) : audio.state === 'buffering' ? (
                  <Pause size={22} />
                ) : audio.playing ? (
                  <Square size={22} />
                ) : (
                  <Play size={24} />
                )}
              </button>
              <div className="public-hero__controls-text">
                <span className="public-hero__controls-title">{localLabel}</span>
              </div>
              <VolumeControl value={audio.volume} onChange={audio.setVolume} disabled={!audio.canPlay} />
            </div>

            {audio.error && (audio.state === 'blocked' || audio.state === 'unavailable') && (
              <InlineError message={audio.error} />
            )}
            {audio.state === 'reconnecting' && !audio.error && (
              <p className="public-hero__hint">Переподключаемся к потоку…</p>
            )}
            {!audio.canPlay && audio.intent === 'idle' && station?.desired === 'playing' && (
              <p className="public-hero__hint">{audio.unavailableReason}</p>
            )}
          </div>
        </section>

        <section className="public-section" aria-labelledby="links-title">
          <div className="public-section__head">
            <h2 id="links-title">Прямые ссылки для интернет-радиоплееров и совместимых приложений</h2>
          </div>
          {links.length > 0 || station?.publicOrigins.length ? (
            <LinkList links={links} groups={linksByOrigin(station?.publicOrigins ?? [])} />
          ) : (
            <EmptyState compact title="Ссылки недоступны" description="Сервер ещё не сообщил адреса трансляции." />
          )}
        </section>

        <section className="public-section" aria-labelledby="history-title">
          <div className="public-section__head">
            <h2 id="history-title">Недавно в эфире</h2>
          </div>
          {history.loading && !history.data ? (
            <LoadingState label="Загружаем историю…" rows={2} />
          ) : history.error && !history.data ? (
            <p className="public-section__hint">История временно недоступна.</p>
          ) : history.data && history.data.length > 0 ? (
            <ul className="public-history">
              {history.error && <li>Не удалось обновить историю.</li>}
              {history.data.map((entry, index) => (
                <li key={`${entry.trackId ?? entry.title}-${entry.startedAt ?? index}`} className="public-history__row">
                  <span className="public-history__time">{formatTime(entry.startedAt)}</span>
                  <span className="public-history__title">{entry.title}</span>
                  <span className="public-history__artist">{entry.artist ?? '—'}</span>
                </li>
              ))}
            </ul>
          ) : (
            <p className="public-section__hint">История пока пуста — эфир только начинается.</p>
          )}
        </section>
      </main>

      <footer className="public__footer">
        <span>Vanilla Dream Radio</span>
        <span className="public__footer-right">
          <IconButton
            icon={Headphones}
            label={footerLabel}
            title={footerLabel}
            size="sm"
            className="public__footer-icon"
            onClick={localClick}
            disabled={!audio.canPlay && audio.intent === 'idle'}
            loading={localBusy}
          />
          <Link to="/admin" className="public__footer-link">
            Панель управления
          </Link>
        </span>
      </footer>
    </div>
  );
}
