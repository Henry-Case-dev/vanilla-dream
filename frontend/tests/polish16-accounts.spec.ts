import { expect, test } from '@playwright/test';
import type { APIRequestContext, Page } from '@playwright/test';

const BASE = 'http://127.0.0.1:4199';
const COOKIE = { cookie: 'mock_session=1' };

test.beforeEach(async ({ context, request }) => {
  await request.get(`${BASE}/api/mock/reset`);
  await context.clearCookies();
  await context.addCookies([{ name: 'mock_session', value: '1', url: BASE }]);
});

async function createInvitedAdmin(
  request: APIRequestContext,
  username: string,
  password = 'secret-pass-1',
): Promise<string> {
  const invite = await request.post(`${BASE}/api/platform/invitations`, {
    headers: COOKIE,
    data: { station_ids: ['st_vanilladream'], can_create: true, ttl_hours: 72 },
  });
  expect(invite.ok()).toBeTruthy();
  const { token } = (await invite.json()) as { token: string };
  const accepted = await request.post(`${BASE}/api/invitations/${token}/accept`, {
    data: { username, password },
  });
  expect(accepted.ok()).toBeTruthy();
  await request.get(`${BASE}/api/mock/set-user?username=owner&role=owner`);
  const list = await request.get(`${BASE}/api/platform/admins`, { headers: COOKIE });
  const payload = (await list.json()) as {
    admins: Array<{ id: string; username: string }>;
  };
  const account = payload.admins.find((item) => item.username === username);
  expect(account).toBeTruthy();
  return account!.id;
}

async function stationConfigRevision(request: APIRequestContext): Promise<number> {
  const response = await request.get(`${BASE}/api/admin/stations/vanilla-dream/config`, {
    headers: COOKIE,
  });
  expect(response.ok()).toBeTruthy();
  return ((await response.json()) as { revision: number }).revision;
}

test('active and blocked accounts are separated; block and unblock keep assignments and station', async ({
  page,
  request,
}) => {
  const errors: string[] = [];
  page.on('pageerror', (error) => errors.push(error.message));
  page.on('console', (message) => {
    if (message.type() === 'error') errors.push(message.text());
  });
  await createInvitedAdmin(request, 'friend');
  const stationRevision = await stationConfigRevision(request);
  await page.goto('/admin/admins');
  await expect(page).toHaveURL(/\/admin\/settings\/admins$/);
  await expect(page.getByRole('heading', { name: 'Учётные записи' })).toBeVisible();
  await expect(page.locator('.admin-accounts-summary')).toContainText('Активных: 2');
  const friendRow = page.locator('.admins-list .admin-row').filter({ hasText: 'friend' });
  await expect(friendRow).toContainText('Администратор');
  await expect(friendRow).toContainText('Vanilla Dream Radio');
  await expect(friendRow).toContainText('Может создавать радио');
  await expect(page.locator('.admins-blocked')).toHaveCount(0);

  await page.getByRole('button', { name: 'Действия с администратором friend' }).click();
  await expect(page.getByRole('menuitem', { name: 'Заблокировать доступ' })).toBeEnabled();
  await expect(page.getByRole('menuitem', { name: 'Удалить аккаунт' })).toBeEnabled();
  await page.getByRole('menuitem', { name: 'Заблокировать доступ' }).click();
  const blockDialog = page.getByRole('dialog', { name: 'Заблокировать доступ?' });
  await expect(blockDialog).toContainText('Назначения и права сохранятся');
  await expect(blockDialog).toContainText('Станции, музыка и эфир не изменятся');
  await blockDialog.getByRole('button', { name: 'Заблокировать доступ' }).click();
  await expect(blockDialog).toBeHidden();

  // No manual refresh: active list updates and blocked section appears collapsed.
  await expect(page.locator('.admin-accounts-summary')).toContainText('Активных: 1');
  await expect(page.locator('.admin-accounts-summary')).toContainText('Заблокировано: 1');
  await expect(page.locator('.admins-list .admin-row').filter({ hasText: 'friend' })).toHaveCount(0);
  const blockedDetails = page.locator('details.admins-blocked');
  await expect(blockedDetails).toBeVisible();
  await expect(blockedDetails).not.toHaveAttribute('open', '');
  await expect(blockedDetails.locator('summary')).toHaveText('Заблокированные (1)');
  await expect(blockedDetails.locator('.admin-row')).toBeHidden();
  await blockedDetails.locator('summary').click();
  const blockedRow = blockedDetails.locator('.admin-row');
  await expect(blockedRow).toContainText('Заблокирован');
  await expect(blockedRow).toContainText('friend');
  await expect(blockedRow).toContainText('Vanilla Dream Radio');
  await expect(blockedRow).toContainText('Может создавать радио');
  await expect(blockedRow).toContainText('Заблокирован:');
  await expect(blockedRow.getByRole('button', { name: 'Разблокировать доступ' })).toBeVisible();
  await expect(blockedRow.getByRole('button', { name: 'Удалить аккаунт' })).toBeVisible();

  // Blocked account cannot log in; station state is untouched.
  const deniedLogin = await request.post(`${BASE}/api/auth/login`, {
    data: { username: 'friend', password: 'secret-pass-1' },
  });
  expect(deniedLogin.status()).toBe(401);
  expect(await stationConfigRevision(request)).toBe(stationRevision);

  await blockedRow.getByRole('button', { name: 'Разблокировать доступ' }).click();
  const unblockDialog = page.getByRole('dialog', { name: 'Разблокировать доступ?' });
  await expect(unblockDialog).toContainText('Старые сессии и ссылки сброса пароля не восстановятся');
  await unblockDialog.getByRole('button', { name: 'Разблокировать доступ' }).click();
  await expect(unblockDialog).toBeHidden();
  await expect(page.locator('.admins-blocked')).toHaveCount(0);
  const restoredRow = page.locator('.admins-list .admin-row').filter({ hasText: 'friend' });
  await expect(restoredRow).toBeVisible();
  await expect(restoredRow).toContainText('Vanilla Dream Radio');
  await expect(restoredRow).toContainText('Может создавать радио');

  const restoredLogin = await request.post(`${BASE}/api/auth/login`, {
    data: { username: 'friend', password: 'secret-pass-1' },
  });
  expect(restoredLogin.ok()).toBeTruthy();
  await request.get(`${BASE}/api/mock/set-user?username=owner&role=owner`);
  expect(await stationConfigRevision(request)).toBe(stationRevision);

  // Desktop 1920 and mobile 390: expanded blocked row has no horizontal overflow.
  await page.setViewportSize({ width: 1920, height: 1080 });
  await expect(
    await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth),
  ).toBeLessThanOrEqual(1);
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto('/admin/admins');
  await page.getByRole('button', { name: 'Действия с администратором friend' }).click();
  await page.getByRole('menuitem', { name: 'Заблокировать доступ' }).click();
  await page.getByRole('dialog', { name: 'Заблокировать доступ?' }).getByRole('button', {
    name: 'Заблокировать доступ',
  }).click();
  const mobileBlocked = page.locator('details.admins-blocked');
  await mobileBlocked.locator('summary').click();
  const overflow = await page.evaluate(
    () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
  );
  expect(overflow).toBeLessThanOrEqual(1);
  await expect(mobileBlocked.getByRole('button', { name: 'Разблокировать доступ' })).toBeVisible();
  expect(errors).toEqual([]);
});

test('delete account removes row immediately, frees username and preserves station', async ({
  page,
  request,
}) => {
  await createInvitedAdmin(request, 'friend');
  const stationRevision = await stationConfigRevision(request);
  await page.goto('/admin/admins');
  await expect(page).toHaveURL(/\/admin\/settings\/admins$/);

  await page.getByRole('button', { name: 'Действия с администратором friend' }).click();
  await page.getByRole('menuitem', { name: 'Удалить аккаунт' }).click();
  const dialog = page.getByRole('dialog', { name: 'Удалить аккаунт?' });
  await expect(dialog).toContainText('логин освободится');
  await expect(dialog).toContainText('Станции, музыка и эфир не изменятся');
  const confirmButton = dialog.getByRole('button', { name: 'Удалить аккаунт' });
  await expect(confirmButton).toBeDisabled();
  await dialog.getByLabel('Логин для подтверждения').fill('wrong');
  await expect(dialog.getByText('Логин не совпадает')).toBeVisible();
  await expect(confirmButton).toBeDisabled();
  await dialog.getByLabel('Логин для подтверждения').fill('friend');
  await expect(dialog.getByText('Логин не совпадает')).toHaveCount(0);
  await expect(confirmButton).toBeEnabled();
  await confirmButton.click();
  await expect(dialog).toBeHidden();

  // Disappears without any manual refresh, and no blocked section remains.
  await expect(page.locator('.admin-row').filter({ hasText: 'friend' })).toHaveCount(0);
  await expect(page.locator('.admins-blocked')).toHaveCount(0);
  await expect(page.locator('.admin-accounts-summary')).toContainText('Активных: 1');
  expect(await stationConfigRevision(request)).toBe(stationRevision);

  // Username is free for a fresh invitation acceptance.
  const invite = await request.post(`${BASE}/api/platform/invitations`, {
    headers: COOKIE,
    data: { station_ids: ['st_vanilladream'], can_create: false, ttl_hours: 72 },
  });
  const { token } = (await invite.json()) as { token: string };
  const recreated = await request.post(`${BASE}/api/invitations/${token}/accept`, {
    data: { username: 'friend', password: 'new-secret-pass1' },
  });
  expect(recreated.ok()).toBeTruthy();
});

test('second owner can be blocked/deleted; last owner stays protected and 409 is shown once', async ({
  page,
  request,
}) => {
  const friendId = await createInvitedAdmin(request, 'friend');
  const promoted = await request.patch(`${BASE}/api/platform/accounts/${friendId}`, {
    headers: COOKIE,
    data: { role: 'owner', revision: 1 },
  });
  expect(promoted.ok()).toBeTruthy();
  await page.goto('/admin/admins');
  const ownerRows = page.locator('.admins-list .admin-row').filter({ hasText: 'Владелец' });
  await expect(ownerRows).toHaveCount(2);
  await page.getByRole('button', { name: 'Действия с администратором friend' }).click();
  await expect(page.getByRole('menuitem', { name: 'Заблокировать доступ' })).toBeEnabled();
  await expect(page.getByRole('menuitem', { name: 'Удалить аккаунт' })).toBeEnabled();
  await page.keyboard.press('Escape');

  // Simulate a stale revision conflict on block and verify the error shows once.
  let conflicted = false;
  await page.route('**/api/platform/accounts/*/block', async (route) => {
    if (conflicted) {
      await route.continue();
      return;
    }
    conflicted = true;
    const current = await request.get(`${BASE}/api/platform/admins`, { headers: COOKIE });
    const payload = (await current.json()) as {
      admins: Array<Record<string, unknown>>;
    };
    const target = payload.admins.find((item) => item.id === friendId);
    await route.fulfill({
      status: 409,
      contentType: 'application/json',
      body: JSON.stringify({
        detail: {
          code: 'revision_conflict',
          message: 'Доступ уже изменён. Обновите данные и повторите.',
          current: target,
        },
      }),
    });
  });
  await page.getByRole('button', { name: 'Действия с администратором friend' }).click();
  await page.getByRole('menuitem', { name: 'Заблокировать доступ' }).click();
  const dialog = page.getByRole('dialog', { name: 'Заблокировать доступ?' });
  await dialog.getByRole('button', { name: 'Заблокировать доступ' }).click();
  await expect(dialog.getByRole('alert')).toHaveText(
    'Данные аккаунта уже изменились. Список обновлён. Повторите действие.',
  );
  await expect(
    page.getByText('Данные аккаунта уже изменились. Список обновлён. Повторите действие.'),
  ).toHaveCount(1);
  await dialog.getByRole('button', { name: 'Отмена' }).click();

  // Last active owner protected only when they are the sole owner.
  await page.unroute('**/api/platform/accounts/*/block');
  await page.getByRole('button', { name: 'Действия с администратором owner' }).click();
  await expect(page.getByRole('menuitem', { name: 'Заблокировать доступ' })).toBeEnabled();
  await page.keyboard.press('Escape');
  // Remove the second owner so only the acting owner remains.
  const removed = await request.delete(`${BASE}/api/platform/accounts/${friendId}`, {
    headers: COOKIE,
    data: { revision: 2 },
  });
  expect(removed.ok()).toBeTruthy();
  await page.reload();
  await page.getByRole('button', { name: 'Действия с администратором owner' }).click();
  await expect(page.getByRole('menuitem', { name: 'Заблокировать доступ' })).toBeDisabled();
  await expect(page.getByRole('menuitem', { name: 'Удалить аккаунт' })).toBeDisabled();
});

test('open tab drops to login on focus when session is revoked and clears local account keys', async ({
  page,
}) => {
  await page.goto('/admin/settings/admins');
  await expect(page).toHaveURL(/\/admin\/settings\/admins$/);
  await expect(page.getByRole('heading', { name: 'Учётные записи' })).toBeVisible();

  await page.evaluate(() => {
    window.localStorage.setItem('vd.onboarding.v1:account:acc_owner', '{"status":"active"}');
    window.localStorage.setItem('vd.upload.batch:vanilla-dream', 'batch-1');
    window.localStorage.setItem('vd.export.job:vanilla-dream', 'job-1');
  });

  await page.route('**/api/auth/me', (route) =>
    route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({ authenticated: false }),
    }),
  );
  await page.evaluate(() => {
    window.dispatchEvent(new Event('focus'));
  });
  await expect(page.getByRole('heading', { name: 'Панель управления' })).toBeVisible();
  await expect
    .poll(() =>
      page.evaluate(() => {
        const keys: string[] = [];
        for (let index = 0; index < window.localStorage.length; index += 1) {
          const key = window.localStorage.key(index);
          if (key && (key.startsWith('vd.onboarding.v1') || key.startsWith('vd.upload.batch') || key.startsWith('vd.export.job'))) {
            keys.push(key);
          }
        }
        return keys;
      }),
    )
    .toEqual([]);
});
