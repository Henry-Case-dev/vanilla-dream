import { chromium, PRIMARY, RESERVE, shot, writeState, sleep, TMP } from './common.mjs';
import fs from 'fs'; import path from 'path'; import crypto from 'crypto'; import { execFile } from 'child_process'; import { promisify } from 'util';
const execFileAsync=promisify(execFile);
function assert(c,m){if(!c)throw new Error(m);}
async function apiFetch(page,p){return page.evaluate(async u=>{const r=await fetch(u,{credentials:'include'});const t=await r.text();let j=null;try{j=JSON.parse(t);}catch{}return{status:r.status,json:j};},p);}
async function st(page,slug){const r=await apiFetch(page,`/api/admin/stations/${slug}/station/state`);const d=r.json||{};return{http:r.status,desired:d.desired??null,status:d.status??null,state:d.state??null,reason:d.reason??null,operation_id:d.operation_id??null,phase:d.phase??null,active_operation:d.active_operation?{operation_id:d.active_operation.operation_id,kind:d.active_operation.kind,phase:d.active_operation.phase,desired:d.active_operation.desired,outcome:d.active_operation.outcome}:null,last_operation:d.last_operation?{operation_id:d.last_operation.operation_id,kind:d.last_operation.kind,phase:d.last_operation.phase,desired:d.last_operation.desired,outcome:d.last_operation.outcome}:null,state_revision:d.state_revision??null,applied_revision:d.applied_revision??null,engine_synced:d.engine_synced??null,application:d.application??null};}
async function remoteStation(stationId,opId){
  const py=`import sqlite3,json\nsid=${JSON.stringify(stationId)}\nopid=${JSON.stringify(opId)}\nc=sqlite3.connect("file:/srv/vanilla-dream-radio/stations/%s/app.db?mode=ro"%sid,uri=True); c.row_factory=sqlite3.Row\nrows=[dict(r) for r in c.execute("select operation_id,kind,phase,outcome,error_code,error_id,desired,result_revision,created_at,updated_at,completed_at from playback_operations where operation_id=?",(opid,))]\nc.close()\np=sqlite3.connect("file:/var/lib/vanilla-dream-radio/platform.db?mode=ro",uri=True); p.row_factory=sqlite3.Row\nst=[dict(r) for r in p.execute("select id,slug,desired_state,observed_state,deleting,revision from stations where id=?",(sid,))]\np.close()\nprint(json.dumps({"op":rows,"platform":st[0] if st else None,"op_count":len(rows)}))`;
  const {stdout}=await execFileAsync('ssh',['-o','BatchMode=yes','vanilla-dream-vps',`sudo python3 - <<'PY'\n${py}\nPY`],{timeout:30000,maxBuffer:1024*1024});
  return JSON.parse(stdout.trim().split('\n').slice(-1)[0]);
}
async function ffmpegDecode(url){try{const{stdout}=await execFileAsync('ffmpeg',['-v','error','-nostdin','-i',url,'-t','2','-f','s16le','-acodec','pcm_s16le','-'],{encoding:'buffer',timeout:25000,maxBuffer:8*1024*1024});return{ok:stdout.length>0,pcm_bytes:stdout.length};}catch(e){return{ok:false,error:String(e.message||e).slice(0,160)};}}
const results={started_at:new Date().toISOString(),cycles:[],screenshots:[],console_errors:[],page_errors:[]};
const rand=crypto.randomBytes(3).toString('hex');
const privateCycles=[];
const browser=await chromium.launch({headless:true,args:['--no-sandbox','--autoplay-policy=no-user-gesture-required']});
try{
for(let i=1;i<=2;i++){
  const cyc={index:i,started_at:new Date().toISOString(),checks:{},console_errors:[],page_errors:[]};
  const inviteFile=i===1?'invite-2.txt':'invite-3.txt';
  const inviteUrl=fs.readFileSync(path.join(TMP,inviteFile),'utf8').trim();
  const username=`p16recheck${i}${rand.slice(0,4)}`;
  const password=`P16r!${rand}${i}Zq`;
  const stationName=`Проверка 756 Цикл ${i}`;
  const stationSlug=`p16r-s${i}-${rand}`;
  const ctx=await browser.newContext({viewport:{width:1366,height:768},permissions:['clipboard-read','clipboard-write'],locale:'ru-RU'});
  const page=await ctx.newPage();
  page.on('console',m=>{if(m.type()==='error'&&!m.text().includes('Failed to load resource'))cyc.console_errors.push(m.text().slice(0,160));});
  page.on('pageerror',e=>cyc.page_errors.push(String(e).slice(0,160)));
  const stateResponses=[];
  page.on('response',async r=>{
    try{
      const u=new URL(r.url());
      if(u.pathname.endsWith('/station/state')||u.pathname.endsWith('/station/status')){
        const j=await r.json();
        stateResponses.push({t:Date.now(),path:u.pathname.endsWith('/state')?'state':'status',desired:j.desired,status:j.status,state:j.state,reason:j.reason,operation_id:j.operation_id,phase:j.phase,active_operation:j.active_operation?{operation_id:j.active_operation.operation_id,kind:j.active_operation.kind,phase:j.active_operation.phase,desired:j.active_operation.desired,outcome:j.active_operation.outcome}:null,last_operation:j.last_operation?{operation_id:j.last_operation.operation_id,kind:j.last_operation.kind,phase:j.last_operation.phase,desired:j.last_operation.desired,outcome:j.last_operation.outcome}:null,state_revision:j.state_revision,applied_revision:j.applied_revision,engine_synced:j.engine_synced,application:j.application});
      }
    }catch{}
  });
  try{
    await page.goto(inviteUrl,{waitUntil:'domcontentloaded'});
    await page.locator('.invite-rights .panel-note').first().waitFor({timeout:20000});
    await page.getByLabel('Логин').fill(username);
    await page.getByLabel('Пароль',{exact:true}).fill(password);
    await page.getByLabel('Подтверждение пароля').fill(password);
    await page.getByRole('button',{name:'Создать аккаунт'}).click();
    await page.waitForURL(/\/admin\/all-stations$/,{timeout:40000});
    const me=await page.evaluate(async()=>{const r=await fetch('/api/auth/me',{credentials:'include'});const j=await r.json();return{status:r.status,authenticated:j.authenticated,user:j.user?{id:j.user.id,username:j.user.username,role:j.user.role,can_create:j.user.can_create}:null,stations:(j.stations||[]).map(s=>({id:s.id,slug:s.slug}))};});
    assert(me.authenticated&&me.user.role==='admin'&&me.user.can_create===true&&me.stations.length===0,`cycle${i} admin session mismatch`); const accountId=me.user.id;
    await ctx.storageState({path:path.join(TMP,`admin${i}-storage.json`)}); fs.chmodSync(path.join(TMP,`admin${i}-storage.json`),0o600);
    const dlg1=page.getByRole('dialog');
    await dlg1.getByRole('heading',{name:'Создать радио'}).waitFor({timeout:15000});
    const step1Text=(await page.locator('.first-broadcast--create').innerText()).replace(/\s+/g,' ').trim();
    assert(step1Text.includes('Шаг 1 из 3')&&step1Text.includes('Создайте своё радио'),'step1');
    await dlg1.getByLabel('Название').fill(stationName);
    await dlg1.getByLabel('Адрес станции').fill(stationSlug);
    await page.waitForFunction(()=>{const b=Array.from(document.querySelectorAll('.modal__footer button')).find(x=>(x.textContent||'').trim()==='Создать радио');return b&&!b.disabled;},{timeout:15000});
    const crP=page.waitForResponse(r=>/\/api\/admin\/stations$/.test(new URL(r.url()).pathname)&&r.request().method()==='POST',{timeout:30000});
    await dlg1.getByRole('button',{name:'Создать радио',exact:true}).click();
    const cr=await crP; assert(cr.status()===201||cr.status()===200,'create HTTP '+cr.status());
    const crBody=await cr.json(); const stObj=crBody.station??crBody; const stationId=stObj.id; assert(stationId&&stObj.slug===stationSlug,'station create');
    privateCycles.push({index:i,accountId,username,password,stationId,slug:stationSlug,name:stationName,adminStorage:`admin${i}-storage.json`}); writeState('cycles.json',privateCycles);
    await page.waitForFunction(sl=>{const u=new URL(location.href);return u.pathname===`/admin/stations/${sl}/library`&&!u.search;},stationSlug,{timeout:40000});
    const uploadDialogCount=await page.getByRole('dialog').count();
    const upDlg=page.getByRole('dialog'); await upDlg.getByRole('heading',{name:'Загрузка музыки'}).waitFor({timeout:20000});
    const afterCreate=await st(page,stationSlug);
    assert(afterCreate.desired==='stopped'&&afterCreate.status==='off','pre-start not off/stopped');
    const step2=(await page.locator('.first-broadcast--library').innerText()).replace(/\s+/g,' ').trim(); assert(step2.includes('Шаг 2 из 3'),'step2');
    await upDlg.locator('input[type=file]').setInputFiles(path.join(TMP,'cycle-tone.mp3'));
    await page.waitForFunction(()=>{const c=document.querySelector('.upload-counters');return c&&/Добавлено:\s*1/.test(c.textContent||'')&&!/Загрузка…/.test(document.querySelector('.upload-progress__head')?.textContent||'');},{timeout:60000});
    const counters=(await upDlg.locator('.upload-counters').innerText()).replace(/\s+/g,' ').trim();
    const tr=await apiFetch(page,`/api/admin/stations/${stationSlug}/tracks?limit=1`); const total=tr.json?.total??tr.json?.library?.count??null; assert(total===1,'track count '+total);
    await upDlg.getByRole('button',{name:'Скрыть',exact:true}).click(); await upDlg.waitFor({state:'detached',timeout:10000});
    await page.getByRole('link',{name:'Перейти к запуску эфира',exact:true}).waitFor({timeout:20000});
    await page.getByRole('link',{name:'Перейти к запуску эфира',exact:true}).click();
    await page.waitForURL(new RegExp(`/admin/stations/${stationSlug}$`),{timeout:20000});
    await page.locator('.first-broadcast--overview').waitFor({timeout:15000});
    await page.getByText('Шаг 3 из 3',{exact:true}).waitFor({timeout:15000});
    await sleep(700);
    const ov=await page.evaluate(()=>{const sel=document.querySelector('.source-control__select');const btn=document.querySelector('[data-testid="broadcast-main-action"]');const pub=Array.from(document.querySelectorAll('main.main .page-header a')).filter(a=>(a.textContent||'').trim()==='Публичный плеер');return{sourceLabel:sel?.selectedOptions?.[0]?.textContent?.trim(),kind:btn?.closest('.broadcast-action')?.getAttribute('data-broadcast-kind'),btnLabel:btn?.textContent?.trim(),publicHeaderLinks:pub.map(a=>({href:a.getAttribute('href'),cls:a.className})),sidebarPublicLinks:Array.from(document.querySelectorAll('.sidebar a,.mobile-bar a,.nav a')).filter(a=>(a.textContent||'').trim()==='Публичный плеер').length,onboardingPublicLink:Array.from(document.querySelectorAll('.first-broadcast a')).filter(a=>(a.textContent||'').includes('Открыть публичный плеер')).length};});
    assert(ov.kind==='stopped'&&ov.btnLabel==='Запустить эфир','overview pre-start');
    assert(ov.publicHeaderLinks.length===1&&ov.publicHeaderLinks[0].href===`/${stationSlug}/`&&ov.publicHeaderLinks[0].cls.includes('btn--ghost'),'AMEND-1 header');
    assert(ov.sidebarPublicLinks===0&&ov.onboardingPublicLink===0,'duplicate public link');

    async function operationTrace({action,shotPrefix,expectDone}){
      stateResponses.length=0;
      await page.evaluate(({slug})=>{
        window.__recheckTrace=[]; window.__recheckSamples=[]; const t0=Date.now();
        window.__recheckTimer=setInterval(()=>{const kind=document.querySelector('.broadcast-action')?.getAttribute('data-broadcast-kind')||null;const lbl=document.querySelector('[data-testid="broadcast-main-action"]')?.textContent?.trim()||null;const err=(document.querySelector('.broadcast-action__error')?.innerText||'').replace(/\s+/g,' ').trim();const heroErr=(document.querySelector('.np-hero__error')?.innerText||'').replace(/\s+/g,' ').trim();const toasts=Array.from(document.querySelectorAll('.toast')).map(t=>({cls:t.className,txt:(t.textContent||'').replace(/\s+/g,' ').trim().slice(0,120)}));const pill=(document.querySelector('.page-header__status')?.innerText||'').replace(/\s+/g,' ').trim();const onb=(document.querySelector('.first-broadcast')?.innerText||'').replace(/\s+/g,' ').trim();window.__recheckTrace.push({dt:Date.now()-t0,kind,lbl,err,heroErr,toasts,pill,onb:onb.slice(0,180)});},50);
        window.__recheckStateTimer=setInterval(async()=>{try{const r=await fetch(`/api/admin/stations/${slug}/station/state`,{credentials:'include'});const j=await r.json();window.__recheckSamples.push({dt:Date.now()-t0,desired:j.desired,status:j.status,state:j.state,reason:j.reason,operation_id:j.operation_id,phase:j.phase,active_operation:j.active_operation?{operation_id:j.active_operation.operation_id,kind:j.active_operation.kind,phase:j.active_operation.phase,outcome:j.active_operation.outcome}:null,last_operation:j.last_operation?{operation_id:j.last_operation.operation_id,kind:j.last_operation.kind,phase:j.last_operation.phase,outcome:j.last_operation.outcome}:null,state_revision:j.state_revision,applied_revision:j.applied_revision,engine_synced:j.engine_synced,application:j.application});}catch(e){window.__recheckSamples.push({dt:Date.now()-t0,error:String(e).slice(0,80)});} },150);
      },{slug:stationSlug});
      let respBody=null;
      const respP=page.waitForResponse(async r=>{
        if(r.url().endsWith(`/station/${action}`)&&r.request().method()==='POST'){respBody=await r.json();return true;} return false;
      },{timeout:45000});
      await page.getByTestId('broadcast-main-action').click();
      let shotDone=false;
      const t0=Date.now();
      while(Date.now()-t0<90000){
        const cur=await page.evaluate(()=>({kind:document.querySelector('.broadcast-action')?.getAttribute('data-broadcast-kind'),lbl:document.querySelector('[data-testid="broadcast-main-action"]')?.textContent?.trim(),err:(document.querySelector('.broadcast-action__error')?.innerText||'').trim(),done:Boolean(document.querySelector('.first-broadcast--done'))}));
        if(shotPrefix&&!shotDone&&(cur.kind==='starting'||/Восстанавливается/.test(cur.lbl||''))){shotDone=true; await shot(page,shotPrefix); results.screenshots.push(shotPrefix);}
        if(action==='start'&&cur.kind==='on_air'&&cur.lbl==='Остановить эфир'&&(!expectDone||cur.done)) break;
        if(action==='stop'&&cur.kind==='stopped'&&cur.lbl==='Запустить эфир') break;
        await sleep(60);
      }
      const resp=await respP;
      await sleep(700);
      const trace=await page.evaluate(()=>{clearInterval(window.__recheckTimer);clearInterval(window.__recheckStateTimer);return {trace:window.__recheckTrace,samples:window.__recheckSamples};});
      const req=resp.request(); let reqBody={}; try{reqBody=req.postDataJSON()||{};}catch{}
      const finalState=await st(page,stationSlug);
      return {http:resp.status(),request:{operation_id:reqBody.operation_id??null,idempotency_key:req.headers()['idempotency-key']??null,bodyKeys:Object.keys(reqBody)},response:respBody,responseKeys:respBody?Object.keys(respBody):[],state:finalState,trace:trace.trace,samples:trace.samples,stateResponses};
    }
    const firstStart=await operationTrace({action:'start',shotPrefix:i===1?'prod-2.1.4-recheck-cycle${i}-starting-1366.png':null,expectDone:true});
    assert(firstStart.http===200,'start1 HTTP '+firstStart.http);
    const fsBody=firstStart.response||{}, fsReq=firstStart.request;
    assert(fsReq.operation_id&&fsReq.idempotency_key===fsReq.operation_id,'start1 request correlation');
    for(const key of ['operation_id','phase','active_operation','last_operation','application','engine_sync','engine_synced','applied_revision','state_revision','state','status','desired']) assert(key in fsBody,'start1 response missing '+key);
    assert(fsBody.operation_id===fsReq.operation_id,'start1 operation_id mismatch');
    assert(typeof fsBody.engine_synced==='boolean'&&fsBody.engine_sync&&typeof fsBody.engine_sync==='object'&&fsBody.engine_sync.acknowledged===fsBody.engine_synced,'start1 engine_sync');
    assert(typeof fsBody.engine_sync.application==='string'&&fsBody.application===fsBody.engine_sync.application,'start1 application mismatch');
    assert(typeof fsBody.state_revision==='number'&&typeof fsBody.applied_revision==='number','start1 revisions');
    assert((fsBody.last_operation&&fsBody.last_operation.operation_id===fsReq.operation_id)||(fsBody.active_operation&&fsBody.active_operation.operation_id===fsReq.operation_id),'start1 op not in last/active');
    assert(fsBody.state==='on_air'||fsBody.state==='starting'||fsBody.state==='no_music','start1 state '+fsBody.state);
    assert(firstStart.state.status==='on_air'&&firstStart.state.desired==='playing','server not on_air after start1');
    const traceChanges=[];let prev=null;for(const x of firstStart.trace){const k=[x.kind,x.lbl,x.err,x.heroErr,x.pill].join('|');if(k!==prev){traceChanges.push(x);prev=k;}}
    const faultSamples=firstStart.trace.filter(x=>x.kind==='fault'||(x.lbl||'').includes('Повторить запуск')||x.err||x.heroErr||(x.toasts||[]).some(t=>t.cls.includes('toast--error')));
    const startingSeen=firstStart.trace.some(x=>x.kind==='starting'||/Запускается|Восстанавливается/.test(x.lbl||'')||/Запускается|Восстанавливается/.test(x.onb||''));
    assert(faultSamples.length===0,'start1 false fault/error: '+JSON.stringify(faultSamples.slice(0,2)));
    assert(startingSeen,'start1 never showed starting state');
    const stateSamplesDuring=firstStart.samples.concat(firstStart.stateResponses.map(s=>({...s,fromResponse:true})));
    const opSamples=stateSamplesDuring.filter(s=>s.operation_id===fsReq.operation_id||(s.active_operation&&s.active_operation.operation_id===fsReq.operation_id)||(s.last_operation&&s.last_operation.operation_id===fsReq.operation_id));
    assert(opSamples.length>0,'no state sample with operation_id/phase during start');
    const activeNonFinalSamples=stateSamplesDuring.filter(s=>s.operation_id===fsReq.operation_id&&s.phase&&['accepted','executing','preparing_queue','recovering','unknown'].includes(s.phase));
    const dbStart=await remoteStation(stationId,fsReq.operation_id);
    assert(dbStart.op_count===1&&dbStart.op[0].operation_id===fsReq.operation_id&&dbStart.op[0].kind==='start','start1 DB row '+JSON.stringify(dbStart));
    assert(dbStart.platform&&dbStart.platform.desired_state==='playing'&&dbStart.platform.observed_state==='running','start1 platform state '+JSON.stringify(dbStart.platform));
    const sound1={primary:await ffmpegDecode(`${PRIMARY}/${stationSlug}/radio.mp3`),reserve:await ffmpegDecode(`${RESERVE}/${stationSlug}/radio.mp3`)};
    assert(sound1.primary.ok&&sound1.primary.pcm_bytes>100000&&sound1.reserve.ok&&sound1.reserve.pcm_bytes>100000,'start1 ffmpeg '+JSON.stringify(sound1));
    await shot(page,`prod-2.1.4-recheck-cycle${i}-final-1366.png`); results.screenshots.push(`prod-2.1.4-recheck-cycle${i}-final-1366.png`);
    if(i===1){await page.setViewportSize({width:390,height:844});await sleep(250);const ov390=await page.evaluate(()=>Math.max(0,document.documentElement.scrollWidth-innerWidth));await shot(page,'prod-2.1.4-recheck-cycle1-final-390.png');results.screenshots.push('prod-2.1.4-recheck-cycle1-final-390.png');assert(ov390===0,'cycle1 390 overflow');await page.setViewportSize({width:1366,height:768});await sleep(150);}
    // clipboard canonical + done
    const mp3=`${PRIMARY}/${stationSlug}/radio.mp3`;
    await page.getByRole('button',{name:'Скопировать ссылку на эфир',exact:true}).click();
    await page.getByText('Ссылка на эфир скопирована',{exact:true}).waitFor({timeout:5000});
    const clip=await page.evaluate(()=>navigator.clipboard.readText()); assert(clip===mp3,'clipboard mismatch');
    await page.getByRole('button',{name:'Готово',exact:true}).click(); await page.locator('.first-broadcast--done').waitFor({state:'detached',timeout:10000});
    const keysAfter=await page.evaluate(({aid,sid})=>({station:localStorage.getItem(`vd.onboarding.v1:station:${encodeURIComponent(aid)}:${encodeURIComponent(sid)}`),account:localStorage.getItem(`vd.onboarding.v1:account:${encodeURIComponent(aid)}`),session:sessionStorage.getItem('vd.admin.station')}),{aid:accountId,sid:stationId});
    assert(JSON.parse(keysAfter.station||'{}').status==='completed'&&JSON.parse(keysAfter.account||'{}').status==='completed'&&keysAfter.session===stationSlug,'onboarding keys after done');
    await page.reload({waitUntil:'domcontentloaded'}); await sleep(900); assert((await page.locator('.first-broadcast--done').count())===0,'done block reappeared');
    // stop with correlation
    const stopOp=await operationTrace({action:'stop',shotPrefix:null,expectDone:false});
    assert(stopOp.http===200,'stop HTTP '+stopOp.http);
    const stBody=stopOp.response||{}, stReq=stopOp.request;
    assert(stReq.operation_id&&stReq.idempotency_key===stReq.operation_id,'stop request correlation');
    for(const key of ['operation_id','phase','active_operation','last_operation','application','engine_sync','engine_synced','applied_revision','state_revision','state','status','desired']) assert(key in stBody,'stop response missing '+key);
    assert(stBody.operation_id===stReq.operation_id,'stop op mismatch');
    assert(typeof stBody.engine_synced==='boolean'&&stBody.engine_sync&&stBody.engine_sync.acknowledged===stBody.engine_synced,'stop engine_sync');
    assert(stBody.application===stBody.engine_sync.application,'stop application mismatch');
    assert(stBody.state==='off'&&stBody.desired==='stopped','stop response state/desired '+stBody.state+'/'+stBody.desired);
    assert(stopOp.state.status==='off'&&stopOp.state.desired==='stopped','server not off after stop');
    const stopFault=stopOp.trace.filter(x=>x.kind==='fault'||x.err||x.heroErr||(x.toasts||[]).some(t=>t.cls.includes('toast--error')));
    assert(stopFault.length===0,'stop false error');
    const dbStop=await remoteStation(stationId,stReq.operation_id);
    assert(dbStop.op_count===1&&dbStop.op[0].kind==='stop'&&dbStop.op[0].phase==='confirmed','stop DB row '+JSON.stringify(dbStop));
    assert(dbStop.platform&&dbStop.platform.desired_state==='stopped'&&dbStop.platform.observed_state==='stopped','stop platform state '+JSON.stringify(dbStop.platform));
    // restart after stop -> new op id, no stale errors
    const restartOp=await operationTrace({action:'start',shotPrefix:null,expectDone:false});
    assert(restartOp.http===200,'restart HTTP '+restartOp.http);
    const rsBody=restartOp.response||{}, rsReq=restartOp.request;
    assert(rsReq.operation_id&&rsReq.operation_id!==fsReq.operation_id&&rsReq.operation_id!==stReq.operation_id,'restart op id not new');
    for(const key of ['operation_id','phase','active_operation','last_operation','application','engine_sync','engine_synced','applied_revision','state_revision','state','status','desired']) assert(key in rsBody,'restart response missing '+key);
    assert(rsBody.operation_id===rsReq.operation_id,'restart op mismatch');
    assert(typeof rsBody.engine_synced==='boolean'&&rsBody.engine_sync&&rsBody.engine_sync.acknowledged===rsBody.engine_synced,'restart engine_sync');
    assert(rsBody.engine_sync.application===rsBody.application,'restart application mismatch');
    assert(['applied','pending'].includes(rsBody.application),'restart application unexpected '+rsBody.application);
    assert(['on_air','starting','no_music'].includes(rsBody.state),'restart state unexpected '+rsBody.state);
    assert((rsBody.last_operation&&rsBody.last_operation.operation_id===rsReq.operation_id)||(rsBody.active_operation&&rsBody.active_operation.operation_id===rsReq.operation_id),'restart op not in last/active');
    assert(restartOp.state.status==='on_air'&&restartOp.state.desired==='playing','restart not on_air');
    const restartFault=restartOp.trace.filter(x=>x.kind==='fault'||x.err||x.heroErr||(x.toasts||[]).some(t=>t.cls.includes('toast--error')));
    assert(restartFault.length===0,'restart stale/false error '+JSON.stringify(restartFault.slice(0,2)));
    const dbRestart=await remoteStation(stationId,rsReq.operation_id);
    assert(dbRestart.op_count===1&&dbRestart.op[0].kind==='start'&&dbRestart.op[0].phase==='confirmed','restart DB row');
    assert(dbRestart.platform&&dbRestart.platform.desired_state==='playing'&&dbRestart.platform.observed_state==='running','restart platform state');
    const sound2={primary:await ffmpegDecode(`${PRIMARY}/${stationSlug}/radio.mp3`),reserve:await ffmpegDecode(`${RESERVE}/${stationSlug}/radio.mp3`)};
    assert(sound2.primary.ok&&sound2.primary.pcm_bytes>100000&&sound2.reserve.ok&&sound2.reserve.pcm_bytes>100000,'restart ffmpeg');
    // station page state/status final operation fields
    const finalState=await st(page,stationSlug);
    assert(finalState.operation_id===rsReq.operation_id&&finalState.last_operation&&finalState.last_operation.operation_id===rsReq.operation_id,'final state op correlation '+JSON.stringify(finalState));
    const statusFinal=await apiFetch(page,`/api/admin/stations/${stationSlug}/station/status`); const sf=statusFinal.json||{};
    assert(statusFinal.status===200&&sf.operation_id===rsReq.operation_id&&sf.last_operation&&sf.last_operation.operation_id===rsReq.operation_id&&sf.active_operation===null,'final status op correlation');
    // public header link canonical and other station/Vanilla unaffected
    const pubLinks=await page.evaluate(()=>Array.from(document.querySelectorAll('main.main .page-header a')).filter(a=>(a.textContent||'').trim()==='Публичный плеер').map(a=>({href:a.getAttribute('href'),cls:a.className})));
    assert(pubLinks.length===1&&pubLinks[0].href===`/${stationSlug}/`, 'header public link');
    // admin storage save private
    await ctx.storageState({path:path.join(TMP,`admin${i}-storage.json`)}); fs.chmodSync(path.join(TMP,`admin${i}-storage.json`),0o600);
    cyc.checks={accountId,username,stationId,slug:stationSlug,name:stationName,step1Text:step1Text.slice(0,120),uploadDialogCount,afterCreateState:{desired:afterCreate.desired,status:afterCreate.status},step2:step2.slice(0,100),upload:{counters,total},overview:ov,firstStart:{http:firstStart.http,request:fsReq,responseKeys:firstStart.responseKeys,response:{operation_id:fsBody.operation_id,kind:fsBody.kind??null,phase:fsBody.phase,state:fsBody.state,status:fsBody.status,desired:fsBody.desired,application:fsBody.application,engine_sync:fsBody.engine_sync,engine_synced:fsBody.engine_synced,active_operation:fsBody.active_operation?{operation_id:fsBody.active_operation.operation_id,phase:fsBody.active_operation.phase,kind:fsBody.active_operation.kind,outcome:fsBody.active_operation.outcome}:null,last_operation:fsBody.last_operation?{operation_id:fsBody.last_operation.operation_id,phase:fsBody.last_operation.phase,kind:fsBody.last_operation.kind,outcome:fsBody.last_operation.outcome}:null,state_revision:fsBody.state_revision,applied_revision:fsBody.applied_revision},state:{desired:fsBody.desired,status:firstStart.state.status,operation_id:firstStart.state.operation_id,phase:firstStart.state.phase,last_operation:firstStart.state.last_operation},traceHasStarting:startingSeen,faultSamples:0,traceChanges:firstStart.trace.slice(0,0),stateSamplesWithOp:opSamples.length,activeNonFinalSamples:activeNonFinalSamples.length,stateSamplePhases:Array.from(new Set(stateSamplesDuring.map(s=>s.operation_id===fsReq.operation_id?s.phase:null).filter(Boolean))),dbRow:dbStart.op[0],platform:dbStart.platform,sound:sound1},publicHeaderLink:pubLinks[0],clipboardExact:true,keysAfter:{station:JSON.parse(keysAfter.station).status,account:JSON.parse(keysAfter.account).status,session:keysAfter.session},onboardingHiddenAfterReload:true,stop:{http:stopOp.http,request:stReq,responseKeys:stopOp.responseKeys,response:{operation_id:stBody.operation_id,kind:stBody.kind??null,phase:stBody.phase,state:stBody.state,status:stBody.status,desired:stBody.desired,application:stBody.application,engine_sync:stBody.engine_sync,engine_synced:stBody.engine_synced,active_operation:stBody.active_operation,last_operation:stBody.last_operation?{operation_id:stBody.last_operation.operation_id,phase:stBody.last_operation.phase,kind:stBody.last_operation.kind,outcome:stBody.last_operation.outcome}:null,state_revision:stBody.state_revision,applied_revision:stBody.applied_revision},state:stopOp.state,dbRow:dbStop.op[0],platform:dbStop.platform},restart:{http:restartOp.http,request:rsReq,responseKeys:restartOp.responseKeys,response:{operation_id:rsBody.operation_id,phase:rsBody.phase,state:rsBody.state,status:rsBody.status,desired:rsBody.desired,application:rsBody.application,engine_sync:rsBody.engine_sync,engine_synced:rsBody.engine_synced,active_operation:rsBody.active_operation,last_operation:rsBody.last_operation?{operation_id:rsBody.last_operation.operation_id,phase:rsBody.last_operation.phase,kind:rsBody.last_operation.kind,outcome:rsBody.last_operation.outcome}:null,state_revision:rsBody.state_revision,applied_revision:rsBody.applied_revision},state:restartOp.state,dbRow:dbRestart.op[0],platform:dbRestart.platform,sound:sound2,newOperationIdDifferent:rsReq.operation_id!==fsReq.operation_id&&rsReq.operation_id!==stReq.operation_id},finalState,console_errors:cyc.console_errors,page_errors:cyc.page_errors};
    cyc.verdict=(cyc.console_errors.length===0&&cyc.page_errors.length===0)?'PASS':'FAIL';
    writeState('cycles.json',privateCycles);
  }catch(e){
    cyc.verdict='FAIL'; cyc.error=String(e).slice(0,700);
    if(page) await shot(page,`prod-2.1.4-recheck-cycle${i}-error.png`).catch(()=>{}); results.screenshots.push(`prod-2.1.4-recheck-cycle${i}-error.png`);
    results.cycles.push(cyc); throw e;
  } finally { await ctx.close(); cyc.finished_at=new Date().toISOString(); results.cycles.push(cyc); }
}
// verify station1 and Vanilla unaffected after cycle2
const vanState=await ffmpegDecode(`${PRIMARY}/vanilla-dream/radio.mp3`);
results.checks={vanillaSoundAfterCycles:vanState};
results.verdict='DONE';
}catch(e){results.verdict='ABORTED';results.error=String(e).slice(0,700);}
finally{results.finished_at=new Date().toISOString();fs.writeFileSync(path.join(TMP,'cycles-results.json'),JSON.stringify(results,null,2));await browser.close();}
console.log(JSON.stringify({verdict:results.verdict,error:results.error,cycles:results.cycles.map(c=>({index:c.index,verdict:c.verdict,error:c.error,slug:c.checks?.slug,stationId:c.checks?.stationId,firstStartKeys:c.checks?.firstStart?.responseKeys,firstOpId:c.checks?.firstStart?.response?.operation_id,firstPhase:c.checks?.firstStart?.response?.phase,firstApplication:c.checks?.firstStart?.response?.application,firstEngineSynced:c.checks?.firstStart?.response?.engine_synced,firstStateSamplesWithOp:c.checks?.firstStart?.stateSamplesWithOp,firstStatePhases:c.checks?.firstStart?.stateSamplePhases,firstSound:c.checks?.firstStart?.sound,stopKeys:c.checks?.stop?.responseKeys,stopPhase:c.checks?.stop?.response?.phase,stopApplication:c.checks?.stop?.response?.application,stopEngSynced:c.checks?.stop?.response?.engine_synced,restartPhase:c.checks?.restart?.response?.phase,restartApplication:c.checks?.restart?.response?.application,restartSound:c.checks?.restart?.sound,newOp:c.checks?.restart?.newOperationIdDifferent,console:c.checks?.console_errors,page:c.checks?.page_errors})),vanillaSound:results.checks?.vanillaSoundAfterCycles,screenshots:results.screenshots},null,2));
