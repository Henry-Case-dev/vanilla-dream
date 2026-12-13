// Browser half of dns_failover_origins.py. Only the private child runs this.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const http = require('node:http');
const https = require('node:https');
const { once } = require('node:events');
const { setTimeout: delay } = require('node:timers/promises');
const { chromium, expect } = require('../../frontend/node_modules/@playwright/test');
const [port, primary, reserve, extra, shots] = process.argv.slice(2);
const hosts = [primary, reserve, extra];
const origin = host => `https://${host}`;
const file = name => fs.readFileSync(path.join(process.env.HOME, name));
const calls = [], streams = [], active = new Set(), faults = new Map();
let holdHistory, audio = file('music/Alpha.mp3');

function stream(host, res) {
  streams.push({host, time: Date.now()});
  if (faults.get(host) === 'error') return res.writeHead(503).end();
  res.writeHead(200, {'Content-Type': 'audio/mpeg', 'Cache-Control': 'no-store'});
  res.flushHeaders();
  active.add(res);
  let offset = 0;
  const timer = setInterval(() => {
    if (faults.get(host) === 'stall' || res.writableNeedDrain) return;
    if (faults.get(host) === 'error') return res.destroy();
    res.write(audio.subarray(offset, offset + 1600));
    offset = (offset + 1600 >= audio.length) ? 0 : offset + 1600;
  }, 100);
  res.on('close', () => { clearInterval(timer); active.delete(res); });
}

function serve(req, res) {
  const host = req.headers.host;
  if (!hosts.includes(host) || req.socket.servername !== host) return res.writeHead(421).end();
  const route = req.url.split('?')[0];
  calls.push({host, route, method: req.method, cookie: Boolean(req.headers.cookie)});
  if (route === '/radio.mp3') return stream(host, res);
  if (route.startsWith('/api/') || ['/radio.m3u', '/radio.pls'].includes(route)) {
    // Forward original Host, Origin, cookies and response headers. Stream SSE immediately.
    const upstream = http.request({host:'127.0.0.1', port, path:req.url, method:req.method,
      headers:req.headers}, response => {
      const send = () => {
        if (!res.destroyed) response.pipe(res.writeHead(response.statusCode, response.headers));
      };
      if (holdHistory && host === primary && route === '/api/public/history') {
        holdHistory.push(send);
      } else send();
    });
    upstream.on('error', () => res.destroy());
    res.on('close', () => upstream.destroy());
    req.pipe(upstream);
    return;
  }
  const asset = /^\/(assets\/[\w.-]+|favicon.svg)$/.test(route) ? route : '/index.html';
  const mime = {'.html':'text/html', '.css':'text/css', '.js':'text/javascript',
    '.woff2':'font/woff2', '.svg':'image/svg+xml'};
  res.writeHead(200, {'Content-Type':mime[path.extname(asset)]}).end(file('dist' + asset));
}

async function links(page, first, preferred, admin = false) {
  await page.bringToFront();
  const block = page.locator('.link-groups');
  await expect(block.locator('.link-group__origin')).toHaveText(first);
  await expect(block.locator('.link-group__role')).toHaveText(first === preferred ? 'Основной адрес' : 'Резервный адрес');
  const groups = block.locator('.link-group');
  await expect(groups).toHaveCount(hosts.length);
  for (const detail of await block.locator('details').all()) {
    if (await detail.getAttribute('open') === null) await detail.locator('summary').click();
  }
  for (const host of hosts) {
    const group = host === first ? groups.first() : groups.filter({has:page.getByText(host, {exact:true})});
    const routes = ['/radio.mp3', '/radio.pls', '/radio.m3u'];
    if (admin || host !== preferred) routes.push('/');
    if (admin) routes.push('/api/public/now-playing');
    await expect(group.locator('.link-row')).toHaveCount(routes.length);
    for (const suffix of routes) {
      const url = origin(host) + suffix;
      const row = group.locator('.link-row').filter({has:page.getByText(url, {exact:true})});
      await expect(row.locator('.link-row__url')).toBeVisible();
      await expect(row.locator('a')).toHaveAttribute('href', url);
      await page.evaluate(() => navigator.clipboard.writeText(''));
      await row.locator('button').click();
      await expect.poll(() => page.evaluate(() => navigator.clipboard.readText())).toBe(url);
      if (suffix === '/') {
        const [popup] = await Promise.all([page.waitForEvent('popup'), row.locator('a').click()]);
        await expect(popup).toHaveURL(url);
        await popup.close();
      }
    }
  }
  for (const [width,height] of [[1920,1080],[1366,768],[390,844]]) {
    await page.setViewportSize({width,height});
    assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), `${first} overflow at ${width}px`);
    if (shots) await page.screenshot({path:path.join(shots, `${admin?'admin':'public'}-${first}-${preferred}-${width}.png`), fullPage:true});
  }
  await page.setViewportSize({width:1366,height:768});
}

async function playing(page, host) {
  await page.waitForFunction(base => {
    const a = document.querySelector('audio[data-local-audio]');
    return a && a.currentSrc.split('?')[0] === base + '/radio.mp3' && !a.paused && a.readyState >= 2 && a.currentTime > .4;
  }, origin(host), {timeout:22000});
  await expect.poll(() => active.size).toBe(1);
}

async function exercise(context, password) {
  const page = await context.newPage();
  const button = page.locator('.play-fab');
  const admin = await context.newPage();
  for (const host of [reserve, primary]) {
    const base = origin(host);
    await page.goto(base);
    await expect(page.locator('#now-title')).toHaveText('Alpha');
    await page.waitForFunction(() => document.querySelector('.public-hero img')?.naturalWidth === 96);
    for (const ext of ['m3u','pls']) {
      const [type, text] = await page.evaluate(async ext => {
        const r = await fetch('/radio.' + ext);
        return [r.headers.get('content-type'), await r.text()];
      }, ext);
      assert(type.startsWith(ext === 'm3u' ? 'audio/x-mpegurl' : 'audio/x-scpls'));
      assert.deepEqual(text.trim().split(/\r?\n/).filter(s => /^(File\d+=|https?:)/.test(s)),
        [(ext === 'pls' ? 'File1=' : '') + base + '/radio.mp3']);
    }
    assert.equal((await context.cookies(base)).length, 0);
    await admin.goto(base + '/admin/library');
    await admin.locator('input[type=password]').fill(password);
    await admin.getByRole('button', {name:'Войти'}).click();
    await expect(admin).toHaveURL(base + '/admin/library');
    assert((await context.cookies(base)).some(c => c.domain === host && c.secure && c.httpOnly));
    const denied = await admin.evaluate(async candidate => {
      const response = await fetch('/api/admin/settings', {method:'PUT',
        headers:{'Content-Type':'application/json'}, body:JSON.stringify({public_base_url:candidate})});
      return [response.status, (await response.json()).detail?.code];
    }, origin(extra));
    assert.deepEqual(denied, [403, 'csrf_failed']);
    await admin.goto(base + '/admin');
    await links(admin, host, primary, true);
    await links(page, host, primary);
    console.log('PASS playlists, cover, deep link, login, clipboard and link groups', host);
    const start = streams.length;
    await button.click();
    await playing(page, host);
    assert.deepEqual(streams.slice(start).map(s => s.host), [host]);
    await button.click();
    await expect.poll(() => active.size).toBe(0);
  }
  console.log('PASS normal MP3 playback from each page origin');

  // Isolate a browser policy refusal. All other paths use native play().
  const beforeBlocked = streams.length;
  await page.locator('audio[data-local-audio]').evaluate(a => {
    a.play = () => Promise.reject(new DOMException('Policy refusal', 'NotAllowedError'));
  });
  await button.click();
  await expect(page.locator('.public-hero__controls-title')).toContainText('Нажмите Play');
  await delay(2200);
  assert(streams.slice(beforeBlocked).every(s => s.host === primary));
  assert(streams.length <= beforeBlocked + 1);
  await expect(page.locator('.link-group__origin')).toHaveText(primary);
  await expect(page.locator('audio[data-local-audio]')).toHaveJSProperty('paused', true);
  console.log('PASS simulated autoplay refusal stays local');

  holdHistory = [];
  await page.reload();
  await expect.poll(() => active.size).toBe(0);
  await expect.poll(() => holdHistory.length).toBeGreaterThan(0);
  await page.getByRole('slider').press('ArrowLeft');
  const volume = await page.locator('audio[data-local-audio]').evaluate(a => a.volume);
  assert(volume > 0 && volume < .8);
  const start = streams.length;
  faults.set(primary, 'error');
  await button.click();
  await playing(page, reserve);
  assert.deepEqual(streams.slice(start).map(s => s.host), [primary, reserve]);
  assert.equal(await page.locator('audio[data-local-audio]').evaluate(a => a.volume), volume);
  await expect(page.locator('.link-group__origin')).toHaveText(reserve);
  await expect(page).toHaveURL(origin(primary) + '/');
  const checkpoint = calls.length;
  audio = file('music/Bravo.mp3');
  console.log('NEXT');
  faults.clear();
  await expect(page.locator('#now-title')).toHaveText('Bravo', {timeout:15000});
  await expect(page.locator('.public-history__title').first()).toHaveText('Bravo');
  for (const route of ['/api/public/now-playing','/api/public/history']) {
    assert(calls.slice(checkpoint).some(c => c.host === reserve && c.route === route && !c.cookie));
  }
  holdHistory.forEach(send => send());
  holdHistory = null;
  await delay(500);
  await expect(page.locator('.public-history__title').first()).toHaveText('Bravo');
  await playing(page, reserve);
  assert.equal(streams.length, start + 2);
  console.log('PASS 503 fallback, volume, late history, reserve polling and no failback');
  await button.click();
  await expect.poll(() => active.size).toBe(0);
  faults.set(primary, 'stall');
  await button.click();
  await expect.poll(() => active.size).toBe(1);
  await playing(page, reserve);
  assert.deepEqual(streams.slice(-2).map(s => s.host), [primary, reserve]);
  await button.click();
  await expect.poll(() => active.size).toBe(0);
  for (const host of hosts) faults.set(host, 'error');
  const retry = streams.length;
  await button.click();
  await expect.poll(() => streams.length, {timeout:10000}).toBe(retry + 3);
  const attempts = streams.slice(retry);
  assert.deepEqual(attempts.map(s => s.host), hosts);
  assert(attempts[1].time - attempts[0].time >= 900 && attempts[2].time - attempts[1].time >= 1800);
  await page.getByRole('button', {name:'Отменить подключение'}).first().click();
  faults.clear();
  await delay(4500);
  assert.equal(streams.length, retry + 3);
  assert.equal(active.size, 0);
  console.log('PASS stalled primary disconnect, all unavailable, backoff and cancel');

  const status = await admin.evaluate(async base => {
    const {csrf_token} = await (await fetch('/api/auth/me')).json();
    return (await fetch('/api/admin/settings', {method:'PUT', headers:{'Content-Type':'application/json',
      'X-CSRF-Token':csrf_token}, body:JSON.stringify({public_base_url:base})})).status;
  }, origin(reserve));
  assert.equal(status, 200);
  const live = await Promise.allSettled([page, admin].map(async view => {
    await expect(view.locator('.link-group__origin')).toHaveText(reserve, {timeout:16000});
    assert.equal(new URL(view.url()).hostname, primary);
  }));
  for (const [index, view] of [page,admin].entries()) {
    console.log('Live migration', view.url(), live[index].status, await view.locator('.link-group__role').innerText());
    await view.goto(origin(reserve) + (view === admin ? '/admin' : '/'));
    await links(view, reserve, reserve, view === admin);
  }
  console.log('PASS persisted primary and clipboard after navigation');
  for (const result of live) if (result.status === 'rejected') throw result.reason;
  console.log('PASS authenticated primary migration, live roles and persisted links');
}

async function run() {
  const [password] = await once(process.stdin, 'data');
  process.stdin.pause();
  const server = https.createServer({key:file('site.key'), cert:file('site.crt')}, serve);
  server.listen(0, '127.0.0.1');
  await once(server, 'listening');
  let browser;
  try {
    const rules = hosts.map(h => `MAP ${h} 127.0.0.1:${server.address().port}`);
    browser = await chromium.launch({executablePath:'/usr/bin/chromium', args:['--no-proxy-server',
      `--host-resolver-rules=${rules.join(',')},MAP * ~NOTFOUND`]});
    const context = await browser.newContext({permissions:['clipboard-read','clipboard-write'], viewport:{width:1366,height:768}});
    const errors = [];
    context.on('page', p => p.on('pageerror', e => errors.push(e.message)));
    await context.route('**/*', route => hosts.map(origin).includes(new URL(route.request().url()).origin)
      ? route.continue() : route.abort());
    await exercise(context, password.toString().trim());
    assert.deepEqual(errors, []);
  } finally {
    await browser?.close();
    server.closeAllConnections();
    server.close();
  }
}
run().catch(error => { console.error(error); process.exitCode = 1; });
