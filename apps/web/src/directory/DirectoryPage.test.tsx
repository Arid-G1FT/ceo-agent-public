// @vitest-environment jsdom
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { createMemoryRouter, MemoryRouter, RouterProvider } from 'react-router-dom';
import { afterEach, expect, it, vi } from 'vitest';
import type { Project } from '../api';
import App from '../App';
import { DirectoryPage } from './DirectoryPage';
import { Engineering } from '../Engineering';

const project: Project = { project_id: 'project-internal', title: '排版计划', goal: '改进标题与段落的排版', status: 'DRAFT' };
const engineering: Project = { ...project, metadata: { engineering: {} } };
const board = {
  project_id: project.project_id, version: 3, revoked: false,
  board: {
    project_status: 'ACTIVE', roles: { OWNER: '发起人', 'member-draft-a': '文稿编辑', 'member-draft-b': '文稿编辑' },
    messages: [
      { id: 'question-internal-a', target: 'OWNER', sender: 'member-draft-a', status: 'RECORDED', task_id: 'task-internal', text: '不可在项目目录公开的原问题' },
      { id: 'question-internal-b', target: 'OWNER', sender: 'member-draft-a', status: 'DELIVERED', task_id: 'task-internal', text: '第二条不得公开的原问题' },
    ],
    orders: [{ task_id: 'task-internal', receiver: 'member-draft-a', phase: 'RETURNED', title: '检查段落样式', deliveries: [] }],
    requests: [],
  },
};

afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

function openDirectory(view: string, projects: Project[], reply?: unknown, status = 200) {
  const request = vi.fn(async () => Response.json(reply, { status }));
  vi.stubGlobal('fetch', request);
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } });
  render(<QueryClientProvider client={client}><MemoryRouter initialEntries={['/workspace/directory?view=' + view]}>
    <DirectoryPage projects={projects} loading={false} />
  </MemoryRouter></QueryClientProvider>);
  return request;
}

function expectCollapsed(value: string, scope: Pick<typeof screen, 'getByText'> = screen) {
  const details = scope.getByText(value, { exact: true }).closest('details');
  expect(details?.open).toBe(false);
  expect(details?.querySelector('summary')?.textContent).toBe('技术详情');
}

it('does not expose cached goals to distinguish projects whose records are unavailable', async () => {
  openDirectory('inbox', [engineering, { ...engineering, project_id:'other', goal:'仅限项目内查看的安排' }], {detail:'forbidden'}, 403);
  await waitFor(() => expect(screen.getAllByText(/无权读取/)).toHaveLength(2));
  expect(screen.queryByText('仅限项目内查看的安排')).toBeNull();
  expect(screen.queryByText(project.goal)).toBeNull();
});

it('keeps the actual version next to each file even when listing the revision first', async () => {
  openDirectory('assets', [project], [
    {artifact_id:'revision', name:'目录.pdf', version:'7', review_status:'AI_REVIEWED'},
    {artifact_id:'original', name:'目录.pdf', version:'2', review_status:'REJECTED'},
  ]);
  const links = await screen.findAllByRole('link', {name:/目录.pdf/});
  expect(links).toHaveLength(2);
  expect(links[0].closest('li')?.textContent).toContain('版本 7');
  expect(links[1].closest('li')?.textContent).toContain('版本 2');
});

it('shows readable registration states and keeps same-name projects distinguishable', async () => {
  openDirectory('projects', [
    { ...project, project_id: 'project-other', status: 'NEW_INTERNAL_STATE' },
    { ...project, project_id: 'registered-suffix', title: '排版计划（第 1 项）' },
    project,
  ]);
  const articles = await screen.findAllByRole('article');
  expect(new Set(articles.map(article => article.getAttribute('aria-label'))).size).toBe(articles.length);
  expect(screen.getByRole('article', { name: '排版计划（第 1 项）' })).toBeTruthy();
  const first = within(screen.getByRole('article', { name: '1 · 排版计划' }));
  const second = within(screen.getByRole('article', { name: '2 · 排版计划' }));
  expect(await first.findByText(/登记状态.*草稿/)).toBeTruthy();
  expect(await second.findByText(/登记状态.*待核对/)).toBeTruthy();
  expectCollapsed(project.project_id, first);
  expectCollapsed('DRAFT', first);
  expectCollapsed('NEW_INTERNAL_STATE', second);
  const firstLink = first.getByRole('link');
  const secondLink = second.getByRole('link');
  expect(new URL(firstLink.getAttribute('href')!, location.origin).searchParams.get('project')).toBe('project-internal');
  expect(new URL(secondLink.getAttribute('href')!, location.origin).searchParams.get('project')).toBe('project-other');
});

it('uses distinct question names, preserves exact destinations and never exposes private question text', async () => {
  openDirectory('inbox', [engineering], board);
  const links = await screen.findAllByRole('link', { name: /答复原问题.*文稿编辑.*检查段落样式/ });
  expect(links).toHaveLength(2);
  expect(links[0].textContent).not.toBe(links[1].textContent);
  expect(links.map(link => new URL(link.getAttribute('href')!, location.origin).searchParams.get('id')))
    .toEqual(['question-internal-a', 'question-internal-b']);
  expectCollapsed('question-internal-a');
  expectCollapsed('RECORDED');
  expect(screen.queryByText(/不得公开|不可在项目目录公开/)).toBeNull();
  fireEvent.click(screen.getByText(/可能需要跟进的工单/));
  expect(screen.getByRole('link', { name: '检查段落样式' })).toBeTruthy();
  expect(screen.getByText(/已退回/)).toBeTruthy();
  expectCollapsed('RETURNED');
});

it('keeps real team member names and folds internal role identifiers', async () => {
  openDirectory('team', [engineering], board);
  const links = await screen.findAllByRole('link', { name: /文稿编辑/ });
  expect(links).toHaveLength(2);
  expect(links[0].textContent).not.toBe(links[1].textContent);
  expect(links.map(link => new URL(link.getAttribute('href')!, location.origin).searchParams.get('id')))
    .toEqual(['member-draft-a', 'member-draft-b']);
  expectCollapsed('member-draft-b');
});

it('uses a readable approval fallback and leaves a blocked project unavailable', async () => {
  const decision = { decision_id: 'decision-internal', project_id: project.project_id, decision_type: 'REASSIGN', status: 'PENDING', requested_action: {} };
  openDirectory('inbox', [project], [decision]);
  const link = await screen.findByRole('link', { name: '更换负责人请求' });
  expect(new URL(link.getAttribute('href')!, location.origin).searchParams.get('id')).toBe(decision.decision_id);
  expectCollapsed('REASSIGN');
  cleanup();
  openDirectory('inbox', [engineering], { detail: 'forbidden' }, 403);
  expect(await screen.findByText(/无权读取，状态未知/)).toBeTruthy();
  expect(within(screen.getByRole('article')).queryByRole('link')).toBeNull();
});

it('names machine files for readers and preserves true names and review outcomes', async () => {
  const assets = [
    { artifact_id: 'machine-a', name: 'g1.json', version: '1', review_status: 'REJECTED' },
    { artifact_id: 'machine-b', name: 'g2.json', version: '1', review_status: 'NEW_REVIEW_STATE' },
    { artifact_id: 'readable-artifact', name: '排版核对清单.pdf', version: '1', review_status: 'AI_REVIEWED' },
  ];
  openDirectory('assets', [project], assets);
  const machineLinks = await screen.findAllByRole('link', { name: /交付文件/ });
  expect(machineLinks).toHaveLength(2);
  expect(machineLinks[0].textContent).not.toBe(machineLinks[1].textContent);
  expect(machineLinks.map(link => new URL(link.getAttribute('href')!, location.origin).searchParams.get('id')))
    .toEqual(['machine-a', 'machine-b']);
  expect(screen.getByRole('link', { name: '排版核对清单.pdf' })).toBeTruthy();
  expect(screen.getByText(/复核未通过/)).toBeTruthy();
  expect(screen.getByText(/复核结果待核对/)).toBeTruthy();
  expect(screen.getByText(/未经人工抽验/)).toBeTruthy();
  for (const value of ['g1.json', 'g2.json', 'REJECTED', 'NEW_REVIEW_STATE']) expectCollapsed(value);
});

const ordinaryProjects = ['a', 'b'].map(id => ({
  ...project, title: '值班安排', project_id: id, status: 'ACTIVE',
  metadata: { execution_mode: 'host', kickoff_report: { revision: id.repeat(64) } },
}));
const ordinaryNodes = ordinaryProjects.flatMap(({ project_id: id }) => [
  { project_id: id, node_id: `manager-${id}`, title: `值班负责人 ${id}`, status: 'ACTIVE', runtime_profile: 'project_manager' },
  { project_id: id, node_id: `retired-${id}`, title: `已撤角色 ${id}`, status: 'CANCELLED' },
]);
const ordinaryTasks = ordinaryProjects.flatMap(({ project_id: id }) => [
  { project_id: id, task_id: `open-${id}`, node_id: `manager-${id}`, title: `核对名单 ${id}`, status: 'READY' },
  { project_id: id, task_id: `closed-${id}`, node_id: `manager-${id}`, title: `已关闭工单 ${id}`, status: 'DONE' },
]);

function openOrdinaryApp(path: string, override = new Map<string, () => Response | Promise<Response>>()) {
  const request = vi.fn(async (url: string, _init?: RequestInit) => {
    const response = override.get(url);
    if (response) return response();
    if (url === '/api/v1/projects') return Response.json(ordinaryProjects);
    const scoped = /^\/api\/v1\/projects\/([^/]+)\/(responsibilities|tasks)$/.exec(url);
    if (scoped) {
      const rows = scoped[2] === 'responsibilities' ? ordinaryNodes : ordinaryTasks;
      return Response.json(rows.filter(row => row.project_id === scoped[1]));
    }
    return Response.json([]);
  });
  vi.stubGlobal('fetch', request);
  vi.stubGlobal('EventSource', class extends EventTarget { close() {} });
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } });
  const router = createMemoryRouter([{ path: '*', element: <App /> }], { initialEntries: [path] });
  render(<QueryClientProvider client={client}><RouterProvider router={router} /></QueryClientProvider>);
  return { request, router, client };
}

it('opens ordinary L1 records in the right same-name project without adding a write control', async () => {
  const { request } = openOrdinaryApp('/workspace/directory?view=team');
  const first = within(await screen.findByRole('article', { name: '1 · 值班安排' }));
  const second = within(screen.getByRole('article', { name: '2 · 值班安排' }));
  expect(await first.findByRole('link', { name: '值班负责人 a' })).toBeTruthy();
  const manager = await second.findByRole('link', { name: '值班负责人 b' });
  expect(second.queryByRole('link', { name: /已撤角色/ })).toBeNull();
  fireEvent.click(manager);
  expect(await screen.findByRole('heading', { name: '角色详情 · 值班负责人 b' })).toBeTruthy();
  expect(screen.queryByRole('heading', { name: '角色详情 · 值班负责人 a' })).toBeNull();
  fireEvent.click(screen.getByRole('link', { name: '返回跨项目目录' }));
  const row = within(await screen.findByRole('article', { name: '2 · 值班安排' }));
  fireEvent.click(await row.findByText('待跟进工单'));
  expect(row.queryByRole('link', { name: /已关闭工单/ })).toBeNull();
  fireEvent.click(row.getByRole('link', { name: '核对名单 b' }));
  expect(await screen.findByRole('heading', { name: '核对名单 b' })).toBeTruthy();
  expect(screen.queryByRole('heading', { name: '核对名单 a' })).toBeNull();
  expect(await screen.findByText(/原工作对话/)).toBeTruthy();
  expect(request.mock.calls.filter(([, init]) => init?.method && init.method !== 'GET')).toHaveLength(0);
});

it.each([
  ['other project task', '/briefing', 'task', 'open-a', 'b'.repeat(64)],
  ['old plan', '/briefing', 'task', 'open-b', 'a'.repeat(64)],
  ['closed task', '/briefing', 'task', 'closed-b', 'b'.repeat(64)],
  ['other project node', '/workspace/organization', 'node', 'manager-a', 'b'.repeat(64)],
  ['retired node', '/workspace/organization', 'node', 'retired-b', 'b'.repeat(64)],
])('fails closed on an ordinary L1 focus after navigation or refresh (%s)', async (_, path, kind, id, round) => {
  const link = path + '?' + new URLSearchParams({ project: 'b', focus: kind, id, round });
  openOrdinaryApp(link);
  expect(await screen.findByText(/无法确认这是本项目本轮/)).toBeTruthy();
  expect(screen.queryByRole('heading', { name: /核对名单|角色详情/ })).toBeNull();
});

const originalReads = [
  { path: '/briefing', kind: 'task', id: 'open-b', resource: 'tasks', name: '原工单', view: 'inbox', entry: '核对名单', heading: '核对名单 b' },
  { path: '/workspace/organization', kind: 'node', id: 'manager-b', resource: 'responsibilities', name: '原负责人', view: 'team', entry: '值班负责人', heading: '角色详情 · 值班负责人 b' },
];
it.each(originalReads.flatMap(original => [401, 403, 503].map(status => ({ ...original, status }))))(
  'reports ordinary L1 original $kind read status $status', async ({ path, kind, id, resource, name, status }) => {
    const link = path + '?' + new URLSearchParams({ project: 'b', focus: kind, id, round: 'b'.repeat(64) });
    const { request } = openOrdinaryApp(link, new Map([
      [`/api/v1/projects/b/${resource}`, () => Response.json({ detail: '不可回显的原始错误' }, { status })],
    ]));
    const message = status === 503 ? `${name}读取失败，状态未知。` : `无权读取${name}，状态未知。`;
    expect(await screen.findByText(message)).toBeTruthy();
    expect(screen.getByRole('link', { name: '返回跨项目目录' })).toBeTruthy();
    expect(screen.queryByText(/无法确认这是本项目本轮|不可回显的原始错误/)).toBeNull();
    expect(screen.queryByRole('heading', { name: /核对名单|角色详情/ })).toBeNull();
    expect(request.mock.calls.every(([, init]) => !init?.method || init.method === 'GET')).toBe(true);
  },
);

it.each(originalReads)(
  'rechecks the ordinary L1 original $kind on back, refresh and recovery', async ({ resource, name, view, entry, heading }) => {
    const fixtures = structuredClone({ ordinaryProjects, ordinaryNodes, ordinaryTasks });
    const url = '/api/v1/projects/b/' + resource;
    const rows = (resource === 'tasks' ? ordinaryTasks : ordinaryNodes).filter(row => row.project_id === 'b');
    let status = 200;
    const overrides = new Map([[url, () => Response.json(status === 200 ? rows : { detail: '不可回显的原始错误' }, { status })]]);
    const { request, router } = openOrdinaryApp('/workspace/directory?view=' + view, overrides);
    const findEntry = async (id: 'a' | 'b') => {
      const article = within(await screen.findByRole('article', { name: (id === 'a' ? '1' : '2') + ' · 值班安排' }));
      if (view === 'inbox') {
        const summary = await article.findByText('待跟进工单');
        if (!summary.closest('details')?.open) fireEvent.click(summary);
      }
      return article.findByRole('link', { name: entry + ' ' + id });
    };
    await findEntry('a');
    const target = await findEntry('b');
    const link = target.getAttribute('href')!;
    fireEvent.click(target);
    expect(await screen.findByRole('heading', { name: heading })).toBeTruthy();
    fireEvent.click(screen.getByRole('link', { name: '返回跨项目目录' }));
    await screen.findByRole('heading', { name: '跨项目工作目录' });

    status = 403;
    await act(async () => { await router.navigate(-1); });
    expect(await screen.findByText(`无权读取${name}，状态未知。`)).toBeTruthy();
    expect(screen.queryByRole('heading', { name: heading })).toBeNull();

    await act(async () => { await router.navigate(-1); });
    const otherEntry = await findEntry('a');
    const failedProject = within(screen.getByRole('article', { name: '2 · 值班安排' }));
    expect(await failedProject.findByText('无权读取，状态未知')).toBeTruthy();
    expect(failedProject.queryByRole('link', { name: entry + ' b' })).toBeNull();
    expect(failedProject.queryByText(/暂无待跟进工单|暂无在任角色|全部完成/)).toBeNull();
    fireEvent.click(otherEntry);
    const otherHeading = view === 'inbox' ? '核对名单 a' : '角色详情 · 值班负责人 a';
    expect(await screen.findByRole('heading', { name: otherHeading })).toBeTruthy();
    expect(screen.queryByRole('heading', { name: heading })).toBeNull();

    status = 503;
    await act(async () => { await router.navigate(-1); });
    const unavailableProject = within(await screen.findByRole('article', { name: '2 · 值班安排' }));
    const listFailure = view === 'inbox' ? '待跟进工单读取失败，状态未知' : '读取失败，状态未知';
    expect(await unavailableProject.findByText(listFailure)).toBeTruthy();
    expect(unavailableProject.queryByRole('link', { name: entry + ' b' })).toBeNull();
    expect(unavailableProject.queryByText(/暂无待跟进工单|暂无在任角色|全部完成/)).toBeNull();

    cleanup();
    const refreshed = openOrdinaryApp(link, overrides);
    expect(await screen.findByText(`${name}读取失败，状态未知。`)).toBeTruthy();
    expect(screen.queryByRole('heading', { name: heading })).toBeNull();
    expect(screen.queryByText(/不可回显的原始错误|全部完成/)).toBeNull();
    status = 200;
    fireEvent.click(screen.getByRole('button', { name: '重新核对' }));
    expect(await screen.findByRole('heading', { name: heading })).toBeTruthy();
    expect(refreshed.router.state.location.pathname + refreshed.router.state.location.search).toBe(link);
    expect([...request.mock.calls, ...refreshed.request.mock.calls].every(([, init]) => !init?.method || init.method === 'GET')).toBe(true);
    expect({ ordinaryProjects, ordinaryNodes, ordinaryTasks }).toEqual(fixtures);
  },
);

it.each(originalReads)(
  'hides the cached ordinary L1 original $kind while permission is rechecked', async ({ path, kind, id, resource, name, heading }) => {
    const round = 'b'.repeat(64);
    const link = path + '?' + new URLSearchParams({ project: 'b', focus: kind, id, round });
    const overrides = new Map<string, () => Response | Promise<Response>>();
    const { request, client } = openOrdinaryApp(link, overrides);
    expect(await screen.findByRole('heading', { name: heading })).toBeTruthy();
    const url = '/api/v1/projects/b/' + resource;
    let refuse = () => {};
    overrides.set(url, () => new Promise<Response>(resolve => {
      refuse = () => resolve(Response.json({ detail: '不可回显的原始错误' }, { status: 401 }));
    }));
    const prior = request.mock.calls.length;
    const key = resource === 'tasks' ? 'directory-ordinary-tasks' : 'directory-ordinary-roles';
    void client.invalidateQueries({ queryKey: [key, 'b', round] });
    try {
      await waitFor(() => expect(request.mock.calls.slice(prior).some(([path]) => path === url)).toBe(true));
      expect(await screen.findByText(`正在核对${name}…`)).toBeTruthy();
      expect(screen.queryByRole('heading', { name: heading })).toBeNull();
    } finally {
      refuse();
    }
    expect(await screen.findByText(`无权读取${name}，状态未知。`)).toBeTruthy();
    expect(screen.queryByRole('heading', { name: heading })).toBeNull();
  },
);

it.each([403, 503])('hides cached projects when a focused ordinary project read returns %s', async status => {
  const round = 'b'.repeat(64);
  const link = '/briefing?' + new URLSearchParams({ project: 'b', focus: 'task', id: 'open-b', round });
  const overrides = new Map<string, () => Response | Promise<Response>>();
  const { client } = openOrdinaryApp(link, overrides);
  expect(await screen.findByRole('heading', { name: '核对名单 b' })).toBeTruthy();
  let fail = () => {};
  overrides.set('/api/v1/projects', () => new Promise<Response>(resolve => {
    fail = () => resolve(Response.json({ detail: '不可回显的原始错误' }, { status }));
  }));
  void client.invalidateQueries({ queryKey: ['projects'], exact: true });
  try {
    expect(await screen.findByText('正在核对原项目与入口类型，请稍候。')).toBeTruthy();
    expect(screen.queryByRole('option', { name: '2 · 值班安排' })).toBeNull();
    expect(screen.queryByRole('heading', { name: '核对名单 b' })).toBeNull();
  } finally {
    fail();
  }
  expect(await screen.findByText(status === 403 ? '无权读取原项目，状态未知。' : '原项目读取失败，状态未知。')).toBeTruthy();
  expect(screen.queryByRole('option', { name: '2 · 值班安排' })).toBeNull();
  expect(screen.queryByText('不可回显的原始错误')).toBeNull();
  overrides.delete('/api/v1/projects');
  fireEvent.click(screen.getByRole('button', { name: '重新核对' }));
  expect(await screen.findByRole('heading', { name: '核对名单 b' })).toBeTruthy();
});

it('distinguishes empty ordinary L1 work from denied and offline reads', async () => {
  openOrdinaryApp('/workspace/directory?view=inbox', new Map([
    ['/api/v1/projects/a/tasks', () => Response.json([])],
    ['/api/v1/projects/b/tasks', () => Response.json({ detail: 'denied' }, { status: 403 })],
  ]));
  const first = within(await screen.findByRole('article', { name: '1 · 值班安排' }));
  const second = within(screen.getByRole('article', { name: '2 · 值班安排' }));
  expect(await first.findByText('本项目暂无待跟进工单。')).toBeTruthy();
  expect(await second.findByText(/无权读取，状态未知/)).toBeTruthy();
  expect(second.queryByText('本项目暂无待跟进工单。')).toBeNull();
  expect(second.getByText('本项目暂无待决策请求。')).toBeTruthy();
  const online = vi.spyOn(navigator, 'onLine', 'get').mockReturnValue(false);
  try {
    fireEvent(window, new Event('offline'));
    expect(await screen.findByText(/离线，无法核对各项目/)).toBeTruthy();
    expect(screen.queryByText('本项目暂无待跟进工单。')).toBeNull();
  } finally {
    online.mockRestore();
    fireEvent(window, new Event('online'));
  }
});

it.each(['answer', 'general question', 'closed', 'mismatched reply', 'other record', 'stale read', 'stale window', 'stale round', 'revoked', 'conflict'])(
  'requires this window’s successful answer and the matching refreshed record (%s)', async variant => {
    const original = variant === 'general question' ? {...board.board.messages[0], task_id:null} : board.board.messages[0];
    const answer = '保留校样';
    const stamp = new Date().toISOString();
    const expiry = new Date(Date.now() + 60000).toISOString();
    const receipt = { ...original, status: 'ANSWERED', answer, answer_at: stamp };
    const posted: string[] = [];
    vi.stubGlobal('fetch', async (path: string, init: RequestInit) => {
      if (init.method === 'POST') {
        posted.push(path);
        expect(JSON.parse(String(init.body))).toMatchObject({action:'answer', message_id:original.id, text:answer});
        if (variant === 'conflict') return Response.json({detail:'changed'}, {status:409});
        return Response.json(variant === 'mismatched reply' ? {...receipt, answer:'别的答复'} : receipt);
      }
      const sent = posted.length > 0;
      const row = sent && variant !== 'stale read' ? {...receipt, status:variant === 'closed' ? 'CLOSED' : 'ANSWERED',
        answer_at:variant === 'other record' ? 'different' : stamp} : original;
      return Response.json({...board, version:sent && variant === 'stale round' ? 4 : 3,
        revoked:sent && variant === 'revoked', unlocked:true, communication:'VERIFIED',
        unlocked_until:sent && variant === 'stale window' ? new Date(Date.now()+120000).toISOString() : expiry,
        board:{...board.board, messages:[row]}});
    });
    const client = new QueryClient({defaultOptions:{queries:{retry:false,gcTime:0}}});
    const focus = {kind:'message', project:project.project_id, id:original.id, round:'[null,3]'};
    render(<QueryClientProvider client={client}><MemoryRouter>
      <Engineering project={engineering} focus={focus} />
    </MemoryRouter></QueryClientProvider>);
    fireEvent.change(await screen.findByLabelText('答复 ' + original.text), {target:{value:answer}});
    fireEvent.click(screen.getByRole('button', {name:'提交答复'}));
    if (variant === 'answer' || variant === 'general question' || variant === 'closed') {
      const status = variant === 'closed' ? /提问人已确认/ : /答复已记录，等待提问人确认/;
      expect(await screen.findByText(status)).toBeTruthy();
      expect(screen.queryByText(/无法确认这是/)).toBeNull();
    } else {
      expect(await screen.findByText(/无法确认这是/)).toBeTruthy();
      expect(screen.queryByText(/答复已记录|提问人已确认/)).toBeNull();
    }
    expect(posted).toEqual(['/api/v1/workbench/projects/project-internal/messages']);
    expect(screen.queryByRole('button', {name:'提交答复'})).toBeNull();
    expect(screen.getByRole('link', {name:'返回跨项目目录'}).getAttribute('href')).toBe('/workspace/directory');
    expect(screen.queryByText(/不可在项目目录公开的原问题|保留校样/)).toBeNull();
  },
);
