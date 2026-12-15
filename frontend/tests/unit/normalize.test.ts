import { describe, expect, it } from 'vitest';
import {
  PayloadError,
  normalizeAddTracksResult,
  normalizeAdminOriginsStatus,
  normalizeLinks,
  normalizeOrigins,
  observerServer,
  linksByOrigin,
  remapPublicCoverUrl,
  normalizePassRemainder,
  normalizePlaylist,
  normalizePlaylistDetail,
  normalizeQueueSnapshot,
  normalizeRemoveTrackResult,
  normalizeServices,
  normalizeSettings,
  normalizeStationRuntimeStatus,
  normalizeStorage,
  normalizeTrackIds,
} from '../../src/lib/api';
import { describeStationStatus } from '../../src/lib/status';
import { scopeSelectionState, toggleScopeSelection } from '../../src/lib/selection';
import { primaryEligible } from '../../src/admin/DomainsCard';

const trackPayload = {
  id: 't1',
  title: 'Сиреневый дождь',
  artist: 'Vanilla Dream',
  album: 'Ночные волны',
  genre: 'Ambient',
  year: 2026,
  duration: 238.0,
  bitrate: 320,
  size: 9520000,
  ext: 'mp3',
  cover_url: 'https://radio.example/api/public/cover/t1',
  play_count: 12,
  pending_delete: false,
  created_at: '2026-11-20T18:00:00+00:00',
  updated_at: '2026-11-20T18:00:00+00:00',
  stream_url: '/api/admin/tracks/t1/stream',
};

/** Форма ответа GET /api/admin/playlists/{id} по contract-1.0.1 §B. */
const playlistDetailPayload = {
  playlist: {
    id: 'p1',
    name: 'Ночной сиреневый',
    description: 'Медленные треки',
    system: false,
    shuffle: true,
    repeat_mode: 'all',
    cover_url: 'https://radio.example/api/public/playlist-cover/p1?v=1764000000',
    cover_kind: 'auto',
    track_count: 1,
    duration: 238.0,
    created_at: '2026-11-20T18:00:00+00:00',
    updated_at: '2026-11-20T18:05:00+00:00',
    tracks: [trackPayload],
    tracks_total: 1,
  },
};

describe('playlist detail normalizer', () => {
  it('reads tracks from playlist.tracks (prod defect: empty playlist)', () => {
    const detail = normalizePlaylistDetail(playlistDetailPayload);
    expect(detail.playlist.id).toBe('p1');
    expect(detail.playlist.trackCount).toBe(1);
    expect(detail.playlist.duration).toBe(238);
    expect(detail.tracks.map((track) => track.id)).toEqual(['t1']);
    expect(detail.tracksTotal).toBe(1);
  });

  it('does not silently turn a malformed detail into an empty playlist', () => {
    expect(() => normalizePlaylistDetail({ playlist: { id: 'p1' } })).toThrow(PayloadError);
    expect(() =>
      normalizePlaylistDetail({ playlist: { ...playlistDetailPayload.playlist, tracks: 'nope' } }),
    ).toThrow(PayloadError);
  });

  it('normalizes the system playlist flags and fixed name', () => {
    const system = normalizePlaylist({
      id: 'library',
      name: 'library',
      description: 'Все треки медиатеки. Обновляется автоматически.',
      system: true,
      shuffle: true,
      repeat_mode: 'all',
      cover_url: null,
      cover_kind: 'none',
      track_count: 42,
      duration: 7200,
      created_at: null,
      updated_at: null,
    });
    expect(system.system).toBe(true);
    expect(system.name).toBe('Вся медиатека');
    expect(system.trackCount).toBe(42);
  });
});

describe('services normalizer', () => {
  const servicesPayload = {
    services: [
      {
        id: 'api',
        unit: 'vanilla-dream-radio-api.service',
        label: 'Backend',
        state: 'active',
        state_label: 'Работает',
        detail: 'Сервис отвечает',
        last_start: '2026-11-25T01:00:00+00:00',
        last_error: null,
      },
      {
        id: 'liquidsoap',
        unit: 'vanilla-dream-radio-liquidsoap.service',
        label: 'Liquidsoap',
        state: 'active',
        state_label: 'Работает',
        detail: 'systemctl is-active',
        last_start: null,
        last_error: null,
      },
    ],
    last_start: '2026-11-25T04:07:00+00:00',
    last_error: 'Движок перезапускался',
    engine_last_error_id: 'err_engine_1',
    engine_last_error_correlation_id: 'req_corr_2',
  };

  it('reads services[].unit and top-level engine fallbacks', () => {
    const services = normalizeServices(servicesPayload);
    expect(services).toHaveLength(2);
    expect(services[0]?.unit).toBe('vanilla-dream-radio-api.service');
    expect(services[1]?.label).toBe('Liquidsoap');
    expect(services[1]?.lastStart).toBe('2026-11-25T04:07:00+00:00');
    expect(services[1]?.lastError).toBe('Движок перезапускался');
    expect(services[1]?.lastErrorId).toBe('err_engine_1');
    expect(services[1]?.lastErrorCorrelationId).toBe('req_corr_2');
    expect(services[0]?.lastErrorId).toBeNull();
  });

  it('reads service-level error ids, starting state and tolerates absent ids', () => {
    const services = normalizeServices({
      services: [
        {
          id: 'api',
          unit: 'vanilla-dream-radio-api.service',
          state: 'active',
          last_error: null,
        },
        {
          id: 'liquidsoap',
          unit: 'vanilla-dream-radio-liquidsoap.service',
          state: 'starting',
          state_label: 'Запускается',
          last_error: 'Не удалось запустить движок',
          last_error_id: 'err_sync_1',
          last_error_correlation_id: 'req_sync_2',
        },
      ],
    });
    expect(services[0]?.state).toBe('active');
    expect(services[0]?.lastErrorId).toBeNull();
    expect(services[0]?.lastErrorCorrelationId).toBeNull();
    expect(services[1]?.state).toBe('starting');
    expect(services[1]?.stateLabel).toBe('Запускается');
    expect(services[1]?.lastErrorId).toBe('err_sync_1');
    expect(services[1]?.lastErrorCorrelationId).toBe('req_sync_2');
  });

  it('throws instead of showing «Нет данных о службах» for a malformed payload', () => {
    expect(() => normalizeServices({})).toThrow(PayloadError);
  });
});

describe('storage normalizer', () => {
  it('reads numeric contract fields, not object-shaped guesses', () => {
    const storage = normalizeStorage({
      tracks: 7,
      bytes: 74040000,
      cover_bytes: 120000,
      db_bytes: 65536,
      free_bytes: 41000000000,
      total_bytes: 97000000000,
      limit_gb: 0,
    });
    expect(storage).toEqual({
      tracks: 7,
      bytes: 74040000,
      coverBytes: 120000,
      dbBytes: 65536,
      freeBytes: 41000000000,
      totalBytes: 97000000000,
      limitGb: 0,
    });
  });

  it('rejects malformed numeric storage instead of showing zeroes', () => {
    expect(() => normalizeStorage({ tracks: '7', bytes: 1, free_bytes: 2, total_bytes: 3 })).toThrow(
      PayloadError,
    );
  });
});

describe('queue normalizer', () => {
  const queuePayload = {
    current: {
      position_id: 'pos-current',
      track: trackPayload,
      source: { kind: 'library', label: 'Вся медиатека', playlist_id: 'library', name: 'Вся медиатека' },
      started_at: '2026-11-25T04:00:00+00:00',
      elapsed: 12.5,
    },
    items: [
      {
        id: 'pos-next',
        track: { ...trackPayload, id: 't2', title: 'Тихий сигнал' },
        source: { kind: 'library', label: 'Вся медиатека', playlist_id: 'library', name: 'Вся медиатека' },
        prepared: true,
        manual: false,
        estimated_start: '2026-11-25T04:04:00+00:00',
      },
    ],
    depth: 6,
  };

  it('accepts queue.current.position_id from the backend snapshot', () => {
    const snapshot = normalizeQueueSnapshot(queuePayload);
    expect(snapshot.current?.id).toBe('pos-current');
    expect(snapshot.items[0]?.id).toBe('pos-next');
    expect(snapshot.items[0]?.prepared).toBe(true);
  });

  it('throws for an item without id/position_id', () => {
    expect(() =>
      normalizeQueueSnapshot({ current: { track: trackPayload }, items: [], depth: 6 }),
    ).toThrow(PayloadError);
  });
});

describe('pass remainder normalizer', () => {
  it('keeps the read-only remainder shape from the dedicated page', () => {
    const remainder = normalizePassRemainder({
      source_key: 'playlist:p1',
      cycle: 3,
      repeat_one: true,
      total: 70,
      offset: 40,
      limit: 40,
      items: [{ track_id: 't41', track: { ...trackPayload, id: 't41' } }],
    });
    expect(remainder.sourceKey).toBe('playlist:p1');
    expect(remainder.cycle).toBe(3);
    expect(remainder.repeatOne).toBe(true);
    expect(remainder.total).toBe(70);
    expect(remainder.offset).toBe(40);
    expect(remainder.limit).toBe(40);
    expect(remainder.items.map((item) => item.trackId)).toEqual(['t41']);
  });

  it('accepts the first page embedded in the queue snapshot', () => {
    const snapshot = normalizeQueueSnapshot({
      current: null,
      items: [],
      depth: 6,
      remainder: {
        total: 2,
        repeat_one: false,
        items: [
          { track_id: 't1', track: trackPayload },
          { track_id: 't2', track: { ...trackPayload, id: 't2' } },
        ],
      },
    });
    expect(snapshot.remainder?.total).toBe(2);
    expect(snapshot.remainder?.offset).toBe(0);
    expect(snapshot.remainder?.limit).toBeNull();
    expect(snapshot.remainder?.items).toHaveLength(2);
  });

  it('drops an item without a resolvable track instead of inventing one', () => {
    const remainder = normalizePassRemainder({
      total: 1,
      items: [{ track_id: 'broken', track: { title: 'Нет id' } }],
    });
    expect(remainder.items).toEqual([]);
  });
});

describe('station runtime status normalizer', () => {
  it('reads audio reality, recovery flags and the queue snapshot', () => {
    const status = normalizeStationRuntimeStatus({
      state: 'on_air',
      label: 'В эфире',
      reason: 'playing',
      desired: 'playing',
      unit_active: true,
      mount_present: true,
      stats_available: true,
      has_current: true,
      current_duration: 238,
      source_has_tracks: true,
      future_count: 4,
      audio_reality: '0',
      recovery_pending: true,
      recovery_blocked: false,
      queue: { current: null, items: [], depth: 6 },
    });
    expect(status.audioReality).toBe(false);
    expect(status.recoveryPending).toBe(true);
    expect(status.recoveryBlocked).toBe(false);
    expect(status.currentDuration).toBe(238);
    expect(status.sourceHasTracks).toBe(true);
    expect(status.futureCount).toBe(4);
    expect(status.queue?.items).toEqual([]);
  });

  it('does not invent a verdict when the audio probe is unknown', () => {
    const status = normalizeStationRuntimeStatus({
      state: 'on_air',
      desired: 'playing',
      audio_reality: '',
    });
    expect(status.audioReality).toBeNull();
    expect(status.lastErrorId).toBeNull();
    expect(status.lastErrorCorrelationId).toBeNull();
  });

  it('reads error diagnostics from status fields and engine fallbacks', () => {
    const direct = normalizeStationRuntimeStatus({
      state: 'error',
      reason: 'engine_sync_failed',
      last_error: 'Очередь не передана движку',
      last_error_id: 'err_status_1',
      last_error_correlation_id: 'req_status_2',
    });
    expect(direct.lastErrorId).toBe('err_status_1');
    expect(direct.lastErrorCorrelationId).toBe('req_status_2');

    const fallback = normalizeStationRuntimeStatus({
      state: 'error',
      reason: 'engine_unavailable',
      engine_last_error: 'Движок недоступен',
      engine_last_error_id: 'err_engine_3',
      engine_last_error_correlation_id: 'req_engine_4',
    });
    expect(fallback.lastError).toBe('Движок недоступен');
    expect(fallback.lastErrorId).toBe('err_engine_3');
    expect(fallback.lastErrorCorrelationId).toBe('req_engine_4');
  });
});

describe('bulk add and ids', () => {
  it('normalizes the documented add result', () => {
    const result = normalizeAddTracksResult({
      added: 3,
      skipped: 1,
      unavailable: 2,
      playlist: {
        ...playlistDetailPayload.playlist,
        tracks: undefined,
        tracks_total: undefined,
        track_count: 4,
      },
    });
    expect(result.added).toBe(3);
    expect(result.skipped).toBe(1);
    expect(result.unavailable).toBe(2);
    expect(result.playlist.trackCount).toBe(4);
  });

  it('keeps revision and sync outcome for playlist track removal', () => {
    const result = normalizeRemoveTrackResult({
      removed: true,
      playlist: {
        ...playlistDetailPayload.playlist,
        tracks: undefined,
        tracks_total: undefined,
        track_count: 2,
      },
      application: 'error',
      engine_synced: false,
      state_revision: 17,
      applied_revision: 15,
      error: 'engine_sync_failed',
    });
    expect(result.removed).toBe(true);
    expect(result.playlist.trackCount).toBe(2);
    expect(result.application).toBe('error');
    expect(result.engineSynced).toBe(false);
    expect(result.stateRevision).toBe(17);
    expect(result.appliedRevision).toBe(15);
    expect(result.error).toBe('engine_sync_failed');
  });

  it('deduplicates ids and validates total', () => {
    expect(normalizeTrackIds({ ids: ['a', 'b', 'a'], total: 3 })).toEqual({
      ids: ['a', 'b'],
      total: 3,
    });
    expect(() => normalizeTrackIds({ ids: ['a'] })).toThrow(PayloadError);
  });
});

describe('links normalizer', () => {
  it('validates the complete configured list and builds only public routes for visitors', () => {
    const primary = { origin: 'https://one.example', primary: true };
    const reserve = { origin: 'https://two.example', primary: false };
    const groups = linksByOrigin(normalizeOrigins([reserve, primary]));
    expect(groups[0].links.map((link) => link.url)).toEqual([
      'https://one.example/radio.mp3', 'https://one.example/radio.m3u', 'https://one.example/radio.pls',
    ]);
    expect(groups[1].links.map((link) => link.url)).toEqual([
      'https://two.example/radio.mp3', 'https://two.example/radio.m3u', 'https://two.example/radio.pls', 'https://two.example/',
    ]);
    for (const invalid of ['http://two.example', 'https://user@two.example', 'https://two.example/a',
      'https://two.example:444', 'https://two.example?foo', 'https://two.example#x', 'https://127.0.0.1']) {
      expect(() => normalizeOrigins([primary, { ...reserve, origin: invalid }])).toThrow(PayloadError);
    }
    expect(() => normalizeOrigins([reserve])).toThrow(PayloadError);
    expect(() => normalizeOrigins([primary, reserve, reserve])).toThrow(PayloadError);
    expect(() => normalizeOrigins([primary, { ...reserve, primary: true }])).toThrow(PayloadError);
  });
  const linksPayload = {
    links: [
      {
        key: 'mp3',
        label: 'Прямой MP3',
        url: 'https://radio.example/radio.mp3',
        description: 'Прямая ссылка на аудиопоток',
        primary: true,
      },
      {
        key: 'metadata',
        label: 'Метаданные эфира',
        url: 'https://radio.example/api/public/now-playing',
        description: 'JSON с текущим треком',
      },
    ],
  };

  it('renders exactly the server link list and keeps mp3 primary', () => {
    const links = normalizeLinks(linksPayload);
    expect(links.map((link) => link.key)).toEqual(['mp3', 'metadata']);
    expect(links[0]?.primary).toBe(true);
    expect(links.some((link) => link.key === 'world_radio')).toBe(false);
    expect(links[1]?.label).toBe('Метаданные эфира');
  });

  it('throws for the old keyed-object payload instead of inventing Minecraft links', () => {
    expect(() => normalizeLinks({ world_radio: 'https://radio.example/radio.mp3' })).toThrow(
      PayloadError,
    );
  });
});

describe('configured public origins', () => {
  const primary = {
    id: 'radio.example', label: 'radio.example', origin: 'https://radio.example', primary: true,
    status: 'online', checked_at: '2026-12-13T20:00:00Z',
    detail: {
      A: { status: 'online', addresses: ['192.0.2.8'] },
      AAAA: { status: 'offline', addresses: [] },
      observers: [
        { server: '1.1.1.1', A: { status: 'online', addresses: ['192.0.2.8'] },
          AAAA: { status: 'offline', addresses: [] } },
        { A: { status: 'offline', addresses: [] }, AAAA: { status: 'offline', addresses: [] } },
      ],
    },
  };
  const reserve = {
    id: 'reserve.example', label: 'reserve.example', origin: 'https://reserve.example', primary: false,
    status: 'unknown', checked_at: null,
  };

  it('preserves configured reserve order and only shows the observed DNS status', () => {
    const origins = normalizeOrigins([primary, reserve]);
    expect(origins.map(({ origin }) => origin)).toEqual([primary.origin, reserve.origin]);
    expect(origins[0]?.records[0]).toEqual({ name: 'A', status: 'online', addresses: ['192.0.2.8'] });
    expect(observerServer(origins[0]!.observers[0]!)).toBe('1.1.1.1');
    expect(observerServer(origins[0]!.observers[1]!)).toBeNull();
    expect(origins[1]?.checkedAt).toBeNull();
    expect(linksByOrigin(origins).map(({ links }) => links.map(({ url }) => url))).toEqual([
      ['https://radio.example/radio.mp3', 'https://radio.example/radio.m3u', 'https://radio.example/radio.pls'],
      ['https://reserve.example/radio.mp3', 'https://reserve.example/radio.m3u',
        'https://reserve.example/radio.pls', 'https://reserve.example/'],
    ]);
  });

  it('moves allowlisted public cover paths to the metadata origin, not arbitrary URLs', () => {
    const configured = normalizeOrigins([primary, reserve]);
    expect(remapPublicCoverUrl(
      'https://radio.example/api/public/cover/t1?v=2', primary.origin, configured, reserve.origin,
    )).toBe('https://reserve.example/api/public/cover/t1?v=2');
    expect(remapPublicCoverUrl(
      'https://external.example/private', primary.origin, configured, reserve.origin,
    )).toBe('https://external.example/private');
    expect(remapPublicCoverUrl(
      'https://radio.example/api/admin/settings', primary.origin, configured, reserve.origin,
    )).toBe('https://radio.example/api/admin/settings');
  });

  it.each([
    'http://radio.example',
    'https://radio.example/admin',
    'https://user:secret@radio.example',
    'https://192.0.2.8',
  ])('rejects an unconfigured or non-origin address: %s', (origin) => {
    expect(() => normalizeOrigins([{ ...reserve, origin, primary: true }])).toThrow(PayloadError);
  });

  it('keeps certificate and broadcast observations separate from availability', () => {
    const origins = normalizeOrigins([{
      ...primary,
      status: 'online',
      detail: {
        ...primary.detail,
        https: {
          http_status: 200,
          page_status: 503,
          certificate_status: 'expiring',
          certificate_expires_at: '2027-01-05T00:00:00.000Z',
        },
        broadcast: {
          state: 'degraded', desired: 'playing', status: 'on_air', stream_ok: false,
        },
      },
    }, reserve]);
    expect(origins[0]?.status).toBe('online');
    expect(origins[0]?.httpsStatusCode).toBe(200);
    expect(origins[0]?.pageStatusCode).toBe(503);
    expect(origins[0]?.certificateStatus).toBe('expiring');
    expect(origins[0]?.certificateExpiresAt).toBe('2027-01-05T00:00:00.000Z');
    expect(origins[0]?.broadcast).toEqual({
      state: 'degraded', desired: 'playing', status: 'on_air', streamOk: false,
    });
    expect(origins[1]?.broadcast).toBeNull();
  });

  it('normalizes separate DNS, HTTPS, page, API and broadcast states', () => {
    const origins = normalizeOrigins([{
      ...primary,
      status: 'api_error',
      detail: {
        ...primary.detail,
        dns: { status: 'ok', mismatch: false, expected_ipv4: '192.0.2.8' },
        https: {
          http_status: 500,
          page_status: 200,
          connection_status: 'ok',
          certificate_status: 'valid',
          certificate_expires_at: '2027-01-05T00:00:00.000Z',
          error: null,
        },
        page: { status: 'ok', http_status: 200 },
        api: { status: 'http_error', http_status: 500 },
        broadcast: {
          state: 'degraded', desired: null, status: null, stream_ok: null,
          stations_total: 2, on_air: 1, stopped: 0, unavailable: 1, unknown: 0,
        },
      },
    }, reserve]);
    expect(origins[0]?.status).toBe('api_error');
    expect(origins[0]?.dnsStatus).toBe('ok');
    expect(origins[0]?.dnsExpectedIpv4).toBe('192.0.2.8');
    expect(origins[0]?.connectionStatus).toBe('ok');
    expect(origins[0]?.httpsError).toBeNull();
    expect(origins[0]?.pageState).toBe('ok');
    expect(origins[0]?.apiState).toBe('http_error');
    expect(origins[0]?.httpsStatusCode).toBe(500);
    expect(origins[0]?.pageStatusCode).toBe(200);
    expect(origins[0]?.broadcast).toEqual({
      state: 'degraded', desired: null, status: null, streamOk: null,
      stationsTotal: 2, onAir: 1, stopped: 0, unavailable: 1, unknown: 0,
    });

    const certFailure = normalizeOrigins([{
      ...primary,
      status: 'https_error',
      detail: {
        ...primary.detail,
        dns: { status: 'ok', mismatch: false, expected_ipv4: '192.0.2.8' },
        https: {
          http_status: null,
          page_status: null,
          connection_status: 'error',
          certificate_status: 'invalid',
          certificate_expires_at: null,
          error: 'certificate_invalid',
        },
        page: { status: 'unavailable', http_status: null },
        api: { status: 'unavailable', http_status: null },
        broadcast: {
          state: 'unknown', desired: null, status: null, stream_ok: null,
          stations_total: 0, on_air: 0, stopped: 0, unavailable: 0, unknown: 0,
        },
      },
    }, reserve]);
    expect(certFailure[0]?.status).toBe('https_error');
    expect(certFailure[0]?.httpsError).toBe('certificate_invalid');
    expect(certFailure[0]?.certificateStatus).toBe('invalid');
    expect(certFailure[0]?.connectionStatus).toBe('error');
    expect(certFailure[0]?.pageState).toBe('unavailable');
    expect(certFailure[0]?.apiState).toBe('unavailable');
    expect(certFailure[0]?.dnsChecked).toBe(true);
    expect(certFailure[0]?.pageChecked).toBe(true);
    expect(certFailure[0]?.apiChecked).toBe(true);
    expect(certFailure[0]?.connectionChecked).toBe(true);
    expect(certFailure[0]?.certificateChecked).toBe(true);
  });

  it('keeps legacy snapshots displayable but never primary-eligible without structured probes', () => {
    const legacy = normalizeOrigins([{
      ...primary,
      status: 'online',
      detail: {
        A: { status: 'online', addresses: ['192.0.2.8'] },
        AAAA: { status: 'offline', addresses: [] },
        https: {
          http_status: 200,
          page_status: 200,
          certificate_status: 'valid',
          certificate_expires_at: '2027-01-05T00:00:00.000Z',
        },
      },
    }, reserve])[0]!;
    expect(legacy.status).toBe('online');
    expect(legacy.certificateStatus).toBe('valid');
    expect(legacy.dnsChecked).toBe(false);
    expect(legacy.pageChecked).toBe(false);
    expect(legacy.apiChecked).toBe(false);
    expect(legacy.connectionChecked).toBe(false);
    expect(legacy.httpsStatusChecked).toBe(true);
    expect(legacy.certificateChecked).toBe(true);
    expect(primaryEligible(legacy, false)).toBe(false);

    const fresh = new Date().toISOString();
    const healthy = normalizeOrigins([{
      ...primary,
      checked_at: fresh,
      status: 'online',
      detail: {
        ...primary.detail,
        dns: { status: 'ok', mismatch: false, expected_ipv4: '192.0.2.8' },
        https: {
          http_status: 200,
          page_status: 200,
          connection_status: 'ok',
          certificate_status: 'valid',
          certificate_expires_at: '2027-01-05T00:00:00.000Z',
          error: null,
        },
        page: { status: 'ok', http_status: 200 },
        api: { status: 'ok', http_status: 200 },
      },
    }, reserve])[0]!;
    expect(healthy.dnsChecked).toBe(true);
    expect(healthy.pageChecked).toBe(true);
    expect(healthy.apiChecked).toBe(true);
    expect(healthy.connectionChecked).toBe(true);
    expect(healthy.httpsStatusChecked).toBe(true);
    expect(healthy.certificateChecked).toBe(true);
    expect(primaryEligible(healthy, false)).toBe(true);

    const mismatchedHttpsCode = normalizeOrigins([{
      ...primary,
      checked_at: fresh,
      status: 'online',
      detail: {
        ...primary.detail,
        dns: { status: 'ok', mismatch: false, expected_ipv4: '192.0.2.8' },
        https: {
          http_status: 500,
          page_status: 200,
          connection_status: 'ok',
          certificate_status: 'valid',
          certificate_expires_at: '2027-01-05T00:00:00.000Z',
          error: null,
        },
        page: { status: 'ok', http_status: 200 },
        api: { status: 'ok', http_status: 200 },
      },
    }, reserve])[0]!;
    expect(mismatchedHttpsCode.httpsStatusChecked).toBe(false);
    expect(primaryEligible(mismatchedHttpsCode, false)).toBe(false);

    const partial = normalizeOrigins([{
      ...primary,
      checked_at: fresh,
      status: 'online',
      detail: {
        ...primary.detail,
        dns: { status: 'ok', mismatch: false, expected_ipv4: '192.0.2.8' },
        https: {
          http_status: 200,
          page_status: 200,
          connection_status: 'unknown',
          certificate_status: 'valid',
          certificate_expires_at: '2027-01-05T00:00:00.000Z',
          error: null,
        },
        page: { status: 'ok', http_status: 200 },
        api: { status: 'ok' },
      },
    }, reserve])[0]!;
    expect(partial.apiChecked).toBe(false);
    expect(partial.connectionStatus).toBe('unknown');
    expect(primaryEligible(partial, false)).toBe(false);

    const missingTlsError = normalizeOrigins([{
      ...primary,
      checked_at: fresh,
      status: 'online',
      detail: {
        ...primary.detail,
        dns: { status: 'ok', mismatch: false, expected_ipv4: '192.0.2.8' },
        https: {
          http_status: 200,
          page_status: 200,
          connection_status: 'ok',
          certificate_status: 'valid',
          certificate_expires_at: '2027-01-05T00:00:00.000Z',
        },
        page: { status: 'ok', http_status: 200 },
        api: { status: 'ok', http_status: 200 },
      },
    }, reserve])[0]!;
    expect(missingTlsError.connectionChecked).toBe(false);
    expect(primaryEligible(missingTlsError, false)).toBe(false);

    const corruptDns = normalizeOrigins([{
      ...primary,
      checked_at: fresh,
      status: 'online',
      detail: {
        ...primary.detail,
        dns: { status: 'ok' },
        https: {
          http_status: 200,
          page_status: 200,
          connection_status: 'ok',
          certificate_status: 'valid',
          certificate_expires_at: '2027-01-05T00:00:00.000Z',
          error: null,
        },
        page: { status: 'ok', http_status: 200 },
        api: { status: 'ok', http_status: 200 },
      },
    }, reserve])[0]!;
    expect(corruptDns.dnsChecked).toBe(false);
    expect(corruptDns.dnsExpectedIpv4).toBeNull();
    expect(primaryEligible(corruptDns, false)).toBe(false);

    const mismatchedDns = normalizeOrigins([{
      ...primary,
      checked_at: fresh,
      status: 'online',
      detail: {
        ...primary.detail,
        dns: { status: 'ok', mismatch: true, expected_ipv4: '192.0.2.8' },
        https: {
          http_status: 200,
          page_status: 200,
          connection_status: 'ok',
          certificate_status: 'valid',
          certificate_expires_at: '2027-01-05T00:00:00.000Z',
          error: null,
        },
        page: { status: 'ok', http_status: 200 },
        api: { status: 'ok', http_status: 200 },
      },
    }, reserve])[0]!;
    expect(mismatchedDns.dnsStatus).toBe('mismatch');
    expect(primaryEligible(mismatchedDns, false)).toBe(false);
  });

  it('accepts the optional DNSHE registration state and error code safely', () => {
    const status = normalizeAdminOriginsStatus({
      config_only: true,
      origins: [primary],
      registration: {
        domain: 'radio.example',
        expires_at: '2027-12-14T00:00:00.000Z',
        never_expires: false,
        auto_renew: true,
        checked_at: '2026-12-14T10:00:00.000Z',
        last_success_at: '2026-12-14T10:00:00.000Z',
        error: null,
        error_code: null,
        state: 'automatic',
        warning: null,
        charge_unconfirmed: false,
      },
    });
    expect(status.registration?.state).toBe('automatic');
    expect(status.registration?.errorCode).toBeNull();
    expect(status.registration?.chargeUnconfirmed).toBe(false);

    const unknown = normalizeAdminOriginsStatus({
      config_only: true,
      origins: [primary],
      registration: {
        domain: 'radio.example',
        error_code: 'window',
        state: 'not-a-real-state',
        pending: 'yes',
      },
    });
    expect(unknown.registration?.errorCode).toBe('window');
    expect(unknown.registration?.state).toBeNull();
    expect(unknown.registration?.pending).toBe(false);
  });
});

describe('shared station status mapping', () => {
  it('is green only for a real on_air state', () => {
    expect(describeStationStatus('on_air', 'playing').tone).toBe('live');
    expect(describeStationStatus('no_music', 'library_empty').tone).toBe('idle');
    expect(describeStationStatus('error', 'engine_unavailable').tone).toBe('error');
    expect(describeStationStatus('off', 'stopped_by_owner').tone).toBe('idle');
  });

  it('uses different messages for empty library, empty playlist and exhausted playlist', () => {
    const library = describeStationStatus('no_music', 'library_empty');
    const empty = describeStationStatus('no_music', 'playlist_empty');
    const exhausted = describeStationStatus('no_music', 'playlist_exhausted');
    expect(new Set([library.label, empty.label, exhausted.label]).size).toBe(3);
    expect(library.detail).toContain('медиатеке');
    expect(empty.detail).toContain('плейлист');
    expect(exhausted.detail).toContain('повтор');
  });

  it('never reports healthy air for stalled playback', () => {
    const stalled = describeStationStatus('error', 'playback_stalled');
    expect(stalled.isLive).toBe(false);
    expect(stalled.tone).toBe('error');
    expect(stalled.label).toContain('остановился');
  });
});

describe('selection helpers', () => {
  it('keeps selections from other searches while toggling the current scope', () => {
    const first = new Set(['other-query-id']);
    const scope = ['a', 'b'];
    expect(scopeSelectionState(first, scope)).toBe('none');
    const all = toggleScopeSelection(first, scope);
    expect(scopeSelectionState(all, scope)).toBe('all');
    expect(all.has('other-query-id')).toBe(true);
    const cleared = toggleScopeSelection(all, scope);
    expect(scopeSelectionState(cleared, scope)).toBe('none');
    expect(cleared.has('other-query-id')).toBe(true);
  });
});

describe('settings normalizer', () => {
  it('maps the system playlist id to the explicit automatic option', () => {
    const settings = normalizeSettings({
      settings: { default_playlist_id: 'library', bitrate: '128' },
    });
    expect(settings.defaultPlaylistId).toBe('');
  });
});
