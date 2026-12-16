import { chromium, PRIMARY, RESERVE, shot, sleep, TMP, readState } from './common.mjs';
import fs from 'fs'; import path from 'path'; import { execFile } from 'child_process'; import { promisify } from 'util';
const execFileAsync=promisify(execFile);
function assert(c,m){if(!c)throw new Error(m);}
const cycles=readState('cycles.json'); const c1=cycles.find(c=>c.index===1), c2=cycles.find(c=>c.index===2); const slug=c1.slug, sid=c1.stationId, sid2=c2.stationId;
async function ssh(cmd){const{stdout,stderr}=await execFileAsync('ssh',['-o','BatchMode=yes','vanilla-dream-vps',cmd],{timeout:30000,maxBuffer:1024*1024});return{stdout:String(stdout||''),stderr:String(stderr||'')};}
async function ffmpegDecode(url){try{const{stdout}=await execFileAsync('ffmpeg',['-v','error','-nostdin','-i',url,'-t','2','-f','s16le','-acodec','pcm_s16le','-'],{encoding:'buffer',timeout:25000,maxBuffer:8*1024*1024});return{ok:stdout.length>0,pcm_bytes:stdout.length};}catch(e){return{ok:false,error:String(e.message||e).slice(0,160)};}}
async function icecastSources(){const r=await ssh("curl --noproxy '*' -s http://127.0.0.1:8101/status-json.xsl"); const j=JSON.parse(r.stdout); const src=j.icestats?.source; const arr=Array.isArray(src)?src:(src?[src]:[]); return arr.map(s=>({listenurl:s.listenurl,bitrate:s.bitrate,audio_info:s.audio_info,listeners:s.listeners}));}
async function pids(){const r=await ssh('systemctl show -p MainPID --value vanilla-dream-radio-liquidsoap@st_105239ab2e39 vanilla-dream-radio-liquidsoap@'+sid+' vanilla-dream-radio-liquidsoap@'+sid2+' vanilla-dream-radio-station@st_105239ab2e39 vanilla-dream-radio-station@'+sid+' vanilla-dream-radio-station@'+sid2); return r.stdout.trim().split(/\s+/);}
async function remoteState(opId,since){const py=`import sqlite3,json,subprocess\nsid=${JSON.stringify(sid)}\nopid=${JSON.stringify(opId)}\nsince=${JSON.stringify(since)}\nc=sqlite3.connect("file:/srv/vanilla-dream-radio/stations/%s/app.db?mode=ro"%sid,uri=True); c.row_factory=sqlite3.Row\nsettings={r["key"]:r["value"] for r in c.execute("select key,value from settings where key in ('bitrate','_platform_bitrate_restart_required','desired_state','state_revision','applied_revision')")}\nops=[dict(r) for r in c.execute("select operation_id,kind,phase,outcome,error_code,desired,result_revision,created_at,completed_at from playback_operations order by created_at")]\nevents=[dict(r) for r in c.execute("select at,level,message from events where message like '%перезапущен%' or message like '%битрейт%' order by at desc limit 5")] if c.execute("select 1 from sqlite_master where type='table' and name='events'").fetchone() else []\nc.close()\np=sqlite3.connect("file:/var/lib/vanilla-dream-radio/platform.db?mode=ro",uri=True); p.row_factory=sqlite3.Row\nplat=[dict(r) for r in p.execute("select id,slug,desired_state,observed_state,last_lifecycle_error,revision from stations where id in (?,?) order by id",(sid,${JSON.stringify(sid2)}))]\np.close()\nj=subprocess.run(["sudo","journalctl","-u","vanilla-dream-radio-liquidsoap@"+sid,"--since",since,"--no-pager"],capture_output=True,text=True).stdout\nstarts=sum(1 for line in j.splitlines() if "Started vanilla-dream-radio-liquidsoap@" in line)\nprint(json.dumps({"settings":settings,"ops":ops,"matching":[r for r in ops if r["operation_id"]==opid],"events":events,"platform":plat,"liquidsoap_started_count":starts}))`; const r=await ssh(`sudo python3 - <<'PY'\n${py}\nPY`); return JSON.parse(r.stdout.trim().split('\n').slice(-1)[0]);}
const out={started_at:new Date().toISOString(),screenshots:[],checks:{}};
const browser=await chromium.launch({headless:true,args:['--no-sandbox','--autoplay-policy=no-user-gesture-required']});
const ctx=await browser.newContext({viewport:{width:1366,height:768},locale:'ru-RU',storageState:path.join(TMP,'admin1-storage.json')});
const page=await ctx.newPage(); const consoleErrors=[],pageErrors=[];
page.on('console',m=>{if(m.type()==='error'&&!m.text().includes('Failed to load resource'))consoleErrors.push(m.text().slice(0,150));}); page.on('pageerror',e=>pageErrors.push(String(e).slice(0,150)));
try{
  await page.goto(`${PRIMARY}/admin/stations/${slug}/settings`,{waitUntil:'domcontentloaded'});
  await page.locator('.player-bar').waitFor({timeout:30000});
  await page.getByRole('heading',{name:'Вещание'}).waitFor({timeout:30000});
  await sleep(700);
  let beforePids=await pids(); let beforeSources=await icecastSources();
  let beforeState=await page.evaluate(async ({slug})=>{const r=await fetch(`/api/admin/stations/${slug}/station/state`,{credentials:'include'});const j=await r.json();return{desired:j.desired,status:j.status,state:j.state,operation_id:j.operation_id,phase:j.phase,last_operation:j.last_operation?{operation_id:j.last_operation.operation_id,phase:j.last_operation.phase}:null,bitrate:j.bitrate??null};},{slug});
  assert(beforeState.status==='on_air','station1 not on_air before bitrate test');
  // If a previous attempt left bitrate at 192, reset to 128 with a real operation-aware start so the main UI test is 128->192.
  let resetFrom192=false;
  const cfgNow=await page.evaluate(async ({slug})=>{const r=await fetch(`/api/admin/stations/${slug}/config`,{credentials:'include'});return await r.json();},{slug});
  if(Number(cfgNow.effective?.bitrate)!==128){
    resetFrom192=true;
    const meR=await page.evaluate(async()=>{const r=await fetch('/api/auth/me',{credentials:'include'});const j=await r.json();return{authenticated:j.authenticated,csrf:j.csrf_token||j.csrfToken};});
    const putR=await page.evaluate(async ({slug,revision,csrf})=>{const r=await fetch(`/api/admin/stations/${slug}/config`,{method:'PUT',credentials:'include',headers:{'Content-Type':'application/json','X-CSRF-Token':csrf},body:JSON.stringify({revision,bitrate:128})});const j=await r.json();return{status:r.status,runtime_apply:j.runtime_apply??j.runtimeApply??null};},{slug,revision:cfgNow.revision,csrf:meR.csrf});
    assert(putR.status===200&&putR.runtime_apply?.restart_required===true,'reset config failed '+JSON.stringify(putR));
    const opR='op_reset_'+Date.now().toString(16);
    const stR=await page.evaluate(async ({slug,opR,csrf})=>{const r=await fetch(`/api/admin/stations/${slug}/station/start`,{method:'POST',credentials:'include',headers:{'Content-Type':'application/json','X-CSRF-Token':csrf,'Idempotency-Key':opR},body:JSON.stringify({operation_id:opR})});return{status:r.status,body:await r.json().catch(()=>({}))};},{slug,opR,csrf:meR.csrf});
    assert(stR.status===200,'reset start failed');
    for(let k=0;k<80;k++){const q=await page.evaluate(async ({slug})=>{const r=await fetch(`/api/admin/stations/${slug}/station/state`,{credentials:'include'});const j=await r.json();return{status:j.status,last:j.last_operation?.operation_id,phase:j.last_operation?.phase};},{slug});if(q.status==='on_air'&&q.last===opR&&q.phase==='confirmed')break;await sleep(250);}
    await page.reload({waitUntil:'domcontentloaded'}); await page.getByRole('heading',{name:'Вещание'}).waitFor({timeout:30000}); await sleep(800);
  }
  out.checks.resetFrom192=resetFrom192;
  beforePids=await pids(); beforeSources=await icecastSources();
  beforeState=await page.evaluate(async ({slug})=>{const r=await fetch(`/api/admin/stations/${slug}/station/state`,{credentials:'include'});const j=await r.json();return{desired:j.desired,status:j.status,state:j.state,operation_id:j.operation_id,phase:j.phase,last_operation:j.last_operation?{operation_id:j.last_operation.operation_id,phase:j.last_operation.phase}:null,bitrate:j.bitrate??null};},{slug});
  assert(beforeState.status==='on_air','station1 not on_air after bitrate reset');
  // Settings UI change 128 -> 192, persist without restarting via UI button (then operation-aware start)
  const bitrateSelect=page.getByLabel('Битрейт',{exact:true});
  await bitrateSelect.waitFor({timeout:15000});
  await bitrateSelect.selectOption('192');
  const putP=page.waitForResponse(r=>/\/api\/admin\/stations\/[^/]+\/config$/.test(new URL(r.url()).pathname)&&r.request().method()==='PUT',{timeout:30000});
  await page.getByRole('button',{name:'Сохранить вещание',exact:true}).click();
  const dlg=page.getByRole('dialog'); await dlg.getByRole('heading',{name:'Изменить битрейт этой станции?'}).waitFor({timeout:10000});
  const dlgText=(await dlg.innerText()).replace(/\s+/g,' ').trim();
  assert(dlgText.includes('изменится с 128 на 192')&&dlgText.includes('только эту станцию')&&dlgText.includes('Другие станции не затронуты'),'bitrate dialog text');
  await dlg.getByRole('button',{name:'Сохранить',exact:true}).click();
  const putResp=await putP; const putBody=await putResp.json(); assert(putResp.status()===200,'config PUT HTTP '+putResp.status());
  const runtimeApply=putBody.runtime_apply??putBody.runtimeApply??null;
  assert(runtimeApply&&runtimeApply.applied===true&&runtimeApply.restart_required===true,'runtime_apply restart_required '+JSON.stringify(runtimeApply));
  await dlg.waitFor({state:'detached',timeout:10000}); await sleep(600);
  const since=(new Date(Date.now()-5000)).toISOString().slice(0,19).replace('T',' ');
  const afterConfig=await remoteState('__none__',since);
  assert(afterConfig.settings._platform_bitrate_restart_required==='1','flag not set');
  assert(afterConfig.settings.bitrate==='192','station setting bitrate not 192');
  const midPids=await pids();
  const midSources=await icecastSources();
  // check UI warning state / retry button text
  const uiAfterSave=await page.evaluate(()=>({bodyHasRestartHint:document.body.innerText.includes('перезапуск')||document.body.innerText.includes('Перезапустить эфир'),retryButton:Array.from(document.querySelectorAll('button')).map(b=>(b.textContent||'').trim()).find(t=>t.includes('Перезапустить эфир'))||null}));
  // operation-aware start through real gateway/browser context
  const me=await page.evaluate(async()=>{const r=await fetch('/api/auth/me',{credentials:'include'});const j=await r.json();return{authenticated:j.authenticated,csrf:j.csrf_token||j.csrfToken};});
  assert(me.authenticated,'admin1 auth lost');
  const opId='op_bitrate_'+Date.now().toString(16)+Math.random().toString(16).slice(2,6);
  const startIso=(new Date(Date.now()-1000)).toISOString().slice(0,19).replace('T',' ');
  const funcStart=Date.now();
  const opResp=await page.evaluate(async ({slug,opId,csrf})=>{const r=await fetch(`/api/admin/stations/${slug}/station/start`,{method:'POST',credentials:'include',headers:{'Content-Type':'application/json','X-CSRF-Token':csrf,'Idempotency-Key':opId},body:JSON.stringify({operation_id:opId})}); const t=await r.text(); let j=null;try{j=JSON.parse(t);}catch{} return{status:r.status,body:j};},{slug,opId,csrf:me.csrf});
  assert(opResp.status===200,'op start HTTP '+opResp.status);
  const b=opResp.body;
  for(const key of ['operation_id','phase','active_operation','last_operation','application','engine_sync','engine_synced','applied_revision','state_revision','state','status','desired']) assert(key in b,'op start missing '+key);
  assert(b.operation_id===opId,'op start op id mismatch'); assert(b.desired==='playing','op start desired '+b.desired);
  assert(['preparing_queue','recovering','confirmed'].includes(b.phase),'op start phase '+b.phase);
  assert(b.last_operation&&b.last_operation.operation_id===opId&&b.last_operation.phase===b.phase,'op start last operation');
  assert(b.engine_sync&&typeof b.engine_synced==='boolean'&&b.engine_sync.acknowledged===b.engine_synced&&b.application===b.engine_sync.application,'op start sync contract');
  assert(typeof b.state_revision==='number'&&typeof b.applied_revision==='number','op start revisions');
  // wait final confirmation on_air + confirmed operation id
  let finalState=null;
  for(let k=0;k<80;k++){
    finalState=await page.evaluate(async ({slug})=>{const r=await fetch(`/api/admin/stations/${slug}/station/state`,{credentials:'include'});const j=await r.json();return{desired:j.desired,status:j.status,state:j.state,reason:j.reason,operation_id:j.operation_id,phase:j.phase,active_operation:j.active_operation,last_operation:j.last_operation?{operation_id:j.last_operation.operation_id,phase:j.last_operation.phase,kind:j.last_operation.kind,outcome:j.last_operation.outcome}:null,state_revision:j.state_revision,applied_revision:j.applied_revision,bitrate:j.bitrate??null};},{slug});
    if(finalState.status==='on_air'&&finalState.last_operation?.operation_id===opId&&finalState.last_operation?.phase==='confirmed') break;
    await sleep(250);
  }
  assert(finalState.status==='on_air'&&finalState.desired==='playing'&&finalState.last_operation?.operation_id===opId&&finalState.last_operation?.phase==='confirmed','bitrate op final state '+JSON.stringify(finalState));
  const finalInfo=await remoteState(opId,startIso);
  assert(finalInfo.matching.length===1&&finalInfo.matching[0].kind==='start'&&finalInfo.matching[0].phase==='confirmed'&&finalInfo.matching[0].outcome==='on_air','bitrate op DB row '+JSON.stringify(finalInfo.matching));
  assert(finalInfo.settings._platform_bitrate_restart_required===undefined||finalInfo.settings._platform_bitrate_restart_required===null||finalInfo.settings._platform_bitrate_restart_required==='','flag not cleared: '+JSON.stringify(finalInfo.settings));
  assert(finalInfo.liquidsoap_started_count===1,'temp liquidsoap restart count '+finalInfo.liquidsoap_started_count);
  const plat1=finalInfo.platform.find(s=>s.id===sid), plat2=finalInfo.platform.find(s=>s.id===sid2);
  assert(plat1&&plat1.desired_state==='playing'&&plat1.observed_state==='running'&&plat1.last_lifecycle_error===null,'platform temp1 state '+JSON.stringify(plat1));
  assert(plat2&&plat2.desired_state==='playing'&&plat2.observed_state==='running'&&plat2.last_lifecycle_error===null,'platform temp2 changed '+JSON.stringify(plat2));
  const afterPids=await pids(); const afterSources=await icecastSources();
  const tempSrc=afterSources.find(s=>String(s.listenurl||'').includes('/s-'+sid+'.mp3'));
  const vanillaSrc=afterSources.find(s=>String(s.listenurl||'').includes('/s-st_105239ab2e39.mp3'));
  const midTemp=midSources.find(s=>String(s.listenurl||'').includes('/s-'+sid+'.mp3'));
  const midVanilla=midSources.find(s=>String(s.listenurl||'').includes('/s-st_105239ab2e39.mp3'));
  const bitrateOf=src=>src?(src.bitrate!==undefined&&src.bitrate!==null?String(src.bitrate):(String(src.audio_info||'').match(/bitrate=(\d+)/)?.[1]??null)):null;
  assert(tempSrc&&bitrateOf(tempSrc)==='192'&&String(tempSrc.audio_info||'').includes('bitrate=192'),'temp icecast not 192 '+JSON.stringify(tempSrc));
  assert(vanillaSrc&&bitrateOf(vanillaSrc)==='128','vanilla icecast bitrate changed '+JSON.stringify(vanillaSrc));
  // pids order: vanilla liq, temp1 liq, temp2 liq, vanilla backend, temp1 backend, temp2 backend
  assert(afterPids[0]===beforePids[0]&&afterPids[0]==='535065','vanilla liquidsoap PID changed '+JSON.stringify({before:beforePids,after:afterPids}));
  assert(midPids[1]===beforePids[1],'temp1 liq restarted during config save '+JSON.stringify({before:beforePids,mid:midPids}));
  assert(afterPids[1]!==beforePids[1],'temp1 liq PID did not change after op start');
  assert(afterPids[2]===beforePids[2]&&beforePids[2]===midPids[2],'temp2 liquidsoap PID changed');
  assert(afterPids[3]===beforePids[3]&&afterPids[4]===beforePids[4]&&afterPids[5]===beforePids[5],'station backend PIDs changed');
  // ff/ffprobe temp 192 bitrate + sound vanilla
  const tempSound={primary:await ffmpegDecode(`${PRIMARY}/${slug}/radio.mp3`),reserve:await ffmpegDecode(`${RESERVE}/${slug}/radio.mp3`)};
  assert(tempSound.primary.ok&&tempSound.primary.pcm_bytes>100000&&tempSound.reserve.ok&&tempSound.reserve.pcm_bytes>100000,'temp sound after bitrate '+JSON.stringify(tempSound));
  let ffprobe=null; try{const{stdout}=await execFileAsync('ffprobe',['-v','error','-select_streams','a:0','-show_entries','stream=bit_rate','-of','default=nw=1:nk=1',`${PRIMARY}/${slug}/radio.mp3`],{timeout:15000}); ffprobe=String(stdout).trim();}catch(e){ffprobe='error';}
  const vanSound=await ffmpegDecode(`${PRIMARY}/vanilla-dream/radio.mp3`); assert(vanSound.ok&&vanSound.pcm_bytes>100000,'vanilla sound');
  // reload settings page to see actual bitrate 192 via UI
  await page.reload({waitUntil:'domcontentloaded'}); await page.getByRole('heading',{name:'Вещание'}).waitFor({timeout:30000}); await sleep(900);
  const actualText=(await page.locator('body').innerText()).replace(/\s+/g,' ').trim();
  const actualBitrateShown=actualText.includes('Фактический битрейт: 192')||actualText.includes('192 кбит/с');
  await shot(page,'prod-2.1.4-recheck-bitrate-192-1366.png'); out.screenshots.push('prod-2.1.4-recheck-bitrate-192-1366.png');
  out.checks={beforeState,beforePids,beforeSources,mids:{pids:midPids,sources:midSources},put:{status:putResp.status,keys:Object.keys(putBody),runtime_apply:runtimeApply},configFlagAfterSave:afterConfig.settings,eventsAfterConfig:afterConfig.events,uiAfterSave,opStart:{request:{operation_id:opId,idempotency_key:opId},status:opResp.status,responseKeys:Object.keys(b),response:{operation_id:b.operation_id,phase:b.phase,state:b.state,status:b.status,desired:b.desired,application:b.application,engine_sync:b.engine_sync,engine_synced:b.engine_synced,active_operation:b.active_operation?{operation_id:b.active_operation.operation_id,phase:b.active_operation.phase,kind:b.active_operation.kind,outcome:b.active_operation.outcome}:null,last_operation:b.last_operation?{operation_id:b.last_operation.operation_id,phase:b.last_operation.phase,kind:b.last_operation.kind,outcome:b.last_operation.outcome}:null,state_revision:b.state_revision,applied_revision:b.applied_revision}},finalState,db:{matching:finalInfo.matching,settings:finalInfo.settings,events:finalInfo.events,liquidsoap_started_count:finalInfo.liquidsoap_started_count,platform:finalInfo.platform},afterPids,afterSources,tempSource:tempSrc,vanillaSource:vanillaSrc,midTempSource:midTemp,midVanillaSource:midVanilla,tempSound,ffprobeTempBitrate:ffprobe,vanillaSound:vanSound,actualBitrateShown,consoleErrors,pageErrors};
  out.verdict='PASS';
}catch(e){out.verdict='FAIL';out.error=String(e).slice(0,800);try{await shot(page,'prod-2.1.4-recheck-bitrate-error.png');}catch{}}
finally{out.finished_at=new Date().toISOString();fs.writeFileSync(path.join(TMP,'bitrate-results.json'),JSON.stringify(out,null,2));await ctx.close();await browser.close();}
console.log(JSON.stringify({verdict:out.verdict,error:out.error,checks:out.checks&&{put:out.checks.put,configFlagAfterSave:out.checks.configFlagAfterSave,uiAfterSave:out.checks.uiAfterSave,opStart:out.checks.opStart,finalState:out.checks.finalState,db:{matching:out.checks.db?.matching,settings:out.checks.db?.settings,events:out.checks.db?.events,liquidsoap_started_count:out.checks.db?.liquidsoap_started_count,platform:out.checks.db?.platform},beforePids:out.checks.beforePids,mids:out.checks.mids?.pids,afterPids:out.checks.afterPids,tempSource:out.checks.tempSource,vanillaSource:out.checks.vanillaSource,tempSound:out.checks.tempSound,ffprobeTempBitrate:out.checks.ffprobeTempBitrate,vanillaSound:out.checks.vanillaSound,actualBitrateShown:out.checks.actualBitrateShown,consoleErrors:out.checks.consoleErrors,pageErrors:out.checks.pageErrors},screenshots:out.screenshots},null,2));
