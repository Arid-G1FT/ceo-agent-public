import { useEffect, useState } from 'react';
import type { Draft } from './Engineering';
import type { EventRecord } from './api';
import { RoundReceiptTrail } from './RoundReceiptTrail';
import { eventName } from './recordLabels';

const phase: Record<string, string> = {
  DISPATCHED:'已派，待领取', DEPENDENCY:'等待上游', CLAIMED:'已领，待开始', RUNNING:'执行中',
  SUBMITTED:'已交，独审未确认', DONE:'工单已完成', RETURNED:'独审退回', REWORK_REQUESTED:'要求整改',
};
const progressEvents = new Set(['HOST_RESULT_SUBMITTED','HOST_REVIEW_SUBMITTED','TASK_DONE','ATTEMPT_RESUMED']);
const time = (n:number) => Number.isFinite(n) && n > 0 ? new Date(n).toLocaleString('zh-CN') : '未知';
const validId = (id:string | undefined) => !!id && /^[a-z0-9_-]+$/i.test(id);
const after = (e:EventRecord, t?:string) => !!t && Date.parse(e.created_at) > Date.parse(t);

export function ProjectBrief({data, events, fresh, permitted, asOf}: {
  data:Draft; events:EventRecord[]; fresh:boolean; permitted:boolean; asOf:number;
}) {
  const board=data.board;
  const orders=board?.orders ?? [];
  const messages=board?.messages ?? [];
  const pending=messages.filter(m=>m.target==='OWNER' && ['RECORDED','DELIVERED'].includes(m.status));
  const closure=messages.filter(m=>m.sender==='OWNER' && m.status==='ANSWERED');
  const answered=messages.filter(m=>m.target==='OWNER' && ['ANSWERED','CLOSED'].includes(m.status));
  const belongs=(e:EventRecord, o:typeof orders[number])=>{
    const task=e.payload.task_id, attempt=e.payload.attempt_id;
    if ((task!=null && task!==o.task_id) || (attempt!=null && attempt!==o.attempt_id)) return false;
    return task===o.task_id || (!!o.attempt_id && attempt===o.attempt_id);
  };
  // Never infer the round from project ID alone; project IDs survive re-planning.
  const rows=[...new Map(events.filter(e=>e.project_id===data.project_id && (
    orders.some(o=>belongs(e,o)) || messages.some(m=>e.payload.record===m.id) ||
    (!!data.iteration?.id && e.payload.iteration===data.iteration.id)
  )).map(e=>[e.event_id,e])).values()].sort((a,b)=>Number(a.cursor??a.sequence??0)-Number(b.cursor??b.sequence??0));
  const round=data.iteration?.id;
  const key=round ? 'ceo:brief:seen:'+encodeURIComponent(data.project_id)+':'+encodeURIComponent(round) : null;
  const [previous]=useState<number|null>(()=>{ try {
    const raw=key ? localStorage.getItem(key) : null;
    const n=Number(raw); return raw && Number.isFinite(n) && n>0 ? n : null;
  } catch { return null; } });
  const cursor=Math.max(0,...rows.map(e=>Number(e.cursor??e.sequence??0)).filter(Number.isSafeInteger));
  useEffect(()=>{if (fresh && key && cursor>0) {
    try { const old=Number(localStorage.getItem(key)) || 0; if (cursor>old) localStorage.setItem(key,String(cursor)); } catch { /* storage unavailable */ }
  }},[key,cursor,fresh]);
  const trail=board?.receipt_trail;
  const scoped=trail?.schema===1 && trail.project_id===data.project_id &&
    trail.iteration_id===(data.iteration?.id ?? null) ? trail : undefined;
  const proved=(o:typeof orders[number], stage:string) => {
    if (!trail) return true; // compatibility with an earlier server; no trail is claimed
    const row=scoped?.orders.find(r=>r.task_id===o.task_id && r.attempt_id===(o.attempt_id ?? null));
    const proof = row?.steps[stage];
    return proof?.status==='RECORDED' && (stage!=='independent_review' || proof.ref===o.review_id);
  };
  // A link from an older board can open a record without proving this round passed.
  const reviewed=(o:typeof orders[number])=>{
    if (!fresh || !scoped || !o.attempt_id || !validId(o.review_id)) return false;
    const matches=scoped.orders.filter(r=>r.task_id===o.task_id);
    if (matches.length!==1 || matches[0].attempt_id!==o.attempt_id) return false;
    const {submission, independent_review:review}=matches[0].steps;
    return submission?.status==='RECORDED' && review?.status==='RECORDED'
      && review.reason==='INDEPENDENT_PASS' && review.ref===o.review_id;
  };
  const delivered=orders.filter(o=>o.deliveries.length || ['DONE','SUBMITTED'].includes(o.phase));
  const open=messages.filter(m=>m.status!=='CLOSED');
  const projectHold=open.some(m=>!m.task_id);
  const clear=orders.filter(o=>!o.hold && !o.waiting_for.length && ['DISPATCHED','CLAIMED','RUNNING'].includes(o.phase) &&
    !o.questions && !projectHold && !open.some(m=>m.task_id===o.task_id));
  const approval=['AWAITING_APPROVAL','CHANGE_APPROVAL'].includes(data.stage) && !!data.approval;
  const connected=!data.native || ['CONNECTED','BUSY'].includes(data.native.status);
  const canAnswer=connected && !data.revoked && board?.project_status!=='COMPLETED' &&
    Object.keys(board?.roles??{}).some(k=>k!=='OWNER');
  const actionable=fresh && permitted && !data.revoked;
  // Match the existing OrderBoard close action. A completed project may close a
  // retained question offline, but this never authorizes new execution.
  const canClose=actionable && (connected || board?.project_status==='COMPLETED') &&
    Object.keys(board?.roles??{}).some(k=>k!=='OWNER');
  const moments=rows.map(e=>Date.parse(e.created_at)).filter(Number.isFinite);
  return <section className="panel" aria-label="项目简报"><h2>项目简报</h2>
    <p>{fresh ? '当前已校对的快照' : '非实时，仅供核对'} · 账本快照读取时间 {time(asOf)} · 本轮可追溯事件覆盖 {moments.length ? time(Math.min(...moments))+' 至 '+time(Math.max(...moments)) : '未知'}</p>
    <p>{previous!==null ? '自上次查看，当前事件窗口中有 '+rows.filter(e=>Number(e.cursor??e.sequence??0)>previous).length+' 条新增记录。' :
      '没有本轮上次查看位置；不推断此前变化。'}</p>
    <h3>交付了什么</h3>
    {delivered.some(o=>o.phase==='DONE') && <p>工单完成后，用户验收需单独确认。</p>}
    {!delivered.length ? <p>尚无本轮可核对的交付。</p> : <ul>{delivered.map(o=><li key={o.task_id}>{o.title} ·
      {o.phase==='DONE' ? (reviewed(o) ? '独立复核通过' : '工单已完成，复核结果待核实') : phase[o.phase] ?? '状态未验证'}
      {actionable && proved(o,'submission') && o.deliveries.filter(validId).map(id=><span key={id}> · <a href={'/api/v1/artifacts/'+encodeURIComponent(id)+'/download'} download>下载产物 {id}</a></span>)}
      {actionable && o.phase==='DONE' && proved(o,'independent_review') && validId(o.review_id) && <> · <a href={'/api/v1/reviews/'+encodeURIComponent(o.review_id!)}>复核记录 {o.review_id}</a></>}
    </li>)}</ul>}
    <h3>哪些需要我决定</h3>
    {approval && <p>当前范围版本待批准。{fresh && <a href="#engineering-approval">查看方案与影响范围</a>}</p>}
    {!pending.length && !closure.length && !approval && <p>{board ? '本轮当前记录没有待我答复的问题。' : '尚无工单看板；待决策情况未验证。'}</p>}
    {pending.map(m=><div key={m.id}><strong>{actionable && m.text ? m.text : '有一项机主问题，详情以可信问答入口为准。'}</strong>
      <p>影响：{orders.find(o=>o.task_id===m.task_id)?.title ?? '项目范围待核对'}。选项与建议：以原提问为准，未结构化记录的不推断。</p>
      {fresh && canAnswer && <a href="#project-questions">去项目问答核对并答复</a>}
    </div>)}
    {!!closure.length && <div><h4>已获答复，待我确认闭环</h4>
      {closure.map(m=><div key={m.id}><p>{actionable && m.text ? m.text : '有一项由你发起的问题已获答复。'}</p>
        {actionable && m.answer && <p>{m.answer}</p>}</div>)}
      {canClose ? <a href="#project-questions">去项目问答核对并确认闭环</a> :
        <p>当前窗口不能确认闭环；记录保留，不会代为确认。</p>}
    </div>}
    {answered.map(m=>{
      const related=rows.filter(e=>after(e,m.answer_at) && orders.some(o=>o.task_id===m.task_id && belongs(e,o)));
      const progressed=related.some(e=>progressEvents.has(e.event_type) ||
        (e.event_type==='WORKBENCH_UPDATED' && e.payload.operation==='start'));
      return <p key={m.id}>{progressed ? '答复后已有执行回执（不等于完工）。' :
        related.some(e=>e.event_type==='HOST_ATTEMPT_CLAIMED') ? '答复后仅有领取回执，尚无实际开工或交付回执。' :
        '已记录答复；尚无答复后的执行回执可核对。'}</p>;
    })}
    <h3>接下来做什么</h3>
    <p>{!fresh ? '重连后核对本轮状态，不依据缓存安排执行。' : data.revoked ? '核对已撤销的授权，不继续执行。' :
      board?.project_status==='COMPLETED' ? (closure.length ? '本轮已完成；可核对已答复的原问答并确认闭环，不会重新开工。' : '查看本轮交付，核对复核结果和待确认事项。') :
      closure.length ? '核对原答复，再由提问人确认闭环；确认不是恢复执行的回执。' : pending.length || approval ? '处理上述待决定项，再核对原工单是否恢复。' :
      data.stage==='SCOPING' ? '核对规划范围。' : !orders.length ? '等待正式工单，以后台记录为准。' :
      orders.some(o=>o.phase==='SUBMITTED') ? '等待已提交工单的独立复核。' : '按下方工单状态推进；未收到执行回执不算开工。'}</p>
    {!connected && <p>原生执行通道未连接；即使网页能读取账本，也不能认定团队仍在执行。</p>}
    {fresh && projectHold && board?.project_status!=='COMPLETED' && <p>有尚未闭环的项目级问答；本轮暂停派发其他工单。</p>}
    {fresh && connected && (!!pending.length || !!closure.length) && !!clear.length && <p>未见同一阻塞的工单：{clear.map(o=>o.title).join('、')}。不代表正在执行。</p>}
    {scoped && <RoundReceiptTrail fresh={fresh} trail={scoped} titles={Object.fromEntries(orders.map(o=>[o.task_id,o.title]))}/> }
    <details><summary>工单、用量与可追溯事件</summary>
      {orders.map(o=><p key={o.task_id}>{o.title} · {board?.roles[o.receiver] ?? '执行席'} · {phase[o.phase] ?? o.phase} · {o.task_id}</p>)}
      {board?.measurement && <>
        <p>Worker 调用占用（非纯推理）：已配对样本峰值 {board.measurement.worker_peak ?? '未知'}，
          活动时段均值 {board.measurement.worker_mean_active ?? '未知'}，并集 {board.measurement.worker_union_seconds ?? '未知'} 秒。
          未归属 {board.measurement.unbound_calls}；重复冲突 {board.measurement.conflicts}；无记录号 {board.measurement.unidentified}。</p>
        {orders.map(o=>{const m=board.measurement?.orders[o.task_id]; return m && <p key={o.task_id}>
          {o.title} · 调用 {m.calls}，已知输入 / 输出 {m.known_input ?? '未知'} / {m.known_output ?? '未知'}；
          缺测 {m.unknown_calls} 次（已知预留 {m.unknown_reserve}，另有 {m.reserve_unreported} 笔预留缺测），
          拒绝 {m.rejected} 次；已配对调用覆盖 {time((m.first ?? 0)*1000)} 至 {time((m.last ?? 0)*1000)}，
          未配对 {m.untimed} 次。</p>;})}
      </>}
      <p>{board?.execution ? '执行请求 '+board.execution.requests+'；计入预算 '+board.execution.charged+' tokens，其中缺测预留 '+board.execution.unmeasured+'，不视为实测用量。' : '本轮执行用量未知。'}</p>
      <p>人工主动分钟、主对话推动、材料复用量、未记录的模型调用耗时：未知。下列仅为当前事件窗口内可绑定到本轮的记录。</p>
      <ul>{rows.map(e=><li key={e.event_id}>{time(Date.parse(e.created_at))} · {eventName(e.event_type)} · <code>{e.event_id}</code></li>)}</ul>
    </details>
  </section>;
}
