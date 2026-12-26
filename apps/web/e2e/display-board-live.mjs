import { chromium, expect } from '@playwright/test';
import assert from 'node:assert/strict';
import { workbenchPanel } from '../../../plugins/ceo-agent/server/client.js';
import { auditPrimaryContrast } from './warroom-contrast.mjs';
const { QA_ORIGIN:origin, QA_TASK:tid, QA_PID:pid, QA_STAGE:stage }=process.env;
if (!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin)||!tid||!pid) throw Error('Isolated fixture only');
const label={CLAIMED:'已领取 / 待开工',RUNNING:'执行中 / 工单状态',SUBMITTED:'待独立复核',DONE:'已验收'}[stage];
const briefLabel={CLAIMED:'已领，待开始',RUNNING:'执行中',SUBMITTED:'已交，独审未确认',DONE:'已签收'}[stage];
if(!label) throw Error('Unknown board phase');
const browser=await chromium.launch({headless:true});
try {
  const context=await browser.newContext({viewport:{width:1440,height:900}});
  const external=[],writes=[],errors=[];
  await context.route('**/*',r=>{
    const u=r.request().url();
    if(u.startsWith('http')&&new URL(u).origin!==origin){external.push(new URL(u).origin);return r.abort();}
    return r.continue();
  });
  const page=await context.newPage();
  await context.addInitScript(()=>addEventListener('message',e=>{if(e.data?.type==='ceo-display-snapshot')window.__qaReadSnapshot=e.data.snapshot;}));
  page.on('pageerror',e=>errors.push(String(e)));
  page.on('request',r=>{if(r.url().includes('/api/')&&r.method()!=='GET')writes.push(r.method());});
  const response=page.waitForResponse(r=>new URL(r.url()).pathname==='/api/v1/workbench/projects/'+pid);
  await page.goto(origin+'/briefing?project='+pid);
  const board=(await (await response).json()).board;
  assert.equal(board.orders.find(x=>x.task_id===tid).phase,stage);
  const brief=page.getByRole('region',{name:'项目简报'});
  await expect(brief).toBeVisible();
  const orderSummary=brief.getByText('工单、用量与可追溯事件',{exact:true});
  await orderSummary.click();
  const line=orderSummary.locator('..').locator('p').filter({hasText:tid});
  // Check the same formal board phase rather than inferring work from a lease.
  await expect(line).toContainText(briefLabel);
  // Exercise official Codex launch pairing against the *real* fixture HTTP
  // responses. Only the ephemeral fixture port substitutes for fixed installation ports.
  const launcher=await workbenchPanel(pid,'http://127.0.0.1:8000',(target,options)=>{
    const paired=new URL(target);
    assert.ok(['8000','7100'].includes(paired.port)&&paired.hostname==='127.0.0.1');
    return fetch(origin+paired.pathname+paired.search,options);
  });
  assert.equal(launcher.status,'READY');
  const panelUrl=new URL(launcher.panel.target.url);
  assert.equal(panelUrl.pathname,'/workspace/display');
  assert.equal(panelUrl.searchParams.get('project'),pid);
  await page.goto(origin+panelUrl.pathname+panelUrl.search);

  const frame=page.frameLocator('iframe');
  const currentFrame=()=>page.frames().find(f=>f!==page.mainFrame());
  const read=()=>currentFrame().evaluate(()=>window.__qaReadSnapshot);
  await expect(frame.locator('#host-spider #outBig')).toHaveText(stage==='DONE'?'1':'0',{timeout:12000});
  const snapshot=await read();
  const task=snapshot.tasks.find(x=>x.id===tid);
  assert.equal(snapshot.tasks.filter(x=>x.id===tid).length,1);
  assert.equal(task.status,label);
  assert.equal(task.active,['CLAIMED','RUNNING'].includes(stage));
  assert.equal(task.accepted,stage==='DONE');
  assert.equal(snapshot.usage,null);
  const agent=snapshot.agents.find(a=>a.tasks.some(t=>t.id===tid));
  async function verifyTheme(host){
    const spider=host==='#host-spider';
    const row=frame.locator(host+' #code .row[role=button]').filter({hasText:task.title});
    await expect(row).toHaveCount(1);
    await expect(row).toContainText(label);
    if(spider)await expect(row.locator('.cm')).toHaveText('· '+label);
    await row.click();
    const dialog=page.getByRole('dialog');
    await expect(dialog).toContainText(tid);
    await expect(dialog).toContainText(label);
    await dialog.getByRole('button',{name:'关闭',exact:true}).click();
    if(task.active||agent&&!agent.active){
      // Synthetic team can contain two identically titled roles. Identify the
      // precise projected node by its unique record and roster position.
      assert.ok(agent);
      const selector=spider?' #cards [data-seat][role=button]':' #agents li[role=button]';
      const seats=frame.locator(host+selector);
      const index=snapshot.agents.findIndex(x=>x.id===agent.id);
      assert.ok(index>=0);
      const pageSize=12;
      const pageIndex=spider?Math.floor(index/pageSize):0;
      for(let i=0;i<pageIndex;i++)await frame.locator(host+' .ceo-seat-next').click();
      await expect(seats).toHaveCount(spider?Math.min(pageSize,snapshot.agents.length-pageIndex*pageSize):snapshot.agents.length);
      const seat=seats.nth(index-pageIndex*pageSize);
      if(spider)await expect(seat).toHaveAttribute('data-seat',agent.id);
      await expect(seat.locator(spider?'.nm b':'.b strong')).toHaveText(agent.title);
      await expect(seat.locator(spider?'.tg':'.r')).toHaveText(task.active?stage:'SEAT');
      if(task.active)await expect(seat).toContainText(label);
    }
  }
  await verifyTheme('#host-spider');
  await page.getByLabel('工作台主题').selectOption('ops');
  await verifyTheme('#host-ops');
  await expect(frame.locator('#host-ops #s2')).toHaveText(task.active?'1':'0');
  await expect(frame.locator('#host-ops #s4')).toHaveText(task.accepted?'1':'0');
  if(stage==='RUNNING'){
    await context.setOffline(true);
    try{
      await page.getByRole('button',{name:'重新核实'}).click();
      await expect(page.getByRole('alert')).toContainText('状态陈旧');
      await expect(frame.locator('#host-ops #code')).not.toContainText(label);
      assert.equal((await read()).counts,null);
    } finally {await context.setOffline(false);}
    await page.getByRole('button',{name:'重新核实'}).click();
    await verifyTheme('#host-ops');
    assert.equal((await read()).tasks.find(t=>t.id===tid).status,label);
  }
  const expectedManagers=Object.entries(board.roles).filter(([key,role])=>key!=='OWNER'&&role==='负责人');
  const row=frame.locator('#host-ops #code .row[role=button]').filter({hasText:task.title});
  await row.click();
  const dialog=page.getByRole('dialog');
  if(expectedManagers.length===1&&board.project_status!=='COMPLETED'){
    const link=dialog.getByRole('link',{name:'本项目负责人对话'});
    const target=new URL(await link.getAttribute('href'),origin);
    assert.equal(target.pathname,'/decisions');assert.equal(target.searchParams.get('project'),pid);
    assert.equal(target.searchParams.get('focus'),'role');assert.equal(target.searchParams.get('id'),expectedManagers[0][0]);
    await link.click();
    await expect(page.getByRole('region',{name:'目录原项'})).toContainText('负责人');
    await expect(page.getByText('chief-of-staff',{exact:true})).toHaveCount(0);
    await auditPrimaryContrast(page);
  }else{
    await expect(dialog).toContainText('本项目负责人专属对话入口尚未核实');
  }
  assert.deepEqual(writes,[]);
  assert.deepEqual(external,[]);
  assert.deepEqual(errors,[]);
  console.log('Verified actual board phase in both themes and detail, no writes: '+stage);
} finally {await browser.close();}
