import { useEffect, useId, useRef, useState } from 'react';
import { Atom, Eye, EyeOff, Lock, RefreshCw } from 'lucide-react';
import { Button, IconButton, Panel } from '../components/ui';
import { ConfirmDialog } from '../components/Modal';
import { ApplyOutcomeNotice } from '../components/ApplyOutcomeNotice';
import { ErrorState, LoadingState } from '../components/States';
import { useToast } from '../components/Toasts';
import { api, errorMessage } from '../lib/api';
import { useResource } from '../lib/hooks';
import { formatDateTime } from '../lib/format';
import { useUnsavedChanges } from '../lib/unsaved';
import { safeErrorText } from '../lib/error-text';
import { anuAvailabilityReason, anuCurrentSource } from '../lib/anu';
import type {
  AnuAvailability,
  AnuKeyStatus,
  ApplyResultsSummary,
} from '../lib/types';
import { AnuQuotaMeter, AnuSourceFooter, AnuStatusRows } from './AnuStatusParts';

const KEY_MASK = '••••••••••••••••••••••••';
const MASK_ONLY = /^[•\u2022]+$/;
const ANU_KEY_URL = 'https://quantumnumbers.anu.edu.au/';

type LocalFailure = { target: 'draft' | 'saved'; category: string | null };

function localFailureStatus(
  baseKeyStatus: AnuKeyStatus,
  configured: boolean,
  failure: LocalFailure,
): { availability: AnuAvailability; keyStatus: AnuKeyStatus } | null {
  if (failure.target === 'draft' && configured) return null;
  const auth = failure.category === 'auth' || failure.category === 'invalid_request';
  if (auth) {
    return { keyStatus: 'key_rejected', availability: 'key_rejected' };
  }
  if (failure.category === 'quota' || failure.category === 'quota_exhausted') {
    return { keyStatus: baseKeyStatus, availability: 'quota_exhausted' };
  }
  if (failure.category === 'rate_limited') {
    return { keyStatus: baseKeyStatus, availability: 'rate_limited' };
  }
  return { keyStatus: baseKeyStatus, availability: 'temporarily_unavailable' };
}

function failureMessage(category: string | null): string {
  if (category === 'auth' || category === 'invalid_request') {
    return 'ANU отклонил ключ. Проверьте API-ключ и повторите.';
  }
  if (category === 'quota' || category === 'quota_exhausted') {
    return 'Месячная квота ANU исчерпана. Ключ не изменён.';
  }
  if (category === 'rate_limited') {
    return 'ANU временно ограничивает запросы. Ключ не изменён, попробуйте позже.';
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
  const [localFailure, setLocalFailure] = useState<LocalFailure | null>(null);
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

  const data = status.data;

  // Фоновое обновление статуса не сбрасывает черновик, editing/reveal и
  // локальное сообщение об ошибке. Состояние меняется только по явному
  // действию пользователя или после успешного сохранения/отключения ключа.

  const configured = Boolean(data?.configured);
  const baseAvailability: AnuAvailability = data?.availability ?? 'unknown';
  const baseKeyStatus: AnuKeyStatus = data?.keyStatus ?? 'not_configured';
  const override = localFailure
    ? localFailureStatus(baseKeyStatus, configured, localFailure)
    : null;
  const availability = override?.availability ?? baseAvailability;
  const keyStatus = override?.keyStatus ?? baseKeyStatus;
  const statusBusy = busy === 'check' || busy === 'save';
  const availabilityReason =
    data && !actionError && !statusBusy ? anuAvailabilityReason(availability) : null;
  const currentSource = data ? anuCurrentSource(data) : null;

  const startEdit = () => {
    if (busyRef.current) return;
    setEditing(true);
    setDraft('');
    setReveal(false);
    setActionError(null);
    setLocalFailure(null);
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
    setLocalFailure(null);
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
      setLocalFailure(null);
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
    setLocalFailure(null);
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
          setLocalFailure({ target: 'draft', category: check.category });
          return;
        }
        const saved = await api.platform.anu.save(value);
        if (!mounted.current) return;
        setDraft('');
        setReveal(false);
        setEditing(false);
        setLocalFailure(null);
        setActionError(null);
        const summary = saved.applyResults;
        const issue = summary && summary.status !== 'applied' ? summary : null;
        setApplySummary(issue);
        if (!issue) {
          toast.notify('success', 'Общий ключ ANU сохранён');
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
        setLocalFailure({ target: 'draft', category: null });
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
          setLocalFailure(null);
          setActionError(null);
          await status.reload(true);
        } else {
          setLocalFailure({ target: 'saved', category: result.category });
          setActionError(failureMessage(result.category));
        }
      } catch (caught) {
        if (!mounted.current) return;
        setLocalFailure({ target: 'saved', category: null });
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
        setLocalFailure(null);
        setActionError(null);
        const summary = removed.applyResults;
        const issue = summary && summary.status !== 'applied' ? summary : null;
        setApplySummary(issue);
        if (!issue) {
          toast.notify('success', 'Общий ключ ANU отключён');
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
      } else if (!result.ok) {
        const message = safeErrorText(result.error) ?? 'Не удалось применить настройки';
        setRetryError(
          result.errorId ? `${message} (ID: ${result.errorId})` : message,
        );
      } else {
        setApplySummary(null);
        toast.notify('success', 'Настройки применены на всех станциях');
      }
      await status.reload(true);
    } catch (caught) {
      if (!mounted.current) return;
      const message = errorMessage(caught);
      setRetryError(message);
    } finally {
      busyRef.current = false;
      if (mounted.current) setRetrying(false);
    }
  };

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
          <AnuStatusRows
            availability={availability}
            keyStatus={keyStatus}
            busy={statusBusy}
          />
          {availabilityReason && (
            <p
              className={`quantum-note ${availability === 'key_rejected' ? 'quantum-note--error' : 'quantum-note--warning'}`}
              role="status"
            >
              {availabilityReason}
            </p>
          )}
          <AnuQuotaMeter quota={data.quota} />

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
                      setLocalFailure(null);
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
          {checkCached && !actionError && !localFailure && (
            <p className="quantum-note" role="status">
              Ответ проверки получен из кратковременного кэша сервера, новый запрос к ANU не выполнялся.
            </p>
          )}

          <AnuSourceFooter
            checkedAt={data.lastCheckAt ? formatDateTime(data.lastCheckAt) : null}
            lastSource={data.lastUsedSource}
            lastSourceLabel={data.lastUsedSourceLabel}
            currentSource={currentSource}
          />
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
