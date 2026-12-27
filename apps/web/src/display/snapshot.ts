import { currentReview } from '../directory/model';
import { accepted, agentLabel, claimOf, submissionOf, ticketStage, type FileData, type Ticket } from '../office/records';
import type { EventRecord } from '../api';
import { eventName } from '../recordLabels';

export type DisplayState = 'fresh' | 'stale' | 'denied' | 'cancelled' | 'empty' | 'loading';
type WorkPhase = 'CLAIMED' | 'RUNNING';
export type DisplayTask = {
  id: string; title: string; status: string; checkpoint: string; active: boolean; accepted: boolean;
  review?: string; node?: string; workPhase?: WorkPhase;
};
export type DisplayAgent = {
  id: string; title: string; role: string; duty: string; dispatchLead: boolean; parent?: string | null;
  active: boolean; status: string; tasks: DisplayTask[]; workPhase?: WorkPhase;
};
export type DisplayEvent = {
  id: string; type: string; time: string; title: string; at: string; node?: string;
  cursor?: number; motion?: 'dispatch'|'claim'|'start'|'handoff'|'review'|'return'|'deliver'; fromNode?: string;
  recipients?: string[];
};
export type DisplaySnapshot = {
  state: DisplayState; project: string; projectPaused?: boolean; checked: string | null; latestCursor?: number;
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
const workerRole = ['工单执行者', '负责完成分到自己的工单，并提交成果和依据。'] as const;
const managerRole = ['项目负责人', '负责协调项目进度、分派工作并跟进卡住的事项。'] as const;
const roles = new Map<string, readonly [string, string]>([
  ['workflow_worker', workerRole], ['explore_worker', workerRole],
  ['project_manager', managerRole], ['manager', managerRole],
  ['coordinator', managerRole], ['root_coordinator', managerRole],
  ['router', ['总调度', '负责协调项目分工和任务交接。']],
  ['independent_reviewer', ['独立复核人', '负责独立检查提交的成果和证据，记录复核结果。']],
]);

const progress = new Map([
  ['复核通过', ['复核通过', '可以查看交付成果，用户验收需单独确认。']],
  ['暂停执行', ['暂停执行', '这件工单暂停了，可以在工单中查看暂停原因。']],
  ['租约已到期', ['接单已到期', '上一次接单已到期，可以查看工单是否重新分派。']],
  ['要求整改', ['需要修改', '工单要求修改，可以查看复核意见。']],
  ['已退回待领取', ['已退回，等待接单', '上一轮工单已退回，可以查看退回说明和后续分派。']],
  ['待独立复核', ['已提交，等待复核', '成果已提交，正在等待独立复核。']],
  ['等待前置', ['等待前面的工单', '需要等前面的工单通过复核，可以查看工单之间的依赖。']],
  ['待领取', ['等待接单', '工单已分派，等待接手。']],
  ['等待中', ['等待安排', '工单已登记，可以查看项目的分派进度。']],
  ['就绪', ['等待安排', '工单已登记，可以查看项目的分派进度。']],
  ['已阻塞', ['遇到阻碍', '工单遇到阻碍，可以在工单中查看原因。']],
  ['执行失败', ['本次执行失败', '本次执行已有失败记录，可以在工单中查看原因。']],
  ['待复核', ['等待复核', '工单还在等待复核，可以查看提交记录。']],
  ['复核结果待确认', ['复核结果待确认', '已有复核记录，暂时无法确认结果。请重新核实项目记录。']],
  ['复核待核实', ['复核待确认', '还没有可确认的复核结果，可以查看交付记录。']],
  ['已取消', ['已取消', '工单已取消，可以查看工单记录。']],
  ['模拟执行', ['模拟执行', '这件工单只有模拟记录。']],
]);

function taskProgress(label: string, wasClaimed: boolean, active: boolean, phase?: WorkPhase) {
  if (phase === 'RUNNING') return ['正在执行', '已确认开工，可以在工单中查看后续提交。'];
  if (phase === 'CLAIMED') return ['已接单，等待开工', '已确认接单，正在等待开工记录。'];
  if (active) return ['已接单，开工待确认', '接单仍然有效，可以在工单中查看是否开工。'];
  if (wasClaimed) return ['有接单记录，进度待确认', '有过接单记录，目前进度需要核对。'];
  return progress.get(label) ?? ['进度待确认', '目前进度需要核对，可以查看工单记录。'];
}

const displayEvents = new Map([
  ['HOST_PLAN_VALIDATED', '开工方案已确认'], ['HOST_ATTEMPT_CLAIMED', '工单已接手'],
  ['HOST_HEARTBEAT_OBSERVED', '收到工作状态更新'], ['HOST_RESULT_SUBMITTED', '提交工单成果'],
  ['HOST_REVIEW_SUBMITTED', '提交独立复核结果'], ['HOST_NATIVE_ACTIVATION_OBSERVED', '收到工作交接记录'],
  ['WORKBENCH_UPDATED', '工单状态更新'], ['WORKFLOW_IMPLEMENTATION_APPROVED', '实施方案已批准'],
  ['PLANNING_ACTIVATED', '项目计划已启用'], ['TASK_DONE', '收到工单结束记录'],
  ['PROJECT_COMPLETED', '收到项目结束记录'], ['ATTEMPT_STARTED', '收到开工记录'],
  ['ATTEMPT_COMPLETED', '收到执行结束记录'],
]);

function displayEventName(type: string) {
  const label = displayEvents.get(type) ?? eventName(type);
  return typeof label === 'string' && label !== type ? label : '项目动态更新';
}

// Only the persisted project cursor orders events. Sequence numbers, clocks and
// the current page length cannot distinguish newly received work from replay.
function cursorOf(e: EventRecord) {
  const n = typeof e.cursor === 'string' && /^[1-9]\d*$/.test(e.cursor) ? Number(e.cursor) : e.cursor;
  return integer(n) && n > 0 ? n : undefined;
}

const dispatchEvents = new Set(['HOST_PLAN_VALIDATED','PLANNING_ACTIVATED','WORKFLOW_IMPLEMENTATION_APPROVED']);

function projectEvents(file: FileData, visible: Ticket[], tasks: DisplayTask[]) {
  const pid = file.project.project_id;
  const currentTasks = visible.filter(t => t.project_id === pid);
  const profiles = new Map(file.nodes.filter(n => !n.proposedActor).map(n => [n.node_id, n.runtime_profile]));
  const byTask = new Map(currentTasks.map(t => [t.task_id, t]));
  const byAttempt = new Map(currentTasks.flatMap(t => t.runs.map(r => [r.attempt_id, t] as const)));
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
  function dispatchTasks(e: EventRecord): Ticket[] {
    const { task_ids, decision, digest } = e.payload;
    if (e.event_type === 'PLANNING_ACTIVATED') {
      return typeof decision === 'string' && decision ? currentTasks.filter(t => t.planning?.decision === decision) : [];
    }
    const mapped = e.event_type === 'WORKFLOW_IMPLEMENTATION_APPROVED'
      && !!task_ids && typeof task_ids === 'object' && !Array.isArray(task_ids);
    const ids = mapped ? Object.values(task_ids) : task_ids;
    if (!Array.isArray(ids) || new Set(ids).size !== ids.length) return [];
    // Confirm each persisted project task. A continuation map also binds each
    // task to the saved approval. Never forward the keys or digest.
    const batch: Ticket[] = [];
    for (const id of ids) {
      const task = typeof id === 'string' ? byTask.get(id) : undefined;
      if (!task || (mapped && (typeof digest !== 'string' || !digest || task.planning?.decision !== digest))) return [];
      batch.push(task);
    }
    return batch;
  }
  function eventTask(e: EventRecord) {
    const { task_id, attempt_id } = e.payload;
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
    const target = typeof p.node_id === 'string' && p.node_id;
    const task = typeof p.task_id === 'string' && byTask.get(p.task_id);
    if (typeof root !== 'string' || !profiles.has(root) || (observed(roots[0]) ?? Infinity) >= at
        || !task || !target || target === root || !profiles.has(target) || profiles.get(target) !== p.role_profile) return;
    const run = task.currentRun;
    if (p.phase === 'worker' && target === task.node_id && (run?.attempt_id ?? null) === p.attempt_id
        && (task.status === 'READY' || task.status === 'UNVERIFIED')) {
      return { motion:'dispatch', node:target, fromNode:root, title:clean(task.title) };
    }
    if (p.phase === 'reviewer' && profiles.get(target) === 'independent_reviewer' && task.node_id
        && profiles.has(task.node_id) && target !== task.node_id && run?.status === 'SUBMITTED'
        && run.attempt_id === p.attempt_id && !run.review_id && run.artifact_ids?.length && run.evidence_ids?.length
        && (observed(submissionOf(file,run)) ?? Infinity) < at) {
      return { motion:'handoff', node:target, fromNode:task.node_id, title:clean(task.title) };
    }
  }
  function motion(e: EventRecord, t: Ticket, cursor: number): DisplayEvent['motion'] {
    return file.project.status === 'PAUSED' ? undefined : verifiedStage(e,t,cursor);
  }
  function verifiedStage(e: EventRecord, t: Ticket, cursor: number): DisplayEvent['motion'] {
    const run = t.currentRun, order = t.order, board = file.draft?.board;
    const trail = board?.receipt_trail;
    if (file.draft?.revoked || !['ACTIVE','COMPLETED','PAUSED'].includes(file.project.status)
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
    if (dispatchEvents.has(e.event_type)) {
      if (file.project.status === 'ACTIVE' && !run && t.status === 'READY'
          && (!order || order.phase === 'DISPATCHED' || (order.phase === 'DEPENDENCY' && recorded('dispatch', t.task_id)))) return 'dispatch';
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
      if (!board && !order && isClaim && ['UNVERIFIED','DONE'].includes(t.status)) return 'claim';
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
    const receipts = history.filter(r => r.event_type === 'HOST_REVIEW_SUBMITTED' && r.payload.attempt_id === run.attempt_id
      && r.payload.review_id === review.review_id && r.payload.independent === true);
    const receipt = receipts.length === 1 ? receipts[0] : undefined;
    const reviewed = observed(receipt);
    if (!receipt || !reviewed || reviewed <= submitted) return;
    if (e === receipt && receipt.payload.accepted === false && review.conclusion === 'UNVERIFIED'
        && t.status === 'UNVERIFIED') return order?.phase === 'RETURNED' ? 'return' : 'review';
    if (!current?.accepted || t.status !== 'DONE' || review.conclusion !== 'PASSED' || receipt.payload.accepted !== true
        || (board && !recorded('independent_review', review.review_id))) return;
    if (e === receipt) return 'review';
    if (e.event_type === 'TASK_DONE' && e.payload.task_id === t.task_id && cursor > reviewed) return 'deliver';
  }
  function boundNode(e: EventRecord, task?: Ticket) {
    return task?.node_id && profiles.has(task.node_id)
      && (e.payload.node_id == null || e.payload.node_id === task.node_id) ? task.node_id : undefined;
  }
  // A plain host task stays UNVERIFIED both before and after an unsuccessful review.
  // Apply the same checks as the review animation, even outside the visible event list.
  const notPassed = new Set<string>();
  if (!file.draft?.board) {
    for (const e of history) {
      if (e.event_type !== 'HOST_REVIEW_SUBMITTED' || e.payload.accepted !== false) continue;
      const t = eventTask(e), cursor = observed(e);
      if (t && !t.order && boundNode(e,t) && cursor && verifiedStage(e,t,cursor) === 'review') notPassed.add(t.task_id);
    }
  }
  const events = history.slice(0,100).map(e => {
    const dispatch = dispatchEvents.has(e.event_type);
    const batch = dispatch ? dispatchTasks(e) : [];
    const task = dispatch ? batch.length === 1 ? batch[0] : undefined : eventTask(e);
    const type = displayEventName(e.event_type);
    const node = boundNode(e,task);
    const cursor = observed(e);
    const item: DisplayEvent = {
      id: e.event_id, type, at: e.created_at, time: date(e.created_at),
      title: clean(task?.title || type), node, cursor,
    };
    if (cursor && e.event_type === 'HOST_NATIVE_ACTIVATION_OBSERVED') Object.assign(item, activation(e, cursor));
    else if (cursor && batch.length > 1) {
      const recipients = new Set<string>();
      for (const order of batch) {
        const receiver = boundNode(e,order);
        if (receiver && motion(e, order, cursor) === 'dispatch') recipients.add(receiver);
      }
      if (recipients.size) Object.assign(item, {motion:'dispatch',recipients:[...recipients]});
    } else if (cursor && task && node) item.motion = motion(e, task, cursor);
    return item;
  });
  return { events, latestCursor, notPassed };
}

// A bounded, explicit projection. Never pass host identities, provider-session identifiers,
// credentials, raw event payloads, grant tokens, prompts, comments or artifacts to the iframe.
export function projectDisplay(file: FileData): DisplaySnapshot {
  if (file.project.status === 'CANCELLED') return emptyDisplay('cancelled');
  const visible = file.tasks.filter(t => !t.archived);
  const nodes = file.nodes.filter(n => !n.proposedActor);
  const liveProject = file.project.status === 'ACTIVE' && !file.draft?.revoked
    && file.draft?.reason !== 'NATIVE_DISCONNECTED'
    && (!file.draft?.native || ['CONNECTED','BUSY'].includes(file.draft.native.status));
  const board=file.draft?.board;
  const checkedAt = timestamp(file.checked);
  const progressRows = visible.map(t => {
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
      && row.receiver===t.order.receiver&&row.phase===t.order.phase
      // Like readFile, retain completed work by a replaced receiver in this iteration.
      && (Object.hasOwn(board.roles,row.receiver) ||
        (!!file.draft?.iteration && row.phase==='DONE' && t.verifiedAcceptance));
    const formalPhase:WorkPhase|undefined=boardMatches&&(row.phase==='CLAIMED'||row.phase==='RUNNING')
      ?row.phase:undefined;
    const active = liveProject && stage.tone === 'taken' && !!claim
      && t.currentRun?.status === 'RUNNING' && checkedAt !== undefined
      && claimedAt !== undefined && claimedAt <= checkedAt
      && expiresAt !== undefined && expiresAt > checkedAt
      && ((!board&&!t.order)||formalPhase!==undefined);
    const review = t.currentRun?.review;
    const historicalPass = accepted(t);
    const files = t.currentRun?.artifact_ids;
    const verifiedAcceptance = historicalPass && (!(file.project.engineering || board || t.order) ||
      (!!file.draft && boardMatches && row.review_id===review?.review_id && row.review_id===t.order?.review_id
        && row.review_id===t.currentRun?.review_id && review?.attempt_id===row.attempt_id
        && files?.length===row.deliveries.length && files.every((id,i)=>id===row.deliveries[i])
        && currentReview(file.draft,row)));
    const workPhase = active ? formalPhase : undefined;
    const label = (historicalPass && !verifiedAcceptance) || (stage.label === '待复核' && review)
      ? '复核结果待确认' : stage.label;
    const [status, checkpoint] = taskProgress(label, stage.tone === 'taken', active, workPhase);
    return { id: t.task_id, title: clean(t.title) || '未命名工单', status, checkpoint,
      active, accepted: verifiedAcceptance, node: t.node_id, workPhase,
      review: verifiedAcceptance ? '复核通过' : review ? '有复核记录，结果待确认' : undefined,
    };
  });
  const { events, latestCursor, notPassed } = projectEvents(file, visible, progressRows);
  const tasks = progressRows.map(row => {
    if (notPassed.has(row.id)) return { ...row, status:'复核未通过', review:'复核未通过',
      checkpoint:'这次提交未通过独立复核。请核对交付内容和依据，修改后重新提交。' };
    return row;
  });
  const agents = nodes.map(n => {
    // Put confirmed current work first, then the work still awaiting acceptance.
    const priority = (task: DisplayTask) => task.workPhase === 'RUNNING' ? 0 : task.workPhase === 'CLAIMED' ? 1
      : task.active ? 2 : task.accepted ? 4 : 3;
    const bound = tasks.filter(t => t.node === n.node_id).sort((a, b) => priority(a) - priority(b));
    const [role, duty] = roles.get(n.runtime_profile) ?? ['项目成员', '项目已登记这位成员，可以查看分到的工单。'];
    const title = clean(agentLabel(n.title));
    return { id: n.node_id, title: title && title !== n.runtime_profile && !roles.has(title) ? title : role,
      role, duty, dispatchLead: /^(?:project_manager|manager|coordinator|root_coordinator)$/.test(n.runtime_profile),
      parent: n.parent_node_id, active: bound.some(t => t.active),
      status: bound[0]?.accepted ? '工单均已通过复核' : bound[0]?.status ?? '暂未分到工单',
      tasks: bound, workPhase: bound[0]?.workPhase,
    };
  });
  const m = file.draft?.staffing?.measured;
  const usage = m?.verified === true && integer(m.measured_calls) && m.measured_calls > 0
    && integer(m.native_calls) && m.native_calls >= m.measured_calls && integer(m.input_tokens)
    ? {input:m.input_tokens, coverage:m.measured_calls+'/'+m.native_calls} : null;
  const total = tasks.length, active = tasks.filter(t=>t.active).length, done = tasks.filter(t=>t.accepted).length;
  return { state:'fresh', project:clean(file.project.title), projectPaused:file.project.status === 'PAUSED',
    checked:file.checked, agents, tasks, events, latestCursor,
    counts:{total,nodes:agents.length,active,accepted:done,waiting:total-active-done}, usage };
}
