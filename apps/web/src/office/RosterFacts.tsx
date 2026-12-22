import { useQueries } from '@tanstack/react-query';
import { accountStatus } from '../Engineering';
import { useDesk } from './desk';
import { agentLabel, draftOpening, nativeStatus, planningName, planningStep, planStage, readSeats, registeredRoles, registration } from './records';
import type { Seat } from './records';
import { Icon } from './Icon';

function counts(nodes: Seat[]) {
  const seats = nodes.filter(n => !n.proposedActor);
  return {
    total: seats.length,
    managers: seats.filter(n => n.runtime_profile === 'project_manager').length,
    workers: seats.filter(n => ['workflow_worker', 'explore_worker'].includes(n.runtime_profile)).length,
  };
}

// The directory needs a comparison, not full files, for the other visible projects.
export function SeatIndex() {
  const { projects, file, pick, stale } = useDesk();
  const current = file.project.project_id;
  const queries = useQueries({ queries: projects.map(({project_id: id}) => ({
    queryKey: ['office', 'seats', id, file.checked],
    queryFn: async ({signal}: {signal: AbortSignal}) => counts(await readSeats(id, signal)),
    enabled: id !== current && !stale, gcTime: 0, retry: false, refetchOnWindowFocus: false, networkMode: 'always' as const,
  })) });
  const rows = projects.map((p, i) => stale || queries[i].isError ? undefined :
    p.project_id === current ? counts([...file.nodes, ...file.earlierNodes]) : queries[i].data);
  const total = rows.reduce((n, r) => n + (r?.total ?? 0), 0);
  return <nav className="seat-index" aria-label="各项目正式责任席位">
    <h3>{projects.length} 个项目{rows.every(Boolean) ? ' · ' + total + ' 个正式责任席位' : ' · 正式责任席位'}</h3>
    <small>按历轮责任节点合计。本轮团队见项目名录。</small>
    {projects.map((p, i) => {
      const row = rows[i];
      const selected = p.project_id === current;
      const record = selected ? registration(file) : p.registered;
      return <button key={p.project_id} aria-pressed={selected} onClick={() => pick(p.project_id)}>
        <strong>{p.title}</strong>
        <small>{row ? `历轮 · 二级负责人 ${row.managers} · 三级 Worker ${row.workers}` +
          (row.total > row.managers + row.workers ? ` · 其他 ${row.total - row.managers - row.workers}` : '') :
          !stale && queries[i].isPending ? '正在核实席位…' : '席位未核实'}</small>
        {row && record && <small>建项登记 {registeredRoles(record).length} 个角色</small>}
        <Icon name="next"/>
      </button>;
    })}
  </nav>;
}

export function RoleRecords() {
  const { file, focus, stale } = useDesk();
  const { draft, events } = file;
  const registered = registration(file);
  const labels = registered && registeredRoles(registered);
  const receipt = events.find(e => e.event_type === 'ENGINEERING_REGISTERED');
  const opened = draftOpening(file);
  const stage = !stale && file.project.status === 'DRAFT' && planningName(planStage(file));
  const native = draft?.native;
  const planning = Object.entries(draft?.board?.roles ?? {}).filter(([key]) => key !== 'OWNER');
  const steps = new Map<string, {latest: string; count: number}>();
  for (const event of events) {
    const step = planningStep(event);
    if (!step) continue;
    const entry = steps.get(step);
    if (entry) entry.count++;
    else steps.set(step, {latest:event.event_id, count:1});
  }
  const proof = (id: string) => focus({ panel: 'proof', proof: id });
  return <>
    {registered === null && <p>建项登记信息未核实。</p>}
    {registered && labels && receipt && <section className="role-record" aria-label="建项登记">
      <h3>建项登记 · {labels.length} 个角色</h3>
      <ul>{labels.map((role,i) => <li key={i}>{role}</li>)}</ul>
      <p>{registered.rootLabel ? '根协调者为原登记显示名，其他角色未提供姓名。' : '登记记录未提供姓名。'}
        {!stale && draft?.stage === 'SCOPING' && !draft.revoked && !file.tasks.length && '当前在确认范围，尚未派单。'}</p>
      <button onClick={() => proof(receipt.event_id)}>查看登记回执<Icon name="next"/></button>
    </section>}
    {native && <section className="role-record" aria-label="原生团队">
      <h3>{stale ? '原生团队连接状态未核实' : nativeStatus(native)}</h3>
      {!stale && native.account && <p>本机独立登录 · {accountStatus[native.account.status] ?? '状态待核对'}
        {native.account.host_reuse === 'HOST_LOGIN_UNSUPPORTED' && ' · 宿主登录复用不可用'}</p>}
      {!!native.roles?.length && <>
        {(native.status !== 'CONNECTED' || stale) && <small>仅显示已有记录，当前接续未核实。</small>}
        <ul>{native.roles.map(({role,agent},i) => <li key={i}>{role} · {agentLabel(agent)}</li>)}</ul>
      </>}
    </section>}
    {!!planning.length && <section className="role-record" aria-label="规划角色">
      <h3>规划角色</h3>
      <ul>{planning.map(([key,role]) => {
        const agent = draft?.approval?.actors[key]?.agent;
        return <li key={key}>{role}{agent && ' · ' + agentLabel(agent)}</li>;
      })}</ul>
    </section>}
    {opened && <section className="role-record" aria-label="草案规划">
      <h3>本地草案 · 规划记录</h3>
      {stage && <p>当前阶段 · {stage}{!file.tasks.length && ' · 尚未派单'}</p>}
      <p>草案登记了牵头、执行和独立复核职责。只读接口未提供这份名单。草案派单时按工单建立 Worker 席位，不设二级负责人。</p>
      <div className="ds-buttons">
        <button onClick={() => proof(opened.event_id)}>查看草案登记<Icon name="next"/></button>
        {Array.from(steps, ([label, {latest, count}]) => <button key={label} onClick={() => proof(latest)}>
          {label} {count} 条<Icon name="next"/></button>)}
      </div>
      {!!steps.size && <small>按已采纳的记录计数，点击查看最近一条。记录数不代表人数。</small>}
    </section>}
  </>;
}
