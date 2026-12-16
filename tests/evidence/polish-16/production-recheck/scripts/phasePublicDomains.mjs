import { chromium, PRIMARY, RESERVE, shot, sleep, TMP } from './common.mjs';
import fs from 'fs'; import path from 'path'; import { execFile } from 'child_process'; import { promisify } from 'util';
const execFileAsync=promisify(execFile);
function assert(c,m){if(!c)throw new Error(m);}
const results={started_at:new Date().toISOString(),checks:{http:{},public:{}},screenshots:[],console_errors:[]};
async function ffmpegDecode(url){try{const{stdout}=await execFileAsync('ffmpeg',['-v','error','-nostdin','-i',url,'-t','2','-f','s16le','-acodec','pcm_s16le','-'],{encoding:'buffer',timeout:25000,maxBuffer:8*1024*1024});return{ok:stdout.length>0,pcm_bytes:stdout.length};}catch(e){return{ok:false,error:String(e.message||e).slice(0,140)};}}
async function curl(url,args=[]){const{stdout}=await execFileAsync('curl',['-sS','--max-time','12',...args,url],{timeout:20000,maxBuffer:1024*1024});return String(stdout);}
async function status(url){return parseInt((await curl(url,['-o','/dev/null','-w','%{http_code}'])).trim(),10);}
async function ffprobeBitrate(url){try{const{stdout}=await execFileAsync('ffprobe',['-v','error','-select_streams','a:0','-show_entries','stream=bit_rate','-of','default=nw=1:nk=1',url],{timeout:15000});return String(stdout).trim();}catch(e){return 'error';}}
let browser;
try{
  for(const [label,origin] of [['primary',PRIMARY],['reserve',RESERVE]]){
    const player=await status(`${origin}/vanilla-dream/`);
    const origins=await status(`${origin}/origins.json`);
    const m3u=await curl(`${origin}/vanilla-dream/radio.m3u`); const pls=await curl(`${origin}/vanilla-dream/radio.pls`);
    const nowRaw=await curl(`${origin}/api/public/stations/vanilla-dream/now-playing`); const now=JSON.parse(nowRaw); const st=now.station||now;
    const stationsRaw=await curl(`${origin}/api/public/stations`); const sj=JSON.parse(stationsRaw); const list=Array.isArray(sj)?sj:(sj.stations||[]);
    const sound=await ffmpegDecode(`${origin}/vanilla-dream/radio.mp3`); const probe=await ffprobeBitrate(`${origin}/vanilla-dream/radio.mp3`);
    const legacyMp3=await status(`${origin}/radio.mp3`); const legacyNow=await status(`${origin}/api/public/now-playing`); const internal1=await status(`${origin}/api/internal/health`); const internal2=await status(`${origin}/internal/health`);
    assert(player===200&&origins===200,`${label} page/origins`);
    assert(m3u.includes('#EXTM3U')&&m3u.includes(`${origin}/vanilla-dream/radio.mp3`)&&!m3u.includes(`${origin===PRIMARY?RESERVE:PRIMARY}/vanilla-dream/radio.mp3`),`${label} m3u`);
    assert(pls.includes(`File1=${origin}/vanilla-dream/radio.mp3`),`${label} pls`);
    assert(st.status==='on_air'&&st.desired==='playing','now-playing not on_air');
    assert(list.some(s=>s.slug==='vanilla-dream'&&s.status==='on_air'),`${label} public list`);
    assert(sound.ok&&sound.pcm_bytes>100000,`${label} ffmpeg`);
    assert(legacyMp3===404&&legacyNow===404&&internal1===404&&internal2===404,`${label} 404s`);
    results.checks.http[label]={player,origins,m3u:{ok:true,usesOwnOrigin:true},pls:{ok:true,usesOwnOrigin:true},nowPlaying:{status:st.status,desired:st.desired,reason:st.reason,track:now.track?.title??null,streamUrl:st.stream_url??null},publicStations:{count:list.length,slugs:list.map(s=>s.slug)},ffmpeg2s:sound,ffprobeBitrate:probe,legacy404:{rootMp3:legacyMp3,rootNow:legacyNow,internal1,internal2}};
  }
  browser=await chromium.launch({headless:true,args:['--no-sandbox','--autoplay-policy=no-user-gesture-required']});
  // healthy primary public
  const ctx=await browser.newContext({viewport:{width:1366,height:768},locale:'ru-RU',permissions:['clipboard-read','clipboard-write']});
  const page=await ctx.newPage(); page.on('console',m=>{if(m.type()==='error'&&!m.text().includes('Failed to load resource'))results.console_errors.push('healthy:'+m.text().slice(0,140));}); page.on('pageerror',e=>results.console_errors.push('healthyPE:'+String(e).slice(0,140)));
  const attrs=async(p)=>p.evaluate(()=>{const el=document.querySelector('.public');const a=document.querySelector('audio');return{metadataOrigin:el?.getAttribute('data-metadata-origin'),metadataRole:el?.getAttribute('data-metadata-origin-role'),audioOrigin:el?.getAttribute('data-audio-origin'),audioRole:el?.getAttribute('data-audio-origin-role'),lastWorking:el?.getAttribute('data-last-working-origin'),audioSrc:a?.currentSrc||a?.src||null,time:a?.currentTime??null,paused:a?.paused??null};});
  await page.goto(`${PRIMARY}/vanilla-dream/`,{waitUntil:'domcontentloaded'}); await page.locator('.public').waitFor({timeout:30000}); await page.locator('.public-hero__title').waitFor({timeout:30000});
  await page.waitForFunction(()=>document.querySelector('.public')?.getAttribute('data-metadata-origin')==='https://vanilla-dream.cc.cd',{timeout:30000}); await sleep(800);
  const healthyAttrs=await attrs(page); assert(healthyAttrs.metadataOrigin===PRIMARY&&healthyAttrs.metadataRole==='primary'&&healthyAttrs.audioOrigin===''&&healthyAttrs.audioRole===''&&healthyAttrs.lastWorking===PRIMARY,'healthy attrs '+JSON.stringify(healthyAttrs));
  assert((await page.locator('.public-connection-note').count())===0&&!((await page.locator('.public').innerText()).includes('Подключено через резервный адрес')),'healthy reserve banner');
  await page.setViewportSize({width:390,height:844}); await sleep(250); const ov390=await page.evaluate(()=>Math.max(0,document.documentElement.scrollWidth-innerWidth)); await shot(page,'prod-2.1.4-recheck-public-healthy-390.png'); results.screenshots.push('prod-2.1.4-recheck-public-healthy-390.png'); assert(ov390===0,'healthy overflow390');
  await page.setViewportSize({width:320,height:640}); await sleep(200); const ov320=await page.evaluate(()=>Math.max(0,document.documentElement.scrollWidth-innerWidth)); assert(ov320===0,'healthy overflow320');
  await page.setViewportSize({width:1366,height:768}); await sleep(250); await shot(page,'prod-2.1.4-recheck-public-healthy-1366.png'); results.screenshots.push('prod-2.1.4-recheck-public-healthy-1366.png');
  results.checks.public.healthy={attrs:healthyAttrs,title:(await page.locator('.public-hero__title').innerText()).trim(),overflow390:ov390,overflow320:ov320};
  await ctx.close();
  // fallback/recovery context
  const fctx=await browser.newContext({viewport:{width:1366,height:768},locale:'ru-RU',permissions:['clipboard-read','clipboard-write']});
  const fp=await fctx.newPage(); fp.on('console',m=>{if(m.type()==='error'&&!m.text().includes('Failed to load resource'))results.console_errors.push('fallback:'+m.text().slice(0,140));}); fp.on('pageerror',e=>results.console_errors.push('fallbackPE:'+String(e).slice(0,140)));
  let primaryDown=false; const hits=[];
  await fp.route('**/*',async route=>{
    const url=new URL(route.request().url());
    if(url.origin===PRIMARY&&primaryDown&&(url.pathname==='/origins.json'||url.pathname.startsWith('/api/public')||url.pathname.endsWith('/radio.mp3'))){hits.push(url.pathname);await route.fulfill({status:503,contentType:'application/json',body:'{"detail":"primary_unavailable"}',headers:{'access-control-allow-origin':PRIMARY}});return;}
    await route.continue();
  });
  await fp.goto(`${PRIMARY}/vanilla-dream/`,{waitUntil:'domcontentloaded'}); await fp.locator('.public').waitFor({timeout:30000});
  await fp.waitForFunction(()=>document.querySelector('.public')?.getAttribute('data-metadata-origin')==='https://vanilla-dream.cc.cd',{timeout:30000}); await sleep(500);
  const initialAttrs=await attrs(fp);
  primaryDown=true; await fp.evaluate(()=>window.dispatchEvent(new Event('online')));
  for(let k=0;k<50;k++){await sleep(250);const a=await attrs(fp);if(a.metadataOrigin===RESERVE)break;}
  const downAttrs=await attrs(fp); assert(downAttrs.metadataOrigin===RESERVE&&downAttrs.metadataRole==='reserve'&&downAttrs.audioOrigin==='','primary down attrs '+JSON.stringify(downAttrs));
  const playBtn=fp.locator('.public-hero__controls .play-fab, .play-fab').first(); await playBtn.click();
  for(let k=0;k<90;k++){await sleep(250);const a=await attrs(fp);if(a.audioOrigin===RESERVE&&a.time>0.2)break;}
  const reserveAttrs=await attrs(fp); assert(reserveAttrs.audioOrigin===RESERVE&&reserveAttrs.audioRole==='reserve'&&/^https:\/\/vanilladream\.duckdns\.org\/vanilla-dream\/radio\.mp3/.test(reserveAttrs.audioSrc||''),'reserve audio attrs '+JSON.stringify(reserveAttrs));
  const audioBefore=await fp.evaluate(()=>{const el=document.querySelector('audio');return el?{src:el.src,currentSrc:el.currentSrc,currentTime:el.currentTime,paused:el.paused,readyState:el.readyState,error:el.error?el.error.code:null,count:document.querySelectorAll('audio').length}:null;});
  assert(audioBefore&&audioBefore.paused===false&&audioBefore.currentTime>0.2&&audioBefore.error===null&&audioBefore.count===1,'reserve audio not playing '+JSON.stringify(audioBefore));
  await shot(fp,'prod-2.1.4-recheck-public-reserve-audio-1366.png'); results.screenshots.push('prod-2.1.4-recheck-public-reserve-audio-1366.png');
  primaryDown=false; await fp.evaluate(()=>window.dispatchEvent(new Event('online')));
  let recovered=false; for(let k=0;k<60;k++){await sleep(250);const a=await attrs(fp);if(a.metadataOrigin===PRIMARY&&a.lastWorking===PRIMARY){recovered=true;break;}}
  assert(recovered,'metadata did not recover to primary');
  const recAttrs=await attrs(fp);
  const audioAfter=await fp.evaluate(()=>{const el=document.querySelector('audio');return el?{src:el.src,currentSrc:el.currentSrc,currentTime:el.currentTime,paused:el.paused,readyState:el.readyState,error:el.error?el.error.code:null,count:document.querySelectorAll('audio').length}:null;});
  assert(recAttrs.metadataOrigin===PRIMARY&&recAttrs.metadataRole==='primary'&&recAttrs.lastWorking===PRIMARY&&recAttrs.audioOrigin===RESERVE&&recAttrs.audioRole==='reserve','recovery attrs '+JSON.stringify(recAttrs));
  assert(audioAfter&&audioAfter.src===audioBefore.src&&audioAfter.currentSrc===audioBefore.currentSrc&&audioAfter.paused===false&&audioAfter.error===null&&audioAfter.count===1&&audioAfter.currentTime>=audioBefore.currentTime,'audio interrupted on metadata recovery '+JSON.stringify({audioBefore,audioAfter}));
  await shot(fp,'prod-2.1.4-recheck-public-recovered-1366.png'); results.screenshots.push('prod-2.1.4-recheck-public-recovered-1366.png');
  // details links/about after recovery
  try{const b=fp.getByRole('button',{name:'Открыть подробности'}); if(await b.isVisible().catch(()=>false)){await b.click();await sleep(450);} const ex=fp.getByRole('button',{name:'Развернуть подробности'}); if(await ex.isVisible().catch(()=>false)){await ex.click();await sleep(400);} const lt=fp.getByRole('tab',{name:'Ссылки'}); if(await lt.isVisible().catch(()=>false))await lt.click(); await sleep(250); const at=fp.getByRole('tab',{name:'О станции'}); if(await at.isVisible().catch(()=>false))await at.click(); await sleep(250); const about=await fp.evaluate(()=>{const a=document.querySelector('.station-about');return a?{metadataOrigin:a.getAttribute('data-metadata-origin'),metadataRole:a.getAttribute('data-metadata-origin-role'),audioOrigin:a.getAttribute('data-audio-origin'),audioRole:a.getAttribute('data-audio-origin-role'),lastWorking:a.getAttribute('data-last-working-origin'),metadataText:(a.querySelector('[data-origin-kind="metadata"]')?.textContent||'').replace(/\s+/g,' ').trim().slice(0,100),audioText:(a.querySelector('[data-origin-kind="audio"]')?.textContent||'').replace(/\s+/g,' ').trim().slice(0,100)}:null;}); results.checks.public.detailsAboutRecovered=about; await fp.keyboard.press('Escape'); await sleep(250);}catch(e){results.checks.public.detailsError=String(e).slice(0,120);}
  // re-fallback metadata while audio reserve continues
  primaryDown=true; await fp.evaluate(()=>window.dispatchEvent(new Event('online')));
  let refallback=false; for(let k=0;k<60;k++){await sleep(250);const a=await attrs(fp);if(a.metadataOrigin===RESERVE){refallback=true;break;}}
  assert(refallback,'re-fallback metadata did not happen');
  const refAttrs=await attrs(fp); const audioRef=await fp.evaluate(()=>{const el=document.querySelector('audio');return el?{src:el.src,currentSrc:el.currentSrc,currentTime:el.currentTime,paused:el.paused,readyState:el.readyState,error:el.error?el.error.code:null,count:document.querySelectorAll('audio').length}:null;});
  assert(refAttrs.metadataOrigin===RESERVE&&refAttrs.audioOrigin===RESERVE&&audioRef&&audioRef.src===audioAfter.src&&audioRef.paused===false&&audioRef.count===1&&audioRef.currentTime>=audioAfter.currentTime,'re-fallback audio interrupted '+JSON.stringify({refAttrs,audioAfter,audioRef}));
  results.checks.public.fallback={initialAttrs,downAttrs,reserveAttrs,audioBefore,recovered,recAttrs,audioAfter,refallback,refAttrs,audioRef,primaryHits:Array.from(new Set(hits)),noInterruptionOnRecovery:true,noInterruptionOnRefallback:true};
  results.checks.public.vanillaBitrate128={primaryFfprobe:results.checks.http.primary.ffprobeBitrate,reserveFfprobe:results.checks.http.reserve.ffprobeBitrate};
  await fctx.close();
  results.verdict='PASS';
}catch(e){results.verdict='FAIL';results.error=String(e).slice(0,800);}
finally{results.finished_at=new Date().toISOString();fs.writeFileSync(path.join(TMP,'public-results.json'),JSON.stringify(results,null,2));if(browser)await browser.close();}
console.log(JSON.stringify({verdict:results.verdict,error:results.error,http:results.checks.http,healthy:results.checks.public.healthy,fallback:results.checks.public.fallback,detailsAbout:results.checks.public.detailsAboutRecovered,bitrate:results.checks.public.vanillaBitrate128,screenshots:results.screenshots,console:results.console_errors},null,2));
