import { describe, expect, it } from 'vitest';
import {
  PayloadError,
  normalizeDiskSpaceStatus,
  normalizePlatformDiskSettings,
} from '../../src/lib/api';
import {
  bytesToGib,
  diskSpaceAriaLabel,
  diskSpaceSegments,
  diskSpaceWarning,
  diskSpaceWarningText,
  gibToBytes,
} from '../../src/lib/disk-space';
import { buildUploadError } from '../../src/lib/upload';
import type { DiskSpaceStatus } from '../../src/lib/types';

const status: DiskSpaceStatus = {
  totalBytes: 1000,
  usedBytes: 400,
  freeBytes: 600,
  reservedBytes: 100,
  systemReserveBytes: 200,
  availableBytes: 300,
};

describe('disk space segments and warning', () => {
  it('builds used, available, protected reserve and reserved segments matching the total', () => {
    const segments = diskSpaceSegments(status);
    expect(segments.map((item) => item.key)).toEqual(['used', 'available', 'reserve', 'reserved']);
    expect(segments.map((item) => item.percent)).toEqual([40, 30, 20, 10]);
    expect(segments.reduce((sum, item) => sum + item.percent, 0)).toBeCloseTo(100, 6);
    expect(segments.find((item) => item.key === 'used')?.bytes).toBe(400);
    // No reserved segment when nothing is claimed by running operations.
    expect(
      diskSpaceSegments({ ...status, reservedBytes: 0, availableBytes: 400 }).map((item) => item.key),
    ).toEqual(['used', 'available', 'reserve']);
    expect(diskSpaceSegments({ ...status, totalBytes: 0 })).toEqual([]);
  });

  it('warns only when selected files exceed the available upload volume', () => {
    expect(diskSpaceWarning(status, 300)).toBeNull();
    expect(diskSpaceWarning(status, 0)).toBeNull();
    expect(diskSpaceWarning(null, 400)).toBeNull();
    const warning = diskSpaceWarning(status, 301);
    expect(warning).toEqual({ selectedBytes: 301, availableBytes: 300 });
    expect(diskSpaceWarningText(warning!)).toContain('Выбрано 301 Б');
    expect(diskSpaceWarningText(warning!)).toContain('доступно для загрузки 300 Б');
    expect(diskSpaceWarningText(warning!)).toContain('Сервер проверит место при загрузке');
  });

  it('describes all aggregate facts in the progress bar aria label', () => {
    const label = diskSpaceAriaLabel(status);
    expect(label).toContain('Всего 1000 Б');
    expect(label).toContain('занято 400 Б');
    expect(label).toContain('доступно для загрузки 300 Б');
    expect(label).toContain('системный резерв 200 Б');
    expect(label).toContain('резервируется операциями 100 Б');
  });

  it('converts GiB form values to exact bytes without artificial limits', () => {
    expect(gibToBytes(3)).toBe(3 * 1024 ** 3);
    expect(gibToBytes(0)).toBe(0);
    expect(gibToBytes(1.5)).toBe(Math.round(1.5 * 1024 ** 3));
    expect(bytesToGib(3 * 1024 ** 3)).toBe(3);
    expect(bytesToGib(512 * 1024 ** 2)).toBe(0.5);
    expect(Number.isNaN(gibToBytes(-1))).toBe(true);
    expect(Number.isNaN(gibToBytes(Number.NaN))).toBe(true);
  });
});

describe('disk payload normalization', () => {
  it('normalizes disk status and rejects incomplete or unavailable payloads', () => {
    const parsed = normalizeDiskSpaceStatus({
      ok: true,
      available: true,
      total_bytes: 1000,
      used_bytes: 400,
      free_bytes: 600,
      reserved_bytes: 100,
      system_reserve_bytes: 200,
      available_bytes: 300,
    });
    expect(parsed).toEqual(status);
    expect(() => normalizeDiskSpaceStatus({ available: false })).toThrow(PayloadError);
    expect(() => normalizeDiskSpaceStatus({ free_bytes: 10 })).toThrow(PayloadError);
  });

  it('normalizes owner reserve settings and resource disk fields', () => {
    const settings = normalizePlatformDiskSettings({
      ok: true,
      reserve_bytes: 321,
      system_reserve_bytes: 321,
      default_reserve_bytes: 999,
      persisted: true,
      disk: {
        total_bytes: 1000,
        free_bytes: 600,
        used_bytes: 400,
        reserved_bytes: 100,
        available_bytes: 300,
        system_reserve_bytes: 321,
      },
    });
    expect(settings.reserveBytes).toBe(321);
    expect(settings.defaultReserveBytes).toBe(999);
    expect(settings.persisted).toBe(true);
    expect(settings.disk.reservedBytes).toBe(100);
    expect(settings.disk.availableBytes).toBe(300);
    expect(settings.disk.systemReserveBytes).toBe(321);
    expect(() => normalizePlatformDiskSettings({ persisted: true })).toThrow(PayloadError);
  });
});

describe('upload error parsing', () => {
  it('keeps structured space detail and adds the concrete available volume', () => {
    const error = buildUploadError(
      507,
      JSON.stringify({
        detail: {
          code: 'not_enough_space',
          message: 'Недостаточно свободного места на диске для загрузки файла.',
          available_bytes: 2048,
          requested_bytes: 4096,
          floor_bytes: 1024,
          free_bytes: 3072,
          reserved_bytes: 0,
        },
      }),
    );
    expect(error.status).toBe(507);
    expect(error.code).toBe('not_enough_space');
    expect(error.detail?.available_bytes).toBe(2048);
    expect(error.detail?.requested_bytes).toBe(4096);
    expect(error.message).toContain('Доступно для загрузки: 2,00 КБ');
  });

  it('does not duplicate an already concrete server message and keeps API error codes', () => {
    const message = 'Недостаточно свободного места на диске. Доступно для загрузки: 1,00 ГБ.';
    const error = buildUploadError(
      507,
      JSON.stringify({
        detail: { code: 'insufficient_space', message, available_bytes: 1024 ** 3 },
      }),
    );
    expect(error.message).toBe(message);
    expect(error.code).toBe('insufficient_space');
    expect(error.detail?.available_bytes).toBe(1024 ** 3);
    const fallback = buildUploadError(507, JSON.stringify({ detail: { code: 'not_enough_space', message: '' } }));
    expect(fallback.message).toBe('Недостаточно свободного места на сервере');
  });
});
