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
    expect(operator.detail).toBe('Эфир остановлен. Запустите его, когда будете готовы.');
    expect(describeStationStatus('error', 'engine_unavailable', 'admin').detail).toBe(
      'Движок не отвечает. Проверьте службу.',
    );
    expect(describeStationStatus('error', 'engine_sync_failed', 'admin').detail).toBe(
      'Движок не принял очередь.',
    );
    expect(describeStationStatus('error', 'playback_stalled', 'admin').detail).toBe(
      'Эфир не подтвердил запуск трека.',
    );
    expect(describeStationStatus('no_music', 'no_source', 'admin').detail).toBe(
      'Нет доступной музыки для эфира.',
    );
    expect(describeStationStatus('on_air', 'stats_unavailable', 'admin').detail).toBe(
      'Нет данных о слушателях.',
    );
  });
});

describe('listener-facing status copy', () => {
  it('shows a friendly unavailable state instead of technical engine reasons', () => {
    for (const [status, reason] of [
      ['error', 'engine_sync_failed'],
      ['error', 'engine_unavailable'],
      ['error', 'playback_stalled'],
      ['error', 'mount_missing'],
      ['no_music', 'playback_stalled'],
      ['no_music', null],
      ['error', null],
    ] as const) {
      const listener = describeStationStatus(status, reason, 'public');
      expect(listener.label).toBe('Эфир временно недоступен');
      expect(listener.detail).toBe('Станция временно не вещает. Попробуйте послушать позже.');
      expect(listener.tone).toBe('error');
      expect(listener.isLive).toBe(false);
      expect(listener.isProblem).toBe(true);
      expect(listener.label).not.toContain('Очередь не передана движку');
      expect(listener.label).not.toContain('Движок недоступен');
      expect(listener.label).not.toContain('Эфир остановился');
    }
    expect(describeStationStatus('error', 'engine_sync_failed', 'public').shortLabel).toBe(
      'Недоступен',
    );
  });

  it('keeps listener-friendly off, starting, reconnecting and intentional silence states', () => {
    const off = describeStationStatus('off', 'stopped_by_owner', 'public');
    expect(off.label).toBe('Не в эфире');
    expect(off.shortLabel).toBe('Не в эфире');
    expect(off.detail).toContain('Вещание приостановлено');
    expect(off.tone).toBe('idle');

    const starting = describeStationStatus('starting', 'engine_starting', 'public');
    expect(starting.label).toBe('Эфир запускается…');
    expect(starting.tone).toBe('pending');

    const reconnecting = describeStationStatus('reconnecting', 'mount_missing', 'public');
    expect(reconnecting.label).toBe('Поток переподключается…');
    expect(reconnecting.tone).toBe('pending');

    for (const reason of ['library_empty', 'playlist_empty', 'playlist_exhausted']) {
      const silence = describeStationStatus('no_music', reason, 'public');
      expect(silence.label).toBe('Сейчас тихо');
      expect(silence.tone).toBe('idle');
    }
  });

  it('keeps technical diagnostics on the admin surface', () => {
    expect(describeStationStatus('error', 'engine_sync_failed', 'admin').label).toBe(
      'Очередь не передана движку',
    );
    expect(describeStationStatus('error', 'engine_unavailable', 'admin').label).toBe(
      'Движок недоступен',
    );
    expect(describeStationStatus('error', 'playback_stalled', 'admin').label).toContain(
      'остановился',
    );
    expect(describeStationStatus('error', null, 'admin').label).toBe('Ошибка эфира');
    expect(describeStationStatus('off', 'stopped_by_owner', 'admin').label).toBe(
      'Эфир остановлен',
    );
  });
});
