import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState } from 'react';
import type { ReactNode } from 'react';
import { AlertTriangle, CheckCircle2, Info, X } from 'lucide-react';

type ToastKind = 'success' | 'error' | 'info';

export interface ToastOptions {
  /** Стабильный ключ операции/области: повтор заменяет прежний toast. */
  key?: string;
}

interface ToastItem {
  id: number;
  kind: ToastKind;
  message: string;
  key?: string;
}

interface ToastApi {
  notify: (kind: ToastKind, message: string, options?: ToastOptions) => void;
  dismissKey: (key: string) => void;
}

const ToastContext = createContext<ToastApi | null>(null);

const icons = {
  success: CheckCircle2,
  error: AlertTriangle,
  info: Info,
};

export function ToastProvider({ children }: { children: ReactNode }) {
  const [toasts, setToasts] = useState<ToastItem[]>([]);
  const nextId = useRef(1);
  const timers = useRef<Map<number, number>>(new Map());

  const dismiss = useCallback((id: number) => {
    const timer = timers.current.get(id);
    if (timer !== undefined) {
      window.clearTimeout(timer);
      timers.current.delete(id);
    }
    setToasts((items) => items.filter((item) => item.id !== id));
  }, []);

  const dismissKey = useCallback((key: string) => {
    if (!key) return;
    setToasts((items) => {
      const removed = items.filter((item) => item.key === key);
      removed.forEach((item) => {
        const timer = timers.current.get(item.id);
        if (timer !== undefined) {
          window.clearTimeout(timer);
          timers.current.delete(item.id);
        }
      });
      return items.filter((item) => item.key !== key);
    });
  }, []);

  const notify = useCallback(
    (kind: ToastKind, message: string, options?: ToastOptions) => {
      const key = options?.key;
      if (key) {
        setToasts((items) => {
          const stale = items.filter((item) => item.key === key);
          stale.forEach((item) => {
            const timer = timers.current.get(item.id);
            if (timer !== undefined) {
              window.clearTimeout(timer);
              timers.current.delete(item.id);
            }
          });
          return items.filter((item) => item.key !== key);
        });
      }
      const id = nextId.current++;
      setToasts((items) => [...items.slice(-3), { id, kind, message, ...(key ? { key } : {}) }]);
      const timer = window.setTimeout(() => dismiss(id), kind === 'error' ? 7000 : 4000);
      timers.current.set(id, timer);
    },
    [dismiss],
  );

  useEffect(
    () => () => {
      timers.current.forEach((timer) => window.clearTimeout(timer));
      timers.current.clear();
    },
    [],
  );

  const value = useMemo<ToastApi>(() => ({ notify, dismissKey }), [notify, dismissKey]);

  return (
    <ToastContext.Provider value={value}>
      {children}
      <div className="toasts" aria-live="polite" aria-atomic="false">
        {toasts.map((toast) => {
          const Icon = icons[toast.kind];
          return (
            <div key={toast.id} className={`toast toast--${toast.kind}`} role="status">
              <Icon size={16} aria-hidden="true" />
              <span className="toast__text">{toast.message}</span>
              <button
                type="button"
                className="toast__close"
                aria-label="Скрыть уведомление"
                onClick={() => dismiss(toast.id)}
              >
                <X size={14} aria-hidden="true" />
              </button>
            </div>
          );
        })}
      </div>
    </ToastContext.Provider>
  );
}

export function useToast(): ToastApi {
  const context = useContext(ToastContext);
  if (!context) throw new Error('ToastProvider отсутствует в дереве компонентов');
  return context;
}
