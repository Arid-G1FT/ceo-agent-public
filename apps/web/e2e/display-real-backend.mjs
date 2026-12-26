import { chromium, expect } from '@playwright/test';
import assert from 'node:assert/strict';
import { auditPrimaryContrast } from './warroom-contrast.mjs';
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
  try {await expect(frame.locator('#host-spider #cards .nm b')).toHaveText('Browser acceptance worker',{timeout:8000});} catch(e) {
    console.log('UI', (await page.locator('body').innerText()).slice(0,500));
    await page.screenshot({path:'evidence/display-real-backend-error.png'});console.log('iframes',page.frames().map(f=>f.url()));
    console.log('frame body',await page.frames()[1]?.evaluate(()=>document.body?.innerText.slice(0,300)).catch(()=>''));throw e;
  }
  await expect(frame.locator('#host-spider #cards .card[role=button] .tg')).toHaveText(active?'CLAIMED':'SEAT');
  await frame.locator('#host-spider #cards .card[role=button]').click();
  await expect(page.getByRole('dialog')).toContainText('本项目负责人专属对话入口尚未核实');
  await expect(page.getByRole('dialog').locator('a[href^="/chat"]')).toHaveCount(0);
  await page.getByRole('dialog').getByRole('button',{name:/Browser acceptance worker/}).click();
  assert.match(await page.getByRole('dialog').innerText(),new RegExp(task));
  await page.getByRole('dialog').getByRole('button',{name:'关闭',exact:true}).click();
  await page.getByLabel('工作台主题').selectOption('ops');
  await frame.locator('#host-ops #agents').getByText('Browser acceptance worker',{exact:true}).waitFor();
  assert.equal(await frame.locator('#host-ops #s0').innerText(),'1');
  assert.equal(await frame.locator('#host-ops #s2').innerText(),active?'1':'0');
  if(!active)assert.match(await frame.locator('#host-ops #code').innerText(),/当前执行未核实/);
  // Explicit Chat navigation still opens the actual global chief-of-staff, not a project-manager impostor.
  let contrastCount=0;
  for(const theme of ['spider','ops','ops-dark']){
    await page.getByLabel('工作台主题').selectOption(theme);
    await expect(page.locator('.warroom-shell')).toHaveAttribute('data-warroom-theme',theme);
    if(theme==='spider'){
      const speed=page.getByRole('button',{name:'动画倍速'});
      await speed.click();
      await page.getByRole('button',{name:'暂停动画'}).click();
      await expect(speed).toHaveAttribute('aria-pressed','true');
      await expect(page.getByRole('button',{name:'继续动画'})).toHaveAttribute('aria-pressed','true');
      contrastCount+=await auditPrimaryContrast(page);
      await page.getByRole('button',{name:'继续动画'}).click();
      await speed.click();
    }
    contrastCount+=await auditPrimaryContrast(page);
    await page.getByRole('navigation',{name:'主导航'}).getByRole('link',{name:/对话/}).click();
    await expect(page).toHaveURL(new RegExp('/chat\\?project='+project+'$'));
    await expect(page.getByText('chief-of-staff',{exact:true})).toBeVisible();
    const send=page.getByRole('button',{name:'发送',exact:true});
    await expect(send).toBeEnabled();
    contrastCount+=await auditPrimaryContrast(page);
    await send.hover();
    await page.waitForTimeout(250);
    contrastCount+=await auditPrimaryContrast(page);
    await page.getByRole('navigation',{name:'主导航'}).getByRole('link',{name:/作战大屏/}).click();
    await expect(page.locator('iframe')).toBeVisible();
  }
  console.log('Rendered primary controls audited in all three theme variants: '+contrastCount);
  assert.deepEqual(writes,[]);
  assert.deepEqual(errors,[]);
  await page.screenshot({path:active?'evidence/display-real-backend.png':'evidence/display-real-backend-expired.png'});
  console.log('Real isolated Kernel HTTP + built UI: '+(active?'valid':'expired')+' lease and detail verified; no writes');
} finally {await browser.close();}
