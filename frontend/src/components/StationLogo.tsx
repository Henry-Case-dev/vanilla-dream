import {
  Aperture,
  Atom,
  AudioLines,
  Binary,
  Box,
  CircleDot,
  Cloud,
  CloudMoon,
  Compass,
  Cpu,
  Crown,
  Diamond,
  Disc3,
  Droplets,
  Feather,
  Flame,
  Flower2,
  Gauge,
  Gem,
  Globe2,
  Headphones,
  Heart,
  Hexagon,
  Infinity,
  Layers,
  Leaf,
  Mic2,
  Moon,
  MoonStar,
  Mountain,
  Music2,
  Music3,
  Music4,
  Orbit,
  Radar,
  Radio,
  RadioTower,
  Rocket,
  Satellite,
  Shell,
  Shuffle,
  Signal,
  Snowflake,
  Sparkles,
  Speaker,
  Star,
  Sun,
  Telescope,
  Trees,
  Wand2,
  Waves,
  Wind,
  Zap,
} from 'lucide-react';
import type { LucideIcon } from 'lucide-react';

/** Локальный каталог символов станции: только эти компоненты попадают в bundle. */
export const STATION_LOGO_ICONS: Record<string, LucideIcon> = {
  Orbit,
  Waves,
  AudioLines,
  MoonStar,
  Atom,
  Hexagon,
  Infinity,
  Zap,
  Mountain,
  Sparkles,
  Disc3,
  Flame,
  Radio,
  RadioTower,
  Music2,
  Music3,
  Music4,
  Mic2,
  Headphones,
  Speaker,
  Signal,
  Satellite,
  Rocket,
  Star,
  Sun,
  Moon,
  Cloud,
  CloudMoon,
  Wind,
  Droplets,
  Leaf,
  Trees,
  Flower2,
  Snowflake,
  Compass,
  Globe2,
  Aperture,
  Box,
  CircleDot,
  Diamond,
  Layers,
  Radar,
  Ripple: Waves,
  Shell,
  Shuffle,
  Wand2,
  Binary,
  Cpu,
  Gauge,
  Telescope,
  Feather,
  Heart,
  Crown,
  Gem,
};

export const STATION_LOGO_ICON_NAMES = Object.keys(STATION_LOGO_ICONS);

/** Мягкая палитра, читаемая на тёмном фоне. Совпадает с backend allowlist. */
export const STATION_LOGO_COLORS = [
  '#B9A5E8',
  '#9BB8F5',
  '#8ED6E8',
  '#7AD9C2',
  '#F0A6C8',
  '#F3C57A',
  '#93D18D',
  '#D7A8F0',
  '#E8A59A',
  '#A8C7E8',
] as const;

export const DEFAULT_STATION_ICON = 'Orbit';
export const DEFAULT_STATION_COLOR = '#B9A5E8';

export function isKnownStationIcon(value: string | null | undefined): value is string {
  return typeof value === 'string' && Object.prototype.hasOwnProperty.call(STATION_LOGO_ICONS, value);
}

export function isKnownStationColor(value: string | null | undefined): value is string {
  return typeof value === 'string' && (STATION_LOGO_COLORS as readonly string[]).includes(value.toUpperCase());
}

export function normalizeStationColor(value: string | null | undefined): string {
  if (typeof value !== 'string') return DEFAULT_STATION_COLOR;
  const upper = value.toUpperCase();
  return (STATION_LOGO_COLORS as readonly string[]).includes(upper)
    ? upper
    : DEFAULT_STATION_COLOR;
}

/** Неизвестные идентификаторы рендерятся безопасной заглушкой без мутации данных. */
export function resolveStationLogo(icon: string | null | undefined, color: string | null | undefined): {
  iconName: string;
  Icon: LucideIcon;
  color: string;
} {
  const iconName = isKnownStationIcon(icon) ? icon : DEFAULT_STATION_ICON;
  return {
    iconName,
    Icon: STATION_LOGO_ICONS[iconName] ?? Radio,
    color: normalizeStationColor(color),
  };
}

function hexToRgb(hex: string): [number, number, number] | null {
  const match = /^#([a-f\d]{2})([a-f\d]{2})([a-f\d]{2})$/i.exec(hex);
  if (!match) return null;
  return [
    parseInt(match[1] ?? '00', 16),
    parseInt(match[2] ?? '00', 16),
    parseInt(match[3] ?? '00', 16),
  ];
}

interface StationLogoProps {
  icon?: string | null;
  color?: string | null;
  /** Сторона квадрата в пикселях: 32 в selector, 40–48 в строках, 56–64 в форме. */
  size?: number;
  className?: string;
}

/**
 * Векторный логотип станции: тёмный квадрат, мягкий радиальный ореол цвета
 * станции, тонкая рамка и контурный Lucide-символ. Декоративен: доступное имя
 * станции всегда передаётся соседним текстом.
 */
export function StationLogo({ icon, color, size = 44, className = '' }: StationLogoProps) {
  const resolved = resolveStationLogo(icon, color);
  const Icon = resolved.Icon;
  const rgb = hexToRgb(resolved.color) ?? [185, 165, 232];
  const glow = `rgba(${rgb[0]}, ${rgb[1]}, ${rgb[2]}, 0.12)`;
  const glowSoft = `rgba(${rgb[0]}, ${rgb[1]}, ${rgb[2]}, 0)`;
  const iconSize = Math.round(size * 0.54);
  return (
    <span
      className={`station-logo ${className}`.trim()}
      style={{
        width: size,
        height: size,
        borderRadius: Math.round(size * 0.235),
        background: `radial-gradient(circle at 50% 48%, ${glow} 0%, ${glowSoft} 72%), var(--bg-surface, #1c1b25)`,
        borderColor: `rgba(${rgb[0]}, ${rgb[1]}, ${rgb[2]}, 0.22)`,
        color: resolved.color,
      }}
      data-icon={resolved.iconName}
      data-color={resolved.color}
      aria-hidden="true"
    >
      <Icon size={iconSize} strokeWidth={1.85} absoluteStrokeWidth={false} />
    </span>
  );
}
