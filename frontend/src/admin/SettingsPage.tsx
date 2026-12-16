import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import {
  AlertTriangle,
  CheckCircle2,
  HardDrive,
  Radio,
  RefreshCw,
  Save,
  Server,
  Settings2,
  Trash2,
  XCircle,
} from 'lucide-react';
import {
  Button,
  IconButton,
  Panel,
  SelectField,
  Spinner,
  Switch,
  TextAreaField,
  TextField,
} from '../components/ui';
import { Modal } from '../components/Modal';
import { EmptyState, ErrorState, LoadingState } from '../components/States';
import { StationLogo } from '../components/StationLogo';
import { TimezoneSelect } from '../components/TimezoneSelect';
import { useToast } from '../components/Toasts';
import { useLive } from '../lib/live';
import { useResource } from '../lib/hooks';
import { useAuth } from '../lib/auth';
import { api, ApiError, errorMessage } from '../lib/api';
import { notifyDataChanged, useDataChanged } from '../lib/refresh';
import { useStationSlug } from '../lib/routes';
import { useUnsavedChanges } from '../lib/unsaved';
import {
  formatBytes,
  formatCount,
  formatDateTime,
  isValidTimeZone,
  transitionLabel,
} from '../lib/format';
import { validateSlug } from '../lib/slugs';
import { clearStationOnboardingState } from '../lib/onboarding';
import type { RuntimeApplyResult, StationConfig } from '../lib/types';
import { QuantumSettingsCard } from './QuantumSettingsCard';
import { DeleteStationDialog } from './DeleteStationDialog';
import { SettingsLayout } from './SettingsLayout';
import { compactDiagnosticIds, describeService } from '../lib/service-diagnostics';
import { ApplyOutcomeNotice, applyErrorText } from '../components/ApplyOutcomeNotice';
import { CopyButton } from '../components/CopyButton';

const BITRATES = [96, 112, 128, 160, 192, 224, 256, 320];
const TRANSITIONS = ['after_track', 'immediate'];
const DEFAULT_SENTINEL = '__default__';

interface CardState {
  state: 'idle' | 'saving' | 'saved' | 'warning' | 'error' | 'conflict';
  error: string | null;
  runtimeApply?: RuntimeApplyResult | null;
  bitrateChanged?: boolean;
}

const IDLE_CARD: CardState = { state: 'idle', error: null };

interface AboutDraft {
  name: string;
  slug: string;
  description: string;
  genre: string;
  streamName: string;
  visible: boolean;
  icon: string;
  color: string;
}

interface BroadcastDraft {
  bitrate: number | null;
  transition: string | null;
}

interface ScheduleDraft {
  timezone: string | null;
}

function aboutFromConfig(config: StationConfig): AboutDraft {
  return {
    name: config.name,
    slug: config.slug,
    description: config.description ?? '',
    genre: config.genre ?? '',
    streamName: config.streamName ?? '',
    visible: config.visible,
    icon: config.icon,
    color: config.color,
  };
}

function aboutEquals(a: AboutDraft, b: AboutDraft): boolean {
  return (
    a.name === b.name &&
    a.slug === b.slug &&
    a.description === b.description &&
    a.genre === b.genre &&
    a.streamName === b.streamName &&
    a.visible === b.visible &&
    a.icon === b.icon &&
    a.color === b.color
  );
}

function broadcastFromConfig(config: StationConfig): BroadcastDraft {
  return { bitrate: config.overrides.bitrate, transition: config.overrides.transition };
}

function broadcastEquals(a: BroadcastDraft, b: BroadcastDraft): boolean {
  return a.bitrate === b.bitrate && a.transition === b.transition;
}

function scheduleFromConfig(config: StationConfig): ScheduleDraft {
  return { timezone: config.overrides.timezone };
}

function scheduleEquals(a: ScheduleDraft, b: ScheduleDraft): boolean {
  return a.timezone === b.timezone;
}

function SaveState({
  card,
  dirty,
  conflict,
  onRetry,
  onLoadActual,
}: {
  card: CardState;
  dirty: boolean;
  conflict: boolean;
  onRetry: () => void;
  onLoadActual: () => void;
}) {
  if (card.state === 'saving') {
    return (
      <span className="save-state save-state--saving" role="status">
        <Spinner size={13} /> Сохранение…
      </span>
    );
  }
  if (conflict) {
    return (
      <span className="save-state save-state--conflict" role="alert">
        <AlertTriangle size={14} aria-hidden="true" /> Конфликт данных
        {card.error ? `: ${card.error}` : '.'}
        <span className="save-state__actions">
          <Button variant="secondary" size="sm" onClick={onRetry}>
            Применить мои изменения
          </Button>
          <Button variant="ghost" size="sm" onClick={onLoadActual}>
            Загрузить актуальные
          </Button>
        </span>
      </span>
    );
  }
  if (card.state === 'warning') {
    return (
      <span className="save-state save-state--warning" role="status">
        <AlertTriangle size={14} aria-hidden="true" /> {card.error ?? 'Сохранено, но есть замечания'}
      </span>
    );
  }
  if (card.state === 'error') {
    return (
      <span className="save-state save-state--error" role="alert">
        <XCircle size={14} aria-hidden="true" /> {card.error ?? 'Не удалось сохранить'}
      </span>
    );
  }
  if (dirty) {
    return (
      <span className="save-state save-state--dirty" role="status">
        Есть изменения
      </span>
    );
  }
  if (card.state === 'saved') {
    return (
      <span className="save-state save-state--saved" role="status">
        <CheckCircle2 size={14} aria-hidden="true" /> Сохранено
      </span>
    );
  }
  return null;
}

const serviceStateTone: Record<string, string> = {
  active: 'dot--live',
  inactive: 'dot--idle',
  failed: 'dot--error',
  starting: 'dot--pending',
  unknown: 'dot--idle',
};

function rawText(value: unknown): string | null {
  return typeof value === 'string' && value.trim() ? value.trim() : null;
}

export function SettingsPage() {
  const toast = useToast();
  const navigate = useNavigate();
  const slug = useStationSlug();
  const { now, stationInfo, reload: reloadLive } = useLive();
  const auth = useAuth();
  const mounted = useRef(true);
  const configRef = useRef<StationConfig | null>(null);
  const aboutBaseRef = useRef<AboutDraft | null>(null);

  const [config, setConfig] = useState<StationConfig | null>(null);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [aboutDraft, setAboutDraft] = useState<AboutDraft | null>(null);
  const [broadcastDraft, setBroadcastDraft] = useState<BroadcastDraft | null>(null);
  const [scheduleDraft, setScheduleDraft] = useState<ScheduleDraft | null>(null);
  const [aboutState, setAboutState] = useState<CardState>(IDLE_CARD);
  const [broadcastState, setBroadcastState] = useState<CardState>(IDLE_CARD);
  const [scheduleState, setScheduleState] = useState<CardState>(IDLE_CARD);
  const [logoBusy, setLogoBusy] = useState(false);
  const [logoError, setLogoError] = useState<string | null>(null);
  const [bitrateConfirm, setBitrateConfirm] = useState(false);
  const [bitrateActionBusy, setBitrateActionBusy] = useState<'save' | 'save-restart' | null>(null);
  const [applyBusy, setApplyBusy] = useState<'about' | 'broadcast' | 'schedule' | null>(null);
  const [deleteOpen, setDeleteOpen] = useState(false);
  const [refreshTick, setRefreshTick] = useState(0);

  const logoTicket = useRef(0);
  const logoBusyRef = useRef(false);
  const loadSeq = useRef(0);

  const storage = useResource(() => api.admin.storage(), [slug, refreshTick], { pollMs: 60000 });
  const storageDisk = useResource(() => api.admin.storageDisk(), [slug, refreshTick], { pollMs: 60000 });
  const platformDisk = useResource(
    () => (auth.isOwner ? api.platform.disk.get() : Promise.resolve(null)),
    [slug, refreshTick, auth.isOwner],
    { pollMs: 60000 },
  );
  const services = useResource(() => api.admin.services(), [slug, refreshTick], { pollMs: 30000 });
  const playlists = useResource(() => api.admin.playlists.list(), [slug, refreshTick]);
  const oldSettings = useResource(() => api.admin.settings.get(), [slug, refreshTick]);
  const [defaultPlaylistId, setDefaultPlaylistId] = useState<string>('');
  const [defaultPlaylistTouched, setDefaultPlaylistTouched] = useState(false);

  useEffect(() => {
    if (oldSettings.data && !defaultPlaylistTouched) {
      setDefaultPlaylistId(oldSettings.data.defaultPlaylistId);
    }
  }, [oldSettings.data, defaultPlaylistTouched]);

  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
      logoTicket.current += 1;
      loadSeq.current += 1;
    };
  }, []);

  const applyServerConfig = useCallback((next: StationConfig) => {
    const old = configRef.current;
    configRef.current = next;
    setConfig(next);
    setAboutDraft((previous) => {
      const nextAbout = aboutFromConfig(next);
      if (!previous || !old) {
        aboutBaseRef.current = nextAbout;
        return nextAbout;
      }
      if (aboutEquals(previous, aboutFromConfig(old))) {
        aboutBaseRef.current = nextAbout;
        return nextAbout;
      }
      return previous;
    });
    setBroadcastDraft((previous) => {
      if (!previous) return broadcastFromConfig(next);
      if (!old) return broadcastFromConfig(next);
      return broadcastEquals(previous, broadcastFromConfig(old))
        ? broadcastFromConfig(next)
        : previous;
    });
    setScheduleDraft((previous) => {
      if (!previous) return scheduleFromConfig(next);
      if (!old) return scheduleFromConfig(next);
      return scheduleEquals(previous, scheduleFromConfig(old))
        ? scheduleFromConfig(next)
        : previous;
    });
  }, []);

  const loadConfig = useCallback(
    async (silent = false) => {
      const seq = ++loadSeq.current;
      if (!silent) setLoading(true);
      try {
        const next = await api.stations.config(slug);
        if (!mounted.current || seq !== loadSeq.current) return;
        // Более старый ответ (например, фоновый GET, начатый до сохранения)
        // не должен откатывать уже применённую более новую ревизию конфигурации.
        if (configRef.current && next.revision < configRef.current.revision) return;
        applyServerConfig(next);
        setLoadError(null);
      } catch (caught) {
        if (!mounted.current || seq !== loadSeq.current) return;
        if (!silent) setLoadError(errorMessage(caught));
      } finally {
        if (mounted.current && seq === loadSeq.current) setLoading(false);
      }
    },
    [slug, applyServerConfig],
  );

  useEffect(() => {
    configRef.current = null;
    setConfig(null);
    aboutBaseRef.current = null;
    setAboutDraft(null);
    setBroadcastDraft(null);
    setScheduleDraft(null);
    setAboutState(IDLE_CARD);
    setBroadcastState(IDLE_CARD);
    setScheduleState(IDLE_CARD);
    setApplyBusy(null);
    setBitrateActionBusy(null);
    void loadConfig();
  }, [slug, loadConfig]);

  useDataChanged(() => {
    void loadConfig(true);
    void storage.reload(true);
    void storageDisk.reload(true);
    void platformDisk.reload(true);
    void services.reload(true);
    void playlists.reload(true);
    void oldSettings.reload(true);
  });

  // Лёгкий фоновый опрос статуса станции (ANU, эффективные значения): не
  // сбрасывает черновики и фокус, но обновляет внешние изменения.
  useEffect(() => {
    const timer = window.setInterval(() => {
      if (document.visibilityState === 'visible') void loadConfig(true);
    }, 10_000);
    return () => window.clearInterval(timer);
  }, [loadConfig]);

  const aboutDirty = Boolean(config && aboutDraft && !aboutEquals(aboutDraft, aboutFromConfig(config)));
  const playlistDirty = Boolean(
    oldSettings.data && defaultPlaylistId !== oldSettings.data.defaultPlaylistId,
  );
  const broadcastOnlyDirty = Boolean(
    config && broadcastDraft && !broadcastEquals(broadcastDraft, broadcastFromConfig(config)),
  );
  const broadcastDirty = broadcastOnlyDirty || playlistDirty;
  const scheduleDirty = Boolean(
    config && scheduleDraft && !scheduleEquals(scheduleDraft, scheduleFromConfig(config)),
  );
  useUnsavedChanges(aboutDirty || broadcastDirty || scheduleDirty);

  const handleConflict = async (card: 'about' | 'broadcast' | 'schedule', message: string) => {
    const setter =
      card === 'about' ? setAboutState : card === 'broadcast' ? setBroadcastState : setScheduleState;
    setter({ state: 'conflict', error: message });
    // Подтягиваем актуальную revision, не трогая черновик пользователя.
    await loadConfig(true);
  };

  const runConfigSave = async (
    card: 'about' | 'broadcast' | 'schedule',
    patch: Record<string, unknown>,
    onSaved: (next: StationConfig) => void,
    options: { deferRuntimeNotice?: boolean } = {},
  ): Promise<boolean> => {
    const setter =
      card === 'about' ? setAboutState : card === 'broadcast' ? setBroadcastState : setScheduleState;
    if (!configRef.current) return false;
    const revision = configRef.current.revision;
    setter({ state: 'saving', error: null });
    try {
      const next = await api.stations.updateConfig(slug, { ...patch, revision });
      if (!mounted.current) return false;
      loadSeq.current += 1;
      applyServerConfig(next);
      onSaved(next);
      const runtimeApply = next.runtimeApply;
      const bitrateChanged = 'bitrate' in patch;
      notifyDataChanged();
      reloadLive();
      if (runtimeApply && (!runtimeApply.applied || runtimeApply.error)) {
        setter({
          state: 'warning',
          error: 'Сохранено в платформе, но не применено на станции',
          runtimeApply,
          bitrateChanged,
        });
        if (!options.deferRuntimeNotice) {
          toast.notify(
            'error',
            'Настройки сохранены в платформе, но станция их не получила. Повторите применение.',
          );
        }
        return true;
      }
      if (runtimeApply?.applied && runtimeApply.restartRequired === true) {
        setter({
          state: 'warning',
          error: 'Сохранено, требуется перезапуск движка',
          runtimeApply,
          bitrateChanged,
        });
        if (!options.deferRuntimeNotice) {
          toast.notify(
            'info',
            bitrateChanged
              ? 'Битрейт сохранён; перезапустите эфир станции для применения'
              : 'Настройки сохранены; перезапустите эфир станции для применения',
          );
        }
        return true;
      }
      setter({ state: 'saved', error: null, runtimeApply, bitrateChanged });
      toast.notify('success', 'Изменения сохранены');
      return true;
    } catch (caught) {
      if (!mounted.current) return false;
      if (caught instanceof ApiError && caught.status === 409) {
        await handleConflict(card, errorMessage(caught));
      } else if (caught instanceof ApiError && caught.status === 403) {
        setter({ state: 'error', error: 'Доступ к станции отозван' });
      } else {
        setter({ state: 'error', error: errorMessage(caught) });
      }
      return false;
    }
  };

  const saveAbout = async () => {
    if (!config || !aboutDraft) return;
    const name = aboutDraft.name.trim();
    if (!name) {
      setAboutState({ state: 'error', error: 'Название станции не может быть пустым' });
      return;
    }
    const slugError = validateSlug(aboutDraft.slug);
    if (slugError) {
      setAboutState({ state: 'error', error: slugError });
      return;
    }
    const nextAbout: AboutDraft = {
      name,
      slug: aboutDraft.slug.trim(),
      description: aboutDraft.description.trim(),
      genre: aboutDraft.genre.trim(),
      streamName: aboutDraft.streamName.trim(),
      visible: aboutDraft.visible,
      icon: aboutDraft.icon,
      color: aboutDraft.color,
    };
    const base = aboutBaseRef.current ?? aboutFromConfig(config);
    const patch: Record<string, unknown> = {};
    if (nextAbout.name !== base.name) patch.name = nextAbout.name;
    if (nextAbout.slug !== base.slug) patch.slug = nextAbout.slug;
    if (nextAbout.description !== base.description) patch.description = nextAbout.description;
    if (nextAbout.genre !== base.genre) patch.genre = nextAbout.genre;
    if (nextAbout.streamName !== base.streamName) patch.stream_name = nextAbout.streamName;
    if (nextAbout.visible !== base.visible) patch.visible = nextAbout.visible;
    // Незнакомый старый значок не перезаписываем и не отправляем без явной смены.
    if (nextAbout.icon !== base.icon || nextAbout.color !== base.color) {
      patch.icon = nextAbout.icon;
      patch.color = nextAbout.color;
    }
    if (Object.keys(patch).length === 0) {
      const actual = aboutFromConfig(config);
      aboutBaseRef.current = actual;
      setAboutDraft(actual);
      setAboutState(IDLE_CARD);
      return;
    }
    await runConfigSave(
      'about',
      patch,
      (next) => {
        const savedAbout = aboutFromConfig(next);
        aboutBaseRef.current = savedAbout;
        setAboutDraft(savedAbout);
        if (next.slug && next.slug !== slug) {
          // Адрес станции изменился: переходим на канонический URL и
          // обновляем список доступных станций, чтобы ссылки не устарели.
          void auth.refreshStations();
          try {
            window.sessionStorage.setItem('vd.admin.station', next.slug);
          } catch {
            /* приватный режим */
          }
          navigate(`/admin/stations/${encodeURIComponent(next.slug)}/settings`, {
            replace: true,
          });
        }
      },
    );
  };

  const effectiveDefaultBitrate = config?.defaults?.bitrate ??
    (config && config.overrides.bitrate === null ? config.effective.bitrate : null);
  const effectiveDefaultTransition = config?.defaults?.transition ??
    (config && config.overrides.transition === null ? config.effective.transition : null);
  const effectiveDefaultTimezone = config?.defaults?.timezone ??
    (config && config.overrides.timezone === null ? config.effective.timezone : null);

  const nextEffectiveBitrate = broadcastDraft
    ? broadcastDraft.bitrate ?? effectiveDefaultBitrate ?? config?.effective.bitrate ?? 128
    : config?.effective.bitrate ?? 128;

  const persistBroadcast = async (
    options: { deferRuntimeNotice?: boolean } = {},
  ): Promise<boolean> => {
    if (!broadcastDraft || !config) return false;
    let playlistSaved = false;
    if (playlistDirty && oldSettings.data) {
      setBroadcastState({ state: 'saving', error: null });
      try {
        const savedOld = await api.stations.defaultPlaylistUpdate(
          slug,
          defaultPlaylistId || '',
        );
        if (!mounted.current) return false;
        setDefaultPlaylistId(savedOld.defaultPlaylistId);
        setDefaultPlaylistTouched(false);
        playlistSaved = true;
        void oldSettings.reload(true);
      } catch (caught) {
        if (!mounted.current) return false;
        setBroadcastState({ state: 'error', error: errorMessage(caught) });
        return false;
      }
    }
    if (broadcastOnlyDirty) {
      return runConfigSave(
        'broadcast',
        { bitrate: broadcastDraft.bitrate, transition: broadcastDraft.transition },
        (next) => setBroadcastDraft(broadcastFromConfig(next)),
        options,
      );
    }
    if (playlistSaved) {
      setBroadcastState({ state: 'saved', error: null });
      notifyDataChanged();
      reloadLive();
      if (!options.deferRuntimeNotice) toast.notify('success', 'Изменения сохранены');
      return true;
    }
    return true;
  };

  const saveBroadcast = () => {
    if (!broadcastDraft || !config) return;
    const bitrateChanging = broadcastOnlyDirty && nextEffectiveBitrate !== config.effective.bitrate;
    if (bitrateChanging) {
      setBitrateConfirm(true);
      return;
    }
    void persistBroadcast();
  };

  const saveSchedule = async () => {
    if (!scheduleDraft) return;
    if (scheduleDraft.timezone !== null && !isValidTimeZone(scheduleDraft.timezone)) {
      setScheduleState({ state: 'error', error: 'Неизвестный часовой пояс. Например: Asia/Magadan' });
      return;
    }
    await runConfigSave(
      'schedule',
      { timezone: scheduleDraft.timezone },
      (next) => setScheduleDraft(scheduleFromConfig(next)),
    );
  };

  const loadActual = async (card: 'about' | 'broadcast' | 'schedule') => {
    await loadConfig(true);
    const current = configRef.current;
    if (!current) return;
    if (card === 'about') {
      const actual = aboutFromConfig(current);
      aboutBaseRef.current = actual;
      setAboutDraft(actual);
      setAboutState(IDLE_CARD);
      setLogoError(null);
    } else if (card === 'broadcast') {
      setBroadcastDraft(broadcastFromConfig(current));
      setBroadcastState(IDLE_CARD);
    } else {
      setScheduleDraft(scheduleFromConfig(current));
      setScheduleState(IDLE_CARD);
    }
  };

  const shuffleLogo = () => {
    if (logoBusyRef.current) return;
    logoBusyRef.current = true;
    const ticket = ++logoTicket.current;
    setLogoBusy(true);
    setLogoError(null);
    void api.stations
      .logoRandom(slug)
      .then((choice) => {
        if (!mounted.current || ticket !== logoTicket.current) return;
        setAboutDraft((previous) =>
          previous ? { ...previous, icon: choice.icon, color: choice.color } : previous,
        );
      })
      .catch((caught) => {
        if (!mounted.current || ticket !== logoTicket.current) return;
        setLogoError(errorMessage(caught));
      })
      .finally(() => {
        if (ticket === logoTicket.current) {
          logoBusyRef.current = false;
          if (mounted.current) setLogoBusy(false);
        }
      });
  };

  const checkStationAnu = async (apiKey: string) => {
    const result = await api.stations.anuCheck(slug, apiKey);
    return result;
  };

  // ANU сохраняется отдельным действием, не смешиваясь с черновиком «О станции».
  const saveAnuConfig = async (
    patch: { anu_mode: 'own' | 'inherit'; anu_key?: string },
  ): Promise<RuntimeApplyResult | null> => {
    if (!configRef.current) return null;
    const revision = configRef.current.revision;
    try {
      const next = await api.stations.updateConfig(slug, { ...patch, revision });
      if (!mounted.current) return null;
      loadSeq.current += 1;
      applyServerConfig(next);
      notifyDataChanged();
      reloadLive();
      return next.runtimeApply;
    } catch (caught) {
      if (caught instanceof ApiError && caught.status === 409) {
        await loadConfig(true);
        throw new Error('Настройки станции изменились. Данные обновлены — повторите сохранение ключа.');
      }
      throw caught;
    }
  };

  const saveOwnAnuReal = async (apiKey: string) => {
    return saveAnuConfig({ anu_mode: 'own', anu_key: apiKey });
  };

  const useSharedAnu = async () => {
    return saveAnuConfig({ anu_mode: 'inherit' });
  };

  const refreshAll = () => {
    void loadConfig(true);
    void storage.reload();
    void storageDisk.reload();
    void platformDisk.reload();
    void services.reload();
    void playlists.reload();
    void oldSettings.reload();
    setRefreshTick((value) => value + 1);
  };

  const runStationApply = async (): Promise<RuntimeApplyResult | null> => {
    const result = await api.stations.applyConfig(slug);
    if (!mounted.current) return null;
    await loadConfig(true);
    if (!mounted.current) return null;
    reloadLive();
    notifyDataChanged();
    const runtime = result.runtimeApply;
    const failed =
      !result.ok ||
      !runtime ||
      !runtime.applied ||
      runtime.restartRequired === true ||
      Boolean(runtime.error);
    if (failed) {
      return {
        applied: false,
        restartRequired: runtime?.restartRequired ?? null,
        error: runtime?.error ?? 'apply_failed',
        errorId: result.errorId ?? runtime?.errorId ?? null,
        statusCode: runtime?.statusCode ?? null,
        path: runtime?.path ?? null,
        raw: runtime?.raw ?? {},
      };
    }
    return {
      ...runtime,
      applied: true,
      restartRequired: false,
      error: null,
      errorId: runtime?.errorId ?? result.errorId ?? null,
    };
  };

  const retryCardApply = async (
    card: 'about' | 'broadcast' | 'schedule',
    successMessage?: string,
  ): Promise<void> => {
    if (applyBusy) return;
    const setter =
      card === 'about'
        ? setAboutState
        : card === 'broadcast'
          ? setBroadcastState
          : setScheduleState;
    setApplyBusy(card);
    try {
      const runtime = await runStationApply();
      if (!mounted.current || !runtime) return;
      if (runtime.applied && runtime.restartRequired !== true && !runtime.error) {
        setter({
          state: 'saved',
          error: null,
          runtimeApply: runtime,
          bitrateChanged: false,
        });
        toast.notify('success', successMessage ?? 'Настройки применены на станции');
      } else {
        setter((previous) => ({
          ...previous,
          state: 'warning',
          error: 'Сохранено в платформе, но не применено на станции',
          runtimeApply: runtime,
          bitrateChanged: previous.bitrateChanged,
        }));
        const detail = `${applyErrorText(runtime.error)}${
          runtime.errorId ? ` (ID: ${runtime.errorId})` : ''
        }`;
        toast.notify('error', `Не удалось применить настройки: ${detail}`);
      }
    } catch (caught) {
      if (!mounted.current) return;
      const message = caught instanceof ApiError ? caught.message : errorMessage(caught);
      const runtime: RuntimeApplyResult = {
        applied: false,
        restartRequired: null,
        error: message || 'apply_failed',
        errorId: caught instanceof ApiError ? caught.diagnosticId : null,
        statusCode: caught instanceof ApiError ? caught.status : null,
        path: null,
        raw: {},
      };
      setter((previous) => ({
        ...previous,
        state: 'warning',
        error: 'Сохранено в платформе, но не применено на станции',
        runtimeApply: runtime,
        bitrateChanged: previous.bitrateChanged,
      }));
      toast.notify('error', `Не удалось применить настройки: ${errorMessage(caught)}`);
    } finally {
      if (mounted.current) setApplyBusy(null);
    }
  };

  const retryAnyStationApply = async (): Promise<RuntimeApplyResult | null> => {
    try {
      const runtime = await runStationApply();
      if (!mounted.current || !runtime) return null;
      if (runtime.applied && runtime.restartRequired !== true && !runtime.error) {
        toast.notify('success', 'Настройки применены на станции');
      } else {
        toast.notify(
          'error',
          `Не удалось применить настройки: ${applyErrorText(runtime.error)}${
            runtime.errorId ? ` (ID: ${runtime.errorId})` : ''
          }`,
        );
      }
      return runtime;
    } catch (caught) {
      if (!mounted.current) return null;
      const runtime: RuntimeApplyResult = {
        applied: false,
        restartRequired: null,
        error: caught instanceof ApiError ? caught.message : errorMessage(caught),
        errorId: caught instanceof ApiError ? caught.diagnosticId : null,
        statusCode: caught instanceof ApiError ? caught.status : null,
        path: null,
        raw: {},
      };
      toast.notify('error', `Не удалось применить настройки: ${errorMessage(caught)}`);
      return runtime;
    }
  };

  const confirmBitrate = async (restartAfterSave: boolean) => {
    if (bitrateActionBusy) return;
    setBitrateActionBusy(restartAfterSave ? 'save-restart' : 'save');
    try {
      const saved = await persistBroadcast({
        deferRuntimeNotice: restartAfterSave,
      });
      if (saved && restartAfterSave) {
        await retryCardApply('broadcast', 'Битрейт применён на станции');
      }
    } finally {
      if (mounted.current) {
        setBitrateActionBusy(null);
        setBitrateConfirm(false);
      }
    }
  };

  const stationServices = useMemo(
    () =>
      (services.data ?? []).filter(
        (service) =>
          service.id !== 'icecast' && !(service.unit ?? '').toLowerCase().includes('icecast'),
      ),
    [services.data],
  );

  if (loading && !config) {
    return (
      <SettingsLayout activeTab="station" stationSlug={slug} subtitle="Параметры радиостанции">
        <LoadingState label="Загружаем настройки…" rows={4} />
      </SettingsLayout>
    );
  }

  if (loadError && !config) {
    return (
      <SettingsLayout activeTab="station" stationSlug={slug} subtitle="Параметры радиостанции">
        <ErrorState message={loadError} onRetry={() => void loadConfig()} />
      </SettingsLayout>
    );
  }

  if (!config || !aboutDraft || !broadcastDraft || !scheduleDraft) return null;

  const stationName = aboutDraft.name || config.name || stationInfo?.name || slug;
  const baseUrl = window.location.origin;
  const slugPreview = `${baseUrl}/${aboutDraft.slug.trim() || '…'}/`;
  const slugChanged = aboutDraft.slug.trim() !== config.slug;
  const oldSlugUrl = `${baseUrl}/${config.slug}/`;
  const nextSlugUrl = `${baseUrl}/${aboutDraft.slug.trim()}/`;
  const slugValidation = validateSlug(aboutDraft.slug);
  const stationStatus = now?.station.status ?? null;
  const stationReason = now?.station.reason ?? null;
  const stationStopped = now?.station.desired === 'stopped' || stationStatus === 'off';
  const stationApplyStopped = (now?.station.desired ?? 'stopped') === 'stopped';
  const stationMaintenance = Boolean(now?.station.maintenance);
  const raw = config.raw ?? {};
  const engineLastError =
    rawText(raw.engine_last_error) ?? (oldSettings.data?.engineLastError || null);
  const engineLastErrorId =
    rawText(raw.engine_last_error_id) ??
    rawText(raw.last_error_id) ??
    (oldSettings.data?.engineLastErrorId || null);
  const engineLastErrorCorrelationId =
    rawText(raw.engine_last_error_correlation_id) ??
    rawText(raw.last_error_correlation_id) ??
    (oldSettings.data?.engineLastErrorCorrelationId || null);
  const engineDiagnosticIds = compactDiagnosticIds(
    engineLastErrorId,
    engineLastErrorCorrelationId,
  );

  return (
    <SettingsLayout
      activeTab="station"
      stationSlug={slug}
      subtitle={`Станция: ${stationName}`}
      actions={
        <Button variant="ghost" size="sm" icon={RefreshCw} onClick={refreshAll}>
          Обновить
        </Button>
      }
    >
      <div className="settings-grid">
        <Panel className="settings-panel settings-panel--about">
          <div className="panel-head">
            <div>
              <h2 className="panel-title">
                <Radio size={16} aria-hidden="true" /> О станции
              </h2>
              <p className="panel-subtitle">Название, адрес, описание и оформление</p>
            </div>
          </div>
          <div className="form-grid">
            <div className="station-logo-picker">
              <StationLogo icon={aboutDraft.icon} color={aboutDraft.color} size={60} />
              <div className="station-logo-picker__text">
                <span className="station-logo-picker__label">Значок станции</span>
                <div className="station-logo-picker__actions">
                  <Button
                    variant="secondary"
                    size="sm"
                    icon={RefreshCw}
                    loading={logoBusy}
                    disabled={logoBusy || aboutState.state === 'saving'}
                    onClick={shuffleLogo}
                  >
                    Другой значок
                  </Button>
                  {logoError && (
                    <span className="station-logo-picker__error" role="alert">
                      {logoError}
                    </span>
                  )}
                </div>
              </div>
            </div>

            <TextField
              label="Название станции"
              value={aboutDraft.name}
              onChange={(event) =>
                setAboutDraft({ ...aboutDraft, name: event.target.value })
              }
              disabled={aboutState.state === 'saving'}
            />
            <div className="slug-field">
              <TextField
                label="Адрес станции"
                value={aboutDraft.slug}
                onChange={(event) =>
                  setAboutDraft({
                    ...aboutDraft,
                    slug: event.target.value.toLowerCase().trim(),
                  })
                }
                spellCheck={false}
                autoCapitalize="none"
                disabled={aboutState.state === 'saving'}
                error={slugValidation}
              />
              <div className="slug-preview" aria-label="Предпросмотр адреса станции">
                <span className="slug-preview__url" title={slugPreview}>
                  <span className="slug-preview__origin">{baseUrl}/</span>
                  <strong>{aboutDraft.slug.trim() || '…'}</strong>
                  <span>/</span>
                </span>
                <CopyButton value={slugPreview} label="Копировать адрес" showLabel={false} />
              </div>
            </div>
            {slugChanged && !slugValidation && (
              <div className="banner banner--warning" role="status">
                <AlertTriangle size={16} aria-hidden="true" />
                <div>
                  <strong>Старые ссылки перестанут работать</strong>
                  <p>
                    После сохранения <code>{oldSlugUrl}</code> перестанет открывать станцию и не
                    будет перенаправлять на неё. Новый адрес: <code>{nextSlugUrl}</code>.
                  </p>
                </div>
              </div>
            )}
            <TextAreaField
              label="Описание"
              rows={2}
              value={aboutDraft.description}
              onChange={(event) =>
                setAboutDraft({ ...aboutDraft, description: event.target.value })
              }
              disabled={aboutState.state === 'saving'}
            />
            <TextField
              label="Жанр"
              value={aboutDraft.genre}
              onChange={(event) =>
                setAboutDraft({ ...aboutDraft, genre: event.target.value })
              }
              disabled={aboutState.state === 'saving'}
            />
            <details className="station-extra">
              <summary>Дополнительно</summary>
              <TextField
                label="Название в потоке"
                value={aboutDraft.streamName}
                onChange={(event) =>
                  setAboutDraft({ ...aboutDraft, streamName: event.target.value })
                }
                placeholder={`По умолчанию: ${aboutDraft.name || config.name}`}
                hint="Используется в метаданных ICY вместо названия станции, если задано"
                disabled={aboutState.state === 'saving'}
              />
            </details>
            <div className="settings-inline">
              <Switch
                checked={aboutDraft.visible}
                onChange={(checked) => setAboutDraft({ ...aboutDraft, visible: checked })}
                label="Показывать в списке радио"
                description="Скрывает из списка, прямая ссылка остаётся доступной"
                disabled={aboutState.state === 'saving'}
              />
            </div>
            <div className="settings-actions">
              <Button
                variant="primary"
                icon={Save}
                onClick={() => void saveAbout()}
                loading={aboutState.state === 'saving'}
                disabled={!aboutDirty || Boolean(slugValidation)}
              >
                Сохранить
              </Button>
              {aboutDirty && (
                <Button
                  variant="ghost"
                  onClick={() => {
                    if (aboutState.state === 'saving') return;
                    logoTicket.current += 1;
                    logoBusyRef.current = false;
                    setLogoBusy(false);
                    setLogoError(null);
                    const actual = aboutFromConfig(config);
                    aboutBaseRef.current = actual;
                    setAboutDraft(actual);
                    setAboutState(IDLE_CARD);
                  }}
                  disabled={aboutState.state === 'saving'}
                >
                  Отмена
                </Button>
              )}
              <SaveState
                card={aboutState}
                dirty={aboutDirty}
                conflict={aboutState.state === 'conflict'}
                onRetry={() => void saveAbout()}
                onLoadActual={() => void loadActual('about')}
              />
            </div>
            {aboutState.runtimeApply && (
              <ApplyOutcomeNotice
                runtimeApply={aboutState.runtimeApply}
                isOwner={auth.isOwner}
                bitrateChanged={aboutState.bitrateChanged}
                stationStopped={stationApplyStopped}
                onRetry={() => void retryCardApply('about')}
                retryLabel="Повторить применение"
                retrying={applyBusy === 'about'}
              />
            )}
          </div>
        </Panel>

        <Panel className="settings-panel settings-panel--broadcast">
          <div className="panel-head">
            <div>
              <h2 className="panel-title">
                <Settings2 size={16} aria-hidden="true" /> Вещание
              </h2>
              <p className="panel-subtitle">Битрейт и переход по умолчанию</p>
            </div>
            {now?.station.bitrate &&
            (config.overrides.bitrate !== null ||
              now.station.bitrate !== config.effective.bitrate) ? (
              <span className="settings-actual-bitrate">
                Фактический битрейт: {now.station.bitrate} кбит/с
              </span>
            ) : null}
          </div>
          <div className="form-grid">
            <SelectField
              label="Битрейт"
              value={
                broadcastDraft.bitrate === null ? DEFAULT_SENTINEL : String(broadcastDraft.bitrate)
              }
              onChange={(event) =>
                setBroadcastDraft({
                  ...broadcastDraft,
                  bitrate:
                    event.target.value === DEFAULT_SENTINEL ? null : Number(event.target.value),
                })
              }
              disabled={broadcastState.state === 'saving'}
              hint={
                broadcastOnlyDirty &&
                broadcastDraft.bitrate !== broadcastFromConfig(config).bitrate
                  ? 'Изменение применится после короткого перезапуска движка этой станции'
                  : undefined
              }
            >
              <option value={DEFAULT_SENTINEL}>
                {effectiveDefaultBitrate !== null
                  ? `По умолчанию — ${effectiveDefaultBitrate} кбит/с`
                  : 'По умолчанию (настройка платформы)'}
              </option>
              {BITRATES.map((bitrate) => (
                <option key={bitrate} value={bitrate}>
                  {bitrate} кбит/с
                </option>
              ))}
              {broadcastDraft.bitrate !== null && !BITRATES.includes(broadcastDraft.bitrate) && (
                <option value={broadcastDraft.bitrate}>
                  {broadcastDraft.bitrate} кбит/с (текущий)
                </option>
              )}
            </SelectField>
            <SelectField
              label="Плейлист по умолчанию"
              className="settings-source-select"
              value={defaultPlaylistId}
              onChange={(event) => {
                setDefaultPlaylistId(event.target.value);
                setDefaultPlaylistTouched(true);
                setBroadcastState((previous) =>
                  previous.state === 'saved' || previous.state === 'error'
                    ? IDLE_CARD
                    : previous,
                );
              }}
              disabled={broadcastState.state === 'saving' || !oldSettings.data}
              hint="Если ротация и расписание не задают источник"
            >
              <option value="">Вся медиатека (автоматически)</option>
              {defaultPlaylistId &&
                playlists.data &&
                !playlists.data.some((playlist) => playlist.id === defaultPlaylistId) && (
                  <option value={defaultPlaylistId}>Плейлист недоступен</option>
                )}
              {(playlists.data ?? [])
                .filter((playlist) => !playlist.system)
                .map((playlist) => (
                  <option key={playlist.id} value={playlist.id}>
                    {playlist.name}
                  </option>
                ))}
            </SelectField>
            <SelectField
              label="Переход по умолчанию"
              value={
                broadcastDraft.transition === null
                  ? DEFAULT_SENTINEL
                  : broadcastDraft.transition
              }
              onChange={(event) =>
                setBroadcastDraft({
                  ...broadcastDraft,
                  transition:
                    event.target.value === DEFAULT_SENTINEL ? null : event.target.value,
                })
              }
              disabled={broadcastState.state === 'saving'}
            >
              <option value={DEFAULT_SENTINEL}>
                {effectiveDefaultTransition
                  ? `По умолчанию — ${transitionLabel(effectiveDefaultTransition)}`
                  : 'По умолчанию (настройка платформы)'}
              </option>
              <option value="after_track">После трека</option>
              <option value="immediate">Немедленно</option>
              {broadcastDraft.transition !== null &&
                !TRANSITIONS.includes(broadcastDraft.transition) && (
                  <option value={broadcastDraft.transition}>
                    {transitionLabel(broadcastDraft.transition)}
                  </option>
                )}
            </SelectField>
            <div className="settings-actions">
              <Button
                variant="primary"
                icon={Save}
                onClick={saveBroadcast}
                loading={broadcastState.state === 'saving'}
                disabled={!broadcastDirty}
              >
                Сохранить вещание
              </Button>
              {broadcastDirty && (
                <Button
                  variant="ghost"
                  onClick={() => {
                    setBroadcastDraft(broadcastFromConfig(config));
                    if (oldSettings.data) setDefaultPlaylistId(oldSettings.data.defaultPlaylistId);
                    setDefaultPlaylistTouched(false);
                    setBroadcastState(IDLE_CARD);
                  }}
                  disabled={broadcastState.state === 'saving'}
                >
                  Отмена
                </Button>
              )}
              <SaveState
                card={broadcastState}
                dirty={broadcastDirty}
                conflict={broadcastState.state === 'conflict'}
                onRetry={() => void persistBroadcast()}
                onLoadActual={() => void loadActual('broadcast')}
              />
            </div>
            {broadcastState.runtimeApply && (
              <ApplyOutcomeNotice
                runtimeApply={broadcastState.runtimeApply}
                isOwner={auth.isOwner}
                bitrateChanged={broadcastState.bitrateChanged}
                stationStopped={stationApplyStopped}
                onRetry={() =>
                  void retryCardApply(
                    'broadcast',
                    broadcastState.bitrateChanged ? 'Битрейт применён на станции' : undefined,
                  )
                }
                retryLabel={
                  broadcastState.runtimeApply.applied &&
                  broadcastState.runtimeApply.restartRequired === true
                    ? broadcastState.bitrateChanged
                      ? stationApplyStopped
                        ? 'Применить настройки'
                        : 'Перезапустить эфир для применения битрейта'
                      : stationApplyStopped
                        ? 'Применить настройки'
                        : 'Перезапустить эфир для применения'
                    : 'Повторить применение'
                }
                retrying={applyBusy === 'broadcast'}
              />
            )}
          </div>
        </Panel>

        <Panel className="settings-panel settings-panel--schedule">
          <div className="panel-head">
            <div>
              <h2 className="panel-title">
                <Settings2 size={16} aria-hidden="true" /> Расписание
              </h2>
              <p className="panel-subtitle">Часовой пояс расписания станции</p>
            </div>
          </div>
          <div className="form-grid">
            <TimezoneSelect
              label="Часовой пояс"
              value={scheduleDraft.timezone}
              onChange={(value) => setScheduleDraft({ ...scheduleDraft, timezone: value })}
              defaultLabel={
                effectiveDefaultTimezone ??
                (config.overrides.timezone === null ? config.effective.timezone : null)
              }
              disabled={scheduleState.state === 'saving'}
              error={
                scheduleDraft.timezone !== null && !isValidTimeZone(scheduleDraft.timezone)
                  ? 'Неизвестный часовой пояс'
                  : null
              }
              hint="История в публичном плеере всегда показывается во времени браузера слушателя"
            />
            <div className="settings-actions">
              <Button
                variant="primary"
                icon={Save}
                onClick={() => void saveSchedule()}
                loading={scheduleState.state === 'saving'}
                disabled={!scheduleDirty}
              >
                Сохранить расписание
              </Button>
              {scheduleDirty && (
                <Button
                  variant="ghost"
                  onClick={() => {
                    setScheduleDraft(scheduleFromConfig(config));
                    setScheduleState(IDLE_CARD);
                  }}
                  disabled={scheduleState.state === 'saving'}
                >
                  Отмена
                </Button>
              )}
              <SaveState
                card={scheduleState}
                dirty={scheduleDirty}
                conflict={scheduleState.state === 'conflict'}
                onRetry={() => void saveSchedule()}
                onLoadActual={() => void loadActual('schedule')}
              />
            </div>
            {scheduleState.runtimeApply && (
              <ApplyOutcomeNotice
                runtimeApply={scheduleState.runtimeApply}
                isOwner={auth.isOwner}
                bitrateChanged={scheduleState.bitrateChanged}
                stationStopped={stationApplyStopped}
                onRetry={() => void retryCardApply('schedule')}
                retryLabel="Повторить применение"
                retrying={applyBusy === 'schedule'}
              />
            )}
          </div>
        </Panel>

        <QuantumSettingsCard
          key={slug}
          anu={config.anu}
          stationName={stationName}
          onCheckKey={checkStationAnu}
          onSaveOwn={saveOwnAnuReal}
          onUseShared={useSharedAnu}
          onRefresh={() => void loadConfig(true)}
          onRetryApply={retryAnyStationApply}
          stationStopped={stationApplyStopped}
          disabled={false}
        />

        <Panel className="settings-panel">
          <div className="panel-head">
            <div>
              <h2 className="panel-title">
                <HardDrive size={16} aria-hidden="true" /> Хранилище
              </h2>
              <p className="panel-subtitle">Медиатека этой станции</p>
            </div>
            <IconButton
              icon={RefreshCw}
              label="Обновить хранилище"
              size="sm"
              onClick={() => void storage.reload()}
            />
          </div>
          {storage.loading && !storage.data ? (
            <LoadingState label="Считаем хранилище…" rows={2} />
          ) : storage.error && !storage.data ? (
            <ErrorState message={storage.error} onRetry={() => void storage.reload()} />
          ) : storage.data ? (
            <div className="storage">
              <div className="storage__stats">
                <div className="storage__stat">
                  <span className="storage__label">Треков</span>
                  <span className="storage__value">{formatCount(storage.data.tracks)}</span>
                </div>
                <div className="storage__stat">
                  <span className="storage__label">Музыка</span>
                  <span className="storage__value">{formatBytes(storage.data.bytes)}</span>
                </div>
                <div className="storage__stat">
                  <span className="storage__label">Обложки</span>
                  <span className="storage__value">{formatBytes(storage.data.coverBytes)}</span>
                </div>
                <div className="storage__stat">
                  <span className="storage__label">База данных</span>
                  <span className="storage__value">{formatBytes(storage.data.dbBytes)}</span>
                </div>
              </div>
              {(() => {
                const reserve =
                  storageDisk.data?.systemReserveBytes ??
                  platformDisk.data?.minReserveBytes ??
                  platformDisk.data?.systemReserveBytes ??
                  null;
                if (reserve === null || reserve <= 0) return null;
                if (storage.data.freeBytes >= reserve) return null;
                return (
                  <div className="banner banner--warning" role="status">
                    <AlertTriangle size={16} aria-hidden="true" />
                    <div>
                      <strong>Мало свободного места</strong>
                      <p>
                        Свободно {formatBytes(storage.data.freeBytes)} — меньше системного резерва{' '}
                        {formatBytes(reserve)}. Загрузка новых файлов может быть отклонена сервером.
                      </p>
                    </div>
                  </div>
                );
              })()}
              {storage.data.limitGb > 0 && (
                <p className="panel-note">
                  Лимит медиатеки станции: {storage.data.limitGb} ГБ
                </p>
              )}
            </div>
          ) : null}
        </Panel>

        <Panel className="settings-panel">
          <div className="panel-head">
            <div>
              <h2 className="panel-title">
                <Server size={16} aria-hidden="true" /> Службы станции
              </h2>
              <p className="panel-subtitle">Backend и движок только этой станции</p>
            </div>
            <IconButton
              icon={RefreshCw}
              label="Обновить службы станции"
              size="sm"
              onClick={() => void services.reload()}
            />
          </div>
          {services.loading && !services.data ? (
            <LoadingState label="Проверяем службы…" rows={3} />
          ) : services.error && !services.data ? (
            <ErrorState message={services.error} onRetry={() => void services.reload()} />
          ) : stationServices.length > 0 ? (
            <ul className="service-list">
              {stationServices.map((service) => {
                const view = describeService(service, {
                  stationStatus,
                  stationReason,
                  stationStopped,
                  stationLastError: engineLastError,
                  stationLastErrorId: engineLastErrorId,
                  stationLastErrorCorrelationId: engineLastErrorCorrelationId,
                });
                const showTime =
                  Boolean(service.lastStart) ||
                  (view.state !== 'failed' && !view.errorText && !view.idsText);
                const timeText = service.lastStart
                  ? `Последний запуск: ${formatDateTime(service.lastStart)}`
                  : 'Запуск ещё не зафиксирован';
                return (
                  <li key={service.id} className="service-row">
                    <span
                      className={`dot ${serviceStateTone[view.state] ?? 'dot--idle'}`}
                      aria-hidden="true"
                    />
                    <span className="service-row__name">{service.label}</span>
                    <span className="service-row__state">
                      {view.state === 'active' ? (
                        <CheckCircle2 size={14} aria-hidden="true" />
                      ) : view.state === 'failed' ? (
                        <XCircle size={14} aria-hidden="true" />
                      ) : view.state === 'starting' ? (
                        <Spinner size={12} />
                      ) : null}
                      {view.stateLabel}
                    </span>
                    {showTime && <span className="service-row__time">{timeText}</span>}
                    {(view.errorText || view.idsText) && (
                      <span className="service-row__error">
                        {view.errorText && <span>{view.errorText}</span>}
                        {view.idsText && (
                          <span className="service-row__error-id">ID ошибки: {view.idsText}</span>
                        )}
                      </span>
                    )}
                  </li>
                );
              })}
            </ul>
          ) : (
            <EmptyState
              compact
              title="Нет данных о службах станции"
              description="Сервер не вернул список служб станции."
            />
          )}
          {(engineLastError || engineDiagnosticIds) && (
            <div className="service-engine">
              {engineLastError && (
                <span className="service-engine__error">
                  <AlertTriangle size={14} aria-hidden="true" /> {engineLastError}
                </span>
              )}
              {engineDiagnosticIds && (
                <span className="service-engine__error-id">
                  ID ошибки: {engineDiagnosticIds}
                </span>
              )}
            </div>
          )}
        </Panel>

        {auth.isOwner && (
          <Panel className="settings-panel settings-panel--danger">
            <div className="panel-head">
              <div>
                <h2 className="panel-title">
                  <Trash2 size={16} aria-hidden="true" /> Опасные действия
                </h2>
                <p className="panel-subtitle">Удаление станции без возможности восстановления</p>
              </div>
            </div>
            <div className="danger-zone">
              <p className="panel-note">
                Будут остановлены службы этой станции и удалены её медиатека, плейлисты, история и
                настройки. Другие станции продолжат работу.
              </p>
              <Button variant="danger" icon={Trash2} onClick={() => setDeleteOpen(true)}>
                Удалить радио
              </Button>
            </div>
          </Panel>
        )}
      </div>

      <Modal
        open={bitrateConfirm}
        onClose={() =>
          bitrateActionBusy || broadcastState.state === 'saving'
            ? undefined
            : setBitrateConfirm(false)
        }
        title="Изменить битрейт этой станции?"
        size="sm"
        footer={
          <>
            <Button
              variant="ghost"
              onClick={() => setBitrateConfirm(false)}
              disabled={Boolean(bitrateActionBusy) || broadcastState.state === 'saving'}
            >
              Отмена
            </Button>
            <Button
              variant="secondary"
              onClick={() => void confirmBitrate(false)}
              loading={bitrateActionBusy === 'save'}
              disabled={Boolean(bitrateActionBusy) || broadcastState.state === 'saving'}
            >
              Сохранить
            </Button>
            {!stationApplyStopped && (
              <Button
                variant="primary"
                onClick={() => void confirmBitrate(true)}
                loading={bitrateActionBusy === 'save-restart'}
                disabled={Boolean(bitrateActionBusy) || broadcastState.state === 'saving'}
              >
                Сохранить и перезапустить эфир
              </Button>
            )}
          </>
        }
      >
        <div className="confirm-text">
          {broadcastDraft && config ? (
            <>
              Битрейт этой станции «{config.name}» изменится с {config.effective.bitrate} на{' '}
              {nextEffectiveBitrate} кбит/с. Изменение затрагивает только эту станцию. Другие
              станции не затронуты.{' '}
              {stationApplyStopped
                ? 'Станция остановлена — новый битрейт применится при следующем запуске эфира, эфир не запускается.'
                : 'Для применения потребуется короткий перезапуск движка этой станции: эфир прервётся на несколько секунд, слушатели переподключатся.'}
              {stationMaintenance &&
                !stationApplyStopped &&
                ' Сейчас станция на техническом обслуживании: применение может быть отложено.'}
            </>
          ) : null}
        </div>
      </Modal>

      <DeleteStationDialog
        open={deleteOpen}
        slug={slug}
        name={config.name}
        onClose={() => setDeleteOpen(false)}
        onDeleted={(deletedSlug, stationId) => {
          const resolvedStationId =
            stationId ??
            auth.stations.find((station) => station.slug === deletedSlug)?.id ??
            now?.station.id ??
            stationInfo?.id ??
            null;
          clearStationOnboardingState(resolvedStationId);
          setDeleteOpen(false);
          toast.notify('success', 'Радио удалено');
          void auth.refreshStations();
          try {
            window.sessionStorage.removeItem('vd.admin.station');
          } catch {
            /* приватный режим */
          }
          navigate('/admin/all-stations');
        }}
      />
    </SettingsLayout>
  );
}
