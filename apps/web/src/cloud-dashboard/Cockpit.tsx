import { useEffect, useRef, useState } from 'react';
import type { MouseEvent, ReactNode } from 'react';
import PitWall from './PitWall';
import TrackBoard from './TrackBoard';
import { eventName, reviewerLabel, taskState } from './pit-types';
import type { PitEvent, PitProgress, PitTask } from './pit-types';
import './cockpit.css';

type Artifact = { artifact_id: string; name: string; sha256: string; review_status: string; evidence_ids: string[] };
type Props = {
  project: { project_id: string; title: string; status: string };
  tasks: PitTask[]; progress: PitProgress; artifacts: Artifact[]; events: PitEvent[];
  connection: string; pending: number; notice: ReactNode; children: ReactNode;
};
type View = 'home' | 'track';

function route() {
  const query = new URLSearchParams(location.search);
  return { view: query.get('view') === 'track' ? 'track' as const : 'home' as const, task: query.get('task') };
}

function destination(view: View, task: string | null) {
  const url = new URL(location.href);
  if (view === 'track') url.searchParams.set('view', 'track');
  else url.searchParams.delete('view');
  if (task) url.searchParams.set('task', task);
  else url.searchParams.delete('task');
  return url.pathname + url.search;
}

const displayTime = new Intl.DateTimeFormat('zh-CN', { month:'2-digit', day:'2-digit', hour:'2-digit', minute:'2-digit', second:'2-digit', hour12:false });
function time(value: string) {
  const date = new Date(value);
  return Number.isNaN(date.valueOf()) ? '时间未上报' : displayTime.format(date);
}

const waits: Record<string,string> = { PROJECT_PAUSED: '项目暂停', DEPENDENCY_PENDING: '等待前置任务',
  REVIEW_PENDING: '等待验收', PERMISSION_REQUIRED: '等待授权', PROVIDER_QUESTION: '等待答复',
  BUDGET_EXCEEDED: '预算受限', CONTEXT_STALE: '等待上下文更新', MANUAL_PAUSE: '人工暂停' };

function Inspector({ task, tasks, artifacts, events, close, inspect }: {
  task: PitTask; tasks: PitTask[]; artifacts: Artifact[]; events: PitEvent[];
  close: () => void; inspect: (id: string) => void;
}) {
  const ref = useRef<HTMLDialogElement>(null);
  useEffect(() => {
    const dialog = ref.current;
    const previous = document.activeElement;
    if (dialog && !dialog.open) {
      if (typeof dialog.showModal === 'function') dialog.showModal();
      else dialog.setAttribute('open', '');
    }
    return () => {
      if (dialog?.open && typeof dialog.close === 'function') dialog.close();
      if (previous instanceof HTMLElement && previous.isConnected) previous.focus();
    };
  }, []);
  const related = events.filter(e => e.task_id === task.task_id || task.attempts.some(a => a.attempt_id === e.attempt_id));
  return <dialog ref={ref} className="pit-inspector" aria-labelledby="inspect-title"
    onCancel={e => { e.preventDefault(); close(); }}>
    <div className="pi-head"><div><small>TASK INSPECTOR</small><h2 id="inspect-title">{task.title}</h2></div>
      <button type="button" className="pi-close" aria-label="关闭任务检查器" onClick={close}>×</button></div>
    <div className="pi-body"><dl className="pi-facts"><dt>任务状态</dt><dd>{task.accepted ? '已验收' : task.status === 'DONE' ? '执行结束，尚未验收' : taskState(task.status)}</dd>
      <dt>负责人</dt><dd>{task.owner || '待分配'}</dd><dt>任务 ID</dt><dd><code>{task.task_id}</code></dd>
      {task.wait_reason && <><dt>等待原因</dt><dd>{waits[task.wait_reason] || task.wait_reason}</dd></>}
    </dl>
    <h3>前置依赖</h3>{task.dependencies.length ? <ul>{task.dependencies.map(id => {
      const upstream = tasks.find(item => item.task_id === id);
      return <li key={id}>{upstream ? <button className="pi-link" onClick={() => inspect(id)}>{upstream.title} · {taskState(upstream.status)}</button> : id}</li>;
    })}</ul> : <p>无前置任务</p>}
    {Boolean(task.acceptance_criteria?.length) && <><h3>责任节点验收标准</h3><ul>{task.acceptance_criteria!.map((line, i) => <li key={i}>{line}</li>)}</ul></>}
    <h3>执行与验收</h3>{task.attempts.length ? <ol className="pi-attempts">{task.attempts.map((a,i) => <li key={a.attempt_id}>
      <strong>第 {i+1} 次执行 · {taskState(a.status)}</strong><code>{a.attempt_id}</code>
      <p>{a.review_status && (a.review_id || (a.review_id === undefined && a.review_status !== 'PENDING')) ? '验收 · ' + taskState(a.review_status) : '尚无验收记录'}{a.review_status === 'AI_REVIEWED' && ' · 未经人工抽验'}</p>
      {a.review_id && <p>评审记录 <code>{a.review_id}</code>{a.reviewer_type && <> · <span>{reviewerLabel(a.reviewer_type)}</span></>}</p>}
      {a.artifact_ids.map(id => { const art = artifacts.find(x => x.artifact_id === id); return <details key={id}><summary>{art?.name || id}</summary>
        <p>产物 ID <code>{id}</code></p>{art && <><p>SHA-256 <code>{art.sha256}</code></p><p>{taskState(art.review_status)}</p></>}</details>; })}
      {a.evidence_ids.length ? <details><summary>证据记录 · {a.evidence_ids.length}</summary>{a.evidence_ids.map(id => <code key={id}>{id}</code>)}</details> : <p>尚无关联证据</p>}
    </li>)}</ol> : <p>尚未领取执行任务</p>}
    <h3>最近关联事件</h3>{related.length ? <ol className="pi-log">{related.map(e => <li key={e.event_id}><time dateTime={e.created_at}>{time(e.created_at)}</time> {eventName(e.event_type)}</li>)}</ol> : <p>当前事件窗口内无关联记录</p>}
    </div></dialog>;
}

export function Cockpit({ project, tasks, progress, artifacts, events, connection, pending, notice, children }: Props) {
  const [current, setCurrent] = useState(route);
  const [selection, setSelection] = useState<string | null>(null);
  const [expandedEvents, setExpandedEvents] = useState(false);
  const [focusEvent, setFocusEvent] = useState<string | undefined>();
  useEffect(() => {
    const onPop = () => setCurrent(route());
    window.addEventListener('popstate', onPop);
    return () => window.removeEventListener('popstate', onPop);
  }, []);
  const detail = tasks.find(t => t.task_id === current.task);
  const selected = detail || tasks.find(t => t.task_id === selection) ||
    tasks.find(t => t.status === 'IN_PROGRESS') || tasks.find(t => t.status === 'BLOCKED') || tasks.find(t => t.status === 'READY') || tasks[0];
  function go(view: View, id: string | null = null, replace = false) {
    const url = destination(view, id);
    if (url !== location.pathname + location.search) window.history[replace ? 'replaceState' : 'pushState'](null, '', url);
    setCurrent(route());
  }
  function viewLink(event: MouseEvent<HTMLAnchorElement>, view: View) {
    if (event.button || event.metaKey || event.ctrlKey || event.altKey || event.shiftKey) return;
    event.preventDefault(); go(view);
    if (window.scrollY > 0) window.scrollTo({ top: 0, behavior: 'instant' });
  }
  function inspect(id: string) { setSelection(id); go(current.view, id); }
  function focusSection(id: string) {
    requestAnimationFrame(() => {
      const section = document.getElementById(id);
      if (section) { section.tabIndex = -1; section.focus({preventScroll:true}); section.scrollIntoView?.({ block:'start' }); }
    });
  }
  function decisions() { focusSection('decisions-heading'); }
  function showEvents(id?: string) {
    setExpandedEvents(true); setFocusEvent(id); focusSection(id ? 'pit-event-' + id : 'pit-history');
  }
  return <>
    <header className="pit-nav"><div className="pit-ident"><span>CEO / PIT WALL</span><h1>{project.title}</h1></div>
      <nav aria-label="工作台视图">{([['home','指挥首页'],['track','项目赛道']] as const).map(([view,label]) =>
        <a key={view} href={destination(view,null)} onClick={e => viewLink(e,view)} aria-current={current.view === view ? 'page' : undefined}>{label}</a>)}</nav>
      <div className="pit-signals"><span className="pit-project-status">{taskState(project.status)}</span>
        <span className="pit-connection" role="status"><i className={connection === '实时连接' ? 'online' : ''}/>{connection}</span>
        <button type="button" className="pit-decisions" onClick={decisions}>待我决策 <b>{String(pending).padStart(2,'0')}</b></button></div>
    </header>
    {notice}
    {current.view === 'track' ? <TrackBoard lastEventAt={events[0]?.created_at} tasks={tasks} progress={progress} selectedId={selected?.task_id ?? null} onSelect={setSelection} onInspect={inspect} /> :
      <PitWall artifacts={artifacts} tasks={tasks} progress={progress} events={events} selectedId={selected?.task_id ?? null}
        onSelect={setSelection} onInspect={inspect} onTrack={() => go('track')} onDecisions={decisions} onEvents={showEvents} />}
    <div className="pit-deck"><div className="pit-deck-heading"><h2>项目记录</h2><div>
      <button onClick={decisions}>待决策</button><button onClick={() => focusSection('artifacts-heading')}>交付物</button>
      <button onClick={() => showEvents()}>事件历史</button></div></div>{children}
      <details className="pit-history" open={expandedEvents} onToggle={e => setExpandedEvents(e.currentTarget.open)} id="pit-history">
        <summary>实时事件记录 <span>最近 {events.length} 条</span></summary>
        {expandedEvents && (events.length ? <ol>{events.map(e => {
          const owner = tasks.find(t => t.task_id === e.task_id || t.attempts.some(a => a.attempt_id === e.attempt_id));
          return <li id={'pit-event-'+e.event_id} className={focusEvent===e.event_id ? 'pit-marked' : ''} key={e.event_id}>
            <code>#{e.cursor}</code><span>Kernel 记录</span><time dateTime={e.created_at}>{time(e.created_at)}</time><strong>{eventName(e.event_type)}</strong>
            {owner && <button onClick={() => inspect(owner.task_id)}>{owner.title} ↗</button>}</li>;
        })}</ol> : <p>当前没有项目事件</p>)}
      </details></div>
    {detail && <Inspector task={detail} tasks={tasks} artifacts={artifacts} events={events} close={() => go(current.view,null,true)} inspect={inspect}/>}
  </>;
}
