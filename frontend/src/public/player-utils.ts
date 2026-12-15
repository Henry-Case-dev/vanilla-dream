import type {
  NowStation,
  NowTrack,
  PublicOrigin,
  RadioLink,
  StationSummary,
} from '../lib/types';
import { normalizePublicOrigin, resolveOriginRole } from '../lib/origins';
import type { OriginPool } from '../lib/origins';

export type SheetSnap = 'collapsed' | 'half' | 'full';
export type SheetTab = 'links' | 'queue' | 'history' | 'about';
export type DeckDirection = 'prev' | 'next';

export interface ArtworkDescriptor {
  /** station ID + track identity + cover URL/revision + origin (via coverUrl). */
  key: string;
  src: string | null;
  alt: string;
  stationName: string;
  stationIcon: string | null;
  stationColor: string | null;
}

export function trackIdentity(track: NowTrack | null | undefined): string {
  if (!track) return 'no-track';
  return [
    track.id || '',
    track.startedAt || '',
    track.title || '',
    track.artist || '',
  ].join('|');
}

export function buildArtworkDescriptor(input: {
  station: NowStation | null;
  stationInfo: StationSummary | null;
  slug: string;
  track: NowTrack | null;
  stopped: boolean;
}): ArtworkDescriptor {
  const { station, stationInfo, slug, track, stopped } = input;
  const stationId = station?.id ?? stationInfo?.id ?? slug ?? 'unknown-station';
  const stationName = station?.name ?? stationInfo?.name ?? (slug || 'Vanilla Dream Radio');
  const stationIcon = station?.icon ?? stationInfo?.icon ?? null;
  const stationColor = station?.color ?? stationInfo?.color ?? null;
  const activeTrack = stopped ? null : track;
  const src = activeTrack?.coverUrl ?? null;
  const key = [
    stationId,
    trackIdentity(activeTrack),
    src ?? 'no-cover',
  ].join('::');
  return {
    key,
    src,
    alt: activeTrack ? `Обложка: ${activeTrack.title}` : '',
    stationName,
    stationIcon,
    stationColor,
  };
}

export interface DeckNeighbors {
  index: number;
  hiddenDirect: boolean;
  canCycle: boolean;
  /** Направление влево (свайп влево / ArrowLeft) — предыдущая станция. */
  prev: StationSummary | null;
  /** Направление вправо (свайп вправо / ArrowRight) — следующая станция. */
  next: StationSummary | null;
  /** Для двух станций ровно одна соседняя карточка без дублей по краям. */
  single: boolean;
  singleStation: StationSummary | null;
  singleSide: 'left' | 'right' | null;
  /** Видимые соседи для lite preview: максимум два, без клонов. */
  previews: Array<{ station: StationSummary; side: 'left' | 'right' }>;
}

/** Сторона единственного preview для двух станций совпадает с направлением перехода. */
export function deckPreviewSide(direction: DeckDirection): 'left' | 'right' {
  return direction === 'next' ? 'right' : 'left';
}

export function stationNeighbors(
  visible: StationSummary[],
  currentSlug: string,
): DeckNeighbors {
  const index = visible.findIndex((station) => station.slug === currentSlug);
  const hiddenDirect = Boolean(currentSlug) && index < 0;
  const empty: DeckNeighbors = {
    index,
    hiddenDirect,
    canCycle: false,
    prev: null,
    next: null,
    single: false,
    singleStation: null,
    singleSide: null,
    previews: [],
  };
  if (!currentSlug || visible.length === 0) {
    if (hiddenDirect && visible.length === 0) return empty;
    return empty;
  }
  if (hiddenDirect) {
    if (visible.length === 1) {
      const only = visible[0] ?? null;
      return {
        ...empty,
        canCycle: true,
        prev: only,
        next: only,
        single: true,
        singleStation: only,
        singleSide: 'right',
        previews: only ? [{ station: only, side: 'right' }] : [],
      };
    }
    const prev = visible[visible.length - 1] ?? null;
    const next = visible[0] ?? null;
    return {
      ...empty,
      canCycle: true,
      prev,
      next,
      previews: [
        ...(prev ? [{ station: prev, side: 'left' as const }] : []),
        ...(next ? [{ station: next, side: 'right' as const }] : []),
      ],
    };
  }
  if (visible.length === 1) {
    return empty;
  }
  if (visible.length === 2) {
    const other = visible[(index + 1) % visible.length] ?? null;
    const side: 'left' | 'right' = index === 0 ? 'right' : 'left';
    return {
      ...empty,
      canCycle: true,
      prev: other,
      next: other,
      single: true,
      singleStation: other,
      singleSide: side,
      previews: other ? [{ station: other, side }] : [],
    };
  }
  const prev = visible[(index - 1 + visible.length) % visible.length] ?? null;
  const next = visible[(index + 1) % visible.length] ?? null;
  return {
    ...empty,
    canCycle: true,
    prev,
    next,
    previews: [
      ...(prev ? [{ station: prev, side: 'left' as const }] : []),
      ...(next ? [{ station: next, side: 'right' as const }] : []),
    ],
  };
}

export interface SheetLinkGroup {
  origin: PublicOrigin | null;
  role: 'primary' | 'reserve' | 'station';
  label: string;
  links: RadioLink[];
  connected: boolean;
}

function canonicalLinksForOrigin(origin: string, slug: string): RadioLink[] {
  const prefix = `/${encodeURIComponent(slug)}`;
  return [
    {
      key: 'mp3',
      label: 'Прямой MP3',
      url: `${origin}${prefix}/radio.mp3`,
      description: 'Поток для интернет-радиоплееров и приложений.',
      primary: true,
    },
    {
      key: 'm3u',
      label: 'M3U-плейлист',
      url: `${origin}${prefix}/radio.m3u`,
      description: 'Плейлист для VLC и мобильных плееров.',
      primary: false,
    },
    {
      key: 'pls',
      label: 'PLS-плейлист',
      url: `${origin}${prefix}/radio.pls`,
      description: 'Плейлист для совместимых плееров.',
      primary: false,
    },
    {
      key: 'player',
      label: 'Веб-плеер',
      url: `${origin}${prefix}/`,
      description: 'Ссылка на эту страницу плеера.',
      primary: false,
    },
  ];
}

export interface ActiveOriginState {
  metadataOrigin?: string;
  audioOrigin?: string;
}

/**
 * Группы ссылок текущей станции: primary всегда первым, reserve — отдельно.
 * Роль домена берётся только из серверных ролей; отметка текущего соединения —
 * только для фактического origin метаданных или подтверждённого аудиопотока.
 */
export function publicSheetLinkGroups(
  station: NowStation | null,
  slug: string,
  active: ActiveOriginState = {},
  originPool?: OriginPool,
): SheetLinkGroup[] {
  if (!station || !slug) return [];
  const selfOrigin = typeof window !== 'undefined' ? window.location.origin : '';
  const connectedOrigins = new Set(
    [active.metadataOrigin, active.audioOrigin]
      .map((origin) => normalizePublicOrigin(origin))
      .filter((origin): origin is string => Boolean(origin)),
  );
  const origins = [...station.publicOrigins]
    .map((origin) => ({
      origin,
      role: resolveOriginRole(origin.origin, station, originPool)
        ?? (origin.primary ? 'primary' : 'reserve'),
    }))
    .sort((a, b) => Number(b.role === 'primary') - Number(a.role === 'primary'));
  if (origins.length > 0) {
    return origins.map(({ origin, role }) => {
      const links = canonicalLinksForOrigin(origin.origin, slug);
      if (role === 'primary') {
        // Для основного адреса приоритет у явного MP3, остальные идут следом.
        links.sort((a, b) => Number(b.key === 'mp3') - Number(a.key === 'mp3'));
      }
      return {
        origin,
        role,
        label: origin.label || origin.origin,
        links,
        connected: connectedOrigins.has(origin.origin),
      };
    });
  }
  let origin = '';
  try {
    const base = station.baseUrl || station.streamUrl || selfOrigin;
    origin = base ? new URL(base, selfOrigin || undefined).origin : '';
  } catch {
    origin = selfOrigin;
  }
  if (!origin) return [];
  return [
    {
      origin: null,
      role: 'station',
      label: origin,
      links: canonicalLinksForOrigin(origin, slug),
      connected: false,
    },
  ];
}

export function formatOriginHost(origin: string): string {
  try {
    return new URL(origin).host;
  } catch {
    return origin;
  }
}
