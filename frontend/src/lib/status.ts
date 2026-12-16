import type { StationStatus } from './types';

export type StatusTone = 'live' | 'pending' | 'idle' | 'error';

export interface StatusPresentation {
  /** Полная подпись статуса с учётом причины. */
  label: string;
  /** Компактная подпись для нижней панели и сайдбара. */
  shortLabel: string;
  /** Понятное объяснение для пустых состояний и подсказок. */
  detail: string;
  tone: StatusTone;
  isLive: boolean;
  isProblem: boolean;
  reason: string | null;
}

interface ReasonCopy {
  label: string;
  shortLabel: string;
  detail: string;
}

const REASON_COPY: Record<string, ReasonCopy> = {
  stopped_by_owner: {
    label: 'Эфир остановлен',
    shortLabel: 'Остановлен',
    detail: 'Станция не вещает. Запустите эфир кнопкой на странице обзора или выбранного плейлиста.',
  },
  maintenance: {
    label: 'Техническое обслуживание',
    shortLabel: 'Обслуживание',
    detail: 'Службы станции временно остановлены владельцем. Эфир вернётся после восстановления.',
  },
  maintenance_stop: {
    label: 'Техническое обслуживание',
    shortLabel: 'Обслуживание',
    detail: 'Службы станции временно остановлены владельцем. Эфир вернётся после восстановления.',
  },
  engine_starting: {
    label: 'Эфир запускается…',
    shortLabel: 'Запуск',
    detail: 'Движок запускается, поток появится через несколько секунд.',
  },
  recovering: {
    label: 'Эфир восстанавливается…',
    shortLabel: 'Восстановление',
    detail: 'Сервер подтверждает вещание после временного сбоя.',
  },
  playing: {
    label: 'В эфире',
    shortLabel: 'В эфире',
    detail: 'Движок сообщает текущий трек.',
  },
  library_empty: {
    label: 'Тишина: медиатека пуста',
    shortLabel: 'Медиатека пуста',
    detail: 'В медиатеке нет доступных треков. Загрузите музыку, чтобы эфир зазвучал.',
  },
  playlist_empty: {
    label: 'Тишина: плейлист пуст',
    shortLabel: 'Пустой плейлист',
    detail: 'Выбранный плейлист не содержит доступных треков. Добавьте музыку или выберите другой источник.',
  },
  playlist_exhausted: {
    label: 'Плейлист завершён',
    shortLabel: 'Плейлист завершён',
    detail: 'Плейлист проигран до конца без повтора. Запустите его снова или включите повтор.',
  },
  no_source: {
    label: 'Нет источника музыки',
    shortLabel: 'Нет источника',
    detail: 'Расписание, ротация и плейлист по умолчанию не дают доступного источника.',
  },
  mount_missing: {
    label: 'Поток переподключается…',
    shortLabel: 'Переподключение',
    detail: 'Поток временно отсутствует, движок восстанавливает вещание.',
  },
  engine_unavailable: {
    label: 'Движок недоступен',
    shortLabel: 'Движок недоступен',
    detail: 'Liquidsoap не отвечает. Проверьте состояние службы и последнюю ошибку.',
  },
  engine_sync_failed: {
    label: 'Очередь не передана движку',
    shortLabel: 'Сбой очереди',
    detail: 'Движок не принял подготовленную очередь. Требуется перезапуск движка.',
  },
  playback_stalled: {
    label: 'Эфир остановился',
    shortLabel: 'Эфир остановился',
    detail: 'Нет сигнала о старте трека дольше 60 секунд при непустой очереди.',
  },
  stats_unavailable: {
    label: 'Статистика недоступна',
    shortLabel: 'Нет статистики',
    detail: 'Icecast не отвечает на запрос статистики; число слушателей неизвестно.',
  },
};

function copyFor(status: StationStatus, reason: string | null): ReasonCopy {
  if (reason && REASON_COPY[reason]) return REASON_COPY[reason];
  switch (status) {
    case 'on_air':
      return REASON_COPY.playing;
    case 'off':
      return REASON_COPY.stopped_by_owner;
    case 'starting':
      return {
        label: 'Эфир запускается…',
        shortLabel: 'Запуск',
        detail: 'Движок запускается, поток появится через несколько секунд.',
      };
    case 'reconnecting':
      return {
        label: 'Поток переподключается…',
        shortLabel: 'Переподключение',
        detail: 'Поток временно отсутствует, движок восстанавливает вещание.',
      };
    case 'no_music':
      return {
        label: 'Тишина в эфире',
        shortLabel: 'Нет музыки',
        detail: 'Источник не даёт доступной музыки. Проверьте медиатеку и текущий источник.',
      };
    case 'error':
      return {
        label: 'Ошибка эфира',
        shortLabel: 'Ошибка',
        detail: 'Движок сообщил об ошибке. Проверьте службы и журнал.',
      };
    default:
      return {
        label: 'Состояние неизвестно',
        shortLabel: 'Нет данных',
        detail: 'Сервер ещё не сообщил состояние эфира.',
      };
  }
}

// На странице слушателя нет управления вещанием, даже если открыт сеанс администратора.
const LISTENER_DETAILS: Record<StationStatus, string> = {
  off: 'Вещание приостановлено. Эфир вернётся после запуска станцией.',
  starting: 'Станция готовится к вещанию.',
  reconnecting: 'Соединение с потоком восстанавливается.',
  no_music: 'Сейчас музыка не играет.',
  error: 'Сейчас послушать эфир не получится. Попробуйте позже.',
  on_air: 'Станция вещает.',
  unknown: 'Пока нет данных об эфире.',
};

const PUBLIC_TECHNICAL_REASONS = new Set([
  'engine_sync_failed',
  'engine_unavailable',
  'playback_stalled',
  'audio_silent',
]);

const PUBLIC_INTENTIONAL_SILENCE_REASONS = new Set([
  'library_empty',
  'playlist_empty',
  'playlist_exhausted',
  'no_source',
]);

const PUBLIC_UNAVAILABLE_COPY: ReasonCopy = {
  label: 'Эфир временно недоступен',
  shortLabel: 'Недоступен',
  detail: 'Станция временно не вещает. Попробуйте послушать позже.',
};

const PUBLIC_OFF_COPY: ReasonCopy = {
  label: 'Не в эфире',
  shortLabel: 'Не в эфире',
  detail: LISTENER_DETAILS.off,
};

const PUBLIC_SILENCE_COPY: ReasonCopy = {
  label: 'Сейчас тихо',
  shortLabel: 'Сейчас тихо',
  detail: 'Сейчас музыка не играет. Попробуйте послушать позже.',
};

function isPublicUnavailable(status: StationStatus, reason: string | null): boolean {
  if (status === 'off') return false;
  if (status === 'error') return true;
  if (reason && PUBLIC_TECHNICAL_REASONS.has(reason)) return true;
  if (status === 'no_music') {
    return !(reason && PUBLIC_INTENTIONAL_SILENCE_REASONS.has(reason));
  }
  return false;
}

function publicCopyFor(status: StationStatus, reason: string | null): ReasonCopy {
  if (isPublicUnavailable(status, reason)) return PUBLIC_UNAVAILABLE_COPY;
  switch (status) {
    case 'off':
      return PUBLIC_OFF_COPY;
    case 'on_air':
      return {
        label: 'В эфире',
        shortLabel: 'В эфире',
        detail: LISTENER_DETAILS.on_air,
      };
    case 'starting':
      return {
        label: 'Эфир запускается…',
        shortLabel: 'Запуск',
        detail: LISTENER_DETAILS.starting,
      };
    case 'reconnecting':
      return {
        label: 'Поток переподключается…',
        shortLabel: 'Переподключение',
        detail: LISTENER_DETAILS.reconnecting,
      };
    case 'no_music':
      return PUBLIC_SILENCE_COPY;
    case 'error':
      return PUBLIC_UNAVAILABLE_COPY;
    default:
      return {
        label: 'Состояние неизвестно',
        shortLabel: 'Нет данных',
        detail: LISTENER_DETAILS.unknown,
      };
  }
}

export function describeStationStatus(
  status: StationStatus | null | undefined,
  reason?: string | null,
  surface: 'admin' | 'public' = 'admin',
): StatusPresentation {
  const normalizedStatus: StationStatus = status ?? 'unknown';
  const normalizedReason = reason && reason.trim() ? reason : null;
  if (surface === 'public') {
    const unavailable = isPublicUnavailable(normalizedStatus, normalizedReason);
    const copy = publicCopyFor(normalizedStatus, normalizedReason);
    const tone: StatusTone = unavailable
      ? 'error'
      : normalizedStatus === 'on_air'
        ? 'live'
        : normalizedStatus === 'starting' || normalizedStatus === 'reconnecting'
          ? 'pending'
          : 'idle';
    return {
      label: copy.label,
      shortLabel: copy.shortLabel,
      detail: copy.detail,
      tone,
      isLive: normalizedStatus === 'on_air' && !unavailable,
      isProblem: unavailable || normalizedStatus === 'no_music' || normalizedStatus === 'error',
      reason: normalizedReason,
    };
  }
  const copy = copyFor(normalizedStatus, normalizedReason);
  const maintenance =
    normalizedReason === 'maintenance' || normalizedReason === 'maintenance_stop';
  const tone: StatusTone = maintenance
    ? 'pending'
    : normalizedStatus === 'on_air'
      ? 'live'
      : normalizedStatus === 'starting' || normalizedStatus === 'reconnecting'
        ? 'pending'
        : normalizedStatus === 'error'
          ? 'error'
          : 'idle';
  return {
    label: copy.label,
    shortLabel: copy.shortLabel,
    detail: copy.detail,
    tone,
    isLive: normalizedStatus === 'on_air' && !maintenance,
    isProblem: !maintenance && (normalizedStatus === 'error' || normalizedStatus === 'no_music'),
    reason: normalizedReason,
  };
}

export function statusToneClass(tone: StatusTone): string {
  switch (tone) {
    case 'live':
      return 'is-live';
    case 'pending':
      return 'is-pending';
    case 'error':
      return 'is-error';
    default:
      return 'is-idle';
  }
}

export function statusDotClass(tone: StatusTone): string {
  switch (tone) {
    case 'live':
      return 'dot--live';
    case 'error':
      return 'dot--error';
    case 'pending':
      return 'dot--pending';
    default:
      return 'dot--idle';
  }
}
