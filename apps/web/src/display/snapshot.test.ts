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
  expect(snapshot.events).toHaveLength(1);
  expect(snapshot.counts).toEqual({ total: 0, nodes: 1, active: 0, waiting: 0, accepted: 0 });
  expect(snapshot.usage).toBeNull();
  expect(JSON.stringify(snapshot)).not.toMatch(/must-not-cross-frame|hidden|plan-only|private/);
});

it('never returns cached counters, agents or events for stale or denied state', () => {
  for (const state of ['stale', 'denied', 'empty'] as const) {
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
    tasks:[{task_id:'t1',node_id:'n1',title:'Actual order',status:'IN_PROGRESS',currentRun:run,runs:[run],archived:false,verifiedAcceptance:false}],
    events:[{event_id:'claim',event_type:'HOST_ATTEMPT_CLAIMED',created_at:claimAt,payload:{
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
    expect(result.tasks[0]).toMatchObject({active:false,status:'领单记录 / 当前执行未核实'});
    expect(result.agents[0].active).toBe(false);
    expect(result.events.map(e=>e.id)).toEqual(['claim']);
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
  if(phase==='DONE'){task.status='DONE';task.verifiedAcceptance=true;task.currentRun!.status='COMPLETED';}
  return file;
}

it.each([
  ['CLAIMED','已领取 / 待开工',true,false],
  ['RUNNING','执行中 / 工单状态',true,false],
  ['SUBMITTED','待独立复核',false,false],
  ['DONE','已验收',false,true],
] as const)('shows trusted board %s distinctly, without inferring model work', (phase,label,active,accepted)=>{
  const result=projectDisplay(boardFile(phase));
  expect(result.tasks[0]).toMatchObject({status:label,active,accepted});
  expect(result.counts?.active).toBe(active?1:0);
  expect(result.counts?.accepted).toBe(accepted?1:0);
  if(active)expect(result.agents[0].status).toBe(label);
});

it('never infers formal start without a verified board; expired and mismatched claims stay nonactive',()=>{
  const file=claimedFile('2026-12-22T12:00:00Z');
  expect(projectDisplay(file).tasks[0].status).toBe('已领取 / 租约有效');
  for(const phase of ['CLAIMED','RUNNING']){
    const expired=projectDisplay(boardFile(phase,'2026-12-22T10:55:00Z'));
    expect(expired.tasks[0]).toMatchObject({active:false,status:'领单记录 / 当前执行未核实'});
  }
  const mismatch=boardFile('RUNNING');
  mismatch.tasks[0].order={...mismatch.tasks[0].order!,attempt_id:'other'};
  expect(projectDisplay(mismatch).tasks[0]).toMatchObject({active:false,status:'领单记录 / 当前执行未核实'});
});
