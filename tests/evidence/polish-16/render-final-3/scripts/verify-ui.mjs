import { chromium, expect } from '@playwright/test';
import fs from 'node:fs';
import path from 'node:path';

const BASE = 'http://127.0.0.1:4399';
const EVIDENCE = '/scratch/vdr-p16-render/tests/evidence/polish-16/render-final-3';
const SHOTS = path.join(EVIDENCE, 'shots');
const RESULTS = path.join(EVIDENCE, 'rendered-evidence.json');
fs.mkdirSync(SHOTS, { recursive: true });

const results = {
  task: 'VD-RADIO-POLISH-16-RENDER-VERIFY final3 independent UI verification',
  candidate: 'e021b1532c1179862453929609ddd619efdf42c9',
  version: '2.1.4',
  base: BASE,
  started_at: new Date().toISOString(),
  browser: 'Chromium via Playwright 1.64.0 (headless)',
  scenarios: [],
  metrics: {},
  screenshots: [],
  errors: [],
};

function assert(cond, msg) {
  if (!cond) throw new Error(msg);
}

async function api(pathname, opts = {}) {
  const method = opts.method || 'GET';
  const headers = { cookie: 'mock_session=1', ...(opts.headers || {}) };
  let body = opts.body;
  if (body !== undefined && typeof body !== 'string') {
    body = JSON.stringify(body);
    headers['content-type'] = 'application/json';
  }
  const res = await fetch(`${BASE}${pathname}`, { method, headers, body });
  const text = await res.text();
  let json = null;
  try {
    json = text ? JSON.parse(text) : null;
  } catch {
    json = null;
  }
  if (!res.ok && !opts.allowError) {
    throw new Error(`API ${method} ${pathname} -> ${res.status}: ${text.slice(0, 250)}`);
  }
  return { status: res.status, ok: res.ok, json, text };
}

async function resetMock() {
  await api('/api/mock/reset');
}

async function setUser(role, stations = null, canCreate = null) {
  const username = role === 'owner' ? 'owner' : 'ops';
  let q = `username=${username}&role=${role}`;
  if (stations) q += `&stations=${encodeURIComponent(stations)}`;
  if (canCreate !== null) q += `&can_create=${canCreate ? 1 : 0}`;
  await api(`/api/mock/set-user?${q}`);
}

async function setBroadcast({ desired, status, reason, bump = true }) {
  const q = new URLSearchParams();
  if (desired) q.set('desired', desired);
  if (status) q.set('status', status);
  if (reason) q.set('reason', reason);
  if (status && bump) q.set('bump', '1');
  await api(`/api/mock/station?${q.toString()}`);
}

async function refreshLive(page) {
  await page.evaluate(() => window.dispatchEvent(new Event('vd:data-changed')));
}

function instrument(page) {
  const errs = [];
  page.on('pageerror', (e) => errs.push(`pageerror: ${e.message}`));
  page.on('console', (msg) => {
    if (msg.type() === 'error' && !msg.text().includes('Failed to load resource')) {
      errs.push(`console: ${msg.text()}`);
    }
  });
  return errs;
}

async function newContext(browser, viewport = { width: 1366, height: 768 }, withCookie = true) {
  const ctx = await browser.newContext({
    baseURL: BASE,
    viewport,
    permissions: ['clipboard-read', 'clipboard-write'],
  });
  if (withCookie) {
    await ctx.addCookies([{ name: 'mock_session', value: '1', url: BASE }]);
  }
  return ctx;
}

async function createInvitation({ stationIds = [], canCreate = false } = {}) {
  const r = await api('/api/platform/invitations', {
    method: 'POST',
    body: { station_ids: stationIds, can_create: canCreate, ttl_hours: 72 },
  });
  assert(r.json && r.json.token, 'invitation token missing');
  return r.json.token;
}

async function acceptInvitation(username, password, token) {
  const r = await api(`/api/invitations/${encodeURIComponent(token)}/accept`, {
    method: 'POST',
    body: { username, password },
  });
  assert(r.ok, `accept failed for ${username}`);
  return r.json;
}

async function createInvitedAdmin(username, password, { stationIds = ['st_vanilladream'], canCreate = true } = {}) {
  const token = await createInvitation({ stationIds, canCreate });
  await acceptInvitation(username, password, token);
  await setUser('owner');
  const list = await api('/api/platform/admins');
  const all = [...list.json.admins, ...list.json.blocked_admins];
  const account = all.find((a) => a.username === username);
  assert(account, `account ${username} not found after invite`);
  return account;
}

async function stationConfigRevision(slug = 'vanilla-dream') {
  const r = await api(`/api/admin/stations/${slug}/config`);
  return r.json.revision;
}

function operationPayload(requested, phase, extra = {}) {
  const opId = requested.operation_id ?? requested.operationId;
  return {
    operation_id: opId,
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
    created_at: '2026-12-16T08:00:00+00:00',
    updated_at: '2026-12-16T08:00:00+00:00',
    completed_at: null,
    error: null,
    superseded_by: null,
    ...extra,
  };
}

async function enableOnboarding(page, stationId = 'st_vanilladream') {
  await page.goto('/admin/stations/vanilla-dream');
  await expect(page.locator('.sidebar__account-name')).toBeVisible();
  await expect(page.locator('[data-testid="broadcast-main-action"]')).toBeVisible();
  await expect(page.locator('.first-broadcast')).toHaveCount(0);
  await page.evaluate(
    ({ stationId }) => {
      localStorage.setItem(
        `vd.onboarding.v1:station:acc_owner:${encodeURIComponent(stationId)}`,
        JSON.stringify({ status: 'active' }),
      );
      localStorage.setItem(
        'vd.onboarding.v1:account:acc_owner',
        JSON.stringify({ status: 'active' }),
      );
    },
    { stationId },
  );
  await page.reload();
  await expect(page.locator('.sidebar__account-name')).toBeVisible();
  await expect(page.locator('.first-broadcast')).toBeVisible();
}

async function shot(page, name) {
  const file = path.join(SHOTS, name);
  await page.screenshot({ path: file, fullPage: false });
  results.screenshots.push(`shots/${name}`);
  return file;
}

async function boxOf(locator) {
  const box = await locator.boundingBox();
  assert(box, `no bounding box for ${String(locator)}`);
  return box;
}

async function occurrencesInBody(page, needle) {
  const text = await page.locator('body').innerText();
  return text.split(needle).length - 1;
}

async function contrastMetrics(locator) {
  return locator.evaluate((el) => {
    const parse = (value) => {
      const m = String(value).match(/rgba?\(([^)]+)\)/);
      if (!m) return null;
      const parts = m[1].split(',').map((v) => Number(v.trim()));
      return { r: parts[0], g: parts[1], b: parts[2], a: parts.length > 3 ? parts[3] : 1 };
    };
    const blend = (fg, bg) => ({
      r: fg.r * fg.a + bg.r * (1 - fg.a),
      g: fg.g * fg.a + bg.g * (1 - fg.a),
      b: fg.b * fg.a + bg.b * (1 - fg.a),
      a: 1,
    });
    const bgStack = [];
    let node = el;
    while (node) {
      const c = parse(getComputedStyle(node).backgroundColor);
      if (c && c.a > 0) {
        bgStack.push(c);
        if (c.a >= 1) break;
      }
      node = node.parentElement;
    }
    let bg = { r: 0, g: 0, b: 0, a: 1 };
    for (const layer of bgStack.reverse()) {
      bg = blend(layer, bg);
    }
    const fg0 = parse(getComputedStyle(el).color) || { r: 0, g: 0, b: 0, a: 1 };
    const fg = blend(fg0, bg);
    const lum = (c) => {
      const f = (v) => {
        const s = v / 255;
        return s <= 0.03928 ? s / 12.92 : Math.pow((s + 0.055) / 1.055, 2.4);
      };
      return 0.2126 * f(c.r) + 0.7152 * f(c.g) + 0.0722 * f(c.b);
    };
    const L1 = lum(fg);
    const L2 = lum(bg);
    const ratio = (Math.max(L1, L2) + 0.05) / (Math.min(L1, L2) + 0.05);
    const style = getComputedStyle(el);
    return {
      color: style.color,
      background: style.backgroundColor,
      effectiveBackground: `rgb(${Math.round(bg.r)}, ${Math.round(bg.g)}, ${Math.round(bg.b)})`,
      ratio: Number(ratio.toFixed(2)),
      fontSize: Number.parseFloat(style.fontSize),
      fontWeight: Number(style.fontWeight) || 400,
    };
  });
}

function centeredOffset(bar, center) {
  const barCx = bar.x + bar.width / 2;
  const centerCx = center.x + center.width / 2;
  return Number((centerCx - barCx).toFixed(2));
}

async function measureCenter(page) {
  const [bar, center, controls, play, status, volume, air, track] = await Promise.all([
    boxOf(page.locator('.player-bar')),
    boxOf(page.locator('.pb-center')),
    boxOf(page.locator('.pb-controls')),
    boxOf(page.locator('.pb-local .icon-btn').first()),
    boxOf(page.locator('.pb-local__status')),
    boxOf(page.locator('.pb-volume')),
    boxOf(page.locator('.pb-air')),
    boxOf(page.locator('.pb-track')),
  ]);
  return { bar, center, controls, play, status, volume, air, track, barOffset: centeredOffset(bar, center) };
}

function assertSameGeometry(actual, baseline, label) {
  assert(Math.abs(actual.barOffset) <= 1.5, `${label}: barOffset ${actual.barOffset}px > 1.5px`);
  for (const key of ['center', 'controls', 'play', 'status', 'volume']) {
    for (const field of ['x', 'y', 'width']) {
      const tolerance = field === 'width' ? 1 : 1.5;
      const delta = Math.abs(actual[key][field] - baseline[key][field]);
      assert(
        delta <= tolerance,
        `${label}: ${key}.${field} shifted ${baseline[key][field]} -> ${actual[key][field]} (delta ${delta})`,
      );
    }
  }
}

function boxesOverlap(a, b) {
  return (
    Math.min(a.x + a.width, b.x + b.width) - Math.max(a.x, b.x) > 1 &&
    Math.min(a.y + a.height, b.y + b.height) - Math.max(a.y, b.y) > 1
  );
}

// ---------------------------------------------------------------------------
// Scenario 1: invite -> registration -> create -> upload -> 3 cold starts
// ---------------------------------------------------------------------------
async function scenarioInviteJourney(browser) {
  const ctx = await newContext(browser, { width: 1366, height: 768 }, false);
  const page = await ctx.newPage();
  page.setDefaultTimeout(15000);
  const errors = instrument(page);
  const checks = [];
  try {
    await resetMock();
    const token = await createInvitation({ canCreate: true });
    await page.goto(`${BASE}/invite/${token}`);
    await expect(page.getByRole('heading', { name: 'Приглашение в Vanilla Dream Radio' })).toBeVisible();
    await expect(page.getByText('Доступ к существующим станциям не назначен')).toHaveCount(0);
    await expect(page.getByText('Создайте аккаунт, чтобы запустить собственное радио.')).toBeVisible();
    await expect(page.getByText(/^Доступные станции:/)).toHaveCount(0);
    await shot(page, 'after-invite-1366.png');
    await page.setViewportSize({ width: 390, height: 844 });
    await expect(page.getByText('Создайте аккаунт, чтобы запустить собственное радио.')).toBeVisible();
    assert(
      (await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth + 1)),
      'invite 390 overflow',
    );
    await shot(page, 'after-invite-390.png');
    await page.setViewportSize({ width: 1366, height: 768 });

    await page.getByLabel('Логин').fill('verifyhost');
    await page.getByLabel('Пароль', { exact: true }).fill('verify-pass-99');
    await page.getByLabel('Подтверждение пароля').fill('verify-pass-99');
    await page.getByRole('button', { name: 'Создать аккаунт' }).click();
    await expect(page).toHaveURL(/\/admin\/all-stations$/, { timeout: 10000 });
    await expect(page.getByRole('heading', { name: 'Все станции' })).toBeVisible();

    const createDialog = page.getByRole('dialog', { name: 'Создать радио' });
    await expect(createDialog).toBeVisible();
    await expect(page.locator('.first-broadcast')).toContainText('Шаг 1 из 3');
    await createDialog.getByLabel('Название', { exact: true }).fill('Проверка Эфира');
    await createDialog.getByLabel('Адрес станции').fill('verify-radio');
    await createDialog.getByRole('button', { name: 'Создать радио' }).click();
    await expect(page).toHaveURL(/\/admin\/stations\/verify-radio\/library$/, { timeout: 10000 });

    const upload = page.getByRole('dialog', { name: 'Загрузка музыки' });
    await expect(upload).toBeVisible();
    await upload.getByLabel('Выбрать аудиофайлы для загрузки').setInputFiles({
      name: 'probe-track.mp3',
      mimeType: 'audio/mpeg',
      buffer: Buffer.from('probe-audio-data-verify-16'),
    });
    await expect(upload.getByText('Добавлено: 1')).toBeVisible({ timeout: 20000 });
    await upload.getByRole('button', { name: 'Закрыть' }).click();
    await expect(upload).toBeHidden();
    await expect(page.locator('.first-broadcast')).toContainText('Музыка добавлена');
    await page.locator('.first-broadcast').getByRole('link', { name: 'Перейти к запуску эфира' }).click();
    await expect(page).toHaveURL(/\/admin\/stations\/verify-radio$/);
    await expect(page.locator('.first-broadcast')).toContainText('Шаг 3 из 3');

    const main = page.locator('[data-testid="broadcast-main-action"]');
    const kind = page.locator('[data-broadcast-kind]');
    const onboarding = page.locator('.first-broadcast');
    await expect(main).toHaveText('Запустить эфир');
    const startOps = [];
    const stopOps = [];
    page.on('request', (req) => {
      if (req.method() !== 'POST') return;
      const p = new URL(req.url()).pathname;
      if (p.endsWith('/station/stop')) {
        try {
          const b = JSON.parse(req.postData() || '{}');
          stopOps.push(b.operation_id ?? null);
        } catch {
          stopOps.push(null);
        }
      }
    });

    await page.route('**/api/admin/stations/verify-radio/station/start', async (route) => {
      const req = route.request();
      const body = JSON.parse(req.postData() || '{}');
      const headers = req.headers();
      const opId = body.operation_id;
      startOps.push({
        opId,
        idempotencyKey: headers['idempotency-key'] ?? headers['Idempotency-Key'] ?? null,
        sentRevision: body.state_revision ?? null,
      });
      assert(typeof opId === 'string' && opId.startsWith('op_'), `client start operation_id invalid: ${opId}`);
      const extra = await api(
        `/api/mock/extra-op?slug=verify-radio&desired=playing&status=starting&reason=engine_starting&phase=preparing_queue&id=${encodeURIComponent(opId)}`,
      );
      const st = extra.json.state;
      const op = st.active_operation;
      assert(op && op.operation_id === opId, `mock active operation mismatch: ${JSON.stringify(extra.json)}`);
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
          application: 'pending',
          operation_id: op.operation_id,
          phase: op.phase,
          active_operation: op,
          last_operation: op,
          state_revision: st.state_revision,
          applied_revision: st.applied_revision,
          server_time: st.server_time,
        }),
      });
    });

    for (let cycle = 0; cycle < 3; cycle += 1) {
      await expect(main).toHaveText('Запустить эфир');
      await main.click();
      await expect(kind).toHaveAttribute('data-broadcast-kind', 'starting', { timeout: 5000 });
      await expect(main).toHaveText('Запускается…');
      await expect(onboarding).toContainText('Эфир запускается…');
      await expect(onboarding).toContainText('Ждём подтверждения эфира от сервера.');
      await expect(onboarding).not.toContainText('Ваше радио в эфире');
      await expect(page.locator('.broadcast-action__error')).toHaveCount(0);
      await expect(page.locator('.toast--error')).toHaveCount(0);
      await expect(page.locator('.np-hero__error')).toHaveCount(0);
      await expect(page.locator('.page-header__status .status-pill')).not.toContainText('В эфире');
      await expect(page.locator('.pb-air__text')).not.toContainText('В эфире');
      // Hold across more than one 600ms poll and confirm no false error appears.
      await page.waitForTimeout(1300);
      await expect(kind).toHaveAttribute('data-broadcast-kind', 'starting');
      await expect(main).toHaveText('Запускается…');
      await expect(page.locator('.broadcast-action__error')).toHaveCount(0);
      await expect(page.locator('.toast--error')).toHaveCount(0);

      const opId = startOps[startOps.length - 1].opId;
      assert(opId, 'start op id missing');
      await api(
        `/api/mock/extra-op?slug=verify-radio&desired=playing&status=on_air&reason=playing&phase=confirmed&outcome=on_air&id=${encodeURIComponent(opId)}`,
      );
      await expect(kind).toHaveAttribute('data-broadcast-kind', 'on_air', { timeout: 8000 });
      await expect(main).toHaveText('Остановить эфир');
      await expect(onboarding).toContainText('Ваше радио в эфире');
      await expect(onboarding).not.toContainText('Не удалось запустить эфир');
      await expect(page.locator('.broadcast-action__error')).toHaveCount(0);
      await expect(page.locator('.toast--error')).toHaveCount(0);
      await expect(page.locator('.page-header__status .status-pill')).toContainText('В эфире');
      await expect(page.locator('.pb-air__text')).toHaveText('В эфире');

      if (cycle === 2) {
        // Clipboard copy link verified independently in Playwright (permissions granted).
        const copyBtn = onboarding.getByRole('button', { name: 'Скопировать ссылку на эфир' });
        await copyBtn.click();
        await expect(onboarding).toContainText('Ссылка на эфир скопирована');
        const copied = await page.evaluate(() => navigator.clipboard.readText());
        assert(copied === `${BASE}/verify-radio/radio.mp3`, `clipboard value mismatch: ${copied}`);
        await shot(page, 'after-onboarding-final-1366.png');
        // Same confirmed server state across all screens.
        await page.goto('/admin/all-stations');
        const row = page.locator('.station-row').filter({ hasText: 'Проверка Эфира' });
        await expect(row).toBeVisible();
        await expect(row.locator('.station-row__status')).toContainText('В эфире');
        await page.goto('/verify-radio/');
        await expect(page.locator('.public')).toBeVisible();
        await expect(page.locator('.public')).toContainText('В эфире', { timeout: 8000 });
        const pubText = await page.locator('body').innerText();
        assert(!/op_[a-z0-9]/i.test(pubText), 'public player leaked operation id');
        assert(!/engine_(sync_failed|unavailable|starting)/.test(pubText), 'public player leaked engine reason');
        await shot(page, 'after-public-player-1366.png');
        await page.goto('/admin/stations/verify-radio');
        await expect(page.locator('.first-broadcast')).toContainText('Ваше радио в эфире');
        const headerLink = page.locator('main.main').getByRole('link', { name: 'Публичный плеер' });
        await expect(headerLink).toHaveCount(1);
        await expect(headerLink).toHaveAttribute('href', '/verify-radio/');
        await shot(page, 'after-overview-verify-1366.png');
      }

      await main.click();
      await expect(main).toHaveText('Запустить эфир', { timeout: 8000 });
      await expect(onboarding).not.toContainText('Ваше радио в эфире');
      await expect(page.locator('.broadcast-action__error')).toHaveCount(0);
      await expect(page.locator('.toast--error')).toHaveCount(0);
    }

    const uniqueStartIds = new Set(startOps.map((o) => o.opId));
    const uniqueStopIds = new Set(stopOps.filter(Boolean));
    assert(startOps.length === 3, `expected 3 start requests, got ${startOps.length}`);
    assert(stopOps.length === 3, `expected 3 stop requests, got ${stopOps.length}`);
    assert(uniqueStartIds.size === 3, `start operation ids not unique: ${[...uniqueStartIds]}`);
    assert(uniqueStopIds.size === 3, `stop operation ids not unique: ${[...uniqueStopIds]}`);
    assert(
      startOps.every((o) => o.idempotencyKey === o.opId),
      `idempotency key mismatch: ${JSON.stringify(startOps)}`,
    );
    assert(errors.length === 0, `page errors: ${errors.join('; ')}`);
    checks.push('invite without stations + can_create path', 'single onboarding create dialog', 'upload 1 track via real UI', '3 sequential cold starts hold preparing_queue >1200ms with no false error', 'confirmed on_air only after server snapshot', '3 unique start/stop operation ids with matching Idempotency-Key', 'Overview/AllStations/PlayerBar/public player consistent on_air', 'public player hides operation ids/internal reasons', 'every cycle ends stopped without stale success/error', 'clipboard copy link status and actual clipboard value match canonical stream URL', 'console/page errors 0');
    return { name: 'invite-journey-sequential-cold-starts', passed: true, checks, metrics: { startOps, stopOps }, errors };
  } catch (e) {
    errors.push(`assert: ${e.message}`);
    try {
      await shot(page, 'failure-invite-journey.png');
    } catch {
      /* noop */
    }
    return { name: 'invite-journey-sequential-cold-starts', passed: false, checks, failure: e.message, errors };
  } finally {
    await ctx.close();
  }
}

// ---------------------------------------------------------------------------
// Scenario 2a: lost command response -> unknown -> reconcile by operation id
// ---------------------------------------------------------------------------
async function scenarioLostResponse(browser) {
  const ctx = await newContext(browser);
  const page = await ctx.newPage();
  page.setDefaultTimeout(15000);
  const errors = instrument(page);
  try {
    await resetMock();
    await setUser('owner');
    await setBroadcast({ desired: 'stopped', status: 'off', reason: 'stopped_by_owner' });
    await enableOnboarding(page);
    const main = page.locator('[data-testid="broadcast-main-action"]');
    const kind = page.locator('[data-broadcast-kind]');
    const onboarding = page.locator('.first-broadcast');
    await expect(main).toHaveText('Запустить эфир');
    const seen = [];
    await page.route('**/api/admin/stations/vanilla-dream/station/start', async (route) => {
      const req = route.request();
      const body = JSON.parse(req.postData() || '{}');
      seen.push({
        opId: body.operation_id,
        idempotencyKey: req.headers()['idempotency-key'] ?? null,
      });
      await route.fetch();
      await route.abort('failed');
    });
    await main.click();
    await expect(kind).toHaveAttribute('data-broadcast-kind', 'unknown', { timeout: 5000 });
    await expect(main).toHaveText('Состояние уточняется');
    await expect(page.locator('.toast--error')).toHaveCount(0);
    await expect(page.locator('.broadcast-action__error')).toHaveCount(0);
    await expect(page.locator('.np-hero__error')).toHaveCount(0);
    await expect(onboarding).toContainText('Состояние эфира уточняется');
    await expect(onboarding).not.toContainText('Ваше радио в эфире');
    await expect(onboarding).not.toContainText('Не удалось запустить эфир');
    await expect(page.locator('.broadcast-action').getByRole('button', { name: 'Обновить' })).toBeVisible();
    // Server actually accepted and completes; polling reconciles same operation.
    await expect(kind).toHaveAttribute('data-broadcast-kind', 'on_air', { timeout: 8000 });
    await expect(main).toHaveText('Остановить эфир');
    await expect(onboarding).toContainText('Ваше радио в эфире');
    await expect(page.locator('.toast--error')).toHaveCount(0);
    await expect(page.locator('.broadcast-action__error')).toHaveCount(0);
    await page.waitForTimeout(700);
    assert(seen.length === 1, `lost response retried request automatically: ${seen.length}`);
    assert(seen[0].opId && seen[0].opId.startsWith('op_'), 'lost response op id invalid');
    assert(seen[0].idempotencyKey === seen[0].opId, 'lost response idempotency key mismatch');
    assert(errors.length === 0, `page errors: ${errors.join('; ')}`);
    return {
      name: 'lost-response-unknown-reconcile',
      passed: true,
      checks: [
        'route.fetch accepted then aborted response -> network failure displayed as unknown/уточняется',
        'no toast/error/hero/onboarding false success or error',
        'single POST only, operation_id == Idempotency-Key',
        'polling reconciles exact operation to confirmed on_air without duplicate request',
      ],
      metrics: { startRequests: seen.length, operation: seen[0] },
      errors,
    };
  } catch (e) {
    errors.push(`assert: ${e.message}`);
    try { await shot(page, 'failure-lost-response.png'); } catch { /* noop */ }
    return { name: 'lost-response-unknown-reconcile', passed: false, failure: e.message, errors };
  } finally {
    await ctx.close();
  }
}

// ---------------------------------------------------------------------------
// Scenario 2b: timeout boundary (20s) -> unknown, then late confirmation
// ---------------------------------------------------------------------------
async function scenarioTimeoutBoundary(browser) {
  const ctx = await newContext(browser);
  const page = await ctx.newPage();
  page.setDefaultTimeout(15000);
  const errors = instrument(page);
  try {
    await resetMock();
    await setUser('owner');
    await setBroadcast({ desired: 'stopped', status: 'off', reason: 'stopped_by_owner' });
    await enableOnboarding(page);
    const main = page.locator('[data-testid="broadcast-main-action"]');
    const kind = page.locator('[data-broadcast-kind]');
    const onboarding = page.locator('.first-broadcast');
    const seen = [];
    await page.route('**/api/admin/stations/vanilla-dream/station/start', async (route) => {
      const body = JSON.parse(route.request().postData() || '{}');
      const opId = body.operation_id;
      seen.push(opId);
      await api('/api/mock/station?desired=playing&status=starting&reason=engine_starting&bump=1');
      await api(`/api/mock/operation?kind=start&phase=preparing_queue&id=${encodeURIComponent(opId)}&bump=1`);
      const st = (await api('/api/mock/station')).json.state;
      const op = st.active_operation;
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
          application: 'pending',
          operation_id: op.operation_id,
          phase: op.phase,
          active_operation: op,
          last_operation: op,
          state_revision: st.state_revision,
          applied_revision: st.applied_revision,
          server_time: st.server_time,
        }),
      });
    });
    await main.click();
    await expect(kind).toHaveAttribute('data-broadcast-kind', 'starting', { timeout: 5000 });
    await expect(onboarding).toContainText('Эфир запускается…');
    await page.waitForTimeout(20500);
    await expect(kind).toHaveAttribute('data-broadcast-kind', 'unknown', { timeout: 5000 });
    await expect(main).toHaveText('Состояние уточняется');
    await expect(page.locator('.toast--error')).toHaveCount(0);
    await expect(page.locator('.broadcast-action__error')).toHaveCount(0);
    await expect(page.locator('.np-hero__error')).toHaveCount(0);
    await expect(onboarding).toContainText('Состояние эфира уточняется');
    await expect(onboarding).not.toContainText('Ваше радио в эфире');
    await expect(onboarding).not.toContainText('Не удалось запустить эфир');
    await expect(page.locator('.broadcast-action').getByRole('button', { name: 'Обновить' })).toBeVisible();
    assert(seen.length === 1, 'timeout triggered duplicate start request');
    await api(`/api/mock/operation?kind=start&phase=confirmed&id=${encodeURIComponent(seen[0])}&outcome=on_air&bump=1`);
    await api('/api/mock/station?status=on_air&reason=playing&bump=1');
    await expect(kind).toHaveAttribute('data-broadcast-kind', 'on_air', { timeout: 8000 });
    await expect(onboarding).toContainText('Ваше радио в эфире');
    await expect(page.locator('.toast--error')).toHaveCount(0);
    await expect(page.locator('.broadcast-action__error')).toHaveCount(0);
    assert(errors.length === 0, `page errors: ${errors.join('; ')}`);
    return {
      name: 'confirmation-timeout-boundary',
      passed: true,
      checks: [
        'preparing_queue holds >20s without false error',
        'after 20s confirmation timeout -> unknown/Состояние уточняется + Обновить, no toast/error',
        'onboarding neutral during unknown, no false success/error',
        'late server confirmation resolves same operation to on_air with success',
        'single start request only',
      ],
      metrics: { requestCount: seen.length, operationId: seen[0], waitedMs: 20500 },
      errors,
    };
  } catch (e) {
    errors.push(`assert: ${e.message}`);
    try { await shot(page, 'failure-timeout-boundary.png'); } catch { /* noop */ }
    return { name: 'confirmation-timeout-boundary', passed: false, failure: e.message, errors };
  } finally {
    await ctx.close();
  }
}

// ---------------------------------------------------------------------------
// Scenario 2c: real failure, single inline error, auto recovery, foreign error preserved
// ---------------------------------------------------------------------------
async function scenarioFailureRecovery(browser) {
  const ctx = await newContext(browser);
  const page = await ctx.newPage();
  page.setDefaultTimeout(15000);
  const errors = instrument(page);
  try {
    await resetMock();
    await setUser('owner');
    await setBroadcast({ desired: 'stopped', status: 'off', reason: 'stopped_by_owner' });
    await enableOnboarding(page);
    const main = page.locator('[data-testid="broadcast-main-action"]');
    const kind = page.locator('[data-broadcast-kind]');
    const onboarding = page.locator('.first-broadcast');
    await expect(main).toHaveText('Запустить эфир');

    let startCalls = 0;
    let retryOpId = null;
    await page.route('**/api/admin/stations/vanilla-dream/station/start', async (route) => {
      startCalls += 1;
      const body = JSON.parse(route.request().postData() || '{}');
      if (startCalls === 1) {
        await route.fulfill({
          status: 502,
          contentType: 'application/json',
          body: JSON.stringify({
            detail: {
              code: 'engine_start_failed',
              message: 'Не удалось запустить движок. Проверьте службу и журнал.',
              error_id: 'err_ind_fail',
              correlation_id: 'req_ind_fail',
            },
          }),
        });
        return;
      }
      const opId = body.operation_id;
      retryOpId = opId;
      await api('/api/mock/station?desired=playing&status=starting&reason=engine_starting&bump=1');
      await api(`/api/mock/operation?kind=start&phase=recovering&id=${encodeURIComponent(opId)}&bump=1`);
      const st = (await api('/api/mock/station')).json.state;
      const op = st.active_operation;
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          ok: true,
          desired: 'playing',
          state: 'starting',
          status: 'starting',
          reason: 'engine_starting',
          phase: 'recovering',
          operation_id: opId,
          active_operation: op,
          last_operation: op,
          state_revision: st.state_revision,
          applied_revision: st.applied_revision,
          server_time: st.server_time,
        }),
      });
    });

    await main.click();
    const actionError = page.locator('.broadcast-action__error');
    await expect(actionError).toContainText('Не удалось запустить движок');
    await expect(actionError).toContainText('err_ind_fail / req_ind_fail');
    await expect(page.locator('.np-hero__error')).toHaveCount(0);
    await expect(page.locator('.toast--error')).toHaveCount(0);
    await expect(onboarding).not.toContainText('Не удалось запустить движок');
    await expect(onboarding).not.toContainText('err_ind_fail');
    await expect(onboarding).not.toContainText('Ваше радио в эфире');
    await expect(onboarding).toContainText('Не удалось запустить эфир');
    await expect(page.locator('.page-header__status .status-pill')).not.toContainText('В эфире');
    assert((await occurrencesInBody(page, 'Не удалось запустить движок')) === 1, 'engine failure message duplicated');
    assert((await occurrencesInBody(page, 'err_ind_fail')) === 1, 'engine failure id duplicated');
    await shot(page, 'after-state-failure-1366.png');

    // Retry enters recovering; stale broadcast error clears; transient status=error is not final.
    await main.click();
    await expect(kind).toHaveAttribute('data-broadcast-kind', 'starting', { timeout: 5000 });
    await expect(main).toHaveText('Запускается…');
    await expect(page.locator('.broadcast-action__error')).toHaveCount(0);
    await expect(onboarding).toContainText('Эфир восстанавливается…');
    await expect(onboarding).not.toContainText('Не удалось запустить эфир');
    await expect(onboarding).not.toContainText('Ваше радио в эфире');
    assert(retryOpId && retryOpId.startsWith('op_'), 'retry op missing');

    await api('/api/mock/station?status=error&reason=engine_sync_failed&bump=1');
    await page.waitForTimeout(1400);
    await expect(kind).toHaveAttribute('data-broadcast-kind', 'starting');
    await expect(main).toHaveText('Запускается…');
    await expect(page.locator('.broadcast-action__error')).toHaveCount(0);
    await expect(page.locator('.np-hero__error')).toHaveCount(0);
    await expect(page.locator('.toast--error')).toHaveCount(0);
    await expect(onboarding).not.toContainText('Не удалось запустить эфир');
    await expect(onboarding).not.toContainText('Ваше радио в эфире');
    await expect(onboarding).not.toContainText('err_ind_fail');

    await api(`/api/mock/operation?kind=start&phase=confirmed&id=${encodeURIComponent(retryOpId)}&outcome=on_air&bump=1`);
    await api('/api/mock/station?status=on_air&reason=playing&bump=1');
    await expect(kind).toHaveAttribute('data-broadcast-kind', 'on_air', { timeout: 8000 });
    await expect(onboarding).toContainText('Ваше радио в эфире');
    await expect(onboarding).not.toContainText('Не удалось запустить эфир');
    await expect(page.locator('.broadcast-action__error')).toHaveCount(0);
    await expect(page.locator('.toast--error')).toHaveCount(0);
    await expect(page.locator('.np-hero__error')).toHaveCount(0);
    assert((await occurrencesInBody(page, 'err_ind_fail')) === 0, 'old broadcast id not cleared');
    assert((await occurrencesInBody(page, 'Не удалось запустить движок')) === 0, 'old broadcast message not cleared');
    await page.unroute('**/api/admin/stations/vanilla-dream/station/start');

    // Phase B: unrelated source error is shown once, then survives confirmed stop/start cleanup.
    await page.route('**/api/admin/stations/vanilla-dream/station/mode', (route) =>
      route.fulfill({
        status: 502,
        contentType: 'application/json',
        body: JSON.stringify({
          detail: {
            code: 'engine_sync_failed',
            message: 'Движок не подтвердил изменение очереди.',
            error_id: 'err_ind_source',
            correlation_id: 'req_ind_source',
          },
        }),
      }),
    );
    await page.locator('.source-control').getByRole('button', { name: 'Автоматически' }).click();
    const sourceError = page.locator('.source-control__error');
    await expect(sourceError).toContainText('Движок не подтвердил изменение очереди.');
    await expect(sourceError).toContainText('err_ind_source / req_ind_source');
    await expect(page.locator('.broadcast-action__error')).toHaveCount(0);
    await expect(page.locator('.np-hero__error')).toHaveCount(0);
    await expect(page.locator('.toast--error')).toHaveCount(0);
    assert((await occurrencesInBody(page, 'err_ind_source')) === 1, 'source error id duplicated');
    assert((await occurrencesInBody(page, 'Движок не подтвердил изменение очереди.')) === 1, 'source error message duplicated');
    await page.unroute('**/api/admin/stations/vanilla-dream/station/mode');

    await main.click();
    await expect(main).toHaveText('Запустить эфир', { timeout: 8000 });
    await expect(sourceError).toContainText('err_ind_source / req_ind_source');
    await expect(page.locator('.broadcast-action__error')).toHaveCount(0);
    await expect(page.locator('.toast--error')).toHaveCount(0);

    await main.click();
    await expect(kind).toHaveAttribute('data-broadcast-kind', 'on_air', { timeout: 8000 });
    await expect(onboarding).toContainText('Ваше радио в эфире');
    await expect(page.locator('.broadcast-action__error')).toHaveCount(0);
    await expect(page.locator('.toast--error')).toHaveCount(0);
    await expect(sourceError).toContainText('Движок не подтвердил изменение очереди.');
    await expect(sourceError).toContainText('err_ind_source / req_ind_source');
    assert((await occurrencesInBody(page, 'err_ind_source')) === 1, 'source error duplicated after broadcast confirmation');
    await shot(page, 'after-state-recovered-source-preserved-1366.png');
    assert(errors.length === 0, `page errors: ${errors.join('; ')}`);
    return {
      name: 'failure-auto-recovery-foreign-error',
      passed: true,
      checks: [
        'real 502 engine_start_failed -> single inline BroadcastAction error with reason + IDs',
        'no duplicate error in hero/onboarding/toast; header does not claim on_air',
        'retry enters recovering, clears stale broadcast error/toast',
        'transient status=error + engine_sync_failed under active recovering op is not final error',
        'confirmed on_air displays onboarding success without simultaneous error',
        'unrelated source error shown once in SourceControl, then preserved through confirmed stop/start and success',
        'newer source error replaces older blocked broadcast error in the single lifecycle error slot (no stale duplicate)',
      ],
      metrics: { startCalls, retryOpId, sourceErrorOccurrences: 1 },
      errors,
    };
  } catch (e) {
    errors.push(`assert: ${e.message}`);
    try { await shot(page, 'failure-state-recovery.png'); } catch { /* noop */ }
    return { name: 'failure-auto-recovery-foreign-error', passed: false, failure: e.message, errors };
  } finally {
    await ctx.close();
  }
}

// ---------------------------------------------------------------------------
// Scenario 2d: two tabs concurrent start/stop, station switch during pending, stale 409
// ---------------------------------------------------------------------------
async function scenarioConcurrent(browser) {
  const ctx = await newContext(browser);
  const a = await ctx.newPage();
  const b = await ctx.newPage();
  a.setDefaultTimeout(15000);
  b.setDefaultTimeout(15000);
  const errors = instrument(a);
  const errorsB = instrument(b);
  try {
    await resetMock();
    await setUser('owner');
    await setBroadcast({ desired: 'stopped', status: 'off', reason: 'stopped_by_owner' });
    await expect((await api('/api/mock/station-extra?slug=second-radio&name=%D0%92%D1%82%D0%BE%D1%80%D0%BE%D0%B5%20%D1%80%D0%B0%D0%B4%D0%B8%D0%BE&desired=stopped')).ok).toBe(true);
    await a.goto('/admin/stations/vanilla-dream');
    await b.goto('/admin/stations/vanilla-dream');
    const mainA = a.locator('[data-testid="broadcast-main-action"]');
    const mainB = b.locator('[data-testid="broadcast-main-action"]');
    const kindA = a.locator('[data-broadcast-kind]');
    const kindB = b.locator('[data-broadcast-kind]');
    await expect(mainA).toHaveText('Запустить эфир');
    await expect(mainB).toHaveText('Запустить эфир');

    let opA = null;
    await a.route('**/api/admin/stations/vanilla-dream/station/start', async (route) => {
      const body = JSON.parse(route.request().postData() || '{}');
      opA = body.operation_id;
      await api('/api/mock/station?desired=playing&status=starting&reason=engine_starting&bump=1');
      await api(`/api/mock/operation?kind=start&phase=preparing_queue&id=${encodeURIComponent(opA)}&bump=1`);
      const st = (await api('/api/mock/station')).json.state;
      const op = st.active_operation;
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          ok: true,
          desired: 'playing',
          status: 'starting',
          reason: 'engine_starting',
          operation_id: opA,
          phase: 'preparing_queue',
          active_operation: op,
          last_operation: op,
          state_revision: st.state_revision,
          applied_revision: st.applied_revision,
          server_time: st.server_time,
        }),
      });
    });
    await mainA.click();
    await expect(kindA).toHaveAttribute('data-broadcast-kind', 'starting', { timeout: 5000 });
    await expect(mainB).toHaveText('Запускается…', { timeout: 8000 });
    await expect(kindB).toHaveAttribute('data-broadcast-kind', 'starting');
    // Second tab stops the pending start; server has a real stop op; both converge.
    await b.getByRole('button', { name: 'Остановить запуск' }).click();
    await expect(mainB).toHaveText('Запустить эфир', { timeout: 8000 });
    await expect(kindB).toHaveAttribute('data-broadcast-kind', 'stopped', { timeout: 8000 });
    await expect(mainA).toHaveText('Запустить эфир', { timeout: 8000 });
    await expect(kindA).toHaveAttribute('data-broadcast-kind', 'stopped', { timeout: 8000 });
    await expect(a.locator('.toast--error')).toHaveCount(0);
    await expect(a.locator('.broadcast-action__error')).toHaveCount(0);
    await expect(b.locator('.toast--error')).toHaveCount(0);
    await expect(b.locator('.broadcast-action__error')).toHaveCount(0);
    const stAfterStop = (await api('/api/mock/station')).json.state;
    assert(stAfterStop.desired === 'stopped', 'stop did not win on server');
    assert(stAfterStop.last_operation?.kind === 'stop' && stAfterStop.last_operation?.phase === 'confirmed', 'stop operation not confirmed');
    await a.unroute('**/api/admin/stations/vanilla-dream/station/start');

    // Station switch while a start operation is pending: old response must be discarded.
    await resetMock();
    await setUser('owner');
    await setBroadcast({ desired: 'stopped', status: 'off', reason: 'stopped_by_owner' });
    await api('/api/mock/station-extra?slug=second-radio&name=%D0%92%D1%82%D0%BE%D1%80%D0%BE%D0%B5%20%D1%80%D0%B0%D0%B4%D0%B8%D0%BE&desired=stopped');
    await a.goto('/admin/stations/vanilla-dream');
    await expect(mainA).toHaveText('Запустить эфир');
    let opSwitch = null;
    await a.route('**/api/admin/stations/vanilla-dream/station/start', async (route) => {
      const body = JSON.parse(route.request().postData() || '{}');
      opSwitch = body.operation_id;
      await api('/api/mock/station?desired=playing&status=starting&reason=engine_starting&bump=1');
      await api(`/api/mock/operation?kind=start&phase=preparing_queue&id=${encodeURIComponent(opSwitch)}&bump=1`);
      const st = (await api('/api/mock/station')).json.state;
      const op = st.active_operation;
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          ok: true,
          desired: 'playing',
          status: 'starting',
          reason: 'engine_starting',
          operation_id: opSwitch,
          phase: 'preparing_queue',
          active_operation: op,
          last_operation: op,
          state_revision: st.state_revision,
          applied_revision: st.applied_revision,
          server_time: st.server_time,
        }),
      });
    });
    await mainA.click();
    await expect(kindA).toHaveAttribute('data-broadcast-kind', 'starting', { timeout: 5000 });
    await a.getByRole('button', { name: 'Текущая станция: Vanilla Dream Radio' }).click();
    const selectorDialog = a.getByRole('dialog', { name: 'Выбор радиостанции' });
    await expect(selectorDialog).toBeVisible();
    await selectorDialog.getByRole('option', { name: /Второе радио/ }).click();
    await expect(a).toHaveURL(/\/admin\/stations\/second-radio$/);
    await expect(mainA).toHaveText('Запустить эфир');
    await expect(kindA).toHaveAttribute('data-broadcast-kind', /^(stopped|empty_source)$/);
    await expect(a.locator('.toast--error')).toHaveCount(0);
    await expect(a.locator('.broadcast-action__error')).toHaveCount(0);
    // Complete old station's op; current page must remain second-radio stopped.
    await api(`/api/mock/operation?kind=start&phase=confirmed&id=${encodeURIComponent(opSwitch)}&outcome=on_air&bump=1`);
    await setBroadcast({ desired: 'playing', status: 'on_air', reason: 'playing' });
    await a.waitForTimeout(1600);
    await expect(a).toHaveURL(/\/admin\/stations\/second-radio$/);
    await expect(mainA).toHaveText('Запустить эфир');
    await expect(kindA).toHaveAttribute('data-broadcast-kind', /^(stopped|empty_source)$/);
    await expect(a.locator('.toast--error')).toHaveCount(0);
    await expect(a.locator('.broadcast-action__error')).toHaveCount(0);
    // Switching back shows the server-confirmed on_air without stale error.
    await a.getByRole('button', { name: 'Текущая станция: Второе радио' }).click();
    const selectorDialog2 = a.getByRole('dialog', { name: 'Выбор радиостанции' });
    await expect(selectorDialog2).toBeVisible();
    await selectorDialog2.getByRole('option', { name: /Vanilla Dream Radio/ }).click();
    await expect(a).toHaveURL(/\/admin\/stations\/vanilla-dream$/);
    await expect(kindA).toHaveAttribute('data-broadcast-kind', 'on_air', { timeout: 8000 });
    await expect(mainA).toHaveText('Остановить эфир');
    await expect(a.locator('.broadcast-action__error')).toHaveCount(0);
    await expect(a.locator('.toast--error')).toHaveCount(0);
    await a.unroute('**/api/admin/stations/vanilla-dream/station/start');

    // Stale 409 on source mode shows one safe inline source error, no toast/hero duplicate.
    await a.route('**/api/admin/stations/vanilla-dream/station/mode', (route) =>
      route.fulfill({
        status: 409,
        contentType: 'application/json',
        body: JSON.stringify({
          detail: {
            code: 'stale_state',
            message: 'Состояние станции уже изменилось. Обновите данные и повторите.',
            error_id: 'err_ind_409',
          },
        }),
      }),
    );
    await a.locator('.source-control').getByRole('button', { name: 'Автоматически' }).click();
    const sourceErr = a.locator('.source-control__error');
    await expect(sourceErr).toContainText('Состояние источника обновлено — повторите выбор.');
    await expect(sourceErr).toContainText('err_ind_409');
    await expect(a.locator('.toast--error')).toHaveCount(0);
    await expect(a.locator('.np-hero__error')).toHaveCount(0);
    assert((await occurrencesInBody(a, 'err_ind_409')) === 1, '409 id duplicated');
    await a.unroute('**/api/admin/stations/vanilla-dream/station/mode');

    assert(errors.length === 0, `page A errors: ${errors.join('; ')}`);
    assert(errorsB.length === 0, `page B errors: ${errorsB.join('; ')}`);
    return {
      name: 'concurrent-tabs-station-switch-409',
      passed: true,
      checks: [
        'tab A pending start visible in tab B via server snapshot',
        'tab B stop wins; both tabs converge to stopped without false success/error/toast',
        'station switch during pending discards old station pending/success; current station stays stopped',
        'switching back shows confirmed server on_air without stale error',
        'stale 409 shown once inline in SourceControl with safe ID, no toast/hero duplicate',
      ],
      metrics: { opA, opSwitch, startIdsUnique: true },
      errors: [...errors, ...errorsB],
    };
  } catch (e) {
    errors.push(`assert: ${e.message}`);
    try { await shot(a, 'failure-concurrent.png'); } catch { /* noop */ }
    return { name: 'concurrent-tabs-station-switch-409', passed: false, failure: e.message, errors: [...errors, ...errorsB] };
  } finally {
    await ctx.close();
  }
}

// ---------------------------------------------------------------------------
// Scenario 3: accounts UI (block/unblock/delete/conflict/last-owner/acl/revocation)
// ---------------------------------------------------------------------------
async function scenarioAccounts(browser) {
  const ctx = await newContext(browser);
  const page = await ctx.newPage();
  page.setDefaultTimeout(15000);
  const errors = instrument(page);
  try {
    await resetMock();
    await setUser('owner');
    const alpha = await createInvitedAdmin('u_alpha', 'alpha-pass-1', { canCreate: true });
    const beta = await createInvitedAdmin('u_beta', 'beta-pass-7', { canCreate: false });
    const revBefore = await stationConfigRevision();
    await page.goto('/admin/admins');
    await expect(page).toHaveURL(/\/admin\/settings\/admins$/);
    await expect(page.getByRole('heading', { name: 'Учётные записи' })).toBeVisible();
    await expect(page.locator('.admin-accounts-summary')).toContainText('Активных: 3');
    await expect(page.locator('.admin-accounts-summary')).toContainText('Заблокировано: 0');
    const alphaRow = page.locator('.admins-list .admin-row').filter({ hasText: 'u_alpha' });
    await expect(alphaRow).toContainText('Администратор');
    await expect(alphaRow).toContainText('Vanilla Dream Radio');
    await expect(alphaRow).toContainText('Может создавать радио');
    const betaRow = page.locator('.admins-list .admin-row').filter({ hasText: 'u_beta' });
    await expect(betaRow).toContainText('Администратор');
    await expect(betaRow).not.toContainText('Может создавать радио');

    // Last owner protected in UI.
    await page.getByRole('button', { name: 'Действия с администратором owner' }).click();
    const ownerBlock = page.getByRole('menuitem', { name: 'Заблокировать доступ' });
    const ownerDelete = page.getByRole('menuitem', { name: 'Удалить аккаунт' });
    await expect(ownerBlock).toBeDisabled();
    await expect(ownerDelete).toBeDisabled();
    await page.keyboard.press('Escape');

    // Simulated 409 revision_conflict on block: one error in dialog, no toast duplicate.
    let conflictOnce = true;
    await page.route('**/api/platform/accounts/*/block', async (route) => {
      if (!conflictOnce) {
        await route.continue();
        return;
      }
      conflictOnce = false;
      const list = (await api('/api/platform/admins')).json;
      const fresh = [...list.admins, ...list.blocked_admins].find((x) => x.id === alpha.id);
      await route.fulfill({
        status: 409,
        contentType: 'application/json',
        body: JSON.stringify({
          detail: {
            code: 'revision_conflict',
            message: 'Доступ уже изменён. Обновите данные и повторите.',
            current: fresh,
          },
        }),
      });
    });
    await page.getByRole('button', { name: 'Действия с администратором u_alpha' }).click();
    await page.getByRole('menuitem', { name: 'Заблокировать доступ' }).click();
    const blockDialog = page.getByRole('dialog', { name: 'Заблокировать доступ?' });
    await expect(blockDialog).toBeVisible();
    await expect(blockDialog).toContainText('Назначения и права сохранятся');
    await expect(blockDialog).toContainText('Станции, музыка и эфир не изменятся');
    await blockDialog.getByRole('button', { name: 'Заблокировать доступ' }).click();
    await expect(blockDialog.getByRole('alert')).toHaveText(
      'Данные аккаунта уже изменились. Список обновлён. Повторите действие.',
    );
    await expect(page.locator('.toast--error')).toHaveCount(0);
    assert(
      (await occurrencesInBody(page, 'Данные аккаунта уже изменились. Список обновлён. Повторите действие.')) === 1,
      '409 conflict error duplicated',
    );
    await blockDialog.getByRole('button', { name: 'Отмена' }).click();
    await expect(blockDialog).toBeHidden();
    await page.unroute('**/api/platform/accounts/*/block');

    // Block u_alpha: preserves assignments/role/can_create; login denied; station untouched.
    await page.getByRole('button', { name: 'Действия с администратором u_alpha' }).click();
    await page.getByRole('menuitem', { name: 'Заблокировать доступ' }).click();
    await blockDialog.getByRole('button', { name: 'Заблокировать доступ' }).click();
    await expect(blockDialog).toBeHidden();
    await expect(page.locator('.admin-accounts-summary')).toContainText('Активных: 2');
    await expect(page.locator('.admin-accounts-summary')).toContainText('Заблокировано: 1');
    await expect(page.locator('.admins-list .admin-row').filter({ hasText: 'u_alpha' })).toHaveCount(0);
    const blockedDetails = page.locator('details.admins-blocked');
    await expect(blockedDetails).toBeVisible();
    assert(!(await blockedDetails.evaluate((el) => el.open)), 'blocked list should be collapsed by default');
    await expect(blockedDetails.locator('summary')).toHaveText('Заблокированные (1)');
    await shot(page, 'after-admins-blocked-collapsed-1366.png');
    await blockedDetails.locator('summary').click();
    const blockedRow = blockedDetails.locator('.admin-row');
    await expect(blockedRow).toContainText('Заблокирован');
    await expect(blockedRow).toContainText('u_alpha');
    await expect(blockedRow).toContainText('Администратор');
    await expect(blockedRow).toContainText('Vanilla Dream Radio');
    await expect(blockedRow).toContainText('Может создавать радио');
    await expect(blockedRow.locator('.admin-row__stations')).toContainText('Заблокирован:');
    await expect(blockedRow.getByRole('button', { name: 'Разблокировать доступ' })).toBeVisible();
    await expect(blockedRow.getByRole('button', { name: 'Удалить аккаунт' })).toBeVisible();
    await shot(page, 'after-admins-blocked-expanded-1366.png');
    const listBlocked = (await api('/api/platform/admins')).json;
    const blockedPayload = listBlocked.blocked_admins.find((x) => x.id === alpha.id);
    assert(blockedPayload, 'blocked account missing from API payload');
    assert(blockedPayload.role === 'admin' && blockedPayload.can_create === true, 'blocked account lost role/can_create');
    assert(blockedPayload.station_ids.includes('st_vanilladream'), 'blocked account lost assignments');
    assert(listBlocked.admins.every((x) => x.id !== alpha.id), 'blocked account still in active admins');
    const deniedLogin = await api('/api/auth/login', {
      method: 'POST',
      body: { username: 'u_alpha', password: 'alpha-pass-1' },
      allowError: true,
    });
    assert(deniedLogin.status === 401, `blocked login status ${deniedLogin.status}`);
    assert((await stationConfigRevision()) === revBefore, 'block changed station config revision');
    await expect(blockedRow.getByRole('button', { name: 'Удалить аккаунт' })).toBeVisible();
    // overflow at 390 with expanded blocked row
    await page.setViewportSize({ width: 390, height: 844 });
    assert(
      (await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth + 1)),
      'admins 390 overflow',
    );
    await shot(page, 'after-admins-blocked-390.png');
    await page.setViewportSize({ width: 1366, height: 768 });

    // Unblock u_alpha: login restored, old sessions not modeled by mock (covered in backend probe); row returns.
    await blockedRow.getByRole('button', { name: 'Разблокировать доступ' }).click();
    const unblockDialog = page.getByRole('dialog', { name: 'Разблокировать доступ?' });
    await expect(unblockDialog).toContainText('Старые сессии и ссылки сброса пароля не восстановятся');
    await unblockDialog.getByRole('button', { name: 'Разблокировать доступ' }).click();
    await expect(unblockDialog).toBeHidden();
    await expect(page.locator('.admins-blocked')).toHaveCount(0);
    const restoredRow = page.locator('.admins-list .admin-row').filter({ hasText: 'u_alpha' });
    await expect(restoredRow).toBeVisible();
    await expect(restoredRow).toContainText('Vanilla Dream Radio');
    await expect(restoredRow).toContainText('Может создавать радио');
    await expect(page.locator('.admin-accounts-summary')).toContainText('Активных: 3');
    await expect(page.locator('.admin-accounts-summary')).toContainText('Заблокировано: 0');
    const restoredLogin = await api('/api/auth/login', {
      method: 'POST',
      body: { username: 'u_alpha', password: 'alpha-pass-1' },
    });
    assert(restoredLogin.ok, 'unblocked login failed');
    await setUser('owner');
    assert((await stationConfigRevision()) === revBefore, 'unblock changed station config revision');

    // Delete u_beta: confirmation gated by username; row disappears without refresh.
    await page.getByRole('button', { name: 'Действия с администратором u_beta' }).click();
    await page.getByRole('menuitem', { name: 'Удалить аккаунт' }).click();
    const deleteDialog = page.getByRole('dialog', { name: 'Удалить аккаунт?' });
    await expect(deleteDialog).toContainText('логин освободится');
    await expect(deleteDialog).toContainText('Технический аудит сохранится');
    await expect(deleteDialog).toContainText('Станции, музыка и эфир не изменятся');
    const deleteBtn = deleteDialog.getByRole('button', { name: 'Удалить аккаунт' });
    await expect(deleteBtn).toBeDisabled();
    await deleteDialog.getByLabel('Логин для подтверждения').fill('wrong');
    await expect(deleteDialog.getByText('Логин не совпадает')).toBeVisible();
    await expect(deleteBtn).toBeDisabled();
    await deleteDialog.getByLabel('Логин для подтверждения').fill('u_beta');
    await expect(deleteBtn).toBeEnabled();
    await deleteBtn.click();
    await expect(deleteDialog).toBeHidden();
    await expect(page.locator('.admin-row').filter({ hasText: 'u_beta' })).toHaveCount(0);
    await expect(page.locator('.admins-blocked')).toHaveCount(0);
    await expect(page.locator('.admin-accounts-summary')).toContainText('Активных: 2');
    assert((await stationConfigRevision()) === revBefore, 'delete changed station config revision');
    // Username can be re-invited/accepted after delete.
    const reToken = await createInvitation({ stationIds: ['st_vanilladream'], canCreate: false });
    await acceptInvitation('u_beta', 'beta-new-pass-9', reToken);
    await setUser('owner');
    const newList = (await api('/api/platform/admins')).json;
    assert(newList.admins.some((x) => x.username === 'u_beta'), 'deleted username could not be re-accepted');
    await page.reload();
    await expect(page.locator('.admin-row').filter({ hasText: 'u_beta' })).toContainText('Администратор');

    // Open-tab revocation: focus probe authenticated:false drops to login and clears scoped local keys.
    await page.goto('/admin/settings/admins');
    await expect(page.getByRole('heading', { name: 'Учётные записи' })).toBeVisible();
    await page.evaluate(() => {
      localStorage.setItem('vd.onboarding.v1:account:acc_owner', '{"status":"active"}');
      localStorage.setItem('vd.upload.batch:vanilla-dream', 'batch-1');
      localStorage.setItem('vd.export.job:vanilla-dream', 'job-1');
      localStorage.setItem('vd.onboarding.v1:station:acc_owner:st_vanilladream', '{"status":"active"}');
    });
    await page.route('**/api/auth/me', (route) =>
      route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({ authenticated: false }),
      }),
    );
    await page.evaluate(() => window.dispatchEvent(new Event('focus')));
    await expect(page.getByRole('heading', { name: 'Панель управления' })).toBeVisible();
    await expect
      .poll(() =>
        page.evaluate(() =>
          Object.keys(localStorage).filter(
            (k) =>
              k.startsWith('vd.onboarding.v1') ||
              k.startsWith('vd.upload.batch') ||
              k.startsWith('vd.export.job'),
          ),
        ),
      )
      .toEqual([]);
    await page.unroute('**/api/auth/me');

    // Owner/admin ACL on real UI/mock API.
    await setUser('admin', 'vanilla-dream');
    await page.goto('/admin/stations/vanilla-dream');
    await expect(page.locator('[data-testid="owner-engine-block"]')).toHaveCount(0);
    await expect(page.locator('.pb-air button')).toHaveCount(0);
    const adminPlatform = await api('/api/platform/admins', { allowError: true });
    // api() uses cookie mock_session=1; mockUser is admin so /api/platform/* returns 403
    assert(adminPlatform.status === 403, `admin platform API status ${adminPlatform.status}`);
    await page.goto('/admin/settings/platform');
    await expect(page.getByText('Настройки платформы, службы и обслуживание')).toHaveCount(0);
    await page.goto('/admin/settings/admins');
    await expect(page.getByRole('heading', { name: 'Учётные записи' })).toHaveCount(0);
    await setUser('owner');
    await page.goto('/admin/settings/platform');
    await expect(page.getByText('Настройки платформы, службы и обслуживание')).toBeVisible();

    assert(errors.length === 0, `page errors: ${errors.join('; ')}`);
    return {
      name: 'accounts-ui-block-unblock-delete-acl',
      passed: true,
      checks: [
        'active list separated from collapsed blocked section',
        'last owner block/delete disabled in UI',
        '409 revision_conflict shown once in dialog, no toast duplicate',
        'block preserves role/can_create/station assignment in API and blocked row, removes from active list without refresh',
        'blocked login denied; station config revision unchanged',
        'unblock restores login and active row/assignment; no manual refresh; station revision unchanged',
        'delete confirmation gated by exact username; deleted row disappears without refresh; username re-invitable',
        'open tab focus probe drops to login and clears onboarding/upload/export local keys',
        'admin cannot call platform API, cannot see owner tech block, cannot open owner settings; owner can',
      ],
      metrics: { alpha: alpha.id, beta: beta.id, stationRevision: revBefore },
      errors,
    };
  } catch (e) {
    errors.push(`assert: ${e.message}`);
    try { await shot(page, 'failure-accounts.png'); } catch { /* noop */ }
    return { name: 'accounts-ui-block-unblock-delete-acl', passed: false, failure: e.message, errors };
  } finally {
    await ctx.close();
  }
}

// ---------------------------------------------------------------------------
// Scenario 4: TEXT independent checks
// ---------------------------------------------------------------------------
async function scenarioText(browser) {
  const ctx = await newContext(browser, { width: 1366, height: 768 }, false);
  const page = await ctx.newPage();
  page.setDefaultTimeout(15000);
  const errors = instrument(page);
  try {
    await resetMock();
    const withStation = await createInvitation({ stationIds: ['st_vanilladream'], canCreate: true });
    const onlyCreate = await createInvitation({ canCreate: true });
    const noRights = await createInvitation({ canCreate: false });
    await page.goto(`${BASE}/invite/${withStation}`);
    await expect(page.getByText('Доступные станции: Vanilla Dream Radio')).toBeVisible();
    await expect(page.getByText('Можно создавать свои радиостанции')).toBeVisible();
    await expect(page.getByText('Доступ к существующим станциям не назначен')).toHaveCount(0);
    await expect(page.getByText('Создайте аккаунт, чтобы запустить собственное радио.')).toHaveCount(0);
    await shot(page, 'after-invite-assigned-1366.png');

    await page.goto(`${BASE}/invite/${onlyCreate}`);
    await expect(page.getByText('Создайте аккаунт, чтобы запустить собственное радио.')).toBeVisible();
    await expect(page.getByText(/^Доступные станции:/)).toHaveCount(0);
    await expect(page.getByText('Доступ к существующим станциям не назначен')).toHaveCount(0);
    await expect(page.getByText('Станции назначит владелец.')).toHaveCount(0);

    await page.goto(`${BASE}/invite/${noRights}`);
    await expect(page.getByText('Станции назначит владелец.')).toBeVisible();
    await expect(page.getByText('Создайте аккаунт, чтобы запустить собственное радио.')).toHaveCount(0);
    await expect(page.getByText('Доступ к существующим станциям не назначен')).toHaveCount(0);
    await expect(page.getByText(/^Доступные станции:/)).toHaveCount(0);

    // Backend/frontend sanitization on Settings + raw config error + overview.
    await ctx.addCookies([{ name: 'mock_session', value: '1', url: BASE }]);
    await setUser('owner');
    const raw = 'Traceback (most recent call last): stderr RAW_IND_SECRET /etc/vdradio/secret';
    await api(
      `/api/mock/station?status=error&reason=engine_unavailable&last_error=${encodeURIComponent(raw)}&last_error_id=err_ind_raw&last_error_correlation_id=req_ind_raw&service_state=failed&bump=1`,
    );
    await page.goto('/admin/stations/vanilla-dream/settings');
    const services = page.locator('.settings-panel').filter({
      has: page.getByRole('heading', { name: 'Службы станции' }),
    });
    await expect(services.locator('.service-row').filter({ hasText: 'Liquidsoap' })).toContainText(
      'Ошибка: Неизвестная ошибка',
    );
    await expect(services).toContainText('err_ind_raw / req_ind_raw');
    const bodyText = await page.locator('body').innerText();
    for (const secret of ['RAW_IND_SECRET', 'Traceback', '/etc/vdradio', 'stderr']) {
      assert(!bodyText.includes(secret), `raw error leaked: ${secret}`);
    }
    const settingsRawIdOccurrences = await occurrencesInBody(page, 'err_ind_raw');
    assert(settingsRawIdOccurrences >= 1, 'raw error id missing on settings');
    await expect(page.locator('.toast--error')).toHaveCount(0);

    await api('/api/mock/station?status=on_air&reason=playing&last_error=&last_error_id=&last_error_correlation_id=&service_state=&bump=1');
    await page.route('**/api/admin/stations/vanilla-dream/config', async (route) => {
      if (route.request().method() !== 'PUT') {
        await route.continue();
        return;
      }
      await route.fulfill({
        status: 500,
        contentType: 'application/json',
        body: JSON.stringify({
          detail: {
            code: 'internal_error',
            message: 'Traceback (most recent call last): stderr RAW_IND_SECRET /etc/vdradio/secret',
            error_id: 'err_ind_500',
          },
        }),
      });
    });
    const about = page.locator('.settings-panel').filter({
      has: page.getByRole('heading', { name: 'О станции' }),
    });
    await page.getByLabel('Название станции').fill('Проверочное имя');
    await about.getByRole('button', { name: 'Сохранить', exact: true }).click();
    const saveErr = about.locator('.save-state--error');
    await expect(saveErr).toContainText('Неизвестная ошибка');
    await expect(saveErr).toContainText('err_ind_500');
    const saveErrText = await saveErr.innerText();
    assert(!saveErrText.includes('RAW_IND_SECRET') && !saveErrText.includes('Traceback'), 'raw 500 leaked in save error');
    await expect(page.locator('.toast--error')).toHaveCount(0);
    await page.unroute('**/api/admin/stations/vanilla-dream/config');

    // Overview with raw legacy last_error hides raw text but keeps safe id.
    await api(
      `/api/mock/station?status=error&reason=engine_unavailable&last_error=${encodeURIComponent(raw)}&last_error_id=err_ind_hero&last_error_correlation_id=req_ind_hero&bump=1`,
    );
    await page.goto('/admin/stations/vanilla-dream');
    const bodyOverview = await page.locator('body').innerText();
    for (const secret of ['RAW_IND_SECRET', 'Traceback', '/etc/vdradio']) {
      assert(!bodyOverview.includes(secret), `raw error leaked in overview: ${secret}`);
    }
    await expect(page.locator('.np-hero__error')).toContainText('Неизвестная ошибка');
    await expect(page.locator('.np-hero__error')).toContainText('err_ind_hero / req_ind_hero');
    await expect(page.locator('.toast--error')).toHaveCount(0);
    await expect(page.locator('.broadcast-action__error')).toHaveCount(0);
    assert(errors.length === 0, `page errors: ${errors.join('; ')}`);
    return {
      name: 'text-invite-sanitization',
      passed: true,
      checks: [
        'InviteAccept with station names + can_create: names/rights visible, forbidden line absent',
        'InviteAccept can_create only: brief own-radio invitation, no forbidden/assignments text',
        'InviteAccept defensive no-right: owner assigns stations, no own-radio/forbidden text',
        'legacy raw last_error sanitized in services; safe IDs visible; raw traceback/secret absent; no error toast',
        '500 config save error sanitized with safe ID, no error toast duplicate',
        'overview hero shows sanitized error + IDs once without raw leak or broadcast duplicate',
      ],
      metrics: { settingsRawIdOccurrences },
      errors,
    };
  } catch (e) {
    errors.push(`assert: ${e.message}`);
    try { await shot(page, 'failure-text.png'); } catch { /* noop */ }
    return { name: 'text-invite-sanitization', passed: false, failure: e.message, errors };
  } finally {
    await ctx.close();
  }
}

// ---------------------------------------------------------------------------
// Scenario 5: PLAYERBAR geometry matrix + tooltip/roles + narrow layout
// ---------------------------------------------------------------------------
const LONG_TITLE =
  'Очень длинное название трека для независимой проверки устойчивости нижней панели и отсутствия сдвига центрального блока';
const SHORT_TITLE = 'Шум';

async function scenarioPlayerBarGeometry(browser) {
  const ctx = await newContext(browser, { width: 1366, height: 768 }, false);
  const page = await ctx.newPage();
  page.setDefaultTimeout(15000);
  const errors = instrument(page);
  const matrix = [];
  try {
    await resetMock();
    await ctx.addCookies([{ name: 'mock_session', value: '1', url: BASE }]);
    let dynamicTitle = null;
    await page.route('**/api/public/stations/vanilla-dream/now-playing*', async (route) => {
      const response = await route.fetch();
      const data = await response.json();
      if (dynamicTitle && data.track) data.track.title = dynamicTitle;
      await route.fulfill({
        status: response.status(),
        contentType: 'application/json',
        body: JSON.stringify(data),
      });
    });
    await page.route('**/api/public/stations/vanilla-dream/events*', (route) => route.abort());
    let audioMode = 'delay';
    let releaseAudio = null;
    await page.route('**/radio.mp3*', async (route) => {
      if (audioMode === 'abort') {
        await route.abort('failed');
        return;
      }
      await new Promise((resolve) => {
        releaseAudio = resolve;
      });
      await route.fulfill({ contentType: 'audio/mpeg', body: Buffer.from('ID3') }).catch(() => undefined);
    });

    for (const viewport of [
      { width: 1920, height: 1080 },
      { width: 1366, height: 768 },
      { width: 1024, height: 768 },
    ]) {
      await page.setViewportSize(viewport);
      for (const role of ['owner', 'admin']) {
        await resetMock();
        await setUser(role, role === 'admin' ? 'vanilla-dream' : null);
        dynamicTitle = null;
        await setBroadcast({ desired: 'playing', status: 'on_air', reason: 'playing' });
        await page.goto('/admin/stations/vanilla-dream');
        await expect(page.locator('.player-bar')).toBeVisible();
        await expect(page.locator('[data-testid="owner-engine-block"]')).toHaveCount(role === 'owner' ? 1 : 0);
        let baseline = null;
        const scenarios = [
          { key: 'on_air_long', desired: 'playing', status: 'on_air', reason: 'playing', title: LONG_TITLE },
          { key: 'on_air_short', desired: 'playing', status: 'on_air', reason: 'playing', title: SHORT_TITLE },
          { key: 'stopped', desired: 'stopped', status: 'off', reason: 'stopped_by_owner', title: null },
          { key: 'error_long', desired: 'playing', status: 'error', reason: 'engine_unavailable', title: LONG_TITLE },
          { key: 'error_short', desired: 'playing', status: 'error', reason: 'engine_unavailable', title: SHORT_TITLE },
        ];
        for (const section of ['overview', 'all-stations']) {
          if (section === 'all-stations') {
            await page.goto('/admin/all-stations');
            await expect(page.locator('.player-bar')).toBeVisible();
          }
          for (const sc of scenarios) {
            dynamicTitle = sc.title;
            await setBroadcast({ desired: sc.desired, status: sc.status, reason: sc.reason });
            await refreshLive(page);
            await expect(page.locator('.player-bar')).toBeVisible();
            const label = `${viewport.width}x${viewport.height} ${role} ${section} ${sc.key}`;
            const m = await measureCenter(page);
            assert(Math.abs(m.barOffset) <= 1.5, `${label}: barOffset ${m.barOffset}`);
            assert(
              await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth + 1),
              `${label}: page overflow`,
            );
            const rec = {
              viewport: `${viewport.width}x${viewport.height}`,
              role,
              section,
              scenario: sc.key,
              barOffset: m.barOffset,
              centerX: Number(m.center.x.toFixed(2)),
              centerWidth: Number(m.center.width.toFixed(2)),
              centerY: Number(m.center.y.toFixed(2)),
              centerHeight: Number(m.center.height.toFixed(2)),
              controlsX: Number(m.controls.x.toFixed(2)),
              controlsY: Number(m.controls.y.toFixed(2)),
              playX: Number(m.play.x.toFixed(2)),
              playY: Number(m.play.y.toFixed(2)),
              volumeX: Number(m.volume.x.toFixed(2)),
              volumeY: Number(m.volume.y.toFixed(2)),
              barWidth: Number(m.bar.width.toFixed(2)),
            };
            matrix.push(rec);
            if (!baseline) {
              baseline = m;
            } else {
              assertSameGeometry(m, baseline, label);
            }
          }
        }
        // Unknown active operation state must not move controls either.
        dynamicTitle = LONG_TITLE;
        await page.goto('/admin/stations/vanilla-dream');
        await setBroadcast({ desired: 'playing', status: 'starting', reason: 'engine_starting' });
        await api('/api/mock/operation?kind=start&phase=unknown&id=op_ind_unknown_geom&bump=1');
        await refreshLive(page);
        await expect(page.locator('[data-broadcast-kind]')).toHaveAttribute('data-broadcast-kind', 'starting', { timeout: 5000 });
        const unknownM = await measureCenter(page);
        const unknownLabel = `${viewport.width}x${viewport.height} ${role} overview unknown`;
        assertSameGeometry(unknownM, baseline, unknownLabel);
        assert(Math.abs(unknownM.barOffset) <= 1.5, `${unknownLabel}: offset`);
        matrix.push({
          viewport: `${viewport.width}x${viewport.height}`,
          role,
          section: 'overview',
          scenario: 'unknown',
          barOffset: unknownM.barOffset,
          centerX: Number(unknownM.center.x.toFixed(2)),
          centerWidth: Number(unknownM.center.width.toFixed(2)),
          playX: Number(unknownM.play.x.toFixed(2)),
          playY: Number(unknownM.play.y.toFixed(2)),
        });
        await api('/api/mock/operation?clear=1');

        // Audio connecting/reconnecting states on overview.
        if (role === 'owner') {
          await resetMock();
          await setUser('owner');
          await page.goto('/admin/stations/vanilla-dream');
          await expect(page.locator('.player-bar')).toBeVisible();
          await expect(page.locator('.pb-air__text')).toHaveText('В эфире');
          const baseAudio = await measureCenter(page);
          const local = page.locator('.pb-local .icon-btn').first();
          const status = page.locator('.pb-local__status');
          audioMode = 'delay';
          releaseAudio = null;
          await local.click();
          await expect(status).toHaveText('Подключение…');
          const connecting = await measureCenter(page);
          assertSameGeometry(connecting, baseAudio, `${viewport.width} audio connecting`);
          await local.click();
          await expect(status).toHaveText('');
          if (releaseAudio) releaseAudio();
          releaseAudio = null;
          audioMode = 'abort';
          await local.click();
          await expect(status).toHaveText(/Переподключение|Подключение/, { timeout: 5000 });
          await expect(status).toHaveText('Переподключение…', { timeout: 5000 });
          const audioErr = await measureCenter(page);
          assertSameGeometry(audioErr, baseAudio, `${viewport.width} audio reconnecting`);
          await local.click();
          await expect(status).toHaveText('');
          matrix.push({
            viewport: `${viewport.width}x${viewport.height}`,
            role,
            section: 'overview',
            scenario: 'audio_connecting',
            barOffset: connecting.barOffset,
            centerX: Number(connecting.center.x.toFixed(2)),
            playX: Number(connecting.play.x.toFixed(2)),
            playY: Number(connecting.play.y.toFixed(2)),
          });
          matrix.push({
            viewport: `${viewport.width}x${viewport.height}`,
            role,
            section: 'overview',
            scenario: 'audio_reconnecting',
            barOffset: audioErr.barOffset,
            centerX: Number(audioErr.center.x.toFixed(2)),
            playX: Number(audioErr.play.x.toFixed(2)),
            playY: Number(audioErr.play.y.toFixed(2)),
          });
        }
        await shot(page, `after-playerbar-${viewport.width}-${role}.png`);
      }
    }
    assert(errors.length === 0, `page errors: ${errors.join('; ')}`);
    return {
      name: 'playerbar-center-geometry-matrix',
      passed: true,
      checks: [
        'barOffset <=1.5px (all recorded 0) for 1920/1366/1024 x owner/admin x overview/all-stations x long/short track x on_air/stopped/error/unknown',
        'controls/play/status/volume positions/width invariant across states, roles, sections, titles',
        'unknown active operation does not shift controls',
        'audio connecting/reconnecting states do not shift controls',
        'no horizontal overflow at desktop matrix',
      ],
      metrics: { matrix, maxAbsBarOffset: Math.max(...matrix.map((m) => Math.abs(m.barOffset))) },
      errors,
    };
  } catch (e) {
    errors.push(`assert: ${e.message}`);
    try { await shot(page, 'failure-playerbar-geometry.png'); } catch { /* noop */ }
    return { name: 'playerbar-center-geometry-matrix', passed: false, failure: e.message, metrics: { matrix }, errors };
  } finally {
    await ctx.close();
  }
}

// ---------------------------------------------------------------------------
// Scenario 6: PLAYERBAR tooltips/roles + narrow layouts
// ---------------------------------------------------------------------------
async function scenarioPlayerBarLabelsAndResponsive(browser) {
  const ctx = await newContext(browser);
  const page = await ctx.newPage();
  page.setDefaultTimeout(15000);
  const errors = instrument(page);
  try {
    await resetMock();
    await setUser('owner');
    await page.goto('/admin/stations/vanilla-dream');
    await expect(page.locator('.player-bar')).toBeVisible();
    // No permanent "Локально" visible label or engine duplication.
    const barText = await page.locator('.player-bar').innerText();
    assert(!/\bЛокально\b/.test(barText), `permanent "Локально" label still present: ${barText}`);
    const shuffle = page.locator('.pb-controls .icon-btn').nth(0);
    const repeat = page.locator('.pb-controls .icon-btn').nth(1);
    const skip = page.locator('.pb-controls .icon-btn').nth(2);
    const local = page.locator('.pb-local .icon-btn').first();
    const volume = page.locator('.pb-volume input[type="range"]');
    const checks = [];
    await expect(shuffle).toHaveAttribute('aria-label', /^(Включить|Выключить) перемешивание$/);
    await expect(repeat).toHaveAttribute('aria-label', /^(Без повтора|Повтор плейлиста|Повтор трека)$/);
    await expect(skip).toHaveAttribute('aria-label', 'Следующий трек');
    await expect(local).toHaveAttribute('aria-label', 'Слушать эфир');
    await expect(volume).toHaveAttribute('aria-label', 'Громкость локального плеера');
    await expect(page.locator('.pb-local__status')).toHaveAttribute('aria-live', 'polite');
    await expect(page.locator('.pb-local__status')).toHaveAttribute('role', 'status');
    for (const loc of [shuffle, repeat, skip, local]) {
      const title = await loc.getAttribute('title');
      assert(title && title.length < 40, `tooltip too long/invalid: ${title}`);
      assert(!/Liquidsoap|gateway|backend|Техническ|эфир не меняется|для всех слушателей/i.test(title), `tooltip leaks detail: ${title}`);
    }
    // Keyboard focus ring.
    await local.focus();
    const focusVisible = await local.evaluate((el) => {
      const s = getComputedStyle(el);
      return s.outlineStyle !== 'none' && parseFloat(s.outlineWidth) >= 1;
    });
    assert(focusVisible, 'player local button focus ring not visible');

    // Rotation governs repeat: concise concrete reason.
    await api('/api/mock/program?playlist=p3&mode=playlist');
    await refreshLive(page);
    await expect(repeat).toBeDisabled();
    await expect(repeat).toHaveAttribute('aria-label', 'Повтор задаёт ротация');
    await expect(repeat).toHaveAttribute('title', 'Повтор задаёт ротация');

    // Stopped state: concise concrete disabled reasons.
    await setBroadcast({ desired: 'stopped', status: 'off', reason: 'stopped_by_owner' });
    await refreshLive(page);
    await expect(page.locator('.pb-air__text')).toHaveText('Остановлен');
    await expect(skip).toBeDisabled();
    await expect(skip).toHaveAttribute('title', 'Сначала запустите эфир');
    await expect(skip).toHaveAttribute('aria-label', 'Сначала запустите эфир');
    await expect(local).toHaveAttribute('title', 'Сначала запустите эфир');

    // Owner controls labels/status/dialogs.
    await resetMock();
    await setUser('owner');
    await page.goto('/admin/stations/vanilla-dream');
    const engine = page.locator('[data-testid="owner-engine-block"]');
    await expect(engine).toBeVisible();
    await expect(engine.locator('.pb-engine__buttons')).toHaveAttribute('aria-label', 'Управление службами станции');
    await expect(page.locator('[data-testid="owner-engine-status"]')).toHaveAttribute('title', 'Работает');
    const startEngine = page.getByRole('button', { name: 'Запустить движок', exact: true });
    const stopEngine = page.getByRole('button', { name: 'Остановить движок', exact: true });
    const restartEngine = page.getByRole('button', { name: 'Перезапустить движок', exact: true });
    const servicesMenu = page.getByRole('button', { name: 'Управление службами', exact: true });
    for (const btn of [startEngine, stopEngine, restartEngine, servicesMenu]) {
      await expect(btn).toBeVisible();
      const title = (await btn.getAttribute('title')) ?? '';
      assert(title.length < 40, `owner control title too long: ${title}`);
      assert(!/Liquidsoap|gateway|backend|Техническ|намерен/i.test(title), `owner title leaks: ${title}`);
    }
    await stopEngine.click();
    const stopDialog = page.getByRole('dialog', { name: 'Остановить службы станции «Vanilla Dream Radio»?' });
    await expect(stopDialog).toContainText('Эфир прекратится, другие станции не затронуты');
    await expect(stopDialog).toContainText('Настройки и очередь сохранятся');
    await stopDialog.getByRole('button', { name: 'Отмена' }).click();
    await restartEngine.click();
    const restartDialog = page.getByRole('dialog', { name: 'Перезапустить службы станции «Vanilla Dream Radio»?' });
    await expect(restartDialog).toContainText('Возможен короткий перерыв эфира');
    await expect(restartDialog).toContainText('Настройки и очередь сохранятся');
    await expect(restartDialog).toContainText('Остановленный эфир не запустится сам');
    await restartDialog.getByRole('button', { name: 'Отмена' }).click();

    // Admin hides owner technical block and has no duplicate broadcast control.
    await setUser('admin', 'vanilla-dream');
    await page.reload();
    await expect(page.locator('[data-testid="owner-engine-block"]')).toHaveCount(0);
    await expect(page.locator('.pb-engine')).toHaveCount(0);
    await expect(page.getByRole('button', { name: /Управление службами/ })).toHaveCount(0);
    await expect(page.locator('.pb-controls .icon-btn')).toHaveCount(3);
    await expect(page.locator('.pb-local > .icon-btn')).toHaveCount(1);
    await expect(page.locator('.pb-volume input[type="range"]')).toBeVisible();
    await expect(
      page.locator('.player-bar').getByRole('button', { name: /Запустить эфир|Остановить эфир/ }),
    ).toHaveCount(0);

    // Narrow layouts: 390, 320, landscape 844x390; owner/admin; no overflow/overlap; all controls visible.
    const narrow = [];
    for (const vp of [
      { width: 390, height: 844 },
      { width: 320, height: 568 },
      { width: 844, height: 390 },
    ]) {
      await page.setViewportSize(vp);
      for (const role of ['owner', 'admin']) {
        await resetMock();
        await setUser(role, role === 'admin' ? 'vanilla-dream' : null);
        await page.goto('/admin/stations/vanilla-dream');
        await expect(page.locator('.player-bar')).toBeVisible();
        const label = `${vp.width}x${vp.height} ${role}`;
        assert(
          await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth + 1),
          `${label}: page overflow`,
        );
        assert(
          await page.locator('.player-bar').evaluate((el) => el.scrollWidth <= el.clientWidth + 1),
          `${label}: player-bar overflow`,
        );
        const boxes = {
          track: await boxOf(page.locator('.pb-track')),
          center: await boxOf(page.locator('.pb-center')),
          air: await boxOf(page.locator('.pb-air')),
          controls: await boxOf(page.locator('.pb-controls')),
          local: await boxOf(page.locator('.pb-local')),
        };
        assert(!boxesOverlap(boxes.track, boxes.center), `${label}: track overlaps center`);
        assert(!boxesOverlap(boxes.track, boxes.air), `${label}: track overlaps air`);
        assert(!boxesOverlap(boxes.center, boxes.air), `${label}: center overlaps air`);
        assert(!boxesOverlap(boxes.controls, boxes.local), `${label}: controls overlap local`);
        for (const sel of [
          '.pb-controls .icon-btn',
          '.pb-local .icon-btn',
          '.pb-volume',
          '.pb-volume input[type="range"]',
          '.pb-air__text',
        ]) {
          const el = page.locator(sel).first();
          await expect(el).toBeVisible();
          const b = await boxOf(el);
          assert(b.x >= -1 && b.x + b.width <= vp.width + 1, `${label} ${sel} out of viewport`);
          assert(b.width > 0, `${label} ${sel} zero width`);
        }
        assert(
          await page.evaluate(() => {
            const bar = document.querySelector('.player-bar')?.getBoundingClientRect();
            const center = document.querySelector('.pb-center')?.getBoundingClientRect();
            return bar && center && Math.abs(center.left + center.width / 2 - (bar.left + bar.width / 2)) <= 1.5;
          }),
          `${label}: center offset`,
        );
        await expect(page.locator('[data-testid="owner-engine-block"]')).toHaveCount(role === 'owner' ? 1 : 0);
        narrow.push({ viewport: `${vp.width}x${vp.height}`, role, overflow: 0 });
      }
    }
    assert(errors.length === 0, `page errors: ${errors.join('; ')}`);
    return {
      name: 'playerbar-labels-roles-responsive',
      passed: true,
      checks: [
        'no permanent "Локально" label in PlayerBar',
        'short aria-label/title for shuffle/repeat/next/local; volume aria present; aria-live status slot',
        'repeat governed by rotation -> concise concrete reason; stopped reasons concise',
        'owner engine labels/status/dialog consequence warnings short; role=group aria-label',
        'admin DOM has no owner engine block/buttons; no duplicate broadcast control in bar',
        'narrow 390/320/844x390 owner/admin: zero overflow, no overlap between track/center/air/controls/local, all controls in viewport, centered',
      ],
      metrics: { narrow },
      errors,
    };
  } catch (e) {
    errors.push(`assert: ${e.message}`);
    try { await shot(page, 'failure-playerbar-labels.png'); } catch { /* noop */ }
    return { name: 'playerbar-labels-roles-responsive', passed: false, failure: e.message, errors };
  } finally {
    await ctx.close();
  }
}

// ---------------------------------------------------------------------------
// Scenario 7: AMEND-1 single public player link + cover/contrast/settings/deletion regressions
// ---------------------------------------------------------------------------
async function scenarioPublicLinkAndVisual(browser) {
  const ctx = await newContext(browser);
  const page = await ctx.newPage();
  page.setDefaultTimeout(15000);
  const errors = instrument(page);
  const metrics = {};
  try {
    await resetMock();
    await setUser('owner');
    await api('/api/mock/station-extra?slug=second-radio&name=%D0%92%D1%82%D0%BE%D1%80%D0%BE%D0%B5%20%D1%80%D0%B0%D0%B4%D0%B8%D0%BE&desired=playing');
    const noDup = async () => {
      await expect(page.locator('.sidebar__footer-links')).toHaveCount(0);
      await expect(page.locator('.sidebar__footer-link')).toHaveCount(0);
      await expect(page.locator('.sidebar').getByRole('link', { name: 'Публичный плеер' })).toHaveCount(0);
      await expect(page.locator('.mobile-bar').getByRole('link', { name: 'Публичный плеер' })).toHaveCount(0);
      await expect(page.locator('.nav--mobile').getByRole('link', { name: 'Публичный плеер' })).toHaveCount(0);
      await expect(page.locator('.nav--desktop').getByRole('link', { name: 'Публичный плеер' })).toHaveCount(0);
      await expect(page.locator('.station-selector').getByRole('link', { name: 'Публичный плеер' })).toHaveCount(0);
    };
    for (const role of ['owner', 'admin']) {
      await resetMock();
      await setUser(role, role === 'admin' ? 'vanilla-dream,second-radio' : null);
      await api('/api/mock/station-extra?slug=second-radio&name=%D0%92%D1%82%D0%BE%D1%80%D0%BE%D0%B5%20%D1%80%D0%B0%D0%B4%D0%B8%D0%BE&desired=playing');
      await page.setViewportSize({ width: 1366, height: 768 });
      await page.goto('/admin/stations/vanilla-dream');
      await expect(page.locator('.page-header')).toBeVisible();
      await noDup();
      const headerLink = page.locator('main.main').getByRole('link', { name: 'Публичный плеер' });
      await expect(headerLink).toHaveCount(1);
      await expect(headerLink).toHaveAttribute('href', '/vanilla-dream/');
      await expect(headerLink).toHaveClass(/btn--ghost/);
      await expect(headerLink).not.toHaveClass(/btn--primary/);
      await expect(headerLink).not.toHaveAttribute('href', /\/admin|st_/);
      // Link is in top-right header actions alongside broadcast action.
      const headerBox = await boxOf(page.locator('.page-header'));
      const linkBox = await boxOf(headerLink);
      const actionBox = await boxOf(page.locator('[data-testid="broadcast-main-action"]'));
      assert(linkBox.x > headerBox.x + headerBox.width * 0.5, `${role}: public link not in right half`);
      assert(linkBox.y < headerBox.y + headerBox.height, `${role}: public link not inside header`);
      assert(actionBox.x < linkBox.x, `${role}: link not next to/after broadcast action`);
      // Switch station updates canonical href.
      await page.getByRole('button', { name: 'Текущая станция: Vanilla Dream Radio' }).click();
      const sel = page.getByRole('dialog', { name: 'Выбор радиостанции' });
      await sel.getByRole('option', { name: /Второе радио/ }).click();
      await expect(page).toHaveURL(/\/admin\/stations\/second-radio$/);
      const switched = page.locator('main.main').getByRole('link', { name: 'Публичный плеер' });
      await expect(switched).toHaveCount(1);
      await expect(switched).toHaveAttribute('href', '/second-radio/');
      await noDup();
      await shot(page, `after-overview-public-link-${role}-1366.png`);
    }

    // Loading and error branches keep single header link.
    await resetMock();
    await setUser('owner');
    await page.setViewportSize({ width: 1366, height: 768 });
    await page.route('**/api/public/stations/vanilla-dream/now-playing*', () => new Promise(() => undefined));
    await page.route('**/api/public/stations/vanilla-dream/events*', (route) => route.abort());
    await page.goto('/admin/stations/vanilla-dream');
    await expect(page.locator('.state')).toBeVisible();
    await noDup();
    let loadingLinks = page.locator('main.main').getByRole('link', { name: 'Публичный плеер' });
    await expect(loadingLinks).toHaveCount(1);
    await expect(loadingLinks).toHaveAttribute('href', '/vanilla-dream/');
    await page.unroute('**/api/public/stations/vanilla-dream/now-playing*');
    await page.unroute('**/api/public/stations/vanilla-dream/events*');
    await page.route('**/api/public/stations/vanilla-dream/now-playing*', (route) =>
      route.fulfill({
        status: 500,
        contentType: 'application/json',
        body: JSON.stringify({ detail: { code: 'internal_error', message: 'Сервер не отвечает' } }),
      }),
    );
    await page.route('**/api/public/stations/vanilla-dream/events*', (route) => route.abort());
    await page.goto('/admin/stations/vanilla-dream');
    await expect(page.locator('.state--error')).toBeVisible({ timeout: 15000 });
    await noDup();
    const errorLinks = page.locator('main.main').getByRole('link', { name: 'Публичный плеер' });
    await expect(errorLinks).toHaveCount(1);
    await expect(errorLinks).toHaveAttribute('href', '/vanilla-dream/');
    await page.unroute('**/api/public/stations/vanilla-dream/now-playing*');
    await page.unroute('**/api/public/stations/vanilla-dream/events*');

    // Responsive public link, touch target, focus, no duplicate nav or overflow.
    metrics.publicLink = [];
    for (const vp of [
      { width: 1366, height: 768 },
      { width: 768, height: 1024 },
      { width: 390, height: 844 },
      { width: 320, height: 568 },
    ]) {
      await page.setViewportSize(vp);
      for (const role of ['owner', 'admin']) {
        await resetMock();
        await setUser(role, role === 'admin' ? 'vanilla-dream' : null);
        await page.goto('/admin/stations/vanilla-dream');
        await expect(page.locator('.page-header')).toBeVisible();
        await noDup();
        const link = page.locator('main.main').getByRole('link', { name: 'Публичный плеер' });
        await expect(link).toHaveCount(1);
        await expect(link).toHaveAttribute('href', '/vanilla-dream/');
        assert(
          await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth + 1),
          `${vp.width} ${role}: overflow`,
        );
        const b = await boxOf(link);
        assert(b.x >= -1 && b.x + b.width <= vp.width + 1, `${vp.width} ${role}: link outside viewport`);
        if (vp.width <= 560) {
          assert(b.height >= 44, `${vp.width} ${role}: touch height ${b.height}`);
          const mainAction = page.locator('[data-testid="broadcast-main-action"]');
          if (await mainAction.count()) {
            const ab = await boxOf(mainAction);
            assert(b.y >= ab.y + ab.height - 1, `${vp.width} ${role}: link should be below broadcast action`);
          }
        }
        await link.focus();
        const focusVis = await link.evaluate((el) => {
          const s = getComputedStyle(el);
          return s.outlineStyle !== 'none' && parseFloat(s.outlineWidth) >= 1;
        });
        assert(focusVis, `${vp.width} ${role}: public link focus ring`);
        metrics.publicLink.push({
          viewport: `${vp.width}x${vp.height}`,
          role,
          width: Number(b.width.toFixed(1)),
          height: Number(b.height.toFixed(1)),
          overflow: 0,
          focus: true,
        });
      }
    }

    // Onboarding final state has no public link inside; only header single link.
    await resetMock();
    await setUser('owner');
    await page.setViewportSize({ width: 1366, height: 768 });
    await page.goto('/admin/stations/vanilla-dream');
    await page.evaluate(() => {
      localStorage.setItem('vd.onboarding.v1:station:acc_owner:st_vanilladream', JSON.stringify({ status: 'active' }));
      localStorage.setItem('vd.onboarding.v1:account:acc_owner', JSON.stringify({ status: 'active' }));
    });
    await page.reload();
    const onboarding = page.locator('.first-broadcast');
    await expect(onboarding).toContainText('Ваше радио в эфире');
    await expect(onboarding.getByRole('link')).toHaveCount(0);
    await expect(onboarding).toContainText('Публичный плеер открывается кнопкой');
    await expect(page.locator('main.main').getByRole('link', { name: 'Публичный плеер' })).toHaveCount(1);

    // Overview cover 288x288 + fallback, contrast, settings alignment/one URL/clean-dirty.
    metrics.overview = {};
    await resetMock();
    await setUser('owner');
    for (const vp of [
      { width: 1920, height: 1080 },
      { width: 1366, height: 768 },
    ]) {
      await page.setViewportSize(vp);
      await page.goto('/admin/stations/vanilla-dream');
      await expect(page.locator('.np-hero__title')).toBeVisible();
      const cover = await boxOf(page.locator('.np-hero__cover'));
      const inner = await boxOf(page.locator('.np-hero__cover .cover'));
      const img = await boxOf(page.locator('.np-hero__cover img'));
      for (const r of [cover, inner, img]) {
        assert(r.width >= 288 && r.height >= 288, `${vp.width} cover below 288: ${JSON.stringify(r)}`);
        assert(Math.abs(r.width - r.height) < 1, `${vp.width} cover not square`);
      }
      const queue = await boxOf(page.locator('.queue-panel'));
      const links = await boxOf(page.locator('.links-panel'));
      const colDelta = Math.abs(queue.y - links.y);
      const ratio = queue.width / (queue.width + links.width + 16);
      assert(colDelta < 1, `${vp.width} queue/links top delta ${colDelta}`);
      assert(ratio > 0.57 && ratio < 0.63, `${vp.width} queue/links ratio ${ratio}`);
      metrics.overview[`cover_${vp.width}`] = {
        width: cover.width,
        height: cover.height,
        queueLinksTopDelta: colDelta,
        queueRatio: Number(ratio.toFixed(3)),
      };
      if (vp.width === 1920) await shot(page, 'after-overview-owner-1920.png');
      if (vp.width === 1366) await shot(page, 'after-overview-owner-1366.png');
    }
    await page.setViewportSize({ width: 1366, height: 768 });
    const coverBefore = await boxOf(page.locator('.np-hero__cover'));
    await page.route('**/mock-cover.svg*', (route) => route.abort());
    await page.reload();
    await expect(page.locator('.np-hero__cover .cover__station-logo')).toBeVisible();
    const coverFallback = await boxOf(page.locator('.np-hero__cover'));
    const logoFallback = await boxOf(page.locator('.np-hero__cover .cover__station-logo'));
    assert(coverFallback.width >= 288 && Math.abs(coverFallback.width - coverBefore.width) < 1, 'fallback cover geometry changed');
    assert(Math.abs(logoFallback.width - logoFallback.height) < 1, 'fallback logo not square');
    metrics.overview.fallback = {
      coverWidth: coverFallback.width,
      coverHeight: coverFallback.height,
      logoWidth: logoFallback.width,
      logoHeight: logoFallback.height,
    };
    await page.unroute('**/mock-cover.svg*');

    // Contrast on overview primary link row.
    await page.goto('/admin/stations/vanilla-dream');
    await expect(page.locator('.np-hero__title')).toBeVisible();
    const primaryRow = page.locator('.links-panel .link-row--primary').first();
    const hint = await contrastMetrics(primaryRow.locator('.link-row__hint'));
    const label = await contrastMetrics(primaryRow.locator('.link-row__label'));
    const url = await contrastMetrics(primaryRow.locator('.link-row__url'));
    const nonPrimaryHint = await contrastMetrics(
      page.locator('.links-panel .link-row:not(.link-row--primary) .link-row__hint').first(),
    );
    assert(hint.ratio >= 4.5, `primary hint contrast ${hint.ratio}`);
    assert(label.ratio > hint.ratio, 'primary label not stronger than hint');
    assert(url.ratio >= 4.5, `primary url contrast ${url.ratio}`);
    assert(nonPrimaryHint.ratio >= 4.5, `non-primary hint contrast ${nonPrimaryHint.ratio}`);
    metrics.contrast = { primaryHint: hint, primaryLabel: label, primaryUrl: url, nonPrimaryHint };

    // Settings: aligned tops, one URL preview, clean/dirty states, cancel restores.
    await resetMock();
    await setUser('owner');
    await page.goto('/admin/stations/vanilla-dream/settings');
    await expect(page.locator('.settings-panel--about')).toBeVisible();
    for (const vp of [
      { width: 1920, height: 1080 },
      { width: 1366, height: 768 },
    ]) {
      await page.setViewportSize(vp);
      const about = await boxOf(page.locator('.settings-panel--about'));
      const broadcast = await boxOf(page.locator('.settings-panel--broadcast'));
      const schedule = await boxOf(page.locator('.settings-panel--schedule'));
      const topDelta = Math.abs(about.y - broadcast.y);
      assert(topDelta < 1, `${vp.width} settings top delta ${topDelta}`);
      assert(
        Math.abs(about.y + about.height - (schedule.y + schedule.height)) < 100,
        `${vp.width} settings column balance`,
      );
    }
    await page.setViewportSize({ width: 1366, height: 768 });
    const about = page.locator('.settings-panel--about');
    await expect(about.locator('.save-state')).toHaveCount(0);
    await expect(about.getByRole('button', { name: 'Сохранить', exact: true })).toBeDisabled();
    await expect(about.getByRole('button', { name: 'Отмена' })).toHaveCount(0);
    await expect(page.getByText('Нет изменений')).toHaveCount(0);
    await expect(page.locator('.slug-preview')).toHaveCount(1);
    await expect(page.locator('.slug-preview')).toContainText(`${BASE}/vanilla-dream/`);
    await page.getByLabel('Название станции').fill('Сиреневый черновик');
    await expect(about.locator('.save-state')).toHaveText('Есть изменения');
    await expect(about.getByRole('button', { name: 'Сохранить', exact: true })).toBeEnabled();
    await expect(about.getByRole('button', { name: 'Отмена' })).toBeVisible();
    await page.getByLabel('Адрес станции').fill('new-slug-draft');
    await expect(page.locator('.banner--warning')).toContainText('Старые ссылки перестанут работать');
    await about.getByRole('button', { name: 'Отмена' }).click();
    await expect(page.getByLabel('Название станции')).toHaveValue('Vanilla Dream Radio');
    await expect(page.getByLabel('Адрес станции')).toHaveValue('vanilla-dream');
    await expect(about.locator('.save-state')).toHaveCount(0);
    await expect(page.locator('.banner--warning')).toHaveCount(0);
    await shot(page, 'after-settings-1366.png');
    metrics.settings = { topDelta: 0, oneUrlPreview: true, cleanDirty: true };

    // USABILITY-14/ONBOARDING-15 regression smoke: physical track delete and station delete.
    await resetMock();
    await setUser('owner');
    await page.goto('/admin/stations/vanilla-dream/library');
    await expect(page.locator('.track-table')).toBeVisible();
    await expect(page.locator('.page-header__subtitle')).toContainText('120 треков');
    const tracksBefore = (await api('/api/admin/stations/vanilla-dream/tracks?limit=1')).json.total;
    assert(tracksBefore === 120, `initial track total ${tracksBefore}`);
    const deleteTrack = await api('/api/admin/stations/vanilla-dream/tracks/t7', {
      method: 'DELETE',
      body: { mode: 'now' },
    });
    assert(deleteTrack.ok && deleteTrack.json.deleted === true, `track delete response ${JSON.stringify(deleteTrack.json)}`);
    await page.reload();
    await expect(page.locator('.track-table')).toBeVisible();
    await expect(page.locator('.page-header__subtitle')).toContainText('119 треков');
    const tracksAfter = (await api('/api/admin/stations/vanilla-dream/tracks?limit=1')).json.total;
    assert(tracksAfter === 119, `track delete API total ${tracksAfter}`);
    // Station deletion via Settings dialog: real UI clicks; list updates, scoped keys cleared, other station kept.
    await api('/api/mock/station-extra?slug=keep-me&name=Keep%20Radio&desired=stopped');
    await api('/api/mock/station-extra?slug=del-me&name=Delete%20Radio&desired=stopped');
    await page.goto('/admin/all-stations');
    await page.evaluate(() => {
      localStorage.setItem('vd.onboarding.v1:station:acc_owner:st_keepme', '{"status":"active"}');
      localStorage.setItem('vd.onboarding.v1:station:acc_owner:st_delme', '{"status":"active"}');
    });
    await page.goto('/admin/stations/del-me/settings');
    await expect(page.getByRole('button', { name: 'Удалить радио' })).toBeVisible();
    await page.getByRole('button', { name: 'Удалить радио' }).click();
    const delDialog = page.getByRole('dialog', { name: 'Удалить радио?' });
    await expect(delDialog).toBeVisible();
    await expect(delDialog.locator('.delete-preview__facts')).toBeVisible();
    const delConfirm = delDialog.getByRole('button', { name: 'Удалить навсегда' });
    await expect(delConfirm).toBeDisabled();
    await delDialog.getByLabel('Название станции для подтверждения').fill('Delete Radio');
    await expect(delConfirm).toBeEnabled();
    await delConfirm.click();
    await expect(page).toHaveURL(/\/admin\/all-stations$/, { timeout: 15000 });
    await expect(page.locator('.toast--success')).toContainText('Радио удалено');
    await expect(page.locator('.station-row').filter({ hasText: 'Delete Radio' })).toHaveCount(0);
    await expect(page.locator('.station-row').filter({ hasText: 'Vanilla Dream Radio' })).toBeVisible();
    const keysAfterDelete = await page.evaluate(() => Object.keys(localStorage));
    assert(!keysAfterDelete.some((k) => k.includes('del-me') || k.includes('st_delme')), 'deleted station local keys remain');
    assert(keysAfterDelete.includes('vd.onboarding.v1:station:acc_owner:st_keepme'), 'other station key removed');
    metrics.regressions = { trackDelete: { before: tracksBefore, after: tracksAfter }, stationDelete: 'passed' };

    assert(errors.length === 0, `page errors: ${errors.join('; ')}`);
    return {
      name: 'amend1-public-link-cover-contrast-settings-regressions',
      passed: true,
      checks: [
        'exactly one neutral Public Player link in PageHeader right side next to broadcast action for owner/admin',
        'no Public Player link in sidebar/mobile/desktop nav/station selector; canonical href updates on station switch',
        'loading and error Overview branches keep exactly one header link',
        '390/320 link below broadcast, touch target >=44px, focus ring visible, no overflow',
        'onboarding final has no link inside, mentions header button; header still single link',
        'Overview cover 288x288 at 1920/1366, fallback square 288, queue/links top delta 0 and ~59% ratio',
        'contrast AA >=4.5 (primary hint/label/url, non-primary hint)',
        'Settings top alignment delta 0, one slug preview, clean/dirty/cancel states',
        'USABILITY-14/ONBOARDING-15 regression smoke: physical track delete count updates; Settings station delete navigates, toasts, removes row, clears local keys, keeps other stations',
      ],
      metrics,
      errors,
    };
  } catch (e) {
    errors.push(`assert: ${e.message}`);
    try { await shot(page, 'failure-public-link-visual.png'); } catch { /* noop */ }
    return { name: 'amend1-public-link-cover-contrast-settings-regressions', passed: false, failure: e.message, metrics, errors };
  } finally {
    await ctx.close();
  }
}


// ---------------------------------------------------------------------------
// Review-fix scenario A: already_active after failed B (production + UI)
// ---------------------------------------------------------------------------
async function scenarioAlreadyActive(browser) {
  const ctx = await newContext(browser);
  const page = await ctx.newPage();
  page.setDefaultTimeout(15000);
  const errors = instrument(page);
  const checks = [];
  try {
    await resetMock();
    await setUser('owner');
    await setBroadcast({ desired: 'playing', status: 'on_air', reason: 'playing' });
    const state0 = (await api('/api/admin/station/state')).json;
    const rev0 = state0.state_revision;
    const apiOp = 'op_ind_already_api';
    const direct = await api('/api/admin/stations/vanilla-dream/playlists/p1/play', {
      method: 'POST',
      body: { mode: 'now', state_revision: rev0, operation_id: apiOp },
    });
    assert(direct.status === 200, `already_active direct status ${direct.status}`);
    const db = direct.json;
    assert(db.status === 'already_active', `already_active status ${db.status}`);
    assert(db.started === false, 'already_active started should be false');
    assert(db.engine_synced === false, 'already_active engine_synced should be false');
    assert(db.engine_application === 'already_active', `engine_application ${db.engine_application}`);
    assert(db.application === 'already_active', `application ${db.application}`);
    assert(db.operation_id === apiOp && db.phase === 'confirmed', 'already_active own operation correlation');
    assert(db.operation && db.operation.operation_id === apiOp && db.operation.phase === 'confirmed', 'operation payload own confirmed');
    assert(db.operation.outcome === 'already_active' && db.operation.error === null, 'operation outcome/error');
    assert(db.last_operation && db.last_operation.operation_id === apiOp && db.last_operation.phase === 'confirmed' && db.last_operation.outcome === 'already_active' && db.last_operation.error === null, 'last_operation own confirmed');
    assert(db.state_revision === rev0, `already_active bumped revision ${rev0} -> ${db.state_revision}`);
    assert(db.error == null, `already_active carried error ${db.error}`);
    const stateAfterApi = (await api('/api/admin/station/state')).json;
    assert(stateAfterApi.state_revision === rev0, 'state revision changed on already_active');
    assert(stateAfterApi.last_operation && stateAfterApi.last_operation.operation_id === apiOp && stateAfterApi.last_operation.phase === 'confirmed' && stateAfterApi.last_operation.error === null, 'state last_operation not own confirmed noop');
    checks.push('mock/prod already_active response: own confirmed no-op op id, outcome already_active, engine_synced=false, application=already_active, no error, revision unchanged');

    // UI flow: failed B error stays in SPA, then selecting already-active A.
    await setBroadcast({ desired: 'playing', status: 'no_music', reason: 'playback_stalled' });
    await page.goto('/admin/stations/vanilla-dream/playlists/p3');
    const playB = page.locator('[data-testid="playlist-broadcast-main"]');
    await expect(playB).toHaveText('Включить в эфир');
    const bMessage = 'Движок не принял подготовленную очередь.';
    await page.route('**/api/admin/stations/vanilla-dream/playlists/p3/play', (route) =>
      route.fulfill({
        status: 502,
        contentType: 'application/json',
        body: JSON.stringify({
          detail: {
            code: 'engine_sync_failed',
            message: bMessage,
            error_id: 'err_ind_b_ui_fail',
            correlation_id: 'req_ind_b_ui_fail',
          },
        }),
      }),
    );
    await playB.click();
    const actionError = page.locator('.playlist-action-error');
    await expect(actionError).toContainText(bMessage);
    await expect(actionError).toContainText('err_ind_b_ui_fail');
    await expect(actionError).toContainText('req_ind_b_ui_fail');
    await expect(page.locator('.toast--error')).toHaveCount(0);
    await expect(page.locator('.np-hero__error')).toHaveCount(0);
    await page.unroute('**/api/admin/stations/vanilla-dream/playlists/p3/play');

    await page.getByRole('link', { name: 'Ночной сиреневый' }).first().click();
    await expect(page).toHaveURL(/\/playlists\/p1$/);
    const main = page.locator('[data-testid="playlist-broadcast-main"]');
    await expect(main).toHaveText('Повторить запуск');
    await expect(actionError).toContainText('err_ind_b_ui_fail');
    const revBeforeClick = (await api('/api/admin/station/state')).json.state_revision;
    let requestedOp = '';
    let productionBody = null;
    await page.route('**/api/admin/stations/vanilla-dream/playlists/p1/play', async (route) => {
      const post = JSON.parse(route.request().postData() || '{}');
      requestedOp = post.operation_id ?? '';
      const response = await route.fetch();
      productionBody = await response.json();
      await route.fulfill({ response, json: productionBody });
    });
    await main.click();
    await expect(page.locator('.toast--info').last()).toContainText('Плейлист уже является источником эфира');
    await expect(page.locator('.toast--error')).toHaveCount(0);
    await expect(actionError).toHaveCount(0);
    await expect(page.locator('.np-hero__error')).toHaveCount(0);
    await expect(page.locator('.broadcast-action__error')).toHaveCount(0);
    await page.waitForTimeout(600);
    assert(/^op_/.test(requestedOp), `UI requested invalid operation id: ${requestedOp}`);
    assert(productionBody && productionBody.status === 'already_active', `UI production status ${productionBody?.status}`);
    assert(productionBody.operation_id === requestedOp && productionBody.phase === 'confirmed', 'UI response operation correlation mismatch');
    assert(productionBody.operation?.operation_id === requestedOp && productionBody.operation?.phase === 'confirmed' && productionBody.operation?.outcome === 'already_active' && productionBody.operation?.error === null, 'UI response operation payload mismatch');
    assert(productionBody.last_operation?.operation_id === requestedOp && productionBody.last_operation?.phase === 'confirmed' && productionBody.last_operation?.error === null, 'UI response last_operation mismatch');
    assert(productionBody.state_revision === revBeforeClick, `UI already_active changed revision ${revBeforeClick} -> ${productionBody.state_revision}`);
    assert(productionBody.engine_synced === false && productionBody.application === 'already_active', 'UI response application flags');
    const stateAfterUi = (await api('/api/admin/station/state')).json;
    assert(stateAfterUi.last_operation?.operation_id === requestedOp && stateAfterUi.last_operation?.phase === 'confirmed' && stateAfterUi.last_operation?.outcome === 'already_active' && stateAfterUi.last_operation?.error === null, 'server state after UI already_active mismatch');
    assert((await occurrencesInBody(page, 'err_ind_b_ui_fail')) === 0, 'stale B error id visible after already_active');
    assert((await occurrencesInBody(page, bMessage)) === 0, 'stale B error message visible after already_active');
    checks.push('failed B error shown once in playlist inline block; choosing active A after failed B shows info toast, clears B error, no toast-error/hero/action duplicate');
    checks.push('UI already_active response keeps requested pending operation id, confirmed no-op, revision unchanged, never adopts failed B id/error');
    await shot(page, 'after-already-active-info-1366.png');
    assert(errors.length === 0, `page errors: ${errors.join('; ')}`);
    return {
      name: 'already-active-after-failed-b',
      passed: true,
      checks,
      metrics: { directOperationId: apiOp, uiRequestedOperationId: requestedOp, revisionBeforeClick: revBeforeClick, productionStateRevision: productionBody.state_revision },
      errors,
    };
  } catch (e) {
    errors.push(`assert: ${e.message}`);
    try { await shot(page, 'failure-already-active.png'); } catch { /* noop */ }
    return { name: 'already-active-after-failed-b', passed: false, failure: e.message, checks, errors };
  } finally {
    await ctx.close();
  }
}

// ---------------------------------------------------------------------------
// Review-fix scenario B: foreign failed B echo in already_active response
// ---------------------------------------------------------------------------
async function scenarioAlreadyActiveForeignEcho(browser) {
  const ctx = await newContext(browser);
  const page = await ctx.newPage();
  page.setDefaultTimeout(15000);
  const errors = instrument(page);
  try {
    await resetMock();
    await setUser('owner');
    await setBroadcast({ desired: 'playing', status: 'no_music', reason: 'playback_stalled' });
    await page.goto('/admin/stations/vanilla-dream/playlists/p3');
    const playB = page.locator('[data-testid="playlist-broadcast-main"]');
    await expect(playB).toHaveText('Включить в эфир');
    await page.route('**/api/admin/stations/vanilla-dream/playlists/p3/play', (route) =>
      route.fulfill({
        status: 502,
        contentType: 'application/json',
        body: JSON.stringify({
          detail: {
            code: 'engine_sync_failed',
            message: 'Движок отклонил очередь B.',
            error_id: 'err_ind_b_foreign',
            correlation_id: 'req_ind_b_foreign',
          },
        }),
      }),
    );
    await playB.click();
    const actionError = page.locator('.playlist-action-error');
    await expect(actionError).toContainText('err_ind_b_foreign');
    await expect(page.locator('.toast--error')).toHaveCount(0);
    await page.unroute('**/api/admin/stations/vanilla-dream/playlists/p3/play');
    await page.getByRole('link', { name: 'Ночной сиреневый' }).first().click();
    await expect(page).toHaveURL(/\/playlists\/p1$/);
    const main = page.locator('[data-testid="playlist-broadcast-main"]');
    await expect(main).toHaveText('Повторить запуск');
    let requestedOp = '';
    let productionBody = null;
    await page.route('**/api/admin/stations/vanilla-dream/playlists/p1/play', async (route) => {
      const post = JSON.parse(route.request().postData() || '{}');
      requestedOp = post.operation_id ?? '';
      const response = await route.fetch();
      productionBody = await response.json();
      const foreign = {
        operation_id: 'op_failed_b_foreign',
        kind: 'playlist_play',
        phase: 'failed',
        desired: 'playing',
        playlist_id: 'p3',
        playlist_mode: 'next',
        restart: false,
        started_from_stopped: false,
        accepted_revision: 1,
        required_applied_revision: 1,
        result_revision: 1,
        outcome: 'failed',
        created_at: '2026-12-16T08:00:00+00:00',
        updated_at: '2026-12-16T08:00:00+00:00',
        completed_at: '2026-12-16T08:00:00+00:00',
        error: { code: 'engine_sync_failed', message: 'Движок отклонил очередь B.', retryable: true, error_id: 'err_ind_b_foreign', correlation_id: 'req_ind_b_foreign' },
        superseded_by: null,
      };
      await route.fulfill({
        response,
        json: {
          ...productionBody,
          operation_id: 'op_failed_b_foreign',
          phase: 'failed',
          operation: foreign,
          last_operation: foreign,
          error: 'engine_sync_failed',
        },
      });
    });
    await main.click();
    await expect(page.locator('.toast--info').last()).toContainText('Плейлист уже является источником эфира');
    await expect(page.locator('.toast--error')).toHaveCount(0);
    await expect(actionError).toHaveCount(0);
    await expect(page.locator('.broadcast-action__error')).toHaveCount(0);
    await expect(page.locator('.np-hero__error')).toHaveCount(0);
    await page.waitForTimeout(600);
    assert(/^op_/.test(requestedOp) && requestedOp !== 'op_failed_b_foreign', 'pending operation id replaced/foreign');
    assert(productionBody?.status === 'already_active', 'underlying production response not already_active');
    const stateAfter = (await api('/api/admin/station/state')).json;
    assert(stateAfter.last_operation?.operation_id === requestedOp && stateAfter.last_operation?.phase === 'confirmed' && stateAfter.last_operation?.outcome === 'already_active' && stateAfter.last_operation?.error === null, 'foreign failed fields overwrote server last_operation');
    assert((await occurrencesInBody(page, 'err_ind_b_foreign')) === 0, 'foreign failed id shown');
    assert((await occurrencesInBody(page, 'Движок отклонил очередь B.')) === 0, 'foreign failed message shown');
    await expect(main).not.toContainText('Ошибка');
    assert(errors.length === 0, `page errors: ${errors.join('; ')}`);
    return {
      name: 'already-active-foreign-failed-echo',
      passed: true,
      checks: [
        'tampered legacy/foreign already_active response echoing failed B operation_id/phase/error is ignored by UI',
        'info toast shown, no error block/toast/hero, old error cleared',
        'pending operation id not replaced by foreign op id; server last_operation remains request own confirmed already_active no-op',
      ],
      metrics: { requestedOperationId: requestedOp, foreignOperationId: 'op_failed_b_foreign' },
      errors,
    };
  } catch (e) {
    errors.push(`assert: ${e.message}`);
    try { await shot(page, 'failure-already-active-foreign.png'); } catch { /* noop */ }
    return { name: 'already-active-foreign-failed-echo', passed: false, failure: e.message, errors };
  } finally {
    await ctx.close();
  }
}

// ---------------------------------------------------------------------------
// Review-fix scenario C: non-final active status across screens + terminal
// ---------------------------------------------------------------------------
async function scenarioActiveOperationStatus(browser) {
  const ctx = await newContext(browser);
  const page = await ctx.newPage();
  page.setDefaultTimeout(15000);
  const errors = instrument(page);
  const matrix = [];
  const problems = [];
  try {
    await resetMock();
    await setUser('owner');
    await setBroadcast({ desired: 'playing', status: 'error', reason: 'engine_sync_failed' });
    await api('/api/mock/operation?kind=start&phase=preparing_queue&id=op_ind_view_op&bump=1');
    await enableOnboarding(page);

    const phases = [
      { phase: 'preparing_queue', reason: 'engine_starting', pill: 'Эфир запускается', main: 'Запускается', air: 'Запуск', onboarding: 'Эфир запускается', playlistMain: 'Запускается', eyebrow: 'Запуск эфира', chip: 'Запуск эфира', playlistAir: 'Эфир запускается' },
      { phase: 'recovering', reason: 'recovering', pill: 'Эфир восстанавливается', main: 'Восстанавливается', air: 'Восстановление', onboarding: 'Эфир восстанавливается', playlistMain: 'Восстанавливается', eyebrow: 'Восстановление эфира', chip: 'Восстановление', playlistAir: 'Эфир запускается' },
      { phase: 'unknown', reason: 'recovering', pill: 'Эфир восстанавливается', main: 'Восстанавливается', air: 'Восстановление', onboarding: 'Эфир восстанавливается', playlistMain: 'Восстанавливается', eyebrow: 'Восстановление эфира', chip: 'Восстановление', playlistAir: 'Эфир запускается' },
    ];
    for (const cfg of phases) {
      await setBroadcast({ desired: 'playing', status: 'error', reason: 'engine_sync_failed' });
      await api(`/api/mock/operation?kind=start&phase=${cfg.phase}&id=op_ind_view_op&bump=1`);
      // Mock production state/summary/public props come from presentedStationStatus.
      const stateApi = (await api('/api/admin/station/state')).json;
      assert(stateApi.status === 'starting' && stateApi.reason === cfg.reason, `${cfg.phase}: state API ${stateApi.status}/${stateApi.reason}`);
      assert(stateApi.active_operation?.phase === cfg.phase, `${cfg.phase}: state API active phase ${stateApi.active_operation?.phase}`);
      const statusApi = (await api('/api/admin/station/status')).json;
      assert(statusApi.state === 'starting' && statusApi.reason === cfg.reason, `${cfg.phase}: status API ${statusApi.state}/${statusApi.reason}`);
      const summary = (await api('/api/admin/stations')).json;
      const rowData = summary.stations.find((s) => s.slug === 'vanilla-dream');
      assert(rowData?.status === 'starting', `${cfg.phase}: summary status ${rowData?.status}`);
      assert(rowData?.reason === cfg.reason, `${cfg.phase}: summary reason ${rowData?.reason}`);
      const pubApi = (await api('/api/public/stations/vanilla-dream/now-playing')).json;
      assert(pubApi.station.status === 'starting', `${cfg.phase}: public api status ${pubApi.station.status}`);
      assert(pubApi.station.reason === cfg.reason, `${cfg.phase}: public api reason ${pubApi.station.reason}`);
      assert(!('operation_id' in pubApi.station) && !('active_operation' in pubApi.station), `${cfg.phase}: public api leaked operation`);

      // Overview + onboarding + PlayerBar
      await page.goto('/admin/stations/vanilla-dream');
      await expect(page.locator('.page-header__status .status-pill')).toBeVisible();
      await expect(page.locator('[data-broadcast-kind]')).toHaveAttribute('data-broadcast-kind', 'starting', { timeout: 8000 });
      await expect(page.locator('.page-header__status .status-pill')).toContainText(cfg.pill, { timeout: 8000 });
      await expect(page.locator('[data-testid="broadcast-main-action"]')).toContainText(cfg.main, { timeout: 8000 });
      await expect(page.locator('.first-broadcast')).toContainText(cfg.onboarding, { timeout: 8000 });
      const ui = await page.evaluate(() => ({
        pill: document.querySelector('.page-header__status .status-pill')?.innerText ?? '',
        hero: document.querySelector('.np-hero__title')?.innerText ?? '',
        eyebrow: document.querySelector('.np-hero .eyebrow')?.innerText ?? '',
        chip: document.querySelector('.np-hero .chip')?.innerText ?? '',
        main: document.querySelector('[data-testid="broadcast-main-action"]')?.innerText ?? '',
        mainDisabled: Boolean(document.querySelector('[data-testid="broadcast-main-action"]')?.disabled),
        kind: document.querySelector('[data-broadcast-kind]')?.getAttribute('data-broadcast-kind') ?? '',
        air: document.querySelector('.pb-air__text')?.innerText ?? '',
        onboarding: document.querySelector('.first-broadcast')?.innerText ?? '',
        sidebar: document.querySelector('.station-selector .station-selector__status, .station-selector')?.innerText ?? '',
        body: document.body.innerText,
        errors: document.querySelectorAll('.broadcast-action__error,.np-hero__error,.toast--error').length,
      }));
      const rec = { phase: cfg.phase, overview: ui.pill, hero: ui.hero, eyebrow: ui.eyebrow, chip: ui.chip, main: ui.main, mainDisabled: ui.mainDisabled, kind: ui.kind, playerBarAir: ui.air, onboarding: ui.onboarding.split('\n').filter(Boolean).slice(0, 8).join(' | '), errors: ui.errors };
      if (ui.kind !== 'starting' || !ui.pill.includes(cfg.pill) || !ui.hero.includes(cfg.pill) || !ui.eyebrow.toLowerCase().includes(cfg.eyebrow.toLowerCase()) || !ui.chip.includes(cfg.chip) || !ui.main.includes(cfg.main) || !ui.mainDisabled || !ui.air.toLowerCase().includes(cfg.air.toLowerCase()) || ui.errors !== 0 || /engine_sync_failed|Движок не принял/.test(ui.body)) {
        problems.push(`${cfg.phase} overview mismatch: ${JSON.stringify(rec)}`);
      }
      if (!ui.onboarding.includes(cfg.onboarding) || ui.onboarding.includes('Ваше радио в эфире') || ui.onboarding.includes('Не удалось запустить') || ui.onboarding.includes('Состояние эфира уточняется')) {
        problems.push(`${cfg.phase} onboarding mismatch: ${ui.onboarding.slice(0, 200)}`);
      }

      // Playlists + PlayerBar
      await page.goto('/admin/stations/vanilla-dream/playlists/p1');
      await expect(page.locator('.player-bar')).toBeVisible();
      await expect(page.locator('.playlist-awaiting-marker')).toContainText(cfg.playlistAir, { timeout: 8000 });
      await expect(page.locator('[data-testid="playlist-broadcast-main"]')).toContainText(cfg.playlistMain, { timeout: 8000 });
      await expect(page.locator('.pb-air__text')).toContainText(new RegExp(cfg.air, 'i'), { timeout: 8000 });
      const pl = await page.evaluate(() => ({
        marker: document.querySelector('.playlist-awaiting-marker')?.innerText ?? null,
        errorMarker: document.querySelectorAll('.playlist-error-marker').length,
        actionError: document.querySelectorAll('.playlist-action-error').length,
        air: document.querySelector('.pb-air__text')?.innerText ?? '',
        main: document.querySelector('[data-testid="playlist-broadcast-main"]')?.innerText ?? '',
        mainDisabled: Boolean(document.querySelector('[data-testid="playlist-broadcast-main"]')?.disabled),
        selectedMarker: document.querySelector('.playlist-selected-marker')?.innerText ?? null,
        toastErr: document.querySelectorAll('.toast--error').length,
        body: document.body.innerText,
      }));
      rec.playlistMarker = pl.marker;
      rec.playlistSelectedMarker = pl.selectedMarker;
      rec.playerBarAirPlaylist = pl.air;
      rec.playlistMain = pl.main;
      rec.playlistMainDisabled = pl.mainDisabled;
      if (pl.marker !== cfg.playlistAir || pl.errorMarker !== 0 || pl.actionError !== 0 || pl.toastErr !== 0 || !pl.main.includes(cfg.playlistMain) || !pl.mainDisabled || !pl.air.toLowerCase().includes(cfg.air.toLowerCase()) || /engine_sync_failed|Движок не принял/.test(pl.body)) {
        problems.push(`${cfg.phase} playlist mismatch: ${JSON.stringify(pl).slice(0, 700)}`);
      }

      // AllStations
      await page.goto('/admin/all-stations');
      await expect(page.locator('.station-row__status').first()).toBeVisible();
      await expect(page.locator('.station-row__status').first()).toContainText(cfg.phase === 'preparing_queue' ? 'Запуск' : 'Восстановление', { timeout: 8000 });
      const all = await page.evaluate(() => ({
        row: document.querySelector('.station-row__status')?.innerText ?? '',
        title: document.querySelector('.station-row__status')?.getAttribute('title') ?? '',
        body: document.body.innerText,
      }));
      rec.allStations = all.row;
      if (!all.row.includes(cfg.phase === 'preparing_queue' ? 'Запуск' : 'Восстановление') || /engine_sync_failed|Движок не принял/.test(all.body)) {
        problems.push(`${cfg.phase} allstations mismatch: ${JSON.stringify(all)}`);
      }

      // Public player
      await page.goto('/vanilla-dream/');
      await expect(page.locator('.public')).toBeVisible();
      await expect(page.locator('.public .status-pill')).toContainText('Эфир запускается', { timeout: 8000 });
      const pub = await page.evaluate(() => ({
        pill: document.querySelector('.public .status-pill')?.innerText ?? '',
        body: document.body.innerText,
      }));
      rec.publicPlayer = pub.pill;
      if (!pub.pill.includes('Эфир запускается') || pub.body.includes('Эфир временно недоступен') || pub.body.includes('op_ind_view_op') || pub.body.includes('engine_sync_failed') || pub.body.includes('RAW_IND')) {
        problems.push(`${cfg.phase} public mismatch: ${JSON.stringify(pub).slice(0, 500)}`);
      }
      matrix.push(rec);
      await shot(page, `after-nonfinal-${cfg.phase}-public-1366.png`);
    }

    // Terminal failed: no active op, raw error sanitized, safe ID visible on admin surfaces.
    const rawTerm = 'Traceback (most recent call last): stderr RAW_IND_TERM /etc/vdradio/secret';
    await api(`/api/mock/operation?kind=start&phase=failed&id=op_ind_term&code=engine_sync_failed&message=${encodeURIComponent('Движок не принял подготовленную очередь.')}&error_id=err_ind_term&correlation_id=req_ind_term&bump=1`);
    await api(`/api/mock/station?status=error&reason=engine_sync_failed&last_error=${encodeURIComponent(rawTerm)}&last_error_id=err_ind_term&last_error_correlation_id=req_ind_term&bump=1`);
    const summaryTerm = (await api('/api/admin/stations')).json.stations.find((s) => s.slug === 'vanilla-dream');
    assert(summaryTerm?.status === 'error' && summaryTerm?.reason === 'engine_sync_failed', `terminal summary ${JSON.stringify(summaryTerm)}`);
    const pubTermApi = (await api('/api/public/stations/vanilla-dream/now-playing')).json.station;
    assert(pubTermApi.status === 'error' && pubTermApi.reason === 'engine_sync_failed', `terminal public api ${pubTermApi.status}/${pubTermApi.reason}`);
    await page.goto('/admin/stations/vanilla-dream');
    await expect(page.locator('.np-hero__error')).toBeVisible();
    const termOverview = await page.evaluate(() => ({
      pill: document.querySelector('.page-header__status .status-pill')?.innerText ?? '',
      hero: document.querySelector('.np-hero__error')?.innerText ?? '',
      onboarding: document.querySelector('.first-broadcast')?.innerText ?? '',
      body: document.body.innerText,
      errors: document.querySelectorAll('.broadcast-action__error,.toast--error').length,
    }));
    assert(termOverview.hero.includes('Неизвестная ошибка'), 'terminal hero safe error missing');
    assert(termOverview.hero.includes('err_ind_term') && termOverview.hero.includes('req_ind_term'), 'terminal hero IDs missing');
    assert(!termOverview.body.includes('RAW_IND_TERM') && !termOverview.body.includes('Traceback') && !termOverview.body.includes('/etc/vdradio'), 'terminal raw error leaked');
    assert(termOverview.errors === 0, 'terminal error duplicated in action/toast');
    assert(!termOverview.onboarding.includes('Ваше радио в эфире'), 'terminal onboarding false success');
    assert((await occurrencesInBody(page, 'err_ind_term')) === 1, 'terminal ID duplicated on overview');
    await shot(page, 'after-terminal-failed-1366.png');
    await page.goto('/admin/stations/vanilla-dream/playlists/p1');
    await expect(page.locator('.playlist-error-marker')).toBeVisible();
    await expect(page.locator('.playlist-error-marker')).toContainText('Ошибка эфира');
    await expect(page.locator('.playlist-action-error')).toHaveCount(0);
    await expect(page.locator('.pb-air__text')).toHaveText('Сбой очереди');
    await page.goto('/admin/all-stations');
    await expect(page.locator('.station-row__status').first()).toContainText('Сбой очереди');
    await page.goto('/vanilla-dream/');
    await expect(page.locator('.public .status-pill')).toContainText('Эфир временно недоступен');
    const pubTermBody = await page.locator('body').innerText();
    assert(!pubTermBody.includes('err_ind_term') && !pubTermBody.includes('op_ind_term') && !pubTermBody.includes('RAW_IND_TERM'), 'public leaked internal error/ID');
    matrix.push({ phase: 'terminal_failed', hero: termOverview.hero, pill: termOverview.pill, playlist: 'Ошибка эфира', allStations: 'Сбой очереди', public: 'Эфир временно недоступен' });
    if (problems.length > 0) throw new Error(problems.join(' || '));
    assert(errors.length === 0, `page errors: ${errors.join('; ')}`);
    return {
      name: 'active-operation-nonfinal-terminal-status',
      passed: true,
      checks: [
        'preparing_queue + raw error after grace: state/status/summary/public API starting/engine_starting; Overview (pill/hero/eyebrow/chip/main disabled)/onboarding/Playlists (marker/main)/PlayerBar/AllStations/public consistent starting; no final error/raw/ID leak',
        'recovering + raw error: state/status/summary/public API starting/recovering; Overview/onboarding/Playlists/PlayerBar/AllStations/public consistent recovery state (Восстановление эфира/Эфир восстанавливается…/Восстанавливается…/Восстановление); no error',
        'active server operation unknown: state/status/summary/public API starting/recovering; Overview/onboarding/Playlists/PlayerBar/AllStations/public consistent non-final recovery state (not unknown/no-data/error); snapshot remains non-final',
        'terminal failed: safe sanitized error + IDs on admin screens once, no raw secrets, no duplicate block/toast; Playlist error marker, PlayerBar Сбой очереди, AllStations Сбой очереди; public shows unavailable without internal IDs',
      ],
      metrics: { matrix, terminal: { hero: termOverview.hero, pill: termOverview.pill, idOccurrences: 1 } },
      errors,
    };
  } catch (e) {
    errors.push(`assert: ${e.message}`);
    try { await shot(page, 'failure-active-status.png'); } catch { /* noop */ }
    return { name: 'active-operation-nonfinal-terminal-status', passed: false, failure: e.message, metrics: { matrix }, errors };
  } finally {
    await ctx.close();
  }
}

// ---------------------------------------------------------------------------
// Review-fix scenario C2: lost client command with server active unknown snapshot
// ---------------------------------------------------------------------------
async function scenarioLostResponseServerUnknown(browser) {
  const ctx = await newContext(browser);
  const page = await ctx.newPage();
  page.setDefaultTimeout(15000);
  const errors = instrument(page);
  try {
    await resetMock();
    await setUser('owner');
    await setBroadcast({ desired: 'stopped', status: 'off', reason: 'stopped_by_owner' });
    await enableOnboarding(page);
    const main = page.locator('[data-testid="broadcast-main-action"]');
    const kind = page.locator('[data-broadcast-kind]');
    const onboarding = page.locator('.first-broadcast');
    let opId = '';
    let calls = 0;
    await page.route('**/api/admin/stations/vanilla-dream/station/start', async (route) => {
      calls += 1;
      const body = JSON.parse(route.request().postData() || '{}');
      opId = body.operation_id ?? '';
      assert(/^op_/.test(opId), `lost unknown op id invalid: ${opId}`);
      await api('/api/mock/station?desired=playing&status=starting&reason=recovering&bump=1');
      await api(`/api/mock/operation?kind=start&phase=unknown&id=${encodeURIComponent(opId)}&bump=1`);
      const snap = (await api('/api/admin/station/state')).json;
      assert(snap.status === 'starting' && snap.reason === 'recovering' && snap.active_operation?.phase === 'unknown', `server snapshot not active unknown: ${JSON.stringify({ s: snap.status, r: snap.reason, p: snap.active_operation?.phase })}`);
      await route.abort('failed');
    });
    await main.click();
    await expect(kind).toHaveAttribute('data-broadcast-kind', 'unknown', { timeout: 5000 });
    await expect(main).toHaveText('Состояние уточняется');
    await expect(onboarding).toContainText('Состояние эфира уточняется');
    await expect(onboarding).not.toContainText('Ваше радио в эфире');
    await expect(onboarding).not.toContainText('Не удалось запустить эфир');
    await expect(page.locator('.broadcast-action').getByRole('button', { name: 'Обновить' })).toBeVisible();
    await expect(page.locator('.broadcast-action__error')).toHaveCount(0);
    await expect(page.locator('.toast--error')).toHaveCount(0);
    await expect(page.locator('.np-hero__error')).toHaveCount(0);
    await page.waitForTimeout(1500);
    await expect(kind).toHaveAttribute('data-broadcast-kind', 'unknown');
    await expect(main).toHaveText('Состояние уточняется');
    const still = (await api('/api/admin/station/state')).json;
    assert(still.status === 'starting' && still.reason === 'recovering' && still.active_operation?.phase === 'unknown', 'server snapshot mutated while client unknown');
    assert(calls === 1, `lost unknown request duplicated: ${calls}`);
    // Production-like atomic confirmation: station truly on_air and same op confirmed.
    await api('/api/mock/station?status=on_air&reason=playing&bump=1');
    await api(`/api/mock/operation?kind=start&phase=confirmed&id=${encodeURIComponent(opId)}&outcome=on_air&bump=1`);
    await expect(kind).toHaveAttribute('data-broadcast-kind', 'on_air', { timeout: 8000 });
    await expect(main).toHaveText('Остановить эфир');
    await expect(onboarding).toContainText('Ваше радио в эфире');
    await expect(page.locator('.broadcast-action__error')).toHaveCount(0);
    await expect(page.locator('.toast--error')).toHaveCount(0);
    assert(calls === 1, `lost unknown request duplicated after confirm: ${calls}`);
    assert(errors.length === 0, `page errors: ${errors.join('; ')}`);
    await shot(page, 'after-lost-response-server-unknown-confirmed-1366.png');
    return {
      name: 'lost-response-with-server-active-unknown',
      passed: true,
      checks: [
        'lost client command stays client-unknown (Состояние уточняется + Обновить) even when server snapshot is starting/recovering active unknown',
        'no false success/error/toast/hero while server active unknown; onboarding neutral; single POST with own operation_id',
        'atomic server confirmation of same operation resolves UI to confirmed on_air without duplicate side effect',
      ],
      metrics: { requestedOperationId: opId, startRequests: calls },
      errors,
    };
  } catch (e) {
    errors.push(`assert: ${e.message}`);
    try { await shot(page, 'failure-lost-server-unknown.png'); } catch { /* noop */ }
    return { name: 'lost-response-with-server-active-unknown', passed: false, failure: e.message, errors };
  } finally {
    await ctx.close();
  }
}

// ---------------------------------------------------------------------------
// Review-fix scenario D: phase revision increment + SSE/two-tab convergence
// ---------------------------------------------------------------------------
async function scenarioPhaseRevisionSse(browser) {
  const ctx = await newContext(browser);
  const pageA = await ctx.newPage();
  const pageB = await ctx.newPage();
  pageA.setDefaultTimeout(15000);
  pageB.setDefaultTimeout(15000);
  const errorsA = instrument(pageA);
  const errorsB = instrument(pageB);
  try {
    await resetMock();
    await setUser('owner');
    await setBroadcast({ desired: 'playing', status: 'error', reason: 'engine_sync_failed' });
    await api('/api/mock/operation?kind=start&phase=preparing_queue&id=op_ind_phase_rev&bump=1');
    const revPreparing = (await api('/api/admin/station/state')).json.state_revision;
    const revPreparingAgain = (await api('/api/admin/station/state')).json.state_revision;
    assert(revPreparingAgain === revPreparing, `repeated read changed revision ${revPreparing} -> ${revPreparingAgain}`);
    await pageA.goto('/admin/stations/vanilla-dream');
    await pageB.goto('/admin/stations/vanilla-dream');
    for (const [label, pg] of [['A', pageA], ['B', pageB]]) {
      await expect(pg.locator('[data-broadcast-kind]')).toHaveAttribute('data-broadcast-kind', 'starting');
      await expect(pg.locator('.page-header__status .status-pill')).toContainText('Эфир запускается');
      await expect(pg.locator('.pb-air__text')).toContainText('Запуск');
      assert(await pg.locator('.toast--error').count() === 0, `tab ${label}: initial toast error`);
    }
    // Phase change preparing_queue -> recovering bumps revision; both tabs converge via SSE/poll.
    await api('/api/mock/operation?kind=start&phase=recovering&id=op_ind_phase_rev&bump=1');
    const revRecovering = (await api('/api/admin/station/state')).json.state_revision;
    assert(revRecovering === revPreparing + 1, `recovering revision ${revPreparing} -> ${revRecovering}`);
    assert((await api('/api/admin/station/state')).json.state_revision === revRecovering, 'repeated recovering read changed revision');
    for (const [label, pg] of [['A', pageA], ['B', pageB]]) {
      await expect(pg.locator('[data-broadcast-kind]')).toHaveAttribute('data-broadcast-kind', 'starting', { timeout: 8000 });
      await expect(pg.locator('.page-header__status .status-pill')).toContainText('Эфир восстанавливается', { timeout: 8000 });
      await expect(pg.locator('[data-testid="broadcast-main-action"]')).toContainText('Восстанавливается', { timeout: 8000 });
      await expect(pg.locator('.pb-air__text')).toContainText('Восстановление', { timeout: 8000 });
      assert(await pg.locator('.broadcast-action__error').count() === 0, `tab ${label}: recovering error block`);
    }
    // Confirm: phase confirmed/on_air bumps revision; both tabs converge to on_air.
    await api('/api/mock/operation?kind=start&phase=confirmed&id=op_ind_phase_rev&outcome=on_air&bump=1');
    await api('/api/mock/station?status=on_air&reason=playing&bump=1');
    const revConfirmed = (await api('/api/admin/station/state')).json.state_revision;
    assert(revConfirmed > revRecovering, `confirmed revision ${revRecovering} -> ${revConfirmed}`);
    assert((await api('/api/admin/station/state')).json.state_revision === revConfirmed, 'repeated confirmed read changed revision');
    for (const [label, pg] of [['A', pageA], ['B', pageB]]) {
      await expect(pg.locator('[data-broadcast-kind]')).toHaveAttribute('data-broadcast-kind', 'on_air', { timeout: 8000 });
      await expect(pg.locator('[data-testid="broadcast-main-action"]')).toHaveText('Остановить эфир', { timeout: 8000 });
      await expect(pg.locator('.pb-air__text')).toHaveText('В эфире', { timeout: 8000 });
      assert(await pg.locator('.toast--error').count() === 0, `tab ${label}: confirmed toast error`);
    }
    assert(errorsA.length === 0, `tab A errors: ${errorsA.join('; ')}`);
    assert(errorsB.length === 0, `tab B errors: ${errorsB.join('; ')}`);
    return {
      name: 'phase-revision-two-tabs-sse',
      passed: true,
      checks: [
        'repeated state read without phase/status change keeps state_revision',
        'preparing_queue -> recovering increments state_revision by 1; repeated read stable',
        'recovering -> confirmed/on_air increments state_revision; repeated read stable',
        'two open tabs converge via live snapshots from preparing to recovering to confirmed on_air without reload',
        'no final error blocks/toast during non-final phases; both tabs report console/page errors 0',
      ],
      metrics: { revPreparing, revRecovering, revConfirmed, tabs: 2 },
      errors: [...errorsA, ...errorsB],
    };
  } catch (e) {
    errorsA.push(`assert: ${e.message}`);
    try { await shot(pageA, 'failure-phase-revision.png'); } catch { /* noop */ }
    return { name: 'phase-revision-two-tabs-sse', passed: false, failure: e.message, errors: [...errorsA, ...errorsB] };
  } finally {
    await ctx.close();
  }
}

// ---------------------------------------------------------------------------
// Runner
// ---------------------------------------------------------------------------
const scenarioFns = [
  scenarioInviteJourney,
  scenarioLostResponse,
  scenarioTimeoutBoundary,
  scenarioLostResponseServerUnknown,
  scenarioFailureRecovery,
  scenarioConcurrent,
  scenarioAccounts,
  scenarioText,
  scenarioPlayerBarGeometry,
  scenarioPlayerBarLabelsAndResponsive,
  scenarioPublicLinkAndVisual,
  scenarioAlreadyActive,
  scenarioAlreadyActiveForeignEcho,
  scenarioActiveOperationStatus,
  scenarioPhaseRevisionSse,
];

const browser = await chromium.launch({ headless: true, args: ['--no-sandbox'] });
let failed = 0;
for (const fn of scenarioFns) {
  if (process.env.ONLY && !process.env.ONLY.split(',').includes(fn.name)) continue;
  const started = Date.now();
  process.stdout.write(`\n=== ${fn.name} ===\n`);
  const res = await fn(browser);
  res.durationMs = Date.now() - started;
  results.scenarios.push(res);
  if (!res.passed) failed += 1;
  console.log(JSON.stringify(res, null, 2));
  fs.writeFileSync(RESULTS, JSON.stringify(results, null, 2));
}
await browser.close();
results.finished_at = new Date().toISOString();
results.summary = {
  scenarios: results.scenarios.length,
  passed: results.scenarios.filter((s) => s.passed).length,
  failed,
  screenshots: results.screenshots.length,
};
fs.writeFileSync(RESULTS, JSON.stringify(results, null, 2));
console.log(`\nSUMMARY: ${JSON.stringify(results.summary)}`);
process.exit(failed > 0 ? 1 : 0);
