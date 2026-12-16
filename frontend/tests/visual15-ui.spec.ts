import { expect, test } from '@playwright/test';
import type { Locator, Page } from '@playwright/test';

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

async function reset(page: Page): Promise<void> {
  await page.request.get(`${BASE}/api/mock/reset`, { headers: COOKIE });
}

async function box(page: Page, selector: string) {
  return page.locator(selector).first().boundingBox();
}

async function contrastMetrics(locator: Locator) {
  return locator.evaluate((element) => {
    type Color = { r: number; g: number; b: number; a: number };
    const parse = (value: string): Color => {
      const match = value.match(/rgba?\(([^)]+)\)/);
      if (!match) return { r: 0, g: 0, b: 0, a: 1 };
      const parts = match[1]
        .split(/[,\s/]+/)
        .filter(Boolean)
        .map(Number);
      const alpha = parts.length > 3 ? parts[3] : 1;
      return {
        r: parts[0] ?? 0,
        g: parts[1] ?? 0,
        b: parts[2] ?? 0,
        a: Number.isFinite(alpha) ? alpha : 1,
      };
    };
    const composite = (top: Color, bottom: Color): Color => ({
      r: top.r * top.a + bottom.r * (1 - top.a),
      g: top.g * top.a + bottom.g * (1 - top.a),
      b: top.b * top.a + bottom.b * (1 - top.a),
      a: 1,
    });
    const backgroundFor = (node: Element): Color => {
      const layers: Color[] = [];
      for (let current: Element | null = node; current; current = current.parentElement) {
        const layer = parse(getComputedStyle(current).backgroundColor);
        if (layer.a > 0) layers.push(layer);
        if (layer.a >= 1) break;
      }
      let result: Color = { r: 255, g: 255, b: 255, a: 1 };
      for (let index = layers.length - 1; index >= 0; index -= 1) {
        result = composite(layers[index], result);
      }
      return result;
    };
    const luminance = ({ r, g, b }: Color) => {
      const channels = [r, g, b].map((channel) => {
        const normalized = channel / 255;
        return normalized <= 0.03928
          ? normalized / 12.92
          : ((normalized + 0.055) / 1.055) ** 2.4;
      });
      return 0.2126 * channels[0] + 0.7152 * channels[1] + 0.0722 * channels[2];
    };
    const ratio = (first: number, second: number) =>
      (Math.max(first, second) + 0.05) / (Math.min(first, second) + 0.05);
    const style = getComputedStyle(element);
    const foreground = parse(style.color);
    const background = backgroundFor(element);
    const effectiveForeground = composite(foreground, background);
    return {
      color: style.color,
      backgroundColor: style.backgroundColor,
      fontSize: Number.parseFloat(style.fontSize),
      fontWeight: Number(style.fontWeight),
      background,
      contrast: ratio(luminance(effectiveForeground), luminance(background)),
    };
  });
}

test.beforeEach(async ({ context }) => {
  await context.clearCookies();
  await context.addCookies([{ name: 'mock_session', value: '1', url: BASE }]);
});

test('overview preserves the 288px cover, quiet metrics, 60/40 panels, visible queue actions and links roles', async ({
  page,
}) => {
  const errors = collectErrors(page);
  await reset(page);
  await page.goto('/admin/stations/vanilla-dream');
  await expect(page.locator('.np-hero__title')).toBeVisible();

  for (const viewport of [
    { width: 1920, height: 1080 },
    { width: 1366, height: 768 },
  ]) {
    await page.setViewportSize(viewport);
    await expect(page.locator('.np-hero__cover')).toBeVisible();
    const cover = await box(page, '.np-hero__cover');
    const inner = await box(page, '.np-hero__cover .cover');
    const image = await box(page, '.np-hero__cover img');
    for (const rect of [cover, inner, image]) {
      expect(rect, `${viewport.width} cover`).not.toBeNull();
      expect(rect?.width ?? 0, `${viewport.width} cover width`).toBeGreaterThanOrEqual(288);
      expect(rect?.height ?? 0, `${viewport.width} cover height`).toBeGreaterThanOrEqual(288);
      expect(Math.abs((rect?.width ?? 0) - (rect?.height ?? 0))).toBeLessThan(1);
    }

    const queue = await box(page, '.queue-panel');
    const links = await box(page, '.links-panel');
    expect(queue && links).toBeTruthy();
    expect(Math.abs((queue?.y ?? 0) - (links?.y ?? 0))).toBeLessThan(1);
    const width = (queue?.width ?? 0) + (links?.width ?? 0) + 16;
    expect((queue?.width ?? 0) / width).toBeGreaterThan(0.57);
    expect((queue?.width ?? 0) / width).toBeLessThan(0.63);
  }

  // Three quiet columns on one surface, no icon cards.
  await expect(page.locator('.metrics .metric')).toHaveCount(3);
  await expect(page.locator('.metric__icon')).toHaveCount(0);
  await expect(page.locator('.metrics')).toContainText('Слушатели');
  await expect(page.locator('.metrics')).toContainText('Треков в медиатеке');
  await expect(page.locator('.metrics')).toContainText('Следующее переключение');
  const metricTops = await page
    .locator('.metric')
    .evaluateAll((nodes) => nodes.map((node) => Math.round(node.getBoundingClientRect().top)));
  expect(new Set(metricTops).size).toBe(1);

  // Source choice and mode are visibly separated.
  await expect(page.locator('.source-control')).toContainText('Плейлист');
  await expect(page.locator('.source-control')).toContainText('Режим');
  await expect(page.locator('.segmented').getByRole('button', { name: 'Плейлист' })).toBeVisible();
  await expect(page.locator('.segmented').getByRole('button', { name: 'Автоматически' })).toBeVisible();

  // Queue actions are readable without hover, >=24px, and keyboard reachable.
  const actions = page.locator('.queue-row:not(.queue-row--current) .queue-row__actions').first();
  await expect(actions).toHaveCSS('opacity', '1');
  const actionButton = actions.locator('.icon-btn').first();
  const actionBox = await actionButton.boundingBox();
  expect(actionBox?.width ?? 0).toBeGreaterThanOrEqual(28);
  expect(actionBox?.height ?? 0).toBeGreaterThanOrEqual(28);
  const timeStyle = await page
    .locator('.queue-row:not(.queue-row--current) .queue-row__time')
    .first()
    .evaluate((element) => {
      const style = getComputedStyle(element);
      return { display: style.display, fontSize: Number.parseFloat(style.fontSize) };
    });
  expect(timeStyle.display).not.toBe('none');
  expect(timeStyle.fontSize).toBeGreaterThanOrEqual(11.5);

  let focusedQueueAction = false;
  for (let index = 0; index < 120; index += 1) {
    await page.keyboard.press('Tab');
    const label = await page.evaluate(
      () => document.activeElement?.getAttribute('aria-label') ?? '',
    );
    if (/Переместить выше|Поставить следующим|Убрать из очереди/.test(label)) {
      focusedQueueAction = true;
      break;
    }
  }
  expect(focusedQueueAction).toBe(true);
  await expect(page.locator(':focus')).toHaveCSS('outline-style', 'solid');

  // Links: primary first, other rows are dividers, copy and open are distinct.
  const firstRow = page.locator('.links-panel .link-row').first();
  await expect(firstRow).toHaveClass(/link-row--primary/);
  const nonPrimary = page.locator('.links-panel .link-row:not(.link-row--primary)').first();
  const nonPrimaryBg = await nonPrimary.evaluate(
    (element) => getComputedStyle(element).backgroundColor,
  );
  expect(nonPrimaryBg === 'rgba(0, 0, 0, 0)' || nonPrimaryBg === 'transparent').toBe(true);
  await expect(firstRow.locator('.copy-btn')).toHaveAttribute('aria-label', /Копировать/);
  await expect(firstRow.locator('.icon-btn')).toHaveAttribute(
    'aria-label',
    /Открыть .* в новой вкладке/,
  );

  // Cover 404 falls back to the saved square station logo without geometry changes.
  const beforeFallback = await box(page, '.np-hero__cover');
  await page.route('**/mock-cover.svg*', (route) => route.abort());
  await page.reload();
  await expect(page.locator('.np-hero__cover .cover__station-logo')).toBeVisible();
  const fallback = await box(page, '.np-hero__cover');
  const fallbackLogo = await box(page, '.np-hero__cover .cover__station-logo');
  expect(fallback?.width).toBeGreaterThanOrEqual(288);
  expect(fallback?.height).toBeGreaterThanOrEqual(288);
  expect(Math.abs((fallback?.width ?? 0) - (beforeFallback?.width ?? 0))).toBeLessThan(1);
  expect(Math.abs((fallbackLogo?.width ?? 0) - (fallbackLogo?.height ?? 0))).toBeLessThan(1);
  expect(errors).toEqual([]);
});

test('overview adapts on 390/320/landscape/200% zoom without overflow and keeps square covers', async ({
  page,
}) => {
  const errors = collectErrors(page);
  await reset(page);
  for (const viewport of [
    { width: 390, height: 844, dpr: 1 },
    { width: 320, height: 568, dpr: 1 },
    { width: 844, height: 390, dpr: 1 },
    { width: 683, height: 384, dpr: 2 },
  ]) {
    await page.setViewportSize({ width: viewport.width, height: viewport.height });
    await page.emulateMedia({ reducedMotion: 'reduce' });
    await page.goto('/admin/stations/vanilla-dream');
    await expect(page.locator('.np-hero__title')).toBeVisible();
    const cover = await box(page, '.np-hero__cover');
    expect(cover, `${viewport.width} cover`).not.toBeNull();
    expect(Math.abs((cover?.width ?? 0) - (cover?.height ?? 0))).toBeLessThan(1);
    expect(cover?.width ?? 0).toBeGreaterThanOrEqual(190);
    expect(cover?.width ?? 0).toBeLessThanOrEqual(viewport.width - 24);

    const overflow = await page.evaluate(() => ({
      document: document.documentElement.scrollWidth - window.innerWidth,
      elements: Array.from(document.querySelectorAll('body *')).filter((element) => {
        const rect = element.getBoundingClientRect();
        if (rect.width === 0 || getComputedStyle(element).position === 'fixed') return false;
        return rect.right > window.innerWidth + 1 || rect.left < -1;
      }).length,
    }));
    expect(overflow.document, `${viewport.width} overflow`).toBeLessThanOrEqual(1);
    expect(overflow.elements, `${viewport.width} overflow elements`).toBe(0);

    if (viewport.width <= 390) {
      const time = page.locator('.queue-row:not(.queue-row--current) .queue-row__time').first();
      await expect(time).toBeVisible();
      const action = await page.locator('.queue-row__actions .icon-btn').first().boundingBox();
      expect(action?.width ?? 0).toBeGreaterThanOrEqual(34);
      expect(action?.height ?? 0).toBeGreaterThanOrEqual(34);
      await expect(page.locator('.nav--mobile .nav__item')).toHaveCount(5);
      const navLabels = await page.locator('.nav--mobile .nav__item > span').evaluateAll((nodes) =>
        nodes.map((node) => ({
          text: node.textContent ?? '',
          clipped: node.scrollWidth > node.clientWidth + 1,
        })),
      );
      expect(navLabels).toHaveLength(5);
      for (const label of navLabels) {
        expect(label.clipped, `${viewport.width} nav ${label.text}`).toBe(false);
      }
    }
  }
  expect(errors).toEqual([]);

  // Reduced motion disables the queue action transition.
  await page.emulateMedia({ reducedMotion: 'reduce' });
  const duration = await page
    .locator('.queue-row__actions .icon-btn')
    .first()
    .evaluate((element) => getComputedStyle(element).transitionDuration);
  expect(Number.parseFloat(duration)).toBeLessThanOrEqual(0.001);

  // At 320 the tab strip is fully visible for the owner.
  await page.setViewportSize({ width: 320, height: 568 });
  await page.goto('/admin/stations/vanilla-dream/settings');
  await expect(page.locator('.settings-panel--about')).toBeVisible();
  const tabs = page.getByRole('tablist', { name: 'Настройки' });
  await expect(tabs.getByRole('tab')).toHaveText(['Станция', 'Администраторы', 'Платформа']);
  const fit = await tabs.evaluate((element) => ({
    scrollWidth: element.scrollWidth,
    clientWidth: element.clientWidth,
    right: element.getBoundingClientRect().right,
  }));
  expect(fit.scrollWidth).toBeLessThanOrEqual(fit.clientWidth + 1);
  expect(fit.right).toBeLessThanOrEqual(320);
  await expect(page.locator('.settings-tabs .tab').last()).toBeVisible();
  const lastTab = await page.locator('.settings-tabs .tab').last().boundingBox();
  expect((lastTab?.x ?? 0) + (lastTab?.width ?? 0)).toBeLessThanOrEqual(320);
});

test('settings align card tops, balance columns, keep one URL preview and clean/dirty states', async ({
  page,
}) => {
  const errors = collectErrors(page);
  await reset(page);
  await page.goto('/admin/stations/vanilla-dream/settings');
  await expect(page.locator('.settings-panel--about')).toBeVisible();

  for (const viewport of [
    { width: 1920, height: 1080 },
    { width: 1366, height: 768 },
  ]) {
    await page.setViewportSize(viewport);
    const about = await box(page, '.settings-panel--about');
    const broadcast = await box(page, '.settings-panel--broadcast');
    const schedule = await box(page, '.settings-panel--schedule');
    expect(about && broadcast && schedule).toBeTruthy();
    expect(Math.abs((about?.y ?? 0) - (broadcast?.y ?? 0))).toBeLessThan(1);
    expect((schedule?.x ?? 0)).toBeGreaterThan((about?.x ?? 0) + (about?.width ?? 0) - 1);
    expect((schedule?.y ?? 0)).toBeGreaterThan((broadcast?.y ?? 0) + (broadcast?.height ?? 0));
    // Right column ends near the left column, not hundreds of pixels early.
    expect(Math.abs((about?.bottom ?? 0) - (schedule?.bottom ?? 0))).toBeLessThan(100);
  }

  // Clean state: one calm disabled save, no cancel, no clean text, one canonical URL.
  const about = page.locator('.settings-panel--about');
  await expect(page.locator('.settings-tabs')).toBeVisible();
  await expect(page.getByRole('tablist', { name: 'Настройки' }).getByRole('tab')).toHaveText([
    'Станция',
    'Администраторы',
    'Платформа',
  ]);
  await expect(about.locator('.save-state')).toHaveCount(0);
  await expect(about.getByRole('button', { name: 'Сохранить', exact: true })).toBeDisabled();
  await expect(about.getByRole('button', { name: 'Отмена' })).toHaveCount(0);
  await expect(page.getByText('Нет изменений')).toHaveCount(0);
  await expect(page.getByText('Меняется в черновике до сохранения')).toHaveCount(0);
  await expect(page.getByText('Полный адрес:')).toHaveCount(0);
  await expect(page.locator('.slug-preview')).toHaveCount(1);
  await expect(page.locator('.slug-preview')).toContainText(`${BASE}/vanilla-dream/`);
  await expect(page.locator('.slug-preview .copy-btn')).toHaveAttribute('aria-label', 'Копировать адрес');
  await expect(page.getByText(/Фактический битрейт:/)).toHaveCount(0);
  await expect(page.getByLabel('Показывать в списке радио')).toBeChecked();
  await expect(
    page.getByText('Скрывает из списка, прямая ссылка остаётся доступной'),
  ).toBeVisible();

  // Dirty state: active save + cancel, warning only after an actual slug change.
  await page.getByLabel('Название станции').fill('Сиреневый черновик');
  await expect(about.locator('.save-state')).toHaveText('Есть изменения');
  await expect(about.getByRole('button', { name: 'Сохранить', exact: true })).toBeEnabled();
  await expect(about.getByRole('button', { name: 'Отмена' })).toBeVisible();
  await expect(page.locator('.banner--warning')).toHaveCount(0);
  await page.getByLabel('Адрес станции').fill('new-slug');
  await expect(page.locator('.banner--warning')).toContainText('Старые ссылки перестанут работать');
  await about.getByRole('button', { name: 'Отмена' }).click();
  await expect(page.getByLabel('Название станции')).toHaveValue('Vanilla Dream Radio');
  await expect(page.getByLabel('Адрес станции')).toHaveValue('vanilla-dream');
  await expect(page.locator('.banner--warning')).toHaveCount(0);
  await expect(about.locator('.save-state')).toHaveCount(0);
  await expect(about.getByRole('button', { name: 'Отмена' })).toHaveCount(0);

  // Broadcast help stays contextual when the bitrate actually changes.
  const broadcast = page.locator('.settings-panel--broadcast');
  await expect(broadcast.getByLabel('Битрейт').locator('option').first()).toHaveText(
    'По умолчанию — 128 кбит/с',
  );
  await expect(broadcast.getByText(/короткого перезапуска движка/)).toHaveCount(0);
  await broadcast.getByLabel('Битрейт').selectOption('192');
  await expect(broadcast.getByText(/короткого перезапуска движка/)).toBeVisible();
  await broadcast.getByRole('button', { name: 'Отмена' }).click();
  await expect(broadcast.locator('.save-state')).toHaveCount(0);
  await expect(broadcast.getByRole('button', { name: 'Сохранить вещание' })).toBeDisabled();

  // Admin gets no redundant single-tab strip, keeping heading and route.
  await page.request.get(
    `${BASE}/api/mock/set-user?username=ops&role=admin&can_create=0&stations=vanilla-dream`,
  );
  await page.goto('/admin/stations/vanilla-dream/settings');
  await expect(page.getByRole('heading', { name: 'Настройки', exact: true })).toBeVisible();
  await expect(page.getByRole('tablist', { name: 'Настройки' })).toHaveCount(0);
  await expect(page.locator('.settings-panel--about')).toBeVisible();
  await expect(page.getByRole('heading', { name: 'Опасные действия' })).toHaveCount(0);
  expect(errors).toEqual([]);
});

test('overview metrics show honest unknown listeners and disabled schedule without warnings', async ({
  page,
}) => {
  const errors = collectErrors(page);
  await reset(page);
  await page.goto('/admin/stations/vanilla-dream');
  await expect(page.locator('.np-hero__title')).toBeVisible();

  const raw = await (
    await page.request.get(`${BASE}/api/public/stations/vanilla-dream/now-playing`, {
      headers: COOKIE,
    })
  ).json();
  const withoutListeners = {
    ...raw,
    listeners: { available: false, count: null },
    stats_available: false,
  };
  await page.route('**/api/public/stations/vanilla-dream/now-playing*', (route) =>
    route.fulfill({ json: withoutListeners }),
  );
  await page.route('**/api/public/stations/vanilla-dream/events*', (route) => route.abort());
  await page.reload();
  const listeners = page.locator('.metric').filter({ hasText: 'Слушатели' });
  await expect(listeners).toContainText('Нет данных');
  await expect(listeners).toContainText('Статистика Icecast недоступна');
  await expect(listeners).not.toContainText('0');

  const disabled = await page.request.put(
    `${BASE}/api/admin/stations/vanilla-dream/schedule-enabled`,
    { headers: COOKIE, data: { schedule_enabled: false } },
  );
  expect(disabled.ok()).toBe(true);
  await page.reload();
  const schedule = page.locator('.metric').filter({ hasText: 'Следующее переключение' });
  await expect(schedule).toContainText('Расписание выключено');
  await expect(schedule).toContainText('Эфир идёт по ротации или плейлисту по умолчанию');
  await expect(schedule.locator('.chip--warning')).toHaveCount(0);

  // Stopped broadcast does not present a stale track or progress as current.
  await reset(page);
  await page.request.get(`${BASE}/api/mock/station?desired=stopped`, { headers: COOKIE });
  await page.unroute('**/api/public/stations/vanilla-dream/now-playing*');
  await page.unroute('**/api/public/stations/vanilla-dream/events*');
  await page.reload();
  await expect(page.locator('.np-hero__title')).toHaveText('Эфир остановлен');
  await expect(page.locator('.np-hero__progress')).toHaveCount(0);
  await expect(page.locator('.np-hero__next')).toHaveCount(0);
  await expect(page.locator('.queue-row--current')).toHaveCount(0);
  expect(errors).toEqual([]);
});

test('library bulk actions do not shift layout, empty state is honest, and schedule states are distinct', async ({
  page,
}) => {
  const errors = collectErrors(page);
  await reset(page);
  await page.goto('/admin/stations/vanilla-dream/library');
  await expect(page.locator('.track-table tbody tr').first()).toBeVisible();
  const tableBefore = await box(page, '.table-panel');
  await page.locator('.track-table tbody tr').first().locator('input[type="checkbox"]').check();
  await expect(page.locator('.bulk-bar')).toBeVisible();
  const tableAfter = await box(page, '.table-panel');
  expect(Math.abs((tableBefore?.y ?? 0) - (tableAfter?.y ?? 0))).toBeLessThan(1);
  const bulk = await box(page, '.bulk-bar');
  expect(bulk?.y ?? 0).toBeGreaterThan(0);
  expect((bulk?.x ?? 0) + (bulk?.width ?? 0)).toBeLessThanOrEqual(1366);
  await expect(page.locator('.bulk-bar')).toContainText('Выбрано: 1');

  // Empty library: no toolbar/table, one clear upload action and a visible dropzone.
  await page.route('**/api/admin/stations/vanilla-dream/tracks?*', (route) =>
    route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({ items: [], total: 0, library: { count: 0, bytes: 0 } }),
    }),
  );
  await page.goto('/admin/stations/vanilla-dream/library');
  await expect(page.locator('.library-empty .state__title')).toHaveText('Добавьте музыку');
  await expect(page.locator('.library-empty__dropzone')).toBeVisible();
  await expect(page.locator('.toolbar')).toHaveCount(0);
  await expect(page.locator('.track-table')).toHaveCount(0);
  await expect(page.locator('.library-empty .btn--primary')).toHaveCount(1);
  await page.unroute('**/api/admin/stations/vanilla-dream/tracks?*');

  // Schedule disabled without rules: one primary enable action, calm state.
  const disabled = await page.request.put(
    `${BASE}/api/admin/stations/vanilla-dream/schedule-enabled`,
    { headers: COOKIE, data: { schedule_enabled: false } },
  );
  expect(disabled.ok()).toBe(true);
  await page.goto('/admin/stations/vanilla-dream/schedule');
  await expect(page.locator('.schedule-off-state')).toContainText('Расписание выключено');
  await expect(page.locator('.schedule-off-state')).toContainText('Правил пока нет');
  await expect(page.locator('.schedule-off-state .banner--warning')).toHaveCount(0);
  await expect(page.locator('.schedule-off-state').getByRole('button', { name: 'Включить расписание' })).toBeVisible();
  await expect(page.locator('.week-panel')).toHaveCount(0);
  await expect(page.locator('.rules-panel')).toHaveCount(0);
  await expect(page.locator('.page--schedule .btn--primary')).toHaveCount(1);
  await expect(page.locator('.page--schedule .btn--primary')).toContainText('Включить расписание');
  await expect(page.locator('.page-header').getByRole('button', { name: 'Новое правило' })).toHaveCount(0);

  // Enabled without rules is a separate normal empty state with one create action.
  const enabled = await page.request.put(
    `${BASE}/api/admin/stations/vanilla-dream/schedule-enabled`,
    { headers: COOKIE, data: { schedule_enabled: true } },
  );
  expect(enabled.ok()).toBe(true);
  await page.goto('/admin/stations/vanilla-dream/schedule');
  await expect(page.locator('.rules-panel')).toContainText('Нет правил');
  await expect(page.locator('.rules-panel .state__title')).toHaveText('Нет правил');
  await expect(page.locator('.week-panel')).toHaveCount(0);
  await expect(page.locator('.page').getByRole('button', { name: 'Новое правило' })).toHaveCount(1);
  await expect(page.locator('.page--schedule .btn--primary')).toHaveCount(1);

  // Enabled with a rule: week grid + editable rule table + one primary create.
  const scheduleInfo = (await (
    await page.request.get(`${BASE}/api/admin/stations/vanilla-dream/schedule`, { headers: COOKIE })
  ).json()) as { state_revision: number };
  const createdRule = await page.request.post(`${BASE}/api/admin/stations/vanilla-dream/schedule`, {
    headers: COOKIE,
    data: {
      name: 'Утренний эфир',
      playlist_id: null,
      use_rotation: true,
      days: [1, 2, 3, 4, 5],
      start: '08:00',
      end: '09:00',
      enabled: true,
      priority: 0,
      transition: 'after_track',
      state_revision: scheduleInfo.state_revision,
    },
  });
  expect(createdRule.ok()).toBe(true);
  await page.goto('/admin/stations/vanilla-dream/schedule');
  await expect(page.locator('.week-panel')).toBeVisible();
  await expect(page.locator('.rules-table')).toContainText('Утренний эфир');
  await expect(page.locator('.page').getByRole('button', { name: 'Новое правило' })).toHaveCount(1);
  await expect(page.locator('.page--schedule .btn--primary')).toHaveCount(1);
  await expect(page.locator('.rules-panel').getByRole('button', { name: 'Добавить' })).toBeVisible();

  // Disabled with saved rules: list stays visible, one primary enable action.
  const disabledWithRules = await page.request.put(
    `${BASE}/api/admin/stations/vanilla-dream/schedule-enabled`,
    { headers: COOKIE, data: { schedule_enabled: false } },
  );
  expect(disabledWithRules.ok()).toBe(true);
  await page.goto('/admin/stations/vanilla-dream/schedule');
  await expect(page.locator('.schedule-off-state')).toContainText('Сохранённые правила не применяются');
  await expect(page.locator('.schedule-off-state')).not.toContainText('Правил пока нет');
  await expect(page.locator('.week-panel')).toHaveCount(0);
  await expect(page.locator('.rules-panel')).toBeVisible();
  await expect(page.locator('.rules-panel .panel-subtitle')).toContainText('не применяются');
  await expect(page.locator('.rules-table')).toContainText('Утренний эфир');
  await expect(page.locator('.rules-table').getByRole('button', { name: 'Изменить правило' })).toBeVisible();
  await expect(page.locator('.rules-table').getByRole('button', { name: 'Удалить правило' })).toBeVisible();
  await expect(page.locator('.page-header').getByRole('button', { name: 'Новое правило' })).toHaveCount(0);
  await expect(page.locator('.page--schedule .btn--primary')).toHaveCount(1);
  await expect(page.locator('.page--schedule .btn--primary')).toContainText('Включить расписание');
  await expect(page.locator('.rules-panel').getByRole('button', { name: 'Добавить' })).toBeVisible();
  await page.locator('.rules-table').getByRole('button', { name: 'Изменить правило' }).click();
  const editDialog = page.getByRole('dialog', { name: 'Изменить правило' });
  await expect(editDialog).toBeVisible();
  await editDialog.getByRole('button', { name: 'Отмена' }).click();
  await expect(editDialog).toBeHidden();

  // Owner engine controls stay in the dock only for the owner; admin has status only.
  await reset(page);
  await page.goto('/admin/stations/vanilla-dream');
  await expect(page.locator('.pb-engine')).toHaveCount(1);
  await expect(page.locator('.pb-air')).toContainText(/В эфире/i);
  await expect(page.locator('.player-bar')).not.toContainText('Локально');
  await expect(page.getByRole('button', { name: 'Запустить движок', exact: true })).toBeVisible();
  await expect(page.locator('.pb-local__status')).toHaveText('');
  await expect(page.locator('main.main').getByRole('link', { name: 'Публичный плеер' })).toHaveCount(1);
  await page.request.get(
    `${BASE}/api/mock/set-user?username=ops&role=admin&can_create=0&stations=vanilla-dream`,
  );
  await page.reload();
  await expect(page.locator('.player-bar')).toBeVisible();
  await expect(page.locator('.pb-engine')).toHaveCount(0);
  await expect(page.locator('.pb-air')).toContainText(/В эфире/i);
  await expect(page.locator('.pb-air button')).toHaveCount(0);
  await expect(page.locator('.player-bar')).not.toContainText('Локально');
  await expect(page.locator('main.main').getByRole('link', { name: 'Публичный плеер' })).toHaveCount(1);
  expect(errors).toEqual([]);
});


test('first launch link meets 24px desktop and 44px coarse touch target in Library and AllStations', async ({
  browser,
  request,
}) => {
  const checkContext = async (
    options: { viewport: { width: number; height: number }; hasTouch: boolean; isMobile?: boolean },
    minSize: number,
    slug: string,
  ) => {
    await request.get(`${BASE}/api/mock/reset`, { headers: COOKIE });
    await request.get(`${BASE}/api/mock/empty-stations`, { headers: COOKIE });
    const stationList = await request.get(`${BASE}/api/admin/stations`, { headers: COOKIE });
    expect(await stationList.json()).toEqual({ stations: [] });
    const context = await browser.newContext(options);
    await context.addCookies([{ name: 'mock_session', value: '1', url: BASE }]);
    const page = await context.newPage();
    const checkLink = async (expectedUrl: RegExp) => {
      await expect(page).toHaveURL(expectedUrl);
      const link = page.getByRole('button', { name: 'Первый запуск' });
      await expect(link).toBeVisible();
      const box = await link.boundingBox();
      expect(box, `${expectedUrl} link box`).not.toBeNull();
      expect(box?.width ?? 0, `${expectedUrl} width`).toBeGreaterThanOrEqual(minSize);
      expect(box?.height ?? 0, `${expectedUrl} height`).toBeGreaterThanOrEqual(minSize);
    };

    await page.goto('/admin/all-stations');
    await checkLink(/\/admin\/all-stations$/);
    const created = await request.post(`${BASE}/api/admin/stations`, {
      headers: COOKIE,
      data: { name: 'Пустая ссылка', slug },
    });
    expect(created.ok()).toBe(true);
    await page.goto(`/admin/stations/${slug}/library`);
    await expect(page.locator('.library-empty .state__title')).toHaveText('Добавьте музыку');
    await checkLink(new RegExp(`/admin/stations/${slug}/library$`));
    await context.close();
  };

  await checkContext({ viewport: { width: 1366, height: 768 }, hasTouch: false }, 24, 'empty-link-a');
  await checkContext(
    { viewport: { width: 390, height: 844 }, hasTouch: true, isMobile: true },
    44,
    'empty-link-b',
  );
});

test('primary link hint meets WCAG AA on desktop and mobile while keeping hierarchy and geometry', async ({
  page,
}) => {
  const errors = collectErrors(page);
  await reset(page);

  for (const viewport of [
    { width: 1366, height: 768 },
    { width: 390, height: 844 },
  ]) {
    await page.setViewportSize(viewport);
    await page.goto('/admin/stations/vanilla-dream');
    await expect(page.locator('.np-hero__title')).toBeVisible();

    const primaryRow = page.locator('.links-panel .link-row--primary').first();
    const primaryHint = primaryRow.locator('.link-row__hint');
    const primaryLabel = primaryRow.locator('.link-row__label');
    await expect(primaryHint).toBeVisible();
    await expect(primaryLabel).toBeVisible();

    const hint = await contrastMetrics(primaryHint);
    const label = await contrastMetrics(primaryLabel);
    expect(
      hint.contrast,
      `${viewport.width} primary hint contrast ${hint.color} on ${JSON.stringify(hint.background)}`,
    ).toBeGreaterThanOrEqual(4.5);
    expect(label.contrast, `${viewport.width} primary label contrast`).toBeGreaterThan(hint.contrast);
    expect(label.fontSize, `${viewport.width} label size`).toBeGreaterThan(hint.fontSize);
    expect(label.fontWeight, `${viewport.width} label weight`).toBeGreaterThanOrEqual(
      hint.fontWeight,
    );

    const rowBox = await primaryRow.boundingBox();
    const hintBox = await primaryHint.boundingBox();
    expect(rowBox, `${viewport.width} primary row`).not.toBeNull();
    expect(hintBox, `${viewport.width} primary hint box`).not.toBeNull();
    expect((hintBox?.width ?? 0) * (hintBox?.height ?? 0)).toBeGreaterThan(0);
    expect(hintBox?.x ?? 0).toBeGreaterThanOrEqual((rowBox?.x ?? 0) - 1);
    expect((hintBox?.x ?? 0) + (hintBox?.width ?? 0)).toBeLessThanOrEqual(
      (rowBox?.x ?? 0) + (rowBox?.width ?? 0) + 1,
    );
    expect((rowBox?.x ?? 0) + (rowBox?.width ?? 0)).toBeLessThanOrEqual(viewport.width + 1);

    const nonPrimaryHint = page
      .locator('.links-panel .link-row:not(.link-row--primary) .link-row__hint')
      .first();
    await expect(nonPrimaryHint).toBeVisible();
    const normalHint = await contrastMetrics(nonPrimaryHint);
    expect(
      normalHint.contrast,
      `${viewport.width} non-primary hint contrast ${normalHint.color} on ${JSON.stringify(normalHint.background)}`,
    ).toBeGreaterThanOrEqual(4.5);

    const overflow = await page.evaluate(() => ({
      document: document.documentElement.scrollWidth - window.innerWidth,
      elements: Array.from(document.querySelectorAll('body *')).filter((element) => {
        const rect = element.getBoundingClientRect();
        if (rect.width === 0 || getComputedStyle(element).position === 'fixed') return false;
        return rect.right > window.innerWidth + 1 || rect.left < -1;
      }).length,
    }));
    expect(overflow.document, `${viewport.width} overflow`).toBeLessThanOrEqual(1);
    expect(overflow.elements, `${viewport.width} overflow elements`).toBe(0);

    if (viewport.width >= 1366) {
      const cover = await box(page, '.np-hero__cover');
      expect(cover?.width ?? 0).toBeGreaterThanOrEqual(288);
      expect(cover?.height ?? 0).toBeGreaterThanOrEqual(288);
      expect(Math.abs((cover?.width ?? 0) - (cover?.height ?? 0))).toBeLessThan(1);
    }
  }

  // Public DetailsSheet uses the same primary row surface; it renders no hint
  // today, and its label/URL still meet WCAG AA on the rendered row.
  await reset(page);
  await page.setViewportSize({ width: 1366, height: 768 });
  await page.goto('/');
  await expect(page.locator('.public-hero__title')).toBeVisible();
  await page.getByRole('button', { name: 'Открыть подробности' }).click();
  await page.waitForTimeout(380);
  await page.getByRole('tab', { name: 'Ссылки' }).click();
  const publicPrimary = page.locator('.player-sheet .link-row--primary').first();
  await expect(publicPrimary).toBeVisible();
  await expect(publicPrimary.locator('.link-row__hint')).toHaveCount(0);
  const publicLabel = await contrastMetrics(publicPrimary.locator('.link-row__label'));
  const publicUrl = await contrastMetrics(publicPrimary.locator('.link-row__url'));
  expect(publicLabel.contrast, 'public DetailsSheet label contrast').toBeGreaterThanOrEqual(4.5);
  expect(publicUrl.contrast, 'public DetailsSheet URL contrast').toBeGreaterThanOrEqual(4.5);
  expect(errors).toEqual([]);
});
