// @vitest-environment jsdom
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, expect, it, vi } from 'vitest';
import type { Project } from '../api';
import { DirectoryPage } from './DirectoryPage';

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
  openDirectory('projects', [project, { ...project, project_id: 'project-other', status: 'NEW_INTERNAL_STATE' }]);
  const first = within(await screen.findByRole('article', { name: /排版计划.*1/ }));
  const second = within(screen.getByRole('article', { name: /排版计划.*2/ }));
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
