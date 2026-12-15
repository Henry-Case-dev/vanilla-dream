import { describe, expect, it } from 'vitest';
import {
  pendingUploadBytes,
  pendingUploadItems,
  serverRecordedUploadError,
} from '../../src/lib/upload-state';
import type { UploadBatch } from '../../src/lib/types';

const local = (
  key: string,
  status: 'queued' | 'uploading' | 'error',
  size: number,
  preflight: 'checking' | 'held' | 'ready' = 'checking',
) => ({ key, status, preflight, file: { size } });

describe('pending upload volume', () => {
  it('counts every queued file regardless of preflight state and excludes uploading/error rows', () => {
    const items = [
      local('uploading', 'uploading', 4096, 'ready'),
      local('ready', 'queued', 1024, 'ready'),
      local('held', 'queued', 512, 'held'),
      local('checking', 'queued', 256, 'checking'),
      local('failed', 'error', 8192),
    ];
    expect(pendingUploadItems(items).map((item) => item.key)).toEqual([
      'ready',
      'held',
      'checking',
    ]);
    expect(pendingUploadBytes(items)).toBe(1024 + 512 + 256);
  });

  it('returns zero for no pending files', () => {
    expect(pendingUploadBytes([])).toBe(0);
    expect(pendingUploadBytes([local('uploading', 'uploading', 10, 'ready')])).toBe(0);
  });
});

describe('server-recorded upload error detection', () => {
  const batch = (items: UploadBatch['items']): UploadBatch => ({
    id: 'b1',
    status: 'done',
    total: items.length,
    counts: { added: 0, replaced: 0, pending: 0, skipped: 0, errors: 0 },
    items,
  });

  const errorItem = (id: string, filename: string): UploadBatch['items'][number] => ({
    id,
    filename,
    size: 2048,
    state: 'error',
    reason: null,
    metadata: null,
    matches: [],
    decision: null,
    decisionTarget: null,
    error: 'Недостаточно свободного места на диске.',
    canReplace: false,
    identical: false,
    replaceTarget: null,
    replaceCandidates: [],
  });

  it('detects a new error item for the failed file', () => {
    const refreshed = batch([errorItem('u1', 'track.mp3')]);
    expect(serverRecordedUploadError(refreshed, 'track.mp3', new Set())).toBe(true);
  });

  it('ignores other filenames, non-error rows and errors known before this attempt', () => {
    const previous = errorItem('u-old', 'same-name.mp3');
    const refreshed = batch([
      previous,
      errorItem('u-new', 'other.mp3'),
      { ...errorItem('u-added', 'same-name.mp3'), state: 'added' },
    ]);
    expect(serverRecordedUploadError(refreshed, 'same-name.mp3', new Set(['u-old']))).toBe(false);
    expect(serverRecordedUploadError(refreshed, 'missing.mp3', new Set())).toBe(false);
    expect(serverRecordedUploadError(null, 'same-name.mp3', new Set())).toBe(false);
  });
});
