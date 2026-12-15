import { describe, expect, it } from 'vitest';
import { compactDiagnosticIds, describeService } from '../../src/lib/service-diagnostics';
import type { ServiceInfo } from '../../src/lib/types';

function service(overrides: Partial<ServiceInfo> = {}): ServiceInfo {
  return {
    id: 'liquidsoap',
    unit: 'vanilla-dream-radio-liquidsoap.service',
    label: 'Liquidsoap',
    state: 'starting',
    stateLabel: 'Запускается',
    detail: 'systemctl is-active',
    lastStart: null,
    lastError: null,
    lastErrorId: null,
    lastErrorCorrelationId: null,
    ...overrides,
  };
}

describe('service diagnostics presentation', () => {
  it('combines compact error and correlation ids without duplicates', () => {
    expect(compactDiagnosticIds('err_1', 'req_2')).toBe('err_1 / req_2');
    expect(compactDiagnosticIds('err_1', 'err_1')).toBe('err_1');
    expect(compactDiagnosticIds(null, '')).toBeNull();
  });

  it('turns a stuck starting service into an error when the station reports an error', () => {
    const view = describeService(service(), {
      stationStatus: 'error',
      stationReason: 'engine_sync_failed',
      stationLastError: 'Не удалось запустить движок',
      stationLastErrorId: 'err_sync_1',
      stationLastErrorCorrelationId: 'req_sync_2',
    });
    expect(view.state).toBe('failed');
    expect(view.stateLabel).toBe('Ошибка');
    expect(view.errorText).toBe('Ошибка: Не удалось запустить движок');
    expect(view.idsText).toBe('err_sync_1 / req_sync_2');
  });

  it('turns a starting service into stopped when the station is stopped', () => {
    const view = describeService(service(), { stationStatus: 'off' });
    expect(view.state).toBe('inactive');
    expect(view.stateLabel).toBe('Остановлена');
  });

  it('keeps service-provided diagnostics and leaves absent ids empty', () => {
    const withIds = describeService(
      service({
        state: 'failed',
        stateLabel: 'Ошибка',
        lastError: 'Служба завершилась с ошибкой',
        lastErrorId: 'err_service_1',
        lastErrorCorrelationId: 'req_service_2',
      }),
    );
    expect(withIds.errorText).toBe('Ошибка: Служба завершилась с ошибкой');
    expect(withIds.idsText).toBe('err_service_1 / req_service_2');

    const legacy = describeService(service({ state: 'active', stateLabel: 'Работает' }));
    expect(legacy.errorText).toBeNull();
    expect(legacy.idsText).toBeNull();
  });
});
