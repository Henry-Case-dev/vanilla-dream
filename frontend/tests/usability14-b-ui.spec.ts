import { expect, test } from '@playwright/test';
import type { APIRequestContext, Locator, Page } from '@playwright/test';
import { mkdirSync } from 'node:fs';

const BASE = 'http://127.0.0.1:4199';
const STATION = '/api/admin/stations/vanilla-dream';
const SHOT_DIR = process.env.VD_UI14B_SHOTS ?? 'test-results/usability14-b-ui-shots';

test.describe.configure({ mode: 'serial' });

test.beforeEach(async ({ context, request }) => {
  await request.get(`${BASE}/api/mock/reset`);
  await context.clearCookies();
  await context.addCookies([{ name: 'mock_session', value: '1', url: BASE }]);
  mkdirSync(SHOT_DIR, { recursive: true });
});

async function addExtraStation(
  request: APIRequestContext,
  params: Record<string, string>,
): Promise<void> {
  const query = new URLSearchParams(params);
  const response = await request.get(`${BASE}/api/mock/station-extra?${query.toString()}`);
  expect(response.ok()).toBe(true);
}

async function openTrackDeleteDialog(page: Page, title: string): Promise<Locator> {
  await page.goto('/admin/stations/vanilla-dream/library');
  await page.getByLabel('Поиск по медиатеке').fill(title);
  const row = page.locator('.track-table tbody tr').filter({ hasText: title }).first();
  await expect(row).toBeVisible();
  await row.locator('.menu .icon-btn').click();
  await page.getByRole('menuitem', { name: 'Удалить из медиатеки' }).click();
  const dialog = page.getByRole('dialog', { name: 'Удалить трек из медиатеки?' });
  await expect(dialog).toBeVisible();
  return dialog;
}

async function openStationDeleteDialog(page: Page, stationName: string): Promise<Locator> {
  await page.goto('/admin/all-stations');
  await expect(page.getByRole('heading', { name: 'Все станции' })).toBeVisible();
  await page.getByRole('button', { name: `Действия со станцией ${stationName}` }).click();
  await page.getByRole('menuitem', { name: 'Удалить', exact: true }).click();
  const dialog = page.getByRole('dialog', { name: 'Удалить радио?' });
  await expect(dialog).toBeVisible();
  await expect(dialog.locator('.delete-preview__facts')).toBeVisible();
  return dialog;
}

function fact(dialog: Locator, page: Page, label: string): Locator {
  return dialog
    .locator('.delete-preview__facts > div')
    .filter({ has: page.locator('dt', { hasText: label }) });
}

test('physical track delete updates library, playlists, overview, storage, stations and preview', async ({
  page,
  request,
}) => {
  const dialog = await openTrackDeleteDialog(page, 'Сирень в апреле');
  await dialog.getByRole('radio', { name: /Сейчас/ }).click();
  await dialog.getByRole('button', { name: 'Удалить' }).click();
  await expect(dialog).toBeHidden();
  await expect(page.locator('.toast--success').last()).toContainText('Удалён с диска');
  await expect(page.locator('.track-table tbody tr')).toHaveCount(0);
  await expect(page.locator('.page-header__subtitle')).toContainText('119 треков');
  expect((await (await page.request.get(`${BASE}${STATION}/tracks?limit=1`)).json()).total).toBe(119);

  await page.goto('/admin/stations/vanilla-dream/playlists/p3');
  await expect(page.getByRole('heading', { name: 'Ротация вечера' })).toBeVisible();
  await expect(page.locator('.playlist-head__info')).not.toContainText('Сирень в апреле');
  await expect(page.locator('.playlist-head__info')).toContainText('1 трек');

  await page.goto('/admin/stations/vanilla-dream');
  const libraryMetric = page.locator('.metric').filter({ hasText: 'Треков в медиатеке' });
  await expect(libraryMetric).toContainText('119');

  await page.goto('/admin/stations/vanilla-dream/settings');
  const storage = page
    .locator('.settings-panel')
    .filter({ has: page.getByRole('heading', { name: 'Хранилище' }) });
  await expect(
    storage.locator('.storage__stat').filter({ hasText: 'Треков' }),
  ).toContainText('119');

  await page.goto('/admin/all-stations');
  const row = page.locator('.station-row').filter({ hasText: 'Vanilla Dream Radio' });
  await expect(row.locator('.station-row__metric').first()).toContainText('119');
  await page.getByRole('button', { name: 'Действия со станцией Vanilla Dream Radio' }).click();
  await page.getByRole('menuitem', { name: 'Удалить', exact: true }).click();
  const stationDialog = page.getByRole('dialog', { name: 'Удалить радио?' });
  await expect(stationDialog.locator('.delete-preview__facts')).toBeVisible();
  await expect(fact(stationDialog, page, 'Треков (активных)')).toContainText('119 треков');
  await expect(fact(stationDialog, page, 'Ожидают удаления файлов')).toHaveCount(0);
  await page.keyboard.press('Escape');
  await expect(stationDialog).toBeHidden();
});

test('pending track delete is reported honestly and station preview refreshes active and pending counters', async ({
  page,
  request,
}) => {
  const dialog = await openTrackDeleteDialog(page, 'Ночной трамвай');
  await expect(dialog.getByRole('radio', { name: /После завершения трека/ })).toHaveAttribute(
    'aria-checked',
    'true',
  );
  await dialog.getByRole('button', { name: 'Удалить' }).click();
  const result = dialog.locator('.delete-result');
  await expect(result).toContainText('Ожидает удаления');
  await expect(result).not.toContainText('Удалён с диска');
  await expect(result).toContainText(
    'Файл удалится после завершения текущего трека',
  );
  await expect(result).toContainText('файл ещё занимает место на диске');
  await expect(page.locator('.toast--info').last()).toContainText('Ожидает удаления');
  await expect(page.locator('.toast--success')).toHaveCount(0);
  await dialog.locator('.modal__footer').getByRole('button', { name: 'Закрыть' }).click();
  await expect(dialog).toBeHidden();
  await expect(page.locator('.track-table tbody tr')).toHaveCount(0);
  await expect(page.locator('.page-header__subtitle')).toContainText('119 треков');

  await page.goto('/admin/stations/vanilla-dream/playlists/library');
  await expect(page.locator('.playlist-head__info')).toContainText('119 треков');
  await expect(page.locator('.playlist-head__info')).toContainText('1 ждут удаления после эфира');

  await page.goto('/admin/stations/vanilla-dream');
  const libraryMetric = page.locator('.metric').filter({ hasText: 'Треков в медиатеке' });
  await expect(libraryMetric).toContainText('119');

  await page.goto('/admin/all-stations');
  const row = page.locator('.station-row').filter({ hasText: 'Vanilla Dream Radio' });
  await expect(row.locator('.station-row__metric').first()).toContainText('119');
  await page.getByRole('button', { name: 'Действия со станцией Vanilla Dream Radio' }).click();
  await page.getByRole('menuitem', { name: 'Удалить', exact: true }).click();
  const previewDialog = page.getByRole('dialog', { name: 'Удалить радио?' });
  await expect(previewDialog.locator('.delete-preview__facts')).toBeVisible();
  await expect(fact(previewDialog, page, 'Треков (активных)')).toContainText('119 треков');
  const pendingFact = fact(previewDialog, page, 'Ожидают удаления файлов');
  await expect(pendingFact).toContainText('1 трек');
  await expect(pendingFact).toContainText('Б');
  await expect(previewDialog.locator('.delete-preview__note')).toContainText(
    'занимают место на диске',
  );
  await expect(previewDialog.locator('.delete-preview__note')).toContainText(
    'не весь объём сразу',
  );
  await expect(
    previewDialog.locator('.delete-preview__downloads a[href="/admin/stations/vanilla-dream/library"]'),
  ).toBeVisible();
  await expect(
    previewDialog.locator('.delete-preview__downloads a[href="/admin/stations/vanilla-dream/playlists"]'),
  ).toBeVisible();
  await expect(
    previewDialog.locator('.delete-preview__downloads a[href="/admin/platform"]'),
  ).toBeVisible();

  // Пока диалог открыт, другой администратор удаляет ещё один трек.
  const remove = await page.request.delete(`${BASE}${STATION}/tracks/t7`, {
    data: { mode: 'now' },
  });
  expect(remove.ok()).toBe(true);
  const removedBody = (await remove.json()) as { deleted: boolean; file_removed: boolean };
  expect(removedBody).toMatchObject({ deleted: true, file_removed: true });

  await previewDialog
    .getByRole('button', { name: 'Обновить данные станции перед удалением' })
    .click();
  await expect(fact(previewDialog, page, 'Треков (активных)')).toContainText('118 треков');
  await expect(fact(previewDialog, page, 'Ожидают удаления файлов')).toContainText('1 трек');
  await expect(previewDialog.locator('.delete-preview__refreshing')).toHaveCount(0);
  await previewDialog.locator('.modal__footer').getByRole('button', { name: 'Отмена' }).click();
  await expect(previewDialog).toBeHidden();
});

test('delete station preview shows unknown instead of zero and recovers from read errors', async ({
  page,
}) => {
  let mode: 'unknown' | 'error' | 'ok' = 'unknown';
  await page.route('**/api/admin/stations/vanilla-dream/delete-preview', async (route) => {
    if (mode === 'error') {
      await route.fulfill({
        status: 503,
        contentType: 'application/json',
        body: JSON.stringify({
          detail: { code: 'preview_unavailable', message: 'Не удалось прочитать данные станции.' },
        }),
      });
      return;
    }
    if (mode === 'unknown') {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          name: 'Vanilla Dream Radio',
          slug: 'vanilla-dream',
          active_air: null,
          active_tracks: null,
          tracks: null,
          pending_delete_tracks: null,
          pending_delete_bytes: null,
          music_bytes: null,
          cover_bytes: null,
          db_bytes: null,
          total_bytes: null,
          backup_available: null,
          download_available: null,
          download_links: [],
        }),
      });
      return;
    }
    await route.continue();
  });

  await page.goto('/admin/all-stations');
  await page.getByRole('button', { name: 'Действия со станцией Vanilla Dream Radio' }).click();
  await page.getByRole('menuitem', { name: 'Удалить', exact: true }).click();
  let dialog = page.getByRole('dialog', { name: 'Удалить радио?' });
  await expect(dialog.locator('.delete-preview__facts')).toBeVisible();
  const facts = dialog.locator('.delete-preview__facts');
  await expect(fact(dialog, page, 'Треков (активных)')).toContainText('Неизвестно');
  await expect(fact(dialog, page, 'Объём данных')).toContainText('Неизвестно');
  await expect(fact(dialog, page, 'Музыка')).toContainText('Неизвестно');
  await expect(fact(dialog, page, 'Обложки')).toContainText('Неизвестно');
  await expect(fact(dialog, page, 'База данных')).toContainText('Неизвестно');
  await expect(facts).not.toContainText('0 треков');
  await expect(facts).not.toContainText('0 Б');
  await expect(fact(dialog, page, 'Ожидают удаления файлов')).toHaveCount(0);
  await dialog.getByRole('button', { name: 'Отмена' }).click();
  await expect(dialog).toBeHidden();

  mode = 'error';
  await page.getByRole('button', { name: 'Действия со станцией Vanilla Dream Radio' }).click();
  await page.getByRole('menuitem', { name: 'Удалить', exact: true }).click();
  dialog = page.getByRole('dialog', { name: 'Удалить радио?' });
  await expect(dialog.locator('.state--error')).toContainText('Не удалось прочитать данные станции.');
  await expect(dialog.locator('.delete-preview__facts')).toHaveCount(0);

  mode = 'ok';
  await dialog.getByRole('button', { name: 'Повторить' }).click();
  await expect(dialog.locator('.delete-preview__facts')).toBeVisible();
  await expect(fact(dialog, page, 'Треков (активных)')).toContainText('120 треков');
  await dialog.getByRole('button', { name: 'Отмена' }).click();
  await expect(dialog).toBeHidden();
});

test('delete station preview ignores a late stale response from the previous open', async ({
  page,
}) => {
  let previewRequests = 0;
  let staleFulfilled = false;
  await page.route('**/api/admin/stations/vanilla-dream/delete-preview', async (route) => {
    previewRequests += 1;
    if (previewRequests === 1) {
      await new Promise((resolve) => setTimeout(resolve, 600));
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          name: 'Vanilla Dream Radio',
          slug: 'vanilla-dream',
          active_air: false,
          active_tracks: 111,
          tracks: 111,
          pending_delete_tracks: 0,
          pending_delete_bytes: 0,
          music_bytes: 111000,
          cover_bytes: 100,
          db_bytes: 50,
          total_bytes: 111150,
          backup_available: true,
          download_available: true,
          download_links: [],
        }),
      });
      staleFulfilled = true;
      return;
    }
    await route.continue();
  });

  await page.goto('/admin/all-stations');
  await page.getByRole('button', { name: 'Действия со станцией Vanilla Dream Radio' }).click();
  await page.getByRole('menuitem', { name: 'Удалить', exact: true }).click();
  let dialog = page.getByRole('dialog', { name: 'Удалить радио?' });
  await expect(dialog).toBeVisible();
  await expect.poll(() => previewRequests).toBe(1);
  await page.keyboard.press('Escape');
  await expect(dialog).toBeHidden();

  await page.getByRole('button', { name: 'Действия со станцией Vanilla Dream Radio' }).click();
  await page.getByRole('menuitem', { name: 'Удалить', exact: true }).click();
  dialog = page.getByRole('dialog', { name: 'Удалить радио?' });
  await expect(dialog.locator('.delete-preview__facts')).toBeVisible();
  await expect(fact(dialog, page, 'Треков (активных)')).toContainText('120 треков');
  await page.waitForTimeout(800);
  expect(staleFulfilled).toBe(true);
  await expect(fact(dialog, page, 'Треков (активных)')).toContainText('120 треков');
  await expect(dialog.locator('.delete-preview__facts')).not.toContainText('111 треков');
});

test('delete station incomplete, forbidden, tombstone and conflict errors stay honest and retryable', async ({
  page,
  request,
}) => {
  await addExtraStation(request, { slug: 'delete-me', name: 'Удаляемое радио' });
  let attempts = 0;
  await page.route('**/api/admin/stations/delete-me', async (route) => {
    if (route.request().method() !== 'DELETE') {
      await route.continue();
      return;
    }
    attempts += 1;
    if (attempts === 1) {
      await route.fulfill({
        status: 500,
        contentType: 'application/json',
        body: JSON.stringify({
          detail: {
            code: 'delete_incomplete',
            message: 'Не удалось полностью удалить станцию. Повторите попытку.',
            error_id: 'err_del_1',
            correlation_id: 'req_del_1',
            stage: 'files',
            repairable: true,
          },
        }),
      });
      return;
    }
    if (attempts === 2) {
      await route.fulfill({
        status: 403,
        contentType: 'application/json',
        body: JSON.stringify({
          detail: {
            code: 'owner_required',
            message: 'Действие доступно только владельцу платформы.',
          },
        }),
      });
      return;
    }
    if (attempts === 3) {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          ok: false,
          incomplete: true,
          tombstone: true,
          message: 'Станция ожидает повторного удаления.',
          error_id: 'err_tomb_1',
        }),
      });
      return;
    }
    await route.continue();
  });

  const dialog = await openStationDeleteDialog(page, 'Удаляемое радио');
  const confirm = dialog.getByLabel('Название станции для подтверждения');
  const deleteButton = dialog.getByRole('button', { name: 'Удалить навсегда' });
  await confirm.fill('Удаляемое радио');
  await expect(deleteButton).toBeEnabled();
  await deleteButton.click();

  const errorBlock = dialog.locator('.delete-preview__delete-error');
  await expect(errorBlock).toContainText('Не удалось полностью удалить станцию. Повторите попытку.');
  await expect(errorBlock).toContainText('err_del_1');
  await expect(errorBlock).toContainText('req_del_1');
  await expect(errorBlock).toContainText('Станция не удалена полностью');
  await expect(dialog).toBeVisible();
  await expect(dialog.getByRole('button', { name: 'Удалить навсегда' })).toBeEnabled();
  await expect(page.locator('.toast--success')).toHaveCount(0);
  await expect(page.locator('.station-row').filter({ hasText: 'Удаляемое радио' })).toHaveCount(1);

  await dialog.getByRole('button', { name: 'Удалить навсегда' }).click();
  await expect(errorBlock).toContainText('Действие доступно только владельцу платформы.');
  await expect(errorBlock).toContainText('удаление не выполнено');
  await expect(dialog).toBeVisible();
  await expect(page.locator('.toast--success')).toHaveCount(0);

  await dialog.getByRole('button', { name: 'Удалить навсегда' }).click();
  await expect(errorBlock).toContainText('Станция ожидает повторного удаления.');
  await expect(errorBlock).toContainText('err_tomb_1');
  await expect(dialog).toBeVisible();
  await expect(page.locator('.toast--success')).toHaveCount(0);

  // 409/tombstone заставляют перечитать preview и очистить подтверждение.
  await expect(confirm).toHaveValue('');
  await expect(dialog.locator('.delete-preview__facts')).toBeVisible();
  await confirm.fill('Удаляемое радио');
  await expect(deleteButton).toBeEnabled();
  await deleteButton.click();
  await expect(dialog).toBeHidden();
  await expect(page.locator('.toast--success').last()).toContainText('Радио удалено');
  await expect(page.locator('.station-row').filter({ hasText: 'Удаляемое радио' })).toHaveCount(0);
  expect(attempts).toBe(4);
});

test('delete station 409 refreshes preview and 404 is reported without success', async ({
  page,
  request,
}) => {
  await addExtraStation(request, { slug: 'conflict-radio', name: 'Конфликтное радио' });
  await addExtraStation(request, { slug: 'gone-radio', name: 'Исчезнувшее радио' });

  let previewRequests = 0;
  page.on('request', (req) => {
    if (req.url().endsWith('/conflict-radio/delete-preview')) previewRequests += 1;
  });
  let conflictAttempts = 0;
  await page.route('**/api/admin/stations/conflict-radio', async (route) => {
    if (route.request().method() !== 'DELETE') {
      await route.continue();
      return;
    }
    conflictAttempts += 1;
    if (conflictAttempts === 1) {
      await route.fulfill({
        status: 409,
        contentType: 'application/json',
        body: JSON.stringify({
          detail: {
            code: 'station_state_changed',
            message: 'Состояние станции изменилось. Проверьте данные и повторите.',
          },
        }),
      });
      return;
    }
    await route.continue();
  });

  const conflictDialog = await openStationDeleteDialog(page, 'Конфликтное радио');
  const conflictConfirm = conflictDialog.getByLabel('Название станции для подтверждения');
  await conflictConfirm.fill('Конфликтное радио');
  await conflictDialog.getByRole('button', { name: 'Удалить навсегда' }).click();
  await expect(conflictDialog.locator('.delete-preview__delete-error')).toContainText(
    'Состояние станции изменилось. Проверьте данные и повторите.',
  );
  await expect(conflictDialog.locator('.delete-preview__delete-error')).toContainText(
    'Состояние станции изменилось. Проверьте обновлённые данные',
  );
  await expect(conflictConfirm).toHaveValue('');
  await expect.poll(() => previewRequests).toBeGreaterThanOrEqual(2);
  await expect(conflictDialog.locator('.delete-preview__facts')).toBeVisible();
  await expect(page.locator('.toast--success')).toHaveCount(0);

  await conflictConfirm.fill('Конфликтное радио');
  await conflictDialog.getByRole('button', { name: 'Удалить навсегда' }).click();
  await expect(conflictDialog).toBeHidden();
  await expect(page.locator('.toast--success').last()).toContainText('Радио удалено');

  await page.route('**/api/admin/stations/gone-radio', async (route) => {
    if (route.request().method() !== 'DELETE') {
      await route.continue();
      return;
    }
    await route.fulfill({
      status: 404,
      contentType: 'application/json',
      body: JSON.stringify({
        detail: { code: 'station_not_found', message: 'Станция не найдена.' },
      }),
    });
  });
  const goneDialog = await openStationDeleteDialog(page, 'Исчезнувшее радио');
  await goneDialog.getByLabel('Название станции для подтверждения').fill('Исчезнувшее радио');
  await goneDialog.getByRole('button', { name: 'Удалить навсегда' }).click();
  const goneError = goneDialog.locator('.delete-preview__delete-error');
  await expect(goneError).toContainText('Станция не найдена.');
  await expect(goneError).toContainText('Станция не найдена или уже удалена');
  await expect(goneDialog).toBeVisible();
  await expect(goneDialog.locator('.delete-preview__facts')).toHaveCount(0);
  await expect(goneDialog.getByLabel('Название станции для подтверждения')).toBeDisabled();
  await expect(page.locator('.toast--success')).toHaveCount(0);
  await goneDialog.getByRole('button', { name: 'Отмена' }).click();
  await expect(goneDialog).toBeHidden();
});

test('track unlink error shows diagnostic and retries without stuck busy state', async ({
  page,
}) => {
  let attempts = 0;
  await page.route('**/api/admin/stations/vanilla-dream/tracks/t6', async (route) => {
    if (route.request().method() !== 'DELETE') {
      await route.continue();
      return;
    }
    attempts += 1;
    if (attempts === 1) {
      await route.fulfill({
        status: 500,
        contentType: 'application/json',
        body: JSON.stringify({
          detail: {
            code: 'unlink_failed',
            message: 'Не удалось удалить файл с диска: permission denied',
            error_id: 'err_unlink_1',
            correlation_id: 'req_unlink_1',
          },
        }),
      });
      return;
    }
    await route.continue();
  });

  const dialog = await openTrackDeleteDialog(page, 'Сирень в апреле');
  await dialog.getByRole('radio', { name: /Сейчас/ }).click();
  await dialog.getByRole('button', { name: 'Удалить' }).click();
  const error = dialog.locator('.delete-error');
  await expect(error).toContainText('Не удалось удалить трек');
  await expect(error).toContainText('Неизвестная ошибка');
  await expect(error).not.toContainText('permission denied');
  await expect(error).toContainText('err_unlink_1');
  await expect(error).toContainText('req_unlink_1');
  await expect(error).toContainText('Намерение удаления сохранено');
  await expect(page.locator('.toast--success')).toHaveCount(0);
  const retry = dialog.getByRole('button', { name: 'Повторить' });
  await expect(retry).toBeEnabled();
  await expect(retry).not.toHaveAttribute('aria-busy', 'true');
  await expect(page.locator('.track-table tbody tr')).toHaveCount(1);

  await retry.click();
  await expect(dialog).toBeHidden();
  await expect(page.locator('.toast--success').last()).toContainText('Удалён с диска');
  await expect(page.locator('.track-table tbody tr')).toHaveCount(0);
  expect(attempts).toBe(2);
});

test('bulk delete reports purged, pending, not found and current without double counting', async ({
  page,
  request,
}) => {
  await page.goto('/admin/stations/vanilla-dream/library');
  await expect(page.locator('.track-table tbody tr').first()).toBeVisible();
  await page.getByLabel('Выбрать трек Ночной трамвай').check();
  await page.getByLabel('Выбрать трек Сирень в апреле').check();
  await page.getByLabel('Выбрать трек Сиреневый дождь').check();
  await expect(page.locator('.bulk-bar__count')).toContainText('3');

  // Пока выбранные треки ждут подтверждения, один уже удалён другим запросом.
  const removed = await page.request.delete(`${BASE}${STATION}/tracks/t7`, {
    data: { mode: 'now' },
  });
  expect(removed.ok()).toBe(true);

  await page.locator('.bulk-bar').getByRole('button', { name: 'Удалить' }).click();
  const dialog = page.getByRole('dialog', { name: 'Удалить выбранные треки?' });
  await expect(dialog).toBeVisible();
  await expect(dialog.getByRole('radio', { name: /После завершения трека/ })).toHaveAttribute(
    'aria-checked',
    'true',
  );
  await dialog.getByRole('radio', { name: /Сейчас/ }).click();
  await dialog.getByRole('button', { name: 'Удалить (3)' }).click();

  const result = dialog.locator('.delete-result');
  await expect(result).toContainText('Часть файлов ожидает удаления');
  await expect(result).toContainText('Исключено из медиатеки2');
  await expect(result).toContainText('Удалено с диска1');
  await expect(result).toContainText('Ожидает удаления1');
  await expect(result).toContainText('Не найдено1');
  await expect(result).toContainText('Из них текущий трек в эфире1');
  await expect(result).toContainText('Причина: Трек ещё звучит в эфире');
  await expect(result).toContainText('Эфир переключён на следующий доступный трек');
  // Карты ответа показываются по каждому треку, а не общим fallback.
  const perTrack = result.locator('.delete-track-results__item');
  await expect(perTrack).toHaveCount(3);
  await expect(perTrack.filter({ hasText: 'Ночной трамвай' })).toContainText('Ожидает удаления');
  await expect(perTrack.filter({ hasText: 'Ночной трамвай' })).toContainText('Трек ещё звучит в эфире');
  await expect(perTrack.filter({ hasText: 'Сирень в апреле' })).toContainText('Удалён с диска');
  await expect(perTrack.filter({ hasText: 'Сиреневый дождь' })).toContainText('Не найден');
  const toast = page.locator('.toast--info').last();
  await expect(toast).toContainText('Удалено с диска: 1');
  await expect(toast).toContainText('Ожидает удаления: 1');
  await expect(toast).toContainText('Не найдено: 1');
  await expect(page.locator('.toast--success')).toHaveCount(0);

  await dialog.locator('.modal__footer').getByRole('button', { name: 'Закрыть' }).click();
  await expect(dialog).toBeHidden();
  await expect(page.locator('.track-table tbody tr').filter({ hasText: 'Ночной трамвай' })).toHaveCount(0);
  await expect(page.locator('.track-table tbody tr').filter({ hasText: 'Сирень в апреле' })).toHaveCount(0);
  await expect(page.locator('.track-table tbody tr').filter({ hasText: 'Сиреневый дождь' })).toHaveCount(0);
  expect((await (await page.request.get(`${BASE}${STATION}/tracks?limit=1`)).json()).total).toBe(117);
});

test('bulk delete error keeps selection and retries cleanly', async ({ page }) => {
  let attempts = 0;
  await page.route('**/api/admin/stations/vanilla-dream/tracks/bulk-delete', async (route) => {
    if (route.request().method() !== 'POST') {
      await route.continue();
      return;
    }
    attempts += 1;
    if (attempts === 1) {
      await route.fulfill({
        status: 500,
        contentType: 'application/json',
        body: JSON.stringify({
          detail: {
            code: 'unlink_failed',
            message: 'Не удалось удалить файл с диска: permission denied',
            error_id: 'err_bulk_1',
          },
        }),
      });
      return;
    }
    await route.continue();
  });

  await page.goto('/admin/stations/vanilla-dream/library');
  await expect(page.locator('.track-table tbody tr').first()).toBeVisible();
  await page.getByLabel('Выбрать трек Сирень в апреле').check();
  await page.locator('.bulk-bar').getByRole('button', { name: 'Удалить' }).click();
  const dialog = page.getByRole('dialog', { name: 'Удалить выбранные треки?' });
  await dialog.getByRole('radio', { name: /Сейчас/ }).click();
  await dialog.getByRole('button', { name: 'Удалить (1)' }).click();
  const error = dialog.locator('.delete-error');
  await expect(error).toContainText('Неизвестная ошибка');
  await expect(error).not.toContainText('permission denied');
  await expect(error).toContainText('err_bulk_1');
  await expect(error).toContainText('повторите попытку');
  await expect(dialog).toBeVisible();
  await expect(page.locator('.track-table tbody tr').filter({ hasText: 'Сирень в апреле' })).toHaveCount(1);
  await expect(page.locator('.toast--success')).toHaveCount(0);
  const retry = dialog.getByRole('button', { name: 'Повторить' });
  await expect(retry).toBeEnabled();
  await expect(retry).not.toHaveAttribute('aria-busy', 'true');

  await retry.click();
  const result = dialog.locator('.delete-result');
  await expect(result).toContainText('Треки удалены с диска');
  await expect(result).toContainText('Удалено с диска1');
  await expect(result).toContainText('Ожидает удаления0');
  await expect(page.locator('.toast--success').last()).toContainText('Удалено с диска: 1');
  await dialog.locator('.modal__footer').getByRole('button', { name: 'Закрыть' }).click();
  await expect(dialog).toBeHidden();
  await expect(page.locator('.track-table tbody tr').filter({ hasText: 'Сирень в апреле' })).toHaveCount(0);
  expect(attempts).toBe(2);
});

test('shared file delete reports successful exclusion without retry or disk-removal claim', async ({
  page,
  request,
}) => {
  await request.get(`${BASE}/api/mock/c?shared_delete=1`);
  const dialog = await openTrackDeleteDialog(page, 'Сирень в апреле');
  await dialog.getByRole('radio', { name: /Сейчас/ }).click();
  await dialog.getByRole('button', { name: 'Удалить' }).click();
  await expect(dialog).toBeHidden();
  const toast = page.locator('.toast--success').last();
  await expect(toast).toContainText('общий файл сохранён');
  await expect(toast).toContainText('используется другим треком');
  await expect(toast).not.toContainText('Удалён с диска');
  await expect(page.locator('.toast--error')).toHaveCount(0);
  await expect(page.locator('.track-table tbody tr').filter({ hasText: 'Сирень в апреле' })).toHaveCount(0);
  await expect(page.locator('.page-header__subtitle')).toContainText('119 треков');
});

test('station delete sends preview station_id/revision and refreshes on real 409', async ({
  page,
  request,
}) => {
  await addExtraStation(request, { slug: 'revision-radio', name: 'Ревизионное радио' });
  const deleteBodies: Array<Record<string, unknown>> = [];
  let previewRequests = 0;
  page.on('request', (req) => {
    if (req.url().endsWith('/revision-radio/delete-preview')) previewRequests += 1;
    if (req.method() === 'DELETE' && req.url().endsWith('/revision-radio')) {
      const body = req.postDataJSON() as Record<string, unknown> | null;
      if (body) deleteBodies.push(body);
    }
  });
  const dialog = await openStationDeleteDialog(page, 'Ревизионное радио');
  await expect.poll(() => previewRequests).toBeGreaterThanOrEqual(1);
  const confirm = dialog.getByLabel('Название станции для подтверждения');
  await confirm.fill('Ревизионное радио');

  // Другой администратор меняет станцию между preview и DELETE.
  const changed = await page.request.put(`${BASE}/api/admin/stations/revision-radio/config`, {
    data: { revision: 1, description: 'Изменено после preview' },
  });
  expect(changed.ok()).toBe(true);

  await dialog.getByRole('button', { name: 'Удалить навсегда' }).click();
  const error = dialog.locator('.delete-preview__delete-error');
  await expect(error).toContainText('Данные станции изменились');
  await expect(error).toContainText('Обновите подтверждение');
  await expect(confirm).toHaveValue('');
  await expect.poll(() => previewRequests).toBeGreaterThanOrEqual(2);
  await expect(dialog.locator('.delete-preview__facts')).toBeVisible();
  await expect(page.locator('.toast--success')).toHaveCount(0);
  await expect(page.locator('.station-row').filter({ hasText: 'Ревизионное радио' })).toHaveCount(1);
  expect(deleteBodies).toHaveLength(1);
  expect(deleteBodies[0]).toMatchObject({
    confirm_name: 'Ревизионное радио',
    station_id: expect.any(String),
    revision: 1,
  });

  await confirm.fill('Ревизионное радио');
  await dialog.getByRole('button', { name: 'Удалить навсегда' }).click();
  await expect(dialog).toBeHidden();
  await expect(page.locator('.toast--success').last()).toContainText('Радио удалено');
  expect(deleteBodies).toHaveLength(2);
  expect(deleteBodies[1]).toMatchObject({
    confirm_name: 'Ревизионное радио',
    station_id: deleteBodies[0].station_id,
    revision: 2,
  });
});

test('sync failure mode now refreshes library honestly and stop completes purge', async ({
  page,
  request,
}) => {
  await request.get(`${BASE}/api/mock/c?delete_sync_fail=1`);
  const dialog = await openTrackDeleteDialog(page, 'Ночной трамвай');
  await dialog.getByRole('radio', { name: /Сейчас/ }).click();
  await dialog.getByRole('button', { name: 'Удалить' }).click();

  const result = dialog.locator('.delete-result');
  await expect(result).toContainText('Ожидает удаления');
  await expect(result).toContainText(
    'Трек исключён из медиатеки, ожидает удаления после подтверждения движка',
  );
  await expect(result).toContainText('Движок ещё не подтвердил обновлённую очередь');
  await expect(result).not.toContainText('Удалён с диска');
  await expect(page.locator('.toast--success')).toHaveCount(0);
  // Библиотека и счётчики обновились, трек исключён из активных и очереди.
  await expect(page.locator('.page-header__subtitle')).toContainText('119 треков');
  await expect(
    page.locator('.track-table tbody tr').filter({ hasText: 'Ночной трамвай' }),
  ).toHaveCount(0);
  const active = (await (await page.request.get(`${BASE}${STATION}/tracks?limit=1`)).json()) as {
    total: number;
  };
  expect(active.total).toBe(119);
  const pendingLibrary = (await (
    await page.request.get(`${BASE}${STATION}/playlists/library`)
  ).json()) as { playlist: { pending_delete_count: number } };
  expect(pendingLibrary.playlist.pending_delete_count).toBe(1);
  const queue = (await (await page.request.get(`${BASE}${STATION}/queue`)).json()) as {
    items: Array<{ track: { id: string } }>;
  };
  expect(queue.items.every((item) => item.track.id !== 't1')).toBe(true);

  // Повтор после восстановления sync остаётся честным pending, не «удалён с диска».
  await request.get(`${BASE}/api/mock/c?delete_sync_fail=0`);
  const retry = dialog.getByRole('button', { name: 'Повторить' });
  await expect(retry).toBeEnabled();
  await expect(retry).not.toHaveAttribute('aria-busy', 'true');
  await retry.click();
  await expect(result).toContainText('Ожидает удаления');
  await expect(result).not.toContainText('Удалён с диска');
  await expect(page.locator('.toast--success')).toHaveCount(0);

  // Продуктовая остановка завершает отложенный purge по контракту B.
  const stopped = await page.request.post(`${BASE}/api/admin/station/stop`);
  expect(stopped.ok()).toBe(true);
  const purgedLibrary = (await (
    await page.request.get(`${BASE}${STATION}/playlists/library`)
  ).json()) as { playlist: { pending_delete_count: number; track_count: number } };
  expect(purgedLibrary.playlist.pending_delete_count).toBe(0);
  expect(purgedLibrary.playlist.track_count).toBe(119);
  await dialog.locator('.modal__footer').getByRole('button', { name: 'Закрыть' }).click();
  await expect(dialog).toBeHidden();
  await page.goto('/admin/stations/vanilla-dream/playlists/library');
  await expect(page.locator('.playlist-head__info')).toContainText('119 треков');
  await expect(page.locator('.playlist-head__info')).not.toContainText('ждут удаления');
});

test('bulk sync failure refresh shows per-track pending state and retry finishes purge', async ({
  page,
  request,
}) => {
  await request.get(`${BASE}/api/mock/c?delete_sync_fail=1`);
  await page.goto('/admin/stations/vanilla-dream/library');
  await expect(page.locator('.track-table tbody tr').first()).toBeVisible();
  await page.getByLabel('Выбрать трек Ночной трамвай').check();
  await page.getByLabel('Выбрать трек Сирень в апреле').check();
  await page.locator('.bulk-bar').getByRole('button', { name: 'Удалить' }).click();
  const dialog = page.getByRole('dialog', { name: 'Удалить выбранные треки?' });
  await dialog.getByRole('radio', { name: /Сейчас/ }).click();
  await dialog.getByRole('button', { name: 'Удалить (2)' }).click();

  const result = dialog.locator('.delete-result');
  await expect(result).toContainText('Файлы ожидают удаления');
  await expect(result).toContainText('Ожидает удаления2');
  const perTrack = result.locator('.delete-track-results__item');
  await expect(perTrack).toHaveCount(2);
  await expect(perTrack.filter({ hasText: 'Ночной трамвай' })).toContainText('Ожидает удаления');
  await expect(perTrack.filter({ hasText: 'Сирень в апреле' })).toContainText('Ожидает удаления');
  await expect(perTrack.filter({ hasText: 'Ночной трамвай' })).toContainText(
    'Движок ещё не подтвердил новую очередь',
  );
  const error = result.locator('.delete-error');
  await expect(error).toContainText('Очередь движка ещё не подтверждена');
  await expect(error).toContainText('Треки исключены из медиатеки и ожидают удаления после подтверждения движка');
  await expect(page.locator('.toast--success')).toHaveCount(0);
  await expect(page.locator('.page-header__subtitle')).toContainText('118 треков');
  const pendingLibrary = (await (
    await page.request.get(`${BASE}${STATION}/playlists/library`)
  ).json()) as { playlist: { pending_delete_count: number } };
  expect(pendingLibrary.playlist.pending_delete_count).toBe(2);

  await request.get(`${BASE}/api/mock/c?delete_sync_fail=0`);
  const retry = dialog.getByRole('button', { name: 'Повторить' });
  await expect(retry).toBeEnabled();
  await retry.click();
  await expect(result).toContainText('Часть файлов ожидает удаления');
  await expect(result).toContainText('Удалено с диска1');
  await expect(result).toContainText('Ожидает удаления1');
  await expect(result).not.toContainText('Треки удалены с диска');
  const purgedLibrary = (await (
    await page.request.get(`${BASE}${STATION}/playlists/library`)
  ).json()) as { playlist: { pending_delete_count: number; track_count: number } };
  expect(purgedLibrary.playlist.pending_delete_count).toBe(1);
  expect(purgedLibrary.playlist.track_count).toBe(118);
});

test('all stations count hides stale values, handles errors and invalidates after changes', async ({
  page,
  request,
}) => {
  await page.goto('/admin/all-stations');
  const row = page.locator('.station-row').filter({ hasText: 'Vanilla Dream Radio' });
  const metric = row.locator('.station-row__metric').first();
  await expect(metric).toContainText('120');

  let failCounts = true;
  await page.route('**/api/admin/stations/vanilla-dream/tracks**', async (route) => {
    const url = new URL(route.request().url());
    if (
      route.request().method() === 'GET' &&
      url.pathname === `${STATION}/tracks` &&
      url.searchParams.get('limit') === '1'
    ) {
      if (failCounts) {
        await route.fulfill({
          status: 503,
          contentType: 'application/json',
          body: JSON.stringify({
            detail: { code: 'count_failed', message: 'Счётчик временно недоступен.' },
          }),
        });
        return;
      }
    }
    await route.continue();
  });

  await page.evaluate(() => window.dispatchEvent(new Event('focus')));
  await expect(row.locator('.station-row__metric--unavailable')).toBeVisible();
  await expect(row.locator('.station-row__metric--unavailable')).toHaveAttribute(
    'aria-label',
    'Число треков недоступно',
  );
  await expect(metric).toHaveText('—');
  await expect(row.locator('.station-row__metric').first()).not.toContainText('0');

  // Возврат к свежим данным и удаление трека: старое число не показывается.
  failCounts = false;
  const removed = await page.request.delete(`${BASE}${STATION}/tracks/t6`, {
    data: { mode: 'now' },
  });
  expect(removed.ok()).toBe(true);
  await page.unroute('**/api/admin/stations/vanilla-dream/tracks**');

  let delayed = 0;
  await page.route('**/api/admin/stations/vanilla-dream/tracks**', async (route) => {
    const url = new URL(route.request().url());
    if (
      route.request().method() === 'GET' &&
      url.pathname === `${STATION}/tracks` &&
      url.searchParams.get('limit') === '1'
    ) {
      delayed += 1;
      if (delayed === 1) {
        await new Promise((resolve) => setTimeout(resolve, 500));
        await route.fulfill({
          status: 200,
          contentType: 'application/json',
          body: JSON.stringify({ items: [], total: 150, library: { count: 150, bytes: 1 } }),
        });
        return;
      }
    }
    await route.continue();
  });
  await page.evaluate(() => window.dispatchEvent(new Event('focus')));
  await expect(row.locator('.station-row__metric--loading')).toBeVisible();
  await expect(row.locator('.station-row__metric').first()).not.toContainText('120');
  await expect.poll(() => delayed).toBe(1);
  // Повторное обновление до ответа первого запроса отменяет устаревший ответ.
  await page.evaluate(() => window.dispatchEvent(new Event('focus')));
  await expect(row.locator('.station-row__metric').first()).toContainText('119');
  await page.waitForTimeout(700);
  await expect(row.locator('.station-row__metric').first()).toContainText('119');
  await expect(row).not.toContainText('150');
});

test('stale library response does not resurrect a deleted track', async ({ page, request }) => {
  await page.goto('/admin/stations/vanilla-dream/library');
  await expect(page.locator('.track-table tbody tr').first()).toBeVisible();
  const staleBody = await (
    await page.request.get(`${BASE}${STATION}/tracks?limit=50&offset=0&sort=created&order=desc`)
  ).text();
  expect(staleBody).toContain('Сирень в апреле');

  let interceptArmed = false;
  let intercepted = 0;
  await page.route('**/api/admin/stations/vanilla-dream/tracks**', async (route) => {
    const url = new URL(route.request().url());
    if (
      !interceptArmed ||
      route.request().method() !== 'GET' ||
      url.pathname !== `${STATION}/tracks` ||
      url.searchParams.get('limit') !== '50'
    ) {
      await route.continue();
      return;
    }
    intercepted += 1;
    if (intercepted === 1) {
      await new Promise((resolve) => setTimeout(resolve, 600));
      try {
        await route.fulfill({
          status: 200,
          contentType: 'application/json',
          body: staleBody,
        });
      } catch {
        /* запрос уже отменён более свежей загрузкой */
      }
      return;
    }
    await route.continue();
  });

  const row = page.locator('.track-table tbody tr').filter({ hasText: 'Сирень в апреле' });
  await expect(row).toHaveCount(1);
  await row.locator('.menu .icon-btn').click();
  await page.getByRole('menuitem', { name: 'Удалить из медиатеки' }).click();
  const dialog = page.getByRole('dialog', { name: 'Удалить трек из медиатеки?' });
  interceptArmed = true;
  await dialog.getByRole('radio', { name: /Сейчас/ }).click();
  await dialog.getByRole('button', { name: 'Удалить' }).click();
  await expect(dialog).toBeHidden({ timeout: 10_000 });
  await expect.poll(() => intercepted).toBeGreaterThanOrEqual(1);
  // Ручное обновление запускает более свежий запрос; поздний старый ответ не возвращает трек.
  await page.getByRole('button', { name: 'Обновить список' }).click();
  await page.waitForTimeout(800);
  await expect(
    page.locator('.track-table tbody tr').filter({ hasText: 'Сирень в апреле' }),
  ).toHaveCount(0);
});

test('delete dialogs have no horizontal overflow at desktop and mobile sizes with screenshots', async ({
  page,
  request,
}) => {
  const errors: string[] = [];
  page.on('pageerror', (error) => errors.push(error.message));
  page.on('console', (message) => {
    if (message.type() === 'error') errors.push(message.text());
  });

  for (const viewport of [
    { width: 1366, height: 768 },
    { width: 1920, height: 1080 },
    { width: 390, height: 844 },
    { width: 320, height: 700 },
  ]) {
    await page.setViewportSize(viewport);
    await request.get(`${BASE}/api/mock/reset`);
    const dialog = await openTrackDeleteDialog(page, 'Ночной трамвай');
    await dialog.getByRole('button', { name: 'Удалить' }).click();
    const result = dialog.locator('.delete-result');
    await expect(result).toContainText('Ожидает удаления');
    await expect(result).toContainText('Причина: Файл удалится после завершения текущего трека');
    const trackOverflow = await page.evaluate(
      () => document.documentElement.scrollWidth - window.innerWidth,
    );
    expect(trackOverflow, `track dialog at ${viewport.width}`).toBeLessThanOrEqual(1);
    const trackPanel = await dialog.evaluate((element) => ({
      left: element.getBoundingClientRect().left,
      right: element.getBoundingClientRect().right,
      scroll: element.scrollWidth - element.clientWidth,
    }));
    expect(trackPanel.left).toBeGreaterThanOrEqual(0);
    expect(trackPanel.right).toBeLessThanOrEqual(viewport.width + 1);
    expect(trackPanel.scroll).toBeLessThanOrEqual(1);
    await page.screenshot({
      path: `${SHOT_DIR}/track-pending-${viewport.width}.png`,
      fullPage: false,
    });
    await dialog.locator('.modal__footer').getByRole('button', { name: 'Закрыть' }).click();
    await expect(dialog).toBeHidden();

    await page.goto('/admin/all-stations');
    await page.getByRole('button', { name: 'Действия со станцией Vanilla Dream Radio' }).click();
    await page.getByRole('menuitem', { name: 'Удалить', exact: true }).click();
    const stationDialog = page.getByRole('dialog', { name: 'Удалить радио?' });
    await expect(stationDialog.locator('.delete-preview__facts')).toBeVisible();
    await expect(fact(stationDialog, page, 'Треков (активных)')).toContainText('119 треков');
    await expect(fact(stationDialog, page, 'Ожидают удаления файлов')).toContainText('1 трек');
    const previewOverflow = await page.evaluate(
      () => document.documentElement.scrollWidth - window.innerWidth,
    );
    expect(previewOverflow, `station dialog at ${viewport.width}`).toBeLessThanOrEqual(1);
    const previewPanel = await stationDialog.evaluate((element) => ({
      left: element.getBoundingClientRect().left,
      right: element.getBoundingClientRect().right,
      scroll: element.scrollWidth - element.clientWidth,
    }));
    expect(previewPanel.left).toBeGreaterThanOrEqual(0);
    expect(previewPanel.right).toBeLessThanOrEqual(viewport.width + 1);
    expect(previewPanel.scroll).toBeLessThanOrEqual(1);
    await page.screenshot({
      path: `${SHOT_DIR}/station-preview-${viewport.width}.png`,
      fullPage: false,
    });
    await page.keyboard.press('Escape');
    await expect(stationDialog).toBeHidden();
  }
  expect(errors).toEqual([]);
});
