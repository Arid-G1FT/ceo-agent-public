// @vitest-environment jsdom
import { afterEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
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

describe('console navigation', () => {
  it('connects the menu button to its navigation and returns focus on Escape', async () => {
    renderApp('/projects/new');
    const menu = await screen.findByRole('button', { name: '打开导航' });
    const nav = screen.getByRole('navigation', { name: '主导航' });
    expect(nav.id).toBeTruthy();
    expect(menu.getAttribute('aria-controls')).toBe(nav.id);
    fireEvent.click(menu);
    expect(menu.getAttribute('aria-expanded')).toBe('true');
    const link = nav.querySelector('a')!;
    link.focus();
    fireEvent.keyDown(link, { key: 'Escape' });
    expect(menu.getAttribute('aria-expanded')).toBe('false');
    expect(document.activeElement).toBe(menu);
  });

  it('closes the menu when another project is selected', async () => {
    vi.stubGlobal('fetch', (url: RequestInfo | URL) => String(url) === '/api/v1/projects'
      ? Promise.resolve(Response.json([{ project_id: 'one', title: '甲项目', status: 'ACTIVE' }, { project_id: 'two', title: '乙项目', status: 'ACTIVE' }]))
      : defaultFetch(url));
    renderApp('/briefing?project=one');
    await screen.findByRole('option', { name: '乙项目' });
    const menu = screen.getByRole('button', { name: '打开导航' });
    fireEvent.click(menu);
    expect(menu.getAttribute('aria-expanded')).toBe('true');
    fireEvent.change(screen.getByLabelText('当前项目'), { target: { value: 'two' } });
    await waitFor(() => expect(menu.getAttribute('aria-expanded')).toBe('false'));
    expect((screen.getByLabelText('当前项目') as HTMLSelectElement).value).toBe('two');
  });
});

describe('first project name', () => {
  it.each([
    ['整理风险清单。然后列出待决事项。', '整理风险清单'],
    ['整理资料。', '整理资料'],
    ['1. 整理收入报表\n2. 检查预算', '整理收入报表'],
    ['1.\n整理收入报表\n2. 检查预算', '整理收入报表'],
    ['12. Compare the quotes. Select a supplier.', 'Compare the quotes'],
    ['1.2.0 补丁说明。保留链接。', '1.2.0 补丁说明'],
    ['校对 README.en.md 和 v2.3.1。再提交。', '校对 README.en.md 和 v2.3.1'],
    ['Check v1.7.2 notes. Provide an update.', 'Check v1.7.2 notes'],
    ['对照收据\n整理差异', '对照收据'],
    ['甲'.repeat(38) + '👩‍💻' + '甲乙丙', '甲'.repeat(38) + '👩‍💻…'],
    ['A'.repeat(42) + '.md', 'A'.repeat(39) + '…'],
  ])('previews and submits the first sentence while preserving the goal', async (goal, title) => {
    const fetchMock = vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
      if (String(input) === '/api/v1/projects' && init?.method === 'POST') return Promise.resolve(Response.json({ project_id: 'new', title, goal }));
      return defaultFetch(input);
    });
    vi.stubGlobal('fetch', fetchMock);
    renderApp('/projects/new');
    fireEvent.change(screen.getByLabelText(/目标/), { target: { value: goal } });
    const form = screen.getByLabelText('项目名称').closest('form')!;
    expect(form.textContent).toContain(title);
    fireEvent.click(screen.getByRole('button', { name: /创建项目/ }));
    await waitFor(() => expect(fetchMock).toHaveBeenCalledWith('/api/v1/projects', expect.objectContaining({ method: 'POST' })));
    const call = fetchMock.mock.calls.find(([url, init]) => String(url) === '/api/v1/projects' && init?.method === 'POST');
    expect(JSON.parse(String(call?.[1]?.body))).toMatchObject({ title, goal });
  });

  it('keeps distinct long project names when the browser lacks a segmenter', () => {
    const original = Object.getOwnPropertyDescriptor(Intl, 'Segmenter');
    try {
      Object.defineProperty(Intl, 'Segmenter', { configurable: true, value: undefined });
      renderApp('/projects/new');
      for (const name of ['甲', '乙']) {
        fireEvent.change(screen.getByLabelText(/目标/), { target: { value: name.repeat(45) } });
        expect(screen.getByLabelText('项目名称').closest('form')!.textContent).toContain(name.repeat(39) + '…');
      }
    } finally {
      if (original) Object.defineProperty(Intl, 'Segmenter', original);
      else Reflect.deleteProperty(Intl, 'Segmenter');
    }
  });

  it('shortens a long default without splitting emoji and submits the preview', async () => {
    const goal = '甲'.repeat(39) + '😀' + '乙'.repeat(10);
    const fetchMock = vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
      if (String(input) === '/api/v1/projects' && init?.method === 'POST') return Promise.resolve(Response.json({ project_id: 'new', goal }));
      return defaultFetch(input);
    });
    vi.stubGlobal('fetch', fetchMock);
    renderApp('/projects/new');
    fireEvent.change(screen.getByLabelText(/目标/), { target: { value: goal } });
    const form = screen.getByLabelText('项目名称').closest('form')!;
    const preview = form.textContent;
    fireEvent.click(screen.getByRole('button', { name: /创建项目/ }));
    await waitFor(() => expect(fetchMock).toHaveBeenCalledWith('/api/v1/projects', expect.objectContaining({ method: 'POST' })));
    const call = fetchMock.mock.calls.find(([url, init]) => String(url) === '/api/v1/projects' && init?.method === 'POST');
    const body = JSON.parse(String(call?.[1]?.body));
    expect(body.goal).toBe(goal);
    expect(body.title).toMatch(/(?:…|\.\.\.)$/);
    expect(Array.from(body.title).length).toBeLessThanOrEqual(40);
    expect(body.title).not.toMatch(/[\uD800-\uDBFF](?![\uDC00-\uDFFF])|(?<![\uD800-\uDBFF])[\uDC00-\uDFFF]/);
    expect(preview).toContain(body.title);
  });

  it('keeps a user-supplied name and the full goal', async () => {
    const fetchMock = vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
      if (String(input) === '/api/v1/projects' && init?.method === 'POST') return Promise.resolve(Response.json({ project_id: 'new' }));
      return defaultFetch(input);
    });
    vi.stubGlobal('fetch', fetchMock);
    renderApp('/projects/new');
    fireEvent.change(screen.getByLabelText(/目标/), { target: { value: '第一句。完整目标。' } });
    fireEvent.change(screen.getByLabelText('项目名称'), { target: { value: '自选项目名' } });
    fireEvent.click(screen.getByRole('button', { name: /创建项目/ }));
    await waitFor(() => expect(fetchMock).toHaveBeenCalledWith('/api/v1/projects', expect.objectContaining({ method: 'POST' })));
    const call = fetchMock.mock.calls.find(([url, init]) => String(url) === '/api/v1/projects' && init?.method === 'POST');
    expect(JSON.parse(String(call?.[1]?.body))).toMatchObject({ title: '自选项目名', goal: '第一句。完整目标。' });
  });
});

const project = { project_id: 'p1', title: '项目简报', goal: '整理资料', status: 'ACTIVE', metadata: {} };

it('keeps same-name project labels consistent in the picker, recent projects and briefing', async () => {
  const rows = [
    { ...project, project_id: 'room-b', title: '周末放映', goal: '核对第二场放映' },
    { ...project, project_id: 'registered-prefix', title: '1 · 周末放映' },
    { ...project, project_id: 'registered-suffix', title: '周末放映（第 1 项）' },
    { ...project, project_id: 'guide', title: '导览服务' },
    { ...project, project_id: 'room-a', title: '周末放映', goal: '核对第一场放映' },
  ];
  vi.stubGlobal('fetch', (url: RequestInfo | URL) => String(url) === '/api/v1/projects'
    ? Promise.resolve(Response.json(rows))
    : defaultFetch(url));
  renderApp('/projects/new?project=room-a');

  await screen.findByRole('option', { name: '导览服务' });
  const picker = screen.getByRole('combobox', { name: '当前项目' }) as HTMLSelectElement;
  expect([...picker.options].map(option => [option.value, option.text])).toEqual([
    ['room-b', '3 · 周末放映'],
    ['registered-prefix', '1 · 周末放映'],
    ['registered-suffix', '周末放映（第 1 项）'],
    ['guide', '导览服务'],
    ['room-a', '2 · 周末放映'],
  ]);
  expect(picker.value).toBe('room-a');
  expect(picker.textContent).not.toMatch(/room-[ab]|核对第[一二]场放映/);

  fireEvent.click(screen.getByRole('button', { name: /3 · 周末放映/ }));
  expect(await screen.findByRole('heading', { level: 1, name: '3 · 周末放映' })).toBeTruthy();
  expect(screen.getByText('核对第二场放映')).toBeTruthy();
  expect((screen.getByRole('combobox', { name: '当前项目' }) as HTMLSelectElement).value).toBe('room-b');
});

function mockRecords(records: Record<string, unknown>) {
  vi.stubGlobal('fetch', async (path: string) => Response.json(path === '/api/v1/projects' ? [project] : records[path] ?? []));
}

it('keeps a changed original out of the download and avoids echoing local errors', async () => {
  const url = '/api/v1/artifacts/a1/download';
  const files = [{ artifact_id: 'a1', name: '简报.md', version: '1', attempt_id: 'r1', review_status: 'AI_REVIEWED' }];
  const requests: string[] = [];
  const statuses = [409, 404, 200];
  vi.stubGlobal('fetch', async (path: string) => {
    if (path === url) {
      requests.push(path);
      return Response.json({ detail: 'internal debug path' }, { status: statuses.shift() });
    }
    return Response.json(path === '/api/v1/projects' ? [project] : path.endsWith('/artifacts') ? files : []);
  });
  renderApp('/delivery?project=p1');
  const link = await screen.findByRole('link', { name: '下载交付物' });
  expect(link.getAttribute('href')).toBe(url);
  for (const message of ['与提交时不一致', '找不到这份原件', '未能下载']) {
    expect(fireEvent.click(link)).toBe(false);
    await waitFor(() => expect(screen.getByRole('alert').textContent).toContain(message));
    expect(document.body.textContent).not.toContain('internal debug path');
  }
  expect(requests).toEqual([url, url, url]);
});

it('keeps the status of each download when switching between deliveries', async () => {
  const files = ['a', 'b'].map(id => ({
    artifact_id: id, name: '同名.md', version: '1', attempt_id: 'run-' + id, review_status: 'AI_REVIEWED',
  }));
  const pending = new Map<string, (response: Response) => void>();
  const requests: string[] = [];
  vi.stubGlobal('fetch', async (path: string) => {
    if (path.endsWith('/download')) {
      const id = path.split('/').at(-2)!;
      requests.push(id);
      return new Promise<Response>(resolve => pending.set(id, resolve));
    }
    return Response.json(path === '/api/v1/projects' ? [project] : path.endsWith('/artifacts') ? files : []);
  });
  renderApp('/delivery?project=p1');
  const download = () => screen.getByRole('link', { name: /下载交付物|正在核对文件/ });
  const first = await screen.findByRole('button', { name: /第 1 份/ });
  const second = screen.getByRole('button', { name: /第 2 份/ });
  fireEvent.click(first);
  fireEvent.click(download());
  fireEvent.click(second);
  fireEvent.click(download());
  await waitFor(() => expect(requests).toEqual(['a', 'b']));
  fireEvent.click(first);
  expect(download().getAttribute('aria-busy')).toBe('true');
  fireEvent.click(download());
  pending.get('a')!(new Response(null, { status: 409 }));
  expect((await screen.findByRole('alert')).textContent).toContain('与提交时不一致');
  fireEvent.click(second);
  expect(screen.queryByRole('alert')).toBeNull();
  pending.get('b')!(new Response(null, { status: 404 }));
  expect((await screen.findByRole('alert')).textContent).toContain('找不到这份原件');
  fireEvent.click(first);
  expect(screen.getByRole('alert').textContent).toContain('与提交时不一致');
  expect(requests).toEqual(['a', 'b']);
});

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

describe('explicit delivery revisions', () => {
  const original = { project_id:'p1', artifact_id:'original', attempt_id:'run1', name:'proof.txt', version:'1',
    content_type:'text/plain', access_scope:'PROJECT', sha256:'a'.repeat(64), review_status:'AI_REVIEWED' };
  const updated = { ...original, artifact_id:'updated', attempt_id:'run2', logical_artifact_id:'original',
    supersedes:'original', version:'2', sha256:'b'.repeat(64) };
  const recorded = (ref: string) => ({status:'RECORDED', ref});
  function readBoard(pending = false) {
    const orders = [original, updated].map((file, i) => ({
      task_id:'job'+i, receiver:'editor', attempt_id:file.attempt_id, deliveries:[file.artifact_id],
      phase:i && pending ? 'SUBMITTED' : 'DONE', review_id:i && pending ? undefined : 'review'+i,
    }));
    return {
      project_id:'p1', version:2, revoked:false,
      board:{project_status:'ACTIVE', roles:{editor:'校对'}, orders, messages:[], requests:[],
        receipt_trail:{schema:1, project_id:'p1', iteration_id:null, approval:recorded('scope'),
          orders:orders.map(o=>({...o,steps:{dispatch:recorded(o.task_id),claim:recorded(o.attempt_id),
            submission:recorded(o.deliveries[0]),independent_review:o.review_id && recorded(o.review_id)}}))}},
    };
  }
  function visit(files: unknown[], board: unknown, path = '/delivery?project=p1') {
    vi.stubGlobal('fetch', async (url: string) => Response.json(
      url === '/api/v1/projects' ? [{...project, metadata:{engineering:{}}}] :
      url === '/api/v1/projects/p1/artifacts' ? files : url === '/api/v1/workbench/projects/p1' ? board :
      url === '/api/v1/projects/p1/tasks' ? [original, updated].map((f, i) => ({
        task_id:'job'+i, title:['封面初校','封面复校'][i], project_id:'p1', attempt_ids:[f.attempt_id]})) : []));
    renderApp(path);
  }
  const download = () => document.querySelector('.artifact-detail a[download]')?.getAttribute('href');

  function visitOrdinary(files: (typeof original & {review_conclusion?:string})[], options:
    {focus?:string; stale?:boolean; unclassified?:boolean; missing?:boolean; later?:string} = {}) {
    const tasks = files.map((f, i) => ({
      task_id:'job'+i,title:['通知原稿','更新通知','单独附件'][i],project_id:'p1',
      attempt_ids:options.stale && i===1 ? [f.attempt_id,'another'] : [f.attempt_id],
      status:f.review_status==='PENDING'||f.review_conclusion==='UNVERIFIED' ? 'UNVERIFIED':'DONE',
    }));
    const current = tasks.map((task,i) => ({...task, latest_delivery:{
      attempt_id:files[i].attempt_id, status:'SUBMITTED', artifact_ids:[files[i].artifact_id],
    }}));
    if (options.later) {
      const empty = ['BLOCKED','FAILED'].includes(options.later);
      const task = {task_id:'job3',title:'其他工作',project_id:'p1',attempt_ids:['newer-attempt'],
        status:empty ? 'UNVERIFIED' : options.later};
      tasks.push(task);
      current.push({...task,latest_delivery:{attempt_id:'newer-attempt',status:empty ? options.later : 'SUBMITTED',
        artifact_ids:empty ? [] : ['missing-artifact']}});
    }
    vi.stubGlobal('fetch', async (url: string) => Response.json(
      url === '/api/v1/projects' ? [options.unclassified ? {...project,metadata:undefined} : project] :
      url === '/api/v1/projects/p1/artifacts' ? files :
      url === '/api/v1/projects/p1/tasks?with_delivery=true' ? (options.missing ? current.slice(0,1) : current) :
      url === '/api/v1/projects/p1/tasks' ? (options.missing ? tasks.slice(0,1) : tasks) : []));
    renderApp('/delivery?project=p1'+(options.focus ? '&focus=asset&id='+options.focus+'&round=' : ''));
  }
  const approved = {...original,review_conclusion:'PASSED'};
  const revised = {...updated,review_conclusion:'PASSED'};

  it.each([true,false])('ordinary edition shows explicit edits and keeps same-name attachments separate, pending=%s', async pending => {
    const next = pending ? {...updated,review_status:'PENDING'} : revised;
    const attachment = {...approved,artifact_id:'other',attempt_id:'run3'};
    visitOrdinary([approved,next,attachment]);
    await waitFor(() => expect(download()).toBe('/api/v1/artifacts/updated/download'));
    expect(screen.getByText(/修订自版本 1/)).toBeTruthy();
    expect(screen.getByRole('button',{name:pending ? /修订待复核/ : /本轮修订/})).toBeTruthy();
    const old = screen.getByRole('button',{name:/历史版本.*版本 1/});
    fireEvent.click(old);
    expect(screen.getByRole('link',{name:'下载历史版本'}).getAttribute('href')).toBe('/api/v1/artifacts/original/download');
    fireEvent.click(screen.getByRole('button',{name:'查看版本 2'}));
    expect(download()).toBe('/api/v1/artifacts/updated/download');
    const other = screen.getByRole('button',{name:/单独附件/});
    expect(other.textContent).not.toMatch(/历史版本|本轮修订|修订待复核/);
    fireEvent.click(other);
    expect(download()).toBe('/api/v1/artifacts/other/download');
  });

  it.each(['stale','missing','unclassified','missing verdict','different project','invalid hash','returned','branch'])(
    'ordinary edition avoids a false latest revision when proof is %s', async reason => {
      const next = {...revised};
      if (reason==='missing verdict') next.review_conclusion='';
      if (reason==='different project') next.project_id='p2';
      if (reason==='invalid hash') next.sha256='unknown';
      if (reason==='returned') next.review_conclusion='UNVERIFIED';
      const files = [approved,next];
      if (reason==='branch') files.push({...revised,artifact_id:'conflict',attempt_id:'run3',version:'3',sha256:'c'.repeat(64)});
      visitOrdinary(files,{stale:reason==='stale',missing:reason==='missing',unclassified:reason==='unclassified'});
      await screen.findByRole('heading',{name:'通知原稿'});
      expect(download()).toBe('/api/v1/artifacts/original/download');
      expect(screen.queryByRole('button',{name:/历史版本|修订待复核|本轮修订/})).toBeNull();
      expect(screen.getByText(/版本关系待核对/)).toBeTruthy();
    });

  it.each(['DONE','UNVERIFIED'])('ordinary edition waits when a later delivery is missing from the archive (%s)', async later => {
    visitOrdinary([approved,revised],{later});
    await screen.findByRole('heading',{name:'通知原稿'});
    expect(screen.getByText(/版本关系待核对/)).toBeTruthy();
    expect(screen.queryByRole('button',{name:/本轮修订|修订待复核|历史版本/})).toBeNull();
    expect(screen.getByRole('link',{name:'下载所选版本'})).toBeTruthy();
  });

  it.each(['BLOCKED','FAILED'])('ordinary edition is not hidden by a separate %s attempt with zero outputs', async later => {
    visitOrdinary([approved,revised],{later});
    await screen.findByRole('button',{name:/本轮修订/});
    expect(download()).toBe('/api/v1/artifacts/updated/download');
    expect(screen.getByRole('button',{name:/历史版本/})).toBeTruthy();
  });

  it('ordinary edition preserves a direct link to the earlier receipt', async () => {
    visitOrdinary([approved,revised],{focus:'original'});
    await screen.findByRole('heading',{name:'通知原稿'});
    expect(download()).toBe('/api/v1/artifacts/original/download');
    expect(document.querySelectorAll('.artifact-row')).toHaveLength(1);
    expect(screen.queryByRole('button',{name:/查看版本 2/})).toBeNull();
  });

  it.each([true, false])('selects the proven revision with its own receipt, pending=%s', async pending => {
    const latest = {...updated, review_status:pending ? 'PENDING' : 'AI_REVIEWED'};
    visit([original, latest], readBoard(pending));
    await waitFor(() => expect(download()).toBe('/api/v1/artifacts/updated/download'));
    expect(await screen.findByRole('heading', {level:2, name:'封面复校'})).toBeTruthy();
    const label = pending ? /修订待复核/ : /本轮修订/;
    expect(screen.getByRole('button', {name:label}).getAttribute('aria-pressed')).toBe('true');
    expect(document.querySelector('.artifact-detail .hash-block code')?.textContent).toBe(latest.sha256);
    expect(document.querySelector('.artifact-detail')?.textContent).toContain(pending ? '暂未确认复核结果' : '未经人工抽验');
    fireEvent.click(screen.getByRole('button', {name:/历史版本.*版本 1/}));
    expect(download()).toBe('/api/v1/artifacts/original/download');
    expect(screen.getByRole('link', {name:'下载历史版本'})).toBeTruthy();
    expect(document.querySelector('.artifact-detail .hash-block code')?.textContent).toBe(original.sha256);
    fireEvent.click(screen.getByRole('button', {name:'查看版本 2'}));
    expect(download()).toBe('/api/v1/artifacts/updated/download');
  });

  it.each(['same name', 'wrong project', 'missing predecessor', 'unrelated family', 'fork', 'stale attempt',
    'old round', 'rejected', 'revoked', 'missing review', 'incomplete archive', 'unverified original'])(
    'does not promote a guess or a conflicting revision (%s)', async reason => {
      const board = readBoard();
      const next: Partial<typeof updated> = {...updated};
      const extra = [];
      if (reason === 'same name') { delete next.logical_artifact_id; delete next.supersedes; }
      if (reason === 'wrong project') next.project_id = 'p2';
      if (reason === 'missing predecessor') next.supersedes = 'absent';
      if (reason === 'unrelated family') next.logical_artifact_id = 'different';
      if (reason === 'fork') extra.push({...updated,artifact_id:'fork',attempt_id:'run3',version:'3'});
      if (reason === 'stale attempt') next.attempt_id = 'expired';
      if (reason === 'old round') Object.assign(board.board.receipt_trail, {iteration_id:'previous'});
      if (reason === 'rejected') next.review_status = 'REJECTED';
      if (reason === 'revoked') board.revoked = true;
      if (reason === 'missing review') board.board.receipt_trail.orders[1].steps.independent_review = recorded('other');
      if (reason === 'incomplete archive') board.board.orders[1].deliveries.push('missing-from-archive');
      if (reason === 'unverified original') board.board.receipt_trail.orders[1].steps.submission.status='CONFLICT';
      visit([original,next,...extra], board);
      await screen.findByRole('heading', {level:2, name:'封面初校'});
      await waitFor(() => expect(document.querySelector('.artifact-detail')?.textContent).toContain(
        reason === 'same name' ? '工单交付文件' : '版本关系待核对'));
      expect(screen.queryByRole('button', {name:/本轮修订|修订待复核|历史版本/})).toBeNull();
      expect(download()).toBe('/api/v1/artifacts/original/download');
    },
  );

  it.each([false, true])('distinguishes a failed sibling from the next revision, pending=%s', async pending => {
    const failed = {...updated, artifact_id:'returned', attempt_id:'earlier', review_conclusion:'UNVERIFIED'};
    const current = {...updated, version:'3', sha256:'d'.repeat(64),
      review_status:pending ? 'PENDING' : 'AI_REVIEWED', review_conclusion:pending ? undefined : 'PASSED'};
    visit([original, failed, current], readBoard(pending));
    const active = await screen.findByRole('button', {name:pending ? /修订待复核.*版本 3/ : /本轮修订.*版本 3/});
    expect(active.getAttribute('aria-pressed')).toBe('true');
    expect(download()).toBe('/api/v1/artifacts/updated/download');
    expect(screen.getByText(/修订自版本 1/)).toBeTruthy();
    fireEvent.click(screen.getByRole('button', {name:/版本 2.*复核未通过/}));
    expect(download()).toBe('/api/v1/artifacts/returned/download');
    expect(document.querySelector('.artifact-detail')?.textContent).toContain('复核未通过');
    expect(document.querySelector('.artifact-detail')?.textContent).not.toContain('AI 已复核');
    expect(screen.getByRole('link', {name:'下载所选版本'})).toBeTruthy();
  });

  it('never promotes a failed review with an inconsistent completed board', async () => {
    visit([original, {...updated,review_conclusion:'UNVERIFIED'}], readBoard());
    await screen.findByRole('button', {name:/复核未通过/});
    expect(download()).toBe('/api/v1/artifacts/original/download');
    expect(screen.queryByRole('button', {name:/本轮修订|修订待复核/})).toBeNull();
  });

  it.each(['pending predecessor', 'bad initial version', 'bad revision version', 'conflicting outcome'])(
    'does not infer a valid chain from inconsistent metadata (%s)', async reason => {
      const first = {...original};
      const next = {...updated};
      if (reason === 'pending predecessor') first.review_status = 'PENDING';
      if (reason === 'bad initial version') first.version = '0';
      if (reason === 'bad revision version') next.version = '2e1';
      if (reason === 'conflicting outcome') Object.assign(next, {review_status:'PENDING',review_conclusion:'PASSED'});
      visit([first, next], readBoard(reason === 'conflicting outcome'));
      await screen.findByText(/版本关系待核对/);
      expect(download()).toBe('/api/v1/artifacts/original/download');
    },
  );

  it('does not hide an unrelated first file or group it by name', async () => {
    const other = {...original, artifact_id:'other', attempt_id:'elsewhere'};
    visit([other, updated, original], readBoard());
    await screen.findByRole('button', {name:/本轮修订/});
    expect(download()).toBe('/api/v1/artifacts/other/download');
    expect(screen.getAllByRole('button', {name:/历史版本/})).toHaveLength(1);
  });

  it('follows an explicit three-version chain even when the file list is not ordered', async () => {
    const middle = {...updated, artifact_id:'middle', attempt_id:'mid', sha256:'c'.repeat(64)};
    const latest = {...updated, supersedes:'middle', version:'3'};
    visit([middle, latest, original], readBoard());
    expect(await screen.findByRole('button', {name:/本轮修订.*版本 3/})).toBeTruthy();
    expect(screen.getAllByRole('button', {name:/历史版本/})).toHaveLength(2);
    expect(download()).toBe('/api/v1/artifacts/updated/download');
    expect(screen.getByText(/修订自版本 2/)).toBeTruthy();
  });

  it('does not call a revision current when a later record points to it without a matching family', async () => {
    const unknown = {...updated, artifact_id:'orphan', attempt_id:'third', version:'3',
      sha256:'d'.repeat(64), logical_artifact_id:'unrelated', supersedes:'updated'};
    visit([original, updated, unknown], readBoard());
    await screen.findByRole('heading', {level:2, name:'封面初校'});
    expect(screen.getByText(/版本关系待核对/)).toBeTruthy();
    expect(screen.queryByRole('button', {name:/本轮修订|修订待复核/})).toBeNull();
  });

  it('keeps the manually selected original after a refreshed review', async () => {
    const client = new QueryClient({ defaultOptions:{queries:{retry:false}} });
    let pending = true;
    vi.stubGlobal('fetch', async (url: string) => Response.json(
      url === '/api/v1/projects' ? [{...project,metadata:{engineering:{}}}] :
      url === '/api/v1/projects/p1/artifacts' ? [original, pending ? {...updated,review_status:'PENDING'} : updated] :
      url === '/api/v1/workbench/projects/p1' ? readBoard(pending) : []));
    render(<QueryClientProvider client={client}><MemoryRouter initialEntries={['/delivery?project=p1']}><App /></MemoryRouter></QueryClientProvider>);
    fireEvent.click(await screen.findByRole('button', {name:/历史版本/}));
    pending = false;
    await client.invalidateQueries();
    expect(await screen.findByRole('button', {name:/本轮修订/})).toBeTruthy();
    expect(download()).toBe('/api/v1/artifacts/original/download');
    expect(screen.getByRole('link', {name:'下载历史版本'})).toBeTruthy();
  });

  it('keeps a specific evidence link bound to the requested receipt without enabling a general download', async () => {
    visit([original,updated], readBoard(), '/delivery?'+new URLSearchParams({
      project:'p1',focus:'asset',id:'original',round:'[null,2]'}));
    await screen.findByRole('region',{name:'本轮交付回执'});
    expect(screen.getByRole('link',{name:'查看项目简报'}).getAttribute('href')).toBe('/briefing?project=p1');
    expect(screen.queryByText(/回原工单/)).toBeNull();
    expect(screen.getByText(original.sha256)).toBeTruthy();
    expect(screen.queryByText(updated.sha256)).toBeNull();
    expect(download()).toBeUndefined();
  });
});
