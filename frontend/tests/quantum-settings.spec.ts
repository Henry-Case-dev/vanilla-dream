import { test, expect } from '@playwright/test';
import type { APIRequestContext, Page } from '@playwright/test';
import { mkdirSync } from 'node:fs';

const BASE = 'http://127.0.0.1:4199';
const SHOT_DIR = 'C:/Users/main/AppData/Local/Temp/opencode/stability05-quantum';

test.describe.configure({ mode: 'serial' });

test.beforeEach(async ({ context, request }) => {
  await request.get(`${BASE}/api/mock/reset`);
  await context.clearCookies();
  await context.addCookies([{ name: 'mock_session', value: '1', url: BASE }]);
  mkdirSync(SHOT_DIR, { recursive: true });
});

async function setRandomness(
  request: APIRequestContext,
  params: Record<string, string | number | undefined>,
): Promise<void> {
  const query = new URLSearchParams();
  for (const [key, value] of Object.entries(params)) {
    if (value !== undefined) query.set(key, String(value));
  }
  const response = await request.get(`${BASE}/api/mock/randomness?${query.toString()}`);
  expect(response.ok()).toBe(true);
}

async function openSettings(page: Page) {
  await page.goto('/admin/settings');
  const card = page.locator('.settings-panel.quantum-card');
  await expect(card).toBeVisible();
  await expect(card.locator('.quantum-status')).not.toHaveText('Загрузка…');
  return card;
}

async function randomnessLog(request: APIRequestContext) {
  const response = await request.get(`${BASE}/api/mock/randomness-log`);
  return ((await response.json()) as { requests: Array<{ method: string; has_key: boolean }> })
    .requests;
}

test('not configured: password draft, show/hide, single connect request and no key leaks', async ({
  page,
  request,
}) => {
  await setRandomness(request, {
    configured: 0,
    secret: 'saved-secret-must-not-render',
    state: 'not_configured',
    last_source: 'lfdr',
    checked_at: '2026-11-30T09:40:00Z',
    quota: 'none',
    delay_ms: 350,
  });

  const responses: unknown[] = [];
  page.on('response', async (response) => {
    const path = new URL(response.url()).pathname;
    if (path.startsWith('/api/admin/settings/anu') || path === '/api/admin/settings/qrng') {
      try {
        responses.push(await response.json());
      } catch {
        /* not JSON */
      }
    }
  });

  const card = await openSettings(page);

  const headings = (await page.locator('.settings-grid h2').allTextContents()).map((text) =>
    text.trim(),
  );
  expect(headings).toEqual([
    'Вещание',
    'Расписание',
    'Квантовое перемешивание',
    'Хранилище',
    'Службы',
    'Доступ',
  ]);

  await expect(card.locator('.quantum-provider')).toContainText('ANU Quantum Numbers');
  await expect(card.locator('.quantum-status')).toHaveText('Не подключён');
  await expect(card.locator('.quantum-foot__source')).toHaveText('Последний источник: LfDR');
  await expect(card.locator('.quantum-foot__meta')).toContainText('Проверено:');

  const link = card.getByRole('link', { name: /Получить API-ключ/ });
  await expect(link).toHaveAttribute('href', 'https://quantumnumbers.anu.edu.au/');
  await expect(link).toHaveAttribute('target', '_blank');

  const key = card.getByLabel('API-ключ', { exact: true });
  await expect(key).toHaveAttribute('type', 'password');
  await expect(key).toHaveValue('');
  const connect = card.getByRole('button', { name: 'Подключить', exact: true });
  await expect(connect).toBeDisabled();
  await expect(card.getByRole('button', { name: /Показать API-ключ/ })).toHaveCount(0);

  await expect(card.getByRole('button', { name: 'Проверить', exact: true })).toHaveCount(0);
  await expect(card.getByRole('button', { name: 'Заменить', exact: true })).toHaveCount(0);
  await expect(card.getByRole('button', { name: 'Отключить', exact: true })).toHaveCount(0);
  await card.screenshot({ path: `${SHOT_DIR}/quantum-card-not-configured-1366x768.png` });

  await key.fill('anu-draft-connect');
  await expect(connect).toBeEnabled();
  await card.screenshot({ path: `${SHOT_DIR}/quantum-card-draft-1366x768.png` });
  await expect(card.getByRole('button', { name: 'Показать API-ключ' })).toBeVisible();
  await card.getByRole('button', { name: 'Показать API-ключ' }).click();
  await expect(key).toHaveAttribute('type', 'text');
  await expect(key).toHaveValue('anu-draft-connect');
  await card.getByRole('button', { name: 'Скрыть API-ключ' }).click();
  await expect(key).toHaveAttribute('type', 'password');

  // Двойной синхронный клик не должен отправить второе подключение.
  await connect.evaluate((element) => {
    (element as HTMLButtonElement).click();
    (element as HTMLButtonElement).click();
  });
  await expect(card.locator('.quantum-status')).toHaveText('Проверяем…');
  await expect(card.locator('.quantum-actions .btn .spin').first()).toBeVisible();
  await expect(card.locator('.quantum-status')).toHaveText('Подключён');
  await expect(key).toHaveValue('');
  await expect(card.getByRole('button', { name: /Показать API-ключ/ })).toHaveCount(0);
  // Кнопка «Подключить» исчезла — фокус возвращается в стабильное поле.
  await expect(key).toBeFocused();

  const log = await randomnessLog(request);
  expect(log.filter((entry) => entry.method === 'POST')).toHaveLength(1);
  expect(log.find((entry) => entry.method === 'POST')?.has_key).toBe(true);
  expect(log.filter((entry) => entry.method === 'PUT')).toHaveLength(1);
  expect(log.find((entry) => entry.method === 'PUT')?.has_key).toBe(true);

  // Ключ не попадает ни в текст страницы, ни в ответы admin API.
  const bodyText = await page.locator('body').innerText();
  expect(bodyText).not.toContain('anu-draft-connect');
  expect(bodyText).not.toContain('saved-secret-must-not-render');
  for (const body of responses) {
    const serialised = JSON.stringify(body);
    expect(serialised).not.toContain('anu-draft-connect');
    expect(serialised).not.toContain('saved-secret-must-not-render');
  }
  // Последний источник не выдумывается после подключения ключа.
  await expect(card.locator('.quantum-foot__source')).toHaveText('Последний источник: LfDR');
});

test('load failure ends in a terminal label and both retry paths refetch', async ({
  page,
  request,
}) => {
  await setRandomness(request, {
    configured: 0,
    state: 'not_configured',
    last_source: 'null',
    quota: 'none',
  });

  let fail = true;
  let calls = 0;
  await page.route('**/api/admin/settings/qrng', async (route) => {
    calls += 1;
    if (fail) {
      await route.fulfill({
        status: 500,
        contentType: 'application/json',
        body: JSON.stringify({
          detail: { code: 'qrng_unavailable', message: 'Не удалось получить состояние.' },
        }),
      });
      return;
    }
    // Небольшая задержка, чтобы проверить spinner именно во время запроса.
    await new Promise((resolve) => setTimeout(resolve, 200));
    await route.continue();
  });

  await page.goto('/admin/settings');
  const card = page.locator('.settings-panel.quantum-card');
  await expect(card.locator('.quantum-status')).toHaveText('Недоступно');
  await expect(card.locator('.quantum-status')).not.toHaveText('Загрузка…');
  await expect(card.locator('.quantum-status .spin')).toHaveCount(0);
  await expect(card.getByRole('button', { name: 'Повторить' })).toBeVisible();
  await card.screenshot({ path: `${SHOT_DIR}/quantum-card-load-error-1366x768.png` });
  const firstCalls = calls;
  expect(firstCalls).toBeGreaterThanOrEqual(1);

  fail = false;
  await card.getByRole('button', { name: 'Повторить' }).click();
  await expect(card.locator('.quantum-status')).toHaveText('Загрузка…');
  await expect(card.locator('.quantum-status .spin')).toBeVisible();
  await expect(card.locator('.quantum-status')).toHaveText('Не подключён');
  expect(calls).toBe(firstCalls + 1);

  // Страничная кнопка «Обновить» тоже перезапрашивает карточку.
  await page.getByRole('button', { name: 'Обновить', exact: true }).click();
  await expect.poll(() => calls).toBe(firstCalls + 2);
  await expect(card.locator('.quantum-status')).toHaveText('Не подключён');
});

test('configured: saved check, failed replace keeps draft, successful replace and confirmed disable', async ({
  page,
  request,
}) => {
  await setRandomness(request, {
    configured: 1,
    secret: 'anu-saved-key',
    state: 'connected',
    last_source: 'anu',
    checked_at: '2026-11-30T09:40:00Z',
    quota: 'none',
    delay_ms: 350,
  });

  const card = await openSettings(page);
  await expect(card.locator('.quantum-status')).toHaveText('Подключён');
  await expect(card.locator('.quantum-foot__source')).toHaveText('Последний источник: ANU');

  const key = card.getByLabel('API-ключ', { exact: true });
  await expect(key).toHaveValue('');
  await expect(card.getByRole('button', { name: /Показать API-ключ/ })).toHaveCount(0);
  await expect(card.getByRole('link', { name: /Получить API-ключ/ })).toHaveCount(0);
  await expect(card.getByRole('button', { name: 'Заменить', exact: true })).toHaveCount(0);

  const testButton = card.getByRole('button', { name: 'Проверить', exact: true });
  const disableButton = card.getByRole('button', { name: 'Отключить', exact: true });
  await expect(testButton).toBeVisible();
  await expect(disableButton).toBeVisible();

  // Поле не пересоздаётся во время проверки.
  await key.evaluate((element) => {
    element.dataset.identity = 'quantum-key';
  });
  const audio = page.locator('audio').first();
  const hasAudio = (await audio.count()) > 0;
  if (hasAudio) {
    await audio.evaluate((element) => {
      element.dataset.identity = 'player-audio';
    });
  }
  await testButton.evaluate((element) => {
    (element as HTMLButtonElement).click();
    (element as HTMLButtonElement).click();
  });
  await expect(card.locator('.quantum-status')).toHaveText('Проверяем…');
  await expect(card.locator('.quantum-actions .btn .spin').first()).toBeVisible();
  await expect(card.locator('.quantum-status')).toHaveText('Подключён');
  await expect(key).toHaveAttribute('data-identity', 'quantum-key');
  if (hasAudio) await expect(audio).toHaveAttribute('data-identity', 'player-audio');
  let log = await randomnessLog(request);
  expect(log.filter((entry) => entry.method === 'POST')).toHaveLength(1);
  expect(log.filter((entry) => entry.method === 'POST')[0]?.has_key).toBe(false);

  await setRandomness(request, { delay_ms: 0 });

  // Неудачная замена не выдаёт себя за успех и не сбрасывает черновик.
  await key.fill('bad-key');
  const replace = card.getByRole('button', { name: 'Заменить', exact: true });
  await expect(replace).toBeVisible();
  await expect(replace).toHaveClass(/btn--primary/);
  await expect(card.getByRole('link', { name: /Получить API-ключ/ })).toBeVisible();
  await replace.click();
  await expect(card.getByRole('alert')).toContainText('ANU отклонил ключ');
  await expect(card.locator('.quantum-status')).toHaveText('Подключён');
  await expect(key).toHaveValue('bad-key');
  await expect(page.locator('.banner--error')).toHaveCount(0);
  await card.screenshot({ path: `${SHOT_DIR}/quantum-card-failed-replace-1366x768.png` });

  // Сетевая/серверная ошибка проверки так же оставляет черновик и подключение.
  await key.fill('error-key');
  await replace.click();
  await expect(card.getByRole('alert')).toContainText('ANU временно недоступен');
  await expect(card.locator('.quantum-status')).toHaveText('Подключён');
  await expect(key).toHaveValue('error-key');

  // Ошибка самого сохранения после успешной проверки.
  await key.fill('save-fails-key');
  await replace.click();
  await expect(card.getByRole('alert')).toContainText('Не удалось проверить ключ ANU');
  await expect(card.locator('.quantum-status')).toHaveText('Подключён');
  await expect(key).toHaveValue('save-fails-key');

  // 422 от сохранения: ключ не принят, прежнее подключение и черновик целы.
  await key.fill('save-rejects-key');
  await replace.click();
  await expect(card.getByRole('alert')).toContainText('ANU не принял этот ключ');
  await expect(card.locator('.quantum-status')).toHaveText('Подключён');
  await expect(key).toHaveValue('save-rejects-key');

  // Успешная замена очищает черновик.
  await key.fill('anu-new-key');
  await replace.click();
  await expect(card.locator('.quantum-status')).toHaveText('Подключён');
  await expect(key).toHaveValue('');
  await expect(card.getByRole('alert')).toHaveCount(0);
  await expect(key).toBeFocused();
  log = await randomnessLog(request);
  expect(log.filter((entry) => entry.method === 'PUT').at(-1)?.has_key).toBe(true);

  // Escape отменяет подтверждение отключения и не трогает ключ.
  await disableButton.click();
  const dialog = page.getByRole('dialog', { name: 'Отключить ANU?' });
  await expect(dialog).toBeVisible();
  await page.keyboard.press('Escape');
  await expect(dialog).toBeHidden();
  await expect(card.locator('.quantum-status')).toHaveText('Подключён');

  // Клавиатурой: Cancel -> Tab на Confirm -> Enter.
  await disableButton.click();
  await expect(dialog).toBeVisible();
  await page.keyboard.press('Tab');
  await page.keyboard.press('Enter');
  await expect(dialog).toBeHidden();
  await expect(card.locator('.quantum-status')).toHaveText('Не подключён');
  await expect(card.locator('.quantum-foot__source')).toHaveText('Последний источник: ANU');
  await expect(key).toHaveValue('');
  await expect(key).toBeFocused();
  await expect(card.getByRole('button', { name: 'Подключить', exact: true })).toBeDisabled();
  await expect(card.getByRole('link', { name: /Получить API-ключ/ })).toBeVisible();
});

test('connect and saved-key failures keep the draft and show the reason inline', async ({
  page,
  request,
}) => {
  await setRandomness(request, {
    configured: 0,
    state: 'not_configured',
    last_source: 'null',
    quota: 'none',
  });
  const card = await openSettings(page);
  const key = card.getByLabel('API-ключ', { exact: true });
  const connect = card.getByRole('button', { name: 'Подключить', exact: true });

  await key.fill('bad-key');
  await connect.click();
  await expect(card.locator('.quantum-status')).toHaveText('Неверный ключ');
  await expect(card.getByRole('alert')).toContainText('ANU отклонил ключ');
  await expect(key).toHaveValue('bad-key');
  await expect(card.getByRole('button', { name: 'Подключить', exact: true })).toBeEnabled();

  await key.fill('quota-key');
  await connect.click();
  await expect(card.locator('.quantum-status')).toHaveText('Лимит запросов');
  await expect(card.getByRole('alert')).toContainText('Лимит запросов ANU исчерпан');
  await expect(key).toHaveValue('quota-key');

  await key.fill('unavailable-key');
  await connect.click();
  await expect(card.locator('.quantum-status')).toHaveText('Временно недоступен');
  await expect(card.getByRole('alert')).toContainText('ANU временно недоступен');
  await expect(key).toHaveValue('unavailable-key');

  await key.fill('error-key');
  await connect.click();
  await expect(card.locator('.quantum-status')).toHaveText('Временно недоступен');
  await expect(card.getByRole('alert')).toContainText('ANU временно недоступен');
  await expect(key).toHaveValue('error-key');

  // Проверка сохранённого ключа, который сервер считает неверным.
  await setRandomness(request, {
    configured: 1,
    secret: 'bad-key',
    state: 'connected',
    last_source: 'anu',
    quota: 'none',
  });
  await page.reload();
  await expect(card.locator('.quantum-status')).toHaveText('Подключён');
  await key.fill('draft-keep-after-test');
  await card.getByRole('button', { name: 'Проверить', exact: true }).click();
  await expect(card.locator('.quantum-status')).toHaveText('Неверный ключ');
  await expect(card.getByRole('alert')).toContainText('ANU отклонил сохранённый ключ');
  await expect(key).toHaveValue('draft-keep-after-test');
  await card.screenshot({ path: `${SHOT_DIR}/quantum-card-saved-check-failure-1366x768.png` });
  // Mock зеркалит backend: candidate-check не отравляет сохранённый источник.
  const stillSaved = await (await request.get(`${BASE}/api/mock/randomness`)).json();
  expect(stillSaved.sources.anu.state).toBe('connected');
  expect(stillSaved.sources.anu.configured).toBe(true);

  // Свежий валидный статус снимает локальный вердикт и ошибку.
  await page.getByRole('button', { name: 'Обновить', exact: true }).click();
  await expect(card.locator('.quantum-status')).toHaveText('Подключён');
  await expect(card.getByRole('alert')).toHaveCount(0);

  // Сохранённый, но ещё ни разу не проверенный ключ честно остаётся «Не проверен».
  await setRandomness(request, {
    configured: 1,
    secret: 'never-checked-key',
    state: 'unknown',
    last_source: 'null',
    quota: 'none',
  });
  await page.reload();
  await expect(card.locator('.quantum-status')).toHaveText('Не проверен');
  await expect(card.locator('.quantum-status')).not.toHaveText('Подключён');
});

test('status labels and the last completed source match the server facts', async ({ page, request }) => {
  const cases: Array<{
    params: Record<string, string | number | undefined>;
    label: string;
    source: string;
    reason: string | null;
  }> = [
    {
      params: { configured: 1, state: 'unknown', last_source: 'null' },
      label: 'Не проверен',
      source: '—',
      reason: null,
    },
    {
      params: { configured: 1, state: 'auth_error', last_source: 'local' },
      label: 'Неверный ключ',
      source: 'Локальный',
      reason: 'Проверьте API-ключ ANU',
    },
    {
      params: { configured: 1, state: 'rate_limited', last_source: 'lfdr' },
      label: 'Лимит запросов',
      source: 'LfDR',
      reason: 'Лимит запросов, используется резервный источник',
    },
    {
      params: { configured: 1, state: 'rate_limited', last_source: 'null' },
      label: 'Лимит запросов',
      source: '—',
      reason: 'Лимит запросов ANU, попробуйте позже',
    },
    {
      params: { configured: 1, state: 'error', last_source: 'local' },
      label: 'Временно недоступен',
      source: 'Локальный',
      reason: 'ANU временно недоступен, попробуйте позже',
    },
    {
      params: { configured: 1, state: 'quota_exhausted', last_source: 'anu' },
      label: 'Лимит запросов',
      source: 'ANU',
      reason: 'Лимит запросов ANU, попробуйте позже',
    },
    {
      params: { configured: 1, state: 'connected', last_source: 'anu' },
      label: 'Подключён',
      source: 'ANU',
      reason: null,
    },
    {
      params: { configured: 0, state: 'not_configured', last_source: 'null' },
      label: 'Не подключён',
      source: '—',
      reason: null,
    },
  ];

  for (const item of cases) {
    await setRandomness(request, {
      ...item.params,
      checked_at: '2026-11-30T09:40:00Z',
      quota: 'none',
    });
    await page.goto('/admin/settings');
    const card = page.locator('.settings-panel.quantum-card');
    await expect(card).toBeVisible();
    await expect(card.locator('.quantum-status')).toHaveText(item.label);
    await expect(card.locator('.quantum-foot__source')).toHaveText(
      `Последний источник: ${item.source}`,
    );
    if (item.reason) {
      await expect(card.locator('.quantum-reason')).toHaveText(item.reason);
    } else {
      await expect(card.locator('.quantum-reason')).toHaveCount(0);
    }
  }

  // Квота без последующей операции не должна утверждать, что уже был fallback.
  await setRandomness(request, {
    configured: 1,
    state: 'rate_limited',
    last_source: 'null',
    quota: 'none',
  });
  await page.goto('/admin/settings');
  const card = page.locator('.settings-panel.quantum-card');
  await expect(card.locator('.quantum-reason')).not.toContainText('резервный');
});

test('saving station settings neither sends nor resets the ANU draft', async ({ page, request }) => {
  await setRandomness(request, {
    configured: 1,
    secret: 'anu-saved-key',
    state: 'connected',
    last_source: 'anu',
    checked_at: '2026-11-30T09:40:00Z',
    quota: 'none',
  });

  const settingsRequests: string[] = [];
  const settingsResponses: unknown[] = [];
  page.on('request', (req) => {
    if (req.method() === 'PUT' && new URL(req.url()).pathname === '/api/admin/settings') {
      settingsRequests.push(req.postData() ?? '');
    }
  });
  page.on('response', async (response) => {
    if (
      response.request().method() === 'PUT' &&
      new URL(response.url()).pathname === '/api/admin/settings'
    ) {
      try {
        settingsResponses.push(await response.json());
      } catch {
        /* not JSON */
      }
    }
  });

  const before = await (
    await page.request.get(`${BASE}/api/admin/station/state`)
  ).json();

  const card = await openSettings(page);
  await expect(card.locator('.quantum-status')).toHaveText('Подключён');
  const key = card.getByLabel('API-ключ', { exact: true });
  await key.fill('anu-draft-kept-across-settings-save');

  await page.getByLabel('Название станции').fill('Vanilla Dream Radio Test');
  await page.getByRole('button', { name: 'Сохранить вещание' }).click();
  await expect(page.getByText('Настройки вещания сохранены')).toBeVisible();

  await expect(key).toHaveValue('anu-draft-kept-across-settings-save');
  await expect(card.locator('.quantum-status')).toHaveText('Подключён');
  await expect(card.getByRole('link', { name: /Получить API-ключ/ })).toBeVisible();
  expect(await randomnessLog(request)).toHaveLength(0);

  expect(settingsRequests).toHaveLength(1);
  expect(settingsRequests[0]).not.toContain('api_key');
  expect(settingsRequests[0]).not.toContain('anu-draft-kept-across-settings-save');
  for (const body of settingsResponses) {
    expect(JSON.stringify(body)).not.toContain('anu-draft-kept-across-settings-save');
    expect(JSON.stringify(body)).not.toContain('anu-saved-key');
  }

  const savedSettings = await (await page.request.get(`${BASE}/api/admin/settings`)).json();
  expect(savedSettings.station_name).toBe('Vanilla Dream Radio Test');
  const after = await (await page.request.get(`${BASE}/api/admin/station/state`)).json();
  expect(after.desired).toBe(before.desired);
  expect(after.status).toBe(before.status);
  expect(after.mode).toBe(before.mode);
});

test('keyboard: Escape clears the draft, Enter connects and replaces, Tab reaches the reveal control', async ({
  page,
  request,
}) => {
  await setRandomness(request, {
    configured: 0,
    state: 'not_configured',
    last_source: 'lfdr',
    quota: 'none',
  });
  const card = await openSettings(page);
  const key = card.getByLabel('API-ключ', { exact: true });

  await key.focus();
  await page.keyboard.type('anu-keyboard-connect');
  await expect(key).toHaveValue('anu-keyboard-connect');
  await page.keyboard.press('Escape');
  await expect(key).toHaveValue('');
  await expect(card.getByRole('button', { name: /Показать API-ключ/ })).toHaveCount(0);

  await key.focus();
  await page.keyboard.type('anu-keyboard-connect');
  await page.keyboard.press('Tab');
  await expect(page.locator(':focus')).toHaveAttribute('aria-label', 'Показать API-ключ');
  await key.focus();
  await page.keyboard.press('Enter');
  await expect(card.locator('.quantum-status')).toHaveText('Подключён');
  await expect(key).toHaveValue('');

  await key.fill('anu-keyboard-replace');
  await key.focus();
  await page.keyboard.press('Enter');
  await expect(card.locator('.quantum-status')).toHaveText('Подключён');
  await expect(key).toHaveValue('');
  const log = await randomnessLog(request);
  expect(log.filter((entry) => entry.method === 'PUT')).toHaveLength(2);
});

test('settings card fits desktop and mobile without horizontal overflow and no console errors', async ({
  page,
  request,
}) => {
  await setRandomness(request, {
    configured: 1,
    secret: 'anu-saved-key',
    state: 'connected',
    last_source: 'anu',
    checked_at: '2026-11-30T09:40:00Z',
    quota: 'none',
  });

  const consoleErrors: string[] = [];
  page.on('console', (message) => {
    if (message.type() === 'error') consoleErrors.push(message.text());
  });

  const viewports = [
    { width: 1920, height: 1080, name: 'desktop-1920x1080' },
    { width: 1366, height: 768, name: 'desktop-1366x768' },
    { width: 390, height: 844, name: 'mobile-390x844' },
  ];

  for (const viewport of viewports) {
    await page.setViewportSize({ width: viewport.width, height: viewport.height });
    await page.goto('/admin/settings');
    const card = page.locator('.settings-panel.quantum-card');
    await expect(card).toBeVisible();
    await expect(card.locator('.quantum-status')).toHaveText('Подключён');

    const metrics = await page.evaluate(() => ({
      scrollWidth: document.documentElement.scrollWidth,
      innerWidth: window.innerWidth,
    }));
    expect(metrics.scrollWidth).toBeLessThanOrEqual(metrics.innerWidth + 1);

    const cardBox = await card.boundingBox();
    const inputBox = await card.getByLabel('API-ключ', { exact: true }).boundingBox();
    const actionsBox = await card.locator('.quantum-actions').boundingBox();
    expect(cardBox).not.toBeNull();
    expect(inputBox).not.toBeNull();
    expect(actionsBox).not.toBeNull();
    if (cardBox && inputBox && actionsBox) {
      expect(inputBox.x).toBeGreaterThanOrEqual(cardBox.x);
      expect(inputBox.x + inputBox.width).toBeLessThanOrEqual(cardBox.x + cardBox.width + 1);
      expect(actionsBox.x).toBeGreaterThanOrEqual(cardBox.x);
      expect(actionsBox.x + actionsBox.width).toBeLessThanOrEqual(cardBox.x + cardBox.width + 1);
      if (viewport.width === 390) {
        expect(inputBox.width).toBeGreaterThan(cardBox.width * 0.6);
      }
    }

    await page.screenshot({
      path: `${SHOT_DIR}/settings-quantum-${viewport.name}.png`,
      fullPage: true,
    });
    await card.screenshot({ path: `${SHOT_DIR}/quantum-card-${viewport.name}.png` });

    if (viewport.width === 390) {
      const key = card.getByLabel('API-ключ', { exact: true });
      await key.fill('draft-key-mobile');
      await expect(card.getByRole('button', { name: 'Заменить', exact: true })).toBeVisible();
      const draftMetrics = await page.evaluate(() => ({
        scrollWidth: document.documentElement.scrollWidth,
        innerWidth: window.innerWidth,
      }));
      expect(draftMetrics.scrollWidth).toBeLessThanOrEqual(draftMetrics.innerWidth + 1);
      await card.screenshot({ path: `${SHOT_DIR}/quantum-card-mobile-390x844-draft.png` });
    }
  }

  // Худший по длине статус на мобильной ширине переносится, а не создаёт скролл.
  await page.setViewportSize({ width: 390, height: 844 });
  await setRandomness(request, {
    configured: 1,
    state: 'error',
    last_source: 'local',
    quota: 'none',
  });
  await page.goto('/admin/settings');
  const narrowCard = page.locator('.settings-panel.quantum-card');
  await expect(narrowCard.locator('.quantum-status')).toHaveText('Временно недоступен');
  await expect(narrowCard.locator('.quantum-reason')).toBeVisible();
  const narrowMetrics = await page.evaluate(() => ({
    scrollWidth: document.documentElement.scrollWidth,
    innerWidth: window.innerWidth,
  }));
  expect(narrowMetrics.scrollWidth).toBeLessThanOrEqual(narrowMetrics.innerWidth + 1);
  await narrowCard.screenshot({ path: `${SHOT_DIR}/quantum-card-mobile-390x844-unavailable.png` });

  expect(consoleErrors).toEqual([]);
});

test('no QRNG labels or badges appear in the player, queue, media, playlists or public page', async ({
  page,
}) => {
  const forbidden = /ANU|LfDR|Квантов/i;
  await page.goto('/');
  await expect(page.locator('body')).toBeVisible();
  await expect(page.locator('body')).not.toContainText(forbidden);

  await page.goto('/admin');
  await expect(page.locator('.player-bar')).toBeVisible();
  await expect(page.locator('.player-bar')).not.toContainText(forbidden);
  await expect(page.locator('.queue-panel')).not.toContainText(forbidden);

  await page.goto('/admin/library');
  await expect(page.locator('.page')).not.toContainText(forbidden);

  await page.goto('/admin/playlists');
  await expect(page.locator('.page')).not.toContainText(forbidden);

  await page.goto('/admin/playlists/p1');
  await expect(page.locator('.page')).not.toContainText(forbidden);
});
