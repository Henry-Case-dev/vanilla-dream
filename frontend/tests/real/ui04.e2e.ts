import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { expect, test } from '@playwright/test';
import type { APIRequestContext, Page } from '@playwright/test';

const STATE_FILE =
  process.env.VD_UI04_STATE_FILE ??
  path.join(os.tmpdir(), 'opencode', 'vd06-ui04-real', 'state.json');
const ICECAST = 'http://127.0.0.1:8101';

interface StandState {
  queue_link_dir: string;
  internal_token: string;
  admin_password: string;
  backend: string;
}

let stand: StandState;
let storage: Awaited<ReturnType<APIRequestContext['storageState']>>;
let csrf = '';
let p1 = '';
let p2 = '';
let p3 = '';
let tracks: string[] = [];

const silentMp3 = (() => {
  const header = Buffer.from([0xff, 0xfb, 0x90, 0x00]);
  const frame = Buffer.concat([header, Buffer.alloc(417 - 4)]);
  return (index: number) =>
    Buffer.concat(Array.from({ length: 760 + index * 7 }, () => frame));
})();

function authHeaders(): Record<string, string> {
  return { 'X-CSRF-Token': csrf };
}

async function waitStand(): Promise<StandState> {
  await expect
    .poll(() => fs.existsSync(STATE_FILE), { timeout: 60_000 })
    .toBe(true);
  return JSON.parse(fs.readFileSync(STATE_FILE, 'utf-8')) as StandState;
}

async function apiGet(request: APIRequestContext, url: string) {
  const response = await request.get(url, { headers: authHeaders() });
  expect(response.ok(), `${url}: ${response.status()}`).toBe(true);
  return response.json();
}

async function apiPost(request: APIRequestContext, url: string, data?: unknown) {
  const response = await request.post(url, { data, headers: authHeaders() });
  expect(response.ok(), `${url}: ${response.status()}`).toBe(true);
  return response.json();
}

async function stationState(request: APIRequestContext): Promise<Record<string, any>> {
  return apiGet(request, '/api/admin/station/state');
}

async function waitStation(
  request: APIRequestContext,
  predicate: (state: Record<string, any>) => boolean,
): Promise<Record<string, any>> {
  let latest: Record<string, any> = {};
  await expect
    .poll(
      async () => {
        latest = await stationState(request);
        return predicate(latest);
      },
      { timeout: 30_000 },
    )
    .toBe(true);
  return latest;
}

async function mount(request: APIRequestContext, on: boolean): Promise<void> {
  const response = await request.get(`${ICECAST}/control?mount=${on ? 1 : 0}`);
  expect(response.ok()).toBe(true);
}

async function unitControl(request: APIRequestContext, value: string): Promise<void> {
  const response = await request.get(`${ICECAST}/control?unit=${value}`);
  expect(response.ok()).toBe(true);
  await apiGet(request, '/api/admin/station/status');
}

async function startHead(page: Page): Promise<void> {
  const queue = await apiGet(page.request, '/api/admin/queue');
  const item = queue.items?.[0] ?? queue.current;
  expect(item, 'queue must contain a position to start').toBeTruthy();
  const link = path.join(stand.queue_link_dir, `${item.id}.mp3`);
  const response = await page.request.post(
    `${stand.backend}/api/internal/engine/track-start`,
    {
      form: { f: link, ts: `${Date.now() / 1000}` },
      headers: { 'X-Internal-Token': stand.internal_token },
    },
  );
  expect(response.ok(), await response.text()).toBe(true);
  // Refresh the cached runtime status immediately instead of waiting a tick.
  await apiGet(page.request, '/api/admin/station/status');
}

async function ensureLive(page: Page, playlistId: string): Promise<void> {
  await mount(page.request, true);
  const current = await stationState(page.request);
  if (
    current.status === 'on_air' &&
    current.desired === 'playing' &&
    current.effective_source?.playlist_id === playlistId
  ) {
    return;
  }
  await apiPost(page.request, `/api/admin/playlists/${playlistId}/play`, { mode: 'now' });
  await startHead(page);
  await waitStation(page.request, (value) => value.status === 'on_air');
}

test.describe.configure({ mode: 'serial' });

test.afterAll(async ({ request }) => {
  // Детерминированная уборка temp-корня стенда (Windows webServer kill).
  try {
    await request.get(`${ICECAST}/control?shutdown=1`, { timeout: 2_000 });
  } catch {
    /* стенд уже завершился */
  }
});

test.beforeAll(async ({ request }) => {
  stand = await waitStand();
  const login = await request.post('/api/auth/login', {
    data: { password: stand.admin_password },
  });
  expect(login.ok(), await login.text()).toBe(true);
  csrf = (await login.json()).csrf_token;
  storage = await request.storageState();

  const uploads: string[] = [];
  for (let index = 0; index < 4; index += 1) {
    const response = await request.post('/api/admin/tracks/upload', {
      multipart: {
        file: {
          name: `ui04-${index}.mp3`,
          mimeType: 'audio/mpeg',
          buffer: silentMp3(index),
        },
      },
      headers: authHeaders(),
    });
    expect(response.ok(), `upload ${index}: ${response.status()}`).toBe(true);
    uploads.push((await response.json()).track.id);
  }
  tracks = uploads;

  p1 = (await apiPost(request, '/api/admin/playlists', { name: 'UI-04 ночной' })).playlist.id;
  p2 = (await apiPost(request, '/api/admin/playlists', { name: 'UI-04 утренний' })).playlist.id;
  await apiPost(request, `/api/admin/playlists/${p1}/tracks`, {
    track_ids: [uploads[0], uploads[1]],
  });
  await apiPost(request, `/api/admin/playlists/${p2}/tracks`, {
    track_ids: [uploads[2], uploads[3]],
  });
  for (const id of [p1, p2]) {
    await request.patch(`/api/admin/playlists/${id}`, {
      data: { repeat_mode: 'all' },
      headers: authHeaders(),
    });
  }
});

test.beforeEach(async ({ context }) => {
  await context.clearCookies();
  await context.addCookies(storage.cookies);
});

test('UI-04 primary action follows the effective real source', async ({ page }) => {
  const consoleErrors: string[] = [];
  page.on('console', (message) => {
    if (message.type() === 'error') consoleErrors.push(message.text());
  });

  await mount(page.request, true);
  await apiPost(page.request, `/api/admin/playlists/${p1}/play`, { mode: 'now' });
  await startHead(page);
  let state = await waitStation(page.request, (value) => value.status === 'on_air');
  expect(state.effective_source.playlist_id).toBe(p1);

  await page.goto(`/admin/playlists/${p1}`);
  const primary = page.locator('.playlist-head__actions .playlist-air-btn');
  await expect(primary).toHaveText(/^В эфире$/);
  await expect(primary).toBeDisabled();
  await expect(primary).toHaveClass(/is-live/);
  await expect(page.locator('.playlist-live-marker')).toContainText('Сейчас в эфире');

  // Другой плейлист при работающей станции — обычное доступное действие.
  await page.goto(`/admin/playlists/${p2}`);
  await expect(primary).toHaveText(/^В эфир$/);
  await expect(primary).toBeEnabled();
  await expect(primary).toHaveClass(/btn--primary/);

  // Ожидание после текущей композиции: ещё не «В эфире», повтор недоступен.
  await page.getByRole('button', { name: 'Варианты запуска плейлиста' }).click();
  await page.getByRole('menuitem', { name: 'После текущего трека' }).click();
  await expect(primary).toHaveText(/^Ожидает эфира$/);
  await expect(primary).toBeDisabled();
  await expect(primary).toHaveClass(/is-awaiting/);
  await expect(page.locator('.playlist-awaiting-marker')).toContainText('Ожидает переключения');
  await waitStation(page.request, (value) => value.pending_source?.playlist_id === p2);

  await startHead(page);
  state = await waitStation(
    page.request,
    (value) => value.effective_source?.playlist_id === p2 && value.pending_source === null,
  );
  expect(state.status).toBe('on_air');
  await expect(primary).toHaveText(/^В эфире$/, { timeout: 20_000 });
  await expect(primary).toBeDisabled();

  // Остановка: сохранённый выбранный источник, но не доказательство эфира.
  await page
    .getByRole('button', { name: 'Остановить эфир для всех слушателей' })
    .click();
  state = await waitStation(page.request, (value) => value.desired === 'stopped');
  expect(state.effective_source.playlist_id).toBe(p2);
  await expect(page.locator('.playlist-selected-marker')).toContainText('Выбран');
  await expect(primary).toHaveText(/^Запустить эфир$/);
  await expect(primary).toBeEnabled();
  await expect(primary).toHaveClass(/btn--primary/);

  // Возобновление: сначала честное ожидание запуска, без зелёного «В эфире».
  await primary.click();
  const starting = await waitStation(
    page.request,
    (value) => value.desired === 'playing' && value.status !== 'off',
  );
  expect(['starting', 'no_music']).toContain(starting.status);
  if (starting.status === 'no_music') expect(starting.reason).toBe('engine_starting');
  await expect(primary).toHaveText(/^Ожидает эфира$/, { timeout: 20_000 });
  await expect(primary).toBeDisabled();
  await expect(primary).not.toHaveClass(/is-live/);
  await expect(primary).not.toHaveClass(/btn--success/);
  await expect(page.locator('.playlist-awaiting-marker')).toContainText(
    /Эфир запускается|Переподключение/,
  );
  await startHead(page);
  await waitStation(page.request, (value) => value.status === 'on_air');
  await expect(primary).toHaveText(/^В эфире$/, { timeout: 20_000 });

  // Ручная вставка не деактивирует действующий программный плейлист.
  await apiPost(page.request, `/api/admin/tracks/${tracks[0]}/play-next`);
  await startHead(page);
  await apiGet(page.request, '/api/admin/station/status');
  await expect
    .poll(async () => {
      const live = await apiGet(page.request, '/api/public/now-playing');
      return live.source?.kind ?? null;
    })
    .toBe('manual');
  await expect(primary).toHaveText(/^В эфире$/, { timeout: 20_000 });

  // Временное переопределение: активен другой источник, его страница честно live.
  await apiPost(page.request, '/api/admin/station/override', {
    kind: 'playlist',
    playlist_id: p1,
    scope: 'indefinite',
  });
  await waitStation(page.request, (value) => value.override?.playlist_id === p1);
  await page.goto(`/admin/playlists/${p1}`);
  await expect(primary).toHaveText(/^В эфире$/, { timeout: 20_000 });
  await expect(page.locator('.banner--accent')).toContainText('Временное переключение');
  await apiGet(page.request, '/api/admin/station/state');
  await page.request.delete('/api/admin/station/override', { headers: authHeaders() });
  await waitStation(page.request, (value) => value.override === null);

  // Ошибка команды: подтверждённое состояние возвращается, кнопка снова доступна.
  await page.goto(`/admin/playlists/${p2}`);
  await waitStation(page.request, (value) => value.effective_source?.playlist_id === p2);
  await page.goto(`/admin/playlists/${p1}`);
  await expect(primary).toHaveText(/^В эфир$/);
  let aborted = false;
  await page.route(`**/api/admin/playlists/${p1}/play`, async (route) => {
    if (!aborted) {
      aborted = true;
      await route.abort('failed');
      return;
    }
    await route.continue();
  });
  await primary.click();
  await expect(page.locator('.toast')).toContainText(/связ|сервер|Не удалось/i);
  await expect(primary).toHaveText(/^В эфир$/);
  await expect(primary).toBeEnabled();
  await page.unroute(`**/api/admin/playlists/${p1}/play`);

  // Ожидаемый сетевой сбой от route.abort не считается ошибкой приложения.
  const unexpectedConsoleErrors = consoleErrors.filter(
    (message) => !/ERR_FAILED|Failed to load resource/.test(message),
  );
  expect(unexpectedConsoleErrors).toEqual([]);
});

test('technical silence keeps the station broadcasting but never claims the playlist is playing', async ({
  page,
}) => {
  await mount(page.request, true);
  p3 = (await apiPost(page.request, '/api/admin/playlists', { name: 'UI-04 тишина' })).playlist
    .id;
  await apiPost(page.request, `/api/admin/playlists/${p3}/tracks`, {
    track_ids: [tracks[1]],
  });
  await apiPost(page.request, `/api/admin/playlists/${p3}/play`, { mode: 'now' });
  await startHead(page);
  await waitStation(page.request, (value) => value.status === 'on_air');

  const primary = page.locator('.playlist-head__actions .playlist-air-btn');
  await page.goto(`/admin/playlists/${p3}`);
  await expect(primary).toHaveText(/^В эфире$/);

  // Настоящая техническая тишина: источник пуст, но станция вещает.
  await apiPost(page.request, '/api/admin/station/stop');
  await waitStation(page.request, (value) => value.desired === 'stopped');
  const removed = await page.request.delete(
    `/api/admin/playlists/${p3}/tracks/${tracks[1]}`,
    { headers: authHeaders() },
  );
  expect(removed.ok(), removed.status().toString()).toBe(true);
  await apiPost(page.request, '/api/admin/station/start');
  await waitStation(page.request, (value) => value.desired === 'playing');
  const silent = await waitStation(page.request, (value) => value.status === 'no_music');
  expect(silent.reason).toBe('playlist_empty');
  // Станция подтверждённо вещает: владелец не останавливал эфир.
  expect(silent.desired).toBe('playing');
  const now = await apiGet(page.request, '/api/public/now-playing');
  expect(now.track).toBeNull();
  expect(now.station.status).toBe('no_music');
  expect(now.station.desired).toBe('playing');

  // Но этот плейлист музыку не воспроизводит: ни зелёной кнопки, ни «В эфире».
  await expect(primary).toHaveText(/^Запустить эфир$/, { timeout: 20_000 });
  await expect(primary).toBeDisabled();
  await expect(primary).not.toHaveClass(/is-live/);
  await expect(primary).not.toHaveClass(/btn--success/);
  await expect(page.locator('.playlist-live-marker')).toHaveCount(0);
  await expect(page.locator('.playlist-selected-marker')).toContainText('Пустой плейлист');
  // Нижняя панель и страница согласованы: станция вещает, плейлист пуст.
  await expect(page.locator('.player-bar .pb-air__text')).toHaveText('Пустой плейлист');
});

test('error exposes recovery and reconnecting never claims live', async ({ page }) => {
  await ensureLive(page, p2);
  const primary = page.locator('.playlist-head__actions .playlist-air-btn');
  await page.goto(`/admin/playlists/${p2}`);
  await expect(primary).toHaveText(/^В эфире$/);

  // Реальная ошибка движка: не зелёный «В эфире», но повторный запуск доступен.
  await unitControl(page.request, 'failed');
  const failed = await waitStation(page.request, (value) => value.status === 'error');
  expect(failed.effective_source.playlist_id).toBe(p2);
  await expect(primary).toHaveText(/^В эфир$/, { timeout: 25_000 });
  await expect(primary).toBeEnabled();
  await expect(primary).not.toHaveClass(/is-live/);
  await expect(primary).not.toHaveClass(/btn--success/);
  await expect(page.locator('.playlist-error-marker')).toContainText('Ошибка эфира');

  // Восстановление: backend видит неактивный юнит и действительно стартует.
  await unitControl(page.request, 'inactive');
  await primary.click();
  const recovered = await waitStation(
    page.request,
    (value) => value.desired === 'playing' && value.status !== 'error' && value.status !== 'off',
  );
  expect(['starting', 'no_music']).toContain(recovered.status);
  await expect(primary).toHaveText(/^Ожидает эфира$/, { timeout: 20_000 });
  await expect(primary).toBeDisabled();
  await expect(primary).not.toHaveClass(/is-live/);
  await expect(page.locator('.playlist-awaiting-marker')).toContainText(
    /Эфир запускается|Переподключение/,
  );
  await mount(page.request, true);
  await startHead(page);
  await waitStation(page.request, (value) => value.status === 'on_air');
  await expect(primary).toHaveText(/^В эфире$/);

  // Переподключение потока: ожидание, а не ложный зелёный эфир.
  await apiPost(page.request, '/api/admin/station/stop');
  await waitStation(page.request, (value) => value.desired === 'stopped');
  await mount(page.request, false);
  await page.goto(`/admin/playlists/${p2}`);
  await expect(primary).toHaveText(/^Запустить эфир$/);
  await primary.click();
  const reconnecting = await waitStation(
    page.request,
    (value) => value.status === 'reconnecting',
  );
  expect(reconnecting.reason).toBe('mount_missing');
  await expect(primary).toHaveText(/^Ожидает эфира$/, { timeout: 25_000 });
  await expect(primary).toBeDisabled();
  await expect(primary).not.toHaveClass(/is-live/);
  await expect(page.locator('.playlist-awaiting-marker')).toContainText('Переподключение');
  await mount(page.request, true);
  await startHead(page);
  await waitStation(page.request, (value) => value.status === 'on_air');
});

test('UI-07 silence and reconnecting states render consistently at three viewports', async ({
  page,
}) => {
  const consoleErrors: string[] = [];
  page.on('console', (message) => {
    if (message.type() === 'error') consoleErrors.push(message.text());
  });
  const shots = path.join(path.dirname(STATE_FILE), 'shots');
  fs.mkdirSync(shots, { recursive: true });
  const primary = page.locator('.playlist-head__actions .playlist-air-btn');
  const widths: Record<string, Record<string, number>> = {};

  const capture = async (name: string, viewport: string) => {
    const overflow = await page.evaluate(() => ({
      width: document.documentElement.scrollWidth,
      inner: window.innerWidth,
    }));
    expect(overflow.width, `${name}@${viewport} horizontal overflow`).toBeLessThanOrEqual(
      overflow.inner + 1,
    );
    widths[viewport] = widths[viewport] ?? {};
    widths[viewport][name] = (await primary.boundingBox())?.width ?? 0;
    await page.screenshot({
      path: path.join(shots, `${name}-${viewport}.png`),
      fullPage: true,
    });
  };

  // Пустой источник при вещающей станции: playlist_empty.
  await mount(page.request, true);
  const p4 = (await apiPost(page.request, '/api/admin/playlists', { name: 'UI-07 тишина' }))
    .playlist.id;
  await apiPost(page.request, `/api/admin/playlists/${p4}/tracks`, {
    track_ids: [tracks[2]],
  });
  await apiPost(page.request, `/api/admin/playlists/${p4}/play`, { mode: 'now' });
  await startHead(page);
  await waitStation(
    page.request,
    (value) => value.status === 'on_air' && value.effective_source?.playlist_id === p4,
  );
  await apiPost(page.request, '/api/admin/station/stop');
  await waitStation(page.request, (value) => value.desired === 'stopped');
  const removed = await page.request.delete(
    `/api/admin/playlists/${p4}/tracks/${tracks[2]}`,
    { headers: authHeaders() },
  );
  expect(removed.ok(), removed.status().toString()).toBe(true);
  await apiPost(page.request, '/api/admin/station/start');
  await waitStation(
    page.request,
    (value) => value.status === 'no_music' && value.reason === 'playlist_empty',
  );

  for (const [width, height, label] of [
    [1920, 1080, '1920x1080'],
    [1366, 768, '1366x768'],
    [390, 844, '390x844'],
  ] as const) {
    await page.setViewportSize({ width, height });
    await page.goto(`/admin/playlists/${p4}`);
    await expect(primary).toHaveText(/^Запустить эфир$/);
    await expect(primary).toBeDisabled();
    await expect(primary).not.toHaveClass(/is-live/);
    await expect(page.locator('.playlist-selected-marker')).toContainText('Пустой плейлист');
    await capture('silence-empty', label);
  }

  // Переход в переподключение приходит из станции, а не по F5.
  await apiPost(page.request, '/api/admin/station/stop');
  await waitStation(page.request, (value) => value.desired === 'stopped');
  await mount(page.request, false);
  await page.setViewportSize({ width: 1920, height: 1080 });
  await page.goto(`/admin/playlists/${p2}`);
  await expect(primary).toHaveText(/^В эфир$/);
  await page.evaluate(() => {
    (window as unknown as { __vdProbe?: string }).__vdProbe = 'kept';
  });
  await apiPost(page.request, `/api/admin/playlists/${p2}/play`, { mode: 'now' });
  await waitStation(page.request, (value) => value.status === 'reconnecting');
  await expect(primary).toHaveText(/^Ожидает эфира$/, { timeout: 25_000 });
  await expect(page.locator('.playlist-awaiting-marker')).toContainText('Переподключение');
  const probe = await page.evaluate(
    () => (window as unknown as { __vdProbe?: string }).__vdProbe ?? null,
  );
  expect(probe).toBe('kept');

  for (const [width, height, label] of [
    [1920, 1080, '1920x1080'],
    [1366, 768, '1366x768'],
    [390, 844, '390x844'],
  ] as const) {
    await page.setViewportSize({ width, height });
    await page.goto(`/admin/playlists/${p2}`);
    await expect(primary).toHaveText(/^Ожидает эфира$/);
    await expect(page.locator('.playlist-awaiting-marker')).toContainText('Переподключение');
    await capture('reconnecting', label);
  }

  for (const [viewport, states] of Object.entries(widths)) {
    const values = Object.values(states);
    expect(values).toHaveLength(2);
    expect(
      Math.max(...values) - Math.min(...values),
      `${viewport} width drift between states`,
    ).toBeLessThan(2);
  }
  const unexpectedConsoleErrors = consoleErrors.filter(
    (message) => !/ERR_FAILED|Failed to load resource/.test(message),
  );
  expect(unexpectedConsoleErrors).toEqual([]);

  // Возвращаем подтверждённый эфир для последующих сценариев.
  await mount(page.request, true);
  await startHead(page);
  await waitStation(page.request, (value) => value.status === 'on_air');
});

test('UI-04 button states keep size and layout at three viewports', async ({ page }) => {
  const consoleErrors: string[] = [];
  page.on('console', (message) => {
    if (message.type() === 'error') consoleErrors.push(message.text());
  });
  const shots = path.join(path.dirname(STATE_FILE), 'shots');
  fs.mkdirSync(shots, { recursive: true });
  const primary = page.locator('.playlist-head__actions .playlist-air-btn');

  const widths: Record<string, Record<string, number>> = {};

  const capture = async (name: string, viewport: string) => {
    const overflow = await page.evaluate(() => ({
      width: document.documentElement.scrollWidth,
      inner: window.innerWidth,
    }));
    expect(overflow.width, `${name}@${viewport} horizontal overflow`).toBeLessThanOrEqual(
      overflow.inner + 1,
    );
    widths[viewport] = widths[viewport] ?? {};
    widths[viewport][name] = (await primary.boundingBox())?.width ?? 0;
    await page.screenshot({
      path: path.join(shots, `${name}-${viewport}.png`),
      fullPage: true,
    });
  };

  for (const [width, height, label] of [
    [1920, 1080, '1920x1080'],
    [1366, 768, '1366x768'],
    [390, 844, '390x844'],
  ] as const) {
    await page.setViewportSize({ width, height });

    await ensureLive(page, p2);
    await page.goto(`/admin/playlists/${p2}`);
    await expect(primary).toHaveText(/^В эфире$/);
    await capture('live', label);

    // Обычный запуск p1.
    await page.goto(`/admin/playlists/${p1}`);
    await expect(primary).toHaveText(/^В эфир$/);
    await capture('launch', label);

    // Ожидание переключения на p1.
    await apiPost(page.request, `/api/admin/playlists/${p1}/play`, { mode: 'next' });
    await waitStation(page.request, (value) => value.pending_source?.playlist_id === p1);
    await expect(primary).toHaveText(/^Ожидает эфира$/, { timeout: 20_000 });
    await capture('pending', label);
    // Снять ожидание, вернув действующий источник без перезапуска.
    await apiPost(page.request, `/api/admin/playlists/${p2}/play`, { mode: 'now' });
    await waitStation(page.request, (value) => value.pending_source === null);

    // Остановка: сохранённый p2, но не эфир.
    await apiPost(page.request, '/api/admin/station/stop');
    await waitStation(page.request, (value) => value.desired === 'stopped');
    await page.goto(`/admin/playlists/${p2}`);
    await expect(primary).toHaveText(/^Запустить эфир$/);
    await capture('resume', label);

    // Запуск: до подтверждения это ожидание, а не зелёная «В эфире».
    await primary.click();
    await expect(primary).toHaveText(/^Ожидает эфира$/, { timeout: 20_000 });
    await capture('starting', label);
    await startHead(page);
    await waitStation(page.request, (value) => value.status === 'on_air');

    // Ошибка движка: красный бейдж и доступное восстановление, не live.
    await unitControl(page.request, 'failed');
    await page.reload();
    await expect(primary).toHaveText(/^В эфир$/, { timeout: 20_000 });
    await expect(page.locator('.playlist-error-marker')).toContainText('Ошибка эфира');
    await capture('error', label);
    await unitControl(page.request, 'auto');
  }

  for (const [viewport, states] of Object.entries(widths)) {
    const values = Object.values(states);
    expect(values).toHaveLength(6);
    expect(
      Math.max(...values) - Math.min(...values),
      `${viewport} width drift between states`,
    ).toBeLessThan(2);
  }
  const unexpectedConsoleErrors = consoleErrors.filter(
    (message) => !/ERR_FAILED|Failed to load resource/.test(message),
  );
  expect(unexpectedConsoleErrors).toEqual([]);
});
