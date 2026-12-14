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
const downloadsPath = fs.mkdtempSync(path.join(process.env.HOME, 'downloads-'));
const origin = host => `https://${host}`;
const file = name => fs.readFileSync(path.join(process.env.HOME, name));
const calls = [], streams = [], active = new Set(), faults = new Map();
let holdHistory, offlineEvents = false, audio = file('music/Alpha.mp3');
const hangApis = new Set(), hungResponses = [];
const releaseHung = () => { for (const send of hungResponses.splice(0)) send(); };

const expectedErrors = [];
function stream(host, res, url) {
  streams.push({host, time: Date.now()});
  if (faults.get(host) === 'error') {
    expectedErrors.push({url, status:503});
    return res.writeHead(503).end();
  }
  res.writeHead(200, {'Content-Type': 'audio/mpeg', 'Cache-Control': 'no-store'});
  res.flushHeaders();
  active.add(res);
  let offset = 0;
  const timer = setInterval(() => {
    if (faults.get(host) === 'stall' || res.writableNeedDrain) return;
    if (faults.get(host) === 'error') {
      expectedErrors.push({url, status:'net::ERR_INCOMPLETE_CHUNKED_ENCODING'});
      return res.destroy();
    }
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
  const url = origin(host) + req.url;
  if (route === '/radio.mp3') return stream(host, res, url);
  if (offlineEvents && route === '/api/public/events') {
    expectedErrors.push({url, status:503});
    return res.writeHead(503).end();
  }
  if (route.startsWith('/api/') || ['/radio.m3u', '/radio.pls'].includes(route)) {
    // Forward original Host, Origin, cookies and response headers. Stream SSE immediately.
    const upstream = http.request({host:'127.0.0.1', port, path:req.url, method:req.method,
      headers:req.headers}, response => {
      if ((route === '/api/auth/me' && !req.headers.cookie && response.statusCode === 401) ||
          (route === '/api/admin/settings' && req.method === 'PUT' && !req.headers['x-csrf-token'] && response.statusCode === 403)) {
        expectedErrors.push({url, status:response.statusCode});
      }
      const send = () => {
        if (res.destroyed) return;
        try {
          response.pipe(res.writeHead(response.statusCode, response.headers));
        } catch {
          res.destroy();
        }
      };
      // Accepted connection that never answers: the client must time the single
      // attempt out and continue with the next origin.
      if (hangApis.has(`${host} ${route}`)) {
        hungResponses.push(send);
        return;
      }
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

function playlist(text, ext, base) {
  const lines = text.trim().split(/\r?\n/);
  assert.equal(lines[0], ext === 'm3u' ? '#EXTM3U' : '[playlist]');
  if (ext === 'pls') assert(lines.includes('NumberOfEntries=1'));
  assert.deepEqual(lines.filter(s => ext === 'm3u' ? !s.startsWith('#') : /^File\d+=/i.test(s)),
    [(ext === 'pls' ? 'File1=' : '') + base + '/radio.mp3']);
}

async function copyAndOpen(page, row, url, preferred) {
  const link = row.locator('a');
  await expect(link).toHaveAttribute('href', url);
  await page.evaluate(() => navigator.clipboard.writeText(''));
  await row.locator('.copy-btn').first().click();
  await expect.poll(() => page.evaluate(() => navigator.clipboard.readText())).toBe(url);
  const target = new URL(url);
  const ext = target.pathname.split('.').pop();
  if (ext === 'm3u' || ext === 'pls') {
    // A noopener child can disappear before Playwright associates a download
    // with a page. Match the browser request and the single new completed file.
    const before = new Set(fs.readdirSync(downloadsPath));
    const files = () => fs.readdirSync(downloadsPath).filter(name => !before.has(name) && !name.endsWith('.crdownload'));
    if (ext === 'm3u') {
      // Chromium opens audio/x-mpegurl inline. Also use its Save link gesture.
      const [popup] = await Promise.all([page.waitForEvent('popup'), link.click()]);
      try {
        await expect(popup).toHaveURL(url);
        assert.equal(await popup.evaluate(() => document.contentType), 'audio/x-mpegurl');
      } finally {
        await popup.close();
      }
      await link.click({modifiers:['Alt']});
    } else {
      await Promise.all([page.context().waitForEvent('request', {
        predicate: request => request.url() === url && request.isNavigationRequest(), timeout:8000,
      }), link.click()]);
    }
    await expect.poll(files, {message:`Downloaded ${url}`}).toHaveLength(1);
    playlist(fs.readFileSync(path.join(downloadsPath, files()[0]), 'utf8'), ext, target.origin);
    return;
  }
  const [popup] = await Promise.all([page.waitForEvent('popup'), link.click()]);
  try {
    await expect(popup).toHaveURL(target.href);
    if (target.pathname === '/') {
      await expect(popup.locator('.link-group__origin')).toHaveText(target.hostname);
      await expect(popup.locator('#now-title')).toHaveText(preferred === primary ? 'Alpha' : 'Bravo');
    } else if (ext === 'mp3') {
      await popup.waitForFunction(expected => {
        const media = document.querySelector('audio, video');
        return media?.currentSrc === expected && media.readyState >= 2 && !media.error;
      }, url, {timeout:10000});
    } else {
      const metadata = JSON.parse(await popup.locator('pre').innerText());
      assert.equal(metadata.station.stream_url, origin(preferred) + '/radio.mp3');
      assert.equal(metadata.track.title, preferred === primary ? 'Alpha' : 'Bravo');
    }
  } finally {
    await popup.close();
  }
}

async function screenshots(page, phase) {
  for (const [width,height] of [[1920,1080],[1366,768],[390,844]]) {
    await page.setViewportSize({width,height});
    assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), `${phase} overflow at ${width}px`);
    if (shots) await page.screenshot({path:path.join(shots, `${phase}-${width}x${height}.png`), fullPage:true});
  }
  await page.setViewportSize({width:1366,height:768});
}

async function settingsLinks(admin, host, preferred, phase) {
  await admin.bringToFront();
  await admin.goto(origin(host) + '/admin/settings');
  const rows = admin.locator('.domain-row');
  await expect(rows).toHaveCount(hosts.length);
  for (const candidate of hosts) {
    const row = rows.filter({has:admin.getByText(candidate, {exact:true})});
    await expect(row.locator('strong')).toBeVisible();
    await expect(row.locator('.domain-row__name > span:not(.domain-row__broadcast)'))
      .toHaveText(candidate === preferred ? 'Основной адрес' : 'Резервный адрес');
    await copyAndOpen(admin, row, origin(candidate), preferred);
  }
  await expect(admin).toHaveURL(origin(host) + '/admin/settings');
  await screenshots(admin, `${phase}-settings-${host}-${preferred}`);
  console.log('PASS settings copy and open', host, preferred);
}

async function links(page, first, preferred, phase, admin = false) {
  await page.bringToFront();
  const block = page.locator('.link-groups');
  await expect(block.locator('.link-group__origin')).toHaveText(first);
  await expect(block.locator('.link-group__role')).toHaveText(first === preferred ? 'Основной адрес' : 'Резервный адрес');
  const groups = block.locator('.link-group');
  await expect(groups).toHaveCount(hosts.length);
  for (const detail of await block.locator('details').all()) {
    if (await detail.getAttribute('open') === null) await detail.locator('summary').click();
  }
  if (first !== preferred) {
    const main = block.locator('details').filter({has:page.getByText('Основной адрес', {exact:true})});
    await expect(main.locator('.link-group__title')).toHaveText(preferred);
    await expect(main.locator('.link-group__title')).toBeVisible();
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
      await copyAndOpen(page, row, url, preferred);
    }
  }
  await screenshots(page, `${phase}-${admin?'admin':'public'}-${first}-${preferred}`);
  console.log('PASS copy and open MP3, downloaded PLS/M3U and player' + (admin ? ', metadata' : ''), page.url(), first, preferred);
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
      playlist(text, ext, base);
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
    await settingsLinks(admin, host, primary, 'initial');
    await admin.goto(base + '/admin');
    await links(admin, host, primary, 'initial', true);
    await links(page, host, primary, 'initial');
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
  // Drop the working fallback without Stop, which resets the confirmed origin.
  const block = page.locator('.link-groups');
  await expect(block.locator('.link-group__origin')).toHaveText(reserve);
  const outage = streams.length;
  for (const host of hosts) faults.set(host, 'error');
  await expect.poll(() => active.size).toBe(0);
  await expect.poll(() => new Set(streams.slice(outage).map(s => s.host)), {timeout:25000}).toEqual(new Set(hosts));
  await expect(page.locator('.public-hero__controls-title')).toHaveText('Переподключение…');
  await expect(block.locator('.link-group__origin')).toHaveText(reserve);
  await expect(block.locator('.link-group__role')).toHaveText('Резервный адрес');
  for (const [label, host] of [['Основной адрес', primary], ['Резервные ссылки', extra]]) {
    const detail = block.locator('details').filter({has:page.getByText(label, {exact:true})});
    await detail.locator('summary').click();
    await expect(detail.locator('.link-group__title')).toHaveText(host);
  }
  await expect(block.locator('.link-group')).toHaveCount(hosts.length);
  for (const host of hosts) {
    const url = origin(host) + '/radio.mp3';
    const group = host === reserve ? block.locator('section') : block.locator('details').filter({has:page.getByText(host, {exact:true})});
    await expect(group.getByText(url, {exact:true})).toBeVisible();
    await expect(group.locator(`a[href="${url}"]`)).toBeVisible();
  }
  await screenshots(page, 'total-failure-after-fallback');
  await page.getByRole('button', {name:'Отменить подключение'}).first().click();
  console.log('PASS confirmed reserve and other links retained during total failure');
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

  // A public API that accepts the connection but never answers must not keep
  // metadata hostage: each attempt times out, origins are tried in order, and
  // history switches with the working metadata origin. The reserve audio stream
  // and the listener volume stay untouched.
  offlineEvents = true; // force the polling path for this page
  const hangPage = await context.newPage();
  await hangPage.addInitScript(() => {
    const original = window.fetch;
    const state = { active: 0, peak: 0, calls: 0, requests: [], history: [] };
    window.__vdNowPlaying = state;
    window.fetch = (...args) => {
      const input = args[0];
      const url = new URL(typeof input === 'string' ? input : input.url, location.href);
      if (url.pathname.endsWith('/api/public/history')) {
        state.history.push(url.origin);
        return original(...args);
      }
      if (!url.pathname.endsWith('/api/public/now-playing')) return original(...args);
      state.active += 1;
      state.calls += 1;
      state.requests.push(url.origin);
      state.peak = Math.max(state.peak, state.active);
      const done = () => { state.active -= 1; };
      return original(...args).finally(done);
    };
  });
  try {
    await hangPage.goto(origin(primary));
    await expect(hangPage.locator('#now-title')).toHaveText('Bravo', {timeout:20000});
    await hangPage.waitForFunction(() => document.querySelector('.public-hero img')?.naturalWidth === 96);
    await hangPage.evaluate(() => {
      window.__vdNoReload = true;
    });
    await hangPage.locator('.volume__range').press('ArrowLeft');
    const hangVolume = await hangPage.locator('audio[data-local-audio]').evaluate(a => a.volume);
    await hangPage.locator('.play-fab').click();
    await playing(hangPage, primary);
    await expect(hangPage.locator('.link-group__origin')).toHaveText(primary);

    // The primary metadata API accepts the connection but stays silent while
    // its MP3 keeps playing: metadata, history and cover move to the reserve
    // without touching the audio element.
    const primaryStreams = streams.length;
    const primaryMark = await hangPage.evaluate(() => ({
      nowPlaying: window.__vdNowPlaying.requests.length,
      history: window.__vdNowPlaying.history.length,
    }));
    hangApis.add(`${primary} /api/public/now-playing`);
    await expect.poll(() => hangPage.evaluate(([index, expected]) =>
      window.__vdNowPlaying.requests.slice(index).includes(expected),
    [primaryMark.nowPlaying, origin(reserve)]), {timeout:16000}).toBe(true);
    await expect(hangPage.locator('#now-title')).toHaveText('Bravo');
    await expect(hangPage.locator('.public-hero img'))
      .toHaveAttribute('src', new RegExp('^' + origin(reserve).replace(/[.*+?^${}()|[\]\\]/g, '\\$&') + '/api/public/cover/'));
    await expect.poll(() => hangPage.evaluate(([index, expected]) =>
      window.__vdNowPlaying.history.slice(index).includes(expected),
    [primaryMark.history, origin(reserve)]), {timeout:12000}).toBe(true);
    assert.equal(streams.length, primaryStreams);
    assert.equal(active.size, 1);
    assert.equal(await hangPage.locator('audio[data-local-audio]').evaluate(a => new URL(a.currentSrc).host), primary);
    assert.equal(await hangPage.locator('audio[data-local-audio]').evaluate(a => a.volume), hangVolume);
    await screenshots(hangPage, 'metadata-fallback');
    console.log('PASS silent primary metadata API falls back while its MP3 keeps playing');
    hangApis.delete(`${primary} /api/public/now-playing`);

    // The reserve audio must survive later metadata movement and keep volume.
    faults.set(primary, 'error');
    await playing(hangPage, reserve);
    faults.clear();
    await expect(hangPage.locator('.link-group__origin')).toHaveText(reserve);

    const fallbackStreams = streams.length;
    const mark = await hangPage.evaluate(() => ({
      nowPlaying: window.__vdNowPlaying.requests.length,
      history: window.__vdNowPlaying.history.length,
    }));
    // Only /api/public/history on the working metadata origin fails: history
    // must move to another allowed origin while now-playing stays put.
    hangApis.add(`${reserve} /api/public/history`);
    console.log('NEXT'); // new track start triggers the history refetch
    await expect.poll(() => hangPage.evaluate(([index, expected]) =>
      window.__vdNowPlaying.history.slice(index).includes(expected),
    [mark.history, origin(primary)]), {timeout:20000}).toBe(true);
    await expect(hangPage.locator('.public-history')).not.toContainText('Не удалось обновить историю.');
    await expect(hangPage.locator('.public-history__title').first()).toHaveText('Bravo');
    await expect(hangPage.locator('#now-title')).toHaveText('Bravo');
    await expect(hangPage.locator('.public-hero img'))
      .toHaveAttribute('src', new RegExp('^' + origin(reserve).replace(/[.*+?^${}()|[\]\\]/g, '\\$&') + '/api/public/cover/'));
    // now-playing keeps polling the working reserve origin.
    await expect.poll(() => hangPage.evaluate(([index, expected]) =>
      window.__vdNowPlaying.requests.slice(index).includes(expected),
    [mark.nowPlaying, origin(reserve)]), {timeout:12000}).toBe(true);

    // All history origins silent: keep the previous rows and show the error,
    // then recover by the bounded retry without reloading.
    for (const host of hosts) hangApis.add(`${host} /api/public/history`);
    console.log('NEXT'); // new track start changes historyRevision
    await expect(hangPage.locator('.public-history')).toContainText('Не удалось обновить историю.', {timeout:25000});
    await expect(hangPage.locator('.public-history__title').first()).toHaveText('Bravo');
    await expect(hangPage.locator('#now-title')).toHaveText('Bravo');
    for (const host of hosts) hangApis.delete(`${host} /api/public/history`);
    await expect(hangPage.locator('.public-history')).not.toContainText('Не удалось обновить историю.', {timeout:25000});

    assert.equal(streams.length, fallbackStreams);
    assert.equal(active.size, 1);
    assert.equal(await hangPage.locator('audio[data-local-audio]').evaluate(a => a.volume), hangVolume);
    assert.equal(await hangPage.locator('audio[data-local-audio]').evaluate(a => new URL(a.currentSrc).host), reserve);
    assert.equal(await hangPage.locator('audio[data-local-audio]').evaluate(a => a.paused), false);
    assert.equal(await hangPage.evaluate(() => window.__vdNoReload), true);
    assert.equal(await hangPage.evaluate(() => window.__vdNowPlaying.peak), 1, 'parallel now-playing requests');
    console.log('PASS history falls back per-origin and recovers without touching reserve audio');

    // Every origin silent at once: keep the last snapshot, then recover by itself.
    const outageStreams = streams.length;
    for (const host of hosts) {
      hangApis.add(`${host} /api/public/now-playing`);
      hangApis.add(`${host} /api/public/history`);
    }
    await expect(hangPage.locator('p[role="status"]')).toBeVisible({timeout:30000});
    await expect(hangPage.locator('#now-title')).toHaveText('Bravo');
    assert.equal(streams.length, outageStreams);
    assert.equal(active.size, 1);
    // A visibility refresh during backoff must not start an immediate sweep.
    const outageMark = await hangPage.evaluate(() => window.__vdNowPlaying.requests.length);
    await hangPage.evaluate(() => document.dispatchEvent(new Event('visibilitychange')));
    await delay(200);
    assert.equal(await hangPage.evaluate(() => window.__vdNowPlaying.requests.length), outageMark,
      'polling must respect backoff');
    await screenshots(hangPage, 'metadata-unavailable');
    hangApis.clear();
    releaseHung();
    await expect(hangPage.locator('p[role="status"]')).toHaveCount(0, {timeout:25000});
    await expect(hangPage.locator('.public-history__title').first()).toHaveText('Bravo');
    await expect(hangPage.locator('.public-history')).not.toContainText('Не удалось обновить историю.', {timeout:25000});
    assert.equal(streams.length, outageStreams);
    assert.equal(active.size, 1);
    assert.equal(await hangPage.locator('audio[data-local-audio]').evaluate(a => a.volume), hangVolume);
    assert.equal(await hangPage.locator('audio[data-local-audio]').evaluate(a => new URL(a.currentSrc).host), reserve);
    console.log('PASS all silent origins keep the last snapshot and recover without touching audio');
  } finally {
    hangApis.clear();
    releaseHung();
    await hangPage.close();
    offlineEvents = false;
  }

  // Exercise the application's GET polling path while SSE is unavailable.
  // Keep reserve.test a reserve throughout, including for the active fallback.
  offlineEvents = true;
  await admin.reload();
  await page.reload();
  const openReserve = await context.newPage();
  const livePrimary = await context.newPage();
  await livePrimary.goto(origin(primary));
  await openReserve.goto(origin(reserve));
  await expect(page.locator('.link-group__origin')).toHaveText(primary);
  await expect(admin.locator('.link-group__origin')).toHaveText(primary);
  await expect(livePrimary.locator('.link-group__origin')).toHaveText(primary);
  await expect(openReserve.locator('.link-group__origin')).toHaveText(reserve);
  faults.set(primary, 'error');
  await page.locator('.play-fab').click();
  await playing(page, reserve);
  faults.clear();
  await expect(page.locator('.link-group__origin')).toHaveText(reserve);
  const connected = streams.length;
  const views = [admin, livePrimary, openReserve, page];
  const opened = await Promise.all(views.map(view => view.evaluate(() => performance.timeOrigin)));
  const status = await admin.evaluate(async base => {
    const {csrf_token} = await (await fetch('/api/auth/me')).json();
    return (await fetch('/api/admin/settings', {method:'PUT', headers:{'Content-Type':'application/json',
      'X-CSRF-Token':csrf_token}, body:JSON.stringify({public_base_url:base})})).status;
  }, origin(extra));
  assert.equal(status, 200);
  const live = await Promise.allSettled(views.map(async (view, index) => {
    const keepReserve = view === openReserve || view === page;
    try {
      await view.waitForResponse(async response => new URL(response.url()).pathname === '/api/public/now-playing'
        && response.status() === 200 && (await response.json()).station.base_url === origin(extra), {timeout:16000});
      await expect(view.locator('.link-group__origin')).toHaveText(keepReserve ? reserve : extra);
      await expect(view.locator('.link-group__role')).toHaveText(keepReserve ? 'Резервный адрес' : 'Основной адрес');
      if (keepReserve) {
        const main = view.locator('details').filter({has:view.getByText('Основной адрес', {exact:true})});
        await main.locator('summary').click();
        await expect(main.locator('.link-group__title')).toHaveText(extra);
        await expect(main.locator('.link-group__title')).toBeVisible();
      }
      assert.equal(new URL(view.url()).hostname, view === openReserve ? reserve : primary);
      assert.equal(await view.evaluate(() => performance.timeOrigin), opened[index]);
    } finally {
      if (shots) await screenshots(view, `live-${['admin','primary','reserve','active-fallback'][index]}`);
    }
  }));
  await playing(page, reserve);
  assert.equal(streams.length, connected);
  await button.click();
  await expect.poll(() => active.size).toBe(0);
  for (const [index, view] of [admin, livePrimary].entries()) {
    if (live[index].status === 'fulfilled') await links(view, extra, extra, 'live-expanded', view === admin);
  }
  await openReserve.close();
  await livePrimary.close();
  offlineEvents = false;
  for (const view of [page,admin]) {
    await view.reload();
    // The former primary hostname now behaves as a reserve entry on a fresh load.
    await links(view, primary, extra, 'reload', view === admin);
    await view.goto(origin(reserve) + (view === admin ? '/admin' : '/'));
    await links(view, reserve, extra, 'navigation', view === admin);
    if (view === page) {
      await view.goto(origin(extra));
      await links(view, extra, extra, 'navigation');
    }
  }
  console.log('PASS persisted primary and clipboard after navigation');
  await settingsLinks(admin, reserve, extra, 'migrated');
  const failures = live.filter(result => result.status === 'rejected');
  if (failures.length) throw new AggregateError(failures.map(result => result.reason), 'Live primary migration failed');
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
    browser = await chromium.launch({downloadsPath, executablePath:'/usr/bin/chromium', args:['--no-proxy-server',
      `--host-resolver-rules=${rules.join(',')},MAP * ~NOTFOUND`]});
    const context = await browser.newContext({permissions:['clipboard-read','clipboard-write'], viewport:{width:1366,height:768}});
    const errors = [];
    context.on('page', p => p.on('pageerror', e => errors.push(e.message)));
    context.on('console', message => {
      if (message.type() !== 'error') return;
      const {url} = message.location();
      const text = message.text();
      const match = /^Failed to load resource: (?:the server responded with a status of (\d{3})|([\w:]+))(?: \([^)]*\))?$/.exec(text);
      const index = match ? expectedErrors.findIndex(e => e.url === url && String(e.status) === (match[1] || match[2])) : -1;
      if (index >= 0) expectedErrors.splice(index, 1);
      else errors.push({url, text});
      console.log(index >= 0 ? 'EXPECTED console error' : 'UNEXPECTED console error', url, text);
    });
    await context.route('**/*', route => hosts.map(origin).includes(new URL(route.request().url()).origin)
      ? route.continue() : route.abort());
    await exercise(context, password.toString().trim());
    await context.close();
    assert.deepEqual(errors, []);
  } finally {
    await browser?.close();
    server.closeAllConnections();
    server.close();
  }
}
run().catch(error => { console.error(error); process.exitCode = 1; });
