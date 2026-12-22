import { useState } from 'react';
import type { FormEvent } from 'react';
import { Navigate, NavLink, useParams, useSearchParams } from 'react-router-dom';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { api, asList, errorMessage } from './api';

const sections = [
  ['organization', '组织', 'ORGANIZATION'],
  ['collaboration', '协作', 'COLLABORATION'],
  ['routines', 'Routine', 'ROUTINES'],
  ['memory', '记忆', 'MEMORY'],
  ['learning', '学习', 'LEARNING'],
  ['permissions', '权限', 'PERMISSIONS'],
  ['settings', '设置', 'SETTINGS'],
] as const;

const headings: Record<string, [string, string]> = {
  organization: ['组织与责任', '查看真实责任节点、上下级关系和局部任务依赖。'],
  collaboration: ['多角色协作', '议题、参与者与状态来自服务端；不生成模拟发言或虚假活动。'],
  routines: ['Routine 与定时', '手动运行沿用已保存的 Schedule；启用状态不会因查看页面而改变。'],
  memory: ['记忆与纠正', '按项目读取记忆，用户纠正生成新版本，旧版本保留并标记过期。'],
  learning: ['学习与评测', '候选 Playbook 必须通过真实确定性用例，失败结果不会显示为通过。'],
  permissions: ['权限模拟', '只检查授权结果，不执行目标动作，也不签发新权限。'],
  settings: ['设备与系统安全', '管理当前浏览器会话、本地备份、隔离恢复演练和新执行安全闸。'],
};

type NodeRecord = { node_id: string; title?: string; role?: string; status: string; parent_node_id?: string | null; version: number };
type TaskRecord = { task_id: string; title: string; status: string; dependencies?: string[] };
type Routine = { routine_id: string; name: string; enabled: boolean; version: number };
type Schedule = { schedule_id: string; routine_id: string; cron: string; timezone: string; enabled: boolean; next_run_at?: string | null };
type Memory = { memory_id: string; statement: string; scope_type: string; verification_status: string; version: number };
type Candidate = { candidate_id: string; title: string; status: string; proposed_steps: string[] };
type Suite = { suite_id: string; name: string };
type Collaboration = { collaboration_id: string; topic: string; status: string; participant_node_ids: string[] };
type Device = { device_id: string; name: string; platform: string; status: string; version: number };
type Backup = { backup_id: string; status: string; size_bytes?: number; last_restore_drill?: { status: string; rto_seconds_observed: number } };
type SystemStatus = { execution_enabled: boolean; database: string; environment: string };

function useList<T>(key: string, path: string, enabled = true) {
  const query = useQuery({ queryKey: [key, path], queryFn: () => api<T[] | { items: T[] }>(path), enabled });
  return { ...query, items: asList(query.data) };
}

function QueryError({ error }: { error: unknown }) {
  return error ? <div className="inline-alert error" role="alert">{errorMessage(error)}</div> : null;
}

function Empty({ children }: { children: React.ReactNode }) {
  return <div className="workspace-empty"><span aria-hidden="true">∅</span>{children}</div>;
}

function Organization({ projectId }: { projectId: string }) {
  const nodes = useList<NodeRecord>('responsibilities', `/api/v1/projects/${projectId}/responsibilities`);
  const tasks = useList<TaskRecord>('workspace-tasks', `/api/v1/projects/${projectId}/tasks`);
  return <div className="workspace-grid">
    <section className="panel workspace-panel"><div className="panel-heading"><div><span className="eyebrow">RESPONSIBILITY TREE</span><h2>责任层级</h2></div><span className="panel-count">{nodes.items.length.toString().padStart(2, '0')}</span></div>
      <QueryError error={nodes.error} />
      {nodes.isLoading ? <Empty>正在读取责任节点…</Empty> : nodes.items.length ? <ol className="record-list" aria-label="责任节点列表">{nodes.items.map((node) => <li key={node.node_id}><div><strong>{node.title || node.role || node.node_id}</strong><small>{node.role || '未命名角色'} · {node.status}</small></div><span>{node.parent_node_id ? `上级：${node.parent_node_id.slice(0, 8)}` : '根节点 · 无上级'}</span><code>{node.node_id.slice(0, 8)}</code></li>)}</ol> : <Empty>尚未生成责任节点。</Empty>}
    </section>
    <section className="panel workspace-panel"><div className="panel-heading"><div><span className="eyebrow">LOCAL DAG</span><h2>局部任务 DAG</h2></div><span className="panel-count">{tasks.items.length.toString().padStart(2, '0')}</span></div>
      <QueryError error={tasks.error} />
      {tasks.items.length ? <ol className="record-list" aria-label="局部任务 DAG">{tasks.items.map((task) => <li key={task.task_id}><div><strong>{task.title}</strong><small>{task.status}</small></div><span>{task.dependencies?.length ? `依赖 ${task.dependencies.map((id) => id.slice(0, 8)).join('、')}` : '无前置依赖'}</span></li>)}</ol> : <Empty>任务生成后，这里显示等效文字依赖图。</Empty>}
    </section>
  </div>;
}

function Collaborations({ projectId }: { projectId: string }) {
  const collaborations = useList<Collaboration>('collaborations', `/api/v1/projects/${projectId}/collaborations`);
  return <section className="panel workspace-panel"><div className="panel-heading"><div><span className="eyebrow">COLLABORATION TOPICS</span><h2>协作议题</h2></div><span className="panel-count">{collaborations.items.length.toString().padStart(2, '0')}</span></div>
    <QueryError error={collaborations.error} />
    <p className="workspace-note">消息与结论需打开后端记录核对；当前列表不推断参与者正在发言。</p>
    {collaborations.items.length ? <ol className="record-list">{collaborations.items.map((item) => <li key={item.collaboration_id}><div><strong>{item.topic}</strong><small>{item.participant_node_ids.length} 个参与者 · {item.status}</small></div><code>{item.collaboration_id.slice(0, 8)}</code></li>)}</ol> : <Empty>尚无协作议题。</Empty>}
  </section>;
}

function Routines({ projectId }: { projectId: string }) {
  const queryClient = useQueryClient();
  const routines = useList<Routine>('routines', `/api/v1/projects/${projectId}/routines`);
  const schedules = useList<Schedule>('schedules', `/api/v1/projects/${projectId}/schedules`);
  const mutation = useMutation({
    mutationFn: ({ path, body }: { path: string; body: Record<string, unknown> }) => api(path, { method: path.includes('/run') ? 'POST' : 'PATCH', body: JSON.stringify(body) }),
    onSuccess: async () => { await queryClient.invalidateQueries(); },
  });
  return <section className="panel workspace-panel"><div className="panel-heading"><div><span className="eyebrow">SCHEDULED WORK</span><h2>Routine 清单</h2></div><span className="panel-count">{routines.items.length.toString().padStart(2, '0')}</span></div>
    <QueryError error={routines.error || schedules.error || mutation.error} />
    {routines.items.length ? <ol className="record-list action-records">{routines.items.map((routine) => {
      const schedule = schedules.items.find((item) => item.routine_id === routine.routine_id);
      return <li key={routine.routine_id}><div><strong>{routine.name}</strong><small>{schedule ? `${schedule.cron} · ${schedule.timezone}` : '尚未创建 Schedule'} · {routine.enabled ? '已启用' : '未启用'}</small></div><div className="record-actions"><button className="button secondary" disabled={!schedule || mutation.isPending} onClick={() => mutation.mutate({ path: `/api/v1/routines/${routine.routine_id}`, body: { enabled: !routine.enabled, expected_version: routine.version } })}>{routine.enabled ? '停用' : '启用'}</button><button className="button primary" disabled={!schedule || mutation.isPending} onClick={() => mutation.mutate({ path: `/api/v1/routines/${routine.routine_id}/run`, body: {} })}>立即运行</button></div></li>;
    })}</ol> : <Empty>尚无 Routine；创建与排程需通过后端合同完成。</Empty>}
    <p className="workspace-note">定时执行只在本机服务运行时有效；电脑关机后的云端执行未验证。</p>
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
  return <section className="panel workspace-panel"><div className="panel-heading"><div><span className="eyebrow">VERSIONED MEMORY</span><h2>项目记忆</h2></div><span className="panel-count">{memories.items.length.toString().padStart(2, '0')}</span></div>
    <QueryError error={memories.error || correction.error} />
    {memories.items.length ? <ol className="record-list action-records">{memories.items.map((memory) => <li key={memory.memory_id}><div><strong>{memory.statement}</strong><small>{memory.scope_type} · {memory.verification_status} · v{memory.version}</small></div><button className="button secondary" onClick={() => { setEditing(memory); setStatement(memory.statement); }}>纠正</button></li>)}</ol> : <Empty>尚无可显示的项目记忆。</Empty>}
    {editing && <form className="workspace-form" onSubmit={(event) => { event.preventDefault(); correction.mutate(editing); }}><label htmlFor="memory-correction">纠正后的记忆</label><textarea id="memory-correction" rows={3} required value={statement} onChange={(event) => setStatement(event.target.value)} /><p>保存后旧版本过期，新版本以来源为用户纠正的 VERIFIED 状态保存。</p><button className="button primary" type="submit" disabled={!statement.trim() || correction.isPending}>保存纠正</button></form>}
  </section>;
}

function Learning({ projectId }: { projectId: string }) {
  const queryClient = useQueryClient();
  const candidates = useList<Candidate>('learning', `/api/v1/projects/${projectId}/learning`);
  const suites = useList<Suite>('evaluation-suites', `/api/v1/projects/${projectId}/evaluation-suites`);
  const evaluations = useList<Record<string, unknown>>('evaluations', `/api/v1/projects/${projectId}/evaluations`);
  const [suiteId, setSuiteId] = useState('');
  const evaluation = useMutation({
    mutationFn: (candidateId: string) => api(`/api/v1/learning/candidates/${candidateId}/evaluate`, { method: 'POST', body: JSON.stringify({ suite_id: suiteId || suites.items[0]?.suite_id }) }),
    onSuccess: async () => { await queryClient.invalidateQueries(); },
  });
  return <section className="panel workspace-panel"><div className="panel-heading"><div><span className="eyebrow">EVALUATION GATE</span><h2>候选与回归</h2></div><span className="panel-count">{evaluations.items.length.toString().padStart(2, '0')}</span></div>
    <QueryError error={candidates.error || suites.error || evaluation.error} />
    <div className="workspace-form inline-form"><label htmlFor="evaluation-suite">评测套件</label><select id="evaluation-suite" value={suiteId || suites.items[0]?.suite_id || ''} onChange={(event) => setSuiteId(event.target.value)} disabled={!suites.items.length}>{!suites.items.length && <option value="">暂无套件</option>}{suites.items.map((suite) => <option key={suite.suite_id} value={suite.suite_id}>{suite.name}</option>)}</select></div>
    {candidates.items.length ? <ol className="record-list action-records">{candidates.items.map((candidate) => <li key={candidate.candidate_id}><div><strong>{candidate.title}</strong><small>{candidate.status} · {candidate.proposed_steps.join(' → ')}</small></div><button className="button primary" disabled={!suites.items.length || evaluation.isPending || !['DRAFT', 'REJECTED'].includes(candidate.status)} onClick={() => evaluation.mutate(candidate.candidate_id)}>运行五类评测</button></li>)}</ol> : <Empty>尚无学习候选。</Empty>}
    <p className="workspace-note">自动评测结果未经人工抽验；发布、审批和回滚仍由后端状态机约束。</p>
  </section>;
}

function Permissions({ projectId }: { projectId: string }) {
  const nodes = useList<NodeRecord>('responsibilities', `/api/v1/projects/${projectId}/responsibilities`);
  const [nodeId, setNodeId] = useState('');
  const [capability, setCapability] = useState('artifact.read');
  const [resource, setResource] = useState(`project/${projectId}`);
  const check = useMutation({ mutationFn: (body: Record<string, unknown>) => api<{ decision: string; reason_code?: string; message?: string }>('/api/v1/permissions/check', { method: 'POST', body: JSON.stringify(body) }) });
  const submit = (event: FormEvent) => {
    event.preventDefault();
    check.mutate({ node_id: nodeId || nodes.items[0]?.node_id, capability, action: 'read', resource, params: {}, environment: 'local' });
  };
  return <section className="panel workspace-panel"><div className="panel-heading"><div><span className="eyebrow">DEFAULT DENY</span><h2>只读权限模拟</h2></div></div>
    <QueryError error={nodes.error || check.error} />
    <form className="workspace-form permission-form" onSubmit={submit}><label htmlFor="permission-node">责任节点</label><select id="permission-node" required value={nodeId || nodes.items[0]?.node_id || ''} onChange={(event) => setNodeId(event.target.value)}>{!nodes.items.length && <option value="">暂无节点</option>}{nodes.items.map((node) => <option key={node.node_id} value={node.node_id}>{node.title || node.role || node.node_id}</option>)}</select><label htmlFor="permission-capability">能力</label><input id="permission-capability" required value={capability} onChange={(event) => setCapability(event.target.value)} /><label htmlFor="permission-resource">资源路径</label><input id="permission-resource" required value={resource} onChange={(event) => setResource(event.target.value)} /><button className="button primary" type="submit" disabled={!nodes.items.length || check.isPending}>模拟权限检查</button></form>
    {check.data && <div className="permission-result" role="status"><strong>{check.data.decision}</strong><span>{check.data.reason_code || check.data.message || '服务端未提供补充原因'}</span></div>}
    <p className="workspace-note">此操作没有副作用；ALLOW 只代表当前精确参数通过检查，不代表动作已经执行。</p>
  </section>;
}

function Settings() {
  const queryClient = useQueryClient();
  const deviceId = sessionStorage.getItem('ceo-agent-device-id') || '';
  const devices = useList<Device>('devices', '/api/v1/identity/devices', Boolean(sessionStorage.getItem('ceo-agent-device-token')));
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
    <section className="panel workspace-panel"><div className="panel-heading"><div><span className="eyebrow">DEVICE SESSION</span><h2>设备与会话</h2></div></div><QueryError error={devices.error || register.error || revoke.error} />
      {!sessionStorage.getItem('ceo-agent-device-token') ? <div className="workspace-form"><p>当前标签页没有设备会话。注册后凭据仅保存在此标签页的会话存储中，不在界面显示。</p><button className="button primary" disabled={register.isPending} onClick={() => register.mutate()}>注册此浏览器</button></div> : devices.items.length ? <ol className="record-list">{devices.items.map((device) => <li key={device.device_id}><div><strong>{device.name}{device.device_id === deviceId ? '（当前）' : ''}</strong><small>{device.platform} · {device.status}</small></div>{device.device_id === deviceId && device.status === 'ACTIVE' && <button className="button secondary danger" disabled={revoke.isPending} onClick={() => revoke.mutate(device)}>撤销此设备</button>}</li>)}</ol> : <Empty>正在读取当前设备会话…</Empty>}
    </section>
    <section className="panel workspace-panel"><div className="panel-heading"><div><span className="eyebrow">LOCAL RECOVERY</span><h2>备份与恢复</h2></div><button className="button secondary" disabled={backup.isPending} onClick={() => backup.mutate()}>创建本地备份</button></div><QueryError error={backups.error || backup.error || restore.error} />
      {backups.items.length ? <ol className="record-list action-records">{backups.items.map((item) => <li key={item.backup_id}><div><strong>{item.backup_id.slice(0, 8)}</strong><small>{item.status}{item.size_bytes ? ` · ${item.size_bytes} bytes` : ''}</small></div><button className="button secondary" disabled={restore.isPending} onClick={() => restore.mutate(item.backup_id)}>隔离恢复演练</button></li>)}</ol> : <Empty>尚无本地备份。</Empty>}
      {restore.data && <div className="inline-alert neutral">恢复演练：{restore.data.status} · {restore.data.scope}</div>}<p className="workspace-note">当前备份未加密，仅用于本地隔离恢复；云端加密备份及 RPO／RTO 未验证。</p>
    </section>
    <section className="panel workspace-panel"><div className="panel-heading"><div><span className="eyebrow">EXECUTION SAFETY</span><h2>新执行安全闸</h2></div></div><QueryError error={status.error || pause.error} />
      <div className="workspace-form"><p>数据库：{status.data?.database || '读取中'} · 环境：{status.data?.environment || '读取中'}<br />当前状态：{status.data?.execution_enabled === false ? '已暂停新执行' : '允许新执行'}</p><button className="button secondary danger" disabled={!status.data || pause.isPending} onClick={() => pause.mutate()}>{status.data?.execution_enabled ? '暂停新执行' : '恢复新执行'}</button></div>
    </section>
  </div>;
}

export default function WorkspacePage() {
  const { section = 'organization' } = useParams();
  const [params] = useSearchParams();
  const projectId = params.get('project') || '';
  const heading = headings[section];
  if (!heading) return <Navigate to={`/workspace/organization${projectId ? `?project=${projectId}` : ''}`} replace />;
  return <div className="page workspace-page">
    <div className="page-heading"><div><p className="eyebrow"><span>05</span>ADVANCED WORKSPACE</p><h1>{heading[0]}</h1><p className="page-description">{heading[1]}</p></div></div>
    <nav className="workspace-tabs" aria-label="高级工作台分区">{sections.map(([id, label, en]) => <NavLink key={id} to={`/workspace/${id}${projectId ? `?project=${projectId}` : ''}`} className={({ isActive }) => isActive ? 'active' : ''}><span>{label}</span><small>{en}</small></NavLink>)}</nav>
    {!projectId ? <Empty>请先选择一个项目；设备与系统状态仍由本地服务提供。</Empty> : <>
      {section === 'organization' && <Organization projectId={projectId} />}
      {section === 'collaboration' && <Collaborations projectId={projectId} />}
      {section === 'routines' && <Routines projectId={projectId} />}
      {section === 'memory' && <Memories projectId={projectId} />}
      {section === 'learning' && <Learning projectId={projectId} />}
      {section === 'permissions' && <Permissions projectId={projectId} />}
      {section === 'settings' && <Settings />}
    </>}
  </div>;
}
