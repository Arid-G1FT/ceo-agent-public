import { expect, it } from 'vitest';
import { emptyDisplay, projectDisplay } from './snapshot';
import type { FileData } from '../office/records';

it('projects verified nodes only; deduplicates and withholds private event payloads', () => {
  const time = '2026-12-22T11:00:00Z';
  const event = { event_id: 'e1', project_id: 'p1', event_type: 'HOST_ATTEMPT_CLAIMED',
    created_at: time, payload: { secret: 'must-not-cross-frame', provider_session_id: 'hidden' } };
  const file = { project: { project_id: 'p1', title: 'Actual', status: 'ACTIVE' },
    nodes: [{ node_id: 'n1', title: 'worker', runtime_profile: 'workflow_worker' },
      { node_id: 'plan-only', title: 'proposal', proposedActor: 'private' }],
    tasks: [], decisions: [], earlierNodes: [], events: [event, event], artifacts: [], checked: time,
  } as unknown as FileData;
  const snapshot = projectDisplay(file);
  expect(snapshot.state).toBe('fresh');
  expect(snapshot.agents.map(a => a.id)).toEqual(['n1']);
  expect(snapshot.agents[0]).toMatchObject({ role:'工单执行者', status:'暂未分到工单', tasks:[] });
  expect(snapshot.events).toHaveLength(1);
  expect(snapshot.events[0]).toMatchObject({type:'工单已接手',title:'工单已接手'});
  expect(snapshot.counts).toEqual({ total: 0, nodes: 1, active: 0, waiting: 0, accepted: 0 });
  expect(snapshot.usage).toBeNull();
  expect(JSON.stringify(snapshot)).not.toMatch(/must-not-cross-frame|hidden|plan-only|private|workflow_worker|HOST_ATTEMPT_CLAIMED/);
});

it('never returns cached counters, agents or events for stale or denied state', () => {
  for (const state of ['stale', 'denied', 'cancelled', 'empty'] as const) {
    expect(emptyDisplay(state)).toMatchObject({ state, agents: [], tasks: [], events: [], counts: null, usage: null });
  }
});


function claimedFile(lease: unknown, checked: unknown = '2026-12-22T11:00:00Z', claimAt: unknown = '2026-12-22T10:59:00Z', match = true) {
  const identity = {agent_id:'host-claimant', harness:'codex', provider_session_id:'private-session'};
  const run = {attempt_id:'a1', task_id:'t1', execution_round_seq:1, provider:'host', status:'RUNNING',
    host_identity:identity, lease_expires_at:lease};
  return {
    project:{project_id:'p1',title:'Host (no engineering board)',status:'ACTIVE'},
    nodes:[{node_id:'n1',title:'Worker',runtime_profile:'workflow_worker'}],
    tasks:[{task_id:'t1',project_id:'p1',node_id:'n1',title:'Actual order',status:'IN_PROGRESS',currentRun:run,runs:[run],archived:false,verifiedAcceptance:false}],
    events:[{event_id:'claim',project_id:'p1',cursor:1,event_type:'HOST_ATTEMPT_CLAIMED',created_at:claimAt,payload:{
      attempt_id:'a1', identity:match?identity:{...identity,agent_id:'other'}}}],
    decisions:[],artifacts:[],earlierNodes:[],checked,
  } as unknown as FileData;
}

it('counts only verified host claims with an unexpired timezone-qualified lease in the same snapshot', () => {
  for (const lease of ['2026-12-22T11:00:00.001Z', '2026-12-22T19:01:00+08:00']) {
    const result = projectDisplay(claimedFile(lease));
    expect(result.counts?.active).toBe(1);
    expect(result.tasks[0].active).toBe(true);
    expect(result.agents[0].active).toBe(true);
    expect(JSON.stringify(result)).not.toMatch(/private-session|host-claimant/);
  }
});

it.each([undefined,null,'',0,'invalid','2026-12-22T11:00:01','2026-02-31T11:00:01Z',
  '2026-12-22T10:59:59Z','2026-12-22T11:00:00Z','2026-12-22T19:00:00+08:00'])
  ('does not animate an unknown, malformed, expired or boundary lease (%s)', lease => {
    const result = projectDisplay(claimedFile(lease));
    expect(result.counts?.active).toBe(0);
    expect(result.tasks[0]).toMatchObject({active:false,status:'有接单记录，进度待确认'});
    expect(result.agents[0].active).toBe(false);
    expect(result.events.map(e=>e.id)).toEqual(['claim']);
    expect(result.events[0].motion).toBeUndefined();
  });

it('fails safe for an unverified observation time, impossible future claim, or claimant mismatch', () => {
  const lease='2026-12-22T12:00:00Z';
  for (const file of [claimedFile(lease,null), claimedFile(lease,'invalid'),
    claimedFile(lease,'2026-12-22T11:00:00Z','2026-12-22T11:01:00Z'),
    claimedFile(lease,'2026-12-22T11:00:00Z',null),
    claimedFile(lease,'2026-12-22T11:00:00Z','2026-12-22T10:59:00Z',false)]) {
    expect(projectDisplay(file).counts?.active).toBe(0);
  }
});


function boardFile(phase: string, lease: unknown='2026-12-22T12:00:00Z') {
  const file=claimedFile(lease);
  const task=file.tasks[0];
  const order={task_id:task.task_id,title:task.title,version:1,receiver:'role-a',phase,
    attempt_id:task.currentRun!.attempt_id,waiting_for:[],deliveries:[],questions:0};
  file.project.engineering=true;
  file.draft={project_id:'p1',stage:'ACTIVE',board:{project_status:'ACTIVE',orders:[order],
    roles:{'role-a':'Worker'},requests:[],messages:[]}} as unknown as FileData['draft'];
  task.order=order;
  if(phase==='DONE'){
    task.status='DONE';task.verifiedAcceptance=true;
    const run=task.currentRun!;
    run.status='SUBMITTED';run.artifact_ids=['file1'];run.review_id='r1';
    run.review={attempt_id:run.attempt_id,review_id:'r1',status:'AI_REVIEWED',reviewer_type:'HOST_INDEPENDENT',conclusion:'PASSED'};
    task.order.review_id='r1';task.order.deliveries=['file1'];
    const step=(ref:string)=>({status:'RECORDED',ref,reason:'fixture'});
    file.draft!.revoked=false;
    file.draft!.board!.receipt_trail={schema:1,project_id:'p1',iteration_id:null,
      intent:step('p1'),approval:step('scope'),owner_acceptance:{status:'UNVERIFIED',reason:'NO_USER_ACCEPTANCE_SOURCE'},
      orders:[{task_id:'t1',attempt_id:'a1',first_gap:null,steps:{
        dispatch:step('t1'),claim:step('a1'),submission:step('file1'),
        independent_review:{...step('r1'),reason:'INDEPENDENT_PASS'}}}]};
  }
  return file;
}

it.each([
  ['CLAIMED','已接单，等待开工',true,false],
  ['RUNNING','正在执行',true,false],
  ['SUBMITTED','已提交，等待复核',false,false],
  ['DONE','复核通过',false,true],
] as const)('shows trusted board %s distinctly, without inferring model work', (phase,label,active,accepted)=>{
  const result=projectDisplay(boardFile(phase));
  expect(result.tasks[0]).toMatchObject({status:label,active,accepted});
  expect(result.counts?.active).toBe(active?1:0);
  expect(result.counts?.accepted).toBe(accepted?1:0);
  if(active)expect(result.agents[0].status).toBe(label);
  if(accepted){
    expect(result.agents[0].status).toBe('工单均已通过复核');
    expect(result.tasks[0].review).toBe('复核通过');
    expect(JSON.stringify(result)).not.toMatch(/已验收|已签收/);
  }
});

it.each(['evidence changed','original unavailable','scope mismatch','revoked','other project','other round',
  'other review','other attempt','other artifact','duplicate','no trail','no board','stale order','different file'])(
  'excludes historical review from current engineering status and counts (%s)', mode=>{
    const file=boardFile('DONE'), draft=file.draft!, board=draft.board!, trail=board.receipt_trail!;
    const row=trail.orders[0];
    if(mode==='evidence changed'){
      const conflict={status:'CONFLICT',reason:'REVIEWED_EVIDENCE_CHANGED'};
      row.steps.submission=row.steps.independent_review=conflict;
    }
    if(mode==='original unavailable') row.steps.submission.status='UNVERIFIED';
    if(mode==='scope mismatch') trail.approval={status:'CONFLICT',reason:'SCOPE_OR_ROUND_MISMATCH'};
    if(mode==='revoked') draft.revoked=true;
    if(mode==='other project') trail.project_id='previous';
    if(mode==='other round') trail.iteration_id='previous';
    if(mode==='other review') row.steps.independent_review.ref='previous';
    if(mode==='other attempt') row.attempt_id='previous';
    if(mode==='other artifact') row.steps.submission.ref='previous';
    if(mode==='duplicate') trail.orders.push({...row});
    if(mode==='no trail') delete board.receipt_trail;
    if(mode==='no board') delete draft.board;
    if(mode==='stale order') board.orders=[{...board.orders[0],review_id:'previous'}];
    if(mode==='different file') file.tasks[0].currentRun!.artifact_ids=['previous'];
    const view=projectDisplay(file);
    expect(view.tasks[0]).toMatchObject({accepted:false,status:'复核结果待确认',review:'有复核记录，结果待确认'});
    expect(view.tasks[0].checkpoint).toContain('重新核实');
    expect(view.counts).toMatchObject({accepted:0,waiting:1});
    expect(view.agents[0].status).not.toContain('通过');
    expect(view.events.some(e=>e.motion==='deliver')).toBe(false);
  });

it('keeps a verified completion when the original receiver left the current iteration', () => {
  const file=boardFile('DONE'), draft=file.draft!, board=draft.board!;
  board.roles={replacement:'现任负责人'};
  expect(projectDisplay(file).counts?.accepted).toBe(0);
  draft.iteration={id:'next',workspace:'rounds/next',sources:{},branches:[],designs:{},history:[]};
  board.receipt_trail!.iteration_id='next';
  expect(projectDisplay(file).counts?.accepted).toBe(1);
  file.tasks[0].verifiedAcceptance=false;
  expect(projectDisplay(file).counts?.accepted).toBe(0);
  const active=boardFile('RUNNING');
  active.draft!.iteration=draft.iteration;
  active.draft!.board!.roles=board.roles;
  expect(projectDisplay(active).counts?.active).toBe(0);
});

it('never infers formal start without a verified board; expired and mismatched claims stay nonactive',()=>{
  const file=claimedFile('2026-12-22T12:00:00Z');
  expect(projectDisplay(file).tasks[0].status).toBe('已接单，开工待确认');
  for(const phase of ['CLAIMED','RUNNING']){
    const expired=projectDisplay(boardFile(phase,'2026-12-22T10:55:00Z'));
    expect(expired.tasks[0]).toMatchObject({active:false,status:'有接单记录，进度待确认'});
  }
  const mismatch=boardFile('RUNNING');
  mismatch.tasks[0].order={...mismatch.tasks[0].order!,attempt_id:'other'};
  expect(projectDisplay(mismatch).tasks[0]).toMatchObject({active:false,status:'有接单记录，进度待确认'});
});

it('surfaces confirmed work before waiting orders and keeps unknown record types out of the canvas',()=>{
  const file=boardFile('RUNNING');
  file.nodes.push({ node_id:'review',title:'independent_reviewer',runtime_profile:'independent_reviewer' },
    { node_id:'other',title:'unrecognized_role',runtime_profile:'unrecognized_role' });
  file.tasks.unshift({ ...file.tasks[0], task_id:'t2', title:'Waiting order', status:'BLOCKED',
    order:undefined, currentRun:undefined, runs:[], wait_reason:'private-reason' });
  add(file,2,'UNRECOGNIZED_EVENT',{ private:'private-data' });
  const snapshot=projectDisplay(file);
  expect(snapshot.tasks[0]).toMatchObject({id:'t2',status:'遇到阻碍',checkpoint:'工单遇到阻碍，可以在工单中查看原因。'});
  expect(snapshot.agents[0]).toMatchObject({ status:'正在执行', workPhase:'RUNNING', tasks:[{id:'t1'},{id:'t2'}] });
  expect(snapshot.agents[1]).toMatchObject({title:'独立复核人',role:'独立复核人',status:'暂未分到工单'});
  expect(snapshot.agents[2]).toMatchObject({title:'项目成员',role:'项目成员',status:'暂未分到工单'});
  expect(snapshot.events[0]).toMatchObject({type:'项目动态更新',title:'项目动态更新'});
  expect(JSON.stringify(snapshot)).not.toMatch(/independent_reviewer|unrecognized_role|UNRECOGNIZED_EVENT|private-reason|private-data/);
});

function add(file: FileData, cursor: number, event_type: string, payload: Record<string,unknown>) {
  const event = { event_id:'event-'+cursor, project_id:'p1', created_at:file.checked, cursor, event_type, payload };
  file.events.unshift(event);
  return event;
}

it('projects a claim separately from an explicit live engineering start', () => {
  for (const phase of ['CLAIMED','RUNNING']) {
    const file = boardFile(phase);
    add(file, 2, 'WORKBENCH_UPDATED', { operation:'start', attempt_id:'a1' });
    const result = projectDisplay(file);
    expect(result.latestCursor).toBe(2);
    expect(result.events[1]).toMatchObject({ cursor:1, node:'n1', motion:'claim' });
    expect(result.events[0].motion).toBe(phase === 'RUNNING' ? 'start' : undefined);
    expect(result.events[0].fromNode).toBeUndefined();
    file.tasks[0].currentRun!.lease_expires_at = file.checked;
    expect(projectDisplay(file).events.every(e => !e.motion)).toBe(true);
  }
  const ordinary = claimedFile('2026-12-22T12:00:00Z');
  add(ordinary, 2, 'WORKBENCH_UPDATED', { operation:'start', attempt_id:'a1' });
  expect(projectDisplay(ordinary).events[0].motion).toBeUndefined();
});

it('uses only unambiguous project cursors, never sequence, other projects or duplicate events', () => {
  const file = boardFile('RUNNING');
  file.events[0].cursor = '1';
  file.events.push(file.events[0]);
  const other = add(file, 90, 'TASK_DONE', { task_id:'t1', attempt_id:'a1' });
  other.project_id = 'foreign';
  file.events.unshift({ ...file.events[1], event_id:'no-cursor', cursor:undefined, sequence:100 });
  expect(projectDisplay(file)).toMatchObject({ latestCursor:1, events:[{id:'no-cursor'},{id:'claim',cursor:1}] });
  add(file, 1, 'WORKBENCH_UPDATED', { operation:'start', attempt_id:'a1' });
  expect(projectDisplay(file).events.every(e => !e.motion)).toBe(true);
  expect(emptyDisplay('stale').latestCursor).toBeUndefined();
});

it('projects only the exact recipients and no invented sender for a multi-order plan', () => {
  const file = claimedFile('2026-12-22T12:00:00Z');
  const task = file.tasks[0];
  task.currentRun = undefined;
  task.runs = [];
  task.status = 'READY';
  file.events = [];
  file.nodes[0].parent_node_id = 'lead';
  file.nodes.push({node_id:'lead',title:'Lead',runtime_profile:'project_manager'});
  const plan = add(file, 1, 'HOST_PLAN_VALIDATED', {task_ids:['t1','t2']});
  expect(projectDisplay(file).events[0].motion).toBeUndefined();
  file.nodes.push({node_id:'n2',title:'Reviewer',runtime_profile:'independent_reviewer'});
  file.tasks.push({...task, task_id:'t2', node_id:'n2'});
  const batch = projectDisplay(file).events[0];
  expect(batch).toMatchObject({motion:'dispatch',recipients:['n1','n2']});
  expect(batch.node).toBeUndefined();
  expect(batch.fromNode).toBeUndefined();
  plan.payload.task_ids = ['t1'];
  const item = projectDisplay(file).events[0];
  expect(item).toMatchObject({node:'n1',motion:'dispatch'});
  expect(item.fromNode).toBeUndefined();
});

it('binds a single implementation approval mapping to its exact order without exposing the mapping', () => {
  const file = claimedFile('2026-12-22T12:00:00Z');
  const task = file.tasks[0];
  task.currentRun = undefined;
  task.runs = [];
  task.status = 'READY';
  task.planning = {decision:'private-approval',version:1};
  file.events = [];
  const approval = add(file, 1, 'WORKFLOW_IMPLEMENTATION_APPROVED', {
    digest:task.planning.decision, task_ids:{'private-order-key':'t1'},
  });
  const snapshot = projectDisplay(file);
  expect(snapshot.events[0]).toMatchObject({node:'n1',motion:'dispatch'});
  expect(snapshot.events[0].fromNode).toBeUndefined();
  expect(JSON.stringify(snapshot)).not.toMatch(/private-approval|private-order-key/);

  for (const task_ids of [null, {}, {build:1}, {build:'outside'}, {build:'t1',test:'outside'}, {build:'t1',test:'t1'}]) {
    approval.payload.task_ids = task_ids;
    expect(projectDisplay(file).events[0].motion).toBeUndefined();
  }
  approval.payload.task_ids = {build:'t1'};
  approval.payload.digest = 'wrong-approval';
  expect(projectDisplay(file).events[0].motion).toBeUndefined();

  file.nodes.push({node_id:'n2',title:'Reviewer',runtime_profile:'independent_reviewer'});
  file.tasks.push({...task, task_id:'t2', node_id:'n2', planning:{decision:'other-approval',version:1}});
  approval.payload.task_ids = {'private-build-order':'t1','private-gate-order':'t2'};
  approval.payload.digest = task.planning.decision;
  expect(projectDisplay(file).events[0].motion).toBeUndefined();
  file.tasks[1].planning!.decision = task.planning.decision;
  const approved = projectDisplay(file);
  expect(approved.events[0]).toMatchObject({motion:'dispatch',recipients:['n1','n2']});
  expect(approved.events[0].fromNode).toBeUndefined();
  expect(JSON.stringify(approved)).not.toMatch(/private-approval|private-build-order|private-gate-order/);
});

it('includes an assigned dependency gate in a batch without showing it as active',()=>{
  const file=boardFile('DISPATCHED');
  const task=file.tasks[0], board=file.draft!.board!;
  Object.assign(task.order!, {attempt_id:undefined});
  Object.assign(task,{status:'READY',currentRun:undefined,runs:[],planning:{decision:'private-plan',version:1}});
  file.nodes.push({node_id:'n2',title:'Reviewer',runtime_profile:'independent_reviewer'});
  board.roles['role-b']='Reviewer';
  const gate={...task.order!,task_id:'t2',receiver:'role-b',phase:'DEPENDENCY',waiting_for:['t1']};
  board.orders.push(gate);
  file.tasks.push({...task,task_id:'t2',node_id:'n2',order:gate,dependencies:['t1']});
  const step=(ref:string)=>({status:'RECORDED',reason:'fixture',ref});
  board.receipt_trail={schema:1,project_id:'p1',iteration_id:null,intent:step('p1'),approval:step('approved'),
    orders:['t1','t2'].map(task_id=>({task_id,attempt_id:null,steps:{dispatch:step(task_id)},first_gap:'claim'})),
    owner_acceptance:{status:'UNVERIFIED',reason:'fixture'}};
  add(file,2,'PLANNING_ACTIVATED',{decision:'private-plan'});
  const result=projectDisplay(file);
  expect(result.events[0]).toMatchObject({motion:'dispatch',recipients:['n1','n2']});
  expect(result.tasks[1]).toMatchObject({status:'等待前面的工单',active:false});
  expect(JSON.stringify(result)).not.toContain('private-plan');
});

function submittedFile() {
  const file = claimedFile('2026-12-22T12:00:00Z');
  const task = file.tasks[0], run = task.currentRun!;
  task.status = 'UNVERIFIED';
  run.status = 'SUBMITTED';
  run.artifact_ids = ['private-artifact'];
  run.evidence_ids = ['private-proof'];
  add(file, 2, 'HOST_RESULT_SUBMITTED', { attempt_id:'a1', identity:run.host_identity,
    artifact_ids:run.artifact_ids, evidence_ids:run.evidence_ids, trace_id:'private-trace' });
  return file;
}

function unsuccessfulReview() {
  const file = submittedFile();
  const run = file.tasks[0].currentRun!;
  run.review_id = 'private-review';
  run.review = { attempt_id:'a1', review_id:run.review_id, status:'AI_REVIEWED',
    reviewer_type:'HOST_INDEPENDENT', conclusion:'UNVERIFIED', findings:[{title:'private-notes'}] };
  add(file, 3, 'HOST_REVIEW_SUBMITTED', {attempt_id:'a1', review_id:run.review_id, independent:true, accepted:false});
  return file;
}

it('distinguishes an unsuccessful independent review from a submission still awaiting review', () => {
  const file = unsuccessfulReview();
  const snapshot = projectDisplay(file);
  expect(snapshot.tasks[0]).toMatchObject({status:'复核未通过',review:'复核未通过',accepted:false,active:false});
  expect(snapshot.tasks[0].checkpoint).toContain('重新提交');
  expect(snapshot.agents[0].status).toBe('复核未通过');
  expect(snapshot.events[0].motion).toBe('review'); // No formal return order.
  expect(JSON.stringify(snapshot)).not.toMatch(/private-|host-claimant|\ba1\b/);
  for (let i=4; i<110; i++) add(file,i,'NOTE_ADDED',{});
  expect(projectDisplay(file).tasks[0].status).toBe('复核未通过');
});

it('keeps a verified review visible when the project is paused without playing animations', () => {
  const file = unsuccessfulReview();
  file.project.status = 'PAUSED';
  const snapshot = projectDisplay(file);
  expect(snapshot.tasks[0]).toMatchObject({status:'复核未通过',active:false,accepted:false});
  expect(snapshot).toMatchObject({projectPaused:true});
  expect(snapshot.events.every(e => !e.motion)).toBe(true);
});

it('does not infer a review outcome from incomplete, ambiguous or mismatched evidence', () => {
  for (const change of [
    (f:FileData) => { f.events[0].payload.review_id='old'; },
    (f:FileData) => { f.events[0].payload.independent=false; },
    (f:FileData) => { f.events[0].payload.accepted=true; },
    (f:FileData) => { f.events[0].cursor=2; },
    (f:FileData) => { f.events[1].payload.artifact_ids=['other']; },
    (f:FileData) => { f.events[0].payload.task_id='other'; },
    (f:FileData) => { add(f,4,'HOST_REVIEW_SUBMITTED',{...f.events[0].payload,accepted:true}); },
  ]) {
    const file = unsuccessfulReview();
    change(file);
    expect(projectDisplay(file).tasks[0]).toMatchObject({status:'复核结果待确认',accepted:false});
  }
});

it('keeps both ordinary host receipts for a short job without reviving the ended claim',()=>{
  const file=submittedFile();
  file.tasks[0].currentRun!.lease_expires_at=file.checked;
  const result=projectDisplay(file);
  expect(result.events.map(e=>e.motion)).toEqual(['handoff','claim']);
  expect(result.tasks[0]).toMatchObject({active:false,accepted:false,status:'等待复核'});
  expect(result.counts?.active).toBe(0);
  expect(JSON.stringify(result)).not.toMatch(/private-|host-claimant|\ba1\b/);
  file.events[0].payload.evidence_ids=['unmatched'];
  expect(projectDisplay(file).events.every(e=>!e.motion)).toBe(true);
});

it('clears the entire display projection when the project is cancelled',()=>{
  const file=submittedFile();
  file.project.status='CANCELLED';
  expect(projectDisplay(file)).toEqual(emptyDisplay('cancelled'));
});

function quicklySubmittedBoardFile() {
  const file = submittedFile();
  const task = file.tasks[0], run = task.currentRun!;
  run.lease_expires_at = '2026-12-22T10:59:50Z';
  file.project.engineering = true;
  file.draft = boardFile('SUBMITTED').draft;
  const board = file.draft!.board!;
  task.order = board.orders[0];
  task.order.deliveries = run.artifact_ids!;
  const submission = file.events.shift()!;
  submission.event_id = 'event-3';
  submission.cursor = 3;
  submission.created_at = '2026-12-22T10:59:40Z';
  const start = add(file, 2, 'WORKBENCH_UPDATED', {operation:'start',attempt_id:run.attempt_id});
  start.created_at = '2026-12-22T10:59:20Z';
  file.events.unshift(submission);
  const step = (ref:string) => ({ status:'RECORDED', reason:'fixture', ref });
  board.receipt_trail = { schema:1, project_id:'p1', iteration_id:null, intent:step('p1'), approval:step('approved'),
    orders:[{ task_id:'t1', attempt_id:'a1', steps:{ dispatch:step('t1'), claim:step('a1'),
      start:step('a1'), submission:step('private-artifact') }, first_gap:null }], owner_acceptance:{status:'UNVERIFIED',reason:'fixture'} };
  return {file, start, submission};
}

it('keeps confirmed claim and start motions when the same board attempt has already submitted', () => {
  const {file} = quicklySubmittedBoardFile();
  const snapshot = projectDisplay(file);
  expect(snapshot.events.map(e=>e.motion)).toEqual(['handoff','start','claim']);
  expect(snapshot.tasks[0]).toMatchObject({status:'已提交，等待复核',active:false});
  expect(snapshot.tasks[0].workPhase).toBeUndefined();
  expect(snapshot.agents[0].active).toBe(false);
  expect(snapshot.counts?.active).toBe(0);
  expect(JSON.stringify(snapshot)).not.toMatch(/private-|host-claimant|\ba1\b/);
});

it('withholds historical claim and start when the completed receipt chain is incomplete or mismatched', () => {
  for (const invalidate of [
    ({file, start}:ReturnType<typeof quicklySubmittedBoardFile>) => { file.events = file.events.filter(e=>e!==start); },
    ({start}:ReturnType<typeof quicklySubmittedBoardFile>) => { start.created_at = '2026-12-22T10:59:20'; },
    ({start}:ReturnType<typeof quicklySubmittedBoardFile>) => { start.payload.attempt_id = 'other-attempt'; },
    ({start}:ReturnType<typeof quicklySubmittedBoardFile>) => { start.cursor = 4; },
    ({submission}:ReturnType<typeof quicklySubmittedBoardFile>) => { submission.payload.evidence_ids = ['other-proof']; },
    ({file}:ReturnType<typeof quicklySubmittedBoardFile>) => { file.draft!.board!.receipt_trail!.orders[0].steps.start.status = 'CONFLICT'; },
  ]) {
    const fixture = quicklySubmittedBoardFile();
    invalidate(fixture);
    const snapshot = projectDisplay(fixture.file);
    expect(snapshot.events.some(e=>e.motion==='claim'||e.motion==='start')).toBe(false);
    expect(snapshot.counts?.active).toBe(0);
  }
});

function deliveredFile() {
  const file = submittedFile();
  const task = file.tasks[0], run = task.currentRun!;
  task.status = 'DONE';
  task.verifiedAcceptance = true;
  run.review_id = 'private-review';
  run.review = { attempt_id:'a1', review_id:run.review_id, status:'AI_REVIEWED',
    reviewer_type:'HOST_INDEPENDENT', conclusion:'PASSED' };
  add(file, 3, 'HOST_REVIEW_SUBMITTED', { attempt_id:'a1', review_id:run.review_id, independent:true, accepted:true });
  add(file, 4, 'TASK_DONE', { task_id:'t1', attempt_id:'a1' });
  return file;
}

it('requires a matching submission, independent verdict and exact completion before delivery', () => {
  const file = deliveredFile();
  const result = projectDisplay(file);
  expect(result.events.map(e => e.motion)).toEqual(['deliver','review','handoff','claim']);
  expect(JSON.stringify(result)).not.toMatch(/private-|host-claimant|\ba1\b/);
  for (const change of [
    (f:FileData) => { f.tasks[0].verifiedAcceptance = false; },
    (f:FileData) => { f.events[0].payload.task_id = 'unrelated'; },
    (f:FileData) => { f.events[0].payload.attempt_id = 'old'; },
    (f:FileData) => { f.events[1].payload.independent = false; },
    (f:FileData) => { f.events[1].payload.review_id = 'wrong'; },
    (f:FileData) => { f.events[2].payload.evidence_ids = ['other']; },
    (f:FileData) => { f.tasks[0].currentRun!.provider = 'fake'; },
    (f:FileData) => { f.tasks[0].archived = true; },
    (f:FileData) => { f.nodes[0].proposedActor = 'not-bound'; },
  ]) {
    const copy = deliveredFile();
    change(copy);
    expect(projectDisplay(copy).events[0].motion).toBeUndefined();
  }
});

it('withholds delivery on a stale engineering receipt and distinguishes an explicit return', () => {
  const file = deliveredFile(), task = file.tasks[0], run = task.currentRun!;
  file.project.engineering = true;
  file.draft = boardFile('DONE').draft;
  const board = file.draft!.board!;
  task.order = board.orders[0];
  task.order.review_id = run.review_id!;
  task.order.deliveries = run.artifact_ids!;
  const step = (ref:string) => ({ status:'RECORDED', reason:'fixture', ref });
  const steps = { dispatch:step('t1'), claim:step('a1'), start:step('a1'),
    submission:step('private-artifact'), independent_review:{...step('private-review'),reason:'INDEPENDENT_PASS'} };
  board.receipt_trail = { schema:1, project_id:'p1', iteration_id:null, intent:step('p1'), approval:step('approved'),
    orders:[{ task_id:'t1', attempt_id:'a1', steps, first_gap:null }], owner_acceptance:{status:'UNVERIFIED',reason:'fixture'} };
  file.draft!.revoked = false;
  expect(projectDisplay(file).events[0].motion).toBe('deliver');
  expect(projectDisplay(file).counts?.accepted).toBe(1);
  steps.independent_review.status = 'CONFLICT';
  expect(projectDisplay(file).counts?.accepted).toBe(0);
  expect(projectDisplay(file).events[0].motion).toBeUndefined();
  file.events[1].payload.accepted = false;
  task.status = run.review!.conclusion = 'UNVERIFIED';
  task.verifiedAcceptance = false;
  task.order.phase = 'RETURNED';
  expect(projectDisplay(file).events[1].motion).toBe('return');
  expect(projectDisplay(file).events[0].motion).toBeUndefined();
});

it('binds native transfers to the exact observed seat and never exports the binding', () => {
  const file = submittedFile();
  file.nodes.push({node_id:'root',title:'Root',runtime_profile:'router'},
    {node_id:'check',title:'Review',runtime_profile:'independent_reviewer'});
  add(file, 3, 'HOST_NATIVE_DISPATCH_BOUND', {scope_ref:'private-scope',root_node_id:'root'});
  const pair = {dispatch_id:'private-dispatch',child_id:'private-child'};
  const reserve = add(file, 4, 'HOST_NATIVE_ACTIVATION_RESERVED', {...pair, status:'RESERVED', native_dispatch_project:'p1',
    scope_ref:'private-scope', task_id:'t1', phase:'reviewer', attempt_id:'a1', node_id:'check',role_profile:'independent_reviewer'});
  expect(projectDisplay(file).events[0].motion).toBeUndefined();
  const observed = add(file, 5, 'HOST_NATIVE_ACTIVATION_OBSERVED', {...pair,message_id:'private-message'});
  const snapshot = projectDisplay(file);
  expect(snapshot.events[0]).toMatchObject({motion:'handoff',fromNode:'n1',node:'check'});
  expect(JSON.stringify(snapshot)).not.toMatch(/private-|host-claimant|\ba1\b/);
  Object.assign(reserve.payload,{phase:'worker', node_id:'n1',role_profile:'workflow_worker'});
  expect(projectDisplay(file).events[0]).toMatchObject({motion:'dispatch',fromNode:'root',node:'n1'});
  observed.payload.child_id = 'wrong';
  expect(projectDisplay(file).events[0].motion).toBeUndefined();
});
