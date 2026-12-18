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
import { api, ApiError, errorMessage } from '../lib/api';
import {
  enrichmentProviderNotice,
  stationKeyStatusLabel,
} from '../lib/enrichment';
import { useResource } from '../lib/hooks';
import { useUnsavedChanges } from '../lib/unsaved';
import type {
  RuntimeApplyResult,
  StationConfigPatch,
  StationEnrichmentSettings,
} from '../lib/types';

const ACOUSTID_KEY_URL = 'https://acoustid.org/api-key';
const KEY_MASK = '••••••••••••••••••••••••';

interface SwitchesDraft {
  autoEnabled: boolean;
  audioEnabled: boolean;
  inheritUserKey: boolean;
}

function switchesFrom(enrichment: StationEnrichmentSettings): SwitchesDraft {
  return {
    autoEnabled: enrichment.autoEnabled,
    audioEnabled: enrichment.audioEnabled,
    inheritUserKey: enrichment.inheritUserKey,
  };
}

function sameSwitches(a: SwitchesDraft, b: SwitchesDraft): boolean {
  return (
    a.autoEnabled === b.autoEnabled &&
    a.audioEnabled === b.audioEnabled &&
    a.inheritUserKey === b.inheritUserKey
  );
}

type CardState = 'idle' | 'saving' | 'saved' | 'error';

export function StationEnrichmentCard({
  enrichment,
  onSave,
  onRefresh,
}: {
  enrichment: StationEnrichmentSettings;
  onSave: (patch: StationConfigPatch) => Promise<RuntimeApplyResult | null | void>;
  onRefresh?: () => void;
}) {
  const keyFieldId = useId();
  const mounted = useRef(true);
  const busyRef = useRef(false);
  const keyInputRef = useRef<HTMLInputElement | null>(null);
  const previousServerRef = useRef<SwitchesDraft>(switchesFrom(enrichment));
  const draftRef = useRef<SwitchesDraft>(switchesFrom(enrichment));
  const enrichmentRef = useRef(enrichment);
  enrichmentRef.current = enrichment;

  const [draft, setDraft] = useState<SwitchesDraft>(() => switchesFrom(enrichment));
  const [state, setState] = useState<CardState>('idle');
  const [error, setError] = useState<string | null>(null);
  const [keyEditing, setKeyEditing] = useState(false);
  const [keyDraft, setKeyDraft] = useState('');
  const [keyBusy, setKeyBusy] = useState<'save' | 'remove' | null>(null);
  const [keyError, setKeyError] = useState<string | null>(null);
  const [keyStatus, setKeyStatus] = useState<'idle' | 'saving' | 'saved' | 'error'>('idle');
  const [runtimeNotice, setRuntimeNotice] = useState<RuntimeApplyResult | null>(null);
  const diagnostics = useResource(
    () => api.admin.enrichment.status(),
    [enrichment.configEpoch],
    { pollMs: 30000 },
  );

  draftRef.current = draft;

  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
    };
  }, []);

  useEffect(() => {
    const next = switchesFrom(enrichment);
    const previous = previousServerRef.current;
    const current = draftRef.current;
    previousServerRef.current = next;
    if (sameSwitches(current, previous) || sameSwitches(current, next)) {
      setDraft(next);
    }
  }, [enrichment]);

  const serverDraft = switchesFrom(enrichment);
  const dirty = !sameSwitches(draft, serverDraft);
  useUnsavedChanges(dirty || keyDraft.trim().length > 0);

  const updateDraft = (patch: Partial<SwitchesDraft>) => {
    setDraft((current) => ({ ...current, ...patch }));
    setState('idle');
    setError(null);
    setRuntimeNotice(null);
  };

  const saveSwitches = async () => {
    if (!dirty || busyRef.current) return;
    const patch: NonNullable<StationConfigPatch['enrichment']> = {};
    if (draft.autoEnabled !== serverDraft.autoEnabled) patch.auto_enabled = draft.autoEnabled;
    if (draft.audioEnabled !== serverDraft.audioEnabled) {
      patch.audio_recognition_enabled = draft.audioEnabled;
    }
    if (draft.inheritUserKey !== serverDraft.inheritUserKey) {
      patch.inherit_user_key = draft.inheritUserKey;
    }
    if (Object.keys(patch).length === 0) return;
    busyRef.current = true;
    setState('saving');
    setError(null);
    setRuntimeNotice(null);
    try {
      const runtime = await onSave({ enrichment: patch });
      if (!mounted.current) return;
      setState('saved');
      const notice =
        runtime && (!runtime.applied || runtime.error) ? runtime : null;
      setRuntimeNotice(notice);
    } catch (caught) {
      if (!mounted.current) return;
      setState('error');
      setError(
        caught instanceof ApiError && caught.status === 409
          ? caught.message
          : errorMessage(caught),
      );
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
      await onSave({ enrichment: { acoustid_user_key: value } });
      if (!mounted.current) return;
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
      await onSave({ enrichment: { acoustid_user_key_action: 'delete' } });
      if (!mounted.current) return;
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

  const status = stationKeyStatusLabel(enrichment);
  const providerStatus = diagnostics.data?.providers?.acoustid ?? null;
  const providerNotice = enrichmentProviderNotice(providerStatus);
  const showProviderNotice =
    providerNotice &&
    !(providerStatus?.state === 'no_key' && status.label === 'Не подключён');
  const switchBusy = state === 'saving' || keyBusy !== null;
  const autoDisabled = !enrichment.globalAutoEnabled || switchBusy;
  const audioDisabled =
    !enrichment.globalAudioEnabled || !enrichment.appKeyConfigured || switchBusy;
  const inheritDisabled = !enrichment.inheritGlobal || switchBusy;

  return (
    <Panel className="settings-panel enrich-settings-card">
      <div className="panel-head">
        <div>
          <h2 className="panel-title">
            <Tags size={16} aria-hidden="true" /> Теги и обложки
          </h2>
        </div>
        {onRefresh && (
          <Button
            variant="ghost"
            size="sm"
            icon={RefreshCw}
            onClick={() => {
              onRefresh();
              void diagnostics.reload(true);
            }}
            disabled={switchBusy}
          >
            Обновить
          </Button>
        )}
      </div>

      <div className="enrich-status-row">
        <span className="enrich-status-label">Ключ AcoustID</span>
        <span className={`status-pill enrich-status ${status.tone}`} role="status" aria-live="polite">
          <span className="status-pill__dot" aria-hidden="true" />
          <span>{status.label}</span>
        </span>
      </div>
      {status.reason && (
        <p className="enrich-status-reason" role="status">
          {status.reason}
        </p>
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
          checked={enrichment.globalAutoEnabled ? draft.autoEnabled : false}
          onChange={(checked) => updateDraft({ autoEnabled: checked })}
          label="Автоматический поиск"
          description={
            !enrichment.globalAutoEnabled ? 'Отключено в настройках платформы' : undefined
          }
          disabled={autoDisabled}
        />
        <Switch
          checked={enrichment.globalAudioEnabled && enrichment.appKeyConfigured ? draft.audioEnabled : false}
          onChange={(checked) => updateDraft({ audioEnabled: checked })}
          label="Распознавание по аудио"
          description={
            !enrichment.globalAudioEnabled
              ? 'Отключено в настройках платформы'
              : !enrichment.appKeyConfigured
                ? 'Провайдер недоступен'
                : undefined
          }
          disabled={audioDisabled}
        />
        <Switch
          checked={enrichment.inheritGlobal ? draft.inheritUserKey : false}
          onChange={(checked) => updateDraft({ inheritUserKey: checked })}
          label="Наследовать общий ключ"
          description={
            !enrichment.inheritGlobal ? 'Отключено в настройках платформы' : undefined
          }
          disabled={inheritDisabled}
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
          Сохранить теги и обложки
        </Button>
        {dirty && (
          <Button
            variant="ghost"
            onClick={() => {
              setDraft(switchesFrom(enrichmentRef.current));
              setState('idle');
              setError(null);
              setRuntimeNotice(null);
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
      {runtimeNotice && (
        <p className="enrich-note enrich-note--warning" role="status">
          <AlertTriangle size={13} aria-hidden="true" /> Сохранено, но не применено на станции.
        </p>
      )}

      <details className="enrich-own-key">
        <summary>
          <span>Свой ключ AcoustID</span>
          <span className="enrich-own-key__state">
            {enrichment.ownKeyConfigured ? 'Свой ключ' : 'Не подключён'}
          </span>
        </summary>
        {enrichment.ownKeyConfigured && !keyEditing ? (
          <div className="enrich-own-key__body">
            <div
              className="input enrich-key-mask"
              role="group"
              tabIndex={-1}
              aria-label="Ключ AcoustID: сохранён, значение скрыто"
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
          </div>
        ) : (
          <form
            className="enrich-own-key__body"
            noValidate
            onSubmit={(event) => {
              event.preventDefault();
              void saveKey();
            }}
          >
            <div className="field enrich-own-key__field">
              <label className="field__label" htmlFor={keyFieldId}>
                Ключ AcoustID
              </label>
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
                  onChange={(event) => {
                    setKeyDraft(event.target.value);
                    setKeyError(null);
                    setKeyStatus('idle');
                  }}
                />
              </div>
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
                {enrichment.ownKeyConfigured && (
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
                  {enrichment.ownKeyConfigured ? 'Заменить ключ' : 'Сохранить ключ'}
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
      </details>
    </Panel>
  );
}
