import { formatBytes } from './format';
import type { DiskSpaceStatus } from './types';

export type DiskSpaceSegmentKey = 'used' | 'available' | 'reserve' | 'reserved';

export interface DiskSpaceSegment {
  key: DiskSpaceSegmentKey;
  bytes: number;
  percent: number;
}

const GIB = 1024 ** 3;

function clamp(value: number, min: number, max: number): number {
  if (!Number.isFinite(value)) return min;
  return Math.min(max, Math.max(min, value));
}

export function diskSpaceSegments(status: DiskSpaceStatus | null | undefined): DiskSpaceSegment[] {
  if (!status) return [];
  const total = Math.max(0, status.totalBytes);
  if (total <= 0) return [];
  const used = clamp(status.usedBytes, 0, total);
  let remaining = Math.max(0, total - used);
  const reserve = Math.min(clamp(status.systemReserveBytes, 0, remaining), remaining);
  remaining -= reserve;
  const reserved = Math.min(clamp(status.reservedBytes, 0, remaining), remaining);
  remaining -= reserved;
  const available = Math.min(clamp(status.availableBytes, 0, remaining), remaining);
  const segments: DiskSpaceSegment[] = [
    { key: 'used', bytes: used, percent: (used / total) * 100 },
    { key: 'available', bytes: available, percent: (available / total) * 100 },
    { key: 'reserve', bytes: reserve, percent: (reserve / total) * 100 },
  ];
  if (reserved > 0) {
    segments.push({ key: 'reserved', bytes: reserved, percent: (reserved / total) * 100 });
  }
  return segments;
}

export interface DiskSpaceWarning {
  selectedBytes: number;
  availableBytes: number;
}

export function diskSpaceWarning(
  status: DiskSpaceStatus | null | undefined,
  selectedBytes: number,
): DiskSpaceWarning | null {
  if (!status || !Number.isFinite(selectedBytes) || selectedBytes <= 0) return null;
  if (selectedBytes <= status.availableBytes) return null;
  return { selectedBytes, availableBytes: status.availableBytes };
}

export function diskSpaceWarningText(warning: DiskSpaceWarning): string {
  return `Выбрано ${formatBytes(warning.selectedBytes)} · доступно для загрузки ${formatBytes(warning.availableBytes)}. Сервер проверит место при загрузке.`;
}

export function diskSpaceAriaLabel(status: DiskSpaceStatus): string {
  return [
    `Всего ${formatBytes(status.totalBytes)}`,
    `занято ${formatBytes(status.usedBytes)}`,
    `доступно для загрузки ${formatBytes(status.availableBytes)}`,
    `системный резерв ${formatBytes(status.systemReserveBytes)}`,
    status.reservedBytes > 0 ? `резервируется операциями ${formatBytes(status.reservedBytes)}` : null,
  ]
    .filter(Boolean)
    .join(', ');
}

/** Convert GiB input from the owner form into integer bytes. */
export function gibToBytes(value: number): number {
  if (!Number.isFinite(value) || value < 0) return NaN;
  return Math.round(value * GIB);
}

/** Convert persisted bytes into a compact GiB value for the owner form. */
export function bytesToGib(bytes: number): number {
  if (!Number.isFinite(bytes) || bytes < 0) return 0;
  return Math.round((bytes / GIB) * 100) / 100;
}
