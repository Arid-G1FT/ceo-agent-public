// @vitest-environment jsdom
import { afterEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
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
    expect(await screen.findByRole('heading', { name: '组织与责任' })).toBeTruthy();
    expect(await screen.findByText('根协调者')).toBeTruthy();
    expect(screen.getByRole('list', { name: '责任节点列表' })).toBeTruthy();
    expect(screen.getByText('根节点 · 无上级')).toBeTruthy();
  });

  it('shows real collaborations without inventing participant activity', async () => {
    installMock();
    renderWorkspace('collaboration');
    expect(await screen.findByText('统一交付口径')).toBeTruthy();
    expect(screen.getByText(/消息与结论需打开后端记录核对/)).toBeTruthy();
  });

  it('runs a routine through its existing schedule', async () => {
    const fetchMock = installMock();
    renderWorkspace('routines');
    fireEvent.click(await screen.findByRole('button', { name: '立即运行' }));
    await waitFor(() => expect(request(fetchMock, '/api/v1/routines/r1/run')?.[1]?.method).toBe('POST'));
    expect(JSON.parse(String(request(fetchMock, '/api/v1/routines/r1/run')?.[1]?.body))).toEqual({});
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
    fireEvent.click(await screen.findByRole('button', { name: '运行五类评测' }));
    await waitFor(() => expect(request(fetchMock, '/api/v1/learning/candidates/c1/evaluate')?.[1]?.method).toBe('POST'));
    expect(JSON.parse(String(request(fetchMock, '/api/v1/learning/candidates/c1/evaluate')?.[1]?.body))).toEqual({ suite_id: 'suite1' });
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

  it('revokes the current device with authentication and If-Match', async () => {
    sessionStorage.setItem('ceo-agent-device-token', 'test-session');
    sessionStorage.setItem('ceo-agent-device-id', 'd1');
    const fetchMock = installMock();
    renderWorkspace('settings');
    fireEvent.click(await screen.findByRole('button', { name: '撤销此设备' }));
    await waitFor(() => expect(request(fetchMock, '/api/v1/identity/devices/d1/revoke')?.[1]?.method).toBe('POST'));
    const init = request(fetchMock, '/api/v1/identity/devices/d1/revoke')?.[1];
    expect(init?.headers).toMatchObject({ 'X-Device-Token': 'test-session', 'If-Match': '2' });
    await screen.findByRole('button', { name: '注册此浏览器' });
    expect(fetchMock.mock.calls.filter(([url]) => String(url) === '/api/v1/identity/devices')).toHaveLength(1);
  });

  it('creates a backup and runs an isolated restore drill', async () => {
    const fetchMock = installMock({
      '/api/v1/system/backups': [{ backup_id: 'b1', status: 'CREATED', version: 1 }],
    });
    renderWorkspace('settings');
    fireEvent.click(await screen.findByRole('button', { name: '创建本地备份' }));
    await waitFor(() => expect(fetchMock).toHaveBeenCalledWith('/api/v1/system/backups', expect.objectContaining({ method: 'POST' })));
    fireEvent.click(await screen.findByRole('button', { name: '隔离恢复演练' }));
    await waitFor(() => expect(request(fetchMock, '/api/v1/system/backups/b1/restore-drill')?.[1]?.method).toBe('POST'));
  });
});
