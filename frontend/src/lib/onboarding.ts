import { useEffect, useState } from 'react';

/**
 * UI-предпочтение первого эфира (onboarding). Не является источником прав или
 * состояния эфира: фактические этапы и доступность пересчитываются по backend.
 *
 * Хранение только в браузере (localStorage), поэтому между устройствами
 * предпочтение не синхронизируется. Ключи разделены по аккаунту и устойчивому
 * station_id: переименование slug сохраняет состояние, удаление станции его
 * очищает. До создания станции состояние относится только к аккаунту.
 */
export type OnboardingStatus = 'active' | 'skipped' | 'completed';

export interface OnboardingRecord {
  status: OnboardingStatus;
  /** Явное добровольное возобновление guided-пути после skip/completed. */
  resumed?: boolean;
}

const PREFIX = 'vd.onboarding.v1';
export const ONBOARDING_CHANGED_EVENT = 'vd:onboarding-changed';

function readStorage(): Storage | null {
  try {
    return window.localStorage;
  } catch {
    return null;
  }
}

function readSession(): Storage | null {
  try {
    return window.sessionStorage;
  } catch {
    return null;
  }
}

function accountKey(accountId: string): string {
  return `${PREFIX}:account:${encodeURIComponent(accountId)}`;
}

function stationKey(accountId: string, stationId: string): string {
  return `${PREFIX}:station:${encodeURIComponent(accountId)}:${encodeURIComponent(stationId)}`;
}

function autoOpenKey(accountId: string): string {
  return `${PREFIX}:autoopen:${encodeURIComponent(accountId)}`;
}

function emitChange(): void {
  if (typeof window === 'undefined') return;
  window.dispatchEvent(new Event(ONBOARDING_CHANGED_EVENT));
}

function parseRecord(raw: string | null): OnboardingRecord | null {
  if (!raw) return null;
  try {
    const parsed = JSON.parse(raw) as { status?: unknown; resumed?: unknown };
    if (parsed?.status === 'active' || parsed?.status === 'skipped' || parsed?.status === 'completed') {
      return {
        status: parsed.status,
        ...(parsed.status === 'active' && parsed.resumed === true ? { resumed: true } : {}),
      };
    }
  } catch {
    /* повреждённое значение игнорируем */
  }
  return null;
}

function writeRecord(key: string, status: OnboardingStatus, resumed = false): void {
  const storage = readStorage();
  if (!storage) return;
  try {
    storage.setItem(
      key,
      JSON.stringify(status === 'active' && resumed ? { status, resumed: true } : { status }),
    );
  } catch {
    /* приватный режим или переполнение */
  }
  emitChange();
}

export function getAccountOnboarding(accountId: string | null | undefined): OnboardingRecord | null {
  if (!accountId) return null;
  const storage = readStorage();
  if (!storage) return null;
  try {
    return parseRecord(storage.getItem(accountKey(accountId)));
  } catch {
    return null;
  }
}

export function getStationOnboarding(
  accountId: string | null | undefined,
  stationId: string | null | undefined,
): OnboardingRecord | null {
  if (!accountId || !stationId) return null;
  const storage = readStorage();
  if (!storage) return null;
  try {
    return parseRecord(storage.getItem(stationKey(accountId, stationId)));
  } catch {
    return null;
  }
}

function stationKeysForAccount(accountId: string): string[] {
  const storage = readStorage();
  if (!storage) return [];
  const encodedPrefix = `${PREFIX}:station:${encodeURIComponent(accountId)}:`;
  const keys: string[] = [];
  try {
    for (let index = 0; index < storage.length; index += 1) {
      const key = storage.key(index);
      if (key && key.startsWith(encodedPrefix)) keys.push(key);
    }
  } catch {
    return [];
  }
  return keys;
}

/** Есть ли у аккаунта уже начатый/завершённый путь по какой-либо станции. */
export function hasStationOnboardingRecords(accountId: string | null | undefined): boolean {
  if (!accountId) return false;
  const storage = readStorage();
  if (!storage) return false;
  return stationKeysForAccount(accountId).some((key) => {
    try {
      return parseRecord(storage.getItem(key)) !== null;
    } catch {
      return false;
    }
  });
}

/** Запустить onboarding для нового аккаунта/входа без станций. */
export function primeAccountOnboarding(accountId: string | null | undefined): boolean {
  if (!accountId) return false;
  const account = getAccountOnboarding(accountId);
  if (account?.status === 'skipped' || account?.status === 'completed') return false;
  if (!account || account.status !== 'active') {
    writeRecord(accountKey(accountId), 'active');
  }
  const session = readSession();
  if (session) {
    try {
      session.setItem(autoOpenKey(accountId), '1');
    } catch {
      /* приватный режим */
    }
  }
  emitChange();
  return true;
}

/**
 * Явное добровольное возобновление шага создания после skip/completed.
 * Состояние сохраняется за аккаунтом и разрешает активировать новую станцию
 * даже при наличии старых записей; закрытие подсказки снова пишет skipped.
 */
export function resumeAccountOnboarding(accountId: string | null | undefined): boolean {
  if (!accountId) return false;
  writeRecord(accountKey(accountId), 'active', true);
  return true;
}

/** Однократное автоматическое открытие диалога создания для входа/приглашения. */
export function consumeAccountAutoOpen(accountId: string | null | undefined): boolean {
  if (!accountId) return false;
  const account = getAccountOnboarding(accountId);
  if (account?.status === 'skipped' || account?.status === 'completed') return false;
  const session = readSession();
  if (!session) return false;
  try {
    if (session.getItem(autoOpenKey(accountId)) !== '1') return false;
    session.removeItem(autoOpenKey(accountId));
    return true;
  } catch {
    return false;
  }
}

export function clearAccountAutoOpen(accountId: string | null | undefined): void {
  if (!accountId) return;
  const session = readSession();
  if (!session) return;
  try {
    session.removeItem(autoOpenKey(accountId));
  } catch {
    /* приватный режим */
  }
}

export function skipAccountOnboarding(accountId: string | null | undefined): void {
  if (!accountId) return;
  clearAccountAutoOpen(accountId);
  writeRecord(accountKey(accountId), 'skipped');
}

export function activateStationOnboarding(
  accountId: string | null | undefined,
  stationId: string | null | undefined,
): boolean {
  if (!accountId || !stationId) return false;
  writeRecord(stationKey(accountId, stationId), 'active');
  return true;
}

export function skipStationOnboarding(
  accountId: string | null | undefined,
  stationId: string | null | undefined,
): void {
  if (!accountId || !stationId) return;
  writeRecord(stationKey(accountId, stationId), 'skipped');
  // Аккаунт уже выходил из сопровождаемого пути: новую станцию не превращаем
  // в повторный курс автоматически.
  const account = getAccountOnboarding(accountId);
  if (!account || account.status === 'active') {
    writeRecord(accountKey(accountId), 'skipped');
  }
}

export function completeStationOnboarding(
  accountId: string | null | undefined,
  stationId: string | null | undefined,
): void {
  if (!accountId || !stationId) return;
  writeRecord(stationKey(accountId, stationId), 'completed');
  writeRecord(accountKey(accountId), 'completed');
}

/**
 * Показывать ли сопровождающий блок для конкретной станции. Блок появляется
 * только у станции, явно активированной guided-созданием или добровольным
 * «Первый запуск». Аккаунт-prime сам по себе не навязывает курс существующим
 * назначенным станциям.
 */
export function shouldShowStationOnboarding(
  accountId: string | null | undefined,
  stationId: string | null | undefined,
): boolean {
  if (!accountId || !stationId) return false;
  return getStationOnboarding(accountId, stationId)?.status === 'active';
}

/**
 * Явно возобновить сопровождающий блок для уже существующей станции
 * (добровольный «Первый запуск» в пустой медиатеке).
 */
export function resumeStationOnboarding(
  accountId: string | null | undefined,
  stationId: string | null | undefined,
): boolean {
  return activateStationOnboarding(accountId, stationId);
}

/**
 * Активировать onboarding созданной станции для нового аккаунта, который ещё
 * не проходил путь, либо после явного добровольного возобновления. Обычное
 * создание следующей станции (в т.ч. опытным админом/владельцем) курс не
 * запускает повторно.
 */
export function activateCreatedStationOnboarding(
  accountId: string | null | undefined,
  stationId: string | null | undefined,
): boolean {
  if (!accountId || !stationId) return false;
  const account = getAccountOnboarding(accountId);
  if (account?.status !== 'active') return false;
  if (!account.resumed && hasStationOnboardingRecords(accountId)) return false;
  const activated = activateStationOnboarding(accountId, stationId);
  if (activated && account.resumed) {
    // Добровольный запуск относится к конкретному созданию, не к следующим станциям.
    writeRecord(accountKey(accountId), 'active');
  }
  return activated;
}

/** Удаление станции очищает её scoped-состояние для всех аккаунтов браузера. */
export function clearStationOnboardingState(stationId: string | null | undefined): void {
  if (!stationId) return;
  const storage = readStorage();
  if (!storage) return;
  const encoded = encodeURIComponent(stationId);
  const prefix = `${PREFIX}:station:`;
  const remove: string[] = [];
  try {
    for (let index = 0; index < storage.length; index += 1) {
      const key = storage.key(index);
      if (!key || !key.startsWith(prefix)) continue;
      const rest = key.slice(prefix.length);
      const separator = rest.indexOf(':');
      if (separator < 0) continue;
      if (rest.slice(separator + 1) === encoded) remove.push(key);
    }
    remove.forEach((key) => storage.removeItem(key));
  } catch {
    /* приватный режим */
  }
  if (remove.length > 0) emitChange();
}

/** Очистить локальные UI-предпочтения при выходе (не трогаем саму сессию). */
export function clearOnboardingSessionAutoOpen(accountId: string | null | undefined): void {
  clearAccountAutoOpen(accountId);
}

/** Перерисовка при изменении предпочтений в этой или соседней вкладке. */
export function useOnboardingRevision(): number {
  const [revision, setRevision] = useState(0);
  useEffect(() => {
    const bump = () => setRevision((value) => value + 1);
    window.addEventListener(ONBOARDING_CHANGED_EVENT, bump);
    window.addEventListener('storage', bump);
    return () => {
      window.removeEventListener(ONBOARDING_CHANGED_EVENT, bump);
      window.removeEventListener('storage', bump);
    };
  }, []);
  return revision;
}

let latestCreateAttempt = 0;

export function beginStationCreateAttempt(): number {
  latestCreateAttempt += 1;
  return latestCreateAttempt;
}

export function isLatestStationCreateAttempt(attempt: number): boolean {
  return attempt === latestCreateAttempt;
}
