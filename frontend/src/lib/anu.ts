import type {
  AnuAvailability,
  AnuKeyStatus,
  PlatformAnuStatus,
  RandomnessQuota,
  RandomnessSource,
  StationAnuStatus,
} from './types';

export type AnuTone = 'is-live' | 'is-pending' | 'is-warning' | 'is-error' | 'is-idle';

export type AnuStatusLike = Pick<
  StationAnuStatus | PlatformAnuStatus,
  'availability' | 'configured' | 'lastUsedSource' | 'lastUsedSourceLabel' | 'sources'
>;

export const ANU_SOURCE_LABELS: Record<RandomnessSource, string> = {
  anu: 'ANU',
  lfdr: 'LfDR',
  local: 'SystemRandom',
};

export function anuKeyStatusPresentation(keyStatus: AnuKeyStatus): {
  label: string;
  tone: AnuTone;
} {
  switch (keyStatus) {
    case 'connected':
      return { label: 'Подключён', tone: 'is-live' };
    case 'key_rejected':
      return { label: 'Ключ отклонён', tone: 'is-error' };
    case 'not_configured':
      return { label: 'Не подключён', tone: 'is-idle' };
    case 'unknown':
    default:
      return { label: 'Не проверено', tone: 'is-pending' };
  }
}

export function anuAvailabilityPresentation(availability: AnuAvailability): {
  label: string;
  tone: AnuTone;
} {
  switch (availability) {
    case 'active_connected':
      return { label: 'Доступен', tone: 'is-live' };
    case 'quota_exhausted':
      return { label: 'Квота исчерпана', tone: 'is-warning' };
    case 'rate_limited':
      return { label: 'Временное ограничение запроса', tone: 'is-warning' };
    case 'temporarily_unavailable':
      return { label: 'Временно недоступен', tone: 'is-warning' };
    case 'key_rejected':
      return { label: 'Недоступен', tone: 'is-error' };
    case 'not_configured':
      return { label: 'Недоступен', tone: 'is-idle' };
    case 'unknown':
    default:
      return { label: 'Не проверено', tone: 'is-pending' };
  }
}

export function anuAvailabilityReason(availability: AnuAvailability): string | null {
  switch (availability) {
    case 'quota_exhausted':
      return 'Месячная квота ANU исчерпана. Запросы возобновятся после сброса квоты.';
    case 'rate_limited':
      return 'ANU временно ограничивает частоту запросов. Ключ и сохранённые настройки не изменены.';
    case 'temporarily_unavailable':
      return 'ANU временно недоступен. Используются резервные источники.';
    case 'key_rejected':
      return 'ANU отклонил ключ. Проверьте API-ключ и повторите.';
    default:
      return null;
  }
}

export function anuSourceLabel(source: RandomnessSource | null | undefined, label?: string | null): string {
  if (!source) return '—';
  const known = ANU_SOURCE_LABELS[source];
  if (known) return known;
  return label?.trim() || '—';
}

export function anuCurrentSource(anu: AnuStatusLike): RandomnessSource | null {
  if (!anu) return null;
  const availability = anu.availability ?? 'unknown';
  if (availability === 'active_connected') return 'anu';
  const sources = anu.sources;
  const lfdr = sources?.lfdr;
  const lfdrAvailable = Boolean(
    lfdr &&
      lfdr.configured !== false &&
      (lfdr.availability === 'active_connected' ||
        lfdr.availability === 'available' ||
        (lfdr.availability == null && lfdr.state === 'connected')),
  );
  if (lfdrAvailable) return 'lfdr';
  const local = sources?.local;
  if (local) {
    const localAvailable =
      local.configured !== false &&
      (local.availability == null ||
        local.availability === 'available' ||
        local.state === 'available');
    if (localAvailable) return 'local';
    return null;
  }
  // The built-in SystemRandom fallback is always available once ANU is
  // effectively unavailable; without source data or a known state stay
  // conservative instead of claiming a source.
  if (availability !== 'unknown') return 'local';
  return null;
}

export function formatQuotaReset(quota: RandomnessQuota | null | undefined): string | null {
  if (!quota?.resetAt) return null;
  const date = new Date(quota.resetAt);
  if (Number.isNaN(date.getTime())) return null;
  try {
    const parts = new Intl.DateTimeFormat('ru-RU', {
      day: 'numeric',
      month: 'long',
      year: 'numeric',
      timeZone: quota.periodTimezone || 'UTC',
    }).formatToParts(date);
    const day = parts.find((part) => part.type === 'day')?.value;
    const month = parts.find((part) => part.type === 'month')?.value;
    const year = parts.find((part) => part.type === 'year')?.value;
    if (!day || !month || !year) return null;
    return `Сброс квоты: ${day} ${month} ${year}`;
  } catch {
    return null;
  }
}

export function quotaMeterModel(quota: RandomnessQuota | null | undefined): {
  used: number;
  limit: number;
  text: string;
  percent: number;
  full: boolean;
  resetLabel: string | null;
} | null {
  if (!quota) return null;
  const limit = Number.isFinite(quota.limit) ? Math.max(0, quota.limit) : 0;
  const used = Number.isFinite(quota.used) ? Math.max(0, quota.used) : 0;
  const ratio = limit > 0 ? used / limit : 0;
  const percent = Math.min(100, Math.max(0, Math.round(ratio * 100)));
  return {
    used,
    limit,
    text: `${used}/${limit}`,
    percent,
    full: limit > 0 && used >= limit,
    resetLabel: formatQuotaReset(quota),
  };
}
