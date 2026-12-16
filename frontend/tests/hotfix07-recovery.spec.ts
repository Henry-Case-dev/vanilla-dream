import { test, expect } from '@playwright/test';
import type { Page } from '@playwright/test';

const BASE = 'http://127.0.0.1:4199';
const OLD_SUCCESS = 'Плейлист уже является источником эфира';

test.beforeEach(async ({ context, request }) => {
  await request.get(`${BASE}/api/mock/reset`);
  await context.clearCookies();
  await context.addCookies([{ name: 'mock_session', value: '1', url: BASE }]);
});

/**
 * Станция вещает, но источник музыки не играет: основной кнопкой можно
 * повторить выбор действующего плейлиста. Именно этот повтор backend теперь
 * сопровождает аддитивным `recovery`.
 */
async function openSilentSource(page: Page) {
  await page.request.get(`${BASE}/api/mock/station?status=no_music&reason=playback_stalled`);
  await page.goto('/admin/stations/vanilla-dream/playlists/p1');
  const button = page.locator('.playlist-head__actions .playlist-air-btn');
  await expect(button).toHaveText(/^Повторить запуск$/);
  await expect(button).toBeEnabled();
  return button;
}

/**
 * Настоящий ответ mock-сервера (`already_active`) дополняется исходом
 * восстановления, как это делает backend. Статус ответа тоже подменяется:
 * backend отдаёт `switching`/`applied` для restarted/reconciled.
 */
async function playWithRecovery(
  page: Page,
  recovery: Record<string, unknown> | null,
  status = 'already_active',
) {
  await page.route('**/api/admin/stations/vanilla-dream/playlists/p1/play', async (route) => {
    const response = await route.fetch();
    const body = (await response.json()) as Record<string, unknown>;
    const next: Record<string, unknown> = { ...body, status };
    if (recovery) next.recovery = recovery;
    await route.fulfill({ response, json: next });
  });
  const button = await openSilentSource(page);
  await button.click();
}

function toast(page: Page, kind: 'info' | 'error' | 'success') {
  return page.locator(`.toast--${kind}`).last();
}

test('already_active без recovery от старой сборки остаётся информационным', async ({ page }) => {
  await playWithRecovery(page, null);

  await expect(toast(page, 'info')).toContainText(OLD_SUCCESS);
  await expect(page.locator('.toast--error')).toHaveCount(0);
});

test('recovery none не выдумывает восстановление', async ({ page }) => {
  await playWithRecovery(page, {
    attempted: false,
    action: 'none',
    reason: 'playback_stalled',
  });

  await expect(toast(page, 'info')).toContainText(OLD_SUCCESS);
  await expect(page.locator('.toast--error')).toHaveCount(0);
});

test('restarted честно сообщает о перезапуске и перечитывает состояние', async ({ page }) => {
  await page.route('**/api/admin/stations/vanilla-dream/playlists/p1/play', async (route) => {
    const response = await route.fetch();
    const body = (await response.json()) as Record<string, unknown>;
    // Движок после перезапуска ещё поднимается: страница обязана взять это
    // подтверждённое состояние, а не остаться на старом «тишина».
    await page.request.get(`${BASE}/api/mock/station?status=starting&reason=engine_starting&bump=1`);
    await route.fulfill({
      response,
      json: {
        ...body,
        status: 'switching',
        recovery: {
          attempted: true,
          action: 'restarted',
          reason: 'playback_stalled',
          engine_synced: false,
        },
      },
    });
  });
  const button = await openSilentSource(page);
  await button.click();

  await expect(toast(page, 'info')).toContainText('Движок перезапущен');
  await expect(page.locator('.toast')).not.toContainText(OLD_SUCCESS);
  await expect(page.locator('.toast--error')).toHaveCount(0);
  // Переключения источника не было: не показываем «Переключаем на…».
  await expect(page.locator('.playlist-switch-note')).toHaveCount(0);
  await expect(page.locator('.playlist-awaiting-marker')).toContainText('Эфир запускается', {
    timeout: 6000,
  });
});

test('reconciled сообщает о синхронизации движка', async ({ page }) => {
  await playWithRecovery(
    page,
    { attempted: true, action: 'reconciled', reason: 'engine_sync_failed', engine_synced: true },
    'applied',
  );

  await expect(toast(page, 'info')).toContainText('Эфир синхронизирован');
  await expect(page.locator('.toast')).not.toContainText(OLD_SUCCESS);
  await expect(page.locator('.toast--error')).toHaveCount(0);
});

test('pending по cooldown не выдаёт ограничение за успех', async ({ page }) => {
  await playWithRecovery(page, {
    attempted: true,
    action: 'pending',
    reason: 'playback_stalled',
    blocked: 'cooldown',
  });

  await expect(toast(page, 'info')).toContainText('Ожидает восстановления');
  await expect(page.locator('.toast')).not.toContainText(OLD_SUCCESS);
  // Тишина не стала эфиром: кнопка по-прежнему предлагает запуск.
  await expect(page.locator('.playlist-head__actions .playlist-air-btn')).toHaveText(
    /^Повторить запуск$/,
  );
});

test('blocked по исчерпанному бюджету показывает ограничение, не успех', async ({ page }) => {
  await playWithRecovery(page, {
    attempted: true,
    action: 'blocked',
    reason: 'playback_stalled',
    blocked: 'exhausted',
  });

  await expect(page.locator('.playlist-action-error')).toContainText('Восстановление остановлено');
  await expect(page.locator('.toast--error')).toHaveCount(0);
  await expect(page.locator('.toast', { hasText: OLD_SUCCESS })).toHaveCount(0);
  await expect(page.locator('.playlist-head__actions .playlist-air-btn')).toHaveText(
    /^Повторить запуск$/,
  );
});

test('failed (502 engine_restart_failed) показывает ошибку и перечитывает состояние', async ({
  page,
}) => {
  await page.route('**/api/admin/stations/vanilla-dream/playlists/p1/play', async (route) => {
    // Пока движок не поднялся, станция подтверждает ошибку вещания.
    await page.request.get(
      `${BASE}/api/mock/station?status=error&reason=engine_unavailable&bump=1`,
    );
    await route.fulfill({
      status: 502,
      contentType: 'application/json',
      body: JSON.stringify({
        detail: {
          code: 'engine_restart_failed',
          message: 'Не удалось перезапустить движок. Проверьте службу и журнал.',
        },
      }),
    });
  });
  const button = await openSilentSource(page);
  await button.click();

  await expect(page.locator('.playlist-action-error')).toContainText(
    'Не удалось перезапустить движок',
  );
  await expect(page.locator('.toast--error')).toHaveCount(0);
  await expect(page.locator('.toast', { hasText: OLD_SUCCESS })).toHaveCount(0);
  // Состояние перечитано: страница показывает подтверждённую ошибку эфира.
  await expect(page.locator('.playlist-error-marker')).toContainText('Ошибка эфира', {
    timeout: 6000,
  });
});
