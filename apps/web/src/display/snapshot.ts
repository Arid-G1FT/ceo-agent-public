import { accepted, agentLabel, claimOf, ticketStage, type FileData } from '../office/records';
import { eventName } from '../recordLabels';

export type DisplayState = 'fresh' | 'stale' | 'denied' | 'empty' | 'loading';
type WorkPhase = 'CLAIMED' | 'RUNNING';
export type DisplayTask = { id: string; title: string; status: string; active: boolean; accepted: boolean; review?: string; node?: string; workPhase?: WorkPhase };
export type DisplayAgent = { id: string; title: string; profile: string; parent?: string | null; active: boolean; status: string; tasks: DisplayTask[]; workPhase?: WorkPhase };
export type DisplayEvent = { id: string; type: string; time: string; title: string; at: string; node?: string };
export type DisplaySnapshot = {
  state: DisplayState; project: string; checked: string | null;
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
  const taskByAttempt = new Map(visible.flatMap(t => t.runs.map(r => [r.attempt_id, t] as const)));
  const byTask = new Map(visible.map(t => [t.task_id, t]));
  const dedup = new Map(file.events.map(e => [e.event_id, e]));
  const events = [...dedup.values()].slice(0,100).map(e => {
    const task=byTask.get(String(e.payload.task_id)) || taskByAttempt.get(String(e.payload.attempt_id));
    return ({
    id: e.event_id, type: clean(eventName(e.event_type)), at: e.created_at, time: date(e.created_at),
    title: clean(task?.title || eventName(e.event_type)), node: task?.node_id,
    });
  });
  const m = file.draft?.staffing?.measured;
  const usage = m?.verified === true && integer(m.measured_calls) && m.measured_calls > 0
    && integer(m.native_calls) && m.native_calls >= m.measured_calls && integer(m.input_tokens)
    ? {input:m.input_tokens, coverage:m.measured_calls+'/'+m.native_calls} : null;
  const total = tasks.length, active = tasks.filter(t=>t.active).length, done = tasks.filter(t=>t.accepted).length;
  return { state:'fresh', project:clean(file.project.title), checked:file.checked, agents, tasks, events,
    counts:{total,nodes:agents.length,active,accepted:done,waiting:total-active-done}, usage };
}
