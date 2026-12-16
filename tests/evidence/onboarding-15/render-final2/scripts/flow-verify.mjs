import { chromium, request as pwRequest } from '/scratch/vdr-o15-render/frontend/node_modules/playwright/index.mjs';
import fs from 'node:fs';
import path from 'node:path';

const BASE = 'http://127.0.0.1:4201';
const OUT = '/scratch/vdr-o15-render/tests/evidence/onboarding15-render-final2';
const SHOTS = path.join(OUT, 'shots');
fs.mkdirSync(SHOTS, { recursive: true });
const MP3 = '/tmp/opencode/o15-render-final2/verify-tone.mp3';
const MP3_BUF = fs.readFileSync(MP3);
const COOKIE = { cookie: 'mock_session=1' };

const results = {
  base: BASE,
  candidate: '293c22848efa55a2edd9e28e9d6ec6a35bdf5d58',
  started_at: new Date().toISOString(),
  mp3_sha256: '7d0cd03315a43d86e48195ea862d869db7d6c9c5c09d1d16dd7a097865f82653',
  scenarios: {},
  errors: [],
};

const api = await pwRequest.newContext({ baseURL: BASE });
async function getJson(p) {
  const r = await api.get(p, { headers: COOKIE });
  if (!r.ok()) throw new Error(`GET ${p} -> ${r.status()} ${await r.text()}`);
  return r.json();
}
async function reset() { const r = await api.get('/api/mock/reset'); if (!r.ok()) throw new Error('reset failed'); }
async function setOwner() { const r = await api.get('/api/mock/set-user?username=owner&role=owner'); if (!r.ok()) throw new Error('setOwner failed'); }
async function createInvitation({ stationIds = [], canCreate = true } = {}) {
  await setOwner();
  const r = await api.post('/api/platform/invitations', { headers: COOKIE, data: { station_ids: stationIds, can_create: canCreate, ttl_hours: 72 } });
  if (!r.ok()) throw new Error(`invite -> ${r.status()}`);
  return (await r.json()).token;
}
async function stationState(slug) { return getJson(`/api/admin/stations/${slug}/station/state`); }
async function tracksCount(slug) { const b = await getJson(`/api/admin/stations/${slug}/tracks?limit=1`); return b.library.count; }
async function stationInfo(slug) { const b = await getJson('/api/admin/stations'); return b.stations.find((s) => s.slug === slug) ?? null; }

function collect(page) {
  const errors = [];
  const allConsole = [];
  page.on('pageerror', (e) => errors.push(`pageerror: ${e.message}`));
  page.on('console', (m) => {
    if (m.type() !== 'error') return;
    const t = m.text();
    allConsole.push(t);
    if (!t.includes('Failed to load resource')) errors.push(`console: ${t}`);
  });
  return { errors, allConsole };
}
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
async function waitFn(fn, { timeout = 12000, label = 'condition', interval = 100 } = {}) {
  const start = Date.now(); let last;
  while (Date.now() - start < timeout) {
    try { last = await fn(); if (last) return last; } catch (e) { last = e; }
    await sleep(interval);
  }
  throw new Error(`Timeout waiting for ${label}; last=${last}`);
}
function check(cond, msg) { if (!cond) throw new Error(`CHECK FAILED: ${msg}`); }
async function shot(page, name, opts = {}) { await page.screenshot({ path: path.join(SHOTS, name), ...opts }); }
async function waitVisible(locator, label, timeout = 12000) {
  await locator.first().waitFor({ state: 'visible', timeout }).catch(() => { throw new Error(`Not visible: ${label}`); });
}
async function waitHidden(locator, label, timeout = 12000) {
  await locator.first().waitFor({ state: 'hidden', timeout }).catch(() => { throw new Error(`Still visible: ${label}`); });
}
async function waitText(locator, text, label, timeout = 12000) {
  await waitFn(async () => (await locator.first().innerText().catch(() => '')).includes(text), { timeout, label: `${label} text="${text}"` });
}
async function accountOnboarding(page) {
  return page.evaluate(() => Object.fromEntries(Object.entries(localStorage).filter(([k]) => k.startsWith('vd.onboarding.v1'))));
}

const browser = await chromium.launch({ executablePath: '/usr/bin/chromium', args: ['--no-sandbox'] });
async function newAccountContext(viewport = { width: 1366, height: 768 }) {
  const context = await browser.newContext({ viewport, permissions: ['clipboard-read', 'clipboard-write'] });
  const page = await context.newPage();
  const errs = collect(page);
  return { context, page, ...errs };
}
async function acceptInvite(page, token, username = 'newhost', password = 'Secret-pass-123') {
  await page.goto(`${BASE}/invite/${token}`);
  await waitVisible(page.getByRole('heading', { name: 'Приглашение в Vanilla Dream Radio' }), 'invite heading');
  await page.getByLabel('Логин').fill(username);
  await page.getByLabel('Пароль', { exact: true }).fill(password);
  await page.getByLabel('Подтверждение пароля').fill(password);
  await page.getByRole('button', { name: 'Создать аккаунт' }).click();
  await page.waitForURL((url) => url.pathname === '/admin/all-stations' || url.pathname.startsWith('/admin/stations/'), { timeout: 15000 });
}
function createDialogOf(page) { return page.getByRole('dialog', { name: 'Создать радио' }); }
function uploadDialogOf(page) { return page.getByRole('dialog', { name: 'Загрузка музыки' }); }
async function fillCreate(dialog, name, slug) {
  await dialog.getByLabel('Название', { exact: true }).fill(name);
  const slugInput = dialog.getByLabel('Адрес станции');
  await sleep(450);
  await slugInput.fill(slug);
  await sleep(450);
  await dialog.getByRole('button', { name: 'Создать радио' }).click();
}
async function uploadFile(dialog, fileOrFiles) {
  await dialog.getByLabel('Выбрать аудиофайлы для загрузки').setInputFiles(fileOrFiles);
}
async function closeUpload(page) {
  const d = uploadDialogOf(page);
  await waitVisible(d, 'upload dialog for close');
  await d.getByRole('button', { name: 'Закрыть' }).click();
  await waitHidden(d, 'upload dialog hidden');
}
async function runScenario(name, fn) {
  const entry = { status: 'running', started_at: new Date().toISOString(), checks: [], steps: [] };
  results.scenarios[name] = entry;
  const step = (m) => entry.steps.push(m);
  try {
    await reset();
    await fn(entry, step);
    entry.status = 'pass';
  } catch (e) {
    entry.status = 'fail';
    entry.error = String(e?.message ?? e);
    results.errors.push({ scenario: name, error: entry.error });
    console.error(`[FAIL] ${name}: ${entry.error}`);
  } finally {
    entry.finished_at = new Date().toISOString();
    console.log(`[${entry.status.toUpperCase()}] ${name} (${entry.steps.length} steps)`);
  }
}

// S1 — O15-RENDER-01: close X -> honest empty -> voluntary resume -> create ->
// library + one-time UploadDialog + active block; skip sync and Library resume.
await runScenario('close_x_voluntary_resume_guided_path', async (entry, step) => {
  const token = await createInvitation({ canCreate: true });
  const { context, page, errors } = await newAccountContext();
  const startRequests = [];
  page.on('request', (r) => { if (r.method() === 'POST' && /\/station\/start$/.test(new URL(r.url()).pathname)) startRequests.push(r.url()); });
  try {
    await acceptInvite(page, token, 'resumehost');
    let dialog = createDialogOf(page);
    await waitVisible(dialog, 'auto create dialog');
    await waitText(page.locator('.first-broadcast'), 'Создайте своё радио', 'step1 block');
    await waitText(page.locator('.first-broadcast'), 'Шаг 1 из 3', 'step1');
    check((await page.locator('.page--all-stations .btn--primary').filter({ hasText: 'Создать радио' }).count()) === 1, 'one primary create action with dialog open');
    await shot(page, 'flow-01-invite-step1-dialog.png');

    await dialog.getByRole('button', { name: 'Закрыть' }).click();
    await waitHidden(dialog, 'dialog closed');
    await waitVisible(page.getByText('Нет доступных станций'), 'honest empty title');
    await waitVisible(page.getByText('Создайте первое радио — оно появится пустым и остановленным.'), 'honest empty desc');
    check((await page.locator('.first-broadcast').count()) === 0, 'block hidden after X');
    check((await page.locator('.page-header').getByRole('button', { name: 'Создать радио' }).count()) === 0, 'no duplicate header create button in empty state');
    check((await page.locator('.page--all-stations .btn--primary').filter({ hasText: 'Создать радио' }).count()) === 1, 'single primary create button in empty state');
    check((await page.locator('.first-broadcast__empty-actions').getByRole('button', { name: 'Создать радио' }).count()) === 1, 'empty actions create visible');
    check((await page.getByRole('button', { name: 'Первый запуск' }).count()) === 1, 'voluntary resume link present');
    const lsSkipped = await accountOnboarding(page);
    check(Object.values(lsSkipped).some((v) => JSON.parse(v).status === 'skipped'), `account skipped after X: ${JSON.stringify(lsSkipped)}`);
    await shot(page, 'flow-02-empty-skipped.png');

    await page.reload();
    await waitVisible(page.getByRole('heading', { name: 'Все станции' }), 'heading after reload');
    await sleep(400);
    check((await createDialogOf(page).count()) === 0 && (await page.locator('.first-broadcast').count()) === 0, 'no auto reopen/block after reload');

    // voluntary resume
    await page.getByRole('button', { name: 'Первый запуск' }).click();
    dialog = createDialogOf(page);
    await waitVisible(dialog, 'dialog after resume');
    await waitText(page.locator('.first-broadcast'), 'Создайте своё радио', 'reactivated step1 block');
    check((await page.locator('.first-broadcast').count()) === 1, 'block active behind dialog after resume');
    const lsResumed = await accountOnboarding(page);
    check(Object.values(lsResumed).some((v) => { const p = JSON.parse(v); return p.status === 'active' && p.resumed === true; }), `account active resumed: ${JSON.stringify(lsResumed)}`);
    await shot(page, 'flow-03-resume-step1-active.png');
    await dialog.getByRole('button', { name: 'Отмена' }).click();
    await waitHidden(dialog, 'dialog cancelled');
    await waitText(page.locator('.first-broadcast'), 'Создайте своё радио', 'block remains after cancel');
    await page.locator('.first-broadcast').getByRole('button', { name: 'Закрыть подсказку «Первый эфир»' }).click();
    await waitHidden(page.locator('.first-broadcast'), 'block hidden after second X');
    check(Object.values(await accountOnboarding(page)).some((v) => JSON.parse(v).status === 'skipped'), 'second X returns to skipped');
    await page.reload();
    await waitVisible(page.getByText('Нет доступных станций'), 'empty after second skip reload');
    await sleep(400);
    check((await page.locator('.first-broadcast').count()) === 0 && (await createDialogOf(page).count()) === 0, 'second skip does not auto reopen');

    // second voluntary resume -> create station
    await page.getByRole('button', { name: 'Первый запуск' }).click();
    dialog = createDialogOf(page);
    await waitVisible(dialog, 'dialog after second resume');
    await waitText(page.locator('.first-broadcast'), 'Создайте своё радио', 'block after second resume');
    const logoPicker = dialog.locator('.station-logo-picker .station-logo');
    await waitVisible(logoPicker, 'logo picker');
    const iconBefore = await logoPicker.getAttribute('data-icon');
    const colorBefore = await logoPicker.getAttribute('data-color');
    check(Boolean(iconBefore && colorBefore), 'logo generated');
    await dialog.getByLabel('Название', { exact: true }).fill('Сиреневый маяк');
    const slugInput = dialog.getByLabel('Адрес станции');
    await waitFn(async () => (await slugInput.inputValue()) === 'sirenevyy-mayak', { label: 'auto slug' });
    await slugInput.fill('mayak-radio');
    await dialog.getByRole('button', { name: 'Другой значок' }).click();
    await waitFn(async () => (await logoPicker.getAttribute('data-icon')) !== iconBefore || (await logoPicker.getAttribute('data-color')) !== colorBefore, { timeout: 6000, label: 'logo changed' }).catch(async () => {
      check(await dialog.getByRole('button', { name: 'Другой значок' }).isEnabled(), 'logo button enabled');
    });
    await shot(page, 'flow-04-create-filled.png');
    await dialog.getByRole('button', { name: 'Создать радио' }).click();
    await page.waitForURL(/\/admin\/stations\/mayak-radio\/library$/, { timeout: 15000 });
    let upload = uploadDialogOf(page);
    await waitVisible(upload, 'auto upload dialog');
    await waitFn(async () => new URL(page.url()).search === '', { label: 'upload query stripped' });
    check(new URL(page.url()).search === '', 'upload query stripped');
    await waitText(page.locator('.first-broadcast'), 'Шаг 2 из 3', 'step2 active');
    const st0 = await stationState('mayak-radio');
    check(st0.desired === 'stopped' && st0.status === 'off', 'new station stopped/off');
    check(startRequests.length === 0, 'no auto start');
    const createLog = await getJson('/api/mock/station-create-log');
    check(createLog.requests.length === 1, `one create request: ${createLog.requests.length}`);
    const info = await stationInfo('mayak-radio');
    check(Boolean(info?.id), 'station id');
    const keys = await accountOnboarding(page);
    check(Object.keys(keys).some((k) => k.includes(info.id)) && Object.values(keys).some((v) => JSON.parse(v).status === 'active'), `scoped station key active: ${JSON.stringify(keys)}`);
    await shot(page, 'flow-05-library-auto-upload.png');
    await closeUpload(page);
    await page.reload();
    await waitVisible(page.getByRole('heading', { name: 'Медиатека' }), 'library after reload');
    await sleep(450);
    check((await createDialogOf(page).count()) === 0 && (await uploadDialogOf(page).count()) === 0, 'no dialogs on reload');
    await waitText(page.locator('.first-broadcast'), 'Шаг 2 из 3', 'step2 persists reload');
    await waitText(page.locator('.library-empty .state__title'), 'Добавьте музыку', 'empty title');
    check((await page.locator('.library-empty .btn--primary').count()) === 1 && (await page.locator('.library-empty__dropzone').count()) === 1, 'empty one button + dropzone');
    check((await page.locator('.toolbar').count()) === 0 && (await page.locator('.track-table').count()) === 0, 'empty hides toolbar/table');
    await shot(page, 'flow-06-library-empty-step2.png');

    // two tabs + X on step2 + Library resume
    const tab2 = await context.newPage();
    await tab2.goto(`${BASE}/admin/stations/mayak-radio/library`);
    await waitText(tab2.locator('.first-broadcast'), 'Шаг 2 из 3', 'tab2 step2');
    await page.locator('.first-broadcast').getByRole('button', { name: 'Закрыть подсказку «Первый эфир»' }).click();
    await waitHidden(page.locator('.first-broadcast'), 'step2 block hidden tab1');
    await waitFn(async () => (await tab2.locator('.first-broadcast').count()) === 0, { label: 'tab2 block hidden via storage sync' });
    await tab2.reload();
    await waitVisible(tab2.locator('.library-empty .state__title'), 'tab2 empty after reload');
    check((await tab2.locator('.first-broadcast').count()) === 0 && (await tab2.getByRole('button', { name: 'Первый запуск' }).count()) === 1, 'tab2 skip persisted and resume link shown');
    await tab2.close();
    await page.reload();
    await waitVisible(page.locator('.library-empty .state__title'), 'tab1 empty after reload');
    check((await page.locator('.first-broadcast').count()) === 0, 'tab1 no block after reload');
    await page.getByRole('button', { name: 'Первый запуск' }).click();
    await waitText(page.locator('.first-broadcast'), 'Шаг 2 из 3', 'Library resume reactivates step2');
    await page.reload();
    await waitText(page.locator('.first-broadcast'), 'Шаг 2 из 3', 'Library resume persists reload');
    await shot(page, 'flow-07-library-resume-step2.png');

    // upload real MP3 + 507/duplicate/bad smoke
    await page.getByRole('button', { name: 'Загрузить музыку' }).click();
    upload = uploadDialogOf(page);
    await waitVisible(upload, 'upload dialog reopened');
    await api.get('/api/mock/disk?reset=1&upload_delay_ms=900');
    await uploadFile(upload, MP3);
    await waitVisible(upload.locator('.upload-item').filter({ hasText: 'verify-tone.mp3' }), 'upload row');
    await waitText(upload.locator('.upload-progress'), 'Загрузка', 'upload indicator');
    await waitText(upload, 'Добавлено: 1', 'upload added', 20000);
    check((await tracksCount('mayak-radio')) === 1, 'server confirmed 1 track');
    check((await uploadDialogOf(page).count()) === 1, 'dialog stays open after import');
    check(startRequests.length === 0, 'no start after import');
    await api.get('/api/mock/disk?upload_delay_ms=0');
    await shot(page, 'flow-08-upload-added.png');
    await api.get('/api/mock/disk?upload_507=1');
    await uploadFile(upload, { name: 'no-space.mp3', mimeType: 'audio/mpeg', buffer: MP3_BUF });
    await waitText(upload, 'Ошибки: 1', '507 error count', 20000);
    await waitVisible(upload.locator('.upload-item--error').filter({ hasText: 'no-space.mp3' }), '507 row');
    check((await tracksCount('mayak-radio')) === 1, '507 keeps count 1');
    await api.get('/api/mock/disk?upload_507=0');
    await uploadFile(upload, { name: 'duplicate tone.mp3', mimeType: 'audio/mpeg', buffer: MP3_BUF });
    await waitText(upload, 'Требуют решения: 1', 'duplicate pending', 20000);
    check((await tracksCount('mayak-radio')) === 1, 'duplicate keeps count 1');
    await uploadFile(upload, { name: 'bad-track.mp3', mimeType: 'audio/mpeg', buffer: MP3_BUF });
    await waitText(upload, 'Ошибки: 2', 'bad file error count', 20000);
    check((await tracksCount('mayak-radio')) === 1, 'bad keeps count 1');
    await shot(page, 'flow-09-upload-errors-duplicate.png');
    await upload.getByRole('button', { name: 'Закрыть' }).click();
    await waitHidden(upload, 'upload hidden');
    await waitText(page.locator('.first-broadcast'), 'Музыка добавлена', 'step3 confirmed');
    await waitText(page.locator('.first-broadcast'), 'Шаг 3 из 3', 'step3');
    await page.reload();
    await waitText(page.locator('.first-broadcast'), 'Музыка добавлена', 'step3 after reload');
    check((await uploadDialogOf(page).count()) === 0, 'no upload dialog on reload with music');
    await page.locator('.first-broadcast').getByRole('link', { name: 'Перейти к запуску эфира' }).click();
    await page.waitForURL(/\/admin\/stations\/mayak-radio$/, { timeout: 15000 });
    await waitVisible(page.getByRole('heading', { name: 'Сиреневый маяк' }), 'overview heading');
    await page.goBack();
    await page.waitForURL(/\/admin\/stations\/mayak-radio\/library$/, { timeout: 10000 });
    await sleep(300);
    check((await uploadDialogOf(page).count()) === 0, 'back does not reopen upload dialog');
    await page.goForward();
    await page.waitForURL(/\/admin\/stations\/mayak-radio$/, { timeout: 10000 });
    await waitVisible(page.getByRole('heading', { name: 'Сиреневый маяк' }), 'overview heading forward');
    await waitText(page.locator('.first-broadcast'), 'Запустите эфир', 'overview step3');
    const mainAction = page.getByTestId('broadcast-main-action');
    await waitText(mainAction, 'Запустить эфир', 'start button');
    check(await mainAction.isEnabled(), 'start enabled');
    const sourceSelect = page.getByLabel('Источник эфира');
    check((await sourceSelect.inputValue()) === 'library', 'system library selected');
    check(((await sourceSelect.locator('option:checked').textContent()) ?? '').includes('Вся медиатека'), 'Вся медиатека selected');
    check((await stationState('mayak-radio')).desired === 'stopped', 'not auto started');
    check(startRequests.length === 0, 'no start before explicit click');
    // manual mode preserved by onboarding/reload
    await page.getByRole('group', { name: 'Режим источника' }).getByRole('button', { name: 'Автоматически' }).click();
    await waitFn(async () => (await stationState('mayak-radio')).mode === 'auto', { label: 'mode auto saved' });
    await page.reload();
    await waitVisible(page.getByRole('heading', { name: 'Сиреневый маяк' }), 'overview after mode reload');
    await waitFn(async () => (await page.getByRole('group', { name: 'Режим источника' }).getByRole('button', { name: 'Автоматически' }).getAttribute('aria-pressed')) === 'true', { label: 'auto mode preserved' });
    check((await stationState('mayak-radio')).mode === 'auto', 'manual auto mode not overwritten');
    await page.getByRole('group', { name: 'Режим источника' }).getByRole('button', { name: 'Плейлист' }).click();
    await waitFn(async () => (await stationState('mayak-radio')).mode === 'playlist', { label: 'playlist mode restored' });
    await waitText(page.locator('.first-broadcast'), 'Запустите эфир', 'ready prompt');
    await shot(page, 'flow-10-overview-ready.png');
    // explicit start pending -> confirmed on_air
    await page.route('**/api/admin/stations/mayak-radio/station/start', async (route) => { await sleep(700); await route.continue(); });
    await mainAction.click();
    await waitText(page.locator('.first-broadcast'), 'Эфир запускается…', 'starting pending');
    check(!(await page.locator('.first-broadcast').innerText()).includes('Ваше радио в эфире'), 'not done while starting');
    await waitText(page.locator('.first-broadcast'), 'Ваше радио в эфире', 'final on air', 15000);
    await page.unroute('**/api/admin/stations/mayak-radio/station/start');
    await waitText(mainAction, 'Остановить эфир', 'stop button');
    const stFinal = await stationState('mayak-radio');
    check(stFinal.desired === 'playing' && stFinal.status === 'on_air', 'server on_air');
    await shot(page, 'flow-11-on-air-final.png');
    // public player new tab no mutation
    const finalBlock = page.locator('.first-broadcast');
    const publicLink = finalBlock.getByRole('link', { name: 'Открыть публичный плеер' });
    check((await publicLink.getAttribute('href')) === '/mayak-radio/', 'public href');
    check((await publicLink.getAttribute('target')) === '_blank', 'public target blank');
    const popupPromise = context.waitForEvent('page');
    await publicLink.click();
    const popup = await popupPromise;
    await popup.waitForLoadState('domcontentloaded');
    await waitVisible(popup.getByText('Сиреневый маяк', { exact: true }).first(), 'public player station name');
    const beforePopup = await stationState('mayak-radio');
    await popup.close();
    const afterPopup = await stationState('mayak-radio');
    check(afterPopup.status === 'on_air' && afterPopup.state_revision === beforePopup.state_revision, 'public player does not mutate broadcast');
    check(new URL(page.url()).pathname === '/admin/stations/mayak-radio', 'admin URL unchanged');
    // copy success + manual fallback
    const copyBtn = finalBlock.getByRole('button', { name: 'Скопировать ссылку на эфир' });
    await copyBtn.click();
    await waitText(finalBlock, 'Ссылка на эфир скопирована', 'copy success');
    const clip = await page.evaluate(() => navigator.clipboard.readText());
    check(clip === `${BASE}/mayak-radio/radio.mp3`, `clipboard canonical: ${clip}`);
    await page.evaluate(() => { Object.defineProperty(navigator, 'clipboard', { configurable: true, value: { writeText: () => Promise.reject(new Error('denied')) } }); });
    await copyBtn.click();
    await waitFn(async () => (await finalBlock.innerText()).includes('Скопируйте ссылку вручную'), { label: 'manual copy fallback' });
    check((await page.locator('#first-broadcast-stream-url').inputValue()) === `${BASE}/mayak-radio/radio.mp3`, 'manual canonical URL');
    check(!(await finalBlock.innerText()).includes('Ссылка на эфир скопирована'), 'no false copy success');
    await shot(page, 'flow-12-copy-manual-fallback.png');
    // done -> completed persistence
    await finalBlock.getByRole('button', { name: 'Готово' }).click();
    await waitHidden(page.locator('.first-broadcast'), 'block hidden after done');
    const lsDone = await accountOnboarding(page);
    check(Object.values(lsDone).some((v) => JSON.parse(v).status === 'completed'), `completed stored: ${JSON.stringify(lsDone)}`);
    await page.reload();
    await waitVisible(page.getByRole('heading', { name: 'Сиреневый маяк' }), 'overview after done');
    await sleep(450);
    check((await page.locator('.first-broadcast').count()) === 0, 'completed not shown after reload');
    check((await stationState('mayak-radio')).status === 'on_air', 'broadcast remains on_air');
    const tab3 = await context.newPage();
    await tab3.goto(`${BASE}/admin/stations/mayak-radio`);
    await waitVisible(tab3.getByRole('heading', { name: 'Сиреневый маяк' }), 'new tab after done');
    await sleep(400);
    check((await tab3.locator('.first-broadcast').count()) === 0, 'new tab completed no block');
    await tab3.close();
    entry.checks.push({
      xCloseHonest: true, onePrimaryCreate: true, resumeReactivatesAccount: true, resumeSecondXReturnsSkip: true,
      resumedCreateUrl: '/admin/stations/mayak-radio/library', uploadDialogOnce: true, queryStripped: true,
      reloadNoDialog: true, backForwardNoDialog: true, step2XAndTabSync: true, libraryResumePersists: true,
      realMp3Uploaded: true, uploadErrors507: true, duplicatePending: true, badFile: true,
      sourceSystemLibrary: true, manualModePreserved: true, noAutoStart: true, pendingShown: true,
      finalOnAir: { desired: stFinal.desired, status: stFinal.status }, publicPlayerNoMutation: true,
      clipboardSuccess: `${BASE}/mayak-radio/radio.mp3`, manualFallback: true, doneCompletedPersist: true,
    });
    check(errors.length === 0, `unexpected errors: ${errors.join(' | ')}`);
  } finally { await context.close(); }
});

// S2 — closed X on steps 2 and 3; start still works manually, no auto block/skip persists.
await runScenario('close_x_steps_2_and_3', async (entry, step) => {
  const token = await createInvitation({ canCreate: true });
  const { context, page, errors } = await newAccountContext();
  try {
    await acceptInvite(page, token, 'xstepshost');
    let dialog = createDialogOf(page);
    await waitVisible(dialog, 'auto create dialog');
    await fillCreate(dialog, 'Шаги радио', 'xsteps-radio');
    await page.waitForURL(/\/admin\/stations\/xsteps-radio\/library$/, { timeout: 15000 });
    let upload = uploadDialogOf(page);
    await waitVisible(upload, 'upload dialog');
    await closeUpload(page);
    await waitText(page.locator('.first-broadcast'), 'Шаг 2 из 3', 'step2');
    // X on step2
    await page.locator('.first-broadcast').getByRole('button', { name: 'Закрыть подсказку «Первый эфир»' }).click();
    await waitHidden(page.locator('.first-broadcast'), 'step2 hidden');
    await page.reload();
    await waitVisible(page.locator('.library-empty .state__title'), 'empty library after skip');
    check((await page.locator('.first-broadcast').count()) === 0, 'step2 skip persists');
    check((await page.getByRole('button', { name: 'Первый запуск' }).count()) === 1, 'library resume visible');
    await page.getByRole('button', { name: 'Первый запуск' }).click();
    await waitText(page.locator('.first-broadcast'), 'Шаг 2 из 3', 'step2 resumed');
    await page.reload();
    await waitText(page.locator('.first-broadcast'), 'Шаг 2 из 3', 'step2 resume persists');
    // upload and go to overview step3
    await page.getByRole('button', { name: 'Загрузить музыку' }).click();
    upload = uploadDialogOf(page);
    await waitVisible(upload, 'upload dialog opened');
    await uploadFile(upload, MP3);
    await waitText(upload, 'Добавлено: 1', 'track added', 20000);
    await upload.getByRole('button', { name: 'Закрыть' }).click();
    await waitHidden(upload, 'upload hidden');
    await waitText(page.locator('.first-broadcast'), 'Шаг 3 из 3', 'step3');
    await page.locator('.first-broadcast').getByRole('link', { name: 'Перейти к запуску эфира' }).click();
    await page.waitForURL(/\/admin\/stations\/xsteps-radio$/, { timeout: 15000 });
    await waitText(page.locator('.first-broadcast'), 'Запустите эфир', 'step3 ov');
    const lsBefore = await accountOnboarding(page);
    check(Object.values(lsBefore).some((v) => JSON.parse(v).status === 'active'), 'active before step3 X');
    await page.locator('.first-broadcast').getByRole('button', { name: 'Закрыть подсказку «Первый эфир»' }).click();
    await waitHidden(page.locator('.first-broadcast'), 'step3 hidden');
    await page.reload();
    await waitVisible(page.getByRole('heading', { name: 'Шаги радио' }), 'overview reload');
    await sleep(400);
    check((await page.locator('.first-broadcast').count()) === 0, 'step3 skip persists');
    check(Object.values(await accountOnboarding(page)).some((v) => JSON.parse(v).status === 'skipped'), 'step3 writes skipped');
    const mainAction = page.getByTestId('broadcast-main-action');
    await waitText(mainAction, 'Запустить эфир', 'start still available');
    await mainAction.click();
    await waitFn(async () => (await stationState('xsteps-radio')).status === 'on_air', { timeout: 12000, label: 'manual start on_air' });
    await waitText(mainAction, 'Остановить эфир', 'stop after manual start');
    check((await page.locator('.first-broadcast').count()) === 0, 'no auto block after manual start');
    entry.checks.push({ step2XSkipPersist: true, step2ResumePersist: true, step3XSkipPersist: true, manualStartStillWorks: true });
    check(errors.length === 0, `errors: ${errors.join(' | ')}`);
  } finally { await context.close(); }
});

// S3 — completed account resume in Library/AllStations; next station gets library?upload=1 without block.
await runScenario('completed_resume_and_next_station_no_repeat_course', async (entry, step) => {
  const token = await createInvitation({ canCreate: true });
  const { context, page, errors } = await newAccountContext();
  try {
    await acceptInvite(page, token, 'completehost');
    let dialog = createDialogOf(page);
    await waitVisible(dialog, 'create dialog');
    await fillCreate(dialog, 'Завершённое радио', 'complete-radio');
    await page.waitForURL(/\/admin\/stations\/complete-radio\/library$/, { timeout: 15000 });
    let upload = uploadDialogOf(page);
    await waitVisible(upload, 'upload dialog');
    await uploadFile(upload, MP3);
    await waitText(upload, 'Добавлено: 1', 'added', 20000);
    await upload.getByRole('button', { name: 'Закрыть' }).click();
    await waitHidden(upload, 'upload hidden');
    await waitText(page.locator('.first-broadcast'), 'Шаг 3 из 3', 'step3');
    await page.locator('.first-broadcast').getByRole('link', { name: 'Перейти к запуску эфира' }).click();
    await page.waitForURL(/\/admin\/stations\/complete-radio$/, { timeout: 15000 });
    await page.getByTestId('broadcast-main-action').click();
    await waitText(page.locator('.first-broadcast'), 'Ваше радио в эфире', 'final', 15000);
    const block = page.locator('.first-broadcast');
    await block.getByRole('button', { name: 'Готово' }).click();
    await waitHidden(block, 'done hidden');
    const lsDone = await accountOnboarding(page);
    check(Object.values(lsDone).some((v) => JSON.parse(v).status === 'completed'), `completed account: ${JSON.stringify(lsDone)}`);
    // next station from selector: library?upload=1 but no course
    await page.getByRole('button', { name: 'Текущая станция: Завершённое радио' }).click();
    const chooser = page.getByRole('dialog', { name: 'Выбор радиостанции' });
    await waitVisible(chooser, 'station chooser');
    await chooser.getByRole('button', { name: 'Создать радио' }).click();
    dialog = createDialogOf(page);
    await waitVisible(dialog, 'second create dialog');
    await fillCreate(dialog, 'Пустое второе', 'empty-second');
    await page.waitForURL(/\/admin\/stations\/empty-second\/library$/, { timeout: 15000 });
    upload = uploadDialogOf(page);
    await waitVisible(upload, 'second upload dialog');
    await waitFn(async () => new URL(page.url()).search === '', { label: 'next station query stripped' });
    check(new URL(page.url()).search === '', 'query stripped for next station');
    check((await page.locator('.first-broadcast').count()) === 0, 'next station gets no repeat course');
    await closeUpload(page);
    await waitVisible(page.locator('.library-empty .state__title'), 'empty second');
    // Library resume for completed account
    await page.getByRole('button', { name: 'Первый запуск' }).click();
    await waitText(page.locator('.first-broadcast'), 'Шаг 2 из 3', 'completed library resume');
    await page.reload();
    await waitText(page.locator('.first-broadcast'), 'Шаг 2 из 3', 'completed library resume persists');
    await page.locator('.first-broadcast').getByRole('button', { name: 'Закрыть подсказку «Первый эфир»' }).click();
    await waitHidden(page.locator('.first-broadcast'), 'hidden after X');
    // Empty all-stations resume for completed account
    await api.get('/api/mock/empty-stations');
    await page.goto(`${BASE}/admin/all-stations`);
    await waitVisible(page.getByRole('heading', { name: 'Все станции' }), 'all stations empty');
    await sleep(400);
    check((await page.locator('.first-broadcast').count()) === 0 && (await createDialogOf(page).count()) === 0, 'no auto guide in empty all-stations for completed');
    await page.getByRole('button', { name: 'Первый запуск' }).click();
    dialog = createDialogOf(page);
    await waitVisible(dialog, 'resume dialog completed');
    await waitText(page.locator('.first-broadcast'), 'Создайте своё радио', 'resumed step1 completed');
    await fillCreate(dialog, 'После завершения', 'after-complete');
    await page.waitForURL(/\/admin\/stations\/after-complete\/library$/, { timeout: 15000 });
    upload = uploadDialogOf(page);
    await waitVisible(upload, 'upload after completed resume');
    await waitText(page.locator('.first-broadcast'), 'Шаг 2 из 3', 'block after completed resume');
    await closeUpload(page);
    await page.reload();
    await waitText(page.locator('.first-broadcast'), 'Шаг 2 из 3', 'after-complete persists');
    entry.checks.push({ completedLibraryResume: true, nextStationNoCourse: true, completedAllStationsResume: true, resumedCreateLibraryUpload: true });
    check(errors.length === 0, `errors: ${errors.join(' | ')}`);
  } finally { await context.close(); }
});

// S4 — owner new station -> library?upload=1 without block; Settings delete clears state; existing admin no block.
await runScenario('owner_new_station_settings_delete_existing_admin', async (entry, step) => {
  await reset();
  const { context, page, errors } = await newAccountContext();
  await context.addCookies([{ name: 'mock_session', value: '1', url: BASE }]);
  try {
    await page.goto(`${BASE}/admin/stations/vanilla-dream`);
    await waitVisible(page.getByRole('heading', { name: 'Vanilla Dream Radio' }), 'owner overview');
    check((await page.locator('.first-broadcast').count()) === 0, 'existing owner overview no block');
    await page.goto(`${BASE}/admin/stations/vanilla-dream/library`);
    await waitVisible(page.locator('.track-table tbody tr').first(), 'owner library rows');
    check((await page.locator('.first-broadcast').count()) === 0, 'existing owner library no block');
    // empty all stations as owner: no auto guide; manual create -> library?upload=1 no block
    await api.get('/api/mock/empty-stations');
    await page.goto(`${BASE}/admin/all-stations`);
    await waitVisible(page.getByRole('heading', { name: 'Все станции' }), 'owner empty all stations');
    await sleep(450);
    check((await createDialogOf(page).count()) === 0 && (await page.locator('.first-broadcast').count()) === 0, 'owner zero stations no auto guide or block');
    check((await page.locator('.page-header').getByRole('button', { name: 'Создать радио' }).count()) === 0, 'owner empty header duplicate hidden');
    check((await page.locator('.page--all-stations .btn--primary').filter({ hasText: 'Создать радио' }).count()) === 1, 'owner one primary create');
    await page.locator('.first-broadcast__empty-actions').getByRole('button', { name: 'Создать радио' }).click();
    let dialog = createDialogOf(page);
    await waitVisible(dialog, 'owner create dialog');
    await fillCreate(dialog, 'Радио владельца', 'owner-empty');
    await page.waitForURL(/\/admin\/stations\/owner-empty\/library$/, { timeout: 15000 });
    let upload = uploadDialogOf(page);
    await waitVisible(upload, 'owner new station upload');
    await waitFn(async () => new URL(page.url()).search === '', { label: 'owner query stripped' });
    check(new URL(page.url()).search === '', 'owner query stripped');
    check((await page.locator('.first-broadcast').count()) === 0, 'owner new station no course block');
    await closeUpload(page);
    await waitVisible(page.locator('.library-empty .state__title'), 'owner empty library');
    await page.reload();
    await sleep(400);
    check((await uploadDialogOf(page).count()) === 0 && (await page.locator('.first-broadcast').count()) === 0, 'owner reload no dialog/block');
    // Settings delete scoped state: activate station guide in Library, then delete from Settings
    await page.getByRole('button', { name: 'Первый запуск' }).click();
    await waitText(page.locator('.first-broadcast'), 'Шаг 2 из 3', 'owner library resume');
    const info = await stationInfo('owner-empty');
    check(Boolean(info?.id), 'owner-empty id');
    const keysBefore = await accountOnboarding(page);
    check(Object.keys(keysBefore).some((k) => k.includes(info.id)), 'station scoped key exists');
    await page.goto(`${BASE}/admin/stations/owner-empty/settings`);
    await waitVisible(page.getByRole('heading', { name: 'Настройки', exact: true }), 'settings page');
    await page.getByRole('button', { name: 'Удалить радио' }).click();
    const del = page.getByRole('dialog', { name: 'Удалить радио?' });
    await waitVisible(del, 'delete dialog');
    await del.getByLabel('Название станции для подтверждения').fill('Радио владельца');
    await del.getByRole('button', { name: 'Удалить навсегда' }).click();
    await waitHidden(del, 'delete dialog hidden');
    await page.waitForURL(/\/admin\/all-stations$/, { timeout: 15000 });
    const keysAfter = await accountOnboarding(page);
    check(!Object.keys(keysAfter).some((k) => k.includes(info.id) || k.includes('owner-empty')), `scoped state cleared via Settings delete: ${JSON.stringify(keysAfter)}`);
    // works again after deletion (all stations now empty: vanilla hidden too)
    await waitVisible(page.getByRole('button', { name: 'Первый запуск' }), 'resume after settings delete');
    await page.getByRole('button', { name: 'Первый запуск' }).click();
    dialog = createDialogOf(page);
    await waitVisible(dialog, 'after delete dialog');
    await waitText(page.locator('.first-broadcast'), 'Создайте своё радио', 'resumed step1 after delete');
    await fillCreate(dialog, 'После удаления', 'after-delete');
    await page.waitForURL(/\/admin\/stations\/after-delete\/library$/, { timeout: 15000 });
    upload = uploadDialogOf(page);
    await waitVisible(upload, 'after delete upload');
    await waitText(page.locator('.first-broadcast'), 'Шаг 2 из 3', 'onboarding works after delete');
    await closeUpload(page);
    await shot(page, 'flow-13-owner-onboarding-after-delete.png');
    // primed existing admin assigned station: no block
    await api.get('/api/mock/empty-stations?empty=0');
    await api.get('/api/mock/set-user?username=ops&role=admin&can_create=1&stations=vanilla-dream');
    const adminCtx = await browser.newContext({ viewport: { width: 1366, height: 768 } });
    await adminCtx.addCookies([{ name: 'mock_session', value: '1', url: BASE }]);
    const adminPage = await adminCtx.newPage();
    const adminErrs = collect(adminPage);
    try {
      await adminPage.goto(`${BASE}/`);
      await adminPage.evaluate(() => localStorage.setItem('vd.onboarding.v1:account:acc_admin', JSON.stringify({ status: 'active' })));
      await adminPage.goto(`${BASE}/admin/stations/vanilla-dream`);
      await waitVisible(adminPage.getByRole('heading', { name: 'Vanilla Dream Radio' }), 'primed admin overview');
      check((await adminPage.locator('.first-broadcast').count()) === 0, 'primed admin assigned station no block overview');
      await adminPage.goto(`${BASE}/admin/stations/vanilla-dream/library`);
      await waitVisible(adminPage.locator('.track-table tbody tr').first(), 'primed admin library');
      check((await adminPage.locator('.first-broadcast').count()) === 0, 'primed admin assigned station no block library');
      check(adminErrs.errors.length === 0, `admin errors: ${adminErrs.errors.join(' | ')}`);
    } finally { await adminCtx.close(); }
    entry.checks.push({ existingOwnerNoBlock: true, ownerNewStationLibraryUploadNoBlock: true, settingsDeleteClearsScoped: true, onboardingWorksAfterDelete: true, primedAdminAssignedNoBlock: true });
    check(errors.length === 0, `errors: ${errors.join(' | ')}`);
  } finally { await context.close(); }
});

// S5 — assigned invites (create gating, second station no repeat course, other tab kept), no-right state.
await runScenario('invite_matrix_assigned_no_right', async (entry, step) => {
  // assigned + can_create true
  {
    const token = await createInvitation({ stationIds: ['st_vanilladream'], canCreate: true });
    const { context, page, errors } = await newAccountContext();
    try {
      await acceptInvite(page, token, 'assignedcan');
      await page.waitForURL(/\/admin\/stations\/vanilla-dream$/, { timeout: 15000 });
      await waitVisible(page.getByRole('heading', { name: 'Vanilla Dream Radio' }), 'assigned heading');
      check((await page.locator('.first-broadcast').count()) === 0 && (await createDialogOf(page).count()) === 0, 'assigned station no block/dialog');
      const otherTab = await context.newPage();
      await otherTab.goto(`${BASE}/admin/stations/vanilla-dream`);
      await waitVisible(otherTab.getByRole('heading', { name: 'Vanilla Dream Radio' }), 'other tab heading');
      await page.getByRole('button', { name: 'Текущая станция: Vanilla Dream Radio' }).click();
      const chooser = page.getByRole('dialog', { name: 'Выбор радиостанции' });
      await waitVisible(chooser, 'chooser');
      check((await chooser.getByRole('button', { name: 'Создать радио' }).count()) === 1, 'create exposed with can_create=true');
      await chooser.getByRole('button', { name: 'Создать радио' }).click();
      const dialog = createDialogOf(page);
      await waitVisible(dialog, 'create dialog assigned admin');
      await fillCreate(dialog, 'Второе радио админа', 'admin-second');
      await page.waitForURL(/\/admin\/stations\/admin-second\/library$/, { timeout: 15000 });
      const upload = uploadDialogOf(page);
      await waitVisible(upload, 'admin second upload dialog');
      check((await page.locator('.first-broadcast').count()) === 0, 'experienced admin new station gets no repeat course');
      await closeUpload(page);
      await waitVisible(page.locator('.library-empty .state__title'), 'empty second admin station');
      await sleep(300);
      check(otherTab.url().endsWith('/admin/stations/vanilla-dream'), `other tab stays selected: ${otherTab.url()}`);
      check((await otherTab.getByRole('heading', { name: 'Vanilla Dream Radio' }).count()) === 1, 'other tab still on vanilla-dream');
      await otherTab.close();
      entry.checks.push({ assignedCanCreate: true, assignedOtherTabKept: true, adminSecondStationNoCourse: true });
      check(errors.length === 0, `errors assignedcan: ${errors.join(' | ')}`);
    } finally { await context.close(); }
  }
  // assigned + can_create false
  {
    const token = await createInvitation({ stationIds: ['st_vanilladream'], canCreate: false });
    const { context, page, errors } = await newAccountContext();
    try {
      await acceptInvite(page, token, 'assignednocan');
      await page.waitForURL(/\/admin\/stations\/vanilla-dream$/, { timeout: 15000 });
      await waitVisible(page.getByRole('heading', { name: 'Vanilla Dream Radio' }), 'assigned no can');
      check((await page.locator('.first-broadcast').count()) === 0 && (await createDialogOf(page).count()) === 0, 'assigned nocan no block/dialog');
      await page.getByRole('button', { name: 'Текущая станция: Vanilla Dream Radio' }).click();
      const chooser = page.getByRole('dialog', { name: 'Выбор радиостанции' });
      await waitVisible(chooser, 'chooser nocan');
      check((await chooser.getByRole('button', { name: 'Создать радио' }).count()) === 0, 'create hidden when can_create=false');
      entry.checks.push({ assignedNoCreate: true });
      check(errors.length === 0, `errors assignednocan: ${errors.join(' | ')}`);
    } finally { await context.close(); }
  }
  // no stations + can_create false
  {
    const token = await createInvitation({ canCreate: false });
    const { context, page, errors } = await newAccountContext();
    try {
      await acceptInvite(page, token, 'norights');
      await waitVisible(page.getByText('У вас пока нет доступных радиостанций'), 'no rights title');
      await waitVisible(page.getByText('Доступ к радиостанциям назначает владелец платформы.'), 'no rights desc');
      check((await page.getByRole('button', { name: 'Создать радио' }).count()) === 0, 'no forbidden create button');
      check((await page.locator('.first-broadcast').count()) === 0 && (await createDialogOf(page).count()) === 0, 'no block/dialog no-right');
      const mutations = [];
      page.on('request', (r) => { if (r.method() !== 'GET') mutations.push(`${r.method()} ${new URL(r.url()).pathname}`); });
      await page.reload();
      await waitVisible(page.getByText('У вас пока нет доступных радиостанций'), 'no rights after reload');
      await sleep(400);
      check(mutations.length === 0, `no forbidden mutations: ${mutations.join(',')}`);
      await shot(page, 'flow-14-no-right-honest.png');
      entry.checks.push({ noStationsNoCreateHonest: true });
      check(errors.length === 0, `errors norights: ${errors.join(' | ')}`);
    } finally { await context.close(); }
  }
});

// S6 — provisioning/network/idempotent retry keep draft and one station.
await runScenario('create_failure_network_idempotent_retry', async (entry, step) => {
  const token = await createInvitation({ canCreate: true });
  const { context, page, errors } = await newAccountContext();
  try {
    await acceptInvite(page, token, 'retryhost');
    const dialog = createDialogOf(page);
    await waitVisible(dialog, 'create dialog');
    await dialog.getByLabel('Название', { exact: true }).fill('Черновик после сбоя');
    await dialog.getByLabel('Адрес станции').fill('retry-radio');
    await dialog.getByLabel('Описание').fill('Описание должно сохраниться');
    await waitVisible(dialog.getByRole('button', { name: 'Другой значок' }), 'logo button');
    const logo = dialog.locator('.station-logo-picker .station-logo');
    const icon = await logo.getAttribute('data-icon');
    const color = await logo.getAttribute('data-color');
    let attempts = 0;
    const keys = [];
    await page.route('**/api/admin/stations', async (route) => {
      if (route.request().method() !== 'POST') { await route.continue(); return; }
      attempts += 1;
      keys.push(String(route.request().headers()['idempotency-key'] ?? ''));
      if (attempts === 1) { await route.abort('failed'); return; }
      if (attempts === 2) {
        const created = await route.fetch();
        check(created.status() === 201, `server created attempt2 ${created.status()}`);
        await route.fulfill({ status: 502, contentType: 'application/json', body: JSON.stringify({ detail: { code: 'station_provision_failed', message: 'Не удалось подготовить службы станции.', error_id: 'err_o15_new' } }) });
        return;
      }
      await route.continue();
    });
    const createBtn = dialog.getByRole('button', { name: 'Создать радио' });
    await createBtn.click();
    await waitVisible(dialog.locator('.create-station-error'), 'network error');
    check((await dialog.locator('.create-station-error').innerText()).includes('Повторите попытку'), 'network error text');
    check((await dialog.getByLabel('Название', { exact: true }).inputValue()) === 'Черновик после сбоя', 'name kept');
    check((await dialog.getByLabel('Адрес станции').inputValue()) === 'retry-radio', 'slug kept');
    check((await dialog.getByLabel('Описание').inputValue()) === 'Описание должно сохраниться', 'desc kept');
    check((await logo.getAttribute('data-icon')) === icon && (await logo.getAttribute('data-color')) === color, 'logo kept');
    await createBtn.click();
    await waitFn(async () => (await dialog.locator('.create-station-error').innerText().catch(() => '')).includes('err_o15_new'), { timeout: 10000, label: 'provision error id' });
    const provErr = await dialog.locator('.create-station-error').innerText();
    check(provErr.includes('err_o15_new'), 'error id shown');
    check((await dialog.getByLabel('Название', { exact: true }).inputValue()) === 'Черновик после сбоя', 'draft kept after 502');
    await createBtn.click();
    await page.waitForURL(/\/admin\/stations\/retry-radio\/library$/, { timeout: 15000 });
    const upload = uploadDialogOf(page);
    await waitVisible(upload, 'upload after retry');
    await waitText(page.locator('.first-broadcast'), 'Шаг 2 из 3', 'step2 after retry');
    check(attempts === 3 && keys[0] && keys[0] === keys[1] && keys[1] === keys[2], `idempotency keys: ${keys.join('|')}`);
    const pubs = await getJson('/api/public/stations');
    check(pubs.stations.filter((s) => s.slug === 'retry-radio').length === 1, 'exactly one station');
    const log = await getJson('/api/mock/station-create-log');
    check(log.requests.filter((r) => r.slug === 'retry-radio').length === 2, `server-received attempts: ${log.requests.length}`);
    entry.checks.push({ networkAbort: true, provision502: true, errorId: 'err_o15_new', draftRetained: true, sameKey: keys[0], stationCount: 1, attempts: 3 });
    check(errors.length === 0, `errors: ${errors.join(' | ')}`);
  } finally { await context.close(); }
});

// S7 — library distinct states.
await runScenario('library_states_filter_loading_error_unknown', async (entry, step) => {
  const created = await api.post('/api/admin/stations', { headers: COOKIE, data: { name: 'Пустое радио', slug: 'empty-radio' } });
  check(created.status() === 201, 'create empty-radio');
  const { context, page, errors } = await newAccountContext();
  await context.addCookies([{ name: 'mock_session', value: '1', url: BASE }]);
  try {
    await page.goto(`${BASE}/admin/stations/empty-radio/library`);
    await waitText(page.locator('.library-empty .state__title'), 'Добавьте музыку', 'empty title');
    await waitVisible(page.getByText('Загрузите хотя бы один трек, чтобы запустить эфир'), 'empty desc');
    check((await page.locator('.library-empty .btn--primary').count()) === 1 && (await page.locator('.library-empty__dropzone').count()) === 1, 'one button + dropzone');
    check((await page.locator('.toolbar').count()) === 0 && (await page.getByLabel('Поиск по медиатеке').count()) === 0, 'empty hides toolbar/search');
    await page.goto(`${BASE}/admin/stations/vanilla-dream/library`);
    await waitVisible(page.locator('.track-table tbody tr').first(), 'tracks');
    await page.getByLabel('Поиск по медиатеке').fill('нет-такого-трека');
    await waitVisible(page.getByText('Ничего не найдено'), 'no matches');
    check((await page.getByText('Добавьте музыку').count()) === 0, 'no upload CTA on filter miss');
    await page.getByRole('button', { name: 'Сбросить фильтр' }).click();
    await waitVisible(page.locator('.track-table tbody tr').first(), 'reset filter');
    await page.route('**/api/admin/stations/empty-radio/tracks**', async (route) => { await sleep(600); await route.continue(); });
    await page.goto(`${BASE}/admin/stations/empty-radio/library`);
    await waitVisible(page.getByText('Загружаем медиатеку…'), 'loading');
    await waitFn(async () => (await page.locator('.library-empty .state__title').count()) === 1, { label: 'empty after loading' });
    await page.unroute('**/api/admin/stations/empty-radio/tracks**');
    await page.route('**/api/admin/stations/empty-radio/tracks**', (route) => route.fulfill({ status: 500, contentType: 'application/json', body: JSON.stringify({ detail: { code: 'internal_error', message: 'Сбой чтения медиатеки' } }) }));
    await page.reload();
    await waitVisible(page.getByText('Не удалось загрузить данные'), 'error state');
    await waitVisible(page.getByText('Сбой чтения медиатеки'), 'error message');
    check((await page.locator('.library-empty .state__title').count()) === 0, 'error not empty');
    await page.unroute('**/api/admin/stations/empty-radio/tracks**');
    await page.route('**/api/admin/stations/empty-radio/tracks**', (route) => route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ items: [], total: 0 }) }));
    await page.reload();
    await waitVisible(page.getByText('Не удалось загрузить данные'), 'unknown count error');
    check((await page.locator('.library-empty .state__title').count()) === 0, 'unknown not empty');
    await page.unroute('**/api/admin/stations/empty-radio/tracks**');
    entry.checks.push({ empty: true, filterMiss: true, loading: true, error: true, unknownCount: true });
    check(errors.length === 0, `errors: ${errors.join(' | ')}`);
  } finally { await context.close(); }
});

// S8 — upload cancel semantics (full body imported on server, no optimistic UI) + partial batch.
await runScenario('upload_cancel_no_false_optimism_and_partial_batch', async (entry, step) => {
  const token = await createInvitation({ canCreate: true });
  const { context, page, errors } = await newAccountContext();
  try {
    await acceptInvite(page, token, 'cancelhost');
    let dialog = createDialogOf(page);
    await waitVisible(dialog, 'create dialog');
    await fillCreate(dialog, 'Отменяемое радио', 'cancel-radio');
    await page.waitForURL(/\/admin\/stations\/cancel-radio\/library$/, { timeout: 15000 });
    let upload = uploadDialogOf(page);
    await waitVisible(upload, 'upload dialog');
    await api.get('/api/mock/disk?reset=1&upload_delay_ms=1500');
    await uploadFile(upload, { name: 'slow-tone.mp3', mimeType: 'audio/mpeg', buffer: MP3_BUF });
    await waitVisible(upload.locator('.upload-item--uploading').filter({ hasText: 'slow-tone.mp3' }), 'uploading row');
    await waitFn(async () => {
      const b = await getJson('/api/mock/upload-attempts');
      return b.attempts[0]?.body_complete === true;
    }, { timeout: 6000, label: 'body complete' });
    await upload.getByRole('button', { name: 'Отменить' }).click();
    await waitVisible(upload.locator('.upload-item--error').filter({ hasText: 'slow-tone.mp3' }), 'cancel error row');
    await waitText(upload.locator('.upload-item--error'), 'Загрузка отменена', 'cancel error text');
    await waitText(upload, 'Добавлено: 0', 'no optimistic added');
    await waitText(page.locator('.first-broadcast'), 'Шаг 2 из 3', 'step2 kept after cancel');
    check(!(await page.locator('.first-broadcast').innerText()).includes('Музыка добавлена'), 'no optimistic step3');
    await waitFn(async () => (await tracksCount('cancel-radio')) === 1, { timeout: 10000, label: 'server imported despite cancel' });
    check((await page.locator('.first-broadcast').innerText()).includes('Шаг 2 из 3'), 'UI still no optimistic success before refresh');
    await page.reload();
    await waitVisible(page.locator('.track-table tbody tr').first(), 'server imported track after reload');
    await waitText(page.locator('.first-broadcast'), 'Шаг 3 из 3', 'step3 after refresh');
    await waitText(page.locator('.first-broadcast'), 'Музыка добавлена', 'added after refresh');
    await api.get('/api/mock/disk?upload_delay_ms=0');
    // clear previous batch via UI Hide, then partial batch: one good + one bad in same selection
    await page.getByRole('button', { name: 'Загрузить', exact: true }).click();
    upload = uploadDialogOf(page);
    await waitVisible(upload, 'upload dialog reopened');
    await waitText(upload, 'Добавлено: 0', 'clean batch counters after reload');
    await waitVisible(upload.getByText('Файлы ещё не выбраны'), 'clean upload dialog');
    await uploadFile(upload, [
      { name: 'second-good.mp3', mimeType: 'audio/mpeg', buffer: MP3_BUF },
      { name: 'bad-partial.mp3', mimeType: 'audio/mpeg', buffer: MP3_BUF },
    ]);
    await waitText(upload, 'Добавлено: 1', 'partial added', 20000);
    await waitText(upload, 'Ошибки: 1', 'partial error', 20000);
    await waitVisible(upload.locator('.upload-item--error').filter({ hasText: 'bad-partial.mp3' }), 'partial bad row');
    await waitVisible(upload.locator('.upload-item--added').filter({ hasText: 'second-good.mp3' }), 'partial added row');
    check((await tracksCount('cancel-radio')) === 2, 'partial batch imported only valid file');
    check((await uploadDialogOf(page).count()) === 1, 'dialog stays open on partial batch');
    await shot(page, 'flow-15-partial-batch.png');
    entry.checks.push({ cancelNoOptimism: true, backendImportAfterCancel: true, refreshShowsActual: true, partialBatchAdded1Error1: true });
    check(errors.length === 0, `errors: ${errors.join(' | ')}`);
  } finally { await context.close(); }
});

// S9 — start failure/retry/pending close/source unchanged + revoked ACL.
await runScenario('start_error_pending_close_and_revoked_acl', async (entry, step) => {
  const token = await createInvitation({ canCreate: true });
  const { context, page, errors } = await newAccountContext();
  try {
    await acceptInvite(page, token, 'starthost');
    let dialog = createDialogOf(page);
    await waitVisible(dialog, 'create dialog');
    await fillCreate(dialog, 'Стартовое радио', 'start-radio');
    await page.waitForURL(/\/admin\/stations\/start-radio\/library$/, { timeout: 15000 });
    const upload = uploadDialogOf(page);
    await waitVisible(upload, 'upload dialog');
    await uploadFile(upload, MP3);
    await waitText(upload, 'Добавлено: 1', 'added', 20000);
    await upload.getByRole('button', { name: 'Закрыть' }).click();
    await waitHidden(upload, 'upload hidden');
    await page.locator('.first-broadcast').getByRole('link', { name: 'Перейти к запуску эфира' }).click();
    await page.waitForURL(/\/admin\/stations\/start-radio$/, { timeout: 15000 });
    const block = page.locator('.first-broadcast');
    const mainAction = page.getByTestId('broadcast-main-action');
    await waitVisible(mainAction, 'main action');
    await page.route('**/api/admin/stations/start-radio/station/status', async (route) => {
      const resp = await route.fetch();
      const data = await resp.json();
      data.source_has_tracks = false;
      await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(data) });
    });
    const mutations = [];
    page.on('request', (r) => { if (r.method() !== 'GET') mutations.push(`${r.method()} ${new URL(r.url()).pathname}`); });
    await page.reload();
    await waitText(block, 'Нужна музыка для источника', 'source unavailable');
    const chooseMusic = block.getByRole('link', { name: 'Выбрать музыку' });
    check((await chooseMusic.getAttribute('href')) === '/admin/stations/start-radio/library', 'choose music href');
    check(mutations.filter((m) => m.includes('/station/mode')).length === 0, 'source unavailable no mode overwrite');
    await page.unroute('**/api/admin/stations/start-radio/station/status');
    await page.reload();
    await waitText(block, 'Запустите эфир', 'prompt restored');
    let startAttempts = 0;
    const stopRequests = [];
    page.on('request', (r) => { if (r.method() === 'POST' && r.url().endsWith('/station/stop')) stopRequests.push(r.url()); });
    await page.route('**/api/admin/stations/start-radio/station/start', async (route) => {
      startAttempts += 1;
      if (startAttempts === 1) { await route.abort('failed'); return; }
      await sleep(300);
      await route.continue();
    });
    await mainAction.click();
    await waitText(block, 'Не удалось запустить эфир', 'start error');
    await waitText(mainAction, 'Запустить эфир', 'start label after error');
    check(await mainAction.isEnabled(), 'retry enabled');
    check((await stationState('start-radio')).desired === 'stopped', 'server stopped after error');
    check(!(await block.innerText()).includes('Ваше радио в эфире'), 'no false on air');
    check(stopRequests.length === 0, 'no stop after failed start');
    await shot(page, 'flow-16-start-error.png');
    await mainAction.click();
    await waitText(block, 'Эфир запускается…', 'starting pending retry');
    await block.getByRole('button', { name: 'Закрыть подсказку «Первый эфир»' }).click();
    await waitHidden(block, 'block closed pending');
    await waitFn(async () => (await stationState('start-radio')).status === 'on_air', { timeout: 12000, label: 'server on_air after hint close' });
    await waitText(mainAction, 'Остановить эфир', 'stop button');
    check(stopRequests.length === 0, 'no stop sent when closing hint');
    entry.checks.push({ sourceUnavailableNoModeOverwrite: true, startErrorHonest: true, retryWorks: true, pendingCloseKeepsAcceptedStart: true });
    check(errors.length === 0, `errors start: ${errors.join(' | ')}`);
  } finally { await context.close(); }
  // revoked ACL scenario
  await reset();
  const token2 = await createInvitation({ canCreate: true });
  const ctx2 = await browser.newContext({ viewport: { width: 1366, height: 768 } });
  const p2 = await ctx2.newPage();
  const errs2 = collect(p2);
  try {
    await acceptInvite(p2, token2, 'revokehost');
    const d2 = createDialogOf(p2);
    await waitVisible(d2, 'revoke create dialog');
    await fillCreate(d2, 'Отзываемое радио', 'revoke-radio');
    await p2.waitForURL(/\/admin\/stations\/revoke-radio\/library$/, { timeout: 15000 });
    const up2 = uploadDialogOf(p2);
    await waitVisible(up2, 'revoke upload');
    await closeUpload(p2);
    await waitText(p2.locator('.first-broadcast'), 'Шаг 2 из 3', 'revoke step2');
    await p2.route('**/api/admin/stations/revoke-radio/tracks**', (route) => route.fulfill({ status: 403, contentType: 'application/json', body: JSON.stringify({ detail: { code: 'station_forbidden', message: 'Доступ к станции отсутствует' } }) }));
    await p2.getByRole('button', { name: 'Обновить список' }).click();
    await waitVisible(p2.getByText('Доступ к станции отозван'), 'revoked title', 15000);
    check((await p2.locator('.first-broadcast').count()) === 0, 'block removed on revoked ACL');
    check((await p2.getByRole('link', { name: 'Доступные станции' }).count()) === 1, 'available stations link');
    await shot(p2, 'flow-17-revoked-acl.png');
    entry.checks.push({ revokedAclClearsOnboarding: true });
    check(errs2.errors.length === 0, `revoke errors: ${errs2.errors.join(' | ')}`);
  } finally { await ctx2.close(); }
});

// S10 — admin boundary.
await runScenario('admin_permission_boundary_ui', async (entry, step) => {
  const token = await createInvitation({ stationIds: ['st_vanilladream'], canCreate: false });
  const { context, page, errors } = await newAccountContext();
  try {
    await acceptInvite(page, token, 'boundaryadmin');
    await page.waitForURL(/\/admin\/stations\/vanilla-dream$/, { timeout: 15000 });
    await page.goto(`${BASE}/admin/stations/vanilla-dream/settings`);
    await waitVisible(page.getByRole('heading', { name: 'Настройки', exact: true }), 'settings');
    check((await page.getByRole('tablist', { name: 'Настройки' }).count()) === 0 && (await page.locator('.settings-tabs').count()) === 0, 'admin no tab strip');
    check((await page.getByRole('heading', { name: 'Опасные действия' }).count()) === 0, 'admin no dangerous actions');
    const platformResp = await page.evaluate(async () => (await fetch('/api/platform/admins')).status);
    check(platformResp === 403, `platform forbidden ${platformResp}`);
    await page.goto(`${BASE}/admin/stations/vanilla-dream`);
    await waitVisible(page.getByRole('heading', { name: 'Vanilla Dream Radio' }), 'admin overview');
    check((await page.locator('.pb-engine').count()) === 0, 'admin no engine block');
    check((await page.locator('.pb-air button').count()) === 0, 'admin no air buttons');
    entry.checks.push({ adminNoTabStrip: true, adminNoDangerous: true, adminNoEngine: true, platformForbidden: 403 });
    check(errors.length === 0, `errors: ${errors.join(' | ')}`);
  } finally { await context.close(); }
});

// S11 — invite token errors + network vs unauthenticated session failure.
await runScenario('invite_token_and_session_errors', async (entry, step) => {
  // used token
  const token = await createInvitation({ canCreate: true });
  const ctx = await browser.newContext({ viewport: { width: 1366, height: 768 } });
  const page = await ctx.newPage();
  const errs = collect(page);
  try {
    await acceptInvite(page, token, 'usedhost');
    const ctx2 = await browser.newContext();
    const p2 = await ctx2.newPage();
    await p2.goto(`${BASE}/invite/${token}`);
    await waitVisible(p2.getByRole('heading', { name: 'Приглашение недействительно' }), 'used token error');
    await waitVisible(p2.getByText(/Приглашение уже использовано/), 'used message');
    await ctx2.close();
    // revoked token (keep usedhost account for conflict check below)
    const tokenRevoked = await createInvitation({ canCreate: true });
    const list = await getJson('/api/platform/invitations');
    const target = list.invitations.find((i) => i.state === 'pending');
    const del = await api.delete(`/api/platform/invitations/${target.id}`, { headers: COOKIE });
    check(del.ok(), 'revoke invitation');
    const ctx3 = await browser.newContext();
    const p3 = await ctx3.newPage();
    await p3.goto(`${BASE}/invite/${tokenRevoked}`);
    await waitVisible(p3.getByRole('heading', { name: 'Приглашение недействительно' }), 'revoked token error');
    await waitVisible(p3.getByText(/Приглашение было отозвано/), 'revoked message');
    await ctx3.close();
    // username conflict
    const tokenConflict = await createInvitation({ canCreate: true });
    const ctx4 = await browser.newContext();
    const p4 = await ctx4.newPage();
    await p4.goto(`${BASE}/invite/${tokenConflict}`);
    await waitVisible(p4.getByRole('heading', { name: 'Приглашение в Vanilla Dream Radio' }), 'conflict invite');
    await p4.getByLabel('Логин').fill('usedhost');
    await p4.getByLabel('Пароль', { exact: true }).fill('Secret-pass-123');
    await p4.getByLabel('Подтверждение пароля').fill('Secret-pass-123');
    await p4.getByRole('button', { name: 'Создать аккаунт' }).click();
    await waitVisible(p4.getByText('Этот логин уже занят'), 'username taken');
    check(p4.url().includes(`/invite/${tokenConflict}`), 'stays on invite');
    await ctx4.close();
    // network failure -> retry
    await reset();
    const tokenNet = await createInvitation({ canCreate: true });
    const ctx5 = await browser.newContext();
    const p5 = await ctx5.newPage();
    let accepted = false; let failOnce = true;
    p5.on('request', (req) => { if (req.method() === 'POST' && req.url().endsWith(`/invitations/${tokenNet}/accept`)) accepted = true; });
    await p5.route('**/api/auth/me', async (route) => { if (accepted && failOnce) { failOnce = false; await route.abort(); return; } await route.continue(); });
    await p5.goto(`${BASE}/invite/${tokenNet}`);
    await waitVisible(p5.getByRole('heading', { name: 'Приглашение в Vanilla Dream Radio' }), 'net invite');
    await p5.getByLabel('Логин').fill('nethost');
    await p5.getByLabel('Пароль', { exact: true }).fill('Secret-pass-123');
    await p5.getByLabel('Подтверждение пароля').fill('Secret-pass-123');
    await p5.getByRole('button', { name: 'Создать аккаунт' }).click();
    await waitVisible(p5.getByRole('heading', { name: 'Не удалось открыть панель' }), 'network session heading');
    await waitVisible(p5.getByText(/не удалось подтвердить сессию из-за сбоя связи/), 'network session message');
    check((await p5.getByRole('button', { name: 'Повторить проверку' }).count()) === 1, 'network retry button');
    check((await p5.getByRole('link', { name: 'Войти' }).count()) === 0, 'no login link on network failure');
    check(p5.url().includes(`/invite/${tokenNet}`), 'network stays on invite');
    check((await p5.locator('.first-broadcast').count()) === 0 && (await createDialogOf(p5).count()) === 0, 'network no onboarding');
    await p5.getByRole('button', { name: 'Повторить проверку' }).click();
    await p5.waitForURL(/\/admin\/all-stations$/, { timeout: 15000 });
    await waitVisible(createDialogOf(p5), 'dialog after retry');
    await waitText(p5.locator('.first-broadcast'), 'Создайте своё радио', 'block after retry');
    await ctx5.close();
    // unauthenticated session failure -> real login, no retry loop
    await reset();
    const tokenUnauth = await createInvitation({ canCreate: true });
    const ctx6 = await browser.newContext();
    const p6 = await ctx6.newPage();
    let accepted6 = false; let meRequests = 0;
    p6.on('request', (req) => {
      if (req.method() === 'POST' && req.url().endsWith(`/invitations/${tokenUnauth}/accept`)) accepted6 = true;
      if (req.method() === 'GET' && req.url().includes('/api/auth/me')) meRequests += 1;
    });
    await p6.route('**/api/auth/me', async (route) => {
      if (accepted6) { await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ authenticated: false, csrf_token: null, user: null, stations: [] }) }); return; }
      await route.continue();
    });
    await p6.goto(`${BASE}/invite/${tokenUnauth}`);
    await waitVisible(p6.getByRole('heading', { name: 'Приглашение в Vanilla Dream Radio' }), 'unauth invite');
    await p6.getByLabel('Логин').fill('unauthhost');
    await p6.getByLabel('Пароль', { exact: true }).fill('Secret-pass-123');
    await p6.getByLabel('Подтверждение пароля').fill('Secret-pass-123');
    await p6.getByRole('button', { name: 'Создать аккаунт' }).click();
    await waitVisible(p6.getByRole('heading', { name: 'Не удалось открыть панель' }), 'unauth heading');
    await waitVisible(p6.getByText(/сессия не установлена или истекла/), 'unauth message');
    check((await p6.getByRole('button', { name: 'Повторить проверку' }).count()) === 0, 'no retry on unauthenticated');
    const loginLink = p6.getByRole('link', { name: 'Войти' });
    check((await loginLink.getAttribute('href')) === '/admin/login', 'login link href');
    const beforeReq = meRequests;
    await p6.waitForTimeout(450);
    check(meRequests === beforeReq, 'no retry loop /api/auth/me');
    await loginLink.click();
    await p6.waitForURL(/\/admin\/login$/, { timeout: 10000 });
    await waitVisible(p6.getByRole('heading', { name: 'Панель управления' }), 'login heading');
    await ctx6.close();
    entry.checks.push({ usedToken: true, revokedToken: true, usernameConflict: true, networkRetry: true, unauthenticatedLoginNoLoop: true });
    check(errs.errors.length === 0, `errors token: ${errs.errors.join(' | ')}`);
  } finally { await ctx.close(); }
});

results.finished_at = new Date().toISOString();
results.status = results.errors.length === 0 ? 'pass' : 'fail';
fs.writeFileSync(path.join(OUT, 'flow-results.json'), JSON.stringify(results, null, 2));
await api.dispose();
await browser.close();
console.log(`FLOW RESULT: ${results.status} (${Object.keys(results.scenarios).length} scenarios)`);
process.exit(results.status === 'pass' ? 0 : 1);
