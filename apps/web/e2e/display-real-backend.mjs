import { chromium } from '@playwright/test';
import assert from 'node:assert/strict';
const url=process.env.CEO_DISPLAY_REAL_URL;
const project=process.env.CEO_DISPLAY_REAL_PROJECT;
const task=process.env.CEO_DISPLAY_REAL_TASK;
const active=process.env.CEO_DISPLAY_REAL_EXPECT_ACTIVE!=='0';
if (!/^http:\/\/127\.0\.0\.1:\d+$/.test(url) || !project || !task) throw Error('isolated fixture required');
const browser=await chromium.launch({headless:true});
try {
  const page=await browser.newPage({viewport:{width:1440,height:900}});
  const writes=[],errors=[];
  page.on('request',r=>{if(r.url().includes('/api/')&&r.method()!=='GET')writes.push(r.url());});
  page.on('pageerror',e=>{errors.push(e.message);console.log('pageerror',e.message);});
  page.on('console',m=>{if(m.type()==='error')console.log('browser error',m.text().slice(0,400));});
  page.on('response',r=>{if(r.url().includes('/api/'))console.log(r.status(),new URL(r.url()).pathname);});
  await page.goto(url+'/workspace/display?project='+project);
  const frame=page.frameLocator('iframe');
  try {await frame.locator('#host-spider #cards .nm b').getByText('Browser acceptance worker',{exact:true}).waitFor({timeout:8000});} catch(e) {
    console.log('UI', (await page.locator('body').innerText()).slice(0,500));
    await page.screenshot({path:'evidence/display-real-backend-error.png'});console.log('iframes',page.frames().map(f=>f.url()));
    console.log('frame body',await page.frames()[1]?.evaluate(()=>document.body?.innerText.slice(0,300)).catch(()=>''));throw e;
  }
  assert.match(await frame.locator('#host-spider #cards .card[role=button]').innerText(),active?/CLAIMED/:/SEAT/);
  await frame.locator('#host-spider #cards .card[role=button]').click();
  await page.getByRole('dialog').getByRole('button',{name:/Browser acceptance worker/}).click();
  assert.match(await page.getByRole('dialog').innerText(),new RegExp(task));
  await page.getByRole('dialog').getByRole('button',{name:'关闭',exact:true}).click();
  await frame.locator('#host-spider [data-series-pick]').click();
  await frame.locator('[data-theme-id=ops]').click();
  await frame.locator('#host-ops #agents').getByText('Browser acceptance worker',{exact:true}).waitFor();
  assert.equal(await frame.locator('#host-ops #s0').innerText(),'1');
  assert.equal(await frame.locator('#host-ops #s2').innerText(),active?'1':'0');
  if(!active)assert.match(await frame.locator('#host-ops #code').innerText(),/当前执行未核实/);
  assert.deepEqual(writes,[]);
  assert.deepEqual(errors,[]);
  await page.screenshot({path:active?'evidence/display-real-backend.png':'evidence/display-real-backend-expired.png'});
  console.log('Real isolated Kernel HTTP + built UI: '+(active?'valid':'expired')+' lease and detail verified; no writes');
} finally {await browser.close();}
