import {chromium,expect} from '@playwright/test';
import assert from 'node:assert/strict';
import { auditPrimaryContrast } from './warroom-contrast.mjs';
const f=JSON.parse(process.env.DIRECTORY_FIXTURE || '{}');
if(!/^http:\/\/127\.0\.0\.1:\d+$/.test(f.url)) throw Error('isolated loopback fixture required');
const ctx=await chromium.launch({headless:true});
try {
  const c=await ctx.newContext({serviceWorkers:'block'}), page=await c.newPage(), writes=[];
  page.setDefaultTimeout(6500);
  page.on('request',r=>{if(r.method()==='POST') writes.push(new URL(r.url()).pathname)});
  const url=(path)=>f.url+path, listing='/workspace/directory', inbox=()=>page.goto(url(listing+'?view=inbox'));
  const row=(id)=>page.locator('article[data-project="'+id+'"]');
  async function auditPaperWhite(button){
    await expect(button).toBeEnabled();
    await expect(page.locator('.warroom-shell')).toHaveAttribute('data-warroom-theme','spider');
    await expect(page.getByLabel('工作台主题')).toHaveCount(0);
    await auditPrimaryContrast(page);
    await button.hover();
    await auditPrimaryContrast(page);
  }

  await page.goto(url('/briefing'));
  await page.getByRole('navigation',{name:'主导航'}).getByRole('link',{name:'项目目录',exact:true}).click();
  await expect(row(f.a).getByRole('link',{name:/答复原问题/})).toBeVisible();
  await expect(row(f.b).getByRole('link',{name:/答复原问题/})).toBeVisible();
  await expect(page.getByText('First private question',{exact:true})).toHaveCount(0);
  const a=await row(f.a).getByRole('link',{name:/答复原问题/}).getAttribute('href');
  assert.equal(writes.length,0);
  const cross=new URL(a,f.url); cross.searchParams.set('project',f.b);
  await page.goto(cross.href); await expect(page.getByText(/无法确认这是本项目本轮/)).toBeVisible();
  const stale=new URL(a,f.url); stale.searchParams.set('round','old');
  await page.goto(stale.href); await expect(page.getByText(/无法确认这是本项目本轮/)).toBeVisible();
  assert.equal(writes.length,0);
  await page.goto(url(a));
  const unlock=page.getByRole('button',{name:/恢复本人身份|本人验证并解锁/});
  await unlock.click();
  await expect(page.getByText('First private question',{exact:true})).toBeVisible();
  await expect(page.getByText('Other private question',{exact:true})).toHaveCount(0);
  const ans=page.getByRole('textbox',{name:/First private question/});
  await ans.fill('Bound answer');
  await page.getByRole('button',{name:'提交答复'}).dblclick({timeout:4000}).catch(()=>{});
  await expect(page.getByText(/答复已记录，等待提问人确认/)).toBeVisible();
  await expect(page.getByRole('button',{name:'提交答复'})).toHaveCount(0);
  await expect(page.getByRole('link',{name:'返回跨项目目录'})).toHaveAttribute('href', listing);
  await expect(page.getByText(/无法确认这是本项目本轮/)).toHaveCount(0);
  await page.reload(); await expect(page.getByText(/无法确认这是本项目本轮/)).toBeVisible();
  await expect(page.getByText(/答复已记录/)).toHaveCount(0);
  await inbox(); await expect(row(f.a).getByText(/本轮未查到/)).toBeVisible();
  await expect(row(f.b).getByRole('link',{name:/答复原问题/})).toBeVisible();
  await page.getByRole('link',{name:'交付证据',exact:true}).click();
  await expect(row(f.stale).getByText(/当前证据待核对/)).toBeVisible();
  await expect(row(f.stale).getByRole('link',{name:'record.md'})).toHaveCount(0);
  const old='/delivery?'+new URLSearchParams({project:f.stale,focus:'asset',id:f.old,round:JSON.stringify([null,f.stale_receipt])});
  // Cold deep link: delay ONLY the genuine registry response. The real artifact API
  // can already return the stale row. Nothing may mount the ordinary download in between.
  const race=await c.newPage(), registry='**/api/v1/projects';
  let held, release;
  const observed=new Promise(r=>held=r), barrier=new Promise(r=>release=r);
  await race.addInitScript(()=>{
    window.observedDownloads=[];
    const record=node=>{
      if (node instanceof Element && (node.matches('a[download]') || node.querySelector('a[download]'))) window.observedDownloads.push(true);
    };
    new MutationObserver(ms=>ms.forEach(m=>{if(m.type==='attributes') record(m.target); else m.addedNodes.forEach(record);})).
      observe(document,{subtree:true,childList:true,attributes:true,attributeFilter:['download']});
  });
  await race.route(registry,async route=>{const response=await route.fetch();held();await barrier;await route.fulfill({response});});
  await race.goto(url(old)); await observed;
  try {
    const found=await race.evaluate(async ({project,id})=>{
      const r=await fetch('/api/v1/projects/'+encodeURIComponent(project)+'/artifacts');
      const body=await r.json(); return r.ok && body.some(a=>a.artifact_id===id);
    },{project:f.stale,id:f.old}); assert.equal(found,true);
    await expect(race.getByText(/正在核对原项目与入口类型/)).toBeVisible();
    await expect(race.locator('main a[download],main form,main .decision-actions,main #project-questions')).toHaveCount(0);
    assert.deepEqual(await race.evaluate(()=>window.observedDownloads),[]);
  } finally {release();}
  await expect(race.getByText(/无法确认这是本项目本轮/)).toBeVisible();
  assert.deepEqual(await race.evaluate(()=>window.observedDownloads),[]);
  await race.unroute(registry);
  await race.route(registry,r=>r.fulfill({status:403,contentType:'application/json',body:'{"detail":"denied"}'}));
  await race.reload(); await expect(race.locator('.global-alert')).toBeVisible();
  await expect(race.locator('main a[download],main form,main .decision-actions,main #project-questions')).toHaveCount(0);
  await race.unroute(registry); await race.locator('.global-alert button').click();
  await expect(race.getByText(/无法确认这是本项目本轮/)).toBeVisible(); assert.deepEqual(await race.evaluate(()=>window.observedDownloads),[]);
  await race.close();
  const generic='/delivery?'+new URLSearchParams({project:f.ordinary,focus:'asset',id:f.ordinary_asset,round:''});
  await page.goto(url(generic)); await expect(page.getByText('ordinary-record.md',{exact:true})).toBeHidden();
  await page.getByText('查看核对记录',{exact:true}).click();
  await expect(page.getByText('ordinary-record.md',{exact:true})).toBeVisible();
  await expect(page.locator('a[download]')).toHaveCount(1); // Existing ordinary route; never click it.
  await auditPaperWhite(page.locator('a[download]'));
  await page.goto(url(old)); await expect(page.getByText(/无法确认这是本项目本轮/)).toBeVisible();
  await expect(page.getByRole('link',{name:/下载/})).toHaveCount(0);
  await page.goto(url(listing+'?view=assets'));
  const artifact=row(f.a).getByRole('link',{name:'record.md'});
  const art=await artifact.getAttribute('href');
  const boardResponse=page.waitForResponse(r=>new URL(r.url()).pathname==='/api/v1/workbench/projects/'+f.a);
  await artifact.click();
  const order=(await (await boardResponse).json()).board.orders.find(t=>t.task_id===f.order);
  assert.ok(order?.title);
  await expect(page.getByRole('heading',{name:order.title,level:1,exact:true})).toBeVisible();
  await expect(page.getByText('record.md',{exact:true})).toBeHidden();
  await page.getByText('查看核对记录',{exact:true}).click();
  await expect(page.getByText('record.md',{exact:true})).toBeVisible();
  await expect(page.getByText(/用户验收仍需单独确认/)).toBeVisible(); await expect(page.getByRole('link',{name:/下载/})).toHaveCount(0);
  const wrongAsset=new URL(art,f.url); wrongAsset.searchParams.set('project',f.b);
  await page.goto(wrongAsset.href); await expect(page.getByText(/无法确认这是本项目本轮/)).toBeVisible();
  await inbox(); await row(f.a).getByText(/可能需要跟进的工单/).click();
  await row(f.a).locator('a[href*="focus=order"]').click();
  // Full document loads create a new window identity; its grant must not follow the link.
  await unlock.click(); await page.getByText('退回工单整改',{exact:true}).click();
  await page.getByRole('textbox',{name:'工单整改原因'}).fill('Isolated correction');
  await page.getByRole('button',{name:'要求整改'}).click();
  await expect(page.getByText(/整改要求已记录/)).toBeVisible();
  await inbox(); await page.getByRole('link',{name:'团队',exact:true}).click();
  const manager=row(f.b).getByRole('link',{name:'负责人',exact:true});
  await manager.click();
  await unlock.click();
  await expect(page.locator('select:disabled').filter({has:page.locator('option[value="'+f.manager+'"]')})).toHaveValue(f.manager);
  await page.getByRole('textbox',{name:'要问的问题'}).fill('Question for B only');
  await auditPaperWhite(page.getByRole('button',{name:'提交问题'}));
  await page.getByRole('button',{name:'提交问题'}).click();
  await expect(page.getByText('Question for B only',{exact:true})).toBeVisible();
  await inbox();
  await row(f.b).getByText(/可能需要跟进的工单/).click();
  await row(f.b).locator('a[href*="focus=order"]').first().click();
  await unlock.click();
  const remind=page.getByRole('button',{name:'提醒本人领单'});
  await remind.click(); await expect(remind).toBeDisabled();
  await inbox(); const choice=await row(f.x).getByRole('link',{name:/Local choice/}).getAttribute('href');
  await row(f.x).getByRole('link',{name:/Local choice/}).click();
  await auditPaperWhite(page.getByRole('button',{name:/批准请求/}));
  await page.getByRole('button',{name:'拒绝',exact:true}).click();
  await expect(page.getByText(/无法确认这是本项目本轮/)).toBeVisible();
  await page.goto(url(choice)); await expect(page.getByText(/无法确认这是本项目本轮/)).toBeVisible();
  await inbox(); await expect(row(f.y).getByRole('link',{name:/Local choice/})).toBeVisible();
  const droute='**/api/v1/workbench/projects/'+f.b;
  await page.route(droute,r=>r.fulfill({status:403,contentType:'application/json',body:'{"detail":"forbidden"}'}));
  await page.reload(); await expect(row(f.b).getByText(/无权读取/)).toBeVisible(); await expect(row(f.b).getByRole('link')).toHaveCount(0);
  await page.unroute(droute);
  await page.goto(url('/decisions?project='+f.b));
  await page.getByRole('textbox',{name:'撤销原因'}).fill('Isolated test withdrawal');
  await page.getByRole('button',{name:'撤销实施授权'}).click();
  await expect(page.getByText(/已撤销，禁止继续执行/)).toBeVisible();
  await inbox(); await expect(row(f.b).getByText(/授权已撤回/)).toBeVisible();
  await page.goto(cross.href); await expect(page.getByText(/无法确认这是本项目本轮/)).toBeVisible();
  await inbox(); await expect(row(f.b).getByText(/授权已撤回/)).toBeVisible();
  await c.setOffline(true); await expect(page.getByText(/离线，无法核对各项目/)).toBeVisible();
  assert.equal(writes.filter(p=>p.endsWith('/messages')).length,4);
  assert.equal(writes.filter(p=>p.endsWith('/reject')).length,1);
} finally {await ctx.close();}
