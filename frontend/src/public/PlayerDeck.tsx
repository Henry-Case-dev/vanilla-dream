import { useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react';
import { ChevronLeft, ChevronRight } from 'lucide-react';
import type { AudioApi } from '../lib/audio';
import type { StationSummary } from '../lib/types';
import { StationLogo } from '../components/StationLogo';
import { describeStationStatus } from '../lib/status';
import { PlayerHeroCard } from './PlayerHeroCard';
import type { HeroModel } from './PlayerHeroCard';
import { deckPreviewSide, stationNeighbors } from './player-utils';
import type { DeckDirection } from './player-utils';

interface DeckTransition {
  id: number;
  targetSlug: string;
  direction: DeckDirection;
  outgoing: HeroModel;
  startOffset: number;
  startIn: number;
  duration: number;
}

interface DragState {
  pointerId: number;
  startX: number;
  startY: number;
  startedAt: number;
  locked: 'none' | 'horizontal' | 'vertical';
  offsetBase: number;
  lastX: number;
  lastT: number;
  velocity: number;
  captured: boolean;
  target: Element | null;
}

function easeOutCubic(t: number): number {
  return 1 - Math.pow(1 - Math.min(1, Math.max(0, t)), 3);
}

function previewStatus(station: StationSummary): string {
  return describeStationStatus(station.status ?? 'unknown', null, 'public').shortLabel;
}

export function PlayerDeck({
  currentModel,
  currentSlug,
  visible,
  audio,
  reducedMotion,
  onSelectStation,
  sheetOpen,
}: {
  currentModel: HeroModel;
  currentSlug: string;
  visible: StationSummary[];
  audio: AudioApi;
  reducedMotion: boolean;
  onSelectStation: (slug: string) => void;
  sheetOpen: boolean;
}) {
  const neighbors = stationNeighbors(visible, currentSlug);
  const stageRef = useRef<HTMLDivElement | null>(null);
  const currentSlideRef = useRef<HTMLDivElement | null>(null);
  const outgoingSlideRef = useRef<HTMLDivElement | null>(null);
  const previewRefs = useRef(new Map<string, HTMLDivElement>());
  const offsetRef = useRef(0);
  const rafRef = useRef<number | null>(null);
  const transitionRef = useRef<DeckTransition | null>(null);
  const startedTransitionId = useRef(0);
  const dragRef = useRef<DragState | null>(null);
  const suppressClickRef = useRef(false);
  const suppressTimerRef = useRef<number | null>(null);
  const transitionSeq = useRef(0);
  const internalNavRef = useRef(false);
  const previousSlugRef = useRef(currentSlug);
  const currentModelRef = useRef(currentModel);
  const directionRef = useRef(currentSlug);
  const neighborsRef = useRef(neighbors);
  const onSelectRef = useRef(onSelectStation);
  const sheetOpenRef = useRef(sheetOpen);
  const reducedRef = useRef(reducedMotion);
  currentModelRef.current = currentModel;
  directionRef.current = currentSlug;
  neighborsRef.current = neighbors;
  onSelectRef.current = onSelectStation;
  sheetOpenRef.current = sheetOpen;
  reducedRef.current = reducedMotion;

  const [transition, setTransition] = useState<DeckTransition | null>(null);
  const [singlePreviewSide, setSinglePreviewSide] = useState<'left' | 'right' | null>(null);

  const cancelRaf = useCallback(() => {
    if (rafRef.current !== null) {
      window.cancelAnimationFrame(rafRef.current);
      rafRef.current = null;
    }
  }, []);

  const clearSuppressTimer = useCallback(() => {
    if (suppressTimerRef.current !== null) {
      window.clearTimeout(suppressTimerRef.current);
      suppressTimerRef.current = null;
    }
  }, []);

  const scheduleSuppressReset = useCallback(() => {
    clearSuppressTimer();
    suppressTimerRef.current = window.setTimeout(() => {
      suppressTimerRef.current = null;
      suppressClickRef.current = false;
    }, 320);
  }, [clearSuppressTimer]);

  const resetPreviewStyles = useCallback(() => {
    for (const element of previewRefs.current.values()) {
      element.style.transform = '';
      element.style.opacity = '';
      element.style.removeProperty('left');
      element.style.removeProperty('right');
    }
  }, []);

  const applyDragVisual = useCallback((offset: number, width: number, showPreviews: boolean) => {
    offsetRef.current = offset;
    if (currentSlideRef.current) {
      currentSlideRef.current.style.transform = `translate3d(${offset}px, 0, 0)`;
      currentSlideRef.current.style.willChange = offset === 0 ? '' : 'transform';
    }
    const progress = Math.min(1, Math.abs(offset) / Math.max(1, width));
    for (const [key, element] of previewRefs.current.entries()) {
      const isRight = key === 'right' || key === 'single-right';
      const isLeft = key === 'left' || key === 'single-left';
      const targetSide = offset < 0 ? 'right' : offset > 0 ? 'left' : null;
      if (!showPreviews) {
        element.style.opacity = '0';
        continue;
      }
      if (key.startsWith('single')) {
        if (targetSide === 'right') {
          element.style.left = 'auto';
          element.style.right = '0px';
          element.style.transform = `translate3d(${Math.min(0, offset) * 0.22}px, 0, 0)`;
          element.style.opacity = offset < 0 ? String(0.45 + progress * 0.4) : '0.35';
        } else if (targetSide === 'left') {
          element.style.left = '0px';
          element.style.right = 'auto';
          element.style.transform = `translate3d(${Math.max(0, offset) * 0.22}px, 0, 0)`;
          element.style.opacity = offset > 0 ? String(0.45 + progress * 0.4) : '0.35';
        } else {
          element.style.removeProperty('left');
          element.style.removeProperty('right');
          element.style.transform = '';
          element.style.opacity = '';
        }
        continue;
      }
      if (isRight) {
        element.style.transform = `translate3d(${Math.min(0, offset) * 0.22}px, 0, 0)`;
        element.style.opacity = offset < 0 ? String(0.5 + progress * 0.4) : String(0.35 + (offset > 0 ? progress * 0.3 : 0));
      } else if (isLeft) {
        element.style.transform = `translate3d(${Math.max(0, offset) * 0.22}px, 0, 0)`;
        element.style.opacity = offset > 0 ? String(0.5 + progress * 0.4) : String(0.35 + (offset < 0 ? progress * 0.3 : 0));
      }
    }
  }, []);

  const finishTransition = useCallback(() => {
    cancelRaf();
    transitionRef.current = null;
    offsetRef.current = 0;
    if (currentSlideRef.current) {
      currentSlideRef.current.style.transform = '';
      currentSlideRef.current.style.willChange = '';
    }
    if (outgoingSlideRef.current) {
      outgoingSlideRef.current.style.transform = '';
    }
    if (stageRef.current) stageRef.current.classList.remove('is-sliding');
    resetPreviewStyles();
    setTransition(null);
  }, [cancelRaf, resetPreviewStyles]);

  // Прерывание/очистка визуального движения без изменения текущей станции.
  const resetVisualMotion = useCallback(() => {
    cancelRaf();
    transitionRef.current = null;
    dragRef.current = null;
    offsetRef.current = 0;
    if (stageRef.current) {
      stageRef.current.classList.remove('is-dragging', 'is-sliding');
      stageRef.current.style.removeProperty('touch-action');
    }
    if (currentSlideRef.current) {
      currentSlideRef.current.style.transform = '';
      currentSlideRef.current.style.willChange = '';
    }
    if (outgoingSlideRef.current) outgoingSlideRef.current.style.transform = '';
    resetPreviewStyles();
    setTransition(null);
  }, [cancelRaf, resetPreviewStyles]);

  const startTransition = useCallback(
    (params: {
      targetSlug: string;
      direction: DeckDirection;
      outgoing: HeroModel;
      startOffset: number;
      duration: number;
    }) => {
      const width = stageRef.current?.clientWidth || window.innerWidth || 1;
      const startIn =
        params.direction === 'next' ? width + params.startOffset : -width + params.startOffset;
      const next: DeckTransition = {
        id: ++transitionSeq.current,
        targetSlug: params.targetSlug,
        direction: params.direction,
        outgoing: params.outgoing,
        startOffset: params.startOffset,
        startIn,
        duration: params.duration,
      };
      transitionRef.current = next;
      startedTransitionId.current = 0;
      cancelRaf();
      setTransition(next);
      onSelectRef.current(params.targetSlug);
    },
    [cancelRaf],
  );

  const settleCancel = useCallback(
    (fromOffset: number, duration: number) => {
      cancelRaf();
      if (duration <= 0) {
        offsetRef.current = 0;
        if (currentSlideRef.current) {
          currentSlideRef.current.style.transform = '';
          currentSlideRef.current.style.willChange = '';
        }
        resetPreviewStyles();
        if (stageRef.current) stageRef.current.classList.remove('is-dragging');
        return;
      }
      const start = performance.now();
      if (stageRef.current) stageRef.current.classList.remove('is-dragging');
      const step = (now: number) => {
        const t = Math.min(1, (now - start) / duration);
        const offset = fromOffset * (1 - easeOutCubic(t));
        const width = stageRef.current?.clientWidth || window.innerWidth || 1;
        applyDragVisual(offset, width, true);
        if (t < 1) {
          rafRef.current = window.requestAnimationFrame(step);
        } else {
          rafRef.current = null;
          offsetRef.current = 0;
          if (currentSlideRef.current) {
            currentSlideRef.current.style.transform = '';
            currentSlideRef.current.style.willChange = '';
          }
          resetPreviewStyles();
        }
      };
      rafRef.current = window.requestAnimationFrame(step);
    },
    [applyDragVisual, cancelRaf, resetPreviewStyles],
  );

  const commitDirection = useCallback(
    (direction: DeckDirection, gestureStartOffset?: number) => {
      const info = neighborsRef.current;
      if (!info.canCycle) return;
      const target = direction === 'next' ? info.next : info.prev;
      if (!target) return;
      const outgoing = currentModelRef.current;
      const startOffset = gestureStartOffset ?? offsetRef.current;
      internalNavRef.current = true;
      if (info.single) setSinglePreviewSide(deckPreviewSide(direction));
      if (reducedRef.current) {
        resetVisualMotion();
        onSelectRef.current(target.slug);
        return;
      }
      startTransition({
        targetSlug: target.slug,
        direction,
        outgoing,
        startOffset,
        duration: 300,
      });
    },
    [resetVisualMotion, startTransition],
  );

  const commitDirectionRef = useRef(commitDirection);
  commitDirectionRef.current = commitDirection;

  // Запуск rAF после того, как новая станция отрендерилась.
  useLayoutEffect(() => {
    if (!transition) return;
    if (transition.targetSlug !== currentModel.slug) return;
    if (startedTransitionId.current === transition.id) return;
    startedTransitionId.current = transition.id;
    const width = stageRef.current?.clientWidth || window.innerWidth || 1;
    transitionRef.current = transition;
    if (outgoingSlideRef.current) {
      outgoingSlideRef.current.style.transform = `translate3d(${transition.startOffset}px, 0, 0)`;
    }
    if (currentSlideRef.current) {
      currentSlideRef.current.style.transform = `translate3d(${transition.startIn}px, 0, 0)`;
      currentSlideRef.current.style.willChange = 'transform';
    }
    if (stageRef.current) stageRef.current.classList.add('is-sliding');
    for (const element of previewRefs.current.values()) element.style.opacity = '0';
    const startedAt = performance.now();
    const endOut = transition.direction === 'next' ? -width : width;
    const finish = () => {
      if (transitionRef.current !== transition) return;
      finishTransition();
    };
    const step = (now: number) => {
      if (transitionRef.current !== transition) return;
      const t = transition.duration <= 0 ? 1 : Math.min(1, (now - startedAt) / transition.duration);
      const eased = easeOutCubic(t);
      const out = transition.startOffset + (endOut - transition.startOffset) * eased;
      const inc = transition.startIn * (1 - eased);
      offsetRef.current = inc;
      if (outgoingSlideRef.current) {
        outgoingSlideRef.current.style.transform = `translate3d(${out}px, 0, 0)`;
      }
      if (currentSlideRef.current) {
        currentSlideRef.current.style.transform = `translate3d(${inc}px, 0, 0)`;
      }
      if (t < 1) {
        rafRef.current = window.requestAnimationFrame(step);
      } else {
        rafRef.current = null;
        offsetRef.current = 0;
        finish();
      }
    };
    rafRef.current = window.requestAnimationFrame(step);
    return () => {
      // cleanup при новом transition/unmount выполняется явно в cancelRaf/reset.
    };
  }, [transition, currentModel.slug, finishTransition]);

  // Внешний slug сменился без deck-перехода (Back/Forward, каталог, прямой URL).
  useEffect(() => {
    const active = transitionRef.current;
    if (active && active.targetSlug === currentModel.slug) {
      return;
    }
    // Если transition не относится к новой станции — сбрасываем визуальный остаток.
    if (transitionRef.current && transitionRef.current.targetSlug !== currentModel.slug) {
      resetVisualMotion();
      return;
    }
    if (!transitionRef.current && transition && transition.targetSlug !== currentModel.slug) {
      setTransition(null);
    }
    applyDragVisual(0, stageRef.current?.clientWidth || 1, true);
  }, [currentModel.slug, applyDragVisual, resetVisualMotion, transition]);

  // Внешняя смена станции (Back/Forward, каталог, прямой URL) возвращает
  // стандартную сторону единственного preview; внутренний переход сохраняет
  // сторону, соответствующую направлению свайпа/стрелки.
  useEffect(() => {
    if (previousSlugRef.current === currentSlug) return;
    previousSlugRef.current = currentSlug;
    const internal = internalNavRef.current;
    internalNavRef.current = false;
    const active = transitionRef.current;
    if (active && active.targetSlug === currentSlug) return;
    if (!internal) setSinglePreviewSide(null);
  }, [currentSlug]);

  useEffect(() => {
    return () => {
      cancelRaf();
      clearSuppressTimer();
      dragRef.current = null;
      transitionRef.current = null;
    };
  }, [cancelRaf, clearSuppressTimer]);

  const endDragCleanup = useCallback(
    (pointerId: number) => {
      const drag = dragRef.current;
      if (!drag) return;
      dragRef.current = null;
      const stage = stageRef.current;
      if (stage) {
        if (drag.captured && stage.hasPointerCapture?.(pointerId)) {
          try {
            stage.releasePointerCapture(pointerId);
          } catch {
            /* pointer уже отпущен */
          }
        }
        stage.classList.remove('is-dragging');
      }
    },
    [],
  );

  const cancelDragForSecondPointer = useCallback(() => {
    const drag = dragRef.current;
    if (!drag) return;
    const currentOffset = offsetRef.current;
    const wasHorizontal = drag.locked === 'horizontal';
    endDragCleanup(drag.pointerId);
    if (wasHorizontal) {
      suppressClickRef.current = true;
      scheduleSuppressReset();
      settleCancel(reducedRef.current ? 0 : currentOffset, reducedRef.current ? 0 : 210);
    }
  }, [endDragCleanup, scheduleSuppressReset, settleCancel]);

  // Второй палец/zoom вне stage (или на соседнем элементе) тоже отменяет drag.
  useEffect(() => {
    const onWindowPointerDown = (event: PointerEvent) => {
      const drag = dragRef.current;
      if (!drag || drag.pointerId === event.pointerId) return;
      const target = event.target as Node | null;
      if (target && stageRef.current?.contains(target)) return;
      cancelDragForSecondPointer();
    };
    window.addEventListener('pointerdown', onWindowPointerDown, true);
    return () => window.removeEventListener('pointerdown', onWindowPointerDown, true);
  }, [cancelDragForSecondPointer]);

  const onPointerDown = useCallback(
    (event: React.PointerEvent<HTMLDivElement>) => {
      const activeDrag = dragRef.current;
      if (activeDrag) {
        // Второй палец/повторный pointer во время уже начатого жеста отменяет
        // активный drag и возвращает карточку, не начиная новый жест.
        if (activeDrag.pointerId !== event.pointerId) {
          cancelDragForSecondPointer();
        }
        return;
      }
      if (event.pointerType === 'mouse' && event.button !== 0) return;
      if (event.isPrimary === false) return;
      const target = event.target as Element | null;
      if (target?.closest('button, a, input, select, textarea, [role="slider"], [data-no-drag], .player-volume')) {
        return;
      }
      if (event.pointerType === 'touch') {
        const margin = 24;
        if (event.clientX <= margin || event.clientX >= window.innerWidth - margin) return;
      }
      if (transitionRef.current || rafRef.current !== null) {
        cancelRaf();
        // Прерываем анимацию из текущей позиции без скачка.
        if (outgoingSlideRef.current) outgoingSlideRef.current.style.transform = '';
        if (stageRef.current) stageRef.current.classList.remove('is-sliding');
        setTransition(null);
        transitionRef.current = null;
      }
      dragRef.current = {
        pointerId: event.pointerId,
        startX: event.clientX,
        startY: event.clientY,
        startedAt: performance.now(),
        locked: 'none',
        offsetBase: offsetRef.current,
        lastX: event.clientX,
        lastT: performance.now(),
        velocity: 0,
        captured: false,
        target,
      };
    },
    [cancelDragForSecondPointer, cancelRaf],
  );

  const onPointerMove = useCallback(
    (event: React.PointerEvent<HTMLDivElement>) => {
      const drag = dragRef.current;
      if (!drag || drag.pointerId !== event.pointerId) return;
      const dx = event.clientX - drag.startX;
      const dy = event.clientY - drag.startY;
      if (drag.locked === 'none') {
        if (Math.max(Math.abs(dx), Math.abs(dy)) < 10) return;
        if (Math.abs(dx) >= 1.25 * Math.abs(dy) && Math.abs(dx) >= 8) {
          drag.locked = 'horizontal';
          if (neighborsRef.current.single) {
            setSinglePreviewSide(deckPreviewSide(dx < 0 ? 'next' : 'prev'));
          }
          const stage = stageRef.current;
          if (stage) {
            try {
              stage.setPointerCapture(event.pointerId);
              drag.captured = true;
            } catch {
              /* без capture */
            }
            stage.classList.add('is-dragging');
          }
        } else {
          drag.locked = 'vertical';
          return;
        }
      }
      if (drag.locked !== 'horizontal') return;
      if (event.cancelable) event.preventDefault();
      const now = performance.now();
      const dt = now - drag.lastT;
      if (dt > 0) {
        const instant = (event.clientX - drag.lastX) / dt;
        drag.velocity = drag.velocity * 0.4 + instant * 0.6;
        drag.lastX = event.clientX;
        drag.lastT = now;
      }
      const info = neighborsRef.current;
      const dir: DeckDirection = dx < 0 ? 'next' : 'prev';
      const target = dir === 'next' ? info.next : info.prev;
      const width = stageRef.current?.clientWidth || window.innerWidth || 1;
      if (reducedRef.current) {
        offsetRef.current = 0;
        return;
      }
      const raw = drag.offsetBase + dx;
      const hasTarget = info.canCycle && Boolean(target);
      const offset = hasTarget ? raw : raw * 0.14;
      applyDragVisual(offset, width, hasTarget);
    },
    [applyDragVisual],
  );

  const onPointerUp = useCallback(
    (event: React.PointerEvent<HTMLDivElement>) => {
      const drag = dragRef.current;
      if (!drag || drag.pointerId !== event.pointerId) return;
      const dx = event.clientX - drag.startX;
      const dy = event.clientY - drag.startY;
      const width = stageRef.current?.clientWidth || window.innerWidth || 1;
      const locked = drag.locked;
      const startOffset = drag.offsetBase;
      endDragCleanup(event.pointerId);
      if (locked !== 'horizontal') {
        return;
      }
      suppressClickRef.current = true;
      scheduleSuppressReset();
      const now = performance.now();
      const dt = Math.max(1, now - drag.startedAt);
      const idleMs = now - drag.lastT;
      const recentVelocity = idleMs > 140 || Math.abs(drag.velocity) < 0.05
        ? 0
        : drag.velocity;
      const moved = offsetRef.current - startOffset;
      const direction: DeckDirection = (reducedRef.current ? dx : moved) < 0 ? 'next' : 'prev';
      const info = neighborsRef.current;
      const target = direction === 'next' ? info.next : info.prev;
      const threshold = Math.max(48, width * 0.2);
      const flick =
        dt >= 40 &&
        Math.abs(recentVelocity) >= 0.55 &&
        Math.abs(moved) >= 30;
      const shouldCommit =
        !reducedRef.current
          ? info.canCycle && Boolean(target) && (Math.abs(moved) >= threshold || flick)
          : info.canCycle && Boolean(target) && (Math.abs(dx) >= threshold || (dt >= 40 && Math.abs(dx / dt) >= 0.55 && Math.abs(dx) >= 30));
      if (shouldCommit && target) {
        if (reducedRef.current) {
          offsetRef.current = 0;
          if (currentSlideRef.current) currentSlideRef.current.style.transform = '';
          resetPreviewStyles();
          internalNavRef.current = true;
          if (info.single) setSinglePreviewSide(deckPreviewSide(direction));
          onSelectRef.current(target.slug);
          return;
        }
        commitDirectionRef.current(direction, offsetRef.current);
        return;
      }
      if (reducedRef.current) {
        offsetRef.current = 0;
        if (currentSlideRef.current) currentSlideRef.current.style.transform = '';
        resetPreviewStyles();
        return;
      }
      settleCancel(offsetRef.current, 210);
      void dy;
    },
    [endDragCleanup, resetPreviewStyles, scheduleSuppressReset, settleCancel],
  );

  const onPointerCancel = useCallback(
    (event: React.PointerEvent<HTMLDivElement>) => {
      const drag = dragRef.current;
      if (!drag) return;
      if (drag.pointerId !== event.pointerId) {
        // pointercancel второго pointer (zoom/жест браузера) отменяет активный drag.
        cancelDragForSecondPointer();
        return;
      }
      const startOffset = drag.locked === 'horizontal' ? offsetRef.current : drag.offsetBase;
      const wasHorizontal = drag.locked === 'horizontal';
      endDragCleanup(event.pointerId);
      if (wasHorizontal) {
        suppressClickRef.current = true;
        scheduleSuppressReset();
        settleCancel(reducedRef.current ? 0 : startOffset, reducedRef.current ? 0 : 210);
      }
    },
    [cancelDragForSecondPointer, endDragCleanup, scheduleSuppressReset, settleCancel],
  );

  // Click после drag не активирует элементы под пальцем/курсором.
  const onClickCapture = useCallback((event: React.MouseEvent<HTMLDivElement>) => {
    if (!suppressClickRef.current) return;
    suppressClickRef.current = false;
    clearSuppressTimer();
    event.preventDefault();
    event.stopPropagation();
  }, [clearSuppressTimer]);

  // Клавиатура Left/Right вне полей и шторки использует тот же контроллер.
  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.defaultPrevented || event.altKey || event.ctrlKey || event.metaKey) return;
      if (event.key !== 'ArrowLeft' && event.key !== 'ArrowRight') return;
      const target = event.target as Element | null;
      if (
        target?.closest(
          'input, textarea, select, [contenteditable="true"], [role="slider"], .player-sheet, .player-volume, [data-no-deck-keys]',
        )
      ) {
        return;
      }
      if (sheetOpenRef.current) return;
      if (!neighborsRef.current.canCycle) return;
      event.preventDefault();
      commitDirectionRef.current(event.key === 'ArrowLeft' ? 'prev' : 'next');
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, []);

  // Resize/orientation/background: отменить незавершённый drag/transition.
  useEffect(() => {
    const onCancelVisual = () => {
      const drag = dragRef.current;
      if (drag) {
        endDragCleanup(drag.pointerId);
      }
      if (transitionRef.current || rafRef.current !== null || offsetRef.current !== 0) {
        resetVisualMotion();
      }
    };
    const onVisibility = () => {
      if (document.visibilityState === 'hidden') onCancelVisual();
    };
    const onBlur = () => {
      if (dragRef.current) onCancelVisual();
    };
    window.addEventListener('resize', onCancelVisual);
    window.addEventListener('orientationchange', onCancelVisual);
    window.addEventListener('blur', onBlur);
    document.addEventListener('visibilitychange', onVisibility);
    return () => {
      window.removeEventListener('resize', onCancelVisual);
      window.removeEventListener('orientationchange', onCancelVisual);
      window.removeEventListener('blur', onBlur);
      document.removeEventListener('visibilitychange', onVisibility);
    };
  }, [endDragCleanup, resetVisualMotion]);

  return (
    <div
      className="player-deck"
      data-can-cycle={neighbors.canCycle ? 'true' : 'false'}
      data-reduced-motion={reducedMotion ? '1' : '0'}
    >
      {neighbors.canCycle && (
        <button
          type="button"
          className="player-deck__arrow player-deck__arrow--prev"
          aria-label="Предыдущая станция"
          title="Предыдущая станция"
          onClick={() => commitDirection('prev')}
        >
          <ChevronLeft size={22} aria-hidden="true" />
        </button>
      )}

      <div
        className="player-deck__stage"
        ref={stageRef}
        onPointerDown={onPointerDown}
        onPointerMove={onPointerMove}
        onPointerUp={onPointerUp}
        onPointerCancel={onPointerCancel}
        onClickCapture={onClickCapture}
      >
        <div className="player-deck__slide player-deck__slide--current" ref={currentSlideRef}>
          <PlayerHeroCard model={currentModel} audio={audio} interactive />
        </div>

        {transition && (
          <div
            className="player-deck__slide player-deck__slide--outgoing"
            ref={outgoingSlideRef}
            key={`out-${transition.id}`}
          >
            <PlayerHeroCard model={transition.outgoing} interactive={false} outgoing />
          </div>
        )}

        {neighbors.previews.map((preview) => {
          const isSingle = neighbors.single;
          const effectiveSide = isSingle ? (singlePreviewSide ?? preview.side) : preview.side;
          const refKey = isSingle ? 'single' : preview.side;
          return (
            <div
              key={`${refKey}-${preview.station.slug}`}
              className={`player-deck__preview player-deck__preview--${effectiveSide} ${
                isSingle ? `player-deck__preview--single player-deck__preview--single-${effectiveSide}` : ''
              }`.trim()}
              data-no-drag
              data-preview-slug={preview.station.slug}
              aria-hidden="true"
              ref={(element) => {
                if (element) previewRefs.current.set(refKey, element);
                else previewRefs.current.delete(refKey);
              }}
              onClick={() => {
                if (suppressClickRef.current) return;
                commitDirection(effectiveSide === 'left' ? 'prev' : 'next');
              }}
            >
              <StationLogo
                icon={preview.station.icon}
                color={preview.station.color}
                size={44}
              />
              <span className="player-deck__preview-name">{preview.station.name}</span>
              <span className="player-deck__preview-status">
                {previewStatus(preview.station)}
              </span>
            </div>
          );
        })}
      </div>

      {neighbors.canCycle && (
        <button
          type="button"
          className="player-deck__arrow player-deck__arrow--next"
          aria-label="Следующая станция"
          title="Следующая станция"
          onClick={() => commitDirection('next')}
        >
          <ChevronRight size={22} aria-hidden="true" />
        </button>
      )}
    </div>
  );
}
