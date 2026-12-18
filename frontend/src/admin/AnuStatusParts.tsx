import { Spinner } from '../components/ui';
import type { AnuAvailability, AnuKeyStatus, RandomnessQuota } from '../lib/types';
import {
  anuAvailabilityPresentation,
  anuKeyStatusPresentation,
  anuSourceLabel,
  quotaMeterModel,
} from '../lib/anu';
import type { RandomnessSource } from '../lib/types';

export function AnuStatusRows({
  availability,
  keyStatus,
  busy = false,
}: {
  availability: AnuAvailability;
  keyStatus: AnuKeyStatus;
  busy?: boolean;
}) {
  const availabilityView = anuAvailabilityPresentation(availability);
  const keyView = anuKeyStatusPresentation(keyStatus);
  return (
    <>
      <div className="quantum-provider">
        <span className="quantum-provider__name">ANU Quantum Numbers</span>
        <span
          className={`status-pill quantum-status ${busy ? 'is-pending' : availabilityView.tone}`}
          role="status"
          aria-live="polite"
        >
          {busy ? (
            <Spinner size={12} />
          ) : (
            <span className="status-pill__dot" aria-hidden="true" />
          )}
          <span>{busy ? 'Проверяем…' : availabilityView.label}</span>
        </span>
      </div>
      <div className="quantum-key-state">
        <span className="quantum-key-state__label">Ключ ANU</span>
        <span
          className={`status-pill quantum-key-status ${keyView.tone}`}
          role="status"
          aria-live="polite"
        >
          <span className="status-pill__dot" aria-hidden="true" />
          <span>{keyView.label}</span>
        </span>
      </div>
    </>
  );
}

export function AnuQuotaMeter({ quota }: { quota: RandomnessQuota | null | undefined }) {
  const model = quotaMeterModel(quota);
  if (!model) return null;
  return (
    <div className={`quantum-quota ${model.full ? 'is-full' : ''}`.trim()}>
      <div className="quantum-quota__head">
        <span className="quantum-quota__label">Месячная квота ANU</span>
        <span className="quantum-quota__value">{model.text}</span>
      </div>
      <div
        className="quantum-quota__track"
        role="progressbar"
        aria-label="Использование месячной квоты ANU"
        aria-valuemin={0}
        aria-valuemax={model.limit}
        aria-valuenow={model.used}
        aria-valuetext={`Использовано ${model.used} из ${model.limit}`}
      >
        {model.percent > 0 && (
          <span
            className={`quantum-quota__fill ${model.full ? 'is-full' : ''}`.trim()}
            style={{ width: `${model.percent}%` }}
          />
        )}
      </div>
      {model.resetLabel && (
        <span className="quantum-quota__reset">{model.resetLabel}</span>
      )}
    </div>
  );
}

export function AnuSourceFooter({
  checkedAt,
  lastSource,
  lastSourceLabel,
  currentSource,
}: {
  checkedAt: string | null;
  lastSource: RandomnessSource | null;
  lastSourceLabel?: string | null;
  currentSource: RandomnessSource | null;
}) {
  const lastLabelText = anuSourceLabel(lastSource, lastSourceLabel);
  const currentLabelText = anuSourceLabel(
    currentSource,
    currentSource === lastSource ? lastSourceLabel : null,
  );
  return (
    <div className="quantum-foot">
      <span className="quantum-foot__meta">Последняя проверка: {checkedAt ?? '—'}</span>
      <span className="quantum-foot__source">Последний источник: {lastLabelText}</span>
      <span className="quantum-foot__current">Сейчас используется: {currentLabelText}</span>
    </div>
  );
}
