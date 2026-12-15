import { useSyncExternalStore } from 'react';
import type { OriginRoles } from './types';

/**
 * Общеплатформенный пул разрешённых публичных origins.
 *
 * Источник значений — только ответы сервера: `/origins.json`, каталог/детали
 * станций, now-playing, platform domains и ссылки/приглашения. Пользовательский
 * ввод и произвольные URL никогда не попадают в пул. Роль primary приходит
 * явно из DTO; порядок списка, текущий Host или доступность адреса её не
 * определяют.
 */

export const ORIGIN_BOOTSTRAP_PATH = '/origins.json';
export const ORIGIN_BOOTSTRAP_TIMEOUT_MS = 3500;
export const ORIGIN_POOL_CACHE_KEY = 'vd.public-origin-pool.v1';

export interface OriginPool {
  /** Валидированные разрешённые origins; primary первым, если роль известна. */
  origins: string[];
  primary: string | null;
  reserve: string[];
}

const EMPTY_POOL: OriginPool = { origins: [], primary: null, reserve: [] };
const LOCAL_HTTP_HOSTS = new Set(['127.0.0.1', 'localhost', '[::1]', '::1']);

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

/** Канонический origin, разрешённый как публичный (HTTPS) или локальный HTTP. */
export function normalizePublicOrigin(value: unknown): string | null {
  if (typeof value !== 'string') return null;
  const text = value.trim();
  if (!text || text !== value) return null;
  let parsed: URL;
  try {
    parsed = new URL(text);
  } catch {
    return null;
  }
  if (parsed.username || parsed.password || parsed.search || parsed.hash) return null;
  if (parsed.pathname !== '/' || parsed.origin !== text) return null;
  const localHttp =
    parsed.protocol === 'http:' && LOCAL_HTTP_HOSTS.has(parsed.hostname);
  const publicHttps =
    parsed.protocol === 'https:' &&
    !parsed.port &&
    parsed.hostname.includes('.') &&
    !/^[\d.]+$/.test(parsed.hostname);
  return localHttp || publicHttps ? parsed.origin : null;
}

/** Origin из серверного URL (например, ссылки приглашения или stream URL). */
export function originFromServerUrl(value: unknown): string | null {
  if (typeof value !== 'string' || !value.trim()) return null;
  let parsed: URL;
  try {
    parsed = new URL(value.trim());
  } catch {
    return null;
  }
  if (parsed.username || parsed.password) return null;
  return normalizePublicOrigin(parsed.origin);
}

function roleOfItem(item: Record<string, unknown>): 'primary' | 'reserve' | null {
  let role: 'primary' | 'reserve' | null = null;
  if (typeof item.primary === 'boolean') role = item.primary ? 'primary' : 'reserve';
  if (typeof item.reserve === 'boolean') {
    if (item.reserve) role = 'reserve';
    else if (role === null && item.primary === undefined) {
      // reserve:false без primary само по себе не доказывает primary.
      return null;
    }
  }
  if (typeof item.role === 'string') {
    const raw = item.role.toLowerCase();
    if (raw === 'primary' || raw === 'main') role = 'primary';
    else if (raw === 'reserve' || raw === 'backup' || raw === 'secondary') role = 'reserve';
  }
  return role;
}

function originOfItem(item: unknown): { origin: string; role: 'primary' | 'reserve' | null } | null {
  if (typeof item === 'string') {
    const origin = normalizePublicOrigin(item);
    return origin ? { origin, role: null } : null;
  }
  if (!isRecord(item)) return null;
  let origin =
    normalizePublicOrigin(item.origin) ??
    normalizePublicOrigin(item.base_url) ??
    normalizePublicOrigin(item.baseUrl) ??
    normalizePublicOrigin(item.public_base_url);
  if (!origin) {
    origin = originFromServerUrl(
      item.url ?? item.href ?? item.link ?? item.origin_url ?? item.primary_url ?? item.reserve_url,
    );
  }
  if (!origin && isRecord(item.urls)) {
    const urls = item.urls;
    origin = originFromServerUrl(
      urls.origin ??
        urls.stream ??
        urls.player ??
        urls.mp3 ??
        urls.primary ??
        urls.reserve,
    );
  }
  if (!origin) return null;
  return { origin, role: roleOfItem(item) };
}

export interface ParsedOriginPool extends OriginRoles {
  origins: string[];
  hasAllowlist: boolean;
  present: boolean;
}

interface Collector {
  entries: Array<{ origin: string; role: 'primary' | 'reserve' | null }>;
  allowlist: string[];
  explicitReserve: string[];
  explicitPrimary: string | null;
  primaryId: string | null;
  hasAllowlist: boolean;
  sawData: boolean;
  add: (origin: string | null, role: 'primary' | 'reserve' | null) => void;
}

function emptyCollector(): Collector {
  const entries: Collector['entries'] = [];
  return {
    entries,
    allowlist: [],
    explicitReserve: [],
    explicitPrimary: null,
    primaryId: null,
    hasAllowlist: false,
    sawData: false,
    add(origin, role) {
      if (!origin) return;
      this.sawData = true;
      const existing = this.entries.find((entry) => entry.origin === origin);
      if (!existing) {
        this.entries.push({ origin, role });
        return;
      }
      if (role === 'primary') existing.role = 'primary';
      else if (role === 'reserve' && existing.role !== 'primary') existing.role = 'reserve';
    },
  };
}

function parsePrimaryValue(value: unknown): string | null {
  if (typeof value === 'string') return normalizePublicOrigin(value) ?? originFromServerUrl(value);
  if (Array.isArray(value)) {
    for (const item of value) {
      const origin = parsePrimaryValue(item);
      if (origin) return origin;
    }
    return null;
  }
  if (isRecord(value)) {
    const parsed = originOfItem(value);
    if (parsed) return parsed.origin;
    for (const key of ['origin', 'url', 'primary', 'primary_url', 'public_base_url']) {
      if (value[key] !== undefined) {
        const origin = parsePrimaryValue(value[key]);
        if (origin) return origin;
      }
    }
  }
  return null;
}

function parseReserveValues(value: unknown): string[] {
  if (value === undefined || value === null) return [];
  if (typeof value === 'string') {
    if (!value.trim()) return [];
    const parts = value.includes(',') ? value.split(',') : [value];
    return parts
      .map((part) => normalizePublicOrigin(part.trim()) ?? originFromServerUrl(part.trim()))
      .filter((origin): origin is string => Boolean(origin));
  }
  if (Array.isArray(value)) {
    const result: string[] = [];
    for (const item of value) result.push(...parseReserveValues(item));
    return result;
  }
  if (isRecord(value)) {
    if (value.origin !== undefined || value.url !== undefined) {
      const parsed = originOfItem(value);
      return parsed ? [parsed.origin] : [];
    }
    const result: string[] = [];
    for (const key of ['reserve', 'reserve_url', 'reserves', 'origins', 'list', 'items']) {
      if (value[key] !== undefined) result.push(...parseReserveValues(value[key]));
    }
    return result;
  }
  return [];
}

function readOriginList(
  value: unknown,
  collector: Collector,
  { roleHint = null, allowlist = false }: { roleHint?: 'primary' | 'reserve' | null; allowlist?: boolean } = {},
): void {
  if (value === undefined || value === null) return;
  if (typeof value === 'string') {
    if (allowlist && value.includes(',')) {
      for (const part of value.split(',')) {
        readOriginList(part, collector, { roleHint, allowlist });
      }
      return;
    }
    const origin = normalizePublicOrigin(value);
    if (!origin) return;
    collector.add(origin, roleHint);
    if (allowlist) collector.allowlist.push(origin);
    return;
  }
  if (Array.isArray(value)) {
    for (const item of value) {
      if (typeof item === 'string') {
        if (allowlist && item.includes(',')) {
          for (const part of item.split(',')) readOriginList(part, collector, { roleHint, allowlist });
          continue;
        }
        const origin = normalizePublicOrigin(item);
        if (!origin) continue;
        collector.add(origin, roleHint);
        if (allowlist) collector.allowlist.push(origin);
        continue;
      }
      const parsed = originOfItem(item);
      if (!parsed) continue;
      collector.add(parsed.origin, parsed.role ?? roleHint);
      if (allowlist) collector.allowlist.push(parsed.origin);
    }
    return;
  }
  if (isRecord(value)) {
    const parsed = originOfItem(value);
    if (parsed) {
      collector.add(parsed.origin, parsed.role ?? roleHint);
      if (allowlist) collector.allowlist.push(parsed.origin);
      return;
    }
    for (const key of ['origins', 'public_origins', 'publicOrigins', 'allowlist', 'list', 'items']) {
      if (value[key] !== undefined) {
        readOriginList(value[key], collector, {
          roleHint,
          allowlist: allowlist || key === 'allowlist',
        });
      }
    }
  }
}

function readLinkEntries(value: unknown, collector: Collector): void {
  if (value === undefined || value === null) return;
  const items = Array.isArray(value)
    ? value
    : isRecord(value) && Array.isArray(value.all)
      ? value.all
      : Array.isArray(isRecord(value) ? value.items : undefined)
        ? (value as Record<string, unknown>).items as unknown[]
        : [];
  for (const item of items) {
    if (!isRecord(item) || item.origin === undefined) continue;
    const parsed = originOfItem(item);
    if (!parsed) continue;
    collector.add(parsed.origin, parsed.role);
  }
}

function collectOriginPayload(source: unknown, collector: Collector, depth = 0): void {
  if (depth > 6 || !isRecord(source)) return;

  for (const key of ['allowlist', 'allowed_origins', 'origins_allowlist']) {
    if (source[key] !== undefined) {
      collector.hasAllowlist = true;
      readOriginList(source[key], collector, { allowlist: true });
    }
  }
  for (const key of ['origins', 'public_origins', 'publicOrigins', 'roles']) {
    if (source[key] !== undefined) readOriginList(source[key], collector);
  }
  if (isRecord(source.urls)) {
    const urls = source.urls;
    for (const key of ['origins', 'public_origins', 'allowlist']) {
      if (urls[key] !== undefined) {
        if (key === 'allowlist') collector.hasAllowlist = true;
        readOriginList(urls[key], collector, { allowlist: key === 'allowlist' });
      }
    }
    if (urls.primary !== undefined || urls.primary_url !== undefined) {
      const origin = parsePrimaryValue(urls.primary ?? urls.primary_url);
      if (origin) {
        collector.explicitPrimary = origin;
        collector.add(origin, 'primary');
      }
    }
    for (const key of ['reserve', 'reserve_url', 'reserves']) {
      if (urls[key] !== undefined) {
        const values = parseReserveValues(urls[key]);
        for (const origin of values) {
          collector.explicitReserve.push(origin);
          collector.add(origin, 'reserve');
        }
      }
    }
    const guessed = originFromServerUrl(
      urls.stream ?? urls.player ?? urls.mp3 ?? urls.origin,
    );
    if (guessed) collector.add(guessed, null);
  }
  if (source.primary !== undefined) {
    const origin = parsePrimaryValue(source.primary);
    if (origin) {
      collector.explicitPrimary = origin;
      collector.add(origin, 'primary');
    }
  }
  if (source.primary_origin !== undefined) {
    const origin = parsePrimaryValue(source.primary_origin);
    if (origin) {
      collector.explicitPrimary = origin;
      collector.add(origin, 'primary');
    }
  }
  if (source.primary_url !== undefined && source.origin === undefined) {
    // В ответах приглашений primary_url — полная ссылка, но её origin также
    // является серверным primary для пула.
    const origin = parsePrimaryValue(source.primary_url);
    if (origin) {
      collector.explicitPrimary = origin;
      collector.add(origin, 'primary');
    }
  }
  if (source.public_base_url !== undefined) {
    const origin = parsePrimaryValue(source.public_base_url);
    if (origin) {
      collector.explicitPrimary = origin;
      collector.add(origin, 'primary');
    }
  }
  if (typeof source.primary_id === 'string' && source.primary_id) {
    collector.primaryId = source.primary_id;
  }
  for (const key of ['reserve', 'reserve_url', 'reserves', 'reserve_origins', 'backup_origins']) {
    if (source[key] !== undefined && !(key === 'reserve' && typeof source.reserve === 'boolean')) {
      const values = parseReserveValues(source[key]);
      for (const origin of values) {
        collector.explicitReserve.push(origin);
        collector.add(origin, 'reserve');
      }
    }
  }
  if (source.links !== undefined) {
    if (Array.isArray(source.links)) readLinkEntries(source.links, collector);
    else if (isRecord(source.links)) {
      readLinkEntries(source.links.all, collector);
      readLinkEntries(source.links.origins, collector);
      readLinkEntries(source.links.links, collector);
      if (source.links.primary_link !== undefined) {
        const origin = parsePrimaryValue(source.links.primary_link);
        if (origin) {
          collector.explicitPrimary = origin;
          collector.add(origin, 'primary');
        }
      }
      if (source.links.reserve_link !== undefined) {
        const values = parseReserveValues(source.links.reserve_link);
        for (const origin of values) {
          collector.explicitReserve.push(origin);
          collector.add(origin, 'reserve');
        }
      }
    }
  }
  if (isRecord(source.station)) collectOriginPayload(source.station, collector, depth + 1);
  if (isRecord(source.configured)) collectOriginPayload(source.configured, collector, depth + 1);
  if (Array.isArray(source.stations)) {
    for (const station of source.stations) {
      collectOriginPayload(station, collector, depth + 1);
    }
  }
}

/**
 * Терпимый разбор любого серверного DTO с ролями origins: текущих
 * `public_origins`/`urls`, нового `origins`/`primary`/`reserve`/`allowlist`.
 */
export function parseOriginPoolPayload(raw: unknown): ParsedOriginPool {
  const collector = emptyCollector();
  if (Array.isArray(raw)) {
    readOriginList(raw, collector);
  } else {
    collectOriginPayload(raw, collector);
  }

  const allowlist = Array.from(new Set(collector.allowlist));
  const entryOrigins = Array.from(new Set(collector.entries.map((entry) => entry.origin)));
  const membership = collector.hasAllowlist ? allowlist : entryOrigins;

  let primary: string | null = null;
  if (collector.explicitPrimary && membership.includes(collector.explicitPrimary)) {
    primary = collector.explicitPrimary;
  }
  if (!primary) {
    const flagged = collector.entries.filter(
      (entry) => entry.role === 'primary' && membership.includes(entry.origin),
    );
    const uniqueFlagged = Array.from(new Set(flagged.map((entry) => entry.origin)));
    if (uniqueFlagged.length === 1) primary = uniqueFlagged[0] ?? null;
  }
  if (!primary && collector.primaryId) {
    const match = membership.find((origin) => {
      const host = origin.replace(/^https?:\/\//, '');
      return host === collector.primaryId || origin === collector.primaryId;
    });
    if (match) primary = match;
  }

  const explicitReserve = Array.from(new Set(collector.explicitReserve)).filter((origin) =>
    membership.includes(origin) && origin !== primary,
  );
  const roleReserve = collector.entries
    .filter((entry) => entry.role === 'reserve' && entry.origin !== primary)
    .map((entry) => entry.origin)
    .filter((origin) => membership.includes(origin));
  const reserve = Array.from(new Set([
    ...explicitReserve,
    ...roleReserve,
    ...membership.filter((origin) => origin !== primary),
  ])).filter((origin) => origin !== primary);

  const origins = primary
    ? [primary, ...reserve]
    : Array.from(new Set(membership));
  const explicitReserveRoles = Array.from(new Set([...explicitReserve, ...roleReserve]))
    .filter((origin) => origin !== primary && origins.includes(origin));

  return {
    origins,
    primary,
    reserve: explicitReserveRoles,
    allowlist: membership,
    hasAllowlist: collector.hasAllowlist,
    present:
      collector.sawData ||
      collector.allowlist.length > 0 ||
      collector.explicitPrimary !== null ||
      collector.explicitReserve.length > 0,
  };
}

/** Выделяет роли origins для DTO без потери остальных полей. */
export function originRolesFromPayload(raw: unknown): OriginRoles {
  const parsed = parseOriginPoolPayload(raw);
  return {
    primary: parsed.primary,
    reserve: parsed.primary
      ? parsed.origins.filter((origin) => origin !== parsed.primary)
      : parsed.reserve,
    allowlist: parsed.allowlist.length > 0 ? parsed.allowlist : parsed.origins,
  };
}

function samePool(a: OriginPool, b: OriginPool): boolean {
  return (
    a.primary === b.primary &&
    a.reserve.length === b.reserve.length &&
    a.reserve.every((value, index) => value === b.reserve[index]) &&
    a.origins.length === b.origins.length &&
    a.origins.every((value, index) => value === b.origins[index])
  );
}

function validateStoredPool(raw: unknown): OriginPool {
  if (!isRecord(raw)) return { ...EMPTY_POOL };
  const rawOrigins = Array.isArray(raw.origins) ? raw.origins : [];
  const origins: string[] = [];
  for (const item of rawOrigins) {
    const origin = normalizePublicOrigin(item);
    if (origin && !origins.includes(origin)) origins.push(origin);
  }
  let primary = normalizePublicOrigin(raw.primary);
  if (primary && !origins.includes(primary)) primary = null;
  const reserve: string[] = [];
  if (Array.isArray(raw.reserve)) {
    for (const item of raw.reserve) {
      const origin = normalizePublicOrigin(item);
      if (origin && origin !== primary && origins.includes(origin) && !reserve.includes(origin)) {
        reserve.push(origin);
      }
    }
  }
  const orderedOrigins = primary
    ? [primary, ...reserve, ...origins.filter((origin) => origin !== primary && !reserve.includes(origin))]
    : origins;
  const normalizedReserve = Array.from(new Set([
    ...reserve,
    ...orderedOrigins.filter((origin) => origin !== primary),
  ])).filter((origin) => origin !== primary && orderedOrigins.includes(origin));
  return { origins: orderedOrigins, primary, reserve: normalizedReserve };
}

function readCachedPool(): OriginPool {
  if (typeof window === 'undefined') return { ...EMPTY_POOL };
  try {
    const raw = window.localStorage.getItem(ORIGIN_POOL_CACHE_KEY);
    if (!raw) return { ...EMPTY_POOL };
    return validateStoredPool(JSON.parse(raw) as unknown);
  } catch {
    return { ...EMPTY_POOL };
  }
}

function writeCachedPool(pool: OriginPool): void {
  if (typeof window === 'undefined') return;
  try {
    if (pool.origins.length === 0 && !pool.primary) {
      window.localStorage.removeItem(ORIGIN_POOL_CACHE_KEY);
      return;
    }
    window.localStorage.setItem(ORIGIN_POOL_CACHE_KEY, JSON.stringify(pool));
  } catch {
    /* приватный режим или quota: пул остаётся в памяти */
  }
}

function mergePools(current: OriginPool, incoming: ParsedOriginPool, replaceAllowlist: boolean): OriginPool {
  if (!incoming.present) return current;
  let membership: string[];
  if (replaceAllowlist || incoming.hasAllowlist) {
    membership = incoming.allowlist.length > 0 ? [...incoming.allowlist] : [...incoming.origins];
  } else {
    membership = Array.from(new Set([...current.origins, ...incoming.origins]));
  }
  let primary = incoming.primary;
  if (!primary && current.primary && membership.includes(current.primary)) {
    primary = current.primary;
  }
  if (primary && !membership.includes(primary)) primary = null;

  const reserveOrder = Array.from(new Set([
    ...incoming.reserve.filter((origin) => membership.includes(origin) && origin !== primary),
    ...(primary
      ? current.reserve.filter((origin) => origin !== primary)
      : current.reserve),
    ...membership.filter((origin) => origin !== primary),
  ])).filter((origin) => membership.includes(origin) && origin !== primary);

  const origins = primary
    ? [primary, ...reserveOrder]
    : Array.from(new Set(membership));
  return { origins, primary, reserve: reserveOrder };
}

let pool: OriginPool = readCachedPool();
const listeners = new Set<() => void>();

function emitPool(): void {
  listeners.forEach((listener) => listener());
}

export function getOriginPool(): OriginPool {
  return pool;
}

export function subscribeOriginPool(listener: () => void): () => void {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}

export function useOriginPool(): OriginPool {
  return useSyncExternalStore(subscribeOriginPool, getOriginPool, getOriginPool);
}

export interface UpdateOriginPoolOptions {
  /** Заменить allowlist значением из DTO (конфиг `/origins.json`, platform domains). */
  replaceAllowlist?: boolean;
  persist?: boolean;
}

/** Применить серверный DTO к общеплатформенному пулу. */
export function updateOriginPoolFromPayload(
  raw: unknown,
  options: UpdateOriginPoolOptions = {},
): OriginPool {
  const parsed = parseOriginPoolPayload(raw);
  if (!parsed.present) return pool;
  const next = mergePools(pool, parsed, Boolean(options.replaceAllowlist));
  if (!samePool(pool, next)) {
    pool = next;
    if (options.persist !== false) writeCachedPool(pool);
    emitPool();
  } else if (options.persist !== false) {
    writeCachedPool(pool);
  }
  return pool;
}

/** Все известные серверные origins в порядке primary → reserve → остальные. */
export function platformAllowedOrigins(
  extra: Array<string | { origin: string }> = [],
): string[] {
  const result = [...getOriginPool().origins];
  for (const item of extra) {
    const value = typeof item === 'string' ? item : item?.origin;
    const origin = normalizePublicOrigin(value);
    if (origin && !result.includes(origin)) result.push(origin);
  }
  return result;
}

/** Загружен ли пул из серверного конфига или кэша последнего ответа API. */
export function originPoolConfigured(): boolean {
  return pool.origins.length > 0 || pool.primary !== null;
}

interface GeneratedOriginConfig {
  __VD_ORIGIN_POOL__?: unknown;
  __VD_ORIGINS__?: unknown;
}

function readGeneratedConfig(): unknown {
  if (typeof window === 'undefined') return null;
  const scope = window as unknown as GeneratedOriginConfig;
  return scope.__VD_ORIGIN_POOL__ ?? scope.__VD_ORIGINS__ ?? null;
}

let bootstrapPromise: Promise<OriginPool> | null = null;

export function resetOriginPoolBootstrap(): void {
  bootstrapPromise = null;
}

/**
 * Bootstrap пула из генерируемого серверного конфига `/origins.json`.
 * До ответа используется валидированный last-known кэш; при недоступности —
 * текущий origin (его добавляет вызывающая сторона).
 */
export function bootstrapOriginPool(): Promise<OriginPool> {
  if (bootstrapPromise) return bootstrapPromise;
  bootstrapPromise = (async () => {
    const inline = readGeneratedConfig();
    if (inline) {
      updateOriginPoolFromPayload(inline, { replaceAllowlist: true, persist: true });
    }
    if (typeof window === 'undefined' || typeof fetch !== 'function') return pool;
    const controller = new AbortController();
    let timer: number | null = null;
    try {
      timer = window.setTimeout(() => controller.abort(), ORIGIN_BOOTSTRAP_TIMEOUT_MS);
      const response = await fetch(ORIGIN_BOOTSTRAP_PATH, {
        method: 'GET',
        headers: { Accept: 'application/json' },
        credentials: 'omit',
        redirect: 'error',
        cache: 'no-store',
        signal: controller.signal,
      });
      if (!response.ok) return pool;
      const contentType = response.headers.get('content-type') ?? '';
      if (!contentType.includes('json')) return pool;
      const data = (await response.json()) as unknown;
      updateOriginPoolFromPayload(data, { replaceAllowlist: true, persist: true });
    } catch {
      /* недоступно — остаёмся на кэше/текущем origin */
    } finally {
      if (timer !== null) window.clearTimeout(timer);
    }
    return pool;
  })();
  return bootstrapPromise;
}

export type OriginRole = 'primary' | 'reserve';

export interface OriginRoleSource {
  publicOrigins?: Array<{ origin: string; primary?: boolean }>;
  originRoles?: OriginRoles;
}

function sameOriginValue(a: string | null | undefined, b: string | null | undefined): boolean {
  if (!a || !b) return false;
  const left = normalizePublicOrigin(a) ?? a;
  const right = normalizePublicOrigin(b) ?? b;
  return left === right;
}

/**
 * Роль домена только по серверным `public_origins`/`originRoles`/пулу.
 *
 * Ни порядок списка, ни текущий Host, ни last/working origin роль не задают.
 * Неизвестный origin получает null, а не «резерв».
 */
export function resolveOriginRole(
  origin: string | null | undefined,
  station: OriginRoleSource | null | undefined,
  pool: OriginPool = getOriginPool(),
): OriginRole | null {
  const canonical = normalizePublicOrigin(origin);
  if (!canonical) return null;
  for (const entry of station?.publicOrigins ?? []) {
    if (!sameOriginValue(entry.origin, canonical)) continue;
    if (typeof entry.primary === 'boolean') return entry.primary ? 'primary' : 'reserve';
  }
  if (station?.originRoles) {
    const roles = station.originRoles;
    if (sameOriginValue(roles.primary, canonical)) return 'primary';
    if (roles.reserve.some((item) => sameOriginValue(item, canonical))) return 'reserve';
    if (
      roles.primary &&
      roles.allowlist.some((item) => sameOriginValue(item, canonical))
    ) {
      return 'reserve';
    }
  }
  if (sameOriginValue(pool.primary, canonical)) return 'primary';
  if (pool.reserve.some((item) => sameOriginValue(item, canonical))) return 'reserve';
  if (pool.primary && pool.origins.some((item) => sameOriginValue(item, canonical))) {
    return 'reserve';
  }
  return null;
}

/** Основной адрес станции/платформы строго из серверных ролей. */
export function serverPrimaryOrigin(
  station: OriginRoleSource | null | undefined,
  pool: OriginPool = getOriginPool(),
): string | null {
  const fromRoles = normalizePublicOrigin(station?.originRoles?.primary);
  if (fromRoles) return fromRoles;
  for (const entry of station?.publicOrigins ?? []) {
    if (entry.primary === true) {
      const origin = normalizePublicOrigin(entry.origin);
      if (origin) return origin;
    }
  }
  return normalizePublicOrigin(pool.primary);
}

/** Сброс памяти/кэша (используется тестами и при смене конфигурации). */
export function resetOriginPoolCache(): void {
  pool = { ...EMPTY_POOL };
  bootstrapPromise = null;
  if (typeof window !== 'undefined') {
    try {
      window.localStorage.removeItem(ORIGIN_POOL_CACHE_KEY);
    } catch {
      /* приватный режим */
    }
  }
  emitPool();
}
