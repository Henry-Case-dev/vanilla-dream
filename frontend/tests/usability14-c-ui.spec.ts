import { expect, test } from '@playwright/test';
import type { APIRequestContext, Page } from '@playwright/test';

const BASE = process.env.VD_TEST_BASE || 'http://127.0.0.1:4199';
const COOKIE = { cookie: 'mock_session=1' };
const STATION = '/api/admin/stations/vanilla-dream';

test.beforeEach(async ({ context, request }) => {
  await request.get(`${BASE}/api/mock/reset`);
  await context.clearCookies();
  await context.addCookies([{ name: 'mock_session', value: '1', url: BASE }]);
});

function audioFrame(): Buffer {
  const frame = Buffer.alloc(417);
  frame.set([0xff, 0xfb, 0x90, 0x00]);
  return Buffer.concat(Array(950).fill(frame));
}

async function publishAudio(page: Page): Promise<{ connections: () => number }> {
  let connections = 0;
  page.on('request', (request) => {
    if (/\/radio\.mp3(\?|$)/.test(request.url())) connections += 1;
  });
  await page.route('**/radio.mp3*', async (route) => {
    await route.fulfill({ contentType: 'audio/mpeg', body: audioFrame() });
  });
  return { connections: () => connections };
}

async function setMockC(request: APIRequestContext, params: Record<string, string | number>): Promise<void> {
  const query = new URLSearchParams();
  for (const [key, value] of Object.entries(params)) query.set(key, String(value));
  const response = await request.get(`${BASE}/api/mock/c?${query.toString()}`);
  expect(response.ok()).toBe(true);
}

async function addStation(request: APIRequestContext, slug: string, name: string): Promise<void> {
  const response = await request.get(
    `${BASE}/api/mock/station-extra?slug=${encodeURIComponent(slug)}&name=${encodeURIComponent(name)}&desired=playing`,
  );
  expect(response.ok()).toBe(true);
}

async function stationState(request: APIRequestContext): Promise<Record<string, unknown>> {
  const response = await request.get(`${BASE}${STATION}/station/state`, { headers: COOKIE });
  expect(response.ok()).toBe(true);
  return (await response.json()) as Record<string, unknown>;
}

async function stationRevision(request: APIRequestContext): Promise<number> {
  return Number((await stationState(request)).state_revision);
}

interface PlaylistDetailPayload {
  playlist: {
    id: string;
    name: string;
    track_count: number;
    repeat_mode: string;
    tracks: Array<{ id: string; title: string }>;
  };
}

async function playlistDetail(
  request: APIRequestContext,
  id: string,
): Promise<PlaylistDetailPayload> {
  const response = await request.get(`${BASE}${STATION}/playlists/${id}`, { headers: COOKIE });
  expect(response.ok()).toBe(true);
  return (await response.json()) as PlaylistDetailPayload;
}

async function createPlaylist(request: APIRequestContext, name: string): Promise<string> {
  const response = await request.post(`${BASE}${STATION}/playlists`, {
    headers: COOKIE,
    data: { name },
  });
  expect(response.status()).toBe(201);
  const body = (await response.json()) as { playlist: { id: string } };
  return body.playlist.id;
}

async function rotationState(request: APIRequestContext): Promise<{
  mode: string;
  items: Array<{ playlist_id: string }>;
  state_revision: number;
}> {
  const response = await request.get(`${BASE}${STATION}/rotation`, { headers: COOKIE });
  expect(response.ok()).toBe(true);
  return (await response.json()) as { mode: string; items: Array<{ playlist_id: string }>; state_revision: number };
}

async function putRotation(
  request: APIRequestContext,
  payload: { mode: string; items: Array<Record<string, unknown>> },
): Promise<{ status: number; body: Record<string, unknown> }> {
  const current = await rotationState(request);
  const response = await request.put(`${BASE}${STATION}/rotation`, {
    headers: COOKIE,
    data: { ...payload, state_revision: current.state_revision },
  });
  return { status: response.status(), body: (await response.json()) as Record<string, unknown> };
}

async function createReadyBackup(request: APIRequestContext): Promise<string> {
  const created = await request.post(`${BASE}/api/platform/backups`, {
    headers: COOKIE,
    data: { station_id: 'st_vanilladream', type: 'settings_data' },
  });
  expect(created.status()).toBe(202);
  const body = (await created.json()) as { backup: { id: string } };
  const id = body.backup.id;
  for (let attempt = 0; attempt < 6; attempt += 1) {
    const listResponse = await request.get(`${BASE}/api/platform/backups`, { headers: COOKIE });
    const list = (await listResponse.json()) as { backups: Array<{ id: string; status: string }> };
    const item = list.backups.find((entry) => entry.id === id);
    if (item?.status === 'ready') return id;
  }
  throw new Error('backup did not become ready');
}

test('C-1 deleted station in open admin tab stops audio, hides controls and sends no mutations', async ({
  page,
  request,
}) => {
  const audio = await publishAudio(page);
  await page.goto('/admin/stations/vanilla-dream');
  await expect(page.getByRole('heading', { name: 'Vanilla Dream Radio' })).toBeVisible();
  await page.locator('.pb-local .icon-btn').first().click();
  await expect(page.locator('.pb-local .icon-btn').first()).toHaveClass(/is-active/, {
    timeout: 15_000,
  });
  await expect(page.locator('.pb-local__status')).toHaveText('');
  await expect(page.locator('.player-bar')).not.toContainText('Локально');
  await expect
    .poll(async () =>
      page.locator('audio').evaluate((element: HTMLAudioElement) => element.currentSrc || element.src),
    )
    .toContain('/vanilla-dream/radio.mp3');

  const mutations: string[] = [];
  page.on('request', (req) => {
    const method = req.method();
    const path = new URL(req.url()).pathname;
    if (method !== 'GET' && path.startsWith(STATION)) mutations.push(`${method} ${path}`);
  });

  const removed = await request.delete(`${BASE}${STATION}`, {
    headers: COOKIE,
    data: { confirm_name: 'Vanilla Dream Radio' },
  });
  expect(removed.ok()).toBe(true);
  mutations.length = 0;

  await expect(page.locator('.state__title')).toHaveText('Станция не найдена или удалена', {
    timeout: 15_000,
  });
  await expect(page.getByRole('link', { name: 'Доступные станции' })).toBeVisible();
  await expect(page.locator('.player-bar')).toHaveCount(0);
  await expect(page.locator('.source-control')).toHaveCount(0);
  await expect
    .poll(async () =>
      page.locator('audio').evaluate((element: HTMLAudioElement) =>
        element.paused && !element.getAttribute('src'),
      ),
    )
    .toBe(true);

  const connectionsAfterStop = audio.connections();
  await page.waitForTimeout(1800);
  expect(audio.connections()).toBe(connectionsAfterStop);
  expect(mutations).toEqual([]);

  await page.getByRole('link', { name: 'Доступные станции' }).click();
  await expect(page).toHaveURL(/\/admin\/all-stations$/);
  await expect(page.getByRole('heading', { name: 'Все станции' })).toBeVisible();
  await expect(page.locator('.station-row').filter({ hasText: 'Vanilla Dream Radio' })).toHaveCount(0);
});

test('C-1 public player stops local audio when station is deleted and shows a stable not-found state', async ({
  page,
  request,
}) => {
  const audio = await publishAudio(page);
  await page.goto('/vanilla-dream/');
  await expect(page.locator('.public-hero__title')).toHaveText('Ночной трамвай');
  await page.locator('.play-fab').first().click();
  await expect
    .poll(async () =>
      page.locator('audio').evaluate((element: HTMLAudioElement) => element.currentSrc || element.src),
    )
    .toContain('/vanilla-dream/radio.mp3');

  const removed = await request.delete(`${BASE}${STATION}`, {
    headers: COOKIE,
    data: { confirm_name: 'Vanilla Dream Radio' },
  });
  expect(removed.ok()).toBe(true);
  await expect(page.getByText('Станция не найдена')).toBeVisible({ timeout: 15_000 });
  await expect
    .poll(async () =>
      page.locator('audio').evaluate((element: HTMLAudioElement) =>
        element.paused && !element.getAttribute('src'),
      ),
    )
    .toBe(true);
  const connectionsAfterStop = audio.connections();
  await page.waitForTimeout(1800);
  expect(audio.connections()).toBe(connectionsAfterStop);
});

test('C-1 revoked station access closes controls, stops audio and offers a safe transition', async ({
  page,
  request,
}) => {
  await request.get(`${BASE}/api/mock/set-user?role=admin&username=ops&stations=vanilla-dream`);
  const audio = await publishAudio(page);
  await page.goto('/admin/stations/vanilla-dream');
  await expect(page.getByRole('heading', { name: 'Vanilla Dream Radio' })).toBeVisible();
  await page.locator('.pb-local .icon-btn').first().click();
  await expect(page.locator('.pb-local .icon-btn').first()).toHaveClass(/is-active/, {
    timeout: 15_000,
  });
  await expect(page.locator('.pb-local__status')).toHaveText('');
  await expect(page.locator('.player-bar')).not.toContainText('Локально');

  await request.get(`${BASE}/api/mock/set-user?role=admin&username=ops&stations=other-radio`);
  await page.locator('.sidebar').getByRole('link', { name: 'Настройки' }).click();
  await expect(page.locator('.state__title')).toHaveText('Доступ к станции отозван', {
    timeout: 15_000,
  });
  await expect(page.getByRole('link', { name: 'Доступные станции' })).toBeVisible();
  await expect(page.locator('.player-bar')).toHaveCount(0);
  await expect(page.locator('.page-loader')).toHaveCount(0);
  await expect
    .poll(async () =>
      page.locator('audio').evaluate((element: HTMLAudioElement) =>
        element.paused && !element.getAttribute('src'),
      ),
    )
    .toBe(true);
  await expect.poll(() => audio.connections()).toBeGreaterThan(0);
});

test('C-2 station settings show runtime_apply failure and retry until recovery without false success', async ({
  page,
  request,
}) => {
  await setMockC(request, { config_runtime_apply: 'unreachable', config_apply: 'unreachable' });
  await page.goto('/admin/stations/vanilla-dream/settings');
  await page.getByLabel('Название станции').fill('Новое имя без применения');
  await page.locator('.settings-panel').filter({ has: page.getByRole('heading', { name: 'О станции' }) })
    .getByRole('button', { name: 'Сохранить', exact: true }).click();

  const about = page.locator('.settings-panel').filter({ has: page.getByRole('heading', { name: 'О станции' }) });
  await expect(about.locator('.save-state--warning')).toContainText('Сохранено, но не применено на станции');
  await expect(about.getByRole('alert')).toContainText('Сохранено, но не применено на станции');
  await expect(about.getByRole('alert')).toContainText('служба станции недоступна');
  await expect(page.locator('.toast--success').filter({ hasText: 'Изменения сохранены' })).toHaveCount(0);
  // The persistent cause lives in the ApplyOutcomeNotice; it is not duplicated by an error toast.
  await expect(page.locator('.toast--error')).toHaveCount(0);
  expect((await (await request.get(`${BASE}${STATION}/config`, { headers: COOKIE })).json()).name).toBe('Новое имя без применения');

  const applyRequests: string[] = [];
  page.on('request', (req) => {
    if (req.method() === 'POST' && new URL(req.url()).pathname === `${STATION}/config/apply`) {
      applyRequests.push(req.postData() ?? '');
    }
  });
  const retry = about.getByRole('button', { name: 'Повторить применение' });
  await expect(retry).toBeEnabled();
  await retry.click();
  await expect(about.getByRole('alert')).toContainText('служба станции недоступна');
  await expect(about.getByRole('alert')).toContainText('ID ошибки: err_apply_unreachable_mock');
  await expect(about.getByRole('button', { name: 'Повторить применение' })).toBeEnabled();
  await expect(page.locator('.toast--success').filter({ hasText: 'Настройки применены на станции' })).toHaveCount(0);

  await setMockC(request, { config_runtime_apply: '', config_apply: '' });
  await about.getByRole('button', { name: 'Повторить применение' }).click();
  await expect(page.locator('.toast--success').filter({ hasText: 'Настройки применены на станции' }).last()).toBeVisible();
  await expect(about.getByRole('alert')).toHaveCount(0);
  await expect(about.locator('.save-state')).toHaveText('Сохранено');
  expect(applyRequests).toEqual(['', '']);
});

test('C-2 network error while saving station form keeps the draft for retry', async ({ page }) => {
  await page.goto('/admin/stations/vanilla-dream/settings');
  let failedOnce = false;
  await page.route('**/api/admin/stations/vanilla-dream/config', async (route) => {
    if (route.request().method() === 'PUT' && !failedOnce) {
      failedOnce = true;
      await route.abort('failed');
      return;
    }
    await route.continue();
  });
  const nameInput = page.getByLabel('Название станции');
  await nameInput.fill('Черновик при обрыве связи');
  const about = page.locator('.settings-panel').filter({ has: page.getByRole('heading', { name: 'О станции' }) });
  await about.getByRole('button', { name: 'Сохранить', exact: true }).click();
  await expect(about.locator('.save-state--error')).toContainText('Нет связи с сервером');
  await expect(nameInput).toHaveValue('Черновик при обрыве связи');
  await about.getByRole('button', { name: 'Сохранить', exact: true }).click();
  await expect(page.locator('.toast--success').filter({ hasText: 'Изменения сохранены' })).toBeVisible();
  await expect(about.locator('.save-state')).toHaveText('Сохранено');
});

test('C-2 bitrate restart_required gives assigned admin a product restart action for only this station', async ({
  page,
  request,
}) => {
  await addStation(request, 'second-radio', 'Второе радио');
  const neighborBefore = (await (
    await request.get(`${BASE}/api/admin/stations/second-radio/config`, { headers: COOKIE })
  ).json()) as { revision: number; effective: { bitrate: number } };
  await request.get(`${BASE}/api/mock/set-user?role=admin&username=ops&stations=vanilla-dream`);
  await setMockC(request, { config_runtime_apply: 'restart' });
  await page.goto('/admin/stations/vanilla-dream/settings');
  const broadcast = page.locator('.settings-panel').filter({ has: page.getByRole('heading', { name: 'Вещание' }) });
  const paths: string[] = [];
  page.on('request', (req) => {
    if (req.method() !== 'GET') paths.push(new URL(req.url()).pathname);
  });

  await broadcast.getByLabel('Битрейт').selectOption('192');
  await broadcast.getByRole('button', { name: 'Сохранить вещание' }).click();
  const dialog = page.getByRole('dialog', { name: 'Изменить битрейт этой станции?' });
  await expect(dialog).toContainText('затрагивает только эту станцию');
  await expect(dialog).toContainText('короткий перезапуск');
  await expect(dialog).not.toContainText('попросите владельца');
  await expect(dialog).not.toContainText('блоке «Движок»');
  await dialog.getByRole('button', { name: 'Сохранить', exact: true }).click();
  await expect(broadcast.locator('.save-state--warning')).toContainText('требуется перезапуск движка');
  const notice = broadcast.locator('.banner--warning');
  await expect(notice).toContainText('Новый битрейт вступит в силу после короткого перезапуска движка этой станции');
  await expect(notice).toContainText('Другие станции не затрагиваются');
  await expect(notice).not.toContainText('попросите владельца');
  await expect(page.locator('.toast--success').filter({ hasText: 'Изменения сохранены' })).toHaveCount(0);
  const restartAction = notice.getByRole('button', { name: 'Перезапустить эфир для применения битрейта' });
  await expect(restartAction).toBeEnabled();
  await restartAction.click();
  await expect(page.locator('.toast--success').filter({ hasText: 'Битрейт применён на станции' }).last()).toBeVisible();
  await expect(broadcast.locator('.banner--warning')).toHaveCount(0);
  await expect(broadcast.locator('.save-state')).toHaveText('Сохранено');
  expect(paths.filter((path) => path.endsWith('/config/apply'))).toEqual([
    `${STATION}/config/apply`,
  ]);
  expect(paths.some((path) => path.includes('second-radio'))).toBe(false);
  expect(paths.some((path) => path.includes('/station/restart'))).toBe(false);
  expect(paths.some((path) => path.includes('/platform/stations/'))).toBe(false);
  let config = (await (await request.get(`${BASE}${STATION}/config`, { headers: COOKIE })).json()) as {
    effective: { bitrate: number };
  };
  expect(config.effective.bitrate).toBe(192);

  // Диалог также умеет сразу сохранить и перезапустить эфир.
  await broadcast.getByLabel('Битрейт').selectOption('160');
  await broadcast.getByRole('button', { name: 'Сохранить вещание' }).click();
  const secondDialog = page.getByRole('dialog', { name: 'Изменить битрейт этой станции?' });
  await secondDialog.getByRole('button', { name: 'Сохранить и перезапустить эфир' }).click();
  await expect(page.locator('.toast--success').filter({ hasText: 'Битрейт применён на станции' }).last()).toBeVisible();
  await expect(broadcast.locator('.banner--warning')).toHaveCount(0);
  config = (await (await request.get(`${BASE}${STATION}/config`, { headers: COOKIE })).json()) as {
    effective: { bitrate: number };
  };
  expect(config.effective.bitrate).toBe(160);
  await expect(page.locator('.toast--info').filter({ hasText: 'перезапустите эфир' })).toHaveCount(0);

  // Соседняя станция не изменилась ни по ревизии, ни по настройкам.
  await request.get(`${BASE}/api/mock/set-user?username=owner&role=owner`);
  const neighborAfter = (await (
    await request.get(`${BASE}/api/admin/stations/second-radio/config`, { headers: COOKIE })
  ).json()) as { revision: number; effective: { bitrate: number } };
  expect(neighborAfter.revision).toBe(neighborBefore.revision);
  expect(neighborAfter.effective.bitrate).toBe(neighborBefore.effective.bitrate);
});

test('C-2 bitrate retry reports maintenance with ID and keeps retry until recovery', async ({
  page,
  request,
}) => {
  await setMockC(request, { config_runtime_apply: 'restart' });
  await page.goto('/admin/stations/vanilla-dream/settings');
  const broadcast = page.locator('.settings-panel').filter({ has: page.getByRole('heading', { name: 'Вещание' }) });
  await broadcast.getByLabel('Битрейт').selectOption('192');
  await broadcast.getByRole('button', { name: 'Сохранить вещание' }).click();
  const dialog = page.getByRole('dialog', { name: 'Изменить битрейт этой станции?' });
  await dialog.getByRole('button', { name: 'Сохранить', exact: true }).click();
  const notice = broadcast.locator('.banner--warning');
  await expect(notice.getByRole('button', { name: 'Перезапустить эфир для применения битрейта' })).toBeVisible();

  await request.get(`${BASE}/api/mock/station-services?maintenance=1`);
  await notice.getByRole('button', { name: 'Перезапустить эфир для применения битрейта' }).click();
  const failure = broadcast.getByRole('alert');
  await expect(failure).toContainText('техническом обслуживании');
  await expect(failure).toContainText('ID ошибки: err_apply_maintenance_mock');
  await expect(failure.getByRole('button', { name: 'Повторить применение' })).toBeEnabled();
  await expect(page.locator('.toast--success').filter({ hasText: 'Битрейт применён на станции' })).toHaveCount(0);

  await request.get(`${BASE}/api/mock/station-services?maintenance=0`);
  await failure.getByRole('button', { name: 'Повторить применение' }).click();
  await expect(page.locator('.toast--success').filter({ hasText: 'Битрейт применён на станции' }).last()).toBeVisible();
  await expect(broadcast.getByRole('alert')).toHaveCount(0);
  await expect(broadcast.locator('.banner--warning')).toHaveCount(0);
  const config = (await (await request.get(`${BASE}${STATION}/config`, { headers: COOKIE })).json()) as {
    effective: { bitrate: number };
  };
  expect(config.effective.bitrate).toBe(192);
});

test('C-2 stopped station bitrate apply never starts broadcast', async ({ page, request }) => {
  await request.get(`${BASE}/api/mock/station?desired=stopped`);
  await setMockC(request, { config_runtime_apply: 'restart' });
  await page.goto('/admin/stations/vanilla-dream/settings');
  const broadcast = page.locator('.settings-panel').filter({ has: page.getByRole('heading', { name: 'Вещание' }) });
  await broadcast.getByLabel('Битрейт').selectOption('192');
  await broadcast.getByRole('button', { name: 'Сохранить вещание' }).click();
  const dialog = page.getByRole('dialog', { name: 'Изменить битрейт этой станции?' });
  await expect(dialog).toContainText('Станция остановлена');
  await expect(dialog).toContainText('эфир не запускается');
  await expect(dialog.getByRole('button', { name: 'Сохранить и перезапустить эфир' })).toHaveCount(0);
  await dialog.getByRole('button', { name: 'Сохранить', exact: true }).click();
  const notice = broadcast.locator('.banner--warning');
  await expect(notice).toContainText('Станция остановлена');
  await expect(notice).toContainText('перезапуск не требуется');
  const paths: string[] = [];
  page.on('request', (req) => {
    if (req.method() !== 'GET') paths.push(new URL(req.url()).pathname);
  });
  await notice.getByRole('button', { name: 'Применить настройки' }).click();
  await expect(page.locator('.toast--success').filter({ hasText: 'Битрейт применён на станции' }).last()).toBeVisible();
  await expect(broadcast.locator('.banner--warning')).toHaveCount(0);
  const state = await stationState(request);
  expect(state.desired).toBe('stopped');
  expect(state.status).toBe('off');
  expect(paths.some((path) => path.endsWith('/station/start'))).toBe(false);
  expect(paths.filter((path) => path.endsWith('/config/apply'))).toEqual([
    `${STATION}/config/apply`,
  ]);
});

test('C-2 station ANU save surfaces runtime_apply failure and retries without re-entering key', async ({
  page,
  request,
}) => {
  await setMockC(request, { config_runtime_apply: 'unreachable', config_apply: 'unreachable' });
  await page.goto('/admin/stations/vanilla-dream/settings');
  const card = page.locator('.settings-panel.quantum-card');
  await card.getByRole('button', { name: 'Подключить свой ключ', exact: true }).click();
  await card.getByLabel('API-ключ', { exact: true }).fill('anu-valid-key');
  await card.getByRole('button', { name: 'Сохранить ключ', exact: true }).click();
  await expect(card.getByRole('alert')).toContainText('Сохранено, но не применено на станции');
  await expect(card.getByText('Ключ проверен', { exact: true })).toHaveCount(0);
  const retry = card.getByRole('button', { name: 'Повторить применение' });
  await expect(retry).toBeEnabled();
  await retry.click();
  await expect(card.getByRole('alert')).toContainText('ID ошибки: err_apply_unreachable_mock');
  await setMockC(request, { config_runtime_apply: '', config_apply: '' });
  await card.getByRole('button', { name: 'Повторить применение' }).click();
  await expect(page.locator('.toast--success').filter({ hasText: 'Настройки применены на станции' })).toBeVisible();
  await expect(card.getByRole('alert')).toHaveCount(0);
  expect((await (await request.get(`${BASE}${STATION}/config`, { headers: COOKIE })).json()).anu.mode).toBe('own');
});

test('C-2 platform defaults and global ANU show partial/restart apply_results and retry', async ({
  page,
  request,
}) => {
  await addStation(request, 'second-radio', 'Второе радио');
  await page.goto('/admin/settings/platform');
  const platformApplyRequests: Array<{ path: string; body: string | null }> = [];
  page.on('request', (req) => {
    if (req.method() === 'POST' && new URL(req.url()).pathname === '/api/platform/effective-settings/apply') {
      platformApplyRequests.push({ path: new URL(req.url()).pathname, body: req.postData() });
    }
  });
  await setMockC(request, { defaults_apply: 'partial' });
  const defaults = page.locator('.settings-panel').filter({
    has: page.getByRole('heading', { name: 'Настройки по умолчанию' }),
  });
  await defaults.getByLabel('Битрейт по умолчанию').selectOption('160');
  await defaults.getByRole('button', { name: 'Сохранить', exact: true }).click();
  const defaultsAlert = defaults.getByRole('alert');
  await expect(defaultsAlert).toContainText('Настройки применены не на всех станциях (1 из 2)');
  await expect(defaultsAlert).toContainText('Второе радио');
  await expect(defaultsAlert).toContainText('служба станции недоступна');
  await expect(page.locator('.toast--success').filter({ hasText: 'Настройки по умолчанию сохранены' })).toHaveCount(0);

  // Повторная доставка сохраняет ошибку, пока станция недоступна, и восстанавливается без формы.
  await setMockC(request, { effective_apply: 'fail' });
  await defaults.getByRole('button', { name: 'Повторить применение' }).click();
  await expect(defaultsAlert).toContainText('ни одна станция не получила изменения');
  await expect(defaultsAlert.getByRole('button', { name: 'Повторить применение' })).toBeEnabled();
  await setMockC(request, { effective_apply: '' });
  await defaultsAlert.getByRole('button', { name: 'Повторить применение' }).click();
  await expect(page.locator('.toast--success').filter({ hasText: 'Настройки применены на всех станциях' }).last()).toBeVisible();
  await expect(defaults.getByRole('alert')).toHaveCount(0);

  await setMockC(request, { defaults_apply: 'restart', effective_apply: 'restart' });
  await defaults.getByLabel('Битрейт по умолчанию').selectOption('192');
  await defaults.getByRole('button', { name: 'Сохранить', exact: true }).click();
  const restartNotice = defaults.locator('.banner--warning').filter({
    hasText: 'Сохранено, но для части станций требуется перезапуск движка',
  });
  await expect(restartNotice).toBeVisible();
  await expect(restartNotice).toContainText('Vanilla Dream Radio');
  await expect(restartNotice).toContainText('Второе радио');
  await restartNotice.getByRole('button', { name: 'Повторить применение' }).click();
  await expect(defaults.locator('.banner--warning').filter({ hasText: 'Второе радио' })).toBeVisible();
  await setMockC(request, { effective_apply: '' });
  await defaults.locator('.banner--warning').getByRole('button', { name: 'Повторить применение' }).click();
  await expect(page.locator('.toast--success').filter({ hasText: 'Настройки применены на всех станциях' }).last()).toBeVisible();
  await expect(defaults.getByRole('alert')).toHaveCount(0);
  await expect(defaults.locator('.banner--warning')).toHaveCount(0);

  await setMockC(request, { anu_apply: 'partial', effective_apply: '' });
  const anu = page.locator('.settings-panel.quantum-card').filter({
    has: page.getByRole('heading', { name: 'Квантовое перемешивание' }),
  });
  await anu.getByLabel('API-ключ', { exact: true }).fill('platform-key');
  await anu.getByRole('button', { name: 'Сохранить ключ', exact: true }).click();
  await expect(anu.getByRole('alert')).toContainText('Настройки применены не на всех станциях (1 из 2)');
  await expect(anu.getByRole('alert')).toContainText('Второе радио');
  await expect(page.locator('.toast--success').filter({ hasText: 'Общий ключ ANU сохранён' })).toHaveCount(0);
  const keyRequestsBeforeRetry = ((await (await request.get(`${BASE}/api/mock/randomness-log`)).json()) as {
    requests: Array<{ path: string }>;
  }).requests.length;
  await anu.getByRole('button', { name: 'Повторить применение' }).click();
  await expect(page.locator('.toast--success').filter({ hasText: 'Настройки применены на всех станциях' }).last()).toBeVisible();
  await expect(anu.getByRole('alert')).toHaveCount(0);
  const keyRequestsAfterRetry = ((await (await request.get(`${BASE}/api/mock/randomness-log`)).json()) as {
    requests: Array<{ path: string }>;
  }).requests.length;
  expect(keyRequestsAfterRetry).toBe(keyRequestsBeforeRetry);
  expect(platformApplyRequests.length).toBeGreaterThanOrEqual(4);
  expect(platformApplyRequests.every((entry) => entry.body === null || entry.body === '')).toBe(true);
});

test('C-2 disk reserve minimum and Settings storage warning use server values', async ({
  page,
  request,
}) => {
  await setMockC(request, { min_reserve_bytes: 2 * 1024 ** 3 });
  await page.goto('/admin/settings/platform');
  const reservePanel = page.locator('.settings-panel').filter({
    has: page.getByRole('heading', { name: 'Системный резерв диска' }),
  });
  const input = reservePanel.getByLabel('Резерв, ГБ');
  await input.fill('1');
  await expect(reservePanel.getByRole('button', { name: 'Сохранить резерв' })).toBeDisabled();
  await expect(reservePanel).toContainText('минимум:');
  await input.fill('3');
  await reservePanel.getByRole('button', { name: 'Сохранить резерв' }).click();
  await expect(page.locator('.toast--success').filter({ hasText: 'Системный резерв диска сохранён' })).toBeVisible();

  // Ошибка сервера при устаревшем минимуме показывается без фиктивного успеха.
  await request.get(`${BASE}/api/mock/disk?free=100000&system_reserve=200000`);
  await page.goto('/admin/stations/vanilla-dream/settings');
  const storage = page.locator('.settings-panel').filter({ has: page.getByRole('heading', { name: 'Хранилище' }) });
  await expect(storage.getByText('Мало свободного места')).toBeVisible({ timeout: 15_000 });
  await expect(storage).toContainText('меньше системного резерва');
});

test('C-2 server validation error for disk reserve is displayed', async ({
  page,
  request,
}) => {
  await page.goto('/admin/settings/platform');
  const reservePanel = page.locator('.settings-panel').filter({
    has: page.getByRole('heading', { name: 'Системный резерв диска' }),
  });
  await expect(reservePanel.getByLabel('Резерв, ГБ')).toHaveValue('3');
  await setMockC(request, { min_reserve_bytes: 2 * 1024 ** 3 });
  await reservePanel.getByLabel('Резерв, ГБ').fill('1');
  await reservePanel.getByRole('button', { name: 'Сохранить резерв' }).click();
  await expect(reservePanel.getByRole('alert')).toContainText('не может быть меньше');
  await expect(page.locator('.toast--success').filter({ hasText: 'Системный резерв диска сохранён' })).toHaveCount(0);
});

test('C-3 rotation refresh updates a clean draft, guards unsaved changes and resolves conflicts explicitly', async ({
  page,
  request,
}) => {
  expect(
    (
      await putRotation(request, {
        mode: 'sequential',
        items: [
          { playlist_id: 'p1', enabled: true, track_count: 1 },
          { playlist_id: 'p2', enabled: true, track_count: 1 },
        ],
      })
    ).status,
  ).toBe(200);
  await page.goto('/admin/stations/vanilla-dream/playlists?tab=rotation');
  const panel = page.locator('.rotation-panel');
  await expect(panel.locator('.rotation-row')).toHaveCount(2);
  await expect(panel.locator('.rotation-row__name').first()).toHaveText('Ночной сиреневый');

  // Внешнее изменение и «Обновить» без черновика обновляют draft.
  expect(
    (
      await putRotation(request, {
        mode: 'random',
        items: [
          { playlist_id: 'p2', enabled: true, track_count: 1 },
          { playlist_id: 'p1', enabled: true, track_count: 1 },
        ],
      })
    ).status,
  ).toBe(200);
  await panel.getByRole('button', { name: 'Обновить', exact: true }).click();
  await expect(panel.getByLabel('Режим ротации')).toHaveValue('random');
  await expect(panel.locator('.rotation-row__name').first()).toHaveText('Утренний свет');

  // Грязный draft не теряется при внешнем изменении, показывается конфликт.
  await panel.getByRole('button', { name: 'Ниже' }).first().click();
  await expect(panel.locator('.rotation-row__name').first()).toHaveText('Ночной сиреневый');
  expect(
    (
      await putRotation(request, {
        mode: 'sequential',
        items: [
          { playlist_id: 'p2', enabled: true, track_count: 1 },
          { playlist_id: 'p1', enabled: true, track_count: 1 },
        ],
      })
    ).status,
  ).toBe(200);
  await panel.getByRole('button', { name: 'Обновить', exact: true }).click();
  await expect(panel.locator('.banner--danger')).toContainText('Ротация изменена другим администратором');
  await expect(panel.locator('.rotation-row__name').first()).toHaveText('Ночной сиреневый');
  await expect(panel.getByLabel('Режим ротации')).toHaveValue('random');

  // «Применить мои поверх» явно сохраняет черновик с актуальной ревизией.
  await panel.getByRole('button', { name: 'Применить мои поверх' }).click();
  await expect(page.locator('.toast--success').filter({ hasText: 'Ротация сохранена' })).toBeVisible();
  const saved = (await (await request.get(`${BASE}${STATION}/rotation`, { headers: COOKIE })).json()) as {
    mode: string;
    items: Array<{ playlist_id: string }>;
  };
  expect(saved.mode).toBe('random');
  expect(saved.items.map((item) => item.playlist_id)).toEqual(['p1', 'p2']);

  // Уход со страницы с несохранённым draft требует подтверждения.
  await panel.getByRole('button', { name: 'Ниже' }).first().click();
  await page.locator('.sidebar').getByRole('link', { name: 'Обзор' }).click();
  const guard = page.getByRole('dialog', { name: 'Есть несохранённые изменения' });
  await expect(guard).toBeVisible();
  await guard.getByRole('button', { name: 'Остаться' }).click();
  await expect(panel).toBeVisible();

});

test('C-3 rotation save reconciles external conflict, handles real 409 stale_state without overwriting and shows engine pending', async ({
  page,
  request,
}) => {
  expect(
    (
      await putRotation(request, {
        mode: 'sequential',
        items: [{ playlist_id: 'p1', enabled: true, track_count: 1 }],
      })
    ).status,
  ).toBe(200);
  await page.goto('/admin/stations/vanilla-dream/playlists?tab=rotation');
  const panel = page.locator('.rotation-panel');
  await expect(panel.locator('.rotation-row')).toHaveCount(1);
  const putBodies: Array<Record<string, unknown>> = [];
  page.on('request', (req) => {
    if (
      req.method() === 'PUT' &&
      new URL(req.url()).pathname === `${STATION}/rotation`
    ) {
      putBodies.push(JSON.parse(req.postData() ?? '{}') as Record<string, unknown>);
    }
  });
  await panel.getByRole('button', { name: 'Убрать из ротации' }).click();
  await expect(panel.locator('.rotation-row')).toHaveCount(0);

  // Внешнее изменение до сохранения: preflight показывает конфликт и не перезаписывает сервер.
  expect(
    (
      await putRotation(request, {
        mode: 'random',
        items: [
          { playlist_id: 'p2', enabled: true, track_count: 1 },
          { playlist_id: 'p1', enabled: true, track_count: 1 },
        ],
      })
    ).status,
  ).toBe(200);
  await panel.getByRole('button', { name: 'Сохранить', exact: true }).click();
  await expect(panel.locator('.banner--danger')).toContainText('Ротация изменена другим администратором');
  await expect(panel.locator('.rotation-row')).toHaveCount(0);
  let current = await rotationState(request);
  expect(current.mode).toBe('random');
  expect(current.items.map((item) => item.playlist_id)).toEqual(['p2', 'p1']);
  expect(putBodies).toHaveLength(0);

  // Второй администратор меняет ротацию ещё раз: «Применить мои поверх» получает
  // настоящий 409 stale_state из несовпавшей state_revision и не затирает сервер.
  expect(
    (
      await putRotation(request, {
        mode: 'sequential',
        items: [{ playlist_id: 'p2', enabled: true, track_count: 1 }],
      })
    ).status,
  ).toBe(200);
  await panel.getByRole('button', { name: 'Применить мои поверх' }).click();
  await expect(
    page.locator('.toast--error').filter({ hasText: 'Ротация изменена другим администратором' }),
  ).toBeVisible();
  await expect(panel.locator('.banner--danger')).toContainText('Ротация изменена другим администратором');
  current = await rotationState(request);
  expect(current.mode).toBe('sequential');
  expect(current.items.map((item) => item.playlist_id)).toEqual(['p2']);
  expect(putBodies).toHaveLength(1);
  expect(typeof putBodies[0]?.state_revision).toBe('number');

  await panel.getByRole('button', { name: 'Применить мои поверх' }).click();
  await expect(page.locator('.toast--success').filter({ hasText: 'Ротация сохранена' })).toBeVisible();
  current = await rotationState(request);
  expect(current.mode).toBe('sequential');
  expect(current.items).toHaveLength(0);
  expect(putBodies).toHaveLength(2);
  expect(putBodies.every((body) => typeof body.state_revision === 'number')).toBe(true);

  await setMockC(request, { rotation_sync: 'pending' });
  await panel.getByLabel('Добавить плейлист').selectOption('p1');
  await panel.getByRole('button', { name: 'Добавить', exact: true }).click();
  await expect(panel.locator('.rotation-row')).toHaveCount(1);
  await panel.getByRole('button', { name: 'Сохранить', exact: true }).click();
  await expect(page.locator('.toast--info').filter({ hasText: 'применяется движком' })).toBeVisible();
  await expect(panel.getByRole('status').filter({ hasText: 'применяется движком' })).toBeVisible();
  await expect(page.locator('.toast--success').filter({ hasText: 'Ротация сохранена' })).toHaveCount(0);
  expect(putBodies).toHaveLength(3);
  expect(putBodies.every((body) => typeof body.state_revision === 'number')).toBe(true);
});

test('C-5 deleting an active backup shows cancelling then deletes after confirmation', async ({
  page,
  request,
}) => {
  await setMockC(request, { backup_hold: 1 });
  await page.goto('/admin/platform');
  const card = page.locator('.settings-panel').filter({
    has: page.getByRole('heading', { name: 'Резервные копии' }),
  });
  await card.getByRole('button', { name: 'Создать копию' }).click();
  const create = page.getByRole('dialog', { name: 'Создать резервную копию' });
  await create.getByRole('button', { name: 'Создать', exact: true }).click();
  await expect(create).toBeHidden();
  const row = card.locator('.backup-row');
  await expect(row).toHaveCount(1);
  await row.getByRole('button', { name: /Удалить копию/ }).click();
  const confirm = page.getByRole('dialog', { name: 'Удалить резервную копию?' });
  const deleteResponse = page.waitForResponse(
    (response) =>
      response.url().includes('/api/platform/backups/') && response.request().method() === 'DELETE',
  );
  await confirm.getByRole('button', { name: 'Удалить', exact: true }).click();
  expect((await deleteResponse).status()).toBe(202);
  await expect(confirm).toBeHidden();
  await expect(page.locator('.toast--info').filter({ hasText: 'Отмена и удаление резервной копии запущены' })).toBeVisible();
  await expect(page.locator('.toast--success').filter({ hasText: 'Резервная копия удалена' })).toHaveCount(0);
  await expect(card.getByRole('status').filter({ hasText: 'отменяется перед удалением' })).toBeVisible();
  await expect(page.locator('.toast--success').filter({ hasText: 'Резервная копия удалена' })).toBeVisible({
    timeout: 15_000,
  });
  await expect(card.locator('.backup-row')).toHaveCount(0);
});

test('C-5 restore reports runtime failure and settings push failure without success', async ({
  page,
  request,
}) => {
  await createReadyBackup(request);
  await page.goto('/admin/platform');
  const card = page.locator('.settings-panel').filter({
    has: page.getByRole('heading', { name: 'Резервные копии' }),
  });
  const row = card.locator('.backup-row');
  await expect(row).toHaveCount(1);

  await setMockC(request, { restore_runtime: 'restart_failed' });
  await row.getByRole('button', { name: 'Восстановить' }).click();
  const first = page.getByRole('dialog', { name: 'Восстановить станцию из копии?' });
  await first.getByRole('button', { name: 'Восстановить', exact: true }).click();
  await expect(card.getByRole('alert')).toContainText('служба не перезапущена');
  await expect(card.getByRole('alert')).toContainText('не удалось перезапустить службу станции');
  await expect(page.locator('.toast--success').filter({ hasText: 'Станция восстановлена из копии' })).toHaveCount(0);

  await setMockC(request, { restore_runtime: 'applied', restore_push: 'failed' });
  await row.getByRole('button', { name: 'Восстановить' }).click();
  const second = page.getByRole('dialog', { name: 'Восстановить станцию из копии?' });
  await second.getByRole('button', { name: 'Восстановить', exact: true }).click();
  await expect(card.getByRole('alert')).toContainText('настройки не применены на станции');
  await expect(card.getByRole('alert')).toContainText('служба станции недоступна');
});

test('C-4 source mode, temporary override and schedule send revisions, reconcile stale conflicts and show pending', async ({
  page,
  request,
}) => {
  const mutationBodies: Array<{ path: string; body: Record<string, unknown> }> = [];
  page.on('request', (req) => {
    if (req.method() === 'GET') return;
    const path = new URL(req.url()).pathname;
    if (
      !path.endsWith('/station/mode') &&
      !path.endsWith('/station/override') &&
      !path.includes('/schedule')
    ) {
      return;
    }
    const raw = req.postData();
    if (!raw) return;
    try {
      mutationBodies.push({ path, body: JSON.parse(raw) as Record<string, unknown> });
    } catch {
      /* не-JSON тело */
    }
  });

  await page.goto('/admin/stations/vanilla-dream');
  await expect(page.locator('.source-control')).toBeVisible();
  await setMockC(request, { mode_sync: 'pending' });
  await page.locator('.segmented').getByRole('button', { name: 'Автоматически' }).click();
  await expect(page.locator('.source-control__notice').filter({ hasText: 'применяется движком' })).toBeVisible();
  await expect(page.locator('.toast--info').filter({ hasText: 'Источник сохранён, применяется движком' })).toBeVisible();
  const modeBodies = () => mutationBodies.filter((entry) => entry.path.endsWith('/station/mode'));
  await expect.poll(() => modeBodies().length).toBe(1);
  expect(typeof modeBodies()[0]?.body.state_revision).toBe('number');

  // Настоящий stale-конфликт: другой администратор меняет state_revision до обработки запроса.
  await setMockC(request, { mode_sync: '' });
  let bumped = false;
  await page.route('**/api/admin/stations/vanilla-dream/station/mode', async (route) => {
    if (!bumped) {
      bumped = true;
      await request.get(`${BASE}/api/mock/station?status=on_air&reason=playing&bump=1`);
    }
    await route.continue();
  });
  await page.locator('.segmented').getByRole('button', { name: 'Плейлист' }).click();
  const staleSource = page.locator('.source-control__error');
  await expect(staleSource).toContainText('Состояние источника обновлено — повторите выбор');
  await expect(page.locator('.broadcast-action__error')).toHaveCount(0);
  await expect(page.locator('.toast--error')).toHaveCount(0);
  expect((await stationState(request)).mode).toBe('auto');
  await page.unroute('**/api/admin/stations/vanilla-dream/station/mode');
  await expect(page.locator('.segmented').getByRole('button', { name: 'Плейлист' })).toBeEnabled();
  await page.locator('.segmented').getByRole('button', { name: 'Плейлист' }).click();
  await expect.poll(async () => (await stationState(request)).mode).toBe('playlist');
  await expect.poll(() => modeBodies().length).toBeGreaterThanOrEqual(3);
  expect(modeBodies().every((entry) => typeof entry.body.state_revision === 'number')).toBe(true);

  await setMockC(request, { override_sync: 'pending' });
  await page.getByRole('button', { name: 'Временное переключение' }).click();
  const dialog = page.getByRole('dialog', { name: 'Временное переключение' });
  await dialog.getByLabel('Плейлист').selectOption('p2');
  await dialog.getByRole('button', { name: 'Включить' }).click();
  await expect(page.locator('.toast--info').filter({ hasText: 'Временное переключение сохранено, применяется движком' })).toBeVisible();
  const banner = page.locator('.banner--accent');
  await expect(banner).toContainText('Временное переключение');
  await banner.getByRole('button', { name: /Вернуться к/ }).click();
  await expect(page.locator('.toast--info').filter({ hasText: 'Завершение переключения сохранено, применяется движком' })).toBeVisible();
  const overrideBodies = () => mutationBodies.filter((entry) => entry.path.endsWith('/station/override'));
  await expect.poll(() => overrideBodies().length).toBe(2);
  expect(overrideBodies().every((entry) => typeof entry.body.state_revision === 'number')).toBe(true);

  await setMockC(request, { override_sync: '', schedule_sync: 'pending' });
  await page.goto('/admin/stations/vanilla-dream/schedule');
  await expect(page.getByRole('heading', { name: 'Правила расписания' })).toBeVisible();
  await page.getByRole('button', { name: 'Добавить', exact: true }).click();
  const ruleDialog = page.getByRole('dialog', { name: 'Новое правило' });
  await ruleDialog.getByLabel('Название').fill('Ночное правило');
  await ruleDialog.getByRole('button', { name: 'Сохранить', exact: true }).click();
  await expect(ruleDialog).toBeHidden();
  await expect(page.locator('.toast--info').filter({ hasText: 'Правило создано, применяется движком' })).toBeVisible();
  await expect(page.locator('.rules-table').getByText('Ночное правило')).toBeVisible();
  const scheduleCreateBodies = () =>
    mutationBodies.filter((entry) => entry.path === `${STATION}/schedule`);
  await expect.poll(() => scheduleCreateBodies().length).toBe(1);
  expect(typeof scheduleCreateBodies()[0]?.body.state_revision).toBe('number');

  await setMockC(request, { schedule_sync: '' });
  const currentSchedule = (await (
    await request.get(`${BASE}${STATION}/schedule`, { headers: COOKIE })
  ).json()) as { state_revision: number; rules: Array<{ name: string }> };
  const externalCreate = await request.post(`${BASE}${STATION}/schedule`, {
    headers: COOKIE,
    data: {
      name: 'Чужое правило',
      playlist_id: 'p2',
      use_rotation: false,
      days: [1],
      start: '10:00',
      end: '11:00',
      enabled: true,
      priority: 0,
      transition: 'after_track',
      state_revision: currentSchedule.state_revision,
    },
  });
  expect(externalCreate.ok()).toBe(true);
  await page.getByRole('button', { name: 'Добавить', exact: true }).click();
  const staleDialog = page.getByRole('dialog', { name: 'Новое правило' });
  await staleDialog.getByLabel('Название').fill('Повтор после конфликта');
  await staleDialog.getByRole('button', { name: 'Сохранить', exact: true }).click();
  await expect(
    page.locator('.toast--error').filter({ hasText: 'Состояние устарело. Обновлено — повторите действие.' }),
  ).toBeVisible();
  await expect(staleDialog).toBeVisible();
  await expect(page.locator('.rules-table').getByText('Повтор после конфликта')).toHaveCount(0);
  await expect(page.locator('.rules-table').getByText('Чужое правило')).toBeVisible();
  await staleDialog.getByRole('button', { name: 'Сохранить', exact: true }).click();
  await expect(staleDialog).toBeHidden();
  await expect(page.locator('.rules-table').getByText('Повтор после конфликта')).toBeVisible();
  expect(scheduleCreateBodies().length).toBe(3);
  expect(scheduleCreateBodies().every((entry) => typeof entry.body.state_revision === 'number')).toBe(true);
});

test('C-4 application=error is displayed as failure, not as pending engine application', async ({
  page,
  request,
}) => {
  await setMockC(request, { mode_sync: 'failed' });
  await page.goto('/admin/stations/vanilla-dream');
  await expect(page.locator('.source-control')).toBeVisible();
  await page.locator('.segmented').getByRole('button', { name: 'Автоматически' }).click();
  await expect(page.locator('.source-control__error')).toContainText(
    'Источник сохранён, но движок не подтвердил применение',
  );
  await expect(
    page.locator('.source-control__notice').filter({
      hasText: 'Источник сохранён, но движок не подтвердил применение',
    }),
  ).toHaveCount(0);
  await expect(page.locator('.toast--error')).toHaveCount(0);
  await expect(page.locator('.toast--info').filter({ hasText: 'применяется движком' })).toHaveCount(0);

  await setMockC(request, { schedule_sync: 'failed' });
  await page.goto('/admin/stations/vanilla-dream/schedule');
  await expect(page.getByRole('heading', { name: 'Правила расписания' })).toBeVisible();
  await page.getByRole('button', { name: 'Добавить', exact: true }).click();
  const ruleDialog = page.getByRole('dialog', { name: 'Новое правило' });
  await ruleDialog.getByLabel('Название').fill('Ошибка движка');
  await ruleDialog.getByRole('button', { name: 'Сохранить', exact: true }).click();
  await expect(ruleDialog).toBeHidden();
  await expect(
    page.locator('.toast--error').filter({ hasText: 'Правило создано, но движок не подтвердил применение' }),
  ).toBeVisible();
  await expect(page.locator('.toast--info').filter({ hasText: 'применяется движком' })).toHaveCount(0);
});

test('C-1/F2 mutations require state_revision and reject stale or missing revision without side effects', async ({
  page,
  request,
}) => {
  let state = await stationState(request);
  const r0 = Number(state.state_revision);
  let response = await request.put(`${BASE}${STATION}/station/mode`, {
    headers: COOKIE,
    data: { mode: 'auto' },
  });
  expect(response.status()).toBe(422);
  response = await request.put(`${BASE}${STATION}/station/mode`, {
    headers: COOKIE,
    data: { mode: 'auto', state_revision: 'bad' },
  });
  expect(response.status()).toBe(422);
  response = await request.put(`${BASE}${STATION}/station/mode`, {
    headers: COOKIE,
    data: { mode: 'auto', state_revision: r0 },
  });
  expect(response.status()).toBe(200);
  state = await stationState(request);
  const r1 = Number(state.state_revision);
  expect(r1).toBeGreaterThan(r0);
  response = await request.put(`${BASE}${STATION}/station/mode`, {
    headers: COOKIE,
    data: { mode: 'playlist', playlist_id: 'p2', state_revision: r0 },
  });
  expect(response.status()).toBe(409);
  const conflict = (await response.json()) as {
    detail: { code: string; state_revision: number };
  };
  expect(conflict.detail.code).toBe('stale_state');
  expect(conflict.detail.state_revision).toBe(r1);
  state = await stationState(request);
  expect(state.mode).toBe('auto');
  expect(state.state_revision).toBe(r1);

  // Override POST/DELETE.
  response = await request.post(`${BASE}${STATION}/station/override`, {
    headers: COOKIE,
    data: { kind: 'playlist', scope: 'indefinite', playlist_id: 'p2' },
  });
  expect(response.status()).toBe(422);
  response = await request.post(`${BASE}${STATION}/station/override`, {
    headers: COOKIE,
    data: { kind: 'playlist', scope: 'indefinite', playlist_id: 'p2', state_revision: r1 },
  });
  expect(response.status()).toBe(200);
  state = await stationState(request);
  const r2 = Number(state.state_revision);
  response = await request.post(`${BASE}${STATION}/station/override`, {
    headers: COOKIE,
    data: { kind: 'playlist', scope: 'indefinite', playlist_id: 'p1', state_revision: r1 },
  });
  expect(response.status()).toBe(409);
  state = await stationState(request);
  expect((state.override as { playlist_id: string }).playlist_id).toBe('p2');
  response = await request.delete(`${BASE}${STATION}/station/override`, {
    headers: COOKIE,
    data: {},
  });
  expect(response.status()).toBe(422);
  response = await request.delete(`${BASE}${STATION}/station/override`, {
    headers: COOKIE,
    data: { state_revision: r1 },
  });
  expect(response.status()).toBe(409);
  state = await stationState(request);
  expect(state.override).not.toBeNull();
  response = await request.delete(`${BASE}${STATION}/station/override`, {
    headers: COOKIE,
    data: { state_revision: r2 },
  });
  expect(response.status()).toBe(200);
  state = await stationState(request);
  expect(state.override).toBeNull();
  const r3 = Number(state.state_revision);
  expect(r3).toBeGreaterThan(r2);

  // Schedule POST/PATCH/DELETE.
  let schedule = (await (
    await request.get(`${BASE}${STATION}/schedule`, { headers: COOKIE })
  ).json()) as { state_revision: number; rules: Array<{ id: string }> };
  const sr0 = schedule.state_revision;
  const rulePayload = {
    name: 'API правило',
    playlist_id: 'p2',
    use_rotation: false,
    days: [1],
    start: '09:00',
    end: '10:00',
    enabled: true,
    priority: 0,
    transition: 'after_track',
  };
  response = await request.post(`${BASE}${STATION}/schedule`, {
    headers: COOKIE,
    data: rulePayload,
  });
  expect(response.status()).toBe(422);
  response = await request.post(`${BASE}${STATION}/schedule`, {
    headers: COOKIE,
    data: { ...rulePayload, state_revision: sr0 },
  });
  expect(response.ok()).toBe(true);
  schedule = (await (
    await request.get(`${BASE}${STATION}/schedule`, { headers: COOKIE })
  ).json()) as { state_revision: number; rules: Array<{ id: string }> };
  expect(schedule.rules).toHaveLength(1);
  expect(schedule.state_revision).toBeGreaterThan(sr0);
  const sr1 = schedule.state_revision;
  response = await request.post(`${BASE}${STATION}/schedule`, {
    headers: COOKIE,
    data: { ...rulePayload, name: 'Второе правило', state_revision: sr0 },
  });
  expect(response.status()).toBe(409);
  schedule = (await (
    await request.get(`${BASE}${STATION}/schedule`, { headers: COOKIE })
  ).json()) as { state_revision: number; rules: Array<{ id: string }> };
  expect(schedule.rules).toHaveLength(1);
  const ruleId = schedule.rules[0]?.id ?? '';
  response = await request.patch(`${BASE}${STATION}/schedule/${ruleId}`, {
    headers: COOKIE,
    data: { name: 'Без ревизии' },
  });
  expect(response.status()).toBe(422);
  response = await request.delete(`${BASE}${STATION}/schedule/${ruleId}`, {
    headers: COOKIE,
    data: { state_revision: sr0 },
  });
  expect(response.status()).toBe(409);
  schedule = (await (
    await request.get(`${BASE}${STATION}/schedule`, { headers: COOKIE })
  ).json()) as { state_revision: number; rules: Array<{ id: string }> };
  expect(schedule.rules).toHaveLength(1);
  expect(schedule.state_revision).toBe(sr1);

  // Rotation PUT.
  let rotation = await rotationState(request);
  const rr0 = rotation.state_revision;
  response = await request.put(`${BASE}${STATION}/rotation`, {
    headers: COOKIE,
    data: { mode: 'random', items: [] },
  });
  expect(response.status()).toBe(422);
  response = await request.put(`${BASE}${STATION}/rotation`, {
    headers: COOKIE,
    data: {
      mode: 'random',
      items: [{ playlist_id: 'p2', enabled: true, track_count: 1 }],
      state_revision: rr0,
    },
  });
  expect(response.status()).toBe(200);
  rotation = await rotationState(request);
  expect(rotation.state_revision).toBeGreaterThan(rr0);
  expect(rotation.mode).toBe('random');
  const rr1 = rotation.state_revision;
  response = await request.put(`${BASE}${STATION}/rotation`, {
    headers: COOKIE,
    data: { mode: 'sequential', items: [], state_revision: rr0 },
  });
  expect(response.status()).toBe(409);
  rotation = await rotationState(request);
  expect(rotation.mode).toBe('random');
  expect(rotation.state_revision).toBe(rr1);

  // Playlist play/restart.
  state = await stationState(request);
  const rs0 = Number(state.state_revision);
  response = await request.post(`${BASE}${STATION}/playlists/p2/play`, {
    headers: COOKIE,
    data: { mode: 'now', restart: false },
  });
  expect(response.status()).toBe(422);
  response = await request.post(`${BASE}${STATION}/playlists/p2/play`, {
    headers: COOKIE,
    data: { mode: 'now', restart: false, state_revision: rs0 },
  });
  expect(response.ok()).toBe(true);
  state = await stationState(request);
  const rs1 = Number(state.state_revision);
  expect(rs1).toBeGreaterThan(rs0);
  expect((state.effective_source as { playlist_id: string }).playlist_id).toBe('p2');
  response = await request.post(`${BASE}${STATION}/playlists/p1/play`, {
    headers: COOKIE,
    data: { mode: 'now', restart: false, state_revision: rs0 },
  });
  expect(response.status()).toBe(409);
  state = await stationState(request);
  expect((state.effective_source as { playlist_id: string }).playlist_id).toBe('p2');
  response = await request.post(`${BASE}${STATION}/playlists/p2/restart`, {
    headers: COOKIE,
    data: {},
  });
  expect(response.status()).toBe(422);

  // Реальный UI-запрос запуска плейлиста тоже передаёт state_revision.
  await page.goto('/admin/stations/vanilla-dream/playlists/p1');
  const main = page.locator('[data-testid="playlist-broadcast-main"]');
  await expect(main).toHaveText('Включить в эфир');
  const playRequestPromise = page.waitForRequest(
    (req) =>
      req.method() === 'POST' &&
      new URL(req.url()).pathname === `${STATION}/playlists/p1/play`,
  );
  await main.click();
  const playRequest = await playRequestPromise;
  const playBody = JSON.parse(playRequest.postData() ?? '{}') as { state_revision?: number };
  expect(typeof playBody.state_revision).toBe('number');
  expect(playBody.state_revision).toBeGreaterThanOrEqual(rs1);
});

test('F2 playlist CRUD requires state_revision and stale conflicts preserve data', async ({
  request,
}) => {
  const playlistId = await createPlaylist(request, 'API CRUD');
  const rev0 = await stationRevision(request);
  const tracksUrl = `${BASE}${STATION}/playlists/${playlistId}/tracks`;
  const playlistUrl = `${BASE}${STATION}/playlists/${playlistId}`;

  // add tracks: missing/null -> state_revision_required with fields, bad type -> invalid_revision
  let response = await request.post(tracksUrl, {
    headers: COOKIE,
    data: { track_ids: ['t6'] },
  });
  expect(response.status()).toBe(422);
  let errorBody = (await response.json()) as {
    detail: { code: string; fields?: Record<string, string> };
  };
  expect(errorBody.detail.code).toBe('state_revision_required');
  expect(errorBody.detail.fields?.state_revision).toBeTruthy();
  response = await request.post(tracksUrl, {
    headers: COOKIE,
    data: { track_ids: ['t6'], state_revision: null },
  });
  expect(response.status()).toBe(422);
  expect(((await response.json()) as { detail: { code: string } }).detail.code).toBe(
    'state_revision_required',
  );
  response = await request.post(tracksUrl, {
    headers: COOKIE,
    data: { track_ids: ['t6'], state_revision: 'bad' },
  });
  expect(response.status()).toBe(422);
  expect(((await response.json()) as { detail: { code: string } }).detail.code).toBe(
    'invalid_revision',
  );
  response = await request.post(tracksUrl, {
    headers: COOKIE,
    data: { track_ids: ['t6'], state_revision: rev0 - 1 },
  });
  expect(response.status()).toBe(409);
  const staleAdd = (await response.json()) as {
    detail: { code: string; state_revision: number; state: unknown; current: { id?: string } | null };
  };
  expect(staleAdd.detail.code).toBe('stale_state');
  expect(staleAdd.detail.state_revision).toBe(rev0);
  expect(staleAdd.detail.state).toBeTruthy();
  expect(staleAdd.detail.current?.id).toBe(playlistId);
  expect((await playlistDetail(request, playlistId)).playlist.track_count).toBe(0);

  response = await request.post(tracksUrl, {
    headers: COOKIE,
    data: { track_ids: ['t6'], state_revision: rev0 },
  });
  expect(response.ok()).toBe(true);
  const added = (await response.json()) as { added: number; state_revision: number };
  expect(added.added).toBe(1);
  const rev1 = added.state_revision;
  expect(rev1).toBeGreaterThan(rev0);

  // PATCH: missing rejected, stale does not rename, valid rename succeeds.
  response = await request.patch(playlistUrl, {
    headers: COOKIE,
    data: { name: 'No revision' },
  });
  expect(response.status()).toBe(422);
  expect(((await response.json()) as { detail: { code: string } }).detail.code).toBe(
    'state_revision_required',
  );
  response = await request.patch(playlistUrl, {
    headers: COOKIE,
    data: { name: 'Stale rename', state_revision: rev0 },
  });
  expect(response.status()).toBe(409);
  const stalePatch = (await response.json()) as {
    detail: { code: string; state_revision: number; state: unknown; current: { name?: string } };
  };
  expect(stalePatch.detail.code).toBe('stale_state');
  expect(stalePatch.detail.state_revision).toBe(rev1);
  expect(stalePatch.detail.current.name).toBe('API CRUD');
  expect((await playlistDetail(request, playlistId)).playlist.name).toBe('API CRUD');
  response = await request.patch(playlistUrl, {
    headers: COOKIE,
    data: { name: 'API CRUD обновлён', state_revision: rev1 },
  });
  expect(response.ok()).toBe(true);
  expect((await playlistDetail(request, playlistId)).playlist.name).toBe('API CRUD обновлён');

  // Add second track for order/remove checks.
  response = await request.post(tracksUrl, {
    headers: COOKIE,
    data: { track_ids: ['t7'], state_revision: rev1 },
  });
  expect(response.ok()).toBe(true);
  const rev2 = ((await response.json()) as { state_revision: number }).state_revision;
  expect(rev2).toBeGreaterThan(rev1);
  const orderBefore = (await playlistDetail(request, playlistId)).playlist.tracks.map((t) => t.id);
  expect(orderBefore).toHaveLength(2);

  // PUT order: stale keeps order, valid changes it.
  const orderUrl = `${BASE}${STATION}/playlists/${playlistId}/order`;
  response = await request.put(orderUrl, {
    headers: COOKIE,
    data: { track_ids: [...orderBefore].reverse() },
  });
  expect(response.status()).toBe(422);
  response = await request.put(orderUrl, {
    headers: COOKIE,
    data: { track_ids: [...orderBefore].reverse(), state_revision: rev1 },
  });
  expect(response.status()).toBe(409);
  expect((await playlistDetail(request, playlistId)).playlist.tracks.map((t) => t.id)).toEqual(
    orderBefore,
  );
  response = await request.put(orderUrl, {
    headers: COOKIE,
    data: { track_ids: [...orderBefore].reverse(), state_revision: rev2 },
  });
  expect(response.ok()).toBe(true);
  const rev3 = ((await response.json()) as { state_revision: number }).state_revision;
  expect(rev3).toBeGreaterThan(rev2);
  expect((await playlistDetail(request, playlistId)).playlist.tracks.map((t) => t.id)).toEqual(
    [...orderBefore].reverse(),
  );

  // DELETE track: missing rejected, stale keeps track, valid removes it.
  const removeUrl = `${BASE}${STATION}/playlists/${playlistId}/tracks/${orderBefore[1]}`;
  response = await request.delete(removeUrl, { headers: COOKIE, data: {} });
  expect(response.status()).toBe(422);
  response = await request.delete(removeUrl, {
    headers: COOKIE,
    data: { state_revision: rev2 },
  });
  expect(response.status()).toBe(409);
  expect((await playlistDetail(request, playlistId)).playlist.track_count).toBe(2);
  response = await request.delete(removeUrl, {
    headers: COOKIE,
    data: { state_revision: rev3 },
  });
  expect(response.ok()).toBe(true);
  const rev4 = ((await response.json()) as { state_revision: number }).state_revision;
  expect(rev4).toBeGreaterThan(rev3);
  expect((await playlistDetail(request, playlistId)).playlist.track_count).toBe(1);

  // POST rotation: missing/stale rejected without adding, valid adds.
  const toRotationUrl = `${BASE}${STATION}/playlists/${playlistId}/rotation`;
  response = await request.post(toRotationUrl, { headers: COOKIE, data: {} });
  expect(response.status()).toBe(422);
  response = await request.post(toRotationUrl, {
    headers: COOKIE,
    data: { state_revision: rev3 },
  });
  expect(response.status()).toBe(409);
  expect((await rotationState(request)).items.map((i) => i.playlist_id)).not.toContain(playlistId);
  response = await request.post(toRotationUrl, {
    headers: COOKIE,
    data: { state_revision: rev4 },
  });
  expect(response.ok()).toBe(true);
  const rev5 = ((await response.json()) as { state_revision: number }).state_revision;
  expect(rev5).toBeGreaterThan(rev4);
  expect((await rotationState(request)).items.map((i) => i.playlist_id)).toContain(playlistId);

  // DELETE playlist: missing rejected, stale keeps playlist, valid deletes it.
  response = await request.delete(playlistUrl, { headers: COOKIE, data: {} });
  expect(response.status()).toBe(422);
  response = await request.delete(playlistUrl, {
    headers: COOKIE,
    data: { state_revision: rev4 },
  });
  expect(response.status()).toBe(409);
  const listBefore = (await (
    await request.get(`${BASE}${STATION}/playlists`, { headers: COOKIE })
  ).json()) as { items: Array<{ id: string }> };
  expect(listBefore.items.map((item) => item.id)).toContain(playlistId);
  response = await request.delete(playlistUrl, {
    headers: COOKIE,
    data: { state_revision: rev5 },
  });
  expect(response.ok()).toBe(true);
  const listAfter = (await (
    await request.get(`${BASE}${STATION}/playlists`, { headers: COOKIE })
  ).json()) as { items: Array<{ id: string }> };
  expect(listAfter.items.map((item) => item.id)).not.toContain(playlistId);
});

test('F2 playlist CRUD UI sends state_revision and reconciles real stale 409 without losing input', async ({
  page,
  request,
}) => {
  const playlistId = await createPlaylist(request, 'UI CRUD');
  const detailUrl = `${BASE}${STATION}/playlists/${playlistId}`;
  await page.goto(`/admin/stations/vanilla-dream/playlists/${playlistId}`);
  await expect(page.getByRole('heading', { name: 'UI CRUD' })).toBeVisible();
  const mutationBodies: Array<{ method: string; path: string; body: Record<string, unknown> }> = [];
  page.on('request', (req) => {
    if (req.method() === 'GET' || req.method() === 'HEAD') return;
    const path = new URL(req.url()).pathname;
    if (!path.includes(`/playlists/${playlistId}`)) return;
    const raw = req.postData();
    if (!raw) return;
    try {
      mutationBodies.push({
        method: req.method(),
        path,
        body: JSON.parse(raw) as Record<string, unknown>,
      });
    } catch {
      /* ignore non-json */
    }
  });

  // Add tracks: stale 409 keeps the dialog, selection and empty playlist; retry succeeds.
  const addRoute = `**/api/admin/stations/vanilla-dream/playlists/${playlistId}/tracks`;
  let addBumped = false;
  await page.route(addRoute, async (route) => {
    if (route.request().method() === 'POST' && !addBumped) {
      addBumped = true;
      await request.get(`${BASE}/api/mock/station?status=on_air&reason=playing&bump=1`);
    }
    await route.continue();
  });
  await page.getByRole('button', { name: 'Добавить треки' }).first().click();
  const addDialog = page.getByRole('dialog', { name: 'Добавить треки в плейлист' });
  await addDialog.getByLabel('Поиск треков').fill('Стеклянный берег');
  const pickRow = addDialog.locator('.pick-row').filter({ hasText: 'Стеклянный берег' }).first();
  await pickRow.click();
  await addDialog.getByRole('button', { name: /^Добавить/ }).click();
  await expect(addDialog).toBeVisible();
  await expect(addDialog.getByRole('alert')).toContainText('Данные обновлены');
  await expect(addDialog.getByRole('button', { name: /^Добавить/ })).toBeEnabled();
  expect((await playlistDetail(request, playlistId)).playlist.track_count).toBe(0);
  await page.unroute(addRoute);
  await addDialog.getByRole('button', { name: /^Добавить/ }).click();
  await expect(addDialog).toBeHidden();
  await expect(page.locator('.playlist-row:not(.playlist-row--head)')).toHaveCount(1);

  // Add a second track through API with the current revision so reorder/remove have two rows.
  const addSecond = await request.post(
    `${BASE}${STATION}/playlists/${playlistId}/tracks`,
    {
      headers: COOKIE,
      data: { track_ids: ['t7'], state_revision: await stationRevision(request) },
    },
  );
  expect(addSecond.ok()).toBe(true);
  await page.reload();
  await expect(page.locator('.playlist-row:not(.playlist-row--head)')).toHaveCount(2);

  // PATCH edit: stale keeps dialog and text, server unchanged; retry saves.
  const patchRoute = `**/api/admin/stations/vanilla-dream/playlists/${playlistId}`;
  let editBumped = false;
  await page.route(patchRoute, async (route) => {
    if (route.request().method() === 'PATCH' && !editBumped) {
      editBumped = true;
      await request.get(`${BASE}/api/mock/station?status=on_air&reason=playing&bump=1`);
    }
    await route.continue();
  });
  await page.locator('.playlist-head__cover-button').click();
  const editDialog = page.getByRole('dialog', { name: 'Изменить плейлист' });
  await editDialog.getByLabel('Название').fill('UI CRUD новое имя');
  await editDialog.getByRole('button', { name: 'Сохранить', exact: true }).click();
  await expect(editDialog).toBeVisible();
  await expect(editDialog.getByRole('alert')).toContainText('Данные обновлены');
  await expect(editDialog.getByLabel('Название')).toHaveValue('UI CRUD новое имя');
  expect((await playlistDetail(request, playlistId)).playlist.name).toBe('UI CRUD');
  await page.unroute(patchRoute);
  await editDialog.getByRole('button', { name: 'Сохранить', exact: true }).click();
  await expect(editDialog).toBeHidden();
  await expect.poll(async () => (await playlistDetail(request, playlistId)).playlist.name).toBe(
    'UI CRUD новое имя',
  );

  // Reorder: stale keeps server order; retry succeeds.
  const orderRoute = `**/api/admin/stations/vanilla-dream/playlists/${playlistId}/order`;
  let orderBumped = false;
  await page.route(orderRoute, async (route) => {
    if (route.request().method() === 'PUT' && !orderBumped) {
      orderBumped = true;
      await request.get(`${BASE}/api/mock/station?status=on_air&reason=playing&bump=1`);
    }
    await route.continue();
  });
  const orderBefore = (await playlistDetail(request, playlistId)).playlist.tracks.map((t) => t.id);
  const moveDown = page.locator('.playlist-row:not(.playlist-row--head)').first().getByRole('button', {
    name: 'Переместить ниже',
  });
  await moveDown.click();
  await expect(
    page.locator('.toast--error').filter({ hasText: 'Данные обновлены' }).last(),
  ).toBeVisible();
  expect((await playlistDetail(request, playlistId)).playlist.tracks.map((t) => t.id)).toEqual(
    orderBefore,
  );
  await page.unroute(orderRoute);
  await expect(moveDown).toBeEnabled();
  await moveDown.click();
  await expect(
    page.locator('.toast--success').filter({ hasText: 'Порядок треков сохранён' }).last(),
  ).toBeVisible();
  await expect
    .poll(async () => (await playlistDetail(request, playlistId)).playlist.tracks.map((t) => t.id))
    .toEqual([...orderBefore].reverse());

  // Remove track: stale keeps track; retry removes it.
  const currentTracks = (await playlistDetail(request, playlistId)).playlist.tracks;
  const removeTarget = currentTracks[0];
  const removeRoute = `**/api/admin/stations/vanilla-dream/playlists/${playlistId}/tracks/*`;
  let removeBumped = false;
  await page.route(removeRoute, async (route) => {
    if (route.request().method() === 'DELETE' && !removeBumped) {
      removeBumped = true;
      await request.get(`${BASE}/api/mock/station?status=on_air&reason=playing&bump=1`);
    }
    await route.continue();
  });
  const removeButton = page.getByRole('button', {
    name: `Убрать «${removeTarget.title}» из плейлиста`,
  });
  await removeButton.first().click();
  await expect(
    page.locator('.toast--error').filter({ hasText: 'Данные обновлены' }).last(),
  ).toBeVisible();
  expect((await playlistDetail(request, playlistId)).playlist.track_count).toBe(2);
  await page.unroute(removeRoute);
  await page
    .getByRole('button', { name: `Убрать «${removeTarget.title}» из плейлиста` })
    .first()
    .click();
  await expect(
    page.locator('.toast--success').filter({ hasText: 'Трек убран из плейлиста' }).last(),
  ).toBeVisible();
  await expect.poll(async () => (await playlistDetail(request, playlistId)).playlist.track_count).toBe(1);

  // To rotation: stale does not add; retry adds.
  const rotationRoute = `**/api/admin/stations/vanilla-dream/playlists/${playlistId}/rotation`;
  let rotationBumped = false;
  await page.route(rotationRoute, async (route) => {
    if (route.request().method() === 'POST' && !rotationBumped) {
      rotationBumped = true;
      await request.get(`${BASE}/api/mock/station?status=on_air&reason=playing&bump=1`);
    }
    await route.continue();
  });
  await page.getByRole('button', { name: 'Другие действия с плейлистом' }).click();
  await page.getByRole('menuitem', { name: 'Добавить в ротацию' }).click();
  await expect(
    page.locator('.toast--error').filter({ hasText: 'Данные обновлены' }).last(),
  ).toBeVisible();
  expect((await rotationState(request)).items.map((item) => item.playlist_id)).not.toContain(playlistId);
  await page.unroute(rotationRoute);
  await expect(page.getByRole('button', { name: 'Другие действия с плейлистом' })).toBeEnabled();
  await page.getByRole('button', { name: 'Другие действия с плейлистом' }).click();
  await page.getByRole('menuitem', { name: 'Добавить в ротацию' }).click();
  await expect(
    page.locator('.toast--success').filter({ hasText: 'Плейлист добавлен в ротацию' }).last(),
  ).toBeVisible();
  await expect
    .poll(async () => (await rotationState(request)).items.map((item) => item.playlist_id))
    .toContain(playlistId);

  // Delete playlist: stale keeps dialog and playlist; retry deletes.
  const deleteRoute = `**/api/admin/stations/vanilla-dream/playlists/${playlistId}`;
  let deleteBumped = false;
  await page.route(deleteRoute, async (route) => {
    if (route.request().method() === 'DELETE' && !deleteBumped) {
      deleteBumped = true;
      await request.get(`${BASE}/api/mock/station?status=on_air&reason=playing&bump=1`);
    }
    await route.continue();
  });
  await page.getByRole('button', { name: 'Другие действия с плейлистом' }).click();
  await page.getByRole('menuitem', { name: 'Удалить плейлист' }).click();
  const deleteDialog = page.getByRole('dialog', { name: 'Удалить плейлист?' });
  await deleteDialog.getByRole('button', { name: 'Удалить', exact: true }).click();
  await expect(deleteDialog).toBeVisible();
  await expect(deleteDialog.getByRole('alert')).toContainText('Данные обновлены');
  const listStill = (await (
    await request.get(`${BASE}${STATION}/playlists`, { headers: COOKIE })
  ).json()) as { items: Array<{ id: string }> };
  expect(listStill.items.map((item) => item.id)).toContain(playlistId);
  await page.unroute(deleteRoute);
  await deleteDialog.getByRole('button', { name: 'Удалить', exact: true }).click();
  await expect(deleteDialog).toBeHidden();
  await expect(page).toHaveURL(/\/admin\/stations\/vanilla-dream\/playlists$/);
  const listGone = (await (
    await request.get(`${BASE}${STATION}/playlists`, { headers: COOKIE })
  ).json()) as { items: Array<{ id: string }> };
  expect(listGone.items.map((item) => item.id)).not.toContain(playlistId);

  // Все реальные запросы CRUD содержат числовую state_revision.
  const methods = new Set(mutationBodies.map((entry) => entry.method));
  expect(methods.has('PATCH')).toBe(true);
  expect(methods.has('POST')).toBe(true);
  expect(methods.has('PUT')).toBe(true);
  expect(methods.has('DELETE')).toBe(true);
  expect(mutationBodies.every((entry) => typeof entry.body.state_revision === 'number')).toBe(true);
  expect(
    mutationBodies.some(
      (entry) => entry.path === `${STATION}/playlists/${playlistId}/tracks` && entry.method === 'POST',
    ),
  ).toBe(true);
  expect(
    mutationBodies.some(
      (entry) => entry.path === `${STATION}/playlists/${playlistId}/order` && entry.method === 'PUT',
    ),
  ).toBe(true);
  expect(
    mutationBodies.some(
      (entry) =>
        entry.path === `${STATION}/playlists/${playlistId}/rotation` && entry.method === 'POST',
    ),
  ).toBe(true);
  void detailUrl;
});

test('F2 playlist settings recovers from stale revision and server rollback without eternal 409', async ({
  page,
  request,
}) => {
  await request.get(`${BASE}/api/mock/revision?value=10`);
  await page.goto('/admin/stations/vanilla-dream/playlists/p1');
  const repeatButton = page.locator('.player-bar .pb-controls .icon-btn').nth(1);
  await expect(repeatButton).toBeVisible();
  await expect(repeatButton).toHaveAttribute('aria-label', /Без повтора|Повтор|Повторить/);
  const patchBodies: Array<Record<string, unknown>> = [];
  page.on('request', (req) => {
    if (
      req.method() === 'PATCH' &&
      new URL(req.url()).pathname === `${STATION}/playlists/p1`
    ) {
      patchBodies.push(JSON.parse(req.postData() ?? '{}') as Record<string, unknown>);
    }
  });
  let rolledBack = false;
  const routePattern = `**/api/admin/stations/vanilla-dream/playlists/p1`;
  await page.route(routePattern, async (route) => {
    if (route.request().method() === 'PATCH' && !rolledBack) {
      rolledBack = true;
      await request.get(`${BASE}/api/mock/revision?value=3`);
    }
    await route.continue();
  });
  await repeatButton.click();
  await expect
    .poll(async () => (await playlistDetail(request, 'p1')).playlist.repeat_mode)
    .toBe('one');
  await expect.poll(() => patchBodies.length).toBeGreaterThanOrEqual(2);
  expect(patchBodies[0]?.state_revision).toBe(10);
  expect(patchBodies[1]?.state_revision).toBe(3);
  await expect(page.locator('.toast--error')).toHaveCount(0);
  await page.unroute(routePattern);
});

test('F2 lifecycle accepts lower server revision after rollback and reconciles stale without eternal 409', async ({
  page,
  request,
}) => {
  await request.get(`${BASE}/api/mock/revision?value=10`);
  await page.goto('/admin/stations/vanilla-dream');
  await expect(page.locator('.source-control')).toBeVisible();
  await expect(page.locator('.segmented').getByRole('button', { name: 'Автоматически' })).toBeEnabled();

  const modeBodies: Array<Record<string, unknown>> = [];
  page.on('request', (req) => {
    if (
      req.method() === 'PUT' &&
      new URL(req.url()).pathname === `${STATION}/station/mode`
    ) {
      modeBodies.push(JSON.parse(req.postData() ?? '{}') as Record<string, unknown>);
    }
  });

  // Сервер вернул меньшее поколение revision; live/reconciliation принимает его.
  await request.get(`${BASE}/api/mock/revision?value=2`);
  await page.waitForTimeout(2200);
  await page.locator('.segmented').getByRole('button', { name: 'Автоматически' }).click();
  await expect.poll(async () => (await stationState(request)).mode).toBe('auto');
  expect(modeBodies).toHaveLength(1);
  expect(modeBodies[0]?.state_revision).toBe(2);
  await expect(page.locator('.toast--error')).toHaveCount(0);

  // Конкурентное понижение ревизии во время запроса даёт 409, но baseline не застревает на старом числе.
  let lowered = false;
  const modeRoute = `**/api/admin/stations/vanilla-dream/station/mode`;
  await page.route(modeRoute, async (route) => {
    if (route.request().method() === 'PUT' && !lowered) {
      lowered = true;
      await request.get(`${BASE}/api/mock/revision?value=1`);
    }
    await route.continue();
  });
  await page.locator('.segmented').getByRole('button', { name: 'Плейлист' }).click();
  await expect(page.locator('.source-control__error')).toContainText(
    'Состояние источника обновлено — повторите выбор',
  );
  await expect(page.locator('.toast--error')).toHaveCount(0);
  expect((await stationState(request)).mode).toBe('auto');
  await page.unroute(modeRoute);
  await expect(page.locator('.segmented').getByRole('button', { name: 'Плейлист' })).toBeEnabled();
  await page.locator('.segmented').getByRole('button', { name: 'Плейлист' }).click();
  await expect.poll(async () => (await stationState(request)).mode).toBe('playlist');
  await expect.poll(() => modeBodies.length).toBeGreaterThanOrEqual(3);
  expect(modeBodies[modeBodies.length - 1]?.state_revision).toBe(1);
});

test('C UI notices fit desktop and narrow viewports without horizontal overflow or console errors', async ({
  page,
  request,
}) => {
  const errors: string[] = [];
  page.on('pageerror', (error) => errors.push(error.message));
  page.on('console', (message) => {
    if (message.type() === 'error') errors.push(message.text());
  });
  await createReadyBackup(request);
  await setMockC(request, {
    config_runtime_apply: 'unreachable',
    restore_runtime: 'restart_failed',
  });

  for (const viewport of [
    { width: 1920, height: 1080 },
    { width: 1366, height: 768 },
    { width: 390, height: 844 },
    { width: 320, height: 568 },
  ]) {
    await page.setViewportSize(viewport);
    const noOverflow = async (label: string) => {
      const overflow = await page.evaluate(
        () => document.documentElement.scrollWidth - window.innerWidth,
      );
      expect(overflow, `${label} at ${viewport.width}x${viewport.height}`).toBeLessThanOrEqual(1);
    };

    await page.goto('/admin/stations/vanilla-dream/settings');
    await page.getByLabel('Название станции').fill(`Станция ${viewport.width}`);
    const about = page.locator('.settings-panel').filter({
      has: page.getByRole('heading', { name: 'О станции' }),
    });
    await about.getByRole('button', { name: 'Сохранить', exact: true }).click();
    await expect(about.getByRole('alert')).toContainText('не применено на станции');
    await noOverflow('settings runtime_apply notice');

    expect(
      (
        await putRotation(request, {
          mode: 'sequential',
          items: [
            { playlist_id: 'p1', enabled: true, track_count: 1 },
            { playlist_id: 'p2', enabled: true, track_count: 1 },
          ],
        })
      ).status,
    ).toBe(200);
    await page.goto('/admin/stations/vanilla-dream/playlists?tab=rotation');
    const panel = page.locator('.rotation-panel');
    await expect(panel.locator('.rotation-row')).toHaveCount(2);
    await panel.getByRole('button', { name: 'Убрать из ротации' }).first().click();
    expect(
      (
        await putRotation(request, {
          mode: 'random',
          items: [
            { playlist_id: 'p2', enabled: true, track_count: 1 },
            { playlist_id: 'p1', enabled: true, track_count: 1 },
          ],
        })
      ).status,
    ).toBe(200);
    await panel.getByRole('button', { name: 'Обновить', exact: true }).click();
    await expect(panel.locator('.banner--danger')).toContainText('Ротация изменена другим администратором');
    await noOverflow('rotation conflict banner');

    await page.goto('/admin/platform');
    const backups = page.locator('.settings-panel').filter({
      has: page.getByRole('heading', { name: 'Резервные копии' }),
    });
    const row = backups.locator('.backup-row');
    await expect(row).toHaveCount(1);
    await row.getByRole('button', { name: 'Восстановить' }).click();
    const restore = page.getByRole('dialog', { name: 'Восстановить станцию из копии?' });
    await restore.getByRole('button', { name: 'Восстановить', exact: true }).click();
    await expect(backups.getByRole('alert')).toContainText('служба не перезапущена');
    await noOverflow('backup restore warning');
  }
  expect(errors).toEqual([]);
});
