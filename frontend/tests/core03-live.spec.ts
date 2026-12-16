import { test, expect } from '@playwright/test';

const BASE = 'http://127.0.0.1:4199';

test.beforeEach(async ({ context, request }) => {
  await request.get(`${BASE}/api/mock/reset`);
  await context.clearCookies();
  await context.addCookies([{ name: 'mock_session', value: '1', url: BASE }]);
});

test('stale HTTP now-playing never overwrites a newer SSE revision', async ({ page }) => {
  await page.request.get(`${BASE}/api/mock/program?playlist=p1&mode=playlist`);
  await page.request.get(`${BASE}/api/mock/station?desired=playing`);
  const fresh = (await (await page.request.get(`${BASE}/api/public/stations/vanilla-dream/now-playing`)).json()) as Record<
    string,
    unknown
  >;
  const old = JSON.parse(JSON.stringify(fresh)) as {
    station: Record<string, unknown>;
    track: Record<string, unknown> | null;
  };
  old.station.state_revision = 1;
  old.track = { ...(old.track ?? {}), id: 'old', title: 'СТАРЫЙ HTTP', artist: 'Old' };

  await page.route('**/api/public/stations/vanilla-dream/now-playing', (route) =>
    route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(old) }),
  );
  await page.goto('/admin');
  await expect(page.locator('.np-hero__title')).toHaveText('Ночной трамвай');
  await page.evaluate(() => window.dispatchEvent(new Event('vd:data-changed')));
  await page.waitForTimeout(800);
  await expect(page.locator('.np-hero__title')).toHaveText('Ночной трамвай');
  await expect(page.locator('.np-hero__title')).not.toHaveText('СТАРЫЙ HTTP');
});

test('SSE down keeps polling as a fallback', async ({ page }) => {
  await page.route('**/api/public/stations/vanilla-dream/events', (route) => route.abort());
  await page.goto('/');
  await expect(page.locator('.public-hero__title')).toBeVisible();
  await expect(page.locator('.public__footer')).toContainText('Vanilla Dream Radio');
  await expect(page.locator('.public__footer')).not.toContainText('обновление опросом');
});

test('local player shows connecting/reconnecting, can cancel and never changes the global station', async ({
  page,
}) => {
  await page.request.get(`${BASE}/api/mock/station?desired=playing`);
  await page.goto('/admin');
  const local = page.locator('.pb-local .icon-btn').first();
  const status = page.locator('.pb-local__status');
  await expect(status).toHaveAttribute('aria-live', 'polite');
  await expect(local).toHaveAttribute('title', 'Слушать эфир');
  await expect(page.locator('.player-bar')).not.toContainText('Локально');
  await local.click();
  await expect(status).toContainText(/Подключение|Переподключение/, {
    timeout: 5000,
  });
  await expect(local).toHaveAttribute('title', 'Отменить подключение');
  await local.click();
  await expect(status).toHaveText('');
  await expect(local).toHaveAttribute('title', 'Слушать эфир');
  await expect(page.locator('.pb-air__text')).toHaveText('В эфире');
});

test('public player recovers on the same stream and offers cancel/reconnect', async ({ page }) => {
  await page.request.get(`${BASE}/api/mock/station?desired=playing`);
  await page.goto('/');
  const fab = page.locator('.play-fab');
  await fab.click();
  await expect(page.locator('.public-hero__controls-title')).toContainText(
    /Подключение|Переподключение|Буферизация/,
    { timeout: 5000 },
  );
  await fab.click();
  await expect(page.locator('.public-hero__controls-title')).toHaveText('Слушать эфир');
  await expect(page.locator('.public-hero__cover')).not.toContainText('локально');
});

test('queue revision refetches the nearest queue on a real track start', async ({ page }) => {
  await page.request.get(`${BASE}/api/mock/program?playlist=p1&mode=playlist`);
  await page.request.get(`${BASE}/api/mock/station?desired=playing`);
  await page.request.get(`${BASE}/api/mock/queue?ids=t2,t3,t4,t5`);
  await page.goto('/admin');
  await expect(page.locator('.queue-row--current')).toContainText('Ночной трамвай');

  // Реальный track-start: queue_revision меняется, без ожидания 30-секундного polling.
  await page.request.get(`${BASE}/api/mock/advance`);
  await expect(page.locator('.queue-row--current')).toContainText('Тихий сигнал', {
    timeout: 8000,
  });
  const snapshot = (await (await page.request.get(`${BASE}/api/admin/stations/vanilla-dream/queue`)).json()) as {
    state_revision: number;
  };
  expect(snapshot.state_revision).toBeGreaterThan(0);
});

test('settings change in another tab does not steal focus or typing', async ({ page, context }) => {
  await page.request.get(`${BASE}/api/mock/program?playlist=p1&mode=playlist`);
  const other = await context.newPage();
  await page.goto('/admin/stations/vanilla-dream/playlists/p1');
  await other.goto('/admin/stations/vanilla-dream/playlists/p1');
  await page.locator('.playlist-head__cover-button').click();
  const dialog = page.getByRole('dialog', { name: 'Изменить плейлист' });
  const name = dialog.getByLabel('Название');
  await name.click();
  await page.keyboard.press('Control+A');
  await name.pressSequentially('Черновик без потери фокуса');
  await expect(name).toBeFocused();

  const shuffle = other.locator('.player-bar .icon-btn[aria-label*="перемешивание"]');
  await shuffle.click();
  await page.waitForTimeout(1500);
  await expect(name).toBeFocused();
  await expect(name).toHaveValue('Черновик без потери фокуса');
  await other.close();
});


test('polling feed survives revision rollback, keeps updating and ignores stale/admin-control responses', async ({
  page,
  request,
}) => {
  const freshNow = (await (
    await request.get(`${BASE}/api/public/stations/vanilla-dream/now-playing`)
  ).json()) as Record<string, unknown>;
  const freshState = (await (
    await request.get(`${BASE}/api/admin/stations/vanilla-dream/station/state`)
  ).json()) as Record<string, unknown>;

  const T1 = '2026-12-15T10:00:00.000Z';
  const T2 = '2026-12-15T10:00:05.000Z';
  const T3 = '2026-12-15T10:00:10.000Z';
  const T4 = '2026-12-15T10:00:15.000Z';

  const snapshot = (revision: number, serverTime: string, title: string) => {
    const copy = JSON.parse(JSON.stringify(freshNow)) as {
      station: Record<string, unknown>;
      track: Record<string, unknown> | null;
      source: Record<string, unknown> | null;
      server_time?: string;
    };
    copy.station.state_revision = revision;
    copy.station.mode = 'playlist';
    copy.station.program_playlist_id = 'p1';
    copy.station.effective_source = {
      kind: 'playlist',
      playlist_id: 'p1',
      name: 'Ночной сиреневый',
      reason: 'selected_playlist',
    };
    copy.station.pending_source = null;
    copy.station.override = null;
    copy.source = {
      kind: 'playlist',
      label: 'Плейлист',
      playlist_id: 'p1',
      name: 'Ночной сиреневый',
    };
    copy.track = {
      ...(copy.track ?? {
        id: `track-${revision}`,
        title,
        artist: 'Артист',
        album: null,
        genre: null,
        year: null,
        cover_url: null,
        duration: 200,
        started_at: serverTime,
        elapsed: 10,
        progress: 0.05,
      }),
      id: `track-${revision}`,
      title,
      artist: 'Артист',
      started_at: serverTime,
    };
    copy.server_time = serverTime;
    return copy;
  };

  const controlState = (revision: number, mode: 'playlist' | 'auto') => {
    const copy = JSON.parse(JSON.stringify(freshState)) as Record<string, unknown>;
    copy.state_revision = revision;
    copy.mode = mode;
    copy.selected_playlist_id = mode === 'auto' ? 'p3' : 'p1';
    copy.program_playlist_id = mode === 'auto' ? 'p3' : 'p1';
    copy.effective_source =
      mode === 'auto'
        ? { kind: 'rotation', playlist_id: 'p3', name: 'Ротация', reason: 'rotation' }
        : {
            kind: 'playlist',
            playlist_id: 'p1',
            name: 'Ночной сиреневый',
            reason: 'selected_playlist',
          };
    copy.desired = 'playing';
    copy.status = 'on_air';
    copy.reason = 'playing';
    return copy;
  };

  await page.route('**/api/public/stations/vanilla-dream/events', (route) => route.abort());

  let activeNow = snapshot(10, T1, 'Первый снимок');
  let nowPlayingRequests = 0;
  await page.route('**/api/public/stations/vanilla-dream/now-playing', async (route) => {
    nowPlayingRequests += 1;
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify(activeNow),
    });
  });

  let currentControl = controlState(10, 'playlist');
  const oldHeldControl = controlState(3, 'auto');
  let holdNextControl = false;
  let releaseHeldControl: (() => void) | null = null;
  let markHeldStarted: (() => void) | null = null;
  const heldStarted = new Promise<void>((resolve) => {
    markHeldStarted = resolve;
  });
  const heldRelease = new Promise<void>((resolve) => {
    releaseHeldControl = resolve;
  });
  await page.route('**/api/admin/stations/vanilla-dream/station/state', async (route) => {
    if (holdNextControl) {
      holdNextControl = false;
      markHeldStarted?.();
      await heldRelease;
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify(oldHeldControl),
      });
      return;
    }
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify(currentControl),
    });
  });

  await page.goto('/admin/stations/vanilla-dream');
  await expect(page.locator('.np-hero__title')).toHaveText('Первый снимок');
  const playlistMode = page.locator('.segmented').getByRole('button', { name: 'Плейлист' });
  const autoMode = page.locator('.segmented').getByRole('button', { name: 'Автоматически' });
  await expect(playlistMode).toHaveAttribute('aria-pressed', 'true');
  const initialRequests = nowPlayingRequests;

  // Начинаем admin-control запрос до rollback и держим его незавершённым.
  holdNextControl = true;
  await page.evaluate(() => window.dispatchEvent(new Event('vd:data-changed')));
  await heldStarted;

  // Rollback через polling (SSE отключён): меньшее поколение с более новым временем.
  activeNow = snapshot(3, T2, 'Снимок после rollback');
  currentControl = controlState(3, 'playlist');
  await page.evaluate(() => window.dispatchEvent(new Event('online')));
  await expect(page.locator('.np-hero__title')).toHaveText('Снимок после rollback');
  expect(nowPlayingRequests).toBeGreaterThan(initialRequests);

  // Старый in-flight admin-control с той же ревизией, но устаревшим mode=auto,
  // не должен перетереть состояние после rollback.
  releaseHeldControl?.();
  await page.waitForTimeout(500);
  await expect(page.locator('.np-hero__title')).toHaveText('Снимок после rollback');
  await expect(playlistMode).toHaveAttribute('aria-pressed', 'true');
  await expect(autoMode).toHaveAttribute('aria-pressed', 'false');

  // Следующий HTTP-снимок с большей ревизией и более новым временем должен
  // приниматься активным PublicFeed, хотя generation сохранился после rollback.
  const beforeNext = nowPlayingRequests;
  currentControl = controlState(12, 'playlist');
  activeNow = snapshot(12, T3, 'Третий снимок');
  await page.evaluate(() => window.dispatchEvent(new Event('online')));
  await expect(page.locator('.np-hero__title')).toHaveText('Третий снимок');
  expect(nowPlayingRequests).toBeGreaterThan(beforeNext);
  await expect(page.locator('.np-hero__title')).not.toHaveText('Первый снимок');

  // Задержавшийся старый HTTP-ответ с временем rollback и старой ревизией отбрасывается.
  activeNow = snapshot(10, T2, 'СТАРЫЙ HTTP');
  await page.evaluate(() => window.dispatchEvent(new Event('online')));
  await page.waitForTimeout(700);
  await expect(page.locator('.np-hero__title')).toHaveText('Третий снимок');

  // После отброшенного старого ответа feed восстанавливается и принимает новый снимок.
  currentControl = controlState(14, 'playlist');
  activeNow = snapshot(14, T4, 'Четвёртый снимок');
  await page.evaluate(() => window.dispatchEvent(new Event('online')));
  await expect(page.locator('.np-hero__title')).toHaveText('Четвёртый снимок', {
    timeout: 6000,
  });
});


for (const legacyNoTime of [false, true]) {
  test(
    `admin-control-first rollback rejects delayed pre-rollback public snapshot (${legacyNoTime ? 'legacy without server_time' : 'server_time barrier'})`,
    async ({ page, request }) => {
      const freshNow = (await (
        await request.get(`${BASE}/api/public/stations/vanilla-dream/now-playing`)
      ).json()) as Record<string, unknown>;
      const freshState = (await (
        await request.get(`${BASE}/api/admin/stations/vanilla-dream/station/state`)
      ).json()) as Record<string, unknown>;

      const T00 = '2026-12-15T12:00:00.000Z';
      const T03 = '2026-12-15T12:00:03.000Z';
      const T04 = '2026-12-15T12:00:04.000Z';
      const T05 = '2026-12-15T12:00:05.000Z';

      const publicSnapshot = (revision: number, serverTime: string, title: string) => {
        const copy = JSON.parse(JSON.stringify(freshNow)) as {
          station: Record<string, unknown>;
          track: Record<string, unknown> | null;
          source: Record<string, unknown> | null;
          server_time?: string;
        };
        copy.station.state_revision = revision;
        copy.station.mode = 'playlist';
        copy.station.program_playlist_id = 'p1';
        copy.station.selected_playlist_id = 'p1';
        copy.station.effective_source = {
          kind: 'playlist',
          playlist_id: 'p1',
          name: 'Ночной сиреневый',
          reason: 'selected_playlist',
        };
        copy.station.pending_source = null;
        copy.station.override = null;
        copy.source = {
          kind: 'playlist',
          label: 'Плейлист',
          playlist_id: 'p1',
          name: 'Ночной сиреневый',
        };
        copy.track = {
          ...(copy.track ?? {
            id: `track-${revision}`,
            title,
            artist: 'Артист',
            album: null,
            genre: null,
            year: null,
            cover_url: null,
            duration: 200,
            started_at: serverTime,
            elapsed: 10,
            progress: 0.05,
          }),
          id: `track-${revision}`,
          title,
          artist: 'Артист',
          started_at: serverTime,
        };
        if (legacyNoTime) delete copy.server_time;
        else copy.server_time = serverTime;
        return copy;
      };

      const controlPayload = (
        revision: number,
        serverTime: string,
        mode: 'playlist' | 'auto',
      ) => {
        const copy = JSON.parse(JSON.stringify(freshState)) as Record<string, unknown>;
        copy.state_revision = revision;
        copy.mode = mode;
        copy.selected_playlist_id = mode === 'auto' ? 'p3' : 'p1';
        copy.program_playlist_id = mode === 'auto' ? 'p3' : 'p1';
        copy.effective_source =
          mode === 'auto'
            ? { kind: 'rotation', playlist_id: 'p3', name: 'Ротация', reason: 'rotation' }
            : {
                kind: 'playlist',
                playlist_id: 'p1',
                name: 'Ночной сиреневый',
                reason: 'selected_playlist',
              };
        copy.desired = 'playing';
        copy.status = 'on_air';
        copy.reason = 'playing';
        if (legacyNoTime) delete copy.server_time;
        else copy.server_time = serverTime;
        return copy;
      };

      await page.route('**/api/public/stations/vanilla-dream/events', (route) => route.abort());

      let publicResponse = publicSnapshot(100, T00, 'До restore');
      const delayedPreRollbackPublic = publicSnapshot(100, T03, 'СТАРЫЙ PUBLIC R100');
      let holdNextPublic = false;
      let releaseHeldPublic: (() => void) | null = null;
      let markPublicHeldStarted: (() => void) | null = null;
      const publicHeldStarted = new Promise<void>((resolve) => {
        markPublicHeldStarted = resolve;
      });
      const publicHeldRelease = new Promise<void>((resolve) => {
        releaseHeldPublic = resolve;
      });
      await page.route('**/api/public/stations/vanilla-dream/now-playing', async (route) => {
        if (holdNextPublic) {
          holdNextPublic = false;
          markPublicHeldStarted?.();
          await publicHeldRelease;
          await route.fulfill({
            status: 200,
            contentType: 'application/json',
            body: JSON.stringify(delayedPreRollbackPublic),
          });
          return;
        }
        await route.fulfill({
          status: 200,
          contentType: 'application/json',
          body: JSON.stringify(publicResponse),
        });
      });

      let controlResponse = controlPayload(100, T00, 'playlist');
      await page.route('**/api/admin/stations/vanilla-dream/station/state', async (route) => {
        await route.fulfill({
          status: 200,
          contentType: 'application/json',
          body: JSON.stringify(controlResponse),
        });
      });

      await page.goto('/admin/stations/vanilla-dream');
      await expect(page.locator('.np-hero__title')).toHaveText('До restore');
      const playlistMode = page.locator('.segmented').getByRole('button', { name: 'Плейлист' });
      const autoMode = page.locator('.segmented').getByRole('button', { name: 'Автоматически' });
      await expect(playlistMode).toHaveAttribute('aria-pressed', 'true');

      // Задерживаем pre-rollback публичный HTTP-ответ R100/T03.
      holdNextPublic = true;
      await page.evaluate(() => window.dispatchEvent(new Event('online')));
      await publicHeldStarted;

      // Rollback первым приходит через admin-control: R5/T04, mode=auto.
      controlResponse = controlPayload(5, T04, 'auto');
      await page.evaluate(() => window.dispatchEvent(new Event('vd:data-changed')));
      await expect(autoMode).toHaveAttribute('aria-pressed', 'true');

      // Отпускаем задержанный старый публичный ответ: он обязан быть отброшен.
      releaseHeldPublic?.();
      await page.waitForTimeout(450);
      await expect(page.locator('.np-hero__title')).not.toHaveText('СТАРЫЙ PUBLIC R100');
      await expect(autoMode).toHaveAttribute('aria-pressed', 'true');

      // Первый пост-rollback публичный снимок R6/T05 применяется и обновляет UI.
      controlResponse = controlPayload(6, T05, 'playlist');
      publicResponse = publicSnapshot(6, T05, 'После restore R6');
      await page.evaluate(() => window.dispatchEvent(new Event('online')));
      await expect(page.locator('.np-hero__title')).toHaveText('После restore R6', {
        timeout: 7000,
      });
      await expect(playlistMode).toHaveAttribute('aria-pressed', 'true');
    },
  );
}
