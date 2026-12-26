import { useRef, useState } from 'react';
import { useMutation } from '@tanstack/react-query';
import { api, errorMessage } from './api';

import type { Focus } from './directory/model';

type Order = {
  task_id: string; title: string; version: number; receiver: string; phase: string;
  attempt_id?: string; waiting_for: string[]; deliveries: string[]; questions: number;
  hold?: string; review_id?: string; rework?: { text: string };
  correction_origin?: {receiver: string; path: string; attempt_id: string; review_id: string; deliveries: string[]};
};
type Message = {
  id: string; sender: string; target: string; status: string;
  task_id?: string | null; text?: string; answer?: string; answer_at?: string;
};
export type AnswerReceipt = {
  id: string; sender: string; taskId?: string; answeredAt: string; windowUntil: string;
};
export type Communication = 'VERIFIED' | 'RECOVERY_REQUIRED' | 'UNAVAILABLE';
export type Board = {
  receipt_trail?: import('./RoundReceiptTrail').RoundTrail;
  measurement?: {worker_peak:number|null; worker_union_seconds:number|null; worker_mean_active:number|null;
    unbound_calls:number; unidentified:number; conflicts:number;
    orders:Record<string,{calls:number; known_input:number|null; known_output:number|null; unknown_calls:number;
      unknown_reserve:number; reserve_unreported:number; untimed:number; rejected:number; first:number|null; last:number|null}>};
  project_status: string; orders: Order[]; messages: Message[]; roles: Record<string, string>;
  archived_messages?: (Message & {from_role: string; to_role: string})[];
  requests: {task_id: string}[];
  execution?: {actor: string; status: string; requests: number; charged: number; reserved: number;
    unmeasured: number; blocked: boolean; failure?: string; isolated_review?: {task: string; reserved: number};
    pending_orders?: {task: string; actor: string; status: string; reserved: number}[];
    isolated_reviews?: {task: string; reserved: number}[]; isolated_close?: {task: string; reserved: number}} | null;
};
const phase: Record<string, string> = {
  DISPATCHED: '已派单，待领取', DEPENDENCY: '等待上游独立验收', CLAIMED: '已领单', RUNNING: '执行中',
  SUBMITTED: '已提交，待独立复核', RETURNED: '已退回，待重新领取', REWORK_REQUESTED: '已要求整改，待复核人退回',
  DONE: '独立复核通过', EXPIRED: '租约到期，禁止继续', FAILED: '执行失败', CANCELLED: '已取消', SUSPENDED: '已暂停',
};
const messageState: Record<string, string> = {
  RECORDED: '已记录，尚未送达', DELIVERED: '对方已确认收到', ANSWERED: '已答复，待发问人确认', CLOSED: '已闭环',
};

function messagePriority(m: Message) {
  if ((m.sender === 'OWNER' && m.status === 'ANSWERED') ||
      (m.target === 'OWNER' && ['RECORDED', 'DELIVERED'].includes(m.status))) return 0;
  return m.status === 'CLOSED' ? 2 : 1;
}

const nativeFailures: Record<string, string> = {
  ACCOUNT_CHANGED: '本机 Codex 账户或工作区已变化，请核对后重新连接。',
  ACCOUNT_UNVERIFIABLE: '无法核对本机 Codex 账户。', SIGN_IN_REQUIRED: '请先登录独立 Codex 配置。',
  OTHER_AUTH: '独立 Codex 配置使用了其他认证方式。', STATUS_UNAVAILABLE: '暂时无法读取独立 Codex 登录状态。',
  AUTH_REJECTED: 'Codex 上游拒绝本次授权，请核对独立登录。',
  CONNECTION_UNAVAILABLE: '本机 Codex 通道不可用。', UPSTREAM_UNAVAILABLE: 'Codex 上游连接失败。',
  TURN_OUTCOME_UNKNOWN: 'Codex 请求结果未知。请核对挂账，禁止重发。', TURN_FAILED: 'Codex 本次请求失败。',
  CONTEXT_COMPACTED: '上下文已压缩，本轮操作未生效。分页独审须从第一页重读。',
  USAGE_AMBIGUOUS: '本轮用量通知不一致，保留预留量，未执行本轮操作。',
};

export function nativeFailureLabel(code?: string | null) {
  return code ? nativeFailures[code] : undefined;
}

export function OrderBoard({ data, url, unlocked: windowUnlocked, unlockedUntil, available, headers, refresh,
  communication, onEnded, onAnswered, focus, disconnected = false, readOnly = false }: {
  focus?: Focus;
  onAnswered?: (receipt: AnswerReceipt) => void;
  disconnected?: boolean; readOnly?: boolean; communication?: Communication; onEnded: () => void;
  data: Board; url: string; unlocked: boolean; unlockedUntil?: string | null;
  available: boolean; headers: Record<string,string>; refresh: () => Promise<void>;
}) {
  const [draft, setDraft] = useState<Record<string,string>>({});
  const [target, setTarget] = useState(focus?.kind==='role' ? focus.id : '');
  const [notice, setNotice] = useState('');
  const pending = useRef(new Map<string,string>());
  const act = useMutation({
    mutationFn: async (body: Record<string,string | undefined>) => {
      const id = JSON.stringify(body);
      const key = pending.current.get(id) || crypto.randomUUID();
      pending.current.set(id, key);
      const session = body.action === 'unlock' || body.action === 'lock';
      const result = await api<Message | undefined>(url + (session ? '/' + body.action : '/messages'), {method:'POST', headers,
        body: JSON.stringify(session ? {} : {...body, key})});
      pending.current.delete(id);
      if (body.action === 'answer' && focus?.kind === 'message' && focus.id === body.message_id &&
          unlockedUntil && result?.id === focus.id && result.status === 'ANSWERED' && result.target === 'OWNER' &&
          (result.task_id ?? undefined) === body.task_id && result.answer === body.text && result.answer_at &&
          data.messages.some(m => m.id === focus.id && m.sender === result.sender && m.target === 'OWNER')) {
        onAnswered?.({id: result.id, sender: result.sender, taskId: body.task_id,
          answeredAt: result.answer_at, windowUntil: unlockedUntil});
      }
    },
    onMutate: () => setNotice(''),
    onSuccess: (_, body) => {
      if (body.action === 'lock') onEnded();
      if (body.action === 'request_claim') setNotice('领单提醒已记录，等待执行者本人领取。');
      if (body.action === 'return_order') setNotice('整改要求已记录。原交付保留，须由复核人退回。');
      if (body.action === 'ask') setDraft(d => ({...d, ask:''}));
      if (body.action === 'close') setNotice('项目问答已闭环。');
    },
    onSettled: refresh,
  });
  const busy = act.isPending;
  const unlocked = windowUnlocked && !readOnly;
  const completed = data.project_status === 'COMPLETED';
  const editor = (name: string, label: string) => <textarea rows={2} aria-label={label} value={draft[name] || ''}
    maxLength={2000} onChange={e => setDraft({...draft, [name]: e.target.value})} />;
  const participants = Object.entries(data.roles).filter(([key]) => key !== 'OWNER');
  const ledger = data.execution;
  const orders=focus ? data.orders.filter(o=>focus.kind==='order' && o.task_id===focus.id):data.orders;
  const messages=focus ? data.messages.filter(m=>focus.kind==='message' ? m.id===focus.id : focus.kind==='role' && ((m.sender===focus.id && m.target==='OWNER') || (m.sender==='OWNER' && m.target===focus.id))) :data.messages;
  const issue = nativeFailureLabel(ledger?.failure);
  return <>
    {!focus && !readOnly && ledger && <>
      <p>原生执行已请求 {ledger.requests} 次 · 已计入预算 {ledger.charged} tokens，其中 {ledger.unmeasured} 按缺测预留计入</p>
      {(ledger.isolated_reviews ?? (ledger.isolated_review ? [ledger.isolated_review] : [])).map(r =>
        <p key={r.task}>已隔离中断的独审 · 工单 {r.task} · 用量未知，保留 {r.reserved} 预留量。该次请求无有效结论。</p>)}
      {ledger.isolated_close && <p>已隔离中断的问答确认 · 工单 {ledger.isolated_close.task} · 用量未知，保留 {ledger.isolated_close.reserved} 预留量。原问答已答复、未闭环。</p>}
      {ledger.pending_orders?.length ? <ul aria-label="待核对的并行工单">
        {ledger.pending_orders.map(o => <li key={o.task+':'+o.actor}>
          {data.roles[o.actor] ?? o.actor} · 工单 {o.task} · {o.status === 'RESERVED' ? '等待执行回执' : o.status === 'OVER_LIMIT' ? '超出当轮预算' : '异常回执待核对'} · 预留 {o.reserved} tokens，禁止重发。
        </li>)}
      </ul> : ledger.status === 'RESERVED' ? <p role="status">{data.roles[ledger.actor]} 预留 {ledger.reserved} tokens，等待终态，禁止重发。</p>
        : ledger.status === 'RECONCILE' ? <p role="alert">当前工单已暂停。需核对异常回执或中断的写入，禁止重发。</p>
        : issue ? <p role="alert">{issue}</p>
        : ledger.blocked ? <p role="alert">执行预算不足，已停在当前工单。需核对预算与用量。</p>
        : ledger.status === 'REJECTED' && <p role="alert">{data.roles[ledger.actor] ?? '原执行人 ' + ledger.actor.slice(0, 12)} 最近一次操作未通过校验，须核对当前状态后继续。</p>}
    </>}
    {!!orders.length && <>
      <h2>{readOnly ? '只读工单进度' : '正式工单'} · 验收通过 {data.orders.filter(o => o.phase === 'DONE').length} / {data.orders.length}</h2>
      <ol>{orders.map(o => <li key={o.task_id}>
        <strong>{o.title} · {data.roles[o.receiver] ?? (o.phase === 'DONE' ? '原执行人 ' + o.receiver.slice(0, 12) : '执行人待核对')} · v{o.version}</strong> <span>{phase[o.phase] || o.phase}</span>
        {!!o.waiting_for.length && <p>等待 {o.waiting_for.map(id => data.orders.find(t => t.task_id === id)?.title || id).join('、')}</p>}
        {o.hold && <p role="alert">暂停执行 · 复议 {o.hold}</p>}
        {!!o.questions && <p>待闭环问题 {o.questions} 条</p>}
        {unlocked && o.rework && <p role="alert">整改要求　{o.rework.text}</p>}
        {!completed && !disconnected && unlocked && !o.hold && ['DISPATCHED','RETURNED'].includes(o.phase) &&
          <button className="button secondary" disabled={busy || data.requests.some(r => r.task_id === o.task_id)}
            onClick={() => act.mutate({action:'request_claim', task_id:o.task_id})}>提醒本人领单</button>}
        {!completed && !disconnected && unlocked && o.phase === 'SUBMITTED' && <details><summary>退回工单整改</summary>
          {editor(o.task_id, '工单整改原因')}
          <button className="button secondary" disabled={busy || !draft[o.task_id]?.trim()}
            onClick={() => act.mutate({action:'return_order', task_id:o.task_id, attempt_id:o.attempt_id,
              text:draft[o.task_id]})}>要求整改</button></details>}
        {o.correction_origin && <>
          <p>原单纠错 · 仅限 {o.correction_origin.path}</p>
          {!readOnly && <details><summary>原签收记录 · 只读</summary>
            原作者 {o.correction_origin.receiver.slice(0, 12)} · 原文件 {o.correction_origin.path}
            <br/>领取记录 {o.correction_origin.attempt_id}<br/>产物 {o.correction_origin.deliveries.join('、')}
            <br/>复核记录 {o.correction_origin.review_id}</details>}
        </>}
        {!readOnly && <details><summary>{o.correction_origin ? '本次纠错与交付记录' : '工单与交付记录'}</summary>工单 {o.task_id}<br/>领取记录 {o.attempt_id || '尚无'}
          <br/>产物 {o.deliveries.join('、') || '尚无'}<br/>复核记录 {o.review_id || '尚无'}</details>}
      </li>)}</ol>
    </>}
    {!readOnly && !!participants.length && <section id="project-questions" aria-label="项目问答">
      <h2>项目问答</h2>
      {unlocked && unlockedUntil && <p>当前窗口沟通有效至 {new Date(unlockedUntil).toLocaleString()}　
        {communication === 'VERIFIED' && <button className="button secondary" disabled={busy}
          onClick={() => act.mutate({action:'lock'})}>结束本窗口沟通</button>}</p>}
      {disconnected && !completed && <p>原生通道未连接，接续前暂停新提问、答复、确认、退回和领单提醒。</p>}
      {!focus && unlocked && !!data.archived_messages?.length && <details>
        <summary>原团队问答 · 只读留档 {data.archived_messages.length} 条</summary>
        <p>原席位已更换，记录保留原状态。未解决的问题请向当前人员重新提问。</p>
        <ol>{data.archived_messages.map(m => <li key={m.id}>
          <strong>{m.from_role} → {m.to_role} · {messageState[m.status]}</strong>
          <p>{m.text}</p>{m.answer && <p>答复　{m.answer}</p>}
        </li>)}</ol>
      </details>}
      {!unlocked ? <p>
        {communication ? '本窗口尚未确认机主身份' : '机主窗口未解锁'} · 待闭环 {data.messages.filter(m => m.status !== 'CLOSED').length} 条　
        {communication === 'UNAVAILABLE' ? '请先核对本轮项目与本机连接。' : <>
          {communication && '仅在无法确认身份时使用 Windows Hello。恢复身份只用于项目沟通，不批准实施。'}
          <button className="button secondary" disabled={!available || busy}
            onClick={() => act.mutate({action:'unlock'})}>{communication ? '恢复本人身份' : '本人验证并解锁沟通'}</button>
        </>}
      </p> :
        (!focus || focus.kind==='role') && !completed && !disconnected && <form onSubmit={e => { e.preventDefault(); act.mutate({action:'ask', target, text:draft.ask}); }}>
          <label>提问对象　<select value={target} disabled={focus?.kind==='role'} onChange={e => setTarget(e.target.value)}>
            <option value="">选择角色</option>{participants.map(([id,name]) => <option key={id} value={id}>{name}</option>)}
          </select></label>{editor('ask','要问的问题')}
          <button className="button primary" disabled={!target || busy || !draft.ask?.trim()}>提交问题</button>
        </form>}
      {unlocked && notice && <p role="status">{notice}</p>}
      {unlocked && <ol>{[...messages].sort((a, b) => messagePriority(a) - messagePriority(b)).map(m => {
        const ref = {message_id: m.id, task_id: m.task_id ?? undefined};
        return <li key={m.id}>
          <strong>{data.roles[m.sender]} → {data.roles[m.target]} · {messageState[m.status]}</strong>
          <p>{m.text}</p>{m.answer && <p>答复　{m.answer}</p>}
          {(!disconnected || completed) && m.target === 'OWNER' && m.status === 'RECORDED' && <button className="button secondary" disabled={busy}
            onClick={() => act.mutate({action:'ack', ...ref})}>确认收到</button>}
          {(!disconnected || completed) && m.target === 'OWNER' && (m.status === 'DELIVERED' ||
            (communication === 'VERIFIED' && m.status === 'RECORDED')) && <>
            {m.status === 'RECORDED' && <p>可直接答复，同时记录收悉。由发问人确认闭环。</p>}
            {editor(m.id, '答复 ' + m.text)}<button className="button primary" disabled={busy || !draft[m.id]?.trim()}
              onClick={() => act.mutate({action:'answer', ...ref, text:draft[m.id]})}>提交答复</button>
          </>}
          {(!disconnected || completed) && m.sender === 'OWNER' && m.status === 'ANSWERED' && <button className="button secondary" disabled={busy}
            onClick={() => act.mutate({action:'close', ...ref})}>确认闭环</button>}
        </li>;
      })}</ol>}
    </section>}
    {!readOnly && (unlocked || act.variables?.action === 'unlock') && act.error && <p role="alert">{errorMessage(act.error)}</p>}
  </>;
}
