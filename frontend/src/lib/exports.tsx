import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
} from 'react';
import type { ReactNode } from 'react';
import { ApiError, api, errorMessage } from './api';
import type { ExportJob } from './types';
import { useAuth } from './auth';
import { useLive } from './live';

interface ExportsContextValue {
  job: ExportJob | null;
  error: string | null;
  statusOpen: boolean;
  startJob: (id: string) => void;
  cancelJob: () => Promise<void>;
  dismiss: () => void;
  openStatus: () => void;
  closeStatus: () => void;
  refresh: () => Promise<void>;
}

const ExportsContext = createContext<ExportsContextValue | null>(null);
const JOB_STORAGE_KEY = 'vd.export.job';

function jobStorageKey(stationSlug: string | null): string {
  return stationSlug ? `${JOB_STORAGE_KEY}:${stationSlug}` : JOB_STORAGE_KEY;
}

function readStoredJob(stationSlug: string | null): string | null {
  try {
    return window.localStorage.getItem(jobStorageKey(stationSlug));
  } catch {
    return null;
  }
}

function storeJob(id: string | null, stationSlug: string | null): void {
  try {
    if (id) window.localStorage.setItem(jobStorageKey(stationSlug), id);
    else window.localStorage.removeItem(jobStorageKey(stationSlug));
  } catch {
    /* без localStorage операция не переживёт перезагрузку, но продолжит работать */
  }
}

const ACTIVE_STATES: ExportJob['state'][] = ['queued', 'preparing', 'downloading'];

export function ExportProvider({
  children,
  stationSlug = null,
}: {
  children: ReactNode;
  stationSlug?: string | null;
}) {
  const { state: authState } = useAuth();
  const live = useLive();
  const terminal = live.notFound || live.stationForbidden;
  const [job, setJob] = useState<ExportJob | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [statusOpen, setStatusOpen] = useState(false);
  const jobIdRef = useRef<string | null>(readStoredJob(stationSlug));
  const mounted = useRef(true);

  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
    };
  }, []);

  const refresh = useCallback(async () => {
    const id = jobIdRef.current;
    if (!id || !stationSlug) return;
    try {
      const next = await api.admin.exports.get(id);
      if (!mounted.current || jobIdRef.current !== id) return;
      setJob(next);
      setError(null);
    } catch (caught) {
      if (!mounted.current) return;
      if (caught instanceof ApiError && caught.status === 404) {
        jobIdRef.current = null;
        storeJob(null, stationSlug);
        setJob(null);
        setStatusOpen(false);
        return;
      }
      setError(errorMessage(caught));
    }
  }, [stationSlug]);

  useEffect(() => {
    if (authState !== 'authenticated' || !jobIdRef.current || !stationSlug) return;
    void refresh();
  }, [authState, refresh, stationSlug]);

  const active = job !== null && ACTIVE_STATES.includes(job.state);

  useEffect(() => {
    if (terminal || authState !== 'authenticated' || !active) return;
    const timer = window.setInterval(() => void refresh(), 1200);
    return () => window.clearInterval(timer);
  }, [authState, active, refresh, terminal]);

  const startJob = useCallback(
    (id: string) => {
      jobIdRef.current = id;
      storeJob(id, stationSlug);
      setJob({
        id,
        state: 'queued',
        processed: 0,
        total: 0,
        progress: 0,
        archive: null,
        error: null,
        expiresAt: null,
      });
      setError(null);
      setStatusOpen(false);
      void refresh();
    },
    [refresh, stationSlug],
  );

  const cancelJob = useCallback(async () => {
    const id = jobIdRef.current;
    if (!id) return;
    try {
      await api.admin.exports.cancel(id);
      await refresh();
    } catch (caught) {
      if (!mounted.current) return;
      setError(errorMessage(caught));
    }
  }, [refresh]);

  const dismiss = useCallback(() => {
    if (job && ACTIVE_STATES.includes(job.state)) return;
    jobIdRef.current = null;
    storeJob(null, stationSlug);
    setJob(null);
    setError(null);
    setStatusOpen(false);
  }, [job, stationSlug]);

  const value = useMemo<ExportsContextValue>(
    () => ({
      job,
      error,
      statusOpen,
      startJob,
      cancelJob,
      dismiss,
      openStatus: () => setStatusOpen(true),
      closeStatus: () => setStatusOpen(false),
      refresh,
    }),
    [job, error, statusOpen, startJob, cancelJob, dismiss, refresh],
  );

  return <ExportsContext.Provider value={value}>{children}</ExportsContext.Provider>;
}

export function useExports(): ExportsContextValue {
  const context = useContext(ExportsContext);
  if (!context) throw new Error('ExportProvider отсутствует в дереве компонентов');
  return context;
}
