import { expect, test } from '@playwright/test';
import type { APIRequestContext, Page } from '@playwright/test';
import { mkdirSync } from 'node:fs';
import path from 'node:path';

const BASE = 'http://127.0.0.1:4199';
const COOKIE = { cookie: 'mock_session=1' };
const STATION_API = '/api/admin/stations/vanilla-dream';
const SHOTS = process.env.VD_SS_SHOTS;

if (SHOTS) mkdirSync(SHOTS, { recursive: true });

async function shot(page: Page, name: string): Promise<void> {
  if (!SHOTS) return;
  await page.screenshot({ path: path.join(SHOTS, name), fullPage: false });
}

async function addPlaylists(request: APIRequestContext, count: number): Promise<void> {
  for (let number = 4; number < 4 + count; number += 1) {
    const response = await request.post(`${BASE}${STATION_API}/playlists`, {
      headers: COOKIE,
      data: { name: `Плейлист ${String(number).padStart(2, '0')}` },
    });
    expect(response.status()).toBe(201);
  }
}

async function waitHidden(locator: ReturnType<Page['locator']>): Promise<void> {
  await expect(locator).toHaveCount(0);
}

test.beforeEach(async ({ context, request }) => {
  await request.get(`${BASE}/api/mock/reset`);
  await context.clearCookies();
  await context.addCookies([{ name: 'mock_session', value: '1', url: BASE }]);
});

test('timezone combobox filters locally, keeps selection on Escape/empty/outside, saves once and reloads', async ({
  page,
  request,
}) => {
  const errors: string[] = [];
  page.on('pageerror', (error) => errors.push(error.message));
  page.on('console', (message) => {
    if (message.type() === 'error') errors.push(message.text());
  });

  await page.setViewportSize({ width: 1366, height: 768 });
  await page.goto('/admin/stations/vanilla-dream/settings');
  const schedule = page.locator('.settings-panel').filter({
    has: page.getByRole('heading', { name: 'Расписание' }),
  });
  const trigger = schedule.getByLabel('Часовой пояс', { exact: true });
  await expect(trigger).toHaveRole('combobox');
  await expect(trigger).toContainText('По умолчанию — Asia/Magadan');
  await expect(page.getByRole('searchbox', { name: 'Поиск: Часовой пояс' })).toHaveCount(0);

  const closedStyle = await trigger.evaluate((element) => {
    const style = getComputedStyle(element);
    return {
      height: style.height,
      borderRadius: style.borderRadius,
      backgroundImage: style.backgroundImage,
      cursor: style.cursor,
    };
  });
  expect(closedStyle.height).toBe('38px');
  expect(closedStyle.borderRadius).toBe('8px');
  expect(closedStyle.backgroundImage).toContain('data:image/svg+xml');
  expect(closedStyle.cursor).toBe('pointer');

  await trigger.scrollIntoViewIfNeeded();
  const anchorBox = await trigger.boundingBox();
  expect(anchorBox).not.toBeNull();
  await trigger.click();
  const listbox = page.getByRole('listbox');
  await expect(listbox).toBeVisible();
  const search = page.getByRole('searchbox', { name: 'Поиск: Часовой пояс' });
  await expect(search).toBeFocused();
  await expect(search).toHaveAttribute('placeholder', 'Найти часовой пояс');
  await expect(trigger).toHaveAttribute('aria-expanded', 'true');
  await expect(trigger).toHaveAttribute('aria-controls', await listbox.getAttribute('id') ?? '');
  expect(await trigger.boundingBox()).toEqual(anchorBox);

  const popup = page.locator('.searchable-select__popup');
  const popupBox = await popup.boundingBox();
  expect(popupBox).not.toBeNull();
  if (popupBox && anchorBox) {
    expect(popupBox.x).toBeGreaterThanOrEqual(0);
    expect(popupBox.x + popupBox.width).toBeLessThanOrEqual(1367);
    expect(popupBox.width).toBeGreaterThanOrEqual(anchorBox.width - 1);
    expect(popupBox.height).toBeLessThan(768 * 0.75);
  }
  const totalOptions = await listbox.getByRole('option').count();
  expect(totalOptions).toBeGreaterThan(100);
  await expect(listbox.getByRole('option').first()).toHaveText('По умолчанию — Asia/Magadan');

  const searchBeforeScroll = await search.boundingBox();
  await listbox.evaluate((element) => {
    element.scrollTop = 300;
  });
  expect((await search.boundingBox())?.y).toBe(searchBeforeScroll?.y);
  await shot(page, 'timezone-open-1366.png');

  const requestsDuringTyping: string[] = [];
  const onRequest = (request: { method(): string; url(): string }) => {
    requestsDuringTyping.push(`${request.method()} ${new URL(request.url()).pathname}`);
  };
  page.on('request', onRequest);
  await page.keyboard.type('tokyo');
  await expect(search).toHaveValue('tokyo');
  await expect(listbox.getByRole('option')).toHaveCount(1);
  await expect(listbox.getByRole('option').first()).toHaveText('Asia/Tokyo');
  await expect(trigger).toContainText('По умолчанию — Asia/Magadan');
  expect(requestsDuringTyping.filter((entry) => !entry.startsWith('GET '))).toEqual([]);
  page.off('request', onRequest);

  await page.keyboard.press('Enter');
  await waitHidden(listbox);
  await expect(trigger).toContainText('Asia/Tokyo');
  await expect(trigger).toBeFocused();
  let configResponse = await request.get(`${BASE}${STATION_API}/config`, { headers: COOKIE });
  expect(((await configResponse.json()) as { timezone_override: string | null }).timezone_override).toBeNull();

  // Во время сохранения контрол disabled и не открывается.
  let releaseSave!: () => void;
  const holdSave = new Promise<void>((resolve) => {
    releaseSave = resolve;
  });
  await page.route(`${STATION_API}/config`, async (route) => {
    if (route.request().method() === 'PUT') {
      await holdSave;
      await route.continue();
      return;
    }
    await route.continue();
  });
  let configPuts = 0;
  page.on('request', (request) => {
    if (
      request.method() === 'PUT' &&
      new URL(request.url()).pathname === `${STATION_API}/config`
    ) {
      configPuts += 1;
    }
  });
  await schedule.getByRole('button', { name: 'Сохранить расписание' }).click();
  await expect(trigger).toBeDisabled();
  await trigger.click({ force: true });
  await expect(page.getByRole('listbox')).toHaveCount(0);
  releaseSave();
  await expect(schedule.locator('.save-state')).toHaveText('Сохранено');
  await expect(trigger).toBeEnabled();
  expect(configPuts).toBe(1);
  await page.unroute(`${STATION_API}/config`);
  configResponse = await request.get(`${BASE}${STATION_API}/config`, { headers: COOKIE });
  const savedConfig = (await configResponse.json()) as {
    timezone_override: string | null;
    effective: { timezone: string };
  };
  expect(savedConfig.timezone_override).toBe('Asia/Tokyo');
  expect(savedConfig.effective.timezone).toBe('Asia/Tokyo');

  await page.reload();
  const reloadedSchedule = page.locator('.settings-panel').filter({
    has: page.getByRole('heading', { name: 'Расписание' }),
  });
  const reloadedTrigger = reloadedSchedule.getByLabel('Часовой пояс', { exact: true });
  await expect(reloadedTrigger).toContainText('Asia/Tokyo');

  // Нет совпадений -> одна строка; Escape закрывает popup, значение не меняется.
  await reloadedTrigger.click();
  const reloadedSearch = page.getByRole('searchbox', { name: 'Поиск: Часовой пояс' });
  await expect(reloadedSearch).toBeFocused();
  await reloadedSearch.fill('zzz-no-such-zone');
  const reloadedList = page.getByRole('listbox');
  await expect(reloadedList.getByRole('option')).toHaveCount(0);
  await expect(reloadedList.getByText('Ничего не найдено')).toHaveCount(1);
  await page.keyboard.press('Escape');
  await expect(reloadedList).toHaveCount(0);
  await expect(reloadedTrigger).toContainText('Asia/Tokyo');
  await expect(reloadedTrigger).toBeFocused();

  // Очистка запроса не сбрасывает выбор; текущий пояс отсутствует в отфильтрованном списке, но возвращается при очистке.
  await reloadedTrigger.click();
  await page.getByRole('searchbox', { name: 'Поиск: Часовой пояс' }).fill('Europe/Moscow');
  await expect(reloadedList.getByRole('option')).toHaveCount(1);
  await expect(
    reloadedList.getByRole('option', { name: 'Asia/Tokyo', exact: true }),
  ).toHaveCount(0);
  await page.getByRole('searchbox', { name: 'Поиск: Часовой пояс' }).fill('');
  await expect(reloadedList.getByRole('option')).toHaveCount(totalOptions);
  await expect(
    reloadedList.getByRole('option', { name: 'Asia/Tokyo', exact: true }),
  ).toHaveAttribute('aria-selected', 'true');
  await expect(reloadedTrigger).toContainText('Asia/Tokyo');

  // Клик вне popup закрывает его без изменения значения.
  await page.getByRole('heading', { name: 'Расписание' }).click();
  await expect(reloadedList).toHaveCount(0);
  await expect(reloadedTrigger).toContainText('Asia/Tokyo');

  // Ввод символов на сфокусированном закрытом combobox открывает список и фильтрует, не перезаписывая значение.
  await reloadedTrigger.focus();
  await page.keyboard.type('tokyo');
  await expect(reloadedSearch).toBeFocused();
  await expect(reloadedSearch).toHaveValue('tokyo');
  await expect(reloadedList.getByRole('option')).toHaveCount(1);
  await expect(reloadedTrigger).toContainText('Asia/Tokyo');
  await page.keyboard.press('Escape');
  await expect(reloadedList).toHaveCount(0);

  // Стрелки/Home/End меняют только активную строку; выбор не сохраняется автоматически.
  await reloadedTrigger.focus();
  await page.keyboard.press('ArrowDown');
  await expect(reloadedList).toBeVisible();
  await page.keyboard.press('End');
  await expect(reloadedList.locator('.searchable-select__option.is-active')).toHaveCount(1);
  await page.keyboard.type('Europe/Moscow');
  await expect(reloadedList.getByRole('option')).toHaveCount(1);
  await page.keyboard.press('Enter');
  await expect(reloadedList).toHaveCount(0);
  await expect(reloadedTrigger).toContainText('Europe/Moscow');
  configResponse = await request.get(`${BASE}${STATION_API}/config`, { headers: COOKIE });
  expect(((await configResponse.json()) as { timezone_override: string | null }).timezone_override).toBe('Asia/Tokyo');
  await expect(reloadedSchedule.locator('.save-state')).toContainText('Есть изменения');
  await reloadedSchedule.getByRole('button', { name: 'Отмена' }).click();
  await expect(reloadedTrigger).toContainText('Asia/Tokyo');

  expect(errors).toEqual([]);
});

test('long playlist selector appears above the dialog, closes with Escape first, Tab stays in modal and selection is single', async ({
  page,
  request,
}) => {
  await addPlaylists(request, 13);
  await page.setViewportSize({ width: 1366, height: 768 });
  await page.goto('/admin/stations/vanilla-dream/schedule');
  await page.getByRole('button', { name: 'Добавить', exact: true }).click();
  const dialog = page.getByRole('dialog', { name: 'Новое правило' });
  await expect(dialog).toBeVisible();
  const playlist = dialog.getByLabel('Плейлист', { exact: true });
  await expect(playlist).toHaveRole('combobox');
  await expect(playlist).toBeDisabled();
  await expect(playlist).toContainText('Выберите плейлист');
  await dialog.getByLabel('Источник').selectOption('playlist');
  await expect(playlist).toBeEnabled();

  await playlist.click();
  const listbox = page.getByRole('listbox');
  await expect(listbox).toBeVisible();
  const search = page.getByRole('searchbox', { name: 'Поиск: Плейлист' });
  await expect(search).toBeFocused();
  expect(await listbox.getByRole('option').count()).toBeGreaterThanOrEqual(15);
  const popup = page.locator('.searchable-select__popup');
  const popupBox = await popup.boundingBox();
  expect(popupBox).not.toBeNull();
  if (popupBox) {
    expect(popupBox.x).toBeGreaterThanOrEqual(0);
    expect(popupBox.x + popupBox.width).toBeLessThanOrEqual(1367);
    expect(popupBox.y).toBeGreaterThanOrEqual(0);
    expect(popupBox.y + popupBox.height).toBeLessThanOrEqual(769);
  }
  const topElementIsPopup = await page.evaluate(() => {
    const popupElement = document.querySelector('.searchable-select__popup');
    if (!popupElement) return false;
    const rect = popupElement.getBoundingClientRect();
    const hit = document.elementFromPoint(rect.left + rect.width / 2, rect.top + 30);
    return Boolean(hit && popupElement.contains(hit));
  });
  expect(topElementIsPopup).toBe(true);
  await shot(page, 'playlist-modal-1366.png');

  await search.fill('12');
  await expect(listbox.getByRole('option')).toHaveCount(1);
  await expect(playlist).toContainText('Выберите плейлист');
  await page.keyboard.press('Escape');
  await expect(listbox).toHaveCount(0);
  await expect(dialog).toBeVisible();
  await expect(playlist).toBeFocused();
  await expect(playlist).toContainText('Выберите плейлист');

  await playlist.click();
  const searchAgain = page.getByRole('searchbox', { name: 'Поиск: Плейлист' });
  await searchAgain.fill('12');
  await page.keyboard.press('Enter');
  await expect(page.getByRole('listbox')).toHaveCount(0);
  await expect(dialog).toBeVisible();
  await expect(playlist).toContainText('Плейлист 12');

  // Tab закрывает popup и переводит фокус к следующему полю формы, не выходя из диалога.
  await playlist.click();
  await expect(page.getByRole('listbox')).toBeVisible();
  await page.keyboard.press('Tab');
  await expect(page.getByRole('listbox')).toHaveCount(0);
  await expect(dialog).toBeVisible();
  await expect(dialog.getByLabel('Начало')).toBeFocused();

  await dialog.getByRole('button', { name: 'Отмена' }).click();
  await expect(dialog).toHaveCount(0);
});

test('dynamic default playlist selector switches to combobox at 15 options and does not save while typing', async ({
  page,
  request,
}) => {
  await addPlaylists(request, 13);
  await page.setViewportSize({ width: 1366, height: 768 });
  await page.goto('/admin/stations/vanilla-dream/settings');
  const broadcast = page.locator('.settings-panel').filter({
    has: page.getByRole('heading', { name: 'Вещание' }),
  });
  const playlist = broadcast.getByLabel('Плейлист по умолчанию');
  await expect(playlist).toHaveRole('combobox');
  await expect(playlist).toContainText('Вся медиатека (автоматически)');

  await playlist.click();
  const listbox = page.getByRole('listbox');
  await expect(listbox).toBeVisible();
  const search = page.getByRole('searchbox', { name: 'Поиск: Плейлист по умолчанию' });
  await expect(search).toBeFocused();
  expect(await listbox.getByRole('option').count()).toBeGreaterThanOrEqual(15);

  const writes: string[] = [];
  page.on('request', (request) => {
    if (request.method() !== 'GET') writes.push(`${request.method()} ${request.url()}`);
  });
  await search.fill('Плейлист 16');
  await expect(listbox.getByRole('option')).toHaveCount(1);
  await expect(listbox.getByRole('option')).toHaveText('Плейлист 16');
  expect(writes).toEqual([]);
  await page.keyboard.press('Enter');
  await expect(listbox).toHaveCount(0);
  await expect(playlist).toContainText('Плейлист 16');
  expect(writes).toEqual([]);

  await broadcast.getByRole('button', { name: 'Сохранить вещание' }).click();
  await expect(broadcast.locator('.save-state')).toHaveText('Сохранено');
  expect(writes.some((entry) => entry.endsWith(`${STATION_API}/default-playlist`))).toBe(true);
  const configResponse = await request.get(`${BASE}/api/admin/settings`, { headers: COOKIE });
  expect(((await configResponse.json()) as { default_playlist_id: string }).default_playlist_id).not.toBe('');
});

test('timezone popup fits 1920/1366/390/320 viewports and 200% zoom equivalent', async ({
  page,
}) => {
  const errors: string[] = [];
  page.on('pageerror', (error) => errors.push(error.message));
  page.on('console', (message) => {
    if (message.type() === 'error') errors.push(message.text());
  });
  await page.goto('/admin/stations/vanilla-dream/settings');
  const trigger = page
    .locator('.settings-panel')
    .filter({ has: page.getByRole('heading', { name: 'Расписание' }) })
    .getByLabel('Часовой пояс', { exact: true });
  for (const { width, height, zoomEquivalent } of [
    { width: 1920, height: 1080, zoomEquivalent: false },
    { width: 1366, height: 768, zoomEquivalent: false },
    { width: 683, height: 384, zoomEquivalent: true },
    { width: 390, height: 844, zoomEquivalent: false },
    { width: 320, height: 568, zoomEquivalent: false },
  ]) {
    await page.setViewportSize({ width, height });
    await page.reload();
    await expect(trigger).toBeVisible();
    await trigger.scrollIntoViewIfNeeded();
    await trigger.click();
    const popup = page.locator('.searchable-select__popup');
    await expect(popup).toBeVisible();
    const box = await popup.boundingBox();
    expect(box, `${width}x${height}`).not.toBeNull();
    if (box) {
      expect(box.x).toBeGreaterThanOrEqual(0);
      expect(box.y).toBeGreaterThanOrEqual(0);
      expect(box.x + box.width).toBeLessThanOrEqual(width + 1);
      expect(box.y + box.height).toBeLessThanOrEqual(height + 1);
      expect(box.height).toBeLessThanOrEqual(height);
    }
    expect(
      await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth),
    ).toBeLessThanOrEqual(1);
    if (width <= 640) {
      const rows = await page
        .getByRole('listbox')
        .getByRole('option')
        .evaluateAll((nodes) => nodes.slice(0, 3).map((node) => node.getBoundingClientRect().height));
      expect(rows.every((row) => row >= 43.5)).toBe(true);
    }
    if (!zoomEquivalent) {
      await shot(page, `timezone-fit-${width}.png`);
    } else {
      await shot(page, 'timezone-zoom200-683.png');
    }
    await page.keyboard.press('Escape');
    await expect(popup).toHaveCount(0);
  }
  expect(errors).toEqual([]);
});

test('popup flips above when the anchor is near the bottom of the viewport', async ({ page }) => {
  await page.setViewportSize({ width: 1366, height: 600 });
  await page.goto('/admin/stations/vanilla-dream/settings');
  const trigger = page
    .locator('.settings-panel')
    .filter({ has: page.getByRole('heading', { name: 'Расписание' }) })
    .getByLabel('Часовой пояс', { exact: true });
  await trigger.evaluate((element) => element.scrollIntoView({ block: 'end' }));
  const anchor = await trigger.boundingBox();
  await trigger.click();
  const popup = page.locator('.searchable-select__popup');
  await expect(popup).toBeVisible();
  await expect(popup).toHaveAttribute('data-placement', 'above');
  const box = await popup.boundingBox();
  expect(box).not.toBeNull();
  if (box && anchor) {
    expect(box.y).toBeGreaterThanOrEqual(0);
    expect(box.y + box.height).toBeLessThanOrEqual(anchor.y + 1);
    expect(box.y + box.height).toBeLessThanOrEqual(601);
  }
  await page.keyboard.press('Escape');
  await expect(popup).toHaveCount(0);
});

test('station selector keyboard navigation and shared Unicode filtering work without auto-selecting on typing', async ({
  page,
  request,
}) => {
  for (let index = 1; index <= 7; index += 1) {
    const response = await request.get(
      `${BASE}/api/mock/station-extra?slug=extra-${index}&name=${encodeURIComponent(`Станция ${index}`)}&desired=playing`,
    );
    expect(response.ok()).toBe(true);
  }
  await page.setViewportSize({ width: 1366, height: 768 });
  await page.goto('/admin/stations/vanilla-dream');
  const trigger = page.getByRole('button', { name: 'Текущая станция: Vanilla Dream Radio' });
  await trigger.focus();
  await page.keyboard.press('ArrowDown');
  const menu = page.getByRole('dialog', { name: 'Выбор радиостанции' });
  await expect(menu).toBeVisible();
  const search = menu.getByRole('searchbox', { name: 'Поиск радиостанции' });
  await expect(search).toBeFocused();
  await search.fill('станция 6');
  await expect(menu.getByRole('option')).toHaveCount(1);
  await expect(page.getByRole('button', { name: 'Текущая станция: Vanilla Dream Radio' })).toBeVisible();
  await page.keyboard.press('ArrowDown');
  await page.keyboard.press('ArrowUp');
  await expect(menu.getByRole('option')).toHaveAttribute('aria-selected', 'false');
  await page.keyboard.press('Enter');
  await expect(menu).toHaveCount(0);
  await expect(page).toHaveURL(/\/admin\/stations\/extra-6$/);
  await expect(page.getByRole('button', { name: 'Текущая станция: Станция 6' })).toBeVisible();
});

test.describe('touch input', () => {
  test.use({ viewport: { width: 390, height: 844 }, hasTouch: true, isMobile: true });

  test('simple open does not focus the search input on touch; tapping it activates typing and 44px rows', async ({
    page,
  }) => {
    await page.goto('/admin/stations/vanilla-dream/settings');
    const trigger = page
      .locator('.settings-panel')
      .filter({ has: page.getByRole('heading', { name: 'Расписание' }) })
      .getByLabel('Часовой пояс', { exact: true });
    await trigger.scrollIntoViewIfNeeded();
    await trigger.tap();
    const listbox = page.getByRole('listbox');
    await expect(listbox).toBeVisible();
    const search = page.getByRole('searchbox', { name: 'Поиск: Часовой пояс' });
    await expect(search).toBeVisible();
    await expect(search).not.toBeFocused();
    await expect(trigger).toBeFocused();
    const rows = await listbox
      .getByRole('option')
      .evaluateAll((nodes) => nodes.slice(0, 3).map((node) => node.getBoundingClientRect().height));
    expect(rows.every((row) => row >= 43.5)).toBe(true);
    const box = await page.locator('.searchable-select__popup').boundingBox();
    expect(box).not.toBeNull();
    if (box) {
      expect(box.x).toBeGreaterThanOrEqual(0);
      expect(box.x + box.width).toBeLessThanOrEqual(391);
      expect(box.y + box.height).toBeLessThanOrEqual(845);
    }
    await shot(page, 'timezone-touch-390.png');

    await search.tap();
    await expect(search).toBeFocused();
    await search.fill('tokyo');
    await expect(listbox.getByRole('option')).toHaveCount(1);
    await listbox.getByRole('option', { name: 'Asia/Tokyo', exact: true }).tap();
    await expect(listbox).toHaveCount(0);
    await expect(trigger).toContainText('Asia/Tokyo');
    expect(
      await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth),
    ).toBeLessThanOrEqual(1);

    await page.setViewportSize({ width: 320, height: 568 });
    await page.reload();
    const smallTrigger = page
      .locator('.settings-panel')
      .filter({ has: page.getByRole('heading', { name: 'Расписание' }) })
      .getByLabel('Часовой пояс', { exact: true });
    await smallTrigger.scrollIntoViewIfNeeded();
    await smallTrigger.tap();
    await expect(page.getByRole('listbox')).toBeVisible();
    const smallBox = await page.locator('.searchable-select__popup').boundingBox();
    expect(smallBox).not.toBeNull();
    if (smallBox) {
      expect(smallBox.x).toBeGreaterThanOrEqual(0);
      expect(smallBox.x + smallBox.width).toBeLessThanOrEqual(321);
      expect(smallBox.y + smallBox.height).toBeLessThanOrEqual(569);
    }
    expect(
      await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth),
    ).toBeLessThanOrEqual(1);
    await shot(page, 'timezone-touch-320.png');
  });
});
