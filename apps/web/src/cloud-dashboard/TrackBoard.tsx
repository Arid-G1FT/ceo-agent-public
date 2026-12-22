import { useId, useState } from 'react';
import type { CSSProperties, KeyboardEvent } from 'react';
import type { PitProgress, PitTask } from './pit-types';
import { circuitPath, mapBounds, pointOnCircuit, sectorPath } from './track-geometry';
import './track-board.css';

const sectors = [
  { id: 'S1', title: '第一赛段', start: 0, end: 0.31, label: [166, 337], color: '#20D889' },
  { id: 'S2', title: '第二赛段', start: 0.31, end: 0.52, label: [385, 316], color: '#B568FF' },
  { id: 'S3', title: '第三赛段', start: 0.52, end: 1, label: [618, 142], color: '#F0C94C' },
].map((sector) => ({ ...sector, path: sectorPath(sector.start, sector.end) }));

const statusLabels: Record<string, string> = {
  PENDING: '等待中', READY: '待调度', IN_PROGRESS: '进行中', BLOCKED: '已阻塞',
  DONE: '已完成 · 待验收', UNVERIFIED: '尚未验证', CANCELLED: '已取消',
};

const waitLabels: Record<string, string> = {
  PROJECT_PAUSED: '项目已暂停',
  DEPENDENCY_PENDING: '等待上游任务',
  REVIEW_PENDING: '等待验收',
  PROVIDER_QUESTION: '等待服务提供方答复',
  PERMISSION_REQUIRED: '等待授权',
  BUDGET_EXCEEDED: '预算已达上限',
  CONTEXT_STALE: '等待更新上下文',
  MANUAL_PAUSE: '已手动暂停',
};

const reviewLabels: Record<string, string> = {
  PENDING: '尚无评审结论', IN_PROGRESS: '验收中', APPROVED: '已通过',
  REJECTED: '要求返修', AI_REVIEWED: 'AI 已评审，未经人工抽验',
};

const eventClock = new Intl.DateTimeFormat('zh-CN', {
  year: 'numeric', month: '2-digit', day: '2-digit',
  hour: '2-digit', minute: '2-digit', second: '2-digit', hourCycle: 'h23',
});

const v04Positions = [0.015, 0.17, 0.37, 0.535, 0.655, 0.775, 0.9];

function labelFor(labels: Record<string, string>, value: string) {
  return Object.hasOwn(labels, value) ? labels[value] : value;
}

function trackStatus(task: PitTask) {
  if (task.status === 'DONE' && task.accepted === true) return { tone: 'done', label: '已完成' };
  const tone = task.status === 'IN_PROGRESS' ? 'active'
    : Object.hasOwn(statusLabels, task.status) && task.status !== 'CANCELLED' ? 'waiting' : 'neutral';
  return { tone, label: labelFor(statusLabels, task.status) };
}

function mapPosition(x: number, y: number): CSSProperties {
  return {
    left: `${(x - mapBounds.x) / mapBounds.width * 100}%`,
    top: `${(y - mapBounds.y) / mapBounds.height * 100}%`,
  };
}

function focusTask(event: KeyboardEvent<HTMLButtonElement>) {
  if (!['ArrowDown', 'ArrowUp', 'Home', 'End'].includes(event.key)) return;
  const buttons = [...(event.currentTarget.closest('ol')?.querySelectorAll('button') ?? [])];
  const index = buttons.indexOf(event.currentTarget);
  const nextIndex = event.key === 'Home' ? 0 : event.key === 'End' ? buttons.length - 1
    : index + (event.key === 'ArrowDown' ? 1 : -1);
  event.preventDefault();
  buttons[nextIndex]?.focus();
}

type TrackBoardProps = {
  tasks: PitTask[];
  progress: PitProgress;
  lastEventAt?: string | null;
  selectedId: string | null;
  onSelect: (id: string) => void;
  onInspect: (id: string) => void;
};

export default function TrackBoard({ tasks, progress, lastEventAt, selectedId, onSelect, onInspect }: TrackBoardProps) {
  const [filter, setFilter] = useState<string | null>(null);
  const listHeading = useId();
  const boardHeading = useId();
  const rows = tasks.map((task, index) => {
    // The Kernel supplies tasks in plan insertion order. Filtering keeps each lap position and its sequence number.
    const fraction = tasks.length === v04Positions.length ? v04Positions[index]
      : v04Positions[0] + (v04Positions.at(-1)! - v04Positions[0]) * index / Math.max(1, tasks.length - 1);
    const sector = sectors.find(({ end }) => fraction < end)!;
    return { task, fraction, sector, number: String(index + 1).padStart(2, '0'), ...trackStatus(task) };
  });
  const visible = filter ? rows.filter(({ sector }) => sector.id === filter) : rows;
  const selected = visible.find(({ task }) => task.task_id === selectedId);
  const attempt = selected?.task.attempts.at(-1);
  const eventDate = lastEventAt ? new Date(lastEventAt) : null;
  const eventTime = eventDate && Number.isFinite(eventDate.getTime()) ? eventClock.format(eventDate) : null;
  const dense = tasks.length > 10;
  const inspect = (id: string) => {
    onSelect(id);
    onInspect(id);
  };
  const [startX, startY] = pointOnCircuit(0);

  return (
    <section className="track-board" aria-labelledby={boardHeading}>
      <div className="track-board__top">
        <div className="track-board__headline">
          <h2 id={boardHeading}>项目赛道</h2>
          <p>任务状态与验收</p>
        </div>
        <section className="track-board__progress" aria-label="整体进度">
          <div className="track-board__progress-value">
            <span>整体验收进度</span>
            <strong>{progress.percent === null ? '进度待计算' : `${progress.percent}%`}</strong>
          </div>
          <div className="track-board__progress-meter">
            {progress.percent === null ? <div className="track-board__meter-empty" /> : (
              <progress
                aria-label="整体验收进度"
                aria-valuetext={`${progress.accepted} 项已验收，共 ${progress.total} 项`}
                value={progress.accepted}
                max={progress.total}
              />
            )}
            <div className="track-board__progress-details">
              <span>{progress.total === 0 ? '等待项目任务' : `${progress.accepted} / ${progress.total} 项已验收 · 含已取消任务`}</span>
              <span>数据来自 Kernel</span>
              {eventTime ? (
                <span>最近项目事件时间 <time dateTime={lastEventAt ?? undefined} title={lastEventAt ?? undefined}>{eventTime}</time></span>
              ) : <span>{lastEventAt ? '最近项目事件时间未上报' : '尚无项目事件'}</span>}
            </div>
          </div>
          <span className="track-board__checker" aria-hidden="true" />
        </section>
      </div>

      <div className="track-board__body">
        <section className="track-board__tower" aria-labelledby={listHeading}>
          <div className="track-board__tower-heading">
            <h3 id={listHeading}>赛道任务</h3>
            <span>{filter ? `${visible.length} / ${tasks.length} 项` : `${tasks.length} 项`}</span>
          </div>
          <div className="track-board__filters" role="group" aria-label="赛段筛选">
            <button type="button" aria-pressed={filter === null} onClick={() => setFilter(null)}>全部</button>
            {sectors.map((sector) => (
              <button
                key={sector.id}
                type="button"
                aria-label={`${sector.id} ${sector.title}`}
                aria-pressed={filter === sector.id}
                onClick={() => setFilter(sector.id)}
              >{sector.id}</button>
            ))}
          </div>
          {visible.length ? (
            <ol className="track-board__task-list" aria-label="任务列表">
              {visible.map(({ task, sector, number, label, tone }) => (
                <li key={task.task_id}>
                  <button
                    type="button"
                    className={`track-board__task track-board--${tone}`}
                    aria-current={task.task_id === selectedId ? 'true' : undefined}
                    onFocus={() => onSelect(task.task_id)}
                    onKeyDown={focusTask}
                    onClick={() => inspect(task.task_id)}
                  >
                    <span className="track-board__number">{number}</span>
                    <span className="track-board__task-copy">
                      <strong>{task.title}</strong>
                      <span className="track-board__task-facts">{task.owner ? `负责人 ${task.owner}` : '未分配负责人'} <span>{sector.id}</span></span>
                      {task.wait_reason && <span className="track-board__wait">{labelFor(waitLabels, task.wait_reason)}</span>}
                    </span>
                    <span className="track-board__task-status">{label}</span>
                  </button>
                </li>
              ))}
            </ol>
          ) : <p className="track-board__empty" role="status">{tasks.length ? '本赛段暂无任务' : '暂无项目任务'}</p>}
          <ul className="track-board__legend" aria-label="赛道任务状态图例">
            <li className="track-board--done">已完成</li>
            <li className="track-board--active">进行中</li>
            <li className="track-board--waiting">等待中</li>
          </ul>
        </section>

        <figure className="track-board__figure">
          <figcaption className="track-board__map-heading">
            <div>
              <h3>广佛国际赛车场</h3>
              <p lang="en">Guangfo International Circuit</p>
            </div>
            <span>赛段按赛线位置划分</span>
          </figcaption>
          <div className="track-board__stage">
            <div className="track-board__map">
              <svg
                viewBox={`${mapBounds.x} ${mapBounds.y} ${mapBounds.width} ${mapBounds.height}`}
                className="track-board__drawing"
                aria-hidden="true"
              >
                <path className="track-board__track-shadow" d={circuitPath} />
                <path className="track-board__track-edge" d={circuitPath} />
                <path className="track-board__track-asphalt" d={circuitPath} />
                {sectors.map((sector) => (
                  <path
                    key={sector.id}
                    className="track-board__racing-line"
                    stroke={sector.color}
                    opacity={filter && sector.id !== filter ? 0.25 : 1}
                    d={sector.path}
                  />
                ))}
                {!dense && visible.map(({ task, tone, fraction }) => {
                  const [x, y] = pointOnCircuit(fraction);
                  return (
                    <g key={task.task_id} className={`track-board--${tone}`}>
                      {task.task_id === selectedId && <circle className="track-board__point-ring" cx={x} cy={y} r="8.5" />}
                      <circle className="track-board__point" cx={x} cy={y} r={task.task_id === selectedId ? 4.9 : 3.4} />
                    </g>
                  );
                })}
              </svg>
              {sectors.map((sector) => (
                <button
                  type="button"
                  key={sector.id}
                  className="track-board__map-sector"
                  tabIndex={-1}
                  aria-label={`筛选 ${sector.id} ${sector.title}`}
                  aria-pressed={filter === sector.id}
                  style={{ ...mapPosition(sector.label[0], sector.label[1]), color: sector.color }}
                  onClick={() => setFilter(filter === sector.id ? null : sector.id)}
                >
                  <strong>{sector.id}</strong><span>{sector.title}</span>
                </button>
              ))}
              <span className="track-board__start" style={mapPosition(startX - 4, startY + 10)}>
                <span className="track-board__checker" aria-hidden="true" />
                <span>起点 / 终点</span>
              </span>
              {!dense && visible.map(({ task, number, tone, fraction }) => {
                const [x, y] = pointOnCircuit(fraction);
                const below = fraction > 0.49 && fraction < 0.69;
                return (
                  <button
                    type="button"
                    key={task.task_id}
                    className={`track-board__marker track-board--${tone}`}
                    aria-label={`赛道节点 ${task.title}`}
                    aria-current={task.task_id === selectedId ? 'true' : undefined}
                    tabIndex={-1}
                    data-position={below ? 'below' : 'above'}
                    style={mapPosition(x, y)}
                    onClick={() => inspect(task.task_id)}
                  >
                    <span aria-hidden="true">{number}</span>
                  </button>
                );
              })}
            </div>
          </div>
          <div className="track-board__map-footer">
            {dense ? <p>任务较多，使用任务列表查看各赛段节点。</p> : (
              <>
                {selected ? (
                  <div className="track-board__selection">
                    <strong>{selected.number} <span>{selected.task.title}</span></strong>
                    <code title={`任务 ID ${selected.task.task_id}`}>{selected.task.task_id}</code>
                    <span>{attempt ? <>本次执行 <code>{attempt.attempt_id}</code></> : '尚无执行记录'}</span>
                    <span>{attempt?.review_status ? labelFor(reviewLabels, attempt.review_status) : '尚无验收记录'}</span>
                  </div>
                ) : <p>{visible.length ? '选择任务以查看执行与验收记录。' : '赛道节点随项目任务更新。'}</p>}
              </>
            )}
          </div>
        </figure>
      </div>
    </section>
  );
}
