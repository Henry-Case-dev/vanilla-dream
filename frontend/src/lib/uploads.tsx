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
import { uploadTrack } from './upload';
import type { DiskSpaceStatus, UploadBatch, UploadResponse } from './types';
import { notifyDataChanged } from './refresh';
import { useAuth } from './auth';

export type LocalUploadPreflight = 'checking' | 'held' | 'ready';

export interface LocalUploadItem {
  key: string;
  file: File;
  status: 'queued' | 'uploading' | 'error';
  progress: number;
  error: string | null;
  preflight: LocalUploadPreflight;
}

export type UploadPreflightPhase = 'idle' | 'checking' | 'held' | 'unavailable';

export interface UploadPreflightState {
  phase: UploadPreflightPhase;
  selectedBytes: number;
  availableBytes: number | null;
}

interface UploadsContextValue {
  batch: UploadBatch | null;
  batchError: string | null;
  batchId: string | null;
  localItems: LocalUploadItem[];
  uploading: boolean;
  disk: DiskSpaceStatus | null;
  diskLoading: boolean;
  diskError: string | null;
  refreshDisk: () => Promise<DiskSpaceStatus | null>;
  preflight: UploadPreflightState;
  confirmPreflight: () => void;
  addFiles: (files: File[]) => void;
  retry: (key: string) => void;
  refresh: () => Promise<void>;
  cancelBatch: () => Promise<void>;
  clearBatch: () => void;
}

const UploadsContext = createContext<UploadsContextValue | null>(null);
const BATCH_STORAGE_KEY = 'vd.upload.batch';
const IDLE_PREFLIGHT: UploadPreflightState = {
  phase: 'idle',
  selectedBytes: 0,
  availableBytes: null,
};

function batchStorageKey(stationSlug: string | null): string {
  return stationSlug ? `${BATCH_STORAGE_KEY}:${stationSlug}` : BATCH_STORAGE_KEY;
}

function readStoredBatch(stationSlug: string | null): string | null {
  try {
    return window.localStorage.getItem(batchStorageKey(stationSlug));
  } catch {
    return null;
  }
}

function storeBatch(id: string | null, stationSlug: string | null): void {
  try {
    if (id) window.localStorage.setItem(batchStorageKey(stationSlug), id);
    else window.localStorage.removeItem(batchStorageKey(stationSlug));
  } catch {
    /* приватный режим браузера — просто не переживём перезагрузку */
  }
}

function unconfirmedItems(items: LocalUploadItem[]): LocalUploadItem[] {
  return items.filter((item) => item.status === 'queued' && item.preflight !== 'ready');
}

function unconfirmedBytes(items: LocalUploadItem[]): number {
  return unconfirmedItems(items).reduce((sum, item) => sum + item.file.size, 0);
}

export function UploadProvider({
  children,
  stationSlug = null,
}: {
  children: ReactNode;
  stationSlug?: string | null;
}) {
  const { state: authState } = useAuth();
  const [batch, setBatch] = useState<UploadBatch | null>(null);
  const [batchError, setBatchError] = useState<string | null>(null);
  const [batchId, setBatchId] = useState<string | null>(() => readStoredBatch(stationSlug));
  const [localItems, setLocalItems] = useState<LocalUploadItem[]>([]);
  const [disk, setDisk] = useState<DiskSpaceStatus | null>(null);
  const [diskLoading, setDiskLoading] = useState(false);
  const [diskError, setDiskError] = useState<string | null>(null);
  const [preflight, setPreflight] = useState<UploadPreflightState>(IDLE_PREFLIGHT);
  const localItemsRef = useRef<LocalUploadItem[]>(localItems);
  const preflightRef = useRef<UploadPreflightState>(preflight);
  const preflightSeq = useRef(0);
  const diskSeq = useRef(0);
  const batchIdRef = useRef<string | null>(batchId);
  const processing = useRef(false);
  const activeUpload = useRef<ReturnType<typeof uploadTrack> | null>(null);
  const mounted = useRef(true);

  localItemsRef.current = localItems;
  preflightRef.current = preflight;
  batchIdRef.current = batchId;

  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
      preflightSeq.current += 1;
      diskSeq.current += 1;
    };
  }, []);

  const commitItems = useCallback((updater: (items: LocalUploadItem[]) => LocalUploadItem[]) => {
    const next = updater(localItemsRef.current);
    localItemsRef.current = next;
    setLocalItems(next);
  }, []);

  const applyBatchId = useCallback((id: string | null) => {
    batchIdRef.current = id;
    setBatchId(id);
    storeBatch(id, stationSlug);
  }, [stationSlug]);

  const clearBatch = useCallback(() => {
    applyBatchId(null);
    setBatch(null);
    setBatchError(null);
    // Ошибки, оставшиеся только на клиенте, тоже относятся к закрытой операции.
    commitItems((items) => items.filter((item) =>
      item.status === 'queued' || item.status === 'uploading'));
    if (unconfirmedItems(localItemsRef.current).length === 0) {
      preflightSeq.current += 1;
      setPreflight(IDLE_PREFLIGHT);
    }
  }, [applyBatchId, commitItems]);

  const refresh = useCallback(async () => {
    const id = batchIdRef.current;
    if (!id || !stationSlug) return;
    try {
      const next = await api.admin.uploads.get(id);
      // Пока шёл запрос, операцию могли закрыть или заменить — не воскрешаем её.
      if (!mounted.current || batchIdRef.current !== id) return;
      setBatch(next);
      setBatchError(null);
    } catch (caught) {
      if (!mounted.current) return;
      if (caught instanceof ApiError && caught.status === 404) {
        clearBatch();
        return;
      }
      setBatchError(errorMessage(caught));
    }
  }, [clearBatch, stationSlug]);

  const refreshDisk = useCallback(async (): Promise<DiskSpaceStatus | null> => {
    if (!mounted.current) return null;
    const seq = ++diskSeq.current;
    setDiskLoading(true);
    try {
      const next = await api.admin.storageDisk();
      if (!mounted.current) return next;
      if (seq === diskSeq.current) {
        setDisk(next);
        setDiskError(null);
      }
      return next;
    } catch {
      if (!mounted.current) return null;
      if (seq === diskSeq.current) {
        setDisk(null);
        setDiskError('Не удалось получить данные о месте на диске');
      }
      return null;
    } finally {
      if (mounted.current && seq === diskSeq.current) setDiskLoading(false);
    }
  }, []);

  const runPreflight = useCallback(async () => {
    const seq = ++preflightSeq.current;
    setPreflight({
      phase: 'checking',
      selectedBytes: unconfirmedBytes(localItemsRef.current),
      availableBytes: null,
    });
    const nextDisk = await refreshDisk();
    if (!mounted.current || seq !== preflightSeq.current) return;
    if (!nextDisk) {
      // Состояние диска недоступно: не показываем фиктивные значения и не
      // блокируем отправку. Сервер всё равно проверяет место при загрузке.
      commitItems((items) => items.map((item) =>
        item.status === 'queued' && item.preflight !== 'ready'
          ? { ...item, preflight: 'ready' }
          : item));
      setPreflight({ phase: 'unavailable', selectedBytes: 0, availableBytes: null });
      return;
    }
    const pending = unconfirmedItems(localItemsRef.current);
    if (pending.length === 0) {
      setPreflight(IDLE_PREFLIGHT);
      return;
    }
    const selectedBytes = unconfirmedBytes(pending);
    if (selectedBytes <= nextDisk.availableBytes) {
      commitItems((items) => items.map((item) =>
        item.status === 'queued' && item.preflight !== 'ready'
          ? { ...item, preflight: 'ready' }
          : item));
      setPreflight(IDLE_PREFLIGHT);
      return;
    }
    commitItems((items) => items.map((item) =>
      item.status === 'queued' && item.preflight !== 'ready'
        ? { ...item, preflight: 'held' }
        : item));
    setPreflight({
      phase: 'held',
      selectedBytes,
      availableBytes: nextDisk.availableBytes,
    });
  }, [commitItems, refreshDisk]);

  const confirmPreflight = useCallback(() => {
    if (preflightRef.current.phase !== 'held') return;
    preflightSeq.current += 1;
    commitItems((items) => items.map((item) =>
      item.status === 'queued' && item.preflight === 'held'
        ? { ...item, preflight: 'ready' }
        : item));
    setPreflight(IDLE_PREFLIGHT);
  }, [commitItems]);

  // Восстанавливаем незавершённую операцию после перезагрузки страницы.
  useEffect(() => {
    if (authState !== 'authenticated' || !batchIdRef.current || !stationSlug) return;
    void refresh();
  }, [authState, refresh, stationSlug]);

  const addFiles = useCallback((files: File[]) => {
    if (files.length === 0) return;
    const now = Date.now();
    commitItems((items) => [
      ...items.map((item) =>
        item.status === 'queued' && item.preflight !== 'ready'
          ? { ...item, preflight: 'checking' as const }
          : item),
      ...files.map((file, index) => ({
        key: `${now}-${index}-${file.name}-${Math.random().toString(36).slice(2, 8)}`,
        file,
        status: 'queued' as const,
        progress: 0,
        error: null,
        preflight: 'checking' as const,
      })),
    ]);
    void runPreflight();
  }, [commitItems, runPreflight]);

  const retry = useCallback((key: string) => {
    commitItems((items) =>
      items.map((item) => {
        if (item.key === key) {
          return {
            ...item,
            status: 'queued' as const,
            progress: 0,
            error: null,
            preflight: 'checking' as const,
          };
        }
        if (item.status === 'queued' && item.preflight !== 'ready') {
          return { ...item, preflight: 'checking' as const };
        }
        return item;
      }),
    );
    void runPreflight();
  }, [commitItems, runPreflight]);

  // Последовательная отправка: один XHR за раз, batch_id сохраняется между файлами.
  // Новые файлы ждут явного разрешения preflight, чтобы предупреждение о месте
  // появилось до начала отправки.
  useEffect(() => {
    if (processing.current) return;
    const next = localItems.find((item) => item.status === 'queued' && item.preflight === 'ready');
    if (!next) return;
    processing.current = true;
    commitItems((items) =>
      items.map((item) =>
        item.key === next.key ? { ...item, status: 'uploading', progress: 0, error: null } : item),
    );

    const handle = uploadTrack(next.file, {
      batchId: batchIdRef.current,
      stationSlug,
      onProgress: (percent) => {
        commitItems((items) =>
          items.map((item) => (item.key === next.key ? { ...item, progress: percent } : item)),
        );
      },
    });
    activeUpload.current = handle;

    handle.promise
      .then((result: UploadResponse) => {
        applyBatchId(result.batchId);
        commitItems((items) => items.filter((item) => item.key !== next.key));
        if (result.status === 'added') notifyDataChanged();
        void refresh();
      })
      .catch((caught) => {
        const message = errorMessage(caught);
        const status = caught instanceof ApiError ? caught.status : 0;
        // Сервер сам записывает ошибку файла в пакет (413/422/500/507), если
        // batch_id уже существует. Не дублируем её локальной строкой.
        const recordedByServer =
          Boolean(batchIdRef.current) && [413, 422, 500, 507].includes(status);
        if (recordedByServer) {
          commitItems((items) => items.filter((item) => item.key !== next.key));
          void refresh();
          return;
        }
        commitItems((items) =>
          items.map((item) =>
            item.key === next.key
              ? {
                  ...item,
                  status: 'error',
                  progress: 0,
                  error: caught instanceof ApiError && caught.code === 'aborted' ? 'Загрузка отменена' : message,
                }
              : item,
          ),
        );
      })
      .finally(() => {
        processing.current = false;
        activeUpload.current = null;
        commitItems((items) => [...items]);
      });
  }, [localItems, applyBatchId, refresh, stationSlug, commitItems]);

  // Пока сервер обрабатывает файлы или остались нерешённые совпадения,
  // держим счётчики и список актуальными без ручного обновления.
  const hasQueued = localItems.some((item) => item.status === 'queued' || item.status === 'uploading');
  const uploading = localItems.some((item) =>
    item.status === 'uploading' || (item.status === 'queued' && item.preflight === 'ready'));
  const batchActive =
    batch !== null &&
    (batch.status === 'uploading' ||
      batch.status === 'processing' ||
      batch.counts.pending > 0);

  useEffect(() => {
    if (authState !== 'authenticated' || !batchId || !stationSlug) return;
    if (!hasQueued && !batchActive) return;
    const timer = window.setInterval(() => void refresh(), 1500);
    return () => window.clearInterval(timer);
  }, [authState, batchId, stationSlug, hasQueued, batchActive, refresh]);

  const cancelBatch = useCallback(async () => {
    preflightSeq.current += 1;
    activeUpload.current?.abort();
    commitItems((items) =>
      items.map((item) =>
        item.status === 'queued' || item.status === 'uploading'
          ? { ...item, status: 'error', progress: 0, error: 'Загрузка отменена' }
          : item,
      ),
    );
    setPreflight(IDLE_PREFLIGHT);
    const id = batchIdRef.current;
    if (!id) return;
    try {
      await api.admin.uploads.cancel(id);
      await refresh();
    } catch (caught) {
      if (!mounted.current) return;
      setBatchError(errorMessage(caught));
    }
  }, [commitItems, refresh]);

  const value = useMemo<UploadsContextValue>(
    () => ({
      batch,
      batchError,
      batchId,
      localItems,
      uploading,
      disk,
      diskLoading,
      diskError,
      refreshDisk,
      preflight,
      confirmPreflight,
      addFiles,
      retry,
      refresh,
      cancelBatch,
      clearBatch,
    }),
    [
      batch, batchError, batchId, localItems, uploading, disk, diskLoading, diskError,
      refreshDisk, preflight, confirmPreflight, addFiles, retry, refresh, cancelBatch, clearBatch,
    ],
  );

  return <UploadsContext.Provider value={value}>{children}</UploadsContext.Provider>;
}

export function useUploads(): UploadsContextValue {
  const context = useContext(UploadsContext);
  if (!context) throw new Error('UploadProvider отсутствует в дереве компонентов');
  return context;
}
