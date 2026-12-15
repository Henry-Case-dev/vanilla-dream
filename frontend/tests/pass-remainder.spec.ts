import { test, expect } from '@playwright/test';
import type { Page } from '@playwright/test';

const BASE = 'http://127.0.0.1:4199';

async function reset(page: Page): Promise<void> {
  await page.request.get(`${BASE}/api/mock/reset`);
  await page.request.get(`${BASE}/api/mock/program?playlist=p1&mode=playlist`);
  await page.request.get(`${BASE}/api/mock/station?desired=playing`);
  await page.request.get(
    `${BASE}/api/mock/runtime?audio=1&recovery_pending=0&recovery_blocked=0&source_has_tracks=1`,
  );
  await page.request.get(`${BASE}/api/mock/remainder?reset=1`);
}

function trackRemainderRequests(page: Page): Array<{ offset: number; limit: number }> {
  const requests: Array<{ offset: number; limit: number }> = [];
  page.on('request', (request) => {
    const url = new URL(request.url());
    if (request.method() !== 'GET' || url.pathname !== '/api/admin/stations/vanilla-dream/queue/remainder') return;
    requests.push({
      offset: Number(url.searchParams.get('offset') || 0),
      limit: Number(url.searchParams.get('limit') || 0),
    });
  });
  return requests;
}

test.describe.configure({ mode: 'serial' });

test.beforeEach(async ({ context, request }) => {
  await request.get(`${BASE}/api/mock/reset`);
  await context.clearCookies();
  await context.addCookies([{ name: 'mock_session', value: '1', url: BASE }]);
});

test('collapsed remainder line expands into a paginated read-only list without shuffle', async ({
  page,
}) => {
  await reset(page);
  const mutations: string[] = [];
  page.on('request', (request) => {
    if (request.method() === 'GET') return;
    mutations.push(`${request.method()} ${new URL(request.url()).pathname}`);
  });
  await page.goto('/admin');

  const line = page.locator('.pass-remainder__toggle');
  await expect(line).toBeVisible();
  await expect(line).toContainText('Ещё 70 треков в текущем проходе');
  await expect(line).toContainText('Показать все');

  await line.click();
  await expect(page.locator('.pass-remainder__title')).toHaveText('Остаток прохода');
  const rows = page.locator('.pass-remainder__row');
  await expect(rows).toHaveCount(40);
  await expect(page.locator('.pass-remainder__count')).toHaveText('Показано 40 из 70');
  // Read-only: the remainder rows expose no move/remove controls.
  await expect(rows.first().getByRole('button')).toHaveCount(0);
  // Expanding is a read-only GET: no one-shot shuffle or queue mutation.
  expect(mutations).not.toContain('POST /api/admin/stations/vanilla-dream/queue/shuffle');

  await page.getByRole('button', { name: 'Показать ещё' }).click();
  await expect(rows).toHaveCount(70);
  await expect(page.locator('.pass-remainder__count')).toHaveText('70 треков');
  await expect(page.locator('.pass-remainder__complete')).toContainText(
    'Показано все 70 треков',
  );
  await expect(page.getByRole('button', { name: 'Показать ещё' })).toHaveCount(0);

  await page.getByRole('button', { name: 'Свернуть' }).click();
  await expect(page.locator('.pass-remainder__title')).toHaveCount(0);
  await expect(page.locator('.pass-remainder__toggle')).toBeVisible();
  expect(mutations).not.toContain('POST /api/admin/stations/vanilla-dream/queue/shuffle');
});

test('pagination walks increasing offsets and loads all 240 rows without truncation', async ({
  page,
}) => {
  await reset(page);
  const requests = trackRemainderRequests(page);
  await page.request.get(`${BASE}/api/mock/remainder?count=240`);
  await page.goto('/admin');

  await expect(page.locator('.pass-remainder__toggle')).toContainText('Ещё 240 треков');
  await page.locator('.pass-remainder__toggle').click();
  const rows = page.locator('.pass-remainder__row');
  await expect(rows).toHaveCount(40);
  await expect(page.locator('.pass-remainder__count')).toHaveText('Показано 40 из 240');

  for (const expected of [80, 120, 160, 200, 240]) {
    await page.getByRole('button', { name: 'Показать ещё' }).click();
    await expect(rows).toHaveCount(expected);
  }
  await expect(page.locator('.pass-remainder__count')).toHaveText('240 треков');
  await expect(page.locator('.pass-remainder__complete')).toContainText(
    'Показано все 240 треков',
  );
  await expect(page.getByRole('button', { name: 'Показать ещё' })).toHaveCount(0);

  const titles = await rows.locator('.pass-remainder__track-title').allTextContents();
  expect(new Set(titles).size).toBe(240);

  // Every page request advances by the loaded count and never exceeds the
  // backend's 200-row cap; no page re-requests offset 0 after the first.
  const offsets = requests.map((item) => item.offset);
  for (const expected of [0, 40, 80, 120, 160, 200]) {
    expect(offsets).toContain(expected);
  }
  expect(requests.every((item) => item.limit <= 200)).toBe(true);
  expect(requests.some((item) => item.offset === 0 && item.limit > 200)).toBe(false);
});

test('a failed page keeps loaded rows and offers retry without silent truncation', async ({
  page,
}) => {
  await reset(page);
  await page.request.get(`${BASE}/api/mock/remainder?count=240&fail_at=40`);
  await page.goto('/admin');
  await page.locator('.pass-remainder__toggle').click();

  const rows = page.locator('.pass-remainder__row');
  await expect(rows).toHaveCount(40);
  await expect(page.locator('.pass-remainder__count')).toHaveText('Показано 40 из 240');

  await page.getByRole('button', { name: 'Показать ещё' }).click();
  await expect(page.locator('.pass-remainder__error')).toContainText(
    'Не удалось загрузить часть остатка',
  );
  // The already loaded rows are preserved and the control is not hidden.
  await expect(rows).toHaveCount(40);
  await expect(page.locator('.pass-remainder__count')).toHaveText('Показано 40 из 240');
  const retry = page.getByRole('button', { name: 'Повторить' });
  await expect(retry).toBeVisible();

  await retry.click();
  await expect(rows).toHaveCount(80);
  await expect(page.locator('.pass-remainder__count')).toHaveText('Показано 80 из 240');
  await expect(page.locator('.pass-remainder__error')).toHaveCount(0);
  await expect(page.getByRole('button', { name: 'Показать ещё' })).toBeVisible();
});

test('the remainder viewport is keyboard focusable and scrollable', async ({ page }) => {
  await reset(page);
  await page.goto('/admin');
  await page.locator('.pass-remainder__toggle').click();

  const viewport = page.locator('.pass-remainder__viewport');
  await expect(viewport).toBeVisible();
  await expect(viewport).toHaveAttribute('tabindex', '0');
  await expect(viewport).toHaveAttribute('role', 'region');
  await expect(viewport).toHaveAttribute(
    'aria-label',
    /Остаток прохода: показано 40 из 70/,
  );
  expect(await viewport.evaluate((element) => element.scrollTop)).toBe(0);

  await viewport.focus();
  await expect(viewport).toBeFocused();
  await page.keyboard.press('PageDown');
  await expect
    .poll(async () => viewport.evaluate((element) => element.scrollTop))
    .toBeGreaterThan(0);

  await page.keyboard.press('End');
  await expect
    .poll(async () => viewport.evaluate((element) => element.scrollTop))
    .toBeGreaterThan(0);
});

test('repeat one marks the ordinary remainder as after the repeat', async ({ page }) => {
  await reset(page);
  const remainderRevision = await page.request.get(
    `${BASE}/api/admin/stations/vanilla-dream/station/state`,
  );
  const remainderState = (await remainderRevision.json()) as { state_revision: number };
  await page.request.patch(`${BASE}/api/admin/stations/vanilla-dream/playlists/p1`, {
    data: { repeat_mode: 'one', state_revision: remainderState.state_revision },
  });
  await page.request.get(`${BASE}/api/mock/program?playlist=p1&mode=playlist`);
  await page.goto('/admin');

  await page.locator('.pass-remainder__toggle').click();
  await expect(page.locator('.pass-remainder__note')).toContainText(
    'После выхода из повтора трека',
  );
  await expect(page.getByRole('button', { name: 'Перемешать' })).toBeDisabled();
});

test('remainder count and items refresh live without losing expansion or scroll', async ({
  page,
}) => {
  await reset(page);
  await page.goto('/admin');
  await page.locator('.pass-remainder__toggle').click();
  const viewport = page.locator('.pass-remainder__viewport');
  await expect(viewport).toBeVisible();
  await expect(page.locator('.pass-remainder__row')).toHaveCount(40);

  await viewport.evaluate((element) => {
    element.scrollTop = 240;
    element.dispatchEvent(new Event('scroll'));
  });
  const scrollBefore = await viewport.evaluate((element) => element.scrollTop);
  expect(scrollBefore).toBeGreaterThan(0);

  // Simulate a membership change that adds two tracks to the actual pass.
  await page.request.get(`${BASE}/api/mock/remainder?append=t91,t92`);
  await expect(page.locator('.pass-remainder__count')).toContainText('Показано 40 из 72', {
    timeout: 12_000,
  });
  await expect(page.locator('.pass-remainder__title')).toHaveText('Остаток прохода');
  await expect
    .poll(async () => viewport.evaluate((element) => element.scrollTop), { timeout: 12_000 })
    .toBe(scrollBefore);
});

test('a new upload updates the library counter without dropping the active filter', async ({
  page,
}) => {
  await reset(page);
  await page.goto('/admin/stations/vanilla-dream/library');
  const search = page.getByLabel('Поиск по медиатеке');
  await search.fill('Тихий сигнал');
  await expect(page.locator('.track-table tbody tr')).toHaveCount(1);
  await expect(page.locator('.page-header__subtitle')).toContainText('120 треков');

  await page.getByRole('button', { name: 'Загрузить', exact: true }).click();
  const dialog = page.getByRole('dialog', { name: 'Загрузка музыки' });
  await dialog.getByLabel('Выбрать аудиофайлы для загрузки').setInputFiles({
    name: 'fresh filter.mp3',
    mimeType: 'audio/mpeg',
    buffer: Buffer.from('audio-fresh'),
  });
  await expect(dialog.getByText('Добавлено: 1')).toBeVisible({ timeout: 20_000 });
  await dialog.getByRole('button', { name: 'Закрыть' }).click();
  await expect(dialog).toBeHidden();

  // Counter grows without F5; the active filter keeps showing only matches.
  await expect(page.locator('.page-header__subtitle')).toContainText('121 трек');
  await expect(page.locator('.track-table tbody tr')).toHaveCount(1);
  await expect(search).toHaveValue('Тихий сигнал');
});

test('a position that already started refreshes the queue with an honest note', async ({
  page,
}) => {
  await reset(page);
  await page.request.get(`${BASE}/api/mock/queue-race?on=1`);
  await page.goto('/admin');

  const future = page.locator('.queue-row:not(.queue-row--current)');
  await future.nth(1).getByRole('button', { name: 'Переместить выше' }).click();
  await expect(page.getByText('Трек уже в эфире')).toBeVisible();
  await expect(page.getByText('Позиция уже началась в эфире.')).toHaveCount(0);
  await expect(page.locator('.queue-row--current')).toBeVisible();
});

test('blocked recovery and silent audio are shown honestly, not as healthy air', async ({
  page,
}) => {
  await reset(page);
  await page.request.get(
    `${BASE}/api/mock/runtime?audio=0&recovery_pending=1&recovery_blocked=1`,
  );
  await page.goto('/admin');

  const pill = page.locator('.page-header__status .status-pill');
  await expect(pill).not.toHaveClass(/is-live/);
  await expect(pill).toContainText('Тишина в эфире');
  await expect(page.locator('.page-header__status')).toContainText(
    'Восстановление остановлено',
  );
  await expect(page.locator('.np-hero .eyebrow')).toHaveText('Тишина в эфире');
  await expect(page.getByText('Звук не подтверждён', { exact: true })).toBeVisible();

  await page.request.get(
    `${BASE}/api/mock/runtime?audio=1&recovery_pending=0&recovery_blocked=0`,
  );
  await expect(pill).toHaveClass(/is-live/, { timeout: 12_000 });
  await expect(page.locator('.np-hero .eyebrow')).toHaveText('Сейчас в эфире');
  await expect(page.locator('.page-header__status')).not.toContainText(
    'Восстановление остановлено',
  );
});

test('remainder and recovery fit desktop and mobile without console errors', async ({ page }) => {
  await reset(page);
  const consoleErrors: string[] = [];
  page.on('console', (message) => {
    if (message.type() === 'error') consoleErrors.push(message.text());
  });
  page.on('pageerror', (error) => consoleErrors.push(error.message));

  for (const viewport of [
    { width: 1920, height: 1080 },
    { width: 1366, height: 768 },
    { width: 390, height: 844 },
  ]) {
    await page.setViewportSize(viewport);
    await page.goto('/admin');
    await page.locator('.pass-remainder__toggle').click();
    await expect(page.locator('.pass-remainder__viewport')).toBeVisible();
    await expect(page.locator('.pass-remainder__row')).toHaveCount(40);
    const overflow = await page.evaluate(
      () => document.documentElement.scrollWidth - window.innerWidth,
    );
    expect(overflow).toBeLessThanOrEqual(1);
    // No QRNG labels leak outside Settings.
    await expect(page.getByText(/ANU|LfDR|квантов/i)).toHaveCount(0);
    await page.screenshot({
      path: `test-results/pass-remainder-${viewport.width}.png`,
      fullPage: true,
    });
  }

  expect(consoleErrors).toEqual([]);
});
