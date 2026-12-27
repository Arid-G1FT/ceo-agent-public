import { api, ApiError } from '../api';
import type { Artifact, Attempt, Decision, EventRecord, Project, Task } from '../api';
import type { Draft } from '../Engineering';
import type { Board } from '../OrderBoard';
import { eventName, taskState } from '../recordLabels';

type EngineeringRegistration = { rootLabel?: string; workers: number; experts: string[] };
export type OfficeProject = Pick<Project, 'project_id' | 'title' | 'status' | 'goal' | 'expected_deliverables'> & {
  engineering: boolean; registered?: EngineeringRegistration | null;
};

type RegistrationRequest = {
  title?: string; dot?: string;
  spec?: { lead: string; reviewer: string; executors: string[]; experts?: { actor: string; role: string }[] };
};

// The registration describes original roles. It never creates seats or proves a connection.
function originalTeam(row: Project & { created_by?: string }) {
  const data = row.metadata?.engineering as { actors?: string; request?: RegistrationRequest } | undefined;
  const request = data?.request;
  if (request?.spec === undefined) return;
  const { lead, reviewer, executors, experts = [] } = request.spec ?? {};
  const valid = (id: unknown) => typeof id === 'string' && /^[a-f0-9]{64}$/.test(id);
  if (!valid(data?.actors) || row.created_by !== lead || !Array.isArray(executors) ||
      executors.length < 2 || executors.length > 50 || !Array.isArray(experts) ||
      experts.some(e => typeof e?.role !== 'string' || !e.role.trim())) return null;
  const ids = [lead, reviewer, ...executors, ...experts.map(e => e.actor)];
  if (!ids.every(valid) || new Set(ids).size !== ids.length) return null;
  const rootLabel = request.title === row.title && typeof request.dot === 'string'
    && /^[\p{L} .·_-]{1,40}$/u.test(request.dot) ? request.dot.trim() : undefined;
  // Kernel workbench_roles.roster assigns the first executor to project management.
  return { rootLabel, workers: executors.length - 1, experts: experts.map(e => e.role) };
}

function projectSummary(row: Project): OfficeProject {
  const { project_id, title, status, goal, expected_deliverables } = row;
  if (!project_id || !title || !status || typeof project_id !== 'string' || typeof title !== 'string' ||
      ['.', '..'].includes(project_id)) throw invalid();
  return { project_id, title, status, goal, expected_deliverables,
    engineering: !!row.metadata?.engineering, registered: originalTeam(row) };
}

export function agentLabel(name?: string) {
  const label = name?.replace(/[a-f0-9]{64}|(?:codex-)?[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}/gi,
    id => '…' + id.slice(-6));
  return label?.startsWith('…') ? '身份 ' + label : label;
}

export type Seat = {
  node_id: string; title: string; runtime_profile: string; parent_node_id?: string | null;
  description?: string; project_id?: string; proposedActor?: string;
};
type Identity = { agent_id: string; harness: string; provider_session_id: string };
export type Proof = {
  evidence_id: string; artifact_id: string; attempt_id: string; statement: string; created_at?: string;
};
export type Run = Attempt & {
  host_identity?: Identity;
  evidence?: Proof[];
  review?: {
    review_id: string; attempt_id: string; status: string; reviewer_type: string; conclusion?: string;
    host_identity?: Identity;
    findings?: Record<string, unknown>[]; created_at?: string;
  } | null;
};
export type Ticket = Task & {
  order?: Board['orders'][number];
  currentRun?: Run;
  archived: boolean;
  verifiedAcceptance: boolean;
  runs: Run[]; wait_reason?: string | null; planning?: { decision: string; version: number };
};
export type FileData = {
  project: OfficeProject; draft?: Draft; nodes: Seat[]; tasks: Ticket[]; decisions: Decision[];
  earlierNodes: Seat[];
  events: EventRecord[]; artifacts: Artifact[]; checked: string;
};
export type Stage = { label: string; tone: 'idle' | 'wait' | 'taken' | 'pass' | 'unknown' };

const invalid = () => new Error('Kernel 回传的项目或回执不完整，请重新核实。');
function items<T>(rows: T[] | { items: T[] }): T[] {
  const list = Array.isArray(rows) ? rows : rows?.items;
  if (!Array.isArray(list)) throw invalid();
  return list;
}

async function get<T>(path: string, signal: AbortSignal) {
  try {
    return await api<T>('/api/v1' + path, {
      signal: AbortSignal.any([signal, AbortSignal.timeout(15000)]), cache: 'no-store',
      method: 'GET', credentials: 'omit', redirect: 'error', headers: { 'X-Workbench-View': 'read' },
    });
  } catch (error) {
    if (error instanceof TypeError || (error instanceof Error && error.name === 'TimeoutError'))
      throw new Error('本机 Kernel 未响应，请检查连接。');
    if (error instanceof ApiError) throw new ApiError(error.status, '无法核实本机记录（HTTP ' + error.status + '）。');
    throw error;
  }
}

export async function readProjects(signal: AbortSignal) {
  const projects = items(await get<Project[]>('/projects', signal));
  if (new Set(projects.map(p => p.project_id)).size !== projects.length) throw invalid();
  return projects.map(projectSummary);
}

type Page = { items: EventRecord[]; next_cursor: number; latest_cursor: number };

function checkKey(id: string) {
  const release = document.querySelector('meta[name=kernel-release]')?.getAttribute('content') ?? 'local';
  return 'ceo-office-checked:' + release + ':' + id;
}

export function lastChecked(id: string) {
  try { return sessionStorage.getItem(checkKey(id)) || undefined; }
  catch { return undefined; }
}

async function history(id: string, signal: AbortSignal) {
  const events = new Map<string, EventRecord>();
  let cursor = 0;
  let end: number | undefined;
  do {
    const page = await get<Page>(`/projects/${encodeURIComponent(id)}/events?after=${cursor}&limit=1000`, signal);
    for (const event of items(page)) {
      if (!event.event_id || event.project_id !== id || !event.payload) throw invalid();
      events.set(event.event_id, event);
    }
    end ??= page.latest_cursor;
    if (!Number.isSafeInteger(end) || !Number.isSafeInteger(page.next_cursor)
        || (page.next_cursor <= cursor && cursor < end)) throw invalid();
    cursor = page.next_cursor;
  } while (cursor < end);
  return [...events.values()].sort((a, b) => Number(b.cursor) - Number(a.cursor));
}

// A reviewed proposal names participants before Kernel creates responsibility nodes.
function proposalSeats(draft?: Draft): Seat[] {
  if (!draft?.approval || !draft.board || draft.stage !== 'AWAITING_APPROVAL' || draft.revoked) return [];
  const { approval, board } = draft;
  const proposed = new Set(Object.values(approval.assignments).map(a => a.receiver));
  const seats: Seat[] = [];
  for (const [actor, {agent}] of Object.entries(approval.actors)) {
    const role = board.roles[actor];
    const profile = actor === approval.lead && role === '根协调者' ? 'router' :
      actor === approval.reviewer && role === '独立复核' ? 'independent_reviewer' :
      proposed.has(actor) && role === '负责人' ? 'project_manager' :
      proposed.has(actor) && /^执行者 \d+$/.test(role) ? 'workflow_worker' : undefined;
    const label = agentLabel(agent);
    if (profile && label) seats.push({
      node_id: 'proposal:' + actor, proposedActor: actor, runtime_profile: profile,
      title: profile === 'router' || profile === 'independent_reviewer' ? label : '拟任 ' + label,
    });
  }
  return seats;
}

export async function readSeats(id: string, signal: AbortSignal) {
  const nodes = items(await get<(Seat & { status: string; version: number })[]>('/projects/' + encodeURIComponent(id) + '/responsibilities', signal));
  if (nodes.some(n => !n.node_id || !n.runtime_profile || (n.project_id && n.project_id !== id))
      || new Set(nodes.map(n => n.node_id)).size !== nodes.length) throw invalid();
  return nodes;
}

// Board orders belong to the current round. /tasks and /responsibilities span the whole project.
function ancestors(nodes: Seat[], tasks: Task[]) {
  const byId = new Map(nodes.map(n => [n.node_id, n]));
  const result = new Set<string>();
  for (const task of tasks) {
    let id = task.node_id;
    while (id && !result.has(id)) {
      result.add(id);
      id = byId.get(id)?.parent_node_id ?? undefined;
    }
  }
  return result;
}

async function readRuns(tasks: Task[], signal: AbortSignal) {
  const attempts = new Map<string, string>();
  for (const task of tasks) {
    if (!Array.isArray(task.attempt_ids)) throw invalid();
    for (const key of task.attempt_ids) {
      if (!key || attempts.has(key) || key === '.' || key === '..') throw invalid();
      attempts.set(key, task.task_id);
    }
  }
  const runs = new Map<string, Run>();
  const queue = attempts.entries();
  // Bound the concurrent reads for projects with many prior attempts.
  async function readNext() {
    for (const [key, taskId] of queue) {
      const run = await get<Run>('/attempts/' + encodeURIComponent(key), signal);
      if (run.attempt_id !== key || run.task_id !== taskId || !run.status
          || (run.review && run.review.attempt_id !== key) || run.evidence?.some(e => e.attempt_id !== key)) throw invalid();
      runs.set(key, run);
    }
  }
  await Promise.all(Array.from({ length: Math.min(4, attempts.size) }, readNext));
  return runs;
}

// Both maps use the same round boundaries. The task and responsibility APIs include older rounds.
function roundScope<T extends Seat>(current: OfficeProject, draft: Draft | undefined, nodes: T[], orders: Task[]) {
  const id = current.project_id;
  const board = draft?.board;
  const bindings = new Map(board?.orders.map(o => [o.task_id, o]));
  const rounds = draft?.iteration?.history ?? [];
  if (rounds.some(h => h.status !== 'COMPLETED' || !Number.isSafeInteger(h.orders) || h.orders < 0)) throw invalid();
  const earlier = rounds.reduce((sum, h) => sum + h.orders, 0);
  if (orders.some(t => t.project_id !== id || !t.task_id || !t.status) ||
      new Set(orders.map(t => t.task_id)).size !== orders.length || (earlier && !board)) throw invalid();
  if (board && (bindings.size + earlier !== orders.length || bindings.size !== board.orders.length
      || board.orders.some(o => !orders.some(t => t.task_id === o.task_id))
      || board.project_status !== current.status || !Array.isArray(board.messages) || !Array.isArray(board.requests))) throw invalid();
  const previous = ancestors(nodes, orders.filter(t => board && !bindings.has(t.task_id)));
  const currentIds = ancestors(nodes, orders.filter(t => !board || bindings.has(t.task_id)));
  const earlierNodes = nodes.filter(n => previous.has(n.node_id) && !currentIds.has(n.node_id));
  const seats = nodes.filter(n => !earlierNodes.includes(n));
  return { bindings, earlierNodes, seats };
}

// A team map needs round membership, without loading private files or execution evidence.
export async function readEngineeringTeam(id: string, signal: AbortSignal) {
  const path = '/projects/' + encodeURIComponent(id);
  const [project, draft, nodes, orders] = await Promise.all([
    get<Project>(path, signal).then(projectSummary), get<Draft>('/workbench' + path, signal),
    readSeats(id, signal), get<Task[]>(path + '/tasks', signal).then(items),
  ]);
  if (project.project_id !== id || !project.engineering || draft.project_id !== id || !draft.stage || !draft.board ||
      nodes.some(n => !n.status || n.project_id !== id)) throw invalid();
  const { bindings, seats } = roundScope(project, draft, nodes, orders);
  if (orders.some(t => !bindings.has(t.task_id) && t.status !== 'DONE')) throw invalid();
  return { nodes: seats, tasks: orders.filter(t => bindings.has(t.task_id)) };
}

// Commit one complete read. Never use an empty list as the fallback for a failed request.
export async function readFile(project: OfficeProject, signal: AbortSignal): Promise<FileData> {
  const id = project.project_id;
  const path = '/projects/' + encodeURIComponent(id);
  const [current, nodes, orders, decisions, artifacts, events, draft] = await Promise.all([
    get<Project>(path, signal).then(projectSummary), readSeats(id, signal),
    get<Task[]>(path + '/tasks', signal).then(items),
    get<Decision[]>('/decisions?project_id=' + encodeURIComponent(id), signal).then(items),
    get<Artifact[]>(path + '/artifacts', signal).then(items), history(id, signal),
    project.engineering ? get<Draft>('/workbench' + path, signal) : undefined,
  ]);
  if (current.project_id !== id || current.engineering !== !!draft
      || (draft && (!draft.stage || draft.project_id !== id))
      || decisions.some(d => d.project_id !== id)) throw invalid();

  const board = draft?.board;
  const { bindings, earlierNodes, seats } = roundScope(current, draft, nodes, orders);
  const attempts = await readRuns(orders, signal);
  const tasks = orders.map(task => {
    const order = bindings.get(task.task_id);
    const archived = !!board && !order;
    const runs = task.attempt_ids!.map(key => attempts.get(key)!);
    const last = runs.at(-1);
    // A reopened signed order keeps its original attempt on the task, but has no current claim.
    const origin = order?.correction_origin;
    const prior = origin && runs.find(r => r.attempt_id === origin.attempt_id);
    if (origin && (!prior || !origin.path || !origin.receiver || prior.review?.review_id !== origin.review_id ||
        !matchingIds(origin.deliveries, prior.artifact_ids) || !hostPassed(events, prior))) throw invalid();
    const reopening = !!prior && prior === last && task.status === 'READY';
    if (reopening && order?.phase !== 'DISPATCHED' && order?.phase !== 'DEPENDENCY') throw invalid();
    const bound = reopening ? undefined : last;
    if (order && ((order.attempt_id ?? undefined) !== bound?.attempt_id ||
        (order.review_id ?? undefined) !== bound?.review?.review_id)) throw invalid();
    const currentRun = order?.phase === 'DISPATCHED' && bound?.status === 'CANCELLED' ? undefined : bound;
    const verifiedAcceptance = task.status === 'DONE' && !!currentRun && hostPassed(events, currentRun);
    // A replaced receiver can be absent from today's roster only after independently verified completion.
    if (archived && !verifiedAcceptance) throw invalid();
    if (board && order && (!order.receiver || (!Object.hasOwn(board.roles, order.receiver) &&
        !(draft?.iteration && order.phase === 'DONE' && verifiedAcceptance)))) throw invalid();
    return { ...task, runs, currentRun, order, archived, verifiedAcceptance };
  });
  const checked = new Date().toISOString();
  const file = { project: current, tasks, draft, earlierNodes, nodes: seats.length ? seats : proposalSeats(draft),
    events, decisions, artifacts, checked };
  if (events.some(e => e.event_type === 'HOST_ATTEMPT_CLAIMED' && !attempts.has(String(e.payload.attempt_id)))
      && !tasks.some(t => t.status === 'IN_PROGRESS')) throw invalid();
  if (!signal.aborted && projectStage(file, false).tone !== 'unknown') {
    try { sessionStorage.setItem(checkKey(id), checked); }
    catch { /* Restricted storage still allows in-page refresh. */ }
  }
  return file;
}

export function inaccessible(error: unknown) {
  return error instanceof ApiError && [401, 403, 404].includes(error.status);
}

function hostRecord(file: Pick<FileData, 'events'>, type: string, run?: Run) {
  const actor = run?.host_identity;
  if (!run || run.provider !== 'host' || !actor?.agent_id || !actor.provider_session_id || !actor.harness) return;
  return file.events.find(e => {
    const who = e.payload.identity as Identity | undefined;
    return e.event_type === type && e.payload.attempt_id === run.attempt_id
      && who?.agent_id === actor.agent_id && who.harness === actor.harness
      && who.provider_session_id === actor.provider_session_id;
  });
}

export function claimOf(file: FileData, run?: Run) {
  return hostRecord(file, 'HOST_ATTEMPT_CLAIMED', run);
}

function hostPassed(events: EventRecord[], run: Run) {
  return run.review?.reviewer_type === 'HOST_INDEPENDENT' && run.review.conclusion === 'PASSED' &&
    !!run.review.review_id && !!hostRecord({ events }, 'HOST_ATTEMPT_CLAIMED', run) &&
    events.some(e => e.event_type === 'HOST_REVIEW_SUBMITTED' && e.payload.independent === true &&
      e.payload.accepted === true && e.payload.attempt_id === run.attempt_id && e.payload.review_id === run.review?.review_id);
}

function matchingIds(ids: unknown, expected?: string[]) {
  return Array.isArray(ids) && Array.isArray(expected) && ids.length === expected.length &&
    new Set(ids).size === ids.length && new Set(expected).size === expected.length && expected.every(id => ids.includes(id));
}

export function submissionOf(file: FileData, run?: Run) {
  const record = hostRecord(file, 'HOST_RESULT_SUBMITTED', run);
  if (!run || !record || !claimOf(file, run)) return;
  if (matchingIds(record.payload.artifact_ids, run.artifact_ids) && matchingIds(record.payload.evidence_ids, run.evidence_ids)) return record;
}

export function reviewerOf(file: FileData, run: Run) {
  const review = run.review;
  if (!review?.review_id || review.reviewer_type !== 'HOST_INDEPENDENT' || review.attempt_id !== run.attempt_id) return;
  const verified = file.events.some(e => e.event_type === 'HOST_REVIEW_SUBMITTED' && e.payload.independent === true
    && e.payload.attempt_id === run.attempt_id && e.payload.review_id === review.review_id);
  if (verified) return agentLabel(review.host_identity?.agent_id);
}

export function accepted(task: Ticket) {
  const run = task.currentRun;
  if (run?.provider === 'fake' || (task.order && task.order.phase !== 'DONE')) return false;
  if (run?.provider === 'host') return task.verifiedAcceptance;
  return task.status === 'DONE' && run?.review?.status === 'APPROVED';
}

export function dependencies(file: FileData, task: Ticket) {
  return (task.dependencies ?? []).map(id => {
    const upstream = file.tasks.find(t => t.task_id === id);
    return { id, name: upstream?.title ?? id, done: !!upstream && accepted(upstream) };
  });
}

export function orderRecord(file: FileData, task: Ticket) {
  return file.events.find(e =>
    (e.event_type === 'PLANNING_ACTIVATED' && task.planning?.decision && e.payload.decision === task.planning.decision) ||
    (['HOST_PLAN_VALIDATED', 'WORKFLOW_IMPLEMENTATION_APPROVED'].includes(e.event_type)
      && Array.isArray(e.payload.task_ids) && e.payload.task_ids.includes(task.task_id)));
}

function dispatched(file: FileData, task: Ticket) {
  return file.draft?.stage === 'ACTIVE' || !!task.planning?.decision || !!orderRecord(file, task);
}

export function planStage(file: FileData) {
  return file.draft?.stage ?? file.events.find(e => e.event_type.startsWith('PLANNING_') && e.payload.stage)?.payload.stage;
}

const unknown: Stage = { label: '状态未核实', tone: 'unknown' };
export function ticketStage(file: FileData, task: Ticket, stale = false): Stage {
  if (stale) return unknown;
  const run = task.currentRun;
  if (run?.provider === 'fake') return { label: '模拟执行', tone: 'idle' };
  if (accepted(task)) return { label: '复核通过', tone: 'pass' };
  if (task.status === 'DONE') return { label: '复核待核实', tone: 'unknown' };
  if (task.status === 'CANCELLED' || (run?.status === 'CANCELLED' && task.order?.phase !== 'DISPATCHED')) return { label: '已取消', tone: 'idle' };
  if (task.order?.hold) return { label: '暂停执行', tone: 'wait' };
  switch (task.order?.phase) {
    case 'EXPIRED': return { label: '租约已到期', tone: 'wait' };
    case 'REWORK_REQUESTED': return { label: '要求整改', tone: 'wait' };
    case 'RETURNED': return { label: '已退回待领取', tone: 'wait' };
    case 'SUBMITTED': return { label: '待独立复核', tone: 'wait' };
    case 'DEPENDENCY': return { label: '等待前置', tone: 'wait' };
    case 'DISPATCHED': return { label: '待领取', tone: 'wait' };
    case 'CLAIMED': return claimOf(file, run) && run?.status === 'RUNNING' ? { label: '已领取', tone: 'taken' } : unknown;
    case 'RUNNING':
      return claimOf(file, run) && run?.status === 'RUNNING' ? { label: '执行中', tone: 'taken' } : unknown;
  }
  if (run?.status === 'FAILED') return { label: '执行失败', tone: 'wait' };
  if (task.status === 'BLOCKED' || run?.status === 'SUSPENDED') return { label: '已阻塞', tone: 'wait' };
  if (task.status === 'UNVERIFIED') return { label: '待复核', tone: 'wait' };
  if (claimOf(file, run)) return { label: '已领取', tone: 'taken' };
  if (run || task.status === 'IN_PROGRESS') return { label: '领取待核实', tone: 'unknown' };
  if (dependencies(file, task).some(d => !d.done)) return { label: '等待前置', tone: 'wait' };
  if (dispatched(file, task)) return { label: '待领取', tone: 'wait' };
  return { label: taskState(task.status), tone: 'idle' };
}

export function projectStage(file: FileData, stale: boolean): Stage {
  if (stale) return unknown;
  const { project, draft } = file;
  const tasks = file.tasks.filter(t => !t.archived);
  if (draft?.revoked) return { label: '已撤销', tone: 'idle' };
  if (['PAUSED', 'CANCELLED', 'COMPLETED'].includes(project.status)) return { label: taskState(project.status), tone: 'idle' };
  if (draft?.stage === 'CHANGE_APPROVAL') return { label: '增权待确认', tone: 'wait' };
  const execution = draft?.board?.execution;
  if (execution?.status === 'RESERVED') return { label: '等待执行回执', tone: 'wait' };
  if (execution?.status === 'RECONCILE') return { label: '异常回执待核对', tone: 'wait' };
  if (execution?.blocked) return { label: '执行预算不足', tone: 'wait' };
  if (draft?.reason === 'NATIVE_DISCONNECTED') return { label: '原生会话已断开', tone: 'wait' };
  if (tasks.length) {
    const states = tasks.map(t => ticketStage(file, t));
    const active = states.find(s => s.tone === 'taken');
    if (states.some(s => s.tone === 'unknown')) return unknown;
    if (active) return active;
    const exception = states.find(s => s.label === '模拟执行' ||
      (s.tone === 'wait' && !['待领取', '等待前置'].includes(s.label)));
    if (exception) return exception;
    if (states.every(s => s.tone === 'pass')) return { label: '工单复核通过', tone: 'pass' };
    if (states.some(s => s.tone === 'pass')) return states.some(s => s.label === '待领取')
      ? { label: '等待后续领取', tone: 'wait' } : { label: '已有复核记录', tone: 'idle' };
    if (states.every(s => s.label === '已取消')) return { label: '工单已取消', tone: 'idle' };
    if (tasks.some(t => dispatched(file, t))) return { label: '已派单未领取', tone: 'wait' };
    return { label: '已有任务 · 派单待核实', tone: 'idle' };
  }
  if (draft?.stage === 'ACTIVE') return unknown;
  const plan = planStage(file);
  if (draft?.approval || ['REVIEW_PLAN', 'APPROVED', 'AWAITING_APPROVAL'].includes(String(plan)))
    return { label: '已规划未派单', tone: 'wait' };
  if (plan === 'SCOPING' || (!plan && project.status === 'DRAFT'))
    return { label: '已建号无规划', tone: 'idle' };
  return { label: plan ? '规划中' : taskState(project.status), tone: 'idle' };
}

export function defaultTicket(file: FileData) {
  const tasks = file.tasks.filter(t => !t.archived);
  return tasks.find(t => t.status === 'IN_PROGRESS' && claimOf(file, t.currentRun))
    ?? tasks.find(t => t.order?.phase === 'DISPATCHED')
    ?? tasks.find(t => !accepted(t) && t.status !== 'CANCELLED') ?? tasks[0];
}

export function owner(file: FileData, task: Ticket) {
  const run = task.currentRun;
  return (claimOf(file, run) && agentLabel(run?.host_identity?.agent_id))
    || (task.order && file.draft?.board?.roles[task.order.receiver])
    || file.nodes.find(n => n.node_id === task.node_id)?.title || '未指定';
}

export function assignment(file: FileData, seat: Seat) {
  const tasks = file.tasks.filter(t => t.node_id === seat.node_id);
  return defaultTicket({ ...file, tasks });
}

export function lead(file: FileData) {
  return file.nodes.find(n => n.runtime_profile === 'project_manager');
}

export function managers(file: FileData) {
  return file.nodes.filter(n => n.runtime_profile === 'project_manager');
}

export function isWorker(node: Seat) {
  return ['workflow_worker', 'explore_worker'].includes(node.runtime_profile);
}

export function registration(file: FileData) {
  const record = file.project.registered;
  return record && !file.events.some(e => e.event_type === 'ENGINEERING_REGISTERED') ? null : record;
}

export function registeredRoles(record: EngineeringRegistration) {
  return [record.rootLabel ? '根协调者 · ' + record.rootLabel : '根协调者', '二级负责人',
    ...Array.from({length:record.workers}, (_, i) => record.workers === 1 ? '三级 Worker' : '三级 Worker ' + (i + 1)),
    '独立复核', ...record.experts.map(role => '专家 · ' + role)];
}

export function draftOpening(file: FileData) {
  return file.events.find(e => e.event_type === 'LOCAL_DRAFT_OPENED');
}

const planningNames: Record<string, string> = {
  BASELINE: '基准预审', EXPLORE: '方案探索', ASSESS: '方案评估', TRIAGE: '会诊判断',
  FIRST: '专家首稿', DEBATE: '专家交叉复核', PROPOSE: '方案起草', REVIEW_PLAN: '方案复核',
};

export function planningName(kind: unknown) {
  if (typeof kind === 'string' && Object.hasOwn(planningNames, kind)) return planningNames[kind];
}

export function planningStep(e: EventRecord) {
  if (e.event_type === 'PLANNING_SETTLED' && e.payload.outcome === 'ACCEPTED') return planningName(e.payload.kind);
}

export function nativeStatus({status}: NonNullable<Draft['native']>) {
  const labels: Record<string, string> = {
    BUSY: '原生通道忙 · 显示最近记录', PROFILE_READY: '独立登录已就绪，等待原对话发起规划',
    SIGN_IN_FAILED: '原生团队登录或连接失败', SIGN_IN: '原生团队等待登录',
    SIGN_IN_BROWSER: '等待本人在正式工作台完成登录', CONNECTING: '正在核对本机原生角色',
    CONNECTED: '原生团队已连接', DISCONNECTED: '原生团队已断开', BLOCKED: '原生团队连接受阻',
    READY: '原生团队待确认接续', NEEDS_SCOPE: '原生团队等待规划范围',
    RESUME_READY: '规划接续待本人核对', ORDERS_READY: '原工单接续待本人核对',
  };
  return Object.hasOwn(labels, status) ? labels[status] : '原生团队连接状态未核实';
}

export function pending(file: FileData) {
  return file.decisions.filter(d => d.status === 'PENDING');
}

export function concerns(d: Decision, task: Ticket) {
  const affected = d.requested_action.affected_tasks;
  return task.runs.some(r => r.attempt_id === d.attempt_id)
    || (Array.isArray(affected) && affected.includes(task.task_id));
}

export function pendingHandover({draft, project}: FileData) {
  const team = draft?.native;
  if (!draft || draft.revoked || !team?.resuming || ['CANCELLED', 'COMPLETED'].includes(project.status)) return;
  if (draft.stage === 'ACTIVE' && team.status === 'ORDERS_READY') {
    return team.correction ? '原单纠错与接续待本人核对' : nativeStatus(team);
  }
  if (draft.stage === 'REVIEW_PLAN' && team.status === 'RESUME_READY') return nativeStatus(team);
}

export function scopePending(file: FileData) {
  const draft = file.draft;
  return !!draft && !draft.revoked && (!!pendingHandover(file) || !!draft.approval || !!draft.objections?.some(o =>
    o.issue === 'CEO' || (o.issue === 'TEST' && draft.stage === 'PROPOSE')));
}

export function pendingMessages(file: FileData) {
  return file.draft?.board?.messages.filter(m =>
    (m.target === 'OWNER' && ['RECORDED','DELIVERED'].includes(m.status)) ||
    (m.sender === 'OWNER' && m.status === 'ANSWERED')).length ?? 0;
}

export function eventTitle(e: EventRecord) {
  const step = planningStep(e);
  if (step) return step + '结果已记录';
  if (e.event_type === 'WORKBENCH_UPDATED') {
    const operations: Record<string, string> = {
      ask: '问题已记录', ack: '已确认收到', answer: '已答复', close: '问答已闭环', start: '执行者已开始',
      request_claim: '已提醒本人领单', return_order: '机主要求整改',
    };
    if (operations[String(e.payload.operation)]) return operations[String(e.payload.operation)];
  }
  const labels: Record<string, string> = {
    GOAL_CREATED: '项目目标已登记', PROJECT_CHANNEL_NOTE_RECORDED: '项目记录已更新',
    ENGINEERING_REGISTERED: '工程项目登记', WORKBENCH_UPDATED: '工作台记录已更新',
    LOCAL_DRAFT_OPENED: '本地草案已登记', PLANNING_AUTHORIZED: '规划已授权',
    PLANNING_APPROVED: '实施范围获批', PLANNING_ACTIVATED: '按方案派单',
    PLANNING_RETURNED: '方案退回', PLANNING_SETTLED: '规划结果已记录', PLANNING_RESERVED: '规划已登记',
  };
  return labels[e.event_type] || eventName(e.event_type);
}

export function stamp(iso?: string, timeOnly = false) {
  if (!iso || !Number.isFinite(Date.parse(iso))) return '时间未上报';
  const date = new Date(iso);
  return (timeOnly ? '' : date.toLocaleDateString('zh-CN') + ' ') +
    date.toLocaleTimeString('zh-CN', { hour12: false });
}

export function number(index: number) { return String(index + 1).padStart(2, '0'); }
