import type {
  AddTracksResult,
  AdminAccount,
  AnuAvailability,
  AnuCheckResult,
  AnuKeyStatus,
  AnuSourceAvailability,
  AnuSources,
  AuthUser,
  BackupDeleteResult,
  BackupEstimate,
  BackupItem,
  BackupKind,
  BackupPolicy,
  BackupRestoreResult,
  BackupsPayload,
  InvitationCreated,
  InvitationState,
  InviteDetails,
  LogoChoice,
  MeResult,
  PlatformAdmins,
  PlatformAnuMutationResult,
  PlatformAnuStatus,
  PlatformDefaults,
  PlatformEffectiveApplyResult,
  DiskSpaceStatus,
  PlatformDiskInfo,
  PlatformDiskSettings,
  PlatformOperation,
  PlatformResources,
  PlatformService,
  PlatformServiceStation,
  PlatformServiceUnitStatus,
  PlatformServicesPayload,
  RadioRestartResult,
  StationServiceActionResult,
  ShareLinks,
  StationAnuStatus,
  StationConfig,
  StationConfigApplyResult,
  StationConfigEffective,
  StationConfigOverrides,
  StationConfigPatch,
  StationDeletePreview,
  StationRef,
  StationSummary,
  ApplicationState,
  BulkDeleteResult,
  ConflictInfo,
  DecisionAction,
  DeleteMode,
  DeleteTrackResult,
  AdminLinks,
  AdminOriginsStatus,
  AuthoritativeDnsProvider,
  AuthoritativeDnsServer,
  DomainDelegation,
  DomainRegistration,
  HiddenPrimaryStatus,
  DuplicateKind,
  EnrichmentMutationResponse,
  EnrichmentSearchResponse,
  EnrichmentStatus,
  EnrichmentTagField,
  EffectiveSource,
  OverrideInfo,
  PlatformEnrichmentState,
  PendingSource,
  PlaybackMode,
  PlaylistUpdateResult,
  RepeatGovernedBy,
  StationModeResult,
  ExportCreateResult,
  ExportFile,
  ExportJob,
  ExportJobState,
  ExportRequest,
  HistoryEntry,
  LoginResult,
  NowPlaying,
  NowStation,
  NowTrack,
  OriginBroadcast,
  OriginRoles,
  OriginBroadcastState,
  OriginCertificateStatus,
  OriginCheckStatus,
  OriginConnectionStatus,
  OriginDnsStatus,
  OriginHttpsError,
  PassRemainder,
  PassRemainderItem,
  PendingMatch,
  PendingSourceCancelResult,
  PendingUpload,
  Playlist,
  PlaylistDetail,
  PlaylistPlayResult,
  PublicOrigin,
  PublicQueue,
  PublicQueueItem,
  RegistrationState,
  QueueItem,
  QueueSnapshot,
  RadioLink,
  RadioLinkGroup,
  RandomnessLastError,
  RandomnessLastUsed,
  RandomnessQuota,
  RandomnessSource,
  RandomnessSourceStatus,
  RandomnessState,
  RandomnessStatus,
  RemoveTrackResult,
  ReplaceBatchItem,
  ReplaceBatchResult,
  ReplaceCandidate,
  ReplaceDecisionResult,
  Rotation,
  RotationItem,
  RotationMode,
  RotationSaveResult,
  ScheduleData,
  ScheduleRule,
  ScheduleRuleInput,
  ServiceInfo,
  Settings,
  StationRuntimeStatus,
  StationServiceRuntime,
  StationServiceUnitStatuses,
  StationState,
  StationStatus,
  StationActionResult,
  StorageInfo,
  SyncMutationResult,
  PlaybackOperation,
  StationSyncInfo,
  Track,
  TrackComparison,
  TrackEnrichmentResponse,
  TrackCoverKind,
  TrackIdPage,
  TrackPage,
  TrackQuery,
  UploadBatch,
  UploadBatchCounts,
  UploadBatchItem,
  UploadBatchStatus,
  UploadItemState,
  UploadResponse,
} from './types';
import {
  normalizeApplyResults,
  normalizeBackupDeleteResult,
  normalizeBackupRestoreResult,
  normalizePlatformEffectiveApply,
  normalizePlaybackOperation,
  normalizeRuntimeApply,
  normalizeStationSyncInfo,
  normalizeSyncMutation,
} from './apply-result';
import {
  normalizePublicOrigin,
  originFromServerUrl,
  originRolesFromPayload,
  parseOriginPoolPayload,
  updateOriginPoolFromPayload,
} from './origins';
import { safeErrorText } from './error-text';
import {
  normalizeEnrichmentProposal,
  normalizeEnrichmentStatus,
  normalizePlatformEnrichment,
  normalizeProposalSummary,
  normalizeStationEnrichment,
  normalizeTrackEnrichmentInfo,
} from './enrichment';

/* ------------------------------------------------------------------ */
/* Типы-помощники для разбора ответов                                  */
/* ------------------------------------------------------------------ */

type JsonObject = Record<string, unknown>;

const isObject = (value: unknown): value is JsonObject =>
  typeof value === 'object' && value !== null && !Array.isArray(value);

const asString = (value: unknown, fallback = ''): string =>
  typeof value === 'string' ? value : typeof value === 'number' ? String(value) : fallback;

const asStringOrNull = (value: unknown): string | null => {
  if (typeof value === 'string' && value.length > 0) return value;
  if (typeof value === 'number' && Number.isFinite(value)) return String(value);
  return null;
};

const asNumber = (value: unknown): number | null =>
  typeof value === 'number' && Number.isFinite(value) ? value : null;

const asBoolean = (value: unknown, fallback = false): boolean => {
  if (typeof value === 'boolean') return value;
  if (typeof value === 'number') return value !== 0;
  if (typeof value === 'string') return value === '1' || value.toLowerCase() === 'true';
  return fallback;
};

const asArray = (value: unknown): unknown[] => (Array.isArray(value) ? value : []);

const pickArray = (raw: unknown, key: string): unknown[] => {
  if (Array.isArray(raw)) return raw;
  if (isObject(raw)) {
    const value = raw[key];
    if (Array.isArray(value)) return value;
    const nested = raw.items ?? raw.data ?? raw.results;
    if (Array.isArray(nested)) return nested;
  }
  return [];
};

const normalizeStatus = (value: unknown): StationStatus => {
  switch (value) {
    case 'off':
    case 'starting':
    case 'on_air':
    case 'no_music':
    case 'reconnecting':
    case 'error':
      return value;
    default:
      return 'unknown';
  }
};

function requireObject(value: unknown, what: string): JsonObject {
  if (!isObject(value)) throw contractError(what);
  return value;
}

function requireString(value: unknown, what: string): string {
  if (typeof value !== 'string' || value.length === 0) throw contractError(what);
  return value;
}

function requireNumber(value: unknown, what: string): number {
  const number = asNumber(value);
  if (number === null) throw contractError(what);
  return number;
}

function requireArray(value: unknown, what: string): unknown[] {
  if (!Array.isArray(value)) throw contractError(what);
  return value;
}

/* ------------------------------------------------------------------ */
/* Контекст станции из URL                                             */
/* ------------------------------------------------------------------ */

let activeStationSlug: string | null = null;

/** Устанавливается станцией из URL (вкладка = контекст; localStorage не используется). */
export function setActiveStationSlug(slug: string | null): void {
  activeStationSlug = slug && slug.trim() ? slug.trim() : null;
}

export function getActiveStationSlug(): string | null {
  return activeStationSlug;
}

export function stationAdminPath(path: string, slug: string | null = activeStationSlug): string {
  if (!slug) {
    throw new ApiError(400, 'Не выбрана станция', 'station_context_missing');
  }
  const base = `/api/admin/stations/${encodeURIComponent(slug)}`;
  if (!path || path === '/') return base;
  const normalized = path.startsWith('/') ? path : `/${path}`;
  return `${base}${normalized}`;
}

/* ------------------------------------------------------------------ */
/* Ошибки и CSRF                                                       */
/* ------------------------------------------------------------------ */

const CSRF_HEADER = 'X-CSRF-Token';

let csrfToken: string | null = null;
let unauthorizedHandler: (() => void) | null = null;

export function setCsrfToken(token: string | null): void {
  csrfToken = token;
}

export function getCsrfToken(): string | null {
  return csrfToken;
}

export function onUnauthorized(handler: (() => void) | null): void {
  unauthorizedHandler = handler;
}

/** Уведомить приложение о 401 вне основного fetch-обёртки (например, из XHR-загрузки). */
export function handleUnauthorized(): void {
  unauthorizedHandler?.();
}

export const STATION_FORBIDDEN_EVENT = 'vd:station-forbidden';
export const STATION_REMOVED_EVENT = 'vd:station-removed';

function stationSlugFromPath(path: string): string | null {
  const match = /^\/api\/(?:admin|public)\/stations\/([^/]+)(?:\/|$)/.exec(path);
  if (!match) return null;
  try {
    return decodeURIComponent(match[1] ?? '') || null;
  } catch {
    return null;
  }
}

function notifyStationForbidden(path: string): void {
  if (!/^\/api\/admin\/stations\/([^/]+)(?:\/|$)/.test(path)) return;
  const slug = stationSlugFromPath(path);
  if (typeof window !== 'undefined' && slug) {
    window.dispatchEvent(new CustomEvent(STATION_FORBIDDEN_EVENT, { detail: { slug } }));
  }
}

function notifyStationRemoved(path: string): void {
  const slug = stationSlugFromPath(path);
  if (typeof window !== 'undefined' && slug) {
    window.dispatchEvent(new CustomEvent(STATION_REMOVED_EVENT, { detail: { slug } }));
  }
}

export interface ApiErrorInit {
  errorId?: string | null;
  correlationId?: string | null;
  detail?: Record<string, unknown> | null;
  fields?: Record<string, string> | null;
}

function compactDiagnosticId(value: unknown): string | null {
  if (typeof value !== 'string' && typeof value !== 'number') return null;
  const raw = String(value).trim().replace(/[\s\u0000-\u001f\u007f]+/g, '');
  if (!raw) return null;
  return raw.length > 64 ? `${raw.slice(0, 61)}...` : raw;
}

function asDiagnosticId(value: unknown): string | null {
  return compactDiagnosticId(value);
}

function diagnosticIdFrom(data: JsonObject, ...keys: string[]): string | null {
  for (const key of keys) {
    const value = data[key];
    if (value === undefined || value === null || value === '') continue;
    const id = asDiagnosticId(value);
    if (id) return id;
  }
  return null;
}

export class ApiError extends Error {
  readonly status: number;
  readonly code: string;
  readonly errorId: string | null;
  readonly correlationId: string | null;
  readonly detail: Record<string, unknown> | null;
  readonly fields: Record<string, string> | null;

  constructor(status: number, message: string, code = 'http_error', init: ApiErrorInit = {}) {
    super(message);
    this.name = 'ApiError';
    this.status = status;
    this.code = code;
    this.errorId = compactDiagnosticId(init.errorId);
    this.correlationId = compactDiagnosticId(init.correlationId);
    this.detail = init.detail ?? null;
    this.fields = init.fields ?? null;
  }

  /** Короткий идентификатор для диагностики: error_id, иначе correlation_id. */
  get diagnosticId(): string | null {
    return this.errorId ?? this.correlationId;
  }
}

export function apiErrorDiagnosticIds(error: unknown): string[] {
  if (error instanceof ApiError) {
    const ids: string[] = [];
    if (error.errorId) ids.push(error.errorId);
    if (error.correlationId && error.correlationId !== error.errorId) {
      ids.push(error.correlationId);
    }
    return ids;
  }
  return [];
}

/** Ответ сервера не соответствует зафиксированному контракту. */
export class PayloadError extends Error {
  constructor(message: string) {
    super(message);
    this.name = 'PayloadError';
  }
}

export function contractError(what: string): PayloadError {
  return new PayloadError(`Некорректный ответ сервера: ${what}. Обновите страницу и повторите.`);
}

export function errorMessage(error: unknown): string {
  if (error instanceof ApiError) {
    const ids = apiErrorDiagnosticIds(error);
    return ids.length > 0 ? `${error.message} (ID: ${ids.join(', ')})` : error.message;
  }
  if (error instanceof DOMException && error.name === 'AbortError') return 'Запрос отменён';
  if (error instanceof TypeError) return 'Нет связи с сервером. Проверьте подключение и повторите попытку.';
  if (error instanceof PayloadError) return 'Неизвестная ошибка';
  // Never expose arbitrary exception messages/traces in the UI; keep the raw
  // error in the console for diagnostics.
  if (error instanceof Error) {
    if (typeof console !== 'undefined' && typeof console.warn === 'function') {
      console.warn('Unexpected UI error', error);
    }
    return 'Неизвестная ошибка';
  }
  return 'Неизвестная ошибка';
}

function statusFallback(status: number): string {
  switch (status) {
    case 400:
      return 'Некорректные данные запроса';
    case 401:
      return 'Требуется вход в панель управления';
    case 403:
      return 'Действие запрещено';
    case 404:
      return 'Не найдено';
    case 409:
      return 'Конфликт данных';
    case 413:
      return 'Файл слишком большой';
    case 422:
      return 'Данные не прошли проверку';
    case 429:
      return 'Слишком много попыток. Попробуйте позже';
    case 500:
      return 'Внутренняя ошибка сервера';
    case 502:
    case 503:
    case 504:
      return 'Сервис недоступен';
    default:
      return 'Не удалось выполнить запрос';
  }
}

async function toApiError(response: Response): Promise<ApiError> {
  let message = statusFallback(response.status);
  let code = `http_${response.status}`;
  let errorId: string | null = null;
  let correlationId: string | null = null;
  let detail: Record<string, unknown> | null = null;
  let fields: Record<string, string> | null = null;
  try {
    const data: unknown = await response.json();
    if (isObject(data)) {
      const detailRaw = isObject(data.detail) ? data.detail : null;
      const applyServerMessage = (raw: string) => {
        if (!raw || !raw.trim()) return;
        const safe = safeErrorText(raw);
        message = safe && safe !== 'Неизвестная ошибка' ? safe : 'Неизвестная ошибка';
      };
      if (detailRaw) {
        detail = detailRaw;
        if (typeof detailRaw.message === 'string' && detailRaw.message.trim()) {
          applyServerMessage(detailRaw.message);
        }
        if (typeof detailRaw.code === 'string' && detailRaw.code) code = detailRaw.code;
        errorId = asStringOrNull(detailRaw.error_id ?? detailRaw.errorId) ?? errorId;
        correlationId =
          asStringOrNull(detailRaw.correlation_id ?? detailRaw.correlationId) ?? correlationId;
        const fieldsRaw = isObject(detailRaw.fields)
          ? detailRaw.fields
          : isObject(data.fields)
            ? data.fields
            : null;
        if (fieldsRaw) {
          const entries = Object.entries(fieldsRaw).filter(
            (entry): entry is [string, string] => typeof entry[1] === 'string',
          );
          if (entries.length > 0) fields = Object.fromEntries(entries);
        }
      } else if (typeof data.detail === 'string') {
        applyServerMessage(data.detail);
      }
      errorId = asStringOrNull(data.error_id ?? data.errorId) ?? errorId;
      correlationId = asStringOrNull(data.correlation_id ?? data.correlationId) ?? correlationId;
      if (!detail && isObject(data.fields)) {
        const entries = Object.entries(data.fields).filter(
          (entry): entry is [string, string] => typeof entry[1] === 'string',
        );
        if (entries.length > 0) fields = Object.fromEntries(entries);
      }
    }
  } catch {
    /* тело не JSON — оставляем сообщение по коду */
  }
  if (!errorId) {
    errorId = asStringOrNull(response.headers.get('x-error-id'));
  }
  if (!correlationId) {
    correlationId =
      asStringOrNull(response.headers.get('x-correlation-id')) ??
      asStringOrNull(response.headers.get('x-request-id'));
  }
  return new ApiError(response.status, message, code, {
    errorId,
    correlationId,
    detail,
    fields,
  });
}

/* ------------------------------------------------------------------ */
/* Транспорт                                                           */
/* ------------------------------------------------------------------ */

type Method = 'GET' | 'POST' | 'PUT' | 'PATCH' | 'DELETE';

interface RequestOptions {
  publicOrigin?: string;
  /** Публичный запрос без cookie/CSRF даже на собственном origin. */
  anonymous?: boolean;
  method?: Method;
  body?: unknown;
  headers?: Record<string, string>;
  signal?: AbortSignal;
  query?: Record<string, string | number | boolean | null | undefined>;
}

function queryString(query: RequestOptions['query']): string {
  if (!query) return '';
  const params = new URLSearchParams();
  Object.entries(query).forEach(([key, value]) => {
    if (value === undefined || value === null || value === '') return;
    params.set(key, String(value));
  });
  const encoded = params.toString();
  return encoded ? `?${encoded}` : '';
}

async function request<T>(path: string, options: RequestOptions = {}): Promise<T> {
  const method = options.method ?? 'GET';
  const headers: Record<string, string> = {
    Accept: 'application/json',
    ...(options.headers ?? {}),
  };
  let body: BodyInit | undefined;

  if (options.body instanceof FormData) {
    body = options.body;
  } else if (options.body !== undefined) {
    headers['Content-Type'] = 'application/json';
    body = JSON.stringify(options.body);
  }
  if (method !== 'GET' && csrfToken) headers[CSRF_HEADER] = csrfToken;

  let response: Response;
  try {
    response = await fetch(`${options.publicOrigin ?? ''}${path}${queryString(options.query)}`, {
      method,
      headers,
      body,
      credentials: options.publicOrigin || options.anonymous ? 'omit' : 'include',
      redirect: options.publicOrigin ? 'error' : 'follow',
      signal: options.signal,
    });
  } catch (error) {
    if (error instanceof DOMException && error.name === 'AbortError') throw error;
    throw new ApiError(0, 'Нет связи с сервером. Проверьте подключение и повторите попытку.', 'network');
  }

  if (!options.publicOrigin && !options.anonymous && response.status === 401 && !path.startsWith('/api/auth/login')) {
    unauthorizedHandler?.();
  }

  if (!response.ok) {
    const error = await toApiError(response);
    if (response.status === 403) notifyStationForbidden(path);
    if ((response.status === 404 || response.status === 410) && error.code === 'station_not_found') {
      notifyStationRemoved(path);
    }
    throw error;
  }
  if (response.status === 204) return undefined as T;

  const contentType = response.headers.get('content-type') ?? '';
  if (!contentType.includes('application/json')) return (await response.text()) as unknown as T;
  return (await response.json()) as T;
}

/* ------------------------------------------------------------------ */
/* Нормализация ответов API                                            */
/* ------------------------------------------------------------------ */

function normalizeCoverKind(value: unknown, coverUrl: string | null): TrackCoverKind {
  if (value === 'custom' || value === 'file' || value === 'none') return value;
  // Старый backend не присылал cover_kind: выводим из наличия обложки.
  return coverUrl ? 'file' : 'none';
}

const DUPLICATE_KINDS: readonly DuplicateKind[] = ['content', 'tags', 'possible'];

function normalizeDuplicateKind(value: unknown): DuplicateKind | null {
  return DUPLICATE_KINDS.includes(value as DuplicateKind) ? (value as DuplicateKind) : null;
}

function normalizeTrack(raw: unknown): Track | null {
  if (!isObject(raw)) return null;
  const id = asString(raw.id);
  if (!id) return null;
  const coverUrl = asStringOrNull(raw.cover_url);
  return {
    id,
    title: asString(raw.title, 'Без названия'),
    artist: asStringOrNull(raw.artist),
    album: asStringOrNull(raw.album),
    genre: asStringOrNull(raw.genre),
    year: asNumber(raw.year),
    duration: asNumber(raw.duration),
    bitrate: asNumber(raw.bitrate),
    size: asNumber(raw.size),
    ext: asStringOrNull(raw.ext),
    coverUrl,
    coverKind: normalizeCoverKind(raw.cover_kind, coverUrl),
    isDuplicate: asBoolean(raw.is_duplicate),
    duplicateKind: normalizeDuplicateKind(raw.duplicate_kind),
    duplicateOf: asStringOrNull(raw.duplicate_of),
    canRevertCover: asBoolean(raw.can_revert_cover),
    originalCoverUrl: asStringOrNull(
      raw.original_cover_url ?? raw.source_cover_url ?? raw.extracted_cover_url,
    ),
    sourceFilename: asStringOrNull(raw.source_filename),
    createdAt: asStringOrNull(raw.created_at),
    playlistsCount: asNumber(raw.playlists_count),
    ...('proposal' in raw ? { proposal: normalizeProposalSummary(raw.proposal) } : {}),
  };
}

function normalizeNowTrack(raw: unknown): NowTrack | null {
  if (!isObject(raw)) return null;
  const id = asString(raw.id);
  if (!id) return null;
  return {
    id,
    title: asString(raw.title, 'Без названия'),
    artist: asStringOrNull(raw.artist),
    album: asStringOrNull(raw.album),
    genre: asStringOrNull(raw.genre),
    year: asNumber(raw.year),
    coverUrl: asStringOrNull(raw.cover_url),
    duration: asNumber(raw.duration),
    startedAt: asStringOrNull(raw.started_at),
    elapsed: asNumber(raw.elapsed),
    progress: asNumber(raw.progress),
  };
}

function normalizePlaybackMode(value: unknown, fallback: PlaybackMode = 'playlist'): PlaybackMode {
  return value === 'auto' || value === 'playlist' ? value : fallback;
}

function normalizeEffectiveSource(raw: unknown): EffectiveSource | null {
  if (!isObject(raw)) return null;
  const kind = asString(raw.kind);
  if (!kind) return null;
  return {
    kind,
    playlistId: asStringOrNull(raw.playlist_id ?? raw.playlistId),
    name: asStringOrNull(raw.name),
    reason: asStringOrNull(raw.reason),
  };
}

function normalizeRepeatGovernedBy(value: unknown): RepeatGovernedBy {
  return value === 'playlist' || value === 'rotation' ? value : null;
}

function normalizeApplication(value: unknown): ApplicationState {
  if (value === 'applied' || value === 'pending' || value === 'error') return value;
  return 'saved';
}

function normalizePendingSource(raw: unknown): PendingSource | null {
  if (!isObject(raw)) return null;
  const playlistId = asStringOrNull(raw.playlist_id ?? raw.playlistId);
  if (!playlistId) return null;
  return {
    playlistId,
    mode: normalizePlaybackMode(raw.mode),
    requestedAt: asStringOrNull(raw.requested_at ?? raw.requestedAt),
    operationId: asStringOrNull(raw.operation_id ?? raw.operationId),
  };
}

function stationOperationFields(
  data: JsonObject,
): {
  operationId: string | null;
  phase: StationState['phase'];
  activeOperation: PlaybackOperation | null;
  lastOperation: PlaybackOperation | null;
  sync: StationSyncInfo | null;
} {
  const activeOperation = normalizePlaybackOperation(
    data.active_operation ?? data.activeOperation,
  );
  const lastOperation = normalizePlaybackOperation(
    data.last_operation ?? data.lastOperation,
  );
  const phaseRaw = asStringOrNull(data.phase);
  const phase =
    phaseRaw === 'accepted' ||
    phaseRaw === 'executing' ||
    phaseRaw === 'preparing_queue' ||
    phaseRaw === 'recovering' ||
    phaseRaw === 'confirmed' ||
    phaseRaw === 'failed' ||
    phaseRaw === 'unknown'
      ? phaseRaw
      : activeOperation?.phase ?? lastOperation?.phase ?? null;
  return {
    operationId:
      asStringOrNull(data.operation_id ?? data.operationId) ??
      activeOperation?.operationId ??
      lastOperation?.operationId ??
      null,
    phase,
    activeOperation,
    lastOperation,
    sync: normalizeStationSyncInfo(data.sync),
  };
}

function normalizeOverride(raw: unknown): OverrideInfo | null {
  if (!isObject(raw)) return null;
  return {
    id: asString(raw.id),
    kind: asString(raw.kind) || 'override',
    playlistId: asStringOrNull(raw.playlist_id ?? raw.playlistId),
    playlistName: asStringOrNull(raw.playlist_name ?? raw.playlistName),
    scope: asString(raw.scope),
    expiresAt: asStringOrNull(raw.expires_at ?? raw.expiresAt),
    active: asBoolean(raw.active, true),
    createdAt: asStringOrNull(raw.created_at ?? raw.createdAt),
    note: asStringOrNull(raw.note),
  };
}

function maintenanceActive(data: JsonObject): boolean {
  if (!isObject(data)) return false;
  const state = asStringOrNull(data.maintenance_state ?? data.maintenanceState);
  return (
    asBoolean(data.maintenance, false) ||
    (state !== null && state.toLowerCase() === 'maintenance')
  );
}

export function normalizeStationState(raw: unknown): StationState {
  const data = requireObject(raw, 'состояние станции');
  const state = isObject(data.state) ? data.state : data;
  const status = normalizeStatus(state.status);
  return {
    mode: normalizePlaybackMode(state.mode ?? state.playback_mode),
    selectedPlaylistId: asStringOrNull(state.selected_playlist_id),
    programPlaylistId: asStringOrNull(state.program_playlist_id),
    effectiveSource: normalizeEffectiveSource(
      state.effective_source ?? state.effectiveSource ?? state.source,
    ),
    pendingSource: normalizePendingSource(state.pending_source ?? state.pendingSource),
    override: normalizeOverride(state.override),
    desired: state.desired === 'stopped' ? 'stopped' : 'playing',
    status: status === 'unknown' ? 'unknown' : status,
    reason: asStringOrNull(state.reason),
    repeatGovernedBy: normalizeRepeatGovernedBy(state.repeat_governed_by),
    engineInstance: asStringOrNull(state.engine_instance),
    revision: asNumber(state.state_revision ?? state.revision) ?? 0,
    appliedRevision: asNumber(state.applied_revision),
    serverTime: asStringOrNull(
      state.server_time ?? state.serverTime ?? data.server_time ?? data.serverTime,
    ),
    notice: asStringOrNull(state.notice),
    diagnosticReason: asStringOrNull(state.diagnostic_reason),
    maintenance: maintenanceActive(state),
    maintenanceState: asStringOrNull(state.maintenance_state ?? state.maintenanceState),
    maintenanceSince: asStringOrNull(state.maintenance_since ?? state.maintenanceSince),
    maintenanceReason: asStringOrNull(state.maintenance_reason ?? state.maintenanceReason),
    ...stationOperationFields({
      ...data,
      ...(state !== data ? state : {}),
    }),
  };
}

function normalizeAudioReality(value: unknown): boolean | null {
  if (value === true || value === 1 || value === '1') return true;
  if (value === false || value === 0 || value === '0') return false;
  return null;
}

/** Фактическое состояние движка для админского обзора (STABILITY-05 §6.1). */
export function normalizeStationRuntimeStatus(raw: unknown): StationRuntimeStatus {
  const data = requireObject(raw, 'статус станции');
  const nestedStatus = isObject(data.status) ? data.status : isObject(data.station_status) ? data.station_status : null;
  const state = normalizeStatus(data.state ?? (isObject(data.status) ? data.status.state : data.status));
  const normalizedState: StationStatus = state === 'unknown' ? 'unknown' : state;
  const lastError =
    safeErrorText(asStringOrNull(data.last_error)) ??
    safeErrorText(asStringOrNull(data.engine_last_error));
  const lastErrorId =
    diagnosticIdFrom(data, 'last_error_id', 'engine_last_error_id', 'lastErrorId') ??
    (nestedStatus
      ? diagnosticIdFrom(nestedStatus, 'last_error_id', 'engine_last_error_id', 'lastErrorId')
      : null);
  const lastErrorCorrelationId =
    diagnosticIdFrom(data, 'last_error_correlation_id', 'engine_last_error_correlation_id', 'lastErrorCorrelationId') ??
    (nestedStatus
      ? diagnosticIdFrom(
          nestedStatus,
          'last_error_correlation_id',
          'engine_last_error_correlation_id',
          'lastErrorCorrelationId',
        )
      : null);
  return {
    state: normalizedState,
    status: normalizedState,
    label: asString(data.label, normalizedState),
    reason: asStringOrNull(data.reason),
    desired: data.desired === 'stopped' ? 'stopped' : 'playing',
    unitActive: asBoolean(data.unit_active),
    unitState: asStringOrNull(data.unit_state),
    mountPresent: asBoolean(data.mount_present),
    statsAvailable: asBoolean(data.stats_available),
    listeners: asNumber(data.listeners),
    bitrate: asNumber(data.bitrate),
    hasCurrent: asBoolean(data.has_current),
    currentDuration: asNumber(data.current_duration),
    sourceHasTracks: asBoolean(data.source_has_tracks),
    futureCount: Math.max(0, Math.trunc(asNumber(data.future_count) ?? 0)),
    audioReality: normalizeAudioReality(data.audio_reality),
    recoveryPending: asBoolean(data.recovery_pending),
    recoveryBlocked: asBoolean(data.recovery_blocked),
    maintenance: maintenanceActive(data),
    maintenanceState: asStringOrNull(data.maintenance_state ?? data.maintenanceState),
    maintenanceSince: asStringOrNull(data.maintenance_since ?? data.maintenanceSince),
    maintenanceReason: asStringOrNull(data.maintenance_reason ?? data.maintenanceReason),
    since: asStringOrNull(data.since),
    lastStart: asStringOrNull(data.last_start),
    lastError,
    lastErrorId,
    lastErrorCorrelationId,
    queue: isObject(data.queue) ? normalizeQueueSnapshot(data.queue) : null,
    stateRevision: asNumber(data.state_revision ?? data.stateRevision ?? data.revision),
    appliedRevision: asNumber(data.applied_revision ?? data.appliedRevision),
    serverTime: asStringOrNull(data.server_time ?? data.serverTime),
    ...stationOperationFields(data),
  };
}

function validIpv4Address(value: string): boolean {
  const parts = value.split('.');
  return parts.length === 4 && parts.every((part) =>
    /^(0|[1-9]\d{0,2})$/.test(part) && Number(part) <= 255);
}

export function normalizeOrigins(raw: unknown): PublicOrigin[] {
  const entries = new Map<string, PublicOrigin>();
  for (const item of requireArray(raw, 'адреса станции')) {
    const data = requireObject(item, 'адрес станции');
    const origin = requireString(data.origin, 'адрес станции');
    let parsed: URL;
    try { parsed = new URL(origin); } catch { throw contractError('адрес станции'); }
    const localHttp =
      parsed.protocol === 'http:' &&
      ['127.0.0.1', 'localhost', '[::1]', '::1'].includes(parsed.hostname) &&
      parsed.pathname === '/' && !parsed.search && !parsed.hash && !parsed.username && !parsed.password;
    const publicHttps =
      parsed.protocol === 'https:' &&
      !parsed.port &&
      parsed.hostname.includes('.') &&
      !/^[\d.]+$/.test(parsed.hostname);
    if ((!publicHttps && !localHttp) || parsed.origin !== origin || entries.has(origin)) {
      throw contractError('адрес станции');
    }
    const primaryFlag = typeof data.primary === 'boolean'
      ? data.primary
      : typeof data.reserve === 'boolean'
        ? (data.reserve ? false : null)
        : data.role === 'primary'
          ? true
          : data.role === 'reserve' || data.role === 'backup' || data.role === 'secondary'
            ? false
            : null;
    if (primaryFlag === null) throw contractError('адрес станции');
    const detail = isObject(data.detail) ? data.detail : {};
    const records = ['A', 'AAAA'].map((key) => {
      const record = detail[key];
      const status = isObject(record) ? record.status : null;
      const addresses = isObject(record) ? asArray(record.addresses) : [];
      return {
        name: key, status: asString(status),
        addresses: addresses.filter((value): value is string => typeof value === 'string' && /^[a-f\d:.]+$/i.test(value)),
      };
    });
    const observers = asArray(detail.observers).map((rawObserver) => {
      const observer = isObject(rawObserver) ? rawObserver : {};
      return {
        server: asStringOrNull(observer.server),
        records: ['A', 'AAAA'].map((key) => {
          const answer = observer[key];
          const addresses = isObject(answer) ? asArray(answer.addresses) : [];
          return {
            name: key,
            status: isObject(answer) ? asString(answer.status) : 'unknown',
            addresses: addresses.filter((value): value is string =>
              typeof value === 'string' && /^[a-f\d:.]+$/i.test(value)),
          };
        }),
      };
    });
    const https = isObject(detail.https) ? detail.https : {};
    const httpsChecked = isObject(detail.https);
    const expiry = asStringOrNull(https.certificate_expires_at);
    const certificateStatus = ORIGIN_CERTIFICATE_STATES.find(
      (value) => value === https.certificate_status,
    ) ?? null;
    const status = data.status;
    const originStatus: PublicOrigin['status'] =
      status === 'online' || status === 'dns_error' || status === 'https_error' ||
      status === 'page_error' || status === 'api_error' || status === 'degraded' ||
      status === 'offline' || status === 'stale'
        ? status
        : 'unknown';
    const rawPage = isObject(detail.page) ? detail.page : null;
    const rawApi = isObject(detail.api) ? detail.api : null;
    const rawPageStatus = rawPage
      ? ORIGIN_CHECK_STATES.find((value) => value === rawPage.status) ?? null
      : null;
    const rawApiStatus = rawApi
      ? ORIGIN_CHECK_STATES.find((value) => value === rawApi.status) ?? null
      : null;
    // Structured probes own their status codes. Legacy https codes are shown
    // only when the structured section is absent; they never make a snapshot
    // eligible as primary.
    const httpsStatusCode = rawApi ? asNumber(rawApi.http_status) : asNumber(https.http_status);
    const pageStatusCode = rawPage ? asNumber(rawPage.http_status) : asNumber(https.page_status);
    const pageState: OriginCheckStatus = rawPage
      ? (rawPageStatus === 'ok' && pageStatusCode !== 200 ? 'unknown' : rawPageStatus ?? 'unknown')
      : pageStatusCode === null ? 'unknown' : pageStatusCode === 200 ? 'ok' : 'http_error';
    const apiState: OriginCheckStatus = rawApi
      ? (rawApiStatus === 'ok' && httpsStatusCode !== 200 ? 'unknown' : rawApiStatus ?? 'unknown')
      : httpsStatusCode === null ? 'unknown' : httpsStatusCode === 200 ? 'ok' : 'http_error';
    const pageChecked = Boolean(rawPage)
      && rawPageStatus !== null
      && (rawPageStatus !== 'ok' || pageStatusCode === 200);
    const apiChecked = Boolean(rawApi)
      && rawApiStatus !== null
      && (rawApiStatus !== 'ok' || httpsStatusCode === 200);
    const rawDns = isObject(detail.dns) ? detail.dns : null;
    const rawDnsStatus = rawDns
      ? ORIGIN_DNS_STATES.find((value) => value === rawDns.status) ?? null
      : null;
    const localA = records.find((record) => record.name === 'A');
    const dnsStatus: OriginDnsStatus = rawDns
      ? (rawDnsStatus === 'ok' && rawDns.mismatch === true ? 'mismatch' : rawDnsStatus ?? 'unknown')
      : localA?.status === 'online' && localA.addresses.length > 0
        ? 'ok'
        : localA?.status === 'offline' ? 'mismatch'
          : 'unknown';
    const dnsChecked = rawDns !== null
      && rawDnsStatus !== null
      && typeof rawDns.mismatch === 'boolean';
    const dnsExpectedIpv4 = rawDns
      && typeof rawDns.expected_ipv4 === 'string'
      && validIpv4Address(rawDns.expected_ipv4)
      ? rawDns.expected_ipv4
      : null;

    const connectionFieldPresent = httpsChecked && 'connection_status' in https;
    const errorFieldPresent = httpsChecked && 'error' in https;
    const httpsErrorMalformed = errorFieldPresent
      && https.error !== null
      && https.error !== undefined
      && !ORIGIN_HTTPS_ERRORS.some((value) => value === https.error);
    const rawConnectionStatus: OriginConnectionStatus | null = connectionFieldPresent
      ? ORIGIN_CONNECTION_STATES.find((value) => value === https.connection_status) ?? null
      : httpsChecked
        ? (originStatus === 'https_error' ? 'error' : 'ok')
        : null;
    const connectionStatus = httpsErrorMalformed ? null : rawConnectionStatus;
    const connectionChecked =
      connectionFieldPresent
      && errorFieldPresent
      && !httpsErrorMalformed
      && rawConnectionStatus !== null;
    const httpsStatusChecked =
      httpsChecked && asNumber(https.http_status) === 200 && asNumber(https.page_status) === 200;
    const certificateChecked = httpsChecked && certificateStatus !== null;
    const httpsError = ORIGIN_HTTPS_ERRORS.find((value) => value === https.error) ?? null;
    entries.set(origin, {
      id: asString(data.id) || parsed.hostname, label: parsed.hostname,
      origin, primary: primaryFlag, status: originStatus,
      checkedAt: utcTimestamp(data.checked_at, 'дата проверки адреса'), records, observers,
      httpsChecked, httpsStatusCode,
      pageStatusCode,
      dnsChecked,
      pageChecked,
      apiChecked,
      connectionChecked,
      httpsStatusChecked,
      certificateChecked,
      connectionStatus,
      httpsError,
      dnsStatus,
      dnsExpectedIpv4,
      pageState,
      apiState,
      certificateExpiresAt: expiry && Number.isFinite(Date.parse(expiry)) ? expiry : null,
      certificateStatus,
      broadcast: normalizeOriginBroadcast(detail.broadcast),
    });
  }
  const list = [...entries.values()];
  if (list.length && list.filter((item) => item.primary).length !== 1) {
    throw contractError('основной адрес');
  }
  return list.sort((a, b) => Number(b.primary) - Number(a.primary));
}

function primaryFlagFromOriginItem(data: JsonObject): boolean | null {
  if (typeof data.primary === 'boolean') return data.primary;
  if (typeof data.reserve === 'boolean' && data.reserve) return false;
  if (typeof data.role === 'string') {
    const role = data.role.toLowerCase();
    if (role === 'primary' || role === 'main') return true;
    if (role === 'reserve' || role === 'backup' || role === 'secondary') return false;
  }
  return null;
}

function originEntryFromRoles(origin: string, primary: boolean): JsonObject {
  const host = origin.replace(/^https?:\/\//, '');
  return { id: host, label: host, origin, primary };
}

function rolesFromSource(source: JsonObject): OriginRoles | undefined {
  const roles = originRolesFromPayload(source);
  return roles.primary || roles.allowlist.length > 0 || roles.reserve.length > 0
    ? roles
    : undefined;
}

/**
 * Принимает и новые `origins`/`primary`/`reserve`/`allowlist`, и текущие
 * `public_origins` с явным флагом primary. Роль никогда не выводится из
 * порядка списка: только из явного DTO.
 */
function normalizeOriginsPayload(
  source: JsonObject,
  rawList: unknown,
  what: string,
): PublicOrigin[] {
  const roles = parseOriginPoolPayload(source);
  const derivePrimary = (origin: string): boolean | null => {
    if (roles.primary) return origin === roles.primary;
    if (roles.allowlist.length === 1 && roles.allowlist[0] === origin) return true;
    return null;
  };
  if (Array.isArray(rawList)) {
    const entries = rawList.map((item) => {
      if (typeof item === 'string') {
        const origin = normalizePublicOrigin(item);
        if (!origin) throw contractError(what);
        const primary = derivePrimary(origin);
        if (primary === null) throw contractError('основной адрес');
        return originEntryFromRoles(origin, primary);
      }
      const data = requireObject(item, what);
      let origin: string | null = null;
      if (data.origin !== undefined) {
        origin = normalizePublicOrigin(data.origin);
      } else {
        const candidate = data.url ?? data.href ??
          (isObject(data.urls) ? (data.urls.origin ?? data.urls.stream ?? data.urls.player) : undefined);
        if (candidate !== undefined) {
          origin = normalizePublicOrigin(candidate) ?? originFromServerUrl(candidate);
        }
      }
      const entryOrigin = origin ?? asString(data.origin);
      const explicit = primaryFlagFromOriginItem(data);
      const patched: JsonObject = origin && data.origin !== origin ? { ...data, origin } : data;
      if (explicit !== null) return patched;
      const primary = derivePrimary(entryOrigin);
      if (primary === null) return patched;
      return { ...patched, origin: data.origin ?? origin ?? entryOrigin, primary };
    });
    return normalizeOrigins(entries);
  }
  if (roles.present) {
    if (roles.origins.length === 0) return [];
    let primary = roles.primary;
    if (!primary && roles.origins.length === 1) primary = roles.origins[0] ?? null;
    if (!primary) throw contractError('основной адрес');
    return normalizeOrigins(
      roles.origins.map((origin) => originEntryFromRoles(origin, origin === primary)),
    );
  }
  return normalizeOrigins([]);
}

const ORIGIN_BROADCAST_STATES: readonly OriginBroadcastState[] = [
  'no_stations', 'on_air', 'stopped', 'unavailable', 'degraded', 'unknown',
];
const ORIGIN_CERTIFICATE_STATES: readonly OriginCertificateStatus[] = [
  'valid', 'expiring', 'expired', 'invalid', 'unknown',
];
const ORIGIN_CONNECTION_STATES: readonly OriginConnectionStatus[] = [
  'ok', 'error', 'timeout', 'unknown',
];
const ORIGIN_CHECK_STATES: readonly OriginCheckStatus[] = [
  'ok', 'http_error', 'invalid', 'unavailable', 'unknown',
];
const ORIGIN_DNS_STATES: readonly OriginDnsStatus[] = [
  'ok', 'mismatch', 'unconfigured', 'unknown',
];
const ORIGIN_HTTPS_ERRORS: readonly OriginHttpsError[] = [
  'certificate_expired', 'certificate_invalid', 'connection_failed', 'connection_timeout',
];

function normalizeBroadcastCount(value: unknown): number | null {
  if (typeof value !== 'number' || !Number.isFinite(value) || value < 0) return null;
  return Math.trunc(value);
}

function normalizeOriginBroadcast(raw: unknown): OriginBroadcast | null {
  if (!isObject(raw)) return null;
  const state = ORIGIN_BROADCAST_STATES.find((value) => value === raw.state) ?? 'unknown';
  const desired = raw.desired === 'playing' || raw.desired === 'stopped' ? raw.desired : null;
  const result: OriginBroadcast = {
    state,
    desired,
    status: asStringOrNull(raw.status),
    streamOk: typeof raw.stream_ok === 'boolean' ? raw.stream_ok : null,
  };
  if (['stations_total', 'on_air', 'stopped', 'unavailable', 'unknown'].some((key) => key in raw)) {
    result.stationsTotal = normalizeBroadcastCount(raw.stations_total);
    result.onAir = normalizeBroadcastCount(raw.on_air);
    result.stopped = normalizeBroadcastCount(raw.stopped);
    result.unavailable = normalizeBroadcastCount(raw.unavailable);
    result.unknown = normalizeBroadcastCount(raw.unknown);
  }
  return result;
}

/** The backend names the resolver; older stored observations have no server. */
export function observerServer(observer: PublicOrigin['observers'][number]): string | null {
  const value = (observer as { server?: unknown }).server;
  return typeof value === 'string' && value ? value : null;
}

function nullableBoolean(value: unknown): boolean | null {
  return typeof value === 'boolean' ? value : null;
}

function utcTimestamp(value: unknown, field: string): string | null {
  const timestamp = asStringOrNull(value);
  if (timestamp === null) return null;
  if (!/(?:Z|\+00:00)$/i.test(timestamp) || !Number.isFinite(Date.parse(timestamp))) {
    throw contractError(field);
  }
  return timestamp;
}

const REGISTRATION_STATES: readonly RegistrationState[] = [
  'unconfigured', 'no_data', 'attention', 'stale', 'not_required',
  'automatic', 'manual', 'unknown',
];

/** Optional extension fields must not break the card on an unexpected value. */
function optionalTimestamp(value: unknown): string | null {
  const text = asStringOrNull(value);
  return text && Number.isFinite(Date.parse(text)) ? text : null;
}

function normalizeRegistration(raw: unknown): DomainRegistration | null {
  if (!isObject(raw)) return null;
  return {
    domain: asStringOrNull(raw.domain),
    expiresAt: utcTimestamp(raw.expires_at, 'срок регистрации домена'),
    observedExpiresAt: optionalTimestamp(raw.observed_expires_at),
    neverExpires: nullableBoolean(raw.never_expires),
    autoRenew: nullableBoolean(raw.auto_renew),
    checkedAt: utcTimestamp(raw.checked_at, 'дата проверки регистрации'),
    lastSuccessAt: utcTimestamp(raw.last_success_at, 'последняя успешная проверка регистрации'),
    error: asStringOrNull(raw.error),
    // Optional fields of the extended worker DTO. Older snapshots omit them.
    errorCode: asStringOrNull(raw.error_code),
    state: REGISTRATION_STATES.find((value) => value === raw.state) ?? null,
    renewedUntil: optionalTimestamp(raw.renewed_until),
    renewalWindowDays: asNumber(raw.renewal_window_days),
    pending: raw.pending === true,
    chargeUnconfirmed: raw.charge_unconfirmed === true,
    warning: asStringOrNull(raw.warning),
  };
}

function normalizeHiddenPrimary(raw: unknown): HiddenPrimaryStatus | null {
  if (!isObject(raw)) return null;
  return {
    status: asStringOrNull(raw.status),
    serial: asStringOrNull(raw.serial),
    checkedAt: utcTimestamp(raw.checked_at, 'дата проверки исходной зоны'),
  };
}

const PROVIDER_STATES: readonly NonNullable<AuthoritativeDnsProvider['status']>[] = [
  'synchronized', 'pending', 'lagging', 'partial', 'undelegated', 'offline', 'unknown',
];

function normalizeProviderServer(raw: unknown): AuthoritativeDnsServer {
  const server = requireObject(raw, 'авторитетный DNS-сервер');
  return {
    name: asStringOrNull(server.name),
    status: asStringOrNull(server.status),
    serial: asStringOrNull(server.serial),
    checkedAt: utcTimestamp(server.checked_at, 'дата проверки DNS-сервера'),
    lastSuccessAt: utcTimestamp(server.last_success_at, 'последняя успешная проверка DNS-сервера'),
    reason: asStringOrNull(server.reason),
  };
}

function normalizeProvider(raw: unknown): AuthoritativeDnsProvider {
  const provider = requireObject(raw, 'DNS-провайдер');
  const delegated = nullableBoolean(provider.delegated);
  const rawStatus = provider.status;
  let status = PROVIDER_STATES.find((value) => value === rawStatus) ?? 'unknown';
  const servers = requireArray(provider.servers ?? [], 'DNS-серверы провайдера').map(normalizeProviderServer);
  // A green provider needs both an explicit healthy observation and delegation.
  if (status === 'synchronized') {
    if (delegated === false) {
      status = 'undelegated';
    } else if (delegated !== true || servers.length === 0 || servers.some((server) =>
      server.status !== 'online' || !server.checkedAt || !server.serial)) {
      status = 'unknown';
    }
  }
  return {
    name: asStringOrNull(provider.name),
    status,
    delegated,
    servers,
  };
}

function normalizeDelegation(raw: unknown): DomainDelegation | null {
  if (!isObject(raw)) return null;
  return {
    status: asStringOrNull(raw.status),
    ns: requireArray(raw.ns ?? [], 'NS родительского делегирования')
      .filter((value): value is string => typeof value === 'string'),
    dsPresent: nullableBoolean(raw.ds_present),
    checkedAt: utcTimestamp(raw.checked_at, 'дата проверки делегирования'),
  };
}

export function normalizeAdminOriginsStatus(raw: unknown): AdminOriginsStatus {
  const data = requireObject(raw, 'статус доменов');
  const providers = data.providers == null
    ? null
    : requireArray(data.providers, 'DNS-провайдеры').map(normalizeProvider);
  const rawOrigins = data.origins ?? data.public_origins ?? data.publicOrigins;
  if (rawOrigins === undefined && !parseOriginPoolPayload(data).present) {
    throw contractError('статус доменов');
  }
  const origins = normalizeOriginsPayload(data, rawOrigins, 'статус доменов');
  return {
    primaryId: asStringOrNull(data.primary_id),
    configOnly: nullableBoolean(data.config_only),
    origins,
    originRoles: originRolesFromPayload(data),
    registration: normalizeRegistration(data.registration),
    hiddenPrimary: normalizeHiddenPrimary(data.hidden_primary),
    providers,
    delegation: normalizeDelegation(data.delegation),
  };
}

function normalizeNowStation(raw: unknown): NowStation {
  const station = requireObject(raw, 'станция в now-playing');
  const status = normalizeStatus(station.status ?? station.broadcast_status ?? station.state);
  if (status === 'unknown' && station.status === undefined && station.state === undefined) {
    throw contractError('неизвестный статус станции');
  }
  const desired = station.desired === 'playing' ? 'playing' : 'stopped';
  const effectiveSource = normalizeEffectiveSource(
    station.effective_source ?? station.effectiveSource ?? station.source,
  );
  return {
    id: asStringOrNull(station.id ?? station.station_id),
    slug: asString(station.slug ?? station.station_slug ?? station.alias),
    name: asString(station.name, 'Vanilla Dream Radio'),
    description: asStringOrNull(station.description),
    genre: asStringOrNull(station.genre),
    streamName: asStringOrNull(station.stream_name ?? station.streamName),
    icon: asStringOrNull(station.icon ?? station.station_icon ?? station.logo_icon
      ?? (isObject(station.logo) ? station.logo.icon : null)),
    color: asStringOrNull(station.color ?? station.station_color ?? station.logo_color
      ?? (isObject(station.logo) ? station.logo.color : null)),
    visible: 'visible' in station ? asBoolean(station.visible, true) : true,
    status: status === 'unknown' ? 'unknown' : status,
    statusLabel: asStringOrNull(station.status_label),
    reason: asStringOrNull(station.reason),
    desired,
    publicOrigins: normalizeOriginsPayload(
      station,
      station.public_origins ?? station.publicOrigins ?? station.origins,
      'адрес станции',
    ),
    originRoles: rolesFromSource(station),
    streamUrl: asString(station.stream_url ?? station.streamUrl),
    m3uUrl: asString(station.m3u_url ?? station.m3uUrl),
    plsUrl: asString(station.pls_url ?? station.plsUrl),
    baseUrl: asString(station.base_url ?? station.baseUrl),
    bitrate: asNumber(station.bitrate),
    mode: normalizePlaybackMode(station.mode ?? station.playback_mode),
    programPlaylistId: asStringOrNull(station.program_playlist_id),
    effectiveSource,
    pendingSource: normalizePendingSource(station.pending_source ?? station.pendingSource),
    override: normalizeOverride(station.override),
    repeatGovernedBy: normalizeRepeatGovernedBy(station.repeat_governed_by),
    revision: asNumber(station.state_revision ?? station.revision) ?? 0,
    notice: asStringOrNull(station.notice),
    diagnosticReason: asStringOrNull(station.diagnostic_reason),
    maintenance: maintenanceActive(station),
    maintenanceState: asStringOrNull(station.maintenance_state ?? station.maintenanceState),
    maintenanceSince: asStringOrNull(station.maintenance_since ?? station.maintenanceSince),
    maintenanceReason: asStringOrNull(station.maintenance_reason ?? station.maintenanceReason),
  };
}

export function normalizeNowPlaying(raw: unknown): NowPlaying {
  const data = requireObject(raw, 'now-playing');
  const listeners = isObject(data.listeners) ? data.listeners : {};
  const nextSchedule = isObject(data.next_schedule_change) ? data.next_schedule_change : null;
  const nextTrackRaw = isObject(data.next_track) ? data.next_track : null;
  const sourceRaw = isObject(data.source) ? data.source : null;

  return {
    station: normalizeNowStation(data.station),
    track: normalizeNowTrack(data.track),
    source: sourceRaw
      ? {
          kind: asString(sourceRaw.kind),
          label: asString(sourceRaw.label, asString(sourceRaw.kind)),
          playlistId: asStringOrNull(sourceRaw.playlist_id),
          name: asStringOrNull(sourceRaw.name),
        }
      : null,
    listeners: {
      available: asBoolean(listeners.available),
      count: asNumber(listeners.count),
    },
    nextTrack: nextTrackRaw
      ? {
          id: asString(nextTrackRaw.id),
          title: asString(nextTrackRaw.title, 'Без названия'),
          artist: asStringOrNull(nextTrackRaw.artist),
          duration: asNumber(nextTrackRaw.duration),
        }
      : null,
    nextScheduleChange: nextSchedule
      ? { at: asString(nextSchedule.at), ruleName: asStringOrNull(nextSchedule.rule_name) }
      : null,
    statsAvailable: asBoolean(data.stats_available),
    queueRevision: asNumber(data.queue_revision),
    historyRevision: asNumber(data.history_revision),
    serverTime: asStringOrNull(data.server_time),
  };
}

export function remapPublicCoverUrl(
  value: string | null,
  baseUrl: string,
  publicOrigins: PublicOrigin[],
  targetOrigin: string,
): string | null {
  if (!value || !publicOrigins.some((origin) => origin.origin === targetOrigin)) return value;
  try {
    const url = new URL(value, baseUrl || targetOrigin);
    const allowed = publicOrigins.some((origin) => origin.origin === url.origin);
    const publicCover =
      url.pathname.startsWith('/api/public/cover/') ||
      url.pathname.startsWith('/api/public/playlist-cover/') ||
      /^\/api\/public\/stations\/[^/]+\/(?:cover|playlist-cover)\//.test(url.pathname);
    if (!allowed || !publicCover) return value;
    return targetOrigin + url.pathname + url.search;
  } catch {
    return value;
  }
}

export const SYSTEM_PLAYLIST_ID = 'library';
export const SYSTEM_PLAYLIST_NAME = 'Вся медиатека';
export const SYSTEM_PLAYLIST_DESCRIPTION = 'Все треки медиатеки. Обновляется автоматически.';

export function normalizePlaylist(raw: unknown): Playlist {
  const data = requireObject(raw, 'плейлист');
  const id = requireString(data.id, 'id плейлиста');
  const system = id === SYSTEM_PLAYLIST_ID || asBoolean(data.system);
  const repeat = data.repeat_mode;
  const coverUrl = asStringOrNull(data.cover_url);
  const coverKindRaw = asString(data.cover_kind);
  const coverKind =
    coverKindRaw === 'custom' || coverKindRaw === 'auto' || coverKindRaw === 'none'
      ? coverKindRaw
      : coverUrl
        ? 'auto'
        : 'none';
  return {
    id,
    name: system ? SYSTEM_PLAYLIST_NAME : requireString(data.name, 'название плейлиста'),
    description: system
      ? asStringOrNull(data.description) ?? SYSTEM_PLAYLIST_DESCRIPTION
      : asStringOrNull(data.description),
    system,
    coverUrl,
    coverKind,
    trackCount: requireNumber(data.track_count, 'track_count плейлиста'),
    duration: requireNumber(data.duration, 'duration плейлиста'),
    shuffle: asBoolean(data.shuffle),
    repeatMode: repeat === 'all' || repeat === 'one' ? repeat : 'none',
    createdAt: asStringOrNull(data.created_at),
    updatedAt: asStringOrNull(data.updated_at),
    pendingDeleteCount: asNumber(data.pending_delete_count),
    repeatGovernedBy: normalizeRepeatGovernedBy(data.repeat_governed_by),
  };
}

export function normalizePlaylistDetail(raw: unknown): PlaylistDetail {
  const data = requireObject(raw, 'деталь плейлиста');
  const playlistRaw = requireObject(data.playlist, 'playlist в детали плейлиста');
  const playlist = normalizePlaylist(playlistRaw);
  const rawTracks = playlistRaw.tracks ?? data.tracks;
  if (!Array.isArray(rawTracks)) throw contractError('треки в детали плейлиста');
  const tracks = rawTracks.map((item) => {
    const track = normalizeTrack(isObject(item) && isObject(item.track) ? item.track : item);
    if (!track) throw contractError('трек в детали плейлиста');
    return track;
  });
  const tracksTotal = asNumber(playlistRaw.tracks_total ?? data.tracks_total) ?? tracks.length;
  return { playlist, tracks, tracksTotal };
}

export function normalizeAddTracksResult(raw: unknown): AddTracksResult {
  const data = requireObject(raw, 'результат добавления треков');
  return {
    added: requireNumber(data.added, 'added'),
    skipped: requireNumber(data.skipped, 'skipped'),
    unavailable: requireNumber(data.unavailable, 'unavailable'),
    playlist: normalizePlaylist(data.playlist),
    application: 'application' in data ? normalizeApplication(data.application) : null,
    inCurrentCycle: asBoolean(data.in_current_cycle),
    engineSynced: 'engine_synced' in data ? asBoolean(data.engine_synced) : null,
    stateRevision: asNumber(data.state_revision),
    appliedRevision: asNumber(data.applied_revision),
    error: asStringOrNull(data.error) ?? asStringOrNull(data.engine_sync_error),
  };
}

export function normalizeRemoveTrackResult(raw: unknown): RemoveTrackResult {
  const data = requireObject(raw, 'результат удаления трека');
  return {
    removed: asBoolean(data.removed),
    playlist: normalizePlaylist(data.playlist),
    application: 'application' in data ? normalizeApplication(data.application) : null,
    engineSynced: 'engine_synced' in data ? asBoolean(data.engine_synced) : null,
    stateRevision: asNumber(data.state_revision),
    appliedRevision: asNumber(data.applied_revision),
    error: asStringOrNull(data.error) ?? asStringOrNull(data.engine_sync_error),
  };
}

export function normalizeTrackIds(raw: unknown): TrackIdPage {
  const data = requireObject(raw, 'список id треков');
  const ids = requireArray(data.ids, 'ids').map((id) => requireString(id, 'id трека'));
  return {
    ids: Array.from(new Set(ids)),
    total: requireNumber(data.total, 'total id треков'),
  };
}

/* ------------------------------------------------------------------ */
/* Загрузка музыки (VD-RADIO-MEDIA-02)                                 */
/* ------------------------------------------------------------------ */

function normalizeComparison(raw: unknown, what: string): TrackComparison {
  const data = requireObject(raw, what);
  const source = isObject(data.track) ? data.track : data;
  return {
    id: asStringOrNull(source.id),
    title: asStringOrNull(source.title),
    artist: asStringOrNull(source.artist),
    album: asStringOrNull(source.album),
    duration: asNumber(source.duration),
    size: asNumber(source.size),
    bitrate: asNumber(source.bitrate),
    coverUrl: asStringOrNull(source.cover_url ?? source.coverUrl),
  };
}

function normalizePendingMatches(raw: unknown, fallback: DuplicateKind | null): PendingMatch[] {
  if (raw === undefined || raw === null) return [];
  const list = requireArray(raw, 'совпадения файла');
  return list.map((entry) => {
    const data = requireObject(entry, 'совпадение файла');
    const kind =
      normalizeDuplicateKind(data.duplicate_kind) ??
      normalizeDuplicateKind(data.reason) ??
      normalizeDuplicateKind(data.kind) ??
      fallback;
    if (!kind) throw contractError('причина совпадения');
    return { kind, track: normalizeComparison(data, 'трек в совпадении') };
  });
}

function normalizeDecision(value: unknown): DecisionAction | null {
  return value === 'save' || value === 'skip' || value === 'replace' ? value : null;
}

function normalizePendingUpload(raw: unknown): PendingUpload {
  const data = requireObject(raw, 'ожидающий решения файл');
  const id = requireString(data.id, 'id ожидающего файла');
  const reason = normalizeDuplicateKind(data.reason);
  const metadataRaw = data.metadata;
  const metadata =
    metadataRaw === undefined || metadataRaw === null
      ? null
      : normalizeComparison(metadataRaw, 'метаданные нового файла');
  return {
    id,
    reason,
    metadata,
    matches: normalizePendingMatches(data.matches, reason),
    decision: normalizeDecision(data.decision),
  };
}

const ITEM_STATE_ALIASES: Record<string, UploadItemState> = {
  queued: 'queued',
  waiting: 'queued',
  uploading: 'uploading',
  processing: 'processing',
  added: 'added',
  pending: 'pending',
  pending_decision: 'pending',
  needs_decision: 'pending',
  saved: 'saved',
  duplicate: 'saved',
  replaced: 'replaced',
  skipped: 'skipped',
  cancelled: 'cancelled',
  canceled: 'cancelled',
  error: 'error',
  failed: 'error',
};

function normalizeItemState(value: unknown): UploadItemState {
  const state = ITEM_STATE_ALIASES[asString(value)];
  if (!state) throw contractError('состояние файла загрузки');
  return state;
}

function normalizeBatchStatus(value: unknown): UploadBatchStatus {
  const status = asString(value);
  switch (status) {
    case 'uploading':
    case 'processing':
    case 'pending':
    case 'done':
    case 'cancelled':
    case 'error':
      return status;
    case 'queued':
    case 'active':
      return 'uploading';
    case 'completed':
    case 'finished':
      return 'done';
    case 'canceled':
      return 'cancelled';
    case 'failed':
      return 'error';
    default:
      throw contractError('состояние пакета загрузки');
  }
}

function normalizeBatchCounts(raw: unknown): UploadBatchCounts {
  const data = requireObject(raw, 'счётчики загрузки');
  return {
    added: requireNumber(data.added, 'added загрузки'),
    replaced: asNumber(data.replaced) ?? 0,
    pending: requireNumber(data.pending, 'pending загрузки'),
    skipped: requireNumber(data.skipped, 'skipped загрузки'),
    errors: requireNumber(data.errors, 'errors загрузки'),
  };
}

function normalizeReplaceCandidate(raw: unknown): ReplaceCandidate | null {
  if (!isObject(raw)) return null;
  const source = isObject(raw.track) ? raw.track : raw;
  const id = asStringOrNull(source.id);
  if (!id) return null;
  return {
    id,
    title: asStringOrNull(source.title),
    artist: asStringOrNull(source.artist),
    album: asStringOrNull(source.album),
    duration: asNumber(source.duration),
    size: asNumber(source.size),
    bitrate: asNumber(source.bitrate),
    coverUrl: asStringOrNull(source.cover_url ?? source.coverUrl),
    isDuplicate: asBoolean(source.is_duplicate ?? source.isDuplicate),
  };
}

function normalizeReplaceCandidates(raw: unknown, matches: PendingMatch[]): ReplaceCandidate[] {
  if (Array.isArray(raw)) {
    return raw
      .map(normalizeReplaceCandidate)
      .filter((candidate): candidate is ReplaceCandidate => candidate !== null);
  }
  // Совместимость со старым ответом без MEDIA-03: цели берём из совпадений.
  return matches
    .filter((match) => match.track.id !== null)
    .map((match) => ({
      id: match.track.id as string,
      title: match.track.title,
      artist: match.track.artist,
      album: match.track.album,
      duration: match.track.duration,
      size: match.track.size,
      bitrate: match.track.bitrate,
      coverUrl: match.track.coverUrl,
      isDuplicate: false,
    }));
}

function normalizeBatchItem(raw: unknown, fallback: DuplicateKind | null): UploadBatchItem {
  const data = requireObject(raw, 'файл пакета загрузки');
  const id = requireString(data.id, 'id файла загрузки');
  const state = normalizeItemState(data.state);
  const reason = normalizeDuplicateKind(data.reason) ?? fallback;
  const metadataRaw = data.metadata;
  const matches = normalizePendingMatches(data.matches, reason);
  const identical = asBoolean(data.identical);
  const replaceCandidates = normalizeReplaceCandidates(data.replace_candidates, matches);
  const canReplace =
    data.can_replace === undefined
      ? replaceCandidates.length > 0 && !identical
      : asBoolean(data.can_replace);
  const targetRaw = data.replace_target;
  return {
    id,
    filename: requireString(data.filename, 'имя файла загрузки'),
    size: asNumber(data.size),
    state,
    reason,
    metadata:
      metadataRaw === undefined || metadataRaw === null
        ? null
        : normalizeComparison(metadataRaw, 'метаданные файла загрузки'),
    matches,
    decision: normalizeDecision(data.decision),
    decisionTarget: asStringOrNull(data.decision_target),
    error: asStringOrNull(data.error),
    canReplace,
    identical,
    replaceTarget:
      targetRaw === undefined || targetRaw === null ? null : normalizeReplaceCandidate(targetRaw),
    replaceCandidates,
  };
}

export function normalizeUploadBatch(raw: unknown): UploadBatch {
  const data = requireObject(raw, 'состояние загрузки');
  const batch = isObject(data.batch) ? data.batch : data;
  const total = requireNumber(batch.total, 'total загрузки');
  const itemsRaw = requireArray(batch.items, 'items загрузки');
  return {
    id: requireString(batch.id, 'id пакета загрузки'),
    status: normalizeBatchStatus(batch.status),
    total,
    counts: normalizeBatchCounts(batch.counts),
    items: itemsRaw.map((item) => normalizeBatchItem(item, null)),
  };
}

export function normalizeUploadResponse(raw: unknown): UploadResponse {
  const data = requireObject(raw, 'результат загрузки файла');
  const status = asString(data.status);
  const batchId = requireString(data.batch_id, 'batch_id');
  const meta = {
    application: 'application' in data ? normalizeApplication(data.application) : null,
    inCurrentCycle: asBoolean(data.in_current_cycle),
    engineSynced: 'engine_synced' in data ? asBoolean(data.engine_synced) : null,
    stateRevision: asNumber(data.state_revision),
    appliedRevision: asNumber(data.applied_revision),
  };
  if (status === 'added') {
    const track = normalizeTrack(data.track);
    if (!track) throw contractError('добавленный трек');
    return { status: 'added', track, batchId, ...meta };
  }
  if (status === 'pending') {
    return {
      status: 'pending',
      pending: normalizePendingUpload(data.pending),
      batchId,
      ...meta,
    };
  }
  throw contractError('статус загрузки файла');
}

/* ------------------------------------------------------------------ */
/* Экспорт (VD-RADIO-MEDIA-02)                                         */
/* ------------------------------------------------------------------ */

const EXPORT_STATES: readonly ExportJobState[] = [
  'queued',
  'preparing',
  'ready',
  'downloading',
  'cancelled',
  'error',
];

export function normalizeExportJob(raw: unknown): ExportJob {
  const data = requireObject(raw, 'задание экспорта');
  const job = isObject(data.job) ? data.job : data;
  const state = asString(job.state) as ExportJobState;
  if (!EXPORT_STATES.includes(state)) throw contractError('состояние экспорта');
  const processed = requireNumber(job.processed, 'processed экспорта');
  const total = requireNumber(job.total, 'total экспорта');
  const archiveRaw = job.archive;
  let archive: ExportJob['archive'] = null;
  if (archiveRaw !== undefined && archiveRaw !== null) {
    const archiveData = requireObject(archiveRaw, 'архив экспорта');
    archive = {
      name: requireString(archiveData.name, 'имя архива'),
      size: requireNumber(archiveData.size, 'размер архива'),
    };
  }
  const progress = asNumber(job.progress);
  // Контракт не фиксирует шкалу progress: принимаем и долю, и проценты.
  const normalizedProgress =
    progress === null ? null : progress > 1 ? progress / 100 : progress;
  return {
    id: requireString(job.id, 'id задания экспорта'),
    state,
    processed,
    total,
    progress:
      normalizedProgress !== null
        ? Math.min(1, Math.max(0, normalizedProgress))
        : total > 0
          ? Math.min(1, Math.max(0, processed / total))
          : 0,
    archive,
    error: asStringOrNull(job.error),
    expiresAt: asStringOrNull(job.expires_at),
  };
}

function normalizeExportFile(raw: unknown): ExportFile {
  const data = requireObject(raw, 'файл экспорта');
  return {
    trackId: requireString(data.track_id, 'track_id файла экспорта'),
    name: requireString(data.name, 'имя файла экспорта'),
    size: requireNumber(data.size, 'размер файла экспорта'),
    url: requireString(data.url, 'url файла экспорта'),
  };
}

export function normalizeExportCreateResult(raw: unknown): ExportCreateResult {
  const data = requireObject(raw, 'создание экспорта');
  if (data.files !== undefined) {
    return {
      kind: 'files',
      files: requireArray(data.files, 'files экспорта').map(normalizeExportFile),
    };
  }
  if (isObject(data.job)) {
    return { kind: 'job', job: normalizeExportJob({ job: data.job }) };
  }
  throw contractError('ответ создания экспорта');
}

function minutesToClock(value: number | null): string | null {
  if (value === null) return null;
  const normalized = ((Math.trunc(value) % 1440) + 1440) % 1440;
  return `${String(Math.floor(normalized / 60)).padStart(2, '0')}:${String(normalized % 60).padStart(2, '0')}`;
}

function normalizeScheduleRule(raw: unknown): ScheduleRule | null {
  if (!isObject(raw)) return null;
  const id = asString(raw.id);
  if (!id) return null;
  const daysRaw = raw.days;
  let days: number[] = [];
  if (Array.isArray(daysRaw)) {
    days = daysRaw
      .map((day) => (typeof day === 'number' ? day : Number.parseInt(asString(day), 10)))
      .filter((day) => Number.isInteger(day) && day >= 0 && day <= 6);
  } else if (typeof daysRaw === 'string') {
    days = daysRaw
      .split(/[,\s]+/)
      .map((day) => Number.parseInt(day, 10))
      .filter((day) => Number.isInteger(day) && day >= 0 && day <= 6);
  }
  const start =
    asString(raw.start) || minutesToClock(asNumber(raw.start_min)) || '00:00';
  const end = asString(raw.end) || minutesToClock(asNumber(raw.end_min)) || '00:00';
  return {
    id,
    name: asString(raw.name, 'Без названия'),
    playlistId: asStringOrNull(raw.playlist_id),
    useRotation: asBoolean(raw.use_rotation),
    rotation: Math.max(0, Math.trunc(asNumber(raw.rotation) ?? 1)),
    days,
    start,
    end,
    enabled: asBoolean(raw.enabled, true),
    priority: Math.trunc(asNumber(raw.priority) ?? 0),
    transition: asString(raw.transition, 'after_track'),
  };
}

function normalizeRotationItem(raw: unknown, index: number): RotationItem | null {
  if (!isObject(raw)) return null;
  const nestedPlaylist = isObject(raw.playlist) ? raw.playlist : null;
  const playlistId = asString(raw.playlist_id ?? nestedPlaylist?.id);
  if (!playlistId) return null;
  return {
    id: asStringOrNull(raw.id),
    playlistId,
    playlistName: asStringOrNull(raw.playlist_name ?? nestedPlaylist?.name),
    enabled: asBoolean(raw.enabled, true),
    trackCount: Math.max(1, Math.trunc(asNumber(raw.track_count) ?? 1)),
    position: Math.trunc(asNumber(raw.position) ?? index),
  };
}

function normalizeQueueItem(raw: unknown): QueueItem {
  const data = requireObject(raw, 'элемент очереди');
  const id = asString(data.id) || asString(data.position_id);
  if (!id) throw contractError('id/position_id элемента очереди');
  const trackRaw = data.track;
  const track = normalizeTrack(trackRaw);
  if (!track) throw contractError('трек элемента очереди');
  const source = isObject(data.source) ? data.source : null;
  const sourceText = typeof data.source === 'string' ? data.source : null;
  return {
    id,
    position: asNumber(data.position),
    track,
    sourceKind: source
      ? asStringOrNull(source.kind)
      : sourceText ?? asStringOrNull(data.source_kind),
    sourceLabel: source
      ? asStringOrNull(source.label ?? source.name)
      : asStringOrNull(data.source_label) ?? sourceText,
    prepared: asBoolean(data.prepared),
    manual: asBoolean(data.manual),
    estimatedStart: asStringOrNull(data.estimated_start),
  };
}

function normalizePassRemainderItem(raw: unknown): PassRemainderItem | null {
  if (!isObject(raw)) return null;
  const track = normalizeTrack(isObject(raw.track) ? raw.track : raw);
  if (!track) return null;
  return { trackId: asString(raw.track_id) || track.id, track };
}

/**
 * Read-only projection of the actual pass remainder. Accepts both the
 * dedicated paginated endpoint ({total, offset, limit, items}) and the first
 * page embedded in the queue snapshot.
 */
export function normalizePassRemainder(raw: unknown): PassRemainder {
  const data = requireObject(raw, 'остаток прохода');
  const items = (Array.isArray(data.items) ? data.items : [])
    .map(normalizePassRemainderItem)
    .filter((item): item is PassRemainderItem => item !== null);
  const limit = asNumber(data.limit);
  return {
    sourceKey: asStringOrNull(data.source_key ?? data.sourceKey),
    cycle: Math.max(0, Math.trunc(asNumber(data.cycle) ?? 0)),
    repeatOne: asBoolean(data.repeat_one ?? data.repeatOne),
    total: Math.max(0, Math.trunc(asNumber(data.total) ?? items.length)),
    offset: Math.max(0, Math.trunc(asNumber(data.offset) ?? 0)),
    limit: limit === null ? null : Math.max(0, Math.trunc(limit)),
    items,
  };
}

export function normalizeQueueSnapshot(raw: unknown): QueueSnapshot {
  const data = requireObject(raw, 'очередь');
  const itemsRaw = requireArray(data.items, 'items очереди');
  const currentRaw = data.current;
  const current =
    currentRaw === null || currentRaw === undefined ? null : normalizeQueueItem(currentRaw);
  const items = itemsRaw.map(normalizeQueueItem);
  return {
    current,
    items,
    depth: asNumber(data.depth),
    stateRevision: asNumber(data.state_revision),
    engineSynced: 'engine_synced' in data ? asBoolean(data.engine_synced) : null,
    appliedRevision: asNumber(data.applied_revision),
    shuffled: asNumber(data.shuffled),
    removed: asNumber(data.removed),
    remainder: isObject(data.remainder) ? normalizePassRemainder(data.remainder) : null,
  };
}

const SERVICE_LABELS: Record<string, string> = {
  icecast: 'Icecast',
  liquidsoap: 'Liquidsoap',
  api: 'Backend',
};

const SERVICE_STATE_LABELS: Record<ServiceInfo['state'], string> = {
  active: 'Работает',
  inactive: 'Остановлена',
  failed: 'Ошибка',
  starting: 'Запускается',
  unknown: 'Неизвестно',
};

function serviceIdFromUnit(unit: string | null): string | null {
  if (!unit) return null;
  if (unit.includes('icecast')) return 'icecast';
  if (unit.includes('liquidsoap')) return 'liquidsoap';
  if (unit.includes('api')) return 'api';
  return null;
}

function normalizeServiceState(value: unknown): ServiceInfo['state'] {
  switch (value) {
    case 'active':
    case 'running':
    case 'on':
      return 'active';
    case 'inactive':
    case 'stopped':
    case 'off':
    case 'false':
      return 'inactive';
    case 'failed':
    case 'error':
      return 'failed';
    case 'starting':
    case 'pending':
    case 'activating':
      return 'starting';
    default:
      return 'unknown';
  }
}

function normalizeService(
  raw: unknown,
  fallbackStart: string | null,
  fallbackError: string | null,
  fallbackErrorId: string | null = null,
  fallbackErrorCorrelationId: string | null = null,
): ServiceInfo {
  const data = requireObject(raw, 'служба');
  const unit = asStringOrNull(data.unit);
  const id = asString(data.id) || serviceIdFromUnit(unit);
  if (!id) throw contractError('id/unit службы');
  const state = normalizeServiceState(data.state);
  const label = asString(data.label ?? data.name) || SERVICE_LABELS[id] || id;
  const stateLabel =
    asString(data.state_label) ||
    SERVICE_STATE_LABELS[state];
  const engineFallback = id === 'liquidsoap';
  return {
    id,
    unit,
    label,
    state,
    stateLabel,
    detail: asStringOrNull(data.detail),
    lastStart: asStringOrNull(data.last_start) ?? (engineFallback ? fallbackStart : null),
    lastError: safeErrorText(asStringOrNull(data.last_error)) ??
      (engineFallback ? safeErrorText(fallbackError) : null),
    lastErrorId:
      diagnosticIdFrom(data, 'last_error_id', 'lastErrorId', 'engine_last_error_id') ??
      (engineFallback ? fallbackErrorId : null),
    lastErrorCorrelationId:
      diagnosticIdFrom(
        data,
        'last_error_correlation_id',
        'lastErrorCorrelationId',
        'engine_last_error_correlation_id',
      ) ?? (engineFallback ? fallbackErrorCorrelationId : null),
  };
}

export function normalizeServices(raw: unknown): ServiceInfo[] {
  const data = requireObject(raw, 'службы');
  const list = requireArray(data.services, 'services');
  const fallbackStart = asStringOrNull(data.last_start);
  const fallbackError = safeErrorText(asStringOrNull(data.last_error));
  const fallbackErrorId = diagnosticIdFrom(data, 'last_error_id', 'engine_last_error_id');
  const fallbackErrorCorrelationId = diagnosticIdFrom(
    data,
    'last_error_correlation_id',
    'engine_last_error_correlation_id',
  );
  return list.map((item) =>
    normalizeService(
      item,
      fallbackStart,
      fallbackError,
      fallbackErrorId,
      fallbackErrorCorrelationId,
    ),
  );
}

export function normalizeStorage(raw: unknown): StorageInfo {
  const data = requireObject(raw, 'хранилище');
  return {
    tracks: requireNumber(data.tracks, 'tracks хранилища'),
    bytes: requireNumber(data.bytes, 'bytes хранилища'),
    coverBytes: asNumber(data.cover_bytes) ?? 0,
    dbBytes: asNumber(data.db_bytes) ?? 0,
    freeBytes: requireNumber(data.free_bytes, 'free_bytes хранилища'),
    totalBytes: requireNumber(data.total_bytes, 'total_bytes хранилища'),
    limitGb: asNumber(data.limit_gb) ?? 0,
  };
}

/* ------------------------------------------------------------------ */
/* Квантовое перемешивание: подключение ANU                            */
/* ------------------------------------------------------------------ */

const RANDOMNESS_STATES: readonly RandomnessState[] = [
  'not_configured',
  'unknown',
  'connected',
  'auth_error',
  'rate_limited',
  'temporarily_unavailable',
  'error',
  'quota_exhausted',
];

const ANU_KEY_STATUSES: readonly AnuKeyStatus[] = [
  'connected',
  'not_configured',
  'key_rejected',
  'unknown',
];

const ANU_AVAILABILITIES: readonly AnuAvailability[] = [
  'active_connected',
  'quota_exhausted',
  'rate_limited',
  'temporarily_unavailable',
  'key_rejected',
  'not_configured',
  'unknown',
];

const ANU_SOURCE_LABELS: Record<RandomnessSource, string> = {
  anu: 'ANU Quantum Numbers',
  lfdr: 'LfDR',
  local: 'SystemRandom',
};

function normalizeRandomnessQuota(raw: unknown): RandomnessQuota | null {
  if (!isObject(raw)) return null;
  const limit = Math.max(0, asNumber(raw.limit) ?? 0);
  const used = Math.max(0, asNumber(raw.used) ?? 0);
  const remainingRaw = asNumber(raw.remaining);
  const remaining = remainingRaw !== null ? Math.max(0, remainingRaw) : Math.max(0, limit - used);
  const ratioRaw = asNumber(raw.fill_ratio ?? raw.fillRatio);
  const fillRatio =
    ratioRaw !== null
      ? Math.min(1, Math.max(0, ratioRaw))
      : limit > 0
        ? Math.min(1, Math.max(0, used / limit))
        : 0;
  const percentRaw = asNumber(raw.fill_percent ?? raw.fillPercent);
  const fillPercent =
    percentRaw !== null
      ? Math.min(100, Math.max(0, Math.round(percentRaw)))
      : Math.round(fillRatio * 100);
  return {
    provider: asStringOrNull(raw.provider),
    scope: asStringOrNull(raw.scope),
    scopeMode: asStringOrNull(raw.scope_mode ?? raw.scopeMode),
    perStation: asBoolean(raw.per_station ?? raw.perStation),
    shared: asBoolean(raw.shared),
    authoritative: asBoolean(raw.authoritative),
    limit,
    used,
    remaining,
    fillRatio,
    fillPercent,
    month: asString(raw.month),
    persisted: asBoolean(raw.persisted),
    period: asStringOrNull(raw.period),
    periodTimezone: asStringOrNull(raw.period_timezone ?? raw.periodTimezone),
    periodStart: asStringOrNull(raw.period_start ?? raw.periodStart),
    resetAt: asStringOrNull(raw.reset_at ?? raw.resetAt),
  };
}

function normalizeAnuKeyStatus(
  value: unknown,
  configured: boolean,
  state: string,
): AnuKeyStatus {
  const raw = asString(value).toLowerCase();
  if (ANU_KEY_STATUSES.includes(raw as AnuKeyStatus)) return raw as AnuKeyStatus;
  if (!configured) return 'not_configured';
  if (state === 'auth_error') return 'key_rejected';
  if (state === 'connected') return 'connected';
  return 'unknown';
}

function normalizeAnuAvailability(
  value: unknown,
  configured: boolean,
  state: string,
  quota: RandomnessQuota | null,
): AnuAvailability {
  const raw = asString(value).toLowerCase();
  if (ANU_AVAILABILITIES.includes(raw as AnuAvailability)) return raw as AnuAvailability;
  if (!configured) return 'not_configured';
  if (quota && quota.limit > 0 && quota.remaining <= 0) return 'quota_exhausted';
  switch (state) {
    case 'connected':
      return 'active_connected';
    case 'quota_exhausted':
      return 'quota_exhausted';
    case 'rate_limited':
      return 'rate_limited';
    case 'auth_error':
      return 'key_rejected';
    case 'temporarily_unavailable':
    case 'error':
    case 'unavailable':
      return 'temporarily_unavailable';
    case 'not_configured':
      return 'not_configured';
    default:
      return 'unknown';
  }
}

function normalizeAnuSourceAvailability(
  raw: unknown,
  fallbackSource: string,
  fallbackLabel: string,
): AnuSourceAvailability | null {
  if (!isObject(raw)) return null;
  const configured = asBoolean(raw.configured);
  const state = asString(raw.state, configured ? 'unknown' : 'not_configured');
  const availabilityRaw = asStringOrNull(raw.availability ?? raw.source_availability);
  const availability =
    availabilityRaw && ANU_AVAILABILITIES.includes(availabilityRaw as AnuAvailability)
      ? availabilityRaw
      : normalizeAnuAvailability(undefined, configured, state, null);
  const keyRaw = asStringOrNull(raw.key_status ?? raw.keyStatus);
  return {
    source: asString(raw.source, fallbackSource),
    label: asString(raw.label, fallbackLabel),
    configured,
    state,
    availability,
    bufferedBytes: asNumber(raw.buffered_bytes ?? raw.bufferedBytes) ?? 0,
    lastError: asStringOrNull(raw.last_error ?? raw.lastError),
    lastErrorAt: asStringOrNull(raw.last_error_at ?? raw.lastErrorAt),
    lastSuccessAt: asStringOrNull(raw.last_success_at ?? raw.lastSuccessAt),
    lastUsedAt: asStringOrNull(raw.last_used_at ?? raw.lastUsedAt),
    keyStatus: keyRaw
      ? normalizeAnuKeyStatus(keyRaw, configured, state)
      : null,
  };
}

function normalizeAnuSources(raw: unknown): AnuSources | null {
  if (!isObject(raw)) return null;
  const anu = normalizeAnuSourceAvailability(raw.anu, 'anu', ANU_SOURCE_LABELS.anu);
  const lfdr = normalizeAnuSourceAvailability(raw.lfdr, 'lfdr', ANU_SOURCE_LABELS.lfdr);
  if (!anu && !lfdr) return null;
  const localRaw = isObject(raw.local) ? raw.local : null;
  const local: AnuSourceAvailability = localRaw
    ? (normalizeAnuSourceAvailability(localRaw, 'local', ANU_SOURCE_LABELS.local) as AnuSourceAvailability)
    : {
        source: 'local',
        label: ANU_SOURCE_LABELS.local,
        configured: true,
        state: 'available',
        availability: 'available',
        bufferedBytes: 0,
        lastError: null,
        lastErrorAt: null,
        lastSuccessAt: null,
        lastUsedAt: null,
        keyStatus: null,
      };
  const empty = (source: RandomnessSource): AnuSourceAvailability => ({
    source,
    label: ANU_SOURCE_LABELS[source],
    configured: false,
    state: 'not_configured',
    availability: 'not_configured',
    bufferedBytes: 0,
    lastError: null,
    lastErrorAt: null,
    lastSuccessAt: null,
    lastUsedAt: null,
    keyStatus: null,
  });
  return { anu: anu ?? empty('anu'), lfdr: lfdr ?? empty('lfdr'), local };
}

function normalizeRandomnessSource(raw: unknown, what: string): RandomnessSourceStatus {
  const data = requireObject(raw, what);
  const configured = asBoolean(data.configured);
  const stateRaw = asString(data.state);
  const state = RANDOMNESS_STATES.includes(stateRaw as RandomnessState)
    ? (stateRaw as RandomnessState)
    : configured
      ? 'unknown'
      : 'not_configured';
  const availabilityRaw = asStringOrNull(data.availability);
  const availability =
    availabilityRaw && ANU_AVAILABILITIES.includes(availabilityRaw as AnuAvailability)
      ? availabilityRaw
      : normalizeAnuAvailability(undefined, configured, state, null);
  const keyRaw = asStringOrNull(data.key_status ?? data.keyStatus);
  return {
    configured,
    state,
    availability,
    keyStatus: keyRaw ? normalizeAnuKeyStatus(keyRaw, configured, state) : null,
    label: asStringOrNull(data.label),
    bufferedBytes: asNumber(data.buffered_bytes) ?? 0,
    lastError: asStringOrNull(data.last_error),
    lastErrorAt: asStringOrNull(data.last_error_at),
    lastFallback: asStringOrNull(data.last_fallback),
    lastFallbackAt: asStringOrNull(data.last_fallback_at),
    lastSuccessAt: asStringOrNull(data.last_success_at),
    lastUsedAt: asStringOrNull(data.last_used_at),
  };
}

function normalizeLastUsed(raw: unknown): RandomnessLastUsed {
  if (!isObject(raw)) return { source: null, at: null };
  const source = asString(raw.source);
  return {
    source: source === 'anu' || source === 'lfdr' || source === 'local' ? source : null,
    at: asStringOrNull(raw.at),
  };
}

function normalizeLastError(raw: unknown): RandomnessLastError {
  if (!isObject(raw)) return { source: null, category: null, at: null };
  return {
    source: asStringOrNull(raw.source),
    category: asStringOrNull(raw.category),
    at: asStringOrNull(raw.at),
  };
}

/**
 * Безопасный разбор GET /api/admin/settings/qrng. Сохранённый ключ никогда
 * не приходит с сервера, поэтому здесь нет и не должно быть поля с секретом.
 */
export function normalizeRandomnessStatus(raw: unknown): RandomnessStatus {
  const data = requireObject(raw, 'состояние квантового перемешивания');
  const sources = requireObject(data.sources, 'источники случайности');
  const quota = normalizeRandomnessQuota(data.quota);
  const anu = normalizeRandomnessSource(sources.anu, 'состояние ANU');
  const lfdr = normalizeRandomnessSource(sources.lfdr, 'состояние LfDR');
  const local = normalizeAnuSourceAvailability(sources.local, 'local', ANU_SOURCE_LABELS.local);
  const activeRaw = asString(data.active_source);
  const activeSource =
    activeRaw === 'anu' || activeRaw === 'lfdr' ? (activeRaw as 'anu' | 'lfdr') : null;
  const lastUsed = normalizeLastUsed(data.last_used);
  const lastUsedSourceRaw = asString(data.last_used_source);
  const lastUsedSource =
    parseRandomnessSource(lastUsedSourceRaw) ?? lastUsed.source;
  const stateRaw = asString(data.state);
  const state = RANDOMNESS_STATES.includes(stateRaw as RandomnessState)
    ? (stateRaw as RandomnessState)
    : anu.state;
  return {
    sources: {
      anu,
      lfdr,
      ...(local ? { local } : {}),
    },
    keyStatus: normalizeAnuKeyStatus(
      data.key_status ?? anu.keyStatus,
      anu.configured,
      state,
    ),
    availability: normalizeAnuAvailability(
      data.availability ?? data.source_availability,
      anu.configured,
      state,
      quota,
    ),
    lastUsed,
    lastUsedSource,
    lastUsedSourceLabel:
      asStringOrNull(data.last_used_source_label) ??
      (lastUsedSource ? ANU_SOURCE_LABELS[lastUsedSource] : null),
    lastError: normalizeLastError(data.last_error),
    activeSource,
    quota,
  };
}

/** Ответ проверки ключа ANU; вложенный status описывает сохранённое подключение. */
export function normalizeAnuCheckResult(raw: unknown): AnuCheckResult {
  const data = requireObject(raw, 'результат проверки ключа ANU');
  return {
    ok: asBoolean(data.ok),
    category: asStringOrNull(data.category),
    cached: asBoolean(data.cached),
    retryable: asBoolean(data.retryable),
    status: normalizeRandomnessStatus(data.status),
  };
}

/* ------------------------------------------------------------------ */
/* Ссылки на трансляцию                                                */
/* ------------------------------------------------------------------ */

const LINK_LABELS: Record<string, string> = {
  admin: 'Панель управления',
  mp3: 'Прямой MP3',
  http_mp3: 'HTTP MP3',
  player: 'Веб-плеер',
  m3u: 'M3U-плейлист',
  pls: 'PLS-плейлист',
  metadata: 'Метаданные эфира',
};

function normalizeLink(raw: unknown): RadioLink {
  const data = requireObject(raw, 'ссылка на трансляцию');
  const key = requireString(data.key, 'key ссылки');
  const url = requireString(data.url, 'url ссылки');
  const label = asString(data.label) || LINK_LABELS[key] || key;
  return {
    key,
    label,
    url,
    description: asStringOrNull(data.description),
    primary: 'primary' in data ? asBoolean(data.primary) : key === 'mp3',
  };
}

export function normalizeLinks(raw: unknown): RadioLink[] {
  const data = requireObject(raw, 'ссылки на трансляцию');
  const list = requireArray(data.links, 'links');
  return list.map(normalizeLink);
}

/** Публичная страница не имеет доступа к admin-эндпоинту ссылок: собирает
 * ссылки только из публичного now-playing. */
export function canonicalPublicPaths(slug: string | null | undefined): Record<string, string> {
  if (slug) {
    const prefix = `/${encodeURIComponent(slug)}`;
    return {
      mp3: `${prefix}/radio.mp3`,
      m3u: `${prefix}/radio.m3u`,
      pls: `${prefix}/radio.pls`,
      player: `${prefix}/`,
      metadata: `/api/public/stations/${encodeURIComponent(slug)}/now-playing`,
      admin: '/admin/',
    };
  }
  return {
    mp3: '/radio.mp3',
    m3u: '/radio.m3u',
    pls: '/radio.pls',
    player: '/',
    metadata: '/api/public/now-playing',
    admin: '/admin/',
  };
}

export function publicLinksFromStation(station: NowStation): RadioLink[] {
  const links: RadioLink[] = [];
  const slug = station.slug || null;
  const origins = station.publicOrigins;
  const preferred = origins.find((item) => item.origin === window.location.origin) ?? origins[0];
  const canonical = canonicalPublicPaths(slug);
  const fallbackOrigin = preferred?.origin ?? window.location.origin;
  const streamUrl = station.streamUrl && (!slug || station.streamUrl.includes(`/${slug}/`))
    ? station.streamUrl
    : slug ? `${fallbackOrigin}${canonical.mp3}` : station.streamUrl;
  const m3uUrl = station.m3uUrl && (!slug || station.m3uUrl.includes(`/${slug}/`))
    ? station.m3uUrl
    : slug ? `${fallbackOrigin}${canonical.m3u}` : station.m3uUrl;
  const plsUrl = station.plsUrl && (!slug || station.plsUrl.includes(`/${slug}/`))
    ? station.plsUrl
    : slug ? `${fallbackOrigin}${canonical.pls}` : station.plsUrl;
  if (streamUrl) {
    links.push({
      key: 'mp3',
      label: LINK_LABELS.mp3 ?? 'Прямой MP3',
      url: streamUrl,
      description: null,
      primary: true,
    });
  }
  if (m3uUrl) {
    links.push({
      key: 'm3u',
      label: LINK_LABELS.m3u ?? 'M3U-плейлист',
      url: m3uUrl,
      description: 'Плейлист M3U для VLC и мобильных плееров.',
      primary: false,
    });
  }
  if (plsUrl) {
    links.push({
      key: 'pls',
      label: LINK_LABELS.pls ?? 'PLS-плейлист',
      url: plsUrl,
      description: 'Плейлист PLS для совместимых плееров.',
      primary: false,
    });
  }
  return links;
}

/** Старые пути оставлены только для юнит-тестов нормализатора 1.x. */
const LEGACY_PUBLIC_PATHS: Record<string, string> = {
  mp3: '/radio.mp3',
  m3u: '/radio.m3u',
  pls: '/radio.pls',
  player: '/',
  metadata: '/api/public/now-playing',
  admin: '/admin/',
};

export function linksByOrigin(
  origins: PublicOrigin[],
  availableLinks?: RadioLink[],
  slug?: string | null,
): RadioLinkGroup[] {
  const paths = slug ? canonicalPublicPaths(slug) : LEGACY_PUBLIC_PATHS;
  return origins.map((origin) => {
    const keys = availableLinks
      ? availableLinks.flatMap((link) => link.key === 'http_mp3' ? [] : [link.key])
      : origin.primary ? ['mp3', 'm3u', 'pls'] : ['mp3', 'm3u', 'pls', 'player'];
    const links = [...new Set(keys)].flatMap((key) => {
      const path = paths[key];
      if (typeof path !== 'string') return [];
      return [{ key, label: LINK_LABELS[key] ?? key, url: origin.origin + path,
        description: null, primary: key === 'mp3' }];
    });
    return { origin, links };
  });
}

function normalizeHistoryEntry(raw: unknown): HistoryEntry | null {
  if (!isObject(raw)) return null;
  const title = asString(raw.title);
  if (!title) return null;
  return {
    id: asStringOrNull(raw.id),
    trackId: asStringOrNull(raw.track_id),
    title,
    artist: asStringOrNull(raw.artist),
    album: asStringOrNull(raw.album),
    coverUrl: asStringOrNull(pickField(raw, 'cover_url', 'coverUrl')),
    startedAt: asStringOrNull(raw.started_at),
    endedAt: asStringOrNull(raw.ended_at),
    sourceKind: asStringOrNull(raw.source_kind),
    sourceRef: asStringOrNull(raw.source_ref),
  };
}

function withPublicOrigin(value: string | null, origin: string): string | null {
  if (!value) return null;
  if (!origin || !value.startsWith('/')) return value;
  return `${origin}${value}`;
}

export function normalizePublicQueue(raw: unknown): PublicQueue {
  const data = requireObject(raw, 'публичная очередь');
  const items: PublicQueueItem[] = pickArray(data, 'items').flatMap((entry, index) => {
    if (!isObject(entry)) return [];
    const title = asString(entry.title);
    if (!title) return [];
    const position = asNumber(entry.position);
    return [
      {
        position: Number.isFinite(position) && (position as number) >= 0 ? Math.trunc(position as number) : index,
        title,
        artist: asStringOrNull(entry.artist),
        duration: asNumber(entry.duration),
        coverUrl: asStringOrNull(pickField(entry, 'cover_url', 'coverUrl')),
      },
    ];
  });
  return {
    queueRevision: asNumber(pickField(data, 'queue_revision', 'queueRevision')),
    serverTime: asStringOrNull(pickField(data, 'server_time', 'serverTime')),
    stopped: asBoolean(pickField(data, 'stopped'), false),
    items,
  };
}

export function normalizeSettings(raw: unknown): Settings {
  const data = isObject(raw) && isObject(raw.settings) ? raw.settings : isObject(raw) ? raw : {};
  const desired = data.desired_state === 'playing' ? 'playing' : 'stopped';
  const defaultPlaylistId = asString(data.default_playlist_id, '');
  return {
    stationName: asString(data.station_name, 'Vanilla Dream Radio'),
    stationDescription: asString(data.station_description, ''),
    stationGenre: asString(data.station_genre, ''),
    bitrate: Math.trunc(asNumber(data.bitrate) ?? 128),
    timezone: asString(data.timezone, 'UTC'),
    scheduleEnabled: asBoolean(data.schedule_enabled, true),
    defaultTransition: asString(data.default_transition, 'after_track'),
    // '' — системный источник «Вся медиатека (автоматически)».
    defaultPlaylistId: defaultPlaylistId === SYSTEM_PLAYLIST_ID ? '' : defaultPlaylistId,
    queueDepth: Math.trunc(asNumber(data.queue_depth) ?? 6),
    maxUploadMb: Math.trunc(asNumber(data.max_upload_mb) ?? 300),
    maxLibraryGb: Math.trunc(asNumber(data.max_library_gb) ?? 0),
    desiredState: desired,
    playbackMode: normalizePlaybackMode(data.playback_mode),
    selectedPlaylistId: asStringOrNull(data.selected_playlist_id),
    engineLastStart: asString(data.engine_last_start, ''),
    engineLastError: safeErrorText(asString(data.engine_last_error, '')) ?? '',
    engineLastErrorId: asString(
      pickField(data, 'engine_last_error_id', 'last_error_id'),
      '',
    ),
    engineLastErrorCorrelationId: asString(
      pickField(data, 'engine_last_error_correlation_id', 'last_error_correlation_id'),
      '',
    ),
  };
}

/* ------------------------------------------------------------------ */
/* Многостанционные сущности 2.0.0                                     */
/* ------------------------------------------------------------------ */

function pickField(source: JsonObject, ...keys: string[]): unknown {
  for (const key of keys) {
    const value = source[key];
    if (value !== undefined && value !== null) return value;
  }
  return undefined;
}



function normalizeRole(value: unknown): 'owner' | 'admin' {
  return asString(value).toLowerCase() === 'owner' ? 'owner' : 'admin';
}

export function normalizeAuthUser(raw: unknown): AuthUser | null {
  if (!isObject(raw)) return null;
  const username = asString(pickField(raw, 'username', 'login', 'name'));
  if (!username) return null;
  return {
    id: asString(pickField(raw, 'id', 'account_id', 'accountId') || username),
    username,
    role: normalizeRole(pickField(raw, 'role', 'account_role')),
    canCreate: asBoolean(pickField(raw, 'can_create', 'canCreate', 'can_create_stations'), false),
  };
}

function normalizeStationRef(raw: unknown): StationRef | null {
  if (typeof raw === 'string' && raw.trim()) {
    return { id: null, slug: raw.trim(), name: raw.trim() };
  }
  if (!isObject(raw)) return null;
  const slug = asStringOrNull(raw.slug ?? raw.alias);
  const id = asStringOrNull(raw.id ?? raw.station_id ?? raw.stationId);
  const name = asString(raw.name ?? raw.title ?? slug ?? id ?? '');
  if (!slug && !id && !name) return null;
  return { id, slug, name: name || slug || id || '' };
}

function normalizeStationRefs(raw: unknown): StationRef[] {
  if (!Array.isArray(raw)) return [];
  return raw
    .map(normalizeStationRef)
    .filter((item): item is StationRef => item !== null);
}

export function normalizeStationSummary(raw: unknown): StationSummary | null {
  if (!isObject(raw)) return null;
  const nested = isObject(raw.station) ? raw.station : raw;
  const slug = asString(pickField(nested, 'slug', 'alias', 'station_slug'));
  const id = asString(pickField(nested, 'id', 'station_id'));
  const name = asString(pickField(nested, 'name', 'title'), slug || id || '');
  if (!slug || !name) return null;
  const rawStatus = pickField(nested, 'status', 'broadcast_status');
  const status = normalizeStatus(rawStatus);
  const desiredRaw = pickField(nested, 'desired', 'desired_state');
  const desired = desiredRaw === 'playing' || desiredRaw === 'stopped' ? desiredRaw : null;
  const listenersRaw = pickField(nested, 'listeners', 'listener_count');
  const listeners = isObject(listenersRaw)
    ? asNumber(listenersRaw.count)
    : asNumber(listenersRaw);
  let publicOrigins: PublicOrigin[] = [];
  let originRoles: OriginRoles | undefined;
  try {
    publicOrigins = normalizeOriginsPayload(
      nested,
      nested.public_origins ?? nested.publicOrigins ?? nested.origins,
      'адрес станции',
    );
    originRoles = rolesFromSource(nested);
  } catch {
    publicOrigins = [];
    originRoles = undefined;
  }
  return {
    id: id || slug,
    slug,
    name,
    publicOrigins,
    originRoles,
    description: asStringOrNull(pickField(nested, 'description')),
    genre: asStringOrNull(pickField(nested, 'genre')),
    streamName: asStringOrNull(pickField(nested, 'stream_name', 'streamName')),
    icon: asStringOrNull(pickField(nested, 'icon', 'station_icon', 'logo_icon')),
    color: asStringOrNull(pickField(nested, 'color', 'station_color', 'logo_color')),
    visible: 'visible' in nested ? asBoolean(nested.visible, true) : true,
    status: status === 'unknown' ? null : status,
    reason: asStringOrNull(pickField(nested, 'reason', 'status_reason')),
    desired,
    listeners,
    trackCount: asNumber(pickField(nested, 'track_count', 'tracks_count', 'tracks')),
    bytes: asNumber(pickField(nested, 'bytes', 'size_bytes', 'total_bytes', 'music_bytes')),
    revision: asNumber(pickField(nested, 'revision', 'config_revision')),
    maintenance: maintenanceActive(nested),
    maintenanceState: asStringOrNull(pickField(nested, 'maintenance_state', 'maintenanceState')),
    maintenanceSince: asStringOrNull(pickField(nested, 'maintenance_since', 'maintenanceSince')),
    maintenanceReason: asStringOrNull(pickField(nested, 'maintenance_reason', 'maintenanceReason')),
    raw: nested,
  };
}

export function normalizeStationList(raw: unknown): StationSummary[] {
  const list = Array.isArray(raw)
    ? raw
    : isObject(raw)
      ? (Array.isArray(raw.stations)
          ? raw.stations
          : Array.isArray(raw.items)
            ? raw.items
            : Array.isArray(raw.data)
              ? raw.data
              : [])
      : [];
  const result: StationSummary[] = [];
  const seen = new Set<string>();
  for (const item of list) {
    const station = normalizeStationSummary(item);
    if (!station || seen.has(station.slug)) continue;
    seen.add(station.slug);
    result.push(station);
  }
  return result;
}

/** Публичный каталог: только видимые станции в порядке сервера. */
export function normalizePublicStationList(raw: unknown): StationSummary[] {
  return normalizeStationList(raw).filter((station) => station.visible !== false);
}

export function normalizePublicStation(raw: unknown): StationSummary {
  const source = isObject(raw) && isObject(raw.station) ? raw.station : raw;
  const station = normalizeStationSummary(source);
  if (!station) throw contractError('станция');
  return station;
}

export function normalizeLogoChoice(raw: unknown): LogoChoice {
  const data = requireObject(raw, 'логотип станции');
  const nested = isObject(data.logo) ? data.logo : isObject(data.choices) ? data.choices : data;
  const icon = asString(pickField(nested, 'icon', 'station_icon', 'logo_icon'));
  const color = asString(pickField(nested, 'color', 'station_color', 'logo_color'));
  if (!icon || !color) throw contractError('логотип станции');
  return { icon, color };
}

function normalizeAnuMode(value: unknown): 'inherit' | 'own' {
  const mode = asString(value).toLowerCase();
  if (mode === 'own' || mode === 'custom' || mode === 'station' || mode === 'local') return 'own';
  return 'inherit';
}

const RANDOMNESS_STATE_SET = new Set<string>([
  'not_configured',
  'unknown',
  'connected',
  'auth_error',
  'rate_limited',
  'temporarily_unavailable',
  'error',
  'quota_exhausted',
]);

function normalizeAnuState(value: unknown, configured: boolean): StationAnuStatus['state'] {
  const raw = asString(value).toLowerCase();
  if (raw === 'ok' || raw === 'success' || raw === 'active' || raw === 'ready') return 'connected';
  if (raw === 'not_checked' || raw === 'unchecked' || raw === 'pending') return 'not_checked';
  if (raw === 'unavailable' || raw === 'failed' || raw === 'failure') return 'unavailable';
  if (raw === 'temporarily_unavailable') return 'temporarily_unavailable';
  if (RANDOMNESS_STATE_SET.has(raw)) return raw as StationAnuStatus['state'];
  if (!configured) return 'not_configured';
  return 'unknown';
}

function parseRandomnessSource(value: unknown): RandomnessSource | null {
  return value === 'anu' || value === 'lfdr' || value === 'local' ? value : null;
}

function pickFromObjects(
  objects: Array<JsonObject | null | undefined>,
  keys: string[],
): unknown {
  for (const obj of objects) {
    if (!obj) continue;
    const value = pickField(obj, ...keys);
    if (value !== undefined) return value;
  }
  return undefined;
}

function normalizeStationAnu(
  raw: JsonObject,
  root: JsonObject,
  effective: JsonObject | null = null,
): StationAnuStatus {
  const source = isObject(raw.anu)
    ? raw.anu
    : isObject(raw.quantum)
      ? raw.quantum
      : isObject(raw.randomness)
        ? raw.randomness
        : root;
  const effectiveAnu = effective && isObject(effective.anu) ? effective.anu : null;
  const statusObj = isObject(source.status) ? source.status : null;
  const objects = [effectiveAnu, source, statusObj, root].filter(
    (value): value is JsonObject => Boolean(value),
  );
  const modeRaw =
    pickFromObjects(objects, ['mode', 'anu_mode', 'quantum_mode', 'anu_source']) ??
    pickField(root, 'anu_mode', 'quantum_mode', 'anu_source');
  const mode = normalizeAnuMode(modeRaw);
  const ownConfiguredRaw = pickFromObjects(
    objects,
    ['own_configured', 'ownConfigured', 'key_configured'],
  ) ?? pickField(source, 'has_key');
  const sharedConfigured = pickFromObjects(
    objects,
    ['shared_configured', 'platform_configured', 'global_configured'],
  );
  const explicitEffective = pickFromObjects(
    objects,
    ['effective_configured', 'available', 'configured', 'has_key'],
  );
  const stateRaw = pickFromObjects(
    objects,
    ['state', 'status', 'effective_status', 'effective_state', 'anu_status'],
  );
  const ownConfigured =
    Boolean(ownConfiguredRaw) && asBoolean(ownConfiguredRaw, false);
  const stateCandidate = normalizeAnuState(
    stateRaw,
    asBoolean(explicitEffective ?? sharedConfigured ?? ownConfigured ?? stateRaw === 'connected', false),
  );
  const effectiveConfigured = asBoolean(
    explicitEffective ??
      ownConfiguredRaw ??
      sharedConfigured ??
      stateCandidate === 'connected',
    false,
  );
  const configured = asBoolean(
    pickFromObjects(objects, ['configured', 'has_key', 'effective_configured']) ??
      effectiveConfigured,
    effectiveConfigured,
  );
  const lastError = asStringOrNull(
    pickFromObjects(objects, ['last_error', 'error', 'reason']),
  );
  const lastCheckObj = isObject(source.last_check) ? source.last_check : null;
  const lastCheckAt =
    asStringOrNull(
      pickFromObjects(objects, [
        'last_check_at',
        'last_checked_at',
        'lastCheckAt',
        'checked_at',
        'last_success_at',
      ]),
    ) ?? asStringOrNull(lastCheckObj?.at ?? lastCheckObj?.checked_at);
  // «Последний источник» карточки станции — per-station музыкальный shuffle
  // из config/effective settings (anu-объект станции: last_used_source/last_source).
  // Верхнеуровневые/общие gateway-поля (например, источник генерации логотипа)
  // не подставляются вместо него.
  const anuSources = [effectiveAnu, source].filter(
    (value): value is JsonObject => Boolean(value),
  );
  const lastUsedSource =
    anuSources
      .flatMap((candidate) => [
        parseRandomnessSource(pickField(candidate, 'last_used_source', 'last_source')),
        isObject(candidate.last_used) ? parseRandomnessSource(candidate.last_used.source) : null,
      ])
      .find((value): value is RandomnessSource => value !== null) ?? null;
  const lastUsedAt =
    anuSources
      .map(
        (candidate) =>
          asStringOrNull(pickField(candidate, 'last_used_at')) ??
          (isObject(candidate.last_used) ? asStringOrNull(candidate.last_used.at) : null),
      )
      .find((value): value is string => value !== null) ?? null;
  const lastUsedSourceLabel =
    asStringOrNull(
      pickFromObjects(anuSources, ['last_used_source_label', 'lastUsedSourceLabel']),
    ) ?? (lastUsedSource ? ANU_SOURCE_LABELS[lastUsedSource] : null);
  const state = normalizeAnuState(
    stateRaw,
    configured || effectiveConfigured || (mode === 'own' && ownConfigured),
  );
  const quota = normalizeRandomnessQuota(
    pickFromObjects(objects, ['quota']) ?? pickField(root, 'quota'),
  );
  const sources = normalizeAnuSources(pickFromObjects(objects, ['sources']));
  const keyStatusRaw = pickFromObjects(objects, ['key_status', 'keyStatus']);
  const availabilityRaw = pickFromObjects(objects, [
    'availability',
    'source_availability',
    'sourceAvailability',
  ]);
  return {
    mode,
    configured,
    ownConfigured,
    effectiveConfigured,
    keyStatus: normalizeAnuKeyStatus(keyStatusRaw, configured, state),
    availability: normalizeAnuAvailability(
      availabilityRaw,
      configured,
      state,
      quota,
    ),
    state,
    lastCheckAt,
    lastUsedSource,
    lastUsedSourceLabel,
    lastUsedAt,
    quota,
    sources,
    lastError,
  };
}

function normalizeEffective(bitrateRaw: unknown, timezoneRaw: unknown, transitionRaw: unknown): StationConfigEffective {
  const bitrateValue = asNumber(bitrateRaw);
  return {
    bitrate: bitrateValue !== null ? Math.trunc(bitrateValue) : 128,
    timezone: asString(timezoneRaw) || 'UTC',
    transition: asString(transitionRaw) || 'after_track',
  };
}

export function normalizeStationConfig(raw: unknown, fallbackSlug = ''): StationConfig {
  const data = requireObject(raw, 'настройки станции');
  const root = isObject(data.station) ? data.station : data;
  const config = isObject(root.config) ? root.config : root;
  const merged: JsonObject = { ...data, ...root, ...config };
  const effectiveRaw = isObject(root.effective) ? root.effective : isObject(config.effective) ? config.effective : {};
  const defaultsRaw = isObject(root.defaults)
    ? root.defaults
    : isObject(root.platform_defaults)
      ? root.platform_defaults
      : isObject(root.effective_defaults)
        ? root.effective_defaults
        : isObject(config.defaults)
          ? config.defaults
          : isObject(config.platform_defaults)
            ? config.platform_defaults
            : null;
  const bitrateOverrideRaw = pickField(merged, 'bitrate', 'bitrate_override');
  const timezoneOverrideRaw = pickField(merged, 'timezone', 'timezone_override', 'schedule_timezone_override');
  const transitionOverrideRaw = pickField(merged, 'transition', 'transition_override', 'default_transition', 'default_transition_override');
  const overrides: StationConfigOverrides = {
    bitrate: bitrateOverrideRaw === undefined ? null : asNumber(bitrateOverrideRaw),
    timezone: timezoneOverrideRaw === undefined ? null : asStringOrNull(timezoneOverrideRaw),
    transition: transitionOverrideRaw === undefined ? null : asStringOrNull(transitionOverrideRaw),
  };
  const effective = normalizeEffective(
    pickField(effectiveRaw, 'bitrate') ?? overrides.bitrate ?? pickField(merged, 'effective_bitrate') ?? pickField(merged, 'bitrate_value'),
    pickField(effectiveRaw, 'timezone') ?? overrides.timezone ?? pickField(merged, 'effective_timezone'),
    pickField(effectiveRaw, 'transition', 'default_transition') ?? overrides.transition ?? pickField(merged, 'effective_transition'),
  );
  const defaults = defaultsRaw
    ? normalizeEffective(
        pickField(defaultsRaw, 'bitrate'),
        pickField(defaultsRaw, 'timezone', 'schedule_timezone'),
        pickField(defaultsRaw, 'transition', 'default_transition'),
      )
    : null;
  return {
    slug: asString(pickField(merged, 'slug', 'alias'), fallbackSlug),
    name: asString(pickField(merged, 'name', 'station_name', 'title'), ''),
    description: asStringOrNull(pickField(merged, 'description', 'station_description')),
    genre: asStringOrNull(pickField(merged, 'genre', 'station_genre')),
    streamName: asStringOrNull(pickField(merged, 'stream_name', 'streamName')),
    icon: asString(pickField(merged, 'icon', 'station_icon', 'logo_icon'), 'Radio'),
    color: asString(pickField(merged, 'color', 'station_color', 'logo_color'), '#B9A5E8'),
    visible: 'visible' in merged ? asBoolean(merged.visible, true) : true,
    revision: asNumber(pickField(merged, 'revision', 'config_revision')) ?? 0,
    overrides,
    effective,
    defaults,
    originRoles: rolesFromSource(merged),
    anu: normalizeStationAnu(root, merged, effectiveRaw),
    enrichment: normalizeStationEnrichment(
      root.enrichment ?? config.enrichment ?? effectiveRaw.enrichment ?? data.enrichment,
    ),
    runtimeApply: normalizeRuntimeApply(
      pickField(root, 'runtime_apply', 'runtimeApply') ?? pickField(data, 'runtime_apply', 'runtimeApply'),
    ),
    applyResults: normalizeApplyResults(root) ?? normalizeApplyResults(data),
    raw: merged,
  };
}

function firstPresentField(source: JsonObject, ...keys: string[]): unknown {
  for (const key of keys) {
    if (Object.prototype.hasOwnProperty.call(source, key)) return source[key];
  }
  return undefined;
}

export function normalizeStationDeletePreview(
  raw: unknown,
  fallbackName = '',
  fallbackSlug = '',
): StationDeletePreview {
  const data = isObject(raw) ? raw : {};
  const source = isObject(data.station) ? { ...data, ...data.station } : data;
  const sizes = isObject(source.sizes) ? source.sizes : isObject(source.storage) ? source.storage : source;
  const readField = (...keys: string[]): unknown => {
    const fromSizes = firstPresentField(sizes, ...keys);
    if (fromSizes !== undefined) return fromSizes;
    const fromSource = firstPresentField(source, ...keys);
    if (fromSource !== undefined) return fromSource;
    return firstPresentField(data, ...keys);
  };
  const musicBytes = asNumber(readField('music_bytes', 'musicBytes'));
  const coverBytes = asNumber(readField('cover_bytes', 'coverBytes'));
  const dbBytes = asNumber(readField('db_bytes', 'dbBytes', 'database_bytes'));
  const activeTracksRaw = firstPresentField(sizes, 'active_tracks', 'activeTracks');
  const activeTracksValue = activeTracksRaw !== undefined
    ? activeTracksRaw
    : firstPresentField(source, 'active_tracks', 'activeTracks') !== undefined
      ? firstPresentField(source, 'active_tracks', 'activeTracks')
      : readField('tracks', 'track_count', 'tracks_count');
  const totalRaw = readField('total_bytes', 'totalBytes', 'data_bytes', 'bytes', 'size_bytes');
  const totalBytes =
    totalRaw !== undefined
      ? asNumber(totalRaw)
      : musicBytes !== null && coverBytes !== null && dbBytes !== null
        ? musicBytes + coverBytes + dbBytes
        : null;
  const pendingTracksValue = readField(
    'pending_delete_tracks',
    'pendingDeleteTracks',
    'pending_tracks',
  );
  const pendingBytesValue = readField(
    'pending_delete_bytes',
    'pendingDeleteBytes',
    'pending_bytes',
  );
  const linksRaw = Array.isArray(data.download_links)
    ? data.download_links
    : Array.isArray(data.downloads)
      ? data.downloads
      : Array.isArray(data.available_downloads)
        ? data.available_downloads
        : [];
  const downloadLinks = linksRaw
    .map((item) => {
      if (typeof item === 'string' && item) return { label: 'Скачать', url: item };
      if (!isObject(item)) return null;
      const url = asString(pickField(item, 'url', 'href'));
      if (!url) return null;
      return { label: asString(pickField(item, 'label', 'name'), 'Скачать'), url };
    })
    .filter((item): item is { label: string; url: string } => item !== null);
  const activeRaw = pickField(source, 'active_air', 'air_active', 'on_air', 'is_on_air', 'live');
  const desired = pickField(source, 'desired', 'desired_state');
  const status = asString(pickField(source, 'status', 'broadcast_status'));
  const activeAir = typeof activeRaw === 'boolean'
    ? activeRaw
    : desired === 'playing' || status === 'on_air'
      ? true
      : desired === 'stopped' || status === 'off'
        ? false
        : null;
  const backupRaw = pickField(data, 'backup_available', 'backups_available', 'can_backup');
  const downloadRaw = pickField(data, 'download_available', 'exports_available', 'can_download');
  const stationId =
    asStringOrNull(firstPresentField(data, 'station_id', 'stationId')) ??
    asStringOrNull(firstPresentField(source, 'station_id', 'stationId')) ??
    asStringOrNull(firstPresentField(source, 'id'));
  const revision = asNumber(
    firstPresentField(data, 'revision', 'preview_revision', 'previewRevision') ??
      firstPresentField(source, 'revision'),
  );
  return {
    name: asString(pickField(source, 'name'), fallbackName),
    slug: asString(pickField(source, 'slug'), fallbackSlug),
    stationId,
    revision,
    activeAir,
    tracks: asNumber(activeTracksValue),
    bytes: totalBytes,
    musicBytes,
    coverBytes,
    dbBytes,
    pendingDeleteTracks: asNumber(pendingTracksValue),
    pendingDeleteBytes: asNumber(pendingBytesValue),
    backupsAvailable: typeof backupRaw === 'boolean' ? backupRaw : null,
    downloadAvailable: typeof downloadRaw === 'boolean' ? downloadRaw : (downloadLinks.length > 0 ? true : null),
    downloadLinks,
    raw: data,
  };
}

function shareLinkString(value: unknown): string | null {
  if (typeof value === 'string' && value.trim()) return value.trim();
  if (isObject(value)) {
    const nested = pickField(value, 'url', 'href', 'link', 'primary_url', 'reserve_url');
    if (typeof nested === 'string' && nested.trim()) return nested.trim();
  }
  return null;
}

export function normalizeShareLinks(raw: unknown, tokenFallback = ''): ShareLinks {
  const data = isObject(raw) ? raw : {};
  const links = isObject(data.links) ? data.links : isObject(data.urls) ? data.urls : {};
  const roles = parseOriginPoolPayload(data);
  const topLink = (key: string): unknown => {
    const value = data[key];
    if (value === undefined) return undefined;
    if (typeof value === 'boolean') return undefined;
    return value;
  };
  const tokenFromLink = (value: unknown): string | null => {
    if (isObject(value)) {
      const token = pickField(value, 'token');
      if (typeof token === 'string' && token) return token;
    }
    return null;
  };
  const token =
    asStringOrNull(
      pickField(data, 'token') ??
      pickField(links, 'token') ??
      tokenFromLink(data.primary_link) ??
      tokenFromLink(links.primary_link),
    ) ?? (tokenFallback || null);
  let primary = shareLinkString(
    topLink('primary_url') ??
    topLink('url') ??
    topLink('link') ??
    topLink('invite_url') ??
    topLink('reset_url') ??
    topLink('primary') ??
    pickField(links, 'primary', 'primary_url', 'url', 'primary_link', 'link'),
  );
  let reserve = shareLinkString(
    topLink('reserve_url') ??
    topLink('backup_url') ??
    topLink('reserve') ??
    topLink('alternative_url') ??
    pickField(links, 'reserve', 'reserve_url', 'backup', 'alternate', 'reserve_link'),
  );
  if (reserve === primary) reserve = null;

  const entrySources: unknown[] = [];
  for (const value of [
    Array.isArray(data.links) ? data.links : null,
    Array.isArray(data.origins) ? data.origins : null,
    Array.isArray(links.all) ? links.all : null,
    Array.isArray(links.origins) ? links.origins : null,
    Array.isArray(links.links) ? links.links : null,
  ]) {
    if (value) entrySources.push(value);
  }
  for (const source of entrySources) {
    for (const item of source as unknown[]) {
      if (typeof item !== 'object' || item === null) continue;
      const entry = item as JsonObject;
      const url = shareLinkString(entry) ?? shareLinkString(entry.url) ?? shareLinkString(entry.href);
      if (!url) continue;
      let isPrimary = primaryFlagFromOriginItem(entry);
      const origin = normalizePublicOrigin(entry.origin) ?? originFromServerUrl(entry.origin ?? url);
      if (isPrimary === null && origin && roles.primary) isPrimary = origin === roles.primary;
      if (isPrimary === true) {
        primary = primary ?? url;
      } else if (isPrimary === false) {
        reserve = reserve ?? (url !== primary ? url : null);
      }
    }
  }
  if (reserve === primary) reserve = null;
  const expiresAt = asStringOrNull(
    pickField(data, 'expires_at', 'expiresAt') ?? pickField(links, 'expires_at'),
  );
  const originRoles = roles.primary || roles.allowlist.length > 0 || roles.reserve.length > 0
    ? originRolesFromPayload(data)
    : undefined;
  return { primary, reserve, token, expiresAt, originRoles };
}

export function normalizeInviteDetails(raw: unknown): InviteDetails {
  const data = isObject(raw) ? raw : {};
  const invitation = isObject(data.invitation) ? data.invitation : data;
  const validRaw = pickField(invitation, 'valid', 'active', 'available');
  const stations = normalizeStationRefs(
    pickField(invitation, 'stations', 'station_list', 'assigned_stations') ?? [],
  );
  const canCreate = asBoolean(pickField(invitation, 'can_create', 'canCreate'), false);
  const expiresAt = asStringOrNull(pickField(invitation, 'expires_at', 'expiresAt'));
  const acceptedAt = asStringOrNull(pickField(invitation, 'accepted_at', 'acceptedAt'));
  const revokedAt = asStringOrNull(pickField(invitation, 'revoked_at', 'revokedAt'));
  let valid: boolean;
  if (typeof validRaw === 'boolean') valid = validRaw;
  else if (acceptedAt || revokedAt) valid = false;
  else if (expiresAt && Number.isFinite(Date.parse(expiresAt))) valid = Date.parse(expiresAt) > Date.now();
  else valid = true;
  return {
    valid,
    stations,
    canCreate,
    expiresAt,
    username: asStringOrNull(pickField(invitation, 'username', 'suggested_username', 'login')),
    raw: data,
  };
}

export function normalizeAdminAccount(raw: unknown): AdminAccount | null {
  if (!isObject(raw)) return null;
  const source = isObject(raw.account) ? raw.account : raw;
  const id = asString(pickField(source, 'id', 'account_id'));
  const username = asString(pickField(source, 'username', 'login'));
  if (!id || !username) return null;
  const statusRaw = asString(pickField(source, 'status')).toLowerCase();
  const statusValue = asString(pickField(source, 'state')).toLowerCase();
  const blockedFlag = pickField(source, 'blocked');
  const activeFlag = pickField(source, 'active');
  const blockedAt = asStringOrNull(pickField(source, 'blocked_at', 'blockedAt'));
  const revokedAt = asStringOrNull(pickField(source, 'revoked_at', 'revokedAt'));
  const blocked =
    statusRaw === 'blocked' ||
    statusValue === 'blocked' ||
    blockedFlag === true ||
    activeFlag === false ||
    Boolean(blockedAt || revokedAt);
  return {
    id,
    username,
    role: normalizeRole(source.role),
    canCreate: asBoolean(pickField(source, 'can_create', 'canCreate'), false),
    status: blocked ? 'blocked' : 'active',
    active: !blocked,
    blocked,
    blockedAt: blocked ? (blockedAt ?? revokedAt) : blockedAt,
    isLastOwner: asBoolean(pickField(source, 'is_last_owner', 'isLastOwner'), false),
    stations: normalizeStationRefs(
      pickField(source, 'stations', 'assigned_stations', 'station_list') ?? [],
    ),
    revision: asNumber(pickField(source, 'revision', 'acl_revision')),
    createdAt: asStringOrNull(pickField(source, 'created_at', 'createdAt')),
    updatedAt: asStringOrNull(pickField(source, 'updated_at', 'updatedAt')),
    lastLoginAt: asStringOrNull(pickField(source, 'last_login_at', 'lastLoginAt')),
    raw: source,
  };
}

export function normalizeAdminAccounts(raw: unknown): AdminAccount[] {
  const base = Array.isArray(raw)
    ? raw
    : isObject(raw)
      ? (Array.isArray(raw.accounts)
          ? raw.accounts
          : Array.isArray(raw.admins)
            ? raw.admins
            : Array.isArray(raw.items)
              ? raw.items
              : [])
      : [];
  const blocked =
    isObject(raw) && Array.isArray(raw.blocked_admins)
      ? raw.blocked_admins
      : isObject(raw) && Array.isArray(raw.blockedAdmins)
        ? raw.blockedAdmins
        : [];
  return [...base, ...blocked]
    .map(normalizeAdminAccount)
    .filter((item): item is AdminAccount => item !== null);
}

export function normalizePlatformAdmins(raw: unknown): PlatformAdmins {
  const data = isObject(raw) && !Array.isArray(raw) ? raw : {};
  const rawActive = Array.isArray(raw)
    ? raw
    : Array.isArray(data.admins)
      ? data.admins
      : Array.isArray(data.accounts)
        ? data.accounts
        : Array.isArray(data.items)
          ? data.items
          : [];
  const rawBlocked = Array.isArray(data.blocked_admins)
    ? data.blocked_admins
    : Array.isArray(data.blockedAdmins)
      ? data.blockedAdmins
      : [];
  const fromActive = rawActive
    .map(normalizeAdminAccount)
    .filter((item): item is AdminAccount => item !== null);
  const byId = new Map<string, AdminAccount>();
  // Legacy responses put blocked accounts into the same list; split them here.
  for (const account of fromActive) {
    if (!account.blocked) byId.set(account.id, account);
  }
  for (const account of fromActive) {
    if (account.blocked) byId.set(account.id, account);
  }
  const blockedFromList = fromActive.filter((account) => account.blocked);
  for (const account of rawBlocked
    .map(normalizeAdminAccount)
    .filter((item): item is AdminAccount => item !== null)) {
    const normalized: AdminAccount = { ...account, status: 'blocked', active: false, blocked: true };
    byId.set(normalized.id, normalized);
  }
  const all = Array.from(byId.values());
  const admins = all.filter((account) => !account.blocked);
  const blockedAdmins = all.filter((account) => account.blocked);
  const ownerCount =
    asNumber(pickField(data, 'owner_count', 'ownerCount')) ??
    admins.filter((account) => account.role === 'owner').length;
  const activeCount =
    asNumber(pickField(data, 'active_count', 'activeCount')) ?? admins.length;
  const blockedCount =
    asNumber(pickField(data, 'blocked_count', 'blockedCount')) ??
    Math.max(blockedAdmins.length, blockedFromList.length);
  return {
    admins,
    blockedAdmins,
    invitations: normalizeInvitationList(data.invitations ?? []),
    ownerCount,
    activeCount,
    blockedCount,
  };
}

export function normalizeInvitation(raw: unknown, nowMs = Date.now()): InvitationState | null {
  if (!isObject(raw)) return null;
  const source = isObject(raw.invitation) ? raw.invitation : raw;
  const id = asString(pickField(source, 'id', 'invitation_id'));
  if (!id) return null;
  const stations = normalizeStationRefs(
    pickField(source, 'stations', 'station_list', 'assigned_stations') ?? [],
  );
  const canCreate = asBoolean(pickField(source, 'can_create', 'canCreate'), false);
  const ttl = asNumber(pickField(source, 'ttl_hours', 'ttlHours', 'expires_in_hours'));
  const expiresAt = asStringOrNull(pickField(source, 'expires_at', 'expiresAt'));
  const createdAt = asStringOrNull(pickField(source, 'created_at', 'createdAt'));
  const acceptedAt = asStringOrNull(pickField(source, 'accepted_at', 'acceptedAt', 'used_at'));
  const revokedAt = asStringOrNull(pickField(source, 'revoked_at', 'revokedAt'));
  const stateRaw = asString(pickField(source, 'state', 'status')).toLowerCase();
  let state: InvitationState['state'];
  if (stateRaw === 'accepted' || acceptedAt) state = 'accepted';
  else if (stateRaw === 'revoked' || revokedAt) state = 'revoked';
  else if (stateRaw === 'expired' || (expiresAt && Number.isFinite(Date.parse(expiresAt)) && Date.parse(expiresAt) <= nowMs)) {
    state = 'expired';
  } else state = 'pending';
  return {
    id,
    stations,
    canCreate,
    ttlHours: ttl !== null ? Math.trunc(ttl) : null,
    expiresAt,
    createdAt,
    acceptedAt,
    revokedAt,
    state,
    raw: source,
  };
}

export function normalizeInvitationList(raw: unknown): InvitationState[] {
  const list = Array.isArray(raw)
    ? raw
    : isObject(raw) && Array.isArray(raw.invitations)
      ? raw.invitations
      : isObject(raw) && Array.isArray(raw.items)
        ? raw.items
        : [];
  return list
    .map((item) => normalizeInvitation(item))
    .filter((item): item is InvitationState => item !== null);
}

export function normalizeInvitationCreated(raw: unknown): InvitationCreated {
  const data = isObject(raw) ? raw : {};
  const invitation = normalizeInvitation(data.invitation ?? data);
  if (!invitation) throw contractError('приглашение');
  return {
    invitation,
    links: normalizeShareLinks(data, asString(pickField(data, 'token'))),
  };
}

export function normalizeShareLinksResponse(raw: unknown): ShareLinks {
  const data = isObject(raw) ? raw : {};
  return normalizeShareLinks(data);
}

export function normalizePlatformDefaults(raw: unknown): PlatformDefaults {
  const data = requireObject(raw, 'настройки платформы по умолчанию');
  const source = isObject(data.defaults) ? data.defaults : data;
  const bitrate = asNumber(pickField(source, 'bitrate')) ?? 128;
  const timezone = asString(pickField(source, 'timezone', 'schedule_timezone')) || 'UTC';
  const transition = asString(pickField(source, 'transition', 'default_transition')) || 'after_track';
  const applyResults = normalizeApplyResults(data);
  const restartStations = Array.isArray(data.restart_stations)
    ? data.restart_stations.map((value) => asString(value)).filter(Boolean)
    : [];
  return {
    bitrate: Math.trunc(bitrate),
    timezone,
    transition,
    revision: asNumber(pickField(data, 'revision', 'config_revision')) ?? asNumber(pickField(source, 'revision')),
    applyResults,
    restartStations,
    restartRequired: Boolean(data.restart_required) || applyResults?.status === 'restart_required',
    affectedStations: applyResults?.affectedStations ?? [],
    raw: data,
  };
}

export function normalizePlatformAnu(raw: unknown): PlatformAnuStatus {
  const data = requireObject(raw, 'состояние общего ключа ANU');
  const container = isObject(data.status) ? data.status : data;
  const direct = isObject(data.anu) ? data.anu : container;
  const nestedAnu =
    isObject(container.sources) && isObject(container.sources.anu)
      ? container.sources.anu
      : isObject(direct.sources) && isObject(direct.sources.anu)
        ? direct.sources.anu
        : null;
  const objects = [direct, container, data, nestedAnu].filter(
    (value): value is JsonObject => Boolean(value),
  );
  const configuredRaw = pickFromObjects(objects, [
    'configured',
    'has_key',
    'key_configured',
    'effective_configured',
  ]);
  const configured = asBoolean(configuredRaw ?? false, false);
  const stateRaw = pickFromObjects(objects, ['state', 'status']);
  const state = normalizeAnuState(stateRaw, configured);
  const lastObj =
    pickFromObjects(objects, ['last_used']) && isObject(pickFromObjects(objects, ['last_used']))
      ? (pickFromObjects(objects, ['last_used']) as JsonObject)
      : null;
  const sourceRaw =
    pickFromObjects(objects, ['last_used_source', 'last_source']) ??
    lastObj?.source;
  const lastUsedSource: PlatformAnuStatus['lastUsedSource'] =
    parseRandomnessSource(sourceRaw);
  const quota = normalizeRandomnessQuota(pickFromObjects(objects, ['quota']));
  const sources = normalizeAnuSources(pickFromObjects(objects, ['sources']));
  const keyStatusRaw = pickFromObjects(objects, ['key_status', 'keyStatus']);
  const availabilityRaw = pickFromObjects(objects, [
    'availability',
    'source_availability',
    'sourceAvailability',
  ]);
  return {
    configured,
    keyStatus: normalizeAnuKeyStatus(keyStatusRaw, configured, state),
    availability: normalizeAnuAvailability(
      availabilityRaw,
      configured,
      state,
      quota,
    ),
    state,
    lastCheckAt: asStringOrNull(
      pickFromObjects(objects, [
        'last_check_at',
        'last_checked_at',
        'checked_at',
        'last_success_at',
      ]),
    ),
    lastUsedSource,
    lastUsedSourceLabel:
      asStringOrNull(
        pickFromObjects(objects, ['last_used_source_label', 'lastUsedSourceLabel']),
      ) ?? (lastUsedSource ? ANU_SOURCE_LABELS[lastUsedSource] : null),
    lastUsedAt: asStringOrNull(
      pickFromObjects(objects, ['last_used_at']) ?? lastObj?.at,
    ),
    quota,
    sources,
    lastError: asStringOrNull(pickFromObjects(objects, ['last_error', 'error'])),
    raw: data,
  };
}

export function normalizePlatformDiskInfo(raw: unknown): PlatformDiskInfo {
  return normalizeDiskInfo(raw);
}

function normalizeDiskInfo(raw: unknown): PlatformDiskInfo {
  const data = isObject(raw) ? raw : {};
  const total = asNumber(pickField(data, 'total_bytes', 'total', 'totalBytes', 'total_gb'));
  const free = asNumber(pickField(data, 'free_bytes', 'free', 'freeBytes', 'available_bytes'));
  const usedRaw = asNumber(pickField(data, 'used_bytes', 'used', 'usedBytes'));
  const backups = asNumber(pickField(data, 'backups_bytes', 'backupsBytes', 'backups', 'backup_bytes'));
  const used = usedRaw ?? (total !== null && free !== null ? Math.max(0, total - free) : null);
  return {
    totalBytes: total,
    freeBytes: free,
    usedBytes: used,
    backupsBytes: backups,
    reservedBytes: asNumber(pickField(data, 'reserved_bytes', 'reservedBytes', 'reserved')),
    availableBytes: asNumber(pickField(data, 'upload_available_bytes', 'available_for_upload_bytes'))
      ?? asNumber(pickField(data, 'available_bytes')),
    systemReserveBytes: asNumber(
      pickField(data, 'system_reserve_bytes', 'systemReserveBytes', 'min_free_bytes', 'floor_bytes'),
    ),
  };
}

export function normalizeDiskSpaceStatus(raw: unknown): DiskSpaceStatus {
  const data = requireObject(raw, 'состояние диска');
  if (data.available === false) throw contractError('состояние диска');
  return {
    totalBytes: requireNumber(data.total_bytes ?? data.totalBytes, 'общий объём диска'),
    usedBytes: requireNumber(data.used_bytes ?? data.usedBytes, 'занятое место'),
    freeBytes: requireNumber(data.free_bytes ?? data.freeBytes, 'свободное место'),
    reservedBytes: requireNumber(data.reserved_bytes ?? data.reservedBytes, 'зарезервированное место'),
    systemReserveBytes: requireNumber(
      data.system_reserve_bytes ?? data.systemReserveBytes ?? data.min_free_bytes,
      'системный резерв',
    ),
    availableBytes: requireNumber(data.available_bytes ?? data.availableBytes, 'доступное для загрузки место'),
  };
}

export function normalizePlatformDiskSettings(raw: unknown): PlatformDiskSettings {
  const data = requireObject(raw, 'настройки системного резерва');
  const reserve = requireNumber(
    data.reserve_bytes ?? data.system_reserve_bytes ?? data.reserveBytes,
    'системный резерв',
  );
  return {
    reserveBytes: reserve,
    systemReserveBytes: asNumber(data.system_reserve_bytes ?? data.systemReserveBytes) ?? reserve,
    defaultReserveBytes: asNumber(data.default_reserve_bytes ?? data.defaultReserveBytes) ?? reserve,
    minReserveBytes: asNumber(data.min_reserve_bytes ?? data.minReserveBytes),
    persisted: Boolean(data.persisted),
    disk: normalizeDiskInfo(isObject(data.disk) ? data.disk : data),
    raw: data,
  };
}


export function normalizePlatformResources(raw: unknown): PlatformResources {
  const data = requireObject(raw, 'ресурсы сервера');
  const cpu = isObject(data.cpu) ? data.cpu : {};
  const memory = isObject(data.memory) ? data.memory : isObject(data.ram) ? data.ram : {};
  const diskRaw = isObject(data.disk) ? data.disk : isObject(data.storage) ? data.storage : data;
  const disk = normalizeDiskInfo(diskRaw);
  const breakdown = isObject(data.breakdown) ? data.breakdown : isObject(data.usage) ? data.usage : {};
  const memTotal = asNumber(pickField(memory, 'total_bytes', 'total', 'totalBytes'));
  const memFree = asNumber(pickField(memory, 'free_bytes', 'available_bytes', 'available', 'free'));
  const memUsed = asNumber(pickField(memory, 'used_bytes', 'used', 'usedBytes'))
    ?? (memTotal !== null && memFree !== null ? Math.max(0, memTotal - memFree) : null);
  const loadRaw = pickField(data, 'load_average', 'loadAverage', 'load');
  const cpuPercentRaw = asNumber(pickField(cpu, 'percent', 'usage_percent', 'used_percent'))
    ?? asNumber(pickField(data, 'cpu_percent'));
  return {
    cpuPercent: cpuPercentRaw !== null ? Math.max(0, Math.min(100, cpuPercentRaw)) : null,
    cpuCores: asNumber(pickField(cpu, 'cores', 'count')) ?? asNumber(pickField(data, 'cpu_cores')),
    loadAverage: Array.isArray(loadRaw)
      ? loadRaw.map((value) => asNumber(value)).filter((value): value is number => value !== null)
      : null,
    memoryTotalBytes: memTotal,
    memoryUsedBytes: memUsed,
    memoryFreeBytes: memFree,
    disk,
    musicBytes: asNumber(pickField(breakdown, 'music_bytes', 'music'))
      ?? asNumber(pickField(data, 'music_bytes'))
      ?? asNumber(pickField(diskRaw, 'music_bytes')),
    tempBytes: asNumber(pickField(breakdown, 'temp_bytes', 'temp', 'temporary_bytes'))
      ?? asNumber(pickField(data, 'temp_bytes'))
      ?? asNumber(pickField(diskRaw, 'temp_bytes')),
    backupsBytes: disk.backupsBytes ?? asNumber(pickField(breakdown, 'backups_bytes', 'backups')),
    stationsCount: asNumber(pickField(data, 'stations_count', 'stations')),
    raw: data,
  };
}

function normalizeBackupKind(value: unknown): BackupKind {
  const kind = asString(value).toLowerCase();
  if (kind === 'full' || kind === 'complete' || kind === 'all') return 'full';
  return 'settings_data';
}

export function normalizeBackupPolicy(raw: unknown): BackupPolicy {
  const data = isObject(raw) ? raw : {};
  const source = isObject(data.policy) ? data.policy : data;
  const autoRaw = pickField(source, 'auto_backups', 'autoBackups', 'enabled', 'automatic', 'auto');
  const scheduleRaw = pickField(source, 'schedule', 'periodicity', 'frequency', 'interval');
  const schedule = typeof scheduleRaw === 'string' && scheduleRaw ? scheduleRaw : 'daily';
  const retentionRaw = asNumber(pickField(source, 'retention', 'retention_count', 'keep', 'keep_latest'));
  const stationIdsRaw = pickField(source, 'station_ids', 'stationIds', 'stations', 'station_slugs');
  return {
    autoBackups: asBoolean(autoRaw, false),
    stationIds: Array.isArray(stationIdsRaw)
      ? stationIdsRaw
          .map((item) => (typeof item === 'string' ? item : isObject(item) ? asString(item.id ?? item.slug) : ''))
          .filter(Boolean)
      : [],
    type: normalizeBackupKind(pickField(source, 'type', 'backup_type', 'kind')),
    schedule,
    retention: retentionRaw !== null ? Math.max(1, Math.trunc(retentionRaw)) : 1,
    nextRunAt: asStringOrNull(pickField(source, 'next_run_at', 'nextRunAt', 'next_copy_at')),
    raw: data,
  };
}

export function normalizeBackupItem(raw: unknown): BackupItem | null {
  if (!isObject(raw)) return null;
  const source = isObject(raw.backup) ? raw.backup : raw;
  const id = asString(pickField(source, 'id', 'backup_id'));
  if (!id) return null;
  const statusRaw = asString(pickField(source, 'status', 'state')).toLowerCase();
  const status: BackupItem['status'] =
    statusRaw === 'queued' || statusRaw === 'pending'
      ? 'queued'
      : statusRaw === 'cancelling'
        ? 'cancelling'
        : statusRaw === 'running' || statusRaw === 'in_progress' || statusRaw === 'preparing' || statusRaw === 'creating'
        ? 'running'
        : statusRaw === 'ready' || statusRaw === 'completed' || statusRaw === 'complete' || statusRaw === 'done' || statusRaw === 'success'
          ? 'ready'
          : statusRaw === 'cancelled' || statusRaw === 'canceled'
            ? 'cancelled'
            : statusRaw === 'error' || statusRaw === 'failed'
              ? 'error'
              : 'unknown';
  const progressRaw = asNumber(pickField(source, 'progress', 'percent'));
  const stationRaw = isObject(source.station) ? source.station : null;
  const stationId = asStringOrNull(pickField(source, 'station_id', 'stationId', 'station') && isObject(source.station) ? null : pickField(source, 'station_id', 'stationId')) ?? asStringOrNull(stationRaw?.id);
  const stationSlug = asStringOrNull(pickField(source, 'station_slug', 'stationSlug', 'slug')) ?? asStringOrNull(stationRaw?.slug);
  const stationName = asStringOrNull(pickField(source, 'station_name', 'stationName', 'station_label')) ?? asStringOrNull(stationRaw?.name);
  const canRestoreRaw = pickField(source, 'can_restore', 'restore_available', 'restorable');
  const requiresStopRaw = pickField(source, 'requires_stop', 'needs_stop', 'stops_air');
  const canCancelRaw = pickField(source, 'can_cancel', 'cancellable');
  const downloadRaw = pickField(source, 'download_available', 'downloadAvailable');
  const estimatedSize = asNumber(pickField(source, 'estimate_bytes', 'estimateBytes'));
  return {
    id,
    stationId,
    stationSlug,
    stationName,
    createdAt: asStringOrNull(pickField(source, 'created_at', 'createdAt', 'date')),
    type: normalizeBackupKind(pickField(source, 'type', 'backup_type', 'kind')),
    sizeBytes: asNumber(pickField(source, 'size_bytes', 'sizeBytes', 'size')) ?? (status === 'ready' ? null : estimatedSize),
    status,
    error: asStringOrNull(pickField(source, 'error', 'error_message', 'message')),
    progress: progressRaw === null ? null : Math.min(1, Math.max(0, progressRaw > 1 ? progressRaw / 100 : progressRaw)),
    canCancel: canCancelRaw === undefined ? false : asBoolean(canCancelRaw, false),
    downloadAvailable: typeof downloadRaw === 'boolean' ? downloadRaw : status === 'ready',
    canRestore: canRestoreRaw === undefined ? (status === 'ready' && asString(pickField(source, 'error')) === '' ) : asBoolean(canRestoreRaw),
    requiresStop: typeof requiresStopRaw === 'boolean' ? requiresStopRaw : null,
    raw: source,
  };
}

function isArrayField(source: JsonObject, key: string): boolean {
  return Array.isArray(source[key]);
}

export function normalizeBackupsPayload(raw: unknown): BackupsPayload {
  const data = isObject(raw) ? raw : {};
  const listRaw: unknown[] = Array.isArray(raw)
    ? raw
    : isArrayField(data, 'backups')
      ? (data.backups as unknown[])
      : isArrayField(data, 'items')
        ? (data.items as unknown[])
        : isArrayField(data, 'list')
          ? (data.list as unknown[])
          : [];
  const items = listRaw
    .map(normalizeBackupItem)
    .filter((item): item is BackupItem => item !== null);
  const diskRaw = pickField(data, 'disk', 'storage', 'disk_info') ??
    (isObject(data.usage) ? data.usage : undefined);
  const nextRunAt = asStringOrNull(pickField(data, 'next_run_at', 'nextRunAt'));
  return {
    items,
    disk: diskRaw === undefined ? null : normalizeDiskInfo(diskRaw),
    nextRunAt,
    raw: data,
  };
}

export function normalizeBackupEstimate(raw: unknown): BackupEstimate {
  const data = isObject(raw) ? raw : {};
  const source = isObject(data.estimate) ? data.estimate : data;
  const sizeBytes = asNumber(pickField(source, 'size_bytes', 'sizeBytes', 'estimated_bytes', 'size', 'copy_bytes'));
  const tempBytes = asNumber(pickField(source, 'temp_bytes', 'tempBytes', 'required_temp_bytes', 'temporary_bytes', 'required_bytes'))
    ?? sizeBytes;
  const freeAfterBytes = asNumber(pickField(source, 'free_after_bytes', 'freeAfterBytes', 'remaining_free_bytes', 'remaining_bytes'))
    ?? (asNumber(pickField(source, 'free_bytes')) !== null && tempBytes !== null
      ? Math.max(0, (asNumber(pickField(source, 'free_bytes')) ?? 0) - tempBytes)
      : null);
  const allowedRaw = pickField(source, 'allowed', 'fits', 'can_create', 'ok');
  return {
    sizeBytes,
    tempBytes,
    freeAfterBytes,
    freeBytes: asNumber(pickField(source, 'free_bytes', 'freeBytes', 'available_bytes')),
    totalBytes: asNumber(pickField(source, 'total_bytes', 'totalBytes')),
    allowed: typeof allowedRaw === 'boolean' ? allowedRaw : null,
    reason: asStringOrNull(pickField(source, 'reason', 'message', 'error', 'detail')),
    raw: data,
  };
}

function normalizeUnitStatus(raw: unknown): PlatformServiceUnitStatus | null {
  if (!isObject(raw)) return null;
  const status = asString(raw.status ?? raw.state) || 'unknown';
  return { unit: asStringOrNull(raw.unit), status };
}

export function normalizePlatformServiceStation(raw: unknown): PlatformServiceStation | null {
  if (!isObject(raw)) return null;
  const id = asString(raw.id ?? raw.station_id);
  if (!id) return null;
  const maintenanceState = asStringOrNull(
    raw.maintenance_state ??
      raw.maintenanceState ??
      (isObject(raw.status) ? raw.status.maintenance_state : undefined),
  );
  const maintenanceFlag = isObject(raw.maintenance)
    ? asBoolean(raw.maintenance.active ?? raw.maintenance.enabled ?? raw.maintenance.state, true)
    : asBoolean(raw.maintenance, false);
  return {
    id,
    slug: asStringOrNull(raw.slug),
    name: asString(raw.name, id),
    desiredState: asStringOrNull(raw.desired_state ?? raw.desiredState),
    observedState: asStringOrNull(raw.observed_state ?? raw.observedState),
    backend: normalizeUnitStatus(raw.backend),
    engine: normalizeUnitStatus(raw.engine),
    maintenance:
      maintenanceFlag ||
      ['active', 'maintenance', 'stopped', 'stopping'].includes(
        String(maintenanceState ?? '').toLowerCase(),
      ),
    maintenanceState,
    maintenanceSince: asStringOrNull(raw.maintenance_since ?? raw.maintenanceSince),
    maintenanceReason: asStringOrNull(raw.maintenance_reason ?? raw.maintenanceReason),
    raw,
  };
}

function stringOrObjectList(raw: unknown, ...keys: string[]): string[] {
  let list: unknown = raw;
  if (!Array.isArray(list) && isObject(raw)) {
    for (const key of keys) {
      if (Array.isArray(raw[key])) {
        list = raw[key];
        break;
      }
    }
  }
  if (!Array.isArray(list)) return [];
  const values = list
    .map((item) => {
      if (typeof item === 'string') return item.trim();
      if (!isObject(item)) return '';
      return (
        asString(item.name) ||
        asString(item.slug) ||
        asString(item.id) ||
        asString(item.station_id)
      );
    })
    .filter(Boolean);
  return Array.from(new Set(values));
}

export function normalizePlatformOperation(raw: unknown): PlatformOperation | null {
  if (!isObject(raw)) return null;
  if (isObject(raw.operation) && !('status' in raw) && !('operation_id' in raw)) {
    return normalizePlatformOperation(raw.operation);
  }
  const id = asStringOrNull(raw.operation_id ?? raw.operationId ?? raw.id);
  const status = asString(raw.status ?? raw.state) || 'unknown';
  const scope = asStringOrNull(raw.scope);
  const action = asStringOrNull(raw.action ?? raw.kind);
  const stationId = asStringOrNull(raw.station_id ?? raw.stationId);
  const affectedStations = stringOrObjectList(raw, 'affected_stations', 'affectedStations', 'stations');
  if (!id && !status && !scope && !action) return null;
  return {
    id,
    operationId: asStringOrNull(raw.operation_id ?? raw.operationId ?? raw.id),
    scope,
    action,
    status,
    stationId,
    affectedStations,
    startedAt: asStringOrNull(raw.started_at ?? raw.startedAt ?? raw.created_at ?? raw.createdAt),
    finishedAt: asStringOrNull(raw.finished_at ?? raw.finishedAt ?? raw.completed_at ?? raw.completedAt),
    currentStep: asStringOrNull(raw.current_step ?? raw.currentStep),
    error: asStringOrNull(raw.error ?? raw.error_message ?? raw.errorMessage),
    errorId: diagnosticIdFrom(raw, 'error_id', 'errorId', 'last_error_id', 'lastErrorId'),
    correlationId: diagnosticIdFrom(
      raw,
      'correlation_id',
      'correlationId',
      'last_error_correlation_id',
      'lastErrorCorrelationId',
    ),
    reused: 'reused' in raw ? asBoolean(raw.reused) : undefined,
    deduplicated: 'deduplicated' in raw ? asBoolean(raw.deduplicated) : undefined,
    raw,
  };
}

export function normalizePlatformServices(raw: unknown): PlatformServicesPayload {
  const data = isObject(raw) ? raw : {};
  const list = Array.isArray(raw)
    ? raw
    : Array.isArray(data.services)
      ? data.services
      : Array.isArray(data.items)
        ? data.items
        : [];
  const lastStart = asStringOrNull(data.last_start);
  const lastError = asStringOrNull(data.last_error);
  const fallbackErrorId = diagnosticIdFrom(data, 'last_error_id', 'engine_last_error_id');
  const fallbackErrorCorrelationId = diagnosticIdFrom(
    data,
    'last_error_correlation_id',
    'engine_last_error_correlation_id',
  );
  const services = list
    .map((item): PlatformService | null => {
      try {
        const service = normalizeService(
          item,
          lastStart,
          lastError,
          fallbackErrorId,
          fallbackErrorCorrelationId,
        );
        return { ...service, scope: isObject(item) ? asStringOrNull(item.scope) : null };
      } catch {
        return null;
      }
    })
    .filter((item): item is PlatformService => item !== null);
  const rawStations = Array.isArray(data.stations) ? data.stations : [];
  const stationList = rawStations
    .map(normalizePlatformServiceStation)
    .filter((item): item is PlatformServiceStation => item !== null);
  const maintenanceRaw = data.maintenance;
  const maintenanceState = asStringOrNull(
    data.maintenance_state ??
      data.maintenanceState ??
      (isObject(maintenanceRaw) ? maintenanceRaw.state : undefined),
  );
  const maintenance = isObject(maintenanceRaw)
    ? asBoolean(maintenanceRaw.active ?? maintenanceRaw.enabled, false)
    : asBoolean(maintenanceRaw, ['active', 'maintenance', 'stopped', 'stopping'].includes(String(maintenanceState ?? '').toLowerCase()));
  const maintenanceStationIds =
    isObject(maintenanceRaw) && Array.isArray(maintenanceRaw.station_ids)
      ? maintenanceRaw.station_ids
          .map((item) => asString(item))
          .filter(Boolean)
      : stationList.filter((station) => station.maintenance).map((station) => station.id);
  return {
    services,
    stations: stationList,
    stationCount: asNumber(data.station_count ?? data.stationCount) ?? stationList.length,
    maintenance,
    maintenanceState,
    maintenanceStationIds,
    platformOperation: normalizePlatformOperation(
      data.platform_operation ?? data.platformOperation ?? data.operation ?? null,
    ),
    lastStart,
    lastError,
    raw: data,
  };
}

/* ------------------------------------------------------------------ */
/* Публичные методы                                                    */
/* ------------------------------------------------------------------ */

export interface AnuCheckOutcome {
  ok: boolean;
  category: string | null;
  cached: boolean;
  retryable: boolean;
  status: RandomnessStatus | null;
  stationAnu: StationAnuStatus | null;
  platformAnu: PlatformAnuStatus | null;
  raw: unknown;
}

function normalizeAnuCheckOutcome(raw: unknown): AnuCheckOutcome {
  const data = isObject(raw) ? raw : {};
  const statusRaw = data.status;
  let status: RandomnessStatus | null = null;
  let stationAnu: StationAnuStatus | null = null;
  let platformAnu: PlatformAnuStatus | null = null;
  if (isObject(statusRaw)) {
    if (isObject(statusRaw.sources)) {
      try {
        status = normalizeRandomnessStatus(statusRaw);
        stationAnu = normalizeStationAnu(statusRaw, data);
      } catch {
        status = null;
      }
    } else {
      try {
        platformAnu = normalizePlatformAnu(statusRaw);
        stationAnu = normalizeStationAnu(statusRaw, data);
      } catch {
        /* необязательное вложенное состояние */
      }
    }
  }
  return {
    ok: asBoolean(data.ok, false),
    category: asStringOrNull(data.category ?? data.error_code),
    cached: asBoolean(data.cached, false),
    retryable: asBoolean(data.retryable, false),
    status,
    stationAnu,
    platformAnu,
    raw,
  };
}

async function publicStations(publicOrigin = '', signal?: AbortSignal): Promise<StationSummary[]> {
  const raw = await request<unknown>('/api/public/stations', { publicOrigin, anonymous: true, signal });
  updateOriginPoolFromPayload(raw);
  return normalizePublicStationList(raw);
}

async function publicStation(slug: string, publicOrigin = '', signal?: AbortSignal): Promise<StationSummary> {
  const raw = await request<unknown>(`/api/public/stations/${encodeURIComponent(slug)}`, {
    publicOrigin, anonymous: true, signal,
  });
  updateOriginPoolFromPayload(raw);
  return normalizePublicStation(raw);
}

async function publicNowPlaying(
  slug: string,
  publicOrigin = '',
  signal?: AbortSignal,
): Promise<NowPlaying> {
  const raw = await request<unknown>(`/api/public/stations/${encodeURIComponent(slug)}/now-playing`, {
    publicOrigin, anonymous: true, signal,
  });
  updateOriginPoolFromPayload(raw);
  return normalizeNowPlaying(raw);
}

async function publicHistory(
  slug: string,
  limit = 10,
  publicOrigin = '',
  signal?: AbortSignal,
): Promise<HistoryEntry[]> {
  const raw = await request<unknown>(`/api/public/stations/${encodeURIComponent(slug)}/history`, {
    query: { limit }, publicOrigin, anonymous: true, signal,
  });
  updateOriginPoolFromPayload(raw);
  return pickArray(raw, 'items')
    .map(normalizeHistoryEntry)
    .filter((entry): entry is HistoryEntry => entry !== null)
    .map((entry) => ({ ...entry, coverUrl: withPublicOrigin(entry.coverUrl, publicOrigin) }));
}

async function publicQueue(
  slug: string,
  publicOrigin = '',
  signal?: AbortSignal,
): Promise<PublicQueue> {
  const raw = await request<unknown>(`/api/public/stations/${encodeURIComponent(slug)}/queue`, {
    publicOrigin, anonymous: true, signal,
  });
  const queue = normalizePublicQueue(raw);
  return {
    ...queue,
    items: queue.items.map((item) => ({
      ...item,
      coverUrl: withPublicOrigin(item.coverUrl, publicOrigin),
    })),
  };
}

function publicEventsUrl(slug: string, origin = ''): string {
  return `${origin}/api/public/stations/${encodeURIComponent(slug)}/events`;
}

/* ------------------------------------------------------------------ */
/* Авторизация                                                         */
/* ------------------------------------------------------------------ */

function parseAuthPayload(raw: unknown, loginResponse = false): MeResult {
  const data = isObject(raw) ? raw : {};
  const userRaw = data.user ?? data.account ?? (data.username ? data : null);
  const user = normalizeAuthUser(userRaw);
  const authenticated = loginResponse
    ? Boolean(user) || asBoolean(data.authenticated, false) || asBoolean(data.ok, false)
    : asBoolean(data.authenticated, Boolean(user));
  const stationSource = data.stations ?? data.station_list ?? (isObject(userRaw) ? userRaw.stations : undefined);
  return {
    authenticated,
    csrfToken: asStringOrNull(data.csrf_token ?? data.csrfToken),
    user,
    stations: normalizeStationList(stationSource ?? []),
  };
}

async function authMe(): Promise<MeResult> {
  return parseAuthPayload(await request<unknown>('/api/auth/me'));
}

async function authLogin(username: string, password: string): Promise<LoginResult> {
  const raw = await request<unknown>('/api/auth/login', {
    method: 'POST',
    body: { username, password },
  });
  const parsed = parseAuthPayload(raw, true);
  if (!parsed.user && !parsed.authenticated) {
    throw new ApiError(401, 'Неверный логин или пароль', 'invalid_credentials');
  }
  return {
    ok: true,
    csrfToken: parsed.csrfToken,
    user: parsed.user,
    stations: parsed.stations,
  };
}

async function authLogout(): Promise<void> {
  await request<unknown>('/api/auth/logout', { method: 'POST' });
}

async function authChangePassword(current: string, next: string): Promise<void> {
  await request<unknown>('/api/auth/change-password', {
    method: 'POST',
    body: { current_password: current, new_password: next, current, new: next },
  });
}

/* ------------------------------------------------------------------ */
/* Станции и их конфигурация                                           */
/* ------------------------------------------------------------------ */

async function stationsList(): Promise<StationSummary[]> {
  const raw = await request<unknown>('/api/admin/stations');
  updateOriginPoolFromPayload(raw);
  return normalizeStationList(raw);
}

async function stationCreate(
  payload: {
    name: string;
    slug?: string;
    description?: string;
    genre?: string;
    icon?: string;
    color?: string;
  },
  options: { idempotencyKey?: string } = {},
): Promise<StationSummary> {
  const body: Record<string, unknown> = {
    name: payload.name,
    description: payload.description ?? '',
    genre: payload.genre ?? '',
    icon: payload.icon,
    color: payload.color,
  };
  if (payload.slug) body.slug = payload.slug;
  const idempotencyKey = options.idempotencyKey?.trim();
  const headers: Record<string, string> = {};
  if (idempotencyKey) headers['Idempotency-Key'] = idempotencyKey;
  const raw = await request<unknown>('/api/admin/stations', {
    method: 'POST',
    body,
    headers,
  });
  updateOriginPoolFromPayload(raw);
  const station = normalizeStationSummary(raw);
  if (station) return station;
  if (isObject(raw) && isObject(raw.station)) {
    const nested = normalizeStationSummary(raw.station);
    if (nested) return nested;
  }
  throw contractError('созданная станция');
}

async function stationDeletePreview(slug: string): Promise<StationDeletePreview> {
  const raw = await request<unknown>(stationAdminPath('/delete-preview', slug));
  return normalizeStationDeletePreview(raw, '', slug);
}

export interface StationDeleteOutcome {
  complete: boolean;
  message: string | null;
  code: string | null;
  detail: Record<string, unknown> | null;
  errorId: string | null;
  correlationId: string | null;
}

/** Проверяет ответ DELETE станции: HTTP 200 с tombstone/частичным результатом не успех. */
export function stationDeleteOutcome(raw: unknown): StationDeleteOutcome {
  if (!isObject(raw)) {
    return { complete: true, message: null, code: null, detail: null, errorId: null, correlationId: null };
  }
  const detailRaw = isObject(raw.detail) ? raw.detail : isObject(raw.error) ? raw.error : null;
  const source = detailRaw ?? raw;
  const status = asString(source.status ?? raw.status).toLowerCase();
  const incomplete =
    raw.ok === false ||
    raw.deleted === false ||
    raw.incomplete === true ||
    source.incomplete === true ||
    raw.complete === false ||
    source.complete === false ||
    raw.partial === true ||
    source.partial === true ||
    raw.tombstone === true ||
    source.tombstone === true ||
    ['incomplete', 'tombstone', 'partial', 'failed', 'error', 'pending'].includes(status);
  if (!incomplete) {
    return { complete: true, message: null, code: null, detail: null, errorId: null, correlationId: null };
  }
  const message =
    asStringOrNull(raw.message) ??
    asStringOrNull(source.message) ??
    (typeof raw.error === 'string' ? raw.error : null) ??
    'Станция удалена не полностью. Повторите попытку.';
  const code =
    asStringOrNull(source.code) ??
    asStringOrNull(raw.code) ??
    (['incomplete', 'tombstone', 'partial', 'failed', 'error', 'pending'].includes(status)
      ? `delete_${status}`
      : 'delete_incomplete');
  return {
    complete: false,
    message,
    code,
    detail:
      detailRaw ??
      (isObject(raw.result) ? raw.result : raw),
    errorId:
      asStringOrNull(source.error_id ?? raw.error_id ?? source.errorId ?? raw.errorId),
    correlationId:
      asStringOrNull(
        source.correlation_id ?? raw.correlation_id ?? source.correlationId ?? raw.correlationId,
      ),
  };
}

export interface StationDeleteResult {
  stationId: string | null;
  slug: string | null;
}

/**
 * Клиентский предел ожидания DELETE станции. Реальная очистка файлов/БД
 * выполняется на сервере синхронно и для большой станции может занимать
 * заметное время; по истечении предела клиент прекращает ждать и показывает
 * честную ошибку с возможностью проверить состояние и повторить удаление.
 */
export const STATION_DELETE_TIMEOUT_MS = 120_000;

export const STATION_DELETE_TIMEOUT_MESSAGE =
  'Превышено время ожидания удаления. Проверьте состояние станции и повторите.';

function stationDeleteTimeoutError(): ApiError {
  return new ApiError(0, STATION_DELETE_TIMEOUT_MESSAGE, 'delete_timeout');
}

async function stationDelete(
  slug: string,
  confirmName: string,
  options: { stationId?: string | null; revision?: number | null } = {},
): Promise<StationDeleteResult> {
  const body: Record<string, unknown> = { confirm_name: confirmName };
  if (options.stationId) body.station_id = options.stationId;
  if (typeof options.revision === 'number' && Number.isFinite(options.revision)) {
    body.revision = options.revision;
  }
  const controller = new AbortController();
  let timedOut = false;
  const timer = setTimeout(() => {
    timedOut = true;
    controller.abort();
  }, STATION_DELETE_TIMEOUT_MS);
  let raw: unknown;
  try {
    raw = await request<unknown>(stationAdminPath('', slug), {
      method: 'DELETE',
      body,
      signal: controller.signal,
    });
    if (timedOut) throw stationDeleteTimeoutError();
  } catch (caught) {
    if (timedOut) throw stationDeleteTimeoutError();
    if (caught instanceof DOMException && caught.name === 'AbortError') {
      throw stationDeleteTimeoutError();
    }
    throw caught;
  } finally {
    clearTimeout(timer);
  }
  const outcome = stationDeleteOutcome(raw);
  if (!outcome.complete) {
    throw new ApiError(
      409,
      outcome.message ?? 'Станция удалена не полностью. Повторите попытку.',
      outcome.code ?? 'delete_incomplete',
      {
        detail: outcome.detail,
        errorId: outcome.errorId,
        correlationId: outcome.correlationId,
      },
    );
  }
  const data = isObject(raw) ? raw : {};
  return {
    stationId: asStringOrNull(
      data.deleted_station_id ?? data.station_id ?? data.stationId ?? data.id,
    ),
    slug: asStringOrNull(data.slug ?? data.station_slug ?? data.deleted_slug ?? data.alias),
  };
}

async function stationTracksCount(slug: string): Promise<number> {
  const raw = await request<unknown>(stationAdminPath('/tracks', slug), {
    query: { limit: 1 },
  });
  const data = requireObject(raw, 'список треков станции');
  const total = requireNumber(data.total, 'total треков станции');
  if (!Number.isFinite(total) || total < 0) throw contractError('total треков станции');
  return total;
}

async function stationConfigGet(slug: string): Promise<StationConfig> {
  const raw = await request<unknown>(stationAdminPath('/config', slug));
  updateOriginPoolFromPayload(raw);
  return normalizeStationConfig(raw, slug);
}

function normalizeStationConfigApply(raw: unknown, slug: string): StationConfigApplyResult {
  const data = isObject(raw) ? raw : {};
  const nestedStation = isObject(data.station) ? data.station : null;
  const runtimeRaw =
    pickField(data, 'runtime_apply', 'runtimeApply')
    ?? (nestedStation ? pickField(nestedStation, 'runtime_apply', 'runtimeApply') : undefined);
  const runtimeApply = normalizeRuntimeApply(runtimeRaw);
  const okRaw = data.ok ?? data.applied;
  const ok = typeof okRaw === 'boolean'
    ? okRaw
    : runtimeApply
      ? runtimeApply.applied && !runtimeApply.error
      : false;
  const restartedRaw = data.restarted ?? data.restarted_engine ?? data.engine_restarted;
  const restarted = typeof restartedRaw === 'boolean'
    ? restartedRaw
    : runtimeApply && typeof runtimeApply.raw.restarted === 'boolean'
      ? (runtimeApply.raw.restarted as boolean)
      : null;
  const errorId =
    diagnosticIdFrom(data, 'error_id', 'errorId', 'last_error_id', 'lastErrorId')
    ?? runtimeApply?.errorId
    ?? null;
  const stationRaw = nestedStation ?? (isObject(data.config) ? data.config : null);
  return {
    ok,
    runtimeApply,
    restarted,
    station: stationRaw ? normalizeStationConfig(stationRaw, slug) : null,
    errorId,
    raw: data,
  };
}

async function stationConfigApply(slug: string): Promise<StationConfigApplyResult> {
  const raw = await request<unknown>(stationAdminPath('/config/apply', slug), {
    method: 'POST',
  });
  updateOriginPoolFromPayload(raw);
  return normalizeStationConfigApply(raw, slug);
}

async function stationConfigUpdate(slug: string, patch: StationConfigPatch): Promise<StationConfig> {
  const body: Record<string, unknown> = { ...patch };
  if (patch.anu_mode === 'inherit') delete body.anu_key;
  const raw = await request<unknown>(stationAdminPath('/config', slug), {
    method: 'PUT',
    body,
  });
  updateOriginPoolFromPayload(raw);
  if (
    isObject(raw) &&
    (raw.slug !== undefined || raw.name !== undefined || raw.station !== undefined ||
      raw.config !== undefined || raw.effective !== undefined || raw.revision !== undefined)
  ) {
    return normalizeStationConfig(raw, slug);
  }
  return stationConfigGet(slug);
}

function hasDefaultPlaylistField(raw: unknown): boolean {
  if (!isObject(raw)) return false;
  const source = isObject(raw.settings) ? raw.settings : raw;
  return Object.prototype.hasOwnProperty.call(source, 'default_playlist_id');
}

async function stationDefaultPlaylistUpdate(
  slug: string,
  defaultPlaylistId: string,
): Promise<Settings> {
  const raw = await request<unknown>(stationAdminPath('/default-playlist', slug), {
    method: 'PUT',
    body: { default_playlist_id: defaultPlaylistId },
  });
  if (hasDefaultPlaylistField(raw)) {
    return normalizeSettings(raw);
  }
  return normalizeSettings(
    await request<unknown>(stationAdminPath('/settings', slug)),
  );
}

async function stationScheduleEnabledUpdate(slug: string, enabled: boolean): Promise<Settings> {
  const raw = await request<unknown>(stationAdminPath('/schedule-enabled', slug), {
    method: 'PUT',
    body: { schedule_enabled: enabled },
  });
  return normalizeSettings(raw);
}

async function stationLogoRandomDraft(): Promise<LogoChoice> {
  const raw = await request<unknown>('/api/admin/logo/random', { method: 'POST', body: {} });
  return normalizeLogoChoice(raw);
}

async function stationLogoRandom(slug: string): Promise<LogoChoice> {
  const raw = await request<unknown>(stationAdminPath('/logo/random', slug), {
    method: 'POST',
    body: {},
  });
  return normalizeLogoChoice(raw);
}

async function stationAnuCheck(slug: string, apiKey: string): Promise<AnuCheckOutcome> {
  const raw = await request<unknown>(stationAdminPath('/anu/check', slug), {
    method: 'POST',
    body: { api_key: apiKey },
  });
  return normalizeAnuCheckOutcome(raw);
}

/* ------------------------------------------------------------------ */
/* Платформа (владелец)                                                */
/* ------------------------------------------------------------------ */

async function platformDefaultsGet(): Promise<PlatformDefaults> {
  return normalizePlatformDefaults(await request<unknown>('/api/platform/defaults'));
}

async function platformDefaultsUpdate(payload: {
  bitrate: number;
  timezone: string;
  transition: string;
  revision?: number | null;
}): Promise<PlatformDefaults> {
  const body: Record<string, unknown> = {
    bitrate: payload.bitrate,
    timezone: payload.timezone,
    transition: payload.transition,
    schedule_timezone: payload.timezone,
    default_transition: payload.transition,
  };
  if (payload.revision !== null && payload.revision !== undefined) body.revision = payload.revision;
  const raw = await request<unknown>('/api/platform/defaults', { method: 'PUT', body });
  if (isObject(raw) && (raw.bitrate !== undefined || raw.defaults !== undefined || raw.schedule_timezone !== undefined)) {
    return normalizePlatformDefaults(raw);
  }
  return platformDefaultsGet();
}

async function platformAnuGet(): Promise<PlatformAnuStatus> {
  return normalizePlatformAnu(await request<unknown>('/api/platform/anu'));
}

async function platformAnuUpdate(apiKey: string): Promise<PlatformAnuMutationResult> {
  const raw = await request<unknown>('/api/platform/anu', {
    method: 'PUT',
    body: { api_key: apiKey },
  });
  const status = normalizePlatformAnu(raw);
  const applyResults = normalizeApplyResults(raw);
  return {
    status,
    applyResults,
    affectedStations: applyResults?.affectedStations ?? [],
  };
}

async function platformAnuDelete(): Promise<PlatformAnuMutationResult> {
  const raw = await request<unknown>('/api/platform/anu', { method: 'DELETE' });
  const status = normalizePlatformAnu(raw);
  const applyResults = normalizeApplyResults(raw);
  return {
    status,
    applyResults,
    affectedStations: applyResults?.affectedStations ?? [],
  };
}

async function platformEffectiveSettingsApply(): Promise<PlatformEffectiveApplyResult> {
  return normalizePlatformEffectiveApply(
    await request<unknown>('/api/platform/effective-settings/apply', {
      method: 'POST',
    }),
  );
}

async function platformAnuCheck(apiKey: string): Promise<AnuCheckOutcome> {
  return normalizeAnuCheckOutcome(
    await request<unknown>('/api/platform/anu/check', {
      method: 'POST',
      body: { api_key: apiKey },
    }),
  );
}

async function platformDomainsGet(check: boolean, signal: AbortSignal): Promise<AdminOriginsStatus> {
  const raw = await request<unknown>(check ? '/api/platform/domains/check' : '/api/platform/domains', {
    method: check ? 'POST' : 'GET',
    signal,
  });
  const parsed = parseOriginPoolPayload(raw);
  updateOriginPoolFromPayload(raw, { replaceAllowlist: parsed.hasAllowlist });
  return normalizeAdminOriginsStatus(raw);
}

async function platformResourcesGet(): Promise<PlatformResources> {
  return normalizePlatformResources(await request<unknown>('/api/platform/resources'));
}

async function platformDiskGet(): Promise<PlatformDiskSettings> {
  return normalizePlatformDiskSettings(await request<unknown>('/api/platform/disk'));
}

async function platformDiskUpdate(reserveBytes: number): Promise<PlatformDiskSettings> {
  return normalizePlatformDiskSettings(
    await request<unknown>('/api/platform/disk/reserve', {
      method: 'PUT',
      body: { reserve_bytes: reserveBytes },
    }),
  );
}

async function platformServicesGet(signal?: AbortSignal): Promise<PlatformServicesPayload> {
  return normalizePlatformServices(await request<unknown>('/api/platform/services', { signal }));
}

function normalizeStationServiceAction(raw: unknown): StationServiceActionResult {
  const data = requireObject(raw, 'результат управления службами станции');
  const rawServices = isObject(data.services) ? data.services : null;
  const services: StationServiceUnitStatuses | null = rawServices
    ? {
        backend: normalizeUnitStatus(rawServices.backend),
        engine: normalizeUnitStatus(rawServices.engine),
      }
    : null;
  const rawRuntime = isObject(data.runtime) ? data.runtime : null;
  const runtime: StationServiceRuntime | null = rawRuntime
    ? {
        desiredState: asStringOrNull(rawRuntime.desired_state ?? rawRuntime.desiredState),
        observedState: asStringOrNull(rawRuntime.observed_state ?? rawRuntime.observedState),
        lastError: asStringOrNull(rawRuntime.last_error ?? rawRuntime.lastError),
      }
    : null;
  const station = isObject(data.station) ? data.station : null;
  return {
    ok: asBoolean(data.ok, true),
    operationId: asStringOrNull(data.operation_id ?? data.operationId),
    correlationId: diagnosticIdFrom(data, 'correlation_id', 'correlationId'),
    stationId: asString(data.station_id ?? data.stationId),
    action: asString(data.action),
    maintenance: asBoolean(data.maintenance, maintenanceActive(data)),
    maintenanceState: asStringOrNull(data.maintenance_state ?? data.maintenanceState),
    maintenanceSince: asStringOrNull(data.maintenance_since ?? data.maintenanceSince),
    station,
    services,
    runtime,
    errorId: diagnosticIdFrom(data, 'error_id', 'errorId'),
    raw: data,
  };
}

async function platformStationServiceAction(
  stationId: string,
  action: 'start' | 'stop' | 'restart',
  signal?: AbortSignal,
): Promise<StationServiceActionResult> {
  const raw = await request<unknown>(
    `/api/platform/stations/${encodeURIComponent(stationId)}/services/${action}`,
    { method: 'POST', signal },
  );
  return normalizeStationServiceAction(raw);
}

function normalizeRadioRestart(raw: unknown): RadioRestartResult {
  const data = requireObject(raw, 'запуск перезапуска радиоплатформы');
  const operationId = asStringOrNull(data.operation_id ?? data.operationId);
  if (!operationId) throw contractError('operation_id перезапуска платформы');
  const scope = asString(data.scope) || 'all_radio';
  return {
    operationId,
    scope,
    status: asString(data.status) || 'queued',
    affectedStations: stringOrObjectList(
      data,
      'affected_stations',
      'affectedStations',
      'stations',
    ),
    reused: asBoolean(data.reused, false),
    deduplicated: asBoolean(data.deduplicated, false),
    raw: data,
  };
}

async function platformRadioRestart(): Promise<RadioRestartResult> {
  const raw = await request<unknown>('/api/platform/services/radio/restart', {
    method: 'POST',
  });
  return normalizeRadioRestart(raw);
}

async function platformServiceOperation(
  operationId: string,
  signal?: AbortSignal,
): Promise<PlatformOperation> {
  const raw = await request<unknown>(
    `/api/platform/services/operations/${encodeURIComponent(operationId)}`,
    { signal },
  );
  const normalized = normalizePlatformOperation(raw);
  if (!normalized) throw contractError('статус операции платформы');
  return normalized;
}

async function platformBackupsPolicyGet(): Promise<BackupPolicy> {
  return normalizeBackupPolicy(await request<unknown>('/api/platform/backups/policy'));
}

async function platformBackupsPolicyUpdate(policy: BackupPolicy): Promise<BackupPolicy> {
  const body: Record<string, unknown> = {
    ...policy.raw,
    auto_backups: policy.autoBackups,
    station_ids: policy.stationIds,
    type: policy.type,
    schedule: policy.schedule,
    retention: policy.retention,
  };
  const raw = await request<unknown>('/api/platform/backups/policy', { method: 'PUT', body });
  if (isObject(raw) && (raw.auto_backups !== undefined || raw.policy !== undefined || raw.enabled !== undefined)) {
    return normalizeBackupPolicy(raw);
  }
  return platformBackupsPolicyGet();
}

async function platformBackupsList(): Promise<BackupsPayload> {
  return normalizeBackupsPayload(await request<unknown>('/api/platform/backups'));
}

async function platformBackupCreate(payload: {
  stationId: string;
  type: BackupKind;
}): Promise<BackupItem> {
  const raw = await request<unknown>('/api/platform/backups', {
    method: 'POST',
    body: { station_id: payload.stationId, type: payload.type },
  });
  const item = normalizeBackupItem(raw);
  if (item) return item;
  if (isObject(raw) && isObject(raw.backup)) {
    const nested = normalizeBackupItem(raw.backup);
    if (nested) return nested;
  }
  throw contractError('созданная резервная копия');
}

function platformBackupDownloadUrl(id: string): string {
  return `/api/platform/backups/${encodeURIComponent(id)}/download`;
}

async function platformBackupDelete(id: string): Promise<BackupDeleteResult> {
  const raw = await request<unknown>(`/api/platform/backups/${encodeURIComponent(id)}`, { method: 'DELETE' });
  return normalizeBackupDeleteResult(raw);
}

async function platformBackupRestore(id: string): Promise<BackupRestoreResult> {
  const raw = await request<unknown>(`/api/platform/backups/${encodeURIComponent(id)}/restore`, {
    method: 'POST',
    body: { confirm: true },
  });
  return normalizeBackupRestoreResult(raw);
}

async function platformBackupCancel(id: string): Promise<{ cancelling: boolean; cancelled: boolean; raw: Record<string, unknown> }> {
  const raw = await request<unknown>(`/api/platform/backups/${encodeURIComponent(id)}/cancel`, { method: 'POST' });
  const data = isObject(raw) ? raw : {};
  return {
    cancelling: Boolean(data.cancelling),
    cancelled: Boolean(data.cancelled),
    raw: data,
  };
}

async function platformBackupEstimate(payload: {
  stationId: string;
  type: BackupKind;
}): Promise<BackupEstimate> {
  const raw = await request<unknown>('/api/platform/backups/estimate', {
    query: { station_id: payload.stationId, type: payload.type },
  });
  return normalizeBackupEstimate(raw);
}

async function platformAdminsList(): Promise<PlatformAdmins> {
  return normalizePlatformAdmins(await request<unknown>('/api/platform/admins'));
}

function adminAccountFromResponse(raw: unknown): AdminAccount {
  const account = normalizeAdminAccount(raw);
  if (account) return account;
  if (isObject(raw) && isObject(raw.account)) {
    const nested = normalizeAdminAccount(raw.account);
    if (nested) return nested;
  }
  throw contractError('учётная запись');
}

async function platformAccountUpdate(
  accountId: string,
  payload: { stationIds: string[]; canCreate: boolean; revision?: number | null },
): Promise<AdminAccount> {
  const body: Record<string, unknown> = {
    station_ids: payload.stationIds,
    can_create: payload.canCreate,
  };
  if (payload.revision !== null && payload.revision !== undefined) body.revision = payload.revision;
  const raw = await request<unknown>(`/api/platform/accounts/${encodeURIComponent(accountId)}`, {
    method: 'PATCH',
    body,
  });
  return adminAccountFromResponse(raw);
}

async function platformAccountBlock(
  accountId: string,
  revision?: number | null,
): Promise<AdminAccount> {
  const raw = await request<unknown>(
    `/api/platform/accounts/${encodeURIComponent(accountId)}/block`,
    {
      method: 'POST',
      body: revision !== null && revision !== undefined ? { revision } : {},
    },
  );
  return adminAccountFromResponse(raw);
}

async function platformAccountUnblock(
  accountId: string,
  revision?: number | null,
): Promise<AdminAccount> {
  const raw = await request<unknown>(
    `/api/platform/accounts/${encodeURIComponent(accountId)}/unblock`,
    {
      method: 'POST',
      body: revision !== null && revision !== undefined ? { revision } : {},
    },
  );
  return adminAccountFromResponse(raw);
}

async function platformAccountDelete(
  accountId: string,
  revision?: number | null,
): Promise<void> {
  await request<unknown>(`/api/platform/accounts/${encodeURIComponent(accountId)}`, {
    method: 'DELETE',
    body: revision !== null && revision !== undefined ? { revision } : {},
  });
}

async function platformAccountResetPassword(accountId: string): Promise<ShareLinks> {
  const raw = await request<unknown>(
    `/api/platform/accounts/${encodeURIComponent(accountId)}/reset-password`,
    { method: 'POST', body: {} },
  );
  updateOriginPoolFromPayload(raw);
  return normalizeShareLinks(raw);
}

async function platformInvitationsList(): Promise<InvitationState[]> {
  return normalizeInvitationList(await request<unknown>('/api/platform/invitations'));
}

async function platformInvitationCreate(payload: {
  stationIds: string[];
  canCreate: boolean;
  ttlHours: number;
}): Promise<InvitationCreated> {
  const raw = await request<unknown>('/api/platform/invitations', {
    method: 'POST',
    body: {
      station_ids: payload.stationIds,
      can_create: payload.canCreate,
      ttl_hours: payload.ttlHours,
    },
  });
  updateOriginPoolFromPayload(raw);
  return normalizeInvitationCreated(raw);
}

async function platformInvitationDelete(id: string): Promise<void> {
  await request<unknown>(`/api/platform/invitations/${encodeURIComponent(id)}`, { method: 'DELETE' });
}

async function invitationDetails(token: string): Promise<InviteDetails> {
  return normalizeInviteDetails(await request<unknown>(`/api/invitations/${encodeURIComponent(token)}`));
}

async function invitationAccept(
  token: string,
  username: string,
  password: string,
): Promise<void> {
  await request<unknown>(`/api/invitations/${encodeURIComponent(token)}/accept`, {
    method: 'POST',
    body: { username, password },
  });
}

async function passwordResetDetails(token: string): Promise<{
  valid: boolean;
  username: string | null;
  expiresAt: string | null;
  raw: unknown;
}> {
  const raw = await request<unknown>(`/api/password-reset/${encodeURIComponent(token)}`);
  const data = isObject(raw) ? raw : {};
  const expiresAt = asStringOrNull(data.expires_at ?? data.expiresAt);
  const validRaw = data.valid ?? data.active;
  let valid = typeof validRaw === 'boolean'
    ? validRaw
    : expiresAt && Number.isFinite(Date.parse(expiresAt))
      ? Date.parse(expiresAt) > Date.now()
      : true;
  if (data.used || data.revoked || data.accepted_at) valid = false;
  return {
    valid,
    username: asStringOrNull(data.username ?? data.login),
    expiresAt,
    raw: data,
  };
}

async function passwordResetSubmit(token: string, password: string): Promise<void> {
  await request<unknown>(`/api/password-reset/${encodeURIComponent(token)}`, {
    method: 'POST',
    body: { password, new_password: password },
  });
}

/* ------------------------------------------------------------------ */
/* Медиатека                                                           */
/* ------------------------------------------------------------------ */

async function tracksList(query: TrackQuery = {}): Promise<TrackPage> {
  const raw = await request<unknown>(stationAdminPath('/tracks'), {
    query: {
      q: query.q,
      sort: query.sort,
      order: query.order,
      limit: query.limit,
      offset: query.offset,
      has_proposal: query.hasProposal ? '1' : undefined,
    },
  });
  const data = requireObject(raw, 'список треков');
  const items = requireArray(data.items, 'items треков').map((item) => {
    const track = normalizeTrack(item);
    if (!track) throw contractError('трек в медиатеке');
    return track;
  });
  const libraryObj = requireObject(data.library, 'library в списке треков');
  const proposalTracksRaw =
    data.proposal_tracks_total ?? data.proposalTracksTotal ?? data.proposal_tracks;
  const proposalTracksTotal = asNumber(proposalTracksRaw) ?? 0;
  return {
    items,
    total: requireNumber(data.total, 'total треков'),
    library: {
      count: requireNumber(libraryObj.count, 'library.count'),
      bytes: requireNumber(libraryObj.bytes, 'library.bytes'),
    },
    proposalTracksTotal: Math.max(0, Math.trunc(proposalTracksTotal)),
  };
}

async function tracksIds(query: { q?: string; excludePlaylistId?: string } = {}): Promise<TrackIdPage> {
  const raw = await request<unknown>(stationAdminPath('/tracks/ids'), {
    query: { q: query.q, exclude_playlist_id: query.excludePlaylistId },
  });
  return normalizeTrackIds(raw);
}

function normalizeTrackResponse(raw: unknown, what: string): Track {
  const data = isObject(raw) ? raw : {};
  const track = normalizeTrack(data.track ?? raw);
  if (!track) throw contractError(what);
  return track;
}

interface TrackEditorInput {
  title: string;
  artist: string | null;
  album: string | null;
  coverAction: 'keep' | 'replace' | 'revert';
  cover?: File | null;
}

async function trackUpdate(id: string, payload: TrackEditorInput): Promise<Track> {
  const form = new FormData();
  form.append('title', payload.title);
  form.append('artist', payload.artist ?? '');
  form.append('album', payload.album ?? '');
  form.append('cover_action', payload.coverAction);
  if (payload.cover) form.append('cover', payload.cover, payload.cover.name);
  const raw = await request<unknown>(stationAdminPath(`/tracks/${encodeURIComponent(id)}`), {
    method: 'PUT',
    body: form,
  });
  return normalizeTrackResponse(raw, 'обновлённый трек');
}

async function trackUploadCover(id: string, file: File): Promise<Track> {
  const form = new FormData();
  form.append('file', file, file.name);
  const raw = await request<unknown>(stationAdminPath(`/tracks/${encodeURIComponent(id)}/cover`), {
    method: 'POST',
    body: form,
  });
  return normalizeTrackResponse(raw, 'обложка трека');
}

async function trackResetCover(id: string): Promise<Track> {
  const raw = await request<unknown>(stationAdminPath(`/tracks/${encodeURIComponent(id)}/cover`), {
    method: 'DELETE',
  });
  return normalizeTrackResponse(raw, 'исходная обложка трека');
}

export function trackDownloadUrl(id: string, mode: 'tags' | 'original'): string {
  return stationAdminPath(`/tracks/${encodeURIComponent(id)}/download?mode=${mode}`);
}

/* ------------------------------------------------------------------ */
/* Пакеты загрузки                                                     */
/* ------------------------------------------------------------------ */

async function uploadBatchGet(batchId: string): Promise<UploadBatch> {
  const raw = await request<unknown>(stationAdminPath(`/uploads/${encodeURIComponent(batchId)}`));
  return normalizeUploadBatch(raw);
}

function normalizeReplaceDecision(raw: unknown): ReplaceDecisionResult | null {
  if (!isObject(raw)) return null;
  const status = asString(raw.status);
  if (
    status !== 'replaced' &&
    status !== 'identical' &&
    status !== 'stale' &&
    status !== 'failed'
  ) {
    return null;
  }
  return {
    status,
    replaced: asBoolean(raw.replaced),
    identical: asBoolean(raw.identical) || status === 'identical',
    trackId: asStringOrNull(raw.track_id),
    track: normalizeTrack(raw.track),
    engineSynced: asBoolean(raw.engine_synced),
    error: asStringOrNull(raw.error),
    application: 'application' in raw ? normalizeApplication(raw.application) : null,
    stateRevision: asNumber(raw.state_revision),
    appliedRevision: asNumber(raw.applied_revision),
  };
}

function normalizeReplaceBatchItem(raw: unknown): ReplaceBatchItem | null {
  if (!isObject(raw)) return null;
  const id = asStringOrNull(raw.id);
  if (!id) return null;
  return {
    id,
    status: asStringOrNull(raw.status) ?? 'failed',
    trackId: asStringOrNull(raw.track_id),
    error: asStringOrNull(raw.error),
  };
}

function normalizeReplaceBatchResult(raw: unknown): ReplaceBatchResult {
  const data = requireObject(raw, 'результат массовой замены');
  return {
    replaced: asNumber(data.replaced) ?? 0,
    skipped: asNumber(data.skipped) ?? 0,
    failed: asNumber(data.failed) ?? 0,
    conflicts: asNumber(data.conflicts) ?? 0,
    identical: asNumber(data.identical) ?? 0,
    items: asArray(data.items)
      .map(normalizeReplaceBatchItem)
      .filter((item): item is ReplaceBatchItem => item !== null),
    application: 'application' in data ? normalizeApplication(data.application) : null,
    engineSynced: asBoolean(data.engine_synced),
    stateRevision: asNumber(data.state_revision),
    appliedRevision: asNumber(data.applied_revision),
  };
}

async function uploadDecide(
  pendingId: string,
  action: DecisionAction,
  trackId?: string | null,
): Promise<ReplaceDecisionResult | null> {
  const raw = await request<unknown>(stationAdminPath(`/uploads/${encodeURIComponent(pendingId)}/decide`), {
    method: 'POST',
    body: trackId ? { action, track_id: trackId } : { action },
  });
  return action === 'replace' ? normalizeReplaceDecision(raw) : null;
}

async function uploadDecideBatch(
  batchId: string,
  action: DecisionAction,
  scope: 'all' | 'search' = 'all',
  query = '',
): Promise<ReplaceBatchResult | null> {
  const raw = await request<unknown>(
    stationAdminPath(`/uploads/batch/${encodeURIComponent(batchId)}/decide`),
    {
      method: 'POST',
      body: { action, scope, query },
    },
  );
  return action === 'replace' ? normalizeReplaceBatchResult(raw) : null;
}

async function uploadCancelBatch(batchId: string): Promise<void> {
  await request<unknown>(stationAdminPath(`/uploads/batch/${encodeURIComponent(batchId)}/cancel`), {
    method: 'POST',
  });
}

/* ------------------------------------------------------------------ */
/* Экспорт                                                             */
/* ------------------------------------------------------------------ */

async function exportsCreate(payload: ExportRequest): Promise<ExportCreateResult> {
  const raw = await request<unknown>(stationAdminPath('/exports'), { method: 'POST', body: payload });
  return normalizeExportCreateResult(raw);
}

async function exportGet(jobId: string): Promise<ExportJob> {
  const raw = await request<unknown>(stationAdminPath(`/exports/${encodeURIComponent(jobId)}`));
  return normalizeExportJob(raw);
}

async function exportCancel(jobId: string): Promise<void> {
  await request<unknown>(stationAdminPath(`/exports/${encodeURIComponent(jobId)}/cancel`), {
    method: 'POST',
  });
}

export function exportArchiveUrl(jobId: string): string {
  return stationAdminPath(`/exports/${encodeURIComponent(jobId)}/archive`);
}

async function trackDelete(id: string, mode: DeleteMode = 'after'): Promise<DeleteTrackResult> {
  const raw = await request<unknown>(stationAdminPath(`/tracks/${encodeURIComponent(id)}`), {
    method: 'DELETE',
    body: { mode },
  });
  const data = isObject(raw) ? raw : {};
  const deleted = asBoolean(data.deleted, false);
  const pending = asBoolean(data.pending, false);
  const fileRemovedRaw = firstPresentField(data, 'file_removed', 'fileRemoved');
  const fileRemoved =
    typeof fileRemovedRaw === 'boolean'
      ? fileRemovedRaw
      : deleted && !pending;
  const pendingReasonRaw = firstPresentField(data, 'pending_reason', 'pendingReason');
  const sharedFileRaw = firstPresentField(data, 'shared_file', 'sharedFile');
  const sharedFile =
    typeof sharedFileRaw === 'boolean' ? sharedFileRaw : asBoolean(sharedFileRaw, false);
  return {
    deleted,
    playlistsCount: asNumber(data.playlists_count ?? data.playlistsCount),
    pending,
    pendingReason: asStringOrNull(pendingReasonRaw),
    fileRemoved,
    sharedFile,
    mode: data.mode === 'now' ? 'now' : data.mode === 'after' ? 'after' : null,
    current: asBoolean(data.current),
    skipped: asBoolean(data.skipped),
  };
}

function stringList(value: unknown, what: string): string[] {
  const seen = new Set<string>();
  const result: string[] = [];
  for (const item of asArray(value)) {
    const text = requireString(item, what);
    if (seen.has(text)) continue;
    seen.add(text);
    result.push(text);
  }
  return result;
}

async function tracksBulkDelete(ids: string[], mode: DeleteMode = 'after'): Promise<BulkDeleteResult> {
  const raw = await request<unknown>(stationAdminPath('/tracks/bulk-delete'), {
    method: 'POST',
    body: { ids, mode },
  });
  const data = requireObject(raw, 'результат массового удаления');
  const fileRemovedRaw = firstPresentField(data, 'file_removed', 'fileRemoved');
  const pendingReasonRaw = firstPresentField(data, 'pending_reason', 'pendingReason');
  const pendingReasonsRaw = firstPresentField(data, 'pending_reasons', 'pendingReasons');
  const sharedFilesRaw = firstPresentField(data, 'shared_files', 'sharedFiles');
  const pendingReasons: Record<string, string> = {};
  if (isObject(pendingReasonsRaw)) {
    for (const [id, value] of Object.entries(pendingReasonsRaw)) {
      if (typeof value === 'string' && value.trim()) pendingReasons[id] = value;
    }
  }
  const fileRemovedByTrack: Record<string, boolean> = {};
  if (isObject(fileRemovedRaw)) {
    for (const [id, value] of Object.entries(fileRemovedRaw)) {
      if (typeof value === 'boolean') fileRemovedByTrack[id] = value;
      else if (typeof value === 'number' || typeof value === 'string') {
        fileRemovedByTrack[id] = asBoolean(value, false);
      }
    }
  }
  const sharedFiles: Record<string, boolean> = {};
  if (isObject(sharedFilesRaw)) {
    for (const [id, value] of Object.entries(sharedFilesRaw)) {
      if (typeof value === 'boolean') sharedFiles[id] = value;
      else if (typeof value === 'number' || typeof value === 'string') {
        sharedFiles[id] = asBoolean(value, false);
      }
    }
  }
  return {
    marked: stringList(data.marked, 'marked'),
    deleted: stringList(data.deleted, 'deleted'),
    purged: stringList(data.purged, 'purged'),
    pending: stringList(data.pending, 'pending'),
    notFound: stringList(data.not_found ?? data.notFound, 'not_found'),
    current: stringList(data.current, 'current'),
    pendingReason: asStringOrNull(pendingReasonRaw),
    pendingReasons,
    fileRemoved: typeof fileRemovedRaw === 'boolean' ? fileRemovedRaw : null,
    fileRemovedByTrack,
    sharedFiles,
    mode: data.mode === 'now' ? 'now' : 'after',
    skipped: asBoolean(data.skipped),
  };
}

async function trackPlayNow(id: string): Promise<void> {
  await request<unknown>(stationAdminPath(`/tracks/${encodeURIComponent(id)}/play-now`), { method: 'POST' });
}

async function trackPlayNext(id: string): Promise<void> {
  await request<unknown>(stationAdminPath(`/tracks/${encodeURIComponent(id)}/play-next`), { method: 'POST' });
}

async function trackEnqueue(id: string): Promise<void> {
  await request<unknown>(stationAdminPath(`/tracks/${encodeURIComponent(id)}/queue`), { method: 'POST' });
}

/* ------------------------------------------------------------------ */
/* Обогащение метаданных                                               */
/* ------------------------------------------------------------------ */

function normalizeEnrichmentGet(raw: unknown): TrackEnrichmentResponse {
  const data = requireObject(raw, 'состояние поиска тегов и обложек');
  const track = normalizeTrack(data.track);
  if (!track) throw contractError('трек в состоянии поиска');
  const info = normalizeTrackEnrichmentInfo(data.enrichment);
  const version = asStringOrNull(data.version) ?? info.version ?? '';
  return {
    track,
    proposal: normalizeEnrichmentProposal(data.proposal, track.id, version),
    version,
    configEpoch: asStringOrNull(data.config_epoch ?? data.configEpoch) ?? info.configEpoch,
    enrichment: info,
  };
}

function normalizeEnrichmentSearch(raw: unknown, trackId: string): EnrichmentSearchResponse {
  const data = requireObject(raw, 'результат поиска тегов и обложек');
  const track = normalizeTrack(data.track);
  const version = asStringOrNull(data.version) ?? '';
  return {
    state: asString(data.state, 'searching'),
    proposal: normalizeEnrichmentProposal(data.proposal, trackId, version),
    track,
    version,
    configEpoch: asStringOrNull(data.config_epoch ?? data.configEpoch),
  };
}

function normalizeEnrichmentMutation(raw: unknown, trackId: string): EnrichmentMutationResponse {
  const data = requireObject(raw, 'результат изменения поиска тегов и обложек');
  const track = normalizeTrack(data.track);
  const version = asStringOrNull(data.version) ?? '';
  return {
    track,
    proposal: normalizeEnrichmentProposal(data.proposal, trackId, version),
    version,
  };
}

async function trackEnrichmentGet(id: string): Promise<TrackEnrichmentResponse> {
  const raw = await request<unknown>(
    stationAdminPath(`/tracks/${encodeURIComponent(id)}/enrichment`),
  );
  return normalizeEnrichmentGet(raw);
}

async function trackEnrichmentSearch(
  id: string,
  refinement: { title?: string; artist?: string; album?: string } = {},
): Promise<EnrichmentSearchResponse> {
  const body: Record<string, string> = {};
  for (const key of ['title', 'artist', 'album'] as const) {
    const value = refinement[key];
    if (typeof value === 'string' && value.trim()) body[key] = value.trim();
  }
  const raw = await request<unknown>(
    stationAdminPath(`/tracks/${encodeURIComponent(id)}/enrichment/search`),
    { method: 'POST', body },
  );
  return normalizeEnrichmentSearch(raw, id);
}

export interface EnrichmentApplyRequest {
  proposalId: string;
  candidateId: string;
  expectedVersion: string;
  actions: {
    tags?: { fields: EnrichmentTagField[] };
    cover?: true;
  };
  idempotencyKey?: string;
}

async function trackEnrichmentApply(
  id: string,
  input: EnrichmentApplyRequest,
): Promise<EnrichmentMutationResponse> {
  const raw = await request<unknown>(
    stationAdminPath(`/tracks/${encodeURIComponent(id)}/enrichment/apply`),
    {
      method: 'POST',
      headers: input.idempotencyKey ? { 'Idempotency-Key': input.idempotencyKey } : undefined,
      body: {
        proposal_id: input.proposalId,
        candidate_id: input.candidateId,
        expected_version: input.expectedVersion,
        actions: input.actions,
      },
    },
  );
  return normalizeEnrichmentMutation(raw, id);
}

async function trackEnrichmentReject(
  id: string,
  proposalId: string,
  expectedVersion: string,
  scope: 'all' | 'tags' | 'cover' = 'all',
): Promise<EnrichmentMutationResponse> {
  const raw = await request<unknown>(
    stationAdminPath(`/tracks/${encodeURIComponent(id)}/enrichment/reject`),
    {
      method: 'POST',
      body: { proposal_id: proposalId, expected_version: expectedVersion, scope },
    },
  );
  return normalizeEnrichmentMutation(raw, id);
}

async function trackEnrichmentUndo(id: string): Promise<EnrichmentMutationResponse> {
  const raw = await request<unknown>(
    stationAdminPath(`/tracks/${encodeURIComponent(id)}/enrichment/undo`),
    { method: 'POST', body: {} },
  );
  return normalizeEnrichmentMutation(raw, id);
}

/** Станционный аутентифицированный preview обложки кандидата (без внешнего URL). */
export function enrichmentCandidateCoverUrl(trackId: string, candidateId: string): string {
  return stationAdminPath(
    `/tracks/${encodeURIComponent(trackId)}/enrichment/candidates/${encodeURIComponent(candidateId)}/cover`,
  );
}

async function stationEnrichmentStatusGet(
  slug: string | null = activeStationSlug,
): Promise<EnrichmentStatus> {
  const raw = await request<unknown>(stationAdminPath('/enrichment/status', slug));
  return normalizeEnrichmentStatus(raw);
}

/* ------------------------------------------------------------------ */
/* Обогащение платформы (владелец)                                     */
/* ------------------------------------------------------------------ */

async function platformEnrichmentGet(): Promise<PlatformEnrichmentState> {
  return normalizePlatformEnrichment(await request<unknown>('/api/platform/enrichment'));
}

async function platformEnrichmentUpdate(patch: {
  auto_enabled?: boolean;
  audio_recognition_enabled?: boolean;
  inherit_user_key?: boolean;
  config_epoch?: string;
}): Promise<PlatformEnrichmentState> {
  const raw = await request<unknown>('/api/platform/enrichment', {
    method: 'PUT',
    body: patch,
  });
  return normalizePlatformEnrichment(raw);
}

async function platformEnrichmentSaveKey(userKey: string): Promise<PlatformEnrichmentState> {
  const raw = await request<unknown>('/api/platform/enrichment/user-key', {
    method: 'PUT',
    body: { user_key: userKey },
  });
  return normalizePlatformEnrichment(raw);
}

async function platformEnrichmentRemoveKey(): Promise<PlatformEnrichmentState> {
  const raw = await request<unknown>('/api/platform/enrichment/user-key', {
    method: 'DELETE',
  });
  return normalizePlatformEnrichment(raw);
}

/* ------------------------------------------------------------------ */
/* Плейлисты и ротация                                                 */
/* ------------------------------------------------------------------ */

async function playlistsList(): Promise<Playlist[]> {
  const raw = await request<unknown>(stationAdminPath('/playlists'));
  const data = requireObject(raw, 'список плейлистов');
  const items = requireArray(data.items, 'items плейлистов').map(normalizePlaylist);
  return items.sort((a, b) => {
    if (a.system !== b.system) return a.system ? -1 : 1;
    return a.name.localeCompare(b.name, 'ru');
  });
}

async function playlistGet(id: string): Promise<PlaylistDetail> {
  const raw = await request<unknown>(stationAdminPath(`/playlists/${encodeURIComponent(id)}`));
  return normalizePlaylistDetail(raw);
}

async function playlistCreate(payload: { name: string; description?: string }): Promise<Playlist> {
  const raw = await request<unknown>(stationAdminPath('/playlists'), { method: 'POST', body: payload });
  const data = requireObject(raw, 'создание плейлиста');
  const playlist = normalizePlaylist(data.playlist ?? data);
  return playlist;
}

async function playlistUpdate(
  id: string,
  patch: Record<string, unknown>,
  options: StationRequestOptions = {},
): Promise<PlaylistUpdateResult> {
  const body: Record<string, unknown> = { ...patch };
  if (options.revision !== undefined) body.state_revision = options.revision;
  const raw = await request<unknown>(
    stationAdminPath(`/playlists/${encodeURIComponent(id)}`, options.slug ?? undefined),
    {
      method: 'PATCH',
      body,
      signal: options.signal,
    },
  );
  const data = requireObject(raw, 'обновление плейлиста');
  return {
    playlist: normalizePlaylist(data.playlist ?? data),
    application: normalizeApplication(data.application),
    engineSynced: asBoolean(data.engine_synced),
    stateRevision: asNumber(data.state_revision),
    appliedRevision: asNumber(data.applied_revision),
    error: asStringOrNull(data.error) ?? asStringOrNull(data.engine_sync_error),
  };
}

async function playlistDelete(
  id: string,
  options: StationRequestOptions = {},
): Promise<SyncMutationResult> {
  const raw = await request<unknown>(
    stationAdminPath(`/playlists/${encodeURIComponent(id)}`, options.slug ?? undefined),
    {
      method: 'DELETE',
      body: { state_revision: options.revision ?? null },
      signal: options.signal,
    },
  );
  return normalizeSyncMutation(raw);
}

async function playlistAddTracks(
  id: string,
  trackIds: string[],
  options: StationRequestOptions = {},
): Promise<AddTracksResult> {
  const raw = await request<unknown>(
    stationAdminPath(`/playlists/${encodeURIComponent(id)}/tracks`, options.slug ?? undefined),
    {
      method: 'POST',
      body: { track_ids: trackIds, state_revision: options.revision ?? null },
      signal: options.signal,
    },
  );
  return normalizeAddTracksResult(raw);
}

async function playlistRemoveTrack(
  id: string,
  trackId: string,
  options: StationRequestOptions = {},
): Promise<RemoveTrackResult> {
  const raw = await request<unknown>(
    stationAdminPath(
      `/playlists/${encodeURIComponent(id)}/tracks/${encodeURIComponent(trackId)}`,
      options.slug ?? undefined,
    ),
    {
      method: 'DELETE',
      body: { state_revision: options.revision ?? null },
      signal: options.signal,
    },
  );
  return normalizeRemoveTrackResult(raw);
}

async function playlistReorder(
  id: string,
  trackIds: string[],
  options: StationRequestOptions = {},
): Promise<SyncMutationResult> {
  const raw = await request<unknown>(
    stationAdminPath(`/playlists/${encodeURIComponent(id)}/order`, options.slug ?? undefined),
    {
      method: 'PUT',
      body: { track_ids: trackIds, state_revision: options.revision ?? null },
      signal: options.signal,
    },
  );
  return normalizeSyncMutation(raw);
}

/* ------------------------------------------------------------------ */
/* Восстановление при повторном выборе действующего источника (AIR-01) */
/* ------------------------------------------------------------------ */

/** Что backend сделал (или не смог сделать), повторно выбирая источник. */
export type PlaylistRecoveryAction =
  | 'none'
  | 'started'
  | 'reconciled'
  | 'restarted'
  | 'pending'
  | 'blocked'
  | 'failed';

/** Общий бюджет восстановления: пауза или исчерпанные попытки. */
export type PlaylistRecoveryBlocked = 'cooldown' | 'exhausted';

/**
 * Аддитивный исход восстановления зависшего эфира. `already_active` больше не
 * означает «всё хорошо»: `action` говорит, действительно ли ничего не
 * требовалось или восстановление выполнено/ограничено.
 */
export interface PlaylistRecovery {
  attempted: boolean;
  action: PlaylistRecoveryAction;
  reason: string | null;
  engineSynced: boolean | null;
  blocked: PlaylistRecoveryBlocked | null;
}

const RECOVERY_ACTIONS: readonly PlaylistRecoveryAction[] = [
  'none',
  'started',
  'reconciled',
  'restarted',
  'pending',
  'blocked',
  'failed',
];

const RECOVERY_BLOCKED: readonly PlaylistRecoveryBlocked[] = ['cooldown', 'exhausted'];

/**
 * Ответ запуска плейлиста с исходом восстановления. `recovery` равен `null`
 * для backend'а старой сборки, который этого поля ещё не присылает.
 */
export interface PlaylistPlayOutcome extends PlaylistPlayResult {
  recovery: PlaylistRecovery | null;
}

function normalizePlaylistRecovery(raw: unknown): PlaylistRecovery | null {
  if (!isObject(raw)) return null;
  const actionRaw = asString(raw.action);
  if (!RECOVERY_ACTIONS.includes(actionRaw as PlaylistRecoveryAction)) return null;
  const blockedRaw = asString(raw.blocked);
  return {
    attempted: asBoolean(raw.attempted),
    action: actionRaw as PlaylistRecoveryAction,
    reason: asStringOrNull(raw.reason),
    engineSynced: 'engine_synced' in raw ? asBoolean(raw.engine_synced) : null,
    blocked: RECOVERY_BLOCKED.includes(blockedRaw as PlaylistRecoveryBlocked)
      ? (blockedRaw as PlaylistRecoveryBlocked)
      : null,
  };
}

export interface StationRequestOptions {
  slug?: string | null;
  signal?: AbortSignal;
  /** Ожидаемая state_revision для оптимистичных мутаций. */
  revision?: number | null;
  /** Клиентский идентификатор операции для идемпотентного повтора. */
  operationId?: string | null;
  idempotencyKey?: string | null;
}

async function playlistPlay(
  id: string,
  mode: 'now' | 'next' = 'now',
  restart = false,
  options: StationRequestOptions = {},
): Promise<PlaylistPlayOutcome> {
  const slug = options.slug ?? undefined;
  const headers: Record<string, string> = {};
  if (options.idempotencyKey) headers['Idempotency-Key'] = options.idempotencyKey;
  const raw = await request<unknown>(
    stationAdminPath(`/playlists/${encodeURIComponent(id)}/play`, slug),
    {
      method: 'POST',
      headers,
      body: {
        mode,
        restart,
        state_revision: options.revision ?? null,
        ...(options.operationId ? { operation_id: options.operationId } : {}),
      },
      signal: options.signal,
    },
  );
  const data = requireObject(raw, 'результат запуска плейлиста');
  const statusRaw = asString(data.status);
  const status =
    statusRaw === 'already_active' || statusRaw === 'applied' || statusRaw === 'switching'
      ? statusRaw
      : 'switching';
  const playlist = data.playlist ? normalizePlaylist(data.playlist) : null;
  if (!playlist) throw contractError('плейлист в результате запуска');
  const sync = normalizeSyncMutation(data);
  return {
    status,
    started: asBoolean(data.started),
    engineSynced: asBoolean(data.engine_synced),
    application: sync.application,
    error: sync.error,
    playlist,
    station: data.station ? normalizeStationState(data.station) : null,
    stateRevision: asNumber(data.state_revision),
    appliedRevision: asNumber(data.applied_revision),
    recovery: normalizePlaylistRecovery(data.recovery),
    operationId: sync.operationId,
    phase: sync.phase,
    operation: sync.operation,
    activeOperation: sync.activeOperation,
    lastOperation: sync.lastOperation,
    sync: sync.sync,
    serverTime: sync.serverTime,
  };
}

async function playlistRestart(
  id: string,
  options: StationRequestOptions = {},
): Promise<PlaylistPlayResult> {
  const headers: Record<string, string> = {};
  if (options.idempotencyKey) headers['Idempotency-Key'] = options.idempotencyKey;
  const raw = await request<unknown>(
    stationAdminPath(`/playlists/${encodeURIComponent(id)}/restart`, options.slug ?? undefined),
    {
      method: 'POST',
      headers,
      body: {
        state_revision: options.revision ?? null,
        ...(options.operationId ? { operation_id: options.operationId } : {}),
      },
      signal: options.signal,
    },
  );
  const data = requireObject(raw, 'результат перезапуска плейлиста');
  const playlist = data.playlist ? normalizePlaylist(data.playlist) : null;
  if (!playlist) throw contractError('плейлист в результате перезапуска');
  const sync = normalizeSyncMutation(data);
  return {
    status: 'switching',
    started: asBoolean(data.started),
    engineSynced: asBoolean(data.engine_synced),
    application: sync.application,
    error: sync.error,
    playlist,
    station: data.station ? normalizeStationState(data.station) : null,
    stateRevision: asNumber(data.state_revision),
    appliedRevision: asNumber(data.applied_revision),
    operationId: sync.operationId,
    phase: sync.phase,
    operation: sync.operation,
    activeOperation: sync.activeOperation,
    lastOperation: sync.lastOperation,
    sync: sync.sync,
    serverTime: sync.serverTime,
  };
}

async function playlistUploadCover(id: string, file: File): Promise<Playlist> {
  const form = new FormData();
  form.append('file', file, file.name);
  const raw = await request<unknown>(stationAdminPath(`/playlists/${encodeURIComponent(id)}/cover`), {
    method: 'POST',
    body: form,
  });
  const data = requireObject(raw, 'обложка плейлиста');
  return normalizePlaylist(data.playlist ?? data);
}

async function playlistResetCover(id: string): Promise<Playlist> {
  const raw = await request<unknown>(stationAdminPath(`/playlists/${encodeURIComponent(id)}/cover`), {
    method: 'DELETE',
  });
  const data = requireObject(raw, 'сброс обложки плейлиста');
  return normalizePlaylist(data.playlist ?? data);
}

async function playlistToRotation(
  id: string,
  options: StationRequestOptions = {},
): Promise<SyncMutationResult> {
  const raw = await request<unknown>(
    stationAdminPath(`/playlists/${encodeURIComponent(id)}/rotation`, options.slug ?? undefined),
    {
      method: 'POST',
      body: { state_revision: options.revision ?? null },
      signal: options.signal,
    },
  );
  return normalizeSyncMutation(raw);
}

function normalizeRotationPayload(raw: unknown): Rotation {
  const data = isObject(raw) ? raw : {};
  const modeRaw = asString(data.mode);
  const mode: RotationMode =
    modeRaw === 'by_count' || modeRaw === 'random' ? modeRaw : 'sequential';
  const items = pickArray(raw, 'items')
    .map((item, index) => normalizeRotationItem(item, index))
    .filter((item): item is RotationItem => item !== null)
    .sort((a, b) => a.position - b.position);
  return {
    mode,
    items,
    revision: asNumber(data.state_revision ?? data.revision),
    raw: data,
  };
}

async function rotationGet(): Promise<Rotation> {
  return normalizeRotationPayload(await request<unknown>(stationAdminPath('/rotation')));
}

async function rotationSave(payload: {
  mode: RotationMode;
  items: Array<Record<string, unknown>>;
  revision: number;
}): Promise<RotationSaveResult> {
  const raw = await request<unknown>(stationAdminPath('/rotation'), {
    method: 'PUT',
    body: {
      mode: payload.mode,
      items: payload.items,
      state_revision: payload.revision,
    },
  });
  const data = isObject(raw) ? raw : {};
  const rotationRaw = isObject(data.rotation) ? data.rotation : data;
  const hasRotation = isObject(data.rotation) || Array.isArray(data.items) || data.mode !== undefined;
  return {
    ...normalizeSyncMutation(data),
    rotation: hasRotation ? normalizeRotationPayload(rotationRaw) : null,
  };
}

interface RotationPreview {
  playlistName: string | null;
  playlistId: string | null;
  mode: string | null;
}

async function rotationPreview(): Promise<RotationPreview> {
  const raw = await request<unknown>(stationAdminPath('/rotation/next-preview'));
  const data = isObject(raw) ? raw : {};
  const playlist = isObject(data.playlist) ? data.playlist : data;
  return {
    playlistName: asStringOrNull(playlist.name ?? data.playlist_name),
    playlistId: asStringOrNull(playlist.id ?? data.playlist_id),
    mode: asStringOrNull(data.mode),
  };
}

/* ------------------------------------------------------------------ */
/* Расписание                                                          */
/* ------------------------------------------------------------------ */

async function scheduleGet(): Promise<ScheduleData> {
  const raw = await request<unknown>(stationAdminPath('/schedule'));
  const data = isObject(raw) ? raw : {};
  const rules = pickArray(raw, 'rules')
    .map(normalizeScheduleRule)
    .filter((rule): rule is ScheduleRule => rule !== null);
  return {
    rules,
    timezone: asStringOrNull(data.timezone),
    enabled: 'schedule_enabled' in data ? asBoolean(data.schedule_enabled) : null,
    stateRevision: asNumber(data.state_revision ?? data.stateRevision ?? data.revision),
  };
}

async function scheduleCreate(
  payload: ScheduleRuleInput,
  revision: number | null,
): Promise<SyncMutationResult> {
  return normalizeSyncMutation(
    await request<unknown>(stationAdminPath('/schedule'), {
      method: 'POST',
      body: { ...payload, state_revision: revision },
    }),
  );
}

async function scheduleUpdate(
  id: string,
  payload: Partial<ScheduleRuleInput>,
  revision: number | null,
): Promise<SyncMutationResult> {
  return normalizeSyncMutation(
    await request<unknown>(stationAdminPath(`/schedule/${encodeURIComponent(id)}`), {
      method: 'PATCH',
      body: { ...payload, state_revision: revision },
    }),
  );
}

async function scheduleDelete(id: string, revision: number | null): Promise<SyncMutationResult> {
  return normalizeSyncMutation(
    await request<unknown>(stationAdminPath(`/schedule/${encodeURIComponent(id)}`), {
      method: 'DELETE',
      body: { state_revision: revision },
    }),
  );
}

async function scheduleConflicts(): Promise<ConflictInfo[]> {
  const raw = await request<unknown>(stationAdminPath('/schedule/conflicts'));
  const list = pickArray(raw, 'conflicts');
  return list
    .map((entry): ConflictInfo | null => {
      if (isObject(entry)) {
        const ids = asArray(entry.rule_ids ?? entry.ids)
          .map((id) => asString(id))
          .filter(Boolean);
        const message = asString(entry.message);
        if (ids.length === 0 && !message) return null;
        return { ruleIds: ids, message: message || 'Правила пересекаются' };
      }
      return null;
    })
    .filter((entry): entry is ConflictInfo => entry !== null);
}

/* ------------------------------------------------------------------ */
/* Очередь                                                             */
/* ------------------------------------------------------------------ */

async function queueGet(): Promise<QueueSnapshot> {
  return normalizeQueueSnapshot(await request<unknown>(stationAdminPath('/queue')));
}

async function queueMove(id: string, moveTo: number): Promise<QueueSnapshot> {
  return normalizeQueueSnapshot(
    await request<unknown>(stationAdminPath(`/queue/${encodeURIComponent(id)}`), {
      method: 'PATCH',
      body: { move_to: moveTo },
    }),
  );
}

async function queueRemove(id: string): Promise<QueueSnapshot> {
  return normalizeQueueSnapshot(
    await request<unknown>(stationAdminPath(`/queue/${encodeURIComponent(id)}`), { method: 'DELETE' }),
  );
}

async function queueMoveNext(id: string): Promise<QueueSnapshot> {
  return normalizeQueueSnapshot(
    await request<unknown>(stationAdminPath(`/queue/${encodeURIComponent(id)}/move-next`), {
      method: 'POST',
    }),
  );
}

async function queueShuffle(): Promise<QueueSnapshot> {
  return normalizeQueueSnapshot(
    await request<unknown>(stationAdminPath('/queue/shuffle'), { method: 'POST' }),
  );
}

async function queueClearManual(): Promise<QueueSnapshot> {
  return normalizeQueueSnapshot(
    await request<unknown>(stationAdminPath('/queue/clear-manual'), { method: 'POST' }),
  );
}

/** Read-only pass remainder page; never triggers shuffle or a new pass. */
async function queueRemainder(offset = 0, limit = 50): Promise<PassRemainder> {
  return normalizePassRemainder(
    await request<unknown>(stationAdminPath('/queue/remainder'), { query: { offset, limit } }),
  );
}

/* ------------------------------------------------------------------ */
/* Станция                                                             */
/* ------------------------------------------------------------------ */

async function stationAction(
  action: 'start' | 'stop' | 'restart' | 'skip',
  options: StationRequestOptions = {},
): Promise<StationActionResult> {
  const headers: Record<string, string> = {};
  if (options.idempotencyKey) headers['Idempotency-Key'] = options.idempotencyKey;
  const raw = await request<unknown>(
    stationAdminPath(`/station/${action}`, options.slug ?? undefined),
    {
      method: 'POST',
      headers,
      body: options.operationId ? { operation_id: options.operationId } : {},
      signal: options.signal,
    },
  );
  const data = isObject(raw) ? raw : {};
  const sync = normalizeSyncMutation(data);
  const statusRaw = normalizeStatus(
    typeof data.state === 'string'
      ? data.state
      : typeof data.status === 'string'
        ? data.status
        : undefined,
  );
  const state =
    'mode' in data || 'desired' in data
      ? normalizeStationState(data)
      : null;
  return {
    ...sync,
    status: statusRaw === 'unknown' ? null : statusRaw,
    state,
    hasCurrent: 'has_current' in data ? asBoolean(data.has_current) : null,
    stateRevision: sync.stateRevision ?? asNumber(data.state_revision),
    appliedRevision: sync.appliedRevision ?? asNumber(data.applied_revision),
  };
}

async function stationStateGet(options: StationRequestOptions = {}): Promise<StationState> {
  return normalizeStationState(
    await request<unknown>(stationAdminPath('/station/state', options.slug ?? undefined), {
      signal: options.signal,
    }),
  );
}

async function stationStatusGet(options: StationRequestOptions = {}): Promise<StationRuntimeStatus> {
  return normalizeStationRuntimeStatus(
    await request<unknown>(stationAdminPath('/station/status', options.slug ?? undefined), {
      signal: options.signal,
    }),
  );
}

/**
 * Отменяет только отложенное переключение источника (pending switch).
 * Не останавливает эфир и не меняет текущий источник.
 */
async function stationCancelPendingSource(
  payload: { playlistId: string; expectedRevision: number },
  options: StationRequestOptions = {},
): Promise<PendingSourceCancelResult> {
  const raw = await request<unknown>(
    stationAdminPath('/station/pending-source/cancel', options.slug ?? undefined),
    {
      method: 'POST',
      body: {
        expected_revision: payload.expectedRevision,
        playlist_id: payload.playlistId,
      },
      signal: options.signal,
    },
  );
  const data = isObject(raw) ? raw : {};
  const stateRaw = isObject(data.state)
    ? data.state
    : isObject(data.station)
      ? data.station
      : 'desired' in data && 'mode' in data
        ? data
        : null;
  return {
    cancelled: typeof data.cancelled === 'boolean' ? data.cancelled : null,
    state: stateRaw ? normalizeStationState(stateRaw) : null,
    stateRevision: asNumber(data.state_revision ?? data.stateRevision),
    appliedRevision: asNumber(data.applied_revision ?? data.appliedRevision),
    engineSynced: 'engine_synced' in data ? asBoolean(data.engine_synced) : null,
    application: asStringOrNull(data.application),
  };
}

async function stationModeSet(
  mode: PlaybackMode,
  playlistId?: string | null,
  options: StationRequestOptions = {},
): Promise<StationModeResult> {
  const raw = await request<unknown>(stationAdminPath('/station/mode', options.slug ?? undefined), {
    method: 'PUT',
    body: {
      mode,
      playlist_id: playlistId ?? undefined,
      state_revision: options.revision ?? null,
    },
    signal: options.signal,
  });
  const data = requireObject(raw, 'смена режима станции');
  const sync = normalizeSyncMutation(data);
  return {
    state: normalizeStationState(data),
    engineSynced: sync.engineSynced,
    application: sync.application,
    stateRevision: sync.stateRevision,
    appliedRevision: sync.appliedRevision,
    error: sync.error,
  };
}

async function setOverride(
  payload: {
    playlistId: string;
    scope?: 'until_schedule_change' | 'indefinite';
  },
  options: StationRequestOptions = {},
): Promise<SyncMutationResult> {
  return normalizeSyncMutation(
    await request<unknown>(stationAdminPath('/station/override', options.slug ?? undefined), {
      method: 'POST',
      body: {
        kind: 'playlist',
        scope: payload.scope ?? 'until_schedule_change',
        playlist_id: payload.playlistId,
        state_revision: options.revision ?? null,
      },
      signal: options.signal,
    }),
  );
}

async function clearOverride(options: StationRequestOptions = {}): Promise<SyncMutationResult> {
  return normalizeSyncMutation(
    await request<unknown>(stationAdminPath('/station/override', options.slug ?? undefined), {
      method: 'DELETE',
      body: { state_revision: options.revision ?? null },
      signal: options.signal,
    }),
  );
}

/* ------------------------------------------------------------------ */
/* Настройки, хранилище, службы, ссылки, история                       */
/* ------------------------------------------------------------------ */

async function settingsGet(): Promise<Settings> {
  return normalizeSettings(await request<unknown>(stationAdminPath('/settings')));
}

async function settingsSave(patch: Record<string, unknown>): Promise<Settings> {
  const raw = await request<unknown>(stationAdminPath('/settings'), { method: 'PUT', body: patch });
  return normalizeSettings(raw);
}

async function storageGet(): Promise<StorageInfo> {
  return normalizeStorage(await request<unknown>(stationAdminPath('/storage')));
}

async function storageDiskGet(): Promise<DiskSpaceStatus> {
  return normalizeDiskSpaceStatus(await request<unknown>(stationAdminPath('/storage/disk')));
}

async function randomnessGet(): Promise<RandomnessStatus> {
  return normalizeRandomnessStatus(await request<unknown>(stationAdminPath('/settings/qrng')));
}

/** Проверка черновика (непустой ключ) или сохранённого ключа (пустая строка). */
async function randomnessCheck(apiKey: string): Promise<AnuCheckResult> {
  return normalizeAnuCheckResult(
    await request<unknown>(stationAdminPath('/settings/anu/check'), {
      method: 'POST',
      body: { api_key: apiKey },
    }),
  );
}

function randomnessEnvelope(raw: unknown): RandomnessStatus {
  const data = requireObject(raw, 'статус подключения ANU');
  return normalizeRandomnessStatus(data.status);
}

async function randomnessSave(apiKey: string): Promise<RandomnessStatus> {
  return randomnessEnvelope(
    await request<unknown>(stationAdminPath('/settings/anu'), {
      method: 'PUT',
      body: { api_key: apiKey },
    }),
  );
}

async function randomnessDelete(): Promise<RandomnessStatus> {
  return randomnessEnvelope(
    await request<unknown>(stationAdminPath('/settings/anu'), { method: 'DELETE' }),
  );
}

async function servicesGet(): Promise<ServiceInfo[]> {
  return normalizeServices(await request<unknown>(stationAdminPath('/services')));
}

async function linksGet(signal: AbortSignal): Promise<AdminLinks> {
  const data = requireObject(await request<unknown>(stationAdminPath('/links'), { signal }), 'ссылки на трансляцию');
  updateOriginPoolFromPayload(data);
  const rawGroups = requireArray(data.origins ?? [], 'ссылки по адресам');
  const groupsData = rawGroups.map((value) => requireObject(value, 'адрес ссылок'));
  const origins = normalizeOrigins(groupsData.map((group) => ({
    ...group,
    status: 'unknown',
    checked_at: null,
  })));
  const groupsByOrigin = new Map(groupsData.map((group) => [asString(group.origin), group]));
  const publicPaths = canonicalPublicPaths(getActiveStationSlug());
  const linkGroups: RadioLinkGroup[] = origins.map((origin) => {
    const source = groupsByOrigin.get(origin.origin);
    if (!source) throw contractError('группа адреса');
    const urls = requireObject(source.urls, 'URL адреса ссылок');
    const links = Object.entries({ stream: 'mp3', m3u: 'm3u', pls: 'pls', player: 'player', metadata: 'metadata' })
      .map(([sourceKey, key]) => {
        const path = publicPaths[key];
        const value = urls[sourceKey];
        if (!path || typeof value !== 'string' || value !== `${origin.origin}${path}`) {
          throw contractError(`URL ${sourceKey} адреса ссылок`);
        }
        return {
          key,
          label: LINK_LABELS[key] ?? key,
          url: value,
          description: null,
          primary: key === 'mp3',
        };
      });
    return { origin, links };
  });
  return { links: normalizeLinks(data), origins: linkGroups };
}

async function originsGet(check: boolean, signal: AbortSignal): Promise<AdminOriginsStatus> {
  return platformDomainsGet(check, signal);
}

async function adminHistory(limit = 20): Promise<HistoryEntry[]> {
  const raw = await request<unknown>(stationAdminPath('/history'), { query: { limit } });
  const data = requireObject(raw, 'история эфира');
  const items = requireArray(data.items, 'items истории');
  return items.map((entry) => {
    const normalized = normalizeHistoryEntry(entry);
    if (!normalized) throw contractError('запись истории');
    return normalized;
  });
}

/* ------------------------------------------------------------------ */
/* Публичный API                                                       */
/* ------------------------------------------------------------------ */

export const api = {
  auth: {
    me: authMe,
    login: authLogin,
    logout: authLogout,
    changePassword: authChangePassword,
  },
  public: {
    stations: publicStations,
    station: publicStation,
    nowPlaying: publicNowPlaying,
    history: publicHistory,
    queue: publicQueue,
    eventsUrl: publicEventsUrl,
  },
  stations: {
    list: stationsList,
    create: stationCreate,
    deletePreview: stationDeletePreview,
    remove: stationDelete,
    config: stationConfigGet,
    trackCount: stationTracksCount,
    updateConfig: stationConfigUpdate,
    applyConfig: stationConfigApply,
    defaultPlaylistUpdate: stationDefaultPlaylistUpdate,
    scheduleEnabledUpdate: stationScheduleEnabledUpdate,
    logoRandomDraft: stationLogoRandomDraft,
    logoRandom: stationLogoRandom,
    anuCheck: stationAnuCheck,
  },
  platform: {
    defaults: {
      get: platformDefaultsGet,
      update: platformDefaultsUpdate,
    },
    anu: {
      get: platformAnuGet,
      save: platformAnuUpdate,
      remove: platformAnuDelete,
      check: platformAnuCheck,
    },
    enrichment: {
      get: platformEnrichmentGet,
      update: platformEnrichmentUpdate,
      saveKey: platformEnrichmentSaveKey,
      removeKey: platformEnrichmentRemoveKey,
    },
    applyEffectiveSettings: platformEffectiveSettingsApply,
    domains: platformDomainsGet,
    resources: platformResourcesGet,
    disk: {
      get: platformDiskGet,
      update: platformDiskUpdate,
    },
    services: platformServicesGet,
    stationServiceAction: platformStationServiceAction,
    restartRadio: platformRadioRestart,
    serviceOperation: platformServiceOperation,
    backups: {
      policy: platformBackupsPolicyGet,
      savePolicy: platformBackupsPolicyUpdate,
      list: platformBackupsList,
      create: platformBackupCreate,
      downloadUrl: platformBackupDownloadUrl,
      remove: platformBackupDelete,
      restore: platformBackupRestore,
      cancel: platformBackupCancel,
      estimate: platformBackupEstimate,
    },
    admins: platformAdminsList,
    accountUpdate: platformAccountUpdate,
    accountBlock: platformAccountBlock,
    accountUnblock: platformAccountUnblock,
    accountDelete: platformAccountDelete,
    accountResetPassword: platformAccountResetPassword,
    invitations: {
      list: platformInvitationsList,
      create: platformInvitationCreate,
      remove: platformInvitationDelete,
    },
  },
  invitations: {
    get: invitationDetails,
    accept: invitationAccept,
  },
  passwordReset: {
    get: passwordResetDetails,
    submit: passwordResetSubmit,
  },
  admin: {
    enrichment: {
      status: stationEnrichmentStatusGet,
    },
    tracks: {
      list: tracksList,
      ids: tracksIds,
      update: trackUpdate,
      uploadCover: trackUploadCover,
      resetCover: trackResetCover,
      remove: trackDelete,
      bulkDelete: tracksBulkDelete,
      playNow: trackPlayNow,
      playNext: trackPlayNext,
      enqueue: trackEnqueue,
      enrichment: {
        get: trackEnrichmentGet,
        search: trackEnrichmentSearch,
        apply: trackEnrichmentApply,
        reject: trackEnrichmentReject,
        undo: trackEnrichmentUndo,
        coverUrl: enrichmentCandidateCoverUrl,
      },
    },
    uploads: {
      get: uploadBatchGet,
      decide: uploadDecide,
      decideBatch: uploadDecideBatch,
      cancel: uploadCancelBatch,
    },
    exports: {
      create: exportsCreate,
      get: exportGet,
      cancel: exportCancel,
    },
    playlists: {
      list: playlistsList,
      get: playlistGet,
      create: playlistCreate,
      update: playlistUpdate,
      remove: playlistDelete,
      addTracks: playlistAddTracks,
      removeTrack: playlistRemoveTrack,
      reorder: playlistReorder,
      play: playlistPlay,
      restart: playlistRestart,
      uploadCover: playlistUploadCover,
      resetCover: playlistResetCover,
      toRotation: playlistToRotation,
    },
    rotation: {
      get: rotationGet,
      save: rotationSave,
      preview: rotationPreview,
    },
    schedule: {
      get: scheduleGet,
      create: scheduleCreate,
      update: scheduleUpdate,
      remove: scheduleDelete,
      conflicts: scheduleConflicts,
    },
    queue: {
      get: queueGet,
      move: queueMove,
      moveNext: queueMoveNext,
      remove: queueRemove,
      shuffle: queueShuffle,
      clearManual: queueClearManual,
      remainder: queueRemainder,
    },
    station: {
      start: (options?: StationRequestOptions) => stationAction('start', options),
      stop: (options?: StationRequestOptions) => stationAction('stop', options),
      restart: (options?: StationRequestOptions) => stationAction('restart', options),
      skip: (options?: StationRequestOptions) => stationAction('skip', options),
      cancelPendingSource: stationCancelPendingSource,
      setOverride,
      clearOverride,
      state: stationStateGet,
      status: stationStatusGet,
      setMode: stationModeSet,
    },
    settings: {
      get: settingsGet,
      save: settingsSave,
    },
    storage: storageGet,
    storageDisk: storageDiskGet,
    services: servicesGet,
    links: linksGet,
    origins: originsGet,
    history: adminHistory,
    randomness: {
      get: randomnessGet,
      check: randomnessCheck,
      save: randomnessSave,
      remove: randomnessDelete,
    },
  },
};
