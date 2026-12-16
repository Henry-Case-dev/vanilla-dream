import type { PlaylistRecovery } from './api';
import type { NowPlaying, StationState } from './types';

/**
 * Единственное состояние основного действия страницы плейлиста.
 *
 * `live`         — плейлист подтверждённо играет музыку: `on_air`, и
 *                  эффективный программный источник — этот плейлист.
 * `silent`       — станция вещает, но этот плейлист музыку не даёт
 *                  (техническая тишина: пустой или исчерпанный плейлист).
 *                  Это не остановка станции и не «плейлист играет».
 * `pending`      — переключение уже запрошено, но ещё не применено.
 * `starting`     — станция запускается; «В эфире» ещё не подтверждено.
 * `reconnecting` — поток временно отсутствует; «В эфире» ещё не подтверждено.
 * `error`        — реальная ошибка вещания; повторный запуск остаётся доступным,
 *                  потому что backend по этому маршруту поднимает движок.
 * `resume`       — станция остановлена, а этот плейлист остаётся сохранённым
 *                  выбранным источником; запуск возобновит его без сброса цикла.
 * `idle`         — плейлист не в эфире; доступен обычный запуск.
 *
 * Состояние вычисляется по административному station/state (эффективный
 * программный источник, ожидающий источник, желаемое состояние, статус и
 * причина), а не по совпадению одного поля настроек и не по источнику текущей
 * композиции: ручная вставка трека или временное переопределение не должны
 * ложно выключать действующий программный плейлист.
 */
export type PlaylistAirState =
  | 'live'
  | 'silent'
  | 'pending'
  | 'starting'
  | 'reconnecting'
  | 'error'
  | 'resume'
  | 'idle';

export interface PlaylistAirInput {
  playlistId: string;
  /** Административное состояние станции (или публичный fallback). */
  state: StationState | null;
  /** Публичный снимок эфира; нужен только как fallback, пока нет station/state. */
  now: NowPlaying | null;
  /**
   * Команда запуска уже принята backend'ом (HTTP 200), но фактическое
   * применение ещё не подтверждено сменой композиции/ожидающего источника.
   */
  awaiting?: boolean;
}

/**
 * Факт «станция вещает»: владелец запросил эфир, и станция не остановлена.
 * Техническая тишина (`no_music`) этому факту не противоречит — движок и поток
 * работают, просто источник не даёт музыки. Этот факт отдельный от того,
 * играет ли конкретный плейлист.
 */
export function stationIsBroadcasting(
  state: StationState | null,
  now: NowPlaying | null,
): boolean {
  const desired = state?.desired ?? now?.station.desired ?? 'stopped';
  const status = state?.status ?? now?.station.status ?? 'unknown';
  return desired === 'playing' && status !== 'off' && status !== 'unknown';
}

export function playlistAirState({
  playlistId,
  state,
  now,
  awaiting = false,
}: PlaylistAirInput): PlaylistAirState {
  const status = state?.status ?? now?.station.status ?? 'unknown';
  const reason = state?.reason ?? now?.station.reason ?? null;
  const operationPhase = state?.activeOperation?.phase ?? null;
  const operationTransient =
    operationPhase === 'accepted' ||
    operationPhase === 'executing' ||
    operationPhase === 'preparing_queue' ||
    operationPhase === 'recovering' ||
    operationPhase === 'unknown' ||
    state?.sync?.pending === true;
  const effectiveId =
    state?.effectiveSource?.playlistId ?? now?.station.effectiveSource?.playlistId ?? null;
  const pendingId = state?.pendingSource?.playlistId ?? null;
  const selectedId =
    state?.selectedPlaylistId ??
    state?.programPlaylistId ??
    now?.station.programPlaylistId ??
    now?.station.effectiveSource?.playlistId ??
    null;
  const selectionIsPlaylist =
    (state?.mode ?? now?.station.mode) === 'playlist' && selectedId === playlistId;
  const activeRequest = stationIsBroadcasting(state, now);

  if (activeRequest) {
    if (awaiting || pendingId === playlistId) return 'pending';
    if (effectiveId === playlistId) {
      if (status === 'on_air') return 'live';
      if (status === 'no_music') {
        // `engine_starting` — ещё не вещание, а ожидание первого трека.
        // Остальные причины no_music — техническая тишина: станция вещает,
        // но именно этот плейлист музыку не воспроизводит.
        return reason === 'engine_starting' ? 'starting' : 'silent';
      }
      if (status === 'starting') return 'starting';
      if (status === 'reconnecting') return 'reconnecting';
      if (status === 'error') return operationTransient ? 'starting' : 'error';
    }
  }
  if (!activeRequest && selectionIsPlaylist) return 'resume';
  return 'idle';
}

/**
 * Маркер рядом с названием плейлиста согласован с основным действием.
 *
 * Для `silent` отдельной подписи нет: страница показывает существующий
 * нейтральный маркер со статусом станции («Пустой плейлист», «Плейлист
 * завершён»), поэтому здесь возвращается `null`, а не зелёное «Сейчас в эфире».
 */
export function playlistAirMarker(air: PlaylistAirState): string | null {
  if (air === 'live') return 'В эфире';
  if (air === 'pending') return 'Ожидает переключения';
  if (air === 'starting') return 'Эфир запускается';
  if (air === 'reconnecting') return 'Переподключение';
  if (air === 'error') return 'Ошибка эфира';
  if (air === 'resume') return 'Выбран';
  return null;
}

/**
 * Сообщение владельцу об исходе восстановления зависшего эфира.
 *
 * `already_active` сам по себе больше не доказывает здоровье станции: исход
 * `recovery` говорит, требовалось ли восстановление и удалось ли оно. Возвращает
 * `null`, когда отдельного сообщения нет (`none` — всё действительно активно,
 * `started` и старый backend без поля `recovery` идут прежним путём).
 */
export interface PlaylistRecoveryNotice {
  kind: 'info' | 'error';
  message: string;
}

export function playlistRecoveryNotice(
  recovery: PlaylistRecovery | null | undefined,
): PlaylistRecoveryNotice | null {
  switch (recovery?.action) {
    case 'restarted':
      return { kind: 'info', message: 'Движок перезапущен — эфир восстанавливается' };
    case 'reconciled':
      return { kind: 'info', message: 'Эфир синхронизирован с движком' };
    case 'pending':
      return { kind: 'info', message: 'Ожидает восстановления: повтор ограничен' };
    case 'blocked':
      return { kind: 'error', message: 'Восстановление остановлено: проверьте службу вещания.' };
    case 'failed':
      return {
        kind: 'error',
        message: 'Не удалось перезапустить движок. Проверьте службу и журнал.',
      };
    default:
      return null;
  }
}
