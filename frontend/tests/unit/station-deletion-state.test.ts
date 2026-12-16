import { describe, expect, it } from 'vitest';
import {
  beginStationDeleting,
  endStationDeleting,
  isStationDeleting,
  subscribeStationDeleting,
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
});
