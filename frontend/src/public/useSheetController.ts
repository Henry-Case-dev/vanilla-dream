import { useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react';
import type { RefObject } from 'react';
import type { SheetSnap } from './player-utils';

const COLLAPSED_HEIGHT = 56;
export const SHEET_SETTLE_MS = 300;

function easeOutCubic(t: number): number {
  return 1 - Math.pow(1 - Math.min(1, Math.max(0, t)), 3);
}

function clamp(value: number, min: number, max: number): number {
  return Math.min(max, Math.max(min, value));
}

/** Ось жеста ручки: горизонтальное движение не должно двигать шторку. */
export function sheetDragAxis(dx: number, dy: number): 'none' | 'horizontal' | 'vertical' {
  const absX = Math.abs(dx);
  const absY = Math.abs(dy);
  if (Math.max(absX, absY) < 6) return 'none';
  return absX > absY ? 'horizontal' : 'vertical';
}

export interface SheetMetrics {
  height: number;
  collapsed: number;
  half: number;
  full: number;
  canHalf: boolean;
}

function measureMetrics(): SheetMetrics {
  const viewportHeight =
    typeof window === 'undefined'
      ? 800
      : Math.max(
          320,
          window.visualViewport?.height ??
            window.innerHeight ??
            document.documentElement.clientHeight ??
            800,
        );
  const collapsed = COLLAPSED_HEIGHT;
  const half = Math.round(viewportHeight * 0.45);
  const full = Math.round(viewportHeight * 0.92);
  const canHalf = viewportHeight >= 540 && half >= collapsed + 220;
  return { height: viewportHeight, collapsed, half, full, canHalf };
}

function normalizeSnap(snap: SheetSnap, metrics: SheetMetrics): SheetSnap {
  if (snap === 'half' && !metrics.canHalf) return 'full';
  return snap;
}

function heightFor(snap: SheetSnap, metrics: SheetMetrics): number {
  if (snap === 'full') return metrics.full;
  if (snap === 'half') return metrics.canHalf ? metrics.half : metrics.full;
  return metrics.collapsed;
}

function snapForHeight(height: number, metrics: SheetMetrics): SheetSnap {
  const points: Array<{ snap: SheetSnap; height: number }> = [
    { snap: 'collapsed', height: metrics.collapsed },
    ...(metrics.canHalf ? [{ snap: 'half' as const, height: metrics.half }] : []),
    { snap: 'full', height: metrics.full },
  ];
  let best = points[0];
  for (const point of points) {
    if (best && Math.abs(point.height - height) < Math.abs(best.height - height)) {
      best = point;
    }
  }
  return best?.snap ?? 'collapsed';
}

interface DragSession {
  pointerId: number;
  startX: number;
  startY: number;
  startVisible: number;
  startSnap: SheetSnap;
  lastY: number;
  lastT: number;
  velocityUp: number;
  moved: boolean;
  axis: 'none' | 'vertical' | 'horizontal';
  captured: Element | null;
  target: Element | null;
}

export function useSheetController({
  rootRef,
  reducedMotion,
}: {
  rootRef: RefObject<HTMLElement>;
  reducedMotion: boolean;
}) {
  const initialMetrics = useRef<SheetMetrics>(measureMetrics());
  const metricsRef = useRef<SheetMetrics>(initialMetrics.current);
  const [snap, setSnap] = useState<SheetSnap>('collapsed');
  const snapRef = useRef<SheetSnap>('collapsed');
  const [canHalf, setCanHalf] = useState(initialMetrics.current.canHalf);
  const visibleRef = useRef(initialMetrics.current.collapsed);
  const rafRef = useRef<number | null>(null);
  const dragRef = useRef<DragSession | null>(null);
  const suppressClickRef = useRef(false);
  const suppressTimerRef = useRef<number | null>(null);
  const handleRef = useRef<HTMLButtonElement | null>(null);
  const grabRef = useRef<HTMLDivElement | null>(null);
  const reducedRef = useRef(reducedMotion);
  reducedRef.current = reducedMotion;

  const clearSuppressTimer = useCallback(() => {
    if (suppressTimerRef.current !== null) {
      window.clearTimeout(suppressTimerRef.current);
      suppressTimerRef.current = null;
    }
  }, []);

  const suppressNextClick = useCallback(() => {
    suppressClickRef.current = true;
    clearSuppressTimer();
    suppressTimerRef.current = window.setTimeout(() => {
      suppressTimerRef.current = null;
      suppressClickRef.current = false;
    }, 320);
  }, [clearSuppressTimer]);

  const cancelRaf = useCallback(() => {
    if (rafRef.current !== null) {
      window.cancelAnimationFrame(rafRef.current);
      rafRef.current = null;
    }
  }, []);

  const applyVisible = useCallback(
    (visibleRaw: number) => {
      const metrics = metricsRef.current;
      const visible = clamp(visibleRaw, 0, metrics.height);
      visibleRef.current = visible;
      const root = rootRef.current;
      if (!root) return;
      const p = visible / metrics.height;
      const collapsedP = metrics.collapsed / metrics.height;
      void collapsedP;
      const heroEnd = metrics.canHalf ? metrics.half : Math.min(metrics.full, metrics.height * 0.72);
      const heroSpan = Math.max(1, heroEnd - metrics.collapsed);
      const surfaceEnd = metrics.canHalf ? metrics.half : metrics.full * 0.55;
      const surfaceSpan = Math.max(1, surfaceEnd - metrics.collapsed);
      const heroProgress = clamp((visible - metrics.collapsed) / heroSpan, 0, 1);
      const surface = clamp((visible - metrics.collapsed) / surfaceSpan, 0, 1);
      const content = clamp((visible - metrics.collapsed - 6) / surfaceSpan, 0, 1);
      root.style.setProperty('--sheet-open', p.toFixed(4));
      root.style.setProperty('--sheet-offset', `${Math.round(metrics.height - visible)}px`);
      root.style.setProperty('--sheet-visible-h', `${Math.round(visible)}px`);
      root.style.setProperty('--sheet-progress', heroProgress.toFixed(4));
      root.style.setProperty('--sheet-surface-opacity', surface.toFixed(3));
      root.style.setProperty('--sheet-content-opacity', content.toFixed(3));
      if (reducedRef.current) {
        root.style.setProperty('--hero-shift', '0px');
        root.style.setProperty('--hero-scale', '1');
      } else {
        const shift = Math.round(Math.min(56, metrics.height * 0.07) * heroProgress);
        root.style.setProperty('--hero-shift', `${-shift}px`);
        root.style.setProperty('--hero-scale', (1 - 0.05 * heroProgress).toFixed(4));
      }
    },
    [rootRef],
  );

  const setSnapState = useCallback((next: SheetSnap) => {
    snapRef.current = next;
    setSnap(next);
    const root = rootRef.current;
    if (root) root.dataset.sheetSnap = next;
  }, [rootRef]);

  const animateTo = useCallback(
    (requested: SheetSnap, duration = SHEET_SETTLE_MS) => {
      const metrics = metricsRef.current;
      const target = normalizeSnap(requested, metrics);
      if (snapRef.current !== target) setSnapState(target);
      cancelRaf();
      const start = visibleRef.current;
      const end = heightFor(target, metrics);
      if (reducedRef.current || duration <= 0 || Math.abs(end - start) < 0.5) {
        applyVisible(end);
        return;
      }
      const startedAt = performance.now();
      const step = (now: number) => {
        const t = Math.min(1, (now - startedAt) / duration);
        applyVisible(start + (end - start) * easeOutCubic(t));
        if (t < 1) {
          rafRef.current = window.requestAnimationFrame(step);
        } else {
          rafRef.current = null;
        }
      };
      rafRef.current = window.requestAnimationFrame(step);
    },
    [applyVisible, cancelRaf, setSnapState],
  );

  const toggleHandle = useCallback(() => {
    if (snapRef.current === 'collapsed') {
      const metrics = metricsRef.current;
      animateTo(metrics.canHalf ? 'half' : 'full', SHEET_SETTLE_MS);
    } else {
      animateTo('collapsed', SHEET_SETTLE_MS);
    }
  }, [animateTo]);

  const toggleFull = useCallback(() => {
    const metrics = metricsRef.current;
    if (snapRef.current === 'full') {
      animateTo(metrics.canHalf ? 'half' : 'collapsed', SHEET_SETTLE_MS);
    } else {
      animateTo('full', SHEET_SETTLE_MS);
    }
  }, [animateTo]);

  const closeSheet = useCallback(() => {
    if (snapRef.current === 'collapsed') return false;
    animateTo('collapsed', SHEET_SETTLE_MS);
    return true;
  }, [animateTo]);

  const onHandleClick = useCallback(() => {
    if (suppressClickRef.current) {
      suppressClickRef.current = false;
      clearSuppressTimer();
      return;
    }
    toggleHandle();
  }, [clearSuppressTimer, toggleHandle]);

  const detachWindowDrag = useCallback(() => {
    const session = dragRef.current;
    if (!session) return;
    window.removeEventListener('pointermove', onWindowPointerMoveRef.current);
    window.removeEventListener('pointerup', onWindowPointerUpRef.current);
    window.removeEventListener('pointercancel', onWindowPointerCancelRef.current);
    if (session.captured && session.captured.hasPointerCapture?.(session.pointerId)) {
      try {
        session.captured.releasePointerCapture(session.pointerId);
      } catch {
        /* pointer уже отпущен */
      }
    }
    dragRef.current = null;
    const root = rootRef.current;
    if (root) delete root.dataset.sheetDragging;
  }, [rootRef]);

  const settleFromDrag = useCallback(
    (session: DragSession, velocityUp: number, canceled: boolean) => {
      const metrics = metricsRef.current;
      if (reducedRef.current) {
        if (canceled) {
          animateTo(session.startSnap, 0);
          return;
        }
        const delta = session.startY - session.lastY;
        if (Math.abs(delta) < 24 && Math.abs(velocityUp) < 0.35) {
          animateTo(session.startSnap, 0);
          return;
        }
        const points: SheetSnap[] = metrics.canHalf ? ['collapsed', 'half', 'full'] : ['collapsed', 'full'];
        const currentIdx = points.indexOf(session.startSnap);
        const nextIdx = clamp(currentIdx + (delta > 0 || velocityUp > 0.35 ? 1 : -1), 0, points.length - 1);
        animateTo(points[nextIdx] ?? session.startSnap, 0);
        return;
      }
      const visible = visibleRef.current;
      let target: SheetSnap;
      if (canceled) {
        target = session.startSnap;
      } else if (velocityUp > 0.45) {
        const above = [
          ...(metrics.canHalf && visible < metrics.half - 2 ? (['half'] as const) : []),
          ...(visible < metrics.full - 2 ? (['full'] as const) : []),
        ];
        target = above[0] ?? 'full';
      } else if (velocityUp < -0.45) {
        if (visible > (metrics.canHalf ? metrics.half : metrics.collapsed) + 2) {
          target = metrics.canHalf ? 'half' : 'collapsed';
        } else if (visible > metrics.collapsed + 2) {
          target = 'collapsed';
        } else {
          target = snapForHeight(visible, metrics);
        }
      } else {
        target = snapForHeight(visible, metrics);
      }
      animateTo(target, SHEET_SETTLE_MS);
    },
    [animateTo],
  );

  const cancelActiveDrag = useCallback(() => {
    const session = dragRef.current;
    if (!session) return;
    const moved = session.moved;
    const horizontal = session.axis === 'horizontal';
    detachWindowDrag();
    if (moved) {
      suppressNextClick();
      settleFromDrag(session, 0, true);
    } else if (horizontal) {
      suppressNextClick();
    }
  }, [detachWindowDrag, settleFromDrag, suppressNextClick]);

  const onWindowPointerMove = useCallback(
    (event: PointerEvent) => {
      const session = dragRef.current;
      if (!session || session.pointerId !== event.pointerId) return;
      const dx = event.clientX - session.startX;
      const dyFromStart = event.clientY - session.startY;
      if (session.axis === 'none') {
        const axis = sheetDragAxis(dx, dyFromStart);
        if (axis === 'none') return;
        session.axis = axis;
        if (axis === 'horizontal') return;
      }
      if (session.axis !== 'vertical') return;
      const now = performance.now();
      const dt = Math.max(1, now - session.lastT);
      const dy = event.clientY - session.lastY;
      const instantUp = -dy / dt;
      session.velocityUp = session.velocityUp * 0.35 + instantUp * 0.65;
      session.lastY = event.clientY;
      session.lastT = now;
      const deltaUp = session.startY - event.clientY;
      if (!session.moved && Math.abs(deltaUp) < 6) return;
      if (!session.moved) {
        session.moved = true;
        if (session.captured) {
          try {
            session.captured.setPointerCapture(session.pointerId);
          } catch {
            /* capture недоступен */
          }
        }
        const root = rootRef.current;
        if (root) root.dataset.sheetDragging = 'true';
      }
      if (event.cancelable) event.preventDefault();
      if (reducedRef.current) {
        return;
      }
      const metrics = metricsRef.current;
      const raw = session.startVisible + deltaUp;
      let next = raw;
      if (raw < metrics.collapsed) {
        next = metrics.collapsed + (raw - metrics.collapsed) * 0.12;
      } else if (raw > metrics.full) {
        next = metrics.full + (raw - metrics.full) * 0.2;
      }
      applyVisible(next);
    },
    [applyVisible, rootRef],
  );
  const onWindowPointerMoveRef = useRef(onWindowPointerMove);
  onWindowPointerMoveRef.current = onWindowPointerMove;

  const finishDrag = useCallback(
    (event: PointerEvent, canceled: boolean) => {
      const session = dragRef.current;
      if (!session) return;
      if (session.pointerId !== event.pointerId) {
        if (canceled) cancelActiveDrag();
        return;
      }
      const velocity = session.velocityUp;
      const moved = session.moved;
      const horizontal = session.axis === 'horizontal';
      detachWindowDrag();
      if (horizontal) {
        // Горизонтальный жест не двигает шторку и не считается кликом по ручке.
        suppressNextClick();
        return;
      }
      if (moved) {
        suppressNextClick();
        settleFromDrag(session, velocity, canceled);
      } else if (!canceled) {
        // Клик по ручке обработает сама кнопка (или строка).
      }
    },
    [cancelActiveDrag, detachWindowDrag, settleFromDrag, suppressNextClick],
  );

  const onWindowPointerUp = useCallback(
    (event: PointerEvent) => finishDrag(event, false),
    [finishDrag],
  );
  const onWindowPointerUpRef = useRef(onWindowPointerUp);
  onWindowPointerUpRef.current = onWindowPointerUp;

  const onWindowPointerCancel = useCallback(
    (event: PointerEvent) => {
      const session = dragRef.current;
      if (session && session.pointerId !== event.pointerId) {
        cancelActiveDrag();
        return;
      }
      finishDrag(event, true);
    },
    [cancelActiveDrag, finishDrag],
  );
  const onWindowPointerCancelRef = useRef(onWindowPointerCancel);
  onWindowPointerCancelRef.current = onWindowPointerCancel;

  const onGrabPointerDown = useCallback(
    (event: React.PointerEvent<HTMLDivElement>) => {
      const activeDrag = dragRef.current;
      if (activeDrag) {
        // Второй pointer (zoom/второй палец) отменяет уже начатый drag.
        if (activeDrag.pointerId !== event.pointerId) cancelActiveDrag();
        return;
      }
      if (event.pointerType === 'mouse' && event.button !== 0) return;
      if (event.isPrimary === false) return;
      const target = event.target as Element | null;
      if (target?.closest('button') && !target.closest('.player-sheet__handle')) {
        return;
      }
      if (event.pointerType === 'touch') {
        const margin = 20;
        if (event.clientX <= margin || event.clientX >= window.innerWidth - margin) return;
      }
      cancelRaf();
      dragRef.current = {
        pointerId: event.pointerId,
        startX: event.clientX,
        startY: event.clientY,
        startVisible: visibleRef.current,
        startSnap: snapRef.current,
        lastY: event.clientY,
        lastT: performance.now(),
        velocityUp: 0,
        moved: false,
        axis: 'none',
        captured: event.currentTarget,
        target,
      };
      window.addEventListener('pointermove', onWindowPointerMoveRef.current, { passive: false });
      window.addEventListener('pointerup', onWindowPointerUpRef.current);
      window.addEventListener('pointercancel', onWindowPointerCancelRef.current);
    },
    [cancelActiveDrag, cancelRaf],
  );

  // Второй pointer в любом месте экрана (в т.ч. zoom) отменяет активный drag.
  useEffect(() => {
    const onSecondPointerDown = (event: PointerEvent) => {
      const session = dragRef.current;
      if (!session || session.pointerId === event.pointerId) return;
      const target = event.target as Node | null;
      // События внутри ручки обрабатывает onGrabPointerDown; здесь — остальной экран/zoom.
      if (target && grabRef.current?.contains(target)) return;
      cancelActiveDrag();
    };
    window.addEventListener('pointerdown', onSecondPointerDown, true);
    return () => window.removeEventListener('pointerdown', onSecondPointerDown, true);
  }, [cancelActiveDrag]);

  // Начальные размеры и CSS-переменные.
  useLayoutEffect(() => {
    const metrics = metricsRef.current;
    metricsRef.current = metrics;
    const root = rootRef.current;
    if (root) root.dataset.sheetSnap = snapRef.current;
    applyVisible(heightFor(snapRef.current, metrics));
    return () => {
      cancelRaf();
      clearSuppressTimer();
      detachWindowDrag();
    };
  }, [applyVisible, cancelRaf, clearSuppressTimer, detachWindowDrag, rootRef]);

  // Resize/orientation/visualViewport/200% zoom: пересчитать snap points.
  useEffect(() => {
    const recompute = () => {
      const session = dragRef.current;
      if (session) detachWindowDrag();
      cancelRaf();
      const previous = metricsRef.current;
      const next = measureMetrics();
      metricsRef.current = next;
      setCanHalf(next.canHalf);
      let nextSnap = snapRef.current;
      if (!next.canHalf && nextSnap === 'half') {
        nextSnap = previous.canHalf ? 'full' : 'collapsed';
        setSnapState(nextSnap);
      }
      applyVisible(heightFor(nextSnap, next));
    };
    window.addEventListener('resize', recompute);
    window.addEventListener('orientationchange', recompute);
    window.visualViewport?.addEventListener('resize', recompute);
    const onVisibility = () => {
      if (document.visibilityState === 'hidden' && dragRef.current) cancelActiveDrag();
    };
    document.addEventListener('visibilitychange', onVisibility);
    window.addEventListener('blur', onVisibilityBlur);
    function onVisibilityBlur() {
      if (dragRef.current) cancelActiveDrag();
    }
    return () => {
      window.removeEventListener('resize', recompute);
      window.removeEventListener('orientationchange', recompute);
      window.visualViewport?.removeEventListener('resize', recompute);
      document.removeEventListener('visibilitychange', onVisibility);
      window.removeEventListener('blur', onVisibilityBlur);
    };
  }, [applyVisible, cancelActiveDrag, cancelRaf, detachWindowDrag, setSnapState]);

  return {
    snap,
    canHalf,
    handleRef,
    onGrabPointerDown,
    onHandleClick,
    toggleFull,
    closeSheet,
    animateTo,
  };
}
