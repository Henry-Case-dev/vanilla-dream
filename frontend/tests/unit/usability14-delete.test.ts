import { afterEach, describe, expect, it, vi } from 'vitest';
import {
  STATION_DELETE_TIMEOUT_MESSAGE,
  STATION_DELETE_TIMEOUT_MS,
  api,
  normalizeStationDeletePreview,
  setActiveStationSlug,
  stationDeleteOutcome,
} from '../../src/lib/api';
import {
  describeTrackDeleteFailure,
  describeTrackDeleteResult,
  pendingReasonLabel,
  summarizeBulkDelete,
  summarizeBulkDeleteFailure,
} from '../../src/lib/delete-feedback';
import type { BulkDeleteResult, DeleteTrackResult } from '../../src/lib/types';

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'content-type': 'application/json' },
  });
}

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe('delete preview normalization', () => {
  it('keeps active tracks separate from pending physical deletes and uses physical total', () => {
    const preview = normalizeStationDeletePreview({
      name: 'Радио',
      slug: 'radio',
      active_air: true,
      active_tracks: 4,
      tracks: 4,
      pending_delete_tracks: 2,
      pending_delete_bytes: 2048,
      music_bytes: 4096,
      cover_bytes: 100,
      db_bytes: 50,
      total_bytes: 4246,
      backup_available: true,
      download_available: false,
      download_links: [],
    });
    expect(preview).toMatchObject({
      name: 'Радио',
      slug: 'radio',
      activeAir: true,
      tracks: 4,
      pendingDeleteTracks: 2,
      pendingDeleteBytes: 2048,
      musicBytes: 4096,
      coverBytes: 100,
      dbBytes: 50,
      bytes: 4246,
      backupsAvailable: true,
      downloadAvailable: false,
    });
  });

  it('prefers active_tracks even when legacy tracks contains pending rows', () => {
    const preview = normalizeStationDeletePreview({
      station: { name: 'Радио', slug: 'radio' },
      sizes: {
        active_tracks: 3,
        tracks: 5,
        pending_delete_tracks: 2,
        pending_delete_bytes: 300,
        total_bytes: 900,
      },
    });
    expect(preview.tracks).toBe(3);
    expect(preview.pendingDeleteTracks).toBe(2);
    expect(preview.pendingDeleteBytes).toBe(300);
    expect(preview.bytes).toBe(900);
  });

  it('never turns unavailable values into zero', () => {
    const preview = normalizeStationDeletePreview({
      name: 'Радио',
      slug: 'radio',
      active_tracks: null,
      tracks: null,
      pending_delete_tracks: null,
      pending_delete_bytes: null,
      music_bytes: 100,
      cover_bytes: null,
      db_bytes: null,
      total_bytes: null,
      active_air: null,
    });
    expect(preview.tracks).toBeNull();
    expect(preview.pendingDeleteTracks).toBeNull();
    expect(preview.pendingDeleteBytes).toBeNull();
    expect(preview.musicBytes).toBe(100);
    expect(preview.coverBytes).toBeNull();
    expect(preview.dbBytes).toBeNull();
    expect(preview.bytes).toBeNull();
    expect(preview.activeAir).toBeNull();
  });

  it('keeps station_id and revision from preview for stale-target protection', () => {
    const preview = normalizeStationDeletePreview({
      station_id: 'st_abc123',
      revision: 7,
      station: { name: 'Радио', slug: 'radio', id: 'st_abc123', revision: 7 },
    });
    expect(preview.stationId).toBe('st_abc123');
    expect(preview.revision).toBe(7);

    const legacy = normalizeStationDeletePreview({ name: 'Радио', slug: 'radio' });
    expect(legacy.stationId).toBeNull();
    expect(legacy.revision).toBeNull();
  });
});

describe('station delete response', () => {
  it('accepts a complete deletion only', () => {
    expect(stationDeleteOutcome({ ok: true, deleted_station_id: 'st_1', slug: 'radio' })).toMatchObject({
      complete: true,
      message: null,
    });
  });

  it('treats incomplete and tombstone responses as failures', () => {
    expect(stationDeleteOutcome({
      ok: false,
      code: 'delete_incomplete',
      message: 'Не удалось полностью удалить станцию.',
      error_id: 'err_1',
    })).toMatchObject({
      complete: false,
      code: 'delete_incomplete',
      message: 'Не удалось полностью удалить станцию.',
      errorId: 'err_1',
    });
    expect(stationDeleteOutcome({
      tombstone: true,
      status: 'tombstone',
      message: 'Станция ожидает очистки.',
    })).toMatchObject({ complete: false, code: 'delete_tombstone' });
    expect(stationDeleteOutcome({ complete: false })).toMatchObject({ complete: false });
  });

  it('throws an honest ApiError when DELETE returns 200 with an incomplete result', async () => {
    setActiveStationSlug('radio');
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(jsonResponse({
      ok: false,
      message: 'Станция удалена не полностью.',
      code: 'delete_incomplete',
      error_id: 'err_tomb',
      correlation_id: 'req_tomb',
    })));
    await expect(api.stations.remove('radio', 'Радио')).rejects.toMatchObject({
      code: 'delete_incomplete',
      message: 'Станция удалена не полностью.',
      errorId: 'err_tomb',
      correlationId: 'req_tomb',
    });
  });

  it('sends station_id and revision from the fresh preview in DELETE', async () => {
    setActiveStationSlug('radio');
    const fetchMock = vi.fn().mockImplementation(async () => jsonResponse({
      ok: true,
      deleted_station_id: 'st_abc123',
      slug: 'radio',
    }));
    vi.stubGlobal('fetch', fetchMock);
    await api.stations.remove('radio', 'Радио', { stationId: 'st_abc123', revision: 7 });
    const init = fetchMock.mock.calls[0][1] as RequestInit;
    expect(JSON.parse(String(init.body))).toEqual({
      confirm_name: 'Радио',
      station_id: 'st_abc123',
      revision: 7,
    });

    fetchMock.mockClear();
    await api.stations.remove('radio', 'Радио');
    const legacyInit = fetchMock.mock.calls[0][1] as RequestInit;
    expect(JSON.parse(String(legacyInit.body))).toEqual({ confirm_name: 'Радио' });
  });

  it('returns the stable station id and slug from a confirmed DELETE response', async () => {
    setActiveStationSlug('radio');
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(jsonResponse({
      ok: true,
      deleted_station_id: 'st_confirmed',
      slug: 'radio-new',
      station_dir_removed: true,
    })));
    await expect(api.stations.remove('radio', 'Радио')).resolves.toEqual({
      stationId: 'st_confirmed',
      slug: 'radio-new',
    });

    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(jsonResponse({ ok: true })));
    await expect(api.stations.remove('radio', 'Радио')).resolves.toEqual({
      stationId: null,
      slug: null,
    });
  });

  it('aborts a hung station DELETE after the client timeout with an honest error', async () => {
    setActiveStationSlug('radio');
    let abortSignal: AbortSignal | null = null;
    vi.stubGlobal(
      'fetch',
      vi.fn().mockImplementation((_url: string, init?: RequestInit) => {
        abortSignal = init?.signal ?? null;
        return new Promise((_resolve, reject) => {
          init?.signal?.addEventListener(
            'abort',
            () => reject(new DOMException('Aborted', 'AbortError')),
            { once: true },
          );
        });
      }),
    );
    vi.useFakeTimers();
    try {
      const pending = api.stations.remove('radio', 'Радио', {
        stationId: 'st_1',
        revision: 3,
      });
      const expectation = expect(pending).rejects.toMatchObject({
        name: 'ApiError',
        status: 0,
        code: 'delete_timeout',
        message: STATION_DELETE_TIMEOUT_MESSAGE,
      });
      await vi.advanceTimersByTimeAsync(STATION_DELETE_TIMEOUT_MS - 1);
      expect(abortSignal?.aborted).toBe(false);
      await vi.advanceTimersByTimeAsync(1);
      await expectation;
      expect(abortSignal?.aborted).toBe(true);
      expect(vi.getTimerCount()).toBe(0);
    } finally {
      vi.useRealTimers();
    }
  });

  it('clears the DELETE timeout timer on success and failure without leaking it', async () => {
    setActiveStationSlug('radio');
    let signal: AbortSignal | null = null;
    vi.stubGlobal(
      'fetch',
      vi.fn().mockImplementation(async (_url: string, init?: RequestInit) => {
        signal = init?.signal ?? null;
        return jsonResponse({ ok: true, deleted_station_id: 'st_1', slug: 'radio' });
      }),
    );
    vi.useFakeTimers();
    try {
      await expect(api.stations.remove('radio', 'Радио')).resolves.toMatchObject({
        stationId: 'st_1',
      });
      expect(signal?.aborted).toBe(false);
      expect(vi.getTimerCount()).toBe(0);
      await vi.advanceTimersByTimeAsync(STATION_DELETE_TIMEOUT_MS + 1);
      expect(signal?.aborted).toBe(false);
    } finally {
      vi.useRealTimers();
    }

    vi.stubGlobal(
      'fetch',
      vi.fn().mockResolvedValue(
        new Response(JSON.stringify({ detail: { code: 'delete_incomplete', message: 'Ошибка' } }), {
          status: 500,
          headers: { 'content-type': 'application/json' },
        }),
      ),
    );
    vi.useFakeTimers();
    try {
      await expect(api.stations.remove('radio', 'Радио')).rejects.toMatchObject({
        status: 500,
        code: 'delete_incomplete',
      });
      expect(vi.getTimerCount()).toBe(0);
    } finally {
      vi.useRealTimers();
    }
  });
});

describe('track deletion result normalization', () => {
  it('parses pending_reason and file_removed', async () => {
    setActiveStationSlug('radio');
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(jsonResponse({
      deleted: false,
      pending: true,
      pending_reason: 'current_track',
      file_removed: false,
      playlists_count: 2,
      mode: 'after',
      current: true,
      skipped: false,
    })));
    const result = await api.admin.tracks.remove('t1', 'after');
    expect(result).toMatchObject({
      deleted: false,
      pending: true,
      pendingReason: 'current_track',
      fileRemoved: false,
      playlistsCount: 2,
      current: true,
    });
  });

  it('parses shared_file boolean into sharedFile', async () => {
    setActiveStationSlug('radio');
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(jsonResponse({
      deleted: true,
      pending: false,
      file_removed: false,
      shared_file: true,
      pending_reason: null,
      playlists_count: 0,
      mode: 'now',
      current: false,
      skipped: false,
    })));
    const result = await api.admin.tracks.remove('shared', 'now');
    expect(result).toMatchObject({
      deleted: true,
      pending: false,
      fileRemoved: false,
      sharedFile: true,
    });
  });

  it('falls back to legacy deleted semantics when file_removed is absent', async () => {
    setActiveStationSlug('radio');
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(jsonResponse({
      deleted: true,
      pending: false,
      mode: 'now',
      current: false,
      skipped: false,
    })));
    const result = await api.admin.tracks.remove('t2', 'now');
    expect(result.deleted).toBe(true);
    expect(result.fileRemoved).toBe(true);
    expect(result.pendingReason).toBeNull();
  });

  it('deduplicates bulk delete ids and parses optional pending metadata', async () => {
    setActiveStationSlug('radio');
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(jsonResponse({
      marked: ['a', 'b', 'a'],
      deleted: ['a'],
      purged: ['a', 'a'],
      pending: ['b', 'b'],
      not_found: ['x', 'x'],
      current: ['b', 'b'],
      mode: 'now',
      skipped: true,
      pending_reason: 'current_track',
      file_removed: false,
    })));
    const result = await api.admin.tracks.bulkDelete(['a', 'b', 'x'], 'now');
    expect(result.marked).toEqual(['a', 'b']);
    expect(result.purged).toEqual(['a']);
    expect(result.pending).toEqual(['b']);
    expect(result.notFound).toEqual(['x']);
    expect(result.current).toEqual(['b']);
    expect(result.pendingReason).toBe('current_track');
    expect(result.fileRemoved).toBe(false);
    expect(result.pendingReasons).toEqual({});
    expect(result.fileRemovedByTrack).toEqual({});
    expect(result.sharedFiles).toEqual({});
  });

  it('parses bulk pending_reasons, file_removed and shared_files maps from real backend', async () => {
    setActiveStationSlug('radio');
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(jsonResponse({
      marked: ['a', 'b', 'c'],
      deleted: ['a'],
      purged: ['a'],
      pending: ['b', 'c'],
      not_found: [],
      current: ['c'],
      mode: 'now',
      skipped: true,
      pending_reasons: {
        b: 'Не удалось удалить файл с диска — попытка будет повторена автоматически.',
        c: 'Движок ещё не подтвердил новую очередь — удаление повторится автоматически.',
      },
      file_removed: { a: true, b: false, c: false },
      shared_files: { a: false, b: false, c: false },
    })));
    const result = await api.admin.tracks.bulkDelete(['a', 'b', 'c'], 'now');
    expect(result.pendingReasons).toEqual({
      b: 'Не удалось удалить файл с диска — попытка будет повторена автоматически.',
      c: 'Движок ещё не подтвердил новую очередь — удаление повторится автоматически.',
    });
    expect(result.fileRemovedByTrack).toEqual({ a: true, b: false, c: false });
    expect(result.fileRemoved).toBeNull();
    expect(result.sharedFiles).toEqual({ a: false, b: false, c: false });
  });
});

describe('track delete feedback', () => {
  const base: DeleteTrackResult = {
    deleted: false,
    pending: false,
    pendingReason: null,
    fileRemoved: false,
    sharedFile: false,
    playlistsCount: 1,
    mode: 'after',
    current: false,
    skipped: false,
  };

  it('maps pending reason codes and keeps unknown text honest', () => {
    expect(pendingReasonLabel('after_current_track')).toBe('Файл удалится после завершения текущего трека');
    expect(pendingReasonLabel('queue_sync')).toContain('очередь');
    expect(pendingReasonLabel('Файл занят экспортом')).toBe('Файл занят экспортом');
    expect(pendingReasonLabel(null)).toBeNull();
  });

  it('only claims disk removal when both deleted and file_removed are confirmed', () => {
    const removed = describeTrackDeleteResult({ ...base, deleted: true, fileRemoved: true, mode: 'now' });
    expect(removed.state).toBe('removed');
    expect(removed.title).toBe('Удалён с диска');
    expect(removed.toastKind).toBe('success');
    expect(removed.closeDialog).toBe(true);

    const pending = describeTrackDeleteResult({
      ...base,
      pending: true,
      pendingReason: 'after_current_track',
      mode: 'after',
    });
    expect(pending.state).toBe('pending');
    expect(pending.title).toBe('Ожидает удаления');
    expect(pending.reason).toBe('Файл удалится после завершения текущего трека');
    expect(pending.toastMessage).toContain('Ожидает удаления');
    expect(pending.toastMessage).not.toContain('Удалён с диска');
    expect(pending.toastKind).toBe('info');
    expect(pending.closeDialog).toBe(false);
  });

  it('reports skipped/current and unconfirmed deletion without fake success', () => {
    const skipped = describeTrackDeleteResult(
      { ...base, pending: true, pendingReason: null, current: true, skipped: true, mode: 'now' },
      { mode: 'now', wasCurrent: true },
    );
    expect(skipped.title).toBe('Ожидает удаления');
    expect(skipped.detail).toContain('Эфир переключён');
    expect(skipped.toastKind).toBe('info');

    const unconfirmed = describeTrackDeleteResult({
      ...base,
      deleted: true,
      fileRemoved: false,
      mode: 'now',
    });
    expect(unconfirmed.state).toBe('unconfirmed');
    expect(unconfirmed.title).not.toBe('Удалён с диска');
    expect(unconfirmed.retryable).toBe(true);

    const notRemoved = describeTrackDeleteResult({ ...base, skipped: true, mode: 'now' });
    expect(notRemoved.state).toBe('not_removed');
    expect(notRemoved.retryable).toBe(true);
  });

  it('reports a shared file as a successful exclusion, not an unconfirmed or retryable error', () => {
    const shared = describeTrackDeleteResult({
      ...base,
      deleted: true,
      fileRemoved: false,
      sharedFile: true,
      mode: 'now',
    });
    expect(shared.state).toBe('shared_preserved');
    expect(shared.title).not.toBe('Удалён с диска');
    expect(shared.detail).toContain('исключён из медиатеки');
    expect(shared.detail).toContain('Общий файл сохранён');
    expect(shared.toastKind).toBe('success');
    expect(shared.retryable).toBe(false);
    expect(shared.closeDialog).toBe(true);
    expect(shared.toastMessage).not.toContain('Удалён с диска');
  });

  it('describes a 409/502 sync failure after pending_delete as an honest pending result with retry', () => {
    const pending = describeTrackDeleteFailure({
      status: 502,
      code: 'engine_sync_failed',
      message: 'Не удалось подтвердить очередь перед удалением. Трек исключён и будет удалён позже.',
      detail: {
        track_id: 't1',
        deleted: false,
        pending: true,
        pending_reason_code: 'queue_sync_failed',
        pending_reason: 'Движок ещё не подтвердил новую очередь — удаление повторится автоматически.',
        file_removed: false,
        shared_file: false,
        mode: 'now',
        current: true,
      },
      trackId: 't1',
      mode: 'now',
      wasCurrent: true,
    });
    expect(pending).not.toBeNull();
    expect(pending?.state).toBe('pending');
    expect(pending?.detail).toContain('Трек исключён из медиатеки, ожидает удаления после подтверждения движка');
    expect(pending?.reason).toBe('Движок ещё не подтвердил обновлённую очередь');
    expect(pending?.retryable).toBe(true);
    expect(pending?.refresh).toBe(true);
    expect(pending?.toastKind).toBe('info');
    expect(pending?.toastMessage).not.toContain('Удалён с диска');

    const legacyNoDetail = describeTrackDeleteFailure({
      status: 409,
      code: 'engine_starting',
      message: 'Движок запускается',
      trackId: 't1',
      mode: 'now',
    });
    expect(legacyNoDetail?.state).toBe('pending');
    expect(legacyNoDetail?.detail).toContain('Движок запускается');
    expect(describeTrackDeleteFailure({ status: 403, code: 'forbidden' })).toBeNull();
  });
});

describe('bulk delete summary', () => {
  const base: BulkDeleteResult = {
    marked: [],
    deleted: [],
    purged: [],
    pending: [],
    notFound: [],
    current: [],
    pendingReason: null,
    pendingReasons: {},
    fileRemoved: null,
    fileRemovedByTrack: {},
    sharedFiles: {},
    mode: 'now',
    skipped: false,
  };

  it('deduplicates overlapping arrays and does not count purged as pending', () => {
    const summary = summarizeBulkDelete(
      {
        ...base,
        marked: ['a', 'b', 'c', 'b'],
        deleted: ['a', 'a'],
        purged: ['a', 'a', 'b'],
        pending: ['a', 'b', 'c', 'c'],
        notFound: ['x', 'x'],
        current: ['c', 'c'],
        pendingReason: 'current_track',
        fileRemoved: false,
        skipped: true,
      },
      ['a', 'b', 'c', 'x', 'x'],
    );
    expect(summary).toMatchObject({
      requested: 4,
      marked: 3,
      purged: 2,
      pending: 1,
      notFound: 1,
      current: 1,
      skipped: true,
      pendingReason: 'Файл используется в текущем эфире',
      allRemoved: false,
      toastKind: 'info',
    });
    expect(summary.toastMessage).toContain('Удалено с диска: 2');
    expect(summary.toastMessage).toContain('Ожидает удаления: 1');
    expect(summary.toastMessage).toContain('Не найдено: 1');
    expect(summary.toastMessage).toContain('Эфир переключён');
  });

  it('marks success only when all requested tracks were physically removed', () => {
    const summary = summarizeBulkDelete(
      {
        ...base,
        marked: ['a', 'b'],
        deleted: ['a', 'b'],
        purged: ['a', 'b'],
        pending: [],
      },
      ['a', 'b'],
    );
    expect(summary.allRemoved).toBe(true);
    expect(summary.toastKind).toBe('success');
    expect(summary.pending).toBe(0);
    expect(summary.purged).toBe(2);
  });

  it('reports pending-only deletes as info and not as removed', () => {
    const summary = summarizeBulkDelete(
      { ...base, marked: ['a'], pending: ['a'], pendingReason: 'current_track' },
      ['a'],
    );
    expect(summary.allRemoved).toBe(false);
    expect(summary.toastKind).toBe('info');
    expect(summary.purged).toBe(0);
    expect(summary.pending).toBe(1);
    expect(summary.toastMessage).not.toContain('Удалено с диска');
  });

  it('uses per-track pending_reasons and file_removed maps instead of a false sync fallback', () => {
    const summary = summarizeBulkDelete(
      {
        ...base,
        marked: ['a', 'b', 'c'],
        deleted: ['a'],
        purged: ['a'],
        pending: ['b', 'c'],
        current: ['c'],
        pendingReasons: {
          b: 'Не удалось удалить файл с диска — попытка будет повторена автоматически.',
          c: 'Трек ещё звучит в эфире — файл будет удалён после завершения или переключения.',
        },
        fileRemovedByTrack: { a: true, b: false, c: false },
        sharedFiles: { a: false, b: false, c: false },
        skipped: true,
      },
      ['a', 'b', 'c'],
    );
    expect(summary.purged).toBe(1);
    expect(summary.pending).toBe(2);
    expect(summary.pendingReason).toContain('Не удалось удалить файл с диска');
    expect(summary.pendingReason).toContain('Трек ещё звучит в эфире');
    expect(summary.pendingReason).not.toContain('Движок ещё не подтвердил освобождение файлов');
    expect(summary.pendingReasons.b).toContain('Не удалось удалить файл');
    expect(summary.pendingReasons.c).toContain('Трек ещё звучит');
    expect(summary.items).toEqual([
      { id: 'a', state: 'removed', reason: null, fileRemoved: true },
      { id: 'b', state: 'pending', reason: summary.pendingReasons.b, fileRemoved: false },
      { id: 'c', state: 'pending', reason: summary.pendingReasons.c, fileRemoved: false },
    ]);
  });

  it('separates shared-preserved tracks from physically removed and pending tracks', () => {
    const summary = summarizeBulkDelete(
      {
        ...base,
        marked: ['a', 'b'],
        deleted: ['a', 'b'],
        purged: ['a', 'b'],
        pending: [],
        pendingReasons: {},
        fileRemovedByTrack: { a: true, b: false },
        sharedFiles: { a: false, b: true },
      },
      ['a', 'b'],
    );
    expect(summary.purged).toBe(1);
    expect(summary.sharedPreserved).toBe(1);
    expect(summary.pending).toBe(0);
    expect(summary.allRemoved).toBe(false);
    expect(summary.items.find((item) => item.id === 'b')?.state).toBe('shared_preserved');
    expect(summary.toastMessage).toContain('общий файл сохранён: 1');
  });

  it('builds an honest retryable bulk summary from a 502 pending-delete error', () => {
    const summary = summarizeBulkDeleteFailure({
      status: 502,
      code: 'engine_sync_failed',
      message: 'Не удалось подтвердить очередь перед удалением. Треки исключены и будут удалены позже.',
      mode: 'now',
      requestedIds: ['a', 'b'],
      detail: {
        marked: ['a', 'b'],
        pending: ['a', 'b'],
        pending_reasons: {
          a: 'Движок ещё не подтвердил новую очередь — удаление повторится автоматически.',
          b: 'Движок ещё не подтвердил новую очередь — удаление повторится автоматически.',
        },
        file_removed: { a: false, b: false },
        shared_files: { a: false, b: false },
        current: ['a'],
        skipped: false,
        mode: 'now',
      },
    });
    expect(summary).not.toBeNull();
    expect(summary?.pending).toBe(2);
    expect(summary?.purged).toBe(0);
    expect(summary?.retryable).toBe(true);
    expect(summary?.allRemoved).toBe(false);
    expect(summary?.toastKind).toBe('info');
    expect(summary?.toastMessage).toContain('ожидают удаления после подтверждения движка');
    expect(summary?.items.map((item) => item.state)).toEqual(['pending', 'pending']);
    expect(summarizeBulkDeleteFailure({ status: 403, code: 'forbidden', requestedIds: ['a'] })).toBeNull();
  });
});
