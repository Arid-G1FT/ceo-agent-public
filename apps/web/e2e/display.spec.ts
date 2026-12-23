import { test, expect } from '@playwright/test';
import type { Page } from '@playwright/test';

const time = new Date().toISOString();
const validLease = new Date(Date.now()+600_000).toISOString();
const projects = [
  {project_id:'p1',title:'Verified Project',status:'ACTIVE',goal:'test'},
  {project_id:'p2',title:'Empty Project',status:'DRAFT',goal:'test'}
];
const identity = {agent_id:'worker-a',harness:'codex',provider_session_id:'private-session-must-not-cross-frame'};
const event = {event_id:'unique-claim',project_id:'p1',event_type:'HOST_ATTEMPT_CLAIMED',cursor:1,created_at:time,payload:{attempt_id:'a1',identity, secret:'not-for-display'}};
const run = {attempt_id:'a1',task_id:'t1',execution_round_seq:1,status:'RUNNING',provider:'host',host_identity:identity,lease_expires_at:validLease,evidence:[],artifact_ids:[],evidence_ids:[]};
const entries = { task_id:'t1',project_id:'p1',node_id:'n1',title:'Build <hello> workflow',status:'IN_PROGRESS',attempt_ids:['a1'] };
function fixture(page:Page){
  let fail=0,done=false,lease:string|null|undefined=validLease,listed=projects,listStatus=200;
  let taskGate:Promise<void>|undefined;
  const writes:string[]=[],outsides:string[]=[];
  const endpoints:string[]=[];
  const status=()=>({ ...entries,status:done?'DONE':'IN_PROGRESS'});
  return page.route('**/*', async route=>{
    const req=route.request(), u=new URL(req.url());
    if(u.protocol==='data:'||u.protocol==='about:')return route.continue();
    if(u.hostname!=='127.0.0.1'){outsides.push(u.hostname);return route.abort();}
    if(!u.pathname.startsWith('/api/'))return route.continue();
    endpoints.push(u.pathname);
    if(req.method()!=='GET')writes.push(req.method()+u.pathname);
    const api=u.pathname.slice('/api/v1'.length);
    if(listStatus!==200&&api==='/projects')return route.fulfill({status:listStatus,contentType:'application/json',body:'{}'});
    if(api==='/projects/p1/tasks'&&taskGate)await taskGate;
    if(fail && api==='/projects/p1/tasks')return route.fulfill({status:fail,contentType:'application/json',body:JSON.stringify({detail:'error'})});
    const replies: Record<string,unknown> = {
      '/projects':listed, '/projects/p1':projects[0], '/projects/p2':projects[1],
      '/projects/p1/tasks':[status()], '/projects/p2/tasks':[],
      '/projects/p1/responsibilities':[{node_id:'n1',title:'Verified Worker',runtime_profile:'workflow_worker',project_id:'p1'}],'/projects/p2/responsibilities':[],
      '/projects/p1/artifacts':[], '/projects/p2/artifacts':[], '/decisions':[],
      '/projects/p1/events':{items:[event,event,...(done?[{...event,event_id:'review',event_type:'HOST_REVIEW_SUBMITTED',cursor:2,payload:{attempt_id:'a1',review_id:'rv1',independent:true,accepted:true}}]:[])],next_cursor:done?2:1,latest_cursor:done?2:1},
      '/projects/p2/events':{items:[],next_cursor:0,latest_cursor:0},
      '/attempts/a1':done?{...run,status:'COMPLETED',review:{review_id:'rv1',attempt_id:'a1',status:'APPROVED',reviewer_type:'HOST_INDEPENDENT',conclusion:'PASSED'}}:{...run,lease_expires_at:lease},
    };
    const data=replies[api];
    if(data===undefined)return route.fulfill({status:404,contentType:'application/json',body:'{}'});
    return route.fulfill({contentType:'application/json',body:JSON.stringify(data)});
  }).then(()=>({writes,outsides,endpoints,fail:(v:number)=>{fail=v;},done:()=>{done=true;},lease:(value:string|null|undefined)=>{lease=value;},list:(value:typeof projects)=>{listed=value;},listStatus:(value:number)=>{listStatus=value;},holdTasks:()=>{
    let release!:()=>void;taskGate=new Promise<void>(resolve=>release=resolve);
    return ()=>{taskGate=undefined;release();};
  }}));
}
test('actual workbench route renders original Spider and Ops, with safe project records and usable controls',async ({page})=>{
  const m=await fixture(page);const errors:string[]=[];
  page.on('pageerror',x=>errors.push(x.message));page.on('console',x=>{if(x.type()==='error'&&x.text().includes('ReferenceError'))errors.push(x.text());});
  await page.goto('/workspace/display?project=p1');
  const root=page.frameLocator('iframe');
  const spider=root.locator('#host-spider');
  await expect(spider.locator('#cards')).toContainText('Verified Worker');
  await expect(spider.locator('#feed li')).toHaveCount(1);
  await expect(spider.locator('#outBig')).toHaveText('0');
  await expect(spider.locator('#kTok')).toHaveText('—');
  await expect(spider.locator('#kCost')).toHaveText('—');
  await expect(spider.locator('#code')).toContainText('Build <hello> workflow');
  expect(await spider.locator('#code hello').count()).toBe(0);
  await expect(spider.locator('#cards')).not.toContainText('private-session');
  await spider.locator('#btnFull').click();
  await expect(spider.locator('#btnFull')).toContainText(/退出全屏|不支持/);
  if ((await spider.locator('#btnFull').textContent())==='退出全屏') await spider.locator('#btnFull').click();
  await spider.locator('#btnPause').click();await expect(spider.locator('#btnPause')).toHaveAttribute('aria-pressed','true');
  await spider.locator('#btnSpeed').click();await expect(spider.locator('#btnSpeed')).toHaveAttribute('aria-pressed','true');
  await spider.locator('#cards .card[role=button]').click();
  await expect(page.getByRole('dialog')).toContainText('Verified Worker');
  await page.getByRole('dialog').getByRole('button',{name:/Build/}).click();
  await expect(page.getByRole('dialog')).toContainText('t1');
  await page.getByRole('button',{name:'关闭',exact:true}).click();
  await spider.locator('[data-series-pick]').click();
  await root.locator('[data-theme-id=ops]').click();
  const ops=root.locator('#host-ops');
  await expect(ops.locator('#s0')).toHaveText('1');await expect(ops.locator('#s1')).toHaveText('1');
  await expect(ops.locator('#agents')).toContainText('Verified Worker');
  await expect(ops.locator('#pcBox').locator('canvas')).toBeVisible();
  await ops.locator('[data-m=project]').click(); await ops.locator('[data-m=rerun]').click();await ops.locator('[data-m=advect]').click();
  await ops.locator('#theme').click();await expect(ops).toHaveAttribute('data-theme',/dark|light/);
  await ops.locator('#pause').click();await expect(ops.locator('#pause')).toHaveAttribute('aria-pressed','true');
  await ops.locator('#feed li[role=button]').click();await expect(page.getByRole('dialog')).toContainText('unique-claim');
  await page.getByRole('button',{name:'关闭',exact:true}).click();
  for(const lease of [new Date(Date.now()-1000).toISOString(), undefined, 'not-a-date']){
    m.lease(lease);await page.getByRole('button',{name:'重新核实'}).click();
    await expect(ops.locator('#s2')).toHaveText('0');
    await expect(ops.locator('#code')).toContainText('领单记录 / 当前执行未核实');
    await expect(ops.locator('#feed li')).toHaveCount(1);
    await ops.locator('[data-series-pick]').click();await root.locator('[data-theme-id=spider]').click();
    await expect(spider.locator('#cards .card[role=button]')).toContainText('SEAT');
    await expect(spider.locator('#code')).toContainText('当前执行未核实');
    await spider.locator('[data-series-pick]').click();await root.locator('[data-theme-id=ops]').click();
  }
  m.lease(validLease);await page.getByRole('button',{name:'重新核实'}).click();
  await expect(ops.locator('#s2')).toHaveText('1');
  m.done();await page.getByRole('button',{name:'重新核实'}).click();
  await expect(ops.locator('#s4')).toHaveText('1');await expect(ops.locator('#s2')).toHaveText('0');
  await expect(ops.locator('#feed li')).toHaveCount(2);
  await ops.locator('[data-series-pick]').click();await root.locator('[data-theme-id=spider]').click();
  await expect(spider.locator('#outBig')).toHaveText('1');
  // Actual frame, no external assets or mutating calls, no synthetic traffic.
  await expect(spider.locator('#feed li')).toHaveCount(2);
  expect(m.writes).toEqual([]);expect(m.outsides).toEqual([]);expect(errors).toEqual([]);
  await page.screenshot({path:'evidence/display-kernel-spider.png'});
  await spider.locator('[data-series-pick]').click();await root.locator('[data-theme-id=ops]').click();
  await page.screenshot({path:'evidence/display-kernel-ops.png'});
  await page.getByRole('button',{name:'原版 DEMO'}).click();
  await expect(root.locator('#ceo-demo-watermark')).toContainText('DEMO ONLY');
  await page.screenshot({path:'evidence/display-original-spider.png'});
  await root.locator('#host-spider [data-series-pick]').click();await root.locator('[data-theme-id=ops]').click();
  await expect(root.locator('#host-ops #s0')).toHaveText('64');
  await page.screenshot({path:'evidence/display-original-ops.png'});
});
test('disconnect, denial, empty project, responsive and explicit original demo never masquerade as fresh',async({page})=>{
  const m=await fixture(page);
  await page.goto('/workspace/display?project=p1');const root=page.frameLocator('iframe');
  const spider=root.locator('#host-spider');
  await expect(spider.locator('#cards')).toContainText('Verified Worker');
  m.fail(503);await page.getByRole('button',{name:'重新核实'}).click();
  await expect(page.getByRole('alert')).toContainText('状态陈旧');
  await expect(spider.locator('#cards')).not.toContainText('Verified Worker');await expect(spider.locator('#outBig')).toHaveText('—');
  m.fail(403);await page.getByRole('button',{name:'重新核实'}).click();
  await expect(page.getByRole('alert')).toContainText('项目不可访问');
  await expect(spider.locator('#cards')).not.toContainText('Verified Worker');
  m.fail(0);await page.getByRole('button',{name:'重新核实'}).click();
  await expect(spider.locator('#cards')).toContainText('Verified Worker');
  await page.getByLabel('大屏项目').selectOption('p2');
  await expect(spider.locator('#cards')).toContainText('No verified responsibility nodes');
  await expect(spider.locator('#outBig')).toHaveText('0');
  await page.setViewportSize({width:390,height:844});
  await expect(page.getByRole('link',{name:/返回工作台/})).toBeVisible();
  await expect(page.locator('iframe')).toBeVisible();
  await expect(page.getByText('无正式工单')).toHaveCount(1);
  await page.getByRole('button',{name:'原版 DEMO'}).click();
  await expect(root.locator('#ceo-demo-watermark')).toContainText('DEMO ONLY');
  await expect(page.getByRole('status')).toContainText('模拟数据');
  await expect(root.locator('#host-spider #cards .card')).toHaveCount(14);
  await root.locator('#host-spider [data-series-pick]').click();await root.locator('[data-theme-id=ops]').click();
  await expect(root.locator('#host-ops #s0')).toHaveText('64');
  await page.getByRole('button',{name:'Kernel',exact:true}).click();
  await expect(spider.locator('#outBig')).toHaveText('0');
  await expect(root.locator('#ceo-demo-watermark')).toHaveCount(0);
  expect(m.writes).toEqual([]);expect(m.outsides).toEqual([]);
  await page.screenshot({path:'evidence/display-kernel-mobile.png'});
});


test('empty or unavailable project roster automatically recovers without retrying denied lists',async({page})=>{
  const m=await fixture(page);
  await page.clock.install({time:new Date()});
  m.list([]);
  await page.goto('/workspace/display');
  const root=page.frameLocator('iframe');
  await expect(page.getByRole('status')).toContainText('暂无项目');
  await expect(root.locator('#host-spider #cards')).not.toContainText('Verified Worker');
  m.list(projects);
  await page.clock.fastForward(16000);
  await expect(root.locator('#host-spider #cards')).toContainText('Verified Worker');
  expect(m.endpoints.filter(x=>x==='/api/v1/projects').length).toBeLessThanOrEqual(3);

  m.listStatus(503);
  await page.reload();
  await expect(page.getByRole('alert')).toContainText('状态陈旧');
  await expect(root.locator('#host-spider #cards')).not.toContainText('Verified Worker');
  m.listStatus(200);
  await page.clock.fastForward(16000);
  await expect(root.locator('#host-spider #cards')).toContainText('Verified Worker');

  for (const denied of [401,403]) {
    m.listStatus(denied);
    await page.reload();
    await expect(page.getByRole('alert')).toContainText('项目不可访问');
    const deniedCount=m.endpoints.filter(x=>x==='/api/v1/projects').length;
    await page.clock.fastForward(32000);
    expect(m.endpoints.filter(x=>x==='/api/v1/projects').length).toBe(deniedCount);
    await expect(page.getByLabel('大屏项目')).not.toContainText('Verified Project');
    await expect(root.locator('#host-spider #cards')).not.toContainText('Verified Worker');
  }
  expect(m.writes).toEqual([]);
});


test('background roster revocation clears previously visible names and details, while single-project denial stays scoped',async({page})=>{
  const m=await fixture(page);
  await page.clock.install({time:new Date()});
  await page.goto('/workspace/display?project=p1');
  const root=page.frameLocator('iframe');
  for(const denied of [401,403]){
    await expect(root.locator('#host-spider #cards')).toContainText('Verified Worker');
    await root.locator('#host-spider #cards .card[role=button]').click();
    await expect(page.getByRole('dialog')).toContainText('Verified Worker');
    m.listStatus(denied);
    await page.clock.fastForward(16000);
    await expect(page.getByRole('alert')).toContainText('项目不可访问');
    await expect(page.getByRole('dialog')).not.toBeVisible();
    await expect(page.getByLabel('大屏项目')).not.toContainText('Verified Project');
    await expect(page.getByLabel('大屏项目')).not.toContainText('Empty Project');
    await expect(page.getByLabel('大屏项目')).toHaveValue('');
    await expect(page.locator('main')).not.toContainText('Verified Worker');
    await expect(root.locator('#host-spider #cards')).not.toContainText('Verified Worker');
    const count=m.endpoints.filter(x=>x==='/api/v1/projects').length;
    await page.clock.fastForward(32000);
    expect(m.endpoints.filter(x=>x==='/api/v1/projects').length).toBe(count);
    m.listStatus(200);
    await page.getByRole('button',{name:'重新核实'}).click();
    await expect(root.locator('#host-spider #cards')).toContainText('Verified Worker');
  }
  m.fail(403);
  await page.clock.fastForward(16000);
  await expect(page.getByRole('alert')).toContainText('项目不可访问');
  await expect(page.getByLabel('大屏项目')).toContainText('Verified Project');
  await expect(page.getByLabel('大屏项目')).toContainText('Empty Project');
  await expect(root.locator('#host-spider #cards')).not.toContainText('Verified Worker');
  await page.getByLabel('大屏项目').selectOption('p2');
  await expect(root.locator('#host-spider #cards')).toContainText('No verified responsibility nodes');
  expect(m.writes).toEqual([]);
});

test('healthy background roster success while details GET waits keeps the open record until complete update',async({page})=>{
  const m=await fixture(page);
  await page.clock.install({time:new Date()});
  await page.goto('/workspace/display?project=p1');
  const root=page.frameLocator('iframe');
  await expect(root.locator('#host-spider #cards')).toContainText('Verified Worker');
  await root.locator('#host-spider #cards .card[role=button]').click();
  await page.getByRole('dialog').getByRole('button',{name:/Build/}).click();
  await expect(page.getByRole('dialog')).toContainText('已领取 / 租约有效');
  const before=m.endpoints.filter(x=>x==='/api/v1/projects/p1/tasks').length;
  const release=m.holdTasks();
  try{
    m.done();
    await page.clock.fastForward(16000);
    await expect.poll(()=>m.endpoints.filter(x=>x==='/api/v1/projects/p1/tasks').length).toBeGreaterThan(before);
    await expect(page.getByRole('dialog')).toBeVisible();
    await expect(page.getByRole('dialog')).toContainText('已领取 / 租约有效');
    await expect(page.locator('.ceo-display-source')).toContainText('Kernel 只读快照');
  } finally {release();}
  await expect(page.getByRole('dialog')).toContainText('已验收');
  await expect(page.getByRole('dialog')).toBeVisible();
  expect(m.writes).toEqual([]);
});

test('canonical warroom navigation and original controls lead to real routes; theme follows direct links and mobile',async({page})=>{
  const m=await fixture(page);
  await page.goto('/?project=p1');
  await expect(page).toHaveURL(/\/workspace\/display\?project=p1/);
  const frame=page.frameLocator('iframe');
  await expect(frame.locator('#host-spider #cards')).toContainText('Verified Worker');
  await page.screenshot({path:'evidence/warroom-spider-desktop.png'});
  // Reject unauthenticated parent messages and untrusted destinations.
  await page.evaluate(()=>window.postMessage({type:'ceo-warroom-route',route:'decisions'},'*'));
  await expect(page).toHaveURL(/\/workspace\/display/);
  await frame.locator('#host-spider [data-ceo-route=delivery]').first().click();
  await expect(page).toHaveURL(/\/delivery\?project=p1/);
  await expect(page.locator('.warroom-shell')).toHaveAttribute('data-warroom-theme','spider');
  await expect(page.getByRole('heading',{name:'可信交付',level:1})).toBeVisible();
  await page.screenshot({path:'evidence/warroom-delivery-desktop.png'});
  await page.getByRole('navigation',{name:'主导航'}).getByRole('link',{name:/作战大屏/}).click();
  await expect(frame.locator('#host-spider #cards')).toContainText('Verified Worker');
  await frame.locator('#host-spider [data-series-pick]').click();
  await frame.locator('[data-theme-id=ops]').click();
  await expect(page.locator('.warroom-shell')).toHaveAttribute('data-warroom-theme','ops');
  await expect(frame.locator('#host-ops #agents')).toContainText('Verified Worker');
  await frame.locator('#host-ops #theme').click();
  await expect(page.locator('.warroom-shell')).toHaveAttribute('data-warroom-theme','ops-dark');
  await frame.locator('#host-ops [data-ceo-route=decisions]').click();
  await expect(page).toHaveURL(/\/decisions\?project=p1/);
  await expect(page.locator('.warroom-shell')).toHaveAttribute('data-warroom-theme','ops-dark');
  await expect(page.getByRole('heading',{name:'待我决策',level:1})).toBeVisible();
  await page.goto('/decisions?project=p1');
  await expect(page.locator('.warroom-shell')).toHaveAttribute('data-warroom-theme','ops-dark');
  await page.getByLabel('工作台主题').selectOption('spider');
  await page.setViewportSize({width:390,height:844});
  await expect(page.locator('.warroom-shell')).toHaveAttribute('data-warroom-theme','spider');
  expect(await page.evaluate(()=>document.documentElement.scrollWidth)).toBeLessThanOrEqual(390);
  await page.screenshot({path:'evidence/warroom-decisions-mobile.png'});
  // A stale project can't navigate from its historical frame; no automatic writes.
  await page.goto('/workspace/display?project=p1');
  await expect(frame.locator('#host-spider #cards')).toContainText('Verified Worker');
  m.fail(500);await page.getByRole('button',{name:'重新核实'}).click();
  await expect(frame.locator('#host-spider [data-ceo-route=delivery]').first()).toHaveAttribute('aria-disabled','true');
  expect(m.writes).toEqual([]);expect(m.outsides).toEqual([]);
});
