import { chromium, expect } from '@playwright/test';
import assert from 'node:assert/strict';
import { workbenchPanel } from '../../../plugins/ceo-agent/server/client.js';
import { auditPrimaryContrast } from './warroom-contrast.mjs';
const { QA_ORIGIN:origin, QA_TASK:tid, QA_PID:pid, QA_STAGE:stage }=process.env;
if (!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin)||!tid||!pid) throw Error('Isolated fixture only');
const label={CLAIMED:'已接单，等待开工',RUNNING:'正在执行',SUBMITTED:'已提交，等待复核',DONE:'复核通过'}[stage];
const briefLabel={CLAIMED:'已领，待开始',RUNNING:'执行中',SUBMITTED:'已交，独审未确认',DONE:'工单已完成'}[stage];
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
  const spider=frame.locator('#host-spider');
  const currentFrame=()=>page.frames().find(f=>f!==page.mainFrame());
  const read=()=>currentFrame().evaluate(()=>window.__qaReadSnapshot);
  await expect(spider.locator('#outBig')).toHaveText(stage==='DONE'?'1':'0',{timeout:12000});
  await expect.poll(async()=>(await read())?.tasks.some(x=>x.id===tid)).toBe(true);
  const snapshot=await read();
  const task=snapshot.tasks.find(x=>x.id===tid);
  assert.equal(snapshot.tasks.filter(x=>x.id===tid).length,1);
  assert.equal(task.status,label);
  assert.equal(task.active,['CLAIMED','RUNNING'].includes(stage));
  assert.equal(task.accepted,stage==='DONE');
  assert.equal(snapshot.usage,null);
  const agent=snapshot.agents.find(a=>a.tasks.some(t=>t.id===tid));
  const row=spider.locator('#code .row[role=button]').filter({hasText:task.title});
  const dialog=page.getByRole('dialog',{name:'项目记录'});
  const activity=spider.locator('#rvStats > div').filter({hasText:'已接手'}).locator('b');
  async function verifyBoard(){
    await expect(row).toHaveCount(1);
    await expect(row).toContainText(label);
    await expect(row.locator('.cm')).toHaveText('· '+label);
    await expect(activity).toHaveText(task.active?'1':'0');
    await expect(spider.locator('#outBig')).toHaveText(task.accepted?'1':'0');
    await row.press('Enter');
    const technical=dialog.locator('.display-record-technical');
    const orderId=technical.getByText(tid,{exact:true});
    await expect(orderId).toBeHidden();
    await technical.locator('summary').click();
    await expect(orderId).toBeVisible();
    await expect(dialog).toContainText(label);
    await dialog.getByRole('button',{name:'关闭',exact:true}).click();
    if(task.active||agent&&!agent.active){
      // Synthetic team can contain two identically titled roles. Identify the
      // precise projected node by its unique record and roster position.
      assert.ok(agent);
      const seats=spider.locator('#cards [data-seat][role=button]');
      const index=snapshot.agents.findIndex(x=>x.id===agent.id);
      assert.ok(index>=0);
      const pageSize=12;
      const pageIndex=Math.floor(index/pageSize);
      for(let i=0;i<pageIndex;i++)await spider.locator('.ceo-seat-next').click();
      await expect(seats).toHaveCount(Math.min(pageSize,snapshot.agents.length-pageIndex*pageSize));
      const seat=seats.nth(index-pageIndex*pageSize);
      await expect(seat).toHaveAttribute('data-seat',agent.id);
      await expect(seat.locator('.nm b')).toHaveText(agent.title);
      await expect(seat.locator('.tg')).toHaveText(agent.tasks.length+' 件工单');
      if(task.active)await expect(seat.locator('.c3 .k')).toHaveText(label);
    }
  }
  await expect(page.locator('.warroom-shell')).toHaveAttribute('data-warroom-theme','spider');
  await expect(page.getByLabel('工作台主题')).toHaveCount(0);
  await expect(frame.locator('#host-ops')).toHaveCount(0);
  await verifyBoard();
  if(stage==='RUNNING'){
    await context.setOffline(true);
    try{
      await page.getByRole('button',{name:'重新核实'}).click();
      await expect(page.getByRole('alert')).toContainText('暂时无法更新项目记录');
      await expect(spider.locator('#code')).not.toContainText(label);
      await expect(spider.locator('#code .row[role=button]')).toHaveCount(0);
      await expect(spider.locator('#cards [data-seat]')).toHaveCount(0);
      await expect(spider.locator('#feed li[role=button]')).toHaveCount(0);
      await expect(activity).toHaveText('—');
      const stale=await read();
      assert.equal(stale.counts,null);
      assert.deepEqual(stale.tasks,[]);
      assert.deepEqual(stale.agents,[]);
      assert.deepEqual(stale.events,[]);
    } finally {await context.setOffline(false);}
    await page.getByRole('button',{name:'重新核实'}).click();
    await verifyBoard();
    assert.equal((await read()).tasks.find(t=>t.id===tid).status,label);
  }
  const expectedManagers=Object.entries(board.roles).filter(([key,role])=>key!=='OWNER'&&role==='负责人');
  await row.click();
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
    await expect(dialog).toContainText('负责人对话入口待确认。');
  }
  assert.deepEqual(writes,[]);
  assert.deepEqual(external,[]);
  assert.deepEqual(errors,[]);
  console.log('Verified actual board phase on SPIDER and in detail, no writes: '+stage);
} finally {await browser.close();}
