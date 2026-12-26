// @vitest-environment jsdom
import { afterEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter } from 'react-router-dom';
import App from './App';

class EventSourceStub {
  static latest: EventSourceStub;
  onopen: (() => void) | null = null;
  onerror: (() => void) | null = null;
  listeners = new Map<string, (event: MessageEvent) => void>();
  constructor() { EventSourceStub.latest = this; }
  addEventListener(name: string, listener: (event: MessageEvent) => void) { this.listeners.set(name, listener); }
  close() {}
}
vi.stubGlobal('EventSource', EventSourceStub);

const project = { project_id: 'p1', title: 'Demo', goal: 'Deliver a brief', status: 'ACTIVE' };
const task = { task_id: 't1', project_id: 'p1', title: 'Write brief', description: 'One page', status: 'READY', attempt_ids: [] };
const attempt = {
  attempt_id: 'a1', task_id: 't1', execution_round_seq: 1, status: 'COMPLETED',
  provider: 'kimi', model: 'kimi-code/k3', artifact_ids: ['f1'], evidence_ids: [] as string[], receipt_status: 'VALID',
};

function response(body: unknown) {
  return Promise.resolve(new Response(JSON.stringify(body), { status: 200, headers: { 'Content-Type': 'application/json' } }));
}

function installMock(currentAttempt: typeof attempt & { session_id?: string } = attempt, currentTasks: unknown[] | null = null, activeProject: typeof project & {metadata?:object} = project) {
  const fetchMock = vi.fn((input: RequestInfo | URL, _init?: RequestInit) => {
    const url = String(input);
    if (url === '/api/v1/projects') return response([activeProject]);
    if (url === '/api/v1/projects/p1/tasks') return response(currentTasks ?? [{ ...task, attempt_ids: ['a1'] }]);
    if (url === '/api/v1/attempts/a1') return response(currentAttempt);
    if (url === '/api/v1/projects/p1/artifacts') return response(currentAttempt.artifact_ids.map((id, index) => ({
      artifact_id: id, attempt_id: currentAttempt.attempt_id,
      evidence_ids: index === 0 ? currentAttempt.evidence_ids : [],
    })));
    if (url === '/api/v1/provider/status') return response({ provider: 'Kimi Code CLI', mode: 'real' });
    if (url === '/api/v1/projects/p1/events') return response({ items: [{ event_id: 'old-event', project_id: 'p1', event_type: 'PROJECT_CREATED', payload: {}, created_at: '2026-11-15T00:00:00Z' }] });
    return response([]);
  });
  vi.stubGlobal('fetch', fetchMock);
  return fetchMock;
}

function renderApp() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(<QueryClientProvider client={client}><MemoryRouter initialEntries={['/briefing?project=p1']}><App /></MemoryRouter></QueryClientProvider>);
}

afterEach(cleanup);

describe('task execution controls', () => {
  it('explains the plan sizes and that planning does not execute work', async () => {
    installMock(attempt, []);
    renderApp();
    const simple = await screen.findByRole('button', { name: '生成最小计划' });
    const multi = screen.getByRole('button', { name: '生成多角色计划' });
    const actions = simple.closest('.heading-actions')!;
    expect(actions.contains(multi)).toBe(true);
    expect(actions.textContent).toMatch(/1\s*张工单/);
    expect(actions.textContent).toMatch(/3\s*张工单/);
    expect(actions.textContent).toMatch(/先.*研究.*汇总/);
    expect(actions.textContent).toMatch(/不.*执行/);
  });

  it('keeps each execution source visible in history and follows the selected record', async () => {
    const runs = [
      { ...attempt, attempt_id: 'a1', execution_round_seq: 1, provider: 'fake' },
      { ...attempt, attempt_id: 'a2', execution_round_seq: 2, provider: 'kimi' },
      { ...attempt, attempt_id: 'a3', execution_round_seq: 3, provider: 'host' },
      { ...attempt, attempt_id: 'a4', execution_round_seq: 4, provider: 'other' },
      { ...attempt, attempt_id: 'a5', execution_round_seq: 5, provider: undefined },
    ];
    installMock(attempt, [{ ...task, status: 'UNVERIFIED', attempts: runs }]);
    renderApp();
    const current = await screen.findByRole('region', { name: '本次执行' });
    await waitFor(() => expect(current.textContent).toContain('第 5 次执行'));
    expect(current.textContent).toContain('来源未知');
    fireEvent.click(screen.getByText('查看以往执行'));
    const history = screen.getByText('查看以往执行').closest('details')!;
    const labels = ['模拟执行', 'Kimi 执行', '团队执行', '来源未知', '来源未知'];
    const buttons = history.querySelectorAll('ol button');
    expect(buttons).toHaveLength(5);
    labels.forEach((label, index) => {
      expect(buttons[index].textContent).toContain(label);
      fireEvent.click(buttons[index]);
      expect(current.textContent).toContain(label);
    });
  });

  it('explains simulation before execution', async () => {
    installMock(attempt, [task]);
    renderApp();
    const button = await screen.findByRole('button', { name: '模拟执行' });
    expect(button.parentElement?.textContent).toMatch(/模拟.*不.*调用\s*Kimi/);
  });
  it('requests a local multi-role DAG for a complex goal', async () => {
    const fetchMock = installMock(attempt, []);
    renderApp();
    fireEvent.click(await screen.findByRole('button', { name: '生成多角色计划' }));
    await waitFor(() => expect(fetchMock).toHaveBeenCalledWith('/api/v1/projects/p1/plan', expect.objectContaining({ method: 'POST' })));
    const call = fetchMock.mock.calls.find(([url]) => String(url) === '/api/v1/projects/p1/plan');
    expect(JSON.parse(String(call?.[1]?.body))).toEqual({ complex: true });
  });

  it('guides a team-managed submission back to the original conversation without offering local reruns', async () => {
    const run = { ...attempt, status:'SUBMITTED', provider:'host', review_id:'r1' };
    installMock(run, [{ ...task, status:'UNVERIFIED', attempt_ids:['a1'] }]);
    renderApp();
    await screen.findByText(/第 1 次执行/);
    expect(screen.queryAllByText(/再次模拟执行|用 Kimi 重新执行/)).toHaveLength(0);
    expect(screen.getByText(/原工作对话.*重新接单/)).toBeTruthy();
  });

  it.each([
    ['CANCELLED', /前置工单已取消/],
    ['READY', /等前置工单全部完成后/],
  ] as const)('routes managed dependencies to the original conversation (%s)', async (status, reason) => {
    installMock(attempt, [
      { ...task, task_id: 't2', title: '汇总', dependencies: ['t1'] },
      { ...task, status },
    ], { ...project, metadata: { execution_mode: 'host' } });
    renderApp();
    const instruction = await screen.findByText(reason);
    expect(instruction.textContent).toContain('原工作对话');
    expect(screen.queryByText(/等待团队接单/)).toBeNull();
    expect(screen.queryAllByText(/并行执行就绪任务|Kimi 真实执行|模拟执行/)).toHaveLength(0);
  });

  it('does not offer individual or batch Kimi execution before a managed order is claimed', async () => {
    installMock(attempt, [task], { ...project, metadata:{execution_mode:'host'} });
    renderApp();
    await screen.findByText('接下来做什么');
    expect(screen.queryAllByText(/并行执行就绪任务|Kimi 真实执行|模拟执行/)).toHaveLength(0);
    expect(screen.getByText(/原工作对话.*接单/)).toBeTruthy();
  });

  it('does not claim the team is waiting to take a submitted task when its history is unavailable', async () => {
    const fetchMock = installMock(attempt, [{...task,status:'UNVERIFIED',attempt_ids:['a1']}],
      { ...project, metadata:{execution_mode:'host'} });
    const ordinary = fetchMock.getMockImplementation()!;
    fetchMock.mockImplementation((url, options) => String(url) === '/api/v1/attempts/a1'
      ? Promise.resolve(new Response('{}',{status:503})) : ordinary(url,options));
    renderApp();
    await screen.findByText('数据未能载入');
    expect(screen.queryByText(/等待团队接单/)).toBeNull();
    expect(screen.getByText(/请先核实项目和执行记录/)).toBeTruthy();
  });

  it('submits a real provider selection to the backend', async () => {
    const fetchMock = installMock();
    renderApp();
    const button = await screen.findByRole('button', { name: '用 Kimi 重新执行' });
    fireEvent.click(button);
    expect(screen.getByText(/消耗账号用量，可能产生费用/)).toBeTruthy();
    expect(screen.getByText(/前置工单.*交付文件全文.*仅本项目/)).toBeTruthy();
    expect(fetchMock).not.toHaveBeenCalledWith('/api/v1/tasks/t1/attempts', expect.objectContaining({ method: 'POST' }));
    fireEvent.click(screen.getByRole('button', { name: '确认调用 Kimi' }));
    await waitFor(() => expect(fetchMock).toHaveBeenCalledWith('/api/v1/tasks/t1/attempts', expect.objectContaining({ method: 'POST' })));
    const call = fetchMock.mock.calls.find(([url]) => String(url) === '/api/v1/tasks/t1/attempts');
    expect(JSON.parse(String(call?.[1]?.body))).toEqual({ provider: 'kimi' });
  });

  it('submits ready tasks for real parallel execution', async () => {
    const fetchMock = installMock();
    renderApp();
    const button = await screen.findByRole('button', { name: '并行执行就绪任务' });
    fireEvent.click(button);
    expect(screen.getByText(/当前有 1 张工单显示就绪.*把内容发送给 Kimi/)).toBeTruthy();
    expect(screen.getByText(/前置工单.*交付文件全文.*仅本项目/)).toBeTruthy();
    expect(fetchMock).not.toHaveBeenCalledWith('/api/v1/projects/p1/attempts:run-ready', expect.objectContaining({ method: 'POST' }));
    fireEvent.click(screen.getByRole('button', { name: '确认调用 Kimi' }));
    await waitFor(() => expect(fetchMock).toHaveBeenCalledWith('/api/v1/projects/p1/attempts:run-ready', expect.objectContaining({ method: 'POST' })));
    const call = fetchMock.mock.calls.find(([url]) => String(url) === '/api/v1/projects/p1/attempts:run-ready');
    expect(JSON.parse(String(call?.[1]?.body))).toEqual({ provider: 'kimi' });
  });

  it.each([
    ['READY', 'READY', 2],
    ['DONE', 'READY', 1],
    ['DONE', 'DONE', 1],
  ])('counts only READY work with DONE dependencies (%s, %s)', async (first, second, expected) => {
    const tasks = [
      { ...task, task_id: 't1', title: '上游一', status: first },
      { ...task, task_id: 't2', title: '上游二', status: second },
      { ...task, task_id: 't3', title: '汇总', dependencies: ['t1', 't2'] },
    ];
    const request = installMock(attempt, tasks);
    renderApp();
    fireEvent.click(await screen.findByRole('button', { name: '并行执行就绪任务' }));
    expect(screen.getByText(new RegExp(`当前有 ${expected} 张工单`))).toBeTruthy();
    expect(screen.getByText(/消耗账号用量，可能产生费用/)).toBeTruthy();
    expect(request).not.toHaveBeenCalledWith('/api/v1/projects/p1/attempts:run-ready', expect.objectContaining({ method: 'POST' }));
  });

  it('does not offer batch or individual execution when the only READY task is waiting on a dependency', async () => {
    const request = installMock(attempt, [
      { ...task, task_id: 't3', title: '汇总', dependencies: ['t1'] },
      { ...task, task_id: 't1', title: '前置工单', status: 'IN_PROGRESS' },
    ]);
    renderApp();
    await screen.findByRole('heading', { name: '汇总', level: 2 });
    await waitFor(() => expect(screen.getByText('接下来做什么')).toBeTruthy());
    expect(screen.getByText(/等前置工单全部完成后/)).toBeTruthy();
    expect(screen.getByText('等待处理').nextElementSibling?.textContent).toBe('1');
    expect(screen.queryByRole('button', { name: '并行执行就绪任务' })).toBeNull();
    expect(screen.queryByRole('button', { name: '模拟执行' })).toBeNull();
    expect(screen.queryByRole('button', { name: 'Kimi 真实执行' })).toBeNull();
    expect(screen.queryByRole('button', { name: '确认调用 Kimi' })).toBeNull();
    expect(request).not.toHaveBeenCalledWith('/api/v1/projects/p1/attempts:run-ready', expect.objectContaining({ method: 'POST' }));
  });

  it.each([
    ['cancelled', /前置工单已取消/],
    ['missing', /找不到前置工单/],
  ] as const)('explains a %s dependency without suggesting that waiting will unblock it', async (state, reason) => {
    const request = installMock(attempt, [
      { ...task, task_id: 't3', title: '汇总', dependencies: ['t1'] },
      ...(state === 'cancelled' ? [{ ...task, task_id: 't1', title: '原资料', status: 'CANCELLED' }] : []),
    ]);
    renderApp();
    await screen.findByRole('heading', { name: '汇总', level: 2 });
    expect(await screen.findByText(reason)).toBeTruthy();
    expect(screen.queryByText(/等前置工单全部完成后/)).toBeNull();
    expect(screen.queryByRole('button', { name: '并行执行就绪任务' })).toBeNull();
    expect(screen.queryByRole('button', { name: '模拟执行' })).toBeNull();
    expect(request).not.toHaveBeenCalledWith('/api/v1/projects/p1/attempts:run-ready', expect.objectContaining({ method: 'POST' }));
  });

  it('allows a READY work order once its dependency is DONE', async () => {
    installMock(attempt, [
      { ...task, task_id: 't3', title: '汇总', dependencies: ['t1'] },
      { ...task, task_id: 't1', title: '前置工单', status: 'DONE' },
    ]);
    renderApp();
    fireEvent.click(await screen.findByRole('button', { name: 'Kimi 真实执行' }));
    expect(screen.getByText(/消耗账号用量，可能产生费用/)).toBeTruthy();
    expect(screen.getByRole('button', { name: '确认调用 Kimi' })).toBeTruthy();
  });

  it.each(['ids', 'embedded'])('shows the first simulated result without a reload (%s)', async source => {
    const run = { ...attempt, provider: 'fake' };
    const fetchMock = installMock(run, [task]);
    const fallback = fetchMock.getMockImplementation()!;
    let submitted = false;
    fetchMock.mockImplementation((url, init) => {
      if (String(url) === '/api/v1/tasks/t1/attempts' && init?.method === 'POST') {
        submitted = true;
        return response(run);
      }
      if (String(url) === '/api/v1/projects/p1/tasks' && submitted) {
        const history = source === 'embedded' ? { attempts: [run] } : { attempt_ids: ['a1'] };
        return response([{ ...task, ...history, status: 'UNVERIFIED' }]);
      }
      return fallback(url, init);
    });
    renderApp();
    fireEvent.click(await screen.findByRole('button', { name: '模拟执行' }));
    expect(await screen.findByText('结果尚未验证。')).toBeTruthy();
    expect(await screen.findByText('第 1 次执行')).toBeTruthy();
    expect(screen.getByText('执行已结束')).toBeTruthy();
    expect(screen.getByText(/本次执行已生成文件/)).toBeTruthy();
    fireEvent.click(await screen.findByRole('button', { name: '校验并附证据' }));
    await waitFor(() => expect(fetchMock).toHaveBeenCalledWith('/api/v1/attempts/a1/evidence', expect.objectContaining({ method: 'POST' })));
    expect(fetchMock.mock.calls.filter(([url]) => String(url) === '/api/v1/tasks/t1/attempts')).toHaveLength(1);
  });

  it('binds local hash evidence to the latest attempt and artifact', async () => {
    const fetchMock = installMock();
    renderApp();
    fireEvent.click(await screen.findByRole('button', { name: '校验并附证据' }));
    expect((screen.getByRole('button', { name: '请 Kimi 复核' }) as HTMLButtonElement).disabled).toBe(true);
    await waitFor(() => expect(fetchMock).toHaveBeenCalledWith('/api/v1/attempts/a1/evidence', expect.objectContaining({ method: 'POST' })));
    const call = fetchMock.mock.calls.find(([url]) => String(url) === '/api/v1/attempts/a1/evidence');
    expect(JSON.parse(String(call?.[1]?.body)).artifact_id).toBe('f1');
  });

  it('does not offer a fresh check for a file whose evidence is already stored', async () => {
    installMock({ ...attempt, evidence_ids: ['e1'] });
    renderApp();
    expect(await screen.findByText(/本次文件已有校验记录/)).toBeTruthy();
    expect(screen.queryByRole('button', { name: '校验并附证据' })).toBeNull();
    expect(screen.getByRole('button', { name: '请 Kimi 复核' })).toBeTruthy();
  });

  it('keeps the latest file accessible when the attempt has several files and a partial record', async () => {
    const request = installMock({ ...attempt, artifact_ids: ['f1', 'f2'], evidence_ids: ['e1'] });
    renderApp();
    fireEvent.click(await screen.findByRole('button', { name: '补齐最新文件的校验记录' }));
    await waitFor(() => expect(request).toHaveBeenCalledWith('/api/v1/attempts/a1/evidence', expect.objectContaining({
      method: 'POST', body: expect.stringContaining('"artifact_id":"f2"'),
    })));
  });

  it('does not offer a duplicate check when all files have evidence', async () => {
    const artifacts = [{ artifact_id: 'f1', attempt_id: 'a1', evidence_ids: ['e1'] }, { artifact_id: 'f2', attempt_id: 'a1', evidence_ids: ['e2'] }];
    const request = installMock({ ...attempt, artifact_ids: ['f1', 'f2'], evidence_ids: artifacts.flatMap(item => item.evidence_ids) });
    const fallback = request.getMockImplementation()!;
    request.mockImplementation((url, init) => String(url) === '/api/v1/projects/p1/artifacts' ? response(artifacts) : fallback(url, init));
    renderApp();
    await waitFor(() => expect(request).toHaveBeenCalledWith('/api/v1/projects/p1/artifacts', expect.anything()));
    expect(await screen.findByText(/所有文件都有校验记录/)).toBeTruthy();
    expect(screen.queryByRole('button', { name: /补齐.*校验记录/ })).toBeNull();
    expect(request).not.toHaveBeenCalledWith('/api/v1/attempts/a1/evidence', expect.objectContaining({ method: 'POST' }));
  });

  it('checks the earlier missing file when the latest file already has evidence', async () => {
    const artifacts = [{ artifact_id: 'f1', attempt_id: 'a1', evidence_ids: [] }, { artifact_id: 'f2', attempt_id: 'a1', evidence_ids: ['e2'] }];
    const request = installMock({ ...attempt, artifact_ids: ['f1', 'f2'], evidence_ids: ['e2'] });
    const fallback = request.getMockImplementation()!;
    request.mockImplementation((url, init) => String(url) === '/api/v1/projects/p1/artifacts' ? response(artifacts) : fallback(url, init));
    renderApp();
    await waitFor(() => expect(request).toHaveBeenCalledWith('/api/v1/projects/p1/artifacts', expect.anything()));
    fireEvent.click(await screen.findByRole('button', { name: /补齐.*校验记录/ }));
    await waitFor(() => expect(request).toHaveBeenCalledWith('/api/v1/attempts/a1/evidence', expect.objectContaining({
      method: 'POST', body: expect.stringContaining('"artifact_id":"f1"'),
    })));
  });

  it.each([
    [{ artifact_id: 'f1', attempt_id: 'a1', evidence_ids: ['e1'] }],
    [{ artifact_id: 'f1', attempt_id: 'a1', evidence_ids: ['e1'] }, { artifact_id: 'f2', attempt_id: 'other', evidence_ids: [] }],
    [{ artifact_id: 'f1', attempt_id: 'a1', evidence_ids: [] }, { artifact_id: 'f2', attempt_id: 'a1', evidence_ids: ['other'] }],
  ])('requires complete links to the selected execution before suggesting another check', async (...artifacts) => {
    const request = installMock({ ...attempt, artifact_ids: ['f1', 'f2'], evidence_ids: ['e1'] });
    const fallback = request.getMockImplementation()!;
    request.mockImplementation((url, init) => String(url) === '/api/v1/projects/p1/artifacts' ? response(artifacts) : fallback(url, init));
    renderApp();
    expect(await screen.findByRole('button', { name: '重新核对文件记录' })).toBeTruthy();
    expect(screen.queryByRole('button', { name: /补齐.*校验记录/ })).toBeNull();
    expect((screen.getByRole('button', { name: '请 Kimi 复核' }) as HTMLButtonElement).disabled).toBe(true);
    expect(request).not.toHaveBeenCalledWith('/api/v1/attempts/a1/evidence', expect.objectContaining({ method: 'POST' }));
  });

  it('identifies the real provider before the batch confirmation is opened', async () => {
    installMock();
    renderApp();
    const run = await screen.findByRole('button', { name: '并行执行就绪任务' });
    expect(run.closest('.heading-actions')?.textContent).toMatch(/Kimi.*可能产生费用/);
  });

  it('starts an independent Kimi review only when evidence exists', async () => {
    const fetchMock = installMock({ ...attempt, evidence_ids: ['e1'] });
    renderApp();
    fireEvent.click(await screen.findByRole('button', { name: '请 Kimi 复核' }));
    expect(screen.getByText(/文件内容会发送给 Kimi 检查.*仍需人工验收/)).toBeTruthy();
    expect(fetchMock).not.toHaveBeenCalledWith('/api/v1/attempts/a1/reviews/auto', expect.objectContaining({ method: 'POST' }));
    fireEvent.click(screen.getByRole('button', { name: '确认调用 Kimi' }));
    await waitFor(() => expect(fetchMock).toHaveBeenCalledWith('/api/v1/attempts/a1/reviews/auto', expect.objectContaining({ method: 'POST' })));
  });

  it('shows the current work order and next step before its technical record', async () => {
    installMock({ ...attempt, session_id: 'session-396-locally-generated-demo' });
    renderApp();
    expect(await screen.findByRole('heading', { name: 'Write brief', level: 2 })).toBeTruthy();
    expect(await screen.findByText('本次执行已生成文件。请先校验文件，再发起复核。')).toBeTruthy();
    expect(screen.getByText('第 1 次执行').closest('details')).toBeNull();
    expect(screen.getByText('t1', { exact: true }).closest('details')?.open).toBe(false);
    const session = screen.getByText('session-396-locally-generated-demo');
    const technical = session.closest('details')!;
    expect(technical.open).toBe(false);
    fireEvent.click(technical.querySelector('summary')!);
    expect(technical.open).toBe(true);
    expect(technical.textContent).toContain('a1');
  });

  it('keeps fetched event history when a live event arrives', async () => {
    installMock();
    renderApp();
    const eventCount = () => document.querySelector('.event-section .section-heading > span')?.textContent;
    await waitFor(() => expect(eventCount()).toContain('1 条'));
    EventSourceStub.latest.listeners.get('TASK_CREATED')?.(new MessageEvent('TASK_CREATED', {
      data: JSON.stringify({ event_id: 'new-event', project_id: 'p1', event_type: 'TASK_CREATED', payload: {}, created_at: '2026-11-15T00:01:00Z' }),
    }));
    await waitFor(() => expect(eventCount()).toContain('2 条'));
    expect(eventCount()).not.toContain('3 条');
  });
});
