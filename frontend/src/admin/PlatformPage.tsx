import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  AlertTriangle,
  BarChart3,
  CheckCircle2,
  Cpu,
  HardDrive,
  RefreshCw,
  RotateCw,
  Save,
  Server,
  Settings2,
  XCircle,
} from 'lucide-react';
import {
  Button,
  Panel,
  ProgressBar,
  SelectField,
} from '../components/ui';
import { TimezoneSelect } from '../components/TimezoneSelect';
import { ErrorState, LoadingState, EmptyState } from '../components/States';
import { useToast } from '../components/Toasts';
import { useAuth } from '../lib/auth';
import { api, ApiError, errorMessage } from '../lib/api';
import { describeService } from '../lib/service-diagnostics';
import { useResource } from '../lib/hooks';
import {
  formatBytes,
  formatCount,
  formatDateTime,
  isValidTimeZone,
  transitionLabel,
} from '../lib/format';
import type {
  ApplyResultsSummary,
  PlatformDiskSettings,
  PlatformResources,
  StationConfig,
  StationSummary,
} from '../lib/types';
import { bytesToGib, gibToBytes } from '../lib/disk-space';
import { DomainsCard } from './DomainsCard';
import { PlatformAnuCard } from './PlatformAnuCard';
import { BackupsCard } from './BackupsCard';
import { ApplyOutcomeNotice } from '../components/ApplyOutcomeNotice';
import { SettingsLayout } from './SettingsLayout';
import { useUnsavedChanges } from '../lib/unsaved';
import { usePlatformOps } from '../lib/platform-ops';
import { RadioRestartDialog, RadioRestartStatus } from '../components/RadioRestartDialog';

const BITRATES = [96, 112, 128, 160, 192, 224, 256, 320];
const TRANSITIONS = ['after_track', 'immediate'];

function DefaultsCard({
  stations,
  configs,
  configsLoading,
  refreshToken,
  onSaved,
}: {
  stations: StationSummary[];
  configs: Record<string, StationConfig | null>;
  configsLoading: boolean;
  refreshToken: number;
  onSaved: () => void;
}) {
  const toast = useToast();
  const defaults = useResource(() => api.platform.defaults.get(), [refreshToken]);
  const [draft, setDraft] = useState<{
    bitrate: number;
    timezone: string;
    transition: string;
  } | null>(null);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [saved, setSaved] = useState(false);
  const [applySummary, setApplySummary] = useState<ApplyResultsSummary | null>(null);
  const [applyBitrate, setApplyBitrate] = useState(false);
  const [retrying, setRetrying] = useState(false);
  const [retryError, setRetryError] = useState<string | null>(null);
  const busyRef = useRef(false);

  const draftRef = useRef<{ bitrate: number; timezone: string; transition: string } | null>(null);
  const dirtyRef = useRef(false);

  useEffect(() => {
    if (!defaults.data) return;
    const next = {
      bitrate: defaults.data.bitrate,
      timezone: defaults.data.timezone,
      transition: defaults.data.transition,
    };
    if (!draftRef.current || !dirtyRef.current) {
      draftRef.current = next;
      dirtyRef.current = false;
      setDraft(next);
      setError(null);
    }
  }, [defaults.data]);

  const updateDraft = (patch: Partial<{ bitrate: number; timezone: string; transition: string }>) => {
    const base = draftRef.current ?? draft;
    if (!base) return;
    const next = { ...base, ...patch };
    draftRef.current = next;
    dirtyRef.current = Boolean(
      defaults.data &&
        (next.bitrate !== defaults.data.bitrate ||
          next.timezone !== defaults.data.timezone ||
          next.transition !== defaults.data.transition),
    );
    setDraft(next);
    setSaved(false);
    setError(null);
    setApplySummary(null);
    setApplyBitrate(false);
    setRetryError(null);
  };

  const dirty = Boolean(
    draft &&
      defaults.data &&
      (draft.bitrate !== defaults.data.bitrate ||
        draft.timezone !== defaults.data.timezone ||
        draft.transition !== defaults.data.transition),
  );
  useUnsavedChanges(dirty);
  const hasRawStations = Array.isArray(defaults.data?.raw?.stations);
  const affectedLoading = configsLoading && !hasRawStations;

  const changedFields = useMemo(() => {
    if (!draft || !defaults.data) return { bitrate: false, timezone: false, transition: false };
    return {
      bitrate: draft.bitrate !== defaults.data.bitrate,
      timezone: draft.timezone !== defaults.data.timezone,
      transition: draft.transition !== defaults.data.transition,
    };
  }, [draft, defaults.data]);

  const affected = useMemo(() => {
    if (!draft || !defaults.data) return { count: 0, bitrate: 0, timezone: 0, transition: 0, restartCount: 0, incomplete: false };
    const rawStations = defaults.data.raw?.stations;
    let entries: Array<{ slug: string | null; overrides: StationConfig['overrides'] }> | null = null;
    let incomplete = false;
    if (Array.isArray(rawStations)) {
      entries = rawStations
        .filter((item): item is Record<string, unknown> => typeof item === 'object' && item !== null)
        .map((item) => ({
          slug: typeof item.slug === 'string' ? item.slug : null,
          overrides: {
            bitrate: typeof item.bitrate_override === 'number' ? item.bitrate_override : null,
            timezone: typeof item.timezone_override === 'string' ? item.timezone_override : null,
            transition: typeof item.transition_override === 'string' ? item.transition_override : null,
          },
        }));
    } else {
      entries = [];
      for (const station of stations) {
        const config = configs[station.slug] ?? null;
        if (!config) {
          incomplete = true;
          continue;
        }
        entries.push({ slug: station.slug, overrides: config.overrides });
      }
    }
    let bitrateCount = 0;
    let timezoneCount = 0;
    let transitionCount = 0;
    let count = 0;
    let restartCount = 0;
    for (const entry of entries) {
      let hit = false;
      if (changedFields.bitrate && entry.overrides.bitrate === null) {
        bitrateCount += 1;
        hit = true;
        const liveStation = stations.find((station) => station.slug === entry.slug);
        if (!liveStation || liveStation.desired !== 'stopped') restartCount += 1;
      }
      if (changedFields.timezone && entry.overrides.timezone === null) {
        timezoneCount += 1;
        hit = true;
      }
      if (changedFields.transition && entry.overrides.transition === null) {
        transitionCount += 1;
        hit = true;
      }
      if (hit) count += 1;
    }
    return {
      count,
      bitrate: bitrateCount,
      timezone: timezoneCount,
      transition: transitionCount,
      restartCount,
      incomplete,
    };
  }, [stations, configs, changedFields, draft, defaults.data]);

  const save = async () => {
    if (!draft || !defaults.data || busyRef.current) return;
    if (!isValidTimeZone(draft.timezone)) {
      setError('Неизвестный часовой пояс');
      return;
    }
    busyRef.current = true;
    setSaving(true);
    setError(null);
    setRetryError(null);
    try {
      const next = await api.platform.defaults.update({
        bitrate: draft.bitrate,
        timezone: draft.timezone,
        transition: draft.transition,
        revision: defaults.data.revision,
      });
      dirtyRef.current = false;
      if (next) {
        const savedDraft = { bitrate: next.bitrate, timezone: next.timezone, transition: next.transition };
        draftRef.current = savedDraft;
        setDraft(savedDraft);
      }
      const summary = next.applyResults;
      const issue = summary && summary.status !== 'applied' ? summary : null;
      const bitrateTouched = Boolean(
        summary && (summary.restartRequired.length > 0 || summary.restartStations.length > 0),
      ) || (Array.isArray(next.raw.changed) && next.raw.changed.includes('bitrate'));
      setApplySummary(issue);
      setApplyBitrate(bitrateTouched);
      setSaved(!issue);
      if (!issue) {
        toast.notify('success', 'Настройки по умолчанию сохранены');
      } else if (issue.status === 'restart_required') {
        toast.notify('info', 'Настройки сохранены; для применения битрейта требуется перезапуск движка');
      } else if (issue.status === 'partial') {
        toast.notify(
          'error',
          `Настройки сохранены, но применены не на всех станциях (${issue.appliedCount} из ${issue.total})`,
        );
      } else {
        toast.notify('error', 'Настройки сохранены, но ни одна станция не получила изменения');
      }
      await defaults.reload(true);
      onSaved();
    } catch (caught) {
      setError(errorMessage(caught));
      if (caught instanceof ApiError && caught.status === 409) {
        // Берём актуальную ревизию, сохраняя черновик пользователя.
        await defaults.reload(true);
      }
    } finally {
      busyRef.current = false;
      setSaving(false);
    }
  };

  const retryApply = async () => {
    if (!defaults.data || retrying || busyRef.current) return;
    busyRef.current = true;
    setRetrying(true);
    setRetryError(null);
    try {
      const result = await api.platform.applyEffectiveSettings();
      const summary = result.applyResults;
      const issue = summary && summary.status !== 'applied' ? summary : null;
      if (issue) {
        setApplySummary(issue);
        const bitrateIssue =
          issue.restartRequired.length > 0 || issue.restartStations.length > 0;
        if (bitrateIssue) setApplyBitrate(true);
        setSaved(false);
        if (issue.status === 'restart_required') {
          toast.notify('info', 'Настройки применены; для части станций требуется перезапуск движка');
        } else if (issue.status === 'partial') {
          toast.notify(
            'error',
            `Повторное применение не удалось на части станций (${issue.appliedCount} из ${issue.total})`,
          );
        } else {
          toast.notify('error', 'Повторное применение не удалось ни на одной станции');
        }
      } else if (!result.ok) {
        const message = result.errorId
          ? `Не удалось применить настройки (ID: ${result.errorId})`
          : result.error ?? 'Не удалось применить настройки';
        setRetryError(message);
        toast.notify('error', message);
      } else {
        setApplySummary(null);
        setApplyBitrate(false);
        setSaved(true);
        toast.notify('success', 'Настройки применены на всех станциях');
      }
      await defaults.reload(true);
      onSaved();
    } catch (caught) {
      const message = errorMessage(caught);
      setRetryError(message);
      toast.notify('error', message);
    } finally {
      busyRef.current = false;
      setRetrying(false);
    }
  };

  return (
    <Panel className="settings-panel">
      <div className="panel-head">
        <div>
          <h2 className="panel-title">
            <Settings2 size={16} aria-hidden="true" /> Настройки по умолчанию
          </h2>
          <p className="panel-subtitle">Применяются к станциям без собственных настроек</p>
        </div>
        <Button
          variant="ghost"
          size="sm"
          icon={RefreshCw}
          onClick={() => {
            setApplySummary(null);
            setApplyBitrate(false);
            setRetryError(null);
            void defaults.reload();
          }}
          loading={defaults.loading && !defaults.data}
        >
          Обновить
        </Button>
      </div>
      {defaults.loading && !defaults.data ? (
        <LoadingState label="Загружаем настройки платформы…" rows={2} />
      ) : defaults.error && !defaults.data ? (
        <ErrorState message={defaults.error} onRetry={() => void defaults.reload()} />
      ) : draft ? (
        <div className="form-grid">
          <div className="form-grid form-grid--2">
            <SelectField
              label="Битрейт по умолчанию"
              value={String(draft.bitrate)}
              onChange={(event) => updateDraft({ bitrate: Number(event.target.value) })}
              disabled={saving}
            >
              {BITRATES.map((bitrate) => (
                <option key={bitrate} value={bitrate}>
                  {bitrate} кбит/с
                </option>
              ))}
              {!BITRATES.includes(draft.bitrate) && (
                <option value={draft.bitrate}>{draft.bitrate} кбит/с</option>
              )}
            </SelectField>
            <SelectField
              label="Переход по умолчанию"
              value={draft.transition}
              onChange={(event) => updateDraft({ transition: event.target.value })}
              disabled={saving}
            >
              <option value="after_track">После трека</option>
              <option value="immediate">Немедленно</option>
              {!TRANSITIONS.includes(draft.transition) && (
                <option value={draft.transition}>{transitionLabel(draft.transition)}</option>
              )}
            </SelectField>
          </div>
          <TimezoneSelect
            label="Часовой пояс расписания по умолчанию"
            value={draft.timezone}
            onChange={(value) => {
              if (value !== null) updateDraft({ timezone: value });
            }}
            allowDefault={false}
            disabled={saving}
            error={!isValidTimeZone(draft.timezone) ? 'Неизвестный часовой пояс' : null}
          />

          {dirty && (
            <div className="defaults-impact" role="status">
              {affectedLoading ? (
                <p>Считаем затронутые станции…</p>
              ) : affected.count > 0 ? (
                <p>
                  Будет затронуто станций: <strong>{affected.count}</strong>
                  {affected.bitrate > 0 && changedFields.bitrate ? ` · битрейт: ${affected.bitrate}` : ''}
                  {affected.timezone > 0 && changedFields.timezone ? ` · пояс: ${affected.timezone}` : ''}
                  {affected.transition > 0 && changedFields.transition ? ` · переход: ${affected.transition}` : ''}
                  {affected.incomplete ? ' (по доступным данным)' : ''}.
                </p>
              ) : (
                <p>Станций без собственных настроек по изменённым полям нет.</p>
              )}
              {!affectedLoading && changedFields.bitrate && affected.restartCount > 0 && (
                <div className="banner banner--warning" role="status">
                  <AlertTriangle size={16} aria-hidden="true" />
                  <div>
                    <strong>Потребуется перезапуск движка</strong>
                    <p>
                      Битрейт изменится у затронутых станций без собственного override. Для
                      применения потребуется перезапустить движок только работающих станций из них
                      ({affected.restartCount}); общий Icecast и остальные станции не перезапускаются.
                    </p>
                  </div>
                </div>
              )}
            </div>
          )}

          <div className="settings-actions">
            <Button
              variant="primary"
              icon={Save}
              onClick={() => void save()}
              loading={saving}
              disabled={!dirty || !isValidTimeZone(draft.timezone)}
            >
              Сохранить
            </Button>
            {dirty && <span className="save-state save-state--dirty">Есть изменения</span>}
            {!dirty && saved && <span className="save-state save-state--saved">Сохранено</span>}
          </div>
          {error && (
            <p className="form-error" role="alert">
              {error}
            </p>
          )}
          {applySummary && (
            <ApplyOutcomeNotice
              summary={applySummary}
              isOwner
              bitrateChanged={applyBitrate}
              onRetry={() => void retryApply()}
              retrying={retrying}
              retryError={retryError}
            />
          )}
        </div>
      ) : null}
    </Panel>
  );
}

function MetricLine({
  label,
  value,
  progress,
}: {
  label: string;
  value: string;
  progress?: number | null;
}) {
  return (
    <div className="resource-line">
      <div className="resource-line__head">
        <span className="resource-line__label">{label}</span>
        <span className="resource-line__value">{value}</span>
      </div>
      {progress !== undefined && progress !== null && (
        <ProgressBar value={progress} label={label} />
      )}
    </div>
  );
}

function ResourcesCard({
  resources,
  loading,
  error,
  onRetry,
}: {
  resources: PlatformResources | null;
  loading: boolean;
  error: string | null;
  onRetry: () => void;
}) {
  const data = resources;
  const memProgress =
    data?.memoryTotalBytes && data.memoryTotalBytes > 0 && data.memoryUsedBytes !== null
      ? data.memoryUsedBytes / data.memoryTotalBytes
      : null;
  const disk = data?.disk;
  const diskProgress =
    disk && disk.totalBytes && disk.totalBytes > 0 && disk.usedBytes !== null
      ? disk.usedBytes / disk.totalBytes
      : null;
  return (
    <Panel className="settings-panel">
      <div className="panel-head">
        <div>
          <h2 className="panel-title">
            <BarChart3 size={16} aria-hidden="true" /> Ресурсы сервера
          </h2>
          <p className="panel-subtitle">Фактическое использование VPS платформой</p>
        </div>
        <Button variant="ghost" size="sm" icon={RefreshCw} onClick={onRetry} loading={loading}>
          Обновить
        </Button>
      </div>
      {loading && !data ? (
        <LoadingState label="Замеряем ресурсы сервера…" rows={3} />
      ) : error && !data ? (
        <ErrorState message={error} onRetry={onRetry} />
      ) : data ? (
        <div className="resources-grid">
          <section className="resources-group" aria-label="Процессор">
            <h3 className="resources-group__title">
              <Cpu size={15} aria-hidden="true" /> CPU
            </h3>
            <MetricLine
              label="Загрузка"
              value={
                data.cpuPercent !== null
                  ? `${data.cpuPercent.toLocaleString('ru-RU', { maximumFractionDigits: 1 })}%`
                  : 'Неизвестно'
              }
              progress={data.cpuPercent !== null ? data.cpuPercent / 100 : null}
            />
            {data.cpuCores !== null && <p className="panel-note">Ядер: {data.cpuCores}</p>}
            {data.loadAverage && data.loadAverage.length > 0 && (
              <p className="panel-note">
                Load average: {data.loadAverage.map((value) => value.toFixed(2)).join(' / ')}
              </p>
            )}
          </section>

          <section className="resources-group" aria-label="Память">
            <h3 className="resources-group__title">RAM</h3>
            {data.memoryTotalBytes !== null ? (
              <>
                <MetricLine
                  label="Использовано"
                  value={`${formatBytes(data.memoryUsedBytes)} из ${formatBytes(data.memoryTotalBytes)}`}
                  progress={memProgress}
                />
                {data.memoryFreeBytes !== null && (
                  <p className="panel-note">Свободно: {formatBytes(data.memoryFreeBytes)}</p>
                )}
              </>
            ) : (
              <p className="panel-note">Данные о памяти недоступны</p>
            )}
          </section>

          <section className="resources-group" aria-label="Диск">
            <h3 className="resources-group__title">
              <HardDrive size={15} aria-hidden="true" /> Диск
            </h3>
            {disk && disk.totalBytes !== null && disk.freeBytes !== null ? (
              <>
                <MetricLine
                  label="Занято"
                  value={`${formatBytes(disk.usedBytes)} из ${formatBytes(disk.totalBytes)}`}
                  progress={diskProgress}
                />
                <p className="panel-note">
                  Свободно: {formatBytes(disk.freeBytes)}
                  {data.backupsBytes !== null ? ` · резервные копии: ${formatBytes(data.backupsBytes)}` : ''}
                </p>
              </>
            ) : (
              <p className="panel-note">Данные о диске недоступны</p>
            )}
            {data.musicBytes !== null && (
              <p className="panel-note">Музыка: {formatBytes(data.musicBytes)}</p>
            )}
            {data.tempBytes !== null && (
              <p className="panel-note">Временные файлы: {formatBytes(data.tempBytes)}</p>
            )}
            {data.stationsCount !== null && (
              <p className="panel-note">Станций: {formatCount(data.stationsCount)}</p>
            )}
          </section>
        </div>
      ) : null}
    </Panel>
  );
}

const serviceTone: Record<string, string> = {
  active: 'dot--live',
  inactive: 'dot--idle',
  failed: 'dot--error',
  starting: 'dot--pending',
  unknown: 'dot--idle',
};

function ServicesCard() {
  const ops = usePlatformOps();
  const services = ops.services;
  const [restartOpen, setRestartOpen] = useState(false);
  const loading = ops.servicesLoading;
  const error = ops.servicesError;

  return (
    <Panel className="settings-panel">
      <div className="panel-head">
        <div>
          <h2 className="panel-title">
            <Server size={16} aria-hidden="true" /> Общие службы
          </h2>
          <p className="panel-subtitle">
            Icecast, gateway, станционные службы и операции перезапуска платформы
          </p>
        </div>
        <div className="panel-head__actions services-card__actions">
          <Button
            variant="ghost"
            size="sm"
            icon={RefreshCw}
            onClick={() => void ops.refreshServices()}
            loading={loading}
          >
            Обновить
          </Button>
          <Button
            variant="danger"
            size="sm"
            icon={RotateCw}
            onClick={() => setRestartOpen(true)}
            disabled={ops.operationActive}
            title={
              ops.operationActive
                ? 'Перезапуск радиоплатформы уже выполняется'
                : 'Перезапустить gateway и общие службы всех радиостанций'
            }
          >
            Перезапустить радиоплатформу
          </Button>
        </div>
      </div>
      <RadioRestartStatus showLatest />
      {loading && !services ? (
        <LoadingState label="Проверяем общие службы…" rows={3} />
      ) : error && !services ? (
        <ErrorState message={error} onRetry={() => void ops.refreshServices()} />
      ) : services && services.services.length > 0 ? (
        <>
          <ul className="service-list">
            {services.services.map((service) => {
              const view = describeService(service);
              const diagnosticIds = view.idsText;
              return (
                <li key={`${service.id}-${service.unit ?? ''}`} className="service-row">
                  <span
                    className={`dot ${serviceTone[view.state] ?? 'dot--idle'}`}
                    aria-hidden="true"
                  />
                  <span className="service-row__name">{service.label}</span>
                  <span className="service-row__state">
                    {view.state === 'active' ? (
                      <CheckCircle2 size={14} aria-hidden="true" />
                    ) : view.state === 'failed' ? (
                      <XCircle size={14} aria-hidden="true" />
                    ) : null}
                    {view.stateLabel}
                  </span>
                  <span className="service-row__time">
                    {service.lastStart
                      ? `Последний запуск: ${formatDateTime(service.lastStart)}`
                      : 'Запуск не зафиксирован'}
                  </span>
                  {service.detail && <span className="service-row__detail">{service.detail}</span>}
                  {(view.errorText || diagnosticIds) && (
                    <span className="service-row__error">
                      {view.errorText && <span>{view.errorText}</span>}
                      {diagnosticIds && (
                        <span className="service-row__error-id">
                          ID ошибки: {diagnosticIds}
                        </span>
                      )}
                    </span>
                  )}
                </li>
              );
            })}
          </ul>
          {services.stations.length > 0 && (
            <ul className="service-stations" aria-label="Службы станций">
              {services.stations.map((station) => {
                const maintenance = station.maintenance;
                const backend = station.backend?.status ?? 'unknown';
                const engine = station.engine?.status ?? 'unknown';
                const bad = backend === 'failed' || engine === 'failed';
                const active = backend === 'active' && engine === 'active' && !maintenance;
                return (
                  <li key={station.id} className="service-station-row">
                    <span
                      className={`dot ${
                        maintenance
                          ? 'dot--pending'
                          : bad
                            ? 'dot--error'
                            : active
                              ? 'dot--live'
                              : 'dot--idle'
                      }`}
                      aria-hidden="true"
                    />
                    <span className="service-station-row__name">{station.name}</span>
                    <span className="service-station-row__state">
                      {maintenance ? 'Обслуживание' : bad ? 'Ошибка' : active ? 'Работает' : 'Остановлен'}
                    </span>
                    <span className="service-station-row__detail">
                      backend: {backend}, движок: {engine}
                    </span>
                  </li>
                );
              })}
            </ul>
          )}
          {error && (
            <p className="form-error" role="alert">
              {error}
            </p>
          )}
        </>
      ) : (
        <EmptyState compact title="Нет данных об общих службах" description="Сервер не вернул список служб." />
      )}
      <RadioRestartDialog open={restartOpen} onClose={() => setRestartOpen(false)} />
    </Panel>
  );
}

function DiskReserveCard({
  refreshToken,
  onSaved,
}: {
  refreshToken: number;
  onSaved: () => void;
}) {
  const toast = useToast();
  const settings = useResource(() => api.platform.disk.get(), [refreshToken]);
  const [value, setValue] = useState('');
  const [dirty, setDirty] = useState(false);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [saved, setSaved] = useState(false);

  useEffect(() => {
    if (!settings.data || dirty) return;
    setValue(String(bytesToGib(settings.data.reserveBytes)));
  }, [settings.data, dirty]);

  const parsed = Number(value.replace(',', '.'));
  const minBytes = settings.data?.minReserveBytes ?? 0;
  const numeric = Number.isFinite(parsed) && parsed >= 0;
  const nextBytes = numeric ? gibToBytes(parsed) : null;
  const belowMin = nextBytes !== null && minBytes > 0 && nextBytes < minBytes;
  const parsedValid = nextBytes !== null && !belowMin;
  useUnsavedChanges(dirty);

  const save = async () => {
    if (saving || !settings.data) return;
    if (!numeric || nextBytes === null) {
      setError('Укажите неотрицательное число гигабайт');
      return;
    }
    if (belowMin) {
      setError(`Минимальный системный резерв: ${formatBytes(minBytes)}`);
      return;
    }
    setSaving(true);
    setError(null);
    try {
      const updated: PlatformDiskSettings = await api.platform.disk.update(nextBytes);
      setValue(String(bytesToGib(updated.reserveBytes)));
      setDirty(false);
      setSaved(true);
      toast.notify('success', 'Системный резерв диска сохранён');
      await settings.reload(true);
      onSaved();
    } catch (caught) {
      setError(errorMessage(caught));
    } finally {
      setSaving(false);
    }
  };

  return (
    <Panel className="settings-panel">
      <div className="panel-head">
        <div>
          <h2 className="panel-title">
            <HardDrive size={16} aria-hidden="true" /> Системный резерв диска
          </h2>
          <p className="panel-subtitle">
            Единый резерв для всех станций. Защищает VPS и Adminbot от заполнения диска.
          </p>
        </div>
        <Button
          variant="ghost"
          size="sm"
          icon={RefreshCw}
          onClick={() => void settings.reload()}
          loading={settings.loading && !settings.data}
        >
          Обновить
        </Button>
      </div>
      {settings.loading && !settings.data ? (
        <LoadingState label="Загружаем настройки резерва…" rows={2} />
      ) : settings.error && !settings.data ? (
        <ErrorState message={settings.error} onRetry={() => void settings.reload()} />
      ) : settings.data ? (
        <div className="form-grid">
          <label className="field" htmlFor="platform-disk-reserve-gib">
            <span className="field__label">Резерв, ГБ</span>
            <input
              id="platform-disk-reserve-gib"
              className="input"
              type="number"
              inputMode="decimal"
              min={minBytes > 0 ? String(bytesToGib(minBytes)) : '0'}
              step="0.25"
              value={value}
              disabled={saving}
              onChange={(event) => {
                setValue(event.target.value);
                setDirty(true);
                setSaved(false);
                setError(null);
              }}
            />
            <span className="field__hint">
              Сейчас на сервере: {formatBytes(settings.data.reserveBytes)} ({settings.data.reserveBytes} Б)
              {minBytes > 0 ? ` · минимум: ${formatBytes(minBytes)}` : ''}
              {nextBytes !== null && dirty
                ? ` · будет сохранено: ${formatBytes(nextBytes)} (${nextBytes} Б)`
                : ''}
            </span>
          </label>
          <div className="settings-actions">
            <Button
              variant="primary"
              icon={Save}
              onClick={() => void save()}
              loading={saving}
              disabled={!dirty || !parsedValid}
            >
              Сохранить резерв
            </Button>
            {dirty && <span className="save-state save-state--dirty">Есть изменения</span>}
            {!dirty && saved && <span className="save-state save-state--saved">Сохранено</span>}
          </div>
          {error && (
            <p className="form-error" role="alert">
              {error}
            </p>
          )}
        </div>
      ) : null}
    </Panel>
  );
}

export function PlatformPage() {
  const auth = useAuth();
  const [refreshToken, setRefreshToken] = useState(0);
  const [configs, setConfigs] = useState<Record<string, StationConfig | null>>({});
  const [configsLoading, setConfigsLoading] = useState(true);
  const mounted = useRef(true);

  const resources = useResource(() => api.platform.resources(), [], { pollMs: 30000 });
  const platformOps = usePlatformOps();

  const loadConfigs = useCallback(async () => {
    setConfigsLoading(true);
    const result: Record<string, StationConfig | null> = {};
    await Promise.allSettled(
      auth.stations.map(async (station) => {
        try {
          result[station.slug] = await api.stations.config(station.slug);
        } catch {
          result[station.slug] = null;
        }
      }),
    );
    if (mounted.current) {
      setConfigs({ ...result });
      setConfigsLoading(false);
    }
  }, [auth.stations]);

  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
    };
  }, []);

  useEffect(() => {
    void loadConfigs();
  }, [loadConfigs]);

  const refreshAll = () => {
    setRefreshToken((value) => value + 1);
    void resources.reload();
    void platformOps.refreshServices();
    void loadConfigs();
  };

  const resourcesValue = resources.data;
  const refreshResources = useCallback(() => {
    void resources.reload(true);
  }, [resources]);

  return (
    <SettingsLayout
      activeTab="platform"
      subtitle="Глобальные настройки, инфраструктура и обслуживание"
      actions={
        <Button variant="ghost" size="sm" icon={RefreshCw} onClick={refreshAll}>
          Обновить
        </Button>
      }
    >
      <div className="settings-grid">
        <DefaultsCard
          stations={auth.stations}
          configs={configs}
          configsLoading={configsLoading}
          refreshToken={refreshToken}
          onSaved={() => {
            void loadConfigs();
            void resources.reload(true);
          }}
        />
        <PlatformAnuCard refreshToken={refreshToken} />
        <DomainsCard refreshToken={refreshToken} />
        <ResourcesCard
          resources={resourcesValue}
          loading={resources.loading}
          error={resources.error}
          onRetry={() => void resources.reload()}
        />
        <DiskReserveCard
          refreshToken={refreshToken}
          onSaved={() => {
            void resources.reload(true);
          }}
        />
        <BackupsCard
          stations={auth.stations}
          resources={resourcesValue}
          resourcesLoading={resources.loading}
          resourcesError={resources.error}
          onRefreshResources={refreshResources}
          onRestored={() => {
            void auth.refreshStations();
            void loadConfigs();
          }}
        />
        <ServicesCard />
      </div>
    </SettingsLayout>
  );
}
