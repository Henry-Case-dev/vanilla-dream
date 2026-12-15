import { chromium } from '/scratch/vdr-o15-visual/frontend/node_modules/playwright/index.mjs';
import fs from 'node:fs';
import path from 'node:path';

const BASE = 'http://127.0.0.1:4198';
const OUT = '/tmp/opencode/o15-visual';
const SHOTS = path.join(OUT, 'shots');
fs.mkdirSync(SHOTS, { recursive: true });

const browser = await chromium.launch({ executablePath: '/usr/bin/chromium', args: ['--no-sandbox'] });

async function freshPage(viewport, opts = {}) {
  const context = await browser.newContext({
    viewport,
    deviceScaleFactor: opts.dpr ?? 1,
    permissions: ['clipboard-read', 'clipboard-write'],
    reducedMotion: opts.reducedMotion ?? 'no-preference',
  });
  await context.addCookies([{ name: 'mock_session', value: '1', url: BASE }]);
  const page = await context.newPage();
  const errors = [];
  page.on('pageerror', (e) => errors.push(e.message));
  page.on('console', (m) => { if (m.type() === 'error' && !m.text().includes('Failed to load resource')) errors.push(m.text()); });
  return { context, page, errors };
}

const rect = (sel) => `(sel) => { const e = document.querySelector(sel); if (!e) return null; const r = e.getBoundingClientRect(); const cs = getComputedStyle(e); return { selector: sel, x: r.x, y: r.y, width: r.width, height: r.height, top: r.top, left: r.left, right: r.right, bottom: r.bottom, cssWidth: cs.width, cssHeight: cs.height, aspectRatio: cs.aspectRatio, objectFit: cs.objectFit }; }`;
async function metricsOf(page, selectors) {
  const out = {};
  for (const [key, sel] of Object.entries(selectors)) {
    out[key] = await page.evaluate(new Function('sel', `return (${rect()})(sel)`), sel);
  }
  const overflow = await page.evaluate(() => ({
    documentOverflow: { scrollWidth: document.documentElement.scrollWidth, clientWidth: document.documentElement.clientWidth },
    innerWidth: window.innerWidth,
  }));
  const overflowEls = await page.evaluate(() => {
    const bad = [];
    const vw = document.documentElement.clientWidth;
    for (const el of document.querySelectorAll('body *')) {
      const r = el.getBoundingClientRect();
      if (r.width > 0 && (r.right > vw + 1 || r.left < -1)) {
        const cs = getComputedStyle(el);
        if (cs.position === 'fixed') continue;
        bad.push({ tag: el.tagName, cls: el.className && String(el.className).slice(0, 80), left: Math.round(r.left), right: Math.round(r.right) });
        if (bad.length > 10) break;
      }
    }
    return bad;
  });
  return { ...overflow, overflowEls, ...out };
}

const overviewSels = {
  sidebar: '.sidebar', mainInner: '.main__inner', pageHeader: '.page-header', pageHeaderTitle: '.page-header__title',
  broadcastAction: '[data-testid="broadcast-main-action"]', sourceControl: '.source-control',
  npHero: '.np-hero', npHeroCover: '.np-hero__cover', coverElement: '.np-hero__cover .cover', coverImage: '.np-hero__cover img',
  coverPlaceholder: '.np-hero__cover .cover__placeholder', heroInfo: '.np-hero__info', heroTitle: '.np-hero__title',
  heroAside: '.np-hero__aside', metrics: '.metrics', metricFirst: '.metric', overviewGrid: '.overview-grid',
  queuePanel: '.queue-panel', linksPanel: '.links-panel', playerBar: '.player-bar',
  queueRow: '.queue-row--current, .queue-row', queueAction: '.queue-row__actions .icon-btn', queueTime: '.queue-row__time',
  linkRow: '.link-row', linkCopy: '.link-row .copy-btn',
};
const settingsSels = {
  pageHeader: '.page-header', settingsGrid: '.settings-grid', aboutPanel: '.settings-panel--about',
  broadcastPanel: '.settings-panel--broadcast', schedulePanel: '.settings-panel--schedule',
  aboutTitle: '.settings-panel--about .panel-title', broadcastTitle: '.settings-panel--broadcast .panel-title',
  slugInput: 'input#\\:r0\\:', slugPreview: '.slug-preview', savePrimary: '.settings-panel--about .settings-actions .btn--primary',
  cancelButton: '.settings-panel--about .settings-actions .btn--ghost', saveState: '.settings-panel--about .save-state',
  tabs: '.settings-tabs', playerBar: '.player-bar',
};

const results = { base: BASE, tree: 'feat/onboarding15-visual', captured_at: new Date().toISOString(), viewports: {}, settings: {}, library: {}, notes: {} };

async function reset() {
  await fetch(`${BASE}/api/mock/reset`);
}

// Overview viewports
for (const vp of [
  { name: 'overview_1920x1080', width: 1920, height: 1080 },
  { name: 'overview_1366x768', width: 1366, height: 768 },
  { name: 'overview_390x844', width: 390, height: 844 },
  { name: 'overview_320x568', width: 320, height: 568 },
  { name: 'overview_844x390-landscape', width: 844, height: 390 },
]) {
  await reset();
  const { context, page, errors } = await freshPage({ width: vp.width, height: vp.height });
  await page.goto(`${BASE}/admin/stations/vanilla-dream`);
  await page.waitForSelector('.np-hero__title');
  await page.waitForTimeout(150);
  results.viewports[vp.name] = await metricsOf(page, overviewSels);
  results.viewports[vp.name].errors = errors;
  await page.screenshot({ path: path.join(SHOTS, `after-${vp.name}.png`), fullPage: false });
  if (vp.width === 1920 || vp.width === 1366) {
    await page.screenshot({ path: path.join(SHOTS, `after-${vp.name}-full.png`), fullPage: true });
  }
  await context.close();
}

// 200% zoom equivalent
{
  await reset();
  const { context, page, errors } = await freshPage({ width: 683, height: 384 }, { dpr: 2 });
  await page.goto(`${BASE}/admin/stations/vanilla-dream`);
  await page.waitForSelector('.np-hero__title');
  await page.waitForTimeout(150);
  results.viewports.overview_zoom200_683x384_dpr2 = await metricsOf(page, overviewSels);
  results.viewports.overview_zoom200_683x384_dpr2.errors = errors;
  await page.screenshot({ path: path.join(SHOTS, 'after-overview-1366-zoom200.png') });
  await context.close();
}

// Admin overview
{
  await reset();
  const { context, page, errors } = await freshPage({ width: 1366, height: 768 });
  await page.request.get(`${BASE}/api/mock/set-user?role=admin&username=ops&stations=vanilla-dream&can_create=0`);
  await page.goto(`${BASE}/admin/stations/vanilla-dream`);
  await page.waitForSelector('.np-hero__title');
  await page.waitForTimeout(150);
  results.viewports.overview_admin_1366x768 = await metricsOf(page, { ...overviewSels, pbAir: '.pb-air', ownerEngine: '.pb-engine' });
  results.viewports.overview_admin_1366x768.errors = errors;
  await page.screenshot({ path: path.join(SHOTS, 'after-overview-admin-1366x768.png') });
  await context.close();
}

// Cover fallback (no art / 404) geometry
{
  await reset();
  const { context, page, errors } = await freshPage({ width: 1920, height: 1080 });
  await page.route('**/mock-cover.svg*', (route) => route.abort());
  await page.goto(`${BASE}/admin/stations/vanilla-dream`);
  await page.waitForSelector('.np-hero__title');
  await page.waitForTimeout(400);
  results.notes.coverFallback404 = await metricsOf(page, { npHeroCover: '.np-hero__cover', coverElement: '.np-hero__cover .cover', placeholder: '.np-hero__cover .cover__placeholder', logo: '.np-hero__cover .station-logo' });
  results.notes.coverFallback404.errors = errors;
  await page.screenshot({ path: path.join(SHOTS, 'after-overview-cover-fallback-1920.png') });
  await context.close();
}

// Settings owner desktop/mobile + admin
for (const vp of [
  { name: 'settings_1920x1080', width: 1920, height: 1080, role: 'owner' },
  { name: 'settings_1366x768', width: 1366, height: 768, role: 'owner' },
  { name: 'settings_390x844', width: 390, height: 844, role: 'owner' },
  { name: 'settings_320x568', width: 320, height: 568, role: 'owner' },
  { name: 'settings_admin_1366x768', width: 1366, height: 768, role: 'admin' },
  { name: 'settings_admin_390x844', width: 390, height: 844, role: 'admin' },
]) {
  await reset();
  const { context, page, errors } = await freshPage({ width: vp.width, height: vp.height });
  if (vp.role === 'admin') await page.request.get(`${BASE}/api/mock/set-user?role=admin&username=ops&stations=vanilla-dream&can_create=0`);
  await page.goto(`${BASE}/admin/stations/vanilla-dream/settings`);
  await page.waitForSelector('.settings-panel--about');
  await page.waitForTimeout(150);
  const sels = { ...settingsSels };
  delete sels.slugInput;
  const m = await metricsOf(page, sels);
  m.slugInput = await page.evaluate(() => { const e = document.querySelector('.slug-field input'); if (!e) return null; const r = e.getBoundingClientRect(); return { x:r.x,y:r.y,width:r.width,height:r.height }; });
  m.slugPreviewText = await page.locator('.slug-preview').innerText().catch(() => null);
  m.savePrimaryDisabled = await page.locator('.settings-panel--about .settings-actions .btn--primary').isDisabled().catch(() => null);
  m.saveStateCount = await page.locator('.settings-panel--about .save-state').count();
  m.cancelCount = await page.locator('.settings-panel--about .settings-actions .btn--ghost').count();
  m.draftHint = await page.getByText('Меняется в черновике до сохранения').count();
  m.actualBitrateChip = await page.getByText(/Фактический битрейт:/).count();
  m.tabsCount = await page.getByRole('tablist', { name: 'Настройки' }).count();
  m.tabsOverflow = await page.locator('.settings-tabs').evaluate((el) => el ? { scrollWidth: el.scrollWidth, clientWidth: el.clientWidth } : null).catch(() => null);
  m.errors = errors;
  results.settings[vp.name] = m;
  await page.screenshot({ path: path.join(SHOTS, `after-${vp.name}.png`) });
  if (vp.width === 1920 || vp.width === 1366) {
    await page.screenshot({ path: path.join(SHOTS, `after-${vp.name}-full.png`), fullPage: true });
  }
  if (vp.name === 'settings_1366x768') {
    // dirty state checks
    await page.getByLabel('Название станции').fill('Сиреневый черновик');
    await page.waitForTimeout(100);
    results.settings.dirty_1366x768 = {
      saveState: await page.locator('.settings-panel--about .save-state').innerText().catch(() => null),
      saveDisabled: await page.locator('.settings-panel--about .settings-actions .btn--primary').isDisabled(),
      cancelCount: await page.locator('.settings-panel--about .settings-actions .btn--ghost').count(),
      visibility: await page.locator('.settings-inline').innerText(),
      slugHintCount: await page.locator('.field__hint').count(),
    };
    await page.screenshot({ path: path.join(SHOTS, 'after-settings-dirty-1366.png') });
  }
  await context.close();
}

// Library states
{
  await reset();
  const { context, page, errors } = await freshPage({ width: 1366, height: 768 });
  await page.goto(`${BASE}/admin/stations/vanilla-dream/library`);
  await page.waitForSelector('.track-table tbody tr');
  results.library.tracks = {
    header: await page.locator('.page-header__title').innerText(),
    rows: await page.locator('.track-table tbody tr').count(),
    toolbar: await page.locator('.toolbar').boundingBox(),
    overflow: await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth),
    errors,
  };
  await page.screenshot({ path: path.join(SHOTS, 'after-library-tracks-1366x768.png') });
  // bulk bar layout no jump
  const beforeBox = await page.locator('.table-panel').boundingBox();
  await page.locator('.track-table tbody tr').first().locator('input[type="checkbox"]').check();
  await page.waitForTimeout(100);
  const afterBox = await page.locator('.table-panel').boundingBox();
  const bulkBox = await page.locator('.bulk-bar').boundingBox();
  results.library.bulk = { beforeBox, afterBox, shift: (afterBox?.y ?? 0) - (beforeBox?.y ?? 0), bulkBox };
  await page.screenshot({ path: path.join(SHOTS, 'after-library-bulk-1366.png') });
  await context.close();
}
{
  await reset();
  const { context, page, errors } = await freshPage({ width: 1366, height: 768 });
  await page.route('**/api/admin/stations/vanilla-dream/tracks?*', (route) =>
    route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ items: [], total: 0, library: { count: 0, bytes: 0 } }) }),
  );
  await page.goto(`${BASE}/admin/stations/vanilla-dream/library`);
  await page.waitForSelector('.library-empty');
  results.library.empty = {
    title: await page.locator('.library-empty .state__title').innerText(),
    desc: await page.locator('.library-empty .state__desc').innerText(),
    toolbar: await page.locator('.toolbar').count(),
    table: await page.locator('.track-table').count(),
    overflow: await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth),
    errors,
  };
  await page.screenshot({ path: path.join(SHOTS, 'after-library-empty-1366x768.png') });
  await context.close();
}
{
  await reset();
  const { context, page, errors } = await freshPage({ width: 1366, height: 768 });
  await page.goto(`${BASE}/admin/stations/vanilla-dream/library?upload=1`);
  await page.waitForSelector('.modal');
  results.library.upload = {
    modal: await page.locator('.modal__panel').boundingBox(),
    url: page.url(),
    errors,
  };
  await page.screenshot({ path: path.join(SHOTS, 'after-library-upload-dialog-1366x768.png') });
  await context.close();
}

// Schedule and playlists screenshots
{
  await reset();
  const { context, page, errors } = await freshPage({ width: 1366, height: 768 });
  await page.goto(`${BASE}/admin/stations/vanilla-dream/schedule`);
  await page.waitForSelector('.schedule-toolbar');
  results.notes.scheduleInitial = {
    title: await page.locator('.schedule-toolbar__status').innerText(),
    empty: await page.locator('.state__title').allInnerTexts(),
    overflow: await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth),
    errors,
  };
  await page.screenshot({ path: path.join(SHOTS, 'after-schedule-1366x768.png') });
  await context.close();
}
{
  await reset();
  const { context, page, errors } = await freshPage({ width: 1366, height: 768 });
  await page.goto(`${BASE}/admin/stations/vanilla-dream/playlists`);
  await page.waitForSelector('.playlist-card');
  results.notes.playlists = {
    cards: await page.locator('.playlist-card').count(),
    systemLabels: await page.locator('.playlist-system-label').allInnerTexts(),
    overflow: await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth),
    errors,
  };
  await page.screenshot({ path: path.join(SHOTS, 'after-playlists-1366x768.png') });
  await context.close();
}

// Playerbar admin/owner compact
for (const role of ['owner', 'admin']) {
  await reset();
  const { context, page, errors } = await freshPage({ width: 1366, height: 768 });
  if (role === 'admin') await page.request.get(`${BASE}/api/mock/set-user?role=admin&username=ops&stations=vanilla-dream&can_create=0`);
  await page.goto(`${BASE}/admin/stations/vanilla-dream`);
  await page.waitForSelector('.player-bar');
  const el = page.locator('.player-bar');
  await el.screenshot({ path: path.join(SHOTS, `after-playerbar-${role}-1366.png`) });
  results.notes[`playerbar_${role}`] = {
    box: await el.boundingBox(),
    airText: await page.locator('.pb-air').innerText(),
    ownerEngineCount: await page.locator('.pb-engine').count(),
    errors,
  };
  await context.close();
}


// Schedule disabled state screenshot
{
  await reset();
  const { context, page, errors } = await freshPage({ width: 1366, height: 768 });
  await page.request.put(`${BASE}/api/admin/stations/vanilla-dream/schedule-enabled`, { data: { schedule_enabled: false }, headers: { cookie: 'mock_session=1' } });
  await page.goto(`${BASE}/admin/stations/vanilla-dream/schedule`);
  await page.waitForSelector('.schedule-off-state');
  results.notes.scheduleDisabled = {
    text: await page.locator('.schedule-off-state').innerText(),
    warning: await page.locator('.schedule-off-state .banner--warning').count(),
    overflow: await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth),
    errors,
  };
  await page.screenshot({ path: path.join(SHOTS, 'after-schedule-disabled-1366x768.png') });
  await context.close();
}
// Library empty mobile screenshot
{
  await reset();
  const { context, page, errors } = await freshPage({ width: 390, height: 844 });
  await page.route('**/api/admin/stations/vanilla-dream/tracks?*', (route) =>
    route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ items: [], total: 0, library: { count: 0, bytes: 0 } }) }),
  );
  await page.goto(`${BASE}/admin/stations/vanilla-dream/library`);
  await page.waitForSelector('.library-empty');
  await page.screenshot({ path: path.join(SHOTS, 'after-library-empty-390x844.png'), fullPage: false });
  results.library.empty390 = {
    overflow: await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth),
    title: await page.locator('.library-empty .state__title').innerText(),
    errors,
  };
  await context.close();
}

// reduced motion + keyboard checks
{
  await reset();
  const { context, page, errors } = await freshPage({ width: 1366, height: 768 }, { reducedMotion: 'reduce' });
  await page.goto(`${BASE}/admin/stations/vanilla-dream`);
  await page.waitForSelector('.queue-row');
  const transition = await page.locator('.queue-row__actions .icon-btn').first().evaluate((e) => getComputedStyle(e).transitionDuration);
  const actionsOpacity = await page.locator('.queue-row__actions').first().evaluate((e) => getComputedStyle(e).opacity);
  // focus queue action via keyboard using tab loop until found
  let focused = false;
  for (let i = 0; i < 80; i++) {
    await page.keyboard.press('Tab');
    const label = await page.evaluate(() => document.activeElement?.getAttribute('aria-label') || '');
    if (/Переместить|Поставить следующим|Убрать из очереди/.test(label)) { focused = true; break; }
  }
  results.notes.keyboardQueue = { focused, actionsOpacity, transition, errors };
  await context.close();
}

fs.writeFileSync(path.join(OUT, 'after-metrics.json'), JSON.stringify(results, null, 2));
await browser.close();
console.log('done');
