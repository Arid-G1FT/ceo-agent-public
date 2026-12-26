// @vitest-environment jsdom
import { afterEach, expect, it, vi } from 'vitest';
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter } from 'react-router-dom';
import App from '../App';
import OfficePage from './OfficePage';

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  document.querySelector('meta[name=kernel-release]')?.remove();
});

const id = (n: number) => String(n).repeat(64);
const title = '隔离工程';
const spec = {
  lead: id(1), reviewer: id(2), executors: [id(3), id(4)],
  experts: ['设计', '测试', '文档'].map((role, i) => ({ role, actor: id(5 + i) })),
};
const project = {
  project_id: 'p1', title, status: 'DRAFT', goal: '只读核对', created_by: spec.lead,
  metadata: { engineering: { actors: id(8), request: { title, dot: '协调席', spec } } },
};
const other = { project_id: 'p2', title: '第二工程', status: 'DRAFT', goal: '切换项目' };
const registration = { event_id: 'registered', project_id: 'p1', event_type: 'ENGINEERING_REGISTERED',
  cursor: 1, payload: {}, created_at: '2026-12-10T12:11:00Z' };
const identity = { agent_id: '执行席甲', harness: 'codex', provider_session_id: 'not-for-display' };
const claim = { ...registration, event_id: 'claim-01', event_type: 'HOST_ATTEMPT_CLAIMED', cursor: 2,
  payload: { attempt_id: 'a1', identity } };
const draft = { project_id: 'p1', version: 2, stage: 'SCOPING', revoked: false, scope: '核对范围',
  native: { status: 'SIGN_IN', account: { status: 'NOT_SIGNED_IN' } } };

function kernel() {
  const replies: Record<string, unknown> = {
    '/projects': [other, project], '/projects/p1': project, '/projects/p2': other,
    '/workbench/projects/p1': draft,
    '/projects/p1/tasks': [], '/projects/p1/responsibilities': [],
    '/projects/p1/artifacts': [], '/decisions?project_id=p1': [],
    '/projects/p1/events': { items: [registration], next_cursor: 1, latest_cursor: 1 },
    '/projects/p2/tasks': [], '/projects/p2/responsibilities': [],
    '/projects/p2/artifacts': [], '/decisions?project_id=p2': [],
    '/projects/p2/events': { items: [], next_cursor: 0, latest_cursor: 0 },
  };
  function dispatch(taken = false) {
    replies['/projects/p1'] = { ...project, status: 'ACTIVE' };
    replies['/projects/p1/responsibilities'] = [
      { node_id: 'm', title: '项目经理', runtime_profile: 'project_manager' },
      { node_id: 'w', title: '执行席', runtime_profile: 'workflow_worker' },
    ];
    replies['/projects/p1/tasks'] = [{ task_id: 't1', project_id: 'p1', title: '核对工单', node_id: 'w',
      status: taken ? 'IN_PROGRESS' : 'READY', attempt_ids: taken ? ['a1'] : [] }];
    replies['/workbench/projects/p1'] = { ...draft, stage: 'ACTIVE', native: { status: 'CONNECTED' },
      board: { project_status: 'ACTIVE', requests: [], messages: [], roles: { w: '执行者 1' },
        orders: [{ task_id: 't1', receiver: 'w', phase: taken ? 'CLAIMED' : 'DISPATCHED',
          attempt_id: taken ? 'a1' : null, questions: 0 }] } };
    if (taken) {
      replies['/projects/p1/events'] = { items: [registration, claim], next_cursor: 2, latest_cursor: 2 };
      replies['/attempts/a1'] = { attempt_id: 'a1', task_id: 't1', execution_round_seq: 1, status: 'RUNNING',
        provider: 'host', host_identity: identity, evidence: [], artifact_ids: [], evidence_ids: [] };
    }
  }
  const fetch = vi.fn(async (url: string, _init?: RequestInit) => {
    const path = url.slice('/api/v1'.length).replace(/\/events\?.*/, '/events');
    const data = replies[path];
    if (typeof data === 'number') return Response.json({ detail: 'untrusted diagnostics' }, { status: data });
    return data ? Response.json(data) : Response.json({}, { status: 404 });
  });
  vi.stubGlobal('fetch', fetch);
  vi.stubGlobal('EventSource', class extends EventTarget { close() {} });
  return { replies, dispatch, fetch };
}

// Keep record and detail regressions for the legacy component in isolation.
async function open(path = '/workspace/office?project=p1', app = false) {
  render(<QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
    <MemoryRouter initialEntries={[path]}>{app ? <App /> : <OfficePage />}</MemoryRouter>
  </QueryClientProvider>);
  await act(async () => { await vi.dynamicImportSettled(); });
}

const button = (name: string | RegExp) => screen.getByRole('button', { name });
const click = (name: string | RegExp) => fireEvent.click(button(name));
const stage = async (text: string) => waitFor(() => {
  // Poll the one labelled status, without traversing every SVG tile for each mutation.
  const states = document.querySelectorAll('[aria-label="项目状态"]');
  expect(states.length).toBe(1);
  expect(states[0].textContent).toBe(text);
});

it('redirects a saved office URL to the only room and keeps the project', async () => {
  kernel();
  await open('/workspace/office?project=p1&demo=claimed', true);
  await screen.findByRole('navigation', { name: '主导航' });
  expect(screen.queryByRole('link', { name: /办公室/ })).toBeNull();
  expect(screen.queryByLabelText('工作台主题')).toBeNull();
  expect(screen.getByRole('link', { name: /作战大屏/ }).getAttribute('href')).toBe('/workspace/display?project=p1');
  expect(screen.getByRole('link', { name: /组织与责任/ }).getAttribute('href')).toBe('/workspace/organization?project=p1');
});

it('keeps the selected project on legacy component return links', async () => {
  kernel();
  await open();
  await stage('已建号无规划');
  expect(screen.getByRole('link', { name: '返回控制台' }).getAttribute('href')).toBe('/briefing?project=p1');
  fireEvent.change(screen.getByLabelText('当前项目'), { target: { value: 'p2' } });
  await waitFor(() => expect(screen.getByRole('link', { name: '返回控制台' }).getAttribute('href')).toBe('/briefing?project=p2'));
  expect(screen.queryByText('核对范围')).toBeNull();
});

it('reads the registered team separately from responsibility nodes and does not unlock a release window', async () => {
  const { fetch } = kernel();
  const meta = document.createElement('meta');
  meta.name = 'kernel-release';
  meta.content = 'paired/isolated';
  document.head.append(meta);
  await open();
  await stage('已建号无规划');
  click('员工名录');
  expect(await screen.findByText('建项登记 · 7 个角色')).toBeTruthy();
  expect(screen.getByText('当前项目尚无正式责任席位')).toBeTruthy();
  expect(screen.getByText('原生团队等待登录')).toBeTruthy();
  expect(screen.getByText(/独立配置尚未登录/)).toBeTruthy();
  click('查看登记回执');
  expect(screen.getByRole('dialog').textContent).toContain('registered');
  expect(document.body.textContent).not.toContain(id(1));
  expect(fetch.mock.calls.some(([url]) => url === '/api/v1/workbench/projects/p1')).toBe(true);
  for (const [url, init] of fetch.mock.calls) {
    expect(url.startsWith('/api/v1/')).toBe(true);
    expect(init?.method ?? 'GET').toBe('GET');
    expect(init?.credentials).toBe('omit');
    expect(init?.redirect).toBe('error');
    const headers = new Headers(init?.headers);
    expect(headers.has('X-Workbench-Window')).toBe(false);
    expect(headers.has('X-Device-Token')).toBe(false);
  }
});

it.each([
  ['ORDERS_READY', true, '原单纠错与接续待本人核对'],
  ['ORDERS_READY', false, '原工单接续待本人核对'],
  ['RESUME_READY', false, '规划接续待本人核对'],
] as const)('shows a pending handover in read-only office (%s, correction %s)', async (status, correction, label) => {
  const { replies, dispatch, fetch } = kernel();
  if (status === 'ORDERS_READY') dispatch();
  const path = '/workbench/projects/p1';
  const active = { ...replies[path] as typeof draft, stage: status === 'ORDERS_READY' ? 'ACTIVE' : 'REVIEW_PLAN',
    native: { status, resuming: true, correction: correction ? { path: 'web/app.js' } : undefined,
      temporary_option: { digest: 'never-forward-or-display' } } };
  replies[path] = active;
  await open();
  await waitFor(() => expect(document.querySelector('.ds-inbox b')?.textContent).toBe('1'));
  click(/待我处理/);
  const panel = within(screen.getByRole('dialog'));
  expect(panel.getByText(label, { exact: false })).toBeTruthy();
  expect(panel.queryByText(/本项目暂无需要你处理/)).toBeNull();
  const link = panel.getByRole('link', { name: '前往控制台核对接续' });
  expect(link.getAttribute('href')).toBe('/chat?project=p1');
  expect(document.body.textContent).not.toContain('never-forward-or-display');
  fireEvent.click(panel.getByRole('button', { name: '关闭' }));
  replies[path] = { ...active, revoked: true };
  click('刷新状态');
  await waitFor(() => expect(document.querySelector('.ds-inbox b')).toBeNull());
  expect(screen.queryByRole('link', { name: '前往控制台核对接续' })).toBeNull();
  expect(fetch.mock.calls.every(([, init]) => (init?.method ?? 'GET') === 'GET')).toBe(true);
});

it('requires a matching host claim and freezes the last checked project on refresh failure', async () => {
  const { replies, dispatch } = kernel();
  await open();
  await stage('已建号无规划');
  const refresh = button('刷新状态') as HTMLButtonElement;
  replies['/workbench/projects/p1'] = { ...draft, stage: 'REVIEW_PLAN' };
  fireEvent.click(refresh);
  await stage('已规划未派单');
  dispatch();
  fireEvent.click(refresh);
  await stage('已派单未领取');
  dispatch(true);
  fireEvent.click(refresh);
  await stage('已领取');
  click(/Worker · 执行席甲/);
  click('查看领取回执 claim-01');
  const receipt = screen.getByRole('dialog');
  expect(receipt.textContent).toContain('claim-01');
  expect(document.body.textContent).not.toContain(identity.provider_session_id);
  fireEvent.click(within(receipt).getByRole('button', { name: '关闭' }));
  replies['/attempts/a1'] = 503;
  fireEvent.click(refresh);
  await stage('状态未核实');
  const alert = screen.getByRole('alert');
  expect(alert.textContent).toMatch(/上次核实.+\d\d:\d\d/);
  expect(screen.queryByText('已派单未领取')).toBeNull();
  expect(screen.queryByText('已领取')).toBeNull();
  expect(screen.queryByRole('progressbar')).toBeNull();
  const retry = within(alert).getByRole('button', { name: '重新核实' });
  fireEvent.click(retry);
  await waitFor(() => expect(refresh.disabled).toBe(false));
  expect(refresh.isConnected && retry.isConnected).toBe(true);
  dispatch(true);
  fireEvent.click(retry);
  await stage('已领取');
  replies['/workbench/projects/p1'] = 403;
  fireEvent.click(refresh);
  await waitFor(() => expect(screen.queryByLabelText('项目办公室')).toBeNull());
  expect(screen.queryByText('核对工单')).toBeNull();
  expect(screen.queryByText(/untrusted diagnostics/)).toBeNull();
});

function reopened() {
  const { replies, dispatch } = kernel();
  dispatch();
  const original = { attempt_id: 'a1', receiver: 'former', review_id: 'r1', path: 'ui.ts', deliveries: ['v1'] };
  const task = { task_id: 't1', project_id: 'p1', title: '核对工单', node_id: 'w', status: 'READY', attempt_ids: ['a1'] };
  replies['/projects/p1/tasks'] = [task];
  const order = { task_id: 't1', phase: 'DISPATCHED', receiver: 'w', attempt_id: null as string | null,
    review_id: null, questions: 0, correction_origin: original };
  replies['/workbench/projects/p1'] = { ...draft, stage: 'ACTIVE', native: { status: 'CONNECTED' },
    board: { project_status: 'ACTIVE', requests: [], messages: [], roles: { w: '执行者 1' }, orders: [order] } };
  const approval = { ...registration, event_type: 'HOST_REVIEW_SUBMITTED', event_id: 'approval', cursor: 3,
    payload: { attempt_id: 'a1', review_id: 'r1', independent: true, accepted: true } };
  const events = { items: [registration, claim, approval], next_cursor: 3, latest_cursor: 3 };
  replies['/projects/p1/events'] = events;
  replies['/attempts/a1'] = { attempt_id: 'a1', task_id: 't1', status: 'SUBMITTED', execution_round_seq: 1,
    provider: 'host', host_identity: identity, artifact_ids: ['v1'], evidence: [], evidence_ids: [],
    review: { review_id: 'r1', attempt_id: 'a1', reviewer_type: 'HOST_INDEPENDENT', conclusion: 'PASSED' } };
  return { original, task, order, replies, events, approval };
}

it('keeps original acceptance in history until a new host actually claims a reopened order', async () => {
  const { replies, task, order, events } = reopened();
  await open();
  await stage('已派单未领取');
  expect(screen.queryByRole('button', { name: /Worker · 执行席甲/ })).toBeNull();
  click(/Worker · 执行席 ·/);
  expect(screen.getByText(/原单纠错.*ui.ts/)).toBeTruthy();
  expect(screen.getByText('尚未收到领取回执。')).toBeTruthy();
  expect(screen.queryByText(/本次领取者/)).toBeNull();
  fireEvent.click(screen.getByText('历次执行'));
  click('查看领取回执 claim-01');
  expect(screen.getByRole('dialog').textContent).toContain('执行席甲');
  click('关闭');
  const newHost = { ...identity, agent_id: '执行席乙', provider_session_id: 'another-session' };
  task.attempt_ids.push('a2');
  task.status = 'IN_PROGRESS';
  order.attempt_id = 'a2';
  order.phase = 'CLAIMED';
  events.items.push({ ...claim, cursor: 4, event_id: 'claim-02', payload: { attempt_id: 'a2', identity: newHost } });
  events.next_cursor = events.latest_cursor = 4;
  replies['/attempts/a2'] = { attempt_id: 'a2', task_id: 't1', status: 'RUNNING', execution_round_seq: 2,
    provider: 'host', host_identity: newHost, artifact_ids: [], evidence: [], evidence_ids: [] };
  click('刷新状态');
  await stage('已领取');
  click(/Worker · 执行席乙/);
  expect(button('查看领取回执 claim-02').closest('details')).toBeNull();
  expect(document.body.textContent).not.toContain('another-session');
});

it.each(['origin', 'delivery', 'review', 'unrelated-attempt'])('rejects unverified correction history (%s)', async kind => {
  const { original, order, approval } = reopened();
  if (kind === 'origin') original.attempt_id = 'foreign';
  if (kind === 'delivery') original.deliveries = ['other'];
  if (kind === 'review') approval.payload.independent = false;
  if (kind === 'unrelated-attempt') order.attempt_id = 'a1';
  await open();
  expect((await screen.findByRole('alert')).textContent).toContain('状态未核实');
});

it('does not display an expired claimant on a re-dispatched seat', async () => {
  const { dispatch, replies } = kernel();
  dispatch(true);
  const [task] = replies['/projects/p1/tasks'] as { status: string }[];
  const board = (replies['/workbench/projects/p1'] as { board: { orders: { phase: string }[] } }).board;
  task.status = 'READY';
  board.orders[0].phase = 'DISPATCHED';
  (replies['/attempts/a1'] as {status: string}).status = 'CANCELLED';
  await open();
  await stage('已派单未领取');
  click(/Worker · 执行席 ·/);
  expect(screen.queryByText(/本次领取者/)).toBeNull();
  expect(screen.getByText('历次执行')).toBeTruthy();
});

it('keeps the selected project explicit when missing and never loads a sample via URL', async () => {
  const { fetch } = kernel();
  await open('/workspace/office?project=missing');
  expect((await screen.findByRole('alert')).textContent).toContain('未找到');
  expect(fetch.mock.calls.map(([url]) => url)).toEqual(['/api/v1/projects']);
  cleanup();
  fetch.mockClear();
  await open('/workspace/office?demo=claimed');
  expect((await screen.findByRole('alert')).textContent).toContain('演示');
  expect(fetch).not.toHaveBeenCalled();
});

it('shows the existing project and order channels without copying private message content', async () => {
  const { replies, dispatch } = kernel();
  dispatch(true);
  const data = replies['/workbench/projects/p1'] as { board: { messages: unknown[] } };
  data.board.messages.push({ target: 'OWNER', sender: 'w', status: 'RECORDED', text: 'private-message' });
  await open();
  await stage('已领取');
  click(/项目负责人 · 项目经理/);
  expect(screen.getByRole('link', { name: /在控制台打开项目/ }).getAttribute('href')).toBe('/briefing?project=p1');
  click('关闭');
  click('紧凑列表');
  const region = within(screen.getByLabelText('项目办公室'));
  fireEvent.change(region.getByRole('searchbox'), { target: { value: '执行席甲' } });
  expect(region.getAllByText('核对工单').length).toBeGreaterThan(0);
  expect(document.body.textContent).not.toContain('private-message');
});

function iterations() {
  const api = kernel();
  const { replies } = api;
  const current = { ...project, status: 'ACTIVE' };
  const tasks = ['past', 'm1', 'w1', 'm2', 'w2'].map((node_id, i) => ({
    project_id: 'p1', node_id, task_id: node_id, title: ['首轮工单', '架构验收', '接口定义', '设计验收', '界面实现'][i],
    status: i < 2 ? 'DONE' : 'READY', attempt_ids: i < 2 ? ['try-' + node_id] : [],
  }));
  const nodes = [
    ['old', '原协调席', 'router', null],
    ['past', '首轮负责人', 'project_manager', 'old'],
    ['r', '本轮协调席', 'router', null],
    ['m1', '架构组', 'project_manager', 'r'],
    ['w1', '架构执行席', 'workflow_worker', 'm1'],
    ['m2', '设计组', 'project_manager', 'r'],
    ['w2', '设计执行席', 'workflow_worker', 'm2'],
  ].map(([node_id, title, runtime_profile, parent_node_id]) => ({ node_id, title, runtime_profile, parent_node_id }));
  const events = [];
  for (const task of tasks.slice(0, 2)) {
    const attempt_id = task.attempt_ids[0];
    const review_id = 'review-' + task.task_id;
    replies['/attempts/' + attempt_id] = { attempt_id, task_id: task.task_id, execution_round_seq: 1,
      status: 'SUBMITTED', provider: 'host', host_identity: identity, evidence: [],
      review: { review_id, attempt_id, reviewer_type: 'HOST_INDEPENDENT', status: 'AI_REVIEWED', conclusion: 'PASSED' } };
    events.push({ ...claim, event_id: 'claim-' + attempt_id, payload: { attempt_id, identity } });
    events.push({ ...claim, event_id: review_id, event_type: 'HOST_REVIEW_SUBMITTED',
      payload: { review_id, attempt_id, independent: true, accepted: true } });
  }
  const orders = tasks.slice(1).map(t => ({ task_id: t.task_id, receiver: t.node_id === 'm1' ? 'former' : t.node_id,
    phase: t.status === 'DONE' ? 'DONE' : 'DISPATCHED', attempt_id: t.attempt_ids[0],
    review_id: t.status === 'DONE' ? 'review-' + t.task_id : undefined }));
  const history = [{ id: 'previous', orders: 1, status: 'COMPLETED' }];
  replies['/projects/p1'] = current;
  replies['/projects/p1/responsibilities'] = nodes;
  replies['/projects/p1/tasks'] = tasks;
  replies['/projects/p1/events'] = { items: events, next_cursor: 4, latest_cursor: 4 };
  replies['/workbench/projects/p1'] = {
    ...draft, stage: 'ACTIVE', native: { status: 'CONNECTED' }, iteration: { history },
    board: { project_status: 'ACTIVE', requests: [], messages: [], roles: { w1: '执行者 1', w2: '执行者 2', m2: '设计负责人' }, orders },
  };
  return { orders, history, events, tasks, nodes };
}

it('groups managers by responsibility tree and separates older rounds and replaced receivers', async () => {
  iterations();
  await open();
  expect(await screen.findByRole('button', { name: /根协调者 · 本轮协调席/ })).toBeTruthy();
  expect(screen.queryByText('首轮负责人')).toBeNull();
  expect(button(/项目负责人 · 架构组/)).toBeTruthy();
  expect(button(/Worker · 架构执行席/)).toBeTruthy();
  click('切换负责人 · 设计组');
  expect(button(/项目负责人 · 设计组/)).toBeTruthy();
  expect(button(/Worker · 设计执行席/)).toBeTruthy();
  expect(screen.queryByRole('button', { name: /Worker · 架构执行席/ })).toBeNull();
  click('员工名录');
  expect(screen.getByText('本轮 · 2 个负责人 · 2 个 Worker')).toBeTruthy();
  expect(screen.getByText('上轮及更早 · 2 个席位')).toBeTruthy();
  expect(screen.getByText('设计组')).toBeTruthy();
  expect(screen.getByText('架构组')).toBeTruthy();
  click('项目详情');
  expect(screen.getByText('历史工单 · 1')).toBeTruthy();
  expect(screen.getByText('首轮工单')).toBeTruthy();
});

it.each(['wrong-history', 'open-order', 'wrong-review', 'missing-owner', 'cross-project'])(
  'does not reclassify inconsistent current orders as history (%s)', async kind => {
    const { orders, history, events, tasks } = iterations();
    if (kind === 'wrong-history') history[0].orders = 2;
    if (kind === 'open-order') tasks[0].status = 'READY';
    if (kind === 'wrong-review') events.pop();
    if (kind === 'missing-owner') orders.at(-1)!.receiver = 'retired';
    if (kind === 'cross-project') tasks[0].project_id = 'p2';
    await open();
    expect((await screen.findByRole('alert')).textContent).toContain('状态未核实');
    expect(screen.queryByLabelText('项目办公室')).toBeNull();
  },
);

it('keeps a distinctive desk label and puts long instructions behind the receipt summary', async () => {
  const { replies, dispatch } = kernel();
  dispatch(true);
  const name = '学习设计 Worker 1：高等数学';
  const who = { ...identity, agent_id: 'codex-12345678-0000-4000-9000-123456abcdef' };
  replies['/projects/p1/responsibilities'] = [{ node_id: 'w', title: name, runtime_profile: 'workflow_worker' }];
  const [task] = replies['/projects/p1/tasks'] as { description: string }[];
  task.description = '完整工单要求'.repeat(80);
  const run = replies['/attempts/a1'] as { host_identity: typeof identity };
  run.host_identity = who;
  replies['/projects/p1/events'] = { items: [{ ...claim, payload: { attempt_id: 'a1', identity: who } }],
    next_cursor: 1, latest_cursor: 1 };
  await open();
  await stage('已领取');
  const seat = button(/Worker · 学习设计 Worker 1：高等数学/);
  expect(seat.textContent).toContain('高等数学');
  expect(seat.textContent).not.toContain('学习设计 Worker');
  fireEvent.click(seat);
  const details = screen.getByText(task.description).closest('details');
  expect(details?.open).toBe(false);
  expect(screen.getByText('下一步')).toBeTruthy();
  expect(button('查看领取回执 claim-01')).toBeTruthy();
  expect(document.body.textContent).not.toContain(who.agent_id);
});

it('does not attribute a claim with a different session or a conflicting registration', async () => {
  const { replies, dispatch } = kernel();
  dispatch(true);
  replies['/projects/p1'] = { ...project, status: 'ACTIVE', metadata: { engineering: {
    actors: id(8), request: { title, spec: { ...spec, reviewer: spec.lead } },
  } } };
  replies['/projects/p1/events'] = { items: [registration, { ...claim, payload: { attempt_id: 'a1',
    identity: { ...identity, provider_session_id: 'another' } } }], next_cursor: 2, latest_cursor: 2 };
  await open();
  await stage('状态未核实');
  expect(screen.queryByText('已领取')).toBeNull();
  click('员工名录');
  expect(screen.getByText('建项登记信息未核实。')).toBeTruthy();
  expect(screen.queryByText('建项登记 · 7 个角色')).toBeNull();
});

it('rejects a non-advancing events cursor instead of treating the project as empty', async () => {
  const { replies } = kernel();
  replies['/projects/p1/events'] = { items: [], next_cursor: 0, latest_cursor: 20 };
  await open();
  expect((await screen.findByRole('alert')).textContent).toContain('状态未核实');
  expect(screen.queryByText('已建号无规划')).toBeNull();
});

it('keeps a failed snapshot unverified until the list and all receipts recover together', async () => {
  const { replies, dispatch, fetch } = kernel();
  dispatch(true);
  await open();
  await stage('已领取');
  replies['/projects'] = 503;
  click('刷新状态');
  await stage('状态未核实');
  replies['/projects'] = [other, project];
  const read = fetch.getMockImplementation()!;
  let release: (() => void) | undefined;
  fetch.mockImplementation(async (url, init) => {
    if (url === '/api/v1/attempts/a1') await new Promise<void>(resolve => { release = resolve; });
    return read(url, init);
  });
  click('重新核实');
  await waitFor(() => expect(release).toBeTypeOf('function'));
  expect(screen.getByLabelText('项目状态').textContent).toBe('状态未核实');
  expect(screen.getByRole('alert').textContent).toContain('上次核实');
  release!();
  await stage('已领取');
  expect(screen.queryByRole('alert')).toBeNull();
});

it('does not attach a Worker without a parent to every project manager', async () => {
  const { nodes } = iterations();
  const worker = nodes.find(n => n.node_id === 'w1')!;
  worker.parent_node_id = null;
  await open();
  await screen.findByRole('button', { name: /项目负责人 · 架构组/ });
  expect(screen.queryByRole('button', { name: /Worker · 架构执行席/ })).toBeNull();
  click('切换负责人 · 设计组');
  expect(screen.queryByRole('button', { name: /Worker · 架构执行席/ })).toBeNull();
  click('员工名录');
  expect(screen.getByText('架构执行席')).toBeTruthy();
});
