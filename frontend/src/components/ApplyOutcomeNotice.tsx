import { AlertTriangle, RefreshCw, XCircle } from 'lucide-react';
import { Button } from './ui';
import { safeErrorText } from '../lib/error-text';
import type { ApplyResultItem, ApplyResultsSummary, RuntimeApplyResult } from '../lib/types';

const ERROR_TEXT: Record<string, string> = {
  unreachable: 'служба станции недоступна',
  not_found: 'служба станции не найдена',
  station_rejected: 'служба станции отклонила настройки',
  station_unavailable: 'станция временно недоступна',
  push_failed: 'не удалось передать настройки станции',
  restart_failed: 'не удалось перезапустить службу станции',
  skipped: 'применение не выполнялось',
  engine_starting: 'движок ещё запускается',
  engine_unavailable: 'движок недоступен',
  engine_sync_failed: 'движок не подтвердил применение',
  maintenance_active: 'станция на техническом обслуживании',
  apply_failed: 'не удалось применить настройки на станции',
};

export function applyErrorText(code: string | null | undefined): string {
  const value = (code ?? '').trim();
  if (!value) return 'причина не указана';
  const mapped = ERROR_TEXT[value.toLowerCase()];
  if (mapped) return mapped;
  // A caught ApiError carries a short human message; keep it only when it is
  // safe. Unknown codes/raw technical strings get the generic cause + separate ID.
  const safe = safeErrorText(value);
  if (safe && safe !== 'Неизвестная ошибка') return safe;
  return 'Не удалось применить настройки';
}

function itemName(item: ApplyResultItem): string {
  return item.name ?? item.slug ?? item.stationId ?? 'станция без имени';
}

function failedLines(items: ApplyResultItem[]): string[] {
  return items.map((item) => {
    const id = item.errorId ? ` (ID: ${item.errorId})` : '';
    return `${itemName(item)} — ${applyErrorText(item.error)}${id}`;
  });
}

function restartNames(summary: ApplyResultsSummary): string[] {
  const names: string[] = [];
  const push = (value: string | null) => {
    if (!value || names.includes(value)) return;
    names.push(value);
  };
  summary.restartRequired.forEach((item) => push(itemName(item)));
  summary.restartStations.forEach((slug) => {
    const match = summary.affectedStations.find((station) => station.slug === slug)
      ?? summary.results.find((item) => item.slug === slug);
    push(match ? (match.name ?? match.slug ?? slug) : slug);
  });
  return names;
}

function restartAdvice(
  isOwner: boolean,
  bitrateChanged: boolean,
  stationScope: boolean,
  stationStopped: boolean,
): string {
  if (stationScope) {
    if (stationStopped) {
      return bitrateChanged
        ? 'Станция остановлена: новый битрейт применится при следующем запуске эфира, перезапуск не требуется.'
        : 'Станция остановлена: изменения применятся при следующем запуске эфира.';
    }
    return bitrateChanged
      ? 'Новый битрейт вступит в силу после короткого перезапуска движка этой станции. Другие станции не затрагиваются; эфир прервётся на несколько секунд, слушатели переподключатся.'
      : 'Изменения вступят в силу после короткого перезапуска движка этой станции. Другие станции не затрагиваются.';
  }
  if (bitrateChanged) {
    return isOwner
      ? 'Новый битрейт вступит в силу после перезапуска движка отмеченных станций (блок «Движок» в нижней панели). Другие станции не затрагиваются.'
      : 'Новый битрейт вступит в силу после перезапуска движка отмеченных станций. Другие станции не затрагиваются.';
  }
  return isOwner
    ? 'Перезапустите движок отмеченных станций в блоке «Движок» нижней панели.'
    : 'Перезапустите движок отмеченных станций.';
}

export function ApplyOutcomeNotice({
  runtimeApply,
  summary,
  isOwner = false,
  bitrateChanged = false,
  stationStopped = false,
  onRetry,
  retryLabel = 'Повторить применение',
  retrying = false,
  retryError = null,
  className = '',
}: {
  runtimeApply?: RuntimeApplyResult | null;
  summary?: ApplyResultsSummary | null;
  isOwner?: boolean;
  bitrateChanged?: boolean;
  stationStopped?: boolean;
  onRetry?: () => void;
  retryLabel?: string;
  retrying?: boolean;
  retryError?: string | null;
  className?: string;
}) {
  const retryAction = onRetry ? (
    <div className="banner__actions">
      <Button
        variant="secondary"
        size="sm"
        icon={RefreshCw}
        onClick={onRetry}
        loading={retrying}
        disabled={retrying}
      >
        {retryLabel}
      </Button>
    </div>
  ) : null;
  const retryFailure = retryError ? (
    <p className="banner__error" role="alert">
      {retryError}
    </p>
  ) : null;
  const errorIdLine = runtimeApply?.errorId ? (
    <p className="banner__meta">ID ошибки: {runtimeApply.errorId}</p>
  ) : null;

  if (runtimeApply) {
    if (!runtimeApply.applied || runtimeApply.error) {
      return (
        <div className={`banner banner--danger ${className}`.trim()} role="alert">
          <AlertTriangle size={16} aria-hidden="true" />
          <div>
            <strong>
              {bitrateChanged
                ? 'Битрейт сохранён, но не применён на станции'
                : 'Сохранено, но не применено на станции'}
            </strong>
            <p>{applyErrorText(runtimeApply.error)}. Повторите применение.</p>
            {errorIdLine}
            {retryFailure}
            {retryAction}
          </div>
        </div>
      );
    }
    if (runtimeApply.restartRequired === true) {
      return (
        <div className={`banner banner--warning ${className}`.trim()} role="status">
          <AlertTriangle size={16} aria-hidden="true" />
          <div>
            <strong>Сохранено, но требуется перезапуск движка</strong>
            <p>{restartAdvice(isOwner, bitrateChanged, true, stationStopped)}</p>
            {errorIdLine}
            {retryFailure}
            {retryAction}
          </div>
        </div>
      );
    }
    return null;
  }
  if (!summary || summary.status === 'applied') return null;
  const names = restartNames(summary);
  if (summary.status === 'restart_required') {
    return (
      <div className={`banner banner--warning ${className}`.trim()} role="status">
        <AlertTriangle size={16} aria-hidden="true" />
        <div>
          <strong>Сохранено, но для части станций требуется перезапуск движка</strong>
          {names.length > 0 && (
            <p>Перезапуск движка: {names.join(', ')}.</p>
          )}
          <p>{restartAdvice(isOwner, bitrateChanged, false, stationStopped)}</p>
          {retryFailure}
          {retryAction}
        </div>
      </div>
    );
  }
  const lines = failedLines(summary.failed);
  const partial = summary.status === 'partial';
  return (
    <div className={`banner banner--danger ${className}`.trim()} role="alert">
      <XCircle size={16} aria-hidden="true" />
      <div>
        <strong>
          {partial
            ? `Настройки применены не на всех станциях (${summary.appliedCount} из ${summary.total})`
            : 'Настройки не применены: ни одна станция не получила изменения'}
        </strong>
        {!partial && (
          <p>
            Применено: {summary.appliedCount} из {summary.total}.
          </p>
        )}
        {lines.length > 0 && (
          <ul className="banner__list">
            {lines.map((line) => (
              <li key={line}>{line}</li>
            ))}
          </ul>
        )}
        <p>Повторите применение после восстановления связи.</p>
        {retryFailure}
        {retryAction}
      </div>
    </div>
  );
}
