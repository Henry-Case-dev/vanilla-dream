import { afterEach, describe, expect, it, vi } from 'vitest';
import {
  api,
  normalizeStationDeletePreview,
  setActiveStationSlug,
  stationDeleteOutcome,
} from '../../src/lib/api';
import {
  describeTrackDeleteResult,
  pendingReasonLabel,
  summarizeBulkDelete,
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
  });
});

describe('track delete feedback', () => {
  const base: DeleteTrackResult = {
    deleted: false,
    pending: false,
    pendingReason: null,
    fileRemoved: false,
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
    fileRemoved: null,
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
});
