// @vitest-environment jsdom
import { afterEach, describe, expect, it, vi } from 'vitest';
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { Link, MemoryRouter, Route, Routes } from 'react-router-dom';
import WorkspacePage from './WorkspacePage';

const projectId = 'p1';
const node = {
  node_id: 'n1', project_id: projectId, title: '根协调者', role: 'CEO',
  parent_node_id: null, status: 'ACTIVE', version: 1,
};

function response(body: unknown, status = 200) {
  return Promise.resolve(new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } }));
}

function deferredResponse() {
  let resolve!: (value: Promise<Response>) => void;
  const pending = new Promise<Response>(done => { resolve = done; });
  return { pending, respond: (body: unknown, status?: number) => resolve(response(body, status)) };
}

function installMock(overrides: Record<string, unknown> = {}) {
  const fetchMock = vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    if (url in overrides) {
      const value = overrides[url];
      if (typeof value === 'function') return (value as () => Promise<Response>)();
      return value instanceof Response ? Promise.resolve(value) : response(value);
    }
    if (url === `/api/v1/projects/${projectId}/responsibilities`) return response([node]);
    if (url === `/api/v1/projects/${projectId}/routines`) return response([{ routine_id: 'r1', project_id: projectId, name: '每日简报', enabled: false, version: 1 }]);
    if (url === `/api/v1/projects/${projectId}/schedules`) return response([{ schedule_id: 's1', routine_id: 'r1', cron: '17 8 * * *', timezone: 'Asia/Shanghai', enabled: false }]);
    if (url === `/api/v1/projects/${projectId}/memories`) return response([{ memory_id: 'm1', statement: '原始偏好', scope_type: 'project', verification_status: 'UNREVIEWED', version: 1 }]);
    if (url === `/api/v1/projects/${projectId}/learning`) return response([{ candidate_id: 'c1', title: '姓名清洗优化', status: 'DRAFT', proposed_steps: ['trim_names', 'require_name', 'dedupe'] }]);
    if (url === `/api/v1/projects/${projectId}/evaluation-suites`) return response([{ suite_id: 'suite1', name: '五类回归' }]);
    if (url === `/api/v1/projects/${projectId}/evaluations`) return response([]);
    if (url === `/api/v1/projects/${projectId}/collaborations`) return response([{ collaboration_id: 'co1', topic: '统一交付口径', status: 'OPEN', participant_node_ids: ['n1', 'n2'] }]);
    if (url === '/api/v1/identity/devices') return response([{ device_id: 'd1', name: '当前浏览器', platform: 'web', status: 'ACTIVE', version: 2 }]);
    if (url === '/api/v1/system/backups') return response([]);
    if (url === '/api/v1/system/status') return response({ execution_enabled: true, database: 'sqlite', environment: 'local' });
    if (init?.method === 'POST') return response({ status: 'SUCCEEDED' });
    return response([]);
  });
  vi.stubGlobal('fetch', fetchMock);
  return fetchMock;
}

function renderWorkspace(section: string, otherProject = false, engineering = false) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const view = render(<QueryClientProvider client={client}><MemoryRouter initialEntries={[`/workspace/${section}?project=${projectId}`]}>
    {otherProject && <Link to={`/workspace/${section}?project=p2`}>切到项目 B</Link>}
    <Routes><Route path="/workspace/:section" element={<WorkspacePage engineering={engineering} />} /></Routes>
  </MemoryRouter></QueryClientProvider>);
  return { ...view, client };
}

function request(fetchMock: ReturnType<typeof installMock>, url: string) {
  return fetchMock.mock.calls.filter(([input]) => String(input) === url).at(-1);
}

afterEach(() => {
  cleanup();
  sessionStorage.clear();
  vi.unstubAllGlobals();
});

function openCollaborationDetails() {
  const details = screen.getByText('co1').closest('details')!;
  expect(details.open).toBe(false);
  fireEvent.click(within(details).getByText('技术详情'));
  expect(details.open).toBe(true);
  return within(details);
}

describe('advanced workspace', () => {
  function engineeringTeam() {
    const parent = { ...node, runtime_profile: 'router', title: '共同上级' };
    const prior = { ...node, runtime_profile: 'workflow_worker', title: '旧轮校对', node_id: 'past', parent_node_id: 'n1' };
    const next = { ...prior, node_id: 'next', title: '本轮撰稿' };
    const oldTask = { task_id: 'old', node_id: prior.node_id, project_id: 'p1', title: '上一轮的校样', status: 'DONE' };
    const newTask = { ...oldTask, task_id: 'new', node_id: next.node_id, title: '第二轮的稿件', status: 'READY' };
    const project = { project_id: 'p1', status: 'DRAFT', title: '样张制作', metadata: { engineering: {} } };
    const board = { project_status: project.status, messages: [], requests: [], orders: [] as { task_id: string }[] };
    const draft = { project_id: project.project_id, stage: 'BASELINE', iteration: { id: 'two', history: [{ status: 'COMPLETED', orders: 1 }] }, board };
    const roles = [parent, prior];
    const tickets = [oldTask];
    const urls = {
      '/api/v1/projects/p1': project,
      '/api/v1/projects/p1/responsibilities': roles,
      '/api/v1/projects/p1/tasks': tickets,
      '/api/v1/workbench/projects/p1': draft,
    };
    function activate() {
      draft.stage = project.status = board.project_status = 'ACTIVE';
      board.orders.push({ task_id: 'new' });
      roles.push(next);
      tickets.push(newTask);
    }
    return { urls, draft, activate };
  }

  it('keeps past members and orders out of a new engineering round before dispatch', async () => {
    const { urls } = engineeringTeam();
    const calls = installMock(urls);
    renderWorkspace('organization', false, true);
    expect(await screen.findByText(/本轮还没有派发工单/)).toBeTruthy();
    expect(screen.getByRole('link', { name: '查看本轮计划' }).getAttribute('href')).toBe('/briefing?project=p1');
    expect(screen.queryByText('旧轮校对')).toBeNull();
    expect(screen.queryByText('共同上级')).toBeNull();
    expect(calls.mock.calls.map(([url]) => String(url)).join(' ')).not.toMatch(/artifacts|attempts|events|decisions/);
  });

  it('keeps a shared supervisor and only current tasks, then clears the chart on an inconsistent refresh', async () => {
    const { urls, draft, activate } = engineeringTeam();
    activate();
    installMock(urls);
    const { client } = renderWorkspace('organization', false, true);
    const worker = await screen.findByRole('button', { name: '本轮撰稿' });
    expect(screen.getByRole('button', { name: '共同上级' })).toBeTruthy();
    expect(screen.queryByText('旧轮校对')).toBeNull();
    fireEvent.click(worker);
    expect(screen.getByText('第二轮的稿件')).toBeTruthy();
    fireEvent.click(screen.getByRole('tab', { name: '工单顺序' }));
    expect(screen.getByRole('button', { name: '第二轮的稿件' })).toBeTruthy();
    expect(screen.queryByText('上一轮的校样')).toBeNull();
    draft.iteration.history[0].orders = 2;
    await act(async () => { await client.invalidateQueries({ queryKey: ['workbench', 'p1'] }); });
    expect(await screen.findByRole('alert')).toBeTruthy();
    expect(screen.queryByText('第二轮的稿件')).toBeNull();
    expect(screen.queryByText(/本轮还没有派发工单/)).toBeNull();
  });

  it.each([false, true])('preserves keyboard focus during a slow live refresh, moved away: %s', async moved => {
    const { urls, draft, activate } = engineeringTeam();
    activate();
    const pending = deferredResponse();
    let slow = false;
    installMock({ ...urls, '/api/v1/workbench/projects/p1': () => slow ? pending.pending : response(draft) });
    const { client } = renderWorkspace('organization', false, true);
    fireEvent.click(await screen.findByRole('button', { name: '本轮撰稿' }));
    fireEvent.click(screen.getByRole('tab', { name: '工单顺序' }));
    expect(screen.getByRole('button', { name: '第二轮的稿件' })).toBeTruthy();
    const tab = screen.getByRole('tab', { name: '工单顺序' });
    const other = screen.getByRole('link', { name: '协作' });
    tab.focus();
    expect(document.activeElement).toBe(tab);
    slow = true;
    const refreshed = client.invalidateQueries({ queryKey: ['workbench', 'p1'] });
    await waitFor(() => expect(client.isFetching()).toBe(1));
    try {
      await waitFor(() => expect(screen.queryByRole('button', { name: '第二轮的稿件' })).toBeNull());
      expect(screen.getByText('正在核对本轮分工…')).toBeTruthy();
      expect(document.activeElement).toBe(screen.getByRole('group', { name: '本轮分工' }));
      if (moved) other.focus();
    } finally {
      await act(async () => { pending.respond(draft); await refreshed; });
    }
    expect(await screen.findByRole('button', { name: '第二轮的稿件' })).toBeTruthy();
    expect(document.activeElement).toBe(moved ? other : tab);
  });

  it.each(['missing', 'foreign', 'mismatch', 'failed'])('does not infer a current team from a %s board', async mode => {
    const { urls, draft } = engineeringTeam();
    if (mode === 'foreign') draft.project_id = 'p2';
    if (mode === 'mismatch') draft.board.project_status = 'ACTIVE';
    installMock({ ...urls, '/api/v1/workbench/projects/p1': mode === 'missing' ? { ...draft, board: null }
      : mode === 'failed' ? () => response({}, 503) : draft });
    renderWorkspace('organization', false, true);
    expect(await screen.findByRole('alert')).toBeTruthy();
    expect(screen.queryByText('旧轮校对')).toBeNull();
    expect(screen.queryByText(/本轮还没有派发工单/)).toBeNull();
  });

  it('does not show old roles while the engineering round is loading or after the project changes', async () => {
    const { urls, draft } = engineeringTeam();
    const pending = deferredResponse();
    const calls = installMock({ ...urls, '/api/v1/workbench/projects/p1': () => pending.pending,
      '/api/v1/projects/p2': { ...urls['/api/v1/projects/p1'], project_id: 'p2' },
      '/api/v1/projects/p2/tasks': [], '/api/v1/projects/p2/responsibilities': [],
      '/api/v1/workbench/projects/p2': { ...draft, project_id: 'p2', iteration: undefined },
    });
    renderWorkspace('organization', true, true);
    await waitFor(() => expect(request(calls, '/api/v1/workbench/projects/p1')).toBeTruthy());
    expect(screen.queryByText('旧轮校对')).toBeNull();
    fireEvent.click(screen.getByRole('link', { name: '切到项目 B' }));
    const plan = await screen.findByRole('link', { name: '查看本轮计划' });
    await act(async () => pending.respond(draft));
    expect(plan.getAttribute('href')).toBe('/briefing?project=p2');
    expect(screen.queryByText('旧轮校对')).toBeNull();
  });

  it('shows responsibility hierarchy and a textual DAG from real records', async () => {
    installMock();
    renderWorkspace('organization');
    expect(await screen.findByRole('heading', { name: '团队分工', level: 1 })).toBeTruthy();
    expect(await screen.findByText('根协调者')).toBeTruthy();
    expect(screen.getByRole('list', { name: '团队角色列表' })).toBeTruthy();
    expect(screen.getByText('未登记上级')).toBeTruthy();
  });

  it.each(['tasks', 'responsibilities'] as const)('shows available organization data while %s is pending', async (pendingSide) => {
    const pending = deferredResponse();
    installMock({
      '/api/v1/projects/p1/tasks': () => pendingSide === 'tasks' ? pending.pending : response([
        { task_id: 'task1', title: '先写草稿', status: 'READY', node_id: node.node_id },
      ]),
      '/api/v1/projects/p1/responsibilities': () => pendingSide === 'responsibilities' ? pending.pending : response([node]),
    });
    renderWorkspace('organization');
    if (pendingSide === 'tasks') {
      expect(await screen.findByRole('button', { name: '根协调者' })).toBeTruthy();
      expect(screen.getByText('正在读取工单…')).toBeTruthy();
      expect(screen.queryByText('0 张工单')).toBeNull();
      await act(async () => pending.respond([]));
      expect(await screen.findByText('0 张工单')).toBeTruthy();
    } else {
      expect(await screen.findByRole('button', { name: '先写草稿' })).toBeTruthy();
      expect(screen.getByText('正在读取团队角色…')).toBeTruthy();
      expect(screen.queryByText(/负责角色记录缺失/)).toBeNull();
      await act(async () => pending.respond([node]));
      const details = screen.getByRole('region', { name: '工单详情 · 先写草稿' });
      expect(await within(details).findByRole('button', { name: /根协调者/ })).toBeTruthy();
    }
  });

  it('keeps two immediate destinations and opens the managed pages without dropping the project', async () => {
    const fetchMock = installMock();
    renderWorkspace('organization');
    const navigation = screen.getByRole('navigation', { name: '团队与项目管理' });
    expect(Array.from(navigation.querySelectorAll(':scope > a'), link => link.textContent)).toEqual(['团队分工', '协作']);
    expect(within(navigation).getByRole('link', { name: '团队分工' }).getAttribute('aria-current')).toBe('page');
    const summary = within(navigation).getByText('项目管理');
    const group = summary.closest('details')!;
    expect(group.open).toBe(false);
    expect(summary.tagName).toBe('SUMMARY');

    fireEvent.click(summary);
    expect(group.open).toBe(true);
    const permissions = within(group).getByRole('link', { name: '权限检查' });
    expect(permissions.getAttribute('href')).toBe('/workspace/permissions?project=p1');
    expect(within(group).getAllByRole('link')).toHaveLength(5);
    fireEvent.click(permissions);
    expect(await screen.findByRole('heading', { name: '权限检查', level: 1 })).toBeTruthy();
    expect(permissions.getAttribute('aria-current')).toBe('page');
    expect(summary.textContent).toContain('当前：权限检查');
    expect(fetchMock.mock.calls.some(([, init]) => init?.method === 'POST')).toBe(false);
  });

  it('names the active managed page on a deep link with project management collapsed', async () => {
    installMock();
    renderWorkspace('routines');
    expect(await screen.findByRole('heading', { name: '定时工作', level: 1 })).toBeTruthy();
    const current = screen.getByText('当前：定时工作');
    expect(current.closest('details')?.open).toBe(false);
    expect(await screen.findByText('每日简报')).toBeTruthy();
  });

  it('shows real collaborations without inventing participant activity', async () => {
    sessionStorage.setItem('ceo-agent-device-token', 'test-session');
    const fetchMock = installMock({
      '/api/v1/collaborations/co1': { collaboration_id: 'co1', project_id: 'p1', messages: [{ content: '已登记的协作消息' }] },
    });
    renderWorkspace('collaboration');
    expect(await screen.findByText('统一交付口径')).toBeTruthy();
    expect(screen.getByText('2 位参与者 · 开放讨论')).toBeTruthy();
    expect(screen.getByText(/这里显示登记的参与人数和议题状态/)).toBeTruthy();
    expect(screen.queryByText(/正在发言/)).toBeNull();
    const details = openCollaborationDetails();
    expect(request(fetchMock, '/api/v1/collaborations/co1')).toBeUndefined();
    expect(details.queryByRole('link', { name: '打开协作原始记录' })).toBeNull();
    fireEvent.click(details.getByRole('button', { name: '打开协作原始记录' }));
    expect(await details.findByText(/已登记的协作消息/)).toBeTruthy();
    const init = request(fetchMock, '/api/v1/collaborations/co1')?.[1];
    expect(init?.method ?? 'GET').toBe('GET');
    expect(init?.headers).toMatchObject({ 'X-Device-Token': 'test-session' });
    expect(init?.cache).toBe('no-store');
    expect(screen.queryByText('test-session')).toBeNull();
  });

  it('removes a previously read collaboration record while retrying and after losing access', async () => {
    const denied = deferredResponse();
    let allowed = true;
    installMock({
      '/api/v1/collaborations/co1': () => allowed
        ? response({ collaboration_id: 'co1', project_id: 'p1', messages: [{ content: '先前读到的协作正文' }] })
        : denied.pending,
    });
    renderWorkspace('collaboration');
    await screen.findByText('统一交付口径');
    const details = openCollaborationDetails();
    fireEvent.click(details.getByRole('button', { name: '打开协作原始记录' }));
    expect(await details.findByText(/先前读到的协作正文/)).toBeTruthy();
    allowed = false;
    fireEvent.click(details.getByRole('button', { name: '重新读取协作原始记录' }));
    expect(details.queryByText(/先前读到的协作正文/)).toBeNull();
    await act(async () => denied.respond({ detail: '设备授权已撤销' }, 403));
    expect((await details.findByRole('alert')).textContent).toContain('当前身份没有权限。');
    expect(details.queryByText(/先前读到的协作正文/)).toBeNull();
  });

  it('clears open original records when the project collaboration list loses authorization', async () => {
    let allowed = true;
    installMock({
      '/api/v1/projects/p1/collaborations': () => allowed
        ? response([{ collaboration_id: 'co1', topic: '统一交付口径', status: 'OPEN', participant_node_ids: [] }])
        : response({ detail: '设备会话无效' }, 401),
      '/api/v1/collaborations/co1': { collaboration_id: 'co1', project_id: 'p1', messages: [{ content: '项目下的协作正文' }] },
    });
    const { client } = renderWorkspace('collaboration');
    await screen.findByText('统一交付口径');
    fireEvent.click(openCollaborationDetails().getByRole('button', { name: '打开协作原始记录' }));
    expect(await screen.findByText(/项目下的协作正文/)).toBeTruthy();
    allowed = false;
    await act(async () => { await client.invalidateQueries({ queryKey: ['collaborations'] }); });
    expect((await screen.findByRole('alert')).textContent).toContain('当前身份没有权限。');
    expect(screen.queryByText(/项目下的协作正文/)).toBeNull();
    expect(screen.queryByText('统一交付口径')).toBeNull();
  });

  it('clears other open records when a collaboration request reports an invalid device session', async () => {
    installMock({
      '/api/v1/projects/p1/collaborations': [
        { collaboration_id: 'co1', topic: '统一交付口径', status: 'OPEN', participant_node_ids: [] },
        { collaboration_id: 'co2', topic: '分配交付工作', status: 'OPEN', participant_node_ids: [] },
      ],
      '/api/v1/collaborations/co1': { collaboration_id: 'co1', project_id: 'p1', messages: [{ content: '先前打开的协作正文' }] },
      '/api/v1/collaborations/co2': () => response({ detail: '设备会话无效' }, 401),
    });
    renderWorkspace('collaboration');
    await screen.findByText('统一交付口径');
    fireEvent.click(openCollaborationDetails().getByRole('button', { name: '打开协作原始记录' }));
    expect(await screen.findByText(/先前打开的协作正文/)).toBeTruthy();
    const second = within(screen.getByText('co2').closest('details')!);
    fireEvent.click(second.getByText('技术详情'));
    fireEvent.click(second.getByRole('button', { name: '打开协作原始记录' }));
    expect((await screen.findByRole('alert')).textContent).toContain('当前身份没有权限。');
    expect(screen.queryByText(/先前打开的协作正文/)).toBeNull();
    expect(screen.queryByText('统一交付口径')).toBeNull();
  });

  it('cancels a pending collaboration read when the selected project changes', async () => {
    const pending = deferredResponse();
    const fetchMock = installMock({
      '/api/v1/collaborations/co1': () => pending.pending,
      '/api/v1/projects/p2/collaborations': [{ collaboration_id: 'co2', topic: '项目 B 的协作议题', status: 'OPEN', participant_node_ids: [] }],
    });
    renderWorkspace('collaboration', true);
    await screen.findByText('统一交付口径');
    fireEvent.click(openCollaborationDetails().getByRole('button', { name: '打开协作原始记录' }));
    await waitFor(() => expect(request(fetchMock, '/api/v1/collaborations/co1')).toBeDefined());
    const signal = request(fetchMock, '/api/v1/collaborations/co1')?.[1]?.signal;
    expect(signal?.aborted).toBe(false);
    fireEvent.click(screen.getByRole('link', { name: '切到项目 B' }));
    expect(await screen.findByText('项目 B 的协作议题')).toBeTruthy();
    expect(signal?.aborted).toBe(true);
    await act(async () => pending.respond({ collaboration_id: 'co1', project_id: 'p1', messages: [{ content: '项目 A 的协作正文' }] }));
    expect(screen.queryByText(/项目 A 的协作正文/)).toBeNull();
    expect(screen.queryByText('统一交付口径')).toBeNull();
  });

  it('does not show an original collaboration record from a different project', async () => {
    installMock({
      '/api/v1/collaborations/co1': { collaboration_id: 'co1', project_id: 'p2', messages: [{ content: '其他项目的协作正文' }] },
    });
    renderWorkspace('collaboration');
    await screen.findByText('统一交付口径');
    const details = openCollaborationDetails();
    fireEvent.click(details.getByRole('button', { name: '打开协作原始记录' }));
    expect(await details.findByRole('alert')).toBeTruthy();
    expect(details.queryByText(/其他项目的协作正文/)).toBeNull();
  });

  it('shows an unverified collaboration conclusion outside technical details', async () => {
    installMock({
      '/api/v1/projects/p1/collaborations': [{
        collaboration_id: 'co2', topic: '交付复核', status: 'RESOLVED', conclusion_status: 'UNVERIFIED', participant_node_ids: ['n1', 'n2'],
      }],
    });
    renderWorkspace('collaboration');
    expect((await screen.findByText('结论待核验')).closest('details')).toBeNull();
  });

  it('runs a routine through its existing schedule', async () => {
    const fetchMock = installMock();
    renderWorkspace('routines');
    const run = await screen.findByRole('button', { name: '立即运行' });
    await waitFor(() => expect((run as HTMLButtonElement).disabled).toBe(false));
    expect(screen.getByText('未启用 · 已设置运行时间')).toBeTruthy();
    const schedule = screen.getByText('17 8 * * *');
    expect(schedule.closest('details')?.open).toBe(false);
    fireEvent.click(run);
    await waitFor(() => expect(request(fetchMock, '/api/v1/routines/r1/run')?.[1]?.method).toBe('POST'));
    expect(JSON.parse(String(request(fetchMock, '/api/v1/routines/r1/run')?.[1]?.body))).toEqual({});
    expect((await screen.findByText(/生成的报告尚未经过人工抽查/)).closest('details')).toBeNull();
  });

  it('shows the earliest valid next run among enabled schedules for the same routine', async () => {
    installMock({
      '/api/v1/projects/p1/routines': [{ routine_id: 'r1', name: '每日简报', enabled: true, version: 1 }],
      '/api/v1/projects/p1/schedules': [
        { schedule_id: 'early', routine_id: 'r1', enabled: true, next_run_at: '2099-01-01T08:00:00+08:00' },
        { schedule_id: 'ignored-invalid', routine_id: 'r1', enabled: true, next_run_at: 'invalid' },
        { schedule_id: 'ignored-disabled', routine_id: 'r1', enabled: false, next_run_at: '2098-12-31T21:00:00Z' },
        { schedule_id: 'another-routine', routine_id: 'r2', enabled: true, next_run_at: '2098-12-31T22:00:00Z' },
        { schedule_id: 'latest-created', routine_id: 'r1', enabled: true, next_run_at: '2099-01-01T02:00:00Z' },
      ],
    });
    const { container } = renderWorkspace('routines');
    await waitFor(() => expect(container.querySelector('time')?.dateTime).toBe('2099-01-01T00:00:00.000Z'));
  });

  it('does not promise a later run while another enabled schedule is already due', async () => {
    installMock({
      '/api/v1/projects/p1/schedules': [
        { schedule_id:'overdue', routine_id:'r1', enabled:true, next_run_at:'2020-01-01T02:00:00Z', missed_policy:'run_once' },
        { schedule_id:'later', routine_id:'r1', enabled:true, next_run_at:'2099-01-01T02:00:00Z' },
      ],
    });
    const {container} = renderWorkspace('routines');
    await screen.findByText(/已启用 · 已设置运行时间/);
    expect(container.querySelector('time')).toBeNull();
    expect(screen.getByText(/有安排已到时间/)).toBeTruthy();
  });

  it('can stop an active schedule without enabling the disabled schedules first', async () => {
    const fetchMock = installMock({
      '/api/v1/projects/p1/schedules': [
        { schedule_id: 'active', routine_id: 'r1', enabled: true, next_run_at: '2099-01-01T02:00:00Z' },
        { schedule_id: 'disabled', routine_id: 'r1', enabled: false },
      ],
    });
    renderWorkspace('routines');
    const stop = await screen.findByRole('button', {name: '全部停用'});
    expect(screen.getByText(/部分启用/)).toBeTruthy();
    expect(screen.getByRole('button', {name: '全部启用'})).toBeTruthy();
    fireEvent.click(stop);
    await waitFor(() => expect(request(fetchMock, '/api/v1/routines/r1')?.[1]?.method).toBe('PATCH'));
    expect(JSON.parse(String(request(fetchMock, '/api/v1/routines/r1')?.[1]?.body))).toEqual({enabled:false,expected_version:1});
  });

  it('stops presenting a passed time as the next run while the page remains open', async () => {
    const due = Date.now() + 3600000;
    const rows = [{schedule_id:'active', routine_id:'r1', enabled:true, next_run_at:new Date(due).toISOString()}];
    const fetchMock = installMock({
      '/api/v1/projects/p1/schedules': rows,
      '/api/v1/projects/p1/routines': [{routine_id:'r1',name:'每日简报',enabled:true,version:1}],
    });
    vi.useFakeTimers({ toFake:['Date','setInterval','clearInterval'] });
    try {
      const {container} = renderWorkspace('routines');
      await waitFor(() => expect(container.querySelector('time')).toBeTruthy());
      const endpoint = '/api/v1/projects/p1/schedules';
      const count = () => fetchMock.mock.calls.filter(([path]) => path === endpoint).length;
      const before = count();
      vi.setSystemTime(due + 1);
      await act(async () => { await vi.advanceTimersByTimeAsync(31000); });
      expect(container.querySelector('time')).toBeNull();
      expect(count()).toBeGreaterThan(before);
    } finally { vi.useRealTimers(); }
  });

  it('corrects memory with an optimistic-lock version', async () => {
    const fetchMock = installMock();
    renderWorkspace('memory');
    fireEvent.click(await screen.findByRole('button', { name: '纠正' }));
    fireEvent.change(screen.getByLabelText('纠正后的记忆'), { target: { value: '已确认的新偏好' } });
    fireEvent.click(screen.getByRole('button', { name: '保存纠正' }));
    await waitFor(() => expect(request(fetchMock, '/api/v1/memories/m1/correct')?.[1]?.method).toBe('POST'));
    expect(JSON.parse(String(request(fetchMock, '/api/v1/memories/m1/correct')?.[1]?.body))).toEqual({ statement: '已确认的新偏好', expected_version: 1 });
  });

  it('evaluates a learning candidate against a selected suite', async () => {
    const fetchMock = installMock();
    renderWorkspace('learning');
    const run = await screen.findByRole('button', { name: '运行五类测试' });
    await waitFor(() => expect((run as HTMLButtonElement).disabled).toBe(false));
    fireEvent.click(run);
    await waitFor(() => expect(request(fetchMock, '/api/v1/learning/candidates/c1/evaluate')?.[1]?.method).toBe('POST'));
    expect(JSON.parse(String(request(fetchMock, '/api/v1/learning/candidates/c1/evaluate')?.[1]?.body))).toEqual({ suite_id: 'suite1' });
  });

  it('does not present failed tests or pending human review as a pass', async () => {
    installMock({
      '/api/v1/projects/p1/learning': [{
        candidate_id: 'c1', title: '小范围改进', status: 'REJECTED', proposed_steps: ['trim_names'], evaluation_run_id: 'eval1',
      }],
      '/api/v1/projects/p1/evaluations': [{ run_id: 'eval1', status: 'FAILED' }],
    });
    renderWorkspace('learning');
    expect((await screen.findByText('测试未通过')).closest('details')).toBeNull();
    expect((await screen.findByText('最近一次自动测试：未通过')).closest('details')).toBeNull();
    expect(screen.getByText(/自动测试结果未经人工抽查/)).toBeTruthy();
    expect(screen.getByText('trim_names').closest('details')?.open).toBe(false);
  });

  it('submits a side-effect-free permission simulation', async () => {
    const fetchMock = installMock();
    renderWorkspace('permissions');
    await screen.findByRole('option', { name: '根协调者' });
    fireEvent.click(screen.getByRole('button', { name: '模拟权限检查' }));
    await waitFor(() => expect(request(fetchMock, '/api/v1/permissions/check')?.[1]?.method).toBe('POST'));
    expect(JSON.parse(String(request(fetchMock, '/api/v1/permissions/check')?.[1]?.body))).toEqual({
      node_id: 'n1', capability: 'artifact.read', action: 'read', resource: 'project/p1', params: {}, environment: 'local',
    });
  });

  it('keeps the authorization decision and reason visible while hiding technical fields', async () => {
    const fetchMock = installMock({
      '/api/v1/permissions/check': { decision: 'DENY', reason_code: 'CAPABILITY_NOT_DELEGATED' },
    });
    renderWorkspace('permissions');
    await screen.findByRole('option', { name: '根协调者' });
    const customConditions = screen.getByText('技术详情与自定义条件').closest('details')!;
    expect(customConditions.open).toBe(false);
    fireEvent.click(screen.getByRole('button', { name: '模拟权限检查' }));
    const result = await screen.findByRole('status');
    expect(result.textContent).toContain('拒绝读取');
    expect(result.textContent).toContain('该角色当前没有获授所选能力。');
    expect(result.closest('details')).toBeNull();
    expect(screen.getByText('CAPABILITY_NOT_DELEGATED').closest('details')?.open).toBe(false);
    expect(fetchMock.mock.calls.filter(([, init]) => init?.method === 'POST').map(([url]) => url)).toEqual(['/api/v1/permissions/check']);

    fireEvent.click(within(customConditions).getByText('技术详情与自定义条件'));
    fireEvent.change(screen.getByLabelText('资源路径'), { target: { value: 'project/p1/other' } });
    expect(screen.queryByRole('status')).toBeNull();
    expect(screen.getByText(/使用下方填写的自定义条件/)).toBeTruthy();
  });

  it('revokes the current device with authentication and If-Match', async () => {
    sessionStorage.setItem('ceo-agent-device-token', 'test-session');
    sessionStorage.setItem('ceo-agent-device-id', 'd1');
    const fetchMock = installMock();
    renderWorkspace('settings');
    const revoke = await screen.findByRole('button', { name: '撤销此设备' });
    expect(screen.getByText('d1').closest('details')?.open).toBe(false);
    expect(screen.queryByText('test-session')).toBeNull();
    fireEvent.click(revoke);
    await waitFor(() => expect(request(fetchMock, '/api/v1/identity/devices/d1/revoke')?.[1]?.method).toBe('POST'));
    const init = request(fetchMock, '/api/v1/identity/devices/d1/revoke')?.[1];
    expect(init?.headers).toMatchObject({ 'X-Device-Token': 'test-session', 'If-Match': '2' });
    await screen.findByRole('button', { name: '注册此浏览器' });
    expect(fetchMock.mock.calls.filter(([url]) => String(url) === '/api/v1/identity/devices')).toHaveLength(1);
  });

  it('creates a backup and runs an isolated restore drill', async () => {
    const fetchMock = installMock({
      '/api/v1/system/backups': [{ backup_id: 'b1', status: 'CREATED', version: 1 }],
      '/api/v1/system/backups/b1/restore-drill': { status: 'PASSED', scope: 'local isolated restore' },
    });
    renderWorkspace('settings');
    fireEvent.click(await screen.findByRole('button', { name: '创建本地备份' }));
    await waitFor(() => expect(fetchMock).toHaveBeenCalledWith('/api/v1/system/backups', expect.objectContaining({ method: 'POST' })));
    fireEvent.click(await screen.findByRole('button', { name: '隔离恢复演练' }));
    await waitFor(() => expect(request(fetchMock, '/api/v1/system/backups/b1/restore-drill')?.[1]?.method).toBe('POST'));
    expect((await screen.findByText(/隔离恢复演练：通过。演练未经过人工抽查/)).closest('details')).toBeNull();
    expect(screen.getByText('local isolated restore').closest('details')?.open).toBe(false);
    expect(screen.getByText(/本地备份未加密/).closest('details')).toBeNull();
  });
});
