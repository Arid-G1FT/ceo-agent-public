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
