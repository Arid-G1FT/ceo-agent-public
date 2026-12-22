import { useEffect, useRef, useState } from 'react';
import { Navigate, useSearchParams } from 'react-router-dom';
import { useQuery } from '@tanstack/react-query';
import { errorMessage } from '../api';
import { DeskContext, useDesk, type Desk, type Page, type Selection } from './desk';
import { defaultTicket, inaccessible, lastChecked, pending, pendingMessages, projectStage, readFile,
  readProjects, scopePending, stamp } from './records';
import { Icon } from './Icon';
import './desks.css';
import { Directory, Office, ProjectPage } from './Office';
import { consoleUrl, Dialog, Inspector } from './Panels';

const pages = [
  ['home', 'office', '办公室'],
  ['project', 'plan', '项目详情'],
  ['team', 'people', '员工名录'],
] as const;

function Header() {
  const { file, visit, focus, page, stale, refreshing, refresh } = useDesk();
  const [info, setInfo] = useState(false);
  const count = pending(file).length + Number(scopePending(file)) + pendingMessages(file);
  return <header className="ds-header">
    <button className="ds-brand" onClick={() => visit('home')}>
      <svg viewBox="0 0 30 30" aria-hidden="true" shapeRendering="crispEdges">
        <path fill="currentColor" d="M2 7h4V3h18v4h4v16h-4v4H6v-4H2z"/>
        <path fill="#25324b" d="M6 10h18v10H6z"/><path fill="#ffdf94" d="M9 12h4v5H9zm9 0h3v5h-3z"/>
        <path fill="#f09b40" d="M6 23h18v4H6z"/>
      </svg><strong>CEO Agent</strong>
    </button>
    <nav aria-label="工作台导航">
      {pages.map(([p, icon, label]) => <button key={p} aria-current={page === p ? 'page' : undefined} onClick={() => visit(p)}>
        <Icon name={icon}/>{label}</button>)}
    </nav>
    <div className="ds-tools">
      <button className="ds-mode" onClick={() => setInfo(true)} aria-label="本机只读连接">
        <i/>只读<Icon name="down"/></button>
      <button className="icon-btn" aria-label="刷新状态" title="刷新状态" disabled={refreshing}
        onClick={() => void refresh()}><Icon name="refresh"/></button>
      <button className="ds-inbox" onClick={() => focus({ panel: 'queue' })}>
        <Icon name="inbox"/><span>待我处理</span>{!stale && count > 0 && <b>{count}</b>}
      </button>
      <a className="ds-return" href={consoleUrl(file.project.project_id)} aria-label="返回控制台">
        <Icon name="back"/>控制台</a>
    </div>
    {info && <Dialog title="本机 Kernel · 只读" close={() => setInfo(false)}>
      <p>当前项目 · {file.project.title}</p>
      <p>上次核实 {stamp(file.checked)}。点击刷新重新读取项目、工单和回执。</p>
      <p>办公室不提交审批、接续团队或代领工单。请在控制台核对权限后处理。</p>
      <small>自动汇总未经人工抽验</small>
    </Dialog>}
  </header>;
}

// Browser internet connectivity does not indicate whether the local Kernel is available.
const localRead = { networkMode: 'always', retry: false, refetchOnWindowFocus: false,
  refetchOnReconnect: false, gcTime: 0 } as const;

export default function OfficePage() {
  const [params, setParams] = useSearchParams();
  const [choice, setChoice] = useState<Selection>({});
  const [rechecking, setRechecking] = useState<{ id: string; error: Error }>();
  const opener = useRef<HTMLElement | null>(null);
  const [wide, setWide] = useState(() => window.innerWidth >= 1020);
  const page: Page = params.get('page') === 'project' ? 'project' : params.get('page') === 'team' ? 'team' : 'home';
  const id = params.get('project') || '';
  const invalidSource = params.has('demo');
  const list = useQuery({
    ...localRead, queryKey: ['office', 'projects'], queryFn: ({ signal }) => readProjects(signal),
    enabled: !invalidSource,
  });
  const projects = list.data ?? [];
  const project = projects.find(p => p.project_id === id);
  const query = useQuery({
    ...localRead, queryKey: ['office', 'file', id], queryFn: ({ signal }) => readFile(project!, signal),
    enabled: !invalidSource && !!project,
  });
  const file = query.data;
  const previousError = rechecking?.id === id ? rechecking.error : null;
  const failure = list.error || query.error || previousError;
  const stale = !!failure;
  const refreshing = list.isFetching || query.isFetching || !!previousError;

  async function refresh() {
    // A fresh project list alone cannot revalidate an old ticket, receipt or permission.
    if (failure && file) setRechecking({ id, error: failure });
    try {
      const current = await list.refetch();
      if (project && current.isSuccess && current.data.some(p => p.project_id === id)) await query.refetch();
    } finally {
      setRechecking(previous => previous?.id === id ? undefined : previous);
    }
  }

  useEffect(() => {
    const resize = () => setWide(window.innerWidth >= 1020);
    const leave = () => setChoice({});
    const previousTitle = document.title;
    document.title = '办公室 · CEO Agent';
    window.addEventListener('resize', resize);
    window.addEventListener('popstate', leave);
    return () => {
      document.title = previousTitle;
      window.removeEventListener('resize', resize);
      window.removeEventListener('popstate', leave);
    };
  }, []);
  useEffect(() => {
    if (choice.panel || !opener.current) return;
    const target = opener.current.isConnected ? opener.current : document.querySelector<HTMLElement>('.ds-header [aria-current]');
    target?.focus({ preventScroll: true });
    opener.current = null;
  }, [choice.panel]);

  const select = (next: Selection) => {
    const el = document.activeElement;
    if (next.panel && el instanceof HTMLElement && el !== document.body && !el.closest('dialog,.docked')) opener.current = el;
    setChoice(next);
  };
  const pick = (projectId: string, selection: Selection = {}) => {
    select(selection);
    if (id !== projectId) setParams({ project: projectId, page });
  };
  const visit = (page: Page, selection?: Selection) => {
    setChoice(selection ?? { task: choice.task });
    setParams({ project: id, page });
  };
  const focus = (selection: Selection) => select({ task: choice.task, ...selection });

  if (invalidSource) return <main className="desks"><section className="ds-start">
    <p role="alert">办公室仅连接本机 Kernel，不提供演示数据。</p>
    <button className="ds-main" onClick={() => setParams({})}>打开办公室</button>
  </section></main>;
  if (!id && projects.length && !failure) {
    return <Navigate replace to={{ search: new URLSearchParams({ project: projects[0].project_id, page }).toString() }}/>;
  }
  if (!file || !project || inaccessible(failure)) {
    const checked = id && lastChecked(id);
    return <main className="desks"><section className="ds-start">
      <h1>办公室 · 本机 Kernel</h1>
      {list.isLoading || query.isLoading ? <p role="status">正在核实项目记录…</p> :
        failure ? <p role="alert">状态未核实。{checked && '上次核实 ' + stamp(checked) + '。'}{errorMessage(failure)}</p> :
        id ? <p role="alert">当前实例未找到该项目，请重新选择。</p> : <p>当前实例暂无项目。</p>}
      {!inaccessible(list.error) && projects.map(p => <button className="ds-row" key={p.project_id}
        onClick={() => id === p.project_id ? void refresh() : pick(p.project_id)}>{p.title}<Icon name="next"/></button>)}
      <button className="ds-main" disabled={refreshing} onClick={() => void refresh()}>重新核实</button>
      <a className="ds-quiet" href="/briefing">返回控制台</a>
    </section></main>;
  }
  const task = choice.task ? file.tasks.find(t => t.task_id === choice.task) : defaultTicket(file);
  const value: Desk = { file, projects, page, selection: choice, task, stale, refreshing,
    stage: projectStage(file, stale), pick, focus, visit, refresh };
  const docked = wide && page === 'home' && (choice.panel === 'person' || choice.panel === 'ticket');
  return <DeskContext.Provider value={value}>
    <div className="desks" data-page={page}>
      <Header/>
      {stale && <div className="ds-stale" role="alert"><Icon name="alert"/><span>状态未核实 · 刷新失败，上次核实 {stamp(file.checked)}。以下为历史记录。
        {refreshing ? '正在重新核实项目和回执…' : errorMessage(failure)}</span>
        <button disabled={refreshing} onClick={() => void refresh()}>重新核实</button></div>}
      <main key={id}>
        {page === 'home' ? <Office docked={docked}/> : page === 'project' ? <ProjectPage/> : <Directory/>}
      </main>
      {choice.panel && !docked && <Inspector/>}
    </div>
  </DeskContext.Provider>;
}
