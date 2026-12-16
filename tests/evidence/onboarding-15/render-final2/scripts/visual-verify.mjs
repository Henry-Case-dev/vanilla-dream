import { chromium, request as pwRequest } from '/scratch/vdr-o15-render/frontend/node_modules/playwright/index.mjs';
import fs from 'node:fs';
import path from 'node:path';

const BASE = 'http://127.0.0.1:4201';
const OUT = '/scratch/vdr-o15-render/tests/evidence/onboarding15-render-final2';
const SHOTS = path.join(OUT, 'shots');
const BEFORE_SHOTS = path.join(OUT, 'before');
fs.mkdirSync(SHOTS, { recursive: true });
fs.mkdirSync(BEFORE_SHOTS, { recursive: true });
const COOKIE = { cookie: 'mock_session=1' };
const MP3_BUF = fs.readFileSync('/tmp/opencode/o15-render-final2/verify-tone.mp3');
const baseline = JSON.parse(fs.readFileSync('/workspace/vanilla-dream/tests/evidence/onboarding-15/baseline-metrics.json', 'utf8'));

const results = {
  base: BASE,
  candidate: '293c22848efa55a2edd9e28e9d6ec6a35bdf5d58',
  started_at: new Date().toISOString(),
  baseline_ref: {
    tree: baseline.tree,
    captured_at: baseline.captured_at,
    path: '/workspace/vanilla-dream/tests/evidence/onboarding-15/baseline-metrics.json',
  },
  overview: {},
  contrast: {},
  settings: {},
  library: {},
  schedule: {},
  playerbar: {},
  long_name: {},
  mobile_touch_motion: {},
  public: {},
  usability14_smoke: {},
  before_after_comparison: {},
  errors: [],
};

const api = await pwRequest.newContext({ baseURL: BASE });
async function getJson(p) {
  const r = await api.get(p, { headers: COOKIE });
  if (!r.ok()) throw new Error(`GET ${p} ${r.status()}`);
  return r.json();
}
async function reset() { await api.get('/api/mock/reset'); }
async function setUser(q) { await api.get(`/api/mock/set-user?${q}`); }
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
async function waitFn(fn, timeout = 12000, label = 'condition') {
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
async function shot(page, name, opts = {}) { await page.screenshot({ path: path.join(SHOTS, name), ...opts }); }
async function rect(page, sel) {
  return page.evaluate((s) => {
    const e = document.querySelector(s);
    if (!e) return null;
    const r = e.getBoundingClientRect();
    return { x: r.x, y: r.y, width: r.width, height: r.height, top: r.top, left: r.left, right: r.right, bottom: r.bottom };
  }, sel);
}
async function rects(page, sel) {
  return page.evaluate((s) => Array.from(document.querySelectorAll(s)).map((e) => {
    const r = e.getBoundingClientRect();
    return { x: r.x, y: r.y, width: r.width, height: r.height, top: r.top, bottom: r.bottom };
  }), sel);
}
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
      if (r.width === 0) continue;
      if (getComputedStyle(el).position === 'fixed') continue;
      if (clipped(el)) continue;
      if (r.right > vw + 1 || r.left < -1) {
        bad.push({ tag: el.tagName, cls: String(el.className).slice(0, 60), left: Math.round(r.left), right: Math.round(r.right) });
        if (bad.length > 12) break;
      }
    }
    return {
      scrollWidth: document.documentElement.scrollWidth,
      clientWidth: document.documentElement.clientWidth,
      innerWidth: window.innerWidth,
      docOverflow: document.documentElement.scrollWidth - document.documentElement.clientWidth,
      bad,
    };
  });
}
async function contrast(page, sel) {
  return page.evaluate((s) => {
    const el = document.querySelector(s);
    if (!el) return null;
    const parse = (c) => {
      const m = c.match(/rgba?\((\d+),\s*(\d+),\s*(\d+)(?:,\s*([\d.]+))?\)/);
      if (!m) return null;
      return { r: +m[1], g: +m[2], b: +m[3], a: m[4] === undefined ? 1 : +m[4] };
    };
    const lum = ({ r, g, b }) => {
      const f = (v) => { v /= 255; return v <= 0.03928 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4; };
      return 0.2126 * f(r) + 0.7152 * f(g) + 0.0722 * f(b);
    };
    const st = getComputedStyle(el);
    const fg = parse(st.color) || { r: 255, g: 255, b: 255, a: 1 };
    const layers = [];
    let node = el;
    while (node) {
      const c = parse(getComputedStyle(node).backgroundColor);
      if (c && c.a > 0.01) { layers.push(c); if (c.a >= 0.99) break; }
      node = node.parentElement;
    }
    let base = { r: 16, g: 16, b: 22 };
    for (let i = layers.length - 1; i >= 0; i -= 1) {
      const c = layers[i];
      base = { r: c.r * c.a + base.r * (1 - c.a), g: c.g * c.a + base.g * (1 - c.a), b: c.b * c.a + base.b * (1 - c.a) };
    }
    const fgA = fg.a;
    const eff = { r: fg.r * fgA + base.r * (1 - fgA), g: fg.g * fgA + base.g * (1 - fgA), b: fg.b * fgA + base.b * (1 - fgA) };
    const L1 = lum(eff), L2 = lum(base);
    const ratio = (Math.max(L1, L2) + 0.05) / (Math.min(L1, L2) + 0.05);
    return {
      selector: s,
      color: st.color,
      background: `rgb(${Math.round(base.r)}, ${Math.round(base.g)}, ${Math.round(base.b)})`,
      ratio: Math.round(ratio * 100) / 100,
      fontSize: st.fontSize,
      fontWeight: st.fontWeight,
    };
  }, sel);
}

for (const f of [
  'before-overview-1920x1080.png',
  'before-overview-1366x768.png',
  'before-settings-station-1920x1080.png',
  'before-settings-station-1366x768.png',
  'before-playerbar-admin-1366.png',
  'before-playerbar-owner-1366.png',
]) {
  const src = `/workspace/vanilla-dream/tests/evidence/onboarding-15/baseline-shots/${f}`;
  if (fs.existsSync(src)) fs.copyFileSync(src, path.join(BEFORE_SHOTS, f));
}

const browser = await chromium.launch({ executablePath: '/usr/bin/chromium', args: ['--no-sandbox'] });
async function newPage(viewport, opts = {}) {
  const context = await browser.newContext({ viewport, permissions: ['clipboard-read', 'clipboard-write'], ...opts });
  await context.addCookies([{ name: 'mock_session', value: '1', url: BASE }]);
  const page = await context.newPage();
  const errors = [];
  const allConsole = [];
  page.on('pageerror', (e) => errors.push(`pageerror: ${e.message}`));
  page.on('console', (m) => {
    if (m.type() !== 'error') return;
    const t = m.text();
    allConsole.push(t);
    if (!t.includes('Failed to load resource')) errors.push(`console: ${t}`);
  });
  return { context, page, errors, allConsole };
}

// ---------------------------------------------------------------------------
// 1. Overview viewports + cover geometry/overflow vs baseline
// ---------------------------------------------------------------------------
await reset();
const viewportList = [
  { key: 'overview_1920x1080', baseKey: 'overview_1920x1080', width: 1920, height: 1080, dpr: 1, shot: 'visual-overview-1920x1080.png', full: 'visual-overview-1920x1080-full.png' },
  { key: 'overview_1366x768', baseKey: 'overview_1366x768', width: 1366, height: 768, dpr: 1, shot: 'visual-overview-1366x768.png', full: 'visual-overview-1366x768-full.png' },
  { key: 'overview_390x844', baseKey: 'overview_390x844', width: 390, height: 844, dpr: 1, shot: 'visual-overview-390x844.png' },
  { key: 'overview_320x568', baseKey: 'overview_320x568', width: 320, height: 568, dpr: 1, shot: 'visual-overview-320x568.png' },
  { key: 'overview_844x390_landscape', baseKey: 'overview_844x390-landscape', width: 844, height: 390, dpr: 1, shot: 'visual-overview-844x390-landscape.png' },
  { key: 'overview_zoom200_683x384_dpr2', baseKey: 'overview_zoom200_683x384_dpr2', width: 683, height: 384, dpr: 2, shot: 'visual-overview-zoom200-683x384.png' },
];
for (const vp of viewportList) {
  await reset();
  const { context, page, errors } = await newPage({ width: vp.width, height: vp.height }, { deviceScaleFactor: vp.dpr });
  try {
    await page.goto(`${BASE}/admin/stations/vanilla-dream`);
    await waitVisible(page.locator('.np-hero__title'), 'overview hero');
    await sleep(150);
    const cover = await rect(page, '.np-hero__cover');
    const coverInner = await rect(page, '.np-hero__cover .cover');
    const coverImg = await rect(page, '.np-hero__cover img');
    const ov = await overflow(page);
    const metrics = await rects(page, '.metric');
    const queue = await rect(page, '.queue-panel');
    const links = await rect(page, '.links-panel');
    const beforeVp = baseline.viewports?.[vp.baseKey];
    const beforeCover = beforeVp?.rects?.npHeroCover ?? beforeVp?.npHeroCover ?? null;
    const before = beforeCover ? { width: beforeCover.width, height: beforeCover.height, x: beforeCover.x, y: beforeCover.y } : null;
    results.overview[vp.key] = {
      viewport: { width: vp.width, height: vp.height, dpr: vp.dpr },
      cover, coverInner, coverImg, baselineCover: before, overflow: ov,
      metricTops: metrics.map((m) => Math.round(m.top * 100) / 100),
      queuePanel: queue, linksPanel: links, errors,
      screenshots: [vp.shot, ...(vp.full ? [vp.full] : [])],
      checks: {
        coverSquare: Math.abs(cover.width - cover.height) < 1,
        coverNoShrinkVsBaseline: before ? cover.width >= before.width - 0.5 && cover.height >= before.height - 0.5 : null,
        desktopAtLeast288: vp.width >= 1366 ? cover.width >= 288 && cover.height >= 288 : null,
        noOverflow: ov.docOverflow <= 1 && ov.bad.length === 0,
      },
    };
    await shot(page, vp.shot);
    if (vp.full) await shot(page, vp.full, { fullPage: true });
    check(results.overview[vp.key].checks.coverSquare, `${vp.key} square`);
    if (before) check(results.overview[vp.key].checks.coverNoShrinkVsBaseline, `${vp.key} not shrunk`);
    if (vp.width >= 1366) check(results.overview[vp.key].checks.desktopAtLeast288, `${vp.key} >=288`);
    check(results.overview[vp.key].checks.noOverflow, `${vp.key} overflow`);
    check(errors.length === 0, `${vp.key} errors: ${errors.join('|')}`);
  } finally { await context.close(); }
}

// ---------------------------------------------------------------------------
// 2. Desktop details + link contrast (O15-RENDER-02)
// ---------------------------------------------------------------------------
await reset();
{
  const { context, page, errors } = await newPage({ width: 1366, height: 768 });
  try {
    await page.goto(`${BASE}/admin/stations/vanilla-dream`);
    await waitVisible(page.locator('.np-hero__title'), 'overview desktop');
    await sleep(150);
    const queue = await rect(page, '.queue-panel');
    const links = await rect(page, '.links-panel');
    const gap = links.left - (queue.left + queue.width);
    const ratio = queue.width / (queue.width + links.width + gap);
    const metrics = await rects(page, '.metric');
    const metricIcons = await page.locator('.metric__icon').count();
    const actionsOpacity = await page.locator('.queue-row:not(.queue-row--current) .queue-row__actions').first().evaluate((e) => getComputedStyle(e).opacity);
    const actionBox = await page.locator('.queue-row:not(.queue-row--current) .queue-row__actions .icon-btn').first().boundingBox();
    const timeStyle = await page.locator('.queue-row:not(.queue-row--current) .queue-row__time').first().evaluate((e) => {
      const s = getComputedStyle(e); return { display: s.display, fontSize: parseFloat(s.fontSize) };
    });
    const firstLink = page.locator('.links-panel .link-row').first();
    const firstLinkPrimary = await firstLink.evaluate((e) => e.classList.contains('link-row--primary'));
    const nonPrimaryBg = await page.locator('.links-panel .link-row:not(.link-row--primary)').first().evaluate((e) => getComputedStyle(e).backgroundColor);
    const copyLabel = await firstLink.locator('.copy-btn').getAttribute('aria-label');
    const openLabel = await firstLink.locator('.icon-btn').getAttribute('aria-label');
    // keyboard tab reach to queue action
    await page.evaluate(() => { if (document.activeElement instanceof HTMLElement) document.activeElement.blur(); });
    let focusedQueueAction = false; let focusedOutline = null;
    for (let i = 0; i < 240; i += 1) {
      await page.keyboard.press('Tab');
      const info = await page.evaluate(() => {
        const e = document.activeElement;
        if (!e) return { label: '', outlineStyle: 'none', outlineWidth: '0px' };
        const s = getComputedStyle(e);
        return { label: e.getAttribute('aria-label') ?? '', outlineStyle: s.outlineStyle, outlineWidth: s.outlineWidth };
      });
      if (/Переместить выше|Поставить следующим|Убрать из очереди/.test(info.label)) { focusedQueueAction = true; focusedOutline = info; break; }
    }
    const sourceText = await page.locator('.source-control').innerText();
    const segmentedButtons = await page.locator('.segmented button').allInnerTexts();
    const selectors = {
      mainAction: '[data-testid="broadcast-main-action"]',
      metricLabel: '.metric__label',
      metricValue: '.metric__value',
      pageTitle: '.page-header__title',
      navInactive: '.nav__item:not(.is-active)',
      primaryHint: '.links-panel .link-row--primary .link-row__hint',
      nonPrimaryHint: '.links-panel .link-row:not(.link-row--primary) .link-row__hint',
      primaryLabel: '.links-panel .link-row--primary .link-row__label',
      primaryUrl: '.links-panel .link-row--primary .link-row__url',
      sidebarRole: '.sidebar__account-role',
      queueTime: '.queue-row:not(.queue-row--current) .queue-row__time',
      queueSub: '.queue-row:not(.queue-row--current) .queue-row__sub',
      firstBroadcastDesc: '.first-broadcast__desc',
    };
    const contrastSamples = {};
    for (const [key, sel] of Object.entries(selectors)) contrastSamples[key] = await contrast(page, sel);
    const requiredContrast = ['mainAction','metricLabel','metricValue','pageTitle','navInactive','primaryHint','nonPrimaryHint','primaryLabel','primaryUrl','sidebarRole','queueTime'];
    const contrastFailures = requiredContrast.filter((k) => !contrastSamples[k] || contrastSamples[k].ratio < 4.5).map((k) => ({ key: k, ...contrastSamples[k] }));
    results.contrast.desktop_1366 = {
      samples: contrastSamples,
      requiredKeys: requiredContrast,
      failures: contrastFailures,
      primaryHint: contrastSamples.primaryHint,
      nonPrimaryHint: contrastSamples.nonPrimaryHint,
      primaryLabel: contrastSamples.primaryLabel,
      primaryUrl: contrastSamples.primaryUrl,
      checks: {
        requiredAA: contrastFailures.length === 0,
        primaryHintAtLeast4_5: contrastSamples.primaryHint && contrastSamples.primaryHint.ratio >= 4.5,
      },
    };
    results.overview.desktop_1366 = {
      queuePanel: queue, linksPanel: links, gap, queueRatio: Math.round(ratio * 1000) / 1000,
      metricTops: metrics.map((m) => Math.round(m.top * 100) / 100),
      metricIcons, actionsOpacity, actionBox, timeStyle, firstLinkPrimary, nonPrimaryBg, copyLabel, openLabel,
      focusedQueueAction, focusedOutline, sourceTextHasPlaylistMode: sourceText.includes('Плейлист') && sourceText.includes('Режим'),
      segmentedButtons, contrastSamples, errors,
      screenshots: ['visual-overview-1366x768.png', 'visual-overview-1366x768-full.png'],
      checks: {
        queueLinksTopAligned: Math.abs(queue.top - links.top) < 1,
        queueRatio60_40: ratio > 0.57 && ratio < 0.63,
        threeMetricsSameTop: metrics.length === 3 && new Set(metrics.map((m) => Math.round(m.top))).size === 1,
        noMetricIconCards: metricIcons === 0,
        queueActionsVisible: actionsOpacity === '1' && actionBox.width >= 28 && actionBox.height >= 28,
        queueTimeReadable: timeStyle.display !== 'none' && timeStyle.fontSize >= 11.5,
        linksPrimaryFirst: firstLinkPrimary && (nonPrimaryBg === 'rgba(0, 0, 0, 0)' || nonPrimaryBg === 'transparent'),
        copyAndOpenDistinct: /Копировать/.test(copyLabel ?? '') && /Открыть .* в новой вкладке/.test(openLabel ?? ''),
        queueFocusableKeyboard: focusedQueueAction && focusedOutline && focusedOutline.outlineStyle !== 'none' && parseFloat(focusedOutline.outlineWidth) >= 1,
        focusRingVisible: focusedQueueAction && focusedOutline && focusedOutline.outlineStyle !== 'none' && parseFloat(focusedOutline.outlineWidth) >= 1,
        sourceModeSeparated: sourceText.includes('Плейлист') && sourceText.includes('Режим') && segmentedButtons.join(',') === 'Плейлист,Автоматически',
      },
    };
    check(results.overview.desktop_1366.checks.queueLinksTopAligned, 'queue/links top aligned');
    check(results.overview.desktop_1366.checks.queueRatio60_40, 'queue ratio 60/40');
    check(results.overview.desktop_1366.checks.threeMetricsSameTop, 'metrics same top');
    check(results.overview.desktop_1366.checks.noMetricIconCards, 'no metric icons');
    check(results.overview.desktop_1366.checks.queueActionsVisible, 'queue actions visible');
    check(results.overview.desktop_1366.checks.queueTimeReadable, 'queue time readable');
    check(results.overview.desktop_1366.checks.linksPrimaryFirst, 'links primary first');
    check(results.overview.desktop_1366.checks.copyAndOpenDistinct, 'copy/open distinct');
    check(results.overview.desktop_1366.checks.queueFocusableKeyboard, 'queue keyboard focus ring');
    check(results.overview.desktop_1366.checks.sourceModeSeparated, 'source/mode separated');
    check(results.contrast.desktop_1366.checks.requiredAA, `contrast AA failures: ${JSON.stringify(contrastFailures)}`);
    check(results.contrast.desktop_1366.checks.primaryHintAtLeast4_5, `primary hint contrast ${JSON.stringify(contrastSamples.primaryHint)}`);

    // primary hint at 390x844
    await page.setViewportSize({ width: 390, height: 844 });
    await page.reload();
    await waitVisible(page.locator('.np-hero__title'), 'overview 390');
    await sleep(150);
    const primary390 = await contrast(page, '.links-panel .link-row--primary .link-row__hint');
    const nonPrimary390 = await contrast(page, '.links-panel .link-row:not(.link-row--primary) .link-row__hint');
    const label390 = await contrast(page, '.links-panel .link-row--primary .link-row__label');
    const url390 = await contrast(page, '.links-panel .link-row--primary .link-row__url');
    const ov390 = await overflow(page);
    results.contrast.mobile_390 = {
      primaryHint: primary390, nonPrimaryHint: nonPrimary390, primaryLabel: label390, primaryUrl: url390, overflow: ov390,
      checks: {
        primaryHintAtLeast4_5: primary390 && primary390.ratio >= 4.5,
        nonPrimaryHintAtLeast4_5: nonPrimary390 && nonPrimary390.ratio >= 4.5,
        primaryLabelAtLeast4_5: label390 && label390.ratio >= 4.5,
        primaryUrlAtLeast4_5: url390 && url390.ratio >= 4.5,
        noOverflow: ov390.docOverflow <= 1 && ov390.bad.length === 0,
      },
    };
    check(results.contrast.mobile_390.checks.primaryHintAtLeast4_5, '390 primary hint contrast');
    check(results.contrast.mobile_390.checks.nonPrimaryHintAtLeast4_5, '390 non-primary hint contrast');
    check(results.contrast.mobile_390.checks.primaryLabelAtLeast4_5, '390 primary label contrast');
    check(results.contrast.mobile_390.checks.primaryUrlAtLeast4_5, '390 primary URL contrast');
    check(results.contrast.mobile_390.checks.noOverflow, '390 overflow');

    // cover 404 fallback desktop 1920 and 1366
    for (const viewport of [{ width: 1920, height: 1080 }, { width: 1366, height: 768 }]) {
      await page.setViewportSize(viewport);
      await page.goto(`${BASE}/admin/stations/vanilla-dream`);
      await waitVisible(page.locator('.np-hero__title'), 'fallback preload');
      await sleep(120);
      const beforeFallback = await rect(page, '.np-hero__cover');
      await page.route('**/mock-cover.svg*', (route) => route.abort());
      await page.reload();
      await waitVisible(page.locator('.np-hero__cover .cover__station-logo'), 'fallback station logo');
      const fb = await rect(page, '.np-hero__cover');
      const fbLogo = await rect(page, '.np-hero__cover .cover__station-logo');
      const ov = await overflow(page);
      results.overview[`fallback_${viewport.width}`] = {
        beforeFallback, fallback: fb, fallbackLogo: fbLogo, overflow: ov, errors,
        screenshots: viewport.width === 1920 ? ['visual-overview-cover-fallback-1920.png'] : [],
        checks: {
          geometrySame: Math.abs(fb.width - beforeFallback.width) < 1 && Math.abs(fb.height - beforeFallback.height) < 1,
          atLeast288: fb.width >= 288 && fb.height >= 288,
          logoSquare: Math.abs(fbLogo.width - fbLogo.height) < 1,
          noOverflow: ov.docOverflow <= 1 && ov.bad.length === 0,
        },
      };
      if (viewport.width === 1920) await shot(page, 'visual-overview-cover-fallback-1920.png');
      check(results.overview[`fallback_${viewport.width}`].checks.geometrySame, `fallback geometry ${viewport.width}`);
      check(results.overview[`fallback_${viewport.width}`].checks.atLeast288, `fallback >=288 ${viewport.width}`);
      check(results.overview[`fallback_${viewport.width}`].checks.noOverflow, `fallback overflow ${viewport.width}`);
      await page.unroute('**/mock-cover.svg*');
    }
    check(errors.length === 0, `overview desktop errors: ${errors.join('|')}`);
  } finally { await context.close(); }
}

// ---------------------------------------------------------------------------
// 3. Overview honest states
// ---------------------------------------------------------------------------
await reset();
{
  const { context, page, errors } = await newPage({ width: 1366, height: 768 });
  try {
    await page.goto(`${BASE}/admin/stations/vanilla-dream`);
    await waitVisible(page.locator('.np-hero__title'), 'overview states');
    const raw = await getJson('/api/public/stations/vanilla-dream/now-playing');
    const withoutListeners = { ...raw, listeners: { available: false, count: null }, stats_available: false };
    await page.route('**/api/public/stations/vanilla-dream/now-playing*', (route) => route.fulfill({ json: withoutListeners }));
    await page.route('**/api/public/stations/vanilla-dream/events*', (route) => route.abort());
    await page.reload();
    await waitVisible(page.locator('.metric').filter({ hasText: 'Слушатели' }), 'listeners metric');
    const listenersText = await page.locator('.metric').filter({ hasText: 'Слушатели' }).innerText();
    await shot(page, 'visual-overview-listeners-unknown.png');
    check(listenersText.includes('Нет данных') && !/\b0\b/.test(listenersText), `listeners unknown: ${listenersText}`);
    check(listenersText.includes('Статистика Icecast недоступна'), 'listeners hint');
    await page.unroute('**/api/public/stations/vanilla-dream/now-playing*');
    await page.unroute('**/api/public/stations/vanilla-dream/events*');
    const off = await api.put('/api/admin/stations/vanilla-dream/schedule-enabled', { headers: COOKIE, data: { schedule_enabled: false } });
    check(off.ok(), 'disable schedule');
    await page.reload();
    await waitFn(async () => (await page.locator('.metrics').innerText()).includes('Расписание выключено'), 8000, 'schedule metric update');
    const scheduleText = await page.locator('.metric').filter({ hasText: 'Следующее переключение' }).innerText();
    const warningChips = await page.locator('.metric .chip--warning').count();
    check(scheduleText.includes('Расписание выключено') && scheduleText.includes('Эфир идёт по ротации или плейлисту по умолчанию'), 'schedule disabled text');
    check(warningChips === 0, 'schedule disabled no warning');
    await shot(page, 'visual-overview-schedule-disabled-metric.png');
    await reset();
    await api.get('/api/mock/station?desired=stopped');
    await page.reload();
    await waitFn(async () => (await page.locator('.np-hero__title').innerText().catch(() => '')) === 'Эфир остановлен', 8000, 'stopped hero');
    const title = await page.locator('.np-hero__title').innerText();
    const progressCount = await page.locator('.np-hero__progress').count();
    const nextCount = await page.locator('.np-hero__next').count();
    const currentQueue = await page.locator('.queue-row--current').count();
    await shot(page, 'visual-overview-stopped.png');
    check(progressCount === 0 && nextCount === 0 && currentQueue === 0, 'stopped hides stale track/progress/queue');
    results.overview.states = { listenersUnknownText: listenersText, scheduleDisabledText: scheduleText, warningChips, stopped: { title, progressCount, nextCount, currentQueue }, errors, checks: { listenersUnknownNotZero: true, scheduleDisabledNoWarning: true, stoppedHonest: true } };
    check(errors.length === 0, `states errors: ${errors.join('|')}`);
  } finally { await context.close(); }
}

// ---------------------------------------------------------------------------
// 4. Settings owner clean/dirty/viewports + admin
// ---------------------------------------------------------------------------
for (const vp of [
  { key: 'settings_1920x1080', width: 1920, height: 1080, shot: 'visual-settings-1920x1080.png', full: 'visual-settings-1920x1080-full.png' },
  { key: 'settings_1366x768', width: 1366, height: 768, shot: 'visual-settings-1366x768.png', full: 'visual-settings-1366x768-full.png' },
  { key: 'settings_390x844', width: 390, height: 844, shot: 'visual-settings-390x844.png' },
  { key: 'settings_320x568', width: 320, height: 568, shot: 'visual-settings-320x568.png' },
]) {
  await reset();
  const { context, page, errors } = await newPage({ width: vp.width, height: vp.height });
  try {
    await page.goto(`${BASE}/admin/stations/vanilla-dream/settings`);
    await waitVisible(page.locator('.settings-panel--about'), 'settings about');
    await sleep(150);
    const about = await rect(page, '.settings-panel--about');
    const broadcast = await rect(page, '.settings-panel--broadcast');
    const schedule = await rect(page, '.settings-panel--schedule');
    const ov = await overflow(page);
    const tabsCount = await page.locator('.settings-tabs').count();
    const slugPreviewCount = await page.locator('.slug-preview').count();
    const saveDisabled = await page.locator('.settings-panel--about').getByRole('button', { name: 'Сохранить', exact: true }).isDisabled();
    const cancelCount = await page.locator('.settings-panel--about').getByRole('button', { name: 'Отмена' }).count();
    const saveStateCount = await page.locator('.settings-panel--about .save-state').count();
    const notes = await page.locator('body').innerText();
    const bitrateOption = await page.locator('.settings-panel--broadcast').getByLabel('Битрейт').locator('option').first().innerText();
    const visibilityExplain = await page.getByText('Скрывает из списка, прямая ссылка остаётся доступной').count();
    const slugCopyLabel = await page.locator('.slug-preview .copy-btn').getAttribute('aria-label');
    results.settings[vp.key] = {
      about, broadcast, schedule, overflow: ov, tabsCount, slugPreviewCount,
      clean: { saveDisabled, cancelCount, saveStateCount, visibilityExplain, slugCopyLabel, bitrateOption },
      errors,
      screenshots: [vp.shot, ...(vp.full ? [vp.full] : [])],
      checks: {
        topEdgesAligned: vp.width >= 1366 ? Math.abs(about.top - broadcast.top) < 1 : null,
        rightColumnBalanced: vp.width >= 1366 ? Math.abs(about.bottom - schedule.bottom) < 100 : null,
        noOverflow: ov.docOverflow <= 1 && ov.bad.length === 0,
      },
    };
    await shot(page, vp.shot);
    if (vp.full) await shot(page, vp.full, { fullPage: true });
    if (vp.width >= 1366) {
      check(results.settings[vp.key].checks.topEdgesAligned, `${vp.key} card tops aligned`);
      check(results.settings[vp.key].checks.rightColumnBalanced, `${vp.key} right column balanced`);
    }
    check(results.settings[vp.key].checks.noOverflow, `${vp.key} overflow`);
    if (vp.width === 1366) {
      check(tabsCount === 1 && slugPreviewCount === 1, 'owner tab strip + one URL preview');
      check(!notes.includes('Полный адрес:') && !notes.includes('Меняется в черновике до сохранения') && !notes.includes('Нет изменений'), 'no duplicate/draft copy in clean state');
      check(saveDisabled && cancelCount === 0 && saveStateCount === 0, 'clean: disabled save, no cancel/state');
      check(bitrateOption.includes('По умолчанию — 128'), `inherited bitrate: ${bitrateOption}`);
      check(!notes.includes('короткого перезапуска движка'), 'no restart warning clean');
      check(visibilityExplain === 1 && slugCopyLabel === 'Копировать адрес', 'visibility explain + copy URL');
      // dirty states
      await page.getByLabel('Название станции').fill('Сиреневый черновик');
      await waitFn(async () => (await page.locator('.settings-panel--about .save-state').innerText()).includes('Есть изменения'), 4000, 'dirty state');
      const saveEnabled = await page.locator('.settings-panel--about').getByRole('button', { name: 'Сохранить', exact: true }).isEnabled();
      const cancelVisible = await page.locator('.settings-panel--about').getByRole('button', { name: 'Отмена' }).isVisible();
      check(saveEnabled && cancelVisible, 'dirty save/cancel active');
      check((await page.locator('.banner--warning').count()) === 0, 'no slug warning before slug change');
      await page.locator('.settings-panel--about .save-state').scrollIntoViewIfNeeded();
      await sleep(250);
      await shot(page, 'visual-settings-dirty-actions-1366x768.png');
      await page.getByLabel('Адрес станции').fill('new-slug');
      await waitVisible(page.locator('.banner--warning'), 'slug warning');
      const warningText = await page.locator('.banner--warning').innerText();
      check(warningText.includes('Старые ссылки перестанут работать'), 'slug warning text');
      await page.locator('.settings-panel--about').getByRole('button', { name: 'Отмена' }).click();
      await waitFn(async () => (await page.getByLabel('Адрес станции').inputValue()) === 'vanilla-dream', 4000, 'about cancel');
      check((await page.locator('.banner--warning').count()) === 0, 'warning cleared after cancel');
      const broadcastPanel = page.locator('.settings-panel--broadcast');
      await broadcastPanel.getByLabel('Битрейт').selectOption('192');
      await waitVisible(broadcastPanel.getByText(/короткого перезапуска движка/), 'bitrate restart warning');
      await shot(page, 'visual-settings-bitrate-warning-1366x768.png');
      await broadcastPanel.getByRole('button', { name: 'Отмена' }).click();
      await waitFn(async () => (await broadcastPanel.getByText(/короткого перезапуска движка/).count()) === 0, 4000, 'broadcast cancel');
      results.settings.dirty = { saveEnabled, cancelVisible, warningText, bitrateRestartWarning: true, cleanAfterCancel: true };
    }
    check(errors.length === 0, `${vp.key} errors: ${errors.join('|')}`);
  } finally { await context.close(); }
}
await reset();
{
  await setUser('username=ops&role=admin&can_create=0&stations=vanilla-dream');
  for (const vp of [{ key: 'admin_1366', width: 1366, height: 768, shot: 'visual-settings-admin-1366x768.png' }, { key: 'admin_390', width: 390, height: 844, shot: 'visual-settings-admin-390x844.png' }]) {
    const { context, page, errors } = await newPage({ width: vp.width, height: vp.height });
    try {
      const platformRequests = [];
      page.on('request', (r) => { if (new URL(r.url()).pathname.startsWith('/api/platform/')) platformRequests.push(r.url()); });
      await page.goto(`${BASE}/admin/stations/vanilla-dream/settings`);
      await waitVisible(page.locator('.settings-panel--about'), 'admin settings about');
      await sleep(150);
      const tablists = await page.getByRole('tablist', { name: 'Настройки' }).count();
      const settingsTabs = await page.locator('.settings-tabs').count();
      const danger = await page.getByRole('heading', { name: 'Опасные действия' }).count();
      const ov = await overflow(page);
      const about = await rect(page, '.settings-panel--about');
      const broadcast = await rect(page, '.settings-panel--broadcast');
      const engine = await page.locator('.pb-engine').count();
      results.settings[vp.key] = {
        tablists, settingsTabs, danger, about, broadcast, overflow: ov, engine, ownerRequests: platformRequests.length, errors,
        checks: {
          noTabStrip: tablists === 0 && settingsTabs === 0,
          noDangerous: danger === 0,
          noOwnerEngine: engine === 0,
          noOwnerApiRequests: platformRequests.length === 0,
          topEdgesAligned: vp.width >= 1366 ? Math.abs(about.top - broadcast.top) < 1 : null,
          noOverflow: ov.docOverflow <= 1 && ov.bad.length === 0,
        },
        screenshots: [vp.shot],
      };
      await shot(page, vp.shot);
      check(results.settings[vp.key].checks.noTabStrip, 'admin no tab strip');
      check(results.settings[vp.key].checks.noDangerous, 'admin no dangerous');
      check(results.settings[vp.key].checks.noOwnerEngine, 'admin no engine');
      check(results.settings[vp.key].checks.noOwnerApiRequests, 'admin no platform requests');
      if (vp.width >= 1366) check(results.settings[vp.key].checks.topEdgesAligned, 'admin settings tops aligned');
      check(results.settings[vp.key].checks.noOverflow, 'admin settings overflow');
      check(errors.length === 0, `admin settings errors: ${errors.join('|')}`);
    } finally { await context.close(); }
  }
  await setUser('username=owner&role=owner');
}

// ---------------------------------------------------------------------------
// 5. Library tracks/bulk/empty/preview/disk + playlists
// ---------------------------------------------------------------------------
await reset();
{
  const { context, page, errors } = await newPage({ width: 1366, height: 768 });
  try {
    await page.goto(`${BASE}/admin/stations/vanilla-dream/library`);
    await waitVisible(page.locator('.track-table tbody tr').first(), 'library rows');
    await sleep(150);
    const tableBefore = await rect(page, '.table-panel');
    await page.locator('.track-table tbody tr').first().locator('input[type="checkbox"]').check();
    await waitVisible(page.locator('.bulk-bar'), 'bulk bar');
    const tableAfter = await rect(page, '.table-panel');
    const bulk = await rect(page, '.bulk-bar');
    const shift = Math.abs(tableBefore.top - tableAfter.top);
    const ovTracks = await overflow(page);
    const previewButtons = await page.locator('.thumb-btn').count();
    await shot(page, 'visual-library-tracks-1366x768.png');
    await shot(page, 'visual-library-bulk-1366x768.png');
    // preview interaction (mock stream endpoint with a real short MP3)
    await page.route('**/api/admin/stations/vanilla-dream/tracks/*/stream', (route) => route.fulfill({ status: 200, contentType: 'audio/mpeg', body: MP3_BUF }));
    await page.locator('.thumb-btn').first().click();
    await waitVisible(page.locator('.preview-chip'), 'preview chip');
    const previewChipText = await page.locator('.preview-chip').innerText();
    await page.getByRole('button', { name: 'Закрыть прослушивание' }).click();
    await waitHidden(page.locator('.preview-chip'), 'preview chip closed');
    await page.unroute('**/api/admin/stations/vanilla-dream/tracks/*/stream');
    // disk/storage values in settings
    await page.goto(`${BASE}/admin/stations/vanilla-dream/settings`);
    await waitVisible(page.locator('.settings-panel').filter({ hasText: 'Хранилище' }), 'storage card');
    const storageCard = page.locator('.settings-panel').filter({ hasText: 'Хранилище' });
    const storageText = await storageCard.innerText();
    const storageApi = await getJson('/api/admin/stations/vanilla-dream/storage');
    const diskApi = await getJson('/api/admin/stations/vanilla-dream/storage/disk');
    await shot(page, 'visual-settings-storage-1366x768.png');
    // empty library
    const created = await api.post('/api/admin/stations', { headers: COOKIE, data: { name: 'Пустое радио', slug: 'empty-radio' } });
    check(created.status() === 201, 'create empty-radio');
    await page.goto(`${BASE}/admin/stations/empty-radio/library`);
    await waitVisible(page.locator('.library-empty .state__title'), 'empty title');
    await waitFn(async () => (await page.locator('.library-empty .state__title').innerText()) === 'Добавьте музыку', 6000, 'empty title text');
    const emptyInfo = {
      title: await page.locator('.library-empty .state__title').innerText(),
      desc: await page.locator('.library-empty__dropzone').innerText().then(() => page.locator('.library-empty').innerText()),
      primaryButtons: await page.locator('.library-empty .btn--primary').count(),
      dropzone: await page.locator('.library-empty__dropzone').count(),
      toolbar: await page.locator('.toolbar').count(),
      table: await page.locator('.track-table').count(),
      search: await page.getByLabel('Поиск по медиатеке').count(),
      overflow: await overflow(page),
      errors,
    };
    await shot(page, 'visual-library-empty-1366x768.png');
    check(emptyInfo.title === 'Добавьте музыку' && emptyInfo.desc.includes('Загрузите хотя бы один трек, чтобы запустить эфир'), 'empty text');
    check(emptyInfo.primaryButtons === 1 && emptyInfo.dropzone === 1, 'empty one button+dropzone');
    check(emptyInfo.toolbar === 0 && emptyInfo.table === 0 && emptyInfo.search === 0, 'empty hides toolbar/table/search');
    check(emptyInfo.overflow.docOverflow <= 1 && emptyInfo.overflow.bad.length === 0, 'empty overflow');
    await page.setViewportSize({ width: 390, height: 844 });
    await page.reload();
    await waitVisible(page.locator('.library-empty .state__title'), 'empty 390');
    const ovEmpty390 = await overflow(page);
    await shot(page, 'visual-library-empty-390x844.png');
    check(ovEmpty390.docOverflow <= 1 && ovEmpty390.bad.length === 0, 'empty 390 overflow');
    await page.setViewportSize({ width: 1366, height: 768 });
    // filter miss
    await page.goto(`${BASE}/admin/stations/vanilla-dream/library`);
    await waitVisible(page.locator('.track-table tbody tr').first(), 'rows filter');
    await page.getByLabel('Поиск по медиатеке').fill('нет-такого-трека');
    await waitVisible(page.getByText('Ничего не найдено'), 'filter miss');
    const filterMiss = { title: await page.getByText('Ничего не найдено').count(), resetButton: await page.getByRole('button', { name: 'Сбросить фильтр' }).count(), uploadCta: await page.getByText('Добавьте музыку').count() };
    await page.getByRole('button', { name: 'Сбросить фильтр' }).click();
    await waitVisible(page.locator('.track-table tbody tr').first(), 'rows after reset');
    check(filterMiss.resetButton === 1 && filterMiss.uploadCta === 0, 'filter miss distinct');
    // playlists
    await page.goto(`${BASE}/admin/stations/vanilla-dream/playlists`);
    await waitVisible(page.locator('.playlist-card').first(), 'playlist cards');
    const playlists = {
      cards: await page.locator('.playlist-card').count(),
      systemLabels: await page.locator('.playlist-system-label').count(),
      sidebarSystemLabels: await page.locator('.sidebar__playlist-system').count(),
      overflow: await overflow(page),
      errors,
    };
    await shot(page, 'visual-playlists-1366x768.png');
    check(playlists.systemLabels === 1, `system label count ${playlists.systemLabels}`);
    check(playlists.overflow.docOverflow <= 1 && playlists.overflow.bad.length === 0, 'playlists overflow');
    results.library = {
      tracks: { tableBefore, tableAfter, shift, bulk, overflow: ovTracks, previewButtons, previewChipText, storageText: storageText.slice(0, 300), storageApi, diskApi, errors, checks: { bulkNoShift: shift < 1, bulkVisibleInViewport: bulk.x + bulk.width <= 1366, previewButtonsExist: previewButtons > 0, previewOpens: previewChipText.includes('Ночной трамвай'), noOverflow: ovTracks.docOverflow <= 1 && ovTracks.bad.length === 0 }, screenshots: ['visual-library-tracks-1366x768.png','visual-library-bulk-1366x768.png','visual-settings-storage-1366x768.png'] },
      empty: emptyInfo, empty390: { overflow: ovEmpty390 }, filterMiss, playlists,
    };
    check(shift < 1 && bulk.x + bulk.width <= 1366, 'bulk layout');
    check(previewButtons > 0 && previewChipText.includes('Ночной трамвай'), 'preview chip');
    check(storageText.includes('Треков') && storageText.includes('120'), 'storage card values');
    check(storageApi.tracks === 120 && diskApi.free_bytes > 0, 'storage/disk API values');
    check(errors.length === 0, `library errors: ${errors.join('|')}`);
  } finally { await context.close(); }
}

// ---------------------------------------------------------------------------
// 6. Schedule 4 states (disabled/enabled × no rules/rules)
// ---------------------------------------------------------------------------
await reset();
{
  const { context, page, errors } = await newPage({ width: 1366, height: 768 });
  try {
    // enabled, no rules
    await page.goto(`${BASE}/admin/stations/vanilla-dream/schedule`);
    await waitVisible(page.locator('.rules-panel'), 'rules panel empty');
    const enabledEmpty = {
      text: await page.locator('.rules-panel').innerText(),
      title: await page.locator('.rules-panel .state__title').innerText(),
      weekPanel: await page.locator('.week-panel').count(),
      primaryCount: await page.locator('.page--schedule .btn--primary').count(),
      primaryTexts: await page.locator('.page--schedule .btn--primary').allInnerTexts(),
      headerNew: await page.locator('.page-header').getByRole('button', { name: 'Новое правило' }).count(),
      overflow: await overflow(page),
      errors,
    };
    await shot(page, 'visual-schedule-enabled-empty-1366x768.png');
    check(enabledEmpty.title === 'Нет правил' && enabledEmpty.weekPanel === 0, 'enabled empty state');
    check(enabledEmpty.primaryCount === 1, `enabled empty one primary: ${JSON.stringify(enabledEmpty.primaryTexts)}`);
    check(enabledEmpty.overflow.docOverflow <= 1 && enabledEmpty.overflow.bad.length === 0, 'enabled empty overflow');

    // create rule
    const scheduleInfo = await getJson('/api/admin/schedule');
    const created = await api.post('/api/admin/schedule', {
      headers: COOKIE,
      data: { name: 'Утренний эфир', playlist_id: null, use_rotation: true, days: [1, 2, 3, 4, 5], start: '08:00', end: '09:00', enabled: true, priority: 0, transition: 'after_track', state_revision: scheduleInfo.state_revision },
    });
    check(created.ok(), `create rule ${created.status()}`);
    // enabled with rules
    await page.goto(`${BASE}/admin/stations/vanilla-dream/schedule`);
    await waitVisible(page.locator('.week-panel'), 'week panel');
    await waitFn(async () => (await page.locator('.rules-table').innerText().catch(() => '')).includes('Утренний эфир'), 6000, 'rule table');
    const enabledRules = {
      weekPanel: await page.locator('.week-panel').count(),
      dayPanel: await page.locator('.day-panel').count(),
      rulesPanel: await page.locator('.rules-panel').count(),
      rulesText: await page.locator('.rules-table').innerText(),
      primaryCount: await page.locator('.page--schedule .btn--primary').count(),
      primaryTexts: await page.locator('.page--schedule .btn--primary').allInnerTexts(),
      headerNew: await page.locator('.page-header').getByRole('button', { name: 'Новое правило' }).count(),
      overflow: await overflow(page),
      errors,
    };
    await shot(page, 'visual-schedule-enabled-rules-1366x768.png');
    check(enabledRules.weekPanel === 1 && enabledRules.rulesPanel === 1 && enabledRules.rulesText.includes('Утренний эфир'), 'enabled rules state');
    check(enabledRules.primaryCount === 1 && enabledRules.overflow.docOverflow <= 1 && enabledRules.overflow.bad.length === 0, 'enabled rules primary/overflow');

    // disabled with rules
    const off = await api.put('/api/admin/stations/vanilla-dream/schedule-enabled', { headers: COOKIE, data: { schedule_enabled: false } });
    check(off.ok(), 'disable schedule');
    await page.goto(`${BASE}/admin/stations/vanilla-dream/schedule`);
    await waitVisible(page.locator('.schedule-off-state'), 'schedule off with rules');
    await waitFn(async () => (await page.locator('.rules-panel').innerText().catch(() => '')).includes('Утренний эфир'), 6000, 'disabled rules visible');
    const disabledRules = {
      offText: await page.locator('.schedule-off-state').innerText(),
      rulesPanelText: await page.locator('.rules-panel').innerText(),
      rulesSubtitle: await page.locator('.rules-panel .panel-subtitle').innerText(),
      rulesText: await page.locator('.rules-table').innerText(),
      warning: await page.locator('.schedule-off-state .banner--warning').count(),
      weekPanel: await page.locator('.week-panel').count(),
      dayPanel: await page.locator('.day-panel').count(),
      primaryCount: await page.locator('.page--schedule .btn--primary').count(),
      primaryTexts: await page.locator('.page--schedule .btn--primary').allInnerTexts(),
      headerNew: await page.locator('.page-header').getByRole('button', { name: 'Новое правило' }).count(),
      addButton: await page.locator('.rules-panel').getByRole('button', { name: 'Добавить' }).count(),
      overflow: await overflow(page),
      errors,
    };
    await shot(page, 'visual-schedule-disabled-rules-1366x768.png');
    check(disabledRules.offText.includes('Расписание выключено') && disabledRules.offText.includes('Сохранённые правила не применяются'), 'disabled rules off text');
    check(!disabledRules.offText.includes('Правил пока нет'), 'disabled rules no empty wording');
    check(disabledRules.warning === 0 && disabledRules.weekPanel === 0 && disabledRules.dayPanel === 0, 'disabled hides week/day no warning');
    check(disabledRules.primaryCount === 1 && disabledRules.primaryTexts[0].includes('Включить расписание'), `disabled one primary enable: ${JSON.stringify(disabledRules.primaryTexts)}`);
    check(disabledRules.headerNew === 0 && disabledRules.addButton === 1, 'disabled no header new, secondary add');
    check(disabledRules.rulesText.includes('Утренний эфир') && disabledRules.rulesSubtitle.includes('не применяются'), 'disabled rules list stays visible');
    check(disabledRules.overflow.docOverflow <= 1 && disabledRules.overflow.bad.length === 0, 'disabled rules overflow');
    // edit dialog opens/closes
    await page.locator('.rules-table').getByRole('button', { name: 'Изменить правило' }).click();
    const editDialog = page.getByRole('dialog', { name: 'Изменить правило' });
    await waitVisible(editDialog, 'edit rule dialog');
    await editDialog.getByRole('button', { name: 'Отмена' }).click();
    await waitHidden(editDialog, 'edit dialog hidden');
    // mobile disabled with rules
    await page.setViewportSize({ width: 390, height: 844 });
    await page.reload();
    await waitVisible(page.locator('.schedule-off-state'), 'mobile schedule disabled rules');
    const ovMobile = await overflow(page);
    const mobilePrimary = await page.locator('.page--schedule .btn--primary').allInnerTexts();
    await shot(page, 'visual-schedule-disabled-rules-390x844.png');
    check(ovMobile.docOverflow <= 1 && ovMobile.bad.length === 0 && mobilePrimary.length === 1, 'mobile disabled rules overflow/primary');
    await page.setViewportSize({ width: 1366, height: 768 });
    // delete rule via API -> disabled no rules
    const info2 = await getJson('/api/admin/schedule');
    const rule = info2.rules.find((r) => r.name === 'Утренний эфир');
    check(Boolean(rule?.id), 'rule id');
    const del = await api.delete(`/api/admin/schedule/${rule.id}`, { headers: COOKIE, data: { state_revision: info2.state_revision } });
    check(del.ok(), 'delete rule');
    await page.goto(`${BASE}/admin/stations/vanilla-dream/schedule`);
    await waitVisible(page.locator('.schedule-off-state'), 'disabled empty');
    const disabledEmpty = {
      offText: await page.locator('.schedule-off-state').innerText(),
      rulesPanel: await page.locator('.rules-panel').count(),
      weekPanel: await page.locator('.week-panel').count(),
      warning: await page.locator('.schedule-off-state .banner--warning').count(),
      primaryCount: await page.locator('.page--schedule .btn--primary').count(),
      primaryTexts: await page.locator('.page--schedule .btn--primary').allInnerTexts(),
      headerNew: await page.locator('.page-header').getByRole('button', { name: 'Новое правило' }).count(),
      overflow: await overflow(page),
      errors,
    };
    await shot(page, 'visual-schedule-disabled-empty-1366x768.png');
    check(disabledEmpty.offText.includes('Расписание выключено') && disabledEmpty.offText.includes('Правил пока нет'), 'disabled empty text');
    check(disabledEmpty.rulesPanel === 0 && disabledEmpty.weekPanel === 0 && disabledEmpty.warning === 0, 'disabled empty panels');
    check(disabledEmpty.primaryCount === 1 && disabledEmpty.primaryTexts[0].includes('Включить расписание') && disabledEmpty.headerNew === 0, 'disabled empty one primary');
    check(disabledEmpty.overflow.docOverflow <= 1 && disabledEmpty.overflow.bad.length === 0, 'disabled empty overflow');
    results.schedule = { enabledEmpty, enabledRules, disabledRules, disabledEmpty, mobileDisabledRules: { overflow: ovMobile, primaryTexts: mobilePrimary }, checks: { fourStatesDistinct: true, disabledRulesVisible: true, singlePrimaryEachState: true, noOverflow: true } };
    check(errors.length === 0, `schedule errors: ${errors.join('|')}`);
  } finally { await context.close(); }
}

// ---------------------------------------------------------------------------
// 7. PlayerBar, sidebar, long Cyrillic name / no art
// ---------------------------------------------------------------------------
await reset();
{
  const { context, page, errors } = await newPage({ width: 1366, height: 768 });
  try {
    await page.goto(`${BASE}/admin/stations/vanilla-dream`);
    await waitVisible(page.locator('.np-hero__title'), 'owner playerbar');
    const ownerPb = {
      ownerEngine: await page.locator('.pb-engine').count(),
      ownerEngineTestId: await page.locator('[data-testid="owner-engine-block"]').count(),
      airText: await page.locator('.pb-air').innerText(),
      localControls: await page.locator('.pb-local .icon-btn').count(),
      barRect: await rect(page, '.player-bar'),
      errors,
    };
    await shot(page, 'visual-playerbar-owner-1366x768.png');
    check(ownerPb.ownerEngine === 1 && ownerPb.localControls > 0, 'owner playerbar');
    // owner engine stop dialog smoke without mutation
    await page.getByTestId('owner-engine-stop').click();
    const engineDialog = page.getByRole('dialog', { name: /Остановить службы станции/ });
    await waitVisible(engineDialog, 'owner engine stop dialog');
    const engineDialogText = await engineDialog.innerText();
    await shot(page, 'u14-owner-engine-stop-dialog-1366x768.png');
    await engineDialog.getByRole('button', { name: 'Отмена' }).click();
    await waitHidden(engineDialog, 'engine dialog closed');
    check(engineDialogText.includes('Другие станции не затрагиваются'), 'engine dialog explains scope');
    await setUser('username=ops&role=admin&can_create=0&stations=vanilla-dream');
    await page.reload();
    await waitVisible(page.locator('.np-hero__title'), 'admin playerbar');
    const adminPb = {
      ownerEngine: await page.locator('.pb-engine').count(),
      ownerEngineTestId: await page.locator('[data-testid="owner-engine-block"]').count(),
      airText: await page.locator('.pb-air').innerText(),
      airButtons: await page.locator('.pb-air button').count(),
      localControls: await page.locator('.pb-local .icon-btn').count(),
      barRect: await rect(page, '.player-bar'),
      errors,
    };
    await shot(page, 'visual-playerbar-admin-1366x768.png');
    check(adminPb.ownerEngine === 0 && adminPb.airButtons === 0 && adminPb.localControls > 0, 'admin playerbar');
    await setUser('username=owner&role=owner');
    // sidebar sections/playlists
    await page.reload();
    await waitVisible(page.locator('.np-hero__title'), 'overview sidebar');
    const sidebar = {
      navCount: await page.locator('.nav--desktop .nav__item').count(),
      navTexts: await page.locator('.nav--desktop .nav__item').allInnerTexts(),
      playlistSystemLabels: await page.locator('.sidebar__playlist-system').count(),
    };
    check(sidebar.navCount === 5 && sidebar.playlistSystemLabels === 1, 'sidebar sections/system label');
    // long Cyrillic name, no art (stopped station)
    const longName = 'Очень длинное сиреневое радио с кириллическим названием для проверки переносов и эллипсиса';
    const extra = await api.get(`/api/mock/station-extra?slug=long-radio&name=${encodeURIComponent(longName)}&description=${encodeURIComponent('Длинное описание станции без обложки и с кириллицей')}`);
    check(extra.ok(), 'create long station');
    await page.goto(`${BASE}/admin/stations/long-radio`);
    await waitFn(async () => (await page.locator('.np-hero__title').innerText().catch(() => '')).includes('Эфир остановлен'), 8000, 'long station stopped');
    const long1366 = { overflow: await overflow(page), cover: await rect(page, '.np-hero__cover'), fallbackLogo: await page.locator('.cover__station-logo').count(), title: await page.locator('.np-hero__title').innerText(), stationSelectorText: await page.locator('.station-selector__name').innerText(), stationSelectorTitle: await page.locator('.station-selector__name').getAttribute('title') };
    await shot(page, 'visual-long-name-no-art-1366x768.png');
    await page.setViewportSize({ width: 390, height: 844 });
    await page.reload();
    await waitFn(async () => (await page.locator('.np-hero__title').innerText().catch(() => '')).includes('Эфир остановлен'), 8000, 'long station mobile');
    const long390 = { overflow: await overflow(page), cover: await rect(page, '.np-hero__cover'), fallbackLogo: await page.locator('.cover__station-logo').count() };
    await shot(page, 'visual-long-name-no-art-390x844.png');
    check(long1366.overflow.docOverflow <= 1 && long1366.overflow.bad.length === 0, 'long 1366 overflow');
    check(long390.overflow.docOverflow <= 1 && long390.overflow.bad.length === 0, 'long 390 overflow');
    check(long1366.cover.width >= 288 && long1366.fallbackLogo > 0, 'long fallback 288');
    check(Boolean(long1366.stationSelectorTitle), 'long station selector title attr');
    check(errors.length === 0, `playerbar/long errors: ${errors.join('|')}`);
    results.playerbar = { owner: ownerPb, admin: adminPb, engineDialogText };
    results.long_name = { longName, long1366, long390, sidebar, checks: { noOverflow: true, fallback288: true, cyrillicEllipsisWithTitle: true } };
  } finally { await context.close(); }
}

// ---------------------------------------------------------------------------
// 8. Mobile/motion/touch targets (including first-broadcast link)
// ---------------------------------------------------------------------------
await reset();
{
  const { context, page, errors } = await newPage({ width: 390, height: 844 });
  try {
    await page.emulateMedia({ reducedMotion: 'reduce' });
    await page.goto(`${BASE}/admin/stations/vanilla-dream`);
    await waitVisible(page.locator('.np-hero__title'), 'mobile overview');
    const duration = await page.locator('.queue-row__actions .icon-btn').first().evaluate((e) => getComputedStyle(e).transitionDuration);
    const actionBox = await page.locator('.queue-row__actions .icon-btn').first().boundingBox();
    const navLabels = await page.locator('.nav--mobile .nav__item > span').evaluateAll((nodes) => nodes.map((n) => ({ text: n.textContent ?? '', clipped: n.scrollWidth > n.clientWidth + 1 })));
    const ov = await overflow(page);
    await page.goto(`${BASE}/admin/stations/vanilla-dream/settings`);
    await waitVisible(page.locator('.settings-panel--about'), 'mobile settings');
    const tabs = page.getByRole('tablist', { name: 'Настройки' });
    const fit = await tabs.evaluate((el) => ({ scrollWidth: el.scrollWidth, clientWidth: el.clientWidth, right: el.getBoundingClientRect().right }));
    const fit320 = await (async () => { await page.setViewportSize({ width: 320, height: 568 }); await page.reload(); await waitVisible(page.locator('.settings-panel--about'), 'settings 320'); return tabs.evaluate((el) => ({ scrollWidth: el.scrollWidth, clientWidth: el.clientWidth, right: el.getBoundingClientRect().right })); })();
    const ovSettings320 = await overflow(page);
    check(parseFloat(duration) <= 0.001 && actionBox.width >= 34 && actionBox.height >= 34, 'reduced motion + touch');
    check(navLabels.length === 5 && navLabels.every((l) => !l.clipped), 'mobile nav labels');
    check(ov.docOverflow <= 1 && ov.bad.length === 0 && ovSettings320.docOverflow <= 1 && ovSettings320.bad.length === 0, 'mobile overflow');
    check(fit320.right <= 320 && fit320.scrollWidth <= fit320.clientWidth + 1, 'tabs fit 320');
    results.mobile_touch_motion = { reducedMotionDuration: duration, touchActionBox: actionBox, navLabels, overflow390: ov, settingsTabsFit390: fit, settingsTabsFit320: fit320, settingsOverflow320: ovSettings320, errors, checks: { reducedMotion: true, touch: true, navLabels: true, noOverflow: true, tabsFit320: true } };
    check(errors.length === 0, `mobile errors: ${errors.join('|')}`);
  } finally { await context.close(); }

  // first-broadcast link desktop >=24 and coarse touch >=44
  await reset();
  await api.get('/api/mock/empty-stations');
  const desk = await newPage({ width: 1366, height: 768 }, { hasTouch: false });
  try {
    await desk.page.goto(`${BASE}/admin/all-stations`);
    await waitVisible(desk.page.getByRole('heading', { name: 'Все станции' }), 'desktop empty link');
    const link = desk.page.getByRole('button', { name: 'Первый запуск' });
    await waitVisible(link, 'desktop resume link');
    const dBox = await link.boundingBox();
    const created = await api.post('/api/admin/stations', { headers: COOKIE, data: { name: 'Пустое радио', slug: 'link-radio' } });
    check(created.status() === 201, 'create link-radio');
    await desk.page.goto(`${BASE}/admin/stations/link-radio/library`);
    await waitVisible(desk.page.locator('.library-empty .state__title'), 'desktop library empty');
    const libLink = desk.page.getByRole('button', { name: 'Первый запуск' });
    await waitVisible(libLink, 'desktop library resume link');
    const lBox = await libLink.boundingBox();
    check(dBox.width >= 24 && dBox.height >= 24 && lBox.width >= 24 && lBox.height >= 24, `desktop resume target ${dBox.width}x${dBox.height} / ${lBox.width}x${lBox.height}`);
    results.mobile_touch_motion.firstLaunchTargetDesktop = { allStations: dBox, library: lBox };
  } finally { await desk.context.close(); }

  await reset();
  await api.get('/api/mock/empty-stations');
  const coarse = await newPage({ width: 390, height: 844 }, { hasTouch: true, isMobile: true });
  try {
    await coarse.page.goto(`${BASE}/admin/all-stations`);
    await waitVisible(coarse.page.getByRole('heading', { name: 'Все станции' }), 'coarse empty');
    const link = coarse.page.getByRole('button', { name: 'Первый запуск' });
    await waitVisible(link, 'coarse resume link');
    const cBox = await link.boundingBox();
    await shot(coarse.page, 'visual-onboarding-empty-coarse-390x844.png');
    check(cBox.width >= 44 && cBox.height >= 44, `coarse resume target ${cBox.width}x${cBox.height}`);
    results.mobile_touch_motion.firstLaunchTargetCoarse = { allStations: cBox };
    check(coarse.errors.length === 0, `coarse errors: ${coarse.errors.join('|')}`);
  } finally { await coarse.context.close(); }
}

// ---------------------------------------------------------------------------
// 9. Public primary/DetailsSheet contrast + About facts (USABILITY-14 smoke)
// ---------------------------------------------------------------------------
await reset();
{
  const { context, page, errors } = await newPage({ width: 1366, height: 768 });
  try {
    await page.goto(`${BASE}/`);
    await waitVisible(page.locator('.public-hero__title'), 'public hero');
    const topText = await page.locator('.public__top').innerText().catch(() => '');
    check(!/резерв/i.test(topText), `public top no reserve label: ${topText}`);
    await page.getByRole('button', { name: 'Открыть подробности' }).click();
    await sleep(450);
    await page.getByRole('tab', { name: 'Ссылки' }).click();
    await waitVisible(page.locator('.player-sheet .link-row--primary').first(), 'public details primary link');
    const pubPrimary = page.locator('.player-sheet .link-row--primary').first();
    const publicHintCount = await pubPrimary.locator('.link-row__hint').count();
    const pubLabel = await contrast(page, '.player-sheet .link-row--primary .link-row__label');
    const pubUrl = await contrast(page, '.player-sheet .link-row--primary .link-row__url');
    const pubHint = publicHintCount ? await contrast(page, '.player-sheet .link-row--primary .link-row__hint') : null;
    await shot(page, 'visual-public-details-links-1366x768.png');
    check(publicHintCount === 0, 'public DetailsSheet primary renders no hint');
    check(pubLabel && pubLabel.ratio >= 4.5 && pubUrl && pubUrl.ratio >= 4.5, `public primary label/url contrast ${JSON.stringify({ pubLabel, pubUrl })}`);
    await page.getByRole('tab', { name: 'О станции' }).click();
    await waitVisible(page.locator('.station-about'), 'public about');
    const aboutText = await page.locator('.station-about').innerText();
    const aboutAttrs = await page.locator('.station-about').evaluate((el) => ({
      metadataOrigin: el.getAttribute('data-metadata-origin'),
      metadataRole: el.getAttribute('data-metadata-origin-role'),
      audioOrigin: el.getAttribute('data-audio-origin'),
      audioRole: el.getAttribute('data-audio-origin-role'),
      lastWorkingOrigin: el.getAttribute('data-last-working-origin'),
    }));
    await shot(page, 'visual-public-about-1366x768.png');
    results.public = {
      topText, publicHintCount, pubLabel, pubUrl, pubHint, aboutText: aboutText.slice(0, 600), aboutAttrs,
      checks: { topNoReserve: true, primaryHintAbsent: true, publicLabelAA: pubLabel.ratio >= 4.5, publicUrlAA: pubUrl.ratio >= 4.5 },
    };
    check(errors.length === 0, `public errors: ${errors.join('|')}`);
  } finally { await context.close(); }
}

// 10. USABILITY-14 smoke: start/stop, owner platform global restart, admin, public
await reset();
{
  const { context, page, errors } = await newPage({ width: 1366, height: 768 });
  try {
    await page.goto(`${BASE}/admin/stations/vanilla-dream`);
    await waitVisible(page.locator('.np-hero__title'), 'u14 overview');
    const main = page.getByTestId('broadcast-main-action');
    const stopColors = await main.evaluate((e) => { const s = getComputedStyle(e); return { bg: s.backgroundColor, color: s.color, text: e.textContent.trim() }; });
    const stopContrast = await contrast(page, '[data-testid="broadcast-main-action"]');
    await shot(page, 'u14-overview-owner-on-air-1366x768.png');
    await api.get('/api/mock/station?desired=stopped');
    await page.reload();
    await waitFn(async () => (await main.innerText()).includes('Запустить эфир'), 10000, 'stopped start');
    const startColors = await main.evaluate((e) => { const s = getComputedStyle(e); return { bg: s.backgroundColor, color: s.color, text: e.textContent.trim() }; });
    const startContrast = await contrast(page, '[data-testid="broadcast-main-action"]');
    await shot(page, 'u14-overview-owner-stopped-1366x768.png');
    check(stopColors.bg === 'rgb(196, 61, 73)' && startColors.bg === 'rgb(31, 127, 78)', 'bright stop/start colors');
    check(stopContrast.ratio >= 4.5 && startContrast.ratio >= 4.5, 'broadcast contrast');
    // owner platform services + global restart dialog
    await page.goto(`${BASE}/admin/settings/platform`);
    await waitVisible(page.getByRole('heading', { name: 'Настройки', exact: true }), 'platform settings');
    const servicesCard = page.locator('.settings-panel').filter({ hasText: 'Общие службы' });
    await waitVisible(servicesCard, 'services card');
    const restartBtn = servicesCard.getByRole('button', { name: 'Перезапустить радиоплатформу' });
    await waitVisible(restartBtn, 'global restart button');
    await restartBtn.click();
    const restartDialog = page.getByRole('dialog', { name: 'Перезапустить радиоплатформу?' });
    await waitVisible(restartDialog, 'global restart dialog');
    const confirm = restartDialog.getByRole('button', { name: 'Перезапустить всю радиоплатформу' });
    await waitVisible(confirm, 'global restart confirm');
    await shot(page, 'u14-platform-global-restart-dialog-1366x768.png');
    const cancel = restartDialog.getByRole('button', { name: 'Отмена' });
    if (await cancel.count()) await cancel.first().click(); else await page.keyboard.press('Escape');
    await waitHidden(restartDialog, 'restart dialog closed');
    await shot(page, 'u14-platform-services-1366x768.png');
    // admin overview no engine
    await reset();
    await setUser('username=ops&role=admin&can_create=0&stations=vanilla-dream');
    await page.goto(`${BASE}/admin/stations/vanilla-dream`);
    await waitVisible(page.locator('.np-hero__title'), 'admin overview');
    const adminEngine = await page.locator('.pb-engine').count();
    await shot(page, 'u14-overview-admin-1366x768.png');
    check(adminEngine === 0, 'admin no engine');
    results.usability14_smoke = {
      broadcastButtons: { stopColors, startColors, stopContrast, startContrast },
      ownerEngineDialogScopeVerified: true,
      ownerPlatformGlobalRestartDialog: true,
      adminOverviewEngine: adminEngine,
      publicDetailsPrimaryAA: results.public.pubLabel?.ratio >= 4.5 && results.public.pubUrl?.ratio >= 4.5,
      checks: { stopRed: stopColors.bg === 'rgb(196, 61, 73)', startGreen: startColors.bg === 'rgb(31, 127, 78)', contrastAA: stopContrast.ratio >= 4.5 && startContrast.ratio >= 4.5, adminNoOwnerEngine: adminEngine === 0, publicPrimaryAA: results.public.pubLabel?.ratio >= 4.5 && results.public.pubUrl?.ratio >= 4.5 },
    };
    check(errors.length === 0, `u14 smoke errors: ${errors.join('|')}`);
  } finally { await context.close(); }
}

// ---------------------------------------------------------------------------
// Before/after comparison
// ---------------------------------------------------------------------------
{
  const beforeKey = baseline.viewports?.overview_1366x768;
  const beforeTopGapSettings = (() => {
    const s = baseline.settings?.settings_owner_1920x1080;
    if (!s?.panels) return null;
    return Math.round((s.panels[1].rect.y - s.panels[0].rect.y) * 100) / 100;
  })();
  const afterTopGapSettings = results.settings?.settings_1920x1080 ? Math.round((results.settings.settings_1920x1080.broadcast.top - results.settings.settings_1920x1080.about.top) * 100) / 100 : null;
  const beforeQueueLinkTop = (() => {
    const q = beforeKey?.rects?.queuePanel ?? beforeKey?.queuePanel;
    const l = beforeKey?.rects?.linksPanel ?? beforeKey?.linksPanel;
    return q && l ? Math.round((l.y - q.y) * 100) / 100 : null;
  })();
  const afterQueueLinkTop = results.overview?.desktop_1366 ? Math.round((results.overview.desktop_1366.linksPanel.top - results.overview.desktop_1366.queuePanel.top) * 100) / 100 : null;
  results.before_after_comparison = {
    cover_1920: { before: results.overview.overview_1920x1080.baselineCover, after: { width: results.overview.overview_1920x1080.cover.width, height: results.overview.overview_1920x1080.cover.height } },
    cover_1366: { before: results.overview.overview_1366x768.baselineCover, after: { width: results.overview.overview_1366x768.cover.width, height: results.overview.overview_1366x768.cover.height } },
    cover_mobile_390: { before: results.overview.overview_390x844.baselineCover, after: { width: results.overview.overview_390x844.cover.width, height: results.overview.overview_390x844.cover.height } },
    cover_mobile_320: { before: results.overview.overview_320x568.baselineCover, after: { width: results.overview.overview_320x568.cover.width, height: results.overview.overview_320x568.cover.height } },
    cover_landscape: { before: results.overview.overview_844x390_landscape.baselineCover, after: { width: results.overview.overview_844x390_landscape.cover.width, height: results.overview.overview_844x390_landscape.cover.height } },
    cover_zoom200: { before: results.overview.overview_zoom200_683x384_dpr2.baselineCover, after: { width: results.overview.overview_zoom200_683x384_dpr2.cover.width, height: results.overview.overview_zoom200_683x384_dpr2.cover.height } },
    settings_card_top_delta_1920: { before: beforeTopGapSettings, after: afterTopGapSettings },
    queue_links_top_delta_1366: { before: beforeQueueLinkTop, after: afterQueueLinkTop },
    queue_ratio_1366: results.overview.desktop_1366.queueRatio,
    library_bulk_shift: results.library.tracks.shift,
    primary_link_hint_contrast: { before: 3.63, after: results.contrast.desktop_1366.primaryHint?.ratio, afterMobile390: results.contrast.mobile_390.primaryHint?.ratio },
    mobile_overflow: {
      '390_overview': results.overview.overview_390x844.overflow.docOverflow,
      '320_overview': results.overview.overview_320x568.overflow.docOverflow,
      '390_settings': results.settings.settings_390x844.overflow.docOverflow,
      '320_settings': results.settings.settings_320x568.overflow.docOverflow,
      'zoom200_overview': results.overview.overview_zoom200_683x384_dpr2.overflow.docOverflow,
      '390_schedule_disabled_rules': results.schedule.mobileDisabledRules.overflow.docOverflow,
    },
  };
}

results.finished_at = new Date().toISOString();
results.status = results.errors.length === 0 ? 'pass' : 'fail';
fs.writeFileSync(path.join(OUT, 'visual-results.json'), JSON.stringify(results, null, 2));
await api.dispose();
await browser.close();
console.log(`VISUAL RESULT: ${results.status}`);
