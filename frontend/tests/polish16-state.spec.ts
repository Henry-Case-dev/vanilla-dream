import { expect, test } from '@playwright/test';
import type { APIRequestContext, Page } from '@playwright/test';

const BASE = process.env.PW_STATE_BASE || 'http://127.0.0.1:4199';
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

function operationPayload(requested: Record<string, unknown>, phase: string, extra: Record<string, unknown> = {}) {
  return {
    operation_id: requested.operation_id,
    kind: requested.kind ?? 'start',
    phase,
    desired: requested.desired ?? 'playing',
    playlist_id: requested.playlist_id ?? null,
    playlist_mode: requested.playlist_mode ?? null,
    restart: Boolean(requested.restart),
    started_from_stopped: Boolean(requested.started_from_stopped),
    accepted_revision: 5,
    required_applied_revision: 5,
    result_revision: null,
    outcome: null,
    created_at: '2026-12-16T02:50:06+00:00',
    updated_at: '2026-12-16T02:50:06+00:00',
    completed_at: null,
    error: null,
    superseded_by: null,
    ...extra,
  };
}

test.beforeEach(async ({ context, request }) => {
  await request.get(`${BASE}/api/mock/reset`);
  await context.clearCookies();
  await context.addCookies([{ name: 'mock_session', value: '1', url: BASE }]);
});

test('sequential cold starts: preparing_queue without errors, confirmed on_air, stop/start new operations', async ({
  page,
  request,
}) => {
  const errors = collectErrors(page);
  const startOperationIds: string[] = [];
  const stopOperations: string[] = [];
  page.on('request', (req) => {
    if (req.method() !== 'POST') return;
    const path = new URL(req.url()).pathname;
    try {
      const body = JSON.parse(req.postData() || '{}') as Record<string, unknown>;
      if (path.endsWith('/station/start') && typeof body.operation_id === 'string') {
        startOperationIds.push(body.operation_id);
      }
      if (path.endsWith('/station/stop') && typeof body.operation_id === 'string') {
        stopOperations.push(body.operation_id);
      }
    } catch {
      /* non-json */
    }
  });

  await mock(request, '/api/mock/station?desired=stopped');
  await page.goto('/admin/stations/vanilla-dream');
  const main = page.locator('[data-testid="broadcast-main-action"]');
  const kind = page.locator('[data-broadcast-kind]');
  const onboarding = page.locator('.first-broadcast');
  await expect(main).toHaveText('Запустить эфир');

  for (let cycle = 0; cycle < 3; cycle += 1) {
    if (cycle > 0) {
      await mock(request, '/api/mock/station?desired=stopped');
    }
    await main.click();
    await expect(kind).toHaveAttribute('data-broadcast-kind', 'starting', { timeout: 5000 });
    await expect(main).toHaveText('Запускается…');
    await expect(page.locator('.toast--error')).toHaveCount(0);
    await expect(page.locator('.broadcast-action__error')).toHaveCount(0);
    await expect(kind).toHaveAttribute('data-broadcast-kind', 'on_air', { timeout: 8000 });
    await expect(main).toHaveText('Остановить эфир');
    await expect(page.locator('.toast--error')).toHaveCount(0);
    await expect(page.locator('.broadcast-action__error')).toHaveCount(0);
    if (await onboarding.count()) {
      await expect(onboarding).not.toContainText('Не удалось запустить эфир');
    }

    await main.click();
    await expect(main).toHaveText('Запустить эфир', { timeout: 5000 });
    await expect(page.locator('.toast--error')).toHaveCount(0);
  }
  expect(new Set(startOperationIds).size).toBe(3);
  expect(new Set(stopOperations).size).toBe(3);
  expect(errors).toEqual([]);
});

test('real failure is failed with safe id and retry, onboarding never shows success with error; success clears stale errors only', async ({
  page,
  request,
}) => {
  const errors = collectErrors(page);
  await mock(request, '/api/mock/station?desired=stopped');
  // Give the onboarding block to the station (owner/new account path).
  await page.goto('/admin/stations/vanilla-dream');
  await page.evaluate(() => {
    const stationId = 'st_vanilladream';
    localStorage.setItem(
      `vd.onboarding.v1:station:acc_owner:${encodeURIComponent(stationId)}`,
      JSON.stringify({ status: 'active' }),
    );
    localStorage.setItem(
      'vd.onboarding.v1:account:acc_owner',
      JSON.stringify({ status: 'active' }),
    );
  });
  await page.reload();
  const main = page.locator('[data-testid="broadcast-main-action"]');
  const onboarding = page.locator('.first-broadcast');
  const kind = page.locator('[data-broadcast-kind]');

  let failOnce = true;
  page.on('request', (req) => {
    void req;
  });
  await page.route('**/api/admin/stations/vanilla-dream/station/start', async (route) => {
    if (!failOnce) {
      await route.continue();
      return;
    }
    failOnce = false;
    await route.fulfill({
      status: 502,
      contentType: 'application/json',
      body: JSON.stringify({
        detail: {
          code: 'engine_start_failed',
          message: 'Не удалось запустить движок. Проверьте службу и журнал.',
          error_id: 'err_start_real',
          correlation_id: 'req_start_real',
        },
      }),
    });
  });
  await main.click();
  // Одна ошибка — один постоянный inline-блок у действия, без дубля в hero,
  // onboarding и toast.
  const actionError = page.locator('.broadcast-action__error');
  await expect(actionError).toContainText('Не удалось запустить движок');
  await expect(actionError).toContainText('err_start_real / req_start_real');
  await expect(page.locator('.np-hero__error')).toHaveCount(0);
  await expect(page.locator('.toast--error')).toHaveCount(0);
  await expect(onboarding).not.toContainText('Не удалось запустить движок');
  await expect(onboarding).not.toContainText('err_start_real');
  await expect(kind).toHaveAttribute('data-broadcast-kind', 'stopped');
  await expect(onboarding).not.toContainText('Ваше радио в эфире');
  await page.unroute('**/api/admin/stations/vanilla-dream/station/start');

  // Retry: a new operation succeeds and clears the stale error/toast; onboarding
  // then shows the confirmed success, never both success and error.
  await main.click();
  await expect(kind).toHaveAttribute('data-broadcast-kind', 'on_air', { timeout: 8000 });
  await expect(page.locator('.broadcast-action__error')).toHaveCount(0);
  await expect(page.locator('.toast--error')).toHaveCount(0);
  await expect(onboarding).toContainText('Ваше радио в эфире');
  await expect(onboarding).not.toContainText('Не удалось запустить эфир');
  expect(errors).toEqual([]);
});

test('delayed ACK and timeout boundary: unknown instead of false error, late confirmation clears wait', async ({
  page,
  request,
}) => {
  const errors = collectErrors(page);
  await mock(request, '/api/mock/station?desired=stopped');
  await page.goto('/admin/stations/vanilla-dream');
  const main = page.locator('[data-testid="broadcast-main-action"]');
  const kind = page.locator('[data-broadcast-kind]');

  let startBody: Record<string, unknown> = {};
  await page.route('**/api/admin/stations/vanilla-dream/station/start', async (route) => {
    startBody = JSON.parse(route.request().postData() || '{}') as Record<string, unknown>;
    const op = operationPayload(startBody, 'preparing_queue', { kind: 'start' });
    await mock(
      request,
      '/api/mock/station?desired=playing&status=starting&reason=engine_starting&bump=1',
    );
    await request.get(
      `${BASE}/api/mock/operation?kind=start&phase=preparing_queue&id=${encodeURIComponent(op.operation_id)}&bump=1`,
      { headers: COOKIE },
    );
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        ok: true,
        desired: 'playing',
        state: 'starting',
        status: 'starting',
        reason: 'engine_starting',
        engine_synced: false,
        engine_sync: { acknowledged: false, application: 'pending' },
        operation_id: op.operation_id,
        phase: 'preparing_queue',
        active_operation: op,
        last_operation: op,
        state_revision: 5,
        applied_revision: 5,
        server_time: new Date().toISOString(),
      }),
    });
  });
  await main.click();
  await expect(kind).toHaveAttribute('data-broadcast-kind', 'starting');
  await expect(main).toHaveText('Запускается…');
  // Cross the confirmation timeout without any false error/toast.
  await page.waitForTimeout(21_000);
  await expect(kind).toHaveAttribute('data-broadcast-kind', 'unknown');
  await expect(main).toHaveText('Состояние уточняется');
  await expect(page.locator('.broadcast-action__error')).toHaveCount(0);
  await expect(page.locator('.toast--error')).toHaveCount(0);
  const refresh = page.locator('.broadcast-action').getByRole('button', { name: 'Обновить' });
  await expect(refresh).toBeVisible();
  await page.unroute('**/api/admin/stations/vanilla-dream/station/start');

  // Server finishes the same operation and reports the real track/on_air.
  await mock(request, '/api/mock/station?status=on_air&reason=playing&bump=1');
  await mock(
    request,
    `/api/mock/operation?kind=start&phase=confirmed&outcome=on_air&id=${encodeURIComponent(String(startBody.operation_id))}&bump=1`,
  );
  // Polling/reconcile resolves the unknown operation to the real success.
  await expect(kind).toHaveAttribute('data-broadcast-kind', 'on_air', { timeout: 8000 });
  await expect(main).toHaveText('Остановить эфир');
  await expect(page.locator('.toast--error')).toHaveCount(0);
  expect(errors).toEqual([]);
});

test('lost start response becomes unknown, reconciles by operation id and never duplicates the request', async ({
  page,
  request,
}) => {
  const errors = collectErrors(page);
  await mock(request, '/api/mock/station?desired=stopped');
  const startRequests: Array<{ operation_id?: string }> = [];
  await page.route('**/api/admin/stations/vanilla-dream/station/start', async (route) => {
    const body = JSON.parse(route.request().postData() || '{}') as { operation_id?: string };
    startRequests.push(body);
    // The server accepts and changes state, but the response is lost.
    await route.fetch();
    await route.abort();
  });
  await page.goto('/admin/stations/vanilla-dream');
  const main = page.locator('[data-testid="broadcast-main-action"]');
  const kind = page.locator('[data-broadcast-kind]');
  await main.click();
  await expect(kind).toHaveAttribute('data-broadcast-kind', 'unknown', { timeout: 5000 });
  await expect(page.locator('.toast--error')).toHaveCount(0);
  expect(startRequests).toHaveLength(1);
  expect(startRequests[0].operation_id).toMatch(/^op_/);

  // The accepted mock operation still completes from the real server snapshot.
  await expect(kind).toHaveAttribute('data-broadcast-kind', 'on_air', { timeout: 8000 });
  await expect(main).toHaveText('Остановить эфир');
  expect(startRequests).toHaveLength(1);
  await expect(page.locator('.toast--error')).toHaveCount(0);
  expect(errors).toEqual([]);
});

test('auto recovery keeps recovering without final error and confirms clearing old broadcast toast and error', async ({
  page,
  request,
}) => {
  const errors = collectErrors(page);
  await mock(request, '/api/mock/station?desired=stopped');
  // Make onboarding visible for this station in this account.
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
  const onboarding = page.locator('.first-broadcast');

  // First start fails with a safe error and toast.
  let startCount = 0;
  await page.route('**/api/admin/stations/vanilla-dream/station/start', async (route) => {
    startCount += 1;
    if (startCount === 1) {
      await route.fulfill({
        status: 502,
        contentType: 'application/json',
        body: JSON.stringify({
          detail: {
            code: 'engine_start_failed',
            message: 'Не удалось запустить движок. Проверьте службу и журнал.',
            error_id: 'err_recover_1',
          },
        }),
      });
      return;
    }
    const body = JSON.parse(route.request().postData() || '{}') as Record<string, unknown>;
    const op = operationPayload(body, 'recovering', { kind: 'start' });
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        ok: true,
        desired: 'playing',
        state: 'starting',
        status: 'starting',
        reason: 'engine_starting',
        engine_synced: false,
        engine_sync: { acknowledged: false, application: 'pending' },
        operation_id: op.operation_id,
        phase: 'recovering',
        active_operation: op,
        last_operation: op,
      }),
    });
  });
  const main = page.locator('[data-testid="broadcast-main-action"]');
  await main.click();
  const recoveryActionError = page.locator('.broadcast-action__error');
  await expect(recoveryActionError).toContainText('Не удалось запустить движок');
  await expect(recoveryActionError).toContainText('err_recover_1');
  await expect(page.locator('.np-hero__error')).toHaveCount(0);
  await expect(page.locator('.toast--error')).toHaveCount(0);
  await expect(onboarding).not.toContainText('Не удалось запустить движок');
  await expect(onboarding).not.toContainText('Ваше радио в эфире');
  await page.unroute('**/api/admin/stations/vanilla-dream/station/start');

  // Auto recovery: server reports error status but an active recovering op.
  await mock(request, '/api/mock/operation?kind=start&phase=recovering&id=op_recover_active');
  await mock(request, '/api/mock/station?desired=playing&status=starting&reason=engine_starting&bump=1');
  await main.click();
  await expect(page.locator('.toast--error')).toHaveCount(0);
  await expect(page.locator('.broadcast-action__error')).toHaveCount(0);
  await expect(page.locator('[data-broadcast-kind]')).toHaveAttribute(
    'data-broadcast-kind',
    'starting',
  );
  // A transient error status under a recovering operation is not a final error.
  await mock(request, '/api/mock/station?status=error&reason=engine_sync_failed&bump=1');
  await page.reload();
  await expect(page.locator('.broadcast-action__error')).toHaveCount(0);
  await expect(onboarding).not.toContainText('Не удалось запустить эфир');
  await expect(page.locator('[data-broadcast-kind]')).toHaveAttribute(
    'data-broadcast-kind',
    'starting',
  );

  // Recovery confirms from the real on-air fact and clears stale error/toast.
  await mock(request, '/api/mock/operation?kind=start&phase=confirmed&outcome=on_air&id=op_recover_active');
  await mock(request, '/api/mock/station?status=on_air&reason=playing&bump=1');
  await page.reload();
  await expect(page.locator('[data-broadcast-kind]')).toHaveAttribute(
    'data-broadcast-kind',
    'on_air',
    { timeout: 8000 },
  );
  await expect(page.locator('.toast--error')).toHaveCount(0);
  await expect(page.locator('.broadcast-action__error')).toHaveCount(0);
  await expect(onboarding).toContainText('Ваше радио в эфире');
  await expect(onboarding).not.toContainText('Не удалось запустить эфир');
  expect(errors).toEqual([]);
});

test('confirmed broadcast cleanup removes only its own error/toast, never an unrelated active source error', async ({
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
          error_id: 'err_source_keep',
          correlation_id: 'req_source_keep',
        },
      }),
    }),
  );
  await page.locator('.source-control').getByRole('button', { name: 'Автоматически' }).click();
  // Source-ошибка живёт в одном постоянном inline-блоке SourceControl, без
  // дубля в BroadcastAction, hero и toast.
  const sourceError = page.locator('.source-control__error');
  await expect(sourceError).toContainText('Движок не подтвердил изменение очереди');
  await expect(sourceError).toContainText('err_source_keep');
  await expect(sourceError).toContainText('req_source_keep');
  await expect(page.locator('.broadcast-action__error')).toHaveCount(0);
  await expect(page.locator('.np-hero__error')).toHaveCount(0);
  await expect(page.locator('.toast--error')).toHaveCount(0);
  await page.unroute('**/api/admin/stations/vanilla-dream/station/mode');

  // A confirmed stop/start cycle cleans its own broadcast state but keeps the
  // unrelated active source error.
  const main = page.locator('[data-testid="broadcast-main-action"]');
  await main.click(); // stop
  await expect(main).toHaveText('Запустить эфир', { timeout: 8000 });
  await expect(sourceError).toContainText('Движок не подтвердил изменение очереди');
  await expect(sourceError).toContainText('err_source_keep');

  await main.click(); // start
  await expect(page.locator('[data-broadcast-kind]')).toHaveAttribute(
    'data-broadcast-kind',
    'on_air',
    { timeout: 8000 },
  );
  await expect(sourceError).toContainText('Движок не подтвердил изменение очереди');
  await expect(sourceError).toContainText('err_source_keep');
  await expect(sourceError).toContainText('req_source_keep');
  await expect(page.locator('.broadcast-action__error')).toHaveCount(0);
  await expect(page.locator('.toast--error')).toHaveCount(0);
  expect(errors).toEqual([]);
});

test('overview, onboarding, playlist, player bar, all stations and public player share one state', async ({
  page,
  request,
}) => {
  const errors = collectErrors(page);
  await mock(request, '/api/mock/station?desired=playing&status=starting&reason=engine_starting&bump=1');
  await mock(request, '/api/mock/operation?kind=start&phase=preparing_queue&id=op_shared_prepare');

  await page.goto('/admin/stations/vanilla-dream/playlists/p1');
  await expect(page.locator('.playlist-awaiting-marker')).toContainText('Эфир запускается');
  await expect(page.locator('.player-bar .pb-air__text')).toContainText('Запуск');

  await page.goto('/admin/all-stations');
  await expect(page.locator('.station-row__status').first()).toContainText('Запуск');
  await expect(page.locator('.station-row__status').first()).not.toContainText('В эфире');

  await page.goto('/vanilla-dream/');
  await expect(page.locator('.public')).toBeVisible();
  await expect(page.locator('.public')).not.toContainText('op_shared_prepare');
  await expect(page.locator('.public')).not.toContainText('engine_sync_failed');

  await mock(request, '/api/mock/operation?kind=start&phase=confirmed&outcome=on_air&id=op_shared_prepare');
  await mock(request, '/api/mock/station?status=on_air&reason=playing&bump=1');
  await page.goto('/admin/stations/vanilla-dream/playlists/p1');
  await expect(page.locator('.playlist-live-marker')).toContainText('В эфире');
  await expect(page.locator('.player-bar .pb-air__text')).toContainText('В эфире');
  await page.goto('/admin/all-stations');
  await expect(page.locator('.station-row__status').first()).toContainText('В эфире');
  await page.goto('/vanilla-dream/');
  await expect(page.locator('.public')).toContainText('В эфире', { timeout: 8000 });
  expect(errors).toEqual([]);
});

test('two tabs and station switch: stale operation responses are discarded and stop wins', async ({
  page,
  context,
  request,
}) => {
  await mock(request, '/api/mock/station?desired=stopped');
  await page.goto('/admin/stations/vanilla-dream');
  const second = await context.newPage();
  await second.goto('/admin/stations/vanilla-dream');
  const mainA = page.locator('[data-testid="broadcast-main-action"]');
  const mainB = second.locator('[data-testid="broadcast-main-action"]');
  await expect(mainA).toHaveText('Запустить эфир');
  await expect(mainB).toHaveText('Запустить эфир');

  await page.route('**/api/admin/stations/vanilla-dream/station/start', async (route) => {
    const body = JSON.parse(route.request().postData() || '{}') as Record<string, unknown>;
    const op = operationPayload(body, 'preparing_queue', { kind: 'start' });
    await mock(request, '/api/mock/station?desired=playing&status=starting&reason=engine_starting&bump=1');
    await request.get(
      `${BASE}/api/mock/operation?kind=start&phase=preparing_queue&id=${encodeURIComponent(op.operation_id)}&bump=1`,
      { headers: COOKIE },
    );
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        ok: true,
        desired: 'playing',
        state: 'starting',
        status: 'starting',
        reason: 'engine_starting',
        operation_id: op.operation_id,
        phase: 'preparing_queue',
        active_operation: op,
        last_operation: op,
      }),
    });
  });
  await mainA.click();
  await expect(page.locator('[data-broadcast-kind]')).toHaveAttribute(
    'data-broadcast-kind',
    'starting',
  );
  await expect(mainB).toHaveText('Запускается…', { timeout: 8000 });
  await second.getByRole('button', { name: 'Остановить запуск' }).click();
  await expect(mainB).toHaveText('Запустить эфир', { timeout: 8000 });
  await expect(page.locator('[data-broadcast-kind]')).toHaveAttribute(
    'data-broadcast-kind',
    'stopped',
    { timeout: 8000 },
  );
  await expect(page.locator('.toast--error')).toHaveCount(0);
  await second.close();
});

test('already_active after failed B: own confirmed no-op, info without stale error or foreign operation', async ({
  page,
  request,
}) => {
  const errors = collectErrors(page);
  await mock(request, '/api/mock/station?desired=playing&status=on_air&reason=playing&bump=1');

  // First make playlist B fail with a broadcast-scoped error (engine refusal).
  await page.route('**/api/admin/stations/vanilla-dream/playlists/p3/play', (route) =>
    route.fulfill({
      status: 502,
      contentType: 'application/json',
      body: JSON.stringify({
        detail: {
          code: 'engine_sync_failed',
          message: 'Движок не принял подготовленную очередь.',
          error_id: 'err_b_failed',
          correlation_id: 'req_b_failed',
        },
      }),
    }),
  );
  // Active source A (p1) is visibly retryable so the already-active playlist
  // play action is reachable, while B's error stays in the same SPA session.
  await mock(request, '/api/mock/station?status=no_music&reason=playback_stalled&bump=1');
  await page.goto('/admin/stations/vanilla-dream/playlists/p3');
  const playB = page.locator('[data-testid="playlist-broadcast-main"]');
  await expect(playB).toHaveText('Включить в эфир');
  await playB.click();
  const actionError = page.locator('.playlist-action-error');
  await expect(actionError).toContainText('Движок не принял подготовленную очередь');
  await expect(actionError).toContainText('err_b_failed');
  await expect(page.locator('.toast--error')).toHaveCount(0);
  await page.unroute('**/api/admin/stations/vanilla-dream/playlists/p3/play');

  let requestedOperationId = '';
  let productionBody: Record<string, unknown> | null = null;
  await page.route('**/api/admin/stations/vanilla-dream/playlists/p1/play', async (route) => {
    const post = JSON.parse(route.request().postData() || '{}') as { operation_id?: string };
    requestedOperationId = post.operation_id ?? '';
    const response = await route.fetch();
    productionBody = (await response.json()) as Record<string, unknown>;
    // Simulate a legacy/misbehaving backend that still echoes failed B's
    // operation fields on an already_active response. The response itself is
    // the real mock production shape, kept for assertions below.
    const stale = {
      ...(productionBody.operation as Record<string, unknown>),
      operation_id: 'op_failed_b',
      phase: 'failed',
      error: {
        code: 'engine_sync_failed',
        message: 'Движок не принял подготовленную очередь.',
        retryable: true,
        error_id: 'err_b_failed',
        correlation_id: 'req_b_failed',
      },
    };
    await route.fulfill({
      response,
      json: {
        ...productionBody,
        operation_id: 'op_failed_b',
        phase: 'failed',
        operation: stale,
        last_operation: stale,
      },
    });
  });

  await page.getByRole('link', { name: 'Ночной сиреневый' }).first().click();
  await expect(page).toHaveURL(/\/playlists\/p1$/);
  const main = page.locator('[data-testid="playlist-broadcast-main"]');
  await expect(main).toHaveText('Повторить запуск');
  await expect(actionError).toContainText('err_b_failed');
  await main.click();

  await expect(page.locator('.toast--info').last()).toContainText(
    'Плейлист уже является источником эфира',
  );
  // B's state/error is not mixed into the new already-active command.
  await expect(page.locator('.playlist-action-error')).toHaveCount(0);
  await expect(page.locator('.toast--error')).toHaveCount(0);
  await expect(main).not.toContainText('Ошибка');

  // Mock already_active matches production semantics for the request's own
  // confirmed no-op operation.
  expect(requestedOperationId).toMatch(/^op_/);
  expect(productionBody).not.toBeNull();
  expect(productionBody!.status).toBe('already_active');
  expect(productionBody!.engine_synced).toBe(false);
  expect(productionBody!.application).toBe('already_active');
  expect(productionBody!.operation_id).toBe(requestedOperationId);
  expect(productionBody!.phase).toBe('confirmed');
  const productionOperation = productionBody!.operation as Record<string, unknown>;
  expect(productionOperation.operation_id).toBe(requestedOperationId);
  expect(productionOperation.phase).toBe('confirmed');
  expect(productionOperation.outcome).toBe('already_active');
  expect(productionOperation.error).toBeNull();
  expect(errors).toEqual([]);
});

test('raw error status with active recovering/preparing operation stays non-final on every surface', async ({
  page,
  request,
}) => {
  const errors = collectErrors(page);
  await mock(request, '/api/mock/station?desired=playing&status=error&reason=engine_sync_failed&bump=1');
  await mock(request, '/api/mock/operation?kind=start&phase=recovering&id=op_recover_view&bump=1');

  await page.goto('/admin/stations/vanilla-dream');
  await expect(page.locator('.page-header__status .status-pill')).toContainText(
    'Эфир восстанавливается',
  );
  await expect(page.locator('.page-header__status')).not.toContainText('Ошибка эфира');
  await expect(page.locator('[data-testid="broadcast-main-action"]')).toContainText(
    'Восстанавливается',
  );
  await expect(page.locator('.broadcast-action__error')).toHaveCount(0);

  await page.goto('/admin/stations/vanilla-dream/playlists/p1');
  await expect(page.locator('.playlist-awaiting-marker')).toContainText('Эфир запускается');
  await expect(page.locator('.playlist-error-marker')).toHaveCount(0);
  await expect(page.locator('.playlist-action-error')).toHaveCount(0);
  await expect(page.locator('.player-bar .pb-air__text')).toContainText('Восстановление');

  await page.goto('/admin/all-stations');
  const rowStatus = page.locator('.station-row__status').first();
  await expect(rowStatus).toContainText('Восстановление');
  await expect(rowStatus).not.toContainText('Ошибка');

  await page.goto('/vanilla-dream/');
  await expect(page.locator('.public')).toBeVisible();
  await expect(page.locator('.public')).not.toContainText('Эфир временно недоступен');
  await expect(page.locator('.public')).not.toContainText('op_recover_view');
  await expect(page.locator('.public')).not.toContainText('engine_sync_failed');
  await expect(page.locator('.public .status-pill')).toContainText('Эфир запускается');

  // Same raw error with an active preparing_queue operation.
  await mock(request, '/api/mock/operation?id=op_recover_view&phase=preparing_queue&bump=1');
  await page.goto('/admin/stations/vanilla-dream');
  await expect(page.locator('.page-header__status .status-pill')).toContainText(
    'Эфир запускается',
  );
  await expect(page.locator('[data-testid="broadcast-main-action"]')).toContainText('Запускается');
  await expect(page.locator('.page-header__status')).not.toContainText('Ошибка эфира');
  await page.goto('/admin/all-stations');
  await expect(page.locator('.station-row__status').first()).toContainText('Запуск');
  await expect(page.locator('.station-row__status').first()).not.toContainText('Ошибка');
  await page.goto('/admin/stations/vanilla-dream/playlists/p1');
  await expect(page.locator('.playlist-awaiting-marker')).toContainText('Эфир запускается');
  await expect(page.locator('.playlist-error-marker')).toHaveCount(0);
  await expect(page.locator('.player-bar .pb-air__text')).toContainText('Запуск');
  await page.goto('/vanilla-dream/');
  await expect(page.locator('.public .status-pill')).toContainText('Эфир запускается');
  await expect(page.locator('.public')).not.toContainText('Эфир временно недоступен');
  expect(errors).toEqual([]);
});
