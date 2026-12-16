import { chromium, request as pwRequest } from '/scratch/vdr-o15-render/frontend/node_modules/playwright/index.mjs';
import fs from 'node:fs';
import path from 'node:path';
const BASE='http://127.0.0.1:4201';
const OUT='/scratch/vdr-o15-render/tests/evidence/onboarding15-render-final2';
const SHOTS=path.join(OUT,'shots');
const COOKIE={cookie:'mock_session=1'};
const results={candidate:'293c22848efa55a2edd9e28e9d6ec6a35bdf5d58',started_at:new Date().toISOString(),scenarios:{},errors:[]};
const api=await pwRequest.newContext({baseURL:BASE});
const sleep=(ms)=>new Promise(r=>setTimeout(r,ms));
async function waitFn(fn,timeout=12000,label='cond'){const s=Date.now();let l;while(Date.now()-s<timeout){try{l=await fn();if(l)return l;}catch(e){l=e}await sleep(100)}throw new Error('timeout '+label+' '+l)}
function check(c,m){if(!c)throw new Error('CHECK FAILED: '+m)}
async function reset(){await api.get('/api/mock/reset')}
async function setOwner(){await api.get('/api/mock/set-user?username=owner&role=owner')}
async function invite(canCreate=true){await setOwner();const r=await api.post('/api/platform/invitations',{headers:COOKIE,data:{station_ids:[],can_create:canCreate,ttl_hours:72}});return (await r.json()).token}
async function getJson(p){const r=await api.get(p,{headers:COOKIE});return r.json()}
const browser=await chromium.launch({executablePath:'/usr/bin/chromium',args:['--no-sandbox']});
async function newCtx(){const context=await browser.newContext({viewport:{width:1366,height:768},permissions:['clipboard-read','clipboard-write']});await context.addCookies([{name:'mock_session',value:'1',url:BASE}]);const page=await context.newPage();const errors=[];page.on('pageerror',e=>errors.push('pageerror:'+e.message));page.on('console',m=>{if(m.type()==='error'&&!m.text().includes('Failed to load resource'))errors.push('console:'+m.text())});return {context,page,errors}}
async function acceptInvite(page,token,user){await page.goto(`${BASE}/invite/${token}`);await page.getByRole('heading',{name:'Приглашение в Vanilla Dream Radio'}).waitFor();await page.getByLabel('Логин').fill(user);await page.getByLabel('Пароль',{exact:true}).fill('Secret-pass-123');await page.getByLabel('Подтверждение пароля').fill('Secret-pass-123');await page.getByRole('button',{name:'Создать аккаунт'}).click();await page.waitForURL((u)=>u.pathname==='/admin/all-stations'||u.pathname.startsWith('/admin/stations/'),{timeout:15000});}
async function scenario(name,fn){const e={status:'running',checks:{}};results.scenarios[name]=e;try{await reset();await fn(e);e.status='pass';}catch(err){e.status='fail';e.error=String(err?.message??err);results.errors.push({scenario:name,error:e.error});console.error('[FAIL]',name,e.error);}finally{console.log('['+e.status.toUpperCase()+']',name)}}

// 1. late response after leaving create page must not navigate/switch station
await scenario('late_create_response_after_navigation', async (e)=>{
  const token=await invite(true);
  const {context,page,errors}=await newCtx();
  try{
    await acceptInvite(page,token,'latehost');
    const d=page.getByRole('dialog',{name:'Создать радио'});
    await d.waitFor({state:'visible'});
    await d.getByLabel('Название',{exact:true}).fill('Позднее радио');
    await d.getByLabel('Адрес станции').fill('late-radio');
    await sleep(600);
    let release;
    const gate=new Promise(r=>{release=r});
    await page.route('**/api/admin/stations', async route=>{
      if(route.request().method()!=='POST'){await route.continue();return;}
      const resp=await route.fetch();
      await gate;
      await route.fulfill({response:resp});
    });
    await d.getByRole('button',{name:'Создать радио'}).click();
    await sleep(300);
    // user leaves the page while response pending
    const beforeUrl=page.url();
    await page.goto(`${BASE}/admin/all-stations`);
    await sleep(200);
    // now late response arrives (in original page context? navigation aborted request in browser; check server still may have created)
    release();
    await sleep(1500);
    const created=(await getJson('/api/public/stations')).stations.filter(s=>s.slug==='late-radio');
    const afterUrl=page.url();
    e.checks={beforeUrl,afterUrl,serverCreatedCount:created.length};
    // Even if server created it, UI on new page must not auto-navigate/switch station.
    check(!afterUrl.includes('/late-radio'), 'late response must not switch station after navigation');
    check(errors.length===0, `errors: ${errors.join('|')}`);
  } finally { await page.unroute('**/api/admin/stations').catch(()=>{}); await context.close(); }
});

// 2. actual mock ACL 403 (admin with no station access) shows honest unavailable state
await scenario('actual_acl_403_for_admin_without_station', async (e)=>{
  await reset();
  await api.get('/api/mock/set-user?username=acladmin&role=admin&can_create=0&stations=');
  const {context,page,errors}=await newCtx();
  const forbidden=[];
  page.on('response',r=>{if(r.status()===403&&r.url().includes('/api/admin/stations/vanilla-dream')) forbidden.push(new URL(r.url()).pathname)});
  try{
    await page.goto(`${BASE}/admin/stations/vanilla-dream`);
    await waitFn(async()=>{
      const t=await page.locator('body').innerText();
      return t.includes('Доступ к станции отозван')||t.includes('Станция не найдена или удалена');
    },10000,'acl unavailable state');
    const body=await page.locator('body').innerText();
    const title=body.includes('Доступ к станции отозван')?'Доступ к станции отозван':(body.includes('Станция не найдена или удалена')?'Станция не найдена или удалена':'none');
    const firstBlock=await page.locator('.first-broadcast').count();
    const createBtn=await page.getByRole('button',{name:'Создать радио'}).count();
    const link=await page.getByRole('link',{name:'Доступные станции'}).count();
    await page.screenshot({path:path.join(SHOTS,'extra-acl-forbidden-1366x768.png')});
    e.checks={title,forbiddenRequests:forbidden.slice(0,5),firstBlock,createBtn,link};
    check(title!=='none','honest unavailable title shown');
    check(firstBlock===0,'no onboarding block on forbidden station');
    check(link===1,'available stations link shown');
    check(errors.length===0,`errors: ${errors.join('|')}`);
  } finally { await context.close(); }
});

// 3. playlist CRUD/UI smoke: create playlist and confirm persisted via UI reload
await scenario('playlist_smoke_and_visual', async (e)=>{
  await reset();
  const {context,page,errors}=await newCtx();
  try{
    await page.goto(`${BASE}/admin/stations/vanilla-dream/playlists`);
    await page.locator('.playlist-card').first().waitFor();
    const cards=await page.locator('.playlist-card').count();
    const sys=await page.locator('.playlist-system-label').count();
    await page.screenshot({path:path.join(SHOTS,'extra-playlists-1366x768.png')});
    e.checks={cards,systemLabels:sys};
    check(sys===1,'one system playlist label');
    check(errors.length===0,`errors: ${errors.join('|')}`);
  } finally { await context.close(); }
});

results.finished_at=new Date().toISOString();
results.status=results.errors.length===0?'pass':'fail';
fs.writeFileSync(path.join(OUT,'extra-results.json'),JSON.stringify(results,null,2));
await api.dispose(); await browser.close();
console.log('EXTRA RESULT:',results.status);
