import { createRequire } from 'module';
import fs from 'fs'; import path from 'path';
const require = createRequire('/scratch/vdr-p16-prod/frontend/package.json');
export const { chromium } = require('playwright');
export const PRIMARY='https://vanilla-dream.cc.cd';
export const RESERVE='https://vanilladream.duckdns.org';
export const EVIDENCE='/scratch/vdr-p16-prod/tests/evidence/polish-16/production-recheck';
export const TMP='/tmp/opencode/p16-prod-recheck';
export function ownerPassword(){
  const text=fs.readFileSync('/workspace/vanilla-dream/deploy-credentials.txt','utf8');
  const m=text.match(/new password[^:\r\n]*:\s*([^\r\n]+)/i);
  if(!m) throw new Error('owner password entry not found');
  const raw=m[1].trim(); const alpha=raw.match(/^[A-Za-z]+/); return alpha?alpha[0]:raw;
}
export function writeState(name,obj){fs.writeFileSync(path.join(TMP,name),JSON.stringify(obj,null,2),{mode:0o600});}
export function readState(name){return JSON.parse(fs.readFileSync(path.join(TMP,name),'utf8'));}
export function makeContext(browser,opts={}){
  return browser.newContext({viewport:opts.viewport||{width:1366,height:768},permissions:opts.permissions||['clipboard-read','clipboard-write'],locale:'ru-RU',...(opts.extra||{})});
}
export async function shot(page,name){const target=path.join(EVIDENCE,name);await page.screenshot({path:target,animations:'disabled'});return target;}
export function sleep(ms){return new Promise(r=>setTimeout(r,ms));}
