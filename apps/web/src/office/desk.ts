import { createContext, useContext } from 'react';
import type { OfficeProject, FileData, Seat, Stage, Ticket } from './records';
import { accepted, claimOf, concerns, dependencies, draftOpening, nativeStatus, owner, pending,
  planStage, registration, ticketStage } from './records';
import { steps } from '../Engineering';

export type Panel = 'ticket' | 'person' | 'proof' | 'queue' | 'history' | 'scope' | 'brief';
export type Page = 'home' | 'project' | 'team';
export type Selection = {
  panel?: Panel; task?: string; seat?: string; proof?: string;
};
export type Desk = {
  file: FileData; projects: OfficeProject[]; task?: Ticket; selection: Selection; page: Page;
  stale: boolean; stage: Stage; refreshing: boolean;
  pick: (id: string, focus?: Selection) => void;
  visit: (page: Page, focus?: Selection) => void;
  focus: (selection: Selection) => void;
  refresh: () => Promise<void>;
};

export const DeskContext = createContext<Desk | null>(null);
export function useDesk() { return useContext(DeskContext)!; }

export function seatIndex(file: FileData, node?: Seat) {
  if (node?.runtime_profile === 'router') return 0;
  const seats = file.nodes.filter(n => n.runtime_profile !== 'router');
  return node ? Math.max(0, seats.indexOf(node)) + 1 : 1;
}

export function explain(file: FileData, task: Ticket, stale: boolean) {
  const run = task.currentRun;
  const claim = claimOf(file, run);
  const deps = dependencies(file, task).filter(d => !d.done);
  const stage = ticketStage(file, task, stale);
  const person = owner(file, task);
  if (stale) return ['这次刷新失败，以下仅保留上次记录。', '请重新核实 Kernel 状态。'];
  if (file.draft?.revoked) return ['项目授权已撤销。', '机主核对授权后再决定。'];
  if (file.project.status === 'PAUSED') return ['项目已暂停。', '机主核对暂停原因。'];
  if (file.draft?.reason) return [reasonText(file.draft.reason), '负责人核对项目限制。'];
  if (stage.tone === 'unknown') return ['当前执行缺少匹配的回执。', '项目负责人核对执行编号和来源。'];
  if (accepted(task)) return ['本次交付有通过记录。', file.project.status === 'COMPLETED'
    ? '项目已完成，可查阅交付物和评审记录。' : '项目负责人核对下游依赖。'];
  if (task.status === 'CANCELLED' || run?.status === 'CANCELLED') return ['该工单已取消。', '无需继续执行。'];
  const order = task.order;
  if (order?.hold) return ['暂停执行，复议 ' + order.hold, '负责人先处理复议。'];
  const ledger = file.draft?.board?.execution;
  if (ledger?.status === 'RESERVED') return ['项目已预留 ' + ledger.reserved + ' tokens，等待执行回执。', '等待宿主记录终态，禁止重发。'];
  if (ledger?.status === 'RECONCILE') return ['项目有异常回执或写入中断。', '负责人核对回执与文件，禁止重发。'];
  if (ledger?.blocked) return ['项目执行预算不足。', '机主核对执行预算与用量，禁止重发。'];
  if (order?.phase === 'EXPIRED') return ['当前领取租约已到期，禁止继续执行。', '负责人核对宿主租约和后续派发。'];
  if (order?.phase === 'REWORK_REQUESTED') return ['机主已要求整改，保留原交付。', '独立复核席核对原件并退回。'];
  if (order?.phase === 'RETURNED') return ['独立复核已退回，上一轮领取已结束。', person + ' 在宿主重新领取。'];
  if (order?.questions) return ['还有 ' + order.questions + ' 条工单问题未闭环。', '收件人答复后由提问人确认闭环。'];
  if (order?.phase === 'SUBMITTED') return ['交付已提交，等待独立复核。', '独立复核席检查原件和证据。'];
  if (order?.phase === 'CLAIMED') return ['已核对领取回执，尚未收到开始记录。', person + ' 在宿主确认开始。'];
  if (order?.phase === 'RUNNING') return ['宿主已记录开始，尚无交付回执。', person + ' 提交交付物和证据。'];
  const decision = pending(file).find(d => concerns(d, task));
  if (decision) return [decision.reason || String(decision.requested_action.reason || '有待确认的决策。'), '机主核对待办与影响范围。'];
  if (deps.length) return ['等待' + deps.map(d => '「' + d.name + '」').join('、') + '的验收回执。', '上游负责人先完成交付与复核。'];
  if (task.wait_reason || task.status === 'BLOCKED' || run?.status === 'SUSPENDED')
    return [task.wait_reason || '阻塞原因未上报。', '负责人核对阻塞，等待解除。'];
  if (run?.status === 'FAILED') return ['本次执行失败。', '负责人核对执行记录后处理。'];
  if (run?.review?.conclusion === 'UNVERIFIED' || run?.review?.status === 'REJECTED')
    return ['复核未通过。', '负责人核对评审意见。'];
  if (task.status === 'UNVERIFIED') return ['交付尚未完成验证。', '独立复核席核对证据。'];
  if (claim) return ['已收到领取回执，未收到阻塞说明。', person + ' 提交交付物和证据。'];
  if (stage.label === '待领取') return ['已派单，未收到领取回执。', (person === '未指定' ? '负责人核对接收席位' : person + ' 在宿主领取') + '。'];
  return ['现有记录未提供更多进展。', '请负责人核对工单。'];
}

export function reasonText(reason: string) {
  const reasons: Record<string,string> = {
    SCOPE_PENDING: '已登记，等待保存或确认规划范围。', NATIVE_DISCONNECTED: '原生会话断开，自动执行已停止。',
    EXPIRED: '授权已过期。', DISABLED: '当前实例未启用规划。', SUSPENDED: '项目已暂停。',
    NEEDS_OWNER: '等待机主处理。', SUPERSEDED: '已有更新版本。', REVOKED: '授权已撤销。',
  };
  return reasons[reason] ?? reason;
}

export function vacantLabel(file: FileData, root = false) {
  const registered = registration(file);
  if (registered) return root && registered.rootLabel ? '原登记 ' + registered.rootLabel : '建项已登记';
  if (draftOpening(file)) return root ? '草案规划' : '草案不设此席';
  return '暂无责任席位';
}

export function emptyReason(file: FileData) {
  if (file.draft?.revoked) return '授权已撤销，禁止继续执行。';
  if (file.draft?.stage === 'SCOPING' && file.draft.native
      && (!file.draft.reason || file.draft.reason === 'SCOPE_PENDING'))
    return '规划范围待确认。' + nativeStatus(file.draft.native) + '。';
  if (file.draft?.reason) return reasonText(file.draft.reason);
  if (file.draft?.objections?.length) return '有未解决的规划异议，请查看具体条件。';
  if (file.draft?.approval) return '方案已独立复核，等待机主核对范围。尚未派单。';
  const plan = planStage(file);
  if (plan === 'PROPOSE' && draftOpening(file)) return '已进入方案起草阶段，尚未派单。';
  if (steps[String(plan)]) return steps[String(plan)];
  if (plan === 'AWAITING_APPROVAL') return '方案等待确认。当前实例未提供可核验的提案，无法在此确认或退回。';
  if (plan === 'APPROVED') return '已有审批记录，尚未收到派单记录。';
  if (plan === 'SCOPING' || (!plan && file.project.status === 'DRAFT')) return '项目已登记，尚无规划或工单。';
  return '当前项目没有工单。';
}
