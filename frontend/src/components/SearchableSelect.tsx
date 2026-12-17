import { useEffect, useId, useMemo, useRef, useState } from 'react';
import type { CSSProperties, KeyboardEvent as ReactKeyboardEvent, ReactNode } from 'react';
import { createPortal } from 'react-dom';
import { Check, Search } from 'lucide-react';

/** Порог, начиная с которого динамический список получает поиск. */
export const SEARCHABLE_SELECT_THRESHOLD = 15;

export interface SearchableOption {
  value: string;
  label: string;
  aliases?: string[];
  disabled?: boolean;
}

export interface SearchableSelectProps {
  label: string;
  value: string;
  onChange: (value: string) => void;
  options: SearchableOption[];
  id?: string;
  hint?: ReactNode;
  error?: string | null;
  disabled?: boolean;
  readOnly?: boolean;
  hideLabel?: boolean;
  selectClassName?: string;
  alwaysSearchable?: boolean;
  searchThreshold?: number;
  searchPlaceholder?: string;
  searchLabel?: string;
  emptyLabel?: string;
  placeholder?: string;
  loading?: boolean;
  loadingLabel?: string;
}

function normalizedTokens(query: string): string[] {
  return query
    .normalize('NFKC')
    .toLocaleLowerCase()
    .trim()
    .split(/\s+/u)
    .filter(Boolean);
}

function optionHaystack(option: { label: string; value: string; aliases?: string[] }): string {
  return [option.label, option.value, ...(option.aliases ?? [])]
    .filter(Boolean)
    .join(' ')
    .normalize('NFKC')
    .toLocaleLowerCase();
}

export function matchesSearchQuery(parts: string[], query: string): boolean {
  const tokens = normalizedTokens(query);
  if (tokens.length === 0) return true;
  const haystack = parts
    .filter(Boolean)
    .join(' ')
    .normalize('NFKC')
    .toLocaleLowerCase();
  return tokens.every((token) => haystack.includes(token));
}

export function buildSearchIndex(
  options: Array<{ label: string; value: string; aliases?: string[] }>,
): string[] {
  return options.map(optionHaystack);
}

export function filterSearchOptions<T extends { label: string; value: string; aliases?: string[] }>(
  options: T[],
  query: string,
  index?: string[],
): T[] {
  const tokens = normalizedTokens(query);
  if (tokens.length === 0) return options;
  return options.filter((option, optionIndex) => {
    const haystack = index?.[optionIndex] ?? optionHaystack(option);
    return tokens.every((token) => haystack.includes(token));
  });
}

export function isSearchableSelectEnabled(
  optionCount: number,
  alwaysSearchable = false,
  threshold = SEARCHABLE_SELECT_THRESHOLD,
): boolean {
  return alwaysSearchable || optionCount >= threshold;
}

export function isCoarsePointer(): boolean {
  return (
    typeof window !== 'undefined' &&
    typeof window.matchMedia === 'function' &&
    window.matchMedia('(pointer: coarse)').matches
  );
}

interface PopupPosition {
  top?: number;
  bottom?: number;
  left: number;
  width: number;
  maxHeight: number;
  placement: 'above' | 'below';
}

const POPUP_MAX_HEIGHT = 340;
const POPUP_MARGIN = 8;
const POPUP_GAP = 6;

function computePopupPosition(anchor: HTMLElement): PopupPosition {
  const rect = anchor.getBoundingClientRect();
  const viewportWidth = window.innerWidth;
  const visual = window.visualViewport;
  const viewTop = visual?.offsetTop ?? 0;
  const viewBottom = visual ? visual.offsetTop + visual.height : window.innerHeight;
  const availableWidth = Math.max(120, viewportWidth - POPUP_MARGIN * 2);
  const width = Math.min(Math.max(rect.width, 220), availableWidth);
  const left = Math.max(
    POPUP_MARGIN,
    Math.min(rect.left, Math.max(POPUP_MARGIN, viewportWidth - width - POPUP_MARGIN)),
  );
  const belowTop = rect.bottom + POPUP_GAP;
  const aboveBottom = rect.top - POPUP_GAP;
  const spaceBelow = Math.max(0, viewBottom - POPUP_MARGIN - belowTop);
  const spaceAbove = Math.max(0, aboveBottom - (viewTop + POPUP_MARGIN));
  const placeAbove =
    spaceBelow < Math.min(200, POPUP_MAX_HEIGHT) && spaceAbove > spaceBelow;
  if (placeAbove) {
    const maxHeight = Math.max(88, Math.min(POPUP_MAX_HEIGHT, spaceAbove));
    return {
      bottom: Math.max(0, window.innerHeight - rect.top + POPUP_GAP),
      left,
      width,
      maxHeight,
      placement: 'above',
    };
  }
  const maxHeight = Math.max(88, Math.min(POPUP_MAX_HEIGHT, spaceBelow));
  return {
    top: belowTop,
    left,
    width,
    maxHeight,
    placement: 'below',
  };
}

const FOCUSABLE_SELECTOR = [
  'a[href]',
  'button:not([disabled])',
  'input:not([disabled]):not([type="hidden"]):not([type="file"]):not(.visually-hidden)',
  'select:not([disabled])',
  'textarea:not([disabled])',
  '[contenteditable="true"]',
  '[tabindex]:not([tabindex="-1"])',
].join(', ');

function focusableElements(scope: ParentNode): HTMLElement[] {
  return Array.from(scope.querySelectorAll<HTMLElement>(FOCUSABLE_SELECTOR)).filter(
    (element) =>
      element.getAttribute('aria-hidden') !== 'true' &&
      element.tabIndex >= 0 &&
      element.getClientRects().length > 0 &&
      !element.closest('[data-searchable-popup="true"]'),
  );
}

/**
 * Единый поисковый селектор (combobox/listbox).
 * Короткие статические списки (< 15 опций) остаются обычным <select>,
 * длинные наборы и timezone (alwaysSearchable) получают поиск в открытом списке.
 */
export function SearchableSelect({
  label,
  value,
  onChange,
  options,
  id,
  hint,
  error,
  disabled = false,
  readOnly = false,
  hideLabel = false,
  selectClassName = '',
  alwaysSearchable = false,
  searchThreshold = SEARCHABLE_SELECT_THRESHOLD,
  searchPlaceholder = 'Поиск…',
  searchLabel,
  emptyLabel = 'Ничего не найдено',
  placeholder,
  loading = false,
  loadingLabel = 'Загрузка…',
}: SearchableSelectProps) {
  const generatedId = useId();
  const fieldId = id ?? generatedId;
  const labelId = `${fieldId}-label`;
  const listboxId = `${fieldId}-listbox`;
  const searchable = isSearchableSelectEnabled(options.length, alwaysSearchable, searchThreshold);
  const inactive = disabled || readOnly;

  const [open, setOpen] = useState(false);
  const [query, setQuery] = useState('');
  const [activeIndex, setActiveIndex] = useState(-1);
  const [position, setPosition] = useState<PopupPosition | null>(null);
  const [focusSearchOnOpen, setFocusSearchOnOpen] = useState(false);
  const triggerRef = useRef<HTMLButtonElement | null>(null);
  const inputRef = useRef<HTMLInputElement | null>(null);
  const listRef = useRef<HTMLDivElement | null>(null);
  const composingRef = useRef(false);

  const searchIndex = useMemo(() => buildSearchIndex(options), [options]);
  const filtered = useMemo(
    () => filterSearchOptions(options, query, searchIndex),
    [options, searchIndex, query],
  );
  const selectedOption = useMemo(
    () => options.find((option) => option.value === value),
    [options, value],
  );
  const selectedLabel = selectedOption?.label ?? placeholder ?? value;
  const resolvedActiveIndex =
    activeIndex >= 0 && activeIndex < filtered.length ? activeIndex : -1;
  const activeOption = resolvedActiveIndex >= 0 ? filtered[resolvedActiveIndex] : undefined;
  const activeOptionId =
    resolvedActiveIndex >= 0 ? `${fieldId}-option-${resolvedActiveIndex}` : undefined;

  const firstEnabledIndex = (list: SearchableOption[]): number =>
    list.findIndex((option) => !option.disabled);
  const lastEnabledIndex = (list: SearchableOption[]): number => {
    for (let index = list.length - 1; index >= 0; index -= 1) {
      if (!list[index]?.disabled) return index;
    }
    return -1;
  };

  const closeMenu = (restoreFocus: boolean) => {
    setOpen(false);
    setPosition(null);
    setQuery('');
    setActiveIndex(-1);
    if (restoreFocus) triggerRef.current?.focus({ preventScroll: true });
  };

  const openMenu = (
    initialQuery = '',
    navigation: 'none' | 'down' | 'up' = 'none',
  ) => {
    if (inactive) return;
    const anchor = triggerRef.current;
    if (!anchor) return;
    const nextFiltered = filterSearchOptions(options, initialQuery, searchIndex);
    const selectedIndex = nextFiltered.findIndex(
      (option) => option.value === value && !option.disabled,
    );
    let nextActive = selectedIndex;
    if (nextActive < 0) {
      if (navigation === 'up') nextActive = lastEnabledIndex(nextFiltered);
      else if (navigation === 'down' || initialQuery.trim()) nextActive = firstEnabledIndex(nextFiltered);
    }
    setQuery(initialQuery);
    setActiveIndex(nextActive);
    setPosition(computePopupPosition(anchor));
    const pointerIsCoarse = isCoarsePointer();
    setFocusSearchOnOpen(
      !pointerIsCoarse || navigation !== 'none' || initialQuery.length > 0,
    );
    setOpen(true);
  };

  const selectOption = (option: SearchableOption) => {
    if (option.disabled) return;
    const changed = option.value !== value;
    closeMenu(true);
    if (changed) onChange(option.value);
  };

  const handleQueryChange = (nextQuery: string) => {
    setQuery(nextQuery);
    const nextFiltered = filterSearchOptions(options, nextQuery, searchIndex);
    const selectedIndex = nextFiltered.findIndex(
      (option) => option.value === value && !option.disabled,
    );
    if (nextQuery.trim() === '') {
      setActiveIndex(selectedIndex);
    } else {
      setActiveIndex(firstEnabledIndex(nextFiltered));
    }
  };

  const moveActive = (direction: 1 | -1) => {
    if (filtered.length === 0) {
      setActiveIndex(-1);
      return;
    }
    let index = resolvedActiveIndex;
    if (index === -1) index = direction > 0 ? -1 : 0;
    for (let step = 0; step < filtered.length; step += 1) {
      index = (index + direction + filtered.length) % filtered.length;
      const option = filtered[index];
      if (option && !option.disabled) {
        setActiveIndex(index);
        return;
      }
    }
    setActiveIndex(-1);
  };

  const handleListKeyDown = (event: ReactKeyboardEvent<HTMLElement>): boolean => {
    if (event.nativeEvent.isComposing || composingRef.current) return false;
    switch (event.key) {
      case 'ArrowDown':
        event.preventDefault();
        moveActive(1);
        return true;
      case 'ArrowUp':
        event.preventDefault();
        moveActive(-1);
        return true;
      case 'Home':
        event.preventDefault();
        setActiveIndex(firstEnabledIndex(filtered));
        return true;
      case 'End':
        event.preventDefault();
        setActiveIndex(lastEnabledIndex(filtered));
        return true;
      case 'Enter':
        event.preventDefault();
        if (activeOption && !activeOption.disabled) selectOption(activeOption);
        return true;
      case 'Escape':
        event.preventDefault();
        event.stopPropagation();
        closeMenu(true);
        return true;
      default:
        return false;
    }
  };

  const handleTriggerKeyDown = (event: ReactKeyboardEvent<HTMLButtonElement>) => {
    if (inactive) return;
    if (open) {
      if (handleListKeyDown(event)) return;
      if (
        !event.nativeEvent.isComposing &&
        !composingRef.current &&
        event.key.length === 1 &&
        event.key !== ' ' &&
        !event.ctrlKey &&
        !event.metaKey &&
        !event.altKey
      ) {
        event.preventDefault();
        setFocusSearchOnOpen(true);
        handleQueryChange(query + event.key);
      }
      return;
    }
    if (event.nativeEvent.isComposing || composingRef.current) return;
    if (event.key === 'ArrowDown') {
      event.preventDefault();
      openMenu('', 'down');
      return;
    }
    if (event.key === 'ArrowUp') {
      event.preventDefault();
      openMenu('', 'up');
      return;
    }
    if (event.key === 'Enter' || event.key === ' ') {
      event.preventDefault();
      openMenu();
      return;
    }
    if (
      event.key.length === 1 &&
      event.key !== ' ' &&
      !event.ctrlKey &&
      !event.metaKey &&
      !event.altKey
    ) {
      event.preventDefault();
      openMenu(event.key);
    }
  };

  useEffect(() => {
    if (!open || !focusSearchOnOpen) return;
    const input = inputRef.current;
    if (!input) return;
    input.focus({ preventScroll: true });
    setFocusSearchOnOpen(false);
  }, [open, focusSearchOnOpen]);

  useEffect(() => {
    if (!open) return;
    let frame = 0;
    const updatePosition = () => {
      if (frame) return;
      frame = window.requestAnimationFrame(() => {
        frame = 0;
        const anchor = triggerRef.current;
        if (anchor) setPosition(computePopupPosition(anchor));
      });
    };
    const onPointerDown = (event: PointerEvent) => {
      const target = event.target as Node | null;
      if (!target) return;
      if (triggerRef.current?.contains(target)) return;
      if ((target instanceof Element ? target : target.parentElement)?.closest('[data-searchable-popup="true"]')) {
        return;
      }
      closeMenu(false);
    };
    const onWindowKeyDown = (event: KeyboardEvent) => {
      if (event.isComposing) return;
      if (event.key === 'Escape') {
        event.preventDefault();
        event.stopPropagation();
        closeMenu(true);
        return;
      }
      if (event.key !== 'Tab') return;
      const anchor = triggerRef.current;
      if (!anchor) return;
      event.preventDefault();
      event.stopPropagation();
      setOpen(false);
      setPosition(null);
      setQuery('');
      setActiveIndex(-1);
      const modal = anchor.closest<HTMLElement>('.modal__panel');
      const scope: ParentNode = modal ?? document;
      const focusables = focusableElements(scope);
      const currentIndex = focusables.indexOf(anchor);
      let next: HTMLElement | undefined;
      if (currentIndex >= 0) {
        if (event.shiftKey) {
          next =
            focusables[currentIndex - 1] ??
            (modal ? focusables[focusables.length - 1] : undefined);
        } else {
          next =
            focusables[currentIndex + 1] ??
            (modal ? focusables[0] : undefined);
        }
      } else {
        next = event.shiftKey ? focusables[focusables.length - 1] : focusables[0];
      }
      if (next) {
        next.focus({ preventScroll: false });
      } else {
        anchor.focus({ preventScroll: true });
      }
    };
    const vv = window.visualViewport;
    window.addEventListener('resize', updatePosition);
    window.addEventListener('scroll', updatePosition, true);
    document.addEventListener('pointerdown', onPointerDown, true);
    window.addEventListener('keydown', onWindowKeyDown, true);
    vv?.addEventListener('resize', updatePosition);
    vv?.addEventListener('scroll', updatePosition);
    return () => {
      if (frame) window.cancelAnimationFrame(frame);
      window.removeEventListener('resize', updatePosition);
      window.removeEventListener('scroll', updatePosition, true);
      document.removeEventListener('pointerdown', onPointerDown, true);
      window.removeEventListener('keydown', onWindowKeyDown, true);
      vv?.removeEventListener('resize', updatePosition);
      vv?.removeEventListener('scroll', updatePosition);
    };
    // closeMenu uses only setters and refs; the effect intentionally binds once per open.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open]);

  useEffect(() => {
    if (!open || resolvedActiveIndex < 0) return;
    const list = listRef.current;
    if (!list) return;
    const option = list.querySelector<HTMLElement>(
      `[data-option-index="${resolvedActiveIndex}"]`,
    );
    if (!option) return;
    const listRect = list.getBoundingClientRect();
    const optionRect = option.getBoundingClientRect();
    if (optionRect.top < listRect.top) {
      list.scrollTop -= listRect.top - optionRect.top;
    } else if (optionRect.bottom > listRect.bottom) {
      list.scrollTop += optionRect.bottom - listRect.bottom;
    }
  }, [open, resolvedActiveIndex]);

  if (!searchable) {
    return (
      <div className={`field ${error ? 'field--error' : ''}`.trim()}>
        <label
          className={hideLabel ? 'visually-hidden' : 'field__label'}
          htmlFor={fieldId}
        >
          {label}
        </label>
        <select
          id={fieldId}
          className={`select ${error ? 'input--error' : ''} ${selectClassName}`.trim()}
          value={value}
          disabled={inactive}
          onChange={(event) => onChange(event.target.value)}
        >
          {options.map((option) => (
            <option key={option.value} value={option.value} disabled={option.disabled}>
              {option.label}
            </option>
          ))}
        </select>
        {error ? (
          <span className="field__error" role="alert">
            {error}
          </span>
        ) : hint ? (
          <span className="field__hint">{hint}</span>
        ) : null}
      </div>
    );
  }

  const popupStyle: CSSProperties | undefined = position
    ? {
        top: position.top,
        bottom: position.bottom,
        left: position.left,
        width: position.width,
        maxHeight: position.maxHeight,
      }
    : undefined;

  return (
    <div className={`field ${error ? 'field--error' : ''}`.trim()}>
      <label
        id={labelId}
        className={hideLabel ? 'visually-hidden' : 'field__label'}
        htmlFor={fieldId}
      >
        {label}
      </label>
      <button
        ref={triggerRef}
        id={fieldId}
        type="button"
        role="combobox"
        className={`select searchable-select__trigger ${error ? 'input--error' : ''} ${selectClassName}`.trim()}
        aria-labelledby={labelId}
        aria-haspopup="listbox"
        aria-expanded={open}
        aria-controls={open ? listboxId : undefined}
        aria-activedescendant={open ? activeOptionId : undefined}
        disabled={inactive}
        onClick={() => {
          if (inactive) return;
          if (open) closeMenu(false);
          else openMenu();
        }}
        onKeyDown={handleTriggerKeyDown}
      >
        <span className="searchable-select__value">{selectedLabel}</span>
      </button>
      {error ? (
        <span className="field__error" role="alert">
          {error}
        </span>
      ) : hint ? (
        <span className="field__hint">{hint}</span>
      ) : null}
      {open &&
        position &&
        createPortal(
          <div
            className="searchable-select__popup"
            data-searchable-popup="true"
            data-placement={position.placement}
            style={popupStyle}
          >
            <div className="searchable-select__search">
              <Search size={15} aria-hidden="true" />
              <input
                ref={inputRef}
                type="search"
                value={query}
                placeholder={searchPlaceholder}
                aria-label={searchLabel ?? `Поиск: ${label}`}
                aria-autocomplete="list"
                aria-controls={listboxId}
                aria-activedescendant={activeOptionId}
                autoComplete="off"
                spellCheck={false}
                onChange={(event) => handleQueryChange(event.target.value)}
                onKeyDown={(event) => {
                  handleListKeyDown(event);
                }}
                onCompositionStart={() => {
                  composingRef.current = true;
                }}
                onCompositionEnd={() => {
                  composingRef.current = false;
                }}
              />
            </div>
            <div
              ref={listRef}
              className="searchable-select__list"
              id={listboxId}
              role="listbox"
              aria-labelledby={labelId}
            >
              {loading ? (
                <div className="searchable-select__empty" role="status">
                  {loadingLabel}
                </div>
              ) : filtered.length === 0 ? (
                <div className="searchable-select__empty" role="status">
                  {emptyLabel}
                </div>
              ) : (
                filtered.map((option, index) => {
                  const active = index === resolvedActiveIndex;
                  const selected = option.value === value;
                  return (
                    <div
                      key={option.value}
                      id={`${fieldId}-option-${index}`}
                      data-option-index={index}
                      role="option"
                      aria-selected={selected}
                      aria-disabled={option.disabled || undefined}
                      className={`searchable-select__option ${active ? 'is-active' : ''} ${
                        selected ? 'is-selected' : ''
                      } ${option.disabled ? 'is-disabled' : ''}`.trim()}
                      title={option.label}
                      onPointerDown={(event) => {
                        if (event.pointerType === 'mouse') event.preventDefault();
                      }}
                      onPointerEnter={() => {
                        if (!option.disabled) setActiveIndex(index);
                      }}
                      onClick={() => selectOption(option)}
                    >
                      <span className="searchable-select__option-label">{option.label}</span>
                      {selected && <Check size={14} aria-hidden="true" />}
                    </div>
                  );
                })
              )}
            </div>
          </div>,
          document.body,
        )}
    </div>
  );
}
