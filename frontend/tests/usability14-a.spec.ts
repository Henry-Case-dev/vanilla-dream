import { expect, test } from '@playwright/test';
import type { Page } from '@playwright/test';

const BASE = 'http://127.0.0.1:4199';

function collectErrors(page: Page): string[] {
  const errors: string[] = [];
  page.on('pageerror', (error) => errors.push(error.message));
  page.on('console', (message) => {
    if (message.type() === 'error') errors.push(message.text());
  });
  return errors;
}

async function stationState(page: Page): Promise<Record<string, unknown>> {
  const response = await page.request.get(
    `${BASE}/api/admin/stations/vanilla-dream/station/state`,
  );
  return (await response.json()) as Record<string, unknown>;
}

async function mock(page: Page, path: string): Promise<void> {
  const response = await page.request.get(`${BASE}${path}`);
  expect(response.ok(), `mock ${path}`).toBe(true);
}

async function contrastRatio(color: string, background: string): Promise<number> {
  const parse = (value: string): [number, number, number] => {
    const match = value.match(/rgba?\((\d+),\s*(\d+),\s*(\d+)/);
    if (!match) return [0, 0, 0];
    return [Number(match[1]), Number(match[2]), Number(match[3])];
  };
  const luminance = (value: string) => {
    const [r, g, b] = parse(value).map((channel) => {
      const normalized = channel / 255;
      return normalized <= 0.03928
        ? normalized / 12.92
        : ((normalized + 0.055) / 1.055) ** 2.4;
    });
    return 0.2126 * r + 0.7152 * g + 0.0722 * b;
  };
  const a = luminance(color);
  const b = luminance(background);
  const light = Math.max(a, b);
  const dark = Math.min(a, b);
  return (light + 0.05) / (dark + 0.05);
}

test.beforeEach(async ({ context, request }) => {
  await request.get(`${BASE}/api/mock/reset`);
  await context.clearCookies();
  await context.addCookies([{ name: 'mock_session', value: '1', url: BASE }]);
});

test('overview contextual action follows the broadcast state matrix and confirms by server state', async ({
  page,
}) => {
  const errors = collectErrors(page);
  const pageRequests: string[] = [];
  page.on('request', (request) => {
    if (request.method() !== 'GET') pageRequests.push(`${request.method()} ${new URL(request.url()).pathname}`);
  });

  await page.goto('/admin/stations/vanilla-dream');
  const main = page.locator('[data-testid="broadcast-main-action"]');
  const kind = page.locator('[data-broadcast-kind]');
  const headerPill = page.locator('.page-header__status .status-pill');

  // Existing overview structure stays intact; key action is in the header.
  await expect(kind).toHaveAttribute('data-broadcast-kind', 'on_air');
  await expect(main).toHaveText('Остановить эфир');
  await expect(main).toBeEnabled();
  await expect(headerPill).toContainText('В эфире');
  await expect(page.locator('.source-control')).toBeVisible();
  await expect(page.locator('.np-hero')).toBeVisible();
  await expect(page.locator('.metrics')).toBeVisible();
  await expect(page.locator('.queue-panel')).toBeVisible();
  await expect(page.locator('.history-panel')).toBeVisible();
  await expect(page.locator('.links-panel')).toBeVisible();
  await expect(page.locator('.page-header').getByRole('link', { name: 'Публичный плеер' })).toBeVisible();

  const titleBox = await page.locator('.page-header__title').boundingBox();
  const actionBox = await main.boundingBox();
  expect(actionBox).not.toBeNull();
  expect(titleBox).not.toBeNull();
  expect((actionBox?.x ?? 0)).toBeGreaterThan((titleBox?.x ?? 0) + 100);
  expect((actionBox?.y ?? 0)).toBeLessThan(130);
  expect((actionBox?.height ?? 0)).toBeGreaterThanOrEqual(38);
  expect((actionBox?.height ?? 0)).toBeLessThanOrEqual(44);
  const liveWidth = actionBox?.width ?? 0;

  // Saturated red stop button with readable contrast and label + icon.
  const liveColors = await main.evaluate((element) => {
    const style = getComputedStyle(element);
    return {
      background: style.backgroundColor,
      color: style.color,
      colorScheme: style.backgroundImage,
    };
  });
  expect(liveColors.background).toBe('rgb(196, 61, 73)');
  expect(liveColors.color).toBe('rgb(255, 255, 255)');
  expect(await contrastRatio(liveColors.color, liveColors.background)).toBeGreaterThanOrEqual(4.5);

  // Stopping: pending state is visible and only server confirmation changes it.
  await page.route('**/api/admin/stations/vanilla-dream/station/stop', async (route) => {
    await new Promise((resolve) => setTimeout(resolve, 120));
    try {
      await route.fulfill({ status: 200, contentType: 'application/json', body: '{"ok":true}' });
    } catch {
      /* маршрут уже снят */
    }
  });
  await main.click();
  await expect(kind).toHaveAttribute('data-broadcast-kind', 'stopping');
  await expect(main).toHaveText('Останавливается…');
  await expect(main).toBeDisabled();
  await page.waitForTimeout(350);
  await expect(kind).toHaveAttribute('data-broadcast-kind', 'stopping');
  await mock(page, '/api/mock/station?desired=stopped');
  await expect(kind).toHaveAttribute('data-broadcast-kind', 'stopped', { timeout: 8000 });
  await expect(main).toHaveText('Запустить эфир');
  await expect(main).toBeEnabled();
  await expect(headerPill).toContainText('Эфир остановлен');
  await page.unroute('**/api/admin/stations/vanilla-dream/station/stop');

  const stoppedBox = await main.boundingBox();
  expect(Math.abs((stoppedBox?.width ?? 0) - liveWidth)).toBeLessThan(2);
  await page.mouse.move(5, 5);
  await page.waitForTimeout(220);
  const stoppedColors = await main.evaluate((element) => {
    const style = getComputedStyle(element);
    return { background: style.backgroundColor, color: style.color };
  });
  expect(stoppedColors.background).toBe('rgb(31, 127, 78)');
  expect(stoppedColors.color).toBe('rgb(255, 255, 255)');
  expect(await contrastRatio(stoppedColors.color, stoppedColors.background)).toBeGreaterThanOrEqual(4.5);

  // Starting: HTTP 200 alone does not become "on air"; server state does.
  const startRequests: string[] = [];
  page.on('request', (request) => {
    if (request.method() === 'POST' && request.url().endsWith('/station/start')) {
      startRequests.push(request.url());
    }
  });
  await page.route('**/api/admin/stations/vanilla-dream/station/start', async (route) => {
    await new Promise((resolve) => setTimeout(resolve, 120));
    try {
      await route.fulfill({ status: 200, contentType: 'application/json', body: '{"ok":true}' });
    } catch {
      /* запрос уже отменён переключением/остановкой */
    }
  });
  await main.click();
  await expect(kind).toHaveAttribute('data-broadcast-kind', 'starting');
  await expect(main).toHaveText('Запускается…');
  await expect(main).toBeDisabled();
  await expect(main).toHaveAttribute('aria-busy', 'true');
  await expect(page.getByRole('button', { name: 'Остановить запуск' })).toBeEnabled();
  await page.waitForTimeout(350);
  await expect(main).toHaveText('Запускается…');
  expect((await stationState(page)).desired).toBe('stopped');
  expect(startRequests).toHaveLength(1);

  // Cancelling the requested start is available and stops the intent server-side.
  const stopRequests: string[] = [];
  page.on('request', (request) => {
    if (request.method() === 'POST' && request.url().endsWith('/station/stop')) {
      stopRequests.push(request.url());
    }
  });
  await page.getByRole('button', { name: 'Остановить запуск' }).click();
  await expect(kind).toHaveAttribute('data-broadcast-kind', 'stopped', { timeout: 8000 });
  await expect(main).toHaveText('Запустить эфир');
  expect(stopRequests).toHaveLength(1);
  expect((await stationState(page)).desired).toBe('stopped');

  await main.click();
  await expect(kind).toHaveAttribute('data-broadcast-kind', 'starting');
  await expect(main).toHaveText('Запускается…');
  expect(startRequests).toHaveLength(2);
  await page.waitForTimeout(180);
  await page.unroute('**/api/admin/stations/vanilla-dream/station/start');

  await mock(page, '/api/mock/station?desired=playing&status=starting&reason=engine_starting&bump=1');
  await expect(kind).toHaveAttribute('data-broadcast-kind', 'starting', { timeout: 8000 });
  await expect(main).toHaveText('Запускается…');
  await expect(headerPill).not.toContainText('В эфире');
  await mock(page, '/api/mock/station?status=on_air&reason=playing&bump=1');
  await expect(kind).toHaveAttribute('data-broadcast-kind', 'on_air', { timeout: 8000 });
  await expect(main).toHaveText('Остановить эфир');
  await expect(main).toBeEnabled();
  await expect(headerPill).toContainText('В эфире');

  // Fault at desired=playing: product retry + stop, no system restart.
  pageRequests.length = 0;
  await mock(page, '/api/mock/station?status=error&reason=engine_unavailable&bump=1');
  await expect(kind).toHaveAttribute('data-broadcast-kind', 'fault', { timeout: 8000 });
  await expect(main).toHaveText('Повторить запуск');
  await expect(main).toBeEnabled();
  await expect(main).toHaveClass(/broadcast-btn--start/);
  const secondaryStop = page.getByRole('button', { name: 'Остановить эфир', exact: true });
  await expect(secondaryStop).toBeVisible();
  await expect(secondaryStop).toBeEnabled();
  await main.click();
  await expect(kind).toHaveAttribute('data-broadcast-kind', 'on_air', { timeout: 8000 });
  expect(pageRequests.some((entry) => entry.includes('/station/start'))).toBe(true);
  expect(pageRequests.some((entry) => entry.includes('/station/restart'))).toBe(false);
  expect(pageRequests.some((entry) => entry.includes('/api/platform/'))).toBe(false);

  // Stopped with empty source: disabled with concrete reason and source links.
  await mock(page, '/api/mock/station?desired=stopped');
  await mock(page, '/api/mock/runtime?source_has_tracks=0');
  await expect(kind).toHaveAttribute('data-broadcast-kind', 'empty_source', { timeout: 8000 });
  await expect(main).toHaveText('Запустить эфир');
  await expect(main).toBeDisabled();
  const hint = page.locator('.broadcast-action__hint');
  await expect(hint).toContainText('Нет доступной музыки');
  await expect(page.getByRole('link', { name: 'Загрузить музыку' })).toHaveAttribute(
    'href',
    /library\?upload=1/,
  );
  await expect(page.getByRole('link', { name: 'Выбрать источник' })).toHaveAttribute(
    'href',
    '#source-control',
  );
  expect(errors).toEqual([]);
});

test('overview unknown state offers refresh and recovers; access closure hides controls and stops local sound', async ({
  page,
}) => {
  // Unknown/no connection: no invented stopped/on_air, explicit refresh.
  await page.route('**/api/admin/stations/vanilla-dream/station/state', (route) =>
    route.fulfill({ status: 503, contentType: 'application/json', body: '{"detail":{"code":"down","message":"Нет данных"}}' }),
  );
  await page.route('**/api/admin/stations/vanilla-dream/station/status', (route) =>
    route.fulfill({ status: 503, contentType: 'application/json', body: '{"detail":{"code":"down","message":"Нет данных"}}' }),
  );
  await page.route(/\/api\/public\/stations\/vanilla-dream\/now-playing/, (route) =>
    route.fulfill({ status: 503, contentType: 'application/json', body: '{"detail":{"code":"down","message":"Нет данных"}}' }),
  );
  await page.route('**/api/public/stations/vanilla-dream/events', (route) =>
    route.fulfill({ status: 503, contentType: 'text/plain', body: 'down' }),
  );

  const refreshRequests: number[] = [];
  page.on('request', (request) => {
    if (request.url().includes('/station/state')) refreshRequests.push(Date.now());
  });

  await page.goto('/admin/stations/vanilla-dream');
  const main = page.locator('[data-testid="broadcast-main-action"]');
  await expect(main).toHaveText('Состояние уточняется', { timeout: 8000 });
  await expect(main).toBeDisabled();
  await expect(page.locator('[data-broadcast-kind]')).toHaveAttribute(
    'data-broadcast-kind',
    'unknown',
  );
  await expect(page.getByRole('button', { name: 'Обновить', exact: true })).toBeVisible();
  await expect(page.locator('.page-header__status .status-pill')).not.toContainText('В эфире');
  await expect(page.locator('.page-header__status .status-pill')).not.toContainText('Эфир остановлен');
  const beforeRefresh = refreshRequests.length;
  await page.getByRole('button', { name: 'Обновить', exact: true }).click();
  await expect.poll(() => refreshRequests.length).toBeGreaterThan(beforeRefresh);

  await page.unroute('**/api/admin/stations/vanilla-dream/station/state');
  await page.unroute('**/api/admin/stations/vanilla-dream/station/status');
  await page.unroute(/\/api\/public\/stations\/vanilla-dream\/now-playing/);
  await page.unroute('**/api/public/stations/vanilla-dream/events');
  await page.getByRole('button', { name: 'Обновить', exact: true }).click();
  await expect(page.locator('[data-broadcast-kind]')).toHaveAttribute(
    'data-broadcast-kind',
    'on_air',
    { timeout: 10000 },
  );
  await expect(main).toHaveText('Остановить эфир');

  // Revoked access (403): controls disappear, safe screen, local sound stops.
  await page.locator('.pb-local .icon-btn').first().click();
  await expect
    .poll(() => page.locator('audio').getAttribute('src'), { timeout: 5000 })
    .not.toBeNull();
  await page.route('**/api/admin/stations/vanilla-dream/station/stop', (route) =>
    route.fulfill({
      status: 403,
      contentType: 'application/json',
      body: JSON.stringify({ detail: { code: 'station_forbidden', message: 'Доступ к станции отсутствует' } }),
    }),
  );
  await main.click();
  await expect(page.getByText('Доступ к станции отозван')).toBeVisible({ timeout: 8000 });
  await expect(page.getByRole('link', { name: 'Доступные станции' })).toBeVisible();
  await expect(page.locator('[data-testid="broadcast-main-action"]')).toHaveCount(0);
  await expect(page.locator('.player-bar')).toHaveCount(0);
  await expect
    .poll(() => page.locator('audio').getAttribute('src'), { timeout: 5000 })
    .toBeNull();
  await page.unroute('**/api/admin/stations/vanilla-dream/station/stop');

  // Deleted/404 station: safe transition, no controls.
  await mock(page, '/api/mock/reset');
  await page.route('**/api/admin/stations/vanilla-dream/station/state', (route) =>
    route.fulfill({ status: 404, contentType: 'application/json', body: JSON.stringify({ detail: { code: 'station_not_found', message: 'Станция не найдена' } }) }),
  );
  await page.route('**/api/admin/stations/vanilla-dream/station/status', (route) =>
    route.fulfill({ status: 404, contentType: 'application/json', body: JSON.stringify({ detail: { code: 'station_not_found', message: 'Станция не найдена' } }) }),
  );
  await page.route(/\/api\/public\/stations\/vanilla-dream\/now-playing/, (route) =>
    route.fulfill({ status: 404, contentType: 'application/json', body: JSON.stringify({ detail: { code: 'station_not_found', message: 'Станция не найдена' } }) }),
  );
  await page.route('**/api/public/stations/vanilla-dream/events', (route) =>
    route.fulfill({ status: 404, contentType: 'text/plain', body: 'not found' }),
  );
  await page.goto('/admin/stations/vanilla-dream');
  await expect(page.getByText('Станция не найдена или удалена')).toBeVisible({ timeout: 10000 });
  await expect(page.getByRole('link', { name: 'Доступные станции' })).toBeVisible();
  await expect(page.locator('[data-testid="broadcast-main-action"]')).toHaveCount(0);
  await expect(page.locator('.player-bar')).toHaveCount(0);
});

test('playlist page starts exactly the chosen playlist, stops the station, and shows system/auto/empty contracts', async ({
  page,
}) => {
  const errors = collectErrors(page);

  // Empty active source keeps the stop action.
  await mock(page, '/api/mock/program?playlist=p2&mode=playlist');
  await mock(page, '/api/mock/station?desired=playing&status=no_music&reason=playlist_empty&bump=1');
  await page.goto('/admin/stations/vanilla-dream/playlists/p2');
  const main = page.locator('[data-testid="playlist-broadcast-main"]');
  await expect(main).toHaveText('Остановить эфир');
  await expect(main).toBeEnabled();
  await expect(page.locator('.playlist-head__eyebrow')).toContainText('Пустой плейлист');
  await expect(page.locator('.playlist-air-hint')).toContainText('Плейлист пуст');
  await main.click();
  await expect.poll(async () => (await stationState(page)).desired).toBe('stopped');

  // Stopped + empty playlist: disabled start with concrete reason and add action.
  await page.goto('/admin/stations/vanilla-dream/playlists/p2');
  await expect(main).toHaveText('Запустить эфир');
  await expect(main).toBeDisabled();
  await expect(page.locator('.playlist-air-hint')).toContainText('нет доступных треков');
  await expect(page.getByRole('button', { name: 'Добавить треки' }).first()).toBeVisible();

  // Selecting a source in SourceControl while stopped saves choice but does not start air.
  await mock(page, '/api/mock/reset');
  await page.request.post(`${BASE}/api/admin/stations/vanilla-dream/playlists/p2/tracks`, {
    data: { track_ids: ['t6', 't7'], state_revision: Number((await stationState(page)).state_revision) },
  });
  await mock(page, '/api/mock/station?desired=stopped');
  await page.goto('/admin/stations/vanilla-dream');
  await expect(page.locator('[data-broadcast-kind]')).toHaveAttribute(
    'data-broadcast-kind',
    'stopped',
  );
  await page.locator('.source-control select').selectOption('p2');
  await expect.poll(async () => (await stationState(page)).selected_playlist_id).toBe('p2');
  expect((await stationState(page)).desired).toBe('stopped');
  expect((await stationState(page)).status).toBe('off');

  // Explicit playlist start launches this playlist, not a random previous source.
  await page.goto('/admin/stations/vanilla-dream/playlists/p2');
  await expect(main).toHaveText('Запустить эфир');
  await expect(main).toBeEnabled();
  await expect(main).toHaveClass(/broadcast-btn--start/);
  await main.click();
  await expect(page.locator('.playlist-live-marker')).toContainText('В эфире', {
    timeout: 10000,
  });
  await expect(main).toHaveText('Остановить эфир');
  await expect(main).toBeEnabled();
  const started = await stationState(page);
  expect(started.desired).toBe('playing');
  expect(started.status).toBe('on_air');
  expect((started.effective_source as { playlist_id?: string }).playlist_id).toBe('p2');

  // Active playlist stop button stops the whole station.
  await main.click();
  await expect.poll(async () => (await stationState(page)).desired).toBe('stopped');
  await expect(main).toHaveText('Запустить эфир', { timeout: 8000 });
  await expect(page.locator('.playlist-selected-marker')).toContainText('Выбран');

  // System playlist "Вся медиатека" follows the same contract.
  await page.goto('/admin/stations/vanilla-dream/playlists/library');
  await expect(main).toHaveText('Запустить эфир');
  await main.click();
  await expect(main).toHaveText('Остановить эфир', { timeout: 10000 });
  const libraryState = await stationState(page);
  expect(libraryState.desired).toBe('playing');
  expect(libraryState.status).toBe('on_air');
  expect((libraryState.effective_source as { playlist_id?: string }).playlist_id).toBe('library');
  await expect(page.locator('.playlist-live-marker')).toContainText('В эфире');

  // Auto mode explicitly warns that stop stops the whole station, not a schedule item.
  await mock(page, '/api/mock/program?playlist=p2&mode=auto');
  await mock(page, '/api/mock/station?desired=playing&status=on_air&reason=playing&bump=1');
  await page.goto('/admin/stations/vanilla-dream/playlists/p2');
  await expect(main).toHaveText('Остановить эфир');
  await expect(page.locator('.playlist-air-hint--auto')).toContainText(
    'останавливает вещание всей станции',
  );
  await main.click();
  await expect.poll(async () => (await stationState(page)).desired).toBe('stopped');
  expect(errors).toEqual([]);
});

test('pending source switch shows current/target/moment, cancels only switch and handles stale 409', async ({
  page,
}) => {
  const errors: string[] = [];
  page.on('pageerror', (error) => errors.push(error.message));
  page.on('console', (message) => {
    if (message.type() === 'error' && !message.text().includes('409')) {
      errors.push(message.text());
    }
  });
  await page.request.post(`${BASE}/api/admin/stations/vanilla-dream/playlists/p2/tracks`, {
    data: { track_ids: ['t6', 't7'], state_revision: Number((await stationState(page)).state_revision) },
  });
  const requests: Array<{ method: string; path: string; body?: string }> = [];
  page.on('request', (request) => {
    if (request.method() !== 'GET') {
      requests.push({
        method: request.method(),
        path: new URL(request.url()).pathname,
        body: request.postData() ?? undefined,
      });
    }
  });

  await page.goto('/admin/stations/vanilla-dream/playlists/p2');
  const main = page.locator('[data-testid="playlist-broadcast-main"]');
  await expect(main).toHaveText('Включить в эфир');
  // Alternatives are visible, not hidden in an inaccessible menu.
  await expect(page.getByRole('button', { name: 'После текущего трека' })).toBeVisible();
  await page.getByRole('button', { name: 'После текущего трека' }).click();

  const panel = page.locator('[data-testid="pending-switch"]');
  await expect(panel).toBeVisible();
  await expect(panel).toContainText('Сейчас: Ночной сиреневый');
  await expect(panel).toContainText('После текущего трека: Утренний свет');
  await expect(panel).toContainText('Переход после завершения текущего трека');
  await expect(panel).toContainText('Текущий эфир не прерывается');
  await expect(panel.getByRole('button', { name: 'Отменить переключение' })).toBeVisible();
  await expect(main).toHaveText('Ожидает переключения');
  await expect(main).toBeDisabled();

  let staleChecked = false;
  await page.route('**/api/admin/stations/vanilla-dream/station/pending-source/cancel', async (route) => {
    if (!staleChecked) {
      staleChecked = true;
      const data = JSON.parse(route.request().postData() ?? '{}') as Record<string, unknown>;
      expect(typeof data.expected_revision).toBe('number');
      expect(data.playlist_id).toBe('p2');
      // Another actor bumps the state revision before the cancel is processed.
      await page.request.get(`${BASE}/api/mock/station?status=on_air&reason=playing&bump=1`);
    }
    await route.continue();
  });
  await panel.getByRole('button', { name: 'Отменить переключение' }).click();
  await expect(panel.locator('.pending-switch__error')).toContainText(
    'Состояние станции изменилось',
  );
  await expect(panel.locator('.pending-switch__error')).toContainText(
    'текущий эфир не останавливался',
  );
  expect(await stationState(page).then((state) => state.desired)).toBe('playing');
  expect(await stationState(page).then((state) => state.pending_source)).not.toBeNull();
  await expect(panel).toBeVisible();
  expect(
    requests.some(
      (entry) => entry.method === 'POST' && entry.path.endsWith('/station/stop'),
    ),
  ).toBe(false);

  await page.unroute('**/api/admin/stations/vanilla-dream/station/pending-source/cancel');
  await panel.getByRole('button', { name: 'Отменить переключение' }).click();
  await expect(panel).toHaveCount(0, { timeout: 8000 });
  const after = await stationState(page);
  expect(after.desired).toBe('playing');
  expect(after.status).toBe('on_air');
  expect(after.pending_source).toBeNull();
  expect(
    requests.some(
      (entry) => entry.method === 'POST' && entry.path.endsWith('/station/stop'),
    ),
  ).toBe(false);
  // Idempotent no-pending cancellation reports cancelled:false without stopping air.
  const noneResponse = await page.request.post(
    `${BASE}/api/admin/stations/vanilla-dream/station/pending-source/cancel`,
    {
      data: { expected_revision: after.state_revision, playlist_id: 'p2' },
    },
  );
  expect(noneResponse.status()).toBe(200);
  const noneBody = (await noneResponse.json()) as { cancelled: boolean };
  expect(noneBody.cancelled).toBe(false);
  const afterNone = await stationState(page);
  expect(afterNone.desired).toBe('playing');
  expect(afterNone.pending_source).toBeNull();
  expect(errors).toEqual([]);
});

test('ordinary admin has no owner engine block in the DOM and makes no owner API requests', async ({
  page,
}) => {
  const errors = collectErrors(page);
  await page.request.get(
    `${BASE}/api/mock/set-user?username=admin&role=admin&stations=vanilla-dream`,
  );
  const platformRequests: string[] = [];
  page.on('request', (request) => {
    if (request.url().includes('/api/platform/')) platformRequests.push(request.url());
  });

  await page.goto('/admin/stations/vanilla-dream');
  const main = page.locator('[data-testid="broadcast-main-action"]');
  await expect(main).toHaveText('Остановить эфир');
  await expect(page.locator('.pb-track__title')).toHaveText('Ночной трамвай');
  await expect(page.locator('.pb-local .icon-btn').first()).toBeVisible();
  await expect(page.locator('.pb-controls .icon-btn')).toHaveCount(3);
  await expect(page.locator('[data-testid="owner-engine-block"]')).toHaveCount(0);
  await expect(page.locator('.pb-air button')).toHaveCount(0);
  await expect(page.locator('.pb-air__buttons')).toHaveCount(0);
  await expect(page.locator('.pb-air svg')).toHaveCount(0);
  await expect(page.locator('.pb-air__text')).toHaveText('В эфире');
  await expect(page.locator('.player-bar')).toHaveClass(/player-bar--admin/);
  const airStyles = await page.locator('.pb-air').evaluate((element) => {
    const style = getComputedStyle(element);
    return { borderLeftWidth: style.borderLeftWidth, paddingLeft: style.paddingLeft };
  });
  expect(airStyles.borderLeftWidth).toBe('0px');
  await expect(
    page.getByRole('button', { name: /Управление службами|Запустить движок|Остановить движок|Перезапустить движок/ }),
  ).toHaveCount(0);

  // Admin can still manage own broadcast through the product action.
  const mainRequests: string[] = [];
  page.on('request', (request) => {
    if (request.method() === 'POST') mainRequests.push(new URL(request.url()).pathname);
  });
  await main.click();
  await expect.poll(async () => (await stationState(page)).desired).toBe('stopped');
  await expect(main).toHaveText('Запустить эфир', { timeout: 8000 });
  await main.click();
  await expect(main).toHaveText('Остановить эфир', { timeout: 8000 });
  expect(mainRequests.some((path) => path.endsWith('/station/stop'))).toBe(true);
  expect(mainRequests.some((path) => path.endsWith('/station/start'))).toBe(true);
  expect(mainRequests.some((path) => path.includes('/api/platform/'))).toBe(false);
  expect(platformRequests).toEqual([]);

  // Direct owner API is forbidden for admin; owner platform tab is unavailable.
  const direct = await page.request.post(
    `${BASE}/api/platform/stations/st_vanilladream/services/start`,
  );
  expect(direct.status()).toBe(403);
  await page.goto('/admin/settings/platform');
  await expect(page.getByText('Раздел доступен только владельцу платформы.')).toBeVisible();
  expect(platformRequests).toEqual([]);
  expect(errors).toEqual([]);
});

test('owner engine controls act on services only, warn about target and preserve broadcast intent', async ({
  page,
}) => {
  const errors = collectErrors(page);
  await mock(page, '/api/mock/station-extra?slug=second-radio&name=Второе радио&desired=playing');
  const requests: string[] = [];
  page.on('request', (request) => {
    if (request.method() === 'POST') requests.push(new URL(request.url()).pathname);
  });

  await page.goto('/admin/stations/vanilla-dream');
  const engineBlock = page.locator('[data-testid="owner-engine-block"]');
  await expect(engineBlock).toBeVisible();
  await expect(engineBlock).toContainText('Движок');
  await expect(page.locator('[data-testid="owner-engine-status"]')).toContainText('Работает');
  const startServices = page.getByRole('button', { name: 'Запустить движок', exact: true });
  const stopServices = page.getByRole('button', { name: 'Остановить движок', exact: true });
  const restartServices = page.getByRole('button', { name: 'Перезапустить движок', exact: true });
  await expect(page.locator('.pb-engine__buttons')).toHaveAttribute(
    'aria-label',
    'Управление службами станции',
  );
  await expect(page.getByRole('button', { name: 'Управление службами' })).toBeVisible();
  await expect(startServices).toBeVisible();
  await expect(stopServices).toBeVisible();
  await expect(restartServices).toBeVisible();
  await expect(startServices).not.toHaveAttribute('aria-label', /эфир/);
  await expect(stopServices).not.toHaveAttribute('aria-label', /эфир/);

  // Power starts services, never the broadcast itself.
  await startServices.click();
  await expect(startServices).toBeEnabled({ timeout: 8000 });
  expect(requests.some((path) => path.includes('/services/start'))).toBe(true);
  expect(requests.some((path) => path.endsWith('/station/start'))).toBe(false);
  expect((await stationState(page)).desired).toBe('playing');
  expect((await stationState(page)).status).toBe('on_air');

  // Square: technical stop of selected services with explicit impact and target name.
  await stopServices.click();
  const stopDialog = page.getByRole('dialog', {
    name: 'Остановить службы станции «Vanilla Dream Radio»?',
  });
  await expect(stopDialog).toBeVisible();
  await expect(stopDialog).toContainText('Целевая станция: Vanilla Dream Radio');
  await expect(stopDialog).toContainText('Эфир прекратится, другие станции не затронуты');
  await expect(stopDialog).toContainText('Настройки и очередь сохранятся');
  await stopDialog.getByRole('button', { name: 'Остановить службы' }).click();
  await expect(stopDialog).toHaveCount(0, { timeout: 8000 });
  expect(requests.some((path) => path.includes('/services/stop'))).toBe(true);
  await expect(page.locator('[data-testid="owner-engine-status"]')).toContainText('Обслуживание');
  const servicesAfterStop = (await (
    await page.request.get(`${BASE}/api/platform/services`, { headers: { cookie: 'mock_session=1' } })
  ).json()) as {
    stations: Array<{
      id: string;
      backend: { status: string };
      engine: { status: string };
      maintenance: boolean;
    }>;
  };
  const primaryServices = servicesAfterStop.stations.find((station) => station.id === 'st_vanilladream');
  const otherServices = servicesAfterStop.stations.find((station) => station.slug === 'second-radio');
  expect(primaryServices).toMatchObject({
    backend: { status: 'inactive' },
    engine: { status: 'inactive' },
    maintenance: true,
  });
  expect(otherServices?.backend.status).toBe('active');
  expect(otherServices?.maintenance).toBe(false);
  await expect(page.locator('[data-broadcast-kind]')).toHaveAttribute(
    'data-broadcast-kind',
    'maintenance',
    { timeout: 8000 },
  );
  await expect(page.locator('[data-testid="broadcast-main-action"]')).toHaveText('Обслуживание');
  await expect(page.locator('[data-testid="broadcast-main-action"]')).toBeDisabled();
  await expect(page.locator('.page-header__status .status-pill')).toContainText(
    'Техническое обслуживание',
  );
  await expect(page.getByRole('button', { name: 'Остановить эфир', exact: true })).toBeVisible();
  const productStart = await page.request.post(
    `${BASE}/api/admin/stations/vanilla-dream/station/start`,
  );
  expect(productStart.status()).toBe(409);
  expect(((await productStart.json()) as { detail: { code: string } }).detail.code).toBe(
    'maintenance_active',
  );
  expect(requests.some((path) => path.endsWith('/station/stop'))).toBe(false);

  // Power exits maintenance and services come back; broadcast follows its preserved intent.
  await startServices.click();
  await expect(page.locator('[data-testid="owner-engine-status"]')).toContainText('Работает', {
    timeout: 8000,
  });
  await expect(page.locator('[data-broadcast-kind]')).toHaveAttribute(
    'data-broadcast-kind',
    'on_air',
    { timeout: 8000 },
  );
  await expect(page.locator('[data-testid="broadcast-main-action"]')).toHaveText('Остановить эфир');

  // RotateCw: explicit restart scope, never starts an intentionally stopped broadcast.
  await mock(page, '/api/mock/station?desired=stopped');
  await expect(page.locator('[data-broadcast-kind]')).toHaveAttribute(
    'data-broadcast-kind',
    'stopped',
    { timeout: 8000 },
  );
  await restartServices.click();
  const restartDialog = page.getByRole('dialog', {
    name: 'Перезапустить службы станции «Vanilla Dream Radio»?',
  });
  await expect(restartDialog).toBeVisible();
  await expect(restartDialog).toContainText('Целевая станция: Vanilla Dream Radio');
  await expect(restartDialog).toContainText('Возможен короткий перерыв эфира');
  await expect(restartDialog).toContainText('Настройки и очередь сохранятся');
  await expect(restartDialog).toContainText('Остановленный эфир не запустится сам');
  await restartDialog.getByRole('button', { name: 'Перезапустить службы' }).click();
  await expect(restartDialog).toHaveCount(0, { timeout: 8000 });
  expect(requests.some((path) => path.includes('/services/restart'))).toBe(true);
  expect(requests.some((path) => path.endsWith('/station/start'))).toBe(false);
  const preserved = await stationState(page);
  expect(preserved.desired).toBe('stopped');
  expect(preserved.status).toBe('off');
  await expect(page.locator('[data-broadcast-kind]')).toHaveAttribute(
    'data-broadcast-kind',
    'stopped',
  );
  expect(errors).toEqual([]);
});

test('owner global radio restart waits for durable operation and services, handles 409 and errors', async ({
  page,
}) => {
  await mock(page, '/api/mock/station-extra?slug=second-radio&name=Второе радио&desired=playing');
  await mock(page, '/api/mock/restart-mode?hold=1');

  await page.goto('/admin/stations/vanilla-dream');
  await page.getByRole('button', { name: 'Управление службами', exact: true }).click();
  await page.getByRole('menuitem', { name: 'Перезапустить платформу' }).click();
  const dialog = page.getByRole('dialog', { name: 'Перезапустить радиоплатформу?' });
  await expect(dialog).toBeVisible();
  await expect(dialog).toContainText('Затрагивает все радиостанции');
  await expect(dialog).toContainText('Vanilla Dream Radio');
  await expect(dialog).toContainText('Второе радио');
  await expect(dialog).toContainText('Другие службы сервера не затрагиваются.');
  await expect(dialog).not.toContainText('Adminbot');
  await expect(dialog).toContainText('перерыв вещания');

  let failOperationOnce = true;
  await page.route('**/api/platform/services/operations/**', async (route) => {
    if (failOperationOnce) {
      failOperationOnce = false;
      await route.abort();
      return;
    }
    await route.continue();
  });
  let failServicesOnce = true;
  page.on('response', (response) => {
    void response;
  });
  await page.route('**/api/platform/services', async (route) => {
    if (route.request().method() === 'GET' && failServicesOnce) {
      failServicesOnce = false;
      await route.abort();
      return;
    }
    await route.continue();
  });

  await dialog.getByRole('button', { name: 'Перезапустить всю радиоплатформу' }).click();
  const status = dialog.locator('[data-testid="radio-restart-status"]');
  await expect(status).toBeVisible({ timeout: 8000 });
  await expect(status).toContainText('Переподключение', { timeout: 8000 });
  await expect(status).toContainText('ID операции: op_restart_', { timeout: 8000 });
  await expect(status).toContainText('выполняется', { timeout: 8000 });
  await expect(dialog.locator('.toast--success')).toHaveCount(0);
  await expect(page.locator('.toast', { hasText: 'Готово' })).toHaveCount(0);

  await mock(page, '/api/mock/restart-complete?status=completed');
  await expect(status).toContainText('Проверяем службы', { timeout: 8000 });
  await expect(status).toContainText('Службы отвечают', { timeout: 10000 });
  await expect(dialog).toContainText('Службы отвечают');
  await expect(page.locator('.toast', { hasText: 'Готово' })).toHaveCount(0);
  await page.unroute('**/api/platform/services/operations/**');
  await page.unroute('**/api/platform/services');
  await dialog.locator('.modal__footer').getByRole('button', { name: 'Закрыть' }).click();
  await expect(dialog).toHaveCount(0);

  // 409/idempotent active operation: show existing operation, do not launch a second.
  await mock(page, '/api/mock/restart-mode?hold=1');
  await page.getByRole('button', { name: 'Управление службами', exact: true }).click();
  await page.getByRole('menuitem', { name: 'Перезапустить платформу' }).click();
  const conflictDialog = page.getByRole('dialog', { name: 'Перезапустить радиоплатформу?' });
  const existingResponse = await page.request.post(
    `${BASE}/api/platform/services/radio/restart`,
    { headers: { cookie: 'mock_session=1' } },
  );
  expect(existingResponse.status()).toBe(202);
  const existingBody = (await existingResponse.json()) as { operation_id: string };
  await conflictDialog
    .getByRole('button', { name: 'Перезапустить всю радиоплатформу' })
    .click();
  await expect(
    conflictDialog.locator('[data-testid="radio-restart-status"]'),
  ).toContainText(`ID операции: ${existingBody.operation_id}`, { timeout: 8000 });
  await expect(
    conflictDialog.locator('[data-testid="radio-restart-status"]'),
  ).toContainText('выполняется');
  await expect(
    conflictDialog.locator('[data-testid="radio-restart-status"]'),
  ).not.toContainText('ошибка');
  const servicesNow = (await (
    await page.request.get(`${BASE}/api/platform/services`, { headers: { cookie: 'mock_session=1' } })
  ).json()) as { platform_operation?: { operation_id?: string } };
  expect(servicesNow.platform_operation?.operation_id).toBe(existingBody.operation_id);
  await mock(page, '/api/mock/restart-complete?status=completed');
  await expect(
    conflictDialog.locator('[data-testid="radio-restart-status"]'),
  ).toContainText('Службы отвечают', { timeout: 10000 });
  await conflictDialog.locator('.modal__footer').getByRole('button', { name: 'Закрыть' }).click();

  // Older/non-idempotent gateway 409 with an active operation also shows it.
  await mock(page, '/api/mock/restart-mode?hold=1');
  await page.getByRole('button', { name: 'Управление службами', exact: true }).click();
  await page.getByRole('menuitem', { name: 'Перезапустить платформу' }).click();
  const legacyDialog = page.getByRole('dialog', { name: 'Перезапустить радиоплатформу?' });
  const legacyActive = (await (
    await page.request.post(`${BASE}/api/platform/services/radio/restart`, {
      headers: { cookie: 'mock_session=1' },
    })
  ).json()) as { operation_id: string; scope: string; status: string; affected_stations: unknown[] };
  await page.route('**/api/platform/services/radio/restart', (route) =>
    route.fulfill({
      status: 409,
      contentType: 'application/json',
      body: JSON.stringify({
        detail: {
          code: 'operation_in_progress',
          message: 'Перезапуск радиоплатформы уже выполняется.',
          operation_id: legacyActive.operation_id,
          operation: {
            operation_id: legacyActive.operation_id,
            scope: 'all_radio',
            action: 'restart',
            status: 'running',
            affected_stations: legacyActive.affected_stations,
          },
        },
      }),
    }),
  );
  await legacyDialog
    .getByRole('button', { name: 'Перезапустить всю радиоплатформу' })
    .click();
  await expect(
    legacyDialog.locator('[data-testid="radio-restart-status"]'),
  ).toContainText(`ID операции: ${legacyActive.operation_id}`, { timeout: 8000 });
  await expect(
    legacyDialog.locator('[data-testid="radio-restart-status"]'),
  ).toContainText('выполняется');
  await page.unroute('**/api/platform/services/radio/restart');
  await mock(page, '/api/mock/restart-complete?status=completed');
  await expect(
    legacyDialog.locator('[data-testid="radio-restart-status"]'),
  ).toContainText('Службы отвечают', { timeout: 10000 });
  await legacyDialog.locator('.modal__footer').getByRole('button', { name: 'Закрыть' }).click();

  // Durable failure exposes error id and recovery check, never fake success.
  await mock(page, '/api/mock/restart-mode?hold=1');
  await page.getByRole('button', { name: 'Управление службами', exact: true }).click();
  await page.getByRole('menuitem', { name: 'Перезапустить платформу' }).click();
  const failedDialog = page.getByRole('dialog', { name: 'Перезапустить радиоплатформу?' });
  await failedDialog
    .getByRole('button', { name: 'Перезапустить всю радиоплатформу' })
    .click();
  await expect(
    failedDialog.locator('[data-testid="radio-restart-status"]'),
  ).toContainText('ID операции: op_restart_', { timeout: 8000 });
  await mock(page, '/api/mock/restart-complete?status=failed');
  await expect(
    failedDialog.locator('[data-testid="radio-restart-status"]'),
  ).toContainText('err_restart_mock_1', { timeout: 10000 });
  await expect(
    failedDialog.locator('[data-testid="radio-restart-status"]'),
  ).toContainText('Не удалось');
  await expect(
    failedDialog.getByRole('button', { name: 'Проверить состояние служб' }),
  ).toBeVisible();
  await failedDialog.locator('.modal__footer').getByRole('button', { name: 'Закрыть' }).click();

  // Submit error keeps diagnostic ids without secrets.
  await mock(page, '/api/mock/restart-mode?hold=1');
  await page.getByRole('button', { name: 'Управление службами', exact: true }).click();
  await page.getByRole('menuitem', { name: 'Перезапустить платформу' }).click();
  const errorDialog = page.getByRole('dialog', { name: 'Перезапустить радиоплатформу?' });
  await page.route('**/api/platform/services/radio/restart', (route) =>
    route.fulfill({
      status: 500,
      contentType: 'application/json',
      body: JSON.stringify({
        detail: {
          code: 'restart_failed',
          message: 'Не удалось запустить операцию перезапуска.',
          error_id: 'err_restart_submit',
          correlation_id: 'req_restart_submit',
        },
      }),
    }),
  );
  await errorDialog
    .getByRole('button', { name: 'Перезапустить всю радиоплатформу' })
    .click();
  await expect(errorDialog).toContainText('err_restart_submit');
  await expect(errorDialog).toContainText('req_restart_submit');
  await expect(errorDialog).toContainText('Не удалось запустить операцию перезапуска');
  await expect(errorDialog).not.toContainText('Службы отвечают');
});

test('Platform services card offers owner global restart with zero stations and shows operation status', async ({
  page,
}) => {
  await mock(page, '/api/mock/empty-stations');
  await mock(page, '/api/mock/restart-mode?hold=1');
  await page.goto('/admin/settings/platform');
  const card = page.locator('.settings-panel').filter({ hasText: 'Общие службы' });
  await expect(card).toBeVisible();
  const restartButton = card.getByRole('button', { name: 'Перезапустить радиоплатформу' });
  await expect(restartButton).toBeVisible();
  await expect(restartButton).toBeEnabled();
  await restartButton.click();
  const dialog = page.getByRole('dialog', { name: 'Перезапустить радиоплатформу?' });
  await expect(dialog).toContainText('Станций нет');
  await expect(dialog).toContainText('общие службы радио');
  await dialog.getByRole('button', { name: 'Перезапустить всю радиоплатформу' }).click();
  const status = dialog.locator('[data-testid="radio-restart-status"]');
  await expect(status).toContainText('выполняется', { timeout: 8000 });
  await mock(page, '/api/mock/restart-complete?status=completed');
  await expect(status).toContainText('Службы отвечают', { timeout: 10000 });
  await dialog.locator('.modal__footer').getByRole('button', { name: 'Закрыть' }).click();
  await expect(card.locator('[data-testid="radio-restart-status"]')).toContainText(
    'Последняя операция радиоплатформы: завершено',
  );
});

test('network/validation errors reconcile honestly, stale station responses are discarded and tabs converge', async ({
  page,
  context,
}) => {
  const errors: string[] = [];
  page.on('pageerror', (error) => errors.push(error.message));
  page.on('console', (message) => {
    if (message.type() === 'error' && !message.text().includes('Failed to load resource')) {
      errors.push(message.text());
    }
  });

  await mock(page, '/api/mock/station-extra?slug=second-radio&name=Второе радио&desired=playing');
  await mock(page, '/api/mock/program?playlist=p1&mode=playlist');
  await mock(page, '/api/mock/station?desired=stopped');
  await page.goto('/admin/stations/vanilla-dream');
  const main = page.locator('[data-testid="broadcast-main-action"]');
  const kind = page.locator('[data-broadcast-kind]');
  const inlineError = page.locator('.broadcast-action__error');
  await expect(main).toHaveText('Запустить эфир');

  // Network loss during start: result is unknown (not a fake success/error),
  // with an explicit refresh action and no stale error toast.
  await page.route('**/api/admin/stations/vanilla-dream/station/start', (route) => route.abort());
  await main.click();
  await expect(kind).toHaveAttribute('data-broadcast-kind', 'unknown');
  await expect(main).toHaveText('Состояние уточняется');
  await expect(inlineError).toHaveCount(0);
  await expect(page.locator('.toast--error')).toHaveCount(0);
  const refreshButton = page.locator('.broadcast-action').getByRole('button', { name: 'Обновить' });
  await expect(refreshButton).toBeVisible();
  await refreshButton.click();
  await expect(main).toHaveText('Запустить эфир');
  await expect(main).toBeEnabled();
  await expect(kind).toHaveAttribute('data-broadcast-kind', 'stopped');
  expect((await stationState(page)).desired).toBe('stopped');
  await page.unroute('**/api/admin/stations/vanilla-dream/station/start');

  // 507 disk error keeps diagnostic id and action, never a spinner.
  await page.route('**/api/admin/stations/vanilla-dream/station/start', (route) =>
    route.fulfill({
      status: 507,
      contentType: 'application/json',
      body: JSON.stringify({
        detail: {
          code: 'disk_full',
          message: 'Недостаточно места на диске.',
          error_id: 'err_disk_1',
        },
      }),
    }),
  );
  await main.click();
  await expect(inlineError).toContainText('Недостаточно свободного места');
  await expect(inlineError).toContainText('err_disk_1');
  await expect(main).toHaveText('Запустить эфир');
  await expect(main).toBeEnabled();
  await page.unroute('**/api/admin/stations/vanilla-dream/station/start');

  // 422 validation error shows server message with id and action.
  await page.route('**/api/admin/stations/vanilla-dream/station/start', (route) =>
    route.fulfill({
      status: 422,
      contentType: 'application/json',
      body: JSON.stringify({
        detail: {
          code: 'invalid_state',
          message: 'Станция на обслуживании.',
          error_id: 'err_422_1',
        },
      }),
    }),
  );
  await main.click();
  await expect(inlineError).toContainText('Станция на обслуживании.');
  await expect(inlineError).toContainText('err_422_1');
  await expect(main).toHaveText('Запустить эфир');
  await page.unroute('**/api/admin/stations/vanilla-dream/station/start');

  // Switching station while a delayed command is in flight discards the stale response.
  await page.route('**/api/admin/stations/vanilla-dream/station/start', async (route) => {
    await new Promise((resolve) => setTimeout(resolve, 800));
    try {
      await route.fulfill({ status: 200, contentType: 'application/json', body: '{"ok":true}' });
    } catch {
      /* вкладка/запрос уже переключились на другую станцию */
    }
  });
  await main.click();
  await expect(kind).toHaveAttribute('data-broadcast-kind', 'starting');
  await page.goto('/admin/stations/second-radio');
  const secondMain = page.locator('[data-testid="broadcast-main-action"]');
  await expect(secondMain).toHaveText('Остановить эфир');
  await page.waitForTimeout(1000);
  await expect(secondMain).toHaveText('Остановить эфир');
  await expect(secondMain).toBeEnabled();
  await expect(page.locator('.broadcast-action__error')).toHaveCount(0);
  await expect(page.locator('.page-header__status .status-pill')).toContainText('В эфире');
  await page.unroute('**/api/admin/stations/vanilla-dream/station/start');

  // Two tabs of the same station converge through server state and SSE.
  await mock(page, '/api/mock/station?desired=playing');
  const other = await context.newPage();
  await other.goto('/admin/stations/vanilla-dream');
  await page.goto('/admin/stations/vanilla-dream');
  await expect(kind).toHaveAttribute('data-broadcast-kind', 'on_air');
  await expect(other.locator('[data-broadcast-kind]')).toHaveAttribute(
    'data-broadcast-kind',
    'on_air',
  );
  await main.click();
  await expect(other.locator('[data-broadcast-kind]')).toHaveAttribute(
    'data-broadcast-kind',
    'stopped',
    { timeout: 8000 },
  );
  await other.locator('[data-testid="broadcast-main-action"]').click();
  await expect(kind).toHaveAttribute('data-broadcast-kind', 'on_air', { timeout: 8000 });
  await other.close();
  expect(errors).toEqual([]);
});

test('mobile and desktop layouts, touch target, keyboard focus, contrast and overflow stay usable', async ({
  page,
}) => {
  const errors = collectErrors(page);
  const viewports = [
    { width: 1920, height: 1080 },
    { width: 1366, height: 768 },
    { width: 390, height: 844 },
    { width: 320, height: 568 },
  ];

  for (const viewport of viewports) {
    await page.setViewportSize(viewport);
    await page.goto('/admin/stations/vanilla-dream');
    const main = page.locator('[data-testid="broadcast-main-action"]');
    await expect(main).toBeVisible();
    await expect(page.locator('[data-testid="owner-engine-block"]')).toBeVisible();
    await expect(page.locator('.pb-local .icon-btn').first()).toBeVisible();
    const box = await main.boundingBox();
    expect(box).not.toBeNull();
    if (viewport.width <= 390) {
      expect(box?.height ?? 0).toBeGreaterThanOrEqual(44);
      expect(box?.width ?? 0).toBeGreaterThanOrEqual(viewport.width - 48);
    } else {
      expect(box?.height ?? 0).toBeGreaterThanOrEqual(38);
      expect(box?.height ?? 0).toBeLessThanOrEqual(44);
    }
    const noOverflow = await page.evaluate(
      () => document.documentElement.scrollWidth <= window.innerWidth + 1,
    );
    expect(noOverflow, `owner overflow at ${viewport.width}`).toBe(true);
    await expect(page.locator('.pb-air__text')).toBeVisible();
    const localBox = await page.locator('.pb-local').boundingBox();
    const engineBox = await page.locator('.pb-engine').boundingBox();
    expect(localBox).not.toBeNull();
    expect(engineBox).not.toBeNull();
    if (viewport.width <= 640) {
      // On narrow screens the engine row is below local controls, not overlaying them.
      expect((engineBox?.y ?? 0)).toBeGreaterThanOrEqual(
        (localBox?.y ?? 0) + (localBox?.height ?? 0) - 2,
      );
    }
  }

  // Keyboard: main action is reachable and activates with Enter, focus ring visible.
  await page.setViewportSize({ width: 1366, height: 768 });
  await mock(page, '/api/mock/station?desired=stopped');
  await page.goto('/admin/stations/vanilla-dream');
  const main = page.locator('[data-testid="broadcast-main-action"]');
  await expect(main).toHaveText('Запустить эфир');
  await main.focus();
  await expect(main).toBeFocused();
  const focusVisible = await main.evaluate((element) => {
    const style = getComputedStyle(element);
    return style.outlineStyle !== 'none' && parseFloat(style.outlineWidth) >= 1;
  });
  expect(focusVisible).toBe(true);
  await page.keyboard.press('Enter');
  await expect(main).toHaveText('Остановить эфир', { timeout: 8000 });

  // Admin mobile: compact status, no owner block, no reserved owner controls, no overflow.
  await mock(page, '/api/mock/reset');
  await page.request.get(
    `${BASE}/api/mock/set-user?username=admin&role=admin&stations=vanilla-dream`,
  );
  for (const viewport of [
    { width: 390, height: 844 },
    { width: 320, height: 568 },
  ]) {
    await page.setViewportSize(viewport);
    await page.goto('/admin/stations/vanilla-dream');
    await expect(page.locator('[data-testid="broadcast-main-action"]')).toBeVisible();
    await expect(page.locator('[data-testid="owner-engine-block"]')).toHaveCount(0);
    await expect(page.locator('.pb-air button')).toHaveCount(0);
    await expect(page.locator('.pb-air__text')).toBeVisible();
    const noOverflow = await page.evaluate(
      () => document.documentElement.scrollWidth <= window.innerWidth + 1,
    );
    expect(noOverflow, `admin overflow at ${viewport.width}`).toBe(true);
  }

  // Mobile playlist detail with pending switch and platform services card stay within viewport.
  await mock(page, '/api/mock/reset');
  await page.request.get(`${BASE}/api/mock/set-user?username=owner&role=owner`);
  await page.request.post(`${BASE}/api/admin/stations/vanilla-dream/playlists/p2/tracks`, {
    data: { track_ids: ['t6', 't7'], state_revision: Number((await stationState(page)).state_revision) },
  });
  for (const viewport of [
    { width: 390, height: 844 },
    { width: 320, height: 568 },
  ]) {
    await page.setViewportSize(viewport);
    await page.goto('/admin/stations/vanilla-dream/playlists/p2');
    const playlistMain = page.locator('[data-testid="playlist-broadcast-main"]');
    await expect(playlistMain).toHaveText('Включить в эфир');
    await expect(playlistMain).toBeVisible();
    const playlistBox = await playlistMain.boundingBox();
    expect(playlistBox?.height ?? 0).toBeGreaterThanOrEqual(44);
    await page.getByRole('button', { name: 'После текущего трека' }).click();
    await expect(page.locator('[data-testid="pending-switch"]')).toBeVisible();
    expect(
      await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth + 1),
      `playlist pending overflow at ${viewport.width}`,
    ).toBe(true);
    await page
      .locator('[data-testid="pending-switch"]')
      .getByRole('button', { name: 'Отменить переключение' })
      .click();
    await expect(page.locator('[data-testid="pending-switch"]')).toHaveCount(0, {
      timeout: 8000,
    });

    await page.goto('/admin/settings/platform');
    const card = page.locator('.settings-panel').filter({ hasText: 'Общие службы' });
    await expect(card).toBeVisible();
    await expect(
      card.getByRole('button', { name: 'Перезапустить радиоплатформу' }),
    ).toBeVisible();
    expect(
      await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth + 1),
      `platform overflow at ${viewport.width}`,
    ).toBe(true);
    await card.getByRole('button', { name: 'Перезапустить радиоплатформу' }).click();
    const restartDialog = page.getByRole('dialog', { name: 'Перезапустить радиоплатформу?' });
    await expect(restartDialog).toBeVisible();
    const restartButton = restartDialog.getByRole('button', {
      name: 'Перезапустить всю радиоплатформу',
    });
    await expect(restartButton).toBeVisible();
    const restartBox = await restartButton.boundingBox();
    expect(restartBox?.height ?? 0).toBeGreaterThanOrEqual(44);
    expect(
      await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth + 1),
      `platform dialog overflow at ${viewport.width}`,
    ).toBe(true);
    const dialogBox = await restartDialog.boundingBox();
    expect((restartBox?.x ?? 0)).toBeGreaterThanOrEqual((dialogBox?.x ?? 0));
    expect((restartBox?.x ?? 0) + (restartBox?.width ?? 0)).toBeLessThanOrEqual(
      (dialogBox?.x ?? 0) + (dialogBox?.width ?? 0),
    );
    await restartDialog.locator('.modal__footer').getByRole('button', { name: 'Закрыть' }).click();
    await expect(restartDialog).toHaveCount(0);
  }
  expect(errors).toEqual([]);
});
