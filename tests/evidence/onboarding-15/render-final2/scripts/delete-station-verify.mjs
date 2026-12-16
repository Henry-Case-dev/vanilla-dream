import { chromium, request as pwRequest } from '/scratch/vdr-o15-render/frontend/node_modules/playwright/index.mjs';
import fs from 'node:fs';
import path from 'node:path';

const BASE = 'http://127.0.0.1:4201';
const OUT = '/scratch/vdr-o15-render/tests/evidence/onboarding15-render-final2';
const SHOTS = path.join(OUT, 'shots');
fs.mkdirSync(SHOTS, { recursive: true });
const MP3_BUF = fs.readFileSync('/tmp/opencode/o15-render-final2/verify-tone.mp3');
const COOKIE = { cookie: 'mock_session=1' };
const results = {
  base: BASE,
  candidate: '293c22848efa55a2edd9e28e9d6ec6a35bdf5d58',
  ticket: 'PROD-213-01',
  started_at: new Date().toISOString(),
  scenarios: {},
  errors: [],
};
const api = await pwRequest.newContext({ baseURL: BASE });
async function getJson(p) { const r = await api.get(p, { headers: COOKIE }); if (!r.ok()) throw new Error(`GET ${p} ${r.status()}`); return r.json(); }
async function reset() { const r = await api.get('/api/mock/reset'); if (!r.ok()) throw new Error('reset'); }
async function setDeleteConfig(mode = 'ok', delay = 0) { const r = await api.get(`/api/mock/c?station_delete_mode=${mode}&station_delete_delay_ms=${delay}`); if (!r.ok()) throw new Error('mock c'); return r.json(); }
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
async function waitFn(fn, { timeout = 15000, label = 'condition', interval = 100 } = {}) {
  const start = Date.now(); let last;
  while (Date.now() - start < timeout) {
    try { last = await fn(); if (last) return last; } catch (e) { last = e; }
    await sleep(interval);
  }
  throw new Error(`Timeout waiting for ${label}; last=${last}`);
}
function check(cond, msg) { if (!cond) throw new Error(`CHECK FAILED: ${msg}`); }
async function waitVisible(locator, label, timeout = 15000) { await locator.first().waitFor({ state: 'visible', timeout }).catch(() => { throw new Error(`Not visible: ${label}`); }); }
async function waitHidden(locator, label, timeout = 15000) { await locator.first().waitFor({ state: 'hidden', timeout }).catch(() => { throw new Error(`Still visible: ${label}`); }); }
async function waitText(locator, text, label, timeout = 15000) { await waitFn(async () => (await locator.first().innerText().catch(() => '')).includes(text), { timeout, label: `${label} "${text}"` }); }
async function shot(page, name) { await page.screenshot({ path: path.join(SHOTS, name) }); }
async function overflow(page) {
  return page.evaluate(() => {
    const vw = document.documentElement.clientWidth; const bad = [];
    const clipped = (el) => { let p = el.parentElement; while (p && p !== document.body) { if (/(hidden|clip|auto|scroll)/.test(getComputedStyle(p).overflowX)) return true; p = p.parentElement; } return false; };
    for (const el of document.querySelectorAll('body *')) {
      const r = el.getBoundingClientRect(); if (!r.width || getComputedStyle(el).position === 'fixed') continue; if (clipped(el)) continue;
      if (r.right > vw + 1 || r.left < -1) { bad.push({ tag: el.tagName, cls: String(el.className).slice(0, 60), left: Math.round(r.left), right: Math.round(r.right) }); if (bad.length > 8) break; }
    }
    return { docOverflow: document.documentElement.scrollWidth - document.documentElement.clientWidth, innerWidth: window.innerWidth, clientWidth: vw, bad };
  });
}
async function createOwnerStation(name, slug, withTrack = false) {
  const c = await api.post('/api/admin/stations', { headers: COOKIE, data: { name, slug } });
  check(c.status() === 201, `create station ${slug} status ${c.status()}`);
  if (withTrack) {
    const up = await api.post(`/api/admin/stations/${slug}/tracks/upload`, { headers: COOKIE, multipart: { file: { name: 'one-track.mp3', mimeType: 'audio/mpeg', buffer: MP3_BUF } } });
    check(up.ok(), `upload ${slug} ${up.status()}`);
    const j = await up.json();
    check(j.status === 'added', `upload status ${j.status}`);
  }
  const list = await getJson('/api/admin/stations');
  const st = list.stations.find((s) => s.slug === slug);
  check(Boolean(st?.id), `station id ${slug}`);
  const tr = await (await api.get(`/api/admin/stations/${slug}/tracks?limit=1`, { headers: COOKIE })).json();
  check(tr.library.count === (withTrack ? 1 : 0), `tracks count ${slug} ${tr.library.count}`);
  return st;
}
async function seedScopedKeys(page, stationId, slug) {
  await page.goto(`${BASE}/admin/all-stations`);
  await waitVisible(page.getByRole('heading', { name: 'Все станции' }), 'all stations seed');
  await page.evaluate(({ stationId, slug }) => {
    localStorage.clear();
    sessionStorage.clear();
    localStorage.setItem(`vd.onboarding.v1:station:acc_owner:${encodeURIComponent(stationId)}`, JSON.stringify({ status: 'active' }));
    localStorage.setItem(`vd.onboarding.v1:station:acc_other:${encodeURIComponent(stationId)}`, JSON.stringify({ status: 'skipped' }));
    localStorage.setItem('vd.onboarding.v1:station:acc_owner:st_keep', JSON.stringify({ status: 'completed' }));
    localStorage.setItem('vd.onboarding.v1:account:acc_owner', JSON.stringify({ status: 'active' }));
    sessionStorage.setItem('vd.admin.station', slug);
  }, { stationId, slug });
  await page.goto(`${BASE}/admin/all-stations`);
  await waitVisible(page.getByRole('heading', { name: 'Все станции' }), 'all stations seeded');
}
async function stateSnapshot(page, stationId, slug) {
  return page.evaluate(({ stationId, slug }) => {
    const keys = Object.keys(localStorage).filter((k) => k.startsWith('vd.onboarding.v1'));
    const all = Object.keys(localStorage);
    return {
      onboardingKeys: keys,
      hasStationIdKey: keys.some((k) => k.includes(stationId)),
      hasSlugKey: all.some((k) => k.includes(slug)),
      onboardingHasSlug: keys.some((k) => k.includes(slug)),
      nonOnboardingSlugKeys: all.filter((k) => !k.startsWith('vd.onboarding.v1') && k.includes(slug)),
      keepKey: keys.some((k) => k.includes('st_keep')),
      accountKey: localStorage.getItem('vd.onboarding.v1:account:acc_owner'),
      sessionStation: sessionStorage.getItem('vd.admin.station'),
      terminalSeen: Boolean(window.__terminalSeen),
    };
  }, { stationId, slug });
}
async function installTerminalWatcher(page) {
  await page.evaluate(() => {
    window.__terminalSeen = document.body.innerText.includes('Станция не найдена или удалена');
    if (window.__terminalObs) window.__terminalObs.disconnect();
    window.__terminalObs = new MutationObserver(() => {
      if (document.body.innerText.includes('Станция не найдена или удалена')) window.__terminalSeen = true;
    });
    window.__terminalObs.observe(document.body, { childList: true, subtree: true, characterData: true });
  });
}
function observeDeletion(page, slug) {
  const act = { deleteStarted: false, deleteFinished: false, deleteStatus: null, deleteBody: null, background404: [], listWithoutStation: 0, authWithoutStation: 0, deleteRequests: 0, deleteBodies: [] };
  page.on('request', (req) => {
    if (req.method() === 'DELETE' && new URL(req.url()).pathname === `/api/admin/stations/${slug}`) {
      act.deleteRequests += 1; act.deleteStarted = true;
    }
  });
  page.on('response', (res) => {
    const req = res.request(); const path = new URL(res.url()).pathname;
    if (req.method() === 'DELETE' && path === `/api/admin/stations/${slug}`) {
      act.deleteFinished = true; act.deleteStatus = res.status();
      void res.json().then((b) => { act.deleteBody = b; act.deleteBodies.push(b); }).catch(() => {});
      return;
    }
    if (!act.deleteStarted || act.deleteFinished) return;
    if (res.status() === 404 && (path.startsWith(`/api/admin/stations/${slug}`) || path.startsWith(`/api/public/stations/${slug}`))) {
      act.background404.push({ path, status: res.status() });
    }
    if (req.method() === 'GET' && path === '/api/admin/stations') {
      void res.json().then((b) => { const arr = Array.isArray(b?.stations) ? b.stations : []; if (!arr.some((s) => s.slug === slug)) act.listWithoutStation += 1; }).catch(() => {});
    }
    if (req.method() === 'GET' && path === '/api/auth/me') {
      void res.json().then((b) => { const arr = Array.isArray(b?.stations) ? b.stations : []; if (!arr.some((s) => s.slug === slug)) act.authWithoutStation += 1; }).catch(() => {});
    }
  });
  return act;
}
const browser = await chromium.launch({ executablePath: '/usr/bin/chromium', args: ['--no-sandbox'] });
async function newOwnerContext(viewport = { width: 1366, height: 768 }) {
  const context = await browser.newContext({ viewport });
  await context.addCookies([{ name: 'mock_session', value: '1', url: BASE }]);
  const page = await context.newPage();
  const errors = [];
  page.on('pageerror', (e) => errors.push(`pageerror: ${e.message}`));
  page.on('console', (m) => { if (m.type() === 'error' && !m.text().includes('Failed to load resource')) errors.push(`console: ${m.text()}`); });
  return { context, page, errors };
}
async function runScenario(name, fn) {
  const entry = { status: 'running', started_at: new Date().toISOString(), checks: {}, screenshots: [] };
  results.scenarios[name] = entry;
  try { await reset(); await fn(entry); entry.status = 'pass'; }
  catch (e) { entry.status = 'fail'; entry.error = String(e?.message ?? e); results.errors.push({ scenario: name, error: entry.error }); console.error(`[FAIL] ${name}: ${entry.error}`); }
  finally { entry.finished_at = new Date().toISOString(); console.log(`[${entry.status.toUpperCase()}] ${name}`); }
}

// S1 — Settings delete with track, seeded scoped keys, production-like 404/refresh during DELETE
await runScenario('settings_delete_track_seeded_keys_1366', async (entry) => {
  await reset();
  const { context, page, errors } = await newOwnerContext({ width: 1366, height: 768 });
  try {
    const station = await createOwnerStation('Удаляемое с треком', 'prod-delete-track', true);
    await seedScopedKeys(page, station.id, station.slug);
    await page.goto(`${BASE}/admin/stations/${station.slug}/settings`);
    await waitVisible(page.getByRole('heading', { name: 'Настройки', exact: true }), 'settings heading');
    const before = await stateSnapshot(page, station.id, station.slug);
    check(before.hasStationIdKey && before.keepKey && before.sessionStation === station.slug, `seeded state: ${JSON.stringify(before)}`);
    await setDeleteConfig('ok', 2500);
    const activity = observeDeletion(page, station.slug);
    await installTerminalWatcher(page);
    await page.getByRole('button', { name: 'Удалить радио' }).click();
    const dialog = page.getByRole('dialog', { name: 'Удалить радио?' });
    await waitVisible(dialog, 'delete dialog');
    const previewText = await dialog.locator('.delete-preview__facts').innerText();
    check(previewText.includes('1 трек'), `preview 1 track: ${previewText}`);
    await sleep(300);
    await shot(page, 'del-01-settings-preview-track-1366x768.png');
    await dialog.getByLabel('Название станции для подтверждения').fill('Удаляемое с треком');
    await sleep(250);
    await shot(page, 'del-02-settings-confirm-track-1366x768.png');
    const delBtn = dialog.getByRole('button', { name: 'Удалить навсегда' });
    await waitFn(async () => delBtn.isEnabled(), { timeout: 5000, label: 'delete enabled' });
    await delBtn.click();
    await waitFn(() => activity.background404.length > 0, { timeout: 6000, label: 'background 404 during delete' });
    await waitFn(() => activity.listWithoutStation > 0 || activity.authWithoutStation > 0, { timeout: 6000, label: 'station list/auth missing during delete' });
    check(await dialog.isVisible(), 'dialog stays visible in-flight');
    check(new URL(page.url()).pathname === `/admin/stations/${station.slug}/settings`, `URL stays settings in-flight: ${page.url()}`);
    check((await page.getByText('Станция не найдена или удалена').count()) === 0, 'no terminal not-found in-flight');
    check((await page.locator('.toast--success').count()) === 0, 'no success toast in-flight');
    const meDuring = await (await api.get('/api/auth/me', { headers: COOKIE })).json();
    check(!meDuring.stations.some((s) => s.slug === station.slug || s.id === station.id), `auth/me stations excludes deleting station: ${JSON.stringify(meDuring.stations.map((s) => s.slug))}`);
    await sleep(200);
    await shot(page, 'del-03-settings-inflight-1366x768.png');
    const inFlightState = await stateSnapshot(page, station.id, station.slug);
    check(inFlightState.hasStationIdKey && inFlightState.sessionStation === station.slug && !inFlightState.terminalSeen, `state kept in-flight: ${JSON.stringify(inFlightState)}`);
    await waitFn(() => activity.deleteBody !== null, { timeout: 8000, label: 'delete response body' });
    check(activity.deleteStatus === 200 && activity.deleteBody?.station_dir_removed === true && activity.deleteBody?.deleted_station_id === station.id, `DELETE 200 body: ${activity.deleteStatus} ${JSON.stringify(activity.deleteBody)}`);
    await page.waitForURL(/\/admin\/all-stations$/, { timeout: 10000 });
    await waitVisible(page.getByRole('heading', { name: 'Все станции' }), 'all stations after delete');
    const after = await stateSnapshot(page, station.id, station.slug);
    const toastText = await page.locator('.toast--success').last().innerText().catch(() => '');
    await shot(page, 'del-04-settings-after-success-1366x768.png');
    check(!activity.terminalSeen && (await page.getByText('Станция не найдена или удалена').count()) === 0, 'no terminal screen after success');
    check((await page.locator('.station-row').filter({ hasText: 'Удаляемое с треком' }).count()) === 0, 'deleted station absent from all-stations');
    check(toastText.includes('Радио удалено'), `success toast: ${toastText}`);
    check(!after.hasStationIdKey && !after.hasSlugKey && after.keepKey && after.sessionStation === null && !after.terminalSeen, `state cleanup after success: ${JSON.stringify(after)}`);
    const authMe = await (await api.get('/api/auth/me', { headers: COOKIE })).json();
    check(!authMe.stations.some((s) => s.slug === station.slug || s.id === station.id), 'auth/me stations updated');
    // reload and back do not restore deleted station
    await page.reload();
    await waitVisible(page.getByRole('heading', { name: 'Все станции' }), 'reload all stations');
    check((await page.locator('.station-row').filter({ hasText: 'Удаляемое с треком' }).count()) === 0, 'reload does not restore station');
    await page.goBack().catch(() => {});
    await sleep(300);
    check(!new URL(page.url()).pathname.includes(`/admin/stations/${station.slug}`), `back does not return deleted settings: ${page.url()}`);
    check((await page.getByText('Станция не найдена или удалена').count()) === 0, 'back no terminal screen');
    entry.checks = {
      preview1Track: true, background404: activity.background404.slice(0, 8), listWithoutStation: activity.listWithoutStation, authWithoutStation: activity.authWithoutStation, authMeDuringExcludedStation: true,
      inFlightDialogStayed: true, inFlightUrlStayedSettings: true, inFlightNoTerminal: !inFlightState.terminalSeen, inFlightKeysKept: inFlightState.hasStationIdKey,
      deleteStatus: activity.deleteStatus, deleteBody: activity.deleteBody, navigatedAllStations: true, toast: toastText,
      scopedKeysCleared: !after.hasStationIdKey && !after.hasSlugKey, keepKeyPreserved: after.keepKey, sessionStorageCleared: after.sessionStation === null,
      authStationsUpdated: true, reloadBackNoRestore: true, terminalSeenEver: activity.terminalSeen,
    };
    entry.screenshots = ['del-01-settings-preview-track-1366x768.png','del-02-settings-confirm-track-1366x768.png','del-03-settings-inflight-1366x768.png','del-04-settings-after-success-1366x768.png'];
    check(errors.length === 0, `errors: ${errors.join(' | ')}`);
  } finally { await context.close(); }
});

// S2 — Empty station delete from Settings at 390x844 with overflow checks
await runScenario('settings_delete_empty_390', async (entry) => {
  await reset();
  const { context, page, errors } = await newOwnerContext({ width: 390, height: 844 });
  try {
    const station = await createOwnerStation('Удаляемое пустое', 'prod-delete-empty', false);
    await seedScopedKeys(page, station.id, station.slug);
    await page.goto(`${BASE}/admin/stations/${station.slug}/settings`);
    await waitVisible(page.getByRole('heading', { name: 'Настройки', exact: true }), 'mobile settings');
    await setDeleteConfig('ok', 2500);
    const activity = observeDeletion(page, station.slug);
    await installTerminalWatcher(page);
    await page.getByRole('button', { name: 'Удалить радио' }).click();
    const dialog = page.getByRole('dialog', { name: 'Удалить радио?' });
    await waitVisible(dialog, 'mobile delete dialog');
    const previewText = await dialog.locator('.delete-preview__facts').innerText();
    check(previewText.includes('0 треков'), `preview 0 tracks: ${previewText}`);
    const ovPreview = await overflow(page);
    await sleep(300);
    await shot(page, 'del-05-settings-preview-empty-390x844.png');
    await dialog.getByLabel('Название станции для подтверждения').fill('Удаляемое пустое');
    const delBtn = dialog.getByRole('button', { name: 'Удалить навсегда' });
    await waitFn(async () => delBtn.isEnabled(), { timeout: 5000, label: 'mobile delete enabled' });
    await delBtn.click();
    await waitFn(() => activity.background404.length > 0, { timeout: 6000, label: 'mobile background 404' });
    await waitFn(() => activity.listWithoutStation > 0 || activity.authWithoutStation > 0, { timeout: 6000, label: 'mobile list missing' });
    check(await dialog.isVisible() && new URL(page.url()).pathname === `/admin/stations/${station.slug}/settings`, 'mobile in-flight stays');
    const ovInflight = await overflow(page);
    await sleep(200);
    await shot(page, 'del-06-settings-inflight-empty-390x844.png');
    await waitFn(() => activity.deleteBody !== null, { timeout: 8000, label: 'mobile delete body' });
    await page.waitForURL(/\/admin\/all-stations$/, { timeout: 10000 });
    await waitVisible(page.getByRole('heading', { name: 'Все станции' }), 'mobile all stations');
    const toastText = await page.locator('.toast--success').last().innerText().catch(() => '');
    const ovAfter = await overflow(page);
    const after = await stateSnapshot(page, station.id, station.slug);
    await shot(page, 'del-07-settings-after-success-empty-390x844.png');
    check(activity.deleteStatus === 200 && activity.deleteBody?.station_dir_removed === true, 'mobile delete success body');
    check(toastText.includes('Радио удалено') && !after.hasStationIdKey && after.sessionStation === null && !activity.terminalSeen, 'mobile toast/cleanup');
    check(ovPreview.docOverflow <= 1 && ovPreview.bad.length === 0 && ovInflight.docOverflow <= 1 && ovInflight.bad.length === 0 && ovAfter.docOverflow <= 1 && ovAfter.bad.length === 0, `mobile overflow preview=${JSON.stringify(ovPreview)} inflight=${JSON.stringify(ovInflight)} after=${JSON.stringify(ovAfter)}`);
    entry.checks = { preview0Tracks: true, background404: activity.background404.slice(0, 6), listWithoutStation: activity.listWithoutStation, authWithoutStation: activity.authWithoutStation, deleteStatus: activity.deleteStatus, deleteBody: activity.deleteBody, toast: toastText, scopedKeysCleared: !after.hasStationIdKey, sessionStorageCleared: after.sessionStation === null, overflow: { preview: ovPreview, inflight: ovInflight, after: ovAfter }, terminalSeenEver: activity.terminalSeen };
    entry.screenshots = ['del-05-settings-preview-empty-390x844.png','del-06-settings-inflight-empty-390x844.png','del-07-settings-after-success-empty-390x844.png'];
    check(errors.length === 0, `errors: ${errors.join(' | ')}`);
  } finally { await context.close(); }
});

// S3 — real onboarding path creates scoped keys, then Settings delete cleans them and keeps other station
await runScenario('real_onboarding_then_settings_delete', async (entry) => {
  await reset();
  const { context, page, errors } = await newOwnerContext({ width: 1366, height: 768 });
  try {
    await api.get('/api/mock/empty-stations');
    await page.goto(`${BASE}/admin/all-stations`);
    await waitVisible(page.getByRole('heading', { name: 'Все станции' }), 'empty all stations');
    await page.getByRole('button', { name: 'Первый запуск' }).click();
    const dialog = page.getByRole('dialog', { name: 'Создать радио' });
    await waitVisible(dialog, 'create dialog');
    await waitText(page.locator('.first-broadcast'), 'Создайте своё радио', 'resumed block');
    await dialog.getByLabel('Название', { exact: true }).fill('Онбординг удаление');
    const slugInput = dialog.getByLabel('Адрес станции');
    await slugInput.fill('onb-delete');
    await sleep(500);
    await dialog.getByRole('button', { name: 'Создать радио' }).click();
    await page.waitForURL(/\/admin\/stations\/onb-delete\/library$/, { timeout: 15000 });
    const upload = page.getByRole('dialog', { name: 'Загрузка музыки' });
    await waitVisible(upload, 'upload dialog');
    await upload.getByLabel('Выбрать аудиофайлы для загрузки').setInputFiles(MP3_BUF.length ? { name: 'one-track.mp3', mimeType: 'audio/mpeg', buffer: MP3_BUF } : []);
    await waitText(upload, 'Добавлено: 1', 'upload added', 20000);
    const hideBatch = upload.getByRole('button', { name: 'Скрыть' });
    if (await hideBatch.count()) await hideBatch.click();
    else await upload.getByRole('button', { name: 'Закрыть' }).click();
    await waitHidden(upload, 'upload hidden');
    await waitText(page.locator('.first-broadcast'), 'Музыка добавлена', 'step3');
    const list = await getJson('/api/admin/stations');
    const station = list.stations.find((s) => s.slug === 'onb-delete');
    check(Boolean(station?.id), 'onboarding station id');
    const realKeys = await stateSnapshot(page, station.id, 'onb-delete');
    check(realKeys.hasStationIdKey && realKeys.sessionStation === 'onb-delete', `real onboarding scoped keys: ${JSON.stringify(realKeys)}`);
    // add an unaffected other station
    const keep = await createOwnerStation('Другая станция', 'keep-station', false);
    await page.evaluate((keepId) => localStorage.setItem(`vd.onboarding.v1:station:acc_owner:${encodeURIComponent(keepId)}`, JSON.stringify({ status: 'completed' })), keep.id);
    await page.goto(`${BASE}/admin/stations/onb-delete/settings`);
    await waitVisible(page.getByRole('heading', { name: 'Настройки', exact: true }), 'real delete settings');
    await setDeleteConfig('ok', 1800);
    const activity = observeDeletion(page, 'onb-delete');
    await installTerminalWatcher(page);
    await page.getByRole('button', { name: 'Удалить радио' }).click();
    const delDialog = page.getByRole('dialog', { name: 'Удалить радио?' });
    await waitVisible(delDialog, 'real delete dialog');
    await delDialog.getByLabel('Название станции для подтверждения').fill('Онбординг удаление');
    const delBtn = delDialog.getByRole('button', { name: 'Удалить навсегда' });
    await waitFn(async () => delBtn.isEnabled(), { timeout: 5000, label: 'real delete enabled' });
    await delBtn.click();
    await waitFn(() => activity.background404.length > 0, { timeout: 6000, label: 'real background 404' });
    let after = await stateSnapshot(page, station.id, 'onb-delete');
    check(after.hasStationIdKey && after.sessionStation === 'onb-delete', 'real onboarding keys kept in-flight');
    await waitFn(() => activity.deleteBody !== null, { timeout: 8000, label: 'real delete body' });
    await page.waitForURL(/\/admin\/all-stations$/, { timeout: 10000 });
    await waitVisible(page.getByRole('heading', { name: 'Все станции' }), 'real all stations');
    const toastText = await page.locator('.toast--success').last().innerText().catch(() => '');
    after = await stateSnapshot(page, station.id, 'onb-delete');
    const keepKeyPreserved = await page.evaluate((id) => Boolean(localStorage.getItem(`vd.onboarding.v1:station:acc_owner:${encodeURIComponent(id)}`)), keep.id);
    await shot(page, 'del-08-real-onboarding-after-delete-1366x768.png');
    check(activity.deleteStatus === 200 && activity.deleteBody?.station_dir_removed === true, 'real delete success');
    check(toastText.includes('Радио удалено') && !after.hasStationIdKey && !after.hasSlugKey && after.sessionStation === null && !activity.terminalSeen, `real delete cleanup ${JSON.stringify(after)}`);
    check(keepKeyPreserved, 'other station scoped key preserved');
    check((await page.locator('.station-row').filter({ hasText: 'Онбординг удаление' }).count()) === 0 && (await page.locator('.station-row').filter({ hasText: 'Другая станция' }).count()) === 1, 'other station kept in list');
    entry.checks = { realOnboardingScopedKeys: true, inFlightKeysKept: true, deleteStatus: activity.deleteStatus, deleteBody: activity.deleteBody, toast: toastText, scopedKeysCleared: !after.hasStationIdKey && !after.hasSlugKey, sessionStorageCleared: after.sessionStation === null, keepKeyPreserved, otherStationPresent: true, terminalSeenEver: activity.terminalSeen, background404: activity.background404.slice(0, 6) };
    entry.screenshots = ['del-08-real-onboarding-after-delete-1366x768.png'];
    check(errors.length === 0, `errors: ${errors.join(' | ')}`);
  } finally { await context.close(); }
});

// S4 — failure modes: incomplete, tombstone, 503, 409, network abort keep dialog/state/url, then retry succeeds
for (const mode of [
  { key: 'incomplete', mockMode: 'incomplete', delay: 2200, expectText: 'Не удалось полностью удалить станцию. Повторите попытку.', expectHint: 'Станция не удалена полностью', background: true, hidesStation: true, clearsConfirm: false, shot: 'del-09-failure-incomplete-1366x768.png' },
  { key: 'tombstone', mockMode: 'tombstone', delay: 2200, expectText: 'Станция ожидает повторного удаления.', expectHint: 'Станция не удалена полностью', background: true, hidesStation: true, clearsConfirm: true, shot: 'del-10-failure-tombstone-1366x768.png' },
  { key: 'server_error', mockMode: 'error', delay: 2200, expectText: 'Не удалось удалить станцию. Повторите попытку.', expectHint: 'Удаление не завершено', background: true, hidesStation: true, clearsConfirm: false, shot: 'del-10b-failure-error-1366x768.png' },
  { key: 'conflict_409', mockMode: 'conflict', delay: 0, expectText: 'Данные станции изменились. Обновите подтверждение и повторите удаление.', expectHint: 'Состояние станции изменилось', background: false, hidesStation: false, clearsConfirm: true, shot: 'del-11-failure-conflict-1366x768.png' },
  { key: 'network', mockMode: 'ok', delay: 400, expectText: 'Нет связи с сервером', expectHint: 'Проверьте состояние станции и повторите попытку', background: false, hidesStation: false, clearsConfirm: false, networkAbort: true, shot: 'del-12-network-error-1366x768.png' },
]) {
  await runScenario(`delete_failure_${mode.key}_retry`, async (entry) => {
    await reset();
    const { context, page, errors } = await newOwnerContext({ width: 1366, height: 768 });
    try {
      const name = `Неудачное удаление ${mode.key}`;
      const slug = `fail-${mode.key.replace('_', '-')}`;
      const station = await createOwnerStation(name, slug, false);
      await seedScopedKeys(page, station.id, slug);
      await page.goto(`${BASE}/admin/stations/${slug}/settings`);
      await waitVisible(page.getByRole('heading', { name: 'Настройки', exact: true }), 'failure settings');
      await setDeleteConfig(mode.mockMode, mode.delay);
      let aborted = 0;
      if (mode.networkAbort) {
        await page.route(`**/api/admin/stations/${slug}`, async (route) => {
          if (route.request().method() === 'DELETE' && aborted === 0) { aborted += 1; await route.abort('failed'); return; }
          await route.continue();
        });
      }
      const activity = observeDeletion(page, slug);
      await installTerminalWatcher(page);
      await page.getByRole('button', { name: 'Удалить радио' }).click();
      const dialog = page.getByRole('dialog', { name: 'Удалить радио?' });
      await waitVisible(dialog, 'failure dialog');
      const confirm = dialog.getByLabel('Название станции для подтверждения');
      await confirm.fill(name);
      const delBtn = dialog.getByRole('button', { name: 'Удалить навсегда' });
      await waitFn(async () => delBtn.isEnabled(), { timeout: 5000, label: 'failure delete enabled' });
      await delBtn.click();
      if (mode.background) {
        await waitFn(() => activity.background404.length > 0, { timeout: 6000, label: 'failure bg404' });
        await waitFn(() => activity.listWithoutStation > 0 || activity.authWithoutStation > 0, { timeout: 6000, label: 'failure list missing' });
      }
      const errorBlock = dialog.locator('.delete-preview__delete-error');
      await waitVisible(errorBlock, 'delete error block');
      await waitFn(async () => (await errorBlock.innerText()).includes(mode.expectText), { timeout: 8000, label: `${mode.key} error text` });
      const errText = await errorBlock.innerText();
      check(errText.includes(mode.expectText), `${mode.key} error text: ${errText}`);
      if (mode.expectHint) check(errText.includes(mode.expectHint), `${mode.key} error hint: ${errText}`);
      check(await dialog.isVisible(), `${mode.key} dialog stays`);
      check(new URL(page.url()).pathname === `/admin/stations/${slug}/settings`, `${mode.key} URL stays settings`);
      check((await page.getByText('Станция не найдена или удалена').count()) === 0, `${mode.key} no terminal screen`);
      check((await page.locator('.toast--success').count()) === 0, `${mode.key} no success toast`);
      const stateDuring = await stateSnapshot(page, station.id, slug);
      check(stateDuring.hasStationIdKey && stateDuring.sessionStation === slug && !stateDuring.terminalSeen, `${mode.key} state kept: ${JSON.stringify(stateDuring)}`);
      const listDuring = await getJson('/api/admin/stations');
      const listed = listDuring.stations.some((s) => s.slug === slug);
      check(listed === !mode.hidesStation, `${mode.key} station list hidden=${mode.hidesStation}, listed=${listed}`);
      const meDuring = await getJson('/api/auth/me');
      check(meDuring.stations.some((s) => s.slug === slug) === !mode.hidesStation, `${mode.key} auth/me stations matches hidden state`);
      let previewStatus = null;
      let previewAfter = null;
      if (mode.hidesStation) {
        const pr = await api.get(`${BASE}/api/admin/stations/${slug}/delete-preview`, { headers: COOKIE });
        previewStatus = pr.status();
        check(pr.ok(), `${mode.key} tombstone delete-preview still available (${pr.status()})`);
        previewAfter = await pr.json();
        check(previewAfter?.station_id === station.id, `${mode.key} tombstone preview station id`);
      }
      await waitFn(async () => confirm.isEnabled(), { timeout: 6000, label: `${mode.key} preview refreshed` });
      if (mode.clearsConfirm) check((await confirm.inputValue()) === '', `${mode.key} confirm cleared`);
      else check((await confirm.inputValue()) === name, `${mode.key} confirm kept`);
      if (!mode.clearsConfirm) await waitFn(async () => delBtn.isEnabled(), { timeout: 6000, label: `${mode.key} retry button enabled after preview refresh` });
      await errorBlock.scrollIntoViewIfNeeded();
      await sleep(250);
      await shot(page, mode.shot);
      // fix mock and retry
      await setDeleteConfig('ok', 300);
      if (mode.clearsConfirm) await confirm.fill(name);
      await waitFn(async () => delBtn.isEnabled(), { timeout: 6000, label: 'retry enabled' });
      await delBtn.click();
      await page.waitForURL(/\/admin\/all-stations$/, { timeout: 10000 });
      await waitVisible(page.getByRole('heading', { name: 'Все станции' }), 'failure retry all stations');
      const toastText = await page.locator('.toast--success').last().innerText().catch(() => '');
      const after = await stateSnapshot(page, station.id, slug);
      check(toastText.includes('Радио удалено') && !after.hasStationIdKey && !after.hasSlugKey && after.sessionStation === null && !activity.terminalSeen, `${mode.key} retry cleanup ${JSON.stringify(after)}`);
      if (mode.networkAbort) await page.unroute(`**/api/admin/stations/${slug}`);
      entry.checks = { mode: mode.key, errorText: errText, dialogStayed: true, urlStayed: true, noSuccessToast: true, noTerminal: true, keysKeptDuringFailure: stateDuring.hasStationIdKey, sessionStorageKept: stateDuring.sessionStation === slug, stationHiddenAfterFailure: mode.hidesStation, stationListedAfterFailure: listed, authStationsListedAfterFailure: !mode.hidesStation, tombstonePreviewStatus: previewStatus, tombstonePreviewStationId: previewAfter?.station_id ?? null, retrySucceeded: true, toastAfterRetry: toastText, keysClearedAfterRetry: !after.hasStationIdKey && !after.hasSlugKey };
      entry.screenshots = [mode.shot];
      check(errors.length === 0, `${mode.key} errors: ${errors.join(' | ')}`);
    } finally { await context.close(); }
  });
}

// S5 — 390 failure (incomplete + conflict) with overflow checks
await runScenario('delete_failure_mobile_390', async (entry) => {
  await reset();
  const { context, page, errors } = await newOwnerContext({ width: 390, height: 844 });
  try {
    const station = await createOwnerStation('Удаляемое мобильное', 'fail-mobile', false);
    await seedScopedKeys(page, station.id, 'fail-mobile');
    await page.goto(`${BASE}/admin/stations/fail-mobile/settings`);
    await waitVisible(page.getByRole('heading', { name: 'Настройки', exact: true }), 'mobile failure settings');
    await setDeleteConfig('incomplete', 1800);
    await installTerminalWatcher(page);
    await page.getByRole('button', { name: 'Удалить радио' }).click();
    let dialog = page.getByRole('dialog', { name: 'Удалить радио?' });
    await waitVisible(dialog, 'mobile failure dialog');
    await dialog.getByLabel('Название станции для подтверждения').fill('Удаляемое мобильное');
    let delBtn = dialog.getByRole('button', { name: 'Удалить навсегда' });
    await waitFn(async () => delBtn.isEnabled(), { timeout: 5000, label: 'mobile failure enabled' });
    await delBtn.click();
    const errorBlock = dialog.locator('.delete-preview__delete-error');
    await waitVisible(errorBlock, 'mobile incomplete error');
    const errText = await errorBlock.innerText();
    const ovIncomplete = await overflow(page);
    await errorBlock.scrollIntoViewIfNeeded();
    await sleep(250);
    await shot(page, 'del-13-failure-incomplete-390x844.png');
    check(errText.includes('Станция не удалена полностью') && new URL(page.url()).pathname === '/admin/stations/fail-mobile/settings', 'mobile incomplete state');
    check(ovIncomplete.docOverflow <= 1 && ovIncomplete.bad.length === 0, `mobile incomplete overflow ${JSON.stringify(ovIncomplete)}`);
    // switch to conflict and retry to capture 409 mobile
    await setDeleteConfig('conflict', 0);
    await waitFn(async () => delBtn.isEnabled(), { timeout: 5000, label: 'mobile conflict retry enabled' });
    await delBtn.click();
    await waitFn(async () => (await errorBlock.innerText().catch(() => '')).includes('Состояние станции изменилось'), { timeout: 6000, label: 'mobile conflict error' });
    const conflictText = await errorBlock.innerText();
    const ovConflict = await overflow(page);
    await errorBlock.scrollIntoViewIfNeeded();
    await sleep(250);
    await shot(page, 'del-14-failure-conflict-390x844.png');
    check(conflictText.includes('Данные станции изменились') && ovConflict.docOverflow <= 1 && ovConflict.bad.length === 0, 'mobile conflict state/overflow');
    const during = await stateSnapshot(page, station.id, 'fail-mobile');
    check(during.hasStationIdKey && during.sessionStation === 'fail-mobile' && !during.terminalSeen, 'mobile keys kept after failures');
    // retry success
    await setDeleteConfig('ok', 200);
    await waitFn(async () => (await dialog.getByLabel('Название станции для подтверждения').isEnabled()), { timeout: 6000, label: 'mobile preview refreshed' });
    await dialog.getByLabel('Название станции для подтверждения').fill('Удаляемое мобильное');
    delBtn = dialog.getByRole('button', { name: 'Удалить навсегда' });
    await waitFn(async () => delBtn.isEnabled(), { timeout: 6000, label: 'mobile retry enabled' });
    await delBtn.click();
    await page.waitForURL(/\/admin\/all-stations$/, { timeout: 10000 });
    await waitVisible(page.getByRole('heading', { name: 'Все станции' }), 'mobile failure all stations');
    const toastText = await page.locator('.toast--success').last().innerText().catch(() => '');
    const after = await stateSnapshot(page, station.id, 'fail-mobile');
    const ovAfter = await overflow(page);
    check(toastText.includes('Радио удалено') && !after.hasStationIdKey && after.sessionStation === null && ovAfter.docOverflow <= 1 && ovAfter.bad.length === 0, 'mobile retry success/overflow');
    entry.checks = { incompleteText: errText, conflictText, keysKeptDuringFailures: during.hasStationIdKey, overflow: { incomplete: ovIncomplete, conflict: ovConflict, after: ovAfter }, retrySucceeded: true, toast: toastText, keysCleared: !after.hasStationIdKey };
    entry.screenshots = ['del-13-failure-incomplete-390x844.png','del-14-failure-conflict-390x844.png'];
    check(errors.length === 0, `errors: ${errors.join(' | ')}`);
  } finally { await context.close(); }
});

// S6 — AllStations list delete with in-flight loss + two tabs/other station/SSE unaffected
await runScenario('allstations_inflight_two_tabs_other_station', async (entry) => {
  await reset();
  const { context, page, errors } = await newOwnerContext({ width: 1366, height: 768 });
  try {
    const listStation = await createOwnerStation('Удаляемое из списка', 'list-delete', false);
    const keepStation = await createOwnerStation('Другая станция', 'keep-other', false);
    await seedScopedKeys(page, listStation.id, listStation.slug);
    await page.evaluate((keepId) => {
      localStorage.setItem(`vd.onboarding.v1:station:acc_owner:${encodeURIComponent(keepId)}`, JSON.stringify({ status: 'completed' }));
    }, keepStation.id);
    const tab2 = await context.newPage();
    const tab2Errors = [];
    tab2.on('pageerror', (e) => tab2Errors.push(e.message));
    await tab2.goto(`${BASE}/admin/stations/keep-other`);
    await waitVisible(tab2.getByRole('heading', { name: 'Другая станция' }), 'tab2 keep station');
    await page.goto(`${BASE}/admin/all-stations`);
    await waitVisible(page.getByRole('heading', { name: 'Все станции' }), 'all stations list delete');
    await waitVisible(page.locator('.station-row').filter({ hasText: 'Удаляемое из списка' }), 'list station row');
    await setDeleteConfig('ok', 2200);
    const activity = observeDeletion(page, listStation.slug);
    await installTerminalWatcher(page);
    await page.getByRole('button', { name: 'Действия со станцией Удаляемое из списка' }).click();
    await page.getByRole('menuitem', { name: 'Удалить', exact: true }).click();
    const dialog = page.getByRole('dialog', { name: 'Удалить радио?' });
    await waitVisible(dialog, 'list delete dialog');
    await dialog.getByLabel('Название станции для подтверждения').fill('Удаляемое из списка');
    const delBtn = dialog.getByRole('button', { name: 'Удалить навсегда' });
    await waitFn(async () => delBtn.isEnabled(), { timeout: 5000, label: 'list delete enabled' });
    await delBtn.click();
    await waitFn(() => activity.background404.length > 0, { timeout: 6000, label: 'list bg404' });
    await waitFn(() => activity.listWithoutStation > 0 || activity.authWithoutStation > 0, { timeout: 6000, label: 'list missing inflight' });
    check(await dialog.isVisible() && new URL(page.url()).pathname === '/admin/all-stations', 'list dialog stays inflight');
    check((await page.getByText('Станция не найдена или удалена').count()) === 0, 'list no terminal inflight');
    await sleep(200);
    await shot(page, 'del-15-allstations-inflight-1366x768.png');
    await waitFn(() => activity.deleteBody !== null, { timeout: 8000, label: 'list delete body' });
    await waitHidden(dialog, 'list dialog hidden after success');
    await waitVisible(page.getByRole('heading', { name: 'Все станции' }), 'list all stations after');
    await waitFn(async () => (await page.locator('.toast--success').last().innerText().catch(() => '')).includes('Радио удалено'), { timeout: 5000, label: 'list toast' });
    const toastText = await page.locator('.toast--success').last().innerText();
    await shot(page, 'del-16-allstations-after-success-1366x768.png');
    const after = await stateSnapshot(page, listStation.id, listStation.slug);
    check(activity.deleteStatus === 200 && activity.deleteBody?.station_dir_removed === true, 'list delete success');
    check((await page.locator('.station-row').filter({ hasText: 'Удаляемое из списка' }).count()) === 0 && (await page.locator('.station-row').filter({ hasText: 'Другая станция' }).count()) === 1, 'list station gone other remains');
    check(!after.hasStationIdKey && after.keepKey && after.sessionStation === null && !activity.terminalSeen, `list cleanup ${JSON.stringify(after)}`);
    check(new URL(tab2.url()).pathname === '/admin/stations/keep-other' && (await tab2.getByRole('heading', { name: 'Другая станция' }).count()) === 1 && (await tab2.getByText('Станция не найдена или удалена').count()) === 0, 'other tab/station unaffected');
    check(tab2Errors.length === 0, `tab2 errors: ${tab2Errors.join(' | ')}`);
    await tab2.close();
    entry.checks = { background404: activity.background404.slice(0, 6), listWithoutStation: activity.listWithoutStation, authWithoutStation: activity.authWithoutStation, dialogStayedInflight: true, toast: toastText, listGoneOtherRemains: true, scopedKeysCleared: !after.hasStationIdKey, keepKeyPreserved: after.keepKey, sessionStorageCleared: after.sessionStation === null, otherTabUnaffected: true, terminalSeenEver: activity.terminalSeen };
    entry.screenshots = ['del-15-allstations-inflight-1366x768.png','del-16-allstations-after-success-1366x768.png'];
    check(errors.length === 0, `errors: ${errors.join(' | ')}`);
  } finally { await context.close(); }
});

// S7 — deleting another station from AllStations preserves selected station/sessionStorage/tab/SSE
await runScenario('allstations_delete_other_preserves_selected', async (entry) => {
  await reset();
  const { context, page, errors } = await newOwnerContext({ width: 1366, height: 768 });
  try {
    const other = await createOwnerStation('Удаляемое другое', 'delete-other', false);
    const selected = await createOwnerStation('Выбранная станция', 'keep-selected', false);
    await seedScopedKeys(page, other.id, other.slug);
    await page.evaluate((selectedId) => {
      localStorage.setItem(`vd.onboarding.v1:station:acc_owner:${encodeURIComponent(selectedId)}`, JSON.stringify({ status: 'completed' }));
      sessionStorage.setItem('vd.admin.station', 'keep-selected');
    }, selected.id);
    const tab2 = await context.newPage();
    await tab2.goto(`${BASE}/admin/stations/keep-selected`);
    await waitVisible(tab2.getByRole('heading', { name: 'Выбранная станция' }), 'selected tab2 heading');
    await page.goto(`${BASE}/admin/all-stations`);
    await waitVisible(page.getByRole('heading', { name: 'Все станции' }), 'other delete all stations');
    await setDeleteConfig('ok', 1400);
    const activity = observeDeletion(page, other.slug);
    await installTerminalWatcher(page);
    await page.getByRole('button', { name: 'Действия со станцией Удаляемое другое' }).click();
    await page.getByRole('menuitem', { name: 'Удалить', exact: true }).click();
    const dialog = page.getByRole('dialog', { name: 'Удалить радио?' });
    await waitVisible(dialog, 'other delete dialog');
    await dialog.getByLabel('Название станции для подтверждения').fill('Удаляемое другое');
    const delBtn = dialog.getByRole('button', { name: 'Удалить навсегда' });
    await waitFn(async () => delBtn.isEnabled(), { timeout: 5000, label: 'other delete enabled' });
    await delBtn.click();
    await sleep(500);
    check(await dialog.isVisible() && new URL(page.url()).pathname === '/admin/all-stations', 'other delete inflight keeps list/dialog');
    await sleep(200);
    await shot(page, 'del-17-delete-other-inflight-1366x768.png');
    await waitHidden(dialog, 'other delete dialog hidden');
    await waitFn(() => activity.deleteBody !== null, { timeout: 8000, label: 'other delete body' });
    await waitFn(async () => (await page.locator('.toast--success').last().innerText().catch(() => '')).includes('Радио удалено'), { timeout: 5000, label: 'other delete toast' });
    const toastText = await page.locator('.toast--success').last().innerText();
    const after = await stateSnapshot(page, other.id, other.slug);
    const selectedKey = await page.evaluate((id) => Boolean(localStorage.getItem(`vd.onboarding.v1:station:acc_owner:${encodeURIComponent(id)}`)), selected.id);
    await shot(page, 'del-18-delete-other-after-1366x768.png');
    check(activity.deleteStatus === 200 && activity.deleteBody?.station_dir_removed === true, 'other delete success');
    check((await page.locator('.station-row').filter({ hasText: 'Удаляемое другое' }).count()) === 0 && (await page.locator('.station-row').filter({ hasText: 'Выбранная станция' }).count()) === 1, 'other gone selected remains');
    check(!after.hasStationIdKey && after.keepKey && after.sessionStation === 'keep-selected' && selectedKey && !activity.terminalSeen, `other cleanup/selected preserved ${JSON.stringify(after)}`);
    check(new URL(tab2.url()).pathname === '/admin/stations/keep-selected' && (await tab2.getByRole('heading', { name: 'Выбранная станция' }).count()) === 1 && (await tab2.getByText('Станция не найдена или удалена').count()) === 0, 'selected tab/SSE station unaffected');
    await tab2.close();
    entry.checks = { deleteStatus: activity.deleteStatus, deleteBody: activity.deleteBody, toast: toastText, selectedStationPreserved: true, selectedScopedKeyPreserved: selectedKey, sessionStoragePreserved: after.sessionStation, deletedScopedKeysCleared: !after.hasStationIdKey, otherTabUnaffected: true, terminalSeenEver: activity.terminalSeen };
    entry.screenshots = ['del-17-delete-other-inflight-1366x768.png','del-18-delete-other-after-1366x768.png'];
    check(errors.length === 0, `errors: ${errors.join(' | ')}`);
  } finally { await context.close(); }
});


// N1 — incomplete/repairable over hidden tombstone with 1 track; fresh preview/retry succeeds
await runScenario('incomplete_tracked_tombstone_retry', async (entry) => {
  await reset();
  const { context, page, errors } = await newOwnerContext({ width: 1366, height: 768 });
  try {
    const station = await createOwnerStation('Неполное с треком', 'incomplete-tracked', true);
    await seedScopedKeys(page, station.id, station.slug);
    await page.goto(`${BASE}/admin/stations/${station.slug}/settings`);
    await waitVisible(page.getByRole('heading', { name: 'Настройки', exact: true }), 'incomplete settings');
    await setDeleteConfig('incomplete', 1800);
    const activity = observeDeletion(page, station.slug);
    await installTerminalWatcher(page);
    await page.getByRole('button', { name: 'Удалить радио' }).click();
    const dialog = page.getByRole('dialog', { name: 'Удалить радио?' });
    await waitVisible(dialog, 'incomplete dialog');
    await waitFn(async () => (await dialog.locator('.delete-preview__facts').innerText()).includes('1 трек'), { timeout: 5000, label: 'incomplete preview 1 track' });
    const confirm = dialog.getByLabel('Название станции для подтверждения');
    await confirm.fill('Неполное с треком');
    const delBtn = dialog.getByRole('button', { name: 'Удалить навсегда' });
    await waitFn(async () => delBtn.isEnabled(), { timeout: 5000, label: 'incomplete enabled' });
    await delBtn.click();
    await waitFn(() => activity.background404.length > 0, { timeout: 6000, label: 'incomplete bg404' });
    await waitFn(() => activity.listWithoutStation > 0 || activity.authWithoutStation > 0, { timeout: 6000, label: 'incomplete list missing' });
    await waitFn(() => activity.deleteBody !== null, { timeout: 8000, label: 'incomplete response' });
    check(activity.deleteStatus === 500, `incomplete status ${activity.deleteStatus}`);
    const incompleteStatus = activity.deleteStatus;
    const incompleteBody = activity.deleteBody;
    const errorBlock = dialog.locator('.delete-preview__delete-error');
    await waitFn(async () => { const t = await errorBlock.innerText().catch(() => ''); return t.includes('Не удалось полностью удалить станцию. Повторите попытку.') && t.includes('err_mock_delete_incomplete') && t.includes('Станция не удалена полностью'); }, { timeout: 8000, label: 'incomplete error/hint/id' });
    const errText = await errorBlock.innerText();
    await waitFn(async () => (await dialog.locator('.delete-preview__facts').isVisible()) && (await delBtn.isEnabled()) && (await confirm.inputValue()) === 'Неполное с треком', { timeout: 6000, label: 'fresh tombstone preview' });
    check(await dialog.isVisible() && await page.getByRole('heading', { name: 'Настройки', exact: true }).isVisible(), 'Settings/dialog stay mounted over tombstone');
    check(new URL(page.url()).pathname === `/admin/stations/${station.slug}/settings`, 'URL stays settings after incomplete');
    check((await page.locator('.toast--success').count()) === 0 && (await page.getByText('Станция не найдена или удалена').count()) === 0, 'no success/terminal after incomplete');
    const state = await stateSnapshot(page, station.id, station.slug);
    check(state.hasStationIdKey && state.sessionStation === station.slug && !state.terminalSeen, 'keys/session kept after incomplete');
    const list = await getJson('/api/admin/stations');
    const me = await getJson('/api/auth/me');
    check(!list.stations.some((s) => s.slug === station.slug), 'tombstone hidden from admin stations');
    check(!me.stations.some((s) => s.slug === station.slug), 'tombstone hidden from auth/me stations');
    const pr = await api.get(`${BASE}/api/admin/stations/${station.slug}/delete-preview`, { headers: COOKIE });
    check(pr.ok(), `tombstone preview available ${pr.status()}`);
    await errorBlock.scrollIntoViewIfNeeded();
    await sleep(250);
    await shot(page, 'del-19-incomplete-tracked-1366x768.png');
    await setDeleteConfig('ok', 200);
    await delBtn.click();
    await page.waitForURL(/\/admin\/all-stations$/, { timeout: 10000 });
    await waitVisible(page.getByRole('heading', { name: 'Все станции' }), 'incomplete retry all stations');
    const toastText = await page.locator('.toast--success').last().innerText().catch(() => '');
    const after = await stateSnapshot(page, station.id, station.slug);
    await shot(page, 'del-20-incomplete-tracked-after-1366x768.png');
    check(toastText.includes('Радио удалено') && !after.hasStationIdKey && !after.hasSlugKey && after.sessionStation === null && !activity.terminalSeen, 'incomplete retry cleanup');
    entry.checks = { errorText: errText, deleteStatusOnIncomplete: incompleteStatus, deleteBodyOnIncomplete: incompleteBody, retryDeleteStatus: activity.deleteStatus, background404: activity.background404.slice(0, 6), listWithoutStation: activity.listWithoutStation, dialogStayed: true, settingsStayed: true, urlStayed: true, busyCleared: true, previewRefreshedTombstone: true, confirmKept: true, retryEnabled: true, scopedKeysSessionKept: true, tombstoneHiddenFromList: true, tombstoneHiddenFromAuthMe: true, tombstonePreviewStatus: pr.status(), retrySucceeded: true, toast: toastText, keysClearedAfterRetry: !after.hasStationIdKey && !after.hasSlugKey };
    entry.screenshots = ['del-19-incomplete-tracked-1366x768.png','del-20-incomplete-tracked-after-1366x768.png'];
    check(errors.length === 0, `errors: ${errors.join(' | ')}`);
  } finally { await context.close(); }
});

// N2 — close over hidden tombstone releases pin, preserves state (no false cleanup/success), no stuck unavailable; other delete works
await runScenario('tombstone_close_releases_pin_no_false_cleanup', async (entry) => {
  await reset();
  const { context, page, errors } = await newOwnerContext({ width: 1366, height: 768 });
  try {
    const station = await createOwnerStation('Tombstone закрытие', 'tomb-close', false);
    const keep = await createOwnerStation('Остаётся', 'tomb-keep', false);
    await seedScopedKeys(page, station.id, station.slug);
    await page.evaluate((keepId) => localStorage.setItem(`vd.onboarding.v1:station:acc_owner:${encodeURIComponent(keepId)}`, JSON.stringify({ status: 'completed' })), keep.id);
    await page.goto(`${BASE}/admin/stations/${station.slug}/settings`);
    await waitVisible(page.getByRole('heading', { name: 'Настройки', exact: true }), 'tomb close settings');
    await setDeleteConfig('incomplete', 900);
    await installTerminalWatcher(page);
    await page.getByRole('button', { name: 'Удалить радио' }).click();
    const dialog = page.getByRole('dialog', { name: 'Удалить радио?' });
    await waitVisible(dialog, 'tomb close dialog');
    const confirm = dialog.getByLabel('Название станции для подтверждения');
    await confirm.fill('Tombstone закрытие');
    const delBtn = dialog.getByRole('button', { name: 'Удалить навсегда' });
    await waitFn(async () => delBtn.isEnabled(), { timeout: 5000, label: 'tomb close enabled' });
    await delBtn.click();
    const errorBlock = dialog.locator('.delete-preview__delete-error');
    await waitFn(async () => (await errorBlock.innerText().catch(() => '')).includes('Станция не удалена полностью'), { timeout: 8000, label: 'tomb close error' });
    await waitFn(async () => await dialog.locator('.delete-preview__facts').isVisible() && await dialog.getByRole('button', { name: 'Отмена' }).isEnabled(), { timeout: 5000, label: 'tomb close preview/cancel' });
    await errorBlock.scrollIntoViewIfNeeded();
    await sleep(200);
    await shot(page, 'del-21-tombstone-close-before-1366x768.png');
    const prBefore = await api.get(`${BASE}/api/admin/stations/${station.slug}/delete-preview`, { headers: COOKIE });
    check(prBefore.ok(), 'tombstone preview available before close');
    await dialog.getByRole('button', { name: 'Отмена' }).click();
    await waitHidden(dialog, 'tomb close dialog hidden');
    await page.waitForURL(/\/admin\/all-stations$/, { timeout: 10000 });
    await waitVisible(page.getByRole('heading', { name: 'Все станции' }), 'tomb close all stations');
    await sleep(250);
    const ovList = await overflow(page);
    const stateAfterClose = await stateSnapshot(page, station.id, station.slug);
    const keepKeyAfter = await page.evaluate((id) => Boolean(localStorage.getItem(`vd.onboarding.v1:station:acc_owner:${encodeURIComponent(id)}`)), keep.id);
    await shot(page, 'del-22-tombstone-close-after-1366x768.png');
    check((await page.locator('.station-row').filter({ hasText: 'Tombstone закрытие' }).count()) === 0 && (await page.locator('.station-row').filter({ hasText: 'Остаётся' }).count()) === 1, 'tombstone hidden keep present');
    check((await page.locator('.toast--success').count()) === 0 && (await page.getByText('Станция не найдена или удалена').count()) === 0, 'close tombstone no false success/terminal');
    check(stateAfterClose.hasStationIdKey && stateAfterClose.sessionStation === station.slug && keepKeyAfter && !stateAfterClose.terminalSeen, `close tombstone preserves state ${JSON.stringify(stateAfterClose)}`);
    check(ovList.docOverflow <= 1 && ovList.bad.length === 0, 'close list overflow');
    // pin released: ordinary 404 terminal is no longer suppressed when revisiting old station URL
    await page.goto(`${BASE}/admin/stations/${station.slug}/settings`);
    await waitVisible(page.getByText('Станция не найдена или удалена'), 'old URL honest terminal after pin release', 10000);
    // tombstone preview still available server-side for owner retry via API
    const prAfter = await api.get(`${BASE}/api/admin/stations/${station.slug}/delete-preview`, { headers: COOKIE });
    check(prAfter.ok(), 'tombstone preview remains available after close');
    await page.goto(`${BASE}/admin/all-stations`);
    await waitVisible(page.getByRole('heading', { name: 'Все станции' }), 'all stations after old URL');
    // normal deletion after pin release works
    const next = await createOwnerStation('После tombstone', 'after-tombstone', false);
    await page.goto(`${BASE}/admin/stations/${next.slug}/settings`);
    await waitVisible(page.getByRole('heading', { name: 'Настройки', exact: true }), 'next settings');
    await setDeleteConfig('ok', 150);
    await page.getByRole('button', { name: 'Удалить радио' }).click();
    const d2 = page.getByRole('dialog', { name: 'Удалить радио?' });
    await waitVisible(d2, 'next delete dialog');
    await d2.getByLabel('Название станции для подтверждения').fill('После tombstone');
    const b2 = d2.getByRole('button', { name: 'Удалить навсегда' });
    await waitFn(async () => b2.isEnabled(), { timeout: 5000, label: 'next delete enabled' });
    await b2.click();
    await page.waitForURL(/\/admin\/all-stations$/, { timeout: 10000 });
    await waitVisible(page.getByRole('heading', { name: 'Все станции' }), 'next all stations');
    await waitFn(async () => (await page.locator('.toast--success').last().innerText().catch(() => '')).includes('Радио удалено'), { timeout: 5000, label: 'next toast' });
    check((await page.locator('.station-row').filter({ hasText: 'Остаётся' }).count()) === 1, 'keep station unaffected after next delete');
    entry.checks = { tombstonePreviewBeforeClose: prBefore.status(), closeNavigatedAllStations: true, noFalseSuccess: true, noFalseCleanup: true, keysSessionPreserved: stateAfterClose.hasStationIdKey && stateAfterClose.sessionStation === station.slug, keepKeyPreserved: keepKeyAfter, oldUrlHonestTerminalAfterPinRelease: true, tombstonePreviewAvailableAfterClose: prAfter.status(), nextNormalDeleteSucceeded: true, overflowList: ovList.docOverflow };
    entry.screenshots = ['del-21-tombstone-close-before-1366x768.png','del-22-tombstone-close-after-1366x768.png'];
    check(errors.length === 0, `errors: ${errors.join(' | ')}`);
  } finally { await context.close(); }
});

// N3 — parallel 404 (removed by other tab/API while dialog open): honest hint, no success/navigation, clean close, ordinary 404 not suppressed
await runScenario('parallel_404_station_removed', async (entry) => {
  await reset();
  const { context, page, errors } = await newOwnerContext({ width: 1366, height: 768 });
  try {
    const station = await createOwnerStation('Параллельно удаляемое', 'parallel-404', true);
    const keep = await createOwnerStation('Остающееся радио', 'parallel-keep', false);
    await seedScopedKeys(page, station.id, station.slug);
    await page.evaluate((keepId) => localStorage.setItem(`vd.onboarding.v1:station:acc_owner:${encodeURIComponent(keepId)}`, JSON.stringify({ status: 'completed' })), keep.id);
    await page.goto(`${BASE}/admin/stations/${station.slug}/settings`);
    await waitVisible(page.getByRole('heading', { name: 'Настройки', exact: true }), 'parallel settings');
    await setDeleteConfig('ok', 0);
    await installTerminalWatcher(page);
    await page.getByRole('button', { name: 'Удалить радио' }).click();
    const dialog = page.getByRole('dialog', { name: 'Удалить радио?' });
    await waitVisible(dialog, 'parallel dialog');
    await waitFn(async () => await dialog.locator('.delete-preview__facts').isVisible(), { timeout: 5000, label: 'parallel preview' });
    const bg404 = [];
    page.on('response', (res) => {
      const p = new URL(res.url()).pathname;
      if (res.status() === 404 && (p.startsWith(`/api/admin/stations/${station.slug}`) || p.startsWith(`/api/public/stations/${station.slug}`))) bg404.push(p);
    });
    const removed = await api.delete(`${BASE}/api/admin/stations/${station.slug}`, { headers: COOKIE, data: { confirm_name: 'Параллельно удаляемое' } });
    check(removed.ok(), `parallel delete status ${removed.status()}`);
    await waitFn(() => bg404.length > 0, { timeout: 6000, label: 'parallel bg404' });
    check(await dialog.isVisible() && await page.getByRole('heading', { name: 'Настройки', exact: true }).isVisible(), 'dialog/settings stay mounted over parallel deletion');
    check(new URL(page.url()).pathname === `/admin/stations/${station.slug}/settings`, 'parallel URL stays settings');
    check((await page.getByText('Станция не найдена или удалена').count()) === 0, 'parallel no terminal while dialog pinned');
    const confirm = dialog.getByLabel('Название станции для подтверждения');
    await confirm.fill('Параллельно удаляемое');
    const delBtn = dialog.getByRole('button', { name: 'Удалить навсегда' });
    await waitFn(async () => delBtn.isEnabled(), { timeout: 5000, label: 'parallel delete enabled' });
    await delBtn.click();
    const errorBlock = dialog.locator('.delete-preview__delete-error');
    await waitFn(async () => { const t = await errorBlock.innerText().catch(() => ''); return t.includes('Станция не найдена') && t.includes('Станция не найдена или уже удалена'); }, { timeout: 8000, label: 'parallel 404 honest hint' });
    const errText = await errorBlock.innerText();
    check(await dialog.isVisible() && await page.getByRole('heading', { name: 'Настройки', exact: true }).isVisible(), 'parallel after 404 settings/dialog stay');
    check(new URL(page.url()).pathname === `/admin/stations/${station.slug}/settings`, 'parallel URL stays after 404');
    check((await page.getByText('Станция не найдена или удалена').count()) === 0, 'parallel no terminal after 404');
    check((await dialog.locator('.delete-preview__facts').count()) === 0 && await confirm.isDisabled() && await delBtn.isDisabled() && await dialog.getByRole('button', { name: 'Отмена' }).isEnabled(), 'parallel 404 clears preview/disables confirm/cancel works');
    check((await page.locator('.toast--success').count()) === 0, 'parallel no false success toast');
    const state = await stateSnapshot(page, station.id, station.slug);
    check(state.hasStationIdKey && state.sessionStation === station.slug && !state.terminalSeen, 'parallel state preserved');
    const me = await getJson('/api/auth/me');
    check(me.stations.some((s) => s.slug === keep.slug) && !me.stations.some((s) => s.slug === station.slug), 'parallel auth stations keep present, removed absent');
    await errorBlock.scrollIntoViewIfNeeded();
    await sleep(250);
    await shot(page, 'del-23-parallel-404-1366x768.png');
    await dialog.getByRole('button', { name: 'Отмена' }).click();
    await waitHidden(dialog, 'parallel dialog hidden');
    await page.waitForURL(/\/admin\/all-stations$/, { timeout: 10000 });
    await waitVisible(page.getByRole('heading', { name: 'Все станции' }), 'parallel all stations');
    check((await page.getByText('Станция не найдена или удалена').count()) === 0, 'parallel list no terminal');
    check((await page.locator('.station-row').filter({ hasText: 'Остающееся радио' }).count()) === 1 && (await page.locator('.station-row').filter({ hasText: 'Параллельно удаляемое' }).count()) === 0, 'parallel list consistent');
    const stateAfter = await stateSnapshot(page, station.id, station.slug);
    check(stateAfter.hasStationIdKey && stateAfter.sessionStation === station.slug && (await page.locator('.toast--success').count()) === 0, 'parallel close no false cleanup/success');
    await shot(page, 'del-24-parallel-404-after-close-1366x768.png');
    // ordinary 404 is not suppressed once dialog closed/pin released
    await page.goto(`${BASE}/admin/stations/${station.slug}/settings`);
    await waitVisible(page.getByText('Станция не найдена или удалена'), 'ordinary 404 terminal after pin release', 10000);
    await page.goto(`${BASE}/admin/all-stations`);
    await waitVisible(page.getByRole('heading', { name: 'Все станции' }), 'all stations after ordinary 404');
    entry.checks = { background404: bg404.slice(0, 6), errorText: errText, dialogStayed: true, settingsStayed: true, urlStayed: true, noTerminalWhilePinned: true, noFalseSuccess: true, keysSessionPreserved: state.hasStationIdKey && state.sessionStation === station.slug, authStationsKeepPresentRemovedAbsent: true, closeNavigatedAllStations: true, closeNoFalseCleanup: true, ordinary404NotSuppressedAfterRelease: true };
    entry.screenshots = ['del-23-parallel-404-1366x768.png','del-24-parallel-404-after-close-1366x768.png'];
    check(errors.length === 0, `errors: ${errors.join(' | ')}`);
  } finally { await context.close(); }
});

// N4 — deterministic hung DELETE timeout (accelerated client timer), honest error, busy cleared, preview tombstone, retry succeeds, timer/abort cleanup
await runScenario('timeout_abort_and_retry', async (entry) => {
  await reset();
  const { context, page, errors } = await newOwnerContext({ width: 1366, height: 768 });
  try {
    const station = await createOwnerStation('Зависшее удаление', 'timeout-delete', true);
    await seedScopedKeys(page, station.id, station.slug);
    await page.addInitScript(() => {
      const orig = window.setTimeout;
      window.setTimeout = function (fn, ms, ...args) {
        if (typeof ms === 'number' && ms >= 120000) ms = 150;
        return orig.call(this, fn, ms, ...args);
      };
    });
    await page.goto(`${BASE}/admin/stations/${station.slug}/settings`);
    await waitVisible(page.getByRole('heading', { name: 'Настройки', exact: true }), 'timeout settings');
    await setDeleteConfig('timeout', 0);
    const failedDeletes = [];
    page.on('requestfailed', (req) => { if (req.method() === 'DELETE' && new URL(req.url()).pathname === `/api/admin/stations/${station.slug}`) failedDeletes.push(req.failure()?.errorText ?? 'failed'); });
    await installTerminalWatcher(page);
    await page.getByRole('button', { name: 'Удалить радио' }).click();
    const dialog = page.getByRole('dialog', { name: 'Удалить радио?' });
    await waitVisible(dialog, 'timeout dialog');
    await waitFn(async () => (await dialog.locator('.delete-preview__facts').innerText()).includes('1 трек'), { timeout: 5000, label: 'timeout preview track' });
    const confirm = dialog.getByLabel('Название станции для подтверждения');
    await confirm.fill('Зависшее удаление');
    const delBtn = dialog.getByRole('button', { name: 'Удалить навсегда' });
    await waitFn(async () => delBtn.isEnabled(), { timeout: 5000, label: 'timeout enabled' });
    await delBtn.click();
    const errorBlock = dialog.locator('.delete-preview__delete-error');
    await waitFn(async () => { const t = await errorBlock.innerText().catch(() => ''); return t.includes('Превышено время ожидания удаления. Проверьте состояние станции и повторите.') && t.includes('Сервер мог ещё завершать удаление'); }, { timeout: 8000, label: 'timeout error/hint' });
    const errText = await errorBlock.innerText();
    await waitFn(async () => (await dialog.locator('.delete-preview__facts').isVisible()) && (await delBtn.isEnabled()) && (await confirm.inputValue()) === 'Зависшее удаление', { timeout: 6000, label: 'timeout preview refreshed/busy cleared' });
    check(await dialog.isVisible() && await page.getByRole('heading', { name: 'Настройки', exact: true }).isVisible(), 'timeout settings/dialog stay');
    check(new URL(page.url()).pathname === `/admin/stations/${station.slug}/settings`, 'timeout URL stays settings');
    check((await page.getByText('Станция не найдена или удалена').count()) === 0 && (await page.locator('.toast--success').count()) === 0, 'timeout no terminal/success');
    const state = await stateSnapshot(page, station.id, station.slug);
    check(state.hasStationIdKey && state.sessionStation === station.slug && !state.terminalSeen, 'timeout state kept');
    const list = await getJson('/api/admin/stations');
    const me = await getJson('/api/auth/me');
    check(!list.stations.some((s) => s.slug === station.slug) && !me.stations.some((s) => s.slug === station.slug), 'timeout tombstone hidden from list/auth');
    const pr = await api.get(`${BASE}/api/admin/stations/${station.slug}/delete-preview`, { headers: COOKIE });
    check(pr.ok(), `timeout tombstone preview available ${pr.status()}`);
    check(failedDeletes.length >= 1, `DELETE was aborted by timeout: ${JSON.stringify(failedDeletes)}`);
    await errorBlock.scrollIntoViewIfNeeded();
    await sleep(200);
    await shot(page, 'del-25-timeout-1366x768.png');
    await setDeleteConfig('ok', 0);
    await delBtn.click();
    await page.waitForURL(/\/admin\/all-stations$/, { timeout: 10000 });
    await waitVisible(page.getByRole('heading', { name: 'Все станции' }), 'timeout retry all stations');
    await waitFn(async () => (await page.locator('.toast--success').last().innerText().catch(() => '')).includes('Радио удалено'), { timeout: 5000, label: 'timeout retry toast' });
    const toastText = await page.locator('.toast--success').last().innerText();
    const after = await stateSnapshot(page, station.id, station.slug);
    await shot(page, 'del-26-timeout-after-retry-1366x768.png');
    check(!after.hasStationIdKey && !after.hasSlugKey && after.sessionStation === null && !after.terminalSeen, 'timeout retry cleanup');
    // timer/abort cleanup: wait beyond accelerated timeout, create/open another station; no extra failed DELETE/error
    await sleep(450);
    const next = await createOwnerStation('После таймаута', 'post-timeout', false);
    await page.goto(`${BASE}/admin/stations/${next.slug}`);
    await waitVisible(page.getByRole('heading', { name: 'После таймаута' }), 'post timeout station overview');
    await sleep(300);
    check((await page.getByText('Станция не найдена или удалена').count()) === 0 && (await page.locator('.toast--error').count()) === 0, 'no stray timeout errors after cleanup');
    const failedAfter = failedDeletes.length;
    entry.checks = { errorText: errText, deleteAborted: failedDeletes.slice(0, 3), dialogStayed: true, settingsStayed: true, urlStayed: true, busyCleared: true, previewRefreshedTombstone: true, confirmKept: true, retryEnabled: true, scopedKeysSessionKept: true, tombstoneHiddenFromListAndAuth: true, tombstonePreviewStatus: pr.status(), retrySucceeded: true, toast: toastText, keysClearedAfterRetry: !after.hasStationIdKey && !after.hasSlugKey, timerAbortCleanedUp: true, failedDeleteCountAfterCleanup: failedAfter };
    entry.screenshots = ['del-25-timeout-1366x768.png','del-26-timeout-after-retry-1366x768.png'];
    check(errors.length === 0, `errors: ${errors.join(' | ')}`);
  } finally { await context.close(); }
});

// N5 — timeout then server finishes (timeout_finish): retry yields honest 404, clean close, no false success/cleanup/stuck
await runScenario('timeout_finish_then_404_exit', async (entry) => {
  await reset();
  const { context, page, errors } = await newOwnerContext({ width: 1366, height: 768 });
  try {
    const station = await createOwnerStation('Удаление после таймаута', 'timeout-finish', true);
    await seedScopedKeys(page, station.id, station.slug);
    await page.addInitScript(() => {
      const orig = window.setTimeout;
      window.setTimeout = function (fn, ms, ...args) {
        if (typeof ms === 'number' && ms >= 120000) ms = 150;
        return orig.call(this, fn, ms, ...args);
      };
    });
    await page.goto(`${BASE}/admin/stations/${station.slug}/settings`);
    await waitVisible(page.getByRole('heading', { name: 'Настройки', exact: true }), 'timeout finish settings');
    await setDeleteConfig('timeout_finish', 900);
    await installTerminalWatcher(page);
    await page.getByRole('button', { name: 'Удалить радио' }).click();
    const dialog = page.getByRole('dialog', { name: 'Удалить радио?' });
    await waitVisible(dialog, 'timeout finish dialog');
    await waitFn(async () => await dialog.locator('.delete-preview__facts').isVisible(), { timeout: 5000, label: 'timeout finish preview' });
    const confirm = dialog.getByLabel('Название станции для подтверждения');
    await confirm.fill('Удаление после таймаута');
    const delBtn = dialog.getByRole('button', { name: 'Удалить навсегда' });
    await waitFn(async () => delBtn.isEnabled(), { timeout: 5000, label: 'timeout finish enabled' });
    await delBtn.click();
    const errorBlock = dialog.locator('.delete-preview__delete-error');
    await waitFn(async () => { const t = await errorBlock.innerText().catch(() => ''); return t.includes('Превышено время ожидания удаления. Проверьте состояние станции и повторите.') && t.includes('Сервер мог ещё завершать удаление'); }, { timeout: 8000, label: 'timeout finish error/hint' });
    await waitFn(async () => (await dialog.locator('.delete-preview__facts').isVisible()) && (await delBtn.isEnabled()), { timeout: 6000, label: 'timeout finish preview tombstone' });
    const state = await stateSnapshot(page, station.id, station.slug);
    check(state.hasStationIdKey && state.sessionStation === station.slug && !state.terminalSeen, 'timeout finish state kept');
    // wait until server completes deletion after client abort
    await waitFn(async () => (await api.get(`${BASE}/api/admin/stations/${station.slug}/delete-preview`, { headers: COOKIE })).status() === 404, { timeout: 6000, label: 'timeout finish server completed' });
    check((await page.locator('.toast--success').count()) === 0, 'timeout finish no success toast before retry');
    await delBtn.click();
    await waitFn(async () => { const t = await errorBlock.innerText().catch(() => ''); return t.includes('Станция не найдена') && t.includes('Станция не найдена или уже удалена'); }, { timeout: 8000, label: 'timeout finish retry 404 hint' });
    const errText = await errorBlock.innerText();
    check(await dialog.isVisible() && await page.getByRole('heading', { name: 'Настройки', exact: true }).isVisible(), 'timeout finish dialog/settings stay');
    check(new URL(page.url()).pathname === `/admin/stations/${station.slug}/settings`, 'timeout finish URL stays settings');
    check((await page.getByText('Станция не найдена или удалена').count()) === 0 && (await page.locator('.toast--success').count()) === 0, 'timeout finish no terminal/success');
    await waitFn(async () => await delBtn.isDisabled() && await dialog.getByRole('button', { name: 'Отмена' }).isEnabled(), { timeout: 5000, label: 'timeout finish disabled/cancel' });
    const stateAfterRetry = await stateSnapshot(page, station.id, station.slug);
    check(stateAfterRetry.hasStationIdKey && stateAfterRetry.sessionStation === station.slug && !stateAfterRetry.terminalSeen, 'timeout finish 404 keeps state');
    await errorBlock.scrollIntoViewIfNeeded();
    await sleep(200);
    await shot(page, 'del-27-timeout-finish-404-1366x768.png');
    await dialog.getByRole('button', { name: 'Отмена' }).click();
    await waitHidden(dialog, 'timeout finish dialog hidden');
    await page.waitForURL(/\/admin\/all-stations$/, { timeout: 10000 });
    await waitVisible(page.getByRole('heading', { name: 'Все станции' }), 'timeout finish all stations');
    const stateAfterClose = await stateSnapshot(page, station.id, station.slug);
    await sleep(250);
    await shot(page, 'del-28-timeout-finish-after-close-1366x768.png');
    check((await page.getByText('Станция не найдена или удалена').count()) === 0 && (await page.locator('.toast--success').count()) === 0, 'timeout finish close clean no success/terminal');
    check((await page.locator('.station-row').filter({ hasText: 'Удаление после таймаута' }).count()) === 0, 'timeout finish station absent after close');
    check(stateAfterClose.hasStationIdKey && stateAfterClose.sessionStation === station.slug && !stateAfterClose.terminalSeen, 'timeout finish close no false cleanup');
    entry.checks = { errorText: errText, timeoutErrorShown: true, serverCompletedAfterAbort: true, retryReports404: true, dialogStayed: true, settingsStayed: true, urlStayed: true, noTerminal: true, noFalseSuccess: true, stateKeptAfter404: stateAfterRetry.hasStationIdKey, closeNavigatedAllStations: true, closeNoFalseCleanup: stateAfterClose.hasStationIdKey, deleteButtonDisabledAfter404: true };
    entry.screenshots = ['del-27-timeout-finish-404-1366x768.png','del-28-timeout-finish-after-close-1366x768.png'];
    check(errors.length === 0, `errors: ${errors.join(' | ')}`);
  } finally { await context.close(); }
});

// N6 — 422, 400, network errors keep dialog/state/URL then retry succeeds
await runScenario('delete_422_400_network_keep_retry', async (entry) => {
  await reset();
  const { context, page, errors } = await newOwnerContext({ width: 1366, height: 768 });
  try {
    const station = await createOwnerStation('Ошибочное удаление', 'error-modes', false);
    await seedScopedKeys(page, station.id, station.slug);
    await page.goto(`${BASE}/admin/stations/${station.slug}/settings`);
    await waitVisible(page.getByRole('heading', { name: 'Настройки', exact: true }), 'error modes settings');
    let attempts = 0;
    await page.route(`**/api/admin/stations/${station.slug}`, async (route) => {
      if (route.request().method() !== 'DELETE') { await route.continue(); return; }
      attempts += 1;
      if (attempts === 1) { await route.fulfill({ status: 422, contentType: 'application/json', body: JSON.stringify({ detail: { code: 'invalid_body', message: 'Данные не прошли проверку.' } }) }); return; }
      if (attempts === 2) { await route.fulfill({ status: 400, contentType: 'application/json', body: JSON.stringify({ detail: { code: 'invalid_body', message: 'Некорректный запрос.' } }) }); return; }
      if (attempts === 3) { await route.abort('failed'); return; }
      await route.continue();
    });
    await installTerminalWatcher(page);
    await page.getByRole('button', { name: 'Удалить радио' }).click();
    const dialog = page.getByRole('dialog', { name: 'Удалить радио?' });
    await waitVisible(dialog, 'error modes dialog');
    await waitFn(async () => await dialog.locator('.delete-preview__facts').isVisible(), { timeout: 5000, label: 'error modes preview' });
    const confirm = dialog.getByLabel('Название станции для подтверждения');
    const delBtn = dialog.getByRole('button', { name: 'Удалить навсегда' });
    const errorBlock = dialog.locator('.delete-preview__delete-error');
    // 422
    await confirm.fill('Ошибочное удаление');
    await waitFn(async () => delBtn.isEnabled(), { timeout: 5000, label: '422 enabled' });
    await delBtn.click();
    await waitFn(async () => { const t = await errorBlock.innerText().catch(() => ''); return t.includes('Данные не прошли проверку.') && t.includes('Состояние станции изменилось'); }, { timeout: 6000, label: '422 error' });
    check((await confirm.inputValue()) === '' && await dialog.isVisible() && new URL(page.url()).pathname === '/admin/stations/error-modes/settings', '422 keeps dialog/clears confirm');
    check((await page.locator('.toast--success').count()) === 0 && (await stateSnapshot(page, station.id, station.slug)).hasStationIdKey, '422 keeps state/no success');
    await waitFn(async () => confirm.isEnabled(), { timeout: 5000, label: '422 preview reload' });
    await errorBlock.scrollIntoViewIfNeeded(); await sleep(200);
    await shot(page, 'del-29-error-422-1366x768.png');
    // 400
    await confirm.fill('Ошибочное удаление');
    await waitFn(async () => delBtn.isEnabled(), { timeout: 5000, label: '400 enabled' });
    await delBtn.click();
    await waitFn(async () => { const t = await errorBlock.innerText().catch(() => ''); return t.includes('Некорректный запрос.') && t.includes('Состояние станции изменилось'); }, { timeout: 6000, label: '400 error' });
    check((await confirm.inputValue()) === '' && await dialog.isVisible() && (await page.locator('.toast--success').count()) === 0, '400 keeps dialog/clears confirm');
    await waitFn(async () => confirm.isEnabled(), { timeout: 5000, label: '400 preview reload' });
    await errorBlock.scrollIntoViewIfNeeded(); await sleep(200);
    await shot(page, 'del-30-error-400-1366x768.png');
    // network abort
    await confirm.fill('Ошибочное удаление');
    await waitFn(async () => delBtn.isEnabled(), { timeout: 5000, label: 'network enabled' });
    await delBtn.click();
    await waitFn(async () => { const t = await errorBlock.innerText().catch(() => ''); return t.includes('Нет связи с сервером') && t.includes('Проверьте состояние станции и повторите попытку'); }, { timeout: 6000, label: 'network error/hint' });
    check((await confirm.inputValue()) === 'Ошибочное удаление' && await dialog.isVisible() && await page.getByRole('heading', { name: 'Настройки', exact: true }).isVisible() && new URL(page.url()).pathname === '/admin/stations/error-modes/settings', 'network keeps dialog/confirm/url');
    const listAfterErrors = await getJson('/api/admin/stations');
    check(listAfterErrors.stations.some((s) => s.slug === station.slug), 'station visible after 422/400/network');
    const stateAfterErrors = await stateSnapshot(page, station.id, station.slug);
    check(stateAfterErrors.hasStationIdKey && stateAfterErrors.sessionStation === station.slug && !stateAfterErrors.terminalSeen, 'keys/session kept after 400/422/network');
    await waitFn(async () => delBtn.isEnabled(), { timeout: 5000, label: 'network retry enabled' });
    await errorBlock.scrollIntoViewIfNeeded(); await sleep(200);
    await shot(page, 'del-31-error-network-1366x768.png');
    await delBtn.click();
    await page.waitForURL(/\/admin\/all-stations$/, { timeout: 10000 });
    await waitVisible(page.getByRole('heading', { name: 'Все станции' }), 'error modes success');
    await waitFn(async () => (await page.locator('.toast--success').last().innerText().catch(() => '')).includes('Радио удалено'), { timeout: 5000, label: 'error modes toast' });
    const after = await stateSnapshot(page, station.id, station.slug);
    check(!after.hasStationIdKey && after.sessionStation === null && attempts === 4, `error modes final cleanup attempts=${attempts}`);
    entry.checks = { attempts, errors422_400_network: true, dialogStayed: true, urlStayed: true, keysSessionKept: true, noFalseSuccess: true, stationVisibleAfterErrors: true, retrySucceeded: true, keysClearedAfterRetry: !after.hasStationIdKey };
    entry.screenshots = ['del-29-error-422-1366x768.png','del-30-error-400-1366x768.png','del-31-error-network-1366x768.png'];
    check(errors.length === 0, `errors: ${errors.join(' | ')}`);
  } finally { await context.close(); }
});

// N7 — mobile 390 edge states: tombstone close, parallel 404 close, timeout close; overflow 0
await runScenario('edge_states_mobile_390', async (entry) => {
  await reset();
  const { context, page, errors } = await newOwnerContext({ width: 390, height: 844 });
  try {
    const shots = [];
    // A. incomplete tombstone + close
    const stA = await createOwnerStation('Мобильный tombstone', 'mobile-tomb', true);
    await seedScopedKeys(page, stA.id, stA.slug);
    await page.goto(`${BASE}/admin/stations/${stA.slug}/settings`);
    await waitVisible(page.getByRole('heading', { name: 'Настройки', exact: true }), 'mobile tomb settings');
    await setDeleteConfig('incomplete', 800);
    await installTerminalWatcher(page);
    await page.getByRole('button', { name: 'Удалить радио' }).click();
    let dialog = page.getByRole('dialog', { name: 'Удалить радио?' });
    await waitVisible(dialog, 'mobile tomb dialog');
    await dialog.getByLabel('Название станции для подтверждения').fill('Мобильный tombstone');
    let delBtn = dialog.getByRole('button', { name: 'Удалить навсегда' });
    await waitFn(async () => delBtn.isEnabled(), { timeout: 5000, label: 'mobile tomb enabled' });
    await delBtn.click();
    const errBlock = dialog.locator('.delete-preview__delete-error');
    await waitFn(async () => (await errBlock.innerText().catch(() => '')).includes('Станция не удалена полностью'), { timeout: 8000, label: 'mobile tomb error' });
    await waitFn(async () => await dialog.locator('.delete-preview__facts').isVisible() && await dialog.getByRole('button', { name: 'Отмена' }).isEnabled(), { timeout: 5000, label: 'mobile tomb preview' });
    const ovTomb = await overflow(page);
    await errBlock.scrollIntoViewIfNeeded(); await sleep(200);
    await shot(page, 'del-32-tombstone-error-390x844.png'); shots.push('del-32-tombstone-error-390x844.png');
    check(ovTomb.docOverflow <= 1 && ovTomb.bad.length === 0, `mobile tombstone overflow ${JSON.stringify(ovTomb)}`);
    await dialog.getByRole('button', { name: 'Отмена' }).click();
    await waitHidden(dialog, 'mobile tomb dialog hidden');
    await page.waitForURL(/\/admin\/all-stations$/, { timeout: 10000 });
    await waitVisible(page.getByRole('heading', { name: 'Все станции' }), 'mobile tomb all stations');
    const ovTombClose = await overflow(page);
    const stateTomb = await stateSnapshot(page, stA.id, stA.slug);
    await shot(page, 'del-33-tombstone-closed-list-390x844.png'); shots.push('del-33-tombstone-closed-list-390x844.png');
    check(ovTombClose.docOverflow <= 1 && ovTombClose.bad.length === 0 && stateTomb.hasStationIdKey && (await page.locator('.toast--success').count()) === 0, 'mobile tomb close clean/overflow/state');
    // B. parallel 404 + close
    const stB = await createOwnerStation('Мобильный parallel', 'mobile-parallel', true);
    await page.evaluate(({ id, slug }) => { localStorage.setItem(`vd.onboarding.v1:station:acc_owner:${encodeURIComponent(id)}`, JSON.stringify({ status: 'active' })); sessionStorage.setItem('vd.admin.station', slug); }, { id: stB.id, slug: stB.slug });
    await page.goto(`${BASE}/admin/stations/${stB.slug}/settings`);
    await waitVisible(page.getByRole('heading', { name: 'Настройки', exact: true }), 'mobile parallel settings');
    await setDeleteConfig('ok', 0);
    await page.getByRole('button', { name: 'Удалить радио' }).click();
    dialog = page.getByRole('dialog', { name: 'Удалить радио?' });
    await waitVisible(dialog, 'mobile parallel dialog');
    await waitFn(async () => await dialog.locator('.delete-preview__facts').isVisible(), { timeout: 5000, label: 'mobile parallel preview' });
    let bgParallelMobile = 0;
    page.on('response', (res) => {
      const p = new URL(res.url()).pathname;
      if (res.status() === 404 && p.startsWith(`/api/public/stations/${stB.slug}`)) bgParallelMobile += 1;
    });
    const removed = await api.delete(`${BASE}/api/admin/stations/${stB.slug}`, { headers: COOKIE, data: { confirm_name: 'Мобильный parallel' } });
    check(removed.ok(), 'mobile parallel API delete');
    await waitFn(() => bgParallelMobile > 0, { timeout: 6000, label: 'mobile parallel bg404' });
    check(await dialog.isVisible() && new URL(page.url()).pathname === `/admin/stations/${stB.slug}/settings` && (await page.getByText('Станция не найдена или удалена').count()) === 0, 'mobile parallel pinned after bg404');
    await dialog.getByLabel('Название станции для подтверждения').fill('Мобильный parallel');
    delBtn = dialog.getByRole('button', { name: 'Удалить навсегда' });
    await waitFn(async () => delBtn.isEnabled(), { timeout: 5000, label: 'mobile parallel enabled' });
    await delBtn.click();
    const errB = dialog.locator('.delete-preview__delete-error');
    await waitFn(async () => (await errB.innerText().catch(() => '')).includes('Станция не найдена или уже удалена'), { timeout: 8000, label: 'mobile parallel 404' });
    const ov404 = await overflow(page);
    await errB.scrollIntoViewIfNeeded(); await sleep(200);
    await shot(page, 'del-34-parallel-404-390x844.png'); shots.push('del-34-parallel-404-390x844.png');
    check(ov404.docOverflow <= 1 && ov404.bad.length === 0 && await dialog.isVisible() && new URL(page.url()).pathname === `/admin/stations/${stB.slug}/settings`, 'mobile parallel 404 state/overflow');
    await dialog.getByRole('button', { name: 'Отмена' }).click();
    await waitHidden(dialog, 'mobile parallel dialog hidden');
    await page.waitForURL(/\/admin\/all-stations$/, { timeout: 10000 });
    await waitVisible(page.getByRole('heading', { name: 'Все станции' }), 'mobile parallel all stations');
    check((await page.getByText('Станция не найдена или удалена').count()) === 0 && (await stateSnapshot(page, stB.id, stB.slug)).hasStationIdKey, 'mobile parallel close clean/state kept');
    // C. timeout + close (accelerated timeout)
    const stC = await createOwnerStation('Мобильный timeout', 'mobile-timeout', false);
    await page.evaluate(({ id, slug }) => { localStorage.setItem(`vd.onboarding.v1:station:acc_owner:${encodeURIComponent(id)}`, JSON.stringify({ status: 'active' })); sessionStorage.setItem('vd.admin.station', slug); }, { id: stC.id, slug: stC.slug });
    await page.addInitScript(() => {
      const orig = window.setTimeout;
      window.setTimeout = function (fn, ms, ...args) {
        if (typeof ms === 'number' && ms >= 120000) ms = 150;
        return orig.call(this, fn, ms, ...args);
      };
    });
    await page.goto(`${BASE}/admin/stations/${stC.slug}/settings`);
    await waitVisible(page.getByRole('heading', { name: 'Настройки', exact: true }), 'mobile timeout settings');
    await setDeleteConfig('timeout', 0);
    await page.getByRole('button', { name: 'Удалить радио' }).click();
    dialog = page.getByRole('dialog', { name: 'Удалить радио?' });
    await waitVisible(dialog, 'mobile timeout dialog');
    await waitFn(async () => await dialog.locator('.delete-preview__facts').isVisible(), { timeout: 5000, label: 'mobile timeout preview' });
    await dialog.getByLabel('Название станции для подтверждения').fill('Мобильный timeout');
    delBtn = dialog.getByRole('button', { name: 'Удалить навсегда' });
    await waitFn(async () => delBtn.isEnabled(), { timeout: 5000, label: 'mobile timeout enabled' });
    await delBtn.click();
    const errC = dialog.locator('.delete-preview__delete-error');
    await waitFn(async () => { const t = await errC.innerText().catch(() => ''); return t.includes('Превышено время ожидания удаления.') && t.includes('Сервер мог ещё завершать удаление'); }, { timeout: 8000, label: 'mobile timeout error' });
    await waitFn(async () => await dialog.locator('.delete-preview__facts').isVisible() && await dialog.getByRole('button', { name: 'Отмена' }).isEnabled(), { timeout: 5000, label: 'mobile timeout preview' });
    const ovTimeout = await overflow(page);
    await errC.scrollIntoViewIfNeeded(); await sleep(200);
    await shot(page, 'del-35-timeout-390x844.png'); shots.push('del-35-timeout-390x844.png');
    check(ovTimeout.docOverflow <= 1 && ovTimeout.bad.length === 0 && await dialog.isVisible() && new URL(page.url()).pathname === `/admin/stations/${stC.slug}/settings`, 'mobile timeout state/overflow');
    const stateTimeout = await stateSnapshot(page, stC.id, stC.slug);
    check(stateTimeout.hasStationIdKey && stateTimeout.sessionStation === stC.slug && !stateTimeout.terminalSeen, 'mobile timeout state kept');
    await dialog.getByRole('button', { name: 'Отмена' }).click();
    await waitHidden(dialog, 'mobile timeout dialog hidden');
    await page.waitForURL(/\/admin\/all-stations$/, { timeout: 10000 });
    await waitVisible(page.getByRole('heading', { name: 'Все станции' }), 'mobile timeout all stations');
    const ovAfter = await overflow(page);
    await sleep(200);
    await shot(page, 'del-36-edge-after-close-390x844.png'); shots.push('del-36-edge-after-close-390x844.png');
    check(ovAfter.docOverflow <= 1 && ovAfter.bad.length === 0 && (await page.getByText('Станция не найдена или удалена').count()) === 0, 'mobile edge final list clean/overflow');
    entry.checks = { tombstoneOverflow: ovTomb.docOverflow, tombstoneCloseStateKept: stateTomb.hasStationIdKey, parallel404Overflow: ov404.docOverflow, parallelCloseStateKept: true, timeoutOverflow: ovTimeout.docOverflow, timeoutStateKept: stateTimeout.hasStationIdKey, finalOverflow: ovAfter.docOverflow, noTerminal: true };
    entry.screenshots = shots;
    check(errors.length === 0, `errors: ${errors.join(' | ')}`);
  } finally { await context.close(); }
});

results.finished_at = new Date().toISOString();
results.status = results.errors.length === 0 ? 'pass' : 'fail';
fs.writeFileSync(path.join(OUT, 'delete-station-results.json'), JSON.stringify(results, null, 2));
await api.dispose(); await browser.close();
console.log(`DELETE STATION RESULT: ${results.status} (${Object.keys(results.scenarios).length} scenarios)`);
process.exit(results.status === 'pass' ? 0 : 1);
