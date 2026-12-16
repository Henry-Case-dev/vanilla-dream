import { chromium, PRIMARY, sleep, TMP, readState } from './common.mjs';
import fs from 'fs'; import path from 'path'; import { execFile } from 'child_process'; import { promisify } from 'util';
const execFileAsync=promisify(execFile);
function assert(c,m){if(!c)throw new Error(m);}
const cycles=readState('cycles.json'); const c1=cycles.find(c=>c.index===1), c2=cycles.find(c=>c.index===2);
const baseline=JSON.parse(fs.readFileSync(path.join(TMP,'baseline-raw.json'),'utf8'));
let reaccept={}; try{reaccept=JSON.parse(fs.readFileSync(path.join(TMP,'reaccept-account.json'),'utf8'));}catch{}
const tempAccountIds=[c1.accountId,c2.accountId,'acc_45f2137c6f0c']; if(reaccept.id) tempAccountIds.push(reaccept.id);
const failedStation={slug:'p16r-s1-b5e780',id:'st_60d485754f38',name:'Проверка 756 Цикл 1'};
const tempStations=[{slug:failedStation.slug,id:failedStation.id,name:failedStation.name},{slug:c1.slug,id:c1.stationId,name:c1.name},{slug:c2.slug,id:c2.stationId,name:c2.name}];
const tempSlugs=tempStations.map(s=>s.slug);
const tempInviteIds=['inv_393908a459f0','inv_3bcf26f3a6e6','inv_8209cc7aa77f','inv_793136e9111b']; if(reaccept.invitationId) tempInviteIds.push(reaccept.invitationId);
const baselineSessionIds=baseline.platform.sessions.map(s=>s.id);
const baselineInviteIds=baseline.platform.invitations.map(i=>i.id);
const baselineSlugs=baseline.platform.slug_history.map(s=>s.slug);
async function ssh(cmd){const{stdout,stderr}=await execFileAsync('ssh',['-o','BatchMode=yes','vanilla-dream-vps',cmd],{timeout:120000,maxBuffer:4*1024*1024});return{stdout:String(stdout||''),stderr:String(stderr||'')};}
const results={started_at:new Date().toISOString(),stationsDeleted:[],accountsDeleted:[],sql:null,parity:null,final:null};
const browser=await chromium.launch({headless:true,args:['--no-sandbox']});
let ctx,page;
try{
  ctx=await browser.newContext({viewport:{width:1366,height:768},locale:'ru-RU',storageState:path.join(TMP,'owner-storage.json')});
  page=await ctx.newPage();
  await page.goto(`${PRIMARY}/admin/settings/admins`,{waitUntil:'domcontentloaded'}); await page.getByRole('heading',{name:'Учётные записи'}).waitFor({timeout:25000});
  const me=await page.evaluate(async()=>{const r=await fetch('/api/auth/me',{credentials:'include'});const j=await r.json();return{authenticated:j.authenticated,userId:j.user?.id,csrf:j.csrf_token||j.csrfToken};});
  assert(me.authenticated,'owner auth'); const csrf=me.csrf;
  const api=async(pathName,method,body)=>page.evaluate(async ({pathName,method,body,csrf})=>{const headers={Accept:'application/json','X-CSRF-Token':csrf};if(method!=='GET')headers['Content-Type']='application/json';const r=await fetch(pathName,{method,headers,body:body===undefined?undefined:JSON.stringify(body),credentials:'include'});const t=await r.text();let j=null;try{j=JSON.parse(t);}catch{}return{status:r.status,code:j?.code??j?.detail?.code??null,keys:j?Object.keys(j):null};},{pathName,method,body,csrf});
  // delete temp stations via owner API (station2 already deleted via UI)
  screensLoop: for(const st of tempStations){
    if(st.slug===c2.slug){results.stationsDeleted.push({slug:st.slug,alreadyDeletedViaUI:true});continue;}
    const r=await api(`/api/admin/stations/${st.slug}`,'DELETE',{confirm_name:st.name});
    results.stationsDeleted.push({slug:st.slug,status:r.status,code:r.code,keys:r.keys});
    assert(r.status===200||r.status===404,`delete station ${st.slug} ${r.status} ${r.code}`);
    await sleep(400);
  }
  // delete remaining temp accounts via owner API (admin2/reaccept already deleted)
  const admins=await page.evaluate(async()=>{const r=await fetch('/api/platform/admins',{credentials:'include'});return await r.json();});
  const all=[...(admins.admins||[]),...(admins.blocked_admins||[])];
  for(const id of [c1.accountId,'acc_45f2137c6f0c',c2.accountId,...(reaccept.id?[reaccept.id]:[])]){
    const row=all.find(a=>a.id===id);
    if(!row){results.accountsDeleted.push({id,alreadyGone:true});continue;}
    const r=await api(`/api/platform/accounts/${id}`,'DELETE',{revision:row.revision});
    results.accountsDeleted.push({id,status:r.status,code:r.code,keys:r.keys});
    assert(r.status===200,'delete account '+id+' '+r.status);
    await sleep(300);
  }
  // remote backup + SQL cleanup + verification
  const py=`
import sqlite3,os,json,hashlib,subprocess
src="/var/lib/vanilla-dream-radio/platform.db"; bak="/tmp/p16-prod-recheck-platform-cleanup.sqlite"
s=sqlite3.connect("file:"+src+"?mode=ro",uri=True); b=sqlite3.connect(bak)
with b: s.backup(b)
b.close(); s.close(); os.chmod(bak,0o600)
bc=sqlite3.connect(bak); bq=bc.execute("pragma quick_check").fetchone()[0]; bc.close()
sha=hashlib.sha256(open(bak,"rb").read()).hexdigest()
conn=sqlite3.connect(src); conn.row_factory=sqlite3.Row
temp_inv=${JSON.stringify(tempInviteIds)}
temp_slugs=${JSON.stringify(tempSlugs)}
temp_acc=${JSON.stringify(tempAccountIds)}
base_sessions=${JSON.stringify(baselineSessionIds)}
# Find any other sessions not in baseline too (only own temp owner/admin sessions)
with conn:
  inv_del=conn.execute("delete from invitations where id in (%s)"%",".join("?"*len(temp_inv)),temp_inv).rowcount
  slug_del=conn.execute("delete from slug_history where slug in (%s)"%",".join("?"*len(temp_slugs)),temp_slugs).rowcount
  all_sessions=[r["id"] for r in conn.execute("select id from sessions")]
  extra_sessions=[sid for sid in all_sessions if sid not in base_sessions]
  ses_del=conn.execute("delete from sessions where id in (%s)"%",".join("?"*len(extra_sessions)),extra_sessions).rowcount if extra_sessions else 0
  reset_del=conn.execute("delete from password_reset_tokens where account_id in (%s)"%",".join("?"*len(temp_acc)),temp_acc).rowcount
  idem_del=conn.execute("delete from idempotency_keys where account_id in (%s)"%",".join("?"*len(temp_acc)),temp_acc).rowcount
  acl_del=conn.execute("delete from station_admins where account_id in (%s)"%",".join("?"*len(temp_acc)),temp_acc).rowcount
  acc_del=conn.execute("delete from accounts where id in (%s)"%",".join("?"*len(temp_acc)),temp_acc).rowcount
tables={t:conn.execute(f"select count(*) from {t}").fetchone()[0] for t in ["accounts","stations","station_admins","invitations","sessions","password_reset_tokens","slug_history","idempotency_keys","platform_operations","disk_reservations","platform_settings","audit_log"]}
audit=dict(conn.execute("select count(*) as count,max(id) as max_id,max(at) as last_at from audit_log").fetchone())
acc_left=[dict(r) for r in conn.execute("select id,username,role,can_create,revoked_at,revision,created_at from accounts order by created_at,id")]
st_left=[dict(r) for r in conn.execute("select id,slug,name,visible,desired_state,observed_state,maintenance,revision,deleting,provision_state,port,data_dir,created_at from stations order by created_at,id")]
acl_left=[dict(r) for r in conn.execute("select account_id,station_id,granted_at from station_admins order by account_id,station_id")]
inv_left=[dict(r) for r in conn.execute("select id,created_by,station_ids,can_create,created_at,expires_at,accepted_at,accepted_by,revoked_at from invitations order by created_at,id")]
sess_left=[dict(r) for r in conn.execute("select id,account_id,created_at,expires_at from sessions order by created_at,id")]
slug_left=[dict(r) for r in conn.execute("select slug,station_id,first_used_at,last_used_at,released_at,previous_station_id from slug_history order by slug")]
idem_left=[dict(r) for r in conn.execute("select scope,idempotency_key,account_id,status_code,created_at,expires_at from idempotency_keys order by created_at")]
pset=[dict(r) for r in conn.execute("select * from platform_settings order by key")]
opsleft=conn.execute("select count(*) from platform_operations").fetchone()[0]
audit_actions={r["action"]:r["c"] for r in conn.execute("select action,count(*) as c from audit_log where action in ('account.block','account.unblock','account.delete','station.delete.begin','station.delete.complete','account.invitation.accept','platform.invitation.create','station.create.begin','station.create') group by action")}
conn.close()
# resources + vanilla + services
def run(c):
 p=subprocess.run(c,shell=True,capture_output=True,text=True); return {"out":(p.stdout or "").strip(),"rc":p.returncode}
res={"icecast_pid":run("systemctl show -p MainPID --value vanilla-dream-radio-icecast")["out"],"adminbot_pid":run("systemctl show -p MainPID --value admin_bot")["out"],"pids":run("systemctl show -p MainPID --value vanilla-dream-radio-api vanilla-dream-radio-station@st_105239ab2e39 vanilla-dream-radio-liquidsoap@st_105239ab2e39 vanilla-dream-radio-icecast | tr '\\n' ' '")["out"],"services":run("systemctl is-active vanilla-dream-radio-api vanilla-dream-radio-provision vanilla-dream-radio-icecast admin_bot vanilla-dream-radio-station@st_105239ab2e39 vanilla-dream-radio-liquidsoap@st_105239ab2e39 | tr '\\n' ' '")["out"],"timers":run("systemctl is-active vanilla-dream-radio-dns-monitor.timer vanilla-dream-radio-dnshe-renew.timer vanilla-dream-radio-backup.timer | tr '\\n' ' '")["out"],"adminbot_health":run("curl --noproxy '*' -sS --max-time 5 -o /dev/null -w '%{http_code}' http://127.0.0.1:8000/healthz")["out"],"srv_dirs":run("ls -1 /srv/vanilla-dream-radio/stations")["out"].splitlines(),"etc_dirs":run("ls -1 /etc/vanilla-dream-radio/stations")["out"].splitlines(),"users":run("getent passwd | awk -F: '/^vdradio/{print $1}' | sort")["out"].splitlines(),"gateway":run("curl --noproxy '*' -s http://127.0.0.1:8100/api/public/stations")["out"]}
res["temp_dirs_gone"]={}
for sid in ["st_60d485754f38","st_2452ee2ab4f6","st_93152ed49b29"]:
  res["temp_dirs_gone"][sid]={"srv":os.path.exists("/srv/vanilla-dream-radio/stations/"+sid),"etc":os.path.exists("/etc/vanilla-dream-radio/stations/"+sid),"units":run("systemctl is-active vanilla-dream-radio-station@"+sid+" vanilla-dream-radio-liquidsoap@"+sid+" 2>/dev/null | tr '\\n' ' '")["out"],"user":subprocess.run(["id","vdradio-"+sid],capture_output=True).returncode==0,"mount_refs":int((run("sudo grep -c "+sid+" /etc/vanilla-dream-radio/icecast.xml")["out"] or "0") or 0)}
v=sqlite3.connect("file:/srv/vanilla-dream-radio/stations/st_105239ab2e39/app.db?mode=ro",uri=True); v.row_factory=sqlite3.Row
van={"quick_check":v.execute("pragma quick_check").fetchone()[0],"schema_version":v.execute("pragma user_version").fetchone()[0],"tracks":v.execute("select count(*) from tracks").fetchone()[0],"playlists":[dict(r) for r in v.execute("select id,name,system,shuffle,repeat_mode,created_at,updated_at from playlists order by id")],"playlist_tracks":v.execute("select count(*) from playlist_tracks").fetchone()[0],"history_count":v.execute("select count(*) from history").fetchone()[0],"playback_operations_count":v.execute("select count(*) from playback_operations").fetchone()[0],"settings_selected":[dict(r) for r in v.execute("select key,value from settings where key in ('bitrate','default_transition','desired_state','public_base_url','schedule_enabled','station_name','timezone') order by key")]}
v.close(); res["vanilla"]=van
print(json.dumps({"backup":{"path":bak,"quick_check":bq,"sha256":sha,"bytes":os.path.getsize(bak)},"deleted":{"invitations":inv_del,"slug_history":slug_del,"sessions":ses_del,"password_reset":reset_del,"idempotency":idem_del,"station_admins":acl_del,"accounts":acc_del},"tables":tables,"audit":audit,"audit_actions":audit_actions,"accounts_left":acc_left,"stations_left":st_left,"station_admins_left":acl_left,"invitations_left":inv_left,"sessions_left":sess_left,"slug_history_left":slug_left,"idempotency_left":idem_left,"platform_settings":pset,"platform_operations":opsleft,"resources":res},ensure_ascii=False))
`;
  const r=await ssh(`sudo python3 - <<'PY'\n${py}\nPY`); const parsed=JSON.parse(r.stdout.trim().split('\n').slice(-1)[0]); results.sql=parsed;
  const bp=baseline.platform;
  const parity={
    accounts_match: JSON.stringify(parsed.accounts_left.map(a=>[a.id,a.username,a.role,a.can_create,a.revoked_at,a.revision,a.created_at]))===JSON.stringify(bp.accounts.map(a=>[a.id,a.username,a.role,a.can_create,a.revoked_at,a.revision,a.created_at])),
    stations_match: parsed.stations_left.length===1&&parsed.stations_left[0].id==='st_105239ab2e39'&&parsed.stations_left[0].slug==='vanilla-dream'&&parsed.stations_left[0].revision===4,
    station_admins_match: JSON.stringify(parsed.station_admins_left)===JSON.stringify(bp.station_admins),
    invitations_match: JSON.stringify(parsed.invitations_left.map(i=>i.id).sort())===JSON.stringify(bp.invitations.map(i=>i.id).sort()),
    sessions_match: JSON.stringify(parsed.sessions_left.map(s=>s.id).sort())===JSON.stringify(bp.sessions.map(s=>s.id).sort()),
    slug_history_match: JSON.stringify(parsed.slug_history_left.map(s=>s.slug).sort())===JSON.stringify(bp.slug_history.map(s=>s.slug).sort()),
    idempotency_match: JSON.stringify(parsed.idempotency_left.map(k=>[k.idempotency_key,k.account_id]))===JSON.stringify(bp.idempotency_keys.map(k=>[k.idempotency_key,k.account_id])),
    tables_match: parsed.tables.password_reset_tokens===0&&parsed.tables.disk_reservations===0&&parsed.platform_operations===0&&parsed.tables.platform_settings===17,
    audit_grew: parsed.audit.count>=155&&parsed.audit.max_id>=174
  };
  results.parity=parity; assert(Object.values(parity).every(Boolean),'parity failed '+JSON.stringify(parity));
  const rel=parsed.resources; const bv=baseline.vanilla;
  const final={
    pids_vanilla_unchanged: rel.pids.includes('MainPID=599164')&&rel.pids.includes('MainPID=599156')&&rel.pids.includes('MainPID=535065'),
    icecast_pid_unchanged: rel.icecast_pid==='3009603',
    adminbot_pid_unchanged: rel.adminbot_pid===baseline.pids.adminbot,
    services_active: rel.services==='active active active active active active',
    timers_active: rel.timers==='active active active',
    adminbot_health_200: rel.adminbot_health==='200',
    resources_only_vanilla: JSON.stringify(rel.srv_dirs)===JSON.stringify(['st_105239ab2e39'])&&JSON.stringify(rel.etc_dirs)===JSON.stringify(['st_105239ab2e39'])&&JSON.stringify(rel.users)===JSON.stringify(['vdradio','vdradio-st_105239ab2e39']),
    temp_resources_gone: Object.values(rel.temp_dirs_gone).every(x=>!x.srv&&!x.etc&&!x.user&&x.mount_refs===0&&x.units.includes('inactive')),
    gateway_only_vanilla: (()=>{try{const j=JSON.parse(rel.gateway);return j.stations.length===1&&j.stations[0].slug==='vanilla-dream'&&j.stations[0].status==='on_air';}catch{return false;}})(),
    vanilla_quick_check: rel.vanilla.quick_check==='ok',
    vanilla_schema8: rel.vanilla.schema_version===8,
    vanilla_tracks_140: rel.vanilla.tracks===140,
    vanilla_playlists_match: JSON.stringify(rel.vanilla.playlists.map(p=>[p.id,p.name,p.system,p.shuffle,p.repeat_mode,p.created_at,p.updated_at]))===JSON.stringify(bv.playlists.map(p=>[p.id,p.name,p.system,p.shuffle,p.repeat_mode,p.created_at,p.updated_at])),
    vanilla_playlist_tracks_140: rel.vanilla.playlist_tracks===140,
    vanilla_settings_match: JSON.stringify(rel.vanilla.settings_selected)===JSON.stringify(bv.settings_selected),
    vanilla_vops_zero: rel.vanilla.playback_operations_count===0,
    vanilla_history_nondec: rel.vanilla.history_count>=bv.history_count,
    backup_ready: parsed.backup.quick_check==='ok'
  };
  results.final=final; assert(Object.values(final).every(Boolean),'final checks failed '+JSON.stringify(final));
  await ssh('sudo rm -f /tmp/p16-prod-recheck-platform-cleanup.sqlite'); results.remoteBackupRemoved=true;
  results.verdict='PASS';
}catch(e){results.verdict='FAIL';results.error=String(e).slice(0,1000);}
finally{results.finished_at=new Date().toISOString();fs.writeFileSync(path.join(TMP,'cleanup-results.json'),JSON.stringify(results,null,2));if(ctx)await ctx.close().catch(()=>{});await browser.close();}
console.log(JSON.stringify(results,null,2));
