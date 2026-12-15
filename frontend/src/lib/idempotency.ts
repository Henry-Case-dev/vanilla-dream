/**
 * Стабильный ключ идемпотентности операции создания станции.
 *
 * Один ключ живёт для одного существенного черновика/операции; при системном
 * повторе с тем же телом запроса он сохраняется, а при изменении черновика
 * или открытии новой формы генерируется новый.
 */

export function createIdempotencyKey(): string {
  const cryptoApi = (globalThis as { crypto?: Crypto }).crypto;
  if (cryptoApi && typeof cryptoApi.randomUUID === 'function') {
    try {
      return cryptoApi.randomUUID();
    } catch {
      /* переходим к fallback */
    }
  }
  const bytes = new Uint8Array(16);
  if (cryptoApi && typeof cryptoApi.getRandomValues === 'function') {
    try {
      cryptoApi.getRandomValues(bytes);
    } catch {
      /* fallback ниже */
    }
  }
  for (let index = 0; index < bytes.length; index += 1) {
    if (bytes[index] === 0) {
      bytes[index] = Math.floor(Math.random() * 256);
    }
  }
  bytes[6] = ((bytes[6] ?? 0) & 0x0f) | 0x40;
  bytes[8] = ((bytes[8] ?? 0) & 0x3f) | 0x80;
  const hex = Array.from(bytes, (byte) => byte.toString(16).padStart(2, '0')).join('');
  return `${hex.slice(0, 8)}-${hex.slice(8, 12)}-${hex.slice(12, 16)}-${hex.slice(16, 20)}-${hex.slice(20)}`;
}

export interface StationDraftFingerprintInput {
  name: string;
  slug: string;
  description: string;
  genre?: string;
  icon?: string | null;
  color?: string | null;
}

/** Существенное содержимое запроса создания: изменение любого поля = новый ключ. */
export function createStationDraftFingerprint(input: StationDraftFingerprintInput): string {
  return JSON.stringify([
    input.name.trim(),
    input.slug.trim(),
    input.description.trim(),
    (input.genre ?? '').trim(),
    input.icon ?? '',
    input.color ?? '',
  ]);
}
