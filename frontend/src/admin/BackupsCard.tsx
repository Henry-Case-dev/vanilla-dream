import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  AlertTriangle,
  Archive,
  Download,
  RefreshCw,
  RotateCcw,
  Trash2,
} from 'lucide-react';
import {
  Button,
  Panel,
  ProgressBar,
  SelectField,
  Spinner,
  Switch,
  TextField,
} from '../components/ui';
import { ConfirmDialog, Modal } from '../components/Modal';
import { EmptyState, ErrorState, LoadingState } from '../components/States';
import { useToast } from '../components/Toasts';
import { notifyDataChanged } from '../lib/refresh';
import { useUnsavedChanges } from '../lib/unsaved';
import { api, ApiError, errorMessage, normalizePlatformDiskInfo } from '../lib/api';
import { useResource } from '../lib/hooks';
import { formatBytes, formatDateTime } from '../lib/format';
import type {
  BackupEstimate,
  BackupItem,
  BackupKind,
  BackupPolicy,
  PlatformDiskInfo,
  PlatformResources,
  StationSummary,
} from '../lib/types';

const TYPE_LABELS: Record<BackupKind, string> = {
  settings_data: 'Настройки и данные',
  full: 'Полная копия станции',
};

const STATUS_LABELS: Record<BackupItem['status'], string> = {
  queued: 'В очереди',
  running: 'Создаётся…',
  ready: 'Готова',
  error: 'Ошибка',
  cancelled: 'Отменена',
  unknown: 'Неизвестно',
};

const SCHEDULE_OPTIONS: Array<{ value: string; label: string }> = [
  { value: 'daily', label: 'Ежедневно' },
  { value: 'weekly', label: 'Раз в неделю' },
  { value: 'monthly', label: 'Раз в месяц' },
];

function gb(bytes: number | null): string {
  if (bytes === null || !Number.isFinite(bytes)) return '—';
  return (bytes / 1024 ** 3).toLocaleString('ru-RU', {
    minimumFractionDigits: 1,
    maximumFractionDigits: 1,
  });
}

function backupStationKey(station: StationSummary): string {
  return station.id || station.slug;
}

function rawNumber(raw: Record<string, unknown>, ...keys: string[]): number | null {
  for (const key of keys) {
    const value = raw[key];
    if (typeof value === 'number' && Number.isFinite(value)) return value;
    if (typeof value === 'string' && value && Number.isFinite(Number(value))) return Number(value);
  }
  return null;
}

function DiskMeter({
  disk,
  resourcesError,
  resourcesLoading,
  onRetry,
  retrying,
}: {
  disk: PlatformDiskInfo | null;
  resourcesError?: string | null;
  resourcesLoading?: boolean;
  onRetry: () => void;
  retrying: boolean;
}) {
  if (!disk || disk.totalBytes === null || disk.freeBytes === null) {
    return (
      <div className="disk-meter disk-meter--unknown" role="status">
        <div className="disk-meter__head">
          <span className="disk-meter__title">Место на диске</span>
          <Button variant="ghost" size="sm" icon={RefreshCw} onClick={onRetry} loading={retrying}>
            Повторить
          </Button>
        </div>
        <p className="disk-meter__unknown">
          {resourcesLoading && !resourcesError
            ? 'Проверяем свободное место…'
            : resourcesError
              ? `Не удалось проверить место: ${resourcesError}`
              : 'Не удалось проверить место'}
        </p>
      </div>
    );
  }
  const total = disk.totalBytes;
  const free = disk.freeBytes;
  const used = disk.usedBytes ?? Math.max(0, total - free);
  const usedProgress = total > 0 ? Math.min(1, Math.max(0, used / total)) : 0;
  return (
    <div className="disk-meter">
      <div className="disk-meter__head">
        <span className="disk-meter__title">
          Свободно {gb(free)} ГБ из {gb(total)} ГБ
        </span>
        <Button variant="ghost" size="sm" icon={RefreshCw} onClick={onRetry} loading={retrying}>
          Обновить
        </Button>
      </div>
      <ProgressBar value={usedProgress} label="Занятое место на диске" />
      <div className="disk-meter__legend">
        <span>
          <span className="disk-meter__swatch disk-meter__swatch--used" aria-hidden="true" />
          Занято {gb(used)} ГБ
        </span>
        <span>
          <span className="disk-meter__swatch disk-meter__swatch--free" aria-hidden="true" />
          Свободно {gb(free)} ГБ
        </span>
        {disk.backupsBytes !== null && disk.backupsBytes > 0 && <span>Резервные копии: {gb(disk.backupsBytes)} ГБ</span>}
      </div>
    </div>
  );
}

interface PolicyDraft {
  autoBackups: boolean;
  stationIds: string[];
  type: BackupKind;
  schedule: string;
  retention: number;
}

function policyDraftFrom(policy: BackupPolicy, stations: StationSummary[]): PolicyDraft {
  const known = new Set<string>();
  stations.forEach((station) => {
    if (policy.stationIds.includes(station.id) || policy.stationIds.includes(station.slug)) {
      known.add(backupStationKey(station));
    }
  });
  return {
    autoBackups: policy.autoBackups,
    stationIds: Array.from(known),
    type: policy.type,
    schedule: policy.schedule,
    retention: policy.retention,
  };
}

export function BackupsCard({
  stations,
  resources,
  resourcesLoading,
  resourcesError,
  onRefreshResources,
  onRestored,
}: {
  stations: StationSummary[];
  resources: PlatformResources | null;
  resourcesLoading: boolean;
  resourcesError: string | null;
  onRefreshResources: () => void;
  onRestored?: () => void;
}) {
  const toast = useToast();
  const policy = useResource(() => api.platform.backups.policy(), []);
  const backups = useResource(() => api.platform.backups.list(), [], { pollMs: 15000 });

  const [draft, setDraft] = useState<PolicyDraft | null>(null);
  const draftRef = useRef<PolicyDraft | null>(null);
  const policyDirtyRef = useRef(false);
  const [policySaving, setPolicySaving] = useState(false);
  const [policyError, setPolicyError] = useState<string | null>(null);
  const [policySaved, setPolicySaved] = useState(false);
  const policyBusyRef = useRef(false);

  const [listOpen, setListOpen] = useState(true);
  const [creatingOpen, setCreatingOpen] = useState(false);
  const [createStationId, setCreateStationId] = useState('');
  const [createType, setCreateType] = useState<BackupKind>('settings_data');
  const [estimate, setEstimate] = useState<BackupEstimate | null>(null);
  const [estimateLoading, setEstimateLoading] = useState(false);
  const [estimateError, setEstimateError] = useState<string | null>(null);
  const [createBusy, setCreateBusy] = useState(false);
  const [createError, setCreateError] = useState<string | null>(null);
  const estimateSeq = useRef(0);
  const createBusyRef = useRef(false);

  const [deleteTarget, setDeleteTarget] = useState<BackupItem | null>(null);
  const [deleteBusy, setDeleteBusy] = useState(false);
  const [restoreTarget, setRestoreTarget] = useState<BackupItem | null>(null);
  const [restoreBusy, setRestoreBusy] = useState(false);
  const [actionError, setActionError] = useState<string | null>(null);
  const [autoEstimate, setAutoEstimate] = useState<{
    totalSize: number | null;
    totalTemp: number | null;
    freeAfter: number | null;
    loading: boolean;
  }>({ totalSize: null, totalTemp: null, freeAfter: null, loading: false });
  const autoEstimateSeq = useRef(0);
  const mounted = useRef(true);

  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
    };
  }, []);

  useEffect(() => {
    if (!policy.data) return;
    if (!draftRef.current || !policyDirtyRef.current) {
      const next = policyDraftFrom(policy.data, stations);
      draftRef.current = next;
      setDraft(next);
    }
  }, [policy.data, stations]);

  const updateDraft = (patch: Partial<PolicyDraft>) => {
    if (!draft) return;
    const next = { ...draft, ...patch };
    draftRef.current = next;
    policyDirtyRef.current = true;
    setPolicySaved(false);
    setPolicyError(null);
    setDraft(next);
  };

  const policyDirty = Boolean(
    draft &&
      policy.data &&
      (draft.autoBackups !== policy.data.autoBackups ||
        draft.type !== policy.data.type ||
        draft.schedule !== policy.data.schedule ||
        draft.retention !== policy.data.retention ||
        JSON.stringify([...draft.stationIds].sort()) !==
          JSON.stringify(policyDraftFrom(policy.data, stations).stationIds.sort())),
  );
  useUnsavedChanges(policyDirty);

  const savePolicy = async () => {
    if (!draft || !policy.data || policyBusyRef.current) return;
    if (draft.autoBackups && draft.stationIds.length === 0) {
      setPolicyError('Выберите хотя бы одну станцию для автоматических копий');
      return;
    }
    if (!Number.isFinite(draft.retention) || draft.retention < 1) {
      setPolicyError('Количество хранимых копий должно быть не меньше одной');
      return;
    }
    policyBusyRef.current = true;
    setPolicySaving(true);
    setPolicyError(null);
    try {
      const nextPolicy: BackupPolicy = {
        ...policy.data,
        autoBackups: draft.autoBackups,
        stationIds: draft.stationIds,
        type: draft.type,
        schedule: draft.schedule,
        retention: Math.trunc(draft.retention),
        raw: {
          ...policy.data.raw,
          auto_backups: draft.autoBackups,
          station_ids: draft.stationIds,
          type: draft.type,
          schedule: draft.schedule,
          retention: Math.trunc(draft.retention),
        },
      };
      const saved = await api.platform.backups.savePolicy(nextPolicy);
      if (!mounted.current) return;
      policyDirtyRef.current = false;
      const nextDraft = policyDraftFrom(saved, stations);
      draftRef.current = nextDraft;
      setDraft(nextDraft);
      setPolicySaved(true);
      toast.notify('success', 'Политика резервных копий сохранена');
      await policy.reload(true);
      await backups.reload(true);
      onRefreshResources();
    } catch (caught) {
      if (!mounted.current) return;
      setPolicyError(errorMessage(caught));
    } finally {
      policyBusyRef.current = false;
      if (mounted.current) setPolicySaving(false);
    }
  };

  const resourceDisk = resources?.disk ?? null;
  const policyDiskRaw =
    policy.data?.raw && typeof policy.data.raw === 'object' && 'disk' in policy.data.raw
      ? (policy.data.raw as { disk?: unknown }).disk
      : null;
  const policyDisk = policyDiskRaw ? normalizePlatformDiskInfo(policyDiskRaw) : null;
  const disk: PlatformDiskInfo | null =
    backups.data?.disk ??
    (resourceDisk && (resourceDisk.totalBytes !== null || resourceDisk.freeBytes !== null)
      ? resourceDisk
      : null) ??
    policyDisk;

  const activeBackups = (backups.data?.items ?? []).some(
    (item) => item.status === 'queued' || item.status === 'running',
  );
  useEffect(() => {
    if (!activeBackups) return;
    const timer = window.setInterval(() => {
      void backups.reload(true);
      onRefreshResources();
    }, 1800);
    return () => window.clearInterval(timer);
  }, [activeBackups, backups, onRefreshResources]);

  const openCreate = () => {
    const first = stations[0];
    setCreateStationId(first ? backupStationKey(first) : '');
    setCreateType('settings_data');
    setEstimate(null);
    setEstimateError(null);
    setCreateError(null);
    setCreateBusy(false);
    createBusyRef.current = false;
    setCreatingOpen(true);
  };

  const localFallbackEstimate = useCallback(
    (station: StationSummary | undefined, type: BackupKind, diskInfo: PlatformDiskInfo | null): BackupEstimate | null => {
      if (!station) return null;
      const raw = station.raw ?? {};
      const fullBytes = station.bytes ?? rawNumber(raw, 'size_bytes', 'total_bytes', 'bytes');
      const settingsBytes = rawNumber(raw, 'settings_bytes', 'db_bytes', 'database_bytes', 'metadata_bytes');
      const size = type === 'full' ? fullBytes : settingsBytes;
      if (size === null) return null;
      const temp = size;
      const free = diskInfo?.freeBytes ?? null;
      // Без проверенного свободного места оценка не даёт права запускать копию.
      if (free === null) return null;
      const freeAfter = free - temp;
      const allowed = freeAfter >= 0;
      return {
        sizeBytes: size,
        tempBytes: temp,
        freeAfterBytes: freeAfter,
        freeBytes: free,
        totalBytes: diskInfo?.totalBytes ?? null,
        allowed,
        reason: allowed === false ? 'Недостаточно свободного места для временной копии' : null,
        raw: {},
      };
    },
    [],
  );

  useEffect(() => {
    if (!creatingOpen || !createStationId) return;
    const seq = ++estimateSeq.current;
    setEstimateLoading(true);
    setEstimateError(null);
    setEstimate(null);
    const station = stations.find((item) => backupStationKey(item) === createStationId);
    api.platform.backups
      .estimate({ stationId: createStationId, type: createType })
      .then((result) => {
        if (!mounted.current || seq !== estimateSeq.current) return;
        setEstimate(result);
      })
      .catch((caught) => {
        if (!mounted.current || seq !== estimateSeq.current) return;
        if (caught instanceof ApiError && [404, 405, 501].includes(caught.status)) {
          // Отдельный расчёт не поддерживается: оцениваем по данным станции и диска.
          const fallback = localFallbackEstimate(station, createType, disk);
          if (fallback) {
            setEstimate(fallback);
            return;
          }
          setEstimateError('Оценка размера копии недоступна');
          return;
        }
        setEstimateError(errorMessage(caught));
      })
      .finally(() => {
        if (mounted.current && seq === estimateSeq.current) setEstimateLoading(false);
      });
  }, [creatingOpen, createStationId, createType, stations, disk, localFallbackEstimate]);

  const estimateBlockedReason = useMemo(() => {
    if (estimateLoading) return 'Считаем оценку…';
    if (estimateError && !estimate) return estimateError;
    if (!estimate) return 'Оценка размера недоступна';
    if (estimate.sizeBytes === null || estimate.tempBytes === null) return 'Оценка размера недоступна';
    if (estimate.allowed === false) return estimate.reason ?? 'Недостаточно свободного места для копии';
    if (estimate.freeAfterBytes !== null && estimate.freeAfterBytes < 0) {
      return estimate.reason ?? 'Недостаточно свободного места для копии';
    }
    return null;
  }, [estimate, estimateError, estimateLoading]);

  const submitCreate = async () => {
    if (createBusyRef.current || createBusy || estimateBlockedReason) return;
    createBusyRef.current = true;
    setCreateBusy(true);
    setCreateError(null);
    try {
      await api.platform.backups.create({ stationId: createStationId, type: createType });
      if (!mounted.current) return;
      setCreatingOpen(false);
      toast.notify('info', 'Резервная копия создаётся');
      setListOpen(true);
      await backups.reload(true);
      onRefreshResources();
    } catch (caught) {
      if (!mounted.current) return;
      setCreateError(errorMessage(caught));
    } finally {
      createBusyRef.current = false;
      if (mounted.current) setCreateBusy(false);
    }
  };

  const confirmDelete = async () => {
    if (!deleteTarget || deleteBusy) return;
    setDeleteBusy(true);
    setActionError(null);
    try {
      await api.platform.backups.remove(deleteTarget.id);
      if (!mounted.current) return;
      setDeleteTarget(null);
      toast.notify('success', 'Резервная копия удалена');
      await backups.reload(true);
      onRefreshResources();
    } catch (caught) {
      if (!mounted.current) return;
      setActionError(errorMessage(caught));
      setDeleteTarget(null);
      toast.notify('error', errorMessage(caught));
    } finally {
      if (mounted.current) setDeleteBusy(false);
    }
  };

  const confirmRestore = async () => {
    if (!restoreTarget || restoreBusy) return;
    setRestoreBusy(true);
    setActionError(null);
    try {
      await api.platform.backups.restore(restoreTarget.id);
      if (!mounted.current) return;
      setRestoreTarget(null);
      toast.notify('success', 'Станция восстановлена из копии');
      notifyDataChanged();
      onRestored?.();
      await backups.reload(true);
      onRefreshResources();
    } catch (caught) {
      if (!mounted.current) return;
      toast.notify('error', errorMessage(caught));
      setActionError(errorMessage(caught));
    } finally {
      if (mounted.current) setRestoreBusy(false);
    }
  };

  const cancelBackup = async (item: BackupItem) => {
    try {
      await api.platform.backups.cancel(item.id);
      await backups.reload(true);
    } catch (caught) {
      toast.notify('error', errorMessage(caught));
    }
  };

  // Оценка будущей автоматической копии по выбранным станциям.
  useEffect(() => {
    if (!draft?.autoBackups || draft.stationIds.length === 0 || !draft) {
      setAutoEstimate({ totalSize: null, totalTemp: null, freeAfter: null, loading: false });
      return;
    }
    const seq = ++autoEstimateSeq.current;
    setAutoEstimate((previous) => ({ ...previous, loading: true }));
    const timer = window.setTimeout(() => {
      const selected = stations.filter((station) => draft.stationIds.includes(backupStationKey(station)));
      Promise.allSettled(
        selected.map((station) =>
          api.platform.backups.estimate({ stationId: backupStationKey(station), type: draft.type }),
        ),
      )
        .then((results) => {
          if (!mounted.current || seq !== autoEstimateSeq.current) return;
          let totalSize: number | null = 0;
          let totalTemp: number | null = 0;
          let fallbackUsed = false;
          results.forEach((result, index) => {
            const station = selected[index];
            let value: BackupEstimate | null = result.status === 'fulfilled' ? result.value : null;
            if (!value || value.sizeBytes === null) {
              const fallback = localFallbackEstimate(station, draft.type, disk);
              if (fallback) {
                value = fallback;
                fallbackUsed = true;
              }
            }
            if (!value || value.sizeBytes === null) {
              totalSize = null;
            } else if (totalSize !== null) {
              totalSize += value.sizeBytes;
            }
            const tempValue = value?.tempBytes ?? value?.sizeBytes ?? null;
            if (!value || tempValue === null) totalTemp = null;
            else if (totalTemp !== null) totalTemp += tempValue;
          });
          void fallbackUsed;
          const free = disk?.freeBytes ?? null;
          let freeAfter: number | null = null;
          if (free !== null && totalTemp !== null) freeAfter = free - totalTemp;
          setAutoEstimate({
            totalSize,
            totalTemp,
            freeAfter,
            loading: false,
          });
        })
        .catch(() => {
          if (mounted.current && seq === autoEstimateSeq.current) {
            setAutoEstimate({ totalSize: null, totalTemp: null, freeAfter: null, loading: false });
          }
        });
    }, 350);
    return () => window.clearTimeout(timer);
  }, [draft?.autoBackups, draft?.type, draft?.stationIds, stations, disk, localFallbackEstimate, draft]);

  const serverPolicy = policy.data;
  const autoStateText = !serverPolicy
    ? null
    : serverPolicy.autoBackups
      ? serverPolicy.nextRunAt
        ? `Следующая копия: ${formatDateTime(serverPolicy.nextRunAt)}`
        : 'Автоматические копии включены'
      : 'Отключены';
  const scheduleKnown = !draft || SCHEDULE_OPTIONS.some((option) => option.value === draft.schedule);

  return (
    <Panel className="settings-panel backups-card">
      <div className="panel-head">
        <div>
          <h2 className="panel-title">
            <Archive size={16} aria-hidden="true" /> Резервные копии
          </h2>
          <p className="panel-subtitle">Настройки и данные или полная копия станции</p>
        </div>
        <div className="backups-card__head-actions">
          {autoStateText && (
            <span className="backups-card__state" role="status">
              {autoStateText}
            </span>
          )}
          {draft && (
            <Switch
              checked={draft.autoBackups}
              onChange={(checked) => updateDraft({ autoBackups: checked })}
              label="Автоматические копии"
              disabled={!serverPolicy || policySaving}
            />
          )}
        </div>
      </div>

      <DiskMeter
        disk={disk}
        resourcesError={resourcesError}
        resourcesLoading={resourcesLoading}
        onRetry={() => {
          void backups.reload();
          onRefreshResources();
        }}
        retrying={resourcesLoading || backups.loading}
      />

      {policy.loading && !serverPolicy ? (
        <LoadingState label="Загружаем политику копий…" rows={2} />
      ) : policy.error && !serverPolicy ? (
        <ErrorState message={policy.error} onRetry={() => void policy.reload()} />
      ) : draft ? (
        <div className="backups-policy">
          {!draft.autoBackups ? (
            <details className="backups-policy__collapsed">
              <summary>Расписание и хранение</summary>
              <p className="panel-note">
                Автоматические копии отключены. Включите переключатель, чтобы настроить расписание.
              </p>
            </details>
          ) : (
            <div className="backups-policy__form">
              <div className="backups-policy__stations">
                <span className="field__label">Станции</span>
                <div className="backups-policy__station-list">
                  {stations.length === 0 ? (
                    <p className="panel-note">Нет станций для резервного копирования.</p>
                  ) : (
                    stations.map((station) => {
                      const key = backupStationKey(station);
                      const checked = draft.stationIds.includes(key);
                      return (
                        <label key={key} className="checkbox-row">
                          <input
                            type="checkbox"
                            checked={checked}
                            onChange={(event) => {
                              const next = event.target.checked
                                ? [...draft.stationIds, key]
                                : draft.stationIds.filter((id) => id !== key);
                              updateDraft({ stationIds: Array.from(new Set(next)) });
                            }}
                          />
                          <span>{station.name}</span>
                        </label>
                      );
                    })
                  )}
                </div>
              </div>
              <div className="form-grid form-grid--2">
                <SelectField
                  label="Тип копии"
                  value={draft.type}
                  onChange={(event) => updateDraft({ type: event.target.value as BackupKind })}
                >
                  <option value="settings_data">Настройки и данные (без аудио)</option>
                  <option value="full">Полная копия станции (с аудио)</option>
                </SelectField>
                <SelectField
                  label="Периодичность"
                  value={draft.schedule}
                  onChange={(event) => updateDraft({ schedule: event.target.value })}
                >
                  {SCHEDULE_OPTIONS.map((option) => (
                    <option key={option.value} value={option.value}>
                      {option.label}
                    </option>
                  ))}
                  {!scheduleKnown && <option value={draft.schedule}>{draft.schedule}</option>}
                </SelectField>
              </div>
              <TextField
                label="Хранить копий"
                type="number"
                min={1}
                step={1}
                value={String(draft.retention)}
                onChange={(event) =>
                  updateDraft({ retention: Math.max(1, Number(event.target.value) || 1) })
                }
                hint="По умолчанию хранится одна последняя успешная автоматическая копия"
              />
              {draft.type === 'settings_data' && (
                <p className="panel-note">
                  Копия без аудиофайлов не восстанавливает утраченные музыкальные файлы.
                </p>
              )}
              <div className="backups-policy__estimate">
                {autoEstimate.loading ? (
                  <span className="muted inline-loading">
                    <Spinner size={13} /> Считаем размер будущей копии…
                  </span>
                ) : (
                  <>
                    <span>
                      Размер будущей копии:{' '}
                      {autoEstimate.totalSize !== null ? `~${formatBytes(autoEstimate.totalSize)}` : 'неизвестен'}
                    </span>
                    <span>
                      Потребуется временно:{' '}
                      {autoEstimate.totalTemp !== null ? `~${formatBytes(autoEstimate.totalTemp)}` : 'неизвестно'}
                    </span>
                    <span>
                      Останется свободно:{' '}
                      {autoEstimate.freeAfter !== null ? `~${formatBytes(autoEstimate.freeAfter)}` : 'неизвестно'}
                    </span>
                  </>
                )}
              </div>
            </div>
          )}

          <div className="backups-actions">
            <Button variant="primary" icon={Archive} onClick={openCreate}>
              Создать копию
            </Button>
            <Button
              variant="ghost"
              size="sm"
              aria-expanded={listOpen}
              onClick={() => setListOpen((value) => !value)}
            >
              Список копий{(backups.data?.items.length ?? 0) > 0 ? ` (${backups.data?.items.length})` : ''}
            </Button>
            <Button
              variant="secondary"
              size="sm"
              icon={RefreshCw}
              onClick={() => {
                void backups.reload();
                onRefreshResources();
              }}
              loading={backups.loading && !backups.data}
            >
              Обновить список
            </Button>
          </div>

          {policyError && (
            <p className="form-error" role="alert">
              {policyError}
            </p>
          )}
          {policyDirty && (
            <div className="backups-policy__save">
              <Button variant="primary" size="sm" onClick={() => void savePolicy()} loading={policySaving}>
                Сохранить
              </Button>
              <span className="save-state save-state--dirty">Есть изменения</span>
            </div>
          )}
          {!policyDirty && policySaved && (
            <p className="save-state save-state--saved" role="status">
              Сохранено
            </p>
          )}
        </div>
      ) : null}

      {listOpen && (
        <div className="backups-list">
          <h3 className="backups-list__title">Список копий</h3>
          {backups.loading && !backups.data ? (
            <LoadingState label="Загружаем список копий…" rows={2} />
          ) : backups.error && !backups.data ? (
            <ErrorState message={backups.error} onRetry={() => void backups.reload()} />
          ) : backups.data && backups.data.items.length > 0 ? (
            <div className="backups-list__rows">
              {backups.data.items.map((item) => {
                const stationLabel =
                  item.stationName ?? item.stationSlug ?? item.stationId ?? 'Станция';
                return (
                  <div key={item.id} className="backup-row">
                    <div className="backup-row__main">
                      <span className="backup-row__station">{stationLabel}</span>
                      <span className="backup-row__meta">
                        {item.createdAt ? formatDateTime(item.createdAt) : 'Дата неизвестна'} ·{' '}
                        {TYPE_LABELS[item.type]} ·{' '}
                        {item.sizeBytes !== null ? formatBytes(item.sizeBytes) : 'размер неизвестен'}
                      </span>
                      <span className={`backup-row__status backup-row__status--${item.status}`}>
                        {STATUS_LABELS[item.status]}
                        {item.status === 'running' && item.progress !== null
                          ? ` ${Math.round(item.progress * 100)}%`
                          : ''}
                      </span>
                      {item.status === 'running' && item.progress !== null && (
                        <ProgressBar value={item.progress} label="Прогресс создания копии" />
                      )}
                      {item.error && <span className="service-row__error">Ошибка: {item.error}</span>}
                    </div>
                    <div className="backup-row__actions">
                      {item.downloadAvailable && (
                        <a
                          className="btn btn--secondary btn--sm"
                          href={api.platform.backups.downloadUrl(item.id)}
                          download
                        >
                          <Download size={14} aria-hidden="true" />
                          <span className="btn__label">Скачать</span>
                        </a>
                      )}
                      {item.canRestore && (
                        <Button
                          variant="ghost"
                          size="sm"
                          icon={RotateCcw}
                          onClick={() => setRestoreTarget(item)}
                        >
                          Восстановить
                        </Button>
                      )}
                      {item.canCancel && (
                        <Button variant="ghost" size="sm" onClick={() => void cancelBackup(item)}>
                          Отменить
                        </Button>
                      )}
                      <Button
                        variant="ghost"
                        size="sm"
                        icon={Trash2}
                        onClick={() => setDeleteTarget(item)}
                        aria-label={`Удалить копию ${stationLabel}`}
                      >
                        Удалить
                      </Button>
                    </div>
                  </div>
                );
              })}
            </div>
          ) : (
            <EmptyState compact title="Копий пока нет" description="Создайте копию вручную или включите автоматические копии." />
          )}
          {actionError && (
            <p className="form-error" role="alert">
              {actionError}
            </p>
          )}
        </div>
      )}

      <Modal
        open={creatingOpen}
        onClose={() => (createBusy ? undefined : setCreatingOpen(false))}
        title="Создать резервную копию"
        description="Проверка свободного места повторится на сервере перед записью."
        footer={
          <>
            <Button variant="ghost" onClick={() => setCreatingOpen(false)} disabled={createBusy}>
              Отмена
            </Button>
            <Button
              variant="primary"
              onClick={() => void submitCreate()}
              loading={createBusy}
              disabled={Boolean(estimateBlockedReason)}
            >
              Создать
            </Button>
          </>
        }
      >
        <div className="form-grid">
          <SelectField
            label="Станция"
            value={createStationId}
            onChange={(event) => setCreateStationId(event.target.value)}
            disabled={createBusy}
          >
            {stations.length === 0 && <option value="">Нет станций</option>}
            {stations.map((station) => (
              <option key={backupStationKey(station)} value={backupStationKey(station)}>
                {station.name}
              </option>
            ))}
          </SelectField>
          <SelectField
            label="Тип копии"
            value={createType}
            onChange={(event) => setCreateType(event.target.value as BackupKind)}
            disabled={createBusy}
          >
            <option value="settings_data">Настройки и данные (без аудио)</option>
            <option value="full">Полная копия станции (с аудио)</option>
          </SelectField>
          {createType === 'settings_data' && (
            <p className="panel-note">
              Копия без аудио не восстанавливает утраченные музыкальные файлы.
            </p>
          )}
          <div className="backup-estimate">
            {estimateLoading ? (
              <p className="muted inline-loading">
                <Spinner size={14} /> Считаем размер копии…
              </p>
            ) : estimateError && !estimate ? (
              <div className="banner banner--warning" role="alert">
                <AlertTriangle size={16} aria-hidden="true" />
                <div>
                  <strong>Оценка недоступна</strong>
                  <p>{estimateError}</p>
                </div>
              </div>
            ) : estimate ? (
              <>
                <dl className="delete-preview__facts">
                  <div>
                    <dt>Размер копии</dt>
                    <dd>
                      {estimate.sizeBytes !== null ? `~${formatBytes(estimate.sizeBytes)}` : 'неизвестен'}
                    </dd>
                  </div>
                  <div>
                    <dt>Потребуется временно</dt>
                    <dd>
                      {estimate.tempBytes !== null ? `~${formatBytes(estimate.tempBytes)}` : 'неизвестно'}
                    </dd>
                  </div>
                  <div>
                    <dt>Останется свободно</dt>
                    <dd>
                      {estimate.freeAfterBytes !== null ? `~${formatBytes(estimate.freeAfterBytes)}` : 'неизвестно'}
                    </dd>
                  </div>
                </dl>
                {estimateBlockedReason && (
                  <div className="banner banner--warning" role="alert">
                    <AlertTriangle size={16} aria-hidden="true" />
                    <div>
                      <strong>Запуск недоступен</strong>
                      <p>{estimateBlockedReason}</p>
                    </div>
                  </div>
                )}
              </>
            ) : null}
          </div>
          {estimateError && (
            <Button
              variant="ghost"
              size="sm"
              icon={RefreshCw}
              onClick={() => {
                const station = stations.find((item) => backupStationKey(item) === createStationId);
                const seq = ++estimateSeq.current;
                setEstimateLoading(true);
                setEstimateError(null);
                api.platform.backups
                  .estimate({ stationId: createStationId, type: createType })
                  .then((result) => {
                    if (mounted.current && seq === estimateSeq.current) setEstimate(result);
                  })
                  .catch((caught) => {
                    if (!mounted.current || seq !== estimateSeq.current) return;
                    const fallback = localFallbackEstimate(station, createType, disk);
                    if (fallback) setEstimate(fallback);
                    else setEstimateError(errorMessage(caught));
                  })
                  .finally(() => {
                    if (mounted.current && seq === estimateSeq.current) setEstimateLoading(false);
                  });
              }}
            >
              Повторить оценку
            </Button>
          )}
          {createError && (
            <p className="form-error" role="alert">
              {createError}
            </p>
          )}
        </div>
      </Modal>

      <ConfirmDialog
        open={deleteTarget !== null}
        title="Удалить резервную копию?"
        description="Архив будет удалён без возможности восстановления. Станция и её эфир не изменятся."
        confirmLabel="Удалить"
        danger
        busy={deleteBusy}
        onConfirm={() => void confirmDelete()}
        onCancel={() => setDeleteTarget(null)}
      />

      <ConfirmDialog
        open={restoreTarget !== null}
        title="Восстановить станцию из копии?"
        description={
          restoreTarget ? (
            <>
              Станция{' '}
              <strong>
                {restoreTarget.stationName ?? restoreTarget.stationSlug ?? restoreTarget.stationId}
              </strong>{' '}
              будет восстановлена из копии от{' '}
              {restoreTarget.createdAt ? formatDateTime(restoreTarget.createdAt) : 'неизвестной даты'} (
              {TYPE_LABELS[restoreTarget.type]}). Текущие данные этой станции будут заменены.
              Другие станции не затрагиваются.
              {(restoreTarget.requiresStop ?? null) === true
                ? ' Эфир станции будет остановлен на время восстановления.'
                : ' Если эфир запущен, он может быть остановлен на время восстановления.'}
              {restoreTarget.type === 'settings_data'
                ? ' Копия без аудио не восстанавливает утраченные музыкальные файлы.'
                : ''}
              {restoreTarget.sizeBytes !== null
                ? ` Ориентировочный размер копии: ${formatBytes(restoreTarget.sizeBytes)}.`
                : ''}
              {disk?.freeBytes !== null && disk?.freeBytes !== undefined
                ? ` Свободно на диске сейчас: ${formatBytes(disk.freeBytes)}.`
                : ''}
            </>
          ) : null
        }
        confirmLabel="Восстановить"
        danger
        busy={restoreBusy}
        onConfirm={() => void confirmRestore()}
        onCancel={() => setRestoreTarget(null)}
      />
    </Panel>
  );
}
