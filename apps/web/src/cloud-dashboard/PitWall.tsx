import { useId, useRef, useState } from 'react';
import type { KeyboardEvent } from 'react';
import { eventName, reviewerLabel, taskState } from './pit-types';
import type { PitEvent, PitProgress, PitTask } from './pit-types';
import garage from './pit-garage.svg?inline';
import './pit-wall.css';

interface PitArtifact {
  artifact_id: string;
  name: string;
  sha256: string;
  review_status: string;
}

interface Props {
  artifacts?: PitArtifact[];
  tasks: PitTask[];
  progress: PitProgress;
  events: PitEvent[];
  selectedId: string | null;
  onSelect: (id: string) => void;
  onInspect: (id: string) => void;
  onTrack: () => void;
  onDecisions: () => void;
  onEvents: (eventId?: string) => void;
}

const waitReasons: Record<string, string> = {
  PROJECT_PAUSED: '项目已暂停', DEPENDENCY_PENDING: '等待前置任务', REVIEW_PENDING: '等待评审结果',
};
const tabs = ['策略', '证据', '验收'];
const clock = new Intl.DateTimeFormat('zh-CN', { hour: '2-digit', minute: '2-digit', second: '2-digit', hourCycle: 'h23' });
const statusSigns: Record<string, string> = {
  DONE: '◇', ACCEPTED: '◇', BLOCKED: '!', FAILED: '×', CANCELLED: '−', SKIPPED: '↷',
  UNVERIFIED: '?', RUNNING: '▶', IN_PROGRESS: '▶', ACTIVE: '▶', SUSPENDED: 'Ⅱ', PAUSED: 'Ⅱ',
};

const taskDate = new Intl.DateTimeFormat('zh-CN', { month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', hourCycle: 'h23' });

function taskLabel(task: PitTask) {
  if (task.accepted === true) return '已验收';
  return ['DONE', 'ACCEPTED'].includes(task.status) ? '已完成 · 验收未确认' : taskState(task.status);
}

function taskStamp(task: PitTask) {
  const raw = task.updated_at || task.created_at;
  if (!raw) return null;
  const date = new Date(raw);
  return Number.isFinite(date.getTime()) && <time dateTime={raw}>{task.updated_at ? '更新' : '创建'} {taskDate.format(date)}</time>;
}

function eventTime(raw: string) {
  const date = new Date(raw);
  return Number.isFinite(date.getTime()) ? clock.format(date) : '时间未上报';
}

function Records({ ids, empty, artifacts }: { ids: string[]; empty: string; artifacts?: PitArtifact[] }) {
  if (!ids.length) return <p className="pw-muted">{empty}</p>;
  return <ul className="pw-records">{ids.map(id => {
    const item = artifacts?.find(artifact => artifact.artifact_id === id);
    return <li key={id}>{item ? <details>
      <summary>{item.name || id}</summary>
      <dl className="pw-artifact">
        <dt>产物 ID</dt><dd><code>{id}</code></dd>
        <dt>评审状态</dt><dd>{item.review_status ? taskState(item.review_status) : '未上报'}{item.review_status === 'AI_REVIEWED' && ' · 未经人工抽验'}</dd>
        <dt>SHA-256</dt><dd><code>{item.sha256 || '未上报'}</code></dd>
      </dl>
    </details> : <code>{id}</code>}</li>;
  })}</ul>;
}

function Mfd({ task, tasks, artifacts, onInspect, onDecisions }: {
  artifacts?: PitArtifact[];
  task?: PitTask;
  tasks: PitTask[];
  onInspect: Props['onInspect'];
  onDecisions: Props['onDecisions'];
}) {
  const [page, setPage] = useState(0);
  const groupId = useId();
  const tabButtons = useRef<(HTMLButtonElement | null)[]>([]);
  const attempt = task?.attempts.at(-1);
  const reviews = task?.attempts.filter(item => item.review_id || (item.review_id === undefined && item.review_status && item.review_status !== 'PENDING')).slice().reverse() ?? [];
  function navigate(event: KeyboardEvent<HTMLButtonElement>, index: number) {
    const keys: Record<string, number> = {
      ArrowRight: (index + 1) % tabs.length, ArrowLeft: (index + tabs.length - 1) % tabs.length,
      Home: 0, End: tabs.length - 1,
    };
    if (!(event.key in keys)) return;
    event.preventDefault();
    const next = keys[event.key];
    setPage(next);
    tabButtons.current[next]?.focus();
  }
  return <section className="pw-mfd pw-rail" aria-label="工程策略台">
    <header className="pw-heading"><span className="pw-kicker" lang="en">MFD / ENGINEERING</span><h2>工程策略台</h2></header>
    <div className="pw-tabs" role="tablist" aria-label="工程策略台视图">{tabs.map((name, i) =>
      <button type="button" key={name} role="tab" id={groupId + '-tab-' + i} aria-selected={i === page}
        aria-controls={groupId + '-panel'} tabIndex={i === page ? 0 : -1}
        ref={el => { tabButtons.current[i] = el; }} onKeyDown={e => navigate(e, i)} onClick={() => setPage(i)}>{name}</button>)}</div>
    <div role="tabpanel" id={groupId + '-panel'} aria-labelledby={groupId + '-tab-' + page} className="pw-mfd-content" tabIndex={0}>
      {!task ? <p className="pw-muted">尚无选中任务</p> : <>
        <p className="pw-caption">当前任务</p><h3>{task.title}</h3>
        {page === 0 && <dl className="pw-spec">
          <div><dt>任务状态</dt><dd>{taskLabel(task)}</dd></div>
          <div><dt>责任人</dt><dd>{task.owner || '尚未指派'}</dd></div>
          <div><dt>前置依赖</dt><dd>{task.dependencies.length
            ? task.dependencies.map(id => tasks.find(item => item.task_id === id)?.title || id).join('、') : '无前置依赖'}</dd></div>
          {task.wait_reason && <div><dt>等待原因</dt><dd>{waitReasons[task.wait_reason] ?? task.wait_reason}</dd></div>}
        </dl>}
        {page === 1 && <>
          {attempt && <p className="pw-attempt">本次执行 <code>{attempt.attempt_id}</code></p>}
          <h4>证据记录</h4><Records ids={attempt?.evidence_ids ?? []} empty="尚未提供证据" />
          <h4>交付物</h4><Records ids={attempt?.artifact_ids ?? []} empty="尚未提供交付物" artifacts={artifacts} />
        </>}
        {page === 2 && <>
          <h4>责任节点验收标准</h4>
          {task.acceptance_criteria?.length
            ? <ul className="pw-records">{task.acceptance_criteria.map((criterion, i) => <li key={i}>{criterion}</li>)}</ul>
            : <p className="pw-muted">尚未提供验收标准</p>}
          <h4>评审记录</h4>{reviews.length
            ? <ul className="pw-reviews">{reviews.map(row => <li key={row.attempt_id}>
              <p>执行 <code>{row.attempt_id}</code></p>
              {row.review_id && <p>评审 <code>{row.review_id}</code></p>}
              {row.reviewer_type && <p>{reviewerLabel(row.reviewer_type)}</p>}
              {row.review_status && <strong>{taskState(row.review_status)}</strong>}
              {typeof row.approved === 'boolean' && <p>{row.approved ? '已批准' : '未批准'}</p>}
              {(row.review_status === 'AI_REVIEWED' || row.reviewer_type === 'SYSTEM' || row.reviewer_type === 'HOST_INDEPENDENT')
                && <p className="pw-muted">未经人工抽验</p>}
            </li>)}</ul>
            : <p className="pw-muted">尚无评审结果</p>}
        </>}
      </>}
    </div>
    <div className="pw-actions">{task && <button type="button" className="pw-inspect" onClick={() => onInspect(task.task_id)}>打开任务检查器 <span aria-hidden="true">↗</span></button>}
      <button className="pw-link" type="button" onClick={onDecisions}>前往决策中心 <span aria-hidden="true">→</span></button>
      <div className="pw-delivery"><button type="button" disabled aria-describedby={groupId + '-approval-reason'}>批准交付</button>
        <p id={groupId + '-approval-reason'}>工作台仅可查看任务评审，此处未开放交付审批。</p></div>
    </div>
  </section>;
}

export default function PitWall({ tasks, progress, events, artifacts, selectedId, onSelect, onInspect, onTrack, onDecisions, onEvents }: Props) {
  const selected = tasks.find(task => task.task_id === selectedId);
  const latest = events.slice().sort((a, b) => b.cursor - a.cursor).slice(0, 3);
  return <div className="pit-wall">
    <div className="pw-grid">
      <section aria-label="任务计时塔" className="pw-tower pw-rail">
        <header className="pw-heading"><span className="pw-kicker" lang="en">TIMING TOWER</span><h2>任务计时塔</h2></header>
        {tasks.length ? <ol className="pw-tasks">{tasks.map((task, i) =>
          <li key={task.task_id}><button type="button" className="pw-task" aria-pressed={task.task_id === selectedId} onClick={() => onSelect(task.task_id)}>
            <span className="pw-index" aria-hidden="true">{String(i + 1).padStart(2, '0')}</span>
            <span className="pw-task-info"><strong>{task.title}</strong><span className={'pw-status pw-' + (task.accepted === true ? 'accepted' : 'state-' + task.status.toLowerCase())}><i aria-hidden="true">{task.accepted === true ? '✓' : statusSigns[task.status] ?? '○'}</i>{taskLabel(task)}</span>{taskStamp(task)}</span>
          </button><button type="button" className="pw-row-inspect" aria-label={'检查任务：' + task.title}
            title={'检查任务：' + task.title} onClick={() => onInspect(task.task_id)}>↗</button></li>)}</ol> : <p className="pw-tower-empty">暂无任务</p>}
        <div className="pw-progress"><span className="pw-caption">项目验收进度</span>
          <strong>{progress.percent === null ? '—' : <>{progress.percent}<small>%</small></>}</strong>
          {progress.percent !== null && <progress value={progress.percent} max={100} aria-label="项目验收进度" />}
          <span>{progress.total ? `已验收 ${progress.accepted} / ${progress.total} 项` : '等待任务记录'}</span>
        </div>
      </section>
      <div className="pw-scene">
        <img src={garage} width="1410" height="920" alt="银青赛车停在 P 房，工程席前方是广佛赛道巨幕" fetchPriority="high" />
        <span className="pw-scene-label"><i aria-hidden="true" /> P 房现场</span>
        <button type="button" className="pw-track" onClick={onTrack}><span className="pw-checker" aria-hidden="true" />进入项目赛道 <span aria-hidden="true">↗</span></button>
      </div>
      <Mfd task={selected} tasks={tasks} artifacts={artifacts} onInspect={onInspect} onDecisions={onDecisions} />
    </div>
    <section className="pw-ticker" aria-label="项目事件">
      <header><span className="pw-kicker" lang="en">EVENT FEED</span><h2>事件流</h2></header>
      {latest.length ? <ol>{latest.map(item => <li key={item.event_id}><button type="button" onClick={() => onEvents(item.event_id)}>
        <time dateTime={item.created_at}>{eventTime(item.created_at)}</time><span>{eventName(item.event_type)}</span>
      </button></li>)}</ol> : <p className="pw-feed-empty">当前无新事件</p>}
      <button type="button" className="pw-link" onClick={() => onEvents()}>事件日志 <span aria-hidden="true">→</span></button>
    </section>
  </div>;
}