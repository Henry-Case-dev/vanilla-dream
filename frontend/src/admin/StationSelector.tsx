import { useEffect, useMemo, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { Check, ChevronDown, ChevronUp, Plus, Radio, Search } from 'lucide-react';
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
  const [position, setPosition] = useState<{
    top: number;
    left: number;
    width: number;
    maxHeight: number;
  } | null>(null);
  const triggerRef = useRef<HTMLButtonElement | null>(null);
  const menuRef = useRef<HTMLDivElement | null>(null);

  const current = currentSlug
    ? stations.find((station) => station.slug === currentSlug) ?? null
    : null;
  const currentStatusValue = currentStatus ??
    current?.status ??
    (current?.desired === 'stopped' ? 'off' : current?.desired === 'playing' ? 'on_air' : undefined);
  const statusView = describeStationStatus(currentStatusValue, currentReason);

  const filtered = useMemo(() => {
    const needle = query.trim().toLowerCase();
    if (!needle) return stations;
    return stations.filter(
      (station) =>
        station.name.toLowerCase().includes(needle) || station.slug.toLowerCase().includes(needle),
    );
  }, [stations, query]);

  const close = () => {
    setOpen(false);
    setPosition(null);
    setQuery('');
  };

  const openMenu = () => {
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
    setOpen(true);
  };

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
        aria-label={current ? `Текущая станция: ${current.name}` : 'Выберите радио'}
        onClick={() => (open ? close() : openMenu())}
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
                  type="search"
                  value={query}
                  placeholder="Поиск по названию или адресу"
                  aria-label="Поиск радиостанции"
                  onChange={(event) => setQuery(event.target.value)}
                  autoFocus
                />
              </div>
            )}
            <div className="station-menu__list" role="listbox" aria-label="Доступные радиостанции">
              {filtered.length === 0 ? (
                <p className="station-menu__empty">
                  {stations.length === 0 ? 'Нет доступных станций' : 'Ничего не найдено'}
                </p>
              ) : (
                filtered.map((station) => {
                  const active = station.slug === currentSlug;
                  const itemStatus = active && currentStatusValue
                    ? statusView
                    : describeStationStatus(
                        station.status ?? (station.desired === 'stopped' ? 'off' : station.desired === 'playing' ? 'on_air' : 'unknown'),
                        null,
                      );
                  return (
                    <a
                      key={station.slug}
                      role="option"
                      aria-selected={active}
                      href={stationUrl(station.slug)}
                      className={`station-menu__item ${active ? 'is-active' : ''}`.trim()}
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
