import { useState } from 'react';
import {
  AlertTriangle,
  MoreHorizontal,
  Power,
  RefreshCw,
  RotateCw,
  Square,
} from 'lucide-react';
import { Button, IconButton } from '../components/ui';
import { Modal } from '../components/Modal';
import { RadioRestartDialog } from '../components/RadioRestartDialog';
import { useToast } from '../components/Toasts';
import { usePlatformOps } from '../lib/platform-ops';
import type { PlatformActionError, StationServiceAction } from '../lib/platform-ops';
import type { PlatformServiceStation } from '../lib/types';
import { MenuButton } from '../components/Menu';

const UNIT_LABELS: Record<string, string> = {
  active: 'активен',
  inactive: 'остановлен',
  failed: 'ошибка',
  starting: 'запускается',
  activating: 'запускается',
  deactivating: 'останавливается',
  unknown: 'неизвестно',
};

function unitLabel(status: string | undefined | null): string {
  if (!status) return 'неизвестно';
  return UNIT_LABELS[status.toLowerCase()] ?? status;
}

function engineView(
  stationId: string | null,
  station: PlatformServiceStation | null,
  servicesLoading: boolean,
  serviceCount: number,
): {
  label: string;
  tone: 'live' | 'pending' | 'error' | 'idle';
  detail: string;
} {
  if (!stationId) {
    return { label: 'Нет станции', tone: 'idle', detail: 'Станция не выбрана' };
  }
  if (servicesLoading && serviceCount === 0 && !station) {
    return { label: 'Проверка…', tone: 'pending', detail: 'Получаем состояние служб' };
  }
  if (!station) {
    return { label: 'Нет данных', tone: 'idle', detail: 'Сервер не вернул состояние служб станции' };
  }
  const backendStatus = station.backend?.status ?? 'unknown';
  const engineStatus = station.engine?.status ?? 'unknown';
  const detail = `Станция «${station.name}»: backend ${unitLabel(backendStatus)}, движок ${unitLabel(engineStatus)}`;
  if (station.maintenance) {
    return { label: 'Обслуживание', tone: 'pending', detail: `${detail}. Техническое обслуживание.` };
  }
  if (
    backendStatus === 'failed' ||
    engineStatus === 'failed' ||
    backendStatus === 'error' ||
    engineStatus === 'error'
  ) {
    return { label: 'Ошибка', tone: 'error', detail: `${detail}. Требуется восстановление.` };
  }
  if (
    ['starting', 'activating', 'deactivating'].includes(backendStatus) ||
    ['starting', 'activating', 'deactivating'].includes(engineStatus)
  ) {
    return { label: 'Запускается', tone: 'pending', detail };
  }
  if (
    ['active', 'running'].includes(backendStatus) &&
    ['active', 'running'].includes(engineStatus)
  ) {
    return { label: 'Работает', tone: 'live', detail };
  }
  if (
    ['inactive', 'stopped', 'dead'].includes(backendStatus) ||
    ['inactive', 'stopped', 'dead'].includes(engineStatus)
  ) {
    return { label: 'Остановлен', tone: 'idle', detail };
  }
  return { label: 'Нет данных', tone: 'idle', detail };
}

function errorIds(ids: string[]): string | null {
  const unique = Array.from(new Set(ids.filter(Boolean)));
  return unique.length > 0 ? unique.join(' / ') : null;
}

export function OwnerEngineControls({
  stationId,
  stationName,
}: {
  stationId: string | null;
  stationName: string;
}) {
  const ops = usePlatformOps();
  const toast = useToast();
  const [dialogAction, setDialogAction] = useState<'stop' | 'restart' | null>(null);
  const [dialogError, setDialogError] = useState<PlatformActionError | null>(null);
  const [globalOpen, setGlobalOpen] = useState(false);

  const station = stationId
    ? ops.services?.stations.find((item) => item.id === stationId) ?? null
    : null;
  const stationStatus = engineView(
    stationId,
    station,
    ops.servicesLoading,
    ops.services?.services.length ?? 0,
  );
  const status = ops.operationActive
    ? {
        label:
          ops.operationPhase === 'reconnecting'
            ? 'Переподключение…'
            : ops.operationPhase === 'verifying'
              ? 'Проверка служб…'
              : 'Рестарт платформы…',
        tone: 'pending' as const,
        detail: `${stationStatus.detail}. Глобальный перезапуск радиоплатформы выполняется.`,
      }
    : stationStatus;
  const busyForStation = ops.stationBusy?.stationId === stationId ? ops.stationBusy.action : null;
  const anyBusy = ops.stationBusy !== null;
  const targetName = station?.name ?? stationName;
  const canOperate = Boolean(stationId) && !anyBusy;

  const describeError = (error: PlatformActionError): string => {
    const ids = errorIds(error.diagnosticIds);
    return ids ? `${error.message} (ID ошибки: ${ids})` : error.message;
  };

  const runStationAction = async (
    action: StationServiceAction,
    options: { fromDialog?: boolean } = {},
  ) => {
    if (!stationId) return false;
    if (options.fromDialog) {
      setDialogError(null);
    }
    const outcome = await ops.runStationService(
      { id: stationId, name: targetName },
      action,
    );
    if (!outcome.ok) {
      const error =
        outcome.error ??
        ({ message: `Не удалось выполнить операцию служб станции «${targetName}».`, diagnosticIds: [] } as PlatformActionError);
      if (options.fromDialog) setDialogError(error);
      toast.notify('error', describeError(error));
      return false;
    }
    const result = outcome.result;
    const messages: Record<StationServiceAction, string> = {
      start: `Службы станции «${targetName}» запущены.`,
      stop: `Службы станции «${targetName}» остановлены и переведены в обслуживание.`,
      restart: `Службы станции «${targetName}» восстановлены.`,
    };
    toast.notify('success', messages[action]);
    if (result?.operationId) {
      // Operation id is diagnostic only; not shown as a success claim before the
      // server-side result, which this endpoint already returns.
    }
    return true;
  };

  const openDialog = (action: 'stop' | 'restart') => {
    setDialogError(null);
    setDialogAction(action);
  };

  const confirmDialog = async () => {
    if (!dialogAction) return;
    const action = dialogAction;
    const ok = await runStationAction(action, { fromDialog: true });
    if (ok) {
      setDialogAction(null);
      setDialogError(null);
    }
  };

  const dialogTitle =
    dialogAction === 'stop'
      ? `Остановить службы станции «${targetName}»?`
      : `Восстановить службы станции «${targetName}»?`;
  const dialogDescription =
    dialogAction === 'stop'
      ? 'Техническая остановка служб выбранной станции. Другие станции не затронуты.'
      : 'Технический перезапуск служб выбранной станции с сохранением настроек и очереди.';
  const dialogBusy =
    busyForStation !== null && busyForStation === dialogAction;

  return (
    <div className="pb-engine" data-testid="owner-engine-block">
      <div className="pb-engine__meta">
        <span className="pb-engine__label">Движок</span>
        <span
          className={`pb-engine__status pb-engine__status--${status.tone}`}
          title={status.detail}
          data-testid="owner-engine-status"
        >
          <span
            className={`dot ${
              status.tone === 'live'
                ? 'dot--live'
                : status.tone === 'pending'
                  ? 'dot--pending'
                  : status.tone === 'error'
                    ? 'dot--error'
                    : 'dot--idle'
            }`}
            aria-hidden="true"
          />
          <span className="pb-engine__status-text">{status.label}</span>
        </span>
      </div>

      <div className="pb-engine__buttons" role="group" aria-label="Техническое управление службами станции">
        <IconButton
          icon={Power}
          label={`Запустить службы станции «${targetName}»`}
          title={`Технический запуск необходимых служб станции «${targetName}» (эфир и программа сами не запускаются)`}
          tone="accent"
          loading={busyForStation === 'start'}
          disabled={!canOperate}
          onClick={() => void runStationAction('start')}
          data-testid="owner-engine-start"
        />
        <IconButton
          icon={Square}
          label={`Остановить службы станции «${targetName}»`}
          title={`Техническая остановка служб станции «${targetName}». Другие станции не затронуты.`}
          loading={busyForStation === 'stop'}
          disabled={!canOperate}
          onClick={() => openDialog('stop')}
          data-testid="owner-engine-stop"
        />
        <IconButton
          icon={RotateCw}
          label={`Восстановить службы станции «${targetName}»`}
          title={`Перезапустить движок и службы станции «${targetName}» с сохранением настроек, очереди, режима и намерения вещать`}
          loading={busyForStation === 'restart'}
          disabled={!canOperate}
          onClick={() => openDialog('restart')}
          data-testid="owner-engine-restart"
        />
        <MenuButton
          label={`Меню служб станции «${targetName}»`}
          icon={MoreHorizontal}
          items={[
            {
              label: ops.operationActive
                ? 'Перезапуск радиоплатформы выполняется…'
                : 'Перезапустить радиоплатформу',
              icon: RotateCw,
              danger: true,
              separatorBefore: true,
              disabled: ops.operationActive || anyBusy,
              onSelect: () => setGlobalOpen(true),
            },
          ]}
        />
      </div>

      <Modal
        open={dialogAction !== null}
        onClose={() => (dialogBusy ? undefined : setDialogAction(null))}
        title={dialogTitle}
        description={dialogDescription}
        size="sm"
        footer={
          <div className="dialog-footer-actions">
            <Button
              variant="ghost"
              onClick={() => setDialogAction(null)}
              disabled={dialogBusy}
            >
              Отмена
            </Button>
            <Button
              variant={dialogAction === 'stop' ? 'danger' : 'primary'}
              icon={dialogAction === 'stop' ? Square : RotateCw}
              loading={dialogBusy}
              disabled={!stationId || dialogBusy}
              onClick={() => void confirmDialog()}
            >
              {dialogAction === 'stop' ? 'Остановить службы' : 'Восстановить службы'}
            </Button>
          </div>
        }
      >
        <div className="engine-dialog">
          <p>
            <strong>Целевая станция:</strong> {targetName}
          </p>
          {dialogAction === 'stop' ? (
            <>
              <p>
                Службы станции «{targetName}» будут остановлены: backend станции остановится,
                движок и вещание этой станции прекратятся. Другие станции не затрагиваются.
              </p>
              <p>
                Восстановление остаётся доступно через gateway: кнопка «Запустить службы» или
                «Восстановить службы» этой зоны либо страница Настройки → Платформа → Службы.
                Сохранённое намерение вещать не меняется.
              </p>
            </>
          ) : (
            <>
              <p>
                Будут перезапущены backend и движок станции «{targetName}». Возможен перерыв
                эфира этой станции на несколько секунд; другие станции не затрагиваются.
              </p>
              <p>
                Настройки, очередь, режим и ранее установленное намерение вещать сохраняются.
                Намеренно остановленный эфир не будет запущен без явного действия владельца.
              </p>
            </>
          )}
          {dialogError && (
            <div className="engine-dialog__error" role="alert">
              <AlertTriangle size={14} aria-hidden="true" />
              <span>{describeError(dialogError)}</span>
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
        </div>
      </Modal>

      <RadioRestartDialog open={globalOpen} onClose={() => setGlobalOpen(false)} />
    </div>
  );
}
