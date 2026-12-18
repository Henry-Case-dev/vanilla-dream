import http from 'node:http';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const DIST = path.join(ROOT, 'dist');
const PORT = Number(process.env.PORT || 4199);
const BASE = `http://127.0.0.1:${PORT}`;
const COVER = '/mock-cover.svg';
const demoOrigins = ['radio.example', 'reserve.example'].map((id, i) => ({
  id, label: id, origin: `https://${id}`, primary: i === 0,
}));

function currentDemoOrigins() {
  if (!state.demoOrigins) return [];
  return [...demoOrigins]
    .sort((a, b) => Number(b.id === state.demoPrimary) - Number(a.id === state.demoPrimary))
    .map((entry) => ({
      ...entry,
      primary: entry.id === state.demoPrimary,
      reserve: entry.id !== state.demoPrimary,
      role: entry.id === state.demoPrimary ? 'primary' : 'reserve',
    }));
}

function originPoolPayload() {
  const origins = currentDemoOrigins();
  const primary = origins.find((entry) => entry.primary)?.origin ?? null;
  const reserves = origins.filter((entry) => !entry.primary);
  return {
    primary,
    primary_url: primary,
    primary_id: origins[0]?.id ?? null,
    reserve: reserves[0]?.origin ?? null,
    reserve_url: reserves[0]?.origin ?? null,
    reserves,
    allowlist: origins.map((entry) => entry.origin),
    origins,
  };
}

/** Origin, указанный вызывающей стороной через Host/прокси (имитация Caddy). */
function requestedBase(req) {
  if (!req || typeof req !== 'object' || !req.headers) return null;
  const forwarded = String(req.headers['x-forwarded-host'] || '').split(',')[0].trim();
  const rawHost = String(forwarded || req.headers.host || '').trim().toLowerCase();
  if (!rawHost) return null;
  const hostname = rawHost.replace(/:\d+$/, '');
  const match = demoOrigins.find((entry) => new URL(entry.origin).hostname === hostname);
  if (!match) return null;
  return state.demoOrigins ? match.origin : null;
}

function baseForRequest(req) {
  return requestedBase(req) ?? currentDemoOrigins()[0]?.origin ?? BASE;
}

function originFields(payload, base, req) {
  if (!state.demoOrigins) return payload;
  const origins = currentDemoOrigins();
  const pool = originPoolPayload();
  const withUrls = origins.map((entry) => ({
    ...entry,
    urls: {
      stream: `${entry.origin}/${payload.slug}/radio.mp3`,
      mp3: `${entry.origin}/${payload.slug}/radio.mp3`,
      m3u: `${entry.origin}/${payload.slug}/radio.m3u`,
      pls: `${entry.origin}/${payload.slug}/radio.pls`,
      player: `${entry.origin}/${payload.slug}/`,
      metadata: `${entry.origin}/api/public/stations/${payload.slug}/now-playing`,
    },
  }));
  return {
    ...payload,
    public_origins: origins,
    origins: withUrls,
    primary: pool.primary,
    reserve: pool.reserve,
    reserves: pool.reserves,
    allowlist: pool.allowlist,
    base_url: base,
    stream_url: `${base}/${payload.slug}/radio.mp3`,
    m3u_url: `${base}/${payload.slug}/radio.m3u`,
    pls_url: `${base}/${payload.slug}/radio.pls`,
    ...(req ? {} : {}),
  };
}

const MIME = {
  '.html': 'text/html; charset=utf-8',
  '.js': 'text/javascript; charset=utf-8',
  '.css': 'text/css; charset=utf-8',
  '.svg': 'image/svg+xml',
  '.woff2': 'font/woff2',
  '.png': 'image/png',
};

const coverSvg = `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 600 600">
<defs><linearGradient id="g" x1="0" y1="0" x2="1" y2="1"><stop offset="0" stop-color="#382a52"/><stop offset="1" stop-color="#141019"/></linearGradient></defs>
<rect width="600" height="600" fill="url(#g)"/>
<g stroke="#bca1f4" stroke-width="3" stroke-linecap="round" opacity="0.75">
<path d="M160 360v-90"/><path d="M220 400V190"/><path d="M280 370V240"/><path d="M340 410V210"/><path d="M400 360v-80"/><path d="M460 340v-50"/>
</g></svg>`;

const names = [
  'Ночной трамвай',
  'Тихий сигнал',
  'Полночь на кухне',
  'Стеклянный берег',
  'Белый шум моря',
  'Сирень в апреле',
  'Сиреневый дождь',
];

const tracks = Array.from({ length: 120 }, (_, index) => {
  const number = index + 1;
  return {
    id: `t${number}`,
    title: names[index] || `Тихий трек ${String(number).padStart(3, '0')}`,
    artist: index % 3 === 0 ? 'Vanilla Dream' : index % 3 === 1 ? 'Lumen' : 'Медленные письма',
    album: index % 2 === 0 ? 'Ночные волны' : 'Северное сияние',
    genre: 'Ambient',
    year: 2026,
    duration: 180 + (index % 7) * 17,
    bitrate: 320,
    size: 8000000 + index * 1000,
    ext: 'mp3',
    sha256: `sha-${String(number).padStart(3, '0')}`,
    path: `music/t${number}.mp3`,
    replaced_at: null,
    cover_url: index % 4 === 0 ? COVER : null,
    cover_kind: index % 4 === 0 ? 'file' : 'none',
    original_cover_url: COVER,
    is_duplicate: index % 10 === 1,
    duplicate_kind: index % 10 === 1 ? 'tags' : null,
    duplicate_of: index % 10 === 1 ? 't1' : null,
    can_revert_cover: index % 4 === 0,
    source_filename: `track-${String(number).padStart(3, '0')}.mp3`,
    play_count: index,
    pending_delete: false,
    created_at: new Date(Date.UTC(2026, 10, 1, 0, index % 60)).toISOString(),
    updated_at: new Date(Date.UTC(2026, 10, 1, 0, index % 60)).toISOString(),
    stream_url: `/api/admin/tracks/t${number}/stream`,
  };
});

const state = {
  demoPrimary: 'radio.example',
  desired: 'playing',
  status: 'on_air',
  reason: 'playing',
  mode: 'playlist',
  selectedPlaylistId: 'p1',
  effectivePlaylistId: 'p1',
  programPlaylistId: 'p1',
  pendingSource: null,
  overrideInfo: null,
  notice: null,
  lastErrorId: null,
  lastErrorCorrelationId: null,
  liquidsoapServiceState: null,
  liquidsoapServiceStateLabel: null,
  transitionTimers: [],
  stationServiceStatus: { backend: 'active', engine: 'active', maintenance: false, maintenance_state: 'normal', maintenance_since: null, maintenance_reason: null },
  platformServicesGlobalMaintenance: false,
  platformOperation: null,
  operations: {},
  operationSeq: 0,
  activeOperation: null,
  lastOperation: null,
  restartHold: false,
  restartFail: false,
  restartDelayMs: 700,
  revision: 5,
  appliedRevision: 5,
  queueRevision: 3,
  historyRevision: 2,
  currentTrackId: 't1',
  frozenPlayback: null,
  currentSource: {
    kind: 'playlist',
    playlist_id: 'p1',
    name: 'Ночной сиреневый',
    reason: 'selected_playlist',
  },
  startedAt: '2026-11-26T04:00:00+00:00',
  audioReality: true,
  recoveryPending: false,
  recoveryBlocked: false,
  sourceHasTracks: true,
  remainderIds: tracks.slice(20, 90).map((track) => track.id),
  remainderFailAt: null,
  queue: [
    { id: 'pos-2', trackId: 't2', manual: false, prepared: true },
    { id: 'pos-3', trackId: 't3', manual: false, prepared: true },
    { id: 'pos-4', trackId: 't4', manual: false, prepared: false },
    { id: 'pos-5', trackId: 't5', manual: false, prepared: false },
  ],
  delayMs: 0,
  audioDelayMs: 0,
  pendingSyncOnAdd: false,
  queueRaceOnce: false,
  rotationRepeat: false,
  systemSettings: { shuffle: true, repeat_mode: 'all' },
  playlists: {
    p1: {
      id: 'p1',
      name: 'Ночной сиреневый',
      description: 'Медленные треки для ночного эфира',
      shuffle: true,
      repeat_mode: 'all',
      cover_kind: 'auto',
      cover_url: `${COVER}?v=1764000000`,
      membership: new Set(['t1', 't2', 't3', 't5']),
      updated_at: '2026-11-25T04:00:00+00:00',
    },
    p2: {
      id: 'p2',
      name: 'Утренний свет',
      description: 'Тихий старт дня',
      shuffle: false,
      repeat_mode: 'none',
      cover_kind: 'none',
      cover_url: null,
      membership: new Set(),
      updated_at: '2026-11-25T04:00:00+00:00',
    },
    p3: {
      id: 'p3',
      name: 'Ротация вечера',
      description: 'Плейлист под управлением ротации',
      shuffle: false,
      repeat_mode: 'all',
      repeat_governed_by: 'rotation',
      cover_kind: 'auto',
      cover_url: `${COVER}?v=1764000000`,
      membership: new Set(['t4', 't6']),
      updated_at: '2026-11-25T04:00:00+00:00',
    },
  },
  settings: {
    station_name: 'Vanilla Dream Radio',
    station_description: 'Круглосуточный сиреневый эфир',
    station_genre: 'Eclectic',
    bitrate: 128,
    timezone: 'Asia/Magadan',
    schedule_enabled: true,
    default_transition: 'after_track',
    default_playlist_id: '',
    queue_depth: 6,
    max_upload_mb: 300,
    max_library_gb: 0,
    desired_state: 'playing',
    engine_last_start: '2026-11-25T00:00:00+00:00',
    engine_last_error: '',
  },
  station: {
    id: 'st_vanilladream',
    slug: 'vanilla-dream',
    name: 'Vanilla Dream Radio',
    description: 'Круглосуточный сиреневый эфир',
    genre: 'Eclectic',
    stream_name: null,
    icon: 'Orbit',
    color: '#B9A5E8',
    visible: true,
    order_index: 0,
    revision: 1,
    bitrate_override: null,
    timezone_override: null,
    transition_override: null,
    anu_mode: 'inherit',
    anu_key: null,
    anu_last_check_at: null,
    anu_last_error: null,
    last_used_source: null,
    last_used_at: null,
    default_playlist_id: '',
  },
  extraStations: [],
  deletedStationIds: [],
  deletingStations: new Map(),
  stationDeleteMode: 'ok',
  stationDeleteDelayMs: 350,
  platformDefaults: { bitrate: 128, schedule_timezone: 'Asia/Magadan', default_transition: 'after_track', revision: 1 },
  backups: [],
  backupSeq: 0,
  backupPolicy: { auto_backups: false, station_ids: [], type: 'settings_data', schedule: 'daily', retention: 1 },
  invitations: [],
  passwordResets: [],
  mockUser: { id: 'acc_owner', username: 'owner', role: 'owner', can_create: true },
  mockAccounts: [],
  stationCreateLog: [],
  stationIdempotency: new Map(),
  rotation: { mode: 'sequential', items: [], revision: 1 },
  scheduleRules: [],
  scheduleRevision: 1,
  mockC: {
    configRuntimeApply: null,
    defaultsApply: null,
    anuApply: null,
    restoreRuntime: null,
    restorePush: null,
    modeSync: null,
    overrideSync: null,
    scheduleSync: null,
    rotationSync: null,
    configApply: null,
    effectiveApply: null,
    minReserveBytes: null,
    backupHold: false,
    deleteSyncFail: false,
    sharedDelete: false,
  },
  enrichment: makeEnrichmentState(),
};

const byId = new Map(tracks.map((track) => [track.id, track]));

const initialTracks = JSON.stringify(tracks);
const initialPlaylists = JSON.stringify(
  Object.fromEntries(
    Object.entries(state.playlists).map(([id, playlist]) => [
      id,
      { ...playlist, membership: [...playlist.membership] },
    ]),
  ),
);

function scheduleTransition(callback, delay) {
  const timer = setTimeout(() => {
    state.transitionTimers = (state.transitionTimers || []).filter((item) => item !== timer);
    callback();
  }, delay);
  state.transitionTimers = [...(state.transitionTimers || []), timer];
}

function resetMock() {
  for (const timer of state.transitionTimers || []) clearTimeout(timer);
  state.transitionTimers = [];
  state.demoOrigins = process.env.VD_MOCK_ORIGINS === '1';
  state.demoPrimary = 'radio.example';
  state.dnsStamp = null;
  tracks.splice(0, tracks.length, ...JSON.parse(initialTracks));
  byId.clear();
  tracks.forEach((track) => byId.set(track.id, track));
  const playlists = JSON.parse(initialPlaylists);
  state.playlists = Object.fromEntries(
    Object.entries(playlists).map(([id, playlist]) => [
      id,
      { ...playlist, membership: new Set(playlist.membership) },
    ]),
  );
  state.desired = 'playing';
  state.status = 'on_air';
  state.reason = 'playing';
  state.mode = 'playlist';
  state.selectedPlaylistId = 'p1';
  state.effectivePlaylistId = 'p1';
  state.programPlaylistId = 'p1';
  state.pendingSource = null;
  state.overrideInfo = null;
  state.notice = null;
  state.lastErrorId = null;
  state.lastErrorCorrelationId = null;
  state.liquidsoapServiceState = null;
  state.liquidsoapServiceStateLabel = null;
  state.transitionTimers = state.transitionTimers || [];
  state.stationServiceStatus = { backend: 'active', engine: 'active', maintenance: false, maintenance_state: 'normal', maintenance_since: null, maintenance_reason: null };
  state.platformServicesGlobalMaintenance = false;
  state.platformOperation = null;
  state.operations = {};
  state.operationSeq = 0;
  state.activeOperation = null;
  state.lastOperation = null;
  state.restartHold = false;
  state.restartFail = false;
  state.restartDelayMs = 700;
  state.revision = 5;
  state.appliedRevision = 5;
  state.queueRevision = 3;
  state.historyRevision = 2;
  state.currentTrackId = 't1';
  state.frozenPlayback = null;
  state.currentSource = {
    kind: 'playlist',
    playlist_id: 'p1',
    name: 'Ночной сиреневый',
    reason: 'selected_playlist',
  };
  state.startedAt = '2026-11-26T04:00:00+00:00';
  state.audioReality = true;
  state.recoveryPending = false;
  state.recoveryBlocked = false;
  state.sourceHasTracks = true;
  state.remainderIds = tracks.slice(20, 90).map((track) => track.id);
  state.remainderFailAt = null;
  state.queue = [
    { id: 'pos-2', trackId: 't2', manual: false, prepared: true },
    { id: 'pos-3', trackId: 't3', manual: false, prepared: true },
    { id: 'pos-4', trackId: 't4', manual: false, prepared: false },
    { id: 'pos-5', trackId: 't5', manual: false, prepared: false },
  ];
  state.delayMs = 0;
  state.audioDelayMs = 0;
  state.pendingSyncOnAdd = false;
  state.queueRaceOnce = false;
  state.rotationRepeat = false;
  state.systemSettings = { shuffle: true, repeat_mode: 'all' };
  state.settings = {
    station_name: 'Vanilla Dream Radio',
    station_description: 'Круглосуточный сиреневый эфир',
    station_genre: 'Eclectic',
    bitrate: 128,
    timezone: 'Asia/Magadan',
    schedule_enabled: true,
    default_transition: 'after_track',
    default_playlist_id: '',
    queue_depth: 6,
    max_upload_mb: 300,
    max_library_gb: 0,
    desired_state: 'playing',
    engine_last_start: '2026-11-25T00:00:00+00:00',
    engine_last_error: '',
  };
  stateMedia.batches.clear();
  stateMedia.exports.clear();
  stateMedia.seq = 0;
  stateMedia.requests = [];
  stateMedia.uploadAttempts = [];
  stateMedia.replaceStaleOnce = false;
  stateMedia.replaceFailOnce = false;
  stateMedia.replaceFailAttempt = 0;
  stateMedia.replaceAttempts = 0;
  stateMedia.noTargetOnce = false;
  stateMedia.disk = defaultDiskState();
  state.station = {
    id: 'st_vanilladream',
    slug: 'vanilla-dream',
    name: 'Vanilla Dream Radio',
    description: 'Круглосуточный сиреневый эфир',
    genre: 'Eclectic',
    stream_name: null,
    icon: 'Orbit',
    color: '#B9A5E8',
    visible: true,
    order_index: 0,
    revision: 1,
    bitrate_override: null,
    timezone_override: null,
    transition_override: null,
    anu_mode: 'inherit',
    anu_key: null,
    anu_last_check_at: null,
    anu_last_error: null,
    last_used_source: null,
    last_used_at: null,
    default_playlist_id: '',
  };
  state.extraStations = [];
  state.deletedStationIds = [];
  state.deletingStations = new Map();
  state.stationDeleteMode = 'ok';
  state.stationDeleteDelayMs = 350;
  state.platformDefaults = { bitrate: 128, schedule_timezone: 'Asia/Magadan', default_transition: 'after_track', revision: 1 };
  state.backups = [];
  state.backupSeq = 0;
  state.backupPolicy = { auto_backups: false, station_ids: [], type: 'settings_data', schedule: 'daily', retention: 1 };
  state.invitations = [];
  state.passwordResets = [];
  state.mockUser = { id: 'acc_owner', username: 'owner', role: 'owner', can_create: true };
  state.mockAccounts = [];
  state.stationCreateLog = [];
  state.stationIdempotency = new Map();
  state.rotation = { mode: 'sequential', items: [], revision: 1 };
  state.scheduleRules = [];
  state.scheduleRevision = 1;
  state.mockC = {
    configRuntimeApply: null,
    defaultsApply: null,
    anuApply: null,
    restoreRuntime: null,
    restorePush: null,
    modeSync: null,
    overrideSync: null,
    scheduleSync: null,
    rotationSync: null,
    configApply: null,
    effectiveApply: null,
    minReserveBytes: null,
    backupHold: false,
    deleteSyncFail: false,
    sharedDelete: false,
  };
  state.enrichment = makeEnrichmentState();
  resetRandomness();
}

const MOCK_ANU_LABELS = { anu: 'ANU Quantum Numbers', lfdr: 'LfDR', local: 'SystemRandom' };

function defaultMockQuota() {
  return {
    provider: 'anu',
    scope: 'key',
    scope_mode: 'global',
    per_station: false,
    shared: true,
    limit: 100,
    used: 0,
    remaining: 100,
    fill_ratio: 0,
    fill_percent: 0,
    month: '2026-12',
    persisted: true,
    authoritative: true,
    period: 'monthly',
    period_timezone: 'UTC',
    period_start: '2026-12-01T00:00:00+00:00',
    reset_at: '2027-01-01T00:00:00+00:00',
  };
}

function finalizeMockQuota(raw) {
  const quota = { ...defaultMockQuota(), ...(raw || {}) };
  const limit = Math.max(0, Number(quota.limit) || 0);
  const used = Math.max(0, Number(quota.used) || 0);
  const remaining = quota.remaining === null || quota.remaining === undefined
    ? Math.max(0, limit - used)
    : Math.max(0, Number(quota.remaining));
  const ratio = limit > 0 ? Math.min(1, Math.max(0, used / limit)) : 0;
  return {
    ...quota,
    limit,
    used,
    remaining,
    fill_ratio: quota.fill_ratio ?? Number(ratio.toFixed(4)),
    fill_percent: quota.fill_percent ?? Math.round(ratio * 100),
  };
}

function applyQuotaScope(quota, scopeMode, shared) {
  if (!quota) return null;
  return {
    ...quota,
    scope: 'key',
    scope_mode: scopeMode,
    shared,
    per_station: false,
  };
}

function emptyAnuSource() {
  return {
    source: 'anu',
    label: MOCK_ANU_LABELS.anu,
    configured: false,
    state: 'not_configured',
    availability: 'not_configured',
    key_status: 'not_configured',
    buffered_bytes: 0,
    last_error: null,
    last_error_at: null,
    last_fallback: null,
    last_fallback_at: null,
    last_success_at: null,
    last_used_at: null,
  };
}

function defaultLfdrSource() {
  return {
    source: 'lfdr',
    label: MOCK_ANU_LABELS.lfdr,
    configured: true,
    state: 'connected',
    availability: 'active_connected',
    buffered_bytes: 0,
    last_error: null,
    last_error_at: null,
    last_fallback: null,
    last_fallback_at: null,
    last_success_at: '2026-11-30T09:30:00Z',
    last_used_at: null,
  };
}

function defaultLocalSource() {
  return {
    source: 'local',
    label: MOCK_ANU_LABELS.local,
    configured: true,
    state: 'available',
    availability: 'available',
    buffered_bytes: 0,
    last_error: null,
    last_error_at: null,
    last_success_at: null,
    last_used_at: null,
  };
}

const stateRandomness = {
  sources: {
    anu: emptyAnuSource(),
    lfdr: defaultLfdrSource(),
    local: defaultLocalSource(),
  },
  last_used: { source: null, at: null },
  last_error: { source: null, category: null, at: null },
  active_source: null,
  availabilityOverride: null,
  keyStatusOverride: null,
  quota: defaultMockQuota(),
  secret: null,
  delayMs: 0,
  checkCached: false,
  requests: [],
};

function resetRandomness() {
  stateRandomness.sources.anu = emptyAnuSource();
  stateRandomness.sources.lfdr = defaultLfdrSource();
  stateRandomness.sources.local = defaultLocalSource();
  stateRandomness.last_used = { source: null, at: null };
  stateRandomness.last_error = { source: null, category: null, at: null };
  stateRandomness.active_source = null;
  stateRandomness.availabilityOverride = null;
  stateRandomness.keyStatusOverride = null;
  stateRandomness.quota = defaultMockQuota();
  stateRandomness.secret = null;
  stateRandomness.delayMs = 0;
  stateRandomness.checkCached = false;
  stateRandomness.requests.length = 0;
}

function defaultDiskState() {
  return {
    totalBytes: 97000000000,
    usedBytes: 56000000000,
    freeBytes: 41000000000,
    reservedBytes: 0,
    systemReserveBytes: 3 * 1024 ** 3,
    reservePersisted: false,
    availableOverride: null,
    fail: false,
    upload507: false,
    upload507Middleware: false,
    uploadDelayMs: 0,
  };
}

const stateMedia = {
  batches: new Map(),
  exports: new Map(),
  seq: 0,
  requests: [],
  uploadAttempts: [],
  replaceStaleOnce: false,
  replaceFailOnce: false,
  replaceFailAttempt: 0,
  replaceAttempts: 0,
  noTargetOnce: false,
  disk: defaultDiskState(),
};

function nowIso(offsetMs = 0) {
  return new Date(Date.now() + offsetMs).toISOString();
}

function nextId(prefix) {
  stateMedia.seq += 1;
  return `${prefix}${stateMedia.seq}`;
}

function comparison(track) {
  return {
    id: track.id,
    title: track.title,
    artist: track.artist,
    album: track.album,
    duration: track.duration,
    size: track.size,
    bitrate: track.bitrate,
    cover_url: versionedCover(track),
  };
}

/**
 * Same rule as the real backend: the cover URL carries a version derived from
 * the track's own timestamps, so it changes only after the track row changes.
 */
function versionedCover(track) {
  if (!track.cover_url) return null;
  const stamp = track.replaced_at || track.updated_at || '';
  const parsed = Date.parse(stamp);
  const version = Number.isFinite(parsed) ? parsed : 0;
  const base = String(track.cover_url).split('?')[0];
  return `${base}?v=${version}`;
}

function withVersionedCover(track) {
  return { ...track, cover_url: versionedCover(track) };
}

/** Имитирует rewrite_public_payload реального gateway: обложки на запрошенном origin. */
function rewriteCoverBase(value, base) {
  if (Array.isArray(value)) {
    value.forEach((item) => rewriteCoverBase(item, base));
    return;
  }
  if (!value || typeof value !== 'object') return;
  for (const key of Object.keys(value)) {
    if (key === 'cover_url' && typeof value[key] === 'string' && value[key].startsWith('/')) {
      value[key] = `${base}${value[key]}`;
    } else {
      rewriteCoverBase(value[key], base);
    }
  }
}

function candidateSummary(track) {
  return { ...comparison(track), is_duplicate: Boolean(track.is_duplicate) };
}

function decoratePending(item) {
  const candidates = (item.matches || [])
    .map((match) => byId.get(match.track?.id))
    .filter(Boolean)
    .map(candidateSummary);
  item.replace_candidates = candidates;
  item.identical = Boolean(item.identical);
  item.can_replace = item.state === 'pending' && candidates.length > 0 && !item.identical;
  item.replace_target = candidates.length === 1 ? candidates[0] : null;
  item.decision_target = item.decision_target ?? null;
  return item;
}

function batchItemPayload(item) {
  return {
    id: item.id,
    filename: item.filename,
    size: item.size,
    state: item.state,
    reason: item.reason,
    metadata: item.metadata,
    matches: item.matches,
    decision: item.decision,
    decision_target: item.decision_target ?? null,
    error: item.error,
    can_replace: item.can_replace ?? false,
    identical: item.identical ?? false,
    replace_target: item.replace_target ?? null,
    replace_candidates: item.replace_candidates ?? [],
  };
}

function batchPayload(batch) {
  const counts = { added: 0, replaced: 0, pending: 0, skipped: 0, errors: 0 };
  for (const item of batch.items) {
    if (item.state === 'added' || item.state === 'saved') counts.added += 1;
    else if (item.state === 'replaced') counts.replaced += 1;
    else if (item.state === 'pending') counts.pending += 1;
    else if (item.state === 'skipped') counts.skipped += 1;
    else if (item.state === 'error') counts.errors += 1;
  }
  const status =
    counts.pending > 0
      ? 'pending'
      : batch.cancelled
        ? 'cancelled'
        : batch.items.some((item) => item.state === 'uploading' || item.state === 'processing')
          ? 'processing'
          : 'done';
  return {
    id: batch.id,
    status,
    total: batch.items.length,
    counts,
    items: batch.items.map(batchItemPayload),
  };
}

function readRaw(req) {
  return new Promise((resolve) => {
    const chunks = [];
    req.on('data', (chunk) => chunks.push(chunk));
    req.on('end', () => resolve(Buffer.concat(chunks)));
  });
}

/**
 * Читает тело multipart-запроса и различает полное получение и обрыв.
 * Реальный backend импортирует файл синхронно после получения тела, поэтому
 * обрыв клиента после полного тела не должен отменять уже принятый импорт.
 */
function readRawComplete(req) {
  return new Promise((resolve) => {
    const chunks = [];
    let settled = false;
    const finish = (complete) => {
      if (settled) return;
      settled = true;
      req.off('data', onData);
      req.off('end', onEnd);
      req.off('aborted', onAborted);
      req.off('error', onError);
      req.off('close', onClose);
      resolve({ buffer: complete ? Buffer.concat(chunks) : Buffer.alloc(0), complete });
    };
    const onData = (chunk) => chunks.push(chunk);
    const onEnd = () => finish(true);
    const onAborted = () => finish(false);
    const onError = () => finish(false);
    const onClose = () => {
      if (!req.complete) finish(false);
    };
    req.on('data', onData);
    req.on('end', onEnd);
    req.on('aborted', onAborted);
    req.on('error', onError);
    req.on('close', onClose);
  });
}

function multipartField(buffer, name) {
  const text = buffer.toString('latin1');
  const match = text.match(new RegExp(`name="${name}"\\r?\\n\\r?\\n([^\\r]*)`));
  return match ? Buffer.from(match[1], 'latin1').toString('utf8') : '';
}

function multipartFilename(buffer) {
  const text = buffer.toString('latin1');
  const match = text.match(/filename="([^"]*)"/);
  if (!match) return 'upload.mp3';
  return Buffer.from(match[1], 'latin1').toString('utf8');
}

function exportJobPayload(job) {
  return {
    id: job.id,
    state: job.state,
    processed: job.processed,
    total: job.total,
    progress: job.total > 0 ? job.processed / job.total : 0,
    archive: job.archive,
    error: job.error,
    expires_at: job.expires_at,
  };
}

function activeTracks() {
  return tracks.filter((track) => !track.pending_delete);
}

function tracksBytes(list) {
  return list.reduce((sum, track) => sum + (Number(track.size) || 0), 0);
}

function deletePreviewPayload(station) {
  const primary = isPrimaryStation(station);
  if (!primary) ensureStationRuntime(station, station.desired || 'stopped');
  const active = primary ? activeTracks() : stationActiveLocalTracks(station);
  const pending = primary ? tracks.filter((track) => track.pending_delete) : stationLocalTracks(station).filter((track) => track.pending_delete);
  const musicBytes = tracksBytes(primary ? tracks : stationLocalTracks(station));
  const pendingBytes = tracksBytes(pending);
  const coverBytes = primary ? 120000 : 0;
  const dbBytes = primary ? 65536 : 4096;
  const totalBytes = musicBytes + coverBytes + dbBytes;
  return {
    name: station.name,
    slug: station.slug,
    station_id: station.id,
    revision: station.revision,
    active_air: primary ? state.desired === 'playing' : station.desired === 'playing',
    tracks: active.length,
    active_tracks: active.length,
    pending_delete_tracks: pending.length,
    pending_delete_bytes: pendingBytes,
    total_bytes: totalBytes,
    bytes: totalBytes,
    data_bytes: totalBytes,
    music_bytes: musicBytes,
    cover_bytes: coverBytes,
    db_bytes: dbBytes,
    sizes: {
      tracks: active.length,
      active_tracks: active.length,
      pending_delete_tracks: pending.length,
      pending_delete_bytes: pendingBytes,
      total_bytes: totalBytes,
      music_bytes: musicBytes,
      cover_bytes: coverBytes,
      db_bytes: dbBytes,
    },
    backup_available: true,
    backups_available: true,
    download_available: true,
    download_links: [],
  };
}

function playlistTracks(id) {
  if (id === 'library') return activeTracks();
  const playlist = state.playlists[id];
  if (!playlist) return [];
  return [...playlist.membership]
    .map((trackId) => byId.get(trackId))
    .filter((track) => Boolean(track) && !track.pending_delete);
}

function userPlaylistCount(trackId) {
  return Object.values(state.playlists).filter((playlist) =>
    playlist.membership.has(trackId),
  ).length;
}

function trackWithCounts(track) {
  return { ...withVersionedCover(track), playlists_count: userPlaylistCount(track.id) };
}

/* ------------------------------------------------------------------ */
/* Обогащение метаданных (детерминированный mock)                     */
/* ------------------------------------------------------------------ */

function makeEnrichmentState() {
  return {
    autoEnabled: true,
    audioRecognitionEnabled: true,
    inheritUserKey: true,
    globalUserKeyConfigured: true,
    appKeyConfigured: true,
    acoustidProvider: { state: null, code: null, category: null },
    configEpoch: '1',
    proposals: new Map(),
    versions: new Map(),
    statusByTrack: new Map(),
    searchJobs: new Map(),
    searchOutcome: 'proposal',
    searchDelayMs: 250,
    undo: new Map(),
    coverFailIds: new Set(),
    applyFailure: null,
    sequence: 0,
    idempotent: new Map(),
  };
}

function enrichmentVersion(trackId) {
  const current = state.enrichment.versions.get(trackId);
  if (current) return current;
  const version = `${trackId}-v1`;
  state.enrichment.versions.set(trackId, version);
  return version;
}

function bumpEnrichmentVersion(trackId) {
  // Последовательная версия без случайности: тесты детерминированы.
  const current = state.enrichment.versions.get(trackId) || `${trackId}-v0`;
  const match = /-v(\d+)$/.exec(current);
  const number = match ? Number(match[1]) + 1 : 2;
  const value = `${trackId}-v${number}`;
  state.enrichment.versions.set(trackId, value);
  return value;
}

function enrichmentViewForGlobal() {
  const g = state.enrichment;
  let inheritanceStatus = 'available';
  if (!g.inheritUserKey) inheritanceStatus = 'disabled';
  else if (!g.globalUserKeyConfigured) inheritanceStatus = 'no_key';
  const inheritKeyAvailable = Boolean(g.inheritUserKey && g.globalUserKeyConfigured);
  const inheritEffective = Boolean(inheritKeyAvailable && g.autoEnabled);
  const acoustidStatus = !g.inheritUserKey
    ? 'disabled'
    : !g.globalUserKeyConfigured
      ? 'no_key'
      : 'inherited';
  const audioAvailable = Boolean(
    g.audioRecognitionEnabled && g.appKeyConfigured && inheritEffective,
  );
  return {
    auto_enabled: g.autoEnabled,
    audio_recognition_enabled: g.audioRecognitionEnabled,
    inherit_user_key: g.inheritUserKey,
    inherit_user_key_effective: inheritEffective,
    inheritance_key_available: inheritKeyAvailable,
    inheritance_confirmed: true,
    inheritance_status: inheritanceStatus,
    acoustid_status: acoustidStatus,
    app_key_configured: g.appKeyConfigured,
    global_user_key_configured: g.globalUserKeyConfigured,
    user_key_configured: g.globalUserKeyConfigured,
    audio_available: audioAvailable,
    config_epoch: g.configEpoch,
  };
}

function platformEnrichmentPayload() {
  const config = enrichmentViewForGlobal();
  return {
    ok: true,
    config,
    ...config,
    inheritance: {
      stored: config.inherit_user_key,
      confirmed: true,
      key_available: config.inheritance_key_available,
      effective: config.inherit_user_key_effective,
      status: config.inheritance_status,
      global_user_key_configured: config.global_user_key_configured,
    },
    status: {
      audio_recognition_enabled: config.audio_recognition_enabled,
      audio_available: config.audio_available,
      app_key_configured: config.app_key_configured,
      global_user_key_configured: config.global_user_key_configured,
      inheritance_status: config.inheritance_status,
      inheritance_key_available: config.inheritance_key_available,
      acoustid_status: config.acoustid_status,
      config_epoch: config.config_epoch,
    },
    diagnostics: {
      totals: {
        stations: allStations().length,
        proposals_open: state.enrichment.proposals.size,
        proposal_tracks_total: state.enrichment.proposals.size,
        jobs_queued: 0,
        jobs_processing: 0,
        jobs_deferred: 0,
        jobs_error: 0,
        jobs_complete: 0,
        jobs_no_match: 0,
      },
      stations: [],
    },
  };
}

function stationEnrichmentView(station) {
  const view = enrichmentViewForGlobal();
  const stationAuto = station.enrichmentAutoEnabled ?? true;
  const stationAudio = station.enrichmentAudioEnabled ?? true;
  const stationInherit = station.enrichmentInheritKey ?? true;
  const ownConfigured = Boolean(station.enrichmentOwnKeyConfigured);
  const inheritKeyAvailable = Boolean(
    stationInherit && view.inherit_user_key && view.global_user_key_configured,
  );
  const inheritEffective = Boolean(inheritKeyAvailable && view.auto_enabled);
  let keySource = 'none';
  let keyStatus = 'not_connected';
  if (ownConfigured) {
    keySource = 'own';
    keyStatus = 'own';
  } else if (inheritEffective) {
    keySource = 'inherited';
    keyStatus = 'inherited';
  } else if (inheritKeyAvailable) {
    keyStatus = 'inherited';
  }
  const acoustidStatus = ownConfigured
    ? 'own'
    : !view.inherit_user_key || !stationInherit
      ? 'disabled'
      : !view.global_user_key_configured
        ? 'no_key'
        : 'inherited';
  const autoEnabled = Boolean(view.auto_enabled && stationAuto);
  const audioEnabled = Boolean(view.audio_recognition_enabled && stationAudio);
  const audioAvailable = Boolean(
    audioEnabled &&
      view.app_key_configured &&
      (ownConfigured || inheritEffective),
  );
  const stationEpoch = Number(station.enrichmentConfigEpoch || 0);
  return {
    station_auto_enabled: stationAuto,
    station_audio_enabled: stationAudio,
    station_inherit_key: stationInherit,
    inherit_user_key: stationInherit,
    user_key_configured: ownConfigured,
    station: {
      auto_enabled: stationAuto,
      audio_recognition_enabled: stationAudio,
      inherit_user_key: stationInherit,
    },
    own_key_configured: ownConfigured,
    key_mode: ownConfigured ? 'own' : stationInherit ? 'inherit' : 'none',
    key_source: keySource,
    key_status: keyStatus,
    global_auto_enabled: view.auto_enabled,
    global_audio_enabled: view.audio_recognition_enabled,
    inherit_global: view.inherit_user_key,
    inherit_user_key_effective: Boolean(
      view.inherit_user_key && view.global_user_key_configured && view.auto_enabled,
    ),
    inheritance_confirmed: true,
    inheritance_status: view.inheritance_status,
    inheritance_key_available: inheritKeyAvailable,
    inheritance_effective: inheritEffective,
    acoustid_status: acoustidStatus,
    global_user_key_configured: view.global_user_key_configured,
    app_key_configured: view.app_key_configured,
    auto_enabled: autoEnabled,
    audio_recognition_enabled: audioEnabled,
    audio_available: audioAvailable,
    effective: {
      auto_enabled: autoEnabled,
      audio_recognition_enabled: audioEnabled,
      inheritance_effective: inheritEffective,
      inheritance_key_available: inheritKeyAvailable,
      key_status: keyStatus,
      audio_available: audioAvailable,
      config_epoch: `${view.config_epoch}:${stationEpoch}`,
    },
    config_epoch: `${view.config_epoch}:${stationEpoch}`,
  };
}

function enrichmentStatusPayload(station) {
  const view = stationEnrichmentView(station);
  const override = state.enrichment.acoustidProvider;
  let provider;
  if (override && override.state) {
    provider = {
      provider: 'acoustid',
      epoch: view.config_epoch,
      state: override.state,
      code: override.code ?? null,
      category: override.category ?? null,
      updated_at: override.updated_at ?? nowIso(),
      last_success_at: override.last_success_at ?? null,
    };
  } else if (!view.audio_recognition_enabled) {
    provider = {
      provider: 'acoustid', epoch: view.config_epoch, state: 'disabled', code: 'audio_disabled',
      category: 'config', updated_at: null, last_success_at: null,
    };
  } else if (!view.app_key_configured) {
    provider = {
      provider: 'acoustid', epoch: view.config_epoch, state: 'unavailable', code: 'app_key_missing',
      category: 'config', updated_at: null, last_success_at: null,
    };
  } else if (view.key_status === 'not_connected' || view.acoustid_status === 'no_key') {
    provider = {
      provider: 'acoustid', epoch: view.config_epoch, state: 'no_key', code: 'user_key_required',
      category: 'config', updated_at: null, last_success_at: null,
    };
  } else {
    provider = {
      provider: 'acoustid', epoch: view.config_epoch, state: 'idle', code: null,
      category: null, updated_at: null, last_success_at: null,
    };
  }
  return {
    proposals_open: state.enrichment.proposals.size,
    proposal_tracks_total: state.enrichment.proposals.size,
    jobs: { queued: 0, processing: 0, proposal: 0, no_match: 0, complete: 0, deferred: 0, error: 0, cancelled: 0 },
    last_search_at: null,
    audio_available: view.audio_available,
    providers: {
      acoustid: provider,
      musicbrainz: { provider: 'musicbrainz', epoch: view.config_epoch, state: 'idle', code: null, category: null, updated_at: null, last_success_at: null },
      coverart: { provider: 'coverart', epoch: view.config_epoch, state: 'idle', code: null, category: null, updated_at: null, last_success_at: null },
    },
    config: view,
    worker_running: true,
  };
}

function serializeEnrichmentProposal(proposal) {
  if (!proposal || proposal.state !== 'open') return null;
  const rejected = new Set(proposal.rejectedParts || []);
  const actions = (proposal.actions || []).filter((action) => !rejected.has(action));
  if (actions.length === 0) return null;
  const version = enrichmentVersion(proposal.trackId);
  return {
    id: proposal.id,
    track_id: proposal.trackId,
    reasons: proposal.reasons || [],
    source_label: proposal.sourceLabel || null,
    release_url: proposal.releaseUrl || null,
    actions,
    candidates: (proposal.candidates || []).map((candidate) => {
      const changes =
        rejected.has('tags')
          ? {}
          : candidate.changes || {};
      return {
        id: candidate.id,
        tags: candidate.tags || {
          title: null,
          artist: null,
          album: null,
          year: null,
          genre: null,
        },
        duration: candidate.duration ?? null,
        version_label: candidate.versionLabel ?? candidate.version_label ?? null,
        release_title: candidate.releaseTitle ?? candidate.release_title ?? null,
        release_year: candidate.releaseYear ?? candidate.release_year ?? null,
        cover: {
          preview_url:
            rejected.has('cover') || !candidate.cover?.available
              ? null
              : `/api/admin/tracks/${proposal.trackId}/enrichment/candidates/${candidate.id}/cover`,
          available: Boolean(!rejected.has('cover') && candidate.cover?.available),
          kind: rejected.has('cover') ? null : candidate.cover?.kind ?? null,
        },
        changes,
        conflicts: candidate.conflicts || [],
        conflict_fields: candidate.conflictFields || [],
        reasons: candidate.reasons || [],
      };
    }),
    changes: proposal.changes || [],
    conflicts: proposal.conflicts || [],
    conflict_fields: proposal.conflictFields || [],
    version,
    expected_version: version,
  };
}

function enrichmentProposalSummary(trackId) {
  const proposal = state.enrichment.proposals.get(trackId);
  const serialized = serializeEnrichmentProposal(proposal);
  if (!serialized) return null;
  return { id: serialized.id, actions: serialized.actions };
}

function enrichmentMissingForTrack(track) {
  const missing = [];
  if (!String(track.title || '').trim()) missing.push('title');
  if (!String(track.artist || '').trim()) missing.push('artist');
  if (!track.cover_url) missing.push('cover');
  return missing;
}

function enrichmentProposalTrackPayload(track) {
  return {
    ...trackWithCounts(track),
    proposal: enrichmentProposalSummary(track.id),
  };
}

function advanceEnrichmentSearch(trackId) {
  const g = state.enrichment;
  const job = g.searchJobs.get(trackId);
  if (!job) return;
  if (Date.now() < job.readyAt) return;
  g.searchJobs.delete(trackId);
  if (job.outcome === 'no_match') {
    g.statusByTrack.set(trackId, 'no_match');
    return;
  }
  if (job.outcome === 'error') {
    g.statusByTrack.set(trackId, 'error');
    return;
  }
  const track = byId.get(trackId);
  if (!track) {
    g.statusByTrack.set(trackId, 'no_match');
    return;
  }
  const proposal = createEnrichmentSearchProposal(track, job.refinement || {});
  if (proposal) {
    g.proposals.set(trackId, proposal);
    g.statusByTrack.set(trackId, 'proposal');
  } else {
    g.statusByTrack.set(trackId, 'no_match');
  }
}

function buildEnrichmentChange(track, field, to, forceMissing = false) {
  const rawFrom = track[field];
  const missing =
    forceMissing ||
    rawFrom === null ||
    rawFrom === undefined ||
    String(rawFrom).trim() === '';
  return {
    from: rawFrom ?? null,
    to,
    missing,
    kind: missing ? 'missing' : 'replace',
  };
}

function createEnrichmentSearchProposal(track, refinement = {}) {
  const title = String(refinement.title || '').trim() || track.title || 'Название';
  const artist =
    String(refinement.artist || '').trim() || track.artist || 'Неизвестный исполнитель';
  const album =
    String(refinement.album || '').trim() || track.album || 'Альбом';
  const year = track.year ?? 2024;
  const genre = track.genre || 'Ambient';
  const changes = {};
  if (String(track.title || '') !== title) {
    changes.title = buildEnrichmentChange(track, 'title', title);
  }
  if (String(track.artist || '') !== artist) {
    changes.artist = buildEnrichmentChange(track, 'artist', artist);
  }
  if (String(track.album || '') !== album) {
    changes.album = buildEnrichmentChange(track, 'album', album);
  }
  const coverAvailable = !track.cover_url;
  const actions = [];
  if (Object.keys(changes).length > 0) actions.push('tags');
  if (coverAvailable) actions.push('cover');
  if (actions.length === 0) return null;
  const sequence = ++state.enrichment.sequence;
  const candidateId = `ec_search_${track.id}_${sequence}`;
  return {
    id: `ep_search_${track.id}_${sequence}`,
    trackId: track.id,
    state: 'open',
    actions,
    rejectedParts: [],
    reasons: [],
    sourceLabel: coverAvailable
      ? 'MusicBrainz · Cover Art Archive'
      : 'MusicBrainz',
    releaseUrl: `https://musicbrainz.org/release/mock-${track.id}`,
    conflicts: [],
    conflictFields: [],
    changes: Object.keys(changes),
    candidates: [
      {
        id: candidateId,
        tags: { title, artist, album, genre, year },
        duration: track.duration ?? 187,
        versionLabel: null,
        releaseTitle: album,
        releaseYear: year,
        cover: { available: coverAvailable, kind: coverAvailable ? 'release' : null },
        changes,
        conflicts: [],
        conflictFields: [],
        reasons: [],
      },
    ],
  };
}

function seedEnrichmentProposals() {
  const g = state.enrichment;
  g.proposals.clear();
  g.versions.clear();
  g.statusByTrack.clear();
  g.searchJobs.clear();
  g.undo.clear();
  const t1 = byId.get('t1');
  const t2 = byId.get('t2');
  const t3 = byId.get('t3');
  if (t1) {
    const candidate1 = {
      id: 'ec_t1_1',
      tags: {
        title: 'Ночной трамвай (Slowed)',
        artist: 'Vanilla Dream',
        album: 'Ночные волны (Deluxe)',
        year: 2024,
        genre: 'Ambient',
      },
      duration: (t1.duration ?? 180) + 12,
      versionLabel: 'Slowed',
      releaseTitle: 'Ночные волны (Deluxe)',
      releaseYear: 2024,
      cover: { available: true, kind: 'release' },
      changes: {
        title: buildEnrichmentChange(t1, 'title', 'Ночной трамвай (Slowed)'),
        album: buildEnrichmentChange(t1, 'album', 'Ночные волны (Deluxe)'),
        year: buildEnrichmentChange(t1, 'year', 2024),
      },
      conflicts: ['version_mismatch'],
      conflictFields: ['title'],
      reasons: ['Отличается версия трека'],
    };
    const candidate2 = {
      id: 'ec_t1_2',
      tags: {
        title: 'Ночной трамвай',
        artist: 'Vanilla Dream',
        album: 'Ночные волны (Remaster)',
        year: 2026,
        genre: 'Ambient',
      },
      duration: t1.duration ?? 180,
      versionLabel: 'Original',
      releaseTitle: 'Ночные волны',
      releaseYear: 2020,
      cover: { available: true, kind: 'release' },
      changes: {
        album: buildEnrichmentChange(t1, 'album', 'Ночные волны (Remaster)'),
      },
      conflicts: ['multiple_editions'],
      conflictFields: ['cover', 'album'],
      reasons: ['Несколько изданий'],
    };
    const candidate3 = {
      id: 'ec_t1_3',
      tags: {
        title: 'Ночной трамвай (Live)',
        artist: 'Vanilla Dream',
        album: 'Концерт',
        year: 2025,
        genre: 'Ambient',
      },
      duration: (t1.duration ?? 180) + 40,
      versionLabel: 'Live',
      releaseTitle: 'Live',
      releaseYear: 2025,
      cover: { available: false, kind: null },
      changes: {
        title: buildEnrichmentChange(t1, 'title', 'Ночной трамвай (Live)'),
        album: buildEnrichmentChange(t1, 'album', 'Концерт'),
        year: buildEnrichmentChange(t1, 'year', 2025),
      },
      conflicts: ['duration_mismatch'],
      conflictFields: [],
      reasons: ['Отличается длительность'],
    };
    g.proposals.set('t1', {
      id: 'ep_t1',
      trackId: 't1',
      state: 'open',
      actions: ['tags', 'cover'],
      rejectedParts: [],
      reasons: ['Отличается версия трека', 'Несколько изданий'],
      sourceLabel: 'MusicBrainz · Cover Art Archive',
      releaseUrl: 'https://musicbrainz.org/release/mock-release-t1',
      conflicts: ['version_mismatch', 'multiple_editions'],
      conflictFields: ['title', 'cover', 'album'],
      changes: ['title', 'album', 'year'],
      candidates: [candidate1, candidate2, candidate3],
    });
    g.statusByTrack.set('t1', 'proposal');
  }
  if (t2) {
    const candidate = {
      id: 'ec_t2_1',
      tags: {
        title: t2.title,
        artist: t2.artist,
        album: t2.album,
        year: 2024,
        genre: t2.genre,
      },
      duration: t2.duration,
      versionLabel: 'Single',
      releaseTitle: 'Тихий сигнал — Single',
      releaseYear: 2024,
      cover: { available: true, kind: 'release' },
      changes: {},
      conflicts: [],
      conflictFields: [],
      reasons: [],
    };
    g.proposals.set('t2', {
      id: 'ep_t2',
      trackId: 't2',
      state: 'open',
      actions: ['cover'],
      rejectedParts: [],
      reasons: [],
      sourceLabel: 'Cover Art Archive',
      releaseUrl: null,
      conflicts: [],
      conflictFields: [],
      changes: [],
      candidates: [candidate],
    });
    g.statusByTrack.set('t2', 'proposal');
  }
  if (t3) {
    t3.artist = null;
    t3.album = null;
    t3.cover_url = null;
    t3.cover_kind = 'none';
    const candidate = {
      id: 'ec_t3_1',
      tags: {
        title: 'Полночь на кухне (версия)',
        artist: 'Полночь',
        album: 'Кухня',
        year: t3.year ?? 2026,
        genre: t3.genre,
      },
      duration: t3.duration,
      versionLabel: null,
      releaseTitle: 'Кухня',
      releaseYear: 2024,
      cover: { available: false, kind: null },
      changes: {
        title: buildEnrichmentChange(t3, 'title', 'Полночь на кухне (версия)'),
        artist: buildEnrichmentChange(t3, 'artist', 'Полночь', true),
        album: buildEnrichmentChange(t3, 'album', 'Кухня', true),
      },
      conflicts: [],
      conflictFields: [],
      reasons: [],
    };
    g.proposals.set('t3', {
      id: 'ep_t3',
      trackId: 't3',
      state: 'open',
      actions: ['tags'],
      rejectedParts: [],
      reasons: ['Отличается исполнитель'],
      sourceLabel: 'MusicBrainz',
      releaseUrl: 'https://musicbrainz.org/release/mock-release-t3',
      conflicts: [],
      conflictFields: [],
      changes: ['title', 'artist', 'album'],
      candidates: [candidate],
    });
    g.statusByTrack.set('t3', 'proposal');
  }
}

function trackEnrichmentGetPayload(track) {
  const g = state.enrichment;
  advanceEnrichmentSearch(track.id);
  const missing = enrichmentMissingForTrack(track);
  const proposal = serializeEnrichmentProposal(g.proposals.get(track.id));
  const job = g.searchJobs.get(track.id);
  let status = g.statusByTrack.get(track.id) || 'idle';
  if (job) status = 'processing';
  else if (proposal) status = 'proposal';
  const globalView = enrichmentViewForGlobal();
  const stationView = stationEnrichmentView(state.station);
  const complete = missing.length === 0 && !proposal;
  return {
    track: trackWithCounts(track),
    proposal,
    version: enrichmentVersion(track.id),
    config_epoch: stationView.config_epoch,
    enrichment: {
      version: enrichmentVersion(track.id),
      complete,
      missing,
      protected: [],
      actionable: missing,
      damaged_cover: false,
      status,
      can_search: !complete && globalView.auto_enabled,
      search_available: !complete && globalView.auto_enabled,
      can_undo: g.undo.has(track.id),
      audio_available: stationView.audio_available,
      config_epoch: stationView.config_epoch,
      last_search_at: null,
      key_status: stationView.key_status,
      config: {
        auto_enabled: stationView.auto_enabled,
        audio_recognition_enabled: stationView.audio_recognition_enabled,
        audio_available: stationView.audio_available,
        inheritance_effective: stationView.inheritance_effective,
        inheritance_confirmed: stationView.inheritance_confirmed,
        global_user_key_configured: stationView.global_user_key_configured,
        own_key_configured: stationView.own_key_configured,
        app_key_configured: stationView.app_key_configured,
        key_source: stationView.key_source,
      },
    },
  };
}

function candidateCoverSvg(seed) {
  const hue = Array.from(String(seed)).reduce((sum, ch) => sum + ch.charCodeAt(0), 0) % 360;
  return `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 600 600">
<defs><linearGradient id="g" x1="0" y1="0" x2="1" y2="1"><stop offset="0" stop-color="hsl(${hue} 35% 30%)"/><stop offset="1" stop-color="#141019"/></linearGradient></defs>
<rect width="600" height="600" fill="url(#g)"/>
<g stroke="#d6c2ff" stroke-width="4" stroke-linecap="round" opacity="0.8">
<circle cx="300" cy="300" r="120" fill="none"/><path d="M210 310h180"/><path d="M235 350h130"/>
</g></svg>`;
}

function playlistPayload(id) {
  if (id === 'library') {
    const list = activeTracks();
    return {
      id: 'library',
      name: 'Вся медиатека',
      description: 'Все треки медиатеки. Обновляется автоматически.',
      system: true,
      shuffle: state.systemSettings.shuffle,
      repeat_mode: state.systemSettings.repeat_mode,
      repeat_governed_by: state.rotationRepeat
        ? 'rotation'
        : state.programPlaylistId === 'library'
          ? 'playlist'
          : null,
      cover_url: `${COVER}?v=1764000000`,
      cover_kind: 'auto',
      track_count: list.length,
      duration: list.reduce((sum, track) => sum + track.duration, 0),
      created_at: '2026-11-01T00:00:00+00:00',
      updated_at: '2026-11-25T04:00:00+00:00',
      pending_delete_count: tracks.filter((track) => track.pending_delete).length,
    };
  }
  const playlist = state.playlists[id];
  const list = playlistTracks(id);
  return {
    id,
    name: playlist.name,
    description: playlist.description,
    system: false,
    shuffle: playlist.shuffle,
    repeat_mode: playlist.repeat_mode,
    cover_url: playlist.cover_url,
    cover_kind: playlist.cover_kind,
    track_count: list.length,
    duration: list.reduce((sum, track) => sum + track.duration, 0),
    repeat_governed_by:
      state.rotationRepeat || playlist.repeat_governed_by === 'rotation'
        ? 'rotation'
        : state.programPlaylistId === id
          ? 'playlist'
          : null,
    created_at: '2026-11-01T00:00:00+00:00',
    updated_at: playlist.updated_at,
    pending_delete_count: 0,
  };
}

function detailPayload(id) {
  const list = playlistTracks(id).map(trackWithCounts);
  return {
    playlist: {
      ...playlistPayload(id),
      tracks: list,
      tracks_total: list.length,
    },
  };
}

function currentPlaylistPayload(id) {
  if (id === 'library') return playlistPayload('library');
  return state.playlists[id] ? playlistPayload(id) : null;
}

function playlistRecord(id) {
  if (id === 'library') {
    return {
      id: 'library',
      name: 'Вся медиатека',
      shuffle: state.systemSettings.shuffle,
      repeat_mode: state.systemSettings.repeat_mode,
    };
  }
  return state.playlists[id] ?? null;
}

function programPlaylist() {
  return playlistRecord(state.programPlaylistId);
}

function effectivePlaylist() {
  return playlistRecord(state.effectivePlaylistId);
}

function effectiveSourcePayload() {
  if (state.overrideInfo) {
    return {
      kind: 'override',
      playlist_id: state.overrideInfo.playlist_id,
      name: state.overrideInfo.name,
      reason: 'override',
    };
  }
  if (state.mode === 'auto') {
    return {
      kind: 'rotation',
      playlist_id: state.programPlaylistId,
      name: 'Ротация',
      reason: 'rotation',
    };
  }
  const playlist = effectivePlaylist();
  if (!playlist) return { kind: 'none', playlist_id: null, name: null, reason: null };
  const isLibrary = playlist.id === 'library';
  return {
    kind: isLibrary ? 'library' : 'playlist',
    playlist_id: playlist.id,
    name: playlist.name,
    reason: isLibrary ? 'system_playlist' : 'selected_playlist',
  };
}

function manualSourcePayload() {
  return {
    kind: 'manual',
    label: 'Ручная вставка',
    playlist_id: null,
    name: 'Ручная вставка',
    reason: 'manual',
  };
}

function repeatGovernedBy() {
  if (state.rotationRepeat) return 'rotation';
  const playlist = programPlaylist();
  if (!playlist) return null;
  if (playlist.repeat_governed_by === 'rotation') return 'rotation';
  return 'playlist';
}

function overridePayload() {
  if (!state.overrideInfo) return null;
  return {
    id: state.overrideInfo.id ?? 'ov-1',
    kind: 'playlist',
    playlist_id: state.overrideInfo.playlist_id,
    playlist_name: state.overrideInfo.name,
    scope: state.overrideInfo.scope ?? 'until_schedule_change',
    expires_at: state.overrideInfo.until,
    active: true,
    created_at: state.overrideInfo.requested_at,
    note: state.overrideInfo.note ?? null,
  };
}

function mockOperationId(requested) {
  const text = typeof requested === 'string' ? requested.trim() : '';
  if (text) return text;
  state.operationSeq += 1;
  return `op_mock_${state.operationSeq}`;
}

function mockOperationPayload(op) {
  if (!op) return null;
  const error = op.error
    ? {
        code: op.error.code || 'engine_error',
        message: op.error.message || 'Не удалось выполнить операцию эфира.',
        retryable: op.error.retryable !== false,
        error_id: op.error.error_id ?? null,
        correlation_id: op.error.correlation_id ?? null,
      }
    : null;
  return {
    operation_id: op.operation_id,
    kind: op.kind || 'start',
    phase: op.phase || 'accepted',
    desired: op.desired ?? null,
    playlist_id: op.playlist_id ?? null,
    playlist_mode: op.playlist_mode ?? null,
    restart: Boolean(op.restart),
    started_from_stopped: Boolean(op.started_from_stopped),
    accepted_revision: op.accepted_revision ?? state.revision,
    required_applied_revision: op.required_applied_revision ?? state.revision,
    result_revision: op.result_revision ?? null,
    outcome: op.outcome ?? null,
    created_at: op.created_at || nowIso(),
    updated_at: op.updated_at || nowIso(),
    completed_at: op.completed_at || null,
    error: op.phase === 'confirmed' || op.phase === 'failed' ? error : null,
    superseded_by: op.superseded_by ?? null,
  };
}

const TRANSIENT_OPERATION_PHASES = ['accepted', 'executing', 'preparing_queue', 'recovering', 'unknown'];
const TERMINAL_TECHNICAL_REASONS = new Set(['engine_sync_failed', 'engine_unavailable', 'playback_stalled']);

// Совпадает с backend playback_operations.present_status: активная операция
// не должна представляться терминальной ошибкой; unknown/recovering при
// starting/error дают starting/recovering, остальные транзитные фазы с
// терминальной ошибкой — starting/engine_starting.
function presentedStationStatus(status, reason, desired) {
  if (desired !== 'playing') return { status, reason };
  const active = state.activeOperation;
  if (!active || !TRANSIENT_OPERATION_PHASES.includes(active.phase)) {
    return { status, reason };
  }
  if (
    (active.phase === 'recovering' || active.phase === 'unknown') &&
    (status === 'starting' || status === 'error')
  ) {
    return { status: 'starting', reason: 'recovering' };
  }
  if (status === 'error' && TERMINAL_TECHNICAL_REASONS.has(reason)) {
    return { status: 'starting', reason: 'engine_starting' };
  }
  return { status, reason };
}

function mockOperationFields() {
  const active = state.activeOperation && ['accepted', 'executing', 'preparing_queue', 'recovering', 'unknown'].includes(state.activeOperation.phase)
    ? mockOperationPayload(state.activeOperation)
    : null;
  const last = state.lastOperation ? mockOperationPayload(state.lastOperation) : null;
  const chosen = active || last;
  const sync = {
    pending: Boolean(active && active.phase !== 'unknown') || Boolean(active && active.phase === 'unknown'),
    reason: active ? (active.phase === 'unknown' ? 'unknown' : active.phase) : last?.phase === 'failed' ? 'engine_sync_failed' : null,
    since: active?.updated_at ?? null,
    attempts: 0,
    next_retry: null,
    synced: active ? active.phase === 'confirmed' : last ? last.phase === 'confirmed' : null,
  };
  return {
    operation_id: chosen?.operation_id ?? null,
    phase: chosen?.phase ?? null,
    active_operation: active,
    last_operation: last,
    sync,
  };
}

function startMockOperation(kind, options = {}) {
  const operation = {
    operation_id: mockOperationId(options.operation_id),
    kind,
    phase: options.phase || 'preparing_queue',
    desired: options.desired ?? state.desired,
    playlist_id: options.playlist_id ?? null,
    playlist_mode: options.playlist_mode ?? null,
    restart: Boolean(options.restart),
    started_from_stopped: Boolean(options.started_from_stopped),
    accepted_revision: state.revision,
    required_applied_revision: state.revision,
    created_at: nowIso(),
    updated_at: nowIso(),
  };
  if (state.activeOperation && state.activeOperation.phase !== 'confirmed' && state.activeOperation.phase !== 'failed') {
    state.activeOperation.superseded_by = operation.operation_id;
    state.lastOperation = { ...state.activeOperation };
  }
  state.activeOperation = operation;
  state.lastOperation = operation;
  return operation;
}

function settleMockOperation(phase, outcome = null, error = null, operationId = null) {
  const target = operationId
    ? (state.activeOperation?.operation_id === operationId ? state.activeOperation : null)
    : state.activeOperation;
  if (!target) return null;
  target.phase = phase;
  target.outcome = outcome;
  target.error = error;
  target.updated_at = nowIso();
  target.completed_at = phase === 'confirmed' || phase === 'failed' ? nowIso() : null;
  if (target.phase === 'confirmed' || target.phase === 'failed') {
    state.lastOperation = { ...target };
    state.activeOperation = null;
  } else {
    state.lastOperation = { ...target };
  }
  return target;
}

function confirmActiveMockOperation(outcome = 'on_air') {
  const active = state.activeOperation;
  if (!active) return;
  if (active.kind === 'stop') return;
  if (['accepted', 'executing', 'preparing_queue', 'recovering'].includes(active.phase)) {
    settleMockOperation('confirmed', outcome, null, active.operation_id);
  }
}

function stationRuntimePayload(req) {
  const stoppedHeader = req.headers['x-mock-stopped'] === '1';
  const desired = stoppedHeader ? 'stopped' : state.desired;
  const service = state.stationServiceStatus;
  const maintenance = Boolean(service.maintenance || state.platformServicesGlobalMaintenance);
  const playing = !maintenance && desired === 'playing';
  const rawStatus = maintenance ? 'off' : playing ? state.status : 'off';
  const rawReason = maintenance ? 'maintenance' : playing ? state.reason : 'stopped_by_owner';
  const { status, reason } = maintenance
    ? { status: rawStatus, reason: rawReason }
    : presentedStationStatus(rawStatus, rawReason, desired);
  return {
    state: status,
    status,
    label: status === 'on_air' ? 'В эфире' : status,
    reason,
    desired,
    unit_active: playing,
    unit_state: playing ? 'active' : 'inactive',
    mount_present: playing,
    stats_available: true,
    listeners: 3,
    bitrate: state.settings.bitrate,
    has_current: playing && Boolean(state.currentTrackId),
    current_duration: 240,
    source_has_tracks: state.sourceHasTracks !== false,
    future_count: state.queue.length,
    audio_reality: state.audioReality === false ? '0' : '1',
    recovery_pending: Boolean(state.recoveryPending),
    recovery_blocked: Boolean(state.recoveryBlocked),
    maintenance,
    maintenance_state: maintenance ? 'maintenance' : 'normal',
    maintenance_since: service.maintenance_since ?? null,
    maintenance_reason: service.maintenance_reason ?? null,
    since: null,
    last_start: state.settings.engine_last_start,
    last_error: state.settings.engine_last_error || null,
    last_error_id: state.lastErrorId || null,
    last_error_correlation_id: state.lastErrorCorrelationId || null,
    queue: queueResult(),
    state_revision: state.revision,
    applied_revision: state.appliedRevision,
    server_time: nowIso(),
    ...mockOperationFields(),
  };
}

function stationStatePayload() {
  const service = state.stationServiceStatus;
  const maintenance = Boolean(service.maintenance || state.platformServicesGlobalMaintenance);
  const desired = state.desired === 'playing' ? 'playing' : 'stopped';
  const rawStatus = maintenance ? 'off' : desired === 'playing' ? state.status : 'off';
  const rawReason = maintenance
    ? 'maintenance'
    : desired === 'playing'
      ? state.reason
      : 'stopped_by_owner';
  const presented = maintenance
    ? { status: rawStatus, reason: rawReason }
    : presentedStationStatus(rawStatus, rawReason, desired);
  return {
    mode: state.mode,
    selected_playlist_id: state.selectedPlaylistId,
    program_playlist_id: state.programPlaylistId,
    effective_source: effectiveSourcePayload(),
    pending_source: state.pendingSource,
    override: overridePayload(),
    desired,
    status: presented.status,
    reason: presented.reason,
    repeat_governed_by: repeatGovernedBy(),
    engine_instance: 'mock-engine-1',
    state_revision: state.revision,
    applied_revision: state.appliedRevision,
    server_time: nowIso(),
    notice: state.notice ?? null,
    diagnostic_reason: null,
    maintenance,
    maintenance_state: maintenance ? 'maintenance' : 'normal',
    maintenance_since: service.maintenance_since ?? null,
    maintenance_reason: service.maintenance_reason ?? null,
    ...mockOperationFields(),
  };
}

function nowPlaying(req) {
  const base = baseForRequest(req);
  const stoppedHeader = req.headers['x-mock-stopped'] === '1';
  const desired = stoppedHeader ? 'stopped' : state.desired;
  const service = state.stationServiceStatus;
  const maintenance = Boolean(service.maintenance || state.platformServicesGlobalMaintenance);
  const playing = !maintenance && desired === 'playing';
  const current = playing ? byId.get(state.currentTrackId) ?? byId.get('t1') : null;
  const status = maintenance
    ? 'off'
    : stoppedHeader
      ? 'off'
      : playing
        ? state.status === 'on_air'
          ? 'on_air'
          : state.status
        : 'off';
  const reason = maintenance
    ? 'maintenance'
    : stoppedHeader
      ? 'stopped_by_owner'
      : playing
        ? state.reason
        : 'stopped_by_owner';
  const presented = presentedStationStatus(status, reason, desired);
  const effective = effectiveSourcePayload();
  const nextTrack = state.queue[0] ? byId.get(state.queue[0].trackId) : null;
  return {
    station: {
      name: state.settings.station_name,
      public_origins: currentDemoOrigins(),
      description: state.settings.station_description,
      status: presented.status,
      status_label: maintenance
        ? 'Обслуживание'
        : presented.status === 'on_air'
          ? 'В эфире'
          : presented.status === 'off'
            ? 'Остановлено'
            : presented.status,
      reason: presented.reason,
      desired,
      stream_url: `${base}/radio.mp3`,
      m3u_url: `${base}/radio.m3u`,
      pls_url: `${base}/radio.pls`,
      base_url: base,
      bitrate: state.settings.bitrate,
      mode: state.mode,
      program_playlist_id: state.programPlaylistId,
      effective_source: effective,
      pending_source: state.pendingSource,
      override: overridePayload(),
      repeat_governed_by: repeatGovernedBy(),
      state_revision: state.revision,
      notice: state.notice ?? null,
      diagnostic_reason: null,
      maintenance,
      maintenance_state: maintenance ? 'maintenance' : 'normal',
      maintenance_since: service.maintenance_since ?? null,
      maintenance_reason: service.maintenance_reason ?? null,
    },
    track: current
      ? (() => {
          const frozen =
            state.frozenPlayback &&
            state.frozenPlayback.trackId === current.id &&
            state.frozenPlayback.startedAt === state.startedAt
              ? state.frozenPlayback.duration
              : null;
          const duration = frozen ?? current.duration;
          return {
            id: current.id,
            title: current.title,
            artist: current.artist,
            album: current.album,
            genre: current.genre,
            year: current.year,
            cover_url: versionedCover(current),
            duration,
            started_at: state.startedAt,
            elapsed: 96,
            progress: duration ? 96 / duration : null,
          };
        })()
      : null,
    source: playing
      ? state.currentSource ?? effective
      : { kind: 'none', label: 'Тишина', playlist_id: null, name: null },
    listeners: { available: true, count: 3 },
    next_track: playing && nextTrack
      ? { id: nextTrack.id, title: nextTrack.title, artist: nextTrack.artist, duration: nextTrack.duration }
      : null,
    next_schedule_change: { at: nowIso(2 * 3600 * 1000), rule_name: 'Ночной эфир' },
    stats_available: true,
    queue_revision: state.queueRevision,
    history_revision: state.historyRevision,
  };
}

function historyPayload() {
  const current = byId.get(state.currentTrackId) ?? byId.get('t1');
  const previous = byId.get('t3');
  return {
    items: [
      {
        id: `current-${state.historyRevision}`,
        track_id: current.id,
        title: current.title,
        artist: current.artist,
        album: current.album,
        cover_url: versionedCover(current),
        started_at: state.startedAt,
        ended_at: null,
        source_kind: 'library',
        source_ref: 'library',
      },
      {
        id: 'previous-1',
        track_id: previous.id,
        title: previous.title,
        artist: previous.artist,
        album: previous.album,
        cover_url: versionedCover(previous),
        started_at: '2026-11-26T03:00:00Z',
        ended_at: '2026-11-26T03:03:00Z',
        source_kind: 'library',
        source_ref: 'library',
      },
    ],
  };
}

function publicQueuePayload(slug) {
  const station = findStation(slug);
  if (!station) return null;
  const primary = isPrimaryStation(station);
  const desired = primary ? state.desired : (station.desired || 'stopped');
  const stopped = desired !== 'playing';
  const items = [];
  if (!stopped && primary) {
    for (const item of state.queue || []) {
      const track = byId.get(item.trackId);
      if (!track) continue;
      items.push({
        position: items.length,
        title: track.title,
        artist: track.artist ?? null,
        duration: track.duration ?? null,
        cover_url: versionedCover(track),
      });
    }
  }
  return {
    queue_revision: primary ? state.queueRevision : 1,
    server_time: nowIso(),
    stopped,
    items,
  };
}

function servicesPayload() {
  const lastError = state.settings.engine_last_error || null;
  const lastErrorId = state.lastErrorId || null;
  const lastErrorCorrelationId = state.lastErrorCorrelationId || null;
  const liquidsoapState = state.liquidsoapServiceState || 'active';
  const serviceLabels = {
    active: 'Работает',
    inactive: 'Остановлена',
    failed: 'Ошибка',
    starting: 'Запускается',
    unknown: 'Неизвестно',
  };
  const liquidsoapStateLabel =
    state.liquidsoapServiceStateLabel || serviceLabels[liquidsoapState] || 'Неизвестно';
  return {
    services: [
      {
        id: 'api',
        unit: 'vanilla-dream-radio-api.service',
        label: 'Backend',
        state: 'active',
        state_label: 'Работает',
        detail: 'Сервис отвечает',
        last_start: '2026-11-25T00:00:00+00:00',
        last_error: null,
        last_error_id: null,
        last_error_correlation_id: null,
      },
      {
        id: 'liquidsoap',
        unit: 'vanilla-dream-radio-liquidsoap.service',
        label: 'Liquidsoap',
        state: liquidsoapState,
        state_label: liquidsoapStateLabel,
        detail: 'systemctl is-active',
        last_start: liquidsoapState === 'active' ? '2026-11-25T00:00:00+00:00' : null,
        last_error: lastError,
        last_error_id: lastErrorId,
        last_error_correlation_id: lastErrorCorrelationId,
      },
      {
        id: 'icecast',
        unit: 'vanilla-dream-radio-icecast.service',
        label: 'Icecast',
        state: 'inactive',
        state_label: 'Остановлена',
        detail: 'systemctl is-active',
        last_start: null,
        last_error: null,
        last_error_id: null,
        last_error_correlation_id: null,
      },
    ],
    last_start: '2026-11-25T00:00:00+00:00',
    last_error: lastError,
    last_error_id: lastErrorId,
    last_error_correlation_id: lastErrorCorrelationId,
  };
}

function storagePayload() {
  const active = activeTracks();
  return {
    tracks: active.length,
    bytes: tracksBytes(active),
    cover_bytes: 120000,
    db_bytes: 65536,
    free_bytes: stateMedia.disk.freeBytes,
    total_bytes: stateMedia.disk.totalBytes,
    limit_gb: 0,
  };
}

function deriveMockKeyStatus(state, configured, lastSuccessAt, lastError) {
  if (!configured) return 'not_configured';
  if (state === 'auth_error' || lastError === 'auth' || lastError === 'invalid_request') {
    return 'key_rejected';
  }
  if (state === 'connected') return 'connected';
  if (state === 'unknown' || state === 'not_configured') return 'unknown';
  return lastSuccessAt ? 'connected' : 'unknown';
}

function deriveMockAvailability(state, configured, quota, lastSuccessAt) {
  if (!configured) return 'not_configured';
  if (quota && Number(quota.limit) > 0 && Number(quota.remaining) <= 0) {
    return 'quota_exhausted';
  }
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
    case 'unknown':
    default:
      return 'unknown';
  }
}

function visibleAnuSource(quota) {
  const base = { ...stateRandomness.sources.anu };
  const configured = Boolean(base.configured);
  let state = configured ? base.state : 'not_configured';
  if (quota && Number(quota.limit) > 0 && Number(quota.remaining) <= 0) {
    state = 'quota_exhausted';
  }
  const availability =
    stateRandomness.availabilityOverride ??
    deriveMockAvailability(state, configured, quota, base.last_success_at);
  const keyStatus =
    stateRandomness.keyStatusOverride ??
    deriveMockKeyStatus(state, configured, base.last_success_at, base.last_error);
  return {
    ...base,
    configured,
    state,
    availability,
    key_status: keyStatus,
  };
}

function visibleLfdrSource() {
  const source = { ...stateRandomness.sources.lfdr };
  if (!source.availability) {
    source.availability =
      source.state === 'connected'
        ? 'active_connected'
        : source.configured
          ? 'unknown'
          : 'not_configured';
  }
  return source;
}

function randomnessPayload() {
  // Сохранённый ключ (stateRandomness.secret) намеренно отсутствует в ответе.
  const quota = stateRandomness.quota ? finalizeMockQuota(stateRandomness.quota) : null;
  const anu = visibleAnuSource(quota);
  const lfdr = visibleLfdrSource();
  const lastUsed = { ...stateRandomness.last_used };
  const lastSource = lastUsed.source ?? null;
  const lastLabel = lastSource ? MOCK_ANU_LABELS[lastSource] ?? null : null;
  return {
    sources: {
      anu,
      lfdr,
      local: { ...stateRandomness.sources.local },
    },
    key_status: anu.key_status,
    state: anu.state,
    availability: anu.availability,
    source_availability: anu.availability,
    last_used: lastUsed,
    last_used_source: lastSource,
    last_used_source_label: lastLabel,
    last_error: { ...stateRandomness.last_error },
    active_source: stateRandomness.active_source,
    quota,
  };
}

function randomnessKeyOutcome(key) {
  if (key === 'bad-key') return { ok: false, category: 'auth', state: 'auth_error' };
  if (key === 'quota-key') return { ok: false, category: 'quota', state: 'quota_exhausted' };
  if (key === 'unavailable-key') {
    return { ok: false, category: 'network', state: 'temporarily_unavailable' };
  }
  if (key === 'error-key') return { ok: false, category: 'server', state: 'temporarily_unavailable' };
  return { ok: true, category: null, state: 'connected' };
}

function randomnessRetryable(category) {
  return ['network', 'timeout', 'server', 'tls', 'rate_limited', 'quota', 'quota_exhausted'].includes(category);
}

function setRandomnessFailure(outcome) {
  stateRandomness.availabilityOverride = null;
  stateRandomness.keyStatusOverride = null;
  stateRandomness.sources.anu.last_error = outcome.category;
  stateRandomness.sources.anu.last_error_at = nowIso();
  stateRandomness.sources.anu.state = outcome.state;
  stateRandomness.last_error = {
    source: 'anu',
    category: outcome.category,
    at: stateRandomness.sources.anu.last_error_at,
  };
}

function setRandomnessSuccess() {
  stateRandomness.availabilityOverride = null;
  stateRandomness.keyStatusOverride = null;
  stateRandomness.sources.anu.state = 'connected';
  stateRandomness.sources.anu.last_error = null;
  stateRandomness.sources.anu.last_error_at = null;
  stateRandomness.sources.anu.last_success_at = nowIso();
  stateRandomness.last_error = { source: null, category: null, at: null };
}

async function randomnessDelay() {
  if (stateRandomness.delayMs > 0) {
    await new Promise((resolve) => setTimeout(resolve, stateRandomness.delayMs));
  }
}

function randomnessRequest(method, route, hasKey) {
  stateRandomness.requests.push({ method, path: route, has_key: hasKey });
}

function linksPayload() {
  const slug = state.station.slug;
  return {
    origins: currentDemoOrigins().map(({ origin, ...entry }) => ({
      ...entry, origin, urls: { stream: `${origin}/${slug}/radio.mp3`, m3u: `${origin}/${slug}/radio.m3u`,
        pls: `${origin}/${slug}/radio.pls`, player: `${origin}/${slug}/`, metadata: `${origin}/api/public/stations/${slug}/now-playing` },
    })),
    links: [
      {
        key: 'mp3',
        label: 'Прямой MP3',
        url: `${BASE}/${slug}/radio.mp3`,
        description: 'Прямая ссылка на аудиопоток для интернет-радиоплееров и совместимых приложений.',
        primary: true,
      },
      { key: 'player', label: 'Веб-плеер', url: `${BASE}/${slug}/`, description: 'Публичная страница станции.' },
      { key: 'm3u', label: 'M3U-плейлист', url: `${BASE}/${slug}/radio.m3u`, description: 'Для VLC и мобильных плееров.' },
      { key: 'pls', label: 'PLS-плейлист', url: `${BASE}/${slug}/radio.pls`, description: 'Формат PLS.' },
      {
        key: 'metadata',
        label: 'Метаданные эфира',
        url: `${BASE}/api/public/stations/${slug}/now-playing`,
        description: 'JSON с текущим треком.',
      },
    ],
  };
}

function currentRepeatMode() {
  const playlist = programPlaylist();
  return playlist?.repeat_mode ?? 'none';
}

function remainderPayload(offset = 0, limit = 50) {
  const ids = state.remainderIds || [];
  const start = Math.max(0, Number(offset) || 0);
  const size = Math.max(0, Number(limit) || 0);
  const page = ids.slice(start, start + size);
  return {
    source_key: state.programPlaylistId ? `playlist:${state.programPlaylistId}` : null,
    cycle: 1,
    repeat_one: currentRepeatMode() === 'one',
    total: ids.length,
    offset: start,
    limit: size,
    items: page
      .map((trackId) => ({ track_id: trackId, track: remainderTrack(trackId) }))
      .filter((entry) => entry.track)
      .map((entry) => ({ track_id: entry.track_id, track: withVersionedCover(entry.track) })),
  };
}

// Remainder-only synthetic tracks let tests exercise >200 rows without
// inflating the mock library, which other specs assert on.
function remainderTrack(trackId) {
  const existing = byId.get(trackId);
  if (existing) return existing;
  return {
    id: trackId,
    title: `Остаток ${trackId}`,
    artist: 'Тестовый проход',
    album: 'Остаток',
    genre: 'Ambient',
    year: 2026,
    duration: 180,
    bitrate: 320,
    size: 1000000,
    ext: 'mp3',
    cover_url: null,
    cover_kind: 'none',
    is_duplicate: false,
    duplicate_kind: null,
    duplicate_of: null,
    can_revert_cover: false,
    source_filename: `${trackId}.mp3`,
    play_count: 0,
    pending_delete: false,
    created_at: nowIso(),
    updated_at: nowIso(),
    stream_url: `/api/admin/tracks/${trackId}/stream`,
  };
}

function queuePayload() {
  return {
    current: {
      id: 'pos-current',
      position_id: 'pos-current',
      position: -1,
      track: withVersionedCover(byId.get(state.currentTrackId) ?? byId.get('t1')),
      source: effectiveSourcePayload(),
      started_at: state.startedAt,
      elapsed: 96,
    },
    items: state.queue.map((item, index) => ({
      id: item.id,
      position_id: item.id,
      position: index,
      track: withVersionedCover(byId.get(item.trackId)),
      source: item.manual
        ? { kind: 'manual', label: 'Ручная вставка', name: 'Ручная вставка' }
        : effectiveSourcePayload(),
      prepared: Boolean(item.prepared),
      manual: Boolean(item.manual),
      estimated_start: nowIso(96000 + index * 200000),
    })),
    depth: 6,
    state_revision: state.revision,
    remainder: remainderPayload(0, 50),
  };
}

function queueResult(extra = {}) {
  return {
    ...queuePayload(),
    engine_synced: true,
    applied_revision: state.appliedRevision,
    ...extra,
  };
}

function json(res, code, body) {
  res.writeHead(code, {
    'Content-Type': 'application/json; charset=utf-8',
    'Cache-Control': 'no-store',
  });
  res.end(JSON.stringify(body));
}

function readBody(req) {
  return new Promise((resolve) => {
    let raw = '';
    req.on('data', (chunk) => {
      raw += chunk;
    });
    req.on('end', () => {
      try {
        resolve(JSON.parse(raw || '{}'));
      } catch {
        resolve({});
      }
    });
  });
}

function isAuth(req) {
  return (
    String(req.headers.cookie || '').includes('mock_session=1') &&
    !state.mockUser.blocked_at &&
    !state.mockUser.deleted_at
  );
}


const LOGO_ICONS = ['Orbit','Waves','AudioLines','MoonStar','Atom','Hexagon','Infinity','Zap','Mountain','Sparkles','Disc3','Flame','Radio','RadioTower','Music2','Music3','Headphones','Signal','Satellite','Star','Sun','Moon','Cloud','Wind','Droplets','Leaf','Trees','Flower2','Snowflake','Compass','Globe2','Aperture','Box','Diamond','Layers','Radar','Shell','Shuffle','Binary','Cpu','Gauge','Telescope','Feather','Heart','Crown','Gem'];
const LOGO_COLORS = ['#B9A5E8','#9BB8F5','#8ED6E8','#7AD9C2','#F0A6C8','#F3C57A','#93D18D','#D7A8F0','#E8A59A','#A8C7E8'];

function allStations() {
  return [state.station, ...(state.extraStations || [])].filter(
    (station) =>
      !(state.deletedStationIds || []).includes(station.id) &&
      !(state.deletingStations && state.deletingStations.has(station.id)),
  );
}

function accessibleStations() {
  const user = state.mockUser;
  if (!user || user.role === 'owner' || !Array.isArray(user.station_slugs)) {
    return allStations();
  }
  const allowed = new Set(user.station_slugs);
  return allStations().filter((station) => allowed.has(station.slug));
}

function findStation(slug) {
  return allStations().find((station) => station.slug === slug) || null;
}

/**
 * Поиск станции для owner-операций удаления: видимая станция либо tombstone
 * (`deleting=1`, уже скрытый из списка/обычных endpoints). Полностью удалённая
 * станция не находится.
 */
function findStationForDeletion(slug) {
  const visible = allStations().find((station) => station.slug === slug);
  if (visible) return visible;
  return (
    [state.station, ...(state.extraStations || [])].find(
      (station) =>
        station.slug === slug &&
        !(state.deletedStationIds || []).includes(station.id) &&
        Boolean(state.deletingStations && state.deletingStations.has(station.id)),
    ) || null
  );
}

function findStationById(id) {
  return allStations().find((station) => station.id === id) || null;
}

function markStationDeleting(station) {
  station.revision = (Number(station.revision) || 1) + 1;
  const existing = state.deletingStations.get(station.id) || {};
  state.deletingStations.set(station.id, {
    slug: station.slug,
    startedAt: existing.startedAt || nowIso(),
    errorId: null,
    errorCode: null,
    stage: null,
  });
}

function markStationDeletionFailed(station, info = {}) {
  // Backend фиксирует неуспешную очистку tombstone (deleting=1), увеличивает
  // revision и сохраняет error_id; станция остаётся скрытой из обычных списков.
  station.revision = (Number(station.revision) || 1) + 1;
  const existing = state.deletingStations.get(station.id) || {
    slug: station.slug,
    startedAt: nowIso(),
  };
  state.deletingStations.set(station.id, {
    ...existing,
    slug: station.slug,
    errorId: info.errorId ?? null,
    errorCode: info.code ?? null,
    stage: info.stage ?? null,
  });
}

function completeStationDeletion(station) {
  if (!(state.deletedStationIds || []).includes(station.id)) {
    state.deletedStationIds.push(station.id);
  }
  state.deletingStations.delete(station.id);
  state.extraStations = (state.extraStations || []).filter((item) => item.id !== station.id);
}

function waitForRequestAbort(req, res) {
  return new Promise((resolve) => {
    let settled = false;
    const done = () => {
      if (settled) return;
      settled = true;
      clearTimeout(safety);
      req.off('aborted', done);
      res.off('close', done);
      resolve();
    };
    const safety = setTimeout(done, 300_000);
    if (typeof safety.unref === 'function') safety.unref();
    req.on('aborted', done);
    res.on('close', done);
  });
}

function waitDelay(ms) {
  if (!(ms > 0)) return Promise.resolve();
  return new Promise((resolve) => {
    const timer = setTimeout(resolve, ms);
    if (typeof timer.unref === 'function') timer.unref();
  });
}

function isPrimaryStation(station) {
  return station && station.id === state.station.id && !(state.deletedStationIds || []).includes(station.id);
}

/** Инициализирует минимальное состояние отдельной (не primary) станции. */
function ensureStationRuntime(station, desired = 'stopped') {
  if (!Array.isArray(station.localTracks)) station.localTracks = [];
  if (!station.desired) station.desired = desired === 'playing' ? 'playing' : 'stopped';
  if (!station.status) station.status = station.desired === 'playing' ? 'on_air' : 'off';
  if (!station.reason) {
    station.reason = station.desired === 'playing' ? 'playing' : 'stopped_by_owner';
  }
  if (typeof station.revision !== 'number') station.revision = 1;
  if (typeof station.appliedRevision !== 'number') station.appliedRevision = station.revision;
  if (!station.mode) station.mode = 'playlist';
  if (!station.selectedPlaylistId) station.selectedPlaylistId = 'library';
  if (!station.programPlaylistId) station.programPlaylistId = 'library';
  if (!station.effectivePlaylistId) station.effectivePlaylistId = station.programPlaylistId;
  if (!Array.isArray(station.queue)) station.queue = [];
  if (typeof station.queueRevision !== 'number') station.queueRevision = 0;
  if (typeof station.historyRevision !== 'number') station.historyRevision = 0;
  return station;
}

function stationLocalTracks(station) {
  return Array.isArray(station?.localTracks) ? station.localTracks : [];
}

function stationActiveLocalTracks(station) {
  return stationLocalTracks(station).filter((track) => !track.pending_delete);
}

function extraPlaylistPayload(station) {
  ensureStationRuntime(station, station.desired || 'stopped');
  const list = stationActiveLocalTracks(station);
  return {
    id: 'library',
    name: 'Вся медиатека',
    description: 'Все треки медиатеки. Обновляется автоматически.',
    system: true,
    shuffle: false,
    repeat_mode: 'none',
    repeat_governed_by: 'playlist',
    cover_url: null,
    cover_kind: 'auto',
    track_count: list.length,
    duration: list.reduce((sum, track) => sum + (track.duration || 0), 0),
    created_at: '2026-11-01T00:00:00+00:00',
    updated_at: '2026-11-25T04:00:00+00:00',
    pending_delete_count: stationLocalTracks(station).filter((track) => track.pending_delete).length,
  };
}

function extraStationStatePayload(station) {
  ensureStationRuntime(station, station.desired || 'stopped');
  const record = stationServiceRecord(station);
  const maintenance = Boolean(record.maintenance || state.platformServicesGlobalMaintenance);
  const desired = station.desired === 'playing' ? 'playing' : 'stopped';
  const status = maintenance ? 'off' : desired === 'playing' ? (station.status || 'on_air') : 'off';
  const reason = maintenance
    ? 'maintenance'
    : desired === 'playing'
      ? station.reason || (status === 'starting' ? 'engine_starting' : 'playing')
      : 'stopped_by_owner';
  const activeLibrary = station.programPlaylistId === 'library' || !station.programPlaylistId;
  const effectiveSource =
    desired === 'playing' || activeLibrary
      ? {
          kind: 'playlist',
          playlist_id: station.effectivePlaylistId || 'library',
          name: 'Вся медиатека',
          reason: 'selected_playlist',
        }
      : { kind: 'none', playlist_id: null, name: null, reason: null };
  return {
    mode: station.mode || 'playlist',
    selected_playlist_id: station.selectedPlaylistId || 'library',
    program_playlist_id: station.programPlaylistId || 'library',
    effective_source: effectiveSource,
    pending_source: null,
    override: null,
    desired,
    status,
    reason,
    repeat_governed_by: activeLibrary ? 'playlist' : null,
    engine_instance: 'mock-engine-extra',
    state_revision: station.revision || 1,
    applied_revision: station.appliedRevision ?? station.revision ?? 1,
    server_time: nowIso(),
    notice: null,
    diagnostic_reason: null,
    maintenance,
    maintenance_state: maintenance ? 'maintenance' : 'normal',
    maintenance_since: record.maintenance_since ?? null,
    maintenance_reason: record.maintenance_reason ?? null,
  };
}

function extraStationRuntimePayload(station) {
  ensureStationRuntime(station, station.desired || 'stopped');
  const record = stationServiceRecord(station);
  const maintenance = Boolean(record.maintenance || state.platformServicesGlobalMaintenance);
  const desired = station.desired === 'playing' ? 'playing' : 'stopped';
  const active = stationActiveLocalTracks(station);
  const status = maintenance ? 'off' : desired === 'playing' ? (station.status || 'on_air') : 'off';
  const reason = maintenance
    ? 'maintenance'
    : desired === 'playing'
      ? station.reason || (status === 'starting' ? 'engine_starting' : 'playing')
      : 'stopped_by_owner';
  return {
    state: status,
    status,
    label: status === 'on_air' ? 'В эфире' : status,
    reason,
    desired,
    unit_active: !maintenance && desired === 'playing',
    unit_state: !maintenance && desired === 'playing' ? 'active' : 'inactive',
    mount_present: !maintenance && desired === 'playing' && status === 'on_air',
    stats_available: true,
    listeners: 0,
    bitrate: effectiveSettings(station).bitrate,
    has_current: desired === 'playing' && status === 'on_air' && active.length > 0,
    current_duration: active[0]?.duration ?? null,
    source_has_tracks: active.length > 0,
    future_count: 0,
    audio_reality: '1',
    recovery_pending: false,
    recovery_blocked: false,
    maintenance,
    maintenance_state: maintenance ? 'maintenance' : 'normal',
    maintenance_since: record.maintenance_since ?? null,
    maintenance_reason: record.maintenance_reason ?? null,
    since: null,
    last_start: null,
    last_error: null,
    last_error_id: null,
    last_error_correlation_id: null,
  };
}

function stationLinksPayload(station, base = BASE) {
  const slug = station.slug;
  return {
    origins: currentDemoOrigins().map(({ origin, ...entry }) => ({
      ...entry,
      origin,
      urls: {
        stream: `${origin}/${slug}/radio.mp3`,
        m3u: `${origin}/${slug}/radio.m3u`,
        pls: `${origin}/${slug}/radio.pls`,
        player: `${origin}/${slug}/`,
        metadata: `${origin}/api/public/stations/${slug}/now-playing`,
      },
    })),
    links: [
      {
        key: 'mp3',
        label: 'Прямой MP3',
        url: `${base}/${slug}/radio.mp3`,
        description: 'Прямая ссылка на аудиопоток для интернет-радиоплееров и совместимых приложений.',
        primary: true,
      },
      {
        key: 'player',
        label: 'Веб-плеер',
        url: `${base}/${slug}/`,
        description: 'Публичная страница станции.',
      },
      {
        key: 'm3u',
        label: 'M3U-плейлист',
        url: `${base}/${slug}/radio.m3u`,
        description: 'Для VLC и мобильных плееров.',
      },
      {
        key: 'pls',
        label: 'PLS-плейлист',
        url: `${base}/${slug}/radio.pls`,
        description: 'Формат PLS.',
      },
      {
        key: 'metadata',
        label: 'Метаданные эфира',
        url: `${base}/api/public/stations/${slug}/now-playing`,
        description: 'JSON с текущим треком.',
      },
    ],
  };
}

function stationSummaryPayload(station, req = null) {
  const primary = isPrimaryStation(station);
  const desired = primary ? state.desired : (station.desired || 'stopped');
  const record = stationServiceRecord(station);
  const maintenance = Boolean(record.maintenance || (primary && state.platformServicesGlobalMaintenance));
  const rawStatus = maintenance
    ? 'off'
    : primary
      ? (desired === 'playing' ? state.status : 'off')
      : (station.status || 'off');
  const rawReason = maintenance
    ? 'maintenance'
    : desired === 'stopped'
      ? 'stopped_by_owner'
      : primary
        ? state.reason
        : station.reason ?? null;
  const presented = primary
    ? presentedStationStatus(rawStatus, rawReason, desired)
    : { status: rawStatus, reason: rawReason };
  const payload = {
    id: station.id,
    slug: station.slug,
    name: station.name,
    description: station.description ?? null,
    genre: station.genre ?? null,
    stream_name: station.stream_name ?? null,
    icon: station.icon || 'Radio',
    color: station.color || '#B9A5E8',
    visible: station.visible !== false,
    status: presented.status,
    reason: presented.reason,
    desired,
    listeners: primary ? 3 : null,
    revision: station.revision,
    maintenance,
    maintenance_state: maintenance ? 'maintenance' : 'normal',
    maintenance_since: record.maintenance_since ?? null,
    maintenance_reason: record.maintenance_reason ?? null,
  };
  if (!state.demoOrigins) return payload;
  return originFields(payload, baseForRequest(req), req);
}

function publicStationPayload(station, req = null) {
  return stationSummaryPayload(station, req);
}

function nowPlayingForSlug(req, slug) {
  const station = findStation(slug);
  if (!station) return null;
  if (isPrimaryStation(station)) {
    const payload = nowPlaying(req);
    const base = payload.station.base_url || baseForRequest(req);
    const stationBase = {
      ...payload.station,
      id: station.id,
      slug: station.slug,
      name: station.name,
      description: station.description,
      genre: station.genre,
      stream_name: station.stream_name,
      icon: station.icon,
      color: station.color,
      visible: station.visible !== false,
      stream_url: `${base}/${station.slug}/radio.mp3`,
      m3u_url: `${base}/${station.slug}/radio.m3u`,
      pls_url: `${base}/${station.slug}/radio.pls`,
    };
    payload.station = state.demoOrigins
      ? originFields(stationBase, base, req)
      : stationBase;
    if (requestedBase(req)) {
      rewriteCoverBase(payload, base);
    }
    return payload;
  }
  ensureStationRuntime(station, station.desired || 'stopped');
  const base = baseForRequest(req);
  const record = stationServiceRecord(station);
  const maintenance = Boolean(record.maintenance || state.platformServicesGlobalMaintenance);
  const status = maintenance ? 'off' : station.desired === 'playing' ? (station.status || 'on_air') : 'off';
  const activeLocal = stationActiveLocalTracks(station);
  const stationPayload = {
      id: station.id,
      slug: station.slug,
      name: station.name,
      description: station.description ?? null,
      genre: station.genre ?? null,
      stream_name: station.stream_name ?? null,
      icon: station.icon || 'Radio',
      color: station.color || '#B9A5E8',
      visible: station.visible !== false,
      public_origins: currentDemoOrigins(),
      status,
      status_label: maintenance ? 'Обслуживание' : status === 'on_air' ? 'В эфире' : status === 'starting' ? 'Запуск' : 'Остановлено',
      reason: maintenance ? 'maintenance' : station.desired === 'playing' ? (station.reason || 'playing') : 'stopped_by_owner',
      desired: station.desired === 'playing' ? 'playing' : 'stopped',
      stream_url: `${base}/${station.slug}/radio.mp3`,
      m3u_url: `${base}/${station.slug}/radio.m3u`,
      pls_url: `${base}/${station.slug}/radio.pls`,
      base_url: base,
      bitrate: effectiveSettings(station).bitrate,
      mode: station.mode || 'playlist',
      program_playlist_id: station.programPlaylistId || 'library',
      effective_source: {
        kind: 'playlist',
        playlist_id: station.effectivePlaylistId || 'library',
        name: 'Вся медиатека',
        reason: 'selected_playlist',
      },
      pending_source: null,
      override: null,
      repeat_governed_by: 'playlist',
      state_revision: station.revision || 1,
      notice: null,
      diagnostic_reason: null,
      maintenance,
      maintenance_state: maintenance ? 'maintenance' : 'normal',
    };
  const localTrack = station.desired === 'playing' && activeLocal.length > 0 ? activeLocal[0] : null;
  const stationTrack = station.trackTitle
    ? {
        id: `${station.slug}-track`,
        title: station.trackTitle,
        artist: station.trackArtist ?? station.name,
        album: null,
        genre: null,
        year: null,
        cover_url: station.cover
          ? `${base}/api/public/stations/${station.slug}/cover/${station.slug}-track?v=1`
          : null,
        duration: 180,
        started_at: state.startedAt,
        elapsed: 42,
        progress: 0.23,
      }
    : localTrack
      ? {
          id: localTrack.id,
          title: localTrack.title,
          artist: localTrack.artist ?? null,
          album: localTrack.album ?? null,
          genre: localTrack.genre ?? null,
          year: localTrack.year ?? null,
          cover_url: localTrack.cover_url ? `${base}/mock-cover.svg` : null,
          duration: localTrack.duration ?? null,
          started_at: station.trackStartedAt || nowIso(),
          elapsed: 0,
          progress: 0,
        }
      : null;
  return {
    station: state.demoOrigins ? originFields(stationPayload, base, req) : stationPayload,
    track: stationTrack,
    source: stationTrack
      ? { kind: 'playlist', label: 'Вся медиатека', playlist_id: 'library', name: 'Вся медиатека' }
      : { kind: 'none', label: 'Тишина', playlist_id: null, name: null },
    listeners: { available: true, count: 0 },
    next_track: null,
    next_schedule_change: null,
    stats_available: true,
    queue_revision: station.queueRevision || 0,
    history_revision: station.historyRevision || 0,
    server_time: nowIso(),
  };
}
function effectiveSettings(station) {
  const defaults = state.platformDefaults;
  return {
    bitrate: station.bitrate_override ?? defaults.bitrate,
    timezone: station.timezone_override ?? defaults.schedule_timezone,
    transition: station.transition_override ?? defaults.default_transition,
  };
}

function stationAnuPayload(station) {
  const base = randomnessPayload();
  const anuBase = base.sources.anu;
  const ownMode = station.anu_mode === 'own';
  const ownConfigured = ownMode && Boolean(station.anu_key);
  const effectiveConfigured = ownMode ? ownConfigured : anuBase.configured;
  const quota = applyQuotaScope(
    base.quota,
    ownMode ? 'own' : 'inherit',
    !ownMode,
  );
  let stateValue;
  let keyStatusValue;
  let availabilityValue;
  let lastErrorValue;
  let lastSuccessValue;
  if (ownMode) {
    lastErrorValue = station.anu_last_error ?? null;
    lastSuccessValue = station.anu_last_check_at ?? null;
    if (!ownConfigured) {
      stateValue = 'not_configured';
      keyStatusValue = 'not_configured';
      availabilityValue = 'not_configured';
    } else if (lastErrorValue === 'auth' || lastErrorValue === 'invalid_request') {
      stateValue = 'auth_error';
      keyStatusValue = 'key_rejected';
      availabilityValue = 'key_rejected';
    } else if (lastErrorValue === 'quota' || lastErrorValue === 'quota_exhausted') {
      stateValue = 'quota_exhausted';
      keyStatusValue = 'connected';
      availabilityValue = 'quota_exhausted';
    } else if (lastErrorValue === 'rate_limited') {
      stateValue = 'rate_limited';
      keyStatusValue = 'connected';
      availabilityValue = 'rate_limited';
    } else if (lastErrorValue) {
      stateValue = 'temporarily_unavailable';
      keyStatusValue = 'unknown';
      availabilityValue = 'temporarily_unavailable';
    } else {
      stateValue = 'connected';
      keyStatusValue = 'connected';
      availabilityValue = 'active_connected';
    }
  } else {
    stateValue = effectiveConfigured ? anuBase.state : 'not_configured';
    keyStatusValue = effectiveConfigured ? anuBase.key_status : 'not_configured';
    availabilityValue = effectiveConfigured ? anuBase.availability : 'not_configured';
    if (quota && Number(quota.limit) > 0 && Number(quota.remaining) <= 0) {
      stateValue = 'quota_exhausted';
      availabilityValue = 'quota_exhausted';
    }
    lastErrorValue = anuBase.last_error;
    lastSuccessValue = anuBase.last_success_at;
  }
  const stationLastSource = station.last_used_source ?? null;
  const stationLastAt = station.last_used_at ?? null;
  const lastLabel = stationLastSource ? MOCK_ANU_LABELS[stationLastSource] ?? null : null;
  const anuSource = {
    ...anuBase,
    configured: effectiveConfigured,
    state: stateValue,
    availability: availabilityValue,
    key_status: keyStatusValue,
    last_error: lastErrorValue,
    last_success_at: lastSuccessValue,
    last_used_at: stationLastAt,
  };
  return {
    mode: ownMode ? 'own' : 'inherit',
    configured: effectiveConfigured,
    has_key: effectiveConfigured,
    has_own_key: ownConfigured,
    own_configured: ownConfigured,
    shared_configured: !ownMode && effectiveConfigured,
    effective_configured: effectiveConfigured,
    key_status: keyStatusValue,
    state: stateValue,
    availability: availabilityValue,
    source_availability: availabilityValue,
    last_check_at: ownMode
      ? station.anu_last_check_at
      : lastSuccessValue ?? anuBase.last_error_at ?? null,
    last_error: lastErrorValue,
    last_error_at: ownMode
      ? (lastErrorValue ? nowIso() : null)
      : anuBase.last_error_at,
    provider: 'anu',
    provider_label: 'ANU Quantum Numbers',
    key_masked: effectiveConfigured ? '••••••••' : null,
    last_used_source: stationLastSource,
    last_source: stationLastSource,
    last_used_source_label: lastLabel,
    last_used_at: stationLastAt,
    last_used: { source: stationLastSource, at: stationLastAt },
    sources: {
      ...base.sources,
      anu: anuSource,
      lfdr: base.sources.lfdr,
      local: base.sources.local,
    },
    quota: quota ? { ...quota } : null,
    retry: { chain: ['anu', 'lfdr', 'local'], labels: MOCK_ANU_LABELS },
  };
}

function stationConfigPayload(station) {
  const eff = effectiveSettings(station);
  const defaults = state.platformDefaults;
  return {
    ...stationSummaryPayload(station),
    ...(isPrimaryStation(station)
      ? {
          engine_last_error: state.settings.engine_last_error || null,
          engine_last_error_id: state.lastErrorId || null,
          engine_last_error_correlation_id: state.lastErrorCorrelationId || null,
        }
      : {}),
    revision: station.revision,
    bitrate: station.bitrate_override ?? null,
    bitrate_override: station.bitrate_override ?? null,
    timezone: station.timezone_override ?? null,
    timezone_override: station.timezone_override ?? null,
    transition: station.transition_override ?? null,
    transition_override: station.transition_override ?? null,
    effective: {
      bitrate: eff.bitrate,
      timezone: eff.timezone,
      transition: eff.transition,
      anu: stationAnuPayload(station),
      enrichment: stationEnrichmentView(station),
    },
    defaults: { bitrate: defaults.bitrate, timezone: defaults.schedule_timezone, transition: defaults.default_transition },
    anu: stationAnuPayload(station),
    enrichment: stationEnrichmentView(station),
  };
}

let logoSeq = 0;
function randomLogo() {
  logoSeq += 1;
  const icon = LOGO_ICONS[(logoSeq + 2) % LOGO_ICONS.length];
  const color = LOGO_COLORS[logoSeq % LOGO_COLORS.length];
  return { icon, color };
}

function platformAnuPayload() {
  const payload = randomnessPayload();
  const anu = payload.sources.anu;
  const quota = applyQuotaScope(payload.quota, 'global', true);
  const stateValue = anu.configured ? anu.state : 'not_configured';
  const availabilityValue = anu.configured ? anu.availability : 'not_configured';
  const keyStatusValue = anu.configured ? anu.key_status : 'not_configured';
  const status = {
    mode: 'global',
    configured: anu.configured,
    has_key: anu.configured,
    has_own_key: false,
    own_configured: false,
    shared_configured: anu.configured,
    effective_configured: anu.configured,
    key_status: keyStatusValue,
    state: stateValue,
    availability: availabilityValue,
    source_availability: availabilityValue,
    last_check_at: anu.last_success_at ?? anu.last_error_at ?? null,
    last_error: anu.last_error,
    last_error_at: anu.last_error_at,
    provider: 'anu',
    provider_label: 'ANU Quantum Numbers',
    key_masked: anu.configured ? '••••••••' : null,
    last_used_source: payload.last_used_source,
    last_source: payload.last_source,
    last_used_source_label: payload.last_used_source_label,
    last_used_at: payload.last_used.at,
    last_used: payload.last_used,
    sources: {
      ...payload.sources,
      anu: {
        ...anu,
        state: stateValue,
        availability: availabilityValue,
        key_status: keyStatusValue,
      },
    },
    quota: quota ? { ...quota } : null,
    retry: { chain: ['anu', 'lfdr', 'local'], labels: MOCK_ANU_LABELS },
  };
  return { status, ...status };
}

function currentDiskAvailable(freeBytes, systemReserveBytes, reservedBytes, override) {
  if (override !== null && override !== undefined) return override;
  return Math.max(0, freeBytes - systemReserveBytes - reservedBytes);
}

function platformDiskPayload() {
  const backupsBytes = state.backups
    .filter((backup) => backup.status === 'ready')
    .reduce((sum, backup) => sum + (backup.size_bytes || 0), 0);
  const disk = stateMedia.disk;
  const total = disk.totalBytes;
  const free = Math.max(0, disk.freeBytes - backupsBytes);
  const available = currentDiskAvailable(
    free,
    disk.systemReserveBytes,
    disk.reservedBytes,
    disk.availableOverride,
  );
  return {
    total_bytes: total,
    free_bytes: free,
    used_bytes: Math.max(0, total - free),
    backups_bytes: backupsBytes,
    reserved_bytes: disk.reservedBytes,
    system_reserve_bytes: disk.systemReserveBytes,
    available_bytes: available,
  };
}

function stationDiskPayload() {
  const disk = stateMedia.disk;
  const available = currentDiskAvailable(
    disk.freeBytes,
    disk.systemReserveBytes,
    disk.reservedBytes,
    disk.availableOverride,
  );
  return {
    ok: true,
    available: true,
    total_bytes: disk.totalBytes,
    used_bytes: disk.usedBytes,
    free_bytes: disk.freeBytes,
    reserved_bytes: disk.reservedBytes,
    system_reserve_bytes: disk.systemReserveBytes,
    available_bytes: available,
  };
}

function platformDiskSettingsPayload() {
  const disk = stateMedia.disk;
  return {
    ok: true,
    reserve_bytes: disk.systemReserveBytes,
    system_reserve_bytes: disk.systemReserveBytes,
    default_reserve_bytes: 3 * 1024 ** 3,
    ...(state.mockC.minReserveBytes !== null && state.mockC.minReserveBytes !== undefined
      ? { min_reserve_bytes: state.mockC.minReserveBytes }
      : {}),
    persisted: Boolean(disk.reservePersisted),
    disk: platformDiskPayload(),
  };
}

function formatMockBytes(bytes) {
  if (!Number.isFinite(bytes) || bytes < 0) return '—';
  if (bytes < 1024) return `${bytes} Б`;
  const units = ['КБ', 'МБ', 'ГБ', 'ТБ'];
  let value = bytes / 1024;
  let unit = 0;
  while (value >= 1024 && unit < units.length - 1) {
    value /= 1024;
    unit += 1;
  }
  const fixed = value >= 100 ? value.toFixed(0) : value >= 10 ? value.toFixed(1) : value.toFixed(2);
  return `${fixed.replace('.', ',')} ${units[unit]}`;
}

function platformResourcesPayload() {
  const disk = platformDiskPayload();
  return {
    cpu: { percent: 12.5, cores: 2 },
    memory: { total_bytes: 4096000000, used_bytes: 1800000000, free_bytes: 2296000000 },
    disk,
    breakdown: { music_bytes: 74040000, temp_bytes: 1200000, backups_bytes: disk.backups_bytes },
    stations_count: allStations().length,
  };
}

function stationServiceRecord(station) {
  if (isPrimaryStation(station)) return state.stationServiceStatus;
  if (!station.serviceStatus) {
    station.serviceStatus = {
      backend: 'active',
      engine: (station.status || 'off') === 'on_air' || station.desired === 'playing' ? 'active' : 'inactive',
      maintenance: false,
      maintenance_state: null,
    };
  }
  return station.serviceStatus;
}

function stationServicePayload(station) {
  const record = stationServiceRecord(station);
  const primary = isPrimaryStation(station);
  const desired = primary ? state.desired : station.desired || 'stopped';
  const observed = primary ? (state.desired === 'playing' ? state.status : 'off') : station.status || 'off';
  return {
    id: station.id,
    slug: station.slug,
    name: station.name,
    desired_state: desired,
    observed_state: observed,
    backend: {
      unit: `vanilla-dream-radio-station@${station.id}.service`,
      status: record.backend,
    },
    engine: {
      unit: `vanilla-dream-radio-liquidsoap@${station.id}.service`,
      status: record.engine,
    },
    maintenance: Boolean(record.maintenance),
    maintenance_state: record.maintenance ? 'maintenance' : 'normal',
    maintenance_since: record.maintenance_since ?? null,
    maintenance_reason: record.maintenance_reason ?? null,
  };
}

function platformServicesPayload() {
  const stations = allStations().map(stationServicePayload);
  const maintenanceIds = stations.filter((station) => station.maintenance).map((station) => station.id);
  return {
    services: [
      { id: 'icecast', unit: 'vanilla-dream-radio-icecast.service', label: 'Icecast', state: 'active', state_label: 'Работает', detail: 'Общий Icecast', last_start: '2026-11-25T00:00:00+00:00', last_error: null },
      { id: 'gateway', unit: 'vanilla-dream-radio-gateway.service', label: 'Gateway', state: 'active', state_label: 'Работает', detail: 'Управляющий API', last_start: '2026-11-25T00:00:00+00:00', last_error: null },
      { id: 'dns-monitor', unit: 'vd-dns-monitor.timer', label: 'Мониторинг DNS', state: 'active', state_label: 'Активен', detail: 'Проверка доменов', last_start: null, last_error: null },
    ],
    stations,
    station_count: stations.length,
    maintenance: { active: maintenanceIds.length > 0 || Boolean(state.platformServicesGlobalMaintenance), station_ids: maintenanceIds },
    platform_operation: state.platformOperation,
    last_start: '2026-11-25T00:00:00+00:00',
    last_error: null,
  };
}

function adminAccountPayload(account) {
  const stations = (account.stations || []).map((station) => {
    const match = findStationById(station.id) || findStation(station.slug);
    return match
      ? { id: match.id, slug: match.slug, name: match.name }
      : station;
  });
  const blockedAt = account.blocked_at ?? null;
  const blocked = Boolean(blockedAt);
  return {
    id: account.id,
    username: account.username,
    role: account.role || 'admin',
    can_create: Boolean(account.can_create),
    status: blocked ? 'blocked' : 'active',
    active: !blocked,
    blocked,
    blocked_at: blockedAt,
    revoked_at: blockedAt,
    stations,
    station_ids: stations.map((station) => station.id),
    is_last_owner: false,
    revision: Number(account.revision || 1),
    created_at: account.created_at ?? '2026-12-14T10:00:00Z',
    updated_at: account.updated_at ?? blockedAt ?? '2026-12-14T10:00:00Z',
  };
}

function mockOwnerAccount() {
  const owner = state.mockUser;
  return {
    id: owner.id,
    username: owner.username,
    role: owner.role === 'owner' ? 'owner' : owner.role,
    can_create: owner.can_create !== false,
    stations: allStations().map((station) => ({ id: station.id, slug: station.slug, name: station.name })),
    blocked_at: owner.blocked_at ?? null,
    revision: Number(owner.revision || 1),
    created_at: '2026-12-14T10:00:00Z',
    updated_at: owner.updated_at ?? '2026-12-14T10:00:00Z',
  };
}

function platformAccountsPayload() {
  const owner = mockOwnerAccount();
  const entries = state.mockUser.deleted_at ? [] : [owner];
  const all = [...entries, ...(state.mockAccounts || [])]
    .filter((account, index, list) => list.findIndex((item) => item.id === account.id) === index)
    .map(adminAccountPayload);
  const activeOwners = all.filter((account) => account.role === 'owner' && !account.blocked);
  for (const account of all) {
    account.is_last_owner = Boolean(
      account.role === 'owner' && !account.blocked && activeOwners.length === 1 && activeOwners[0].id === account.id,
    );
  }
  const admins = all.filter((account) => !account.blocked);
  const blocked_admins = all.filter((account) => account.blocked);
  return {
    admins,
    blocked_admins,
    invitations: state.invitations.map(invitationPayload),
    owner_count: activeOwners.length,
    active_count: admins.length,
    blocked_count: blocked_admins.length,
  };
}

function platformAccountEntry(id) {
  const owner = state.mockUser;
  if (owner.id === id) {
    return {
      get: () => mockOwnerAccount(),
      update: (patch) => {
        Object.assign(owner, patch);
      },
      remove: () => {
        owner.deleted_at = nowIso();
      },
    };
  }
  const index = (state.mockAccounts || []).findIndex((item) => item.id === id);
  if (index < 0) return null;
  return {
    get: () => state.mockAccounts[index],
    update: (patch) => {
      Object.assign(state.mockAccounts[index], patch);
    },
    remove: () => {
      state.mockAccounts.splice(index, 1);
    },
  };
}

function invitationPayload(invitation) {
  const now = Date.now();
  let stateValue = invitation.revoked_at ? 'revoked' : invitation.accepted_at ? 'accepted' : new Date(invitation.expires_at).getTime() <= now ? 'expired' : 'pending';
  const stations = (invitation.station_ids || []).map((id) => {
    const station = findStationById(id) || findStation(id);
    return station ? { id: station.id, slug: station.slug, name: station.name } : { id, slug: null, name: id };
  });
  return {
    id: invitation.id,
    stations,
    can_create: Boolean(invitation.can_create),
    ttl_hours: invitation.ttl_hours,
    expires_at: invitation.expires_at,
    created_at: invitation.created_at,
    accepted_at: invitation.accepted_at ?? null,
    revoked_at: invitation.revoked_at ?? null,
    state: stateValue,
  };
}

function serverUrlFor(token, kind) {
  const origins = currentDemoOrigins();
  const primary = origins.find((entry) => entry.primary)?.origin ?? BASE;
  const reserve = origins.find((entry) => !entry.primary)?.origin ?? 'https://reserve.example';
  return {
    primary: `${primary}/${kind}/${token}`,
    reserve: `${reserve}/${kind}/${token}`,
  };
}

function shareLinksPayload(token, kind, expiresAt = null) {
  const urls = serverUrlFor(token, kind);
  return {
    token,
    primary: urls.primary,
    reserve: urls.reserve,
    primary_url: urls.primary,
    reserve_url: urls.reserve,
    expires_at: expiresAt,
    ...(state.demoOrigins ? { origins: currentDemoOrigins() } : {}),
  };
}

function backupPayload(backup) {
  const station = findStationById(backup.station_id) || findStation(backup.station_id);
  return {
    id: backup.id,
    station_id: backup.station_id,
    station_slug: station?.slug ?? null,
    station_name: station?.name ?? backup.station_name ?? null,
    created_at: backup.created_at,
    type: backup.type,
    size_bytes: backup.size_bytes,
    status: backup.status,
    progress: backup.progress,
    error: backup.error ?? null,
    can_restore: backup.status === 'ready',
    can_cancel: backup.status === 'running' || backup.status === 'queued',
    requires_stop: true,
  };
}

function estimateForBackup(stationId, type) {
  const station = findStationById(stationId) || findStation(stationId);
  if (!station) return null;
  const music = isPrimaryStation(station) ? 74040000 : 1000000;
  const db = 65536;
  const size = type === 'full' ? music + db : db + 4096;
  const disk = platformDiskPayload();
  const freeAfter = disk.free_bytes - size;
  return {
    station_id: station.id,
    type,
    size_bytes: size,
    temp_bytes: size,
    free_bytes: disk.free_bytes,
    total_bytes: disk.total_bytes,
    free_after_bytes: freeAfter,
    allowed: freeAfter > 0,
    reason: freeAfter <= 0 ? 'Недостаточно свободного места для временной копии' : null,
  };
}

function syncFields(mode) {
  if (mode === 'pending') return { engine_synced: false, application: 'pending' };
  if (mode === 'failed') return { engine_synced: false, application: 'error', error: 'engine_sync_failed' };
  if (mode === 'applied') return { engine_synced: true, application: 'applied' };
  return {};
}

function parseStateRevision(body) {
  const missing =
    !body ||
    typeof body !== 'object' ||
    Array.isArray(body) ||
    !('state_revision' in body) ||
    body.state_revision === null ||
    body.state_revision === undefined;
  if (missing) return { missing: true };
  const raw = body.state_revision;
  if (typeof raw === 'boolean') return { invalid: true };
  if (typeof raw === 'number') {
    if (!Number.isInteger(raw) || raw < 0) return { invalid: true };
    return { value: raw };
  }
  if (typeof raw === 'string') {
    const text = raw.trim();
    if (!text || !/^\+?\d+$/.test(text)) return { invalid: true };
    const value = Number(text);
    if (!Number.isInteger(value) || value < 0) return { invalid: true };
    return { value };
  }
  return { invalid: true };
}

function checkRequiredRevision(res, body, current, options = {}) {
  const parsed = parseStateRevision(body);
  if (parsed.missing) {
    json(res, 422, {
      detail: {
        code: 'state_revision_required',
        message: 'Передайте актуальную ревизию состояния.',
        fields: { state_revision: 'Обязательное поле.' },
      },
    });
    return false;
  }
  if (parsed.invalid) {
    json(res, 422, {
      detail: {
        code: 'invalid_revision',
        message: 'Некорректная ревизия состояния.',
      },
    });
    return false;
  }
  if (parsed.value !== current) {
    json(res, 409, {
      detail: {
        code: 'stale_state',
        message:
          options.message ??
          'Состояние эфира уже изменилось в другой вкладке. Обновите данные и повторите.',
        state_revision: current,
        state: options.state ?? stationStatePayload(),
        applied_revision: state.appliedRevision,
        ...(options.current !== undefined ? { current: options.current } : {}),
      },
    });
    return false;
  }
  return true;
}

function schedulePayload() {
  return {
    timezone: 'Asia/Magadan',
    schedule_enabled: state.settings.schedule_enabled !== false,
    rules: state.scheduleRules,
    state_revision: state.scheduleRevision,
  };
}

function mockApplyResults(mode, rows) {
  if (!mode) return {};
  const stations = rows.map((station) => ({
    id: station.id,
    slug: station.slug,
    name: station.name,
  }));
  if (mode === 'partial') {
    const results = rows.map((station, index) => ({
      station_id: station.id,
      slug: station.slug,
      name: station.name,
      applied: rows.length < 2 || index !== rows.length - 1,
      ...(rows.length >= 2 && index === rows.length - 1 ? { error: 'unreachable' } : {}),
    }));
    return {
      affected_stations: stations,
      affected_count: stations.length,
      apply_results: results,
      restart_stations: [],
      restart_required: false,
    };
  }
  if (mode === 'fail') {
    const results = rows.map((station) => ({
      station_id: station.id,
      slug: station.slug,
      name: station.name,
      applied: false,
      error: 'unreachable',
    }));
    return {
      affected_stations: stations,
      affected_count: stations.length,
      apply_results: results,
      restart_stations: [],
      restart_required: false,
    };
  }
  if (mode === 'restart') {
    const results = rows.map((station) => ({
      station_id: station.id,
      slug: station.slug,
      name: station.name,
      applied: true,
      restart_required: true,
    }));
    return {
      affected_stations: stations,
      affected_count: stations.length,
      apply_results: results,
      restart_stations: rows.map((station) => station.slug),
      restart_required: true,
    };
  }
  const results = rows.map((station) => ({
    station_id: station.id,
    slug: station.slug,
    name: station.name,
    applied: true,
    restart_required: false,
  }));
  return {
    affected_stations: stations,
    affected_count: stations.length,
    apply_results: results,
    restart_stations: [],
    restart_required: false,
  };
}

function rotationPayload() {
  const payload = {
    mode: state.rotation.mode,
    items: state.rotation.items.map((item, index) => ({
      ...item,
      position: index,
      playlist_name: state.playlists[item.playlist_id]?.name ?? item.playlist_name ?? null,
    })),
    state_revision: state.rotation.revision,
    revision: state.rotation.revision,
  };
  return { ...payload, rotation: payload };
}

const server = http.createServer(async (req, res) => {
  const url = new URL(req.url, BASE);
  let route = url.pathname;

  if (route === '/api/health') return json(res, 200, { ok: true });
  if (route === '/origins.json' && req.method === 'GET') {
    return json(res, 200, state.demoOrigins
      ? originPoolPayload()
      : { primary: null, reserve: null, allowlist: [], origins: [] });
  }
  if (route === '/api/mock/reset') {
    resetMock();
    return json(res, 200, { ok: true });
  }
  if (route === '/api/mock/requests') {
    return json(res, 200, { requests: stateMedia.requests });
  }
  if (route === '/api/mock/enrichment') {
    const params = url.searchParams;
    const g = state.enrichment;
    if (params.get('seed') === '1') seedEnrichmentProposals();
    if (params.get('incomplete') === '1') {
      const t1 = byId.get('t1');
      const t2 = byId.get('t2');
      const t5 = byId.get('t5');
      if (t1) t1.artist = null;
      if (t2) {
        t2.cover_url = null;
        t2.cover_kind = 'none';
      }
      if (t5) {
        t5.artist = null;
        t5.album = null;
        t5.cover_url = null;
        t5.cover_kind = 'none';
      }
      g.versions.clear();
    }
    if (params.get('incomplete') === 'tags') {
      const t1 = byId.get('t1');
      if (t1) t1.artist = null;
      g.versions.clear();
    }
    if (params.get('incomplete') === 'both') {
      const t5 = byId.get('t5');
      if (t5) {
        t5.artist = null;
        t5.album = null;
        t5.cover_url = null;
        t5.cover_kind = 'none';
      }
      g.versions.clear();
    }
    if (params.get('long') === '1') {
      const t1 = byId.get('t1');
      if (t1) {
        t1.title = '失焦 — Очень длинное название трека для проверки обрезки и переноса';
        t1.artist =
          'Очень длинное имя исполнителя, которое должно корректно обрезаться до иконки и не заезжать под неё';
        t1.album =
          'Очень длинный альбом с японскими и кириллическими символами 夜の電車と長いアルバム名';
        const proposal = g.proposals.get('t1');
        if (proposal) {
          const c1 = proposal.candidates?.[0];
          if (c1) {
            c1.tags.title = '失焦 — Расширенное издание (очень длинное название)';
            c1.tags.artist =
              'Очень длинное имя исполнителя, которое должно корректно обрезаться до иконки';
            c1.tags.album =
              'Очень длинный альбом 夜の電車と長いアルバム名 (Deluxe Edition)';
            c1.releaseTitle = 'Очень длинный релиз 夜の電車と長いアルバム名';
            c1.changes.title = buildEnrichmentChange(t1, 'title', c1.tags.title);
            c1.changes.album = buildEnrichmentChange(t1, 'album', c1.tags.album);
          }
          const c2 = proposal.candidates?.[1];
          if (c2) {
            c2.tags.album = 'Очень длинный альбом 夜の電車と長いアルバム名 (Remaster)';
            c2.releaseTitle = 'Очень длинный релиз 夜の電車と長いアルバム名';
            c2.changes.album = buildEnrichmentChange(t1, 'album', c2.tags.album);
          }
          const c3 = proposal.candidates?.[2];
          if (c3) {
            c3.tags.title = '失焦 — Концертная версия с очень длинным названием';
            c3.tags.album = 'Очень длинный концертный альбом 夜の電車';
            c3.changes.title = buildEnrichmentChange(t1, 'title', c3.tags.title);
            c3.changes.album = buildEnrichmentChange(t1, 'album', c3.tags.album);
          }
        }
      }
      g.versions.delete('t1');
    }
    if (params.get('clear') === '1') {
      g.proposals.clear();
      g.statusByTrack.clear();
      g.searchJobs.clear();
      g.undo.clear();
    }
    if (params.has('global')) {
      const mode = params.get('global');
      g.autoEnabled = true;
      g.audioRecognitionEnabled = true;
      g.inheritUserKey = mode !== 'disabled';
      g.globalUserKeyConfigured = !['no_key', 'disabled'].includes(mode);
      g.appKeyConfigured = mode !== 'no_appkey';
    }
    if (params.has('auto_enabled')) g.autoEnabled = params.get('auto_enabled') === '1';
    if (params.has('audio_enabled')) {
      g.audioRecognitionEnabled = params.get('audio_enabled') === '1';
    }
    if (params.has('inherit') && !params.has('global')) {
      g.inheritUserKey = params.get('inherit') === '1';
    }
    if (params.has('global_key')) {
      g.globalUserKeyConfigured = params.get('global_key') === '1';
    }
    if (params.has('app_key')) {
      g.appKeyConfigured = params.get('app_key') === '1';
    }
    if (params.has('station_own')) {
      state.station.enrichmentOwnKeyConfigured = params.get('station_own') === '1';
    }
    if (params.has('station_inherit')) {
      state.station.enrichmentInheritKey = params.get('station_inherit') === '1';
    }
    if (params.has('station_auto')) {
      state.station.enrichmentAutoEnabled = params.get('station_auto') === '1';
    }
    if (params.has('station_audio')) {
      state.station.enrichmentAudioEnabled = params.get('station_audio') === '1';
    }
    if (params.has('acoustid_state')) {
      const value = params.get('acoustid_state');
      g.acoustidProvider = value
        ? {
            state: value,
            code: params.get('acoustid_code') || null,
            category: params.get('acoustid_category') || null,
            updated_at: nowIso(),
            last_success_at: params.get('acoustid_state') === 'ok' ? nowIso() : null,
          }
        : { state: null, code: null, category: null };
    }
    if (params.has('search')) {
      const outcome = params.get('search');
      g.searchOutcome = ['proposal', 'no_match', 'error'].includes(outcome) ? outcome : 'proposal';
    }
    if (params.has('search_delay_ms')) {
      const value = Number(params.get('search_delay_ms'));
      g.searchDelayMs = Number.isFinite(value) && value >= 0 ? value : 0;
    }
    if (params.has('apply_fail')) {
      const value = params.get('apply_fail');
      g.applyFailure = ['stale_conflict', 'cover_unavailable', 'error'].includes(value)
        ? value
        : null;
    }
    if (params.has('cover_fail')) {
      const value = params.get('cover_fail');
      if (!value) g.coverFailIds.clear();
      else value.split(',').filter(Boolean).forEach((id) => g.coverFailIds.add(id));
    }
    if (params.has('fail_cover_once')) {
      if (params.get('fail_cover_once') === '1') g.applyFailure = 'cover_unavailable';
    }
    if (params.has('undo')) {
      const trackId = params.get('undo') || 't1';
      const track = byId.get(trackId);
      if (track) {
        if (params.get('undo') === '0') {
          g.undo.delete(trackId);
        } else {
          const firstTitle = track.title;
          const nextTitle = `${firstTitle} (авто)`;
          track.title = nextTitle;
          track.updated_at = nowIso();
          g.undo.set(trackId, {
            fields: { title: { before: firstTitle, after: nextTitle } },
            cover: null,
          });
        }
      }
    }
    return json(res, 200, {
      ok: true,
      proposals: Array.from(g.proposals.keys()),
      global: enrichmentViewForGlobal(),
      station: stationEnrichmentView(state.station),
      versions: Object.fromEntries(g.versions),
    });
  }
  if (route === '/api/mock/c') {
    const params = url.searchParams;
    const map = {
      config_runtime_apply: 'configRuntimeApply',
      defaults_apply: 'defaultsApply',
      anu_apply: 'anuApply',
      restore_runtime: 'restoreRuntime',
      restore_push: 'restorePush',
      mode_sync: 'modeSync',
      override_sync: 'overrideSync',
      schedule_sync: 'scheduleSync',
      rotation_sync: 'rotationSync',
      config_apply: 'configApply',
      effective_apply: 'effectiveApply',
    };
    for (const [param, key] of Object.entries(map)) {
      if (!params.has(param)) continue;
      const value = params.get(param);
      state.mockC[key] = value === '' || value === 'null' || value === 'none' ? null : value;
    }
    if (params.has('min_reserve_bytes')) {
      const value = Number(params.get('min_reserve_bytes'));
      state.mockC.minReserveBytes = Number.isFinite(value) && value >= 0 ? Math.trunc(value) : null;
    }
    if (params.has('rotation_reset')) {
      state.rotation = { mode: 'sequential', items: [], revision: 1 };
    }
    if (params.has('backup_hold')) {
      state.mockC.backupHold = params.get('backup_hold') === '1';
    }
    if (params.has('delete_sync_fail')) {
      state.mockC.deleteSyncFail = params.get('delete_sync_fail') === '1';
    }
    if (params.has('shared_delete')) {
      state.mockC.sharedDelete = params.get('shared_delete') === '1';
    }
    if (params.has('station_delete_delay_ms')) {
      const value = Number(params.get('station_delete_delay_ms'));
      state.stationDeleteDelayMs = Number.isFinite(value) && value >= 0 ? Math.trunc(value) : 0;
    }
    if (params.has('station_delete_mode')) {
      const mode = params.get('station_delete_mode');
      state.stationDeleteMode = [
        'ok',
        'incomplete',
        'tombstone',
        'error',
        'conflict',
        'timeout',
        'timeout_finish',
      ].includes(mode)
        ? mode
        : 'ok';
    }
    return json(res, 200, {
      mockC: state.mockC,
      rotation: rotationPayload(),
      station_delete: {
        mode: state.stationDeleteMode,
        delay_ms: state.stationDeleteDelayMs,
      },
    });
  }
  if (route === '/api/mock/station-create-log') {
    return json(res, 200, { requests: state.stationCreateLog });
  }
  if (route === '/api/mock/set-user') {
    const username = url.searchParams.get('username') || 'owner';
    const role = url.searchParams.get('role') === 'admin' ? 'admin' : 'owner';
    const stationsParam = url.searchParams.get('stations');
    const stationSlugs = stationsParam === null
      ? undefined
      : stationsParam.split(',').map((slug) => slug.trim()).filter(Boolean);
    state.mockUser = role === 'owner'
      ? { id: 'acc_owner', username: username === 'owner' ? 'owner' : username, role: 'owner', can_create: true }
      : {
          id: 'acc_admin',
          username,
          role: 'admin',
          can_create: url.searchParams.get('can_create') === '1',
          ...(stationSlugs !== undefined ? { station_slugs: stationSlugs } : {}),
        };
    return json(res, 200, { user: state.mockUser });
  }
  if (route === '/api/mock/empty-stations') {
    if (url.searchParams.get('empty') === '0') {
      state.deletedStationIds = [];
    } else {
      state.deletedStationIds = allStations().map((station) => station.id);
    }
    return json(res, 200, { ok: true });
  }
  if (route === '/api/mock/station-extra') {
    const params = url.searchParams;
    const slug = params.get('slug') || 'second-radio';
    let station = state.extraStations.find((item) => item.slug === slug);
    if (params.get('remove') === '1') {
      state.extraStations = state.extraStations.filter((item) => item.slug !== slug);
      return json(res, 200, { stations: allStations().map((station) => publicStationPayload(station)) });
    }
    if (!station) {
      station = {
        id: `st_${slug.replace(/[^a-z0-9]/g, '').slice(0, 12)}`,
        slug,
        name: params.get('name') || 'Второе радио',
        description: params.get('description') || 'Тихий второй эфир',
        genre: 'Ambient',
        stream_name: null,
        icon: params.get('icon') || 'Waves',
        color: params.get('color') || '#8ED6E8',
        visible: true,
        order_index: allStations().length,
        revision: 1,
        bitrate_override: null,
        timezone_override: null,
        transition_override: null,
        anu_mode: 'inherit',
        anu_key: null,
        anu_last_check_at: null,
        anu_last_error: null,
        last_used_source: null,
        last_used_at: null,
        default_playlist_id: '',
        desired: 'stopped',
        status: 'off',
        reason: 'stopped_by_owner',
        localTracks: [],
        mode: 'playlist',
        selectedPlaylistId: 'library',
        programPlaylistId: 'library',
        effectivePlaylistId: 'library',
        queue: [],
        queueRevision: 0,
        historyRevision: 0,
        appliedRevision: 1,
      };
      ensureStationRuntime(station, 'stopped');
      state.extraStations.push(station);
    }
    if (params.has('visible')) station.visible = params.get('visible') !== '0';
    if (params.has('desired')) {
      station.desired = params.get('desired') === 'playing' ? 'playing' : 'stopped';
      station.status = station.desired === 'playing' ? 'on_air' : 'off';
      station.reason = station.desired === 'playing' ? 'playing' : 'stopped_by_owner';
      station.revision = (station.revision || 1) + 1;
      station.appliedRevision = station.revision;
    }
    if (params.has('name')) station.name = params.get('name');
    if (params.has('description')) station.description = params.get('description');
    if (params.has('icon')) station.icon = params.get('icon');
    if (params.has('color')) station.color = params.get('color');
    if (params.has('track')) station.trackTitle = params.get('track') || null;
    if (params.has('track_artist')) station.trackArtist = params.get('track_artist') || null;
    if (params.has('cover')) station.cover = params.get('cover') === '1';
    if (params.has('history')) station.historyTitle = params.get('history') || null;
    return json(res, 200, { stations: allStations().map((item) => publicStationPayload(item, req)) });
  }
  if (route === '/api/mock/accounts/reset') {
    state.mockAccounts = [];
    state.invitations = [];
    state.passwordResets = [];
    return json(res, 200, { ok: true });
  }
  if (route === '/api/mock/randomness-log') {
    return json(res, 200, { requests: stateRandomness.requests });
  }
  if (route === '/api/mock/randomness') {
    const params = url.searchParams;
    if (params.get('reset') === '1') resetRandomness();
    if (params.has('configured')) {
      stateRandomness.sources.anu.configured = params.get('configured') === '1';
    }
    if (params.has('secret')) stateRandomness.secret = params.get('secret') || null;
    if (params.has('state')) {
      stateRandomness.sources.anu.state = params.get('state') || 'not_configured';
    }
    if (params.has('availability')) {
      const value = params.get('availability');
      stateRandomness.availabilityOverride =
        value === '' || value === 'null' || value === 'none' ? null : value;
    }
    if (params.has('key_status') || params.has('key_state')) {
      const value = params.get('key_status') ?? params.get('key_state');
      stateRandomness.keyStatusOverride =
        value === '' || value === 'null' || value === 'none' ? null : value;
    }
    if (params.has('lfdr_state')) {
      stateRandomness.sources.lfdr.state = params.get('lfdr_state') || 'connected';
      stateRandomness.sources.lfdr.availability =
        stateRandomness.sources.lfdr.state === 'connected'
          ? 'active_connected'
          : stateRandomness.sources.lfdr.configured
            ? 'unknown'
            : 'not_configured';
    }
    if (params.has('lfdr_availability')) {
      stateRandomness.sources.lfdr.availability = params.get('lfdr_availability') || null;
    }
    if (params.has('last_source')) {
      const source = params.get('last_source');
      stateRandomness.last_used.source =
        source === 'anu' || source === 'lfdr' || source === 'local' ? source : null;
    }
    if (params.has('station_last_source')) {
      const source = params.get('station_last_source');
      state.station.last_used_source =
        source === 'anu' || source === 'lfdr' || source === 'local' ? source : null;
    }
    if (params.has('station_last_at')) {
      const value = params.get('station_last_at');
      state.station.last_used_at = value === 'null' || value === '' ? null : value;
    }
    if (params.has('last_used_at')) {
      const value = params.get('last_used_at');
      stateRandomness.last_used.at = value === 'null' || value === '' ? null : value;
    }
    if (params.has('last_error')) {
      const category = params.get('last_error');
      stateRandomness.last_error.category = category || null;
      stateRandomness.last_error.source = category ? 'anu' : null;
      stateRandomness.last_error.at = category ? nowIso() : null;
      stateRandomness.sources.anu.last_error = category || null;
      stateRandomness.sources.anu.last_error_at = category ? nowIso() : null;
    }
    if (params.has('checked_at')) {
      const value = params.get('checked_at');
      stateRandomness.sources.anu.last_success_at =
        value === 'null' || value === '' ? null : value === 'now' ? nowIso() : value;
    }
    if (params.has('buffered_bytes')) {
      stateRandomness.sources.anu.buffered_bytes = Math.max(
        0,
        Number(params.get('buffered_bytes') || 0),
      );
    }
    if (params.has('active_source')) {
      const source = params.get('active_source');
      stateRandomness.active_source =
        source === 'anu' || source === 'lfdr' ? source : null;
    }
    if (params.has('delay_ms')) {
      stateRandomness.delayMs = Math.max(0, Number(params.get('delay_ms') || 0));
    }
    if (params.has('check_cached')) {
      stateRandomness.checkCached = params.get('check_cached') === '1';
    }
    if (params.get('quota') === 'none') {
      stateRandomness.quota = null;
    } else if (
      params.has('quota_limit') ||
      params.has('quota_used') ||
      params.has('quota_remaining') ||
      params.has('quota_month') ||
      params.has('quota_reset_at') ||
      params.has('quota_period_start') ||
      params.has('quota_scope') ||
      params.has('quota_scope_mode') ||
      params.has('quota_shared') ||
      params.has('quota_authoritative')
    ) {
      const current = stateRandomness.quota || defaultMockQuota();
      const limit = params.has('quota_limit')
        ? Number(params.get('quota_limit'))
        : current.limit ?? 100;
      const used = params.has('quota_used')
        ? Number(params.get('quota_used'))
        : current.used ?? 0;
      const quota = {
        ...current,
        limit,
        used,
        remaining: params.has('quota_remaining')
          ? Number(params.get('quota_remaining'))
          : Math.max(0, limit - used),
        month: params.get('quota_month') || current.month || '2026-12',
        persisted: params.get('quota_persisted') !== '0',
      };
      if (params.has('quota_reset_at')) {
        quota.reset_at = params.get('quota_reset_at') || current.reset_at;
      }
      if (params.has('quota_period_start')) {
        quota.period_start = params.get('quota_period_start') || current.period_start;
      }
      if (params.has('quota_scope')) quota.scope = params.get('quota_scope') || 'key';
      if (params.has('quota_scope_mode')) quota.scope_mode = params.get('quota_scope_mode');
      if (params.has('quota_shared')) quota.shared = params.get('quota_shared') === '1';
      if (params.has('quota_authoritative')) {
        quota.authoritative = params.get('quota_authoritative') === '1';
      }
      delete quota.fill_ratio;
      delete quota.fill_percent;
      stateRandomness.quota = finalizeMockQuota(quota);
    }
    return json(res, 200, randomnessPayload());
  }
  if (route === '/api/mock/disk') {
    if (url.searchParams.get('reset') === '1') stateMedia.disk = defaultDiskState();
    const numberParam = (name, key) => {
      if (!url.searchParams.has(name)) return;
      const value = Number(url.searchParams.get(name));
      if (Number.isFinite(value) && value >= 0) stateMedia.disk[key] = Math.trunc(value);
    };
    numberParam('total', 'totalBytes');
    numberParam('used', 'usedBytes');
    numberParam('free', 'freeBytes');
    numberParam('reserved', 'reservedBytes');
    numberParam('system_reserve', 'systemReserveBytes');
    if (url.searchParams.has('reserve')) {
      numberParam('reserve', 'systemReserveBytes');
      stateMedia.disk.reservePersisted = true;
    }
    if (url.searchParams.has('available')) {
      const available = Number(url.searchParams.get('available'));
      stateMedia.disk.availableOverride = Number.isFinite(available) && available >= 0 ? Math.trunc(available) : null;
    }
    if (url.searchParams.has('fail')) stateMedia.disk.fail = url.searchParams.get('fail') === '1';
    if (url.searchParams.has('upload_507')) stateMedia.disk.upload507 = url.searchParams.get('upload_507') === '1';
    if (url.searchParams.has('upload_507_middleware')) {
      stateMedia.disk.upload507Middleware = url.searchParams.get('upload_507_middleware') === '1';
    }
    if (url.searchParams.has('upload_delay_ms')) {
      const delay = Number(url.searchParams.get('upload_delay_ms'));
      stateMedia.disk.uploadDelayMs = Number.isFinite(delay) && delay >= 0 ? Math.trunc(delay) : 0;
    }
    return json(res, 200, {
      disk: stateMedia.disk,
      status: stateMedia.disk.fail ? null : stationDiskPayload(),
      platform: platformDiskPayload(),
      settings: platformDiskSettingsPayload(),
    });
  }
  if (route === '/api/mock/upload-attempts') {
    return json(res, 200, { attempts: stateMedia.uploadAttempts });
  }
  if (route === '/api/mock/replace-stale') {
    stateMedia.replaceStaleOnce = url.searchParams.get('on') === '1';
    return json(res, 200, { stale: stateMedia.replaceStaleOnce });
  }
  if (route === '/api/mock/no-target') {
    stateMedia.noTargetOnce = url.searchParams.get('on') === '1';
    return json(res, 200, { no_target: stateMedia.noTargetOnce });
  }
  if (route === '/api/mock/replace-fail') {
    stateMedia.replaceFailOnce = url.searchParams.get('on') === '1';
    stateMedia.replaceFailAttempt = Number(url.searchParams.get('attempt') || 0);
    stateMedia.replaceAttempts = 0;
    return json(res, 200, {
      fail: stateMedia.replaceFailOnce,
      attempt: stateMedia.replaceFailAttempt,
    });
  }
  if (route === '/api/mock/override') {
    if (url.searchParams.get('on') === '1') {
      const playlistId = url.searchParams.get('playlist') || 'p2';
      const playlist = state.playlists[playlistId];
      state.overrideInfo = {
        playlist_id: playlistId,
        name: playlist?.name ?? 'Временный плейлист',
        requested_at: nowIso(),
        until: nowIso(3600 * 1000),
      };
      state.revision += 1;
    } else {
      state.overrideInfo = null;
      state.revision += 1;
    }
    return json(res, 200, { override: overridePayload() });
  }
  if (route === '/api/mock/station') {
    const desired = url.searchParams.get('desired');
    if (desired === 'playing' || desired === 'stopped') {
      state.desired = desired;
      state.reason = desired === 'playing' ? 'playing' : 'stopped_by_owner';
      state.revision += 1;
    }
    // Переходы статуса станции: по умолчанию ревизия не меняется, чтобы
    // e2e доказывал потребление SSE-снимка, а не поллинга админского state.
    const status = url.searchParams.get('status');
    if (status) {
      state.status = status;
      const reason = url.searchParams.get('reason');
      if (reason) state.reason = reason;
      if (url.searchParams.get('bump') === '1') state.revision += 1;
      if (status === 'on_air') confirmActiveMockOperation('on_air');
      if (status === 'off') confirmActiveMockOperation('stopped');
    }
    if (url.searchParams.has('last_error')) {
      state.settings.engine_last_error = url.searchParams.get('last_error') || '';
    }
    if (url.searchParams.has('last_error_id')) {
      state.lastErrorId = url.searchParams.get('last_error_id') || null;
    }
    if (url.searchParams.has('last_error_correlation_id')) {
      state.lastErrorCorrelationId =
        url.searchParams.get('last_error_correlation_id') || null;
    }
    if (url.searchParams.has('service_state')) {
      state.liquidsoapServiceState = url.searchParams.get('service_state') || null;
    }
    if (url.searchParams.has('service_state_label')) {
      state.liquidsoapServiceStateLabel =
        url.searchParams.get('service_state_label') || null;
    }
    return json(res, 200, { state: stationStatePayload() });
  }
  if (route === '/api/mock/operation') {
    const params = url.searchParams;
    if (params.get('clear') === '1') {
      state.activeOperation = null;
      state.lastOperation = null;
      return json(res, 200, { operation: null });
    }
    const phase = params.get('phase') || 'preparing_queue';
    const existingId = params.get('id') || state.activeOperation?.operation_id || null;
    if (existingId && state.activeOperation?.operation_id === existingId) {
      const op = state.activeOperation;
      op.phase = phase;
      op.updated_at = nowIso();
      if (params.has('kind')) op.kind = params.get('kind');
      if (params.has('outcome')) op.outcome = params.get('outcome');
      if (params.get('message') || params.get('code') || params.get('error_id')) {
        op.error = {
          code: params.get('code') || 'engine_error',
          message: params.get('message') || 'Не удалось выполнить операцию эфира.',
          retryable: params.get('retryable') !== '0',
          error_id: params.get('error_id') || null,
          correlation_id: params.get('correlation_id') || null,
        };
      }
      if (phase === 'confirmed' || phase === 'failed') {
        op.completed_at = nowIso();
        state.lastOperation = { ...op };
        state.activeOperation = null;
      } else {
        state.lastOperation = { ...op };
      }
    } else {
      const op = startMockOperation(params.get('kind') || 'start', {
        operation_id: existingId || params.get('id'),
        phase,
        desired: params.get('desired') || (phase === 'confirmed' && params.get('kind') === 'stop' ? 'stopped' : state.desired),
        playlist_id: params.get('playlist_id') || null,
        playlist_mode: params.get('playlist_mode') || null,
      });
      if (phase === 'failed' || params.get('message') || params.get('code')) {
        op.error = {
          code: params.get('code') || 'engine_error',
          message: params.get('message') || 'Не удалось выполнить операцию эфира.',
          retryable: params.get('retryable') !== '0',
          error_id: params.get('error_id') || null,
          correlation_id: params.get('correlation_id') || null,
        };
      }
      if (phase === 'confirmed' || phase === 'failed') {
        op.completed_at = nowIso();
        state.lastOperation = { ...op };
        state.activeOperation = null;
      }
    }
    if (params.get('bump') === '1') state.revision += 1;
    return json(res, 200, { state: stationStatePayload(), station: stationRuntimePayload(req) });
  }
  if (route === '/api/mock/revision' || route === '/api/mock/rollback-revision') {
    const raw = url.searchParams.get('value') ?? url.searchParams.get('revision');
    const value = raw === null ? NaN : Number(raw);
    if (!Number.isInteger(value) || value < 0) {
      return json(res, 400, { detail: { code: 'invalid_revision', message: 'Укажите неотрицательную ревизию' } });
    }
    state.revision = value;
    if (state.appliedRevision > value) state.appliedRevision = value;
    return json(res, 200, { state: stationStatePayload() });
  }
  if (route === '/api/mock/program') {
    const playlistId = url.searchParams.get('playlist') || 'p1';
    const mode = url.searchParams.get('mode') === 'auto' ? 'auto' : 'playlist';
    state.mode = mode;
    state.selectedPlaylistId = playlistId;
    state.effectivePlaylistId = playlistId;
    state.programPlaylistId = playlistId;
    state.pendingSource = null;
    state.revision += 1;
    return json(res, 200, { state: stationStatePayload() });
  }
  if (route === '/api/mock/rotation-repeat') {
    state.rotationRepeat = url.searchParams.get('on') === '1';
    state.revision += 1;
    return json(res, 200, { rotation: state.rotationRepeat });
  }
  if (route === '/api/mock/delay') {
    state.delayMs = Math.max(0, Number(url.searchParams.get('ms') || 0));
    return json(res, 200, { delay: state.delayMs });
  }
  if (route === '/api/mock/audio-delay') {
    state.audioDelayMs = Math.max(0, Number(url.searchParams.get('ms') || 0));
    return json(res, 200, { delay: state.audioDelayMs });
  }
  if (route === '/api/mock/sync-pending') {
    state.pendingSyncOnAdd = url.searchParams.get('on') === '1';
    return json(res, 200, { pending: state.pendingSyncOnAdd });
  }
  if (route === '/api/mock/sync-complete') {
    state.pendingSyncOnAdd = false;
    state.appliedRevision = state.revision;
    state.queueRevision += 1;
    return json(res, 200, { state: stationStatePayload() });
  }
  if (route === '/api/mock/origins') {
    state.demoOrigins = true;
    return json(res, 200, { origins: currentDemoOrigins() });
  }
  if (route === '/api/mock/primary') {
    const hostname = url.searchParams.get('host');
    if (!demoOrigins.some((entry) => new URL(entry.origin).hostname === hostname)) {
      return json(res, 400, { error: 'unknown_origin' });
    }
    state.demoOrigins = true;
    state.demoPrimary = hostname;
    state.revision += 1;
    return json(res, 200, { origins: currentDemoOrigins() });
  }
  if (route === '/api/mock/advance') {
    const next = state.queue.shift();
    if (next) {
      state.currentTrackId = next.trackId;
      state.startedAt = nowIso();
      if (state.pendingSource) {
        state.mode = state.pendingSource.mode;
        state.selectedPlaylistId = state.pendingSource.playlist_id;
        state.effectivePlaylistId = state.pendingSource.playlist_id;
        state.programPlaylistId = state.pendingSource.playlist_id;
        state.pendingSource = null;
      }
      state.currentSource = next.manual ? manualSourcePayload() : effectiveSourcePayload();
      state.queueRevision += 1;
      state.historyRevision += 1;
      state.revision += 1;
      state.appliedRevision = state.revision;
    }
    return json(res, 200, { ok: true, state: stationStatePayload() });
  }
  if (route === '/api/mock/queue') {
    const idsRaw = url.searchParams.has('ids') ? url.searchParams.get('ids') : 't2,t3,t4,t5';
    state.queue = (idsRaw || '')
      .split(',')
      .filter(Boolean)
      .map((trackId, index) => ({
        id: `pos-${index + 2}`,
        trackId,
        manual: false,
        prepared: index < 2,
      }));
    state.queueRevision += 1;
    return json(res, 200, { queue: queuePayload() });
  }
  if (route === '/api/mock/queue-race') {
    state.queueRaceOnce = url.searchParams.get('on') === '1';
    return json(res, 200, { race: state.queueRaceOnce });
  }
  if (route === '/api/mock/runtime') {
    const params = url.searchParams;
    if (params.has('audio')) state.audioReality = params.get('audio') !== '0';
    if (params.has('recovery_pending')) {
      state.recoveryPending = params.get('recovery_pending') === '1';
    }
    if (params.has('recovery_blocked')) {
      state.recoveryBlocked = params.get('recovery_blocked') === '1';
    }
    if (params.has('source_has_tracks')) {
      state.sourceHasTracks = params.get('source_has_tracks') !== '0';
    }
    state.queueRevision += 1;
    return json(res, 200, { ok: true });
  }
  if (route === '/api/mock/restart-mode') {
    const params = url.searchParams;
    if (params.has('hold')) state.restartHold = params.get('hold') === '1';
    if (params.has('fail')) state.restartFail = params.get('fail') === '1';
    if (params.has('delay')) state.restartDelayMs = Math.max(0, Number(params.get('delay') || 0));
    return json(res, 200, { hold: state.restartHold, fail: state.restartFail, delay: state.restartDelayMs });
  }
  if (route === '/api/mock/restart-complete') {
    const status = url.searchParams.get('status') === 'failed' ? 'failed' : 'completed';
    const id = url.searchParams.get('operation_id') || state.platformOperation?.operation_id;
    const op = id ? state.operations[id] : null;
    if (!op) return json(res, 404, { detail: { code: 'operation_not_found', message: 'Операция не найдена' } });
    op.status = status;
    op.current_step = status === 'failed' ? 'failed' : 'completed';
    op.finished_at = nowIso();
    if (status === 'failed') {
      op.error = 'Не удалось перезапустить часть служб радиостанции.';
      op.error_id = 'err_restart_mock_1';
    }
    state.platformOperation = { ...op };
    state.operations[op.operation_id] = state.platformOperation;
    return json(res, 200, state.platformOperation);
  }
  if (route === '/api/mock/pending-source') {
    const playlistId = url.searchParams.get('playlist');
    if (!playlistId) {
      state.pendingSource = null;
    } else {
      state.pendingSource = { playlist_id: playlistId, mode: 'playlist', requested_at: nowIso() };
    }
    state.revision += 1;
    return json(res, 200, { state: stationStatePayload() });
  }
  if (route === '/api/mock/station-services') {
    const params = url.searchParams;
    if (params.has('backend')) state.stationServiceStatus.backend = params.get('backend');
    if (params.has('engine')) state.stationServiceStatus.engine = params.get('engine');
    if (params.has('maintenance')) {
      state.stationServiceStatus.maintenance = params.get('maintenance') === '1';
      state.stationServiceStatus.maintenance_state = state.stationServiceStatus.maintenance ? 'maintenance' : 'normal';
      state.stationServiceStatus.maintenance_since = state.stationServiceStatus.maintenance ? nowIso() : null;
      state.stationServiceStatus.maintenance_reason = state.stationServiceStatus.maintenance ? 'owner_service_stop' : null;
    }
    state.revision += 1;
    return json(res, 200, { ok: true, services: platformServicesPayload() });
  }
  if (route === '/api/mock/remainder') {
    const params = url.searchParams;
    if (params.has('append')) {
      for (const trackId of (params.get('append') || '').split(',').filter(Boolean)) {
        if (byId.has(trackId) && !state.remainderIds.includes(trackId)) {
          state.remainderIds.push(trackId);
        }
      }
    }
    if (params.has('count')) {
      const count = Math.max(0, Number(params.get('count')) || 0);
      state.remainderIds = Array.from({ length: count }, (_, index) => `r${index + 1}`);
    }
    if (params.get('reset') === '1') {
      state.remainderIds = tracks.slice(20, 90).map((track) => track.id);
    }
    if (params.has('fail_at')) {
      const value = params.get('fail_at');
      state.remainderFailAt = value === '' || value === 'null' ? null : Number(value);
    }
    state.queueRevision += 1;
    return json(res, 200, { remainder: remainderPayload(0, 50) });
  }
  if (route === '/mock-cover.svg') {
    res.writeHead(200, { 'Content-Type': 'image/svg+xml' });
    return res.end(coverSvg);
  }

  if (route === '/api/auth/me') {
    if (!isAuth(req)) return json(res, 200, { authenticated: false });
    return json(res, 200, {
      authenticated: true,
      csrf_token: 'csrf-test',
      user: state.mockUser,
      stations: accessibleStations().map((station) => ({ id: station.id, slug: station.slug, name: station.name })),
    });
  }
  if (route === '/api/auth/login' && req.method === 'POST') {
    const body = await readBody(req);
    const username = String(body.username || '').trim();
    const password = String(body.password || '');
    if (!username || !password) {
      return json(res, 400, { detail: { code: 'invalid_body', message: 'Введите логин и пароль' } });
    }
    if (password === 'wrong-password') {
      return json(res, 401, { detail: { code: 'invalid_credentials', message: 'Неверный логин или пароль' } });
    }
    const existing = (state.mockAccounts || []).find(
      (account) => String(account.username || '').toLowerCase() === username.toLowerCase(),
    );
    if (existing) {
      if (existing.blocked_at) {
        return json(res, 401, { detail: { code: 'invalid_credentials', message: 'Неверный логин или пароль' } });
      }
      if (existing.password && password !== existing.password) {
        return json(res, 401, { detail: { code: 'invalid_credentials', message: 'Неверный логин или пароль' } });
      }
      state.mockUser = {
        id: existing.id,
        username: existing.username,
        role: existing.role || 'admin',
        can_create: Boolean(existing.can_create),
        station_slugs: (existing.stations || []).map((station) => station.slug).filter(Boolean),
        revision: Number(existing.revision || 1),
      };
    } else if (state.mockUser.username.toLowerCase() === username.toLowerCase() && state.mockUser.blocked_at) {
      return json(res, 401, { detail: { code: 'invalid_credentials', message: 'Неверный логин или пароль' } });
    } else {
      state.mockUser = username === 'admin'
        ? { id: 'acc_admin', username: 'admin', role: 'admin', can_create: false }
        : { id: 'acc_owner', username, role: 'owner', can_create: true };
    }
    res.setHeader('Set-Cookie', 'mock_session=1; Path=/; HttpOnly; SameSite=Lax');
    const stations = state.mockUser.role === 'owner'
      ? allStations()
      : allStations().filter((station) => (state.mockUser.station_slugs || []).includes(station.slug));
    return json(res, 200, {
      ok: true,
      csrf_token: 'csrf-test',
      user: state.mockUser,
      stations: stations.map((station) => ({ id: station.id, slug: station.slug, name: station.name })),
    });
  }
  if (route === '/api/auth/logout') {
    res.setHeader('Set-Cookie', 'mock_session=; Path=/; Max-Age=0');
    return json(res, 200, { ok: true });
  }
  if (route === '/api/auth/change-password' || route === '/api/auth/password') {
    const body = await readBody(req);
    const current = String(body.current_password ?? body.current ?? '');
    if (current === 'wrong-current') {
      return json(res, 400, { detail: { code: 'invalid_credentials', message: 'Неверный текущий пароль' } });
    }
    return json(res, 200, { ok: true });
  }

  const inviteGet = route.match(/^\/api\/invitations\/([^/]+)$/);
  if (inviteGet && req.method === 'GET') {
    const invitation = state.invitations.find((item) => item.token === decodeURIComponent(inviteGet[1]));
    if (!invitation) return json(res, 404, { detail: { code: 'invitation_not_found', message: 'Приглашение недействительно' } });
    const payload = invitationPayload(invitation);
    if (payload.state !== 'pending') {
      return json(res, 410, { detail: { code: `invitation_${payload.state}`, message: 'Приглашение недействительно' } });
    }
    const stations = payload.stations.map((station) => ({ id: station.id, slug: station.slug, name: station.name }));
    return json(res, 200, {
      valid: true,
      stations,
      can_create: payload.can_create,
      expires_at: payload.expires_at,
    });
  }
  const inviteAccept = route.match(/^\/api\/invitations\/([^/]+)\/accept$/);
  if (inviteAccept && req.method === 'POST') {
    const invitation = state.invitations.find((item) => item.token === decodeURIComponent(inviteAccept[1]));
    if (!invitation) return json(res, 404, { detail: { code: 'invitation_not_found', message: 'Приглашение недействительно' } });
    const payload = invitationPayload(invitation);
    if (payload.state !== 'pending') {
      return json(res, 410, { detail: { code: `invitation_${payload.state}`, message: 'Приглашение недействительно' } });
    }
    const body = await readBody(req);
    const username = String(body.username || '').trim();
    const password = String(body.password || '');
    if (!username || password.length < 8) {
      return json(res, 400, { detail: { code: 'invalid_body', message: 'Проверьте логин и пароль' } });
    }
    const lower = username.toLowerCase();
    if (
      state.mockAccounts.some((account) => String(account.username || '').toLowerCase() === lower) ||
      String(state.mockUser.username || '').toLowerCase() === lower
    ) {
      return json(res, 409, { detail: { code: 'username_taken', message: 'Этот логин уже занят' } });
    }
    invitation.accepted_at = nowIso();
    const account = {
      id: `acc_${state.mockAccounts.length + 1}`,
      username,
      password,
      role: 'admin',
      can_create: payload.can_create,
      stations: payload.stations,
      station_slugs: payload.stations.map((station) => station.slug).filter(Boolean),
      blocked_at: null,
      revision: 1,
      created_at: nowIso(),
    };
    state.mockAccounts.push(account);
    state.mockUser = {
      id: account.id,
      username: account.username,
      role: 'admin',
      can_create: account.can_create,
      station_slugs: account.station_slugs,
    };
    res.setHeader('Set-Cookie', 'mock_session=1; Path=/; HttpOnly; SameSite=Lax');
    return json(res, 200, { ok: true, user: state.mockUser, csrf_token: 'csrf-test' });
  }

  const resetGet = route.match(/^\/api\/password-reset\/([^/]+)$/);
  if (resetGet && req.method === 'GET') {
    const reset = state.passwordResets.find((item) => item.token === decodeURIComponent(resetGet[1]));
    if (!reset) return json(res, 404, { detail: { code: 'reset_not_found', message: 'Ссылка недействительна' } });
    if (reset.used_at || new Date(reset.expires_at).getTime() <= Date.now()) {
      return json(res, 410, { detail: { code: 'reset_expired', message: 'Ссылка недействительна' } });
    }
    return json(res, 200, { valid: true, username: reset.username, expires_at: reset.expires_at });
  }
  if (resetGet && req.method === 'POST') {
    const reset = state.passwordResets.find((item) => item.token === decodeURIComponent(resetGet[1]));
    if (!reset) return json(res, 404, { detail: { code: 'reset_not_found', message: 'Ссылка недействительна' } });
    if (reset.used_at || new Date(reset.expires_at).getTime() <= Date.now()) {
      return json(res, 410, { detail: { code: 'reset_expired', message: 'Ссылка недействительна' } });
    }
    const body = await readBody(req);
    const next = String(body.password ?? body.new_password ?? '');
    if (next.length < 8) {
      return json(res, 400, { detail: { code: 'weak_password', message: 'Пароль должен содержать минимум 8 символов' } });
    }
    reset.used_at = nowIso();
    return json(res, 200, { ok: true });
  }

  if (route === '/api/public/stations' && req.method === 'GET') {
    return json(res, 200, {
      stations: allStations()
        .filter((station) => station.visible !== false)
        .map((station) => publicStationPayload(station, req)),
      ...(state.demoOrigins ? originPoolPayload() : {}),
    });
  }
  const publicStationMatch = route.match(/^\/api\/public\/stations\/([^/]+)$/);
  if (publicStationMatch && req.method === 'GET') {
    const station = findStation(decodeURIComponent(publicStationMatch[1]));
    if (!station) return json(res, 404, { detail: { code: 'station_not_found', message: 'Станция не найдена' } });
    return json(res, 200, publicStationPayload(station, req));
  }
  const publicNowMatch = route.match(/^\/api\/public\/stations\/([^/]+)\/now-playing$/);
  if (publicNowMatch && req.method === 'GET') {
    const payload = nowPlayingForSlug(req, decodeURIComponent(publicNowMatch[1]));
    if (!payload) return json(res, 404, { detail: { code: 'station_not_found', message: 'Станция не найдена' } });
    return json(res, 200, payload);
  }
  const publicEventsMatch = route.match(/^\/api\/public\/stations\/([^/]+)\/events$/);
  if (publicEventsMatch) {
    const slug = decodeURIComponent(publicEventsMatch[1]);
    if (!findStation(slug)) return json(res, 404, { detail: { code: 'station_not_found', message: 'Станция не найдена' } });
    res.writeHead(200, {
      'Content-Type': 'text/event-stream; charset=utf-8',
      'Cache-Control': 'no-cache',
      Connection: 'keep-alive',
    });
    const send = () => {
      if (!findStation(slug)) {
        clearInterval(timer);
        try {
          res.end();
        } catch {
          /* closed */
        }
        return;
      }
      try {
        res.write(`data: ${JSON.stringify(nowPlayingForSlug(req, slug))}\n\n`);
      } catch {
        /* closed */
      }
    };
    send();
    const timer = setInterval(send, 1000);
    req.on('close', () => clearInterval(timer));
    return;
  }
  const publicHistoryMatch = route.match(/^\/api\/public\/stations\/([^/]+)\/history$/);
  if (publicHistoryMatch && req.method === 'GET') {
    const station = findStation(decodeURIComponent(publicHistoryMatch[1]));
    if (!station) return json(res, 404, { detail: { code: 'station_not_found', message: 'Станция не найдена' } });
    if (!isPrimaryStation(station)) {
      return json(res, 200, {
        items: station.historyTitle
          ? [{
              id: `${station.slug}-history`,
              track_id: null,
              title: station.historyTitle,
              artist: station.trackArtist ?? station.name,
              album: null,
              cover_url: null,
              started_at: '2026-12-15T09:00:00Z',
              ended_at: null,
              source_kind: 'library',
              source_ref: 'library',
            }]
          : [],
      });
    }
    const limit = Math.max(1, Math.min(100, Number(url.searchParams.get('limit')) || 6));
    return json(res, 200, { items: historyPayload().items.slice(0, limit) });
  }
  const publicQueueMatch = route.match(/^\/api\/public\/stations\/([^/]+)\/queue$/);
  if (publicQueueMatch && (req.method === 'GET' || req.method === 'HEAD')) {
    const payload = publicQueuePayload(decodeURIComponent(publicQueueMatch[1]));
    if (!payload) return json(res, 404, { detail: { code: 'station_not_found', message: 'Станция не найдена' } });
    if (req.method === 'HEAD') {
      res.writeHead(200, { 'Content-Type': 'application/json; charset=utf-8', 'Cache-Control': 'no-store' });
      return res.end();
    }
    return json(res, 200, payload);
  }
  const publicCoverMatch = route.match(/^\/api\/public\/stations\/([^/]+)\/cover\/(.+)$/);
  if (publicCoverMatch) {
    res.writeHead(200, { 'Content-Type': 'image/svg+xml' });
    return res.end(coverSvg);
  }

  // Прежние single-station endpoints удалены из 2.0.0; оставлены только в mock для старых e2e.
  if (route === '/api/public/now-playing') return json(res, 200, nowPlayingForSlug(req, state.station.slug) || nowPlaying(req));
  if (route === '/api/public/events') {
    res.writeHead(200, {
      'Content-Type': 'text/event-stream; charset=utf-8',
      'Cache-Control': 'no-cache',
      Connection: 'keep-alive',
    });
    const send = () => {
      try {
        res.write(`data: ${JSON.stringify(nowPlayingForSlug(req, state.station.slug) || nowPlaying(req))}\n\n`);
      } catch {
        /* closed */
      }
    };
    send();
    const timer = setInterval(send, 1000);
    req.on('close', () => clearInterval(timer));
    return;
  }
  if (route === '/api/public/history') return json(res, 200, { items: historyPayload().items.slice(0, 6) });

  if (route.startsWith('/api/platform/')) {
    if (!isAuth(req)) return json(res, 401, { detail: { code: 'auth_required', message: 'Требуется вход' } });
    if (state.mockUser.role !== 'owner') {
      return json(res, 403, { detail: { code: 'forbidden', message: 'Доступно только владельцу' } });
    }
    if (route === '/api/platform/enrichment' && req.method === 'GET') {
      return json(res, 200, platformEnrichmentPayload());
    }
    if (route === '/api/platform/enrichment' && req.method === 'PUT') {
      const body = await readBody(req);
      const g = state.enrichment;
      if (
        body.config_epoch !== undefined &&
        body.config_epoch !== null &&
        String(body.config_epoch) !== String(g.configEpoch)
      ) {
        return json(res, 409, {
          detail: {
            code: 'revision_conflict',
            message: 'Настройки поиска уже изменились. Обновите форму.',
            current: enrichmentViewForGlobal(),
          },
        });
      }
      if ('auto_enabled' in body) g.autoEnabled = Boolean(body.auto_enabled);
      if ('audio_recognition_enabled' in body) {
        g.audioRecognitionEnabled = Boolean(body.audio_recognition_enabled);
      }
      if ('inherit_user_key' in body) g.inheritUserKey = Boolean(body.inherit_user_key);
      g.configEpoch = String(Number(g.configEpoch || 0) + 1);
      return json(res, 200, {
        ...platformEnrichmentPayload(),
        affected_stations: allStations().map((station) => ({
          id: station.id,
          slug: station.slug,
          name: station.name,
        })),
        affected_count: allStations().length,
        apply_results: { status: 'applied', items: [], affected: allStations().length },
      });
    }
    if (route === '/api/platform/enrichment/user-key' && req.method === 'PUT') {
      const body = await readBody(req);
      const key = String(body.user_key ?? body.acoustid_user_key ?? '').trim();
      if (!key) {
        return json(res, 422, {
          detail: {
            code: 'acoustid_key_missing',
            message: 'Введите ключ AcoustID.',
            fields: { user_key: 'Обязательное поле.' },
          },
        });
      }
      state.enrichment.globalUserKeyConfigured = true;
      state.enrichment.configEpoch = String(Number(state.enrichment.configEpoch || 0) + 1);
      return json(res, 200, {
        ...platformEnrichmentPayload(),
        ok: true,
        saved: true,
        affected_stations: allStations().map((station) => ({
          id: station.id,
          slug: station.slug,
          name: station.name,
        })),
        affected_count: allStations().length,
      });
    }
    if (route === '/api/platform/enrichment/user-key' && req.method === 'DELETE') {
      state.enrichment.globalUserKeyConfigured = false;
      state.enrichment.configEpoch = String(Number(state.enrichment.configEpoch || 0) + 1);
      return json(res, 200, {
        ...platformEnrichmentPayload(),
        ok: true,
        deleted: true,
        affected_stations: allStations().map((station) => ({
          id: station.id,
          slug: station.slug,
          name: station.name,
        })),
        affected_count: allStations().length,
      });
    }
    if (route === '/api/platform/enrichment/user-key/check' && req.method === 'POST') {
      const body = await readBody(req);
      const key = String(body.user_key ?? body.acoustid_user_key ?? body.key ?? '').trim();
      return json(res, 200, {
        ok: Boolean(key),
        format_valid: Boolean(key),
        online_checked: false,
        saved: false,
        configured: Boolean(state.enrichment.globalUserKeyConfigured),
        message: key ? 'Формат ключа корректен.' : 'Введите ключ AcoustID.',
      });
    }
    if (route === '/api/platform/defaults' && req.method === 'GET') {
      return json(res, 200, {
        ...state.platformDefaults,
        defaults: { ...state.platformDefaults },
        revision: state.platformDefaults.revision,
        stations: allStations().map((station) => ({
          id: station.id,
          slug: station.slug,
          name: station.name,
          bitrate_override: station.bitrate_override ?? null,
          timezone_override: station.timezone_override ?? null,
          transition_override: station.transition_override ?? null,
        })),
        affected_count: allStations().length,
      });
    }
    if (route === '/api/platform/defaults' && req.method === 'PUT') {
      const body = await readBody(req);
      const next = {
        bitrate: body.bitrate != null ? Number(body.bitrate) : state.platformDefaults.bitrate,
        schedule_timezone: String(body.timezone ?? body.schedule_timezone ?? state.platformDefaults.schedule_timezone),
        default_transition: String(body.transition ?? body.default_transition ?? state.platformDefaults.default_transition),
        revision: state.platformDefaults.revision + 1,
      };
      state.platformDefaults = next;
      state.settings.bitrate = next.bitrate;
      state.settings.timezone = next.schedule_timezone;
      state.settings.default_transition = next.default_transition;
      state.station.revision += 1;
      return json(res, 200, {
        ...next,
        defaults: { ...next },
        changed: ['bitrate', 'schedule_timezone', 'default_transition'],
        ...mockApplyResults(state.mockC.defaultsApply, allStations()),
      });
    }
    if (route === '/api/platform/effective-settings/apply' && req.method === 'POST') {
      const rows = allStations();
      const result = mockApplyResults(state.mockC.effectiveApply || 'applied', rows);
      const applyResults = Array.isArray(result.apply_results) ? result.apply_results : [];
      const appliedStations = applyResults
        .filter((item) => item.applied && !item.error)
        .map((item) => item.slug)
        .filter(Boolean);
      const failed = applyResults
        .filter((item) => !item.applied || item.error)
        .map((item) => ({
          slug: item.slug,
          name: item.name,
          error: item.error ?? 'apply_failed',
        }));
      return json(res, 200, {
        ...result,
        ok: applyResults.length === rows.length && failed.length === 0,
        applied_stations: appliedStations,
        failed,
      });
    }
    if (route === '/api/platform/anu' && req.method === 'GET') {
      return json(res, 200, platformAnuPayload());
    }
    if (route === '/api/platform/anu' && req.method === 'PUT') {
      const body = await readBody(req);
      const key = String(body.api_key || '');
      stateRandomness.requests.push({ method: 'PUT', path: route, has_key: Boolean(key) });
      if (!key) return json(res, 400, { detail: { code: 'invalid_body', message: 'Введите API-ключ' } });
      const outcome = randomnessKeyOutcome(key);
      if (!outcome.ok) return json(res, 422, { detail: { code: outcome.category || 'invalid_key', message: 'ANU отклонил ключ' } });
      stateRandomness.secret = key;
      stateRandomness.sources.anu.configured = true;
      setRandomnessSuccess();
      return json(res, 200, {
        status: platformAnuPayload(),
        ...platformAnuPayload(),
        ...mockApplyResults(state.mockC.anuApply, allStations()),
      });
    }
    if (route === '/api/platform/anu' && req.method === 'DELETE') {
      stateRandomness.secret = null;
      stateRandomness.sources.anu.configured = false;
      stateRandomness.sources.anu.state = 'not_configured';
      stateRandomness.sources.anu.last_error = null;
      return json(res, 200, {
        status: platformAnuPayload(),
        ...platformAnuPayload(),
        ...mockApplyResults(state.mockC.anuApply, allStations()),
      });
    }
    if (route === '/api/platform/anu/check' && req.method === 'POST') {
      const body = await readBody(req);
      const key = String(body.api_key || '');
      stateRandomness.requests.push({ method: 'POST', path: route, has_key: Boolean(key) });
      await randomnessDelay();
      if (!key) {
        const anu = stateRandomness.sources.anu;
        if (!anu.configured) {
          return json(res, 200, { ok: false, category: 'not_configured', cached: false, retryable: false, status: platformAnuPayload() });
        }
        const configuredKey = stateRandomness.secret || 'saved-key';
        const outcome = randomnessKeyOutcome(configuredKey);
        return json(res, 200, {
          ok: outcome.ok,
          category: outcome.category,
          cached: stateRandomness.checkCached,
          retryable: randomnessRetryable(outcome.category),
          status: platformAnuPayload(),
        });
      }
      const outcome = randomnessKeyOutcome(key);
      return json(res, 200, {
        ok: outcome.ok,
        category: outcome.category,
        cached: stateRandomness.checkCached,
        retryable: randomnessRetryable(outcome.category),
        status: platformAnuPayload(),
      });
    }
    if (route === '/api/platform/domains' || route === '/api/platform/domains/check') {
      if (route.endsWith('/check') && req.method === 'POST') state.dnsStamp = nowIso();
      const checked_at = state.dnsStamp;
      const serial = checked_at ? '42' : null;
      const status = checked_at ? 'online' : null;
      return json(res, 200, {
        config_only: true,
        ...(state.demoOrigins ? originPoolPayload() : {}),
        primary_id: state.demoPrimary,
        origins: currentDemoOrigins().map((entry) => ({
          ...entry,
          checked_at,
          status: checked_at ? (entry.primary ? 'online' : 'api_error') : 'unknown',
          detail: checked_at
            ? {
                A: { status, addresses: ['192.0.2.12'] },
                AAAA: { status: 'offline', addresses: [] },
                dns: { status: 'ok', mismatch: false, expected_ipv4: '192.0.2.12' },
                https: {
                  http_status: entry.primary ? 200 : 503,
                  page_status: 200,
                  connection_status: 'ok',
                  certificate_status: 'valid',
                  certificate_expires_at: '2027-12-14T00:00:00.000Z',
                  error: null,
                },
                page: { status: 'ok', http_status: 200 },
                api: {
                  status: entry.primary ? 'ok' : 'http_error',
                  http_status: entry.primary ? 200 : 503,
                },
                broadcast: {
                  state: 'no_stations',
                  stations_total: 0,
                  on_air: 0,
                  stopped: 0,
                  unavailable: 0,
                  unknown: 0,
                  desired: null,
                  status: null,
                  stream_ok: null,
                },
              }
            : {},
        })),
        registration: { domain: 'radio.example', auto_renew: false, error: 'renewal_unsupported', checked_at },
        hidden_primary: { checked_at, serial, status },
        delegation: { checked_at, status: checked_at ? 'synchronized' : 'unknown', ns: checked_at ? ['ns.example'] : [], ds_present: checked_at ? false : null },
        providers: [{ name: 'Secondary', status: checked_at ? 'synchronized' : 'unknown', delegated: checked_at ? true : null,
          servers: [{ name: 'ns.example', checked_at, status, serial, last_success_at: checked_at }] }],
      });
    }
    if (route === '/api/platform/resources') return json(res, 200, platformResourcesPayload());
    if (route === '/api/platform/disk' && req.method === 'GET') {
      return json(res, 200, platformDiskSettingsPayload());
    }
    if ((route === '/api/platform/disk/reserve' || route === '/api/platform/settings/disk') && req.method === 'PUT') {
      const body = await readBody(req);
      const raw = body.reserve_bytes !== undefined
        ? body.reserve_bytes
        : body.system_reserve_bytes !== undefined
          ? body.system_reserve_bytes
          : body.disk_reserve_bytes;
      if (typeof raw !== 'number' || !Number.isInteger(raw) || raw < 0) {
        return json(res, 422, {
          detail: {
            code: 'invalid_reserve_bytes',
            message: 'Системный резерв должен быть неотрицательным целым числом байт.',
            fields: { reserve_bytes: 'Укажите целое число байт не меньше нуля.' },
          },
        });
      }
      if (state.mockC.minReserveBytes !== null && state.mockC.minReserveBytes !== undefined && raw < state.mockC.minReserveBytes) {
        return json(res, 422, {
          detail: {
            code: 'reserve_below_min',
            message: `Системный резерв не может быть меньше ${state.mockC.minReserveBytes} байт.`,
            fields: { reserve_bytes: 'Значение ниже допустимого минимума.' },
          },
        });
      }
      stateMedia.disk.systemReserveBytes = raw;
      stateMedia.disk.reservePersisted = true;
      return json(res, 200, platformDiskSettingsPayload());
    }
    if (route === '/api/platform/services' && req.method === 'GET') {
      return json(res, 200, platformServicesPayload());
    }
    const stationServiceMatch = route.match(
      /^\/api\/platform\/stations\/([^/]+)\/services\/(start|stop|restart)$/,
    );
    if (stationServiceMatch && req.method === 'POST') {
      const stationId = decodeURIComponent(stationServiceMatch[1]);
      const action = stationServiceMatch[2];
      const station = findStationById(stationId);
      if (!station) {
        return json(res, 404, { detail: { code: 'station_not_found', message: 'Станция не найдена' } });
      }
      const record = stationServiceRecord(station);
      const primaryDesired = isPrimaryStation(station) ? state.desired : station.desired || 'stopped';
      const previousMaintenance = Boolean(record.maintenance);
      if (action === 'stop') {
        record.backend = 'inactive';
        record.engine = 'inactive';
        record.maintenance = true;
        record.maintenance_state = 'maintenance';
        record.maintenance_since = record.maintenance_since || nowIso();
        record.maintenance_reason = 'owner_service_stop';
        if (isPrimaryStation(station)) {
          state.revision += 1;
        }
      } else {
        record.maintenance = false;
        record.maintenance_state = 'normal';
        record.maintenance_since = null;
        record.maintenance_reason = null;
        record.backend = 'active';
        record.engine = primaryDesired === 'playing' ? 'active' : 'inactive';
        if (isPrimaryStation(station)) {
          state.revision += 1;
        }
      }
      state.operationSeq += 1;
      const operationId = `op_station_${state.operationSeq}`;
      const correlationId = `req_station_${state.operationSeq}`;
      const stationState = isPrimaryStation(station) ? stationStatePayload() : { desired: primaryDesired, observed_state: action === 'stop' ? 'stopped' : 'stopped' };
      const runtimeObserved = action === 'stop' || primaryDesired !== 'playing' ? 'stopped' : 'running';
      return json(res, 200, {
        ok: true,
        operation_id: operationId,
        correlation_id: correlationId,
        action,
        station_id: station.id,
        maintenance: Boolean(record.maintenance),
        maintenance_state: record.maintenance ? 'maintenance' : 'normal',
        maintenance_since: record.maintenance_since ?? null,
        station: stationState,
        services: {
          backend: { unit: `vanilla-dream-radio-station@${station.id}.service`, status: record.backend },
          engine: { unit: `vanilla-dream-radio-liquidsoap@${station.id}.service`, status: record.engine },
        },
        runtime: {
          desired_state: primaryDesired,
          observed_state: runtimeObserved,
          last_error: previousMaintenance ? null : null,
        },
      });
    }
    const operationMatch = route.match(/^\/api\/platform\/services\/operations\/([^/]+)$/);
    if (operationMatch && req.method === 'GET') {
      const operationId = decodeURIComponent(operationMatch[1]);
      const op = state.operations[operationId];
      if (!op) {
        return json(res, 404, { detail: { code: 'operation_not_found', message: 'Операция не найдена' } });
      }
      return json(res, 200, op);
    }
    if (route === '/api/platform/services/radio/restart' && req.method === 'POST') {
      const activeStatuses = new Set(['queued', 'pending', 'accepted', 'running', 'in_progress', 'restarting']);
      const affectedRows = allStations().map((station) => ({
        id: station.id,
        slug: station.slug,
        name: station.name,
        desired_state: isPrimaryStation(station) ? state.desired : station.desired || 'stopped',
        maintenance: Boolean(stationServiceRecord(station).maintenance),
      }));
      if (
        state.platformOperation &&
        activeStatuses.has(String(state.platformOperation.status || '').toLowerCase())
      ) {
        return json(res, 202, {
          ...state.platformOperation,
          reused: true,
          deduplicated: true,
        });
      }
      state.operationSeq += 1;
      const operationId = `op_restart_${state.operationSeq}`;
      const op = {
        operation_id: operationId,
        scope: 'all_radio',
        action: 'restart',
        status: 'queued',
        station_id: null,
        affected_stations: affectedRows,
        stations: affectedRows,
        started_at: null,
        finished_at: null,
        current_step: 'queued',
        error: null,
        error_id: null,
      };
      state.platformOperation = op;
      state.operations[operationId] = op;
      // queued -> running, then completion unless tests hold the operation.
      scheduleTransition(() => {
        const current = state.operations[operationId];
        if (!current || current.status !== 'queued') return;
        current.status = 'running';
        current.current_step = 'restarting_gateway';
        current.started_at = current.started_at || nowIso();
        state.platformOperation = current;
      }, 80);
      if (!state.restartHold) {
        const delay = Math.max(state.restartDelayMs, 200);
        scheduleTransition(() => {
          const current = state.operations[operationId];
          if (!current) return;
          if (state.restartFail) {
            current.status = 'failed';
            current.current_step = 'failed';
            current.error = 'Не удалось перезапустить часть служб радиостанции.';
            current.error_id = 'err_restart_mock_1';
          } else {
            current.status = 'completed';
            current.current_step = 'completed';
          }
          current.finished_at = nowIso();
          state.platformOperation = current;
        }, delay);
      }
      return json(res, 202, {
        operation_id: operationId,
        scope: 'all_radio',
        status: op.status,
        affected_stations: affectedRows,
        stations: affectedRows,
        action: 'restart',
        started_at: null,
        finished_at: null,
        current_step: 'queued',
        error_id: null,
        error: null,
        reused: false,
        deduplicated: false,
      });
    }
    if (route === '/api/platform/backups/estimate' && req.method === 'GET') {
      const estimate = estimateForBackup(
        url.searchParams.get('station_id') || '',
        url.searchParams.get('type') === 'full' ? 'full' : 'settings_data',
      );
      if (!estimate) return json(res, 404, { detail: { code: 'station_not_found', message: 'Станция не найдена' } });
      return json(res, 200, estimate);
    }
    if (route === '/api/platform/backups/policy' && req.method === 'GET') {
      return json(res, 200, { ...state.backupPolicy, next_run_at: state.backupPolicy.auto_backups ? nowIso(24 * 3600 * 1000) : null });
    }
    if (route === '/api/platform/backups/policy' && req.method === 'PUT') {
      const body = await readBody(req);
      state.backupPolicy = {
        auto_backups: Boolean(body.auto_backups ?? body.autoBackups ?? body.enabled),
        station_ids: Array.isArray(body.station_ids) ? body.station_ids : state.backupPolicy.station_ids,
        type: body.type === 'full' ? 'full' : 'settings_data',
        schedule: String(body.schedule || 'daily'),
        retention: Math.max(1, Number(body.retention || 1)),
      };
      return json(res, 200, { ...state.backupPolicy, next_run_at: state.backupPolicy.auto_backups ? nowIso(24 * 3600 * 1000) : null });
    }
    if (route === '/api/platform/backups' && req.method === 'GET') {
      for (const backup of state.backups) {
        if (backup.status === 'running') {
          if (state.mockC.backupHold) continue;
          backup.progress = Math.min(1, (backup.progress || 0) + 0.5);
          if (backup.progress >= 1) {
            backup.status = 'ready';
            backup.progress = 1;
          }
        } else if (backup.status === 'queued') {
          backup.status = 'running';
          backup.progress = 0.1;
        } else if (backup.status === 'cancelling') {
          if ((backup.cancelTicks ?? 0) > 0) backup.cancelTicks -= 1;
          else backup.status = 'cancelled';
        }
      }
      return json(res, 200, {
        backups: state.backups.map(backupPayload),
        disk: platformDiskPayload(),
        next_run_at: state.backupPolicy.auto_backups ? nowIso(24 * 3600 * 1000) : null,
      });
    }
    if (route === '/api/platform/backups' && req.method === 'POST') {
      const body = await readBody(req);
      const station = findStationById(body.station_id) || findStation(body.station_id);
      if (!station) return json(res, 404, { detail: { code: 'station_not_found', message: 'Станция не найдена' } });
      const type = body.type === 'full' ? 'full' : 'settings_data';
      const estimate = estimateForBackup(station.id, type);
      if (estimate && !estimate.allowed) {
        return json(res, 409, { detail: { code: 'insufficient_space', message: estimate.reason || 'Недостаточно места' } });
      }
      state.backupSeq += 1;
      const backup = {
        id: `bk_${state.backupSeq}`,
        station_id: station.id,
        station_name: station.name,
        created_at: nowIso(),
        type,
        size_bytes: estimate?.size_bytes ?? 0,
        status: 'running',
        progress: 0.1,
        error: null,
      };
      state.backups.unshift(backup);
      return json(res, 202, { backup: backupPayload(backup) });
    }
    const backupDownload = route.match(/^\/api\/platform\/backups\/([^/]+)\/download$/);
    if (backupDownload && req.method === 'GET') {
      const backup = state.backups.find((item) => item.id === decodeURIComponent(backupDownload[1]));
      if (!backup || backup.status !== 'ready') return json(res, 409, { detail: { code: 'backup_not_ready', message: 'Копия ещё не готова' } });
      res.writeHead(200, {
        'Content-Type': 'application/zip',
        'Content-Disposition': `attachment; filename="${backup.id}.zip"`,
      });
      return res.end(Buffer.from('PK-MOCK-BACKUP'));
    }
    const backupRestore = route.match(/^\/api\/platform\/backups\/([^/]+)\/restore$/);
    if (backupRestore && req.method === 'POST') {
      const backup = state.backups.find((item) => item.id === decodeURIComponent(backupRestore[1]));
      if (!backup || backup.status !== 'ready') return json(res, 409, { detail: { code: 'backup_not_ready', message: 'Копия не готова' } });
      const payload = { ok: true };
      if (state.mockC.restoreRuntime === 'restart_failed') {
        payload.runtime = { applied: false, error: 'restart_failed' };
      } else if (state.mockC.restoreRuntime === 'applied') {
        payload.runtime = { applied: true, restarted: true };
      }
      if (state.mockC.restorePush === 'failed') {
        payload.effective_settings_push = { applied: false, error: 'unreachable' };
      } else if (state.mockC.restorePush === 'applied') {
        payload.effective_settings_push = { applied: true };
      }
      return json(res, 200, payload);
    }
    const backupCancel = route.match(/^\/api\/platform\/backups\/([^/]+)\/cancel$/);
    if (backupCancel && req.method === 'POST') {
      const backup = state.backups.find((item) => item.id === decodeURIComponent(backupCancel[1]));
      if (!backup) return json(res, 404, { detail: { code: 'backup_not_found', message: 'Копия не найдена' } });
      backup.status = 'cancelled';
      return json(res, 200, { ok: true });
    }
    const backupDelete = route.match(/^\/api\/platform\/backups\/([^/]+)$/);
    if (backupDelete && req.method === 'DELETE') {
      const id = decodeURIComponent(backupDelete[1]);
      const backup = state.backups.find((item) => item.id === id);
      if (backup && ['queued', 'running', 'cancelling'].includes(backup.status)) {
        if (backup.status !== 'cancelling') backup.cancelTicks = 1;
        backup.status = 'cancelling';
        return json(res, 202, { ok: true, cancelling: true, backup: backupPayload(backup) });
      }
      state.backups = state.backups.filter((item) => item.id !== id);
      return json(res, 200, { ok: true, deleted: true, id });
    }
    if (route === '/api/platform/admins' && req.method === 'GET') {
      return json(res, 200, platformAccountsPayload());
    }
    const accountAction = route.match(/^\/api\/platform\/accounts\/([^/]+)\/(block|unblock)$/);
    if (accountAction && req.method === 'POST') {
      const id = decodeURIComponent(accountAction[1]);
      const action = accountAction[2];
      const entry = platformAccountEntry(id);
      if (!entry) return json(res, 404, { detail: { code: 'account_not_found', message: 'Аккаунт не найден' } });
      const body = await readBody(req);
      const all = platformAccountsPayload().admins.concat(platformAccountsPayload().blocked_admins);
      const current = all.find((item) => item.id === id);
      if (!current) return json(res, 404, { detail: { code: 'account_not_found', message: 'Аккаунт не найден' } });
      if (action === 'block' && current.blocked) {
        return json(res, 200, { ok: true, account: current });
      }
      if (action === 'unblock' && !current.blocked) {
        return json(res, 409, { detail: { code: 'account_not_blocked', message: 'Аккаунт не заблокирован.' } });
      }
      if (body.revision != null && Number(body.revision) !== Number(current.revision)) {
        return json(res, 409, {
          detail: { code: 'revision_conflict', message: 'Доступ уже изменён. Обновите данные и повторите.', current },
        });
      }
      if (action === 'block' && current.is_last_owner) {
        return json(res, 409, { detail: { code: 'last_owner', message: 'Нельзя заблокировать последнего владельца платформы.' } });
      }
      const stamp = nowIso();
      entry.update({
        blocked_at: action === 'block' ? stamp : null,
        updated_at: stamp,
        revision: Number(current.revision) + 1,
      });
      const updated = platformAccountsPayload().admins
        .concat(platformAccountsPayload().blocked_admins)
        .find((item) => item.id === id);
      return json(res, 200, { ok: true, account: updated });
    }
    const accountReset = route.match(/^\/api\/platform\/accounts\/([^/]+)\/reset-password$/);
    if (accountReset && req.method === 'POST') {
      const account = platformAccountsPayload().admins.find((item) => item.id === decodeURIComponent(accountReset[1]));
      if (!account) {
        const blocked = platformAccountsPayload().blocked_admins.find(
          (item) => item.id === decodeURIComponent(accountReset[1]),
        );
        if (blocked) return json(res, 409, { detail: { code: 'account_blocked', message: 'Аккаунт заблокирован.' } });
        return json(res, 404, { detail: { code: 'account_not_found', message: 'Аккаунт не найден' } });
      }
      const token = `reset-${state.passwordResets.length + 1}`;
      state.passwordResets.push({
        token,
        username: account.username,
        expires_at: nowIso(3600 * 1000),
        used_at: null,
      });
      const urls = serverUrlFor(token, 'reset');
      const expiresAt = nowIso(3600 * 1000);
      return json(res, 200, {
        token,
        primary_url: urls.primary,
        reserve_url: urls.reserve,
        expires_at: expiresAt,
        links: shareLinksPayload(token, 'reset', expiresAt),
      });
    }
    const accountMatch = route.match(/^\/api\/platform\/accounts\/([^/]+)$/);
    if (accountMatch) {
      const id = decodeURIComponent(accountMatch[1]);
      const payload = platformAccountsPayload();
      const account = payload.admins.concat(payload.blocked_admins).find((item) => item.id === id);
      if (!account) return json(res, 404, { detail: { code: 'account_not_found', message: 'Аккаунт не найден' } });
      if (req.method === 'PATCH') {
        const body = await readBody(req);
        if (account.blocked) {
          return json(res, 409, { detail: { code: 'account_blocked', message: 'Аккаунт заблокирован.' } });
        }
        if (body.revision != null && account.revision != null && Number(body.revision) !== account.revision) {
          return json(res, 409, {
            detail: { code: 'revision_conflict', message: 'Доступ уже изменён. Обновите данные и повторите.', current: account },
          });
        }
        const entry = platformAccountEntry(id);
        if (!entry) return json(res, 404, { detail: { code: 'account_not_found', message: 'Аккаунт не найден' } });
        const target = entry.get();
        if (body.can_create !== undefined) target.can_create = Boolean(body.can_create);
        if (body.role === 'owner' || body.role === 'admin') {
          target.role = body.role;
        }
        if (body.station_ids !== undefined) {
          target.stations = (body.station_ids || []).map((stationId) => {
            const station = findStationById(stationId) || findStation(stationId);
            return station
              ? { id: station.id, slug: station.slug, name: station.name }
              : { id: stationId, slug: null, name: stationId };
          });
          target.station_slugs = target.stations.map((station) => station.slug).filter(Boolean);
        }
        if (state.mockUser.id === target.id) {
          state.mockUser.can_create = Boolean(target.can_create);
          if (target.role) state.mockUser.role = target.role;
          if (target.station_slugs) state.mockUser.station_slugs = target.station_slugs;
        }
        target.revision = (target.revision || 1) + 1;
        const updated = platformAccountsPayload().admins
          .concat(platformAccountsPayload().blocked_admins)
          .find((item) => item.id === id);
        return json(res, 200, updated || adminAccountPayload(target));
      }
      if (req.method === 'DELETE') {
        const body = await readBody(req);
        if (body.revision != null && Number(body.revision) !== Number(account.revision)) {
          return json(res, 409, {
            detail: { code: 'revision_conflict', message: 'Доступ уже изменён. Обновите данные и повторите.', current: account },
          });
        }
        if (account.is_last_owner) {
          return json(res, 409, { detail: { code: 'last_owner', message: 'Нельзя удалить последнего владельца платформы.' } });
        }
        const entry = platformAccountEntry(id);
        if (!entry) return json(res, 404, { detail: { code: 'account_not_found', message: 'Аккаунт не найден' } });
        entry.remove();
        return json(res, 200, { ok: true, deleted_id: id });
      }
    }
    if (route === '/api/platform/invitations' && req.method === 'GET') {
      return json(res, 200, { invitations: state.invitations.map(invitationPayload) });
    }
    if (route === '/api/platform/invitations' && req.method === 'POST') {
      const body = await readBody(req);
      const ttl = [24, 72, 168].includes(Number(body.ttl_hours)) ? Number(body.ttl_hours) : 72;
      const token = `inv-${state.invitations.length + 1}-${Math.random().toString(36).slice(2, 10)}`;
      const invitation = {
        id: `inv_${state.invitations.length + 1}`,
        token,
        station_ids: Array.isArray(body.station_ids) ? body.station_ids : [],
        can_create: Boolean(body.can_create),
        ttl_hours: ttl,
        created_at: nowIso(),
        expires_at: nowIso(ttl * 3600 * 1000),
        accepted_at: null,
        revoked_at: null,
      };
      state.invitations.unshift(invitation);
      const urls = serverUrlFor(token, 'invite');
      const payload = invitationPayload(invitation);
      return json(res, 201, {
        invitation: payload,
        token,
        primary_url: urls.primary,
        reserve_url: urls.reserve,
        expires_at: invitation.expires_at,
        links: shareLinksPayload(token, 'invite', invitation.expires_at),
      });
    }
    const invitationDelete = route.match(/^\/api\/platform\/invitations\/([^/]+)$/);
    if (invitationDelete && req.method === 'DELETE') {
      const invitation = state.invitations.find((item) => item.id === decodeURIComponent(invitationDelete[1]));
      if (!invitation) return json(res, 404, { detail: { code: 'invitation_not_found', message: 'Приглашение не найдено' } });
      invitation.revoked_at = nowIso();
      return json(res, 200, { ok: true });
    }
    return json(res, 404, { detail: { code: 'not_found', message: 'Не найдено' } });
  }

  if (route === '/api/admin/logo/random' && req.method === 'POST') {
    if (!isAuth(req)) return json(res, 401, { detail: { code: 'auth_required', message: 'Требуется вход' } });
    await randomnessDelay();
    return json(res, 200, randomLogo());
  }

  if (route.startsWith('/api/admin/stations')) {
    if (!isAuth(req)) return json(res, 401, { detail: { code: 'auth_required', message: 'Требуется вход' } });
    if (route === '/api/admin/logo/random' && req.method === 'POST') {
      await randomnessDelay();
      return json(res, 200, randomLogo());
    }
    if (route === '/api/admin/stations' && req.method === 'GET') {
      return json(res, 200, { stations: accessibleStations().map((station) => publicStationPayload(station)) });
    }
    if (route === '/api/admin/stations' && req.method === 'POST') {
      const body = await readBody(req);
      const idempotencyKey =
        req.headers['idempotency-key'] ?? req.headers['idempotency_key'] ?? null;
      state.stationCreateLog.push({
        idempotency_key: idempotencyKey,
        name: String(body.name || ''),
        slug: String(body.slug || ''),
        at: nowIso(),
      });
      if (idempotencyKey && state.stationIdempotency.has(String(idempotencyKey))) {
        const existing = state.stationIdempotency.get(String(idempotencyKey));
        if (existing) return json(res, 200, publicStationPayload(existing));
      }
      const name = String(body.name || '').trim();
      if (!name) return json(res, 422, { detail: { code: 'invalid_body', message: 'Укажите название' } });
      const existingSlugs = new Set(allStations().map((station) => station.slug));
      const slug = String(body.slug || '').trim() || `radio-${allStations().length + 1}`;
      if (!/^[a-z0-9]([a-z0-9-]{0,30}[a-z0-9])?$/.test(slug) || existingSlugs.has(slug)) {
        return json(res, 409, { detail: { code: 'slug_taken', message: 'Адрес уже занят' } });
      }
      if (['api', 'admin', 'invite', 'reset', 'assets', 'static'].includes(slug)) {
        return json(res, 422, { detail: { code: 'slug_reserved', message: 'Адрес зарезервирован' } });
      }
      const logo = body.icon && body.color ? { icon: body.icon, color: body.color } : randomLogo();
      const station = {
        id: `st_${Math.random().toString(16).slice(2, 14)}`,
        slug,
        name,
        description: body.description || null,
        genre: body.genre || null,
        stream_name: null,
        icon: logo.icon,
        color: logo.color,
        visible: true,
        order_index: allStations().length,
        revision: 1,
        bitrate_override: null,
        timezone_override: null,
        transition_override: null,
        anu_mode: 'inherit',
        anu_key: null,
        anu_last_check_at: null,
        anu_last_error: null,
        last_used_source: null,
        last_used_at: null,
        default_playlist_id: '',
        desired: 'stopped',
        status: 'off',
        reason: 'stopped_by_owner',
        localTracks: [],
        mode: 'playlist',
        selectedPlaylistId: 'library',
        programPlaylistId: 'library',
        effectivePlaylistId: 'library',
        queue: [],
        queueRevision: 0,
        historyRevision: 0,
        appliedRevision: 1,
      };
      ensureStationRuntime(station, 'stopped');
      state.extraStations.push(station);
      if (idempotencyKey) state.stationIdempotency.set(String(idempotencyKey), station);
      if (state.mockUser.role !== 'owner' && Array.isArray(state.mockUser.station_slugs)) {
        state.mockUser.station_slugs.push(station.slug);
        const account = state.mockAccounts.find((item) => item.id === state.mockUser.id);
        if (account) {
          account.stations = [
            ...(account.stations || []),
            { id: station.id, slug: station.slug, name: station.name },
          ];
          account.station_slugs = account.stations.map((item) => item.slug).filter(Boolean);
        }
      }
      return json(res, 201, publicStationPayload(station));
    }
    if (route === '/api/admin/stations/vanilla-dream') {
      // невозможно из-за slug, но оставлено для ясности
    }
    const stationMatch = route.match(/^\/api\/admin\/stations\/([^/]+)(\/.*)?$/);
    if (!stationMatch) {
      return json(res, 404, { detail: { code: 'not_found', message: 'Не найдено' } });
    }
    const stationSlug = decodeURIComponent(stationMatch[1]);
    const restPath = stationMatch[2] || '';
    const deletionLookup =
      (restPath === '' && req.method === 'DELETE') ||
      (restPath === '/delete-preview' && req.method === 'GET');
    const station = deletionLookup
      ? findStationForDeletion(stationSlug)
      : findStation(stationSlug);
    if (!station) return json(res, 404, { detail: { code: 'station_not_found', message: 'Станция не найдена' } });
    if (
      state.mockUser.role !== 'owner' &&
      Array.isArray(state.mockUser.station_slugs) &&
      !state.mockUser.station_slugs.includes(stationSlug)
    ) {
      return json(res, 403, { detail: { code: 'station_forbidden', message: 'Доступ к станции отсутствует' } });
    }
    if (restPath === '/delete-preview' && req.method === 'GET') {
      return json(res, 200, deletePreviewPayload(station));
    }
    if (restPath === '/config/apply' && req.method === 'POST') {
      const service = stationServiceRecord(station);
      const maintenance = Boolean(
        service.maintenance ||
          (isPrimaryStation(station) && state.platformServicesGlobalMaintenance),
      );
      if (maintenance || state.mockC.configApply === 'maintenance') {
        return json(res, 409, {
          detail: {
            code: 'maintenance_active',
            message: 'Станция на техническом обслуживании. Применение настроек временно отложено.',
            error_id: 'err_apply_maintenance_mock',
          },
        });
      }
      if (state.mockC.configApply === 'unreachable') {
        return json(res, 200, {
          ok: false,
          runtime_apply: { applied: false, error: 'unreachable' },
          restarted: false,
          station: stationConfigPayload(station),
          error_id: 'err_apply_unreachable_mock',
        });
      }
      if (state.mockC.configApply === 'error') {
        return json(res, 503, {
          detail: {
            code: 'station_unavailable',
            message: 'Служба станции недоступна. Повторите применение после восстановления.',
            error_id: 'err_apply_unavailable_mock',
          },
        });
      }
      const desired = isPrimaryStation(station) ? state.desired : station.desired || 'stopped';
      const playing = desired === 'playing';
      const eff = effectiveSettings(station);
      let restarted = false;
      if (playing) {
        restarted = true;
        if (isPrimaryStation(station)) {
          state.settings.bitrate = eff.bitrate;
          state.settings.engine_last_start = nowIso();
          state.revision += 1;
          state.appliedRevision = state.revision;
          if (state.status === 'off' || state.status === 'error' || state.status === 'starting') {
            state.status = 'on_air';
            state.reason = 'playing';
          }
        } else {
          station.bitrate_runtime = eff.bitrate;
        }
      }
      return json(res, 200, {
        ok: true,
        runtime_apply: { applied: true, restart_required: false, restarted },
        restarted,
        station: stationConfigPayload(station),
      });
    }
    if (restPath === '' && req.method === 'DELETE') {
      const body = await readBody(req);
      if (String(body.confirm_name || '') !== station.name) {
        return json(res, 400, { detail: { code: 'confirm_name_mismatch', message: 'Подтвердите название станции' } });
      }
      if (body.station_id != null && body.station_id !== '' && String(body.station_id) !== station.id) {
        return json(res, 409, {
          detail: {
            code: 'station_changed',
            message: 'Целевая станция изменилась. Обновите данные и повторите удаление.',
            current_slug: station.slug,
            current_name: station.name,
          },
        });
      }
      if (body.revision != null && Number(body.revision) !== station.revision) {
        return json(res, 409, {
          detail: {
            code: 'station_changed',
            message: 'Данные станции изменились. Обновите подтверждение и повторите удаление.',
            current_revision: station.revision,
            current_slug: station.slug,
            current_name: station.name,
          },
        });
      }
      const deleteMode = state.stationDeleteMode || 'ok';
      if (deleteMode === 'conflict') {
        return json(res, 409, {
          detail: {
            code: 'station_changed',
            message: 'Данные станции изменились. Обновите подтверждение и повторите удаление.',
            current_revision: station.revision,
            current_slug: station.slug,
            current_name: station.name,
          },
        });
      }
      // Backend помечает станцию deleting=1 и увеличивает revision до очистки:
      // во время и после неуспешного DELETE она скрыта из /api/admin/stations
      // и обычных endpoints (404 station_not_found), а delete-preview/повторный
      // DELETE находят tombstone по slug. revision растёт на каждом начале и
      // при фиксации ошибки, поэтому клиент обязан перечитать preview.
      markStationDeleting(station);
      const delayMs = Math.max(0, Number(state.stationDeleteDelayMs) || 0);
      if (deleteMode === 'timeout' || deleteMode === 'timeout_finish') {
        // Зависший DELETE: клиент ограничивает ожидание таймаутом и обрывает
        // запрос. Для timeout_finish сервер после обрыва клиента всё же
        // завершает очистку (имитация уже принятого серверного удаления).
        await waitForRequestAbort(req, res);
        if (deleteMode === 'timeout_finish') {
          await waitDelay(delayMs || 300);
          completeStationDeletion(station);
        }
        return;
      }
      await waitDelay(delayMs);
      if (deleteMode === 'incomplete') {
        markStationDeletionFailed(station, {
          errorId: 'err_mock_delete_incomplete',
          code: 'delete_incomplete',
          stage: 'files',
        });
        return json(res, 500, {
          detail: {
            code: 'delete_incomplete',
            message: 'Не удалось полностью удалить станцию. Повторите попытку.',
            error_id: 'err_mock_delete_incomplete',
            correlation_id: 'req_mock_delete_incomplete',
            stage: 'files',
            repairable: true,
          },
        });
      }
      if (deleteMode === 'tombstone') {
        markStationDeletionFailed(station, {
          errorId: 'err_mock_delete_tombstone',
          code: 'delete_tombstone',
          stage: 'files',
        });
        return json(res, 200, {
          ok: false,
          incomplete: true,
          tombstone: true,
          deleted_station_id: station.id,
          slug: station.slug,
          message: 'Станция ожидает повторного удаления.',
          error_id: 'err_mock_delete_tombstone',
          correlation_id: 'req_mock_delete_tombstone',
        });
      }
      if (deleteMode === 'error') {
        markStationDeletionFailed(station, {
          errorId: 'err_mock_delete_failed',
          code: 'delete_failed',
          stage: 'cleanup',
        });
        return json(res, 503, {
          detail: {
            code: 'delete_failed',
            message: 'Не удалось удалить станцию. Повторите попытку.',
            error_id: 'err_mock_delete_failed',
            correlation_id: 'req_mock_delete_failed',
          },
        });
      }
      completeStationDeletion(station);
      return json(res, 200, {
        ok: true,
        deleted_station_id: station.id,
        station_id: station.id,
        slug: station.slug,
        station_dir_removed: true,
        correlation_id: 'req_mock_delete',
      });
    }
    if (restPath === '/config' && req.method === 'GET') {
      return json(res, 200, stationConfigPayload(station));
    }
    if (restPath === '/config' && req.method === 'PUT') {
      const body = await readBody(req);
      if (body.revision != null && Number(body.revision) !== station.revision) {
        return json(res, 409, {
          detail: { code: 'revision_conflict', message: 'Настройки станции изменены другим администратором', current: stationConfigPayload(station) },
        });
      }
      if ('name' in body) station.name = String(body.name);
      if ('slug' in body) {
        const previousSlug = station.slug;
        const nextSlug = String(body.slug).trim();
        if (!/^[a-z0-9]([a-z0-9-]{0,30}[a-z0-9])?$/.test(nextSlug)) {
          return json(res, 422, { detail: { code: 'invalid_slug', message: 'Некорректный адрес станции' } });
        }
        if (nextSlug !== station.slug && allStations().some((item) => item.slug === nextSlug)) {
          return json(res, 409, { detail: { code: 'slug_taken', message: 'Адрес уже занят' } });
        }
        station.slug = nextSlug;
        if (nextSlug !== previousSlug) {
          if (Array.isArray(state.mockUser.station_slugs)) {
            state.mockUser.station_slugs = state.mockUser.station_slugs.map((slug) =>
              slug === previousSlug ? nextSlug : slug,
            );
          }
          for (const account of state.mockAccounts || []) {
            if (Array.isArray(account.station_slugs)) {
              account.station_slugs = account.station_slugs.map((slug) =>
                slug === previousSlug ? nextSlug : slug,
              );
            }
            if (Array.isArray(account.stations)) {
              account.stations = account.stations.map((ref) =>
                ref.id === station.id || ref.slug === previousSlug
                  ? { ...ref, slug: nextSlug }
                  : ref,
              );
            }
          }
        }
      }
      if ('description' in body) station.description = body.description || null;
      if ('genre' in body) station.genre = body.genre || null;
      if ('stream_name' in body) station.stream_name = body.stream_name || null;
      if ('icon' in body && body.icon) station.icon = String(body.icon);
      if ('color' in body && body.color) station.color = String(body.color);
      if ('visible' in body) station.visible = Boolean(body.visible);
      if ('bitrate' in body || 'bitrate_override' in body) {
        const raw = body.bitrate !== undefined ? body.bitrate : body.bitrate_override;
        station.bitrate_override = raw === null || raw === '' ? null : Number(raw);
      }
      if ('timezone' in body || 'timezone_override' in body) {
        const raw = body.timezone !== undefined ? body.timezone : body.timezone_override;
        station.timezone_override = raw === null || raw === '' ? null : String(raw);
      }
      if ('transition' in body || 'transition_override' in body) {
        const raw = body.transition !== undefined ? body.transition : body.transition_override;
        station.transition_override = raw === null || raw === '' ? null : String(raw);
      }
      if ('anu_mode' in body) {
        const mode = body.anu_mode === 'own' ? 'own' : 'inherit';
        station.anu_mode = mode;
        if (mode === 'inherit') {
          station.anu_key = null;
          station.anu_last_check_at = null;
          station.anu_last_error = null;
        }
      }
      if ('anu_key' in body && body.anu_key && station.anu_mode === 'own') {
        station.anu_key = String(body.anu_key);
        station.anu_last_error = null;
      }
      {
        const enr = body.enrichment && typeof body.enrichment === 'object' ? body.enrichment : {};
        const pickIncoming = (...keys) => {
          for (const key of keys) {
            if (Object.prototype.hasOwnProperty.call(enr, key)) return { found: true, value: enr[key] };
          }
          for (const key of keys) {
            if (Object.prototype.hasOwnProperty.call(body, key)) return { found: true, value: body[key] };
          }
          return { found: false, value: undefined };
        };
        const auto = pickIncoming('auto_enabled', 'enrichment_auto', 'enrichment_auto_enabled');
        if (auto.found) station.enrichmentAutoEnabled = Boolean(auto.value);
        const audio = pickIncoming(
          'audio_recognition_enabled',
          'enrichment_audio',
          'enrichment_audio_recognition_enabled',
        );
        if (audio.found) station.enrichmentAudioEnabled = Boolean(audio.value);
        const inherit = pickIncoming('inherit_user_key', 'enrichment_inherit_key');
        if (inherit.found) station.enrichmentInheritKey = Boolean(inherit.value);
        const actionPick = pickIncoming('acoustid_user_key_action');
        const action = actionPick.found ? String(actionPick.value || '').trim().toLowerCase() : '';
        const clearFlag = Boolean(body.clear_acoustid_user_key) || Boolean(enr.clear_user_key);
        const keyPick = pickIncoming('acoustid_user_key', 'user_key', 'acoustid_key');
        if (action === 'inherit') {
          station.enrichmentOwnKeyConfigured = false;
          station.enrichmentInheritKey = true;
        } else if (
          action === 'delete' ||
          action === 'clear' ||
          action === 'remove' ||
          clearFlag
        ) {
          station.enrichmentOwnKeyConfigured = false;
        } else if (keyPick.found) {
          if (typeof keyPick.value !== 'string' || !keyPick.value.trim()) {
            return json(res, 422, {
              detail: {
                code: 'acoustid_key_missing',
                message: 'Введите ключ AcoustID или очистите его явным действием.',
                fields: { acoustid_user_key: 'Обязательное поле.' },
              },
            });
          }
          station.enrichmentOwnKeyConfigured = true;
        }
        if (
          auto.found ||
          audio.found ||
          inherit.found ||
          action ||
          clearFlag ||
          keyPick.found
        ) {
          station.enrichmentConfigEpoch = Number(station.enrichmentConfigEpoch || 0) + 1;
        }
      }
      if (isPrimaryStation(station)) {
        if ('name' in body) state.settings.station_name = station.name;
        if ('description' in body) state.settings.station_description = station.description || '';
        if ('genre' in body) state.settings.station_genre = station.genre || '';
        if ('bitrate' in body || 'bitrate_override' in body) {
          const eff = effectiveSettings(station);
          state.settings.bitrate = eff.bitrate;
        }
        if ('timezone' in body || 'timezone_override' in body) {
          const eff = effectiveSettings(station);
          state.settings.timezone = eff.timezone;
        }
        if ('transition' in body || 'transition_override' in body) {
          const eff = effectiveSettings(station);
          state.settings.default_transition = eff.transition;
        }
      }
      station.revision = (station.revision || 1) + 1;
      const configResponse = stationConfigPayload(station);
      if (state.mockC.configRuntimeApply === 'unreachable') {
        configResponse.runtime_apply = { applied: false, error: 'unreachable' };
      } else if (state.mockC.configRuntimeApply === 'restart') {
        configResponse.runtime_apply = {
          applied: true,
          restart_required: true,
          status_code: 200,
          response: {
            ok: true,
            applied: true,
            restart_required: true,
            revision: station.revision,
          },
        };
      } else if (state.mockC.configRuntimeApply === 'applied') {
        configResponse.runtime_apply = {
          applied: true,
          restart_required: false,
          status_code: 200,
        };
      }
      return json(res, 200, configResponse);
    }
    if (restPath === '/logo/random' && req.method === 'POST') {
      await randomnessDelay();
      return json(res, 200, randomLogo());
    }
    if (restPath === '/anu/check' && req.method === 'POST') {
      const body = await readBody(req);
      const key = String(body.api_key || '');
      stateRandomness.requests.push({ method: 'POST', path: route, has_key: Boolean(key) });
      await randomnessDelay();
      if (!key) {
        if (station.anu_mode === 'own' && station.anu_key) {
          const outcome = randomnessKeyOutcome(station.anu_key);
          station.anu_last_check_at = nowIso();
          station.anu_last_error = outcome.ok ? null : outcome.category;
          return json(res, 200, { ok: outcome.ok, category: outcome.category, cached: stateRandomness.checkCached, retryable: randomnessRetryable(outcome.category), status: stationAnuPayload(station) });
        }
        return json(res, 200, { ok: false, category: 'not_configured', cached: false, retryable: false, status: stationAnuPayload(station) });
      }
      const outcome = randomnessKeyOutcome(key);
      return json(res, 200, {
        ok: outcome.ok,
        category: outcome.category,
        cached: stateRandomness.checkCached,
        retryable: randomnessRetryable(outcome.category),
        status: stationAnuPayload(station),
      });
    }
    if (restPath === '/default-playlist' && req.method === 'PUT') {
      const body = await readBody(req);
      const keys = Object.keys(body);
      if (keys.length !== 1 || keys[0] !== 'default_playlist_id') {
        return json(res, 422, {
          detail: { code: 'invalid_body', message: 'Ожидается только default_playlist_id' },
        });
      }
      const rawId = body.default_playlist_id;
      const playlistId = rawId === null || rawId === undefined ? '' : String(rawId);
      if (playlistId && playlistId !== 'library' && !state.playlists[playlistId]) {
        return json(res, 404, { detail: { code: 'playlist_not_found', message: 'Плейлист не найден' } });
      }
      if (isPrimaryStation(station)) {
        state.settings.default_playlist_id = playlistId;
      } else {
        station.default_playlist_id = playlistId;
      }
      const settings = {
        ...state.settings,
        station_name: station.name,
        station_description: station.description || '',
        station_genre: station.genre || '',
        bitrate: effectiveSettings(station).bitrate,
        timezone: effectiveSettings(station).timezone,
        default_transition: effectiveSettings(station).transition,
        default_playlist_id: playlistId,
      };
      return json(res, 200, { ...settings, settings });
    }
    if (restPath === '/schedule-enabled' && req.method === 'PUT') {
      const body = await readBody(req);
      const keys = Object.keys(body);
      if (keys.length !== 1 || keys[0] !== 'schedule_enabled' || typeof body.schedule_enabled !== 'boolean') {
        return json(res, 422, {
          detail: { code: 'invalid_body', message: 'Ожидается только логический schedule_enabled' },
        });
      }
      state.settings.schedule_enabled = body.schedule_enabled;
      const settings = {
        ...state.settings,
        station_name: station.name,
        station_description: station.description || '',
        station_genre: station.genre || '',
        bitrate: effectiveSettings(station).bitrate,
        timezone: effectiveSettings(station).timezone,
        default_transition: effectiveSettings(station).transition,
        schedule_enabled: body.schedule_enabled,
      };
      return json(res, 200, { ...settings, settings });
    }
    if (!isPrimaryStation(station)) {
      ensureStationRuntime(station, station.desired || 'stopped');
      if (restPath === '/station/state' && req.method === 'GET') {
        return json(res, 200, extraStationStatePayload(station));
      }
      if (restPath === '/playlists' && req.method === 'GET') {
        return json(res, 200, { items: [extraPlaylistPayload(station)] });
      }
      if (/^\/playlists\/library$/.test(restPath) && req.method === 'GET') {
        const list = stationActiveLocalTracks(station).map(trackWithCounts);
        return json(res, 200, {
          playlist: { ...extraPlaylistPayload(station), tracks: list, tracks_total: list.length },
        });
      }
      if (restPath === '/settings/qrng' && req.method === 'GET') return json(res, 200, randomnessPayload());
      if (restPath === '/station/status' && req.method === 'GET') {
        return json(res, 200, extraStationRuntimePayload(station));
      }
      const extraAction = restPath.match(/^\/station\/(start|stop|restart|skip)$/);
      if (extraAction && req.method === 'POST') {
        const action = extraAction[1];
        ensureStationRuntime(station, station.desired || 'stopped');
        if (action === 'start' || action === 'restart') {
          if (stationServiceRecord(station).maintenance || state.platformServicesGlobalMaintenance) {
            return json(res, 409, {
              detail: {
                code: 'maintenance_active',
                message: 'Станция остановлена на техническое обслуживание. Запуск эфира временно недоступен.',
                station_id: station.id,
                maintenance: true,
                maintenance_state: 'maintenance',
              },
            });
          }
          const activeTracks = stationActiveLocalTracks(station);
          if (activeTracks.length === 0) {
            return json(res, 409, {
              detail: {
                code: 'library_empty',
                message: 'В медиатеке нет доступных треков для запуска эфира.',
              },
            });
          }
          station.desired = 'playing';
          station.status = 'starting';
          station.reason = 'engine_starting';
          station.mode = 'playlist';
          station.selectedPlaylistId = 'library';
          station.programPlaylistId = 'library';
          station.effectivePlaylistId = 'library';
          station.revision = (station.revision || 1) + 1;
          station.appliedRevision = station.revision;
          station.queueRevision = (station.queueRevision || 0) + 1;
          const stationRef = station;
          scheduleTransition(() => {
            if (!findStation(stationRef.slug) || stationRef.deleted) return;
            if (stationRef.desired !== 'playing') return;
            stationRef.status = 'on_air';
            stationRef.reason = 'playing';
            stationRef.trackStartedAt = nowIso();
            stationRef.revision = (stationRef.revision || 1) + 1;
            stationRef.appliedRevision = stationRef.revision;
            stationRef.historyRevision = (stationRef.historyRevision || 0) + 1;
          }, 500);
          return json(res, 200, { ok: true });
        }
        if (action === 'stop') {
          station.desired = 'stopped';
          station.status = 'off';
          station.reason = 'stopped_by_owner';
          station.revision = (station.revision || 1) + 1;
          station.appliedRevision = station.revision;
          return json(res, 200, { ok: true });
        }
        return json(res, 200, { ok: true });
      }
      if (restPath === '/station/mode' && req.method === 'PUT') {
        const body = await readBody(req);
        const mode = body.mode === 'auto' ? 'auto' : 'playlist';
        station.mode = mode;
        if (mode === 'playlist') {
          const playlistId = body.playlist_id || station.selectedPlaylistId || 'library';
          station.selectedPlaylistId = playlistId;
          station.programPlaylistId = playlistId;
          station.effectivePlaylistId = playlistId;
        }
        station.revision = (station.revision || 1) + 1;
        station.appliedRevision = station.revision;
        const payload = extraStationStatePayload(station);
        return json(res, 200, {
          ...payload,
          station: payload,
          engine_synced: true,
          state_revision: station.revision,
          applied_revision: station.revision,
        });
      }
      if (restPath === '/queue' && req.method === 'GET') {
        return json(res, 200, {
          current: null,
          items: [],
          depth: 0,
          state_revision: station.revision,
          engine_synced: true,
          applied_revision: station.revision,
          remainder: { total: 0, offset: 0, limit: 50, items: [], cycle: 0, repeat_one: false },
        });
      }
      if (restPath === '/history') return json(res, 200, { items: [] });
      if (restPath === '/links') {
        return json(res, 200, stationLinksPayload(station, baseForRequest(req)));
      }
      if (restPath === '/settings' && req.method === 'GET') {
        return json(res, 200, { ...state.settings, default_playlist_id: station.default_playlist_id ?? state.settings.default_playlist_id, station_name: station.name, station_description: station.description || '', station_genre: station.genre || '', bitrate: effectiveSettings(station).bitrate, timezone: effectiveSettings(station).timezone, default_transition: effectiveSettings(station).transition });
      }
      if (restPath === '/storage') {
        const active = stationActiveLocalTracks(station);
        return json(res, 200, {
          tracks: active.length,
          bytes: tracksBytes(active),
          cover_bytes: 0,
          db_bytes: 4096,
          free_bytes: stateMedia.disk.freeBytes,
          total_bytes: stateMedia.disk.totalBytes,
          limit_gb: 0,
        });
      }
      if (restPath === '/storage/disk') {
        if (stateMedia.disk.fail) {
          return json(res, 503, { detail: { code: 'disk_status_unavailable', message: 'Не удалось получить данные о месте на диске.' } });
        }
        return json(res, 200, stationDiskPayload());
      }
      if (restPath === '/services') return json(res, 200, { services: servicesPayload().services.filter((service) => service.id !== 'icecast') });
      if (restPath === '/tracks' && req.method === 'GET') {
        const q = (url.searchParams.get('q') || '').toLowerCase();
        const limit = Number(url.searchParams.get('limit') || 50);
        const offset = Number(url.searchParams.get('offset') || 0);
        const sort = url.searchParams.get('sort') || 'created';
        const order = url.searchParams.get('order') === 'asc' ? 'asc' : 'desc';
        const hasProposalFilter = ['1', 'true', 'yes', 'on'].includes(
          String(url.searchParams.get('has_proposal') || '').toLowerCase(),
        );
        const active = stationActiveLocalTracks(station);
        let filtered = active.filter(
          (track) => !q || `${track.title} ${track.artist ?? ''} ${track.album ?? ''}`.toLowerCase().includes(q),
        );
        filtered = [...filtered].sort((a, b) => {
          let left;
          let right;
          if (sort === 'title') {
            left = a.title;
            right = b.title;
          } else if (sort === 'artist') {
            left = a.artist ?? '';
            right = b.artist ?? '';
          } else if (sort === 'album') {
            left = a.album ?? '';
            right = b.album ?? '';
          } else if (sort === 'duration') {
            left = a.duration ?? 0;
            right = b.duration ?? 0;
          } else {
            left = a.created_at ?? '';
            right = b.created_at ?? '';
          }
          const result = typeof left === 'number' && typeof right === 'number'
            ? left - right
            : String(left).localeCompare(String(right), 'ru');
          return order === 'asc' ? result : -result;
        });
        const proposalTracksTotal = filtered.filter((track) =>
          Boolean(enrichmentProposalSummary(track.id)),
        ).length;
        if (hasProposalFilter) {
          filtered = filtered.filter((track) => Boolean(enrichmentProposalSummary(track.id)));
        }
        return json(res, 200, {
          items: filtered
            .slice(offset, offset + limit)
            .map((track) => ({
              ...trackWithCounts(track),
              proposal: enrichmentProposalSummary(track.id),
            })),
          total: filtered.length,
          library: { count: active.length, bytes: tracksBytes(active) },
          proposal_tracks_total: proposalTracksTotal,
        });
      }
      if (restPath === '/enrichment/status' && req.method === 'GET') {
        return json(res, 200, enrichmentStatusPayload(station));
      }
      if (restPath === '/tracks/' || restPath.startsWith('/tracks/') || restPath.startsWith('/uploads/') || restPath.startsWith('/uploads/batch/')) {
        req._station = station;
      } else if (restPath === '/components' || restPath === '/schedule') {
        return json(res, 200, { rules: [], timezone: effectiveSettings(station).timezone, enabled: true });
      } else if (restPath === '/rotation') {
        return json(res, 200, { mode: 'sequential', items: [] });
      } else {
        return json(res, 200, { ok: true });
      }
    }
    route = `/api/admin${restPath || ''}`;
  }

  if (route.startsWith('/api/admin/')) {
    if (!isAuth(req)) return json(res, 401, { detail: { code: 'auth_required', message: 'Требуется вход' } });
    if (state.mockUser.role !== 'owner' && route === '/api/admin/stations') {
      return json(res, 200, { stations: [] });
    }
    if (route === '/api/admin/enrichment/status' && req.method === 'GET') {
      return json(res, 200, enrichmentStatusPayload(state.station));
    }

    if (route === '/api/admin/tracks' && req.method === 'GET') {
      const q = (url.searchParams.get('q') || '').toLowerCase();
      const limit = Number(url.searchParams.get('limit') || 50);
      const offset = Number(url.searchParams.get('offset') || 0);
      const hasProposalFilter = ['1', 'true', 'yes', 'on'].includes(
        String(url.searchParams.get('has_proposal') || '').toLowerCase(),
      );
      let filtered = tracks.filter(
        (track) =>
          !track.pending_delete &&
          (!q || `${track.title} ${track.artist} ${track.album}`.toLowerCase().includes(q)),
      );
      // The deterministic mock keeps the seeded array order so older UI
      // scenarios can address t1/t6/t7 on the first page; proposal filtering
      // is applied without changing existing ordering semantics.
      const proposalTracksTotal = filtered.filter((track) =>
        Boolean(enrichmentProposalSummary(track.id)),
      ).length;
      if (hasProposalFilter) {
        filtered = filtered.filter((track) => Boolean(enrichmentProposalSummary(track.id)));
      }
      const active = activeTracks();
      return json(res, 200, {
        items: filtered
          .slice(offset, offset + limit)
          .map((track) => ({
            ...trackWithCounts(track),
            proposal: enrichmentProposalSummary(track.id),
          })),
        total: filtered.length,
        library: { count: active.length, bytes: tracksBytes(active) },
        proposal_tracks_total: proposalTracksTotal,
      });
    }
    if (route === '/api/admin/tracks/ids') {
      const q = (url.searchParams.get('q') || '').toLowerCase();
      const exclude = url.searchParams.get('exclude_playlist_id');
      const existing = exclude && exclude !== 'library' ? state.playlists[exclude]?.membership ?? new Set() : new Set();
      const ids = tracks
        .filter((track) => !track.pending_delete)
        .filter((track) => !q || `${track.title} ${track.artist} ${track.album}`.toLowerCase().includes(q))
        .filter((track) => !existing.has(track.id))
        .map((track) => track.id);
      return json(res, 200, { ids, total: ids.length });
    }

    if (route === '/api/admin/tracks/upload' && req.method === 'POST') {
      const uploadStation =
        req._station && !isPrimaryStation(req._station) ? ensureStationRuntime(req._station, req._station.desired || 'stopped') : null;
      const attempt = {
        filename: null,
        batch_id: null,
        started_at: nowIso(),
        body_complete: false,
        received_at: null,
      };
      stateMedia.uploadAttempts.push(attempt);
      const body = await readRawComplete(req);
      attempt.body_complete = body.complete;
      attempt.received_at = nowIso();
      if (!body.complete) {
        // Тело не получено полностью: импорт ещё не начался, как и в backend.
        return;
      }
      const buffer = body.buffer;
      const filename = multipartFilename(buffer);
      const requestedBatch = multipartField(buffer, 'batch_id');
      attempt.filename = filename;
      attempt.batch_id = requestedBatch || null;
      // Реальный backend обрабатывает полученное тело синхронно; обрыв
      // клиента во время обработки не отменяет импорт, просто ответ не дойдёт.
      const respond = (code, payload) => {
        if (res.destroyed || res.writableEnded) return undefined;
        try {
          return json(res, code, payload);
        } catch {
          return undefined;
        }
      };
      if (stateMedia.disk.uploadDelayMs > 0) {
        await new Promise((resolve) => setTimeout(resolve, stateMedia.disk.uploadDelayMs));
      }
      const lower = filename.toLowerCase();
      const base = filename.replace(/\.[^.]+$/, '');
      const size = Math.max(1024, buffer.length);
      const spaceDenial = () => {
        const disk = stateMedia.disk;
        const available = currentDiskAvailable(
          disk.freeBytes,
          disk.systemReserveBytes,
          disk.reservedBytes,
          disk.availableOverride,
        );
        const message = `Недостаточно свободного места на диске для загрузки файла. Доступно для загрузки: ${formatMockBytes(available)}.`;
        return {
          message,
          detail: {
            code: 'not_enough_space',
            message,
            available_bytes: available,
            requested_bytes: size,
            free_bytes: disk.freeBytes,
            total_bytes: disk.totalBytes,
            reserved_bytes: disk.reservedBytes,
            total_reserved_bytes: disk.reservedBytes,
            floor_bytes: disk.systemReserveBytes,
            min_free_bytes: disk.systemReserveBytes,
          },
        };
      };
      if (stateMedia.disk.upload507Middleware) {
        // Like UploadSpaceMiddleware: reject before the route runs, so no
        // batch is created and no error item is recorded in it.
        const denial = spaceDenial();
        return respond(507, { detail: denial.detail });
      }
      let batch = requestedBatch ? stateMedia.batches.get(requestedBatch) : null;
      if (!batch) {
        batch = { id: requestedBatch || nextId('b'), items: [], cancelled: false, station: uploadStation };
        stateMedia.batches.set(batch.id, batch);
      }
      const batchStation =
        batch.station && !isPrimaryStation(batch.station)
          ? batch.station
          : uploadStation;
      if (stateMedia.disk.upload507) {
        const denial = spaceDenial();
        batch.items.push({
          id: nextId('u'),
          filename,
          size,
          state: 'error',
          reason: null,
          metadata: null,
          matches: [],
          decision: null,
          error: denial.message,
        });
        return respond(507, { detail: denial.detail });
      }
      if (lower.includes('bad')) {
        const item = {
          id: nextId('u'),
          filename,
          size,
          state: 'error',
          reason: null,
          metadata: null,
          matches: [],
          decision: null,
          error: 'Файл повреждён или не читается',
        };
        batch.items.push(item);
        return respond(422, {
          detail: { code: 'invalid_audio', message: 'Файл повреждён или не читается' },
        });
      }
      if (lower.includes('dup') || lower.includes('copy') || lower.includes('same')) {
        const kind = lower.includes('same') ? 'content' : lower.includes('possible') ? 'possible' : 'tags';
        const match = byId.get(lower.includes('second') ? 't3' : 't1');
        const metadata = {
          title: base,
          artist: 'Новый артист',
          album: 'Копии',
          duration: 201,
          size,
          bitrate: 320,
          cover_url: COVER,
        };
        const item = {
          id: nextId('u'),
          filename,
          size,
          state: 'pending',
          reason: kind,
          metadata,
          matches: [
            { duplicate_kind: kind, track: comparison(match) },
            ...(kind === 'tags'
              ? [
                  { duplicate_kind: 'possible', track: comparison(byId.get('t3')) },
                  { duplicate_kind: 'possible', track: comparison(byId.get('t2')) },
                ]
              : []),
          ],
          decision: null,
          error: null,
          identical: kind === 'content',
        };
        decoratePending(item);
        if (stateMedia.noTargetOnce) {
          stateMedia.noTargetOnce = false;
          item.matches = [];
          item.replace_candidates = [];
          item.replace_target = null;
          item.can_replace = false;
        }
        batch.items.push(item);
        return respond(202, {
          status: 'pending',
          pending: {
            id: item.id,
            reason: kind,
            metadata,
            matches: item.matches,
            decision: null,
          },
          batch_id: batch.id,
        });
      }
      const id = nextId('up');
      const track = {
        id,
        title: base,
        artist: 'Новый артист',
        album: 'Свежие загрузки',
        genre: 'Ambient',
        year: 2026,
        duration: 187,
        bitrate: 320,
        size,
        ext: 'mp3',
        sha256: `sha-${id}`,
        path: `music/${id}.mp3`,
        cover_url: COVER,
        cover_kind: 'file',
        is_duplicate: false,
        duplicate_kind: null,
        duplicate_of: null,
        can_revert_cover: false,
        source_filename: filename,
        play_count: 0,
        pending_delete: false,
        created_at: nowIso(),
        updated_at: nowIso(),
        stream_url: `/api/admin/tracks/${id}/stream`,
      };
      if (batchStation) {
        ensureStationRuntime(batchStation, batchStation.desired || 'stopped');
        batchStation.localTracks.unshift(track);
        byId.set(id, track);
        batchStation.revision = (batchStation.revision || 1) + 1;
        batchStation.appliedRevision = batchStation.revision;
        if (batchStation.programPlaylistId === 'library' && batchStation.desired === 'playing') {
          batchStation.queueRevision = (batchStation.queueRevision || 0) + 1;
        }
      } else {
        tracks.unshift(track);
        byId.set(id, track);
        state.revision += 1;
        if (state.programPlaylistId === 'library' && state.desired === 'playing') {
          state.appliedRevision = state.pendingSyncOnAdd ? state.revision - 1 : state.revision;
          state.queueRevision += 1;
          state.queue.push({ id: nextId('pos'), trackId: id, manual: false, prepared: false });
        }
      }
      batch.items.push({
        id: nextId('u'),
        filename,
        size,
        state: 'added',
        reason: null,
        metadata: null,
        matches: [],
        decision: null,
        error: null,
      });
      const activeLibrary = batchStation
        ? batchStation.programPlaylistId === 'library' && batchStation.desired === 'playing'
        : state.programPlaylistId === 'library' && state.desired === 'playing';
      const application = activeLibrary
        ? state.pendingSyncOnAdd
          ? 'pending'
          : 'applied'
        : 'saved';
      return respond(201, {
        status: 'added',
        track,
        batch_id: batch.id,
        application,
        in_current_cycle: activeLibrary,
        engine_synced: application === 'applied',
        state_revision: batchStation ? batchStation.revision : state.revision,
        applied_revision: batchStation ? batchStation.appliedRevision : state.appliedRevision,
      });
    }

    const batchMatch = route.match(/^\/api\/admin\/uploads\/([^/]+)$/);
    if (batchMatch && req.method === 'GET') {
      const batch = stateMedia.batches.get(decodeURIComponent(batchMatch[1]));
      if (!batch) return json(res, 404, { detail: { code: 'batch_not_found', message: 'Пакет не найден' } });
      return json(res, 200, { batch: batchPayload(batch) });
    }

    function applyDecision(item, action, station = null) {
      item.decision = action;
      item.state = action === 'save' ? 'saved' : 'skipped';
      if (action === 'save') {
        const id = nextId('up');
        const source = item.matches[0]?.track;
        const track = {
          id,
          title: item.metadata?.title || item.filename,
          artist: item.metadata?.artist || 'Новый артист',
          album: item.metadata?.album || 'Копии',
          genre: 'Ambient',
          year: 2026,
          duration: item.metadata?.duration ?? 201,
          bitrate: item.metadata?.bitrate ?? 320,
          size: item.metadata?.size ?? item.size,
          ext: 'mp3',
          sha256: `sha-${id}`,
          path: `music/${id}.mp3`,
          cover_url: item.metadata?.cover_url ?? COVER,
          cover_kind: 'file',
          is_duplicate: true,
          duplicate_kind: item.reason,
          duplicate_of: source?.id ?? 't1',
          can_revert_cover: false,
          source_filename: item.filename,
          play_count: 0,
          pending_delete: false,
          created_at: nowIso(),
          updated_at: nowIso(),
          stream_url: `/api/admin/tracks/${id}/stream`,
        };
        const targetStation = station && !isPrimaryStation(station) ? ensureStationRuntime(station, station.desired || 'stopped') : null;
        if (targetStation) {
          targetStation.localTracks.unshift(track);
          byId.set(id, track);
          targetStation.revision = (targetStation.revision || 1) + 1;
          targetStation.appliedRevision = targetStation.revision;
          if (targetStation.programPlaylistId === 'library') targetStation.queueRevision = (targetStation.queueRevision || 0) + 1;
        } else {
          tracks.unshift(track);
          byId.set(id, track);
          if (state.programPlaylistId === 'library') {
            state.revision += 1;
            state.appliedRevision = state.revision;
            state.queueRevision += 1;
            state.queue.push({ id: nextId('pos'), trackId: id, manual: false, prepared: false });
          }
        }
      }
    }

    function applyReplace(item, target, station = null) {
      const targetStation = station && !isPrimaryStation(station) ? ensureStationRuntime(station, station.desired || 'stopped') : null;
      const metadata = item.metadata || {};
      const oldPath = target.path;
      if (target.id === state.currentTrackId) {
        // The running instance keeps the duration it started with, even if the
        // same track is replaced again before it finishes.
        const alreadyFrozen =
          state.frozenPlayback &&
          state.frozenPlayback.trackId === target.id &&
          state.frozenPlayback.startedAt === state.startedAt;
        if (!alreadyFrozen) {
          state.frozenPlayback = {
            trackId: target.id,
            startedAt: state.startedAt,
            duration: target.duration,
          };
        }
      }
      target.duration = metadata.duration ?? target.duration;
      target.size = metadata.size ?? item.size ?? target.size;
      target.bitrate = metadata.bitrate ?? target.bitrate;
      target.source_filename = item.filename;
      target.sha256 = `sha-replaced-${Date.now()}-${Math.random().toString(16).slice(2, 8)}`;
      target.path = `music/${target.id}-${Math.random().toString(16).slice(2, 8)}.mp3`;
      target.replaced_at = nowIso();
      target.updated_at = target.replaced_at;
      item.state = 'replaced';
      item.decision = 'replace';
      item.decision_target = target.id;
      item.replace_candidates = [];
      item.can_replace = false;
      item.replace_target = null;
      if (targetStation) {
        targetStation.revision = (targetStation.revision || 1) + 1;
        targetStation.queueRevision = (targetStation.queueRevision || 0) + 1;
        targetStation.appliedRevision = targetStation.revision;
      } else {
        state.revision += 1;
        state.queueRevision += 1;
        state.appliedRevision = state.revision;
      }
      return oldPath;
    }

    function decideReplace(res, found, body) {
      const { item } = found;
      const replaceStation = found.batch?.station && !isPrimaryStation(found.batch.station) ? found.batch.station : null;
      const rev = () => (replaceStation ? replaceStation.revision : state.revision);
      const appliedRev = () => (replaceStation ? replaceStation.appliedRevision : state.appliedRevision);
      stateMedia.replaceAttempts += 1;
      stateMedia.requests.push({
        action: 'replace',
        pending_id: item.id,
        track_id: body.track_id ? String(body.track_id) : null,
      });
      const candidates = item.replace_candidates || [];
      if (item.identical) {
        const target = candidates[0] ? byId.get(candidates[0].id) : null;
        return json(res, 200, {
          status: 'identical',
          replaced: false,
          identical: true,
          track_id: target?.id ?? null,
          track: target ? trackWithCounts(target) : null,
          engine_synced: true,
          state_revision: rev(),
          applied_revision: appliedRev(),
        });
      }
      if (body.track_id && !candidates.some((candidate) => candidate.id === String(body.track_id))) {
        return json(res, 422, {
          detail: {
            code: 'invalid_target',
            message: 'Выбранный трек не входит в список совпадений.',
          },
        });
      }
      if (stateMedia.replaceStaleOnce) {
        stateMedia.replaceStaleOnce = false;
        return json(res, 409, {
          detail: {
            code: 'stale_match',
            message: 'Совпадение изменилось. Проверьте трек и подтвердите замену.',
          },
        });
      }
      if (stateMedia.replaceFailOnce || stateMedia.replaceFailAttempt) {
        const fail =
          stateMedia.replaceFailOnce ||
          stateMedia.replaceAttempts === stateMedia.replaceFailAttempt;
        stateMedia.replaceFailOnce = false;
        if (stateMedia.replaceFailAttempt && fail) stateMedia.replaceFailAttempt = 0;
        if (fail) {
          return json(res, 507, {
            detail: {
              code: 'replace_failed',
              message: 'Не удалось заменить файл. Проверьте свободное место и повторите.',
            },
          });
        }
      }
      let target = null;
      if (body.track_id) target = byId.get(String(body.track_id)) ?? null;
      else if (candidates.length === 1) target = byId.get(candidates[0].id) ?? null;
      else if (candidates.length > 1) {
        return json(res, 422, {
          detail: {
            code: 'ambiguous_target',
            message: 'Найдено несколько совпадений. Выберите трек для замены.',
          },
        });
      }
      if (!target) {
        return json(res, 409, {
          detail: {
            code: 'stale_match',
            message: 'Совпадение изменилось. Проверьте трек и подтвердите замену.',
          },
        });
      }
      applyReplace(item, target, replaceStation);
      return json(res, 200, {
        status: 'replaced',
        replaced: true,
        identical: false,
        track_id: target.id,
        track: trackWithCounts(target),
        application: 'applied',
        engine_synced: true,
        state_revision: rev(),
        applied_revision: appliedRev(),
      });
    }

    const decideMatch = route.match(/^\/api\/admin\/uploads\/([^/]+)\/decide$/);
    if (decideMatch && req.method === 'POST') {
      const body = await readBody(req);
      const action =
        body.action === 'skip' || body.action === 'replace' ? body.action : 'save';
      let found = null;
      for (const batch of stateMedia.batches.values()) {
        const item = batch.items.find((entry) => entry.id === decodeURIComponent(decideMatch[1]));
        if (item) found = { batch, item };
      }
      if (!found) return json(res, 404, { detail: { code: 'pending_not_found', message: 'Файл не найден' } });
      if (found.item.decision) {
        if (found.item.decision === action) {
          if (action === 'replace') return decideReplace(res, found, body);
          return json(res, 200, { ok: true, already: true });
        }
        return json(res, 409, {
          detail: { code: 'already_decided', message: 'Решение уже принято' },
        });
      }
      if (action === 'replace') return decideReplace(res, found, body);
      stateMedia.requests.push({
        action,
        pending_id: found.item.id,
        track_id: null,
      });
      applyDecision(found.item, action, found.batch?.station ?? null);
      return json(res, 200, { ok: true, batch: batchPayload(found.batch) });
    }

    const batchDecideMatch = route.match(/^\/api\/admin\/uploads\/batch\/([^/]+)\/decide$/);
    if (batchDecideMatch && req.method === 'POST') {
      const body = await readBody(req);
      const action =
        body.action === 'skip' || body.action === 'replace' ? body.action : 'save';
      const query = String(body.query || '').toLowerCase();
      const batch = stateMedia.batches.get(decodeURIComponent(batchDecideMatch[1]));
      if (!batch) return json(res, 404, { detail: { code: 'batch_not_found', message: 'Пакет не найден' } });
      const selected = batch.items.filter(
        (item) =>
          item.state === 'pending' &&
          !item.decision &&
          (!query ||
            `${item.filename} ${item.metadata?.title || ''} ${item.metadata?.artist || ''}`
              .toLowerCase()
              .includes(query)),
      );
      if (action === 'replace') {
        let replaced = 0;
        let skipped = 0;
        let failed = 0;
        let conflicts = 0;
        let identical = 0;
        const items = [];
        const claimed = new Set();
        for (const item of selected) {
          const candidates = item.replace_candidates || [];
          if (item.identical) {
            identical += 1;
            items.push({ id: item.id, status: 'identical', track_id: candidates[0]?.id ?? null, error: null });
            continue;
          }
          if (candidates.length !== 1) {
            failed += 1;
            items.push({
              id: item.id,
              status: 'failed',
              track_id: null,
              error: 'Нужен явный выбор трека для замены.',
            });
            continue;
          }
          const target = byId.get(candidates[0].id);
          if (!target) {
            failed += 1;
            items.push({ id: item.id, status: 'stale', track_id: candidates[0].id, error: 'Совпадение изменилось.' });
            continue;
          }
          if (claimed.has(target.id)) {
            conflicts += 1;
            items.push({
              id: item.id,
              status: 'conflict',
              track_id: target.id,
              error: 'Несколько файлов претендуют на один трек. Выберите одну версию.',
            });
            continue;
          }
          claimed.add(target.id);
          applyReplace(item, target, batch?.station ?? null);
          replaced += 1;
          items.push({ id: item.id, status: 'replaced', track_id: target.id, error: null });
        }
        return json(res, 200, {
          replaced,
          skipped,
          failed,
          conflicts,
          identical,
          items,
          application: 'applied',
          engine_synced: true,
          state_revision: state.revision,
          applied_revision: state.appliedRevision,
          batch: batchPayload(batch),
        });
      }
      for (const item of selected) applyDecision(item, action, batch?.station ?? null);
      return json(res, 200, { ok: true, batch: batchPayload(batch) });
    }

    const batchCancelMatch = route.match(/^\/api\/admin\/uploads\/batch\/([^/]+)\/cancel$/);
    if (batchCancelMatch && req.method === 'POST') {
      const batch = stateMedia.batches.get(decodeURIComponent(batchCancelMatch[1]));
      if (!batch) return json(res, 404, { detail: { code: 'batch_not_found', message: 'Пакет не найден' } });
      for (const item of batch.items) {
        if (item.state === 'pending' && !item.decision) applyDecision(item, 'skip', batch?.station ?? null);
      }
      batch.cancelled = true;
      return json(res, 200, { ok: true, batch: batchPayload(batch) });
    }

    const downloadMatch = route.match(/^\/api\/admin\/tracks\/([^/]+)\/download$/);
    if (downloadMatch && req.method === 'GET') {
      const track = byId.get(decodeURIComponent(downloadMatch[1]));
      if (!track) return json(res, 404, { detail: { code: 'track_not_found', message: 'Трек не найден' } });
      const mode = url.searchParams.get('mode') === 'original' ? 'original' : 'tags';
      const filename = `${track.artist || 'Без исполнителя'} - ${track.title}.${track.ext || 'mp3'}`;
      res.writeHead(200, {
        'Content-Type': 'audio/mpeg',
        'Content-Disposition': `attachment; filename*=UTF-8''${encodeURIComponent(filename)}`,
        'X-Mock-Mode': mode,
      });
      return res.end(Buffer.from(`MOCK-AUDIO:${track.id}:${mode}`));
    }

    const trackCoverMatch = route.match(/^\/api\/admin\/tracks\/([^/]+)\/cover$/);
    if (trackCoverMatch && (req.method === 'POST' || req.method === 'DELETE')) {
      const track = byId.get(decodeURIComponent(trackCoverMatch[1]));
      if (!track) return json(res, 404, { detail: { code: 'track_not_found', message: 'Трек не найден' } });
      if (req.method === 'POST') {
        await readRaw(req);
        track.cover_url = COVER;
        track.cover_kind = 'custom';
        track.can_revert_cover = true;
      } else {
        track.cover_url = COVER;
        track.cover_kind = 'file';
        track.can_revert_cover = false;
      }
      track.updated_at = nowIso();
      return json(res, 200, { track });
    }

    const playNowMatch = route.match(/^\/api\/admin\/tracks\/([^/]+)\/play-now$/);
    if (playNowMatch && req.method === 'POST') {
      const id = decodeURIComponent(playNowMatch[1]);
      if (byId.has(id)) {
        if (state.currentTrackId) {
          state.queue.unshift({
            id: nextId('pos'),
            trackId: state.currentTrackId,
            manual: false,
            prepared: false,
          });
        }
        state.currentTrackId = id;
        state.currentSource = manualSourcePayload();
        state.startedAt = nowIso();
        state.queue = state.queue.filter((item) => item.trackId !== id);
        state.queueRevision += 1;
        state.historyRevision += 1;
        state.revision += 1;
        state.appliedRevision = state.revision;
      }
      return json(res, 200, queueResult());
    }
    const playNextMatch = route.match(/^\/api\/admin\/tracks\/([^/]+)\/play-next$/);
    if (playNextMatch && req.method === 'POST') {
      const id = decodeURIComponent(playNextMatch[1]);
      if (byId.has(id)) {
        state.queue = state.queue.filter((item) => item.trackId !== id);
        state.queue.unshift({ id: nextId('pos'), trackId: id, manual: true, prepared: false });
        state.queueRevision += 1;
        state.revision += 1;
        state.appliedRevision = state.revision;
      }
      return json(res, 200, queueResult());
    }
    const enqueueMatch = route.match(/^\/api\/admin\/tracks\/([^/]+)\/queue$/);
    if (enqueueMatch && req.method === 'POST') {
      const id = decodeURIComponent(enqueueMatch[1]);
      if (byId.has(id) && !state.queue.some((item) => item.trackId === id)) {
        state.queue.push({ id: nextId('pos'), trackId: id, manual: true, prepared: false });
        state.queueRevision += 1;
        state.revision += 1;
        state.appliedRevision = state.revision;
      }
      return json(res, 200, queueResult());
    }
    if (route === '/api/admin/tracks/bulk-delete' && req.method === 'POST') {
      const body = await readBody(req);
      const mode = body.mode === 'now' ? 'now' : 'after';
      const requestedIds = [...new Set((body.ids || []).map((id) => String(id)))];
      const marked = [];
      const notFound = [];
      const currentIds = [];
      for (const id of requestedIds) {
        const track = byId.get(id);
        if (!track) {
          notFound.push(id);
          continue;
        }
        if (state.currentTrackId === id) currentIds.push(id);
        track.pending_delete = true;
        marked.push(id);
        for (const playlist of Object.values(state.playlists)) {
          playlist.membership.delete(id);
        }
        state.queue = state.queue.filter((item) => item.trackId !== id);
      }
      if (
        mode === 'now' &&
        currentIds.length > 0 &&
        state.desired === 'playing' &&
        state.mockC.deleteSyncFail
      ) {
        const pendingReasons = {};
        const pendingReasonCodes = {};
        const fileRemovedMap = {};
        const sharedFileMap = {};
        for (const id of marked) {
          pendingReasons[id] =
            'Движок ещё не подтвердил новую очередь — удаление повторится автоматически.';
          pendingReasonCodes[id] = 'queue_sync_failed';
          fileRemovedMap[id] = false;
          sharedFileMap[id] = false;
        }
        state.queueRevision += 1;
        state.revision += 1;
        return json(res, 502, {
          detail: {
            code: 'engine_sync_failed',
            message:
              'Не удалось подтвердить очередь перед удалением. Треки исключены и будут удалены позже.',
            marked,
            track_ids: marked,
            deleted: [],
            pending: marked,
            pending_reasons: pendingReasons,
            pending_reason_codes: pendingReasonCodes,
            file_removed: fileRemovedMap,
            shared_files: sharedFileMap,
            mode,
            current: currentIds,
            skipped: false,
          },
        });
      }
      let skipped = false;
      if (mode === 'now' && currentIds.length > 0 && state.desired === 'playing') {
        const nextIndex = state.queue.findIndex((item) => {
          const track = byId.get(item.trackId);
          return Boolean(track) && !track.pending_delete;
        });
        if (nextIndex >= 0) {
          const [next] = state.queue.splice(nextIndex, 1);
          state.currentTrackId = next.trackId;
          state.currentSource = next.manual ? manualSourcePayload() : effectiveSourcePayload();
          state.startedAt = nowIso();
        }
        skipped = true;
      }
      const purged = [];
      const pending = [];
      const currentSet = new Set(currentIds);
      for (const id of marked) {
        if (currentSet.has(id)) {
          pending.push(id);
          continue;
        }
        const track = byId.get(id);
        if (track) {
          const index = tracks.indexOf(track);
          if (index >= 0) tracks.splice(index, 1);
        }
        byId.delete(id);
        purged.push(id);
      }
      const pendingReasons = {};
      const fileRemoved = {};
      const sharedFiles = {};
      for (const id of marked) {
        const isPending = currentSet.has(id);
        fileRemoved[id] = !isPending;
        sharedFiles[id] = false;
        if (isPending) {
          pendingReasons[id] =
            'Трек ещё звучит в эфире — файл будет удалён после завершения или переключения.';
        }
      }
      state.queueRevision += 1;
      state.revision += 1;
      state.appliedRevision = state.revision;
      return json(res, 200, {
        marked,
        deleted: purged,
        purged,
        pending,
        not_found: notFound,
        current: currentIds,
        mode,
        skipped,
        pending_reasons: pendingReasons,
        file_removed: fileRemoved,
        shared_files: sharedFiles,
      });
    }
    const enrichmentCoverMatch = route.match(
      /^\/api\/admin\/tracks\/([^/]+)\/enrichment\/candidates\/([^/]+)\/cover$/,
    );
    if (enrichmentCoverMatch && req.method === 'GET') {
      const trackId = decodeURIComponent(enrichmentCoverMatch[1]);
      const candidateId = decodeURIComponent(enrichmentCoverMatch[2]);
      const proposal = state.enrichment.proposals.get(trackId);
      const candidate = proposal?.candidates?.find((item) => item.id === candidateId);
      if (!proposal || proposal.state !== 'open' || !candidate?.cover?.available) {
        return json(res, 404, { detail: { code: 'cover_not_found', message: 'Обложка не найдена.' } });
      }
      if (state.enrichment.coverFailIds.has(candidateId)) {
        return json(res, 404, { detail: { code: 'cover_not_found', message: 'Обложка не найдена.' } });
      }
      res.writeHead(200, {
        'Content-Type': 'image/svg+xml; charset=utf-8',
        'Cache-Control': 'private, max-age=0, no-store',
      });
      return res.end(candidateCoverSvg(candidateId));
    }

    const enrichmentGetMatch = route.match(/^\/api\/admin\/tracks\/([^/]+)\/enrichment$/);
    if (enrichmentGetMatch && req.method === 'GET') {
      const trackId = decodeURIComponent(enrichmentGetMatch[1]);
      const track = byId.get(trackId);
      if (!track || track.pending_delete) {
        return json(res, 404, { detail: { code: 'track_not_found', message: 'Трек не найден.' } });
      }
      return json(res, 200, trackEnrichmentGetPayload(track));
    }

    const enrichmentSearchMatch = route.match(/^\/api\/admin\/tracks\/([^/]+)\/enrichment\/search$/);
    if (enrichmentSearchMatch && req.method === 'POST') {
      const trackId = decodeURIComponent(enrichmentSearchMatch[1]);
      const track = byId.get(trackId);
      if (!track || track.pending_delete) {
        return json(res, 404, { detail: { code: 'track_not_found', message: 'Трек не найден.' } });
      }
      const body = await readBody(req);
      const g = state.enrichment;
      if (!g.autoEnabled) {
        return json(res, 409, {
          detail: { code: 'enrichment_disabled', message: 'Поиск тегов и обложек отключён в настройках.' },
        });
      }
      advanceEnrichmentSearch(trackId);
      const refinement = {};
      for (const key of ['title', 'artist', 'album']) {
        if (typeof body[key] === 'string' && body[key].trim()) refinement[key] = body[key].trim();
      }
      const existing = serializeEnrichmentProposal(g.proposals.get(trackId));
      if (Object.keys(refinement).length === 0 && existing) {
        return json(res, 200, {
          state: 'open',
          proposal: existing,
          track: trackWithCounts(track),
          version: enrichmentVersion(trackId),
          config_epoch: stationEnrichmentView(state.station).config_epoch,
        });
      }
      if (enrichmentMissingForTrack(track).length === 0) {
        g.proposals.delete(trackId);
        return json(res, 409, {
          detail: {
            code: 'not_available',
            message: 'Трек уже полностью заполнен. Поиск не требуется.',
          },
        });
      }
      g.proposals.delete(trackId);
      g.statusByTrack.set(trackId, 'processing');
      g.searchJobs.set(trackId, {
        readyAt: Date.now() + Math.max(0, Number(g.searchDelayMs || 0)),
        outcome: g.searchOutcome || 'proposal',
        refinement,
      });
      return json(res, 202, {
        state: 'searching',
        proposal: null,
        track: trackWithCounts(track),
        version: enrichmentVersion(trackId),
        config_epoch: stationEnrichmentView(state.station).config_epoch,
      });
    }

    const enrichmentApplyMatch = route.match(/^\/api\/admin\/tracks\/([^/]+)\/enrichment\/apply$/);
    if (enrichmentApplyMatch && req.method === 'POST') {
      const trackId = decodeURIComponent(enrichmentApplyMatch[1]);
      const track = byId.get(trackId);
      if (!track || track.pending_delete) {
        return json(res, 404, { detail: { code: 'track_not_found', message: 'Трек не найден.' } });
      }
      const body = await readBody(req);
      const g = state.enrichment;
      const idempotencyKey = req.headers['idempotency-key'] || body.idempotency_key || null;
      if (idempotencyKey && g.idempotent.has(String(idempotencyKey))) {
        const stored = g.idempotent.get(String(idempotencyKey));
        if (
          stored.proposal_id === body.proposal_id &&
          stored.candidate_id === body.candidate_id &&
          stored.track_id === trackId
        ) {
          return json(res, 200, { ...stored.response, idempotent: true });
        }
        return json(res, 409, {
          detail: { code: 'idempotency_conflict', message: 'Ключ запроса уже использован.' },
        });
      }
      const proposal = g.proposals.get(trackId);
      if (!proposal || proposal.state !== 'open' || proposal.id !== String(body.proposal_id || '')) {
        return json(res, 409, {
          detail: {
            code: 'proposal_stale',
            message: 'Предложение уже изменилось. Обновите данные.',
            track: trackWithCounts(track),
            proposal: serializeEnrichmentProposal(proposal),
            version: enrichmentVersion(trackId),
          },
        });
      }
      if (g.applyFailure === 'stale_conflict') {
        g.applyFailure = null;
        track.title = `${track.title} (изменено)`;
        track.updated_at = nowIso();
        bumpEnrichmentVersion(trackId);
        return json(res, 409, {
          detail: {
            code: 'stale_conflict',
            message: 'Данные трека уже изменились. Обновите окно.',
            track: trackWithCounts(track),
            proposal: serializeEnrichmentProposal(proposal),
            version: enrichmentVersion(trackId),
          },
        });
      }
      if (g.applyFailure === 'error') {
        g.applyFailure = null;
        return json(res, 500, {
          detail: { code: 'enrichment_error', message: 'Не удалось сохранить изменения.' },
        });
      }
      if (String(body.expected_version || '') !== enrichmentVersion(trackId)) {
        return json(res, 409, {
          detail: {
            code: 'stale_conflict',
            message: 'Данные трека уже изменились. Обновите окно.',
            track: trackWithCounts(track),
            proposal: serializeEnrichmentProposal(proposal),
            version: enrichmentVersion(trackId),
          },
        });
      }
      const candidate = (proposal.candidates || []).find(
        (item) => item.id === String(body.candidate_id || ''),
      );
      if (!candidate) {
        return json(res, 404, { detail: { code: 'candidate_not_found', message: 'Вариант не найден.' } });
      }
      const actions = body.actions && typeof body.actions === 'object' ? body.actions : {};
      const appliedFields = [];
      let coverApplied = false;
      const selectedFields = [];
      if (actions.tags && typeof actions.tags === 'object' && Array.isArray(actions.tags.fields)) {
        for (const field of actions.tags.fields) {
          if (!['title', 'artist', 'album', 'genre', 'year'].includes(field)) {
            return json(res, 422, { detail: { code: 'invalid_change', message: 'Недопустимое поле тега.' } });
          }
          const change = candidate.changes?.[field];
          if (!change) {
            return json(res, 422, {
              detail: { code: 'invalid_change', message: 'Поле не предлагается этим вариантом.' },
            });
          }
          selectedFields.push(field);
        }
      }
      for (const field of selectedFields) {
        const change = candidate.changes[field];
        const value = change?.to ?? candidate.tags?.[field] ?? null;
        if (field === 'year') {
          const year = Number(value);
          if (Number.isFinite(year)) {
            track.year = year;
            appliedFields.push(field);
          }
        } else if (value !== null && value !== undefined && String(value).trim() !== '') {
          track[field] = String(value);
          appliedFields.push(field);
        }
      }
      if (actions.cover) {
        if (g.applyFailure === 'cover_unavailable') {
          g.applyFailure = null;
          g.coverFailIds.add(candidate.id);
          return json(res, 409, {
            detail: { code: 'cover_unavailable', message: 'Обложка варианта недоступна.' },
          });
        }
        if (
          !candidate.cover?.available ||
          g.coverFailIds.has(candidate.id) ||
          (proposal.rejectedParts || []).includes('cover')
        ) {
          return json(res, 409, {
            detail: { code: 'cover_unavailable', message: 'Обложка варианта недоступна.' },
          });
        }
        track.cover_url = COVER;
        track.cover_kind = 'custom';
        track.can_revert_cover = true;
        coverApplied = true;
      }
      if (appliedFields.length === 0 && !coverApplied) {
        return json(res, 409, { detail: { code: 'no_changes', message: 'Нет изменений для применения.' } });
      }
      track.updated_at = nowIso();
      g.proposals.delete(trackId);
      g.statusByTrack.set(trackId, enrichmentMissingForTrack(track).length === 0 ? 'complete' : 'idle');
      const version = bumpEnrichmentVersion(trackId);
      const response = {
        track: trackWithCounts(track),
        proposal: null,
        version,
        applied: {
          fields: appliedFields,
          cover: coverApplied,
          scope:
            appliedFields.length > 0 && coverApplied
              ? 'all'
              : appliedFields.length > 0
                ? 'tags'
                : 'cover',
        },
      };
      if (idempotencyKey) {
        g.idempotent.set(String(idempotencyKey), {
          track_id: trackId,
          proposal_id: String(body.proposal_id || ''),
          candidate_id: String(body.candidate_id || ''),
          response,
        });
      }
      return json(res, 200, response);
    }

    const enrichmentRejectMatch = route.match(/^\/api\/admin\/tracks\/([^/]+)\/enrichment\/reject$/);
    if (enrichmentRejectMatch && req.method === 'POST') {
      const trackId = decodeURIComponent(enrichmentRejectMatch[1]);
      const track = byId.get(trackId);
      if (!track || track.pending_delete) {
        return json(res, 404, { detail: { code: 'track_not_found', message: 'Трек не найден.' } });
      }
      const body = await readBody(req);
      const g = state.enrichment;
      const proposal = g.proposals.get(trackId);
      if (!proposal || proposal.state !== 'open' || proposal.id !== String(body.proposal_id || '')) {
        return json(res, 409, {
          detail: {
            code: 'proposal_stale',
            message: 'Предложение уже изменилось. Обновите данные.',
            track: trackWithCounts(track),
            proposal: serializeEnrichmentProposal(proposal),
            version: enrichmentVersion(trackId),
          },
        });
      }
      if (String(body.expected_version || '') !== enrichmentVersion(trackId)) {
        return json(res, 409, {
          detail: {
            code: 'stale_conflict',
            message: 'Данные трека уже изменились. Обновите окно.',
            track: trackWithCounts(track),
            proposal: serializeEnrichmentProposal(proposal),
            version: enrichmentVersion(trackId),
          },
        });
      }
      const scope = ['tags', 'cover'].includes(body.scope) ? body.scope : 'all';
      if (scope === 'all') {
        proposal.rejectedParts = ['tags', 'cover'];
        proposal.actions = [];
        g.proposals.delete(trackId);
        g.statusByTrack.set(trackId, 'rejected');
      } else {
        proposal.rejectedParts = Array.from(new Set([...(proposal.rejectedParts || []), scope]));
        proposal.actions = (proposal.actions || []).filter((action) => action !== scope);
        if (proposal.actions.length === 0) {
          g.proposals.delete(trackId);
          g.statusByTrack.set(trackId, 'rejected');
        } else {
          g.statusByTrack.set(trackId, 'proposal');
        }
      }
      const updated = g.proposals.get(trackId) || null;
      return json(res, 200, {
        track: trackWithCounts(track),
        proposal: serializeEnrichmentProposal(updated),
        version: enrichmentVersion(trackId),
      });
    }

    const enrichmentUndoMatch = route.match(/^\/api\/admin\/tracks\/([^/]+)\/enrichment\/undo$/);
    if (enrichmentUndoMatch && req.method === 'POST') {
      const trackId = decodeURIComponent(enrichmentUndoMatch[1]);
      const track = byId.get(trackId);
      if (!track || track.pending_delete) {
        return json(res, 404, { detail: { code: 'track_not_found', message: 'Трек не найден.' } });
      }
      const g = state.enrichment;
      const undo = g.undo.get(trackId);
      if (!undo) {
        return json(res, 409, { detail: { code: 'undo_unavailable', message: 'Отменять нечего.' } });
      }
      for (const [field, info] of Object.entries(undo.fields || {})) {
        if (track[field] !== info.after) {
          return json(res, 409, {
            detail: { code: 'stale_conflict', message: 'Данные уже изменились. Отмена недоступна.' },
          });
        }
      }
      for (const [field, info] of Object.entries(undo.fields || {})) {
        track[field] = info.before;
      }
      if (undo.cover) {
        if (track.cover_url !== undo.cover.after) {
          return json(res, 409, {
            detail: { code: 'stale_conflict', message: 'Обложка уже изменилась. Отмена недоступна.' },
          });
        }
        track.cover_url = undo.cover.before;
        track.cover_kind = undo.cover.beforeKind;
      }
      track.updated_at = nowIso();
      g.undo.delete(trackId);
      const version = bumpEnrichmentVersion(trackId);
      return json(res, 200, {
        track: trackWithCounts(track),
        proposal: null,
        version,
      });
    }

    if (/^\/api\/admin\/tracks\/[^/]+$/.test(route) && (req.method === 'PUT' || req.method === 'PATCH')) {
      let patch;
      const track = byId.get(route.split('/').pop());
      if (req.method === 'PUT') {
        const buffer = await readRaw(req);
        patch = {
          title: multipartField(buffer, 'title') || track?.title,
          artist: multipartField(buffer, 'artist') || null,
          album: multipartField(buffer, 'album') || null,
          cover_action: multipartField(buffer, 'cover_action') || 'keep',
        };
        if (patch.cover_action === 'replace') {
          track.cover_kind = 'custom';
          track.cover_url = COVER;
          track.can_revert_cover = true;
        } else if (patch.cover_action === 'revert') {
          track.cover_kind = 'file';
          track.cover_url = track.original_cover_url ?? COVER;
          track.can_revert_cover = false;
        }
        delete patch.cover_action;
      } else {
        patch = await readBody(req);
      }
      if (track) {
        Object.assign(track, patch);
        track.updated_at = nowIso();
      }
      return json(res, 200, { track });
    }
    if (/^\/api\/admin\/tracks\/[^/]+$/.test(route) && req.method === 'DELETE') {
      const body = await readBody(req);
      const mode = body.mode === 'now' ? 'now' : 'after';
      const id = route.split('/').pop();
      const track = byId.get(id);
      if (!track) return json(res, 404, { detail: { code: 'track_not_found', message: 'Трек не найден' } });
      const wasCurrent = state.currentTrackId === id;
      const playlistsCount = userPlaylistCount(id);
      track.pending_delete = true;
      for (const playlist of Object.values(state.playlists)) {
        playlist.membership.delete(id);
      }
      state.queue = state.queue.filter((item) => item.trackId !== id);
      if (
        mode === 'now' &&
        wasCurrent &&
        state.desired === 'playing' &&
        state.mockC.deleteSyncFail
      ) {
        track.pending_delete_reason = 'queue_sync_failed';
        state.queueRevision += 1;
        state.revision += 1;
        return json(res, 502, {
          detail: {
            code: 'engine_sync_failed',
            message:
              'Не удалось подтвердить очередь перед удалением. Трек исключён и будет удалён позже.',
            track_id: id,
            deleted: false,
            pending: true,
            pending_reason:
              'Движок ещё не подтвердил новую очередь — удаление повторится автоматически.',
            pending_reason_code: 'queue_sync_failed',
            file_removed: false,
            shared_file: false,
            mode,
            current: true,
            skipped: false,
          },
        });
      }
      let skipped = false;
      if (mode === 'now' && wasCurrent && state.desired === 'playing') {
        const nextIndex = state.queue.findIndex((item) => {
          const nextTrack = byId.get(item.trackId);
          return Boolean(nextTrack) && !nextTrack.pending_delete;
        });
        if (nextIndex >= 0) {
          const [next] = state.queue.splice(nextIndex, 1);
          state.currentTrackId = next.trackId;
          state.currentSource = next.manual ? manualSourcePayload() : effectiveSourcePayload();
          state.startedAt = nowIso();
        }
        skipped = true;
      }
      state.queueRevision += 1;
      state.revision += 1;
      state.appliedRevision = state.revision;
      if (!wasCurrent) {
        const index = tracks.indexOf(track);
        if (index >= 0) tracks.splice(index, 1);
        byId.delete(id);
        const shared = Boolean(state.mockC.sharedDelete);
        return json(res, 200, {
          deleted: true,
          pending: false,
          file_removed: !shared,
          shared_file: shared,
          pending_reason: null,
          playlists_count: playlistsCount,
          mode,
          current: false,
          skipped: false,
        });
      }
      return json(res, 200, {
        deleted: false,
        pending: true,
        file_removed: false,
        shared_file: false,
        pending_reason: mode === 'after' ? 'after_current_track' : 'current_track',
        playlists_count: playlistsCount,
        mode,
        current: true,
        skipped,
      });
    }
    if (/^\/api\/admin\/tracks\/[^/]+\/stream$/.test(route)) {
      res.writeHead(204);
      return res.end();
    }

    if (route === '/api/admin/playlists' && req.method === 'GET') {
      const items = [playlistPayload('library'), ...Object.keys(state.playlists).map(playlistPayload)];
      return json(res, 200, { items });
    }
    if (route === '/api/admin/playlists' && req.method === 'POST') {
      const body = await readBody(req);
      const id = `p${Object.keys(state.playlists).length + 1}`;
      state.playlists[id] = {
        id,
        name: body.name || 'Новый плейлист',
        description: body.description || '',
        shuffle: false,
        repeat_mode: 'none',
        cover_kind: 'none',
        cover_url: null,
        membership: new Set(),
        updated_at: nowIso(),
      };
      return json(res, 201, { playlist: playlistPayload(id) });
    }
    const playlistMatch = route.match(/^\/api\/admin\/playlists\/([^/]+)$/);
    if (playlistMatch && req.method === 'GET') {
      const id = decodeURIComponent(playlistMatch[1]);
      if (id !== 'library' && !state.playlists[id]) {
        return json(res, 404, { detail: { code: 'playlist_not_found', message: 'Плейлист не найден' } });
      }
      return json(res, 200, detailPayload(id));
    }
    if (playlistMatch && req.method === 'PATCH') {
      const id = decodeURIComponent(playlistMatch[1]);
      const body = await readBody(req);
      if (state.delayMs > 0) await new Promise((resolve) => setTimeout(resolve, state.delayMs));
      if (
        !checkRequiredRevision(res, body, state.revision, {
          message: 'Состояние эфира уже изменилось в другой вкладке. Обновите данные и повторите.',
          current: currentPlaylistPayload(id),
        })
      ) {
        return;
      }
      const playlist = state.playlists[id];
      let changed = false;
      if (id === 'library') {
        if (typeof body.shuffle === 'boolean') {
          changed = changed || body.shuffle !== state.systemSettings.shuffle;
          state.systemSettings.shuffle = body.shuffle;
        }
        if (typeof body.repeat_mode === 'string') {
          changed = changed || body.repeat_mode !== state.systemSettings.repeat_mode;
          state.systemSettings.repeat_mode = body.repeat_mode;
        }
      } else if (playlist) {
        if (typeof body.name === 'string') playlist.name = body.name;
        if ('description' in body) playlist.description = body.description ?? '';
        if (typeof body.shuffle === 'boolean') {
          changed = changed || body.shuffle !== playlist.shuffle;
          playlist.shuffle = body.shuffle;
        }
        if (typeof body.repeat_mode === 'string') {
          changed = changed || body.repeat_mode !== playlist.repeat_mode;
          playlist.repeat_mode = body.repeat_mode;
        }
        playlist.updated_at = nowIso();
      } else {
        return json(res, 404, { detail: { code: 'playlist_not_found', message: 'Плейлист не найден' } });
      }
      const isActive = state.programPlaylistId === id && state.desired === 'playing';
      let application = 'saved';
      if (changed) {
        state.revision += 1;
        if (isActive) {
          application = state.pendingSyncOnAdd ? 'pending' : 'applied';
          state.appliedRevision = application === 'applied' ? state.revision : state.appliedRevision;
          state.queueRevision += 1;
        }
      }
      return json(res, 200, {
        playlist: playlistPayload(id),
        application,
        engine_synced: application === 'applied',
        state_revision: state.revision,
        applied_revision: state.appliedRevision,
      });
    }
    if (playlistMatch && req.method === 'DELETE') {
      const id = decodeURIComponent(playlistMatch[1]);
      const body = await readBody(req);
      if (
        !checkRequiredRevision(res, body, state.revision, {
          message: 'Состояние эфира уже изменилось в другой вкладке. Обновите данные и повторите.',
          current: currentPlaylistPayload(id),
        })
      ) {
        return;
      }
      if (id === 'library' || !state.playlists[id]) {
        return json(res, 404, { detail: { code: 'playlist_not_found', message: 'Плейлист не найден' } });
      }
      delete state.playlists[id];
      const rotationBefore = state.rotation.items.length;
      state.rotation.items = state.rotation.items.filter((item) => item.playlist_id !== id);
      if (state.rotation.items.length !== rotationBefore) state.rotation.revision += 1;
      state.revision += 1;
      return json(res, 200, {
        deleted: true,
        application: 'saved',
        engine_synced: false,
        state_revision: state.revision,
        applied_revision: state.appliedRevision,
      });
    }

    const tracksMatch = route.match(/^\/api\/admin\/playlists\/([^/]+)\/tracks$/);
    if (tracksMatch && req.method === 'POST') {
      const id = decodeURIComponent(tracksMatch[1]);
      const body = await readBody(req);
      if (
        !checkRequiredRevision(res, body, state.revision, {
          message: 'Состояние эфира уже изменилось в другой вкладке. Обновите данные и повторите.',
          current: currentPlaylistPayload(id),
        })
      ) {
        return;
      }
      if (id === 'library') {
        return json(res, 409, { detail: { code: 'system_playlist', message: 'Системный плейлист изменяется автоматически' } });
      }
      const playlist = state.playlists[id];
      if (!playlist) return json(res, 404, { detail: { code: 'playlist_not_found', message: 'Плейлист не найден' } });
      let added = 0;
      let skipped = 0;
      let unavailable = 0;
      for (const trackId of new Set(body.track_ids || [])) {
        const track = byId.get(trackId);
        if (!track || track.pending_delete) unavailable += 1;
        else if (playlist.membership.has(trackId)) skipped += 1;
        else {
          playlist.membership.add(trackId);
          added += 1;
        }
      }
      playlist.updated_at = nowIso();
      const isActive = state.programPlaylistId === id && state.desired === 'playing';
      let application = 'saved';
      if (added > 0) {
        state.revision += 1;
        application = isActive
          ? state.pendingSyncOnAdd
            ? 'pending'
            : 'applied'
          : 'saved';
        if (isActive) {
          state.appliedRevision =
            application === 'applied' ? state.revision : state.appliedRevision;
          state.queueRevision += 1;
          for (const trackId of new Set(body.track_ids || [])) {
            if (byId.has(trackId) && !state.queue.some((item) => item.trackId === trackId)) {
              state.queue.push({
                id: nextId('pos'),
                trackId,
                manual: false,
                prepared: false,
              });
            }
          }
        }
      }
      return json(res, 200, {
        added,
        skipped,
        unavailable,
        application,
        in_current_cycle: isActive && added > 0,
        engine_synced: application === 'applied',
        state_revision: state.revision,
        applied_revision: state.appliedRevision,
        queue_changed: added > 0 && isActive,
        playlist: playlistPayload(id),
      });
    }
    const removeMatch = route.match(/^\/api\/admin\/playlists\/([^/]+)\/tracks\/([^/]+)$/);
    if (removeMatch && req.method === 'DELETE') {
      const id = decodeURIComponent(removeMatch[1]);
      const trackId = decodeURIComponent(removeMatch[2]);
      const body = await readBody(req);
      if (
        !checkRequiredRevision(res, body, state.revision, {
          message: 'Состояние эфира уже изменилось в другой вкладке. Обновите данные и повторите.',
          current: currentPlaylistPayload(id),
        })
      ) {
        return;
      }
      if (id === 'library') {
        return json(res, 409, { detail: { code: 'system_playlist', message: 'Системный плейлист изменяется автоматически' } });
      }
      const playlist = state.playlists[id];
      if (!playlist) return json(res, 404, { detail: { code: 'playlist_not_found', message: 'Плейлист не найден' } });
      playlist.membership.delete(trackId);
      const isActive = state.programPlaylistId === id && state.desired === 'playing';
      state.revision += 1;
      const application = isActive
        ? state.pendingSyncOnAdd
          ? 'pending'
          : 'applied'
        : 'saved';
      if (application === 'applied') state.appliedRevision = state.revision;
      return json(res, 200, {
        removed: true,
        playlist: playlistPayload(id),
        application,
        engine_synced: application === 'applied',
        state_revision: state.revision,
        applied_revision: state.appliedRevision,
      });
    }
    const orderMatch = route.match(/^\/api\/admin\/playlists\/([^/]+)\/order$/);
    if (orderMatch && req.method === 'PUT') {
      const id = decodeURIComponent(orderMatch[1]);
      const body = await readBody(req);
      if (
        !checkRequiredRevision(res, body, state.revision, {
          message: 'Состояние эфира уже изменилось в другой вкладке. Обновите данные и повторите.',
          current: currentPlaylistPayload(id),
        })
      ) {
        return;
      }
      if (id === 'library') {
        return json(res, 409, { detail: { code: 'system_playlist', message: 'Системный плейлист изменяется автоматически' } });
      }
      const playlist = state.playlists[id];
      if (!playlist) return json(res, 404, { detail: { code: 'playlist_not_found', message: 'Плейлист не найден' } });
      playlist.membership = new Set(body.track_ids || []);
      const isActive = state.programPlaylistId === id && state.desired === 'playing';
      state.revision += 1;
      const application = isActive
        ? state.pendingSyncOnAdd
          ? 'pending'
          : 'applied'
        : 'saved';
      if (application === 'applied') state.appliedRevision = state.revision;
      return json(res, 200, {
        playlist: playlistPayload(id),
        application,
        engine_synced: application === 'applied',
        state_revision: state.revision,
        applied_revision: state.appliedRevision,
      });
    }
    const playMatch = route.match(/^\/api\/admin\/playlists\/([^/]+)\/play$/);
    if (playMatch && req.method === 'POST') {
      const playlistId = decodeURIComponent(playMatch[1]);
      const body = await readBody(req);
      if (
        !checkRequiredRevision(res, body, state.revision, {
          message: 'Состояние станции изменилось другим администратором',
          state: stationStatePayload(),
        })
      ) {
        return;
      }
      const mode = body.mode === 'next' ? 'next' : 'now';
      const restart = Boolean(body.restart);
      const requestedOperationId = typeof body.operation_id === 'string' ? body.operation_id : null;
      if (
        state.mode === 'playlist' &&
        state.effectivePlaylistId === playlistId &&
        state.selectedPlaylistId === playlistId &&
        !restart &&
        !state.pendingSource &&
        mode === 'now' &&
        state.desired === 'playing'
      ) {
        // Healthy re-selection is a confirmed no-op operation of this request:
        // never expose an older failed/foreign operation as its result, and do
        // not bump state_revision for a command that changes nothing.
        const noopOperation = {
          operation_id: mockOperationId(requestedOperationId),
          kind: restart ? 'playlist_restart' : 'playlist_play',
          phase: 'confirmed',
          desired: 'playing',
          playlist_id: playlistId,
          playlist_mode: mode,
          restart: false,
          started_from_stopped: false,
          accepted_revision: state.revision,
          required_applied_revision: state.revision,
          result_revision: state.revision,
          outcome: 'already_active',
          created_at: nowIso(),
          updated_at: nowIso(),
          completed_at: nowIso(),
          error: null,
          superseded_by: null,
        };
        if (
          state.activeOperation &&
          state.activeOperation.phase !== 'confirmed' &&
          state.activeOperation.phase !== 'failed'
        ) {
          state.activeOperation.superseded_by = noopOperation.operation_id;
        }
        state.activeOperation = null;
        state.lastOperation = noopOperation;
        const operationPayload = mockOperationPayload(noopOperation);
        const opFields = mockOperationFields();
        return json(res, 200, {
          status: 'already_active',
          started: false,
          engine_synced: false,
          engine_application: 'already_active',
          application: 'already_active',
          recovery: {
            attempted: false,
            action: 'none',
            reason: state.reason ?? null,
          },
          operation_id: noopOperation.operation_id,
          phase: noopOperation.phase,
          operation: operationPayload,
          active_operation: null,
          last_operation: operationPayload,
          sync: opFields.sync,
          station: stationStatePayload(),
          playlist: playlistPayload(playlistId),
          state_revision: state.revision,
          applied_revision: state.appliedRevision,
          server_time: nowIso(),
        });
      }
      const wasStopped = state.desired === 'stopped';
      const playOperation = startMockOperation(restart ? 'playlist_restart' : 'playlist_play', {
        operation_id: requestedOperationId,
        phase: 'preparing_queue',
        desired: 'playing',
        playlist_id: playlistId,
        playlist_mode: mode,
        restart,
        started_from_stopped: wasStopped && mode === 'now',
      });
      state.desired = 'playing';
      state.mode = 'playlist';
      state.selectedPlaylistId = playlistId;
      state.overrideInfo = null;
      state.revision += 1;
      if (mode === 'next') {
        state.pendingSource = {
          playlist_id: playlistId,
          mode: 'playlist',
          requested_at: nowIso(),
        };
      } else {
        state.pendingSource = null;
        state.effectivePlaylistId = playlistId;
        state.programPlaylistId = playlistId;
        state.status = 'starting';
        state.reason = 'engine_starting';
        state.appliedRevision = state.revision;
        state.queueRevision += 1;
        scheduleTransition(() => {
          state.status = 'on_air';
          state.reason = 'playing';
          const first = playlistTracks(playlistId)[0];
          if (first) state.currentTrackId = first.id;
          state.currentSource = effectiveSourcePayload();
          state.startedAt = nowIso();
          state.revision += 1;
          state.historyRevision += 1;
          confirmActiveMockOperation('on_air');
        }, 700);
      }
      if (mode === 'next') {
        settleMockOperation('confirmed', 'pending_source_applied', null, playOperation.operation_id);
      }
      return json(res, 200, {
        started: wasStopped,
        status: 'switching',
        engine_synced: true,
        engine_application: 'applied',
        application: 'applied',
        operation_id: playOperation.operation_id,
        phase: playOperation.phase,
        operation: mockOperationPayload(state.activeOperation?.operation_id === playOperation.operation_id ? state.activeOperation : state.lastOperation),
        station: stationStatePayload(),
        playlist: playlistPayload(playlistId),
        state_revision: state.revision,
        applied_revision: state.appliedRevision,
        server_time: nowIso(),
        ...mockOperationFields(),
      });
    }

    const restartMatch = route.match(/^\/api\/admin\/playlists\/([^/]+)\/restart$/);
    if (restartMatch && req.method === 'POST') {
      const playlistId = decodeURIComponent(restartMatch[1]);
      const body = await readBody(req);
      if (
        !checkRequiredRevision(res, body, state.revision, {
          message: 'Состояние станции изменилось другим администратором',
          state: stationStatePayload(),
        })
      ) {
        return;
      }
      state.mode = 'playlist';
      state.selectedPlaylistId = playlistId;
      state.effectivePlaylistId = playlistId;
      state.programPlaylistId = playlistId;
      state.pendingSource = null;
      state.overrideInfo = null;
      state.revision += 1;
      state.appliedRevision = state.revision;
      state.queueRevision += 1;
      state.startedAt = nowIso();
      return json(res, 200, {
        status: 'switching',
        started: false,
        engine_synced: true,
        station: stationStatePayload(),
        playlist: playlistPayload(playlistId),
        state_revision: state.revision,
        applied_revision: state.appliedRevision,
      });
    }
    const coverMatch = route.match(/^\/api\/admin\/playlists\/([^/]+)\/cover$/);
    if (coverMatch) {
      const id = decodeURIComponent(coverMatch[1]);
      const playlist = state.playlists[id];
      if (req.method === 'POST') {
        if (playlist) {
          playlist.cover_kind = 'custom';
          playlist.cover_url = `${COVER}?v=${Date.now()}`;
          playlist.updated_at = nowIso();
        }
        return json(res, 200, { playlist: playlistPayload(id) });
      }
      if (req.method === 'DELETE') {
        if (playlist) {
          playlist.cover_kind = 'auto';
          playlist.cover_url = `${COVER}?v=${Date.now()}`;
          playlist.updated_at = nowIso();
        }
        return json(res, 200, { playlist: playlistPayload(id) });
      }
    }
    const rotationMatch = route.match(/^\/api\/admin\/playlists\/([^/]+)\/rotation$/);
    if (rotationMatch && req.method === 'POST') {
      const id = decodeURIComponent(rotationMatch[1]);
      const body = await readBody(req);
      if (
        !checkRequiredRevision(res, body, state.revision, {
          message: 'Состояние эфира уже изменилось в другой вкладке. Обновите данные и повторите.',
          current: rotationPayload(),
        })
      ) {
        return;
      }
      if (id !== 'library' && !state.playlists[id]) {
        return json(res, 404, { detail: { code: 'playlist_not_found', message: 'Плейлист не найден' } });
      }
      const existing = state.rotation.items.find((item) => item.playlist_id === id);
      if (existing) {
        existing.enabled = true;
      } else {
        state.rotation.items.push({
          id: `ri_${state.rotation.revision}_${state.rotation.items.length}`,
          playlist_id: id,
          playlist_name: id === 'library' ? 'Вся медиатека' : state.playlists[id]?.name ?? null,
          enabled: true,
          track_count: 1,
        });
      }
      state.rotation.revision += 1;
      state.revision += 1;
      const payload = rotationPayload();
      return json(res, 200, {
        rotation: payload.rotation,
        application: 'saved',
        engine_synced: false,
        state_revision: state.revision,
        applied_revision: state.appliedRevision,
      });
    }

    if (route === '/api/admin/queue') return json(res, 200, queueResult());
    if (route === '/api/admin/queue/shuffle' && req.method === 'POST') {
      const manual = state.queue.filter((item) => item.manual);
      const automatic = state.queue.filter((item) => !item.manual);
      for (let index = automatic.length - 1; index > 0; index -= 1) {
        const swap = Math.floor(Math.random() * (index + 1));
        [automatic[index], automatic[swap]] = [automatic[swap], automatic[index]];
      }
      state.queue = [...automatic, ...manual];
      state.queueRevision += 1;
      state.revision += 1;
      state.appliedRevision = state.revision;
      return json(res, 200, queueResult({ shuffled: automatic.length }));
    }
    if (route === '/api/admin/queue/clear-manual' && req.method === 'POST') {
      const removed = state.queue.filter((item) => item.manual).length;
      state.queue = state.queue.filter((item) => !item.manual);
      state.queueRevision += 1;
      state.revision += 1;
      state.appliedRevision = state.revision;
      return json(res, 200, queueResult({ removed }));
    }
    if (route === '/api/admin/queue/remainder' && req.method === 'GET') {
      const offset = Math.max(0, Number(url.searchParams.get('offset') || 0));
      const requested = Math.max(0, Number(url.searchParams.get('limit') || 50));
      // Mirror the backend cap: one page never exceeds 200 rows.
      const limit = Math.min(requested, 200);
      if (state.remainderFailAt !== null && offset === state.remainderFailAt) {
        state.remainderFailAt = null;
        return json(res, 500, {
          detail: {
            code: 'remainder_page_failed',
            message: 'Не удалось загрузить часть остатка. Повторите попытку.',
          },
        });
      }
      return json(res, 200, remainderPayload(offset, limit));
    }
    const queueMoveMatch = route.match(/^\/api\/admin\/queue\/([^/]+)$/);
    if (queueMoveMatch && req.method === 'PATCH') {
      const body = await readBody(req);
      const id = decodeURIComponent(queueMoveMatch[1]);
      if (state.queueRaceOnce) {
        state.queueRaceOnce = false;
        return json(res, 409, {
          detail: { code: 'position_started', message: 'Позиция уже началась в эфире.' },
        });
      }
      const from = state.queue.findIndex((item) => item.id === id);
      const target = Number(body.move_to);
      if (from >= 0 && Number.isInteger(target) && target >= 0) {
        const [item] = state.queue.splice(from, 1);
        state.queue.splice(Math.min(target, state.queue.length), 0, item);
        state.queueRevision += 1;
        state.revision += 1;
        state.appliedRevision = state.revision;
      }
      return json(res, 200, queueResult());
    }
    if (queueMoveMatch && req.method === 'DELETE') {
      const id = decodeURIComponent(queueMoveMatch[1]);
      if (state.queueRaceOnce) {
        state.queueRaceOnce = false;
        return json(res, 409, {
          detail: { code: 'position_started', message: 'Позиция уже началась в эфире.' },
        });
      }
      state.queue = state.queue.filter((item) => item.id !== id);
      state.queueRevision += 1;
      state.revision += 1;
      state.appliedRevision = state.revision;
      return json(res, 200, queueResult());
    }
    const queueNextMatch = route.match(/^\/api\/admin\/queue\/([^/]+)\/move-next$/);
    if (queueNextMatch && req.method === 'POST') {
      const id = decodeURIComponent(queueNextMatch[1]);
      if (state.queueRaceOnce) {
        state.queueRaceOnce = false;
        return json(res, 409, {
          detail: { code: 'position_started', message: 'Позиция уже началась в эфире.' },
        });
      }
      const from = state.queue.findIndex((item) => item.id === id);
      if (from > 0) {
        const [item] = state.queue.splice(from, 1);
        state.queue.unshift(item);
        state.queueRevision += 1;
        state.revision += 1;
        state.appliedRevision = state.revision;
      }
      return json(res, 200, queueResult());
    }
    if (route === '/api/admin/history') return json(res, 200, historyPayload());
    if (route === '/api/admin/settings/qrng' && req.method === 'GET') {
      return json(res, 200, randomnessPayload());
    }
    if (route === '/api/admin/settings/anu/check' && req.method === 'POST') {
      const body = await readBody(req);
      const draft = typeof body.api_key === 'string' ? body.api_key.trim() : '';
      randomnessRequest('POST', route, Boolean(draft));
      await randomnessDelay();
      if (!draft && !stateRandomness.sources.anu.configured) {
        return json(res, 422, {
          detail: {
            code: 'anu_key_missing',
            message: 'Введите ключ ANU или сохраните его перед проверкой.',
          },
        });
      }
      const key = draft || stateRandomness.secret || 'saved-key';
      const outcome = randomnessKeyOutcome(key);
      // Проверка не меняет сохранённое подключение и его статус. Даже
      // неудачный candidate-check не должен «отравлять» рабочий ANU.
      if (outcome.ok && (!draft || draft === stateRandomness.secret)) {
        setRandomnessSuccess();
      }
      return json(res, 200, {
        ok: outcome.ok,
        category: outcome.category,
        cached: stateRandomness.checkCached,
        retryable: randomnessRetryable(outcome.category),
        status: randomnessPayload(),
      });
    }
    if (route === '/api/admin/settings/anu' && req.method === 'PUT') {
      const body = await readBody(req);
      const key = typeof body.api_key === 'string' ? body.api_key.trim() : '';
      randomnessRequest('PUT', route, Boolean(key));
      await randomnessDelay();
      if (!key) {
        return json(res, 422, {
          detail: { code: 'anu_key_missing', message: 'Введите ключ ANU.' },
        });
      }
      if (key.length > 512) {
        return json(res, 422, {
          detail: { code: 'anu_key_invalid', message: 'Ключ ANU слишком длинный.' },
        });
      }
      if (key === 'save-fails-key') {
        return json(res, 503, {
          detail: {
            code: 'anu_unavailable',
            message: 'Не удалось проверить ключ ANU. Повторите проверку позже.',
          },
        });
      }
      if (key === 'save-rejects-key') {
        return json(res, 422, {
          detail: { code: 'anu_key_rejected', message: 'ANU не принял этот ключ.' },
        });
      }
      const outcome = randomnessKeyOutcome(key);
      if (!outcome.ok) {
        setRandomnessFailure(outcome);
        if (
          outcome.category === 'auth' ||
          outcome.category === 'invalid_response' ||
          outcome.category === 'invalid_request'
        ) {
          return json(res, 422, {
            detail: { code: 'anu_key_rejected', message: 'ANU не принял этот ключ.' },
          });
        }
        return json(res, 503, {
          detail: {
            code: 'anu_unavailable',
            message: 'Не удалось проверить ключ ANU. Повторите проверку позже.',
          },
        });
      }
      stateRandomness.sources.anu.configured = true;
      stateRandomness.secret = key;
      setRandomnessSuccess();
      return json(res, 200, { status: randomnessPayload() });
    }
    if (route === '/api/admin/settings/anu' && req.method === 'DELETE') {
      randomnessRequest('DELETE', route, false);
      await randomnessDelay();
      stateRandomness.sources.anu = {
        configured: false,
        state: 'not_configured',
        buffered_bytes: 0,
        last_error: null,
        last_error_at: null,
        last_fallback: null,
        last_fallback_at: null,
        last_success_at: null,
        last_used_at: null,
      };
      stateRandomness.secret = null;
      return json(res, 200, { status: randomnessPayload() });
    }
    if (route === '/api/admin/settings' && req.method === 'GET') {
      return json(res, 200, { ...state.settings, settings: state.settings, supported: { bitrates: [96, 112, 128, 160, 192, 224, 256, 320] } });
    }
    if (route === '/api/admin/settings' && req.method === 'PUT') {
      const body = await readBody(req);
      const patch = body.settings || body;
      Object.assign(state.settings, patch);
      state.desired = state.settings.desired_state || state.desired;
      return json(res, 200, { ...state.settings, settings: state.settings, engine_restarted: false });
    }
    if (route === '/api/admin/storage') return json(res, 200, storagePayload());
    if (route === '/api/admin/storage/disk') {
      if (stateMedia.disk.fail) {
        return json(res, 503, { detail: { code: 'disk_status_unavailable', message: 'Не удалось получить данные о месте на диске.' } });
      }
      return json(res, 200, stationDiskPayload());
    }
    if (route === '/api/admin/services') return json(res, 200, servicesPayload());
    if (route === '/api/admin/links') return json(res, 200, linksPayload());
    if (state.demoOrigins && (route === '/api/admin/settings/origins' || route === '/api/admin/settings/origins/check')) {
      if (route.endsWith('/check') && req.method === 'POST') state.dnsStamp = nowIso();
      const checked_at = state.dnsStamp;
      const serial = checked_at ? '42' : null;
      const status = checked_at ? 'online' : null;
      return json(res, 200, {
        config_only: true, primary_id: state.demoPrimary,
        origins: currentDemoOrigins().map(entry => ({ ...entry, checked_at,
          status: checked_at ? entry.primary ? 'online' : 'api_error' : 'unknown',
          detail: checked_at ? { A: { status, addresses: ['192.0.2.12'] }, AAAA: { status: 'offline', addresses: [] },
            dns: { status: 'ok', mismatch: false, expected_ipv4: '192.0.2.12' },
            https: {
              http_status: entry.primary ? 200 : 503,
              page_status: 200,
              connection_status: 'ok',
              certificate_status: 'valid',
              certificate_expires_at: '2027-12-14T00:00:00.000Z',
              error: null,
            },
            page: { status: 'ok', http_status: 200 },
            api: { status: entry.primary ? 'ok' : 'http_error', http_status: entry.primary ? 200 : 503 },
            broadcast: {
              state: 'no_stations', stations_total: 0, on_air: 0,
              stopped: 0, unavailable: 0, unknown: 0,
              desired: null, status: null, stream_ok: null,
            } } : {},
        })),
        registration: { domain: 'radio.example', auto_renew: false, error: 'renewal_unsupported' },
        hidden_primary: { checked_at, serial, status },
        delegation: { checked_at, status: checked_at ? 'synchronized' : 'unknown', ns: checked_at ? ['ns.example'] : [], ds_present: checked_at ? false : null },
        providers: [{ name: 'Secondary', status: checked_at ? 'synchronized' : 'unknown', delegated: checked_at ? true : null,
          servers: [{ name: 'ns.example', checked_at, status, serial, last_success_at: checked_at }] }],
      });
    }
    if (route === '/api/admin/settings/origins' && req.method === 'GET') {
      return json(res, 200, { config_only: true, origins: [] });
    }
    if (route === '/api/admin/station/status') {
      return json(res, 200, stationRuntimePayload(req));
    }
    if (route === '/api/admin/station/state' && req.method === 'GET') {
      return json(res, 200, stationStatePayload());
    }
    if (route === '/api/admin/station/pending-source/cancel' && req.method === 'POST') {
      const body = await readBody(req);
      const playlistId = String(body.playlist_id || '');
      const rawExpected = body.expected_revision;
      if (rawExpected !== undefined && rawExpected !== null) {
        const numeric =
          typeof rawExpected === 'number'
            ? rawExpected
            : typeof rawExpected === 'string' && rawExpected.trim()
              ? Number(rawExpected)
              : Number.NaN;
        if (!Number.isInteger(numeric)) {
          return json(res, 422, {
            detail: { code: 'invalid_revision', message: 'Некорректная ревизия состояния.' },
          });
        }
        if (numeric !== state.revision) {
          return json(res, 409, {
            detail: {
              code: 'stale_state',
              message: 'Состояние станции уже изменилось. Обновите данные и повторите.',
              state: stationStatePayload(),
              station: stationRuntimePayload(req),
              state_revision: state.revision,
              applied_revision: state.appliedRevision,
            },
          });
        }
      }
      if (
        state.pendingSource &&
        playlistId &&
        state.pendingSource.playlist_id !== playlistId
      ) {
        return json(res, 409, {
          detail: {
            code: 'stale_state',
            message: 'Ожидаемое переключение уже изменилось. Обновите данные.',
            state: stationStatePayload(),
            station: stationRuntimePayload(req),
            state_revision: state.revision,
            applied_revision: state.appliedRevision,
          },
        });
      }
      if (!state.pendingSource) {
        return json(res, 200, {
          cancelled: false,
          state: stationStatePayload(),
          station: stationRuntimePayload(req),
          engine_synced: false,
          application: 'unchanged',
          state_revision: state.revision,
          applied_revision: state.appliedRevision,
        });
      }
      state.pendingSource = null;
      state.revision += 1;
      return json(res, 200, {
        cancelled: true,
        state: stationStatePayload(),
        station: stationRuntimePayload(req),
        engine_synced: true,
        application: 'applied',
        state_revision: state.revision,
        applied_revision: state.appliedRevision,
      });
    }
    if (route === '/api/admin/station/mode' && req.method === 'PUT') {
      const body = await readBody(req);
      if (
        !checkRequiredRevision(res, body, state.revision, {
          message: 'Состояние станции изменилось другим администратором',
          state: stationStatePayload(),
        })
      ) {
        return;
      }
      const mode = body.mode === 'auto' ? 'auto' : 'playlist';
      state.mode = mode;
      if (mode === 'playlist') {
        const playlistId = body.playlist_id || state.selectedPlaylistId || 'library';
        state.selectedPlaylistId = playlistId;
        state.effectivePlaylistId = playlistId;
        state.programPlaylistId = playlistId;
      }
      state.pendingSource = null;
      state.revision += 1;
      state.appliedRevision = state.revision;
      state.queueRevision += 1;
      const payload = stationStatePayload();
      return json(res, 200, {
        ...payload,
        station: payload,
        engine_synced: state.mockC.modeSync === 'pending' || state.mockC.modeSync === 'failed' ? false : true,
        ...(state.mockC.modeSync === 'pending' ? { application: 'pending' } : {}),
        ...(state.mockC.modeSync === 'failed' ? { application: 'error', error: 'engine_sync_failed' } : {}),
        applied_revision: state.appliedRevision,
      });
    }
    if (route === '/api/admin/station/override' && req.method === 'POST') {
      const body = await readBody(req);
      if (
        !checkRequiredRevision(res, body, state.revision, {
          message: 'Состояние станции изменилось другим администратором',
          state: stationStatePayload(),
        })
      ) {
        return;
      }
      const playlistId = body.playlist_id || 'p2';
      state.overrideInfo = {
        playlist_id: playlistId,
        name: playlistRecord(playlistId)?.name ?? 'Временный плейлист',
        requested_at: nowIso(),
        until: body.scope === 'indefinite' ? null : nowIso(3600 * 1000),
      };
      state.revision += 1;
      return json(res, 200, {
        ...stationStatePayload(),
        state_revision: state.revision,
        applied_revision: state.appliedRevision,
        ...syncFields(state.mockC.overrideSync),
      });
    }
    if (route === '/api/admin/station/override' && req.method === 'DELETE') {
      const body = await readBody(req);
      if (
        !checkRequiredRevision(res, body, state.revision, {
          message: 'Состояние станции изменилось другим администратором',
          state: stationStatePayload(),
        })
      ) {
        return;
      }
      state.overrideInfo = null;
      state.revision += 1;
      return json(res, 200, {
        ...stationStatePayload(),
        state_revision: state.revision,
        applied_revision: state.appliedRevision,
        ...syncFields(state.mockC.overrideSync),
      });
    }
    const stationAction = route.match(/^\/api\/admin\/station\/(start|stop|restart|skip)$/);
    if (stationAction) {
      const action = stationAction[1];
      const body = await readBody(req);
      const requestedOperationId = typeof body.operation_id === 'string' ? body.operation_id : null;
      if (action === 'start') {
        if (state.stationServiceStatus?.maintenance || state.platformServicesGlobalMaintenance) {
          return json(res, 409, {
            detail: {
              code: 'maintenance_active',
              message: 'Станция остановлена на техническое обслуживание. Запуск эфира временно недоступен.',
              station_id: state.station.id,
              maintenance: true,
              maintenance_state: 'maintenance',
            },
          });
        }
        const wasStoppedAction = state.desired !== 'playing';
        const startOperation = startMockOperation('start', {
          operation_id: requestedOperationId,
          phase: 'preparing_queue',
          desired: 'playing',
          started_from_stopped: wasStoppedAction,
        });
        state.desired = 'playing';
        state.status = 'starting';
        state.reason = 'engine_starting';
        scheduleTransition(() => {
          state.status = 'on_air';
          state.reason = 'playing';
          state.revision += 1;
          confirmActiveMockOperation('on_air');
        }, 500);
      } else if (action === 'stop') {
        const stopOperation = startMockOperation('stop', {
          operation_id: requestedOperationId,
          phase: 'executing',
          desired: 'stopped',
        });
        state.desired = 'stopped';
        state.status = 'off';
        state.reason = 'stopped_by_owner';
        settleMockOperation('confirmed', 'stopped', null, stopOperation.operation_id);
        // Контракт B: продуктовая остановка освобождает очередь и завершает
        // отложенное физическое удаление pending_delete треков.
        for (const pendingTrack of [...tracks]) {
          if (!pendingTrack.pending_delete) continue;
          const index = tracks.indexOf(pendingTrack);
          if (index >= 0) tracks.splice(index, 1);
          byId.delete(pendingTrack.id);
        }
        state.queue = state.queue.filter((item) => {
          const queued = byId.get(item.trackId);
          return Boolean(queued) && !queued.pending_delete;
        });
        if (!byId.has(state.currentTrackId)) {
          state.currentTrackId = tracks.find((item) => !item.pending_delete)?.id ?? null;
        }
      } else if (action === 'restart') {
        startMockOperation('restart', {
          operation_id: requestedOperationId,
          phase: 'preparing_queue',
          desired: 'playing',
        });
        state.status = 'starting';
        state.reason = 'engine_starting';
        scheduleTransition(() => {
          state.status = 'on_air';
          state.reason = 'playing';
          state.revision += 1;
          confirmActiveMockOperation('on_air');
        }, 500);
      } else if (action === 'skip') {
        const next = state.queue.shift();
        if (next) {
          state.currentTrackId = next.trackId;
          state.currentSource = next.manual ? manualSourcePayload() : effectiveSourcePayload();
          state.startedAt = nowIso();
          state.queueRevision += 1;
          state.historyRevision += 1;
        }
      }
      state.revision += 1;
      if (action !== 'skip') {
        return json(res, 200, {
          ok: true,
          ...stationRuntimePayload(req),
          ...mockOperationFields(),
        });
      }
      return json(res, 200, { ok: true, ...mockOperationFields() });
    }
    if (route === '/api/admin/schedule' && req.method === 'GET') {
      return json(res, 200, schedulePayload());
    }
    if (route === '/api/admin/schedule' && req.method === 'POST') {
      const body = await readBody(req);
      if (
        !checkRequiredRevision(res, body, state.scheduleRevision, {
          message: 'Расписание изменено другим администратором',
          current: schedulePayload(),
        })
      ) {
        return;
      }
      state.scheduleRevision += 1;
      const rule = {
        id: `rule_${state.scheduleRevision}`,
        name: String(body.name || 'Правило'),
        playlist_id: body.playlist_id ?? null,
        use_rotation: Boolean(body.use_rotation),
        rotation: 0,
        days: Array.isArray(body.days) ? body.days : [0],
        start: String(body.start || '00:00'),
        end: String(body.end || '01:00'),
        enabled: body.enabled !== false,
        priority: Number(body.priority || 0),
        transition: String(body.transition || 'after_track'),
        state_revision: state.scheduleRevision,
      };
      state.scheduleRules.push(rule);
      return json(res, 200, {
        rule,
        state_revision: state.scheduleRevision,
        applied_revision: state.appliedRevision,
        ...syncFields(state.mockC.scheduleSync),
      });
    }
    const scheduleRuleMatch = route.match(/^\/api\/admin\/schedule\/([^/]+)$/);
    if (scheduleRuleMatch && (req.method === 'PATCH' || req.method === 'DELETE')) {
      const id = decodeURIComponent(scheduleRuleMatch[1]);
      const body = await readBody(req);
      if (
        !checkRequiredRevision(res, body, state.scheduleRevision, {
          message: 'Расписание изменено другим администратором',
          current: schedulePayload(),
        })
      ) {
        return;
      }
      const index = state.scheduleRules.findIndex((rule) => rule.id === id);
      if (index < 0) return json(res, 404, { detail: { code: 'rule_not_found', message: 'Правило не найдено' } });
      if (req.method === 'DELETE') {
        state.scheduleRules.splice(index, 1);
      } else {
        const current = state.scheduleRules[index];
        state.scheduleRules[index] = {
          ...current,
          ...(body.name !== undefined ? { name: String(body.name) } : {}),
          ...(body.playlist_id !== undefined ? { playlist_id: body.playlist_id } : {}),
          ...(body.use_rotation !== undefined ? { use_rotation: Boolean(body.use_rotation) } : {}),
          ...(body.days !== undefined ? { days: body.days } : {}),
          ...(body.start !== undefined ? { start: String(body.start) } : {}),
          ...(body.end !== undefined ? { end: String(body.end) } : {}),
          ...(body.enabled !== undefined ? { enabled: Boolean(body.enabled) } : {}),
          ...(body.priority !== undefined ? { priority: Number(body.priority) } : {}),
          ...(body.transition !== undefined ? { transition: String(body.transition) } : {}),
        };
      }
      state.scheduleRevision += 1;
      return json(res, 200, {
        ok: true,
        state_revision: state.scheduleRevision,
        applied_revision: state.appliedRevision,
        ...syncFields(state.mockC.scheduleSync),
      });
    }
    if (route === '/api/admin/schedule/conflicts') return json(res, 200, { conflicts: [] });
    if (route === '/api/admin/rotation' && req.method === 'GET') {
      return json(res, 200, rotationPayload());
    }
    if (route === '/api/admin/rotation' && req.method === 'PUT') {
      const body = await readBody(req);
      if (
        !checkRequiredRevision(res, body, state.rotation.revision, {
          message: 'Ротация изменена другим администратором',
          current: rotationPayload(),
        })
      ) {
        return;
      }
      const items = Array.isArray(body.items) ? body.items : [];
      state.rotation = {
        mode: body.mode === 'by_count' || body.mode === 'random' ? body.mode : 'sequential',
        items: items.map((item, index) => ({
          id: item.id ?? `ri_${state.rotation.revision}_${index}`,
          playlist_id: String(item.playlist_id || ''),
          playlist_name: state.playlists[item.playlist_id]?.name ?? null,
          enabled: item.enabled !== false,
          track_count: Math.max(1, Math.min(99, Number(item.track_count) || 1)),
          position: index,
        })),
        revision: state.rotation.revision + 1,
      };
      return json(res, 200, {
        ...rotationPayload(),
        applied_revision: state.appliedRevision,
        ...syncFields(state.mockC.rotationSync),
      });
    }
    if (route === '/api/admin/rotation/next-preview') return json(res, 200, { playlist_id: 'library', playlist_name: 'Вся медиатека' });

    if (route === '/api/admin/exports' && req.method === 'POST') {
      const body = await readBody(req);
      const metadata = body.metadata === 'original' ? 'original' : 'tags';
      const scope = body.scope === 'playlist' || body.scope === 'tracks' ? body.scope : 'library';
      let composition;
      if (scope === 'tracks') {
        composition = (Array.isArray(body.ids) ? body.ids : []).map((id) => byId.get(id)).filter(Boolean);
      } else if (scope === 'playlist') {
        composition = playlistTracks(body.playlist_id);
      } else {
        composition = tracks;
      }
      const names = composition.map((track) => ({
        track,
        name: `${track.artist || 'Без исполнителя'} - ${track.title}.${track.ext || 'mp3'}`,
      }));
      if (body.format === 'files') {
        return json(res, 200, {
          files: names.map(({ track, name }) => ({
            track_id: track.id,
            name,
            size: track.size,
            url: `/api/admin/tracks/${encodeURIComponent(track.id)}/download?mode=${metadata}`,
          })),
        });
      }
      const job = {
        id: nextId('e'),
        state: 'preparing',
        processed: 0,
        total: names.length,
        archive: null,
        error: null,
        polls: 0,
        expires_at: nowIso(6 * 3600 * 1000),
      };
      stateMedia.exports.set(job.id, job);
      return json(res, 202, { job: exportJobPayload(job) });
    }

    const exportMatch = route.match(/^\/api\/admin\/exports\/([^/]+)$/);
    if (exportMatch && req.method === 'GET') {
      const job = stateMedia.exports.get(decodeURIComponent(exportMatch[1]));
      if (!job) return json(res, 404, { detail: { code: 'export_not_found', message: 'Задание не найдено' } });
      if (job.state === 'preparing') {
        job.polls += 1;
        const step = Math.max(1, Math.ceil(job.total / 3));
        job.processed = Math.min(job.total, job.processed + step);
        if (job.processed >= job.total) {
          job.state = 'ready';
          job.archive = { name: 'Vanilla Dream Radio.zip', size: 12345678 };
        }
      }
      return json(res, 200, { job: exportJobPayload(job) });
    }

    const exportArchiveMatch = route.match(/^\/api\/admin\/exports\/([^/]+)\/archive$/);
    if (exportArchiveMatch && req.method === 'GET') {
      const job = stateMedia.exports.get(decodeURIComponent(exportArchiveMatch[1]));
      if (!job || job.state !== 'ready') {
        return json(res, 409, { detail: { code: 'archive_not_ready', message: 'Архив ещё не готов' } });
      }
      res.writeHead(200, {
        'Content-Type': 'application/zip',
        'Content-Disposition': 'attachment; filename="vanilla-dream-radio.zip"',
      });
      return res.end(Buffer.from('PK-MOCK-ARCHIVE'));
    }

    const exportCancelMatch = route.match(/^\/api\/admin\/exports\/([^/]+)\/cancel$/);
    if (exportCancelMatch && req.method === 'POST') {
      const job = stateMedia.exports.get(decodeURIComponent(exportCancelMatch[1]));
      if (!job) return json(res, 404, { detail: { code: 'export_not_found', message: 'Задание не найдено' } });
      job.state = 'cancelled';
      job.archive = null;
      return json(res, 200, { ok: true, job: exportJobPayload(job) });
    }

    return json(res, 200, { ok: true });
  }

  const stationStream = route.match(/^\/([^/]+)\/radio\.(mp3|m3u|pls)$/);
  if (stationStream) {
    const station = findStation(decodeURIComponent(stationStream[1]));
    if (!station) return json(res, 404, { detail: { code: 'station_not_found', message: 'Станция не найдена' } });
    const ext = stationStream[2];
    if (ext === 'mp3') {
      if (state.audioDelayMs > 0) {
        await new Promise((resolve) => setTimeout(resolve, state.audioDelayMs));
      }
      res.writeHead(200, { 'Content-Type': 'audio/mpeg' });
      return res.end();
    }
    const mediaBase = requestedBase(req) ?? BASE;
    if (ext === 'm3u') {
      res.writeHead(200, { 'Content-Type': 'audio/x-mpegurl' });
      return res.end(`#EXTM3U\n#EXTINF:-1,${station.name}\n${mediaBase}/${station.slug}/radio.mp3\n`);
    }
    res.writeHead(200, { 'Content-Type': 'audio/x-scpls' });
    return res.end(`[playlist]\nNumberOfEntries=1\nFile1=${mediaBase}/${station.slug}/radio.mp3\n`);
  }
  if (route === '/radio.mp3') {
    if (state.audioDelayMs > 0) {
      await new Promise((resolve) => setTimeout(resolve, state.audioDelayMs));
    }
    res.writeHead(200, { 'Content-Type': 'audio/mpeg' });
    return res.end();
  }
  if (route === '/radio.m3u') {
    res.writeHead(200, { 'Content-Type': 'audio/x-mpegurl' });
    return res.end(`${BASE}/radio.mp3\n`);
  }
  if (route === '/radio.pls') {
    res.writeHead(200, { 'Content-Type': 'audio/x-scpls' });
    return res.end(`[playlist]\nNumberOfEntries=1\nFile1=${BASE}/radio.mp3\n`);
  }

  const filePath = path.join(DIST, route === '/' ? 'index.html' : route);
  const resolved = path.resolve(filePath);
  if (resolved.startsWith(path.resolve(DIST)) && fs.existsSync(resolved) && fs.statSync(resolved).isFile()) {
    res.writeHead(200, { 'Content-Type': MIME[path.extname(resolved)] || 'application/octet-stream' });
    return fs.createReadStream(resolved).pipe(res);
  }
  res.writeHead(200, { 'Content-Type': 'text/html; charset=utf-8' });
  return fs.createReadStream(path.join(DIST, 'index.html')).pipe(res);
});

server.listen(PORT, '127.0.0.1', () => {
  console.log(`mock server on ${BASE}`);
});
