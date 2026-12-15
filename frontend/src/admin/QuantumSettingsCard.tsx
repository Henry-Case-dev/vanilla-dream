import { useEffect, useId, useRef, useState } from 'react';
import { Atom, Eye, EyeOff, Lock, RefreshCw } from 'lucide-react';
import { Button, IconButton, Panel, Spinner } from '../components/ui';
import { ConfirmDialog } from '../components/Modal';
import { ApplyOutcomeNotice } from '../components/ApplyOutcomeNotice';
import { ApiError, errorMessage, type AnuCheckOutcome } from '../lib/api';
import type { RuntimeApplyResult, StationAnuStatus } from '../lib/types';
import { formatDateTime } from '../lib/format';

const KEY_MASK = '••••••••••••••••••••••••';
const MASK_ONLY = /^[•\u2022]+$/;
const ANU_KEY_URL = 'https://quantumnumbers.anu.edu.au/';

type Tone = 'is-live' | 'is-pending' | 'is-error' | 'is-idle';
type BusyAction = 'check' | 'save' | 'shared' | null;

interface QuantumSettingsCardProps {
  anu: StationAnuStatus;
  /** Фактическое название/контекст станции для текста подтверждения. */
  stationName?: string;
  onCheckKey: (apiKey: string) => Promise<AnuCheckOutcome>;
  onSaveOwn: (apiKey: string) => Promise<RuntimeApplyResult | null | void>;
  onUseShared: () => Promise<RuntimeApplyResult | null | void>;
  onRefresh?: () => void;
  onRetryApply?: () => Promise<RuntimeApplyResult | null | void>;
  stationStopped?: boolean;
  disabled?: boolean;
}

function statusPresentation(
  anu: StationAnuStatus,
  localFailure: 'draft' | 'saved' | null,
  checking: boolean,
): {
  label: string;
  tone: Tone;
} {
  if (checking) return { label: 'Проверяем…', tone: 'is-pending' };
  const state = anu.mode === 'own'
    ? (anu.ownConfigured ? anu.state : 'not_configured')
    : anu.state;
  // Ошибка черновика при сохранённом рабочем ключе не меняет статус подключения.
  if (localFailure === 'saved' || (localFailure === 'draft' && anu.mode === 'own' && !anu.ownConfigured)) {
    return { label: 'Недоступен', tone: 'is-error' };
  }
  switch (state) {
    case 'connected':
      return (anu.mode === 'inherit' ? anu.effectiveConfigured : anu.ownConfigured)
        ? { label: 'Подключён', tone: 'is-live' }
        : { label: 'Не подключён', tone: 'is-idle' };
    case 'not_configured':
      return { label: 'Не подключён', tone: 'is-idle' };
    case 'not_checked':
    case 'unknown':
      return { label: 'Не проверено', tone: 'is-pending' };
    default:
      return { label: 'Недоступен', tone: 'is-error' };
  }
}

function failureText(category: string | null): string {
  if (category === 'auth' || category === 'invalid_request') {
    return 'ANU отклонил ключ. Проверьте API-ключ и повторите.';
  }
  if (category === 'rate_limited' || category === 'quota') {
    return 'Лимит запросов ANU. Ключ не изменён.';
  }
  return 'ANU временно недоступен. Ключ не изменён, попробуйте позже.';
}

const SOURCE_LABELS: Record<string, string> = {
  anu: 'ANU',
  lfdr: 'LfDR',
  local: 'SystemRandom',
};

/**
 * Карточка квантового перемешивания станции §8.2.
 * Редактирует только локальное переопределение станции; общий ключ платформы
 * никогда не читается и не показывается здесь.
 */
export function QuantumSettingsCard({
  anu,
  stationName,
  onCheckKey,
  onSaveOwn,
  onUseShared,
  onRefresh,
  onRetryApply,
  stationStopped = false,
  disabled = false,
}: QuantumSettingsCardProps) {
  const fieldId = useId();
  const errorId = useId();
  const busyRef = useRef(false);
  const mounted = useRef(true);
  const keyInputRef = useRef<HTMLInputElement | null>(null);
  const maskRef = useRef<HTMLDivElement | null>(null);

  const [draft, setDraft] = useState('');
  const [reveal, setReveal] = useState(false);
  const [editing, setEditing] = useState(false);
  const [busy, setBusy] = useState<BusyAction>(null);
  const [actionError, setActionError] = useState<string | null>(null);
  const [checkedOk, setCheckedOk] = useState(false);
  const [localCheckAt, setLocalCheckAt] = useState<string | null>(null);
  const [localFailure, setLocalFailure] = useState<'draft' | 'saved' | null>(null);
  const [checkCached, setCheckCached] = useState(false);
  const [confirmShared, setConfirmShared] = useState(false);
  const [applyNotice, setApplyNotice] = useState<RuntimeApplyResult | null>(null);
  const [applyRetrying, setApplyRetrying] = useState(false);

  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
    };
  }, []);

  // Фоновое обновление anu (polling/ответ другого запроса) не сбрасывает
  // черновик, режим редактирования, reveal и локальные вердикты. Они меняются
  // только по явному действию пользователя, успешному сохранению или смене
  // станции (карточка перемонтируется по slug).

  const focusSoon = (target: () => HTMLElement | null) => {
    window.setTimeout(() => {
      if (mounted.current) target()?.focus();
    }, 0);
  };

  const beginOwn = () => {
    if (disabled || busyRef.current) return;
    setEditing(true);
    setReveal(false);
    setDraft('');
    setActionError(null);
    setLocalFailure(null);
    setCheckedOk(false);
    setCheckCached(false);
    setApplyNotice(null);
    focusSoon(() => keyInputRef.current);
  };

  const resetDraft = () => {
    setEditing(false);
    setDraft('');
    setReveal(false);
    setActionError(null);
    setLocalFailure(null);
    setCheckedOk(false);
    setCheckCached(false);
    setApplyNotice(null);
  };

  const cancelEdit = () => {
    resetDraft();
    focusSoon(() => maskRef.current);
  };

  const refreshStatus = () => {
    // Явное «Обновить» снимает локальный вердикт проверки сохранённого ключа,
    // но не трогает незавершённый черновик/editing/reveal и ошибку его ввода.
    if (!editing && !draft.trim() && !reveal) {
      setLocalFailure(null);
      setActionError(null);
      setCheckedOk(false);
    }
    onRefresh?.();
  };

  const saveKey = () => {
    if (disabled || busyRef.current) return;
    const value = draft.trim();
    if (!value) {
      setActionError('Введите API-ключ');
      return;
    }
    if (MASK_ONLY.test(value)) {
      setActionError('Введите настоящий API-ключ');
      return;
    }
    busyRef.current = true;
    setBusy('save');
    setActionError(null);
    setLocalFailure(null);
    setCheckedOk(false);
    setCheckCached(false);
    setApplyNotice(null);
    void (async () => {
      try {
        const check = await onCheckKey(value);
        if (!mounted.current) return;
        setCheckCached(check.cached);
        if (!check.ok) {
          setActionError(failureText(check.category));
          setLocalFailure('draft');
          return;
        }
        setLocalCheckAt(new Date().toISOString());
        const runtime = await onSaveOwn(value);
        if (!mounted.current) return;
        setDraft('');
        setReveal(false);
        setEditing(false);
        setActionError(null);
        setLocalFailure(null);
        const notice = runtime && (!runtime.applied || runtime.restartRequired === true)
          ? runtime
          : null;
        setApplyNotice(notice);
        setCheckedOk(notice === null);
        focusSoon(() => maskRef.current);
      } catch (caught) {
        if (!mounted.current) return;
        const message = errorMessage(caught);
        const secret = draft.trim();
        setActionError(
          secret.length >= 6 && message.includes(secret)
            ? 'Не удалось сохранить ключ. Проверьте значение и повторите.'
            : message,
        );
        setLocalFailure('draft');
      } finally {
        busyRef.current = false;
        if (mounted.current) setBusy(null);
      }
    })();
  };

  const testSaved = () => {
    if (disabled || busyRef.current) return;
    busyRef.current = true;
    setBusy('check');
    setActionError(null);
    void (async () => {
      try {
        const result = await onCheckKey('');
        if (!mounted.current) return;
        setCheckCached(result.cached);
        if (result.ok) {
          setLocalFailure(null);
          setCheckedOk(true);
          setLocalCheckAt(new Date().toISOString());
          setActionError(null);
          onRefresh?.();
        } else {
          setLocalFailure('saved');
          setCheckedOk(false);
          setActionError(failureText(result.category));
        }
      } catch (caught) {
        if (!mounted.current) return;
        setLocalFailure('saved');
        setActionError(errorMessage(caught));
      } finally {
        busyRef.current = false;
        if (mounted.current) setBusy(null);
      }
    })();
  };

  const applySharedSuccess = (runtime?: RuntimeApplyResult | null | void) => {
    const notice = runtime && (!runtime.applied || runtime.restartRequired === true)
      ? runtime
      : null;
    setConfirmShared(false);
    setEditing(false);
    setDraft('');
    setReveal(false);
    setActionError(null);
    setLocalFailure(null);
    setCheckedOk(false);
    setCheckCached(false);
    setApplyNotice(notice ?? null);
    setLocalCheckAt(null);
  };

  const useShared = () => {
    if (disabled || busyRef.current) return;
    busyRef.current = true;
    setBusy('shared');
    setActionError(null);
    setApplyNotice(null);
    void (async () => {
      try {
        const runtime = await onUseShared();
        if (!mounted.current) return;
        applySharedSuccess(runtime);
      } catch (caught) {
        if (!mounted.current) return;
        setActionError(errorMessage(caught));
      } finally {
        busyRef.current = false;
        if (mounted.current) {
          setBusy(null);
          setConfirmShared(false);
        }
      }
    })();
  };

  const retryApply = () => {
    if (!onRetryApply || busyRef.current) return;
    busyRef.current = true;
    setApplyRetrying(true);
    void (async () => {
      try {
        const runtime = await onRetryApply();
        if (!mounted.current || !runtime) return;
        const notice = !runtime.applied || runtime.error || runtime.restartRequired === true
          ? runtime
          : null;
        setApplyNotice(notice);
      } catch (caught) {
        if (!mounted.current) return;
        setApplyNotice({
          applied: false,
          restartRequired: null,
          error: caught instanceof ApiError ? caught.message : errorMessage(caught),
          errorId: caught instanceof ApiError ? caught.diagnosticId : null,
          statusCode: caught instanceof ApiError ? caught.status : null,
          path: null,
          raw: {},
        });
      } finally {
        busyRef.current = false;
        if (mounted.current) setApplyRetrying(false);
      }
    })();
  };

  const retryLabel = applyNotice?.applied && applyNotice.restartRequired === true
    ? stationStopped
      ? 'Применить настройки'
      : 'Перезапустить эфир для применения'
    : 'Повторить применение';

  const isOwn = anu.mode === 'own';
  const ownConfigured = isOwn && anu.ownConfigured;
  const showShared = !isOwn && !editing;
  const presentation = statusPresentation(
    anu,
    localFailure,
    busy === 'check' || busy === 'save',
  );
  const lastSource = anu.lastUsedSource ? SOURCE_LABELS[anu.lastUsedSource] ?? '—' : '—';
  const checkedAtValue = anu.lastCheckAt ?? localCheckAt;
  const checkedAt = checkedAtValue ? formatDateTime(checkedAtValue) : null;
  const hasDraft = draft.trim().length > 0;

  return (
    <Panel className="settings-panel quantum-card">
      <div className="panel-head">
        <div>
          <h2 className="panel-title">
            <Atom size={16} aria-hidden="true" /> Квантовое перемешивание
          </h2>
        </div>
        {onRefresh && (
          <Button
            variant="ghost"
            size="sm"
            icon={RefreshCw}
            onClick={refreshStatus}
            disabled={busy !== null}
          >
            Обновить
          </Button>
        )}
      </div>

      <div className="quantum-provider">
        <span className="quantum-provider__name">ANU Quantum Numbers</span>
        <span className={`status-pill quantum-status ${presentation.tone}`} role="status" aria-live="polite">
          {busy === 'check' || busy === 'save' ? (
            <Spinner size={12} />
          ) : (
            <span className="status-pill__dot" aria-hidden="true" />
          )}
          <span>{presentation.label}</span>
        </span>
      </div>

      <div className="quantum-mode" role="group" aria-label="Источник ключа ANU">
        <button
          type="button"
          className={`quantum-mode__option ${showShared ? 'is-active' : ''}`.trim()}
          aria-pressed={showShared}
          disabled={disabled || busy !== null}
          onClick={() => {
            if (showShared) return;
            if (!isOwn && editing) {
              resetDraft();
              return;
            }
            if (ownConfigured) setConfirmShared(true);
            else if (!disabled && !busyRef.current) {
              busyRef.current = true;
              setBusy('shared');
              setActionError(null);
              void onUseShared()
                .then((runtime) => {
                  if (mounted.current) applySharedSuccess(runtime);
                })
                .catch((caught) => {
                  if (mounted.current) setActionError(errorMessage(caught));
                })
                .finally(() => {
                  busyRef.current = false;
                  if (mounted.current) setBusy(null);
                });
            }
          }}
        >
          Общий ключ
        </button>
        <button
          type="button"
          className={`quantum-mode__option ${isOwn || editing ? 'is-active' : ''}`.trim()}
          aria-pressed={isOwn || editing}
          disabled={disabled || busy !== null}
          onClick={() => {
            if (isOwn && ownConfigured) return;
            beginOwn();
          }}
        >
          Свой ключ
        </button>
      </div>

      {showShared ? (
        <div className="quantum-shared">
          <p className="quantum-shared__line">
            Используется настройка платформы
            <span className="quantum-shared__status" data-tone={presentation.tone}>
              {presentation.label}
            </span>
          </p>
          <div className="quantum-actions">
            <Button
              variant="primary"
              size="sm"
              disabled={disabled || busy !== null}
              onClick={beginOwn}
            >
              Подключить свой ключ
            </Button>
          </div>
        </div>
      ) : ownConfigured && !editing ? (
        <div className="quantum-own">
          <div
            ref={maskRef}
            className="input quantum-key quantum-key--masked"
            role="group"
            tabIndex={-1}
            aria-label="API-ключ: сохранён, значение скрыто"
            data-testid="anu-key-mask"
          >
            <Lock size={12} aria-hidden="true" />
            <span className="quantum-key__dots" aria-hidden="true">
              {KEY_MASK}
            </span>
          </div>
          <div className="quantum-actions">
            <Button
              variant="secondary"
              size="sm"
              onClick={testSaved}
              loading={busy === 'check'}
              disabled={disabled || busy !== null}
            >
              Проверить
            </Button>
            <Button
              variant="secondary"
              size="sm"
              onClick={beginOwn}
              disabled={disabled || busy !== null}
            >
              Заменить ключ
            </Button>
            <Button
              variant="ghost"
              size="sm"
              onClick={() => setConfirmShared(true)}
              disabled={disabled || busy !== null}
            >
              Использовать общий
            </Button>
          </div>
        </div>
      ) : (
        <form
          className="quantum-form"
          noValidate
          onSubmit={(event) => {
            event.preventDefault();
            saveKey();
          }}
        >
          <div className="field quantum-field">
            <label className="field__label" htmlFor={fieldId}>
              API-ключ
            </label>
            <div className="quantum-key-row">
              <input
                id={fieldId}
                ref={keyInputRef}
                className="input quantum-key"
                type={reveal ? 'text' : 'password'}
                value={draft}
                placeholder="Введите API-ключ"
                autoComplete="off"
                spellCheck={false}
                disabled={disabled || busy !== null}
                aria-describedby={actionError ? errorId : undefined}
                onChange={(event) => {
                  setDraft(event.target.value);
                  setActionError(null);
                  setLocalFailure(null);
                }}
                onKeyDown={(event) => {
                  if (event.key !== 'Escape') return;
                  event.preventDefault();
                  if (isOwn && ownConfigured) cancelEdit();
                  else resetDraft();
                }}
              />
              {hasDraft && (
                <IconButton
                  icon={reveal ? EyeOff : Eye}
                  label={reveal ? 'Скрыть API-ключ' : 'Показать API-ключ'}
                  size="sm"
                  onClick={() => setReveal((value) => !value)}
                  disabled={disabled || busy !== null}
                />
              )}
            </div>
          </div>
          <div className="quantum-links">
            <a className="quantum-link" href={ANU_KEY_URL} target="_blank" rel="noopener noreferrer">
              Получить API-ключ <span aria-hidden="true">↗</span>
            </a>
            <div className="quantum-actions">
              <Button
                variant="secondary"
                size="sm"
                disabled={busy !== null}
                onClick={() => {
                  if (isOwn && ownConfigured) cancelEdit();
                  else resetDraft();
                }}
              >
                Отмена
              </Button>
              <Button
                variant="primary"
                size="sm"
                type="submit"
                loading={busy === 'save'}
                disabled={disabled || !hasDraft || busy !== null}
              >
                Сохранить ключ
              </Button>
            </div>
          </div>
        </form>
      )}

      {actionError && (
        <p className="quantum-note quantum-note--error" role="alert" id={errorId}>
          {actionError}
        </p>
      )}
      {applyNotice && (
        <ApplyOutcomeNotice
          runtimeApply={applyNotice}
          stationStopped={stationStopped}
          onRetry={onRetryApply ? retryApply : undefined}
          retryLabel={retryLabel}
          retrying={applyRetrying}
        />
      )}
      {checkedOk && !actionError && localFailure === null && (
        <p className="quantum-note" role="status">
          Ключ проверен
        </p>
      )}
      {checkCached && !actionError && localFailure === null && (
        <p className="quantum-note" role="status">
          Ответ проверки получен из кратковременного кэша сервера, новый запрос к ANU не выполнялся.
        </p>
      )}

      <div className="quantum-foot">
        <span className="quantum-foot__meta">
          Последняя проверка: {checkedAt ?? '—'}
        </span>
        <span className="quantum-foot__source">Последний источник: {lastSource}</span>
      </div>

      <ConfirmDialog
        open={confirmShared}
        title="Использовать общий ключ?"
        description={
          <>
            Собственный ключ станции
            {stationName ? ` «${stationName}»` : ''} будет удалён, после чего станция будет
            использовать настройку платформы. Квота общего ключа не сбрасывается.
          </>
        }
        confirmLabel="Использовать общий"
        busy={busy === 'shared'}
        onConfirm={useShared}
        onCancel={() => setConfirmShared(false)}
      />
    </Panel>
  );
}
