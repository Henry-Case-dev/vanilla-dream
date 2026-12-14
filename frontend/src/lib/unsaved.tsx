import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState } from 'react';
import type { ReactNode } from 'react';
import { ConfirmDialog } from '../components/Modal';

interface UnsavedContextValue {
  markDirty: (id: string, dirty: boolean) => void;
  requestNavigation: (action: () => void) => void;
  hasDirty: boolean;
}

const UnsavedContext = createContext<UnsavedContextValue | null>(null);

export function UnsavedChangesProvider({ children }: { children: ReactNode }) {
  const dirtyMap = useRef<Map<string, boolean>>(new Map());
  const [hasDirty, setHasDirty] = useState(false);
  const [pending, setPending] = useState<(() => void) | null>(null);

  const recompute = useCallback(() => {
    const next = Array.from(dirtyMap.current.values()).some(Boolean);
    setHasDirty(next);
  }, []);

  const markDirty = useCallback(
    (id: string, dirty: boolean) => {
      if (dirty) dirtyMap.current.set(id, true);
      else dirtyMap.current.delete(id);
      recompute();
    },
    [recompute],
  );

  const requestNavigation = useCallback(
    (action: () => void) => {
      if (Array.from(dirtyMap.current.values()).some(Boolean)) {
        setPending(() => action);
        return;
      }
      action();
    },
    [],
  );

  const value = useMemo<UnsavedContextValue>(
    () => ({ markDirty, requestNavigation, hasDirty }),
    [markDirty, requestNavigation, hasDirty],
  );

  return (
    <UnsavedContext.Provider value={value}>
      {children}
      <ConfirmDialog
        open={pending !== null}
        title="Есть несохранённые изменения"
        description="Несохранённые изменения останутся в текущей станции и не будут перенесены. Продолжить переход?"
        cancelLabel="Остаться"
        confirmLabel="Не сохранять и перейти"
        danger
        onCancel={() => setPending(null)}
        onConfirm={() => {
          const action = pending;
          setPending(null);
          dirtyMap.current.clear();
          setHasDirty(false);
          action?.();
        }}
      />
    </UnsavedContext.Provider>
  );
}

export function useUnsavedChanges(dirty: boolean): void {
  const context = useContext(UnsavedContext);
  const markDirty = context?.markDirty;
  const idRef = useRef<string>(`dirty-${Math.random().toString(36).slice(2, 10)}`);
  useEffect(() => {
    if (!markDirty) return;
    markDirty(idRef.current, dirty);
    return () => markDirty(idRef.current, false);
  }, [markDirty, dirty]);
}

export function useUnsavedGuard(): UnsavedContextValue | null {
  return useContext(UnsavedContext);
}
