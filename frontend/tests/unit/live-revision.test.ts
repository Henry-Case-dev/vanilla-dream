import { describe, expect, it } from 'vitest';
import { normalizeNowPlaying } from '../../src/lib/api';
import { isStaleHttp, isStaleSnapshot } from '../../src/lib/live';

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
