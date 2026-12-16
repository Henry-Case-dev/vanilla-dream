import { describe, expect, it } from 'vitest';
import {
  beginStationDeleting,
  endStationDeleting,
  getStationDeletionPin,
  isStationDeletionPinned,
  isStationDeleting,
  pinStationDeletion,
  subscribeStationDeleting,
  updateStationDeletionPin,
} from '../../src/lib/station-deletion-state';

describe('station deletion lifecycle state', () => {
  it('keeps a slug guarded until the matching deletion attempt ends', () => {
    expect(isStationDeleting('radio-a')).toBe(false);
    expect(isStationDeleting(null)).toBe(false);

    let notifications = 0;
    const unsubscribe = subscribeStationDeleting(() => {
      notifications += 1;
    });
    beginStationDeleting('radio-a');
    expect(isStationDeleting('radio-a')).toBe(true);
    expect(isStationDeleting('radio-b')).toBe(false);
    beginStationDeleting('radio-a');
    endStationDeleting('radio-a');
    expect(isStationDeleting('radio-a')).toBe(true);
    endStationDeleting('radio-a');
    expect(isStationDeleting('radio-a')).toBe(false);
    endStationDeleting('radio-a');
    expect(notifications).toBe(2);
    unsubscribe();
  });

  it('pins station context beyond DELETE while error/retry dialog stays open', () => {
    expect(isStationDeletionPinned('radio-pin')).toBe(false);
    expect(getStationDeletionPin('radio-pin')).toBeNull();

    let notifications = 0;
    const unsubscribe = subscribeStationDeleting(() => {
      notifications += 1;
    });
    const releaseFirst = pinStationDeletion({ slug: 'radio-pin', name: 'Радио' });
    const releaseSecond = pinStationDeletion({
      slug: 'radio-pin',
      stationId: 'st_pin',
      name: 'Радио',
    });
    expect(isStationDeletionPinned('radio-pin')).toBe(true);
    expect(isStationDeleting('radio-pin')).toBe(false);
    expect(isStationDeletionPinned('radio-other')).toBe(false);
    expect(getStationDeletionPin('radio-pin')).toMatchObject({
      slug: 'radio-pin',
      stationId: 'st_pin',
      name: 'Радио',
      phase: 'open',
      error: null,
    });

    updateStationDeletionPin('radio-pin', {
      phase: 'deleting',
      error: null,
      stationId: 'st_pin',
    });
    expect(getStationDeletionPin('radio-pin')?.phase).toBe('deleting');
    updateStationDeletionPin('radio-pin', {
      phase: 'error',
      error: 'Не удалось полностью удалить станцию',
    });
    expect(getStationDeletionPin('radio-pin')).toMatchObject({
      phase: 'error',
      error: 'Не удалось полностью удалить станцию',
      stationId: 'st_pin',
    });

    releaseFirst();
    releaseFirst();
    expect(isStationDeletionPinned('radio-pin')).toBe(true);
    releaseSecond();
    expect(isStationDeletionPinned('radio-pin')).toBe(false);
    expect(getStationDeletionPin('radio-pin')).toBeNull();
    expect(notifications).toBe(2);
    unsubscribe();
  });

  it('treats an in-flight DELETE as pinned even without an open dialog pin', () => {
    beginStationDeleting('radio-inflight');
    expect(isStationDeletionPinned('radio-inflight')).toBe(true);
    endStationDeleting('radio-inflight');
    expect(isStationDeletionPinned('radio-inflight')).toBe(false);
  });
});
