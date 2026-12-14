import { test, expect } from '@playwright/test';
import type { Page } from '@playwright/test';

const BASE = 'http://127.0.0.1:4199';
const VIEWPORTS = [
  [1920, 1080],
  [1366, 768],
  [390, 844],
] as const;
const STOPPED_LISTENER_DETAIL =
  'Вещание приостановлено. Эфир вернётся после запуска станцией.';
const OPERATOR_INSTRUCTION =
  'Станция не вещает. Запустите эфир кнопкой в нижней панели.';
const shots = process.env.VD_WEB_SHOTS;

function collectErrors(page: Page): string[] {
  const errors: string[] = [];
  page.on('pageerror', (error) => errors.push(error.message));
  page.on('console', (message) => {
    if (message.type() === 'error') errors.push(message.text());
  });
  return errors;
}

test.beforeEach(async ({ context, request }) => {
  await request.get(`${BASE}/api/mock/reset`);
  await context.clearCookies();
  await context.addCookies([{ name: 'mock_session', value: '1', url: BASE }]);
});

test('an already listening visitor can stop after an external station shutdown', async ({
  page,
  context,
  request,
}) => {
  const errors = collectErrors(page);
  await context.clearCookies();
  await page.addInitScript(() => {
    Object.defineProperty(HTMLMediaElement.prototype, 'paused', {
      configurable: true,
      get: () => false,
    });
    Object.defineProperty(HTMLMediaElement.prototype, 'readyState', {
      configurable: true,
      get: () => 4,
    });
    HTMLMediaElement.prototype.play = () => Promise.resolve();
    HTMLMediaElement.prototype.pause = () => undefined;
  });

  for (const [width, height] of VIEWPORTS) {
    await request.get(`${BASE}/api/mock/station?desired=playing`);
    await page.setViewportSize({ width, height });
    await page.goto(`${BASE}/`);
    await page.evaluate(() => {
      (window as unknown as { __vdPublicNoReload?: boolean }).__vdPublicNoReload = true;
    });

    const fab = page.locator('.play-fab');
    const title = page.locator('.public-hero__controls-title');
    await expect(title).toHaveText('Слушать эфир');
    await fab.click();
    await expect(title).toHaveText('Слушаете эфир');

    // Остановка приходит извне страницы слушателя, как от оператора станции.
    await request.get(`${BASE}/api/mock/station?desired=stopped`);

    await expect(title).toHaveText('Остановить прослушивание', { timeout: 5000 });
    await expect(fab).toHaveAttribute('aria-label', 'Остановить прослушивание');
    await expect(fab).toHaveAttribute('title', 'Остановить прослушивание');
    const footer = page.locator('.public__footer-icon');
    await expect(footer).toHaveAttribute('aria-label', 'Остановить прослушивание');
    await expect(footer).toHaveAttribute('title', 'Остановить прослушивание');
    await expect(page.locator('.public-hero__artist')).toHaveText(STOPPED_LISTENER_DETAIL);
    await expect(page.locator('.status-pill')).toHaveAttribute(
      'title',
      STOPPED_LISTENER_DETAIL,
    );
    expect(
      await page.evaluate(
        () =>
          (window as unknown as { __vdPublicNoReload?: boolean }).__vdPublicNoReload ===
          true,
      ),
    ).toBe(true);
    expect(
      await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth),
    ).toBe(true);

    if (shots) {
      await page.screenshot({
        path: `${shots}/p1-listening-stopped-${width}.png`,
        fullPage: true,
      });
    }

    await fab.click();
    await expect(title).toHaveText('Прослушивание недоступно');
    await expect(fab).toBeDisabled();
    await expect(footer).toBeDisabled();
    expect(
      await page.evaluate(() => {
        const audio = document.querySelector('audio');
        return audio ? !audio.hasAttribute('src') : true;
      }),
    ).toBe(true);
  }

  expect(errors).toEqual([]);
});

test('an already open admin overview follows an external shutdown without reload', async ({
  page,
  request,
}) => {
  const errors = collectErrors(page);

  for (const [width, height] of VIEWPORTS) {
    await request.get(`${BASE}/api/mock/station?desired=playing`);
    await page.setViewportSize({ width, height });
    await page.goto(`${BASE}/admin`);

    const header = page.locator('.page-header__status .status-pill');
    await expect(header).toContainText('В эфире');
    await expect(page.locator('.np-hero__title')).toHaveText('Ночной трамвай');
    await page.evaluate(() => {
      (window as unknown as { __vdAdminNoReload?: boolean }).__vdAdminNoReload = true;
    });

    // Остановка выполняется вне этой вкладки; страница не перезагружается.
    await request.get(`${BASE}/api/mock/station?desired=stopped`);

    await expect(header).toHaveText('Эфир остановлен', { timeout: 6000 });
    await expect(page.locator('.np-hero__title')).toHaveText('Эфир остановлен', {
      timeout: 6000,
    });
    await expect(page.locator('.np-hero__artist')).toHaveText(OPERATOR_INSTRUCTION, {
      timeout: 6000,
    });
    await expect(page.locator('.np-hero .eyebrow')).toHaveText('Состояние эфира');
    await expect(page.locator('.pb-air__text')).toHaveText('Остановлен');
    await expect(
      page.getByRole('button', { name: 'Запустить эфир для всех слушателей' }),
    ).toBeEnabled();
    expect(
      await page.evaluate(
        () =>
          (window as unknown as { __vdAdminNoReload?: boolean }).__vdAdminNoReload ===
          true,
      ),
    ).toBe(true);
    expect(
      await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth),
    ).toBe(true);

    if (shots) {
      await page.screenshot({
        path: `${shots}/a1-admin-external-stop-${width}.png`,
        fullPage: false,
      });
    }
  }

  expect(errors).toEqual([]);
});

test('an open admin overview drops a stale runtime stop after the station resumes', async ({
  page,
  request,
}) => {
  const errors = collectErrors(page);
  const runtimeStates: string[] = [];
  page.on('response', async (response) => {
    if (!response.url().endsWith('/api/admin/station/status') || !response.ok()) return;
    try {
      const body = (await response.json()) as { state?: string };
      if (body.state) runtimeStates.push(body.state);
    } catch {
      /* ответ мог быть отменён при уходе со страницы */
    }
  });

  await page.setViewportSize({ width: 1366, height: 768 });
  await page.goto(`${BASE}/admin`);
  const header = page.locator('.page-header__status .status-pill');
  const heroTitle = page.locator('.np-hero__title');
  const airText = page.locator('.pb-air__text');
  await expect(header).toContainText('В эфире');

  await page.evaluate(() => {
    (window as unknown as { __vdAdminNoReload?: boolean }).__vdAdminNoReload = true;
  });

  await request.get(`${BASE}/api/mock/station?desired=stopped`);
  await expect(header).toHaveText('Эфир остановлен', { timeout: 6000 });
  await expect(heroTitle).toHaveText('Эфир остановлен', { timeout: 6000 });
  await expect(airText).toHaveText('Остановлен');

  // Ждём настоящий 15-секундный runtime-опрос, который запомнил off.
  await expect
    .poll(() => runtimeStates[runtimeStates.length - 1], { timeout: 25_000 })
    .toBe('off');

  await page.evaluate(() => {
    (window as unknown as { __vdResumeStartedAt?: number }).__vdResumeStartedAt = Date.now();
  });
  await request.get(`${BASE}/api/mock/station?desired=playing`);

  // Свежий SSE-resume должен сразу перекрыть устаревший runtime off.
  await expect(header).toHaveText('В эфире', { timeout: 6000 });
  await expect(heroTitle).toHaveText('Ночной трамвай', { timeout: 6000 });
  await expect(page.locator('.np-hero .eyebrow')).toHaveText('Сейчас в эфире');
  await expect(airText).toHaveText('В эфире');
  await expect(
    page.getByRole('button', { name: 'Остановить эфир для всех слушателей' }),
  ).toBeEnabled();
  const resumedIn = await page.evaluate(
    () =>
      Date.now() -
      ((window as unknown as { __vdResumeStartedAt?: number }).__vdResumeStartedAt ??
        Date.now()),
  );
  expect(resumedIn).toBeLessThan(6000);
  expect(
    await page.evaluate(
      () =>
        (window as unknown as { __vdAdminNoReload?: boolean }).__vdAdminNoReload ===
        true,
    ),
  ).toBe(true);

  for (const [width, height] of VIEWPORTS) {
    await page.setViewportSize({ width, height });
    await expect(header).toHaveText('В эфире');
    await expect(heroTitle).toHaveText('Ночной трамвай');
    await expect(airText).toHaveText('В эфире');
    expect(
      await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth),
    ).toBe(true);
    if (shots) {
      await page.screenshot({
        path: `${shots}/a1-admin-stale-runtime-resume-${width}.png`,
        fullPage: false,
      });
    }
  }

  expect(errors).toEqual([]);
});

test('stale or failed autorenew checks are not presented as a current fact', async ({
  page,
  request,
}) => {
  const errors = collectErrors(page);
  await request.get(`${BASE}/api/mock/origins`);
  const staleAt = new Date(Date.now() - 2 * 24 * 3600_000).toISOString();
  let mode: 'stale' | 'fresh' | 'error' = 'stale';

  await page.route('**/api/admin/settings/origins', async (route) => {
    if (route.request().method() !== 'GET') {
      await route.continue();
      return;
    }
    if (mode === 'error') {
      // Контрактный сбой без сетевой ошибки: карточка сохраняет прошлые данные.
      await route.fulfill({ json: {} });
      return;
    }
    const response = await route.fetch();
    const body = (await response.json()) as {
      registration?: Record<string, unknown>;
    };
    const checkedAt = mode === 'fresh' ? new Date().toISOString() : staleAt;
    await route.fulfill({
      response,
      json: {
        ...body,
        registration: {
          ...(body.registration ?? {}),
          domain: 'radio.example',
          auto_renew: false,
          checked_at: checkedAt,
          last_success_at: checkedAt,
          error: 'renewal_unsupported',
        },
      },
    });
  });

  await page.goto('/admin/settings');
  const card = page.locator('.domains-card');
  const registration = card.locator('.domains-section--registration');
  await card.locator('.domain-card__details > summary').press('Enter');

  await expect(registration).toContainText('Нет свежих данных о регистрации.');
  await expect(registration).toContainText('Нет свежих данных');
  await expect(registration).not.toContainText('Автопродление включено');
  await expect(card).not.toContainText('Автопродление не поддерживается.');

  for (const [width, height] of VIEWPORTS) {
    await page.setViewportSize({ width, height });
    expect(
      await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth),
    ).toBe(true);
    if (shots) {
      await card.screenshot({ path: `${shots}/s2-autorenew-stale-${width}.png` });
    }
  }

  await page.setViewportSize({ width: 1366, height: 768 });
  mode = 'fresh';
  await page.getByRole('button', { name: 'Обновить', exact: true }).first().click();
  await expect(registration).toContainText('Не настроено');
  await expect(registration).toContainText('Автопродление не поддерживается.');

  mode = 'error';
  await page.getByRole('button', { name: 'Обновить', exact: true }).first().click();
  await expect(card).toContainText('Не удалось обновить список адресов.');
  await expect(registration).toContainText('Нет свежих данных');
  await expect(card).not.toContainText('Автопродление не поддерживается.');

  expect(errors).toEqual([]);
});

test('registration states separate an automatic renewal from a blocking problem', async ({
  page,
  request,
}) => {
  const errors = collectErrors(page);
  await request.get(`${BASE}/api/mock/origins`);
  const checkedAt = new Date().toISOString();
  let registration: Record<string, unknown> = {};

  await page.route('**/api/admin/settings/origins', async (route) => {
    if (route.request().method() !== 'GET') {
      await route.continue();
      return;
    }
    const response = await route.fetch();
    const body = (await response.json()) as Record<string, unknown>;
    await route.fulfill({
      response,
      json: {
        ...body,
        registration: {
          domain: 'radio.example',
          expires_at: '2027-12-14T00:00:00.000Z',
          never_expires: false,
          auto_renew: null,
          checked_at: checkedAt,
          last_success_at: checkedAt,
          error: null,
          error_code: null,
          state: 'automatic',
          warning: null,
          charge_unconfirmed: false,
          ...registration,
        },
      },
    });
  });

  await page.goto('/admin/settings');
  const card = page.locator('.domains-card');
  const section = card.locator('.domains-section--registration');
  const details = card.locator('.domain-card__details');
  const refresh = page.getByRole('button', { name: 'Обновить', exact: true }).first();
  await details.locator('summary').press('Enter');

  await expect(section).toContainText('Автопродление включено');
  await expect(card).not.toContainText('Требует внимания');

  // No configured domain is shown as not configured even without a check time.
  registration = { state: 'unconfigured', domain: null, checked_at: null, auto_renew: false };
  await refresh.click();
  await expect(section).toContainText('Не настроено');
  await expect(section).not.toContainText('Нет свежих данных');

  registration = { state: 'manual', auto_renew: false, checked_at: null };
  await refresh.click();
  await expect(section).toContainText('Не настроено');
  await expect(section).not.toContainText('Нет свежих данных');

  // Real backend DTO for a missing/unreadable worker state: no observation is
  // not a confirmed problem and must not raise an alert.
  registration = {
    state: 'no_data',
    auto_renew: null,
    checked_at: null,
    last_success_at: null,
    error: 'Нет свежих данных DNSHE.',
    error_code: 'unavailable',
  };
  await refresh.click();
  await expect(section).toContainText('Нет свежих данных');
  await expect(section).not.toContainText('Требует внимания');
  await expect(section.getByRole('alert')).toHaveCount(0);

  registration = { state: 'not_required', never_expires: true, auto_renew: null };
  await refresh.click();
  await expect(section).toContainText('Продление не требуется');
  await expect(section).toContainText('Бессрочный');

  // An unconfirmed charge is a confirmed problem without a protocol error.
  registration = {
    state: 'attention',
    charge_unconfirmed: true,
    warning: 'Продление выполнено, но бесплатность не подтверждена ответом DNSHE.',
    error: null,
    error_code: null,
  };
  await refresh.click();
  await expect(section).toContainText('Требует внимания');
  await expect(section).toContainText('бесплатность не подтверждена');
  await expect(section.getByRole('alert')).toHaveCount(0);
  // Technical details must not repeat the registration section.
  await expect(details).not.toContainText('Автопродление');

  registration = {
    state: 'attention',
    charge_unconfirmed: false,
    error_code: 'credentials',
    error: 'DNSHE отклонил запрос. Проверьте доступ к API.',
  };
  await refresh.click();
  await expect(section).toContainText('Требует внимания');
  await expect(section.getByRole('alert')).toContainText('Проверьте доступ к API');

  registration = { state: 'stale', error_code: 'unavailable', error: 'Нет свежих данных DNSHE.' };
  await refresh.click();
  await expect(section).toContainText('Нет свежих данных');
  await expect(section).not.toContainText('Требует внимания');

  // A closed renewal window is a normal scheduling state, not an error.
  registration = {
    state: 'automatic',
    auto_renew: true,
    error_code: null,
    error: 'DNSHE пока не разрешает продление.',
  };
  await refresh.click();
  await expect(section).toContainText('Автопродление включено');
  await expect(section).not.toContainText('Требует внимания');
  await expect(section.getByRole('alert')).toHaveCount(0);

  registration = {
    state: 'automatic',
    auto_renew: true,
    error_code: 'window',
    error: null,
  };
  await refresh.click();
  await expect(section).toContainText('Автопродление включено');
  await expect(section).not.toContainText('Требует внимания');

  registration = {
    state: 'automatic',
    auto_renew: true,
    charge_unconfirmed: true,
    warning: 'Продление выполнено, но бесплатность не подтверждена ответом DNSHE.',
  };
  await refresh.click();
  await expect(section).toContainText('Автопродление включено');
  await expect(section).toContainText('бесплатность не подтверждена');

  for (const [width, height] of VIEWPORTS) {
    await page.setViewportSize({ width, height });
    expect(
      await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth),
    ).toBe(true);
  }

  expect(errors).toEqual([]);
});
