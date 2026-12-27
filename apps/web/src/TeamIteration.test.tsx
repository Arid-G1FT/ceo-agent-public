// @vitest-environment jsdom
import { afterEach, expect, it } from 'vitest';
import { cleanup, fireEvent, render, screen, within } from '@testing-library/react';
import { TeamIteration, type Iteration } from './TeamIteration';

afterEach(cleanup);

const iteration: Iteration = {
  id: 'offline-v2', workspace: 'rounds/offline-v2', sources: { 'v1/snapshot.json': 'c'.repeat(64) },
  history: [{ id: 'first', version: 7, status: 'COMPLETED', orders: 4 }],
  branches: [
    { key: 'ui', title: '前端', manager: 'host-ui', workers: ['host-one', 'host-two'], minimum: 1, brief: '版本对照和冲突提示' },
    { key: 'data', title: '存储', manager: 'host-data', workers: ['host-three'], minimum: 1, brief: '离线存储' },
  ],
  designs: {
    '12345678-final': {
      actor: 'host-ui', role: '前端', reason: '逐项对照能保留双端草稿', response: '保留在先版本并返回冲突',
      evidence: ['brief', 'ui'], question: { challenge: '如何处理同版冲突？', condition: '双端同时提交',
        expected: '保留双方内容', test: '交换保存顺序' },
      design: { solution: '双列逐项比对', contract: '按版本号取差异', basis: '离线编辑可能冲突',
        alternative: '整页覆盖', tradeoff: '额外排序换取可追溯性', dependency: '需稳定版本号',
        risk: '并发丢失', mitigation: '保存冲突副本', validation: '双端回放核对草稿' },
    },
  },
};

const mission = { task_id: 'mission', title: '拟定界面拆分', phase: 'DONE', receiver: 'host-ui',
  kind: 'mission', waiting_for: [], directions: ['12345678-final'] };

it('counts completed orders without assuming an independent pass', () => {
  render(<TeamIteration iteration={iteration} orders={[mission]} />);
  const team=screen.getByRole('region',{name:'本轮团队'});
  expect(team.textContent).toContain('已完成 1 / 1 张工单');
  expect(team.textContent).toContain('工单已完成');
  expect(team.textContent).not.toMatch(/独立复核通过|用户已签收/);
});

it('retains the actual split author when future execution seats change', () => {
  const current = { ...iteration.branches[0], manager: 'new-ui', design_author: 'host-ui', split_author: 'prior-lead' };
  const original = { ...mission, receiver: 'prior-lead', manager: 'prior-lead' };
  render(<TeamIteration iteration={{ ...iteration, branches: [current] }} orders={[original]} />);
  const group = within(screen.getByRole('region', { name: '前端负责人' }));
  expect(group.getByText(/拟定界面拆分/)).toBeTruthy();
  expect(group.getByText(/原拆单人 prior-lead/)).toBeTruthy();
  expect(group.getByText(/当前负责人 new-ui/)).toBeTruthy();
});

it('links a replacement mission to the original specialty design without reattributing it', () => {
  const current = { ...iteration.branches[0], manager: 'new-ui', design_author: 'host-ui' };
  render(<TeamIteration iteration={{ ...iteration, branches: [current] }} orders={[{ ...mission, receiver: 'new-ui' }]} />);
  const group = within(screen.getByRole('region', { name: '前端负责人' }));
  expect(group.getByText(/原设计保留/)).toBeTruthy();
  expect(group.getByText('已采纳方案').parentElement?.textContent).toContain('双列逐项比对');
  expect(group.getByText(/拟定界面拆分/)).toBeTruthy();
  expect(group.queryByText(/未找到采纳记录/)).toBeNull();
});

const worker = { task_id: 'ui-task', title: '绘制差异表', kind: 'worker', manager: 'host-ui',
  receiver: 'host-two', phase: 'DISPATCHED', waiting_for: [], parent_task: 'mission' };

it('counts retained orders by their signed branch and slot after a seat change', () => {
  const signed = {...worker, branch:'ui', slot:2, receiver:'old-person', manager:'old-manager', phase:'DONE'};
  render(<TeamIteration iteration={iteration} orders={[signed,
    {...signed, kind:'acceptance', task_id:'gate', title:'专业签收', receiver:'old-manager'}]} />);
  const ui = screen.getByRole('region', {name:'前端负责人'});
  expect(ui.textContent).toContain('已派给 1 名 Worker');
  expect(ui.textContent).toContain('前端 Worker 2');
  expect(ui.textContent).toContain('绘制差异表');
  expect(ui.textContent).toContain('专业签收');
  expect(ui.textContent).not.toContain('执行人待核对');
});

it('distinguishes capacity, distinct assigned people and actual claims per specialty', () => {
  render(<TeamIteration iteration={iteration} orders={[mission, worker,
    { ...worker, task_id: 'ui-second', title: '实现冲突提示', phase: 'CLAIMED' },
    { ...worker, task_id: 'verify', kind: 'acceptance', receiver: 'host-ui', title: '检查交付',
      phase: 'DEPENDENCY', waiting_for: ['ui-task'] },
    { ...worker, task_id: 'combine', kind: 'integration', title: '集成验证',
      phase: 'DEPENDENCY', waiting_for: ['verify'] }]} />);
  const ui = screen.getByRole('region', { name: '前端负责人' });
  expect(ui.textContent).toContain('已派给 1 名 Worker');
  expect(ui.textContent).toContain('预留 2 席');
  expect(ui.textContent).toContain('至少 1 人');
  expect(ui.textContent).toContain('前端 Worker 2');
  expect(ui.textContent).not.toContain('前端 Worker 1');
  expect(ui.textContent).toContain('已派单，待领取');
  expect(ui.textContent).toContain('已领单');
  expect(ui.textContent).toContain('等待「绘制差异表」');
  expect(ui.textContent).toContain('来自「拟定界面拆分」');
  expect(ui.textContent).not.toContain('集成验证');
  expect(screen.getByRole('region', { name: '存储负责人' }).textContent).toContain('尚未派单');
  expect(screen.getByText('集成验证').closest('li')?.textContent).toContain('等待「检查交付」');
  expect(document.body.innerHTML).not.toContain('host-');
});

it('links adopted revisions to orders and exposes the review, history and read-only sources', () => {
  render(<TeamIteration iteration={iteration} orders={[mission]} />);
  const ui = screen.getByRole('region', { name: '前端负责人' });
  expect(ui.textContent).toContain('双列逐项比对');
  expect(ui.textContent).toContain('版本对照和冲突提示');
  expect(screen.getByText('拟定界面拆分').closest('li')?.textContent).toContain('12345678');
  const summary = within(ui).getByText(/设计依据与质询/);
  fireEvent.click(summary);
  const details = summary.closest('details')!;
  expect(details.open).toBe(true);
  for (const text of ['如何处理同版冲突？', '双端同时提交', '保留双方内容', '交换保存顺序', '保留在先版本并返回冲突',
    '逐项对照能保留双端草稿', '双端回放核对草稿', '保存冲突副本', '整页覆盖', '额外排序换取可追溯性']) {
    expect(details.textContent).toContain(text);
  }
  expect(document.body.textContent).toContain('rounds/offline-v2');
  expect(document.body.textContent).toContain('v1/snapshot.json');
  expect(document.body.textContent).toContain('c'.repeat(64));
  expect(document.body.textContent).toContain('first');
  expect(document.body.textContent).toContain('4 张工单');
  expect(screen.queryByRole('button', {hidden: true})).toBeNull();
});

it('does not mistake an empty round for delivery or invent assignments and dependencies', () => {
  const empty = { ...iteration, designs: {}, sources: {}, history: [] };
  const { rerender } = render(<TeamIteration iteration={empty} orders={[]} />);
  expect(document.body.textContent).toContain('尚无采纳的设计');
  expect(document.body.textContent).toContain('本轮尚未派单');
  expect(document.body.textContent).not.toContain('复核通过');
  rerender(<TeamIteration iteration={empty} orders={[
    { ...mission, phase: 'SUBMITTED' },
    { ...worker, phase: 'DEPENDENCY', waiting_for: ['host-invisible'] },
    { ...worker, task_id: 'retry', phase: 'RETURNED', title: '处理退回' },
  ]} />);
  expect(document.body.textContent).toContain('待独立复核');
  expect(document.body.textContent).toContain('待重新领取');
  expect(document.body.textContent).toContain('上游工单待核对');
  expect(document.body.textContent).toContain('已有工单，请核对设计版本');
  expect(document.body.innerHTML).not.toContain('host-');
});

it('keeps optional order fields and no-alternative decisions readable', () => {
  const original = iteration.designs['12345678-final'];
  const revision = { ...original, design: { ...original.design, alternative: null,
    no_alternative_reason: '版本记录必须保持可逆' } };
  render(<TeamIteration iteration={{ ...iteration, designs: { final: revision } }} orders={[
    { task_id: 'only', title: '提交差异表', receiver: 'host-one', phase: 'RUNNING', waiting_for: [] },
  ]} />);
  const ui = screen.getByRole('region', { name: '前端负责人' });
  expect(ui.textContent).toContain('版本记录必须保持可逆');
  expect(ui.textContent).toContain('执行中，待交付');
  expect(ui.textContent).toContain('前端 Worker 1');
  expect(ui.textContent).toContain('已派给 1 名 Worker');
});


it('compares the sealed first draft with the revision and lists independent plan decisions', () => {
  const adopted = iteration.designs['12345678-final'];
  const draft = { id: 'first-01-id', design: { ...adopted.design, solution: '逐行覆盖原稿' } };
  const source = { ...iteration, designs: { '12345678-final': { ...adopted, draft, question_id: 'cross-12-id' } },
    plan_reviews: [{ id: 'review-1', verdict: 'RETURN', reason: '缺少冲突处理规则' },
      { id: 'review-2', verdict: 'ACCEPT', reason: '冲突规则与接口对齐' }] };
  render(<TeamIteration iteration={source} orders={[]} />);
  for (const word of ['独立首稿', 'first-01', '逐行覆盖原稿', '双列逐项比对', 'cross-12', '缺少冲突处理规则',
    '冲突规则与接口对齐', '独立复核意见']) expect(document.body.textContent).toContain(word);
});
