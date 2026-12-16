import { chromium, PRIMARY, makeContext, ownerPassword, shot, sleep, TMP, writeState } from './common.mjs';
import fs from 'fs'; import path from 'path';
function assert(c,m){if(!c)throw new Error(m);}
const results={started_at:new Date().toISOString(),checks:{},screenshots:[]};
const browser=await chromium.launch({headless:true,args:['--no-sandbox']});
let ctx,page;
try{
  ctx=await makeContext(browser,{viewport:{width:1366,height:768}});
  page=await ctx.newPage();
  const errs=[]; page.on('console',m=>{if(m.type()==='error'&&!m.text().includes('Failed to load resource'))errs.push(m.text().slice(0,150));}); page.on('pageerror',e=>errs.push('PE:'+String(e).slice(0,150)));
  await page.goto(PRIMARY+'/admin/login',{waitUntil:'domcontentloaded'});
  await page.locator('input[autocomplete="username"]').fill('Henry-Case-dev');
  await page.locator('input[autocomplete="current-password"]').fill(ownerPassword());
  await page.getByRole('button',{name:'Войти'}).click();
  await page.waitForURL(/\/admin\/stations\/vanilla-dream/,{timeout:30000});
  const me=await page.evaluate(async()=>{const r=await fetch('/api/auth/me',{credentials:'include'});const j=await r.json();return{status:r.status,authenticated:j.authenticated,user:{id:j.user?.id,role:j.user?.role},csrf:j.csrf_token||j.csrfToken||null,stations:(j.stations||[]).map(s=>({id:s.id,slug:s.slug}))};});
  assert(me.authenticated&&me.user.role==='owner','owner login failed'); results.checks.owner={id:me.user.id,role:me.user.role,stations:me.stations};
  await page.goto(PRIMARY+'/admin/settings/admins',{waitUntil:'domcontentloaded'});
  await page.getByRole('heading',{name:'Учётные записи'}).waitFor({timeout:20000});
  await ctx.storageState({path:path.join(TMP,'owner-storage.json')}); fs.chmodSync(path.join(TMP,'owner-storage.json'),0o600);
  const domains=await page.evaluate(async()=>{const r=await fetch('/api/platform/domains',{credentials:'include'});const j=await r.json();const reg=j.registration||null;return{status:r.status,registration:reg?{domain:reg.domain,action:reg.action,auto_renew:reg.auto_renew,expires_at:reg.expires_at,error_code:reg.error_code??null}:null};});
  results.checks.domains=domains;
  const invites=[];
  async function makeInvite(key,{assigned=false}={}){
    await page.getByRole('button',{name:'Пригласить',exact:true}).click();
    const dialog=page.getByRole('dialog');
    await dialog.getByRole('heading',{name:'Пригласить администратора'}).waitFor({timeout:10000});
    const sw=dialog.locator('label.switch',{hasText:'Может создавать радио'}).locator('input[type=checkbox]');
    if(!(await sw.isChecked())) await sw.check({force:true});
    if(assigned){
      const cb=dialog.locator('.station-picker__list label.checkbox-row',{hasText:'Vanilla Dream Radio'}).locator('input[type=checkbox]');
      await cb.check({force:true});
    }
    const respP=page.waitForResponse(r=>r.url().includes('/api/platform/invitations')&&r.request().method()==='POST',{timeout:20000});
    await dialog.getByRole('button',{name:'Создать приглашение'}).click();
    const resp=await respP; assert(resp.status()===201,'invite HTTP '+resp.status());
    const body=await resp.json(); const inv=body.invitation||body;
    await dialog.getByRole('heading',{name:'Приглашение создано'}).waitFor({timeout:10000});
    const link=await dialog.locator('input[aria-label="Основная ссылка"]').inputValue();
    assert(link.startsWith(PRIMARY+'/invite/'),'invite link origin');
    fs.writeFileSync(path.join(TMP,`invite-${key}.txt`),link,{mode:0o600});
    invites.push({key,id:inv.id,can_create:!!inv.can_create,stations:(inv.stations||[]).map(s=>s.slug||s.id),expires_at:inv.expires_at});
    await dialog.getByRole('button',{name:'Готово'}).click(); await dialog.waitFor({state:'detached',timeout:5000}).catch(()=>{});
  }
  await makeInvite('1'); await makeInvite('2'); await makeInvite('assigned',{assigned:true});
  results.checks.invitations=invites;
  writeState('owner-info.json',{ownerId:me.user.id,csrf:me.csrf,invites});
  // Invite page visual/text checks in clean context, no accept
  const c=await makeContext(browser,{viewport:{width:1366,height:768}}); const p=await c.newPage();
  const url=fs.readFileSync(path.join(TMP,'invite-1.txt'),'utf8').trim();
  await p.goto(url,{waitUntil:'domcontentloaded'});
  await p.getByRole('heading',{name:'Приглашение в Vanilla Dream Radio'}).waitFor({timeout:20000});
  await p.locator('.invite-rights .panel-note').first().waitFor({timeout:10000});
  const body1=await p.locator('body').innerText();
  assert(!body1.includes('Доступ к существующим станциям не назначен'),'forbidden invite line');
  assert(body1.includes('Создайте аккаунт, чтобы запустить собственное радио.'),'own radio hint missing');
  assert(!body1.includes('Доступные станции:'),'unexpected stations label');
  await shot(p,'prod-2.1.4-recheck-invite-1366.png'); results.screenshots.push('prod-2.1.4-recheck-invite-1366.png');
  await p.setViewportSize({width:390,height:844}); await sleep(250);
  const overflow390=await p.evaluate(()=>Math.max(0,document.documentElement.scrollWidth-innerWidth));
  await shot(p,'prod-2.1.4-recheck-invite-390.png'); results.screenshots.push('prod-2.1.4-recheck-invite-390.png');
  assert(overflow390===0,'invite 390 overflow');
  const urlA=fs.readFileSync(path.join(TMP,'invite-assigned.txt'),'utf8').trim();
  await p.setViewportSize({width:1366,height:768}); await p.goto(urlA,{waitUntil:'domcontentloaded'});
  await p.getByRole('heading',{name:'Приглашение в Vanilla Dream Radio'}).waitFor({timeout:20000});
  await p.locator('.invite-rights .panel-note').first().waitFor({timeout:10000});
  const bodyA=await p.locator('body').innerText();
  assert(bodyA.includes('Доступные станции: Vanilla Dream Radio')&&bodyA.includes('Можно создавать свои радиостанции'),'assigned invite text missing');
  assert(!bodyA.includes('Доступ к существующим станциям не назначен'),'forbidden assigned line');
  // invalid invite page sanitized
  const bad=await p.goto(PRIMARY+'/invite/invalid-token-p16',{waitUntil:'domcontentloaded'}); await sleep(600);
  const badText=(await p.locator('body').innerText()).replace(/\s+/g,' ').trim();
  results.checks.inviteVisual={unassignedOk:true,assignedOk:true,overflow390,invalid:{http:bad?.status()??null,text:badText.slice(0,300)}};
  await c.close();
  await ctx.close();
  results.verdict='PASS';
}catch(e){results.verdict='FAIL';results.error=String(e).slice(0,500);if(page)await shot(page,'prod-2.1.4-recheck-owner-error.png').catch(()=>{});}
finally{results.finished_at=new Date().toISOString();fs.writeFileSync(path.join(TMP,'owner-results.json'),JSON.stringify(results,null,2));if(ctx)await ctx.close().catch(()=>{});await browser.close();}
console.log(JSON.stringify({verdict:results.verdict,error:results.error,checks:{owner:results.checks.owner,domains:results.checks.domains,invites:results.checks.invitations,inviteVisual:results.checks.inviteVisual},screenshots:results.screenshots},null,2));
