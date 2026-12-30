import { lazy, Suspense, useEffect, useId, useRef, useState } from 'react';
import { Link, matchPath, NavLink, Navigate, Route, Routes, useLocation, useNavigate, useSearchParams } from 'react-router-dom';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { api, ApiError, asList, errorMessage } from './api';
import type { Artifact, Attempt, Decision, EventRecord, Project, ProviderStatus, Task } from './api';
import WorkspacePage, { DirectoryReadError } from './WorkspacePage';
import { DirectoryPage } from './directory/DirectoryPage';
import {
  directoryPath, pendingDecision, readFocus, assetProof, available as validDirectoryFocus,
  openOrdinaryTask, ordinaryReadOptions, ordinaryRound, readOrdinaryTasks, type Focus,
} from './directory/model';
import { Unavailable, useOnline } from './directory/State';
import { PersonalAgentPage } from './personal/PersonalAgentPage';
import { Engineering, RegisterProject, type Draft } from './Engineering';
import { eventName } from './recordLabels';
import { deliveryRevisions, didNotPass } from './deliveryRevisions';
import './styles.css';
import './TaskReading.css';

import { WarroomBrand, WarroomNavigation, WarroomShell, displayPath } from './display/WarroomShell';
import { projectLabels } from './projectLabels';
const Display = lazy(() => import('./display/DisplayPage'));

function defaultProjectTitle(goal: string) {
  const text = goal.trim().replace(/^\d+\.\s+(?=\S)/u, '');
  if (!text) return '';
  // A period inside a version or filename is not a sentence boundary.
  const boundary = text.search(/[。！？!?\r\n]|\.(?=\s|$)/u);
  const sentence = (boundary < 0 ? text : text.slice(0, boundary)).trim() || text;
  if (sentence.length <= 40) return sentence;
  // Keep emoji sequences intact on browsers with grapheme support.
  const characters: string[] = [];
  if (typeof Intl.Segmenter === 'function') {
    for (const { segment } of new Intl.Segmenter('zh', { granularity: 'grapheme' }).segment(sentence)) {
      characters.push(segment);
      if (characters.length > 40) break;
    }
  } else {
    for (const character of sentence) {
      characters.push(character);
      if (characters.length > 40) break;
    }
  }
  if (characters.length <= 40) return sentence;
  let prefix = characters.slice(0, 39).join('');
  // Keep dotted names and versions whole when the length limit crosses one.
  for (const match of sentence.matchAll(/[A-Za-z0-9_-]+(?:\.[A-Za-z0-9_-]+)+/g)) {
    const start = match.index ?? 0;
    if (start > 0 && start < prefix.length && start + match[0].length > prefix.length) {
      prefix = sentence.slice(0, start);
      break;
    }
  }
  return prefix.trimEnd() + '…';
}

function executionSource(provider?: string) {
  if (provider === 'fake') return '模拟执行';
  if (provider === 'kimi') return 'Kimi 执行';
  if (provider === 'host') return '团队执行';
  return '来源未知';
}


const statusLabels: Record<string, string> = {
  DRAFT: '草稿', PLANNING: '规划中', ACTIVE: '活跃', PAUSED: '已暂停', COMPLETED: '已完成', CANCELLED: '已取消',
  PENDING: '待处理', READY: '待调度', IN_PROGRESS: '执行中', BLOCKED: '阻塞', DONE: '已完成', UNVERIFIED: '未验证',
  RUNNING: '运行中', SUSPENDED: '已挂起', FAILED: '失败', APPROVED: '已批准', REJECTED: '已拒绝', EXPIRED: '已过期',
  AI_REVIEWED: 'AI 已评审', APPROVAL: '审批', REASSIGN: '改派', SCALE_DOWN: '缩编', TERMINATE: '终止',
};

function formatDate(value?: string | null) {
  if (!value) return '未记录';
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? value : new Intl.DateTimeFormat('zh-CN', { month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', hour12: false }).format(date);
}

function Status({ value, label }: { value?: string; label?: string }) {
  const status = value || 'UNVERIFIED';
  return <span className={`status status-${status.toLowerCase()}`}><span aria-hidden="true">●</span>{label || statusLabels[status] || '待核对'}</span>;
}

function RecordDetails({ children, label = '技术详情' }: { children: React.ReactNode; label?: string }) {
  return <details className="record-details"><summary>{label}</summary><div className="record-detail-body">{children}</div></details>;
}

function RecordFields({ fields }: { fields: [string, string | null | undefined][] }) {
  return <dl className="record-fields">{fields.map(([name, value]) => <div key={name}>
    <dt>{name}</dt><dd><code>{value || '未记录'}</code></dd>
  </div>)}</dl>;
}

function PlainError({ error, message = '操作未能完成。' }: { error: unknown; message?: string }) {
  if (error instanceof ApiError) {
    if (error.status === 401 || error.status === 403) message = '当前身份没有所需权限。';
    if (error.status === 409) message = '当前状态已变化，请刷新后核对。';
  }
  return <><p>{message}</p><RecordDetails><code>{errorMessage(error)}</code></RecordDetails></>;
}

const kimiTaskScope = '如有前置工单，已附证据的交付文件全文也会发给 Kimi，包括标为「仅本项目」的文件。';

function ConfirmKimi({ label, impact, disabled, run, pending }: { label: string; impact: string; disabled?: boolean; run: () => void; pending?: boolean }) {
  const [open, setOpen] = useState(false);
  const id = useId();
  return <div className="record-confirm">
    <button className="button primary" aria-expanded={open} aria-controls={open ? id : undefined} disabled={disabled} onClick={() => setOpen(!open)}>{pending ? '处理中…' : label}</button>
    {open && <div className="record-confirm-panel" id={id}>
      <p role="status">{impact}本次会调用真实 Kimi 服务，消耗账号用量，可能产生费用。</p>
      <button className="button primary" disabled={disabled} onClick={() => { setOpen(false); run(); }}>确认调用 Kimi</button>
    </div>}
  </div>;
}

function StatePanel({ loading, error, empty, children, onRetry }: { loading?: boolean; error?: unknown; empty?: boolean; children?: React.ReactNode; onRetry?: () => void }) {
  if (loading) return <div className="state-panel" role="status"><span className="loader" aria-hidden="true" />正在读取本地服务…</div>;
  if (error) return <div className="state-panel state-error" role="alert"><strong>数据未能载入</strong><PlainError error={error} message="请重新连接本地服务。" />{onRetry && <button className="button secondary" onClick={onRetry}>重新连接</button>}</div>;
  if (empty) return <div className="state-panel"><span className="empty-mark" aria-hidden="true">∅</span><strong>这里还没有记录</strong><p>真实数据到达后会显示在这里。</p></div>;
  return children;
}

function useProjects(verifyOnEntry = false) {
  return useQuery({ queryKey: ['projects'], refetchOnMount:verifyOnEntry ? 'always' : true, queryFn: async ({signal}) => {
    const data = await api<Project[] | { items: Project[] }>('/api/v1/projects',{signal,cache:'no-store'});
    const rows = Array.isArray(data) ? data : data?.items;
    if (!Array.isArray(rows) || rows.some(row => !row?.project_id || !row.title || !row.status))
      throw new Error('项目列表结构异常，请核对 Kernel 版本。');
    return rows;
  } });
}

function useProjectSelection() {
  const [params, setParams] = useSearchParams();
  const projectsQuery = useProjects();
  const projects = asList(projectsQuery.data);
  const projectId = params.get('project') || projects[0]?.project_id || '';
  const setProjectId = (id: string) => {
    const next = new URLSearchParams(params);
    next.set('project', id);
    next.delete('task');
    for (const k of ['focus','id','round']) next.delete(k);
    setParams(next);
  };
  return { projectsQuery, projects, projectId, setProjectId, params, setParams };
}

function useTasks(projectId: string, enabled = true, withDelivery = false) {
  const key = withDelivery ? ['tasks', projectId, 'delivery'] : ['tasks', projectId];
  const suffix = withDelivery ? '?with_delivery=true' : '';
  return useQuery({ queryKey: key, queryFn: () => api<Task[] | { items: Task[] }>(`/api/v1/projects/${projectId}/tasks${suffix}`),
    refetchOnMount: withDelivery ? 'always' : true, enabled: Boolean(projectId) && enabled });
}

function sourceTask(tasks: Task[], projectId: string, attemptId?: string | null) {
  if (!attemptId) return undefined;
  const matches = tasks.filter(task => task.project_id === projectId && (task.attempt_ids?.includes(attemptId) || task.attempts?.some(attempt => attempt.attempt_id === attemptId)));
  return matches.length === 1 ? matches[0] : undefined;
}

type EventPage = EventRecord[] | { items: EventRecord[] };

function recentEvents(events: EventRecord[]) {
  const unique = new Map(events.map(e => [e.event_id, e]));
  const position = (e: EventRecord) => {
    const cursor = Number(e.cursor ?? e.sequence);
    return Number.isSafeInteger(cursor) && cursor > 0 ? cursor : 0;
  };
  return { items: [...unique.values()].sort((a, b) => position(a) - position(b)).slice(-100) };
}

function useProjectEvents(projectId: string) {
  const queryClient = useQueryClient();
  const [connection, setConnection] = useState<'idle' | 'connecting' | 'live' | 'offline'>('idle');
  const [lastSync, setLastSync] = useState<string>();
  const cursorRef = useRef<string | undefined>(undefined);
  const away = useRef(false);
  const seenRef = useRef(new Set<string>());
  const eventsQuery = useQuery({
    queryKey: ['events', projectId],
    queryFn: async () => {
      const page = await api<EventPage>(`/api/v1/projects/${projectId}/events`);
      // SSE can deliver later pages before the first HTTP page returns.
      const current = queryClient.getQueryData<EventPage>(['events', projectId]);
      return recentEvents([...asList(page), ...asList(current)]);
    },
    enabled: Boolean(projectId),
  });
  useEffect(() => {
    cursorRef.current = undefined;
    seenRef.current.clear();
    setLastSync(undefined);
    if (!projectId) setConnection('idle');
    let stopped = false;
    let source: EventSource | undefined;
    let retry: ReturnType<typeof setTimeout> | undefined;
    const refresh = () => {
      for (const queryKey of [['projects'], ['workbench', projectId], ['tasks', projectId], ['attempts'],
        ['decisions', projectId], ['artifacts', projectId], ['directory-asset-scope', projectId], ['provider']]) {
        // Invalidation alone reuses a pending first read, which may predate revocation.
        void queryClient.cancelQueries({ queryKey, fetchStatus: 'fetching', predicate: q => q.state.data === undefined });
        void queryClient.invalidateQueries({ queryKey });
      }
    };
    const disconnect = () => {
      const old = source;
      source = undefined;
      old?.close();
      if (retry !== undefined) clearTimeout(retry);
      retry = undefined;
    };
    const connect = () => {
      if (stopped || away.current || source || !projectId) return;
      setConnection('connecting');
      let coveredThrough = 0;
      const cursor = cursorRef.current ? `?after=${encodeURIComponent(cursorRef.current)}` : '';
      const current = new EventSource(`/api/v1/projects/${projectId}/events/stream${cursor}`);
      source = current;
      current.onopen = () => { if (source === current) setConnection('connecting'); };
      const receive = (message: MessageEvent) => {
        if (source !== current) return;
        try {
          const event = JSON.parse(message.data) as EventRecord;
          if (event.project_id !== projectId) { setConnection('offline'); return; }
          if (message.type === 'snapshot') {
            setConnection('live');
            // The snapshot precedes replay. Resume from the last event actually seen.
            coveredThrough = Number.isSafeInteger(event.latest_cursor) ? event.latest_cursor ?? 0 : 0;
            setLastSync(new Date().toISOString());
            refresh();
            return;
          }
          if (!event.event_id || seenRef.current.has(event.event_id)) return;
          seenRef.current.add(event.event_id);
          cursorRef.current = message.lastEventId || event.cursor?.toString() || event.sequence?.toString() || cursorRef.current;
          setLastSync(new Date().toISOString());
          queryClient.setQueryData<EventPage>(['events', projectId], old => recentEvents([...asList(old), event]));
          // Keep replayed entries in the timeline without refetching the same state for each one.
          if (typeof event.cursor === 'number' && Number.isSafeInteger(event.cursor)
              && event.cursor > 0 && event.cursor <= coveredThrough) return;
          refresh();
        } catch { /* A malformed event is not treated as a state change. */ }
      };
      const eventNames = [
        'snapshot', 'PROJECT_CREATED', 'GOAL_CREATED', 'TASK_CREATED', 'ATTEMPT_STARTED',
        'ATTEMPT_SUSPENDED', 'ATTEMPT_RESUMED', 'ATTEMPT_COMPLETED', 'ATTEMPT_FAILED',
        'REVIEW_SUBMITTED', 'DECISION_REQUESTED', 'DECISION_APPROVED', 'DECISION_REJECTED',
        'ARTIFACT_CREATED', 'EVIDENCE_ATTACHED', 'TASK_DONE', 'TASK_UNVERIFIED',
        'CANCEL_REQUESTED', 'CANCEL_COMPLETED',
        'HOST_PLAN_VALIDATED', 'HOST_ATTEMPT_CLAIMED', 'HOST_HEARTBEAT_OBSERVED', 'HOST_RESULT_SUBMITTED',
        'HOST_REVIEW_SUBMITTED', 'PROJECT_COMPLETED', 'WORKFLOW_IMPLEMENTATION_APPROVED',
        'PLANNING_SETTLED', 'PLANNING_APPROVED', 'PLANNING_ACTIVATED', 'PLANNING_RETURNED', 'PLANNING_REVOKED',
        'PLANNING_REOPENED', 'PLANNING_REAPPROVED', 'WORKBENCH_UPDATED',
      ];
      eventNames.forEach((name) => current.addEventListener(name, receive));
      current.onerror = () => { if (source === current) offline(); };
    };
    const offline = () => {
      disconnect();
      if (stopped || away.current || !projectId) return;
      setConnection('offline');
      retry = setTimeout(connect, 3000);
    };
    const online = () => {
      disconnect();
      connect();
    };
    // A history entry can keep React mounted. Release its connection until
    // the document returns, retaining the cursor for this project only.
    const hide = () => { away.current = true; disconnect(); };
    const show = () => {
      if (!away.current) return;
      away.current = false;
      connect();
    };
    window.addEventListener('offline', offline);
    window.addEventListener('online', online);
    window.addEventListener('pagehide', hide);
    window.addEventListener('pageshow', show);
    connect();
    return () => {
      stopped = true;
      disconnect();
      window.removeEventListener('offline', offline);
      window.removeEventListener('online', online);
      window.removeEventListener('pagehide', hide);
      window.removeEventListener('pageshow', show);
    };
  }, [projectId, queryClient]);
  return { eventsQuery, connection, lastSync };
}

function Header({ projects, labels, projectId, setProjectId, connection, lastSync, pendingCount, emptyLabel }: {
  emptyLabel: string;
  projects: Project[]; labels: ReadonlyMap<string, string>; projectId: string; setProjectId: (id: string) => void;
  connection: string; lastSync?: string; pendingCount: number;
}) {
  const [menuOpen, setMenuOpen] = useState(false);
  const location = useLocation();
  const navigationId = useId();
  const menuButton = useRef<HTMLButtonElement>(null);
  useEffect(() => setMenuOpen(false), [location.pathname, projectId]);
  return <>
    <a className="skip-link" href="#main-content">跳到主要内容</a>
    <header className="topbar console-topbar" onKeyDown={(event) => {
      if (menuOpen && event.key === 'Escape' && !event.defaultPrevented) {
        setMenuOpen(false);
        menuButton.current?.focus();
      }
    }}>
      <WarroomBrand project={projectId}/>
      <div className="project-select-wrap">
        <span className="eyebrow">当前项目</span>
        <select aria-label="当前项目" value={projectId} onChange={(event) => setProjectId(event.target.value)} disabled={!projects.length}>
          {(!projects.length || !projects.some(p => p.project_id === projectId)) && <option value={projectId}>{emptyLabel}</option>}
          {projects.map((project) => <option key={project.project_id} value={project.project_id}>{labels.get(project.project_id)}</option>)}
        </select>
      </div>
      <button ref={menuButton} aria-controls={navigationId} className="menu-button icon-button" aria-label={menuOpen ? '关闭导航' : '打开导航'} aria-expanded={menuOpen} onClick={() => setMenuOpen(!menuOpen)}>{menuOpen ? '×' : '☰'}</button>
      <WarroomNavigation id={navigationId} project={projectId} pending={pendingCount} open={menuOpen}/>
      <div className="header-status">
        <span className={`connection ${connection}`}><span aria-hidden="true" />{connection === 'live' ? '实时连接' : connection === 'offline' ? '连接中断' : connection === 'connecting' ? '正在连接' : '等待项目'}</span>
        <span className="sync-time">{lastSync ? `同步 ${formatDate(lastSync)}` : '本地模式'}</span>
      </div>
    </header>
  </>;
}

function PageHeading({ title, description, action }: { title: string; description: string; action?: React.ReactNode }) {
  return <div className="page-heading"><div><h1>{title}</h1><p className="page-description">{description}</p></div>{action}</div>;
}

function ChatPage({ projectId, projects, labels, projectsLoading }: {
  projectId: string; projects: Project[]; labels: ReadonlyMap<string, string>; projectsLoading: boolean;
}) {
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const [goal, setGoal] = useState('');
  const [title, setTitle] = useState('');
  const [constraints, setConstraints] = useState('');
  const [deliverables, setDeliverables] = useState('');
  const [notice, setNotice] = useState('');
  const defaultTitle = title.trim() ? '' : defaultProjectTitle(goal);
  const createProject = useMutation({
    mutationFn: () => api<Project>('/api/v1/projects', { method: 'POST', body: JSON.stringify({ title: title.trim() || defaultTitle, goal: goal.trim(), constraints: constraints.split('\n').map((s) => s.trim()).filter(Boolean), expected_deliverables: deliverables.split('\n').map((s) => s.trim()).filter(Boolean) }) }),
    onSuccess: async (project) => {
      await queryClient.invalidateQueries({ queryKey: ['projects'] });
      setNotice('项目已由本地服务创建。');
      navigate(`/briefing?project=${project.project_id}`);
    },
  });
  const submit = (event: React.FormEvent) => {
    event.preventDefault();
    if (!goal.trim()) return;
    setNotice('');
    createProject.mutate();
  };
  return <div className="page chat-page task-reading">
    <PageHeading title="创建项目" description="告诉负责人你想拿到什么结果。创建后，可在工单页确认任务和后续安排。" />
    <div className="chat-layout">
      <form className="goal-form" onSubmit={submit}>
        <div className="form-section-heading"><div><h2>你想达成什么？</h2><p>先描述你要的结果。</p></div></div>
        <label className="field-label" htmlFor="goal">目标 <span>必填</span></label>
        <textarea id="goal" value={goal} onChange={(e) => setGoal(e.target.value)} placeholder="例如：整理本季度项目进展，找出需要我决策的风险，并给出有证据的简报。" rows={5} required aria-describedby="goal-help" />
        <p className="field-help" id="goal-help">创建项目后，可以再生成计划。外部操作、使用付费服务等仍需单独确认。</p>
        <div className="form-section-heading compact"><div><h2>补充限制和交付要求</h2><p>可选。每行一条，便于后续核对。</p></div></div>
        <div className="field-grid">
          <div><label className="field-label" htmlFor="project-title">项目名称</label><input id="project-title" value={title} onChange={(e) => setTitle(e.target.value)} placeholder="可填写简短名称" aria-describedby="title-help" /><p className="field-help" id="title-help" style={{ overflowWrap: 'anywhere' }}>{defaultTitle ? <>留空将使用「{defaultTitle}」</> : '可选。留空时根据目标生成名称。'}</p></div>
          <div><label className="field-label" htmlFor="constraints">约束条件</label><textarea id="constraints" value={constraints} onChange={(e) => setConstraints(e.target.value)} placeholder={'例如：不访问外部账号\n例如：预算不超过…'} rows={3} /></div>
          <div><label className="field-label" htmlFor="deliverables">期望交付物</label><textarea id="deliverables" value={deliverables} onChange={(e) => setDeliverables(e.target.value)} placeholder={'例如：项目简报\n例如：风险清单'} rows={3} /></div>
        </div>
        {createProject.error && <div className="inline-alert error" role="alert"><PlainError error={createProject.error} message="项目未能创建。" /></div>}
        <div className="form-footer"><p>目标会保存到本地服务。</p><button className="button primary" type="submit" disabled={!goal.trim() || createProject.isPending}>{createProject.isPending ? '正在创建…' : '创建项目'}<span aria-hidden="true">↗</span></button></div>
      </form>
      <aside className="chat-aside">
        <div className="aside-intro"><h2>创建后在哪里继续</h2><p>在工单页看谁负责、还缺什么。在待我决定页处理需要你批准的请求。在交付页下载文件、查看核对结果。</p></div>
        <div className="recent-projects"><div className="section-label">最近项目 <span>{projects.length.toString().padStart(2, '0')}</span></div>{projectsLoading ? <p>正在读取…</p> : projects.length ? projects.slice(0, 4).map((project) => <button key={project.project_id} className={project.project_id === projectId ? 'project-row selected' : 'project-row'} onClick={() => navigate(`/briefing?project=${project.project_id}`)}><span><strong>{labels.get(project.project_id)}</strong><small>{formatDate(project.updated_at || project.created_at)}</small></span><Status value={project.status} /></button>) : <p className="muted">创建第一个项目后，可从这里继续。</p>}</div>
      </aside>
    </div>
    <div className="sr-only" aria-live="polite">{notice}</div>
  </div>;
}

const localCodexContact = (value: string | undefined) =>
  value && /^codex:\/\/threads\/[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}\?hostId=local$/i.test(value) ? value : undefined;

function taskPrerequisite(task: Task, states: ReadonlyMap<string, string>) {
  const required = (task.dependencies ?? []).map(id => states.get(id));
  if (required.includes('CANCELLED')) return 'cancelled';
  if (required.includes(undefined)) return 'missing';
  return required.every(status => status === 'DONE') ? 'ready' : 'waiting';
}

function BriefingPage({ projectId, project, label, events, connection }: {
  projectId: string; project?: Project; label?: string; events: EventRecord[]; connection: string;
}) {
  const queryClient = useQueryClient();
  const [params, setParams] = useSearchParams();
  const selectedTaskId = params.get('task');
  const tasksQuery = useTasks(projectId);
  const decisionsQuery = useQuery({ queryKey: ['decisions', projectId], queryFn: () => api<Decision[] | { items: Decision[] }>(`/api/v1/decisions?project_id=${projectId}`), enabled: Boolean(projectId) });
  const providerQuery = useQuery({ queryKey: ['provider'], queryFn: () => api<ProviderStatus>('/api/v1/provider/status'), retry: false });
  const tasks = asList(tasksQuery.data);
  const decisions = asList(decisionsQuery.data);
  const selectedTask = tasks.find((task) => task.task_id === selectedTaskId) || tasks[0];
  const plan = useMutation({
    mutationFn: (complex: boolean) => api(`/api/v1/projects/${projectId}/plan`, { method: 'POST', body: JSON.stringify({ complex }) }),
    onSuccess: async () => {
      await Promise.all([
        queryClient.invalidateQueries({ queryKey: ['tasks', projectId] }),
        queryClient.invalidateQueries({ queryKey: ['projects'] }),
      ]);
    },
  });
  const executeReady = useMutation({
    mutationFn: () => api<{ attempts: Attempt[]; errors: unknown[] }>(`/api/v1/projects/${projectId}/attempts:run-ready`, { method: 'POST', body: JSON.stringify({ provider: 'kimi' }) }),
    onSuccess: async () => {
      await Promise.all([
        queryClient.invalidateQueries({ queryKey: ['tasks', projectId] }),
        queryClient.invalidateQueries({ queryKey: ['provider'] }),
      ]);
    },
  });
  const selectTask = (id: string) => { const next = new URLSearchParams(params); next.set('project', projectId); next.set('task', id); setParams(next); };
  if (!projectId) return <EmptyProject />;
  const teamManaged = project?.metadata?.execution_mode === 'host';
  const paused = project?.status === 'PAUSED';
  const states = new Map(tasks.map(task => [task.task_id, task.status]));
  const prerequisite = (task: Task) => taskPrerequisite(task, states);
  const waiting = (task: Task) => task.status === 'READY' && prerequisite(task) !== 'ready';
  const taskStatus = (task: Task) => waiting(task)
    ? <Status value="BLOCKED" label={prerequisite(task) === 'waiting' ? '等待前置工单' : '需核对前置工单'} />
    : <Status value={task.status} />;
  const readyIds = tasks.filter(task => task.status === 'READY' && prerequisite(task) === 'ready').map(task => task.task_id);
  const pendingCount = decisions.filter(decision => pendingDecision(decision, projectId)).length;
  return <div className="page briefing-page task-reading">
    <PageHeading title={label || '项目简报'} description={project?.goal || '在这里看各张工单的进度和接下来需要做什么。'} action={
      <div className="heading-actions">
        <div className="heading-meta"><Status value={project?.status} /><span>更新于 {formatDate(project?.updated_at)}</span></div>
        {!tasks.length && tasksQuery.isSuccess && <div className="plan-options">
          <button className="button secondary" disabled={plan.isPending} aria-describedby="simple-plan" onClick={() => plan.mutate(false)}>{plan.isPending ? '正在规划…' : '生成最小计划'}</button>
          <p id="simple-plan">生成 1 张工单，直接处理目标。</p>
          <button className="button primary" disabled={plan.isPending} aria-describedby="team-plan" onClick={() => plan.mutate(true)}>{plan.isPending ? '正在规划…' : '生成多角色计划'}</button>
          <p id="team-plan">生成 3 张工单。先分别研究目标与方案，再汇总。</p>
          <p className="plan-note">生成计划后，工单不会自动执行。</p>
        </div>}
        {project && !teamManaged && !paused && tasksQuery.isSuccess && readyIds.length > 0 && <>
          <p className="record-help">此操作会调用 Kimi，可能产生费用。确认后才会执行。</p>
          <ConfirmKimi key={JSON.stringify([projectId, ...readyIds])} label="并行执行就绪任务" impact={`当前有 ${readyIds.length} 张工单显示就绪。服务按收到请求时的状态选择工单，并把内容发送给 Kimi。${kimiTaskScope}`} disabled={executeReady.isPending} pending={executeReady.isPending} run={() => executeReady.mutate()} />
        </>}
      </div>
    } />
    <section className="metric-strip" aria-label="项目概览">
      <div><span className="metric-label">工单总数</span><strong>{tasksQuery.isSuccess ? tasks.length : '—'}</strong></div>
      <div><span className="metric-label">执行中</span><strong>{tasksQuery.isSuccess ? tasks.filter((t) => ['IN_PROGRESS', 'RUNNING'].includes(t.status)).length : '—'}</strong></div>
      <div className={pendingCount ? 'metric-attention' : ''}><span className="metric-label">待我决定</span><strong>{decisionsQuery.isSuccess ? pendingCount : '—'}</strong></div>
      <div><span className="metric-label">等待处理</span><strong>{tasksQuery.isSuccess ? tasks.filter(t => ['BLOCKED', 'FAILED'].includes(t.status) || waiting(t)).length : '—'}</strong></div>
    </section>
    {!tasks.length && tasksQuery.isSuccess && <p className="record-help">还没有工单。请先生成计划，再选择要执行的任务。</p>}
    {(plan.error || executeReady.error) && <div className="inline-alert error" role="alert"><PlainError error={plan.error || executeReady.error} /></div>}
    {Boolean(executeReady.data?.errors?.length) && <div className="inline-alert warning" role="status">
      <p>有 {executeReady.data?.errors.length} 张工单返回错误。请先查看当前进度再重试。</p>
      <RecordDetails><pre>{JSON.stringify(executeReady.data?.errors, null, 2)}</pre></RecordDetails>
    </div>}
    <div className="briefing-grid">
      <section className="panel task-panel" aria-labelledby="task-heading">
        <div className="panel-heading"><h2 id="task-heading">项目工单</h2></div>
        <StatePanel loading={tasksQuery.isLoading} error={tasksQuery.error} empty={!tasks.length} onRetry={() => void tasksQuery.refetch()}>
          <div className="task-list">{tasks.map(task => <button key={task.task_id} className={`task-row ${selectedTask?.task_id === task.task_id ? 'selected' : ''}`} onClick={() => selectTask(task.task_id)} aria-pressed={selectedTask?.task_id === task.task_id}><span className="task-main"><strong>{task.title}</strong>{task.description && <small>{task.description}</small>}</span><span className="task-state">{taskStatus(task)}<small>{formatDate(task.updated_at || task.created_at)}</small></span><span className="row-arrow" aria-hidden="true">›</span></button>)}</div>
        </StatePanel>
      </section>
      <section className="panel inspector-panel" aria-labelledby="inspector-heading">
        <div className="panel-heading"><h2 id="inspector-heading">{selectedTask?.title || '工单详情'}</h2>{selectedTask && taskStatus(selectedTask)}</div>
        {selectedTask ? <TaskInspector key={selectedTask.task_id} task={selectedTask} project={project} prerequisite={prerequisite(selectedTask)} /> : <div className="state-panel"><strong>选择一张工单查看进度</strong></div>}
      </section>
    </div>
    {(localCodexContact(project?.metadata?.workflow_contact) || localCodexContact(selectedTask?.workflow_contact)) && <section className="record-extra" aria-label="项目联络">
      <RecordDetails label="联系项目团队">
        {localCodexContact(project?.metadata?.workflow_contact) && <p><a href={localCodexContact(project?.metadata?.workflow_contact)}>打开项目负责人对话</a></p>}
        {localCodexContact(selectedTask?.workflow_contact) && <p><a href={localCodexContact(selectedTask?.workflow_contact)}>联系当前工单执行人</a> · 变更需按原工单确认</p>}
      </RecordDetails>
    </section>}
    <section className="event-section" aria-labelledby="event-heading">
      <div className="section-heading"><div><h2 id="event-heading">项目动态</h2></div><span>{connection === 'live' ? '实时更新已连接' : connection === 'offline' ? '连接中断，正在重试' : '等待连接'} · {events.length} 条</span></div>
      {events.length > 0 && <RecordDetails label="查看最近更新"><ul className="record-events">{[...events].reverse().slice(0, 5).map(event => {
        const label = eventName(event.event_type);
        return <li key={event.event_id}><p>{label === event.event_type ? '项目状态更新' : label} · <time dateTime={event.created_at}>{formatDate(event.created_at)}</time></p>
          <RecordDetails><RecordFields fields={[[ '更新编号', event.event_id ], [ '记录类型', event.event_type ], [ '记录内容', actionText(event.payload.summary) || actionText(event.payload.message) ]]} /></RecordDetails>
        </li>;
      })}</ul></RecordDetails>}
    </section>
    <div className="record-extra"><RecordDetails label="查看项目编号和服务用量">
      {providerQuery.data && <p>已用 {providerQuery.data.real_requests ?? '未知'} 次请求（上限 {providerQuery.data.max_real_requests ?? '未知'} 次），已用 {providerQuery.data.total_tokens ?? '未知'} 个 Token（上限 {providerQuery.data.max_total_tokens ?? '未知'}）。</p>}
      {!providerQuery.data && <p>暂未获取服务用量。</p>}
      <RecordFields fields={[[ '项目编号', projectId ], [ '执行服务', providerQuery.data?.provider ], [ '模型', providerQuery.data?.model ]]} />
    </RecordDetails></div>
  </div>;
}

function TaskInspector({ task, project, prerequisite, readOnly = false }: {
  task: Task; project?: Project; prerequisite: ReturnType<typeof taskPrerequisite>; readOnly?: boolean;
}) {
  const queryClient = useQueryClient();
  const [selectedAttemptId, setSelectedAttemptId] = useState<string>();
  const [notice, setNotice] = useState('');
  // A task refresh may return new execution IDs after the previous list was
  // already refetched. Embedded records are current data, not a second cache.
  const ids = task.attempt_ids ?? [];
  const attemptsQuery = useQuery({
    queryKey: ['attempts', task.task_id, ids],
    queryFn: () => Promise.all(ids.map((id) => api<Attempt>(`/api/v1/attempts/${id}`))),
    enabled: !task.attempts,
  });
  const attempts = task.attempts ?? attemptsQuery.data ?? [];
  const historyReady = !!task.attempts || attemptsQuery.isSuccess;
  const attempt = attempts.find((item) => item.attempt_id === selectedAttemptId) || attempts.at(-1);
  const fileIds = attempt?.artifact_ids ?? [];
  const hasEvidence = Boolean(attempt?.evidence_ids?.length);
  const checkLinks = fileIds.length > 1 && hasEvidence && attempt?.status === 'COMPLETED' && attempt.provider !== 'host';
  const files = useQuery({
    queryKey: ['artifacts', task.project_id],
    queryFn: () => api<Artifact[] | { items: Artifact[] }>(`/api/v1/projects/${task.project_id}/artifacts`),
    enabled: checkLinks,
  });
  // The newest file may already be checked. Only use links for this execution.
  const linked = asList(files.data).filter(file => file.attempt_id === attempt?.attempt_id && fileIds.includes(file.artifact_id));
  const records = new Set(linked.flatMap(file => file.evidence_ids ?? []));
  const linksReady = !checkLinks || (files.isSuccess && !files.isFetching
    && new Set(linked.map(file => file.artifact_id)).size === fileIds.length && linked.length === fileIds.length
    && linked.every(file => Array.isArray(file.evidence_ids))
    && records.size === attempt.evidence_ids?.length && attempt.evidence_ids.every(id => records.has(id)));
  const missing = new Set(linked.filter(file => !file.evidence_ids?.length).map(file => file.artifact_id));
  const unchecked = !hasEvidence ? fileIds.at(-1)
    : checkLinks && linksReady ? fileIds.filter(id => missing.has(id)).at(-1) : undefined;
  const refresh = async () => {
    await Promise.all([
      queryClient.invalidateQueries({ queryKey: ['attempts', task.task_id] }),
      queryClient.invalidateQueries({ queryKey: ['tasks', task.project_id] }),
      queryClient.invalidateQueries({ queryKey: ['artifacts', task.project_id] }),
      queryClient.invalidateQueries({ queryKey: ['decisions', task.project_id] }),
      queryClient.invalidateQueries({ queryKey: ['provider'] }),
    ]);
  };
  const execute = useMutation({
    mutationFn: (provider: 'fake' | 'kimi') => api<Attempt>(`/api/v1/tasks/${task.task_id}/attempts`, { method: 'POST', body: JSON.stringify({ provider }) }),
    onSuccess: async (result) => { setNotice(result.provider === 'fake' ? '模拟结果已保存。模拟执行不会调用 Kimi。' : '已收到 Kimi 执行记录，请查看当前状态和交付物。'); await refresh(); },
  });
  const evidence = useMutation({
    mutationFn: () => api(`/api/v1/attempts/${attempt?.attempt_id}/evidence`, { method: 'POST', body: JSON.stringify({ artifact_id: unchecked, statement: '本地服务已核对 Artifact SHA-256 与来源 Attempt；未经人工抽验。' }) }),
    onSuccess: async () => { setNotice('当前文件的校验记录已保存。'); await refresh(); },
  });
  const review = useMutation({
    mutationFn: () => api(`/api/v1/attempts/${attempt?.attempt_id}/reviews/auto`, { method: 'POST', body: '{}' }),
    onSuccess: () => { setNotice('Kimi 复核记录已保存，未经人工抽验。'); },
    onSettled: refresh,
  });
  const repair = useMutation({
    mutationFn: () => api(`/api/v1/attempts/${attempt?.attempt_id}/repair`, { method: 'POST', body: '{}' }),
    onSuccess: async () => { setNotice('只读回执修复已结束；未重跑业务动作。'); await refresh(); },
  });
  const suspend = useMutation({
    mutationFn: () => api<Decision>('/api/v1/decisions', { method: 'POST', body: JSON.stringify({
      project_id: task.project_id, attempt_id: attempt?.attempt_id,
      requested_action: { title: `恢复：${task.title}`, reason: '任务等待明确批准后恢复同一会话。', capability: 'provider.resume', resource_path: `project/${task.project_id}`, contract_version: '1.0', params: { answer: 'continue' } },
    }) }),
    onSuccess: async () => { setNotice('审批请求已创建，请到待我决定页处理。'); await refresh(); },
  });
  const busy = execute.isPending || evidence.isPending || review.isPending || repair.isPending || suspend.isPending;
  const errors = [execute.error, evidence.error, review.error, repair.error, suspend.error].filter(Boolean);
  const repairNeeded = attempt?.receipt_status === 'INVALID' || attempt?.receipt_status === 'QUARANTINED';
  const repairCount = attempt?.receipt_repair_round ?? 0;
  const hasRuns = Boolean(attempts.length || task.attempt_ids?.length);
  const projectParam = new URLSearchParams({ project: task.project_id });
  // An existing host work order remains team-managed even when viewing an older attempt.
  const teamManaged = project?.metadata?.execution_mode === 'host' || attempts.some(item => item.provider === 'host');
  const paused = project?.status === 'PAUSED';
  const canRun = !readOnly && project && !paused && !teamManaged && prerequisite === 'ready' && historyReady && !['DONE', 'CANCELLED', 'BLOCKED'].includes(task.status);
  const nextStep = () => {
    if (task.status === 'CANCELLED') return '工单已取消，当前没有需要你执行的操作。';
    if (task.status === 'DONE') return '工单已记为完成。可到交付页查看文件和核对结果。';
    if (paused) return '项目已暂停。请联系项目负责人确认何时恢复。';
    if (!project || !historyReady) return '请先核实项目和执行记录，再决定下一步。';
    const latest = attempts.at(-1);
    if (teamManaged && latest?.status === 'RUNNING') return '团队已接单。请在原工作对话中查看执行进展。';
    if (teamManaged && latest?.status === 'SUBMITTED' && !latest.review_id) return '成果已提交。请在原工作对话中跟进复核结果。';
    const contact = teamManaged ? '请回到原工作对话联系项目负责人' : '请联系项目负责人';
    if (prerequisite === 'cancelled') return `前置工单已取消，${contact}调整计划。`;
    if (prerequisite === 'missing') return `找不到前置工单，${contact}核对。`;
    if (prerequisite === 'waiting') return teamManaged
      ? '等前置工单全部完成后，请回到原工作对话跟进接单。'
      : '等前置工单全部完成后，就可以执行这张工单。';
    if (teamManaged) {
      if (task.status === 'BLOCKED') return '工单暂时无法推进。请在原工作对话中核对原因。';
      return latest ? '请在原工作对话中核对最新记录。如需修改，由团队重新接单。' : '请回到原工作对话，等待团队接单。';
    }
    if (task.status === 'BLOCKED') return attempt?.status === 'SUSPENDED'
      ? '执行已暂停，等你处理审批请求后才能继续。'
      : '工单暂时无法推进。请查看前置工单或联系项目负责人。';
    if (attempt?.status === 'COMPLETED') {
      if (repairNeeded) return repairCount >= 2 ? '已用完两次记录修复机会，请核对原始失败原因。' : '本次执行记录未通过校验。可先修复记录，修复不会重跑工单。';
      if (attempt.review_id) return '本次已有复核记录。请在交付页确认结果与人工验收情况。';
      if (!linksReady) return files.isFetching ? '正在核对每份文件的校验记录。' : '文件和校验记录尚未对应，请重新核对后再继续。';
      if (hasEvidence && unchecked) return `还有 ${missing.size} 份文件没有校验记录。请逐份补齐，再发起复核。`;
      if (hasEvidence && fileIds.length > 1) return '本次执行的所有文件都有校验记录。你可以发起单独的 Kimi 复核。';
      if (hasEvidence) return '本次文件已有校验记录。你可以发起单独的 Kimi 复核。';
      return unchecked ? '本次执行已生成文件。请先校验文件，再发起复核。' : '本次执行没有可校验的文件。请先查看执行记录。';
    }
    if (attempt?.status === 'FAILED') return '上次执行失败。请核对记录，再决定是否重试。';
    if (attempt?.status === 'RUNNING') return '本次执行仍在进行，完成后回这里查看结果。';
    return '你可以先模拟执行，或确认调用 Kimi 来完成工单。';
  };
  return <div className="task-inspector">
    {task.description && <p className="record-intro">{task.description}</p>}
    <section className="record-next" aria-label="接下来做什么">
      <h3>接下来做什么</h3>
      <p>{nextStep()}</p>
      {task.status === 'BLOCKED' && attempt?.status === 'SUSPENDED' && <NavLink to={`/decisions?${projectParam}`}>去待我决定</NavLink>}
      {task.status === 'DONE' && fileIds.length > 0 && <NavLink to={`/delivery?${projectParam}`}>查看交付</NavLink>}
    </section>
    {task.status === 'UNVERIFIED' && <div className="inline-alert warning">结果尚未验证。</div>}
    <section aria-label="本次执行" className="record-run">
      {!historyReady ? <StatePanel loading={attemptsQuery.isPending} error={attemptsQuery.error} onRetry={() => void attemptsQuery.refetch()} /> : attempt && <>
        <div className="record-run-heading">
          <h3>第 {attempt.execution_round_seq} 次执行</h3>
          <Status value={attempt.status} label={attempt.status === 'COMPLETED' ? '执行已结束' : undefined} />
        </div>
        <p>{executionSource(attempt.provider)}</p>
        <p>已记录 {attempts.length} 条执行记录 · {attempt.artifact_ids?.length ?? 0} 份交付文件 · {attempt.evidence_ids?.length ?? 0} 条文件校验记录</p>
      </>}
      {Boolean(attempt?.validation_errors?.length) && <div className="inline-alert warning">本次执行记录未通过校验。原因见技术详情。</div>}
      {!readOnly && attempt?.status === 'COMPLETED' && !teamManaged && <div className="verification-actions" aria-label="文件核对与复核">
        {repairNeeded ? <ConfirmKimi key={attempt.attempt_id} label={`修复执行记录（已用 ${repairCount} 次，共 2 次）`} impact="会将上次输出和校验问题发送给 Kimi 修复记录，原工单不会重跑。" disabled={busy || repairCount >= 2} pending={repair.isPending} run={() => repair.mutate()} /> : <>
          {!linksReady && !files.isFetching && <button className="button secondary" disabled={busy} onClick={() => void refresh()}>重新核对文件记录</button>}
          {unchecked && <button className="button secondary" disabled={busy} onClick={() => evidence.mutate()}>
            {hasEvidence ? (unchecked === fileIds.at(-1) ? '补齐最新文件的校验记录' : '补齐较早文件的校验记录') : '校验并附证据'}
          </button>}
          <ConfirmKimi key={attempt.attempt_id} label="请 Kimi 复核" impact="文件内容会发送给 Kimi 检查。复核由 AI 完成，仍需人工验收。" disabled={busy || !hasEvidence || !linksReady || Boolean(unchecked) || Boolean(attempt.review_id)} pending={review.isPending} run={() => review.mutate()} />
        </>}
      </div>}
    </section>
    {canRun && <div className="execution-actions" aria-label="任务执行">
      <p className="record-help">模拟执行仅用于熟悉流程，不调用 Kimi。真实执行需要另行确认。</p>
      <button className="button secondary" disabled={busy} onClick={() => execute.mutate('fake')}>{hasRuns ? '再次模拟执行' : '模拟执行'}</button>
      <ConfirmKimi label={hasRuns ? '用 Kimi 重新执行' : 'Kimi 真实执行'} impact={'工单内容会发送给 Kimi 执行。' + kimiTaskScope} disabled={busy} pending={execute.isPending} run={() => execute.mutate('kimi')} />
    </div>}
    {errors.map((error, index) => <div className="inline-alert error" role="alert" key={index}><PlainError error={error} /></div>)}
    {notice && <p className="record-help" role="status">{notice}</p>}
    {attempts.length > 1 && <RecordDetails label="查看以往执行">
      <ol className="attempt-list">{attempts.map(item => <li key={item.attempt_id}>
        <button className={item.attempt_id === attempt?.attempt_id ? 'selected' : ''} aria-pressed={item.attempt_id === attempt?.attempt_id} onClick={() => { setSelectedAttemptId(item.attempt_id); setNotice(''); }}>
          <span className="timeline-marker" aria-hidden="true" /><span><strong>第 {item.execution_round_seq} 次执行</strong><small>{executionSource(item.provider)} · {formatDate(item.updated_at || item.created_at)}</small></span><Status value={item.status} label={item.status === 'COMPLETED' ? '执行已结束' : undefined} />
        </button>
      </li>)}</ol>
    </RecordDetails>}
    {!readOnly && attempt?.status === 'COMPLETED' && !repairNeeded && !attempt.suspension_id && <RecordDetails label="其他操作">
      <p>发出审批请求后，本次执行会暂停，直到有权批准的人处理。</p>
      <button className="button secondary" disabled={busy} onClick={() => suspend.mutate()}>暂停并请求审批</button>
    </RecordDetails>}
    <RecordDetails>
      <RecordFields fields={[
        ['工单编号', task.task_id], ['前置工单编号', task.dependencies?.join(' · ')],
        ['执行编号', attempt?.attempt_id], ['执行服务', attempt?.provider], ['模型', attempt?.model],
        ['会话编号', attempt?.session_id], ['执行记录编号', attempt?.receipt_id], ['记录校验状态', attempt?.receipt_status],
        ['文件编号', attempt?.artifact_ids?.join(' · ')], ['文件校验记录编号', attempt?.evidence_ids?.join(' · ')], ['复核编号', attempt?.review_id],
        ['记录校验失败原因', attempt?.validation_errors?.join('\n')],
      ]} />
    </RecordDetails>
  </div>;
}

function DecisionsPage({ projectId, focus }: { projectId: string; focus?: Focus }) {
  const online=useOnline();
  const queryClient = useQueryClient();
  const [selectedId, setSelectedId] = useState<string>();
  const [notice, setNotice] = useState('');
  const decisionsQuery = useQuery({ queryKey: ['decisions', projectId], queryFn: () => api<Decision[] | { items: Decision[] }>(`/api/v1/decisions?project_id=${projectId}`), refetchOnMount: focus ? 'always' : true, enabled: Boolean(projectId) });
  const decisions = asList(decisionsQuery.data).filter(decision => decision.project_id === projectId);
  const pending = decisions.filter(decision => pendingDecision(decision, projectId));
  const pendingIds = new Set(pending.map(decision => decision.decision_id));
  const history = decisions.filter(decision => !pendingIds.has(decision.decision_id));
  const selected = focus ? pending.find(decision => decision.decision_id === focus.id)
    : decisions.find(decision => decision.decision_id === selectedId) || pending[0] || history[0];
  const action = useMutation({
    mutationFn: ({ id, operation }: { id: string; operation: 'approve' | 'reject' }) => api<Decision>(`/api/v1/decisions/${id}/${operation}`, { method: 'POST', body: JSON.stringify({}) }),
    onSuccess: async (result) => { setNotice(`服务端已确认：${statusLabels[result.status] || result.status}`); await queryClient.invalidateQueries({ queryKey: ['decisions', projectId] }); },
  });
  if (focus && (focus.kind!=='decision' || focus.project!==projectId || !online || !decisionsQuery.isFetchedAfterMount || decisionsQuery.error || !selected || !pendingDecision(selected,projectId))) return <Unavailable />;
  const isPending = selected && pendingDecision(selected, projectId);
  const selectedStatus = selected && decisionStatus(selected);
  const row = (decision: Decision) => <button key={decision.decision_id} className={`decision-row ${selected?.decision_id === decision.decision_id ? 'selected' : ''}`} onClick={() => setSelectedId(decision.decision_id)} aria-pressed={selected?.decision_id === decision.decision_id}>
    <span className="decision-symbol" aria-hidden="true">◇</span><span><strong>{decisionTitle(decision)}</strong><small>{formatDate(decision.created_at)}</small></span><Status value={decisionStatus(decision)} />
  </button>;
  return <div className="page decisions-page task-reading">
    <PageHeading title="待我决定" description="这里列出需要你批准或拒绝的请求。先看为什么需要你、批准会发生什么，再决定。" />
    <div className="decision-layout">
      <section className="panel decision-list-panel" aria-labelledby="decision-list-heading">
        <div className="panel-heading"><h2 id="decision-list-heading">审批请求</h2></div>
        <StatePanel loading={decisionsQuery.isLoading} error={decisionsQuery.error} onRetry={() => void decisionsQuery.refetch()}>
          <div className="decision-list">
            {focus && selected ? row(selected) : pending.map(row)}
            {!focus && !pending.length && <p className="record-help">没有待处理决策</p>}
            {!focus && history.length > 0 && <RecordDetails label={`查看已处理请求（${history.length} 条）`}>{history.map(row)}</RecordDetails>}
          </div>
        </StatePanel>
      </section>
      <section className="panel decision-detail" aria-labelledby="decision-detail-heading">
        {selected ? <><div className="panel-heading"><h2 id="decision-detail-heading">{decisionTitle(selected)}</h2><Status value={selectedStatus} /></div>
          <div className="decision-reason">
            <h3>为什么需要你</h3>
            <p>{actionText(selected.reason) || actionText(selected.requested_action.reason) || actionText(selected.requested_action.description) || '发起人未说明原因。请先核对请求范围。'}</p>
            <h3>批准会发生什么</h3>
            <DecisionImpact decision={selected} />
            {actionText(selected.consequences) && <p>{actionText(selected.consequences)}</p>}
            {selected.expires_at && <p>处理期限 {formatDate(selected.expires_at)}</p>}
          </div>
          {selected.evidence_refs?.length ? <p className="record-help">已附 {selected.evidence_refs.length} 条相关记录，可在技术详情中核对。</p> : <div className="inline-alert neutral">尚未附核对记录。你可以先向发起人了解依据。</div>}
          {isPending ? <div className="decision-actions">
            <p>批准只授予本次请求中的权限。拒绝则不会授权本次动作。</p>
            <div><button className="button secondary danger" disabled={action.isPending} onClick={() => action.mutate({ id: selected.decision_id, operation: 'reject' })}>拒绝</button>
              <button className="button primary" disabled={action.isPending} onClick={() => action.mutate({ id: selected.decision_id, operation: 'approve' })}>{action.isPending ? '提交中…' : approvalLabel(selected)}</button>
            </div>
          </div> : <div className="inline-alert neutral">此决策已处理（{statusLabels[selectedStatus || ''] || '待核对'}），当前为只读状态。</div>}
          {action.error && <div className="inline-alert error" role="alert"><PlainError error={action.error} /><button className="text-button" onClick={() => void decisionsQuery.refetch()}>刷新当前状态</button></div>}
          <RecordDetails key={selected.decision_id}>
            <RecordFields fields={[[ '请求编号', selected.decision_id ], [ '关联执行编号', selected.attempt_id ], [ '请求时间', selected.created_at ], [ '处理期限', selected.expires_at ], [ '相关记录编号', selected.evidence_refs?.join(' · ') ]]} />
            <h3>请求的权限和参数</h3><pre>{JSON.stringify(selected.requested_action, null, 2)}</pre>
            {selected.consequences != null && !actionText(selected.consequences) && <><h3>发起人记录的影响</h3><pre>{JSON.stringify(selected.consequences, null, 2)}</pre></>}
          </RecordDetails>
        </> : <div className="state-panel"><strong id="decision-detail-heading">请求详情</strong><p>选择一条请求，查看原因和批准范围。</p></div>}
      </section>
    </div>
    <div className="sr-only" aria-live="polite">{notice}</div>
  </div>;
}

function actionText(value: unknown) {
  return typeof value === 'string' ? value.trim() : '';
}

function decisionStatus(decision: Decision) {
  return decision.status === 'PENDING' && !pendingDecision(decision, decision.project_id) ? 'EXPIRED' : decision.status;
}

function decisionTitle(decision: Decision) {
  return actionText(decision.requested_action.title) || actionText(decision.requested_action.summary)
    || (decision.attempt_id ? '恢复暂停的执行' : `${statusLabels[decision.decision_type] || '审批'}请求`);
}

function approvalLabel(decision: Decision) {
  const resume = Boolean(decision.attempt_id);
  if (decision.decision_type === 'REASSIGN') return resume ? '批准改派并恢复' : '批准改派';
  if (decision.decision_type === 'TERMINATE') return resume ? '批准终止并恢复执行' : '批准终止项目';
  if (decision.decision_type === 'SCALE_DOWN') return resume ? '批准撤销职责并恢复' : '批准撤销职责';
  return resume ? '批准并恢复' : '批准请求';
}

const grantNames = new Map([
  ['provider.resume', '恢复执行'], ['files.read', '读取文件'], ['files.write', '写入文件'],
]);

function DecisionImpact({ decision }: { decision: Decision }) {
  const action = decision.requested_action;
  const kind = decision.decision_type;
  const capability = actionText(action.capability ?? 'provider.resume');
  const scope = actionText(action.resource_path ?? 'project/' + decision.project_id);
  const params = action.params && typeof action.params === 'object' ? Object.entries(action.params) : [];
  return <>
    {kind === 'REASSIGN' && <p>会更换这项职责的负责人。</p>}
    {kind === 'SCALE_DOWN' && <p>会撤销以下职责和相关授权。</p>}
    {kind === 'TERMINATE' && <p>会取消项目和其中尚未完成的工单。</p>}
    {decision.attempt_id && <p>批准后会尝试继续这次执行。若使用 Kimi，会消耗账号用量并可能产生费用。{kimiTaskScope}</p>}
    <dl className="record-fields decision-scope">
      {(kind === 'REASSIGN' || kind === 'SCALE_DOWN') && <div><dt>涉及职责</dt><dd>{actionText(action.node_id) || '未指定'}</dd></div>}
      {kind === 'REASSIGN' && <div><dt>新负责人</dt><dd>{actionText(action.new_owner) || '未指定'}</dd></div>}
      <div><dt>授予权限</dt><dd>{grantNames.get(capability) || capability || '待核对'}</dd></div>
      <div><dt>生效范围</dt><dd>{scope === 'project/' + decision.project_id ? '本项目' : scope || '待核对'}</dd></div>
      <div><dt>授权时长</dt><dd>批准后 1 小时</dd></div>
      {params.map(([name, value]) => <div key={name}><dt>{name === 'format' ? '格式' : name}</dt>
        <dd>{typeof value === 'string' ? value : JSON.stringify(value)}</dd></div>)}
    </dl>
  </>;
}

function DeliveryPage({ projectId, focus, engineering }: { projectId: string; focus?: Focus; engineering?:boolean }) {
  const online=useOnline();
  const [selectedId, setSelectedId] = useState<string>();
  const [notice, setNotice] = useState('');
  const artifactsQuery = useQuery({ queryKey: ['artifacts', projectId], queryFn: () => api<Artifact[] | { items: Artifact[] }>(`/api/v1/projects/${projectId}/artifacts`), refetchOnMount: focus ? 'always' : true, enabled: Boolean(projectId) });
  const artifacts = asList(artifactsQuery.data);
  const hasRevisions = !focus && artifacts.some(file => file.supersedes || file.logical_artifact_id);
  const scope = useQuery({
    queryKey: ['directory-asset-scope', projectId],
    queryFn: () => api<Draft>(`/api/v1/workbench/projects/${encodeURIComponent(projectId)}`, {cache:'no-store'}),
    staleTime: 0, refetchOnMount: 'always', refetchInterval: focus ? 5000 : false, retry: false,
    enabled: !!engineering && (!!focus || hasRevisions),
  });
  const tasksQuery = useTasks(projectId, (!focus || !engineering) && artifacts.length > 0, hasRevisions && engineering === false);
  const tasks = asList(tasksQuery.data);
  const fresh = online && artifactsQuery.isFetchedAfterMount && !artifactsQuery.error;
  const revisions = hasRevisions ? deliveryRevisions(artifacts, projectId,
    fresh && engineering && scope.isFetchedAfterMount && !scope.error ? scope.data : undefined,
    fresh && engineering === false && tasksQuery.isFetchedAfterMount && !tasksQuery.error ? tasks : undefined,
  ) : undefined;
  const orderFor = (artifact: Artifact) => sourceTask(tasks, projectId, artifact.attempt_id);
  const initial = artifacts[0];
  const selected = focus ? artifacts.find(a => a.artifact_id === focus.id)
    : artifacts.find(item => item.artifact_id === selectedId) ?? revisions?.get(initial?.artifact_id)?.latest ?? initial;
  const revision = selected && revisions?.get(selected.artifact_id);
  const historical = revision && revision.latest !== selected;
  const selectedOrder = selected && orderFor(selected);
  const selectedTitle = selectedOrder?.title;
  type DownloadState = 'pending' | 'changed' | 'missing' | 'failed';
  const [downloads, setDownloads] = useState<ReadonlyMap<string, DownloadState>>(() => new Map());
  const downloadState = selected && downloads.get(selected.artifact_id);
  const downloading = downloadState === 'pending';
  async function downloadFile(file: Artifact) {
    function mark(state?: DownloadState) {
      setDownloads(previous => {
        const next = new Map(previous);
        if (state) next.set(file.artifact_id, state);
        else next.delete(file.artifact_id);
        return next;
      });
    }
    mark('pending');
    try {
      const response = await fetch(`/api/v1/artifacts/${encodeURIComponent(file.artifact_id)}/download`, {
        cache: 'no-store', mode: 'same-origin', redirect: 'error',
      });
      if (response.status !== 200 || !response.headers.get('content-disposition')?.startsWith('attachment')) {
        mark(response.status === 409 ? 'changed' : response.status === 404 ? 'missing' : 'failed');
        return;
      }
      const url = URL.createObjectURL(await response.blob());
      try {
        const link = document.createElement('a');
        link.href = url;
        link.download = file.name;
        link.click();
      } finally {
        URL.revokeObjectURL(url);
      }
      mark();
    } catch {
      mark('failed');
    }
  }
  const exportAudit = useMutation({
    mutationFn: () => api<unknown>(`/api/v1/projects/${projectId}/audit/export`),
    onSuccess: (data) => {
      const url = URL.createObjectURL(new Blob([JSON.stringify(data, null, 2)], { type: 'application/json' }));
      const link = document.createElement('a');
      link.href = url;
      link.download = `ceo-agent-audit-${projectId}.json`;
      link.click();
      URL.revokeObjectURL(url);
      setNotice('审计包已由服务端导出并下载。');
    },
  });
  if (focus && (focus.kind!=='asset' || focus.project!==projectId || (engineering && (!scope.data || scope.error || !scope.isFetchedAfterMount || !validDirectoryFocus(scope.data,focus))) || !online || !artifactsQuery.isFetchedAfterMount || artifactsQuery.error || !selected)) return <Unavailable />;
  if (focus && engineering && scope.data && selected) {
    const proof=assetProof(scope.data, selected.artifact_id, selected.attempt_id);
    if (!proof) return <Unavailable />;
    const order = scope.data.board?.orders.find(item => item.task_id === proof.task && item.attempt_id === proof.attempt);
    return <div className="page delivery-page task-reading"><section className="panel record-delivery-receipt" aria-label="本轮交付回执">
      <h1>{order?.title || '工单交付'}</h1>
      <p>已核对本轮的提交记录。{proof.reviewed ? '已找到单独的复核记录。' : '还需要核对单独的复核记录。'}</p>
      <p>用户验收仍需单独确认。</p>
      <NavLink className="button primary" to={'/briefing?'+new URLSearchParams({project:projectId})}>查看项目简报</NavLink>
      <RecordDetails label="查看核对记录">
        <RecordFields fields={[[ '项目编号', projectId ], [ '工单编号', proof.task ], [ '来源执行编号', proof.attempt ], [ '复核编号', proof.reviewed ? order?.review_id : undefined ]]} />
        <ArtifactFields artifact={selected} />
      </RecordDetails>
    </section></div>;
  }
  if (hasRevisions && !selectedId && online && scope.isLoading) return <p role="status">正在核对交付版本…</p>;
  return <div className="page delivery-page task-reading">
    <PageHeading title="可信交付" description="按工单找到交付文件，查看哪些已经核对、哪些还需要验收。" />
    <div className="delivery-layout">
      <section className="panel artifact-panel" aria-labelledby="artifact-heading">
        <div className="panel-heading"><h2 id="artifact-heading">交付文件</h2></div>
        <StatePanel loading={artifactsQuery.isLoading} error={artifactsQuery.error} empty={!artifacts.length} onRetry={() => void artifactsQuery.refetch()}>
          <div className="artifact-list">{(focus && selected ? [selected] : artifacts).map((artifact, index) => {
            const title = orderFor(artifact)?.title;
            const relation = revisions?.get(artifact.artifact_id);
            const label = relation && (relation.latest !== artifact ? '历史版本' : relation.pending ? '修订待复核' : '本轮修订');
            return <button key={artifact.artifact_id} className={`artifact-row ${selected?.artifact_id === artifact.artifact_id ? 'selected' : ''}`} onClick={() => setSelectedId(artifact.artifact_id)} aria-pressed={selected?.artifact_id === artifact.artifact_id}>
              <span className="file-icon" aria-hidden="true">{fileExtension(artifact.name)}</span>
              <span><strong>{title || '工单来源待核对'}</strong><small>{label ? label + " · " : !focus && artifacts.length > 1 && `第 ${index + 1} 份 · `}版本 {artifact.version} · {formatDate(artifact.created_at)}</small></span>
              <ArtifactStatus artifact={artifact} />
            </button>;
          })}</div>
        </StatePanel>
      </section>
      <section className="panel artifact-detail" aria-labelledby="artifact-detail-heading">
        {selected ? <><div className="panel-heading"><h2 id="artifact-detail-heading">{selectedTitle || '工单交付'}</h2><ArtifactStatus artifact={selected} /></div>
          {revision === null && <p className="record-help">{didNotPass(selected)
            ? '这份修订未通过复核，保留在这里供你对照。'
            : '版本关系待核对。请先确认需要哪一版，再下载。'}</p>}
          {revision && (historical ? <p className="record-help">这是历史版本。版本 {revision.latest.version}
            {revision.pending ? ' 正在等待复核。' : ' 是本轮修订。'}{' '}
            <button className="text-button" onClick={() => setSelectedId(revision.latest.artifact_id)}>查看版本 {revision.latest.version}</button>
          </p> : <p className="record-help">这份文件修订自版本 {revision.previous.version}。
            {revision.pending ? '新版本尚未完成复核。' : '本轮复核已完成，用户验收需另行确认。'}</p>)}
          <div className="artifact-identity">
            <div><strong>{selectedTitle ? '工单交付文件' : tasksQuery.isFetching ? '正在核对所属工单' : '所属工单尚待核对'}</strong><p>版本 {selected.version} · 访问范围 {artifactAccess[selected.access_scope] || '待核对'}</p></div>
            <a className={historical || revision === null ? 'button secondary' : 'button primary'}
              aria-disabled={downloading} aria-busy={downloading}
              onClick={event => {
                if (event.button || event.metaKey || event.ctrlKey || event.altKey || event.shiftKey) return;
                event.preventDefault();
                if (!downloading) void downloadFile(selected);
              }}
              href={`/api/v1/artifacts/${encodeURIComponent(selected.artifact_id)}/download`} download>
              {downloading ? '正在核对文件…' : historical ? '下载历史版本' : revision === null ? '下载所选版本' : '下载交付物'}<span aria-hidden="true">↓</span></a>
          </div>
          {downloadState && !downloading && <p className="inline-alert error" role="alert">
            {downloadState === 'changed'
              ? '这份原件与提交时不一致，已停止下载。请联系负责人恢复原件，或提交新版本重新复核。'
              : downloadState === 'missing'
                ? '找不到这份原件。请确认版本，或联系负责人恢复文件。'
                : '未能下载这份文件。请检查本地服务和文件状态后重试。'}
          </p>}
          <section className="record-review" aria-label="核对结果">
            <h3>核对结果</h3>
            <p>{selected.evidence_ids?.length ? `这份文件有 ${selected.evidence_ids.length} 条校验记录。` : '这份文件暂未关联校验记录。'}</p>
            <p>{artifactReviewSummary(selected)}</p>
          </section>
          <RecordDetails key={selected.artifact_id} label="查看核对记录">
            <ArtifactFields artifact={selected} />
            <RecordFields fields={[[ '工单编号', selectedOrder?.task_id ], [ '来源执行编号', selected.attempt_id ]]} />
          </RecordDetails>
        </> : <div className="state-panel"><strong id="artifact-detail-heading">暂无交付文件</strong><p>工单生成文件后，可以在这里下载和核对。</p></div>}
      </section>
    </div>
    {projectId && <div className="record-extra"><RecordDetails label="查看项目完整记录">
      <p>导出本项目的原始记录，供离线核对。</p>
      <button className="button secondary" disabled={exportAudit.isPending} onClick={() => exportAudit.mutate()}>{exportAudit.isPending ? '正在导出…' : '导出审计包'}</button>
      {exportAudit.error && <div className="inline-alert error" role="alert"><PlainError error={exportAudit.error} message="项目记录未能导出。" /></div>}
    </RecordDetails></div>}
    <div className="sr-only" aria-live="polite">{notice}</div>
  </div>;
}

const artifactAccess: Record<string, string> = { PUBLIC: '公开', PROJECT: '仅本项目', PRIVATE: '私有' };

function ArtifactStatus({ artifact }: { artifact: Artifact }) {
  if (didNotPass(artifact)) return <Status value="REJECTED" label="复核未通过" />;
  const status = artifact.review_status === 'PENDING' ? 'UNVERIFIED' : artifact.review_status;
  const labels: Record<string, string> = { AI_REVIEWED: 'AI 已复核', APPROVED: '已有批准记录' };
  return <Status value={status} label={status && labels[status]} />;
}

function artifactReviewSummary(artifact: Artifact) {
  if (didNotPass(artifact)) return '这份文件复核未通过。请查看其他版本的复核结果。';
  const status = artifact.review_status;
  if (status === 'AI_REVIEWED') return 'AI 已复核，未经人工抽验。';
  if (status === 'APPROVED') return '关联执行已有批准记录。请按本工单要求确认人工验收情况。';
  return '暂未确认复核结果，交付仍待验证。';
}

function ArtifactFields({ artifact }: { artifact: Artifact }) {
  return <>
    <RecordFields fields={[[ '文件名', artifact.name ], [ '文件编号', artifact.artifact_id ], [ '文件类型', artifact.content_type ], [ '访问范围', artifact.access_scope ]]} />
    <div className="hash-block"><span>文件校验值（SHA-256）</span><code>{artifact.sha256 || '未记录'}</code></div>
    <RecordFields fields={[[ '校验记录编号', artifact.evidence_ids?.join(' · ') ], [ '复核状态原始值', artifact.review_status ], [ '复核人类型', artifact.reviewer_type ]]} />
  </>;
}

function fileExtension(name: string) { return name.includes('.') ? name.split('.').pop()?.slice(0, 4).toUpperCase() || 'FILE' : 'FILE'; }

function EmptyProject() {
  const navigate = useNavigate();
  return <div className="empty-project"><h1>先从一个目标开始</h1><p>还没有项目。你可以先在对话中告诉项目负责人想完成什么。</p><button className="button primary" onClick={() => navigate('/chat')}>描述你的目标<span aria-hidden="true">↗</span></button></div>;
}

export default function App() {
  const { pathname, search } = useLocation();
  if (pathname === '/' || pathname === '/workspace/office') {const project=new URLSearchParams(search).get('project');return <Navigate replace to={displayPath+(project?'?'+new URLSearchParams({project}):'')}/>;}
  if (pathname === displayPath) return <WarroomShell><Suspense fallback={<main role="status">正在打开作战大屏…</main>}><Display /></Suspense></WarroomShell>;
  return <WarroomShell><Console /></WarroomShell>;
}

function engineeringProject(meta: Project['metadata']) {
  if (!meta || typeof meta!=='object' || Array.isArray(meta)) return undefined;
  if (!Object.prototype.hasOwnProperty.call(meta,'engineering')) return false;
  return meta.engineering && typeof meta.engineering==='object' && !Array.isArray(meta.engineering) ? true : undefined;
}

function DirectoryTask({ project, label, focus }: { project: Project; label: string; focus: Focus }) {
  const id = project.project_id;
  const query = useQuery({ ...ordinaryReadOptions, queryKey: ['directory-ordinary-tasks', id, focus.round],
    queryFn: ({ signal }) => readOrdinaryTasks(id, signal),
  });
  if (query.isError) return <>
    <DirectoryReadError name="原工单" query={query} />
    <Link to={directoryPath}>返回跨项目目录</Link>
  </>;
  if (query.fetchStatus !== 'idle' || !query.isFetchedAfterMount || !query.data) return <p role="status">正在核对原工单…</p>;
  const task = query.data.find(task => task.task_id === focus.id && openOrdinaryTask(task));
  if (!task) return <Unavailable />;
  const states = new Map(query.data.map(record => [record.task_id, record.status]));
  const contact = localCodexContact(task.workflow_contact) || localCodexContact(project.metadata?.workflow_contact);
  return <section className="page task-reading" aria-label="目录原工单">
    <PageHeading title={task.title} description={label} />
    <p>只读工单 <Status value={task.status} /></p>
    <TaskInspector task={task} project={project} prerequisite={taskPrerequisite(task, states)} readOnly />
    {contact && <p><a href={contact}>打开原工作对话</a></p>}
    <Link to={directoryPath}>返回跨项目目录</Link>
  </section>;
}

// A directory URL identifies a requested object, never its authority or project type.
function DirectoryDestination({focus, surface}: {focus:Focus; surface:'decision'|'delivery'|'organization'|'briefing'}) {
  const registry=useProjects(true);
  const online=useOnline();
  const ordinaryDestination = surface === 'organization' || surface === 'briefing';
  if (!online || !focus.project || !focus.id) return <Unavailable />;
  if (registry.isError) return ordinaryDestination ? <>
    <DirectoryReadError name="原项目" query={registry} />
    <Link to={directoryPath}>返回跨项目目录</Link>
  </> : <Unavailable />;
  if (!registry.isSuccess || !registry.isFetchedAfterMount || (ordinaryDestination && registry.fetchStatus !== 'idle')) {
    return <p role="status">正在核对原项目与入口类型，请稍候。</p>;
  }
  const rows=registry.data.filter(p=>p.project_id===focus.project);
  if (rows.length!==1) return <Unavailable />;
  const project=rows[0], meta=project.metadata;
  if (ordinaryDestination) {
    const kind = surface === 'organization' ? 'node' : 'task';
    if (focus.kind !== kind || focus.round !== ordinaryRound(project)) return <Unavailable />;
    return surface === 'organization' ? <WorkspacePage directoryFocus={focus} />
      : <DirectoryTask project={project} label={projectLabels(registry.data).get(project.project_id) ?? project.title} focus={focus} />;
  }
  // Real ordinary project records have a metadata object without the engineering key.
  // Missing/malformed metadata is unknown, not a downgrade to an ordinary project.
  const engineering=engineeringProject(meta);
  if (engineering===undefined) return <Unavailable />;
  if (surface==='delivery') return focus.kind==='asset' && (engineering || !focus.round)
    ? <DeliveryPage projectId={project.project_id} focus={focus} engineering={engineering}/> : <Unavailable />;
  if (engineering) return ['role','message','order','approval'].includes(focus.kind)
    ? <Engineering project={project} focus={focus}/> : <Unavailable />;
  return focus.kind==='decision' && !focus.round ? <DecisionsPage projectId={project.project_id} focus={focus}/> : <Unavailable />;
}

function Console() {
  const { projectsQuery, projects, projectId, setProjectId, params } = useProjectSelection();
  const labels = projectLabels(projects);
  const focus=readFocus(params);
  const { pathname } = useLocation();
  const ordinaryDestination = focus && (matchPath('/briefing', pathname) || matchPath('/workspace/organization', pathname));
  const checkingRegistry = ordinaryDestination && (!projectsQuery.isSuccess || projectsQuery.fetchStatus !== 'idle');
  const visibleProjects = checkingRegistry ? [] : projects;
  const project = projects.find((item) => item.project_id === projectId);
  const present = !checkingRegistry && Boolean(project);
  const missing = !checkingRegistry && projectsQuery.isSuccess && projectId && !present;
  const globalProjectError = !ordinaryDestination && projectsQuery.error;
  // A snapshot refetches the registry. Hiding its rows during that check must not
  // reopen the stream and trigger another snapshot for the same project.
  const streamProject = project && (!ordinaryDestination || projectsQuery.isSuccess) ? projectId : '';
  const { eventsQuery, connection, lastSync } = useProjectEvents(streamProject);
  const decisionsQuery = useQuery({ queryKey: ['decisions', projectId], queryFn: () => api<Decision[] | { items: Decision[] }>(`/api/v1/decisions?project_id=${projectId}`), enabled: present });
  const engineering = project?.metadata?.engineering && <Engineering key={project.project_id} project={project} />;
  const release = document.querySelector<HTMLMetaElement>('meta[name=kernel-release]');
  const events = asList(eventsQuery.data);
  const pending = asList(decisionsQuery.data).filter(item => pendingDecision(item, projectId));
  const pendingCount = pending.length;
  const nextExpiry = pending.reduce((next, item) => item.expires_at ? Math.min(next, Date.parse(item.expires_at)) : next, Infinity);
  // Re-evaluate all visible counts and approve controls when a request expires, even on an idle project.
  const [expiryTick, setExpiryTick] = useState(0);
  useEffect(() => {
    if (!Number.isFinite(nextExpiry)) return;
    const delay = Math.min(2_147_483_647, Math.max(0, nextExpiry - Date.now() + 1));
    const timer = window.setTimeout(() => setExpiryTick(tick => tick + 1), delay);
    return () => window.clearTimeout(timer);
  }, [nextExpiry, expiryTick]);
  return <div className="app-shell">
    <Header projects={visibleProjects} labels={labels} projectId={checkingRegistry ? '' : projectId} setProjectId={setProjectId}
      connection={connection} lastSync={lastSync} pendingCount={checkingRegistry ? 0 : pendingCount}
      emptyLabel={projectsQuery.error ? '项目读取失败' : projectsQuery.isLoading || checkingRegistry ? '正在读取' : missing ? '当前实例缺少项目' : '暂无项目'} />
    {missing && <div className="global-alert record-alert" role="alert">
      <strong>数据未能载入</strong><span>本地服务找不到当前项目，请重新连接或切换项目。</span>
      <button className="text-button" disabled={projectsQuery.isFetching} onClick={() => void projectsQuery.refetch()}>重新连接</button>
      <RecordDetails><RecordFields fields={[[ '项目编号', projectId ]]} /></RecordDetails>
    </div>}
    {globalProjectError && <div className="global-alert record-alert" role="alert"><strong>本地服务连接失败</strong><PlainError error={globalProjectError} message="请重试连接以读取项目。" /><button className="text-button" onClick={() => void projectsQuery.refetch()}>重试</button></div>}
    {connection === 'offline' && <div className="connection-banner" role="status">实时事件连接已中断，正在自动重连；页面不会把缓存数据标记为实时。</div>}
    <main id="main-content" tabIndex={-1}>
      {!missing && !globalProjectError && <Routes>
        <Route path="/chat" element={<>{engineering}{release && <RegisterProject />}<PersonalAgentPage />
          <section className="page task-reading record-create-link" aria-label="直接创建项目"><RecordDetails label="其他方式"><p>已有明确目标，可以直接创建项目，在工单页确认计划。</p><NavLink className="button secondary" to="/projects/new">创建项目</NavLink></RecordDetails></section>
        </>} />
        <Route path="/projects/new" element={<ChatPage projectId={projectId} projects={projects} labels={labels} projectsLoading={projectsQuery.isLoading} />} />
        <Route path="/briefing" element={focus ? <DirectoryDestination key={JSON.stringify(focus)} focus={focus} surface="briefing"/>
          : project?.metadata?.engineering ? <Engineering key={project.project_id} project={project} brief={{events,live:connection==='live' && !eventsQuery.error}} /> : <BriefingPage key={projectId} projectId={projectId} project={project} label={labels.get(projectId)} events={events} connection={connection} />} />
        <Route path={directoryPath} element={<DirectoryPage projects={projects} loading={projectsQuery.isLoading} />} />
        <Route path="/decisions" element={focus ? <DirectoryDestination key={JSON.stringify(focus)} focus={focus} surface="decision"/> : engineering || <DecisionsPage key={projectId} projectId={projectId}/>} />
        <Route path="/delivery" element={focus ? <DirectoryDestination key={JSON.stringify(focus)} focus={focus} surface="delivery"/> : <DeliveryPage key={projectId} projectId={projectId} engineering={projectsQuery.isSuccess ? engineeringProject(project?.metadata) : undefined}/>} />
        <Route path="/workspace" element={<Navigate to={`/workspace/organization${projectId ? `?project=${projectId}` : ''}`} replace />} />
        <Route path="/workspace/organization" element={focus ? <DirectoryDestination key={JSON.stringify(focus)} focus={focus} surface="organization"/>
          : projectsQuery.isLoading ? <p role="status">正在读取项目…</p> : <WorkspacePage engineering={!!project?.metadata?.engineering} />} />
        <Route path="/workspace/:section" element={projectsQuery.isLoading
          ? <p role="status">正在读取项目…</p>
          : <WorkspacePage engineering={!!project?.metadata?.engineering} />} />
        <Route path="*" element={<Navigate to={displayPath} replace />} />
      </Routes>}
    </main>
    <footer className="app-footer"><span>CEO AGENT <b>V2</b></span><span>{release ? `本机 Kernel · ${release.content.slice(0, 12)}` : '本地可用版 · 非生产环境'}</span><span>状态来自服务端，不由界面推断</span></footer>
  </div>;
}
