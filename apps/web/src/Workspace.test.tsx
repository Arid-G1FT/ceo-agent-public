// @vitest-environment jsdom
import { afterEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import WorkspacePage from './WorkspacePage';

const projectId = 'p1';
const node = {
  node_id: 'n1', project_id: projectId, title: '根协调者', role: 'CEO',
  parent_node_id: null, status: 'ACTIVE', version: 1,
};

function response(body: unknown, status = 200) {
  return Promise.resolve(new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } }));
}

function installMock(overrides: Record<string, unknown> = {}) {
  const fetchMock = vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    if (url in overrides) {
      const value = overrides[url];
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

function renderWorkspace(section: string) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(<QueryClientProvider client={client}><MemoryRouter initialEntries={[`/workspace/${section}?project=${projectId}`]}>
    <Routes><Route path="/workspace/:section" element={<WorkspacePage />} /></Routes>
  </MemoryRouter></QueryClientProvider>);
}

function request(fetchMock: ReturnType<typeof installMock>, url: string) {
  return fetchMock.mock.calls.filter(([input]) => String(input) === url).at(-1);
}

afterEach(() => {
  cleanup();
  sessionStorage.clear();
  vi.unstubAllGlobals();
});

describe('advanced workspace', () => {
  it('shows responsibility hierarchy and a textual DAG from real records', async () => {
    installMock();
    renderWorkspace('organization');
    expect(await screen.findByRole('heading', { name: '团队分工', level: 1 })).toBeTruthy();
    expect(await screen.findByText('根协调者')).toBeTruthy();
    expect(screen.getByRole('list', { name: '团队角色列表' })).toBeTruthy();
    expect(screen.getByText('未登记上级')).toBeTruthy();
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
    installMock();
    renderWorkspace('collaboration');
    expect(await screen.findByText('统一交付口径')).toBeTruthy();
    expect(screen.getByText('2 位参与者 · 开放讨论')).toBeTruthy();
    expect(screen.getByText(/这里显示登记的参与人数和议题状态/)).toBeTruthy();
    expect(screen.queryByText(/正在发言/)).toBeNull();
    const id = screen.getByText('co1');
    const details = id.closest('details')!;
    expect(details.open).toBe(false);
    fireEvent.click(within(details).getByText('技术详情'));
    expect(details.open).toBe(true);
    expect(within(details).getByRole('link', { name: '打开协作原始记录' }).getAttribute('href')).toBe('/api/v1/collaborations/co1');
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
