import { describe, expect, it } from 'vitest';
import {
  playlistAirMarker,
  playlistAirState,
  playlistRecoveryNotice,
  stationIsBroadcasting,
} from '../../src/lib/playlist-air';
import type { PlaylistRecovery } from '../../src/lib/api';
import type { NowPlaying, StationState } from '../../src/lib/types';

function stationState(patch: Partial<StationState> = {}): StationState {
  return {
    mode: 'playlist',
    selectedPlaylistId: 'p1',
    programPlaylistId: 'p1',
    effectiveSource: { kind: 'playlist', playlistId: 'p1', name: 'P1', reason: null },
    pendingSource: null,
    override: null,
    desired: 'playing',
    status: 'on_air',
    reason: 'playing',
    repeatGovernedBy: 'playlist',
    engineInstance: null,
    revision: 1,
    appliedRevision: 1,
    notice: null,
    diagnosticReason: null,
    ...patch,
  };
}

function nowPlaying(
  patch: Partial<NowPlaying['station']> = {},
  source: NowPlaying['source'] = null,
): NowPlaying {
  return {
    station: {
      name: 'Station',
      description: null,
      status: 'on_air',
      statusLabel: 'В эфире',
      reason: 'playing',
      desired: 'playing',
      streamUrl: '',
      publicOrigins: [],
      m3uUrl: '',
      plsUrl: '',
      baseUrl: '',
      bitrate: 128,
      mode: 'playlist',
      programPlaylistId: 'p1',
      effectiveSource: { kind: 'playlist', playlistId: 'p1', name: 'P1', reason: null },
      pendingSource: null,
      override: null,
      repeatGovernedBy: 'playlist',
      revision: 1,
      notice: null,
      diagnosticReason: null,
      ...patch,
    },
    track: null,
    source,
    listeners: { available: true, count: 0 },
    nextTrack: null,
    nextScheduleChange: null,
    statsAvailable: true,
    queueRevision: 1,
    historyRevision: 1,
    serverTime: null,
  };
}

describe('playlistAirState', () => {
  it('marks the effective program source live on air', () => {
    const state = stationState();
    expect(playlistAirState({ playlistId: 'p1', state, now: null })).toBe('live');
    expect(stationIsBroadcasting(state, null)).toBe(true);
  });

  it('keeps the station broadcasting but not this playlist playing during technical silence', () => {
    for (const reason of ['playlist_empty', 'playlist_exhausted', 'library_empty']) {
      const state = stationState({ status: 'no_music', reason });
      expect(playlistAirState({ playlistId: 'p1', state, now: null })).toBe('silent');
      // Станция продолжает вещать: владелец не останавливал эфир.
      expect(stationIsBroadcasting(state, null)).toBe(true);
    }
    expect(playlistAirMarker('silent')).toBeNull();
    expect(playlistAirMarker('silent')).not.toBe(playlistAirMarker('live'));
  });

  it('does not call engine_starting technical silence an active program', () => {
    const state = stationState({ status: 'no_music', reason: 'engine_starting' });
    expect(playlistAirState({ playlistId: 'p1', state, now: null })).toBe('starting');
    expect(playlistAirMarker('starting')).toBe('Эфир запускается');
  });

  it('never shows live before the engine start is confirmed', () => {
    const state = stationState({ status: 'starting', reason: 'engine_starting' });
    expect(playlistAirState({ playlistId: 'p1', state, now: null })).toBe('starting');
    const liveMarker = playlistAirMarker('live');
    expect(playlistAirMarker('starting')).not.toBe(liveMarker);
  });

  it('treats reconnecting as waiting, not as live', () => {
    const state = stationState({ status: 'reconnecting', reason: 'mount_missing' });
    expect(playlistAirState({ playlistId: 'p1', state, now: null })).toBe('reconnecting');
    expect(playlistAirMarker('reconnecting')).toBe('Переподключение');
  });

  it('exposes a real error instead of a false live state', () => {
    const state = stationState({ status: 'error', reason: 'engine_unavailable' });
    expect(playlistAirState({ playlistId: 'p1', state, now: null })).toBe('error');
    expect(playlistAirMarker('error')).toBe('Ошибка эфира');
  });

  it('does not deactivate the program playlist for a manual current track', () => {
    const now = nowPlaying({}, { kind: 'manual', label: 'Ручная вставка', playlistId: null, name: null });
    expect(playlistAirState({ playlistId: 'p1', state: null, now })).toBe('live');
  });

  it('shows the active scheduled/rotation playlist regardless of selection method', () => {
    const state = stationState({
      mode: 'auto',
      selectedPlaylistId: 'library',
      effectiveSource: { kind: 'schedule', playlistId: 'p2', name: 'P2', reason: null },
    });
    expect(playlistAirState({ playlistId: 'p2', state, now: null })).toBe('live');
    expect(playlistAirState({ playlistId: 'p1', state, now: null })).toBe('idle');
  });

  it('reports a requested switch as pending, never live', () => {
    const state = stationState({
      pendingSource: { playlistId: 'p2', mode: 'playlist', requestedAt: null },
      effectiveSource: { kind: 'playlist', playlistId: 'p1', name: 'P1', reason: null },
    });
    expect(playlistAirState({ playlistId: 'p2', state, now: null })).toBe('pending');
    expect(playlistAirMarker('pending')).toBe('Ожидает переключения');
  });

  it('keeps an accepted but unconfirmed switch pending even if the source id already changed', () => {
    const state = stationState({
      effectiveSource: { kind: 'playlist', playlistId: 'p2', name: 'P2', reason: null },
    });
    expect(
      playlistAirState({ playlistId: 'p2', state, now: null, awaiting: true }),
    ).toBe('pending');
  });

  it('offers resume only for the saved selected source while stopped', () => {
    const stopped = stationState({ desired: 'stopped', status: 'off', reason: 'stopped_by_owner' });
    expect(playlistAirState({ playlistId: 'p1', state: stopped, now: null })).toBe('resume');
    expect(playlistAirState({ playlistId: 'p2', state: stopped, now: null })).toBe('idle');
  });

  it('does not treat a stopped auto source as the saved selection', () => {
    const stopped = stationState({
      mode: 'auto',
      desired: 'stopped',
      status: 'off',
      selectedPlaylistId: 'library',
      effectiveSource: { kind: 'rotation', playlistId: 'p2', name: 'P2', reason: null },
    });
    expect(playlistAirState({ playlistId: 'p2', state: stopped, now: null })).toBe('idle');
  });

  it('uses the public fallback only until admin state arrives', () => {
    const now = nowPlaying({
      effectiveSource: { kind: 'playlist', playlistId: 'p1', name: 'P1', reason: null },
    });
    expect(playlistAirState({ playlistId: 'p1', state: null, now })).toBe('live');
  });
});

describe('playlistRecoveryNotice', () => {
  function recovery(patch: Partial<PlaylistRecovery> = {}): PlaylistRecovery {
    return {
      attempted: true,
      action: 'none',
      reason: 'playback_stalled',
      engineSynced: null,
      blocked: null,
      ...patch,
    };
  }

  it('keeps the legacy informational answer when no recovery was needed', () => {
    // Старый backend без поля recovery и здоровый источник — прежний info-тост.
    expect(playlistRecoveryNotice(null)).toBeNull();
    expect(playlistRecoveryNotice(undefined)).toBeNull();
    expect(playlistRecoveryNotice(recovery({ attempted: false }))).toBeNull();
    // `started` идёт существующим путём запуска, а не сообщением о восстановлении.
    expect(playlistRecoveryNotice(recovery({ action: 'started' }))).toBeNull();
  });

  it('reports a performed recovery without claiming a confirmed air', () => {
    expect(playlistRecoveryNotice(recovery({ action: 'restarted', engineSynced: false }))).toEqual({
      kind: 'info',
      message: 'Движок перезапущен — эфир восстанавливается',
    });
    expect(
      playlistRecoveryNotice(
        recovery({ action: 'reconciled', reason: 'engine_sync_failed', engineSynced: true }),
      )?.message,
    ).toContain('синхронизирован');
  });

  it('never shows a success message for a limited recovery', () => {
    const pending = playlistRecoveryNotice(recovery({ action: 'pending', blocked: 'cooldown' }));
    const blocked = playlistRecoveryNotice(recovery({ action: 'blocked', blocked: 'exhausted' }));

    expect(pending).toEqual({
      kind: 'info',
      message: 'Ожидает восстановления: повтор ограничен',
    });
    expect(blocked?.kind).toBe('error');
    expect(blocked?.message).toContain('Восстановление остановлено');
    expect(pending?.message).not.toContain('уже является источником');
    expect(blocked?.message).not.toContain('уже является источником');
  });

  it('turns a failed restart into an error', () => {
    const failed = playlistRecoveryNotice(recovery({ action: 'failed' }));
    expect(failed?.kind).toBe('error');
    expect(failed?.message).toContain('Не удалось перезапустить движок');
  });
});
