// @vitest-environment jsdom
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { act, cleanup, fireEvent, render, screen, within } from '@testing-library/react';
import { createMemoryRouter, RouterProvider } from 'react-router-dom';
import { afterEach, expect, it, vi } from 'vitest';
import App from './App';

const registry = '/api/v1/projects';
const projects = ['a', 'b'].map(project_id => ({
  project_id, title: '值班安排', goal: '核对名单', status: 'ACTIVE',
  metadata: { execution_mode: 'host', kickoff_report: { revision: project_id.repeat(64) } },
}));
const targets = [
  { view: 'team', entry: '值班负责人', heading: '角色详情 · 值班负责人', resource: 'responsibilities' },
  { view: 'inbox', entry: '核对名单', heading: '核对名单', resource: 'tasks' },
];

function open(path: string) {
  const streams: Stream[] = [];
  class Stream extends EventTarget {
    close = vi.fn();
    constructor(readonly url: string) {
      super();
      if (streams.length >= 8) throw new Error('Unexpected stream loop');
      streams.push(this);
    }
    // Deliver only explicit snapshots. A reconnect must not start an unbounded test loop.
    snapshot(project_id: string) {
      this.dispatchEvent(new MessageEvent('snapshot', { data: JSON.stringify({ project_id, latest_cursor: 3 }) }));
    }
  }
  vi.stubGlobal('EventSource', Stream);
  const reads: string[] = [];
  let readProjects = async () => Response.json(projects);
  vi.stubGlobal('fetch', async (url: string, init?: RequestInit) => {
    reads.push(url);
    if (reads.length > 60 || (init?.method && init.method !== 'GET')) throw new Error('Unexpected request');
    if (url === registry) return readProjects();
    for (const { project_id } of projects) {
      const prefix = registry + '/' + project_id;
      if (url === prefix + '/responsibilities') return Response.json([
        { project_id, node_id: 'manager', title: '值班负责人 ' + project_id, status: 'ACTIVE' },
      ]);
      if (url === prefix + '/tasks') return Response.json([
        { project_id, task_id: 'order', node_id: 'manager', title: '核对名单 ' + project_id, status: 'READY' },
      ]);
    }
    return Response.json([]);
  });
  const router = createMemoryRouter([{ path: '*', element: <App /> }], { initialEntries: [path] });
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: 10_000, gcTime: 0 } } });
  const { unmount } = render(<QueryClientProvider client={client}><RouterProvider router={router} /></QueryClientProvider>);
  const count = (url: string) => reads.filter(read => read === url).length;

  async function snapshot(response: Response) {
    const source = streams.at(-1)!;
    expect(source.url).toBe(registry + '/b/events/stream');
    let finish!: (response: Response) => void;
    const pending = new Promise<Response>(resolve => { finish = resolve; });
    readProjects = () => pending;
    const before = count(registry);
    act(() => source.snapshot('b'));
    try {
      await screen.findByText('正在核对原项目与入口类型，请稍候。');
      expect(count(registry)).toBe(before + 1);
      expect(screen.queryByRole('option', { name: '2 · 值班安排' })).toBeNull();
      expect(screen.queryByText(/值班负责人 b|核对名单 b/)).toBeNull();
    } finally {
      readProjects = async () => Response.json(projects);
      finish(response);
    }
  }
  return { streams, router, count, snapshot, unmount };
}

afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

it.each(targets)('keeps a single stream while verifying the $view destination on entry, back and reload', async target => {
  const app = open('/workspace/directory?view=' + target.view);
  const second = within(await screen.findByRole('article', { name: '2 · 值班安排' }));
  if (target.view === 'inbox') fireEvent.click(await second.findByText('待跟进工单'));
  const link = await second.findByRole('link', { name: target.entry + ' b' });
  const href = link.getAttribute('href')!;
  fireEvent.click(link);

  async function verify(page: ReturnType<typeof open>) {
    const heading = { name: target.heading + ' b' };
    await screen.findByRole('heading', heading);
    const source = page.streams.at(-1)!;
    const url = registry + '/b/' + target.resource;
    const before = { streams: page.streams.length, projects: page.count(registry), original: page.count(url) };
    await page.snapshot(Response.json(projects));
    await screen.findByRole('heading', heading);
    expect({ streams: page.streams.length, projects: page.count(registry), original: page.count(url) })
      .toEqual({ streams: before.streams, projects: before.projects + 1, original: before.original + 1 });
    expect(source.close).not.toHaveBeenCalled();
    expect(page.router.state.location.pathname + page.router.state.location.search).toBe(href);
  }

  await verify(app);
  const old = app.streams.at(-1)!;
  fireEvent.click(screen.getByRole('link', { name: '返回跨项目目录' }));
  await screen.findByRole('heading', { name: '跨项目工作目录' });
  expect(old.close).toHaveBeenCalledOnce();
  expect(app.streams.at(-1)?.url).toBe(registry + '/a/events/stream');
  const before = app.count(registry);
  act(() => old.snapshot('b'));
  expect(app.count(registry)).toBe(before);
  await act(async () => { await app.router.navigate(-1); });
  await verify(app);
  app.unmount();
  await verify(open(href));
});

it.each([403, 503, 'removed', 'old round'])('does not restore cached details after snapshot verification fails (%s)', async reason => {
  const app = open('/workspace/organization?project=b&focus=node&id=manager&round=' + 'b'.repeat(64));
  await screen.findByRole('heading', { name: '角色详情 · 值班负责人 b' });
  const original = registry + '/b/responsibilities';
  const before = app.count(original);
  await app.snapshot(typeof reason === 'number' ? Response.json({}, { status: reason })
    : Response.json(reason === 'removed' ? [projects[0]] : [{ ...projects[0], project_id: 'b' }]));
  if (typeof reason === 'number') {
    await screen.findByText(reason === 403 ? '无权读取原项目，状态未知。' : '原项目读取失败，状态未知。');
    expect(screen.queryByRole('option', { name: '2 · 值班安排' })).toBeNull();
  } else {
    await screen.findByText(reason === 'removed' ? /本地服务找不到当前项目/ : /无法确认这是本项目本轮/);
  }
  expect(screen.queryByText(/值班负责人 b|核对名单 b/)).toBeNull();
  expect(app.count(original)).toBe(before);
  expect(app.streams).toHaveLength(1);
  if (reason !== 'old round') expect(app.streams[0].close).toHaveBeenCalledOnce();
});
