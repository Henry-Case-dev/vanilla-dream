import type { BulkDeleteResult, DeleteMode, DeleteTrackResult } from './types';

export type TrackDeleteOutcomeState =
  | 'removed'
  | 'shared_preserved'
  | 'pending'
  | 'unconfirmed'
  | 'not_removed';

export interface TrackDeleteOutcome {
  state: TrackDeleteOutcomeState;
  title: string;
  detail: string;
  reason: string | null;
  toastKind: 'success' | 'info' | 'error';
  toastMessage: string;
  /** Можно закрывать диалог сразу: результат окончательный и успешный. */
  closeDialog: boolean;
  /** Данные станции изменились и требуют инвалидации. */
  refresh: boolean;
  /** Имеет смысл предложить повторную попытку из диалога. */
  retryable: boolean;
}

const PENDING_REASON_LABELS: Record<string, string> = {
  current_track: 'Файл используется в текущем эфире',
  current: 'Файл используется в текущем эфире',
  playing: 'Файл используется в текущем эфире',
  on_air: 'Файл используется в текущем эфире',
  after_current: 'Файл удалится после завершения текущего трека',
  after_current_track: 'Файл удалится после завершения текущего трека',
  after: 'Файл удалится после завершения текущего трека',
  queue_sync: 'Движок ещё не подтвердил обновлённую очередь',
  queue_unresolved: 'Движок ещё не подтвердил обновлённую очередь',
  queue_sync_failed: 'Движок ещё не подтвердил обновлённую очередь',
  queue_sync_unresolved: 'Движок ещё не подтвердил обновлённую очередь',
  engine_sync: 'Движок ещё не подтвердил обновлённую очередь',
  engine_sync_failed: 'Движок ещё не подтвердил обновлённую очередь',
  engine_sync_pending: 'Движок ещё не подтвердил обновлённую очередь',
  engine_not_synced: 'Движок ещё не подтвердил обновлённую очередь',
  engine_starting: 'Движок запускается и подтвердит очередь автоматически',
  sync_pending: 'Движок ещё не подтвердил обновлённую очередь',
  sync_unresolved: 'Движок ещё не подтвердил обновлённую очередь',
  future_positions: 'Трек ещё есть в будущей очереди или плейлисте',
  future_queue: 'Трек ещё есть в будущей очереди или плейлисте',
  next_positions: 'Трек ещё есть в будущей очереди или плейлисте',
  queue: 'Трек ещё есть в будущей очереди или плейлисте',
  queued: 'Трек ещё есть в будущей очереди или плейлисте',
  in_queue: 'Трек ещё есть в будущей очереди или плейлисте',
  file_hold: 'Файл ещё удерживается движком или открытым воспроизведением',
  file_in_use: 'Файл ещё удерживается движком или открытым воспроизведением',
  hold: 'Файл ещё удерживается движком или открытым воспроизведением',
  retained: 'Файл ещё удерживается движком или открытым воспроизведением',
  retained_in_use: 'Заменённая версия файла ещё используется',
  leased: 'Файл ещё удерживается движком или открытым воспроизведением',
  open_handle: 'Файл ещё удерживается движком или открытым воспроизведением',
  export_active: 'Файл включён в незавершённый экспорт',
  cleanup_failed: 'Не удалось удалить файл с диска; повторите очистку',
  unlink_failed: 'Не удалось удалить файл с диска; повторите очистку',
  cover_cleanup_failed: 'Не удалось удалить обложку трека; повторите очистку',
  purge_failed: 'Не удалось удалить файл с диска; повторите очистку',
  skip_failed: 'Не удалось переключить движок с текущего трека; повторите удаление',
  path_outside_library:
    'Файл находится вне каталога медиатеки — автоматическое удаление невозможно',
  pending_delete: 'Файл ожидает очистки',
  cleanup_pending: 'Ожидается завершение очистки файла',
};

/** Человекочитаемая причина ожидания удаления; неизвестное значение сохраняем честно. */
export function pendingReasonLabel(reason: string | null | undefined): string | null {
  if (!reason) return null;
  const trimmed = reason.trim();
  if (!trimmed) return null;
  const key = trimmed.toLowerCase().replace(/[\s-]+/g, '_');
  const mapped = PENDING_REASON_LABELS[key];
  if (mapped) return mapped;
  return trimmed;
}

const joinParts = (...parts: Array<string | null | undefined>) =>
  parts.filter((part): part is string => Boolean(part && part.trim())).join(' ');

export function describeTrackDeleteResult(
  result: DeleteTrackResult,
  context: { mode?: DeleteMode | null; wasCurrent?: boolean } = {},
): TrackDeleteOutcome {
  const reason = pendingReasonLabel(result.pendingReason);
  const skippedNote = result.skipped ? 'Эфир переключён на следующий доступный трек.' : '';

  if (result.deleted && result.fileRemoved && !result.sharedFile) {
    return {
      state: 'removed',
      title: 'Удалён с диска',
      detail: joinParts(
        'Трек удалён с диска и исключён из медиатеки, плейлистов и очереди.',
        skippedNote,
      ),
      reason: null,
      toastKind: 'success',
      toastMessage: joinParts('Удалён с диска: трек исключён из медиатеки и плейлистов.', skippedNote),
      closeDialog: true,
      refresh: true,
      retryable: false,
    };
  }

  if (result.deleted && result.sharedFile) {
    return {
      state: 'shared_preserved',
      title: 'Исключён из медиатеки',
      detail: joinParts(
        'Трек исключён из медиатеки, плейлистов и очереди.',
        'Общий файл сохранён: он используется другим треком.',
        skippedNote,
      ),
      reason: 'Общий файл используется другим треком',
      toastKind: 'success',
      toastMessage: joinParts(
        'Исключён из медиатеки: общий файл сохранён (используется другим треком).',
        skippedNote,
      ),
      closeDialog: true,
      refresh: true,
      retryable: false,
    };
  }

  if (result.pending) {
    const effectiveReason =
      reason ??
      (context.mode === 'after'
        ? 'Файл удалится после завершения текущего трека'
        : context.wasCurrent
          ? 'Файл ещё используется в эфире'
          : 'Движок ещё не подтвердил освобождение файла');
    return {
      state: 'pending',
      title: 'Ожидает удаления',
      detail: joinParts(
        'Трек исключён из медиатеки и плейлистов, но файл ещё не удалён с диска.',
        skippedNote,
        'Файл удалится после освобождения движком.',
      ),
      reason: effectiveReason,
      toastKind: 'info',
      toastMessage: joinParts(
        'Ожидает удаления: файл ещё на диске.',
        skippedNote,
        `Причина: ${effectiveReason}.`,
      ),
      closeDialog: false,
      refresh: true,
      retryable: false,
    };
  }

  if (result.deleted && !result.fileRemoved) {
    return {
      state: 'unconfirmed',
      title: 'Удаление файла не подтверждено',
      detail: joinParts(
        'Трек исключён из медиатеки, но сервер не подтвердил, что файл удалён с диска.',
        skippedNote,
        'Обновите список и повторите очистку.',
      ),
      reason: reason ?? 'Файл ещё может находиться на диске',
      toastKind: 'info',
      toastMessage: joinParts(
        'Удаление файла не подтверждено: проверьте список и повторите попытку.',
        skippedNote,
      ),
      closeDialog: false,
      refresh: true,
      retryable: true,
    };
  }

  if (result.skipped) {
    return {
      state: 'not_removed',
      title: 'Трек не удалён',
      detail: joinParts(
        'Эфир переключён на следующий доступный трек, но сервер не подтвердил удаление файла.',
        'Повторите попытку.',
      ),
      reason: reason ?? 'Удаление не подтверждено сервером',
      toastKind: 'info',
      toastMessage: joinParts(
        'Трек не удалён: эфир переключён, но удаление файла не подтверждено.',
      ),
      closeDialog: false,
      refresh: true,
      retryable: true,
    };
  }

  return {
    state: 'not_removed',
    title: 'Трек не удалён',
    detail: joinParts(
      'Сервер не подтвердил удаление файла с диска.',
      'Повторите попытку или обновите список.',
    ),
    reason: reason ?? 'Удаление не подтверждено сервером',
    toastKind: 'error',
    toastMessage: 'Трек не удалён: файл не подтверждён на диске.',
    closeDialog: false,
    refresh: true,
    retryable: true,
  };
}

/* ------------------------------------------------------------------ */
/* Ошибки удаления, случившиеся уже после исключения из медиатеки      */
/* ------------------------------------------------------------------ */

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

function readStringMap(value: unknown): Record<string, string> {
  const out: Record<string, string> = {};
  if (!isRecord(value)) return out;
  for (const [id, item] of Object.entries(value)) {
    if (typeof item === 'string' && item.trim()) out[id] = item;
  }
  return out;
}

function readBoolMap(value: unknown): Record<string, boolean> {
  const out: Record<string, boolean> = {};
  if (!isRecord(value)) return out;
  for (const [id, item] of Object.entries(value)) {
    if (typeof item === 'boolean') out[id] = item;
    else if (typeof item === 'number') out[id] = item !== 0;
    else if (typeof item === 'string') out[id] = item === '1' || item.toLowerCase() === 'true';
  }
  return out;
}

function uniqueStrings(values: unknown[]): string[] {
  const seen = new Set<string>();
  const out: string[] = [];
  for (const raw of values) {
    if (typeof raw !== 'string') continue;
    const id = raw.trim();
    if (!id || seen.has(id)) continue;
    seen.add(id);
    out.push(id);
  }
  return out;
}

export interface PendingDeleteDetail {
  trackIds: string[];
  pendingReasons: Record<string, string>;
  fileRemovedByTrack: Record<string, boolean>;
  sharedFiles: Record<string, boolean>;
  reason: string | null;
  reasonCode: string | null;
  mode: DeleteMode | null;
  skipped: boolean;
  current: string[];
}

/** Разбирает structured detail ошибки DELETE, когда трек уже excluded. */
export function parsePendingDeleteDetail(
  detail: Record<string, unknown> | null | undefined,
): PendingDeleteDetail | null {
  if (!detail) return null;
  const pendingRaw = detail.pending;
  const pendingBool = pendingRaw === true;
  const pendingList = Array.isArray(pendingRaw) ? uniqueStrings(pendingRaw) : [];
  const markedList = Array.isArray(detail.marked) ? uniqueStrings(detail.marked) : [];
  const trackIdRaw = detail.track_id ?? detail.trackId;
  const trackIds = uniqueStrings([
    ...(typeof trackIdRaw === 'string' ? [trackIdRaw] : []),
    ...pendingList,
    ...markedList,
  ]);
  const pendingReasons = readStringMap(detail.pending_reasons ?? detail.pendingReasons);
  const fileRemovedByTrack = readBoolMap(detail.file_removed ?? detail.fileRemoved);
  const sharedFiles = readBoolMap(detail.shared_files ?? detail.sharedFiles);
  const scalarReasonRaw = detail.pending_reason ?? detail.pendingReason;
  const scalarCodeRaw = detail.pending_reason_code ?? detail.pendingReasonCode;
  const reasonCode =
    typeof scalarCodeRaw === 'string' && scalarCodeRaw.trim()
      ? scalarCodeRaw
      : typeof scalarReasonRaw === 'string' && /^[a-z0-9_ -]+$/i.test(scalarReasonRaw.trim())
        ? scalarReasonRaw
        : null;
  const reason = pendingReasonLabel(reasonCode) ??
    (typeof scalarReasonRaw === 'string' ? pendingReasonLabel(scalarReasonRaw) : null);
  const mode =
    detail.mode === 'now' ? 'now' : detail.mode === 'after' ? 'after' : null;
  const skipped = detail.skipped === true;
  const currentRaw = Array.isArray(detail.current)
    ? uniqueStrings(detail.current)
    : typeof detail.current === 'string'
      ? [detail.current]
      : [];
  const hasPending =
    pendingBool ||
    pendingList.length > 0 ||
    markedList.length > 0 ||
    Object.keys(pendingReasons).length > 0;
  if (!hasPending) return null;
  return {
    trackIds,
    pendingReasons,
    fileRemovedByTrack,
    sharedFiles,
    reason,
    reasonCode,
    mode,
    skipped,
    current: currentRaw,
  };
}

export interface TrackDeleteFailureInput {
  status?: number | null;
  code?: string | null;
  message?: string | null;
  detail?: Record<string, unknown> | null;
  mode?: DeleteMode | null;
  wasCurrent?: boolean;
  trackId?: string | null;
}

function isSyncDeleteErrorCode(code: string): boolean {
  return (
    code === 'engine_sync_failed' ||
    code === 'engine_starting' ||
    code === 'queue_sync_failed' ||
    code === 'skip_failed' ||
    code.includes('engine_sync') ||
    code.includes('queue_sync')
  );
}

/** Честный pending-итог для 409/502/skip ошибки после пометки pending_delete. */
export function describeTrackDeleteFailure(
  input: TrackDeleteFailureInput,
): TrackDeleteOutcome | null {
  const status = input.status ?? 0;
  const codeRaw = String(input.code ?? '');
  const code = codeRaw.toLowerCase();
  const syncRelated = isSyncDeleteErrorCode(code);
  const parsed = parsePendingDeleteDetail(input.detail);
  const recognized =
    parsed !== null ||
    (syncRelated && (status === 409 || status === 502 || status === 503 || status >= 500));
  if (!recognized) return null;

  const trackId = input.trackId ?? null;
  const mappedReason = trackId ? parsed?.pendingReasons[trackId] : undefined;
  const codeReason = pendingReasonLabel(codeRaw);
  const starting = code === 'engine_starting';
  const reason =
    (starting ? pendingReasonLabel('engine_starting') : null) ??
    pendingReasonLabel(mappedReason) ??
    parsed?.reason ??
    codeReason ??
    pendingReasonLabel('queue_sync_failed') ??
    'Ожидает подтверждения движка';
  const skipped = parsed?.skipped ?? false;
  const detail = joinParts(
    'Трек исключён из медиатеки, ожидает удаления после подтверждения движка.',
    starting ? 'Движок запускается — очередь подтвердится автоматически.' : null,
    skipped ? 'Эфир переключён на следующий доступный трек.' : null,
  );
  return {
    state: 'pending',
    title: 'Ожидает удаления',
    detail,
    reason,
    toastKind: 'info',
    toastMessage: joinParts(
      'Трек исключён из медиатеки, ожидает удаления после подтверждения движка.',
      reason ? `Причина: ${reason}.` : null,
    ),
    closeDialog: false,
    refresh: true,
    retryable: true,
  };
}

/* ------------------------------------------------------------------ */
/* Массовое удаление                                                    */
/* ------------------------------------------------------------------ */

export type BulkDeleteItemState =
  | 'removed'
  | 'shared_preserved'
  | 'pending'
  | 'unconfirmed'
  | 'not_found'
  | 'not_removed';

export interface BulkDeleteTrackItem {
  id: string;
  state: BulkDeleteItemState;
  reason: string | null;
  fileRemoved: boolean | null;
}

export interface BulkDeleteSummary {
  requested: number;
  /** Уникальные треки, которые сервер исключил из медиатеки. */
  marked: number;
  /** Физически удалённые с диска (не пересекается с pending/shared). */
  purged: number;
  /** Исключены из медиатеки, но общий файл намеренно сохранён. */
  sharedPreserved: number;
  /** Строка исключена, но файл на диске не подтверждён. */
  unconfirmed: number;
  /** Ожидающие физического удаления (без уже удалённых). */
  pending: number;
  notFound: number;
  /** Сколько из обработанных треков были текущими в эфире (подмножество). */
  current: number;
  skipped: boolean;
  pendingReason: string | null;
  pendingReasons: Record<string, string>;
  items: BulkDeleteTrackItem[];
  allRemoved: boolean;
  /** Для ошибки с уже исключёнными треками: повтор безопасен и нужен. */
  retryable: boolean;
  toastKind: 'success' | 'info' | 'error';
  toastMessage: string;
}

export function bulkDeleteItemStateLabel(state: BulkDeleteItemState): string {
  switch (state) {
    case 'removed':
      return 'Удалён с диска';
    case 'shared_preserved':
      return 'Исключён, общий файл сохранён';
    case 'pending':
      return 'Ожидает удаления';
    case 'unconfirmed':
      return 'Файл не подтверждён на диске';
    case 'not_found':
      return 'Не найден';
    default:
      return 'Не удалён';
  }
}

/** Сводит пересекающиеся массивы ответа bulk-delete без двойного учёта. */
export function summarizeBulkDelete(
  result: BulkDeleteResult,
  requestedIds: string[],
): BulkDeleteSummary {
  const unique = (items: string[]) => {
    const seen = new Set<string>();
    const out: string[] = [];
    for (const raw of items) {
      const id = String(raw ?? '').trim();
      if (!id || seen.has(id)) continue;
      seen.add(id);
      out.push(id);
    }
    return out;
  };
  const requested = unique(requestedIds);
  const notFoundIds = unique(result.notFound);
  const notFoundSet = new Set(notFoundIds);
  const markedIds = unique(result.marked);
  const purgedInput = unique(result.purged);
  const pendingInput = unique(result.pending);
  const deletedLegacy = unique(result.deleted);
  // Старый backend возвращал deleted=marked одновременно с pending=marked;
  // физически удалёнными считаем только purged (или deleted без pending).
  const purgedCandidates =
    purgedInput.length > 0
      ? purgedInput
      : pendingInput.length === 0
        ? deletedLegacy
        : [];
  const attempted = new Set<string>();
  for (const id of [...markedIds, ...purgedCandidates, ...pendingInput]) {
    if (notFoundSet.has(id)) continue;
    attempted.add(id);
  }
  const rowPurgedSet = new Set(purgedCandidates.filter((id) => attempted.has(id)));
  const pendingSet = new Set<string>();
  for (const id of pendingInput) {
    if (attempted.has(id) && !rowPurgedSet.has(id)) pendingSet.add(id);
  }
  // Помеченные, но не подтверждённые физически, честно относятся к ожидающим.
  for (const id of attempted) {
    if (!rowPurgedSet.has(id)) pendingSet.add(id);
  }
  const currentSet = new Set(unique(result.current).filter((id) => attempted.has(id)));
  const reasonMap = result.pendingReasons ?? {};
  const fileRemovedMap = result.fileRemovedByTrack ?? {};
  const sharedMap = result.sharedFiles ?? {};
  const scalarPendingReason = pendingReasonLabel(result.pendingReason);

  const fallbackReason = (id: string): string => {
    if (currentSet.has(id)) {
      return result.mode === 'after'
        ? 'Файл удалится после завершения текущего трека'
        : 'Файл используется в текущем эфире';
    }
    return 'Движок ещё не подтвердил освобождение файлов';
  };
  const resolvedReasonFor = (id: string): string | null => {
    if (!pendingSet.has(id)) return null;
    return (
      pendingReasonLabel(reasonMap[id]) ??
      scalarPendingReason ??
      fallbackReason(id)
    );
  };
  const normalizedReasons: Record<string, string> = {};
  for (const id of pendingSet) {
    const reason = resolvedReasonFor(id);
    if (reason) normalizedReasons[id] = reason;
  }

  const sharedPreservedSet = new Set<string>();
  const unconfirmedSet = new Set<string>();
  for (const id of rowPurgedSet) {
    if (sharedMap[id] === true) {
      sharedPreservedSet.add(id);
      continue;
    }
    if (Object.prototype.hasOwnProperty.call(fileRemovedMap, id) && fileRemovedMap[id] === false) {
      unconfirmedSet.add(id);
    }
  }
  const purgedSet = new Set<string>();
  for (const id of rowPurgedSet) {
    if (!sharedPreservedSet.has(id) && !unconfirmedSet.has(id)) purgedSet.add(id);
  }

  const items: BulkDeleteTrackItem[] = [];
  const considered = unique([...requested, ...notFoundIds, ...attempted]);
  for (const id of considered) {
    if (notFoundSet.has(id)) {
      items.push({ id, state: 'not_found', reason: null, fileRemoved: null });
      continue;
    }
    if (!attempted.has(id)) continue;
    if (pendingSet.has(id)) {
      items.push({
        id,
        state: 'pending',
        reason: normalizedReasons[id] ?? fallbackReason(id),
        fileRemoved: fileRemovedMap[id] ?? null,
      });
    } else if (sharedPreservedSet.has(id)) {
      items.push({
        id,
        state: 'shared_preserved',
        reason: 'Общий файл сохранён — используется другим треком',
        fileRemoved: fileRemovedMap[id] ?? false,
      });
    } else if (unconfirmedSet.has(id)) {
      items.push({
        id,
        state: 'unconfirmed',
        reason: 'Сервер не подтвердил удаление файла с диска',
        fileRemoved: false,
      });
    } else if (purgedSet.has(id)) {
      items.push({
        id,
        state: 'removed',
        reason: null,
        fileRemoved: fileRemovedMap[id] ?? true,
      });
    } else {
      items.push({ id, state: 'not_removed', reason: null, fileRemoved: null });
    }
  }

  // Совместимость: если map причин нет, используем старое скалярное поле.
  const pendingReasonValues = Array.from(
    new Set(Object.values(normalizedReasons).filter(Boolean)),
  );
  const pendingReason =
    pendingSet.size > 0
      ? pendingReasonValues.length > 0
        ? pendingReasonValues.join('; ')
        : scalarPendingReason ?? 'Движок ещё не подтвердил освобождение файлов'
      : null;

  const marked = attempted.size;
  const purged = purgedSet.size;
  const sharedPreserved = sharedPreservedSet.size;
  const unconfirmed = unconfirmedSet.size;
  const pending = pendingSet.size;
  const notFound = notFoundIds.length;
  const current = currentSet.size;
  const allRemoved =
    requested.length > 0 &&
    marked === requested.length &&
    purged === requested.length &&
    pending === 0 &&
    sharedPreserved === 0 &&
    unconfirmed === 0 &&
    notFound === 0;

  const parts: string[] = [];
  if (purged > 0) parts.push(`Удалено с диска: ${purged}`);
  if (sharedPreserved > 0) parts.push(`Исключено из медиатеки, общий файл сохранён: ${sharedPreserved}`);
  if (pending > 0) parts.push(`Ожидает удаления: ${pending}`);
  if (unconfirmed > 0) parts.push(`Файл не подтверждён на диске: ${unconfirmed}`);
  if (notFound > 0) parts.push(`Не найдено: ${notFound}`);
  if (result.skipped) parts.push('Эфир переключён на следующий трек');
  if (pending > 0 && pendingReason) parts.push(`Причина: ${pendingReason}`);
  if (parts.length === 0) parts.push('Ничего не удалено');

  const toastKind: BulkDeleteSummary['toastKind'] =
    allRemoved
      ? 'success'
      : marked === 0 && notFound > 0
        ? 'error'
        : purged === 0 && pending === 0 && sharedPreserved === 0 && unconfirmed === 0
          ? 'error'
          : 'info';

  return {
    requested: requested.length,
    marked,
    purged,
    sharedPreserved,
    unconfirmed,
    pending,
    notFound,
    current,
    skipped: result.skipped,
    pendingReason,
    pendingReasons: normalizedReasons,
    items,
    allRemoved,
    retryable: false,
    toastKind,
    toastMessage: parts.join(' · '),
  };
}

export interface BulkDeleteFailureInput {
  detail?: Record<string, unknown> | null;
  status?: number | null;
  code?: string | null;
  message?: string | null;
  mode?: DeleteMode | null;
  requestedIds: string[];
}

/** Итог массовой ошибки, когда сервер уже исключил треки из медиатеки. */
export function summarizeBulkDeleteFailure(
  input: BulkDeleteFailureInput,
): BulkDeleteSummary | null {
  const status = input.status ?? 0;
  const codeRaw = String(input.code ?? '');
  const code = codeRaw.toLowerCase();
  const syncRelated = isSyncDeleteErrorCode(code);
  const parsed = parsePendingDeleteDetail(input.detail);
  const recognized =
    parsed !== null || (syncRelated && (status === 409 || status >= 500));
  if (!recognized) return null;

  const requested = uniqueStrings(input.requestedIds);
  const pendingIds = parsed?.trackIds.length
    ? parsed.trackIds
    : requested;
  const reasonCode = parsed?.reasonCode ?? (codeRaw || null);
  const defaultReason =
    pendingReasonLabel(reasonCode) ??
    pendingReasonLabel('queue_sync_failed') ??
    'Ожидает подтверждения движка';
  const pendingReasons: Record<string, string> = {};
  for (const id of pendingIds) {
    const mapped = parsed?.pendingReasons[id];
    const reason = pendingReasonLabel(mapped) ?? parsed?.reason ?? defaultReason;
    if (reason) pendingReasons[id] = reason;
  }
  const fileRemovedByTrack: Record<string, boolean> = { ...(parsed?.fileRemovedByTrack ?? {}) };
  for (const id of pendingIds) {
    if (!Object.prototype.hasOwnProperty.call(fileRemovedByTrack, id)) {
      fileRemovedByTrack[id] = false;
    }
  }
  const items: BulkDeleteTrackItem[] = pendingIds.map((id) => ({
    id,
    state: 'pending',
    reason: pendingReasons[id] ?? defaultReason,
    fileRemoved: false,
  }));
  const reasonValues = Array.from(new Set(Object.values(pendingReasons).filter(Boolean)));
  const pendingReason =
    reasonValues.length > 0 ? reasonValues.join('; ') : defaultReason;
  const currentIds = (parsed?.current ?? []).filter((id) => pendingIds.includes(id));
  const skipped = parsed?.skipped ?? false;
  const starting = code === 'engine_starting';
  const parts = [
    starting
      ? 'Треки исключены из медиатеки, ожидают удаления после подтверждения движка.'
      : 'Треки исключены из медиатеки, ожидают удаления после подтверждения движка.',
    `Ожидает удаления: ${pendingIds.length}`,
    `Причина: ${pendingReason}`,
    skipped ? 'Эфир переключён на следующий доступный трек' : null,
  ].filter((part): part is string => Boolean(part));

  return {
    requested: requested.length,
    marked: pendingIds.length,
    purged: 0,
    sharedPreserved: 0,
    unconfirmed: 0,
    pending: pendingIds.length,
    notFound: 0,
    current: currentIds.length,
    skipped,
    pendingReason,
    pendingReasons,
    items,
    allRemoved: false,
    retryable: true,
    toastKind: 'info',
    toastMessage: parts.join(' · '),
  };
}
