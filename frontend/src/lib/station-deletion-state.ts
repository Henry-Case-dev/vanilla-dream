import { useSyncExternalStore } from 'react';

/**
 * Станции, удаление которых инициировано пользователем и ещё не завершено.
 *
 * Пока DELETE в полёте, backend уже остановил станцию: фоновые запросы этой
 * станции получают 404 `station_not_found`, а список станций может временно
 * её не содержать. Это состояние не даёт таким промежуточным ответам
 * перевести маршрут в терминальный экран до исхода DELETE.
 *
 * Кроме счётчика активных DELETE храним «закреплённый» контекст открытого
 * диалога удаления (slug/stationId/name/фаза/ошибка). После ошибки очистки
 * backend оставляет tombstone (`deleting=1`) и исключает станцию из списка,
 * хотя preview и повторный DELETE по slug ещё доступны. Пока диалог открыт,
 * pin удерживает SettingsPage и сам диалог смонтированными, чтобы пользователь
 * видел ошибку/подсказку/повтор и мог корректно завершить или закрыть сценарий.
 */
export type StationDeletionPhase = 'open' | 'deleting' | 'error';

export interface StationDeletionPin {
  slug: string;
  stationId: string | null;
  name: string | null;
  phase: StationDeletionPhase;
  error: string | null;
}

interface StationDeletionPinInput {
  slug: string;
  stationId?: string | null;
  name?: string | null;
}

interface PinEntry extends StationDeletionPin {
  count: number;
}

const deleting = new Map<string, number>();
const pins = new Map<string, PinEntry>();
const listeners = new Set<() => void>();

function notify(): void {
  for (const listener of listeners) listener();
}

export function isStationDeleting(slug: string | null | undefined): boolean {
  return Boolean(slug && (deleting.get(slug) ?? 0) > 0);
}

export function beginStationDeleting(slug: string): void {
  if (!slug) return;
  const count = deleting.get(slug) ?? 0;
  deleting.set(slug, count + 1);
  if (count === 0) notify();
}

export function endStationDeleting(slug: string): void {
  if (!slug) return;
  const count = deleting.get(slug) ?? 0;
  if (count <= 0) return;
  if (count <= 1) {
    deleting.delete(slug);
    notify();
    return;
  }
  deleting.set(slug, count - 1);
}

/** Станция защищена от терминального 404, пока DELETE в полёте или открыт диалог. */
export function isStationDeletionPinned(slug: string | null | undefined): boolean {
  return Boolean(slug && (isStationDeleting(slug) || pins.has(slug)));
}

/**
 * Закрепить контекст удаляемой станции на время открытого диалога.
 * Возвращает идемпотентную функцию освобождения.
 */
export function pinStationDeletion(input: StationDeletionPinInput): () => void {
  const { slug } = input;
  if (!slug) return () => undefined;
  const existing = pins.get(slug);
  if (existing) {
    existing.count += 1;
    if (input.stationId) existing.stationId = input.stationId;
    if (input.name) existing.name = input.name;
  } else {
    pins.set(slug, {
      slug,
      stationId: input.stationId ?? null,
      name: input.name ?? null,
      phase: 'open',
      error: null,
      count: 1,
    });
    notify();
  }
  let released = false;
  return () => {
    if (released) return;
    released = true;
    const entry = pins.get(slug);
    if (!entry) return;
    if (entry.count <= 1) {
      pins.delete(slug);
      notify();
      return;
    }
    entry.count -= 1;
  };
}

export function updateStationDeletionPin(
  slug: string,
  patch: Partial<Omit<StationDeletionPin, 'slug'>>,
): void {
  if (!slug) return;
  const entry = pins.get(slug);
  if (!entry) return;
  if (patch.stationId !== undefined && patch.stationId !== null) entry.stationId = patch.stationId;
  if (patch.name !== undefined && patch.name !== null) entry.name = patch.name;
  if (patch.phase !== undefined) entry.phase = patch.phase;
  if ('error' in patch) entry.error = patch.error ?? null;
}

export function getStationDeletionPin(slug: string | null | undefined): StationDeletionPin | null {
  if (!slug) return null;
  const entry = pins.get(slug);
  if (!entry) return null;
  return {
    slug: entry.slug,
    stationId: entry.stationId,
    name: entry.name,
    phase: entry.phase,
    error: entry.error,
  };
}

export function subscribeStationDeleting(listener: () => void): () => void {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}

export function useStationDeleting(slug: string | null | undefined): boolean {
  return useSyncExternalStore(
    subscribeStationDeleting,
    () => isStationDeleting(slug),
    () => false,
  );
}

export function useStationDeletionPinned(slug: string | null | undefined): boolean {
  return useSyncExternalStore(
    subscribeStationDeleting,
    () => isStationDeletionPinned(slug),
    () => false,
  );
}
