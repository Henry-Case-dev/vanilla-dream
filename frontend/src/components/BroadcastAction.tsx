import { Link } from 'react-router-dom';
import {
  Play,
  RefreshCw,
  RotateCw,
  ShieldAlert,
  Square,
} from 'lucide-react';
import { Button } from './ui';
import { useStationLifecycle } from '../lib/station-lifecycle';
import { useStationPath } from '../lib/routes';

/**
 * Основное контекстное действие эфира на странице «Обзор»: одна кнопка в
 * фиксированном месте справа от заголовка (на узком экране — под ним).
 */
export function BroadcastAction() {
  const lifecycle = useStationLifecycle();
  const stationPath = useStationPath();
  const control = lifecycle.control;

  if (lifecycle.forbidden || lifecycle.missing) return null;
  if (control.kind === 'forbidden' || control.kind === 'missing') return null;

  const mainIcon =
    control.mainIcon === 'play'
      ? Play
      : control.mainIcon === 'square'
        ? Square
        : control.mainIcon === 'rotate'
          ? RotateCw
          : control.mainIcon === 'shield'
            ? ShieldAlert
            : RefreshCw;

  const runMain = () => {
    if (control.mainDisabled) return;
    if (control.mainAction === 'start') void lifecycle.startBroadcast();
    else if (control.mainAction === 'retry') void lifecycle.retryBroadcast();
    else if (control.mainAction === 'stop') void lifecycle.stopBroadcast();
  };

  const error = lifecycle.error;
  // Один постоянный inline-источник: broadcast-ошибки у основного действия,
  // source — в SourceControl, короткие command-ошибки — toast без дубля.
  const showError = error && error.scope === 'broadcast';
  const pendingStop = lifecycle.pending?.kind === 'stop';

  return (
    <div
      className={`broadcast-action broadcast-action--${control.kind}`}
      data-broadcast-kind={control.kind}
    >
      <div className="broadcast-action__row">
        <Button
          variant="secondary"
          size="lg"
          icon={mainIcon}
          loading={control.mainLoading}
          disabled={control.mainDisabled}
          className={`broadcast-btn broadcast-btn--${control.mainTone}`}
          onClick={runMain}
          title={control.mainLabel}
          data-testid="broadcast-main-action"
        >
          {control.mainLabel}
        </Button>
        {control.showSecondaryStop && (
          <Button
            variant="secondary"
            size="md"
            icon={Square}
            className="broadcast-btn broadcast-btn--stop-secondary"
            loading={pendingStop}
            disabled={lifecycle.forbidden || lifecycle.missing}
            onClick={() => void lifecycle.stopBroadcast()}
            data-testid="broadcast-secondary-stop"
          >
            {control.secondaryStopLabel || 'Остановить эфир'}
          </Button>
        )}
        {control.showRefresh && (
          <Button
            variant="ghost"
            size="md"
            icon={RefreshCw}
            loading={lifecycle.refreshing}
            onClick={() => void lifecycle.refresh()}
          >
            Обновить
          </Button>
        )}
      </div>

      {control.hint && (
        <p className={`broadcast-action__hint broadcast-action__hint--${control.hintKind ?? 'unknown'}`}>
          {control.hint}
        </p>
      )}

      {control.showSourceLinks && (
        <div className="broadcast-action__links">
          <Link className="broadcast-action__link" to={stationPath('/library?upload=1')}>
            Загрузить музыку
          </Link>
          <a className="broadcast-action__link" href="#source-control">
            Выбрать источник
          </a>
        </div>
      )}

      {showError && (
        <div className="broadcast-action__error" role="alert">
          <span>{error.message}</span>
          {error.diagnosticIds.length > 0 && (
            <span className="broadcast-action__error-id">
              ID: {Array.from(new Set(error.diagnosticIds)).join(' / ')}
            </span>
          )}
          {error.kind === 'forbidden' ? (
            <Link className="btn btn--ghost btn--sm" to="/admin/all-stations">
              Доступные станции
            </Link>
          ) : (
            <Button
              variant="ghost"
              size="sm"
              icon={RefreshCw}
              onClick={() => void lifecycle.refresh()}
            >
              {error.actionLabel}
            </Button>
          )}
        </div>
      )}
    </div>
  );
}
