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

async function addStations(request: APIRequestContext, count: number): Promise<void> {
  for (let index = 1; index <= count; index += 1) {
    const response = await request.get(
      `${BASE}/api/mock/station-extra?slug=extra-${index}&name=${encodeURIComponent(
        `Станция ${String(index).padStart(2, '0')}`,
      )}&desired=playing`,
    );
    expect(response.ok()).toBe(true);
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
  await shot(page, 'modal-long-list-1366.png');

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
  for (const { width, height, zoomEquivalent, shotName } of [
    { width: 1920, height: 1080, zoomEquivalent: false, shotName: 'desktop-1920.png' },
    { width: 1366, height: 768, zoomEquivalent: false, shotName: 'desktop-1366.png' },
    { width: 768, height: 1024, zoomEquivalent: false, shotName: 'tablet-768.png' },
    { width: 683, height: 384, zoomEquivalent: true, shotName: 'zoom-200.png' },
    { width: 390, height: 844, zoomEquivalent: false, shotName: 'mobile-390.png' },
    { width: 320, height: 568, zoomEquivalent: false, shotName: 'mobile-320.png' },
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
    await shot(page, shotName);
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

test('filter change keeps active option visible after list scroll and Enter selects it; opening reveals selection', async ({
  page,
}) => {
  await page.goto('/admin/stations/vanilla-dream/settings');
  const trigger = page
    .locator('.settings-panel')
    .filter({ has: page.getByRole('heading', { name: 'Расписание' }) })
    .getByLabel('Часовой пояс', { exact: true });
  await trigger.scrollIntoViewIfNeeded();
  await trigger.click();
  const listbox = page.getByRole('listbox');
  const search = page.getByRole('searchbox', { name: 'Поиск: Часовой пояс' });
  await expect(search).toBeFocused();
  await listbox.evaluate((element) => {
    element.scrollTop = 300;
  });
  expect(await listbox.evaluate((element) => element.scrollTop)).toBeGreaterThan(100);
  await page.keyboard.type('a');
  const active = listbox.locator('.searchable-select__option.is-active');
  await expect(active).toHaveCount(1);
  const activeMetrics = await listbox.evaluate((element) => {
    const option = element.querySelector<HTMLElement>('.searchable-select__option.is-active');
    if (!option) return null;
    const listRect = element.getBoundingClientRect();
    const optionRect = option.getBoundingClientRect();
    return {
      visible: optionRect.top >= listRect.top - 1 && optionRect.bottom <= listRect.bottom + 1,
      scrollTop: element.scrollTop,
    };
  });
  expect(activeMetrics?.visible).toBe(true);
  const activeLabel = (await active.textContent())?.trim() ?? '';
  await page.keyboard.press('Enter');
  await expect(listbox).toHaveCount(0);
  await expect(trigger).toContainText(activeLabel);

  // Открытие показывает текущий выбранный пояс, прокручивая список к нему.
  await trigger.click();
  const reopenList = page.getByRole('listbox');
  const selected = reopenList.getByRole('option', { name: activeLabel, exact: true });
  await expect(selected).toHaveClass(/is-active/);
  const selectedMetrics = await reopenList.evaluate((element) => {
    const option = element.querySelector<HTMLElement>('.searchable-select__option.is-selected');
    if (!option) return null;
    const listRect = element.getBoundingClientRect();
    const optionRect = option.getBoundingClientRect();
    return optionRect.top >= listRect.top - 1 && optionRect.bottom <= listRect.bottom + 1;
  });
  expect(selectedMetrics).toBe(true);
  await page.keyboard.press('Escape');
  await expect(reopenList).toHaveCount(0);
});

test('ime composition Enter does not select and compositionend commits the filtered value', async ({
  page,
}) => {
  await page.goto('/admin/stations/vanilla-dream/settings');
  const trigger = page
    .locator('.settings-panel')
    .filter({ has: page.getByRole('heading', { name: 'Расписание' }) })
    .getByLabel('Часовой пояс', { exact: true });
  await trigger.scrollIntoViewIfNeeded();
  await trigger.click();
  const search = page.getByRole('searchbox', { name: 'Поиск: Часовой пояс' });
  await search.fill('tokyo');
  const listbox = page.getByRole('listbox');
  await expect(listbox.getByRole('option')).toHaveCount(1);
  await search.evaluate((element) => {
    element.dispatchEvent(new CompositionEvent('compositionstart', { bubbles: true }));
    element.dispatchEvent(
      new KeyboardEvent('keydown', {
        key: 'Enter',
        code: 'Enter',
        bubbles: true,
        cancelable: true,
        isComposing: true,
      }),
    );
  });
  await expect(listbox).toBeVisible();
  await expect(trigger).toContainText('По умолчанию — Asia/Magadan');
  await search.evaluate((element) => {
    element.dispatchEvent(
      new CompositionEvent('compositionend', { bubbles: true, data: 'tokyo' }),
    );
  });
  await page.keyboard.press('Enter');
  await expect(listbox).toHaveCount(0);
  await expect(trigger).toContainText('Asia/Tokyo');
});

test('open long selector preserves active option and clamps it when options update dynamically', async ({
  page,
  request,
}) => {
  await addPlaylists(request, 13);
  await page.goto('/admin/stations/vanilla-dream/settings');
  const broadcast = page.locator('.settings-panel').filter({
    has: page.getByRole('heading', { name: 'Вещание' }),
  });
  const playlist = broadcast.getByLabel('Плейлист по умолчанию');
  await playlist.click();
  const listbox = page.getByRole('listbox');
  const search = page.getByRole('searchbox', { name: 'Поиск: Плейлист по умолчанию' });
  await expect(search).toBeFocused();
  await page.keyboard.press('End');
  await expect(listbox.locator('.searchable-select__option.is-active')).toContainText(
    'Утренний свет',
  );
  const stateResponse = await request.get(`${BASE}${STATION_API}/station/state`, {
    headers: COOKIE,
  });
  const stationState = (await stateResponse.json()) as {
    state_revision?: number;
    revision?: number;
  };
  const deleted = await request.delete(`${BASE}${STATION_API}/playlists/p2`, {
    headers: COOKIE,
    data: { state_revision: stationState.state_revision ?? stationState.revision ?? 1 },
  });
  expect(deleted.ok()).toBe(true);
  await page.evaluate(() => window.dispatchEvent(new Event('vd:data-changed')));
  await expect(listbox.getByRole('option')).toHaveCount(16);
  await expect(listbox.locator('.searchable-select__option.is-active')).toContainText(
    'Ротация вечера',
  );
  await page.keyboard.press('Enter');
  await expect(listbox).toHaveCount(0);
  await expect(playlist).toContainText('Ротация вечера');

  // Активная опция сохраняется по value, даже если новая опция сдвинула индекс.
  await playlist.click();
  const reopenList = page.getByRole('listbox');
  await expect(reopenList.locator('.searchable-select__option.is-active')).toContainText(
    'Ротация вечера',
  );
  const newestState = (await (
    await request.get(`${BASE}${STATION_API}/station/state`, { headers: COOKIE })
  ).json()) as { state_revision?: number; revision?: number };
  const renamed = await request.patch(`${BASE}${STATION_API}/playlists/p1`, {
    headers: COOKIE,
    data: {
      name: 'Янтарный',
      state_revision: newestState.state_revision ?? newestState.revision ?? 1,
    },
  });
  expect(renamed.ok()).toBe(true);
  await page.evaluate(() => window.dispatchEvent(new Event('vd:data-changed')));
  await expect(reopenList.getByRole('option')).toHaveCount(16);
  await expect(reopenList.getByRole('option', { name: 'Янтарный', exact: true })).toHaveCount(1);
  await expect(reopenList.locator('.searchable-select__option.is-active')).toContainText(
    'Ротация вечера',
  );
  await page.keyboard.press('Escape');
  await expect(reopenList).toHaveCount(0);
});

test('modal initial focus targets long searchable combobox in AddToPlaylist and SourceControl dialogs', async ({
  page,
  request,
}) => {
  await addPlaylists(request, 13);

  await page.goto('/admin/stations/vanilla-dream/playlists/p1');
  await page.locator('.playlist-row:not(.playlist-row--head)').first().locator('.menu .icon-btn').click();
  await page.getByRole('menuitem', { name: 'Добавить в плейлист' }).click();
  const addDialog = page.getByRole('dialog', { name: 'Добавить в плейлист' });
  const addPlaylist = addDialog.getByLabel('Плейлист', { exact: true });
  await expect(addPlaylist).toHaveRole('combobox');
  await expect(addPlaylist).toBeFocused();
  await addDialog.getByRole('button', { name: 'Отмена' }).click();

  await page.goto('/admin/stations/vanilla-dream');
  await page.getByRole('button', { name: 'Временное переключение' }).click();
  const switchDialog = page.getByRole('dialog', { name: 'Временное переключение' });
  const switchPlaylist = switchDialog.getByLabel('Плейлист', { exact: true });
  await expect(switchPlaylist).toHaveRole('combobox');
  await expect(switchPlaylist).toBeFocused();
  await switchPlaylist.click();
  const search = page.getByRole('searchbox', { name: 'Поиск: Плейлист' });
  await expect(search).toBeFocused();
  await search.fill('Плейлист 12');
  await page.getByRole('listbox').getByRole('option', { name: 'Плейлист 12', exact: true }).click();
  await expect(switchPlaylist).toContainText('Плейлист 12');
  await switchDialog.getByRole('button', { name: 'Отмена' }).click();
});

test('long lists work in RotationPanel, BackupsCard and TrackMenu', async ({ page, request }) => {
  await addPlaylists(request, 13);
  await addStations(request, 14);

  await page.goto('/admin/stations/vanilla-dream/playlists?tab=rotation');
  const rotation = page.locator('.rotation-panel');
  const addPlaylist = rotation.getByLabel('Добавить плейлист');
  await expect(addPlaylist).toHaveRole('combobox');
  await addPlaylist.click();
  const rotationSearch = page.getByRole('searchbox', { name: 'Поиск: Добавить плейлист' });
  await expect(rotationSearch).toBeFocused();
  await rotationSearch.fill('Плейлист 04');
  await page
    .getByRole('listbox')
    .getByRole('option', { name: 'Плейлист 04', exact: true })
    .click();
  await rotation.getByRole('button', { name: 'Добавить', exact: true }).click();
  await expect(rotation.locator('.rotation-row')).toHaveCount(1);

  await page.goto('/admin/settings/platform');
  const backups = page.locator('.settings-panel').filter({
    has: page.getByRole('heading', { name: 'Резервные копии' }),
  });
  await backups.getByRole('button', { name: 'Создать копию' }).click();
  const backupDialog = page.getByRole('dialog', { name: 'Создать резервную копию' });
  const station = backupDialog.getByLabel('Станция', { exact: true });
  await expect(station).toHaveRole('combobox');
  await expect(station).toBeFocused();
  await station.click();
  const stationSearch = page.getByRole('searchbox', { name: 'Поиск: Станция' });
  await expect(stationSearch).toBeFocused();
  await stationSearch.fill('Станция 14');
  await page
    .getByRole('listbox')
    .getByRole('option', { name: 'Станция 14', exact: true })
    .click();
  await expect(station).toContainText('Станция 14');
  await backupDialog.getByRole('button', { name: 'Отмена' }).click();

  await page.goto('/admin/stations/vanilla-dream/playlists/p1');
  await page.locator('.playlist-row:not(.playlist-row--head)').first().locator('.menu .icon-btn').click();
  await page.getByRole('menuitem', { name: 'Добавить в плейлист' }).click();
  const trackDialog = page.getByRole('dialog', { name: 'Добавить в плейлист' });
  const trackPlaylist = trackDialog.getByLabel('Плейлист', { exact: true });
  await expect(trackPlaylist).toHaveRole('combobox');
  await expect(trackPlaylist).toBeFocused();
  await trackPlaylist.click();
  const trackSearch = page.getByRole('searchbox', { name: 'Поиск: Плейлист' });
  await trackSearch.fill('Плейлист 05');
  await page
    .getByRole('listbox')
    .getByRole('option', { name: 'Плейлист 05', exact: true })
    .click();
  await expect(trackPlaylist).toContainText('Плейлист 05');
  await trackDialog.getByRole('button', { name: 'Отмена' }).click();
});

test('mobile 320 modal long combobox fits viewport, has 44px rows and selects', async ({
  page,
  request,
}) => {
  await addPlaylists(request, 13);
  await page.setViewportSize({ width: 320, height: 568 });
  await page.goto('/admin/stations/vanilla-dream');
  await page.getByRole('button', { name: 'Временное переключение' }).click();
  const dialog = page.getByRole('dialog', { name: 'Временное переключение' });
  const playlist = dialog.getByLabel('Плейлист', { exact: true });
  await expect(playlist).toHaveRole('combobox');
  await expect(playlist).toBeFocused();
  await playlist.click();
  const listbox = page.getByRole('listbox');
  await expect(listbox).toBeVisible();
  const popup = page.locator('.searchable-select__popup');
  const box = await popup.boundingBox();
  expect(box).not.toBeNull();
  if (box) {
    expect(box.x).toBeGreaterThanOrEqual(0);
    expect(box.x + box.width).toBeLessThanOrEqual(321);
    expect(box.y).toBeGreaterThanOrEqual(0);
    expect(box.y + box.height).toBeLessThanOrEqual(569);
  }
  const rows = await listbox
    .getByRole('option')
    .evaluateAll((nodes) => nodes.slice(0, 3).map((node) => node.getBoundingClientRect().height));
  expect(rows.every((row) => row >= 43.5)).toBe(true);
  expect(
    await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth),
  ).toBeLessThanOrEqual(1);
  const search = page.getByRole('searchbox', { name: 'Поиск: Плейлист' });
  await search.fill('Плейлист 12');
  await page.keyboard.press('Enter');
  await expect(listbox).toHaveCount(0);
  await expect(dialog).toBeVisible();
  await expect(playlist).toContainText('Плейлист 12');
  await dialog.getByRole('button', { name: 'Отмена' }).click();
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
  });
});
