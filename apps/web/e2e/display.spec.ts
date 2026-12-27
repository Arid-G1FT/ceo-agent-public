import { test, expect } from '@playwright/test';
import type { Page } from '@playwright/test';

const time = new Date().toISOString();
const validLease = new Date(Date.now()+600_000).toISOString();
const projects = [
  {project_id:'p1',title:'Verified Project',status:'ACTIVE',goal:'test'},
  {project_id:'p2',title:'Empty Project',status:'DRAFT',goal:'test'}
];
const rosterFixtures = [3, 12, 25, 1, 5, 6, 7, 8, 11, 13, 14, 15].map(size => {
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
test('the paper-white SPIDER shows safe project records and usable controls',async ({page})=>{
  const m=await fixture(page);const errors:string[]=[];
  page.on('pageerror',x=>errors.push(x.message));page.on('console',x=>{if(x.type()==='error'&&x.text().includes('ReferenceError'))errors.push(x.text());});
  await page.goto('/workspace/display?project=p1');
  const root=page.frameLocator('iframe');
  const spider=root.locator('#host-spider');
  await expectPaperWhite(page);
  await expect(root.locator('.th-host')).toHaveCount(1);
  await expect(root.locator('#host-ops, #tpl-ops')).toHaveCount(0);
  await expect(spider).toHaveCSS('background-color','rgb(241, 236, 219)');
  await expect(spider.locator('#sc')).toBeVisible();
  await expect(spider.locator('#cards')).toContainText('Verified Worker');
  await expect(spider.locator('#cards [data-seat]')).toHaveCount(1);
  await expect(spider.locator('#cards [data-seat=n1] .tg')).toHaveText('1 件工单');
  await expect(spider.locator('#cards [data-seat=n1] .c3 .k')).toHaveText('已接单，开工待确认');
  await expect(spider.locator('#feed li')).toHaveCount(1);
  const receiptAnimation=spider.locator('#board[data-motion]');
  await expect(receiptAnimation).toHaveCount(0);
  const stats=spider.locator('#rvStats > div');
  const active=stats.filter({hasText:'当前接单'}).locator('b');
  await expect(spider.locator('#rules')).toContainText('当前接单');
  await expect(stats.filter({hasText:'工单'}).locator('b')).toHaveText('1');
  await expect(active).toHaveText('1');
  await expect(spider.locator('#outBig')).toHaveText('0');
  await expect(spider.locator('#kTok')).toHaveText('—');
  await expect(spider.locator('#kCost')).toHaveText('—');
  const order=spider.locator('#code .row[role=button]');
  await expect(order.locator('.str')).toHaveText('Build <hello> workflow');
  await expect(order.locator('.cm')).toHaveText('· 已接单，开工待确认');
  expect(await spider.locator('#code hello').count()).toBe(0);
  for(const panel of ['#cards','#code','#feed']){
    await expect(spider.locator(panel)).not.toContainText(/private-session|not-for-display/);
  }
  const toolbar=page.locator('.warroom-route-header');
  const fullscreen=toolbar.getByRole('button',{name:'全屏',exact:true});
  const exitFullscreen=toolbar.getByRole('button',{name:'退出全屏',exact:true});
  await fullscreen.click();
  await expect(exitFullscreen.or(toolbar.getByRole('alert'))).toBeVisible();
  if(await exitFullscreen.isVisible()) await exitFullscreen.click();
  await expect(fullscreen).toBeVisible();
  const pause=toolbar.getByRole('button',{name:'暂停动画'});
  const resume=toolbar.getByRole('button',{name:'继续动画'});
  await pause.click();
  await expect(resume).toHaveAttribute('aria-pressed','true');
  await resume.press('Enter');
  await expect(pause).toHaveAttribute('aria-pressed','false');
  await pause.press('Space');
  await expect(resume).toHaveAttribute('aria-pressed','true');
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
  const dialog=page.getByRole('dialog',{name:'项目记录'});
  await spider.locator('#feed li[role=button]').press('Enter');
  const technical=dialog.locator('.display-record-technical');
  const orderId=technical.getByText('unique-claim',{exact:true});
  await expect(orderId).toBeHidden();
  await technical.locator('summary').click();
  await expect(orderId).toBeVisible();
  await expect(dialog).not.toContainText(/private-session|not-for-display/);
  await page.keyboard.press('Escape');
  await expect(dialog).not.toBeVisible();
  const records=page.locator('.ceo-display-accessible');
  await records.locator('summary').press('Enter');
  await records.getByRole('button',{name:/Build <hello> workflow/}).press('Space');
  await expect(technical.getByText('t1',{exact:true})).toBeHidden();
  await technical.locator('summary').click();
  await expect(technical.getByText('t1',{exact:true})).toBeVisible();
  await expect(dialog.getByRole('link',{name:'待我决定'})).toHaveAttribute('href','/decisions?project=p1');
  await dialog.getByRole('button',{name:'关闭',exact:true}).click();
  await resume.click();
  await expect(pause).toHaveAttribute('aria-pressed','false');
  for(const lease of [new Date(Date.now()-1000).toISOString(), undefined, 'not-a-date']){
    m.lease(lease);await page.getByRole('button',{name:'重新核实'}).click();
    await expect(active).toHaveText('0');
    await expect(order.locator('.cm')).toHaveText('· 有接单记录，进度待确认');
    await expect(spider.locator('#feed li[role=button]')).toHaveCount(1);
    await expect(spider.locator('#cards [data-seat=n1] .tg')).toHaveText('1 件工单');
    await expect(spider.locator('#cards [data-seat=n1] .c3 .k')).toHaveText('有接单记录，进度待确认');
  }
  m.lease(validLease);await page.getByRole('button',{name:'重新核实'}).click();
  await expect(active).toHaveText('1');
  await expect(spider.locator('#feed li[role=button]')).toHaveCount(1);
  await expect(receiptAnimation).toHaveCount(0);
  m.done();await page.getByRole('button',{name:'重新核实'}).click();
  await expect(active).toHaveText('0');
  await expect(stats.filter({hasText:'复核通过'}).locator('b')).toHaveText('1');
  await expect(spider.locator('#outBig')).toHaveText('1');
  await expect(order.locator('.str')).toHaveText('Build <hello> workflow');
  await expect(order.locator('.cm')).toHaveText('· 复核通过');
  const reviewed=spider.locator('#rtab tr[role=button]');
  await expect(reviewed).toHaveCount(1);
  await expect(reviewed.locator('td')).toHaveText(['Build <hello> workflow','复核通过','查看工单']);
  // Actual frame, no external assets or mutating calls, no synthetic traffic.
  await expect(spider.locator('#feed li[role=button]')).toHaveCount(2);
  await expect(spider.locator('#feedMeta')).toHaveText('2 条记录');
  await expect(receiptAnimation).toHaveCount(0);
  expect(m.writes).toEqual([]);expect(m.outsides).toEqual([]);expect(errors).toEqual([]);
  await page.screenshot({path:'evidence/display-kernel-spider.png'});
  await expect(stats.filter({hasText:'工单'}).locator('b')).toHaveText('1');
  await expect(page.getByRole('button',{name:/DEMO|^Kernel$/i})).toHaveCount(0);
  await expect(spider.getByText(/\bDEMO\b|模拟数据|示例数据/i).filter({visible:true})).toHaveCount(0);
  await expect(root.locator('#ceo-demo-watermark')).toHaveCount(0);
});

async function expectPaperWhite(page:Page){
  const shell=page.locator('.warroom-shell');
  await expect(shell).toHaveAttribute('data-warroom-theme','spider');
  await expect(shell).toHaveCSS('background-color','rgb(241, 236, 219)');
  await expect(shell).toHaveCSS('color-scheme','light');
  await expect(page.getByLabel('工作台主题')).toHaveCount(0);
  await expect(page.locator('.warroom-theme, a[href^="/workspace/office"]')).toHaveCount(0);
  await expect(page.getByRole('link',{name:/办公室/})).toHaveCount(0);
  await expect(page.getByText(/OPS 纸面|OPS 夜间/)).toHaveCount(0);
}
test('disconnect, denial and an empty project expose only current verified records on desktop and mobile',async({page})=>{
  const m=await fixture(page);
  await page.goto('/workspace/display?project=p1');const root=page.frameLocator('iframe');
  const spider=root.locator('#host-spider');
  await expect(spider.locator('#cards')).toContainText('Verified Worker');
  m.fail(503);await page.getByRole('button',{name:'重新核实'}).click();
  await expect(page.getByRole('alert')).toContainText('暂时无法更新项目记录');
  await expect(spider.locator('#cards')).not.toContainText('Verified Worker');await expect(spider.locator('#outBig')).toHaveText('—');
  m.fail(403);await page.getByRole('button',{name:'重新核实'}).click();
  await expect(page.getByRole('alert')).toContainText('项目不可访问');
  await expect(spider.locator('#cards')).not.toContainText('Verified Worker');
  m.fail(0);await page.getByRole('button',{name:'重新核实'}).click();
  await expect(spider.locator('#cards')).toContainText('Verified Worker');
  await page.getByLabel('大屏项目').selectOption('p2');
  await expect(spider.locator('#cards')).toContainText('项目还没有登记成员');
  await expect(spider.locator('#outBig')).toHaveText('0');
  await expect(spider.locator('#cards [data-seat]')).toHaveCount(0);
  await expect(spider.locator('#code .row[role=button]')).toHaveCount(0);
  await expect(spider.locator('#feed li[role=button]')).toHaveCount(0);
  await page.setViewportSize({width:390,height:844});
  await expect(page.getByRole('navigation',{name:'主导航'}).getByRole('link',{name:'团队 · 组织与责任',exact:true})).toBeVisible();
  await expect(page.locator('iframe')).toBeVisible();
  await expect(page.getByText('项目暂时没有工单')).toHaveCount(1);
  await expect(page.locator('#main-content > header')).toHaveCount(1);
  await expect(page.getByRole('navigation',{name:'主导航'})).toHaveCount(1);
  await expect(spider.locator('header:visible')).toHaveCount(0);
  await expect(spider.getByRole('button',{name:/主题|全屏|暂停|×[13]/})).toHaveCount(0);
  await expectPaperWhite(page);
  await expect(page.getByRole('button',{name:/DEMO|^Kernel$/i})).toHaveCount(0);
  await expect(page.getByRole('status')).toContainText('项目记录已更新');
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
    await expect(cards.locator('.tg')).toHaveText(seats.map(()=> '0 件工单'));
    expect(await cards.evaluateAll(nodes=>nodes.map(node=>node.getAttribute('data-seat'))))
      .toEqual(seats.map(seat=>seat.node_id));
    expect(await stageHits(centers)).toEqual(seats.map(seat=>({seats:[seat.node_id],tip:seat.title+' · 暂未分到工单'})));
    await expect(spider.locator('#cards [data-seat-highlight]')).toHaveCount(0);
    await expect(spider.locator('#cards .ceo-crawler[data-seat]')).toHaveCount(0);
    await expect(spider.locator('#cards .ceo-crawler')).toHaveText('巡检蛛查看工作动态');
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
  await expect(spider.locator('.ceo-seat-total')).toHaveText('3 位成员');
  await expect(spider.locator('#cards')).not.toContainText('第 1 / 1 页');
  await expect(next).toHaveCount(0);
  await cards.first().press('Enter');
  await expect(dialog.getByRole('heading',{level:1})).toHaveText(small[0].title);
  await dialog.getByRole('button',{name:'关闭',exact:true}).click();

  await picker.selectOption('roster-12');
  await assertSeats(full,twoRows);
  await expect(spider.locator('.ceo-seat-total')).toHaveText('12 位成员');
  await expect(spider.locator('#cards')).not.toContainText('第 1 / 1 页');
  await expect(next).toHaveCount(0);

  await picker.selectOption('roster-25');
  await expect(next).toHaveAccessibleName('25 人 · 第 1 / 3 页，下一页');
  await expect(cards.locator('.nm b')).toHaveText(large.slice(0,12).map(seat=>seat.title));
  await picker.selectOption('p2');
  await expect(spider.locator('#cards')).toContainText('项目还没有登记成员');
  await expect(cards).toHaveCount(0);
  await expect(spider.locator('#cards [data-seat]')).toHaveCount(0);
  await expect(spider.locator('.ceo-seat-total')).toHaveCount(0);
  await expect(next).toHaveCount(0);
  await expect(canvas).toBeVisible();
  expect(await stageHits(twoRows)).toEqual(twoRows.map(()=>({seats:[],tip:null})));
  await expect(spider.locator('#tip')).not.toBeVisible();
  await expect(dialog).not.toBeVisible();
  expect(m.writes).toEqual([]);expect(m.outsides).toEqual([]);
});

test('the team determines card rows and paging never changes the size of the workroom',async({page})=>{
  const m=await fixture(page,rosterFixtures);
  await page.goto('/workspace/display?project=roster-6');
  const spider=page.frameLocator('iframe').locator('#host-spider');
  const frame=page.locator('#warroom-visual');
  const board=spider.locator('#board');
  const picker=page.getByLabel('大屏项目');
  const cards=spider.locator('#cards [data-seat]');
  const next=spider.getByRole('button',{name:/下一页/});
  for(const size of [6,1,5,7,8,11,12,13,14,15,25]){
    if(size!==6)await picker.selectOption('roster-'+size);
    await expect(cards.first().locator('.nm b')).toHaveText('Team '+size+' · 1');
    await expect(cards).toHaveCount(Math.min(12,size));
    const compact=size<=7;
    expect(await board.evaluate(el=>el.classList.contains('compact'))).toBe(compact);
    expect(await frame.evaluate(el=>el.classList.contains('compact'))).toBe(compact);
    expect(await cards.evaluateAll(items=>new Set(items.map(c=>c.getBoundingClientRect().top)).size))
      .toBe(compact?1:2);
    await expect(spider.locator('#cards .ceo-crawler')).toHaveCount(1);
    if(size<=12){
      await expect(spider.locator('.ceo-seat-total')).toHaveText(size+' 位成员');
      await expect(next).toHaveCount(0);
    }else{
      const height=await board.evaluate(el=>el.clientHeight);
      const pages=Math.ceil(size/12);
      for(let i=2;i<=pages;i++){
        await next.press('Enter');
        await expect(next).toBeFocused();
        await expect(next).toHaveAccessibleName(size+' 人 · 第 '+i+' / '+pages+' 页，下一页');
        await expect(cards).toHaveCount(Math.min(12,size-(i-1)*12));
        expect(await board.evaluate(el=>el.clientHeight)).toBe(height);
      }
    }
  }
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
  await expect(page.getByRole('alert')).toContainText('暂时无法更新项目记录');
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
  await expect(root.locator('#host-spider #cards')).toContainText('项目还没有登记成员');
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
  await expect(page.getByRole('dialog')).toContainText('已接单，开工待确认');
  const before=m.endpoints.filter(x=>x==='/api/v1/projects/p1/tasks').length;
  const release=m.holdTasks();
  try{
    m.done();
    await page.clock.fastForward(16000);
    await expect.poll(()=>m.endpoints.filter(x=>x==='/api/v1/projects/p1/tasks').length).toBeGreaterThan(before);
    await expect(page.getByRole('dialog')).toBeVisible();
    await expect(page.getByRole('dialog')).toContainText('已接单，开工待确认');
    await expect(page.locator('.ceo-display-source')).toContainText('项目记录已更新');
  } finally {release();}
  await expect(page.getByRole('dialog')).toContainText('复核通过');
  await expect(page.getByRole('dialog')).toBeVisible();
  expect(m.writes).toEqual([]);
});

test('legacy URLs reach the paper-white warroom and project navigation opens real routes',async({page})=>{
  const m=await fixture(page);
  await page.emulateMedia({colorScheme:'dark'});
  await page.addInitScript(()=>{
    if(window===window.top)sessionStorage.setItem('ceo-warroom-theme','ops-dark');
  });
  await page.goto('/?project=p1');
  await expect(page).toHaveURL(/\/workspace\/display\?project=p1$/);
  const frame=page.frameLocator('iframe');
  const nav=page.getByRole('navigation',{name:'主导航'});
  await expect(frame.locator('#host-spider #cards')).toContainText('Verified Worker');
  await expectPaperWhite(page);
  await expect(nav.getByRole('link')).toHaveText(['作战室','团队','工单','待我决定','交付','对话','项目目录']);
  await expect(nav.getByRole('link',{name:'作战室 · 作战大屏'})).toHaveAttribute('aria-current','page');
  await page.screenshot({path:'evidence/warroom-spider-desktop.png'});
  await page.goto('/workspace/office?project=p2');
  await expect(page).toHaveURL(/\/workspace\/display\?project=p2$/);
  await expect(page.getByLabel('大屏项目')).toHaveValue('p2');
  await expect(frame.locator('#host-spider #cards')).toContainText('项目还没有登记成员');
  await expectPaperWhite(page);
  await page.getByLabel('大屏项目').selectOption('p1');
  await expect(frame.locator('#host-spider #cards')).toContainText('Verified Worker');
  // Reject unauthenticated parent messages and untrusted destinations.
  await page.evaluate(()=>window.postMessage({type:'ceo-warroom-route',route:'decisions'},'*'));
  await expect(page).toHaveURL(/\/workspace\/display\?project=p1$/);
  await frame.locator('#host-spider [data-ceo-route=delivery]').first().click();
  await expect(page).toHaveURL(/\/delivery\?project=p1$/);
  await expectPaperWhite(page);
  await expect(page.getByRole('heading',{name:'可信交付',level:1})).toBeVisible();
  await page.screenshot({path:'evidence/warroom-delivery-desktop.png'});
  await nav.getByRole('link',{name:'作战室 · 作战大屏'}).click();
  await expect(frame.locator('#host-spider #cards')).toContainText('Verified Worker');
  await nav.getByRole('link',{name:'团队 · 组织与责任'}).press('Enter');
  await expect(page).toHaveURL(/\/workspace\/organization\?project=p1$/);
  await expect(page.getByRole('heading',{name:'团队分工',level:1})).toBeVisible();
  await page.getByRole('tab',{name:'分工图',exact:true}).click();
  await expect(page.getByRole('region',{name:'团队分工与工单关系'}).getByRole('button',{name:'Verified Worker',exact:true})).toBeVisible();
  await expectPaperWhite(page);
  await nav.getByRole('link',{name:'对话',exact:true}).click();
  await expect(page).toHaveURL(/\/chat\?project=p1$/);
  await expect(page.getByText('项目助理',{exact:true}).first()).toBeVisible();
  await expectPaperWhite(page);
  await nav.getByRole('link',{name:'待我决定 · 待我决策'}).click();
  await expect(page).toHaveURL(/\/decisions\?project=p1$/);
  await expect(page.getByRole('heading',{name:'待我决定',level:1})).toBeVisible();
  await expectPaperWhite(page);
  await page.setViewportSize({width:390,height:844});
  await page.goto('/decisions?project=p1');
  await expectPaperWhite(page);
  await expect(page.getByRole('heading',{name:'待我决定',level:1})).toBeVisible();
  expect(await page.evaluate(()=>document.documentElement.scrollWidth)).toBeLessThanOrEqual(390);
  await page.screenshot({path:'evidence/warroom-decisions-mobile.png'});
  // A stale project can't navigate from its historical frame; no automatic writes.
  await page.goto('/workspace/display?project=p1');
  await expect(frame.locator('#host-spider #cards')).toContainText('Verified Worker');
  m.fail(500);await page.getByRole('button',{name:'重新核实'}).click();
  await expect(frame.locator('#host-spider [data-ceo-route=delivery]').first()).toHaveAttribute('aria-disabled','true');
  expect(m.writes).toEqual([]);expect(m.outsides).toEqual([]);
});
