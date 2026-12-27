// @vitest-environment jsdom
import { afterEach, expect, it, vi } from 'vitest';
import { cleanup, render, screen, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import App from './App';
import { ProjectBrief } from './ProjectBrief';
import { OrderBoard } from './OrderBoard';
import type { Draft } from './Engineering';
import type { EventRecord } from './api';

afterEach(() => { cleanup(); vi.unstubAllGlobals(); });
const order = {task_id:'t1', title:'错题收录', version:1, receiver:'worker', phase:'SUBMITTED', attempt_id:'a1', waiting_for:[], deliveries:['f1'], questions:0};
const make = (overrides: Partial<Draft> = {}): Draft => ({project_id:'p', version:1, scope:'test', stage:'ACTIVE', revoked:false,
  board:{project_status:'ACTIVE',roles:{worker:'Worker'},requests:[],orders:[order],messages:[]}, ...overrides});
const event = (project_id:string, attempt_id:string, cursor:number):EventRecord => ({project_id, event_id:'e'+cursor, event_type:'HOST_RESULT_SUBMITTED', created_at:'2028-03-15T11:00:00Z', cursor, payload:{attempt_id}});
const page = (data:Draft, events:EventRecord[] = [], fresh = true, permitted = true) => render(<ProjectBrief data={data} events={events} fresh={fresh} permitted={permitted} asOf={Date.parse('2028-03-15T12:00:00Z')} />);
it('shows the first-screen questions at kickoff, no false product or acceptance button', () => {
  page(make({stage:'SCOPING', board:undefined}));
  expect(screen.getByRole('heading',{name:'项目简报'})).toBeTruthy();
  for (const title of ['交付了什么','哪些需要我决定','接下来做什么']) expect(screen.getByRole('heading',{name:title})).toBeTruthy();
  expect(screen.queryByRole('link',{name:/下载|复核记录/})).toBeNull();
});
it('keeps legacy links without inferring independent review or user acceptance from DONE', () => {
  const {unmount}=page(make(),[event('another','a1',97),event('p','previous',88),event('p','a1',4)]);
  expect(screen.getByRole('link',{name:/下载.*f1/}).getAttribute('href')).toBe('/api/v1/artifacts/f1/download');
  expect(screen.queryByRole('link',{name:/复核记录/})).toBeNull();
  expect(screen.queryByText('e97')).toBeNull(); expect(screen.queryByText('e88')).toBeNull(); expect(screen.getByText('e4')).toBeTruthy();
  unmount(); page(make({board:{...make().board!,orders:[{...order,phase:'DONE',review_id:'r1'}]}}));
  expect(screen.getByRole('link',{name:/复核记录/}).getAttribute('href')).toBe('/api/v1/reviews/r1');
  expect(screen.getByText(/工单已完成，复核结果待核实/)).toBeTruthy();
  expect(screen.getByRole('region').textContent).not.toMatch(/已签收|已验收|独立复核通过/);
});
it('reports completed orders without claiming owner acceptance on the board',()=>{
  const board={...make().board!,orders:[{...order,phase:'DONE'}]};
  const client=new QueryClient();
  const view=render(<QueryClientProvider client={client}>
    <OrderBoard data={board} url="/project" unlocked={false} available headers={{}} refresh={async()=>{}} onEnded={()=>{}}/>
  </QueryClientProvider>);
  expect(screen.getByRole('heading',{name:'正式工单 · 已完成 1 / 1'})).toBeTruthy();
  expect(screen.getByText('工单已完成')).toBeTruthy();
  expect(view.container.textContent).not.toMatch(/已签收|验收通过|独立复核通过/);
  client.clear();
});

it.each(['bound','previous round','other project','other attempt','other review','not checked','returned','stale','missing originals','missing attempt','unknown reason','stale approval','unverified approval','revoked','other claim','other file','other dispatch'])(
  'only reports independent review with a matching current receipt (%s)',mode=>{
    const ok={status:'RECORDED',reason:'BOUND_ORDER',ref:'t1'};
    const unknown={status:'UNVERIFIED',reason:'NO_USER_ACCEPTANCE_SOURCE',ref:null};
    const receipt={status:mode==='not checked'?'UNVERIFIED':'RECORDED',
      reason:mode==='unknown reason'?'REVIEW_MISMATCH':'INDEPENDENT_PASS',ref:mode==='other review'?'r0':'r1'};
    const board={...make().board!,project_status:'COMPLETED',
      orders:[{...order,attempt_id:mode==='missing attempt'?undefined:'a1',phase:mode==='returned'?'RETURNED':'DONE',review_id:'r1'}],
      receipt_trail:{schema:1,project_id:mode==='other project'?'p0':'p',iteration_id:mode==='previous round'?'old':null,
        intent:ok,approval:mode==='stale approval'?{status:'CONFLICT',reason:'SCOPE_OR_ROUND_MISMATCH'}:
          mode==='unverified approval'?unknown:ok,owner_acceptance:unknown,
        orders:[{task_id:'t1',attempt_id:mode==='missing attempt'?null:mode==='other attempt'?'a0':'a1',first_gap:null,
          steps:{dispatch:mode==='other dispatch'?{...ok,ref:'old-task'}:ok,
            claim:{...ok,ref:mode==='other claim'?'old-attempt':'a1'},start:ok,
            submission:mode==='missing originals'?unknown:{...ok,ref:mode==='other file'?'old-file':'f1'},
            independent_review:receipt}}]}};
    const {container}=page(make({board,revoked:mode==='revoked'}),[],mode!=='stale');
    const decision=container.querySelector('ul li')!.textContent!;
    expect(container.textContent).not.toMatch(/已签收|签收证据|已验收|用户已接收/);
    if(mode==='bound'){
      expect(decision).toContain('独立复核通过');
      expect(screen.getByRole('link',{name:/复核记录/}).getAttribute('href')).toBe('/api/v1/reviews/r1');
      expect(screen.getByRole('link',{name:/下载产物/}).getAttribute('href')).toBe('/api/v1/artifacts/f1/download');
      expect(container.textContent).toContain('用户验收需单独确认');
    }else{
      expect(decision).not.toMatch(/独审通过|复核通过/);
      expect(decision).toContain(mode==='returned'?'独审退回':'复核结果待核实');
    }
  });

it('distinguishes answer receipt from resumed work; suppresses contents when stale', () => {
  const board={...make().board!,messages:[{id:'q',target:'OWNER',sender:'lead',status:'ANSWERED',task_id:'t1',text:'受限正文',answer_at:'2028-03-15T10:00:00Z'}]};
  let p=page(make({board})); expect(screen.getByText(/尚无答复后的执行回执/)).toBeTruthy(); p.unmount();
  p=page(make({board}),[event('p','a1',1)]); expect(screen.getByText(/答复后已有执行回执/)).toBeTruthy(); p.unmount();
  page(make({board:{...board,messages:[{...board.messages[0],status:'DELIVERED'}]}}),[],false);
  expect(screen.getByText(/非实时/)).toBeTruthy(); expect(screen.queryByText('受限正文')).toBeNull();
  expect(screen.queryByRole('link',{name:/答复|下载|复核记录/})).toBeNull();
});
it('does not treat a partial block as project-wide or claim other tasks can finish', () => {
  page(make({board:{...make().board!,orders:[{...order,phase:'RUNNING'}, {...order,task_id:'t2',title:'复习',phase:'DISPATCHED',deliveries:[],attempt_id:undefined}],messages:[{id:'q',sender:'lead',target:'OWNER',status:'DELIVERED',task_id:'t1',text:'请确认范围'}]}}));
  expect(screen.getByText('请确认范围')).toBeTruthy(); expect(screen.getByText(/未见同一阻塞.*复习/)).toBeTruthy();
  expect(within(screen.getByRole('region',{name:'项目简报'})).getByRole('link',{name:/去项目问答/})).toBeTruthy();
});

it('does not attribute another attempt to this one or turn a detached native channel into a live action', () => {
  const board={...make().board!,messages:[{id:'q',target:'OWNER',sender:'lead',status:'ANSWERED',task_id:'t1',answer_at:'2028-03-15T10:00:00Z'}]};
  const e={...event('p','old-attempt',3),payload:{task_id:'t1',attempt_id:'old-attempt'}};
  const r=page(make({board,native:{status:'DISCONNECTED'}}),[e]);
  expect(screen.queryByText('e3')).toBeNull();
  expect(screen.getByText(/尚无答复后的执行回执/)).toBeTruthy();
  expect(screen.getByText(/原生执行通道未连接/)).toBeTruthy(); r.unmount();
  page(make({board:{...board,messages:[{...board.messages[0],status:'DELIVERED'}]},native:{status:'DISCONNECTED'}}));
  expect(screen.queryByRole('link',{name:/去项目问答/})).toBeNull();
});

it('reports return visits separately for project and iteration; no events from last night presented as new',()=>{
  const seen=new Map<string,string>();
  vi.stubGlobal('localStorage',{getItem:(k:string)=>seen.get(k)??null,setItem:(k:string,v:string)=>seen.set(k,v)});
  const iteration={id:'night',workspace:'',sources:{},branches:[],designs:{},history:[]};
  let r=page(make({iteration}),[event('p','a1',4)]);
  expect(screen.getByText(/没有本轮上次查看位置/)).toBeTruthy(); r.unmount();
  r=page(make({iteration}),[event('p','a1',4),event('p','a1',6)]);
  expect(screen.getByText(/有 1 条新增记录/)).toBeTruthy(); r.unmount();
  r=page(make({iteration:{...iteration,id:'morning'}}),[]);
  expect(screen.getByText(/没有本轮上次查看位置/)).toBeTruthy(); r.unmount();
  page(make({project_id:'other',iteration}),[event('p','a1',6)]);
  expect(screen.getByText(/没有本轮上次查看位置/)).toBeTruthy();
  expect(screen.queryByText('e6')).toBeNull();
});

it.each([
  ['ACTIVE', 'CONNECTED', true, true, true],
  ['ACTIVE', 'CONNECTED', true, false, false],
  ['ACTIVE', 'DISCONNECTED', true, true, false],
  ['ACTIVE', 'CONNECTED', false, true, false],
  ['COMPLETED', 'DISCONNECTED', true, true, true],
] as const)('distinguishes outgoing answered question and closure authority (%s %s fresh=%s permitted=%s)',(status,native,fresh,permitted,canClose)=>{
  const m={id:'out',sender:'OWNER',target:'lead',status:'ANSWERED',text:'私有原始问题',answer:'私有答复'};
  const board={...make().board!,project_status:status,messages:[m]};
  const p=page(make({board,native:{status:native}}),[],fresh,permitted);
  expect(screen.getByRole('heading',{name:'已获答复，待我确认闭环'})).toBeTruthy();
  expect(screen.queryByText(/没有待我答复/)).toBeNull();
  expect(!!screen.queryByRole('link',{name:'去项目问答核对并确认闭环'})).toBe(canClose);
  expect(!!screen.queryByText('私有答复')).toBe(fresh && permitted);
  expect(screen.queryByText(/尚无答复后的执行回执|答复后已有执行回执/)).toBeNull();
  p.unmount();
  page(make({board:{...board,messages:[{...m,status:'CLOSED'}]},native:{status:native}}),[],fresh,permitted);
  expect(screen.queryByRole('heading',{name:'已获答复，待我确认闭环'})).toBeNull();
});

it('never converts claim alone into real resumption after an incoming answer',()=>{
  const board={...make().board!,orders:[{...order,phase:'CLAIMED'}],
    messages:[{id:'q',target:'OWNER',sender:'lead',status:'ANSWERED',task_id:'t1',answer_at:'2028-03-15T10:00:00Z'}]};
  const claim={...event('p','a1',1),event_type:'HOST_ATTEMPT_CLAIMED'};
  let r=page(make({board}),[claim]); expect(screen.queryByText(/答复后已有执行回执/)).toBeNull();
  expect(screen.getByText(/仅有领取回执/)).toBeTruthy(); r.unmount();
  const start={...event('p','a1',2),event_type:'WORKBENCH_UPDATED',payload:{operation:'start',attempt_id:'a1'}};
  r=page(make({board}),[claim,{...start,payload:{...start.payload,attempt_id:'prior'}}]);
  expect(screen.getByText(/仅有领取回执/)).toBeTruthy(); r.unmount();
  page(make({board}),[claim,start]); expect(screen.getByText(/答复后已有执行回执/)).toBeTruthy();
});

it('does not list other lanes as free during a project-wide owner closure',()=>{
  const board={...make().board!,orders:[{...order,phase:'RUNNING'}],messages:[
    {id:'p',target:'lead',sender:'OWNER',status:'ANSWERED'},
    {id:'q',target:'OWNER',sender:'lead',task_id:'other',status:'RECORDED'}]};
  page(make({board}));
  expect(screen.getByText(/本轮暂停派发其他工单/)).toBeTruthy();
  expect(screen.queryByText(/未见同一阻塞的工单/)).toBeNull();
});

it('shows the project brief before the staffing chooser on one real route without issuing work', async () => {
  const project = {project_id:'p1',title:'Workbench',goal:'Plan',status:'DRAFT',metadata:{engineering:{}}};
  const writes:string[]=[];
  vi.stubGlobal('EventSource',class {addEventListener() {} close() {}});
  vi.stubGlobal('fetch',async (path:string,init?:RequestInit) => {
    if ((init?.method ?? 'GET') !== 'GET') writes.push(path);
    if (path==='/api/v1/projects') return Response.json([project]);
    if (path==='/api/v1/workbench/projects/p1') return Response.json({
      project_id:'p1',version:2,stage:'SCOPING',scope:'visible',revoked:false,
      snapshot_read_at:'2028-03-15T04:00:00Z', can_suggest_staffing:true,
    });
    return Response.json([]);
  });
  const query = new QueryClient({defaultOptions:{queries:{retry:false}}});
  render(<QueryClientProvider client={query}><MemoryRouter initialEntries={['/briefing?project=p1']}><App/></MemoryRouter></QueryClientProvider>);
  const brief=await screen.findByRole('region',{name:'项目简报'});
  const staff=await screen.findByRole('region',{name:'团队选型'});
  expect(brief.compareDocumentPosition(staff) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  expect(within(staff).getByRole('combobox',{name:/团队偏好/})).toBeTruthy();
  expect(writes).toEqual([]);
});

it('keeps a historical review but withholds current links when the accepted evidence no longer matches',()=>{
  const r={status:'CONFLICT',reason:'REVIEWED_EVIDENCE_CHANGED',ref:null};
  const ok={status:'RECORDED',reason:'BOUND_ORDER',ref:'t1'};
  const board={...make().board!,orders:[{...order,phase:'DONE',review_id:'r1'}],
    receipt_trail:{schema:1,project_id:'p',iteration_id:null,intent:ok,approval:ok,owner_acceptance:r,
      orders:[{task_id:'t1',attempt_id:'a1',historical_review_ref:'r1',first_gap:'submission',
      steps:{dispatch:ok,claim:ok,start:ok,submission:r,independent_review:r}}]}};
  page(make({board}));
  expect(screen.queryByRole('link',{name:/下载产物/})).toBeNull();
  expect(screen.queryByRole('link',{name:/复核记录/})).toBeNull();
  expect(screen.getByText(/历史独审回执/)).toBeTruthy();
  expect(screen.getByText('第一处待核对：提交实物')).toBeTruthy();
});
