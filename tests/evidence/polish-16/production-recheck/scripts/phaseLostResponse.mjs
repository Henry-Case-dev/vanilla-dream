import { chromium, PRIMARY, RESERVE, shot, sleep, TMP, readState } from './common.mjs';
import fs from 'fs'; import path from 'path'; import { execFile } from 'child_process'; import { promisify } from 'util';
const execFileAsync=promisify(execFile);
function assert(c,m){if(!c)throw new Error(m);}
const cycles=readState('cycles.json'); const c1=cycles.find(c=>c.index===1); const slug=c1.slug, stationId=c1.stationId;
async function ssh(cmd){const{stdout,stderr}=await execFileAsync('ssh',['-o','BatchMode=yes','vanilla-dream-vps',cmd],{timeout:30000,maxBuffer:1024*1024});return{stdout:String(stdout||''),stderr:String(stderr||'')};}
async function remoteInfo(opId,sinceIso){
  const py=`import sqlite3,json,subprocess\nsid=${JSON.stringify(stationId)}\nopid=${JSON.stringify(opId)}\nsince=${JSON.stringify(sinceIso)}\nc=sqlite3.connect("file:/srv/vanilla-dream-radio/stations/%s/app.db?mode=ro"%sid,uri=True); c.row_factory=sqlite3.Row\nrows=[dict(r) for r in c.execute("select operation_id,kind,phase,outcome,error_code,error_id,desired,result_revision,created_at,completed_at from playback_operations order by created_at")]\nc.close()\npid=subprocess.run(["systemctl","show","-p","MainPID","--value","vanilla-dream-radio-liquidsoap@"+sid],capture_output=True,text=True).stdout.strip()\nj=subprocess.run(["sudo","journalctl","-u","vanilla-dream-radio-liquidsoap@"+sid,"--since",since,"--no-pager"],capture_output=True,text=True).stdout\nstarts=sum(1 for line in j.splitlines() if "Started vanilla-dream-radio-liquidsoap@" in line)\nplatform=None\np=sqlite3.connect("file:/var/lib/vanilla-dream-radio/platform.db?mode=ro",uri=True); p.row_factory=sqlite3.Row\nr=p.execute("select id,slug,desired_state,observed_state,deleting,revision from stations where id=?",(sid,)).fetchone(); platform=dict(r) if r else None; p.close()\nprint(json.dumps({"allOps":rows,"matching":[r for r in rows if r["operation_id"]==opid],"liquidsoap_pid":pid,"liquidsoap_started_count":starts,"platform":platform}))`;
  const {stdout}=await ssh(`sudo python3 - <<'PY'\n${py}\nPY`);
  return JSON.parse(stdout.trim().split('\n').slice(-1)[0]);
}
async function ffmpegDecode(url){try{const{stdout}=await execFileAsync('ffmpeg',['-v','error','-nostdin','-i',url,'-t','2','-f','s16le','-acodec','pcm_s16le','-'],{encoding:'buffer',timeout:25000,maxBuffer:8*1024*1024});return{ok:stdout.length>0,pcm_bytes:stdout.length};}catch(e){return{ok:false,error:String(e.message||e).slice(0,160)};}}
const out={started_at:new Date().toISOString(),screenshots:[],checks:{}};
const browser=await chromium.launch({headless:true,args:['--no-sandbox','--autoplay-policy=no-user-gesture-required']});
const ctx=await browser.newContext({viewport:{width:1366,height:768},locale:'ru-RU',permissions:['clipboard-read','clipboard-write'],storageState:path.join(TMP,'admin1-storage.json')});
const page=await ctx.newPage();
const consoleErrors=[],pageErrors=[];page.on('console',m=>{if(m.type()==='error'&&!m.text().includes('Failed to load resource'))consoleErrors.push(m.text().slice(0,150));});page.on('pageerror',e=>pageErrors.push(String(e).slice(0,150)));
try{
  await page.goto(`${PRIMARY}/admin/stations/${slug}`,{waitUntil:'domcontentloaded'});
  await page.waitForFunction(()=>document.querySelector('.broadcast-action')?.getAttribute('data-broadcast-kind')==='on_air',{timeout:30000}); await sleep(700);
  // normal stop first
  const stopP=page.waitForResponse(r=>r.url().endsWith('/station/stop')&&r.request().method()==='POST',{timeout:45000});
  await page.getByTestId('broadcast-main-action').click(); const stopResp=await stopP; const stopBody=await stopResp.json();
  await page.waitForFunction(()=>document.querySelector('.broadcast-action')?.getAttribute('data-broadcast-kind')==='stopped'&&document.querySelector('[data-testid="broadcast-main-action"]')?.textContent?.trim()==='Запустить эфир',{timeout:45000});
  await sleep(1200);
  const stopCheck=await remoteInfo(stopBody.operation_id,new Date(Date.now()-5000).toISOString().slice(0,19).replace('T',' '));
  assert(stopCheck.platform?.desired_state==='stopped'&&stopCheck.platform?.observed_state==='stopped','not stopped before lost-response');
  const beforeInfo=await remoteInfo(stopBody.operation_id,new Date(Date.now()-5000).toISOString().slice(0,19).replace('T',' '));
  // intercept start: server processes, response lost
  const pattern=`**/api/admin/stations/${slug}/station/start`;
  let routeHits=0, reqInfo=null, serverResp=null;
  await page.route(pattern,async route=>{
    if(route.request().method()!=='POST'){await route.continue();return;}
    routeHits++;
    let b={}; try{b=route.request().postDataJSON()||{};}catch{}
    reqInfo={operation_id:b.operation_id??null,idempotency_key:route.request().headers()['idempotency-key']??null};
    try{ const resp=await route.fetch(); let body=null; try{body=await resp.json();}catch{} serverResp={status:resp.status(),body}; }catch(e){ serverResp={error:String(e).slice(0,150)}; }
    await route.abort('failed');
  });
  const clickIso=new Date().toISOString();
  await page.evaluate(()=>{window.__lrt=[];window.__lrt0=Date.now();window.__lrtTimer=setInterval(()=>{const kind=document.querySelector('.broadcast-action')?.getAttribute('data-broadcast-kind')||null;const lbl=document.querySelector('[data-testid="broadcast-main-action"]')?.textContent?.trim()||null;const err=(document.querySelector('.broadcast-action__error')?.innerText||'').replace(/\s+/g,' ').trim();const heroErr=(document.querySelector('.np-hero__error')?.innerText||'').replace(/\s+/g,' ').trim();const toasts=Array.from(document.querySelectorAll('.toast')).map(t=>({cls:t.className,txt:(t.textContent||'').replace(/\s+/g,' ').trim().slice(0,100)}));const pill=(document.querySelector('.page-header__status')?.innerText||'').replace(/\s+/g,' ').trim();const refresh=Array.from(document.querySelectorAll('.broadcast-action button')).some(b=>(b.textContent||'').trim()==='Обновить');window.__lrt.push({dt:Date.now()-window.__lrt0,kind,lbl,err,heroErr,toasts,pill,refresh});},50);});
  await page.getByTestId('broadcast-main-action').click();
  let unknownShot=false, unknownAt=null, onairAt=null;
  const t0=Date.now();
  while(Date.now()-t0<40000){
    const cur=await page.evaluate(()=>({kind:document.querySelector('.broadcast-action')?.getAttribute('data-broadcast-kind'),lbl:document.querySelector('[data-testid="broadcast-main-action"]')?.textContent?.trim(),err:(document.querySelector('.broadcast-action__error')?.innerText||'').trim(),toasts:Array.from(document.querySelectorAll('.toast--error')).length,refresh:Array.from(document.querySelectorAll('.broadcast-action button')).some(b=>(b.textContent||'').trim()==='Обновить')}));
    if(cur.kind==='unknown'&&!unknownShot){unknownShot=true;unknownAt=Date.now()-t0;await shot(page,'prod-2.1.4-recheck-lost-response-unknown-1366.png');out.screenshots.push('prod-2.1.4-recheck-lost-response-unknown-1366.png');}
    if(cur.kind==='on_air'&&cur.lbl==='Остановить эфир'){onairAt=Date.now()-t0;break;}
    await sleep(80);
  }
  let confirmedBy='auto';
  if(onairAt===null){
    // if unknown waiting and server already on_air, click refresh
    const refreshBtn=page.getByRole('button',{name:'Обновить',exact:true}).first();
    if(await refreshBtn.isVisible().catch(()=>false)){await refreshBtn.click(); confirmedBy='refresh'; await page.waitForFunction(()=>document.querySelector('.broadcast-action')?.getAttribute('data-broadcast-kind')==='on_air'&&document.querySelector('[data-testid="broadcast-main-action"]')?.textContent?.trim()==='Остановить эфир',{timeout:15000}); onairAt=Date.now()-t0;}
  }
  assert(onairAt!==null,'lost-response start never confirmed on_air');
  await sleep(600);
  const trace=await page.evaluate(()=>{clearInterval(window.__lrtTimer);return window.__lrt;});
  const changes=[];let prev=null;for(const x of trace){const k=[x.kind,x.lbl,x.err,x.heroErr,JSON.stringify(x.toasts),x.pill,x.refresh].join('|');if(k!==prev){changes.push(x);prev=k;}}
  const falseSuccessBeforeConfirm=trace.some(x=>x.kind==='on_air'&&false);
  const errors=trace.filter(x=>x.err||x.heroErr||(x.toasts||[]).some(t=>t.cls.includes('toast--error')));
  assert(routeHits===1,'route hits '+routeHits);
  assert(reqInfo&&reqInfo.operation_id&&reqInfo.idempotency_key===reqInfo.operation_id,'request correlation');
  assert(errors.length===0,'UI false error during lost response '+JSON.stringify(errors.slice(0,2)));
  assert(unknownShot||trace.some(x=>x.kind==='starting'||/Запускается|Восстанавливается/.test(x.lbl||'')),'not unknown/non-final');
  const afterInfo=await remoteInfo(reqInfo.operation_id,new Date(Date.now()-5000).toISOString().slice(0,19).replace('T',' '));
  const matching=afterInfo.matching;
  assert(matching.length===1,'operation rows for id '+matching.length);
  const newOpsSince=afterInfo.allOps.filter(r=>new Date(r.created_at).getTime()>=new Date(clickIso).getTime()-2000);
  assert(newOpsSince.length===1,'new ops in window '+newOpsSince.length);
  assert(matching[0].kind==='start'&&matching[0].phase==='confirmed'&&matching[0].outcome==='on_air','operation row '+JSON.stringify(matching[0]));
  assert(afterInfo.platform?.desired_state==='playing'&&afterInfo.platform?.observed_state==='running','platform after lost response');
  assert(afterInfo.liquidsoap_started_count===1,'liquidsoap start count '+afterInfo.liquidsoap_started_count);
  await shot(page,'prod-2.1.4-recheck-lost-response-onair-1366.png');out.screenshots.push('prod-2.1.4-recheck-lost-response-onair-1366.png');
  const finalState=await page.evaluate(async ({slug})=>{const r=await fetch(`/api/admin/stations/${slug}/station/state`,{credentials:'include'});const j=await r.json();return{desired:j.desired,status:j.status,state:j.state,reason:j.reason,operation_id:j.operation_id,phase:j.phase,active_operation:j.active_operation,last_operation:j.last_operation?{operation_id:j.last_operation.operation_id,phase:j.last_operation.phase,kind:j.last_operation.kind,outcome:j.last_operation.outcome}:null,state_revision:j.state_revision,applied_revision:j.applied_revision};},{slug});
  assert(finalState.status==='on_air'&&finalState.desired==='playing'&&finalState.last_operation?.operation_id===reqInfo.operation_id,'final state '+JSON.stringify(finalState));
  const sound={primary:await ffmpegDecode(`${PRIMARY}/${slug}/radio.mp3`),reserve:await ffmpegDecode(`${RESERVE}/${slug}/radio.mp3`)};
  assert(sound.primary.ok&&sound.primary.pcm_bytes>100000&&sound.reserve.ok&&sound.reserve.pcm_bytes>100000,'lost-response sound');
  const finalUi=await page.evaluate(()=>({kind:document.querySelector('.broadcast-action')?.getAttribute('data-broadcast-kind'),label:document.querySelector('[data-testid="broadcast-main-action"]')?.textContent?.trim(),err:document.querySelectorAll('.broadcast-action__error').length,heroErr:document.querySelectorAll('.np-hero__error').length,toasts:document.querySelectorAll('.toast--error').length,pill:(document.querySelector('.page-header__status')?.innerText||'').replace(/\s+/g,' ').trim()}));
  out.checks={routeHits,request:reqInfo,serverResponse:{status:serverResp?.status,keys:serverResp?.body?Object.keys(serverResp.body):null,operation_id:serverResp?.body?.operation_id??null,phase:serverResp?.body?.phase??null,state:serverResp?.body?.state??null,status:serverResp?.body?.status??null,desired:serverResp?.body?.desired??null,application:serverResp?.body?.application??null,engine_sync:serverResp?.body?.engine_sync??null,engine_synced:serverResp?.body?.engine_synced??null,active_operation:serverResp?.body?.active_operation??null,last_operation:serverResp?.body?.last_operation?{operation_id:serverResp.body.last_operation.operation_id,phase:serverResp.body.last_operation.phase,kind:serverResp.body.last_operation.kind,outcome:serverResp.body.last_operation.outcome}:null,state_revision:serverResp?.body?.state_revision??null,applied_revision:serverResp?.body?.applied_revision??null},unknownSeen:unknownShot,unknownAtMs:unknownAt,onairAtMs:onairAt,confirmedBy,traceChanges:changes,errorsNone:errors.length===0,matchingOps:matching.length,newOpsInWindow:newOpsSince.length,opRow:matching[0],platform:afterInfo.platform,liquidsoapPidBefore:beforeInfo.liquidsoap_pid,liquidsoapPidAfter:afterInfo.liquidsoap_pid,liquidsoapStartedCount:afterInfo.liquidsoap_started_count,finalState,finalUi,sound,consoleErrors,pageErrors};
  out.verdict='PASS';
}catch(e){out.verdict='FAIL';out.error=String(e).slice(0,700);try{await shot(page,'prod-2.1.4-recheck-lost-response-error.png');}catch{}}
finally{await page.unroute(`**/api/admin/stations/${slug}/station/start`).catch(()=>{});out.finished_at=new Date().toISOString();fs.writeFileSync(path.join(TMP,'lost-response-results.json'),JSON.stringify(out,null,2));await ctx.close();await browser.close();}
console.log(JSON.stringify({verdict:out.verdict,error:out.error,checks:out.checks&&{routeHits:out.checks.routeHits,request:out.checks.request,serverResponse:out.checks.serverResponse,unknownSeen:out.checks.unknownSeen,unknownAtMs:out.checks.unknownAtMs,onairAtMs:out.checks.onairAtMs,confirmedBy:out.checks.confirmedBy,traceChanges:out.checks.traceChanges,errorsNone:out.checks.errorsNone,matchingOps:out.checks.matchingOps,newOpsInWindow:out.checks.newOpsInWindow,opRow:out.checks.opRow,platform:out.checks.platform,liquidsoapPidBefore:out.checks.liquidsoapPidBefore,liquidsoapPidAfter:out.checks.liquidsoapPidAfter,liquidsoapStartedCount:out.checks.liquidsoapStartedCount,finalUi:out.checks.finalUi,sound:out.checks.sound,consoleErrors:out.checks.consoleErrors,pageErrors:out.checks.pageErrors},screenshots:out.screenshots},null,2));
