import { beforeEach, describe, expect, it } from 'vitest';
import {
  activateCreatedStationOnboarding,
  activateStationOnboarding,
  beginStationCreateAttempt,
  clearStationOnboardingState,
  completeStationOnboarding,
  consumeAccountAutoOpen,
  getAccountOnboarding,
  getStationOnboarding,
  isLatestStationCreateAttempt,
  primeAccountOnboarding,
  resumeAccountOnboarding,
  resumeStationOnboarding,
  shouldShowStationOnboarding,
  skipAccountOnboarding,
  skipStationOnboarding,
} from '../../src/lib/onboarding';

class MemoryStorage {
  private data = new Map<string, string>();
  get length() {
    return this.data.size;
  }
  key(index: number) {
    return Array.from(this.data.keys())[index] ?? null;
  }
  getItem(key: string) {
    return this.data.has(key) ? this.data.get(key) ?? null : null;
  }
  setItem(key: string, value: string) {
    this.data.set(key, String(value));
  }
  removeItem(key: string) {
    this.data.delete(key);
  }
  clear() {
    this.data.clear();
  }
  keys() {
    return Array.from(this.data.keys());
  }
}

let local: MemoryStorage;
let session: MemoryStorage;

beforeEach(() => {
  local = new MemoryStorage();
  session = new MemoryStorage();
  (globalThis as unknown as { window: unknown }).window = {
    localStorage: local,
    sessionStorage: session,
    dispatchEvent: () => true,
    addEventListener: () => undefined,
    removeEventListener: () => undefined,
  };
});

describe('onboarding UI preference store', () => {
  it('primes a new account once and does not reopen after skip or reload', () => {
    expect(primeAccountOnboarding('acc_1')).toBe(true);
    expect(getAccountOnboarding('acc_1')?.status).toBe('active');
    expect(consumeAccountAutoOpen('acc_1')).toBe(true);
    expect(consumeAccountAutoOpen('acc_1')).toBe(false);

    skipAccountOnboarding('acc_1');
    expect(getAccountOnboarding('acc_1')?.status).toBe('skipped');
    expect(primeAccountOnboarding('acc_1')).toBe(false);
    expect(consumeAccountAutoOpen('acc_1')).toBe(false);

    // Другой аккаунт в том же браузере имеет собственное состояние.
    expect(primeAccountOnboarding('acc_2')).toBe(true);
  });

  it('scopes station state by account and stable station id, not slug', () => {
    primeAccountOnboarding('acc_1');
    expect(activateCreatedStationOnboarding('acc_1', 'st_abc')).toBe(true);
    expect(shouldShowStationOnboarding('acc_1', 'st_abc')).toBe(true);
    // Вторая станция того же аккаунта не запускает повторный курс.
    expect(shouldShowStationOnboarding('acc_1', 'st_other')).toBe(false);
    expect(activateCreatedStationOnboarding('acc_1', 'st_other')).toBe(false);
    // Чужой аккаунт не видит состояние.
    expect(shouldShowStationOnboarding('acc_2', 'st_abc')).toBe(false);

    completeStationOnboarding('acc_1', 'st_abc');
    expect(getStationOnboarding('acc_1', 'st_abc')?.status).toBe('completed');
    expect(shouldShowStationOnboarding('acc_1', 'st_abc')).toBe(false);
    // Добровольный «Первый запуск» снова включает подсказку только для станции.
    expect(activateStationOnboarding('acc_1', 'st_abc')).toBe(true);
    expect(shouldShowStationOnboarding('acc_1', 'st_abc')).toBe(true);
  });

  it('skips a station without cancelling another and cleans state on delete', () => {
    primeAccountOnboarding('acc_1');
    activateStationOnboarding('acc_1', 'st_1');
    activateStationOnboarding('acc_1', 'st_2');
    skipStationOnboarding('acc_1', 'st_1');
    expect(shouldShowStationOnboarding('acc_1', 'st_1')).toBe(false);
    expect(shouldShowStationOnboarding('acc_1', 'st_2')).toBe(true);

    // Состояние другой станции и другого аккаунта переживает удаление st_1.
    activateStationOnboarding('acc_2', 'st_1');
    activateStationOnboarding('acc_2', 'st_2');
    clearStationOnboardingState('st_1');
    expect(local.keys().filter((key) => key.includes('st_1'))).toEqual([]);
    expect(getStationOnboarding('acc_1', 'st_2')?.status).toBe('active');
    expect(getStationOnboarding('acc_2', 'st_2')?.status).toBe('active');
  });


  it('does not show the guide for an assigned existing station merely because the account was primed', () => {
    expect(primeAccountOnboarding('acc_1')).toBe(true);
    expect(shouldShowStationOnboarding('acc_1', 'st_existing')).toBe(false);
    expect(getStationOnboarding('acc_1', 'st_existing')).toBeNull();
  });

  it('voluntary resume forces the guided path for skipped and completed accounts', () => {
    expect(primeAccountOnboarding('acc_1')).toBe(true);
    expect(activateCreatedStationOnboarding('acc_1', 'st_old')).toBe(true);
    completeStationOnboarding('acc_1', 'st_old');
    expect(shouldShowStationOnboarding('acc_1', 'st_old')).toBe(false);
    expect(activateCreatedStationOnboarding('acc_1', 'st_new')).toBe(false);

    expect(resumeAccountOnboarding('acc_1')).toBe(true);
    expect(getAccountOnboarding('acc_1')).toEqual({ status: 'active', resumed: true });
    expect(activateCreatedStationOnboarding('acc_1', 'st_new')).toBe(true);
    expect(shouldShowStationOnboarding('acc_1', 'st_new')).toBe(true);
    // Добровольный resume относится к одному созданию и не повторяется сам.
    expect(getAccountOnboarding('acc_1')).toEqual({ status: 'active' });
    expect(activateCreatedStationOnboarding('acc_1', 'st_third')).toBe(false);

    skipAccountOnboarding('acc_1');
    expect(resumeAccountOnboarding('acc_1')).toBe(true);
    expect(activateCreatedStationOnboarding('acc_1', 'st_skipped')).toBe(true);
    expect(shouldShowStationOnboarding('acc_1', 'st_skipped')).toBe(true);
  });

  it('voluntary station resume reopens a skipped or completed station and skip closes it again', () => {
    primeAccountOnboarding('acc_1');
    activateStationOnboarding('acc_1', 'st_1');
    completeStationOnboarding('acc_1', 'st_1');
    expect(shouldShowStationOnboarding('acc_1', 'st_1')).toBe(false);
    expect(resumeStationOnboarding('acc_1', 'st_1')).toBe(true);
    expect(shouldShowStationOnboarding('acc_1', 'st_1')).toBe(true);
    skipStationOnboarding('acc_1', 'st_1');
    expect(shouldShowStationOnboarding('acc_1', 'st_1')).toBe(false);

    activateStationOnboarding('acc_2', 'st_2');
    skipStationOnboarding('acc_2', 'st_2');
    expect(shouldShowStationOnboarding('acc_2', 'st_2')).toBe(false);
    expect(resumeStationOnboarding('acc_2', 'st_2')).toBe(true);
    expect(shouldShowStationOnboarding('acc_2', 'st_2')).toBe(true);
  });

  it('keeps only the latest station creation attempt relevant', () => {
    const first = beginStationCreateAttempt();
    const second = beginStationCreateAttempt();
    expect(isLatestStationCreateAttempt(first)).toBe(false);
    expect(isLatestStationCreateAttempt(second)).toBe(true);
  });
});
