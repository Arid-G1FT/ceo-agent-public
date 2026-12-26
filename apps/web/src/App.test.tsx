// @vitest-environment jsdom
import { afterEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter } from 'react-router-dom';
import App from './App';

class EventSourceStub extends EventTarget {
  onopen: (() => void) | null = null;
  onmessage: ((event: MessageEvent) => void) | null = null;
  onerror: (() => void) | null = null;
  close() {}
}

vi.stubGlobal('EventSource', EventSourceStub);
const defaultFetch = vi.fn((input: RequestInfo | URL) => {
  const url = String(input);
  let body: unknown = [];
  if (url === '/api/v1/projects') body = [];
  if (url === '/api/v1/provider/status') body = { provider: 'kimi-code', mode: 'real' };
  return Promise.resolve(new Response(JSON.stringify(body), { status: 200, headers: { 'Content-Type': 'application/json' } }));
});
vi.stubGlobal('fetch', defaultFetch);

function renderApp(path: string) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(<QueryClientProvider client={client}><MemoryRouter initialEntries={[path]}><App /></MemoryRouter></QueryClientProvider>);
}

afterEach(() => { cleanup(); vi.stubGlobal('fetch', defaultFetch); });

describe('four console entries', () => {
  it.each([
    ['/chat', '从目标开始。'],
    ['/briefing', '先从一个目标开始'],
    ['/decisions', '待我决定'],
    ['/delivery', '可信交付'],
    ['/projects/new', '创建项目'],
  ])('renders %s without static business records', async (path, heading) => {
    renderApp(path);
    expect(await screen.findByRole('heading', { name: heading, level: 1 })).toBeTruthy();
  });
});

const project = { project_id: 'p1', title: '项目简报', goal: '整理资料', status: 'ACTIVE', metadata: {} };

function mockRecords(records: Record<string, unknown>) {
  vi.stubGlobal('fetch', async (path: string) => Response.json(path === '/api/v1/projects' ? [project] : records[path] ?? []));
}

it('uses the matching work order for a delivery and preserves its download and trace', async () => {
  const artifactId = 'artifact-identifier-00000000000001';
  const runId = 'run-identifier-00000000000001';
  const hash = 'a'.repeat(64);
  mockRecords({
    '/api/v1/projects/p1/tasks': [{ task_id: 't1', project_id: 'p1', title: '整理交接材料', status: 'UNVERIFIED', attempt_ids: [runId] }],
    '/api/v1/projects/p1/artifacts': [
      { artifact_id: artifactId, attempt_id: runId, name: 'g1.json', content_type: 'application/json', access_scope: 'PROJECT', version: '1', sha256: hash, review_status: 'PENDING' },
      { artifact_id: 'orphan-artifact', attempt_id: 'unmatched-run', name: 'g2.json', content_type: 'application/json', access_scope: 'PRIVATE', version: '2', sha256: 'b'.repeat(64), review_status: 'AI_REVIEWED' },
    ],
  });
  renderApp('/delivery?project=p1');
  expect(await screen.findByRole('heading', { name: '整理交接材料', level: 2 })).toBeTruthy();
  expect(screen.getByText('暂未确认复核结果，交付仍待验证。').closest('details')).toBeNull();
  expect(screen.getByText(/访问范围 仅本项目/)).toBeTruthy();
  expect(screen.getByRole('link', { name: '下载交付物' }).getAttribute('href')).toBe(`/api/v1/artifacts/${artifactId}/download`);
  const details = screen.getByText('查看核对记录').closest('details')!;
  expect(details.open).toBe(false);
  for (const rawValue of ['g1.json', runId, hash]) expect(screen.getByText(rawValue).closest('details')).toBe(details);
  fireEvent.click(details.querySelector('summary')!);
  expect(details.open).toBe(true);
  fireEvent.click(screen.getByRole('button', { name: /工单来源待核对/ }));
  expect(screen.getByRole('heading', { name: '工单交付', level: 2 })).toBeTruthy();
  expect(screen.getByText('AI 已复核，未经人工抽验。').closest('details')).toBeNull();
  expect(screen.getByText('g2.json').closest('details')?.open).toBe(false);
});

it('shows who needs to decide and keeps the exact request behind technical details', async () => {
  mockRecords({
    '/api/v1/decisions?project_id=p1': [{
      decision_id: 'decision-identifier-00000000001', project_id: 'p1', decision_type: 'APPROVAL', status: 'PENDING',
      requested_action: { title: '批准读取项目资料', capability: 'files.read', resource_path: 'project/p1', reason: '整理简报需要读取本项目资料。' },
      reason: '',
    }],
  });
  renderApp('/decisions?project=p1');
  expect(await screen.findByRole('heading', { name: '批准读取项目资料', level: 2 })).toBeTruthy();
  expect(screen.getByText('整理简报需要读取本项目资料。').closest('details')).toBeNull();
  expect(screen.getByText('批准只授予本次请求中的权限。拒绝则不会授权本次动作。')).toBeTruthy();
  expect(screen.getByRole('button', { name: '批准请求' })).toBeTruthy();
  expect(screen.queryByRole('button', { name: '批准并恢复' })).toBeNull();
  const raw = screen.getByText(/"capability": "files.read"/);
  const details = raw.closest('details')!;
  expect(details.open).toBe(false);
  fireEvent.click(screen.getByText('技术详情'));
  expect(details.open).toBe(true);
  expect(details.textContent).toContain('decision-identifier-00000000001');
});

it('shows both reassignment and resume effects before approval, including the effective grant', async () => {
  mockRecords({
    '/api/v1/decisions?project_id=p1': [{
      decision_id: 'change-owner', project_id: 'p1', decision_type: 'REASSIGN', status: 'PENDING', attempt_id: 'resume-1',
      requested_action: { title: '调整校对安排', node_id: '校对岗', new_owner: '小陈', capability: 'files.read',
        resource_path: 'team/reports', params: { format: 'PDF' } },
    }],
  });
  renderApp('/decisions?project=p1');
  const approve = await screen.findByRole('button', { name: '批准改派并恢复' });
  for (const value of ['校对岗', '小陈', '读取文件', 'team/reports', 'PDF']) {
    const field = screen.getByText(value, { exact: true });
    expect(field.closest('details')).toBeNull();
    expect(field.compareDocumentPosition(approve) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  }
  expect(screen.getByText(/继续这次执行.*可能产生费用/).closest('details')).toBeNull();
});

it('counts only pending decisions for the selected project that are still in date', async () => {
  const decision = { status: 'PENDING', decision_type: 'APPROVAL', requested_action: {} };
  mockRecords({
    '/api/v1/decisions?project_id=p1': [
      { ...decision, project_id: 'p1', decision_id: 'in-date' },
      { ...decision, project_id: 'p1', decision_id: 'expired', expires_at: '2001-01-01T00:00:00Z' },
      { ...decision, project_id: 'p2', decision_id: 'foreign' },
    ],
  });
  renderApp('/briefing?project=p1');
  expect(await screen.findByRole('link', { name: /1 条待决策/ })).toBeTruthy();
  expect(document.querySelector('.metric-attention strong')?.textContent).toBe('1');
});

it('drops batch results and diagnostics when switching projects', async () => {
  const projects = [project, { ...project, project_id: 'p2', title: '下一份项目' }];
  vi.stubGlobal('fetch', async (path: string) => {
    if (path === '/api/v1/projects') return Response.json(projects);
    if (path === '/api/v1/projects/p1/tasks') return Response.json([
      { task_id: 'one', project_id: 'p1', title: '整理输入', status: 'READY', attempt_ids: [] },
    ]);
    if (path === '/api/v1/projects/p1/attempts:run-ready') return Response.json({ errors: [{ task_id: 'p1-private' }] });
    return Response.json([]);
  });
  renderApp('/briefing?project=p1');
  fireEvent.click(await screen.findByRole('button', { name: '并行执行就绪任务' }));
  fireEvent.click(screen.getByRole('button', { name: '确认调用 Kimi' }));
  expect(await screen.findByText(/p1-private/)).toBeTruthy();
  fireEvent.change(screen.getByLabelText('当前项目'), { target: { value: 'p2' } });
  expect(await screen.findByRole('heading', { name: '下一份项目' })).toBeTruthy();
  expect(screen.queryByText(/p1-private/)).toBeNull();
  expect(screen.queryByText(/张工单返回错误/)).toBeNull();
});
