import { ApiError, apiErrorDiagnosticIds } from './api';

export const GENERIC_CREATE_STATION_FAILURE =
  'Не удалось создать радио. Повторите попытку.';

export interface CreateStationFailure {
  message: string;
  /** Компактные ID для диагностики: error_id и/или correlation_id. */
  ids: string[];
  slugTaken: boolean;
  slugField: boolean;
  systemic: boolean;
}

function hasSlugField(error: ApiError): boolean {
  return Boolean(error.fields && typeof error.fields.slug === 'string' && error.fields.slug);
}

function isSlugConflict(error: ApiError): boolean {
  if (error.status !== 409) return false;
  if (error.code === 'slug_taken' || error.code === 'slug_reserved') return true;
  if (error.code === 'station_publication_conflict' || error.code === 'revision_conflict') {
    return false;
  }
  if (hasSlugField(error)) return true;
  // Совместимость со старым ответом без code/fields: конфликт адреса/slug,
  // но не конфликт состояния/публикации/идемпотентности.
  return /(адрес|slug)/i.test(error.message)
    && !/(состоян|публикац|idempotency|идемпотент|идентичн)/i.test(error.message);
}

function isSlugValidationError(error: ApiError): boolean {
  if (error.status !== 422 && error.status !== 400) return false;
  if (error.code === 'invalid_slug' || error.code === 'slug_reserved' || error.code === 'slug_taken') {
    return true;
  }
  if (hasSlugField(error)) return true;
  return /адрес|slug/i.test(error.message);
}

/** Классифицирует ошибку создания станции для диалога без технических деталей. */
export function describeCreateStationFailure(error: unknown): CreateStationFailure {
  if (error instanceof ApiError) {
    const ids = apiErrorDiagnosticIds(error);
    const base = {
      ids,
      slugTaken: false,
      slugField: false,
      systemic: false,
    };

    if (error.status === 409) {
      if (isSlugConflict(error)) {
        return {
          ...base,
          message: error.message || 'Адрес уже занят',
          slugTaken: true,
          slugField: true,
        };
      }
      return {
        ...base,
        message: error.message || 'Конфликт данных. Повторите попытку.',
      };
    }

    if (isSlugValidationError(error)) {
      return {
        ...base,
        message: error.message || 'Проверьте адрес станции.',
        slugField: true,
      };
    }

    if (error.status === 507 || error.code === 'insufficient_disk') {
      return {
        ...base,
        message: error.message || 'Недостаточно свободного места на диске для создания станции.',
      };
    }

    if (
      error.status >= 500 ||
      error.status === 0 ||
      error.code === 'network' ||
      error.code === 'internal_error' ||
      error.code.startsWith('station_') && error.status !== 409
    ) {
      return {
        ...base,
        message: GENERIC_CREATE_STATION_FAILURE,
        systemic: true,
      };
    }

    return {
      ...base,
      message: error.message || 'Не удалось создать радио. Повторите попытку.',
    };
  }

  if (error instanceof DOMException && error.name === 'AbortError') {
    return {
      message: 'Запрос отменён',
      ids: [],
      slugTaken: false,
      slugField: false,
      systemic: false,
    };
  }

  return {
    message: GENERIC_CREATE_STATION_FAILURE,
    ids: [],
    slugTaken: false,
    slugField: false,
    systemic: true,
  };
}
