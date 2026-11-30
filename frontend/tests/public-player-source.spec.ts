import { test, expect } from '@playwright/test';

const BASE = 'http://127.0.0.1:4199';

/**
 * Снимок, где эффективный/выбранный источник уже новый, а фактически звучащий
 * трек всё ещё из старого источника (старый трек доигрывает).
 */
function pendingSwitchPayload() {
  return {
    station: {
      name: 'Vanilla Dream Radio',
      description: 'Круглосуточный сиреневый эфир',
      status: 'on_air',
      status_label: 'В эфире',
      reason: 'playing',
      desired: 'playing',
      stream_url: `${BASE}/radio.mp3`,
      m3u_url: `${BASE}/radio.m3u`,
      pls_url: `${BASE}/radio.pls`,
      base_url: BASE,
      bitrate: 128,
      mode: 'playlist',
      program_playlist_id: 'p2',
      effective_source: {
        kind: 'playlist',
        playlist_id: 'p2',
        name: 'Утренний свет',
        reason: 'selected_playlist',
      },
      pending_source: null,
      state_revision: 8,
    },
    track: {
      id: 't1',
      title: 'Ночной трамвай',
      artist: 'Vanilla Dream',
      album: 'Ночные волны',
      genre: 'Dream',
      year: 2026,
      cover_url: null,
      duration: 240,
      started_at: '2026-11-30T08:00:00Z',
      elapsed: 40,
      progress: 0.1667,
    },
    // Фактический источник текущего трека — старый плейлист.
    source: {
      kind: 'playlist',
      label: 'Ночной сиреневый',
      playlist_id: 'p1',
      name: 'Ночной сиреневый',
    },
    listeners: { available: true, count: 3 },
    next_track: null,
    next_schedule_change: null,
    stats_available: true,
    queue_revision: 4,
    history_revision: 2,
    server_time: '2026-11-30T08:00:40+00:00',
  };
}

test('public now-playing shows the actual track source during a pending switch', async ({ page }) => {
  await page.route('**/api/public/now-playing', (route) =>
    route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify(pendingSwitchPayload()),
    }),
  );
  // Держим SSE вне игры, чтобы он не перетёр подставленный HTTP-снимок.
  await page.route('**/api/public/events', (route) => route.abort());

  await page.goto('/');

  const meta = page.locator('.public-hero__meta');
  await expect(page.locator('.public-hero__title')).toHaveText('Ночной трамвай');
  await expect(meta).toContainText('Источник: Ночной сиреневый');
  await expect(meta).not.toContainText('Утренний свет');

  // U04: на публичной странице нет QRNG-элементов.
  await expect(page.locator('.public')).not.toContainText('LfDR');
  await expect(page.locator('.public')).not.toContainText('ANU');
});
