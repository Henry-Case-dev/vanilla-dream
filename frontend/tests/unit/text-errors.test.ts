import { describe, expect, it } from 'vitest';
import { applyErrorText } from '../../src/components/ApplyOutcomeNotice';
import { errorMessage } from '../../src/lib/api';
import { safeErrorText, unknownErrorText } from '../../src/lib/error-text';
import { describeService } from '../../src/lib/service-diagnostics';
import type { ServiceInfo } from '../../src/lib/types';

function service(overrides: Partial<ServiceInfo> = {}): ServiceInfo {
  return {
    id: 'liquidsoap',
    unit: 'vanilla-dream-radio-liquidsoap.service',
    label: 'Liquidsoap',
    state: 'failed',
    stateLabel: 'Ошибка',
    detail: '',
    lastStart: null,
    lastError: null,
    lastErrorId: null,
    lastErrorCorrelationId: null,
    ...overrides,
  };
}

describe('POLISH-16 text and error boundary', () => {
  it('accepts short human causes and hides raw technical strings', () => {
    expect(safeErrorText('Движок не принял очередь.')).toBe('Движок не принял очередь.');
    expect(safeErrorText('Сервер не отвечает. Проверьте подключение.')).toBe(
      'Сервер не отвечает. Проверьте подключение.',
    );
    expect(safeErrorText('Traceback (most recent call last): /etc/secret')).toBe(
      'Неизвестная ошибка',
    );
    expect(safeErrorText('permission denied')).toBe('Неизвестная ошибка');
    expect(safeErrorText('RAW STDERR /etc/path')).toBe('Неизвестная ошибка');
    expect(safeErrorText('')).toBeNull();
    expect(unknownErrorText('err_1')).toBe('Неизвестная ошибка (ID: err_1)');
  });

  it('maps known apply codes and never renders an unknown raw code', () => {
    expect(applyErrorText('unreachable')).toBe('служба станции недоступна');
    expect(applyErrorText('engine_unavailable')).toBe('движок недоступен');
    expect(applyErrorText('raw_stderr secret /etc/path')).toBe(
      'Не удалось применить настройки',
    );
    expect(applyErrorText('Станция на техническом обслуживании. Применение отложено.')).toBe(
      'Станция на техническом обслуживании. Применение отложено.',
    );
    expect(applyErrorText('Stderr: /etc/secret raw')).toBe(
      'Не удалось применить настройки',
    );
    expect(applyErrorText(null)).toBe('причина не указана');
  });

  it('never exposes arbitrary exception messages through errorMessage', () => {
    expect(errorMessage(new Error('OSError: /etc/secret'))).toBe('Неизвестная ошибка');
    expect(errorMessage('raw string')).toBe('Неизвестная ошибка');
  });

  it('service diagnostics sanitize raw backend last_error but keep IDs', () => {
    const view = describeService(
      service({
        lastError: 'Traceback /etc/secret',
        lastErrorId: 'err_raw',
        lastErrorCorrelationId: 'req_raw',
      }),
    );
    expect(view.errorText).toBe('Ошибка: Неизвестная ошибка');
    expect(view.errorText).not.toContain('Traceback');
    expect(view.errorText).not.toContain('/etc/secret');
    expect(view.idsText).toBe('err_raw / req_raw');
  });
});
