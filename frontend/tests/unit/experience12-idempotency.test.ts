import { afterEach, describe, expect, it, vi } from 'vitest';
import { api } from '../../src/lib/api';
import {
  createIdempotencyKey,
  createStationDraftFingerprint,
} from '../../src/lib/idempotency';

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe('station create idempotency key', () => {
  it('uses crypto.randomUUID when available and a UUID-like fallback otherwise', () => {
    const actual = createIdempotencyKey();
    expect(actual).toMatch(/^[0-9a-f-]{36}$/i);

    vi.stubGlobal('crypto', {});
    const first = createIdempotencyKey();
    const second = createIdempotencyKey();
    expect(first).toMatch(/^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i);
    expect(second).toMatch(/^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i);
    expect(first).not.toBe(second);
  });

  it('changes the draft fingerprint only when substantive fields change', () => {
    const base = {
      name: ' Новый эфир ',
      slug: ' new-radio ',
      description: 'Описание',
      genre: '',
      icon: 'Orbit',
      color: '#B9A5E8',
    };
    expect(createStationDraftFingerprint(base)).toBe(createStationDraftFingerprint({
      ...base,
      name: 'Новый эфир',
      slug: 'new-radio',
    }));
    expect(createStationDraftFingerprint(base)).not.toBe(
      createStationDraftFingerprint({ ...base, name: 'Другое радио' }),
    );
    expect(createStationDraftFingerprint(base)).not.toBe(
      createStationDraftFingerprint({ ...base, slug: 'other-radio' }),
    );
    expect(createStationDraftFingerprint(base)).not.toBe(
      createStationDraftFingerprint({ ...base, description: 'Другое описание' }),
    );
    expect(createStationDraftFingerprint(base)).not.toBe(
      createStationDraftFingerprint({ ...base, icon: 'Waves', color: '#8ED6E8' }),
    );
  });

  it('sends Idempotency-Key as a request header for station creation', async () => {
    const fetchMock = vi.fn().mockImplementation(() => Promise.resolve(new Response(JSON.stringify({
      id: 'st_new',
      slug: 'new-radio',
      name: 'Новый эфир',
      visible: true,
    }), { status: 201, headers: { 'content-type': 'application/json' } })));
    vi.stubGlobal('fetch', fetchMock);

    await api.stations.create(
      { name: 'Новый эфир', slug: 'new-radio' },
      { idempotencyKey: 'idem-key-1' },
    );
    await api.stations.create({ name: 'Новый эфир', slug: 'new-radio' });

    const firstInit = fetchMock.mock.calls[0]?.[1] as RequestInit;
    expect((firstInit.headers as Record<string, string>)['Idempotency-Key']).toBe('idem-key-1');
    expect((firstInit.headers as Record<string, string>).Accept).toBe('application/json');
    const secondInit = fetchMock.mock.calls[1]?.[1] as RequestInit;
    expect((secondInit.headers as Record<string, string>)['Idempotency-Key']).toBeUndefined();
  });
});
