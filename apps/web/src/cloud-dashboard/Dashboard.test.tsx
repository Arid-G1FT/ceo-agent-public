// @vitest-environment jsdom
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { Dashboard, exchangeTicket } from './Dashboard';

const empty = {
  project: { project_id: 'p1', title: '交付验收项目', status: 'ACTIVE' },
  kickoff: null,
  decisions: [],
  artifacts: [],
  usage: { status: 'UNAVAILABLE', input_tokens: null, output_tokens: null },
};
const projectId = '12345678-90ab-cdef-1234-567890abcdef';
const hostRequestId = '79a46bf0-11ab-cdef-1234-567890abcdef';
const hostRequestPath = `/dashboard/api/host/requests/${hostRequestId}`;
const hostProject = { ...empty, project: { ...empty.project, project_id: projectId } };
const hostReview = { project_id: projectId, request_id: hostRequestId, host: 'dsh', action: 'pause_project', status: 'AWAITING_OWNER' };

class EventSourceStub extends EventTarget {
  static instances: EventSourceStub[] = [];
  close = vi.fn();

  constructor(public url: string) {
    super();
    EventSourceStub.instances.push(this);
  }

  update(cursor: number, eventId: string, type: string) {
    this.dispatchEvent(new MessageEvent('update', { data: JSON.stringify({
      cursor, event_id: eventId, event_type: type, created_at: '2026-12-02T12:00:00Z',
    }) }));
  }
}

beforeEach(() => {
  window.history.replaceState(null, '', '/dashboard/');
  EventSourceStub.instances = [];
  vi.stubGlobal('EventSource', EventSourceStub);
});

afterEach(() => {
  cleanup();
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

describe('云工作台', () => {
  it('在兑换请求前清除票据 fragment，并以同源会话加载项目', async () => {
    window.history.replaceState(null, '', `/dashboard/?project=old#ticket=${projectId}.one%3Dtime`);
    const request = vi.fn(async (url: string, init?: RequestInit) => {
      expect(window.location.hash).toBe('');
      expect(window.location.search).toBe(`?project=${projectId}`);
      if (url.endsWith('/exchange')) {
        expect(init?.method).toBe('POST');
        expect(init?.credentials).toBe('same-origin');
        expect(init?.referrerPolicy).toBe('same-origin');
        expect(new Headers(init?.headers).get('Authorization')).toBe('Bearer synthetic-owner-key');
        expect(JSON.parse(String(init?.body))).toEqual({ ticket: `${projectId}.one=time` });
        return new Response(null, { status: 200 });
      }
      return Response.json({ ...empty, project: { ...empty.project, project_id: projectId } });
    });
    vi.stubGlobal('fetch', request);

    render(<Dashboard session={exchangeTicket()} />);

    const key = await screen.findByLabelText('所有者密钥');
    expect(request).not.toHaveBeenCalled();
    expect(window.location.hash).toBe('');
    expect(window.location.search).toBe(`?project=${projectId}`);
    fireEvent.change(key, { target: { value: 'synthetic-owner-key' } });
    fireEvent.click(screen.getByRole('button', { name: '验证并打开工作台' }));
    await screen.findByRole('heading', { name: '交付验收项目' });
    expect(request.mock.calls.map(([url]) => url)).toEqual(['/dashboard/api/exchange', `/dashboard/api/state?project_id=${projectId}`]);
    expect(window.location.pathname).toBe('/dashboard/');
    expect(screen.getByText('尚未生成开工报告')).toBeTruthy();
    expect(screen.getByText('当前没有待决策')).toBeTruthy();
    expect(screen.getByText('当前没有交付产物')).toBeTruthy();
    expect(screen.getByText('用量未上报')).toBeTruthy();
  });

  it('续用已有会话、合并重复更新，并从已处理的游标重连', async () => {
    const request = vi.fn(async (_url: string) => Response.json(empty));
    vi.stubGlobal('fetch', request);
    render(<Dashboard session={exchangeTicket()} />);
    await screen.findByRole('heading', { name: '交付验收项目' });
    expect(window.location.search).toBe('?project=p1');
    await waitFor(() => expect(EventSourceStub.instances).toHaveLength(1));
    const [source] = EventSourceStub.instances;

    act(() => {
      source.dispatchEvent(new MessageEvent('snapshot', { data: '{"latest_cursor":50}' }));
      source.update(7, 'evt1', 'HOST_RESULT_SUBMITTED');
      source.update(7, 'evt1', 'HOST_RESULT_SUBMITTED');
    });

    expect(await screen.findAllByText('提交执行结果')).toHaveLength(1);
    await waitFor(() => expect(request).toHaveBeenCalledTimes(2));
    expect(request.mock.calls.map(([url]) => url)).toEqual(['/dashboard/api/state', '/dashboard/api/state?project_id=p1']);
    expect(source.url).toBe('/dashboard/api/events?after=0&project_id=p1');
    vi.useFakeTimers();
    await act(async () => {
      source.dispatchEvent(new Event('error'));
      await vi.advanceTimersByTimeAsync(2_000);
    });
    expect(source.close).toHaveBeenCalled();
    expect(EventSourceStub.instances[1]?.url).toBe('/dashboard/api/events?after=7&project_id=p1');
  });

  it('确认后兑换票据，并在加载项目的同时关闭密钥表单', async () => {
    window.history.replaceState(null, '', '/dashboard/#ticket=short');
    let releaseState: (response: Response) => void = () => {};
    const stateResponse = new Promise<Response>((resolve) => { releaseState = resolve; });
    const request = vi.fn(async (url: string, _init?: RequestInit) => {
      if (url.endsWith('/exchange')) return new Response(null, { status: 200 });
      return stateResponse;
    });
    vi.stubGlobal('fetch', request);
    render(<Dashboard session={exchangeTicket()} />);

    const ownerKey = await screen.findByLabelText('所有者密钥') as HTMLInputElement;
    expect(window.location.hash).toBe('');
    expect(request).not.toHaveBeenCalled();
    fireEvent.change(ownerKey, { target: { value: 'synthetic-owner-key' } });
    fireEvent.click(screen.getByRole('button', { name: '验证并打开工作台' }));
    expect(ownerKey.value).toBe('');
    expect(request.mock.calls[0]).toEqual(['/dashboard/api/exchange', expect.objectContaining({
      body: '{"ticket":"short"}', referrerPolicy: 'same-origin', headers: expect.objectContaining({ Authorization: 'Bearer synthetic-owner-key' }),
    })]);
    await waitFor(() => expect(screen.queryByLabelText('所有者密钥')).toBeNull());
    expect(screen.getByRole('status', { name: '' }).textContent).toContain('正在读取工作台');
    await act(async () => releaseState(Response.json(empty)));
    await screen.findByRole('heading', { name: '交付验收项目' });
    expect(screen.queryByLabelText('所有者密钥')).toBeNull();
  });

  it.each([404, 409])('验证后票据返回 %s 时清除表单并提示重新打开', async (status) => {
    window.history.replaceState(null, '', `/dashboard/#ticket=${projectId}.ticket`);
    const request = vi.fn(async () => new Response(null, { status }));
    vi.stubGlobal('fetch', request);
    render(<Dashboard session={exchangeTicket()} />);

    fireEvent.change(await screen.findByLabelText('所有者密钥'), { target: { value: 'synthetic-owner-key' } });
    fireEvent.click(screen.getByRole('button', { name: '验证并打开工作台' }));

    expect((await screen.findByRole('alert')).textContent).toContain('请从宿主重新打开云工作台');
    expect(screen.queryByLabelText('所有者密钥')).toBeNull();
    expect(request).toHaveBeenCalledTimes(1);
  });

  it('全空白密钥不会提交匿名兑换请求', async () => {
    window.history.replaceState(null, '', '/dashboard/#ticket=short');
    const request = vi.fn(async () => new Response(null, { status: 401 }));
    vi.stubGlobal('fetch', request);
    render(<Dashboard session={exchangeTicket()} />);

    fireEvent.change(await screen.findByLabelText('所有者密钥'), { target: { value: '   ' } });
    fireEvent.click(screen.getByRole('button', { name: '验证并打开工作台' }));

    expect((await screen.findByRole('alert')).textContent).toContain('核对所有者密钥');
    expect(request).not.toHaveBeenCalled();
  });

  it('已有指定项目时拒绝显示其他项目返回的状态', async () => {
    window.history.replaceState(null, '', '/dashboard/?project=p2');
    const request = vi.fn(async (_url: string) => Response.json(empty));
    vi.stubGlobal('fetch', request);
    render(<Dashboard session={exchangeTicket()} />);

    expect((await screen.findByRole('alert')).textContent).toContain('需要有效的工作台邀请');
    expect(window.location.search).toBe('?project=p2');
    expect(request.mock.calls[0]?.[0]).toBe('/dashboard/api/state?project_id=p2');
    expect(EventSourceStub.instances).toHaveLength(0);
  });

  it('切换项目时关闭旧流并清空旧项目的事件', async () => {
    const request = vi.fn(async (url: string) => Response.json(url.endsWith('project_id=p2')
      ? { ...empty, project: { ...empty.project, project_id: 'p2', title: '另一个项目' } }
      : empty));
    vi.stubGlobal('fetch', request);
    render(<Dashboard session={exchangeTicket()} />);
    await screen.findByRole('heading', { name: '交付验收项目' });
    await waitFor(() => expect(EventSourceStub.instances).toHaveLength(1));
    const [oldSource] = EventSourceStub.instances;
    act(() => oldSource.update(1, 'old-event', 'HOST_ATTEMPT_CLAIMED'));
    expect(await screen.findByText('领取执行任务')).toBeTruthy();

    window.history.replaceState(null, '', '/dashboard/?project=p2');
    act(() => oldSource.dispatchEvent(new Event('error')));

    await screen.findByRole('heading', { name: '另一个项目' });
    expect(screen.queryByText('领取执行任务')).toBeNull();
    expect(oldSource.close).toHaveBeenCalled();
    await waitFor(() => expect(EventSourceStub.instances[1]?.url).toBe('/dashboard/api/events?after=0&project_id=p2'));
  });

  it.each([401, 403])('拒绝状态 %s 时隐藏项目且不开启事件流', async (status) => {
    vi.stubGlobal('fetch', vi.fn(async () => new Response('PRIVATE', { status })));
    render(<Dashboard session={exchangeTicket()} />);

    expect((await screen.findByRole('alert')).textContent).toContain('需要有效的工作台邀请');
    expect(screen.queryByText('PRIVATE')).toBeNull();
    expect(EventSourceStub.instances).toHaveLength(0);
  });

  it('呈现报告与有效零用量，并在明确确认后发送和清空临时密钥', async () => {
    const requestedAction = { capability: 'review', params: { limit: 2, items: ['a', 'b'] } };
    let release: (response: Response) => void = () => {};
    const approval = new Promise<Response>((resolve) => { release = resolve; });
    const request = vi.fn(async (url: string, _init?: RequestInit) => {
      if (url.split('?')[0].endsWith('/approve')) return approval;
      return Response.json({
        ...empty,
        kickoff: { title: '开工方案', revision: 'rev-1' },
        decisions: [{ decision_id: 'd1', title: '批准范围', description: '完整说明', reason: '需要明确授权', requested_action: requestedAction, status: 'PENDING' }],
        artifacts: [{ artifact_id: 'a1', name: '交付文档', sha256: 'abcd', review_status: 'AI_REVIEWED', evidence_ids: ['e1'] }],
        usage: { status: 'OBSERVED', input_tokens: 0, output_tokens: 12 },
      });
    });
    vi.stubGlobal('fetch', request);
    render(<Dashboard session={exchangeTicket()} />);

    expect((await screen.findByRole('link', { name: '打开开工报告' })).getAttribute('href')).toBe('/dashboard/api/report?project_id=p1');
    expect(screen.getByText('rev-1')).toBeTruthy();
    expect(within(screen.getByRole('region', { name: '用量' })).getByText('0')).toBeTruthy();
    expect(screen.getByText('未经人工抽验')).toBeTruthy();
    expect(screen.getByText('需要明确授权')).toBeTruthy();
    expect(screen.getByText(/"capability": "review"/)).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: '批准' }));
    expect((screen.getByText(/"capability": "review"/).closest('details') as HTMLDetailsElement).open).toBe(true);
    expect(request).toHaveBeenCalledTimes(1);
    const ownerKey = screen.getByLabelText('所有者密钥') as HTMLInputElement;
    fireEvent.change(ownerKey, { target: { value: 'synthetic-owner-key' } });
    fireEvent.click(screen.getByRole('button', { name: '确认批准' }));
    expect(ownerKey.value).toBe('');
    expect(request).toHaveBeenLastCalledWith('/dashboard/api/decisions/d1/approve?project_id=p1', expect.objectContaining({
      method: 'POST', credentials: 'same-origin', referrerPolicy: 'same-origin', body: JSON.stringify({ requested_action: requestedAction }), headers: expect.objectContaining({
        Authorization: 'Bearer synthetic-owner-key',
      }),
    }));
    await act(async () => release(new Response(null, { status: 204 })));
    expect(await screen.findByText('决策已提交')).toBeTruthy();
  });

  it('实时刷新变更参数后仍提交所见参数，收到 409 后显示新参数并要求重新确认', async () => {
    const requestedAction = { capability: 'review', params: { limit: 2 } };
    let decision = { decision_id: 'd1', title: '批准范围', requested_action: requestedAction, status: 'PENDING' };
    const request = vi.fn(async (url: string, _init?: RequestInit) => {
      if (url.includes('/approve?')) return new Response(null, { status: 409 });
      return Response.json({ ...empty, decisions: [decision] });
    });
    vi.stubGlobal('fetch', request);
    render(<Dashboard session={exchangeTicket()} />);

    fireEvent.click(await screen.findByRole('button', { name: '批准' }));
    decision = { ...decision, requested_action: { ...requestedAction, params: { limit: 3 } } };
    act(() => EventSourceStub.instances[0].update(1, 'updated', 'DECISION_REQUESTED'));
    await waitFor(() => expect(request).toHaveBeenCalledTimes(2));
    expect(screen.getByText(/"limit": 2/)).toBeTruthy();
    expect(screen.queryByText(/"limit": 3/)).toBeNull();
    fireEvent.change(screen.getByLabelText('所有者密钥'), { target: { value: 'synthetic-owner-key' } });
    fireEvent.click(screen.getByRole('button', { name: '确认批准' }));

    expect(request.mock.calls[2]?.[1]?.body).toBe(JSON.stringify({ requested_action: requestedAction }));
    expect((await screen.findByRole('alert')).textContent).toContain('决策状态已变更');
    expect(screen.getByText(/"limit": 3/)).toBeTruthy();
    expect(screen.queryByLabelText('所有者密钥')).toBeNull();
  });

  it('拒绝的提交体保持为空对象', async () => {
    const decision = { decision_id: 'd1', title: '批准范围', requested_action: { capability: 'review' }, status: 'PENDING' };
    const request = vi.fn(async (url: string, _init?: RequestInit) => url.includes('/reject?')
      ? new Response(null, { status: 204 })
      : Response.json({ ...empty, decisions: [decision] }));
    vi.stubGlobal('fetch', request);
    render(<Dashboard session={exchangeTicket()} />);

    fireEvent.click(await screen.findByRole('button', { name: '拒绝' }));
    fireEvent.change(screen.getByLabelText('所有者密钥'), { target: { value: 'synthetic-owner-key' } });
    fireEvent.click(screen.getByRole('button', { name: '确认拒绝' }));

    expect(request.mock.calls[1]).toEqual(['/dashboard/api/decisions/d1/reject?project_id=p1', expect.objectContaining({ body: '{}' })]);
    expect(await screen.findByText('决策已提交')).toBeTruthy();
  });
});

describe('宿主请求确认', () => {
  it('在短链兑换后保留请求号，并仅在机主点击后提交当前项目的明确动作', async () => {
    window.history.replaceState(null, '', `/dashboard/?host_request=${hostRequestId}#ticket=${projectId}.short`);
    const request = vi.fn(async (url: string, _init?: RequestInit) => {
      if (url.endsWith('/exchange')) return new Response(null, { status: 200 });
      if (url.startsWith(`${hostRequestPath}/confirm?`)) return Response.json({ status: 'OK' });
      if (url.startsWith(`${hostRequestPath}?`)) return Response.json(hostReview);
      return Response.json(hostProject);
    });
    vi.stubGlobal('fetch', request);
    render(<Dashboard session={exchangeTicket()} />);

    fireEvent.change(await screen.findByLabelText('所有者密钥'), { target: { value: 'synthetic-login-key' } });
    fireEvent.click(screen.getByRole('button', { name: '验证并打开工作台' }));
    const panel = await screen.findByRole('region', { name: '宿主请求确认' });
    expect(window.location.hash).toBe('');
    expect(new URLSearchParams(window.location.search).get('host_request')).toBe(hostRequestId);
    expect(await within(panel).findByText('交付验收项目')).toBeTruthy();
    expect(within(panel).getByText(projectId)).toBeTruthy();
    expect(within(panel).getByText('请求方自报')).toBeTruthy();
    expect(within(panel).getByText('DSH')).toBeTruthy();
    expect(within(panel).getByText('暂停项目')).toBeTruthy();
    expect(within(panel).getByText('79a46bf0')).toBeTruthy();
    expect(within(panel).getByText('确认前，请回到你刚发起请求的原会话，核对 8 位码、项目和动作。')).toBeTruthy();
    expect(within(panel).getByText(/仅确认本次/)).toBeTruthy();
    expect(request).toHaveBeenCalledWith(`${hostRequestPath}?project_id=${projectId}`, expect.objectContaining({ credentials: 'same-origin' }));

    const owner = within(panel).getByLabelText('所有者密钥') as HTMLInputElement;
    expect(owner.value).toBe('');
    fireEvent.change(owner, { target: { value: 'synthetic-confirm-key' } });
    fireEvent.submit(owner.form!);
    expect(request.mock.calls.filter(([url]) => url.includes('/confirm?'))).toHaveLength(0);
    fireEvent.click(within(panel).getByRole('button', { name: '确认暂停项目' }));
    expect(owner.value).toBe('');
    expect(request).toHaveBeenCalledWith(`${hostRequestPath}/confirm?project_id=${projectId}`, expect.objectContaining({
      method: 'POST', body: '{}', credentials: 'same-origin', redirect: 'error',
      headers: expect.objectContaining({ Authorization: 'Bearer synthetic-confirm-key' }),
    }));
    await screen.findByText('宿主请求已确认。');
    expect(new URLSearchParams(window.location.search).get('host_request')).toBeNull();
    expect(new URLSearchParams(window.location.search).get('project')).toBe(projectId);
  });

  it('读授权显示两项范围和十五分钟上限，并可明确拒绝', async () => {
    window.history.replaceState(null, '', `/dashboard/?project=${projectId}&host_request=${hostRequestId}`);
    const request = vi.fn(async (url: string, _init?: RequestInit) => {
      if (url.includes('/deny?')) return Response.json({ status: 'DENIED' });
      if (url.startsWith(`${hostRequestPath}?`)) return Response.json({ ...hostReview, host: 'codex', action: 'get_handoff' });
      return Response.json(hostProject);
    });
    vi.stubGlobal('fetch', request);
    render(<Dashboard session={exchangeTicket()} />);
    const panel = await screen.findByRole('region', { name: '宿主请求确认' });
    expect(await within(panel).findByText('Codex')).toBeTruthy();
    expect(within(panel).getByText('读取项目交接')).toBeTruthy();
    expect(within(panel).getByText(/仅可读取此项目的事件和交接，最长 15 分钟/)).toBeTruthy();
    fireEvent.change(within(panel).getByLabelText('所有者密钥'), { target: { value: 'synthetic-owner-key' } });
    fireEvent.click(within(panel).getByRole('button', { name: '拒绝请求' }));
    await screen.findByText('宿主请求已拒绝。');
    expect(request).toHaveBeenCalledWith(`${hostRequestPath}/deny?project_id=${projectId}`, expect.objectContaining({ method: 'POST', body: '{}' }));
  });

  it.each(['mismatch', 'expired', 'bad-id'])('拒绝 %s 请求且不给确认入口', async (failure) => {
    const requestId = failure === 'bad-id' ? 'broken' : hostRequestId;
    window.history.replaceState(null, '', `/dashboard/?project=${projectId}&host_request=${requestId}`);
    const request = vi.fn(async (url: string) => url.startsWith(hostRequestPath)
      ? failure === 'mismatch' ? Response.json({ ...hostReview, project_id: 'bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb' })
        : Response.json({ ...hostReview, status: 'EXPIRED_OR_UNKNOWN' }) : Response.json(hostProject));
    vi.stubGlobal('fetch', request);
    render(<Dashboard session={exchangeTicket()} />);
    const panel = await screen.findByRole('region', { name: '宿主请求确认' });
    const alert = await within(panel).findByRole('alert');
    expect(alert.textContent).toContain(failure === 'mismatch' ? '此请求与当前项目不匹配'
      : failure === 'expired' ? '请求已过期或未知' : '无效');
    expect(within(panel).queryByLabelText('所有者密钥')).toBeNull();
    expect(request).toHaveBeenCalledTimes(failure === 'bad-id' ? 1 : 2);
  });

  it('确认前地址切换或提交后网络中断时不会重复发送', async () => {
    const prepare = () => window.history.replaceState(null, '', `/dashboard/?project=${projectId}&host_request=${hostRequestId}`);
    prepare();
    const request = vi.fn(async (url: string, _init?: RequestInit) => {
      if (url.includes('/confirm?')) throw new TypeError('connection lost');
      if (url.startsWith(`${hostRequestPath}?`)) return Response.json(hostReview);
      return Response.json(hostProject);
    });
    vi.stubGlobal('fetch', request);
    const first = render(<Dashboard session={exchangeTicket()} />);
    fireEvent.change(await screen.findByLabelText('所有者密钥'), { target: { value: 'synthetic-owner-key' } });
    window.history.replaceState(null, '', `/dashboard/?project=other&host_request=${hostRequestId}`);
    fireEvent.click(screen.getByRole('button', { name: '确认暂停项目' }));
    expect((await screen.findByRole('alert')).textContent).toContain('此请求与当前项目不匹配');
    expect(request.mock.calls.filter(([url]) => url.includes('/confirm?'))).toHaveLength(0);
    first.unmount();

    prepare();
    render(<Dashboard session={exchangeTicket()} />);
    fireEvent.change(await screen.findByLabelText('所有者密钥'), { target: { value: 'synthetic-owner-key' } });
    fireEvent.click(screen.getByRole('button', { name: '确认暂停项目' }));
    expect((await screen.findByRole('alert')).textContent).toContain('无法确认请求是否已处理');
    expect(screen.queryByRole('button', { name: '确认暂停项目' })).toBeNull();
    expect(new URLSearchParams(window.location.search).get('host_request')).toBe(hostRequestId);
    expect(request.mock.calls.filter(([url]) => url.includes('/confirm?'))).toHaveLength(1);
  });
});

describe('指挥首页和项目赛道', () => {
  const task = { task_id: 'wheel-test', title: '验证事件订阅', status: 'IN_PROGRESS', owner: '验收组',
    dependencies: [], wait_reason: null, attempts: [{ attempt_id: 'run-01', status: 'RUNNING',
      review_status: null, artifact_ids: [], evidence_ids: [] }] };
  const state = { ...hostProject, tasks: [task], progress: { accepted: 0, total: 1, percent: 0 } };

  it('同项目双页切换沿用会话和事件订阅，刷新与后退保留正确页面', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => Response.json(state)));
    render(<Dashboard session={exchangeTicket()} />);
    await screen.findByRole('heading', { name: '交付验收项目' });
    const nav = screen.getByRole('navigation', { name: '工作台视图' });
    fireEvent.click(within(nav).getByRole('link', { name: '项目赛道' }));
    expect(new URLSearchParams(location.search).get('view')).toBe('track');
    expect(new URLSearchParams(location.search).get('project')).toBe(projectId);
    expect(within(nav).getByRole('link', { name: '项目赛道' }).getAttribute('aria-current')).toBe('page');
    expect(EventSourceStub.instances).toHaveLength(1);
    act(() => { window.history.replaceState(null, '', '/dashboard/?project=' + projectId); window.dispatchEvent(new PopStateEvent('popstate')); });
    expect(within(nav).getByRole('link', { name: '指挥首页' }).getAttribute('aria-current')).toBe('page');
  });

  it('任务详情可直接定位当前项目的执行、验收与证据，并可关闭', async () => {
    window.history.replaceState(null, '', '/dashboard/?project=' + projectId + '&view=track&task=wheel-test');
    vi.stubGlobal('fetch', vi.fn(async () => Response.json(state)));
    render(<Dashboard session={exchangeTicket()} />);
    const inspector = await screen.findByRole('dialog', { name: '验证事件订阅' });
    expect(within(inspector).getByText('run-01')).toBeTruthy();
    expect(within(inspector).getByText('验收组')).toBeTruthy();
    fireEvent.click(within(inspector).getByRole('button', { name: '关闭任务检查器' }));
    expect(screen.queryByRole('dialog')).toBeNull();
    expect(new URLSearchParams(location.search).get('view')).toBe('track');
    expect(new URLSearchParams(location.search).has('task')).toBe(false);
  });

  it('任务检查器区分执行结束、未关联评审和真实评审记录', async () => {
    window.history.replaceState(null, '', '/dashboard/?project=' + projectId + '&view=track&task=wheel-test');
    const attempts = [{ ...task.attempts[0], review_status: 'PENDING', review_id: null }, {
      ...task.attempts[0], attempt_id: 'run-02', review_id: 'rev-kernel-02', review_status: 'AI_REVIEWED', reviewer_type: 'HOST_INDEPENDENT' }];
    vi.stubGlobal('fetch', vi.fn(async () => Response.json({ ...state, tasks: [{ ...task, status: 'DONE', accepted: false, attempts }] })));
    render(<Dashboard session={exchangeTicket()} />);
    const inspector = await screen.findByRole('dialog', { name: task.title });
    expect(within(inspector).getByText('执行结束，尚未验收')).toBeTruthy();
    expect(within(inspector).getByText('尚无验收记录')).toBeTruthy();
    expect(within(inspector).getByText('rev-kernel-02')).toBeTruthy();
    expect(within(inspector).getByText('独立宿主评审')).toBeTruthy();
  });
});
