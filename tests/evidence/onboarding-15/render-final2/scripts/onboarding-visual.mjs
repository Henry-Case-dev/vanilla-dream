import { chromium, request as pwRequest } from '/scratch/vdr-o15-render/frontend/node_modules/playwright/index.mjs';
import fs from 'node:fs';
import path from 'node:path';

const BASE = 'http://127.0.0.1:4201';
const OUT = '/scratch/vdr-o15-render/tests/evidence/onboarding15-render-final2';
const SHOTS = path.join(OUT, 'shots');
fs.mkdirSync(SHOTS, { recursive: true });
const MP3 = '/tmp/opencode/o15-render-final2/verify-tone.mp3';
const COOKIE = { cookie: 'mock_session=1' };

const results = {
  base: BASE,
  candidate: '293c22848efa55a2edd9e28e9d6ec6a35bdf5d58',
  started_at: new Date().toISOString(),
  viewports: {},
  errors: [],
};

const api = await pwRequest.newContext({ baseURL: BASE });
async function reset() { await api.get('/api/mock/reset'); }
async function setOwner() { await api.get('/api/mock/set-user?username=owner&role=owner'); }
async function createInvitation() {
  await setOwner();
  const r = await api.post('/api/platform/invitations', { headers: COOKIE, data: { station_ids: [], can_create: true, ttl_hours: 72 } });
  if (!r.ok()) throw new Error(`invite ${r.status()}`);
  return (await r.json()).token;
}
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
async function waitFn(fn, timeout = 12000, label = 'cond') {
  const start = Date.now(); let last;
  while (Date.now() - start < timeout) {
    try { last = await fn(); if (last) return last; } catch (e) { last = e; }
    await sleep(100);
  }
  throw new Error(`timeout ${label}: ${last}`);
}
function check(cond, msg) { if (!cond) throw new Error(`CHECK FAILED: ${msg}`); }
async function waitVisible(locator, label, timeout = 12000) {
  await locator.first().waitFor({ state: 'visible', timeout }).catch(() => { throw new Error(`not visible: ${label}`); });
}
async function waitHidden(locator, label, timeout = 12000) {
  await locator.first().waitFor({ state: 'hidden', timeout }).catch(() => { throw new Error(`still visible: ${label}`); });
}
async function shot(page, name) { await page.screenshot({ path: path.join(SHOTS, name) }); }
async function overflow(page) {
  return page.evaluate(() => {
    const vw = document.documentElement.clientWidth;
    const bad = [];
    const clipped = (el) => {
      let p = el.parentElement;
      while (p && p !== document.body) {
        const cs = getComputedStyle(p);
        if (/(hidden|clip|auto|scroll)/.test(cs.overflowX)) return true;
        p = p.parentElement;
      }
      return false;
    };
    for (const el of document.querySelectorAll('body *')) {
      const r = el.getBoundingClientRect();
      if (r.width === 0 || getComputedStyle(el).position === 'fixed') continue;
      if (clipped(el)) continue;
      if (r.right > vw + 1 || r.left < -1) { bad.push({ tag: el.tagName, cls: String(el.className).slice(0, 50), left: Math.round(r.left), right: Math.round(r.right) }); if (bad.length > 8) break; }
    }
    return { docOverflow: document.documentElement.scrollWidth - document.documentElement.clientWidth, innerWidth: window.innerWidth, clientWidth: vw, scrollWidth: document.documentElement.scrollWidth, bad };
  });
}
async function clearToasts(page) {
  const closers = await page.locator('.toast__close').all();
  for (const c of closers) {
    await c.click({ timeout: 1000 }).catch(() => {});
  }
}
async function panelBox(page, sel) {
  return page.evaluate((s) => {
    const e = document.querySelector(s);
    if (!e) return null;
    const r = e.getBoundingClientRect();
    return { x: r.x, y: r.y, width: r.width, height: r.height, right: r.right, bottom: r.bottom };
  }, sel);
}

const browser = await chromium.launch({ executablePath: '/usr/bin/chromium', args: ['--no-sandbox'] });
const viewports = [
  { name: '1920x1080', width: 1920, height: 1080, dpr: 1 },
  { name: '1366x768', width: 1366, height: 768, dpr: 1 },
  { name: '390x844', width: 390, height: 844, dpr: 1 },
  { name: '320x568', width: 320, height: 568, dpr: 1 },
  { name: '844x390-landscape', width: 844, height: 390, dpr: 1 },
  { name: 'zoom200-683x384-dpr2', width: 683, height: 384, dpr: 2 },
];

for (let idx = 0; idx < viewports.length; idx += 1) {
  const vp = viewports[idx];
  const entry = { viewport: { width: vp.width, height: vp.height, dpr: vp.dpr }, states: {}, errors: [], screenshots: [] };
  results.viewports[vp.name] = entry;
  await reset();
  const token = await createInvitation();
  const context = await browser.newContext({ viewport: { width: vp.width, height: vp.height }, deviceScaleFactor: vp.dpr, permissions: ['clipboard-read', 'clipboard-write'] });
  const page = await context.newPage();
  const errors = [];
  page.on('pageerror', (e) => errors.push(`pageerror: ${e.message}`));
  page.on('console', (m) => { if (m.type() === 'error' && !m.text().includes('Failed to load resource')) errors.push(`console: ${m.text()}`); });
  const state = async (key, file) => {
    const ov = await overflow(page);
    if (file) { await shot(page, file); entry.screenshots.push(file); }
    entry.states[key] = { overflow: ov, screenshot: file ?? null };
    if (ov.docOverflow > 1 || ov.bad.length > 0) {
      throw new Error(`${vp.name}/${key} overflow doc=${ov.docOverflow} bad=${JSON.stringify(ov.bad.slice(0, 3))}`);
    }
  };
  try {
    await page.goto(`${BASE}/invite/${token}`);
    await waitVisible(page.getByRole('heading', { name: 'Приглашение в Vanilla Dream Radio' }), 'invite heading');
    await sleep(120);
    await state('invite-page', `onb-${vp.name}-01-invite-page.png`);
    await page.getByLabel('Логин').fill(`onb${idx}`);
    await page.getByLabel('Пароль', { exact: true }).fill('Secret-pass-123');
    await page.getByLabel('Подтверждение пароля').fill('Secret-pass-123');
    await page.getByRole('button', { name: 'Создать аккаунт' }).click();
    await page.waitForURL(/\/admin\/all-stations$/, { timeout: 15000 });
    let dialog = page.getByRole('dialog', { name: 'Создать радио' });
    await waitVisible(dialog, 'step1 create dialog');
    await waitFn(async () => (await page.locator('.first-broadcast').innerText().catch(() => '')).includes('Создайте своё радио'), 8000, 'step1 block');
    entry.states['step1-dialog-box'] = await panelBox(page, '[role="dialog"]');
    await state('step1-create-dialog', `onb-${vp.name}-02-step1-create-dialog.png`);
    // close X -> honest empty; reload no auto reopen
    await dialog.getByRole('button', { name: 'Закрыть' }).click();
    await waitHidden(dialog, 'step1 dialog closed');
    await waitVisible(page.getByText('Нет доступных станций'), 'empty title');
    await waitVisible(page.getByRole('button', { name: 'Первый запуск' }), 'resume link');
    await page.reload();
    await waitVisible(page.getByRole('heading', { name: 'Все станции' }), 'all stations reload');
    await sleep(400);
    check((await page.locator('[role="dialog"]').count()) === 0 && (await page.locator('.first-broadcast').count()) === 0, 'skip state no auto dialog/block');
    await state('step1-skipped-reload', `onb-${vp.name}-03-step1-skipped.png`);
    // resume -> create -> library auto upload dialog
    await page.getByRole('button', { name: 'Первый запуск' }).click();
    dialog = page.getByRole('dialog', { name: 'Создать радио' });
    await waitVisible(dialog, 'resume dialog');
    await waitFn(async () => (await page.locator('.first-broadcast').count()) === 1, 5000, 'resumed block');
    await dialog.getByLabel('Название', { exact: true }).fill('Сиреневый маяк');
    const slugInput = dialog.getByLabel('Адрес станции');
    await waitFn(async () => (await slugInput.inputValue()) === 'sirenevyy-mayak', 5000, 'auto slug');
    await slugInput.fill('onb-radio');
    await sleep(450);
    await dialog.getByRole('button', { name: 'Создать радио' }).click();
    await page.waitForURL(/\/admin\/stations\/onb-radio\/library$/, { timeout: 15000 });
    let upload = page.getByRole('dialog', { name: 'Загрузка музыки' });
    await waitVisible(upload, 'step2 upload dialog');
    await waitFn(async () => new URL(page.url()).search === '', 5000, 'query stripped');
    await waitFn(async () => (await page.locator('.first-broadcast').innerText().catch(() => '')).includes('Шаг 2 из 3'), 6000, 'step2 block');
    entry.states['upload-dialog-box'] = await panelBox(page, '[role="dialog"]');
    await state('step2-upload-dialog', `onb-${vp.name}-04-step2-upload-dialog.png`);
    // close -> empty library step2
    await upload.getByRole('button', { name: 'Закрыть' }).click();
    await waitHidden(upload, 'upload hidden');
    await waitFn(async () => (await page.locator('.library-empty .state__title').innerText().catch(() => '')) === 'Добавьте музыку', 6000, 'empty library');
    await state('step2-empty-library', `onb-${vp.name}-05-step2-empty-library.png`);
    // reopen upload, real MP3, added state
    await page.getByRole('button', { name: 'Загрузить музыку' }).click();
    upload = page.getByRole('dialog', { name: 'Загрузка музыки' });
    await waitVisible(upload, 'upload reopened');
    await upload.getByLabel('Выбрать аудиофайлы для загрузки').setInputFiles(MP3);
    await waitFn(async () => (await upload.innerText().catch(() => '')).includes('Добавлено: 1'), 20000, 'upload added');
    await state('upload-added', `onb-${vp.name}-06-upload-added.png`);
    await upload.getByRole('button', { name: 'Закрыть' }).click();
    await waitHidden(upload, 'upload hidden 2');
    await waitFn(async () => (await page.locator('.first-broadcast').innerText().catch(() => '')).includes('Музыка добавлена'), 6000, 'step3 CTA');
    await clearToasts(page);
    await state('step3-cta-library', `onb-${vp.name}-07-step3-cta-library.png`);
    // CTA -> overview step3
    await page.locator('.first-broadcast').getByRole('link', { name: 'Перейти к запуску эфира' }).click();
    await page.waitForURL(/\/admin\/stations\/onb-radio$/, { timeout: 15000 });
    await waitFn(async () => (await page.locator('.first-broadcast').innerText().catch(() => '')).includes('Запустите эфир'), 8000, 'step3 overview');
    const main = page.getByTestId('broadcast-main-action');
    await waitFn(async () => (await main.innerText()) === 'Запустить эфир', 8000, 'start button');
    await clearToasts(page);
    await state('step3-overview-ready', `onb-${vp.name}-08-step3-overview-ready.png`);
    // start error -> retry loading -> final
    let attempts = 0;
    await page.route('**/api/admin/stations/onb-radio/station/start', async (route) => {
      attempts += 1;
      if (attempts === 1) { await route.abort('failed'); return; }
      await sleep(1000);
      await route.continue();
    });
    await main.click();
    await waitFn(async () => (await page.locator('.first-broadcast').innerText().catch(() => '')).includes('Не удалось запустить эфир'), 8000, 'start error');
    await waitFn(async () => (await main.innerText()) === 'Запустить эфир', 6000, 'start error label');
    await state('start-error', `onb-${vp.name}-09-start-error.png`);
    await main.click();
    await waitFn(async () => (await page.locator('.first-broadcast').innerText().catch(() => '')).includes('Эфир запускается…'), 5000, 'starting pending');
    await state('start-loading', `onb-${vp.name}-10-starting.png`);
    await waitFn(async () => (await page.locator('.first-broadcast').innerText().catch(() => '')).includes('Ваше радио в эфире'), 15000, 'final on air');
    await waitFn(async () => (await main.innerText()) === 'Остановить эфир', 6000, 'stop button');
    await clearToasts(page);
    await state('final-on-air', `onb-${vp.name}-11-final-on-air.png`);
    await page.unroute('**/api/admin/stations/onb-radio/station/start');
    // done/reload
    await page.locator('.first-broadcast').getByRole('button', { name: 'Готово' }).click();
    await waitHidden(page.locator('.first-broadcast'), 'done hidden');
    await page.reload();
    await waitFn(async () => (await page.locator('.np-hero__title').innerText().catch(() => '')).includes('verify-tone'), 8000, 'on air reload');
    await sleep(400);
    check((await page.locator('.first-broadcast').count()) === 0, 'done reload no block');
    await clearToasts(page);
    await state('done-reload', `onb-${vp.name}-12-done-reload.png`);
    check(errors.length === 0, `${vp.name} errors: ${errors.join(' | ')}`);
    entry.errors = errors;
    entry.status = 'pass';
    console.log(`[PASS] onboarding visual ${vp.name} (${entry.screenshots.length} shots)`);
  } catch (e) {
    entry.status = 'fail';
    entry.error = String(e?.message ?? e);
    entry.errors = errors;
    results.errors.push({ viewport: vp.name, error: entry.error });
    await shot(page, `onb-${vp.name}-FAIL.png`).catch(() => {});
    console.error(`[FAIL] onboarding visual ${vp.name}: ${entry.error}`);
  } finally {
    await context.close();
  }
}

results.finished_at = new Date().toISOString();
results.status = results.errors.length === 0 ? 'pass' : 'fail';
fs.writeFileSync(path.join(OUT, 'onboarding-visual-results.json'), JSON.stringify(results, null, 2));
await api.dispose();
await browser.close();
console.log(`ONBOARDING VISUAL RESULT: ${results.status}`);
