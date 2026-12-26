import { test, expect } from '@playwright/test';
import type { Page } from '@playwright/test';

const time = new Date().toISOString();
const validLease = new Date(Date.now()+600_000).toISOString();
const projects = [
  {project_id:'p1',title:'Verified Project',status:'ACTIVE',goal:'test'},
  {project_id:'p2',title:'Empty Project',status:'DRAFT',goal:'test'}
];
const rosterFixtures = [3, 12, 25].map(size => {
  const id = `roster-${size}`;
  return {
    project: {project_id:id,title:`Roster of ${size}`,status:'ACTIVE',goal:'test'},
    seats: Array.from({length:size}, (_, index) => ({
      node_id:`${id}-${index + 1}`, title:`Team ${size} · ${index + 1}`,
      runtime_profile:size === 3 && index === 0 ? 'project_manager' : 'workflow_worker', project_id:id,
    })),
  };
});
const identity = {agent_id:'worker-a',harness:'codex',provider_session_id:'private-session-must-not-cross-frame'};
const event = {event_id:'unique-claim',project_id:'p1',event_type:'HOST_ATTEMPT_CLAIMED',cursor:1,created_at:time,payload:{attempt_id:'a1',identity, secret:'not-for-display'}};
const run = {attempt_id:'a1',task_id:'t1',execution_round_seq:1,status:'RUNNING',provider:'host',host_identity:identity,lease_expires_at:validLease,evidence:[],artifact_ids:[],evidence_ids:[]};
const entries = { task_id:'t1',project_id:'p1',node_id:'n1',title:'Build <hello> workflow',status:'IN_PROGRESS',attempt_ids:['a1'] };
function fixture(page:Page, rosters:typeof rosterFixtures = []){
  let fail=0,done=false,lease:string|null|undefined=validLease,listStatus=200;
  let listed=[...projects,...rosters.map(({project})=>project)];
  const rosterReplies = Object.fromEntries(rosters.flatMap(({project,seats})=>{
    const path = '/projects/'+project.project_id;
    return [
      [path,project],[path+'/responsibilities',seats],[path+'/tasks',[]],[path+'/artifacts',[]],
      [path+'/events',{items:[],next_cursor:0,latest_cursor:0}],
    ];
  }));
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
      ...rosterReplies,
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
  const theme=page.getByLabel('工作台主题');
  await expect(spider.locator('#cards')).toContainText('Verified Worker');
  await expect(spider.locator('#cards [data-seat=n1] .tg')).toHaveText('CLAIMED');
  await expect(spider.locator('#feed li')).toHaveCount(1);
  await expect(spider.locator('#outBig')).toHaveText('0');
  await expect(spider.locator('#kTok')).toHaveText('—');
  await expect(spider.locator('#kCost')).toHaveText('—');
  const order=spider.locator('#code .row[role=button]');
  await expect(order.locator('.str')).toHaveText('Build <hello> workflow');
  await expect(order.locator('.cm')).toHaveText('· 已领取 / 租约有效');
  expect(await spider.locator('#code hello').count()).toBe(0);
  await expect(spider.locator('#cards')).not.toContainText('private-session');
  const toolbar=page.locator('.warroom-route-header');
  const fullscreen=toolbar.getByRole('button',{name:'全屏',exact:true});
  const exitFullscreen=toolbar.getByRole('button',{name:'退出全屏',exact:true});
  await fullscreen.click();
  await expect(exitFullscreen.or(toolbar.getByRole('alert'))).toBeVisible();
  if(await exitFullscreen.isVisible()) await exitFullscreen.click();
  await expect(fullscreen).toBeVisible();
  await toolbar.getByRole('button',{name:'暂停动画'}).click();
  await expect(toolbar.getByRole('button',{name:'继续动画'})).toHaveAttribute('aria-pressed','true');
  const speed=toolbar.getByRole('button',{name:'动画倍速'});
  await expect(speed).toHaveText('×1');
  await speed.click();
  await expect(speed).toHaveText('×3');
  await expect(speed).toHaveAttribute('aria-pressed','true');
  await speed.click();
  await expect(speed).toHaveText('×1');
  await expect(speed).toHaveAttribute('aria-pressed','false');
  await spider.locator('#cards .card[role=button]').click();
  await expect(page.getByRole('dialog')).toContainText('Verified Worker');
  await page.getByRole('dialog').getByRole('button',{name:/Build/}).click();
  await expect(page.getByRole('dialog')).toContainText('t1');
  await page.getByRole('button',{name:'关闭',exact:true}).click();
  await theme.selectOption('ops');
  const ops=root.locator('#host-ops');
  await expect(ops.locator('#s0')).toHaveText('1');await expect(ops.locator('#s1')).toHaveText('1');
  await expect(ops.locator('#agents')).toContainText('Verified Worker');
  await expect(ops.locator('#pcBox').locator('canvas')).toBeVisible();
  await ops.locator('[data-m=project]').click(); await ops.locator('[data-m=rerun]').click();await ops.locator('[data-m=advect]').click();
  await expect(ops).toHaveAttribute('data-theme','light');
  await ops.locator('#theme').click();await expect(ops).toHaveAttribute('data-theme','dark');
  await expect(theme).toHaveValue('ops-dark');
  await expect(ops.locator('#pause')).toHaveAttribute('aria-pressed','true');
  await ops.locator('#pause').click();await expect(ops.locator('#pause')).toHaveAttribute('aria-pressed','false');
  await ops.locator('#pause').click();await expect(ops.locator('#pause')).toHaveAttribute('aria-pressed','true');
  await ops.locator('#feed li[role=button]').click();await expect(page.getByRole('dialog')).toContainText('unique-claim');
  await page.getByRole('button',{name:'关闭',exact:true}).click();
  for(const lease of [new Date(Date.now()-1000).toISOString(), undefined, 'not-a-date']){
    m.lease(lease);await page.getByRole('button',{name:'重新核实'}).click();
    await expect(ops.locator('#s2')).toHaveText('0');
    await expect(ops.locator('#code')).toContainText('领单记录 / 当前执行未核实');
    await expect(ops.locator('#feed li')).toHaveCount(1);
    await theme.selectOption('spider');
    await expect(spider.locator('#cards [data-seat=n1] .tg')).toHaveText('SEAT');
    await expect(spider.locator('#code')).toContainText('当前执行未核实');
    await theme.selectOption('ops');
  }
  m.lease(validLease);await page.getByRole('button',{name:'重新核实'}).click();
  await expect(ops.locator('#s2')).toHaveText('1');
  m.done();await page.getByRole('button',{name:'重新核实'}).click();
  await expect(ops.locator('#s4')).toHaveText('1');await expect(ops.locator('#s2')).toHaveText('0');
  await expect(ops.locator('#feed li')).toHaveCount(2);
  await theme.selectOption('spider');
  await expect(spider.locator('#outBig')).toHaveText('1');
  await expect(order.locator('.str')).toHaveText('Build <hello> workflow');
  await expect(order.locator('.cm')).toHaveText('· 已验收');
  // Actual frame, no external assets or mutating calls, no synthetic traffic.
  await expect(spider.locator('#feed li')).toHaveCount(2);
  expect(m.writes).toEqual([]);expect(m.outsides).toEqual([]);expect(errors).toEqual([]);
  await page.screenshot({path:'evidence/display-kernel-spider.png'});
  await theme.selectOption('ops');
  await expect(ops).toBeVisible();
  await page.screenshot({path:'evidence/display-kernel-ops.png'});
  await expect(ops.locator('#s0')).toHaveText('1');
  await expect(page.getByRole('button',{name:/DEMO|^Kernel$/i})).toHaveCount(0);
  await expect(ops.getByText(/\bDEMO\b|模拟数据|示例数据/i).filter({visible:true})).toHaveCount(0);
  await expect(root.locator('#ceo-demo-watermark')).toHaveCount(0);
});
test('disconnect, denial and an empty project expose only current verified records on desktop and mobile',async({page})=>{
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
  await expect(spider.locator('#cards')).toContainText('暂无已登记职责');
  await expect(spider.locator('#outBig')).toHaveText('0');
  await expect(spider.locator('#cards [data-seat]')).toHaveCount(0);
  await expect(spider.locator('#code .row[role=button]')).toHaveCount(0);
  await expect(spider.locator('#feed li[role=button]')).toHaveCount(0);
  await page.setViewportSize({width:390,height:844});
  await expect(page.getByRole('navigation',{name:'主导航'}).getByRole('link',{name:'工作台',exact:true})).toBeVisible();
  await expect(page.locator('iframe')).toBeVisible();
  await expect(page.getByText('无正式工单')).toHaveCount(1);
  await expect(page.locator('#main-content > header')).toHaveCount(1);
  await expect(page.getByRole('navigation',{name:'主导航'})).toHaveCount(1);
  await expect(spider.locator('header:visible')).toHaveCount(0);
  await expect(spider.getByRole('button',{name:/主题|全屏|暂停|×[13]/})).toHaveCount(0);
  await expect(page.getByLabel('工作台主题')).toHaveCount(1);
  await expect(page.getByRole('button',{name:/DEMO|^Kernel$/i})).toHaveCount(0);
  await expect(page.getByRole('status')).toContainText('Kernel 只读快照');
  await expect(spider.getByText(/DEMO|模拟数据|示例数据|模拟运行/i).filter({visible:true})).toHaveCount(0);
  await expect(root.locator('#ceo-demo-watermark')).toHaveCount(0);
  expect(m.writes).toEqual([]);expect(m.outsides).toEqual([]);
  await page.screenshot({path:'evidence/display-kernel-mobile.png'});
});

test('Spider seats match Kernel responsibilities across a 25-person roster, smaller projects, and an empty project',async({page})=>{
  const m=await fixture(page,rosterFixtures);
  await page.goto('/workspace/display?project=roster-25');
  const spider=page.frameLocator('iframe').locator('#host-spider');
  const cards=spider.locator('#cards [data-seat][role=button]');
  const canvas=spider.locator('#sc');
  const next=spider.getByRole('button',{name:/下一页/});
  const picker=page.getByLabel('大屏项目');
  const dialog=page.getByRole('dialog');
  const [small,full,large]=rosterFixtures.map(({seats})=>seats);
  // The desk centers are in the workroom canvas' logical coordinates.
  const columns=[276,420,564,708,852,996];
  const twoRows=[276,412].flatMap(y=>columns.map(x=>[x,y]));
  function stageHits(centers:number[][]){
    return canvas.evaluate((stage,points)=>{
      const root=stage.getRootNode() as ShadowRoot;
      const rect=stage.getBoundingClientRect();
      const tip=root.querySelector<HTMLElement>('#tip')!;
      const visited=points.map(([x,y])=>{
        stage.dispatchEvent(new PointerEvent('pointermove',{
          clientX:rect.left+rect.width*x/1340,clientY:rect.top+rect.height*y/562,
        }));
        return {
          seats:[...root.querySelectorAll('#cards [data-seat-highlight]')].map(card=>card.getAttribute('data-seat')),
          tip:tip.hidden?null:tip.textContent,
        };
      });
      stage.dispatchEvent(new PointerEvent('pointerleave'));
      return visited;
    },centers);
  }
  async function assertSeats(seats:typeof small, centers:number[][]) {
    await expect(spider.locator('#cards [data-seat]')).toHaveCount(seats.length);
    await expect(cards.locator('.nm b')).toHaveText(seats.map(seat=>seat.title));
    await expect(cards.locator('.tg')).toHaveText(seats.map(()=> 'SEAT'));
    expect(await cards.evaluateAll(nodes=>nodes.map(node=>node.getAttribute('data-seat'))))
      .toEqual(seats.map(seat=>seat.node_id));
    expect(await stageHits(centers)).toEqual(seats.map(seat=>({seats:[seat.node_id],tip:seat.title+' · 已登记 / 无工单'})));
    await expect(spider.locator('#cards [data-seat-highlight]')).toHaveCount(0);
    await expect(spider.locator('#cards .ceo-crawler[data-seat]')).toHaveCount(0);
    await expect(spider.locator('#cards .ceo-crawler')).toHaveText('巡检蛛回执定位');
  }

  await assertSeats(large.slice(0,12),twoRows);
  await expect(next).toHaveAccessibleName('25 人 · 第 1 / 3 页，下一页');
  await next.click();
  await assertSeats(large.slice(12,24),twoRows);
  await expect(next).toHaveAccessibleName('25 人 · 第 2 / 3 页，下一页');
  await next.press('Enter');
  await assertSeats(large.slice(24),[[636,344]]);
  await expect(next).toHaveAccessibleName('25 人 · 第 3 / 3 页，下一页');

  await canvas.scrollIntoViewIfNeeded();
  const stageBox=await canvas.boundingBox();
  if(!stageBox) throw Error('Spider workroom canvas has no bounding box');
  await page.mouse.click(stageBox.x+stageBox.width*636/1340,stageBox.y+stageBox.height*344/562);
  await expect(dialog.getByRole('heading',{level:1})).toHaveText(large[24].title);
  await dialog.getByRole('button',{name:'关闭',exact:true}).click();
  await next.click();
  await expect(cards.locator('.nm b')).toHaveText(large.slice(0,12).map(seat=>seat.title));
  await next.click();
  await expect(next).toHaveAccessibleName('25 人 · 第 2 / 3 页，下一页');

  await picker.selectOption('roster-3');
  await assertSeats(small,[[1196,204],[564,344],[708,344]]);
  await expect(spider.locator('.ceo-seat-page')).toHaveText('3 人 · 第 1 / 1 页');
  await expect(next).toHaveCount(0);
  await cards.first().press('Enter');
  await expect(dialog.getByRole('heading',{level:1})).toHaveText(small[0].title);
  await dialog.getByRole('button',{name:'关闭',exact:true}).click();

  await picker.selectOption('roster-12');
  await assertSeats(full,twoRows);
  await expect(spider.locator('.ceo-seat-page')).toHaveText('12 人 · 第 1 / 1 页');
  await expect(next).toHaveCount(0);

  await picker.selectOption('roster-25');
  await expect(next).toHaveAccessibleName('25 人 · 第 1 / 3 页，下一页');
  await expect(cards.locator('.nm b')).toHaveText(large.slice(0,12).map(seat=>seat.title));
  await picker.selectOption('p2');
  await expect(spider.locator('#cards')).toContainText('暂无已登记职责');
  await expect(cards).toHaveCount(0);
  await expect(spider.locator('#cards [data-seat]')).toHaveCount(0);
  await expect(spider.locator('.ceo-seat-page')).toHaveCount(0);
  await expect(next).toHaveCount(0);
  await expect(canvas).toBeVisible();
  expect(await stageHits(twoRows)).toEqual(twoRows.map(()=>({seats:[],tip:null})));
  await expect(spider.locator('#tip')).not.toBeVisible();
  await expect(dialog).not.toBeVisible();
  expect(m.writes).toEqual([]);expect(m.outsides).toEqual([]);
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
  await expect(root.locator('#host-spider #cards')).toContainText('暂无已登记职责');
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
  await page.getByLabel('工作台主题').selectOption('ops');
  await expect(page.locator('.warroom-shell')).toHaveAttribute('data-warroom-theme','ops');
  await expect(frame.locator('#host-ops #agents')).toContainText('Verified Worker');
  await page.getByLabel('工作台主题').selectOption('ops-dark');
  await expect(page.locator('.warroom-shell')).toHaveAttribute('data-warroom-theme','ops-dark');
  await expect(frame.locator('#host-ops')).toHaveAttribute('data-theme','dark');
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
