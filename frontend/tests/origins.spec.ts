import { expect, test, type Page, type Route } from '@playwright/test';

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

function silentMpeg(): Buffer {
  const frame = Buffer.alloc(417);
  frame.set([0xff, 0xfb, 0x90, 0x00]);
  return Buffer.concat(Array(950).fill(frame));
}

/**
 * Проксирует запрос браузера к локальному mock так, как это делает общий
 * Caddy/gateway: с исходным Host (через x-forwarded-host) и CORS для
 * разрешённого публичного origin.
 */
async function proxyRouteToMock(
  page: Page,
  route: Route,
  host: string,
  corsOrigin?: string,
): Promise<void> {
  const request = route.request();
  const url = new URL(request.url());
  const response = await page.request.get(`${local}${url.pathname}${url.search}`, {
    headers: { 'x-forwarded-host': host },
  });
  const headers: Record<string, string> = { ...response.headers() };
  for (const key of ['content-encoding', 'transfer-encoding', 'connection', 'keep-alive', 'content-length']) {
    delete headers[key];
  }
  const origin = corsOrigin ?? request.headers()['origin'];
  if (origin) {
    headers['access-control-allow-origin'] = origin;
    headers.vary = 'Origin';
  }
  await route.fulfill({ status: response.status(), headers, body: await response.body() });
}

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

async function openPublicHistory(page: Page) {
  await page.getByRole('button', { name: 'Открыть подробности' }).click();
  await page.waitForTimeout(380);
  await page.getByRole('tab', { name: 'История' }).click();
}

async function setVolumeViaPopover(page: Page, value = '0.42') {
  await page.locator('.player-volume__toggle').first().click();
  const range = page.locator('.player-volume__popover .volume__range');
  await range.evaluate((element, next) => {
    const input = element as HTMLInputElement;
    const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')?.set;
    setter?.call(input, next);
    input.dispatchEvent(new Event('input', { bubbles: true }));
  }, value);
  await page.locator('.player-volume__toggle').first().click();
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
                  AAAA: { status: index === 2 ? 'unknown' : 'offline', addresses: [] },
                  dns: {
                    status: index === 1 || index === 2 ? 'mismatch' : 'ok',
                    mismatch: index === 1 || index === 2,
                    expected_ipv4: '192.0.2.15',
                  },
                  https: index === 1 ? undefined : {
                    http_status: 200,
                    page_status: 200,
                    connection_status: 'ok',
                    certificate_status: index === 2 ? 'expiring' : 'valid',
                    certificate_expires_at: '2027-06-01T00:00:00.000Z',
                    error: null,
                  },
                  page: index === 1
                    ? { status: 'unknown', http_status: null }
                    : { status: 'ok', http_status: 200 },
                  api: index === 1
                    ? { status: 'unknown', http_status: null }
                    : { status: 'ok', http_status: 200 },
                  broadcast: index === 0
                    ? {
                        state: 'on_air', desired: null, status: null, stream_ok: null,
                        stations_total: 1, on_air: 1, stopped: 0, unavailable: 0, unknown: 0,
                      }
                    : index === 2
                      ? {
                          state: 'degraded', desired: null, status: null, stream_ok: null,
                          stations_total: 2, on_air: 1, stopped: 0, unavailable: 1, unknown: 0,
                        }
                      : {
                          state: 'unknown', desired: null, status: null, stream_ok: null,
                          stations_total: 0, on_air: 0, stopped: 0, unavailable: 0, unknown: 0,
                        },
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
    await expect(card).toContainText('DNS: OK');
    await expect(card).toContainText('HTTPS: OK');
    await expect(card).toContainText('Страница: 200');
    await expect(card).toContainText('API: 200');
    await expect(card).toContainText('DNS: Не совпадает');
    await expect(card).toContainText('SOA serial: 42');
    await expect(card).toContainText('Проверено:');
    await expect(card).toContainText('Регистрация домена');
    await expect(card).toContainText('Автопродление не поддерживается.');
    // Broadcast is observed separately: the domain stays reachable while the stream is broken.
    await expect(card).toContainText('Эфир: В эфире');
    await expect(card).toContainText('Эфир: Часть станций недоступна');
    await expect(card).toContainText('Станций: 2, в эфире: 1, остановлено: 0, недоступно: 1');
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
    await card.locator('.domain-list__reserves > summary').press('Enter');
    await expect(card.locator('.domain-list__reserves')).toHaveAttribute('open', '');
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
        status: healthy ? 'online' : failed ? 'page_error' : 'unknown',
        checked_at: healthy || failed ? stamp : null,
        detail: healthy || failed ? {
          A: { status: 'online', addresses: ['192.0.2.10'] },
          AAAA: { status: 'offline', addresses: [] },
          dns: { status: 'ok', mismatch: false, expected_ipv4: '192.0.2.10' },
          https: {
            http_status: 200,
            page_status: healthy ? 200 : 503,
            connection_status: 'ok',
            certificate_status: 'valid',
            certificate_expires_at: '2027-12-14T00:00:00.000Z',
            error: null,
          },
          page: {
            status: healthy ? 'ok' : 'http_error',
            http_status: healthy ? 200 : 503,
          },
          api: { status: 'ok', http_status: 200 },
          broadcast: {
            state: 'stopped', desired: null, status: null, stream_ok: null,
            stations_total: 1, on_air: 0, stopped: 1, unavailable: 0, unknown: 0,
          },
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
    await expect(details).toContainText('Страница: Ошибка (503)');
    await expect(details).toContainText('API: 200');
    await expect(details).toContainText('Ответы: API 200, страница 503');
    await expect(details).not.toContainText('Ошибка HTTPS');
    await expect(details.locator('p[data-tone="success"]').filter({ hasText: 'Сертификат: Действителен' }).first())
      .toBeVisible();
    await expect(card.locator('.domain-row').nth(1).locator('.domain-row__status'))
      .toHaveText('Ошибка страницы');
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
    await expect(page).toHaveURL(/\/admin\/settings\/platform$/);
    await checkWidth(page);
    expect(errors).toEqual([]);
  });
}

test('API and certificate failures stay distinct and broadcast is independent', async ({ page }) => {
  const errors: string[] = [];
  page.on('pageerror', (error) => errors.push(error.message));
  page.on('console', (message) => { if (message.type() === 'error') errors.push(message.text()); });
  await page.setViewportSize({ width: 1366, height: 768 });
  const stamp = new Date().toISOString();
  type State = 'api_error' | 'cert_error' | 'no_stations' | 'stopped' | 'on_air';
  let state: State = 'api_error';
  const baseDetail = {
    A: { status: 'online', addresses: ['192.0.2.10'] },
    AAAA: { status: 'offline', addresses: [] },
    dns: { status: 'ok', mismatch: false, expected_ipv4: '192.0.2.10' },
  };
  const payload = () => {
    const certValid = state !== 'cert_error';
    const apiOk = state !== 'api_error' && certValid;
    const broadcast = state === 'no_stations'
      ? { state: 'no_stations', stations_total: 0, on_air: 0, stopped: 0, unavailable: 0, unknown: 0 }
      : state === 'stopped'
        ? { state: 'stopped', stations_total: 1, on_air: 0, stopped: 1, unavailable: 0, unknown: 0 }
        : state === 'on_air'
          ? { state: 'on_air', stations_total: 1, on_air: 1, stopped: 0, unavailable: 0, unknown: 0 }
          : { state: 'unknown', stations_total: 0, on_air: 0, stopped: 0, unavailable: 0, unknown: 0 };
    const status = state === 'api_error' ? 'api_error'
      : state === 'cert_error' ? 'https_error' : 'online';
    const https = certValid
      ? {
          http_status: apiOk ? 200 : 500,
          page_status: 200,
          connection_status: 'ok',
          certificate_status: 'valid',
          certificate_expires_at: '2027-12-14T00:00:00.000Z',
          error: null,
        }
      : {
          http_status: null,
          page_status: null,
          connection_status: 'error',
          certificate_status: 'invalid',
          certificate_expires_at: null,
          error: 'certificate_invalid',
        };
    return {
      config_only: true,
      primary_id: 'radio.example',
      origins: [{
        id: 'radio.example', label: 'radio.example', origin: 'https://radio.example', primary: true,
        status, checked_at: stamp,
        detail: {
          ...baseDetail,
          https,
          page: certValid ? { status: 'ok', http_status: 200 } : { status: 'unavailable', http_status: null },
          api: apiOk
            ? { status: 'ok', http_status: 200 }
            : certValid
              ? { status: 'http_error', http_status: 500 }
              : { status: 'unavailable', http_status: null },
          broadcast: { ...broadcast, desired: null, status: null, stream_ok: null },
        },
      }],
      registration: { domain: 'radio.example', auto_renew: true, checked_at: stamp },
      hidden_primary: null,
      providers: [],
      delegation: null,
    };
  };
  await page.route('**/api/platform/domains', async (route) => {
    if (route.request().method() !== 'GET') {
      await route.continue();
      return;
    }
    await route.fulfill({ json: payload() });
  });
  await page.route('**/api/platform/domains/check', (route) => {
    expect(route.request().method()).toBe('POST');
    return route.fulfill({ json: payload() });
  });
  await page.goto('/admin/platform');
  const card = page.locator('.domains-card');
  const row = card.locator('.domain-row').first();
  const details = card.locator('.domain-card__details');
  await details.locator('summary').press('Enter');

  // API 500 is an API fault; certificate and HTTPS stay valid.
  await expect(row.locator('.domain-row__status')).toHaveText('Ошибка API');
  await expect(row).toContainText('HTTPS: OK');
  await expect(row).toContainText('Сертификат: Действителен');
  await expect(row).toContainText('Страница: 200');
  await expect(row).toContainText('API: Ошибка (500)');
  await expect(row).not.toContainText('Ошибка HTTPS');
  await expect(row).not.toContainText('Недействителен');
  await expect(details).not.toContainText('Ошибка сертификата');

  // Invalid certificate is an HTTPS/certificate fault, not a normal API 500.
  state = 'cert_error';
  await card.getByRole('button', { name: 'Проверить' }).click();
  await expect(row.locator('.domain-row__status')).toHaveText('Ошибка HTTPS');
  await expect(row).toContainText('HTTPS: Ошибка сертификата');
  await expect(row).toContainText('Сертификат: Недействителен');
  await expect(row).toContainText('Страница: Недоступна');
  await expect(row).toContainText('API: Недоступен');

  // Broadcasting is independent: zero, stopped and on-air stations leave the domain online.
  for (const next of ['no_stations', 'stopped', 'on_air'] as const) {
    state = next;
    await card.getByRole('button', { name: 'Проверить' }).click();
    await expect(row.locator('.domain-row__status')).toHaveText('Доступен');
    if (next === 'no_stations') await expect(row).toContainText('Эфир: Станций нет');
    if (next === 'stopped') await expect(row).toContainText('Эфир: Остановлено намеренно');
    if (next === 'on_air') await expect(row).toContainText('Эфир: В эфире');
  }
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
  expect(errors).toEqual([]);
});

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
      await expect(page.locator('.player-links__connected')).toHaveCount(0);
      await expect(page.locator('.player-sheet')).not.toContainText('Подключено через резервный адрес');
      await expect(details.locator('[data-origin-role="reserve"][data-current-connection="true"]'))
        .toHaveCount(1);
    } else {
      await expect(details.locator('.link-group__title')).toHaveText('radio.example');
    }
    await page.reload();
    if (isPublic) await openPublicLinks(page);
    // Роль primary остаётся у reserve.example из API; radio.example — резерв,
    // даже если страница открыта на нём (соединение через резерв отмечается отдельно).
    await expect(page.locator('.link-group__origin').first()).toHaveText('reserve.example');
    await expect(page.locator('.link-group__role').first()).toHaveText('Основной адрес');
    const reloadedDetails = page.locator('.link-groups details');
    if ((await reloadedDetails.getAttribute('open')) === null) {
      await reloadedDetails.locator('summary').press('Enter');
    }
    if (isPublic) {
      await expect(reloadedDetails.locator('.link-group__origin')).toHaveText('radio.example');
      await expect(reloadedDetails.locator('.link-group__role')).toHaveText('Резервный адрес');
    } else {
      await expect(reloadedDetails.locator('.link-group__title')).toHaveText('radio.example');
      await expect(reloadedDetails.locator('.link-group__reserve-role')).toHaveText('Резервный адрес');
    }
    await expect(reloadedDetails.locator('[data-origin-role="reserve"][data-current-connection="true"]'))
      .toHaveCount(1);
    if (path === '/') {
      await expect(page.locator('.public-connection-note')).toHaveCount(0);
      await expect(page.locator('.public')).toHaveAttribute('data-metadata-origin', 'https://radio.example');
      await expect(page.locator('.public')).toHaveAttribute('data-metadata-origin-role', 'reserve');
      await expect(page.locator('.public')).toHaveAttribute('data-audio-origin', '');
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
      if (url.origin !== entry && !url.pathname.startsWith('/api/public/')) {
        unexpected.push(url.href);
      }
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
    await expect(page.locator('.player-links__connected')).toHaveCount(0);
    await expect(page.locator('.player-sheet')).not.toContainText('Подключено через резервный адрес');
    await closePublicSheet(page);

    await page.locator('.player-volume__toggle').click();
    await page.locator('.player-volume__popover .volume__range').press('ArrowLeft');
    await page.locator('.player-volume__toggle').click();
    await page.locator('.public-hero__controls .play-fab').click();
    await expect(page.locator('.public-hero__controls-title')).toHaveText('Слушаете эфир', { timeout: 18000 });
    // Метаданные остаются/возвращаются на primary, даже если локальный звук идёт с reserve.
    await expect(page.locator('.public-hero__title')).toHaveText('radio.example', { timeout: 12000 });

    await openPublicLinks(page);
    await expect(page.locator('.link-group__origin').first()).toHaveText('radio.example');
    await expect(page.locator('.link-group__role').first()).toHaveText('Основной адрес');
    await expect(page.locator('.public-connection-note')).toHaveCount(0);
    await expect(page.locator('.player-links__connected')).toHaveCount(0);
    await expect(page.locator('.player-sheet')).not.toContainText('Подключено через резервный адрес');
    const connectedDetails = page.locator('.link-groups details');
    await connectedDetails.locator('summary').click();
    await expect(connectedDetails.locator('.link-row__url').first())
      .toHaveText(`${reserve}/vanilla-dream/radio.mp3`);
    await expect(page.locator('.player-sheet')).not.toContainText('Подключено через резервный адрес');
    await expect(connectedDetails.locator('.link-group__role').first()).toHaveText('Резервный адрес');
    await expect(connectedDetails.locator('[data-origin-role="reserve"][data-current-connection="true"]')
      .filter({ hasText: new URL(reserve).hostname }))
      .toContainText(new URL(reserve).hostname);
    await page.getByRole('tab', { name: 'История' }).click();
    await expect(page.locator('.public-history__title').first()).toHaveText('radio.example', { timeout: 10000 });
    await page.getByRole('tab', { name: 'Ссылки' }).click();
    const backDetails = page.locator('.link-groups details');
    if ((await backDetails.getAttribute('open')) === null) {
      await backDetails.locator('summary').click();
    }
    await expect(page.locator('.link-groups details')).toHaveAttribute('open', '');
    await expect(page.locator('.link-group__role').first()).toHaveText('Основной адрес');
    await expect(page.locator('.link-groups details [data-origin-role="reserve"][data-current-connection="true"]')
      .filter({ hasText: new URL(reserve).hostname }))
      .toContainText(new URL(reserve).hostname);

    snapshot.station.public_origins = origins.map((item) => ({ ...item, primary: item.origin === extra }));
    snapshot.station.base_url = extra;
    // The page may already have applied a newer revision while the reserve
    // stream was starting; jump forward so this fixture is unambiguously newer.
    snapshot.station.state_revision = (snapshot.station.state_revision ?? 0) + 1000;
    await expect(page.locator('.link-group__origin').first()).toHaveText(new URL(extra).hostname, {
      timeout: 12000,
    });
    await expect(page.locator('.link-groups details')).toHaveAttribute('open', '');
    await expect(page.locator('.link-group__role').first()).toHaveText('Основной адрес');
    await expect(page.locator('.link-groups details [data-origin-role="reserve"][data-current-connection="true"]')
      .filter({ hasText: new URL(reserve).hostname }))
      .toContainText(new URL(reserve).hostname);
    await expect(page.locator('.public-hero__controls-title')).toHaveText('Слушаете эфир');
    expect(await page.locator('audio').evaluate((el: HTMLAudioElement) => el.volume)).toBeCloseTo(0.79);
    expect(streams).toEqual(entry === primary ? [primary, reserve] : [reserve]);
    expect(unexpected).toEqual([]);
    await page.locator('.player-sheet__header .play-fab').click();
    await expect(page.locator('.public-hero__controls-title')).toHaveText('Слушать эфир');
    expect(await page.locator('audio').evaluate((el: HTMLAudioElement) => el.hasAttribute('src'))).toBe(false);
  });
}

test('bootstrap origins: /origins.json cache carries the pool to a direct link when primary API fails', async ({
  page,
  request,
}) => {
  await request.get(`${local}/api/mock/reset`);
  await request.get(`${local}/api/mock/origins`);
  await request.get(`${local}/api/mock/primary?host=radio.example`);
  const query = new URLSearchParams({
    slug: 'second-radio',
    name: 'Второе радио',
    desired: 'playing',
    track: 'Трек B',
    history: 'История B',
    cover: '1',
  });
  await request.get(`${local}/api/mock/station-extra?${query.toString()}`);

  let primaryDead = false;
  const reserveBRequests: string[] = [];
  const abortedPrimary: string[] = [];
  await page.route('**/*', async (route) => {
    const url = new URL(route.request().url());
    if (url.origin !== primary && url.origin !== reserve) {
      await route.abort('failed');
      return;
    }
    if (url.pathname.endsWith('/events')) {
      if (url.origin === primary && primaryDead) {
        await route.abort('failed');
        return;
      }
      await route.fulfill({
        status: 200,
        contentType: 'text/event-stream',
        body: ': connected\n\n',
      });
      return;
    }
    if (url.origin === primary) {
      if (primaryDead && (
        url.pathname === '/origins.json' ||
        url.pathname.startsWith('/api/public') ||
        url.pathname.endsWith('/radio.mp3')
      )) {
        abortedPrimary.push(url.href);
        await route.abort('failed');
        return;
      }
      await proxyRouteToMock(page, route, 'radio.example');
      return;
    }
    if (url.pathname.includes('/second-radio')) reserveBRequests.push(url.pathname);
    await proxyRouteToMock(page, route, 'reserve.example');
  });

  await page.goto(`${primary}/`);
  await expect(page.locator('.public-hero__title')).toHaveText('Ночной трамвай');
  const cache = await page.evaluate(() => localStorage.getItem('vd.public-origin-pool.v1'));
  expect(cache).toContain(primary);
  expect(cache).toContain(reserve);

  primaryDead = true;
  const fresh = await page.context().newPage();
  await fresh.route('**/*', async (route) => {
    const url = new URL(route.request().url());
    if (url.origin !== primary && url.origin !== reserve) {
      await route.abort('failed');
      return;
    }
    if (url.pathname.endsWith('/events')) {
      if (url.origin === primary) {
        await route.abort('failed');
        return;
      }
      await route.fulfill({
        status: 200,
        contentType: 'text/event-stream',
        body: ': connected\n\n',
      });
      return;
    }
    if (url.origin === primary) {
      if (url.pathname === '/origins.json' || url.pathname.startsWith('/api/public')) {
        abortedPrimary.push(url.href);
        await route.abort('failed');
        return;
      }
      await proxyRouteToMock(fresh, route, 'radio.example');
      return;
    }
    if (url.pathname.includes('/second-radio')) reserveBRequests.push(url.pathname);
    await proxyRouteToMock(fresh, route, 'reserve.example');
  });
  await fresh.goto(`${primary}/second-radio/`);
  await expect(fresh.locator('.public-hero__title')).toHaveText('Трек B');
  await expect(fresh.locator('.public-connection-note')).toHaveCount(0);
  await expect(fresh.locator('.public')).toHaveAttribute('data-metadata-origin', reserve);
  await expect(fresh.locator('.public')).toHaveAttribute('data-metadata-origin-role', 'reserve');
  await expect(fresh.locator('.public')).toHaveAttribute('data-audio-origin', '');
  await openPublicHistory(fresh);
  await expect(fresh.locator('.public-history__title').first()).toHaveText('История B');
  expect(abortedPrimary).toContain(`${primary}/origins.json`);
  expect(reserveBRequests).toContain('/api/public/stations/second-radio/now-playing');
  expect(reserveBRequests).toContain('/api/public/stations/second-radio/history');
  await fresh.close();
});

test('primary loss: station A via reserve and swipe A→B load B metadata/history/cover/audio via reserve', async ({
  page,
  request,
}) => {
  await request.get(`${local}/api/mock/reset`);
  await request.get(`${local}/api/mock/origins`);
  await request.get(`${local}/api/mock/primary?host=radio.example`);
  const query = new URLSearchParams({
    slug: 'second-radio',
    name: 'Второе радио',
    desired: 'playing',
    track: 'Трек B',
    track_artist: 'Артист B',
    history: 'История B',
    cover: '1',
  });
  await request.get(`${local}/api/mock/station-extra?${query.toString()}`);

  const audio = silentMpeg();
  let primaryDead = false;
  const bOrigins: string[] = [];
  const bPaths: string[] = [];
  const coverUrls: string[] = [];
  const streamUrls: string[] = [];

  await page.route('**/*', async (route) => {
    const request = route.request();
    const url = new URL(request.url());
    const origin = request.headers()['origin'];
    const cors = origin ? { 'access-control-allow-origin': origin, vary: 'Origin' } : {};
    if (url.origin !== primary && url.origin !== reserve) {
      await route.abort('failed');
      return;
    }
    if (url.pathname.startsWith('/api/public/stations/second-radio/cover/')) {
      coverUrls.push(url.href);
    }
    if (url.origin === primary && primaryDead && (
      url.pathname.startsWith('/api/public') || url.pathname.endsWith('/radio.mp3')
    )) {
      await route.abort('failed');
      return;
    }
    if (url.pathname.includes('/second-radio')) {
      bOrigins.push(url.origin);
      bPaths.push(url.pathname);
    }
    if (url.pathname.endsWith('/radio.mp3')) {
      streamUrls.push(url.href);
      await route.fulfill({ status: 200, contentType: 'audio/mpeg', body: audio, headers: cors });
      return;
    }
    if (url.pathname.endsWith('/events')) {
      await route.fulfill({
        status: 200,
        contentType: 'text/event-stream',
        headers: cors,
        body: ': connected\n\n',
      });
      return;
    }
    await proxyRouteToMock(page, route, url.origin === reserve ? 'reserve.example' : 'radio.example');
  });

  await page.goto(`${primary}/`);
  await expect(page.locator('.public-hero__title')).toHaveText('Ночной трамвай');
  await setVolumeViaPopover(page, '0.42');

  primaryDead = true;
  await page.evaluate(() => window.dispatchEvent(new Event('online')));
  await expect(page.locator('.public-connection-note')).toHaveCount(0);
  await expect(page.locator('.public'))
    .toHaveAttribute('data-metadata-origin', reserve, { timeout: 8000 });
  await expect(page.locator('.public')).toHaveAttribute('data-metadata-origin-role', 'reserve');
  await expect(page.locator('.public')).toHaveAttribute('data-audio-origin', '');
  await expect(page.locator('.public-hero__title')).toHaveText('Ночной трамвай');

  const audioEl = page.locator('audio');
  await page.locator('.public-hero__controls .play-fab').click();
  await expect(page.locator('.public-hero__controls-title')).toHaveText('Слушаете эфир', {
    timeout: 18_000,
  });
  await expect(page.locator('.public')).toHaveAttribute('data-audio-origin', reserve);
  await expect(page.locator('.public')).toHaveAttribute('data-audio-origin-role', 'reserve');
  await expect
    .poll(async () => audioEl.evaluate((el: HTMLAudioElement) => el.currentSrc || el.src))
    .toMatch(/^https:\/\/reserve\.example\/vanilla-dream\/radio\.mp3/);

  await page.getByRole('button', { name: 'Следующая станция' }).click();
  await expect(page).toHaveURL(/\/second-radio\/$/);
  await expect(page.locator('.public-switcher__name')).toHaveText('Второе радио');
  await expect(page.locator('.public-hero__title')).toHaveText('Трек B');
  await expect(page.locator('.public-connection-note')).toHaveCount(0);
  await expect(page.locator('.public')).toHaveAttribute('data-metadata-origin', reserve);
  await expect(page.locator('.public-hero__cover img')).toHaveAttribute(
    'src',
    /^https:\/\/reserve\.example\/api\/public\/stations\/second-radio\/cover\//,
  );
  await expect(page.locator('audio')).toHaveCount(1);
  await expect(page.locator('.public-hero__controls-title')).toHaveText('Слушаете эфир', {
    timeout: 18_000,
  });
  await expect
    .poll(async () => audioEl.evaluate((el: HTMLAudioElement) => el.currentSrc || el.src))
    .toMatch(/^https:\/\/reserve\.example\/second-radio\/radio\.mp3/);
  expect(await audioEl.evaluate((el: HTMLAudioElement) => el.volume)).toBeGreaterThan(0.41);

  await openPublicHistory(page);
  await expect(page.locator('.public-history__title').first()).toHaveText('История B');
  await expect(page.locator('.public-history__row')).toHaveCount(1);

  expect(bOrigins.length).toBeGreaterThan(0);
  expect(Array.from(new Set(bOrigins))).toEqual([reserve]);
  expect(bPaths).toContain('/api/public/stations/second-radio/now-playing');
  expect(bPaths).toContain('/api/public/stations/second-radio/history');
  expect(coverUrls.some((href) => href.startsWith(`${reserve}/api/public/stations/second-radio/cover/`)))
    .toBe(true);
  expect(streamUrls.some((href) =>
    new URL(href).origin === reserve && new URL(href).pathname === '/second-radio/radio.mp3')).toBe(true);
  expect(streamUrls.some((href) =>
    new URL(href).origin === primary && new URL(href).pathname.startsWith('/second-radio/'))).toBe(false);
  expect(await page.locator('.public').innerText()).not.toContain('Ночной трамвай');
});

test('stale response from previous station is ignored after switching to the last selected station', async ({
  page,
  request,
}) => {
  await request.get(`${local}/api/mock/reset`);
  const query = new URLSearchParams({
    slug: 'second-radio',
    name: 'Второе радио',
    desired: 'playing',
    track: 'Трек B',
  });
  await request.get(`${local}/api/mock/station-extra?${query.toString()}`);

  let releaseStale!: () => void;
  const staleGate = new Promise<void>((resolve) => {
    releaseStale = resolve;
  });
  let firstRequest = true;
  const staleSnapshot: Record<string, unknown> = {};
  await page.route('**/api/public/stations/vanilla-dream/now-playing', async (route) => {
    if (firstRequest) {
      firstRequest = false;
      await route.continue();
      return;
    }
    await staleGate;
    const snapshot = await (await page.request.get(`${local}/api/public/stations/vanilla-dream/now-playing`)).json();
    Object.assign(staleSnapshot, snapshot);
    await route.fulfill({ json: snapshot }).catch(() => undefined);
  });
  await page.route('**/api/public/stations/vanilla-dream/events', (route) =>
    route.abort(),
  );

  await page.goto(`${local}/`);
  await expect(page.locator('.public-hero__title')).toHaveText('Ночной трамвай');
  // Запускаем ещё один запрос A, который зависнет до переключения станции.
  await page.evaluate(() => window.dispatchEvent(new Event('online')));
  await page.waitForTimeout(250);
  await page.locator('.public-switcher__trigger').click();
  await page.getByRole('listbox', { name: 'Список радиостанций' })
    .getByRole('option', { name: /Второе радио/ })
    .click();
  await expect(page).toHaveURL(/\/second-radio\/$/);
  await expect(page.locator('.public-hero__title')).toHaveText('Трек B');
  releaseStale();
  await page.waitForTimeout(400);
  await expect(page).toHaveURL(/\/second-radio\/$/);
  await expect(page.locator('.public-switcher__name')).toHaveText('Второе радио');
  await expect(page.locator('.public-hero__title')).toHaveText('Трек B');
  expect(staleSnapshot).toBeTruthy();
});

test('healthy primary shows actual primary metadata without reserve banner or false About reserve', async ({
  page,
  request,
}) => {
  await request.get(`${local}/api/mock/reset`);
  await request.get(`${local}/api/mock/origins`);
  await page.route('**/*', async (route) => {
    const url = new URL(route.request().url());
    if (url.pathname.endsWith('/events')) {
      await route.fulfill({
        status: 200,
        contentType: 'text/event-stream',
        body: ': connected\n\n',
      });
      return;
    }
    if (url.origin === primary) {
      await proxyRouteToMock(page, route, 'radio.example');
      return;
    }
    if (url.origin === reserve) {
      await proxyRouteToMock(page, route, 'reserve.example');
      return;
    }
    await route.abort('failed');
  });
  await page.goto(`${primary}/`);
  await expect(page.locator('.public-hero__title')).toHaveText('Ночной трамвай');
  await expect(page.locator('.public-connection-note')).toHaveCount(0);
  await expect(page.locator('.public__top')).not.toContainText('Подключено через резервный адрес');
  const root = page.locator('.public');
  await expect(root).toHaveAttribute('data-metadata-origin', primary);
  await expect(root).toHaveAttribute('data-metadata-origin-role', 'primary');
  await expect(root).toHaveAttribute('data-audio-origin', '');
  await expect(root).toHaveAttribute('data-audio-origin-role', '');
  await expect(root).toHaveAttribute('data-last-working-origin', primary);

  await openPublicLinks(page);
  await expect(page.locator('.player-links__connected')).toHaveCount(0);
  await expect(page.locator('.player-sheet')).not.toContainText('Подключено через резервный адрес');
  await expect(page.locator('.link-group__role').first()).toHaveText('Основной адрес');
  await expect(page.locator('.link-group__origin').first()).toHaveText('radio.example');
  await expect(page.locator('.link-group[data-origin-role="primary"]'))
    .toHaveAttribute('data-current-connection', 'true');
  await expect(page.locator('.link-group[data-origin-role="reserve"]'))
    .not.toHaveAttribute('data-current-connection', 'true');
  await page.getByRole('tab', { name: 'О станции' }).click();
  const about = page.locator('.station-about');
  await expect(about).toHaveAttribute('data-metadata-origin', primary);
  await expect(about).toHaveAttribute('data-metadata-origin-role', 'primary');
  await expect(about).toHaveAttribute('data-audio-origin', '');
  await expect(about).toHaveAttribute('data-audio-origin-role', '');
  await expect(about).toHaveAttribute('data-last-working-origin', primary);
  await expect(about.locator('[data-origin-kind="metadata"]')).toHaveAttribute('data-origin-role', 'primary');
  await expect(about.locator('[data-origin-kind="metadata"]')).toContainText('radio.example');
  await expect(about.locator('[data-origin-kind="metadata"]')).toContainText('основной');
  await expect(about.locator('[data-origin-kind="audio"]')).toHaveCount(0);
  await expect(about.locator('[data-origin-role="reserve"]')).toHaveCount(0);
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
});

test('primary recovery returns metadata to primary without restarting reserve audio', async ({
  page,
  request,
}) => {
  await request.get(`${local}/api/mock/reset`);
  await request.get(`${local}/api/mock/origins`);
  const audio = silentMpeg();
  let primaryDown = false;
  const primaryHits: string[] = [];
  await page.route('**/*', async (route) => {
    const req = route.request();
    const url = new URL(req.url());
    if (url.origin !== primary && url.origin !== reserve) {
      await route.abort('failed');
      return;
    }
    if (url.pathname.endsWith('/events')) {
      await route.fulfill({
        status: 200,
        contentType: 'text/event-stream',
        body: ': connected\n\n',
      });
      return;
    }
    if (url.origin === primary) {
      if (
        primaryDown &&
        (url.pathname === '/origins.json' ||
          url.pathname.startsWith('/api/public') ||
          url.pathname.endsWith('/radio.mp3'))
      ) {
        primaryHits.push(url.pathname);
        await route.fulfill({
          status: 503,
          contentType: 'application/json',
          body: '{"detail":"primary_unavailable"}',
          headers: { 'access-control-allow-origin': primary },
        });
        return;
      }
      if (url.pathname.endsWith('/radio.mp3')) {
        await route.fulfill({
          status: 200,
          contentType: 'audio/mpeg',
          body: audio,
          headers: { 'access-control-allow-origin': primary },
        });
        return;
      }
      await proxyRouteToMock(page, route, 'radio.example');
      return;
    }
    if (url.pathname.endsWith('/radio.mp3')) {
      await route.fulfill({
        status: 200,
        contentType: 'audio/mpeg',
        body: audio,
        headers: { 'access-control-allow-origin': primary },
      });
      return;
    }
    await proxyRouteToMock(page, route, 'reserve.example', primary);
  });

  await page.goto(`${primary}/`);
  await expect(page.locator('.public-hero__title')).toHaveText('Ночной трамвай');
  await expect(page.locator('.public')).toHaveAttribute('data-metadata-origin', primary);

  primaryDown = true;
  await page.evaluate(() => window.dispatchEvent(new Event('online')));
  await expect(page.locator('.public')).toHaveAttribute('data-metadata-origin', reserve, {
    timeout: 10_000,
  });
  await expect(page.locator('.public')).toHaveAttribute('data-metadata-origin-role', 'reserve');
  await expect(page.locator('.public')).toHaveAttribute('data-audio-origin', '');
  await expect(page.locator('.public-connection-note')).toHaveCount(0);

  await page.locator('.public-hero__controls .play-fab').click();
  await expect(page.locator('.public-hero__controls-title')).toHaveText('Слушаете эфир', {
    timeout: 18_000,
  });
  const audioEl = page.locator('audio');
  await expect(page.locator('.public')).toHaveAttribute('data-audio-origin', reserve);
  await expect(page.locator('.public')).toHaveAttribute('data-audio-origin-role', 'reserve');
  await expect
    .poll(async () => audioEl.evaluate((el: HTMLAudioElement) => el.currentSrc || el.src))
    .toMatch(/^https:\/\/reserve\.example\/vanilla-dream\/radio\.mp3/);
  await expect.poll(async () => audioEl.evaluate((el: HTMLAudioElement) => el.currentTime))
    .toBeGreaterThan(0.2);
  const before = await audioEl.evaluate((el: HTMLAudioElement) => ({
    src: el.src,
    currentSrc: el.currentSrc,
    time: el.currentTime,
    paused: el.paused,
  }));

  primaryDown = false;
  await expect(page.locator('.public')).toHaveAttribute('data-metadata-origin', primary, {
    timeout: 15_000,
  });
  await expect(page.locator('.public')).toHaveAttribute('data-last-working-origin', primary);
  await expect(page.locator('.public')).toHaveAttribute('data-metadata-origin-role', 'primary');
  await expect(page.locator('.public')).toHaveAttribute('data-audio-origin', reserve);
  await expect(page.locator('.public')).toHaveAttribute('data-audio-origin-role', 'reserve');
  const after = await audioEl.evaluate((el: HTMLAudioElement) => ({
    src: el.src,
    currentSrc: el.currentSrc,
    time: el.currentTime,
    paused: el.paused,
  }));
  expect(after.src).toBe(before.src);
  expect(after.currentSrc).toBe(before.currentSrc);
  expect(after.paused).toBe(false);
  expect(after.time).toBeGreaterThanOrEqual(before.time);
  await expect(page.locator('audio')).toHaveCount(1);

  await openPublicLinks(page);
  await expect(page.locator('.public-connection-note')).toHaveCount(0);
  await expect(page.locator('.player-links__connected')).toHaveCount(0);
  await expect(page.locator('.player-sheet')).not.toContainText('Подключено через резервный адрес');
  await expect(page.locator('.link-group[data-origin-role="primary"]'))
    .toHaveAttribute('data-current-connection', 'true');
  await expect(page.locator('.link-group[data-origin-role="reserve"]')
    .filter({ hasText: new URL(reserve).hostname }))
    .toHaveAttribute('data-current-connection', 'true');
  await page.getByRole('tab', { name: 'О станции' }).click();
  const about = page.locator('.station-about');
  await expect(about).toHaveAttribute('data-metadata-origin', primary);
  await expect(about).toHaveAttribute('data-metadata-origin-role', 'primary');
  await expect(about).toHaveAttribute('data-audio-origin', reserve);
  await expect(about).toHaveAttribute('data-audio-origin-role', 'reserve');
  await expect(about).toHaveAttribute('data-last-working-origin', primary);
  await expect(about.locator('[data-origin-kind="metadata"]')).toContainText('radio.example');
  await expect(about.locator('[data-origin-kind="metadata"]')).toContainText('основной');
  await expect(about.locator('[data-origin-kind="audio"]')).toContainText('reserve.example');
  await expect(about.locator('[data-origin-kind="audio"]')).toContainText('резервный');

  // Новый локальный запуск после восстановления primary использует основной адрес.
  await page.locator('.player-sheet__header .play-fab').click();
  await expect(page.locator('.public')).toHaveAttribute('data-audio-origin', '');
  await page.locator('.player-sheet__header .play-fab').click();
  await expect(page.locator('.public')).toHaveAttribute('data-audio-origin', primary, {
    timeout: 18_000,
  });
  await expect
    .poll(async () => audioEl.evaluate((el: HTMLAudioElement) => el.currentSrc || el.src))
    .toMatch(/^https:\/\/radio\.example\/vanilla-dream\/radio\.mp3/);
  expect(primaryHits).toContain('/api/public/stations/vanilla-dream/now-playing');
});

test('M3U and PLS follow the requested allowed origin', async ({ request }) => {
  await request.get(`${local}/api/mock/reset`);
  await request.get(`${local}/api/mock/origins`);
  await request.get(`${local}/api/mock/primary?host=radio.example`);

  for (const [host, origin] of [['radio.example', primary], ['reserve.example', reserve]] as const) {
    const m3u = await request.get(`${local}/vanilla-dream/radio.m3u`, {
      headers: { 'x-forwarded-host': host },
    });
    expect(m3u.ok()).toBe(true);
    expect(await m3u.text()).toContain(`${origin}/vanilla-dream/radio.mp3`);
    expect(await m3u.text()).not.toContain(`${origin === primary ? reserve : primary}/vanilla-dream/radio.mp3`);
    const pls = await request.get(`${local}/vanilla-dream/radio.pls`, {
      headers: { 'x-forwarded-host': host },
    });
    expect(pls.ok()).toBe(true);
    expect(await pls.text()).toContain(`File1=${origin}/vanilla-dream/radio.mp3`);
  }
});

test('clipboard feedback is shown only after a successful copy', async ({ page, request }) => {
  await request.get(`${local}/api/mock/reset`);
  await page.goto(`${local}/`);
  await openPublicLinks(page);
  await expect(page.locator('.link-row').first()).toBeVisible();
  await page.evaluate(() => {
    Object.defineProperty(navigator, 'clipboard', {
      configurable: true,
      value: { writeText: () => Promise.reject(new Error('denied')) },
    });
    document.execCommand = () => false;
  });
  const copy = page.locator('.link-row').first().locator('.copy-btn');
  const initialLabel = await copy.getAttribute('aria-label');
  await copy.click();
  await page.waitForTimeout(250);
  await expect(copy).not.toHaveAttribute('aria-label', 'Скопировано');
  await expect(copy).toHaveAttribute('aria-label', initialLabel ?? '');
});
