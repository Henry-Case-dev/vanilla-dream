import { AlertTriangle, XCircle } from 'lucide-react';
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
};

export function applyErrorText(code: string | null | undefined): string {
  const value = (code ?? '').trim();
  if (!value) return 'причина не указана';
  return ERROR_TEXT[value] ?? value;
}

function itemName(item: ApplyResultItem): string {
  return item.name ?? item.slug ?? item.stationId ?? 'станция без имени';
}

function failedLines(items: ApplyResultItem[]): string[] {
  return items.map((item) => `${itemName(item)} — ${applyErrorText(item.error)}`);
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

function restartAdvice(isOwner: boolean, bitrateChanged: boolean): string {
  if (!bitrateChanged) {
    return isOwner
      ? 'Перезапустите движок отмеченных станций в блоке «Движок» нижней панели.'
      : 'Обычный администратор не может перезапускать службы — попросите владельца платформы перезапустить движок затронутых станций.';
  }
  return isOwner
    ? 'Новый битрейт вступит в силу после перезапуска движка этой станции (блок «Движок» в нижней панели). Другие станции не затрагиваются.'
    : 'Новый битрейт вступит в силу только после перезапуска движка станции. Обычный администратор не может перезапускать службы — попросите владельца платформы перезапустить движок этой станции.';
}

export function ApplyOutcomeNotice({
  runtimeApply,
  summary,
  isOwner = false,
  bitrateChanged = false,
  className = '',
}: {
  runtimeApply?: RuntimeApplyResult | null;
  summary?: ApplyResultsSummary | null;
  isOwner?: boolean;
  bitrateChanged?: boolean;
  className?: string;
}) {
  if (runtimeApply) {
    if (!runtimeApply.applied) {
      return (
        <div className={`banner banner--danger ${className}`.trim()} role="alert">
          <AlertTriangle size={16} aria-hidden="true" />
          <div>
            <strong>
              {bitrateChanged
                ? 'Битрейт сохранён в платформе, но не применён на станции'
                : 'Настройки сохранены в платформе, но не применены на станции'}
            </strong>
            <p>
              {applyErrorText(runtimeApply.error)}. Эфир и метаданные могут оставаться старыми.
              Повторите сохранение после восстановления связи со станцией.
            </p>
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
            <p>{restartAdvice(isOwner, bitrateChanged)}</p>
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
          <p>{restartAdvice(isOwner, bitrateChanged)}</p>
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
            ? 'Сохранено, но не применено на всех станциях'
            : 'Сохранено в платформе, но ни одна станция не получила изменения'}
        </strong>
        <p>
          Применено: {summary.appliedCount} из {summary.total}.
        </p>
        {lines.length > 0 && (
          <ul className="banner__list">
            {lines.map((line) => (
              <li key={line}>{line}</li>
            ))}
          </ul>
        )}
        <p>
          Повторите сохранение после восстановления связи с указанными станциями.
        </p>
      </div>
    </div>
  );
}
