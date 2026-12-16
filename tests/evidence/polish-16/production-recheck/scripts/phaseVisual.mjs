import { chromium, PRIMARY, shot, sleep, TMP, readState } from './common.mjs';
import fs from 'fs'; import path from 'path';
function assert(c,m){if(!c)throw new Error(m);}
const cycles=readState('cycles.json'); const c1=cycles.find(c=>c.index===1); const slug1=c1.slug;
const results={started_at:new Date().toISOString(),checks:{owner:{},admin:{}},screenshots:[],console_errors:[]};
const viewports=[{width:1920,height:1080,name:'1920'},{width:1366,height:768,name:'1366'},{width:1024,height:768,name:'1024'},{width:390,height:844,name:'390'},{width:320,height:640,name:'320'},{width:844,height:390,name:'landscape'}];
async function measure(page){return page.evaluate(()=>{
  const box=sel=>{const el=document.querySelector(sel);if(!el)return null;const r=el.getBoundingClientRect();return{x:Math.round(r.x*100)/100,y:Math.round(r.y*100)/100,width:Math.round(r.width*100)/100,height:Math.round(r.height*100)/100}};
  const bar=box('.player-bar'), center=box('.pb-center');
  const offset=bar&&center?Math.round(Math.abs((bar.x+bar.width/2)-(center.x+center.width/2))*100)/100:null;
  const cover=box('.np-hero__cover'), inner=box('.np-hero__cover .cover'), logo=box('.np-hero__cover .cover__station-logo'), img=box('.np-hero__cover img');
  const pub=Array.from(document.querySelectorAll('main.main .page-header a')).filter(a=>(a.textContent||'').trim()==='Публичный плеер').map(a=>({href:a.getAttribute('href'),cls:a.className}));
  const dup={sidebar:Array.from(document.querySelectorAll('.sidebar a,.sidebar__footer-link')).filter(a=>(a.textContent||'').trim()==='Публичный плеер').length,mobile:Array.from(document.querySelectorAll('.mobile-bar a,.nav--mobile a,.nav--desktop a')).filter(a=>(a.textContent||'').trim()==='Публичный плеер').length,stationSelector:Array.from(document.querySelectorAll('.station-selector a')).filter(a=>(a.textContent||'').trim()==='Публичный плеер').length,onboarding:Array.from(document.querySelectorAll('.first-broadcast a')).filter(a=>(a.textContent||'').includes('Открыть публичный плеер')).length};
  const buttons=Array.from(document.querySelectorAll('.pb-controls button, .pb-local .icon-btn')).map(b=>({label:b.getAttribute('aria-label'),title:b.getAttribute('title'),w:Math.round(b.getBoundingClientRect().width),h:Math.round(b.getBoundingClientRect().height)}));
  return {overflow:Math.max(0,document.documentElement.scrollWidth-innerWidth),bar,center,centerOffset:offset,ownerEngine:document.querySelectorAll('[data-testid="owner-engine-block"], .pb-engine').length,pbLocal:document.querySelectorAll('.pb-local').length,hasLocalWord:(document.body.innerText||'').includes('Локально'),cover,coverInner:inner,coverLogo:logo,coverImg:img,publicHeaderLinks:pub,duplicates:dup,buttons,minButtonSize:buttons.length?Math.min(...buttons.map(b=>Math.min(b.w,b.h))):null,headerTop:document.querySelector('.page-header')?.getBoundingClientRect().top??null};
});}
async function contrastMetrics(locator){return locator.evaluate((el)=>{const parse=v=>{const m=String(v).match(/rgba?\(([^)]+)\)/);if(!m)return null;const p=m[1].split(',').map(x=>Number(x.trim()));return{r:p[0],g:p[1],b:p[2],a:p.length>3?p[3]:1};};const blend=(fg,bg)=>({r:fg.r*fg.a+bg.r*(1-fg.a),g:fg.g*fg.a+bg.g*(1-fg.a),b:fg.b*fg.a+bg.b*(1-fg.a),a:1});const st=[];let node=el;while(node){const c=parse(getComputedStyle(node).backgroundColor);if(c&&c.a>0){st.push(c);if(c.a>=1)break;}node=node.parentElement;}let bg={r:0,g:0,b:0,a:1};for(const l of st.reverse())bg=blend(l,bg);const fg0=parse(getComputedStyle(el).color)||{r:0,g:0,b:0,a:1};const fg=blend(fg0,bg);const lum=c=>{const f=v=>{const s=v/255;return s<=0.03928?s/12.92:Math.pow((s+0.055)/1.055,2.4);};return 0.2126*f(c.r)+0.7152*f(c.g)+0.0722*f(c.b);};const L1=lum(fg),L2=lum(bg);const ratio=(Math.max(L1,L2)+0.05)/(Math.min(L1,L2)+0.05);return{ratio:Math.round(ratio*100)/100,fg,bg};});}
const browser=await chromium.launch({headless:true,args:['--no-sandbox','--autoplay-policy=no-user-gesture-required']});
let ownerCtx,adminCtx;
try{
  ownerCtx=await browser.newContext({viewport:{width:1366,height:768},locale:'ru-RU',storageState:path.join(TMP,'owner-storage.json')});
  const op=await ownerCtx.newPage(); op.on('console',m=>{if(m.type()==='error'&&!m.text().includes('Failed to load resource'))results.console_errors.push('owner:'+m.text().slice(0,120));}); op.on('pageerror',e=>results.console_errors.push('ownerPE:'+String(e).slice(0,120)));
  await op.goto(`${PRIMARY}/admin/stations/vanilla-dream`,{waitUntil:'domcontentloaded'}); await op.locator('.player-bar').waitFor({timeout:30000}); await sleep(900);
  const ownerM=[];
  for(const vp of viewports){await op.setViewportSize({width:vp.width,height:vp.height});await sleep(260);const m=await measure(op);ownerM.push({viewport:vp.name,...m});if(vp.name==='1366'){await shot(op,'prod-2.1.4-recheck-playerbar-owner-1366.png');results.screenshots.push('prod-2.1.4-recheck-playerbar-owner-1366.png');}if(vp.name==='390'){await shot(op,'prod-2.1.4-recheck-playerbar-owner-390.png');results.screenshots.push('prod-2.1.4-recheck-playerbar-owner-390.png');}}
  assert(Math.max(...ownerM.map(m=>m.centerOffset??0))<=1.5,'owner center offset'); assert(Math.max(...ownerM.map(m=>m.overflow))===0,'owner overflow'); assert(ownerM.every(m=>m.ownerEngine===1),'owner engine block'); assert(ownerM.every(m=>!m.hasLocalWord),'owner local word');
  await op.setViewportSize({width:1366,height:768}); await sleep(200); const oa=await measure(op);
  assert(oa.publicHeaderLinks.length===1&&oa.publicHeaderLinks[0].href==='/vanilla-dream/'&&oa.publicHeaderLinks[0].cls.includes('btn--ghost')&&!oa.publicHeaderLinks[0].cls.includes('btn--primary'),'owner AMEND-1 '+JSON.stringify(oa.publicHeaderLinks));
  assert(Object.values(oa.duplicates).every(v=>v===0),'owner duplicate nav '+JSON.stringify(oa.duplicates));
  // link layout relative to broadcast/header
  const layout=await op.evaluate(()=>{const h=document.querySelector('.page-header')?.getBoundingClientRect();const l=Array.from(document.querySelectorAll('main.main .page-header a')).find(a=>(a.textContent||'').trim()==='Публичный плеер')?.getBoundingClientRect();const b=document.querySelector('[data-testid="broadcast-main-action"]')?.getBoundingClientRect();return{h,l,b};});
  assert(layout.h&&layout.l&&layout.b&&layout.l.x>layout.h.x+layout.h.width*0.5&&layout.l.x>layout.b.x&&layout.l.y<layout.h.y+layout.h.height,'owner AMEND-1 layout');
  // owner cover + contrast on Vanilla
  const cover1366=ownerM.find(m=>m.viewport==='1366');
  assert(cover1366.cover&&cover1366.cover.width>=288&&cover1366.cover.height>=288&&Math.abs(cover1366.cover.width-cover1366.cover.height)<1,'owner cover '+JSON.stringify(cover1366.cover));
  const primaryRow=op.locator('.links-panel .link-row--primary').first(); await primaryRow.waitFor({timeout:15000});
  const label=await contrastMetrics(primaryRow.locator('.link-row__label')); const url=await contrastMetrics(primaryRow.locator('.link-row__url'));
  let hint=null; if(await primaryRow.locator('.link-row__hint').count()) hint=await contrastMetrics(primaryRow.locator('.link-row__hint'));
  const nonRow=op.locator('.links-panel .link-row:not(.link-row--primary)').first();
  const nonLabel=await contrastMetrics(nonRow.locator('.link-row__label')); const nonUrl=await contrastMetrics(nonRow.locator('.link-row__url'));
  let nonHint=null; if(await nonRow.locator('.link-row__hint').count()) nonHint=await contrastMetrics(nonRow.locator('.link-row__hint'));
  assert(label.ratio>=4.5&&url.ratio>=4.5&&nonUrl.ratio>=4.5&&label.ratio>url.ratio,'owner contrast '+JSON.stringify({hint,label,url,nonLabel,nonUrl,nonHint}));
  // station switch canonical href via UI
  let switchCheck={switched:false};
  try{
    await op.getByRole('button',{name:'Текущая станция: Vanilla Dream Radio'}).click();
    const sel=op.getByRole('dialog',{name:'Выбор радиостанции'}); await sel.waitFor({timeout:8000});
    await sel.getByRole('option',{name:/Проверка 756 Цикл 1/}).click();
    await op.waitForURL(new RegExp(`/admin/stations/${slug1}$`),{timeout:15000}); await op.locator('.player-bar').waitFor({timeout:15000}); await sleep(700);
    const am=await measure(op);
    assert(am.publicHeaderLinks.length===1&&am.publicHeaderLinks[0].href===`/${slug1}/`&&am.publicHeaderLinks[0].cls.includes('btn--ghost')&&Object.values(am.duplicates).every(v=>v===0),'switch AMEND-1 '+JSON.stringify(am.publicHeaderLinks));
    switchCheck={switched:true,from:'/vanilla-dream/',to:am.publicHeaderLinks[0].href,count:1,duplicates:am.duplicates};
  }catch(e){switchCheck={switched:false,error:String(e).slice(0,160)};}
  // owner Settings Δ0 read-only
  await op.goto(`${PRIMARY}/admin/stations/vanilla-dream/settings`,{waitUntil:'domcontentloaded'}); await op.locator('.settings-panel--about').waitFor({timeout:25000}); await sleep(700);
  const settingsTops=[];
  for(const vp of [{width:1920,height:1080,name:'1920'},{width:1366,height:768,name:'1366'}]){
    await op.setViewportSize({width:vp.width,height:vp.height}); await sleep(250);
    const r=await op.evaluate(()=>{const a=document.querySelector('.settings-panel--about')?.getBoundingClientRect();const b=document.querySelector('.settings-panel--broadcast')?.getBoundingClientRect();const s=document.querySelector('.settings-panel--schedule')?.getBoundingClientRect();return{about:a&&{x:a.x,y:a.y,w:a.width,h:a.height},broadcast:b&&{x:b.x,y:b.y,w:b.width,h:b.height},schedule:s&&{x:s.x,y:s.y,w:s.width,h:s.height},overflow:Math.max(0,document.documentElement.scrollWidth-innerWidth)};});
    const delta=r.about&&r.broadcast?Math.abs(r.about.y-r.broadcast.y):null;
    settingsTops.push({viewport:vp.name,delta,overflow:r.overflow,panels:r});
    assert(delta!==null&&delta<1,'settings top delta '+JSON.stringify(r));
  }
  results.checks.owner={measurements:ownerM.map(m=>({viewport:m.viewport,centerOffset:m.centerOffset,overflow:m.overflow,ownerEngine:m.ownerEngine,hasLocalWord:m.hasLocalWord,cover:m.cover,coverLogo:m.coverLogo,publicHeaderLinks:m.publicHeaderLinks,duplicates:m.duplicates,minButtonSize:m.minButtonSize})),amendLayout:layout,contrast:{primaryHint:hint,primaryLabel:label,primaryUrl:url,nonPrimaryLabel:nonLabel,nonPrimaryUrl:nonUrl,nonPrimaryHint:nonHint},switch:switchCheck,settingsTops};

  // admin1
  adminCtx=await browser.newContext({viewport:{width:1366,height:768},locale:'ru-RU',storageState:path.join(TMP,'admin1-storage.json')});
  const ap=await adminCtx.newPage(); ap.on('console',m=>{if(m.type()==='error'&&!m.text().includes('Failed to load resource'))results.console_errors.push('admin:'+m.text().slice(0,120));}); ap.on('pageerror',e=>results.console_errors.push('adminPE:'+String(e).slice(0,120)));
  await ap.goto(`${PRIMARY}/admin/stations/${slug1}`,{waitUntil:'domcontentloaded'}); await ap.locator('.player-bar').waitFor({timeout:30000});
  await ap.waitForFunction(()=>document.querySelector('.broadcast-action')?.getAttribute('data-broadcast-kind')==='on_air',{timeout:30000}); await sleep(800);
  const adminM=[];
  for(const vp of viewports){await ap.setViewportSize({width:vp.width,height:vp.height});await sleep(260);const m=await measure(ap);adminM.push({viewport:vp.name,...m});if(vp.name==='1366'){await shot(ap,'prod-2.1.4-recheck-playerbar-admin-1366.png');results.screenshots.push('prod-2.1.4-recheck-playerbar-admin-1366.png');}if(vp.name==='390'){await shot(ap,'prod-2.1.4-recheck-playerbar-admin-390.png');results.screenshots.push('prod-2.1.4-recheck-playerbar-admin-390.png');}}
  assert(Math.max(...adminM.map(m=>m.centerOffset??0))<=1.5,'admin center offset'); assert(Math.max(...adminM.map(m=>m.overflow))===0,'admin overflow'); assert(adminM.every(m=>m.ownerEngine===0),'admin engine block'); assert(adminM.every(m=>!m.hasLocalWord),'admin local word');
  await ap.setViewportSize({width:1366,height:768}); await sleep(200); const aa=await measure(ap);
  assert(aa.publicHeaderLinks.length===1&&aa.publicHeaderLinks[0].href===`/${slug1}/`&&aa.publicHeaderLinks[0].cls.includes('btn--ghost')&&!aa.publicHeaderLinks[0].cls.includes('btn--primary'),'admin AMEND-1');
  assert(Object.values(aa.duplicates).every(v=>v===0),'admin duplicate nav '+JSON.stringify(aa.duplicates));
  // fallback cover on temp station (no cover) desktop
  const fallback=await ap.evaluate(()=>{const c=document.querySelector('.np-hero__cover')?.getBoundingClientRect();const logo=document.querySelector('.np-hero__cover .cover__station-logo')?.getBoundingClientRect();const img=document.querySelector('.np-hero__cover img')?.getBoundingClientRect();return{cover:c&&{w:c.width,h:c.height},logo:logo&&{w:logo.width,h:logo.height},img:img&&{w:img.width,h:img.height}};});
  assert(fallback.cover&&Math.abs(fallback.cover.w-288)<1&&Math.abs(fallback.cover.h-288)<1&&fallback.logo&&Math.abs(fallback.logo.w-fallback.logo.h)<1,'admin fallback cover '+JSON.stringify(fallback));
  await shot(ap,'prod-2.1.4-recheck-cover-fallback-1366.png'); results.screenshots.push('prod-2.1.4-recheck-cover-fallback-1366.png');
  // mobile touch/focus of AMEND link on admin
  const mobile=[];
  for(const vp of [{width:390,height:844,name:'390'},{width:320,height:568,name:'320'}]){
    await ap.setViewportSize(vp); await sleep(250); const link=ap.locator('main.main').getByRole('link',{name:'Публичный плеер'}); const count=await link.count(); const box=count?await link.first().boundingBox():null; await link.first().focus(); const focus=await link.first().evaluate(el=>{const s=getComputedStyle(el);return{outlineStyle:s.outlineStyle,outlineWidth:s.outlineWidth};}); const overflow=await ap.evaluate(()=>Math.max(0,document.documentElement.scrollWidth-innerWidth)); mobile.push({vp:vp.name,count,box,focus,overflow}); assert(count===1&&box&&box.height>=44&&overflow===0&&focus.outlineStyle!=='none'&&parseFloat(focus.outlineWidth)>=1,'mobile amend '+JSON.stringify(mobile)); }
  results.checks.admin={measurements:adminM.map(m=>({viewport:m.viewport,centerOffset:m.centerOffset,overflow:m.overflow,ownerEngine:m.ownerEngine,hasLocalWord:m.hasLocalWord,cover:m.cover,publicHeaderLinks:m.publicHeaderLinks,duplicates:m.duplicates,minButtonSize:m.minButtonSize})),fallbackCover:fallback,amend:aa.publicHeaderLinks,mobile,buttons:aa.buttons};
  results.verdict='PASS';
}catch(e){results.verdict='FAIL';results.error=String(e).slice(0,800);}
finally{results.finished_at=new Date().toISOString();fs.writeFileSync(path.join(TMP,'visual-results.json'),JSON.stringify(results,null,2));for(const c of [ownerCtx,adminCtx]){try{if(c)await c.close();}catch{}}await browser.close();}
const o=results.checks.owner||{},a=results.checks.admin||{};
console.log(JSON.stringify({verdict:results.verdict,error:results.error,owner:o.measurements?{maxOffset:Math.max(...o.measurements.map(m=>m.centerOffset??0)),maxOverflow:Math.max(...o.measurements.map(m=>m.overflow)),measurements:o.measurements,amend:o.measurements[0]?.publicHeaderLinks,contrast:o.contrast,switch:o.switch,settingsTops:o.settingsTops}:null,admin:a.measurements?{maxOffset:Math.max(...a.measurements.map(m=>m.centerOffset??0)),maxOverflow:Math.max(...a.measurements.map(m=>m.overflow)),measurements:a.measurements,fallbackCover:a.fallbackCover,amend:a.amend,mobile:a.mobile}:null,screenshots:results.screenshots,console_errors:results.console_errors},null,2));
