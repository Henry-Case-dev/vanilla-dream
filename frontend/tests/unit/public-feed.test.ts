import { describe, expect, it } from 'vitest';
import {
  PUBLIC_API_TIMEOUT_MS,
  PublicFeed,
  PublicFeedTimeoutError,
  feedCandidates,
} from '../../src/lib/live';
import type { NowPlaying } from '../../src/lib/types';

/** Ручные таймеры: цикл опроса проверяется без реальных задержек. */
class ManualClock {
  private seq = 1;
  private current = 0;
  private timers = new Map<number, { at: number; fn: () => void }>();

  setTimeout = (fn: () => void, delay: number): number => {
    const id = this.seq++;
    this.timers.set(id, { at: this.current + delay, fn });
    return id;
  };

  clearTimeout = (id: number): void => {
    this.timers.delete(id);
  };

  advance(ms: number): void {
    const target = this.current + ms;
    for (;;) {
      const next = [...this.timers.entries()]
        .filter(([, timer]) => timer.at <= target)
        .sort((a, b) => a[1].at - b[1].at)[0];
      if (!next) break;
      this.timers.delete(next[0]);
      this.current = next[1].at;
      next[1].fn();
    }
    this.current = target;
  }

  pending(): number {
    return this.timers.size;
  }
}

function snapshot(title: string): NowPlaying {
  return { track: { title } } as unknown as NowPlaying;
}

/** Ответ ведёт себя как fetch: завершается только отменой. */
function hanging(signal: AbortSignal, onAbort?: () => void): Promise<NowPlaying> {
  return new Promise((_, reject) => {
    signal.addEventListener(
      'abort',
      () => {
        onAbort?.();
        reject(new DOMException('aborted', 'AbortError'));
      },
      { once: true },
    );
  });
}

function deferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((done) => {
    resolve = done;
  });
  return { promise, resolve };
}

const tick = () => new Promise<void>((resolve) => setTimeout(resolve, 0));

/** Таймеры, которые не должны срабатывать: ответ приходит сразу. */
const inertTimers = {
  setTimeout: (_handler: () => void, _delay: number): number => 1,
  clearTimeout: (_id: number): void => undefined,
};

describe('feedCandidates', () => {
  it('starts with the working origin, then the page origin and other reserves', () => {
    expect(feedCandidates('', ['https://primary', 'https://reserve'], 'https://primary')).toEqual([
      '',
      'https://reserve',
    ]);
    expect(
      feedCandidates(
        'https://reserve',
        ['https://primary', 'https://reserve', 'https://extra'],
        'https://primary',
      ),
    ).toEqual(['https://reserve', '', 'https://extra']);
  });
});

describe('PublicFeed', () => {
  it('moves to the next origin when one attempt times out', async () => {
    const clock = new ManualClock();
    const calls: string[] = [];
    const origins: string[] = [];
    let failure: unknown;
    const feed = new PublicFeed({
      candidates: () => ['https://slow', 'https://fast'],
      load: (origin, signal) => {
        calls.push(origin);
        return origin === 'https://slow'
          ? hanging(signal)
          : Promise.resolve(snapshot('Fast'));
      },
      accept: () => true,
      onOrigin: (origin) => origins.push(origin),
      onError: (caught) => {
        failure = caught;
      },
      timeoutMs: 3000,
      setTimeout: clock.setTimeout,
      clearTimeout: clock.clearTimeout,
    });

    const done = feed.request();
    expect(calls).toEqual(['https://slow']);
    clock.advance(3000);
    await done;

    expect(calls).toEqual(['https://slow', 'https://fast']);
    expect(origins).toEqual(['https://fast']);
    expect(failure).toBeUndefined();
    expect(clock.pending()).toBe(0);
  });

  it('reports a timeout when every origin is silent', async () => {
    const clock = new ManualClock();
    let failure: unknown;
    const feed = new PublicFeed({
      candidates: () => ['https://a', 'https://b'],
      load: (_origin, signal) => hanging(signal),
      accept: () => true,
      onError: (caught) => {
        failure = caught;
      },
      timeoutMs: PUBLIC_API_TIMEOUT_MS,
      setTimeout: clock.setTimeout,
      clearTimeout: clock.clearTimeout,
    });

    const done = feed.request();
    for (let attempt = 0; attempt < 2; attempt += 1) {
      clock.advance(PUBLIC_API_TIMEOUT_MS);
      await tick();
    }
    await done;
    expect(failure).toBeInstanceOf(PublicFeedTimeoutError);
  });

  it('keeps one request in flight and reruns once for repeated callers', async () => {
    const gate = deferred<NowPlaying>();
    let calls = 0;
    const origins: string[] = [];
    const feed = new PublicFeed({
      candidates: () => ['https://only'],
      load: () => {
        calls += 1;
        return gate.promise;
      },
      accept: () => true,
      onOrigin: (origin) => origins.push(origin),
      ...inertTimers,
    });

    const first = feed.request();
    expect(calls).toBe(1);
    const second = feed.request();
    const third = feed.request();
    expect(calls).toBe(1);
    expect(feed.busy()).toBe(true);

    gate.resolve(snapshot('Only'));
    await Promise.all([first, second, third]);

    // Последний вызов побеждает: ровно один перезапуск, без параллельных дублей.
    expect(calls).toBe(2);
    expect(origins).toEqual(['https://only', 'https://only']);
    expect(feed.busy()).toBe(false);
  });

  it('skips a stale snapshot and accepts the next origin', async () => {
    const calls: string[] = [];
    const origins: string[] = [];
    const feed = new PublicFeed({
      candidates: () => ['https://old', 'https://fresh'],
      load: (origin) => {
        calls.push(origin);
        return Promise.resolve(snapshot(origin));
      },
      accept: (_data, origin) => origin === 'https://fresh',
      onOrigin: (origin) => origins.push(origin),
      ...inertTimers,
    });

    await feed.request();
    expect(calls).toEqual(['https://old', 'https://fresh']);
    expect(origins).toEqual(['https://fresh']);
  });

  it('continues to the next origin after an invalid payload', async () => {
    const calls: string[] = [];
    const origins: string[] = [];
    const feed = new PublicFeed({
      candidates: () => ['https://invalid', 'https://valid'],
      load: (origin) => {
        calls.push(origin);
        return origin === 'https://invalid'
          ? Promise.reject(new Error('Некорректный ответ сервера: now-playing'))
          : Promise.resolve(snapshot('Valid'));
      },
      accept: () => true,
      onOrigin: (origin) => origins.push(origin),
      ...inertTimers,
    });

    await feed.request();
    expect(calls).toEqual(['https://invalid', 'https://valid']);
    expect(origins).toEqual(['https://valid']);
  });

  it('keeps the last snapshot and reports one error when all origins fail', async () => {
    const calls: string[] = [];
    const failures: unknown[] = [];
    const feed = new PublicFeed({
      candidates: () => ['https://a', 'https://b'],
      load: (origin) => {
        calls.push(origin);
        return Promise.reject(new Error(`offline ${origin}`));
      },
      accept: () => true,
      onError: (caught) => failures.push(caught),
      ...inertTimers,
    });

    await feed.request();
    expect(calls).toEqual(['https://a', 'https://b']);
    expect(failures).toHaveLength(1);
    expect((failures[0] as Error).message).toBe('offline https://b');
  });

  it('aborts the active attempt on dispose without reporting a failure', async () => {
    let aborted = false;
    const failures: unknown[] = [];
    const feed = new PublicFeed({
      candidates: () => ['https://hanging'],
      load: (_origin, signal) => hanging(signal, () => {
        aborted = true;
      }),
      accept: () => true,
      onError: (caught) => failures.push(caught),
      ...inertTimers,
    });

    const done = feed.request();
    await tick();
    feed.dispose();
    await done;
    expect(aborted).toBe(true);
    expect(failures).toEqual([]);
  });
});
