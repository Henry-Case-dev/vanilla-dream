import { expect, test } from '@playwright/test';
import type { APIRequestContext, Locator, Page } from '@playwright/test';

const BASE = 'http://127.0.0.1:4199';
const COOKIE = { cookie: 'mock_session=1' };
const LONG_TITLE =
  'Очень длинное название трека которое проверяет устойчивость нижней панели и не должно сдвигать центральный блок управления эфиром';
const SHORT_TITLE = 'Шум';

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

async function mockReset(request: APIRequestContext): Promise<void> {
  const response = await request.get(`${BASE}/api/mock/reset`);
  expect(response.ok()).toBe(true);
}

async function setUser(
  request: APIRequestContext,
  role: 'owner' | 'admin',
  stations?: string,
): Promise<void> {
  const query = new URLSearchParams({ username: role === 'owner' ? 'owner' : 'ops', role });
  if (stations) query.set('stations', stations);
  const response = await request.get(`${BASE}/api/mock/set-user?${query.toString()}`);
  expect(response.ok()).toBe(true);
}

async function setBroadcast(
  request: APIRequestContext,
  params: { desired?: 'playing' | 'stopped'; status?: string; reason?: string },
): Promise<void> {
  const query = new URLSearchParams();
  if (params.desired) query.set('desired', params.desired);
  if (params.status) query.set('status', params.status);
  if (params.reason) query.set('reason', params.reason);
  if (params.status) query.set('bump', '1');
  const response = await request.get(`${BASE}/api/mock/station?${query.toString()}`);
  expect(response.ok()).toBe(true);
}

async function refreshLive(page: Page): Promise<void> {
  await page.evaluate(() => window.dispatchEvent(new Event('vd:data-changed')));
}

type Box = { x: number; y: number; width: number; height: number };

async function boxOf(locator: Locator): Promise<Box> {
  const box = await locator.boundingBox();
  expect(box, `bounding box for ${String(locator)}`).not.toBeNull();
  return box!;
}

async function measureCenter(page: Page): Promise<Record<string, Box>> {
  return {
    bar: await boxOf(page.locator('.player-bar')),
    center: await boxOf(page.locator('.pb-center')),
    controls: await boxOf(page.locator('.pb-controls')),
    play: await boxOf(page.locator('.pb-local .icon-btn').first()),
    status: await boxOf(page.locator('.pb-local__status')),
    volume: await boxOf(page.locator('.pb-volume')),
  };
}

function expectCentered(metrics: Record<string, Box>, label: string): void {
  const barCenter = metrics.bar.x + metrics.bar.width / 2;
  const centerCenter = metrics.center.x + metrics.center.width / 2;
  expect(
    Math.abs(barCenter - centerCenter),
    `${label}: центр блока должен совпадать с центром панели`,
  ).toBeLessThanOrEqual(1.5);
}

function expectSameGeometry(
  actual: Record<string, Box>,
  baseline: Record<string, Box>,
  label: string,
): void {
  expectCentered(actual, label);
  for (const key of ['center', 'controls', 'play', 'status', 'volume']) {
    const current = actual[key];
    const reference = baseline[key];
    expect(
      Math.abs(current.x - reference.x),
      `${label}: ${key}.x сдвинулся (${reference.x} → ${current.x})`,
    ).toBeLessThanOrEqual(1.5);
    expect(
      Math.abs(current.y - reference.y),
      `${label}: ${key}.y сдвинулся (${reference.y} → ${current.y})`,
    ).toBeLessThanOrEqual(1.5);
    expect(
      Math.abs(current.width - reference.width),
      `${label}: ${key}.width изменилась (${reference.width} → ${current.width})`,
    ).toBeLessThanOrEqual(1);
  }
}

function boxesOverlap(a: Box, b: Box): boolean {
  return (
    Math.min(a.x + a.width, b.x + b.width) - Math.max(a.x, b.x) > 1 &&
    Math.min(a.y + a.height, b.y + b.height) - Math.max(a.y, b.y) > 1
  );
}

function audioFrame(): Buffer {
  const frame = Buffer.alloc(417);
  frame.set([0xff, 0xfb, 0x90, 0x00]);
  return Buffer.concat(Array(950).fill(frame));
}

test.beforeEach(async ({ context, request }) => {
  await mockReset(request);
  await context.clearCookies();
  await context.addCookies([{ name: 'mock_session', value: '1', url: BASE }]);
});

test('desktop center block keeps identical geometry across role, title, broadcast, audio and section states', async ({
  page,
  request,
}) => {
  test.setTimeout(180_000);
  const errors = collectErrors(page);
  let dynamicTitle: string | null = null;

  await page.route('**/api/public/stations/vanilla-dream/now-playing*', async (route) => {
    const response = await route.fetch();
    const data = (await response.json()) as {
      track?: { title?: string } | null;
    };
    if (dynamicTitle && data.track) data.track.title = dynamicTitle;
    await route.fulfill({
      status: response.status(),
      contentType: 'application/json',
      body: JSON.stringify(data),
    });
  });
  await page.route('**/api/public/stations/vanilla-dream/events*', (route) => route.abort());

  let audioMode: 'delay' | 'abort' = 'delay';
  let releaseAudio: (() => void) | null = null;
  await page.route('**/radio.mp3*', async (route) => {
    if (audioMode === 'abort') {
      await route.abort('failed');
      return;
    }
    await new Promise<void>((resolve) => {
      releaseAudio = resolve;
    });
    await route
      .fulfill({ contentType: 'audio/mpeg', body: audioFrame() })
      .catch(() => undefined);
  });

  for (const viewport of [
    { width: 1920, height: 1080 },
    { width: 1366, height: 768 },
    { width: 1024, height: 768 },
  ]) {
    await page.setViewportSize(viewport);
    for (const role of ['owner', 'admin'] as const) {
      await mockReset(request);
      await setUser(request, role, role === 'admin' ? 'vanilla-dream' : undefined);
      dynamicTitle = null;
      await setBroadcast(request, { desired: 'playing', status: 'on_air', reason: 'playing' });
      await page.goto('/admin/stations/vanilla-dream');
      await expect(page.locator('.player-bar')).toBeVisible();
      await expect(page.locator('[data-testid="owner-engine-block"]')).toHaveCount(
        role === 'owner' ? 1 : 0,
      );

      for (const section of [
        { name: 'overview', url: '/admin/stations/vanilla-dream' },
        { name: 'all-stations', url: '/admin/all-stations' },
      ]) {
        if (new URL(page.url()).pathname !== section.url) {
          await page.goto(section.url);
          await expect(page.locator('.player-bar')).toBeVisible();
        }
        let baseline: Record<string, Box> | null = null;
        const scenarios: Array<{
          name: string;
          desired: 'playing' | 'stopped';
          status?: string;
          reason?: string;
          title: string | null;
          air: string;
        }> = [
          {
            name: 'on_air long title',
            desired: 'playing',
            status: 'on_air',
            reason: 'playing',
            title: LONG_TITLE,
            air: 'В эфире',
          },
          {
            name: 'on_air short title',
            desired: 'playing',
            status: 'on_air',
            reason: 'playing',
            title: SHORT_TITLE,
            air: 'В эфире',
          },
          {
            name: 'stopped',
            desired: 'stopped',
            title: null,
            air: 'Остановлен',
          },
          {
            name: 'error long title',
            desired: 'playing',
            status: 'error',
            reason: 'engine_unavailable',
            title: LONG_TITLE,
            air: 'Движок недоступен',
          },
          {
            name: 'error short title',
            desired: 'playing',
            status: 'error',
            reason: 'engine_unavailable',
            title: SHORT_TITLE,
            air: 'Движок недоступен',
          },
        ];

        for (const scenario of scenarios) {
          dynamicTitle = scenario.title;
          await setBroadcast(request, {
            desired: scenario.desired,
            status: scenario.status,
            reason: scenario.reason,
          });
          await refreshLive(page);
          await expect(page.locator('.pb-air__text')).toHaveText(scenario.air);
          if (scenario.desired === 'playing' && scenario.title) {
            await expect(page.locator('.pb-track__title')).toHaveText(scenario.title);
          }
          const label = `${viewport.width} ${role} ${section.name} ${scenario.name}`;
          const metrics = await measureCenter(page);
          expect(
            await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth + 1),
            `${label}: horizontal overflow`,
          ).toBe(true);
          if (!baseline) {
            baseline = metrics;
            expectCentered(metrics, label);
          } else {
            expectSameGeometry(metrics, baseline, label);
          }
        }

        // Audio connecting/error states must not move the center block either.
        if (section.name === 'overview') {
          dynamicTitle = LONG_TITLE;
          await setBroadcast(request, {
            desired: 'playing',
            status: 'on_air',
            reason: 'playing',
          });
          await refreshLive(page);
          await expect(page.locator('.pb-track__title')).toHaveText(LONG_TITLE);
          const local = page.locator('.pb-local .icon-btn').first();
          const status = page.locator('.pb-local__status');
          expect(baseline).not.toBeNull();

          audioMode = 'delay';
          await local.click();
          await expect(status).toHaveText('Подключение…');
          const connecting = await measureCenter(page);
          expectSameGeometry(
            connecting,
            baseline!,
            `${viewport.width} ${role} ${section.name} audio connecting`,
          );
          await local.click();
          await expect(status).toHaveText('');
          releaseAudio?.();
          releaseAudio = null;

          audioMode = 'abort';
          await local.click();
          await expect(status).toHaveText(/Переподключение|Подключение/, { timeout: 5000 });
          await expect(status).toHaveText('Переподключение…', { timeout: 5000 });
          const error = await measureCenter(page);
          expectSameGeometry(
            error,
            baseline!,
            `${viewport.width} ${role} ${section.name} audio error`,
          );
          await local.click();
          await expect(status).toHaveText('');
        }
      }
    }
  }
  expect(errors).toEqual([]);
});

test('tooltips, aria labels and confirmation dialogs stay short while preserving warnings and roles', async ({
  page,
  request,
}) => {
  const errors = collectErrors(page);
  await setUser(request, 'owner');
  await page.goto('/admin/stations/vanilla-dream');
  await expect(page.locator('.player-bar')).toBeVisible();

  // Shuffle/repeat/next/play short labels; no permanent "Локально".
  await expect(page.locator('.player-bar')).not.toContainText('Локально');
  const shuffle = page.locator('.pb-controls .icon-btn').nth(0);
  const repeat = page.locator('.pb-controls .icon-btn').nth(1);
  const skip = page.locator('.pb-controls .icon-btn').nth(2);
  const local = page.locator('.pb-local .icon-btn').first();
  const volumeRange = page.locator('.pb-volume input[type="range"]');

  await expect(shuffle).toHaveAttribute('aria-label', /^(Включить|Выключить) перемешивание$/);
  await expect(shuffle).not.toHaveAttribute('aria-label', /«/);
  await expect(repeat).toHaveAttribute('aria-label', /^(Без повтора|Повтор плейлиста|Повтор трека)$/);
  await expect(repeat).toHaveAttribute('title', /^(Включить повтор плейлиста|Включить повтор трека|Выключить повтор)$/);
  await expect(skip).toHaveAttribute('aria-label', 'Следующий трек');
  await expect(skip).toHaveAttribute('title', 'Следующий трек');
  await expect(local).toHaveAttribute('aria-label', 'Слушать эфир');
  await expect(local).toHaveAttribute('title', 'Слушать эфир');
  await expect(volumeRange).toHaveAttribute('aria-label', 'Громкость локального плеера');
  await expect(page.locator('.pb-air__label')).toHaveAttribute('title', 'В эфире');
  await expect(page.locator('.pb-local__status')).toHaveAttribute('aria-live', 'polite');

  // Keyboard focus ring stays visible on the panel controls.
  await local.focus();
  const focusVisible = await local.evaluate((element) => {
    const style = getComputedStyle(element);
    return style.outlineStyle !== 'none' && parseFloat(style.outlineWidth) >= 1;
  });
  expect(focusVisible).toBe(true);

  // Rotation governs repeat: concise concrete reason.
  await request.get(`${BASE}/api/mock/program?playlist=p3&mode=playlist`);
  await refreshLive(page);
  await expect(repeat).toBeDisabled();
  await expect(repeat).toHaveAttribute('aria-label', 'Повтор задаёт ротация');
  await expect(repeat).toHaveAttribute('title', 'Повтор задаёт ротация');

  // Stopped broadcast: concrete disabled reasons instead of long explanations.
  await setBroadcast(request, { desired: 'stopped' });
  await refreshLive(page);
  await expect(page.locator('.pb-air__text')).toHaveText('Остановлен');
  await expect(skip).toBeDisabled();
  await expect(skip).toHaveAttribute('title', 'Сначала запустите эфир');
  await expect(skip).toHaveAttribute('aria-label', 'Сначала запустите эфир');
  await expect(local).toHaveAttribute('title', 'Сначала запустите эфир');

  // Owner technical controls have short names/titles and keep warnings in dialogs.
  await mockReset(request);
  await setUser(request, 'owner');
  await page.goto('/admin/stations/vanilla-dream');
  const engine = page.locator('[data-testid="owner-engine-block"]');
  await expect(engine).toBeVisible();
  await expect(engine.locator('.pb-engine__buttons')).toHaveAttribute(
    'aria-label',
    'Управление службами станции',
  );
  const startEngine = page.getByRole('button', { name: 'Запустить движок', exact: true });
  const stopEngine = page.getByRole('button', { name: 'Остановить движок', exact: true });
  const restartEngine = page.getByRole('button', { name: 'Перезапустить движок', exact: true });
  const servicesMenu = page.getByRole('button', { name: 'Управление службами', exact: true });
  for (const button of [startEngine, stopEngine, restartEngine, servicesMenu]) {
    await expect(button).toBeVisible();
    const title = await button.getAttribute('title');
    expect(title ?? '').not.toMatch(/Liquidsoap|gateway|backend|Техническ|намерен/i);
    expect((title ?? '').length).toBeLessThan(40);
  }
  await expect(page.locator('[data-testid="owner-engine-status"]')).toHaveAttribute('title', 'Работает');
  for (const locator of [shuffle, repeat, skip, local]) {
    const title = await locator.getAttribute('title');
    expect(title ?? '').not.toMatch(/Liquidsoap|gateway|backend|Техническ|эфир не меняется|для всех слушателей/i);
  }

  await stopEngine.click();
  const stopDialog = page.getByRole('dialog', {
    name: 'Остановить службы станции «Vanilla Dream Radio»?',
  });
  await expect(stopDialog).toBeVisible();
  await expect(stopDialog).toContainText('Эфир прекратится, другие станции не затронуты');
  await expect(stopDialog).toContainText('Настройки и очередь сохранятся');
  await stopDialog.getByRole('button', { name: 'Отмена' }).click();
  await expect(stopDialog).toHaveCount(0);

  await restartEngine.click();
  const restartDialog = page.getByRole('dialog', {
    name: 'Перезапустить службы станции «Vanilla Dream Radio»?',
  });
  await expect(restartDialog).toBeVisible();
  await expect(restartDialog).toContainText('Возможен короткий перерыв эфира');
  await expect(restartDialog).toContainText('Настройки и очередь сохранятся');
  await expect(restartDialog).toContainText('Остановленный эфир не запустится сам');
  await restartDialog.getByRole('button', { name: 'Отмена' }).click();
  await expect(restartDialog).toHaveCount(0);

  // Admin never sees owner technical controls and has no duplicate broadcast control in the bar.
  await setUser(request, 'admin', 'vanilla-dream');
  await page.reload();
  await expect(page.locator('.player-bar')).toBeVisible();
  await expect(page.locator('[data-testid="owner-engine-block"]')).toHaveCount(0);
  await expect(page.locator('.pb-engine')).toHaveCount(0);
  await expect(page.getByRole('button', { name: /Управление службами/ })).toHaveCount(0);
  await expect(page.locator('.pb-controls .icon-btn')).toHaveCount(3);
  await expect(page.locator('.pb-local > .icon-btn')).toHaveCount(1);
  await expect(page.locator('.pb-volume input[type="range"]')).toBeVisible();
  await expect(
    page.locator('.player-bar').getByRole('button', { name: /Запустить эфир|Остановить эфир/ }),
  ).toHaveCount(0);
  expect(errors).toEqual([]);
});

test('narrow layouts stay inside the viewport with accessible controls and volume', async ({
  page,
  request,
}) => {
  const errors = collectErrors(page);
  let dynamicTitle: string = LONG_TITLE;
  await page.route('**/api/public/stations/vanilla-dream/now-playing*', async (route) => {
    const response = await route.fetch();
    const data = (await response.json()) as { track?: { title?: string } | null };
    if (data.track) data.track.title = dynamicTitle;
    await route.fulfill({
      status: response.status(),
      contentType: 'application/json',
      body: JSON.stringify(data),
    });
  });
  await page.route('**/api/public/stations/vanilla-dream/events*', (route) => route.abort());

  for (const viewport of [
    { width: 390, height: 844 },
    { width: 320, height: 568 },
    { width: 844, height: 390 },
  ]) {
    await page.setViewportSize(viewport);
    for (const role of ['owner', 'admin'] as const) {
      await mockReset(request);
      await setUser(request, role, role === 'admin' ? 'vanilla-dream' : undefined);
      dynamicTitle = LONG_TITLE;
      await page.goto('/admin/stations/vanilla-dream');
      await expect(page.locator('.player-bar')).toBeVisible();
      await expect(page.locator('.pb-track__title')).toHaveText(LONG_TITLE);
      const label = `${viewport.width}x${viewport.height} ${role}`;
      expect(
        await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth + 1),
        `${label}: page overflow`,
      ).toBe(true);
      expect(
        await page.locator('.player-bar').evaluate(
          (element) => element.scrollWidth <= element.clientWidth + 1,
        ),
        `${label}: player bar overflow`,
      ).toBe(true);

      const track = await boxOf(page.locator('.pb-track'));
      const center = await boxOf(page.locator('.pb-center'));
      const air = await boxOf(page.locator('.pb-air'));
      const controls = await boxOf(page.locator('.pb-controls'));
      const local = await boxOf(page.locator('.pb-local'));
      expect(boxesOverlap(track, center), `${label}: track overlaps center`).toBe(false);
      expect(boxesOverlap(track, air), `${label}: track overlaps air`).toBe(false);
      expect(boxesOverlap(center, air), `${label}: center overlaps air`).toBe(false);
      expect(boxesOverlap(controls, local), `${label}: controls overlap local`).toBe(false);

      for (const selector of [
        '.pb-controls .icon-btn',
        '.pb-local .icon-btn',
        '.pb-volume',
        '.pb-volume input[type="range"]',
        '.pb-air__text',
      ]) {
        const element = page.locator(selector).first();
        await expect(element).toBeVisible();
        const box = await boxOf(element);
        expect(box.x, `${label} ${selector} left`).toBeGreaterThanOrEqual(-1);
        expect(box.x + box.width, `${label} ${selector} right`).toBeLessThanOrEqual(
          viewport.width + 1,
        );
        expect(box.width, `${label} ${selector} width`).toBeGreaterThan(0);
      }
      await expect(page.locator('[data-testid="owner-engine-block"]')).toHaveCount(
        role === 'owner' ? 1 : 0,
      );
      // Center block itself remains centered in the bar on compact layouts too.
      const bar = await boxOf(page.locator('.player-bar'));
      const centerCenter = center.x + center.width / 2;
      expect(Math.abs(centerCenter - (bar.x + bar.width / 2)), `${label}: center offset`).toBeLessThanOrEqual(1.5);
    }
  }
  expect(errors).toEqual([]);
});

test('single public player link in Overview header follows station, roles, states and viewports', async ({
  page,
  request,
}) => {
  test.setTimeout(120_000);
  const errors = collectErrors(page);

  async function assertNoDuplicateNav(): Promise<void> {
    await expect(page.locator('.sidebar__footer-link')).toHaveCount(0);
    await expect(page.locator('.sidebar__footer-links')).toHaveCount(0);
    await expect(page.locator('.sidebar').getByRole('link', { name: 'Публичный плеер' })).toHaveCount(0);
    await expect(page.locator('.mobile-bar').getByRole('link', { name: 'Публичный плеер' })).toHaveCount(0);
    await expect(page.locator('.nav--mobile').getByRole('link', { name: 'Публичный плеер' })).toHaveCount(0);
    await expect(page.locator('.nav--desktop').getByRole('link', { name: 'Публичный плеер' })).toHaveCount(0);
    await expect(page.locator('.station-selector').getByRole('link', { name: 'Публичный плеер' })).toHaveCount(0);
  }

  // Desktop owner/admin + station switch updates href canonically.
  for (const role of ['owner', 'admin'] as const) {
    await mockReset(request);
    await request.get(`${BASE}/api/mock/station-extra?slug=second-radio&name=Второе%20радио&desired=playing`);
    await setUser(
      request,
      role,
      role === 'admin' ? 'vanilla-dream,second-radio' : undefined,
    );
    await page.setViewportSize({ width: 1366, height: 768 });
    await page.goto('/admin/stations/vanilla-dream');
    await expect(page.locator('.page-header')).toBeVisible();
    await assertNoDuplicateNav();
    const headerLink = page.locator('main.main').getByRole('link', { name: 'Публичный плеер' });
    await expect(headerLink).toHaveCount(1);
    await expect(headerLink).toHaveAttribute('href', '/vanilla-dream/');
    await expect(headerLink).toHaveClass(/btn--ghost/);
    await expect(headerLink).not.toHaveClass(/btn--primary/);
    await expect(headerLink).not.toHaveAttribute('href', /\/admin/);
    await expect(headerLink).not.toHaveAttribute('href', /st_/);

    await page.getByRole('button', { name: 'Текущая станция: Vanilla Dream Radio' }).click();
    const selectorDialog = page.getByRole('dialog', { name: 'Выбор радиостанции' });
    await expect(selectorDialog).toBeVisible();
    await selectorDialog.getByRole('option', { name: /Второе радио/ }).click();
    await expect(page).toHaveURL(/\/admin\/stations\/second-radio$/);
    const switchedLink = page.locator('main.main').getByRole('link', { name: 'Публичный плеер' });
    await expect(switchedLink).toHaveCount(1);
    await expect(switchedLink).toHaveAttribute('href', '/second-radio/');
    await assertNoDuplicateNav();
  }

  // Loading and error branches render exactly one public player link too.
  await mockReset(request);
  await setUser(request, 'owner');
  await page.setViewportSize({ width: 1366, height: 768 });
  await page.route('**/api/public/stations/vanilla-dream/now-playing*', () => new Promise(() => undefined));
  await page.route('**/api/public/stations/vanilla-dream/events*', (route) => route.abort());
  await page.goto('/admin/stations/vanilla-dream');
  await expect(page.locator('.state')).toBeVisible();
  await assertNoDuplicateNav();
  const loadingLinks = page.locator('main.main').getByRole('link', { name: 'Публичный плеер' });
  await expect(loadingLinks).toHaveCount(1);
  await expect(loadingLinks).toHaveAttribute('href', '/vanilla-dream/');
  await page.unroute('**/api/public/stations/vanilla-dream/now-playing*');
  await page.unroute('**/api/public/stations/vanilla-dream/events*');

  await page.route('**/api/public/stations/vanilla-dream/now-playing*', (route) =>
    route.fulfill({
      status: 500,
      contentType: 'application/json',
      body: JSON.stringify({ detail: { code: 'internal_error', message: 'Сервер не отвечает' } }),
    }),
  );
  await page.route('**/api/public/stations/vanilla-dream/events*', (route) => route.abort());
  await page.goto('/admin/stations/vanilla-dream');
  await expect(page.locator('.state--error')).toBeVisible({ timeout: 15_000 });
  await assertNoDuplicateNav();
  const errorLinks = page.locator('main.main').getByRole('link', { name: 'Публичный плеер' });
  await expect(errorLinks).toHaveCount(1);
  await expect(errorLinks).toHaveAttribute('href', '/vanilla-dream/');
  await page.unroute('**/api/public/stations/vanilla-dream/now-playing*');
  await page.unroute('**/api/public/stations/vanilla-dream/events*');

  // Viewports owner/admin: one header link, no duplicates, mobile target/order/overflow.
  for (const viewport of [
    { width: 1366, height: 768 },
    { width: 768, height: 1024 },
    { width: 390, height: 844 },
    { width: 320, height: 568 },
  ]) {
    await page.setViewportSize(viewport);
    for (const role of ['owner', 'admin'] as const) {
      await mockReset(request);
      await setUser(request, role, role === 'admin' ? 'vanilla-dream' : undefined);
      await page.goto('/admin/stations/vanilla-dream');
      await expect(page.locator('.page-header')).toBeVisible();
      await assertNoDuplicateNav();
      const link = page.locator('main.main').getByRole('link', { name: 'Публичный плеер' });
      await expect(link).toHaveCount(1);
      await expect(link).toHaveAttribute('href', '/vanilla-dream/');
      const label = `${viewport.width} ${role}`;
      expect(
        await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth + 1),
        `${label}: overflow`,
      ).toBe(true);
      const box = await boxOf(link);
      expect(box.x, `${label}: left`).toBeGreaterThanOrEqual(-1);
      expect(box.x + box.width, `${label}: right`).toBeLessThanOrEqual(viewport.width + 1);
      if (viewport.width <= 560) {
        expect(box.height, `${label}: touch height`).toBeGreaterThanOrEqual(44);
        const mainAction = page.locator('[data-testid="broadcast-main-action"]');
        if (await mainAction.count()) {
          const broadcastBox = await boxOf(mainAction);
          expect(box.y, `${label}: player link below broadcast`).toBeGreaterThanOrEqual(
            broadcastBox.y + broadcastBox.height - 1,
          );
        }
      }
      await link.focus();
      const focusVisible = await link.evaluate((element) => {
        const style = getComputedStyle(element);
        return style.outlineStyle !== 'none' && parseFloat(style.outlineWidth) >= 1;
      });
      expect(focusVisible, `${label}: focus ring`).toBe(true);
    }
  }

  // OverviewOnboarding final state has no duplicate public link; header keeps the single one.
  await mockReset(request);
  await setUser(request, 'owner');
  await page.setViewportSize({ width: 1366, height: 768 });
  await page.goto('/admin/stations/vanilla-dream');
  await page.evaluate(() => {
    localStorage.setItem(
      'vd.onboarding.v1:station:acc_owner:st_vanilladream',
      JSON.stringify({ status: 'active' }),
    );
    localStorage.setItem('vd.onboarding.v1:account:acc_owner', JSON.stringify({ status: 'active' }));
  });
  await page.reload();
  const onboardingBlock = page.locator('.first-broadcast');
  await expect(onboardingBlock).toContainText('Ваше радио в эфире');
  await expect(onboardingBlock.getByRole('link')).toHaveCount(0);
  await expect(onboardingBlock).toContainText('Публичный плеер открывается кнопкой');
  await expect(page.locator('main.main').getByRole('link', { name: 'Публичный плеер' })).toHaveCount(1);
  expect(errors).toEqual([]);
});
