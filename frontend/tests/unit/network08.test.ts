import { describe, expect, it } from 'vitest';
import {
  canonicalPublicPaths,
  normalizeAdminAccounts,
  normalizeBackupPolicy,
  normalizeBackupsPayload,
  normalizeInvitation,
  normalizeLogoChoice,
  normalizePlatformAdmins,
  normalizePlatformDefaults,
  normalizePlatformResources,
  normalizePublicStationList,
  normalizeStationConfig,
  normalizeStationDeletePreview,
  normalizeStationList,
  linksByOrigin,
  normalizeOrigins,
} from '../../src/lib/api';
import { suggestSlug, validateSlug } from '../../src/lib/slugs';
import {
  DEFAULT_STATION_COLOR,
  DEFAULT_STATION_ICON,
  STATION_LOGO_COLORS,
  STATION_LOGO_ICON_NAMES,
  resolveStationLogo,
} from '../../src/components/StationLogo';

describe('StationLogo allowlist', () => {
  it('keeps a local 40–60 icon allowlist and palette', () => {
    expect(STATION_LOGO_ICON_NAMES.length).toBeGreaterThanOrEqual(40);
    expect(STATION_LOGO_ICON_NAMES.length).toBeLessThanOrEqual(60);
    expect(new Set(STATION_LOGO_ICON_NAMES).size).toBe(STATION_LOGO_ICON_NAMES.length);
    expect(STATION_LOGO_COLORS.length).toBe(10);
    for (const color of STATION_LOGO_COLORS) expect(color).toMatch(/^#[0-9A-F]{6}$/);
  });

  it('renders an unknown stored icon/color safely without a URL or SVG injection', () => {
    const resolved = resolveStationLogo('<img src=x>', 'url(evil)');
    expect(resolved.iconName).toBe(DEFAULT_STATION_ICON);
    expect(resolved.color).toBe(DEFAULT_STATION_COLOR);
    expect(resolveStationLogo('Orbit', '#8ED6E8')).toMatchObject({ iconName: 'Orbit', color: '#8ED6E8' });
  });
});

describe('station slugs', () => {
  it('suggests latin slugs, avoids reserved names and collisions', () => {
    expect(suggestSlug('Северный маяк')).toBe('severnyy-mayak');
    expect(suggestSlug('admin')).toContain('radio');
    expect(suggestSlug('Ночной эфир', ['nochnoy-efir'])).toBe('nochnoy-efir-2');
  });

  it('validates syntax and reserved service segments', () => {
    expect(validateSlug('radio-1')).toBeNull();
    expect(validateSlug('Radio')).not.toBeNull();
    expect(validateSlug('-bad')).not.toBeNull();
    expect(validateSlug('api')).not.toBeNull();
    expect(validateSlug('')).not.toBeNull();
  });
});

describe('2.0 station payloads', () => {
  it('keeps public catalog order and removes hidden stations', () => {
    const list = normalizePublicStationList({
      stations: [
        { id: 'a', slug: 'first', name: 'Первое', visible: true, icon: 'Orbit', color: '#B9A5E8' },
        { id: 'b', slug: 'hidden', name: 'Скрытое', visible: false },
        { id: 'c', slug: 'second', name: 'Второе', visible: true },
      ],
    });
    expect(list.map((station) => station.slug)).toEqual(['first', 'second']);
    expect(normalizeStationList({ items: [{ slug: 'tail', name: 'Tail', visible: false }] })[0]?.visible)
      .toBe(false);
  });

  it('builds canonical station-scoped link paths on both origins', () => {
    expect(canonicalPublicPaths('my-radio')).toEqual({
      mp3: '/my-radio/radio.mp3',
      m3u: '/my-radio/radio.m3u',
      pls: '/my-radio/radio.pls',
      player: '/my-radio/',
      metadata: '/api/public/stations/my-radio/now-playing',
      admin: '/admin/',
    });
    const origins = normalizeOrigins([
      {
        id: 'primary.example', label: 'primary.example', origin: 'https://primary.example',
        primary: true, status: 'online', checked_at: '2026-12-14T10:00:00Z',
      },
      {
        id: 'reserve.example', label: 'reserve.example', origin: 'https://reserve.example',
        primary: false, status: 'unknown', checked_at: null,
      },
    ]);
    const groups = linksByOrigin(origins, undefined, 'my-radio');
    expect(groups[0]?.links.map((link) => link.url)).toEqual([
      'https://primary.example/my-radio/radio.mp3',
      'https://primary.example/my-radio/radio.m3u',
      'https://primary.example/my-radio/radio.pls',
    ]);
    expect(groups[1]?.links.at(-1)?.url).toBe('https://reserve.example/my-radio/');
  });

  it('accepts the isolated local HTTP origin used by a dev stand', () => {
    const origins = normalizeOrigins([
      {
        id: '127.0.0.1:8100', label: '127.0.0.1:8100', origin: 'http://127.0.0.1:8100',
        primary: true, status: 'unknown', checked_at: null,
      },
    ]);
    expect(origins[0]?.origin).toBe('http://127.0.0.1:8100');
  });

  it('reads effective inherited settings separately from local overrides', () => {
    const config = normalizeStationConfig({
      slug: 'first',
      name: 'Первое',
      description: 'Описание',
      genre: 'Ambient',
      icon: 'Orbit',
      color: '#B9A5E8',
      visible: false,
      revision: 7,
      bitrate_override: 192,
      timezone_override: null,
      transition_override: 'immediate',
      effective: { bitrate: 192, timezone: 'Europe/Moscow', transition: 'immediate' },
      defaults: { bitrate: 128, timezone: 'Europe/Moscow', transition: 'after_track' },
      anu: {
        mode: 'own',
        own_configured: true,
        effective_configured: true,
        state: 'connected',
        last_check_at: '2026-12-14T09:00:00Z',
        last_used_source: 'lfdr',
        last_source: 'local',
      },
    }, 'first');
    expect(config.overrides).toEqual({ bitrate: 192, timezone: null, transition: 'immediate' });
    expect(config.effective).toEqual({ bitrate: 192, timezone: 'Europe/Moscow', transition: 'immediate' });
    expect(config.defaults?.bitrate).toBe(128);
    expect(config.anu).toMatchObject({ mode: 'own', ownConfigured: true, lastUsedSource: 'lfdr', state: 'connected' });
    expect(config.visible).toBe(false);
  });

  it('reads station last shuffle source only from per-station anu/effective.anu fields', () => {
    const base = {
      slug: 'first',
      name: 'Первое',
      revision: 2,
      anu: {
        mode: 'inherit',
        own_configured: false,
        effective_configured: true,
        state: 'connected',
      },
    };
    // Общий gateway/logo источник вне per-station anu не подменяет отсутствующий shuffle source.
    expect(normalizeStationConfig({
      ...base,
      last_used_source: 'local',
      last_source: 'local',
      last_used: { source: 'local', at: '2026-12-14T09:00:00Z' },
      effective: {
        bitrate: 128,
        timezone: 'UTC',
        transition: 'after_track',
        last_used_source: 'local',
        last_source: 'local',
        last_used: { source: 'local', at: '2026-12-14T09:00:00Z' },
      },
    }, 'first').anu.lastUsedSource).toBeNull();
    // Backend отдаёт per-station shuffle в effective.anu (last_used_source/last_source).
    expect(normalizeStationConfig({
      ...base,
      effective: {
        bitrate: 128,
        timezone: 'UTC',
        transition: 'after_track',
        anu: { last_used_source: 'anu', last_used_at: '2026-12-14T09:10:00Z' },
      },
    }, 'first')).toMatchObject({
      anu: { lastUsedSource: 'anu', lastUsedAt: '2026-12-14T09:10:00Z' },
    });
    expect(normalizeStationConfig({
      ...base,
      anu: { ...base.anu, last_source: 'lfdr' },
    }, 'first').anu.lastUsedSource).toBe('lfdr');
    expect(normalizeStationConfig({
      ...base,
      effective: { bitrate: 128, timezone: 'UTC', transition: 'after_track', anu: { last_used_source: 'anu' } },
      anu: { ...base.anu, last_used_source: 'local' },
    }, 'first').anu.lastUsedSource).toBe('anu');
    expect(normalizeStationConfig({
      ...base,
      anu: { ...base.anu, last_used: { source: 'local', at: '2026-12-14T09:20:00Z' } },
    }, 'first').anu.lastUsedSource).toBe('local');
  });

  it('normalizes logo, delete preview and auth account datasets liberally', () => {
    expect(normalizeLogoChoice({ logo: { icon: 'Waves', color: '#8ED6E8' } })).toEqual({
      icon: 'Waves',
      color: '#8ED6E8',
    });
    expect(normalizeStationDeletePreview({
      station: { name: 'Первое', slug: 'first' },
      storage: { music_bytes: 100, cover_bytes: 20, db_bytes: 5, tracks: 3 },
      active_air: false,
      download_links: [{ label: 'Медиатека', url: '/download.zip' }],
    })).toMatchObject({
      name: 'Первое',
      bytes: 125,
      tracks: 3,
      activeAir: false,
      downloadAvailable: true,
    });
    expect(normalizeAdminAccounts({ accounts: [{
      id: 'a1', username: 'admin', role: 'admin', can_create: true,
      stations: [{ id: 's1', slug: 'first', name: 'Первое' }], revision: 4,
    }] })[0]).toMatchObject({ id: 'a1', canCreate: true, role: 'admin', revision: 4 });
  });

  it('splits active and blocked platform accounts and preserves block metadata', () => {
    const payload = normalizePlatformAdmins({
      admins: [
        { id: 'owner', username: 'owner', role: 'owner', can_create: true, status: 'active', active: true, blocked: false, is_last_owner: true, revision: 2 },
        { id: 'a1', username: 'alice', role: 'admin', can_create: true, status: 'active', revision: 3 },
      ],
      blocked_admins: [
        { id: 'a2', username: 'bob', role: 'admin', can_create: true, status: 'blocked', blocked: true, blocked_at: '2026-12-14T10:00:00Z', station_ids: ['s1'], revision: 4 },
      ],
      owner_count: 1,
      active_count: 2,
      blocked_count: 1,
    });
    expect(payload.admins.map((account) => account.id)).toEqual(['owner', 'a1']);
    expect(payload.admins[0]).toMatchObject({ isLastOwner: true, blocked: false, status: 'active' });
    expect(payload.blockedAdmins).toHaveLength(1);
    expect(payload.blockedAdmins[0]).toMatchObject({
      id: 'a2',
      username: 'bob',
      blocked: true,
      active: false,
      status: 'blocked',
      blockedAt: '2026-12-14T10:00:00Z',
      isLastOwner: false,
    });
    expect(payload.blockedCount).toBe(1);
    // Legacy mixed list with revoked_at is still split defensively.
    const legacy = normalizePlatformAdmins({
      accounts: [
        { id: 'legacy', username: 'legacy', role: 'admin', revoked_at: '2026-12-13T10:00:00Z', revision: 1 },
        { id: 'live', username: 'live', role: 'admin', revision: 1 },
      ],
    });
    expect(legacy.admins.map((account) => account.id)).toEqual(['live']);
    expect(legacy.blockedAdmins.map((account) => account.id)).toEqual(['legacy']);
  });
});

describe('2.0 platform payloads', () => {
  it('normalizes defaults with both field aliases', () => {
    expect(normalizePlatformDefaults({
      bitrate: 160, schedule_timezone: 'Asia/Magadan', default_transition: 'immediate', revision: 3,
    })).toMatchObject({ bitrate: 160, timezone: 'Asia/Magadan', transition: 'immediate', revision: 3 });
  });

  it('keeps unknown resource values null instead of inventing zeros', () => {
    const resources = normalizePlatformResources({ disk: { free_bytes: 100 }, memory: {} });
    expect(resources.disk.freeBytes).toBe(100);
    expect(resources.disk.totalBytes).toBeNull();
    expect(resources.cpuPercent).toBeNull();
    expect(resources.memoryUsedBytes).toBeNull();
  });

  it('parses backup policy defaults off and backup rows', () => {
    expect(normalizeBackupPolicy({}).autoBackups).toBe(false);
    expect(normalizeBackupPolicy({ auto_backups: true, station_ids: ['s1'], type: 'full', retention: 2 }))
      .toMatchObject({ autoBackups: true, stationIds: ['s1'], type: 'full', retention: 2 });
    const payload = normalizeBackupsPayload({
      backups: [{
        id: 'b1', station_name: 'Первое', type: 'full', size_bytes: 1000, status: 'ready',
        created_at: '2026-12-14T10:00:00Z', can_restore: true,
      }],
      disk: { total_bytes: 10000, free_bytes: 4000 },
    });
    expect(payload.items[0]).toMatchObject({ id: 'b1', status: 'ready', canRestore: true, type: 'full' });
    expect(payload.disk?.usedBytes).toBe(6000);
  });

  it('derives invitation states from server flags and expiry', () => {
    const now = Date.parse('2026-12-14T12:00:00Z');
    expect(normalizeInvitation({ id: 'i1', expires_at: '2026-12-15T12:00:00Z' }, now)?.state).toBe('pending');
    expect(normalizeInvitation({ id: 'i2', expires_at: '2026-12-13T12:00:00Z' }, now)?.state).toBe('expired');
    expect(normalizeInvitation({ id: 'i3', accepted_at: '2026-12-14T10:00:00Z' }, now)?.state).toBe('accepted');
    expect(normalizeInvitation({ id: 'i4', revoked_at: '2026-12-14T10:00:00Z' }, now)?.state).toBe('revoked');
  });
});
