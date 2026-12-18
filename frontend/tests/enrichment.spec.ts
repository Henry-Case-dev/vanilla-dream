import { expect, test } from '@playwright/test';
import type { APIRequestContext, Page } from '@playwright/test';
import { mkdirSync } from 'node:fs';
import path from 'node:path';

const BASE = 'http://127.0.0.1:4199';
const COOKIE = { cookie: 'mock_session=1' };
const STATION_API = '/api/admin/stations/vanilla-dream';
const SHOTS = process.env.VD_ENRICH_SHOTS;

if (SHOTS) mkdirSync(SHOTS, { recursive: true });

async function shot(page: Page, name: string): Promise<void> {
  if (!SHOTS) return;
  await page.waitForTimeout(260);
  await page.screenshot({ path: path.join(SHOTS, name), fullPage: false });
}

async function control(request: APIRequestContext, query: string): Promise<void> {
  const response = await request.get(`${BASE}/api/mock/enrichment?${query}`);
  expect(response.status()).toBe(200);
}

async function dismissToasts(page: Page): Promise<void> {
  const closes = page.locator('.toast__close');
  let count = await closes.count();
  while (count > 0) {
    await closes.first().click();
    count -= 1;
  }
  await expect(page.locator('.toast')).toHaveCount(0);
}

async function openLibrary(page: Page): Promise<void> {
  await page.goto('/admin/stations/vanilla-dream/library');
  await expect(page.locator('.track-table tbody tr').first()).toBeVisible();
}

test.beforeEach(async ({ context, request }) => {
  await request.get(`${BASE}/api/mock/reset`);
  await context.clearCookies();
  await context.addCookies([{ name: 'mock_session', value: '1', url: BASE }]);
});

test('library control row, icon actions, filter, layout stability and no external cover URLs', async ({
  page,
  request,
}) => {
  const errors: string[] = [];
  page.on('pageerror', (error) => errors.push(error.message));
  page.on('console', (message) => {
    if (message.type() === 'error') errors.push(message.text());
  });
  await page.setViewportSize({ width: 1366, height: 768 });
  await openLibrary(page);
  await shot(page, 'library-no-proposals-1366.png');

  // Без предложений: ни иконок, ни фильтра.
  await expect(page.locator('.track-enrich-btn')).toHaveCount(0);
  await expect(page.locator('.library-filter')).toHaveCount(0);
  await page.getByLabel('Поиск по медиатеке').fill('Ночной трамвай');
  await expect(page.locator('.track-table tbody tr')).toHaveCount(1);
  const rowT1 = page.locator('tr[data-track-id="t1"]');
  const heightBefore = await rowT1.boundingBox();
  await page.getByLabel('Поиск по медиатеке').fill('');

  await control(request, 'seed=1');
  await page.reload();
  await expect(page.locator('.track-table tbody tr').first()).toBeVisible();
  await expect(page.locator('.library-filter')).toBeVisible();
  await expect(page.locator('.library-filter')).toContainText('С вариантами');
  await expect(page.locator('.library-filter')).toContainText('3');
  await page.locator('.library-filter').click();
  await expect(page.locator('.track-table tbody tr')).toHaveCount(3);

  const iconT1 = rowT1.locator('.track-enrich-btn');
  const iconT2 = page.locator('tr[data-track-id="t2"] .track-enrich-btn');
  const iconT3 = page.locator('tr[data-track-id="t3"] .track-enrich-btn');
  await expect(iconT1).toBeVisible();
  await expect(iconT1).toHaveAccessibleName('Найдены варианты тегов и обложки');
  await expect(iconT1).toHaveAttribute('title', 'Найдены варианты тегов и обложки');
  await expect(iconT2).toHaveAccessibleName('Найдены варианты обложки');
  await expect(iconT3).toHaveAccessibleName('Найдены варианты тегов');
  await expect(page.locator('tr[data-track-id="t4"]')).toHaveCount(0);

  const box = await iconT1.boundingBox();
  expect(box?.width).toBeGreaterThanOrEqual(24);
  expect(box?.height).toBeGreaterThanOrEqual(24);
  const rowWithIcon = await rowT1.boundingBox();
  expect(Math.abs((rowWithIcon?.height ?? 0) - (heightBefore?.height ?? 0))).toBeLessThanOrEqual(1);

  await shot(page, 'library-mixed-1366.png');

  // Клик по отметке не переключает checkbox, не запускает прослушивание и не открывает меню.
  const checkbox = rowT1.locator('input[type="checkbox"]');
  await expect(checkbox).not.toBeChecked();
  await iconT1.click();
  const dialog = page.getByRole('dialog', { name: 'Теги и обложка' });
  await expect(dialog).toBeVisible();
  await expect(checkbox).not.toBeChecked();
  await expect(page.locator('.preview-chip')).toHaveCount(0);
  await expect(page.getByRole('menu')).toHaveCount(0);

  const imgSrcs = await dialog.locator('img').evaluateAll((imgs) =>
    imgs.map((img) => img.getAttribute('src') || ''),
  );
  expect(imgSrcs.length).toBeGreaterThan(0);
  for (const src of imgSrcs) {
    expect(src).not.toMatch(/^https?:\/\//);
  }
  expect(
    imgSrcs.some((src) => src.startsWith('/api/admin/stations/vanilla-dream/tracks/t1/enrichment/candidates/')),
  ).toBe(true);
  await expect(dialog.locator('.enrich-grid .enrich-cover')).toHaveCount(2);
  const currentCoverBox = await dialog.locator('.enrich-grid .enrich-cover').nth(0).boundingBox();
  const foundCoverBox = await dialog.locator('.enrich-grid .enrich-cover').nth(1).boundingBox();
  expect(Math.abs((currentCoverBox?.width ?? 0) - (foundCoverBox?.width ?? 0))).toBeLessThanOrEqual(1);
  expect(Math.abs((currentCoverBox?.width ?? 0) - (currentCoverBox?.height ?? 0))).toBeLessThanOrEqual(1);

  await expect(dialog.getByText('Сейчас', { exact: true }).first()).toBeVisible();
  await expect(dialog.getByText('Найдено', { exact: true }).first()).toBeVisible();
  await expect(dialog.getByText('Отличается версия трека')).toBeVisible();
  await expect(dialog.getByText('Несколько изданий')).toBeVisible();
  await expect(dialog.getByText('Длительность')).toBeVisible();
  const releaseLink = dialog.getByRole('link', { name: /Релиз/ });
  await expect(releaseLink).toHaveAttribute('href', 'https://musicbrainz.org/release/mock-release-t1');
  await expect(releaseLink).toHaveAttribute('rel', 'noopener noreferrer');
  await expect(dialog.getByRole('checkbox', { name: 'Название' })).not.toBeChecked();
  await expect(dialog.getByRole('checkbox', { name: 'Обложка' })).not.toBeChecked();
  await expect(dialog.getByRole('button', { name: 'Применить' })).toBeDisabled();
  await expect(dialog.getByRole('button', { name: 'Оставить как есть' })).toBeVisible();

  await shot(page, 'comparison-desktop-1366.png');
  await page.keyboard.press('Escape');
  await expect(dialog).toHaveCount(0);
  await expect(iconT1).toBeFocused();

  // Фильтр комбинируется с поиском и сортировкой; активный фильтр показывает count треков.
  await expect(page.locator('.library-filter')).toHaveAttribute('aria-pressed', 'true');
  await page.getByLabel('Поиск по медиатеке').fill('Тихий сигнал');
  await expect(page.locator('.track-table tbody tr')).toHaveCount(1);
  await expect(page.locator('.track-table tbody tr')).toContainText('Тихий сигнал');
  await page.getByLabel('Поиск по медиатеке').fill('Сирень в апреле');
  await expect(page.locator('.track-table tbody tr')).toHaveCount(0);
  await expect(page.getByText('Нет треков с вариантами')).toBeVisible();
  await page.getByRole('button', { name: 'Сбросить фильтр' }).click();
  await expect(page.getByLabel('Поиск по медиатеке')).toHaveValue('Сирень в апреле');
  await expect(page.locator('.track-table tbody tr')).toHaveCount(1);

  expect(errors).toEqual([]);
});

test('apply tags and cover together, cover-only, tags-only, reject and close without reject', async ({
  page,
  request,
}) => {
  const requests: Array<{ method: string; path: string; body: string }> = [];
  page.on('request', (req) => {
    if (req.url().includes('/enrichment/')) {
      requests.push({
        method: req.method(),
        path: new URL(req.url()).pathname,
        body: req.postData() ?? '',
      });
    }
  });
  await page.setViewportSize({ width: 1366, height: 768 });
  await control(request, 'seed=1');
  await openLibrary(page);
  await page.locator('.library-filter').click();
  await expect(page.locator('.track-table tbody tr')).toHaveCount(3);

  // Закрытие окна не является отказом.
  const rowT1 = page.locator('tr[data-track-id="t1"]');
  await rowT1.locator('.track-enrich-btn').click();
  let dialog = page.getByRole('dialog', { name: 'Теги и обложка' });
  await expect(dialog).toBeVisible();
  await dialog.locator('.modal__head button').click();
  await expect(dialog).toHaveCount(0);
  await expect(rowT1.locator('.track-enrich-btn')).toBeVisible();
  expect(requests.filter((entry) => entry.path.includes('/reject'))).toHaveLength(0);

  // Несколько вариантов: переключение не применяет; выбор тегов и обложки.
  await rowT1.locator('.track-enrich-btn').click();
  dialog = page.getByRole('dialog', { name: 'Теги и обложка' });
  await expect(dialog.getByText('Вариант 1 из 3')).toBeVisible();
  await expect(dialog.getByRole('checkbox', { name: 'Обложка' })).toBeVisible();
  await dialog.getByRole('button', { name: 'Следующий вариант' }).click();
  await expect(dialog.getByText('Вариант 2 из 3')).toBeVisible();
  await expect(dialog.locator('.enrich-candidate-summary')).toContainText('Original');
  await dialog.getByRole('button', { name: 'Следующий вариант' }).click();
  await expect(dialog.getByText('Вариант 3 из 3')).toBeVisible();
  await expect(dialog.locator('.enrich-candidate-summary')).toContainText('Live');
  await expect(dialog.getByRole('checkbox', { name: 'Обложка' })).toHaveCount(0);
  await dialog.getByRole('button', { name: 'Предыдущий вариант' }).click();
  await expect(dialog.getByText('Вариант 2 из 3')).toBeVisible();
  await dialog.getByRole('button', { name: 'Предыдущий вариант' }).click();
  await expect(dialog.getByText('Вариант 1 из 3')).toBeVisible();
  expect(requests.filter((entry) => entry.path.includes('/apply'))).toHaveLength(0);

  await dialog.getByRole('checkbox', { name: 'Название' }).check();
  await dialog.getByRole('checkbox', { name: 'Обложка' }).check();
  const applyButton = dialog.getByRole('button', { name: 'Применить' });
  await expect(applyButton).toBeEnabled();
  await applyButton.click();
  await expect(dialog).toHaveCount(0);
  await expect(page.locator('tr[data-track-id="t1"]')).toHaveCount(0);
  const updatedT1 = await request.get(`${BASE}${STATION_API}/tracks?q=Slowed`, { headers: COOKIE });
  const updatedItems = (await updatedT1.json()) as { items: Array<{ id: string; title: string; cover_kind: string }> };
  expect(updatedItems.items.find((item) => item.id === 't1')?.title).toBe('Ночной трамвай (Slowed)');
  expect(updatedItems.items.find((item) => item.id === 't1')?.cover_kind).toBe('custom');
  const applyRequest = requests.find((entry) => entry.path.endsWith('/enrichment/apply'));
  expect(applyRequest).toBeTruthy();
  const body = JSON.parse(applyRequest?.body || '{}');
  expect(body.actions).toEqual({ tags: { fields: ['title'] }, cover: true });
  await expect(page.locator('.library-filter')).toContainText('2');

  // Только обложка (t2): безопасный предвыбор и динамичная подпись.
  await dismissToasts(page);
  const rowT2 = page.locator('tr[data-track-id="t2"]');
  await rowT2.locator('.track-enrich-btn').click();
  dialog = page.getByRole('dialog', { name: 'Теги и обложка' });
  await expect(dialog.getByRole('checkbox', { name: 'Теги' })).toHaveCount(0);
  await expect(dialog.getByRole('checkbox', { name: 'Обложка' })).toBeChecked();
  const coverOnly = dialog.getByRole('button', { name: 'Установить обложку' });
  await expect(coverOnly).toBeEnabled();
  await shot(page, 'comparison-cover-only-1366.png');
  await coverOnly.click();
  await expect(dialog).toHaveCount(0);
  await expect(rowT2.locator('.track-enrich-btn')).toHaveCount(0);
  await expect(page.locator('.library-filter')).toContainText('1');

  // Только теги (t3): заменяемое название снято, отсутствующие поля выбраны.
  const rowT3 = page.locator('tr[data-track-id="t3"]');
  await rowT3.locator('.track-enrich-btn').click();
  dialog = page.getByRole('dialog', { name: 'Теги и обложка' });
  await expect(dialog.getByRole('checkbox', { name: 'Обложка' })).toHaveCount(0);
  await expect(dialog.getByRole('checkbox', { name: 'Название' })).not.toBeChecked();
  await expect(dialog.getByRole('checkbox', { name: 'Исполнитель' })).toBeChecked();
  await expect(dialog.getByRole('checkbox', { name: 'Альбом' })).toBeChecked();
  const tagsOnly = dialog.getByRole('button', { name: 'Применить теги' });
  await tagsOnly.click();
  await expect(dialog).toHaveCount(0);
  await expect(page.locator('tr[data-track-id="t3"]')).toHaveCount(0);
  const updatedT3 = await request.get(`${BASE}${STATION_API}/tracks?q=Полночь`, { headers: COOKIE });
  const updatedT3Items = (await updatedT3.json()) as {
    items: Array<{ id: string; title: string; artist: string | null; album: string | null }>;
  };
  const t3 = updatedT3Items.items.find((item) => item.id === 't3');
  expect(t3?.title).toBe('Полночь на кухне');
  expect(t3?.artist).toBe('Полночь');
  expect(t3?.album).toBe('Кухня');
  await expect(page.getByText('Нет треков с вариантами')).toBeVisible();
  await expect(page.locator('.library-filter')).toBeVisible();
  await page.getByRole('button', { name: 'Сбросить фильтр' }).click();
  await expect(page.locator('.track-table tbody tr').first()).toBeVisible();

  // Явный отказ на новом предложении.
  await control(request, 'seed=1');
  await page.reload();
  await page.locator('.library-filter').click();
  const rowT1Again = page.locator('tr[data-track-id="t1"]');
  await rowT1Again.locator('.track-enrich-btn').click();
  dialog = page.getByRole('dialog', { name: 'Теги и обложка' });
  await dialog.getByRole('button', { name: 'Оставить как есть' }).click();
  await expect(dialog).toHaveCount(0);
  await expect(rowT1Again.locator('.track-enrich-btn')).toHaveCount(0);
  const rejectRequest = requests.find((entry) => entry.path.endsWith('/enrichment/reject'));
  expect(rejectRequest).toBeTruthy();
  expect(JSON.parse(rejectRequest?.body || '{}')).toMatchObject({ scope: 'all' });
});

test('stale conflict refreshes compare and preserves selection', async ({
  page,
  request,
}) => {
  await page.setViewportSize({ width: 1366, height: 768 });
  await control(request, 'seed=1');
  await openLibrary(page);
  await page.locator('.library-filter').click();
  await expect(page.locator('.track-table tbody tr')).toHaveCount(3);

  const rowT1 = page.locator('tr[data-track-id="t1"]');
  await rowT1.locator('.track-enrich-btn').click();
  const dialog = page.getByRole('dialog', { name: 'Теги и обложка' });
  await expect(dialog).toBeVisible();
  await dialog.getByRole('checkbox', { name: 'Название' }).check();
  await dialog.getByRole('checkbox', { name: 'Обложка' }).check();
  await control(request, 'apply_fail=stale_conflict');
  await dialog.getByRole('button', { name: 'Применить' }).click();
  await expect(dialog.getByRole('alert')).toContainText('Данные изменились.');
  await expect(dialog.getByRole('button', { name: 'Применить' })).toBeDisabled();
  await expect(dialog.getByRole('checkbox', { name: 'Название' })).toBeChecked();
  await expect(dialog.getByRole('checkbox', { name: 'Обложка' })).toBeChecked();
  await dialog.getByRole('button', { name: 'Обновить' }).click();
  await expect(dialog.getByRole('alert')).toHaveCount(0);
  // Сравнение обновилось: текущее название изменилось на сервере.
  await expect(dialog.getByText('Ночной трамвай (изменено)')).toBeVisible();
  await expect(dialog.getByRole('checkbox', { name: 'Название' })).toBeChecked();
  await page.keyboard.press('Escape');
  await expect(dialog).toHaveCount(0);

});

test('apply cover error disables cover and keeps tags applicable', async ({ page, request }) => {
  await page.setViewportSize({ width: 1366, height: 768 });
  await control(request, 'seed=1&apply_fail=cover_unavailable');
  await openLibrary(page);
  await page.locator('.library-filter').click();
  const rowT1 = page.locator('tr[data-track-id="t1"]');
  await rowT1.locator('.track-enrich-btn').click();
  const dialog = page.getByRole('dialog', { name: 'Теги и обложка' });
  await dialog.getByRole('checkbox', { name: 'Название' }).check();
  await dialog.getByRole('checkbox', { name: 'Обложка' }).check();
  await dialog.getByRole('button', { name: 'Применить' }).click();
  await expect(dialog).toBeVisible();
  await expect(dialog.getByRole('alert')).toContainText('Обложка недоступна');
  await expect(dialog.getByRole('checkbox', { name: 'Обложка' })).toBeDisabled();
  await expect(dialog.getByRole('checkbox', { name: 'Обложка' })).not.toBeChecked();
  await expect(dialog.getByRole('checkbox', { name: 'Название' })).toBeChecked();
  await expect(dialog.getByRole('button', { name: 'Применить теги' })).toBeEnabled();
  await expect(dialog.getByText('Обложка недоступна').first()).toBeVisible();
});

test('cover preview failure disables only cover action', async ({ page, request }) => {
  await page.setViewportSize({ width: 1366, height: 768 });
  await control(request, 'seed=1&cover_fail=ec_t1_1');
  await openLibrary(page);
  await page.locator('.library-filter').click();
  const rowT1 = page.locator('tr[data-track-id="t1"]');
  await rowT1.locator('.track-enrich-btn').click();
  const dialog = page.getByRole('dialog', { name: 'Теги и обложка' });
  await expect(dialog.getByText('Обложка недоступна')).toBeVisible();
  await expect(dialog.getByRole('checkbox', { name: 'Обложка' })).toBeDisabled();
  await expect(dialog.getByRole('checkbox', { name: 'Обложка' })).not.toBeChecked();
  await dialog.getByRole('checkbox', { name: 'Название' }).check();
  await expect(dialog.getByRole('button', { name: 'Применить теги' })).toBeEnabled();
});

test('track editor offers missing-specific actions, preserves unsaved input during search and undo', async ({
  page,
  request,
}) => {
  await page.setViewportSize({ width: 1366, height: 768 });
  await control(request, 'incomplete=1');
  await openLibrary(page);

  const openEditor = async (trackId: string) => {
    const searchValue = trackId === 't1' ? 'Ночной трамвай' : trackId === 't2' ? 'Тихий сигнал' : 'Белый шум моря';
    await page.getByLabel('Поиск по медиатеке').fill(searchValue);
    await expect(page.locator(`tr[data-track-id="${trackId}"]`)).toBeVisible();
    await page.locator(`tr[data-track-id="${trackId}"] .col-menu .icon-btn`).click();
    await page.getByRole('menuitem', { name: 'Изменить трек' }).click();
    return page.getByRole('dialog', { name: 'Изменить трек' });
  };

  // t1: отсутствует исполнитель, обложка есть -> «Найти теги».
  let editor = await openEditor('t1');
  await expect(editor.getByRole('button', { name: 'Найти теги' })).toBeVisible();
  await shot(page, 'track-editor-enrich-1366.png');
  await editor.getByRole('button', { name: 'Отмена' }).click();

  // t2: отсутствует обложка -> «Найти обложку».
  editor = await openEditor('t2');
  await expect(editor.getByRole('button', { name: 'Найти обложку' })).toBeVisible();
  await editor.getByRole('button', { name: 'Отмена' }).click();

  // t5: отсутствуют теги и обложка -> «Найти теги и обложку».
  editor = await openEditor('t5');
  await expect(editor.getByRole('button', { name: 'Найти теги и обложку' })).toBeVisible();
  const titleInput = editor.getByLabel('Название', { exact: true });
  await titleInput.fill('Мой несохранённый черновик');
  await editor.getByRole('button', { name: 'Найти теги и обложку' }).click();
  const enrichDialog = page.getByRole('dialog', { name: 'Теги и обложка' });
  await expect(enrichDialog).toBeVisible();
  await expect(enrichDialog.getByText('Ищем…')).toBeVisible();
  await expect(enrichDialog.getByText('Найдено', { exact: true }).first()).toBeVisible();
  await expect(page.getByRole('dialog')).toHaveCount(1);
  // Закрытие сравнения возвращает к редактору, черновик не потерян.
  await page.keyboard.press('Escape');
  await expect(page.getByRole('dialog', { name: 'Изменить трек' })).toBeVisible();
  await expect(page.getByLabel('Название', { exact: true })).toHaveValue('Мой несохранённый черновик');
  await page.getByRole('dialog', { name: 'Изменить трек' }).getByRole('button', { name: 'Отмена' }).click();

  // Автоматически применённое изменение можно вернуть, редактирование не перезаписывается.
  await control(request, 'undo=t1');
  editor = await openEditor('t1');
  await expect(editor.getByRole('button', { name: 'Вернуть как было' })).toBeVisible();
  const draftTitle = editor.getByLabel('Название', { exact: true });
  await draftTitle.fill('Ручная правка');
  await editor.getByRole('button', { name: 'Вернуть как было' }).click();
  await expect(editor.getByText('Изменение отменено')).toBeVisible();
  await expect(draftTitle).toHaveValue('Ручная правка');
  await expect(editor.getByRole('button', { name: 'Вернуть как было' })).toHaveCount(0);
});

test('search states, explicit refine search without per-keystroke requests and retry after provider error', async ({
  page,
  request,
}) => {
  await page.setViewportSize({ width: 1366, height: 768 });
  await control(request, 'incomplete=both&global=no_key&search=no_match&search_delay_ms=0');
  await openLibrary(page);
  await page.getByLabel('Поиск по медиатеке').fill('Белый шум моря');
  await page.locator('tr[data-track-id="t5"] .col-menu .icon-btn').click();
  await page.getByRole('menuitem', { name: 'Изменить трек' }).click();
  const editor = page.getByRole('dialog', { name: 'Изменить трек' });
  await editor.getByRole('button', { name: 'Найти теги и обложку' }).click();
  const dialog = page.getByRole('dialog', { name: 'Теги и обложка' });
  await expect(dialog.getByText('Ничего не найдено')).toBeVisible();
  await expect(dialog.getByText('Распознавание по аудио недоступно')).toBeVisible();
  const refine = dialog.locator('.enrich-refine');
  await expect(refine).toHaveAttribute('open', '');

  await control(request, 'search=proposal&search_delay_ms=0');
  const searchRequests: string[] = [];
  page.on('request', (req) => {
    if (req.method() === 'POST' && req.url().includes('/enrichment/search')) {
      searchRequests.push(req.postData() ?? '');
    }
  });
  const titleField = refine.getByLabel('Название');
  await titleField.fill('');
  await titleField.pressSequentially('Уточнённое название', { delay: 15 });
  await page.waitForTimeout(350);
  expect(searchRequests).toHaveLength(0);
  await refine.getByRole('button', { name: 'Искать' }).click();
  await expect(dialog.getByText('Сейчас', { exact: true }).first()).toBeVisible();
  await expect(dialog.getByText('Уточнённое название')).toBeVisible();
  expect(searchRequests).toHaveLength(1);
  expect(JSON.parse(searchRequests[0] || '{}')).toMatchObject({ title: 'Уточнённое название' });
  await page.keyboard.press('Escape');
  await expect(editor).toBeVisible();
  await editor.getByRole('button', { name: 'Отмена' }).click();

  // Ошибка источника: короткое состояние с повтором без тостов и без требования ключа.
  await control(request, 'clear=1&search=error&search_delay_ms=0');
  await page.getByLabel('Поиск по медиатеке').fill('Тихий сигнал');
  await page.locator('tr[data-track-id="t2"] .col-menu .icon-btn').click();
  await page.getByRole('menuitem', { name: 'Изменить трек' }).click();
  const editor2 = page.getByRole('dialog', { name: 'Изменить трек' });
  await editor2.getByRole('button', { name: 'Найти обложку' }).click();
  const dialog2 = page.getByRole('dialog', { name: 'Теги и обложка' });
  await expect(dialog2.getByText('Источник временно недоступен.')).toBeVisible();
  await expect(dialog2.getByText(/нужен ключ|зарегистрируйтесь/i)).toHaveCount(0);
  await expect(page.locator('.toast')).toHaveCount(0);
  await control(request, 'search=proposal&search_delay_ms=0');
  await dialog2.getByRole('button', { name: 'Повторить' }).click();
  await expect(dialog2.getByText('Найдено', { exact: true }).first()).toBeVisible();
  await page.keyboard.press('Escape');
  await expect(editor2).toBeVisible();
});

test('station and platform enrichment settings expose honest statuses and masked keys', async ({
  page,
  request,
}) => {
  const writes: string[] = [];
  page.on('request', (req) => {
    if (req.method() !== 'GET' && req.url().includes('/enrichment')) {
      writes.push(req.url());
    }
  });
  await page.setViewportSize({ width: 1366, height: 768 });
  await page.goto('/admin/stations/vanilla-dream/settings');

  const stationCard = page.locator('.enrich-settings-card').filter({
    has: page.getByRole('heading', { name: 'Теги и обложки' }),
  });
  await expect(stationCard).toBeVisible();
  await expect(stationCard.getByText('Общий ключ подключён', { exact: true })).toBeVisible();
  await expect(
    stationCard.getByRole('checkbox', { name: /Автоматический поиск/ }),
  ).toBeChecked();
  await stationCard.scrollIntoViewIfNeeded();
  await shot(page, 'settings-station-enrichment-1366.png');
  await stationCard.getByRole('checkbox', { name: /Автоматический поиск/ }).click();
  await stationCard.getByRole('button', { name: 'Сохранить теги и обложки', exact: true }).click();
  await expect(stationCard.locator('.save-state')).toContainText('Сохранено');

  const details = stationCard.locator('.enrich-own-key');
  await details.locator('summary').click();
  await expect(details.getByRole('link', { name: /Получить ключ/ })).toHaveAttribute(
    'href',
    'https://acoustid.org/api-key',
  );
  await expect(details.getByText(/аудиофайл не отправляется/)).toBeVisible();
  await details.getByLabel('Ключ AcoustID').fill('station-secret-key');
  await details.getByRole('button', { name: 'Сохранить ключ' }).click();
  await expect(details.getByText('Свой ключ', { exact: true }).first()).toBeVisible();
  await expect(details.getByText('••••••••••••••••••••••••')).toBeVisible();
  await expect(stationCard).not.toContainText('station-secret-key');
  await details.getByRole('button', { name: 'Заменить' }).click();
  await details.getByRole('button', { name: 'Отмена' }).click();
  await details.getByRole('button', { name: 'Удалить' }).click();
  await expect(details.getByText('Не подключён', { exact: true })).toBeVisible();
  // Удаление своего ключа автоматически возвращает наследование общего.
  await expect(stationCard.getByText('Общий ключ подключён', { exact: true })).toBeVisible();

  // Статусы станции при отключенном наследовании и без общего ключа.
  await control(request, 'global=disabled');
  await page.reload();
  await expect(stationCard.getByText('Не подключён', { exact: true }).first()).toBeVisible();
  await expect(
    stationCard.getByText('Наследование общего ключа отключено платформой', { exact: true }),
  ).toBeVisible();
  await control(request, 'global=no_key');
  await page.reload();
  await expect(stationCard.getByText('Не подключён', { exact: true }).first()).toBeVisible();
  await expect(
    stationCard.getByText('Общий ключ не настроен платформой', { exact: true }),
  ).toBeVisible();
  await expect(stationCard).not.toContainText('режим не подтверждён');

  // Платформа (владелец): группа в существующей вкладке, статусы, ключ, выключатели.
  await control(request, 'global=available');
  await page.goto('/admin/settings/platform');
  const platformCard = page.locator('.enrich-settings-card').filter({
    has: page.getByRole('heading', { name: 'Поиск тегов и обложек' }),
  });
  await expect(platformCard).toBeVisible();
  await expect(platformCard.getByText('Ключ приложения: Настроен')).toBeVisible();
  await expect(platformCard.getByText('Общий ключ подключён', { exact: true })).toBeVisible();
  await platformCard.scrollIntoViewIfNeeded();
  await shot(page, 'settings-platform-enrichment-1366.png');
  await platformCard.getByRole('checkbox', { name: /Автоматический поиск/ }).click();
  await platformCard.getByRole('button', { name: 'Сохранить поиск', exact: true }).click();
  await expect(platformCard.locator('.save-state')).toContainText('Сохранено');
  await expect(platformCard.getByText('Не подключён', { exact: true })).toBeVisible();
  await expect(platformCard.getByText('Автоматический поиск отключён', { exact: true })).toBeVisible();

  await platformCard.getByRole('button', { name: 'Заменить' }).click();
  const globalInput = platformCard.getByLabel('Общий ключ AcoustID');
  await globalInput.fill('platform-secret-key');
  await platformCard.getByRole('button', { name: 'Заменить ключ' }).click();
  await expect(platformCard.locator('.enrich-key-mask')).toBeVisible();
  await expect(platformCard).not.toContainText('platform-secret-key');
  await platformCard.getByRole('button', { name: 'Удалить' }).click();
  await expect(platformCard.getByText('Общий ключ не настроен', { exact: true })).toBeVisible();

  await control(request, 'global=disabled');
  await page.reload();
  await expect(platformCard.getByText('Не подключён', { exact: true })).toBeVisible();
  await expect(
    platformCard.getByText('Наследование общего ключа выключено', { exact: true }),
  ).toBeVisible();
  await control(request, 'global=no_appkey');
  await page.reload();
  await expect(platformCard.getByText('Ключ приложения: Не настроен')).toBeVisible();
  await expect(
    platformCard.getByRole('checkbox', { name: /Распознавание по аудио/ }),
  ).toBeDisabled();
  await expect(platformCard).not.toContainText('режим не подтверждён');
  expect(writes.length).toBeGreaterThan(0);
});

test('settings cards stay compact and readable on mobile', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto('/admin/stations/vanilla-dream/settings');
  const stationCard = page.locator('.enrich-settings-card').filter({
    has: page.getByRole('heading', { name: 'Теги и обложки' }),
  });
  await expect(stationCard).toBeVisible();
  expect(
    await page.evaluate(
      () => document.documentElement.scrollWidth <= document.documentElement.clientWidth + 1,
    ),
  ).toBe(true);
  await stationCard.scrollIntoViewIfNeeded();
  await shot(page, 'settings-station-mobile-390.png');

  await page.goto('/admin/settings/platform');
  const platformCard = page.locator('.enrich-settings-card').filter({
    has: page.getByRole('heading', { name: 'Поиск тегов и обложек' }),
  });
  await expect(platformCard).toBeVisible();
  expect(
    await page.evaluate(
      () => document.documentElement.scrollWidth <= document.documentElement.clientWidth + 1,
    ),
  ).toBe(true);
  await platformCard.scrollIntoViewIfNeeded();
  await shot(page, 'settings-platform-mobile-390.png');

  await page.setViewportSize({ width: 320, height: 640 });
  await expect(platformCard).toBeVisible();
  await platformCard.scrollIntoViewIfNeeded();
  expect(
    await page.evaluate(
      () => document.documentElement.scrollWidth <= document.documentElement.clientWidth + 1,
    ),
  ).toBe(true);
  await shot(page, 'settings-platform-mobile-320.png');
});

test('responsive dialog, mobile hit area, keyboard focus and visual evidence', async ({
  page,
  request,
}) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await openLibrary(page);
  const plainRowBox = await page.locator('.track-table tbody tr').first().boundingBox();
  await control(request, 'seed=1');
  await page.reload();
  await page.locator('.library-filter').click();
  await expect(page.locator('.track-table tbody tr')).toHaveCount(3);
  const rowT1 = page.locator('tr[data-track-id="t1"]');
  const rowBox = await rowT1.boundingBox();
  expect(Math.abs((rowBox?.height ?? 0) - (plainRowBox?.height ?? 0))).toBeLessThanOrEqual(1);
  const icon = rowT1.locator('.track-enrich-btn');
  const box = await icon.boundingBox();
  expect(box?.width).toBeGreaterThanOrEqual(44);
  expect(box?.height).toBeGreaterThanOrEqual(44);
  await shot(page, 'library-mobile-390.png');

  await icon.focus();
  await page.keyboard.press('Enter');
  const dialog = page.getByRole('dialog', { name: 'Теги и обложка' });
  await expect(dialog).toBeVisible();
  await expect(dialog.getByRole('button', { name: 'Оставить как есть' })).toBeVisible();
  // На мобильном подписи «Сейчас»/«Найдено» видимы и доступны скринридеру.
  const mobileLabels = dialog.locator('.enrich-mobile-label');
  await expect(mobileLabels.first()).toBeVisible();
  await expect(mobileLabels.first()).not.toHaveAttribute('aria-hidden', 'true');
  await expect(mobileLabels.filter({ hasText: 'Сейчас' }).first()).toBeVisible();
  await expect(mobileLabels.filter({ hasText: 'Найдено' }).first()).toBeVisible();
  await expect(dialog.locator('.enrich-grid__head').first()).toBeHidden();
  const coverCells = dialog.locator('.enrich-grid__cell--cover');
  await expect(coverCells.nth(0)).toContainText('Сейчас');
  await expect(coverCells.nth(1)).toContainText('Найдено');
  const overflow = await dialog.locator('.modal__body').evaluate((el) => el.scrollWidth > el.clientWidth + 1);
  expect(overflow).toBe(false);
  const pageOverflow = await page.evaluate(
    () => document.documentElement.scrollWidth > document.documentElement.clientWidth + 1,
  );
  expect(pageOverflow).toBe(false);
  await shot(page, 'comparison-mobile-390.png');

  // Фокус заперт в окне, Escape закрывает и возвращает фокус на отметку.
  for (let index = 0; index < 8; index += 1) {
    await page.keyboard.press('Tab');
    const inside = await page.evaluate(() => {
      const panel = document.querySelector('.modal__panel');
      return Boolean(panel && document.activeElement && panel.contains(document.activeElement));
    });
    expect(inside).toBe(true);
  }
  await page.keyboard.press('Escape');
  await expect(dialog).toHaveCount(0);
  await expect(icon).toBeFocused();

  // Узкие ширины и 200% zoom: без горизонтального скролла.
  for (const viewport of [
    { width: 320, height: 640, name: 'mobile-320' },
    { width: 768, height: 1024, name: 'tablet-768' },
    { width: 844, height: 390, name: 'landscape-844x390' },
    { width: 683, height: 384, name: 'zoom-200' },
  ]) {
    await page.setViewportSize({ width: viewport.width, height: viewport.height });
    await icon.click();
    await expect(dialog).toBeVisible();
    const bodyOverflow = await dialog.locator('.modal__body').evaluate((el) => el.scrollWidth > el.clientWidth + 1);
    expect(bodyOverflow).toBe(false);
    const docOverflow = await page.evaluate(
      () => document.documentElement.scrollWidth > document.documentElement.clientWidth + 1,
    );
    expect(docOverflow).toBe(false);
    const footerBox = await dialog.locator('.modal__footer').boundingBox();
    expect(footerBox).not.toBeNull();
    if (footerBox) {
      expect(footerBox.y + footerBox.height).toBeLessThanOrEqual(viewport.height + 1);
    }
    await shot(page, `comparison-${viewport.name}.png`);
    await page.keyboard.press('Escape');
    await expect(dialog).toHaveCount(0);
  }

  // После применения отметка исчезает, фокус уходит на разумного соседа.
  await page.setViewportSize({ width: 1366, height: 768 });
  await icon.click();
  await expect(dialog).toBeVisible();
  await dialog.getByRole('checkbox', { name: 'Название' }).check();
  await dialog.getByRole('button', { name: 'Применить теги' }).click();
  await expect(dialog).toHaveCount(0);
  await expect(rowT1.locator('.track-enrich-btn')).toHaveCount(0);
  const focusState = await page.evaluate(() => {
    const active = document.activeElement as HTMLElement | null;
    const row = document.querySelector('tr[data-track-id="t1"]');
    const filter = document.querySelector('.library-filter');
    const search = document.querySelector('.toolbar .search-field input');
    return {
      notBody: Boolean(active && active !== document.body),
      insideRow: Boolean(row && active && row.contains(active)),
      fallback: Boolean(active && (active === filter || active === search)),
    };
  });
  expect(focusState.notBody).toBe(true);
  expect(focusState.insideRow || focusState.fallback).toBe(true);
  await dismissToasts(page);
  await shot(page, 'library-resolved-1366.png');
});

test('focus after proposal loads moves to safe control, never to reject; trap and return hold', async ({
  page,
  request,
}) => {
  await page.setViewportSize({ width: 1366, height: 768 });
  await control(request, 'seed=1');
  await openLibrary(page);
  await page.locator('.library-filter').click();
  await expect(page.locator('.track-table tbody tr')).toHaveCount(3);
  const rowT1 = page.locator('tr[data-track-id="t1"]');
  const icon = rowT1.locator('.track-enrich-btn');
  let release!: () => void;
  const hold = new Promise<void>((resolve) => {
    release = resolve;
  });
  await page.route(
    '**/api/admin/stations/vanilla-dream/tracks/t1/enrichment',
    async (route) => {
      if (route.request().method() === 'GET') {
        await hold;
        await route.continue();
        return;
      }
      await route.continue();
    },
  );
  try {
    await icon.click();
    const dialog = page.getByRole('dialog', { name: 'Теги и обложка' });
    await expect(dialog).toBeVisible();
    await expect(dialog.getByText('Загружаем варианты…')).toBeVisible();
    const loadingFocus = await page.evaluate(() => {
      const active = document.activeElement as HTMLElement | null;
      const panel = document.querySelector('.modal__panel');
      return {
        inside: Boolean(panel && active && panel.contains(active)),
        reject: Boolean(active?.closest('[data-enrich-action="reject"]')),
        close: Boolean(active?.closest('[data-enrich-action="close"]')),
      };
    });
    expect(loadingFocus.inside).toBe(true);
    expect(loadingFocus.reject).toBe(false);
    expect(loadingFocus.close).toBe(true);

    release();
    await expect(dialog.getByText('Вариант 1 из 3')).toBeVisible();
    await expect(dialog.getByText('Загружаем варианты…')).toHaveCount(0);
    const tagsCheckbox = dialog.getByRole('checkbox', { name: 'Теги' });
    await expect(tagsCheckbox).toBeFocused();
    const loadedFocus = await page.evaluate(() => {
      const active = document.activeElement as HTMLElement | null;
      return {
        reject: Boolean(active?.closest('[data-enrich-action="reject"]')),
        text: active?.closest('label')?.textContent?.trim() ?? active?.textContent?.trim() ?? '',
      };
    });
    expect(loadedFocus.reject).toBe(false);
    expect(loadedFocus.text).not.toContain('Оставить как есть');

    for (let index = 0; index < 10; index += 1) {
      await page.keyboard.press('Tab');
      const inside = await page.evaluate(() => {
        const panel = document.querySelector('.modal__panel');
        const active = document.activeElement;
        return Boolean(panel && active && panel.contains(active));
      });
      expect(inside).toBe(true);
    }
    await page.keyboard.press('Escape');
    await expect(dialog).toHaveCount(0);
    await expect(icon).toBeFocused();
  } finally {
    release();
    await page.unroute('**/api/admin/stations/vanilla-dream/tracks/t1/enrichment');
  }
});

test('long Japanese/Cyrillic labels, mobile 320 truncation before icon and missing cover placeholders', async ({
  page,
  request,
}) => {
  await control(request, 'seed=1&long=1');
  await page.setViewportSize({ width: 320, height: 640 });
  await openLibrary(page);
  await page.locator('.library-filter').click();
  await expect(page.locator('.track-table tbody tr')).toHaveCount(3);
  const rowT1 = page.locator('tr[data-track-id="t1"]');
  const icon = rowT1.locator('.track-enrich-btn');
  const box = await icon.boundingBox();
  expect(box?.width).toBeGreaterThanOrEqual(44);
  expect(box?.height).toBeGreaterThanOrEqual(44);
  await expect(rowT1.locator('.track-cell__sub')).toBeVisible();
  const geometry = await page.evaluate(() => {
    const row = document.querySelector('tr[data-track-id="t1"]');
    const sub = row?.querySelector<HTMLElement>('.track-cell__sub');
    const title = row?.querySelector<HTMLElement>('.track-cell__title');
    const button = row?.querySelector<HTMLElement>('.track-enrich-btn');
    if (!sub || !title || !button) return null;
    const subRect = sub.getBoundingClientRect();
    const titleRect = title.getBoundingClientRect();
    const iconRect = button.getBoundingClientRect();
    const style = getComputedStyle(sub);
    return {
      subRight: subRect.right,
      titleRight: titleRect.right,
      iconLeft: iconRect.left,
      subOverflow: sub.scrollWidth > sub.clientWidth,
      textOverflow: style.textOverflow,
      whiteSpace: style.whiteSpace,
      titleTruncated: title.scrollWidth > title.clientWidth,
    };
  });
  expect(geometry).not.toBeNull();
  expect(geometry!.subRight).toBeLessThanOrEqual(geometry!.iconLeft + 1);
  expect(geometry!.titleRight).toBeLessThanOrEqual(geometry!.iconLeft + 1);
  expect(geometry!.subOverflow).toBe(true);
  expect(geometry!.titleTruncated).toBe(true);
  expect(geometry!.textOverflow).toBe('ellipsis');
  expect(geometry!.whiteSpace).toBe('nowrap');
  expect(
    await page.evaluate(
      () => document.documentElement.scrollWidth <= document.documentElement.clientWidth + 1,
    ),
  ).toBe(true);
  await shot(page, 'library-mobile-320-long.png');

  await page.setViewportSize({ width: 1366, height: 768 });
  await icon.click();
  const dialog = page.getByRole('dialog', { name: 'Теги и обложка' });
  await expect(dialog.getByText('Вариант 1 из 3')).toBeVisible();
  await expect(dialog.getByText(/失焦/).first()).toBeVisible();
  await expect(dialog.getByRole('checkbox', { name: 'Теги' })).toBeFocused();
  expect(
    await dialog.locator('.modal__body').evaluate((el) => el.scrollWidth > el.clientWidth + 1),
  ).toBe(false);
  expect(
    await page.evaluate(
      () => document.documentElement.scrollWidth <= document.documentElement.clientWidth + 1,
    ),
  ).toBe(true);
  await shot(page, 'comparison-long-labels-1366.png');
  await page.keyboard.press('Escape');
  await expect(dialog).toHaveCount(0);

  // Отсутствующая обложка: одинаковые placeholder-квадраты «Сейчас» и «Найдено».
  await page.locator('tr[data-track-id="t3"] .track-enrich-btn').click();
  const missingDialog = page.getByRole('dialog', { name: 'Теги и обложка' });
  await expect(missingDialog.getByText('Сейчас', { exact: true }).first()).toBeVisible();
  const placeholders = missingDialog.locator(
    '.enrich-grid .enrich-cover .cover[data-empty="true"]',
  );
  await expect(placeholders).toHaveCount(2);
  await expect(missingDialog.locator('.enrich-grid .enrich-cover img')).toHaveCount(0);
  const covers = missingDialog.locator('.enrich-grid .enrich-cover');
  const firstCover = await covers.nth(0).boundingBox();
  const secondCover = await covers.nth(1).boundingBox();
  expect(Math.abs((firstCover?.width ?? 0) - (secondCover?.width ?? 0))).toBeLessThanOrEqual(1);
  expect(Math.abs((firstCover?.width ?? 0) - (firstCover?.height ?? 0))).toBeLessThanOrEqual(1);
  await shot(page, 'comparison-missing-cover-1366.png');
});

test('desktop wider viewports visual evidence', async ({ page, request }) => {
  await control(request, 'seed=1');
  await openLibrary(page);
  await page.locator('.library-filter').click();
  await expect(page.locator('.track-table tbody tr')).toHaveCount(3);
  for (const viewport of [
    { width: 1920, height: 1080, name: 'desktop-1920' },
    { width: 1366, height: 768, name: 'desktop-1366' },
    { width: 1024, height: 768, name: 'desktop-1024' },
  ]) {
    await page.setViewportSize({ width: viewport.width, height: viewport.height });
    await page.locator('tr[data-track-id="t1"] .track-enrich-btn').click();
    const dialog = page.getByRole('dialog', { name: 'Теги и обложка' });
    await expect(dialog).toBeVisible();
    await shot(page, `comparison-${viewport.name}.png`);
    await page.keyboard.press('Escape');
    await expect(dialog).toHaveCount(0);
  }
});
