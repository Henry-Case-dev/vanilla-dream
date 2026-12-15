import { describe, expect, it } from 'vitest';
import {
  PUBLIC_API_TIMEOUT_MS,
  PublicFeed,
  PublicFeedTimeoutError,
  feedCandidates,
  loadPublicHistory,
  loadPublicWithFallback,
} from '../../src/lib/live';
import type { HistoryEntry, NowPlaying } from '../../src/lib/types';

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
    expect(failure).toBeInstanceOf(PublicFeedTimeoutError);
    // После неудачного обхода цикл ждёт backoff, а не крутится сразу.
    feed.dispose();
    await done;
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

  it('keeps the last snapshot, reports one error and backs off after every origin fails', async () => {
    const clock = new ManualClock();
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
      setTimeout: clock.setTimeout,
      clearTimeout: clock.clearTimeout,
    });

    const done = feed.request();
    await tick();
    expect(calls).toEqual(['https://a', 'https://b']);
    expect(failures).toHaveLength(1);
    expect((failures[0] as Error).message).toBe('offline https://b');

    // Повторные polling/visibility/reload во время backoff не запускают цикл.
    feed.request();
    feed.request();
    await tick();
    expect(calls).toEqual(['https://a', 'https://b']);

    clock.advance(999);
    await tick();
    expect(calls).toEqual(['https://a', 'https://b']);
    clock.advance(1);
    await tick();
    expect(calls).toEqual(['https://a', 'https://b', 'https://a', 'https://b']);
    expect(failures).toHaveLength(2);

    feed.dispose();
    await done;
  });

  it('resets the backoff after a successful sweep', async () => {
    const clock = new ManualClock();
    const calls: string[] = [];
    const script = ['fail', 'fail', 'ok', 'fail', 'fail', 'ok'];
    let index = 0;
    const feed = new PublicFeed({
      candidates: () => ['https://a', 'https://b'],
      load: (origin) => {
        calls.push(origin);
        const step = script[index++] ?? 'ok';
        return step === 'fail'
          ? Promise.reject(new Error('offline'))
          : Promise.resolve(snapshot('ok'));
      },
      accept: () => true,
      setTimeout: clock.setTimeout,
      clearTimeout: clock.clearTimeout,
    });

    const first = feed.request();
    await tick();
    expect(calls).toEqual(['https://a', 'https://b']); // первый обход упал, backoff 1s
    clock.advance(1000);
    await tick();
    expect(calls).toEqual(['https://a', 'https://b', 'https://a']); // успех сбрасывает backoff
    await first;

    const second = feed.request();
    await tick();
    expect(calls).toEqual(['https://a', 'https://b', 'https://a', 'https://a', 'https://b']);
    // После успеха снова ждём 1s, а не 2s.
    clock.advance(999);
    await tick();
    expect(calls).toHaveLength(5);
    clock.advance(1);
    await tick();
    expect(calls).toHaveLength(6);
    await second;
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

describe('loadPublicHistory', () => {
  const entry = (title: string): HistoryEntry => ({ title } as HistoryEntry);
  const signal = () => new AbortController().signal;

  it('falls back to the next origin when history fails on the working one', async () => {
    const calls: string[] = [];
    const data = await loadPublicHistory(
      ['https://primary', 'https://reserve'],
      signal(),
      {
        load: (origin) => {
          calls.push(origin);
          return origin === 'https://primary'
            ? Promise.reject(new Error('503'))
            : Promise.resolve([entry('Reserve')]);
        },
        ...inertTimers,
      },
    );
    expect(calls).toEqual(['https://primary', 'https://reserve']);
    expect(data[0].title).toBe('Reserve');
  });

  it('times out a silent history origin and continues to the next one', async () => {
    const clock = new ManualClock();
    const calls: string[] = [];
    const done = loadPublicHistory(
      ['https://slow', 'https://fast'],
      signal(),
      {
        timeoutMs: 1000,
        load: (origin, attempt) => {
          calls.push(origin);
          return origin === 'https://slow'
            ? hanging(attempt)
            : Promise.resolve([entry('Fast')]);
        },
        setTimeout: clock.setTimeout,
        clearTimeout: clock.clearTimeout,
      },
    );
    await tick();
    expect(calls).toEqual(['https://slow']);
    clock.advance(1000);
    const data = await done;
    expect(calls).toEqual(['https://slow', 'https://fast']);
    expect(data[0].title).toBe('Fast');
  });

  it('reports the last failure when every history origin is unavailable', async () => {
    await expect(
      loadPublicHistory(['https://a', 'https://b'], signal(), {
        load: (origin) => Promise.reject(new Error(`offline ${origin}`)),
        ...inertTimers,
      }),
    ).rejects.toThrow('offline https://b');
  });

  it('aborts the current history attempt when the caller aborts', async () => {
    const abort = new AbortController();
    let aborted = false;
    const pending = loadPublicHistory(['https://slow'], abort.signal, {
      load: (_origin, attempt) => hanging(attempt, () => {
        aborted = true;
      }),
      ...inertTimers,
    });
    await tick();
    abort.abort();
    await expect(pending).rejects.toMatchObject({ name: 'AbortError' });
    expect(aborted).toBe(true);
  });
});


describe('loadPublicWithFallback', () => {
  it('tries allowed origins sequentially with a per-attempt timeout and reports the working one', async () => {
    const clock = new ManualClock();
    const calls: string[] = [];
    const used: string[] = [];
    const done = loadPublicWithFallback(
      ['https://slow.example', 'https://primary.example', 'https://reserve.example'],
      new AbortController().signal,
      {
        timeoutMs: 3500,
        load: (origin, attempt) => {
          calls.push(origin);
          if (origin === 'https://slow.example') return hanging(attempt);
          if (origin === 'https://primary.example') {
            return Promise.reject(new Error('503'));
          }
          return Promise.resolve('ok');
        },
        onOrigin: (origin) => used.push(origin),
        setTimeout: clock.setTimeout,
        clearTimeout: clock.clearTimeout,
      },
    );
    await tick();
    expect(calls).toEqual(['https://slow.example']);
    clock.advance(3500);
    const result = await done;
    expect(result).toBe('ok');
    expect(calls).toEqual([
      'https://slow.example',
      'https://primary.example',
      'https://reserve.example',
    ]);
    expect(used).toEqual(['https://reserve.example']);
  });

  it('cancels a pending attempt without trying reserves when the caller aborts', async () => {
    const abort = new AbortController();
    const calls: string[] = [];
    let aborted = false;
    const pending = loadPublicWithFallback(['https://primary.example', 'https://reserve.example'], abort.signal, {
      load: (origin, attempt) => {
        calls.push(origin);
        return origin === 'https://primary.example'
          ? hanging(attempt, () => {
              aborted = true;
            })
          : Promise.resolve('reserve');
      },
      ...inertTimers,
    });
    await tick();
    abort.abort();
    await expect(pending).rejects.toMatchObject({ name: 'AbortError' });
    expect(aborted).toBe(true);
    expect(calls).toEqual(['https://primary.example']);
  });

  it('lets the caller stop fallback on a terminal response', async () => {
    const calls: string[] = [];
    await expect(loadPublicWithFallback(['https://a.example', 'https://b.example'], new AbortController().signal, {
      load: (origin) => {
        calls.push(origin);
        return Promise.reject({ status: 404 });
      },
      shouldStop: (error) => (error as { status?: number }).status === 404,
      ...inertTimers,
    })).rejects.toMatchObject({ status: 404 });
    expect(calls).toEqual(['https://a.example']);
  });
});
