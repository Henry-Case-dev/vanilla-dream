import { chromium, request as pwRequest } from '/scratch/vdr-o15-render/frontend/node_modules/playwright/index.mjs';
import fs from 'node:fs';
import path from 'node:path';
const local = 'http://127.0.0.1:4201';
const OUT = '/scratch/vdr-o15-render/tests/evidence/onboarding15-render-final2';
const SHOTS = path.join(OUT, 'shots');
const primary = 'https://radio.example';
const reserve = 'https://reserve.example';
const results = { candidate: '293c22848efa55a2edd9e28e9d6ec6a35bdf5d58', started_at: new Date().toISOString(), checks: {}, errors: [] };
const api = await pwRequest.newContext({ baseURL: local });
await api.get('/api/mock/reset');
await api.get('/api/mock/origins');
const browser = await chromium.launch({ executablePath: '/usr/bin/chromium', args: ['--no-sandbox'] });
const context = await browser.newContext({ viewport: { width: 1366, height: 768 } });
await context.addCookies([{ name: 'mock_session', value: '1', url: local }]);
const page = await context.newPage();
const errors = [];
page.on('pageerror', (e) => errors.push(`pageerror: ${e.message}`));
page.on('console', (m) => { if (m.type() === 'error' && !m.text().includes('Failed to load resource')) errors.push(`console: ${m.text()}`); });
async function proxyRouteToMock(route, host, corsOrigin) {
  const request = route.request();
  const url = new URL(request.url());
  const response = await context.request.get(`${local}${url.pathname}${url.search}`, { headers: { 'x-forwarded-host': host } });
  const headers = { ...response.headers() };
  for (const key of ['content-encoding', 'transfer-encoding', 'connection', 'keep-alive', 'content-length']) delete headers[key];
  const origin = corsOrigin ?? request.headers()['origin'];
  if (origin) { headers['access-control-allow-origin'] = origin; headers.vary = 'Origin'; }
  await route.fulfill({ status: response.status(), headers, body: await response.body() });
}
await page.route('**/*', async (route) => {
  const url = new URL(route.request().url());
  if (url.pathname.endsWith('/events')) { await route.fulfill({ status: 200, contentType: 'text/event-stream', body: ': connected\n\n' }); return; }
  if (url.origin === primary) { await proxyRouteToMock(route, 'radio.example'); return; }
  if (url.origin === reserve) { await proxyRouteToMock(route, 'reserve.example', primary); return; }
  await route.abort('failed');
});
async function contrast(sel) {
  return page.evaluate((s) => {
    const el = document.querySelector(s); if (!el) return null;
    const parse = (c) => { const m = c.match(/rgba?\((\d+),\s*(\d+),\s*(\d+)(?:,\s*([\d.]+))?\)/); return m ? { r: +m[1], g: +m[2], b: +m[3], a: m[4] === undefined ? 1 : +m[4] } : null; };
    const lum = ({ r, g, b }) => { const f = (v) => { v /= 255; return v <= 0.03928 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4; }; return 0.2126 * f(r) + 0.7152 * f(g) + 0.0722 * f(b); };
    const st = getComputedStyle(el); const fg = parse(st.color);
    const layers = []; let node = el;
    while (node) { const c = parse(getComputedStyle(node).backgroundColor); if (c && c.a > 0.01) { layers.push(c); if (c.a >= 0.99) break; } node = node.parentElement; }
    let base = { r: 16, g: 16, b: 22 };
    for (let i = layers.length - 1; i >= 0; i -= 1) { const c = layers[i]; base = { r: c.r * c.a + base.r * (1 - c.a), g: c.g * c.a + base.g * (1 - c.a), b: c.b * c.a + base.b * (1 - c.a) }; }
    const L1 = lum(fg), L2 = lum(base); const ratio = (Math.max(L1, L2) + 0.05) / (Math.min(L1, L2) + 0.05);
    return { color: st.color, background: `rgb(${Math.round(base.r)}, ${Math.round(base.g)}, ${Math.round(base.b)})`, ratio: Math.round(ratio * 100) / 100, fontSize: st.fontSize };
  }, sel);
}
function check(cond, msg) { if (!cond) throw new Error(`CHECK FAILED: ${msg}`); }
try {
  await page.goto(`${primary}/`);
  await page.locator('.public-hero__title').waitFor({ state: 'visible' });
  await page.waitForTimeout(300);
  const topText = await page.locator('.public__top').innerText();
  const attrs = await page.locator('.public').evaluate((e) => ({ metadataOrigin: e.getAttribute('data-metadata-origin'), metadataRole: e.getAttribute('data-metadata-origin-role'), audioOrigin: e.getAttribute('data-audio-origin'), audioRole: e.getAttribute('data-audio-origin-role'), lastWorkingOrigin: e.getAttribute('data-last-working-origin') }));
  check(!/резерв/i.test(topText), 'top header has no reserve label');
  check(attrs.metadataOrigin === primary && attrs.metadataRole === 'primary', `primary metadata origin/role ${JSON.stringify(attrs)}`);
  check(await page.locator('.public-connection-note').count() === 0, 'no connection note on healthy primary');
  await page.getByRole('button', { name: 'Открыть подробности' }).click();
  await page.waitForTimeout(420);
  await page.getByRole('tab', { name: 'Ссылки' }).click();
  await page.locator('.player-sheet .link-row--primary').first().waitFor({ state: 'visible' });
  const linksText = await page.locator('.player-sheet').innerText();
  check(!linksText.includes('Подключено через резервный адрес'), 'links no false reserve connection');
  const primaryGroup = page.locator('.player-sheet [data-origin-role="primary"]').first();
  check(await primaryGroup.count() === 1, 'primary group present');
  const groupAttrs = await primaryGroup.evaluate((e) => ({ role: e.getAttribute('data-origin-role'), current: e.getAttribute('data-current-connection'), text: e.innerText }));
  check(groupAttrs.current === 'true' && groupAttrs.text.includes('radio.example'), `primary group current ${JSON.stringify(groupAttrs)}`);
  const reserveGroup = page.locator('.player-sheet [data-origin-role="reserve"]').first();
  const reserveCurrent = reserveGroup.count() ? await reserveGroup.getAttribute('data-current-connection') : null;
  check(reserveCurrent !== 'true', 'reserve not marked current');
  const hintCount = await page.locator('.player-sheet .link-row--primary .link-row__hint').count();
  const labelContrast = await contrast('.player-sheet .link-row--primary .link-row__label');
  const urlContrast = await contrast('.player-sheet .link-row--primary .link-row__url');
  check(hintCount === 0, 'primary hint absent on public DetailsSheet');
  check(labelContrast.ratio >= 4.5 && urlContrast.ratio >= 4.5, `public contrast ${JSON.stringify({ labelContrast, urlContrast })}`);
  await page.screenshot({ path: path.join(SHOTS, 'visual-public-origins-links-1366x768.png') });
  await page.getByRole('tab', { name: 'О станции' }).click();
  await page.locator('.station-about').waitFor({ state: 'visible' });
  await page.waitForTimeout(250);
  const about = page.locator('.station-about');
  const aboutAttrs = await about.evaluate((e) => ({ metadataOrigin: e.getAttribute('data-metadata-origin'), metadataRole: e.getAttribute('data-metadata-origin-role'), audioOrigin: e.getAttribute('data-audio-origin'), audioRole: e.getAttribute('data-audio-origin-role'), lastWorkingOrigin: e.getAttribute('data-last-working-origin') }));
  const facts = await about.locator('[data-origin-kind]').evaluateAll((els) => els.map((x) => ({ kind: x.getAttribute('data-origin-kind'), role: x.getAttribute('data-origin-role'), text: x.innerText })));
  const aboutText = await about.innerText();
  check(aboutAttrs.metadataRole === 'primary' && aboutAttrs.metadataOrigin === primary, `about metadata role ${JSON.stringify(aboutAttrs)}`);
  check(facts.some((f) => f.kind === 'metadata' && f.role === 'primary' && f.text.includes('radio.example') && /основной/i.test(f.text)), `about fact ${JSON.stringify(facts)}`);
  const reserveInAbout = await about.locator('[data-origin-role="reserve"]').evaluateAll((els) => els.map((e) => ({ tag: e.tagName, cls: String(e.className).slice(0, 80), html: e.outerHTML.slice(0, 300) })));
  results.debug = { aboutAttrs, facts, aboutText: aboutText.slice(0, 500), reserveInAbout };
  check(reserveInAbout.length === 0, `about no reserve row: ${JSON.stringify(reserveInAbout)}`);
  check(!/резерв/i.test(aboutText), 'about no reserve claim');
  await page.screenshot({ path: path.join(SHOTS, 'visual-public-origins-about-1366x768.png') });
  check(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth), 'no horizontal overflow');
  const overflow = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
  results.checks = { topNoReserve: true, metadataPrimary: attrs, groupAttrs, reserveCurrent, hintCount, labelContrast, urlContrast, aboutAttrs, facts, aboutNoReserve: true, overflow };
  results.status = 'pass';
  results.errors = errors;
  check(errors.length === 0, `unexpected errors: ${errors.join(' | ')}`);
  console.log('[PASS] public origins primary smoke', JSON.stringify({ labelContrast: labelContrast.ratio, urlContrast: urlContrast.ratio, overflow }));
} catch (e) {
  results.status = 'fail'; results.error = String(e?.message ?? e); results.errors = errors;
  console.error('[FAIL]', results.error);
} finally {
  results.finished_at = new Date().toISOString();
  fs.writeFileSync(path.join(OUT, 'public-origins-results.json'), JSON.stringify(results, null, 2));
  await context.close(); await browser.close(); await api.dispose();
  process.exit(results.status === 'pass' ? 0 : 1);
}
