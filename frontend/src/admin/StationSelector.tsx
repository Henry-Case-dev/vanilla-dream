import { useEffect, useId, useMemo, useRef, useState } from 'react';
import type { KeyboardEvent as ReactKeyboardEvent } from 'react';
import { createPortal } from 'react-dom';
import { Check, ChevronDown, ChevronUp, Plus, Radio, Search } from 'lucide-react';
import { isCoarsePointer, matchesSearchQuery } from '../components/SearchableSelect';
import { StationLogo } from '../components/StationLogo';
import { describeStationStatus, statusDotClass } from '../lib/status';
import { stationUrl } from '../lib/routes';
import type { StationStatus, StationSummary } from '../lib/types';

interface StationSelectorProps {
  stations: StationSummary[];
  currentSlug: string | null;
  currentStatus?: StationStatus;
  currentReason?: string | null;
  loading?: boolean;
  canCreate: boolean;
  onSelect: (slug: string) => void;
  onAllStations: () => void;
  onCreate: () => void;
}

const MENU_WIDTH = 304;

export function StationSelector({
  stations,
  currentSlug,
  currentStatus,
  currentReason,
  loading = false,
  canCreate,
  onSelect,
  onAllStations,
  onCreate,
}: StationSelectorProps) {
  const [open, setOpen] = useState(false);
  const [query, setQuery] = useState('');
  const [activeIndex, setActiveIndex] = useState(-1);
  const [position, setPosition] = useState<{
    top: number;
    left: number;
    width: number;
    maxHeight: number;
  } | null>(null);
  const listboxId = useId();
  const triggerRef = useRef<HTMLButtonElement | null>(null);
  const menuRef = useRef<HTMLDivElement | null>(null);
  const searchRef = useRef<HTMLInputElement | null>(null);

  const current = currentSlug
    ? stations.find((station) => station.slug === currentSlug) ?? null
    : null;
  const currentStatusValue = currentStatus ??
    current?.status ??
    (current?.desired === 'stopped' ? 'off' : current?.desired === 'playing' ? 'on_air' : undefined);
  const statusView = describeStationStatus(currentStatusValue, currentReason);

  const filterStations = (value: string) => {
    if (!value.trim()) return stations;
    return stations.filter((station) =>
      matchesSearchQuery([station.name, station.slug], value),
    );
  };

  const filtered = useMemo(
    () => filterStations(query),
    // filterStations closes over stations; the explicit dependencies keep filtering local.
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [stations, query],
  );
  const resolvedActiveIndex =
    activeIndex >= 0 && activeIndex < filtered.length ? activeIndex : -1;
  const activeOptionId =
    resolvedActiveIndex >= 0 ? `${listboxId}-opt-${resolvedActiveIndex}` : undefined;

  const close = () => {
    setOpen(false);
    setPosition(null);
    setQuery('');
    setActiveIndex(-1);
  };

  const openMenu = (initialQuery = '') => {
    const rect = triggerRef.current?.getBoundingClientRect();
    if (!rect) return;
    const width = Math.min(Math.max(rect.width, MENU_WIDTH), window.innerWidth - 16);
    const estimatedHeight = Math.min(430, window.innerHeight - 16);
    const below = rect.bottom + 6;
    const top =
      below + estimatedHeight > window.innerHeight
        ? Math.max(8, window.innerHeight - estimatedHeight - 8)
        : below;
    setPosition({
      top,
      left: Math.max(8, Math.min(rect.left, window.innerWidth - width - 8)),
      width,
      maxHeight: Math.max(160, window.innerHeight - top - 8),
    });
    const nextFiltered = filterStations(initialQuery);
    const currentIndex = nextFiltered.findIndex((station) => station.slug === currentSlug);
    setQuery(initialQuery);
    setActiveIndex(currentIndex >= 0 ? currentIndex : nextFiltered.length > 0 ? 0 : -1);
    setOpen(true);
  };

  const updateQuery = (value: string) => {
    setQuery(value);
    const nextFiltered = filterStations(value);
    const currentIndex = nextFiltered.findIndex((station) => station.slug === currentSlug);
    setActiveIndex(currentIndex >= 0 ? currentIndex : nextFiltered.length > 0 ? 0 : -1);
  };

  const moveActive = (direction: 1 | -1) => {
    if (filtered.length === 0) {
      setActiveIndex(-1);
      return;
    }
    let index = resolvedActiveIndex;
    if (index === -1) index = direction > 0 ? -1 : 0;
    setActiveIndex((index + direction + filtered.length) % filtered.length);
  };

  const activateStation = (station: StationSummary) => {
    close();
    if (station.slug !== currentSlug) onSelect(station.slug);
  };

  const handleMenuKeyDown = (event: ReactKeyboardEvent<HTMLElement>): boolean => {
    if (event.nativeEvent.isComposing) return false;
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
        setActiveIndex(filtered.length > 0 ? 0 : -1);
        return true;
      case 'End':
        event.preventDefault();
        setActiveIndex(filtered.length > 0 ? filtered.length - 1 : -1);
        return true;
      case 'Enter': {
        event.preventDefault();
        const station = resolvedActiveIndex >= 0 ? filtered[resolvedActiveIndex] : undefined;
        if (station) activateStation(station);
        return true;
      }
      default:
        return false;
    }
  };

  useEffect(() => {
    if (!open) return;
    if (stations.length > 5 && !isCoarsePointer()) {
      searchRef.current?.focus({ preventScroll: true });
    }
  }, [open, stations.length]);

  useEffect(() => {
    if (!open || resolvedActiveIndex < 0) return;
    const list = menuRef.current?.querySelector<HTMLElement>('.station-menu__list');
    if (!list) return;
    const item = list.querySelector<HTMLElement>(
      `[data-option-index="${resolvedActiveIndex}"]`,
    );
    if (!item) return;
    const listRect = list.getBoundingClientRect();
    const itemRect = item.getBoundingClientRect();
    if (itemRect.top < listRect.top) list.scrollTop -= listRect.top - itemRect.top;
    else if (itemRect.bottom > listRect.bottom) list.scrollTop += itemRect.bottom - listRect.bottom;
  }, [open, resolvedActiveIndex]);

  useEffect(() => {
    if (!open) return;
    const onPointerDown = (event: MouseEvent | TouchEvent) => {
      const target = event.target as Node;
      if (triggerRef.current?.contains(target)) return;
      if (menuRef.current?.contains(target)) return;
      close();
    };
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key !== 'Escape') return;
      event.preventDefault();
      event.stopPropagation();
      close();
      triggerRef.current?.focus();
    };
    const onResize = () => close();
    document.addEventListener('mousedown', onPointerDown);
    document.addEventListener('touchstart', onPointerDown);
    document.addEventListener('keydown', onKeyDown);
    window.addEventListener('resize', onResize);
    return () => {
      document.removeEventListener('mousedown', onPointerDown);
      document.removeEventListener('touchstart', onPointerDown);
      document.removeEventListener('keydown', onKeyDown);
      window.removeEventListener('resize', onResize);
    };
  }, [open]);

  return (
    <div className="station-selector">
      <button
        ref={triggerRef}
        type="button"
        className={`station-selector__trigger ${open ? 'is-open' : ''}`.trim()}
        aria-haspopup="listbox"
        aria-expanded={open}
        aria-controls={open ? listboxId : undefined}
        aria-activedescendant={open ? activeOptionId : undefined}
        aria-label={current ? `Текущая станция: ${current.name}` : 'Выберите радио'}
        onClick={() => (open ? close() : openMenu())}
        onKeyDown={(event) => {
          if (open) {
            if (handleMenuKeyDown(event)) return;
            if (
              event.key.length === 1 &&
              event.key !== ' ' &&
              !event.ctrlKey &&
              !event.metaKey &&
              !event.altKey
            ) {
              event.preventDefault();
              if (stations.length > 5) searchRef.current?.focus({ preventScroll: true });
              updateQuery(query + event.key);
            }
            return;
          }
          if (event.nativeEvent.isComposing) return;
          if (
            event.key === 'ArrowDown' ||
            event.key === 'ArrowUp' ||
            event.key === 'Enter' ||
            event.key === ' '
          ) {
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
        }}
      >
        {current ? (
          <StationLogo icon={current.icon} color={current.color} size={32} />
        ) : (
          <span className="station-selector__empty-icon" aria-hidden="true">
            <Radio size={18} />
          </span>
        )}
        <span className="station-selector__text">
          <span className="station-selector__name" title={current?.name ?? undefined}>
            {loading && !current ? 'Загрузка…' : current ? current.name : 'Выберите радио'}
          </span>
          {current && (
            <span className="station-selector__status" title={statusView.detail}>
              <span className={`dot ${statusDotClass(statusView.tone)}`} aria-hidden="true" />
              {statusView.shortLabel}
            </span>
          )}
        </span>
        {open ? <ChevronUp size={16} aria-hidden="true" /> : <ChevronDown size={16} aria-hidden="true" />}
      </button>

      {open &&
        position &&
        createPortal(
          <div
            ref={menuRef}
            className="station-menu"
            role="dialog"
            aria-label="Выбор радиостанции"
            style={{
              top: position.top,
              left: position.left,
              width: position.width,
              maxHeight: position.maxHeight,
            }}
          >
            {stations.length > 5 && (
              <div className="station-menu__search">
                <Search size={15} aria-hidden="true" />
                <input
                  ref={searchRef}
                  type="search"
                  value={query}
                  placeholder="Поиск по названию или адресу"
                  aria-label="Поиск радиостанции"
                  aria-autocomplete="list"
                  aria-controls={listboxId}
                  aria-activedescendant={activeOptionId}
                  onChange={(event) => updateQuery(event.target.value)}
                  onKeyDown={(event) => {
                    handleMenuKeyDown(event);
                  }}
                />
              </div>
            )}
            <div
              className="station-menu__list"
              id={listboxId}
              role="listbox"
              aria-label="Доступные радиостанции"
            >
              {filtered.length === 0 ? (
                <p className="station-menu__empty">
                  {stations.length === 0 ? 'Нет доступных станций' : 'Ничего не найдено'}
                </p>
              ) : (
                filtered.map((station, index) => {
                  const active = station.slug === currentSlug;
                  const highlighted = index === resolvedActiveIndex;
                  const itemStatus = active && currentStatusValue
                    ? statusView
                    : describeStationStatus(
                        station.status ?? (station.desired === 'stopped' ? 'off' : station.desired === 'playing' ? 'on_air' : 'unknown'),
                        null,
                      );
                  return (
                    <a
                      key={station.slug}
                      id={`${listboxId}-opt-${index}`}
                      data-option-index={index}
                      role="option"
                      aria-selected={active}
                      href={stationUrl(station.slug)}
                      className={`station-menu__item ${active ? 'is-active' : ''} ${
                        highlighted ? 'is-highlighted' : ''
                      }`.trim()}
                      onClick={(event) => {
                        if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey || event.button !== 0) {
                          close();
                          return;
                        }
                        event.preventDefault();
                        close();
                        if (!active) onSelect(station.slug);
                      }}
                    >
                      <StationLogo icon={station.icon} color={station.color} size={34} />
                      <span className="station-menu__item-text">
                        <span className="station-menu__item-name" title={station.name}>
                          {station.name}
                        </span>
                        <span className="station-menu__item-status" title={itemStatus.detail}>
                          <span className={`dot ${statusDotClass(itemStatus.tone)}`} aria-hidden="true" />
                          {itemStatus.shortLabel}
                        </span>
                      </span>
                      {active && <Check size={16} aria-hidden="true" className="station-menu__check" />}
                    </a>
                  );
                })
              )}
            </div>
            <div className="station-menu__footer">
              <button
                type="button"
                className="station-menu__action"
                onClick={() => {
                  close();
                  onAllStations();
                }}
              >
                Все станции
              </button>
              {canCreate && (
                <button
                  type="button"
                  className="station-menu__action station-menu__action--accent"
                  onClick={() => {
                    close();
                    onCreate();
                  }}
                >
                  <Plus size={14} aria-hidden="true" />
                  Создать радио
                </button>
              )}
            </div>
          </div>,
          document.body,
        )}
    </div>
  );
}
