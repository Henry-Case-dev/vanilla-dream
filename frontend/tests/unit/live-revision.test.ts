import { describe, expect, it } from 'vitest';
import { normalizeNowPlaying } from '../../src/lib/api';
import {
  effectiveControl,
  isStaleHttp,
  isStaleRollbackSnapshot,
  isStaleSnapshot,
} from '../../src/lib/live';
import { playlistAirState } from '../../src/lib/playlist-air';
import type { NowPlaying, StationState } from '../../src/lib/types';

describe('live revision guard', () => {
  it('ignores an HTTP payload older than the SSE revision', () => {
    expect(isStaleHttp(12, 11)).toBe(true);
    expect(isStaleHttp(12, 12)).toBe(false);
    expect(isStaleHttp(12, 13)).toBe(false);
  });
});

describe('snapshot generation guard', () => {
  const earlier = '2026-11-30T10:00:00+00:00';
  const later = '2026-11-30T10:00:05+00:00';

  it('keeps the existing protection against a genuinely stale HTTP snapshot', () => {
    // Same generation: HTTP response started earlier than the SSE we already have.
    expect(
      isStaleSnapshot(
        { revision: 12, serverTime: later },
        { revision: 11, serverTime: earlier },
      ),
    ).toBe(true);
    // Equal server time falls back to revision comparison.
    expect(
      isStaleSnapshot(
        { revision: 12, serverTime: later },
        { revision: 11, serverTime: later },
      ),
    ).toBe(true);
    expect(
      isStaleSnapshot(
        { revision: 12, serverTime: later },
        { revision: 13, serverTime: later },
      ),
    ).toBe(false);
  });

  it('accepts a restored database with a lower revision but a newer server time', () => {
    // A backup restore resets the revision (100 -> 5) while the server clock moves on.
    expect(
      isStaleSnapshot(
        { revision: 100, serverTime: earlier },
        { revision: 5, serverTime: later },
      ),
    ).toBe(false);
  });

  it('still rejects a stale snapshot whose revision happens to be higher', () => {
    // An in-flight pre-restore HTTP response is older than the restored state.
    expect(
      isStaleSnapshot(
        { revision: 5, serverTime: later },
        { revision: 100, serverTime: earlier },
      ),
    ).toBe(true);
  });

  it('falls back to revision comparison when server_time is absent', () => {
    expect(
      isStaleSnapshot(
        { revision: 10, serverTime: null },
        { revision: 9, serverTime: '2026-11-30T10:00:05+00:00' },
      ),
    ).toBe(true);
    expect(
      isStaleSnapshot(
        { revision: 10, serverTime: '2026-11-30T10:00:00+00:00' },
        { revision: 9, serverTime: null },
      ),
    ).toBe(true);
    expect(
      isStaleSnapshot(
        { revision: 10, serverTime: null },
        { revision: 11, serverTime: null },
      ),
    ).toBe(false);
  });

  it('rejects stale pre-rollback HTTP snapshots after an accepted rollback', () => {
    const barrier = { timeMs: Date.parse(later), revision: 5 };
    // Старый ответ с более ранним временем отбрасывается.
    expect(
      isStaleRollbackSnapshot(
        { revision: 5, serverTime: later },
        { revision: 100, serverTime: earlier },
        barrier,
      ),
    ).toBe(true);
    // Та же миллисекунда rollback, но старая большая ревизия тоже устарела.
    expect(
      isStaleRollbackSnapshot(
        { revision: 5, serverTime: later },
        { revision: 100, serverTime: later },
        barrier,
      ),
    ).toBe(true);
    // Новый снимок после rollback с более новым временем принимается.
    const newest = '2026-11-30T10:00:09+00:00';
    expect(
      isStaleRollbackSnapshot(
        { revision: 5, serverTime: later },
        { revision: 8, serverTime: newest },
        barrier,
      ),
    ).toBe(false);
    expect(
      isStaleRollbackSnapshot(
        { revision: 5, serverTime: later },
        { revision: 8, serverTime: newest },
        null,
      ),
    ).toBe(false);
  });

  it('uses legacy revision ceiling fallback when rollback has no server_time', () => {
    const barrier = { timeMs: null, revision: 5, legacyCeiling: 100 };
    // Старый pre-rollback HTTP-снимок с ревизией из прежнего поколения отбрасывается.
    expect(
      isStaleRollbackSnapshot(
        { revision: 5, serverTime: null },
        { revision: 100, serverTime: null },
        barrier,
      ),
    ).toBe(true);
    expect(
      isStaleRollbackSnapshot(
        { revision: 5, serverTime: null },
        { revision: 100, serverTime: '2026-11-30T10:00:03+00:00' },
        barrier,
      ),
    ).toBe(true);
    // Первый пост-rollback снимок с новой ревизией проходит.
    expect(
      isStaleRollbackSnapshot(
        { revision: 5, serverTime: null },
        { revision: 6, serverTime: null },
        barrier,
      ),
    ).toBe(false);
    // Временной barrier также отбрасывает ответ без server_time со старой ревизией.
    const timed = { timeMs: Date.parse(later), revision: 5, legacyCeiling: 100 };
    expect(
      isStaleRollbackSnapshot(
        { revision: 5, serverTime: later },
        { revision: 100, serverTime: null },
        timed,
      ),
    ).toBe(true);
    expect(
      isStaleRollbackSnapshot(
        { revision: 5, serverTime: later },
        { revision: 6, serverTime: null },
        timed,
      ),
    ).toBe(false);
  });

  it('normalizes server_time from the now-playing payload', () => {
    const payload = {
      station: {
        name: 'Vanilla Dream Radio',
        status: 'on_air',
        desired: 'playing',
        stream_url: 'https://radio.example/radio.mp3',
        base_url: 'https://radio.example',
        state_revision: 7,
      },
      track: null,
      source: null,
      server_time: '2026-11-30T10:00:05+00:00',
    };
    expect(normalizeNowPlaying(payload).serverTime).toBe('2026-11-30T10:00:05+00:00');
    expect(normalizeNowPlaying({ ...payload, server_time: undefined }).serverTime).toBeNull();
  });
});

function controlState(patch: Partial<StationState> = {}): StationState {
  return {
    mode: 'playlist',
    selectedPlaylistId: 'p1',
    programPlaylistId: 'p1',
    effectiveSource: { kind: 'playlist', playlistId: 'p1', name: 'P1', reason: null },
    pendingSource: null,
    override: null,
    desired: 'playing',
    status: 'starting',
    reason: 'engine_starting',
    repeatGovernedBy: 'playlist',
    engineInstance: 'engine-1',
    revision: 5,
    appliedRevision: 5,
    notice: null,
    diagnosticReason: null,
    ...patch,
  };
}

function publicNow(patch: Partial<NowPlaying['station']> = {}): NowPlaying {
  return {
    station: {
      name: 'Station',
      description: null,
      status: 'reconnecting',
      statusLabel: 'Переподключение',
      reason: 'mount_missing',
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
      revision: 5,
      notice: null,
      diagnosticReason: null,
      ...patch,
    },
    track: null,
    source: null,
    listeners: { available: true, count: 0 },
    nextTrack: null,
    nextScheduleChange: null,
    statsAvailable: true,
    queueRevision: 1,
    historyRevision: 1,
    serverTime: '2026-11-30T10:00:05+00:00',
  };
}

describe('effectiveControl freshness', () => {
  it('takes a state transition from the SSE snapshot at the same revision', () => {
    // backend ещё не увеличивает ревизию на переходе статуса: админский
    // снимок «starting» устарел, публичный SSE уже «reconnecting».
    const merged = effectiveControl(controlState(), publicNow());
    expect(merged?.status).toBe('reconnecting');
    expect(merged?.reason).toBe('mount_missing');
    // Страница плейлиста использует этот же селектор: ожидание, а не live.
    expect(playlistAirState({ playlistId: 'p1', state: merged, now: publicNow() })).toBe(
      'reconnecting',
    );
  });

  it('prefers a newer public revision over a stale admin snapshot', () => {
    const merged = effectiveControl(
      controlState({ status: 'on_air', reason: 'playing' }),
      publicNow({ status: 'error', reason: 'engine_unavailable', revision: 6 }),
    );
    expect(merged?.status).toBe('error');
    expect(merged?.revision).toBe(6);
  });

  it('keeps a newer admin snapshot over an older public one', () => {
    const control = controlState({ status: 'on_air', reason: 'playing', revision: 7 });
    const merged = effectiveControl(control, publicNow({ revision: 6 }));
    expect(merged).toBe(control);
    expect(merged?.status).toBe('on_air');
  });

  it('keeps admin-only fields (pending source, applied revision) while refreshing status', () => {
    const control = controlState({
      pendingSource: { playlistId: 'p2', mode: 'next', requestedAt: null },
      appliedRevision: 4,
    });
    const merged = effectiveControl(control, publicNow());
    expect(merged?.status).toBe('reconnecting');
    expect(merged?.pendingSource?.playlistId).toBe('p2');
    expect(merged?.appliedRevision).toBe(4);
    expect(merged?.selectedPlaylistId).toBe('p1');
  });

  it('falls back to the public station before the admin endpoint answers', () => {
    const merged = effectiveControl(null, publicNow({ status: 'on_air', reason: 'playing' }));
    expect(merged?.status).toBe('on_air');
    expect(merged?.appliedRevision).toBeNull();
  });
});
