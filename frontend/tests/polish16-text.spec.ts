import { expect, test } from '@playwright/test';
import type { APIRequestContext, Page } from '@playwright/test';

const BASE = process.env.PW_TEXT_BASE || 'http://127.0.0.1:4199';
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

async function mock(request: APIRequestContext, path: string): Promise<void> {
  const response = await request.get(`${BASE}${path}`, { headers: COOKIE });
  expect(response.ok(), path).toBe(true);
}

async function createInvitation(
  request: APIRequestContext,
  options: { stationIds?: string[]; canCreate?: boolean } = {},
): Promise<string> {
  const response = await request.post(`${BASE}/api/platform/invitations`, {
    headers: COOKIE,
    data: {
      station_ids: options.stationIds ?? [],
      can_create: options.canCreate ?? false,
      ttl_hours: 72,
    },
  });
  expect(response.ok()).toBe(true);
  return ((await response.json()) as { token: string }).token;
}

test.beforeEach(async ({ context, request }) => {
  await request.get(`${BASE}/api/mock/reset`);
  await context.clearCookies();
  await context.addCookies([{ name: 'mock_session', value: '1', url: BASE }]);
});

test('InviteAccept shows station names, a create invitation or a defensive assignment hint without the forbidden line', async ({
  page,
  context,
  request,
}) => {
  const withStation = await createInvitation(request, {
    stationIds: ['st_vanilladream'],
    canCreate: true,
  });
  const onlyCreate = await createInvitation(request, { canCreate: true });
  const empty = await createInvitation(request, { canCreate: false });
  await context.clearCookies();

  await page.goto(`/invite/${withStation}`);
  await expect(page.getByText('Доступные станции: Vanilla Dream Radio')).toBeVisible();
  await expect(page.getByText('Можно создавать свои радиостанции')).toBeVisible();
  await expect(page.getByText('Доступ к существующим станциям не назначен')).toHaveCount(0);

  await page.goto(`/invite/${onlyCreate}`);
  await expect(
    page.getByText('Создайте аккаунт, чтобы запустить собственное радио.'),
  ).toBeVisible();
  await expect(page.getByText(/^Доступные станции:/)).toHaveCount(0);
  await expect(page.getByText('Доступ к существующим станциям не назначен')).toHaveCount(0);
  await expect(page.getByText('Можно создавать свои радиостанции')).toHaveCount(0);

  await page.goto(`/invite/${empty}`);
  await expect(page.getByText('Станции назначит владелец.')).toBeVisible();
  await expect(page.getByText('Доступ к существующим станциям не назначен')).toHaveCount(0);
  await expect(
    page.getByText('Создайте аккаунт, чтобы запустить собственное радио.'),
  ).toHaveCount(0);
});

test('InviteAccept with can_create and no stations keeps acceptance and onboarding flow', async ({
  page,
  request,
}) => {
  const errors = collectErrors(page);
  const token = await createInvitation(request, { canCreate: true });
  await page.context().clearCookies();
  await page.goto(`/invite/${token}`);
  await expect(
    page.getByText('Создайте аккаунт, чтобы запустить собственное радио.'),
  ).toBeVisible();
  await page.getByLabel('Логин').fill('newradio');
  await page.getByLabel('Пароль', { exact: true }).fill('secret-pass-1');
  await page.getByLabel('Подтверждение пароля').fill('secret-pass-1');
  await page.getByRole('button', { name: 'Создать аккаунт' }).click();
  await expect(page).toHaveURL(/\/admin\/all-stations$/, { timeout: 10_000 });
  await expect(page.getByRole('heading', { name: 'Все станции' })).toBeVisible();
  expect(errors).toEqual([]);
});

test('known and unknown errors are short, sanitized and shown once without raw exceptions', async ({
  page,
  request,
}) => {
  const errors = collectErrors(page);

  // Raw legacy/backend error text must be sanitized before rendering, while ids stay visible.
  const params = new URLSearchParams({
    status: 'error',
    reason: 'engine_unavailable',
    last_error: 'Traceback (most recent call last): stderr RAW_SECRET /etc/vdradio/secret',
    last_error_id: 'err_raw_text',
    last_error_correlation_id: 'req_raw_text',
    service_state: 'failed',
    bump: '1',
  });
  await mock(request, `/api/mock/station?${params.toString()}`);
  await page.goto('/admin/stations/vanilla-dream/settings');
  const services = page.locator('.settings-panel').filter({
    has: page.getByRole('heading', { name: 'Службы станции' }),
  });
  await expect(services.locator('.service-row').filter({ hasText: 'Liquidsoap' })).toContainText(
    'Ошибка: Неизвестная ошибка',
  );
  await expect(services).toContainText('err_raw_text / req_raw_text');
  await expect(page.locator('body')).not.toContainText('RAW_SECRET');
  await expect(page.locator('body')).not.toContainText('Traceback');
  await expect(page.locator('body')).not.toContainText('/etc/vdradio');

  await mock(request, '/api/mock/station?status=on_air&reason=playing&last_error=&last_error_id=&last_error_correlation_id=&service_state=&bump=1');
  await mock(request, '/api/mock/c?config_runtime_apply=unreachable');
  await page.goto('/admin/stations/vanilla-dream/settings');
  await page.getByLabel('Название станции').fill('Новое имя');
  const about = page.locator('.settings-panel').filter({
    has: page.getByRole('heading', { name: 'О станции' }),
  });
  await about.getByRole('button', { name: 'Сохранить', exact: true }).click();
  await expect(about.locator('.save-state--warning')).toContainText(
    'Сохранено, но не применено на станции',
  );
  await expect(about.getByRole('alert')).toContainText('служба станции недоступна');
  // The persistent cause is shown inline once; no duplicate error toast.
  await expect(page.locator('.toast--error')).toHaveCount(0);

  // A raw 500 detail is never rendered; only the safe message and id are shown.
  await mock(request, '/api/mock/c?config_runtime_apply=');
  await page.route('**/api/admin/stations/vanilla-dream/config', async (route) => {
    if (route.request().method() === 'PUT') {
      await route.fulfill({
        status: 500,
        contentType: 'application/json',
        body: JSON.stringify({
          detail: {
            code: 'internal_error',
            message: 'Traceback (most recent call last): stderr RAW_SECRET /etc/secret',
            error_id: 'err_500_raw',
          },
        }),
      });
      return;
    }
    await route.continue();
  });
  await page.getByLabel('Название станции').fill('Ещё одно имя');
  await about.getByRole('button', { name: 'Сохранить', exact: true }).click();
  await expect(about.locator('.save-state--error')).toContainText('Неизвестная ошибка');
  await expect(about.locator('.save-state--error')).toContainText('err_500_raw');
  await expect(about.locator('.save-state--error')).not.toContainText('RAW_SECRET');
  await expect(about.locator('.save-state--error')).not.toContainText('/etc/secret');

  expect(errors).toEqual([]);
});

test('admin text revision stays consistent across platform and station settings', async ({
  page,
}) => {
  await page.goto('/admin/platform');
  await expect(page.getByText('Настройки платформы, службы и обслуживание')).toBeVisible();
  const services = page.locator('.settings-panel').filter({
    has: page.getByRole('heading', { name: 'Общие службы' }),
  });
  await expect(services).toContainText('Общие службы и перезапуск платформы');
  await expect(services).toContainText('Сервер: работает · Движок: работает');

  await page.goto('/admin/stations/vanilla-dream/settings');
  const stationServices = page.locator('.settings-panel').filter({
    has: page.getByRole('heading', { name: 'Службы станции' }),
  });
  await expect(stationServices).toContainText('Службы станции');
  await expect(page.getByText('Название для метаданных потока')).toBeHidden();
  await page.getByText('Дополнительно').click();
  await expect(page.getByText('Название для метаданных потока')).toBeVisible();
  await expect(page.getByText('История показывается в часовом поясе слушателя')).toBeVisible();

  await page.goto('/admin/admins');
  await expect(page.getByText('Администраторы, приглашения и сброс паролей')).toBeVisible();
});

test('onboarding failure never claims success and the action block carries the diagnostic id', async ({
  page,
  request,
}) => {
  await mock(request, '/api/mock/station?desired=stopped');
  await page.goto('/admin/stations/vanilla-dream');
  await page.evaluate(() => {
    const stationId = 'st_vanilladream';
    localStorage.setItem(
      `vd.onboarding.v1:station:acc_owner:${encodeURIComponent(stationId)}`,
      JSON.stringify({ status: 'active' }),
    );
  });
  await page.reload();
  await page.route('**/api/admin/stations/vanilla-dream/station/start', (route) =>
    route.fulfill({
      status: 502,
      contentType: 'application/json',
      body: JSON.stringify({
        detail: {
          code: 'engine_start_failed',
          message: 'Не удалось запустить движок. Проверьте службу и журнал.',
          error_id: 'err_start_text',
          correlation_id: 'req_start_text',
        },
      }),
    }),
  );
  const onboarding = page.locator('.first-broadcast');
  await expect(onboarding).toBeVisible();
  await page.locator('[data-testid="broadcast-main-action"]').click();
  await expect(onboarding).toBeVisible();
  await expect(onboarding).not.toContainText('Ваше радио в эфире');
  await expect(onboarding).toContainText('Не удалось запустить эфир');
  const block = page.locator('.broadcast-action__error');
  await expect(block).toContainText('Не удалось запустить движок');
  await expect(block).toContainText('err_start_text / req_start_text');
  await expect(page.locator('body')).not.toContainText('RAW_SECRET');
});
