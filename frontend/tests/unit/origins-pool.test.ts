import { afterEach, describe, expect, it, vi } from 'vitest';
import {
  getOriginPool,
  normalizePublicOrigin,
  originRolesFromPayload,
  parseOriginPoolPayload,
  platformAllowedOrigins,
  resetOriginPoolCache,
  resolveOriginRole,
  serverPrimaryOrigin,
  updateOriginPoolFromPayload,
} from '../../src/lib/origins';
import {
  PayloadError,
  normalizeAdminOriginsStatus,
  normalizeNowPlaying,
  normalizePublicStationList,
  normalizeShareLinks,
} from '../../src/lib/api';

afterEach(() => {
  resetOriginPoolCache();
});

describe('origin role resolution', () => {
  const stationRoles = {
    publicOrigins: [
      { origin: 'https://vanilla-dream.cc.cd', primary: true },
      { origin: 'https://vanilladream.duckdns.org', primary: false },
    ],
    originRoles: {
      primary: 'https://vanilla-dream.cc.cd',
      reserve: ['https://vanilladream.duckdns.org'],
      allowlist: ['https://vanilla-dream.cc.cd', 'https://vanilladream.duckdns.org'],
    },
  };

  it('derives primary/reserve only from server roles and never from list order', () => {
    expect(resolveOriginRole('https://vanilla-dream.cc.cd', stationRoles, getOriginPool()))
      .toBe('primary');
    expect(resolveOriginRole('https://vanilladream.duckdns.org', stationRoles, getOriginPool()))
      .toBe('reserve');
    expect(resolveOriginRole('https://unknown.example', stationRoles, getOriginPool())).toBeNull();

    const unordered = {
      publicOrigins: [
        { origin: 'https://reserve.example', primary: false },
        { origin: 'https://primary.example', primary: true },
      ],
    };
    expect(resolveOriginRole('https://reserve.example', unordered, getOriginPool())).toBe('reserve');
    expect(resolveOriginRole('https://primary.example', unordered, getOriginPool())).toBe('primary');

    updateOriginPoolFromPayload({
      origins: [
        { origin: 'https://reserve.example', primary: false },
        { origin: 'https://primary.example', primary: true },
      ],
    });
    expect(serverPrimaryOrigin(null, getOriginPool())).toBe('https://primary.example');
    expect(resolveOriginRole('https://reserve.example', null, getOriginPool())).toBe('reserve');
    expect(resolveOriginRole('https://primary.example', null, getOriginPool())).toBe('primary');
  });

  it('reads the station primary strictly from server originRoles/publicOrigins', () => {
    expect(serverPrimaryOrigin(stationRoles, getOriginPool()))
      .toBe('https://vanilla-dream.cc.cd');
    const withoutFlags = {
      publicOrigins: [{ origin: 'https://first.example' }, { origin: 'https://second.example' }],
    };
    expect(serverPrimaryOrigin(withoutFlags, getOriginPool())).toBeNull();
  });
});

describe('public origin validation', () => {
  it('accepts canonical HTTPS origins and local HTTP fixtures only', () => {
    expect(normalizePublicOrigin('https://vanilla-dream.cc.cd')).toBe('https://vanilla-dream.cc.cd');
    expect(normalizePublicOrigin('https://vanilladream.duckdns.org'))
      .toBe('https://vanilladream.duckdns.org');
    expect(normalizePublicOrigin('http://127.0.0.1:4199')).toBe('http://127.0.0.1:4199');
    expect(normalizePublicOrigin('http://localhost:8100')).toBe('http://localhost:8100');
    for (const invalid of [
      'http://radio.example',
      'https://radio.example/admin',
      'https://radio.example/?x=1',
      'https://user:pass@radio.example',
      'https://radio.example:444',
      'https://192.0.2.8',
      'javascript:alert(1)',
      'https://radio.example/',
      '',
    ]) {
      expect(normalizePublicOrigin(invalid), invalid).toBeNull();
    }
  });
});

describe('origin pool DTO parsing', () => {
  it('uses explicit primary/reserve roles independent of list order', () => {
    const parsed = parseOriginPoolPayload({
      primary: 'https://vanilla-dream.cc.cd',
      reserve: 'https://vanilladream.duckdns.org',
      allowlist: ['https://vanilladream.duckdns.org', 'https://vanilla-dream.cc.cd'],
      origins: [
        {
          origin: 'https://vanilladream.duckdns.org',
          primary: false,
          reserve: true,
          role: 'reserve',
        },
        {
          origin: 'https://vanilla-dream.cc.cd',
          primary: true,
          reserve: false,
          role: 'primary',
        },
      ],
    });
    expect(parsed.primary).toBe('https://vanilla-dream.cc.cd');
    expect(parsed.origins).toEqual([
      'https://vanilla-dream.cc.cd',
      'https://vanilladream.duckdns.org',
    ]);
    expect(parsed.reserve).toEqual(['https://vanilladream.duckdns.org']);
    expect(originRolesFromPayload({
      origins: parsed.origins.map((origin) => ({
        origin,
        primary: origin === parsed.primary,
      })),
    })).toEqual({
      primary: 'https://vanilla-dream.cc.cd',
      reserve: ['https://vanilladream.duckdns.org'],
      allowlist: ['https://vanilla-dream.cc.cd', 'https://vanilladream.duckdns.org'],
    });
  });

  it('accepts legacy public_origins with an explicit primary flag', () => {
    const parsed = parseOriginPoolPayload({
      public_origins: [
        { id: 'reserve.example', label: 'reserve.example', origin: 'https://reserve.example', primary: false },
        { id: 'main.example', label: 'main.example', origin: 'https://main.example', primary: true },
      ],
    });
    expect(parsed.primary).toBe('https://main.example');
    expect(parsed.origins).toEqual(['https://main.example', 'https://reserve.example']);
    expect(parsed.reserve).toEqual(['https://reserve.example']);
  });

  it('never infers primary from the order of an origin list', () => {
    const parsed = parseOriginPoolPayload([
      'https://first.example',
      'https://second.example',
    ]);
    expect(parsed.primary).toBeNull();
    expect(parsed.origins).toEqual(['https://first.example', 'https://second.example']);
  });

  it('rejects arbitrary user URLs and ignores invalid values', () => {
    expect(parseOriginPoolPayload({
      origins: [
        'javascript:alert(1)',
        'https://user:pass@evil.example',
        'https://radio.example/path',
        'https://valid.example',
      ],
    }).origins).toEqual(['https://valid.example']);
  });

  it('merges responses across stations without losing known origins and updates roles', () => {
    resetOriginPoolCache();
    updateOriginPoolFromPayload({
      station: {
        public_origins: [
          { origin: 'https://primary.example', primary: true },
          { origin: 'https://reserve.example', primary: false },
        ],
      },
    });
    updateOriginPoolFromPayload({
      station: {
        public_origins: [
          { origin: 'https://primary.example', primary: true },
          { origin: 'https://reserve.example', primary: false },
        ],
      },
    });
    expect(platformAllowedOrigins(['https://extra.example', 'javascript:alert(1)'])).toEqual([
      'https://primary.example',
      'https://reserve.example',
      'https://extra.example',
    ]);
    expect(getOriginPool().primary).toBe('https://primary.example');

    // Новый серверный primary меняет только роль, а не набор/порядок адресов.
    updateOriginPoolFromPayload({
      primary: 'https://reserve.example',
      reserve: 'https://primary.example',
      allowlist: ['https://primary.example', 'https://reserve.example'],
    });
    expect(getOriginPool().primary).toBe('https://reserve.example');
    expect(getOriginPool().origins).toEqual([
      'https://reserve.example',
      'https://primary.example',
    ]);
  });
});

describe('DTO normalization with explicit origin roles', () => {
  const baseStation = {
    name: 'Радио',
    status: 'on_air',
    status_label: 'В эфире',
    desired: 'playing',
    state_revision: 3,
  };

  it('reads primary/reserve/allowlist and origins from public now-playing', () => {
    const now = normalizeNowPlaying({
      station: {
        ...baseStation,
        urls: { stream: 'https://reserve.example/r/radio.mp3' },
        primary: 'https://primary.example',
        reserve: 'https://reserve.example',
        allowlist: ['https://reserve.example', 'https://primary.example'],
        origins: [
          { origin: 'https://reserve.example', role: 'reserve' },
          { origin: 'https://primary.example', role: 'primary' },
        ],
      },
      track: null,
      source: null,
      listeners: { available: true, count: 0 },
      next_track: null,
      queue_revision: 1,
      history_revision: 1,
      server_time: '2026-12-15T10:00:00Z',
    });
    expect(now.station.publicOrigins.map((item) => [item.origin, item.primary])).toEqual([
      ['https://primary.example', true],
      ['https://reserve.example', false],
    ]);
    expect(now.station.originRoles?.primary).toBe('https://primary.example');
    expect(now.station.originRoles?.reserve).toEqual(['https://reserve.example']);
  });

  it('reads the catalog station summary origins separately from legacy fields', () => {
    const list = normalizePublicStationList({
      origins: [
        { origin: 'https://reserve.example', primary: false },
        { origin: 'https://primary.example', primary: true },
      ],
      stations: [{
        id: 'st_1',
        slug: 'first',
        name: 'Первое',
        visible: true,
        origins: [
          { origin: 'https://reserve.example', primary: false },
          { origin: 'https://primary.example', primary: true },
        ],
      }],
    });
    expect(list[0]?.publicOrigins?.map((item) => item.origin)).toEqual([
      'https://primary.example',
      'https://reserve.example',
    ]);
    expect(list[0]?.originRoles?.primary).toBe('https://primary.example');
  });

  it('reads new platform domains roles and keeps primary first', () => {
    const stamp = '2026-12-15T10:00:00Z';
    const status = normalizeAdminOriginsStatus({
      config_only: true,
      primary_id: 'reserve.example',
      primary: 'https://reserve.example',
      reserve: 'https://primary.example',
      reserves: ['https://primary.example'],
      allowlist: ['https://primary.example', 'https://reserve.example'],
      origins: [
        { origin: 'https://primary.example', status: 'online', checked_at: stamp },
        { origin: 'https://reserve.example', status: 'online', checked_at: stamp },
      ],
      registration: null,
      hidden_primary: null,
      providers: [],
      delegation: null,
    });
    expect(status.origins.map((item) => [item.origin, item.primary])).toEqual([
      ['https://reserve.example', true],
      ['https://primary.example', false],
    ]);
    expect(status.originRoles?.primary).toBe('https://reserve.example');
    expect(status.originRoles?.reserve).toEqual(['https://primary.example']);
    expect(() => normalizeAdminOriginsStatus({})).toThrow(PayloadError);
  });

  it('normalizes invite/reset primary and reserve links with the same token', () => {
    const links = normalizeShareLinks({
      token: 'one-token',
      primary_url: 'https://primary.example/invite/one-token',
      reserve_url: 'https://reserve.example/invite/one-token',
      origins: [
        { origin: 'https://reserve.example', primary: false },
        { origin: 'https://primary.example', primary: true },
      ],
    });
    expect(links.primary).toBe('https://primary.example/invite/one-token');
    expect(links.reserve).toBe('https://reserve.example/invite/one-token');
    expect(links.token).toBe('one-token');
    expect(links.originRoles?.primary).toBe('https://primary.example');

    const fromList = normalizeShareLinks({
      token: 'reset-token',
      links: {
        token: 'reset-token',
        all: [
          {
            origin: 'https://reserve.example',
            primary: false,
            url: 'https://reserve.example/reset/reset-token',
          },
          {
            origin: 'https://primary.example',
            primary: true,
            url: 'https://primary.example/reset/reset-token',
          },
        ],
      },
    });
    expect(fromList.primary).toBe('https://primary.example/reset/reset-token');
    expect(fromList.reserve).toBe('https://reserve.example/reset/reset-token');
  });
});

describe('origins bootstrap', () => {
  const storage = new Map<string, string>();

  function installWindow(): void {
    (globalThis as unknown as { window: unknown }).window = {
      localStorage: {
        getItem: (key: string) => storage.get(key) ?? null,
        setItem: (key: string, value: string) => {
          storage.set(key, value);
        },
        removeItem: (key: string) => {
          storage.delete(key);
        },
      },
      setTimeout: (handler: () => void, delay: number) => setTimeout(handler, delay),
      clearTimeout: (id: number) => clearTimeout(id),
    };
  }

  afterEach(() => {
    storage.clear();
    delete (globalThis as unknown as { window?: unknown }).window;
    delete (globalThis as unknown as { fetch?: unknown }).fetch;
    vi.restoreAllMocks();
  });

  it('restores validated last-known cache on cold start and keeps it when config is unavailable', async () => {
    storage.set('vd.public-origin-pool.v1', JSON.stringify({
      origins: ['https://primary.example', 'https://reserve.example', 'javascript:alert(1)'],
      primary: 'https://primary.example',
      reserve: ['https://reserve.example'],
    }));
    installWindow();
    (globalThis as unknown as { fetch: unknown }).fetch = vi.fn().mockRejectedValue(new Error('offline'));
    vi.resetModules();
    const origins = await import('../../src/lib/origins');
    expect(origins.getOriginPool()).toEqual({
      origins: ['https://primary.example', 'https://reserve.example'],
      primary: 'https://primary.example',
      reserve: ['https://reserve.example'],
    });
    await origins.bootstrapOriginPool();
    expect(origins.getOriginPool().primary).toBe('https://primary.example');
    expect(origins.getOriginPool().origins).toEqual([
      'https://primary.example',
      'https://reserve.example',
    ]);
  });

  it('bootstraps /origins.json anonymously and persists the server pool', async () => {
    installWindow();
    const fetchMock = vi.fn().mockResolvedValue({
      ok: true,
      headers: { get: () => 'application/json; charset=utf-8' },
      json: async () => ({
        primary: 'https://vanilla-dream.cc.cd',
        reserve: 'https://vanilladream.duckdns.org',
        allowlist: [
          'https://vanilladream.duckdns.org',
          'https://vanilla-dream.cc.cd',
        ],
        origins: [
          { origin: 'https://vanilladream.duckdns.org', primary: false, role: 'reserve' },
          { origin: 'https://vanilla-dream.cc.cd', primary: true, role: 'primary' },
        ],
      }),
    });
    (globalThis as unknown as { fetch: unknown }).fetch = fetchMock;
    vi.resetModules();
    const origins = await import('../../src/lib/origins');
    await origins.bootstrapOriginPool();
    expect(fetchMock).toHaveBeenCalledTimes(1);
    const [path, init] = fetchMock.mock.calls[0] as [string, RequestInit];
    expect(path).toBe('/origins.json');
    expect(init.credentials).toBe('omit');
    expect(init.redirect).toBe('error');
    expect(origins.getOriginPool()).toEqual({
      origins: ['https://vanilla-dream.cc.cd', 'https://vanilladream.duckdns.org'],
      primary: 'https://vanilla-dream.cc.cd',
      reserve: ['https://vanilladream.duckdns.org'],
    });
    const cached = JSON.parse(storage.get('vd.public-origin-pool.v1') ?? '{}');
    expect(cached.primary).toBe('https://vanilla-dream.cc.cd');
    expect(cached.origins).toEqual([
      'https://vanilla-dream.cc.cd',
      'https://vanilladream.duckdns.org',
    ]);
  });

  it('ignores an HTML SPA fallback instead of treating it as origin config', async () => {
    storage.set('vd.public-origin-pool.v1', JSON.stringify({
      origins: ['https://primary.example'],
      primary: 'https://primary.example',
      reserve: [],
    }));
    installWindow();
    (globalThis as unknown as { fetch: unknown }).fetch = vi.fn().mockResolvedValue({
      ok: true,
      headers: { get: () => 'text/html; charset=utf-8' },
      json: async () => {
        throw new Error('not json');
      },
    });
    vi.resetModules();
    const origins = await import('../../src/lib/origins');
    await origins.bootstrapOriginPool();
    expect(origins.getOriginPool().origins).toEqual(['https://primary.example']);
    expect(origins.getOriginPool().primary).toBe('https://primary.example');
  });
});
