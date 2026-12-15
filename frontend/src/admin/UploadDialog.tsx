import { useEffect, useMemo, useRef, useState } from 'react';
import {
  AlertTriangle,
  Check,
  CircleAlert,
  Clock3,
  ListChecks,
  RefreshCw,
  SkipForward,
  Upload,
  X,
} from 'lucide-react';
import { Button, ProgressBar, Spinner } from '../components/ui';
import { pluralRu } from '../lib/format';
import { Modal } from '../components/Modal';
import { InlineError } from '../components/States';
import { useUploads } from '../lib/uploads';
import type { LocalUploadItem } from '../lib/uploads';
import { pendingUploadBytes } from '../lib/upload-state';
import type { UploadBatchItem, UploadItemState } from '../lib/types';
import { duplicateReasonLabel } from '../lib/media';
import { formatBytes } from '../lib/format';
import { UPLOAD_ACCEPT } from '../lib/upload';
import {
  diskSpaceAriaLabel,
  diskSpaceSegments,
  diskSpaceWarning,
  diskSpaceWarningText,
} from '../lib/disk-space';

type UploadFilter = 'all' | 'matches' | 'added' | 'replaced' | 'errors';

const STATE_LABELS: Record<UploadItemState, string> = {
  queued: 'Ожидает',
  uploading: 'Загружается',
  processing: 'Обрабатывается',
  added: 'Добавлен',
  pending: 'Требует решения',
  saved: 'Сохранён как дубликат',
  replaced: 'Заменён',
  skipped: 'Пропущен',
  cancelled: 'Отменён',
  error: 'Ошибка',
};

const FILTERS: Array<{ value: UploadFilter; label: string }> = [
  { value: 'all', label: 'Все' },
  { value: 'matches', label: 'Совпадения' },
  { value: 'added', label: 'Добавленные' },
  { value: 'replaced', label: 'Заменённые' },
  { value: 'errors', label: 'Ошибки' },
];

function statusIcon(state: UploadItemState | LocalUploadItem['status']) {
  if (state === 'added' || state === 'saved') return <Check size={14} aria-hidden="true" />;
  if (state === 'replaced') return <RefreshCw size={14} aria-hidden="true" />;
  if (state === 'pending') return <ListChecks size={14} aria-hidden="true" />;
  if (state === 'error') return <CircleAlert size={14} aria-hidden="true" />;
  if (state === 'uploading' || state === 'processing') return <Spinner size={13} />;
  if (state === 'skipped') return <SkipForward size={14} aria-hidden="true" />;
  if (state === 'cancelled') return <X size={14} aria-hidden="true" />;
  return <Clock3 size={14} aria-hidden="true" />;
}

function statusTone(state: string): string {
  if (state === 'added' || state === 'saved' || state === 'replaced') return 'is-ok';
  if (state === 'pending') return 'is-warn';
  if (state === 'error') return 'is-error';
  return '';
}

interface UploadRow {
  key: string;
  filename: string;
  size: number | null;
  state: UploadItemState | LocalUploadItem['status'];
  error: string | null;
  decision: UploadBatchItem['decision'];
  reason: UploadBatchItem['reason'];
  local: LocalUploadItem | null;
  server: UploadBatchItem | null;
}

interface UploadDialogProps {
  open: boolean;
  onClose: () => void;
  onOpenDecisions: (pendingId?: string) => void;
  maxUploadMb: number;
  settingsUnavailable: boolean;
}

export function UploadDialog({
  open,
  onClose,
  onOpenDecisions,
  maxUploadMb,
  settingsUnavailable,
}: UploadDialogProps) {
  const {
    batch,
    batchError,
    localItems,
    uploading,
    disk,
    diskLoading,
    diskError,
    refreshDisk,
    preflight,
    confirmPreflight,
    addFiles,
    retry,
    cancelBatch,
    clearBatch,
  } = useUploads();
  const [filter, setFilter] = useState<UploadFilter>('all');
  const listRef = useRef<HTMLUListElement | null>(null);

  const pending = batch?.items.filter((item) => item.state === 'pending' && !item.decision) ?? [];

  const rows = useMemo<UploadRow[]>(() => {
    const localRows: UploadRow[] = localItems.map((item) => ({
      key: `local-${item.key}`,
      filename: item.file.name,
      size: item.file.size,
      state: item.status,
      error: item.error,
      decision: null,
      reason: null,
      local: item,
      server: null,
    }));
    const serverRows: UploadRow[] = (batch?.items ?? []).map((item) => ({
      key: `server-${item.id}`,
      filename: item.filename,
      size: item.size,
      state: item.state,
      error: item.error,
      decision: item.decision,
      reason: item.reason,
      local: null,
      server: item,
    }));
    const combined = [...localRows, ...serverRows];
    switch (filter) {
      case 'matches':
        return combined.filter((row) => row.state === 'pending' && !row.decision);
      case 'added':
        return combined.filter((row) => row.state === 'added' || row.state === 'saved');
      case 'replaced':
        return combined.filter((row) => row.state === 'replaced');
      case 'errors':
        return combined.filter((row) => row.state === 'error');
      default:
        return combined;
    }
  }, [batch, localItems, filter]);

  const totalBytes =
    localItems.reduce((sum, item) => sum + item.file.size, 0) +
    (batch?.items.reduce((sum, item) => sum + (item.size ?? 0), 0) ?? 0);
  const settledBytes =
    batch?.items.reduce((sum, item) => {
      if (item.state === 'queued' || item.state === 'uploading') return sum;
      return sum + (item.size ?? 0);
    }, 0) ?? 0;
  const uploadingBytes = localItems.reduce(
    (sum, item) =>
      item.status === 'uploading' ? sum + (item.file.size * item.progress) / 100 : sum,
    0,
  );
  const progress = totalBytes > 0 ? Math.min(1, (settledBytes + uploadingBytes) / totalBytes) : 0;
  const totalFiles = (batch?.items.length ?? 0) + localItems.length;
  const settledFiles =
    (batch?.items.filter((item) => item.state !== 'queued' && item.state !== 'uploading').length ??
      0) + localItems.filter((item) => item.status === 'error').length;

  const errorSignature = rows
    .filter((row) => row.state === 'error')
    .map((row) => `${row.key}:${row.error ?? ''}`)
    .join('|');

  useEffect(() => {
    if (!open || !errorSignature) return;
    const frame = window.requestAnimationFrame(() => {
      const container = listRef.current;
      const errorRow = container?.querySelector<HTMLElement>('.upload-item--error');
      if (!errorRow) return;
      errorRow.scrollIntoView({ block: 'nearest' });
    });
    return () => window.cancelAnimationFrame(frame);
  }, [errorSignature, open]);

  const added = batch?.counts.added ?? 0;
  const replaced = batch?.counts.replaced ?? 0;
  const needsDecision = batch?.counts.pending ?? 0;
  const errors = (batch?.counts.errors ?? 0) + localItems.filter((item) => item.status === 'error').length;
  const active = uploading || (batch?.counts.pending ?? 0) > 0;

  const localSignature = localItems
    .map((item) => `${item.key}:${item.file.size}:${item.status}:${item.preflight}`)
    .join('|');
  const batchSignature = batch
    ? `${batch.id}:${batch.items.length}:${batch.status}:${batch.counts.added}:${batch.counts.errors}:${batch.counts.replaced}`
    : '';

  useEffect(() => {
    if (!open) return;
    void refreshDisk();
  }, [open, localSignature, batchSignature, uploading, refreshDisk]);

  useEffect(() => {
    if (!open) return;
    const interval = window.setInterval(
      () => void refreshDisk(),
      uploading || active ? 2000 : 5000,
    );
    return () => window.clearInterval(interval);
  }, [open, uploading, active, refreshDisk]);

  // Только ещё не отправленные файлы: объём загружающихся уже учтён
  // серверным available_bytes через резервирование/запись ledger.
  const pendingBytes = pendingUploadBytes(localItems);
  const liveWarning = diskSpaceWarning(disk, pendingBytes);
  const heldWarning = preflight.phase === 'held' && preflight.availableBytes !== null
    ? { selectedBytes: preflight.selectedBytes, availableBytes: preflight.availableBytes }
    : null;
  const warning = heldWarning ?? liveWarning;
  const segments = diskSpaceSegments(disk);

  const close = () => {
    onClose();
  };

  const finish = () => {
    clearBatch();
    onClose();
  };

  return (
    <Modal
      open={open}
      onClose={close}
      title="Загрузка музыки"
      size="lg"
      description={
        active
          ? 'Диалог можно закрыть — загрузка и обработка продолжатся, вернуться к ним можно из медиатеки.'
          : `MP3, FLAC, OGG, M4A · до ${maxUploadMb} МБ на файл${
              settingsUnavailable ? ' · лимит из настроек недоступен, показано значение по умолчанию' : ''
            }`
      }
      footer={
        <>
          <div className="upload-footer__actions">
            {needsDecision > 0 && !uploading && (
              <Button
                variant="secondary"
                icon={ListChecks}
                onClick={() => onOpenDecisions(pending[0]?.id)}
              >
                Просмотреть совпадения ({needsDecision})
              </Button>
            )}
            {active ? (
              <Button variant="ghost" icon={X} onClick={() => void cancelBatch()}>
                Отменить
              </Button>
            ) : totalFiles > 0 ? (
              <Button variant="ghost" onClick={finish}>
                Скрыть
              </Button>
            ) : null}
          </div>
        </>
      }
    >
      <div className="upload-disk" role="group" aria-label="Место на диске сервера">
        <div className="upload-disk__head">
          <span className="upload-disk__title">Место на диске</span>
          <button
            type="button"
            className="icon-btn icon-btn--sm upload-disk__refresh"
            aria-label="Обновить данные о месте на диске"
            onClick={() => void refreshDisk()}
            disabled={diskLoading}
          >
            <RefreshCw size={13} aria-hidden="true" />
          </button>
        </div>
        {diskError ? (
          <div className="upload-disk__error" role="status">
            <CircleAlert size={14} aria-hidden="true" />
            <span>{diskError}</span>
            <Button variant="secondary" size="sm" onClick={() => void refreshDisk()}>
              Повторить
            </Button>
          </div>
        ) : !disk ? (
          <div className="upload-disk__loading" role="status">
            <Spinner size={13} /> Загружаем данные о месте на диске…
          </div>
        ) : (
          <>
            <div
              className="upload-disk__bar"
              role="img"
              aria-label={diskSpaceAriaLabel(disk)}
            >
              {segments.map((segment) => (
                <span
                  key={segment.key}
                  className={`upload-disk__seg upload-disk__seg--${segment.key}`}
                  style={{ width: `${segment.percent}%` }}
                />
              ))}
            </div>
            <div className="upload-disk__legend">
              <span className="upload-disk__legend-item">
                <i className="upload-disk__swatch upload-disk__swatch--used" aria-hidden="true" />
                Занято {formatBytes(disk.usedBytes)}
              </span>
              <span className="upload-disk__legend-item">
                <i className="upload-disk__swatch upload-disk__swatch--available" aria-hidden="true" />
                Доступно для загрузки {formatBytes(disk.availableBytes)}
              </span>
              <span className="upload-disk__legend-item">
                <i className="upload-disk__swatch upload-disk__swatch--reserve" aria-hidden="true" />
                Системный резерв {formatBytes(disk.systemReserveBytes)}
              </span>
              {disk.reservedBytes > 0 && (
                <span className="upload-disk__legend-item">
                  <i className="upload-disk__swatch upload-disk__swatch--reserved" aria-hidden="true" />
                  Резервируется операциями {formatBytes(disk.reservedBytes)}
                </span>
              )}
              <span className="upload-disk__total">Всего {formatBytes(disk.totalBytes)}</span>
            </div>
          </>
        )}
        {warning && (
          <div className="upload-disk-warning" role="alert">
            <AlertTriangle size={15} aria-hidden="true" />
            <div className="upload-disk-warning__body">
              <span>{diskSpaceWarningText(warning)}</span>
              {preflight.phase === 'held' && (
                <Button variant="secondary" size="sm" onClick={confirmPreflight}>
                  Всё равно загрузить
                </Button>
              )}
            </div>
          </div>
        )}
      </div>

      <div className="upload-progress" role="group" aria-label="Общий прогресс загрузки">
        <div className="upload-progress__head">
          <span>
            {uploading ? (
              <span className="inline-loading">
                <Spinner size={14} /> Загрузка…
              </span>
            ) : preflight.phase === 'checking' ? (
              'Проверяем свободное место…'
            ) : preflight.phase === 'held' ? (
              'Загрузка ждёт подтверждения'
            ) : totalFiles > 0 ? (
              `Обработано ${settledFiles} из ${totalFiles}`
            ) : (
              'Файлы ещё не выбраны'
            )}
          </span>
          <span className="upload-progress__percent">{Math.round(progress * 100)}%</span>
        </div>
        <ProgressBar value={progress} label="Общий прогресс загрузки" />
        <div className="upload-counters">
          <span className="upload-footer__count is-ok">Добавлено: {added}</span>
          {replaced > 0 && (
            <span className="upload-footer__count is-accent">Заменено: {replaced}</span>
          )}
          <span className="upload-footer__count is-warn">Требуют решения: {needsDecision}</span>
          <span className="upload-footer__count is-error">Ошибки: {errors}</span>
        </div>
      </div>

      {needsDecision > 0 && (
        <div className="upload-matches" role="status">
          <span className="upload-matches__icon">
            <ListChecks size={18} aria-hidden="true" />
          </span>
          <div className="upload-matches__text">
            <strong>Обнаружено {needsDecision}{' '}{pluralRu(needsDecision, ['совпадение', 'совпадения', 'совпадений'])}</strong>
            <span>Файлы сохранены во временном хранилище и ждут решения.</span>
          </div>
          <Button
            variant="secondary"
            size="sm"
            icon={ListChecks}
            onClick={() => onOpenDecisions(pending[0]?.id)}
          >
            Просмотреть совпадения ({needsDecision})
          </Button>
        </div>
      )}

      <label className="dropzone">
        <input
          type="file"
          multiple
          accept={UPLOAD_ACCEPT}
          className="visually-hidden"
          aria-label="Выбрать аудиофайлы для загрузки"
          onChange={(event) => {
            addFiles(Array.from(event.target.files ?? []));
            event.target.value = '';
          }}
        />
        <Upload size={22} aria-hidden="true" />
        <span className="dropzone__title">Перетащите файлы сюда или выберите на диске</span>
        <span className="dropzone__hint">
          Совпадение по хешу или тегам не заменяет трек само по себе: сохраните копию, замените
          существующий трек или пропустите файл — решение принимаете вы.
        </span>
      </label>

      {batchError && <InlineError message={batchError} />}

      <div className="upload-filters" role="tablist" aria-label="Фильтр файлов загрузки">
        {FILTERS.filter((entry) => entry.value !== 'replaced' || replaced > 0).map((entry) => (
          <button
            key={entry.value}
            type="button"
            role="tab"
            aria-selected={filter === entry.value}
            className={`upload-filter ${filter === entry.value ? 'is-active' : ''}`.trim()}
            onClick={() => setFilter(entry.value)}
          >
            {entry.label}
            {entry.value === 'matches' && needsDecision > 0 ? ` (${needsDecision})` : ''}
            {entry.value === 'replaced' && replaced > 0 ? ` (${replaced})` : ''}
          </button>
        ))}
      </div>

      {rows.length === 0 ? (
        <p className="upload-empty">
          {totalFiles === 0
            ? 'Выберите аудиофайлы — они появятся здесь с состоянием каждого файла.'
            : 'В этом фильтре пока нет файлов.'}
        </p>
      ) : (
        <ul className="upload-list upload-list--dialog" ref={listRef}>
          {rows.map((row) => (
            <li key={row.key} className={`upload-item upload-item--${row.state}`}>
              <span className={`upload-item__icon ${statusTone(row.state)}`.trim()} aria-hidden="true">
                {statusIcon(row.state)}
              </span>
              <div className="upload-item__main">
                <span className="upload-item__name" title={row.filename}>
                  {row.filename}
                </span>
                <span
                  className="upload-item__meta"
                  title={row.error ? `${formatBytes(row.size)} · ${row.error}` : undefined}
                >
                  {formatBytes(row.size)}
                  {row.reason && row.state === 'pending' ? ` · ${duplicateReasonLabel(row.reason)}` : ''}
                  {row.error ? ` · ${row.error}` : ''}
                </span>
              </div>
              {row.state === 'uploading' && row.local ? (
                <div className="upload-item__progress">
                  <ProgressBar value={row.local.progress / 100} label={`Загрузка ${row.filename}`} />
                  <span>{row.local.progress}%</span>
                </div>
              ) : (
                <span className={`upload-item__status ${statusTone(row.state)}`.trim()}>
                  {row.state === 'pending' && row.decision
                    ? row.decision === 'save'
                      ? 'Сохранён как дубликат'
                      : row.decision === 'replace'
                        ? 'Заменён'
                        : 'Пропущен'
                    : row.local && row.state === 'queued' && row.local.preflight === 'held'
                      ? 'Ожидает подтверждения'
                      : row.local && row.state === 'queued' && row.local.preflight === 'checking'
                        ? 'Проверяем место'
                        : STATE_LABELS[row.state as UploadItemState]}
                </span>
              )}
              <div className="upload-item__actions">
                {row.server && row.server.state === 'pending' && !row.server.decision && (
                  <Button
                    variant="secondary"
                    size="sm"
                    onClick={() => onOpenDecisions(row.server?.id)}
                  >
                    Проверить совпадение
                  </Button>
                )}
                {row.local && row.local.status === 'error' && row.local.error !== 'Загрузка отменена' && (
                  <Button
                    variant="ghost"
                    size="sm"
                    icon={RefreshCw}
                    onClick={() => retry(row.local?.key ?? '')}
                  >
                    Повторить
                  </Button>
                )}
              </div>
            </li>
          ))}
        </ul>
      )}
    </Modal>
  );
}
