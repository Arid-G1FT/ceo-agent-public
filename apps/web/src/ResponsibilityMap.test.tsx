// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, within } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { afterEach, describe, expect, it, vi } from 'vitest';
import ResponsibilityMap from './ResponsibilityMap';
import type { NodeRecord, TaskRecord } from './ResponsibilityMap';
import WorkspacePage from './WorkspacePage';

function role(id: string, title: string, parent_node_id?: string): NodeRecord {
  return { node_id: id, title, parent_node_id, version: 1, status: 'ACTIVE' };
}

function order(id: string, title: string, node_id?: string, dependencies?: string[]): TaskRecord {
  return { task_id: id, title, node_id, dependencies, status: 'READY' };
}

function links(container: HTMLElement) {
  return Array.from(container.querySelectorAll('path[data-from]'), edge => [
    edge.getAttribute('data-from'), edge.getAttribute('data-to'),
  ]);
}

function expectCollapsedId(scope: HTMLElement, id: string) {
  const details = within(scope).getByText(id).closest('details');
  expect(details?.open).toBe(false);
  return details!;
}

function renderOrganization(responses: { responsibilities: NodeRecord[] | string; tasks: TaskRecord[] | string }) {
  vi.stubGlobal('fetch', vi.fn(async (url: string) => {
    const payload = url === '/api/v1/projects/test-project/responsibilities' ? responses.responsibilities : responses.tasks;
    const error = typeof payload === 'string';
    return new Response(JSON.stringify(error ? { detail: payload } : payload), {
      status: error ? 503 : 200,
      headers: { 'Content-Type': 'application/json' },
    });
  }));
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(<QueryClientProvider client={client}>
    <MemoryRouter initialEntries={['/workspace/organization?project=test-project']}>
      <Routes><Route path="/workspace/:section" element={<WorkspacePage />} /></Routes>
    </MemoryRouter>
  </QueryClientProvider>);
}

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe('organization workspace partial results', () => {
  it('shows successful hierarchy data when the orders request fails', async () => {
    const { container } = renderOrganization({
      responsibilities: [role('chief', '协调者'), role('worker', '执行者', 'chief')],
      tasks: '工单服务返回 503',
    });
    const alert = await screen.findByRole('alert');
    expect(alert.textContent).toContain('工单服务返回 503');
    expect(within(alert).getByText('读取工单失败。').closest('details')).toBeNull();
    expect(within(alert).getByText('工单服务返回 503').closest('details')?.open).toBe(false);
    expect(await screen.findByRole('button', { name: '执行者' })).toBeTruthy();
    expect(links(container)).toEqual([['chief', 'worker']]);
    expect(screen.queryByText('0 张工单')).toBeNull();
    expect(screen.queryByText('暂无负责工单')).toBeNull();

    fireEvent.click(screen.getByRole('tab', { name: '工单顺序' }));
    expect(screen.queryByText('尚未生成工单。')).toBeNull();
    expect(screen.getByRole('alert').textContent).toContain('工单服务返回 503');
  });

  it('shows successful dependency data when the responsibility request fails', async () => {
    const { container } = renderOrganization({
      responsibilities: '职责服务返回 503',
      tasks: [order('prepare', '准备', 'chief'), order('deliver', '交付', 'worker', ['prepare'])],
    });
    expect((await screen.findByRole('alert')).textContent).toContain('职责服务返回 503');
    expect(await screen.findByRole('button', { name: '交付' })).toBeTruthy();
    expect(links(container)).toEqual([['prepare', 'deliver']]);
    expect(screen.queryByText(/负责角色记录缺失/)).toBeNull();

    fireEvent.click(screen.getByRole('tab', { name: '分工图' }));
    expect(screen.queryByText('尚未生成团队角色。')).toBeNull();
    expect(screen.getByRole('alert').textContent).toContain('职责服务返回 503');
  });
});

describe('responsibility map', () => {
  it.each(['分工图', '工单顺序'])('fits one lead and fourteen parallel checks in %s without losing links or focus', view => {
    const width = vi.spyOn(Element.prototype, 'clientWidth', 'get').mockReturnValue(1419);
    try {
      const workers = Array.from({ length: 14 }, (_, i) => role('role-' + i, '检查 ' + i, 'lead'));
      const checks = workers.map((worker, i) => order('work-' + i, '核对 ' + i, worker.node_id));
      const { container } = render(<ResponsibilityMap nodes={[role('lead', '负责人'), ...workers]}
        tasks={[...checks, order('report', '汇总', 'lead', checks.map(check => check.task_id))]} />);
      fireEvent.click(screen.getByRole('tab', { name: view }));
      const team = view === '分工图';
      const list = screen.getByRole('list', { name: team ? '团队角色列表' : '工单列表' });
      const items = within(list).getAllByRole('listitem');
      expect(items).toHaveLength(15);
      expect(screen.getByText(team ? '14 位成员向同一位负责人汇报' : '先完成 14 张工单，再开始最后一张')).toBeTruthy();
      expect(links(container)).toHaveLength(14);
      for (let i = 0; i < 14; i++) {
        expect(links(container)).toContainEqual(team ? ['lead', 'role-' + i] : ['work-' + i, 'report']);
      }
      const boxes = items.map(({ style }) => ({
        left: parseInt(style.left), top: parseInt(style.top),
        width: parseInt(style.width), height: parseInt(style.height),
      }));
      expect(Math.max(...boxes.map(box => box.top + box.height))).toBeLessThanOrEqual(544);
      expect(Math.max(...boxes.map(box => box.left + box.width))).toBeLessThanOrEqual(1419);
      for (const [i, box] of boxes.entries()) {
        expect(box.width).toBeGreaterThanOrEqual(160);
        expect(box.left).toBeGreaterThanOrEqual(0);
        for (const other of boxes.slice(i + 1)) {
          expect(box.left + box.width <= other.left || other.left + other.width <= box.left ||
            box.top + box.height <= other.top || other.top + other.height <= box.top).toBe(true);
        }
      }
      const last = within(list).getByRole('button', { name: team ? '检查 13' : '核对 13' });
      fireEvent.click(last);
      expect(last.getAttribute('aria-pressed')).toBe('true');
      const detail = screen.getByRole('region', { name: team ? '角色详情 · 检查 13' : '工单详情 · 核对 13' });
      fireEvent.click(within(detail).getByRole('button', { name: team ? /负责人/ : /汇总/ }));
      expect(within(list).getByRole('button', { name: team ? '负责人' : '汇总' })).toBe(document.activeElement);
    } finally {
      width.mockRestore();
    }
  });

  it('reflows after resizing without ResizeObserver and keeps the selected card', () => {
    const width = vi.spyOn(Element.prototype, 'clientWidth', 'get').mockReturnValue(1419);
    vi.stubGlobal('ResizeObserver', undefined);
    try {
      const workers = Array.from({ length: 9 }, (_, i) => role('role-' + i, '检查 ' + i, 'lead'));
      const { container } = render(<ResponsibilityMap nodes={[role('lead', '负责人'), ...workers]} tasks={[]} />);
      const list = screen.getByRole('list', { name: '团队角色列表' });
      const selected = within(list).getByRole('button', { name: '检查 8' });
      fireEvent.click(selected);
      width.mockReturnValue(246);
      fireEvent(window, new Event('resize'));
      const items = within(list).getAllByRole('listitem');
      expect(items.every(({ style }) => parseFloat(style.left) + parseFloat(style.width) <= 246)).toBe(true);
      expect(links(container)).toHaveLength(9);
      expect(selected.getAttribute('aria-pressed')).toBe('true');
    } finally {
      vi.unstubAllGlobals();
      width.mockRestore();
    }
  });

  it('keeps seven peer roles independent and opens the actual assigned order', () => {
    const nodes = Array.from({ length: 7 }, (_, i) => role(`role-${i}`, `职责 ${i + 1}`));
    const tasks = nodes.map((node, i) => order(`order-${i}`, `工单 ${i + 1}`, node.node_id));
    const { container } = render(<ResponsibilityMap nodes={nodes} tasks={tasks} />);

    const roster = screen.getByRole('list', { name: '团队角色列表' });
    expect(within(roster).getAllByRole('button')).toHaveLength(7);
    expect(within(roster).getAllByText('1 张工单')).toHaveLength(7);
    expect(links(container)).toEqual([]);

    fireEvent.click(within(roster).getByRole('button', { name: '职责 7' }));
    const details = screen.getByRole('region', { name: '角色详情 · 职责 7' });
    expect(within(details).getByText('未登记上级')).toBeTruthy();
    const technical = expectCollapsedId(details, 'role-6');
    fireEvent.click(within(technical).getByText('技术详情'));
    expect(technical.open).toBe(true);
    fireEvent.click(within(details).getByRole('button', { name: /工单 7/ }));
    expect(screen.getByRole('tab', { name: '工单顺序', selected: true })).toBeTruthy();
    expect(screen.getByRole('button', { name: '工单 7' })).toBe(document.activeElement);
    expect(within(screen.getByRole('region', { name: '工单详情 · 工单 7' })).getByText('已启用')).toBeTruthy();
    expect(within(screen.getByRole('region', { name: '工单详情 · 工单 7' })).getByRole('button', { name: /职责 7/ })).toBeTruthy();
  });

  it('distinguishes missing prerequisite records from orders with no prerequisites in the overview', () => {
    const { container } = render(<ResponsibilityMap nodes={[]} tasks={[
      order('first', '独立工单'), order('second', '待核对工单', undefined, ['absent-order']),
    ]} />);

    expect(screen.queryByText('没有工单需要等其他工单完成')).toBeNull();
    expect(screen.getByText('有前置工单记录缺失')).toBeTruthy();
    expect(links(container)).toEqual([]);
    fireEvent.click(screen.getByRole('button', { name: '待核对工单' }));
    const details = screen.getByRole('region', { name: '工单详情 · 待核对工单' });
    expect(within(details).getByText('前置工单记录缺失').closest('details')).toBeNull();
    expectCollapsedId(details, 'absent-order');
  });

  it('distinguishes missing supervisors from roles with no supervisor in the overview', () => {
    const { container } = render(<ResponsibilityMap nodes={[role('worker', '执行者', 'absent-supervisor')]} tasks={[]} />);

    expect(screen.queryByText(/未记录上下级/)).toBeNull();
    expect(screen.getByText('有上级记录缺失')).toBeTruthy();
    const details = screen.getByRole('region', { name: '角色详情 · 执行者' });
    expect(within(details).getByText('上级记录缺失').closest('details')).toBeNull();
    expectCollapsedId(details, 'absent-supervisor');
    expect(links(container)).toEqual([]);
  });

  it('draws only recorded hierarchy and prerequisite edges, including links that skip a column', () => {
    const nodes = [role('chief', '协调者'), role('worker', '执行者', 'chief'), role('reviewer', '复核者', 'unloaded')];
    nodes[1].description = '汇总各角色提交的结果。';
    const tasks = [order('one', '准备', 'chief'), order('two', '执行', 'worker', ['one']),
      order('three', '复核', 'reviewer', ['one', 'two', 'absent'])];
    const { container } = render(<ResponsibilityMap nodes={nodes} tasks={tasks} />);

    expect(links(container)).toEqual([['chief', 'worker']]);
    fireEvent.click(screen.getByRole('button', { name: '执行者' }));
    expect(screen.getByText('汇总各角色提交的结果。')).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: '复核者' }));
    const reviewer = screen.getByRole('region', { name: '角色详情 · 复核者' });
    expect(within(reviewer).getByText('上级记录缺失').closest('details')).toBeNull();
    expectCollapsedId(reviewer, 'unloaded');

    const organizationTab = screen.getByRole('tab', { name: '分工图' });
    organizationTab.focus();
    fireEvent.keyDown(organizationTab, { key: 'ArrowRight' });
    const taskTab = screen.getByRole('tab', { name: '工单顺序', selected: true });
    expect(taskTab).toBe(document.activeElement);
    expect(links(container)).toEqual(expect.arrayContaining([['one', 'two'], ['two', 'three'], ['one', 'three']]));
    expect(links(container)).toHaveLength(3);

    fireEvent.click(screen.getByRole('button', { name: '复核' }));
    const details = screen.getByRole('region', { name: '工单详情 · 复核' });
    expect(within(details).getByText('前置工单记录缺失').closest('details')).toBeNull();
    expectCollapsedId(details, 'absent');
    expect(within(details).getByRole('button', { name: /准备/ })).toBeTruthy();
    expect(within(details).getByRole('button', { name: /执行/ })).toBeTruthy();

    fireEvent.keyDown(taskTab, { key: 'Home' });
    expect(screen.getByRole('tab', { name: '分工图', selected: true })).toBe(document.activeElement);
    expect(screen.getByRole('button', { name: '复核者' }).getAttribute('aria-pressed')).toBe('true');
  });

  it('keeps self-links, cycles, and their downstream records accessible', () => {
    const nodes = [role('a', '甲方职责', 'b'), role('b', '乙方职责', 'a'), role('self', '自关联', 'self')];
    const tasks = [order('a', '甲方工单', 'a', ['b']), order('b', '乙方工单', 'b', ['a', 'a']),
      order('next', '后续工单', 'absent-role', ['a'])];
    const { container } = render(<ResponsibilityMap nodes={nodes} tasks={tasks} />);

    expect(screen.getByText('检测到循环关系')).toBeTruthy();
    expect(links(container)).toEqual(expect.arrayContaining([['a', 'b'], ['b', 'a'], ['self', 'self']]));
    expect(links(container)).toHaveLength(3);

    fireEvent.click(screen.getByRole('tab', { name: '工单顺序' }));
    expect(screen.getByText('检测到循环关系')).toBeTruthy();
    expect(links(container)).toEqual(expect.arrayContaining([['a', 'b'], ['b', 'a'], ['a', 'next']]));
    expect(links(container)).toHaveLength(3);
    fireEvent.click(screen.getByRole('button', { name: '后续工单' }));
    const details = screen.getByRole('region', { name: '工单详情 · 后续工单' });
    expect(within(details).getByText('负责角色记录缺失').closest('details')).toBeNull();
    expectCollapsedId(details, 'absent-role');
    expect(within(details).getByRole('button', { name: /甲方工单/ })).toBeTruthy();
  });

  it('clears task selection on project change and preserves full names in details', () => {
    const longTitle = '发布协调与多团队交付的项目评估负责人'.repeat(8);
    const nodes = [role('shared', '旧项目')];
    const tasks = [order('shared', '旧工单', 'shared')];
    const { rerender } = render(<ResponsibilityMap key="old" nodes={nodes} tasks={tasks} />);
    fireEvent.click(screen.getByRole('tab', { name: '工单顺序' }));

    rerender(<ResponsibilityMap key="new" nodes={[role('shared', longTitle)]} tasks={[]} />);
    expect(screen.getByRole('tab', { name: '分工图', selected: true })).toBeTruthy();
    expect(screen.getByRole('heading', { name: `角色详情 · ${longTitle}` })).toBeTruthy();
    expect(screen.queryByText('旧工单')).toBeNull();
    fireEvent.click(screen.getByRole('tab', { name: '工单顺序' }));
    expect(screen.getByText('尚未生成工单。')).toBeTruthy();
  });
});
