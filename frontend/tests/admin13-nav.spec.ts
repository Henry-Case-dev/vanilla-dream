import { expect, test } from '@playwright/test';
import type { APIRequestContext, Locator, Page } from '@playwright/test';

const BASE = process.env.VD_TEST_BASE || 'http://127.0.0.1:4199';

test.describe.configure({ mode: 'serial' });

test.beforeEach(async ({ context, request }) => {
  await request.get(`${BASE}/api/mock/reset`);
  await context.clearCookies();
  await context.addCookies([{ name: 'mock_session', value: '1', url: BASE }]);
});

async function addStations(request: APIRequestContext, count: number): Promise<void> {
  for (let index = 1; index <= count; index += 1) {
    const slug = `station-${String(index).padStart(2, '0')}`;
    const response = await request.get(
      `${BASE}/api/mock/station-extra?slug=${slug}&name=${encodeURIComponent(`Станция ${index}`)}&desired=playing`,
    );
    expect(response.ok()).toBe(true);
  }
}

async function addLongStation(request: APIRequestContext): Promise<{ name: string; slug: string }> {
  const name =
    'Очень длинное название радиостанции которое не должно ломать макет переключателя на узком экране';
  const slug = 'long-station-name';
  const response = await request.get(
    `${BASE}/api/mock/station-extra?slug=${slug}&name=${encodeURIComponent(name)}&desired=stopped`,
  );
  expect(response.ok()).toBe(true);
  return { name, slug };
}

function settingsTablist(page: Page): Locator {
  return page.getByRole('tablist', { name: 'Настройки' });
}

function settingsTab(page: Page, name: string): Locator {
  return settingsTablist(page).getByRole('tab', { name, exact: true });
}

function panel(page: Page, title: string): Locator {
  return page.locator('.settings-panel').filter({
    has: page.getByRole('heading', { name: title }),
  });
}

function audioFrame(): Buffer {
  const frame = Buffer.alloc(417);
  frame.set([0xff, 0xfb, 0x90, 0x00]);
  return Buffer.concat(Array(950).fill(frame));
}

async function publishAudio(page: Page): Promise<{ streams: string[] }> {
  const streams: string[] = [];
  await page.route('**/radio.mp3*', async (route) => {
    streams.push(new URL(route.request().url()).pathname);
    await route.fulfill({ contentType: 'audio/mpeg', body: audioFrame() });
  });
  return { streams };
}

async function openSelector(page: Page, currentName: string): Promise<Locator> {
  await page.getByRole('button', { name: `Текущая станция: ${currentName}` }).click();
  const menu = page.getByRole('dialog', { name: 'Выбор радиостанции' });
  await expect(menu).toBeVisible();
  return menu;
}

test('sidebar keeps only primary sections, playlists and account on desktop and mobile', async ({
  page,
}) => {
  await page.setViewportSize({ width: 1366, height: 768 });
  await page.goto('/admin/stations/vanilla-dream');
  await expect(page.getByRole('heading', { name: 'Vanilla Dream Radio' })).toBeVisible();

  const sidebar = page.locator('.sidebar');
  const desktopNav = sidebar.locator('.nav--desktop .nav__item');
  await expect(desktopNav).toHaveCount(5);
  await expect(desktopNav).toHaveText(['Обзор', 'Медиатека', 'Плейлисты', 'Расписание', 'Настройки']);
  await expect(sidebar).not.toContainText('Управление');
  await expect(sidebar.locator('.sidebar__management')).toHaveCount(0);
  await expect(sidebar.getByRole('link', { name: 'Все станции' })).toHaveCount(0);
  await expect(sidebar.getByRole('link', { name: 'Администраторы' })).toHaveCount(0);
  await expect(sidebar.getByRole('link', { name: 'Платформа' })).toHaveCount(0);
  await expect(page.locator('.sidebar__section')).toContainText('Плейлисты');
  await expect(page.locator('.sidebar__playlists .sidebar__playlist')).not.toHaveCount(0);
  await expect(page.locator('.sidebar__account-name')).toHaveText('owner');
  await expect(page.locator('.sidebar__account-role')).toHaveText('Владелец');
  await expect(page.locator('.sidebar__footer-link')).toHaveCount(0);
  await expect(page.locator('.sidebar__footer-links')).toHaveCount(0);
  await expect(sidebar.getByRole('link', { name: 'Публичный плеер' })).toHaveCount(0);
  await expect(page.getByRole('link', { name: 'Все станции' })).toHaveCount(0);
  await expect(page.getByRole('link', { name: 'Администраторы' })).toHaveCount(0);
  await expect(page.getByRole('link', { name: 'Платформа' })).toHaveCount(0);

  await page.setViewportSize({ width: 390, height: 844 });
  await page.reload();
  await expect(page.locator('.mobile-bar .station-selector__trigger')).toBeVisible();
  await expect(page.locator('.nav--desktop')).toBeHidden();
  const mobileNav = page.locator('.nav--mobile .nav__item');
  await expect(mobileNav).toHaveCount(5);
  await expect(mobileNav).toHaveText(['Обзор', 'Медиатека', 'Плейлисты', 'Расписание', 'Настройки']);
  await expect(page.locator('.nav--mobile')).not.toContainText('Управление');
  await expect(page.locator('.nav--mobile')).not.toContainText('Все станции');
  await expect(page.locator('.nav--mobile')).not.toContainText('Администраторы');
  await expect(page.locator('.nav--mobile')).not.toContainText('Платформа');
  expect(
    await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth),
  ).toBeLessThanOrEqual(1);
});

test('owner switches settings tabs with URL state, history, refresh, legacy redirects and reserve card', async ({
  page,
}) => {
  const errors: string[] = [];
  page.on('pageerror', (error) => errors.push(error.message));
  page.on('console', (message) => {
    if (message.type() === 'error') errors.push(message.text());
  });

  await page.goto('/admin/stations/vanilla-dream/settings');
  await expect(page.getByRole('heading', { name: 'Настройки', exact: true })).toBeVisible();
  await expect(settingsTablist(page).getByRole('tab')).toHaveText([
    'Станция',
    'Администраторы',
    'Платформа',
  ]);
  await expect(settingsTab(page, 'Станция')).toHaveAttribute('aria-selected', 'true');
  await expect(panel(page, 'О станции')).toBeVisible();
  await expect(page.getByRole('button', { name: 'Текущая станция: Vanilla Dream Radio' })).toBeVisible();

  await settingsTab(page, 'Платформа').click();
  await expect(page).toHaveURL(/\/admin\/settings\/platform$/);
  await expect(settingsTab(page, 'Платформа')).toHaveAttribute('aria-selected', 'true');
  await expect(page.getByRole('heading', { name: 'Настройки', exact: true })).toBeVisible();
  await expect(panel(page, 'Системный резерв диска')).toBeVisible();
  await expect(panel(page, 'Настройки по умолчанию')).toBeVisible();
  await expect(panel(page, 'Резервные копии')).toBeVisible();
  await expect(panel(page, 'О станции')).toHaveCount(0);
  await expect(page.getByRole('button', { name: 'Текущая станция: Vanilla Dream Radio' })).toBeVisible();
  expect(await page.evaluate(() => sessionStorage.getItem('vd.admin.station'))).toBe('vanilla-dream');

  // Обновление страницы сохраняет вкладку и выбранную станцию.
  await page.reload();
  await expect(page).toHaveURL(/\/admin\/settings\/platform$/);
  await expect(settingsTab(page, 'Платформа')).toHaveAttribute('aria-selected', 'true');
  await expect(panel(page, 'Системный резерв диска')).toBeVisible();
  await expect(page.getByRole('button', { name: 'Текущая станция: Vanilla Dream Radio' })).toBeVisible();

  await settingsTab(page, 'Администраторы').click();
  await expect(page).toHaveURL(/\/admin\/settings\/admins$/);
  await expect(settingsTab(page, 'Администраторы')).toHaveAttribute('aria-selected', 'true');
  await expect(page.locator('.admin-row').filter({ hasText: 'owner' })).toBeVisible();
  const innerTabs = page.getByRole('tablist', { name: 'Администраторы и приглашения' });
  await expect(innerTabs.getByRole('tab')).toHaveText(['Администраторы', 'Приглашения']);
  await innerTabs.getByRole('tab', { name: /^Приглашения/ }).click();
  await expect(innerTabs.getByRole('tab', { name: /^Приглашения/ })).toHaveAttribute('aria-selected', 'true');
  await expect(page.getByText('Приглашений нет')).toBeVisible();
  await innerTabs.getByRole('tab', { name: 'Администраторы' }).click();
  await expect(page.locator('.admin-row').filter({ hasText: 'owner' })).toBeVisible();

  // Назад/вперёд между вкладками и станцией.
  await page.goBack();
  await expect(page).toHaveURL(/\/admin\/settings\/platform$/);
  await expect(settingsTab(page, 'Платформа')).toHaveAttribute('aria-selected', 'true');
  await page.goBack();
  await expect(page).toHaveURL(/\/admin\/stations\/vanilla-dream\/settings$/);
  await expect(settingsTab(page, 'Станция')).toHaveAttribute('aria-selected', 'true');
  await page.goForward();
  await expect(page).toHaveURL(/\/admin\/settings\/platform$/);
  await expect(settingsTab(page, 'Платформа')).toHaveAttribute('aria-selected', 'true');

  // Прямые ссылки на канонические глобальные вкладки.
  await page.goto('/admin/settings/admins');
  await expect(settingsTab(page, 'Администраторы')).toHaveAttribute('aria-selected', 'true');
  await page.goto('/admin/settings/platform');
  await expect(settingsTab(page, 'Платформа')).toHaveAttribute('aria-selected', 'true');
  await page.goto('/admin/settings/station');
  await expect(page).toHaveURL(/\/admin\/stations\/vanilla-dream\/settings$/);

  // Старые пути поддерживаются через каноническую вкладку.
  await page.goto('/admin/admins');
  await expect(page).toHaveURL(/\/admin\/settings\/admins$/);
  await expect(settingsTab(page, 'Администраторы')).toHaveAttribute('aria-selected', 'true');
  await page.goto('/admin/platform');
  await expect(page).toHaveURL(/\/admin\/settings\/platform$/);
  await expect(settingsTab(page, 'Платформа')).toHaveAttribute('aria-selected', 'true');
  await page.goto('/admin/platform/backups');
  await expect(page).toHaveURL(/\/admin\/settings\/platform$/);
  await expect(settingsTab(page, 'Платформа')).toHaveAttribute('aria-selected', 'true');

  // Корневой вход с активной станцией открывает вкладку выбранной станции.
  await page.goto('/admin/settings');
  await expect(page).toHaveURL(/\/admin\/stations\/vanilla-dream\/settings$/);
  await expect(settingsTab(page, 'Станция')).toHaveAttribute('aria-selected', 'true');

  // Выбранная станция сохраняется и при переходе на глобальные вкладки.
  await page.goto('/admin/settings');
  await expect(page).toHaveURL(/\/admin\/stations\/vanilla-dream\/settings$/);
  await expect(page.getByRole('heading', { name: 'Настройки', exact: true })).toBeVisible();
  expect(errors).toEqual([]);
});

test('ordinary admin gets only Station tab, no owner content or owner API, and empty station state without global tabs', async ({
  page,
  request,
}) => {
  await request.get(
    `${BASE}/api/mock/set-user?username=invited&role=admin&can_create=0&stations=vanilla-dream`,
  );
  const ownerApiCalls: string[] = [];
  page.on('request', (req) => {
    const path = new URL(req.url()).pathname;
    if (path.startsWith('/api/platform/')) ownerApiCalls.push(path);
  });

  await page.goto('/admin/stations/vanilla-dream/settings');
  await expect(page.getByRole('heading', { name: 'Настройки', exact: true })).toBeVisible();
  // Обычному администратору не рисуем лишний tab-strip с одной вкладкой.
  await expect(settingsTablist(page)).toHaveCount(0);
  await expect(page).toHaveURL(/\/admin\/stations\/vanilla-dream\/settings$/);
  await expect(panel(page, 'О станции')).toBeVisible();
  await expect(page.getByRole('heading', { name: 'Опасные действия' })).toHaveCount(0);
  await expect(page.getByRole('heading', { name: 'Системный резерв диска' })).toHaveCount(0);

  await page.goto('/admin/settings/admins');
  await expect(page.getByText('Раздел доступен только владельцу платформы.')).toBeVisible();
  await expect(page.getByText('Учётные записи')).toHaveCount(0);
  await expect(page.getByRole('button', { name: 'Пригласить' })).toHaveCount(0);
  await expect(page.locator('.admin-row')).toHaveCount(0);
  await expect(settingsTablist(page)).toHaveCount(0);

  await page.goto('/admin/settings/platform');
  await expect(page.getByText('Раздел доступен только владельцу платформы.')).toBeVisible();
  await expect(page.getByRole('heading', { name: 'Системный резерв диска' })).toHaveCount(0);
  await expect(page.getByRole('heading', { name: 'Настройки по умолчанию' })).toHaveCount(0);

  await page.goto('/admin/platform');
  await expect(page).toHaveURL(/\/admin\/settings\/platform$/);
  await expect(page.getByText('Раздел доступен только владельцу платформы.')).toBeVisible();
  await expect(page.getByRole('heading', { name: 'Системный резерв диска' })).toHaveCount(0);
  expect(ownerApiCalls).toEqual([]);

  // Серверный ACL не обходится прямыми запросами.
  const platformDenied = await request.get(`${BASE}/api/platform/admins`, {
    headers: { cookie: 'mock_session=1' },
  });
  expect(platformDenied.status()).toBe(403);
  const diskDenied = await request.put(`${BASE}/api/platform/disk/reserve`, {
    headers: { cookie: 'mock_session=1' },
    data: { reserve_bytes: 1 },
  });
  expect(diskDenied.status()).toBe(403);

  // Корневой вход обычного администратора с доступной станцией ведёт на станционную вкладку.
  await page.goto('/admin/settings');
  await expect(page).toHaveURL(/\/admin\/stations\/vanilla-dream\/settings$/);
  await expect(settingsTablist(page)).toHaveCount(0);
  await expect(panel(page, 'О станции')).toBeVisible();

  // Обычный администратор без станций не получает глобальные вкладки.
  await request.get(`${BASE}/api/mock/set-user?username=noadmin&role=admin&stations=`);
  await page.goto('/admin/settings');
  await expect(page).toHaveURL(/\/admin\/settings\/station$/);
  await expect(settingsTablist(page)).toHaveCount(0);
  await expect(page.getByText('Нет доступных радиостанций')).toBeVisible();
  await expect(page.getByText('Владелец может предоставить доступ к радиостанциям.')).toBeVisible();
  await expect(page.getByRole('button', { name: 'Создать радио' })).toHaveCount(0);

  await page.goto('/admin/settings/admins');
  await expect(page.getByText('Раздел доступен только владельцу платформы.')).toBeVisible();
  await page.goto('/admin/settings/platform');
  await expect(page.getByText('Раздел доступен только владельцу платформы.')).toBeVisible();
});

test('owner without stations can open all settings tabs, legacy links and the empty Station state', async ({
  page,
  request,
}) => {
  const errors: string[] = [];
  page.on('pageerror', (error) => errors.push(error.message));
  page.on('console', (message) => {
    if (message.type() === 'error') errors.push(message.text());
  });
  await request.get(`${BASE}/api/mock/empty-stations`);

  await page.goto('/admin/settings');
  await expect(page).toHaveURL(/\/admin\/settings\/platform$/);
  await expect(page.getByRole('heading', { name: 'Настройки', exact: true })).toBeVisible();
  await expect(settingsTablist(page).getByRole('tab')).toHaveText([
    'Станция',
    'Администраторы',
    'Платформа',
  ]);
  await expect(settingsTab(page, 'Платформа')).toHaveAttribute('aria-selected', 'true');
  await expect(panel(page, 'Системный резерв диска')).toBeVisible();
  await expect(panel(page, 'Настройки по умолчанию')).toBeVisible();
  await expect(page.getByRole('button', { name: 'Выберите радио' })).toBeVisible();

  await page.goto('/admin/settings/admins');
  await expect(settingsTab(page, 'Администраторы')).toHaveAttribute('aria-selected', 'true');
  await expect(page.locator('.admin-row').filter({ hasText: 'owner' })).toContainText('Станции не назначены');

  await page.goto('/admin/settings/station');
  await expect(page).toHaveURL(/\/admin\/settings\/station$/);
  await expect(settingsTab(page, 'Станция')).toHaveAttribute('aria-selected', 'true');
  await expect(settingsTablist(page).getByRole('tab')).toHaveCount(3);
  await expect(page.getByText('Нет доступных радиостанций')).toBeVisible();
  const createButton = page.getByRole('button', { name: 'Создать радио' });
  await expect(createButton).toBeVisible();
  await createButton.click();
  await expect(page.getByRole('dialog', { name: 'Создать радио' })).toBeVisible();
  await page.getByRole('dialog', { name: 'Создать радио' }).getByRole('button', { name: 'Отмена' }).click();
  await expect(page.getByRole('dialog', { name: 'Создать радио' })).toBeHidden();

  // Боковое меню «Настройки» активно и ведёт в доступные глобальные вкладки.
  const sidebarSettings = page.locator('.sidebar .nav--desktop').getByRole('link', { name: 'Настройки' });
  await expect(sidebarSettings).toBeVisible();
  await expect(sidebarSettings).toHaveAttribute('href', '/admin/settings');
  await sidebarSettings.click();
  await expect(page).toHaveURL(/\/admin\/settings\/platform$/);
  await expect(settingsTab(page, 'Платформа')).toHaveAttribute('aria-selected', 'true');

  await page.goto('/admin/admins');
  await expect(page).toHaveURL(/\/admin\/settings\/admins$/);
  await expect(page.locator('.admin-row').filter({ hasText: 'owner' })).toBeVisible();
  await page.goto('/admin/platform');
  await expect(page).toHaveURL(/\/admin\/settings\/platform$/);
  await expect(panel(page, 'Системный резерв диска')).toBeVisible();
  await page.goto('/admin/settings');
  await expect(page).toHaveURL(/\/admin\/settings\/platform$/);
  expect(errors).toEqual([]);
});


test('unsaved changes guard covers station settings and owner platform drafts across tabs and navigation', async ({
  page,
}) => {
  await page.goto('/admin/stations/vanilla-dream/settings');
  const nameField = page.getByLabel('Название станции');
  await expect(nameField).toBeVisible();
  await nameField.fill('Черновик перед вкладкой');
  await expect(panel(page, 'О станции').locator('.save-state')).toHaveText('Есть изменения');

  await settingsTab(page, 'Платформа').click();
  const guard = page.getByRole('dialog', { name: 'Есть несохранённые изменения' });
  await expect(guard).toBeVisible();
  await expect(page).toHaveURL(/\/admin\/stations\/vanilla-dream\/settings$/);
  await guard.getByRole('button', { name: 'Остаться' }).click();
  await expect(guard).toBeHidden();
  await expect(nameField).toHaveValue('Черновик перед вкладкой');

  await page.locator('.sidebar .nav--desktop').getByRole('link', { name: 'Обзор' }).click();
  await expect(guard).toBeVisible();
  await expect(page).toHaveURL(/\/admin\/stations\/vanilla-dream\/settings$/);
  await guard.getByRole('button', { name: 'Остаться' }).click();
  await expect(nameField).toHaveValue('Черновик перед вкладкой');

  await settingsTab(page, 'Платформа').click();
  await expect(guard).toBeVisible();
  await guard.getByRole('button', { name: 'Не сохранять и перейти' }).click();
  await expect(page).toHaveURL(/\/admin\/settings\/platform$/);
  await expect(panel(page, 'Системный резерв диска')).toBeVisible();

  // Черновик владельца на платформе тоже защищён.
  const reserve = panel(page, 'Системный резерв диска').getByLabel('Резерв, ГБ');
  await expect(reserve).toHaveValue('3');
  await reserve.fill('4');
  await expect(panel(page, 'Системный резерв диска').getByText('Есть изменения')).toBeVisible();
  await settingsTab(page, 'Администраторы').click();
  await expect(guard).toBeVisible();
  await expect(page).toHaveURL(/\/admin\/settings\/platform$/);
  await guard.getByRole('button', { name: 'Остаться' }).click();
  await expect(reserve).toHaveValue('4');
  await settingsTab(page, 'Администраторы').click();
  await expect(guard).toBeVisible();
  await guard.getByRole('button', { name: 'Не сохранять и перейти' }).click();
  await expect(page).toHaveURL(/\/admin\/settings\/admins$/);
  await expect(settingsTab(page, 'Администраторы')).toHaveAttribute('aria-selected', 'true');

  // Несохранённая станция не изменилась на сервере.
  await page.goto('/admin/stations/vanilla-dream/settings');
  await expect(page.getByLabel('Название станции')).toHaveValue('Vanilla Dream Radio');
});

test('selected station and local audio survive switching between Station, Platform and Admins tabs', async ({
  page,
  request,
}) => {
  const longName = 'Второе радио';
  const extra = await request.get(
    `${BASE}/api/mock/station-extra?slug=second-radio&name=${encodeURIComponent(longName)}&desired=playing`,
  );
  expect(extra.ok()).toBe(true);
  const { streams } = await publishAudio(page);

  await page.goto('/admin/stations/vanilla-dream/settings');
  await expect(page.getByRole('heading', { name: 'Настройки', exact: true })).toBeVisible();
  const menu = await openSelector(page, 'Vanilla Dream Radio');
  await menu.getByRole('option', { name: /Второе радио/ }).click();
  await expect(page).toHaveURL(/\/admin\/stations\/second-radio\/settings$/);
  await expect(page.getByLabel('Название станции')).toHaveValue('Второе радио');
  await expect(page.getByRole('button', { name: 'Текущая станция: Второе радио' })).toBeVisible();
  expect(await page.evaluate(() => sessionStorage.getItem('vd.admin.station'))).toBe('second-radio');

  const local = page.locator('.pb-local .icon-btn').first();
  await expect(local).toHaveAttribute('title', 'Слушать эфир');
  await expect(local).toHaveAttribute('aria-label', 'Слушать эфир');
  await local.click();
  await expect(local).toHaveClass(/is-active/, { timeout: 15_000 });
  await expect(page.locator('.pb-local__status')).toHaveText('');
  await expect(page.locator('.player-bar')).not.toContainText('Локально');
  await expect(page.locator('audio')).toHaveCount(1);
  await expect
    .poll(async () =>
      page.locator('audio').evaluate((element: HTMLAudioElement) => element.currentSrc || element.src),
    )
    .toContain('/second-radio/radio.mp3');
  const streamsBefore = streams.length;

  for (const [tab, url, marker] of [
    ['Платформа', /\/admin\/settings\/platform$/, 'Системный резерв диска'],
    ['Администраторы', /\/admin\/settings\/admins$/, 'Учётные записи'],
    ['Станция', /\/admin\/stations\/second-radio\/settings$/, 'О станции'],
  ] as const) {
    await settingsTab(page, tab).click();
    await expect(page).toHaveURL(url);
    await expect(settingsTab(page, tab)).toHaveAttribute('aria-selected', 'true');
    await expect(page.getByText(marker).first()).toBeVisible();
    await expect(page.getByRole('button', { name: 'Текущая станция: Второе радио' })).toBeVisible();
    await expect(page.locator('.player-bar')).toBeVisible();
    await expect(page.locator('.pb-local__status')).toHaveText('');
    await expect(page.locator('.player-bar')).not.toContainText('Локально');
    await expect(page.locator('.pb-local .icon-btn').first()).toHaveClass(/is-active/);
    await expect(page.locator('audio')).toHaveCount(1);
    await expect
      .poll(async () =>
        page.locator('audio').evaluate((element: HTMLAudioElement) => element.currentSrc || element.src),
      )
      .toContain('/second-radio/radio.mp3');
    expect(streams.length).toBe(streamsBefore);
    expect(await page.evaluate(() => sessionStorage.getItem('vd.admin.station'))).toBe('second-radio');
  }
  await expect(page.getByLabel('Название станции')).toHaveValue('Второе радио');
});

test('station selector supports many stations: search, empty result, long names, scroll and viewport bounds', async ({
  page,
  request,
}) => {
  await addStations(request, 10);
  const long = await addLongStation(request);

  await page.setViewportSize({ width: 1366, height: 768 });
  await page.goto('/admin/stations/vanilla-dream');
  await expect(page.getByRole('heading', { name: 'Vanilla Dream Radio' })).toBeVisible();

  let menu = await openSelector(page, 'Vanilla Dream Radio');
  await expect(menu.getByRole('option')).toHaveCount(12);
  const search = menu.getByRole('searchbox', { name: 'Поиск радиостанции' });
  await expect(search).toBeVisible();

  // Поиск по slug и длинному названию с ellipsis/title.
  await search.fill(long.slug);
  await expect(menu.getByRole('option')).toHaveCount(1);
  const longOption = menu.getByRole('option', { name: new RegExp(long.name.slice(0, 20)) });
  await expect(longOption).toBeVisible();
  const longName = longOption.locator('.station-menu__item-name');
  await expect(longName).toHaveText(long.name);
  await expect(longName).toHaveAttribute('title', long.name);
  const ellipsis = await longName.evaluate((element) => {
    const style = getComputedStyle(element);
    return {
      overflow: style.overflow,
      textOverflow: style.textOverflow,
      whiteSpace: style.whiteSpace,
      clipped: element.scrollWidth > element.clientWidth,
    };
  });
  expect(ellipsis).toMatchObject({
    overflow: 'hidden',
    textOverflow: 'ellipsis',
    whiteSpace: 'nowrap',
    clipped: true,
  });

  await search.fill('station-10');
  await expect(menu.getByRole('option')).toHaveCount(1);
  await expect(menu.getByRole('option')).toContainText('Станция 10');

  await search.fill('нет-такой-станции');
  await expect(menu.getByRole('option')).toHaveCount(0);
  await expect(menu.getByText('Ничего не найдено')).toBeVisible();

  await search.fill('');
  await expect(menu.getByRole('option')).toHaveCount(12);
  const bounds = await menu.boundingBox();
  expect(bounds).not.toBeNull();
  if (bounds) {
    expect(bounds.x).toBeGreaterThanOrEqual(0);
    expect(bounds.y).toBeGreaterThanOrEqual(0);
    expect(bounds.x + bounds.width).toBeLessThanOrEqual(1366);
    expect(bounds.y + bounds.height).toBeLessThanOrEqual(768);
  }
  const listMetrics = await menu.locator('.station-menu__list').evaluate((element) => ({
    scrollHeight: element.scrollHeight,
    clientHeight: element.clientHeight,
    overflowY: getComputedStyle(element).overflowY,
  }));
  expect(listMetrics.overflowY).toBe('auto');
  expect(listMetrics.scrollHeight).toBeGreaterThan(listMetrics.clientHeight);
  await expect(menu.getByRole('button', { name: 'Все станции' })).toBeVisible();
  await expect(menu.getByRole('button', { name: 'Создать радио' })).toBeVisible();

  // Escape закрывает меню даже при фокусе в поле поиска.
  await expect(search).toBeFocused();
  await page.keyboard.press('Escape');
  await expect(menu).toBeHidden();
  await expect(page.getByRole('button', { name: 'Текущая станция: Vanilla Dream Radio' })).toBeFocused();

  // Клик вне меню закрывает его.
  menu = await openSelector(page, 'Vanilla Dream Radio');
  await page.locator('main.main').click({ position: { x: 20, y: 20 } });
  await expect(menu).toBeHidden();

  // Переход на «Все станции» из переключателя.
  menu = await openSelector(page, 'Vanilla Dream Radio');
  await menu.getByRole('button', { name: 'Все станции' }).click();
  await expect(page).toHaveURL(/\/admin\/all-stations$/);
  await expect(page.getByRole('heading', { name: 'Все станции' })).toBeVisible();
});

test('station selector mobile layout, Escape/outside, create gating and empty station state', async ({
  page,
  request,
}) => {
  await addStations(request, 10);
  await addLongStation(request);

  for (const viewport of [
    { width: 390, height: 844 },
    { width: 320, height: 568 },
  ]) {
    await page.setViewportSize(viewport);
    await page.goto('/admin/stations/vanilla-dream');
    await expect(page.locator('.mobile-bar .station-selector__trigger')).toBeVisible();
    await page.locator('.mobile-bar .station-selector__trigger').click();
    const menu = page.getByRole('dialog', { name: 'Выбор радиостанции' });
    await expect(menu).toBeVisible();
    const bounds = await menu.boundingBox();
    expect(bounds, `${viewport.width}x${viewport.height}`).not.toBeNull();
    if (bounds) {
      expect(bounds.x).toBeGreaterThanOrEqual(0);
      expect(bounds.y).toBeGreaterThanOrEqual(0);
      expect(bounds.x + bounds.width).toBeLessThanOrEqual(viewport.width);
      expect(bounds.y + bounds.height).toBeLessThanOrEqual(viewport.height);
    }
    const search = menu.getByRole('searchbox', { name: 'Поиск радиостанции' });
    await expect(search).toBeVisible();
    await search.fill('long-station-name');
    await expect(menu.getByRole('option')).toHaveCount(1);
    await expect(menu.getByRole('option').locator('.station-menu__item-name')).toHaveAttribute(
      'title',
      /Очень длинное название/,
    );
    await page.keyboard.press('Escape');
    await expect(menu).toBeHidden();
    expect(
      await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth),
    ).toBeLessThanOrEqual(1);
  }

  // «Создать радио» открывает диалог у владельца.
  await page.setViewportSize({ width: 1366, height: 768 });
  await page.goto('/admin/stations/vanilla-dream');
  let menu = await openSelector(page, 'Vanilla Dream Radio');
  await menu.getByRole('button', { name: 'Создать радио' }).click();
  await expect(page.getByRole('dialog', { name: 'Создать радио' })).toBeVisible();
  await page.getByRole('dialog', { name: 'Создать радио' }).getByRole('button', { name: 'Отмена' }).click();
  await expect(page.getByRole('dialog', { name: 'Создать радио' })).toBeHidden();

  // Владелец без станций видит пустой список и оба действия.
  await request.get(`${BASE}/api/mock/empty-stations`);
  await page.goto('/admin/settings/station');
  await expect(page.getByText('Нет доступных радиостанций')).toBeVisible();
  const emptyTrigger = page.getByRole('button', { name: 'Выберите радио' });
  await emptyTrigger.click();
  menu = page.getByRole('dialog', { name: 'Выбор радиостанции' });
  await expect(menu).toBeVisible();
  await expect(menu.getByText('Нет доступных станций')).toBeVisible();
  await expect(menu.getByRole('searchbox', { name: 'Поиск радиостанции' })).toHaveCount(0);
  await expect(menu.getByRole('button', { name: 'Все станции' })).toBeVisible();
  await expect(menu.getByRole('button', { name: 'Создать радио' })).toBeVisible();
  await menu.getByRole('button', { name: 'Все станции' }).click();
  await expect(page).toHaveURL(/\/admin\/all-stations$/);

  // Администратор без права создания не видит «Создать радио».
  await request.get(`${BASE}/api/mock/empty-stations?empty=0`);
  await request.get(
    `${BASE}/api/mock/set-user?username=staff&role=admin&can_create=0&stations=vanilla-dream`,
  );
  await page.goto('/admin/stations/vanilla-dream');
  menu = await openSelector(page, 'Vanilla Dream Radio');
  await expect(menu.getByRole('button', { name: 'Все станции' })).toBeVisible();
  await expect(menu.getByRole('button', { name: 'Создать радио' })).toHaveCount(0);
});
