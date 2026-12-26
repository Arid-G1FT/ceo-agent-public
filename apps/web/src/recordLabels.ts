const stateLabels: Record<string, string> = {
  DRAFT: '草稿', PLANNING: '规划中', ACTIVE: '进行中', PAUSED: '已暂停', PENDING: '等待中',
  READY: '就绪', IN_PROGRESS: '进行中', RUNNING: '执行中', DONE: '已完成', APPROVED: '已批准',
  COMPLETED: '已完成', REJECTED: '已退回', SUBMITTED: '已提交', SUSPENDED: '已挂起', FAILED: '失败',
  BLOCKED: '阻塞', UNVERIFIED: '未验证', CANCELLED: '已取消', AI_REVIEWED: 'AI 已评审',
  EXPIRED: '已过期', PASSED: '通过', NEEDS_CHANGES: '需返修',
};

export function taskState(value: string) { return stateLabels[value] || value; }

export function reviewerLabel(value: string) {
  const labels: Record<string, string> = { HOST_INDEPENDENT: '独立宿主评审', SYSTEM: '系统评审', HUMAN: '人工评审' };
  return labels[value] || value;
}

const eventLabels: Record<string, string> = {
  HOST_PLAN_VALIDATED: '冻结开工报告', HOST_ATTEMPT_CLAIMED: '领取执行任务',
  HOST_HEARTBEAT_OBSERVED: '收到执行心跳', HOST_RESULT_SUBMITTED: '提交执行结果',
  HOST_REVIEW_SUBMITTED: '提交独立评审', HOST_CANCEL_REQUESTED: '请求取消执行',
  DECISION_REQUESTED: '发起待决策', DECISION_APPROVED: '决策已批准', DECISION_REJECTED: '决策已拒绝',
  ARTIFACT_CREATED: '生成产物', EVIDENCE_ATTACHED: '关联证据', TASK_DONE: '任务完成',
  PROJECT_CREATED: '创建项目', PROJECT_PAUSED: '项目已暂停', PROJECT_RESUMED: '项目已恢复',
  PROJECT_COMPLETED: '项目完成', DEERFLOW_RUN_STATE: '更新执行状态', DEERFLOW_RUN_EVENT: '收到执行事件',
  TASK_CREATED: '创建任务', TASK_UNVERIFIED: '任务待验证', REVIEW_SUBMITTED: '提交评审',
  ATTEMPT_STARTED: '开始执行', ATTEMPT_COMPLETED: '完成执行', ATTEMPT_FAILED: '执行失败',
  ATTEMPT_SUSPENDED: '挂起执行', ATTEMPT_RESUMED: '恢复执行',
};
export function eventName(value: string) { return eventLabels[value] || value; }

export function assetTitle(name: string, work?: string, number?: number) {
  const opaqueName = /^(?:[a-z]\d+\.jsonl?|(?:(?:artifact[-_])?[a-f0-9]{12,}|[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12})\.[a-z0-9]+)$/i;
  return opaqueName.test(name) ? (work ? `${work}的交付文件` : number ? `交付文件 ${number}` : '交付文件') : name;
}
