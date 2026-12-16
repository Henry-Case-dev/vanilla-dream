import { expect, test } from '@playwright/test';
import type { APIRequestContext, Page } from '@playwright/test';

const BASE = process.env.PW_FIX_UI_BASE || 'http://127.0.0.1:4199';
const COOKIE = { cookie: 'mock_session=1' };

async function mock(request: APIRequestContext, path: string): Promise<void> {
  const response = await request.get(`${BASE}${path}`, { headers: COOKIE });
  expect(response.ok(), path).toBe(true);
}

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

async function enableOnboarding(page: Page): Promise<void> {
  await page.goto('/admin/stations/vanilla-dream');
  await page.evaluate(() => {
    localStorage.setItem(
      'vd.onboarding.v1:station:acc_owner:st_vanilladream',
      JSON.stringify({ status: 'active' }),
    );
    localStorage.setItem(
      'vd.onboarding.v1:account:acc_owner',
      JSON.stringify({ status: 'active' }),
    );
  });
  await page.reload();
}

function occurrences(text: string, needle: string): number {
  return text.split(needle).length - 1;
}

test.beforeEach(async ({ context, request }) => {
  await request.get(`${BASE}/api/mock/reset`);
  await context.clearCookies();
  await context.addCookies([{ name: 'mock_session', value: '1', url: BASE }]);
});

test('server error without lifecycle.error stays visible once in hero with safe id and onboarding next step', async ({
  page,
  request,
}) => {
  const errors = collectErrors(page);
  await mock(
    request,
    '/api/mock/station?desired=playing&status=error&reason=engine_unavailable&last_error=' +
      encodeURIComponent('Не удалось запустить движок. Проверьте службу и журнал.') +
      '&last_error_id=err_srv_only&last_error_correlation_id=req_srv_only&bump=1',
  );
  await enableOnboarding(page);

  const heroError = page.locator('.np-hero__error');
  await expect(heroError).toContainText(
    'Ошибка: Не удалось запустить движок. Проверьте службу и журнал.',
  );
  await expect(heroError).toContainText('ID ошибки: err_srv_only / req_srv_only');
  await expect(page.locator('.broadcast-action__error')).toHaveCount(0);
  await expect(page.locator('.np-hero__error')).toHaveCount(1);
  await expect(page.locator('.toast--error')).toHaveCount(0);
  // ID не повторяется в шапке/onboarding: одна диагностика — один блок.
  await expect(page.locator('.page-header__status')).not.toContainText('err_srv_only');
  await expect(page.locator('.page-header__status')).not.toContainText('req_srv_only');
  const onboarding = page.locator('.first-broadcast');
  await expect(onboarding).toContainText('Запустите эфир заново');
  await expect(onboarding).toContainText('Нажмите «Повторить запуск» вверху.');
  await expect(onboarding).not.toContainText('Не удалось запустить движок');
  await expect(onboarding).not.toContainText('err_srv_only');
  await expect(onboarding).not.toContainText('Ваше радио в эфире');
  const bodyText = await page.locator('body').innerText();
  expect(occurrences(bodyText, 'err_srv_only')).toBe(1);
  expect(errors).toEqual([]);
});

test('start failure with server error status shows one inline action block, no hero/onboarding/toast duplicate', async ({
  page,
  request,
}) => {
  const errors = collectErrors(page);
  await mock(request, '/api/mock/station?desired=stopped&status=off&bump=1');
  await enableOnboarding(page);
  await page.route('**/api/admin/stations/vanilla-dream/station/start', async (route) => {
    // Сервер фиксирует ошибку движка и одновременно отвечает 502 на команду.
    await mock(
      request,
      '/api/mock/station?desired=playing&status=error&reason=engine_unavailable&last_error=' +
        encodeURIComponent('Старая ошибка сервера') +
        '&last_error_id=err_srv_old&last_error_correlation_id=req_srv_old&bump=1',
    );
    await route.fulfill({
      status: 502,
      contentType: 'application/json',
      body: JSON.stringify({
        detail: {
          code: 'engine_start_failed',
          message: 'Не удалось запустить движок. Проверьте службу и журнал.',
          error_id: 'err_fix_1',
          correlation_id: 'req_fix_1',
        },
      }),
    });
  });
  const main = page.locator('[data-testid="broadcast-main-action"]');
  await expect(main).toHaveText('Запустить эфир');
  await main.click();

  const actionError = page.locator('.broadcast-action__error');
  await expect(actionError).toContainText('Не удалось запустить движок');
  await expect(actionError).toContainText('err_fix_1 / req_fix_1');
  await expect(page.locator('.np-hero__error')).toHaveCount(0);
  await expect(page.locator('.page-header__status')).not.toContainText('err_fix_1');
  await expect(page.locator('.toast--error')).toHaveCount(0);
  await expect(page.locator('.page-header__status .status-pill')).not.toContainText('В эфире');

  const onboarding = page.locator('.first-broadcast');
  await expect(onboarding).toContainText('Не удалось запустить эфир');
  await expect(onboarding).toContainText('Повторите запуск кнопкой вверху.');
  await expect(onboarding).not.toContainText('Не удалось запустить движок');
  await expect(onboarding).not.toContainText('err_fix_1');
  await expect(onboarding).not.toContainText('req_fix_1');
  await expect(onboarding).not.toContainText('Ваше радио в эфире');

  const bodyText = await page.locator('body').innerText();
  expect(occurrences(bodyText, 'Не удалось запустить движок')).toBe(1);
  expect(occurrences(bodyText, 'err_fix_1')).toBe(1);
  expect(errors).toEqual([]);
});

test('source error is shown once in SourceControl without hero/action/toast duplicate', async ({
  page,
  request,
}) => {
  const errors = collectErrors(page);
  await mock(request, '/api/mock/station?desired=playing&status=on_air&reason=playing&bump=1');
  await page.goto('/admin/stations/vanilla-dream');
  await page.route('**/api/admin/stations/vanilla-dream/station/mode', (route) =>
    route.fulfill({
      status: 502,
      contentType: 'application/json',
      body: JSON.stringify({
        detail: {
          code: 'engine_sync_failed',
          message: 'Движок не подтвердил изменение очереди.',
          error_id: 'err_src_ui',
          correlation_id: 'req_src_ui',
        },
      }),
    }),
  );
  await page.locator('.source-control').getByRole('button', { name: 'Автоматически' }).click();
  const sourceError = page.locator('.source-control__error');
  await expect(sourceError).toContainText('Движок не подтвердил изменение очереди.');
  await expect(sourceError).toContainText('err_src_ui / req_src_ui');
  await expect(page.locator('.broadcast-action__error')).toHaveCount(0);
  await expect(page.locator('.np-hero__error')).toHaveCount(0);
  await expect(page.locator('.toast--error')).toHaveCount(0);
  const bodyText = await page.locator('body').innerText();
  expect(occurrences(bodyText, 'err_src_ui')).toBe(1);
  expect(errors).toEqual([]);
});

test('unknown start stays neutral in overview and onboarding without false error or success', async ({
  page,
  request,
}) => {
  const errors = collectErrors(page);
  await mock(request, '/api/mock/station?desired=stopped&status=off&bump=1');
  await enableOnboarding(page);
  await page.route('**/api/admin/stations/vanilla-dream/station/start', (route) => route.abort());
  const main = page.locator('[data-testid="broadcast-main-action"]');
  await main.click();
  await expect(page.locator('[data-broadcast-kind]')).toHaveAttribute(
    'data-broadcast-kind',
    'unknown',
  );
  const onboarding = page.locator('.first-broadcast');
  await expect(onboarding).toContainText('Состояние эфира уточняется');
  await expect(onboarding).not.toContainText('Ваше радио в эфире');
  await expect(onboarding).not.toContainText('Не удалось запустить эфир');
  await expect(page.locator('.broadcast-action__error')).toHaveCount(0);
  await expect(page.locator('.np-hero__error')).toHaveCount(0);
  await expect(page.locator('.toast--error')).toHaveCount(0);
  expect(errors).toEqual([]);
});

test('raw server error text is hidden in hero diagnostics while the safe id remains', async ({
  page,
  request,
}) => {
  const errors = collectErrors(page);
  await mock(
    request,
    '/api/mock/station?desired=playing&status=error&reason=engine_unavailable&last_error=' +
      encodeURIComponent('Traceback (most recent call last): stderr RAW_SECRET /etc/vdradio/secret') +
      '&last_error_id=err_raw_hero&last_error_correlation_id=req_raw_hero&bump=1',
  );
  await page.goto('/admin/stations/vanilla-dream');
  const heroError = page.locator('.np-hero__error');
  await expect(heroError).toContainText('Ошибка: Неизвестная ошибка');
  await expect(heroError).toContainText('ID ошибки: err_raw_hero / req_raw_hero');
  await expect(page.locator('body')).not.toContainText('RAW_SECRET');
  await expect(page.locator('body')).not.toContainText('Traceback');
  await expect(page.locator('body')).not.toContainText('/etc/vdradio');
  await expect(page.locator('.broadcast-action__error')).toHaveCount(0);
  await expect(page.locator('.toast--error')).toHaveCount(0);
  expect(errors).toEqual([]);
});
