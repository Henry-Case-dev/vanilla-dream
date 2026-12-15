import type { BulkDeleteResult, DeleteMode, DeleteTrackResult } from './types';

export type TrackDeleteOutcomeState = 'removed' | 'pending' | 'unconfirmed' | 'not_removed';

export interface TrackDeleteOutcome {
  state: TrackDeleteOutcomeState;
  title: string;
  detail: string;
  reason: string | null;
  toastKind: 'success' | 'info' | 'error';
  toastMessage: string;
  /** Можно закрывать диалог сразу: физическое удаление подтверждено. */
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
  queue_unsynced: 'Движок ещё не подтвердил обновлённую очередь',
  engine_sync: 'Движок ещё не подтвердил обновлённую очередь',
  engine_sync_pending: 'Движок ещё не подтвердил обновлённую очередь',
  engine_not_synced: 'Движок ещё не подтвердил обновлённую очередь',
  sync_pending: 'Движок ещё не подтвердил обновлённую очередь',
  sync_unresolved: 'Движок ещё не подтвердил обновлённую очередь',
  future_positions: 'Трек ещё есть в будущей очереди или плейлисте',
  next_positions: 'Трек ещё есть в будущей очереди или плейлисте',
  queue: 'Трек ещё есть в будущей очереди или плейлисте',
  queued: 'Трек ещё есть в будущей очереди или плейлисте',
  in_queue: 'Трек ещё есть в будущей очереди или плейлисте',
  file_hold: 'Файл ещё удерживается движком или открытым воспроизведением',
  hold: 'Файл ещё удерживается движком или открытым воспроизведением',
  retained: 'Файл ещё удерживается движком или открытым воспроизведением',
  leased: 'Файл ещё удерживается движком или открытым воспроизведением',
  open_handle: 'Файл ещё удерживается движком или открытым воспроизведением',
  cleanup_failed: 'Не удалось удалить файл с диска; повторите очистку',
  unlink_failed: 'Не удалось удалить файл с диска; повторите очистку',
  purge_failed: 'Не удалось удалить файл с диска; повторите очистку',
  pending_delete: 'Файл ожидает очистки',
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

export function describeTrackDeleteResult(
  result: DeleteTrackResult,
  context: { mode?: DeleteMode | null; wasCurrent?: boolean } = {},
): TrackDeleteOutcome {
  const reason = pendingReasonLabel(result.pendingReason);
  const skippedNote = result.skipped ? 'Эфир переключён на следующий доступный трек.' : '';
  const join = (...parts: Array<string | null | undefined>) =>
    parts.filter((part): part is string => Boolean(part && part.trim())).join(' ');

  if (result.deleted && result.fileRemoved) {
    return {
      state: 'removed',
      title: 'Удалён с диска',
      detail: join(
        'Трек удалён с диска и исключён из медиатеки, плейлистов и очереди.',
        skippedNote,
      ),
      reason: null,
      toastKind: 'success',
      toastMessage: join('Удалён с диска: трек исключён из медиатеки и плейлистов.', skippedNote),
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
      detail: join(
        'Трек исключён из медиатеки и плейлистов, но файл ещё не удалён с диска.',
        skippedNote,
        'Файл удалится после освобождения движком.',
      ),
      reason: effectiveReason,
      toastKind: 'info',
      toastMessage: join(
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
      detail: join(
        'Трек исключён из медиатеки, но сервер не подтвердил, что файл удалён с диска.',
        skippedNote,
        'Обновите список и повторите очистку.',
      ),
      reason: reason ?? 'Файл ещё может находиться на диске',
      toastKind: 'info',
      toastMessage: join(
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
      detail: join(
        'Эфир переключён на следующий доступный трек, но сервер не подтвердил удаление файла.',
        'Повторите попытку.',
      ),
      reason: reason ?? 'Удаление не подтверждено сервером',
      toastKind: 'info',
      toastMessage: join(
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
    detail: join(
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

export interface BulkDeleteSummary {
  requested: number;
  /** Уникальные треки, которые сервер исключил из медиатеки. */
  marked: number;
  /** Физически удалённые с диска (не пересекается с pending). */
  purged: number;
  /** Ожидающие физического удаления (без уже удалённых). */
  pending: number;
  notFound: number;
  /** Сколько из обработанных треков были текущими в эфире (подмножество). */
  current: number;
  skipped: boolean;
  pendingReason: string | null;
  allRemoved: boolean;
  toastKind: 'success' | 'info' | 'error';
  toastMessage: string;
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
  const purgedSet = new Set(purgedCandidates.filter((id) => attempted.has(id)));
  const pendingSet = new Set<string>();
  for (const id of pendingInput) {
    if (attempted.has(id) && !purgedSet.has(id)) pendingSet.add(id);
  }
  // Помеченные, но не подтверждённые физически, честно относятся к ожидающим.
  for (const id of attempted) {
    if (!purgedSet.has(id)) pendingSet.add(id);
  }
  const currentSet = new Set(unique(result.current).filter((id) => attempted.has(id)));

  const marked = attempted.size;
  const purged = purgedSet.size;
  const pending = pendingSet.size;
  const notFound = notFoundIds.length;
  const current = currentSet.size;
  const allRemoved =
    requested.length > 0 &&
    marked === requested.length &&
    purged === requested.length &&
    pending === 0 &&
    notFound === 0;
  const fallbackPendingReason =
    current > 0
      ? result.mode === 'after'
        ? 'Файл удалится после завершения текущего трека'
        : 'Файл используется в текущем эфире'
      : 'Движок ещё не подтвердил освобождение файлов';
  const pendingReason =
    pending > 0 ? pendingReasonLabel(result.pendingReason) ?? fallbackPendingReason : null;

  const parts: string[] = [];
  if (purged > 0) parts.push(`Удалено с диска: ${purged}`);
  if (pending > 0) parts.push(`Ожидает удаления: ${pending}`);
  if (notFound > 0) parts.push(`Не найдено: ${notFound}`);
  if (result.skipped) parts.push('Эфир переключён на следующий трек');
  if (pending > 0 && pendingReason) parts.push(`Причина: ${pendingReason}`);
  if (parts.length === 0) parts.push('Ничего не удалено');

  const toastKind: BulkDeleteSummary['toastKind'] =
    allRemoved
      ? 'success'
      : purged === 0 && pending === 0
        ? 'error'
        : 'info';

  return {
    requested: requested.length,
    marked,
    purged,
    pending,
    notFound,
    current,
    skipped: result.skipped,
    pendingReason,
    allRemoved,
    toastKind,
    toastMessage: parts.join(' · '),
  };
}
