import { useEffect, useId, useRef, useState } from 'react';
import { Atom, Eye, EyeOff, Lock, RefreshCw } from 'lucide-react';
import { Button, IconButton, Panel, Spinner } from '../components/ui';
import { ConfirmDialog } from '../components/Modal';
import { api, ApiError, errorMessage } from '../lib/api';
import type { RandomnessSource, RandomnessState, RandomnessStatus } from '../lib/types';
import { formatDateTime } from '../lib/format';

type StatusTone = 'is-live' | 'is-pending' | 'is-error' | 'is-idle';
type BusyAction = 'connect' | 'test' | 'replace' | 'disable' | null;
/** Источник текущей ошибки: несохранённый черновик или сохранённый ключ. */
type ErrorSource = 'draft' | 'saved' | null;

const SOURCE_LABELS: Record<RandomnessSource, string> = {
  anu: 'ANU',
  lfdr: 'LfDR',
  local: 'Локальный',
};

const ANU_KEY_URL = 'https://quantumnumbers.anu.edu.au/';

/**
 * Маска сохранённого ключа. Это исключительно константа представления: она не
 * лежит в состоянии черновика, не читается из DOM и не попадает ни в один
 * запрос. Настоящий ключ для маски не запрашивается.
 */
const KEY_MASK = '••••••••••••••••••••••••';

/** Только маска целиком: такой «ключ» не может быть настоящим. */
const MASK_ONLY = /^[•\u2022]+$/;

/**
 * Опрос локального статуса backend на открытой странице настроек. Никаких
 * запросов к ANU/LfDR и никаких перемешиваний: только GET статуса.
 */
const STATUS_POLL_MS = 12_000;

/** Категория сбоя проверки ANU -> состояние карточки. */
function categoryState(category: string | null): RandomnessState {
  switch (category) {
    case 'auth':
    case 'invalid_response':
    case 'invalid_request':
      return 'auth_error';
    case 'rate_limited':
    case 'quota':
      return 'rate_limited';
    case 'network':
    case 'timeout':
    case 'server':
    case 'tls':
      return 'error';
    default:
      return 'error';
  }
}

function effectiveState(
  status: RandomnessStatus | null,
  attemptState: RandomnessState | null,
  savedCheckFailure: RandomnessState | null,
): RandomnessState | null {
  if (!status) return attemptState;
  const anu = status.sources.anu;
  // Состояние неудачной попытки относится только к новому черновику и не
  // затирает отображение сохранённого рабочего подключения.
  if (!anu.configured && attemptState) return attemptState;
  // Неудачная проверка сохранённого ключа не должна маскироваться под
  // «Подключён», даже если backend не меняет сохранённое состояние.
  if (anu.configured && savedCheckFailure) return savedCheckFailure;
  return anu.state;
}

function presentation(
  status: RandomnessStatus | null,
  busy: BusyAction,
  attemptState: RandomnessState | null,
  savedCheckFailure: RandomnessState | null,
  loading: boolean,
  loadError: string | null,
): { label: string; tone: StatusTone } {
  if (busy === 'connect' || busy === 'test' || busy === 'replace') {
    return { label: 'Проверяем…', tone: 'is-pending' };
  }
  if (!status) {
    if (loading) return { label: 'Загрузка…', tone: 'is-idle' };
    return loadError
      ? { label: 'Недоступно', tone: 'is-error' }
      : { label: 'Нет данных', tone: 'is-error' };
  }
  const configured = status.sources.anu.configured;
  switch (effectiveState(status, attemptState, savedCheckFailure)) {
    case 'connected':
      return configured
        ? { label: 'Подключён', tone: 'is-live' }
        : { label: 'Не подключён', tone: 'is-idle' };
    case 'unknown':
      return configured
        ? { label: 'Не проверен', tone: 'is-pending' }
        : { label: 'Не подключён', tone: 'is-idle' };
    case 'auth_error':
      return { label: 'Неверный ключ', tone: 'is-error' };
    case 'rate_limited':
    case 'quota_exhausted':
      return { label: 'Лимит запросов', tone: 'is-pending' };
    case 'error':
      return { label: 'Временно недоступен', tone: 'is-pending' };
    case 'not_configured':
    default:
      return configured
        ? { label: 'Не проверен', tone: 'is-pending' }
        : { label: 'Не подключён', tone: 'is-idle' };
  }
}

function reasonText(
  status: RandomnessStatus | null,
  attemptState: RandomnessState | null,
  savedCheckFailure: RandomnessState | null,
): string | null {
  if (!status) return null;
  switch (effectiveState(status, attemptState, savedCheckFailure)) {
    case 'rate_limited':
    case 'quota_exhausted':
      return status.lastUsed.source !== null && status.lastUsed.source !== 'anu'
        ? 'Лимит запросов, используется резервный источник'
        : 'Лимит запросов ANU, попробуйте позже';
    case 'auth_error':
      return 'Проверьте API-ключ ANU';
    case 'error':
      return 'ANU временно недоступен, попробуйте позже';
    default:
      return null;
  }
}

function checkFailureText(category: string | null, saved: boolean): string {
  switch (categoryState(category)) {
    case 'auth_error':
      return saved
        ? 'ANU отклонил сохранённый ключ. Замените ключ ANU.'
        : 'ANU отклонил ключ. Проверьте API-ключ и повторите.';
    case 'rate_limited':
      return saved
        ? 'Лимит запросов ANU. Сохранённый ключ не изменён.'
        : 'Лимит запросов ANU исчерпан. Черновик сохранён, попробуйте позже.';
    default:
      return saved
        ? 'ANU временно недоступен. Сохранённый ключ не изменён.'
        : 'ANU временно недоступен. Черновик сохранён, попробуйте позже.';
  }
}

/**
 * Компактная карточка подключения ANU в «Настройках». Живёт собственным
 * lifecycle: обычное сохранение настроек станции не читает и не сбрасывает
 * черновик ключа, а сохранённый ключ никогда не запрашивается для показа.
 *
 * Сохранённый ключ показывается только визуальной маской; настоящий ввод
 * появляется исключительно по нажатию «Заменить ключ».
 */
export function QuantumSettingsCard({ refreshToken = 0 }: { refreshToken?: number }) {
  const fieldId = useId();
  const errorId = useId();
  const mounted = useRef(true);
  const busyRef = useRef(false);
  const keyInputRef = useRef<HTMLInputElement | null>(null);
  const maskRef = useRef<HTMLDivElement | null>(null);
  const loadSeq = useRef(0);
  const [status, setStatus] = useState<RandomnessStatus | null>(null);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [draft, setDraft] = useState('');
  const [reveal, setReveal] = useState(false);
  const [editing, setEditing] = useState(false);
  const [busy, setBusy] = useState<BusyAction>(null);
  const [attemptState, setAttemptState] = useState<RandomnessState | null>(null);
  const [savedCheckFailure, setSavedCheckFailure] = useState<RandomnessState | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);
  const [errorSource, setErrorSource] = useState<ErrorSource>(null);
  const [checkCached, setCheckCached] = useState(false);
  const [confirmDisable, setConfirmDisable] = useState(false);

  useEffect(() => {
    mounted.current = true;
    void loadStatus();
    return () => {
      mounted.current = false;
    };
    // Перезагрузка по кнопке «Обновить» страницы и повтор карточки.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [refreshToken]);

  // Актуализация без действий пользователя. Таймер живёт только на открытом
  // документе и снимается при unmount, скрытии вкладки и уходе со страницы.
  useEffect(() => {
    let timer: number | null = null;
    const stop = () => {
      if (timer !== null) {
        window.clearInterval(timer);
        timer = null;
      }
    };
    const start = () => {
      stop();
      timer = window.setInterval(() => {
        if (document.visibilityState !== 'visible' || busyRef.current) return;
        void loadStatus(true);
      }, STATUS_POLL_MS);
    };
    const onVisibility = () => {
      if (document.visibilityState === 'visible') start();
      else stop();
    };
    if (document.visibilityState === 'visible') start();
    document.addEventListener('visibilitychange', onVisibility);
    return () => {
      stop();
      document.removeEventListener('visibilitychange', onVisibility);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  async function loadStatus(silent = false): Promise<void> {
    const seq = ++loadSeq.current;
    if (!silent) setLoading(true);
    try {
      const next = await api.admin.randomness.get();
      if (!mounted.current || seq !== loadSeq.current) return;
      setStatus(next);
      setLoadError(null);
      if (!silent) {
        // Свежий ответ сервера снимает локальные вердикты проверки черновика.
        setSavedCheckFailure(null);
        setAttemptState(null);
        setActionError(null);
        setErrorSource(null);
        setCheckCached(false);
      }
    } catch (caught) {
      if (!mounted.current || seq !== loadSeq.current) return;
      // Фоновый сбой не должен перекрывать уже показанное рабочее состояние.
      if (!silent) setLoadError(errorMessage(caught));
    } finally {
      if (mounted.current && seq === loadSeq.current) setLoading(false);
    }
  }

  function focusSoon(target: () => HTMLElement | null): void {
    window.setTimeout(() => {
      if (mounted.current) target()?.focus();
    }, 0);
  }

  function focusKey(): void {
    focusSoon(() => keyInputRef.current);
  }

  function focusMask(): void {
    focusSoon(() => maskRef.current);
  }

  function clearLocalVerdicts(): void {
    setAttemptState(null);
    setSavedCheckFailure(null);
    setActionError(null);
    setErrorSource(null);
    setCheckCached(false);
  }

  async function runAction(kind: Exclude<BusyAction, null>, action: () => Promise<void>): Promise<void> {
    if (busyRef.current) return;
    busyRef.current = true;
    // Любой GET статуса, начатый до операции, становится устаревшим: его ответ
    // не должен перезаписать результат connect/replace/disable/test.
    loadSeq.current += 1;
    setActionError(null);
    setErrorSource(null);
    setBusy(kind);
    try {
      await action();
    } catch (caught) {
      if (mounted.current) {
        const message = errorMessage(caught);
        const secret = draft.trim();
        // Даже при ошибке не показываем введённый ключ, если сервер его повторил.
        setActionError(
          secret.length >= 6 && message.includes(secret)
            ? 'Не удалось выполнить действие. Проверьте ключ и повторите.'
            : message,
        );
        setErrorSource('draft');
      }
    } finally {
      busyRef.current = false;
      if (mounted.current) {
        setBusy(null);
        setLoading(false);
      }
    }
  }

  const configured = status?.sources.anu.configured ?? false;
  const showMask = configured && !editing;
  const hasDraft = draft.trim().length > 0;
  const view = presentation(status, busy, attemptState, savedCheckFailure, loading, loadError);
  const reason = reasonText(status, attemptState, savedCheckFailure);
  const lastSource = status?.lastUsed.source ? SOURCE_LABELS[status.lastUsed.source] : '—';
  const checkedAt = status?.sources.anu.lastSuccessAt
    ? formatDateTime(status.sources.anu.lastSuccessAt)
    : null;
  const formDisabled = !status || busy === 'disable';

  function clearDraft(): void {
    setDraft('');
    setReveal(false);
    setAttemptState(null);
    setActionError(null);
    setErrorSource(null);
    setCheckCached(false);
  }

  /** Пошаговое сохранение: сначала проверка нового ключа, только потом запись. */
  function saveCandidate(kind: 'connect' | 'replace'): void {
    const value = draft.trim();
    if (!value || busyRef.current) return;
    if (MASK_ONLY.test(value)) {
      // Маска — не ключ: такой черновик не уходит на сервер вообще.
      setActionError('Введите настоящий API-ключ ANU.');
      setErrorSource('draft');
      return;
    }
    void runAction(kind, async () => {
      const check = await api.admin.randomness.check(value);
      setCheckCached(check.cached);
      if (!check.ok) {
        if (!status?.sources.anu.configured) {
          setAttemptState(categoryState(check.category));
        }
        setActionError(checkFailureText(check.category, false));
        setErrorSource('draft');
        return;
      }
      let next: RandomnessStatus;
      try {
        next = await api.admin.randomness.save(value);
      } catch (caught) {
        if (!status?.sources.anu.configured) {
          setAttemptState(
            caught instanceof ApiError && caught.status === 422 ? 'auth_error' : 'error',
          );
        }
        throw caught;
      }
      setStatus(next);
      setDraft('');
      setReveal(false);
      setEditing(false);
      clearLocalVerdicts();
      if (next.sources.anu.configured) focusMask();
      else focusKey();
    });
  }

  function connect(): void {
    saveCandidate('connect');
  }

  function replace(): void {
    saveCandidate('replace');
  }

  function startReplace(): void {
    if (busyRef.current || !configured) return;
    setEditing(true);
    setReveal(false);
    setDraft('');
    setAttemptState(null);
    setCheckCached(false);
    if (errorSource === 'draft') {
      setActionError(null);
      setErrorSource(null);
    }
    // Автофокус только при входе в режим замены.
    focusKey();
  }

  function cancelReplace(): void {
    setDraft('');
    setReveal(false);
    setEditing(false);
    setAttemptState(null);
    setCheckCached(false);
    // Сохранённый ключ и вердикт по нему не трогаем: отменяется только черновик.
    if (errorSource === 'draft') {
      setActionError(null);
      setErrorSource(null);
    }
    focusMask();
  }

  function testSaved(): void {
    if (busyRef.current) return;
    void runAction('test', async () => {
      // Пустой api_key проверяет именно сохранённый ключ; черновик не
      // отправляется, не меняется и не очищается.
      const result = await api.admin.randomness.check('');
      setStatus(result.status);
      setAttemptState(null);
      setCheckCached(result.cached);
      if (result.ok) {
        setSavedCheckFailure(null);
        setActionError(null);
        setErrorSource(null);
      } else {
        setSavedCheckFailure(categoryState(result.category));
        setActionError(checkFailureText(result.category, true));
        setErrorSource('saved');
      }
    });
  }

  function disable(): void {
    if (busyRef.current) return;
    void runAction('disable', async () => {
      const next = await api.admin.randomness.remove();
      setStatus(next);
      setDraft('');
      setReveal(false);
      setEditing(false);
      clearLocalVerdicts();
      setConfirmDisable(false);
      focusKey();
    }).finally(() => {
      if (mounted.current) setConfirmDisable(false);
    });
  }

  function submitFromForm(): void {
    if (!status || busyRef.current) return;
    if (!configured) {
      if (hasDraft) connect();
      return;
    }
    if (editing && hasDraft) replace();
  }

  return (
    <Panel className="settings-panel quantum-card">
      <div className="panel-head">
        <div>
          <h2 className="panel-title">
            <Atom size={16} aria-hidden="true" /> Квантовое перемешивание
          </h2>
        </div>
      </div>

      <div className="quantum-provider">
        <span className="quantum-provider__name">ANU Quantum Numbers</span>
        <span
          className={`status-pill quantum-status ${view.tone}`}
          role="status"
          aria-live="polite"
        >
          {loading && !status ? (
            <Spinner size={12} />
          ) : (
            <span className="status-pill__dot" aria-hidden="true" />
          )}
          <span>{view.label}</span>
        </span>
      </div>

      {reason && <p className="quantum-reason">{reason}</p>}

      <form
        className="quantum-form"
        noValidate
        onSubmit={(event) => {
          event.preventDefault();
          submitFromForm();
        }}
      >
        <div className="field quantum-field">
          <label className="field__label" htmlFor={showMask ? undefined : fieldId}>
            API-ключ
          </label>
          <div className="quantum-key-row">
            {showMask ? (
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
            ) : (
              <>
                <input
                  id={fieldId}
                  ref={keyInputRef}
                  className="input quantum-key"
                  type={reveal ? 'text' : 'password'}
                  value={draft}
                  placeholder={configured ? 'Введите новый ключ' : 'Введите API-ключ ANU'}
                  autoComplete="off"
                  spellCheck={false}
                  disabled={formDisabled}
                  aria-describedby={actionError ? errorId : undefined}
                  onChange={(event) => {
                    setDraft(event.target.value);
                    setAttemptState(null);
                    setActionError(null);
                    setErrorSource(null);
                    setCheckCached(false);
                  }}
                  onKeyDown={(event) => {
                    if (event.key !== 'Escape') return;
                    if (editing) {
                      event.preventDefault();
                      cancelReplace();
                    } else if (draft.length > 0) {
                      event.preventDefault();
                      clearDraft();
                    }
                  }}
                />
                {hasDraft && (
                  <IconButton
                    icon={reveal ? EyeOff : Eye}
                    label={reveal ? 'Скрыть API-ключ' : 'Показать API-ключ'}
                    size="sm"
                    onClick={() => setReveal((current) => !current)}
                    disabled={formDisabled}
                  />
                )}
              </>
            )}
          </div>
        </div>

        <div className="quantum-links">
          {(!configured || editing) && (
            <a
              className="quantum-link"
              href={ANU_KEY_URL}
              target="_blank"
              rel="noopener noreferrer"
            >
              Получить API-ключ <span aria-hidden="true">↗</span>
            </a>
          )}

          <div className="quantum-actions">
            {!configured ? (
              <Button
                variant="primary"
                onClick={connect}
                loading={busy === 'connect'}
                disabled={!hasDraft || formDisabled}
              >
                {busy === 'connect' ? 'Проверяем…' : 'Подключить'}
              </Button>
            ) : editing ? (
              <>
                <Button
                  variant="secondary"
                  onClick={cancelReplace}
                  disabled={busy !== null}
                >
                  Отмена
                </Button>
                <Button
                  variant="primary"
                  onClick={replace}
                  loading={busy === 'replace'}
                  disabled={!hasDraft || formDisabled}
                >
                  {busy === 'replace' ? 'Проверяем…' : 'Сохранить ключ'}
                </Button>
              </>
            ) : (
              <>
                <Button
                  variant="secondary"
                  onClick={testSaved}
                  loading={busy === 'test'}
                  disabled={formDisabled}
                >
                  {busy === 'test' ? 'Проверяем…' : 'Проверить'}
                </Button>
                <Button
                  variant="secondary"
                  onClick={startReplace}
                  disabled={busy !== null || !status}
                >
                  Заменить ключ
                </Button>
                <Button
                  variant="ghost"
                  size="sm"
                  className="quantum-disable"
                  onClick={() => setConfirmDisable(true)}
                  disabled={busy !== null}
                >
                  Отключить
                </Button>
              </>
            )}
          </div>
        </div>

        {actionError && (
          <p className="quantum-note quantum-note--error" role="alert" id={errorId}>
            {actionError}
          </p>
        )}

        {checkCached && !actionError && (
          <p className="quantum-note" role="status">
            Ответ проверки получен из кратковременного кэша сервера, новый запрос к ANU не
            выполнялся.
          </p>
        )}

        {loadError && status && (
          <p className="quantum-note quantum-note--error" role="status">
            Не удалось обновить состояние ANU.
          </p>
        )}

        {loadError && !status && (
          <div className="quantum-load-error" role="alert">
            <p className="quantum-note quantum-note--error">
              Не удалось получить состояние ANU.
            </p>
            <Button
              variant="ghost"
              size="sm"
              icon={RefreshCw}
              onClick={() => void loadStatus()}
              loading={loading}
            >
              Повторить
            </Button>
          </div>
        )}
      </form>

      <div className="quantum-foot">
        <span className="quantum-foot__source">Последний источник: {lastSource}</span>
        {checkedAt && <span className="quantum-foot__meta">Проверено: {checkedAt}</span>}
      </div>

      <ConfirmDialog
        open={confirmDisable}
        title="Отключить ANU?"
        description="Сохранённый ключ будет удалён. Перемешивание продолжит работать через LfDR, затем локальный генератор."
        confirmLabel="Отключить"
        danger
        busy={busy === 'disable'}
        onConfirm={disable}
        onCancel={() => setConfirmDisable(false)}
      />
    </Panel>
  );
}
