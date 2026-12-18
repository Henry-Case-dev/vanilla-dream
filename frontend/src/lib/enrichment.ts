import type {
  EnrichmentAction,
  EnrichmentCandidate,
  EnrichmentCandidateCover,
  EnrichmentCandidateTags,
  EnrichmentProposal,
  EnrichmentProviderState,
  EnrichmentProviderStatus,
  EnrichmentStatus,
  EnrichmentTagChange,
  EnrichmentTagField,
  PlatformEnrichmentState,
  StationEnrichmentSettings,
  Track,
  TrackEnrichmentInfo,
  TrackProposalSummary,
} from './types';

type JsonObject = Record<string, unknown>;

const isObject = (value: unknown): value is JsonObject =>
  typeof value === 'object' && value !== null && !Array.isArray(value);

const str = (value: unknown, fallback = ''): string =>
  typeof value === 'string' ? value : typeof value === 'number' ? String(value) : fallback;

const strOrNull = (value: unknown): string | null => {
  if (typeof value === 'string' && value.length > 0) return value;
  if (typeof value === 'number' && Number.isFinite(value)) return String(value);
  return null;
};

const numOrNull = (value: unknown): number | null => {
  if (typeof value === 'number' && Number.isFinite(value)) return value;
  if (typeof value === 'string' && value.trim() !== '') {
    const parsed = Number(value);
    if (Number.isFinite(parsed)) return parsed;
  }
  return null;
};

const bool = (value: unknown, fallback = false): boolean => {
  if (typeof value === 'boolean') return value;
  if (typeof value === 'number') return value !== 0;
  if (typeof value === 'string') {
    const lower = value.trim().toLowerCase();
    if (lower === '1' || lower === 'true' || lower === 'yes' || lower === 'on') return true;
    if (lower === '0' || lower === 'false' || lower === 'no' || lower === 'off' || lower === '') {
      return false;
    }
  }
  return fallback;
};

export const ENRICHMENT_TAG_FIELDS: readonly EnrichmentTagField[] = [
  'title',
  'artist',
  'album',
  'genre',
  'year',
];

export const ENRICHMENT_TAG_LABELS: Record<EnrichmentTagField, string> = {
  title: 'Название',
  artist: 'Исполнитель',
  album: 'Альбом',
  year: 'Год',
  genre: 'Жанр',
};

const REASON_LABELS: Record<string, string> = {
  version_mismatch: 'Отличается версия трека',
  multiple_editions: 'Несколько изданий',
  artist_mismatch: 'Отличается исполнитель',
  duration_mismatch: 'Отличается длительность',
};

const KNOWN_REASON_LABELS = new Set(Object.values(REASON_LABELS));

const CONFLICT_FIELDS: Record<string, EnrichmentTagField[]> = {
  version_mismatch: ['title'],
  artist_mismatch: ['artist'],
  multiple_editions: ['cover' as EnrichmentTagField, 'album'],
  duration_mismatch: ['duration' as EnrichmentTagField],
};

export function reasonLabel(value: unknown): string | null {
  if (typeof value !== 'string') return null;
  const text = value.trim();
  if (!text) return null;
  if (REASON_LABELS[text]) return REASON_LABELS[text];
  if (KNOWN_REASON_LABELS.has(text)) return text;
  // Технические коды и неизвестные строки не показываем как есть.
  if (/^[a-z0-9_]+$/i.test(text)) return null;
  return text;
}

export function reasonLabels(values: unknown): string[] {
  const result: string[] = [];
  if (!Array.isArray(values)) return result;
  for (const value of values) {
    const label = reasonLabel(value);
    if (label && !result.includes(label)) result.push(label);
  }
  return result;
}

function normalizeAction(value: unknown): EnrichmentAction | null {
  return value === 'tags' || value === 'cover' ? value : null;
}

export function normalizeProposalSummary(raw: unknown): TrackProposalSummary | null {
  if (!isObject(raw)) return null;
  const id = str(raw.id);
  if (!id) return null;
  const actions = Array.isArray(raw.actions)
    ? raw.actions.map(normalizeAction).filter((item): item is EnrichmentAction => item !== null)
    : [];
  if (actions.length === 0) return null;
  return { id, actions: Array.from(new Set(actions)) };
}

function conflictFieldSet(conflicts: string[]): EnrichmentTagField[] {
  const fields = new Set<EnrichmentTagField>();
  for (const code of conflicts) {
    const mapped = CONFLICT_FIELDS[code];
    if (mapped) mapped.forEach((field) => fields.add(field));
  }
  return Array.from(fields);
}

function normalizeChange(raw: unknown): EnrichmentTagChange | null {
  if (!isObject(raw)) return null;
  const from = typeof raw.from === 'number' || typeof raw.from === 'string' ? raw.from : null;
  const to = typeof raw.to === 'number' || typeof raw.to === 'string' ? raw.to : null;
  const blankFrom = from === null || (typeof from === 'string' && from.trim() === '');
  const missing = typeof raw.missing === 'boolean' ? raw.missing : blankFrom;
  return {
    from,
    to,
    missing,
    kind: strOrNull(raw.kind),
  };
}

function normalizeCandidate(raw: unknown): EnrichmentCandidate | null {
  if (!isObject(raw)) return null;
  const id = str(raw.id);
  if (!id) return null;
  const rawTags = isObject(raw.tags) ? raw.tags : {};
  const tags: EnrichmentCandidateTags = {
    title: strOrNull(rawTags.title),
    artist: strOrNull(rawTags.artist),
    album: strOrNull(rawTags.album),
    year: numOrNull(rawTags.year),
    genre: strOrNull(rawTags.genre),
  };
  const changes: Partial<Record<EnrichmentTagField, EnrichmentTagChange>> = {};
  if (isObject(raw.changes)) {
    for (const field of ENRICHMENT_TAG_FIELDS) {
      const change = normalizeChange(raw.changes[field]);
      if (change) changes[field] = change;
    }
  }
  const conflicts = Array.isArray(raw.conflicts)
    ? Array.from(new Set(raw.conflicts.filter((value): value is string => typeof value === 'string')))
    : [];
  const extraFields = Array.isArray(raw.conflict_fields)
    ? raw.conflict_fields.filter((value): value is string => typeof value === 'string')
    : [];
  const conflictFields = Array.from(
    new Set([...conflictFieldSet(conflicts), ...extraFields]),
  );
  const rawCover = isObject(raw.cover) ? raw.cover : null;
  const cover: EnrichmentCandidateCover | null = rawCover
    ? {
        previewUrl: strOrNull(rawCover.preview_url ?? rawCover.previewUrl),
        available: bool(rawCover.available, Boolean(rawCover.preview_url ?? rawCover.previewUrl)),
        kind: strOrNull(rawCover.kind),
      }
    : null;
  return {
    id,
    tags,
    duration: numOrNull(raw.duration),
    versionLabel: strOrNull(raw.version_label ?? raw.versionLabel ?? raw.version ?? raw.edition),
    releaseTitle: strOrNull(raw.release_title ?? raw.releaseTitle),
    releaseYear: numOrNull(raw.release_year ?? raw.releaseYear),
    cover,
    changes,
    conflicts,
    conflictFields,
    reasons: reasonLabels(raw.reasons),
  };
}

export function normalizeEnrichmentProposal(
  raw: unknown,
  fallbackTrackId = '',
  fallbackVersion: string | null = null,
): EnrichmentProposal | null {
  if (!isObject(raw)) return null;
  const id = str(raw.id);
  if (!id) return null;
  const rawCandidates = Array.isArray(raw.candidates) ? raw.candidates : [];
  const candidates: EnrichmentCandidate[] = [];
  for (const item of rawCandidates) {
    const candidate = normalizeCandidate(item);
    if (candidate) candidates.push(candidate);
  }
  if (candidates.length === 0) return null;
  const derivedActions = new Set<EnrichmentAction>();
  for (const candidate of candidates) {
    if (Object.keys(candidate.changes).length > 0) derivedActions.add('tags');
    if (candidate.cover?.available) derivedActions.add('cover');
  }
  const rawActions = Array.isArray(raw.actions)
    ? raw.actions.map(normalizeAction).filter((item): item is EnrichmentAction => item !== null)
    : [];
  const actions = (rawActions.length > 0 ? rawActions : Array.from(derivedActions)).filter((action) =>
    derivedActions.has(action),
  );
  if (actions.length === 0) return null;
  const conflicts = Array.isArray(raw.conflicts)
    ? Array.from(new Set(raw.conflicts.filter((value): value is string => typeof value === 'string')))
    : [];
  const conflictFieldsRaw = Array.isArray(raw.conflict_fields)
    ? raw.conflict_fields.filter((value): value is string => typeof value === 'string')
    : [];
  const conflictFields = Array.from(
    new Set([...conflictFieldsRaw, ...conflictFieldSet(conflicts)]),
  );
  const version = strOrNull(raw.version) ?? fallbackVersion;
  const expectedVersion =
    strOrNull(raw.expected_version ?? raw.expectedVersion) ?? version;
  return {
    id,
    trackId: strOrNull(raw.track_id ?? raw.trackId) ?? fallbackTrackId,
    reasons: reasonLabels(raw.reasons),
    sourceLabel: strOrNull(raw.source_label ?? raw.sourceLabel),
    releaseUrl: safeExternalUrl(raw.release_url ?? raw.releaseUrl),
    actions,
    candidates,
    changes: Array.isArray(raw.changes)
      ? raw.changes.filter((value): value is string => typeof value === 'string')
      : [],
    conflicts,
    conflictFields,
    version,
    expectedVersion,
  };
}

export function normalizeTrackEnrichmentInfo(raw: unknown): TrackEnrichmentInfo {
  const data = isObject(raw) ? raw : {};
  const config = isObject(data.config) ? data.config : {};
  return {
    version: strOrNull(data.version),
    complete: bool(data.complete),
    missing: Array.isArray(data.missing)
      ? data.missing.filter((value): value is string => typeof value === 'string')
      : [],
    protected: Array.isArray(data.protected)
      ? data.protected.filter((value): value is string => typeof value === 'string')
      : [],
    actionable: Array.isArray(data.actionable)
      ? data.actionable.filter((value): value is string => typeof value === 'string')
      : [],
    damagedCover: bool(data.damaged_cover ?? data.damagedCover),
    status: str(data.status, 'idle'),
    canSearch: bool(data.can_search ?? data.canSearch),
    canUndo: bool(data.can_undo ?? data.canUndo),
    audioAvailable: bool(data.audio_available ?? data.audioAvailable),
    configEpoch: strOrNull(data.config_epoch ?? data.configEpoch),
    lastSearchAt: strOrNull(data.last_search_at ?? data.lastSearchAt),
    keyStatus: str(data.key_status ?? data.keyStatus, 'not_connected'),
    config: {
      autoEnabled: bool(config.auto_enabled ?? config.autoEnabled),
      audioRecognitionEnabled: bool(
        config.audio_recognition_enabled ?? config.audioRecognitionEnabled,
      ),
      audioAvailable: bool(config.audio_available ?? config.audioAvailable),
      inheritanceEffective: bool(config.inheritance_effective ?? config.inheritanceEffective),
      inheritanceKeyAvailable: bool(
        config.inheritance_key_available ?? config.inheritanceKeyAvailable,
      ),
      inheritanceStatus: strOrNull(config.inheritance_status ?? config.inheritanceStatus),
      globalUserKeyConfigured: bool(
        config.global_user_key_configured ?? config.globalUserKeyConfigured,
      ),
      ownKeyConfigured: bool(config.own_key_configured ?? config.ownKeyConfigured),
      appKeyConfigured: bool(config.app_key_configured ?? config.appKeyConfigured),
      keySource: str(config.key_source ?? config.keySource, 'none'),
      acoustidStatus: strOrNull(config.acoustid_status ?? config.acoustidStatus),
    },
  };
}

export function normalizeStationEnrichment(raw: unknown): StationEnrichmentSettings | null {
  if (!isObject(raw)) return null;
  const ownKeyConfigured = bool(raw.own_key_configured ?? raw.ownKeyConfigured);
  const autoEnabled = bool(
    raw.station_auto_enabled ?? raw.auto_enabled ?? raw.enrichment_auto_enabled,
    true,
  );
  const audioEnabled = bool(
    raw.station_audio_enabled ?? raw.audio_recognition_enabled ?? raw.enrichment_audio_enabled,
    true,
  );
  const inheritUserKey = bool(
    raw.station_inherit_key ?? raw.inherit_user_key ?? raw.enrichment_inherit_key,
    true,
  );
  const globalAutoEnabled = bool(raw.global_auto_enabled ?? raw.globalAutoEnabled, true);
  const globalAudioEnabled = bool(raw.global_audio_enabled ?? raw.globalAudioEnabled, true);
  const inheritGlobal = bool(raw.inherit_global ?? raw.inheritGlobal, true);
  const globalUserKeyConfigured = bool(
    raw.global_user_key_configured ?? raw.globalUserKeyConfigured,
    false,
  );
  const appKeyConfigured = bool(raw.app_key_configured ?? raw.appKeyConfigured, false);
  const inheritanceStatusRaw = str(raw.inheritance_status ?? raw.inheritanceStatus);
  const inheritanceStatus =
    inheritanceStatusRaw === 'disabled' ||
    inheritanceStatusRaw === 'no_key' ||
    inheritanceStatusRaw === 'available'
      ? inheritanceStatusRaw
      : !inheritGlobal
        ? 'disabled'
        : !globalUserKeyConfigured
          ? 'no_key'
          : 'available';
  const inheritanceKeyAvailable = bool(
    raw.inheritance_key_available ?? raw.inheritanceKeyAvailable,
    inheritUserKey && inheritGlobal && globalUserKeyConfigured,
  );
  const inheritanceEffective = bool(
    raw.inheritance_effective ?? raw.inheritanceEffective,
    inheritUserKey && inheritanceKeyAvailable && globalAutoEnabled,
  );
  const keySourceRaw = str(raw.key_source ?? raw.keySource);
  const keySource = ownKeyConfigured
    ? 'own'
    : inheritanceEffective
      ? 'inherited'
      : keySourceRaw === 'own' || keySourceRaw === 'inherited'
        ? keySourceRaw
        : 'none';
  const keyStatusRaw = str(raw.key_status ?? raw.keyStatus);
  const keyStatus = ownKeyConfigured
    ? 'own'
    : keyStatusRaw === 'own' || keyStatusRaw === 'inherited' || keyStatusRaw === 'not_connected'
      ? keyStatusRaw
      : inheritanceKeyAvailable
        ? 'inherited'
        : 'not_connected';
  const acoustidStatusRaw = str(raw.acoustid_status ?? raw.acoustidStatus);
  const acoustidStatus =
    acoustidStatusRaw === 'own' ||
    acoustidStatusRaw === 'inherited' ||
    acoustidStatusRaw === 'disabled' ||
    acoustidStatusRaw === 'no_key'
      ? acoustidStatusRaw
      : ownKeyConfigured
        ? 'own'
        : !inheritGlobal || !inheritUserKey
          ? 'disabled'
          : !globalUserKeyConfigured
            ? 'no_key'
            : 'inherited';
  const effectiveAutoEnabled = bool(raw.auto_enabled, globalAutoEnabled && autoEnabled);
  const effectiveAudioRecognitionEnabled = bool(
    raw.audio_recognition_enabled,
    globalAudioEnabled && audioEnabled,
  );
  const audioAvailable = bool(
    raw.audio_available,
    effectiveAudioRecognitionEnabled &&
      appKeyConfigured &&
      (ownKeyConfigured || inheritanceEffective),
  );
  return {
    autoEnabled,
    audioEnabled,
    inheritUserKey,
    ownKeyConfigured,
    keyMode: str(
      raw.key_mode ?? raw.keyMode,
      ownKeyConfigured ? 'own' : inheritUserKey ? 'inherit' : 'none',
    ),
    keySource,
    keyStatus,
    globalAutoEnabled,
    globalAudioEnabled,
    inheritGlobal,
    inheritUserKeyEffective: bool(
      raw.inherit_user_key_effective ?? raw.inheritUserKeyEffective,
      inheritGlobal && globalUserKeyConfigured && globalAutoEnabled,
    ),
    inheritanceStatus,
    inheritanceKeyAvailable,
    inheritanceEffective,
    acoustidStatus,
    globalUserKeyConfigured,
    appKeyConfigured,
    effectiveAutoEnabled,
    effectiveAudioRecognitionEnabled,
    audioAvailable,
    configEpoch: str(raw.config_epoch ?? raw.configEpoch),
  };
}

export function normalizePlatformEnrichment(raw: unknown): PlatformEnrichmentState {
  const data = isObject(raw) ? raw : {};
  const config = isObject(data.config) ? data.config : {};
  const source: JsonObject = { ...data, ...config };
  const autoEnabled = bool(source.auto_enabled ?? source.autoEnabled, true);
  const audioRecognitionEnabled = bool(
    source.audio_recognition_enabled ?? source.audioRecognitionEnabled,
    true,
  );
  const inheritUserKey = bool(source.inherit_user_key ?? source.inheritUserKey, true);
  const globalUserKeyConfigured = bool(
    source.global_user_key_configured ??
      source.user_key_configured ??
      source.globalUserKeyConfigured,
    false,
  );
  const appKeyConfigured = bool(source.app_key_configured ?? source.appKeyConfigured, false);
  const inheritanceStatusRaw = str(source.inheritance_status ?? source.inheritanceStatus);
  const inheritanceStatus =
    inheritanceStatusRaw === 'disabled' ||
    inheritanceStatusRaw === 'no_key' ||
    inheritanceStatusRaw === 'available'
      ? inheritanceStatusRaw
      : !inheritUserKey
        ? 'disabled'
        : !globalUserKeyConfigured
          ? 'no_key'
          : 'available';
  const inheritanceKeyAvailable = bool(
    source.inheritance_key_available ?? source.inheritanceKeyAvailable,
    inheritUserKey && globalUserKeyConfigured,
  );
  const inheritUserKeyEffective = bool(
    source.inherit_user_key_effective ?? source.inheritUserKeyEffective,
    inheritanceKeyAvailable && autoEnabled,
  );
  const acoustidStatusRaw = str(source.acoustid_status ?? source.acoustidStatus);
  const acoustidStatus =
    acoustidStatusRaw === 'own' ||
    acoustidStatusRaw === 'inherited' ||
    acoustidStatusRaw === 'disabled' ||
    acoustidStatusRaw === 'no_key'
      ? acoustidStatusRaw
      : !inheritUserKey
        ? 'disabled'
        : !globalUserKeyConfigured
          ? 'no_key'
          : 'inherited';
  const audioAvailable = bool(
    source.audio_available ?? source.audioAvailable,
    audioRecognitionEnabled && appKeyConfigured && inheritUserKeyEffective,
  );
  return {
    autoEnabled,
    audioRecognitionEnabled,
    inheritUserKey,
    inheritUserKeyEffective,
    inheritanceStatus,
    inheritanceKeyAvailable,
    acoustidStatus,
    appKeyConfigured,
    globalUserKeyConfigured,
    userKeyConfigured: bool(
      source.user_key_configured ?? source.userKeyConfigured,
      globalUserKeyConfigured,
    ),
    audioAvailable,
    configEpoch: str(source.config_epoch ?? source.configEpoch),
    raw: data,
  };
}

export function offeredTagFields(candidate: EnrichmentCandidate): EnrichmentTagField[] {
  return ENRICHMENT_TAG_FIELDS.filter((field) => Boolean(candidate.changes[field]));
}

export function candidateConflictFieldSet(candidate: EnrichmentCandidate): Set<string> {
  return new Set<string>([
    ...conflictFieldSet(candidate.conflicts),
    ...candidate.conflictFields,
  ]);
}

function isBlankValue(value: unknown): boolean {
  return value === null || value === undefined || (typeof value === 'string' && value.trim() === '');
}

/** Безопасный предвыбор: только отсутствующие и не конфликтующие поля. */
export function defaultTagSelection(
  track: Track | null,
  candidate: EnrichmentCandidate,
): EnrichmentTagField[] {
  const conflicts = candidateConflictFieldSet(candidate);
  const selection: EnrichmentTagField[] = [];
  for (const field of offeredTagFields(candidate)) {
    const change = candidate.changes[field];
    if (!change) continue;
    if (conflicts.has(field)) continue;
    const current = track ? track[field] : change.from;
    if (isBlankValue(current) || (change.missing && isBlankValue(change.from))) {
      selection.push(field);
    }
  }
  return selection;
}

export function defaultCoverSelection(
  track: Track | null,
  candidate: EnrichmentCandidate,
): boolean {
  if (!candidate.cover?.available || !candidate.cover.previewUrl) return false;
  const conflicts = candidateConflictFieldSet(candidate);
  if (conflicts.has('cover')) return false;
  const hasCover = Boolean(track?.coverUrl) || (track?.coverKind != null && track.coverKind !== 'none');
  return !hasCover;
}

export function enrichmentActionsLabel(actions: readonly EnrichmentAction[]): string {
  const hasTags = actions.includes('tags');
  const hasCover = actions.includes('cover');
  if (hasTags && hasCover) return 'Найдены варианты тегов и обложки';
  if (hasCover) return 'Найдены варианты обложки';
  if (hasTags) return 'Найдены варианты тегов';
  return 'Найдены варианты';
}

export function editorEnrichmentActionLabel(
  missing: readonly string[],
  hasProposal: boolean,
): string {
  if (hasProposal) return 'Посмотреть варианты';
  const needsTags = missing.includes('title') || missing.includes('artist');
  const needsCover = missing.includes('cover');
  if (needsTags && needsCover) return 'Найти теги и обложку';
  if (needsCover) return 'Найти обложку';
  if (needsTags) return 'Найти теги';
  return 'Найти теги и обложку';
}

export function candidateOptionLabel(candidate: EnrichmentCandidate): string {
  const parts: string[] = [];
  const title = candidate.tags.title?.trim() || candidate.releaseTitle?.trim() || 'Без названия';
  const artist = candidate.tags.artist?.trim();
  const album = candidate.tags.album?.trim() || candidate.releaseTitle?.trim();
  const year = candidate.tags.year ?? candidate.releaseYear;
  parts.push(title);
  if (artist) parts.push(artist);
  if (album) parts.push(album);
  if (year) parts.push(String(year));
  if (candidate.versionLabel) parts.push(candidate.versionLabel);
  return parts.join(' · ');
}

export function formatEnrichmentValue(value: unknown): string {
  if (value === null || value === undefined) return 'Не указано';
  if (typeof value === 'number') {
    return Number.isFinite(value) ? String(value) : 'Не указано';
  }
  const text = String(value).trim();
  return text || 'Не указано';
}

export function safeExternalUrl(value: unknown): string | null {
  if (typeof value !== 'string' || !value.trim()) return null;
  try {
    const parsed = new URL(value.trim());
    if (parsed.protocol !== 'https:' && parsed.protocol !== 'http:') return null;
    if (parsed.username || parsed.password) return null;
    return parsed.href;
  } catch {
    return null;
  }
}

export function stationKeyStatusLabel(settings: StationEnrichmentSettings): {
  label: string;
  tone: 'is-live' | 'is-idle';
  reason: string | null;
} {
  if (settings.ownKeyConfigured) {
    return { label: 'Свой ключ подключён', tone: 'is-live', reason: null };
  }
  if (
    settings.inheritUserKey &&
    settings.inheritGlobal &&
    settings.globalUserKeyConfigured &&
    settings.inheritanceEffective
  ) {
    return { label: 'Общий ключ подключён', tone: 'is-live', reason: null };
  }
  let reason = 'Ключ AcoustID не подключён';
  if (!settings.inheritGlobal) {
    reason = 'Наследование общего ключа отключено платформой';
  } else if (!settings.inheritUserKey) {
    reason = 'Наследование общего ключа выключено';
  } else if (
    settings.inheritanceStatus === 'no_key' ||
    !settings.globalUserKeyConfigured
  ) {
    reason = 'Общий ключ не настроен платформой';
  } else if (!settings.globalAutoEnabled) {
    reason = 'Автоматический поиск отключён платформой';
  }
  return { label: 'Не подключён', tone: 'is-idle', reason };
}

export function platformInheritanceStatusLabel(state: PlatformEnrichmentState): {
  label: string;
  tone: 'is-live' | 'is-idle';
  reason: string | null;
} {
  if (
    state.inheritUserKey &&
    state.globalUserKeyConfigured &&
    state.inheritUserKeyEffective
  ) {
    return { label: 'Общий ключ подключён', tone: 'is-live', reason: null };
  }
  let reason = 'Ключ AcoustID не подключён';
  if (!state.inheritUserKey) {
    reason = 'Наследование общего ключа выключено';
  } else if (
    state.inheritanceStatus === 'no_key' ||
    !state.globalUserKeyConfigured
  ) {
    reason = 'Общий ключ не настроен';
  } else if (!state.autoEnabled) {
    reason = 'Автоматический поиск отключён';
  }
  return { label: 'Не подключён', tone: 'is-idle', reason };
}

const PROVIDER_STATES: readonly EnrichmentProviderState[] = [
  'ok',
  'idle',
  'rate_limited',
  'temporarily_unavailable',
  'key_rejected',
  'no_key',
  'disabled',
  'unavailable',
  'unknown',
];

export function normalizeEnrichmentProviderStatus(
  raw: unknown,
  provider = 'acoustid',
): EnrichmentProviderStatus {
  const data = isObject(raw) ? raw : {};
  const stateRaw = str(data.state, 'unknown');
  const state = PROVIDER_STATES.includes(stateRaw as EnrichmentProviderState)
    ? (stateRaw as EnrichmentProviderState)
    : 'unknown';
  return {
    provider: str(data.provider, provider),
    state,
    code: strOrNull(data.code),
    category: strOrNull(data.category),
    updatedAt: strOrNull(data.updated_at ?? data.updatedAt),
    lastSuccessAt: strOrNull(data.last_success_at ?? data.lastSuccessAt),
  };
}

export function normalizeEnrichmentStatus(raw: unknown): EnrichmentStatus {
  const data = isObject(raw) ? raw : {};
  const providersRaw = isObject(data.providers) ? data.providers : {};
  const providers: Record<string, EnrichmentProviderStatus> = {};
  for (const [name, value] of Object.entries(providersRaw)) {
    if (!isObject(value)) continue;
    providers[name] = normalizeEnrichmentProviderStatus(value, name);
  }
  return {
    audioAvailable: bool(data.audio_available ?? data.audioAvailable),
    providers,
    config: isObject(data.config) ? normalizeStationEnrichment(data.config) : null,
    raw: data,
  };
}

export function enrichmentProviderNotice(
  provider: EnrichmentProviderStatus | null | undefined,
): { label: string; tone: 'is-warning' | 'is-error' | 'is-idle' } | null {
  if (!provider) return null;
  switch (provider.state) {
    case 'rate_limited':
      return {
        label: 'AcoustID временно ограничивает частоту запросов',
        tone: 'is-warning',
      };
    case 'temporarily_unavailable':
      return { label: 'AcoustID временно недоступен', tone: 'is-warning' };
    case 'unavailable':
      if (provider.code === 'app_key_missing') {
        return { label: 'AcoustID не настроен: нет ключа приложения', tone: 'is-warning' };
      }
      if (provider.code === 'fpcalc_unavailable') {
        return {
          label: 'Распознавание по аудио недоступно на этом сервере',
          tone: 'is-warning',
        };
      }
      return { label: 'AcoustID временно недоступен', tone: 'is-warning' };
    case 'key_rejected':
      return { label: 'AcoustID отклонил ключ', tone: 'is-error' };
    case 'no_key':
      return { label: 'Ключ AcoustID не подключён', tone: 'is-idle' };
    case 'ok':
    case 'idle':
    case 'disabled':
    case 'unknown':
    default:
      return null;
  }
}
