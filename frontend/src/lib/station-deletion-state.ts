import { useSyncExternalStore } from 'react';

/**
 * Станции, удаление которых инициировано пользователем и ещё не завершено.
 *
 * Пока DELETE в полёте, backend уже остановил станцию: фоновые запросы этой
 * станции получают 404 `station_not_found`, а список станций может временно
 * её не содержать. Это состояние не даёт таким промежуточным ответам
 * перевести маршрут в терминальный экран до исхода DELETE.
 */
const deleting = new Map<string, number>();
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
