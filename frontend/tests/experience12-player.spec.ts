import { expect, test } from '@playwright/test';
import type { APIRequestContext, Page } from '@playwright/test';

const BASE = 'http://127.0.0.1:4199';
const COOKIE = { cookie: 'mock_session=1' };

async function addStation(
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

async function reset(request: APIRequestContext): Promise<void> {
  await request.get(`${BASE}/api/mock/reset`);
}

async function waitSettled(page: Page): Promise<void> {
  await page.waitForTimeout(380);
}

async function openSheet(page: Page, target: 'half' | 'full' = 'half'): Promise<void> {
  await page.getByRole('button', { name: 'Открыть подробности' }).click();
  await waitSettled(page);
  if (target === 'full') {
    await page.getByRole('button', { name: 'Развернуть подробности' }).click();
    await waitSettled(page);
  }
}

function audioFrame(): Buffer {
  const frame = Buffer.alloc(417);
  frame.set([0xff, 0xfb, 0x90, 0x00]);
  return Buffer.concat(Array(950).fill(frame));
}

async function publishAudio(page: Page): Promise<{ streams: string[]; connections: () => number }> {
  const streams: string[] = [];
  let connections = 0;
  page.on('request', (request) => {
    if (/\/radio\.mp3(\?|$)/.test(request.url())) connections += 1;
  });
  await page.route('**/radio.mp3*', async (route) => {
    streams.push(new URL(route.request().url()).pathname);
    await route.fulfill({ contentType: 'audio/mpeg', body: audioFrame() });
  });
  return { streams, connections: () => connections };
}

async function dragWithMouse(
  page: Page,
  from: { x: number; y: number },
  dx: number,
  options: { steps?: number; delay?: number; pauseBeforeUp?: number } = {},
): Promise<void> {
  await page.mouse.move(from.x, from.y);
  await page.mouse.down();
  await page.mouse.move(from.x + dx, from.y, {
    steps: options.steps ?? 8,
    delay: options.delay ?? 18,
  });
  if (options.pauseBeforeUp) await page.waitForTimeout(options.pauseBeforeUp);
  await page.mouse.up();
}

test.beforeEach(async ({ context, request }) => {
  await reset(request);
  await context.clearCookies();
});

test('fullscreen composition fits viewport, keeps controls visible and sheet has three snap states', async ({
  page,
  request,
}) => {
  const errors: string[] = [];
  page.on('pageerror', (error) => errors.push(error.message));
  page.on('console', (message) => {
    if (message.type() === 'error') errors.push(message.text());
  });
  await addStation(request, { slug: 'second-radio', name: 'Второе радио', desired: 'playing' });
  await addStation(request, { slug: 'third-radio', name: 'Третье радио', desired: 'playing' });

  for (const viewport of [
    { width: 1920, height: 1080 },
    { width: 1366, height: 768 },
    { width: 390, height: 844 },
    { width: 320, height: 568 },
    { width: 844, height: 390 },
    { width: 683, height: 384 },
  ]) {
    await page.setViewportSize(viewport);
    await page.goto('/');
    await expect(page.locator('.public-hero__title')).toHaveText('Ночной трамвай');
    await expect(page.locator('.public__top .status-pill')).toContainText('В эфире');
    await expect(page.locator('.player-sheet__handle')).toBeVisible();
    await expect(page.locator('.play-fab')).toBeVisible();
    const noOverflow = await page.evaluate(
      () =>
        document.documentElement.scrollWidth <= window.innerWidth + 1 &&
        document.documentElement.scrollHeight <= window.innerHeight + 1,
    );
    expect(noOverflow, `no scroll at ${viewport.width}x${viewport.height}`).toBe(true);
    if (viewport.width >= 1366) {
      await expect(page.locator('.player-deck__preview')).toHaveCount(2);
      await expect(page.getByRole('button', { name: 'Следующая станция' })).toBeVisible();
      await expect(page.getByRole('button', { name: 'Предыдущая станция' })).toBeVisible();
    } else {
      await expect(page.getByRole('button', { name: 'Следующая станция' })).toBeVisible();
    }
    const box = await page.locator('.player-card__cover').boundingBox();
    expect(box?.width ?? 0).toBeGreaterThan(200);
  }

  await page.setViewportSize({ width: 1366, height: 768 });
  await page.goto('/');
  const collapsedHeight = await page.evaluate(() => window.innerHeight);
  const content = page.locator('.player-sheet__content');
  await expect(content).toHaveAttribute('inert', '');
  await expect(content).toHaveAttribute('aria-hidden', 'true');
  const handle = await page.locator('.player-sheet__handle').boundingBox();
  expect(handle?.height ?? 0).toBeGreaterThanOrEqual(42);
  const bar = await page.locator('.player-sheet__handle-bar').boundingBox();
  expect(bar?.width ?? 0).toBeGreaterThanOrEqual(34);
  expect(bar?.width ?? 0).toBeLessThanOrEqual(44);
  expect(bar?.height ?? 0).toBeGreaterThanOrEqual(3);
  expect(bar?.height ?? 0).toBeLessThanOrEqual(5);

  await page.getByRole('button', { name: 'Открыть подробности' }).click();
  await waitSettled(page);
  await expect(page.locator('.player')).toHaveAttribute('data-sheet-snap', 'half');
  const halfSheet = await page.locator('.player-sheet').boundingBox();
  expect(halfSheet?.y ?? 0).toBeGreaterThan(0);
  expect(collapsedHeight - (halfSheet?.y ?? 0)).toBeGreaterThan(collapsedHeight * 0.38);
  expect(collapsedHeight - (halfSheet?.y ?? 0)).toBeLessThan(collapsedHeight * 0.52);
  await expect(content).not.toHaveAttribute('inert', '');
  await expect(page.getByRole('tab')).toHaveText(['Ссылки', 'Очередь', 'История', 'О станции']);

  await page.getByRole('button', { name: 'Развернуть подробности' }).click();
  await waitSettled(page);
  await expect(page.locator('.player')).toHaveAttribute('data-sheet-snap', 'full');
  await expect(page.locator('.player-sheet')).toHaveAttribute('role', 'dialog');
  await expect(page.locator('.player-sheet')).toHaveAttribute('aria-modal', 'true');
  const fullSheet = await page.locator('.player-sheet').boundingBox();
  expect(collapsedHeight - (fullSheet?.y ?? 0)).toBeGreaterThan(collapsedHeight * 0.86);
  await expect(page.locator('.player__main')).toHaveAttribute('inert', '');
  await expect(page.locator('.player-sheet__header .play-fab')).toBeVisible();
  await expect(page.locator('.player-sheet__header')).toContainText('Ночной трамвай');

  await page.keyboard.press('Escape');
  await waitSettled(page);
  await expect(page.locator('.player')).toHaveAttribute('data-sheet-snap', 'collapsed');
  await expect(page.locator('.player__main')).not.toHaveAttribute('inert', '');
  await expect(page.locator('.player-sheet__handle')).toBeFocused();

  expect(errors).toEqual([]);
});

test('single, two, three, zero and hidden stations have honest deck and catalog behavior', async ({
  page,
  request,
}) => {
  // Одна станция: без стрелок и пустых карточек.
  await page.goto('/');
  await expect(page.locator('.public-hero__title')).toHaveText('Ночной трамвай');
  await expect(page.locator('.player-deck__preview')).toHaveCount(0);
  await expect(page.getByRole('button', { name: 'Следующая станция' })).toHaveCount(0);
  await expect(page.getByRole('button', { name: 'Предыдущая станция' })).toHaveCount(0);

  // Две станции: ровно одна соседняя карточка, без дублей.
  await addStation(request, { slug: 'second-radio', name: 'Второе радио', desired: 'playing' });
  await page.reload();
  await expect(page.locator('.player-deck__preview')).toHaveCount(1);
  await expect(page.locator('.player-deck__preview')).toContainText('Второе радио');
  await expect(page.locator('.player-deck__preview[data-preview-slug="vanilla-dream"]')).toHaveCount(0);
  await expect(page.locator('.player-deck__preview[data-preview-slug="second-radio"]')).toHaveCount(1);

  // Три станции: два разных соседа, циклический стабильный порядок.
  await addStation(request, { slug: 'third-radio', name: 'Третье радио', desired: 'playing' });
  await page.reload();
  await expect(page.locator('.player-deck__preview')).toHaveCount(2);
  const slugs = await page
    .locator('.player-deck__preview')
    .evaluateAll((elements) => elements.map((element) => element.getAttribute('data-preview-slug')));
  expect(new Set(slugs)).toEqual(new Set(['second-radio', 'third-radio']));

  // Скрытая станция: полный плеер по прямой ссылке, но не в каталоге.
  await addStation(request, { slug: 'secret-radio', name: 'Секретное радио', visible: 0, desired: 'playing' });
  await page.goto('/secret-radio/');
  await expect(page.locator('.public-switcher__name')).toHaveText('Секретное радио');
  await expect(page.locator('.public-hero__title')).toHaveText('В эфире');
  await page.locator('.public-switcher__trigger').click();
  const listbox = page.getByRole('listbox', { name: 'Список радиостанций' });
  await expect(listbox).not.toContainText('Секретное радио');
  await expect(page.getByText(/открыта по прямой ссылке/)).toBeVisible();
  await expect(listbox.getByRole('option')).toHaveCount(3);
  await page.keyboard.press('Escape');

  // Неизвестная станция: честная 404 без подмены первой.
  await page.goto('/missing-radio/');
  await expect(page.getByRole('heading', { name: 'Станция не найдена' })).toBeVisible();
  await expect(page.locator('.play-fab')).toHaveCount(0);
  await page.getByRole('link', { name: 'К общему плееру' }).click();
  await expect(page).toHaveURL(/\/$/);
  await expect(page.locator('.public-hero__title')).toHaveText('Ночной трамвай');

  // Нулевой каталог: спокойный пустой экран с доступом в админку.
  await page.route('**/api/public/stations', (route) =>
    route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ stations: [] }) }),
  );
  await page.goto('/');
  await expect(page.getByRole('heading', { name: 'Пока нет радиостанций' })).toBeVisible();
  await expect(page.getByRole('link', { name: 'Панель управления' })).toBeVisible();
  await expect(page.locator('.player-deck__arrow')).toHaveCount(0);
  await expect(page.getByRole('tab')).toHaveCount(0);
});

test('station selector menu is visible and clickable by real pointer over hero and sheet on desktop/mobile', async ({
  page,
  request,
}) => {
  const visibleStations = [
    ['second-radio', 'Второе радио'],
    ['third-radio', 'Третье радио'],
    ['fourth-radio', 'Четвёртое радио'],
    ['fifth-radio', 'Пятое радио'],
    ['sixth-radio', 'Шестое радио'],
    ['seventh-radio', 'Седьмое радио'],
  ] as const;
  for (const [slug, name] of visibleStations) {
    await addStation(request, { slug, name, desired: 'playing' });
  }
  await addStation(request, {
    slug: 'secret-radio',
    name: 'Секретное радио',
    visible: 0,
    desired: 'playing',
  });

  await page.setViewportSize({ width: 1366, height: 768 });
  await page.goto('/');
  await expect(page.locator('.public-hero__title')).toHaveText('Ночной трамвай');

  const openMenuWithMouse = async () => {
    const trigger = page.locator('.public-switcher__trigger');
    const box = await trigger.boundingBox();
    expect(box).toBeTruthy();
    await page.mouse.click(
      (box?.x ?? 0) + (box?.width ?? 0) / 2,
      (box?.y ?? 0) + (box?.height ?? 0) / 2,
    );
    const menu = page.getByRole('listbox', { name: 'Список радиостанций' });
    await expect(menu).toBeVisible();
    return menu;
  };

  const clickOptionWithMouse = async (
    menu: ReturnType<typeof page.getByRole>,
    name: string,
    viewport: { width: number; height: number },
    minimumCenterY?: number,
  ) => {
    await expect(menu.getByRole('option')).toHaveCount(7);
    await expect(menu).not.toContainText('Секретное радио');
    const menuBox = await menu.boundingBox();
    expect(menuBox).toBeTruthy();
    // Меню не должно быть обрезано до высоты шапки/родителя и должно влезать в viewport.
    expect(menuBox?.height ?? 0).toBeGreaterThan(140);
    expect(menuBox?.x ?? -1).toBeGreaterThanOrEqual(0);
    expect(menuBox?.y ?? -1).toBeGreaterThanOrEqual(0);
    expect((menuBox?.x ?? 0) + (menuBox?.width ?? 0)).toBeLessThanOrEqual(viewport.width + 1);
    expect((menuBox?.y ?? 0) + (menuBox?.height ?? 0)).toBeLessThanOrEqual(viewport.height + 1);
    const option = menu.getByRole('option', { name: new RegExp(name) });
    await option.scrollIntoViewIfNeeded();
    const box = await option.boundingBox();
    expect(box).toBeTruthy();
    const x = (box?.x ?? 0) + (box?.width ?? 0) / 2;
    const y = (box?.y ?? 0) + (box?.height ?? 0) / 2;
    expect(x).toBeGreaterThanOrEqual(0);
    expect(x).toBeLessThanOrEqual(viewport.width);
    expect(y).toBeGreaterThanOrEqual(0);
    expect(y).toBeLessThanOrEqual(viewport.height);
    if (minimumCenterY !== undefined) expect(y).toBeGreaterThan(minimumCenterY);
    const hit = await page.evaluate(
      ({ px, py }) => {
        const element = document.elementFromPoint(px, py);
        const optionElement = element?.closest('[role="option"]');
        return {
          role: optionElement?.getAttribute('role') ?? null,
          text: optionElement?.textContent ?? '',
        };
      },
      { px: x, py: y },
    );
    expect(hit.role).toBe('option');
    expect(hit.text).toContain(name);
    await page.mouse.click(x, y);
  };

  // Desktop collapsed: menu поверх hero, реальный pointer click выбирает станцию.
  const desktopMenu = await openMenuWithMouse();
  await clickOptionWithMouse(desktopMenu, 'Второе радио', { width: 1366, height: 768 });
  await expect(page).toHaveURL(/\/second-radio\/$/);
  await expect(page.locator('.public-switcher__name')).toHaveText('Второе радио');
  await expect(desktopMenu).toHaveCount(0);

  // Escape и outside click закрывают меню без смены станции.
  const escapeMenu = await openMenuWithMouse();
  await page.keyboard.press('Escape');
  await expect(escapeMenu).toHaveCount(0);
  await expect(page.locator('.public-switcher__trigger')).toBeFocused();
  await expect(page).toHaveURL(/\/second-radio\/$/);
  const outsideMenu = await openMenuWithMouse();
  const logoBox = await page.locator('.logo').boundingBox();
  await page.mouse.click(
    (logoBox?.x ?? 0) + (logoBox?.width ?? 0) / 2,
    (logoBox?.y ?? 0) + (logoBox?.height ?? 0) / 2,
  );
  await expect(outsideMenu).toHaveCount(0);
  await expect(page).toHaveURL(/\/second-radio\/$/);

  // Desktop half sheet: нижние опции меню перекрывают область шторки и кликабельны поверх неё.
  await page.getByRole('button', { name: 'Открыть подробности' }).click();
  await waitSettled(page);
  await expect(page.locator('.player')).toHaveAttribute('data-sheet-snap', 'half');
  const sheetTop = (await page.locator('.player-sheet').boundingBox())?.y ?? 0;
  const halfMenu = await openMenuWithMouse();
  await clickOptionWithMouse(
    halfMenu,
    'Седьмое радио',
    { width: 1366, height: 768 },
    sheetTop,
  );
  await expect(page).toHaveURL(/\/seventh-radio\/$/);
  await expect(page.locator('.public-switcher__name')).toHaveText('Седьмое радио');
  await expect(page.locator('.player')).toHaveAttribute('data-sheet-snap', 'half');
  await page.keyboard.press('Escape');
  await waitSettled(page);

  // Mobile: меню влезает в viewport, кликабельно в collapsed и поверх half-шторки.
  const mobile = { width: 390, height: 640 };
  await page.setViewportSize(mobile);
  await page.waitForTimeout(80);
  const mobileMenu = await openMenuWithMouse();
  await clickOptionWithMouse(mobileMenu, 'Третье радио', mobile);
  await expect(page).toHaveURL(/\/third-radio\/$/);
  await expect(page.locator('.public-switcher__name')).toHaveText('Третье радио');

  await page.getByRole('button', { name: 'Открыть подробности' }).click();
  await waitSettled(page);
  await expect(page.locator('.player')).toHaveAttribute('data-sheet-snap', 'half');
  const mobileSheetTop = (await page.locator('.player-sheet').boundingBox())?.y ?? 0;
  const mobileHalfMenu = await openMenuWithMouse();
  await clickOptionWithMouse(
    mobileHalfMenu,
    'Пятое радио',
    mobile,
    mobileSheetTop,
  );
  await expect(page).toHaveURL(/\/fifth-radio\/$/);
  await expect(page.locator('.public-switcher__name')).toHaveText('Пятое радио');
  await expect(page.locator('.player')).toHaveAttribute('data-sheet-snap', 'half');
});

test('artwork fallback, no-cover, 404, light/black rectangular cover and long text keep layout stable', async ({
  page,
  request,
}) => {
  await page.goto('/');
  await expect(page.locator('.public-hero__title')).toHaveText('Ночной трамвай');
  const boxes = {
    cover: await page.locator('.public-hero__cover').boundingBox(),
    controls: await page.locator('.public-hero__controls').boundingBox(),
    title: await page.locator('.public-hero__title').boundingBox(),
  };

  // Белая прямоугольная обложка + очень длинные названия.
  const longTitle =
    'Очень длинное русское и English название трека, которое обязано переноситься и не ломать сетку управления';
  const longArtist = 'Очень длинное имя исполнителя с дополнительными словами и подробностями';
  const whiteCover = `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1200 600"><rect width="1200" height="600" fill="#ffffff"/></svg>`;
  await page.route('**/api/public/stations/vanilla-dream/now-playing', async (route) => {
    const response = await page.request.get(`${BASE}/api/public/stations/vanilla-dream/now-playing`);
    const snapshot = await response.json();
    snapshot.track.title = longTitle;
    snapshot.track.artist = longArtist;
    snapshot.track.cover_url = '/white-cover.svg';
    await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(snapshot) });
  });
  await page.route('**/api/public/stations/vanilla-dream/events', (route) =>
    route.fulfill({ status: 200, contentType: 'text/event-stream', body: ': connected\n\n' }),
  );
  await page.route('**/white-cover.svg', (route) =>
    route.fulfill({ status: 200, contentType: 'image/svg+xml', body: whiteCover }),
  );
  await page.reload();
  await expect(page.locator('.public-hero__title')).toHaveText(longTitle);
  await expect(page.locator('.public-hero__title')).toHaveAttribute('title', longTitle);
  const whiteArt = page.locator('.public-hero__cover .artwork');
  await expect(whiteArt).toHaveAttribute('data-artwork-state', 'valid');
  const heroImage = page.locator('.public-hero__cover .artwork__image');
  expect(await heroImage.evaluate((element) => getComputedStyle(element).objectFit)).toBe('contain');
  const whiteBoxes = {
    cover: await page.locator('.public-hero__cover').boundingBox(),
    controls: await page.locator('.public-hero__controls').boundingBox(),
  };
  expect(Math.abs((whiteBoxes.cover?.width ?? 0) - (boxes.cover?.width ?? 0))).toBeLessThan(2);
  expect(Math.abs((whiteBoxes.controls?.y ?? 0) - (boxes.controls?.y ?? 0))).toBeLessThan(4);
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth + 1)).toBe(true);
  expect(await page.locator('.player-bg__layer').count()).toBeLessThanOrEqual(2);
  await page.waitForTimeout(560);
  await expect(page.locator('.player-bg__scrim')).toHaveCount(1);
  await expect(page.locator('.play-fab')).toBeVisible();

  // Чёрная обложка не подменяется только по цвету.
  const blackCover = `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 600 600"><rect width="600" height="600" fill="#000000"/></svg>`;
  await page.route('**/black-cover.svg', (route) =>
    route.fulfill({ status: 200, contentType: 'image/svg+xml', body: blackCover }),
  );
  await page.unroute('**/api/public/stations/vanilla-dream/now-playing');
  await page.route('**/api/public/stations/vanilla-dream/now-playing', async (route) => {
    const response = await page.request.get(`${BASE}/api/public/stations/vanilla-dream/now-playing`);
    const snapshot = await response.json();
    snapshot.track.cover_url = '/black-cover.svg';
    await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(snapshot) });
  });
  await page.reload();
  await expect(page.locator('.public-hero__cover .artwork')).toHaveAttribute('data-artwork-state', 'valid');
  await expect(page.locator('.public-hero__title')).toHaveText('Ночной трамвай');

  // 404 обложки: мгновенный fallback, без broken image и без бесконечного fetch.
  let coverRequests = 0;
  await page.route('**/missing-cover.svg', (route) => {
    coverRequests += 1;
    return route.fulfill({ status: 404, body: 'not found' });
  });
  await page.unroute('**/api/public/stations/vanilla-dream/now-playing');
  await page.route('**/api/public/stations/vanilla-dream/now-playing', async (route) => {
    const response = await page.request.get(`${BASE}/api/public/stations/vanilla-dream/now-playing`);
    const snapshot = await response.json();
    snapshot.track.cover_url = '/missing-cover.svg';
    await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(snapshot) });
  });
  await page.reload();
  await expect(page.locator('.public-hero__cover .artwork')).toHaveAttribute('data-artwork-state', 'unavailable');
  await expect(page.locator('.public-hero__cover .art-fallback')).toBeVisible();
  await expect(page.locator('.public-hero__cover img')).toHaveCount(0);
  await waitSettled(page);
  expect(coverRequests).toBeLessThanOrEqual(2);

  // Нет cover URL: нативная локальная композиция без сетевых запросов картинки.
  await page.unroute('**/api/public/stations/vanilla-dream/now-playing');
  await page.route('**/api/public/stations/vanilla-dream/now-playing', async (route) => {
    const response = await page.request.get(`${BASE}/api/public/stations/vanilla-dream/now-playing`);
    const snapshot = await response.json();
    snapshot.track.cover_url = null;
    await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(snapshot) });
  });
  await page.reload();
  await expect(page.locator('.public-hero__cover .artwork')).toHaveAttribute('data-artwork-state', 'no-art');
  await expect(page.locator('.public-hero__cover .art-fallback__glyph')).toBeVisible();
  await expect(page.locator('.public-hero__title')).toHaveText('Ночной трамвай');
  await expect(page.locator('.play-fab')).toBeVisible();
});

test('deck drag cancel, commit, flick, arrows, keyboard and fast A→B→C keep one stream', async ({
  page,
  request,
}) => {
  await addStation(request, { slug: 'second-radio', name: 'Второе радио', desired: 'playing' });
  await addStation(request, { slug: 'third-radio', name: 'Третье радио', desired: 'playing' });
  const { connections } = await publishAudio(page);
  await page.goto('/');
  await expect(page.locator('.public-hero__title')).toHaveText('Ночной трамвай');
  const stage = await page.locator('.player-deck__stage').boundingBox();
  const center = { x: (stage?.x ?? 0) + (stage?.width ?? 0) / 2, y: (stage?.y ?? 0) + (stage?.height ?? 0) / 2 };
  const width = stage?.width ?? 1000;

  // 10% drag: карточка следует 1:1, затем плавно возвращается, URL/звук не меняются.
  await page.mouse.move(center.x, center.y);
  await page.mouse.down();
  await page.mouse.move(center.x - width * 0.1, center.y, { steps: 10, delay: 30 });
  const dragTransform = await page
    .locator('.player-deck__slide--current')
    .evaluate((element) => getComputedStyle(element).transform);
  expect(dragTransform).not.toBe('none');
  const dragX = Number(/matrix\([^)]*,\s*([-\d.]+),\s*0\)/.exec(dragTransform)?.[1] ?? NaN);
  expect(Math.abs(dragX)).toBeGreaterThan(width * 0.07);
  expect(page.url()).not.toContain('second-radio');
  await page.waitForTimeout(180);
  await page.mouse.up();
  await page.waitForTimeout(100);
  await expect(page.locator('.public-hero__title')).toHaveText('Ночной трамвай');
  expect(page.url()).not.toContain('second-radio');
  await waitSettled(page);
  const restTransform = await page
    .locator('.player-deck__slide--current')
    .evaluate((element) => getComputedStyle(element).transform);
  expect(['none', 'matrix(1, 0, 0, 1, 0, 0)']).toContain(restTransform);
  expect(connections()).toBe(0);

  // Commit свайпом влево (следующая станция) с промежуточным кадром.
  await dragWithMouse(page, center, -width * 0.3, { steps: 10, delay: 16 });
  await page.waitForTimeout(40);
  await expect(page).toHaveURL(/\/second-radio\/$/);
  await expect(page.locator('.player-deck__slide--outgoing')).toHaveCount(1);
  await waitSettled(page);
  await expect(page.locator('.player-deck__slide--outgoing')).toHaveCount(0);
  await expect(page.locator('.public-hero__title')).toHaveText('В эфире');
  await expect(page.locator('.player-deck__preview[data-preview-slug="vanilla-dream"]')).toHaveCount(1);

  // Быстрый flick вправо (предыдущая станция).
  const newStage = await page.locator('.player-deck__stage').boundingBox();
  const newCenter = {
    x: (newStage?.x ?? 0) + (newStage?.width ?? 0) / 2,
    y: (newStage?.y ?? 0) + (newStage?.height ?? 0) / 2,
  };
  await dragWithMouse(page, newCenter, 70, { steps: 3, delay: 16 });
  await expect(page).toHaveURL(/\/vanilla-dream\/$/, { timeout: 3000 });
  await waitSettled(page);

  // Стрелки и клавиатура используют тот же контроллер и направление.
  await page.getByRole('button', { name: 'Следующая станция' }).click();
  await expect(page).toHaveURL(/\/second-radio\/$/);
  await waitSettled(page);
  await page.keyboard.press('ArrowRight');
  await expect(page).toHaveURL(/\/third-radio\/$/);
  await waitSettled(page);
  await page.keyboard.press('ArrowLeft');
  await expect(page).toHaveURL(/\/second-radio\/$/);
  await waitSettled(page);

  // Быстрые A→B→C до завершения анимации: побеждает последняя станция.
  await page.getByRole('button', { name: 'Следующая станция' }).click();
  await page.waitForTimeout(90);
  await page.getByRole('button', { name: 'Следующая станция' }).click();
  await expect(page).toHaveURL(/\/vanilla-dream\/$/);
  await waitSettled(page);
  await expect(page.locator('.public-hero__title')).toHaveText('Ночной трамвай');
  await expect(page.locator('.player-deck__slide--outgoing')).toHaveCount(0);
  await expect(page.locator('.player-deck__slide')).toHaveCount(1);
  await expect(page.locator('audio')).toHaveCount(1);

  // Клик после drag не активирует кнопку под пальцем.
  const playBox = await page.locator('.play-fab').boundingBox();
  const startX = (playBox?.x ?? center.x) - 110;
  const startY = playBox?.y ?? center.y;
  await page.mouse.move(startX, startY);
  await page.mouse.down();
  await page.mouse.move(startX + 55, startY, { steps: 5, delay: 25 });
  await page.mouse.move((playBox?.x ?? startX) + 25, (playBox?.y ?? startY) + 25, { steps: 5, delay: 25 });
  await page.waitForTimeout(160);
  await page.mouse.up();
  await waitSettled(page);
  await expect(page.locator('.play-fab')).toHaveAttribute('aria-label', 'Слушать эфир');
  expect(await page.locator('audio').evaluate((el: HTMLAudioElement) => el.hasAttribute('src'))).toBe(false);
});

test('local playback keeps one audio, preserves volume and intent across stations; pause does not autoplay', async ({
  page,
  request,
  context,
}) => {
  await addStation(request, { slug: 'second-radio', name: 'Второе радио', desired: 'playing' });
  const { streams } = await publishAudio(page);
  await page.goto('/');
  await expect(page.locator('.public-hero__title')).toHaveText('Ночной трамвай');
  await expect(page.locator('.play-fab')).toHaveAttribute('aria-label', 'Слушать эфир');

  // Громкость через компактный popover.
  await page.locator('.player-volume__toggle').click();
  const range = page.locator('.player-volume__popover .volume__range');
  await range.evaluate((element) => {
    const input = element as HTMLInputElement;
    const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')?.set;
    setter?.call(input, '0.42');
    input.dispatchEvent(new Event('input', { bubbles: true }));
  });
  await page.locator('.player-volume__toggle').click();

  await page.locator('.play-fab').click();
  await expect(page.locator('.public-hero__controls-title')).toHaveText('Слушаете эфир', { timeout: 10_000 });
  await expect(page.locator('.play-fab')).toHaveAttribute('aria-label', 'Прекратить прослушивание');
  await expect(page.locator('audio')).toHaveCount(1);
  await expect
    .poll(async () => page.locator('audio').evaluate((el: HTMLAudioElement) => el.currentSrc || el.src))
    .toContain('/vanilla-dream/radio.mp3');
  await expect.poll(async () => page.locator('audio').evaluate((el: HTMLAudioElement) => el.volume)).toBeCloseTo(0.42, 2);

  // Переключение во время прослушивания: старый звук закрыт, новый подключён, громкость сохранена.
  await page.getByRole('button', { name: 'Следующая станция' }).click();
  await expect(page).toHaveURL(/\/second-radio\/$/);
  await expect(page.locator('.public-hero__title')).toHaveText('В эфире');
  await expect
    .poll(async () => page.locator('audio').evaluate((el: HTMLAudioElement) => el.currentSrc || el.src))
    .toContain('/second-radio/radio.mp3');
  await expect(page.locator('audio')).toHaveCount(1);
  await expect.poll(async () => page.locator('audio').evaluate((el: HTMLAudioElement) => el.volume)).toBeCloseTo(0.42, 2);
  expect(streams).toContain('/vanilla-dream/radio.mp3');
  expect(streams).toContain('/second-radio/radio.mp3');

  // Пауза → переключение не запускает новый звук.
  await page.locator('.play-fab').click();
  await expect(page.locator('.public-hero__controls-title')).toHaveText('Слушать эфир');
  await page.getByRole('button', { name: 'Предыдущая станция' }).click();
  await expect(page).toHaveURL(/\/vanilla-dream\/$/);
  await expect(page.locator('.public-hero__title')).toHaveText('Ночной трамвай');
  await page.waitForTimeout(400);
  expect(await page.locator('audio').evaluate((el: HTMLAudioElement) => el.hasAttribute('src'))).toBe(false);
  await expect(page.locator('.public-hero__controls-title')).toHaveText('Слушать эфир');

  // Серверное состояние не изменено публичными действиями.
  const state = await request.get(`${BASE}/api/admin/stations/vanilla-dream/station/state`, {
    headers: COOKIE,
  });
  expect((await state.json()).desired).toBe('playing');

  // Back/forward возвращает canonical slug.
  await page.goBack();
  await expect(page).toHaveURL(/\/second-radio\/$/);
  await page.goForward();
  await expect(page).toHaveURL(/\/vanilla-dream\/$/);

  // Вторая вкладка независима.
  const other = await context.newPage();
  await other.goto(`${BASE}/second-radio/`);
  await expect(other.locator('.public-hero__title')).toHaveText('В эфире');
  await expect(page.locator('.public-hero__title')).toHaveText('Ночной трамвай');
  await other.close();
});

test('autoplay blocked and stopped station states stay honest and actionable', async ({ page, request }) => {
  await page.addInitScript(() => {
    const original = HTMLMediaElement.prototype.play;
    let blocked = true;
    HTMLMediaElement.prototype.play = function play(this: HTMLMediaElement) {
      if (blocked) {
        blocked = false;
        return Promise.reject(new DOMException('blocked', 'NotAllowedError'));
      }
      return original.call(this);
    };
  });
  await page.route('**/radio.mp3*', (route) =>
    route.fulfill({ contentType: 'audio/mpeg', body: audioFrame() }),
  );
  await page.goto('/');
  await expect(page.locator('.public-hero__title')).toHaveText('Ночной трамвай');
  await page.locator('.play-fab').click();
  await expect(page.locator('.play-fab')).toHaveAttribute('aria-label', 'Запустить воспроизведение');
  await expect(page.locator('.public-hero__controls-title')).toHaveText('Нажмите, чтобы продолжить');
  await expect(page.getByText(/Браузер остановил воспроизведение/)).toBeVisible();
  await page.locator('.play-fab').click();
  await expect(page.locator('.play-fab')).toHaveAttribute('aria-label', /Прекратить прослушивание|Отменить подключение/);

  // Остановленная станция.
  await request.get(`${BASE}/api/mock/station?desired=stopped`);
  await page.reload();
  await expect(page.locator('.public-hero__title')).toHaveText('Не в эфире');
  await expect(page.locator('.public__top .status-pill')).toContainText('Не в эфире');
  await expect(page.locator('.public-hero__artist')).toContainText('Вещание приостановлено');
  await expect(page.locator('.play-fab')).toBeDisabled();
  await expect(page.locator('.play-fab')).toHaveAttribute('aria-label', 'Не в эфире');
  await expect(page.locator('.player-card__cover .art-fallback')).toBeVisible();
  await expect(page.locator('.public-hero__progress')).toHaveCount(0);

  await openSheet(page);
  await expect(page.locator('.player-links__note')).toContainText('Эфир остановлен');
  await expect(page.locator('.link-row--primary')).toBeVisible();
  await page.getByRole('tab', { name: 'Очередь' }).click();
  await expect(page.locator('.sheet-state')).toContainText('Эфир остановлен');
  await page.getByRole('tab', { name: 'О станции' }).click();
  await expect(page.locator('.station-about__facts')).toContainText('Эфир остановлен');
});

test('sheet click, keyboard, drag, pointercancel, escape, focus trap and reduced motion', async ({
  page,
  request,
}) => {
  await page.goto('/');
  const handle = page.getByRole('button', { name: 'Открыть подробности' });
  await handle.focus();
  await page.keyboard.press('Enter');
  await waitSettled(page);
  await expect(page.locator('.player')).toHaveAttribute('data-sheet-snap', 'half');

  // Свайп ручки 1:1: панель следует за pointer до отпускания.
  const handleBox = await page.locator('.player-sheet__handle').boundingBox();
  const x = (handleBox?.x ?? 0) + (handleBox?.width ?? 0) / 2;
  const y = (handleBox?.y ?? 0) + (handleBox?.height ?? 0) / 2;
  await page.mouse.move(x, y);
  await page.mouse.down();
  await page.mouse.move(x, y - 120, { steps: 6, delay: 12 });
  const offsetDuring = await page
    .locator('.player')
    .evaluate((element) => Number.parseFloat(getComputedStyle(element).getPropertyValue('--sheet-offset')));
  expect(offsetDuring).toBeLessThan(768 - 260);
  await page.mouse.move(x, y - 280, { steps: 6, delay: 12 });
  await page.mouse.up();
  await waitSettled(page);
  await expect(page.locator('.player')).toHaveAttribute('data-sheet-snap', 'full');
  await expect(page.locator('.player-sheet')).toHaveAttribute('aria-modal', 'true');

  // Focus trap: Tab остаётся внутри шторки.
  for (let index = 0; index < 8; index += 1) {
    await page.keyboard.press('Tab');
    const inside = await page.evaluate(() => {
      const sheet = document.querySelector('.player-sheet');
      return Boolean(sheet && document.activeElement && sheet.contains(document.activeElement));
    });
    expect(inside).toBe(true);
  }

  // Локальный Play/Stop доступен из full header без закрытия шторки.
  await page.locator('.player-sheet__header .play-fab').click();
  // Без route звук может перейти в connecting; проверяем, что кнопка остаётся доступной.
  await expect(page.locator('.player-sheet__header .play-fab')).toBeEnabled();

  // pointercancel во время drag: возврат к исходному snap без зависания.
  const hb = await page.locator('.player-sheet__handle').boundingBox();
  await page.mouse.move((hb?.x ?? 0) + (hb?.width ?? 0) / 2, (hb?.y ?? 0) + (hb?.height ?? 0) / 2);
  await page.mouse.down();
  await page.mouse.move((hb?.x ?? 0) + 10, (hb?.y ?? 0) + 140, { steps: 6, delay: 15 });
  await page.dispatchEvent('.player-sheet__handle', 'pointercancel', {
    pointerId: 1,
    pointerType: 'mouse',
    clientX: (hb?.x ?? 0) + 10,
    clientY: (hb?.y ?? 0) + 140,
  });
  await page.mouse.up();
  await waitSettled(page);
  await expect(page.locator('.player')).toHaveAttribute('data-sheet-snap', 'full');

  await page.keyboard.press('Escape');
  await waitSettled(page);
  await expect(page.locator('.player')).toHaveAttribute('data-sheet-snap', 'collapsed');
  await expect(page.locator('.player-sheet__handle')).toBeFocused();

  // Reduced motion: без slide/travel, но те же семантики и доступность.
  const reduced = await page.context().newPage();
  await reduced.emulateMedia({ reducedMotion: 'reduce' });
  await reduced.goto(`${BASE}/`);
  await expect(reduced.locator('.public-hero__title')).toHaveText('Ночной трамвай');
  await reduced.getByRole('button', { name: 'Открыть подробности' }).click();
  await reduced.waitForTimeout(40);
  await expect(reduced.locator('.player')).toHaveAttribute('data-sheet-snap', 'half');
  expect(
    await reduced.locator('.player-sheet').evaluate((element) => {
      const rect = element.getBoundingClientRect();
      return Math.abs(rect.top - window.innerHeight * 0.55) < 6;
    }),
  ).toBe(true);
  await reduced.keyboard.press('Escape');
  await reduced.waitForTimeout(40);
  await expect(reduced.locator('.player')).toHaveAttribute('data-sheet-snap', 'collapsed');
  await reduced.close();
});

test('low viewport skips half, and resize keeps the sheet meaningful and on screen', async ({ page }) => {
  await page.setViewportSize({ width: 320, height: 568 });
  await page.goto('/');
  await expect(page.locator('.public-hero__title')).toHaveText('Ночной трамвай');
  await page.getByRole('button', { name: 'Открыть подробности' }).click();
  await waitSettled(page);
  await expect(page.locator('.player')).toHaveAttribute('data-sheet-snap', 'full');
  const fullBox = await page.locator('.player-sheet').boundingBox();
  expect(fullBox?.y ?? 0).toBeGreaterThanOrEqual(0);
  expect((fullBox?.y ?? 0) + 56).toBeLessThan(568);
  await page.keyboard.press('Escape');
  await waitSettled(page);

  await page.setViewportSize({ width: 1366, height: 768 });
  await page.getByRole('button', { name: 'Открыть подробности' }).click();
  await waitSettled(page);
  await expect(page.locator('.player')).toHaveAttribute('data-sheet-snap', 'half');
  // 200%-подобный низкий viewport: half недоступен, шторка остаётся видимой.
  await page.setViewportSize({ width: 683, height: 384 });
  await page.waitForTimeout(80);
  await expect(page.locator('.player')).toHaveAttribute('data-sheet-snap', 'full');
  const resizedBox = await page.locator('.player-sheet').boundingBox();
  expect(resizedBox?.y ?? -1).toBeGreaterThanOrEqual(0);
  expect(resizedBox?.y ?? 999).toBeLessThan(384 * 0.2);
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1)).toBe(true);
});

test('tabs: links origin/copy, queue live updates/errors, history time/load-more/errors, about facts', async ({
  page,
  request,
}) => {
  await page.request.get(`${BASE}/api/mock/origins`);
  await page.goto('/');
  await expect(page.locator('.public-hero__title')).toHaveText('Ночной трамвай');
  await openSheet(page, 'full');

  // Ссылки: основной домен первым, резерв раскрывается, copy только по факту clipboard.
  await expect(page.getByRole('tab', { name: 'Ссылки' })).toHaveAttribute('aria-selected', 'true');
  const primary = page.locator('.player-links section').first();
  await expect(primary.locator('.link-group__role')).toHaveText('Основной адрес');
  await expect(primary.locator('.link-group__origin')).toHaveText('radio.example');
  await expect(primary.locator('.link-row')).toHaveCount(4);
  const mp3Url = 'https://radio.example/vanilla-dream/radio.mp3';
  const mp3Row = primary.locator('.link-row').filter({ hasText: mp3Url });
  await mp3Row.locator('button.copy-btn').click();
  await expect(mp3Row.locator('button.copy-btn')).toHaveAttribute('aria-label', 'Скопировано');
  expect(await page.evaluate(() => navigator.clipboard.readText())).toBe(mp3Url);
  const details = page.locator('.player-links details');
  await expect(details).not.toHaveAttribute('open', '');
  await details.locator('summary').click();
  await expect(details).toHaveAttribute('open', '');
  const reserve = details.locator('.link-group');
  await expect(reserve.locator('.link-group__role')).toHaveText('Резервный адрес');
  await expect(reserve.locator('.link-row__url').first()).toHaveText(
    'https://reserve.example/vanilla-dream/radio.mp3',
  );
  await expect(page.getByRole('link', { name: 'Панель управления' })).toBeVisible();
  await expect(page.locator('.player-sheet')).not.toContainText(/token|invite|reset/i);

  // Очередь: загружается только при открытом разделе, реальные позиции и текущий трек.
  let queueRequests = 0;
  page.on('request', (req) => {
    if (new URL(req.url()).pathname.endsWith('/queue')) queueRequests += 1;
  });
  await page.getByRole('tab', { name: 'Очередь' }).click();
  await expect(page.locator('.sheet-track-row--current')).toContainText('Ночной трамвай');
  await expect(page.locator('.sheet-queue__list .sheet-track-row')).toHaveCount(4);
  await expect(page.locator('.sheet-track-row__position')).toHaveText(['1', '2', '3', '4']);
  await expect(page.locator('.sheet-queue__list')).toContainText('Тихий сигнал');
  await expect(page.locator('.sheet-queue')).toContainText('Порядок может измениться');
  await expect(page.locator('.sheet-queue button')).toHaveCount(0);
  expect(queueRequests).toBeGreaterThanOrEqual(1);
  const beforeAdvance = queueRequests;
  await page.request.get(`${BASE}/api/mock/advance`);
  await expect(page.locator('.sheet-track-row--current')).toContainText('Тихий сигнал', { timeout: 8000 });
  await expect.poll(() => queueRequests).toBeGreaterThan(beforeAdvance);
  await expect(page.locator('.sheet-queue__list')).toContainText('Полночь на кухне');

  // История: браузерное время, «Показать ещё», обновление на новом треке.
  await page.getByRole('tab', { name: 'История' }).click();
  await expect(page.getByRole('heading', { name: 'Недавно в эфире' })).toBeVisible();
  await expect(page.locator('.public-history__row')).toHaveCount(2);
  await expect(page.locator('.public-history__row').first()).toContainText('Тихий сигнал');
  const historyRow = page.locator('.public-history__row').first();
  await expect(historyRow.locator('.public-history__time')).toHaveText(
    new Intl.DateTimeFormat('ru-RU', { hour: '2-digit', minute: '2-digit' }).format(
      new Date((await (await request.get(`${BASE}/api/public/stations/vanilla-dream/now-playing`)).json()).track.started_at),
    ),
  );
  await page.request.get(`${BASE}/api/mock/advance`);
  await expect(page.locator('.public-history__row').first()).toContainText('Полночь на кухне', { timeout: 8000 });

  // О станции: реальные данные, unknown слушателей не становится 0.
  await page.getByRole('tab', { name: 'О станции' }).click();
  const about = page.locator('.station-about');
  await expect(about.locator('.station-logo')).toBeVisible();
  await expect(about).toContainText('Vanilla Dream Radio');
  await expect(about).toContainText('Круглосуточный сиреневый эфир');
  await expect(about).toContainText('Eclectic');
  await expect(about).toContainText('В эфире');
  await expect(about).toContainText('Битрейт');
  await expect(about).toContainText('кбит/с');
  await expect(about).toContainText('Слушатели');
  await expect(about).not.toContainText(/ANU|LfDR|QRNG|sqlite|\/srv\//i);
});

test('queue and history empty/error/load-more and station switch reset stale data', async ({
  page,
  request,
}) => {
  await addStation(request, { slug: 'second-radio', name: 'Второе радио', desired: 'playing' });
  await page.goto('/');
  await openSheet(page, 'full');

  // Ошибка истории с retry.
  let failHistory = true;
  await page.route('**/api/public/stations/vanilla-dream/history*', (route) => {
    if (failHistory) return route.fulfill({ status: 500, body: 'boom' });
    const limit = Number(new URL(route.request().url()).searchParams.get('limit') ?? 6);
    const total = Array.from({ length: 10 }, (_, index) => ({
      id: `h${index}`,
      track_id: `t${index + 1}`,
      title: `Трек ${index + 1}`,
      artist: 'Исполнитель',
      album: null,
      cover_url: null,
      started_at: '2026-11-26T10:00:00Z',
      ended_at: null,
      source_kind: 'library',
      source_ref: 'library',
    }));
    return route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({ items: total.slice(0, Math.min(limit, total.length)) }),
    });
  });
  await page.getByRole('tab', { name: 'История' }).click();
  await expect(page.locator('.sheet-state--error')).toContainText('История временно недоступна');
  failHistory = false;
  await page.getByRole('button', { name: 'Повторить' }).click();
  await expect(page.locator('.public-history__row')).toHaveCount(6);
  await page.getByRole('button', { name: 'Показать ещё' }).click();
  await expect(page.locator('.public-history__row')).toHaveCount(10);
  await expect(page.getByRole('button', { name: 'Показать ещё' })).toHaveCount(0);
  await page.locator('.player-sheet__body').evaluate((element) => {
    element.scrollTop = 120;
  });
  const scrollBefore = await page.locator('.player-sheet__body').evaluate((element) => element.scrollTop);
  expect(scrollBefore).toBeGreaterThan(0);

  // Смена станции при открытой шторке сохраняет snap/tab, сбрасывает данные и scroll.
  await page.keyboard.press('Escape');
  await waitSettled(page);
  await openSheet(page, 'half');
  await page.getByRole('tab', { name: 'История' }).click();
  await expect(page.locator('.public-history__row').first()).toBeVisible();
  await page.locator('.public-switcher__trigger').click();
  await page.getByRole('listbox', { name: 'Список радиостанций' })
    .getByRole('option', { name: /Второе радио/ }).click();
  await expect(page).toHaveURL(/\/second-radio\/$/);
  await expect(page.locator('.player')).toHaveAttribute('data-sheet-snap', 'half');
  await expect(page.getByRole('tab', { name: 'История' })).toHaveAttribute('aria-selected', 'true');
  await expect(page.locator('.sheet-state')).toContainText('История пока пуста');
  await expect(page.locator('.public-history__row')).toHaveCount(0);
  expect(await page.locator('.player-sheet__body').evaluate((element) => element.scrollTop)).toBe(0);

  // Очередь: ошибка и пустая очередь на текущей станции.
  await page.keyboard.press('Escape');
  await waitSettled(page);
  await page.goto('/vanilla-dream/');
  await openSheet(page, 'full');
  let failQueue = true;
  await page.route('**/api/public/stations/vanilla-dream/queue', (route) => {
    if (failQueue) return route.fulfill({ status: 503, body: 'unavailable' });
    return route.continue();
  });
  await page.getByRole('tab', { name: 'Очередь' }).click();
  await expect(page.locator('.sheet-state--error')).toContainText('Очередь временно недоступна');
  failQueue = false;
  await page.getByRole('button', { name: 'Повторить' }).click();
  await expect(page.locator('.sheet-queue__list')).toContainText('Тихий сигнал');
  await page.unroute('**/api/public/stations/vanilla-dream/queue');
  await request.get(`${BASE}/api/mock/queue?ids=`);
  await expect(page.locator('.sheet-state')).toContainText('Следующие треки пока не запланированы', { timeout: 8000 });
});

test('sheet tabs persist per browser tab and queue/history requests stop while closed', async ({
  page,
  request,
  context,
}) => {
  await page.goto('/');
  let historyRequests = 0;
  page.on('request', (req) => {
    if (new URL(req.url()).pathname.endsWith('/history')) historyRequests += 1;
  });
  await page.waitForTimeout(300);
  expect(historyRequests).toBe(0);
  await openSheet(page, 'full');
  await page.getByRole('tab', { name: 'История' }).click();
  await expect(page.locator('.public-history__row')).toHaveCount(2);
  const firstCount = historyRequests;
  await page.keyboard.press('Escape');
  await waitSettled(page);
  await page.waitForTimeout(250);
  expect(historyRequests).toBe(firstCount);

  // Перезагрузка в той же вкладке сохраняет последний раздел.
  await page.reload();
  await expect(page.locator('.public-hero__title')).toHaveText('Ночной трамвай');
  await openSheet(page, 'half');
  await expect(page.getByRole('tab', { name: 'История' })).toHaveAttribute('aria-selected', 'true');

  // Новая вкладка начинается со «Ссылок».
  const other = await context.newPage();
  await other.goto(`${BASE}/`);
  await openSheet(other, 'half');
  await expect(other.getByRole('tab', { name: 'Ссылки' })).toHaveAttribute('aria-selected', 'true');
  await other.close();
});

test('late cover A is ignored after switching to B and background keeps at most two layers', async ({
  page,
  request,
}) => {
  await addStation(request, { slug: 'second-radio', name: 'Второе радио', desired: 'playing' });
  let releaseCover!: () => void;
  const holdCover = new Promise<void>((resolve) => {
    releaseCover = resolve;
  });
  let coverCalls = 0;
  await page.route('**/mock-cover.svg*', async (route) => {
    coverCalls += 1;
    await holdCover;
    return route.fulfill({
      status: 200,
      contentType: 'image/svg+xml',
      body: `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 600 600"><rect width="600" height="600" fill="#ffffff"/></svg>`,
    });
  });
  await page.goto('/');
  await expect(page.locator('.public-hero__title')).toHaveText('Ночной трамвай');
  // Fallback доступен сразу, пока обложка ещё не декодирована.
  await expect(page.locator('.public-hero__cover .artwork')).toHaveAttribute('data-artwork-state', 'pending');
  await expect(page.locator('.public-hero__cover .art-fallback__glyph')).toBeVisible();
  await expect(page.locator('.play-fab')).toBeEnabled();

  await page.getByRole('button', { name: 'Следующая станция' }).click();
  await expect(page).toHaveURL(/\/second-radio\/$/);
  await expect(page.locator('.public-hero__title')).toHaveText('В эфире');
  releaseCover();
  await page.waitForTimeout(700);
  // Запоздалая обложка предыдущей станции не попадает в текущую карточку B.
  await expect(page.locator('.public-hero__cover .artwork')).toHaveAttribute('data-artwork-state', 'no-art');
  await expect(page.locator('.player-card__cover img')).toHaveCount(0);
  await page.waitForTimeout(600);
  await expect(page.locator('.player-bg__layer')).toHaveCount(1);
  expect(coverCalls).toBeGreaterThanOrEqual(1);
});

test('about shows unknown listeners without converting them to zero', async ({ page, request }) => {
  await page.route('**/api/public/stations/vanilla-dream/now-playing', async (route) => {
    const response = await page.request.get(`${BASE}/api/public/stations/vanilla-dream/now-playing`);
    const snapshot = await response.json();
    snapshot.listeners = { available: false, count: null };
    snapshot.stats_available = false;
    snapshot.station.bitrate = null;
    await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(snapshot) });
  });
  await page.route('**/api/public/stations/vanilla-dream/events', (route) =>
    route.abort(),
  );
  await page.goto('/');
  await openSheet(page, 'full');
  await page.getByRole('tab', { name: 'О станции' }).click();
  const about = page.locator('.station-about');
  await expect(about).toContainText('Слушатели');
  await expect(about).toContainText('нет данных');
  await expect(about).not.toContainText('0 слушател');
  await expect(about).not.toContainText('Битрейт');
});

test('primary failure after A works, switching to B uses reserve for metadata, history, queue and links', async ({
  page,
  request,
}) => {
  await request.get(`${BASE}/api/mock/reset`);
  await request.get(`${BASE}/api/mock/origins`);
  await addStation(request, { slug: 'second-radio', name: 'Второе радио', desired: 'playing' });
  let primaryDown = false;
  const reserveRequests: string[] = [];
  const audioRequests: string[] = [];
  const audio = audioFrame();
  await page.route('**/*', async (route) => {
    const url = new URL(route.request().url());
    if (url.hostname === 'reserve.example') reserveRequests.push(url.pathname + url.search);
    if (url.pathname.endsWith('/radio.mp3')) {
      audioRequests.push(url.origin + url.pathname);
      return route.fulfill({ status: 200, contentType: 'audio/mpeg', body: audio });
    }
    if (url.pathname.endsWith('/events')) {
      return route.fulfill({ status: 200, contentType: 'text/event-stream', body: ': connected\n\n' });
    }
    if (
      primaryDown &&
      url.hostname === 'radio.example' &&
      url.pathname.startsWith('/api/public/stations/')
    ) {
      return route.abort('failed');
    }
    const response = await page.request.get(`${BASE}${url.pathname}${url.search}`);
    if (url.hostname === 'reserve.example') {
      // Ответы мока содержат локальный origin; для проверки CORS/данных этого достаточно,
      // а запросы к резервному origin фиксируются выше.
    }
    return route.fulfill({ response });
  });

  await page.goto('https://radio.example/');
  await expect(page.locator('.public-hero__title')).toHaveText('Ночной трамвай');
  await page.locator('.public-hero__controls .play-fab').click();
  await expect(page.locator('.public-hero__controls-title')).toHaveText('Слушаете эфир', { timeout: 12000 });

  primaryDown = true;
  await expect.poll(() => reserveRequests.some((path) => path.startsWith('/api/public/stations/vanilla-dream/now-playing')))
    .toBe(true);

  await page.getByRole('button', { name: 'Следующая станция' }).click();
  await expect(page).toHaveURL(/\/second-radio\/$/);
  await expect(page.locator('.public-hero__title')).toHaveText('В эфире', { timeout: 12000 });
  await expect.poll(() => reserveRequests.some((path) => path.startsWith('/api/public/stations/second-radio/now-playing')))
    .toBe(true);

  await openSheet(page, 'full');
  await page.getByRole('tab', { name: 'Очередь' }).click();
  await expect.poll(() => reserveRequests.some((path) => path.startsWith('/api/public/stations/second-radio/queue')))
    .toBe(true);
  await page.getByRole('tab', { name: 'История' }).click();
  await expect.poll(() => reserveRequests.some((path) => path.startsWith('/api/public/stations/second-radio/history')))
    .toBe(true);
  await page.getByRole('tab', { name: 'Ссылки' }).click();
  await expect(page.locator('.link-group__origin').first()).toHaveText('radio.example');
  await expect(page.locator('.link-group__role').first()).toHaveText('Основной адрес');
  const details = page.locator('.link-groups details');
  await details.locator('summary').click();
  await expect(details.locator('.link-row__url').first()).toHaveText(
    'https://reserve.example/second-radio/radio.mp3',
  );
  await expect.poll(() => audioRequests.some((item) => item === 'https://reserve.example/second-radio/radio.mp3'))
    .toBe(true);
  await expect(page.locator('audio')).toHaveCount(1);
});

test('20 station switches with sheet open/close do not accumulate audio, layers or DOM', async ({
  page,
  request,
}) => {
  for (const [slug, name] of [
    ['a-radio', 'Альфа'],
    ['b-radio', 'Бета'],
    ['c-radio', 'Гамма'],
  ] as const) {
    await addStation(request, { slug, name, desired: 'playing' });
  }
  await publishAudio(page);
  await page.goto('/');
  await expect(page.locator('.public-hero__title')).toHaveText('Ночной трамвай');
  const initialNodes = await page.evaluate(() => document.querySelectorAll('*').length);
  for (let index = 0; index < 20; index += 1) {
    await page.getByRole('button', { name: 'Следующая станция' }).click();
    await page.getByRole('button', { name: 'Открыть подробности' }).click({ force: true }).catch(() => undefined);
    await page.keyboard.press('Escape');
    await page.waitForTimeout(35);
  }
  await waitSettled(page);
  await expect(page.locator('audio')).toHaveCount(1);
  await expect(page.locator('.player-deck__slide')).toHaveCount(1);
  await expect(page.locator('.player-bg__layer').first()).toBeVisible();
  expect(await page.locator('.player-bg__layer').count()).toBeLessThanOrEqual(2);
  await expect(page.getByRole('tab')).toHaveCount(0); // collapsed / or 4 when open; no duplicates
  const finalNodes = await page.evaluate(() => document.querySelectorAll('*').length);
  expect(finalNodes).toBeLessThan(initialNodes + 120);
});
