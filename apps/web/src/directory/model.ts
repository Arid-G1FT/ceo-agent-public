import type { Draft } from '../Engineering';
import { api, type Decision, type Project, type Task } from '../api';
import type { NodeRecord } from '../ResponsibilityMap';

export const directoryPath = '/workspace/directory';
export type DestinationKind = 'role' | 'message' | 'order' | 'approval' | 'decision' | 'asset' | 'node' | 'task';
export type Focus = { kind: string; project: string; id: string; round: string };
export function readFocus(p: URLSearchParams): Focus | undefined {
  if (!p.has('focus')) return;
  const fields = ['focus', 'project', 'id', 'round'];
  if (fields.some(k => p.getAll(k).length > 1)) return { kind: '', project: '', id: '', round: '' };
  return {kind: p.get('focus') || '', project: p.get('project') || '', id: p.get('id') || '', round: p.get('round') || ''};
}
export function href(project: string, kind: DestinationKind, id: string, round = '') {
  const path = { asset: '/delivery', node: '/workspace/organization', task: '/briefing' };
  const destination = kind === 'asset' || kind === 'node' || kind === 'task' ? path[kind] : '/decisions';
  return destination + '?' + new URLSearchParams({ project, focus:kind, id, round });
}

export function ordinaryHost(project: Project) {
  return project.metadata?.execution_mode === 'host' && !Object.hasOwn(project.metadata, 'engineering');
}

export function ordinaryRound(project: Project) {
  if (!ordinaryHost(project) || !['ACTIVE', 'PAUSED'].includes(project.status)) return;
  const { kickoff_report } = project.metadata as { kickoff_report?: unknown };
  if (!kickoff_report || typeof kickoff_report !== 'object' || !('revision' in kickoff_report)) return;
  const revision = kickoff_report.revision;
  if (typeof revision === 'string' && /^[0-9a-f]{64}$/.test(revision)) return revision;
}

export type OrdinaryRole = NodeRecord & { project_id: string; title: string; runtime_profile?: string };
const openNodeStatuses = new Set(['PENDING', 'ACTIVE']);
const openTaskStatuses = new Set(['PENDING', 'READY', 'IN_PROGRESS', 'BLOCKED', 'UNVERIFIED']);
const nodeStatuses = new Set([...openNodeStatuses, 'COMPLETED', 'CANCELLED']);
const taskStatuses = new Set([...openTaskStatuses, 'DONE', 'CANCELLED']);

export const openOrdinaryRole = (node: Pick<NodeRecord, 'status'>) => openNodeStatuses.has(node.status);
export const openOrdinaryTask = (task: Pick<Task, 'status'>) => openTaskStatuses.has(task.status);

async function readScoped<T extends { project_id: string; title: string; status: string }, K extends keyof T>(
  project: string, resource: string, field: K, statuses: ReadonlySet<string>, signal: AbortSignal,
) {
  const body = await api<T[] | { items: T[] }>(`/api/v1/projects/${encodeURIComponent(project)}/${resource}`, {
    signal, cache: 'no-store',
  });
  const rows = Array.isArray(body) ? body : body?.items;
  const ids = new Set<string>();
  if (!Array.isArray(rows) || rows.some(row => {
    const id = row?.[field];
    if (typeof id !== 'string' || !id || ids.has(id) || row.project_id !== project
        || typeof row.title !== 'string' || !row.title.trim() || !statuses.has(row.status)) return true;
    ids.add(id);
    return false;
  })) throw new Error('无法核对原项目中的记录');
  return rows;
}

export function readOrdinaryRoles(project: string, signal: AbortSignal) {
  return readScoped<OrdinaryRole, 'node_id'>(project, 'responsibilities', 'node_id', nodeStatuses, signal);
}

export function readOrdinaryTasks(project: string, signal: AbortSignal) {
  return readScoped<Task, 'task_id'>(project, 'tasks', 'task_id', taskStatuses, signal);
}

export const ordinaryReadOptions = {
  refetchOnMount: 'always', refetchOnWindowFocus: 'always', refetchOnReconnect: 'always',
  refetchInterval: 10000, staleTime: 0, retry: false, networkMode: 'always',
} as const;

export function token(d: Draft) {
  return JSON.stringify([d.iteration?.id ?? null, d.receipt?.digest ?? d.version]);
}
export function needsOwner(m: {target:string;sender:string;status:string}) {
  return (m.target === 'OWNER' && ['RECORDED','DELIVERED'].includes(m.status)) ||
    (m.sender === 'OWNER' && m.status === 'ANSWERED');
}
export function pendingDecision(d: Decision, project: string) {
  return d.project_id === project && d.status === 'PENDING' && (!d.expires_at || Date.parse(d.expires_at) > Date.now());
}
export function validBoard(d: Draft, project: string) {
  const b=d?.board;
  const trail=b?.receipt_trail;
  if (trail && (trail.schema!==1 || trail.project_id!==project || trail.iteration_id!==(d.iteration?.id ?? null) || trail.approval?.status==='CONFLICT')) return false;
  return d?.project_id===project && Number.isSafeInteger(d.version) && typeof d.revoked==='boolean' &&
    !!b && !!b.roles && typeof b.roles==='object' && !Array.isArray(b.roles) && Object.values(b.roles).every(s=>typeof s==='string') &&
    typeof b.project_status==='string' && Array.isArray(b.messages) && b.messages.every(m=>!!m && !!m.id && typeof m.sender==='string' && typeof m.target==='string' && !!m.status) &&
    Array.isArray(b.orders) && b.orders.every(o=>!!o && !!o.task_id && typeof o.receiver==='string' && typeof o.phase==='string' && Array.isArray(o.deliveries)) && Array.isArray(b.requests);
}
// A historical pass can outlive a scope change or edits to the reviewed material.
export function currentReview(d: Draft, o: NonNullable<Draft['board']>['orders'][number]) {
  const board=d.board, trail=board?.receipt_trail;
  if (d.revoked!==false || !board || o.phase!=='DONE' || !o.attempt_id || !o.deliveries[0]
      || !o.review_id || !/^[a-z0-9_-]+$/i.test(o.review_id)
      || trail?.schema!==1 || trail.project_id!==d.project_id || trail.iteration_id!==(d.iteration?.id ?? null)
      || trail.approval?.status!=='RECORDED' || !Array.isArray(trail.orders)
      || board.orders.filter(row=>row.task_id===o.task_id).length!==1) return false;
  const rows=trail.orders.filter(row=>row.task_id===o.task_id);
  if (rows.length!==1 || rows[0].attempt_id!==o.attempt_id) return false;
  const steps=rows[0].steps;
  const matches=(stage:string,ref:string) => steps?.[stage]?.status==='RECORDED' && steps[stage].ref===ref;
  return matches('dispatch',o.task_id) && matches('claim',o.attempt_id) &&
    matches('submission',o.deliveries[0]) && matches('independent_review',o.review_id) &&
    steps.independent_review.reason==='INDEPENDENT_PASS';
}
// Only the current A receipt for this exact order/attempt is a delivery proof.
export function assetProof(d: Draft, id: string, aid?: string) {
  if (!d.board || !validBoard(d,d.project_id) || d.revoked || !/^[a-z0-9_-]+$/i.test(id)) return;
  const b=d.board, trail=b.receipt_trail;
  if (trail?.approval?.status!=='RECORDED' || !Array.isArray(trail.orders)) return;
  for (const o of b.orders) {
    if (!o.attempt_id || (aid && o.attempt_id!==aid) || !o.deliveries.includes(id)) continue;
    const rows=trail.orders.filter(row=>row.task_id===o.task_id && row.attempt_id===o.attempt_id);
    if (rows.length!==1) continue;
    const steps=rows[0].steps;
    if (steps?.dispatch?.status!=='RECORDED' || steps.dispatch.ref!==o.task_id ||
        steps.claim?.status!=='RECORDED' || steps.claim.ref!==o.attempt_id ||
        steps.submission?.status!=='RECORDED' || !o.deliveries.includes(steps.submission.ref||'')) continue;
    return {task:o.task_id,attempt:o.attempt_id,
      reviewed:!!o.review_id && steps.independent_review?.status==='RECORDED' && steps.independent_review.ref===o.review_id};
  }
}
export function available(d: Draft, f: Focus) {
  if (!validBoard(d,f.project) || d.revoked || !f.id || f.round !== token(d)) return false;
  const b=d.board!;
  if (f.kind==='asset') return !!assetProof(d,f.id);
  if (f.kind==='role') return b.project_status!=='COMPLETED' && f.id!=='OWNER' && Object.prototype.hasOwnProperty.call(b.roles,f.id);
  if (f.kind==='message') return b.messages.some(m=>m.id===f.id && needsOwner(m));
  if (f.kind==='approval') return d.approval?.digest===f.id && b.project_status!=='COMPLETED';
  if (f.kind==='order') return b.orders.some(o=>o.task_id===f.id && !['CANCELLED','DONE'].includes(o.phase));
  return false;
}
