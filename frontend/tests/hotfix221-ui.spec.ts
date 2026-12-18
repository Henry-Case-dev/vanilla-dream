import { test, expect } from '@playwright/test';
import type { APIRequestContext, Page } from '@playwright/test';
import { mkdirSync } from 'node:fs';
import path from 'node:path';

const BASE = 'http://127.0.0.1:4199';
const COOKIE = { cookie: 'mock_session=1' };
const SHOTS = process.env.VD_WEB_SHOTS;
if (SHOTS) mkdirSync(SHOTS, { recursive: true });

async function shot(page: Page, name: string): Promise<void> {
  if (!SHOTS) return;
  await page.waitForTimeout(180);
  await page.screenshot({ path: path.join(SHOTS, name), fullPage: false });
}

async function controlEnrichment(request: APIRequestContext, query: string): Promise<void> {
  const response = await request.get(`${BASE}/api/mock/enrichment?${query}`);
  expect(response.status()).toBe(200);
}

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

function stationCard(page: Page) {
  return page.locator('.enrich-settings-card').filter({
    has: page.getByRole('heading', { name: 'Теги и обложки' }),
  });
}

function platformEnrichmentCard(page: Page) {
  return page.locator('.enrich-settings-card').filter({
    has: page.getByRole('heading', { name: 'Поиск тегов и обложек' }),
  });
}

function stationAnuCard(page: Page) {
  return page.locator('.settings-panel.quantum-card').filter({
    has: page.getByRole('heading', { name: 'Квантовое перемешивание' }),
  });
}

async function openStationSettings(page: Page): Promise<void> {
  await page.goto('/admin/stations/vanilla-dream/settings');
  await expect(page.getByRole('heading', { name: 'Настройки', exact: true }).first()).toBeVisible();
  await expect(stationCard(page)).toBeVisible();
  await expect(stationAnuCard(page)).toBeVisible();
}

async function openPlatformSettings(page: Page): Promise<void> {
  await page.goto('/admin/settings/platform');
  await expect(platformEnrichmentCard(page)).toBeVisible();
  await expect(stationAnuCard(page)).toBeVisible();
}

test.beforeEach(async ({ context, request }) => {
  await request.get(`${BASE}/api/mock/reset`);
  await context.clearCookies();
  await context.addCookies([{ name: 'mock_session', value: '1', url: BASE }]);
});

test('station enrichment card: inherited/own/opt-out, provider limits and no unconfirmed text', async ({
  page,
  request,
}) => {
  const consoleErrors: string[] = [];
  page.on('console', (message) => {
    if (message.type() === 'error') consoleErrors.push(message.text());
  });
  await page.setViewportSize({ width: 1366, height: 768 });
  await openStationSettings(page);
  const card = stationCard(page);

  await expect(card.locator('.enrich-status')).toHaveText('Общий ключ подключён');
  await expect(card.locator('.enrich-status')).toHaveCount(1);
  await expect(card.getByText('Общий ключ подключён', { exact: true })).toHaveCount(1);
  await expect(card.locator('.enrich-status-reason')).toHaveCount(0);
  await expect(card.getByRole('checkbox', { name: /Автоматический поиск/ })).toBeChecked();
  await expect(card.getByRole('checkbox', { name: /Распознавание по аудио/ })).toBeChecked();
  await expect(card.getByRole('checkbox', { name: /Наследовать общий ключ/ })).toBeChecked();
  await expect(page.locator('body')).not.toContainText(/режим не подтверждён|unconfirmed/i);
  await card.scrollIntoViewIfNeeded();
  await shot(page, 'station-enrichment-inherited-1366.png');

  // Временное ограничение провайдера не меняет сохранённые переключатели.
  await controlEnrichment(request, 'acoustid_state=temporarily_unavailable&acoustid_code=provider_rate_limited');
  await card.getByRole('button', { name: 'Обновить', exact: true }).click();
  await expect(card.locator('.enrich-provider-note')).toContainText('AcoustID временно недоступен');
  await expect(card.locator('.enrich-provider-note')).not.toContainText('provider_rate_limited');
  await expect(card.locator('.enrich-status')).toHaveText('Общий ключ подключён');
  await expect(card.getByRole('checkbox', { name: /Автоматический поиск/ })).toBeChecked();
  await expect(card.getByRole('checkbox', { name: /Распознавание по аудио/ })).toBeChecked();
  await card.scrollIntoViewIfNeeded();
  await shot(page, 'station-enrichment-provider-warning-1366.png');

  await controlEnrichment(request, 'acoustid_state=rate_limited&acoustid_category=transient');
  await card.getByRole('button', { name: 'Обновить', exact: true }).click();
  await expect(card.locator('.enrich-provider-note')).toContainText(
    'AcoustID временно ограничивает частоту запросов',
  );
  await controlEnrichment(request, 'acoustid_state=key_rejected&acoustid_code=invalid_key');
  await card.getByRole('button', { name: 'Обновить', exact: true }).click();
  await expect(card.locator('.enrich-provider-note')).toContainText('AcoustID отклонил ключ');
  await controlEnrichment(request, 'acoustid_state=');
  await card.getByRole('button', { name: 'Обновить', exact: true }).click();
  await expect(card.locator('.enrich-provider-note')).toHaveCount(0);

  // Свой ключ приоритетнее общего; удаление возвращает общий ключ.
  const details = card.locator('.enrich-own-key');
  await details.locator('summary').click();
  await expect(details.getByRole('link', { name: /Получить ключ/ })).toHaveAttribute(
    'href',
    'https://acoustid.org/api-key',
  );
  await details.getByLabel('Ключ AcoustID').fill('station-acoustid-secret');
  await details.getByRole('button', { name: 'Сохранить ключ' }).click();
  await expect(card.locator('.enrich-status')).toHaveText('Свой ключ подключён');
  await expect(details.locator('.enrich-key-mask')).toBeVisible();
  await expect(card).not.toContainText('station-acoustid-secret');
  await details.getByRole('button', { name: 'Удалить' }).click();
  await expect(card.locator('.enrich-status')).toHaveText('Общий ключ подключён');

  // Отказ станции и повторное включение наследования.
  const inheritSwitch = card.getByRole('checkbox', { name: /Наследовать общий ключ/ });
  await inheritSwitch.click();
  await card.getByRole('button', { name: 'Сохранить теги и обложки', exact: true }).click();
  await expect(card.locator('.enrich-status')).toHaveText('Не подключён');
  await expect(card.locator('.enrich-status-reason')).toHaveText(
    'Наследование общего ключа выключено',
  );
  await inheritSwitch.click();
  await card.getByRole('button', { name: 'Сохранить теги и обложки', exact: true }).click();
  await expect(card.locator('.enrich-status')).toHaveText('Общий ключ подключён');
  await expect(card.locator('.enrich-status-reason')).toHaveCount(0);

  await expect(page.locator('body')).not.toContainText(/режим не подтверждён/i);
  expect(consoleErrors).toEqual([]);
});

test('owner enrichment card: global disable/re-enable restores inherited status, keys stay write-only', async ({
  page,
  request,
}) => {
  const consoleErrors: string[] = [];
  page.on('console', (message) => {
    if (message.type() === 'error') consoleErrors.push(message.text());
  });
  await page.setViewportSize({ width: 1366, height: 768 });
  await openPlatformSettings(page);
  const ownerCard = platformEnrichmentCard(page);

  await expect(ownerCard.locator('.enrich-status')).toHaveText('Общий ключ подключён');
  await expect(ownerCard.locator('.enrich-status')).toHaveCount(1);
  await expect(ownerCard.getByText('Общий ключ подключён', { exact: true })).toHaveCount(1);
  await expect(ownerCard.getByText('Ключ приложения: Настроен')).toBeVisible();
  await expect(ownerCard.locator('.enrich-key-mask')).toBeVisible();
  await expect(ownerCard.locator('.enrich-key-mask')).toHaveAttribute('aria-label', /значение скрыто/);
  await expect(page.locator('body')).not.toContainText(/режим не подтверждён|unconfirmed/i);
  await ownerCard.scrollIntoViewIfNeeded();
  await shot(page, 'platform-enrichment-owner-1366.png');

  await controlEnrichment(request, 'acoustid_state=temporarily_unavailable');
  await ownerCard.getByRole('button', { name: 'Обновить', exact: true }).click();
  await expect(ownerCard.locator('.enrich-provider-note')).toContainText(
    'AcoustID временно недоступен',
  );
  await controlEnrichment(request, 'acoustid_state=');

  // Замена/удаление общего ключа остаются write-only.
  await ownerCard.getByRole('button', { name: 'Заменить' }).click();
  const input = ownerCard.getByLabel('Общий ключ AcoustID');
  await expect(input).toHaveAttribute('type', 'password');
  await input.fill('owner-acoustid-secret');
  await ownerCard.getByRole('button', { name: 'Заменить ключ' }).click();
  await expect(ownerCard.locator('.enrich-key-mask')).toBeVisible();
  await expect(page.locator('body')).not.toContainText('owner-acoustid-secret');

  // Отключение глобального автоматического поиска отражается на станции и обратимо.
  const autoSwitch = ownerCard.getByRole('checkbox', { name: /Автоматический поиск/ });
  await autoSwitch.click();
  await ownerCard.getByRole('button', { name: 'Сохранить поиск', exact: true }).click();
  await expect(ownerCard.locator('.save-state')).toContainText('Сохранено');
  await expect(ownerCard.locator('.enrich-status')).toHaveText('Не подключён');
  await expect(ownerCard.locator('.enrich-status-reason')).toHaveText(
    'Автоматический поиск отключён',
  );

  await openStationSettings(page);
  const station = stationCard(page);
  await expect(station.locator('.enrich-status')).toHaveText('Не подключён');
  await expect(station.locator('.enrich-status-reason')).toHaveText(
    'Автоматический поиск отключён платформой',
  );
  const stationAuto = station.getByRole('checkbox', { name: /Автоматический поиск/ });
  await expect(stationAuto).toBeDisabled();
  await expect(stationAuto).not.toBeChecked();
  await expect(station.getByText('Отключено в настройках платформы')).toBeVisible();

  await openPlatformSettings(page);
  await platformEnrichmentCard(page)
    .getByRole('checkbox', { name: /Автоматический поиск/ })
    .click();
  await platformEnrichmentCard(page)
    .getByRole('button', { name: 'Сохранить поиск', exact: true })
    .click();
  await expect(platformEnrichmentCard(page).locator('.enrich-status')).toHaveText(
    'Общий ключ подключён',
  );
  await openStationSettings(page);
  await expect(stationCard(page).locator('.enrich-status')).toHaveText('Общий ключ подключён');
  await expect(
    stationCard(page).getByRole('checkbox', { name: /Автоматический поиск/ }),
  ).toBeChecked();

  // Глобальное отключение распознавания по аудио также блокирует переключатель станции.
  await openPlatformSettings(page);
  await platformEnrichmentCard(page)
    .getByRole('checkbox', { name: /Распознавание по аудио/ })
    .click();
  await platformEnrichmentCard(page)
    .getByRole('button', { name: 'Сохранить поиск', exact: true })
    .click();
  await expect(platformEnrichmentCard(page).locator('.enrich-status')).toHaveText(
    'Общий ключ подключён',
  );
  await openStationSettings(page);
  const stationAudio = stationCard(page).getByRole('checkbox', {
    name: /Распознавание по аудио/,
  });
  await expect(stationAudio).toBeDisabled();
  await expect(stationAudio).not.toBeChecked();
  await expect(
    stationCard(page).getByText('Отключено в настройках платформы'),
  ).toBeVisible();
  await openPlatformSettings(page);
  await platformEnrichmentCard(page)
    .getByRole('checkbox', { name: /Распознавание по аудио/ })
    .click();
  await platformEnrichmentCard(page)
    .getByRole('button', { name: 'Сохранить поиск', exact: true })
    .click();
  await openStationSettings(page);
  await expect(
    stationCard(page).getByRole('checkbox', { name: /Распознавание по аудио/ }),
  ).toBeChecked();

  // Глобальное отключение наследования и удаление ключа дают понятные причины.
  await openPlatformSettings(page);
  const inheritSwitch = platformEnrichmentCard(page).getByRole('checkbox', {
    name: /Разрешить наследование общего ключа/,
  });
  await inheritSwitch.click();
  await platformEnrichmentCard(page)
    .getByRole('button', { name: 'Сохранить поиск', exact: true })
    .click();
  await expect(platformEnrichmentCard(page).locator('.enrich-status')).toHaveText('Не подключён');
  await expect(platformEnrichmentCard(page).locator('.enrich-status-reason')).toHaveText(
    'Наследование общего ключа выключено',
  );
  await openStationSettings(page);
  await expect(stationCard(page).locator('.enrich-status-reason')).toHaveText(
    'Наследование общего ключа отключено платформой',
  );
  await expect(
    stationCard(page).getByRole('checkbox', { name: /Наследовать общий ключ/ }),
  ).toBeDisabled();
  await openPlatformSettings(page);
  await platformEnrichmentCard(page)
    .getByRole('checkbox', { name: /Разрешить наследование общего ключа/ })
    .click();
  await platformEnrichmentCard(page)
    .getByRole('button', { name: 'Сохранить поиск', exact: true })
    .click();
  await expect(platformEnrichmentCard(page).locator('.enrich-status')).toHaveText(
    'Общий ключ подключён',
  );
  await platformEnrichmentCard(page).getByRole('button', { name: 'Удалить' }).click();
  await expect(platformEnrichmentCard(page).locator('.enrich-status')).toHaveText('Не подключён');
  await expect(platformEnrichmentCard(page).locator('.enrich-status-reason')).toHaveText(
    'Общий ключ не настроен',
  );
  await expect(page.locator('body')).not.toContainText(/режим не подтверждён/i);
  expect(consoleErrors).toEqual([]);
});

test('inherited shared ANU key stays working after a rejected own-key draft', async ({
  page,
  request,
}) => {
  const consoleErrors: string[] = [];
  page.on('console', (message) => {
    if (message.type() === 'error') consoleErrors.push(message.text());
  });
  await setRandomness(request, {
    configured: 1,
    state: 'connected',
    key_state: 'connected',
    checked_at: '2026-12-18T10:00:00Z',
    station_last_source: 'lfdr',
    quota_limit: 100,
    quota_used: 96,
  });
  await openStationSettings(page);
  const card = stationAnuCard(page);
  await expect(card.locator('.quantum-shared')).toContainText('Используется настройка платформы');
  await expect(card.locator('.quantum-status')).toHaveText('Доступен');
  await expect(card.locator('.quantum-status')).toHaveClass(/is-live/);
  await expect(card.locator('.quantum-key-status')).toHaveText('Подключён');

  await card.getByRole('button', { name: 'Подключить свой ключ', exact: true }).click();
  await card.getByLabel('API-ключ', { exact: true }).fill('bad-key');
  await card.getByRole('button', { name: 'Сохранить ключ', exact: true }).click();
  await expect(card.getByRole('alert')).toContainText('ANU отклонил ключ');

  // Черновик отклонён, но активный общий ключ и источник продолжают работать.
  await expect(card.locator('.quantum-status')).toHaveText('Доступен');
  await expect(card.locator('.quantum-status')).toHaveClass(/is-live/);
  await expect(card.locator('.quantum-key-status')).toHaveText('Подключён');
  await expect(card.locator('.quantum-key-status')).toHaveClass(/is-live/);
  await expect(card.locator('.quantum-foot__current')).toHaveText('Сейчас используется: ANU');
  await expect(card.locator('.quantum-note--warning')).toHaveCount(0);

  await card.getByRole('button', { name: 'Отмена', exact: true }).click();
  await expect(card.locator('.quantum-shared')).toBeVisible();
  const raw = (await (
    await request.get(`${BASE}/api/admin/stations/vanilla-dream/config`, { headers: COOKIE })
  ).json()) as { anu: { mode: string; own_configured: boolean } };
  expect(raw.anu.mode).toBe('inherit');
  expect(raw.anu.own_configured).toBe(false);
  expect(consoleErrors).toEqual([]);
});

test('ANU cards: quota usage/reset, full neutral warning, key vs availability and fallback sources', async ({
  page,
  request,
}) => {
  const consoleErrors: string[] = [];
  page.on('console', (message) => {
    if (message.type() === 'error') consoleErrors.push(message.text());
  });
  await page.setViewportSize({ width: 1366, height: 768 });
  await setRandomness(request, {
    configured: 1,
    state: 'connected',
    key_state: 'connected',
    station_last_source: 'lfdr',
    station_last_at: '2026-12-18T10:00:00Z',
    checked_at: '2026-12-18T10:00:00Z',
    quota_limit: 100,
    quota_used: 96,
    quota_reset_at: '2027-01-01T00:00:00+00:00',
  });
  await openStationSettings(page);
  const station = stationAnuCard(page);

  await expect(station.locator('.quantum-status')).toHaveText('Доступен');
  await expect(station.locator('.quantum-status')).toHaveCount(1);
  await expect(station.locator('.quantum-key-status')).toHaveText('Подключён');
  await expect(station.locator('.quantum-key-status')).toHaveCount(1);
  await expect(station.locator('.quantum-shared__status')).toHaveCount(0);
  expect(
    await page.evaluate(
      () => document.documentElement.scrollWidth <= document.documentElement.clientWidth + 1,
    ),
  ).toBe(true);
  await expect(station.locator('.quantum-quota__value')).toHaveText('96/100');
  await expect(station.locator('.quantum-quota__reset')).toHaveText('Сброс квоты: 1 января 2027');
  const progress = station.getByRole('progressbar', { name: 'Использование месячной квоты ANU' });
  await expect(progress).toHaveAttribute('aria-valuemin', '0');
  await expect(progress).toHaveAttribute('aria-valuemax', '100');
  await expect(progress).toHaveAttribute('aria-valuenow', '96');
  await expect(station.locator('.quantum-quota')).not.toHaveClass(/is-full/);
  await expect(station.locator('.quantum-foot__current')).toHaveText('Сейчас используется: ANU');
  await expect(station.locator('.quantum-foot__source')).toHaveText('Последний источник: LfDR');
  await station.scrollIntoViewIfNeeded();
  await shot(page, 'anu-station-quota-96-1366.png');

  // Владелец: та же общая квота и независимые статусы ключа/доступности.
  await openPlatformSettings(page);
  const ownerAnu = stationAnuCard(page);
  await expect(ownerAnu.locator('.quantum-quota__value')).toHaveText('96/100');
  await expect(ownerAnu.locator('.quantum-quota__reset')).toHaveText('Сброс квоты: 1 января 2027');
  await expect(ownerAnu.locator('.quantum-status')).toHaveText('Доступен');
  await expect(ownerAnu.locator('.quantum-key-status')).toHaveText('Подключён');
  await ownerAnu.scrollIntoViewIfNeeded();
  await shot(page, 'anu-owner-quota-96-1366.png');
  await page.setViewportSize({ width: 1920, height: 1080 });
  await ownerAnu.scrollIntoViewIfNeeded();
  await shot(page, 'anu-owner-quota-96-1920.png');

  // 100/100: нейтральное предупреждение, НЕ красная ошибка; ключ остаётся подключён.
  await page.setViewportSize({ width: 1366, height: 768 });
  await setRandomness(request, {
    quota_limit: 100,
    quota_used: 100,
    state: 'connected',
    key_state: 'connected',
    station_last_source: 'anu',
  });
  await openStationSettings(page);
  const fullStation = stationAnuCard(page);
  await expect(fullStation.locator('.quantum-status')).toHaveText('Квота исчерпана');
  await expect(fullStation.locator('.quantum-status')).toHaveClass(/is-warning/);
  await expect(fullStation.locator('.quantum-status')).not.toHaveClass(/is-error/);
  await expect(fullStation.locator('.quantum-key-status')).toHaveText('Подключён');
  await expect(fullStation.locator('.quantum-quota__value')).toHaveText('100/100');
  await expect(fullStation.locator('.quantum-quota')).toHaveClass(/is-full/);
  await expect(fullStation.locator('.quantum-note')).toContainText('Месячная квота ANU исчерпана');
  await expect(fullStation.locator('.quantum-foot__current')).toHaveText('Сейчас используется: LfDR');
  await expect(fullStation.locator('.quantum-foot__source')).toHaveText('Последний источник: ANU');
  await fullStation.scrollIntoViewIfNeeded();
  await shot(page, 'anu-station-quota-100-warning-1366.png');
  await page.setViewportSize({ width: 390, height: 844 });
  expect(
    await page.evaluate(
      () => document.documentElement.scrollWidth <= document.documentElement.clientWidth + 1,
    ),
  ).toBe(true);
  await fullStation.scrollIntoViewIfNeeded();
  await shot(page, 'anu-station-quota-100-warning-390.png');
  await page.setViewportSize({ width: 1366, height: 768 });
  await openPlatformSettings(page);
  const fullOwner = stationAnuCard(page);
  await expect(fullOwner.locator('.quantum-status')).toHaveText('Квота исчерпана');
  await expect(fullOwner.locator('.quantum-status')).toHaveClass(/is-warning/);
  await expect(fullOwner.locator('.quantum-status')).not.toHaveClass(/is-error/);
  await expect(fullOwner.locator('.quantum-quota__value')).toHaveText('100/100');
  await fullOwner.scrollIntoViewIfNeeded();
  await shot(page, 'anu-owner-quota-100-warning-1366.png');

  // Временное ограничение частоты отличается от исчерпания квоты и от ошибки ключа.
  await setRandomness(request, {
    configured: 1,
    state: 'rate_limited',
    key_state: 'connected',
    station_last_source: 'anu',
    quota_limit: 100,
    quota_used: 40,
  });
  await openStationSettings(page);
  await expect(stationAnuCard(page).locator('.quantum-status')).toHaveText(
    'Временное ограничение запроса',
  );
  await expect(stationAnuCard(page).locator('.quantum-status')).toHaveClass(/is-warning/);
  await expect(stationAnuCard(page).locator('.quantum-key-status')).toHaveText('Подключён');
  await expect(stationAnuCard(page).locator('.quantum-quota__value')).toHaveText('40/100');
  await expect(stationAnuCard(page).locator('.quantum-note')).toContainText(
    'ограничивает частоту запросов',
  );
  await expect(stationAnuCard(page).locator('.quantum-foot__current')).toHaveText(
    'Сейчас используется: LfDR',
  );
  await expect(stationAnuCard(page).locator('.quantum-foot__source')).toHaveText(
    'Последний источник: ANU',
  );
  await stationAnuCard(page).scrollIntoViewIfNeeded();
  await shot(page, 'anu-station-rate-limited-1366.png');
  for (const viewport of [
    { width: 390, height: 844 },
    { width: 320, height: 640 },
  ]) {
    await page.setViewportSize(viewport);
    expect(
      await page.evaluate(
        () => document.documentElement.scrollWidth <= document.documentElement.clientWidth + 1,
      ),
    ).toBe(true);
    await stationAnuCard(page).scrollIntoViewIfNeeded();
    await expect(stationAnuCard(page).locator('.quantum-status')).toHaveText(
      'Временное ограничение запроса',
    );
    await shot(page, `anu-station-rate-limited-${viewport.width}.png`);
  }
  await page.setViewportSize({ width: 1366, height: 768 });

  await setRandomness(request, {
    configured: 1,
    state: 'auth_error',
    key_state: 'key_rejected',
    station_last_source: 'anu',
    lfdr_state: 'error',
    quota_limit: 100,
    quota_used: 40,
  });
  await openStationSettings(page);
  await expect(stationAnuCard(page).locator('.quantum-status')).toHaveText('Недоступен');
  await expect(stationAnuCard(page).locator('.quantum-status')).toHaveClass(/is-error/);
  await expect(stationAnuCard(page).locator('.quantum-key-status')).toHaveText('Ключ отклонён');
  await expect(stationAnuCard(page).locator('.quantum-note')).toContainText('ANU отклонил ключ');
  await expect(stationAnuCard(page).locator('.quantum-foot__current')).toHaveText(
    'Сейчас используется: SystemRandom',
  );
  await expect(stationAnuCard(page).locator('.quantum-foot__source')).toHaveText(
    'Последний источник: ANU',
  );
  await stationAnuCard(page).scrollIntoViewIfNeeded();
  await shot(page, 'anu-station-key-rejected-fallback-1366.png');
  await page.setViewportSize({ width: 390, height: 844 });
  expect(
    await page.evaluate(
      () => document.documentElement.scrollWidth <= document.documentElement.clientWidth + 1,
    ),
  ).toBe(true);
  await stationAnuCard(page).scrollIntoViewIfNeeded();
  await shot(page, 'anu-station-key-rejected-fallback-390.png');
  await page.setViewportSize({ width: 1366, height: 768 });

  await setRandomness(request, {
    configured: 0,
    state: 'not_configured',
    key_state: 'not_configured',
    station_last_source: 'null',
    quota_limit: 100,
    quota_used: 0,
  });
  await openStationSettings(page);
  await expect(stationAnuCard(page).locator('.quantum-status')).toHaveText('Недоступен');
  await expect(stationAnuCard(page).locator('.quantum-key-status')).toHaveText('Не подключён');
  await expect(stationAnuCard(page).locator('.quantum-status')).toHaveClass(/is-idle/);
  await expect(stationAnuCard(page).locator('.quantum-quota__value')).toHaveText('0/100');
  await expect(stationAnuCard(page).locator('.quantum-quota__fill')).toHaveCount(0);

  await openPlatformSettings(page);
  await expect(stationAnuCard(page).locator('.quantum-status')).toHaveText('Недоступен');
  await expect(stationAnuCard(page).locator('.quantum-key-status')).toHaveText('Не подключён');

  // Успешный статус ANU снимает ограничение и пояснение.
  await setRandomness(request, {
    configured: 1,
    state: 'connected',
    key_state: 'connected',
    checked_at: 'now',
    station_last_source: 'anu',
    quota_limit: 100,
    quota_used: 41,
  });
  await openStationSettings(page);
  const recovered = stationAnuCard(page);
  await expect(recovered.locator('.quantum-status')).toHaveText('Доступен');
  await expect(recovered.locator('.quantum-key-status')).toHaveText('Подключён');
  await expect(recovered.locator('.quantum-note')).toHaveCount(0);
  await expect(recovered.locator('.quantum-foot__current')).toHaveText('Сейчас используется: ANU');

  // Payload scope: общий ключ использует глобальную квоту, свой — отдельную.
  const platformStatus = (await (
    await request.get(`${BASE}/api/platform/anu`, { headers: COOKIE })
  ).json()) as {
    status: { quota: { scope_mode: string; shared: boolean; per_station: boolean; authoritative: boolean } };
  };
  expect(platformStatus.status.quota).toMatchObject({
    scope_mode: 'global',
    shared: true,
    per_station: false,
    authoritative: true,
  });
  const stationConfig = (await (
    await request.get(`${BASE}/api/admin/stations/vanilla-dream/config`, { headers: COOKIE })
  ).json()) as {
    effective: {
      anu: {
        key_status: string;
        availability: string;
        quota: { scope_mode: string; shared: boolean; used: number; limit: number; reset_at: string };
        sources: { anu: { availability: string }; lfdr: { availability: string }; local: { availability: string } };
      };
    };
  };
  expect(stationConfig.effective.anu.quota).toMatchObject({
    scope_mode: 'inherit',
    shared: true,
    used: 41,
    limit: 100,
    reset_at: '2027-01-01T00:00:00+00:00',
  });
  expect(stationConfig.effective.anu.key_status).toBe('connected');
  expect(stationConfig.effective.anu.availability).toBe('active_connected');
  expect(stationConfig.effective.anu.sources.local.availability).toBe('available');

  expect(consoleErrors).toEqual([]);
});

test('ordinary station user sees honest cards, write-only key and provider warning', async ({
  page,
  request,
}) => {
  const consoleErrors: string[] = [];
  page.on('console', (message) => {
    if (message.type() === 'error') consoleErrors.push(message.text());
  });
  const user = await request.get(
    `${BASE}/api/mock/set-user?username=operator&role=admin&stations=vanilla-dream`,
  );
  expect(user.ok()).toBe(true);
  await setRandomness(request, {
    configured: 1,
    state: 'connected',
    key_state: 'connected',
    quota_limit: 100,
    quota_used: 96,
    station_last_source: 'lfdr',
  });
  await controlEnrichment(request, 'acoustid_state=temporarily_unavailable');
  await openStationSettings(page);
  const enrich = stationCard(page);
  await expect(enrich.locator('.enrich-status')).toHaveText('Общий ключ подключён');
  await expect(enrich.locator('.enrich-provider-note')).toContainText('AcoustID временно недоступен');
  await expect(enrich.getByRole('checkbox', { name: /Автоматический поиск/ })).toBeChecked();
  const anu = stationAnuCard(page);
  await expect(anu.locator('.quantum-status')).toHaveText('Доступен');
  await expect(anu.locator('.quantum-quota__value')).toHaveText('96/100');
  await expect(anu.locator('.quantum-foot__current')).toHaveText('Сейчас используется: ANU');

  const details = enrich.locator('.enrich-own-key');
  await details.locator('summary').click();
  await expect(details.getByRole('link', { name: /Получить ключ/ })).toHaveAttribute(
    'href',
    'https://acoustid.org/api-key',
  );
  await details.getByLabel('Ключ AcoustID').fill('operator-own-secret');
  await expect(details.getByLabel('Ключ AcoustID')).toHaveAttribute('type', 'password');
  await details.getByRole('button', { name: 'Сохранить ключ' }).click();
  await expect(enrich.locator('.enrich-status')).toHaveText('Свой ключ подключён');
  await expect(details.locator('.enrich-key-mask')).toBeVisible();
  await expect(page.locator('body')).not.toContainText('operator-own-secret');
  await expect(page.locator('body')).not.toContainText(/режим не подтверждён/i);
  expect(consoleErrors).toEqual([]);
});

test('desktop and narrow mobile layouts fit without overflow and capture evidence', async ({
  page,
  request,
}) => {
  const consoleErrors: string[] = [];
  page.on('console', (message) => {
    if (message.type() === 'error') consoleErrors.push(message.text());
  });
  await setRandomness(request, {
    configured: 1,
    state: 'connected',
    key_state: 'connected',
    quota_limit: 100,
    quota_used: 96,
    station_last_source: 'lfdr',
    station_last_at: '2026-12-18T10:00:00Z',
  });
  await controlEnrichment(request, 'acoustid_state=temporarily_unavailable');

  for (const viewport of [
    { width: 390, height: 844, name: '390' },
    { width: 320, height: 640, name: '320' },
  ]) {
    await page.setViewportSize({ width: viewport.width, height: viewport.height });
    await openStationSettings(page);
    const card = stationCard(page);
    await expect(card.locator('.enrich-provider-note')).toContainText('AcoustID временно недоступен');
    const anu = stationAnuCard(page);
    await expect(anu.locator('.quantum-quota')).toBeVisible();
    expect(
      await page.evaluate(
        () => document.documentElement.scrollWidth <= document.documentElement.clientWidth + 1,
      ),
    ).toBe(true);
    const cardBox = await card.boundingBox();
    const anuBox = await anu.boundingBox();
    expect(cardBox).not.toBeNull();
    expect(anuBox).not.toBeNull();
    if (cardBox) expect(cardBox.x + cardBox.width).toBeLessThanOrEqual(viewport.width + 1);
    if (anuBox) expect(anuBox.x + anuBox.width).toBeLessThanOrEqual(viewport.width + 1);
    await card.scrollIntoViewIfNeeded();
    await shot(page, `station-enrichment-mobile-${viewport.name}.png`);
    await anu.scrollIntoViewIfNeeded();
    await shot(page, `station-anu-mobile-${viewport.name}.png`);

    await openPlatformSettings(page);
    const platformCard = platformEnrichmentCard(page);
    const ownerAnu = stationAnuCard(page);
    await expect(platformCard.locator('.enrich-provider-note')).toContainText(
      'AcoustID временно недоступен',
    );
    await expect(ownerAnu.locator('.quantum-quota')).toBeVisible();
    expect(
      await page.evaluate(
        () => document.documentElement.scrollWidth <= document.documentElement.clientWidth + 1,
      ),
    ).toBe(true);
    await platformCard.scrollIntoViewIfNeeded();
    await shot(page, `owner-enrichment-mobile-${viewport.name}.png`);
    await ownerAnu.scrollIntoViewIfNeeded();
    await shot(page, `owner-anu-mobile-${viewport.name}.png`);
  }

  await page.setViewportSize({ width: 1920, height: 1080 });
  await openStationSettings(page);
  expect(
    await page.evaluate(
      () => document.documentElement.scrollWidth <= document.documentElement.clientWidth + 1,
    ),
  ).toBe(true);
  await stationAnuCard(page).scrollIntoViewIfNeeded();
  await shot(page, 'station-annotated-1920.png');

  expect(consoleErrors).toEqual([]);
});
