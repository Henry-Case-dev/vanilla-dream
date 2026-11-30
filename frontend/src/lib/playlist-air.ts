import type { NowPlaying, StationState } from './types';

/**
 * Единственное состояние основного действия страницы плейлиста.
 *
 * `live`     — плейлист является действующим программным источником, станция
 *              вещает (в том числе техническую тишину без текущей композиции).
 * `pending`  — переключение уже запрошено, но ещё не применено/не подтверждено.
 * `resume`   — станция остановлена, а этот плейлист остаётся сохранённым
 *              выбранным источником; запуск возобновит его, не сбрасывая цикл.
 * `idle`     — плейлист не в эфире; доступен обычный запуск.
 *
 * Состояние вычисляется по административному station/state (эффективный
 * программный источник, ожидающий источник, желаемое состояние), а не по
 * совпадению одного поля настроек и не по источнику текущей композиции:
 * ручная вставка трека или временное переопределение не должны ложно
 * выключать действующий программный плейлист.
 */
export type PlaylistAirState = 'live' | 'pending' | 'resume' | 'idle';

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

function playing(state: StationState | null, now: NowPlaying | null): boolean {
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

  if (playing(state, now)) {
    if (awaiting || pendingId === playlistId) return 'pending';
    if (effectiveId === playlistId) return 'live';
  }
  if (!playing(state, now) && selectionIsPlaylist) return 'resume';
  return 'idle';
}

/** Маркер рядом с названием плейлиста согласован с основным действием. */
export function playlistAirMarker(air: PlaylistAirState): string | null {
  if (air === 'live') return 'Сейчас в эфире';
  if (air === 'pending') return 'Ожидает переключения';
  if (air === 'resume') return 'Выбран';
  return null;
}
