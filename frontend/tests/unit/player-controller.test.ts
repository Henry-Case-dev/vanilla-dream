import { describe, expect, it } from 'vitest';
import {
  BLOCKED_MESSAGE,
  BUFFER_GRACE_MS,
  CONNECT_WATCHDOG_MS,
  PlaybackController,
  type PlaybackAdapter,
  type PlaybackSnapshot,
  type StationSignal,
} from '../../src/lib/player-controller';

class Clock {
  now = 0;
  private seq = 1;
  private timeouts: Array<{ id: number; at: number; fn: () => void }> = [];
  private intervals: Array<{ id: number; every: number; at: number; fn: () => void }> = [];

  setTimeout = (fn: () => void, delay: number): number => {
    const id = this.seq++;
    this.timeouts.push({ id, at: this.now + delay, fn });
    return id;
  };

  clearTimeout = (id: number): void => {
    this.timeouts = this.timeouts.filter((timer) => timer.id !== id);
  };

  setInterval = (fn: () => void, delay: number): number => {
    const id = this.seq++;
    this.intervals.push({ id, every: delay, at: this.now + delay, fn });
    return id;
  };

  clearInterval = (id: number): void => {
    this.intervals = this.intervals.filter((timer) => timer.id !== id);
  };

  pendingTimeouts(): number {
    return this.timeouts.length;
  }

  advance(ms: number): void {
    const target = this.now + ms;
    for (;;) {
      const nextTimeout = this.timeouts.reduce<{ id: number; at: number; fn: () => void } | null>(
        (best, timer) => (timer.at <= target && (!best || timer.at < best.at) ? timer : best),
        null,
      );
      const nextInterval = this.intervals.reduce<{
        id: number;
        every: number;
        at: number;
        fn: () => void;
      } | null>((best, timer) => (timer.at <= target && (!best || timer.at < best.at) ? timer : best), null);
      if (!nextTimeout && !nextInterval) break;
      if (nextTimeout && (!nextInterval || nextTimeout.at <= nextInterval.at)) {
        this.now = nextTimeout.at;
        this.timeouts = this.timeouts.filter((timer) => timer.id !== nextTimeout.id);
        nextTimeout.fn();
      } else if (nextInterval) {
        this.now = nextInterval.at;
        nextInterval.at += nextInterval.every;
        nextInterval.fn();
      }
    }
    this.now = target;
  }
}

class FakeAdapter implements PlaybackAdapter {
  sources: string[] = [];
  playCalls = 0;
  pauseCalls = 0;
  resetCalls = 0;
  playing = false;
  time = 0;
  playImpl: () => Promise<void> = () => {
    this.playing = true;
    return Promise.resolve();
  };

  setSource = (url: string): void => {
    this.sources.push(url);
    this.playing = false;
  };

  play = (): Promise<void> => {
    this.playCalls += 1;
    return this.playImpl();
  };

  pause = (): void => {
    this.pauseCalls += 1;
    this.playing = false;
  };

  reset = (): void => {
    this.resetCalls += 1;
    this.playing = false;
  };

  isPlaying = (): boolean => this.playing;

  currentTime = (): number => this.time;
}

function station(overrides: Partial<StationSignal> = {}): StationSignal {
  return { desired: 'playing', status: 'on_air', streamUrl: '/radio.mp3', ...overrides };
}

function setup(initial: StationSignal = station(), resolveSourceUrl?: (url: string) => string) {
  const clock = new Clock();
  const adapter = new FakeAdapter();
  let current = initial;
  let snapshot: PlaybackSnapshot = { intent: 'idle', state: 'idle', error: null, attempts: 0 };
  const controller = new PlaybackController({
    adapter,
    getStation: () => current,
    resolveSourceUrl,
    onChange: (next) => {
      snapshot = next;
    },
    now: () => clock.now,
    setTimeout: clock.setTimeout,
    clearTimeout: clock.clearTimeout,
    setInterval: clock.setInterval,
    clearInterval: clock.clearInterval,
  });
  controller.start();
  controller.setStation(initial);
  return {
    clock,
    adapter,
    controller,
    get snapshot() {
      return snapshot;
    },
    setStation(next: StationSignal) {
      current = next;
      controller.setStation(next);
    },
  };
}

async function flush(): Promise<void> {
  await Promise.resolve();
  await Promise.resolve();
}

describe('local player intent', () => {
  it('rotates after a stalled connection and only promotes a confirmed replacement', async () => {
    const primary = 'https://one.example/radio.mp3';
    const reserve = 'https://two.example/radio.mp3';
    const ctx = setup(station({ streamUrl: primary, alternatives: [reserve] }));
    let rejectLate!: (reason: Error) => void;
    ctx.adapter.playImpl = () => new Promise((_, reject) => { rejectLate = reject; });
    ctx.controller.play();
    ctx.adapter.playImpl = () => new Promise(() => undefined);
    ctx.clock.advance(CONNECT_WATCHDOG_MS + 1000);
    expect(ctx.adapter.sources).toEqual([primary, `${reserve}?t=10000`]);
    ctx.controller.notify('playing', primary);
    expect(ctx.snapshot.confirmedUrl).toBeUndefined();
    ctx.adapter.playing = true;
    ctx.controller.notify('playing', ctx.adapter.sources[1]);
    rejectLate(new Error('late'));
    await flush();
    ctx.setStation(station({ streamUrl: primary, alternatives: [reserve] }));
    ctx.controller.accelerate();
    expect(ctx.snapshot.confirmedUrl).toBe(reserve);
    expect(ctx.adapter.sources).toHaveLength(2);
    ctx.clock.advance(500);
    ctx.controller.notify('error', ctx.adapter.sources[1]);
    ctx.clock.advance(1000);
    expect(ctx.adapter.sources[2]).toBe(`${primary}?t=11500`);
    expect(ctx.snapshot.confirmedUrl).toBe(reserve);
    ctx.controller.cancel();
    ctx.clock.advance(60000);
    expect(ctx.adapter.sources).toHaveLength(3);
  });

  it('keeps backoff across multiple unavailable origins and stops on browser policy denial', async () => {
    const urls = ['one', 'two', 'three'].map((host) => `https://${host}.example/radio.mp3`);
    const ctx = setup(station({ streamUrl: urls[0], alternatives: urls.slice(1) }));
    ctx.adapter.playImpl = () => Promise.reject(new Error('down'));
    ctx.controller.play();
    await flush();
    for (const delay of [1000, 2000, 4000]) {
      ctx.clock.advance(delay);
      await flush();
    }
    expect(ctx.adapter.sources.map((url) => url.split('?')[0])).toEqual([...urls, urls[0]]);
    ctx.adapter.playImpl = () => Promise.reject({ name: 'NotAllowedError' });
    ctx.clock.advance(8000);
    await flush();
    ctx.controller.accelerate();
    ctx.clock.advance(60_000);
    expect(ctx.snapshot.state).toBe('blocked');
    expect(ctx.adapter.sources).toHaveLength(5);
  });

  it('keeps user intent when the browser pauses, ends or errors', async () => {
    const ctx = setup();
    ctx.controller.play();
    await flush();
    ctx.adapter.playing = true;
    ctx.controller.notify('playing');
    expect(ctx.snapshot.state).toBe('playing');
    expect(ctx.snapshot.intent).toBe('playing');

    ctx.clock.advance(500);
    ctx.controller.notify('pause');
    expect(ctx.snapshot.intent).toBe('reconnecting');
    expect(ctx.snapshot.state).toBe('reconnecting');
    expect(ctx.adapter.resetCalls).toBe(0);

    ctx.controller.notify('ended');
    expect(ctx.snapshot.intent).not.toBe('idle');
    ctx.controller.notify('error');
    expect(ctx.snapshot.intent).not.toBe('idle');

    ctx.controller.stop();
    expect(ctx.snapshot.intent).toBe('idle');
    expect(ctx.snapshot.state).toBe('idle');
  });

  it('re-creates the same URL on repeated play when the element is not playing', async () => {
    const ctx = setup();
    ctx.controller.play();
    await flush();
    ctx.adapter.playing = true;
    ctx.controller.notify('playing');
    expect(ctx.adapter.sources).toHaveLength(1);

    ctx.controller.play();
    expect(ctx.adapter.sources).toHaveLength(1);

    ctx.adapter.playing = false;
    ctx.controller.play();
    expect(ctx.adapter.sources).toHaveLength(2);
    expect(ctx.adapter.sources[1]).toBe('/radio.mp3');
  });

  it('reconnects after an error on the same URL with cache-busting only on reconnect', async () => {
    const ctx = setup();
    ctx.adapter.playImpl = () => Promise.reject(new Error('stream down'));
    ctx.controller.play();
    await flush();
    expect(ctx.adapter.sources[0]).toBe('/radio.mp3');
    expect(ctx.snapshot.state).toBe('reconnecting');

    ctx.clock.advance(999);
    expect(ctx.adapter.sources).toHaveLength(1);
    ctx.clock.advance(1);
    expect(ctx.adapter.sources).toHaveLength(2);
    expect(ctx.adapter.sources[1]).toMatch(/^\/radio\.mp3\?t=\d+$/);
  });

  it('rotates to the configured reserve after a failed primary and ignores callbacks from the old URL', async () => {
    const ctx = setup(station({
      alternatives: ['https://reserve.radio.example/radio.mp3'],
    }));
    ctx.adapter.playImpl = () => Promise.reject(new Error('primary down'));

    ctx.controller.play();
    await flush();
    expect(ctx.adapter.sources[0]).toBe('/radio.mp3');
    expect(ctx.snapshot.intent).not.toBe('idle');

    ctx.adapter.playImpl = () => new Promise<void>(() => undefined);
    ctx.clock.advance(1000);
    expect(ctx.adapter.sources[1]).toMatch(/^https:\/\/reserve\.radio\.example\/radio\.mp3\?t=/);

    ctx.adapter.playing = true;
    ctx.controller.notify('playing', 'https://primary.radio.example/radio.mp3');
    expect(ctx.snapshot.state).toBe('reconnecting');
    ctx.controller.notify('playing', 'https://reserve.radio.example/radio.mp3?t=1000');
    expect(ctx.snapshot.state).toBe('playing');
    expect(ctx.snapshot.confirmedUrl).toBe('https://reserve.radio.example/radio.mp3');
  });

  it('keeps a healthy reserve across metadata status changes without rotating it', async () => {
    const primary = 'https://primary.example/radio.mp3';
    const reserve = 'https://reserve.example/radio.mp3';
    const ctx = setup(station({ streamUrl: primary, alternatives: [reserve] }));
    ctx.adapter.playImpl = () => Promise.reject(new Error('primary down'));
    ctx.controller.play();
    await flush();
    ctx.adapter.playImpl = () => new Promise<void>(() => undefined);
    ctx.clock.advance(1000);
    const reserveUrl = ctx.adapter.sources[1];
    expect(reserveUrl).toMatch(/^https:\/\/reserve\.example\/radio\.mp3\?t=/);
    ctx.adapter.playing = true;
    ctx.controller.notify('playing', reserveUrl);
    expect(ctx.snapshot.state).toBe('playing');
    expect(ctx.snapshot.confirmedUrl).toBe(reserve);

    const sources = ctx.adapter.sources.length;
    const playCalls = ctx.adapter.playCalls;
    // Пока metadata обновляется, статус станции может мигнуть между значениями.
    ctx.setStation(station({ streamUrl: primary, alternatives: [reserve], status: 'reconnecting' }));
    ctx.setStation(station({ streamUrl: primary, alternatives: [reserve], status: 'on_air' }));
    ctx.clock.advance(500);

    expect(ctx.adapter.sources).toHaveLength(sources);
    expect(ctx.adapter.playCalls).toBe(playCalls);
    expect(ctx.snapshot.state).toBe('playing');
    expect(ctx.snapshot.confirmedUrl).toBe(reserve);
  });

  it('keeps rotating across configured addresses when a reserve attempt hangs', async () => {
    const ctx = setup(station({
      alternatives: ['https://reserve.radio.example/radio.mp3'],
    }));
    ctx.adapter.playImpl = () => new Promise<void>(() => undefined);
    ctx.controller.play();
    await flush();

    ctx.clock.advance(CONNECT_WATCHDOG_MS + 1000);
    expect(ctx.adapter.sources[1]).toMatch(/^https:\/\/reserve\.radio\.example\/radio\.mp3\?t=/);
    expect(ctx.snapshot.intent).not.toBe('idle');
    ctx.controller.stop();
    ctx.clock.advance(60_000);
    expect(ctx.adapter.sources).toHaveLength(2);
  });

  it('treats an unexpected ended as a reconnect, not as a stop', async () => {
    const ctx = setup();
    ctx.controller.play();
    await flush();
    ctx.adapter.playing = true;
    ctx.controller.notify('playing');
    ctx.clock.advance(300);
    ctx.controller.notify('ended');
    expect(ctx.snapshot.intent).toBe('playing');
    expect(ctx.snapshot.state).toBe('reconnecting');
    ctx.clock.advance(1000);
    expect(ctx.adapter.sources).toHaveLength(2);
  });

  it('buffers one waiting and reconnects only after the grace window', async () => {
    const ctx = setup();
    ctx.controller.play();
    await flush();
    ctx.adapter.playing = true;
    ctx.controller.notify('playing');
    ctx.adapter.time = 1;
    ctx.controller.notify('timeupdate');
    ctx.clock.advance(BUFFER_GRACE_MS / 2);
    ctx.controller.notify('waiting');
    expect(ctx.snapshot.state).toBe('buffering');
    expect(ctx.adapter.sources).toHaveLength(1);

    ctx.clock.advance(BUFFER_GRACE_MS / 2 + 500);
    expect(ctx.snapshot.state).toBe('reconnecting');
    expect(ctx.adapter.sources.length).toBeGreaterThan(1);
  });

  it('blocks on autoplay rejection without aggressive retries', async () => {
    const ctx = setup();
    ctx.adapter.playImpl = () =>
      Promise.reject(Object.assign(new Error('blocked'), { name: 'NotAllowedError' }));
    ctx.controller.play();
    await flush();
    expect(ctx.snapshot.state).toBe('blocked');
    expect(ctx.snapshot.error).toBe(BLOCKED_MESSAGE);
    ctx.clock.advance(60_000);
    expect(ctx.adapter.sources).toHaveLength(1);
  });

  it('ignores a stale attempt result', async () => {
    const ctx = setup();
    const pending: Array<{ resolve: () => void }> = [];
    ctx.adapter.playImpl = () =>
      new Promise<void>((resolve) => {
        pending.push({ resolve });
      });
    ctx.controller.play();
    await flush();
    ctx.controller.play();
    await flush();
    expect(ctx.adapter.sources).toHaveLength(2);

    ctx.adapter.playing = true;
    pending[0]?.resolve();
    await flush();
    expect(ctx.snapshot.state).toBe('connecting');

    pending[1]?.resolve();
    await flush();
    expect(ctx.snapshot.state).toBe('playing');
  });

  it('retries a stuck play() through the normal backoff instead of staying connecting', async () => {
    const ctx = setup();
    ctx.adapter.playImpl = () => new Promise<void>(() => undefined);
    ctx.controller.play();
    await flush();
    expect(ctx.snapshot.state).toBe('connecting');
    expect(ctx.adapter.sources).toHaveLength(1);

    ctx.clock.advance(CONNECT_WATCHDOG_MS - 1);
    expect(ctx.snapshot.state).toBe('connecting');
    expect(ctx.adapter.sources).toHaveLength(1);

    // Конкретная попытка не дала ни playing, ни ошибки — watchdog завершает её.
    ctx.clock.advance(1);
    expect(ctx.snapshot.state).toBe('reconnecting');
    expect(ctx.adapter.sources).toHaveLength(1);

    // Далее действует обычная возрастающая пауза 1/2/4/8/15/30 с.
    ctx.clock.advance(1000);
    expect(ctx.adapter.sources).toHaveLength(2);
    expect(ctx.adapter.sources[1]).toMatch(/^\/radio\.mp3\?t=\d+$/);
  });

  it('resolves legacy relative URLs before filtering stale browser audio events', () => {
    const primary = 'https://primary.example/radio.mp3';
    const ctx = setup(station({ streamUrl: '/radio.mp3' }),
      (url) => new URL(url, primary).href);
    ctx.controller.play();
    ctx.adapter.playing = true;
    ctx.controller.notify('playing', primary);
    expect(ctx.snapshot.state).toBe('playing');
    ctx.clock.advance(300);
    ctx.controller.notify('error', 'https://old.example/radio.mp3');
    expect(ctx.snapshot.state).toBe('playing');
    ctx.controller.notify('error', primary);
    expect(ctx.snapshot.state).toBe('reconnecting');
  });

  it('cancels the connect watchdog as soon as the stream makes progress', async () => {
    const ctx = setup();
    ctx.adapter.playImpl = () => new Promise<void>(() => undefined);
    ctx.controller.play();
    await flush();
    expect(ctx.snapshot.state).toBe('connecting');

    ctx.adapter.time = 1;
    ctx.controller.notify('timeupdate');
    expect(ctx.snapshot.state).toBe('playing');

    // Меньше 10-секундного buffer grace, но больше watchdog: таймаут снят,
    // здоровый поток не пересоздаётся.
    ctx.clock.advance(CONNECT_WATCHDOG_MS + 500);
    expect(ctx.adapter.sources).toHaveLength(1);
    expect(ctx.snapshot.state).toBe('playing');
  });

  it('keeps one scheduled retry and one active attempt', async () => {
    const ctx = setup();
    ctx.adapter.playImpl = () => Promise.reject(new Error('down'));
    ctx.controller.play();
    await flush();
    expect(ctx.clock.pendingTimeouts()).toBe(1);
    ctx.controller.notify('error');
    ctx.controller.notify('abort');
    expect(ctx.clock.pendingTimeouts()).toBe(1);
    ctx.clock.advance(1000);
    expect(ctx.adapter.sources).toHaveLength(2);
  });

  it('cancels while busy and never retries after cancel', async () => {
    const ctx = setup();
    ctx.adapter.playImpl = () => Promise.reject(new Error('down'));
    ctx.controller.play();
    await flush();
    expect(ctx.snapshot.state).toBe('reconnecting');
    ctx.controller.cancel();
    expect(ctx.snapshot.intent).toBe('idle');
    ctx.clock.advance(60_000);
    expect(ctx.adapter.sources).toHaveLength(1);
  });

  it('keeps intent while the owner stops the station and resumes on start', async () => {
    const ctx = setup();
    ctx.controller.play();
    await flush();
    ctx.adapter.playing = true;
    ctx.controller.notify('playing');

    ctx.setStation(station({ desired: 'stopped', status: 'off' }));
    expect(ctx.snapshot.state).toBe('station_off');
    expect(ctx.snapshot.intent).toBe('playing');
    expect(ctx.adapter.pauseCalls).toBeGreaterThan(0);

    ctx.setStation(station({ desired: 'playing', status: 'on_air' }));
    expect(ctx.adapter.sources).toHaveLength(2);
    expect(ctx.snapshot.state).toBe('connecting');
  });

  it('accelerates on online and station on-air without duplicate timers', async () => {
    const ctx = setup();
    ctx.adapter.playImpl = () => Promise.reject(new Error('down'));
    ctx.controller.play();
    await flush();
    ctx.clock.advance(500);
    ctx.controller.accelerate();
    expect(ctx.adapter.sources).toHaveLength(2);
    // Остаётся только watchdog текущей попытки, без дублирующего retry-таймера.
    expect(ctx.clock.pendingTimeouts()).toBe(1);

    ctx.controller.accelerate();
    expect(ctx.adapter.sources).toHaveLength(3);
  });

  it('does not reconnect on unrelated station/SSE updates', async () => {
    const ctx = setup();
    ctx.controller.play();
    await flush();
    ctx.adapter.playing = true;
    ctx.controller.notify('playing');
    const before = ctx.adapter.sources.length;
    for (let index = 0; index < 5; index += 1) {
      ctx.controller.setStation(station());
      ctx.controller.notify('timeupdate');
    }
    expect(ctx.adapter.sources).toHaveLength(before);
  });

  it('backs off 1/2/4/8/15/30 s and recovers after a long outage', async () => {
    const ctx = setup();
    let fail = true;
    ctx.adapter.playImpl = () => (fail ? Promise.reject(new Error('down')) : Promise.resolve());
    ctx.controller.play();
    await flush();
    const delays = [1000, 2000, 4000, 8000, 15000, 30000];
    for (const delay of delays) {
      const before = ctx.adapter.sources.length;
      ctx.clock.advance(delay);
      await flush();
      expect(ctx.adapter.sources.length).toBe(before + 1);
    }
    expect(ctx.snapshot.state).toBe('unavailable');
    fail = false;
    ctx.controller.reconnect();
    await flush();
    ctx.adapter.playing = true;
    ctx.controller.notify('playing');
    expect(ctx.snapshot.state).toBe('playing');
    expect(ctx.snapshot.intent).toBe('playing');
  });

  it('never auto-connects a visitor who did not press play', () => {
    const ctx = setup(station({ desired: 'stopped', status: 'off' }));
    ctx.setStation(station());
    expect(ctx.adapter.playCalls).toBe(0);
    expect(ctx.snapshot.state).toBe('idle');
  });
});


describe('station switch isolation', () => {
  it('closes the old stream on station switch and reconnects only while listener intent is active', async () => {
    const a = station({ stationKey: 'station:a', streamUrl: '/a/radio.mp3' });
    const b = station({ stationKey: 'station:b', streamUrl: '/b/radio.mp3' });
    const ctx = setup(a);
    ctx.controller.play();
    await flush();
    ctx.adapter.playing = true;
    ctx.controller.notify('playing');
    expect(ctx.snapshot.state).toBe('playing');

    ctx.controller.switchAway();
    expect(ctx.snapshot.intent).toBe('playing');
    expect(ctx.snapshot.state).toBe('connecting');
    expect(ctx.adapter.resetCalls).toBeGreaterThan(0);

    const playsBefore = ctx.adapter.playCalls;
    ctx.setStation(b);
    await flush();
    expect(ctx.adapter.sources.at(-1)).toBe('/b/radio.mp3');
    expect(ctx.adapter.playCalls).toBe(playsBefore + 1);
  });

  it('keeps listening intent through a stopped station without playing another stream', async () => {
    const a = station({ stationKey: 'station:a', streamUrl: '/a/radio.mp3' });
    const stopped = station({ stationKey: 'station:b', desired: 'stopped', status: 'off', streamUrl: '/b/radio.mp3' });
    const c = station({ stationKey: 'station:c', streamUrl: '/c/radio.mp3' });
    const ctx = setup(a);
    ctx.controller.play();
    await flush();
    ctx.adapter.playing = true;
    ctx.controller.notify('playing');

    ctx.setStation(stopped);
    expect(ctx.snapshot.state).toBe('station_off');
    expect(ctx.snapshot.intent).not.toBe('idle');
    expect(ctx.adapter.sources.at(-1)).not.toBe('/b/radio.mp3');

    const playsBefore = ctx.adapter.playCalls;
    ctx.setStation(c);
    await flush();
    expect(ctx.adapter.playCalls).toBe(playsBefore + 1);
    expect(ctx.adapter.sources.at(-1)).toBe('/c/radio.mp3');
  });

  it('never starts audio for a visitor who did not intend to listen', () => {
    const a = station({ stationKey: 'station:a', streamUrl: '/a/radio.mp3' });
    const b = station({ stationKey: 'station:b', streamUrl: '/b/radio.mp3' });
    const ctx = setup(a);
    ctx.controller.switchAway();
    ctx.setStation(b);
    expect(ctx.adapter.playCalls).toBe(0);
    expect(ctx.snapshot.state).toBe('idle');
    expect(ctx.snapshot.intent).toBe('idle');
  });

  it('keeps the active source when a recovered primary changes station streamUrl, and uses it for a new play', async () => {
    const primary = 'https://primary.example/one/radio.mp3';
    const reserve = 'https://reserve.example/one/radio.mp3';
    const ctx = setup(station({
      stationKey: 'station:one',
      streamUrl: reserve,
      alternatives: [primary],
    }));
    ctx.controller.play();
    await flush();
    expect(ctx.adapter.sources).toEqual([reserve]);
    ctx.adapter.playing = true;
    ctx.controller.notify('playing');
    ctx.adapter.time = 42;

    // Метаданные вернулись на primary: streamUrl/alternatives изменились,
    // но активный/подключаемый поток не должен сбрасываться.
    ctx.setStation(station({
      stationKey: 'station:one',
      streamUrl: primary,
      alternatives: [reserve],
    }));
    expect(ctx.adapter.sources).toEqual([reserve]);
    expect(ctx.adapter.resetCalls).toBe(0);
    expect(ctx.snapshot.confirmedUrl).toBe(reserve);
    expect(ctx.adapter.time).toBe(42);

    // Новый явный локальный запуск уже использует основной адрес.
    ctx.controller.stop();
    ctx.adapter.playing = false;
    ctx.controller.play();
    await flush();
    expect(ctx.adapter.sources).toEqual([reserve, primary]);
  });

  it('does not reset a connecting source when only the preferred origin changes', () => {
    const primary = 'https://primary.example/one/radio.mp3';
    const reserve = 'https://reserve.example/one/radio.mp3';
    const ctx = setup(station({
      stationKey: 'station:one',
      streamUrl: reserve,
      alternatives: [primary],
    }));
    ctx.adapter.playImpl = () => new Promise(() => undefined);
    ctx.controller.play();
    expect(ctx.adapter.sources).toEqual([reserve]);
    expect(ctx.snapshot.state).toBe('connecting');

    ctx.setStation(station({
      stationKey: 'station:one',
      streamUrl: primary,
      alternatives: [reserve],
    }));
    expect(ctx.adapter.sources).toEqual([reserve]);
    expect(ctx.adapter.resetCalls).toBe(0);
    expect(ctx.snapshot.state).toBe('connecting');
  });
});
