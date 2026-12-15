import { useEffect, useId, useRef, useState } from 'react';
import { Atom, Eye, EyeOff, Lock, RefreshCw } from 'lucide-react';
import { Button, IconButton, Panel, Spinner } from '../components/ui';
import { ConfirmDialog } from '../components/Modal';
import { ApplyOutcomeNotice } from '../components/ApplyOutcomeNotice';
import { ErrorState, LoadingState } from '../components/States';
import { useToast } from '../components/Toasts';
import { api, errorMessage } from '../lib/api';
import { useResource } from '../lib/hooks';
import { formatDateTime } from '../lib/format';
import { useUnsavedChanges } from '../lib/unsaved';
import type { ApplyResultsSummary, PlatformAnuStatus } from '../lib/types';

const KEY_MASK = '••••••••••••••••••••••••';
const MASK_ONLY = /^[•\u2022]+$/;
const ANU_KEY_URL = 'https://quantumnumbers.anu.edu.au/';

function labelFor(status: PlatformAnuStatus, busy: boolean, failure: boolean): {
  label: string;
  tone: string;
} {
  if (busy) return { label: 'Проверяем…', tone: 'is-pending' };
  if (failure) return { label: 'Недоступен', tone: 'is-error' };
  if (!status.configured) return { label: 'Не подключён', tone: 'is-idle' };
  switch (status.state) {
    case 'connected':
      return { label: 'Подключён', tone: 'is-live' };
    case 'not_checked':
    case 'unknown':
      return { label: 'Не проверено', tone: 'is-pending' };
    case 'not_configured':
      return { label: 'Не подключён', tone: 'is-idle' };
    default:
      return { label: 'Недоступен', tone: 'is-error' };
  }
}

function failureMessage(category: string | null): string {
  if (category === 'auth' || category === 'invalid_request') {
    return 'ANU отклонил ключ. Проверьте API-ключ и повторите.';
  }
  if (category === 'rate_limited' || category === 'quota') {
    return 'Лимит запросов ANU. Ключ не изменён.';
  }
  return 'ANU временно недоступен. Ключ не изменён, попробуйте позже.';
}

export function PlatformAnuCard({ refreshToken = 0 }: { refreshToken?: number }) {
  const toast = useToast();
  const fieldId = useId();
  const errorId = useId();
  const status = useResource(() => api.platform.anu.get(), [refreshToken]);
  const mounted = useRef(true);
  const busyRef = useRef(false);
  const keyInputRef = useRef<HTMLInputElement | null>(null);
  const maskRef = useRef<HTMLDivElement | null>(null);

  const [draft, setDraft] = useState('');
  const [reveal, setReveal] = useState(false);
  const [editing, setEditing] = useState(false);
  const [busy, setBusy] = useState<'check' | 'save' | 'remove' | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);
  const [failure, setFailure] = useState(false);
  const [checkCached, setCheckCached] = useState(false);
  const [confirmRemove, setConfirmRemove] = useState(false);
  const [applySummary, setApplySummary] = useState<ApplyResultsSummary | null>(null);
  const [retrying, setRetrying] = useState(false);
  const [retryError, setRetryError] = useState<string | null>(null);
  useUnsavedChanges(editing && draft.trim().length > 0);

  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
    };
  }, []);

  // Фоновое обновление статуса не сбрасывает черновик, editing/reveal и
  // локальное сообщение об ошибке. Состояние меняется только по явному
  // действию пользователя или после успешного сохранения/отключения ключа.

  const data = status.data;
  const configured = Boolean(data?.configured);
  const view = data
    ? labelFor(data, busy === 'check' || busy === 'save', failure)
    : { label: status.loading ? 'Загрузка…' : 'Недоступно', tone: status.loading ? 'is-idle' : 'is-error' };

  const startEdit = () => {
    if (busyRef.current) return;
    setEditing(true);
    setDraft('');
    setReveal(false);
    setActionError(null);
    setFailure(false);
    setCheckCached(false);
    setApplySummary(null);
    setRetryError(null);
    window.setTimeout(() => {
      if (mounted.current) keyInputRef.current?.focus();
    }, 0);
  };

  const cancelEdit = () => {
    setEditing(false);
    setDraft('');
    setReveal(false);
    setActionError(null);
    setFailure(false);
    setCheckCached(false);
    setApplySummary(null);
    setRetryError(null);
    window.setTimeout(() => {
      if (mounted.current) maskRef.current?.focus();
    }, 0);
  };

  const refreshStatus = () => {
    // Явное «Обновить» снимает локальный вердикт проверки сохранённого ключа
    // только в режиме маски; открытый черновик/ошибку ввода не трогает.
    if (!editing && !draft.trim() && !reveal && configured) {
      setFailure(false);
      setActionError(null);
      setCheckCached(false);
    }
    setApplySummary(null);
    setRetryError(null);
    void status.reload();
  };

  const saveKey = () => {
    const value = draft.trim();
    if (busyRef.current) return;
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
    setFailure(false);
    setCheckCached(false);
    setApplySummary(null);
    setRetryError(null);
    void (async () => {
      try {
        const check = await api.platform.anu.check(value);
        if (!mounted.current) return;
        setCheckCached(check.cached);
        if (!check.ok) {
          setActionError(failureMessage(check.category));
          setFailure(true);
          return;
        }
        const saved = await api.platform.anu.save(value);
        if (!mounted.current) return;
        setDraft('');
        setReveal(false);
        setEditing(false);
        setFailure(false);
        setActionError(null);
        const summary = saved.applyResults;
        const issue = summary && summary.status !== 'applied' ? summary : null;
        setApplySummary(issue);
        if (!issue) {
          toast.notify('success', 'Общий ключ ANU сохранён');
        } else if (issue.status === 'restart_required') {
          toast.notify('info', 'Общий ключ ANU сохранён; для части станций требуется перезапуск движка');
        } else if (issue.status === 'partial') {
          toast.notify(
            'error',
            `Общий ключ ANU сохранён, но применён не на всех станциях (${issue.appliedCount} из ${issue.total})`,
          );
        } else {
          toast.notify('error', 'Общий ключ ANU сохранён, но ни одна станция не получила изменения');
        }
        await status.reload(true);
        window.setTimeout(() => {
          if (mounted.current) maskRef.current?.focus();
        }, 0);
      } catch (caught) {
        if (!mounted.current) return;
        const message = errorMessage(caught);
        const secret = draft.trim();
        setActionError(
          secret.length >= 6 && message.includes(secret)
            ? 'Не удалось сохранить ключ. Проверьте значение и повторите.'
            : message,
        );
        setFailure(true);
      } finally {
        busyRef.current = false;
        if (mounted.current) setBusy(null);
      }
    })();
  };

  const checkSaved = () => {
    if (busyRef.current) return;
    busyRef.current = true;
    setBusy('check');
    setActionError(null);
    void (async () => {
      try {
        const result = await api.platform.anu.check('');
        if (!mounted.current) return;
        setCheckCached(result.cached);
        if (result.ok) {
          setFailure(false);
          setActionError(null);
          await status.reload(true);
        } else {
          setFailure(true);
          setActionError(failureMessage(result.category));
        }
      } catch (caught) {
        if (!mounted.current) return;
        setFailure(true);
        setActionError(errorMessage(caught));
      } finally {
        busyRef.current = false;
        if (mounted.current) setBusy(null);
      }
    })();
  };

  const removeKey = () => {
    if (busyRef.current) return;
    busyRef.current = true;
    setBusy('remove');
    setActionError(null);
    setApplySummary(null);
    setRetryError(null);
    void (async () => {
      try {
        const removed = await api.platform.anu.remove();
        if (!mounted.current) return;
        setConfirmRemove(false);
        setEditing(false);
        setDraft('');
        setReveal(false);
        setFailure(false);
        setActionError(null);
        const summary = removed.applyResults;
        const issue = summary && summary.status !== 'applied' ? summary : null;
        setApplySummary(issue);
        if (!issue) {
          toast.notify('success', 'Общий ключ ANU отключён');
        } else if (issue.status === 'restart_required') {
          toast.notify('info', 'Общий ключ ANU отключён; для части станций требуется перезапуск движка');
        } else if (issue.status === 'partial') {
          toast.notify(
            'error',
            `Общий ключ ANU отключён, но применён не на всех станциях (${issue.appliedCount} из ${issue.total})`,
          );
        } else {
          toast.notify('error', 'Общий ключ ANU отключён, но ни одна станция не получила изменения');
        }
        await status.reload(true);
      } catch (caught) {
        if (!mounted.current) return;
        setActionError(errorMessage(caught));
      } finally {
        busyRef.current = false;
        if (mounted.current) {
          setBusy(null);
          setConfirmRemove(false);
        }
      }
    })();
  };

  const retryApply = async () => {
    if (retrying || busyRef.current) return;
    busyRef.current = true;
    setRetrying(true);
    setRetryError(null);
    try {
      const result = await api.platform.applyEffectiveSettings();
      if (!mounted.current) return;
      const summary = result.applyResults;
      const issue = summary && summary.status !== 'applied' ? summary : null;
      if (issue) {
        setApplySummary(issue);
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
        toast.notify('success', 'Настройки применены на всех станциях');
      }
      await status.reload(true);
    } catch (caught) {
      if (!mounted.current) return;
      const message = errorMessage(caught);
      setRetryError(message);
      toast.notify('error', message);
    } finally {
      busyRef.current = false;
      if (mounted.current) setRetrying(false);
    }
  };

  const lastSource = data?.lastUsedSource === 'anu'
    ? 'ANU'
    : data?.lastUsedSource === 'lfdr'
      ? 'LfDR'
      : data?.lastUsedSource === 'local'
        ? 'SystemRandom'
        : '—';
  const quota = data?.quota ?? null;

  return (
    <Panel className="settings-panel quantum-card">
      <div className="panel-head">
        <div>
          <h2 className="panel-title">
            <Atom size={16} aria-hidden="true" /> Квантовое перемешивание
          </h2>
          <p className="panel-subtitle">Общий ключ ANU для всех наследующих станций</p>
        </div>
        <Button
          variant="ghost"
          size="sm"
          icon={RefreshCw}
          onClick={refreshStatus}
          loading={status.loading && !status.data}
        >
          Обновить
        </Button>
      </div>

      {status.loading && !data ? (
        <LoadingState label="Загружаем состояние ANU…" rows={2} />
      ) : status.error && !data ? (
        <ErrorState message={status.error} onRetry={() => void status.reload()} />
      ) : data ? (
        <>
          <div className="quantum-provider">
            <span className="quantum-provider__name">ANU Quantum Numbers</span>
            <span className={`status-pill quantum-status ${view.tone}`} role="status" aria-live="polite">
              {busy === 'check' || busy === 'save' ? (
                <Spinner size={12} />
              ) : (
                <span className="status-pill__dot" aria-hidden="true" />
              )}
              <span>{view.label}</span>
            </span>
          </div>

          {data.lastError && !actionError && (
            <p className="quantum-note quantum-note--error" role="status">
              {data.lastError}
            </p>
          )}

          {configured && !editing ? (
            <div className="quantum-own">
              <div
                ref={maskRef}
                className="input quantum-key quantum-key--masked"
                role="group"
                tabIndex={-1}
                aria-label="Общий API-ключ: сохранён, значение скрыто"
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
                  onClick={checkSaved}
                  loading={busy === 'check'}
                  disabled={busy !== null}
                >
                  Проверить
                </Button>
                <Button variant="secondary" size="sm" onClick={startEdit} disabled={busy !== null}>
                  Заменить ключ
                </Button>
                <Button
                  variant="ghost"
                  size="sm"
                  onClick={() => setConfirmRemove(true)}
                  disabled={busy !== null}
                >
                  Отключить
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
                    disabled={busy !== null}
                    aria-describedby={actionError ? errorId : undefined}
                    onChange={(event) => {
                      setDraft(event.target.value);
                      setActionError(null);
                      setFailure(false);
                    }}
                  />
                  {draft.trim().length > 0 && (
                    <IconButton
                      icon={reveal ? EyeOff : Eye}
                      label={reveal ? 'Скрыть API-ключ' : 'Показать API-ключ'}
                      size="sm"
                      onClick={() => setReveal((value) => !value)}
                      disabled={busy !== null}
                    />
                  )}
                </div>
              </div>
              <p className="quantum-note">
                Применится к станциям, наследующим общую настройку. Собственные ключи станций не
                изменятся.
              </p>
              <div className="quantum-links">
                <a className="quantum-link" href={ANU_KEY_URL} target="_blank" rel="noopener noreferrer">
                  Получить API-ключ <span aria-hidden="true">↗</span>
                </a>
                <div className="quantum-actions">
                  {editing && (
                    <Button variant="secondary" size="sm" onClick={cancelEdit} disabled={busy !== null}>
                      Отмена
                    </Button>
                  )}
                  <Button
                    variant="primary"
                    size="sm"
                    type="submit"
                    loading={busy === 'save'}
                    disabled={!draft.trim() || busy !== null}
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
          {applySummary && (
            <ApplyOutcomeNotice
              summary={applySummary}
              isOwner
              onRetry={() => void retryApply()}
              retrying={retrying}
              retryError={retryError}
            />
          )}
          {checkCached && !actionError && !failure && (
            <p className="quantum-note" role="status">
              Ответ проверки получен из кратковременного кэша сервера, новый запрос к ANU не выполнялся.
            </p>
          )}

          <div className="quantum-foot">
            <span className="quantum-foot__meta">
              Последняя проверка: {data.lastCheckAt ? formatDateTime(data.lastCheckAt) : '—'}
            </span>
            <span className="quantum-foot__source">Последний источник: {lastSource}</span>
          </div>
          {quota && (
            <p className="quantum-foot__quota">
              Квота ANU: использовано {quota.used} из {quota.limit}, осталось {quota.remaining}
              {quota.month ? ` · ${quota.month}` : ''}
            </p>
          )}
        </>
      ) : null}

      <ConfirmDialog
        open={confirmRemove}
        title="Отключить общий ключ ANU?"
        description="Станции без собственного ключа начнут использовать резервные источники LfDR и SystemRandom. Сохранённые станции и их ключи не изменятся."
        confirmLabel="Отключить"
        danger
        busy={busy === 'remove'}
        onConfirm={removeKey}
        onCancel={() => setConfirmRemove(false)}
      />
    </Panel>
  );
}
