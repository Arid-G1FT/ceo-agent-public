// @vitest-environment jsdom
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter } from 'react-router-dom';
import { expect, it, vi } from 'vitest';
import { ApiError } from '../api';
import DisplayPage from './DisplayPage';
import { WarroomNavigation, WarroomShell } from './WarroomShell';
import { readFile, readProjects, type FileData } from '../office/records';

vi.mock('../office/records',async(importOriginal)=>({
  ...await importOriginal<typeof import('../office/records')>(),
  readProjects:vi.fn(async()=>[]),
  readFile:vi.fn(),
}));

it('names the pending count for keyboard and screen reader navigation',()=>{
  const view=render(<MemoryRouter><WarroomNavigation pending={3}/></MemoryRouter>);
  const decision=screen.getByRole('link',{name:/待我决[定策]/});
  const label=decision.getAttribute('aria-label');
  view.unmount();
  expect(label).toContain('3 条待决策');
});

it('uses one command bar and one live drawing surface, with local motion controls',async()=>{
  sessionStorage.setItem('ceo-warroom-theme','ops-dark');
  const client=new QueryClient();
  const view=render(<MemoryRouter initialEntries={['/workspace/display']}>
    <QueryClientProvider client={client}><WarroomShell><DisplayPage/></WarroomShell></QueryClientProvider>
  </MemoryRouter>);
  const frame=screen.getByTitle('项目作战室画布') as HTMLIFrameElement;
  expect(screen.queryByRole('button',{name:/DEMO/})).toBeNull();
  expect(frame.getAttribute('sandbox')).toBe('allow-scripts');
  expect(screen.queryByLabelText('工作台主题')).toBeNull();
  expect(screen.queryByRole('link',{name:/办公室/})).toBeNull();
  expect(screen.getByRole('link',{name:/组织与责任/})).toBeTruthy();
  expect(frame.closest('.warroom-shell')?.getAttribute('data-warroom-theme')).toBe('spider');
  expect(frame.srcdoc).not.toMatch(/host-ops|tpl-ops|data-series-pick|id="picker"/);
  sessionStorage.removeItem('ceo-warroom-theme');
  expect(frame.srcdoc).toContain('data-mode="kernel"');
  expect(screen.getByRole('navigation',{name:'主导航'}).closest('header')).toBeTruthy();
  expect(screen.getByText('CEO Agent')).toBeTruthy();
  const send=vi.spyOn(frame.contentWindow!,'postMessage');
  fireEvent.click(screen.getByRole('button',{name:'暂停动画'}));
  await waitFor(()=>expect(send).toHaveBeenCalledWith({type:'ceo-display-motion',paused:true},'*'));
  expect(screen.getByRole('button',{name:'继续动画'}).getAttribute('aria-pressed')).toBe('true');
  expect(screen.getByRole('button',{name:'全部记录'}).hasAttribute('disabled')).toBe(true);
  await waitFor(()=>expect(screen.getByRole('status').textContent).toBe('暂无项目'));
  fireEvent.click(screen.getByRole('button',{name:'全屏'}));
  await screen.findByRole('button',{name:'退出全屏'});
  const exit={type:'ceo-display-escape'};
  fireEvent(window,new MessageEvent('message',{source:window,origin:'null',data:exit}));
  expect(screen.getByRole('button',{name:'退出全屏'})).toBeTruthy();
  fireEvent(window,new MessageEvent('message',{source:frame.contentWindow,origin:'null',data:exit}));
  expect(screen.getByRole('button',{name:'全屏'})).toBeTruthy();
  view.unmount();
  client.clear();
});

it('keeps decorative wheel marks free of generated usage figures',async()=>{
  const wheel=(await import('./cyberdaddy-v2.js?raw')).default;
  expect(wheel.includes('labelVal(')).toBe(false);
});

it('retains verified animations waiting for another seat page but discards stale events',async()=>{
  const wheel=(await import('./cyberdaddy-v2.js?raw')).default;
  const clear=wheel.slice(wheel.indexOf('  function clearMotion('),wheel.indexOf('  function playReceipt('));
  const update=wheel.slice(wheel.indexOf('  function realSpider('),wheel.indexOf('  function seatAt('));
  const run=new Function('fresh','projectPaused',[
    'const tip={},flyTip={},host={},CEO_DATA={agents:[{id:"second"}],projectPaused},ceoFresh=()=>fresh;',
    'const pageSize=1,paused=false,assignSeats=agents=>agents.map(a=>({a})),trackReceipts=()=>[];',
    'const noop=()=>{},sampleUsage=noop,renderSeats=noop,renderLivePanels=noop,layout=noop,drawReviewTotals=noop,paintLive=noop;',
    'let page=0,shown=[{a:{id:"first"}}],hoverAg=1,motionUntil=1,wheelRot=0,wheelKick=0;',
    'const packets=[],rings=[],papers=[],shots=[],flyInputs=[],receiptQueue=["review","deliver"],played=[];',
    'const SP={q:[],webs:[]},release=noop,R={stage:{x:0,y:0}},SW=1,SH=1,plantLegs=noop,showPhase=noop;',
    'const nextReceipt=()=>played.push(receiptQueue.shift());',
    clear,update,'realSpider();return {played,receiptQueue};',
  ].join('\n'));
  expect(run(true)).toEqual({played:['review'],receiptQueue:['deliver']});
  expect(run(false)).toEqual({played:[],receiptQueue:[]});
  expect(run(true,true)).toEqual({played:[],receiptQueue:[]});
});

it('plays a newly observed receipt once its motion is verified without replaying initial, paused or stale history',async()=>{
  const wheel=(await import('./cyberdaddy-v2.js?raw')).default;
  // Load the real frame message helpers without starting the canvas loop in jsdom.
  const createTracker=new Function('addEventListener',wheel.split('\nfunction mountSpider(')[0]+'\nreturn ceoReceiptTracker;')(vi.fn());
  const track=createTracker({start:{},handoff:{}});
  const fresh=(...events:{id:string;cursor:number;motion?:string}[])=>({state:'fresh',events});
  const initial={id:'existing',cursor:1,motion:'start'};
  const waiting={id:'new-start',cursor:2};
  const started={...waiting,motion:'start'};
  const submitted={id:'submission',cursor:3,motion:'handoff'};
  const delayed={id:'later-start',cursor:4};
  const paused={id:'paused-start',cursor:5,motion:'start'};
  expect(track(fresh(initial),true)).toEqual([]);
  expect(track(fresh(waiting,initial),true)).toEqual([]);
  expect(track(fresh(submitted,started,initial),true)).toEqual([started,submitted]);
  expect(track(fresh(submitted,started,initial),true)).toEqual([]);
  expect(track(fresh(delayed,submitted,started,initial),true)).toEqual([]);
  expect(track({state:'stale'},false)).toEqual([]);
  expect(track(fresh({...delayed,motion:'start'},submitted),true)).toEqual([]);
  expect(track(fresh(paused),false)).toEqual([]);
  expect(track(fresh(paused),true)).toEqual([]);
});

function displayFile(projectId:string,member:string):FileData {
  return {
    project:{project_id:projectId,title:projectId,status:'ACTIVE',goal:'',engineering:false},
    nodes:[{node_id:member,title:member,runtime_profile:'workflow_worker'}], tasks:[], events:[],
    checked:'2026-12-22T11:00:00Z',decisions:[],earlierNodes:[],artifacts:[],
  };
}

it('keeps the same complete project snapshot through a manual check and clears it on permission failure',async()=>{
  const initial=displayFile('p1','核实前成员'), updated=displayFile('p1','核实后成员');
  vi.mocked(readProjects).mockResolvedValue([initial.project]);
  let resolveUpdate!:(file:FileData)=>void;
  const pending=new Promise<FileData>(resolve=>{resolveUpdate=resolve;});
  vi.mocked(readFile).mockResolvedValueOnce(initial).mockReturnValueOnce(pending).mockRejectedValue(new ApiError(403,'denied'));
  const client=new QueryClient();
  const view=render(<MemoryRouter initialEntries={['/workspace/display?project=p1']}>
    <QueryClientProvider client={client}><WarroomShell><DisplayPage/></WarroomShell></QueryClientProvider>
  </MemoryRouter>);
  try {
    await waitFor(()=>expect(screen.getByRole('status').textContent).toContain('项目记录已更新'));
    const frame=screen.getByTitle('项目作战室画布') as HTMLIFrameElement;
    const send=vi.spyOn(frame.contentWindow!,'postMessage');
    fireEvent.click(screen.getByRole('button',{name:'重新核实'}));
    await waitFor(()=>expect(readFile).toHaveBeenCalledTimes(2));
    expect(screen.getByRole('status').textContent).toBe('正在更新项目记录…');
    expect(screen.getByText(/核实前成员/)).toBeTruthy();
    expect(send.mock.calls.some(([message])=>message.type==='ceo-display-snapshot'&&message.snapshot.state!=='fresh')).toBe(false);
    resolveUpdate(updated);
    await waitFor(()=>expect(send).toHaveBeenCalledWith(expect.objectContaining({snapshot:expect.objectContaining({
      state:'fresh',agents:[expect.objectContaining({title:'核实后成员'})],
    })}),'*'));
    expect(screen.getByTitle('项目作战室画布')).toBe(frame);
    fireEvent.click(screen.getByRole('button',{name:'重新核实'}));
    await waitFor(()=>expect(screen.getByRole('alert').textContent).toContain('项目不可访问'));
    expect(screen.queryByText(/核实前成员|核实后成员/)).toBeNull();
    expect(screen.getByRole('button',{name:'全部记录'}).hasAttribute('disabled')).toBe(true);
  } finally {
    view.unmount();client.clear();
    vi.mocked(readProjects).mockResolvedValue([]);
    vi.mocked(readFile).mockReset();
  }
});

it('distinguishes same-name projects and preserves the parent pause choice across a switch',async()=>{
  const one=displayFile('p1','项目一成员'), two=displayFile('p2','项目二成员');
  one.project.title=two.project.title='周末放映';
  const registered={...one.project,project_id:'p3',title:'周末放映（第 1 项）'};
  vi.mocked(readProjects).mockResolvedValue([two.project,registered,one.project]);
  vi.mocked(readFile).mockImplementation(async project=>project.project_id==='p1'?one:two);
  const client=new QueryClient();
  const view=render(<MemoryRouter initialEntries={['/workspace/display?project=p1']}>
    <QueryClientProvider client={client}><WarroomShell><DisplayPage/></WarroomShell></QueryClientProvider>
  </MemoryRouter>);
  try {
    await screen.findByText(/项目一成员/);
    const picker=screen.getByRole('combobox',{name:'大屏项目'}) as HTMLSelectElement;
    expect([...picker.options].map(option=>[option.value,option.text])).toEqual([
      ['p2','2 · 周末放映'], ['p3','周末放映（第 1 项）'], ['p1','1 · 周末放映'],
    ]);
    expect(picker.selectedOptions[0].text).toBe('1 · 周末放映');
    const oldFrame=screen.getByTitle('项目作战室画布') as HTMLIFrameElement;
    const oldWindow=oldFrame.contentWindow;
    let abandoned:AbortSignal|undefined;
    let finish!: (file:FileData)=>void;
    const delayed=new Promise<FileData>(resolve=>{finish=resolve;});
    vi.mocked(readFile).mockImplementationOnce((_,signal)=>{abandoned=signal;return delayed;});
    fireEvent.click(screen.getByRole('button',{name:'暂停动画'}));
    fireEvent.click(screen.getByRole('button',{name:'重新核实'}));
    await waitFor(()=>expect(abandoned?.aborted).toBe(false));
    fireEvent.change(picker,{target:{value:'p2'}});
    await screen.findByText(/项目二成员/);
    expect(picker.value).toBe('p2');
    expect(picker.selectedOptions[0].text).toBe('2 · 周末放映');
    await waitFor(()=>expect(abandoned?.aborted).toBe(true));
    finish(displayFile('p1','已取消读取的成员'));
    expect(screen.queryByText(/项目一成员|已取消读取的成员/)).toBeNull();
    const frame=screen.getByTitle('项目作战室画布') as HTMLIFrameElement;
    expect(frame).not.toBe(oldFrame);
    const send=vi.spyOn(frame.contentWindow!,'postMessage');
    const ship=(data:object,source=frame.contentWindow)=>fireEvent(window,new MessageEvent('message',{source,origin:'null',data}));
    ship({type:'ceo-display-ready'});
    ship({type:'ceo-display-motion-state',paused:false});
    ship({type:'ceo-display-toggle-motion'},oldWindow);
    expect(send).toHaveBeenCalledWith({type:'ceo-display-motion',paused:true},'*');
    expect(screen.getByRole('button',{name:'继续动画'}).getAttribute('aria-pressed')).toBe('true');
    ship({type:'ceo-display-toggle-motion'});
    expect(screen.getByRole('button',{name:'暂停动画'}).getAttribute('aria-pressed')).toBe('false');
    expect(send).toHaveBeenCalledWith({type:'ceo-display-motion',paused:false},'*');
  } finally {
    view.unmount();client.clear();
    vi.mocked(readProjects).mockResolvedValue([]);
    vi.mocked(readFile).mockReset();
  }
});

it('puts a member’s responsibilities and current work before optional technical records',async()=>{
  const checked='2026-12-22T11:00:00Z';
  const file={
    project:{project_id:'p1',title:'示例项目',status:'ACTIVE'}, checked,
    nodes:[{node_id:'n1',title:'林工',runtime_profile:'workflow_worker'}],
    tasks:[{task_id:'t1',project_id:'p1',node_id:'n1',title:'更新项目说明',status:'BLOCKED',
      wait_reason:'private-wait-reason',archived:false,verifiedAcceptance:false,runs:[]}],
    events:[{event_id:'e1',project_id:'p1',event_type:'UNRECOGNIZED_EVENT',created_at:checked,
      payload:{secret:'private-event-data'}}],
    decisions:[],earlierNodes:[],artifacts:[],
  } as unknown as FileData;
  vi.mocked(readProjects).mockResolvedValue([file.project]);
  vi.mocked(readFile).mockResolvedValue(file);
  const client=new QueryClient();
  const view=render(<MemoryRouter initialEntries={['/workspace/display?project=p1']}>
    <QueryClientProvider client={client}><WarroomShell><DisplayPage/></WarroomShell></QueryClientProvider>
  </MemoryRouter>);
  try {
    const dialog=view.container.querySelector('dialog')!;
    Object.defineProperties(dialog,{
      showModal:{value:()=>dialog.setAttribute('open','')},
      close:{value:()=>dialog.removeAttribute('open')},
    });
    const frame=screen.getByTitle('项目作战室画布') as HTMLIFrameElement;
    const select=(kind:string,id:string)=>fireEvent(window,new MessageEvent('message',{
      source:frame.contentWindow,origin:'null',data:{type:'ceo-display-select',kind,id},
    }));
    await waitFor(()=>expect(screen.getByRole('status').textContent).toContain('项目记录已更新'));
    select('agent','n1');
    const record=within(await screen.findByRole('dialog',{name:'项目记录'}));
    expect(record.getAllByRole('heading').map(el=>el.textContent)).toEqual(['林工','负责什么','工单进展','卡在哪一步','接下来可以查看']);
    expect(record.getByText(/负责完成分到自己的工单/)).toBeTruthy();
    expect(record.getByText('分到 1 件，复核通过 0 件')).toBeTruthy();
    expect(record.getByText('工单遇到阻碍，可以在工单中查看原因。')).toBeTruthy();
    const technical=()=>dialog.querySelector<HTMLDetailsElement>('.display-record-technical')!;
    expect(technical().open).toBe(false);
    expect(within(technical()).getByText('workflow_worker')).toBeTruthy();
    expect(dialog.textContent).not.toContain('private-wait-reason');
    technical().open=true;
    fireEvent.click(record.getByRole('button',{name:/更新项目说明.*遇到阻碍/}));
    expect(record.getByRole('heading',{name:'更新项目说明'})).toBeTruthy();
    expect(record.getByText('林工')).toBeTruthy();
    expect(record.getByText('暂无已核实的复核结果')).toBeTruthy();
    expect(record.getByRole('link',{name:'打开完整工单'}).getAttribute('href')).toBe('/briefing?project=p1&task=t1');
    expect(record.getByRole('link',{name:'待我决定'}).getAttribute('href')).toBe('/decisions?project=p1');
    expect(technical().open).toBe(false);
    expect(within(technical()).getByText('t1')).toBeTruthy();
    select('event','e1');
    expect(record.getByRole('heading',{name:'项目动态更新'})).toBeTruthy();
    expect(technical().open).toBe(false);
    expect(within(technical()).getByText('UNRECOGNIZED_EVENT')).toBeTruthy();
    expect(dialog.textContent).not.toContain('private-event-data');
  } finally {
    view.unmount();
    client.clear();
    vi.mocked(readProjects).mockResolvedValue([]);
    vi.mocked(readFile).mockReset();
  }
});

it('shows one verified result, its owner and a project-scoped next step without claiming uncertain work',async()=>{
  const run={provider:'host',status:'COMPLETED'};
  const task={project_id:'p1',status:'DONE',archived:false,runs:[run],currentRun:run};
  const delivered=(id:string,...ids:string[])=>({
    ...task,task_id:id,node_id:'n1',title:'交付 '+id,verifiedAcceptance:true,
    currentRun:{...run,task_id:id,attempt_id:'run-'+id,artifact_ids:ids},
  });
  const file={
    project:{project_id:'p1',title:'校对项目',status:'ACTIVE'},checked:'2026-12-22T11:00:00Z',
    nodes:[{node_id:'n1',title:'排版校对',runtime_profile:'workflow_worker'},
      {node_id:'n2',title:'待定成员',runtime_profile:'workflow_worker',proposedActor:true},
      {node_id:'internal-node',title:'internal-node',runtime_profile:'workflow_worker'}],
    tasks:[
      {...task,task_id:'finished',node_id:'n1',title:'核对目录',verifiedAcceptance:true},
      delivered('single','report'),
      delivered('many','left','right'),
      delivered('mismatch','old'),
      delivered('other','foreign'),
      {...task,task_id:'uncertain',node_id:'n2',title:'核对注释',verifiedAcceptance:false},
      {...task,task_id:'waiting',node_id:'unlisted',title:'核对页数',status:'UNVERIFIED',verifiedAcceptance:false},
      {...task,task_id:'unconfirmed',node_id:'internal-node',title:'核对标题',status:'UNVERIFIED',
        currentRun:{...run,review:{status:'APPROVED'}},verifiedAcceptance:false},
    ],events:[],decisions:[],earlierNodes:[],artifacts:[
      {artifact_id:'first',project_id:'p1',attempt_id:'run-first'},
      {artifact_id:'report',project_id:'p1',attempt_id:'run-single'},
      {artifact_id:'left',project_id:'p1',attempt_id:'run-many'},
      {artifact_id:'right',project_id:'p1',attempt_id:'run-many'},
      {artifact_id:'old',project_id:'p1',attempt_id:'run-previous'},
      {artifact_id:'foreign',project_id:'p2',attempt_id:'run-other'},
    ],
  } as unknown as FileData;
  vi.mocked(readProjects).mockResolvedValue([file.project]);
  vi.mocked(readFile).mockResolvedValue(file);
  const client=new QueryClient();
  const view=render(<MemoryRouter initialEntries={['/workspace/display?project=p1']}>
    <QueryClientProvider client={client}><WarroomShell><DisplayPage/></WarroomShell></QueryClientProvider>
  </MemoryRouter>);
  try {
    const dialog=view.container.querySelector('dialog')!;
    Object.defineProperties(dialog,{
      showModal:{value:()=>dialog.setAttribute('open','')},
      close:{value:()=>dialog.removeAttribute('open')},
    });
    const frame=screen.getByTitle('项目作战室画布') as HTMLIFrameElement;
    const select=(id:string)=>fireEvent(window,new MessageEvent('message',{
      source:frame.contentWindow,origin:'null',data:{type:'ceo-display-select',kind:'task',id},
    }));
    await waitFor(()=>expect(screen.getByRole('status').textContent).toContain('项目记录已更新'));
    select('finished');
    const record=within(await screen.findByRole('dialog',{name:'项目记录'}));
    expect(record.getAllByText('复核通过')).toHaveLength(1);
    expect(record.getByText('用户验收需单独确认。')).toBeTruthy();
    expect(dialog.textContent).not.toMatch(/已验收|已签收/);
    expect(record.getByRole('heading',{name:'谁负责'})).toBeTruthy();
    expect(record.getByText('排版校对')).toBeTruthy();
    expect(record.getAllByRole('link')[0].getAttribute('href')).toBe('/delivery?project=p1');
    expect(record.getByRole('link',{name:'打开完整工单'}).getAttribute('href')).toBe('/briefing?project=p1&task=finished');
    expect(dialog.textContent).not.toMatch(/验收结果已核实|workflow_worker/);
    select('single');
    const first=record.getAllByRole('link')[0];
    expect(first.getAttribute('href')).toBe('/delivery?project=p1&focus=asset&id=report&round=');
    expect(first.textContent).toBe('查看这份交付');
    for(const id of ['many','mismatch','other']){
      select(id);
      expect(record.getByRole('link',{name:'查看项目全部交付'}).getAttribute('href')).toBe('/delivery?project=p1');
      expect(record.queryByText('查看这份交付')).toBeNull();
    }
    for(const [id,status] of [['uncertain','复核待确认'],['waiting','等待复核'],['unconfirmed','复核结果待确认']]){
      select(id);
      expect(record.getByText(status)).toBeTruthy();
      expect(record.getByText('负责成员待确认')).toBeTruthy();
      expect(record.getAllByRole('link')[0].getAttribute('href')).toBe('/briefing?project=p1&task='+id);
      expect(dialog.textContent).not.toMatch(/已验收|复核通过|排版校对|待定成员|unlisted|internal-node/);
      expect(dialog.querySelector('details')?.open).toBe(false);
    }
  } finally {
    view.unmount();client.clear();
    vi.mocked(readProjects).mockResolvedValue([]);
    vi.mocked(readFile).mockReset();
  }
});

it('names the engineering receipt and links to the project brief once without hiding an active order',async()=>{
  const recorded=(ref:string)=>({status:'RECORDED',ref});
  const done={task_id:'done',attempt_id:'a1',receiver:'r',review_id:'review',phase:'DONE',deliveries:['doc']};
  const active={task_id:'next',receiver:'r',phase:'DISPATCHED',deliveries:[]};
  const run={task_id:'done',attempt_id:'a1',artifact_ids:['doc'],status:'SUBMITTED',provider:'host',
    review_id:'review',review:{attempt_id:'a1',review_id:'review',reviewer_type:'HOST_INDEPENDENT',conclusion:'PASSED'}};
  const file={
    project:{project_id:'p1',title:'校对项目',engineering:true,status:'ACTIVE'},checked:'2026-12-22T11:00:00Z',
    draft:{project_id:'p1',version:2,revoked:false,stage:'ACTIVE',board:{
      project_status:'ACTIVE',roles:{r:'执行者 1'},messages:[],requests:[],orders:[done,active],
      receipt_trail:{schema:1,project_id:'p1',iteration_id:null,approval:recorded('scope'),
        orders:[{task_id:'done',attempt_id:'a1',steps:{dispatch:recorded('done'),claim:recorded('a1'),
          submission:recorded('doc'),independent_review:{...recorded('review'),reason:'INDEPENDENT_PASS'}}}]},
    }},
    nodes:[],earlierNodes:[],events:[],decisions:[],
    artifacts:[{artifact_id:'doc',attempt_id:'a1',project_id:'p1'}],
    tasks:[
      {task_id:'done',project_id:'p1',title:'校样',status:'DONE',currentRun:run,runs:[run],order:done,verifiedAcceptance:true},
      {task_id:'next',project_id:'p1',title:'确认排版',status:'READY',runs:[],order:active,verifiedAcceptance:false},
    ],
  } as unknown as FileData;
  vi.mocked(readProjects).mockResolvedValue([file.project]);
  vi.mocked(readFile).mockResolvedValue(file);
  const client=new QueryClient();
  const view=render(<MemoryRouter initialEntries={['/workspace/display?project=p1']}>
    <QueryClientProvider client={client}><WarroomShell><DisplayPage/></WarroomShell></QueryClientProvider>
  </MemoryRouter>);
  try {
    const dialog=view.container.querySelector('dialog')!;
    Object.defineProperties(dialog,{
      showModal:{value:()=>dialog.setAttribute('open','')},
      close:{value:()=>dialog.removeAttribute('open')},
    });
    const frame=screen.getByTitle('项目作战室画布') as HTMLIFrameElement;
    const select=(id:string)=>fireEvent(window,new MessageEvent('message',{
      source:frame.contentWindow,origin:'null',data:{type:'ceo-display-select',kind:'task',id},
    }));
    await waitFor(()=>expect(screen.getByRole('status').textContent).toContain('项目记录已更新'));
    select('done');
    const record=within(await screen.findByRole('dialog',{name:'项目记录'}));
    const links=record.getAllByRole('link');
    expect(links.filter(a=>a.getAttribute('href')==='/briefing?project=p1')).toHaveLength(1);
    expect(record.getByRole('link',{name:'查看项目简报'}).getAttribute('href')).toBe('/briefing?project=p1');
    expect(record.queryByText('打开完整工单')).toBeNull();
    expect(record.queryByText('查看这份交付')).toBeNull();
    const evidence=record.getByRole('link',{name:'查看这份复核记录'});
    expect(evidence.getAttribute('href')).toBe('/delivery?project=p1&focus=asset&id=doc&round=%5Bnull%2C2%5D');
    select('next');
    expect(record.getByRole('link',{name:'打开完整工单'}).getAttribute('href'))
      .toBe('/decisions?project=p1&focus=order&id=next&round=%5Bnull%2C2%5D');
    expect(record.queryByText('查看这份复核记录')).toBeNull();
  } finally {
    view.unmount();
    client.clear();
    vi.mocked(readProjects).mockResolvedValue([]);
    vi.mocked(readFile).mockReset();
  }
});
