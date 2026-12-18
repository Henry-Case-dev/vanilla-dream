import { test, expect } from '@playwright/test';
import type { APIRequestContext, Page } from '@playwright/test';
import { mkdirSync } from 'node:fs';

const BASE = 'http://127.0.0.1:4199';
const STATION = '/api/admin/stations/vanilla-dream';
const CONFIG = `${STATION}/config`;
const ANU_CHECK = `${STATION}/anu/check`;
const SHOT_DIR = process.env.VD_WEB_SHOTS ?? 'test-results/quantum-shots';
/** Та же маска, что показывает карточка (значение представления, не ключ). */
const MASK = '••••••••••••••••••••••••';
const COOKIE = { cookie: 'mock_session=1' };

type CapturedRequest = { method: string; path: string; body: string };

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

async function configureStationOwn(
  page: Page,
  key: string,
): Promise<void> {
  const current = await page.request.get(`${BASE}${CONFIG}`, { headers: COOKIE });
  expect(current.ok()).toBe(true);
  const body = (await current.json()) as { revision: number };
  const response = await page.request.put(`${BASE}${CONFIG}`, {
    headers: COOKIE,
    data: { anu_mode: 'own', anu_key: key, revision: body.revision },
  });
  expect(response.ok()).toBe(true);
}

async function stationConfig(page: Page) {
  const response = await page.request.get(`${BASE}${CONFIG}`, { headers: COOKIE });
  expect(response.ok()).toBe(true);
  return (await response.json()) as {
    revision: number;
    name: string;
    anu: { mode: string; own_configured: boolean; state: string };
  };
}

async function openSettings(page: Page) {
  await page.goto('/admin/stations/vanilla-dream/settings');
  const card = page.locator('.settings-panel.quantum-card');
  await expect(card).toBeVisible();
  await expect(card.locator('.quantum-provider')).toBeVisible();
  return card;
}

async function randomnessLog(request: APIRequestContext) {
  const response = await request.get(`${BASE}/api/mock/randomness-log`);
  return ((await response.json()) as { requests: Array<{ method: string; has_key: boolean }> })
    .requests;
}

/** Тела всех обращений к станционным API ключа/конфигурации. */
function captureStationRequests(page: Page): CapturedRequest[] {
  const requests: CapturedRequest[] = [];
  page.on('request', (req) => {
    const path = new URL(req.url()).pathname;
    if (path !== CONFIG && path !== ANU_CHECK) return;
    requests.push({ method: req.method(), path, body: req.postData() ?? '' });
  });
  return requests;
}

function captureStationResponses(page: Page): unknown[] {
  const bodies: unknown[] = [];
  page.on('response', async (response) => {
    const path = new URL(response.url()).pathname;
    if (path !== CONFIG && path !== ANU_CHECK) return;
    try {
      bodies.push(await response.json());
    } catch {
      /* not JSON */
    }
  });
  return bodies;
}

function putRequests(requests: CapturedRequest[]) {
  return requests.filter((item) => item.method === 'PUT' && item.path === CONFIG);
}

function checkRequests(requests: CapturedRequest[]) {
  return requests.filter((item) => item.method === 'POST' && item.path === ANU_CHECK);
}

test('inherit not configured: own-key draft, show/hide, single check+save and no key leaks', async ({
  page,
  request,
}) => {
  await setRandomness(request, {
    configured: 0,
    secret: 'saved-secret-must-not-render',
    state: 'not_configured',
    station_last_source: 'lfdr',
    checked_at: '2026-11-30T09:40:00Z',
    quota: 'none',
    delay_ms: 350,
  });

  const responses = captureStationResponses(page);
  const requests = captureStationRequests(page);

  const card = await openSettings(page);

  const headings = (await page.locator('.settings-grid h2').allTextContents()).map((text) =>
    text.trim(),
  );
  expect(headings).toEqual([
    'О станции',
    'Вещание',
    'Расписание',
    'Квантовое перемешивание',
    'Теги и обложки',
    'Хранилище',
    'Службы станции',
    'Опасные действия',
  ]);

  await expect(card.locator('.quantum-provider')).toContainText('ANU Quantum Numbers');
  await expect(card.locator('.quantum-status')).toHaveText('Недоступен');
  await expect(card.locator('.quantum-mode__option').filter({ hasText: 'Общий ключ' }))
    .toHaveAttribute('aria-pressed', 'true');
  await expect(card.locator('.quantum-mode__option').filter({ hasText: 'Свой ключ' }))
    .toHaveAttribute('aria-pressed', 'false');
  await expect(card.locator('.quantum-shared')).toContainText('Используется настройка платформы');
  await expect(card.getByRole('button', { name: 'Подключить свой ключ', exact: true })).toBeVisible();
  await expect(card.locator('.quantum-key--masked')).toHaveCount(0);
  await expect(card.getByLabel('API-ключ', { exact: true })).toHaveCount(0);
  await expect(card.getByRole('button', { name: 'Проверить', exact: true })).toHaveCount(0);
  await expect(card.getByRole('button', { name: 'Заменить ключ', exact: true })).toHaveCount(0);
  await expect(card.getByRole('button', { name: 'Использовать общий', exact: true })).toHaveCount(0);
  await expect(card.locator('.quantum-foot__source')).toHaveText('Последний источник: LfDR');
  await expect(card.locator('.quantum-foot__meta')).toContainText('Последняя проверка:');

  await card.getByRole('button', { name: 'Подключить свой ключ', exact: true }).click();
  const link = card.getByRole('link', { name: /Получить API-ключ/ });
  await expect(link).toHaveAttribute('href', 'https://quantumnumbers.anu.edu.au/');
  await expect(link).toHaveAttribute('target', '_blank');

  const key = card.getByLabel('API-ключ', { exact: true });
  await expect(key).toHaveAttribute('type', 'password');
  await expect(key).toHaveValue('');
  await expect(key).toHaveAttribute('placeholder', 'Введите API-ключ');
  await expect(key).toBeFocused();
  await expect(card.locator('.quantum-key--masked')).toHaveCount(0);

  const save = card.getByRole('button', { name: 'Сохранить ключ', exact: true });
  await expect(card.getByRole('button', { name: 'Отмена', exact: true })).toBeVisible();
  await expect(save).toBeDisabled();
  await expect(card.getByRole('button', { name: /Показать API-ключ/ })).toHaveCount(0);

  await key.fill('anu-draft-connect');
  await expect(save).toBeEnabled();
  await card.screenshot({ path: `${SHOT_DIR}/quantum-card-draft-1366x768.png` });
  await expect(card.getByRole('button', { name: 'Показать API-ключ' })).toBeVisible();
  await card.getByRole('button', { name: 'Показать API-ключ' }).click();
  await expect(key).toHaveAttribute('type', 'text');
  await expect(key).toHaveValue('anu-draft-connect');
  await card.getByRole('button', { name: 'Скрыть API-ключ' }).click();
  await expect(key).toHaveAttribute('type', 'password');

  // Двойной синхронный клик не должен отправить второе сохранение.
  await save.evaluate((element) => {
    (element as HTMLButtonElement).click();
    (element as HTMLButtonElement).click();
  });
  await expect(card.locator('.quantum-status')).toHaveText('Проверяем…');
  await expect(card.locator('.quantum-status .spin')).toBeVisible();
  await expect(card.locator('.quantum-status')).toHaveText('Доступен');

  // UI-01: после подключения поле заменено маской, а не пустым приглашением.
  const mask = card.locator('.quantum-key--masked');
  await expect(mask).toBeVisible();
  await expect(mask.locator('.quantum-key__dots')).toHaveText(MASK);
  await expect(card.getByPlaceholder('Введите API-ключ')).toHaveCount(0);
  await expect(card.getByRole('button', { name: /Показать API-ключ/ })).toHaveCount(0);
  await expect(card.getByRole('button', { name: 'Проверить', exact: true })).toBeVisible();
  await expect(card.getByRole('button', { name: 'Заменить ключ', exact: true })).toBeVisible();
  await expect(card.getByRole('button', { name: 'Использовать общий', exact: true })).toBeVisible();
  await expect(card.locator('.quantum-mode__option').filter({ hasText: 'Свой ключ' }))
    .toHaveAttribute('aria-pressed', 'true');
  await expect(mask).toBeFocused();

  const checks = checkRequests(requests);
  const puts = putRequests(requests);
  expect(checks).toHaveLength(1);
  expect(checks[0]?.body).toContain('anu-draft-connect');
  expect(puts).toHaveLength(1);
  expect(puts[0]?.body).toContain('anu-draft-connect');
  expect(puts[0]?.body).toContain('anu_mode');
  const log = await randomnessLog(request);
  expect(log.filter((entry) => entry.method === 'POST')).toHaveLength(1);
  expect(log.find((entry) => entry.method === 'POST')?.has_key).toBe(true);

  const saved = await stationConfig(page);
  expect(saved.anu.mode).toBe('own');
  expect(saved.anu.own_configured).toBe(true);
  expect(saved.anu.state).toBe('connected');

  // Ключ не попадает ни в текст страницы, ни в ответы admin API, а маска —
  // ни в один запрос.
  const bodyText = await page.locator('body').innerText();
  expect(bodyText).not.toContain('anu-draft-connect');
  expect(bodyText).not.toContain('saved-secret-must-not-render');
  await expect.poll(() => responses.length).toBeGreaterThanOrEqual(4);
  for (const body of responses) {
    const serialised = JSON.stringify(body);
    expect(serialised).not.toContain('anu-draft-connect');
    expect(serialised).not.toContain('saved-secret-must-not-render');
  }
  expect(requests.map((item) => item.body).join('\n')).not.toContain('•');
  // Последний источник не выдумывается после подключения ключа.
  await expect(card.locator('.quantum-foot__source')).toHaveText('Последний источник: LfDR');
});

test('config load failure ends in a terminal error and both retry paths refetch', async ({
  page,
  request,
}) => {
  await setRandomness(request, {
    configured: 1,
    secret: 'anu-global-key',
    state: 'connected',
    station_last_source: 'anu',
    checked_at: '2026-11-30T09:40:00Z',
    quota: 'none',
  });

  let fail = true;
  let calls = 0;
  await page.route(`**${CONFIG}`, async (route) => {
    if (route.request().method() !== 'GET') return route.continue();
    calls += 1;
    if (fail) {
      await route.fulfill({
        status: 500,
        contentType: 'application/json',
        body: JSON.stringify({
          detail: { code: 'station_config_unavailable', message: 'Не удалось получить состояние.' },
        }),
      });
      return;
    }
    await new Promise((resolve) => setTimeout(resolve, 200));
    await route.continue();
  });

  await page.goto('/admin/stations/vanilla-dream/settings');
  await expect(page.getByRole('heading', { name: 'Настройки' })).toBeVisible();
  await expect(page.getByText('Не удалось получить состояние.')).toBeVisible();
  await expect(page.getByRole('button', { name: 'Повторить' })).toBeVisible();
  const firstCalls = calls;
  expect(firstCalls).toBeGreaterThanOrEqual(1);

  fail = false;
  await page.getByRole('button', { name: 'Повторить' }).click();
  await expect(page.getByText('Загружаем настройки…')).toBeVisible();
  const card = page.locator('.settings-panel.quantum-card');
  await expect(card).toBeVisible();
  await expect(card.locator('.quantum-status')).toHaveText('Доступен');
  await expect.poll(() => calls).toBeGreaterThan(firstCalls);

  // Страничная кнопка «Обновить» перезапрашивает конфигурацию станции.
  const beforePageRefresh = calls;
  await page.locator('.page-header').getByRole('button', { name: 'Обновить', exact: true }).click();
  await expect.poll(() => calls).toBeGreaterThan(beforePageRefresh);
  await expect(card.locator('.quantum-status')).toHaveText('Доступен');

  // Кнопка «Обновить» на карточке ANU тоже перезапрашивает статус.
  const beforeCardRefresh = calls;
  await card.getByRole('button', { name: 'Обновить', exact: true }).click();
  await expect.poll(() => calls).toBeGreaterThan(beforeCardRefresh);
  await expect(card.locator('.quantum-status')).toHaveText('Доступен');
});

test('own configured: mask, explicit replace mode, failed replace keeps draft and successful replace', async ({
  page,
  request,
}) => {
  await page.request.get(`${BASE}/api/mock/reset`);
  await configureStationOwn(page, 'anu-saved-key');
  await setRandomness(request, {
    configured: 1,
    secret: 'anu-global-secret',
    state: 'connected',
    station_last_source: 'anu',
    checked_at: '2026-11-30T09:40:00Z',
    quota: 'none',
    delay_ms: 350,
  });
  const requests = captureStationRequests(page);
  const responses = captureStationResponses(page);

  // Ошибки сохранения после успешной проверки нового ключа.
  await page.route(`**${CONFIG}`, async (route) => {
    const req = route.request();
    if (req.method() !== 'PUT') return route.continue();
    const body = req.postData() ?? '';
    if (body.includes('save-fails-key')) {
      return route.fulfill({
        status: 503,
        contentType: 'application/json',
        body: JSON.stringify({
          detail: {
            code: 'anu_unavailable',
            message: 'Не удалось проверить ключ ANU. Повторите проверку позже.',
          },
        }),
      });
    }
    if (body.includes('save-rejects-key')) {
      return route.fulfill({
        status: 422,
        contentType: 'application/json',
        body: JSON.stringify({
          detail: { code: 'anu_key_rejected', message: 'ANU не принял этот ключ.' },
        }),
      });
    }
    return route.continue();
  });

  const card = await openSettings(page);
  await expect(card.locator('.quantum-status')).toHaveText('Доступен');
  await expect(card.locator('.quantum-foot__source')).toHaveText('Последний источник: ANU');

  // UI-01/4.1: вместо пустого поля — маска, рядом компактные действия.
  const mask = card.locator('.quantum-key--masked');
  await expect(mask).toBeVisible();
  await expect(mask.locator('.quantum-key__dots')).toHaveText(MASK);
  await expect(card.locator('input.quantum-key')).toHaveCount(0);
  await expect(card.getByPlaceholder('Введите API-ключ')).toHaveCount(0);
  await expect(card.getByRole('link', { name: /Получить API-ключ/ })).toHaveCount(0);
  const testButton = card.getByRole('button', { name: 'Проверить', exact: true });
  const replaceButton = card.getByRole('button', { name: 'Заменить ключ', exact: true });
  const sharedButton = card.getByRole('button', { name: 'Использовать общий', exact: true });
  await expect(testButton).toBeVisible();
  await expect(replaceButton).toBeVisible();
  await expect(sharedButton).toBeVisible();
  await expect(card.getByRole('button', { name: 'Подключить свой ключ', exact: true })).toHaveCount(0);
  await card.screenshot({ path: `${SHOT_DIR}/quantum-card-configured-1366x768.png` });

  // 4.5: «Проверить» использует сохранённый ключ и не меняет credentials.
  await testButton.click();
  await expect(card.locator('.quantum-status')).toHaveText('Проверяем…');
  await expect(card.locator('.quantum-status .spin')).toBeVisible();
  await expect(card.locator('.quantum-status')).toHaveText('Доступен');
  const logAfterCheck = await randomnessLog(request);
  expect(logAfterCheck.filter((entry) => entry.method === 'POST')).toHaveLength(1);
  expect(logAfterCheck.filter((entry) => entry.method === 'POST')[0]?.has_key).toBe(false);
  expect(putRequests(requests)).toHaveLength(0);
  await expect(mask).toBeVisible();

  await setRandomness(request, { delay_ms: 0 });

  // 4.2: ввод нового ключа появляется только по явному нажатию.
  await replaceButton.click();
  const key = card.getByLabel('API-ключ', { exact: true });
  await expect(key).toBeVisible();
  await expect(key).toHaveValue('');
  await expect(key).toHaveAttribute('placeholder', 'Введите API-ключ');
  await expect(key).toBeFocused();
  await expect(card.getByRole('button', { name: 'Сохранить ключ', exact: true })).toBeDisabled();
  await expect(card.getByRole('button', { name: 'Отмена', exact: true })).toBeVisible();
  await expect(card.getByRole('link', { name: /Получить API-ключ/ })).toBeVisible();
  await card.screenshot({ path: `${SHOT_DIR}/quantum-card-replace-mode-1366x768.png` });

  // 4.2/тест 8: «Отмена» выбрасывает только черновик и не трогает ключ.
  await key.fill('draft-that-must-not-save');
  await card.getByRole('button', { name: 'Отмена', exact: true }).click();
  await expect(mask).toBeVisible();
  await expect(card.getByPlaceholder('Введите API-ключ')).toHaveCount(0);
  expect(putRequests(requests)).toHaveLength(0);
  // Прежний ключ продолжает действовать: сохранённая проверка успешна.
  await testButton.click();
  await expect(card.locator('.quantum-status')).toHaveText('Доступен');

  // 4.2/тест 9: неудачная проверка нового ключа не отключает старый.
  await replaceButton.click();
  const draftKey = card.getByLabel('API-ключ', { exact: true });
  // Поле не пересоздаётся во время операций: ввод и фокус не теряются.
  await draftKey.evaluate((element) => {
    element.dataset.identity = 'quantum-key';
  });
  const audio = page.locator('audio').first();
  const hasAudio = (await audio.count()) > 0;
  if (hasAudio) {
    await audio.evaluate((element) => {
      element.dataset.identity = 'player-audio';
    });
  }
  await draftKey.fill('bad-key');
  await card.getByRole('button', { name: 'Сохранить ключ', exact: true }).click();
  await expect(card.getByRole('alert')).toContainText('ANU отклонил ключ');
  await expect(card.locator('.quantum-status')).toHaveText('Доступен');
  await expect(draftKey).toHaveValue('bad-key');
  await expect(draftKey).toHaveAttribute('data-identity', 'quantum-key');
  if (hasAudio) await expect(audio).toHaveAttribute('data-identity', 'player-audio');
  await expect(card.locator('.quantum-key--masked')).toHaveCount(0);
  await expect(page.locator('.banner--error')).toHaveCount(0);
  expect(putRequests(requests)).toHaveLength(0);
  const afterFailedCheck = await (await request.get(`${BASE}/api/mock/randomness`)).json();
  expect(afterFailedCheck.sources.anu.configured).toBe(true);
  expect(afterFailedCheck.sources.anu.state).toBe('connected');
  await card.screenshot({ path: `${SHOT_DIR}/quantum-card-failed-replace-1366x768.png` });

  // Лимит запросов и сетевая/серверная ошибка проверки оставляют черновик и подключение.
  await draftKey.fill('quota-key');
  await card.getByRole('button', { name: 'Сохранить ключ', exact: true }).click();
  await expect(card.getByRole('alert')).toContainText('Месячная квота ANU исчерпана. Ключ не изменён.');
  await expect(card.locator('.quantum-status')).toHaveText('Доступен');
  await expect(draftKey).toHaveValue('quota-key');

  await draftKey.fill('unavailable-key');
  await card.getByRole('button', { name: 'Сохранить ключ', exact: true }).click();
  await expect(card.getByRole('alert')).toContainText('ANU временно недоступен. Ключ не изменён');
  await expect(card.locator('.quantum-status')).toHaveText('Доступен');
  await expect(draftKey).toHaveValue('unavailable-key');

  await draftKey.fill('error-key');
  await card.getByRole('button', { name: 'Сохранить ключ', exact: true }).click();
  await expect(card.getByRole('alert')).toContainText('ANU временно недоступен. Ключ не изменён');
  await expect(card.locator('.quantum-status')).toHaveText('Доступен');
  await expect(draftKey).toHaveValue('error-key');
  expect(putRequests(requests)).toHaveLength(0);

  // Ошибка самого сохранения после успешной проверки.
  await draftKey.fill('save-fails-key');
  await card.getByRole('button', { name: 'Сохранить ключ', exact: true }).click();
  await expect(card.getByRole('alert')).toContainText('Не удалось проверить ключ ANU');
  await expect(card.locator('.quantum-status')).toHaveText('Доступен');
  await expect(draftKey).toHaveValue('save-fails-key');
  await expect(card.locator('.quantum-key--masked')).toHaveCount(0);

  // 422 от сохранения: ключ не принят, прежнее подключение и черновик целы.
  await draftKey.fill('save-rejects-key');
  await card.getByRole('button', { name: 'Сохранить ключ', exact: true }).click();
  await expect(card.getByRole('alert')).toContainText('ANU не принял этот ключ');
  await expect(card.locator('.quantum-status')).toHaveText('Доступен');
  await expect(draftKey).toHaveValue('save-rejects-key');
  expect((await stationConfig(page)).anu.own_configured).toBe(true);

  // Успешная замена возвращает маску и очищает черновик.
  await draftKey.fill('anu-new-key');
  await card.getByRole('button', { name: 'Сохранить ключ', exact: true }).click();
  await expect(card.locator('.quantum-status')).toHaveText('Доступен');
  await expect(card.locator('.quantum-key--masked')).toBeVisible();
  await expect(card.getByPlaceholder('Введите API-ключ')).toHaveCount(0);
  await expect(card.getByRole('alert')).toHaveCount(0);
  await expect(replaceButton).toBeVisible();
  const savedAfterReplace = await stationConfig(page);
  expect(savedAfterReplace.anu.mode).toBe('own');
  expect(savedAfterReplace.anu.own_configured).toBe(true);
  expect(putRequests(requests).at(-1)?.body).toContain('anu-new-key');

  // 4.6: возврат к общему ключу — только через явное подтверждение.
  await sharedButton.click();
  const dialog = page.getByRole('dialog', { name: 'Использовать общий ключ?' });
  await expect(dialog).toBeVisible();
  await expect(dialog).toContainText('Собственный ключ станции');
  await expect(dialog).toContainText('Квота общего ключа не сбрасывается');
  await card.screenshot({ path: `${SHOT_DIR}/quantum-card-disable-confirm-1366x768.png` });
  await page.keyboard.press('Escape');
  await expect(dialog).toBeHidden();
  await expect(card.locator('.quantum-status')).toHaveText('Доступен');
  await expect(card.locator('.quantum-key--masked')).toBeVisible();
  expect((await stationConfig(page)).anu.mode).toBe('own');

  // Клавиатурой: Cancel -> Tab на Confirm -> Enter.
  await sharedButton.click();
  await expect(dialog).toBeVisible();
  await page.keyboard.press('Tab');
  await page.keyboard.press('Enter');
  await expect(dialog).toBeHidden();
  await expect(card.locator('.quantum-shared')).toContainText('Используется настройка платформы');
  await expect(card.locator('.quantum-status')).toHaveText('Доступен');
  await expect(card.locator('.quantum-foot__source')).toHaveText('Последний источник: ANU');
  await expect(card.locator('.quantum-key--masked')).toHaveCount(0);
  await expect(card.getByRole('button', { name: 'Подключить свой ключ', exact: true })).toBeVisible();
  expect((await stationConfig(page)).anu.mode).toBe('inherit');

  // 4.2/тест 7: маска не могла попасть в тело ни одного запроса.
  expect(requests.map((item) => item.body).join('\n')).not.toContain('•');
  for (const body of responses) {
    const serialised = JSON.stringify(body);
    expect(serialised).not.toContain('anu-new-key');
    expect(serialised).not.toContain('anu-saved-key');
  }
});

test('a pasted mask is never sent as an API key', async ({ page, request }) => {
  await page.request.get(`${BASE}/api/mock/reset`);
  await configureStationOwn(page, 'anu-saved-key');
  const requests = captureStationRequests(page);
  const card = await openSettings(page);

  await card.getByRole('button', { name: 'Заменить ключ', exact: true }).click();
  const key = card.getByLabel('API-ключ', { exact: true });
  await key.fill(MASK);
  await card.getByRole('button', { name: 'Сохранить ключ', exact: true }).click();

  await expect(card.getByRole('alert')).toContainText('Введите настоящий API-ключ');
  await expect(card.locator('.quantum-status')).toHaveText('Доступен');
  await expect(key).toHaveValue(MASK);
  expect(requests.filter((item) => item.method !== 'GET')).toHaveLength(0);
  expect(await randomnessLog(request)).toHaveLength(0);
});

test('a cached check result is shown honestly, not as a fresh ANU request', async ({
  page,
  request,
}) => {
  await page.request.get(`${BASE}/api/mock/reset`);
  await configureStationOwn(page, 'anu-saved-key');
  await setRandomness(request, {
    configured: 1,
    secret: 'anu-global-secret',
    state: 'connected',
    station_last_source: 'anu',
    quota: 'none',
    check_cached: 1,
  });
  const card = await openSettings(page);
  await card.getByRole('button', { name: 'Проверить', exact: true }).click();
  await expect(card.locator('.quantum-status')).toHaveText('Доступен');
  await expect(card.getByText(/кратковременного кэша/)).toBeVisible();

  // Реальный внешний запрос (cached=false) убирает пометку кэша.
  await setRandomness(request, { check_cached: 0 });
  await card.getByRole('button', { name: 'Проверить', exact: true }).click();
  await expect(card.getByText(/кратковременного кэша/)).toHaveCount(0);
  await expect(card.locator('.quantum-status')).toHaveText('Доступен');
});

test('saved-key check failure is honest, preserves the mask and clears on a fresh valid status', async ({
  page,
  request,
}) => {
  await page.request.get(`${BASE}/api/mock/reset`);
  await configureStationOwn(page, 'bad-key');
  const requests = captureStationRequests(page);
  const card = await openSettings(page);
  await expect(card.locator('.quantum-status')).toHaveText('Доступен');
  await expect(card.locator('.quantum-key--masked')).toBeVisible();

  await card.getByRole('button', { name: 'Проверить', exact: true }).click();
  await expect(card.locator('.quantum-status')).toHaveText('Недоступен');
  await expect(card.getByRole('alert')).toContainText('ANU отклонил ключ');
  await expect(card.locator('.quantum-key--masked')).toBeVisible();
  await expect(card.locator('.quantum-key--masked')).toBeVisible();
  await expect(card.getByRole('button', { name: 'Подключить свой ключ', exact: true })).toHaveCount(0);
  expect(putRequests(requests)).toHaveLength(0);
  const log = await randomnessLog(request);
  expect(log.filter((entry) => entry.method === 'DELETE')).toHaveLength(0);
  // Mock зеркалит backend: проверка сохранённого ключа не отравляет и не удаляет источник.
  const stillSaved = await stationConfig(page);
  expect(stillSaved.anu.own_configured).toBe(true);
  await card.screenshot({ path: `${SHOT_DIR}/quantum-card-saved-check-failure-1366x768.png` });

  // Свежий валидный статус после замены ключа снимает локальный вердикт и ошибку.
  await configureStationOwn(page, 'anu-valid-key');
  await card.getByRole('button', { name: 'Обновить', exact: true }).click();
  await expect(card.locator('.quantum-status')).toHaveText('Доступен');
  await expect(card.getByRole('alert')).toHaveCount(0);
});

test('status labels and the last completed source match the server facts', async ({
  page,
  request,
}) => {
  const cases: Array<{
    params: Record<string, string | number | undefined>;
    label: string;
    source: string;
    configured: boolean;
  }> = [
    {
      params: { configured: 1, state: 'unknown', station_last_source: 'null' },
      label: 'Не проверено',
      source: '—',
      configured: true,
    },
    {
      params: { configured: 1, state: 'auth_error', station_last_source: 'local' },
      label: 'Недоступен',
      source: 'SystemRandom',
      configured: true,
    },
    {
      params: { configured: 1, state: 'rate_limited', station_last_source: 'lfdr' },
      label: 'Временное ограничение запроса',
      source: 'LfDR',
      configured: true,
    },
    {
      params: { configured: 1, state: 'connected', station_last_source: 'anu' },
      label: 'Доступен',
      source: 'ANU',
      configured: true,
    },
    {
      params: { configured: 0, state: 'not_configured', station_last_source: 'null' },
      label: 'Недоступен',
      source: '—',
      configured: false,
    },
  ];

  for (const item of cases) {
    await request.get(`${BASE}/api/mock/reset`);
    await setRandomness(request, {
      ...item.params,
      checked_at: '2026-11-30T09:40:00Z',
      quota: 'none',
    });
    const card = await openSettings(page);
    await expect(card.locator('.quantum-status')).toHaveText(item.label);
    await expect(card.locator('.quantum-foot__source')).toHaveText(
      `Последний источник: ${item.source}`,
    );
    await expect(card.locator('.quantum-shared')).toContainText('Используется настройка платформы');
    if (item.configured) {
      await expect(card.locator('.quantum-key--masked')).toHaveCount(0);
      await expect(card.getByRole('button', { name: 'Подключить свой ключ', exact: true })).toBeVisible();
    } else {
      await expect(card.locator('.quantum-key--masked')).toHaveCount(0);
      await expect(card.getByRole('button', { name: 'Подключить свой ключ', exact: true })).toBeVisible();
    }
  }

  // Собственный ключ: ошибка статуса не откатывает карточку к первичному подключению.
  await request.get(`${BASE}/api/mock/reset`);
  await configureStationOwn(page, 'bad-key');
  await setRandomness(request, {
    configured: 1,
    secret: 'global-secret',
    state: 'connected',
    station_last_source: 'anu',
    quota: 'none',
  });
  const card = await openSettings(page);
  await card.getByRole('button', { name: 'Проверить', exact: true }).click();
  await expect(card.locator('.quantum-status')).toHaveText('Недоступен');
  await expect(card.locator('.quantum-key--masked')).toBeVisible();
  await expect(card.getByRole('button', { name: 'Заменить ключ', exact: true })).toBeVisible();
  await expect(card.getByRole('button', { name: 'Подключить свой ключ', exact: true })).toHaveCount(0);
});

test('saving station settings neither sends nor resets the ANU draft', async ({ page, request }) => {
  await page.request.get(`${BASE}/api/mock/reset`);
  await configureStationOwn(page, 'anu-saved-key');
  await setRandomness(request, {
    configured: 1,
    secret: 'anu-global-secret',
    state: 'connected',
    station_last_source: 'anu',
    checked_at: '2026-11-30T09:40:00Z',
    quota: 'none',
  });

  const settingsRequests: string[] = [];
  const settingsResponses: unknown[] = [];
  page.on('request', (req) => {
    if (req.method() === 'PUT' && new URL(req.url()).pathname === CONFIG) {
      settingsRequests.push(req.postData() ?? '');
    }
  });
  page.on('response', async (response) => {
    if (
      response.request().method() === 'PUT' &&
      new URL(response.url()).pathname === CONFIG
    ) {
      try {
        settingsResponses.push(await response.json());
      } catch {
        /* not JSON */
      }
    }
  });

  const before = (await (
    await page.request.get(`${BASE}${STATION}/station/state`)
  ).json()) as { desired: string; status: string; mode: string };

  const card = await openSettings(page);
  await expect(card.locator('.quantum-status')).toHaveText('Доступен');
  await card.getByRole('button', { name: 'Заменить ключ', exact: true }).click();
  const key = card.getByLabel('API-ключ', { exact: true });
  await key.fill('anu-draft-kept-across-settings-save');

  await page.getByLabel('Название станции').fill('Vanilla Dream Radio Test');
  await page.getByRole('button', { name: 'Сохранить', exact: true }).click();
  await expect(page.getByText('Изменения сохранены').first()).toBeVisible();

  await expect(key).toHaveValue('anu-draft-kept-across-settings-save');
  await expect(card.locator('.quantum-status')).toHaveText('Доступен');
  await expect(card.getByRole('link', { name: /Получить API-ключ/ })).toBeVisible();
  expect(await randomnessLog(request)).toHaveLength(0);

  expect(settingsRequests).toHaveLength(1);
  expect(settingsRequests[0]).not.toContain('api_key');
  expect(settingsRequests[0]).not.toContain('anu_key');
  expect(settingsRequests[0]).not.toContain('anu-draft-kept-across-settings-save');
  await expect.poll(() => settingsResponses.length).toBe(1);
  for (const body of settingsResponses) {
    expect(JSON.stringify(body)).not.toContain('anu-draft-kept-across-settings-save');
    expect(JSON.stringify(body)).not.toContain('anu-saved-key');
  }

  const savedSettings = await stationConfig(page);
  expect(savedSettings.name).toBe('Vanilla Dream Radio Test');
  const after = (await (
    await page.request.get(`${BASE}${STATION}/station/state`)
  ).json()) as { desired: string; status: string; mode: string };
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
    station_last_source: 'lfdr',
    quota: 'none',
  });
  const requests = captureStationRequests(page);
  const card = await openSettings(page);

  const openKey = card.getByRole('button', { name: 'Подключить свой ключ', exact: true });
  await openKey.focus();
  await page.keyboard.press('Enter');
  const key = card.getByLabel('API-ключ', { exact: true });
  await expect(key).toBeFocused();
  await page.keyboard.type('anu-keyboard-connect');
  await expect(key).toHaveValue('anu-keyboard-connect');
  await page.keyboard.press('Escape');
  await expect(card.locator('.quantum-shared')).toBeVisible();
  await expect(card.getByLabel('API-ключ', { exact: true })).toHaveCount(0);
  await expect(card.getByRole('button', { name: /Показать API-ключ/ })).toHaveCount(0);

  await openKey.click();
  const keyAgain = card.getByLabel('API-ключ', { exact: true });
  await keyAgain.focus();
  await page.keyboard.type('anu-keyboard-connect');
  const revealKey = card.getByRole('button', { name: 'Показать API-ключ', exact: true });
  await expect(revealKey).toBeVisible();
  await page.keyboard.press('Tab');
  await expect(revealKey).toBeFocused();
  await keyAgain.focus();
  await page.keyboard.press('Enter');
  await expect(card.locator('.quantum-status')).toHaveText('Доступен');
  await expect(card.locator('.quantum-key--masked')).toBeVisible();

  // Замена открывается клавиатурой с кнопки «Заменить ключ», не иначе.
  await card.getByRole('button', { name: 'Заменить ключ', exact: true }).focus();
  await page.keyboard.press('Enter');
  const replaceKey = card.getByLabel('API-ключ', { exact: true });
  await expect(replaceKey).toBeFocused();
  await page.keyboard.type('anu-keyboard-replace');
  await page.keyboard.press('Enter');
  await expect(card.locator('.quantum-status')).toHaveText('Доступен');
  await expect(card.locator('.quantum-key--masked')).toBeVisible();
  await expect(card.locator('.quantum-key--masked')).toBeFocused();
  expect(putRequests(requests)).toHaveLength(2);
});

test('background status refresh keeps the draft, focus and the open confirmation', async ({
  page,
  request,
}) => {
  await page.request.get(`${BASE}/api/mock/reset`);
  await configureStationOwn(page, 'anu-saved-key');
  await setRandomness(request, {
    configured: 1,
    secret: 'anu-global-secret',
    state: 'connected',
    station_last_source: 'anu',
    quota: 'none',
  });
  const consoleErrors: string[] = [];
  page.on('console', (message) => {
    if (message.type() === 'error') consoleErrors.push(message.text());
  });

  const card = await openSettings(page);
  await card.getByRole('button', { name: 'Заменить ключ', exact: true }).click();
  const key = card.getByLabel('API-ключ', { exact: true });
  await key.fill('bad-key');
  await card.getByRole('button', { name: 'Показать API-ключ' }).click();
  await expect(key).toHaveAttribute('type', 'text');
  await card.getByRole('button', { name: 'Сохранить ключ', exact: true }).click();
  await expect(card.getByRole('alert')).toContainText('ANU отклонил ключ');
  await expect(key).toHaveValue('bad-key');

  await key.click();
  await key.evaluate((element) => {
    (element as HTMLInputElement).setSelectionRange(1, 4);
  });
  const selectionBefore = await key.evaluate((element) => {
    const input = element as HTMLInputElement;
    return [input.selectionStart, input.selectionEnd];
  });

  // Пока пользователь редактирует черновик, серверный статус ключа меняется
  // (другой администратор/проверка) — фоновый GET принесёт новый anu.state,
  // но не должен сбросить editing, reveal, черновик и локальную ошибку.
  const currentConfig = (await (
    await page.request.get(`${BASE}${CONFIG}`, { headers: COOKIE })
  ).json()) as { revision: number };
  const externalUpdate = await page.request.put(`${BASE}${CONFIG}`, {
    headers: COOKIE,
    data: { anu_mode: 'own', anu_key: 'bad-key', revision: currentConfig.revision },
  });
  expect(externalUpdate.ok()).toBe(true);
  const externalCheck = await page.request.post(`${BASE}${STATION}/anu/check`, {
    headers: COOKIE,
    data: { api_key: '' },
  });
  expect(externalCheck.ok()).toBe(true);

  // Ровно один фоновый опрос конфигурации станции.
  await page.waitForResponse(
    (response) =>
      new URL(response.url()).pathname === CONFIG &&
      response.request().method() === 'GET',
    { timeout: 25_000 },
  );

  await expect(key).toBeFocused();
  await expect(key).toHaveValue('bad-key');
  await expect(key).toHaveAttribute('type', 'text');
  await expect(card.getByRole('alert')).toContainText('ANU отклонил ключ');
  await expect(card.locator('.quantum-status')).toHaveText('Недоступен');
  await expect(card.locator('.quantum-key--masked')).toHaveCount(0);
  const selectionAfter = await key.evaluate((element) => {
    const input = element as HTMLInputElement;
    return [input.selectionStart, input.selectionEnd];
  });
  expect(selectionAfter).toEqual(selectionBefore);

  // Черновик не ушёл на сервер фоновыми обновлениями.
  const log = await randomnessLog(request);
  expect(log.filter((entry) => entry.method === 'PUT')).toHaveLength(0);
  expect(log.filter((entry) => entry.method === 'DELETE')).toHaveLength(0);

  // Открытый диалог подтверждения фоновое обновление не закрывает.
  await card.getByRole('button', { name: 'Отмена', exact: true }).click();
  await expect(card.locator('.quantum-key--masked')).toBeVisible();
  await card.getByRole('button', { name: 'Использовать общий', exact: true }).click();
  const dialog = page.getByRole('dialog', { name: 'Использовать общий ключ?' });
  await expect(dialog).toBeVisible();
  await page.waitForResponse(
    (response) =>
      new URL(response.url()).pathname === CONFIG &&
      response.request().method() === 'GET',
    { timeout: 25_000 },
  );
  await expect(dialog).toBeVisible();
  await expect(card.locator('.quantum-status')).toHaveText('Недоступен');
  await expect(card.locator('.quantum-key--masked')).toBeVisible();
  expect((await stationConfig(page)).anu.mode).toBe('own');
  expect(consoleErrors).toEqual([]);
});

test('the last-source line reflects a completed shuffle, not a key check, and refreshes by itself', async ({
  page,
  request,
}) => {
  await page.request.get(`${BASE}/api/mock/reset`);
  await configureStationOwn(page, 'anu-saved-key');
  await setRandomness(request, {
    configured: 1,
    secret: 'anu-global-secret',
    state: 'connected',
    last_source: 'local',
    station_last_source: 'lfdr',
    station_last_at: '2026-11-30T09:45:00Z',
    checked_at: '2026-11-30T09:40:00Z',
    quota: 'none',
  });
  const card = await openSettings(page);
  await expect(card.locator('.quantum-foot__source')).toHaveText('Последний источник: LfDR');

  // Проверка ключа — не перемешивание и не меняет последний источник.
  await card.getByRole('button', { name: 'Проверить', exact: true }).click();
  await expect(card.locator('.quantum-status')).toHaveText('Доступен');
  await expect(card.locator('.quantum-foot__source')).toHaveText('Последний источник: LfDR');

  // Следующее завершённое перемешивание обслужил ANU — карточка обновится сама.
  await setRandomness(request, { station_last_source: 'anu', station_last_at: '2026-11-30T09:50:00Z' });
  await expect
    .poll(async () => card.locator('.quantum-foot__source').textContent(), { timeout: 25_000 })
    .toBe('Последний источник: ANU');
});

test('station last source is per-station shuffle, independent of gateway/logo source', async ({
  page,
  request,
}) => {
  await page.request.get(`${BASE}/api/mock/reset`);
  await configureStationOwn(page, 'anu-saved-key');
  await setRandomness(request, {
    configured: 1,
    secret: 'anu-global-secret',
    state: 'connected',
    last_source: 'local',
    station_last_source: 'anu',
    quota: 'none',
  });
  const card = await openSettings(page);
  await expect(card.locator('.quantum-foot__source')).toHaveText('Последний источник: ANU');

  // Глобальный gateway-источник (например, после генерации логотипа) не
  // подменяет per-station последний shuffle этой станции.
  await setRandomness(request, { last_source: 'lfdr' });
  await card.getByRole('button', { name: 'Обновить', exact: true }).click();
  await expect(card.locator('.quantum-foot__source')).toHaveText('Последний источник: ANU');

  // Обновление per-station shuffle источника отражается в карточке.
  await setRandomness(request, { station_last_source: 'lfdr' });
  await card.getByRole('button', { name: 'Обновить', exact: true }).click();
  await expect(card.locator('.quantum-foot__source')).toHaveText('Последний источник: LfDR');

  // Если per-station источника ещё нет, нельзя подставлять общий ANU.
  await setRandomness(request, { last_source: 'anu', station_last_source: 'null' });
  await card.getByRole('button', { name: 'Обновить', exact: true }).click();
  await expect(card.locator('.quantum-foot__source')).toHaveText('Последний источник: —');
});

test('platform ANU keeps draft, reveal and local error when status refreshes', async ({
  page,
  request,
}) => {
  await page.request.get(`${BASE}/api/mock/reset`);
  await setRandomness(request, {
    configured: 0,
    state: 'not_configured',
    quota: 'none',
  });
  await page.goto('/admin/platform');
  const card = page.locator('.settings-panel.quantum-card').filter({
    has: page.getByRole('heading', { name: 'Квантовое перемешивание' }),
  });
  await expect(card).toBeVisible();
  const key = card.getByLabel('API-ключ', { exact: true });
  await key.fill('bad-key');
  await card.getByRole('button', { name: 'Показать API-ключ' }).click();
  await expect(key).toHaveAttribute('type', 'text');
  await card.getByRole('button', { name: 'Сохранить ключ', exact: true }).click();
  await expect(card.getByRole('alert')).toContainText('ANU отклонил ключ');
  await expect(card.locator('.quantum-status')).toHaveText('Недоступен');

  // Обновление страницы платформы перезапрашивает статус ANU; черновик,
  // reveal и локальная ошибка обязаны сохраниться.
  await page.locator('.page-header').getByRole('button', { name: 'Обновить', exact: true }).click();
  await expect(key).toHaveValue('bad-key');
  await expect(key).toHaveAttribute('type', 'text');
  await expect(card.getByRole('alert')).toContainText('ANU отклонил ключ');
  await expect(card.locator('.quantum-status')).toHaveText('Недоступен');

  // Явное обновление самой карточки во время редактирования тоже не сбрасывает черновик.
  await card.getByRole('button', { name: 'Обновить', exact: true }).click();
  await expect(key).toHaveValue('bad-key');
  await expect(key).toHaveAttribute('type', 'text');
  await expect(card.getByRole('alert')).toContainText('ANU отклонил ключ');
});

test('a stale status response cannot overwrite a completed switch to shared key', async ({
  page,
  request,
}) => {
  await page.request.get(`${BASE}/api/mock/reset`);
  await configureStationOwn(page, 'anu-saved-key');
  await setRandomness(request, {
    configured: 1,
    secret: 'anu-global-secret',
    state: 'connected',
    station_last_source: 'anu',
    checked_at: '2026-11-30T09:40:00Z',
    quota: 'none',
  });
  const card = await openSettings(page);
  await expect(card.locator('.quantum-key--masked')).toBeVisible();

  let hold = false;
  let heldStarted!: () => void;
  const held = new Promise<void>((resolve) => { heldStarted = resolve; });
  await page.route(`**${CONFIG}`, async (route) => {
    if (!hold || route.request().method() !== 'GET') return route.continue();
    // Снимок «свой ключ», который вернётся уже после сохранения общего ключа.
    const response = await route.fetch();
    heldStarted();
    await new Promise((resolve) => setTimeout(resolve, 2000));
    await route.fulfill({ response });
  });

  hold = true;
  await card.getByRole('button', { name: 'Обновить', exact: true }).click();
  await held;
  await expect(card.locator('.quantum-status')).toHaveText('Доступен');

  await card.getByRole('button', { name: 'Использовать общий', exact: true }).click();
  const dialog = page.getByRole('dialog', { name: 'Использовать общий ключ?' });
  await expect(dialog).toBeVisible();
  await dialog.getByRole('button', { name: 'Использовать общий', exact: true }).click();
  await expect(dialog).toBeHidden();
  await expect(card.locator('.quantum-shared')).toContainText('Используется настройка платформы');
  await expect(card.locator('.quantum-status')).toHaveText('Доступен');
  await expect(card.locator('.quantum-key--masked')).toHaveCount(0);

  // Запоздавший ответ со старым «свой ключ» не воскрешает переопределение.
  await page.waitForTimeout(2500);
  await expect(card.locator('.quantum-shared')).toBeVisible();
  await expect(card.locator('.quantum-status')).toHaveText('Доступен');
  await expect(card.locator('.quantum-key--masked')).toHaveCount(0);
  await expect(card.getByRole('button', { name: 'Подключить свой ключ', exact: true })).toBeVisible();
  expect((await stationConfig(page)).anu.mode).toBe('inherit');
});

test('settings card fits desktop and mobile without horizontal overflow and no console errors', async ({
  page,
  request,
}) => {
  await page.request.get(`${BASE}/api/mock/reset`);
  await configureStationOwn(page, 'anu-saved-key');
  await setRandomness(request, {
    configured: 1,
    secret: 'anu-global-secret',
    state: 'connected',
    station_last_source: 'anu',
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
    await page.goto('/admin/stations/vanilla-dream/settings');
    const card = page.locator('.settings-panel.quantum-card');
    await expect(card).toBeVisible();
    await expect(card.locator('.quantum-status')).toHaveText('Доступен');
    await expect(card.locator('.quantum-key--masked')).toBeVisible();

    const metrics = await page.evaluate(() => ({
      scrollWidth: document.documentElement.scrollWidth,
      innerWidth: window.innerWidth,
    }));
    expect(metrics.scrollWidth).toBeLessThanOrEqual(metrics.innerWidth + 1);

    const cardBox = await card.boundingBox();
    const fieldBox = await card.locator('.quantum-key').boundingBox();
    const actionsBox = await card.locator('.quantum-actions').first().boundingBox();
    expect(cardBox).not.toBeNull();
    expect(fieldBox).not.toBeNull();
    expect(actionsBox).not.toBeNull();
    if (cardBox && fieldBox && actionsBox) {
      expect(fieldBox.x).toBeGreaterThanOrEqual(cardBox.x);
      expect(fieldBox.x + fieldBox.width).toBeLessThanOrEqual(cardBox.x + cardBox.width + 1);
      expect(actionsBox.x).toBeGreaterThanOrEqual(cardBox.x);
      expect(actionsBox.x + actionsBox.width).toBeLessThanOrEqual(cardBox.x + cardBox.width + 1);
      if (viewport.width === 390) {
        expect(fieldBox.width).toBeGreaterThan(cardBox.width * 0.6);
      }
    }

    await page.screenshot({
      path: `${SHOT_DIR}/settings-quantum-${viewport.name}.png`,
      fullPage: true,
    });
    await card.screenshot({ path: `${SHOT_DIR}/quantum-card-${viewport.name}.png` });

    if (viewport.width === 390) {
      await card.getByRole('button', { name: 'Заменить ключ', exact: true }).click();
      const key = card.getByLabel('API-ключ', { exact: true });
      await key.fill('draft-key-mobile');
      await expect(
        card.getByRole('button', { name: 'Сохранить ключ', exact: true }),
      ).toBeVisible();
      const draftMetrics = await page.evaluate(() => ({
        scrollWidth: document.documentElement.scrollWidth,
        innerWidth: window.innerWidth,
      }));
      expect(draftMetrics.scrollWidth).toBeLessThanOrEqual(draftMetrics.innerWidth + 1);
      await card.screenshot({ path: `${SHOT_DIR}/quantum-card-mobile-390x844-draft.png` });
      await card.getByRole('button', { name: 'Отмена', exact: true }).click();
    }
  }

  // Худший по длине статус на мобильной ширине переносится, а не создаёт скролл.
  await page.setViewportSize({ width: 390, height: 844 });
  await request.get(`${BASE}/api/mock/reset`);
  await setRandomness(request, {
    configured: 1,
    state: 'error',
    station_last_source: 'local',
    quota: 'none',
  });
  await page.goto('/admin/stations/vanilla-dream/settings');
  const narrowCard = page.locator('.settings-panel.quantum-card');
  await expect(narrowCard.locator('.quantum-status')).toHaveText('Временно недоступен');
  await expect(narrowCard.locator('.quantum-shared')).toContainText('Используется настройка платформы');
  const narrowMetrics = await page.evaluate(() => ({
    scrollWidth: document.documentElement.scrollWidth,
    innerWidth: window.innerWidth,
  }));
  expect(narrowMetrics.scrollWidth).toBeLessThanOrEqual(narrowMetrics.innerWidth + 1);
  await narrowCard.screenshot({ path: `${SHOT_DIR}/quantum-card-mobile-390x844-unavailable.png` });

  expect(consoleErrors).toEqual([]);
});

test('not-configured state screenshots at three viewports', async ({ page, request }) => {
  await setRandomness(request, {
    configured: 0,
    state: 'not_configured',
    station_last_source: 'null',
    quota: 'none',
  });
  for (const viewport of [
    { width: 1920, height: 1080, name: '1920x1080' },
    { width: 1366, height: 768, name: '1366x768' },
    { width: 390, height: 844, name: '390x844' },
  ]) {
    await page.setViewportSize({ width: viewport.width, height: viewport.height });
    await page.goto('/admin/stations/vanilla-dream/settings');
    const card = page.locator('.settings-panel.quantum-card');
    await expect(card.locator('.quantum-status')).toHaveText('Недоступен');
    await expect(card.locator('.quantum-key--masked')).toHaveCount(0);
    await expect(card.locator('.quantum-shared')).toBeVisible();
    await card.screenshot({ path: `${SHOT_DIR}/state-not-configured-${viewport.name}.png` });
  }
});

test('visual states: loading, connected, replace mode and check error on desktop and mobile', async ({
  page,
  request,
}) => {
  await page.request.get(`${BASE}/api/mock/reset`);
  await configureStationOwn(page, 'anu-saved-key');
  await setRandomness(request, {
    configured: 1,
    secret: 'anu-global-secret',
    state: 'connected',
    station_last_source: 'anu',
    checked_at: '2026-11-30T09:40:00Z',
    quota: 'none',
  });
  const consoleErrors: string[] = [];
  page.on('console', (message) => {
    if (message.type() === 'error') consoleErrors.push(message.text());
  });

  // Первый запрос конфигурации каждой навигации задерживаем, чтобы снять loading.
  let delayNext = true;
  await page.route(`**${CONFIG}`, async (route) => {
    if (route.request().method() !== 'GET') return route.continue();
    if (delayNext) {
      delayNext = false;
      await new Promise((resolve) => setTimeout(resolve, 900));
    }
    await route.continue();
  });

  for (const viewport of [
    { width: 1920, height: 1080, name: '1920x1080' },
    { width: 1366, height: 768, name: '1366x768' },
    { width: 390, height: 844, name: '390x844' },
  ]) {
    delayNext = true;
    await page.setViewportSize({ width: viewport.width, height: viewport.height });
    await page.goto('/admin/stations/vanilla-dream/settings');
    await expect(page.getByText('Загружаем настройки…')).toBeVisible();
    const card = page.locator('.settings-panel.quantum-card');
    await expect(card.locator('.quantum-status')).toHaveText('Доступен');
    await card.screenshot({ path: `${SHOT_DIR}/state-connected-${viewport.name}.png` });

    await card.getByRole('button', { name: 'Заменить ключ', exact: true }).click();
    const key = card.getByLabel('API-ключ', { exact: true });
    await expect(key).toBeFocused();
    await card.screenshot({ path: `${SHOT_DIR}/state-replace-${viewport.name}.png` });

    await key.fill('bad-key');
    await card.getByRole('button', { name: 'Сохранить ключ', exact: true }).click();
    await expect(card.getByRole('alert')).toContainText('ANU отклонил ключ');
    await expect(card.locator('.quantum-status')).toHaveText('Доступен');
    await card.screenshot({ path: `${SHOT_DIR}/state-check-error-${viewport.name}.png` });

    await card.getByRole('button', { name: 'Отмена', exact: true }).click();
    await expect(card.locator('.quantum-key--masked')).toBeVisible();
  }

  expect(consoleErrors).toEqual([]);
});

test('no QRNG labels or badges appear in the player, queue, media, playlists or public page', async ({
  page,
}) => {
  const forbidden = /ANU|LfDR|Квантов/i;
  await page.goto('/');
  await expect(page.locator('body')).toBeVisible();
  await expect(page.locator('body')).not.toContainText(forbidden);

  await page.goto('/admin/stations/vanilla-dream');
  await expect(page.locator('.player-bar')).toBeVisible();
  await expect(page.locator('.player-bar')).not.toContainText(forbidden);
  await expect(page.locator('.queue-panel')).not.toContainText(forbidden);

  await page.goto('/admin/stations/vanilla-dream/library');
  await expect(page.locator('.page')).not.toContainText(forbidden);

  await page.goto('/admin/stations/vanilla-dream/playlists');
  await expect(page.locator('.page')).not.toContainText(forbidden);

  await page.goto('/admin/stations/vanilla-dream/playlists/p1');
  await expect(page.locator('.page')).not.toContainText(forbidden);
});
