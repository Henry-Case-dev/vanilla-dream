import { chromium, PRIMARY, RESERVE, shot, sleep, TMP, readState } from './common.mjs';
import fs from 'fs'; import path from 'path'; import { execFile } from 'child_process'; import { promisify } from 'util';
const execFileAsync=promisify(execFile);
function assert(c,m){if(!c)throw new Error(m);}
const cycles=readState('cycles.json'); const c2=cycles.find(c=>c.index===2);
const username=c2.username, password=c2.password, slug2=c2.slug, stationId2=c2.stationId;
const prev=JSON.parse(fs.readFileSync(path.join(TMP,'accounts-results.json'),'utf8'));
const results={started_at:new Date().toISOString(),checks:prev.checks||{},screenshots:prev.screenshots||[],console_errors:[],page_errors:[]};
async function ffmpegDecode(url){try{const{stdout}=await execFileAsync('ffmpeg',['-v','error','-nostdin','-i',url,'-t','2','-f','s16le','-acodec','pcm_s16le','-'],{encoding:'buffer',timeout:25000,maxBuffer:8*1024*1024});return{ok:stdout.length>0,pcm_bytes:stdout.length};}catch(e){return{ok:false,error:String(e.message||e).slice(0,160)};}}
const browser=await chromium.launch({headless:true,args:['--no-sandbox','--autoplay-policy=no-user-gesture-required']});
let ownerCtx,ownerPage;
try{
  ownerCtx=await browser.newContext({viewport:{width:1366,height:768},locale:'ru-RU',storageState:path.join(TMP,'owner-storage.json')});
  ownerPage=await ownerCtx.newPage();
  await ownerPage.goto(`${PRIMARY}/admin/settings/admins`,{waitUntil:'domcontentloaded'});
  await ownerPage.getByRole('heading',{name:'Учётные записи'}).waitFor({timeout:25000});
  await ownerPage.locator('.admin-accounts-summary').waitFor({timeout:20000});
  await ownerPage.waitForFunction(u=>Array.from(document.querySelectorAll('.admins-list .admin-row__login')).map(e=>e.textContent).includes(u),username,{timeout:15000});
  const ownerMe=await ownerPage.evaluate(async()=>{const r=await fetch('/api/auth/me',{credentials:'include'});const j=await r.json();return{authenticated:j.authenticated,csrf:j.csrf_token||j.csrfToken};});
  const csrf=ownerMe.csrf;
  const apiCall=async(page,pathName,method,body,csrfArg)=>page.evaluate(async ({pathName,method,body,csrf})=>{const headers={Accept:'application/json'};if(method!=='GET')headers['Content-Type']='application/json';if(csrf)headers['X-CSRF-Token']=csrf;const r=await fetch(pathName,{method,headers,body:body===undefined?undefined:JSON.stringify(body),credentials:'include'});const t=await r.text();let j=null;try{j=JSON.parse(t);}catch{}return{status:r.status,code:j?.code??j?.error?.code??j?.detail?.code??null,json:j};},{pathName,method,body,csrf:csrfArg});
  // delete active admin2 via owner UI with retry on menu detach
  const row2b=ownerPage.locator('.admins-list .admin-row').filter({has:ownerPage.locator('.admin-row__login',{hasText:username})});
  let menuOpened=false;
  for(let attempt=0;attempt<5&&!menuOpened;attempt++){
    try{
      await row2b.getByRole('button',{name:`Действия с администратором ${username}`}).click({timeout:8000});
      const item=ownerPage.getByRole('menuitem',{name:'Удалить аккаунт'});
      await item.waitFor({state:'visible',timeout:5000});
      await item.click({timeout:5000,force:true});
      menuOpened=true;
    }catch(e){await sleep(300);}
  }
  assert(menuOpened,'could not open delete action');
  const delDlg=ownerPage.getByRole('dialog'); await delDlg.getByRole('heading',{name:'Удалить аккаунт?'}).waitFor({timeout:10000});
  const delText=(await delDlg.innerText()).replace(/\s+/g,' ').trim();
  assert(delText.includes('логин освободится для нового приглашения')&&delText.includes('Технический аудит сохранится')&&delText.includes('Станции, музыка и эфир не изменятся'),'delete dialog text');
  const delBtn=delDlg.getByRole('button',{name:'Удалить аккаунт',exact:true}); assert(await delBtn.isDisabled(),'delete enabled before confirm');
  const delInput=delDlg.getByLabel('Логин для подтверждения'); await delInput.fill(username+'-wrong'); assert(await ownerPage.getByText('Логин не совпадает',{exact:true}).isVisible(),'mismatch hint'); assert(await delBtn.isDisabled(),'delete enabled mismatch');
  await delInput.fill(username); await ownerPage.waitForFunction(()=>{const b=Array.from(document.querySelectorAll('.modal__footer button')).find(x=>(x.textContent||'').trim()==='Удалить аккаунт');return b&&!b.disabled;},{timeout:5000});
  await shot(ownerPage,'prod-2.1.4-recheck-account-delete-dialog-1366.png'); results.screenshots.push('prod-2.1.4-recheck-account-delete-dialog-1366.png');
  await ownerPage.evaluate(()=>{window.__p16rDelMarker=4242;});
  const delP=ownerPage.waitForResponse(r=>/\/api\/platform\/accounts\/[^/]+$/.test(new URL(r.url()).pathname)&&r.request().method()==='DELETE',{timeout:20000});
  await delBtn.click(); const delResp=await delP; assert(delResp.status()===200,'delete HTTP '+delResp.status());
  await delDlg.waitFor({state:'detached',timeout:10000});
  await ownerPage.waitForFunction(u=>!Array.from(document.querySelectorAll('.admin-row__login')).map(e=>e.textContent).includes(u),username,{timeout:15000});
  const marker=await ownerPage.evaluate(()=>window.__p16rDelMarker); assert(marker===4242,'page reloaded on delete');
  const summaryAfterDelete=(await ownerPage.locator('.admin-accounts-summary').innerText()).replace(/\s+/g,' ').trim();
  const delToastVisible=await ownerPage.getByText(/Аккаунт удал[её]н/).first().isVisible().catch(()=>false);
  await shot(ownerPage,'prod-2.1.4-recheck-account-deleted-1366.png'); results.screenshots.push('prod-2.1.4-recheck-account-deleted-1366.png');
  const stAfterDel=await apiCall(ownerPage,`/api/admin/stations/${slug2}/station/state`,'GET',undefined,null);
  const tracksAfterDel=await apiCall(ownerPage,`/api/admin/stations/${slug2}/tracks?limit=1`,'GET',undefined,null);
  const soundAfterDel={primary:await ffmpegDecode(`${PRIMARY}/${slug2}/radio.mp3`),reserve:await ffmpegDecode(`${RESERVE}/${slug2}/radio.mp3`)};
  assert(stAfterDel.json?.status==='on_air'&&stAfterDel.json?.desired==='playing','station2 not on_air after delete');
  assert((tracksAfterDel.json?.total??tracksAfterDel.json?.library?.count)===1,'station2 tracks changed after delete');
  assert(soundAfterDel.primary.ok&&soundAfterDel.primary.pcm_bytes>100000&&soundAfterDel.reserve.ok&&soundAfterDel.reserve.pcm_bytes>100000,'station2 sound after delete');
  const delLoginCtx=await browser.newContext({viewport:{width:1366,height:768},locale:'ru-RU'}); const dlp=await delLoginCtx.newPage(); await dlp.goto(`${PRIMARY}/admin/login`,{waitUntil:'domcontentloaded'});
  const deletedLogin=await dlp.evaluate(async ({username,password})=>{const r=await fetch('/api/auth/login',{method:'POST',headers:{'Content-Type':'application/json'},credentials:'include',body:JSON.stringify({username,password})});const j=await r.json().catch(()=>({}));return{status:r.status,code:j.code??j.error?.code??j.detail?.code??null};},{username,password});
  assert(deletedLogin.status===401,'deleted login '+deletedLogin.status); await delLoginCtx.close();
  results.checks.delete={http:delResp.status(),noReload:marker===4242,summaryAfterDelete,toastVisible:delToastVisible,deletedLogin,station2State:{desired:stAfterDel.json?.desired,status:stAfterDel.json?.status},station2Tracks:tracksAfterDel.json?.total??tracksAfterDel.json?.library?.count,station2Sound:soundAfterDel};
  // re-invite same username
  await ownerPage.getByRole('button',{name:'Пригласить',exact:true}).click(); const invDlg=ownerPage.getByRole('dialog'); await invDlg.getByRole('heading',{name:'Пригласить администратора'}).waitFor({timeout:10000});
  const sw=invDlg.locator('label.switch',{hasText:'Может создавать радио'}).locator('input[type=checkbox]'); if(!(await sw.isChecked())) await sw.check({force:true});
  const invP=ownerPage.waitForResponse(r=>r.url().includes('/api/platform/invitations')&&r.request().method()==='POST',{timeout:20000});
  await invDlg.getByRole('button',{name:'Создать приглашение'}).click(); const invResp=await invP; assert(invResp.status()===201,'reinvite HTTP '+invResp.status());
  const invBody=await invResp.json(); const invObj=invBody.invitation||invBody;
  await invDlg.getByRole('heading',{name:'Приглашение создано'}).waitFor({timeout:10000});
  const reLink=await invDlg.locator('input[aria-label="Основная ссылка"]').inputValue(); fs.writeFileSync(path.join(TMP,'invite-reaccept.txt'),reLink,{mode:0o600});
  await invDlg.getByRole('button',{name:'Готово'}).click(); await invDlg.waitFor({state:'detached',timeout:5000}).catch(()=>{});
  const reCtx=await browser.newContext({viewport:{width:1366,height:768},locale:'ru-RU'}); const rp=await reCtx.newPage();
  await rp.goto(reLink,{waitUntil:'domcontentloaded'}); await rp.locator('.invite-rights .panel-note').first().waitFor({timeout:20000});
  const password2=`P16r!re${Date.now().toString(36)}Zq`;
  await rp.getByLabel('Логин').fill(username); await rp.getByLabel('Пароль',{exact:true}).fill(password2); await rp.getByLabel('Подтверждение пароля').fill(password2);
  await rp.getByRole('button',{name:'Создать аккаунт'}).click(); await rp.waitForURL(/\/admin\/all-stations$/,{timeout:40000});
  const reMe=await rp.evaluate(async()=>{const r=await fetch('/api/auth/me',{credentials:'include'});const j=await r.json();return{authenticated:j.authenticated,user:{id:j.user?.id,username:j.user?.username,can_create:j.user?.can_create}};});
  assert(reMe.authenticated&&reMe.user.username===username&&reMe.user.can_create===true,'reaccept same username');
  fs.writeFileSync(path.join(TMP,'reaccept-account.json'),JSON.stringify({id:reMe.user.id,username,password:password2,invitationId:invObj.id},null,2),{mode:0o600});
  await reCtx.close();
  const adminsRe=await apiCall(ownerPage,'/api/platform/admins','GET',undefined,null); const reAcc=(adminsRe.json?.admins||[]).find(a=>a.username===username); assert(reAcc,'reaccepted account missing');
  const reDel=await apiCall(ownerPage,`/api/platform/accounts/${reAcc.id}`,'DELETE',{revision:reAcc.revision},csrf); assert(reDel.status===200,'reaccept cleanup delete '+reDel.status);
  results.checks.reinvite={createdInvitation:true,acceptedSameUsername:true,newAccountId:reMe.user.id,cleanupDeleted:true};
  results.verdict='PASS';
}catch(e){results.verdict='FAIL';results.error=String(e).slice(0,900);try{if(ownerPage)await shot(ownerPage,'prod-2.1.4-recheck-accounts2-error.png');}catch{}}
finally{results.finished_at=new Date().toISOString();fs.writeFileSync(path.join(TMP,'accounts-results.json'),JSON.stringify(results,null,2));if(ownerCtx)await ownerCtx.close().catch(()=>{});await browser.close();}
console.log(JSON.stringify({verdict:results.verdict,error:results.error,checks:{delete:results.checks.delete,reinvite:results.checks.reinvite},screenshots:results.screenshots},null,2));
