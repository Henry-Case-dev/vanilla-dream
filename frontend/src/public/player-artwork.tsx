import { useEffect, useRef, useState } from 'react';
import type { CSSProperties } from 'react';
import { resolveStationLogo } from '../components/StationLogo';
import type { ArtworkDescriptor } from './player-utils';

function colorToRgb(hex: string): [number, number, number] {
  const match = /^#([a-f\d]{2})([a-f\d]{2})([a-f\d]{2})$/i.exec(hex);
  if (!match) return [185, 165, 232];
  return [
    parseInt(match[1] ?? 'b9', 16),
    parseInt(match[2] ?? 'a5', 16),
    parseInt(match[3] ?? 'e8', 16),
  ];
}

/**
 * Локальная композиция без сети: StationLogo + цвет станции.
 * Используется мгновенно, пока обложка недоступна/загружается/отсутствует.
 */
export function ArtworkFallback({
  stationIcon,
  stationColor,
  variant,
}: {
  stationIcon: string | null;
  stationColor: string | null;
  variant: 'hero' | 'background' | 'thumb';
}) {
  const resolved = resolveStationLogo(stationIcon, stationColor);
  const Icon = resolved.Icon;
  const rgb = colorToRgb(resolved.color);
  const style: CSSProperties = {
    ['--art-color' as string]: resolved.color,
    ['--art-rgb' as string]: `${rgb[0]}, ${rgb[1]}, ${rgb[2]}`,
  };
  return (
    <div
      className={`art-fallback art-fallback--${variant}`}
      style={style}
      data-art-fallback={variant}
      aria-hidden="true"
    >
      <span className="art-fallback__glyph">
        <Icon size="100%" strokeWidth={1.4} aria-hidden="true" />
      </span>
    </div>
  );
}

/**
 * Единое состояние artwork по ключу station ID + track identity + cover URL.
 * Fallback доступен сразу; поздний onLoad применяется только к актуальному ключу.
 * Ошибка/404/нулевой размер отключают повторный fetch того же src.
 */
export function ArtworkVisual({
  descriptor,
  variant,
}: {
  descriptor: ArtworkDescriptor;
  variant: 'hero' | 'background' | 'thumb';
}) {
  const [loadedKey, setLoadedKey] = useState<string | null>(null);
  const [failedKey, setFailedKey] = useState<string | null>(null);
  const keyRef = useRef(descriptor.key);
  keyRef.current = descriptor.key;

  // Новый ключ — новая попытка; старый failed не должен блокировать другой трек.
  useEffect(() => {
    if (failedKey && failedKey !== descriptor.key) setFailedKey(null);
  }, [descriptor.key, failedKey]);

  const loaded = loadedKey === descriptor.key;
  const failed = failedKey === descriptor.key;
  const showImage = Boolean(descriptor.src) && !failed;

  return (
    <div
      className={`artwork artwork--${variant} ${loaded ? 'is-loaded' : ''}`.trim()}
      data-artwork-variant={variant}
      data-artwork-state={
        !descriptor.src ? 'no-art' : failed ? 'unavailable' : loaded ? 'valid' : 'pending'
      }
    >
      <ArtworkFallback
        stationIcon={descriptor.stationIcon}
        stationColor={descriptor.stationColor}
        variant={variant}
      />
      {showImage && (
        <img
          key={descriptor.key}
          className="artwork__image"
          src={descriptor.src ?? undefined}
          alt={variant === 'hero' ? descriptor.alt : ''}
          aria-hidden={variant === 'hero' && !descriptor.alt ? true : undefined}
          loading={variant === 'thumb' ? 'lazy' : 'eager'}
          decoding="async"
          draggable={false}
          onLoad={(event) => {
            if (keyRef.current !== descriptor.key) return;
            const image = event.currentTarget;
            if (image.naturalWidth > 0 && image.naturalHeight > 0) {
              setLoadedKey(descriptor.key);
            } else {
              setFailedKey(descriptor.key);
            }
          }}
          onError={() => {
            if (keyRef.current !== descriptor.key) return;
            setFailedKey(descriptor.key);
          }}
        />
      )}
    </div>
  );
}

interface BackgroundLayer {
  id: number;
  descriptor: ArtworkDescriptor;
}

/**
 * Два полноэкранных слоя фона с crossfade opacity 400–500 ms.
 * Старый слой освобождается после перехода; blur и виньетка статичны.
 */
export function PlayerBackground({
  descriptor,
  reducedMotion,
}: {
  descriptor: ArtworkDescriptor;
  reducedMotion: boolean;
}) {
  const nextId = useRef(1);
  const lastKeyRef = useRef(descriptor.key);
  const [layers, setLayers] = useState<BackgroundLayer[]>([
    { id: 0, descriptor },
  ]);
  const cleanupRef = useRef<number | null>(null);
  const reducedMotionRef = useRef(reducedMotion);
  reducedMotionRef.current = reducedMotion;

  useEffect(() => {
    if (descriptor.key === lastKeyRef.current) {
      setLayers((previous) => {
        const last = previous[previous.length - 1];
        if (!last) return previous;
        if (
          last.descriptor.src === descriptor.src &&
          last.descriptor.stationIcon === descriptor.stationIcon &&
          last.descriptor.stationColor === descriptor.stationColor &&
          last.descriptor.stationName === descriptor.stationName &&
          last.descriptor.alt === descriptor.alt
        ) {
          return previous;
        }
        return [...previous.slice(0, -1), { ...last, descriptor }];
      });
      return;
    }
    lastKeyRef.current = descriptor.key;
    const id = nextId.current++;
    setLayers((previous) => {
      const current = previous[previous.length - 1];
      return current ? [current, { id, descriptor }] : [{ id, descriptor }];
    });
    if (cleanupRef.current !== null) window.clearTimeout(cleanupRef.current);
    cleanupRef.current = window.setTimeout(() => {
      cleanupRef.current = null;
      setLayers((previous) => {
        const latest = previous[previous.length - 1];
        return latest ? [latest] : previous;
      });
    }, reducedMotionRef.current ? 0 : 500);
  }, [descriptor]);

  useEffect(
    () => () => {
      if (cleanupRef.current !== null) {
        window.clearTimeout(cleanupRef.current);
        cleanupRef.current = null;
      }
    },
    [],
  );

  const currentId = layers[layers.length - 1]?.id;
  return (
    <div className="player-bg" data-reduced-motion={reducedMotion ? '1' : '0'} aria-hidden="true">
      {layers.map((layer) => (
        <div
          key={layer.id}
          className={`player-bg__layer ${layer.id === currentId ? 'is-current' : 'is-leaving'}`}
          data-artwork-layer={layer.id === currentId ? 'current' : 'previous'}
        >
          <ArtworkVisual descriptor={layer.descriptor} variant="background" />
          <div className="player-bg__scrim" />
        </div>
      ))}
      <div className="player-bg__vignette" />
    </div>
  );
}
