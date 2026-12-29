// @vitest-environment jsdom
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { cleanup, fireEvent, render, screen, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, expect, it, vi } from 'vitest';
import App from './App';
import ResponsibilityMap from './ResponsibilityMap';

const project = 'night-shift';
const otherProject = 'day-shift';
const round = 'b'.repeat(64);
const projects = [
  { project_id: project, title: '夜间值班', goal: '核对夜场安排', status: 'ACTIVE',
    metadata: { execution_mode: 'host', kickoff_report: { revision: round } } },
  { project_id: otherProject, title: '日间值班', goal: '核对日场安排', status: 'ACTIVE',
    metadata: { execution_mode: 'host', kickoff_report: { revision: 'a'.repeat(64) } } },
];

const manager = { project_id: project, node_id: 'manager', title: '值班负责人', version: 1, status: 'ACTIVE' };
const reports = [
  { ...manager, node_id: 'active-report', title: '当班协作者', parent_node_id: manager.node_id },
  { ...manager, node_id: 'pending-report', title: '候班协作者', parent_node_id: manager.node_id, status: 'PENDING' },
  { ...manager, node_id: 'cancelled-report', title: '撤下的协作者', parent_node_id: manager.node_id, status: 'CANCELLED' },
  { ...manager, node_id: 'completed-report', title: '结束执勤的协作者', parent_node_id: manager.node_id, status: 'COMPLETED' },
];
const orders = [
  { task_id: 'ready-order', title: '核对名单', status: 'READY' },
  { task_id: 'pending-order', title: '检查通行证', status: 'PENDING' },
  { task_id: 'work-order', title: '整理会场', status: 'IN_PROGRESS' },
  { task_id: 'blocked-order', title: '预留停车位', status: 'BLOCKED' },
  { task_id: 'unverified-order', title: '复核到场登记', status: 'UNVERIFIED' },
  { task_id: 'cancelled-order', title: '取消交接', status: 'CANCELLED' },
  { task_id: 'completed-order', title: '完成交接', status: 'DONE' },
].map(order => ({ ...order, project_id: project, node_id: manager.node_id }));
const otherReport = { ...reports[0], project_id: otherProject, node_id: 'foreign-report', title: '日班协作者' };
const otherOrder = { ...orders[0], project_id: otherProject, task_id: 'foreign-order', title: '清点日班名册' };
const managerLink = '/workspace/organization?' + new URLSearchParams({ project, focus: 'node', id: manager.node_id, round });

function openApp(path: string, mixed?: 'roles' | 'tasks') {
  vi.stubGlobal('EventSource', class extends EventTarget { close() {} });
  const request = vi.fn(async (url: string, _init?: RequestInit) => {
    if (url === '/api/v1/projects') return Response.json(projects);
    if (url === '/api/v1/projects/' + project + '/responsibilities') {
      return Response.json([manager, ...reports, ...(mixed === 'roles' ? [otherReport] : [])]);
    }
    if (url === '/api/v1/projects/' + project + '/tasks') {
      return Response.json([...orders, ...(mixed === 'tasks' ? [otherOrder] : [])]);
    }
    if (url === '/api/v1/projects/' + otherProject + '/responsibilities') return Response.json([otherReport]);
    if (url === '/api/v1/projects/' + otherProject + '/tasks') return Response.json([otherOrder]);
    return Response.json([]);
  });
  vi.stubGlobal('fetch', request);
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } });
  const { unmount } = render(<QueryClientProvider client={client}>
    <MemoryRouter initialEntries={[path]}><App /></MemoryRouter>
  </QueryClientProvider>);
  return { request, unmount };
}

function expectReadOnly(request: ReturnType<typeof openApp>['request']) {
  expect(request.mock.calls.filter(([, init]) => init?.method && init.method !== 'GET')).toEqual([]);
}

const historySummary = '历史关联记录（只读）';
const managerDetails = '角色详情 · 值班负责人';

async function expectCurrentAssignments() {
  const details = within(await screen.findByRole('region', { name: managerDetails }));
  await details.findByText('核对名单');
  const subordinates = within(details.getByRole('heading', { name: '直接下属' }).parentElement!);
  const assigned = within(details.getByRole('heading', { name: '负责工单' }).parentElement!);
  expect({
    currentSubordinates: subordinates.getAllByRole('listitem').length,
    currentOrders: assigned.getAllByRole('listitem').length,
  }).toEqual({ currentSubordinates: 2, currentOrders: 5 });
  for (const [name, state] of [['当班协作者', '已启用'], ['候班协作者', '等待中']]) {
    const row = within(subordinates.getByText(name).closest('li')!);
    expect(row.getByText(state)).toBeTruthy();
  }
  for (const [name, state] of [
    ['核对名单', '就绪'], ['检查通行证', '等待中'], ['整理会场', '进行中'],
    ['预留停车位', '阻塞'], ['复核到场登记', '未验证'],
  ]) {
    const row = within(assigned.getByText(name).closest('li')!);
    expect(row.getByText(state)).toBeTruthy();
  }
  expect(subordinates.queryByText(/撤下的协作者|结束执勤的协作者|日班协作者/)).toBeNull();
  expect(assigned.queryByText(/取消交接|完成交接|清点日班名册/)).toBeNull();
  expect(details.queryByRole('button')).toBeNull();
  expect(details.queryByRole('link')).toBeNull();
}

function expectHistory() {
  const summary = screen.getByText(historySummary);
  const history = summary.closest('details')!;
  expect(history.open).toBe(false);
  fireEvent.click(summary);
  expect(history.open).toBe(true);
  const list = within(history);
  expect(list.getAllByRole('listitem')).toHaveLength(4);
  for (const [name, state, id] of [
    ['撤下的协作者', '已取消', 'cancelled-report'],
    ['结束执勤的协作者', '已完成', 'completed-report'],
    ['取消交接', '已取消', 'cancelled-order'],
    ['完成交接', '已完成', 'completed-order'],
  ]) {
    const row = within(list.getByText(name).closest('li')!);
    expect(row.getByText(state)).toBeTruthy();
    expect(row.getByText(id)).toBeTruthy();
    expect(row.queryByRole('button')).toBeNull();
    expect(row.queryByRole('link')).toBeNull();
  }
}

afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

it('keeps current manager assignments separate from read-only history through the directory and a fresh load', async () => {
  const initial = openApp('/workspace/directory?view=team');
  const article = within(await screen.findByRole('article', { name: '夜间值班' }));
  const link = await article.findByRole('link', { name: manager.title });
  const href = link.getAttribute('href')!;
  expect(href).toBe(managerLink);
  expect(article.getByRole('link', { name: '当班协作者' })).toBeTruthy();
  expect(article.queryByRole('link', { name: /撤下的协作者|结束执勤的协作者/ })).toBeNull();
  fireEvent.click(link);
  await expectCurrentAssignments();
  expectHistory();
  expectReadOnly(initial.request);
  initial.unmount();

  const refreshed = openApp(href);
  await expectCurrentAssignments();
  expectHistory();
  fireEvent.click(screen.getByRole('link', { name: '返回跨项目目录' }));
  const inbox = within(await screen.findByRole('article', { name: '夜间值班' }));
  fireEvent.click(await inbox.findByText('待跟进工单'));
  expect(inbox.queryByRole('link', { name: /取消交接|完成交接/ })).toBeNull();
  fireEvent.click(inbox.getByRole('link', { name: '核对名单' }));
  expect(await screen.findByRole('heading', { name: '核对名单' })).toBeTruthy();
  expectReadOnly(refreshed.request);
});

it.each(['roles', 'tasks'] as const)('fails closed when the scoped %s response contains another project', async mixed => {
  const { request } = openApp(managerLink, mixed);
  if (mixed === 'roles') {
    await screen.findByRole('link', { name: '返回跨项目目录' });
    expect(screen.queryByRole('region', { name: managerDetails })).toBeNull();
  } else {
    const details = within(await screen.findByRole('region', { name: managerDetails }));
    await screen.findByText('关联工单读取失败，状态未知。');
    expect(details.getByText('负责工单暂不可用')).toBeTruthy();
    expect(details.queryByText('核对名单')).toBeNull();
  }
  expect(screen.queryByText(otherReport.title)).toBeNull();
  expect(screen.queryByText(otherOrder.title)).toBeNull();
  expectReadOnly(request);
});

it('retains historical role and task navigation in the ordinary project organization view', () => {
  render(<ResponsibilityMap nodes={[manager, ...reports]} tasks={orders} />);
  const team = within(screen.getByRole('list', { name: '团队角色列表' }));
  fireEvent.click(team.getByRole('button', { name: '撤下的协作者' }));
  const roleDetail = within(screen.getByRole('region', { name: '角色详情 · 撤下的协作者' }));
  fireEvent.click(roleDetail.getByRole('button', { name: /值班负责人/ }));
  const detail = within(screen.getByRole('region', { name: managerDetails }));
  fireEvent.click(detail.getByRole('button', { name: /完成交接/ }));
  expect(screen.getByRole('tab', { name: '工单顺序', selected: true })).toBeTruthy();
  expect(screen.getByRole('region', { name: '工单详情 · 完成交接' })).toBeTruthy();
  expect(screen.queryByText(historySummary)).toBeNull();
});
