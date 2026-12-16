import { useEffect, useMemo, useRef, useState } from 'react';
import { Check, Copy, X } from 'lucide-react';
import { Link } from 'react-router-dom';
import { Button, IconButton } from './ui';
import { useAuth } from '../lib/auth';
import { useLive } from '../lib/live';
import { useStationLifecycle } from '../lib/station-lifecycle';
import { stationUrl } from '../lib/routes';
import {
  completeStationOnboarding,
  shouldShowStationOnboarding,
  skipStationOnboarding,
  useOnboardingRevision,
} from '../lib/onboarding';
import type { AdminLinks } from '../lib/types';

interface OverviewOnboardingProps {
  stationSlug: string | null;
  /** true/false по подтверждённой серверной медиатеке; null — ещё неизвестно. */
  hasMusic: boolean | null;
  libraryError?: string | null;
  links: AdminLinks | null;
}

function primaryMp3Url(
  links: AdminLinks | null,
  stationSlug: string | null,
  publicOrigins: Array<{ origin: string; primary: boolean }> | undefined,
): string {
  const direct = links?.links.find((link) => link.primary && (link.key === 'mp3' || link.key === 'http_mp3'))
    ?? links?.links.find((link) => link.key === 'mp3' || link.key === 'http_mp3');
  if (direct?.url) return direct.url;
  const group = links?.origins.find((entry) => entry.origin.primary) ?? links?.origins[0];
  const grouped = group?.links.find((link) => link.key === 'mp3' || link.key === 'http_mp3');
  if (grouped?.url) return grouped.url;
  const origin =
    group?.origin.origin ??
    publicOrigins?.find((entry) => entry.primary)?.origin ??
    publicOrigins?.[0]?.origin ??
    window.location.origin;
  return stationSlug ? `${origin}/${encodeURIComponent(stationSlug)}/radio.mp3` : '';
}

export function OverviewOnboarding({
  stationSlug,
  hasMusic,
  libraryError,
  links,
}: OverviewOnboardingProps) {
  const auth = useAuth();
  const live = useLive();
  const lifecycle = useStationLifecycle();
  useOnboardingRevision();
  const accountId = auth.user?.id ?? null;
  const stationId = live.now?.station.id ?? live.stationInfo?.id ?? auth.stations.find((station) => station.slug === stationSlug)?.id ?? null;
  const visible = shouldShowStationOnboarding(accountId, stationId);
  const [copyState, setCopyState] = useState<'idle' | 'copied' | 'manual'>('idle');
  const manualInputRef = useRef<HTMLInputElement | null>(null);

  const streamUrl = useMemo(
    () => primaryMp3Url(links, stationSlug, live.stationInfo?.publicOrigins),
    [links, stationSlug, live.stationInfo?.publicOrigins],
  );

  useEffect(() => {
    setCopyState('idle');
  }, [streamUrl, stationSlug, stationId]);

  if (!visible || !accountId || !stationId || !stationSlug) return null;

  const dismiss = () => {
    if (copyState === 'manual') setCopyState('idle');
    if (lifecycle.control.kind === 'on_air' && lifecycle.displayStatus === 'on_air') {
      completeStationOnboarding(accountId, stationId);
    } else {
      skipStationOnboarding(accountId, stationId);
    }
  };

  const finish = () => {
    completeStationOnboarding(accountId, stationId);
  };

  const copyStreamUrl = async () => {
    if (!streamUrl) return;
    try {
      if (!navigator.clipboard || typeof navigator.clipboard.writeText !== 'function') {
        throw new Error('clipboard unavailable');
      }
      await navigator.clipboard.writeText(streamUrl);
      setCopyState('copied');
    } catch {
      setCopyState('manual');
      window.setTimeout(() => {
        manualInputRef.current?.focus();
        manualInputRef.current?.select();
      }, 0);
    }
  };

  const broadcastError =
    lifecycle.error &&
    (lifecycle.error.scope === 'broadcast' || lifecycle.error.scope === 'command')
      ? lifecycle.error
      : null;
  const confirmedOnAir =
    lifecycle.control.kind === 'on_air' &&
    lifecycle.displayStatus === 'on_air' &&
    !broadcastError;
  const starting =
    !broadcastError &&
    !lifecycle.pending?.unknown &&
    (lifecycle.control.kind === 'starting' ||
      lifecycle.pending?.kind === 'start' ||
      lifecycle.pending?.kind === 'retry' ||
      (lifecycle.pending?.kind === 'playlist' &&
        lifecycle.pending.startedFromStopped));
  const sourceUnavailable =
    lifecycle.control.kind === 'empty_source' || lifecycle.runtime?.sourceHasTracks === false;
  const maintenance = lifecycle.control.kind === 'maintenance';
  const unknownState =
    lifecycle.control.kind === 'unknown' || Boolean(lifecycle.pending?.unknown);

  if (confirmedOnAir) {
    return (
      <section className="first-broadcast first-broadcast--done" aria-label="Первый эфир">
        <div className="first-broadcast__main">
          <div className="first-broadcast__meta">
            <span className="first-broadcast__tag">Первый эфир</span>
            <span className="first-broadcast__step">Готово</span>
          </div>
          <p className="first-broadcast__title">Ваше радио в эфире</p>
          <p className="first-broadcast__desc">
            Публичный плеер откроется в новой вкладке и не изменит текущее вещание.
          </p>
          <div className="first-broadcast__inline-actions first-broadcast__inline-actions--wrap">
            <a
              className="btn btn--primary btn--sm"
              href={`/${encodeURIComponent(stationSlug)}/`}
              target="_blank"
              rel="noopener noreferrer"
            >
              Открыть публичный плеер
            </a>
            <Button
              variant="secondary"
              size="sm"
              icon={copyState === 'copied' ? Check : Copy}
              onClick={() => void copyStreamUrl()}
            >
              Скопировать ссылку на эфир
            </Button>
            <Button variant="ghost" size="sm" onClick={finish}>
              Готово
            </Button>
          </div>
          {copyState === 'copied' && (
            <p className="first-broadcast__status" role="status">
              Ссылка на эфир скопирована
            </p>
          )}
          {copyState === 'manual' && (
            <div className="first-broadcast__manual-copy">
              <label className="field__label" htmlFor="first-broadcast-stream-url">
                Скопируйте ссылку вручную
              </label>
              <input
                id="first-broadcast-stream-url"
                ref={manualInputRef}
                className="input"
                readOnly
                value={streamUrl}
                onFocus={(event) => event.currentTarget.select()}
              />
            </div>
          )}
        </div>
        <IconButton
          icon={X}
          size="sm"
          label="Закрыть подсказку «Первый эфир»"
          onClick={finish}
        />
      </section>
    );
  }

  if (hasMusic === null) {
    return (
      <section className="first-broadcast first-broadcast--overview" aria-label="Первый эфир">
        <div className="first-broadcast__main">
          <div className="first-broadcast__meta">
            <span className="first-broadcast__tag">Первый эфир</span>
            <span className="first-broadcast__step">Шаг 2 из 3</span>
          </div>
          <p className="first-broadcast__title">Проверяем медиатеку</p>
          <p className="first-broadcast__desc">
            {libraryError
              ? 'Не удалось получить данные медиатеки. Обновите страницу и повторите.'
              : 'Уточняем, есть ли треки для эфира.'}
          </p>
        </div>
        <IconButton
          icon={X}
          size="sm"
          label="Закрыть подсказку «Первый эфир»"
          onClick={dismiss}
        />
      </section>
    );
  }

  if (!hasMusic) {
    return (
      <section className="first-broadcast first-broadcast--overview" aria-label="Первый эфир">
        <div className="first-broadcast__main">
          <div className="first-broadcast__meta">
            <span className="first-broadcast__tag">Первый эфир</span>
            <span className="first-broadcast__step">Шаг 2 из 3</span>
          </div>
          <p className="first-broadcast__title">Добавьте музыку</p>
          <p className="first-broadcast__desc">
            Загрузите хотя бы один трек, чтобы запустить эфир.
          </p>
          <div className="first-broadcast__inline-actions">
            <Link className="btn btn--primary btn--sm" to={stationUrl(stationSlug, '/library')}>
              Загрузить музыку
            </Link>
          </div>
        </div>
        <IconButton
          icon={X}
          size="sm"
          label="Закрыть подсказку «Первый эфир»"
          onClick={dismiss}
        />
      </section>
    );
  }

  return (
    <section className="first-broadcast first-broadcast--overview" aria-label="Первый эфир">
      <div className="first-broadcast__main">
        <div className="first-broadcast__meta">
          <span className="first-broadcast__tag">Первый эфир</span>
          <span className="first-broadcast__step">Шаг 3 из 3</span>
        </div>
        <p className="first-broadcast__title">
          {starting
            ? 'Эфир запускается…'
            : broadcastError
              ? lifecycle.pending?.unknown
                ? 'Состояние эфира уточняется'
                : 'Не удалось запустить эфир'
              : sourceUnavailable
                ? 'Нужна музыка для источника'
                : maintenance
                  ? 'Обслуживание станции'
                  : unknownState
                    ? 'Состояние эфира уточняется'
                    : 'Запустите эфир'}
        </p>
        {starting ? (
          <p className="first-broadcast__desc" role="status">
            Ждём подтверждения эфира от сервера.
          </p>
        ) : broadcastError ? (
          <p className="first-broadcast__desc" role="alert">
            {broadcastError.message}
          </p>
        ) : sourceUnavailable ? (
          <p className="first-broadcast__desc">
            В выбранном источнике нет доступной музыки. Загрузите треки или выберите другой источник.
          </p>
        ) : maintenance ? (
          <p className="first-broadcast__desc">
            Службы станции временно остановлены владельцем. Управление эфиром вернётся после восстановления.
          </p>
        ) : unknownState ? (
          <p className="first-broadcast__desc">
            {lifecycle.pending?.unknown
              ? 'Команда отправлена, но результат пока не подтверждён. Обновите состояние.'
              : 'Состояние эфира уточняется. Кнопка запуска появится после ответа сервера.'}
          </p>
        ) : (
          <p className="first-broadcast__desc">
            Нажмите «Запустить эфир» вверху. Эфир начнётся только после вашего подтверждения.
          </p>
        )}
        {!starting && !broadcastError && !maintenance && (sourceUnavailable || lifecycle.runtime?.sourceHasTracks === false) && (
          <div className="first-broadcast__inline-actions first-broadcast__inline-actions--wrap">
            <Link className="btn btn--secondary btn--sm" to={stationUrl(stationSlug, '/library')}>
              Выбрать музыку
            </Link>
            <a className="btn btn--ghost btn--sm" href="#source-control">
              Выбрать источник
            </a>
          </div>
        )}
        {broadcastError && !lifecycle.forbidden && !lifecycle.missing && (
          <p className="first-broadcast__desc">
            Повторите запуск или остановите эфир штатными кнопками вверху.
          </p>
        )}
      </div>
      <IconButton
        icon={X}
        size="sm"
        label="Закрыть подсказку «Первый эфир»"
        onClick={dismiss}
      />
    </section>
  );
}
