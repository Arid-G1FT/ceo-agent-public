import { Fragment, useEffect, useLayoutEffect, useRef, useState } from 'react';
import type { FormEvent, ReactNode } from 'react';
import { Link, Navigate, NavLink, useParams, useSearchParams } from 'react-router-dom';
import { useMutation, useQuery, useQueryClient, type UseQueryResult } from '@tanstack/react-query';
import ResponsibilityMap, { responsibilityTitle, type NodeRecord, type TaskRecord } from './ResponsibilityMap';
import { api, ApiError, asList, errorMessage } from './api';
import {
  directoryPath, openOrdinaryRole, ordinaryReadOptions, readOrdinaryRoles, readOrdinaryTasks, type Focus,
} from './directory/model';
import { Unavailable } from './directory/State';
import { taskState } from './recordLabels';
import { readEngineeringTeam } from './office/records';
import './WorkspaceReading.css';

const everyday = [
  { id: 'organization', title: '团队分工', description: '在分工图里选择一个角色，查看谁负责、向谁汇报。切到工单顺序，可以看一项工作要等哪些工单完成。' },
  { id: 'collaboration', title: '协作', description: '查看团队登记的议题、参与人数和处理进度。' },
] as const;

const management = [
  { id: 'routines', title: '定时工作', description: '查看安排好的重复工作，选择启用定时执行，或立即运行一次。' },
  { id: 'memory', title: '项目记忆', description: '查看系统记下的事实和偏好。发现有误时，选择「纠正」并保存准确的内容。' },
  { id: 'learning', title: '改进与测试', description: '查看团队提出的工作方法改进。选择一组测试，检查改动是否符合预期。' },
  { id: 'permissions', title: '权限检查', description: '选择一个角色，检查它能否读取指定内容。检查只返回结果，不读取内容、不发放权限。' },
  { id: 'settings', title: '设备与系统设置', description: '查看当前浏览器的设备会话、创建本地备份，或暂停新的任务执行。' },
] as const;

type Routine = { routine_id: string; name: string; enabled: boolean; version: number };
type Schedule = { schedule_id: string; routine_id: string; cron: string; timezone: string; enabled: boolean; next_run_at?: string | null };
type Memory = { memory_id: string; statement: string; scope_type: string; verification_status: string; version: number };
type Candidate = { candidate_id: string; title: string; status: string; proposed_steps: string[]; evaluation_run_id?: string };
type Suite = { suite_id: string; name: string };
type Evaluation = { run_id: string; status: string };
type Collaboration = { collaboration_id: string; topic: string; status: string; participant_node_ids: string[]; conclusion_status?: string };
type CollaborationRecord = { collaboration_id: string; project_id: string; initiator_task_id?: string };
type Device = { device_id: string; name: string; platform: string; status: string; version: number };
type Backup = { backup_id: string; status: string; size_bytes?: number; created_at?: string; last_restore_drill?: { status: string; rto_seconds_observed: number } };
type SystemStatus = { execution_enabled: boolean; database: string; environment: string };

function useList<T>(key: string, path: string, enabled = true) {
  const query = useQuery({ queryKey: [key, path], queryFn: () => api<T[] | { items: T[] }>(path), enabled });
  return { ...query, items: asList(query.data) };
}

function displayStatus(value: string, labels: Record<string, string> = {}) {
  const label = labels[value] ?? taskState(value);
  return label === value ? '状态待核对' : label;
}

function localTime(value: string | number | null | undefined) {
  if (value == null) return '';
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? '' : new Intl.DateTimeFormat('zh-CN', { dateStyle: 'medium', timeStyle: 'short' }).format(date);
}

function TechnicalDetails({ fields, children, onClose }: { fields?: readonly (readonly [string, ReactNode])[]; children?: ReactNode; onClose?: () => void }) {
  return <details className="workspace-technical" onToggle={onClose && (event => { if (!event.currentTarget.open) onClose(); })}>
    <summary>技术详情</summary>
    {fields && <dl>{fields.map(([label, value]) => <Fragment key={label}><dt>{label}</dt><dd><code>{value}</code></dd></Fragment>)}</dl>}
    {children}
  </details>;
}

function QueryError({ error, label }: { error: unknown; label: string }) {
  if (!error) return null;
  const status = error instanceof ApiError ? error.status : 0;
  const guidance = status === 401 || status === 403 ? '当前身份没有权限。'
    : status === 409 ? '记录状态有变化，请刷新后核对。' : '请稍后重试。';
  return <div className="inline-alert error" role="alert">
    <strong>{label}失败。</strong> {guidance}
    <TechnicalDetails><p>{errorMessage(error)}</p></TechnicalDetails>
  </div>;
}

function Empty({ children }: { children: ReactNode }) {
  return <p className="workspace-empty">{children}</p>;
}

function EngineeringOrganization({ projectId }: { projectId: string }) {
  const team = useQuery({
    queryKey: ['workbench', projectId, 'current-team'],
    queryFn: ({ signal }) => readEngineeringTeam(projectId, signal),
    retry: false, staleTime: 0, refetchOnMount: 'always',
  });
  const checking = !team.error && (team.fetchStatus !== 'idle' || !team.isFetchedAfterMount);
  const group = useRef<HTMLDivElement>(null);
  const chart = useRef<HTMLDivElement>(null);
  const previous = useRef<HTMLElement | null>(null);
  useLayoutEffect(() => {
    const host = group.current, pane = chart.current, focused = document.activeElement;
    if (!host || !pane) return;
    // Park keyboard focus before hiding stale controls. A user who moves away
    // during the request owns the new focus, even if this is the same round.
    if (checking && focused instanceof HTMLElement && pane.contains(focused)) {
      previous.current = focused;
      host.focus({ preventScroll: true });
    }
    pane.hidden = checking;
    if (!checking && previous.current) {
      const before = previous.current;
      previous.current = null;
      if (focused === host) {
        const target = pane.contains(before) ? before : pane.querySelector<HTMLElement>('[role="tab"][aria-selected="true"], a');
        target?.focus({ preventScroll: true });
      }
    }
  }, [checking]);
  const { nodes, tasks } = team.data ?? {};
  return <div ref={group} role="group" aria-label="本轮分工" tabIndex={-1}>
    {checking && <p role="status" className="workspace-empty">正在核对本轮分工…</p>}
    <div ref={chart}>
      {team.error ? <QueryError error={team.error} label="核对本轮分工" />
        : nodes && tasks && (nodes.length || tasks.length
          ? <ResponsibilityMap nodes={nodes} tasks={tasks} />
          : <Empty>本轮还没有派发工单。<Link to={'/briefing?' + new URLSearchParams({ project: projectId })}>查看本轮计划</Link></Empty>)}
    </div>
  </div>;
}

function Organization({ projectId }: { projectId: string }) {
  const nodes = useList<NodeRecord>('responsibilities', `/api/v1/projects/${projectId}/responsibilities`);
  const tasks = useList<TaskRecord>('workspace-tasks', `/api/v1/projects/${projectId}/tasks`);
  const availableNodes = nodes.isSuccess ? nodes.items : undefined;
  const availableTasks = tasks.isSuccess ? tasks.items : undefined;
  const hasRecords = Boolean(availableNodes?.length || availableTasks?.length);
  const waiting = nodes.isPending || tasks.isPending;
  const canDraw = hasRecords || (!waiting && (nodes.isSuccess || tasks.isSuccess));
  return <>
    <QueryError error={nodes.error} label="读取团队角色" />
    <QueryError error={tasks.error} label="读取工单" />
    {nodes.isPending && <Empty>正在读取团队角色…</Empty>}
    {tasks.isPending && <Empty>正在读取工单…</Empty>}
    {availableNodes?.length === 0 && availableTasks?.length === 0
      ? <Empty>这个项目还没有团队角色或工单。</Empty>
      : canDraw && <ResponsibilityMap nodes={availableNodes} tasks={availableTasks} />}
  </>;
}

export function DirectoryReadError({ name, query }: {
  name: string;
  query: Pick<UseQueryResult, 'error' | 'isFetching' | 'refetch'>;
}) {
  const denied = query.error instanceof ApiError && [401, 403].includes(query.error.status);
  return <p role="status">{denied ? `无权读取${name}，状态未知。` : `${name}读取失败，状态未知。`}
    {' '}<button type="button" disabled={query.isFetching} onClick={() => void query.refetch()}>重新核对</button>
  </p>;
}

function DirectoryOrganization({ focus }: { focus: Focus }) {
  const id = focus.project;
  const roles = useQuery({ ...ordinaryReadOptions, queryKey: ['directory-ordinary-roles', id, focus.round],
    queryFn: ({ signal }) => readOrdinaryRoles(id, signal),
  });
  const rolesChecked = roles.isFetchedAfterMount && roles.fetchStatus === 'idle';
  const selected = rolesChecked && roles.isSuccess
    ? roles.data.find(node => node.node_id === focus.id && openOrdinaryRole(node)) : undefined;
  const tasks = useQuery({ ...ordinaryReadOptions, queryKey: ['directory-ordinary-tasks', id, focus.round],
    queryFn: ({ signal }) => readOrdinaryTasks(id, signal),
    enabled: !!selected,
  });
  if (roles.isError) return <>
    <DirectoryReadError name="原负责人" query={roles} />
    <Link to={directoryPath}>返回跨项目目录</Link>
  </>;
  if (!rolesChecked || !roles.data) return <p role="status">正在核对原负责人…</p>;
  if (!selected) return <Unavailable />;
  const tasksChecked = tasks.isFetchedAfterMount && tasks.fetchStatus === 'idle' && tasks.isSuccess;
  return <>
    {tasks.isError && <DirectoryReadError name="关联工单" query={tasks} />}
    <ResponsibilityMap nodes={roles.data} tasks={tasksChecked ? tasks.data : undefined} focusRole={selected.node_id} />
    <Link to={directoryPath}>返回跨项目目录</Link>
  </>;
}

function OriginalCollaboration({ projectId, id, onSessionLost }: { projectId: string; id: string; onSessionLost: (error: ApiError) => void }) {
  const record = useQuery({
    queryKey: ['collaboration-record', projectId, id],
    queryFn: async ({ signal }) => {
      const data = await api<CollaborationRecord>(`/api/v1/collaborations/${encodeURIComponent(id)}`, { signal, cache: 'no-store' }).catch(error => {
        if (!signal.aborted && error instanceof ApiError && error.status === 401) onSessionLost(error);
        throw error;
      });
      if (data?.project_id !== projectId || data.collaboration_id !== id || data.initiator_task_id) {
        throw new Error('记录与当前项目或议题不一致。');
      }
      return data;
    },
    gcTime: 0, staleTime: 0, retry: false,
    refetchOnMount: 'always', refetchOnWindowFocus: 'always', refetchOnReconnect: 'always',
  });
  if (record.fetchStatus !== 'idle' || !record.isFetchedAfterMount) return <p role="status">正在读取协作原始记录…</p>;
  if (record.isError) return <QueryError error={record.error} label="读取协作原始记录" />;
  return record.isSuccess ? <pre className="workspace-original-record" tabIndex={0} aria-label="协作原始记录">{JSON.stringify(record.data, null, 2)}</pre> : null;
}

function CollaborationDetails({ item, projectId, onSessionLost }: { item: Collaboration; projectId: string; onSessionLost: (error: ApiError) => void }) {
  const [read, setRead] = useState(0);
  return <TechnicalDetails fields={[[ '议题编号', item.collaboration_id ], [ '议题状态', item.status ]]} onClose={() => setRead(0)}>
    <button className="button secondary" type="button" onClick={() => setRead(previous => previous + 1)}>
      {read ? '重新读取协作原始记录' : '打开协作原始记录'}
    </button>
    {read > 0 && <OriginalCollaboration key={read} projectId={projectId} id={item.collaboration_id} onSessionLost={onSessionLost} />}
  </TechnicalDetails>;
}

function Collaborations({ projectId }: { projectId: string }) {
  const [sessionError, setSessionError] = useState<ApiError>();
  const path = `/api/v1/projects/${encodeURIComponent(projectId)}/collaborations`;
  const collaborations = useQuery({
    queryKey: ['collaborations', path],
    queryFn: ({ signal }) => api<Collaboration[] | { items: Collaboration[] }>(path, { signal, cache: 'no-store' }),
    gcTime: 0, retry: false,
    refetchOnMount: 'always', refetchOnWindowFocus: 'always',
  });
  const items = !sessionError && collaborations.isFetchedAfterMount && collaborations.isSuccess ? asList(collaborations.data) : undefined;
  return <section className="panel workspace-panel">
    <div className="panel-heading"><h2>协作议题</h2></div>
    <QueryError error={collaborations.error} label="读取协作议题" />
    <QueryError error={sessionError} label="读取协作原始记录" />
    {!items && !sessionError && !collaborations.isError && <Empty>正在读取协作议题…</Empty>}
    {items?.length === 0 && <Empty>这个项目还没有协作议题。</Empty>}
    {!!items?.length && <>
      <p className="workspace-guidance">这里显示登记的参与人数和议题状态。如需核对发言或结论，可在技术详情中打开协作原始记录。</p>
      <ul className="record-list">{items.map(item => <li key={item.collaboration_id}>
        <div>
          <strong>{item.topic}</strong>
          <small>{item.participant_node_ids.length} 位参与者 · {displayStatus(item.status, { OPEN: '开放讨论', ESCALATED: '已提交裁决', RESOLVED: '已结题' })}</small>
          {item.status === 'RESOLVED' && <small>{item.conclusion_status === 'REVIEWED' ? '结论已有复核记录' : '结论待核验'}</small>}
          <CollaborationDetails item={item} projectId={projectId} onSessionLost={setSessionError} />
        </div>
      </li>)}</ul>
    </>}
  </section>;
}

function Routines({ projectId }: { projectId: string }) {
  const queryClient = useQueryClient();
  const routines = useList<Routine>('routines', `/api/v1/projects/${projectId}/routines`);
  const schedules = useList<Schedule>('schedules', `/api/v1/projects/${projectId}/schedules`);
  const [now, setNow] = useState(Date.now);
  const refreshRoutines = routines.refetch;
  const refreshSchedules = schedules.refetch;
  useEffect(() => {
    const timer = window.setInterval(() => {
      // The old time expires even if the next request is still in flight.
      setNow(Date.now());
      void refreshRoutines({ cancelRefetch: false });
      void refreshSchedules({ cancelRefetch: false });
    }, 30000);
    return () => window.clearInterval(timer);
  }, [refreshRoutines, refreshSchedules]);
  const mutation = useMutation({
    mutationFn: ({ path, body }: { path: string; body: Record<string, unknown> }) => api<{ status?: string }>(path, { method: path.includes('/run') ? 'POST' : 'PATCH', body: JSON.stringify(body) }),
    onSuccess: async () => { await queryClient.invalidateQueries(); },
  });
  const runStatus = mutation.variables?.path.endsWith('/run') ? mutation.data?.status : undefined;
  return <section className="panel workspace-panel">
    <div className="panel-heading"><h2>工作安排</h2></div>
    <QueryError error={routines.error} label="读取定时工作" />
    <QueryError error={schedules.error} label="读取运行安排" />
    <QueryError error={mutation.error} label={mutation.variables?.path.endsWith('/run') ? '手动运行' : '更新启用状态'} />
    {routines.isLoading && <Empty>正在读取定时工作…</Empty>}
    {routines.isSuccess && !routines.items.length && <Empty>这个项目还没有定时工作。设置好工作和运行时间后，就可在此启用或运行。</Empty>}
    {routines.items.length > 0 && <ul className="record-list action-records">{routines.items.map(routine => {
      const routineSchedules = schedules.isSuccess ? schedules.items.filter(item => item.routine_id === routine.routine_id) : [];
      // Manual runs use the most recently created schedule.
      const schedule = routineSchedules.at(-1);
      const active = routineSchedules.filter(item => item.enabled);
      const mixed = active.length > 0 && active.length < routineSchedules.length;
      const enabled = schedule ? active.length > 0 : routine.enabled;
      const toggle = (value: boolean) => mutation.mutate({ path: `/api/v1/routines/${routine.routine_id}`, body: { enabled: value, expected_version: routine.version } });
      const nextRun = active.reduce((earliest, item) => {
        const timestamp = Date.parse(item.next_run_at ?? '');
        return Number.isFinite(timestamp) ? Math.min(earliest, timestamp) : earliest;
      }, Infinity);
      return <li key={routine.routine_id}>
        <div>
          <strong>{routine.name}</strong>
          <small>{mixed ? `部分启用（${active.length}/${routineSchedules.length}）` : enabled ? '已启用' : '未启用'} · {schedule ? '已设置运行时间' : schedules.isLoading ? '正在读取运行安排' : schedules.isError ? '运行安排读取失败' : '尚未设置运行时间'}</small>
          {nextRun <= now && <small>有安排已到时间，正在等待最新运行记录</small>}
          {Number.isFinite(nextRun) && nextRun > now && <small>下次运行 <time dateTime={new Date(nextRun).toISOString()}>{localTime(nextRun)}</time>（此设备时间）</small>}
          {!!active.length && !Number.isFinite(nextRun) && <small>下次运行时间待更新</small>}
          <TechnicalDetails fields={[
            ['工作编号', routine.routine_id], ['记录版本', routine.version],
            ...(schedule ? [['排程编号', schedule.schedule_id], ['排程表达式', schedule.cron], ['排程时区', schedule.timezone]] as const : []),
          ]} />
        </div>
        <div className="record-actions">
          <button className="button secondary" disabled={!schedule || mutation.isPending} onClick={() => toggle(!enabled)}>{routineSchedules.length > 1 && '全部'}{enabled ? '停用' : '启用'}</button>
          {mixed && <button className="button secondary" disabled={mutation.isPending} onClick={() => toggle(true)}>全部启用</button>}
          <button className="button primary" disabled={!schedule || mutation.isPending} onClick={() => mutation.mutate({ path: `/api/v1/routines/${routine.routine_id}/run`, body: {} })}>立即运行</button>
        </div>
      </li>;
    })}</ul>}
    {runStatus && <p className="workspace-guidance" role="status">{runStatus === 'SUCCEEDED' ? '运行成功。生成的报告尚未经过人工抽查。' : `本次运行：${displayStatus(runStatus)}。`}</p>}
    <p className="workspace-note">定时执行需要本机服务保持运行。关机后的云端执行尚未验证。</p>
  </section>;
}

function Memories({ projectId }: { projectId: string }) {
  const queryClient = useQueryClient();
  const memories = useList<Memory>('memories', `/api/v1/projects/${projectId}/memories`);
  const [editing, setEditing] = useState<Memory>();
  const [statement, setStatement] = useState('');
  const correction = useMutation({
    mutationFn: (memory: Memory) => api(`/api/v1/memories/${memory.memory_id}/correct`, { method: 'POST', body: JSON.stringify({ statement, expected_version: memory.version }) }),
    onSuccess: async () => { setEditing(undefined); setStatement(''); await queryClient.invalidateQueries({ queryKey: ['memories'] }); },
  });
  return <section className="panel workspace-panel">
    <div className="panel-heading"><h2>已记录的内容</h2></div>
    <QueryError error={memories.error} label="读取项目记忆" />
    <QueryError error={correction.error} label="保存纠正" />
    {memories.isLoading && <Empty>正在读取项目记忆…</Empty>}
    {memories.isSuccess && !memories.items.length && <Empty>这个项目还没有记下可供查看的事实或偏好。</Empty>}
    {memories.items.length > 0 && <ul className="record-list action-records">{memories.items.map(memory => <li key={memory.memory_id}>
      <div>
        <strong>{memory.statement}</strong>
        <small>{displayStatus(memory.verification_status, { UNREVIEWED: '待核对', VERIFIED: '已核对', CONTESTED: '有冲突，待处理' })}</small>
        <TechnicalDetails fields={[[ '记忆编号', memory.memory_id ], [ '适用范围', memory.scope_type ], [ '记录版本', memory.version ], [ '核对状态', memory.verification_status ]]} />
      </div>
      <button className="button secondary" onClick={() => { setEditing(memory); setStatement(memory.statement); }}>纠正</button>
    </li>)}</ul>}
    {editing && <form className="workspace-form" onSubmit={(event) => { event.preventDefault(); correction.mutate(editing); }}>
      <label htmlFor="memory-correction">纠正后的记忆</label>
      <textarea id="memory-correction" rows={3} required value={statement} onChange={(event) => setStatement(event.target.value)} />
      <p>保存后，旧内容会保留并标为过期。新内容会标为由用户纠正确认。</p>
      <button className="button primary" type="submit" disabled={!statement.trim() || correction.isPending}>保存纠正</button>
    </form>}
  </section>;
}

function Learning({ projectId }: { projectId: string }) {
  const queryClient = useQueryClient();
  const candidates = useList<Candidate>('learning', `/api/v1/projects/${projectId}/learning`);
  const suites = useList<Suite>('evaluation-suites', `/api/v1/projects/${projectId}/evaluation-suites`);
  const evaluations = useList<Evaluation>('evaluations', `/api/v1/projects/${projectId}/evaluations`);
  const [suiteId, setSuiteId] = useState('');
  const evaluation = useMutation({
    mutationFn: (candidateId: string) => api<Evaluation>(`/api/v1/learning/candidates/${candidateId}/evaluate`, { method: 'POST', body: JSON.stringify({ suite_id: suiteId || suites.items[0]?.suite_id }) }),
    onSuccess: async () => { await queryClient.invalidateQueries(); },
  });
  return <section className="panel workspace-panel">
    <div className="panel-heading"><h2>改进建议</h2></div>
    <QueryError error={candidates.error} label="读取改进建议" />
    <QueryError error={suites.error} label="读取测试组" />
    <QueryError error={evaluations.error} label="读取测试记录" />
    <QueryError error={evaluation.error} label="运行测试" />
    {candidates.isLoading && <Empty>正在读取改进建议…</Empty>}
    {candidates.isSuccess && !candidates.items.length && <Empty>这个项目还没有待测试的改进建议。</Empty>}
    {candidates.items.length > 0 && <>
      <div className="workspace-form inline-form">
        <label htmlFor="evaluation-suite">测试组</label>
        <select id="evaluation-suite" value={suiteId || suites.items[0]?.suite_id || ''} onChange={(event) => setSuiteId(event.target.value)} disabled={!suites.items.length}>
          {!suites.items.length && <option value="">{suites.isLoading ? '正在读取…' : suites.isError ? '测试组暂不可用' : '暂无可用测试组'}</option>}
          {suites.items.map(suite => <option key={suite.suite_id} value={suite.suite_id}>{suite.name}</option>)}
        </select>
      </div>
      <ul className="record-list action-records">{candidates.items.map(candidate => {
        const result = evaluation.variables === candidate.candidate_id && evaluation.data?.status
          ? evaluation.data
          : evaluations.items.find(run => run.run_id === candidate.evaluation_run_id);
        return <li key={candidate.candidate_id}>
          <div>
            <strong>{candidate.title}</strong>
            <small>{displayStatus(candidate.status, { DRAFT: '待测试', REJECTED: '测试未通过', APPROVED: '已通过自动测试', PENDING_APPROVAL: '待审批', PUBLISHED: '已发布', RETIRED: '已停用' })}</small>
            {result && <small className="workspace-result" data-outcome={result.status} role="status">最近一次自动测试：{displayStatus(result.status, { FAILED: '未通过', PASSED: '已通过' })}</small>}
            <TechnicalDetails fields={[
              ['建议编号', candidate.candidate_id], ['步骤', candidate.proposed_steps.join(' → ')], ['建议状态', candidate.status],
              ...(result?.run_id ? [['测试编号', result.run_id]] as const : []),
            ]} />
          </div>
          <button className="button primary" disabled={!suites.items.length || evaluation.isPending || !['DRAFT', 'REJECTED'].includes(candidate.status)} onClick={() => evaluation.mutate(candidate.candidate_id)}>运行五类测试</button>
        </li>;
      })}</ul>
    </>}
    {evaluations.isSuccess && <p className="workspace-guidance">{evaluations.items.length ? `共 ${evaluations.items.length} 条测试记录。` : '尚无测试记录。'}</p>}
    <p className="workspace-note">自动测试结果未经人工抽查。发布仍需通过系统检查，涉及风险的改动还需审批。</p>
  </section>;
}

const defaultCapability = 'artifact.read';
const decisions: Record<string, string> = {
  ALLOW: '当前条件下可读取', DENY: '拒绝读取', REQUIRE_APPROVAL: '需要审批',
};
const permissionReasons: Record<string, string> = {
  RESOURCE_OUT_OF_SCOPE: '资源路径无效，或超出了该角色获准访问的范围。',
  CAPABILITY_NOT_DELEGATED: '该角色当前没有获授所选能力。',
  PARAMETERS_CHANGED: '检查条件与原授权不一致，需要重新审批。',
  INVALID_GRANT: '现有授权无效。',
  GRANT_REQUIRED: '当前条件下没有有效授权。',
};

function Permissions({ projectId }: { projectId: string }) {
  const nodes = useList<NodeRecord>('responsibilities', `/api/v1/projects/${projectId}/responsibilities`);
  const defaultResource = `project/${projectId}`;
  const [nodeId, setNodeId] = useState('');
  const [capability, setCapability] = useState(defaultCapability);
  const [resource, setResource] = useState(defaultResource);
  const check = useMutation({ mutationFn: (body: Record<string, unknown>) => api<{ decision: string; reason_code?: string; message?: string }>('/api/v1/permissions/check', { method: 'POST', body: JSON.stringify(body) }) });
  const selectedNode = nodes.items.find(node => node.node_id === nodeId) ?? nodes.items[0];
  const result = check.variables?.node_id === selectedNode?.node_id ? check.data : undefined;
  const submit = (event: FormEvent) => {
    event.preventDefault();
    check.mutate({ node_id: selectedNode?.node_id, capability, action: 'read', resource, params: {}, environment: 'local' });
  };
  return <section className="panel workspace-panel">
    <div className="panel-heading"><h2>测试角色的读取权限</h2></div>
    <QueryError error={nodes.error} label="读取团队角色" />
    <QueryError error={check.error} label="检查权限" />
    <form className="workspace-form" onSubmit={submit}>
      <label htmlFor="permission-node">要检查的角色</label>
      <select id="permission-node" required value={selectedNode?.node_id || ''} disabled={check.isPending || !selectedNode} onChange={(event) => { setNodeId(event.target.value); check.reset(); }}>
        {!nodes.items.length && <option value="">{nodes.isLoading ? '正在读取角色…' : nodes.isError ? '角色暂不可用' : '项目暂无角色'}</option>}
        {nodes.items.map(node => <option key={node.node_id} value={node.node_id}>{responsibilityTitle(node)}</option>)}
      </select>
      <p>{capability === defaultCapability && resource === defaultResource ? '将检查这个角色能否读取本项目的成果。' : '将使用下方填写的自定义条件。提交前请核对。'} 缺少有效授权时会提示审批或拒绝读取。</p>
      <details className="workspace-technical">
        <summary>技术详情与自定义条件</summary>
        <div className="workspace-permission-fields">
          <label htmlFor="permission-capability">能力名称</label>
          <input id="permission-capability" required value={capability} disabled={check.isPending} onChange={(event) => { setCapability(event.target.value); check.reset(); }} />
          <label htmlFor="permission-resource">资源路径</label>
          <input id="permission-resource" required value={resource} disabled={check.isPending} onChange={(event) => { setResource(event.target.value); check.reset(); }} />
        </div>
      </details>
      <button className="button primary" type="submit" disabled={!selectedNode || !capability.trim() || !resource.trim() || check.isPending}>模拟权限检查</button>
    </form>
    {result && <div className="permission-result" data-outcome={result.decision}>
      <div role="status">
        <strong>{decisions[result.decision] || '权限结果待核对'}</strong>
        <p>{permissionReasons[result.reason_code ?? ''] || (result.decision === 'ALLOW' ? '本次结果仅适用于刚检查的条件。' : '没有可显示的原因说明。')}</p>
      </div>
      <TechnicalDetails fields={[
        ['检查结果', result.decision],
        ...(result.reason_code ? [['原因代码', result.reason_code]] as const : []),
        ...(result.message ? [['服务端说明', result.message]] as const : []),
      ]} />
    </div>}
  </section>;
}

function Settings() {
  const queryClient = useQueryClient();
  const deviceId = sessionStorage.getItem('ceo-agent-device-id') || '';
  const registered = Boolean(sessionStorage.getItem('ceo-agent-device-token'));
  const devices = useList<Device>('devices', '/api/v1/identity/devices', registered);
  const backups = useList<Backup>('backups', '/api/v1/system/backups');
  const status = useQuery({ queryKey: ['system-status'], queryFn: () => api<SystemStatus>('/api/v1/system/status') });
  const refresh = async () => { await queryClient.invalidateQueries(); };
  const register = useMutation({
    mutationFn: () => api<{ device: Device; session_token: string }>('/api/v1/identity/devices', { method: 'POST', body: JSON.stringify({ name: 'CEO Agent 浏览器', platform: 'web' }) }),
    onSuccess: async (result) => {
      sessionStorage.setItem('ceo-agent-device-token', result.session_token);
      sessionStorage.setItem('ceo-agent-device-id', result.device.device_id);
      await refresh();
    },
  });
  const revoke = useMutation({
    mutationFn: (device: Device) => api(`/api/v1/identity/devices/${device.device_id}/revoke`, { method: 'POST', headers: { 'If-Match': String(device.version) }, body: '{}' }),
    onSuccess: async () => {
      await queryClient.cancelQueries({ queryKey: ['devices'] });
      sessionStorage.removeItem('ceo-agent-device-token');
      sessionStorage.removeItem('ceo-agent-device-id');
      queryClient.removeQueries({ queryKey: ['devices'] });
    },
  });
  const backup = useMutation({ mutationFn: () => api('/api/v1/system/backups', { method: 'POST', body: '{}' }), onSuccess: refresh });
  const restore = useMutation({ mutationFn: (id: string) => api<{ status: string; scope: string }>(`/api/v1/system/backups/${id}/restore-drill`, { method: 'POST', body: '{}' }), onSuccess: refresh });
  const pause = useMutation({ mutationFn: () => api('/api/v1/system/pause', { method: 'POST', body: JSON.stringify({ enabled: !status.data?.execution_enabled }) }), onSuccess: refresh });
  return <div className="workspace-grid">
    <section className="panel workspace-panel">
      <div className="panel-heading"><h2>浏览器设备</h2></div>
      <QueryError error={devices.error} label="读取设备" />
      <QueryError error={register.error} label="注册设备" />
      <QueryError error={revoke.error} label="撤销设备" />
      {!registered ? <div className="workspace-form">
        <p>此标签页尚未注册为设备。注册后，本次设备凭据仅保存在此标签页。</p>
        <button className="button primary" disabled={register.isPending} onClick={() => register.mutate()}>注册此浏览器</button>
      </div> : <>
        {devices.isLoading && <Empty>正在读取设备…</Empty>}
        {devices.isSuccess && !devices.items.length && <Empty>暂无可显示的设备。</Empty>}
        {devices.items.length > 0 && <ul className="record-list">{devices.items.map(device => <li key={device.device_id}>
          <div>
            <strong>{device.name}{device.device_id === deviceId ? '（当前）' : ''}</strong>
            <small>{displayStatus(device.status, { ACTIVE: '有效', REVOKED: '已撤销' })}</small>
            <TechnicalDetails fields={[[ '设备编号', device.device_id ], [ '设备平台', device.platform ], [ '记录版本', device.version ]]} />
          </div>
          {device.device_id === deviceId && device.status === 'ACTIVE' && <button className="button secondary danger" disabled={revoke.isPending} onClick={() => revoke.mutate(device)}>撤销此设备</button>}
        </li>)}</ul>}
      </>}
    </section>
    <section className="panel workspace-panel">
      <div className="panel-heading"><h2>备份与恢复</h2></div>
      <p className="workspace-guidance">本地备份未加密。可在隔离环境中演练恢复；云端加密备份、可恢复的数据范围和恢复耗时目标尚未验证。</p>
      <div className="workspace-form"><button className="button secondary" disabled={backup.isPending} onClick={() => backup.mutate()}>创建本地备份</button></div>
      <QueryError error={backups.error} label="读取备份" />
      <QueryError error={backup.error} label="创建本地备份" />
      <QueryError error={restore.error} label="隔离恢复演练" />
      {backups.isLoading && <Empty>正在读取本地备份…</Empty>}
      {backups.isSuccess && !backups.items.length && <Empty>尚无本地备份。</Empty>}
      {backups.items.length > 0 && <ul className="record-list action-records">{backups.items.map(item => {
        const createdAt = localTime(item.created_at);
        const drillStatus = item.last_restore_drill?.status;
        return <li key={item.backup_id}>
          <div>
            <strong>{createdAt ? `${createdAt} 创建的备份` : '本地备份'}</strong>
            <small>{displayStatus(item.status, { CREATED: '已创建', RESTORE_VERIFIED: '隔离恢复演练通过' })}</small>
            <small>{drillStatus ? `最近一次演练：${displayStatus(drillStatus)}` : '暂无恢复演练记录'}</small>
            <TechnicalDetails fields={[
              ['备份编号', item.backup_id], ['备份状态', item.status],
              ...(item.size_bytes == null ? [] : [['大小（字节）', item.size_bytes]] as const),
              ...(item.last_restore_drill ? [['演练耗时（秒）', item.last_restore_drill.rto_seconds_observed]] as const : []),
            ]} />
          </div>
          <button className="button secondary" disabled={restore.isPending} onClick={() => restore.mutate(item.backup_id)}>隔离恢复演练</button>
        </li>;
      })}</ul>}
      {restore.data?.status && <div className="inline-alert neutral" role="status">
        隔离恢复演练：{displayStatus(restore.data.status)}。演练未经过人工抽查。
        {restore.data.scope && <TechnicalDetails fields={[[ '演练范围', restore.data.scope ]]} />}
      </div>}
    </section>
    <section className="panel workspace-panel">
      <div className="panel-heading"><h2>新任务执行</h2></div>
      <QueryError error={status.error} label="读取执行状态" />
      <QueryError error={pause.error} label="更新执行状态" />
      <div className="workspace-form">
        <p>{status.data ? status.data.execution_enabled ? '允许新执行。需要暂时阻止新任务启动时，可暂停。' : '已暂停新执行。准备好继续时，可恢复。' : status.isError ? '当前执行状态无法确认。' : '正在读取执行状态…'}</p>
        {status.data && <TechnicalDetails fields={[[ '数据库', status.data.database ], [ '运行环境', status.data.environment ]]} />}
        <button className="button secondary danger" disabled={!status.data || pause.isPending} onClick={() => pause.mutate()}>{status.data?.execution_enabled === false ? '恢复新执行' : '暂停新执行'}</button>
      </div>
    </section>
  </div>;
}

export default function WorkspacePage({ engineering = false, directoryFocus }: { engineering?: boolean; directoryFocus?: Focus }) {
  const { section = 'organization' } = useParams();
  const [params] = useSearchParams();
  const projectId = params.get('project') || '';
  const search = projectId ? '?' + new URLSearchParams({ project: projectId }) : '';
  const managed = management.find(page => page.id === section);
  const page = managed ?? everyday.find(page => page.id === section);
  if (!page) return <Navigate to={`/workspace/organization${search}`} replace />;

  return <div className="page workspace-page" data-section={section}>
    <nav className="workspace-nav" aria-label="团队与项目管理">
      {everyday.map(item => <NavLink key={item.id} to={`/workspace/${item.id}${search}`}>{item.title}</NavLink>)}
      <details className="workspace-management" data-current={Boolean(managed)}>
        <summary>项目管理{managed && <small>当前：{managed.title}</small>}</summary>
        <div className="workspace-management-links">
          {management.map(item => <NavLink key={item.id} to={`/workspace/${item.id}${search}`}>{item.title}</NavLink>)}
        </div>
      </details>
    </nav>
    <div className="page-heading"><div><h1>{page.title}</h1><p className="page-description">{directoryFocus ? '核对所选负责人的原记录。' : page.description}</p></div></div>
    {!projectId ? <Empty><Link to="/workspace/directory">打开项目目录</Link>并选择一个项目后，即可在这里查看相关内容。</Empty> : <Fragment key={projectId}>
      {section === 'organization' && (directoryFocus ? <DirectoryOrganization focus={directoryFocus} /> : engineering
        ? <EngineeringOrganization projectId={projectId} />
        : <Organization projectId={projectId} />)}
      {section === 'collaboration' && <Collaborations projectId={projectId} />}
      {section === 'routines' && <Routines projectId={projectId} />}
      {section === 'memory' && <Memories projectId={projectId} />}
      {section === 'learning' && <Learning projectId={projectId} />}
      {section === 'permissions' && <Permissions projectId={projectId} />}
      {section === 'settings' && <Settings />}
    </Fragment>}
  </div>;
}
