export type StationStatus =
  | 'off'
  | 'starting'
  | 'on_air'
  | 'no_music'
  | 'reconnecting'
  | 'error'
  | 'unknown';

export type DesiredState = 'playing' | 'stopped';

export type PlaybackMode = 'playlist' | 'auto';

export type RepeatMode = 'none' | 'all' | 'one';

export type RepeatGovernedBy = 'playlist' | 'rotation' | null;

export type ApplicationState = 'saved' | 'applied' | 'pending' | 'error';

export interface EffectiveSource {
  kind: string;
  playlistId: string | null;
  name: string | null;
  reason: string | null;
}

export interface PendingSource {
  playlistId: string;
  mode: PlaybackMode;
  requestedAt: string | null;
  operationId?: string | null;
}

export interface StationActionResult extends SyncMutationResult {
  status: StationStatus | null;
  state: StationState | null;
  hasCurrent: boolean | null;
}

export interface OverrideInfo {
  id: string;
  kind: string;
  playlistId: string | null;
  playlistName: string | null;
  scope: string;
  expiresAt: string | null;
  active: boolean;
  createdAt: string | null;
  note: string | null;
}

export type PlaybackOperationPhase =
  | 'accepted'
  | 'executing'
  | 'preparing_queue'
  | 'recovering'
  | 'confirmed'
  | 'failed'
  | 'unknown';

export interface PlaybackOperationError {
  code: string;
  message: string;
  retryable: boolean;
  errorId: string | null;
  correlationId: string | null;
}

export interface PlaybackOperation {
  operationId: string;
  kind: string;
  phase: PlaybackOperationPhase;
  desired: DesiredState | null;
  playlistId: string | null;
  playlistMode: string | null;
  restart: boolean;
  startedFromStopped: boolean;
  acceptedRevision: number | null;
  requiredAppliedRevision: number | null;
  resultRevision: number | null;
  outcome: string | null;
  createdAt: string | null;
  updatedAt: string | null;
  completedAt: string | null;
  error: PlaybackOperationError | null;
  supersededBy: string | null;
}

export interface StationSyncInfo {
  pending: boolean;
  reason: string | null;
  since: string | null;
  attempts: number | null;
  nextRetry: string | null;
  synced: boolean | null;
}

export interface StationState {
  mode: PlaybackMode;
  selectedPlaylistId: string | null;
  /** Плейлист, чьими shuffle/repeat управляет нижняя панель. */
  programPlaylistId: string | null;
  effectiveSource: EffectiveSource | null;
  pendingSource: PendingSource | null;
  override: OverrideInfo | null;
  desired: DesiredState;
  status: StationStatus;
  reason: string | null;
  repeatGovernedBy: RepeatGovernedBy;
  engineInstance: string | null;
  revision: number;
  appliedRevision: number | null;
  serverTime?: string | null;
  notice: string | null;
  diagnosticReason: string | null;
  maintenance?: boolean;
  maintenanceState?: string | null;
  maintenanceSince?: string | null;
  maintenanceReason?: string | null;
  operationId?: string | null;
  phase?: PlaybackOperationPhase | null;
  activeOperation?: PlaybackOperation | null;
  lastOperation?: PlaybackOperation | null;
  sync?: StationSyncInfo | null;
}

export type DeleteMode = 'after' | 'now';

export type RotationMode = 'sequential' | 'by_count' | 'random';

export interface NowTrack {
  id: string;
  title: string;
  artist: string | null;
  album: string | null;
  genre: string | null;
  year: number | null;
  coverUrl: string | null;
  duration: number | null;
  startedAt: string | null;
  elapsed: number | null;
  progress: number | null;
}

export interface NowSource {
  kind: string;
  label: string;
  playlistId: string | null;
  name: string | null;
}

export type OriginBroadcastState =
  | 'no_stations'
  | 'on_air'
  | 'stopped'
  | 'unavailable'
  | 'degraded'
  | 'unknown';

/** Наблюдение эфира отдельно от доступности домена и HTTPS. */
export interface OriginBroadcast {
  state: OriginBroadcastState;
  desired: 'playing' | 'stopped' | null;
  status: string | null;
  streamOk: boolean | null;
  stationsTotal?: number | null;
  onAir?: number | null;
  stopped?: number | null;
  unavailable?: number | null;
  unknown?: number | null;
}

export interface OriginDnsRecord {
  name: string;
  status: string;
  addresses: string[];
}

export interface OriginObserver {
  server: string | null;
  records: OriginDnsRecord[];
}

export type OriginCertificateStatus =
  | 'valid'
  | 'expiring'
  | 'expired'
  | 'invalid'
  | 'unknown';

export type OriginConnectionStatus = 'ok' | 'error' | 'timeout' | 'unknown';
export type OriginCheckStatus = 'ok' | 'http_error' | 'invalid' | 'unavailable' | 'unknown';
export type OriginDnsStatus = 'ok' | 'mismatch' | 'unconfigured' | 'unknown';
export type OriginHttpsError =
  | 'certificate_expired'
  | 'certificate_invalid'
  | 'connection_failed'
  | 'connection_timeout';

/** Роли публичных адресов из единого серверного resolver. */
export interface OriginRoles {
  primary: string | null;
  reserve: string[];
  allowlist: string[];
}

export interface PublicOrigin {
  id: string;
  label: string;
  origin: string;
  primary: boolean;
  status:
    | 'online'
    | 'dns_error'
    | 'https_error'
    | 'page_error'
    | 'api_error'
    | 'degraded'
    | 'offline'
    | 'stale'
    | 'unknown';
  checkedAt: string | null;
  records: OriginDnsRecord[];
  observers: OriginObserver[];
  httpsChecked: boolean;
  /** Response from /api/public/stations (legacy field name kept for DTO compat). */
  httpsStatusCode: number | null;
  /** Response from the public page, which is checked separately. */
  pageStatusCode: number | null;
  /** Explicit structured DNS probe present and parseable in this snapshot. */
  dnsChecked: boolean;
  /** Structured page probe present and parseable in this snapshot. */
  pageChecked: boolean;
  /** Structured API probe present and parseable in this snapshot. */
  apiChecked: boolean;
  /** Explicit TLS/HTTPS connection_status/error fields present and valid in this snapshot. */
  connectionChecked: boolean;
  /** HTTPS section carries verified 200 API and public-page response codes. */
  httpsStatusChecked: boolean;
  /** Explicit certificate_status present and valid in this snapshot. */
  certificateChecked: boolean;
  /** TLS/HTTPS connection state, separate from the certificate. */
  connectionStatus: OriginConnectionStatus | null;
  httpsError: OriginHttpsError | null;
  dnsStatus: OriginDnsStatus;
  dnsExpectedIpv4: string | null;
  pageState: OriginCheckStatus;
  apiState: OriginCheckStatus;
  certificateExpiresAt: string | null;
  certificateStatus: OriginCertificateStatus | null;
  broadcast: OriginBroadcast | null;
}

export type RegistrationState =
  | 'unconfigured'
  | 'no_data'
  | 'attention'
  | 'stale'
  | 'not_required'
  | 'automatic'
  | 'manual'
  | 'unknown';

export interface DomainRegistration {
  domain: string | null;
  expiresAt: string | null;
  observedExpiresAt: string | null;
  neverExpires: boolean | null;
  autoRenew: boolean | null;
  checkedAt: string | null;
  lastSuccessAt: string | null;
  error: string | null;
  errorCode: string | null;
  state: RegistrationState | null;
  renewedUntil: string | null;
  renewalWindowDays: number | null;
  pending: boolean;
  chargeUnconfirmed: boolean;
  warning: string | null;
}

export interface HiddenPrimaryStatus {
  status: string | null;
  serial: string | null;
  checkedAt: string | null;
}

export interface AuthoritativeDnsServer {
  name: string | null;
  status: string | null;
  serial: string | null;
  checkedAt: string | null;
  lastSuccessAt: string | null;
  reason: string | null;
}

export interface AuthoritativeDnsProvider {
  name: string | null;
  status: 'synchronized' | 'pending' | 'lagging' | 'partial' | 'undelegated' | 'offline' | 'unknown' | null;
  delegated: boolean | null;
  servers: AuthoritativeDnsServer[];
}

export interface DomainDelegation {
  status: string | null;
  ns: string[];
  dsPresent: boolean | null;
  checkedAt: string | null;
}

export interface AdminOriginsStatus {
  primaryId: string | null;
  configOnly: boolean | null;
  origins: PublicOrigin[];
  originRoles?: OriginRoles;
  registration: DomainRegistration | null;
  hiddenPrimary: HiddenPrimaryStatus | null;
  providers: AuthoritativeDnsProvider[] | null;
  delegation: DomainDelegation | null;
}

export interface NowStation {
  publicOrigins: PublicOrigin[];
  originRoles?: OriginRoles;
  id: string | null;
  slug: string;
  name: string;
  description: string | null;
  genre: string | null;
  streamName: string | null;
  icon: string | null;
  color: string | null;
  visible: boolean;
  status: StationStatus;
  statusLabel: string | null;
  reason: string | null;
  desired: DesiredState;
  streamUrl: string;
  m3uUrl: string;
  plsUrl: string;
  baseUrl: string;
  bitrate: number | null;
  mode: PlaybackMode;
  programPlaylistId: string | null;
  effectiveSource: EffectiveSource | null;
  pendingSource: PendingSource | null;
  override: OverrideInfo | null;
  repeatGovernedBy: RepeatGovernedBy;
  revision: number;
  notice: string | null;
  diagnosticReason: string | null;
  maintenance?: boolean;
  maintenanceState?: string | null;
  maintenanceSince?: string | null;
  maintenanceReason?: string | null;
}

export interface NextScheduleChange {
  at: string;
  ruleName: string | null;
}

export interface NowPlaying {
  station: NowStation;
  track: NowTrack | null;
  source: NowSource | null;
  listeners: { available: boolean; count: number | null };
  nextTrack: { id: string; title: string; artist: string | null; duration: number | null } | null;
  nextScheduleChange: NextScheduleChange | null;
  statsAvailable: boolean;
  queueRevision: number | null;
  historyRevision: number | null;
  /** Время формирования снимка сервером; упорядочивает поколения данных. */
  serverTime: string | null;
}

export type DuplicateKind = 'content' | 'tags' | 'possible';
export type TrackCoverKind = 'custom' | 'file' | 'none';

export type EnrichmentAction = 'tags' | 'cover';
export type EnrichmentTagField = 'title' | 'artist' | 'album' | 'genre' | 'year';

export interface TrackProposalSummary {
  id: string;
  actions: EnrichmentAction[];
}

export interface EnrichmentTagChange {
  from: string | number | null;
  to: string | number | null;
  missing: boolean;
  kind: string | null;
}

export interface EnrichmentCandidateTags {
  title: string | null;
  artist: string | null;
  album: string | null;
  year: number | null;
  genre: string | null;
}

export interface EnrichmentCandidateCover {
  previewUrl: string | null;
  available: boolean;
  kind: string | null;
}

export interface EnrichmentCandidate {
  id: string;
  tags: EnrichmentCandidateTags;
  duration: number | null;
  versionLabel: string | null;
  releaseTitle: string | null;
  releaseYear: number | null;
  cover: EnrichmentCandidateCover | null;
  changes: Partial<Record<EnrichmentTagField, EnrichmentTagChange>>;
  conflicts: string[];
  conflictFields: string[];
  reasons: string[];
}

export interface EnrichmentProposal {
  id: string;
  trackId: string;
  reasons: string[];
  sourceLabel: string | null;
  releaseUrl: string | null;
  actions: EnrichmentAction[];
  candidates: EnrichmentCandidate[];
  changes: string[];
  conflicts: string[];
  conflictFields: string[];
  version: string | null;
  expectedVersion: string | null;
}

export interface TrackEnrichmentConfigInfo {
  autoEnabled: boolean;
  audioRecognitionEnabled: boolean;
  audioAvailable: boolean;
  inheritanceEffective: boolean;
  inheritanceKeyAvailable: boolean;
  inheritanceStatus: string | null;
  globalUserKeyConfigured: boolean;
  ownKeyConfigured: boolean;
  appKeyConfigured: boolean;
  keySource: string;
  acoustidStatus: string | null;
}

export type EnrichmentProviderState =
  | 'ok'
  | 'idle'
  | 'rate_limited'
  | 'temporarily_unavailable'
  | 'key_rejected'
  | 'no_key'
  | 'disabled'
  | 'unavailable'
  | 'unknown';

export interface EnrichmentProviderStatus {
  provider: string;
  state: EnrichmentProviderState;
  code: string | null;
  category: string | null;
  updatedAt: string | null;
  lastSuccessAt: string | null;
}

export interface EnrichmentStatus {
  audioAvailable: boolean;
  providers: Record<string, EnrichmentProviderStatus>;
  config: StationEnrichmentSettings | null;
  raw: Record<string, unknown>;
}

export interface TrackEnrichmentInfo {
  version: string | null;
  complete: boolean;
  missing: string[];
  protected: string[];
  actionable: string[];
  damagedCover: boolean;
  status: string;
  canSearch: boolean;
  canUndo: boolean;
  audioAvailable: boolean;
  configEpoch: string | null;
  lastSearchAt: string | null;
  keyStatus: string;
  config: TrackEnrichmentConfigInfo;
}

export interface TrackEnrichmentResponse {
  track: Track;
  proposal: EnrichmentProposal | null;
  version: string;
  configEpoch: string | null;
  enrichment: TrackEnrichmentInfo;
}

export interface EnrichmentSearchResponse {
  state: string;
  proposal: EnrichmentProposal | null;
  track: Track | null;
  version: string;
  configEpoch: string | null;
}

export interface EnrichmentMutationResponse {
  track: Track | null;
  proposal: EnrichmentProposal | null;
  version: string;
}

export interface StationEnrichmentSettings {
  autoEnabled: boolean;
  audioEnabled: boolean;
  inheritUserKey: boolean;
  ownKeyConfigured: boolean;
  keyMode: string;
  keySource: string;
  keyStatus: string;
  globalAutoEnabled: boolean;
  globalAudioEnabled: boolean;
  inheritGlobal: boolean;
  inheritUserKeyEffective: boolean;
  inheritanceStatus: string;
  inheritanceKeyAvailable: boolean;
  inheritanceEffective: boolean;
  acoustidStatus: string;
  globalUserKeyConfigured: boolean;
  appKeyConfigured: boolean;
  effectiveAutoEnabled: boolean;
  effectiveAudioRecognitionEnabled: boolean;
  audioAvailable: boolean;
  configEpoch: string;
}

export interface StationEnrichmentPatch {
  auto_enabled?: boolean;
  audio_recognition_enabled?: boolean;
  inherit_user_key?: boolean;
  acoustid_user_key?: string;
  acoustid_user_key_action?: 'replace' | 'set' | 'delete' | 'clear' | 'inherit';
}

export interface PlatformEnrichmentState {
  autoEnabled: boolean;
  audioRecognitionEnabled: boolean;
  inheritUserKey: boolean;
  inheritUserKeyEffective: boolean;
  inheritanceStatus: string;
  inheritanceKeyAvailable: boolean;
  acoustidStatus: string;
  appKeyConfigured: boolean;
  globalUserKeyConfigured: boolean;
  userKeyConfigured: boolean;
  audioAvailable: boolean;
  configEpoch: string;
  raw: Record<string, unknown>;
}

export interface Track {
  id: string;
  title: string;
  artist: string | null;
  album: string | null;
  genre: string | null;
  year: number | null;
  duration: number | null;
  bitrate: number | null;
  size: number | null;
  ext: string | null;
  coverUrl: string | null;
  coverKind: TrackCoverKind;
  isDuplicate: boolean;
  duplicateKind: DuplicateKind | null;
  duplicateOf: string | null;
  canRevertCover: boolean;
  originalCoverUrl: string | null;
  sourceFilename: string | null;
  createdAt: string | null;
  playlistsCount: number | null;
  proposal?: TrackProposalSummary | null;
}

export interface TrackPage {
  items: Track[];
  total: number;
  library: { count: number; bytes: number };
  /** Количество треков с открытыми предложениями (не кандидатов), с учётом q. */
  proposalTracksTotal: number;
}

export type TrackSortField = 'title' | 'artist' | 'album' | 'duration' | 'created';

export interface TrackQuery {
  q?: string;
  sort?: TrackSortField;
  order?: 'asc' | 'desc';
  limit?: number;
  offset?: number;
  hasProposal?: boolean;
}

export type PlaylistCoverKind = 'custom' | 'auto' | 'none';

export interface Playlist {
  id: string;
  name: string;
  description: string | null;
  system: boolean;
  coverUrl: string | null;
  coverKind: PlaylistCoverKind;
  trackCount: number;
  duration: number;
  shuffle: boolean;
  repeatMode: RepeatMode;
  createdAt: string | null;
  updatedAt: string | null;
  pendingDeleteCount: number | null;
  repeatGovernedBy: RepeatGovernedBy;
}

export interface PlaylistDetail {
  playlist: Playlist;
  tracks: Track[];
  tracksTotal: number;
}

export interface AddTracksResult {
  added: number;
  skipped: number;
  unavailable: number;
  playlist: Playlist;
  application: ApplicationState | null;
  inCurrentCycle: boolean;
  engineSynced: boolean | null;
  stateRevision: number | null;
  appliedRevision: number | null;
  error: string | null;
}

export interface RemoveTrackResult {
  removed: boolean;
  playlist: Playlist;
  application: ApplicationState | null;
  engineSynced: boolean | null;
  stateRevision: number | null;
  appliedRevision: number | null;
  error: string | null;
}

export interface TrackIdPage {
  ids: string[];
  total: number;
}

export interface ScheduleRule {
  id: string;
  name: string;
  playlistId: string | null;
  useRotation: boolean;
  rotation: number;
  days: number[];
  start: string;
  end: string;
  enabled: boolean;
  priority: number;
  transition: string;
}

export interface ScheduleRuleInput {
  name: string;
  playlist_id: string | null;
  use_rotation: boolean;
  days: number[];
  start: string;
  end: string;
  enabled: boolean;
  priority: number;
  transition: string;
}

export interface ScheduleData {
  rules: ScheduleRule[];
  timezone: string | null;
  enabled: boolean | null;
  stateRevision: number | null;
}

export interface RotationItem {
  id: string | null;
  playlistId: string;
  playlistName: string | null;
  enabled: boolean;
  trackCount: number;
  position: number;
}

export interface Rotation {
  mode: RotationMode;
  items: RotationItem[];
  revision: number | null;
  raw?: Record<string, unknown>;
}

export interface QueueItem {
  id: string;
  position: number | null;
  track: Track | null;
  sourceKind: string | null;
  sourceLabel: string | null;
  prepared: boolean;
  manual: boolean;
  estimatedStart: string | null;
}

/** Позиция фактического остатка прохода (read-only, STABILITY-05 §8.4). */
export interface PassRemainderItem {
  trackId: string;
  track: Track;
}

/**
 * Остаток фактического прохода: только ещё не начавшиеся автоматические
 * позиции, без уже видимой очереди, ручных вставок и следующего прохода.
 * `repeatOne` означает, что обычный остаток зазвучит лишь после выхода из
 * повтора трека.
 */
export interface PassRemainder {
  sourceKey: string | null;
  cycle: number;
  repeatOne: boolean;
  total: number;
  offset: number;
  limit: number | null;
  items: PassRemainderItem[];
}

export interface QueueSnapshot {
  current: QueueItem | null;
  items: QueueItem[];
  depth: number | null;
  stateRevision: number | null;
  engineSynced: boolean | null;
  appliedRevision: number | null;
  shuffled: number | null;
  removed: number | null;
  remainder: PassRemainder | null;
}

/**
 * Фактическое состояние движка из admin station status. Нужно, чтобы обзор не
 * выдавал техническую тишину за здоровый эфир.
 */
export interface StationRuntimeStatus {
  state: StationStatus;
  status: StationStatus;
  label: string;
  reason: string | null;
  desired: DesiredState;
  unitActive: boolean;
  unitState: string | null;
  mountPresent: boolean;
  statsAvailable: boolean;
  listeners: number | null;
  bitrate: number | null;
  hasCurrent: boolean;
  currentDuration: number | null;
  sourceHasTracks: boolean;
  futureCount: number;
  audioReality: boolean | null;
  recoveryPending: boolean;
  recoveryBlocked: boolean;
  /** Временное техническое обслуживание, назначенное владельцем. */
  maintenance: boolean;
  maintenanceState: string | null;
  maintenanceSince: string | null;
  maintenanceReason: string | null;
  since: string | null;
  lastStart: string | null;
  lastError: string | null;
  lastErrorId: string | null;
  lastErrorCorrelationId: string | null;
  queue: QueueSnapshot | null;
  stateRevision?: number | null;
  appliedRevision?: number | null;
  serverTime?: string | null;
  operationId?: string | null;
  phase?: PlaybackOperationPhase | null;
  activeOperation?: PlaybackOperation | null;
  lastOperation?: PlaybackOperation | null;
  sync?: StationSyncInfo | null;
}

export interface Settings {
  stationName: string;
  stationDescription: string;
  stationGenre: string;
  bitrate: number;
  timezone: string;
  scheduleEnabled: boolean;
  defaultTransition: string;
  defaultPlaylistId: string;
  queueDepth: number;
  maxUploadMb: number;
  maxLibraryGb: number;
  desiredState: DesiredState;
  playbackMode: PlaybackMode;
  selectedPlaylistId: string | null;
  engineLastStart: string;
  engineLastError: string;
  engineLastErrorId: string;
  engineLastErrorCorrelationId: string;
}

/** Состояние источника квантовой случайности для карточки настроек. */
export type RandomnessState =
  | 'not_configured'
  | 'unknown'
  | 'connected'
  | 'auth_error'
  | 'rate_limited'
  | 'temporarily_unavailable'
  | 'error'
  | 'quota_exhausted';

/** Фактический источник, обслуживший последнюю завершённую операцию. */
export type RandomnessSource = 'anu' | 'lfdr' | 'local';

/** Состояние подключения ключа ANU (отдельно от доступности источника). */
export type AnuKeyStatus = 'connected' | 'not_configured' | 'key_rejected' | 'unknown';

/** Доступность текущего источника случайности с учётом квоты и лимитов провайдера. */
export type AnuAvailability =
  | 'active_connected'
  | 'quota_exhausted'
  | 'rate_limited'
  | 'temporarily_unavailable'
  | 'key_rejected'
  | 'not_configured'
  | 'unknown';

export interface AnuSourceAvailability {
  source: string;
  label: string;
  configured: boolean;
  state: string;
  availability: string | null;
  bufferedBytes: number;
  lastError: string | null;
  lastErrorAt: string | null;
  lastSuccessAt: string | null;
  lastUsedAt: string | null;
  keyStatus: AnuKeyStatus | null;
}

export interface AnuSources {
  anu: AnuSourceAvailability;
  lfdr: AnuSourceAvailability;
  local: AnuSourceAvailability;
}

export interface RandomnessSourceStatus {
  configured: boolean;
  state: RandomnessState;
  availability: string | null;
  keyStatus: AnuKeyStatus | null;
  label: string | null;
  bufferedBytes: number;
  lastError: string | null;
  lastErrorAt: string | null;
  lastFallback: string | null;
  lastFallbackAt: string | null;
  lastSuccessAt: string | null;
  lastUsedAt: string | null;
}

export interface RandomnessQuota {
  provider: string | null;
  scope: string | null;
  scopeMode: string | null;
  perStation: boolean;
  shared: boolean;
  authoritative: boolean;
  limit: number;
  used: number;
  remaining: number;
  fillRatio: number;
  fillPercent: number;
  month: string;
  persisted: boolean;
  period: string | null;
  periodTimezone: string | null;
  periodStart: string | null;
  resetAt: string | null;
}

export interface RandomnessLastUsed {
  source: RandomnessSource | null;
  at: string | null;
}

export interface RandomnessLastError {
  source: string | null;
  category: string | null;
  at: string | null;
}

/** Ответ GET /api/admin/settings/qrng; сохранённый ключ никогда не приходит. */
export interface RandomnessStatus {
  sources: {
    anu: RandomnessSourceStatus;
    lfdr: RandomnessSourceStatus;
    local?: AnuSourceAvailability;
  };
  keyStatus: AnuKeyStatus;
  availability: AnuAvailability;
  lastUsed: RandomnessLastUsed;
  lastUsedSource: RandomnessSource | null;
  lastUsedSourceLabel: string | null;
  lastError: RandomnessLastError;
  activeSource: 'anu' | 'lfdr' | null;
  quota: RandomnessQuota | null;
}

/** Ответ POST /api/admin/settings/anu/check: проверка не меняет сохранённый ключ. */
export interface AnuCheckResult {
  ok: boolean;
  category: string | null;
  cached: boolean;
  retryable: boolean;
  status: RandomnessStatus;
}

export interface PlaylistPlayResult {
  status: 'switching' | 'applied' | 'already_active';
  started: boolean;
  engineSynced: boolean;
  application: string | null;
  error: string | null;
  playlist: Playlist;
  station: StationState | null;
  stateRevision: number | null;
  appliedRevision: number | null;
  operationId?: string | null;
  phase?: PlaybackOperationPhase | null;
  operation?: PlaybackOperation | null;
  activeOperation?: PlaybackOperation | null;
  lastOperation?: PlaybackOperation | null;
  sync?: StationSyncInfo | null;
  serverTime?: string | null;
}

export interface PlaylistUpdateResult {
  playlist: Playlist;
  application: ApplicationState;
  engineSynced: boolean;
  stateRevision: number | null;
  appliedRevision: number | null;
  error: string | null;
}

export interface StationModeResult {
  state: StationState;
  engineSynced: boolean | null;
  application: string | null;
  stateRevision: number | null;
  appliedRevision: number | null;
  error: string | null;
}

export interface SyncMutationResult {
  engineSynced: boolean | null;
  application: string | null;
  stateRevision: number | null;
  appliedRevision: number | null;
  error: string | null;
  operationId?: string | null;
  phase?: PlaybackOperationPhase | null;
  operation?: PlaybackOperation | null;
  activeOperation?: PlaybackOperation | null;
  lastOperation?: PlaybackOperation | null;
  sync?: StationSyncInfo | null;
  serverTime?: string | null;
}

export interface RotationSaveResult extends SyncMutationResult {
  rotation: Rotation | null;
}

export interface RuntimeApplyResult {
  applied: boolean;
  restartRequired: boolean | null;
  error: string | null;
  errorId?: string | null;
  statusCode: number | null;
  path: string | null;
  raw: Record<string, unknown>;
}

export interface ApplyResultItem extends RuntimeApplyResult {
  stationId: string | null;
  slug: string | null;
  name: string | null;
}

export interface ApplyResultsSummary {
  status: 'applied' | 'restart_required' | 'partial' | 'failed';
  results: ApplyResultItem[];
  failed: ApplyResultItem[];
  restartRequired: ApplyResultItem[];
  restartStations: string[];
  appliedCount: number;
  total: number;
  affectedStations: StationRef[];
  error: string | null;
  raw: Record<string, unknown> | null;
}

export interface PlatformAnuMutationResult {
  status: PlatformAnuStatus;
  applyResults: ApplyResultsSummary | null;
  affectedStations: StationRef[];
}

export interface StationConfigApplyResult {
  ok: boolean;
  runtimeApply: RuntimeApplyResult | null;
  restarted: boolean | null;
  station: StationConfig | null;
  errorId: string | null;
  raw: Record<string, unknown>;
}

export interface PlatformEffectiveApplyResult {
  ok: boolean;
  applyResults: ApplyResultsSummary | null;
  appliedStations: string[];
  restartRequired: boolean;
  restartStations: string[];
  error: string | null;
  errorId: string | null;
  raw: Record<string, unknown>;
}

export interface BackupDeleteResult {
  cancelling: boolean;
  deleted: boolean;
  raw: Record<string, unknown>;
}

export interface BackupRestoreResult {
  runtime: RuntimeApplyResult | null;
  effectiveSettingsPush: RuntimeApplyResult | null;
  restarted: boolean | null;
  raw: Record<string, unknown>;
}

export interface DeleteTrackResult {
  /** Физическое удаление файла с диска подтверждено сервером. */
  deleted: boolean;
  pending: boolean;
  /** Причина ожидания удаления (код или текст сервера). */
  pendingReason: string | null;
  /** Сервер подтвердил отсутствие файла на диске. */
  fileRemoved: boolean;
  /** Файл намеренно сохранён, потому что его использует другой трек. */
  sharedFile: boolean;
  playlistsCount: number | null;
  mode: DeleteMode | null;
  current: boolean;
  skipped: boolean;
}

export interface BulkDeleteResult {
  marked: string[];
  deleted: string[];
  purged: string[];
  pending: string[];
  notFound: string[];
  current: string[];
  /** Устаревшее скалярное поле старого backend (fallback для одной причины). */
  pendingReason: string | null;
  /** Причины ожидания по каждому track_id из реального ответа bulk-delete. */
  pendingReasons: Record<string, string>;
  /** Устаревшее скалярное поле старого backend (fallback file_removed). */
  fileRemoved: boolean | null;
  /** Статус file_removed по каждому track_id из карты ответа. */
  fileRemovedByTrack: Record<string, boolean>;
  /** Карта намеренно сохранённых общих файлов по track_id. */
  sharedFiles: Record<string, boolean>;
  mode: DeleteMode;
  skipped: boolean;
}

export interface StorageInfo {
  tracks: number;
  bytes: number;
  coverBytes: number;
  dbBytes: number;
  freeBytes: number;
  totalBytes: number;
  limitGb: number;
}

export interface ServiceInfo {
  id: string;
  unit: string | null;
  label: string;
  state: 'active' | 'inactive' | 'failed' | 'starting' | 'unknown';
  stateLabel: string;
  detail: string | null;
  lastStart: string | null;
  lastError: string | null;
  lastErrorId: string | null;
  lastErrorCorrelationId: string | null;
}

export interface RadioLink {
  key: string;
  label: string;
  url: string;
  description: string | null;
  primary: boolean;
}

export interface RadioLinkGroup {
  origin: PublicOrigin;
  links: RadioLink[];
}

export interface AdminLinks {
  links: RadioLink[];
  origins: RadioLinkGroup[];
}

export interface HistoryEntry {
  id: string | null;
  trackId: string | null;
  title: string;
  artist: string | null;
  album: string | null;
  coverUrl: string | null;
  startedAt: string | null;
  endedAt: string | null;
  sourceKind: string | null;
  sourceRef: string | null;
}

/** Публичная read-only проекция реально подготовленной очереди станции. */
export interface PublicQueueItem {
  position: number;
  title: string;
  artist: string | null;
  duration: number | null;
  coverUrl: string | null;
}

export interface PublicQueue {
  queueRevision: number | null;
  serverTime: string | null;
  stopped: boolean;
  items: PublicQueueItem[];
}

export interface LoginResult {
  ok: boolean;
  csrfToken: string | null;
  user: AuthUser | null;
  stations: AuthStation[];
}

export interface MeResult {
  authenticated: boolean;
  csrfToken: string | null;
  user: AuthUser | null;
  stations: AuthStation[];
}

export interface ConflictInfo {
  ruleIds: string[];
  message: string;
}

/* ------------------------------------------------------------------ */
/* Загрузка музыки (VD-RADIO-MEDIA-02)                                 */
/* ------------------------------------------------------------------ */

export type DecisionAction = 'save' | 'skip' | 'replace';

/** Поля сравнения «В медиатеке» / «Новый файл». */
export interface TrackComparison {
  id: string | null;
  title: string | null;
  artist: string | null;
  album: string | null;
  duration: number | null;
  size: number | null;
  bitrate: number | null;
  coverUrl: string | null;
}

/** Существующий трек — кандидат на замену файла (MEDIA-03). */
export interface ReplaceCandidate extends Omit<TrackComparison, 'id'> {
  id: string;
  isDuplicate: boolean;
}

/** Разобранный ответ одиночного решения replace. */
export interface ReplaceDecisionResult {
  status: 'replaced' | 'identical' | 'stale' | 'failed';
  replaced: boolean;
  identical: boolean;
  trackId: string | null;
  track: Track | null;
  engineSynced: boolean;
  error: string | null;
  application: ApplicationState | null;
  stateRevision: number | null;
  appliedRevision: number | null;
}

/** Per-item outcome of the batch replace endpoint. */
export interface ReplaceBatchItem {
  id: string;
  status: string;
  trackId: string | null;
  error: string | null;
}

export interface ReplaceBatchResult {
  replaced: number;
  skipped: number;
  failed: number;
  conflicts: number;
  identical: number;
  items: ReplaceBatchItem[];
  application: ApplicationState | null;
  engineSynced: boolean;
  stateRevision: number | null;
  appliedRevision: number | null;
}

export interface PendingMatch {
  kind: DuplicateKind;
  track: TrackComparison;
}

export interface PendingUpload {
  id: string;
  reason: DuplicateKind | null;
  metadata: TrackComparison | null;
  matches: PendingMatch[];
  decision: DecisionAction | null;
}

export type UploadItemState =
  | 'queued'
  | 'uploading'
  | 'processing'
  | 'added'
  | 'pending'
  | 'saved'
  | 'replaced'
  | 'skipped'
  | 'cancelled'
  | 'error';

export interface UploadBatchItem {
  id: string;
  filename: string;
  size: number | null;
  state: UploadItemState;
  reason: DuplicateKind | null;
  metadata: TrackComparison | null;
  matches: PendingMatch[];
  decision: DecisionAction | null;
  decisionTarget: string | null;
  error: string | null;
  canReplace: boolean;
  identical: boolean;
  replaceTarget: ReplaceCandidate | null;
  replaceCandidates: ReplaceCandidate[];
}

export interface UploadBatchCounts {
  added: number;
  replaced: number;
  pending: number;
  skipped: number;
  errors: number;
}

export type UploadBatchStatus =
  | 'uploading'
  | 'processing'
  | 'pending'
  | 'done'
  | 'cancelled'
  | 'error';

export interface UploadBatch {
  id: string;
  status: UploadBatchStatus;
  total: number;
  counts: UploadBatchCounts;
  items: UploadBatchItem[];
}

export type UploadResponse =
  | {
      status: 'added';
      track: Track;
      batchId: string;
      application: ApplicationState | null;
      inCurrentCycle: boolean;
      engineSynced: boolean | null;
      stateRevision: number | null;
      appliedRevision: number | null;
    }
  | {
      status: 'pending';
      pending: PendingUpload;
      batchId: string;
      application: ApplicationState | null;
      inCurrentCycle: boolean;
      engineSynced: boolean | null;
      stateRevision: number | null;
      appliedRevision: number | null;
    };

/* ------------------------------------------------------------------ */
/* Экспорт (VD-RADIO-MEDIA-02)                                          */
/* ------------------------------------------------------------------ */

export type ExportFormat = 'zip' | 'files';
export type ExportMetadataMode = 'tags' | 'original';
export type ExportScopeKind = 'tracks' | 'playlist' | 'library';
export type ExportJobState =
  | 'queued'
  | 'preparing'
  | 'ready'
  | 'downloading'
  | 'cancelled'
  | 'error';

export interface ExportArchive {
  name: string;
  size: number;
}

export interface ExportJob {
  id: string;
  state: ExportJobState;
  processed: number;
  total: number;
  progress: number;
  archive: ExportArchive | null;
  error: string | null;
  expiresAt: string | null;
}

export interface ExportFile {
  trackId: string;
  name: string;
  size: number;
  url: string;
}

export type ExportCreateResult =
  | { kind: 'job'; job: ExportJob }
  | { kind: 'files'; files: ExportFile[] };

export interface ExportRequest {
  scope: ExportScopeKind;
  ids?: string[];
  playlist_id?: string;
  format: ExportFormat;
  metadata: ExportMetadataMode;
}

/** Состав, который показывает диалог экспорта до создания задания. */
export interface ExportComposition {
  scope: ExportScopeKind;
  playlistId?: string;
  ids?: string[];
  title: string;
  coverUrl: string | null;
  count: number;
  size: number | null;
  /** Размер посчитан по загруженной части состава. */
  partialSize?: boolean;
}


/* ------------------------------------------------------------------ */
/* Многостанционная платформа 2.0.0                                    */
/* ------------------------------------------------------------------ */

export type UserRole = 'owner' | 'admin';

export interface AuthUser {
  id: string;
  username: string;
  role: UserRole;
  canCreate: boolean;
}

export interface StationSummary {
  id: string;
  publicOrigins?: PublicOrigin[];
  originRoles?: OriginRoles;
  slug: string;
  name: string;
  description: string | null;
  genre: string | null;
  streamName: string | null;
  icon: string | null;
  color: string | null;
  visible: boolean;
  status: StationStatus | null;
  reason?: string | null;
  desired: DesiredState | null;
  listeners: number | null;
  trackCount: number | null;
  bytes: number | null;
  revision: number | null;
  maintenance?: boolean;
  maintenanceState?: string | null;
  maintenanceSince?: string | null;
  maintenanceReason?: string | null;
  raw?: Record<string, unknown>;
}

export type AuthStation = StationSummary;

export interface StationConfigOverrides {
  bitrate: number | null;
  timezone: string | null;
  transition: string | null;
}

export interface StationConfigEffective {
  bitrate: number;
  timezone: string;
  transition: string;
}

export type AnuMode = 'inherit' | 'own';

export interface StationAnuStatus {
  mode: AnuMode;
  configured: boolean;
  ownConfigured: boolean;
  effectiveConfigured: boolean;
  keyStatus: AnuKeyStatus;
  availability: AnuAvailability;
  state: RandomnessState | 'not_checked' | 'unavailable';
  lastCheckAt: string | null;
  lastUsedSource: RandomnessSource | null;
  lastUsedSourceLabel: string | null;
  lastUsedAt: string | null;
  quota: RandomnessQuota | null;
  sources: AnuSources | null;
  lastError: string | null;
}

export interface StationConfig {
  slug: string;
  name: string;
  description: string | null;
  genre: string | null;
  streamName: string | null;
  icon: string;
  color: string;
  visible: boolean;
  revision: number;
  overrides: StationConfigOverrides;
  effective: StationConfigEffective;
  defaults: StationConfigEffective | null;
  originRoles?: OriginRoles;
  anu: StationAnuStatus;
  enrichment: StationEnrichmentSettings | null;
  runtimeApply: RuntimeApplyResult | null;
  applyResults: ApplyResultsSummary | null;
  raw: Record<string, unknown>;
}

export interface StationConfigPatch {
  name?: string;
  slug?: string;
  description?: string;
  genre?: string;
  stream_name?: string;
  icon?: string;
  color?: string;
  visible?: boolean;
  bitrate?: number | null;
  timezone?: string | null;
  transition?: string | null;
  anu_mode?: AnuMode;
  anu_key?: string;
  enrichment?: StationEnrichmentPatch;
  revision?: number;
}

export interface StationDeletePreview {
  name: string;
  slug: string;
  /** Стабильный station_id, который передаётся в DELETE для stale-защиты. */
  stationId: string | null;
  /** Актуальная revision preview, которую сервер сверяет при DELETE. */
  revision: number | null;
  activeAir: boolean | null;
  /** Активные треки медиатеки (без ожидающих удаления файлов). */
  tracks: number | null;
  /** Физический объём данных станции на диске (музыка, обложки, БД). */
  bytes: number | null;
  musicBytes: number | null;
  coverBytes: number | null;
  dbBytes: number | null;
  /** Треки, исключённые из медиатеки, но чьи файлы ещё ждут удаления. */
  pendingDeleteTracks: number | null;
  /** Объём файлов, ожидающих физического удаления. */
  pendingDeleteBytes: number | null;
  backupsAvailable: boolean | null;
  downloadAvailable: boolean | null;
  downloadLinks: Array<{ label: string; url: string }>;
  raw: Record<string, unknown>;
}

export interface LogoChoice {
  icon: string;
  color: string;
}

export interface PlatformDefaults {
  bitrate: number;
  timezone: string;
  transition: string;
  revision: number | null;
  applyResults: ApplyResultsSummary | null;
  restartStations: string[];
  restartRequired: boolean;
  affectedStations: StationRef[];
  raw: Record<string, unknown>;
}

export interface PlatformAnuStatus {
  configured: boolean;
  keyStatus: AnuKeyStatus;
  availability: AnuAvailability;
  state: RandomnessState | 'not_checked' | 'unavailable';
  lastCheckAt: string | null;
  lastUsedSource: RandomnessSource | null;
  lastUsedSourceLabel: string | null;
  lastUsedAt: string | null;
  quota: RandomnessQuota | null;
  sources: AnuSources | null;
  lastError: string | null;
  raw: Record<string, unknown>;
}

export interface PlatformDiskInfo {
  totalBytes: number | null;
  freeBytes: number | null;
  usedBytes: number | null;
  backupsBytes: number | null;
  reservedBytes: number | null;
  availableBytes: number | null;
  systemReserveBytes: number | null;
}

export interface PlatformDiskSettings {
  reserveBytes: number;
  systemReserveBytes: number;
  defaultReserveBytes: number;
  minReserveBytes: number | null;
  persisted: boolean;
  disk: PlatformDiskInfo;
  raw: Record<string, unknown>;
}

export interface DiskSpaceStatus {
  totalBytes: number;
  usedBytes: number;
  freeBytes: number;
  reservedBytes: number;
  systemReserveBytes: number;
  availableBytes: number;
}

export interface PlatformResources {
  cpuPercent: number | null;
  cpuCores: number | null;
  loadAverage: number[] | null;
  memoryTotalBytes: number | null;
  memoryUsedBytes: number | null;
  memoryFreeBytes: number | null;
  disk: PlatformDiskInfo;
  musicBytes: number | null;
  tempBytes: number | null;
  backupsBytes: number | null;
  stationsCount: number | null;
  raw: Record<string, unknown>;
}

export type BackupKind = 'settings_data' | 'full';

export interface BackupPolicy {
  autoBackups: boolean;
  stationIds: string[];
  type: BackupKind;
  schedule: string;
  retention: number;
  nextRunAt: string | null;
  raw: Record<string, unknown>;
}

export type BackupStatus =
  | 'queued'
  | 'running'
  | 'cancelling'
  | 'ready'
  | 'error'
  | 'cancelled'
  | 'unknown';

export interface BackupItem {
  id: string;
  stationId: string | null;
  stationSlug: string | null;
  stationName: string | null;
  createdAt: string | null;
  type: BackupKind;
  sizeBytes: number | null;
  status: BackupStatus;
  error: string | null;
  progress: number | null;
  canCancel: boolean;
  downloadAvailable: boolean;
  canRestore: boolean;
  requiresStop: boolean | null;
  raw: Record<string, unknown>;
}

export interface BackupsPayload {
  items: BackupItem[];
  disk: PlatformDiskInfo | null;
  nextRunAt: string | null;
  raw: Record<string, unknown>;
}

export interface BackupEstimate {
  sizeBytes: number | null;
  tempBytes: number | null;
  freeAfterBytes: number | null;
  freeBytes: number | null;
  totalBytes: number | null;
  allowed: boolean | null;
  reason: string | null;
  raw: Record<string, unknown>;
}

export interface PlatformService extends ServiceInfo {
  scope?: string | null;
}

export interface PlatformServiceUnitStatus {
  unit: string | null;
  status: string;
}

/** Станция в ответе GET /api/platform/services (owner-only). */
export interface PlatformServiceStation {
  id: string;
  slug: string | null;
  name: string;
  desiredState: string | null;
  observedState: string | null;
  backend: PlatformServiceUnitStatus | null;
  engine: PlatformServiceUnitStatus | null;
  maintenance: boolean;
  maintenanceState: string | null;
  maintenanceSince: string | null;
  maintenanceReason: string | null;
  raw?: Record<string, unknown>;
}

export interface PendingSourceCancelResult {
  cancelled: boolean | null;
  state: StationState | null;
  stateRevision: number | null;
  appliedRevision: number | null;
  engineSynced: boolean | null;
  application: string | null;
}

/** Durable статус глобальной или станционной технической операции. */
export interface PlatformOperation {
  id: string | null;
  operationId: string | null;
  scope: string | null;
  action: string | null;
  status: string;
  stationId: string | null;
  affectedStations: string[];
  startedAt: string | null;
  finishedAt: string | null;
  currentStep: string | null;
  error: string | null;
  errorId: string | null;
  correlationId: string | null;
  reused?: boolean;
  deduplicated?: boolean;
  raw?: Record<string, unknown>;
}

export interface PlatformServicesPayload {
  services: PlatformService[];
  stations: PlatformServiceStation[];
  stationCount: number | null;
  maintenance: boolean;
  maintenanceState: string | null;
  maintenanceStationIds: string[];
  platformOperation: PlatformOperation | null;
  lastStart: string | null;
  lastError: string | null;
  raw?: Record<string, unknown>;
}

export interface StationServiceUnitStatuses {
  backend: PlatformServiceUnitStatus | null;
  engine: PlatformServiceUnitStatus | null;
}

export interface StationServiceRuntime {
  desiredState: string | null;
  observedState: string | null;
  lastError: string | null;
}

export interface StationServiceActionResult {
  ok: boolean;
  operationId: string | null;
  correlationId: string | null;
  stationId: string;
  action: string;
  maintenance: boolean;
  maintenanceState: string | null;
  maintenanceSince: string | null;
  station: Record<string, unknown> | null;
  services: StationServiceUnitStatuses | null;
  runtime: StationServiceRuntime | null;
  errorId: string | null;
  raw?: Record<string, unknown>;
}

export interface RadioRestartResult {
  operationId: string | null;
  scope: string;
  status: string;
  affectedStations: string[];
  reused: boolean;
  deduplicated: boolean;
  raw?: Record<string, unknown>;
}

export interface StationRef {
  id: string | null;
  slug: string | null;
  name: string;
}

export interface AdminAccount {
  id: string;
  username: string;
  role: UserRole;
  canCreate: boolean;
  status: 'active' | 'blocked';
  active: boolean;
  blocked: boolean;
  blockedAt: string | null;
  isLastOwner: boolean;
  stations: StationRef[];
  revision: number | null;
  createdAt: string | null;
  updatedAt: string | null;
  lastLoginAt: string | null;
  raw: Record<string, unknown>;
}

export interface PlatformAdmins {
  admins: AdminAccount[];
  blockedAdmins: AdminAccount[];
  invitations: InvitationState[];
  ownerCount: number;
  activeCount: number;
  blockedCount: number;
}

export interface InvitationState {
  id: string;
  stations: StationRef[];
  canCreate: boolean;
  ttlHours: number | null;
  expiresAt: string | null;
  createdAt: string | null;
  acceptedAt: string | null;
  revokedAt: string | null;
  state: 'pending' | 'accepted' | 'expired' | 'revoked';
  raw: Record<string, unknown>;
}

export interface ShareLinks {
  primary: string | null;
  reserve: string | null;
  token: string | null;
  expiresAt: string | null;
  originRoles?: OriginRoles;
}

export interface InvitationCreated {
  invitation: InvitationState;
  links: ShareLinks;
}

export interface InviteDetails {
  valid: boolean;
  stations: StationRef[];
  canCreate: boolean;
  expiresAt: string | null;
  username: string | null;
  raw: Record<string, unknown>;
}
