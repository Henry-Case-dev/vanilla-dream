import { expect, test } from '@playwright/test';
import type { APIRequestContext, BrowserContext, Locator, Page } from '@playwright/test';
import { STATION_DELETE_TIMEOUT_MS } from '../src/lib/api';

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

async function createOwnerStation(
  request: APIRequestContext,
  options: { name: string; slug: string; withTrack?: boolean },
): Promise<{ id: string; slug: string; name: string }> {
  const created = await request.post(`${BASE}/api/admin/stations`, {
    headers: COOKIE,
    data: { name: options.name, slug: options.slug },
  });
  expect(created.ok()).toBe(true);
  if (options.withTrack) {
    const uploaded = await request.post(
      `${BASE}/api/admin/stations/${options.slug}/tracks/upload`,
      {
        headers: COOKIE,
        multipart: {
          file: {
            name: 'one-track.mp3',
            mimeType: 'audio/mpeg',
            buffer: Buffer.from('audio-data-one-track'),
          },
        },
      },
    );
    expect(uploaded.ok()).toBe(true);
    expect(((await uploaded.json()) as { status?: string }).status).toBe('added');
  }
  const list = await getJson<{ stations: Array<{ id: string; slug: string; name: string }> }>(
    request,
    '/api/admin/stations',
  );
  const station = list.stations.find((item) => item.slug === options.slug);
  expect(station, `station ${options.slug}`).toBeTruthy();
  return station!;
}

async function seedScopedOnboardingState(
  page: Page,
  stationId: string,
  slug: string,
): Promise<void> {
  await page.evaluate(
    ({ stationId, slug }) => {
      localStorage.setItem(
        `vd.onboarding.v1:station:acc_owner:${encodeURIComponent(stationId)}`,
        JSON.stringify({ status: 'active' }),
      );
      localStorage.setItem(
        `vd.onboarding.v1:station:acc_other:${encodeURIComponent(stationId)}`,
        JSON.stringify({ status: 'skipped' }),
      );
      localStorage.setItem(
        'vd.onboarding.v1:station:acc_owner:st_keep',
        JSON.stringify({ status: 'completed' }),
      );
      localStorage.setItem(
        'vd.onboarding.v1:account:acc_owner',
        JSON.stringify({ status: 'active' }),
      );
      sessionStorage.setItem('vd.admin.station', slug);
    },
    { stationId, slug },
  );
}

async function expectScopedOnboardingStatePresent(
  page: Page,
  stationId: string,
  slug: string,
): Promise<void> {
  const state = await page.evaluate(
    ({ stationId, slug }) => ({
      keys: Object.keys(localStorage).filter((key) => key.startsWith('vd.onboarding.v1')),
      allKeys: Object.keys(localStorage),
      stored: sessionStorage.getItem('vd.admin.station'),
      own: localStorage.getItem(
        `vd.onboarding.v1:station:acc_owner:${encodeURIComponent(stationId)}`,
      ),
    }),
    { stationId, slug },
  );
  expect(state.keys.some((key) => key.includes(stationId))).toBe(true);
  expect(state.own).toBeTruthy();
  expect(state.allKeys.some((key) => key.includes(slug))).toBe(false);
  expect(state.stored).toBe(slug);
}

async function expectScopedOnboardingStateCleared(
  page: Page,
  stationId: string,
  slug: string,
): Promise<void> {
  const state = await page.evaluate(
    ({ stationId, slug }) => ({
      keys: Object.keys(localStorage).filter((key) => key.startsWith('vd.onboarding.v1')),
      allKeys: Object.keys(localStorage),
      stored: sessionStorage.getItem('vd.admin.station'),
    }),
    { stationId, slug },
  );
  expect(state.keys.some((key) => key.includes(stationId))).toBe(false);
  expect(state.allKeys.some((key) => key.includes(slug))).toBe(false);
  // Состояние другой станции не затрагивается.
  expect(state.keys.some((key) => key.includes('st_keep'))).toBe(true);
  expect(state.stored).toBeNull();
}

interface DeleteActivity {
  deleteStarted: boolean;
  deleteFinished: boolean;
  deleteStatus: number | null;
  deleteBody: Record<string, unknown> | null;
  background404: string[];
  listWithoutStation: number;
}

function observeStationDeletion(page: Page, slug: string): DeleteActivity {
  const activity: DeleteActivity = {
    deleteStarted: false,
    deleteFinished: false,
    deleteStatus: null,
    deleteBody: null,
    background404: [],
    listWithoutStation: 0,
  };
  page.on('request', (req) => {
    if (
      req.method() === 'DELETE' &&
      new URL(req.url()).pathname === `/api/admin/stations/${slug}`
    ) {
      activity.deleteStarted = true;
    }
  });
  page.on('response', (res) => {
    const req = res.request();
    const path = new URL(res.url()).pathname;
    if (req.method() === 'DELETE' && path === `/api/admin/stations/${slug}`) {
      activity.deleteFinished = true;
      activity.deleteStatus = res.status();
      void res
        .json()
        .then((body) => {
          activity.deleteBody = body as Record<string, unknown>;
        })
        .catch(() => undefined);
      return;
    }
    if (!activity.deleteStarted || activity.deleteFinished) return;
    if (
      res.status() === 404 &&
      (path.startsWith(`/api/admin/stations/${slug}`) ||
        path.startsWith(`/api/public/stations/${slug}`))
    ) {
      activity.background404.push(path);
    }
    if (req.method() === 'GET' && path === '/api/admin/stations') {
      void res
        .json()
        .then((body) => {
          const stations = Array.isArray((body as { stations?: unknown[] }).stations)
            ? (body as { stations: Array<{ slug?: string }> }).stations
            : [];
          if (!stations.some((station) => station.slug === slug)) {
            activity.listWithoutStation += 1;
          }
        })
        .catch(() => undefined);
    }
  });
  return activity;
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
  // AMEND-1: единственная кнопка публичного плеера — в шапке Обзора,
  // в onboarding остались только копирование ссылки и завершение.
  await expect(finalBlock.getByRole('link', { name: 'Открыть публичный плеер' })).toHaveCount(0);
  await expect(finalBlock.getByRole('link', { name: 'Публичный плеер' })).toHaveCount(0);
  const publicLinks = page.locator('main.main').getByRole('link', { name: 'Публичный плеер' });
  await expect(publicLinks).toHaveCount(1);
  await expect(publicLinks).toHaveAttribute('href', '/first-radio/');
  await expect(finalBlock).toContainText('Публичный плеер открывается кнопкой');
  await expect(finalBlock.getByRole('button', { name: 'Готово' })).toBeVisible();

  const copyButton = finalBlock.getByRole('button', { name: 'Скопировать ссылку на эфир' });
  await copyButton.click();
  await expect(finalBlock.getByText('Ссылка на эфир скопирована')).toBeVisible();
  expect(await page.evaluate(() => navigator.clipboard.readText())).toBe(
    `${BASE}/first-radio/radio.mp3`,
  );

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
  await expect(page.locator('.page-header').getByRole('button', { name: 'Создать радио' })).toHaveCount(0);
  await expect(
    page.locator('.first-broadcast__empty-actions').getByRole('button', { name: 'Создать радио' }),
  ).toBeVisible();

  await page.reload();
  await expect(page.getByRole('heading', { name: 'Все станции' })).toBeVisible();
  await expect(page.getByRole('dialog', { name: 'Создать радио' })).toHaveCount(0);
  await expect(page.locator('.first-broadcast')).toHaveCount(0);

  // Ручное создание после сознательного выхода ведёт в обычную панель без
  // принудительного окна загрузки.
  await page
    .locator('.first-broadcast__empty-actions')
    .getByRole('button', { name: 'Создать радио' })
    .click();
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
  await expect(page.getByText('Аккаунт создан. Не удалось проверить сессию — проверьте подключение.')).toBeVisible();
  await expect(page.getByRole('button', { name: 'Повторить проверку' })).toBeVisible();
  await expect(page.getByRole('link', { name: 'Войти' })).toHaveCount(0);
  await expect(page).toHaveURL(new RegExp(`/invite/${token}$`));
  await expect(page.locator('.first-broadcast')).toHaveCount(0);
  await expect(page.getByRole('dialog', { name: 'Создать радио' })).toHaveCount(0);

  await page.getByRole('button', { name: 'Повторить проверку' }).click();
  await expect(page).toHaveURL(/\/admin\/all-stations$/, { timeout: 10_000 });
  await expect(page.locator('.first-broadcast')).toContainText('Создайте своё радио');
  await expect(page.getByRole('dialog', { name: 'Создать радио' })).toBeVisible();
});

test('invitation accepted without an established session offers real login instead of retry loop', async ({
  page,
  request,
}) => {
  const token = await createInvitation(request, { canCreate: true });
  let accepted = false;
  let meRequests = 0;
  page.on('request', (req) => {
    if (req.method() === 'POST' && req.url().endsWith(`/invitations/${token}/accept`)) {
      accepted = true;
    }
    if (req.method() === 'GET' && req.url().includes('/api/auth/me')) meRequests += 1;
  });
  await page.route('**/api/auth/me', async (route) => {
    if (accepted) {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          authenticated: false,
          csrf_token: null,
          user: null,
          stations: [],
        }),
      });
      return;
    }
    await route.continue();
  });

  await acceptInvitation(page, token, 'nosessionhost');
  await expect(page.getByRole('heading', { name: 'Не удалось открыть панель' })).toBeVisible();
  await expect(page.getByText('Аккаунт создан, но сессия не открылась. Войдите с новым логином.')).toBeVisible();
  await expect(page.getByRole('button', { name: 'Повторить проверку' })).toHaveCount(0);
  const loginLink = page.getByRole('link', { name: 'Войти' });
  await expect(loginLink).toBeVisible();
  await expect(loginLink).toHaveAttribute('href', '/admin/login');
  await expect(page).toHaveURL(new RegExp(`/invite/${token}$`));
  await expect(page.locator('.first-broadcast')).toHaveCount(0);
  await expect(page.getByRole('dialog', { name: 'Создать радио' })).toHaveCount(0);

  // Нет зацикленного retry-запроса сессии.
  const requestsAfterFailure = meRequests;
  await page.waitForTimeout(400);
  expect(meRequests).toBe(requestsAfterFailure);

  await loginLink.click();
  await expect(page).toHaveURL(/\/admin\/login$/);
  await expect(page.getByRole('heading', { name: 'Панель управления' })).toBeVisible();
  await expect(page.getByLabel('Логин', { exact: true })).toBeVisible();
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

test('cancelling active upload shows no optimistic success and refresh reveals backend import outcome', async ({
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

  // Ждём, пока сервер получил полное multipart-тело: как и реальный backend,
  // он уже обрабатывает файл и завершит импорт даже при обрыве клиента.
  await expect
    .poll(
      async () => {
        const body = (await (
          await request.get(`${BASE}/api/mock/upload-attempts`)
        ).json()) as { attempts: Array<{ body_complete?: boolean }> };
        return body.attempts[0]?.body_complete === true;
      },
      { timeout: 5_000 },
    )
    .toBe(true);

  await dialog.getByRole('button', { name: 'Отменить' }).click();
  await expect(dialog.locator('.upload-item--error')).toContainText('Загрузка отменена');
  // UI не рисует оптимистичный успех и не двигает шаг онбординга.
  await expect(dialog.getByText('Добавлено: 0')).toBeVisible();
  await expect(page.locator('.library-empty .state__title')).toHaveText('Добавьте музыку');
  await expect(page.locator('.first-broadcast')).toContainText('Шаг 2 из 3');
  await expect(page.locator('.first-broadcast')).not.toContainText('Музыка добавлена');

  // Серверная истина: импорт всё же завершился после полного тела.
  await expect.poll(async () => tracksTotal(page, slug), { timeout: 10_000 }).toBe(1);
  // До обновления данных UI по-прежнему не показывает ложный успех.
  await expect(page.locator('.first-broadcast')).toContainText('Шаг 2 из 3');
  await expect(page.locator('.library-empty .state__title')).toHaveText('Добавьте музыку');

  // После refresh показывается фактическое состояние медиатеки.
  await page.reload();
  await expect(page.locator('.track-table tbody tr').first()).toBeVisible();
  await expect(page.locator('.first-broadcast')).toContainText('Шаг 3 из 3');
  await expect(page.locator('.first-broadcast')).toContainText('Музыка добавлена');
  await request.get(`${BASE}/api/mock/disk?upload_delay_ms=0`);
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
  // Потерянный ответ/сеть: исход неизвестен, без ложной ошибки и без успеха.
  await expect(block).toContainText('Состояние эфира уточняется');
  await expect(block).not.toContainText('Не удалось запустить эфир');
  await expect(page.locator('.toast--error')).toHaveCount(0);
  await expect(page.locator('[data-broadcast-kind]')).toHaveAttribute(
    'data-broadcast-kind',
    'unknown',
  );
  await page.locator('.broadcast-action').getByRole('button', { name: 'Обновить' }).click();
  await expect(block).toContainText('Запустите эфир');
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

test('all stations shows one primary create action across onboarding, empty and station-list states', async ({
  browser,
  request,
}) => {
  const token = await createInvitation(request, { canCreate: true });
  const context = await browser.newContext();
  const page = await context.newPage();
  await acceptInvitation(page, token, 'primaryhost');
  await expect(page).toHaveURL(/\/admin\/all-stations$/);
  const dialog = page.getByRole('dialog', { name: 'Создать радио' });
  await expect(dialog).toBeVisible();
  await expect(
    page.locator('.page--all-stations .btn--primary').filter({ hasText: 'Создать радио' }),
  ).toHaveCount(1);
  await expect(page.locator('.page-header').getByRole('button', { name: 'Создать радио' })).toHaveCount(0);
  await dialog.getByRole('button', { name: 'Закрыть' }).click();
  await expect(dialog).toBeHidden();

  await expect(page.locator('.first-broadcast')).toHaveCount(0);
  await expect(
    page.locator('.first-broadcast__empty-actions').getByRole('button', { name: 'Создать радио' }),
  ).toBeVisible();
  await expect(
    page.locator('.page--all-stations .btn--primary').filter({ hasText: 'Создать радио' }),
  ).toHaveCount(1);
  await expect(page.locator('.page-header').getByRole('button', { name: 'Создать радио' })).toHaveCount(0);
  await expect(page.getByRole('button', { name: 'Первый запуск' })).toBeVisible();
  await context.close();

  await request.get(`${BASE}/api/mock/set-user?username=owner&role=owner`);
  const ownerContext = await browser.newContext();
  await ownerContext.addCookies([{ name: 'mock_session', value: '1', url: BASE }]);
  const ownerPage = await ownerContext.newPage();
  await ownerPage.goto('/admin/all-stations');
  await expect(ownerPage.getByRole('heading', { name: 'Все станции' })).toBeVisible();
  await expect(ownerPage.locator('.station-list .station-row').first()).toBeVisible();
  await expect(ownerPage.locator('.page-header').getByRole('button', { name: 'Создать радио' })).toHaveCount(1);
  await expect(
    ownerPage.locator('.page--all-stations .btn--primary').filter({ hasText: 'Создать радио' }),
  ).toHaveCount(1);
  await expect(ownerPage.locator('.first-broadcast')).toHaveCount(0);
  await ownerContext.close();
});

test('voluntary first launch resumes a skipped account from Library and empty AllStations through new station', async ({
  page,
  request,
}) => {
  const token = await createInvitation(request, { canCreate: true });
  await acceptInvitation(page, token, 'skippedresume');
  await expect(page).toHaveURL(/\/admin\/all-stations$/);
  const dialog = page.getByRole('dialog', { name: 'Создать радио' });
  await expect(dialog).toBeVisible();
  await dialog.getByRole('button', { name: 'Закрыть' }).click();
  await expect(page.locator('.first-broadcast')).toHaveCount(0);
  const accountKey = await page.evaluate(() =>
    Object.keys(localStorage).find((key) => key.startsWith('vd.onboarding.v1:account:')),
  );
  expect(accountKey).toBeTruthy();
  expect(
    await page.evaluate((key) => JSON.parse(localStorage.getItem(key) || '{}').status, accountKey!),
  ).toBe('skipped');

  // Ручное создание после skip по-прежнему ведёт в обычный Обзор без ?upload=1.
  await page
    .locator('.first-broadcast__empty-actions')
    .getByRole('button', { name: 'Создать радио' })
    .click();
  const manualDialog = page.getByRole('dialog', { name: 'Создать радио' });
  await submitCreateStation(manualDialog, 'Пропущенное радио', 'skipped-radio');
  await expect(page).toHaveURL(/\/admin\/stations\/skipped-radio$/, { timeout: 10_000 });
  await expect(uploadDialog(page)).toHaveCount(0);
  await expect(page.locator('.first-broadcast')).toHaveCount(0);

  // Library resume реактивирует блок для skipped аккаунта и станции.
  await page.goto('/admin/stations/skipped-radio/library');
  await expect(page.locator('.library-empty .state__title')).toHaveText('Добавьте музыку');
  await page.getByRole('button', { name: 'Первый запуск' }).click();
  await expect(page.locator('.first-broadcast')).toContainText('Шаг 2 из 3');
  await page.reload();
  await expect(page.locator('.first-broadcast')).toContainText('Шаг 2 из 3');
  await page
    .locator('.first-broadcast')
    .getByRole('button', { name: 'Закрыть подсказку «Первый эфир»' })
    .click();
  await expect(page.locator('.first-broadcast')).toHaveCount(0);
  await expect(page.getByRole('button', { name: 'Первый запуск' })).toBeVisible();

  // Пустой AllStations: добровольный запуск, повторный крестик снова пишет skip.
  await request.get(`${BASE}/api/mock/empty-stations`);
  await page.goto('/admin/all-stations');
  await expect(page.getByRole('heading', { name: 'Все станции' })).toBeVisible();
  await expect(page.locator('.first-broadcast')).toHaveCount(0);
  await page.getByRole('button', { name: 'Первый запуск' }).click();
  const resumeDialog = page.getByRole('dialog', { name: 'Создать радио' });
  await expect(resumeDialog).toBeVisible();
  await expect(page.locator('.first-broadcast')).toContainText('Шаг 1 из 3');
  await resumeDialog.getByRole('button', { name: 'Отмена' }).click();
  await expect(resumeDialog).toBeHidden();
  await expect(page.locator('.first-broadcast')).toContainText('Создайте своё радио');
  await page
    .locator('.first-broadcast')
    .getByRole('button', { name: 'Закрыть подсказку «Первый эфир»' })
    .click();
  await expect(page.locator('.first-broadcast')).toHaveCount(0);
  await expect(page.getByRole('button', { name: 'Первый запуск' })).toBeVisible();
  expect(
    await page.evaluate((key) => JSON.parse(localStorage.getItem(key) || '{}').status, accountKey!),
  ).toBe('skipped');

  // Повторный добровольный запуск → создание → library?upload=1 + активный блок.
  await page.getByRole('button', { name: 'Первый запуск' }).click();
  const createDialog = page.getByRole('dialog', { name: 'Создать радио' });
  await expect(createDialog).toBeVisible();
  await submitCreateStation(createDialog, 'Возобновлённое радио', 'resumed-radio');
  await expect(page).toHaveURL(/\/admin\/stations\/resumed-radio\/library$/, { timeout: 10_000 });
  await expect(uploadDialog(page)).toBeVisible();
  await expect(page.locator('.first-broadcast')).toContainText('Шаг 2 из 3');
  expect(new URL(page.url()).search).toBe('');
  await closeUploadDialog(page);
  await page.reload();
  await expect(page.locator('.first-broadcast')).toContainText('Шаг 2 из 3');
  await expect(uploadDialog(page)).toHaveCount(0);
});

test('completed account resumes voluntarily from Library and empty AllStations; next station gets no repeat course', async ({
  page,
  request,
}) => {
  const token = await createInvitation(request, { canCreate: true });
  await acceptInvitation(page, token, 'completedresume');
  await expect(page).toHaveURL(/\/admin\/all-stations$/);
  const dialog = page.getByRole('dialog', { name: 'Создать радио' });
  await expect(dialog).toBeVisible();
  await submitCreateStation(dialog, 'Завершённое радио', 'complete-radio');
  await expect(page).toHaveURL(/\/admin\/stations\/complete-radio\/library$/, { timeout: 10_000 });
  const upload = uploadDialog(page);
  await expect(upload).toBeVisible();
  await uploadAudio(upload, 'first.mp3');
  await expect(upload.getByText('Добавлено: 1')).toBeVisible({ timeout: 20_000 });
  await closeUploadDialog(page);
  const block = page.locator('.first-broadcast');
  await expect(block).toContainText('Шаг 3 из 3');
  await block.getByRole('link', { name: 'Перейти к запуску эфира' }).click();
  await expect(page).toHaveURL(/\/admin\/stations\/complete-radio$/);
  await page.locator('[data-testid="broadcast-main-action"]').click();
  await expect(block).toContainText('Ваше радио в эфире', { timeout: 10_000 });
  await block.getByRole('button', { name: 'Готово' }).click();
  await expect(block).toHaveCount(0);
  const accountKey = await page.evaluate(() =>
    Object.keys(localStorage).find((key) => key.startsWith('vd.onboarding.v1:account:')),
  );
  expect(accountKey).toBeTruthy();
  expect(
    await page.evaluate((key) => JSON.parse(localStorage.getItem(key) || '{}').status, accountKey!),
  ).toBe('completed');

  // Новая станция после завершённого onboarding: library?upload=1, но без курса.
  await page.getByRole('button', { name: 'Текущая станция: Завершённое радио' }).click();
  const menu = page.getByRole('dialog', { name: 'Выбор радиостанции' });
  await menu.getByRole('button', { name: 'Создать радио' }).click();
  const secondDialog = page.getByRole('dialog', { name: 'Создать радио' });
  await submitCreateStation(secondDialog, 'Пустое второе', 'empty-second');
  await expect(page).toHaveURL(/\/admin\/stations\/empty-second\/library$/, { timeout: 10_000 });
  await expect(uploadDialog(page)).toBeVisible();
  await expect(page.locator('.first-broadcast')).toHaveCount(0);
  await closeUploadDialog(page);
  await expect(page.locator('.library-empty .state__title')).toHaveText('Добавьте музыку');

  // Library resume для completed аккаунта.
  await page.getByRole('button', { name: 'Первый запуск' }).click();
  await expect(page.locator('.first-broadcast')).toContainText('Шаг 2 из 3');
  await page.reload();
  await expect(page.locator('.first-broadcast')).toContainText('Шаг 2 из 3');
  await page
    .locator('.first-broadcast')
    .getByRole('button', { name: 'Закрыть подсказку «Первый эфир»' })
    .click();
  await expect(page.locator('.first-broadcast')).toHaveCount(0);

  // Пустой AllStations: добровольный запуск completed аккаунта → создание → upload + блок.
  await request.get(`${BASE}/api/mock/empty-stations`);
  await page.goto('/admin/all-stations');
  await expect(page.getByRole('heading', { name: 'Все станции' })).toBeVisible();
  await expect(page.locator('.first-broadcast')).toHaveCount(0);
  await page.getByRole('button', { name: 'Первый запуск' }).click();
  const resumeDialog = page.getByRole('dialog', { name: 'Создать радио' });
  await expect(resumeDialog).toBeVisible();
  await expect(page.locator('.first-broadcast')).toContainText('Шаг 1 из 3');
  await submitCreateStation(resumeDialog, 'После завершения', 'after-complete');
  await expect(page).toHaveURL(/\/admin\/stations\/after-complete\/library$/, { timeout: 10_000 });
  await expect(uploadDialog(page)).toBeVisible();
  await expect(page.locator('.first-broadcast')).toContainText('Шаг 2 из 3');
  await closeUploadDialog(page);
  await page.reload();
  await expect(page.locator('.first-broadcast')).toContainText('Шаг 2 из 3');
});

test('owner with zero stations and primed admin with assigned station get no automatic guide or block', async ({
  browser,
  request,
}) => {
  await request.get(`${BASE}/api/mock/set-user?username=ops&role=admin&can_create=1&stations=vanilla-dream`);
  const adminContext = await browser.newContext();
  await adminContext.addCookies([{ name: 'mock_session', value: '1', url: BASE }]);
  const adminPage = await adminContext.newPage();
  await adminPage.goto('/');
  await adminPage.evaluate(() => {
    localStorage.setItem('vd.onboarding.v1:account:acc_admin', JSON.stringify({ status: 'active' }));
  });
  await adminPage.goto('/admin/stations/vanilla-dream');
  await expect(adminPage.getByRole('heading', { name: 'Vanilla Dream Radio' })).toBeVisible();
  await expect(adminPage.locator('.first-broadcast')).toHaveCount(0);
  await adminPage.goto('/admin/stations/vanilla-dream/library');
  await expect(adminPage.locator('.track-table tbody tr').first()).toBeVisible();
  await expect(adminPage.locator('.first-broadcast')).toHaveCount(0);
  await adminContext.close();

  await request.get(`${BASE}/api/mock/reset`);
  await request.get(`${BASE}/api/mock/empty-stations`);
  const ownerContext = await browser.newContext();
  const ownerPage = await ownerContext.newPage();
  await ownerPage.goto('/admin/login');
  await ownerPage.getByLabel('Логин', { exact: true }).fill('owner');
  await ownerPage.getByLabel('Пароль', { exact: true }).fill('e2e-owner-password');
  await ownerPage.getByRole('button', { name: 'Войти' }).click();
  await expect(ownerPage).toHaveURL(/\/admin\/all-stations$/);
  await expect(ownerPage.getByRole('heading', { name: 'Все станции' })).toBeVisible();
  await expect(ownerPage.getByRole('dialog', { name: 'Создать радио' })).toHaveCount(0);
  await expect(ownerPage.locator('.first-broadcast')).toHaveCount(0);
  await expect(ownerPage.getByText('Нет доступных станций')).toBeVisible();
  await expect(ownerPage.getByRole('button', { name: 'Первый запуск' })).toBeVisible();
  await expect(ownerPage.locator('.page-header').getByRole('button', { name: 'Создать радио' })).toHaveCount(0);
  await ownerPage
    .locator('.first-broadcast__empty-actions')
    .getByRole('button', { name: 'Создать радио' })
    .click();
  const ownerDialog = ownerPage.getByRole('dialog', { name: 'Создать радио' });
  await submitCreateStation(ownerDialog, 'Радио владельца', 'owner-empty');
  await expect(ownerPage).toHaveURL(/\/admin\/stations\/owner-empty\/library$/, { timeout: 10_000 });
  await expect(uploadDialog(ownerPage)).toBeVisible();
  await expect(ownerPage.locator('.first-broadcast')).toHaveCount(0);
  await closeUploadDialog(ownerPage);
  await expect(ownerPage.locator('.library-empty .state__title')).toHaveText('Добавьте музыку');
  await expect(ownerPage.locator('.first-broadcast')).toHaveCount(0);
  await ownerContext.close();
});

test('deleting station from Settings clears scoped onboarding state and later onboarding works', async ({
  page,
  request,
  context,
}) => {
  const errors = collectErrors(page);
  await context.addCookies([{ name: 'mock_session', value: '1', url: BASE }]);
  await request.get(`${BASE}/api/mock/empty-stations`);
  await page.goto('/admin/all-stations');
  await expect(page.getByRole('heading', { name: 'Все станции' })).toBeVisible();
  await page.getByRole('button', { name: 'Первый запуск' }).click();
  const dialog = page.getByRole('dialog', { name: 'Создать радио' });
  await expect(dialog).toBeVisible();
  await submitCreateStation(dialog, 'Настройки удаления', 'settings-delete');
  await expect(page).toHaveURL(/\/admin\/stations\/settings-delete\/library$/, { timeout: 10_000 });
  await expect(uploadDialog(page)).toBeVisible();
  await closeUploadDialog(page);

  const stations = await getJson<{ stations: Array<{ id: string; slug: string }> }>(
    request,
    '/api/admin/stations',
  );
  const created = stations.stations.find((station) => station.slug === 'settings-delete');
  expect(created?.id).toBeTruthy();
  const keysBefore = await page.evaluate(() =>
    Object.keys(localStorage).filter((key) => key.startsWith('vd.onboarding.v1')),
  );
  expect(keysBefore.some((key) => key.includes(created!.id))).toBe(true);

  await page.goto('/admin/stations/settings-delete/settings');
  await expect(page.getByRole('heading', { name: 'Настройки', exact: true })).toBeVisible();
  await page.getByRole('button', { name: 'Удалить радио' }).click();
  const deleteDialog = page.getByRole('dialog', { name: 'Удалить радио?' });
  await expect(deleteDialog).toBeVisible();
  await deleteDialog.getByLabel('Название станции для подтверждения').fill('Настройки удаления');
  await deleteDialog.getByRole('button', { name: 'Удалить навсегда' }).click();
  await expect(deleteDialog).toBeHidden();
  await expect(page).toHaveURL(/\/admin\/all-stations$/);

  const keysAfter = await page.evaluate(() =>
    Object.keys(localStorage).filter((key) => key.startsWith('vd.onboarding.v1')),
  );
  expect(keysAfter.some((key) => key.includes(created!.id))).toBe(false);
  expect(keysAfter.some((key) => key.includes('settings-delete'))).toBe(false);

  // Новая станция после удаления снова проходит через добровольный запуск.
  await expect(page.locator('.first-broadcast')).toHaveCount(0);
  await page.getByRole('button', { name: 'Первый запуск' }).click();
  const nextDialog = page.getByRole('dialog', { name: 'Создать радио' });
  await expect(nextDialog).toBeVisible();
  await submitCreateStation(nextDialog, 'После удаления', 'after-delete');
  await expect(page).toHaveURL(/\/admin\/stations\/after-delete\/library$/, { timeout: 10_000 });
  await expect(uploadDialog(page)).toBeVisible();
  await expect(page.locator('.first-broadcast')).toContainText('Шаг 2 из 3');
  expect(errors).toEqual([]);
});

async function runSettingsDeleteWithInFlightStationLoss(
  page: Page,
  request: APIRequestContext,
  context: BrowserContext,
  options: { name: string; slug: string; withTrack: boolean },
): Promise<void> {
  const errors = collectErrors(page);
  await context.addCookies([{ name: 'mock_session', value: '1', url: BASE }]);
  const station = await createOwnerStation(request, options);
  const expectedTracks = options.withTrack ? 1 : 0;
  expect(await tracksTotal(page, options.slug)).toBe(expectedTracks);

  await page.goto('/admin/all-stations');
  await seedScopedOnboardingState(page, station.id, options.slug);
  await page.goto(`/admin/stations/${options.slug}/settings`);
  await expect(page.getByRole('heading', { name: 'Настройки', exact: true })).toBeVisible();
  await expectScopedOnboardingStatePresent(page, station.id, options.slug);

  // DELETE держится в полёте, пока фоновые SSE/HTTP-запросы получают 404, а
  // список станций уже не содержит удаляемую станцию.
  await request.get(`${BASE}/api/mock/c?station_delete_delay_ms=2500`);
  const activity = observeStationDeletion(page, options.slug);

  await page.getByRole('button', { name: 'Удалить радио' }).click();
  const dialog = page.getByRole('dialog', { name: 'Удалить радио?' });
  await expect(dialog).toBeVisible();
  await expect(dialog.locator('.delete-preview__facts')).toContainText(
    `${expectedTracks} ${expectedTracks === 1 ? 'трек' : 'треков'}`,
  );
  await dialog.getByLabel('Название станции для подтверждения').fill(options.name);
  const deleteButton = dialog.getByRole('button', { name: 'Удалить навсегда' });
  await expect(deleteButton).toBeEnabled();
  await deleteButton.click();

  await expect.poll(() => activity.background404.length, { timeout: 5000 }).toBeGreaterThan(0);
  await expect.poll(() => activity.listWithoutStation, { timeout: 5000 }).toBeGreaterThan(0);
  await expect(dialog).toBeVisible();
  await expect(page.getByText('Станция не найдена или удалена')).toHaveCount(0);
  await expect(page).toHaveURL(
    new RegExp(`/admin/stations/${options.slug}/settings$`),
  );

  await expect.poll(() => activity.deleteBody, { timeout: 8000 }).not.toBeNull();
  expect(activity.deleteStatus).toBe(200);
  expect(activity.deleteBody).toMatchObject({
    ok: true,
    station_dir_removed: true,
    deleted_station_id: station.id,
    slug: options.slug,
  });

  await expect(page).toHaveURL(/\/admin\/all-stations$/);
  await expect(page.getByRole('heading', { name: 'Все станции' })).toBeVisible();
  await expect(page.locator('.station-row').filter({ hasText: options.name })).toHaveCount(0);
  await expect(page.locator('.toast--success').last()).toContainText('Радио удалено');
  await expect(page.getByText('Станция не найдена или удалена')).toHaveCount(0);
  await expectScopedOnboardingStateCleared(page, station.id, options.slug);

  const after = await getJson<{ stations: Array<{ slug: string }> }>(
    request,
    '/api/admin/stations',
  );
  expect(after.stations.some((item) => item.slug === options.slug)).toBe(false);
  expect(errors).toEqual([]);
}

test('production delete from Settings navigates and cleans state for a station with one track', async ({
  page,
  request,
  context,
}) => {
  await runSettingsDeleteWithInFlightStationLoss(page, request, context, {
    name: 'Удаляемое с треком',
    slug: 'delete-with-track',
    withTrack: true,
  });
});

test('production delete from Settings navigates and cleans state for an empty station', async ({
  page,
  request,
  context,
}) => {
  await runSettingsDeleteWithInFlightStationLoss(page, request, context, {
    name: 'Удаляемое пустое',
    slug: 'delete-empty',
    withTrack: false,
  });
});

test('production delete from AllStations clears onboarding/session and keeps the list consistent', async ({
  page,
  request,
  context,
}) => {
  const errors = collectErrors(page);
  await context.addCookies([{ name: 'mock_session', value: '1', url: BASE }]);
  const station = await createOwnerStation(request, {
    name: 'Удаляемое из списка',
    slug: 'delete-from-list',
  });

  await page.goto('/admin/all-stations');
  await seedScopedOnboardingState(page, station.id, station.slug);
  await page.goto('/admin/all-stations');
  await expect(page.getByRole('heading', { name: 'Все станции' })).toBeVisible();
  await expect(page.locator('.station-row').filter({ hasText: station.name })).toHaveCount(1);
  await expectScopedOnboardingStatePresent(page, station.id, station.slug);

  await request.get(`${BASE}/api/mock/c?station_delete_delay_ms=2000`);
  const activity = observeStationDeletion(page, station.slug);
  await page.getByRole('button', { name: `Действия со станцией ${station.name}` }).click();
  await page.getByRole('menuitem', { name: 'Удалить', exact: true }).click();
  const dialog = page.getByRole('dialog', { name: 'Удалить радио?' });
  await expect(dialog).toBeVisible();
  await dialog.getByLabel('Название станции для подтверждения').fill(station.name);
  await dialog.getByRole('button', { name: 'Удалить навсегда' }).click();

  await expect.poll(() => activity.background404.length, { timeout: 5000 }).toBeGreaterThan(0);
  await expect.poll(() => activity.listWithoutStation, { timeout: 5000 }).toBeGreaterThan(0);
  await expect(dialog).toBeVisible();
  await expect(page.getByText('Станция не найдена или удалена')).toHaveCount(0);
  await expect.poll(() => activity.deleteBody, { timeout: 8000 }).not.toBeNull();
  expect(activity.deleteBody).toMatchObject({ ok: true, station_dir_removed: true });

  await expect(dialog).toBeHidden();
  await expect(page).toHaveURL(/\/admin\/all-stations$/);
  await expect(page.locator('.station-row').filter({ hasText: station.name })).toHaveCount(0);
  await expect(page.locator('.toast--success').last()).toContainText('Радио удалено');
  await expectScopedOnboardingStateCleared(page, station.id, station.slug);
  const after = await getJson<{ stations: Array<{ slug: string }> }>(
    request,
    '/api/admin/stations',
  );
  expect(after.stations.some((item) => item.slug === station.slug)).toBe(false);
  expect(errors).toEqual([]);
});

test('delete failure, 409 and incomplete keep dialog, onboarding state and URL, then retry succeeds', async ({
  page,
  request,
  context,
}) => {
  await context.addCookies([{ name: 'mock_session', value: '1', url: BASE }]);
  const modes = [
    {
      mode: 'incomplete',
      message: 'Не удалось полностью удалить станцию. Повторите попытку.',
      hint: 'Станция не удалена полностью',
      delayMs: 2200,
      hidden: true,
      clearsConfirm: false,
    },
    {
      mode: 'tombstone',
      message: 'Станция ожидает повторного удаления.',
      hint: 'Станция не удалена полностью',
      delayMs: 2200,
      hidden: true,
      clearsConfirm: true,
    },
    {
      mode: 'error',
      message: 'Не удалось удалить станцию. Повторите попытку.',
      hint: 'Удаление не завершено',
      delayMs: 2200,
      hidden: true,
      clearsConfirm: false,
    },
    {
      mode: 'conflict',
      message: 'Данные станции изменились. Обновите подтверждение и повторите удаление.',
      hint: 'Состояние станции изменилось',
      delayMs: 0,
      hidden: false,
      clearsConfirm: true,
    },
  ] as const;

  for (const [index, entry] of modes.entries()) {
    await request.get(`${BASE}/api/mock/reset`);
    const slug = `delete-failure-${index + 1}`;
    const name = `Неудачное удаление ${index + 1}`;
    const station = await createOwnerStation(request, { name, slug });
    await request.get(
      `${BASE}/api/mock/c?station_delete_mode=${entry.mode}&station_delete_delay_ms=${entry.delayMs}`,
    );
    await page.goto('/admin/all-stations');
    await page.evaluate(
      ({ stationId, slug }) => {
        localStorage.clear();
        sessionStorage.clear();
        localStorage.setItem(
          `vd.onboarding.v1:station:acc_owner:${encodeURIComponent(stationId)}`,
          JSON.stringify({ status: 'active' }),
        );
        localStorage.setItem(
          'vd.onboarding.v1:station:acc_owner:st_keep',
          JSON.stringify({ status: 'completed' }),
        );
        sessionStorage.setItem('vd.admin.station', slug);
      },
      { stationId: station.id, slug },
    );
    await page.goto(`/admin/stations/${slug}/settings`);
    await expect(page.getByRole('heading', { name: 'Настройки', exact: true })).toBeVisible();
    await expectScopedOnboardingStatePresent(page, station.id, slug);

    await page.getByRole('button', { name: 'Удалить радио' }).click();
    const dialog = page.getByRole('dialog', { name: 'Удалить радио?' });
    await expect(dialog).toBeVisible();
    const confirm = dialog.getByLabel('Название станции для подтверждения');
    await confirm.fill(name);
    const deleteButton = dialog.getByRole('button', { name: 'Удалить навсегда' });
    await expect(deleteButton).toBeEnabled();
    const activity = observeStationDeletion(page, slug);
    await deleteButton.click();

    if (entry.mode !== 'conflict') {
      await expect.poll(() => activity.background404.length, { timeout: 5000 }).toBeGreaterThan(0);
      await expect.poll(() => activity.listWithoutStation, { timeout: 5000 }).toBeGreaterThan(0);
      await expect(dialog).toBeVisible();
    }

    const errorBlock = dialog.locator('.delete-preview__delete-error');
    await expect(errorBlock).toContainText(entry.message);
    await expect(errorBlock).toContainText(entry.hint);
    await expect(dialog).toBeVisible();
    await expect(page.getByRole('heading', { name: 'Настройки', exact: true })).toBeVisible();
    await expect(page).toHaveURL(new RegExp(`/admin/stations/${slug}/settings$`));
    await expect(page.getByText('Станция не найдена или удалена')).toHaveCount(0);
    await expect(page.locator('.toast--success')).toHaveCount(0);
    await expectScopedOnboardingStatePresent(page, station.id, slug);
    const listAfterFailure = await getJson<{ stations: Array<{ slug: string }> }>(
      request,
      '/api/admin/stations',
    );
    // incomplete/tombstone/error оставляют tombstone deleting=1: станция скрыта
    // из списка и auth, но delete-preview и повторный DELETE по slug доступны.
    expect(listAfterFailure.stations.some((item) => item.slug === slug)).toBe(!entry.hidden);

    await expect(dialog.locator('.delete-preview__facts')).toBeVisible();
    if (entry.clearsConfirm) {
      await expect(confirm).toHaveValue('');
      await confirm.fill(name);
    } else {
      await expect(confirm).toHaveValue(name);
    }
    await request.get(`${BASE}/api/mock/c?station_delete_mode=ok&station_delete_delay_ms=200`);
    await expect(deleteButton).toBeEnabled();
    await deleteButton.click();
    await expect(page).toHaveURL(/\/admin\/all-stations$/);
    await expect(page.locator('.toast--success').last()).toContainText('Радио удалено');
    await expectScopedOnboardingStateCleared(page, station.id, slug);
  }
});

test('Settings delete_incomplete over hidden tombstone keeps dialog and retries with fresh preview', async ({
  page,
  request,
  context,
}) => {
  const errors = collectErrors(page);
  await context.addCookies([{ name: 'mock_session', value: '1', url: BASE }]);
  const slug = 'incomplete-tracked';
  const name = 'Неполное удаление с треком';
  const station = await createOwnerStation(request, { name, slug, withTrack: true });
  await page.goto('/admin/all-stations');
  await seedScopedOnboardingState(page, station.id, slug);
  await page.goto(`/admin/stations/${slug}/settings`);
  await expect(page.getByRole('heading', { name: 'Настройки', exact: true })).toBeVisible();
  await expectScopedOnboardingStatePresent(page, station.id, slug);

  await request.get(`${BASE}/api/mock/c?station_delete_mode=incomplete&station_delete_delay_ms=1800`);
  const activity = observeStationDeletion(page, slug);
  await page.getByRole('button', { name: 'Удалить радио' }).click();
  const dialog = page.getByRole('dialog', { name: 'Удалить радио?' });
  await expect(dialog.locator('.delete-preview__facts')).toContainText('1 трек');
  const confirm = dialog.getByLabel('Название станции для подтверждения');
  await confirm.fill(name);
  const deleteButton = dialog.getByRole('button', { name: 'Удалить навсегда' });
  await expect(deleteButton).toBeEnabled();
  await deleteButton.click();

  await expect.poll(() => activity.background404.length, { timeout: 5000 }).toBeGreaterThan(0);
  await expect.poll(() => activity.listWithoutStation, { timeout: 5000 }).toBeGreaterThan(0);
  await expect.poll(() => activity.deleteStatus, { timeout: 5000 }).toBe(500);
  const errorBlock = dialog.locator('.delete-preview__delete-error');
  await expect(errorBlock).toContainText('Не удалось полностью удалить станцию. Повторите попытку.');
  await expect(errorBlock).toContainText('err_mock_delete_incomplete');
  await expect(errorBlock).toContainText('Станция не удалена полностью');
  // Станция уже tombstone (deleting=1): её нет в списке и auth, но Settings и
  // диалог остаются смонтированы, busy сброшен, preview обновлён по tombstone.
  await expect(dialog).toBeVisible();
  await expect(page.getByRole('heading', { name: 'Настройки', exact: true })).toBeVisible();
  await expect(page).toHaveURL(new RegExp(`/admin/stations/${slug}/settings$`));
  await expect(page.getByText('Станция не найдена или удалена')).toHaveCount(0);
  await expect(confirm).toHaveValue(name);
  await expect(deleteButton).toBeEnabled();
  await expect(dialog.getByRole('button', { name: 'Отмена' })).toBeEnabled();
  await expect(page.locator('.toast--success')).toHaveCount(0);
  await expectScopedOnboardingStatePresent(page, station.id, slug);
  const listAfterFailure = await getJson<{ stations: Array<{ slug: string }> }>(
    request,
    '/api/admin/stations',
  );
  expect(listAfterFailure.stations.some((item) => item.slug === slug)).toBe(false);
  const meAfterFailure = await getJson<{
    authenticated: boolean;
    user: { role: string };
    stations: Array<{ slug: string }>;
  }>(request, '/api/auth/me');
  expect(meAfterFailure.authenticated).toBe(true);
  expect(meAfterFailure.user.role).toBe('owner');
  expect(meAfterFailure.stations.some((item) => item.slug === slug)).toBe(false);
  expect(
    (await request.get(`${BASE}/api/admin/stations/${slug}/delete-preview`, { headers: COOKIE })).ok(),
  ).toBe(true);

  await request.get(`${BASE}/api/mock/c?station_delete_mode=ok&station_delete_delay_ms=200`);
  await deleteButton.click();
  await expect(page).toHaveURL(/\/admin\/all-stations$/);
  await expect(page.getByRole('heading', { name: 'Все станции' })).toBeVisible();
  await expect(page.locator('.toast--success').last()).toContainText('Радио удалено');
  await expect(page.locator('.station-row').filter({ hasText: name })).toHaveCount(0);
  await expect(page.getByText('Станция не найдена или удалена')).toHaveCount(0);
  await expectScopedOnboardingStateCleared(page, station.id, slug);
  const after = await getJson<{ stations: Array<{ slug: string }> }>(
    request,
    '/api/admin/stations',
  );
  expect(after.stations.some((item) => item.slug === slug)).toBe(false);
  expect(errors).toEqual([]);
});

test('Settings delete 404 for station removed in parallel keeps dialog honest and exits cleanly', async ({
  page,
  request,
  context,
}) => {
  const errors = collectErrors(page);
  await context.addCookies([{ name: 'mock_session', value: '1', url: BASE }]);
  const slug = 'parallel-delete';
  const name = 'Параллельно удаляемое радио';
  const station = await createOwnerStation(request, { name, slug, withTrack: true });
  const keep = await createOwnerStation(request, { name: 'Остающееся радио', slug: 'keep-radio' });
  await page.goto('/admin/all-stations');
  await seedScopedOnboardingState(page, station.id, slug);
  await page.goto(`/admin/stations/${slug}/settings`);
  await expect(page.getByRole('heading', { name: 'Настройки', exact: true })).toBeVisible();
  await expectScopedOnboardingStatePresent(page, station.id, slug);

  await page.getByRole('button', { name: 'Удалить радио' }).click();
  const dialog = page.getByRole('dialog', { name: 'Удалить радио?' });
  await expect(dialog.locator('.delete-preview__facts')).toBeVisible();

  const background404: string[] = [];
  page.on('response', (res) => {
    const path = new URL(res.url()).pathname;
    if (
      res.status() === 404 &&
      (path.startsWith(`/api/admin/stations/${slug}`) ||
        path.startsWith(`/api/public/stations/${slug}`))
    ) {
      background404.push(path);
    }
  });
  // Параллельная вкладка/другой владелец удаляет станцию целиком.
  const removed = await request.delete(`${BASE}/api/admin/stations/${slug}`, {
    headers: COOKIE,
    data: { confirm_name: name },
  });
  expect(removed.ok()).toBe(true);
  await expect
    .poll(async () => background404.length, { timeout: 6000 })
    .toBeGreaterThan(0);
  await expect(dialog).toBeVisible();
  await expect(page.getByRole('heading', { name: 'Настройки', exact: true })).toBeVisible();
  await expect(page.getByText('Станция не найдена или удалена')).toHaveCount(0);
  await expect(page).toHaveURL(new RegExp(`/admin/stations/${slug}/settings$`));

  const confirm = dialog.getByLabel('Название станции для подтверждения');
  await confirm.fill(name);
  const deleteButton = dialog.getByRole('button', { name: 'Удалить навсегда' });
  await expect(deleteButton).toBeEnabled();
  await deleteButton.click();

  const errorBlock = dialog.locator('.delete-preview__delete-error');
  await expect(errorBlock).toContainText('Станция не найдена');
  await expect(errorBlock).toContainText('Станция не найдена или уже удалена');
  await expect(dialog).toBeVisible();
  await expect(page.getByRole('heading', { name: 'Настройки', exact: true })).toBeVisible();
  await expect(page).toHaveURL(new RegExp(`/admin/stations/${slug}/settings$`));
  await expect(page.getByText('Станция не найдена или удалена')).toHaveCount(0);
  await expect(dialog.locator('.delete-preview__facts')).toHaveCount(0);
  await expect(confirm).toBeDisabled();
  await expect(deleteButton).toBeDisabled();
  await expect(dialog.getByRole('button', { name: 'Отмена' })).toBeEnabled();
  await expect(page.locator('.toast--success')).toHaveCount(0);
  await expectScopedOnboardingStatePresent(page, station.id, slug);

  // Другой владелец/станция и ACL не затронуты.
  const me = await getJson<{
    authenticated: boolean;
    user: { role: string };
    stations: Array<{ slug: string }>;
  }>(request, '/api/auth/me');
  expect(me.authenticated).toBe(true);
  expect(me.user.role).toBe('owner');
  expect(me.stations.some((item) => item.slug === keep.slug)).toBe(true);
  expect(me.stations.some((item) => item.slug === slug)).toBe(false);

  await dialog.getByRole('button', { name: 'Отмена' }).click();
  await expect(dialog).toBeHidden();
  await expect(page).toHaveURL(/\/admin\/all-stations$/);
  await expect(page.getByRole('heading', { name: 'Все станции' })).toBeVisible();
  await expect(page.getByText('Станция не найдена или удалена')).toHaveCount(0);
  await expect(page.locator('.station-row').filter({ hasText: keep.name })).toHaveCount(1);
  await expect(page.locator('.station-row').filter({ hasText: name })).toHaveCount(0);
  // Закрытие после 404 не выдаёт ложную очистку onboarding/session.
  await expectScopedOnboardingStatePresent(page, station.id, slug);
  expect(errors).toEqual([]);
});

test('hung station DELETE times out with honest error, clears busy and retries successfully', async ({
  page,
  request,
  context,
}) => {
  const errors = collectErrors(page);
  await context.addCookies([{ name: 'mock_session', value: '1', url: BASE }]);
  const slug = 'timeout-delete';
  const name = 'Зависшее удаление';
  const station = await createOwnerStation(request, { name, slug, withTrack: true });
  await page.goto('/admin/all-stations');
  await seedScopedOnboardingState(page, station.id, slug);
  await page.goto(`/admin/stations/${slug}/settings`);
  await expect(page.getByRole('heading', { name: 'Настройки', exact: true })).toBeVisible();
  await request.get(`${BASE}/api/mock/c?station_delete_mode=timeout`);

  await page.getByRole('button', { name: 'Удалить радио' }).click();
  const dialog = page.getByRole('dialog', { name: 'Удалить радио?' });
  await expect(dialog.locator('.delete-preview__facts')).toContainText('1 трек');
  const confirm = dialog.getByLabel('Название станции для подтверждения');
  await confirm.fill(name);
  const deleteButton = dialog.getByRole('button', { name: 'Удалить навсегда' });
  await expect(deleteButton).toBeEnabled();

  await page.clock.install();
  const deleteRequest = page.waitForRequest(
    (req) => req.method() === 'DELETE' && new URL(req.url()).pathname === `/api/admin/stations/${slug}`,
  );
  await deleteButton.click();
  await deleteRequest;
  await expect(dialog.getByRole('button', { name: 'Отмена' })).toBeDisabled();
  await page.clock.fastForward(STATION_DELETE_TIMEOUT_MS + 1000);

  const errorBlock = dialog.locator('.delete-preview__delete-error');
  await expect(errorBlock).toContainText(
    'Превышено время ожидания удаления. Проверьте состояние станции и повторите.',
  );
  await expect(errorBlock).toContainText('Сервер мог ещё завершать удаление');
  await expect(dialog).toBeVisible();
  await expect(page.getByRole('heading', { name: 'Настройки', exact: true })).toBeVisible();
  await expect(page).toHaveURL(new RegExp(`/admin/stations/${slug}/settings$`));
  await expect(page.getByText('Станция не найдена или удалена')).toHaveCount(0);
  await expect(page.locator('.toast--success')).toHaveCount(0);
  await expectScopedOnboardingStatePresent(page, station.id, slug);
  // Preview перечитан по tombstone, busy сброшен, повтор доступен.
  await expect(dialog.getByRole('button', { name: 'Отмена' })).toBeEnabled();
  await expect(dialog.locator('.delete-preview__facts')).toBeVisible();
  await expect(confirm).toHaveValue(name);
  await expect(deleteButton).toBeEnabled();
  const tombstoneList = await getJson<{ stations: Array<{ slug: string }> }>(
    request,
    '/api/admin/stations',
  );
  expect(tombstoneList.stations.some((item) => item.slug === slug)).toBe(false);

  await request.get(`${BASE}/api/mock/c?station_delete_mode=ok&station_delete_delay_ms=200`);
  await deleteButton.click();
  await expect(page).toHaveURL(/\/admin\/all-stations$/);
  await expect(page.locator('.toast--success').last()).toContainText('Радио удалено');
  await expect(page.getByText('Станция не найдена или удалена')).toHaveCount(0);
  await expectScopedOnboardingStateCleared(page, station.id, slug);
  expect(errors).toEqual([]);
});

test('timeout then server finishes deletion: retry reports honest 404 without success or stuck state', async ({
  page,
  request,
  context,
}) => {
  const errors = collectErrors(page);
  await context.addCookies([{ name: 'mock_session', value: '1', url: BASE }]);
  const slug = 'timeout-finish';
  const name = 'Удаление после таймаута';
  const station = await createOwnerStation(request, { name, slug, withTrack: true });
  await page.goto('/admin/all-stations');
  await seedScopedOnboardingState(page, station.id, slug);
  await page.goto(`/admin/stations/${slug}/settings`);
  await expect(page.getByRole('heading', { name: 'Настройки', exact: true })).toBeVisible();
  await request.get(`${BASE}/api/mock/c?station_delete_mode=timeout_finish&station_delete_delay_ms=1500`);

  await page.getByRole('button', { name: 'Удалить радио' }).click();
  const dialog = page.getByRole('dialog', { name: 'Удалить радио?' });
  await expect(dialog.locator('.delete-preview__facts')).toBeVisible();
  const confirm = dialog.getByLabel('Название станции для подтверждения');
  await confirm.fill(name);
  const deleteButton = dialog.getByRole('button', { name: 'Удалить навсегда' });
  await expect(deleteButton).toBeEnabled();

  await page.clock.install();
  const deleteRequest = page.waitForRequest(
    (req) => req.method() === 'DELETE' && new URL(req.url()).pathname === `/api/admin/stations/${slug}`,
  );
  await deleteButton.click();
  await deleteRequest;
  await page.clock.fastForward(STATION_DELETE_TIMEOUT_MS + 1000);
  const errorBlock = dialog.locator('.delete-preview__delete-error');
  await expect(errorBlock).toContainText(
    'Превышено время ожидания удаления. Проверьте состояние станции и повторите.',
  );
  // Preview ещё tombstone до завершения серверной очистки после abort.
  await expect(deleteButton).toBeEnabled();
  await expect
    .poll(
      async () => {
        const preview = await request.get(
          `${BASE}/api/admin/stations/${slug}/delete-preview`,
          { headers: COOKIE },
        );
        return preview.status();
      },
      { timeout: 6000 },
    )
    .toBe(404);

  await deleteButton.click();
  await expect(errorBlock).toContainText('Станция не найдена');
  await expect(errorBlock).toContainText('Станция не найдена или уже удалена');
  await expect(dialog).toBeVisible();
  await expect(page.getByRole('heading', { name: 'Настройки', exact: true })).toBeVisible();
  await expect(page).toHaveURL(new RegExp(`/admin/stations/${slug}/settings$`));
  await expect(page.locator('.toast--success')).toHaveCount(0);
  await expect(deleteButton).toBeDisabled();
  await expect(dialog.getByRole('button', { name: 'Отмена' })).toBeEnabled();
  await expectScopedOnboardingStatePresent(page, station.id, slug);

  await dialog.getByRole('button', { name: 'Отмена' }).click();
  await expect(dialog).toBeHidden();
  await expect(page).toHaveURL(/\/admin\/all-stations$/);
  await expect(page.getByRole('heading', { name: 'Все станции' })).toBeVisible();
  await expect(page.getByText('Станция не найдена или удалена')).toHaveCount(0);
  await expectScopedOnboardingStatePresent(page, station.id, slug);
  expect(errors).toEqual([]);
});

test('Settings delete 400, 422 and network errors keep dialog, state and URL, then succeed', async ({
  page,
  request,
  context,
}) => {
  const errors = collectErrors(page);
  await context.addCookies([{ name: 'mock_session', value: '1', url: BASE }]);
  const slug = 'error-modes-delete';
  const name = 'Ошибочное удаление';
  const station = await createOwnerStation(request, { name, slug });
  await page.goto('/admin/all-stations');
  await seedScopedOnboardingState(page, station.id, slug);
  await page.goto(`/admin/stations/${slug}/settings`);
  await expect(page.getByRole('heading', { name: 'Настройки', exact: true })).toBeVisible();

  let attempts = 0;
  await page.route(`**/api/admin/stations/${slug}`, async (route) => {
    if (route.request().method() !== 'DELETE') {
      await route.continue();
      return;
    }
    attempts += 1;
    if (attempts === 1) {
      await route.fulfill({
        status: 422,
        contentType: 'application/json',
        body: JSON.stringify({
          detail: { code: 'invalid_body', message: 'Данные не прошли проверку.' },
        }),
      });
      return;
    }
    if (attempts === 2) {
      await route.fulfill({
        status: 400,
        contentType: 'application/json',
        body: JSON.stringify({
          detail: { code: 'invalid_body', message: 'Некорректный запрос.' },
        }),
      });
      return;
    }
    if (attempts === 3) {
      await route.abort('failed');
      return;
    }
    await route.continue();
  });

  await page.getByRole('button', { name: 'Удалить радио' }).click();
  const dialog = page.getByRole('dialog', { name: 'Удалить радио?' });
  await expect(dialog.locator('.delete-preview__facts')).toBeVisible();
  const confirm = dialog.getByLabel('Название станции для подтверждения');
  const deleteButton = dialog.getByRole('button', { name: 'Удалить навсегда' });
  const errorBlock = dialog.locator('.delete-preview__delete-error');

  await confirm.fill(name);
  await expect(deleteButton).toBeEnabled();
  await deleteButton.click();
  await expect(errorBlock).toContainText('Данные не прошли проверку.');
  await expect(errorBlock).toContainText('Состояние станции изменилось');
  await expect(confirm).toHaveValue('');
  await expect(dialog).toBeVisible();
  await expect(page).toHaveURL(new RegExp(`/admin/stations/${slug}/settings$`));
  await expect(page.locator('.toast--success')).toHaveCount(0);
  await expectScopedOnboardingStatePresent(page, station.id, slug);

  await confirm.fill(name);
  await expect(deleteButton).toBeEnabled();
  await deleteButton.click();
  await expect(errorBlock).toContainText('Некорректный запрос.');
  await expect(errorBlock).toContainText('Состояние станции изменилось');
  await expect(confirm).toHaveValue('');
  await expect(dialog).toBeVisible();
  await expect(page).toHaveURL(new RegExp(`/admin/stations/${slug}/settings$`));
  await expect(page.locator('.toast--success')).toHaveCount(0);
  await expectScopedOnboardingStatePresent(page, station.id, slug);

  await confirm.fill(name);
  await expect(deleteButton).toBeEnabled();
  await deleteButton.click();
  await expect(errorBlock).toContainText('Нет связи с сервером');
  await expect(dialog).toBeVisible();
  await expect(page.getByRole('heading', { name: 'Настройки', exact: true })).toBeVisible();
  await expect(page).toHaveURL(new RegExp(`/admin/stations/${slug}/settings$`));
  await expect(page.locator('.toast--success')).toHaveCount(0);
  await expectScopedOnboardingStatePresent(page, station.id, slug);
  await expect(confirm).toHaveValue(name);
  await expect(deleteButton).toBeEnabled();
  const listAfterErrors = await getJson<{ stations: Array<{ slug: string }> }>(
    request,
    '/api/admin/stations',
  );
  expect(listAfterErrors.stations.some((item) => item.slug === slug)).toBe(true);

  await deleteButton.click();
  await expect(page).toHaveURL(/\/admin\/all-stations$/);
  await expect(page.locator('.toast--success').last()).toContainText('Радио удалено');
  await expectScopedOnboardingStateCleared(page, station.id, slug);
  expect(attempts).toBe(4);
  expect(errors).toEqual([]);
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
