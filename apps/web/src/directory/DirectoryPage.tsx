import { useOnline } from './State';
import { Link, useSearchParams } from 'react-router-dom';
import { useQuery } from '@tanstack/react-query';
import { api, ApiError, type Project, type Decision, type Artifact } from '../api';
import type { Draft } from '../Engineering';
import { assetProof, directoryPath, href, needsOwner, pendingDecision, token, validBoard } from './model';

const sections = { projects:'项目', inbox:'待我处理', team:'团队', assets:'交付证据' } as const;
type Section = keyof typeof sections;
function list<T>(v: T[] | {items:T[]}): T[] {
  const a=Array.isArray(v)?v:v?.items;
  if (!Array.isArray(a)) throw new Error('数据结构无法核对');
  return a;
}
type Read = {board?:Draft; decisions?:Decision[]; assets?:Artifact[]; unverified?:number};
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
  return {};
}
function ProjectRows({p,view,online}:{p:Project;view:Section;online:boolean}) {
  const q=useQuery({queryKey:['directory',p.project_id,view],queryFn:({signal})=>records(p,view,signal),staleTime:0,
    refetchOnMount:'always',refetchOnWindowFocus:'always',refetchOnReconnect:'always',refetchInterval:10000,retry:false,networkMode:'always'});
  const id=p.project_id,d=q.data?.board,b=d?.board;
  const link=(path:string)=>path+'?'+new URLSearchParams({project:id});
  const unavailable=!online || q.isError || !q.isFetchedAfterMount || !q.data;
  const error=!online?'离线，当前状态未知':q.error instanceof ApiError && [401,403].includes(q.error.status)?'无权读取，状态未知':q.isError?'读取失败，状态未知':'正在核对原记录';
  let content;
  if(unavailable) content=<p role="status">{error} <button type="button" onClick={()=>void q.refetch()} disabled={!online || q.isFetching}>重新核对</button></p>;
  else if(d?.revoked) content=<p>授权已撤回，只读；不提供处理入口。</p>;
  else if(view==='projects') content=<><p>{p.goal}</p><p>登记状态：{p.status}。状态不等于已经开工。</p><Link to={link('/briefing')}>本项目简报与原始回执</Link></>;
  else if(view==='assets') content=<>{!!q.data?.unverified && <p role="status">有 {q.data.unverified} 项交付的当前证据待核对，不提供文件入口。 <Link to={link('/briefing')}>核对本轮回执</Link></p>}{q.data?.assets?.length?<ul>{q.data.assets.map(a=><li key={a.artifact_id}><Link to={href(id,'asset',a.artifact_id,d?token(d):'')}>{a.name}</Link> · v{a.version} · {d ? assetProof(d,a.artifact_id,a.attempt_id)?.reviewed?'当前独立复核有回执':'提交有回执，独立复核待核对' : a.review_status||'未核验'}</li>)}</ul>:!q.data?.unverified && <p>本项目暂无交付证据记录。</p>}</>;
  else if(view==='team' && d && b) {
    const participants=Object.entries(b.roles).filter(([k])=>k!=='OWNER');
    content=participants.length?<ul>{participants.map(([key,name])=><li key={key}>{b.project_status==='COMPLETED'?name:
      <Link to={href(id,'role',key,token(d))}>{name}</Link>} <small>角色 {key}</small></li>)}</ul>:<p>本轮尚无登记成员。</p>;
  } else if(view==='team') content=<p>无工程角色通讯录。<Link to={link('/workspace/organization')}>查看本项目组织</Link></p>;
  else if(d && b) {
    const rows=b.messages.filter(needsOwner), approval=d.approval;
    const followUps=b.orders.filter(o=>!['DONE','CANCELLED'].includes(o.phase) && (o.hold ||
      ['DISPATCHED','RETURNED','REWORK_REQUESTED','SUBMITTED'].includes(o.phase)));
    content=<>{!rows.length && !approval && <p>本轮未查到待你处理的问答或批准项，不代表项目已完成。</p>}
      <ul>{approval && <li><Link to={href(id,'approval',approval.digest,token(d))}>核对本轮批准范围</Link></li>}
      {rows.map(m=><li key={m.id}><Link to={href(id,'message',m.id,token(d))}>{m.sender==='OWNER'?'确认答复':'答复原问题'} · {b.roles[m.sender==='OWNER'?m.target:m.sender]||'原成员'} · {m.id.slice(0,8)}</Link></li>)}</ul>
      {followUps.length>0 && <details><summary>可能需要跟进的工单（不计为待批准）</summary><ul>
        {followUps.map(o=><li key={o.task_id}><Link to={href(id,'order',o.task_id,token(d))}>{o.title}</Link> · {b.roles[o.receiver]||'负责人待核对'} · {o.phase}</li>)}</ul></details>}</>;
  } else {
    const rows=(q.data?.decisions||[]).filter(x=>pendingDecision(x,id));
    content=rows.length?<ul>{rows.map(x=><li key={x.decision_id}><Link to={href(id,'decision',x.decision_id)}>{String(x.requested_action?.title||x.reason||x.decision_type)} · {x.decision_id.slice(0,8)}</Link></li>)}</ul>:<p>本项目暂无未处理决策，不代表项目已完成。</p>;
  }
  return <article className="panel" aria-label={p.title} data-project={id}><h2>{p.title}</h2><small>项目 {id}</small>{content}</article>;
}
export function DirectoryPage({projects,loading}:{projects:Project[];loading:boolean}) {
  const [params]=useSearchParams(),raw=params.get('view')||'inbox',online=useOnline();
  const view=Object.prototype.hasOwnProperty.call(sections,raw)?raw as Section:undefined;
  return <section className="page" aria-label="跨项目目录"><h1>跨项目工作目录</h1><p>按项目查找原记录。这里只做导航，操作由原项目核验权限。</p>
    <nav aria-label="目录栏目">{Object.entries(sections).map(([k,label])=><Link className="button secondary" aria-current={view===k?'page':undefined} key={k} to={directoryPath+'?view='+k}>{label}</Link>)}</nav>
    {!view?<p role="alert">未知栏目，请选择上方入口。</p>:!online?<p role="alert">离线，无法核对各项目状态。</p>:loading?<p role="status">正在获取项目清单</p>:
    !projects.length?<p>当前实例尚无登记项目；不是“所有工作已完成”。</p>:projects.map(p=><ProjectRows key={p.project_id+':'+view} p={p} view={view} online={online}/>)}</section>;
}
