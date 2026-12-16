import { chromium, PRIMARY, RESERVE, shot, sleep, TMP, readState } from './common.mjs';
import fs from 'fs'; import path from 'path'; import { execFile } from 'child_process'; import { promisify } from 'util';
const execFileAsync=promisify(execFile);
function assert(c,m){if(!c)throw new Error(m);}
const cycles=readState('cycles.json'); const c2=cycles.find(c=>c.index===2);
const slug=c2.slug, stationId=c2.stationId, name=c2.name;
async function ssh(cmd){const{stdout,stderr}=await execFileAsync('ssh',['-o','BatchMode=yes','vanilla-dream-vps',cmd],{timeout:30000,maxBuffer:1024*1024});return{stdout:String(stdout||''),stderr:String(stderr||'')};}
async function ffmpegDecode(url){try{const{stdout}=await execFileAsync('ffmpeg',['-v','error','-nostdin','-i',url,'-t','2','-f','s16le','-acodec','pcm_s16le','-'],{encoding:'buffer',timeout:25000,maxBuffer:8*1024*1024});return{ok:stdout.length>0,pcm_bytes:stdout.length};}catch(e){return{ok:false,error:String(e.message||e).slice(0,160)};}}
const results={started_at:new Date().toISOString(),checks:{},screenshots:[],console_errors:[],page_errors:[]};
const browser=await chromium.launch({headless:true,args:['--no-sandbox','--autoplay-policy=no-user-gesture-required']});
let ctx,page;
try{
  ctx=await browser.newContext({viewport:{width:1366,height:768},locale:'ru-RU',permissions:['clipboard-read','clipboard-write'],storageState:path.join(TMP,'owner-storage.json')});
  page=await ctx.newPage(); page.on('console',m=>{if(m.type()==='error'&&!m.text().includes('Failed to load resource'))results.console_errors.push(m.text().slice(0,150));}); page.on('pageerror',e=>results.page_errors.push(String(e).slice(0,150)));
  await page.goto(`${PRIMARY}/admin/stations/${slug}/settings`,{waitUntil:'domcontentloaded'});
  const delBtn=page.getByRole('button',{name:'Удалить радио',exact:true}); await delBtn.waitFor({timeout:30000});
  const me=await page.evaluate(async()=>{const r=await fetch('/api/auth/me',{credentials:'include'});const j=await r.json();return{authenticated:j.authenticated,userId:j.user?.id};}); assert(me.authenticated,'owner not auth');
  await page.evaluate(({aid,sid,slug})=>{localStorage.setItem(`vd.onboarding.v1:station:${encodeURIComponent(aid)}:${encodeURIComponent(sid)}`,'{"status":"active"}');localStorage.setItem(`vd.onboarding.v1:station:${encodeURIComponent(aid)}:${encodeURIComponent('st_other_sentinel')}`,'{"status":"active"}');sessionStorage.setItem('vd.admin.station',slug);},{aid:me.userId,sid:stationId,slug});
  await delBtn.click();
  const dlg=page.getByRole('dialog'); await dlg.getByRole('heading',{name:'Удалить радио?'}).waitFor({timeout:10000});
  await dlg.locator('.delete-preview').waitFor({timeout:20000}); await sleep(500);
  const previewText=(await dlg.locator('.delete-preview').innerText()).replace(/\s+/g,' ').trim();
  assert(previewText.includes(name)&&previewText.includes(`/${slug}/`)&&previewText.includes('Сейчас в эфире — будет остановлен'),'preview content '+previewText.slice(0,300));
  const confirmInput=dlg.getByLabel('Название станции для подтверждения'); const delForever=dlg.getByRole('button',{name:'Удалить навсегда',exact:true});
  assert(await delForever.isDisabled(),'delete enabled before name');
  await shot(page,'prod-2.1.4-recheck-delete-preview-1366.png'); results.screenshots.push('prod-2.1.4-recheck-delete-preview-1366.png');
  await page.setViewportSize({width:390,height:844}); await sleep(250); const previewOverflow390=await page.evaluate(()=>Math.max(0,document.documentElement.scrollWidth-innerWidth)); await shot(page,'prod-2.1.4-recheck-delete-preview-390.png'); results.screenshots.push('prod-2.1.4-recheck-delete-preview-390.png'); await page.setViewportSize({width:1366,height:768}); await sleep(150);
  await confirmInput.fill(name+'-wrong'); assert(await dlg.getByText('Название не совпадает',{exact:true}).isVisible(),'mismatch hint'); assert(await delForever.isDisabled(),'delete enabled wrong name');
  await confirmInput.fill(name); await page.waitForFunction(()=>{const b=Array.from(document.querySelectorAll('.modal__footer button')).find(x=>(x.textContent||'').trim()==='Удалить навсегда');return b&&!b.disabled;},{timeout:5000});
  const delP=page.waitForResponse(r=>/\/api\/admin\/stations\/[^/]+$/.test(new URL(r.url()).pathname)&&r.request().method()==='DELETE',{timeout:60000});
  await page.evaluate(()=>{window.__p16rSpaMarker=777;});
  await delForever.click(); const resp=await delP; const respBody=await resp.json().catch(()=>({})); assert(resp.status()===200,'delete HTTP '+resp.status());
  await page.waitForURL(/\/admin\/all-stations$/,{timeout:30000}); await page.getByText('Радио удалено',{exact:true}).first().waitFor({timeout:10000});
  const marker=await page.evaluate(()=>window.__p16rSpaMarker); assert(marker===777,'page reloaded');
  const bodyText=(await page.locator('body').innerText()).replace(/\s+/g,' ').trim();
  assert(!bodyText.includes('Станция не найдена или удалена')&&!bodyText.includes('Ошибка удаления'),'terminal/error screen visible');
  const keysAfter=await page.evaluate(({aid,sid})=>{const target=`vd.onboarding.v1:station:${encodeURIComponent(aid)}:${encodeURIComponent(sid)}`;const other=`vd.onboarding.v1:station:${encodeURIComponent(aid)}:${encodeURIComponent('st_other_sentinel')}`;return{targetExists:localStorage.getItem(target)!==null,otherExists:localStorage.getItem(other)!==null,session:sessionStorage.getItem('vd.admin.station'),lsKeys:Object.keys(localStorage)};},{aid:me.userId,sid:stationId});
  assert(keysAfter.targetExists===false&&keysAfter.session===null&&keysAfter.otherExists===true,'key cleanup mismatch '+JSON.stringify(keysAfter));
  await page.evaluate(({aid})=>{localStorage.removeItem(`vd.onboarding.v1:station:${encodeURIComponent(aid)}:${encodeURIComponent('st_other_sentinel')}`);},{aid:me.userId});
  await shot(page,'prod-2.1.4-recheck-delete-success-1366.png'); results.screenshots.push('prod-2.1.4-recheck-delete-success-1366.png');
  const after=await page.evaluate(async ({slug})=>{const out={};let r=await fetch('/api/admin/stations',{credentials:'include'});let j=await r.json();const list=Array.isArray(j)?j:(j.stations||[]);out.stationListed=list.some(s=>s.slug===slug);out.stationCount=list.length;r=await fetch(`/api/admin/stations/${slug}/station/state`,{credentials:'include'});out.stateStatus=r.status;r=await fetch(`/api/public/stations/${slug}/now-playing`,{credentials:'include'});out.publicNowStatus=r.status;r=await fetch(`/${slug}/radio.mp3`,{method:'HEAD',credentials:'include'});out.mp3HeadStatus=r.status;return out;},{slug});
  assert(after.stationListed===false,'station still listed'); assert(after.stateStatus===404||after.stateStatus===403,'state still accessible'); assert(after.publicNowStatus===404&&after.mp3HeadStatus===404,'public/mp3 still accessible');
  const remPy=`import sqlite3,json,os,subprocess\nsid=${JSON.stringify(stationId)}\nout={}\nout["dirs"]={"srv":os.path.exists("/srv/vanilla-dream-radio/stations/"+sid),"etc":os.path.exists("/etc/vanilla-dream-radio/stations/"+sid)}\nout["units"]=subprocess.run(["systemctl","is-active","vanilla-dream-radio-station@"+sid,"vanilla-dream-radio-liquidsoap@"+sid],capture_output=True,text=True).stdout.strip().splitlines()\nout["user_exists"]=subprocess.run(["id","vdradio-"+sid],capture_output=True).returncode==0\nc=subprocess.run(["sudo","grep","-c",sid,"/etc/vanilla-dream-radio/icecast.xml"],capture_output=True,text=True); out["mount_refs"]=int((c.stdout or "0").strip() or 0)\np=sqlite3.connect("file:/var/lib/vanilla-dream-radio/platform.db?mode=ro",uri=True); p.row_factory=sqlite3.Row\nout["platform_station"]=None\nr=p.execute("select id,slug,desired_state,observed_state,deleting from stations where id=?",(sid,)).fetchone(); out["platform_station"]=dict(r) if r else None\nout["station_rows_left"]=[dict(r) for r in p.execute("select id,slug,desired_state,observed_state from stations order by id")]\np.close()\nrem=subprocess.run(["sudo","journalctl","-u","vanilla-dream-radio-api","--since","2026-12-16 14:00:00","--no-pager"],capture_output=True,text=True).stdout\nprint(json.dumps(out))`;
  const remR=await ssh(`sudo python3 - <<'PY'\n${remPy}\nPY`); const rem=JSON.parse(remR.stdout.trim().split('\n').slice(-1)[0]);
  assert(!rem.dirs.srv&&!rem.dirs.etc&&!rem.user_exists&&rem.mount_refs===0&&rem.platform_station===null&&rem.units.every(u=>u==='inactive'),'resources after delete '+JSON.stringify(rem));
  const station1Sound={primary:await ffmpegDecode(`${PRIMARY}/${c2.slug==='x'?'x':'p16r-s1-4ca5b8'}/radio.mp3`),reserve:await ffmpegDecode(`${RESERVE}/p16r-s1-4ca5b8/radio.mp3`)};
  const vanillaSound=await ffmpegDecode(`${PRIMARY}/vanilla-dream/radio.mp3`);
  assert(station1Sound.primary.ok&&station1Sound.reserve.ok&&vanillaSound.ok,'other stations sound after delete');
  results.checks={http:resp.status(),responseKeys:Object.keys(respBody),url:page.url(),toast:'Радио удалено',noReload:marker===777,noTerminalError:true,previewText,previewOverflow390,keysAfter,apiAfter:after,resources:rem,otherSound:{station1:station1Sound,vanilla:vanillaSound},consoleErrors:results.console_errors,pageErrors:results.page_errors};
  results.verdict='PASS';
}catch(e){results.verdict='FAIL';results.error=String(e).slice(0,900);try{if(page)await shot(page,'prod-2.1.4-recheck-delete-error.png');}catch{}}
finally{results.finished_at=new Date().toISOString();fs.writeFileSync(path.join(TMP,'delete-station-results.json'),JSON.stringify(results,null,2));if(ctx)await ctx.close().catch(()=>{});await browser.close();}
console.log(JSON.stringify(results,null,2));
