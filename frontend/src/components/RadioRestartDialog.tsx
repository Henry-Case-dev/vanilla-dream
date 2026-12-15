import { useEffect, useState } from 'react';
import { AlertTriangle, RefreshCw, RotateCw } from 'lucide-react';
import { Button } from './ui';
import { Modal } from './Modal';
import { usePlatformOps } from '../lib/platform-ops';
import { useAuth } from '../lib/auth';
import type { PlatformActionError } from '../lib/platform-ops';
import type { PlatformOperation } from '../lib/types';

function idsText(ids: string[]): string | null {
  const unique = Array.from(new Set(ids.filter(Boolean)));
  return unique.length > 0 ? unique.join(' / ') : null;
}

function operationStatusLabel(status: string): string {
  switch (status.trim().toLowerCase()) {
    case 'queued':
    case 'pending':
    case 'accepted':
      return 'в очереди';
    case 'running':
    case 'in_progress':
    case 'inprogress':
    case 'restarting':
    case 'started':
    case 'processing':
      return 'выполняется';
    case 'completed':
    case 'complete':
    case 'succeeded':
    case 'success':
    case 'done':
    case 'finished':
    case 'ok':
      return 'завершено';
    case 'failed':
    case 'failure':
    case 'error':
      return 'ошибка';
    case 'cancelled':
    case 'canceled':
    case 'aborted':
      return 'отменено';
    default:
      return status || 'неизвестно';
  }
}

export function RadioRestartStatus({ showLatest = true }: { showLatest?: boolean }) {
  const ops = usePlatformOps();
  const phase = ops.operationPhase;
  const latest = ops.operation ?? ops.services?.platformOperation ?? null;
  const error: PlatformActionError | null =
    ops.operationError ?? (phase === 'failed' ? { message: 'Операция завершилась с ошибкой.', diagnosticIds: [] } : null);

  const phaseMessage = (() => {
    switch (phase) {
      case 'queued':
        return 'Перезапуск радиоплатформы поставлен в очередь…';
      case 'running':
        return 'Перезапуск радиоплатформы выполняется…';
      case 'reconnecting':
        return 'Переподключение к gateway… Ждём возвращения сервиса и подтверждения операции.';
      case 'verifying':
        return 'Операция завершена. Проверяем службы после возврата gateway…';
      case 'completed':
        return 'Перезапуск радиоплатформы завершён. Службы отвечают.';
      case 'failed':
        return error?.message ?? 'Не удалось подтвердить завершение перезапуска радиоплатформы.';
      default:
        return null;
    }
  })();

  if (phase === 'idle' && !ops.operationError) {
    if (!showLatest || !latest) return null;
    return (
      <div className="radio-restart-status" data-testid="radio-restart-status" data-phase="idle">
        <p className="radio-restart-status__line">
          Последняя операция радиоплатформы: {operationStatusLabel(latest.status)}.
          {latest.id || latest.operationId ? ` ID операции: ${latest.operationId ?? latest.id}.` : ''}
        </p>
      </div>
    );
  }

  const ids = error ? idsText(error.diagnosticIds) : null;
  const op: PlatformOperation | null = latest;

  return (
    <div
      className={`radio-restart-status radio-restart-status--${phase}`}
      data-testid="radio-restart-status"
      data-phase={phase}
      role="status"
      aria-live="polite"
    >
      <p className="radio-restart-status__line">
        {phase === 'failed' && <AlertTriangle size={14} aria-hidden="true" />}
        {phase !== 'failed' && <RotateCw size={14} aria-hidden="true" />}
        <span>{phaseMessage ?? ops.operationMessage ?? 'Операция радиоплатформы…'}</span>
      </p>
      {ops.operationMessage && phaseMessage && phase !== 'failed' && ops.operationMessage !== phaseMessage && (
        <p className="radio-restart-status__detail">{ops.operationMessage}</p>
      )}
      {op && (op.id || op.operationId) && (
        <p className="radio-restart-status__meta">
          ID операции: {op.operationId ?? op.id}.
          {op.scope
            ? ` Область: ${op.scope === 'all_radio' ? 'все радиостанции' : op.scope}.`
            : ''}
          {op.affectedStations.length > 0
            ? ` Станции: ${op.affectedStations.join(', ')}.`
            : ''}
        </p>
      )}
      {error && (
        <p className="radio-restart-status__error" role="alert">
          {error.message}
          {ids ? ` (ID ошибки: ${ids})` : ''}
        </p>
      )}
      {(phase === 'failed' || error) && (
        <Button
          variant="ghost"
          size="sm"
          icon={RefreshCw}
          onClick={() => ops.refreshOperationNow()}
        >
          Проверить состояние служб
        </Button>
      )}
    </div>
  );
}

export function RadioRestartDialog({ open, onClose }: { open: boolean; onClose: () => void }) {
  const ops = usePlatformOps();
  const auth = useAuth();
  const [submitting, setSubmitting] = useState(false);
  const [submitError, setSubmitError] = useState<PlatformActionError | null>(null);

  useEffect(() => {
    if (open) setSubmitError(null);
  }, [open]);

  const stations = ops.services?.stations?.length
    ? ops.services.stations.map((station) => station.name)
    : auth.stations.map((station) => station.name);

  const active = submitting || ops.operationActive;
  const ids = submitError ? idsText(submitError.diagnosticIds) : null;

  const closeDialog = () => {
    if (!ops.operationActive && !submitting) ops.clearOperationResult();
    onClose();
  };

  const start = async () => {
    if (submitting || ops.operationActive) return;
    setSubmitting(true);
    setSubmitError(null);
    const outcome = await ops.restartRadio();
    setSubmitting(false);
    if (!outcome.ok) {
      setSubmitError(
        outcome.error ?? {
          message: 'Не удалось запустить перезапуск радиоплатформы.',
          diagnosticIds: [],
        },
      );
    }
  };

  return (
    <Modal
      open={open}
      onClose={closeDialog}
      title="Перезапустить радиоплатформу?"
      description="Техническая операция владельца для всех радиостанций Vanilla Dream Radio."
      footer={
        <div className="dialog-footer-actions">
          <Button variant="ghost" onClick={closeDialog}>
            {active ? 'Свернуть' : 'Закрыть'}
          </Button>
          <Button
            variant="danger"
            icon={RotateCw}
            loading={submitting}
            disabled={active}
            onClick={() => void start()}
          >
            Перезапустить всю радиоплатформу
          </Button>
        </div>
      }
    >
      <div className="radio-restart-dialog" data-testid="radio-restart-dialog">
        <p>
          <strong>Область:</strong> Все радиостанции. Будут перезапущены gateway, provision
          worker, общие службы вещания и станционные процессы Vanilla Dream Radio.
        </p>
        <p>
          Adminbot, Caddy, DNS/BIND и другие службы VPS не затрагиваются. Во время перезапуска
          возможен перерыв вещания всех радиостанций на несколько секунд.
        </p>
        <div className="radio-restart-dialog__stations">
          <strong>Затронутые станции ({stations.length}):</strong>
          {stations.length === 0 ? (
            <p>Станций нет. Будут перезапущены только общие службы радио.</p>
          ) : (
            <ul>
              {stations.map((name) => (
                <li key={name}>{name}</li>
              ))}
            </ul>
          )}
        </div>
        <p className="radio-restart-dialog__note">
          Статус и службы проверяются после возвращения gateway. Намеренно остановленный эфир
          станций останется остановленным.
        </p>
        {submitError && (
          <div className="radio-restart-dialog__error" role="alert">
            <span>
              {submitError.message}
              {ids ? ` (ID ошибки: ${ids})` : ''}
            </span>
            <Button
              variant="ghost"
              size="sm"
              icon={RefreshCw}
              onClick={() => void ops.refreshServices()}
            >
              Обновить службы
            </Button>
          </div>
        )}
        {(active || ops.operation || ops.operationPhase !== 'idle' || ops.operationError) && (
          <RadioRestartStatus showLatest={false} />
        )}
      </div>
    </Modal>
  );
}
