import { useOnline } from './State';
import { Link, useSearchParams } from 'react-router-dom';
import { useQuery } from '@tanstack/react-query';
import { api, ApiError, type Project, type Decision, type Artifact } from '../api';
import type { Draft } from '../Engineering';
import { projectLabels } from '../projectLabels';
import { assetTitle, taskState } from '../recordLabels';
import {
  assetProof, directoryPath, href, needsOwner, openOrdinaryRole, openOrdinaryTask, ordinaryHost,
  ordinaryReadOptions, ordinaryRound, pendingDecision, readOrdinaryRoles, readOrdinaryTasks, token, validBoard,
  type OrdinaryRole,
} from './model';

const sections = { projects:'项目', inbox:'待我处理', team:'团队', assets:'交付证据' } as const;
type Section = keyof typeof sections;
function list<T>(v: T[] | {items:T[]}): T[] {
  const a=Array.isArray(v)?v:v?.items;
  if (!Array.isArray(a)) throw new Error('数据结构无法核对');
  return a;
}
type Read = {board?:Draft; decisions?:Decision[]; assets?:Artifact[]; unverified?:number; roles?:OrdinaryRole[]};
async function records(p: Project, view: Section, signal: AbortSignal): Promise<Read> {
  const id=encodeURIComponent(p.project_id), opt={signal,cache:'no-store' as const};
  if(view==='assets' && !p.metadata?.engineering) {
    const assets=list(await api<Artifact[]|{items:Artifact[]}>(`/api/v1/projects/${id}/artifacts`,opt));
    if(assets.some(x=>!x?.artifact_id || !x.name)) throw new Error('无法核对交付身份');
    return {assets};
  }
  if(p.metadata?.engineering) {
    // No window capability in the directory. Private question text stays at the existing owner surface.
    const d=await api<Draft>(`/api/v1/workbench/projects/${id}`,opt);
    if(!validBoard(d,p.project_id)) throw new Error('无法核对项目或轮次');
    if(view==='assets' && !d.revoked) {
      const assets=list(await api<Artifact[]|{items:Artifact[]}>(`/api/v1/projects/${id}/artifacts`,opt));
      const deliveries = new Set(d.board!.orders.flatMap(o=>o.deliveries));
      if(assets.some(a=>!a?.artifact_id || !a.name || !a.attempt_id)) throw new Error('无法核对交付身份');
      const current=assets.filter(a=>!!assetProof(d,a.artifact_id,a.attempt_id));
      return {board:d,assets:current,unverified:[...deliveries].filter(id=>!current.some(a=>a.artifact_id===id)).length};
    }
    return {board:d};
  }
  if(view==='inbox') {
    const decisions=list(await api<Decision[]|{items:Decision[]}>(`/api/v1/decisions?project_id=${id}`,opt));
    if(decisions.some(x=>!x || x.project_id!==p.project_id || !x.decision_id || !x.status)) throw new Error('决策与本项目不符');
    return {decisions};
  }
  if (view === 'team' && ordinaryHost(p)) return { roles: await readOrdinaryRoles(p.project_id, signal) };
  return {};
}

type Field = [label: string, value: string | undefined];
type Entry = { key: string; label: string; to?: string; note?: string; fields?: Field[] };

const projectStates = new Set(['DRAFT', 'PLANNING', 'ACTIVE', 'PAUSED', 'COMPLETED', 'CANCELLED']);
const followUpStates = new Map([
  ['DISPATCHED', '待领取'], ['RETURNED', '已退回，等待重新领取'], ['REWORK_REQUESTED', '已要求整改'],
  ['SUBMITTED', '已提交，等待独立复核'], ['DEPENDENCY', '等待前置任务'], ['CLAIMED', '已领取'],
  ['RUNNING', '执行中'], ['EXPIRED', '领取已过期，等待处理'], ['FAILED', '执行失败'], ['SUSPENDED', '已暂停'],
]);
const decisionNames = new Map([
  ['APPROVAL', '批准请求'], ['REASSIGN', '更换负责人请求'], ['SCALE_DOWN', '撤销职责请求'], ['TERMINATE', '终止项目请求'],
]);

function distinctLabels<T extends { label: string }>(items: T[]) {
  const totals = new Map<string, number>(), positions = new Map<string, number>();
  for (const { label } of items) totals.set(label, (totals.get(label) ?? 0) + 1);
  return items.map(item => {
    const { label } = item;
    if (totals.get(label) === 1) return item;
    const position = (positions.get(label) ?? 0) + 1;
    positions.set(label, position);
    return { ...item, label: `${label}（第 ${position} 项）` };
  });
}

function Entries({ items }: { items: Entry[] }) {
  return <ul>{items.map(({ key, label, to, note }) => <li key={key}>
    {to ? <Link to={to}>{label}</Link> : label}{note && <> · {note}</>}
  </li>)}</ul>;
}

function Fields({ fields }: { fields: Field[] }) {
  return <dl className="record-fields">{fields.filter(([, value]) => !!value).map(([label, value]) =>
    <div key={label}><dt>{label}</dt><dd><code>{value}</code></dd></div>
  )}</dl>;
}

function stringValue(value: unknown) {
  return typeof value === 'string' ? value.trim() : '';
}

function decisionTitle(decision: Decision) {
  const choices = [decision.requested_action?.title, decision.requested_action?.summary, decision.reason];
  const title = choices.map(stringValue).find(value => value && !/^(?:[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+|[a-z]+(?:\.[a-z_]+)+)$/u.test(value));
  return title || decisionNames.get(decision.decision_type) || '查看待处理请求';
}

function memberName(roles: Record<string, string>, key: string, fallback: string) {
  const name = Object.hasOwn(roles, key) ? roles[key].trim() : '';
  if (name === '根协调者') return '项目协调人';
  if (name === '独立复核') return '独立复核人';
  return name && name !== key ? name : fallback;
}

function reviewText(asset: Artifact, proof?: ReturnType<typeof assetProof>) {
  if (asset.review_status === 'REJECTED') return '复核未通过';
  if (proof) return proof.reviewed ? '已有独立复核记录' : '已提交，独立复核待核对';
  if (asset.review_status === 'AI_REVIEWED') return 'AI 已复核，未经人工抽验';
  if (asset.review_status === 'APPROVED') return '已有批准记录';
  if (asset.review_status === 'IN_PROGRESS') return '正在复核';
  return '复核结果待核对';
}

function OrdinaryOrders({ project }: { project: Project }) {
  const id = project.project_id;
  const round = ordinaryRound(project);
  const query = useQuery({ ...ordinaryReadOptions, queryKey: ['directory-ordinary-tasks', id, round],
    queryFn: ({ signal }) => readOrdinaryTasks(id, signal),
  });
  if (query.isError) {
    const forbidden = query.error instanceof ApiError && [401, 403].includes(query.error.status);
    return <p role="status">{forbidden ? '无权读取，状态未知' : '待跟进工单读取失败，状态未知'}
      {' '}<button type="button" disabled={query.isFetching} onClick={() => void query.refetch()}>重新核对工单</button></p>;
  }
  if (!query.isFetchedAfterMount || !query.data) return <p role="status">正在核对待跟进工单</p>;
  const tasks = query.data.filter(openOrdinaryTask);
  if (!tasks.length) return <p>本项目暂无待跟进工单。</p>;
  if (!round) return <p role="status">待跟进工单所属计划待核对。</p>;
  const entries = distinctLabels<Entry>(tasks.map(task => ({
    key: task.task_id, label: task.title, to: href(id, 'task', task.task_id, round), note: taskState(task.status),
  })));
  return <details><summary>待跟进工单</summary><Entries items={entries} /></details>;
}

function ProjectRows({p,title,view,online}:{p:Project;title:string;view:Section;online:boolean}) {
  const round = ordinaryRound(p);
  const q=useQuery({queryKey:['directory',p.project_id,view,view === 'team' ? round : undefined],queryFn:({signal})=>records(p,view,signal),staleTime:0,
    refetchOnMount:'always',refetchOnWindowFocus:'always',refetchOnReconnect:'always',refetchInterval:10000,retry:false,networkMode:'always'});
  const id=p.project_id,d=q.data?.board,b=d?.board;
  const link=(path:string)=>path+'?'+new URLSearchParams({project:id});
  const unavailable=!online || q.isError || !q.isFetchedAfterMount || !q.data;
  const error=!online?'离线，当前状态未知':q.error instanceof ApiError && [401,403].includes(q.error.status)?'无权读取，状态未知':q.isError?'读取失败，状态未知':'正在核对原记录';
  let content;
  let technical: Entry[] = [];
  if(unavailable) content=<p role="status">{error} <button type="button" onClick={()=>void q.refetch()} disabled={!online || q.isFetching}>重新核对</button></p>;
  else if(d?.revoked) content=<p>授权已撤回，当前只能查看。</p>;
  else if(view==='projects') content=<><p>{p.goal}</p><p>登记状态：{projectStates.has(p.status) ? taskState(p.status) : '待核对'}</p><Link to={link('/briefing')}>查看项目简报和实际进度</Link></>;
  else if(view==='assets') {
    const assets = distinctLabels<Entry>((q.data?.assets ?? []).map(a => {
      const proof = d ? assetProof(d, a.artifact_id, a.attempt_id) : undefined;
      const work = b?.orders.find(o => o.task_id === proof?.task)?.title;
      return {
        key: a.artifact_id, label: assetTitle(a.name, work), to: href(id, 'asset', a.artifact_id, d ? token(d) : ''),
        note: [a.version && `版本 ${a.version}`, reviewText(a, proof)].filter(Boolean).join(' · '),
        fields: [['文件名', a.name], ['文件编号', a.artifact_id], ['版本', a.version], ['原始复核状态', a.review_status]],
      };
    }));
    technical = assets;
    content = <>{!!q.data?.unverified && <p role="status">有 {q.data.unverified} 项交付的当前证据待核对。 <Link to={link('/briefing')}>查看本轮记录</Link></p>}
      {assets.length ? <Entries items={assets} /> : !q.data?.unverified && <p>本项目暂无交付证据记录。</p>}</>;
  } else if(view==='team' && d && b) {
    const participants = distinctLabels<Entry>(Object.keys(b.roles).filter(key => key !== 'OWNER').map(key => ({
      key, label: memberName(b.roles, key, '团队成员'), to: b.project_status === 'COMPLETED' ? undefined : href(id, 'role', key, token(d)),
      fields: [['角色编号', key], ['登记名称', b.roles[key]]],
    })));
    technical = participants;
    content = participants.length ? <Entries items={participants} /> : <p>本轮尚无登记成员。</p>;
  } else if (view === 'team' && q.data?.roles) {
    const current = q.data.roles.filter(openOrdinaryRole);
    const participants = distinctLabels<Entry>(current.map(node => ({
      key: node.node_id, label: node.title, to: round ? href(id, 'node', node.node_id, round) : undefined,
      note: !node.parent_node_id && node.runtime_profile === 'project_manager' ? '项目负责人' : undefined,
      fields: [['角色编号', node.node_id], ['原始角色状态', node.status]],
    })));
    technical = participants;
    content = <>{!round && current.length > 0 && <p role="status">当前团队所属计划待核对。</p>}
      {participants.length ? <Entries items={participants} /> : <p>本项目暂无在任角色。</p>}
      <Link to={link('/workspace/organization')}>查看本项目团队</Link></>;
  } else if(view==='team') content=<p><Link to={link('/workspace/organization')}>查看本项目团队</Link></p>;
  else if(d && b) {
    const approval = d.approval;
    const messages = distinctLabels<Entry>(b.messages.filter(needsOwner).map(m => {
      const action = m.sender === 'OWNER' ? '确认答复' : '答复原问题';
      const member = memberName(b.roles, m.sender === 'OWNER' ? m.target : m.sender, '原成员');
      const work = b.orders.find(o => o.task_id === m.task_id)?.title;
      return { key: 'message-' + m.id, label: [action, member, work].filter(Boolean).join(' · '), to: href(id, 'message', m.id, token(d)),
        fields: [['问答编号', m.id], ['原始问答状态', m.status]] };
    }));
    const followUps = distinctLabels<Entry>(b.orders.filter(o => !['DONE', 'CANCELLED'].includes(o.phase) && (o.hold ||
      ['DISPATCHED', 'RETURNED', 'REWORK_REQUESTED', 'SUBMITTED'].includes(o.phase))).map(o => ({
        key: 'order-' + o.task_id, label: o.title, to: href(id, 'order', o.task_id, token(d)),
        note: [memberName(b.roles, o.receiver, '负责人待核对'), followUpStates.get(o.phase) ?? '状态待核对', o.hold && '有待解决的问题'].filter(Boolean).join(' · '),
        fields: [['工单编号', o.task_id], ['原始工单状态', o.phase]],
    })));
    technical = [...messages, ...followUps];
    const inbox = approval
      ? [{ key: 'approval', label: '查看本轮需要批准的工作', to: href(id, 'approval', approval.digest, token(d)) }, ...messages]
      : messages;
    content = <>{inbox.length ? <Entries items={inbox} /> : <p>本轮未查到待你答复的问题或待批准的工作。</p>}
      {followUps.length > 0 && <details><summary>可能需要跟进的工单</summary><Entries items={followUps} /></details>}</>;
  } else {
    const decisions = distinctLabels<Entry>((q.data?.decisions ?? []).filter(x => pendingDecision(x, id)).map(x => ({
      key: x.decision_id, label: decisionTitle(x), to: href(id, 'decision', x.decision_id),
      fields: [['请求编号', x.decision_id], ['原始请求类型', x.decision_type], ['原始请求状态', x.status],
        ['登记标题', stringValue(x.requested_action?.title)], ['登记摘要', stringValue(x.requested_action?.summary)], ['登记原因', x.reason]],
    })));
    technical = decisions;
    content = decisions.length ? <Entries items={decisions} />
      : <p>{ordinaryHost(p) ? '本项目暂无待决策请求。' : '本项目暂无需要你处理的请求。'}</p>;
  }
  return <article className="panel" aria-label={title} data-project={id}><h2>{title}</h2>
    {content}
    {online && view === 'inbox' && ordinaryHost(p) && <OrdinaryOrders project={p} />}
    <details className="record-details"><summary>技术详情</summary><div className="record-detail-body">
      <Fields fields={[[ '项目编号', id ], [ '原始登记状态', p.status ]]} />
      {technical.map(entry => entry.fields && <div key={entry.key}>
        <p>{entry.label}</p><Fields fields={entry.fields} />
      </div>)}
    </div></details>
  </article>;
}
export function DirectoryPage({projects,loading}:{projects:Project[];loading:boolean}) {
  const [params]=useSearchParams(),raw=params.get('view')||'inbox',online=useOnline();
  const view=Object.prototype.hasOwnProperty.call(sections,raw)?raw as Section:undefined;
  const labels = projectLabels(projects);
  return <section className="page" aria-label="跨项目目录"><h1>跨项目工作目录</h1><p>按项目查看待办、团队和交付。打开条目可核对所属项目的原记录。</p>
    <nav aria-label="目录栏目">{Object.entries(sections).map(([k,label])=><Link className="button secondary" aria-current={view===k?'page':undefined} key={k} to={directoryPath+'?view='+k}>{label}</Link>)}</nav>
    {!view?<p role="alert">未知栏目，请选择上方入口。</p>:!online?<p role="alert">离线，无法核对各项目状态。</p>:loading?<p role="status">正在获取项目清单</p>:
    !projects.length?<p>当前没有登记项目。</p>:projects.map(p=><ProjectRows key={p.project_id+':'+view} p={p} title={labels.get(p.project_id) ?? p.title} view={view} online={online}/>)}</section>;
}
