import {
  ApiError,
  getCsrfToken,
  handleUnauthorized,
  normalizeUploadResponse,
  stationAdminPath,
} from './api';
import type { UploadResponse } from './types';
import { formatBytes } from './format';
import { safeErrorText } from './error-text';

export interface UploadHandle {
  promise: Promise<UploadResponse>;
  abort: () => void;
}

interface UploadOptions {
  batchId?: string | null;
  stationSlug?: string | null;
  onProgress?: (percent: number) => void;
}

/**
 * Загрузка файла через XHR — нужен реальный прогресс отправки.
 * Cookie сессии отправляется автоматически (same-origin), CSRF — заголовком.
 * Все файлы одной операции делят batch_id: сервер возвращает его в каждом ответе.
 */
export function uploadTrack(file: File, options: UploadOptions = {}): UploadHandle {
  const xhr = new XMLHttpRequest();
  const promise = new Promise<UploadResponse>((resolve, reject) => {
    const form = new FormData();
    form.append('file', file, file.name);
    if (options.batchId) form.append('batch_id', options.batchId);

    xhr.open('POST', stationAdminPath('/tracks/upload', options.stationSlug ?? null), true);
    xhr.withCredentials = true;
    const token = getCsrfToken();
    if (token) xhr.setRequestHeader('X-CSRF-Token', token);
    xhr.setRequestHeader('Accept', 'application/json');

    xhr.upload.onprogress = (event) => {
      if (!event.lengthComputable) return;
      const percent = Math.min(100, Math.round((event.loaded / event.total) * 100));
      options.onProgress?.(percent);
    };

    xhr.onload = () => {
      if (xhr.status >= 200 && xhr.status < 300) {
        try {
          resolve(normalizeUploadResponse(parseBody(xhr.responseText)));
        } catch (error) {
          reject(error);
        }
        return;
      }
      reject(buildUploadError(xhr.status, xhr.responseText, xhr.status === 401));
    };

    xhr.onerror = () => {
      reject(new ApiError(0, 'Нет связи с сервером во время загрузки файла', 'network'));
    };

    xhr.onabort = () => {
      reject(new ApiError(0, 'Загрузка отменена', 'aborted'));
    };

    xhr.send(form);
  });

  return {
    promise,
    abort: () => xhr.abort(),
  };
}

function parseBody(text: string): unknown {
  if (!text) return null;
  try {
    return JSON.parse(text);
  } catch {
    return null;
  }
}

function asFiniteNumber(value: unknown): number | null {
  return typeof value === 'number' && Number.isFinite(value) ? value : null;
}

/**
 * Build a typed error from an upload response. Space denials keep the
 * structured detail (available/requested/floor bytes) and always mention the
 * concrete available upload volume to the user.
 */
export function buildUploadError(
  status: number,
  responseText: string,
  unauthorized = false,
): ApiError {
  let message = '';
  let code = `http_${status}`;
  let detail: Record<string, unknown> | null = null;
  if (unauthorized) handleUnauthorized();
  const body = parseBody(responseText);
  if (body && typeof body === 'object' && 'detail' in body) {
    const rawDetail = (body as { detail: unknown }).detail;
    if (rawDetail && typeof rawDetail === 'object') {
      const record = rawDetail as Record<string, unknown>;
      detail = record;
      if (typeof record.message === 'string' && record.message.trim()) {
        const safe = safeErrorText(record.message);
        message = safe && safe !== 'Неизвестная ошибка' ? safe : 'Неизвестная ошибка';
      }
      if (typeof record.code === 'string') code = record.code;
    } else if (typeof rawDetail === 'string' && rawDetail.trim()) {
      const safe = safeErrorText(rawDetail);
      message = safe && safe !== 'Неизвестная ошибка' ? safe : 'Неизвестная ошибка';
    }
  }

  const available =
    asFiniteNumber(detail?.available_bytes) ?? asFiniteNumber(detail?.availableBytes);
  const isSpaceCode =
    code === 'not_enough_space' ||
    code === 'insufficient_space' ||
    code === 'insufficient_disk' ||
    code === 'export_not_enough_space';
  if (available !== null && available >= 0 && (status === 507 || isSpaceCode)) {
    if (!message.includes('Доступно для загрузки')) {
      const base = message.trim()
        ? `${message.trim().replace(/\.+$/, '')}.`
        : 'Недостаточно свободного места на диске.';
      message = `${base} Доступно для загрузки: ${formatBytes(available)}.`;
    }
  }

  if (!message) {
    if (status === 413) {
      message = 'Файл больше допустимого размера';
    } else if (status === 415) {
      message = 'Формат файла не поддерживается';
    } else if (status === 401) {
      message = 'Сессия истекла — войдите заново';
    } else if (status === 422) {
      message = 'Файл повреждён или не читается';
    } else if (status === 507) {
      message = 'Недостаточно свободного места на сервере';
    } else if (status >= 500) {
      message = 'Сервер не смог принять файл';
    } else {
      message = 'Не удалось загрузить файл';
    }
  }

  return new ApiError(status, message, code, { detail });
}

export const UPLOAD_ACCEPT = '.mp3,.flac,.ogg,.m4a,audio/mpeg,audio/flac,audio/ogg,audio/mp4';

export function isAcceptedAudioFile(file: File): boolean {
  const name = file.name.toLowerCase();
  if (/\.(mp3|flac|ogg|m4a)$/.test(name)) return true;
  return ['audio/mpeg', 'audio/flac', 'audio/ogg', 'audio/mp4', 'audio/x-m4a', 'audio/mp3'].includes(file.type);
}
