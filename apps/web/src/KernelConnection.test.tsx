// @vitest-environment jsdom
import { afterEach, expect, it, vi } from 'vitest';
import { act, cleanup, fireEvent, render, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { onlineManager, QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { api } from './api';
import { personalFetch } from './personal/fetch';
import App from './App';

afterEach(() => { cleanup(); vi.unstubAllGlobals(); localStorage.clear(); });

const unlockedUntil = () => new Date(Date.now() + 60000).toISOString();

it.each([
  ['text/html', '<!doctype html>', /HTML/],
  ['application/json', '', /空响应/],
  ['application/json', '{', /JSON 格式/],
])('rejects invalid %s responses in both clients', async (mime, body, message) => {
  vi.stubGlobal('fetch', async () => new Response(body, { headers: { 'Content-Type': String(mime) } }));
  await expect(api('/api/v1/projects')).rejects.toThrow(message);
  await expect(personalFetch('/status')).rejects.toThrow(message);
});

function mount(client = new QueryClient({ defaultOptions: { queries: { retry: false } } })) {
  render(<QueryClientProvider client={client}>
    <MemoryRouter initialEntries={['/chat']}><App /></MemoryRouter>
  </QueryClientProvider>);
}

it('never maps a new session or writes a thread on navigation', async () => {
  const requests: string[] = [];
  vi.stubGlobal('fetch', async (path: string, init: RequestInit) => {
    requests.push((init.method || 'GET') + ' ' + path);
    const data = path.endsWith('/projects') ? [] : path.endsWith('/status') ? {provider_status:'UNCONFIGURED'}
      : path.endsWith('/briefing') ? { projects: [], open_items: [], decisions: [], routines: [], deliveries: [], reports: [] }
      : {items: []};
    return Response.json(data);
  });
  mount();
  await screen.findByText('已连接');
  expect(requests.filter(r => !r.startsWith('GET '))).toEqual([]);
});

it('never represents a misrouted API as an empty project list', async () => {
  vi.stubGlobal('fetch', async () => new Response('<!doctype html>', { headers: { 'Content-Type': 'text/html' } }));
  mount();
  await screen.findByText('本地服务连接失败');
  expect(screen.queryByText('暂无项目')).toBeNull();
  const diagnostic = screen.getByText(/HTML/);
  const details = diagnostic.closest('details')!;
  expect(details.open).toBe(false);
  fireEvent.click(details.querySelector('summary')!);
  expect(details.open).toBe(true);
  expect(diagnostic.textContent).toContain('HTML');
});

it('opens the same engineering draft and saves a scope without issuing work', async () => {
  let revision = 1;
  const writes: string[] = [];
  const project = { project_id: 'p1', title: 'Offline', goal: 'Goal', status: 'DRAFT', metadata: { engineering: {} } };
  vi.stubGlobal('EventSource', class { addEventListener() {} close() {} });
  vi.stubGlobal('fetch', async (path: string, init: RequestInit) => {
    if (init.method === 'PUT') { writes.push(path); ++revision; }
    if (path === '/api/v1/projects') return Response.json([project]);
    if (path.startsWith('/api/v1/workbench/projects/p1'))
      return Response.json({ project_id: 'p1', version: revision, scope: '', stage: 'SCOPING' });
    return Response.json([]);
  });
  mount();
  fireEvent.change(await screen.findByLabelText('规划范围'), { target: { value: '仅本机开发' } });
  fireEvent.click(screen.getByRole('button', { name: '保存规划草案' }));
  await screen.findByText(/草案已保存/);
  expect(writes).toEqual(['/api/v1/workbench/projects/p1/scope']);
  expect(screen.queryByText('生成最小计划')).toBeNull();
});

it.each([404, 503])('handles a missing session separately from a backend failure (%s)', async status => {
  localStorage.setItem('ceo-personal-session', 'old');
  localStorage.setItem('ceo-personal-thread', 'old-thread');
  const writes: string[] = [];
  vi.stubGlobal('fetch', async (path: string, init: RequestInit) => {
    if ((init.method || 'GET') !== 'GET') writes.push(path);
    if (path.includes('/threads?')) return Response.json({ detail: 'Not found' }, { status });
    return Response.json(path.endsWith('/projects') ? [] : path.endsWith('/briefing')
      ? { projects: [], open_items: [], decisions: [], routines: [], deliveries: [], reports: [] } : {});
  });
  mount();
  await screen.findByText(status === 404 ? '已连接' : '连接中断');
  expect(localStorage.getItem('ceo-personal-session')).toBe(status === 404 ? null : 'old');
  expect(localStorage.getItem('ceo-personal-thread')).toBe(status === 404 ? null : 'old-thread');
  expect(writes).toEqual([]);
});

class ProjectStream extends EventTarget {
  static opened: ProjectStream[] = [];
  onerror?: () => void;
  close = vi.fn();
  url: string;
  constructor(url: string) {
    super();
    this.url = url;
    ProjectStream.opened.push(this);
  }
  emit(cursor: number) {
    this.dispatchEvent(new MessageEvent('WORKBENCH_UPDATED', {
      lastEventId: String(cursor), data: JSON.stringify({ project_id: 'p1', event_id: 'e' + cursor, cursor }),
    }));
  }
}

async function mountStream() {
  ProjectStream.opened = [];
  vi.stubGlobal('EventSource', ProjectStream);
  const projects = ['p1', 'p2'].map(project_id => ({
    project_id, title: project_id, goal: 'Goal', status: 'ACTIVE', metadata: {},
  }));
  vi.stubGlobal('fetch', async (path: string) => Response.json(path === '/api/v1/projects' ? projects : []));
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  mount(client);
  await screen.findByRole('option', { name: 'p2' });
  expect(ProjectStream.opened).toHaveLength(1);
  return { streams: ProjectStream.opened, client };
}

it('closes the live project stream on pagehide and resumes once at the last received cursor', async () => {
  const { streams, client } = await mountStream();
  const first = streams[0];
  act(() => first.emit(9));
  fireEvent(window, new Event('pageshow'));
  expect(streams).toHaveLength(1);
  fireEvent(window, new Event('pagehide'));
  expect(first.close).toHaveBeenCalledOnce();
  fireEvent(window, new Event('online'));
  expect(streams).toHaveLength(1);
  act(() => first.emit(99));
  fireEvent(window, new Event('pageshow'));
  fireEvent(window, new Event('pageshow'));
  expect(streams).toHaveLength(2);
  expect(streams[1].url).toBe('/api/v1/projects/p1/events/stream?after=9');
  act(() => streams[1].emit(10));
  const page = client.getQueryData<{ items: { event_id: string }[] }>(['events', 'p1']);
  expect(page?.items.map(e => e.event_id)).toEqual(['e9', 'e10']);
  cleanup();
  fireEvent(window, new Event('pageshow'));
  expect(streams[1].close).toHaveBeenCalledOnce();
  expect(streams).toHaveLength(2);
});

it('ignores delayed errors and stops reconnect timers while the document is away', async () => {
  const { streams } = await mountStream();
  const initialOnline = onlineManager.isOnline();
  const schedule = vi.spyOn(globalThis, 'setTimeout');
  const cancel = vi.spyOn(globalThis, 'clearTimeout');
  try {
    fireEvent(window, new Event('online'));
    expect(streams).toHaveLength(2);
    act(() => streams[0].onerror?.());
    expect(streams[1].close).not.toHaveBeenCalled();
    fireEvent(window, new Event('offline'));
    expect(onlineManager.isOnline()).toBe(false);
    expect(streams[1].close).toHaveBeenCalledOnce();
    const retry = schedule.mock.calls.findIndex(([, delay]) => delay === 3000);
    expect(retry).toBeGreaterThanOrEqual(0);
    fireEvent(window, new Event('pagehide'));
    expect(cancel).toHaveBeenCalledWith(schedule.mock.results[retry].value);
    fireEvent(window, new Event('offline'));
    expect(schedule.mock.calls.filter(([, delay]) => delay === 3000)).toHaveLength(1);
    expect(streams).toHaveLength(2);
    fireEvent(window, new Event('pageshow'));
    expect(streams).toHaveLength(3);
  } finally {
    cancel.mockRestore();
    schedule.mockRestore();
    cleanup();
    onlineManager.setOnline(initialOnline);
  }
});

it('does not reuse the old cursor or subscribe in a hidden document when changing project', async () => {
  const { streams } = await mountStream();
  act(() => streams[0].emit(12));
  fireEvent(window, new Event('pagehide'));
  fireEvent.change(screen.getByLabelText('当前项目'), { target: { value: 'p2' } });
  expect(streams).toHaveLength(1);
  fireEvent(window, new Event('pageshow'));
  expect(streams).toHaveLength(2);
  expect(streams[1].url).toBe('/api/v1/projects/p2/events/stream');
});

it('keeps the event history without reloading the workbench for every replayed event', async () => {
  const sources: { url: string; events: EventTarget }[] = [];
  vi.stubGlobal('EventSource', class {
    events = new EventTarget();
    constructor(url: string) { sources.push({ url, events: this.events }); }
    addEventListener = this.events.addEventListener.bind(this.events);
    close() {}
  });
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const workbench = '/api/v1/workbench/projects/p1';
  const project = { project_id: 'p1', title: 'Offline', goal: 'Goal', status: 'DRAFT', metadata: { engineering: {} } };
  let reads = 0, revoked = false;
  vi.stubGlobal('fetch', async (path: string) => {
    if (path === workbench) {
      reads++;
      return Response.json({ project_id: 'p1', version: 1, scope: '', stage: 'SCOPING', revoked });
    }
    return Response.json(path === '/api/v1/projects' ? [project] : []);
  });
  mount(client);
  await screen.findByLabelText('规划范围');
  const send = (type: string, cursor: number, latest?: number) => sources.at(-1)!.events.dispatchEvent(
    new MessageEvent(type, { lastEventId: String(cursor), data: JSON.stringify({
      project_id: 'p1', event_id: 'e' + cursor, cursor, latest_cursor: latest,
    }) }),
  );
  const initial = reads;
  await act(async () => { send('snapshot', 0, 878); });
  await act(async () => { for (let cursor = 1; cursor <= 200; cursor++) send('WORKBENCH_UPDATED', cursor); });
  expect(reads - initial).toBe(1);
  expect(client.getQueryData(['events', 'p1'])).toMatchObject({
    items: expect.arrayContaining([expect.objectContaining({ event_id: 'e200' })]),
  });
  await act(async () => { window.dispatchEvent(new Event('online')); });
  expect(sources.at(-1)!.url).toContain('?after=200');
  await act(async () => { send('snapshot', 200, 878); });
  const resumed = reads;
  await act(async () => { send('WORKBENCH_UPDATED', 878); });
  expect(reads).toBe(resumed);
  await act(async () => {
    sources.at(-1)!.events.dispatchEvent(new MessageEvent('WORKBENCH_UPDATED', {
      lastEventId: '878', data: JSON.stringify({ project_id: 'p1', event_id: 'unknown', cursor: 'invalid' }),
    }));
  });
  expect(reads).toBe(resumed + 1);
  revoked = true;
  await act(async () => { send('PLANNING_REVOKED', 879); });
  await screen.findByText(/已撤销/);
  expect(reads - resumed).toBe(2);
  expect(screen.queryByLabelText('规划范围')).toBeNull();
});

it('discards a slow initial workbench read superseded by a revocation snapshot', async () => {
  const source = new EventTarget();
  vi.stubGlobal('EventSource', class { addEventListener = source.addEventListener.bind(source); close() {} });
  const project = { project_id: 'p1', title: 'Offline', goal: 'Goal', status: 'DRAFT', metadata: { engineering: {} } };
  let reads = 0;
  let finish!: () => void;
  const delayed = new Promise<void>(resolve => { finish = resolve; });
  let begin!: () => void;
  const begun = new Promise<void>(resolve => { begin = resolve; });
  vi.stubGlobal('fetch', async (path: string) => {
    if (path === '/api/v1/workbench/projects/p1') {
      const revoked = ++reads > 1;
      if (!revoked) { begin(); await delayed; }
      return Response.json({ project_id: 'p1', version: reads, scope: '', stage: 'SCOPING', revoked });
    }
    return Response.json(path.endsWith('/projects') ? [project] : []);
  });
  mount();
  await begun;
  await act(async () => {
    source.dispatchEvent(new MessageEvent('snapshot', { data: JSON.stringify({project_id: 'p1', latest_cursor: 878}) }));
    finish();
  });
  await act(async () => {
    source.dispatchEvent(new MessageEvent('PLANNING_REVOKED', {
      data: JSON.stringify({project_id: 'p1', event_id: 'revoke', cursor: 878}),
    }));
  });
  expect(reads).toBe(2);
  await screen.findByText(/已撤销/);
  expect(screen.queryByLabelText('规划范围')).toBeNull();
});

it('preserves replayed events when the initial event list arrives late', async () => {
  const source = new EventTarget();
  vi.stubGlobal('EventSource', class { addEventListener = source.addEventListener.bind(source); close() {} });
  const project = { project_id: 'p1', title: 'Offline', goal: 'Goal', status: 'DRAFT', metadata: { engineering: {} } };
  let finish!: () => void;
  const delayed = new Promise<void>(resolve => { finish = resolve; });
  vi.stubGlobal('fetch', async (path: string) => {
    if (path === '/api/v1/projects/p1/events') {
      await delayed;
      return Response.json({items: [{event_id: 'first', cursor: 1}]});
    }
    return Response.json(path.endsWith('/projects') ? [project] : path.endsWith('workbench/projects/p1')
      ? { project_id: 'p1', version: 1, scope: '', stage: 'SCOPING' } : []);
  });
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  mount(client);
  await screen.findByLabelText('规划范围');
  await act(async () => {
    source.dispatchEvent(new MessageEvent('snapshot', { data: JSON.stringify({project_id:'p1', latest_cursor: 101}) }));
    source.dispatchEvent(new MessageEvent('WORKBENCH_UPDATED', {
      data: JSON.stringify({project_id:'p1', event_id: 'latest', cursor: 101}),
    }));
    finish();
  });
  expect(client.getQueryData(['events', 'p1'])).toMatchObject({
    items: [{ event_id: 'first' }, { event_id: 'latest' }],
  });
  // A cached latest row can precede an older replay when switching back to this project.
  await act(async () => {
    source.dispatchEvent(new MessageEvent('WORKBENCH_UPDATED', {
      data: JSON.stringify({project_id:'p1', event_id: 'middle', cursor: 2}),
    }));
  });
  expect(client.getQueryData(['events', 'p1'])).toMatchObject({
    items: [{ event_id: 'first' }, { event_id: 'middle' }, { event_id: 'latest' }],
  });
});

it('refreshes an open draft immediately on revocation', async () => {
  const source = new EventTarget();
  vi.stubGlobal('EventSource', class { addEventListener = source.addEventListener.bind(source); close() {} });
  let revoked = false;
  const project = { project_id: 'p1', title: 'Offline', goal: 'Goal', status: 'DRAFT', metadata: { engineering: {} } };
  vi.stubGlobal('fetch', async (path: string) => Response.json(path === '/api/v1/projects' ? [project]
    : path.startsWith('/api/v1/workbench/projects/p1') ? { project_id: 'p1', version: 1, scope: '', stage: 'SCOPING', revoked } : []));
  mount();
  await screen.findByLabelText('规划范围');
  revoked = true;
  source.dispatchEvent(new MessageEvent('PLANNING_REVOKED', { data: JSON.stringify({ project_id: 'p1', event_id: 'r1' }) }));
  await screen.findByText(/已撤销/);
  expect(screen.queryByLabelText('规划范围')).toBeNull();
});

it.each([true, false])('shows the reviewed scope, keeps role and verification server-side (blocked=%s)', async blocked => {
  const project = { project_id: 'p1', title: 'Offline', goal: 'Goal', status: 'DRAFT', metadata: { engineering: {} } };
  const writes: unknown[] = [];
  const approval = {
    digest: 'a'.repeat(64), version: 8, expires_at: '2029-01-01T00:00:00Z', instance: 'i1',
    lead: 'a1', reviewer: 'a2', actors: { a1: {agent: 'Lead'}, a2: {agent: 'Review'}, a3: {agent: 'Writer'} },
    decision: 'decision', risks: ['离线交付'], budget: {requests: 8, tokens: 2048},
    plan: { nodes: [{ key: 'node', acceptance: ['持久化'], budget: {requests: 5, tokens: 1000} }],
      tasks: [{key: 'work', node: 'node', title: 'Web', description: 'Home', dependencies: [],
        charter: {tools: ['files'], network: 'deny', read: ['base'], write: ['site'], require: ['native_files']} }] },
    assignments: { work: {receiver: 'a3'} }, blocked: blocked ? [{task: 'work', missing: ['native_files']}] : [],
    control_reports: blocked ? {} : { a3: { verified: {native_files: 'b'.repeat(64)} } },
    baseline: blocked ? undefined : {source: 'D:/examples/lab', destination: 'site', task: 'work'},
  };
  vi.stubGlobal('EventSource', class { addEventListener() {} close() {} });
  vi.stubGlobal('fetch', async (path: string, init: RequestInit) => {
    if (path === '/api/v1/projects') return Response.json([project]);
    if (path.endsWith('/owner')) { writes.push(JSON.parse(String(init.body))); return Response.json({}); }
    if (path.endsWith('workbench/projects/p1')) return Response.json({ project_id: 'p1', version: 8, scope: 'Local only',
      stage: writes.length ? (blocked ? 'PROPOSE' : 'ACTIVE') : 'AWAITING_APPROVAL', owner_available: true,
      native: {status: 'CONNECTED', planning_only: !writes.length, verified_at: null},
      approval: writes.length ? undefined : approval });
    return Response.json([]);
  });
  mount();
  expect(await screen.findByText(/可写.*site/)).toBeTruthy();
  expect(screen.getByText(/本轮仅规划/)).toBeTruthy();
  expect(screen.queryByText('确认角色接续并开始规划')).toBeNull();
  const approve = screen.getByRole('button', {name: /确认实施范围/}) as HTMLButtonElement;
  expect(approve.disabled).toBe(blocked);
  if (!blocked) {
    expect(screen.getByText(/^只读基线 D:\/examples\/lab.*项目副本 site.*本人领单后复制/)).toBeTruthy();
    expect(screen.getByText(/本轮原生隔离.*本人验证/)).toBeTruthy();
  }
  expect(writes).toEqual([]);
  if (blocked) {
    fireEvent.change(screen.getByLabelText('退回原因'), {target: {value: '修改路径'}});
    fireEvent.click(screen.getByRole('button', {name: '退回提案'}));
  } else fireEvent.click(approve);
  await screen.findByText(blocked ? /等待重新提案/ : /已派单/);
  expect(writes).toEqual([{action: blocked ? 'return' : 'approve', digest: approval.digest, reason: blocked ? '修改路径' : ''}]);
});

it('asks only for newly added rights after change review', async () => {
  const project = { project_id: 'p1', title: 'Home', goal: 'Goal', status: 'ACTIVE', metadata: { engineering: {} } };
  vi.stubGlobal('EventSource', class { addEventListener() {} close() {} });
  vi.stubGlobal('fetch', async (path: string) => Response.json(path === '/api/v1/projects' ? [project]
    : path.endsWith('workbench/projects/p1') ? {project_id: 'p1', version: 17, scope: 'site', stage: 'CHANGE_APPROVAL',
      owner_available: true, approval: {digest: 'a'.repeat(64), lead: 'l', reviewer: 'r',
        actors: { l: {agent:'lead'}, r: {agent:'reviewer'}, w: {agent:'worker'} }, risks: [], budget: {},
        plan: {tasks: []}, assignments: {}, blocked: [], delta: {task1: {write: ['feedback']}},
        changes: {task1: {description: 'Add feedback', receiver: 'w'}}, reason: 'Save learning state'}} : []));
  mount();
  await screen.findByRole('button', {name: '仅确认新增权限'});
  expect(screen.getByText(/新增可写.*feedback/)).toBeTruthy();
  expect(screen.queryByRole('button', {name: /确认实施范围/})).toBeNull();
});

it('shows only outstanding parallel workers and their own reservation, not a budget failure', async () => {
  const project = { project_id:'p1', title:'Lab', goal:'Goal', status:'ACTIVE', metadata:{ engineering:{} } };
  vi.stubGlobal('EventSource', class { addEventListener() {} close() {} });
  vi.stubGlobal('fetch', async (path: string) => Response.json(path.endsWith('/projects') ? [project]
    : path.endsWith('workbench/projects/p1') ? { project_id:'p1', version:2, stage:'ACTIVE',
      board:{project_status:'ACTIVE',roles:{first:'Front',middle:'Data',last:'Docs'},messages:[],requests:[],orders:[],
        execution:{status:'RESERVED',actor:'middle',requests:3,charged:20,reserved:90,unmeasured:0,blocked:true,
          pending_orders:[{actor:'middle',task:'order-data',status:'RESERVED',reserved:90}]}}} : []));
  mount();
  await screen.findByText(/Data.*order-data.*等待执行回执.*90/);
  expect(screen.queryByText(/执行预算不足/)).toBeNull();
});

it('keeps two interrupted reviews distinct, indicates compaction and never invents a verdict', async () => {
  const project = { project_id:'p1', title:'Lab', goal:'Goal', status:'ACTIVE', metadata:{ engineering:{} } };
  vi.stubGlobal('EventSource', class { addEventListener() {} close() {} });
  vi.stubGlobal('fetch', async (path: string) => Response.json(path.endsWith('/projects') ? [project]
    : path.endsWith('workbench/projects/p1') ? { project_id:'p1', version:2, stage:'ACTIVE',
      board: {project_status:'ACTIVE', roles:{OWNER:'机主', reviewer:'独立复核'}, messages:[], requests:[], orders:[],
        execution:{status:'REJECTED',actor:'reviewer',failure:'CONTEXT_COMPACTED',requests:5,charged:6000,
          unmeasured:9000,blocked:false,isolated_review:{task:'t2',reserved:3000},isolated_close:{task:'gate',reserved:3000},
          isolated_reviews:[{task:'t1',reserved:3000},{task:'t2',reserved:3000}]}} } : []));
  mount();
  await screen.findByText(/上下文.*压缩/);
  expect(screen.getAllByText(/中断的独审.*用量未知.*3000.*无有效结论/)).toHaveLength(2);
  expect(screen.getByText(/工单 t1.*3000/)).toBeTruthy();
  expect(screen.getByText(/工单 t2.*3000/)).toBeTruthy();
  expect(screen.getByText(/问答.*gate.*3000.*未闭环/)).toBeTruthy();
});

it('identifies the retired actor on a rejected turn without enabling the old seat', async () => {
  const project = { project_id:'p1', title:'Lab', goal:'Goal', status:'ACTIVE', metadata:{ engineering:{} } };
  vi.stubGlobal('EventSource', class { addEventListener() {} close() {} });
  vi.stubGlobal('fetch', async (path: string) => Response.json(path.endsWith('/projects') ? [project]
    : path.endsWith('workbench/projects/p1') ? { project_id:'p1', version:2, stage:'ACTIVE',
      board: {project_status:'ACTIVE', roles:{OWNER:'机主', manager:'负责人'}, messages:[], requests:[], orders:[],
        execution:{status:'REJECTED',actor:'old-worker-1-retired',requests:2,charged:800,unmeasured:300,blocked:false,
          isolated_review:{task:'t1',reserved:300}}} } : []));
  mount();
  await screen.findByText(/最近一次操作未通过校验/);
  expect(screen.getByText(/原执行人 old-worker-1 最近一次操作未通过校验/)).toBeTruthy();
  expect(screen.getByText(/中断的独审.*用量未知.*300.*无有效结论/)).toBeTruthy();
  expect(screen.queryByRole('option', {name:/old-worker/})).toBeNull();
});

it('separates a claim request from a live claim and binds an owner response to the current question', async () => {
  const project = { project_id:'p1', title:'Lab', goal:'Goal', status:'ACTIVE', metadata:{ engineering:{} } };
  const question = {id:'q1', sender:'manager', target:'OWNER', task_id:'t1', text:'Which page?', status:'RECORDED', answer:''};
  const actions: string[] = [];
  vi.stubGlobal('EventSource', class { addEventListener() {} close() {} });
  vi.stubGlobal('fetch', async (path: string, init: RequestInit) => {
    if (path === '/api/v1/projects') return Response.json([project]);
    if (path.endsWith('/messages')) {
      const body = JSON.parse(String(init.body));
      expect(body.actor).toBeUndefined();
      expect(body.task_id).toBe('t1');
      expect(new Headers(init.headers).has('X-Workbench-Window')).toBe(true);
      actions.push(body.action);
      if (body.action === 'ack') question.status = 'DELIVERED';
      if (body.action === 'answer') { question.status = 'ANSWERED'; question.answer = body.text; }
      return Response.json({});
    }
    if (path.endsWith('workbench/projects/p1')) return Response.json({ project_id:'p1', version:2, stage:'ACTIVE', unlocked:true,
      unlocked_until: unlockedUntil(),
      board: {project_status:'ACTIVE', roles:{OWNER:'机主', manager:'负责人'}, messages:[question], requests:[],
        execution:{status:'RESERVED',actor:'manager',requests:2,charged:800,unmeasured:0,reserved:1200,blocked:true},
        orders:[{task_id:'t1', title:'Plan', version:1, receiver:'manager', phase:'DISPATCHED', deliveries:[], waiting_for:[], questions:1},
          {task_id:'prior', title:'原拆单', version:1, receiver:'old-manager', phase:'DONE', deliveries:[], waiting_for:[], questions:0}]} });
    return Response.json([]);
  });
  mount();
  await screen.findByText('已派单，待领取');
  expect(screen.getByText(/原生执行.*2 次.*800/)).toBeTruthy();
  expect(screen.getByText(/原拆单 · 原执行人 old-manager/)).toBeTruthy();
  expect(screen.getByText(/负责人.*1200.*等待终态.*禁止重发/)).toBeTruthy();
  fireEvent.click(screen.getByRole('button', {name:'提醒本人领单'}));
  await screen.findByText(/提醒已记录/);
  expect(screen.queryByText('已领单')).toBeNull();
  fireEvent.click(screen.getByRole('button', {name:'确认收到'}));
  fireEvent.change(await screen.findByLabelText('答复 Which page?'), {target:{value:'Home'}});
  fireEvent.click(screen.getByRole('button', {name:'提交答复'}));
  await screen.findByText(/已答复，待发问人确认/);
  expect(actions).toEqual(['request_claim','ack','answer']);
});

it('keeps owner actions ahead of an open team thread and long closed history', async () => {
  vi.stubGlobal('EventSource', class { addEventListener() {} close() {} });
  const project = {project_id: 'p1', title: 'Work', goal: 'Local', status: 'ACTIVE', metadata: {engineering: {}}};
  const sent = {sender:'OWNER', target:'manager', text:'Source?'};
  const board = {...privateBoard, messages:[
    { ...sent, id:'first', status:'CLOSED', text:'Resolved' },
    { ...sent, id:'pending', status:'RECORDED', text:'Waiting' },
    { ...sent, id:'last', status:'ANSWERED', answer:'Original list' },
  ]};
  const writes: unknown[] = [];
  vi.stubGlobal('fetch', async (path: string, init?: RequestInit) => {
    if (path === '/api/v1/projects') return Response.json([project]);
    if (path.endsWith('/messages')) {
      writes.push(JSON.parse(init!.body as string));
      board.messages[2].status = 'CLOSED';
      return Response.json({});
    }
    if (!path.endsWith('/workbench/projects/p1')) return Response.json([]);
    return Response.json({project_id:'p1', stage:'ACTIVE', unlocked:true, unlocked_until:unlockedUntil(), board});
  });
  mount();
  const close = await screen.findByRole('button', {name:'确认闭环'});
  const items = screen.getByRole('region', {name:'项目问答'}).querySelectorAll('li');
  expect(items[0].contains(close)).toBe(true);
  expect(items[1].textContent).toContain('Waiting');
  expect(items[2].textContent).toContain('Resolved');
  fireEvent.click(close);
  await screen.findByText(/项目问答已闭环/);
  expect(writes).toEqual([expect.objectContaining({action:'close', message_id:'last'})]);
  expect(screen.queryByRole('button', {name:'确认闭环'})).toBeNull();
});

const privateBoard = {
  project_status: 'ACTIVE', roles: {OWNER: '机主', manager: '负责人'}, requests: [],
  messages: [{id: 'q1', sender: 'manager', target: 'OWNER', text: '缓存中的问题', status: 'DELIVERED'}],
  orders: [{task_id: 't1', title: '首页工单', version: 1, receiver: 'manager', phase: 'SUBMITTED',
    deliveries: [], waiting_for: [], questions: 1, rework: {text: '缓存中的整改正文'}}],
};

it.each(['DISPATCHED', 'RUNNING', 'DONE'])('keeps a signed correction separate from the new receiver (%s)', async phase => {
  const order = {...privateBoard.orders[0], phase, questions: 0, rework: undefined,
    correction_origin: {receiver: 'former-seat', path: 'web/app.js', attempt_id: 'first-claim',
      review_id: 'first-review', deliveries: ['signed-document']},
    attempt_id: phase === 'DISPATCHED' ? null : 'new-claim',
    review_id: phase === 'DONE' ? 'new-review' : null, deliveries: phase === 'DONE' ? ['new-document'] : []};
  const project = {project_id:'p1', title:'Work', goal:'Local', status:'ACTIVE', metadata:{engineering:{}}};
  vi.stubGlobal('EventSource', class { addEventListener() {} close() {} });
  vi.stubGlobal('fetch', async (path: string) => Response.json(path === '/api/v1/projects' ? [project] :
    path.endsWith('/workbench/projects/p1') ? {project_id:'p1',stage:'ACTIVE',owner_available:true,
      board:{...privateBoard, orders:[order],messages:[]}} : []));
  mount();
  const origin = (await screen.findByText(/原复核记录.*只读/)).closest('details')?.textContent;
  for (const text of ['former-seat', 'web/app.js', 'first-claim', 'first-review', 'signed-document']) {
    expect(origin).toContain(text);
  }
  const current = screen.getByText('本次纠错与交付记录').closest('details')?.textContent;
  expect(current).not.toMatch(/first-claim|first-review|signed-document/);
  expect(current).toContain(phase === 'DISPATCHED' ? '领取记录 尚无' : 'new-claim');
  expect(current).toContain(phase === 'DONE' ? 'new-review' : '复核记录 尚无');
});

it.each(['timer', 'visibilitychange', 'pageshow', 'clock rollback'])('conceals cached owner content at expiry without a server response (%s)', async event => {
  let clock = Date.now();
  const deadline = new Date(clock + 400).toISOString();
  const time = vi.spyOn(Date, 'now').mockImplementation(() => clock);
  const project = {project_id: 'p1', title: 'Work', goal: 'Local', status: 'ACTIVE', metadata: {engineering: {}}};
  let queried = false;
  vi.stubGlobal('EventSource', class { addEventListener() {} close() {} });
  vi.stubGlobal('fetch', async (path: string) => {
    if (path === '/api/v1/projects') return Response.json([project]);
    if (!path.endsWith('/workbench/projects/p1')) return Response.json([]);
    if (queried) return new Promise(() => {});
    queried = true;
    return Response.json({project_id: 'p1', stage: 'ACTIVE', unlocked: true, unlocked_until: deadline, board: privateBoard});
  });
  try {
    mount();
    await screen.findByText('缓存中的问题');
    expect(screen.getByText(/缓存中的整改正文/)).toBeTruthy();
    clock += event === 'clock rollback' ? -10000 : 401;
    if (event === 'pageshow') fireEvent(window, new Event(event));
    if (event === 'visibilitychange') fireEvent(document, new Event(event));
    await screen.findByText(/机主窗口未解锁/);
    expect(screen.queryByText('缓存中的问题')).toBeNull();
    expect(screen.queryByText(/缓存中的整改正文|退回工单整改|提交答复/)).toBeNull();
  } finally {
    time.mockRestore();
  }
});

it('shows read-only order progress immediately on revocation even when the refresh is offline', async () => {
  const project = {project_id: 'p1', title: 'Work', goal: 'Local', status: 'ACTIVE', metadata: {engineering: {}}};
  let stopped = false;
  vi.stubGlobal('EventSource', class { addEventListener() {} close() {} });
  vi.stubGlobal('fetch', async (path: string) => {
    if (path === '/api/v1/projects') return Response.json([project]);
    if (path.endsWith('/revoke')) {
      stopped = true;
      return Response.json({revoked: true, reason: '停止本轮', verified_at: '2026-12-21T00:00:00Z'});
    }
    if (!path.endsWith('/workbench/projects/p1')) return Response.json([]);
    if (stopped) return new Promise(() => {});
    return Response.json({project_id: 'p1', stage: 'ACTIVE', owner_available: true,
      unlocked: true, unlocked_until: unlockedUntil(), board: privateBoard,
      implementation: {status: 'ACTIVE', scope: '首页', expires_at: '2029-01-01T00:00:00Z', verified_at: '2026-12-21T00:00:00Z',
        digest: 'a'.repeat(64), revoke_digest: 'b'.repeat(64), increments: []}});
  });
  mount();
  await screen.findByText('缓存中的问题');
  expect(screen.getByText(/同号当前流程.*不会自动重开/)).toBeTruthy();
  fireEvent.change(screen.getByLabelText('撤销原因'), {target: {value: '停止本轮'}});
  fireEvent.click(screen.getByRole('button', {name: '撤销实施授权'}));
  await screen.findByText(/已撤销，禁止继续执行/);
  expect(screen.getByRole('heading', {name: /只读工单进度/})).toBeTruthy();
  expect(screen.getByText(/首页工单/)).toBeTruthy();
  expect(screen.getByText(/已提交，待独立复核/)).toBeTruthy();
  expect(screen.queryByText(/缓存中的问题|缓存中的整改正文|本人验证并解锁沟通|撤销实施授权|派单/)).toBeNull();
});

it('shows final completion without a stale suspension or new dispatch', async () => {
  const project = { project_id:'p1', title:'Lab', goal:'Goal', status:'COMPLETED', metadata:{engineering:{}} };
  vi.stubGlobal('EventSource', class { addEventListener() {} close() {} });
  vi.stubGlobal('fetch', async (path:string) => Response.json(path === '/api/v1/projects' ? [project] :
    path.endsWith('/workbench/projects/p1') ? { stage:'ACTIVE', reason:'SUSPENDED', unlocked:true, unlocked_until: unlockedUntil(),
      board:{project_status:'COMPLETED',roles:{OWNER:'机主',manager:'负责人'},orders:[],requests:[],messages:[]} } : []));
  mount();
  await screen.findByText('项目已完成');
  expect(screen.queryByText(/当前阻塞|已派单/)).toBeNull();
  expect(screen.queryByRole('button',{name:'提交问题'})).toBeNull();
});

it.each(['ACTIVE', 'COMPLETED', 'EXPIRED'])('shows recorded authorization and only active scope can be revoked (%s)', async status => {
  const project = {project_id: 'p1', title: 'Work', goal: 'Local', status: 'ACTIVE', metadata: {engineering: {}}};
  const sent: unknown[] = [];
  const digest = 'e'.repeat(64);
  const revokeDigest = 'a'.repeat(64);
  vi.stubGlobal('EventSource', class { addEventListener() {} close() {} });
  vi.stubGlobal('fetch', async (path: string, init: RequestInit) => {
    if (path === '/api/v1/projects') return Response.json([project]);
    if (path.endsWith('/revoke')) { sent.push(JSON.parse(String(init.body))); return Response.json({revoked: true}); }
    if (path.endsWith('/workbench/projects/p1')) return Response.json({ stage: 'ACTIVE', owner_available: true,
      revoked: !!sent.length, implementation: {scope: '离线制作首页', status: sent.length ? 'REVOKED' : status,
        digest, expires_at:'2029-01-01T00:00:00Z', verified_at:'2026-12-21T00:00:00Z', increments:[],
        revoke_digest: status === 'ACTIVE' && !sent.length ? revokeDigest : undefined} });
    return Response.json([]);
  });
  mount();
  await screen.findByText(/已批准范围.*离线制作首页/);
  expect(screen.getByText(new RegExp(`批准回执.*${digest.slice(0, 12)}`))).toBeTruthy();
  const revokeSummary = screen.queryByText(new RegExp(`撤销摘要.*${revokeDigest.slice(0, 12)}`));
  expect(!!revokeSummary).toBe(status === 'ACTIVE');
  const action = screen.queryByRole('button', {name: '撤销实施授权'});
  expect(!!action).toBe(status === 'ACTIVE');
  if (action) {
    fireEvent.change(screen.getByLabelText('撤销原因'), {target: {value: '本轮停止'}});
    fireEvent.click(action);
    await screen.findByText(/已撤销，禁止继续执行/);
    expect(sent).toEqual([{digest: revokeDigest, reason: '本轮停止'}]);
  } else expect(sent).toEqual([]);
});

it.each(['current','old','unknown','wrong digest','other project','other round','no receipt',
  'completed','completed old','completed unknown','expired old','inactive old','revoked old'])(
  'checks the same round before showing approval in the brief (%s)', async mode => {
    const status = mode.startsWith('completed') ? 'COMPLETED' : mode.startsWith('expired') ? 'EXPIRED' :
      mode.startsWith('inactive') ? 'INACTIVE' : mode.startsWith('revoked') ? 'REVOKED' : 'ACTIVE';
    const project = {project_id:'p1', title:'Work', goal:'Local', status:status === 'COMPLETED' ? 'COMPLETED' : 'ACTIVE',
      metadata:{engineering:{}}};
    const digest = 'e'.repeat(64);
    const recorded = {status:'RECORDED', reason:'SCOPE_RECEIPT', ref:digest};
    const unknown = {status:'UNVERIFIED', reason:'ROUND_ID_UNAVAILABLE', ref:null};
    const approval = mode.endsWith('old') ? {status:'CONFLICT', reason:'SCOPE_OR_ROUND_MISMATCH', ref:null} :
      mode.endsWith('unknown') ? unknown : mode === 'wrong digest' ? {...recorded, ref:'other'} : recorded;
    const trail = {schema:1, project_id:mode === 'other project' ? 'p2' : 'p1',
      iteration_id:mode === 'other round' ? 'earlier' : null, intent:recorded, approval, orders:[],
      owner_acceptance:{status:'UNVERIFIED', reason:'NO_USER_ACCEPTANCE_SOURCE'}};
    const board = {...privateBoard, project_status:project.status, orders:[], messages:[],
      receipt_trail:mode === 'no receipt' ? undefined : trail};
    const writes:string[] = [];
    vi.stubGlobal('EventSource', class { addEventListener() {} close() {} });
    vi.stubGlobal('fetch', async (path:string, init?:RequestInit) => {
      if ((init?.method ?? 'GET') !== 'GET') writes.push(path);
      return Response.json(path === '/api/v1/projects' ? [project] : path.endsWith('/workbench/projects/p1')
        ? {project_id:'p1', stage:'ACTIVE', revoked:status === 'REVOKED', board, implementation:{scope:'Local', status,
          digest, expires_at:'2029-01-01T00:00:00Z', increments:[], revoke_digest:'a'.repeat(64)}} : []);
    });
    const client = new QueryClient({defaultOptions:{queries:{retry:false}}});
    render(<QueryClientProvider client={client}><MemoryRouter initialEntries={['/briefing?project=p1']}>
      <App /></MemoryRouter></QueryClientProvider>);
    const label = await screen.findByRole('heading',{name:/实施授权 ·/});
    expect(!!screen.queryByRole('button',{name:'撤销实施授权'})).toBe(status === 'ACTIVE');
    expect(writes).toEqual([]);
    const heading = {COMPLETED:'已完成', EXPIRED:'已到期', INACTIVE:'未生效', REVOKED:'已撤销',
      ACTIVE:mode === 'current' ? '生效中' : '本轮待核对'};
    expect(label.textContent).toBe('实施授权 · ' + heading[status]);
    if (mode === 'current' || mode === 'completed') {
      expect(screen.getByText(/已批准范围/)).toBeTruthy();
      expect(screen.getByText(/授权有效至/)).toBeTruthy();
    } else {
      expect(screen.queryByText(/已批准范围/)).toBeNull();
      expect(screen.queryByText(/授权有效至/)).toBeNull();
    }
  });

it.each(['complete', 'missing', 'mixed'])('separates unverified scope increments from approvals (%s)', async mode => {
  const project = {project_id: 'p1', title: 'Work', goal: 'Local', status: 'ACTIVE', metadata: {engineering: {}}};
  const valid = {digest: 'c'.repeat(64), verified_at: '2026-02-01T01:00:00Z', delta: {task: {tools: ['text']}}};
  const pending = {position: mode === 'missing' ? 1 : 2, status: 'UNVERIFIED', reason: 'APPROVAL_TIME_UNAVAILABLE'};
  const writes: string[] = [];
  vi.stubGlobal('EventSource', class { addEventListener() {} close() {} });
  vi.stubGlobal('fetch', async (path: string, init?: RequestInit) => {
    if ((init?.method ?? 'GET') !== 'GET') writes.push(path);
    if (path === '/api/v1/projects') return Response.json([project]);
    if (path.endsWith('/workbench/projects/p1')) return Response.json({project_id: 'p1', stage: 'ACTIVE',
      owner_available: true, board: privateBoard, implementation: {status: 'ACTIVE', scope: '首页',
        digest: 'a'.repeat(64), expires_at: '2029-01-01T00:00:00Z', verified_at: '2026-01-01T00:00:00Z',
        increments: mode === 'missing' ? [] : [valid], unverified_increments: mode === 'complete' ? undefined : [pending],
        revoke_digest: mode === 'missing' ? undefined : 'b'.repeat(64)}});
    return Response.json([]);
  });
  mount();
  await screen.findByText(/已批准范围.*首页/);
  expect(!!screen.queryByText(/已批准的增量权限 · 1 项/)).toBe(mode !== 'missing');
  expect(!!screen.queryByText(new RegExp(valid.digest))).toBe(mode !== 'missing');
  expect(screen.queryByText(/已批准的增量权限 · 2 项/)).toBeNull();
  const notes = screen.queryAllByText(/增量权限第 .* 项待核对/);
  expect(notes.map(note => note.textContent)).toEqual(mode === 'complete' ? [] :
    [`增量权限第 ${pending.position} 项待核对，回执核验时间不可用。`]);
  expect(!!screen.queryByRole('button', {name: '撤销实施授权'})).toBe(mode !== 'missing');
  expect(writes).toEqual([]);
});

it('keeps the engineering page readable when the approval verification time is unavailable', async () => {
  const project = {project_id: 'p1', title: 'Work', goal: 'Local', status: 'ACTIVE', metadata: {engineering: {}}};
  vi.stubGlobal('EventSource', class { addEventListener() {} close() {} });
  vi.stubGlobal('fetch', async (path: string) => {
    if (path === '/api/v1/projects') return Response.json([project]);
    if (path.endsWith('/workbench/projects/p1')) return Response.json({project_id: 'p1', stage: 'ACTIVE',
      owner_available: true, unlocked: true, unlocked_until: unlockedUntil(), board: privateBoard,
      implementation: {status: 'UNVERIFIED'}});
    return Response.json([]);
  });
  mount();
  await screen.findByText('批准回执核验时间不可用，待核对。');
  expect(screen.getByText(/首页工单/)).toBeTruthy();
  expect(screen.queryByText(/已批准范围|实施授权 · 生效中/)).toBeNull();
  expect(screen.queryByRole('button', {name: '撤销实施授权'})).toBeNull();
});

it.each(['available','unavailable','completed','revoked','different project'])(
  'keeps only the original stop control when approval time is unverified (%s)', async mode => {
    const project = {project_id:'p1',title:'Work',goal:'Local',status:mode === 'completed' ? 'COMPLETED' : 'ACTIVE',
      metadata:{engineering:{}}};
    const writes:string[] = [];
    vi.stubGlobal('EventSource', class { addEventListener() {} close() {} });
    vi.stubGlobal('fetch', async (path:string, init?:RequestInit) => {
      if ((init?.method ?? 'GET') !== 'GET') writes.push(path);
      return Response.json(path === '/api/v1/projects' ? [project] : path.endsWith('/workbench/projects/p1')
        ? {project_id:mode === 'different project' ? 'p2' : 'p1', stage:'ACTIVE', revoked:mode === 'revoked',
          owner_available:mode !== 'unavailable', board:{...privateBoard, project_status:project.status},
          implementation:{status:'UNVERIFIED', revoke_digest:'b'.repeat(64)}} : []);
    });
    mount();
    await screen.findByText('实施授权 · 未核实');
    expect(screen.queryByText(/已批准范围|授权有效至|实施授权 · 生效中/)).toBeNull();
    const stop=screen.queryByRole<HTMLButtonElement>('button',{name:'撤销实施授权'});
    if (mode === 'available' || mode === 'unavailable') {
      expect(screen.getByText(/撤销摘要 bbbbbbbbbbbb/)).toBeTruthy();
      expect(stop?.disabled).toBe(true);
      fireEvent.change(screen.getByLabelText('撤销原因'),{target:{value:'本轮停止'}});
      expect(stop?.disabled).toBe(mode === 'unavailable');
    } else expect(stop).toBeNull();
    expect(writes).toEqual([]);
  });

it.each([true, false])('offers the official sign-in only for the initiating attempt (current=%s)', async current => {
  const project = {project_id: 'p1', title: 'Work', goal: 'Local', status: 'DRAFT', metadata: {engineering: {}}};
  const open = crypto.randomUUID();
  let started = false;
  let tab: string | null = null;
  vi.stubGlobal('EventSource', class { addEventListener() {} close() {} });
  vi.stubGlobal('fetch', async (path: string, init: RequestInit) => {
    if (path === '/api/v1/projects') return Response.json([project]);
    if (path.endsWith('/native')) {
      started = true;
      tab = new Headers(init.headers).get('X-Workbench-Window');
      return Response.json({status: 'SIGN_IN_BROWSER', open, attempt: 'first'});
    }
    if (path.endsWith('workbench/projects/p1')) return Response.json({
      project_id: 'p1', version: 2, scope: 'Local', stage: 'SCOPING', owner_available: false,
      native: {status: started ? 'SIGN_IN_BROWSER' : 'SIGN_IN', can_connect: !started,
        digest: 'b'.repeat(64), attempt: current ? 'first' : 'other'}
    });
    return Response.json([]);
  });
  mount();
  fireEvent.click(await screen.findByText('连接本机 Codex'));
  if (!current) {
    await screen.findByText(/请回到发起连接的工作台/);
    expect(document.querySelector('form[action$="/native/login"]')).toBeNull();
    return;
  }
  const form = (await screen.findByText('打开官方登录页')).closest('form')!;
  expect(form.method).toBe('post');
  expect(form.getAttribute('action')).toBe('/api/v1/workbench/projects/p1/native/login');
  expect(form.target).toBe('_blank');
  expect(form.getAttribute('rel')).toBe('noopener');
  expect(new FormData(form).get('open')).toBe(open);
  expect(tab).toMatch(/^[0-9a-f-]{36}$/);
  expect(new FormData(form).get('window')).toBe(tab);
  expect(screen.queryByText(/已打开的官方登录窗口|确认角色接续并开始规划|确认实施范围并派单/)).toBeNull();
  expect(document.body.innerText ?? document.body.textContent).not.toContain(open);
});

it.each([
  ['SIGN_IN_BROWSER', /请回到发起连接的工作台/],
  ['CONNECTING', /正在核对本机原生角色/],
  ['SIGN_IN_FAILED', /官方登录已超时/],
])('explains %s without inheriting the initiating tab or assuming login', async (status, copy) => {
  vi.stubGlobal('EventSource', class { addEventListener() {} close() {} });
  vi.stubGlobal('fetch', async (path: string) => Response.json(path === '/api/v1/projects'
    ? [{project_id: 'p1', title: 'Work', goal: 'Local', status: 'DRAFT', metadata: {engineering: {}}}]
    : path.endsWith('workbench/projects/p1') ? {
      project_id: 'p1', version: 2, scope: 'Local', stage: 'SCOPING', owner_available: true,
      native: {status, can_connect: status === 'SIGN_IN_FAILED', digest: 'b'.repeat(64), reason: '官方登录已超时'}
    } : []));
  mount();
  await screen.findByText(copy);
  expect(screen.queryByText(/已打开的官方登录窗口|确认角色接续并开始规划|确认实施范围并派单/)).toBeNull();
  expect(screen.queryByRole('button', {name: '打开官方登录页'})).toBeNull();
  expect(document.querySelector('form[action$="/native/login"]')).toBeNull();
  expect(!!screen.queryByText('连接本机 Codex')).toBe(status === 'SIGN_IN_FAILED');
});

it('separates connecting the local Codex and authorizing new planning seats from delivery', async () => {
  const project = { project_id: 'p1', title: 'Work', goal: 'Goal', status: 'DRAFT', metadata: { engineering: {} } };
  const actions: unknown[] = [];
  const digest = 'a'.repeat(64);
  vi.stubGlobal('EventSource', class { addEventListener() {} close() {} });
  vi.stubGlobal('fetch', async (path: string, init: RequestInit) => {
    if (path === '/api/v1/projects') return Response.json([project]);
    if (path.endsWith('/native')) { actions.push(JSON.parse(String(init.body))); return Response.json({}); }
    if (path.endsWith('workbench/projects/p1')) return Response.json({
      project_id: 'p1', version: 2, scope: 'Local', stage: actions.length < 2 ? 'SCOPING' : 'BASELINE',
      owner_available: true, native: {status: ['SIGN_IN', 'READY', 'CONNECTED'][actions.length],
        can_connect: !actions.length, digest,
        roles: [{role: '根协调者', agent: 'root', model: 'codex'}], previous_root: 'Dot', new_root: 'b'.repeat(64)}
    });
    return Response.json([]);
  });
  mount();
  const connect = await screen.findByRole('button', {name: '连接本机 Codex'});
  expect(actions).toEqual([]);
  fireEvent.click(connect);
  const accept = await screen.findByRole('button', {name: '确认角色接续并开始规划'});
  expect(screen.queryByText('确认实施范围并派单')).toBeNull();
  expect(screen.getByText(/仅授权规划/)).toBeTruthy();
  fireEvent.click(accept);
  await screen.findByText(/等待根协调者提交基准/);
  expect(actions).toEqual([{action: 'connect', digest}, {action: 'succeed', digest}]);
});

it('does not show planning progress after the live native channel is lost', async () => {
  const project = {project_id: 'p1', title: 'Goal', goal: 'Scope', status: 'DRAFT', metadata: {engineering: {}}};
  vi.stubGlobal('EventSource', class { addEventListener() {} close() {} });
  vi.stubGlobal('fetch', async (path: string) => Response.json(path === '/api/v1/projects' ? [project]
    : path.endsWith('workbench/projects/p1') ? {project_id: 'p1', version: 3, scope: 'v1', stage: 'BASELINE',
      native: {status: 'DISCONNECTED', verified_at: '2026-12-01'}} : []));
  mount();
  await screen.findByText(/原会话已断开/);
  expect(screen.queryByText(/根协调者正在准备基准|等待根协调者提交基准/)).toBeNull();
});

it('shows a disconnected approved iteration without offering to reconnect its original launch', async () => {
  const project = {project_id: 'p1', title: 'Goal', goal: 'Scope', status: 'ACTIVE', metadata: {engineering: {}}};
  vi.stubGlobal('EventSource', class { addEventListener() {} close() {} });
  vi.stubGlobal('fetch', async (path: string) => Response.json(path === '/api/v1/projects' ? [project]
    : path.endsWith('workbench/projects/p1') ? {project_id: 'p1', version: 4, scope: 'v2', stage: 'ACTIVE',
      native: {status: 'DISCONNECTED', verified_at: null, digest: 'd'.repeat(64), can_connect: false},
      receipt: {digest: 'a'.repeat(64), verified_at: '2026-12-21T00:00:00Z'}} : []));
  mount();
  await screen.findByText(/原会话已断开/);
  expect(screen.queryByRole('button', {name: '连接本机 Codex'})).toBeNull();
});

it('shows launch binding and distinguishes factual evidence from an owner decision', async () => {
  const project = {project_id: 'p1', title: 'Study', goal: 'Learn', status: 'DRAFT', metadata: {engineering: {}}};
  vi.stubGlobal('EventSource', class { addEventListener() {} close() {} });
  const posts: unknown[] = [];
  vi.stubGlobal('fetch', async (path: string, init: RequestInit) => {
    if (path.endsWith('/objection')) { posts.push(JSON.parse(String(init.body))); return Response.json({}); }
    return Response.json(path === '/api/v1/projects' ? [project] : path.endsWith('workbench/projects/p1')
      ? {project_id:'p1', version:11, scope:'local', stage:'PROPOSE', owner_available:true,
         native:{status:'CONNECTED', launch_ref:'desktop1234'},
         objections: posts.length ? [] : [
           {id:'fact', issue:'FACT', detail:'缺事实', reopen:'核实登记'},
           {id:'owner', issue:'CEO', detail:'请决定范围', reopen:'机主判断'}]} : []);
  });
  mount();
  await screen.findByText(/desktop1234/);
  expect(screen.getByText(/缺事实/)).toBeTruthy();
  expect(screen.getAllByRole('button', {name:'核对并裁决异议'})).toHaveLength(1);
  expect(screen.queryByText(/等待重新提案/)).toBeNull();
  fireEvent.change(screen.getByLabelText('裁决意见'), {target:{value:'保留原范围'}});
  fireEvent.click(screen.getByRole('button', {name:'核对并裁决异议'}));
  await screen.findByText(/等待重新提案/);
  expect(posts).toEqual([{version:11, objection:'owner', rationale:'保留原范围'}]);
});

it('requires an explicit Windows decision to renew planning with metered, uncapped turns', async () => {
  const project = {project_id: 'p1', title: 'Goal', goal: 'Scope', status: 'DRAFT', metadata: {engineering: {}}};
  const posts: unknown[] = [];
  const digest = 'd'.repeat(64);
  vi.stubGlobal('EventSource', class { addEventListener() {} close() {} });
  vi.stubGlobal('fetch', async (path: string, init: RequestInit) => {
    if (path === '/api/v1/projects') return Response.json([project]);
    if (path.endsWith('/native')) { posts.push(JSON.parse(String(init.body))); return Response.json({}); }
    return Response.json(path.endsWith('workbench/projects/p1') ? {
      project_id: 'p1', version: 23, scope: 'v1', stage: posts.length ? 'PROPOSE' : 'REVIEW_PLAN', owner_available: true,
      reason: posts.length ? undefined : 'NATIVE_DISCONNECTED',
      native: {status: posts.length ? 'CONNECTED' : 'RESUME_READY', digest, launch_ref: 'newlaunch', resuming: true,
        records: 10, previous_limit: {requests: 30, tokens: 90000, max_call_tokens: 3000},
        roles: [{role: '独立复核', agent: 'new-reviewer', model: 'codex'}]}
    } : []);
  });
  mount();
  const resume = await screen.findByRole('button', {name: '核对角色并确认取消用量上限'});
  expect(screen.getByText(/保留 10 条规划记录/)).toBeTruthy();
  expect(screen.getByText(/单次 3000/)).toBeTruthy();
  expect(screen.getByText(/独立复核 · new-reviewer/)).toBeTruthy();
  expect(screen.queryByText(/确认实施范围并派单|NATIVE_DISCONNECTED|确认角色接续并开始规划/)).toBeNull();
  expect(posts).toEqual([]);
  fireEvent.click(resume);
  await screen.findByText(/等待重新提案/);
  expect(posts).toEqual([{action: 'resume_unlimited', digest}]);
});

it('keeps old team messages read-only and never displays their text on a locked board', async () => {
  const project = {project_id: 'p1', title: 'Goal', goal: 'Scope', status: 'DRAFT', metadata: {engineering: {}}};
  let unlocked = false;
  vi.stubGlobal('EventSource', class { addEventListener() {} close() {} });
  vi.stubGlobal('fetch', async (path: string) => {
    if (path === '/api/v1/projects') return Response.json([project]);
    if (path.endsWith('/unlock')) { unlocked = true; return Response.json({unlocked}); }
    return Response.json(path.endsWith('workbench/projects/p1') ? {
      project_id: 'p1', version: 24, scope: 'v1', stage: 'PROPOSE', owner_available: true, unlocked,
      unlocked_until: unlocked ? unlockedUntil() : null,
      board: {project_status: 'DRAFT', orders: [], requests: [], roles: {OWNER: '机主', pm: '负责人'},
        messages: [], archived_messages: [{id: 'old', sender: 'old-manager', target: 'OWNER', status: 'RECORDED',
          from_role: '负责人', to_role: '机主', text: '原席位的问题'}]}
    } : []);
  });
  mount();
  const button = await screen.findByRole('button', {name: '本人验证并解锁沟通'});
  expect(screen.queryByText('原席位的问题')).toBeNull();
  fireEvent.click(button);
  await screen.findByText('原席位的问题');
  expect(screen.getByText(/原团队问答/)).toBeTruthy();
  expect(screen.getByText(/重新提问/)).toBeTruthy();
  expect(screen.queryByRole('button', {name: '确认收到'})).toBeNull();
});

it.each(['single', 'mission', 'worker', 'development', 'subsequent', 'gate-close', 'correction'])('binds returned orders to one explicit seat replacement without issuing a second approval (%s)', async (mode) => {
  const specialty = mode !== 'single';
  const project = {project_id: 'p1', title: 'Goal', goal: 'Scope', status: 'ACTIVE', metadata: {engineering: {}}};
  const digest = 'd'.repeat(64);
  const posts: unknown[] = [];
  vi.stubGlobal('EventSource', class { addEventListener() {} close() {} });
  vi.stubGlobal('fetch', async (path: string, init: RequestInit) => {
    if (path === '/api/v1/projects') return Response.json([project]);
    if (path.endsWith('/native')) { posts.push(JSON.parse(String(init.body))); return Response.json({}); }
    return Response.json(path.endsWith('workbench/projects/p1') ? {
      project_id: 'p1', version: 87, scope: 'v1', stage: 'ACTIVE', owner_available: true,
      reason: posts.length ? undefined : 'NATIVE_DISCONNECTED',
      native: {status: posts.length ? 'CONNECTED' : 'ORDERS_READY', digest, launch_ref: 'newlaunch',
        ...(specialty ? {mission_recovery: true, expired: {a: 'retired', b: 'retired'}} : {}),
        ...(mode === 'worker' ? {worker_recovery: true, expired: {}, orders_done: 1, retiring_requests: ['t2']} : {}),
        ...(mode === 'development' ? {worker_recovery: true, development_recovery: true,
          expired: {attempt: 't1'}, orders_done: 0, pending_questions: 1, inherited_files: {'x.js': {}},
          interrupted_review: {key: 'ticket', task: 't3', reserved: 3000}} : {}),
        ...(mode === 'correction' ? {worker_recovery:true, development_recovery:true, expired:{}, orders_done:14,
          correction: {task:'t1',path:'rounds/demo/web/app.js',sha256:'1234567890abcdef',review:'defect-report',
            prior_review:'original-review',receiver:'same-slot',report:'specialty',finding_digest:digest},
          isolated_reviews:[{key:'old-1',task:'x',reserved:3000},{key:'old-2',task:'y',reserved:3000}],
          isolated_close:{key:'old-close',reserved:3000}} : {}),
        ...(mode === 'gate-close' ? {worker_recovery:true, development_recovery:true, acceptance_recovery:true,
          expired:{old:'t1'}, orders_done:12, interrupted_close:{key:'last-message',reserved:3000},
          isolated_reviews:[{key:'original',task:'x',reserved:3000},{key:'another',task:'y',reserved:3000}]} : {}),
        ...(mode === 'subsequent' ? {worker_recovery:true, development_recovery:true, expired:{}, orders_done:1,
          prior_interruption:{key:'original',task:'t0',reserved:3000},
          interrupted_review:{key:'another',task:'t1',reserved:3000}} : {}),
        resuming: true, orders_pending: true, turns: 15, approval: 'a'.repeat(64), build: 'b'.repeat(40),
        orders: [{title: '验收单', task_id: 't1', attempts: 3}, {title: '交付', task_id: 't2', attempts: 0}],
        roles: [{role: '独立复核', agent: 'new-reviewer', model: 'codex'}]}
    } : []);
  });
  mount();
  const resume = await screen.findByRole('button', {name: '核对新角色并接续原工单'});
  expect(screen.getByText(/验收单.*3 次/)).toBeTruthy();
  expect(screen.getByText(/独立复核 · new-reviewer/)).toBeTruthy();
  expect(screen.getByText(/保留 15 条执行记录/)).toBeTruthy();
  if (mode === 'worker') {
    expect(screen.getByText(/保留 1 张已审拆单.*1 张未领取工单/)).toBeTruthy();
    expect(screen.getByText(/归档 1 条原领单提醒.*不转交/)).toBeTruthy();
    expect(screen.queryByText(/重新领取|开发单尚未派发|负责人交付已退改/)).toBeNull();
  } else if (mode === 'development') {
    expect(screen.getByText(/验收单.*过期.*重新领取/)).toBeTruthy();
    expect(screen.getByText(/1 件原文件.*1 条未闭环/)).toBeTruthy();
    expect(screen.getByText(/用量未知.*3000.*从第一页/)).toBeTruthy();
    expect(screen.getByText(/仅在正式退回时.*同角色新席位/)).toBeTruthy();
    expect(screen.getByText(/交付.*未领取/)).toBeTruthy();
    expect(screen.queryByText(/验收单.*未领取|开发单尚未派发|负责人交付已退改/)).toBeNull();
  } else if (mode === 'correction') {
    expect(screen.getByText(/仅一次.*rounds\/demo\/web\/app.js.*1234567890ab/)).toBeTruthy();
    expect(screen.getByText(/验收单.*已完成.*纠错.*重新领取/)).toBeTruthy();
    expect(screen.getByText(/原复核记录.*original-rev.*专业.*defect-repor/)).toBeTruthy();
    expect(screen.getByText(/old-close.*未闭环.*3000/)).toBeTruthy();
    expect(screen.queryByText(/过期租约|仅确认新版本|仅隔离问答/)).toBeNull();
  } else if (mode === 'gate-close') {
    expect(screen.getByText(/last-message.*已答复.*未闭环.*用量未知.*3000/)).toBeTruthy();
    expect(screen.getByText(/原独审.*original.*3000/)).toBeTruthy();
    expect(screen.getByText(/原独审.*another.*3000/)).toBeTruthy();
    expect(screen.getByText(/验收单.*过期.*重新领取/)).toBeTruthy();
    expect(screen.queryByText(/实际开发|从第一页|重新核对原文件/)).toBeNull();
  } else if (mode === 'subsequent') {
    expect(screen.getByText(/上次.*original.*用量未知.*3000/)).toBeTruthy();
    expect(screen.getByText(/another.*用量未知.*3000.*从第一页/)).toBeTruthy();
    expect(screen.getByText(/验收单.*已交付.*重新独审/)).toBeTruthy();
    expect(screen.queryByText(/过期租约|重新核对原文件/)).toBeNull();
    expect(screen.queryByText(/验收单.*未领取|开发单尚未派发|负责人交付已退改/)).toBeNull();
  } else if (specialty) {
    expect(screen.getByText(/2 个已过期.*原工单/)).toBeTruthy();
    expect(screen.queryByText(/负责人交付已退改/)).toBeNull();
  }
  expect(screen.queryByText(/重新提案|确认实施范围并派单|取消用量上限|NATIVE_DISCONNECTED/)).toBeNull();
  expect(posts).toEqual([]);
  fireEvent.click(resume);
  await screen.findByText(/本机通道已连接/);
  expect(posts).toEqual([{action: 'resume_orders', digest}]);
  expect(screen.queryByText(/停用本轮自动接续/)).toBeNull();
});

it.each(['ACTIVE', 'UNAVAILABLE'])('keeps temporary seats opt-in, shows their limit and revokes with a separate digest (%s)', async (state) => {
  const project = {project_id: 'p1', title: 'Goal', goal: 'Scope', status: 'ACTIVE', metadata: {engineering: {}}};
  const digest = 'd'.repeat(64), grant = 'f'.repeat(64), stop = 'b'.repeat(64);
  const posts: unknown[] = [];
  vi.stubGlobal('EventSource', class { addEventListener() {} close() {} });
  vi.stubGlobal('fetch', async (path: string, init: RequestInit) => {
    if (path === '/api/v1/projects') return Response.json([project]);
    if (path.endsWith('/native')) { posts.push(JSON.parse(String(init.body))); return Response.json({}); }
    const expires_at = '2032-07-09T00:00:00Z';
    const native = posts.length ? {status: 'CONNECTED', digest: grant, temporary_seats: {
      state: posts.length === 1 ? state : 'STOPPED', grant, stop_digest: stop, rotations: 2, expires_at}}
      : {status: 'ORDERS_READY', digest, mission_recovery: true, worker_recovery: true,
        development_recovery: true, expired: {}, orders: [], roles: [], orders_done: 14,
        correction: {task:'t1',path:'web/app.js',sha256:digest,review:'r',prior_review:'old',receiver:'w',
          report:'specialty',finding_digest:digest,integration_task:'join-12'}, temporary_option: {digest: grant, policy: {expires_at}}};
    return Response.json(path.endsWith('workbench/projects/p1') ? {
      project_id: 'p1', version: 9, scope: 'v1', stage: 'ACTIVE', owner_available: true, native} : []);
  });
  mount();
  const opt = await screen.findByRole('button', {name: '核对纠错并允许本轮同岗自动接续'});
  expect(screen.getByText(/集成工单 join-12.*只读.*web\/app\.js.*文件权限/)).toBeTruthy();
  expect(screen.getByRole('button', {name: '核对新角色并接续原工单'})).toBeTruthy();
  expect(screen.getByText(/仅本项目本轮.*同角色.*同权限/)).toBeTruthy();
  expect(screen.getByText(/合并核对摘要 ffffffffffff.*最迟至.*2032/)).toBeTruthy();
  expect(posts).toEqual([]);
  fireEvent.click(opt);
  const off = await screen.findByRole('button', {name: '停用本轮自动接续'});
  expect(screen.getByText(/已自动接续 2 次/)).toBeTruthy();
  expect(posts).toEqual([{action: 'resume_orders_temporary', digest: grant}]);
  fireEvent.click(off);
  await screen.findByText(/自动接续已停用/);
  expect(screen.queryByRole('button', {name: '停用本轮自动接续'})).toBeNull();
  expect(posts[1]).toEqual({action: 'stop_temporary', digest: stop});
});

it('prevents new reminders and questions when the original holders are disconnected', async () => {
  const project = {project_id: 'p1', title: 'Goal', goal: 'Scope', status: 'ACTIVE', metadata: {engineering: {}}};
  vi.stubGlobal('EventSource', class { addEventListener() {} close() {} });
  vi.stubGlobal('fetch', async (path: string) => Response.json(path === '/api/v1/projects' ? [project]
    : path.endsWith('workbench/projects/p1') ? {project_id: 'p1', version: 3, scope: 'v1', stage: 'ACTIVE',
      reason: 'NATIVE_DISCONNECTED', owner_available: true, unlocked: true, unlocked_until: unlockedUntil(),
      native: {status: 'SIGN_IN', can_connect: true, resuming: true, orders_pending: true, digest: 'a'.repeat(64)},
      board: {project_status: 'ACTIVE', roles: {OWNER: '机主', old: '负责人'}, requests: [],
        messages: [{id: 'q', task_id: 't1', text: '待办', status: 'RECORDED', sender: 'old', target: 'OWNER'}],
        orders: [{task_id:'t1', title:'上轮验收单', version:1, receiver:'old', phase:'RETURNED',
          waiting_for: [], deliveries: [], questions:1},
          {task_id:'t2', title:'旧提交', version:1, receiver:'old', phase:'SUBMITTED',
          waiting_for: [], deliveries: [], questions:0}]}} : []));
  mount();
  await screen.findByText(/上轮验收单/);
  expect(screen.queryByText('确认收到')).toBeNull();
  expect(screen.queryByText('退回工单整改')).toBeNull();
  expect(screen.queryByText('提醒本人领单')).toBeNull();
  expect(screen.queryByText('提交问题')).toBeNull();
  expect(screen.getByText(/接续前暂停新提问/)).toBeTruthy();
});


it('shows all future worker permissions before approving any mission', async () => {
  const project = { project_id: 'p1', title: 'Offline', goal: 'Goal', status: 'DRAFT', metadata: { engineering: {} } };
  const branches = ['cards', 'web', 'server'].map(key => ({
    key, title: key, minimum: 2, workers: ['w1', 'w2', 'w3'], manager: 'l', brief: 'Design and build',
  }));
  const approval = {
    digest: 'a'.repeat(64), version: 8, expires_at: '2029-01-01T00:00:00Z', instance: 'i1',
    lead: 'l', reviewer: 'r', actors: { l: {agent: 'Lead'}, r: {agent: 'Review'} },
    decision: 'decision', risks: [], budget: {requests: null, tokens: null},
    plan: { nodes: [], tasks: [] }, assignments: {}, blocked: [], control_reports: {},
    iteration: {id: 'v2', workspace: 'rounds/v2', sources: {'old/approved.cjs': 'a'.repeat(64)}, branches},
  };
  vi.stubGlobal('EventSource', class { addEventListener() {} close() {} });
  vi.stubGlobal('fetch', async (path: string) => {
    if (path === '/api/v1/projects') return Response.json([project]);
    if (path.endsWith('workbench/projects/p1')) return Response.json({ project_id: 'p1', version: 8, scope: 'Local',
      stage: 'AWAITING_APPROVAL', owner_available: true, approval });
    return Response.json([]);
  });
  mount();
  const button = await screen.findByText('确认实施范围并派单');
  const zone = screen.getByRole('region', {name: '本轮 Worker 权限'});
  expect(zone.closest('details')).toBeNull();
  expect(zone.compareDocumentPosition(button) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  expect(zone.textContent).toContain('old/approved.cjs');
  expect(zone.textContent).toContain('禁止联网');
  expect(zone.textContent).toContain('不再重复验证');
  for (const {key} of branches) {
    const row = screen.getByText('rounds/v2/' + key + '/').closest('li')!;
    expect(row.textContent).toContain('2 至 3 名 Worker');
  }
});

it('offers official sign-in only for a pending next iteration without reopening completed work', async () => {
  const project = { project_id:'p1', title:'Lab', goal:'Goal', status:'COMPLETED', metadata:{engineering:{}} };
  vi.stubGlobal('EventSource', class { addEventListener() {} close() {} });
  vi.stubGlobal('fetch', async (path: string) => Response.json(path === '/api/v1/projects' ? [project] :
    path.endsWith('workbench/projects/p1') ? {project_id:'p1', stage:'ACTIVE', version:3, scope:'Local',
      native:{status:'SIGN_IN_FAILED',digest:'d'.repeat(64),can_connect:true,iteration_login:true},
      board:{project_status:'COMPLETED',roles:{OWNER:'机主'},orders:[],requests:[],messages:[]} } : []));
  mount();
  await screen.findByText('项目已完成');
  expect(screen.getByText('连接本机 Codex')).toBeTruthy();
  expect(document.body.textContent).toContain('只为新一轮恢复登录');
  expect(screen.queryByText(/确认实施范围并派单|确认角色接续并开始规划/)).toBeNull();
});

it('discovers a private request for login on an already open completed project', async () => {
  const project = {project_id:'p1', title:'Lab', goal:'Goal', status:'COMPLETED', metadata:{engineering:{}}};
  let awaiting = false;
  vi.stubGlobal('EventSource', class { addEventListener() {} close() {} });
  vi.stubGlobal('fetch', async (path: string) => Response.json(path === '/api/v1/projects' ? [project] :
    path.endsWith('workbench/projects/p1') ? {project_id:'p1', stage:'ACTIVE', version:3, scope:'Local',
      native: awaiting ? {status:'SIGN_IN_FAILED',digest:'d'.repeat(64),can_connect:true,iteration_login:true}
        : {status:'DISCONNECTED'},
      board:{project_status:'COMPLETED',roles:{OWNER:'机主'},orders:[],requests:[],messages:[]} } : []));
  vi.useFakeTimers({toFake: ['setInterval', 'clearInterval']});
  try {
    mount();
    await screen.findByText('项目已完成');
    expect(screen.queryByText('连接本机 Codex')).toBeNull();
    awaiting = true;
    await act(async () => { await vi.advanceTimersByTimeAsync(16_000); });
    await screen.findByText('连接本机 Codex');
  } finally {
    cleanup();
    vi.useRealTimers();
  }
});

it('keeps the initiating window through a BUSY poll during iteration sign-in', async () => {
  const project = {project_id:'p1', title:'Lab', goal:'Goal', status:'COMPLETED', metadata:{engineering:{}}};
  const open = crypto.randomUUID();
  const client = new QueryClient({defaultOptions: {queries: {retry: false}}});
  let phase = 'SIGN_IN_FAILED';
  let done!: () => void;
  const pending = new Promise<void>(finish => { done = finish; });
  vi.stubGlobal('EventSource', class { addEventListener() {} close() {} });
  vi.stubGlobal('fetch', async (path: string) => {
    if (path === '/api/v1/projects') return Response.json([project]);
    if (path.endsWith('/native')) {
      phase = 'BUSY';
      await pending;
      phase = 'SIGN_IN_BROWSER';
      return Response.json({status:phase, open, attempt:'new'});
    }
    if (path.endsWith('workbench/projects/p1')) return Response.json({
      project_id:'p1', stage:'ACTIVE', version:3, scope:'Local',
      native: phase === 'BUSY' ? {status:phase} : {status:phase, digest:'d'.repeat(64),iteration_login:true,
        can_connect:phase === 'SIGN_IN_FAILED', attempt:'new'},
      board:{project_status:'COMPLETED',roles:{OWNER:'机主'},orders:[],requests:[],messages:[]}
    });
    return Response.json([]);
  });
  mount(client);
  fireEvent.click(await screen.findByText('连接本机 Codex'));
  await vi.waitFor(() => expect(phase).toBe('BUSY'));
  await client.invalidateQueries({queryKey:['workbench','p1']});
  await screen.findByText(/本机通道正在处理请求/);
  done();
  const form = (await screen.findByText('打开官方登录页')).closest('form')!;
  expect(new FormData(form).get('open')).toEqual(open);
  expect(screen.queryByText(/确认角色接续|确认实施范围/)).toBeNull();
});

it('keeps owner cancellation and return text for the same digest through BUSY, without stale actions', async () => {
  const project = {project_id:'p1', title:'Lab', goal:'Goal', status:'DRAFT', metadata:{engineering:{}}};
  const client = new QueryClient({defaultOptions: {queries: {retry: false}}});
  let busy = false, digest = 'a'.repeat(64);
  let finish!: () => void;
  const pending = new Promise<void>(done => { finish = done; });
  vi.stubGlobal('EventSource', class { addEventListener() {} close() {} });
  vi.stubGlobal('fetch', async (path: string) => {
    if (path === '/api/v1/projects') return Response.json([project]);
    if (path.endsWith('/owner')) {
      busy = true;
      await pending;
      busy = false;
      return Response.json({detail:'Windows Hello verification canceled'}, {status:403});
    }
    if (path.endsWith('workbench/projects/p1')) return Response.json({
      project_id:'p1', version:8, scope:'Local', stage:'AWAITING_APPROVAL', owner_available:true,
      native:{status:busy ? 'BUSY' : 'CONNECTED'},
      approval:busy ? undefined : {digest, lead:'l', reviewer:'r', actors:{l:{agent:'L'},r:{agent:'R'}},
        risks:[], budget:{}, plan:{nodes:[],tasks:[]}, assignments:{}, blocked:[]}
    });
    return Response.json([]);
  });
  mount(client);
  fireEvent.change(await screen.findByLabelText('退回原因'), {target: {value:'缺交付路径'}});
  fireEvent.click(screen.getByRole('button', {name:'退回提案'}));
  await vi.waitFor(() => expect(busy).toBe(true));
  await client.invalidateQueries({queryKey:['workbench','p1']});
  await screen.findByText(/本机通道正在处理请求/);
  expect(screen.queryByText('退回提案')).toBeNull();
  finish();
  await screen.findByText(/Windows Hello verification canceled/);
  expect((screen.getByLabelText('退回原因') as HTMLTextAreaElement).value).toBe('缺交付路径');
  digest = 'f'.repeat(64);
  await client.invalidateQueries({queryKey:['workbench','p1']});
  await screen.findByText(/核对全部权限和版本.*ffffffffffff/);
  expect((screen.getByLabelText('退回原因') as HTMLTextAreaElement).value).toBe('');
  expect(screen.queryByText(/Windows Hello verification canceled/)).toBeNull();
});

it('requires a fresh explicit observation check together with the exact scope and allows return without it', async () => {
  const project = {project_id:'p1', title:'Lab', goal:'Goal', status:'DRAFT', metadata:{engineering:{}}};
  const client = new QueryClient({defaultOptions: {queries: {retry: false}}});
  const sent: unknown[] = [];
  let scope = 'a'.repeat(64);
  const proof = 'c'.repeat(64);
  vi.stubGlobal('EventSource', class { addEventListener() {} close() {} });
  vi.stubGlobal('fetch', async (path: string, init: RequestInit) => {
    if (path === '/api/v1/projects') return Response.json([project]);
    if (path.endsWith('/owner')) {
      sent.push(JSON.parse(String(init.body)));
      return Response.json({detail:'已取消'}, {status:422});
    }
    if (path.endsWith('workbench/projects/p1')) return Response.json({
      project_id:'p1', version:8, scope:'Local', stage:'AWAITING_APPROVAL', owner_available:true,
      approval:{digest:scope, lead:'l', reviewer:'r', actors:{l:{agent:'L'},r:{agent:'R'}},
        risks:[], budget:{}, plan:{nodes:[],tasks:[]}, assignments:{}, blocked:[], test_digest:proof,
        pending_tests:[{objection:'test-1', detail:'旧请求覆盖订正', reopen:'核对回执', summary:'双窗口实测旧请求被拒绝'}]}
    });
    return Response.json([]);
  });
  mount(client);
  const approve = await screen.findByRole('button', {name:'确认实施范围并派单'});
  expect((approve as HTMLButtonElement).disabled).toBe(true);
  expect(screen.getByText('双窗口实测旧请求被拒绝')).toBeTruthy();
  fireEvent.click(screen.getByRole('checkbox', {name:/我已核对/}));
  expect((approve as HTMLButtonElement).disabled).toBe(false);
  const previous = scope;
  scope = 'b'.repeat(64);
  await client.invalidateQueries({queryKey:['workbench','p1']});
  await screen.findByText(/核对全部权限和版本.*bbbbbbbbbbbb/);
  expect((screen.getByRole('checkbox') as HTMLInputElement).checked).toBe(false);
  expect((approve as HTMLButtonElement).disabled).toBe(true);
  fireEvent.click(screen.getByRole('checkbox'));
  fireEvent.click(approve);
  await screen.findByText(/已取消/);
  expect(sent).toEqual([{action:'approve', digest:scope, test_digest:proof, reason:''}]);
  expect((screen.getByRole('checkbox') as HTMLInputElement).checked).toBe(false);
  fireEvent.change(screen.getByLabelText('退回原因'), {target:{value:'核对范围'}});
  fireEvent.click(screen.getByRole('button',{name:'退回提案'}));
  await vi.waitFor(() => expect(sent).toHaveLength(2));
  expect(sent[1]).toEqual({action:'return',digest:scope,reason:'核对范围'});
  expect(JSON.stringify(sent)).not.toContain(previous);
});

it('shows a staged protocol observation without prompting again before proposal review', async () => {
  const project = {project_id:'p1', title:'Lab', goal:'Goal', status:'DRAFT', metadata:{engineering:{}}};
  vi.stubGlobal('EventSource', class { addEventListener() {} close() {} });
  vi.stubGlobal('fetch', async (path: string) => Response.json(path === '/api/v1/projects' ? [project] :
    path.endsWith('workbench/projects/p1') ? {project_id:'p1', version:3, stage:'PROPOSE', scope:'Local',
      owner_available:true, objections:[{id:'o', issue:'TEST', detail:'并发', reopen:'不同窗口', pending_test:{
        summary:'已预检旧页冲突，等待复核'}}]} : []));
  mount();
  await screen.findByText('已预检旧页冲突，等待复核');
  expect(screen.queryByText('本人核实实验记录')).toBeNull();
  expect(screen.queryByText('确认实施范围并派单')).toBeNull();
});

it('uses the verified workbench session for one direct answer and stops showing content on sign-out', async () => {
  const project = {project_id:'p1', title:'Work', goal:'Local', status:'ACTIVE', metadata:{engineering:{}}};
  const deadline = unlockedUntil();
  const message = {id:'q1', sender:'manager', target:'OWNER', task_id:'t1', text:'Which page?', status:'RECORDED', answer:''};
  const actions: string[] = [];
  let ended = false;
  let tab = '';
  vi.stubGlobal('EventSource', class { addEventListener() {} close() {} });
  vi.stubGlobal('fetch', async (path: string, init: RequestInit) => {
    if (path === '/api/v1/projects') return Response.json([project]);
    if (!path.includes('/workbench/projects/p1')) return Response.json([]);
    const window = new Headers(init.headers).get('X-Workbench-Window') ?? '';
    if (!tab) tab = window;
    expect(window).toBeTruthy();
    expect(window).toEqual(tab);
    if (path.endsWith('/messages')) {
      const body = JSON.parse(String(init.body));
      expect(body).toMatchObject({message_id:'q1', task_id:'t1', text:'Home'});
      actions.push(body.action);
      message.status = 'ANSWERED';
      message.answer = body.text;
      return Response.json({});
    }
    if (path.endsWith('/lock')) {
      actions.push('lock');
      ended = true;
      return Response.json({unlocked:false});
    }
    if (init.method === 'POST') actions.push(path);
    if (ended) return new Promise(() => {});
    return Response.json({project_id:'p1', stage:'ACTIVE', owner_available:true, unlocked:true,
      communication:'VERIFIED', unlocked_until:deadline,
      board:{project_status:'ACTIVE', roles:{OWNER:'机主', manager:'负责人'}, messages:[message], requests:[], orders:[]}});
  });
  mount();
  fireEvent.change(await screen.findByLabelText('答复 Which page?'), {target:{value:'Home'}});
  expect(screen.queryByText(/解锁沟通|恢复本人身份/)).toBeNull();
  fireEvent.click(screen.getByRole('button', {name:'提交答复'}));
  await screen.findByText(/已答复，待发问人确认/);
  fireEvent.click(screen.getByRole('button', {name:'结束本窗口沟通'}));
  await screen.findByText(/本窗口.*身份/);
  expect(screen.getByText(/待闭环 1 条/)).toBeTruthy();
  expect(screen.queryByText(/Which page|Home/)).toBeNull();
  expect(actions).toEqual(['answer','lock']);
});

it('offers identity recovery without triggering it from navigation or granting implementation', async () => {
  const project = {project_id:'p1', title:'Work', goal:'Local', status:'ACTIVE', metadata:{engineering:{}}};
  const requests: string[] = [];
  vi.stubGlobal('EventSource', class { addEventListener() {} close() {} });
  vi.stubGlobal('fetch', async (path: string, init: RequestInit) => {
    if (path === '/api/v1/projects') return Response.json([project]);
    if (init.method === 'POST') requests.push(path);
    if (path.endsWith('/unlock')) return Response.json({detail:'取消验证'}, {status:422});
    if (!path.endsWith('/workbench/projects/p1')) return Response.json([]);
    return Response.json({project_id:'p1', stage:'ACTIVE', owner_available:true, unlocked:false,
      communication:'RECOVERY_REQUIRED', board:privateBoard});
  });
  mount();
  const recover = await screen.findByRole('button', {name:'恢复本人身份'});
  expect(requests).toEqual([]);
  expect(screen.queryByText(/解锁沟通|缓存中的问题|缓存中的整改正文/)).toBeNull();
  fireEvent.click(recover);
  await screen.findByText(/取消验证/);
  expect(requests).toEqual(['/api/v1/workbench/projects/p1/unlock']);
  expect(screen.queryByText(/缓存中的问题|缓存中的整改正文|提交答复/)).toBeNull();
});

it('does not show cached owner content on return before checking the current session', async () => {
  const project = {project_id:'p1', title:'Work', goal:'Local', status:'ACTIVE', metadata:{engineering:{}}};
  const client = new QueryClient({defaultOptions:{queries:{retry:false, staleTime:Infinity}}});
  client.setQueryData(['workbench','p1'], {project_id:'p1', stage:'ACTIVE', owner_available:true,
    communication:'VERIFIED', unlocked:true, unlocked_until:unlockedUntil(), board:privateBoard});
  let refreshed = false;
  vi.stubGlobal('EventSource', class { addEventListener() {} close() {} });
  vi.stubGlobal('fetch', async (path: string) => {
    if (path === '/api/v1/projects') return Response.json([project]);
    if (path.endsWith('/workbench/projects/p1')) {
      refreshed = true;
      return new Promise(() => {});
    }
    return Response.json([]);
  });
  mount(client);
  await screen.findByText('项目问答');
  expect(screen.queryByText(/缓存中的问题|缓存中的整改正文|提交答复/)).toBeNull();
  expect(refreshed).toBe(true);
});

it('offers read-only questions when the registered planning team has no live controller', async () => {
  const project = {project_id: 'p1', title: 'Goal', goal: 'Scope', status: 'DRAFT', metadata: {engineering: {}}};
  vi.stubGlobal('EventSource', class { addEventListener() {} close() {} });
  vi.stubGlobal('fetch', async (path: string) => Response.json(path === '/api/v1/projects' ? [project]
    : path.endsWith('workbench/projects/p1') ? {project_id: 'p1', version: 3, scope: 'v1', stage: 'PROPOSE',
      reason: 'NATIVE_DISCONNECTED', communication: 'VERIFIED', unlocked: true, unlocked_until: unlockedUntil(),
      native: {status: 'DISCONNECTED', verified_at: '2026-12-01'},
      board: {project_status: 'DRAFT', roles: {OWNER: '机主', prior: '负责人'}, requests: [], orders: [],
        messages: [{id: 'q', text: '规划中留存的问题', status: 'RECORDED', sender: 'prior', target: 'OWNER'}]}} : []));
  mount();
  await screen.findByText('规划中留存的问题');
  expect(screen.queryByText(/确认收到|提交问题|提交答复/)).toBeNull();
  expect(screen.getByText(/接续前暂停新提问/)).toBeTruthy();
});

it('controls only a verified current dispatch and waits for the actual refreshed mode', async () => {
  const project = {project_id:'p1', title:'Work', goal:'Local', status:'ACTIVE', metadata:{engineering:{}}};
  const writes: unknown[] = [];
  let paused = false;
  const expiry = unlockedUntil();
  let tab = '';
  vi.stubGlobal('EventSource', class { addEventListener() {} close() {} });
  vi.stubGlobal('fetch', async (path: string, init: RequestInit) => {
    if (path === '/api/v1/projects') return Response.json([project]);
    if (!path.startsWith('/api/v1/workbench/projects/p1')) return Response.json([]);
    const window = new Headers(init.headers).get('X-Workbench-Window') ?? '';
    if (!tab) tab = window;
    expect(window).toBeTruthy();
    expect(window).toEqual(tab);
    if (init.method === 'POST') {
      expect(path).toBe('/api/v1/workbench/projects/p1/dispatch');
      writes.push(JSON.parse(String(init.body)));
      paused = !paused;
      return Response.json({});
    }
    return Response.json({project_id:'p1', stage:'ACTIVE', owner_available:true, unlocked:true,
      communication:'VERIFIED', unlocked_until:expiry,
      dispatch:{status:paused ? 'PAUSED' : 'WAITING', calls:4, attached:true, in_flight:false,
        control:paused ? 'paused' : 'live', waiting:paused ? [] : [{task:'task-1',reason:'OWNER'}]},
      board:{project_status:'ACTIVE', roles:{OWNER:'机主'}, messages:[], requests:[], orders:[]}});
  });
  mount();
  await screen.findByText(/task-1.*等待机主答复/);
  expect(writes).toEqual([]);
  fireEvent.click(screen.getByRole('button', {name:'暂停自动调度'}));
  fireEvent.click(await screen.findByRole('button', {name:'恢复自动调度'}));
  await screen.findByText(/task-1.*等待机主答复/);
  expect(writes).toEqual([{action:'pause',control:'live'}, {action:'resume',control:'paused'}]);
});

it.each([['DETACHED', /原桌面通道已断开/], ['RECONCILE', /等待核对原调用/], ['EXPIRED', /本轮授权已到期/]])(
  'never offers a control on stale or uncertain status %s', async (status, label) => {
    const project = {project_id:'p1', title:'Work', goal:'Local', status:'ACTIVE', metadata:{engineering:{}}};
    vi.stubGlobal('EventSource', class { addEventListener() {} close() {} });
    vi.stubGlobal('fetch', async (path: string) => {
      if (path === '/api/v1/projects') return Response.json([project]);
      if (!path.endsWith('/workbench/projects/p1')) return Response.json([]);
      return Response.json({project_id:'p1', stage:'ACTIVE', unlocked:false, communication:'RECOVERY_REQUIRED',
        dispatch:{status, calls:4, in_flight:false, attached:false, waiting:[]}, board:privateBoard});
    });
    mount();
    await screen.findByText(label);
    expect(screen.queryByRole('button', {name:/自动调度/})).toBeNull();
  });


it.each(['NO_GRANT','READY'] as const)('keeps a %s initial probe offer distinct from dispatch and succession', async (status) => {
  const project = {project_id:'p1',title:'Work',goal:'Goal',status:'DRAFT',metadata:{engineering:{}}};
  const actions: unknown[] = [], digest = 'c'.repeat(64);
  vi.stubGlobal('EventSource', class { addEventListener() {} close() {} });
  vi.stubGlobal('fetch', async (path: string, init: RequestInit) => {
    if (path === '/api/v1/projects') return Response.json([project]);
    if (path.endsWith('/native')) { actions.push(JSON.parse(String(init.body))); return Response.json({}); }
    if (path.endsWith('workbench/projects/p1')) return Response.json({
      project_id:'p1',version:2,scope:'Preserve the selected graph point',stage:actions.length?'BASELINE':'SCOPING',
      owner_available:true,native:{status:actions.length?'CONNECTED':'INITIAL_BOOTSTRAP_READY',digest,
        bootstrap_status:status,launch_ref:'private-dsh',expires_at:'2030-01-01T00:00:00Z',
        roles:[{role:'worker',agent:'fixture-native-agent',model:'fixture-model'}]}
    });
    return Response.json([]);
  });
  mount();
  const start = await screen.findByRole('button',{name:status === 'NO_GRANT'?'核对探针用量与首次规划授权':'继续已批准的首次核验'});
  expect(screen.queryByRole('button',{name:'确认角色接续并开始规划'})).toBeNull();
  expect(screen.queryByRole('button',{name:'确认实施范围并派单'})).toBeNull();
  expect(screen.getByText(/实际账单待核/)).toBeTruthy();
  expect(actions).toEqual([]);
  fireEvent.click(start);
  await screen.findByText(/等待根协调者提交基准/);
  expect(actions).toEqual([{action:'succeed',digest}]);
});

it('keeps external API funding separate from project or implementation approval', async () => {
  const project={project_id:'p1',title:'Work',goal:'Goal',status:'DRAFT',metadata:{engineering:{}}};
  const digest='4'.repeat(64), posts:unknown[]=[];
  vi.stubGlobal('EventSource',class { addEventListener(){} close(){} });
  vi.stubGlobal('fetch',async (path:string,init:RequestInit) => {
    if(path==='/api/v1/projects') return Response.json([project]);
    if(path.endsWith('/external-funding')){posts.push(JSON.parse(String(init.body)));return Response.json({status:'APPROVED'});}
    if(path.endsWith('workbench/projects/p1'))return Response.json({project_id:'p1',version:3,scope:'Math',stage:'BASELINE',
      owner_available:true,native:{status:'CONNECTED', external_window:{status:posts.length?'APPROVED':'NEEDS_CONFIRMATION',
        digest,provider:'openai-direct',model:'gpt-6.2-astra',reasoning:'max',bill_status:'PENDING',
        limits:{logical_turns:96,sdk_requested_output_max:5000,expires_at:'2030-01-01T08:00:00Z'}}}});
    return Response.json([]);
  });
  mount();
  const action=await screen.findByRole('button',{name:'核对并批准本项目的 API 用量'});
  expect(screen.getByText(/外部账单待核/)).toBeTruthy();
  expect(screen.queryByRole('button',{name:'确认实施范围并派单'})).toBeNull();
  expect(posts).toEqual([]);
  fireEvent.click(action);
  await screen.findByText(/用量窗口已批准/);
  expect(posts).toEqual([{digest,choice_id:expect.stringMatching(/^[a-f0-9-]{36}$/)}]);
  expect(screen.queryByRole('button',{name:'核对并批准本项目的 API 用量'})).toBeNull();
});

it('shows a disconnected historical planning hold without an invented cause or a retry', async () => {
  const project={project_id:'p1',title:'Work',goal:'Goal',status:'DRAFT',metadata:{engineering:{}}};
  const posts:string[]=[];
  vi.stubGlobal('EventSource',class { addEventListener(){} close(){} });
  vi.stubGlobal('fetch',async (path:string,init:RequestInit) => {
    if(init?.method==='POST')posts.push(path);
    if(path==='/api/v1/projects') return Response.json([project]);
    if(path.endsWith('workbench/projects/p1'))return Response.json({project_id:'p1',version:3,scope:'Math',stage:'PROPOSE',
      owner_available:true,native:{status:'DISCONNECTED',external_window:{status:'UNSETTLED',
        interruption:{phase:'NO_SAVED_DIAGNOSTIC',failure_class:'UNKNOWN',last_sequence:null}}}});
    return Response.json([]);
  });
  mount();
  await screen.findByText(/该票没有保存故障诊断，原因未知/);
  expect(screen.getByText(/原票和可能的外部费用保留/)).toBeTruthy();
  expect(screen.queryByRole('button',{name:'核对并批准本项目的 API 用量'})).toBeNull();
  expect(posts).toEqual([]);
});

it.each([
  {report:{started_unsettled_recovery_turns:1}, expected:/没有终态，送达及用量未知/},
  {report:{unverified_recovery_returned_turns:1,unverified_recovery_reported_subtotal:111},expected:/原始小计：111，不计入已核实数/},
  {report:{unverified_recovery_turns:1},expected:/阶段或凭证未核实的记录，不能判断是否发送/},
])('renders historical evidence without an approval, retry, or invented receipt $report',async ({report,expected})=>{
  const project={project_id:'p1',title:'Work',goal:'Goal',status:'DRAFT',metadata:{engineering:{}}};
  const posts:string[]=[];
  vi.stubGlobal('EventSource',class { addEventListener(){} close(){} });
  vi.stubGlobal('fetch',async (path:string,init:RequestInit)=>{
    if(init?.method==='POST')posts.push(path);
    if(path==='/api/v1/projects')return Response.json([project]);
    if(path.endsWith('workbench/projects/p1'))return Response.json({project_id:'p1',version:3,scope:'A',stage:'PROPOSE',
      owner_available:true,native:{status:'DISCONNECTED',external_window:{status:'UNSETTLED',interruption:{phase:'NO_SAVED_DIAGNOSTIC',failure_class:'UNKNOWN'},
        host_token_report:{observed_turns:7,turns_with_total:1,unresolved_turns:2,observed_complete_turn_total:55,...report}}}});
    return Response.json([]);
  });
  mount();
  await screen.findByText(expected);
  expect(screen.getByText(/55 tokens（已核实小计）.*未核清 2 轮/)).toBeTruthy();
  if(!('unverified_recovery_returned_turns' in report))expect(screen.queryByText(/返回记录无法核实来源/)).toBeNull();
  expect(screen.queryByRole('button',{name:'核对并批准本项目的 API 用量'})).toBeNull();
  expect(posts).toEqual([]);
});
