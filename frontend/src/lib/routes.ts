import { useCallback } from 'react';
import { useParams } from 'react-router-dom';

export function useStationSlug(): string {
  const { slug } = useParams<{ slug: string }>();
  return slug ?? '';
}

export function stationUrl(slug: string, path = ''): string {
  const suffix = path ? (path.startsWith('/') ? path : `/${path}`) : '';
  return `/admin/stations/${encodeURIComponent(slug)}${suffix}`;
}

export function useStationPath(): (path?: string) => string {
  const slug = useStationSlug();
  return useCallback((path = '') => stationUrl(slug, path), [slug]);
}
