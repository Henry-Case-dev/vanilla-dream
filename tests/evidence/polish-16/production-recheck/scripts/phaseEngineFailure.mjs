import { chromium, PRIMARY, RESERVE, shot, sleep, TMP, readState } from './common.mjs';
import fs from 'fs'; import path from 'path'; import { execFile } from 'child_process'; import { promisify } from 'util';
const execFileAsync=promisify(execFile);
function assert(c,m){if(!c)throw new Error(m);}
const cycles=readState('cycles.json'); const c1=cycles.find(c=>c.index===1), c2=cycles.find(c=>c.index===2); const slug=c1.slug, sid=c1.stationId, sid2=c2.stationId;
async function ssh(cmd){const{stdout,stderr}=await execFileAsync('ssh',['-o','BatchMode=yes','vanilla-dream-vps',cmd],{timeout:30000,maxBuffer:1024*1024});return{stdout:String(stdout||''),stderr:String(stderr||'')};}
async function ffmpegDecode(url){try{const{stdout}=await execFileAsync('ffmpeg',['-v','error','-nostdin','-i',url,'-t','2','-f','s16le','-acodec','pcm_s16le','-'],{encoding:'buffer',timeout:25000,maxBuffer:8*1024*1024});return{ok:stdout.length>0,pcm_bytes:stdout.length};}catch(e){return{ok:false,error:String(e.message||e).slice(0,160)};}}
async function pids(){const r=await ssh('systemctl show -p MainPID --value vanilla-dream-radio-liquidsoap@st_105239ab2e39 vanilla-dream-radio-liquidsoap@'+sid+' vanilla-dream-radio-liquidsoap@'+sid2+' vanilla-dream-radio-station@st_105239ab2e39 vanilla-dream-radio-station@'+sid+' vanilla-dream-radio-station@'+sid2); return r.stdout.trim().split(/\s+/);}
const out={started_at:new Date().toISOString(),screenshots:[],checks:{}};
const browser=await chromium.launch({headless:true,args:['--no-sandbox','--autoplay-policy=no-user-gesture-required']});
const ctx=await browser.newContext({viewport:{width:1366,height:768},locale:'ru-RU',permissions:['clipboard-read','clipboard-write'],storageState:path.join(TMP,'admin1-storage.json')});
const page=await ctx.newPage(); const consoleErrors=[],pageErrors=[];page.on('console',m=>{if(m.type()==='error'&&!m.text().includes('Failed to load resource'))consoleErrors.push(m.text().slice(0,150));});page.on('pageerror',e=>pageErrors.push(String(e).slice(0,150)));
try{
  await page.goto(`${PRIMARY}/admin/stations/${slug}`,{waitUntil:'domcontentloaded'});
  await page.waitForFunction(()=>document.querySelector('.broadcast-action')?.getAttribute('data-broadcast-kind')==='on_air',{timeout:30000}); await sleep(700);
  const beforePids=await pids();
  const beforeUi=await page.evaluate(()=>({kind:document.querySelector('.broadcast-action')?.getAttribute('data-broadcast-kind'),label:document.querySelector('[data-testid="broadcast-main-action"]')?.textContent?.trim(),pill:(document.querySelector('.page-header__status')?.innerText||'').replace(/\s+/g,' ').trim()}));
  const stopRes=await ssh(`sudo systemctl stop vanilla-dream-radio-liquidsoap@${sid}`); assert(!stopRes.stderr||!stopRes.stderr.includes('Failed'),'stop unit failed');
  const stopAt=Date.now();
  const samples=[]; let shotDone=false; let failureSample=null; let recoveredAt=null;
  while(Date.now()-stopAt<25000){
    const s=await page.evaluate(async ({slug})=>{const r=await fetch(`/api/admin/stations/${slug}/station/state`,{credentials:'include'});const j=await r.json();return{stateStatus:j.status,state:j.state,desired:j.desired,reason:j.reason,operation_id:j.operation_id,phase:j.phase,active_operation:j.active_operation?{operation_id:j.active_operation.operation_id,phase:j.active_operation.phase,kind:j.active_operation.kind}:null,last_operation:j.last_operation?{operation_id:j.last_operation.operation_id,phase:j.last_operation.phase,kind:j.last_operation.kind,outcome:j.last_operation.outcome}:null,uiKind:document.querySelector('.broadcast-action')?.getAttribute('data-broadcast-kind')||null,uiLabel:document.querySelector('[data-testid="broadcast-main-action"]')?.textContent?.trim()||null,uiErr:(document.querySelector('.broadcast-action__error')?.innerText||'').replace(/\s+/g,' ').trim(),uiHeroErr:(document.querySelector('.np-hero__error')?.innerText||'').replace(/\s+/g,' ').trim(),uiPill:(document.querySelector('.page-header__status')?.innerText||'').replace(/\s+/g,' ').trim(),toasts:Array.from(document.querySelectorAll('.toast--error')).map(t=>(t.textContent||'').trim())};},{slug});
    s.dt=Date.now()-stopAt; samples.push(s);
    if(!failureSample&&(s.stateStatus!=='on_air'||s.uiKind!=='on_air')) failureSample=s;
    if(!shotDone&&s.stateStatus!=='on_air'&&s.uiKind!=='on_air'){shotDone=true; await shot(page,'prod-2.1.4-recheck-engine-failure-1366.png'); out.screenshots.push('prod-2.1.4-recheck-engine-failure-1366.png');}
    if(failureSample&&s.stateStatus==='on_air'&&s.uiKind==='on_air'){recoveredAt=s.dt; break;}
    await sleep(120);
  }
  assert(failureSample,'never observed non-on_air after engine stop');
  let restoredBy='auto';
  if(recoveredAt===null){
    // restore via product start button (fault retry or start) if auto did not complete
    const kind=await page.getAttribute('.broadcast-action','data-broadcast-kind');
    if(kind==='fault'||kind==='stopped'||kind==='on_air'){await page.getByTestId('broadcast-main-action').click();}
    try{await page.waitForFunction(()=>document.querySelector('.broadcast-action')?.getAttribute('data-broadcast-kind')==='on_air'&&document.querySelector('[data-testid="broadcast-main-action"]')?.textContent?.trim()==='Остановить эфир',{timeout:40000}); restoredBy='ui'; recoveredAt=Date.now()-stopAt;}catch(e){restoredBy='failed';}
  }
  await sleep(1000);
  const after=await page.evaluate(async ({slug})=>{const r=await fetch(`/api/admin/stations/${slug}/station/state`,{credentials:'include'});const j=await r.json();return{stateStatus:j.status,state:j.state,desired:j.desired,reason:j.reason,operation_id:j.operation_id,phase:j.phase,active_operation:j.active_operation,last_operation:j.last_operation?{operation_id:j.last_operation.operation_id,phase:j.last_operation.phase,kind:j.last_operation.kind,outcome:j.last_operation.outcome}:null,uiKind:document.querySelector('.broadcast-action')?.getAttribute('data-broadcast-kind'),uiLabel:document.querySelector('[data-testid="broadcast-main-action"]')?.textContent?.trim(),uiErr:(document.querySelector('.broadcast-action__error')?.innerText||'').replace(/\s+/g,' ').trim(),uiHeroErr:(document.querySelector('.np-hero__error')?.innerText||'').replace(/\s+/g,' ').trim(),toasts:Array.from(document.querySelectorAll('.toast--error')).map(t=>(t.textContent||'').trim()),uiPill:(document.querySelector('.page-header__status')?.innerText||'').replace(/\s+/g,' ').trim()};},{slug});
  const afterPids=await pids();
  const vanillaSound={primary:await ffmpegDecode(`${PRIMARY}/vanilla-dream/radio.mp3`),reserve:await ffmpegDecode(`${RESERVE}/vanilla-dream/radio.mp3`)};
  const tempSound={primary:await ffmpegDecode(`${PRIMARY}/${slug}/radio.mp3`),reserve:await ffmpegDecode(`${RESERVE}/${slug}/radio.mp3`)};
  const vanillaPidOk=afterPids[0]===beforePids[0]&&afterPids[0]==='535065';
  const otherPidOk=afterPids[2]===beforePids[2]&&afterPids[3]===beforePids[3]&&afterPids[4]===beforePids[4]&&afterPids[5]===beforePids[5];
  const changes=[];let prev=null;for(const x of samples){const k=[x.stateStatus,x.reason,x.phase,x.uiKind,x.uiLabel,x.uiErr,x.uiHeroErr,x.uiPill,JSON.stringify(x.toasts)].join('|');if(k!==prev){changes.push(x);prev=k;}}
  assert(!vanillaPidOk===false,'vanilla pid changed');
  assert(otherPidOk,'station2/backends pids changed');
  assert(after.stateStatus==='on_air'&&after.uiKind==='on_air'&&after.uiErr===''&&after.uiHeroErr===''&&after.toasts.length===0,'not cleanly recovered '+JSON.stringify(after));
  assert(afterPids[1]!==beforePids[1],'temp liquidsoap PID did not change after failure recovery');
  assert(vanillaSound.primary.ok&&vanillaSound.primary.pcm_bytes>100000&&vanillaSound.reserve.ok&&vanillaSound.reserve.pcm_bytes>100000,'vanilla sound during recovery');
  assert(tempSound.primary.ok&&tempSound.primary.pcm_bytes>100000&&tempSound.reserve.ok&&tempSound.reserve.pcm_bytes>100000,'temp sound after recovery');
  out.checks={beforePids,beforeUi,failureSample:dismissKeys(failureSample),recoveredAtMs:recoveredAt,restoredBy,changes:changes.map(dismissKeys),after,afterPids,vanillaPidOk,otherPidOk,vanillaSound,tempSound,consoleErrors,pageErrors};
  out.verdict='PASS';
  function dismissKeys(o){return o;}
}catch(e){out.verdict='FAIL';out.error=String(e).slice(0,800);try{await shot(page,'prod-2.1.4-recheck-engine-error.png');}catch{}}
finally{out.finished_at=new Date().toISOString();fs.writeFileSync(path.join(TMP,'engine-results.json'),JSON.stringify(out,null,2));await ctx.close();await browser.close();}
console.log(JSON.stringify({verdict:out.verdict,error:out.error,checks:out.checks},null,2));
