// @vitest-environment jsdom
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import css from './personal.css?raw';
import { PersonalAgentPage } from './PersonalAgentPage';

const base = '/api/v2/coordinator';
let messages: Record<string, unknown>[];
let projects: Record<string, unknown>[];
let deliveries: Record<string, unknown>[];
let provider = 'UNCONFIGURED';
let failed = false;
let corrected = false;
let requests: { url: string; body: Record<string, unknown> }[];

beforeEach(() => {
  projects = []; deliveries = [];
  localStorage.clear(); messages = []; requests = []; provider = 'UNCONFIGURED'; failed = false; corrected = false;
  vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input).replace(base, '');
    const body = init?.body ? JSON.parse(String(init.body)) : {};
    requests.push({ url, body });
    if (failed) throw new Error('网络不可用');
    let result: unknown = {};
    let status = 200;
    if (url === '/status') result = { coordinator_id: 'chief-of-staff', provider_status: provider };
    if (url === '/sessions') result = { session_id: 's1', coordinator_id: 'chief-of-staff' };
    if (url === '/threads?session_id=s1') result = { items: [{ thread_id: 't1', title: '持续对话' }] };
    if (url === '/threads/t1') result = { thread_id: 't1', messages };
    if (url === '/threads' && init?.method === 'POST') result = { thread_id: 't2', title: body.title };
    if (url === '/threads/t2') result = { thread_id: 't2', messages: [] };
    if (url === '/profile') result = { timezone: 'Asia/Shanghai', proactive_mode: 'observe' };
    if (url.startsWith('/memories?')) result = { items: [{ memory_id: 'mem1', normalized_key: 'language', statement: corrected ? '使用简体中文' : '使用中文', version: corrected ? 2 : 1, source_refs: [{ ref: 'explicit-user' }], origin: 'user', verification_status: 'USER_STATED' }] };
    if (url === '/memories/mem1/correct') { corrected = true; result = { memory_id: 'mem2', statement: body.statement }; }
    if (url === '/briefing') result = { projects, open_items: [], decisions: [], routines: [], deliveries, reports: [], review_note: '未经人工抽验' };
    if (url === '/messages') {
      messages.push({ message_id: 'm1', role: 'user', content: body.content });
      if (provider === 'UNCONFIGURED') { status = 503; result = { detail: { status: 'UNCONFIGURED', message_id: 'm1', thread_id: 't1' } }; }
      else { messages.push({ message_id: 'a1', role: 'assistant', content: '真实 API 回复', proposal: { route: 'project' }, response: { effect: { project_id: 'p1', status: 'DRAFT' } } }); result = { message_id: 'm1', route: 'project' }; }
    }
    return new Response(JSON.stringify(result), { status, headers: { 'Content-Type': 'application/json' } });
  }));
});
afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

describe('Personal Agent live API interface', () => {
  it('describes files by project, retaining machine names and exact IDs only inside details', async () => {
    projects = [{ project_id: 'project-only', title: '字形核验' }];
    deliveries = [
      { project_id: 'project-only', artifact_id: 'artifact-only', name: 'g1.json' },
      { project_id: 'project-only', artifact_id: 'artifact-other', name: '手稿目录.pdf' },
      { project_id: 'unknown-project', name: 'g2.json' },
    ];
    render(<PersonalAgentPage />);
    const caption = await screen.findByText('字形核验 · 交付文件 1');
    const row = caption.closest('li')!;
    expect(row.querySelector('details')?.open).toBe(false);
    expect(row.querySelector('details')?.textContent).toContain('g1.json');
    expect(row.querySelector('details')?.textContent).toContain('artifact-only');
    expect(screen.getByText('字形核验 · 手稿目录.pdf')).toBeTruthy();
    expect(screen.getByText('交付文件 3')).toBeTruthy();
  });
  it('shows persistent identity, thread, empty conversation and explicit provider state', async () => {
    render(<PersonalAgentPage />);
    expect(screen.getByRole('status').textContent).toContain('正在连接');
    expect(await screen.findByText('项目助理')).toBeTruthy();
    expect(await screen.findByText('网页尚未接入回复模型')).toBeTruthy();
    expect(screen.getByLabelText('当前对话')).toBeTruthy();
    expect(screen.getByText('说说你想完成什么。比如，帮我整理本周还在等我决定的事项。')).toBeTruthy();
  });
  it('saves user input with Enter and shows no fabricated assistant when unconfigured', async () => {
    render(<PersonalAgentPage />);
    const input = await screen.findByLabelText('发送消息');
    await waitFor(() => expect((screen.getByRole('button', { name: '发送' }) as HTMLButtonElement).disabled).toBe(false));
    fireEvent.change(input, { target: { value: '记住我的明确偏好' } });
    fireEvent.keyDown(input, { key: 'Enter', shiftKey: false });
    expect(await screen.findByText('记住我的明确偏好')).toBeTruthy();
    expect(screen.getByText('消息已保存。网页还不能回复，请在 Codex 或 DeepSeek Harness 里继续。')).toBeTruthy();
    expect(screen.queryByText('真实 API 回复')).toBeNull();
    expect(requests.filter(r => r.url === '/messages')).toHaveLength(1);
  });
  it('renders real project route separately from the answer', async () => {
    provider = 'CONFIGURED'; render(<PersonalAgentPage />);
    const input = await screen.findByLabelText('发送消息');
    await waitFor(() => expect(screen.getByText('已连接')).toBeTruthy());
    fireEvent.change(input, { target: { value: '创建研究项目' } });
    fireEvent.click(screen.getByRole('button', { name: '发送' }));
    expect(await screen.findByText('真实 API 回复')).toBeTruthy();
    expect(screen.getByRole('link', { name: /查看项目.*草稿/ }).getAttribute('href')).toContain('p1');
    expect(screen.getByText('项目规划')).toBeTruthy();
  });
  it('corrects versioned memory through the actual endpoint', async () => {
    render(<PersonalAgentPage />);
    fireEvent.click(await screen.findByRole('button', { name: '记忆与偏好' }));
    expect(await screen.findByText('使用中文')).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: '修改 语言偏好' }));
    fireEvent.change(screen.getByLabelText('纠正内容'), { target: { value: '使用简体中文' } });
    fireEvent.click(screen.getByRole('button', { name: '保存纠正' }));
    expect(await screen.findByText('使用简体中文')).toBeTruthy();
    expect(requests.find(r => r.url === '/memories/mem1/correct')?.body.expected_version).toBe(1);
  });
  it('shows briefing empty states for projects, routines, decisions and delivery', async () => {
    render(<PersonalAgentPage />);
    fireEvent.click(await screen.findByRole('button', { name: '跨项目简报' }));
    expect(await screen.findByText('还没有项目')).toBeTruthy();
    expect(screen.getByText('目前没有需要你决定或跟进的事。')).toBeTruthy();
    expect(screen.queryByText('定时跟进')).toBeNull();
    expect(screen.queryByText('交付记录')).toBeNull();
    expect(screen.getByText('未经人工抽验')).toBeTruthy();
  });
  it('recovers from a connection error using retry', async () => {
    failed = true; render(<PersonalAgentPage />);
    expect(await screen.findByRole('alert')).toBeTruthy();
    failed = false; fireEvent.click(screen.getByRole('button', { name: '重新连接' }));
    expect(await screen.findByText('项目助理')).toBeTruthy();
  });
  it('keeps a multiline message on Shift+Enter and offers new threads', async () => {
    render(<PersonalAgentPage />); const input = await screen.findByLabelText('发送消息');
    fireEvent.change(input, { target: { value: '第一行' } });
    fireEvent.keyDown(input, { key: 'Enter', shiftKey: true });
    expect(requests.filter(r => r.url === '/messages')).toHaveLength(0);
    fireEvent.click(screen.getByRole('button', { name: '新对话' }));
    await waitFor(() => expect(requests.some(r => r.url === '/threads' && r.body.title)).toBe(true));
  });
  it('provides a 375px single-column layout and visible keyboard focus without fixed message widths', () => {
    Object.defineProperty(window, 'innerWidth', { configurable: true, value: 375 });
    expect(css).toContain('@media (max-width: 640px)');
    expect(css).toContain('minmax(0, 1fr)');
    expect(css).toContain(':focus-visible');
    expect(css).toContain('overflow-wrap: anywhere');
  });
});
