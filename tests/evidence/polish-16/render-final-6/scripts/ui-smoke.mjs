import { chromium, expect } from '@playwright/test';
import fs from 'node:fs';
const BASE = 'http://127.0.0.1:4399';
const EVIDENCE = '/scratch/vdr-p16-render/tests/evidence/polish-16/render-final-6';
const COOKIE = { cookie: 'mock_session=1' };
async function api(path, opt = {}) {
  const res = await fetch(`${BASE}${path}`, {
    method: opt.method || 'GET',
    headers: { ...COOKIE, ...(opt.body ? { 'content-type': 'application/json' } : {}) },
    body: opt.body ? JSON.stringify(opt.body) : undefined,
  });
  const text = await res.text();
  let data = null;
  try { data = JSON.parse(text); } catch { /* ignore */ }
  if (!res.ok) throw new Error(`API ${path} ${res.status} ${text.slice(0, 240)}`);
  return data;
}
const browser = await chromium.launch({ headless: true, args: ['--no-sandbox'] });
const facts = {};
const errors = [];
try {
  await api('/api/mock/reset');
  await api('/api/mock/set-user?username=owner&role=owner');
  await api('/api/mock/station?desired=stopped&status=off&reason=stopped_by_owner&bump=1');

  const ctx = await browser.newContext({ baseURL: BASE, viewport: { width: 1366, height: 768 } });
  await ctx.addCookies([{ name: 'mock_session', value: '1', url: BASE }]);
  const page = await ctx.newPage();
  page.setDefaultTimeout(15000);
  page.on('pageerror', (e) => errors.push(`pageerror: ${e.message}`));
  page.on('console', (m) => {
    if (m.type() === 'error' && !m.text().includes('Failed to load resource')) errors.push(`console: ${m.text()}`);
  });
  await page.goto('/admin/stations/vanilla-dream');
  await page.evaluate(() => {
    localStorage.setItem('vd.onboarding.v1:station:acc_owner:st_vanilladream', JSON.stringify({ status: 'active' }));
    localStorage.setItem('vd.onboarding.v1:account:acc_owner', JSON.stringify({ status: 'active' }));
  });
  await page.reload();
  const main = page.locator('[data-testid="broadcast-main-action"]');
  await expect(main).toHaveText('Запустить эфир');
  const reqPromise = page.waitForRequest((req) => req.method() === 'POST' && /\/station\/start$/.test(new URL(req.url()).pathname));
  const respPromise = page.waitForResponse((res) => res.request().method() === 'POST' && /\/station\/start$/.test(new URL(res.url()).pathname));
  await main.click();
  const req = await reqPromise;
  const resp = await respPromise;
  const reqBody = JSON.parse(req.postData() || '{}');
  const reqHeaders = req.headers();
  const respBody = await resp.json();
  facts.startRequest = {
    path: new URL(req.url()).pathname,
    body: reqBody,
    idempotencyKey: reqHeaders['idempotency-key'] ?? null,
    operationIdPattern: /^op_[a-z0-9_]+$/i.test(String(reqBody.operation_id || '')),
    idempotencyMatchesOperation: reqHeaders['idempotency-key'] === reqBody.operation_id,
  };
  facts.startResponse = {
    status: resp.status(),
    keys: Object.keys(respBody).sort(),
    operation_id: respBody.operation_id ?? null,
    phase: respBody.phase ?? null,
    hasActive: Object.prototype.hasOwnProperty.call(respBody, 'active_operation'),
    hasLast: Object.prototype.hasOwnProperty.call(respBody, 'last_operation'),
    state: respBody.state ?? null,
    statusField: respBody.status ?? null,
    phaseMatches: respBody.phase === respBody.active_operation?.phase || respBody.phase === respBody.last_operation?.phase,
  };
  if (!facts.startRequest.operationIdPattern || !facts.startRequest.idempotencyMatchesOperation) {
    throw new Error(`start request missing correlation: ${JSON.stringify(facts.startRequest)}`);
  }
  if (!facts.startResponse.hasActive || !facts.startResponse.hasLast || !facts.startResponse.operation_id || !facts.startResponse.phase) {
    throw new Error(`start response missing operation fields: ${JSON.stringify(facts.startResponse)}`);
  }
  if (facts.startResponse.status !== 200) throw new Error(`start status ${facts.startResponse.status}`);
  await expect(page.locator('[data-broadcast-kind]')).toHaveAttribute('data-broadcast-kind', 'on_air', { timeout: 8000 });
  await expect(main).toHaveText('Остановить эфир');
  await expect(page.locator('.broadcast-action__error')).toHaveCount(0);
  await expect(page.locator('.np-hero__error')).toHaveCount(0);
  await expect(page.locator('.toast--error')).toHaveCount(0);
  facts.afterStart = await page.evaluate(() => ({
    kind: document.querySelector('[data-broadcast-kind]')?.getAttribute('data-broadcast-kind'),
    main: document.querySelector('[data-testid="broadcast-main-action"]')?.innerText,
    toastErr: document.querySelectorAll('.toast--error').length,
    actionErr: document.querySelectorAll('.broadcast-action__error').length,
    heroErr: document.querySelectorAll('.np-hero__error').length,
  }));
  await page.screenshot({ path: `${EVIDENCE}/shots/ui-smoke-start-onair-1366.png` });

  // Active server unknown: consistent recovery UI, not unknown/no-data/error.
  await api('/api/mock/station?desired=playing&status=error&reason=engine_sync_failed&bump=1');
  await api('/api/mock/operation?kind=start&phase=unknown&id=op_ui_probe_unknown&bump=1');
  await page.reload();
  await expect(page.locator('[data-broadcast-kind]')).toHaveAttribute('data-broadcast-kind', 'starting');
  await expect(page.locator('.page-header__status .status-pill')).toContainText('Эфир восстанавливается');
  await expect(page.locator('.np-hero__title')).toContainText('Эфир восстанавливается');
  await expect(page.locator('[data-testid="broadcast-main-action"]')).toHaveText('Восстанавливается…');
  await expect(page.locator('[data-testid="broadcast-main-action"]')).toBeDisabled();
  await expect(page.locator('.pb-air__text')).toContainText('Восстановление');
  await expect(page.locator('.first-broadcast')).toContainText('Эфир восстанавливается…');
  await expect(page.locator('.broadcast-action__error')).toHaveCount(0);
  await expect(page.locator('.np-hero__error')).toHaveCount(0);
  await expect(page.locator('.toast--error')).toHaveCount(0);
  facts.activeUnknown1366 = await page.evaluate(() => ({
    pill: document.querySelector('.page-header__status .status-pill')?.innerText,
    hero: document.querySelector('.np-hero__title')?.innerText,
    kind: document.querySelector('[data-broadcast-kind]')?.getAttribute('data-broadcast-kind'),
    main: document.querySelector('[data-testid="broadcast-main-action"]')?.innerText,
    mainDisabled: document.querySelector('[data-testid="broadcast-main-action"]')?.disabled,
    playerBarAir: document.querySelector('.pb-air__text')?.innerText,
    onboarding: document.querySelector('.first-broadcast')?.innerText,
    overflow: document.documentElement.scrollWidth - window.innerWidth,
    toastErr: document.querySelectorAll('.toast--error').length,
  }));
  await page.screenshot({ path: `${EVIDENCE}/shots/ui-smoke-active-unknown-1366.png` });
  await page.setViewportSize({ width: 390, height: 844 });
  await page.reload();
  await expect(page.locator('[data-broadcast-kind]')).toHaveAttribute('data-broadcast-kind', 'starting');
  await expect(page.locator('.page-header__status .status-pill')).toContainText('Эфир восстанавливается');
  await expect(page.locator('.pb-air__text')).toContainText('Восстановление');
  await expect(page.locator('.broadcast-action__error')).toHaveCount(0);
  await expect(page.locator('.np-hero__error')).toHaveCount(0);
  await expect(page.locator('.toast--error')).toHaveCount(0);
  facts.activeUnknown390 = await page.evaluate(() => ({
    pill: document.querySelector('.page-header__status .status-pill')?.innerText,
    hero: document.querySelector('.np-hero__title')?.innerText,
    kind: document.querySelector('[data-broadcast-kind]')?.getAttribute('data-broadcast-kind'),
    main: document.querySelector('[data-testid="broadcast-main-action"]')?.innerText,
    playerBarAir: document.querySelector('.pb-air__text')?.innerText,
    overflow: document.documentElement.scrollWidth - window.innerWidth,
    toastErr: document.querySelectorAll('.toast--error').length,
  }));
  if (facts.activeUnknown1366.overflow > 1 || facts.activeUnknown390.overflow > 1) throw new Error('active unknown overflow');
  await page.screenshot({ path: `${EVIDENCE}/shots/ui-smoke-active-unknown-390.png` });
  await page.setViewportSize({ width: 1366, height: 768 });

  // Terminal failed: one safe error with diagnostic id, never fake on-air.
  await api('/api/mock/operation?clear=1');
  await api('/api/mock/station?desired=playing&status=error&reason=engine_sync_failed&last_error=' + encodeURIComponent('Движок не принял подготовленную очередь.') + '&last_error_id=err_ui_probe_1&last_error_correlation_id=req_ui_probe_1&bump=1');
  await api('/api/mock/operation?kind=start&phase=failed&id=op_ui_probe_failed&code=engine_sync_failed&message=' + encodeURIComponent('Движок не принял подготовленную очередь.') + '&error_id=err_ui_probe_1&correlation_id=req_ui_probe_1&bump=1');
  await page.reload();
  await expect(page.locator('[data-broadcast-kind]')).toHaveAttribute('data-broadcast-kind', 'fault');
  await expect(page.locator('.page-header__status .status-pill')).not.toContainText('В эфире');
  await expect(page.locator('.page-header__status .status-pill')).not.toContainText('Эфир восстанавливается');
  await expect(page.locator('.np-hero__error')).toHaveCount(1);
  await expect(page.locator('.np-hero__error')).toContainText('Движок не принял подготовленную очередь');
  await expect(page.locator('.np-hero__error')).toContainText('err_ui_probe_1 / req_ui_probe_1');
  await expect(page.locator('.broadcast-action__error')).toHaveCount(0);
  await expect(page.locator('.toast--error')).toHaveCount(0);
  const bodyText = await page.locator('body').innerText();
  if (bodyText.includes('boom secret detail')) throw new Error('raw error leaked');
  if (bodyText.includes('Ваше радио в эфире')) throw new Error('fake on_air on failed');
  if ((bodyText.split('err_ui_probe_1').length - 1) !== 1) throw new Error('error id duplicated');
  if ((bodyText.split('req_ui_probe_1').length - 1) !== 1) throw new Error('correlation id duplicated');
  facts.terminalFailed = {
    kind: await page.locator('[data-broadcast-kind]').getAttribute('data-broadcast-kind'),
    heroErrors: await page.locator('.np-hero__error').count(),
    actionErrors: await page.locator('.broadcast-action__error').count(),
    toastErrors: await page.locator('.toast--error').count(),
    hasErrorId: bodyText.includes('err_ui_probe_1'),
    errorIdOccurrences: bodyText.split('err_ui_probe_1').length - 1,
    correlationIdOccurrences: bodyText.split('req_ui_probe_1').length - 1,
    rawErrorHidden: !bodyText.includes('boom secret detail'),
    main: await page.locator('[data-testid="broadcast-main-action"]').innerText(),
    pill: await page.locator('.page-header__status .status-pill').innerText(),
    playerBarAir: await page.locator('.player-bar .pb-air__text').innerText(),
  };
  await page.screenshot({ path: `${EVIDENCE}/shots/ui-smoke-terminal-failed-1366.png` });

  // Already-active: healthy re-selection of the current source yields its own
  // confirmed no-op operation, info toast, no stale error/error toast.
  await api('/api/mock/reset');
  await api('/api/mock/set-user?username=owner&role=owner');
  await api('/api/mock/station?desired=playing&status=on_air&reason=playing&bump=1');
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
  await api('/api/mock/station?status=no_music&reason=playback_stalled&bump=1');
  await page.goto('/admin/stations/vanilla-dream/playlists/p3');
  const playB = page.locator('[data-testid="playlist-broadcast-main"]');
  await expect(playB).toHaveText('Включить в эфир');
  await playB.click();
  await expect(page.locator('.playlist-action-error')).toContainText('Движок не принял подготовленную очередь');
  await expect(page.locator('.playlist-action-error')).toContainText('err_b_failed');
  await expect(page.locator('.toast--error')).toHaveCount(0);
  await page.unroute('**/api/admin/stations/vanilla-dream/playlists/p3/play');

  let alreadyOperationId = '';
  let alreadyResponseBody = null;
  await page.route('**/api/admin/stations/vanilla-dream/playlists/p1/play', async (route) => {
    const post = JSON.parse(route.request().postData() || '{}');
    alreadyOperationId = typeof post.operation_id === 'string' ? post.operation_id : '';
    const response = await route.fetch();
    alreadyResponseBody = await response.json();
    await route.fulfill({ response, json: alreadyResponseBody });
  });
  await page.getByRole('link', { name: 'Ночной сиреневый' }).first().click();
  await expect(page).toHaveURL(/\/playlists\/p1$/);
  const playlistMain = page.locator('[data-testid="playlist-broadcast-main"]');
  await expect(playlistMain).toHaveText('Повторить запуск');
  await expect(page.locator('.playlist-action-error')).toContainText('err_b_failed');
  await playlistMain.click();
  await expect(page.locator('.toast--info').last()).toContainText('Плейлист уже является источником эфира');
  await expect(page.locator('.playlist-action-error')).toHaveCount(0);
  await expect(page.locator('.toast--error')).toHaveCount(0);
  await expect(playlistMain).not.toContainText('Ошибка');
  if (!/^op_/.test(alreadyOperationId)) throw new Error(`already_active request op invalid: ${alreadyOperationId}`);
  if (!alreadyResponseBody) throw new Error('already_active response not captured');
  if (
    alreadyResponseBody.status !== 'already_active' ||
    alreadyResponseBody.engine_synced !== false ||
    alreadyResponseBody.application !== 'already_active' ||
    alreadyResponseBody.operation_id !== alreadyOperationId ||
    alreadyResponseBody.phase !== 'confirmed' ||
    alreadyResponseBody.operation?.operation_id !== alreadyOperationId ||
    alreadyResponseBody.operation?.phase !== 'confirmed' ||
    alreadyResponseBody.operation?.outcome !== 'already_active' ||
    alreadyResponseBody.operation?.error !== null
  ) {
    throw new Error(`already_active contract mismatch: ${JSON.stringify(alreadyResponseBody)}`);
  }
  facts.alreadyActive = {
    requestOperationId: alreadyOperationId,
    responseStatus: alreadyResponseBody.status,
    operationId: alreadyResponseBody.operation_id,
    operationMatchesRequest: alreadyResponseBody.operation_id === alreadyOperationId,
    phase: alreadyResponseBody.phase,
    outcome: alreadyResponseBody.operation?.outcome,
    application: alreadyResponseBody.application,
    engineSynced: alreadyResponseBody.engine_synced,
    error: alreadyResponseBody.operation?.error,
    infoToast: await page.locator('.toast--info').last().innerText(),
    actionErrors: await page.locator('.playlist-action-error').count(),
    toastErrors: await page.locator('.toast--error').count(),
    consolePageErrors: [...errors],
  };
  await page.screenshot({ path: `${EVIDENCE}/shots/ui-smoke-already-active-1366.png` });
  await page.unroute('**/api/admin/stations/vanilla-dream/playlists/p1/play');

  if (errors.length) throw new Error(`console/page errors: ${errors.join('; ')}`);
  facts.consolePageErrors = errors;
  facts.candidate = '756ee409479b01050fdfbe69def0f140cacb7baa';
  facts.verdict = 'PASS';
  await ctx.close();
} catch (e) {
  facts.error = e.message;
  facts.verdict = 'FAIL';
  facts.consolePageErrors = errors;
  process.exitCode = 1;
} finally {
  await browser.close();
  fs.writeFileSync(`${EVIDENCE}/ui-smoke.json`, JSON.stringify(facts, null, 2) + '\n');
  console.log(JSON.stringify(facts, null, 2));
}
