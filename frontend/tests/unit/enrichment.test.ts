import { describe, expect, it } from 'vitest';
import {
  defaultCoverSelection,
  defaultTagSelection,
  editorEnrichmentActionLabel,
  enrichmentActionsLabel,
  enrichmentProviderNotice,
  normalizeEnrichmentProposal,
  normalizeEnrichmentStatus,
  normalizePlatformEnrichment,
  normalizeStationEnrichment,
  normalizeProposalSummary,
  platformInheritanceStatusLabel,
  reasonLabels,
  safeExternalUrl,
  stationKeyStatusLabel,
} from '../../src/lib/enrichment';
import type { EnrichmentCandidate, Track } from '../../src/lib/types';

const baseTrack: Track = {
  id: 't1',
  title: 'Ночной трамвай',
  artist: 'Vanilla Dream',
  album: 'Ночные волны',
  genre: 'Ambient',
  year: 2026,
  duration: 180,
  bitrate: 320,
  size: 8000000,
  ext: 'mp3',
  coverUrl: '/api/public/cover/t1',
  coverKind: 'file',
  isDuplicate: false,
  duplicateKind: null,
  duplicateOf: null,
  canRevertCover: false,
  originalCoverUrl: null,
  sourceFilename: 'track.mp3',
  createdAt: null,
  playlistsCount: null,
};

const candidate: EnrichmentCandidate = {
  id: 'ec1',
  tags: { title: 'Ночной трамвай (Slowed)', artist: 'Vanilla Dream', album: 'Deluxe', year: 2024, genre: 'Ambient' },
  duration: 192,
  versionLabel: 'Slowed',
  releaseTitle: 'Deluxe',
  releaseYear: 2024,
  cover: { previewUrl: '/api/admin/tracks/t1/enrichment/candidates/ec1/cover', available: true, kind: 'release' },
  changes: {
    title: { from: 'Ночной трамвай', to: 'Ночной трамвай (Slowed)', missing: false, kind: 'replace' },
    album: { from: 'Ночные волны', to: 'Deluxe', missing: false, kind: 'replace' },
  },
  conflicts: ['version_mismatch'],
  conflictFields: ['title'],
  reasons: ['Отличается версия трека'],
};

describe('enrichment proposal normalization', () => {
  it('normalizes the backend proposal/candidate shape and maps reason codes', () => {
    const proposal = normalizeEnrichmentProposal(
      {
        id: 'ep1',
        track_id: 't1',
        reasons: ['version_mismatch', 'Несколько изданий', 'technical_code'],
        source_label: 'MusicBrainz · Cover Art Archive',
        release_url: 'https://musicbrainz.org/release/abc',
        actions: ['tags', 'cover'],
        candidates: [
          {
            id: 'ec1',
            tags: { title: 'Новый', artist: 'Артист', album: null, year: 2024, genre: 'Ambient' },
            duration: 192,
            version_label: 'Slowed',
            release_title: 'Deluxe',
            release_year: 2024,
            cover: {
              preview_url: '/api/admin/tracks/t1/enrichment/candidates/ec1/cover',
              available: true,
              kind: 'release',
            },
            changes: {
              title: { from: 'Ночной трамвай', to: 'Новый', missing: false, kind: 'replace' },
              year: { from: null, to: 2024, missing: true, kind: 'missing' },
            },
            conflicts: ['version_mismatch'],
            reasons: ['Отличается версия трека'],
          },
        ],
        conflict_fields: ['title'],
        version: 'v1',
        expected_version: 'v1',
      },
      't1',
    );
    expect(proposal?.reasons).toEqual(['Отличается версия трека', 'Несколько изданий']);
    expect(proposal?.actions).toEqual(['tags', 'cover']);
    expect(proposal?.candidates[0].versionLabel).toBe('Slowed');
    expect(proposal?.candidates[0].cover?.available).toBe(true);
    expect(proposal?.candidates[0].changes.year?.missing).toBe(true);
    expect(proposal?.expectedVersion).toBe('v1');
    expect(reasonLabels(rawReasons())).toEqual(['Отличается длительность']);
  });

  it('drops malformed/empty proposals and normalizes list summaries', () => {
    expect(normalizeEnrichmentProposal({ id: 'ep1', candidates: [] })).toBeNull();
    expect(normalizeProposalSummary({ id: 'ep1', actions: ['cover', 'unknown'] })).toEqual({
      id: 'ep1',
      actions: ['cover'],
    });
    expect(normalizeProposalSummary({ id: 'ep1', actions: [] })).toBeNull();
  });

  it('only allows safe external release links', () => {
    expect(safeExternalUrl('https://musicbrainz.org/release/abc')).toBe(
      'https://musicbrainz.org/release/abc',
    );
    expect(safeExternalUrl('javascript:alert(1)')).toBeNull();
    expect(safeExternalUrl('https://user:pass@example.com/x')).toBeNull();
    expect(safeExternalUrl('')).toBeNull();
  });
});

function rawReasons(): unknown {
  return ['duration_mismatch'];
}

describe('enrichment selection defaults', () => {
  it('does not precheck replacements or conflicts, but prechecks safe missing fields', () => {
    expect(defaultTagSelection(baseTrack, candidate)).toEqual([]);
    expect(defaultCoverSelection(baseTrack, candidate)).toBe(false);

    const missingTrack: Track = { ...baseTrack, artist: null, album: null, coverUrl: null, coverKind: 'none' };
    const missingCandidate: EnrichmentCandidate = {
      ...candidate,
      changes: {
        title: { from: 'Ночной трамвай', to: 'Другое', missing: false, kind: 'replace' },
        artist: { from: null, to: 'Полночь', missing: true, kind: 'missing' },
        album: { from: null, to: 'Кухня', missing: true, kind: 'missing' },
      },
      conflicts: [],
      conflictFields: [],
      cover: { previewUrl: '/cover', available: true, kind: 'release' },
    };
    expect(defaultTagSelection(missingTrack, missingCandidate)).toEqual(['artist', 'album']);
    expect(defaultCoverSelection(missingTrack, missingCandidate)).toBe(true);
  });

  it('formats action labels and editor action variants', () => {
    expect(enrichmentActionsLabel(['tags', 'cover'])).toBe('Найдены варианты тегов и обложки');
    expect(enrichmentActionsLabel(['cover'])).toBe('Найдены варианты обложки');
    expect(enrichmentActionsLabel(['tags'])).toBe('Найдены варианты тегов');
    expect(editorEnrichmentActionLabel(['artist', 'cover'], false)).toBe(
      'Найти теги и обложку',
    );
    expect(editorEnrichmentActionLabel(['cover'], false)).toBe('Найти обложку');
    expect(editorEnrichmentActionLabel(['title'], false)).toBe('Найти теги');
    expect(editorEnrichmentActionLabel(['artist'], true)).toBe('Посмотреть варианты');
  });
});

describe('enrichment settings normalization and honest statuses', () => {
  it('normalizes station settings and distinguishes own/inherited/disabled/no-key honestly', () => {
    const station = normalizeStationEnrichment({
      station_auto_enabled: true,
      station_audio_enabled: false,
      station_inherit_key: true,
      own_key_configured: false,
      key_source: 'inherited',
      key_status: 'inherited',
      global_auto_enabled: true,
      global_audio_enabled: true,
      inherit_global: true,
      inheritance_confirmed: true,
      inheritance_status: 'available',
      inheritance_effective: true,
      global_user_key_configured: true,
      app_key_configured: true,
      auto_enabled: true,
      audio_recognition_enabled: false,
      audio_available: false,
      config_epoch: '1:0',
    });
    expect(station?.keyStatus).toBe('inherited');
    expect(station?.inheritanceKeyAvailable).toBe(true);
    expect(station?.acoustidStatus).toBe('inherited');
    expect(stationKeyStatusLabel(station!)).toEqual({
      label: 'Общий ключ подключён',
      tone: 'is-live',
      reason: null,
    });
    expect(
      stationKeyStatusLabel({
        ...station!,
        ownKeyConfigured: true,
        keyStatus: 'own',
        keySource: 'own',
      }),
    ).toEqual({ label: 'Свой ключ подключён', tone: 'is-live', reason: null });
    expect(
      stationKeyStatusLabel({
        ...station!,
        inheritUserKey: false,
        inheritanceEffective: false,
      }),
    ).toEqual({
      label: 'Не подключён',
      tone: 'is-idle',
      reason: 'Наследование общего ключа выключено',
    });
    expect(
      stationKeyStatusLabel({
        ...station!,
        inheritanceStatus: 'no_key',
        inheritanceKeyAvailable: false,
        inheritanceEffective: false,
        globalUserKeyConfigured: false,
      }),
    ).toEqual({
      label: 'Не подключён',
      tone: 'is-idle',
      reason: 'Общий ключ не настроен платформой',
    });
    expect(
      stationKeyStatusLabel({
        ...station!,
        inheritGlobal: false,
        inheritanceStatus: 'disabled',
        inheritanceKeyAvailable: false,
        inheritanceEffective: false,
      }),
    ).toEqual({
      label: 'Не подключён',
      tone: 'is-idle',
      reason: 'Наследование общего ключа отключено платформой',
    });
    expect(
      stationKeyStatusLabel({
        ...station!,
        globalAutoEnabled: false,
        inheritanceEffective: false,
      }),
    ).toEqual({
      label: 'Не подключён',
      tone: 'is-idle',
      reason: 'Автоматический поиск отключён платформой',
    });
  });

  it('normalizes platform state and honest inheritance statuses without confirmation flag', () => {
    const platform = normalizePlatformEnrichment({
      config: {
        auto_enabled: false,
        audio_recognition_enabled: true,
        inherit_user_key: true,
        inherit_user_key_effective: false,
        inheritance_key_available: true,
        inheritance_status: 'available',
        acoustid_status: 'inherited',
        app_key_configured: true,
        global_user_key_configured: true,
        audio_available: false,
        config_epoch: '4',
      },
    });
    expect(platform.autoEnabled).toBe(false);
    expect(platform.configEpoch).toBe('4');
    expect(platform.audioAvailable).toBe(false);
    expect(platform.inheritanceKeyAvailable).toBe(true);
    expect(platform.acoustidStatus).toBe('inherited');
    expect(platformInheritanceStatusLabel(platform)).toEqual({
      label: 'Не подключён',
      tone: 'is-idle',
      reason: 'Автоматический поиск отключён',
    });
    const available = normalizePlatformEnrichment({
      auto_enabled: true,
      audio_recognition_enabled: true,
      inherit_user_key: true,
      inherit_user_key_effective: true,
      inheritance_key_available: true,
      inheritance_status: 'available',
      acoustid_status: 'inherited',
      app_key_configured: true,
      global_user_key_configured: true,
      audio_available: true,
      config_epoch: '5',
    });
    expect(platformInheritanceStatusLabel(available)).toEqual({
      label: 'Общий ключ подключён',
      tone: 'is-live',
      reason: null,
    });
    expect(
      platformInheritanceStatusLabel({
        ...available,
        inheritUserKey: false,
        inheritUserKeyEffective: false,
        inheritanceStatus: 'disabled',
      }),
    ).toEqual({
      label: 'Не подключён',
      tone: 'is-idle',
      reason: 'Наследование общего ключа выключено',
    });
    expect(
      platformInheritanceStatusLabel({
        ...available,
        globalUserKeyConfigured: false,
        inheritanceKeyAvailable: false,
        inheritUserKeyEffective: false,
        inheritanceStatus: 'no_key',
      }),
    ).toEqual({
      label: 'Не подключён',
      tone: 'is-idle',
      reason: 'Общий ключ не настроен',
    });
  });

  it('normalizes legacy payloads without confirmation flags or unconfirmed statuses', () => {
    const legacy = normalizeStationEnrichment({
      station_inherit_key: true,
      inherit_global: true,
      global_user_key_configured: true,
      app_key_configured: true,
    });
    expect(legacy?.inheritanceStatus).toBe('available');
    expect(legacy?.inheritanceKeyAvailable).toBe(true);
    expect(JSON.stringify(legacy)).not.toContain('unconfirmed');
    expect(JSON.stringify(legacy)).not.toContain('inheritanceConfirmed');
  });
});

describe('enrichment provider diagnostics', () => {
  it('maps AcoustID provider states to brief Russian notices without technical codes', () => {
    const status = normalizeEnrichmentStatus({
      providers: {
        acoustid: {
          provider: 'acoustid',
          state: 'rate_limited',
          code: 'provider_rate_limited',
          category: 'transient',
        },
      },
      audio_available: false,
    });
    expect(status.providers.acoustid.state).toBe('rate_limited');
    expect(enrichmentProviderNotice(status.providers.acoustid)).toEqual({
      label: 'AcoustID временно ограничивает частоту запросов',
      tone: 'is-warning',
    });
    expect(
      enrichmentProviderNotice(
        normalizeEnrichmentStatus({
          providers: { acoustid: { state: 'temporarily_unavailable', code: 'provider_rate_limited' } },
        }).providers.acoustid,
      ),
    ).toEqual({ label: 'AcoustID временно недоступен', tone: 'is-warning' });
    expect(
      enrichmentProviderNotice(
        normalizeEnrichmentStatus({
          providers: { acoustid: { state: 'key_rejected', code: 'invalid_key', category: 'auth' } },
        }).providers.acoustid,
      ),
    ).toEqual({ label: 'AcoustID отклонил ключ', tone: 'is-error' });
    expect(
      enrichmentProviderNotice(
        normalizeEnrichmentStatus({
          providers: { acoustid: { state: 'ok' } },
        }).providers.acoustid,
      ),
    ).toBeNull();
  });
});
