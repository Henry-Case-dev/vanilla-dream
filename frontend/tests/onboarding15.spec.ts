import { expect, test } from '@playwright/test';
import type { APIRequestContext, BrowserContext, Locator, Page } from '@playwright/test';

const BASE = 'http://127.0.0.1:4199';
const COOKIE = { cookie: 'mock_session=1' };

function collectErrors(page: Page): string[] {
  const errors: string[] = [];
  page.on('pageerror', (error) => errors.push(error.message));
  page.on('console', (message) => {
    if (message.type() === 'error' && !message.text().includes('Failed to load resource')) {
      errors.push(message.text());
    }
  });
  return errors;
}

async function getJson<T>(request: APIRequestContext, path: string): Promise<T> {
  const response = await request.get(`${BASE}${path}`, { headers: COOKIE });
  expect(response.ok(), path).toBe(true);
  return (await response.json()) as T;
}

async function createInvitation(
  request: APIRequestContext,
  options: { stationIds?: string[]; canCreate?: boolean; ttlHours?: number } = {},
): Promise<string> {
  const response = await request.post(`${BASE}/api/platform/invitations`, {
    headers: COOKIE,
    data: {
      station_ids: options.stationIds ?? [],
      can_create: options.canCreate ?? false,
      ttl_hours: options.ttlHours ?? 72,
    },
  });
  expect(response.ok()).toBe(true);
  const body = (await response.json()) as { token: string };
  return body.token;
}

async function acceptInvitation(
  page: Page,
  token: string,
  username = 'newhost',
  password = 'secret-pass-1',
): Promise<void> {
  await page.goto(`/invite/${token}`);
  await expect(page.getByRole('heading', { name: 'Приглашение в Vanilla Dream Radio' })).toBeVisible();
  await page.getByLabel('Логин').fill(username);
  await page.getByLabel('Пароль', { exact: true }).fill(password);
  await page.getByLabel('Подтверждение пароля').fill(password);
  await page.getByRole('button', { name: 'Создать аккаунт' }).click();
}

async function submitCreateStation(
  dialog: Locator,
  name: string,
  slug: string,
): Promise<void> {
  await dialog.getByLabel('Название', { exact: true }).fill(name);
  await dialog.getByLabel('Адрес станции').fill(slug);
  const button = dialog.getByRole('button', { name: 'Создать радио' });
  await expect(button).toBeEnabled({ timeout: 10_000 });
  await button.click();
}

async function uploadAudio(dialog: Locator, filename: string, content = 'audio-data'): Promise<void> {
  await dialog.getByLabel('Выбрать аудиофайлы для загрузки').setInputFiles({
    name: filename,
    mimeType: 'audio/mpeg',
    buffer: Buffer.from(`${content}-${filename}`),
  });
}

function uploadDialog(page: Page): Locator {
  return page.getByRole('dialog', { name: 'Загрузка музыки' });
}

async function closeUploadDialog(page: Page): Promise<void> {
  const dialog = uploadDialog(page);
  await expect(dialog).toBeVisible();
  await dialog.getByRole('button', { name: 'Закрыть' }).click();
  await expect(dialog).toBeHidden();
}

async function tracksTotal(page: Page, slug: string): Promise<number> {
  const body = await getJson<{ total: number; library: { count: number } }>(
    page.request,
    `/api/admin/stations/${slug}/tracks?limit=1`,
  );
  return body.library.count;
}

async function stationState(page: Page, slug: string): Promise<Record<string, unknown>> {
  return getJson(page.request, `/api/admin/stations/${slug}/station/state`);
}

async function setupOnboardingStation(
  page: Page,
  request: APIRequestContext,
  options: { token?: string; username?: string; name?: string; slug?: string } = {},
): Promise<{ token: string; slug: string; username: string }> {
  const token = options.token ?? (await createInvitation(request, { canCreate: true }));
  const username = options.username ?? `host${Math.random().toString(36).slice(2, 7)}`;
  const name = options.name ?? 'Первый сиреневый';
  const slug = options.slug ?? `radio-${Math.random().toString(36).slice(2, 7)}`;
  await acceptInvitation(page, token, username);
  await expect(page).toHaveURL(/\/admin\/all-stations$/);
  const dialog = page.getByRole('dialog', { name: 'Создать радио' });
  await expect(dialog).toBeVisible();
  await submitCreateStation(dialog, name, slug);
  await expect(page).toHaveURL(new RegExp(`/admin/stations/${slug}/library$`), { timeout: 10_000 });
  await expect(uploadDialog(page)).toBeVisible();
  return { token, slug, username };
}

async function setupStationWithTrack(
  page: Page,
  request: APIRequestContext,
  options: { name?: string; slug?: string } = {},
): Promise<{ slug: string; username: string }> {
  const name = options.name ?? 'Готовое радио';
  const slug = options.slug ?? `ready-${Math.random().toString(36).slice(2, 7)}`;
  const { username } = await setupOnboardingStation(page, request, { name, slug });
  const dialog = uploadDialog(page);
  await uploadAudio(dialog, 'first-track.mp3');
  await expect(dialog.getByText('Добавлено: 1')).toBeVisible({ timeout: 20_000 });
  await closeUploadDialog(page);
  const block = page.locator('.first-broadcast');
  await expect(block).toContainText('Музыка добавлена');
  await block.getByRole('link', { name: 'Перейти к запуску эфира' }).click();
  await expect(page).toHaveURL(new RegExp(`/admin/stations/${slug}$`));
  await expect(block).toContainText('Запустите эфир');
  return { slug, username };
}

test.beforeEach(async ({ context, request }) => {
  await request.get(`${BASE}/api/mock/reset`);
  await context.clearCookies();
});

test('invitation without stations + can_create completes first broadcast path explicitly', async ({
  page,
  request,
  context,
}) => {
  const errors = collectErrors(page);
  const token = await createInvitation(request, { canCreate: true });
  await acceptInvitation(page, token, 'firsthost');

  await expect(page).toHaveURL(/\/admin\/all-stations$/);
  await expect(page.locator('.sidebar__account-name')).toHaveText('firsthost');
  const createDialog = page.getByRole('dialog', { name: 'Создать радио' });
  await expect(createDialog).toBeVisible();
  const firstBlock = page.locator('.first-broadcast');
  await expect(firstBlock).toContainText('Первый эфир');
  await expect(firstBlock).toContainText('Шаг 1 из 3');
  await expect(firstBlock).toContainText('Создайте своё радио');
  // Станция не создаётся без явного подтверждения.
  expect(
    (await getJson<{ requests: unknown[] }>(request, '/api/mock/station-create-log')).requests,
  ).toHaveLength(0);

  const startRequests: string[] = [];
  page.on('request', (req) => {
    if (req.method() === 'POST' && req.url().endsWith('/station/start')) startRequests.push(req.url());
  });

  await submitCreateStation(createDialog, 'Первый сиреневый', 'first-radio');
  await expect(page).toHaveURL(/\/admin\/stations\/first-radio\/library$/, { timeout: 10_000 });
  const upload = uploadDialog(page);
  await expect(upload).toBeVisible();
  await expect(upload).toContainText('Загрузка музыки');
  await expect(upload.locator('.upload-disk')).toBeVisible();
  await expect(page.locator('.first-broadcast')).toContainText('Шаг 2 из 3');
  // После редиректа query снят, повторное открытие не произойдёт.
  expect(new URL(page.url()).search).toBe('');
  expect((await stationState(page, 'first-radio')).desired).toBe('stopped');

  await uploadAudio(upload, 'first song.mp3');
  await expect(upload.getByText('Добавлено: 1')).toBeVisible({ timeout: 20_000 });
  await expect(page).toHaveURL(/\/admin\/stations\/first-radio\/library$/);
  expect(await tracksTotal(page, 'first-radio')).toBe(1);
  // Во время открытого окна загрузки не уходим со страницы и не запускаем эфир.
  await expect(upload).toBeVisible();
  expect(startRequests).toHaveLength(0);

  await closeUploadDialog(page);
  const libraryBlock = page.locator('.first-broadcast');
  await expect(libraryBlock).toContainText('Шаг 3 из 3');
  await expect(libraryBlock).toContainText('Музыка добавлена');
  const toOverview = libraryBlock.getByRole('link', { name: 'Перейти к запуску эфира' });
  await expect(toOverview).toBeVisible();
  await toOverview.click();

  await expect(page).toHaveURL(/\/admin\/stations\/first-radio$/);
  await page.goBack();
  await expect(page).toHaveURL(/\/admin\/stations\/first-radio\/library$/);
  await expect(uploadDialog(page)).toHaveCount(0);
  await page.goForward();
  await expect(page).toHaveURL(/\/admin\/stations\/first-radio$/);
  await expect(uploadDialog(page)).toHaveCount(0);
  const overviewBlock = page.locator('.first-broadcast');
  await expect(overviewBlock).toContainText('Запустите эфир');
  await expect(overviewBlock).toContainText('Шаг 3 из 3');
  const mainAction = page.locator('[data-testid="broadcast-main-action"]');
  await expect(mainAction).toHaveText('Запустить эфир');
  await expect(mainAction).toBeEnabled();
  await expect(page.getByLabel('Источник эфира')).toHaveValue('library');
  expect(await page.getByLabel('Источник эфира').locator('option:checked').textContent()).toContain(
    'Вся медиатека',
  );
  expect((await stationState(page, 'first-radio')).desired).toBe('stopped');
  expect(startRequests).toHaveLength(0);

  // Явный старт: pending не считается завершением.
  await page.route('**/api/admin/stations/first-radio/station/start', async (route) => {
    await new Promise((resolve) => setTimeout(resolve, 300));
    await route.continue();
  });
  await mainAction.click();
  await expect(overviewBlock).toContainText('Эфир запускается…');
  await expect(page.locator('.first-broadcast')).not.toContainText('Ваше радио в эфире');
  await expect(page.locator('.first-broadcast')).toContainText('Ваше радио в эфире', {
    timeout: 10_000,
  });
  await expect(mainAction).toHaveText('Остановить эфир');
  await page.unroute('**/api/admin/stations/first-radio/station/start');
  const state = await stationState(page, 'first-radio');
  expect(state.desired).toBe('playing');
  expect(state.status).toBe('on_air');

  const finalBlock = page.locator('.first-broadcast');
  const publicLink = finalBlock.getByRole('link', { name: 'Открыть публичный плеер' });
  await expect(publicLink).toHaveAttribute('href', '/first-radio/');
  await expect(publicLink).toHaveAttribute('target', '_blank');
  await expect(finalBlock.getByRole('button', { name: 'Готово' })).toBeVisible();

  const copyButton = finalBlock.getByRole('button', { name: 'Скопировать ссылку на эфир' });
  await copyButton.click();
  await expect(finalBlock.getByText('Ссылка на эфир скопирована')).toBeVisible();
  expect(await page.evaluate(() => navigator.clipboard.readText())).toBe(
    `${BASE}/first-radio/radio.mp3`,
  );

  const popupPromise = context.waitForEvent('page');
  await publicLink.click();
  const popup = await popupPromise;
  await popup.waitForLoadState('domcontentloaded');
  expect(new URL(popup.url()).pathname).toBe('/first-radio/');
  await popup.close();
  expect((await stationState(page, 'first-radio')).status).toBe('on_air');
  await expect(page).toHaveURL(/\/admin\/stations\/first-radio$/);

  // Reload сохраняет подтверждённый финал, но не открывает окно загрузки.
  await page.reload();
  await expect(page.getByRole('heading', { name: 'Первый сиреневый' })).toBeVisible();
  await expect(page.locator('.first-broadcast')).toContainText('Ваше радио в эфире');
  await expect(uploadDialog(page)).toHaveCount(0);

  // Отказ clipboard API: без ложного подтверждения, с ручной альтернативой.
  await page.evaluate(() => {
    Object.defineProperty(navigator, 'clipboard', {
      configurable: true,
      value: { writeText: () => Promise.reject(new Error('clipboard denied')) },
    });
  });
  await page.locator('.first-broadcast').getByRole('button', { name: 'Скопировать ссылку на эфир' }).click();
  await expect(page.locator('.first-broadcast').getByText('Ссылка на эфир скопирована')).toHaveCount(0);
  const manual = page.locator('#first-broadcast-stream-url');
  await expect(manual).toHaveValue(`${BASE}/first-radio/radio.mp3`);

  await page.locator('.first-broadcast').getByRole('button', { name: 'Готово' }).click();
  await expect(page.locator('.first-broadcast')).toHaveCount(0);
  await page.reload();
  await expect(page.locator('.first-broadcast')).toHaveCount(0);
  expect(errors).toEqual([]);
});

test('closing onboarding at create stage gives ordinary panel and stops automatic reopen', async ({
  page,
  request,
}) => {
  const token = await createInvitation(request, { canCreate: true });
  await acceptInvitation(page, token, 'skiphost');
  await expect(page).toHaveURL(/\/admin\/all-stations$/);
  const dialog = page.getByRole('dialog', { name: 'Создать радио' });
  await expect(dialog).toBeVisible();
  await dialog.getByRole('button', { name: 'Закрыть' }).click();
  await expect(dialog).toBeHidden();
  await expect(page.locator('.first-broadcast')).toHaveCount(0);
  await expect(page.getByText('Нет доступных станций')).toBeVisible();
  await expect(page.locator('.page-header').getByRole('button', { name: 'Создать радио' })).toBeVisible();

  await page.reload();
  await expect(page.getByRole('heading', { name: 'Все станции' })).toBeVisible();
  await expect(page.getByRole('dialog', { name: 'Создать радио' })).toHaveCount(0);
  await expect(page.locator('.first-broadcast')).toHaveCount(0);

  // Ручное создание после сознательного выхода ведёт в обычную панель без
  // принудительного окна загрузки.
  await page.locator('.page-header').getByRole('button', { name: 'Создать радио' }).click();
  const manualDialog = page.getByRole('dialog', { name: 'Создать радио' });
  await submitCreateStation(manualDialog, 'Ручное радио', 'manual-radio');
  await expect(page).toHaveURL(/\/admin\/stations\/manual-radio$/, { timeout: 10_000 });
  await expect(uploadDialog(page)).toHaveCount(0);
  await expect(page.locator('.first-broadcast')).toHaveCount(0);
});

test('invitation to existing station with/without can_create and no stations without right', async ({
  browser,
  request,
}) => {
  const tokenExistingCan = await createInvitation(request, {
    stationIds: ['st_vanilladream'],
    canCreate: true,
  });
  const tokenExistingNo = await createInvitation(request, {
    stationIds: ['st_vanilladream'],
    canCreate: false,
  });
  const tokenNoRight = await createInvitation(request, { canCreate: false });

  {
    const context = await browser.newContext();
    const page = await context.newPage();
    await acceptInvitation(page, tokenExistingCan, 'withcan');
    await expect(page).toHaveURL(/\/admin\/stations\/vanilla-dream$/, { timeout: 10_000 });
    await expect(page.getByRole('heading', { name: 'Vanilla Dream Radio' })).toBeVisible();
    await expect(page.locator('.first-broadcast')).toHaveCount(0);
    await expect(page.getByRole('dialog', { name: 'Создать радио' })).toHaveCount(0);
    await page.getByRole('button', { name: 'Текущая станция: Vanilla Dream Radio' }).click();
    await expect(
      page.getByRole('dialog', { name: 'Выбор радиостанции' }).getByRole('button', { name: 'Создать радио' }),
    ).toBeVisible();
    await context.close();
  }

  await request.get(`${BASE}/api/mock/set-user?username=owner&role=owner`);
  {
    const context = await browser.newContext();
    const page = await context.newPage();
    await acceptInvitation(page, tokenExistingNo, 'nocan');
    await expect(page).toHaveURL(/\/admin\/stations\/vanilla-dream$/, { timeout: 10_000 });
    await expect(page.locator('.first-broadcast')).toHaveCount(0);
    await expect(page.getByRole('dialog', { name: 'Создать радио' })).toHaveCount(0);
    await page.getByRole('button', { name: 'Текущая станция: Vanilla Dream Radio' }).click();
    await expect(
      page.getByRole('dialog', { name: 'Выбор радиостанции' }).getByRole('button', { name: 'Создать радио' }),
    ).toHaveCount(0);
    await context.close();
  }

  await request.get(`${BASE}/api/mock/set-user?username=owner&role=owner`);
  {
    const context = await browser.newContext();
    const page = await context.newPage();
    await acceptInvitation(page, tokenNoRight, 'noright');
    await expect(page).toHaveURL(/\/admin\/all-stations$/, { timeout: 10_000 });
    await expect(page.getByText('У вас пока нет доступных радиостанций')).toBeVisible();
    await expect(page.getByText('Доступ к радиостанциям назначает владелец платформы.')).toBeVisible();
    await expect(page.getByRole('button', { name: 'Создать радио' })).toHaveCount(0);
    await expect(page.locator('.first-broadcast')).toHaveCount(0);
    await expect(page.getByRole('dialog', { name: 'Создать радио' })).toHaveCount(0);
    await context.close();
  }
});

test('invitation session verification failure is shown honestly without onboarding loop', async ({
  page,
  request,
}) => {
  const token = await createInvitation(request, { canCreate: true });
  let accepted = false;
  let failSessionOnce = true;
  page.on('request', (req) => {
    if (req.method() === 'POST' && req.url().endsWith(`/invitations/${token}/accept`)) {
      accepted = true;
    }
  });
  await page.route('**/api/auth/me', async (route) => {
    if (accepted && failSessionOnce) {
      failSessionOnce = false;
      await route.abort();
      return;
    }
    await route.continue();
  });

  await acceptInvitation(page, token, 'retryhost');
  await expect(page.getByRole('heading', { name: 'Не удалось открыть панель' })).toBeVisible();
  await expect(page.getByText(/не удалось подтвердить сессию/)).toBeVisible();
  await expect(page).toHaveURL(new RegExp(`/invite/${token}$`));
  await expect(page.locator('.first-broadcast')).toHaveCount(0);
  await expect(page.getByRole('dialog', { name: 'Создать радио' })).toHaveCount(0);

  await page.getByRole('button', { name: 'Повторить проверку' }).click();
  await expect(page).toHaveURL(/\/admin\/all-stations$/, { timeout: 10_000 });
  await expect(page.locator('.first-broadcast')).toContainText('Создайте своё радио');
  await expect(page.getByRole('dialog', { name: 'Создать радио' })).toBeVisible();
});

test('station create keeps draft on provisioning error and idempotent retry creates no duplicate', async ({
  page,
  request,
}) => {
  const token = await createInvitation(request, { canCreate: true });
  await acceptInvitation(page, token, 'retrycreate');
  await expect(page).toHaveURL(/\/admin\/all-stations$/);
  const dialog = page.getByRole('dialog', { name: 'Создать радио' });
  await expect(dialog).toBeVisible();

  await dialog.getByLabel('Название', { exact: true }).fill('Черновик после сбоя');
  await dialog.getByLabel('Адрес станции').fill('idem-radio');
  await dialog.getByLabel('Описание').fill('Описание сохраняется');
  const logo = dialog.locator('.station-logo-picker .station-logo');
  await expect(dialog.getByRole('button', { name: 'Другой значок' })).toBeEnabled();
  const icon = await logo.getAttribute('data-icon');
  const color = await logo.getAttribute('data-color');
  const createButton = dialog.getByRole('button', { name: 'Создать радио' });
  await expect(createButton).toBeEnabled();

  let attempts = 0;
  const keys: string[] = [];
  await page.route('**/api/admin/stations', async (route) => {
    if (route.request().method() !== 'POST') {
      await route.continue();
      return;
    }
    attempts += 1;
    keys.push(String(route.request().headers()['idempotency-key'] ?? ''));
    if (attempts === 1) {
      // Сервер уже создал станцию, но ответ потерян/заменён ошибкой.
      const created = await route.fetch();
      expect(created.status()).toBe(201);
      await route.fulfill({
        status: 502,
        contentType: 'application/json',
        body: JSON.stringify({
          detail: {
            code: 'station_provision_failed',
            message: 'Не удалось подготовить службы станции.',
            error_id: 'err_idem_1',
          },
        }),
      });
      return;
    }
    await route.continue();
  });

  await createButton.click();
  const failure = dialog.locator('.create-station-error');
  await expect(failure).toContainText('Не удалось создать радио. Повторите попытку.');
  await expect(failure).toContainText('err_idem_1');
  await expect(dialog.getByLabel('Название', { exact: true })).toHaveValue('Черновик после сбоя');
  await expect(dialog.getByLabel('Адрес станции')).toHaveValue('idem-radio');
  await expect(dialog.getByLabel('Описание')).toHaveValue('Описание сохраняется');
  await expect(logo).toHaveAttribute('data-icon', icon ?? '');
  await expect(logo).toHaveAttribute('data-color', color ?? '');
  await expect(page).toHaveURL(/\/admin\/all-stations$/);

  await createButton.click();
  await expect(page).toHaveURL(/\/admin\/stations\/idem-radio\/library$/, { timeout: 10_000 });
  expect(attempts).toBe(2);
  expect(keys[0]).toBeTruthy();
  expect(keys[1]).toBe(keys[0]);
  const publicList = await getJson<{ stations: Array<{ slug: string }> }>(request, '/api/public/stations');
  expect(publicList.stations.filter((station) => station.slug === 'idem-radio')).toHaveLength(1);
  await expect(uploadDialog(page)).toBeVisible();
});

test('empty library, filter miss, loading, error and unknown count are distinct states', async ({
  page,
  request,
  context,
}) => {
  await context.addCookies([{ name: 'mock_session', value: '1', url: BASE }]);
  const created = await request.post(`${BASE}/api/admin/stations`, {
    headers: COOKIE,
    data: { name: 'Пустое радио', slug: 'empty-radio' },
  });
  expect(created.status()).toBe(201);

  await page.goto('/admin/stations/empty-radio/library');
  await expect(page.locator('.library-empty .state__title')).toHaveText('Добавьте музыку');
  await expect(page.getByText('Загрузите хотя бы один трек, чтобы запустить эфир')).toBeVisible();
  await expect(page.getByRole('button', { name: 'Загрузить музыку' })).toBeVisible();
  await expect(page.locator('.library-empty__dropzone')).toBeVisible();
  await expect(page.getByLabel('Поиск по медиатеке')).toHaveCount(0);
  await expect(page.locator('.toolbar')).toHaveCount(0);
  await expect(page.locator('.track-table')).toHaveCount(0);
  await expect(page.getByRole('button', { name: 'Загрузить', exact: true })).toHaveCount(0);
  // Пустое состояние предложено владельцу как добровольный «Первый запуск».
  await expect(page.getByRole('button', { name: 'Первый запуск' })).toBeVisible();
  await page.getByRole('button', { name: 'Первый запуск' }).click();
  await expect(page.locator('.first-broadcast')).toContainText('Шаг 2 из 3');
  await page
    .locator('.first-broadcast')
    .getByRole('button', { name: 'Закрыть подсказку «Первый эфир»' })
    .click();
  await expect(page.locator('.first-broadcast')).toHaveCount(0);

  // Фильтр без совпадений на непустой медиатеке — отдельное состояние.
  await page.goto('/admin/stations/vanilla-dream/library');
  await expect(page.locator('.track-table tbody tr').first()).toBeVisible();
  await page.getByLabel('Поиск по медиатеке').fill('нет-такого-трека');
  await expect(page.getByText('Ничего не найдено')).toBeVisible();
  await expect(page.getByText('Добавьте музыку')).toHaveCount(0);
  await page.getByRole('button', { name: 'Сбросить фильтр' }).click();
  await expect(page.getByLabel('Поиск по медиатеке')).toHaveValue('');
  await expect(page.locator('.track-table tbody tr').first()).toBeVisible();

  // Loading — отдельное состояние, не пустая медиатека.
  await page.route('**/api/admin/stations/empty-radio/tracks**', async (route) => {
    await new Promise((resolve) => setTimeout(resolve, 500));
    await route.continue();
  });
  await page.goto('/admin/stations/empty-radio/library');
  await expect(page.getByText('Загружаем медиатеку…')).toBeVisible();
  await expect(page.locator('.library-empty .state__title')).toHaveCount(0);
  await page.unroute('**/api/admin/stations/empty-radio/tracks**');
  await expect(page.locator('.library-empty .state__title')).toHaveText('Добавьте музыку');

  // Error — отдельное состояние с повтором.
  await page.route('**/api/admin/stations/empty-radio/tracks**', (route) =>
    route.fulfill({
      status: 500,
      contentType: 'application/json',
      body: JSON.stringify({ detail: { code: 'internal_error', message: 'Сбой чтения медиатеки' } }),
    }),
  );
  await page.reload();
  await expect(page.getByText('Не удалось загрузить данные')).toBeVisible();
  await expect(page.getByText('Сбой чтения медиатеки')).toBeVisible();
  await expect(page.locator('.library-empty .state__title')).toHaveCount(0);
  await page.unroute('**/api/admin/stations/empty-radio/tracks**');

  // Неизвестный/невалидный count не считается нулём и не рисует пустую медиатеку.
  await page.route('**/api/admin/stations/empty-radio/tracks**', (route) =>
    route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({ items: [], total: 0 }),
    }),
  );
  await page.reload();
  await expect(page.getByText('Не удалось загрузить данные')).toBeVisible();
  await expect(page.locator('.library-empty .state__title')).toHaveCount(0);
  await expect(page.locator('.page-header__subtitle')).not.toContainText('0 треков');
  await page.unroute('**/api/admin/stations/empty-radio/tracks**');
});

test('upload 507, duplicate pending, bad file and partial batch keep user in library until real import', async ({
  page,
  request,
}) => {
  const { slug } = await setupOnboardingStation(page, request, {
    name: 'Загрузочное радио',
    slug: 'upload-radio',
  });
  const dialog = uploadDialog(page);
  const block = page.locator('.first-broadcast');
  await expect(block).toContainText('Шаг 2 из 3');

  await request.get(`${BASE}/api/mock/disk?reset=1&upload_507=1`);
  await uploadAudio(dialog, 'no-space.mp3');
  await expect(dialog.locator('.upload-item--error').filter({ hasText: 'no-space.mp3' })).toBeVisible({
    timeout: 20_000,
  });
  await expect(dialog.getByText('Ошибки: 1')).toBeVisible();
  expect(await tracksTotal(page, slug)).toBe(0);
  await expect(block).toContainText('Шаг 2 из 3');

  await request.get(`${BASE}/api/mock/disk?upload_507=0`);
  await uploadAudio(dialog, 'dup track.mp3');
  await expect(dialog.getByText('Требуют решения: 1')).toBeVisible({ timeout: 20_000 });
  expect(await tracksTotal(page, slug)).toBe(0);
  await expect(block).toContainText('Шаг 2 из 3');
  await expect(block).not.toContainText('Музыка добавлена');

  await uploadAudio(dialog, 'bad track.mp3');
  await expect(dialog.locator('.upload-item--error').filter({ hasText: 'bad track.mp3' })).toBeVisible();
  expect(await tracksTotal(page, slug)).toBe(0);

  await uploadAudio(dialog, 'good track.mp3');
  await expect(dialog.getByText('Добавлено: 1')).toBeVisible({ timeout: 20_000 });
  expect(await tracksTotal(page, slug)).toBe(1);
  // Окно загрузки остаётся открытым, со страницы не уходим посреди пакета.
  await expect(dialog).toBeVisible();
  await expect(page).toHaveURL(/\/admin\/stations\/upload-radio\/library$/);

  await closeUploadDialog(page);
  await expect(block).toContainText('Шаг 3 из 3');
  await expect(block.getByRole('link', { name: 'Перейти к запуску эфира' })).toBeVisible();
});

test('cancelling active upload keeps library empty and onboarding at step two', async ({
  page,
  request,
}) => {
  const { slug } = await setupOnboardingStation(page, request, {
    name: 'Отменяемое радио',
    slug: 'cancel-radio',
  });
  const dialog = uploadDialog(page);
  await request.get(`${BASE}/api/mock/disk?reset=1&upload_delay_ms=1500`);
  await uploadAudio(dialog, 'slow.mp3', 'slow');
  await expect(dialog.locator('.upload-item--uploading')).toContainText('slow.mp3');
  await dialog.getByRole('button', { name: 'Отменить' }).click();
  await expect(dialog.locator('.upload-item--error')).toContainText('Загрузка отменена');
  expect(await tracksTotal(page, slug)).toBe(0);
  await expect(page.locator('.first-broadcast')).toContainText('Шаг 2 из 3');
  await page.waitForTimeout(1700);
  expect(await tracksTotal(page, slug)).toBe(0);
  await request.get(`${BASE}/api/mock/disk?upload_delay_ms=0`);
  await closeUploadDialog(page);
  await expect(page.locator('.first-broadcast')).toContainText('Шаг 2 из 3');
});

test('explicit start failure, source action, pending close keeps accepted start and final is server-confirmed', async ({
  page,
  request,
}) => {
  const errors = collectErrors(page);
  const { slug } = await setupStationWithTrack(page, request, { slug: 'start-radio' });
  const block = page.locator('.first-broadcast');
  const mainAction = page.locator('[data-testid="broadcast-main-action"]');

  // Непригодный/пустой источник: даём действие выбрать музыку, не перезаписываем источник.
  await page.route(`**/api/admin/stations/${slug}/station/status`, async (route) => {
    const response = await route.fetch();
    const data = (await response.json()) as Record<string, unknown>;
    data.source_has_tracks = false;
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify(data),
    });
  });
  const mutationsBefore: string[] = [];
  page.on('request', (req) => {
    if (req.method() !== 'GET') mutationsBefore.push(`${req.method()} ${new URL(req.url()).pathname}`);
  });
  await page.reload();
  await expect(block).toContainText('Нужна музыка для источника');
  await expect(block.getByRole('link', { name: 'Выбрать музыку' })).toHaveAttribute(
    'href',
    `/admin/stations/${slug}/library`,
  );
  expect(mutationsBefore.some((entry) => entry.includes('/station/mode'))).toBe(false);
  await page.unroute(`**/api/admin/stations/${slug}/station/status`);
  await page.reload();
  await expect(block).toContainText('Запустите эфир');

  // Ошибка запуска: без ложного успеха, штатный повтор доступен.
  let startAttempts = 0;
  const stopRequests: string[] = [];
  page.on('request', (req) => {
    if (req.method() === 'POST' && req.url().endsWith('/station/stop')) stopRequests.push(req.url());
  });
  await page.route(`**/api/admin/stations/${slug}/station/start`, async (route) => {
    startAttempts += 1;
    if (startAttempts === 1) {
      await route.abort();
      return;
    }
    await new Promise((resolve) => setTimeout(resolve, 250));
    await route.continue();
  });
  await mainAction.click();
  await expect(block).toContainText('Не удалось запустить эфир');
  await expect(mainAction).toHaveText('Запустить эфир');
  await expect(mainAction).toBeEnabled();
  expect((await stationState(page, slug)).desired).toBe('stopped');
  await expect(block).not.toContainText('Ваше радио в эфире');
  expect(stopRequests).toHaveLength(0);

  await mainAction.click();
  await expect(block).toContainText('Эфир запускается…');
  // Закрытие подсказки не отменяет уже принятый запрос запуска.
  await block.getByRole('button', { name: 'Закрыть подсказку «Первый эфир»' }).click();
  await expect(block).toHaveCount(0);
  await expect
    .poll(async () => (await stationState(page, slug)).status, { timeout: 10_000 })
    .toBe('on_air');
  await expect(mainAction).toHaveText('Остановить эфир');
  expect(stopRequests).toHaveLength(0);
  await page.reload();
  await expect(page.getByRole('heading', { name: 'Готовое радио' })).toBeVisible();
  await expect(page.locator('.first-broadcast')).toHaveCount(0);
  expect(errors).toEqual([]);
});

test('owner new station and existing admin never get intrusive onboarding; other tab stays selected', async ({
  page,
  request,
  context,
}) => {
  await context.addCookies([{ name: 'mock_session', value: '1', url: BASE }]);
  await page.goto('/admin/stations/vanilla-dream');
  await expect(page.getByRole('heading', { name: 'Vanilla Dream Radio' })).toBeVisible();
  await expect(page.locator('.first-broadcast')).toHaveCount(0);
  await page.goto('/admin/stations/vanilla-dream/library');
  await expect(page.locator('.track-table tbody tr').first()).toBeVisible();
  await expect(page.locator('.first-broadcast')).toHaveCount(0);

  const otherTab = await context.newPage();
  await otherTab.goto('/admin/stations/vanilla-dream');
  await expect(otherTab.getByRole('heading', { name: 'Vanilla Dream Radio' })).toBeVisible();

  await page.getByRole('button', { name: 'Текущая станция: Vanilla Dream Radio' }).click();
  const menu = page.getByRole('dialog', { name: 'Выбор радиостанции' });
  await menu.getByRole('button', { name: 'Создать радио' }).click();
  const dialog = page.getByRole('dialog', { name: 'Создать радио' });
  await expect(dialog).toBeVisible();
  await submitCreateStation(dialog, 'Десятое радио', 'tenth-radio');
  await expect(page).toHaveURL(/\/admin\/stations\/tenth-radio\/library$/, { timeout: 10_000 });
  await expect(uploadDialog(page)).toBeVisible();
  await closeUploadDialog(page);
  await expect(page.locator('.first-broadcast')).toHaveCount(0);
  await expect(page.locator('.library-empty .state__title')).toHaveText('Добавьте музыку');
  await page.reload();
  await expect(uploadDialog(page)).toHaveCount(0);
  await expect(page.locator('.first-broadcast')).toHaveCount(0);

  // Соседняя вкладка не переключилась на созданную станцию.
  await expect(otherTab).toHaveURL(/\/admin\/stations\/vanilla-dream$/);
  await expect(otherTab.getByRole('heading', { name: 'Vanilla Dream Radio' })).toBeVisible();
  await otherTab.close();

  // Опытный администратор с назначенной станцией тоже не получает курс.
  await request.get(
    `${BASE}/api/mock/set-user?username=ops&role=admin&can_create=1&stations=vanilla-dream`,
  );
  const adminContext = await context.browser()!.newContext();
  const adminPage = await adminContext.newPage();
  await adminContext.addCookies([{ name: 'mock_session', value: '1', url: BASE }]);
  await adminPage.goto('/admin');
  await expect(adminPage).toHaveURL(/\/admin\/stations\/vanilla-dream$/);
  await expect(adminPage.locator('.first-broadcast')).toHaveCount(0);
  await adminPage.goto('/admin/stations/vanilla-dream/library');
  await expect(adminPage.locator('.first-broadcast')).toHaveCount(0);
  await adminContext.close();
});

test('onboarding state is scoped by station id: rename keeps, skip syncs tabs, delete cleans', async ({
  page,
  request,
  context,
}) => {
  const { slug } = await setupOnboardingStation(page, request, {
    name: 'Переименуемое радио',
    slug: 'rename-radio',
  });
  await closeUploadDialog(page);
  await expect(page.locator('.first-broadcast')).toContainText('Шаг 2 из 3');

  const stations = await getJson<{ stations: Array<{ id: string; slug: string }> }>(
    page.request,
    '/api/admin/stations',
  );
  const station = stations.stations.find((item) => item.slug === slug);
  expect(station?.id).toBeTruthy();
  const stationId = station!.id;
  const onboardingKeys = await page.evaluate(() =>
    Object.keys(localStorage).filter((key) => key.startsWith('vd.onboarding.v1')),
  );
  expect(onboardingKeys.some((key) => key.includes(stationId) && !key.includes(slug))).toBe(true);

  // Переименование slug сохраняет состояние по ID.
  await page.goto(`/admin/stations/${slug}/settings`);
  await expect(page.getByRole('heading', { name: 'Настройки', exact: true })).toBeVisible();
  await page.getByLabel('Адрес станции').fill('renamed-radio');
  const about = page
    .locator('.settings-panel')
    .filter({ has: page.getByRole('heading', { name: 'О станции' }) });
  await about.getByRole('button', { name: 'Сохранить', exact: true }).click();
  await expect(page).toHaveURL(/\/admin\/stations\/renamed-radio\/settings$/, { timeout: 10_000 });
  await page.goto('/admin/stations/renamed-radio');
  await expect(page.locator('.first-broadcast')).toContainText('Шаг 2 из 3');
  const keysAfterRename = await page.evaluate(() =>
    Object.keys(localStorage).filter((key) => key.startsWith('vd.onboarding.v1')),
  );
  expect(keysAfterRename.some((key) => key.includes(stationId))).toBe(true);
  expect(keysAfterRename.some((key) => key.includes('rename-radio') || key.includes('renamed-radio'))).toBe(
    false,
  );

  // Две вкладки: пропуск в активной вкладке скрывает подсказку и в соседней.
  const secondTab = await context.newPage();
  await secondTab.goto('/admin/stations/renamed-radio/library');
  await expect(secondTab.locator('.first-broadcast')).toContainText('Шаг 2 из 3');
  await page.goto('/admin/stations/renamed-radio/library');
  await expect(page.locator('.first-broadcast')).toContainText('Шаг 2 из 3');
  await page
    .locator('.first-broadcast')
    .getByRole('button', { name: 'Закрыть подсказку «Первый эфир»' })
    .click();
  await expect(page.locator('.first-broadcast')).toHaveCount(0);
  await expect(secondTab.locator('.first-broadcast')).toHaveCount(0);
  await secondTab.reload();
  await expect(secondTab.locator('.first-broadcast')).toHaveCount(0);
  await expect(secondTab.getByRole('button', { name: 'Первый запуск' })).toBeVisible();
  await secondTab.getByRole('button', { name: 'Первый запуск' }).click();
  await expect(secondTab.locator('.first-broadcast')).toContainText('Шаг 2 из 3');
  await secondTab.close();

  // Удаление станции очищает её scoped-состояние.
  await request.get(`${BASE}/api/mock/set-user?username=owner&role=owner`);
  await page.goto('/admin/all-stations');
  await expect(page.getByRole('heading', { name: 'Все станции' })).toBeVisible();
  await page.getByRole('button', { name: 'Действия со станцией Переименуемое радио' }).click();
  await page.getByRole('menuitem', { name: 'Удалить', exact: true }).click();
  const deleteDialog = page.getByRole('dialog', { name: 'Удалить радио?' });
  await expect(deleteDialog).toBeVisible();
  await deleteDialog.getByLabel('Название станции для подтверждения').fill('Переименуемое радио');
  await deleteDialog.getByRole('button', { name: 'Удалить навсегда' }).click();
  await expect(deleteDialog).toBeHidden();
  const keysAfterDelete = await page.evaluate(() =>
    Object.keys(localStorage).filter((key) => key.startsWith('vd.onboarding.v1')),
  );
  expect(keysAfterDelete.some((key) => key.includes(stationId))).toBe(false);
});

test('login errors stay on the login page and valid existing login gets no intrusive onboarding', async ({
  page,
  context,
}) => {
  const errors = collectErrors(page);
  await page.goto('/admin/login');
  await page.getByLabel('Логин', { exact: true }).fill('owner');
  await page.getByLabel('Пароль', { exact: true }).fill('wrong-password');
  await page.getByRole('button', { name: 'Войти' }).click();
  await expect(page.getByText('Неверный логин или пароль')).toBeVisible();
  await expect(page).toHaveURL(/\/admin\/login$/);
  await expect(page.locator('.first-broadcast')).toHaveCount(0);
  await expect(page.getByRole('dialog', { name: 'Создать радио' })).toHaveCount(0);

  await page.getByLabel('Пароль', { exact: true }).fill('e2e-owner-password');
  await page.getByRole('button', { name: 'Войти' }).click();
  await expect(page).toHaveURL(/\/admin\/stations\/vanilla-dream$/);
  await expect(page.locator('.first-broadcast')).toHaveCount(0);
  await context.clearCookies();
  expect(errors).toEqual([]);
});

test('onboarding create surface fits desktop and mobile without horizontal overflow', async ({
  browser,
  request,
}) => {
  await request.get(`${BASE}/api/mock/empty-stations`);
  for (const viewport of [
    { width: 1920, height: 1080 },
    { width: 1366, height: 768 },
    { width: 390, height: 844 },
    { width: 320, height: 568 },
  ]) {
    const context = await browser.newContext({ viewport });
    await context.addCookies([{ name: 'mock_session', value: '1', url: BASE }]);
    const page = await context.newPage();
    const errors = collectErrors(page);
    await page.goto('/admin/all-stations');
    await expect(page.getByRole('heading', { name: 'Все станции' })).toBeVisible();
    const resume = page.getByRole('button', { name: 'Первый запуск' });
    await expect(resume).toBeVisible();
    await resume.click();
    const createDialog = page.getByRole('dialog', { name: 'Создать радио' });
    await expect(createDialog).toBeVisible();
    await createDialog.getByRole('button', { name: 'Отмена' }).click();
    await expect(createDialog).toBeHidden();
    const block = page.locator('.first-broadcast');
    await expect(block).toContainText('Создайте своё радио');
    const metrics = await block.evaluate((element) => {
      const box = element.getBoundingClientRect();
      return {
        left: box.left,
        right: box.right,
        width: box.width,
        scrollWidth: document.documentElement.scrollWidth,
        innerWidth: window.innerWidth,
      };
    });
    expect(metrics.left, `${viewport.width} left`).toBeGreaterThanOrEqual(0);
    expect(metrics.right, `${viewport.width} right`).toBeLessThanOrEqual(viewport.width + 1);
    expect(metrics.scrollWidth - metrics.innerWidth, `${viewport.width} overflow`).toBeLessThanOrEqual(1);
    await expect(
      block.getByRole('button', { name: 'Закрыть подсказку «Первый эфир»' }),
    ).toBeVisible();
    expect(errors).toEqual([]);
    await context.close();
  }
});

test('revoked station ACL removes onboarding and shows honest unavailable state', async ({
  page,
  request,
}) => {
  const { slug } = await setupOnboardingStation(page, request, {
    name: 'Отзываемое радио',
    slug: 'revoke-radio',
  });
  await closeUploadDialog(page);
  await expect(page.locator('.first-broadcast')).toContainText('Шаг 2 из 3');
  await page.route(`**/api/admin/stations/${slug}/tracks**`, (route) =>
    route.fulfill({
      status: 403,
      contentType: 'application/json',
      body: JSON.stringify({
        detail: { code: 'station_forbidden', message: 'Доступ к станции отсутствует' },
      }),
    }),
  );
  await page.getByRole('button', { name: 'Обновить список' }).click();
  await expect(page.getByText('Доступ к станции отозван')).toBeVisible({ timeout: 10_000 });
  await expect(page.locator('.first-broadcast')).toHaveCount(0);
  await expect(page.getByRole('link', { name: 'Доступные станции' })).toBeVisible();
});
