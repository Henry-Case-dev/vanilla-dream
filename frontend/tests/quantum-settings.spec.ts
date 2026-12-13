import { test, expect } from '@playwright/test';
import type { APIRequestContext, Page } from '@playwright/test';
import { mkdirSync } from 'node:fs';

const BASE = 'http://127.0.0.1:4199';
const SHOT_DIR = 'C:/Users/main/AppData/Local/Temp/opencode/vd06-frontend';
/** Та же маска, что показывает карточка (значение представления, не ключ). */
const MASK = '••••••••••••••••••••••••';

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

/** Тела всех обращений к admin API ключа ANU: маска не должна там появляться. */
function captureAnuRequests(page: Page): string[] {
  const bodies: string[] = [];
  page.on('request', (req) => {
    const path = new URL(req.url()).pathname;
    if (path.startsWith('/api/admin/settings/anu') || path === '/api/admin/settings/qrng') {
      bodies.push(req.postData() ?? '');
    }
  });
  return bodies;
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
  const bodies = captureAnuRequests(page);

  const card = await openSettings(page);

  const headings = (await page.locator('.settings-grid h2').allTextContents()).map((text) =>
    text.trim(),
  );
  expect(headings).toEqual([
    'Вещание',
    'Расписание',
    'Домены и доступность',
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
  // Без сохранённого ключа маски нет.
  await expect(card.locator('.quantum-key--masked')).toHaveCount(0);
  const connect = card.getByRole('button', { name: 'Подключить', exact: true });
  await expect(connect).toBeDisabled();
  await expect(card.getByRole('button', { name: /Показать API-ключ/ })).toHaveCount(0);

  await expect(card.getByRole('button', { name: 'Проверить', exact: true })).toHaveCount(0);
  await expect(card.getByRole('button', { name: 'Заменить ключ', exact: true })).toHaveCount(0);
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

  // UI-01: после подключения поле заменено маской, а не пустым приглашением.
  const mask = card.locator('.quantum-key--masked');
  await expect(mask).toBeVisible();
  await expect(mask.locator('.quantum-key__dots')).toHaveText(MASK);
  await expect(card.getByPlaceholder('Введите новый ключ')).toHaveCount(0);
  await expect(card.getByRole('button', { name: /Показать API-ключ/ })).toHaveCount(0);
  await expect(card.getByRole('button', { name: 'Заменить ключ', exact: true })).toBeVisible();
  // Кнопка «Подключить» исчезла — фокус остаётся на стабильном элементе карточки.
  await expect(mask).toBeFocused();

  const log = await randomnessLog(request);
  expect(log.filter((entry) => entry.method === 'POST')).toHaveLength(1);
  expect(log.find((entry) => entry.method === 'POST')?.has_key).toBe(true);
  expect(log.filter((entry) => entry.method === 'PUT')).toHaveLength(1);
  expect(log.find((entry) => entry.method === 'PUT')?.has_key).toBe(true);

  // Ключ не попадает ни в текст страницы, ни в ответы admin API, а маска —
  // ни в один запрос.
  const bodyText = await page.locator('body').innerText();
  expect(bodyText).not.toContain('anu-draft-connect');
  expect(bodyText).not.toContain('saved-secret-must-not-render');
  for (const body of responses) {
    const serialised = JSON.stringify(body);
    expect(serialised).not.toContain('anu-draft-connect');
    expect(serialised).not.toContain('saved-secret-must-not-render');
  }
  expect(bodies.join('\n')).not.toContain('•');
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
  await expect.poll(() => calls).toBeGreaterThan(firstCalls);

  // Страничная кнопка «Обновить» тоже перезапрашивает карточку.
  const beforePageRefresh = calls;
  await page.getByRole('button', { name: 'Обновить', exact: true }).click();
  await expect.poll(() => calls).toBeGreaterThan(beforePageRefresh);
  await expect(card.locator('.quantum-status')).toHaveText('Не подключён');
});

test('configured: mask, explicit replace mode, failed replace keeps draft and successful replace', async ({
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
  const bodies = captureAnuRequests(page);

  const card = await openSettings(page);
  await expect(card.locator('.quantum-status')).toHaveText('Подключён');
  await expect(card.locator('.quantum-foot__source')).toHaveText('Последний источник: ANU');

  // UI-01/4.1: вместо пустого поля — маска, рядом компактные действия.
  const mask = card.locator('.quantum-key--masked');
  await expect(mask).toBeVisible();
  await expect(mask.locator('.quantum-key__dots')).toHaveText(MASK);
  await expect(card.locator('input.quantum-key')).toHaveCount(0);
  await expect(card.getByPlaceholder('Введите новый ключ')).toHaveCount(0);
  await expect(card.getByRole('link', { name: /Получить API-ключ/ })).toHaveCount(0);
  const testButton = card.getByRole('button', { name: 'Проверить', exact: true });
  const replaceButton = card.getByRole('button', { name: 'Заменить ключ', exact: true });
  const disableButton = card.getByRole('button', { name: 'Отключить', exact: true });
  await expect(testButton).toBeVisible();
  await expect(replaceButton).toBeVisible();
  await expect(disableButton).toBeVisible();
  await expect(card.getByRole('button', { name: 'Подключить', exact: true })).toHaveCount(0);
  await card.screenshot({ path: `${SHOT_DIR}/quantum-card-configured-1366x768.png` });

  // 4.5: «Проверить» использует сохранённый ключ и не меняет credentials.
  await expect(replaceButton).toHaveClass(/btn--secondary/);
  await testButton.click();
  await expect(card.locator('.quantum-status')).toHaveText('Проверяем…');
  await expect(card.locator('.quantum-actions .btn .spin').first()).toBeVisible();
  await expect(card.locator('.quantum-status')).toHaveText('Подключён');
  let log = await randomnessLog(request);
  expect(log.filter((entry) => entry.method === 'POST')).toHaveLength(1);
  expect(log.filter((entry) => entry.method === 'POST')[0]?.has_key).toBe(false);
  expect(log.filter((entry) => entry.method === 'PUT' || entry.method === 'DELETE')).toHaveLength(
    0,
  );
  await expect(mask).toBeVisible();

  await setRandomness(request, { delay_ms: 0 });

  // 4.2: ввод нового ключа появляется только по явному нажатию.
  await replaceButton.click();
  const key = card.getByLabel('API-ключ', { exact: true });
  await expect(key).toBeVisible();
  await expect(key).toHaveValue('');
  await expect(key).toHaveAttribute('placeholder', 'Введите новый ключ');
  await expect(key).toBeFocused();
  await expect(card.getByRole('button', { name: 'Сохранить ключ', exact: true })).toBeDisabled();
  await expect(card.getByRole('button', { name: 'Отмена', exact: true })).toBeVisible();
  await expect(card.getByRole('link', { name: /Получить API-ключ/ })).toBeVisible();
  await card.screenshot({ path: `${SHOT_DIR}/quantum-card-replace-mode-1366x768.png` });

  // 4.2/тест 8: «Отмена» выбрасывает только черновик и не трогает ключ.
  await key.fill('draft-that-must-not-save');
  await card.getByRole('button', { name: 'Отмена', exact: true }).click();
  await expect(mask).toBeVisible();
  await expect(card.getByPlaceholder('Введите новый ключ')).toHaveCount(0);
  log = await randomnessLog(request);
  expect(log.filter((entry) => entry.method === 'PUT' || entry.method === 'DELETE')).toHaveLength(
    0,
  );
  // Прежний ключ продолжает действовать: сохранённая проверка успешна.
  await testButton.click();
  await expect(card.locator('.quantum-status')).toHaveText('Подключён');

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
  await expect(card.locator('.quantum-status')).toHaveText('Подключён');
  await expect(draftKey).toHaveValue('bad-key');
  await expect(draftKey).toHaveAttribute('data-identity', 'quantum-key');
  if (hasAudio) await expect(audio).toHaveAttribute('data-identity', 'player-audio');
  await expect(card.locator('.quantum-key--masked')).toHaveCount(0);
  await expect(page.locator('.banner--error')).toHaveCount(0);
  log = await randomnessLog(request);
  expect(log.filter((entry) => entry.method === 'DELETE')).toHaveLength(0);
  const afterFailedCheck = await (await request.get(`${BASE}/api/mock/randomness`)).json();
  expect(afterFailedCheck.sources.anu.configured).toBe(true);
  expect(afterFailedCheck.sources.anu.state).toBe('connected');
  await card.screenshot({ path: `${SHOT_DIR}/quantum-card-failed-replace-1366x768.png` });

  // Сетевая/серверная ошибка проверки так же оставляет черновик и подключение.
  await draftKey.fill('error-key');
  await card.getByRole('button', { name: 'Сохранить ключ', exact: true }).click();
  await expect(card.getByRole('alert')).toContainText('ANU временно недоступен');
  await expect(card.locator('.quantum-status')).toHaveText('Подключён');
  await expect(draftKey).toHaveValue('error-key');

  // Ошибка самого сохранения после успешной проверки.
  await draftKey.fill('save-fails-key');
  await card.getByRole('button', { name: 'Сохранить ключ', exact: true }).click();
  await expect(card.getByRole('alert')).toContainText('Не удалось проверить ключ ANU');
  await expect(card.locator('.quantum-status')).toHaveText('Подключён');
  await expect(draftKey).toHaveValue('save-fails-key');

  // 422 от сохранения: ключ не принят, прежнее подключение и черновик целы.
  await draftKey.fill('save-rejects-key');
  await card.getByRole('button', { name: 'Сохранить ключ', exact: true }).click();
  await expect(card.getByRole('alert')).toContainText('ANU не принял этот ключ');
  await expect(card.locator('.quantum-status')).toHaveText('Подключён');
  await expect(draftKey).toHaveValue('save-rejects-key');

  // Успешная замена возвращает маску и очищает черновик.
  await draftKey.fill('anu-new-key');
  await card.getByRole('button', { name: 'Сохранить ключ', exact: true }).click();
  await expect(card.locator('.quantum-status')).toHaveText('Подключён');
  await expect(card.locator('.quantum-key--masked')).toBeVisible();
  await expect(card.getByPlaceholder('Введите новый ключ')).toHaveCount(0);
  await expect(card.getByRole('alert')).toHaveCount(0);
  await expect(replaceButton).toBeVisible();
  log = await randomnessLog(request);
  expect(log.filter((entry) => entry.method === 'PUT').at(-1)?.has_key).toBe(true);

  // 4.6: удаление — только через явное подтверждение.
  await disableButton.click();
  const dialog = page.getByRole('dialog', { name: 'Отключить ANU?' });
  await expect(dialog).toBeVisible();
  await card.screenshot({ path: `${SHOT_DIR}/quantum-card-disable-confirm-1366x768.png` });
  await page.keyboard.press('Escape');
  await expect(dialog).toBeHidden();
  await expect(card.locator('.quantum-status')).toHaveText('Подключён');
  await expect(card.locator('.quantum-key--masked')).toBeVisible();

  // Клавиатурой: Cancel -> Tab на Confirm -> Enter.
  await disableButton.click();
  await expect(dialog).toBeVisible();
  await page.keyboard.press('Tab');
  await page.keyboard.press('Enter');
  await expect(dialog).toBeHidden();
  await expect(card.locator('.quantum-status')).toHaveText('Не подключён');
  await expect(card.locator('.quantum-foot__source')).toHaveText('Последний источник: ANU');
  const emptyKey = card.getByLabel('API-ключ', { exact: true });
  await expect(emptyKey).toHaveValue('');
  await expect(emptyKey).toBeFocused();
  await expect(card.locator('.quantum-key--masked')).toHaveCount(0);
  await expect(card.getByRole('button', { name: 'Подключить', exact: true })).toBeDisabled();
  await expect(card.getByRole('link', { name: /Получить API-ключ/ })).toBeVisible();

  // 4.2/тест 7: маска не могла попасть в тело ни одного запроса.
  expect(bodies.join('\n')).not.toContain('•');
});

test('a pasted mask is never sent as an API key', async ({ page, request }) => {
  await setRandomness(request, {
    configured: 1,
    secret: 'anu-saved-key',
    state: 'connected',
    last_source: 'anu',
    quota: 'none',
  });
  const bodies = captureAnuRequests(page);
  const card = await openSettings(page);

  await card.getByRole('button', { name: 'Заменить ключ', exact: true }).click();
  const key = card.getByLabel('API-ключ', { exact: true });
  await key.fill(MASK);
  await card.getByRole('button', { name: 'Сохранить ключ', exact: true }).click();

  await expect(card.getByRole('alert')).toContainText('Введите настоящий API-ключ ANU');
  await expect(card.locator('.quantum-status')).toHaveText('Подключён');
  await expect(key).toHaveValue(MASK);
  expect(await randomnessLog(request)).toHaveLength(0);
  expect(bodies.join('\n')).not.toContain('•');
});

test('a cached check result is shown honestly, not as a fresh ANU request', async ({
  page,
  request,
}) => {
  await setRandomness(request, {
    configured: 1,
    secret: 'anu-saved-key',
    state: 'connected',
    last_source: 'anu',
    quota: 'none',
    check_cached: 1,
  });
  const card = await openSettings(page);
  await card.getByRole('button', { name: 'Проверить', exact: true }).click();
  await expect(card.locator('.quantum-status')).toHaveText('Подключён');
  await expect(card.getByText(/кратковременного кэша/)).toBeVisible();
  await card.screenshot({ path: `${SHOT_DIR}/quantum-card-cached-check-1366x768.png` });

  // Реальный внешний запрос (cached=false) убирает пометку кэша.
  await setRandomness(request, { check_cached: 0 });
  await card.getByRole('button', { name: 'Проверить', exact: true }).click();
  await expect(card.getByText(/кратковременного кэша/)).toHaveCount(0);
  await expect(card.locator('.quantum-status')).toHaveText('Подключён');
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

  // 4.4: сохранённый, но отклонённый ключ не превращается в первичное подключение.
  await setRandomness(request, {
    configured: 1,
    secret: 'bad-key',
    state: 'connected',
    last_source: 'anu',
    quota: 'none',
  });
  await page.reload();
  const configuredCard = page.locator('.settings-panel.quantum-card');
  await expect(configuredCard.locator('.quantum-status')).toHaveText('Подключён');
  await expect(configuredCard.locator('.quantum-key--masked')).toBeVisible();
  await configuredCard.getByRole('button', { name: 'Проверить', exact: true }).click();
  await expect(configuredCard.locator('.quantum-status')).toHaveText('Неверный ключ');
  await expect(configuredCard.getByRole('alert')).toContainText(
    'ANU отклонил сохранённый ключ',
  );
  await expect(configuredCard.locator('.quantum-key--masked')).toBeVisible();
  await expect(
    configuredCard.getByRole('button', { name: 'Подключить', exact: true }),
  ).toHaveCount(0);
  expect(
    (await randomnessLog(request)).filter((entry) => entry.method === 'DELETE'),
  ).toHaveLength(0);
  // Mock зеркалит backend: candidate-check не отравляет сохранённый источник.
  const stillSaved = await (await request.get(`${BASE}/api/mock/randomness`)).json();
  expect(stillSaved.sources.anu.state).toBe('connected');
  expect(stillSaved.sources.anu.configured).toBe(true);
  await configuredCard.screenshot({
    path: `${SHOT_DIR}/quantum-card-saved-check-failure-1366x768.png`,
  });

  // Свежий валидный статус снимает локальный вердикт и ошибку.
  await page.getByRole('button', { name: 'Обновить', exact: true }).click();
  await expect(configuredCard.locator('.quantum-status')).toHaveText('Подключён');
  await expect(configuredCard.getByRole('alert')).toHaveCount(0);

  // Сохранённый, но ещё ни разу не проверенный ключ честно остаётся «Не проверен».
  await setRandomness(request, {
    configured: 1,
    secret: 'never-checked-key',
    state: 'unknown',
    last_source: 'null',
    quota: 'none',
  });
  await page.reload();
  await expect(configuredCard.locator('.quantum-status')).toHaveText('Не проверен');
  await expect(configuredCard.locator('.quantum-status')).not.toHaveText('Подключён');
});

test('status labels and the last completed source match the server facts', async ({ page, request }) => {
  const cases: Array<{
    params: Record<string, string | number | undefined>;
    label: string;
    source: string;
    reason: string | null;
    configured: boolean;
  }> = [
    {
      params: { configured: 1, state: 'unknown', last_source: 'null' },
      label: 'Не проверен',
      source: '—',
      reason: null,
      configured: true,
    },
    {
      params: { configured: 1, state: 'auth_error', last_source: 'local' },
      label: 'Неверный ключ',
      source: 'Локальный',
      reason: 'Проверьте API-ключ ANU',
      configured: true,
    },
    {
      params: { configured: 1, state: 'rate_limited', last_source: 'lfdr' },
      label: 'Лимит запросов',
      source: 'LfDR',
      reason: 'Лимит запросов, используется резервный источник',
      configured: true,
    },
    {
      params: { configured: 1, state: 'rate_limited', last_source: 'null' },
      label: 'Лимит запросов',
      source: '—',
      reason: 'Лимит запросов ANU, попробуйте позже',
      configured: true,
    },
    {
      params: { configured: 1, state: 'error', last_source: 'local' },
      label: 'Временно недоступен',
      source: 'Локальный',
      reason: 'ANU временно недоступен, попробуйте позже',
      configured: true,
    },
    {
      params: { configured: 1, state: 'quota_exhausted', last_source: 'anu' },
      label: 'Лимит запросов',
      source: 'ANU',
      reason: 'Лимит запросов ANU, попробуйте позже',
      configured: true,
    },
    {
      params: { configured: 1, state: 'connected', last_source: 'anu' },
      label: 'Подключён',
      source: 'ANU',
      reason: null,
      configured: true,
    },
    {
      params: { configured: 0, state: 'not_configured', last_source: 'null' },
      label: 'Не подключён',
      source: '—',
      reason: null,
      configured: false,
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
    // Ошибки провайдера не откатывают карточку к первичному подключению.
    if (item.configured) {
      await expect(card.locator('.quantum-key--masked')).toBeVisible();
      await expect(card.getByRole('button', { name: 'Заменить ключ', exact: true })).toBeVisible();
    } else {
      await expect(card.locator('.quantum-key--masked')).toHaveCount(0);
      await expect(card.getByRole('button', { name: 'Подключить', exact: true })).toBeVisible();
    }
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
  await card.getByRole('button', { name: 'Заменить ключ', exact: true }).click();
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
  await expect(card.locator('.quantum-key--masked')).toBeVisible();

  // Замена открывается клавиатурой с кнопки «Заменить ключ», не иначе.
  await card.getByRole('button', { name: 'Заменить ключ', exact: true }).focus();
  await page.keyboard.press('Enter');
  await expect(key).toBeFocused();
  await page.keyboard.type('anu-keyboard-replace');
  await page.keyboard.press('Enter');
  await expect(card.locator('.quantum-status')).toHaveText('Подключён');
  await expect(card.locator('.quantum-key--masked')).toBeVisible();
  await expect(card.locator('.quantum-key--masked')).toBeFocused();
  const log = await randomnessLog(request);
  expect(log.filter((entry) => entry.method === 'PUT')).toHaveLength(2);
});

test('background status refresh keeps the draft, focus and the open confirmation', async ({
  page,
  request,
}) => {
  await setRandomness(request, {
    configured: 1,
    secret: 'anu-saved-key',
    state: 'connected',
    last_source: 'anu',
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

  // Ровно один фоновый опрос локального статуса.
  await page.waitForResponse(
    (response) =>
      new URL(response.url()).pathname === '/api/admin/settings/qrng' &&
      response.request().method() === 'GET',
    { timeout: 25_000 },
  );

  await expect(key).toBeFocused();
  await expect(key).toHaveValue('bad-key');
  await expect(card.getByRole('alert')).toContainText('ANU отклонил ключ');
  await expect(card.locator('.quantum-status')).toHaveText('Подключён');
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
  await card.getByRole('button', { name: 'Отключить', exact: true }).click();
  const dialog = page.getByRole('dialog', { name: 'Отключить ANU?' });
  await expect(dialog).toBeVisible();
  await page.waitForResponse(
    (response) =>
      new URL(response.url()).pathname === '/api/admin/settings/qrng' &&
      response.request().method() === 'GET',
    { timeout: 25_000 },
  );
  await expect(dialog).toBeVisible();
  await expect(card.locator('.quantum-status')).toHaveText('Подключён');
  expect(
    (await randomnessLog(request)).filter((entry) => entry.method === 'DELETE'),
  ).toHaveLength(0);
  expect(consoleErrors).toEqual([]);
});

test('the last-source line reflects a completed shuffle, not a key check, and refreshes by itself', async ({
  page,
  request,
}) => {
  await setRandomness(request, {
    configured: 1,
    secret: 'anu-saved-key',
    state: 'connected',
    last_source: 'lfdr',
    last_used_at: '2026-11-30T09:45:00Z',
    checked_at: '2026-11-30T09:40:00Z',
    quota: 'none',
  });
  const card = await openSettings(page);
  await expect(card.locator('.quantum-foot__source')).toHaveText('Последний источник: LfDR');

  // Проверка ключа — не перемешивание и не меняет последний источник.
  await card.getByRole('button', { name: 'Проверить', exact: true }).click();
  await expect(card.locator('.quantum-status')).toHaveText('Подключён');
  await expect(card.locator('.quantum-foot__source')).toHaveText('Последний источник: LfDR');

  // Следующее завершённое перемешивание обслужил ANU — карточка обновится сама.
  await setRandomness(request, { last_source: 'anu', last_used_at: '2026-11-30T09:50:00Z' });
  await expect
    .poll(async () => card.locator('.quantum-foot__source').textContent(), { timeout: 25_000 })
    .toBe('Последний источник: ANU');
});

test('a stale status response cannot overwrite a completed disable', async ({ page, request }) => {
  await setRandomness(request, {
    configured: 1,
    secret: 'anu-saved-key',
    state: 'connected',
    last_source: 'anu',
    checked_at: '2026-11-30T09:40:00Z',
    quota: 'none',
  });
  const card = await openSettings(page);
  await expect(card.locator('.quantum-key--masked')).toBeVisible();

  let hold = false;
  await page.route('**/api/admin/settings/qrng', async (route) => {
    if (!hold) return route.continue();
    // Снимок «подключён», который вернётся уже после отключения.
    const response = await route.fetch();
    await new Promise((resolve) => setTimeout(resolve, 2000));
    await route.fulfill({ response });
  });

  hold = true;
  await page.getByRole('button', { name: 'Обновить', exact: true }).click();
  await expect(card.locator('.quantum-status')).toHaveText('Подключён');

  await card.getByRole('button', { name: 'Отключить', exact: true }).click();
  const dialog = page.getByRole('dialog', { name: 'Отключить ANU?' });
  await expect(dialog).toBeVisible();
  await dialog.getByRole('button', { name: 'Отключить', exact: true }).click();
  await expect(dialog).toBeHidden();
  await expect(card.locator('.quantum-status')).toHaveText('Не подключён');
  await expect(card.locator('.quantum-key--masked')).toHaveCount(0);

  // Запоздавший ответ с configured=true не воскрешает подключение.
  await page.waitForTimeout(2500);
  await expect(card.locator('.quantum-status')).toHaveText('Не подключён');
  await expect(card.locator('.quantum-key--masked')).toHaveCount(0);
  await expect(card.getByRole('button', { name: 'Подключить', exact: true })).toBeVisible();
  const mock = await (await request.get(`${BASE}/api/mock/randomness`)).json();
  expect(mock.sources.anu.configured).toBe(false);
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
    await expect(card.locator('.quantum-key--masked')).toBeVisible();

    const metrics = await page.evaluate(() => ({
      scrollWidth: document.documentElement.scrollWidth,
      innerWidth: window.innerWidth,
    }));
    expect(metrics.scrollWidth).toBeLessThanOrEqual(metrics.innerWidth + 1);

    const cardBox = await card.boundingBox();
    const fieldBox = await card.locator('.quantum-key').boundingBox();
    const actionsBox = await card.locator('.quantum-actions').boundingBox();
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
  await expect(narrowCard.locator('.quantum-key--masked')).toBeVisible();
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
    last_source: 'null',
    quota: 'none',
  });
  for (const viewport of [
    { width: 1920, height: 1080, name: '1920x1080' },
    { width: 1366, height: 768, name: '1366x768' },
    { width: 390, height: 844, name: '390x844' },
  ]) {
    await page.setViewportSize({ width: viewport.width, height: viewport.height });
    await page.goto('/admin/settings');
    const card = page.locator('.settings-panel.quantum-card');
    await expect(card.locator('.quantum-status')).toHaveText('Не подключён');
    await expect(card.locator('.quantum-key--masked')).toHaveCount(0);
    await card.screenshot({ path: `${SHOT_DIR}/state-not-configured-${viewport.name}.png` });
  }
});

test('visual states: loading, connected, replace mode and check error on desktop and mobile', async ({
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

  // Первый запрос статуса каждой навигации задерживаем, чтобы снять loading.
  let delayNext = true;
  await page.route('**/api/admin/settings/qrng', async (route) => {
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
    await page.goto('/admin/settings');
    const card = page.locator('.settings-panel.quantum-card');
    await expect(card.locator('.quantum-status')).toHaveText('Загрузка…');
    await card.screenshot({ path: `${SHOT_DIR}/state-loading-${viewport.name}.png` });
    await expect(card.locator('.quantum-status')).toHaveText('Подключён');
    await card.screenshot({ path: `${SHOT_DIR}/state-connected-${viewport.name}.png` });

    await card.getByRole('button', { name: 'Заменить ключ', exact: true }).click();
    const key = card.getByLabel('API-ключ', { exact: true });
    await expect(key).toBeFocused();
    await card.screenshot({ path: `${SHOT_DIR}/state-replace-${viewport.name}.png` });

    await key.fill('bad-key');
    await card.getByRole('button', { name: 'Сохранить ключ', exact: true }).click();
    await expect(card.getByRole('alert')).toContainText('ANU отклонил ключ');
    await expect(card.locator('.quantum-status')).toHaveText('Подключён');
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
