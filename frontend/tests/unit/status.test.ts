import { describe, expect, it } from 'vitest';
import { describeStationStatus } from '../../src/lib/status';

describe('station status copy', () => {
  it('never promises a play button that is unavailable while the station is off', () => {
    const listener = describeStationStatus('off', 'stopped_by_owner', 'public');
    expect(listener.detail).toBe(
      'Вещание приостановлено. Эфир вернётся после запуска станцией.',
    );
    expect(listener.detail).not.toContain('Слушать эфир');
  });

  it('keeps the operator instruction on the admin surface', () => {
    const operator = describeStationStatus('off', 'stopped_by_owner', 'admin');
    expect(operator.detail).toContain(
      'Запустите эфир кнопкой в нижней панели',
    );
  });
});
