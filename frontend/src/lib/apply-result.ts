import type {
  ApplyResultItem,
  ApplyResultsSummary,
  BackupRestoreResult,
  PlatformEffectiveApplyResult,
  RuntimeApplyResult,
  SyncMutationResult,
} from './types';

function record(value: unknown): Record<string, unknown> | null {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : null;
}

function text(value: unknown): string | null {
  return typeof value === 'string' && value.trim() ? value.trim() : null;
}

function numberOrNull(value: unknown): number | null {
  if (typeof value === 'number' && Number.isFinite(value)) return value;
  if (typeof value === 'string' && value.trim() && Number.isFinite(Number(value))) {
    return Number(value);
  }
  return null;
}

export function normalizeRuntimeApply(raw: unknown): RuntimeApplyResult | null {
  const data = record(raw);
  if (!data) return null;
  const response = record(data.response);
  const appliedRaw = 'applied' in data
    ? data.applied
    : response && 'applied' in response
      ? response.applied
      : 'ok' in data
        ? data.ok
        : undefined;
  if (typeof appliedRaw !== 'boolean') return null;
  const restartRaw = 'restart_required' in data
    ? data.restart_required
    : response && 'restart_required' in response
      ? response.restart_required
      : undefined;
  const error = text(data.error)
    ?? text(data.error_code)
    ?? text(response?.error)
    ?? null;
  const errorId = text(data.error_id)
    ?? text(data.errorId)
    ?? text(response?.error_id)
    ?? text(response?.errorId)
    ?? null;
  return {
    applied: appliedRaw,
    restartRequired: typeof restartRaw === 'boolean' ? restartRaw : null,
    error,
    errorId,
    statusCode: numberOrNull(data.status_code ?? data.statusCode),
    path: text(data.path),
    raw: data,
  };
}

function normalizeApplyResultItem(raw: unknown): ApplyResultItem | null {
  const data = record(raw);
  if (!data) return null;
  const runtime = normalizeRuntimeApply(data);
  if (!runtime) {
    if (!('station_id' in data) && !('slug' in data)) return null;
    return {
      applied: false,
      restartRequired: null,
      error: text(data.error) ?? 'Неизвестный результат применения',
      errorId: text(data.error_id) ?? text(data.errorId) ?? null,
      statusCode: numberOrNull(data.status_code),
      path: text(data.path),
      stationId: text(data.station_id) ?? text(data.stationId) ?? text(data.id),
      slug: text(data.slug),
      name: text(data.name),
      raw: data,
    };
  }
  return {
    ...runtime,
    stationId: text(data.station_id) ?? text(data.stationId) ?? text(data.id),
    slug: text(data.slug),
    name: text(data.name),
    raw: data,
  };
}

function normalizeStationRefs(raw: unknown): Array<{ id: string | null; slug: string | null; name: string }> {
  if (!Array.isArray(raw)) return [];
  return raw.flatMap((entry) => {
    const data = record(entry);
    if (!data) return [];
    const name = text(data.name) ?? text(data.slug) ?? text(data.id);
    if (!name) return [];
    return [{
      id: text(data.id) ?? text(data.station_id),
      slug: text(data.slug),
      name,
    }];
  });
}

export function normalizeApplyResults(
  raw: unknown,
  meta: {
    restartStations?: unknown;
    affectedStations?: unknown;
    restartRequired?: unknown;
  } = {},
): ApplyResultsSummary | null {
  const data = record(raw);
  const source = Array.isArray(raw)
    ? raw
    : data && Array.isArray(data.apply_results)
      ? data.apply_results
      : data && Array.isArray(data.applyResults)
        ? data.applyResults
        : null;
  const hasMeta = meta.restartStations !== undefined
    || meta.affectedStations !== undefined
    || meta.restartRequired !== undefined
    || Boolean(data && ('restart_stations' in data || 'restartStations' in data || 'affected_stations' in data || 'restart_required' in data));
  if (!source && !hasMeta) return null;
  const results = (source ?? [])
    .map(normalizeApplyResultItem)
    .filter((item): item is ApplyResultItem => item !== null);
  const restartStationsRaw = meta.restartStations
    ?? (data?.restart_stations ?? data?.restartStations);
  const restartStations = Array.isArray(restartStationsRaw)
    ? restartStationsRaw
        .map((entry) => (typeof entry === 'string' ? entry.trim() : text(record(entry)?.slug) ?? ''))
        .filter(Boolean)
    : [];
  const affectedStations = normalizeStationRefs(
    meta.affectedStations ?? data?.affected_stations ?? data?.affectedStations,
  );
  const failed = results.filter((item) => !item.applied || Boolean(item.error));
  const restartRequiredItems = results.filter(
    (item) => item.applied && !item.error && item.restartRequired === true,
  );
  const restartFlag = meta.restartRequired === true
    || (data?.restart_required === true)
    || restartStations.length > 0
    || restartRequiredItems.length > 0;
  let status: ApplyResultsSummary['status'];
  if (results.length > 0 && failed.length === results.length) status = 'failed';
  else if (failed.length > 0) status = 'partial';
  else if (restartFlag) status = 'restart_required';
  else status = 'applied';
  return {
    status,
    results,
    failed,
    restartRequired: restartRequiredItems,
    restartStations,
    appliedCount: results.length - failed.length,
    total: results.length,
    affectedStations,
    error: failed[0]?.error ?? null,
    raw: data ?? null,
  };
}

export function normalizeSyncMutation(raw: unknown): SyncMutationResult {
  const data = record(raw) ?? {};
  const applicationRaw = text(data.application);
  const application = applicationRaw
    ?? (data.engine_application !== undefined ? text(data.engine_application) : null);
  return {
    engineSynced: 'engine_synced' in data && typeof data.engine_synced === 'boolean'
      ? data.engine_synced
      : null,
    application,
    stateRevision: numberOrNull(data.state_revision ?? data.stateRevision),
    appliedRevision: numberOrNull(data.applied_revision ?? data.appliedRevision),
    error: text(data.error) ?? text(data.engine_sync_error) ?? null,
  };
}

export function isPendingSync(
  result: Pick<SyncMutationResult, 'engineSynced' | 'application'>,
): boolean {
  if (result.application === 'error') return false;
  return result.engineSynced === false
    || result.application === 'pending'
    || result.application === 'saved';
}

export function isFailedSync(
  result: Pick<SyncMutationResult, 'application' | 'error'>,
): boolean {
  return result.application === 'error' || Boolean(result.error);
}

export function normalizePlatformEffectiveApply(raw: unknown): PlatformEffectiveApplyResult {
  const data = record(raw) ?? {};
  let rawResults: unknown = data.apply_results ?? data.applyResults;
  if (!Array.isArray(rawResults) && Array.isArray(data.failed)) {
    rawResults = data.failed.map((entry) => {
      const item = record(entry);
      if (item) return { applied: false, ...item };
      const name = text(entry);
      return name ? { applied: false, name, error: 'apply_failed' } : { applied: false, error: 'apply_failed' };
    });
  }
  const summarySource = Array.isArray(rawResults)
    ? { ...data, apply_results: rawResults }
    : data;
  const summary = normalizeApplyResults(summarySource, {
    restartStations: data.restart_stations ?? data.restartStations,
    restartRequired: data.restart_required ?? data.restartRequired,
    affectedStations: data.affected_stations ?? data.affectedStations,
  });
  const appliedRaw = data.applied_stations ?? data.appliedStations;
  const appliedStations = Array.isArray(appliedRaw)
    ? appliedRaw.flatMap((entry) => {
        if (typeof entry === 'string') return entry.trim() ? [entry.trim()] : [];
        const item = record(entry);
        const value = item ? text(item.slug) ?? text(item.id) ?? text(item.name) : null;
        return value ? [value] : [];
      })
    : summary
      ? summary.results
          .filter((item) => item.applied && !item.error)
          .map((item) => item.slug ?? item.stationId ?? item.name ?? '')
          .filter(Boolean)
      : [];
  const restartRequiredRaw = data.restart_required ?? data.restartRequired;
  const restartStations = summary?.restartStations ?? [];
  const okRaw = data.ok;
  const ok = typeof okRaw === 'boolean'
    ? okRaw
    : summary
      ? summary.failed.length === 0 && summary.total > 0
      : false;
  const errorId = text(data.error_id)
    ?? text(data.errorId)
    ?? text(data.correlation_id)
    ?? text(data.correlationId)
    ?? null;
  const error = text(data.error)
    ?? text(data.message)
    ?? summary?.error
    ?? (ok ? null : errorId ? `Не удалось применить настройки (ID: ${errorId})` : 'Не удалось применить настройки');
  return {
    ok,
    applyResults: summary,
    appliedStations: Array.from(new Set(appliedStations)),
    restartRequired: typeof restartRequiredRaw === 'boolean'
      ? restartRequiredRaw || summary?.status === 'restart_required'
      : Boolean(summary && (summary.status === 'restart_required' || restartStations.length > 0)),
    restartStations,
    error,
    errorId,
    raw: data,
  };
}

export function isStaleStateError(error: unknown): boolean {
  if (typeof error !== 'object' || error === null) return false;
  const status = 'status' in error ? (error as { status?: unknown }).status : null;
  const code = 'code' in error ? (error as { code?: unknown }).code : null;
  return status === 409 && (
    code === 'stale_state'
    || code === 'state_revision_conflict'
    || code === 'revision_conflict'
    || code === 'stale_revision'
    || code === 'state_conflict'
  );
}

export function normalizeBackupRestoreResult(raw: unknown): BackupRestoreResult {
  const data = record(raw) ?? {};
  return {
    runtime: normalizeRuntimeApply(data.runtime),
    effectiveSettingsPush: normalizeRuntimeApply(data.effective_settings_push),
    restarted: typeof data.restarted === 'boolean' ? data.restarted : null,
    raw: data,
  };
}

export function normalizeBackupDeleteResult(
  raw: unknown,
  item: unknown = null,
): { cancelling: boolean; deleted: boolean; raw: Record<string, unknown> } {
  const data = record(raw) ?? {};
  const cancelling = data.cancelling === true || (data.backup !== undefined && data.deleted !== true);
  const deleted = data.deleted === true || !cancelling;
  void item;
  return { cancelling, deleted, raw: data };
}
