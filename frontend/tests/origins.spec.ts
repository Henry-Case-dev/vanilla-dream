import { expect, test, type Page } from '@playwright/test';

const local = 'http://127.0.0.1:4199';
const primary = 'https://radio.example';
const reserve = 'https://reserve.example';
const extra = 'https://a-very-long-reserve-domain-for-a-small-screen.radio.example';
const shots = process.env.VD_WEB_SHOTS;
const ADMIN_PATH = '/admin/stations/vanilla-dream';
const PUBLIC_SUFFIXES = ['/vanilla-dream/radio.mp3', '/vanilla-dream/radio.m3u', '/vanilla-dream/radio.pls'];
const ADMIN_SUFFIXES = [
  ...PUBLIC_SUFFIXES,
  '/vanilla-dream/',
  '/api/public/stations/vanilla-dream/now-playing',
];
const origins = [primary, reserve, extra].map((origin) => ({
  origin, id: new URL(origin).hostname, label: new URL(origin).hostname, primary: origin === primary,
}));

test.beforeEach(async ({ context, request }) => {
  await request.get(`${local}/api/mock/reset`);
  await context.addCookies([{ name: 'mock_session', value: '1', url: local }]);
});

async function station(page: Page) {
  const snapshot = await (await page.request.get(`${local}/api/public/stations/vanilla-dream/now-playing`)).json();
  snapshot.station.public_origins = origins;
  snapshot.station.base_url = primary;
  snapshot.station.stream_url = `${primary}/vanilla-dream/radio.mp3`;
  snapshot.station.m3u_url = `${primary}/vanilla-dream/radio.m3u`;
  snapshot.station.pls_url = `${primary}/vanilla-dream/radio.pls`;
  return snapshot;
}

async function checkWidth(page: Page) {
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
}

async function openPublicLinks(page: Page) {
  await page.getByRole('button', { name: 'Открыть подробности' }).click();
  await page.waitForTimeout(380);
  await page.getByRole('button', { name: 'Развернуть подробности' }).click();
  await page.waitForTimeout(380);
  await page.getByRole('tab', { name: 'Ссылки' }).click();
}

async function closePublicSheet(page: Page) {
  await page.keyboard.press('Escape');
  await page.waitForTimeout(380);
}

for (const [width, height] of [[1920, 1080], [1366, 768], [390, 844]]) {
  test(`links, manual DNS check, empty/error states and draft at ${width}`, async ({ page }) => {
    const errors: string[] = [];
    page.on('pageerror', (error) => errors.push(error.message));
    page.on('console', (message) => { if (message.type() === 'error') errors.push(message.text()); });
    await page.setViewportSize({ width, height });
    const snapshot = await station(page);
    await page.route('**/api/public/stations/vanilla-dream/events', (route) => route.fulfill({
      contentType: 'text/event-stream', body: ': connected\n\n',
    }));
    await page.route('**/api/public/stations/vanilla-dream/now-playing', (route) => route.fulfill({ json: snapshot }));
    for (const path of ['/', ADMIN_PATH]) {
      await page.goto(path);
      if (path === '/') {
        // Публичный hero без декоративного eyebrow; статус эфира остаётся в шапке.
        await expect(page.locator('.public .eyebrow')).toHaveCount(0);
        await expect(page.locator('.public__top .status-pill')).toBeVisible();
        await openPublicLinks(page);
      }
      const block = page.locator('.link-groups');
      await expect(block.locator('.link-group__role').first()).toHaveText('Основной адрес');
      const details = block.locator('details');
      await expect(details.locator('.link-group').first()).toBeHidden();
      await details.locator('summary').press('Enter');
      await expect(details.locator('.link-group')).toHaveCount(2);
      const urls = path === ADMIN_PATH ? ADMIN_SUFFIXES : [...PUBLIC_SUFFIXES, '/vanilla-dream/'];
      for (const [index, base] of [primary, reserve, extra].entries()) {
        const group = block.locator('.link-group').nth(index);
        await expect(group.locator('.link-row')).toHaveCount(urls.length);
        for (const suffix of urls) {
          const row = group.locator('.link-row').filter({ has: page.getByText(base + suffix, { exact: true }) });
          await expect(row.locator('a')).toHaveAttribute('href', base + suffix);
          await expect(row.locator('a')).toHaveAttribute('target', '_blank');
          await row.locator('button').click();
          await expect(row.locator('button')).toHaveAttribute('aria-label', 'Скопировано');
          expect(await page.evaluate(() => navigator.clipboard.readText())).toBe(base + suffix);
        }
      }
      await checkWidth(page);
      if (shots) await block.screenshot({ path: `${shots}/${path === '/' ? 'public' : 'overview'}-${width}.png` });
    }

    let release!: () => void;
    const hold = new Promise<void>((resolve) => { release = resolve; });
    let state = 'empty';
    let posts = 0;
    const adminStatus = (observed = false) => ({
      config_only: true,
      origins: state === 'empty'
        ? []
        : origins.map((entry, index) => ({
            ...entry,
            status: observed ? ['online', 'dns_error', 'degraded'][index] : 'unknown',
            checked_at: observed ? new Date().toISOString() : null,
            detail: observed
              ? {
                  A: { status: index === 1 ? 'offline' : 'online', addresses: index === 1 ? [] : ['192.0.2.15'] },
                  https: index === 1 ? undefined : {
                    http_status: 200,
                    certificate_status: index === 2 ? 'expiring' : 'valid',
                    certificate_expires_at: '2027-06-01T00:00:00.000Z',
                  },
                  AAAA: { status: index === 2 ? 'unknown' : 'offline', addresses: [] },
                  broadcast: index === 0
                    ? { state: 'on_air', desired: 'playing', status: 'on_air', stream_ok: true }
                    : index === 2
                      ? { state: 'degraded', desired: 'playing', status: 'on_air', stream_ok: false }
                      : { state: 'unknown', desired: null, status: null, stream_ok: null },
                  observers: index === 2
                    ? [
                        {
                          server: '1.1.1.1',
                          A: { status: 'online', addresses: ['192.0.2.15'] },
                          AAAA: { status: 'offline', addresses: [] },
                        },
                        {
                          server: '8.8.8.8',
                          A: { status: 'offline', addresses: [] },
                          AAAA: { status: 'offline', addresses: [] },
                        },
                      ]
                    : undefined,
                }
              : null,
          })),
      registration: {
        domain: 'radio.example',
        expires_at: null,
        never_expires: null,
        auto_renew: false,
        checked_at: observed ? new Date().toISOString() : null,
        last_success_at: observed ? new Date().toISOString() : null,
        error: 'renewal_unsupported',
      },
      hidden_primary: observed ? { status: 'online', serial: '42', checked_at: new Date().toISOString() } : null,
      providers: observed
        ? [
            {
              name: 'Secondary A',
              status: 'synchronized',
              delegated: true,
              servers: [
                {
                  name: 'ns1.example',
                  status: 'online',
                  serial: '42',
                  checked_at: new Date().toISOString(),
                  last_success_at: null,
                  reason: null,
                },
              ],
            },
            { name: 'Pending provider', status: 'pending', delegated: null, servers: [] },
          ]
        : ['Secondary A', 'Secondary B', 'Secondary C'].map(name => ({ name, status: 'unknown', servers: [] })),
      delegation: observed ? { status: 'synchronized', ns: ['ns1.example'], ds_present: false, checked_at: new Date().toISOString() } : null,
    });
    await page.route('**/api/platform/domains', async (route) => {
      await hold;
      const data = adminStatus(state === 'stale');
      if (state === 'stale') data.origins[0].status = 'stale';
      await route.fulfill({ json: state === 'error' ? {} : data });
    });
    await page.route('**/api/platform/domains/check', async (route) => {
      expect(route.request().method()).toBe('POST');
      expect(route.request().url()).toBe(`${local}/api/platform/domains/check`);
      posts++;
      await route.fulfill({ json: adminStatus(true) });
    });
    await page.goto('/admin/platform');
    const card = page.locator('.domains-card');
    await expect(card).toContainText('Загружаем адреса');
    if (shots) await card.screenshot({ path: `${shots}/loading-${width}.png` });
    release();
    await expect(card).toContainText('Адреса не настроены');
    if (shots) await card.screenshot({ path: `${shots}/empty-${width}.png` });
    const update = page.getByRole('button', { name: 'Обновить', exact: true }).first();
    state = 'error';
    await update.click();
    await expect(card).toContainText('Не удалось обновить список');
    if (shots) await card.screenshot({ path: `${shots}/error-${width}.png` });
    state = 'ready';
    await update.click();
    await expect(card.locator('.domain-row')).toHaveCount(3);
    const draft = page.getByLabel('Поиск: Часовой пояс расписания по умолчанию');
    await draft.fill('Черновик');
    await expect(card.locator('.domains-section--providers')).toContainText('не проверено');
    await expect(card).not.toContainText('0 из 3');
    await card.locator('.domain-card__details > summary').press('Enter');
    await card.getByRole('button', { name: 'Проверить' }).click();
    const rows = card.locator('.domain-row__status');
    await expect(rows).toHaveText(['Доступен', 'Ошибка DNS', 'Доступность различается']);
    expect(await rows.evaluateAll(nodes => nodes.map(node => getComputedStyle(node).color)))
      .toEqual(['rgb(114, 203, 160)', 'rgb(229, 139, 158)', 'rgb(224, 190, 131)']);
    await expect(card).toContainText('Проверено DNS-провайдеров: 1 из 2; готовы: 1');
    await expect(card).toContainText('192.0.2.15');
    await expect(card).toContainText('Наблюдатель 1.1.1.1: A: 192.0.2.15, AAAA: нет записи');
    await expect(card.locator('span[data-tone="danger"]').filter({ hasText: 'Наблюдатель 8.8.8.8: Ошибка DNS' }))
      .toHaveText('Наблюдатель 8.8.8.8: Ошибка DNS');
    await expect(card).toContainText('HTTPS: 200');
    await expect(card).toContainText('SOA serial: 42');
    await expect(card).toContainText('Проверено:');
    await expect(card).toContainText('Регистрация домена');
    await expect(card).toContainText('Автопродление не поддерживается.');
    // Broadcast is observed separately: the domain stays reachable while the stream is broken.
    await expect(card).toContainText('Эфир: В эфире');
    await expect(card).toContainText('Эфир: Поток не отвечает');
    await expect(card).toContainText('Сертификат: Действителен');
    await expect(card).toContainText('Сертификат: Истекает');
    await expect(card).toContainText('HTTPS проверяется с сервера платформы.');
    await card.locator('.dns-provider__details summary').first().press('Enter');
    await expect(card.getByText(/ns1.example: Доступен/)).toBeVisible();
    await expect(card.getByText(/Новые адреса/)).toBeVisible();
    await expect(draft).toHaveValue('Черновик');
    expect(posts).toBe(1);
    await checkWidth(page);
    if (shots) {
      await card.screenshot({ path: `${shots}/domains-${width}.png` });
      await card.locator('.domain-detail').filter({ hasText: new URL(extra).hostname })
        .screenshot({ path: `${shots}/observers-${width}.png` });
    }
    await card.locator('.domain-row').nth(1).locator('.copy-btn').click();
    await expect(page.getByText('Ссылка скопирована')).toBeVisible();
    expect(await page.evaluate(() => navigator.clipboard.readText())).toBe(reserve);
    if (width === 1366) {
      await draft.press('End');
      await draft.press('ArrowLeft');
      const scrollTop = await page.evaluate(() => {
        const main = document.querySelector<HTMLElement>('main.main');
        if (!main) throw new Error('scroll container not found');
        main.style.scrollBehavior = 'auto';
        main.scrollTop = Math.min(200, main.scrollHeight - main.clientHeight);
        return main.scrollTop;
      });
      expect(scrollTop).toBeGreaterThan(0);
      state = 'stale';
      // The 30-second background refresh only replaces the changed status text.
      await expect(rows.first()).toHaveText('Нет свежих данных', { timeout: 35000 });
      await expect(rows.nth(1)).toHaveText('Ошибка DNS');
      await expect(draft).toBeFocused();
      await expect(draft).toHaveValue('Черновик');
      expect(await draft.evaluate((el: HTMLInputElement) => [el.selectionStart, el.selectionEnd])).toEqual([7, 7]);
      await expect(card.locator('.domain-card__details')).toHaveAttribute('open', '');
      await expect(card.locator('.dns-provider__details').first()).toHaveAttribute('open', '');
      await expect(card.getByText(/ns1.example: Доступен/)).toBeVisible();
      expect(await page.evaluate(() => document.querySelector<HTMLElement>('main.main')?.scrollTop ?? -1)).toBe(scrollTop);
    }
    expect(errors).toEqual([]);
  });
}

for (const [width, height] of [[1366, 768], [390, 844]]) {
  test(`domains are config-only and a reserve becomes primary only from server config at ${width}`, async ({ page }) => {
    const errors: string[] = [];
    page.on('pageerror', (error) => errors.push(error.message));
    page.on('console', (message) => { if (message.type() === 'error') errors.push(message.text()); });
    await page.setViewportSize({ width, height });
    type ReserveState = 'unknown' | 'error' | 'healthy';
    let reserveState: ReserveState = 'unknown';
    let primaryHost = 'radio.example';
    const stamp = new Date().toISOString();
    const entry = (host: string, state: ReserveState) => {
      const primary = host === primaryHost;
      const healthy = primary || state === 'healthy';
      const failed = primary || state === 'error';
      return {
        id: host, label: host, origin: `https://${host}`, primary,
        status: healthy ? 'online' : failed ? 'https_error' : 'unknown',
        checked_at: healthy || failed ? stamp : null,
        detail: healthy || failed ? {
          A: { status: 'online', addresses: ['192.0.2.10'] },
          AAAA: { status: 'offline', addresses: [] },
          https: {
            http_status: 200,
            page_status: healthy ? 200 : 503,
            certificate_status: 'valid',
            certificate_expires_at: '2027-12-14T00:00:00.000Z',
          },
          broadcast: { state: 'stopped', desired: 'stopped', status: 'off', stream_ok: null },
        } : {},
      };
    };
    const payload = () => ({
      config_only: true,
      primary_id: primaryHost,
      origins: primaryHost === 'reserve.example'
        ? [entry('reserve.example', 'healthy'), entry('radio.example', 'healthy')]
        : [entry('radio.example', 'healthy'), entry('reserve.example', reserveState)],
      registration: { domain: 'radio.example', auto_renew: true, checked_at: stamp },
      hidden_primary: null,
      providers: [],
      delegation: null,
    });
    await page.route('**/api/platform/domains', async (route) => {
      if (route.request().method() !== 'GET') {
        await route.continue();
        return;
      }
      await route.fulfill({ json: payload() });
    });
    await page.route('**/api/platform/domains/check', async (route) => {
      expect(route.request().method()).toBe('POST');
      expect(route.request().url()).toBe(`${local}/api/platform/domains/check`);
      await route.fulfill({ json: payload() });
    });
    await page.goto('/admin/platform');
    const card = page.locator('.domains-card');
    const details = card.locator('.domain-card__details');
    const promote = card.getByRole('button', { name: /Сделать .* основным адресом/ });
    const refresh = page.getByRole('button', { name: 'Обновить', exact: true }).first();
    await expect(card.locator('.domain-row')).toHaveCount(2);
    await expect(card.locator('.domain-row').first()).toContainText('Основной адрес');
    await expect(card.locator('.domain-row').first()).toContainText('radio.example');
    // Addresses come from server configuration; the owner UI never promotes directly.
    await expect(promote).toHaveCount(0);
    await details.locator('summary').press('Enter');
    await expect(details).toContainText('Новые адреса добавляются через конфигурацию сервера.');
    await expect(details).toContainText('HTTPS: Не проверено');

    reserveState = 'error';
    await refresh.click();
    await expect(promote).toHaveCount(0);
    await expect(details).toContainText('HTTPS: Ошибка страницы (503)');
    await expect(details).toContainText('Ответы HTTPS: API 200, страница 503');
    await expect(details.locator('p[data-tone="warning"]').filter({ hasText: 'Сертификат: Действителен' }))
      .toBeVisible();
    await expect(card.locator('.domain-row').first()).toContainText('radio.example');
    if (shots) await card.screenshot({ path: `${shots}/primary-page-error-${width}.png` });

    reserveState = 'healthy';
    await refresh.click();
    await expect(card.locator('.domain-row__status').nth(1)).toHaveText('Доступен');
    await expect(promote).toHaveCount(0);

    // Only the server-reported primary changes after external verification/configuration.
    primaryHost = 'reserve.example';
    await card.getByRole('button', { name: 'Проверить' }).click();
    await expect(card.locator('.domain-row').first()).toContainText('reserve.example');
    await expect(card.locator('.domain-row').first()).toContainText('Основной адрес');
    await expect(card.locator('.domain-row').nth(1)).toContainText('radio.example');
    await expect(card.locator('.domain-row').nth(1)).toContainText('Резервный адрес');
    await expect(page).toHaveURL(/\/admin\/platform$/);
    await checkWidth(page);
    expect(errors).toEqual([]);
  });
}

test('expanded link groups remain open when live metadata advances in public player and admin overview', async ({ page }) => {
  await page.request.get(`${local}/api/mock/origins`);
  for (const path of ['/', ADMIN_PATH]) {
    await page.request.get(`${local}/api/mock/primary?host=radio.example`);
    await page.goto(path);
    if (path === '/') await openPublicLinks(page);
    const title = page.locator(path === '/' ? '.public-hero__title' : '.np-hero__title');
    await expect(title).toHaveText(path === '/' ? 'Ночной трамвай' : 'Тихий сигнал');
    const details = page.locator('.link-groups details').filter({
      has: page.getByText('Резервные ссылки', { exact: true }),
    });
    await details.locator('summary').press('Enter');
    await expect(details).toHaveAttribute('open', '');
    await expect(details.locator('.link-group')).toHaveCount(1);
    await page.request.get(`${local}/api/mock/primary?host=reserve.example`);
    await expect(page.locator('.link-group__origin').first()).toHaveText('reserve.example');
    await expect(page.locator('.link-groups section a').first()).toHaveAttribute('href', `${reserve}/vanilla-dream/radio.mp3`);
    await expect(details).toHaveAttribute('open', '');
    await page.request.get(`${local}/api/mock/advance`);
    await expect(title).toHaveText(path === '/' ? 'Тихий сигнал' : 'Полночь на кухне');
    await expect(details.locator('summary')).toBeFocused();
    await expect(details).toHaveAttribute('open', '');
    await expect(details.locator('.link-group')).toHaveCount(1);
  }
});

test('open primary follows a primary change; reloaded previous primary is selected as reserve', async ({ page }) => {
  await page.request.get(`${local}/api/mock/origins`);
  await page.route('**/*', async (route) => {
    const request = route.request();
    const url = new URL(request.url());
    if (url.pathname === '/api/public/stations/vanilla-dream/events') {
      const data = await (await page.request.get(`${local}/api/public/stations/vanilla-dream/now-playing`)).json();
      return route.fulfill({ status: 200, contentType: 'text/event-stream', body: `data: ${JSON.stringify(data)}\n\n` });
    }
    const response = await page.request.get(`${local}${url.pathname}${url.search}`);
    await route.fulfill({ response });
  });
  for (const path of ['/', ADMIN_PATH]) {
    const isPublic = path === '/';
    await page.request.get(`${local}/api/mock/primary?host=radio.example`);
    await page.goto(`https://radio.example${path}`);
    if (isPublic) await openPublicLinks(page);
    await expect(page.locator('.link-group__origin').first()).toHaveText('radio.example');
    await expect(page.locator('.link-group__role').first()).toHaveText('Основной адрес');
    const details = page.locator('.link-groups details');
    await details.locator('summary').press('Enter');
    await expect(details).toHaveAttribute('open', '');
    await page.request.get(`${local}/api/mock/primary?host=reserve.example`);
    await expect(page.locator('.link-group__origin').first()).toHaveText('reserve.example', { timeout: 8000 });
    await expect(page.locator('.link-group__role').first()).toHaveText('Основной адрес');
    await expect(page.locator('.link-groups section a').first())
      .toHaveAttribute('href', 'https://reserve.example/vanilla-dream/radio.mp3');
    await expect(details).toHaveAttribute('open', '');
    if (isPublic) {
      await expect(details.locator('.link-group__origin')).toHaveText('radio.example');
      await expect(page.locator('.player-links__connected')).toContainText('Подключено через резервный адрес');
    } else {
      await expect(details.locator('.link-group__title')).toHaveText('radio.example');
    }
    await page.reload();
    if (isPublic) await openPublicLinks(page);
    if (isPublic) {
      await expect(page.locator('.link-group__origin').first()).toHaveText('reserve.example');
      await expect(page.locator('.link-group__role').first()).toHaveText('Основной адрес');
      const reloadedDetails = page.locator('.link-groups details');
      await reloadedDetails.locator('summary').click();
      await expect(reloadedDetails.locator('.link-group__origin')).toHaveText('radio.example');
      await expect(reloadedDetails.locator('.link-group__role')).toHaveText('Резервный адрес');
    } else {
      await expect(page.locator('.link-group__origin')).toHaveText('radio.example');
      await expect(page.locator('.link-group__role')).toHaveText('Резервный адрес');
    }
  }
  if (shots) await page.screenshot({ path: `${shots}/primary-migration-reload.png`, fullPage: true });
});

for (const entry of [primary, reserve]) {
  test(`real media playback on reserve from ${entry}`, async ({ page }) => {
    const snapshot = await station(page);
    const streams: string[] = [];
    const unexpected: string[] = [];
    // Silent MPEG-1 Layer III frames, 128 kbps, 44.1 kHz. No player API replacement.
    const frame = Buffer.alloc(417);
    frame.set([0xff, 0xfb, 0x90, 0x00]);
    const audio = Buffer.concat(Array(950).fill(frame));
    await page.route('**/*', async (route) => {
      const url = new URL(route.request().url());
      const cors = { 'access-control-allow-origin': entry };
      if (url.pathname === '/vanilla-dream/radio.mp3') {
        streams.push(url.origin);
        if (url.origin === primary) return;
        return route.fulfill({ contentType: 'audio/mpeg', body: audio, headers: cors });
      }
      if (url.pathname === '/api/public/stations/vanilla-dream/events') {
        return route.fulfill({ contentType: 'text/event-stream', body: ': connected\n\n' });
      }
      if (url.pathname === '/api/public/stations/vanilla-dream/now-playing') {
        return route.fulfill({ headers: cors, json: { ...snapshot, track: { ...snapshot.track, title: url.hostname } } });
      }
      if (url.pathname === '/api/public/stations/vanilla-dream/history') {
        return route.fulfill({ headers: cors, json: { items: [{ title: url.hostname }] } });
      }
      if (url.origin !== entry) unexpected.push(url.href);
      const response = await page.request.get(local + url.pathname + url.search);
      return route.fulfill({ response });
    });
    await page.goto(entry);
    await expect(page.locator('.public-hero__title')).toBeVisible();
    await openPublicLinks(page);
    await expect(page.locator('.link-group__origin').first()).toHaveText('radio.example');
    await expect(page.locator('.link-group__role').first()).toHaveText('Основной адрес');
    const details = page.locator('.link-groups details');
    await details.locator('summary').click();
    await expect(details.locator('.link-group__origin').first()).toHaveText('reserve.example');
    await expect(details.locator('.link-group__role').first()).toHaveText('Резервный адрес');
    await expect(details.locator('.link-row__url').first()).toHaveText(`${reserve}/vanilla-dream/radio.mp3`);
    if (entry === reserve) await expect(page.locator('.player-links__connected')).toBeVisible();
    await closePublicSheet(page);

    await page.locator('.player-volume__toggle').click();
    await page.locator('.player-volume__popover .volume__range').press('ArrowLeft');
    await page.locator('.player-volume__toggle').click();
    await page.locator('.public-hero__controls .play-fab').click();
    await expect(page.locator('.public-hero__controls-title')).toHaveText('Слушаете эфир', { timeout: 18000 });
    await expect(page.locator('.public-hero__title')).toHaveText('reserve.example', { timeout: 12000 });

    await openPublicLinks(page);
    await expect(page.locator('.link-group__origin').first()).toHaveText('radio.example');
    await expect(page.locator('.link-group__role').first()).toHaveText('Основной адрес');
    await expect(page.locator('.player-links__connected')).toContainText('резервный адрес');
    const connectedDetails = page.locator('.link-groups details');
    await connectedDetails.locator('summary').click();
    await expect(connectedDetails.locator('.link-row__url').first())
      .toHaveText(`${reserve}/vanilla-dream/radio.mp3`);
    await expect(connectedDetails.locator('.link-group__role').first()).toHaveText('Резервный адрес');
    await page.getByRole('tab', { name: 'История' }).click();
    await expect(page.locator('.public-history__title').first()).toHaveText('reserve.example', { timeout: 10000 });
    await page.getByRole('tab', { name: 'Ссылки' }).click();
    const backDetails = page.locator('.link-groups details');
    if ((await backDetails.getAttribute('open')) === null) {
      await backDetails.locator('summary').click();
    }
    await expect(page.locator('.link-groups details')).toHaveAttribute('open', '');

    snapshot.station.public_origins = origins.map((item) => ({ ...item, primary: item.origin === extra }));
    snapshot.station.base_url = extra;
    // The page may already have applied a newer revision while the reserve
    // stream was starting; jump forward so this fixture is unambiguously newer.
    snapshot.station.state_revision = (snapshot.station.state_revision ?? 0) + 1000;
    await expect(page.locator('.link-group__origin').first()).toHaveText(new URL(extra).hostname, {
      timeout: 12000,
    });
    await expect(page.locator('.link-groups details')).toHaveAttribute('open', '');
    await expect(page.locator('.public-hero__controls-title')).toHaveText('Слушаете эфир');
    expect(await page.locator('audio').evaluate((el: HTMLAudioElement) => el.volume)).toBeCloseTo(0.79);
    expect(streams).toEqual(entry === primary ? [primary, reserve] : [reserve]);
    expect(unexpected).toEqual([]);
    await page.locator('.player-sheet__header .play-fab').click();
    await expect(page.locator('.public-hero__controls-title')).toHaveText('Слушать эфир');
    expect(await page.locator('audio').evaluate((el: HTMLAudioElement) => el.hasAttribute('src'))).toBe(false);
  });
}
