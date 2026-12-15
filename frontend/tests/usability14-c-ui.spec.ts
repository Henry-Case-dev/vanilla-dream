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
  await expect(page.locator('.pb-local__label')).toHaveText('Локально', { timeout: 15_000 });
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

  await expect(page.locator('.state__title')).toHaveText('Станция удалена или недоступна', {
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
  await expect(page.locator('.pb-local__label')).toHaveText('Локально', { timeout: 15_000 });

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

test('C-2 station settings show runtime_apply failure instead of a false saved success', async ({
  page,
  request,
}) => {
  await setMockC(request, { config_runtime_apply: 'unreachable' });
  await page.goto('/admin/stations/vanilla-dream/settings');
  await page.getByLabel('Название станции').fill('Новое имя без применения');
  await page.locator('.settings-panel').filter({ has: page.getByRole('heading', { name: 'О станции' }) })
    .getByRole('button', { name: 'Сохранить', exact: true }).click();

  const about = page.locator('.settings-panel').filter({ has: page.getByRole('heading', { name: 'О станции' }) });
  await expect(about.locator('.save-state--warning')).toContainText('Сохранено в платформе, но не применено на станции');
  await expect(about.getByRole('alert')).toContainText('Настройки сохранены в платформе, но не применены на станции');
  await expect(about.getByRole('alert')).toContainText('служба станции недоступна');
  await expect(page.locator('.toast--success').filter({ hasText: 'Изменения сохранены' })).toHaveCount(0);
  const errorToast = page.locator('.toast--error').filter({ hasText: 'станция их не получила' });
  await expect(errorToast).toBeVisible();
  expect((await (await request.get(`${BASE}${STATION}/config`, { headers: COOKIE })).json()).name).toBe('Новое имя без применения');
});

test('C-2 bitrate restart_required is explained honestly for owner and admin', async ({
  page,
  request,
}) => {
  await setMockC(request, { config_runtime_apply: 'restart' });
  await page.goto('/admin/stations/vanilla-dream/settings');
  const broadcast = page.locator('.settings-panel').filter({ has: page.getByRole('heading', { name: 'Вещание' }) });
  await broadcast.getByLabel('Битрейт').selectOption('192');
  await broadcast.getByRole('button', { name: 'Сохранить вещание' }).click();
  const dialog = page.getByRole('dialog', { name: 'Изменить битрейт этой станции?' });
  await expect(dialog).toContainText('блоке «Движок»');
  await dialog.getByRole('button', { name: 'Сохранить', exact: true }).click();
  await expect(broadcast.locator('.save-state--warning')).toContainText('требуется перезапуск движка');
  await expect(broadcast.locator('.banner--warning')).toContainText('Новый битрейт вступит в силу после перезапуска движка');
  await expect(broadcast.locator('.banner--warning')).toContainText('Другие станции не затрагиваются');
  await expect(page.locator('.toast--info').filter({ hasText: 'перезапустите движок станции' })).toBeVisible();
  await expect(page.locator('.toast--success').filter({ hasText: 'Изменения сохранены' })).toHaveCount(0);

  // Обычный администратор не получает обещания кнопки технического рестарта.
  await setMockC(request, { config_runtime_apply: 'applied' });
  await request.get(`${BASE}/api/mock/set-user?role=admin&username=ops&stations=vanilla-dream`);
  await page.goto('/admin/stations/vanilla-dream/settings');
  await page.reload();
  const adminBroadcast = page.locator('.settings-panel').filter({ has: page.getByRole('heading', { name: 'Вещание' }) });
  await expect(adminBroadcast.getByLabel('Битрейт')).toBeVisible();
  await adminBroadcast.getByLabel('Битрейт').selectOption('160');
  await adminBroadcast.getByRole('button', { name: 'Сохранить вещание' }).click();
  const adminDialog = page.getByRole('dialog', { name: 'Изменить битрейт этой станции?' });
  await expect(adminDialog).toContainText('попросите владельца платформы');
  await expect(adminDialog).not.toContainText('блоке «Движок»');
});

test('C-2 station ANU save surfaces runtime_apply failure and does not claim verified success', async ({
  page,
  request,
}) => {
  await setMockC(request, { config_runtime_apply: 'unreachable' });
  await page.goto('/admin/stations/vanilla-dream/settings');
  const card = page.locator('.settings-panel.quantum-card');
  await card.getByRole('button', { name: 'Подключить свой ключ', exact: true }).click();
  await card.getByLabel('API-ключ', { exact: true }).fill('anu-valid-key');
  await card.getByRole('button', { name: 'Сохранить ключ', exact: true }).click();
  await expect(card.getByRole('alert')).toContainText('Настройки сохранены в платформе, но не применены на станции');
  await expect(card.getByText('Ключ проверен', { exact: true })).toHaveCount(0);
});

test('C-2 platform defaults and global ANU show partial/restart apply_results with station names', async ({
  page,
  request,
}) => {
  await addStation(request, 'second-radio', 'Второе радио');
  await page.goto('/admin/settings/platform');
  await setMockC(request, { defaults_apply: 'partial' });
  const defaults = page.locator('.settings-panel').filter({
    has: page.getByRole('heading', { name: 'Настройки по умолчанию' }),
  });
  await defaults.getByLabel('Битрейт по умолчанию').selectOption('160');
  await defaults.getByRole('button', { name: 'Сохранить', exact: true }).click();
  await expect(defaults.getByRole('alert')).toContainText('Сохранено, но не применено на всех станциях');
  await expect(defaults.getByRole('alert')).toContainText('Применено: 1 из 2');
  await expect(defaults.getByRole('alert')).toContainText('Второе радио');
  await expect(defaults.getByRole('alert')).toContainText('служба станции недоступна');
  await expect(page.locator('.toast--success').filter({ hasText: 'Настройки по умолчанию сохранены' })).toHaveCount(0);

  await setMockC(request, { defaults_apply: 'restart' });
  await defaults.getByLabel('Битрейт по умолчанию').selectOption('192');
  await defaults.getByRole('button', { name: 'Сохранить', exact: true }).click();
  const restartNotice = defaults.locator('.banner--warning').filter({
    hasText: 'Сохранено, но для части станций требуется перезапуск движка',
  });
  await expect(restartNotice).toBeVisible();
  await expect(restartNotice).toContainText('Vanilla Dream Radio');
  await expect(restartNotice).toContainText('Второе радио');

  await setMockC(request, { anu_apply: 'partial' });
  const anu = page.locator('.settings-panel.quantum-card').filter({
    has: page.getByRole('heading', { name: 'Квантовое перемешивание' }),
  });
  await anu.getByLabel('API-ключ', { exact: true }).fill('platform-key');
  await anu.getByRole('button', { name: 'Сохранить ключ', exact: true }).click();
  await expect(anu.getByRole('alert')).toContainText('Сохранено, но не применено на всех станциях');
  await expect(anu.getByRole('alert')).toContainText('Второе радио');
  await expect(page.locator('.toast--success').filter({ hasText: 'Общий ключ ANU сохранён' })).toHaveCount(0);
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
  await page.goto('/admin/stations/vanilla-dream/settings');
  await request.get(`${BASE}/api/mock/disk?free=100000&system_reserve=200000`);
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
  await request.put(`${BASE}${STATION}/rotation`, {
    headers: COOKIE,
    data: {
      mode: 'sequential',
      items: [
        { playlist_id: 'p1', enabled: true, track_count: 1 },
        { playlist_id: 'p2', enabled: true, track_count: 1 },
      ],
    },
  });
  await page.goto('/admin/stations/vanilla-dream/playlists?tab=rotation');
  const panel = page.locator('.rotation-panel');
  await expect(panel.locator('.rotation-row')).toHaveCount(2);
  await expect(panel.locator('.rotation-row__name').first()).toHaveText('Ночной сиреневый');

  // Внешнее изменение и «Обновить» без черновика обновляют draft.
  await request.put(`${BASE}${STATION}/rotation`, {
    headers: COOKIE,
    data: {
      mode: 'random',
      items: [
        { playlist_id: 'p2', enabled: true, track_count: 1 },
        { playlist_id: 'p1', enabled: true, track_count: 1 },
      ],
    },
  });
  await panel.getByRole('button', { name: 'Обновить', exact: true }).click();
  await expect(panel.getByLabel('Режим ротации')).toHaveValue('random');
  await expect(panel.locator('.rotation-row__name').first()).toHaveText('Утренний свет');

  // Грязный draft не теряется при внешнем изменении, показывается конфликт.
  await panel.getByRole('button', { name: 'Ниже' }).first().click();
  await expect(panel.locator('.rotation-row__name').first()).toHaveText('Ночной сиреневый');
  await request.put(`${BASE}${STATION}/rotation`, {
    headers: COOKIE,
    data: {
      mode: 'sequential',
      items: [
        { playlist_id: 'p2', enabled: true, track_count: 1 },
        { playlist_id: 'p1', enabled: true, track_count: 1 },
      ],
    },
  });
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

test('C-3 rotation save handles 409 stale_state without overwriting and shows engine pending', async ({
  page,
  request,
}) => {
  await request.put(`${BASE}${STATION}/rotation`, {
    headers: COOKIE,
    data: { mode: 'sequential', items: [{ playlist_id: 'p1', enabled: true, track_count: 1 }] },
  });
  await page.goto('/admin/stations/vanilla-dream/playlists?tab=rotation');
  const panel = page.locator('.rotation-panel');
  await expect(panel.locator('.rotation-row')).toHaveCount(1);
  await panel.getByRole('button', { name: 'Убрать из ротации' }).click();
  await expect(panel.locator('.rotation-row')).toHaveCount(0);
  await setMockC(request, { rotation_sync: 'stale' });
  await panel.getByRole('button', { name: 'Сохранить', exact: true }).click();
  await expect(panel.locator('.banner--danger')).toContainText('Ротация изменена другим администратором');
  const current = (await (await request.get(`${BASE}${STATION}/rotation`, { headers: COOKIE })).json()) as {
    items: unknown[];
  };
  expect(current.items).toHaveLength(1);

  await setMockC(request, { rotation_sync: 'pending' });
  await panel.getByRole('button', { name: 'Применить мои поверх' }).click();
  await expect(page.locator('.toast--info').filter({ hasText: 'применяется движком' })).toBeVisible();
  await expect(panel.getByRole('status').filter({ hasText: 'применяется движком' })).toBeVisible();
  await expect(page.locator('.toast--success').filter({ hasText: 'Ротация сохранена' })).toHaveCount(0);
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

test('C-4 source mode, temporary override and schedule show engine pending and stale conflicts', async ({
  page,
  request,
}) => {
  await page.goto('/admin/stations/vanilla-dream');
  await expect(page.locator('.source-control')).toBeVisible();
  await setMockC(request, { mode_sync: 'pending' });
  await page.locator('.segmented').getByRole('button', { name: 'Автоматически' }).click();
  await expect(page.locator('.source-control__notice').filter({ hasText: 'применяется движком' })).toBeVisible();
  await expect(page.locator('.toast--info').filter({ hasText: 'Источник сохранён, применяется движком' })).toBeVisible();

  await setMockC(request, { mode_sync: 'stale' });
  await page.locator('.segmented').getByRole('button', { name: 'Плейлист' }).click();
  await expect(page.locator('.toast--error').filter({ hasText: 'Состояние источника обновлено — повторите выбор' })).toBeVisible();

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

  await setMockC(request, { schedule_sync: 'pending' });
  await page.goto('/admin/stations/vanilla-dream/schedule');
  await expect(page.getByRole('heading', { name: 'Правила расписания' })).toBeVisible();
  await page.getByRole('button', { name: 'Добавить', exact: true }).click();
  const ruleDialog = page.getByRole('dialog', { name: 'Новое правило' });
  await ruleDialog.getByLabel('Название').fill('Ночное правило');
  await ruleDialog.getByRole('button', { name: 'Сохранить', exact: true }).click();
  await expect(ruleDialog).toBeHidden();
  await expect(page.locator('.toast--info').filter({ hasText: 'Правило создано, применяется движком' })).toBeVisible();
  await expect(page.locator('.rules-table').getByText('Ночное правило')).toBeVisible();

  await setMockC(request, { schedule_sync: 'stale' });
  await page.getByRole('button', { name: 'Добавить', exact: true }).click();
  const staleDialog = page.getByRole('dialog', { name: 'Новое правило' });
  await staleDialog.getByLabel('Название').fill('Повтор после конфликта');
  await staleDialog.getByRole('button', { name: 'Сохранить', exact: true }).click();
  await expect(page.locator('.toast--error').filter({ hasText: 'Состояние расписания обновлено — повторите действие' })).toBeVisible();
  await expect(staleDialog).toBeVisible();
  await staleDialog.getByRole('button', { name: 'Сохранить', exact: true }).click();
  await expect(staleDialog).toBeHidden();
  await expect(page.locator('.rules-table').getByText('Повтор после конфликта')).toBeVisible();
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
    await expect(about.getByRole('alert')).toContainText('не применены на станции');
    await noOverflow('settings runtime_apply notice');

    await request.put(`${BASE}${STATION}/rotation`, {
      headers: COOKIE,
      data: {
        mode: 'sequential',
        items: [
          { playlist_id: 'p1', enabled: true, track_count: 1 },
          { playlist_id: 'p2', enabled: true, track_count: 1 },
        ],
      },
    });
    await page.goto('/admin/stations/vanilla-dream/playlists?tab=rotation');
    const panel = page.locator('.rotation-panel');
    await expect(panel.locator('.rotation-row')).toHaveCount(2);
    await panel.getByRole('button', { name: 'Убрать из ротации' }).first().click();
    await request.put(`${BASE}${STATION}/rotation`, {
      headers: COOKIE,
      data: {
        mode: 'random',
        items: [
          { playlist_id: 'p2', enabled: true, track_count: 1 },
          { playlist_id: 'p1', enabled: true, track_count: 1 },
        ],
      },
    });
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
