import { useEffect, useRef, useState } from 'react';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { useSearchParams, NavLink, useNavigate } from 'react-router-dom';
import { inaccessible, readFile, readProjects, type FileData } from '../office/records';
import { emptyDisplay, projectDisplay, type DisplaySnapshot } from './snapshot';
import { projectLabels } from '../projectLabels';
import vendor from './cyberdaddy-v2.html?raw';
import scriptUrl from './cyberdaddy-v2.js?url';
import './display.css';
import { assetProof, available, href, token } from '../directory/model';
import { destination, managerDestination, WarroomBrand, WarroomNavigation } from './WarroomShell';

type Detail = { kind: 'task' | 'agent' | 'event'; id: string };
const readOnly = { networkMode:'always', retry:false, gcTime:0, refetchOnWindowFocus:false, refetchOnReconnect:false } as const;
// The real Kernel forbids inline JavaScript. Reuse its existing same-origin CSP;
// the opaque child permits exactly the built static display script, no fetches.
const frameHtml = () => {
  const url=new URL(scriptUrl,window.location.origin).href;
  return vendor.replace('CEO_SCRIPT_URL',url).replace('CEO_SCRIPT_POLICY',url);
};

// An accepted order can have no file or several. Never pick a file by list order.
function singleDelivery(file:FileData, taskId:string) {
  const {project, tasks, artifacts, draft}=file;
  const run=tasks.find(row=>row.task_id===taskId&&!row.archived)?.currentRun;
  if(!run?.attempt_id||run.task_id!==taskId||!Array.isArray(run.artifact_ids)||run.artifact_ids.length!==1)return;
  const id=run.artifact_ids[0];
  if(typeof id!=='string'||!/^[-\w]+$/.test(id))return;
  const matches=artifacts.filter(a=>a?.artifact_id===id);
  if(matches.length!==1||matches[0].attempt_id!==run.attempt_id||
    (matches[0].project_id!==undefined&&matches[0].project_id!==project.project_id))return;
  if(project.engineering||draft){
    if(!draft||draft.project_id!==project.project_id)return;
    const proof=assetProof(draft,id,run.attempt_id);
    if(!proof?.reviewed||proof.task!==taskId)return;
  }
  return href(project.project_id,'asset',id,draft?token(draft):'');
}

export default function DisplayPage(){
  const [params,setParams] = useSearchParams();
  const navigate=useNavigate();
  const queryClient=useQueryClient();
  const [paused,setPaused]=useState(()=>window.matchMedia?.('(prefers-reduced-motion: reduce)').matches??false);
  const [speed,setSpeed]=useState(1);
  const [full,setFull]=useState(false);
  const [windowMode,setWindowMode]=useState(false);
  const speedRef=useRef(speed);speedRef.current=speed;
  const pauseRef=useRef(paused);pauseRef.current=paused;
  const surface=useRef<HTMLElement>(null);
  const [showList,setShowList]=useState(()=>window.matchMedia?.('(max-width: 760px)').matches??false);
  const [rechecking,setRechecking]=useState(false);
  const [detail,setDetail]=useState<Detail|null>(null);
  const [detailOpen,setDetailOpen]=useState(false);
  const frame=useRef<HTMLIFrameElement>(null);
  const latest=useRef<DisplaySnapshot>(emptyDisplay());
  const invalidatedFile=useRef<FileData|null>(null);
  const dialog=useRef<HTMLDialogElement>(null);
  const requestedId=params.get('project')||'';
  const list=useQuery({...readOnly,queryKey:['display','projects'],queryFn:({signal})=>readProjects(signal),
    // A file query owns normal polling. If no file can run, recover a transient
    // list failure/empty roster at low frequency; do not automatically retry denial.
    refetchInterval:q=>inaccessible(q.state.error)?false:
      q.state.error||!q.state.data?.some(p=>!requestedId||p.project_id===requestedId)?15000:false,
  });
  const rosterDenied=inaccessible(list.error);
  const projects=rosterDenied?[]:list.data||[];
  const labels=projectLabels(projects);
  const id=rosterDenied?'':requestedId||projects[0]?.project_id||'';
  const selectedProject=useRef(id);selectedProject.current=id;
  const project=projects.find(p=>p.project_id===id);
  const file=useQuery({...readOnly,queryKey:['display','file',id],queryFn:async({signal})=>{
      // The roster query owns both results AND errors. A background roster denial
      // must immediately clear names in the picker, not just the selected file.
      // A successful just-completed roster read may be shared for at most one second.
      const freshProjects=await queryClient.fetchQuery({...readOnly,queryKey:['display','projects'],
        queryFn:({signal:rosterSignal})=>readProjects(rosterSignal),staleTime:1000});
      if(signal.aborted)throw signal.reason;
      const current=freshProjects.find(p=>p.project_id===id);
      if(!current)throw new Error('Project no longer listed');
      return readFile(current,signal);
    },
    enabled:!!project&&!list.error, refetchInterval:q=>inaccessible(q.state.error)?false:15000});
  const failure=list.error||file.error;
  // Keep a healthy last-checked snapshot while a normal poll is in flight.
  // A failed authorization/data read, however, invalidates precisely that prior
  // snapshot until a new complete read succeeds (not just roster recovery).
  if(failure&&file.data)invalidatedFile.current=file.data;
  const needsNewFile=!!file.data&&invalidatedFile.current===file.data;
  // A denied or wrong-project response immediately clears the projection; a network
  // failure displays only the age of the last verified snapshot, never its active counts.
  const snapshot:DisplaySnapshot= inaccessible(failure) || (!project&&!!id&&list.isSuccess)
    ? emptyDisplay('denied')
    : failure || needsNewFile ? emptyDisplay('stale',file.data?.checked||null)
    : project?.status==='CANCELLED' ? emptyDisplay('cancelled')
    : !project ? emptyDisplay(list.isSuccess?'empty':'loading')
    : file.data?.project.project_id===id ? projectDisplay(file.data)
    : emptyDisplay();
  latest.current=snapshot;
  function sendMotion(){
    frame.current?.contentWindow?.postMessage({type:'ceo-display-speed',speed:speedRef.current},'*');
    frame.current?.contentWindow?.postMessage({type:'ceo-display-motion',paused:pauseRef.current},'*');
  }
  useEffect(()=>{sendMotion();},[paused,speed]);
  useEffect(()=>{
    function sync(){setFull(!!document.fullscreenElement);}
    function escape(event:KeyboardEvent){if(event.key==='Escape'&&!dialog.current?.open)setWindowMode(false);}
    document.addEventListener('fullscreenchange',sync);
    document.addEventListener('keydown',escape);
    return ()=>{
      document.removeEventListener('fullscreenchange',sync);
      document.removeEventListener('keydown',escape);
    };
  },[]);
  async function fullscreen(){
    if(windowMode){setWindowMode(false);return;}
    try {
      if(document.fullscreenElement)await document.exitFullscreen();
      else await surface.current?.requestFullscreen();
    } catch {if(!document.fullscreenElement)setWindowMode(true);}
  }
  function send(){
    frame.current?.contentWindow?.postMessage({type:'ceo-display-snapshot',snapshot:latest.current},'*');
  }
  useEffect(()=>{
    send();
    if(snapshot.state!=='fresh'){setDetail(null);setDetailOpen(false);return;}
    if(detail&&!(detail.kind==='agent'?snapshot.agents.some(a=>a.id===detail.id)
      :detail.kind==='task'?snapshot.tasks.some(t=>t.id===detail.id)
      :snapshot.events.some(e=>e.id===detail.id))){
      setDetail(null);setDetailOpen(false);
    }
  },[snapshot.state,snapshot.checked,id,file.data]);
  useEffect(()=>{setDetail(null);setDetailOpen(false);},[id]);
  useEffect(()=>{
    function receive(e:MessageEvent){
      if(e.source!==frame.current?.contentWindow||e.origin!=='null') return;
      if(e.data?.type==='ceo-display-escape'){
        if(!dialog.current?.open)setWindowMode(false);
        return;
      }
      if(e.data?.type==='ceo-display-ready'){sendMotion();send();return;}
      if(e.data?.type==='ceo-display-toggle-motion'&&Object.keys(e.data).length===1){
        setPaused(value=>!value);return;
      }
      // Fixed visual navigation only: no URLs, IDs, methods, payloads, or authority from the sandbox.
      if(e.data?.type==='ceo-warroom-route'){
        if(Object.keys(e.data).sort().join(',')!=='route,type')return;
        const target=destination(e.data.route,latest.current.state==='fresh'?id:'');
        // Project-scoped navigation must not silently select another project when stale or denied.
        if(target&&(latest.current.state==='fresh'||e.data.route==='projects'))navigate(target);
        return;
      }
      const d=e.data as Partial<Detail>&{type?:string};
      const s=latest.current;
      if(d.type!=='ceo-display-select'||s.state!=='fresh'||typeof d.id!=='string')return;
      if((d.kind==='agent'&&s.agents.some(a=>a.id===d.id))
        ||(d.kind==='task'&&s.tasks.some(t=>t.id===d.id))
        ||(d.kind==='event'&&s.events.some(x=>x.id===d.id))){
        setDetail({kind:d.kind,id:d.id});setDetailOpen(true);
      }
    }
    window.addEventListener('message',receive); return ()=>window.removeEventListener('message',receive);
  },[id,navigate]);
  useEffect(()=>{
    if(detailOpen&&!dialog.current?.open)dialog.current?.showModal();
    else if(!detailOpen&&dialog.current?.open)dialog.current.close();
  },[detailOpen]);
  function pick(value:string){setParams(value?{project:value}:{});setDetailOpen(false);}
  async function refresh(){
    setRechecking(true);
    try {
      const current=await list.refetch();
      if(selectedProject.current===id&&current.isSuccess&&current.data.some(p=>p.project_id===id)){
        await file.refetch({cancelRefetch:false});
      }
    } finally {setRechecking(false);}
  }
  const a=detail?.kind==='agent'?snapshot.agents.find(x=>x.id===detail.id):undefined;
  const t=detail?.kind==='task'?snapshot.tasks.find(x=>x.id===detail.id):undefined;
  const owners=t?.node?snapshot.agents.filter(x=>x.id===t.node):[];
  const owner=owners.length===1?owners[0]:undefined;
  const ownerName=owner&&owner.title!==owner.id&&!owner.title.startsWith('身份 …')?owner.title:undefined;
  const e=detail?.kind==='event'?snapshot.events.find(x=>x.id===detail.id):undefined;
  const base=id?'?project='+encodeURIComponent(id):'';
  const delivery=t?.accepted&&file.data?.project.project_id===id?singleDelivery(file.data,t.id):undefined;
  const briefLink='/briefing'+base;
  const deliveryLabel=project?.engineering||file.data?.draft?'查看这份复核记录':'查看这份交付';
  const deliveryLink=<NavLink to={delivery||'/delivery'+base}>
    {delivery?deliveryLabel:t?.accepted?'查看项目全部交付':'交付成果与证据'}
  </NavLink>;
  // Use the original directory's current-round focus verifier when an exact active
  // engineering order can be opened. Closed/archived tasks stay evidence only.
  const draft=snapshot.state==='fresh'?file.data?.draft:undefined;
  const managerLink=managerDestination(draft,id);
  const orderFocus=t&&draft?{kind:'order',project:id,id:t.id,round:token(draft)}:undefined;
  const taskLink=orderFocus&&draft&&available(draft,orderFocus)?href(id,'order',orderFocus.id,orderFocus.round)
    :briefLink+(t&&!project?.engineering?'&task='+encodeURIComponent(t.id):'');
  const agentProfile=a&&file.data?.nodes.find(node=>node.node_id===a.id&&!node.proposedActor)?.runtime_profile;
  const eventType=e&&file.data?.events.find(record=>record.event_id===e.id&&record.project_id===id)?.event_type;
  const focus=a?.tasks[0];
  const checked=snapshot.checked&&new Date(snapshot.checked).toLocaleTimeString('zh-CN',{hour12:false});
  const status=snapshot.state==='denied'?'项目不可访问，请核对权限'
    : snapshot.state==='cancelled'?'项目已取消'
    : snapshot.state==='stale'?'暂时无法更新项目记录'+(checked?'，上次更新 '+checked:'')
    : rechecking?'正在更新项目记录…':snapshot.state==='fresh'?'项目记录已更新 · '+checked
    : snapshot.state==='empty'?'暂无项目':'正在读取项目记录…';
  return <main ref={surface} className={'ceo-display-page'+(windowMode?' window-mode':'')} id="main-content" tabIndex={-1}>
    <a className="skip-link" href="#warroom-visual">跳到主要内容</a>
    <header className="warroom-route-header">
      <WarroomBrand project={id}/>
      <div className="project-select-wrap">
        <select aria-label="大屏项目" value={id} onChange={e=>pick(e.target.value)} disabled={!projects.length||inaccessible(list.error)}>
          {!project&&<option value={id}>{id?'当前项目不可用':'暂无项目'}</option>}
          {projects.map(p=><option value={p.project_id} key={p.project_id}>{labels.get(p.project_id)}</option>)}
        </select>
      </div>
      <WarroomNavigation project={id}/>
      <div className="ceo-display-toolbar">
        <button type="button" onClick={()=>void refresh()} disabled={list.isFetching||file.isFetching||rechecking}>{rechecking?'核实中…':'重新核实'}</button>
        <button type="button" onClick={()=>{setDetail(null);setDetailOpen(true);}} disabled={snapshot.state!=='fresh'}>全部记录</button>
        <button type="button" aria-label="动画倍速" aria-pressed={speed===3} onClick={()=>setSpeed(speed===1?3:1)}>×{speed}</button>
        <button type="button" aria-pressed={paused} onClick={()=>setPaused(value=>!value)}>{paused?'继续动画':'暂停动画'}</button>
        <button type="button" aria-pressed={full||windowMode} onClick={()=>void fullscreen()}>{full||windowMode?'退出全屏':'全屏'}</button>
      </div>
      {windowMode&&<span className="window-notice" role="note">浏览器未允许全屏，已铺满窗口</span>}
    </header>
    <output className={'ceo-display-source '+snapshot.state} role={snapshot.state==='denied'||snapshot.state==='stale'?'alert':'status'}>{status}</output>
    <iframe id="warroom-visual" key={JSON.stringify([id,snapshot.state==='denied'])} ref={frame} title="项目作战室画布"
      srcDoc={frameHtml()} sandbox="allow-scripts" onLoad={()=>{sendMotion();send();}} className={'ceo-display-frame'+(snapshot.agents.length<=7?' compact':'')}/>
    <footer className="ceo-display-footer">赛博老爸 / Cyber Daddy · MIT v2.0.0　作战室只用于查看项目记录。暂停动画不影响项目运行。</footer>
    {snapshot.state==='fresh'&&<details className="ceo-display-accessible" open={showList} onToggle={ev=>setShowList(ev.currentTarget.open)}><summary>查看记录列表 · {snapshot.agents.length} 位成员，{snapshot.tasks.length} 件工单</summary>
      <div><h2>项目成员</h2>{snapshot.agents.map(x=><button key={x.id} onClick={()=>{setDetail({kind:'agent',id:x.id});setDetailOpen(true);}}>{x.title} · {x.status} · {x.tasks.length} 件工单</button>)}</div>
      {!snapshot.agents.length&&<p>项目还没有登记成员</p>}
      <div><h2>工单</h2>{snapshot.tasks.map(x=><button key={x.id} onClick={()=>{setDetail({kind:'task',id:x.id});setDetailOpen(true);}}>{x.title} · {x.status}</button>)}</div>
      {!snapshot.tasks.length&&<p>项目暂时没有工单</p>}
      {snapshot.events.length>0&&<div><h2>最近动态</h2>{snapshot.events.map(x=><button key={x.id} onClick={()=>{setDetail({kind:'event',id:x.id});setDetailOpen(true);}}>{x.time} · {x.type}</button>)}</div>}
    </details>}
    <dialog ref={dialog} className="ceo-display-dialog" aria-label="项目记录" onClose={()=>setDetailOpen(false)}>
      <button type="button" className="ceo-display-close" onClick={()=>setDetailOpen(false)}>关闭</button>
      <h1>{a?.title||t?.title||e?.type||'项目记录'}</h1>
      {a&&<>
        <section className="display-record-section"><h2>负责什么</h2>
          <p>{a.title!==a.role&&<strong>{a.role} · </strong>}{a.duty}</p>
        </section>
        <section className="display-record-section"><h2>工单进展</h2>
          <p>{a.tasks.length?`分到 ${a.tasks.length} 件，复核通过 ${a.tasks.filter(x=>x.accepted).length} 件`:'暂未分到工单'}</p>
          {a.tasks.length>0&&<ul className="display-record-tasks">{a.tasks.map(x=><li key={x.id}>
            <button onClick={()=>setDetail({kind:'task',id:x.id})}><strong>{x.title}</strong><span>{x.status}</span></button>
          </li>)}</ul>}
        </section>
        {focus&&<section className="display-record-section"><h2>{focus.accepted?'复核结果':focus.active?'当前进展':'卡在哪一步'}</h2>
          <p>{!focus.accepted&&a.tasks.length>1&&<strong>{focus.title} · </strong>}{focus.accepted?'工单均已通过复核，用户验收需单独确认。':focus.checkpoint}</p>
        </section>}
      </>}
      {t&&<>
        <section className="display-record-section"><h2>谁负责</h2><p>{ownerName||'负责成员待确认'}</p></section>
        <section className="display-record-section"><h2>工单进展</h2>
          <p>{t.status}</p>
          {t.accepted?<p className="muted">用户验收需单独确认。</p>:<p>{t.checkpoint}</p>}
          {!t.accepted&&t.review!==t.status&&<p className="muted">{t.review||'暂无已核实的复核结果'}</p>}
        </section>
      </>}
      {e&&<section className="display-record-section"><h2>发生了什么</h2>
        {e.title!==e.type&&<p>{e.title}</p>}
        <p>{e.time==='—'?'时间待确认':new Date(e.at).toLocaleString('zh-CN',{hour12:false})}</p>
      </section>}
      {detailOpen&&!a&&!t&&!e&&<><h2>项目成员</h2>{snapshot.agents.map(x=><button key={x.id} onClick={()=>setDetail({kind:'agent',id:x.id})}>{x.title} · {x.status}</button>)}
        {!snapshot.agents.length&&<p>项目还没有登记成员</p>}
        <h2>工单</h2>{snapshot.tasks.map(x=><button key={x.id} onClick={()=>setDetail({kind:'task',id:x.id})}>{x.title} · {x.status}</button>)}
        {!snapshot.tasks.length&&<p>项目暂时没有工单</p>}
        <h2>最近动态</h2>{snapshot.events.map(x=><button key={x.id} onClick={()=>setDetail({kind:'event',id:x.id})}>{x.time} · {x.type}</button>)}
        {!snapshot.events.length&&<p>项目暂时没有动态</p>}</>}
      <h2 className="display-record-next">接下来可以查看</h2>
      <div className="warroom-detail-actions">
        {t?.accepted&&deliveryLink}
        <NavLink to={taskLink}>{taskLink!==briefLink?'打开完整工单':'查看项目简报'}</NavLink>
        <NavLink to={'/decisions'+base}>待我决定</NavLink>
        {managerLink?<NavLink to={managerLink}>本项目负责人对话</NavLink>:
          <span className="muted">负责人对话入口待确认。{taskLink!==briefLink&&<> <NavLink to={briefLink}>查看项目简报</NavLink></>}</span>}
        {!t?.accepted&&deliveryLink}
      </div>
      {detailOpen&&(agentProfile||t||e)&&<details className="display-record-technical" key={`${detail?.kind}:${detail?.id}`}>
        <summary>技术详情</summary>
        <p>记录来源 <code>Kernel</code></p>
        {agentProfile&&<p>角色类型 <code>{agentProfile.slice(0,300)}</code></p>}
        {t&&<p>工单编号 <code>{t.id}</code></p>}
        {e&&<><p>事件编号 <code>{e.id}</code></p>
          {eventType&&<p>事件类型 <code>{eventType.slice(0,300)}</code></p>}
          <p>记录时间 <code>{e.at}</code></p></>}
      </details>}
    </dialog>
  </main>
}
