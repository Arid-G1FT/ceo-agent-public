// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import TrackBoard from './TrackBoard';
import { circuitPoints } from './track-geometry';
import type { PitProgress, PitTask } from './pit-types';

afterEach(cleanup);

function task(task_id: string, title: string, status: string): PitTask {
  return { task_id, title, status, owner: null, dependencies: [], attempts: [], wait_reason: null };
}

const tasks = [
  {
    ...task('delivery-1', '交付校验', 'DONE'),
    owner: 'Reviewer',
    accepted: true,
    attempts: [{ attempt_id: 'attempt-1', status: 'COMPLETED', review_status: 'APPROVED', evidence_ids: [], artifact_ids: [] }],
  },
  task('in-flight', '实施检查', 'IN_PROGRESS'),
  { ...task('dependency-gate', '运行验证', 'BLOCKED'), wait_reason: '等待批准数据范围' },
];

function showTrack(rows: PitTask[] = tasks, progress: PitProgress = { accepted: 1, total: 3, percent: 33 }, lastEventAt?: string | null) {
  const onInspect = vi.fn();
  const onSelect = vi.fn();
  render(<TrackBoard tasks={rows} progress={progress} lastEventAt={lastEventAt} selectedId={rows[0]?.task_id ?? null} onSelect={onSelect} onInspect={onInspect} />);
  return { onInspect, onSelect, list: screen.getByRole('region', { name: '赛道任务' }) };
}

describe('项目赛道', () => {
  it('显示服务端进度分母和如实记录的任务状态', () => {
    const { list } = showTrack([...tasks, task('unchecked', '缺少验收', 'UNVERIFIED'), task('skipped', '撤销交付', 'CANCELLED')], {
      accepted: 1, total: 5, percent: 20,
    });
    const progress = screen.getByRole('progressbar', { name: '整体验收进度' });
    expect(progress.getAttribute('value')).toBe('1');
    expect(progress.getAttribute('max')).toBe('5');
    expect(screen.getByText(/含已取消任务/)).toBeTruthy();
    expect(within(list).getByRole('button', { name: /缺少验收/ }).textContent).toContain('尚未验证');
    expect(within(list).getByRole('button', { name: /运行验证/ }).textContent).toContain('等待批准数据范围');
  });

  it('标识 Kernel 数据来源并显示真实的最近项目事件时间', () => {
    const lastEventAt = '2026-12-10T04:57:46Z';
    showTrack(tasks, { accepted: 1, total: 3, percent: 33 }, lastEventAt);
    const progress = within(screen.getByRole('region', { name: '整体进度' }));
    expect(progress.getByText('数据来自 Kernel')).toBeTruthy();
    const time = progress.getByText('最近项目事件时间').querySelector('time');
    expect(time?.dateTime).toBe(lastEventAt);
    expect(time?.textContent).toMatch(/2026.*\d{2}:\d{2}:46/);
    expect(progress.queryByText('尚无项目事件')).toBeNull();
  });

  it('执行中的待评审轮次没有评审结论', () => {
    showTrack([{
      ...tasks[1],
      attempts: [{ attempt_id: 'current-attempt', status: 'RUNNING', review_status: 'PENDING', evidence_ids: [], artifact_ids: [] }],
    }]);
    expect(screen.getByText('尚无评审结论')).toBeTruthy();
  });


  it('赛段过滤与键盘移动保留真实任务 ID，并从列表和图上打开同一个检查器', () => {
    const { list, onSelect, onInspect } = showTrack();
    const first = within(list).getByRole('button', { name: /交付校验/ });
    const second = within(list).getByRole('button', { name: /实施检查/ });
    fireEvent.keyDown(first, { key: 'ArrowDown' });
    expect(document.activeElement).toBe(second);
    expect(onSelect).toHaveBeenLastCalledWith('in-flight');
    fireEvent.click(first);
    expect(onInspect).toHaveBeenLastCalledWith('delivery-1');
    fireEvent.click(screen.getByRole('button', { name: '赛道节点 交付校验' }));
    expect(onInspect).toHaveBeenLastCalledWith('delivery-1');
    fireEvent.click(within(list).getByRole('button', { name: 'S2 第二赛段' }));
    expect(within(list).queryByRole('button', { name: /交付校验/ })).toBeNull();
    expect(within(list).getByRole('button', { name: /实施检查/ })).toBeTruthy();
    expect(screen.queryByRole('button', { name: '赛道节点 交付校验' })).toBeNull();
  });

  it('项目没有任务时保留真实赛道和待计算进度', () => {
    showTrack([], { accepted: 0, total: 0, percent: null });
    expect(screen.getByText('暂无项目任务')).toBeTruthy();
    expect(screen.getByText('尚无项目事件')).toBeTruthy();
    expect(screen.getByText('进度待计算')).toBeTruthy();
    expect(screen.queryByRole('progressbar')).toBeNull();
    expect(screen.getByText('广佛国际赛车场')).toBeTruthy();
    expect(screen.queryByRole('button', { name: /^赛道节点/ })).toBeNull();
  });

  it('赛道节点过多时以等效列表保留全部任务', () => {
    const dense = Array.from({ length: 24 }, (_, index) => task(`real-${index}`, `实际任务-${index}`, 'PENDING'));
    const { list } = showTrack(dense, { accepted: 0, total: dense.length, percent: 0 });
    expect(within(list).getAllByRole('button', { name: /实际任务/ })).toHaveLength(dense.length);
    expect(screen.queryByRole('button', { name: /^赛道节点/ })).toBeNull();
  });

  it('广佛赛道是一条连续且不自交的闭合赛线', () => {
    expect(circuitPoints[0]).toEqual(circuitPoints.at(-1));
    const cross = ([ax, ay]: number[], [bx, by]: number[], [cx, cy]: number[]) =>
      (bx - ax) * (cy - ay) - (by - ay) * (cx - ax);
    const segments = circuitPoints.slice(1).map((point, index) => [circuitPoints[index], point]);
    const intersections = segments.flatMap(([a, b], i) => {
      return segments.slice(i + 2, i === 0 ? -1 : undefined).filter(([c, d]) =>
        cross(a, b, c) * cross(a, b, d) < 0 && cross(c, d, a) * cross(c, d, b) < 0,
      );
    });
    expect(intersections).toHaveLength(0);
  });
});
