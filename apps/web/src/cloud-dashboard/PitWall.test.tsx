// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, within } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
import PitWall from './PitWall';

afterEach(cleanup);

const task = {
  task_id: 'task-b', title: '核对原始工件', status: 'BLOCKED', owner: '负责人乙',
  dependencies: ['task-a'], wait_reason: '等待原始记录',
  attempts: [{ attempt_id: 'attempt-b', status: 'SUBMITTED', review_status: 'REJECTED',
    evidence_ids: ['evidence-b'], artifact_ids: ['artifact-b'] }],
};
const props = {
  tasks: [{ ...task, task_id: 'task-a', title: '收集依据', attempts: [] }, task],
  progress: { total: 2, accepted: 0, percent: 0 }, selectedId: 'task-b',
  events: [{ cursor: 5, event_type: 'EVIDENCE_ATTACHED', event_id: 'ev-5', task_id: 'task-b', created_at: '2026-11-01T08:10:00Z' }],
  onSelect: vi.fn(), onInspect: vi.fn(), onTrack: vi.fn(), onDecisions: vi.fn(), onEvents: vi.fn(),
};

it('binds tower selection, MFD tabs and destinations to the projected records', () => {
  render(<PitWall {...props} />);
  const tower = screen.getByRole('region', { name: '任务计时塔' });
  fireEvent.click(within(tower).getByRole('button', { name: /收集依据/, pressed: false }));
  expect(props.onSelect).toHaveBeenCalledWith('task-a');
  fireEvent.click(within(tower).getByRole('button', { name: '检查任务：收集依据' }));
  expect(props.onInspect).toHaveBeenCalledWith('task-a');
  const mfd = screen.getByRole('region', { name: '工程策略台' });
  expect(within(mfd).getByText('等待原始记录')).toBeTruthy();
  expect(within(mfd).getByText('负责人乙')).toBeTruthy();
  fireEvent.click(within(mfd).getByRole('tab', { name: '证据' }));
  expect(within(mfd).getByText('evidence-b')).toBeTruthy();
  expect(within(mfd).getByText('artifact-b')).toBeTruthy();
  fireEvent.keyDown(within(mfd).getByRole('tab', { name: '证据' }), { key: 'ArrowRight' });
  expect(within(mfd).getByRole('tab', { name: '验收' }).getAttribute('aria-selected')).toBe('true');
  expect(within(mfd).getByText('attempt-b')).toBeTruthy();
  fireEvent.click(within(mfd).getByRole('button', { name: /检查器/ }));
  expect(props.onInspect).toHaveBeenCalledWith('task-b');
  fireEvent.click(screen.getByRole('button', { name: /进入项目赛道/ }));
  expect(props.onTrack).toHaveBeenCalledOnce();
  fireEvent.click(screen.getByRole('button', { name: /关联证据/ }));
  expect(props.onEvents).toHaveBeenCalledWith('ev-5');
});

it('keeps pending review distinct from a completed review record', () => {
  const pending = { ...task, wait_reason: 'REVIEW_PENDING', attempts: [{ ...task.attempts[0], review_status: 'PENDING' }] };
  render(<PitWall {...props} tasks={[pending]} />);
  expect(screen.getByText('等待评审结果')).toBeTruthy();
  fireEvent.click(screen.getByRole('tab', { name: '验收' }));
  expect(screen.getByText('尚无评审结果')).toBeTruthy();
  expect(screen.queryByText('attempt-b')).toBeNull();
});

it('reserves the acceptance colour for the explicit backend verdict and shows reported timestamps', () => {
  const unverified = { ...task, status: 'ACCEPTED', accepted: false, updated_at: '2026-11-01T08:10:00Z' };
  const { rerender } = render(<PitWall {...props} tasks={[unverified]} />);
  const tower = screen.getByRole('region', { name: '任务计时塔' });
  expect(tower.querySelector('.pw-accepted')).toBeNull();
  expect(tower.querySelector('time')?.dateTime).toBe(unverified.updated_at);
  rerender(<PitWall {...props} tasks={[{ ...unverified, accepted: true }]} />);
  expect(tower.querySelector('.pw-accepted')?.textContent).toContain('已验收');
});

it('shows empty projections without manufacturing progress or approvals', () => {
  render(<PitWall {...props} tasks={[]} events={[]} selectedId={null} progress={{ total: 0, accepted: 0, percent: null }} />);
  expect(screen.getByText('暂无任务')).toBeTruthy();
  expect(screen.getByText('当前无新事件')).toBeTruthy();
  expect(screen.queryByText(/0%/)).toBeNull();
  const approve = screen.getByRole('button', { name: '批准交付' }) as HTMLButtonElement;
  expect(approve.disabled).toBe(true);
  expect(document.getElementById(approve.getAttribute('aria-describedby')!)?.textContent).toContain('工作台仅可查看任务评审');
});

it('reads the selected task criteria, review identifier, reviewer and independent verdict', () => {
  const reviewed = { ...task, acceptance_criteria: ['哈希可追溯'], attempts: [{ ...task.attempts[0],
    review_id: 'review-b', reviewer_type: 'HOST_INDEPENDENT', review_status: 'AI_REVIEWED', approved: false }] };
  render(<PitWall {...props} tasks={[reviewed]} />);
  const mfd = screen.getByRole('region', { name: '工程策略台' });
  fireEvent.click(within(mfd).getByRole('tab', { name: '验收' }));
  for (const value of ['哈希可追溯', 'review-b', '独立宿主评审', '未批准', '未经人工抽验']) {
    expect(within(mfd).getByText(value)).toBeTruthy();
  }
});

it('shows only artifacts referenced by the selected attempt and leaves delivery approval read-only', () => {
  const artifact = { artifact_id: 'artifact-b', name: '核对清单', sha256: 'b'.repeat(64), review_status: 'UNVERIFIED', evidence_ids: ['evidence-b'] };
  render(<PitWall {...props} artifacts={[artifact, { ...artifact, artifact_id: 'another', name: '其他任务文件' }]} />);
  const mfd = screen.getByRole('region', { name: '工程策略台' });
  fireEvent.click(within(mfd).getByRole('tab', { name: '证据' }));
  fireEvent.click(within(mfd).getByText('核对清单'));
  expect(within(mfd).getByText(artifact.sha256)).toBeTruthy();
  expect(within(mfd).getByText('未验证')).toBeTruthy();
  expect(within(mfd).queryByText('其他任务文件')).toBeNull();
  const approve = within(mfd).getByRole('button', { name: '批准交付' }) as HTMLButtonElement;
  expect(approve.disabled).toBe(true);
  fireEvent.click(approve);
  expect(props.onDecisions).not.toHaveBeenCalled();
  fireEvent.click(within(mfd).getByRole('button', { name: /前往决策中心/ }));
  expect(props.onDecisions).toHaveBeenCalledOnce();
});
