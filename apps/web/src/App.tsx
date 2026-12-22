import { lazy, Suspense, useEffect, useRef, useState } from 'react';
import { NavLink, Navigate, Route, Routes, useLocation, useNavigate, useSearchParams } from 'react-router-dom';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { api, asList, errorMessage } from './api';
import type { Artifact, Attempt, Decision, EventRecord, Project, ProviderStatus, Task } from './api';
import WorkspacePage from './WorkspacePage';
import { DirectoryPage } from './directory/DirectoryPage';
import { directoryPath, pendingDecision, readFocus, assetProof, available as validDirectoryFocus, type Focus } from './directory/model';
import { Unavailable, useOnline } from './directory/State';
import { PersonalAgentPage } from './personal/PersonalAgentPage';
import { Engineering, RegisterProject, type Draft } from './Engineering';
import './styles.css';

const Office = lazy(() => import('./office/OfficePage'));
const Display = lazy(() => import('./display/DisplayPage'));
const displayPath = '/workspace/display';
const officePath = '/workspace/office';

const paths = [
  { to: '/chat', label: '对话', en: 'CHAT', icon: '↗' },
  { to: '/briefing', label: '简报', en: 'BRIEFING', icon: '≡' },
  { to: '/decisions', label: '待我决策', en: 'DECISIONS', icon: '◇' },
  { to: '/delivery', label: '可信交付', en: 'DELIVERY', icon: '▣' },
  { to: '/workspace/organization', label: '工作台', en: 'WORKSPACE', icon: '⌘' },
  { to: displayPath, label: '作战大屏', en: 'DISPLAY', icon: '◎' },
  { to: officePath, label: '办公室', en: 'OFFICE', icon: '▤' },
  { to: directoryPath, label: '项目目录', en: 'DIRECTORY', icon: '⊞' },
];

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

function Status({ value }: { value?: string }) {
  const status = value || 'UNVERIFIED';
  return <span className={`status status-${status.toLowerCase()}`}><span aria-hidden="true">●</span>{statusLabels[status] || status}</span>;
}

function StatePanel({ loading, error, empty, children, onRetry }: { loading?: boolean; error?: unknown; empty?: boolean; children: React.ReactNode; onRetry?: () => void }) {
  if (loading) return <div className="state-panel" role="status"><span className="loader" aria-hidden="true" />正在读取本地服务…</div>;
  if (error) return <div className="state-panel state-error" role="alert"><strong>数据未能载入</strong><p>{errorMessage(error)}</p>{onRetry && <button className="button secondary" onClick={onRetry}>重新连接</button>}</div>;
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
    if (!projectId) { setConnection('idle'); return; }
    let stopped = false;
    let source: EventSource | undefined;
    let retry: ReturnType<typeof setTimeout> | undefined;
    const refresh = () => {
      for (const queryKey of [['projects'], ['workbench', projectId], ['tasks', projectId], ['attempts'],
        ['decisions', projectId], ['artifacts', projectId], ['provider']]) {
        // Invalidation alone reuses a pending first read, which may predate revocation.
        void queryClient.cancelQueries({ queryKey, fetchStatus: 'fetching', predicate: q => q.state.data === undefined });
        void queryClient.invalidateQueries({ queryKey });
      }
    };
    const connect = () => {
      setConnection('connecting');
      let coveredThrough = 0;
      const cursor = cursorRef.current ? `?after=${encodeURIComponent(cursorRef.current)}` : '';
      source = new EventSource(`/api/v1/projects/${projectId}/events/stream${cursor}`);
      source.onopen = () => { if (!stopped) setConnection('connecting'); };
      const receive = (message: MessageEvent) => {
        if (stopped) return;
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
      eventNames.forEach((name) => source?.addEventListener(name, receive));
      source.onerror = () => {
        source?.close();
        if (!stopped) { setConnection('offline'); retry = setTimeout(connect, 3000); }
      };
    };
    const offline = () => {
      source?.close();
      if (retry) clearTimeout(retry);
      if (!stopped) { setConnection('offline'); retry = setTimeout(connect, 3000); }
    };
    const online = () => {
      source?.close();
      if (retry) clearTimeout(retry);
      if (!stopped) connect();
    };
    window.addEventListener('offline', offline);
    window.addEventListener('online', online);
    connect();
    return () => {
      stopped = true;
      source?.close();
      if (retry) clearTimeout(retry);
      window.removeEventListener('offline', offline);
      window.removeEventListener('online', online);
    };
  }, [projectId, queryClient]);
  return { eventsQuery, connection, lastSync };
}

function Header({ projects, projectId, setProjectId, connection, lastSync, pendingCount, emptyLabel }: {
  emptyLabel: string;
  projects: Project[]; projectId: string; setProjectId: (id: string) => void;
  connection: string; lastSync?: string; pendingCount: number;
}) {
  const [menuOpen, setMenuOpen] = useState(false);
  const location = useLocation();
  useEffect(() => setMenuOpen(false), [location.pathname]);
  return <>
    <a className="skip-link" href="#main-content">跳到主要内容</a>
    <header className="topbar">
      <NavLink to="/briefing" className="brand" aria-label="CEO Agent 控制台首页">
        <span className="brand-mark" aria-hidden="true"><i /><i /><i /></span>
        <span><strong>CEO<span>/</span>AGENT</strong><small>LOCAL CONTROL PLANE</small></span>
      </NavLink>
      <div className="project-select-wrap">
        <span className="eyebrow">当前项目</span>
        <select aria-label="当前项目" value={projectId} onChange={(event) => setProjectId(event.target.value)} disabled={!projects.length}>
          {(!projects.length || !projects.some(p => p.project_id === projectId)) && <option value={projectId}>{emptyLabel}</option>}
          {projects.map((project) => <option key={project.project_id} value={project.project_id}>{project.title}</option>)}
        </select>
      </div>
      <div className="header-status">
        <span className={`connection ${connection}`}><span aria-hidden="true" />{connection === 'live' ? '实时连接' : connection === 'offline' ? '连接中断' : connection === 'connecting' ? '正在连接' : '等待项目'}</span>
        <span className="sync-time">{lastSync ? `同步 ${formatDate(lastSync)}` : '本地模式'}</span>
      </div>
      <button className="menu-button icon-button" aria-label={menuOpen ? '关闭导航' : '打开导航'} aria-expanded={menuOpen} onClick={() => setMenuOpen(!menuOpen)}>{menuOpen ? '×' : '☰'}</button>
    </header>
    <nav className={`main-nav ${menuOpen ? 'is-open' : ''}`} aria-label="主导航">
      <div className="nav-inner">
        {paths.map((item, index) => <NavLink key={item.to} to={`${item.to}${projectId && item.to!==directoryPath ? `?project=${encodeURIComponent(projectId)}` : ''}`} className={({ isActive }) => isActive || (item.to === '/workspace/organization' && location.pathname.startsWith('/workspace') && location.pathname!==directoryPath) ? 'nav-link active' : 'nav-link'}>
          <span className="nav-index">0{index + 1}</span><span className="nav-icon" aria-hidden="true">{item.icon}</span><span>{item.label}<small>{item.en}</small></span>
          {item.to === '/decisions' && pendingCount > 0 && <span className="nav-count" aria-label={`${pendingCount} 条待决策`}>{pendingCount}</span>}
        </NavLink>)}
      </div>
      <span className="environment"><span aria-hidden="true">⌁</span> 127.0.0.1 <b>LOCAL</b></span>
    </nav>
  </>;
}

function PageHeading({ index, eyebrow, title, description, action }: { index: string; eyebrow: string; title: string; description: string; action?: React.ReactNode }) {
  return <div className="page-heading"><div><p className="eyebrow"><span>{index}</span>{eyebrow}</p><h1>{title}</h1><p className="page-description">{description}</p></div>{action}</div>;
}

function ChatPage({ projectId, projects, projectsLoading }: { projectId: string; projects: Project[]; projectsLoading: boolean }) {
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const [goal, setGoal] = useState('');
  const [title, setTitle] = useState('');
  const [constraints, setConstraints] = useState('');
  const [deliverables, setDeliverables] = useState('');
  const [notice, setNotice] = useState('');
  const createProject = useMutation({
    mutationFn: () => api<Project>('/api/v1/projects', { method: 'POST', body: JSON.stringify({ title: title.trim() || goal.trim().slice(0, 40), goal: goal.trim(), constraints: constraints.split('\n').map((s) => s.trim()).filter(Boolean), expected_deliverables: deliverables.split('\n').map((s) => s.trim()).filter(Boolean) }) }),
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
  return <div className="page chat-page">
    <PageHeading index="01" eyebrow="START A CONVERSATION" title="从目标开始。" description="说清楚你想完成什么。计划、执行、证据和决策都会留在同一条可追溯链路里。" />
    <div className="chat-layout">
      <form className="goal-form" onSubmit={submit}>
        <div className="form-section-heading"><span>01</span><div><h2>你想达成什么？</h2><p>先描述结果，不必拆解执行步骤。</p></div></div>
        <label className="field-label" htmlFor="goal">目标 <span>必填</span></label>
        <textarea id="goal" value={goal} onChange={(e) => setGoal(e.target.value)} placeholder="例如：整理本季度项目进展，找出需要我决策的风险，并给出有证据的简报。" rows={5} required aria-describedby="goal-help" />
        <p className="field-help" id="goal-help">提交后将创建本地项目；复杂目标会进入规划，不会直接获得额外权限。</p>
        <div className="form-section-heading compact"><span>02</span><div><h2>补充边界</h2><p>可选。每行一条，便于后续核对。</p></div></div>
        <div className="field-grid">
          <div><label className="field-label" htmlFor="project-title">项目名称</label><input id="project-title" value={title} onChange={(e) => setTitle(e.target.value)} placeholder="默认取目标开头" /></div>
          <div><label className="field-label" htmlFor="constraints">约束条件</label><textarea id="constraints" value={constraints} onChange={(e) => setConstraints(e.target.value)} placeholder={'例如：不访问外部账号\n例如：预算不超过…'} rows={3} /></div>
          <div><label className="field-label" htmlFor="deliverables">期望交付物</label><textarea id="deliverables" value={deliverables} onChange={(e) => setDeliverables(e.target.value)} placeholder={'例如：项目简报\n例如：风险清单'} rows={3} /></div>
        </div>
        {createProject.error && <div className="inline-alert error" role="alert">{errorMessage(createProject.error)}</div>}
        <div className="form-footer"><p><span aria-hidden="true">⌖</span> 仅发送至本地服务 · 不代表已批准外部动作</p><button className="button primary" type="submit" disabled={!goal.trim() || createProject.isPending}>{createProject.isPending ? '正在创建…' : '创建项目'}<span aria-hidden="true">↗</span></button></div>
      </form>
      <aside className="chat-aside">
        <div className="aside-intro"><span className="eyebrow">WORK WITH CLARITY</span><h2>每一步，都有依据。</h2><p>控制台区分执行、验证和批准。模型输出不会自动变成已完成交付。</p></div>
        <ol className="process-list"><li><span>01</span><div><strong>描述目标</strong><p>明确结果与不可越过的边界</p></div></li><li><span>02</span><div><strong>确认计划</strong><p>查看责任、依赖与所需权限</p></div></li><li><span>03</span><div><strong>追溯证据</strong><p>核对 Attempt、Artifact 与 Review</p></div></li></ol>
        <div className="recent-projects"><div className="section-label">最近项目 <span>{projects.length.toString().padStart(2, '0')}</span></div>{projectsLoading ? <p>正在读取…</p> : projects.length ? projects.slice(0, 4).map((project) => <button key={project.project_id} className={project.project_id === projectId ? 'project-row selected' : 'project-row'} onClick={() => navigate(`/briefing?project=${project.project_id}`)}><span><strong>{project.title}</strong><small>{formatDate(project.updated_at || project.created_at)}</small></span><Status value={project.status} /></button>) : <p className="muted">创建第一个项目后，可从这里继续。</p>}</div>
      </aside>
    </div>
    <div className="sr-only" aria-live="polite">{notice}</div>
  </div>;
}

const localCodexContact = (value: string | undefined) =>
  value && /^codex:\/\/threads\/[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}\?hostId=local$/i.test(value) ? value : undefined;

function BriefingPage({ projectId, project, events, connection }: { projectId: string; project?: Project; events: EventRecord[]; connection: string }) {
  const queryClient = useQueryClient();
  const [params, setParams] = useSearchParams();
  const selectedTaskId = params.get('task');
  const tasksQuery = useQuery({ queryKey: ['tasks', projectId], queryFn: () => api<Task[] | { items: Task[] }>(`/api/v1/projects/${projectId}/tasks`), enabled: Boolean(projectId) });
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
  return <div className="page briefing-page">
    <PageHeading index="02" eyebrow="MISSION BRIEFING" title={project?.title || '项目简报'} description={project?.goal || '目标、进展与异常，以本地服务记录为准。'} action={<div className="heading-actions"><div className="heading-meta"><Status value={project?.status} /><span>更新于 {formatDate(project?.updated_at)}</span></div>{!tasks.length && !tasksQuery.isLoading && <><button className="button primary" disabled={plan.isPending} onClick={() => plan.mutate(false)}>{plan.isPending ? '正在规划…' : '生成最小计划'}</button><button className="button primary" disabled={plan.isPending} onClick={() => plan.mutate(true)}>{plan.isPending ? '正在规划…' : '生成多角色计划'}</button></>}{tasks.some((task) => task.status === 'READY') && <button className="button primary" disabled={executeReady.isPending} onClick={() => executeReady.mutate()}>{executeReady.isPending ? '并行执行中…' : '并行执行就绪任务'}</button>}</div>} />
    <section className="metric-strip" aria-label="项目概览">
      <div><span className="metric-label">任务总数</span><strong>{tasksQuery.isLoading ? '—' : tasks.length.toString().padStart(2, '0')}</strong><small>TASKS</small></div>
      <div><span className="metric-label">执行中</span><strong>{tasks.filter((t) => ['IN_PROGRESS', 'RUNNING'].includes(t.status)).length.toString().padStart(2, '0')}</strong><small>IN PROGRESS</small></div>
      <div className={decisions.filter((d) => d.status === 'PENDING').length ? 'metric-attention' : ''}><span className="metric-label">待我决策</span><strong>{decisions.filter((d) => d.status === 'PENDING').length.toString().padStart(2, '0')}</strong><small>NEEDS YOU</small></div>
      <div><span className="metric-label">异常 / 阻塞</span><strong>{tasks.filter((t) => ['BLOCKED', 'FAILED'].includes(t.status)).length.toString().padStart(2, '0')}</strong><small>EXCEPTIONS</small></div>
      <div className="provider-metric"><span className="metric-label">Provider</span><strong>{providerQuery.data?.provider || '未上报'}</strong><small>{providerQuery.data ? `${providerQuery.data.model} · ${providerQuery.data.real_requests || 0}/${providerQuery.data.max_real_requests || 12} 请求 · ${providerQuery.data.total_tokens || 0} Token` : '状态以服务端为准'}</small></div>
    </section>
    {(plan.error || executeReady.error) && <div className="inline-alert error" role="alert">{errorMessage(plan.error || executeReady.error)}</div>}
    {(project?.metadata?.draft_registration || localCodexContact(project?.metadata?.workflow_contact) || localCodexContact(selectedTask?.workflow_contact)) && <section className="panel">
      <h2>项目联络</h2>
      <p>项目编号：<code>{projectId}</code>。编号不是开工授权。</p>
      {localCodexContact(project?.metadata?.workflow_contact) && <a href={localCodexContact(project?.metadata?.workflow_contact)}>打开项目负责人对话</a>}
      {localCodexContact(selectedTask?.workflow_contact) && <p><a href={localCodexContact(selectedTask?.workflow_contact)}>打开当前模块 Worker 对话</a> · 变更需按原工单确认</p>}
    </section>}
    <div className="briefing-grid">
      <section className="panel task-panel" aria-labelledby="task-heading">
        <div className="panel-heading"><div><span className="eyebrow">TASK TELEMETRY</span><h2 id="task-heading">任务计时塔</h2></div><span className="panel-count">{tasks.length.toString().padStart(2, '0')}</span></div>
        <StatePanel loading={tasksQuery.isLoading} error={tasksQuery.error} empty={!tasks.length} onRetry={() => void tasksQuery.refetch()}>
          <div className="task-list">{tasks.map((task, index) => <button key={task.task_id} className={`task-row ${selectedTask?.task_id === task.task_id ? 'selected' : ''}`} onClick={() => selectTask(task.task_id)} aria-pressed={selectedTask?.task_id === task.task_id}><span className="task-number">{String(index + 1).padStart(2, '0')}</span><span className="task-main"><strong>{task.title}</strong><small>{task.description || '查看任务与执行记录'}</small></span><span className="task-state"><Status value={task.status} /><small>{formatDate(task.updated_at || task.created_at)}</small></span><span className="row-arrow" aria-hidden="true">›</span></button>)}</div>
        </StatePanel>
      </section>
      <section className="panel inspector-panel" aria-labelledby="inspector-heading">
        <div className="panel-heading"><div><span className="eyebrow">TASK INSPECTOR</span><h2 id="inspector-heading">执行与验收</h2></div>{selectedTask && <Status value={selectedTask.status} />}</div>
        {selectedTask ? <TaskInspector task={selectedTask} /> : <div className="state-panel"><strong>选择任务查看详情</strong><p>Task、Attempt、Review 与 Evidence 会在这里展开。</p></div>}
      </section>
    </div>
    <section className="event-section" aria-labelledby="event-heading">
      <div className="section-heading"><div><span className="live-dot" aria-hidden="true" /><h2 id="event-heading">真实事件</h2><span className="eyebrow">EVENT TICKER</span></div><span>{connection === 'live' ? 'SSE 已连接' : connection === 'offline' ? '连接中断，正在重试' : '等待连接'} · {events.length} 条</span></div>
      {events.length ? <ol className="event-list">{[...events].reverse().slice(0, 5).map((event) => <li key={event.event_id}><time>{formatDate(event.created_at)}</time><span className="event-type">{event.event_type}</span><span>{String(event.payload.summary || event.payload.message || event.event_type)}</span><span className="event-id">{event.event_id.slice(0, 8)}</span></li>)}</ol> : <div className="event-empty"><span aria-hidden="true">—</span>当前无新事件。系统空闲时不制造虚假活动。</div>}
    </section>
  </div>;
}

function TaskInspector({ task }: { task: Task }) {
  const queryClient = useQueryClient();
  const [selectedAttemptId, setSelectedAttemptId] = useState<string>();
  const [notice, setNotice] = useState('');
  const attemptsQuery = useQuery({ queryKey: ['attempts', task.task_id], queryFn: async () => {
    if (task.attempts) return task.attempts;
    const ids = task.attempt_ids || [];
    return Promise.all(ids.map((id) => api<Attempt>(`/api/v1/attempts/${id}`)));
  } });
  const attempts = attemptsQuery.data || [];
  const attempt = attempts.find((item) => item.attempt_id === selectedAttemptId) || attempts.at(-1);
  const latestArtifact = attempt?.artifact_ids?.at(-1);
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
    onSuccess: async (result) => { setNotice(result.provider === 'fake' ? '模拟结果已落盘；未调用真实模型。' : '真实 Kimi 执行已结束，产物等待验证。'); await refresh(); },
  });
  const evidence = useMutation({
    mutationFn: () => api(`/api/v1/attempts/${attempt?.attempt_id}/evidence`, { method: 'POST', body: JSON.stringify({ artifact_id: latestArtifact, statement: '本地服务已核对 Artifact SHA-256 与来源 Attempt；未经人工抽验。' }) }),
    onSuccess: async () => { setNotice('证据已绑定到当前 Attempt 和 Artifact。'); await refresh(); },
  });
  const review = useMutation({
    mutationFn: () => api(`/api/v1/attempts/${attempt?.attempt_id}/reviews/auto`, { method: 'POST', body: '{}' }),
    onSuccess: () => { setNotice('独立 Kimi 评审已记录；未经人工抽验。'); },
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
    onSuccess: async () => { setNotice('审批请求已创建；请前往“待我决策”处理。'); await refresh(); },
  });
  const busy = execute.isPending || evidence.isPending || review.isPending || repair.isPending || suspend.isPending;
  const errors = [execute.error, evidence.error, review.error, repair.error, suspend.error].filter(Boolean);
  return <div className="task-inspector">
    <div className="inspector-goal"><span className="eyebrow">CURRENT TASK</span><h3>{task.title}</h3><p>{task.description || '后端未提供补充说明。'}</p></div>
    {!['DONE', 'CANCELLED', 'BLOCKED'].includes(task.status) && <div className="execution-actions" aria-label="任务执行">
      <button className="button secondary" disabled={busy} onClick={() => execute.mutate('fake')}>模拟执行</button>
      <button className="button primary" disabled={busy} onClick={() => execute.mutate('kimi')}>{execute.isPending ? '执行中…' : 'Kimi 真实执行'}</button>
    </div>}
    <dl className="detail-list"><div><dt>Task ID</dt><dd title={task.task_id}>{task.task_id}</dd></div><div><dt>前置依赖</dt><dd>{task.dependencies?.length ? `${task.dependencies.length} 项` : '无'}</dd></div><div><dt>Attempt</dt><dd>{attempts.length} 次</dd></div></dl>
    <div className="subsection-heading"><h3>Attempt 时间线</h3><span>执行 ≠ 验收</span></div>
    <StatePanel loading={attemptsQuery.isLoading} error={attemptsQuery.error} empty={!attempts.length} onRetry={() => void attemptsQuery.refetch()}>
      <ol className="attempt-list">{attempts.map((item) => <li key={item.attempt_id}><button onClick={() => setSelectedAttemptId(item.attempt_id)} className={attempt?.attempt_id === item.attempt_id ? 'selected' : ''}><span className="timeline-marker" aria-hidden="true" /><span><strong>第 {item.execution_round_seq} 次执行</strong><small>{item.provider || 'Provider 未上报'} · {item.model || '模型未上报'}</small></span><Status value={item.status} /></button>{attempt?.attempt_id === item.attempt_id && <div className="attempt-detail"><span>Session</span><code>{item.session_id || '未记录'}</code><span>Receipt</span><code>{item.receipt_id || '未记录'} · {item.receipt_status || 'VALID'}</code><div className="trace-links">{item.artifact_ids?.length ? <span>{item.artifact_ids.length} 个交付物</span> : <span>尚未提供交付物</span>}{item.evidence_ids?.length ? <span>{item.evidence_ids.length} 份证据</span> : <span>尚未提供证据</span>}</div></div>}</li>)}</ol>
    </StatePanel>
    {attempt?.status === 'COMPLETED' && <div className="verification-actions" aria-label="证据与验收">
      {attempt.receipt_status === 'INVALID' || attempt.receipt_status === 'QUARANTINED' ? <button className="button secondary" disabled={busy || (attempt.receipt_repair_round || 0) >= 2} onClick={() => repair.mutate()}>只读修复回执（{attempt.receipt_repair_round || 0}/2）</button> : <>
        <button className="button secondary" disabled={busy || !latestArtifact} onClick={() => evidence.mutate()}>校验并附证据</button>
        <button className="button primary" disabled={busy || !attempt.evidence_ids?.length || Boolean(attempt.review_id)} onClick={() => review.mutate()}>{review.isPending ? '独立评审中…' : '独立 Kimi 验收'}</button>
        {!attempt.suspension_id && <button className="text-button" disabled={busy} onClick={() => suspend.mutate()}>挂起并请求审批</button>}
      </>}
    </div>}
    {attempt?.validation_errors?.length ? <div className="inline-alert warning">回执未通过结构校验：{attempt.validation_errors.join('；')}</div> : null}
    {task.status === 'UNVERIFIED' && <div className="inline-alert warning">结果尚未验证，不显示为通过。</div>}
    {errors.map((error, index) => <div className="inline-alert error" role="alert" key={index}>{errorMessage(error)}</div>)}
    <div className="sr-only" aria-live="polite">{notice}</div>
  </div>;
}

function DecisionsPage({ projectId, focus }: { projectId: string; focus?: Focus }) {
  const online=useOnline();
  const queryClient = useQueryClient();
  const [selectedId, setSelectedId] = useState<string>();
  const [notice, setNotice] = useState('');
  const decisionsQuery = useQuery({ queryKey: ['decisions', projectId], queryFn: () => api<Decision[] | { items: Decision[] }>(`/api/v1/decisions?project_id=${projectId}`), refetchOnMount: focus ? 'always' : true, enabled: Boolean(projectId) });
  const decisions = asList(decisionsQuery.data);
  const selected = focus ? decisions.find(d=>d.decision_id===focus.id && d.project_id===projectId) : decisions.find((item) => item.decision_id === selectedId) || decisions.find((item) => item.status === 'PENDING') || decisions[0];
  const action = useMutation({
    mutationFn: ({ id, operation }: { id: string; operation: 'approve' | 'reject' }) => api<Decision>(`/api/v1/decisions/${id}/${operation}`, { method: 'POST', body: JSON.stringify({}) }),
    onSuccess: async (result) => { setNotice(`服务端已确认：${statusLabels[result.status] || result.status}`); await queryClient.invalidateQueries({ queryKey: ['decisions', projectId] }); },
  });
  if (focus && (focus.kind!=='decision' || focus.project!==projectId || !online || !decisionsQuery.isFetchedAfterMount || decisionsQuery.error || !selected || !pendingDecision(selected,projectId))) return <Unavailable />;
  return <div className="page decisions-page">
    <PageHeading index="03" eyebrow="HUMAN IN THE LOOP" title="待我决策" description="先看依据，再做决定。批准只作用于本次明确参数，不扩大系统权限。" />
    <div className="decision-layout">
      <section className="panel decision-list-panel" aria-labelledby="decision-list-heading"><div className="panel-heading"><div><span className="eyebrow">DECISION QUEUE</span><h2 id="decision-list-heading">决策队列</h2></div><span className="panel-count">{decisions.filter((d) => d.status === 'PENDING').length.toString().padStart(2, '0')}</span></div>
        <StatePanel loading={decisionsQuery.isLoading} error={decisionsQuery.error} empty={!decisions.length} onRetry={() => void decisionsQuery.refetch()}><div className="decision-list">{(focus ? decisions.filter(d=>d.decision_id===focus.id) : decisions).map((decision) => <button key={decision.decision_id} className={`decision-row ${selected?.decision_id === decision.decision_id ? 'selected' : ''}`} onClick={() => setSelectedId(decision.decision_id)}><span className="decision-symbol" aria-hidden="true">◇</span><span><strong>{decisionTitle(decision)}</strong><small>{formatDate(decision.created_at)} · {decision.decision_id.slice(0, 8)}</small></span><Status value={decision.status} /></button>)}</div></StatePanel>
      </section>
      <section className="panel decision-detail" aria-labelledby="decision-detail-heading">
        {selected ? <><div className="panel-heading"><div><span className="eyebrow">DECISION DETAIL</span><h2 id="decision-detail-heading">{decisionTitle(selected)}</h2></div><Status value={selected.status} /></div>
          <div className="decision-reason"><span className="eyebrow">为什么需要你</span><p>{selected.reason || String(selected.requested_action.reason || selected.requested_action.description || '服务端未提供补充原因，请核对请求动作与关联 Attempt。')}</p></div>
          <dl className="detail-list decision-meta"><div><dt>决策类型</dt><dd>{statusLabels[selected.decision_type] || selected.decision_type}</dd></div><div><dt>关联 Attempt</dt><dd title={selected.attempt_id || ''}>{selected.attempt_id || '未关联'}</dd></div><div><dt>请求时间</dt><dd>{formatDate(selected.created_at)}</dd></div><div><dt>失效时间</dt><dd>{formatDate(selected.expires_at)}</dd></div></dl>
          <div className="parameter-block"><div className="subsection-heading"><h3>请求动作 / 参数摘要</h3><span>批准后绑定本次参数</span></div><pre>{JSON.stringify(selected.requested_action, null, 2)}</pre></div>
          {selected.evidence_refs?.length ? <div className="evidence-refs"><h3>相关证据</h3>{selected.evidence_refs.map((ref) => <code key={ref}>{ref}</code>)}</div> : <div className="inline-alert neutral">尚未关联证据。可在批准前要求补充，不要仅凭结论放行。</div>}
          {selected.status === 'PENDING' ? <div className="decision-actions"><p><span aria-hidden="true">ⓘ</span> 操作将提交后端确认；发生冲突时不会重复执行。</p><div><button className="button secondary danger" disabled={action.isPending} onClick={() => action.mutate({ id: selected.decision_id, operation: 'reject' })}>拒绝</button><button className="button primary" disabled={action.isPending} onClick={() => action.mutate({ id: selected.decision_id, operation: 'approve' })}>{action.isPending ? '提交中…' : '批准并恢复'}<span aria-hidden="true">↗</span></button></div></div> : <div className="inline-alert neutral">此决策已处理（{statusLabels[selected.status] || selected.status}），当前为只读状态。</div>}
          {action.error && <div className="inline-alert error" role="alert">{errorMessage(action.error)}<button className="text-button" onClick={() => void decisionsQuery.refetch()}>刷新当前状态</button></div>}
        </> : <div className="state-panel"><span className="empty-mark" aria-hidden="true">✓</span><strong>没有待处理决策</strong><p>需要权限、预算或人工判断的事项会出现在这里。</p></div>}
      </section>
    </div>
    <div className="sr-only" aria-live="polite">{notice}</div>
  </div>;
}

function decisionTitle(decision: Decision) {
  return String(decision.requested_action.title || decision.requested_action.summary || `${statusLabels[decision.decision_type] || decision.decision_type}请求`);
}

function DeliveryPage({ projectId, focus, engineering }: { projectId: string; focus?: Focus; engineering?:boolean }) {
  const scope=useQuery({queryKey:['directory-asset-scope', projectId],queryFn:()=>api<Draft>(`/api/v1/workbench/projects/${encodeURIComponent(projectId)}`,{cache:'no-store'}),staleTime:0,refetchOnMount:'always',refetchInterval:5000,retry:false,enabled:!!focus && !!engineering});
  const online=useOnline();
  const [selectedId, setSelectedId] = useState<string>();
  const [notice, setNotice] = useState('');
  const artifactsQuery = useQuery({ queryKey: ['artifacts', projectId], queryFn: () => api<Artifact[] | { items: Artifact[] }>(`/api/v1/projects/${projectId}/artifacts`), refetchOnMount: focus ? 'always' : true, enabled: Boolean(projectId) });
  const artifacts = asList(artifactsQuery.data);
  const selected = focus ? artifacts.find(a=>a.artifact_id===focus.id) : artifacts.find((item) => item.artifact_id === selectedId) || artifacts[0];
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
    return <section className="panel" aria-label="本轮交付回执">
      <h1>{selected.name}</h1><p>项目 {projectId} · 工单 {proof.task}</p>
      <p>本轮尝试 {proof.attempt} · 提交有回执</p>
      <p>{proof.reviewed?'当前独立复核有回执':'当前独立复核待核对'}；这不等于用户验收。</p>
      <NavLink to={'/briefing?'+new URLSearchParams({project:projectId})}>回原项目查看证据与已授权操作</NavLink>
    </section>;
  }
  return <div className="page delivery-page">
    <PageHeading index="04" eyebrow="VERIFIABLE DELIVERY" title="可信交付" description="不只看文件，也看来源、哈希、证据和验收记录。AI 评审不等于人工抽验。" action={<button className="button secondary" disabled={exportAudit.isPending} onClick={() => exportAudit.mutate()}>{exportAudit.isPending ? '正在导出…' : '导出审计包'}<span aria-hidden="true">↓</span></button>} />
    <div className="trust-note"><span aria-hidden="true">⌾</span><p><strong>交付可信度来自证据链。</strong>绿色仅用于验证通过；未验证与 AI_REVIEWED 不会被包装成人工验收。</p></div>
    <div className="delivery-layout">
      <section className="panel artifact-panel" aria-labelledby="artifact-heading"><div className="panel-heading"><div><span className="eyebrow">ARTIFACT REGISTRY</span><h2 id="artifact-heading">交付物清单</h2></div><span className="panel-count">{artifacts.length.toString().padStart(2, '0')}</span></div>
        <StatePanel loading={artifactsQuery.isLoading} error={artifactsQuery.error} empty={!artifacts.length} onRetry={() => void artifactsQuery.refetch()}><div className="artifact-list">{(focus ? artifacts.filter(a=>a.artifact_id===focus.id) : artifacts).map((artifact) => <button key={artifact.artifact_id} className={`artifact-row ${selected?.artifact_id === artifact.artifact_id ? 'selected' : ''}`} onClick={() => setSelectedId(artifact.artifact_id)}><span className="file-icon" aria-hidden="true">{fileExtension(artifact.name)}</span><span><strong>{artifact.name}</strong><small>v{artifact.version} · {formatDate(artifact.created_at)}</small></span><Status value={artifact.review_status || 'UNVERIFIED'} /></button>)}</div></StatePanel>
      </section>
      <section className="panel artifact-detail" aria-labelledby="artifact-detail-heading">
        {selected ? <><div className="panel-heading"><div><span className="eyebrow">EVIDENCE CHAIN</span><h2 id="artifact-detail-heading">{selected.name}</h2></div><Status value={selected.review_status || 'UNVERIFIED'} /></div>
          <div className="artifact-identity"><span className="file-icon large" aria-hidden="true">{fileExtension(selected.name)}</span><div><strong>{selected.content_type}</strong><p>版本 {selected.version} · 访问范围 {selected.access_scope}</p></div><a className="button primary" href={`/api/v1/artifacts/${selected.artifact_id}/download`} download>下载交付物<span aria-hidden="true">↓</span></a></div>
          <div className="hash-block"><span className="eyebrow">SHA-256</span><code>{selected.sha256}</code></div>
          <ol className="chain-list"><li className="complete"><span>01</span><div><strong>来源 Attempt</strong><code>{selected.attempt_id}</code></div></li><li className={selected.evidence_ids?.length ? 'complete' : ''}><span>02</span><div><strong>Evidence</strong><p>{selected.evidence_ids?.length ? selected.evidence_ids.join(' · ') : '尚未提供证据，不能据此认定完成。'}</p></div></li><li className={selected.review_status === 'APPROVED' ? 'complete' : ''}><span>03</span><div><strong>独立 Review</strong><p>{selected.review_status === 'AI_REVIEWED' ? 'AI 已评审 · 未经人工抽验' : selected.review_status ? statusLabels[selected.review_status] || selected.review_status : '尚未验收'}</p></div></li></ol>
        </> : <div className="state-panel"><span className="empty-mark" aria-hidden="true">▣</span><strong>暂无可验证交付</strong><p>产物产生后，可在这里追溯来源与验收状态。</p></div>}
      </section>
    </div>
    {exportAudit.error && <div className="inline-alert error" role="alert">{errorMessage(exportAudit.error)}</div>}<div className="sr-only" aria-live="polite">{notice}</div>
  </div>;
}

function fileExtension(name: string) { return name.includes('.') ? name.split('.').pop()?.slice(0, 4).toUpperCase() || 'FILE' : 'FILE'; }

function EmptyProject() {
  const navigate = useNavigate();
  return <div className="empty-project"><span className="brand-mark large" aria-hidden="true"><i /><i /><i /></span><p className="eyebrow">NO ACTIVE PROJECT</p><h1>先从一个目标开始</h1><p>当前没有可展示的本地项目。创建后，任务、决策和交付会在这里形成完整链路。</p><button className="button primary" onClick={() => navigate('/chat')}>描述你的目标<span aria-hidden="true">↗</span></button></div>;
}

export default function App() {
  const { pathname } = useLocation();
  if (pathname === displayPath) return <Suspense fallback={<main role="status">正在打开作战大屏…</main>}><Display /></Suspense>;
  if (pathname === officePath) return <Suspense fallback={<main role="status">正在打开办公室…</main>}>
    <Office />
  </Suspense>;
  return <Console />;
}

// A directory URL identifies a requested object, never its authority or project type.
function DirectoryDestination({focus, surface}: {focus:Focus; surface:'decision'|'delivery'}) {
  const registry=useProjects(true);
  const online=useOnline();
  if (!online || registry.isError || !focus.project || !focus.id) return <Unavailable />;
  if (!registry.isSuccess || !registry.isFetchedAfterMount) return <p role="status">正在核对原项目与入口类型，请稍候。</p>;
  const rows=registry.data.filter(p=>p.project_id===focus.project);
  if (rows.length!==1) return <Unavailable />;
  const project=rows[0], meta=project.metadata;
  // Real ordinary project records have a metadata object without the engineering key.
  // Missing/malformed metadata is unknown, not a downgrade to an ordinary project.
  if (!meta || typeof meta!=='object' || Array.isArray(meta)) return <Unavailable />;
  const engineering=Object.prototype.hasOwnProperty.call(meta,'engineering');
  if (engineering && (!meta.engineering || typeof meta.engineering!=='object' || Array.isArray(meta.engineering))) return <Unavailable />;
  if (surface==='delivery') return focus.kind==='asset' && (engineering || !focus.round)
    ? <DeliveryPage projectId={project.project_id} focus={focus} engineering={engineering}/> : <Unavailable />;
  if (engineering) return ['role','message','order','approval'].includes(focus.kind)
    ? <Engineering project={project} focus={focus}/> : <Unavailable />;
  return focus.kind==='decision' && !focus.round ? <DecisionsPage projectId={project.project_id} focus={focus}/> : <Unavailable />;
}

function Console() {
  const { projectsQuery, projects, projectId, setProjectId, params } = useProjectSelection();
  const focus=readFocus(params);
  const present = projects.some(p => p.project_id === projectId);
  const missing = projectsQuery.isSuccess && projectId && !present;
  const { eventsQuery, connection, lastSync } = useProjectEvents(present ? projectId : '');
  const decisionsQuery = useQuery({ queryKey: ['decisions', projectId], queryFn: () => api<Decision[] | { items: Decision[] }>(`/api/v1/decisions?project_id=${projectId}`), enabled: present });
  const project = projects.find((item) => item.project_id === projectId);
  const engineering = project?.metadata?.engineering && <Engineering key={project.project_id} project={project} />;
  const release = document.querySelector<HTMLMetaElement>('meta[name=kernel-release]');
  const events = asList(eventsQuery.data);
  const pendingCount = asList(decisionsQuery.data).filter((item) => item.status === 'PENDING').length;
  return <div className="app-shell">
    <Header projects={projects} projectId={projectId} setProjectId={setProjectId} connection={connection} lastSync={lastSync} pendingCount={pendingCount}
      emptyLabel={projectsQuery.error ? '项目读取失败' : projectsQuery.isLoading ? '正在读取' : missing ? '当前实例缺少项目' : '暂无项目'} />
    {missing && <div className="global-alert" role="alert">
      <strong>数据未能载入</strong><span>当前 Kernel 未找到项目 {projectId}，请核对实例和数据源。</span>
      <button className="text-button" disabled={projectsQuery.isFetching} onClick={() => void projectsQuery.refetch()}>重新连接</button>
    </div>}
    {projectsQuery.error && <div className="global-alert" role="alert"><strong>本地服务连接失败</strong><span>{errorMessage(projectsQuery.error)}</span><button className="text-button" onClick={() => void projectsQuery.refetch()}>重试</button></div>}
    {connection === 'offline' && <div className="connection-banner" role="status">实时事件连接已中断，正在自动重连；页面不会把缓存数据标记为实时。</div>}
    <main id="main-content" tabIndex={-1}>
      {!missing && !projectsQuery.error && <Routes>
        <Route path="/" element={<Navigate to="/briefing" replace />} />
        <Route path="/chat" element={<>{engineering}{release && <RegisterProject />}<PersonalAgentPage /><NavLink className="button secondary" to="/projects/new">高级项目创建</NavLink></>} />
        <Route path="/projects/new" element={<ChatPage projectId={projectId} projects={projects} projectsLoading={projectsQuery.isLoading} />} />
        <Route path="/briefing" element={project?.metadata?.engineering ? <Engineering key={project.project_id} project={project} brief={{events,live:connection==='live' && !eventsQuery.error}} /> : <BriefingPage projectId={projectId} project={project} events={events} connection={connection} />} />
        <Route path={directoryPath} element={<DirectoryPage projects={projects} loading={projectsQuery.isLoading} />} />
        <Route path="/decisions" element={focus ? <DirectoryDestination key={JSON.stringify(focus)} focus={focus} surface="decision"/> : engineering || <DecisionsPage key={projectId} projectId={projectId}/>} />
        <Route path="/delivery" element={focus ? <DirectoryDestination key={JSON.stringify(focus)} focus={focus} surface="delivery"/> : <DeliveryPage key={projectId} projectId={projectId}/>} />
        <Route path="/workspace" element={<Navigate to={`/workspace/organization${projectId ? `?project=${projectId}` : ''}`} replace />} />
        <Route path="/workspace/:section" element={<WorkspacePage />} />
        <Route path="*" element={<Navigate to="/briefing" replace />} />
      </Routes>}
    </main>
    <footer className="app-footer"><span>CEO AGENT <b>V2</b></span><span>{release ? `本机 Kernel · ${release.content.slice(0, 12)}` : '本地可用版 · 非生产环境'}</span><span>状态来自服务端，不由界面推断</span></footer>
  </div>;
}
