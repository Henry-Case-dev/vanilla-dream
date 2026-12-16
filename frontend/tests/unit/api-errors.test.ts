import { afterEach, describe, expect, it, vi } from 'vitest';
import {
  ApiError,
  api,
  apiErrorDiagnosticIds,
  errorMessage,
} from '../../src/lib/api';
import {
  GENERIC_CREATE_STATION_FAILURE,
  describeCreateStationFailure,
} from '../../src/lib/create-station-error';

function jsonResponse(status: number, body: unknown, headers: Record<string, string> = {}): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'content-type': 'application/json', ...headers },
  });
}

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe('ApiError diagnostic metadata', () => {
  it('preserves error_id/correlation_id from detail and exposes them through errorMessage', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(jsonResponse(502, {
      detail: {
        code: 'station_provision_failed',
        message: 'Не удалось подготовить службы станции. Изменения отменены.',
        error_id: 'err_ab12cd34',
        correlation_id: 'req_1234abcd5678ef90',
        cancelled: true,
      },
    })));

    let caught: unknown;
    try {
      await api.stations.create({ name: 'Радио', slug: 'radio' });
    } catch (error) {
      caught = error;
    }
    expect(caught).toBeInstanceOf(ApiError);
    const apiError = caught as ApiError;
    expect(apiError.status).toBe(502);
    expect(apiError.code).toBe('station_provision_failed');
    expect(apiError.errorId).toBe('err_ab12cd34');
    expect(apiError.correlationId).toBe('req_1234abcd5678ef90');
    expect(apiError.diagnosticId).toBe('err_ab12cd34');
    expect(apiError.detail?.cancelled).toBe(true);
    expect(apiErrorDiagnosticIds(apiError)).toEqual(['err_ab12cd34', 'req_1234abcd5678ef90']);
    expect(errorMessage(apiError)).toContain('Не удалось подготовить службы станции.');
    expect(errorMessage(apiError)).toContain('err_ab12cd34');
  });

  it('reads error_id/correlation_id from headers and fields from detail', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(jsonResponse(409, {
      detail: {
        code: 'slug_taken',
        message: 'Этот адрес станции уже занят.',
        fields: { slug: 'Адрес уже используется.' },
      },
    }, {
      'x-error-id': 'err_header1',
      'x-correlation-id': 'req_header2',
    })));

    let caught: unknown;
    try {
      await api.stations.create({ name: 'Радио', slug: 'radio' });
    } catch (error) {
      caught = error;
    }
    const apiError = caught as ApiError;
    expect(apiError.errorId).toBe('err_header1');
    expect(apiError.correlationId).toBe('req_header2');
    expect(apiError.fields?.slug).toBe('Адрес уже используется.');
  });

  it('keeps constructor metadata sanitized and optional', () => {
    const plain = new ApiError(500, 'Ошибка', 'http_500');
    expect(plain.errorId).toBeNull();
    expect(plain.correlationId).toBeNull();
    expect(plain.diagnosticId).toBeNull();
    expect(errorMessage(plain)).toBe('Ошибка');
    expect(errorMessage(new Error('Traceback: /etc/secret stderr boom'))).toBe('Неизвестная ошибка');
    expect(errorMessage(new Error('request failed'))).toBe('Неизвестная ошибка');

    const withId = new ApiError(500, 'Ошибка', 'http_500', {
      errorId: ' err_test_1 ',
      correlationId: 'req_test_2',
    });
    expect(withId.errorId).toBe('err_test_1');
    expect(withId.diagnosticId).toBe('err_test_1');
    expect(apiErrorDiagnosticIds(withId)).toEqual(['err_test_1', 'req_test_2']);
  });
});

describe('create station failure classification', () => {
  it('shows a generic message with compact IDs for a system provisioning failure', () => {
    const failure = describeCreateStationFailure(new ApiError(
      502,
      'Не удалось подготовить службы станции. Изменения отменены. stderr: worker trace',
      'station_provision_failed',
      { errorId: 'err_ab12cd34', correlationId: 'req_1234abcd5678ef90' },
    ));
    expect(failure).toEqual({
      message: GENERIC_CREATE_STATION_FAILURE,
      ids: ['err_ab12cd34', 'req_1234abcd5678ef90'],
      slugTaken: false,
      slugField: false,
      systemic: true,
    });
    expect(failure.message).not.toContain('службы');
    expect(failure.message).not.toContain('stderr');
  });

  it('keeps 409 slug conflict specific and does not turn another 409 into a generic system error', () => {
    const slug = describeCreateStationFailure(new ApiError(
      409,
      'Этот адрес станции уже занят.',
      'slug_taken',
      { fields: { slug: 'Адрес уже используется.' } },
    ));
    expect(slug.slugTaken).toBe(true);
    expect(slug.slugField).toBe(true);
    expect(slug.systemic).toBe(false);
    expect(slug.message).toBe('Этот адрес станции уже занят.');

    const conflict = describeCreateStationFailure(new ApiError(
      409,
      'Состояние создания станции изменилось. Повторите попытку.',
      'station_publication_conflict',
    ));
    expect(conflict.slugTaken).toBe(false);
    expect(conflict.slugField).toBe(false);
    expect(conflict.systemic).toBe(false);
    expect(conflict.message).toBe('Состояние создания станции изменилось. Повторите попытку.');
  });

  it('keeps actionable validation/disk errors and maps network failures to the generic retry message', () => {
    const invalidSlug = describeCreateStationFailure(new ApiError(
      422,
      'Некорректный адрес станции.',
      'invalid_slug',
      { fields: { slug: 'Недопустимый адрес.' } },
    ));
    expect(invalidSlug.slugField).toBe(true);
    expect(invalidSlug.systemic).toBe(false);
    expect(invalidSlug.message).toBe('Некорректный адрес станции.');

    const disk = describeCreateStationFailure(new ApiError(
      507,
      'Недостаточно свободного места на диске для создания станции.',
      'insufficient_disk',
      { detail: { available_bytes: 100, free_bytes: 100 } },
    ));
    expect(disk.systemic).toBe(false);
    expect(disk.message).toContain('Недостаточно свободного места');

    const network = describeCreateStationFailure(new ApiError(
      0,
      'Нет связи с сервером. Проверьте подключение и повторите попытку.',
      'network',
    ));
    expect(network).toEqual({
      message: GENERIC_CREATE_STATION_FAILURE,
      ids: [],
      slugTaken: false,
      slugField: false,
      systemic: true,
    });

    const unexpected = describeCreateStationFailure(new Error('technical stderr trace'));
    expect(unexpected.message).toBe(GENERIC_CREATE_STATION_FAILURE);
    expect(unexpected.systemic).toBe(true);
    expect(unexpected.ids).toEqual([]);
  });
});
