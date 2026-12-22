import type { Draft } from '../Engineering';
import type { Decision } from '../api';

export const directoryPath = '/workspace/directory';
export type DestinationKind = 'role' | 'message' | 'order' | 'approval' | 'decision' | 'asset';
export type Focus = { kind: string; project: string; id: string; round: string };
export function readFocus(p: URLSearchParams): Focus | undefined {
  if (!p.has('focus')) return;
  const fields = ['focus', 'project', 'id', 'round'];
  if (fields.some(k => p.getAll(k).length > 1)) return { kind: '', project: '', id: '', round: '' };
  return {kind: p.get('focus') || '', project: p.get('project') || '', id: p.get('id') || '', round: p.get('round') || ''};
}
export function href(project: string, kind: DestinationKind, id: string, round = '') {
  return (kind === 'asset' ? '/delivery?' : '/decisions?') + new URLSearchParams({ project, focus:kind, id, round });
}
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
  const trail=(b as (typeof b & {receipt_trail?:{schema:number;project_id:string;iteration_id:string|null;approval?:{status:string}}}))?.receipt_trail;
  if (trail && (trail.schema!==1 || trail.project_id!==project || trail.iteration_id!==(d.iteration?.id ?? null) || trail.approval?.status==='CONFLICT')) return false;
  return d?.project_id===project && Number.isSafeInteger(d.version) && typeof d.revoked==='boolean' &&
    !!b && !!b.roles && typeof b.roles==='object' && !Array.isArray(b.roles) && Object.values(b.roles).every(s=>typeof s==='string') &&
    typeof b.project_status==='string' && Array.isArray(b.messages) && b.messages.every(m=>!!m && !!m.id && typeof m.sender==='string' && typeof m.target==='string' && !!m.status) &&
    Array.isArray(b.orders) && b.orders.every(o=>!!o && !!o.task_id && typeof o.receiver==='string' && typeof o.phase==='string' && Array.isArray(o.deliveries)) && Array.isArray(b.requests);
}
export function available(d: Draft, f: Focus) {
  if (!validBoard(d,f.project) || d.revoked || !f.id || f.round !== token(d)) return false;
  const b=d.board!;
  if (f.kind==='asset') return b.orders.some(o=>!!o.attempt_id && o.deliveries.includes(f.id));
  if (f.kind==='role') return b.project_status!=='COMPLETED' && f.id!=='OWNER' && Object.prototype.hasOwnProperty.call(b.roles,f.id);
  if (f.kind==='message') return b.messages.some(m=>m.id===f.id && needsOwner(m));
  if (f.kind==='approval') return d.approval?.digest===f.id && b.project_status!=='COMPLETED';
  if (f.kind==='order') return b.orders.some(o=>o.task_id===f.id && !['CANCELLED','DONE'].includes(o.phase));
  return false;
}
