import { useEffect, useId, useRef, useState } from 'react';
import {
  AlertTriangle,
  CheckCircle2,
  ExternalLink,
  Lock,
  RefreshCw,
  Save,
  Tags,
  XCircle,
} from 'lucide-react';
import { Button, Panel, Spinner, Switch } from '../components/ui';
import { ErrorState, LoadingState } from '../components/States';
import { api, ApiError, errorMessage } from '../lib/api';
import {
  enrichmentProviderNotice,
  platformInheritanceStatusLabel,
} from '../lib/enrichment';
import { useResource } from '../lib/hooks';
import { useUnsavedChanges } from '../lib/unsaved';
import type { PlatformEnrichmentState } from '../lib/types';

const ACOUSTID_KEY_URL = 'https://acoustid.org/api-key';
const KEY_MASK = '••••••••••••••••••••••••';

interface SwitchDraft {
  autoEnabled: boolean;
  audioRecognitionEnabled: boolean;
  inheritUserKey: boolean;
}

function draftFrom(state: PlatformEnrichmentState): SwitchDraft {
  return {
    autoEnabled: state.autoEnabled,
    audioRecognitionEnabled: state.audioRecognitionEnabled,
    inheritUserKey: state.inheritUserKey,
  };
}

function sameDraft(a: SwitchDraft, b: SwitchDraft): boolean {
  return (
    a.autoEnabled === b.autoEnabled &&
    a.audioRecognitionEnabled === b.audioRecognitionEnabled &&
    a.inheritUserKey === b.inheritUserKey
  );
}

export function PlatformEnrichmentCard({
  refreshToken = 0,
  stationSlug = null,
}: {
  refreshToken?: number;
  stationSlug?: string | null;
}) {
  const keyFieldId = useId();
  const mounted = useRef(true);
  const busyRef = useRef(false);
  const keyInputRef = useRef<HTMLInputElement | null>(null);
  const status = useResource(() => api.platform.enrichment.get(), [refreshToken]);

  const [server, setServer] = useState<PlatformEnrichmentState | null>(null);
  const previousServerRef = useRef<SwitchDraft | null>(null);
  const draftRef = useRef<SwitchDraft>({
    autoEnabled: true,
    audioRecognitionEnabled: true,
    inheritUserKey: true,
  });
  const [draft, setDraft] = useState<SwitchDraft>({
    autoEnabled: true,
    audioRecognitionEnabled: true,
    inheritUserKey: true,
  });
  const [state, setState] = useState<'idle' | 'saving' | 'saved' | 'error'>('idle');
  const [error, setError] = useState<string | null>(null);
  const [conflict, setConflict] = useState(false);
  const [keyEditing, setKeyEditing] = useState(false);
  const [keyDraft, setKeyDraft] = useState('');
  const [keyBusy, setKeyBusy] = useState<'save' | 'remove' | null>(null);
  const [keyError, setKeyError] = useState<string | null>(null);
  const [keyStatus, setKeyStatus] = useState<'idle' | 'saving' | 'saved' | 'error'>('idle');

  draftRef.current = draft;

  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
    };
  }, []);

  useEffect(() => {
    if (status.data) setServer(status.data);
  }, [status.data]);

  const data = server ?? status.data;
  const diagnostics = useResource(
    () =>
      stationSlug
        ? api.admin.enrichment.status(stationSlug)
        : Promise.resolve(null),
    [stationSlug, refreshToken, data?.configEpoch],
    { pollMs: 30000 },
  );

  useEffect(() => {
    if (!data) return;
    const next = draftFrom(data);
    const previous = previousServerRef.current;
    const current = draftRef.current;
    previousServerRef.current = next;
    if (!previous || sameDraft(current, previous) || sameDraft(current, next)) {
      setDraft(next);
    }
  }, [data]);

  const serverDraft = data ? draftFrom(data) : null;
  const dirty = Boolean(serverDraft && !sameDraft(draft, serverDraft));
  useUnsavedChanges(dirty || keyDraft.trim().length > 0);

  const updateDraft = (patch: Partial<SwitchDraft>) => {
    setDraft((current) => ({ ...current, ...patch }));
    setState('idle');
    setError(null);
    setConflict(false);
  };

  const saveSwitches = async () => {
    if (!data || !serverDraft || !dirty || busyRef.current) return;
    const patch: {
      auto_enabled?: boolean;
      audio_recognition_enabled?: boolean;
      inherit_user_key?: boolean;
      config_epoch?: string;
    } = {};
    if (draft.autoEnabled !== serverDraft.autoEnabled) patch.auto_enabled = draft.autoEnabled;
    if (draft.audioRecognitionEnabled !== serverDraft.audioRecognitionEnabled) {
      patch.audio_recognition_enabled = draft.audioRecognitionEnabled;
    }
    if (draft.inheritUserKey !== serverDraft.inheritUserKey) {
      patch.inherit_user_key = draft.inheritUserKey;
    }
    if (
      patch.auto_enabled === undefined &&
      patch.audio_recognition_enabled === undefined &&
      patch.inherit_user_key === undefined
    ) {
      return;
    }
    if (data.configEpoch) patch.config_epoch = data.configEpoch;
    busyRef.current = true;
    setState('saving');
    setError(null);
    setConflict(false);
    try {
      const updated = await api.platform.enrichment.update(patch);
      if (!mounted.current) return;
      setServer(updated);
      setState('saved');
    } catch (caught) {
      if (!mounted.current) return;
      setState('error');
      if (caught instanceof ApiError && caught.status === 409) {
        setConflict(true);
        setError('Настройки уже изменились.');
      } else {
        setError(errorMessage(caught));
      }
    } finally {
      busyRef.current = false;
    }
  };

  const reloadLatest = async () => {
    if (busyRef.current) return;
    busyRef.current = true;
    setError(null);
    setConflict(false);
    try {
      const latest = await api.platform.enrichment.get();
      if (!mounted.current) return;
      setServer(latest);
      previousServerRef.current = draftFrom(latest);
      setDraft(draftFrom(latest));
      setState('idle');
    } catch (caught) {
      if (!mounted.current) return;
      setError(errorMessage(caught));
      setState('error');
    } finally {
      busyRef.current = false;
    }
  };

  const startKeyEdit = () => {
    if (busyRef.current) return;
    setKeyEditing(true);
    setKeyDraft('');
    setKeyError(null);
    setKeyStatus('idle');
    window.setTimeout(() => {
      if (mounted.current) keyInputRef.current?.focus();
    }, 0);
  };

  const cancelKeyEdit = () => {
    setKeyEditing(false);
    setKeyDraft('');
    setKeyError(null);
    setKeyStatus('idle');
  };

  const saveKey = async () => {
    const value = keyDraft.trim();
    if (!value) {
      setKeyError('Введите ключ AcoustID');
      return;
    }
    if (busyRef.current) return;
    busyRef.current = true;
    setKeyBusy('save');
    setKeyStatus('saving');
    setKeyError(null);
    try {
      const updated = await api.platform.enrichment.saveKey(value);
      if (!mounted.current) return;
      setServer(updated);
      setKeyDraft('');
      setKeyEditing(false);
      setKeyStatus('saved');
    } catch (caught) {
      if (!mounted.current) return;
      const message = errorMessage(caught);
      const secret = keyDraft.trim();
      setKeyStatus('error');
      setKeyError(
        secret.length >= 6 && message.includes(secret)
          ? 'Не удалось сохранить ключ. Проверьте значение и повторите.'
          : message,
      );
    } finally {
      busyRef.current = false;
      if (mounted.current) setKeyBusy(null);
    }
  };

  const removeKey = async () => {
    if (busyRef.current) return;
    busyRef.current = true;
    setKeyBusy('remove');
    setKeyStatus('saving');
    setKeyError(null);
    try {
      const updated = await api.platform.enrichment.removeKey();
      if (!mounted.current) return;
      setServer(updated);
      setKeyEditing(false);
      setKeyDraft('');
      setKeyStatus('saved');
    } catch (caught) {
      if (!mounted.current) return;
      setKeyStatus('error');
      setKeyError(errorMessage(caught));
    } finally {
      busyRef.current = false;
      if (mounted.current) setKeyBusy(null);
    }
  };

  const switchBusy = state === 'saving' || keyBusy !== null;
  const inheritanceStatus = data ? platformInheritanceStatusLabel(data) : null;
  const providerAvailable = Boolean(data?.appKeyConfigured);
  const providerStatus = diagnostics.data?.providers?.acoustid ?? null;
  const providerNotice = enrichmentProviderNotice(providerStatus);
  const showProviderNotice =
    providerNotice &&
    !(providerStatus?.state === 'no_key' && inheritanceStatus?.label === 'Не подключён');

  return (
    <Panel className="settings-panel enrich-settings-card">
      <div className="panel-head">
        <div>
          <h2 className="panel-title">
            <Tags size={16} aria-hidden="true" /> Поиск тегов и обложек
          </h2>
        </div>
        <Button
          variant="ghost"
          size="sm"
          icon={RefreshCw}
          onClick={() => {
            void status.reload();
            void diagnostics.reload(true);
          }}
          loading={status.loading && !data}
          disabled={switchBusy}
        >
          Обновить
        </Button>
      </div>

      {status.loading && !data ? (
        <LoadingState label="Загружаем настройки поиска…" rows={2} />
      ) : status.error && !data ? (
        <ErrorState message={status.error} onRetry={() => void status.reload()} />
      ) : data ? (
        <>
          {inheritanceStatus && (
            <>
              <div className="enrich-status-row">
                <span className="enrich-status-label">Общий ключ AcoustID</span>
                <span
                  className={`status-pill enrich-status ${inheritanceStatus.tone}`}
                  role="status"
                  aria-live="polite"
                >
                  <span className="status-pill__dot" aria-hidden="true" />
                  <span>{inheritanceStatus.label}</span>
                </span>
              </div>
              {inheritanceStatus.reason && (
                <p className="enrich-status-reason" role="status">
                  {inheritanceStatus.reason}
                </p>
              )}
            </>
          )}
          {showProviderNotice && providerNotice && (
            <p
              className={`enrich-provider-note enrich-note enrich-note--${providerNotice.tone === 'is-error' ? 'error' : 'warning'}`}
              role="status"
            >
              {providerNotice.tone === 'is-warning' && (
                <AlertTriangle size={13} aria-hidden="true" />
              )}
              {providerNotice.label}
            </p>
          )}

          <div className="enrich-switches">
            <Switch
              checked={draft.autoEnabled}
              onChange={(checked) => updateDraft({ autoEnabled: checked })}
              label="Автоматический поиск"
              disabled={switchBusy}
            />
            <Switch
              checked={providerAvailable ? draft.audioRecognitionEnabled : false}
              onChange={(checked) => updateDraft({ audioRecognitionEnabled: checked })}
              label="Распознавание по аудио"
              description={!providerAvailable ? 'Провайдер недоступен' : undefined}
              disabled={!providerAvailable || switchBusy}
            />
            <Switch
              checked={draft.inheritUserKey}
              onChange={(checked) => updateDraft({ inheritUserKey: checked })}
              label="Разрешить наследование общего ключа"
              disabled={switchBusy}
            />
          </div>

          <div className="settings-actions enrich-actions">
            <Button
              variant="primary"
              icon={Save}
              onClick={() => void saveSwitches()}
              loading={state === 'saving'}
              disabled={!dirty || switchBusy}
            >
              Сохранить поиск
            </Button>
            {dirty && (
              <Button
                variant="ghost"
                onClick={() => {
                  if (!serverDraft) return;
                  setDraft(serverDraft);
                  setState('idle');
                  setError(null);
                  setConflict(false);
                }}
                disabled={switchBusy}
              >
                Отмена
              </Button>
            )}
            {state === 'saving' && (
              <span className="save-state save-state--saving" role="status">
                <Spinner size={13} /> Сохранение…
              </span>
            )}
            {state === 'error' && (
              <span className="save-state save-state--error" role="alert">
                <XCircle size={14} aria-hidden="true" /> {error ?? 'Не удалось сохранить'}
              </span>
            )}
            {state === 'error' && conflict && (
              <Button variant="secondary" size="sm" onClick={() => void reloadLatest()}>
                Обновить
              </Button>
            )}
            {state === 'saved' && !dirty && (
              <span className="save-state save-state--saved" role="status">
                <CheckCircle2 size={14} aria-hidden="true" /> Сохранено
              </span>
            )}
            {dirty && state !== 'saving' && state !== 'error' && (
              <span className="save-state save-state--dirty" role="status">
                Есть изменения
              </span>
            )}
          </div>

          <div className="enrich-platform-key">
            <div className="field enrich-platform-key__field">
              <span className="field__label">Общий ключ AcoustID</span>
              {data.globalUserKeyConfigured && !keyEditing ? (
                <>
                  <div
                    className="input enrich-key-mask"
                    role="group"
                    tabIndex={-1}
                    aria-label="Общий ключ AcoustID: сохранён, значение скрыто"
                  >
                    <Lock size={12} aria-hidden="true" />
                    <span aria-hidden="true">{KEY_MASK}</span>
                  </div>
                  <div className="enrich-key-actions">
                    <Button
                      variant="secondary"
                      size="sm"
                      onClick={startKeyEdit}
                      disabled={switchBusy}
                    >
                      Заменить
                    </Button>
                    <Button
                      variant="ghost"
                      size="sm"
                      onClick={() => void removeKey()}
                      loading={keyBusy === 'remove'}
                      disabled={switchBusy}
                    >
                      Удалить
                    </Button>
                  </div>
                </>
              ) : (
                <form
                  className="enrich-key-form"
                  noValidate
                  onSubmit={(event) => {
                    event.preventDefault();
                    void saveKey();
                  }}
                >
                  <div className="enrich-key-row">
                    <input
                      id={keyFieldId}
                      ref={keyInputRef}
                      className="input"
                      type="password"
                      value={keyDraft}
                      placeholder="Вставьте ключ AcoustID"
                      autoComplete="off"
                      spellCheck={false}
                      disabled={keyBusy !== null || state === 'saving'}
                      aria-label="Общий ключ AcoustID"
                      onChange={(event) => {
                        setKeyDraft(event.target.value);
                        setKeyError(null);
                        setKeyStatus('idle');
                      }}
                    />
                  </div>
                  <p className="enrich-note">
                    Передаются отпечаток и длительность; аудиофайл не отправляется.
                  </p>
                  <div className="enrich-key-links">
                    <a
                      className="quantum-link"
                      href={ACOUSTID_KEY_URL}
                      target="_blank"
                      rel="noopener noreferrer"
                    >
                      Получить ключ <ExternalLink size={12} aria-hidden="true" />
                    </a>
                    <div className="enrich-key-actions">
                      {(keyEditing || data.globalUserKeyConfigured) && (
                        <Button
                          variant="ghost"
                          size="sm"
                          onClick={cancelKeyEdit}
                          disabled={switchBusy}
                        >
                          Отмена
                        </Button>
                      )}
                      <Button
                        variant="secondary"
                        size="sm"
                        type="submit"
                        loading={keyBusy === 'save'}
                        disabled={!keyDraft.trim() || switchBusy}
                      >
                        {data.globalUserKeyConfigured ? 'Заменить ключ' : 'Сохранить ключ'}
                      </Button>
                    </div>
                  </div>
                </form>
              )}
              {keyError && (
                <p className="enrich-error" role="alert">
                  {keyError}
                </p>
              )}
              {keyStatus === 'saved' && !keyError && (
                <p className="enrich-note" role="status">
                  Ключ сохранён
                </p>
              )}
            </div>
            <div className="enrich-platform-meta">
              <span>Ключ приложения: {data.appKeyConfigured ? 'Настроен' : 'Не настроен'}</span>
              {!data.appKeyConfigured && (
                <span className="enrich-note enrich-note--warning" role="status">
                  <AlertTriangle size={13} aria-hidden="true" /> AcoustID недоступен
                </span>
              )}
            </div>
          </div>
        </>
      ) : null}
    </Panel>
  );
}
