import { accepted, agentLabel, claimOf, submissionOf, ticketStage, type FileData, type Ticket } from '../office/records';
import type { EventRecord } from '../api';
import { eventName } from '../recordLabels';

export type DisplayState = 'fresh' | 'stale' | 'denied' | 'empty' | 'loading';
type WorkPhase = 'CLAIMED' | 'RUNNING';
export type DisplayTask = { id: string; title: string; status: string; active: boolean; accepted: boolean; review?: string; node?: string; workPhase?: WorkPhase };
export type DisplayAgent = { id: string; title: string; profile: string; parent?: string | null; active: boolean; status: string; tasks: DisplayTask[]; workPhase?: WorkPhase };
export type DisplayEvent = {
  id: string; type: string; time: string; title: string; at: string; node?: string;
  cursor?: number; motion?: 'dispatch'|'claim'|'start'|'handoff'|'review'|'return'|'deliver'; fromNode?: string;
};
export type DisplaySnapshot = {
  state: DisplayState; project: string; checked: string | null; latestCursor?: number;
  agents: DisplayAgent[]; tasks: DisplayTask[]; events: DisplayEvent[];
  counts: { total: number; nodes: number; active: number; waiting: number; accepted: number } | null;
  usage: { input: number; coverage: string } | null;
};
export function emptyDisplay(state: DisplayState = 'loading', checked: string | null = null): DisplaySnapshot {
  return { state, project: '', checked, agents: [], tasks: [], events: [], counts: null, usage: null };
}
const clean = (text: unknown) => typeof text === 'string' ? text.slice(0, 300) : '';
const date = (raw: string) => {
  const at = new Date(raw);
  return Number.isFinite(at.getTime()) ? at.toLocaleTimeString('zh-CN', { hour12: false }) : '—';
};
// Backend lease dates are timezone-qualified ISO timestamps; do not interpret
// ambiguous local times, malformed dates, or missing receipts as live execution.
function timestamp(raw: unknown): number | undefined {
  if (typeof raw !== 'string') return;
  const parts = /^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2}):(\d{2})(?:\.\d{1,6})?(?:Z|[+-]\d{2}:\d{2})$/.exec(raw);
  if (!parts) return;
  const [,year,month,day,hour,minute,second] = parts.map(Number);
  if (month < 1 || month > 12 || day < 1
      || day > new Date(Date.UTC(year, month, 0)).getUTCDate()
      || hour > 23 || minute > 59 || second > 59) return;
  const parsed = Date.parse(raw);
  return Number.isFinite(parsed) ? parsed : undefined;
}
const integer = (n: unknown): n is number => typeof n === 'number' && Number.isSafeInteger(n) && n >= 0;
const activeLabel = (phase?: WorkPhase) => phase === 'RUNNING' ? '执行中 / 工单状态'
  : phase === 'CLAIMED' ? '已领取 / 待开工' : '已领取 / 租约有效';

// Only the persisted project cursor orders events. Sequence numbers, clocks and
// the current page length cannot distinguish newly received work from replay.
function cursorOf(e: EventRecord) {
  const n = typeof e.cursor === 'string' && /^[1-9]\d*$/.test(e.cursor) ? Number(e.cursor) : e.cursor;
  return integer(n) && n > 0 ? n : undefined;
}

function projectEvents(file: FileData, visible: Ticket[], tasks: DisplayTask[], agents: DisplayAgent[]) {
  const pid = file.project.project_id;
  const currentTasks = visible.filter(t => t.project_id === pid);
  const byTask = new Map(currentTasks.map(t => [t.task_id, t]));
  const byAttempt = new Map(currentTasks.flatMap(t => t.runs.map(r => [r.attempt_id, t] as const)));
  const seats = new Map(agents.map(a => [a.id, a]));
  const display = new Map(tasks.map(t => [t.id, t]));
  const history = [...new Map(file.events.filter(e => e.project_id === pid).map(e => [e.event_id, e])).values()];
  const checked = timestamp(file.checked);
  const seen = new Set<number>(), ambiguous = new Set<number>();
  let latestCursor: number | undefined;
  for (const e of history) {
    const c = cursorOf(e);
    if (c === undefined) continue;
    if (seen.has(c)) ambiguous.add(c);
    seen.add(c);
    latestCursor = Math.max(latestCursor ?? 0, c);
  }
  function observed(e: EventRecord | undefined) {
    if (!e || e.project_id !== pid || checked === undefined) return;
    const at = timestamp(e.created_at), cursor = cursorOf(e);
    if (at !== undefined && at <= checked && cursor && !ambiguous.has(cursor)) return cursor;
  }
  function eventTask(e: EventRecord) {
    const { task_id, attempt_id, task_ids, decision, digest } = e.payload;
    if (e.event_type === 'WORKFLOW_IMPLEMENTATION_APPROVED' && task_ids && typeof task_ids === 'object' && !Array.isArray(task_ids)) {
      // Continuation approvals map plan keys to persisted task IDs. Bind the
      // single recipient to the approval that the Kernel saved on that task.
      const ids = Object.values(task_ids);
      if (ids.length !== 1 || typeof ids[0] !== 'string' || typeof digest !== 'string' || !digest) return;
      const task = byTask.get(ids[0]);
      if (task?.planning?.decision === digest) return task;
      return;
    }
    if (e.event_type === 'HOST_PLAN_VALIDATED' || e.event_type === 'WORKFLOW_IMPLEMENTATION_APPROVED') {
      // Never pick an arbitrary recipient for a batch.
      return Array.isArray(task_ids) && task_ids.length === 1 ? byTask.get(task_ids[0]) : undefined;
    }
    if (e.event_type === 'PLANNING_ACTIVATED' && decision) {
      const orders = currentTasks.filter(t => t.planning?.decision === decision);
      return orders.length === 1 ? orders[0] : undefined;
    }
    const task = typeof task_id === 'string' ? byTask.get(task_id) : undefined;
    const owner = typeof attempt_id === 'string' ? byAttempt.get(attempt_id) : undefined;
    if (attempt_id != null && task_id != null && task !== owner) return;
    return task ?? owner;
  }
  // Native reservations carry private identifiers. Join them locally to an
  // observed activation and its bound root, never to a guessed org-chart edge.
  function activation(e: EventRecord, cursor: number): Pick<DisplayEvent,'motion'|'node'|'fromNode'|'title'> | undefined {
    const { dispatch_id, child_id } = e.payload;
    if (file.project.status !== 'ACTIVE' || file.project.engineering || file.draft
        || typeof dispatch_id !== 'string' || !dispatch_id || typeof child_id !== 'string' || !child_id) return;
    const reserved = history.filter(r => r.event_type === 'HOST_NATIVE_ACTIVATION_RESERVED'
      && r.payload.dispatch_id === dispatch_id && r.payload.child_id === child_id);
    if (reserved.length !== 1) return;
    const p = reserved[0].payload, at = observed(reserved[0]);
    if (!at || at >= cursor || p.status !== 'RESERVED' || p.native_dispatch_project !== pid || !p.scope_ref) return;
    const roots = history.filter(r => r.event_type === 'HOST_NATIVE_DISPATCH_BOUND' && r.payload.scope_ref === p.scope_ref);
    const root = roots.length === 1 && roots[0].payload.root_node_id;
    const target = typeof p.node_id === 'string' && seats.get(p.node_id);
    const task = typeof p.task_id === 'string' && byTask.get(p.task_id);
    if (typeof root !== 'string' || !seats.has(root) || (observed(roots[0]) ?? Infinity) >= at
        || !task || !target || target.id === root || target.profile !== p.role_profile) return;
    const run = task.currentRun;
    if (p.phase === 'worker' && target.id === task.node_id && (run?.attempt_id ?? null) === p.attempt_id
        && (task.status === 'READY' || task.status === 'UNVERIFIED')) {
      return { motion:'dispatch', node:target.id, fromNode:root, title:clean(task.title) };
    }
    if (p.phase === 'reviewer' && target.profile === 'independent_reviewer' && task.node_id
        && seats.has(task.node_id) && target.id !== task.node_id && run?.status === 'SUBMITTED'
        && run.attempt_id === p.attempt_id && !run.review_id && run.artifact_ids?.length && run.evidence_ids?.length
        && (observed(submissionOf(file,run)) ?? Infinity) < at) {
      return { motion:'handoff', node:target.id, fromNode:task.node_id, title:clean(task.title) };
    }
  }
  function motion(e: EventRecord, t: Ticket, cursor: number): DisplayEvent['motion'] {
    const run = t.currentRun, order = t.order, board = file.draft?.board;
    const trail = board?.receipt_trail;
    if (file.draft?.revoked || !['ACTIVE','COMPLETED'].includes(file.project.status)
        || (file.project.engineering && !board)) return;
    if (board && (!order || board.project_status !== file.project.status || file.draft?.project_id !== pid
      || order.task_id !== t.task_id || (order.attempt_id ?? undefined) !== run?.attempt_id)) return;
    const rows = trail?.orders.filter(row => row.task_id === t.task_id);
    const row = rows?.length === 1 ? rows[0] : undefined;
    const recorded = (step: string, ref?: string) => {
      const receipt = row?.steps?.[step];
      return !!ref && receipt?.status === 'RECORDED' && receipt.ref === ref;
    };
    if (trail && (trail.schema !== 1 || trail.project_id !== pid || trail.iteration_id !== (file.draft?.iteration?.id ?? null)
      || trail.approval.status !== 'RECORDED' || !row || (row.attempt_id ?? undefined) !== run?.attempt_id
      || !recorded('dispatch', t.task_id))) return;
    if (['HOST_PLAN_VALIDATED','PLANNING_ACTIVATED','WORKFLOW_IMPLEMENTATION_APPROVED'].includes(e.event_type)) {
      if (file.project.status === 'ACTIVE' && !run && t.status === 'READY'
          && (!order || order.phase === 'DISPATCHED')) return 'dispatch';
      return;
    }
    if (!['HOST_ATTEMPT_CLAIMED','WORKBENCH_UPDATED','HOST_RESULT_SUBMITTED','HOST_REVIEW_SUBMITTED','TASK_DONE'].includes(e.event_type)) return;
    if (!run || run.provider !== 'host' || e.payload.attempt_id !== run.attempt_id
        || run.task_id !== t.task_id || t.runs.at(-1)?.attempt_id !== run.attempt_id) return;
    const claim = claimOf(file, run), claimed = observed(claim);
    if (!claimed || (trail && !recorded('claim', run.attempt_id))) return;
    const current = display.get(t.task_id);
    const isClaim = e === claim;
    const isStart = e.event_type === 'WORKBENCH_UPDATED' && e.payload.operation === 'start';
    if (isClaim && current?.active && t.status === 'IN_PROGRESS') return 'claim';
    if (!isClaim && cursor <= claimed) return;
    if (isStart
        && t.status === 'IN_PROGRESS' && current?.workPhase === 'RUNNING' && (!trail || recorded('start', run.attempt_id))) return 'start';
    if (run.status !== 'SUBMITTED' || !run.artifact_ids?.length || !run.evidence_ids?.length) return;
    const submission = submissionOf(file, run), submitted = observed(submission);
    if (!submitted || submitted <= claimed || (trail && !recorded('submission', run.artifact_ids[0]))) return;
    if (isClaim || isStart) {
      // A completed chain can arrive between polls. Replay its observed events
      // without promoting the submitted attempt to a current active lease.
      if (!order || !['SUBMITTED','REWORK_REQUESTED','RETURNED','DONE'].includes(order.phase)
          || !recorded('start', run.attempt_id)) return;
      const starts = history.filter(r => r.event_type === 'WORKBENCH_UPDATED'
        && r.payload.operation === 'start' && r.payload.attempt_id === run.attempt_id);
      const start = starts.length === 1 ? starts[0] : undefined;
      const started = observed(start);
      if (!started || started <= claimed || started >= submitted) return;
      if (isClaim) return 'claim';
      if (e === start) return 'start';
      return;
    }
    if (e === submission) return 'handoff';
    const review = run.review;
    if (!review?.review_id || review.reviewer_type !== 'HOST_INDEPENDENT' || review.attempt_id !== run.attempt_id
        || run.review_id !== review.review_id || (order && order.review_id !== review.review_id)) return;
    const receipt = history.find(r => r.event_type === 'HOST_REVIEW_SUBMITTED' && r.payload.attempt_id === run.attempt_id
      && r.payload.review_id === review.review_id && r.payload.independent === true);
    const reviewed = observed(receipt);
    if (!receipt || !reviewed || reviewed <= submitted) return;
    if (e === receipt && receipt.payload.accepted === false && review.conclusion === 'UNVERIFIED'
        && t.status === 'UNVERIFIED') return order?.phase === 'RETURNED' ? 'return' : 'review';
    if (!current?.accepted || t.status !== 'DONE' || review.conclusion !== 'PASSED' || receipt.payload.accepted !== true
        || (board && !recorded('independent_review', review.review_id))) return;
    if (e === receipt) return 'review';
    if (e.event_type === 'TASK_DONE' && e.payload.task_id === t.task_id && cursor > reviewed) return 'deliver';
  }
  const events = history.slice(0,100).map(e => {
    const task = eventTask(e);
    const node = task?.node_id && seats.has(task.node_id)
      && (e.payload.node_id == null || e.payload.node_id === task.node_id) ? task.node_id : undefined;
    const cursor = observed(e);
    const item: DisplayEvent = {
      id: e.event_id, type: clean(eventName(e.event_type)), at: e.created_at, time: date(e.created_at),
      title: clean(task?.title || eventName(e.event_type)), node, cursor,
    };
    if (cursor && e.event_type === 'HOST_NATIVE_ACTIVATION_OBSERVED') Object.assign(item, activation(e, cursor));
    else if (cursor && task && node) item.motion = motion(e, task, cursor);
    return item;
  });
  return { events, latestCursor };
}

// A bounded, explicit projection. Never pass host identities, provider-session identifiers,
// credentials, raw event payloads, grant tokens, prompts, comments or artifacts to the iframe.
export function projectDisplay(file: FileData): DisplaySnapshot {
  const visible = file.tasks.filter(t => !t.archived);
  const nodes = file.nodes.filter(n => !n.proposedActor);
  const liveProject = file.project.status === 'ACTIVE' && !file.draft?.revoked
    && file.draft?.reason !== 'NATIVE_DISCONNECTED'
    && (!file.draft?.native || ['CONNECTED','BUSY'].includes(file.draft.native.status));
  const board=file.draft?.board;
  const checkedAt = timestamp(file.checked);
  const tasks = visible.map(t => {
    const stage = ticketStage(file, t);
    const claim = claimOf(file, t.currentRun);
    const claimedAt = timestamp(claim?.created_at);
    const expiresAt = timestamp(t.currentRun?.lease_expires_at);
    // A live host lease proves a claim, not start. Only the current engineering
    // board's uniquely bound order (same receiver/attempt/phase) supplies the
    // formal start fact; never infer a board phase from a bare RUNNING attempt.
    const rows=board?.orders.filter(o=>o.task_id===t.task_id);
    const row=rows?.length===1?rows[0]:undefined;
    const boardMatches=!!row&&!!t.order&&!!row.attempt_id&&!!row.receiver
      && board?.project_status===file.project.status&&file.draft?.project_id===file.project.project_id
      && row.attempt_id===t.currentRun?.attempt_id&&row.attempt_id===t.order.attempt_id
      && row.receiver===t.order.receiver&&row.phase===t.order.phase&&Object.hasOwn(board.roles,row.receiver);
    const formalPhase:WorkPhase|undefined=boardMatches&&(row.phase==='CLAIMED'||row.phase==='RUNNING')
      ?row.phase:undefined;
    const active = liveProject && stage.tone === 'taken' && !!claim
      && t.currentRun?.status === 'RUNNING' && checkedAt !== undefined
      && claimedAt !== undefined && claimedAt <= checkedAt
      && expiresAt !== undefined && expiresAt > checkedAt
      && ((!board&&!t.order)||formalPhase!==undefined);
    const review = t.currentRun?.review;
    return { id: t.task_id, title: clean(t.title), status: active ? activeLabel(formalPhase) : stage.tone === 'taken'
      ? '领单记录 / 当前执行未核实' : stage.label,
      active, accepted: accepted(t), node: t.node_id, workPhase:active?formalPhase:undefined,
      review: accepted(t) ? '已验收' : review ? '有复核记录 / 待核验' : undefined,
    };
  });
  const agents = nodes.map(n => {
    const bound = tasks.filter(t => t.node === n.node_id);
    const workPhase:WorkPhase|undefined=bound.some(t=>t.workPhase==='RUNNING')?'RUNNING':bound.some(t=>t.workPhase==='CLAIMED')?'CLAIMED':undefined;
    return { id: n.node_id, title: clean(agentLabel(n.title) || '职责节点'), profile: clean(n.runtime_profile),
      parent: n.parent_node_id, active: bound.some(t => t.active),
      status: bound.some(t => t.active) ? activeLabel(workPhase) : bound.length ? '当前无执行回执' : '已登记 / 无工单',
      tasks: bound,workPhase,
    };
  });
  const { events, latestCursor } = projectEvents(file, visible, tasks, agents);
  const m = file.draft?.staffing?.measured;
  const usage = m?.verified === true && integer(m.measured_calls) && m.measured_calls > 0
    && integer(m.native_calls) && m.native_calls >= m.measured_calls && integer(m.input_tokens)
    ? {input:m.input_tokens, coverage:m.measured_calls+'/'+m.native_calls} : null;
  const total = tasks.length, active = tasks.filter(t=>t.active).length, done = tasks.filter(t=>t.accepted).length;
  return { state:'fresh', project:clean(file.project.title), checked:file.checked, agents, tasks, events, latestCursor,
    counts:{total,nodes:agents.length,active,accepted:done,waiting:total-active-done}, usage };
}
