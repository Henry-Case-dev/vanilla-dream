import { expect, test } from '@playwright/test';
import type { APIRequestContext, Locator, Page } from '@playwright/test';
import { mkdirSync } from 'node:fs';

const BASE = 'http://127.0.0.1:4199';
const COOKIE = { cookie: 'mock_session=1' };
const STATION_API = '/api/admin/stations/vanilla-dream';
const CONFIG = `${STATION_API}/config`;
const SHOT_DIR = process.env.VD_WEB_SHOTS ?? 'test-results/network08-shots';

test.beforeEach(async ({ context, request }) => {
  await request.get(`${BASE}/api/mock/reset`);
  await context.clearCookies();
  await context.addCookies([{ name: 'mock_session', value: '1', url: BASE }]);
  mkdirSync(SHOT_DIR, { recursive: true });
});

async function setRandomness(
  request: APIRequestContext,
  params: Record<string, string | number | undefined>,
): Promise<void> {
  const query = new URLSearchParams();
  for (const [key, value] of Object.entries(params)) {
    if (value !== undefined) query.set(key, String(value));
  }
  const response = await request.get(`${BASE}/api/mock/randomness?${query.toString()}`);
  expect(response.ok()).toBe(true);
}

async function addExtraStation(
  request: APIRequestContext,
  params: Record<string, string | number | undefined>,
): Promise<void> {
  const query = new URLSearchParams();
  for (const [key, value] of Object.entries(params)) {
    if (value !== undefined) query.set(key, String(value));
  }
  const response = await request.get(`${BASE}/api/mock/station-extra?${query.toString()}`);
  expect(response.ok()).toBe(true);
}

async function stationConfig(page: Page, slug = 'vanilla-dream') {
  const response = await page.request.get(`${BASE}/api/admin/stations/${slug}/config`, {
    headers: COOKIE,
  });
  expect(response.ok()).toBe(true);
  const raw = (await response.json()) as Record<string, unknown> & {
    revision: number;
    slug: string;
    name: string;
    description: string | null;
    genre: string | null;
    stream_name: string | null;
    icon: string;
    color: string;
    visible: boolean;
    anu: { mode: string; own_configured: boolean; state: string };
    bitrate_override?: number | null;
    timezone_override?: string | null;
    transition_override?: string | null;
    overrides?: { bitrate: number | null; timezone: string | null; transition: string | null };
    effective: { bitrate: number; timezone: string; transition: string };
    defaults: { bitrate: number; timezone: string; transition: string } | null;
  };
  return {
    ...raw,
    overrides: raw.overrides ?? {
      bitrate: raw.bitrate_override ?? null,
      timezone: raw.timezone_override ?? null,
      transition: raw.transition_override ?? null,
    },
  };
}

async function publishAudio(page: Page): Promise<{ streams: string[] }> {
  const streams: string[] = [];
  const frame = Buffer.alloc(417);
  frame.set([0xff, 0xfb, 0x90, 0x00]);
  const audio = Buffer.concat(Array(950).fill(frame));
  await page.route('**/radio.mp3*', async (route) => {
    streams.push(new URL(route.request().url()).pathname);
    await route.fulfill({ contentType: 'audio/mpeg', body: audio });
  });
  return { streams };
}

function panel(page: Page, title: string): Locator {
  return page.locator('.settings-panel').filter({
    has: page.getByRole('heading', { name: title }),
  });
}

function settingsTab(page: Page, name: string): Locator {
  return page.getByRole('tablist', { name: 'Настройки' }).getByRole('tab', { name });
}

test('public player switches two stations with canonical identity, links, history, volume and stopped state', async ({
  page,
  request,
}) => {
  await addExtraStation(request, {
    slug: 'second-radio',
    name: 'Второе радио',
    description: 'Тихий второй эфир',
    icon: 'Waves',
    color: '#8ED6E8',
    desired: 'playing',
  });
  const { streams } = await publishAudio(page);

  await page.goto('/');
  const switcher = page.locator('.public-switcher__trigger');
  await expect(page.locator('.public-hero__title')).toHaveText('Ночной трамвай');
  // Декоративного eyebrow над заголовком нет; состояние эфира доступно в шапке.
  await expect(page.locator('.public .eyebrow')).toHaveCount(0);
  await expect(page.locator('.public__top .status-pill')).toContainText('В эфире');
  await expect(switcher).toContainText('Vanilla Dream Radio');
  await expect(page.getByRole('button', { name: 'Следующая станция' })).toBeVisible();
  await expect(page.getByRole('button', { name: 'Предыдущая станция' })).toBeVisible();

  // Канонические ссылки текущей станции и отсутствие старых root-маршрутов.
  const links = page.locator('.public');
  await expect(links.locator('a[href$="/vanilla-dream/radio.mp3"]')).toHaveCount(1);
  await expect(links.locator('a[href$="/vanilla-dream/radio.m3u"]')).toHaveCount(1);
  await expect(links.locator('a[href$="/vanilla-dream/radio.pls"]')).toHaveCount(1);
  await expect(page.locator('a[href="/radio.mp3"]')).toHaveCount(0);
  const m3u = await request.get(`${BASE}/vanilla-dream/radio.m3u`);
  expect(await m3u.text()).toContain('/vanilla-dream/radio.mp3');
  await page.getByRole('button', { name: 'Открыть подробности' }).click();
  await page.waitForTimeout(380);
  await page.getByRole('tab', { name: 'История' }).click();
  await expect(page.locator('.public-history__row').first()).toContainText('Ночной трамвай');
  await page.getByRole('tab', { name: 'Ссылки' }).click();
  await page.keyboard.press('Escape');
  await page.waitForTimeout(380);

  // Переключение стрелкой на вторую станцию меняет identity, links и history.
  await page.getByRole('button', { name: 'Следующая станция' }).click();
  await expect(page).toHaveURL(/\/second-radio\/$/);
  await expect(page.locator('.public-switcher__name')).toHaveText('Второе радио');
  await expect(page.locator('.public-switcher__desc')).toHaveText('Тихий второй эфир');
  await expect(page.locator('.public-switcher__trigger .station-logo')).toHaveAttribute('data-icon', 'Waves');
  await expect(page.locator('.public-hero__title')).toHaveText('В эфире');
  await expect(links.locator('a[href$="/second-radio/radio.mp3"]')).toHaveCount(1);
  await expect(links.locator('a[href$="/second-radio/radio.m3u"]')).toHaveCount(1);
  await expect(links.locator('a[href$="/second-radio/radio.pls"]')).toHaveCount(1);
  await expect(links.locator('a[href$="/vanilla-dream/radio.mp3"]')).toHaveCount(0);
  await page.getByRole('button', { name: 'Открыть подробности' }).click();
  await page.waitForTimeout(380);
  await page.getByRole('tab', { name: 'История' }).click();
  await expect(page.getByText('История пока пуста')).toBeVisible();
  await page.getByRole('tab', { name: 'Ссылки' }).click();
  await page.keyboard.press('Escape');
  await page.waitForTimeout(380);

  // Локальное прослушивание и громкость.
  await page.locator('.public-hero__controls .play-fab').click();
  await expect(page.locator('.public-hero__controls-title')).toHaveText('Слушаете эфир', {
    timeout: 18_000,
  });
  const audio = page.locator('audio');
  await expect
    .poll(async () => audio.evaluate((el: HTMLAudioElement) => el.currentSrc || el.src))
    .toContain('/second-radio/radio.mp3');
  await page.locator('.public-hero__controls .player-volume__toggle').click();
  const range = page.locator('.player-volume__popover .volume__range');
  await range.evaluate((element) => {
    const input = element as HTMLInputElement;
    const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')?.set;
    setter?.call(input, '0.42');
    input.dispatchEvent(new Event('input', { bubbles: true }));
  });
  await page.locator('.public-hero__controls .player-volume__toggle').click();
  await expect.poll(async () => audio.evaluate((el: HTMLAudioElement) => el.volume)).toBeGreaterThan(0.41);

  // Переключение через список станций на первую сохраняет громкость и звук.
  await switcher.click();
  const list = page.getByRole('listbox', { name: 'Список радиостанций' });
  await expect(list.getByRole('option')).toHaveCount(2);
  await list.getByRole('option', { name: /Vanilla Dream Radio/ }).click();
  await expect(page).toHaveURL(/\/vanilla-dream\/$/);
  await expect(page.locator('.public-hero__title')).toHaveText('Ночной трамвай');
  await expect(page.locator('.public-hero__controls-title')).toHaveText('Слушаете эфир', {
    timeout: 10_000,
  });
  await expect
    .poll(async () => audio.evaluate((el: HTMLAudioElement) => el.currentSrc || el.src))
    .toContain('/vanilla-dream/radio.mp3');
  await expect.poll(async () => audio.evaluate((el: HTMLAudioElement) => el.volume)).toBeGreaterThan(0.41);

  // Остановленная станция честно показывает «Не в эфире», не играет чужой поток.
  await request.get(`${BASE}/api/mock/station-extra?slug=second-radio&desired=stopped`);
  await page.getByRole('button', { name: 'Следующая станция' }).click();
  await expect(page).toHaveURL(/\/second-radio\/$/);
  await expect(page.locator('.public-hero__title')).toHaveText('Не в эфире');
  await expect(page.locator('.public__top .status-pill')).toContainText('Не в эфире');
  await expect(page.locator('.public .eyebrow')).toHaveCount(0);
  await expect
    .poll(async () => audio.evaluate((el: HTMLAudioElement) => !el.hasAttribute('src')))
    .toBe(true);
  expect(streams).toContain('/second-radio/radio.mp3');
  expect(streams).toContain('/vanilla-dream/radio.mp3');

  // Намерение слушать сохраняется при переходе к активной станции.
  await page.getByRole('button', { name: 'Предыдущая станция' }).click();
  await expect(page).toHaveURL(/\/vanilla-dream\/$/);
  await expect(page.locator('.public-hero__controls-title')).toHaveText('Слушаете эфир', {
    timeout: 10_000,
  });
  await expect
    .poll(async () => audio.evaluate((el: HTMLAudioElement) => el.currentSrc || el.src))
    .toContain('/vanilla-dream/radio.mp3');
});

test('hidden station opens by direct link without entering the public catalog and unknown slug is 404', async ({
  page,
  request,
}) => {
  await addExtraStation(request, {
    slug: 'secret-radio',
    name: 'Секретное радио',
    visible: 0,
    desired: 'playing',
  });
  await addExtraStation(request, {
    slug: 'second-radio',
    name: 'Второе радио',
    desired: 'stopped',
  });
  const publicList = await request.get(`${BASE}/api/public/stations`);
  const listBody = (await publicList.json()) as { stations: Array<{ slug: string }> };
  expect(listBody.stations.map((station) => station.slug)).toEqual([
    'vanilla-dream',
    'second-radio',
  ]);

  await page.goto('/');
  await expect(page.locator('.public-hero__title')).toHaveText('Ночной трамвай');
  await page.locator('.public-switcher__trigger').click();
  const listbox = page.getByRole('listbox', { name: 'Список радиостанций' });
  await expect(listbox.getByRole('option')).toHaveCount(2);
  await expect(listbox).not.toContainText('Секретное радио');
  await page.keyboard.press('Escape');

  // Скрытая станция доступна по прямому URL.
  await page.goto('/secret-radio/');
  await expect(page.locator('.public-switcher__name')).toHaveText('Секретное радио');
  await expect(page.locator('.public-hero__title')).toHaveText('В эфире');
  await page.locator('.public-switcher__trigger').click();
  await expect(page.getByText(/открыта по прямой ссылке/)).toBeVisible();
  const hiddenList = page.getByRole('listbox', { name: 'Список радиостанций' });
  await expect(hiddenList.getByRole('option')).toHaveCount(2);
  await expect(hiddenList).not.toContainText('Секретное радио');
  await hiddenList.getByRole('option', { name: /Vanilla Dream Radio/ }).click();
  await expect(page).toHaveURL(/\/vanilla-dream\/$/);
  await expect(page.locator('.public-hero__title')).toHaveText('Ночной трамвай');

  // Неизвестный slug — честный 404 с переходом к общему плееру.
  await page.goto('/missing-radio/');
  await expect(page.getByText('Станция не найдена')).toBeVisible();
  await page.getByRole('link', { name: 'К общему плееру' }).click();
  await expect(page).toHaveURL(/\/$/);
  await expect(page.locator('.public-hero__title')).toHaveText('Ночной трамвай');
});

test('station selector switches stations, preserves section and guards unsaved changes', async ({
  page,
  request,
}) => {
  await addExtraStation(request, {
    slug: 'second-radio',
    name: 'Второе радио',
    description: 'Второй эфир',
  });
  await page.goto('/admin/stations/vanilla-dream');
  await expect(page.getByRole('heading', { name: 'Vanilla Dream Radio' })).toBeVisible();
  const selector = page.getByRole('button', { name: 'Текущая станция: Vanilla Dream Radio' });
  await expect(selector).toBeVisible();
  await selector.click();
  const menu = page.getByRole('dialog', { name: 'Выбор радиостанции' });
  await expect(menu.getByRole('option')).toHaveCount(2);
  await expect(menu.getByRole('option', { name: /Vanilla Dream Radio/ }))
    .toHaveAttribute('aria-selected', 'true');
  const secondOption = menu.getByRole('option', { name: /Второе радио/ });
  await expect(secondOption).toHaveAttribute('href', '/admin/stations/second-radio');
  await secondOption.click();
  await expect(page).toHaveURL(/\/admin\/stations\/second-radio$/);
  await expect(page.getByRole('heading', { name: 'Второе радио' })).toBeVisible();
  await expect(page.getByRole('button', { name: 'Текущая станция: Второе радио' })).toBeVisible();
  const primaryState = await (
    await page.request.get(`${BASE}${STATION_API}/station/state`, { headers: COOKIE })
  ).json();
  expect(primaryState.desired).toBe('playing');

  // Раздел сохраняется при переключении.
  await page.goto('/admin/stations/vanilla-dream/library');
  await expect(page.getByRole('heading', { name: 'Медиатека' })).toBeVisible();
  await page.getByRole('button', { name: 'Текущая станция: Vanilla Dream Radio' }).click();
  await page.getByRole('dialog', { name: 'Выбор радиостанции' })
    .getByRole('option', { name: /Второе радио/ }).click();
  await expect(page).toHaveURL(/\/admin\/stations\/second-radio\/library$/);
  await expect(page.getByRole('heading', { name: 'Медиатека' })).toBeVisible();

  // Несохранённый черновик не переносится и не теряется молча.
  await page.goto('/admin/stations/vanilla-dream/settings');
  const nameField = page.getByLabel('Название станции');
  await expect(nameField).toBeVisible();
  await nameField.fill('Черновик до переключения');
  await expect(panel(page, 'О станции').locator('.save-state')).toHaveText('Есть изменения');
  await page.getByRole('button', { name: 'Текущая станция: Vanilla Dream Radio' }).click();
  await page.getByRole('dialog', { name: 'Выбор радиостанции' })
    .getByRole('option', { name: /Второе радио/ }).click();
  const guard = page.getByRole('dialog', { name: 'Есть несохранённые изменения' });
  await expect(guard).toBeVisible();
  await expect(guard).toContainText('останутся в текущей станции');
  await guard.getByRole('button', { name: 'Остаться' }).click();
  await expect(guard).toBeHidden();
  await expect(page).toHaveURL(/\/admin\/stations\/vanilla-dream\/settings$/);
  await expect(nameField).toHaveValue('Черновик до переключения');

  await page.getByRole('button', { name: 'Текущая станция: Vanilla Dream Radio' }).click();
  await page.getByRole('dialog', { name: 'Выбор радиостанции' })
    .getByRole('option', { name: /Второе радио/ }).click();
  await expect(guard).toBeVisible();
  await guard.getByRole('button', { name: 'Не сохранять и перейти' }).click();
  await expect(page).toHaveURL(/\/admin\/stations\/second-radio\/settings$/);
  await expect(page.getByRole('heading', { name: 'Настройки', exact: true })).toBeVisible();
  await expect(page.getByLabel('Название станции')).toHaveValue('Второе радио');
  const savedPrimary = await stationConfig(page, 'vanilla-dream');
  expect(savedPrimary.name).toBe('Vanilla Dream Radio');
});

test('creating a radio uses a draft logo, stays busy once and opens the new station library with upload', async ({
  page,
  request,
}) => {
  await setRandomness(request, { delay_ms: 450 });
  const logoRequests: string[] = [];
  page.on('request', (req) => {
    if (new URL(req.url()).pathname === '/api/admin/logo/random') logoRequests.push(req.url());
  });
  let createPosts = 0;
  await page.route('**/api/admin/stations', async (route) => {
    if (route.request().method() === 'POST') {
      createPosts += 1;
      await new Promise((resolve) => setTimeout(resolve, 400));
    }
    await route.continue();
  });

  await page.goto('/admin/all-stations');
  await expect(page.getByRole('heading', { name: 'Все станции' })).toBeVisible();
  await page.getByRole('button', { name: 'Создать радио' }).click();
  const dialog = page.getByRole('dialog', { name: 'Создать радио' });
  await expect(dialog).toBeVisible();
  const logo = dialog.locator('.station-logo-picker .station-logo');
  const shuffle = dialog.getByRole('button', { name: 'Другой значок' });
  await expect(shuffle).toBeEnabled();
  await expect.poll(() => logoRequests.length).toBe(1);
  const firstIcon = await logo.getAttribute('data-icon');
  const firstColor = await logo.getAttribute('data-color');

  await shuffle.click();
  await expect(shuffle).toBeDisabled();
  await expect(shuffle).toHaveAttribute('aria-busy', 'true');
  // Пока логотип обновляется, остальная форма не заморожена.
  const nameField = dialog.getByLabel('Название', { exact: true });
  await nameField.fill('Новый эфир');
  await expect(nameField).toHaveValue('Новый эфир');
  await expect.poll(() => logoRequests.length).toBe(2);
  await expect(shuffle).toBeEnabled();
  await expect.poll(async () => logo.getAttribute('data-icon')).not.toBe(firstIcon);
  const chosenIcon = await logo.getAttribute('data-icon');
  const chosenColor = await logo.getAttribute('data-color');
  expect(chosenColor).not.toBe(firstColor);

  const slugField = dialog.getByLabel('Адрес станции');
  await expect(slugField).toHaveValue('novyy-efir');
  await expect(dialog.getByText(`Полный адрес: ${BASE}/novyy-efir/`)).toBeVisible();
  await slugField.fill('new-radio');
  await expect(dialog.getByText('Проверяем адрес…')).toBeVisible();
  await dialog.getByLabel('Описание').fill('Черновик нового радио');
  const createButton = dialog.getByRole('button', { name: 'Создать радио' });
  await expect(createButton).toBeEnabled();
  await createButton.evaluate((element) => {
    const button = element as HTMLButtonElement;
    button.click();
    button.click();
  });
  await expect(dialog.getByText('Создаём радио…')).toBeVisible();
  await expect(page).toHaveURL(/\/admin\/stations\/new-radio\/library$/, { timeout: 10_000 });
  expect(createPosts).toBe(1);

  await expect(page.getByRole('heading', { name: 'Медиатека' })).toBeVisible();
  const uploadDialog = page.getByRole('dialog', { name: 'Загрузка музыки' });
  await expect(uploadDialog).toBeVisible();
  await uploadDialog.getByRole('button', { name: 'Закрыть' }).click();
  await expect(uploadDialog).toBeHidden();
  const config = await stationConfig(page, 'new-radio');
  expect(config.name).toBe('Новый эфир');
  expect(config.slug).toBe('new-radio');
  expect(config.description).toBe('Черновик нового радио');
  expect(config.icon).toBe(chosenIcon);
  expect(config.color).toBe(chosenColor);
  expect(config.visible).toBe(true);
  const state = (await (
    await page.request.get(`${BASE}/api/admin/stations/new-radio/station/state`, {
      headers: COOKIE,
    })
  ).json()) as { desired: string; status: string };
  expect(state.desired).toBe('stopped');
  expect(state.status).toBe('off');
  await page.goto('/admin/stations/new-radio');
  await expect(page.getByRole('heading', { name: 'Новый эфир' })).toBeVisible();
  await expect(page.locator('.page-header__status .status-pill')).toContainText('Эфир остановлен');
  expect(
    await page.locator('audio').evaluateAll((elements) =>
      elements.every((element) => !element.hasAttribute('src')),
    ),
  ).toBe(true);
});

test('station creation failure keeps the draft and logo, shows compact error_id and allows retry', async ({
  page,
  request,
}) => {
  await page.goto('/admin/all-stations');
  await expect(page.getByRole('heading', { name: 'Все станции' })).toBeVisible();

  let createAttempts = 0;
  const createKeys: Array<string | null> = [];
  await page.route('**/api/admin/stations', async (route) => {
    if (route.request().method() !== 'POST') {
      await route.continue();
      return;
    }
    createAttempts += 1;
    createKeys.push(route.request().headers()['idempotency-key'] ?? null);
    if (createAttempts === 1) {
      await route.fulfill({
        status: 409,
        contentType: 'application/json',
        body: JSON.stringify({
          detail: {
            code: 'station_publication_conflict',
            message: 'Состояние создания станции изменилось. Повторите попытку.',
          },
        }),
      });
      return;
    }
    if (createAttempts === 2) {
      await route.fulfill({
        status: 502,
        contentType: 'application/json',
        body: JSON.stringify({
          detail: {
            code: 'station_provision_failed',
            message: 'Не удалось подготовить службы станции. stderr: worker trace secret',
            error_id: 'err_ab12cd34',
            correlation_id: 'req_1234abcd5678ef90',
            cancelled: true,
          },
        }),
      });
      return;
    }
    await route.continue();
  });

  await page.getByRole('button', { name: 'Создать радио' }).click();
  const dialog = page.getByRole('dialog', { name: 'Создать радио' });
  await expect(dialog).toBeVisible();

  const logo = dialog.locator('.station-logo-picker .station-logo');
  const shuffle = dialog.getByRole('button', { name: 'Другой значок' });
  await expect(shuffle).toBeEnabled();
  const firstIcon = await logo.getAttribute('data-icon');
  await shuffle.click();
  await expect(shuffle).toBeEnabled();
  await expect.poll(async () => logo.getAttribute('data-icon')).not.toBe(firstIcon);
  const chosenIcon = await logo.getAttribute('data-icon');
  const chosenColor = await logo.getAttribute('data-color');

  const nameField = dialog.getByLabel('Название', { exact: true });
  const slugField = dialog.getByLabel('Адрес станции');
  const descriptionField = dialog.getByLabel('Описание');
  await nameField.fill('Черновик после сбоя');
  await slugField.fill('retry-radio');
  await descriptionField.fill('Описание сохраняется после ошибки');
  const createButton = dialog.getByRole('button', { name: 'Создать радио' });
  await expect(createButton).toBeEnabled();
  const failure = dialog.locator('.create-station-error');

  // 409 conflict остаётся конкретным конфликтом, а не generic системной ошибкой.
  await createButton.click();
  await expect(failure).toContainText('Состояние создания станции изменилось. Повторите попытку.');
  await expect(failure).not.toContainText('Не удалось создать радио. Повторите попытку.');
  await expect(dialog.getByText('Адрес уже занят')).toHaveCount(0);
  await expect(nameField).toHaveValue('Черновик после сбоя');
  await expect(slugField).toHaveValue('retry-radio');
  await expect(descriptionField).toHaveValue('Описание сохраняется после ошибки');
  await expect(logo).toHaveAttribute('data-icon', chosenIcon ?? '');
  await expect(logo).toHaveAttribute('data-color', chosenColor ?? '');
  await expect(createButton).toBeEnabled();
  expect(createAttempts).toBe(1);

  // Системный сбой: короткая локализованная причина + компактный ID без stderr.
  await createButton.click();
  await expect(failure).toContainText('Не удалось создать радио. Повторите попытку.');
  await expect(failure).toContainText('err_ab12cd34');
  await expect(failure).toContainText('req_1234abcd5678ef90');
  await expect(dialog).not.toContainText('Не удалось подготовить службы станции');
  await expect(dialog).not.toContainText('worker trace secret');
  await expect(nameField).toHaveValue('Черновик после сбоя');
  await expect(slugField).toHaveValue('retry-radio');
  await expect(descriptionField).toHaveValue('Описание сохраняется после ошибки');
  await expect(logo).toHaveAttribute('data-icon', chosenIcon ?? '');
  await expect(logo).toHaveAttribute('data-color', chosenColor ?? '');
  await expect(createButton).toBeEnabled();
  expect(createAttempts).toBe(2);

  // Повторная попытка создаёт станцию с тем же черновиком и логотипом.
  await createButton.click();
  await expect(page).toHaveURL(/\/admin\/stations\/retry-radio\/library$/, { timeout: 10_000 });
  expect(createAttempts).toBe(3);
  expect(createKeys).toHaveLength(3);
  expect(createKeys[0]).toBeTruthy();
  expect(new Set(createKeys).size).toBe(1);
  await expect(page.getByRole('heading', { name: 'Медиатека' })).toBeVisible();
  const retryUpload = page.getByRole('dialog', { name: 'Загрузка музыки' });
  await expect(retryUpload).toBeVisible();
  await retryUpload.getByRole('button', { name: 'Закрыть' }).click();
  await expect(retryUpload).toBeHidden();
  const config = await stationConfig(page, 'retry-radio');
  expect(config.name).toBe('Черновик после сбоя');
  expect(config.slug).toBe('retry-radio');
  expect(config.description).toBe('Описание сохраняется после ошибки');
  expect(config.icon).toBe(chosenIcon);
  expect(config.color).toBe(chosenColor);
  const publicStations = (await (await request.get(`${BASE}/api/public/stations`)).json()) as {
    stations: Array<{ slug: string }>;
  };
  expect(publicStations.stations.filter((station) => station.slug === 'retry-radio')).toHaveLength(1);
});

test('idempotency key survives retries, changes with draft and handles slug conflict after repairable failure', async ({
  page,
  request,
}) => {
  await page.goto('/admin/all-stations');
  await expect(page.getByRole('heading', { name: 'Все станции' })).toBeVisible();

  let attempts = 0;
  const seenKeys: string[] = [];
  await page.route('**/api/admin/stations', async (route) => {
    if (route.request().method() !== 'POST') {
      await route.continue();
      return;
    }
    attempts += 1;
    seenKeys.push(String(route.request().headers()['idempotency-key'] ?? ''));
    if (attempts === 1) {
      await route.fulfill({
        status: 502,
        contentType: 'application/json',
        body: JSON.stringify({
          detail: {
            code: 'station_start_failed',
            message: 'Не удалось запустить службу станции.',
            error_id: 'err_repair1',
            correlation_id: 'req_repair1',
            repairable: true,
            cancelled: false,
          },
        }),
      });
      return;
    }
    if (attempts === 2) {
      // Повтор того же ключа после repairable/потерянного ответа может
      // сообщить, что станция с таким slug уже существует.
      await route.fulfill({
        status: 409,
        contentType: 'application/json',
        body: JSON.stringify({
          detail: {
            code: 'slug_taken',
            message: 'Этот адрес станции уже занят.',
            fields: { slug: 'Адрес уже используется.' },
          },
        }),
      });
      return;
    }
    if (attempts === 3) {
      await route.fulfill({
        status: 502,
        contentType: 'application/json',
        body: JSON.stringify({
          detail: {
            code: 'station_health_failed',
            message: 'Станция не ответила на проверку готовности.',
            error_id: 'err_repair2',
            correlation_id: 'req_repair2',
            repairable: true,
            cancelled: false,
          },
        }),
      });
      return;
    }
    await route.continue();
  });

  await page.getByRole('button', { name: 'Создать радио' }).click();
  const dialog = page.getByRole('dialog', { name: 'Создать радио' });
  const nameField = dialog.getByLabel('Название', { exact: true });
  const slugField = dialog.getByLabel('Адрес станции');
  const descriptionField = dialog.getByLabel('Описание');
  await nameField.fill('Радио после починки');
  await slugField.fill('repaired-radio');
  await descriptionField.fill('Черновик сохраняется');
  const createButton = dialog.getByRole('button', { name: 'Создать радио' });
  await expect(createButton).toBeEnabled();
  const failure = dialog.locator('.create-station-error');

  await createButton.click();
  await expect(failure).toContainText('Не удалось создать радио. Повторите попытку.');
  await expect(failure).toContainText('err_repair1');
  expect(attempts).toBe(1);
  const firstKey = seenKeys[0];
  expect(firstKey).toBeTruthy();

  // Системный retry без изменения черновика использует тот же ключ.
  await createButton.click();
  expect(attempts).toBe(2);
  expect(seenKeys[1]).toBe(firstKey);
  await expect(dialog.locator('.field__error')).toContainText('Этот адрес станции уже занят.');
  await expect(failure).toHaveCount(0);
  await expect(dialog).not.toContainText('Не удалось создать радио. Повторите попытку.');
  await expect(nameField).toHaveValue('Радио после починки');
  await expect(slugField).toHaveValue('repaired-radio');
  await expect(descriptionField).toHaveValue('Черновик сохраняется');

  // Изменение существенного черновика создаёт новую операцию и новый ключ.
  await nameField.fill('Радио после починки 2');
  await slugField.fill('repaired-radio-2');
  await expect(dialog.getByText(/Полный адрес: .*repaired-radio-2\//)).toBeVisible();
  await expect(createButton).toBeEnabled();
  await createButton.click();
  await expect(failure).toContainText('err_repair2');
  expect(attempts).toBe(3);
  const changedKey = seenKeys[2];
  expect(changedKey).toBeTruthy();
  expect(changedKey).not.toBe(firstKey);

  // Повтор изменённого черновика снова сохраняет ключ и успешно создаёт станцию.
  await createButton.click();
  expect(attempts).toBe(4);
  expect(seenKeys[3]).toBe(changedKey);
  await expect(page).toHaveURL(/\/admin\/stations\/repaired-radio-2\/library$/, { timeout: 10_000 });
  const repairedUpload = page.getByRole('dialog', { name: 'Загрузка музыки' });
  await expect(repairedUpload).toBeVisible();
  await repairedUpload.getByRole('button', { name: 'Закрыть' }).click();
  await expect(repairedUpload).toBeHidden();
  const config = await stationConfig(page, 'repaired-radio-2');
  expect(config.name).toBe('Радио после починки 2');
  expect(config.description).toBe('Черновик сохраняется');
  const log = (await (await request.get(`${BASE}/api/mock/station-create-log`)).json()) as {
    requests: Array<{ idempotency_key: string | null; name: string; slug: string }>;
  };
  const last = log.requests[log.requests.length - 1];
  expect(last?.idempotency_key).toBe(changedKey);
  expect(last?.slug).toBe('repaired-radio-2');
});

test('station about settings: draft logo, metadata, slug warning, visibility and canonical redirect', async ({
  page,
}) => {
  await page.goto('/admin/stations/vanilla-dream/settings');
  await expect(page.getByRole('heading', { name: 'Настройки', exact: true })).toBeVisible();
  const about = panel(page, 'О станции');
  const logo = about.locator('.station-logo-picker .station-logo');
  const initialIcon = await logo.getAttribute('data-icon');
  const initialColor = await logo.getAttribute('data-color');

  // «Другой значок» меняет черновик, «Отмена» восстанавливает.
  await about.getByRole('button', { name: 'Другой значок' }).click();
  await expect.poll(async () => logo.getAttribute('data-icon')).not.toBe(initialIcon);
  await expect.poll(async () => logo.getAttribute('data-color')).not.toBe(initialColor);
  await expect(about.locator('.save-state')).toHaveText('Есть изменения');
  await about.getByRole('button', { name: 'Отмена' }).click();
  await expect(logo).toHaveAttribute('data-icon', initialIcon);
  await expect(logo).toHaveAttribute('data-color', initialColor);
  // Чистое состояние: одна спокойная недоступная «Сохранить», без «Нет изменений» и «Отмены».
  await expect(about.locator('.save-state')).toHaveCount(0);
  await expect(about.getByRole('button', { name: 'Сохранить', exact: true })).toBeDisabled();
  await expect(about.getByRole('button', { name: 'Отмена' })).toHaveCount(0);

  await about.getByRole('button', { name: 'Другой значок' }).click();
  await expect.poll(async () => logo.getAttribute('data-icon')).not.toBe(initialIcon);
  const chosenIcon = await logo.getAttribute('data-icon');
  const chosenColor = await logo.getAttribute('data-color');

  await page.getByLabel('Название станции').fill('Сиреневый берег');
  await about.getByText('Дополнительно').click();
  await page.getByLabel('Название в потоке').fill('Потоковый сиреневый');
  await page.getByLabel('Описание').fill('Новое описание станции');
  await page.getByLabel('Жанр').fill('Dream pop');
  await page.getByRole('checkbox', { name: 'Показывать в списке радио' }).uncheck();
  await expect(
    page.getByText('Скрывает из списка, прямая ссылка остаётся доступной'),
  ).toBeVisible();
  await page.getByLabel('Адрес станции').fill('new-wave');
  const slugWarning = page.locator('.banner--warning');
  await expect(slugWarning).toContainText('Старые ссылки перестанут работать');
  await expect(slugWarning).toContainText(`${BASE}/vanilla-dream/`);
  await expect(slugWarning).toContainText(`${BASE}/new-wave/`);

  await about.getByRole('button', { name: 'Сохранить', exact: true }).click();
  await expect(page.getByText('Изменения сохранены').first()).toBeVisible();
  await expect(page).toHaveURL(/\/admin\/stations\/new-wave\/settings$/);
  await expect(page.getByLabel('Название станции')).toHaveValue('Сиреневый берег');
  await expect(panel(page, 'О станции').locator('.save-state')).toHaveCount(0);
  await expect(
    panel(page, 'О станции').getByRole('button', { name: 'Сохранить', exact: true }),
  ).toBeDisabled();

  const saved = await stationConfig(page, 'new-wave');
  expect(saved.name).toBe('Сиреневый берег');
  expect(saved.slug).toBe('new-wave');
  expect(saved.description).toBe('Новое описание станции');
  expect(saved.genre).toBe('Dream pop');
  expect(saved.stream_name).toBe('Потоковый сиреневый');
  expect(saved.visible).toBe(false);
  expect(saved.icon).toBe(chosenIcon);
  expect(saved.color).toBe(chosenColor);

  // Старый адрес больше не обслуживает станцию, скрытая станция не в каталоге.
  await page.goto('/vanilla-dream/');
  await expect(page.getByText('Станция не найдена')).toBeVisible();
  const publicList = await page.request.get(`${BASE}/api/public/stations`);
  const listBody = (await publicList.json()) as { stations: Array<{ slug: string }> };
  expect(listBody.stations.map((station) => station.slug)).not.toContain('new-wave');
  await page.goto('/new-wave/');
  await expect(page.locator('.public-switcher__name')).toHaveText('Сиреневый берег');
  await expect(page.locator('.public-hero__title')).toHaveText('Ночной трамвай');
  const canonicalLinks = page.locator('.public');
  await expect(canonicalLinks.locator('a[href$="/new-wave/radio.mp3"]')).toHaveCount(1);
  await page.locator('.public-switcher__trigger').click();
  await expect(page.getByText(/открыта по прямой ссылке/)).toBeVisible();
  await page.keyboard.press('Escape');

  await page.goto('/admin/all-stations');
  const row = page.locator('.station-row').filter({ hasText: 'Сиреневый берег' });
  await expect(row).toContainText('Скрыто');
  await page.goto('/admin/stations/new-wave');
  const overviewPublic = page.locator('main.main').getByRole('link', { name: 'Публичный плеер' });
  await expect(overviewPublic).toHaveCount(1);
  await expect(overviewPublic).toHaveAttribute('href', '/new-wave/');
  await expect(page.locator('.sidebar').getByRole('link', { name: 'Публичный плеер' })).toHaveCount(0);
  await expect(page.locator('.sidebar__footer-link')).toHaveCount(0);
  await expect(page.locator('.links-panel a[href$="/new-wave/radio.mp3"]')).toHaveCount(1);
});

test('station broadcast and schedule overrides show inherited defaults and reset independently', async ({
  page,
}) => {
  await page.goto('/admin/stations/vanilla-dream/settings');
  const broadcast = panel(page, 'Вещание');
  const schedule = panel(page, 'Расписание');
  const bitrate = broadcast.getByLabel('Битрейт');
  await expect(bitrate).toHaveValue('__default__');
  await expect(bitrate.locator('option').first()).toHaveText('По умолчанию — 128 кбит/с');
  await bitrate.selectOption('192');
  await broadcast.getByRole('button', { name: 'Сохранить вещание' }).click();
  const bitrateDialog = page.getByRole('dialog', { name: 'Изменить битрейт этой станции?' });
  await expect(bitrateDialog).toContainText('с 128 на 192');
  await expect(bitrateDialog).toContainText('Другие станции не затронуты');
  await bitrateDialog.getByRole('button', { name: 'Сохранить', exact: true }).click();
  await expect(bitrateDialog).toBeHidden();
  await expect(broadcast.locator('.save-state')).toHaveText('Сохранено');
  let config = await stationConfig(page);
  expect(config.overrides.bitrate).toBe(192);
  expect(config.effective.bitrate).toBe(192);
  await expect(broadcast).toContainText('Фактический битрейт: 192 кбит/с');

  // Возврат к наследованию удаляет только этот override.
  await bitrate.selectOption('__default__');
  await broadcast.getByRole('button', { name: 'Сохранить вещание' }).click();
  const resetDialog = page.getByRole('dialog', { name: 'Изменить битрейт этой станции?' });
  await expect(resetDialog).toContainText('с 192 на 128');
  await resetDialog.getByRole('button', { name: 'Сохранить', exact: true }).click();
  await expect(resetDialog).toBeHidden();
  await expect.poll(async () => (await stationConfig(page)).overrides.bitrate).toBeNull();
  config = await stationConfig(page);
  expect(config.effective.bitrate).toBe(128);

  const timezone = schedule.getByLabel('Часовой пояс', { exact: true });
  await expect(timezone).toHaveRole('combobox');
  await timezone.click();
  const timezoneList = page.getByRole('listbox');
  await expect(timezoneList.getByRole('option').first()).toHaveText('По умолчанию — Asia/Magadan');
  const timezoneSearch = page.getByRole('searchbox', { name: 'Поиск: Часовой пояс' });
  await expect(timezoneSearch).toBeFocused();
  await timezoneSearch.fill('Europe/Moscow');
  await expect(timezoneList.getByRole('option')).toHaveCount(1);
  await timezoneList.getByRole('option', { name: 'Europe/Moscow', exact: true }).click();
  await expect(timezoneList).toBeHidden();
  await schedule.getByRole('button', { name: 'Сохранить расписание' }).click();
  await expect(schedule.locator('.save-state')).toHaveText('Сохранено');
  config = await stationConfig(page);
  expect(config.overrides.timezone).toBe('Europe/Moscow');
  expect(config.effective.timezone).toBe('Europe/Moscow');
  // Сброс timezone не затрагивает другие поля override.
  await timezone.click();
  const resetList = page.getByRole('listbox');
  await page.getByRole('searchbox', { name: 'Поиск: Часовой пояс' }).fill('По умолчанию');
  await resetList.getByRole('option', { name: /^По умолчанию/ }).click();
  await expect(resetList).toBeHidden();
  await schedule.getByRole('button', { name: 'Сохранить расписание' }).click();
  await expect.poll(async () => (await stationConfig(page)).overrides.timezone).toBeNull();
  config = await stationConfig(page);
  expect(config.effective.timezone).toBe('Asia/Magadan');
});

test('default playlist saves via narrow station endpoint and other settings stay on config API', async ({
  page,
  request,
}) => {
  await page.goto('/admin/stations/vanilla-dream/settings');
  const broadcast = panel(page, 'Вещание');
  const about = panel(page, 'О станции');
  const playlistSelect = broadcast.getByLabel('Плейлист по умолчанию');
  await expect(playlistSelect).toBeEnabled();

  const captured: Array<{ path: string; method: string; body: string }> = [];
  page.on('request', (req) => {
    const path = new URL(req.url()).pathname;
    if (
      req.method() !== 'PUT' ||
      (path !== `/api/admin/settings` &&
        path !== CONFIG &&
        path !== `${STATION_API}/default-playlist`)
    ) {
      return;
    }
    captured.push({ path, method: req.method(), body: req.postData() ?? '' });
  });

  const beforeConfig = await stationConfig(page);
  await playlistSelect.selectOption('p1');
  await expect(playlistSelect).toHaveValue('p1');
  await broadcast.getByRole('button', { name: 'Сохранить вещание' }).click();
  await expect(broadcast.locator('.save-state')).toHaveText('Сохранено');
  await expect.poll(() => captured.length).toBe(1);
  expect(captured[0]?.path).toBe(`${STATION_API}/default-playlist`);
  expect(JSON.parse(captured[0]?.body ?? '{}')).toEqual({ default_playlist_id: 'p1' });
  expect(captured.some((entry) => entry.path === '/api/admin/settings')).toBe(false);
  expect(captured.some((entry) => entry.path === CONFIG)).toBe(false);
  // Узкий endpoint меняет только default playlist, не ревизию конфигурации станции.
  expect((await stationConfig(page)).revision).toBe(beforeConfig.revision);
  const legacySettings = await request.get(`${BASE}/api/admin/settings`, { headers: COOKIE });
  expect(legacySettings.ok()).toBe(true);
  expect(((await legacySettings.json()) as { default_playlist_id: string }).default_playlist_id).toBe('p1');

  await page.reload();
  await expect(panel(page, 'Вещание').getByLabel('Плейлист по умолчанию')).toHaveValue('p1');

  // Возврат к автоматической медиатеке тоже уходит только в узкий endpoint.
  await panel(page, 'Вещание').getByLabel('Плейлист по умолчанию').selectOption('');
  await panel(page, 'Вещание').getByRole('button', { name: 'Сохранить вещание' }).click();
  await expect(panel(page, 'Вещание').locator('.save-state')).toHaveText('Сохранено');
  await expect.poll(() => captured.length).toBe(2);
  expect(captured[1]?.path).toBe(`${STATION_API}/default-playlist`);
  expect(JSON.parse(captured[1]?.body ?? '{}')).toEqual({ default_playlist_id: '' });

  // Название станции и переход по умолчанию уходят в config API, а не в legacy settings.
  await page.getByLabel('Название станции').fill('Плейлист тест');
  await panel(page, 'О станции').getByRole('button', { name: 'Сохранить', exact: true }).click();
  await expect(page.getByText('Изменения сохранены').first()).toBeVisible();
  await expect.poll(() => captured.filter((entry) => entry.path === CONFIG).length).toBe(1);
  const nameBody = JSON.parse(
    captured.find((entry) => entry.path === CONFIG)?.body ?? '{}',
  ) as Record<string, unknown>;
  expect(nameBody.name).toBe('Плейлист тест');
  expect(nameBody).not.toHaveProperty('default_playlist_id');
  expect(nameBody).not.toHaveProperty('bitrate');
  expect(nameBody).not.toHaveProperty('timezone');
  expect(nameBody).not.toHaveProperty('desired_state');

  await panel(page, 'Вещание').getByLabel('Переход по умолчанию').selectOption('immediate');
  await panel(page, 'Вещание').getByRole('button', { name: 'Сохранить вещание' }).click();
  await expect(panel(page, 'Вещание').locator('.save-state')).toHaveText('Сохранено');
  await expect.poll(() => captured.filter((entry) => entry.path === CONFIG).length).toBe(2);
  expect(captured.some((entry) => entry.path === '/api/admin/settings')).toBe(false);
  const transitionBody = JSON.parse(
    captured.filter((entry) => entry.path === CONFIG)[1]?.body ?? '{}',
  ) as Record<string, unknown>;
  expect(transitionBody.transition).toBe('immediate');
  expect(transitionBody).not.toHaveProperty('default_transition');
  expect(transitionBody).not.toHaveProperty('default_playlist_id');
});

test('station ANU inherits platform default and can override then return to shared', async ({
  page,
  request,
}) => {
  await setRandomness(request, {
    configured: 1,
    secret: 'platform-shared-key',
    state: 'connected',
    station_last_source: 'anu',
    quota: 'none',
  });
  await page.goto('/admin/stations/vanilla-dream/settings');
  const card = page.locator('.settings-panel.quantum-card');
  await expect(card.locator('.quantum-shared')).toContainText('Используется настройка платформы');
  await expect(card.locator('.quantum-status')).toHaveText('Подключён');
  await card.getByRole('button', { name: 'Подключить свой ключ', exact: true }).click();
  await card.getByLabel('API-ключ', { exact: true }).fill('own-station-key');
  await card.getByRole('button', { name: 'Сохранить ключ', exact: true }).click();
  await expect(card.locator('.quantum-key--masked')).toBeVisible();
  let config = await stationConfig(page);
  expect(config.anu.mode).toBe('own');
  expect(config.anu.own_configured).toBe(true);

  await card.getByRole('button', { name: 'Использовать общий', exact: true }).click();
  const dialog = page.getByRole('dialog', { name: 'Использовать общий ключ?' });
  await dialog.getByRole('button', { name: 'Использовать общий', exact: true }).click();
  await expect(card.locator('.quantum-shared')).toContainText('Используется настройка платформы');
  config = await stationConfig(page);
  expect(config.anu.mode).toBe('inherit');
  expect(config.anu.own_configured).toBe(false);
});

test('station settings 409 conflict keeps the draft and explicit reapply preserves another admin change', async ({
  page,
}) => {
  await page.goto('/admin/stations/vanilla-dream/settings');
  const nameField = page.getByLabel('Название станции');
  await nameField.fill('Мой черновик имени');
  await expect(panel(page, 'О станции').locator('.save-state')).toHaveText('Есть изменения');

  const current = await stationConfig(page);
  const conflictResp = await page.request.put(`${BASE}${CONFIG}`, {
    headers: COOKIE,
    data: { revision: current.revision, description: 'Изменено другим администратором' },
  });
  expect(conflictResp.ok()).toBe(true);

  await panel(page, 'О станции').getByRole('button', { name: 'Сохранить', exact: true }).click();
  const conflict = panel(page, 'О станции').locator('.save-state--conflict');
  await expect(conflict).toBeVisible();
  await expect(conflict).toContainText('Конфликт данных');
  await expect(conflict).toContainText('Настройки станции изменены другим администратором');
  await expect(nameField).toHaveValue('Мой черновик имени');
  await expect(conflict.getByRole('button', { name: 'Применить мои изменения' })).toBeVisible();
  await expect(conflict.getByRole('button', { name: 'Загрузить актуальные' })).toBeVisible();

  await conflict.getByRole('button', { name: 'Применить мои изменения' }).click();
  await expect(page.getByText('Изменения сохранены').first()).toBeVisible();
  const afterApply = await stationConfig(page);
  expect(afterApply.name).toBe('Мой черновик имени');
  // Чужая правка другого поля не затёрта повторным применением моего черновика.
  expect(afterApply.description).toBe('Изменено другим администратором');

  // «Загрузить актуальные» заменяет конфликтующий черновик серверными данными.
  await nameField.fill('Ещё один черновик');
  const second = await stationConfig(page);
  const secondConflict = await page.request.put(`${BASE}${CONFIG}`, {
    headers: COOKIE,
    data: { revision: second.revision, description: 'Вторая чужая правка' },
  });
  expect(secondConflict.ok()).toBe(true);
  await panel(page, 'О станции').getByRole('button', { name: 'Сохранить', exact: true }).click();
  const conflict2 = panel(page, 'О станции').locator('.save-state--conflict');
  await expect(conflict2).toBeVisible();
  await conflict2.getByRole('button', { name: 'Загрузить актуальные' }).click();
  await expect(nameField).toHaveValue('Мой черновик имени');
  await expect(page.getByLabel('Описание')).toHaveValue('Вторая чужая правка');
  await expect(panel(page, 'О станции').locator('.save-state')).toHaveCount(0);
  await expect(
    panel(page, 'О станции').getByRole('button', { name: 'Сохранить', exact: true }),
  ).toBeDisabled();
});

test('background config refresh preserves focus, draft, open details and scroll', async ({
  page,
}) => {
  await page.goto('/admin/stations/vanilla-dream/settings');
  const nameField = page.getByLabel('Название станции');
  await expect(nameField).toBeVisible();
  await nameField.fill('Фоновый черновик названия');
  await page.getByText('Дополнительно', { exact: true }).click();
  const details = page.locator('details.station-extra');
  await expect(details).toHaveAttribute('open', '');
  await nameField.focus();
  await nameField.evaluate((element) => {
    (element as HTMLInputElement).setSelectionRange(2, 5);
  });
  const selectionBefore = await nameField.evaluate((element) => {
    const input = element as HTMLInputElement;
    return [input.selectionStart, input.selectionEnd];
  });
  const scrollBefore = await page.evaluate(() => {
    const main = document.querySelector<HTMLElement>('main.main');
    if (!main) throw new Error('scroll container not found');
    main.style.scrollBehavior = 'auto';
    main.scrollTop = Math.min(180, Math.max(0, main.scrollHeight - main.clientHeight));
    return main.scrollTop;
  });
  expect(scrollBefore).toBeGreaterThan(0);

  await page.waitForResponse(
    (response) =>
      new URL(response.url()).pathname === CONFIG && response.request().method() === 'GET',
    { timeout: 25_000 },
  );
  await expect(nameField).toBeFocused();
  await expect(nameField).toHaveValue('Фоновый черновик названия');
  const selectionAfter = await nameField.evaluate((element) => {
    const input = element as HTMLInputElement;
    return [input.selectionStart, input.selectionEnd];
  });
  expect(selectionAfter).toEqual(selectionBefore);
  await expect(details).toHaveAttribute('open', '');
  expect(await page.evaluate(() => document.querySelector<HTMLElement>('main.main')?.scrollTop)).toBe(
    scrollBefore,
  );
  await expect(panel(page, 'О станции').locator('.save-state')).toHaveText('Есть изменения');
});

test('all stations lists accessible radios and owner deletes with name confirmation', async ({
  page,
  request,
}) => {
  await addExtraStation(request, {
    slug: 'delete-me',
    name: 'Удаляемое радио',
    description: 'Временная станция',
    desired: 'stopped',
  });
  await page.goto('/admin/all-stations');
  await expect(page.getByRole('heading', { name: 'Все станции' })).toBeVisible();
  const rows = page.locator('.station-row');
  await expect(rows).toHaveCount(2);
  await expect(rows.filter({ hasText: 'Удаляемое радио' })).toContainText('Остановлен');

  await page.getByRole('button', { name: 'Действия со станцией Удаляемое радио' }).click();
  await expect(page.getByRole('menuitem', { name: 'Открыть в новой вкладке' })).toBeVisible();
  await expect(page.getByRole('menuitem', { name: 'Публичный плеер' })).toBeVisible();
  await page.getByRole('menuitem', { name: 'Удалить' }).click();
  const dialog = page.getByRole('dialog', { name: 'Удалить радио?' });
  await expect(dialog).toBeVisible();
  await expect(dialog).toContainText('Объём данных');
  await expect(dialog).toContainText('Треков');
  await expect(dialog).toContainText('Остановлен');
  const confirm = dialog.getByLabel('Название станции для подтверждения');
  const deleteButton = dialog.getByRole('button', { name: 'Удалить навсегда' });
  await expect(deleteButton).toBeDisabled();
  await confirm.fill('Не то название');
  await expect(dialog.getByText('Название не совпадает')).toBeVisible();
  await expect(deleteButton).toBeDisabled();
  await confirm.fill('Удаляемое радио');
  await expect(deleteButton).toBeEnabled();
  await deleteButton.click();
  await expect(dialog).toBeHidden();
  await expect(page.getByText('Радио удалено').first()).toBeVisible();
  await expect(rows).toHaveCount(1);
  await expect(page.locator('.station-row').filter({ hasText: 'Удаляемое радио' })).toHaveCount(0);
  const publicList = await request.get(`${BASE}/api/public/stations`);
  const body = (await publicList.json()) as { stations: Array<{ slug: string }> };
  expect(body.stations.map((station) => station.slug)).not.toContain('delete-me');
  await page.goto('/delete-me/');
  await expect(page.getByText('Станция не найдена')).toBeVisible();
});

test('owner invites, revokes and sees invitation states; non-owner loses owner-only controls', async ({
  page,
  request,
}) => {
  await page.goto('/admin/admins');
  await expect(page).toHaveURL(/\/admin\/settings\/admins$/);
  await expect(page.getByRole('heading', { name: 'Настройки', exact: true })).toBeVisible();
  await expect(settingsTab(page, 'Администраторы')).toHaveAttribute('aria-selected', 'true');
  const ownerRow = page.locator('.admin-row').filter({ hasText: 'Владелец' });
  await expect(ownerRow).toContainText('owner');
  await page.getByRole('button', { name: 'Действия с администратором owner' }).click();
  await expect(page.getByRole('menuitem', { name: 'Заблокировать доступ' })).toBeDisabled();
  await expect(page.getByRole('menuitem', { name: 'Заблокировать доступ' })).toHaveAttribute(
    'title',
    'Нельзя заблокировать последнего владельца',
  );
  await expect(page.getByRole('menuitem', { name: 'Удалить аккаунт' })).toBeDisabled();
  await page.keyboard.press('Escape');

  await page.getByRole('button', { name: 'Пригласить' }).click();
  const dialog = page.getByRole('dialog', { name: 'Пригласить администратора' });
  await expect(dialog).toBeVisible();
  await expect(dialog.getByLabel('Срок действия')).toHaveValue('72');
  const ttlOptions = await dialog.getByLabel('Срок действия').locator('option').allTextContents();
  expect(ttlOptions).toEqual(['24 часа', '72 часа', '7 суток']);
  await dialog.getByRole('checkbox', { name: /Vanilla Dream Radio/ }).check();
  await dialog.getByRole('checkbox', { name: /Может создавать радио/ }).check();
  await dialog.getByRole('button', { name: 'Создать приглашение' }).click();
  const created = page.getByRole('dialog', { name: 'Приглашение создано' });
  await expect(created).toBeVisible();
  const primary = created.getByLabel('Основная ссылка');
  const reserve = created.getByLabel('Резервная ссылка');
  const primaryUrl = await primary.inputValue();
  expect(created.locator('.share-links__row').first()).toContainText('Основная ссылка');
  const reserveDetails = created.locator('.share-links__details');
  await reserveDetails.locator('summary').press('Enter');
  const reserveUrl = await reserve.inputValue();
  expect(primaryUrl).toMatch(/\/invite\/[^/]+$/);
  const token = decodeURIComponent(primaryUrl.split('/invite/')[1] ?? '');
  expect(reserveUrl).toContain(`/invite/${token}`);
  expect(created).toContainText('Vanilla Dream Radio');
  expect(created).toContainText('может создавать радио');
  const copyPrimary = created.locator('.share-links .copy-btn').first();
  await copyPrimary.click();
  await expect(copyPrimary).toHaveAttribute('aria-label', 'Скопировано');
  expect(await page.evaluate(() => navigator.clipboard.readText())).toBe(primaryUrl);
  await created.getByRole('button', { name: 'Готово' }).click();
  await expect(created).toBeHidden();

  await page.getByRole('tab', { name: /^Приглашения/ }).click();
  const invitationRow = page.locator('.invitation-row').filter({ hasText: 'Vanilla Dream Radio' });
  await expect(invitationRow).toContainText('Ожидает');
  await expect(invitationRow).toContainText('Может создавать радио');
  await invitationRow.getByRole('button', { name: 'Отозвать' }).click();
  await expect(invitationRow).toContainText('Отозвано');
  await expect(invitationRow.getByRole('button', { name: 'Отозвать' })).toHaveCount(0);

  await page.goto(`/invite/${token}`);
  await expect(page.getByRole('heading', { name: 'Приглашение недействительно' })).toBeVisible();
  await expect(page.getByText(/Приглашение отозвано/)).toBeVisible();

  // Администратор без owner-прав не получает управление платформой.
  await request.get(`${BASE}/api/mock/set-user?username=admin&role=admin&can_create=0`);
  await page.goto('/admin/all-stations');
  await expect(page.getByRole('heading', { name: 'Все станции' })).toBeVisible();
  await expect(page.getByRole('button', { name: 'Создать радио' })).toHaveCount(0);
  await expect(page.getByRole('link', { name: 'Платформа' })).toHaveCount(0);
  await expect(page.getByRole('link', { name: 'Администраторы' })).toHaveCount(0);
  await page.goto('/admin/platform');
  await expect(page.getByText('Раздел доступен только владельцу платформы.')).toBeVisible();
});

test('invite links follow API primary/reserve roles and keep the same token', async ({
  page,
  request,
}) => {
  await request.get(`${BASE}/api/mock/origins`);
  await request.get(`${BASE}/api/mock/primary?host=reserve.example`);
  await page.goto('/admin/admins');
  await expect(page).toHaveURL(/\/admin\/settings\/admins$/);
  await expect(page.getByRole('heading', { name: 'Настройки', exact: true })).toBeVisible();
  await expect(settingsTab(page, 'Администраторы')).toHaveAttribute('aria-selected', 'true');
  await page.getByRole('button', { name: 'Пригласить' }).click();
  const dialog = page.getByRole('dialog', { name: 'Пригласить администратора' });
  await expect(dialog).toBeVisible();
  await dialog.getByRole('checkbox', { name: /Vanilla Dream Radio/ }).check();
  await dialog.getByRole('button', { name: 'Создать приглашение' }).click();
  const created = page.getByRole('dialog', { name: 'Приглашение создано' });
  await expect(created).toBeVisible();
  await expect(created.locator('.share-links__row').first()).toContainText('Основная ссылка');
  const primaryUrl = await created.getByLabel('Основная ссылка').inputValue();
  expect(primaryUrl).toMatch(/^https:\/\/reserve\.example\/invite\/[^/]+$/);
  const token = decodeURIComponent(primaryUrl.split('/invite/')[1] ?? '');
  const details = created.locator('.share-links__details');
  await expect(details.locator('summary')).toHaveText('Резервная ссылка');
  await details.locator('summary').press('Enter');
  const reserveUrl = await created.getByLabel('Резервная ссылка').inputValue();
  expect(reserveUrl).toBe(`https://radio.example/invite/${encodeURIComponent(token)}`);
  expect(decodeURIComponent(reserveUrl.split('/invite/')[1] ?? '')).toBe(token);
  const copyPrimary = created.locator('.share-links__row').first().locator('.copy-btn');
  await copyPrimary.click();
  await expect(copyPrimary).toHaveAttribute('aria-label', 'Скопировано');
  expect(await page.evaluate(() => navigator.clipboard.readText())).toBe(primaryUrl);
  const copyReserve = details.locator('.copy-btn');
  await copyReserve.click();
  await expect(copyReserve).toHaveAttribute('aria-label', 'Скопировано');
  expect(await page.evaluate(() => navigator.clipboard.readText())).toBe(reserveUrl);

  // Тот же порядок ролей и одинаковый токен для reset-ссылки.
  const accepted = await request.post(`${BASE}/api/invitations/${token}/accept`, {
    data: { username: 'friend', password: 'secret-pass-1' },
  });
  expect(accepted.ok()).toBeTruthy();
  await request.get(`${BASE}/api/mock/set-user?username=owner&role=owner`);
  await page.goto('/admin/admins');
  await expect(page.locator('.admin-row').filter({ hasText: 'friend' })).toBeVisible();
  await page.getByRole('button', { name: 'Действия с администратором friend' }).click();
  await page.getByRole('menuitem', { name: 'Сбросить пароль' }).click();
  const resetDialog = page.getByRole('dialog', { name: 'Сбросить пароль администратора?' });
  await resetDialog.getByRole('button', { name: 'Создать ссылку' }).click();
  await expect(resetDialog.locator('.share-links__row').first()).toContainText('Основная ссылка');
  const resetPrimary = await resetDialog.getByLabel('Основная ссылка').inputValue();
  expect(resetPrimary).toMatch(/^https:\/\/reserve\.example\/reset\/[^/]+$/);
  const resetToken = decodeURIComponent(resetPrimary.split('/reset/')[1] ?? '');
  const resetDetails = resetDialog.locator('.share-links__details');
  await expect(resetDetails.locator('summary')).toHaveText('Резервная ссылка');
  await resetDetails.locator('summary').press('Enter');
  const resetReserve = await resetDialog.getByLabel('Резервная ссылка').inputValue();
  expect(resetReserve).toBe(`https://radio.example/reset/${encodeURIComponent(resetToken)}`);
  expect(decodeURIComponent(resetReserve.split('/reset/')[1] ?? '')).toBe(resetToken);
});

test('invitation acceptance creates an account once, reset link works once, owner can reset and revoke', async ({
  page,
  context,
  request,
}) => {
  const inviteResp = await request.post(`${BASE}/api/platform/invitations`, {
    headers: COOKIE,
    data: { station_ids: ['st_vanilladream'], can_create: true, ttl_hours: 72 },
  });
  expect(inviteResp.ok()).toBeTruthy();
  const inviteBody = (await inviteResp.json()) as { token: string; primary_url: string };
  const token = inviteBody.token;
  await context.clearCookies();
  await page.goto(`/invite/${token}`);
  await expect(page.getByRole('heading', { name: 'Приглашение в Vanilla Dream Radio' })).toBeVisible();
  await expect(page.getByText(/Доступные станции: Vanilla Dream Radio/)).toBeVisible();
  await expect(page.getByText('Можно создавать свои радиостанции')).toBeVisible();
  const username = page.getByLabel('Логин');
  const password = page.getByLabel('Пароль', { exact: true });
  const confirm = page.getByLabel('Подтверждение пароля');
  await username.fill('owner');
  await password.fill('secret-pass-1');
  await confirm.fill('secret-pass-1');
  await page.getByRole('button', { name: 'Создать аккаунт' }).click();
  await expect(page.getByText('Этот логин уже занят')).toBeVisible();
  await username.fill('friend');
  await confirm.fill('other-pass-1');
  await page.getByRole('button', { name: 'Создать аккаунт' }).click();
  await expect(page.getByText('Пароли не совпадают')).toBeVisible();
  await confirm.fill('secret-pass-1');
  await page.getByRole('button', { name: 'Создать аккаунт' }).click();
  await expect(page).toHaveURL(/\/admin\/stations\/vanilla-dream$/, { timeout: 10_000 });
  await expect(page.locator('.sidebar__account-name')).toHaveText('friend');
  await expect(page.locator('.sidebar__account-role')).toHaveText('Администратор');

  // Повторное использование приглашения отклоняется.
  await page.goto(`/invite/${token}`);
  await expect(page.getByRole('heading', { name: 'Приглашение недействительно' })).toBeVisible();
  await expect(page.getByText(/Приглашение уже использовано/)).toBeVisible();

  // Возвращаем владельца и управляем созданным аккаунтом.
  await request.get(`${BASE}/api/mock/set-user?username=owner&role=owner`);
  await page.goto('/admin/admins');
  await expect(page).toHaveURL(/\/admin\/settings\/admins$/);
  await expect(page.getByRole('heading', { name: 'Настройки', exact: true })).toBeVisible();
  await expect(settingsTab(page, 'Администраторы')).toHaveAttribute('aria-selected', 'true');
  const friendRow = page.locator('.admin-row').filter({ hasText: 'friend' });
  await expect(friendRow).toContainText('Администратор');
  await expect(friendRow).toContainText('Vanilla Dream Radio');
  await expect(friendRow).toContainText('Может создавать радио');

  await page.getByRole('button', { name: 'Действия с администратором friend' }).click();
  await page.getByRole('menuitem', { name: 'Изменить доступ' }).click();
  const accessDialog = page.getByRole('dialog', { name: 'Изменить доступ: friend' });
  await expect(accessDialog.getByRole('checkbox', { name: /Vanilla Dream Radio/ })).toBeChecked();
  await expect(accessDialog.getByRole('checkbox', { name: /Может создавать радио/ })).toBeChecked();
  await accessDialog.getByRole('button', { name: 'Отмена' }).click();

  await page.getByRole('button', { name: 'Действия с администратором friend' }).click();
  await page.getByRole('menuitem', { name: 'Сбросить пароль' }).click();
  const resetDialog = page.getByRole('dialog', { name: 'Сбросить пароль администратора?' });
  await expect(resetDialog).toContainText('friend');
  await resetDialog.getByRole('button', { name: 'Создать ссылку' }).click();
  await expect(resetDialog.locator('.share-links__row').first()).toContainText('Основная ссылка');
  const resetPrimary = await resetDialog.getByLabel('Основная ссылка').inputValue();
  await resetDialog.locator('.share-links__details > summary').press('Enter');
  const resetReserve = await resetDialog.getByLabel('Резервная ссылка').inputValue();
  expect(resetPrimary).toMatch(/\/reset\/[^/]+$/);
  expect(resetReserve).toContain('/reset/');
  const resetToken = resetPrimary.split('/reset/')[1] ?? '';
  expect(resetReserve.split('/reset/')[1]).toBe(resetToken);
  await resetDialog.getByRole('button', { name: 'Готово' }).click();

  const resetPage = await context.newPage();
  await resetPage.goto(`/reset/${resetToken}`);
  await expect(resetPage.getByRole('heading', { name: 'Сброс пароля' })).toBeVisible();
  await expect(resetPage.getByText('Аккаунт: friend')).toBeVisible();
  await resetPage.getByLabel('Новый пароль', { exact: true }).fill('new-pass-123');
  await resetPage.getByLabel('Повторите новый пароль').fill('mismatch');
  await resetPage.getByRole('button', { name: 'Сохранить пароль' }).click();
  await expect(resetPage.getByText('Пароли не совпадают')).toBeVisible();
  await resetPage.getByLabel('Повторите новый пароль').fill('new-pass-123');
  await resetPage.getByRole('button', { name: 'Сохранить пароль' }).click();
  await expect(resetPage.getByRole('heading', { name: 'Пароль изменён' })).toBeVisible();
  await resetPage.goto(`/reset/${resetToken}`);
  await expect(resetPage.getByRole('heading', { name: 'Ссылка недействительна' })).toBeVisible();
  await resetPage.close();

  await page.getByRole('button', { name: 'Действия с администратором friend' }).click();
  await page.getByRole('menuitem', { name: 'Удалить аккаунт' }).click();
  const deleteDialog = page.getByRole('dialog', { name: 'Удалить аккаунт?' });
  await expect(deleteDialog).toContainText('Станции, музыка и эфир не изменятся');
  const deleteButton = deleteDialog.getByRole('button', { name: 'Удалить аккаунт' });
  await expect(deleteButton).toBeDisabled();
  await deleteDialog.getByLabel('Логин для подтверждения').fill('friend');
  await expect(deleteButton).toBeEnabled();
  await deleteButton.click();
  await expect(deleteDialog).toBeHidden();
  await expect(page.locator('.admin-row').filter({ hasText: 'friend' })).toHaveCount(0);
});

test('expired and unknown invite/reset links show clear states', async ({ page }) => {
  await page.route('**/api/invitations/expired-token', (route) =>
    route.fulfill({
      status: 410,
      contentType: 'application/json',
      body: JSON.stringify({
        detail: { code: 'invitation_expired', message: 'Приглашение недействительно' },
      }),
    }),
  );
  await page.goto('/invite/expired-token');
  await expect(page.getByRole('heading', { name: 'Приглашение недействительно' })).toBeVisible();
  await expect(page.getByText(/Срок действия приглашения истёк/)).toBeVisible();

  await page.goto('/invite/unknown-token');
  await expect(page.getByRole('heading', { name: 'Приглашение недействительно' })).toBeVisible();
  await expect(page.getByText(/Приглашение недействительно/).first()).toBeVisible();

  await page.route('**/api/password-reset/expired-reset', (route) =>
    route.fulfill({
      status: 410,
      contentType: 'application/json',
      body: JSON.stringify({
        detail: { code: 'reset_expired', message: 'Ссылка недействительна' },
      }),
    }),
  );
  await page.goto('/reset/expired-reset');
  await expect(page.getByRole('heading', { name: 'Ссылка недействительна' })).toBeVisible();
  await expect(page.getByText(/недействительна или истекла/)).toBeVisible();
});

test('platform defaults inherit to stations and resources/services show actual data', async ({
  page,
  request,
}) => {
  await setRandomness(request, {
    configured: 0,
    state: 'not_configured',
    last_source: 'lfdr',
    quota: 'none',
    delay_ms: 350,
  });
  await page.goto('/admin/platform');
  await expect(page).toHaveURL(/\/admin\/settings\/platform$/);
  await expect(page.getByRole('heading', { name: 'Настройки', exact: true })).toBeVisible();
  await expect(settingsTab(page, 'Платформа')).toHaveAttribute('aria-selected', 'true');
  const headings = (await page.locator('.settings-grid h2').allTextContents()).map((text) =>
    text.trim(),
  );
  expect(headings).toEqual([
    'Настройки по умолчанию',
    'Поиск тегов и обложек',
    'Квантовое перемешивание',
    'Домены и доступность',
    'Ресурсы сервера',
    'Системный резерв диска',
    'Резервные копии',
    'Общие службы',
  ]);

  const defaults = panel(page, 'Настройки по умолчанию');
  const bitrate = defaults.getByLabel('Битрейт по умолчанию');
  await expect(bitrate).toHaveValue('128');
  await bitrate.selectOption('160');
  const timezone = defaults.getByLabel('Часовой пояс расписания по умолчанию', { exact: true });
  await timezone.click();
  await page
    .getByRole('searchbox', { name: 'Поиск: Часовой пояс расписания по умолчанию' })
    .fill('Europe/Moscow');
  await page
    .getByRole('listbox')
    .getByRole('option', { name: 'Europe/Moscow', exact: true })
    .click();
  await expect(page.getByRole('listbox')).toBeHidden();
  await defaults.getByLabel('Переход по умолчанию').selectOption('immediate');
  const impact = defaults.locator('.defaults-impact');
  await expect(impact).toContainText('Будет затронуто станций: 1');
  await expect(impact).toContainText('битрейт: 1');
  await expect(impact).toContainText('пояс: 1');
  await expect(impact).toContainText('переход: 1');
  await expect(impact).toContainText('Потребуется перезапуск движка');
  await expect(impact).toContainText('общий Icecast и остальные станции не перезапускаются');
  await defaults.getByRole('button', { name: 'Сохранить', exact: true }).click();
  await expect(page.getByText('Настройки по умолчанию сохранены').first()).toBeVisible();
  const defaultsResp = await request.get(`${BASE}/api/platform/defaults`, { headers: COOKIE });
  const defaultsBody = (await defaultsResp.json()) as {
    bitrate: number;
    schedule_timezone: string;
    default_transition: string;
  };
  expect(defaultsBody.bitrate).toBe(160);
  expect(defaultsBody.schedule_timezone).toBe('Europe/Moscow');
  expect(defaultsBody.default_transition).toBe('immediate');
  const inherited = await stationConfig(page);
  expect(inherited.overrides).toEqual({ bitrate: null, timezone: null, transition: null });
  expect(inherited.effective).toMatchObject({
    bitrate: 160,
    timezone: 'Europe/Moscow',
    transition: 'immediate',
  });
  const stationState = (await (
    await page.request.get(`${BASE}${STATION_API}/station/state`, { headers: COOKIE })
  ).json()) as { mode: string; selected_playlist_id: string };
  expect(stationState.mode).toBe('playlist');
  expect(stationState.selected_playlist_id).toBe('p1');

  // Глобальный ключ ANU управляется только здесь и не раскрывается.
  const anu = panel(page, 'Квантовое перемешивание');
  await expect(anu.locator('.quantum-status')).toHaveText('Не подключён');
  const anuKey = anu.getByLabel('API-ключ', { exact: true });
  await anuKey.fill('platform-global-key');
  const saveKey = anu.getByRole('button', { name: 'Сохранить ключ', exact: true });
  await saveKey.evaluate((element) => {
    const button = element as HTMLButtonElement;
    button.click();
    button.click();
  });
  await expect(anu.locator('.quantum-status')).toHaveText('Проверяем…');
  await expect(anu.locator('.quantum-status')).toHaveText('Подключён');
  await expect(anu.locator('.quantum-key--masked')).toBeVisible();
  await expect(anu.locator('.quantum-foot__source')).toHaveText('Последний источник: LfDR');
  const log = await request.get(`${BASE}/api/mock/randomness-log`);
  const requests = ((await log.json()) as { requests: Array<{ method: string; path: string }> })
    .requests;
  expect(requests.filter((entry) => entry.method === 'POST')).toHaveLength(1);
  expect(requests.filter((entry) => entry.method === 'PUT')).toHaveLength(1);
  expect(await page.locator('body').innerText()).not.toContain('platform-global-key');
  await anu.getByRole('button', { name: 'Отключить', exact: true }).click();
  const disableDialog = page.getByRole('dialog', { name: 'Отключить общий ключ ANU?' });
  await disableDialog.getByRole('button', { name: 'Отключить', exact: true }).click();
  await expect(disableDialog).toBeHidden();
  await expect(anu.locator('.quantum-status')).toHaveText('Не подключён');
  await expect(anu.getByLabel('API-ключ', { exact: true })).toBeVisible();

  const resources = panel(page, 'Ресурсы сервера');
  await expect(resources).toContainText('CPU');
  await expect(resources).toContainText('12,5%');
  await expect(resources).toContainText('Ядер: 2');
  await expect(resources).toContainText('RAM');
  await expect(resources).toContainText('Диск');
  await expect(resources).toContainText('38,2 ГБ');
  await expect(resources).toContainText('90,3 ГБ');
  await expect(resources).toContainText('Музыка: 70,6 МБ');
  await expect(resources).toContainText('Временные файлы: 1,14 МБ');
  await expect(resources).toContainText('Станций: 1');

  const services = panel(page, 'Общие службы');
  await expect(services).toContainText('Icecast');
  await expect(services).toContainText('Gateway');
  await expect(services).toContainText('Мониторинг DNS');
  await expect(services.locator('.service-row')).toHaveCount(3);
});

test('engine failure shows admin diagnostics with error ids and never fake live state', async ({
  page,
  request,
}) => {
  const params = new URLSearchParams({
    status: 'error',
    reason: 'engine_sync_failed',
    last_error: 'Не удалось запустить движок. Проверьте службу и журнал.',
    last_error_id: 'err_sync_1234',
    last_error_correlation_id: 'req_corr_5678',
    service_state: 'starting',
    bump: '1',
  });
  await request.get(`${BASE}/api/mock/station?${params.toString()}`);

  await page.goto('/admin');
  const pill = page.locator('.page-header__status .status-pill');
  await expect(pill).not.toHaveClass(/is-live/);
  await expect(pill).not.toContainText('В эфире');
  await expect(page.locator('.np-hero .eyebrow')).toHaveText('Ошибка эфира');
  await expect(page.locator('.np-hero__title')).toHaveText('Очередь не передана движку');
  const heroError = page.locator('.np-hero__error');
  await expect(heroError).toContainText(
    'Ошибка: Не удалось запустить движок. Проверьте службу и журнал.',
  );
  await expect(heroError).toContainText('ID ошибки: err_sync_1234 / req_corr_5678');
  await expect(page.locator('.np-hero')).not.toContainText('Трек в эфире');
  await expect(page.locator('.pb-air__text')).not.toHaveText('В эфире');

  await page.goto('/admin/stations/vanilla-dream/settings');
  const services = panel(page, 'Службы станции');
  const liquidsoap = services.locator('.service-row').filter({ hasText: 'Liquidsoap' });
  await expect(liquidsoap.locator('.service-row__state')).toContainText('Ошибка', {
    timeout: 10_000,
  });
  await expect(liquidsoap).not.toContainText('Запускается');
  await expect(liquidsoap).not.toContainText('Запуск ещё не зафиксирован');
  await expect(liquidsoap.locator('.service-row__error')).toContainText(
    'Ошибка: Не удалось запустить движок. Проверьте службу и журнал.',
  );
  await expect(liquidsoap.locator('.service-row__error')).toContainText(
    'ID ошибки: err_sync_1234 / req_corr_5678',
  );
});

test('engine control failure keeps error_id and correlation_id in the single inline error', async ({ page, request }) => {
  await request.get(`${BASE}/api/mock/station?desired=stopped`);
  await page.route('**/api/admin/stations/vanilla-dream/station/start', (route) =>
    route.fulfill({
      status: 502,
      contentType: 'application/json',
      body: JSON.stringify({
        detail: {
          code: 'engine_start_failed',
          message: 'Не удалось запустить движок. Проверьте службу и журнал.',
          error_id: 'err_start_1',
          correlation_id: 'req_start_2',
        },
      }),
    }),
  );
  await page.goto('/admin');
  const start = page.locator('[data-testid="broadcast-main-action"]');
  await expect(start).toBeEnabled();
  await start.click();
  const inline = page.locator('.broadcast-action__error');
  await expect(inline).toContainText('Не удалось запустить движок');
  await expect(inline).toContainText('err_start_1 / req_start_2');
  await expect(page.locator('.np-hero__error')).toHaveCount(0);
  await expect(page.locator('.toast--error')).toHaveCount(0);
});

test('backups are off by default, manual copy shows estimates and completes lifecycle', async ({
  page,
  request,
}) => {
  const policyBefore = (await (
    await request.get(`${BASE}/api/platform/backups/policy`, { headers: COOKIE })
  ).json()) as { auto_backups: boolean };
  expect(policyBefore.auto_backups).toBe(false);
  const listBefore = (await (
    await request.get(`${BASE}/api/platform/backups`, { headers: COOKIE })
  ).json()) as { backups: unknown[] };
  expect(listBefore.backups).toHaveLength(0);

  await page.goto('/admin/platform');
  const card = panel(page, 'Резервные копии');
  await expect(card.locator('.backups-card__state')).toHaveText('Отключены');
  const autoSwitch = card.getByRole('checkbox', { name: 'Автоматические копии' });
  await expect(autoSwitch).not.toBeChecked();
  await expect(card.locator('.disk-meter')).toContainText(/Свободно .* ГБ из .* ГБ/);
  await expect(card.locator('.backups-policy__collapsed')).toContainText('Расписание и хранение');
  await expect(card).toContainText('Копий пока нет');

  await card.getByRole('button', { name: 'Создать копию' }).click();
  const dialog = page.getByRole('dialog', { name: 'Создать резервную копию' });
  await expect(dialog).toBeVisible();
  await expect(dialog.getByLabel('Станция')).toHaveValue('st_vanilladream');
  await expect(dialog).toContainText('Размер копии');
  await expect(dialog).toContainText('Потребуется временно');
  await expect(dialog).toContainText('Останется свободно');
  await expect(dialog.locator('.backup-estimate')).toContainText(/~[\d,]+ КБ/);
  await dialog.getByLabel('Тип копии').selectOption('full');
  await expect(dialog.locator('.backup-estimate')).toContainText(/~[\d,]+ МБ/);
  await dialog.getByLabel('Тип копии').selectOption('settings_data');
  await expect(dialog.locator('.backup-estimate')).toContainText(/~[\d,]+ КБ/);
  await dialog.getByRole('button', { name: 'Создать', exact: true }).click();
  await expect(dialog).toBeHidden();
  await expect(page.getByText('Резервная копия создаётся').first()).toBeVisible();
  const row = card.locator('.backup-row');
  await expect(row).toContainText('Vanilla Dream Radio');
  await expect(row.locator('.backup-row__status')).toHaveText(/Создаётся|Готова/, { timeout: 5000 });
  await expect(row.locator('.backup-row__status')).toHaveText('Готова', { timeout: 10_000 });
  const download = row.getByRole('link', { name: 'Скачать' });
  await expect(download).toHaveAttribute('href', '/api/platform/backups/bk_1/download');
  await expect(card.locator('.disk-meter__legend')).toContainText('Резервные копии:');

  await row.getByRole('button', { name: 'Восстановить' }).click();
  const restore = page.getByRole('dialog', { name: 'Восстановить станцию из копии?' });
  await expect(restore).toContainText('Vanilla Dream Radio');
  await expect(restore).toContainText('Другие станции не затрагиваются');
  await expect(restore).toContainText('Копия без аудио не восстанавливает утраченные музыкальные файлы');
  await restore.getByRole('button', { name: 'Отмена' }).click();
  await expect(restore).toBeHidden();

  await row.getByRole('button', { name: 'Удалить копию Vanilla Dream Radio' }).click();
  const remove = page.getByRole('dialog', { name: 'Удалить резервную копию?' });
  await remove.getByRole('button', { name: 'Удалить', exact: true }).click();
  await expect(remove).toBeHidden();
  await expect(card).toContainText('Копий пока нет');
  await expect(card.locator('.backup-row')).toHaveCount(0);
});

test('backup policy requires a station, shows future estimates, saves and turns off preserving archives', async ({
  page,
  request,
}) => {
  await page.goto('/admin/platform');
  const card = panel(page, 'Резервные копии');
  const autoSwitch = card.getByRole('checkbox', { name: 'Автоматические копии' });
  await autoSwitch.check();
  await expect(card.locator('.backups-policy__form')).toBeVisible();
  const save = card.getByRole('button', { name: 'Сохранить', exact: true });
  await save.click();
  await expect(card.getByRole('alert')).toContainText('Выберите хотя бы одну станцию');
  await card.getByRole('checkbox', { name: 'Vanilla Dream Radio' }).check();
  const estimate = card.locator('.backups-policy__estimate');
  await expect(estimate).toContainText(/Размер будущей копии: ~/, { timeout: 5000 });
  await expect(estimate).toContainText(/Потребуется временно: ~/);
  await expect(estimate).toContainText(/Останется свободно: ~/);
  await save.click();
  await expect(page.getByText('Политика резервных копий сохранена').first()).toBeVisible();
  await expect(card.locator('.backups-card__state')).toContainText('Следующая копия:');
  const policy = (await (
    await request.get(`${BASE}/api/platform/backups/policy`, { headers: COOKIE })
  ).json()) as { auto_backups: boolean; station_ids: string[]; retention: number };
  expect(policy.auto_backups).toBe(true);
  expect(policy.station_ids).toEqual(['st_vanilladream']);
  expect(policy.retention).toBe(1);

  await autoSwitch.uncheck();
  await expect(card.getByRole('button', { name: 'Сохранить', exact: true })).toBeVisible();
  await card.getByRole('button', { name: 'Сохранить', exact: true }).click();
  await expect(card.locator('.backups-card__state')).toHaveText('Отключены');
  const offPolicy = (await (
    await request.get(`${BASE}/api/platform/backups/policy`, { headers: COOKIE })
  ).json()) as { auto_backups: boolean };
  expect(offPolicy.auto_backups).toBe(false);
});

test('public, admin, platform and global pages fit 390/1366/1920 without overflow or console errors', async ({
  page,
}) => {
  const errors: string[] = [];
  page.on('pageerror', (error) => errors.push(error.message));
  page.on('console', (message) => {
    if (message.type() === 'error') errors.push(message.text());
  });
  const pages: Array<{ path: string; ready: () => Promise<void> }> = [
    { path: '/', ready: async () => expect(page.locator('.public-hero__title')).toBeVisible() },
    {
      path: '/admin/stations/vanilla-dream',
      ready: async () => expect(page.locator('.np-hero__title')).toBeVisible(),
    },
    {
      path: '/admin/stations/vanilla-dream/settings',
      ready: async () => expect(page.locator('.settings-panel--about')).toBeVisible(),
    },
    {
      path: '/admin/all-stations',
      ready: async () => expect(page.getByRole('heading', { name: 'Все станции' })).toBeVisible(),
    },
    {
      path: '/admin/settings/admins',
      ready: async () => expect(settingsTab(page, 'Администраторы')).toHaveAttribute('aria-selected', 'true'),
    },
    {
      path: '/admin/settings/platform',
      ready: async () => expect(settingsTab(page, 'Платформа')).toHaveAttribute('aria-selected', 'true'),
    },
  ];
  for (const viewport of [
    { width: 390, height: 844 },
    { width: 1366, height: 768 },
    { width: 1920, height: 1080 },
  ]) {
    await page.setViewportSize(viewport);
    for (const entry of pages) {
      await page.goto(entry.path);
      await entry.ready();
      const overflow = await page.evaluate(
        () => document.documentElement.scrollWidth - window.innerWidth,
      );
      expect(overflow, `${entry.path} at ${viewport.width}`).toBeLessThanOrEqual(1);
      await page.screenshot({
        path: `${SHOT_DIR}/responsive-${viewport.width}-${entry.path.replace(/[^a-z0-9]+/gi, '-') || 'root'}.png`,
        fullPage: false,
      });
    }
  }
  expect(errors).toEqual([]);
});
