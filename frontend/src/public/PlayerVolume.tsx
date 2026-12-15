import { useEffect, useId, useRef, useState } from 'react';
import { Volume1, Volume2, VolumeX } from 'lucide-react';

interface PlayerVolumeProps {
  volume: number;
  onChange: (value: number) => void;
  disabled?: boolean;
  compact?: boolean;
}

/**
 * Компактная громкость: кнопка-иконка + popover со слайдером.
 * Значение хранится в AudioProvider/localStorage и не зависит от шторки.
 */
export function PlayerVolume({ volume, onChange, disabled = false, compact = false }: PlayerVolumeProps) {
  const [open, setOpen] = useState(false);
  const rootRef = useRef<HTMLDivElement | null>(null);
  const buttonRef = useRef<HTMLButtonElement | null>(null);
  const popoverId = useId();
  const muted = volume <= 0.001;
  const Icon = muted ? VolumeX : volume < 0.5 ? Volume1 : Volume2;

  useEffect(() => {
    if (!open) return;
    const onPointerDown = (event: MouseEvent | TouchEvent) => {
      if (rootRef.current?.contains(event.target as Node)) return;
      setOpen(false);
    };
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key !== 'Escape') return;
      event.stopPropagation();
      setOpen(false);
      buttonRef.current?.focus();
    };
    document.addEventListener('mousedown', onPointerDown);
    document.addEventListener('touchstart', onPointerDown);
    document.addEventListener('keydown', onKeyDown);
    return () => {
      document.removeEventListener('mousedown', onPointerDown);
      document.removeEventListener('touchstart', onPointerDown);
      document.removeEventListener('keydown', onKeyDown);
    };
  }, [open]);

  return (
    <div className={`player-volume ${compact ? 'player-volume--compact' : ''}`.trim()} ref={rootRef}>
      <button
        ref={buttonRef}
        type="button"
        className="icon-btn icon-btn--md player-volume__toggle"
        aria-label={muted ? 'Включить звук' : `Громкость: ${Math.round(volume * 100)}%`}
        title={muted ? 'Включить звук' : 'Громкость'}
        aria-expanded={open}
        aria-controls={popoverId}
        disabled={disabled}
        onClick={() => setOpen((value) => !value)}
      >
        <Icon size={19} aria-hidden="true" />
      </button>
      {open && (
        <div
          id={popoverId}
          className="player-volume__popover volume"
          role="group"
          aria-label="Громкость локального плеера"
        >
          <button
            type="button"
            className="icon-btn icon-btn--sm"
            aria-label={muted ? 'Включить звук' : 'Выключить звук'}
            title={muted ? 'Включить звук' : 'Выключить звук'}
            disabled={disabled}
            onClick={() => onChange(muted ? 0.8 : 0)}
          >
            <Icon size={16} aria-hidden="true" />
          </button>
          <input
            type="range"
            className="volume__range"
            min={0}
            max={1}
            step={0.01}
            value={volume}
            disabled={disabled}
            aria-label="Громкость локального плеера"
            onChange={(event) => onChange(Number(event.target.value))}
            style={{ ['--volume' as string]: `${Math.round(volume * 100)}%` }}
          />
        </div>
      )}
    </div>
  );
}
