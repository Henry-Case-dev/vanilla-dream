import { chromium, expect } from '@playwright/test';
import fs from 'node:fs';
const BASE = 'http://127.0.0.1:4399';
const EVIDENCE = '/scratch/vdr-p16-render/tests/evidence/polish-16/render-final-3';
const COOKIE = { cookie: 'mock_session=1' };
async function api(path, opt = {}) {
  const res = await fetch(`${BASE}${path}`, {
    method: opt.method || 'GET',
    headers: { ...COOKIE, ...(opt.body ? { 'content-type': 'application/json' } : {}) },
    body: opt.body ? JSON.stringify(opt.body) : undefined,
  });
  const text = await res.text();
  let json = null; try { json = JSON.parse(text); } catch { /* ignore */ }
  if (!res.ok) throw new Error(`API ${path} ${res.status} ${text.slice(0, 200)}`);
  return json;
}
await api('/api/mock/reset');
await api('/api/mock/set-user?username=owner&role=owner');
await api('/api/mock/station?desired=playing&status=error&reason=engine_sync_failed&bump=1');
await api('/api/mock/operation?kind=start&phase=unknown&id=op_verify_unknown&bump=1');
const apiState = await api('/api/admin/station/state');
const summary = (await api('/api/admin/stations')).stations.find((s) => s.slug === 'vanilla-dream');
const pubApi = (await api('/api/public/stations/vanilla-dream/now-playing')).station;
if (apiState.status !== 'starting' || apiState.reason !== 'recovering' || apiState.active_operation?.phase !== 'unknown') throw new Error(`state api mismatch ${JSON.stringify(apiState)}`);
if (summary.status !== 'starting' || summary.reason !== 'recovering') throw new Error(`summary mismatch ${JSON.stringify(summary)}`);
if (pubApi.status !== 'starting' || pubApi.reason !== 'recovering') throw new Error(`public api mismatch ${JSON.stringify(pubApi)}`);
const browser = await chromium.launch({ headless: true, args: ['--no-sandbox'] });
const ctx = await browser.newContext({ baseURL: BASE, viewport: { width: 1366, height: 768 } });
await ctx.addCookies([{ name: 'mock_session', value: '1', url: BASE }]);
const page = await ctx.newPage();
page.setDefaultTimeout(15000);
const errors = [];
page.on('pageerror', (e) => errors.push(`pageerror: ${e.message}`));
page.on('console', (m) => { if (m.type() === 'error' && !m.text().includes('Failed to load resource')) errors.push(`console: ${m.text()}`); });
await page.goto('/admin/stations/vanilla-dream');
await page.evaluate(() => {
  localStorage.setItem('vd.onboarding.v1:station:acc_owner:st_vanilladream', JSON.stringify({ status: 'active' }));
  localStorage.setItem('vd.onboarding.v1:account:acc_owner', JSON.stringify({ status: 'active' }));
});
await page.reload();
await expect(page.locator('[data-broadcast-kind]')).toHaveAttribute('data-broadcast-kind', 'starting');
await expect(page.locator('.page-header__status .status-pill')).toContainText('Эфир восстанавливается');
await expect(page.locator('.np-hero__title')).toContainText('Эфир восстанавливается');
await expect(page.locator('.np-hero .eyebrow')).toContainText('Восстановление эфира');
await expect(page.locator('.np-hero .chip')).toContainText('Восстановление');
await expect(page.locator('[data-testid="broadcast-main-action"]')).toHaveText('Восстанавливается…');
await expect(page.locator('[data-testid="broadcast-main-action"]')).toBeDisabled();
await expect(page.locator('.pb-air__text')).toContainText('Восстановление');
const onboarding = page.locator('.first-broadcast');
await expect(onboarding).toContainText('Эфир восстанавливается…');
await expect(onboarding).not.toContainText('Состояние эфира уточняется');
await expect(onboarding).not.toContainText('Ваше радио в эфире');
await expect(onboarding).not.toContainText('Не удалось запустить эфир');
await expect(page.locator('.broadcast-action__error')).toHaveCount(0);
await expect(page.locator('.np-hero__error')).toHaveCount(0);
await expect(page.locator('.toast--error')).toHaveCount(0);
const overview1366 = await page.evaluate(() => ({
  pill: document.querySelector('.page-header__status .status-pill')?.innerText,
  hero: document.querySelector('.np-hero__title')?.innerText,
  eyebrow: document.querySelector('.np-hero .eyebrow')?.innerText,
  chip: document.querySelector('.np-hero .chip')?.innerText,
  kind: document.querySelector('[data-broadcast-kind]')?.getAttribute('data-broadcast-kind'),
  main: document.querySelector('[data-testid="broadcast-main-action"]')?.innerText,
  mainDisabled: document.querySelector('[data-testid="broadcast-main-action"]')?.disabled,
  playerBarAir: document.querySelector('.pb-air__text')?.innerText,
  onboarding: document.querySelector('.first-broadcast')?.innerText,
  sidebar: document.querySelector('.station-selector')?.innerText,
  overflow: document.documentElement.scrollWidth - window.innerWidth,
}));
await page.screenshot({ path: `${EVIDENCE}/shots/after-unknown-overview-1366.png` });

await page.setViewportSize({ width: 390, height: 844 });
await page.reload();
await expect(page.locator('[data-broadcast-kind]')).toHaveAttribute('data-broadcast-kind', 'starting');
await expect(page.locator('.page-header__status .status-pill')).toContainText('Эфир восстанавливается');
await expect(page.locator('.pb-air__text')).toContainText('Восстановление');
await expect(page.locator('.toast--error')).toHaveCount(0);
await expect(page.locator('.broadcast-action__error')).toHaveCount(0);
const overview390 = await page.evaluate(() => ({
  pill: document.querySelector('.page-header__status .status-pill')?.innerText,
  hero: document.querySelector('.np-hero__title')?.innerText,
  kind: document.querySelector('[data-broadcast-kind]')?.getAttribute('data-broadcast-kind'),
  main: document.querySelector('[data-testid="broadcast-main-action"]')?.innerText,
  playerBarAir: document.querySelector('.pb-air__text')?.innerText,
  onboarding: document.querySelector('.first-broadcast')?.innerText,
  overflow: document.documentElement.scrollWidth - window.innerWidth,
}));
if (overview390.overflow > 1) throw new Error(`390 overflow ${overview390.overflow}`);
await page.screenshot({ path: `${EVIDENCE}/shots/after-unknown-overview-390.png` });
await page.setViewportSize({ width: 1366, height: 768 });

await page.goto('/admin/stations/vanilla-dream/playlists/p1');
await expect(page.locator('.playlist-awaiting-marker')).toContainText('Эфир запускается');
await expect(page.locator('.playlist-error-marker')).toHaveCount(0);
await expect(page.locator('.playlist-action-error')).toHaveCount(0);
await expect(page.locator('[data-testid="playlist-broadcast-main"]')).toHaveText('Восстанавливается…');
await expect(page.locator('[data-testid="playlist-broadcast-main"]')).toBeDisabled();
await expect(page.locator('.pb-air__text')).toContainText('Восстановление');
const playlist = await page.evaluate(() => ({
  marker: document.querySelector('.playlist-awaiting-marker')?.innerText,
  errorMarker: document.querySelector('.playlist-error-marker')?.innerText ?? null,
  main: document.querySelector('[data-testid="playlist-broadcast-main"]')?.innerText,
  mainDisabled: document.querySelector('[data-testid="playlist-broadcast-main"]')?.disabled,
  playerBarAir: document.querySelector('.pb-air__text')?.innerText,
  overflow: document.documentElement.scrollWidth - window.innerWidth,
}));
await page.screenshot({ path: `${EVIDENCE}/shots/after-unknown-playlist-1366.png` });

await page.goto('/admin/all-stations');
await expect(page.locator('.station-row__status').first()).toContainText('Восстановление');
await expect(page.locator('.station-row__status').first()).not.toContainText('Ошибка');
const allStations = await page.evaluate(() => ({
  row: document.querySelector('.station-row__status')?.innerText,
  title: document.querySelector('.station-row__status')?.getAttribute('title'),
  overflow: document.documentElement.scrollWidth - window.innerWidth,
}));
await page.screenshot({ path: `${EVIDENCE}/shots/after-unknown-allstations-1366.png` });

await page.goto('/vanilla-dream/');
await expect(page.locator('.public .status-pill')).toContainText('Эфир запускается');
await expect(page.locator('.public')).not.toContainText('Эфир временно недоступен');
const publicText = await page.locator('body').innerText();
if (publicText.includes('op_verify_unknown') || publicText.includes('engine_sync_failed') || publicText.includes('err_ind')) throw new Error('public leaked internal operation/error');
const publicView = await page.evaluate(() => ({
  pill: document.querySelector('.public .status-pill')?.innerText,
  overflow: document.documentElement.scrollWidth - window.innerWidth,
}));
await page.screenshot({ path: `${EVIDENCE}/shots/after-unknown-public-1366.png` });
const after = await api('/api/admin/station/state');
if (after.status !== 'starting' || after.reason !== 'recovering' || after.active_operation?.phase !== 'unknown') throw new Error(`snapshot left non-final ${JSON.stringify({ s: after.status, r: after.reason, p: after.active_operation?.phase })}`);
if (errors.length) throw new Error(`console/page errors: ${errors.join('; ')}`);
const out = {
  candidate: 'e021b1532c1179862453929609ddd619efdf42c9',
  version: '2.1.4',
  scenario: 'active server operation phase=unknown, desired=playing, status=starting/reason=recovering',
  api: {
    state: { status: apiState.status, reason: apiState.reason, active_phase: apiState.active_operation.phase, active_id: apiState.active_operation.operation_id, state_revision: apiState.state_revision },
    summary: { status: summary.status, reason: summary.reason },
    public: { status: pubApi.status, reason: pubApi.reason },
  },
  ui: { overview1366, overview390, playlist, allStations, public: publicView },
  errors,
  verdict: 'CONSISTENT_NON_FINAL_ACTIVE_UNKNOWN',
};
fs.writeFileSync(`${EVIDENCE}/active-unknown-verify.json`, JSON.stringify(out, null, 2) + '\n');
console.log(JSON.stringify(out, null, 2));
await browser.close();
