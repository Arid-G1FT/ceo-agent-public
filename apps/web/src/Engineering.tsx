import { useEffect, useRef, useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { Link, useNavigate } from 'react-router-dom';
import { api, errorMessage } from './api';
import type { EventRecord, Project } from './api';
import { available as validFocus, directoryPath, token, validBoard, type Focus } from './directory/model';
import { Unavailable, useOnline } from './directory/State';
import { ProjectBrief } from './ProjectBrief';
import { nativeFailureLabel, OrderBoard, type AnswerReceipt, type Board, type Communication } from './OrderBoard';
import { TeamIteration, type Iteration } from './TeamIteration';
import { StaffingPanel, type Staffing, type Profile } from './StaffingPanel';

const base = '/api/v1/workbench/projects';
const windowHeaders = { 'X-Workbench-Window': crypto.randomUUID() };
type Budget = { requests: number; tokens: number } | { requests: null; tokens: null };
type Approval = {
  pending_tests?: {objection: string; detail: string; reopen: string; summary: string}[];
  test_digest?: string;
  generation?: string; funding?: {notice: string; limits: {logical_turns:number; sdk_requested_output_max:number; expires_at:string}};
  iteration?: Pick<Iteration, 'id' | 'workspace' | 'branches' | 'sources'>;
  digest: string; version: number; expires_at: string; instance: string; lead: string; reviewer: string;
  actors: Record<string, {agent: string}>; risks: string[]; budget: Budget;
  plan: {
    nodes: { key: string; acceptance: string[]; budget: Budget }[];
    tasks: {key: string; node: string; title: string; description: string; dependencies: string[];
      charter: {tools: string[]; read: string[]; write: string[]; require: string[]; network: string}}[];
  };
  assignments: Record<string, {receiver: string; handoff: string}>;
  blocked: {task: string; missing: string[]}[];
  control_reports?: Record<string, {verified: Record<string, string>}>;
  baseline?: {source: string; destination: string; task: string};
  delta?: Record<string, {tools?: string[]; read?: string[]; write?: string[]}>;
  changes?: Record<string, {receiver: string; description: string}>;
  reason?: string;
};
export type Draft = {
  staffing?: Staffing; staffing_profile?: Profile; staffing_selection?: string; can_suggest_staffing?: boolean;
  iteration?: Iteration;
  snapshot_read_at?: string; project_id: string; version: number; scope: string; stage: string; revoked: boolean; owner_available?: boolean;
  approval?: Approval; reason?: string; receipt?: {digest: string; verified_at: string};
  implementation?: Implementation | {status: 'UNVERIFIED'; revoke_digest?: string};
  communication?: Communication;
  dispatch?: Dispatch;
  unlocked?: boolean; unlocked_until?: string | null; board?: Board; native?: Native; objections?: Objection[];
};

type Dispatch = {
  status: string; attached: boolean; in_flight: boolean; control?: string; calls: number;
  waiting: {task: string | null; reason: string}[];
};

const dispatchLabel: Record<string, string> = {
  RUNNING: '已启用，按工单回执更新进度', PAUSED: '已暂停，保留原工单和用量',
  WAITING: '目前没有可推进的工单', DETACHED: '原桌面通道已断开，请先核对原连接',
  WAITING_ENVIRONMENT: '等待本机服务和原生连接恢复，恢复后先核对授权与账本',
  EXPIRED: '本轮授权已到期', REVOKED: '已撤销实施授权', SUPERSEDED: '原授权已变更',
  NEEDS_ATTENTION: '已停止推进，请核对原连接、执行记录和授权',
  RECONCILE: '等待核对原调用，保留预留量，禁止重发', COMPLETED: '本轮已完成',
  DISABLED: '本机执行已停用', SUSPENDED: '项目暂停或执行条件已改变', NEEDS_OWNER: '等待机主裁决',
};
const waitLabel: Record<string, string> = {
  OWNER: '等待机主答复', ROOT: '等待根协调者处理', HELD: '待重新核对本单',
  NO_PROGRESS: '未取得进展，请检查本单后再暂停并恢复', BUDGET: '已用完批准额度',
  EXPIRED: '原租约已到期', DEPENDENCY: '等待上游复核',
};

function DispatchControls({data, url, unlocked, refresh}: {
  data: Dispatch; url: string; unlocked: boolean; refresh: () => Promise<void>;
}) {
  const paused = data.status === 'PAUSED';
  const send = useMutation({
    mutationFn: () => api(url + '/dispatch', {method:'POST', headers:windowHeaders,
      body:JSON.stringify({action:paused ? 'resume' : 'pause', control:data.control})}),
    onSettled: refresh,
  });
  const available = data.attached && ['RUNNING', 'PAUSED', 'WAITING', 'NEEDS_ATTENTION'].includes(data.status);
  return <section aria-label="本轮自动调度">
    <h3>自动调度</h3>
    <p role="status">{dispatchLabel[data.status] ?? '等待核对调度状态'} · 本轮调度记录 {data.calls} 条</p>
    {data.in_flight && <p>正在处理本次调用。暂停会阻止后续调用，已经生效的动作和用量保留。</p>}
    {data.waiting.map(item => <p key={item.task ?? 'project'}>{item.task?.slice(0, 12) ?? '整个项目'} · {waitLabel[item.reason] ?? item.reason}</p>)}
    {available && (unlocked && data.control
      ? <button className="button" disabled={send.isPending || (paused && data.in_flight)} onClick={() => send.mutate()}>
          {paused ? '恢复自动调度' : '暂停自动调度'}
        </button>
      : <p>请在项目问答中恢复本人身份后操作。</p>)}
    {send.error && <p role="alert">{errorMessage(send.error)}</p>}
  </section>;
}

type Implementation = {
  execution_cost?: {status:string; observed?:number; observed_provider_subtotal?:number|null; original_unsettled?:number; new_started_unsettled?:number; missing_provider_total?:number}|null;
  signed_run?: {status:string; observed_turns:number};
  scope: string; expires_at: string; digest: string; verified_at: string; revoke_digest?: string;
  status: 'ACTIVE' | 'INACTIVE' | 'REVOKED' | 'EXPIRED' | 'COMPLETED';
  increments: {digest: string; verified_at: string; delta: Approval['delta']}[];
  unverified_increments?: {position: number; status: 'UNVERIFIED'; reason: 'APPROVAL_TIME_UNAVAILABLE'}[];
  revocation?: {reason: string; verified_at: string} | null;
};

type RevokedReceipt = {revoked: boolean; reason: string; verified_at: string};

type Objection = {id: string; pending_test?: {summary: string}; issue: 'CEO' | 'FACT' | 'TEST'; detail: string; reopen: string};

function ObjectionReview({item, draft, url, refresh}: {
  item: Objection; draft: Draft; url: string; refresh: () => Promise<void>;
}) {
  const [text, setText] = useState('');
  const send = useMutation({
    mutationFn: () => api(url + '/objection', {
      method: 'POST', headers: windowHeaders, body: JSON.stringify({version: draft.version, objection: item.id, rationale: text.trim()}),
    }),
    onSettled: refresh,
  });
  if (item.issue === 'TEST' && item.pending_test) return <section aria-label="待核实实验">
    <h3>实验记录待核实</h3>
    <p>{item.detail}</p><p>{item.pending_test.summary}</p>
    <p>独立复核通过后，机主可在确认实施范围时一并核实。当前尚未确认。</p>
  </section>;
  const decision = item.issue === 'CEO';
  return <section aria-label="待解决异议">
    <h3>{decision ? '需机主裁决' : item.issue === 'TEST' ? '缺少实验依据' : '等待根协调者核实事实'}</h3>
    <p>{item.detail}</p><p>复核条件 · {item.reopen}</p>
    {(decision || item.issue === 'TEST' && draft.stage === 'PROPOSE') && <form onSubmit={e => e.preventDefault()}>
      <label>{decision ? '裁决意见' : '已实测的结果及依据'}<textarea value={text} onChange={e => setText(e.target.value)}
        maxLength={2000} disabled={send.isPending} /></label>
      <button type="button" className="button secondary" onClick={() => send.mutate()}
        disabled={!draft.owner_available || !!draft.reason || !text.trim() || send.isPending}>
        {decision ? '核对并裁决异议' : '本人核实实验记录'}</button>
      <p>只处理此异议，不批准实施。请在 Windows 验证窗口核对。</p>
      {send.error && <span role="alert">{errorMessage(send.error)}</span>}
    </form>}
  </section>;
}

type ExternalWindow = {status: 'NEEDS_CONFIRMATION' | 'APPROVED' | 'UNAVAILABLE' | 'UNSETTLED' | 'EXHAUSTED' | 'CONFIRMING'; digest?: string;
  limits?: {logical_turns:number; sdk_requested_output_max:number; expires_at:string};
  provider?:string; model?:string; reasoning?:string; bill_status?:string;
  host_token_report?:{observed_turns:number;turns_with_total:number;unresolved_turns:number;observed_complete_turn_total:number|null;started_unsettled_recovery_turns?:number;recovery_reservations_before_send?:number;unverified_recovery_turns?:number;unverified_recovery_returned_turns?:number;unverified_recovery_phase_unknown_turns?:number;unverified_recovery_reported_subtotal?:number|null}|null;
  interruption?:{phase:string; failure_class:string; last_sequence:number|null;
    original_usage?:{input_tokens:number; output_tokens:number}}};

function ExternalFunding({data, url, available, refresh}: {data:ExternalWindow; url:string; available:boolean; refresh:()=>Promise<void>}) {
  const send=useMutation({mutationFn:(choiceId:string) => api(url + '/external-funding', {method:'POST', headers:windowHeaders,
    body:JSON.stringify({digest:data.digest, choice_id:choiceId})}), onSettled:refresh});
  return <section aria-label="DSH 外部 API 用量"><h3>独立 API 用量</h3>
    {data.status === 'UNSETTLED' && data.interruption ? <div role="status">
      <p>上一次规划已开始，但没有可核验的完整结果。原票和可能的外部费用保留，不会重新发送。</p>
      {data.interruption.phase === 'NO_SAVED_DIAGNOSTIC' ? <p>该票没有保存故障诊断，原因未知。</p> :
       <p>SDK 阶段：{data.interruption.phase}；观测类别：{data.interruption.failure_class}；
          最后观测到的原生事件序号：{data.interruption.last_sequence ?? '未知'}。</p>}
      {data.interruption.original_usage && <p>原席完整用量回执：输入 {data.interruption.original_usage.input_tokens}、
        输出 {data.interruption.original_usage.output_tokens} tokens。尚未结算，也未据此采纳提案。</p>}
      <p>先核对原生回执；若无法核清，不能按旧授权继续。不要重复点击开工。</p>
    </div> : data.status === 'UNAVAILABLE' ? <p role="status">当前席位或授权时间窗不可用。不会发送新的模型请求。</p> : <>
      <p>{data.provider} / {data.model} · {data.reasoning}。此窗口最多 {data.limits?.logical_turns} 个 Kernel 逻辑轮次，
        到期时间 {data.limits?.expires_at}。SDK 每步请求最多输出 {data.limits?.sdk_requested_output_max} tokens。</p>
      <p>供应商请求、输入与总 tokens 及费用没有硬上限；外部账单待核，不代表免费。此授权不开工、不授予写文件或发布权限。</p>
      {data.status === 'CONFIRMING' ? <p role="status">先前的机主确认正在处理或尚未核清，不会再次弹窗。</p> :
       data.status === 'UNSETTLED' ? <p role="status">上一次调用尚未核清用量，后续调用已暂停。</p> :
       data.status === 'EXHAUSTED' ? <p role="status">逻辑轮次已用完，不会自动追加。</p> :
       data.status === 'APPROVED' ? <p role="status">本次用量窗口已批准，无需重复确认。</p> :
        <button className="button primary" type="button" onClick={()=>send.mutate(crypto.randomUUID())} disabled={!available || !data.digest || send.isPending}>
          核对并批准本项目的 API 用量</button>}
    </>}
    {data.host_token_report && <p>宿主实报：{data.host_token_report.observed_complete_turn_total == null ? '完整总数未知' : `${data.host_token_report.observed_complete_turn_total} tokens（已核实小计）`}。
      未核清 {data.host_token_report.unresolved_turns} 轮。
      {!!data.host_token_report.started_unsettled_recovery_turns && <span>其中 {data.host_token_report.started_unsettled_recovery_turns} 笔恢复调用已到发送边界，但没有终态，送达及用量未知。</span>}
      {!!data.host_token_report.recovery_reservations_before_send && <span>另有 {data.host_token_report.recovery_reservations_before_send} 笔仅预留，未到发送边界。</span>}
      {!!data.host_token_report.unverified_recovery_returned_turns && <span>另有 {data.host_token_report.unverified_recovery_returned_turns} 笔返回记录无法核实来源，原始小计：{data.host_token_report.unverified_recovery_reported_subtotal ?? '未知'}，不计入已核实数。</span>}
      {!!(data.host_token_report.unverified_recovery_phase_unknown_turns ?? (data.host_token_report.unverified_recovery_returned_turns == null ? data.host_token_report.unverified_recovery_turns : 0)) && <span>另有阶段或凭证未核实的记录，不能判断是否发送。</span>}
      缺失用量不按零计，外部账单待核。</p>}
    {send.error && <p role="alert">{send.error.message}</p>}
  </section>;
}

type Native = {
  external_window?: ExternalWindow;
  status: string; digest?: string; launch_ref?: string; bootstrap_status?: string; expires_at?: string; peer_policy?: string; reason?: string; previous_root?: string;
  roles?: {role: string; agent: string; model: string}[];
  planning_limit?: Budget; verified_at?: string | null; attempt?: string; planning_only?: boolean; can_connect?: boolean; iteration_login?: boolean;
  account?: {source: string; status: string; host_reuse: string; failure?: string | null}; turn_failure?: string;
  resuming?: boolean; records?: number; metering?: string; retiring_messages?: number;
  orders_pending?: boolean; approval?: string; build?: string; turns?: number;
  mission_recovery?: boolean; worker_recovery?: boolean; orders_done?: number; retiring_requests?: string[]; expired?: Record<string, string>;
  development_recovery?: boolean; inherited_files?: Record<string, unknown>; pending_questions?: number;
  interrupted_review?: {key: string; task: string; reserved: number} | null;
  prior_interruption?: {key: string; task: string; reserved: number};
  interrupted_close?: {key: string; reserved: number};
  isolated_close?: {key: string; reserved: number};
  temporary_option?: {digest: string; policy: {expires_at: string}};
  temporary_seats?: {state: 'ACTIVE' | 'STOPPED' | 'EXPIRED' | 'ENDED' | 'UNAVAILABLE';
    rotations: number; grant: string; expires_at: string; stop_digest?: string};
  correction?: {task: string; path: string; sha256: string; review: string; prior_review: string;
    receiver: string; report: string; finding_digest: string; integration_task?: string};
  isolated_reviews?: {key: string; task: string; reserved: number}[];
  orders?: {task_id: string; title: string; attempts: number; completed?: boolean}[];
  previous_limit?: {requests: number; tokens: number; max_call_tokens: number};
};

export const steps: Record<string, string> = {
  BASELINE: '等待根协调者提交基准', TRIAGE: '等待根协调者确定会诊范围',
  FIRST: '专家独立首稿待提交', DEBATE: '等待专家交叉复核', ASSESS: '等待根协调者逐席审阅设计与取舍',
  REVIEW_PLAN: '等待独立复核实际实施方案', CHANGE_DRAFT: '等待工单修订稿',
  REVIEW_CHANGE: '工单修订等待独立复核',
};

export const accountStatus: Record<string, string> = {
  UNCHECKED: '登录状态待核对', CACHED_CHATGPT: '已识别独立登录缓存', NOT_SIGNED_IN: '独立配置尚未登录',
  OTHER_AUTH: '独立配置使用了其他认证方式', UNAVAILABLE: '登录状态暂不可用',
};

function NativeTeam({data, available, url, refresh}: {
  data: Native; available: boolean; url: string; refresh: () => Promise<void>;
}) {
  const [opened, setOpened] = useState<string>();
  const send = useMutation({
    mutationFn: (action: 'connect' | 'succeed' | 'resume_unlimited' | 'resume_orders' |
      'resume_orders_temporary' | 'stop_temporary') => api<{open?: string; attempt?: string}>(url + '/native', {
      method: 'POST', headers: windowHeaders, body: JSON.stringify({action, digest:
        action === 'resume_orders_temporary' ? data.temporary_option?.digest :
        action === 'stop_temporary' ? data.temporary_seats?.stop_digest : data.digest}),
    }),
    onSettled: refresh,
  });
  const busy = send.isPending || !available || !data.digest;
  const seats = data.temporary_seats;
  const option = data.correction && data.temporary_option;
  const connect = data.can_connect === true;
  const issue = nativeFailureLabel(data.turn_failure ?? data.account?.failure);
  return <section aria-label="原生团队">
    <h2>本机原生团队</h2>
    {data.external_window && <ExternalFunding data={data.external_window} url={url} available={available} refresh={refresh} />}
    {data.iteration_login && <p>只为新一轮恢复登录，已完成的工单保持关闭，实施仍须单独批准。</p>}
    {data.status === 'PROFILE_READY' && <p role="status">独立登录已就绪，等待原对话发起新一轮规划。</p>}
    {data.status === 'BUSY' && <p role="status">本机通道正在处理请求，下方显示最近一次已记录的进度。</p>}
    {data.launch_ref && <p>请与发起对话核对本轮标识 <strong>{data.launch_ref}</strong>，不一致请取消。</p>}
    {data.account && <p>本机独立登录 · {accountStatus[data.account.status] ?? '状态待核对'}
      {data.account.host_reuse === 'HOST_LOGIN_UNSUPPORTED' && ' · 宿主登录复用不可用'}</p>}
    {!connect && issue && <p role="alert">{issue}</p>}
    {connect && <>
      {data.status !== 'SIGN_IN' && <p role="alert">{data.reason || issue || '连接未就绪。请检查本机 Codex 后重试。'}</p>}
      {data.orders_pending ? <p>原工单与退回记录已保留。重连后请核对新版本、角色和控制报告。</p> :
        data.resuming ? <p>原规划已保存。先重连本机 Codex，再核对新角色和额度。登录仍有效时无需重新登录。</p> :
        <p>使用独立的本机登录。请本人在官方浏览器页面完成连接。工作台不会索取密码或验证码。</p>}
      <button type="button" className="button secondary" disabled={send.isPending || !data.digest}
        onClick={() => send.mutate('connect')}>连接本机 Codex</button>
    </>}
    {data.status === 'SIGN_IN_BROWSER' && (send.data?.open && data.attempt && data.attempt === send.data.attempt ?
      <form method="post" action={url + '/native/login'} target="_blank" rel="noopener" onSubmit={() => setOpened(data.attempt)}>
        <p role="status">请在 5 分钟内完成官方登录。{data.iteration_login ? '完成后请返回发起对话。' : '登录成功后回到这里核对角色名单。'}</p>
        <input type="hidden" name="open" value={send.data.open} />
        <input type="hidden" name="window" value={windowHeaders['X-Workbench-Window']} />
        <button type="submit" className="button primary" disabled={opened === data.attempt}>打开官方登录页</button>
        <p>新标签页将打开 auth.openai.com。请保留当前工作台，无需再次连接。</p>
      </form> :
      <p role="status">请回到发起连接的工作台打开官方登录页。若已关闭或刷新，5 分钟后可重新连接。</p>)}
    {data.status === 'CONNECTING' && <p role="status">正在核对本机原生角色。就绪后将自动显示名单。</p>}
    {data.status === 'NEEDS_SCOPE' && <p>原生会话已连接，请先保存规划范围。</p>}
    {data.status === 'BLOCKED' && <p role="alert">角色接续受阻 · {data.reason}</p>}
    {data.status === 'DISCONNECTED' && !connect &&
      <p role="alert">原会话已断开。保留原记录，请恢复原通道。</p>}
    {data.status === 'INITIAL_BOOTSTRAP_READY' && <>
      <p>新项目首次登记。以下席位是待核对象，不代表有人已领取工单。</p>
      <ul>{data.roles?.map(s => <li key={s.agent}>{s.role} · {s.agent} · {s.model}</li>)}</ul>
      <p>每个席位只允许一个零工具身份核验回合。使用外部 API，实际账单待核，没有供应商总费用或总 token 硬上限。有效期：{data.expires_at}。</p>
      <p>只有全体真实回执与本次范围一致才自动进入规划；不批准实施或派单。</p>
      <button type="button" className="button primary" disabled={busy} onClick={() => send.mutate('succeed')}>
        {data.bootstrap_status === 'NO_GRANT' ? '核对探针用量与首次规划授权' : '继续已批准的首次核验'}
      </button>
    </>}
    {data.status === 'READY' && <>
      <p>保留原登记。原指定的 {data.previous_root} 将由本次主对话接续，亲自决定会诊和提案。</p>
      <p>仅授权规划。材料、期限和预算不变，暂不复制基线、派单或执行。</p>
      {data.peer_policy === 'ENUM_V1' && <p>首稿封存后只分享领域、方法、验收指标三个选项供相邻专家质询。</p>}
      {data.planning_limit && <p>规划上限 {data.planning_limit.requests} 次 · {data.planning_limit.tokens} tokens</p>}
      <ul>{data.roles?.map(s => <li key={s.agent}>{s.role} · {s.agent} · {s.model}</li>)}</ul>
      <p>在 Windows Hello 窗口核对名单与摘要 {data.digest?.slice(0, 12)}。</p>
      <button type="button" className="button primary" disabled={busy} onClick={() => send.mutate('succeed')}>确认角色接续并开始规划</button>
    </>}
    {data.status === 'RESUME_READY' && data.previous_limit && <>
      <p>保留 {data.records} 条规划记录和已用额度。发起对话不变。接续后重新提案并独立复核，尚未批准实施。</p>
      {!!data.retiring_messages && <p>原席位的 {data.retiring_messages} 条问答将只读留档，不会转交。未解决的问题请在项目问答中重新提问。</p>}
      <p>原登记规划上限 {data.previous_limit.requests} 次、{data.previous_limit.tokens} tokens，单次 {data.previous_limit.max_call_tokens} tokens。</p>
      <p>仅本项目的规划和执行请求次数、单次和总 tokens 将不设上限。继续记录用量，现金为零。期限、材料、文件和网络权限不变。</p>
      <ul>{data.roles?.map(s => <li key={s.agent}>{s.role} · {s.agent} · {s.model}</li>)}</ul>
      <p>请在 Windows Hello 窗口核对本轮标识与摘要 {data.digest?.slice(0, 12)}。取消将保留原规划和额度。</p>
      <button type="button" className="button primary" disabled={busy} onClick={() => send.mutate('resume_unlimited')}>核对角色并确认取消用量上限</button>
    </>}
    {data.status === 'ORDERS_READY' && <>
      {data.development_recovery ? <>
        <p>保留 {data.orders_done} 张已完成工单的原作者与复核签名，保留 {data.turns} 条执行记录。原工单不重派。</p>
        {data.correction ? <>
          <p role="alert">原单纠错仅一次。仅可改 {data.correction.path}，原文件摘要 {data.correction.sha256.slice(0, 12)}。保留旧版本与全部原签名。</p>
          <p>原复核记录 {data.correction.prior_review.slice(0, 12)} · 专业报告独审 {data.correction.review.slice(0, 12)} · 问题摘要 {data.correction.finding_digest.slice(0, 12)}</p>
          {data.correction.integration_task && <p>集成工单 {data.correction.integration_task} 的负责人将收到重审通过的只读正文 {data.correction.path}。不授予文件权限。</p>}
          <p>同岗新席位 {data.correction.receiver.slice(0, 12)} 须亲自重领、核对原件并修改。重新独审通过后才能继续专业验收与集成。请在验证窗口核对报告原文与独审意见。</p>
          {data.isolated_reviews?.map(r => <p key={r.key}>原独审请求 {r.key.slice(0, 12)} 用量未知，保留 {r.reserved} 预留量，无有效结论。</p>)}
          {data.isolated_close && <p>原问答 {data.isolated_close.key.slice(0, 12)} 已答复、未闭环，用量未知，保留 {data.isolated_close.reserved} 预留量。</p>}
        </> : data.interrupted_close ? <>
          {data.isolated_reviews?.map(r => <p key={r.key}>原独审请求 {r.key.slice(0, 12)} 用量未知，保留 {r.reserved} 预留量，无有效结论。</p>)}
          <p role="alert">仅隔离问答确认请求 {data.interrupted_close.key.slice(0, 12)}。原问题已答复、未闭环，用量未知，保留 {data.interrupted_close.reserved} 预留量。不会代为确认。</p>
          <p>结束一个过期的专业验收租约。同岗新负责人须重新领取原验收单。其余验收按依赖继续，开发成果和原签名保留。</p>
        </> : data.prior_interruption ?
          <p>上次独审请求 {data.prior_interruption.key.slice(0, 12)} 用量未知，仍保留 {data.prior_interruption.reserved} 预留量，无有效结论。本次只接续以下独审和待领取的验收。</p> :
          <p>接续后结束 {Object.keys(data.expired ?? {}).length} 个过期租约。接手者须逐件核对 {Object.keys(data.inherited_files ?? {}).length} 件原文件并实际开发。归档 {data.pending_questions} 条未闭环问答，未答问题不作批准。请在 Windows 验证窗口核对原工单问答。</p>}
        {data.interrupted_review && <p role="alert">独审请求 {data.interrupted_review.key.slice(0, 12)} 中断，用量未知。保留 {data.interrupted_review.reserved} 预留量，无有效结论。新独审人须从第一页重审原件。仅在正式退回时，由同角色新席位重领原单并改交。</p>}
      </> : data.worker_recovery ?
        <p>保留 {data.orders_done} 张已审拆单和原作者、原复核人。仅由新席位接续 {(data.orders?.length ?? 0) - (data.orders_done ?? 0)} 张未领取工单，保留 {data.turns} 条执行记录。不重新派单，不转移租约。</p> :
        data.mission_recovery ?
        <p>开发单尚未派发。接续时终止 {Object.keys(data.expired || {}).length} 个已过期的负责人租约，保留 {data.turns} 条执行记录。新负责人须重新领取原工单，分工方案经独立复核后由 Kernel 派单。</p> :
        <p>负责人交付已退改，开发单未领取。保留 {data.turns} 条执行记录，接续后负责人须重新领单开工。</p>}
      {!!data.retiring_requests?.length && <p>归档 {data.retiring_requests.length} 条原领单提醒，不转交给新席位，不算作领取。</p>}
      <p>{data.correction ? '核对新版本、原生角色和本次单文件纠错。' : '仅确认新版本和原生角色。'}原批准 {data.approval?.slice(0, 12)} 的范围、权限、期限及用量约定不变。</p>
      <ul>{data.orders?.map(o => <li key={o.task_id}>{o.title} · 已领取 {o.attempts} 次{data.worker_recovery && (
        data.correction?.task === o.task_id ? " · 已完成，纠错须重新领取" :
        o.completed ? " · 已完成，保留原签名" :
        data.interrupted_review?.task === o.task_id ? " · 已交付，等待重新独审" :
        Object.values(data.expired ?? {}).includes(o.task_id) ? " · 已过期，须重新领取" : " · 未领取，接续执行"
      )}</li>)}</ul>
      <ul>{data.roles?.map(s => <li key={s.agent}>{s.role} · {s.agent} · {s.model}</li>)}</ul>
      <p>在 Windows Hello 窗口核对版本 {data.build?.slice(0, 12)} 和接续摘要 {data.digest?.slice(0, 12)}。</p>
      <details><summary>核对工单、版本和控制报告</summary><pre>{JSON.stringify(data, null, 2)}</pre></details>
      {option && <p>下方普通接续只核对这一次。后续自动接续默认关闭。</p>}
      <button type="button" className="button primary" disabled={busy} onClick={() => send.mutate('resume_orders')}>
        核对新角色并接续原工单
      </button>
      {option && <>
        <p>可选，仅本项目本轮、同角色、同权限。原协调者可在没有在途任务时为未领工单更换原生席位。
          不转移租约或重派已完成工单。保留原件、签名、预算与文件限制。结束或到期自动失效，随时可停用。</p>
        <p>合并核对摘要 {option.digest.slice(0, 12)} · 最迟至 {new Date(option.policy.expires_at).toLocaleString()}</p>
        <button type="button" className="button secondary" disabled={busy || !option.digest}
          onClick={() => send.mutate('resume_orders_temporary')}>核对纠错并允许本轮同岗自动接续</button>
      </>}
    </>}
    {data.status === 'CONNECTED' && <p>本机通道已连接 · {data.planning_only ? '本轮仅规划，实施范围待机主签署' :
      `角色接续回执 ${data.digest?.slice(0, 12) || ''}`}
      {data.metering === 'UNCAPPED' && ' · 本项目请求次数与 tokens 不设上限，继续对账'}</p>}
    {seats && <>
      <p>{({ACTIVE: '已允许本轮同岗自动接续', STOPPED: '自动接续已停用', EXPIRED: '自动接续已过期',
        ENDED: '本轮已结束，自动接续失效', UNAVAILABLE: '无法验证原会话，暂停自动接续'})[seats.state]}
        {' · '}原授权 {seats.grant.slice(0, 12)} · 已自动接续 {seats.rotations} 次 · 最迟至 {new Date(seats.expires_at).toLocaleString()}</p>
      {(seats.state === 'ACTIVE' || seats.state === 'UNAVAILABLE') && seats.stop_digest && <>
        <p>仅停用后续换席，保留当前工单和实施批准。本人核对停用摘要 {seats.stop_digest.slice(0, 12)}。</p>
        <button type="button" className="button secondary" disabled={busy}
          onClick={() => send.mutate('stop_temporary')}>停用本轮自动接续</button>
      </>}
    </>}
    {!available && ['READY', 'RESUME_READY', 'ORDERS_READY'].includes(data.status) &&
      <p role="alert">Windows Hello 验证入口不可用。</p>}
    {send.isPending && <p role="status">{send.variables === 'connect' ? '正在核对独立登录状态…' :
      '请在 Windows 验证窗口核对本次操作。'}</p>}
    {send.error && <p role="alert">{errorMessage(send.error)}</p>}
  </section>;
}

const implementationStatus: Record<Implementation['status'], string> = {
  ACTIVE: '生效中', INACTIVE: '未生效', REVOKED: '已撤销', EXPIRED: '已到期', COMPLETED: '已完成',
};

function ImplementationReview({data, url, available, refresh, onRevoked, roundPending, canStop}: {
  data: NonNullable<Draft['implementation']>; url: string; available: boolean; refresh: () => Promise<void>;
  roundPending: boolean; canStop: boolean;
  onRevoked: (receipt: RevokedReceipt) => void;
}) {
  const [reason, setReason] = useState('');
  const submit = useMutation({
    mutationFn: () => api<RevokedReceipt>(url + '/revoke', {method: 'POST', headers: windowHeaders,
      body: JSON.stringify({digest: data.revoke_digest, reason: reason.trim()})}),
    onSuccess: onRevoked,
    onSettled: refresh,
  });
  return <section aria-label="实施授权">
    {data.status === 'UNVERIFIED' ? <>
      <h2>实施授权 · 未核实</h2>
      <p>批准回执核验时间不可用，待核对。</p>
    </> : <>
    <h2>实施授权 · {roundPending && data.status === 'ACTIVE' ? '本轮待核对' : implementationStatus[data.status]}</h2>
    <p>{roundPending ? '授权记录中的范围' : '已批准范围'}　{data.scope}</p>
    {data.execution_cost && <section aria-label="实施调用记录"><h3>本轮实施调用</h3>
      {data.execution_cost.status === 'VERIFIED_SUBLEDGER' ? <>
        <p>已核回执 {data.execution_cost.observed} 次；已知供应商 token 小计 {data.execution_cost.observed_provider_subtotal ?? '暂无可核总数'}。这不是项目总量。</p>
        <p>旧规划仍有 {data.execution_cost.original_unsettled} 笔用量未知，本轮另有 {data.execution_cost.new_started_unsettled} 笔已发未结。实际外部账单待核。</p>
      </> : <p>实施用量当前无法核验，不能按零计算。</p>}
      {data.signed_run?.status==='STOPPED_NO_REPLAY' && <p role="status">自动推进已停止，不会重发。请核对最后一张工单和调用回执。</p>}
    </section>}
    {roundPending ? <p>已有实施授权记录，暂时无法确认它是否适用于本轮。</p> :
      <p>授权有效至 {new Date(data.expires_at).toLocaleString()} · 批准回执 {data.digest.slice(0, 12)}</p>}
    {!!data.increments.length && <details><summary>已批准的增量权限 · {data.increments.length} 项</summary>
      <pre>{JSON.stringify(data.increments, null, 2)}</pre></details>}
    {data.unverified_increments?.map(item =>
      <p key={item.position}>增量权限第 {item.position} 项待核对，回执核验时间不可用。</p>)}
    {data.revocation && <p>撤销原因　{data.revocation.reason}</p>}
    </>}
    {canStop && (data.status === 'ACTIVE' || data.status === 'UNVERIFIED') && data.revoke_digest &&
      <form onSubmit={e => { e.preventDefault(); submit.mutate(); }}>
      <p>Windows Hello 核对的撤销摘要 {data.revoke_digest.slice(0, 12)}。</p>
      <p>撤销会停止同号当前流程，工作台保留只读工单进度。该流程不会自动重开。</p>
      <label>撤销原因<textarea value={reason} onChange={e => setReason(e.target.value)}
        maxLength={2000} disabled={submit.isPending} /></label>
      <button className="button secondary" disabled={!available || !reason.trim() || submit.isPending}>撤销实施授权</button>
      {submit.isPending && <p role="status">请在 Windows Hello 核对本项目的撤销请求。</p>}
      {!available && <p role="alert">Windows Hello 本人验证入口不可用。</p>}
      {submit.error && <p role="alert">{errorMessage(submit.error)}</p>}
    </form>}
  </section>;
}

function ScopeReview({ approval: a, available, url, refresh }: {
  approval?: Approval; available: boolean; url: string; refresh: () => Promise<void>;
}) {
  const [draft, setDraft] = useState<{digest: string; text: string}>();
  const [confirmed, setConfirmed] = useState<string>();
  const submit = useMutation({
    mutationFn: (body: {action: 'approve' | 'return'; digest: string; reason: string; test_digest?: string; choice_id?:string}) => api(url + '/owner', {
      method: 'POST', headers: windowHeaders, body: JSON.stringify(body),
    }),
    onSettled: () => { setConfirmed(undefined); return refresh(); },
  });
  // The service withholds the approval while the native channel is busy.
  // Keep only local form state and never offer an action on a stale preview.
  if (!a) return submit.isPending ? <p role="status">请在 Windows 验证窗口继续…</p> : null;
  const reason = draft?.digest === a.digest ? draft.text : '';
  const needsTests = !!a.pending_tests?.length || !!a.test_digest;
  const checked = !!a.test_digest && !!a.pending_tests?.length && confirmed === a.digest;
  const waiting = !available || submit.isPending;
  return <section aria-label="待机主确认">
    <h2>{a.delta ? '工单修订已独立复核 · 仅新增权限待确认' : '方案已独立复核 · 等待机主确认'}</h2>
      {a.funding && <section aria-label="本轮实施经费"><strong>独审通过，尚未批准实施</strong><p>确认后按已签工单自动推进；调用状态未知或中断时停止，不会自动重发。</p><p>{a.funding.notice}</p><p>最多 {a.funding.limits.logical_turns} 次逻辑调用；每次 SDK 请求输出设置 {a.funding.limits.sdk_requested_output_max}；截止 {a.funding.limits.expires_at}。</p></section>}
    <p>根协调者 {a.actors[a.lead].agent} · 独立复核 {a.actors[a.reviewer].agent}</p>
    <p>执行合同预算 {a.budget.tokens === null ? (a.funding ? '业务请求次数与 tokens 不设上限；外部费用待核' : '请求次数与 tokens 不设上限，现金为零') :
      `${a.budget.requests} 次请求、${a.budget.tokens} tokens`} · 有效至 {new Date(a.expires_at).toLocaleString()}</p>
    <p>{a.funding ? '文件工具只在本机运行；模型请求按所示外部 API 路线计费。' : '本机离线合同禁止外发。'}原生推理用量由宿主报告，合同预算不代表宿主强制限流。</p>
    <p>风险与限制　{a.risks.join('；')}</p>
    {a.delta ? <>
      <p>增权原因　{a.reason}</p>
      <ol>{Object.entries(a.delta).map(([id, change]) => <li key={id}>
        <strong>{a.actors[a.changes![id].receiver].agent} · {id}</strong>
        <div>{a.changes![id].description}</div>
        {change.tools && <div>新增工具　{change.tools.join('、')}</div>}
        {change.read && <div>新增可读　{change.read.join('、')}</div>}
        {change.write && <div>新增可写　{change.write.join('、')}</div>}
      </li>)}</ol>
    </> : <ol>{a.plan.tasks.map(task => {
      const node = a.plan.nodes.find(n => n.key === task.node)!;
      const assigned = a.assignments[task.key];
      const c = task.charter;
      return <li key={task.key}>
        <strong>{task.title} · {a.actors[assigned.receiver].agent}</strong>
        <div>{task.description}</div>
        <div>交接　{assigned.handoff}</div>
        <div>验收　{node.acceptance.join('；')}</div>
        <div>前置任务　{task.dependencies.join('、') || '无'} · {node.budget.tokens === null ? '节点请求次数与 tokens 不设上限' :
          `节点上限 ${node.budget.requests} 次 / ${node.budget.tokens} tokens`}</div>
        <div>工具　{c.tools.join('、') || '无'} · 网络约定 {c.network === 'deny' ? '禁止' : c.network}</div>
        <div>所需宿主证明　{c.require.join('、') || '无，未证明原生隔离'}</div>
        <div>可读　{c.read.join('、') || '无'} · 可写　{c.write.join('、') || '无'}</div>
      </li>;
    })}</ol>}
    {a.iteration && !a.delta && <section aria-label="本轮 Worker 权限">
    <h3>本次同时批准的 Worker 权限 · {a.iteration.id}</h3>
      <p>各负责人先提交拆分方案，独审通过后自动派单。Worker 本人领单并开工后，只能写分给自己的文件。</p>
      <p>可读本轮已登记的产物 <code>{a.iteration.workspace}/</code> 和以下历史文件。
        {Object.keys(a.iteration.sources).join('、') || '未授权历史文件'}</p>
      <ul>{a.iteration.branches.map(branch => <li key={branch.key}>
        {branch.title} · {branch.minimum} 至 {branch.workers.length} 名 Worker · 限写 <code>{a.iteration!.workspace}/{branch.key}/</code>
      </li>)}</ul>
      <p>只用文字与文件工具，禁止联网和执行命令。回执有效、身份和权限范围不变时，拆单与返工不再重复验证。</p>
    </section>}
    {!!Object.keys(a.control_reports ?? {}).length && <p>本轮原生隔离报告待本人验证。禁止命令和联网，文件操作只走工单授权路径。报告、角色和期限见下方详情。</p>}
    {a.baseline && <p>只读基线 {a.baseline.source} → 项目副本 {a.baseline.destination}。仅在负责人交付通过独审、执行者本人领单后复制。</p>}
    <details><summary>核对全部权限和版本 · {a.digest.slice(0, 12)}</summary><pre>{JSON.stringify(a, null, 2)}</pre></details>
    {a.blocked.map(b => <p key={b.task} role="alert">{b.task} 缺少宿主控制证明 · {b.missing.join('、')}。补齐前禁止派单。</p>)}
    {!available && <p role="alert">Windows Hello 本人验证入口不可用，未派单。请核对当前 Windows 会话与部署。</p>}
    <form onSubmit={e => e.preventDefault()}>
      {needsTests && <fieldset>
        <legend>核实实验记录并确认实施范围</legend>
        <p>以下为根协调者提供的记录，未经人工抽验。确认后仍须验收实际交付。</p>
        {a.pending_tests?.map(test => <div key={test.objection}>
          <h3>{test.detail}</h3><p>复核条件 · {test.reopen}</p><p>{test.summary}</p>
        </div>)}
        <label><input type="checkbox" checked={checked} disabled={waiting}
          onChange={event => setConfirmed(event.target.checked ? a.digest : undefined)} />
          我已核对上述实验记录，愿与本轮实施范围一并确认</label>
      </fieldset>}
      <button type="button" className="button primary"
        disabled={waiting || !!a.blocked.length || !!reason.trim() || (needsTests && !checked)}
        onClick={() => submit.mutate({action: 'approve', digest: a.digest, reason: '', test_digest: a.test_digest, ...(a.generation ? {choice_id:crypto.randomUUID()} : {})})}>{a.delta ? '仅确认新增权限' : '确认实施范围并派单'}</button>
      <span>在 Windows Hello 窗口核对项目、版本和摘要后验证。取消不会批准。</span>
      {!a.generation && <><label>退回原因<textarea value={reason} onChange={e => setDraft({digest: a.digest, text: e.target.value})} maxLength={2000} disabled={waiting} /></label>
      <button type="button" className="button secondary" disabled={waiting || !reason.trim()} onClick={() => submit.mutate({action: 'return', digest: a.digest, reason: reason.trim()})}>退回提案</button></>}
      {submit.isPending && <span role="status">请在 Windows 验证窗口继续…</span>}
      {submit.variables?.digest === a.digest && submit.error && <span role="alert">{errorMessage(submit.error)}</span>}
    </form>
  </section>;
}

export function RegisterProject() {
  const [goal, setGoal] = useState('');
  const request = useRef<{ goal: string; key: string } | null>(null);
  const query = useQueryClient();
  const navigate = useNavigate();
  const launch = useMutation({
    mutationFn: () => {
      if (request.current?.goal !== goal.trim()) request.current = { goal: goal.trim(), key: crypto.randomUUID() };
      return api<Draft>(base, { method: 'POST', body: JSON.stringify(request.current) });
    },
    onSuccess: async ({ project_id }) => {
      await query.invalidateQueries({ queryKey: ['projects'] });
      navigate(`/briefing?project=${encodeURIComponent(project_id)}`);
    },
  });
  return <details className="panel engineering">
    <summary>发起工程项目</summary>
    <form onSubmit={e => { e.preventDefault(); launch.mutate(); }}>
      <label>项目目标<textarea value={goal} maxLength={2000} onChange={e => setGoal(e.target.value)} required /></label>
      <button className="button primary" disabled={!goal.trim() || launch.isPending}>登记并取得项目号</button>
      <span className="muted">只登记和规划，不授予执行权限。</span>
    </form>
    {launch.error && <p role="alert">{errorMessage(launch.error)}</p>}
  </details>;
}

function useValidWindow(expiresAt?: string | null) {
  const expiration = Date.parse(expiresAt ?? '');
  const [expired, setExpired] = useState<number>();
  useEffect(() => {
    if (!Number.isFinite(expiration)) return;
    const remaining = Math.max(0, expiration - Date.now());
    const deadline = performance.now() + remaining;
    const expire = () => setExpired(expiration);
    const check = () => {
      if (Date.now() >= expiration || performance.now() >= deadline) expire();
    };
    const timer = window.setTimeout(expire, remaining);
    check();
    document.addEventListener('visibilitychange', check);
    window.addEventListener('pageshow', check);
    return () => {
      clearTimeout(timer);
      document.removeEventListener('visibilitychange', check);
      window.removeEventListener('pageshow', check);
    };
  }, [expiration]);
  return expiration !== expired && expiration > Date.now();
}

export function Engineering({ project, brief, focus }: { project: Project; brief?: {events:EventRecord[]; live:boolean}; focus?:Focus }) {
  const online=useOnline();
  const key = ['workbench', project.project_id];
  const url = base + '/' + encodeURIComponent(project.project_id);
  const query = useQueryClient();
  const { data, error, isFetchedAfterMount, isFetching } = useQuery({
    queryKey: key, queryFn: () => api<Draft>(url, { headers: windowHeaders }), refetchOnMount: 'always',
    refetchInterval: q => {
      const state = q.state.data?.native?.status;
      if (state === 'CONNECTING' || state === 'SIGN_IN_BROWSER' || state === 'BUSY') return 2500;
      const expiry = q.state.data?.unlocked_until;
      if (expiry) return Math.min(10000, Math.max(1000, Date.parse(expiry) - Date.now()));
      // A new round can need sign-in before it has any database event.
      if (q.state.data?.board?.project_status === 'COMPLETED') {
        if (!state || q.state.data.revoked) return false;
        return q.state.data.native?.iteration_login ? 5000 : 15000;
      }
      return state && state !== 'BLOCKED' ? 10000 : false;
    },
  });
  const [edit, setEdit] = useState<{ text: string; version: number } | null>(null);
  const [revokedProject, setRevokedProject] = useState<string>();
  const [answered, setAnswered] = useState<AnswerReceipt>();
  const [ended, setEnded] = useState<string | null>();
  const windowValid = useValidWindow(data?.unlocked_until) && isFetchedAfterMount && !error &&
    data?.unlocked_until !== ended && (!data?.communication || data.communication === 'VERIFIED');
  const save = useMutation({
    mutationFn: () => api<Draft>(url + '/scope', { method: 'PUT', body: JSON.stringify({ scope: edit?.text, version: edit?.version }) }),
    onSuccess: async () => { setEdit(null); await query.invalidateQueries({ queryKey: key }); },
  });
  if (!data && error) return <p role="alert">{errorMessage(error)}</p>;
  if (!data) return <p role="status">正在读取工程记录…</p>;
  const completed = data.board?.project_status === 'COMPLETED';
  const revoked = data.revoked || revokedProject === project.project_id;
  const shownImplementation = data.implementation;
  const implementation = revoked && shownImplementation && shownImplementation.status !== 'UNVERIFIED'
    ? {...shownImplementation, status: 'REVOKED' as const, revoke_digest: undefined} : shownImplementation;
  // Only the brief asserts current-round attribution. Preserve the original revocation path.
  const trail = data.board?.receipt_trail;
  const roundPending = !!brief && !!implementation && implementation.status !== 'UNVERIFIED' && (
    data.project_id !== project.project_id || trail?.schema !== 1 || trail.project_id !== data.project_id ||
    trail.iteration_id !== (data.iteration?.id ?? null) || (!!data.iteration && !data.iteration.id) ||
    trail.approval?.status !== 'RECORDED' || !trail.approval.ref || trail.approval.ref !== implementation.digest);
  const concealed = (board?: Board) => board && {...board, archived_messages: undefined, requests: [],
    messages: board.messages.map(({id, sender, target, task_id, status}) => ({id, sender, target, task_id, status})),
    orders: board.orders.map(order => ({...order, rework: undefined}))};
  const endSession = () => {
    setEnded(data.unlocked_until);
    query.setQueryData<Draft>(key, current => current && {
      ...current, unlocked: false, unlocked_until: null, communication: 'RECOVERY_REQUIRED', board: concealed(current.board),
    });
  };
  const markRevoked = (receipt: RevokedReceipt) => {
    if (!receipt.revoked) return;
    setRevokedProject(project.project_id);
    query.setQueryData<Draft>(key, current => current && {
      ...current, revoked: true, unlocked: false, unlocked_until: null, approval: undefined, objections: undefined,
      implementation: current.implementation && current.implementation.status !== 'UNVERIFIED'
        ? {...current.implementation, status: 'REVOKED', revoke_digest: undefined, revocation: receipt}
        : current.implementation,
      board: concealed(current.board),
    });
  };
  const orderBoard=data.board && <OrderBoard key={url + '/' + (data.communication && windowValid ? data.unlocked_until : '')}
      data={data.board} focus={focus} url={url} unlocked={!!data.unlocked && windowValid} readOnly={revoked}
      unlockedUntil={data.unlocked_until} communication={data.communication} onEnded={endSession} onAnswered={setAnswered}
      disconnected={!!data.native && !['CONNECTED', 'BUSY'].includes(data.native.status)}
      headers={windowHeaders} available={!!data.owner_available} refresh={() => query.invalidateQueries({ queryKey: key })} />;
  if (focus) {
    if (!online || !isFetchedAfterMount || error || revoked || focus.project!==project.project_id) return <Unavailable />;
    // An answer leaves the inbox. Confirm only this visit's write against the refreshed, unlocked board.
    if (focus.kind === 'message' && answered) {
      if (focus.id !== answered.id || !windowValid || !data.unlocked || answered.windowUntil !== data.unlocked_until ||
          !validBoard(data, focus.project) || focus.round !== token(data)) return <Unavailable />;
      const rows = data.board!.messages.filter(m => m.id === answered.id);
      const row = rows[0];
      if (rows.length === 1 && row.target === 'OWNER' && row.sender === answered.sender &&
          (row.task_id ?? undefined) === answered.taskId && row.answer_at === answered.answeredAt &&
          (row.status === 'ANSWERED' || row.status === 'CLOSED')) {
        return <section className="panel engineering" aria-label="答复结果">
          <h1>{project.title}</h1>
          <p role="status">{row.status === 'CLOSED' ? '提问人已确认，本次问答已结束。' : '答复已记录，等待提问人确认。'}</p>
          <Link to={directoryPath}>返回跨项目目录</Link>
        </section>;
      }
      return isFetching ? <p role="status">正在核对答复记录…</p> : <Unavailable />;
    }
    if (!validFocus(data,focus)) return <Unavailable />;
    return <section className="panel engineering" aria-label="目录原项"><h1>{project.title}</h1><p>项目 {project.project_id} · {focus.kind==='role' ? data.board!.roles[focus.id] : focus.id}</p>
      {focus.kind==='approval' ? <ScopeReview key={focus.id} approval={data.approval} available={!!data.owner_available} url={url} refresh={()=>query.invalidateQueries({queryKey:key})}/> : orderBoard}</section>;
  }
  return <section className="panel engineering" aria-label="工程工作台">
    <span className="eyebrow">工程项目 · {project.project_id} · v{data.version}</span>
    <h1>{project.title}</h1>
    <p>{project.goal}</p>
    {brief && data.project_id===project.project_id && !revoked && <ProjectBrief
      key={project.project_id+':'+(data.iteration?.id ?? data.version)}
      data={data} events={brief.events} fresh={brief.live && !isFetching && !error && isFetchedAfterMount}
      asOf={data.snapshot_read_at ? Date.parse(data.snapshot_read_at) : NaN} permitted={!!data.unlocked && windowValid} />}
    {!revoked && (data.staffing || data.can_suggest_staffing) && <StaffingPanel key={url + data.version}
      advice={data.staffing} editable={!!data.can_suggest_staffing} initial={data.staffing_selection}
      profile={data.staffing_profile} save={async (mode, profile) => {await api(url + '/staffing-preference', {method: 'PUT', headers: windowHeaders,
        body: JSON.stringify({version: data.version, mode, ...(profile ? {profile} : {})})}); await query.invalidateQueries({queryKey: key});}} />}
    {error && <p role="alert">{errorMessage(error)}</p>}
    {data.stage !== 'SCOPING' && <p>实施范围　{data.scope}</p>}
    {!completed && !revoked && data.dispatch && (error || !isFetchedAfterMount
      ? <p role="status">无法确认调度进度。电脑休眠、断电或服务离线时无法执行，恢复后须核对原连接和账本。</p>
      : <DispatchControls key={url} data={data.dispatch} url={url} unlocked={!!data.unlocked && windowValid}
          refresh={() => query.invalidateQueries({queryKey: key})} />)}
    {!revoked && data.iteration && <TeamIteration iteration={data.iteration} orders={data.board?.orders ?? []} />}
    {(!completed || data.native?.iteration_login || data.native?.status === 'BUSY') && !revoked && data.native && <NativeTeam key={url} url={url} data={data.native}
      available={!!data.owner_available} refresh={() => query.invalidateQueries({ queryKey: key })} />}
    {!completed && !revoked && !data.reason && (!data.native || data.native.status === 'CONNECTED') &&
      steps[data.stage] && <p>{steps[data.stage]}</p>}
    {!revoked && !completed && data.reason && data.stage !== 'SCOPING' &&
      !(data.native?.resuming && data.reason === 'NATIVE_DISCONNECTED') && <p role="alert">当前阻塞 · {data.reason}</p>}
    {!completed && !revoked && (data.approval || (data.native?.status === 'BUSY' &&
      ['AWAITING_APPROVAL', 'CHANGE_APPROVAL'].includes(data.stage))) &&
      <div id="engineering-approval"><ScopeReview key={url + '/' + data.version} approval={data.native?.status === 'BUSY' ? undefined : data.approval}
        available={!!data.owner_available} url={url} refresh={() => query.invalidateQueries({ queryKey: key })} /></div>}
    {!revoked && data.objections?.map(item => <ObjectionReview key={item.id} item={item} draft={data}
      url={url} refresh={() => query.invalidateQueries({ queryKey: key })} />)}
    {!revoked && !data.reason && !data.objections?.length && data.stage === 'PROPOSE' && <p>等待重新提案或首次提交方案</p>}
    {completed ? <p>项目已完成</p> : !revoked && data.stage === 'ACTIVE' && <p>已派单 · 领取、交付和复核按各工单回执核对。</p>}
    {implementation ? <ImplementationReview
      key={implementation.revoke_digest ?? (implementation.status === 'UNVERIFIED' ? undefined : implementation.digest)}
      canStop={!revoked && !completed && project.status !== 'COMPLETED' &&
        (implementation.status !== 'UNVERIFIED' || data.project_id === project.project_id)}
      data={implementation} roundPending={roundPending} url={url} available={!!data.owner_available} onRevoked={markRevoked}
      refresh={() => query.invalidateQueries({queryKey: key})} /> :
      data.receipt && <p>机主批准回执 · {data.receipt.digest.slice(0, 12)} · {new Date(data.receipt.verified_at).toLocaleString()}</p>}
    {orderBoard}
    {revoked ? <p role="alert">已撤销，禁止继续执行。</p> : data.stage === 'SCOPING' && <>
      <p className="inline-alert neutral">已登记 · 规划草案 · 尚未授予执行权限</p>
      <form onSubmit={e => { e.preventDefault(); save.mutate(); }}>
        <label>规划范围<textarea rows={4} maxLength={2000} value={edit?.text ?? data.scope} disabled={save.isPending}
          placeholder="说明交付内容、允许使用的材料、限制与验收条件"
          onChange={e => setEdit({ text: e.target.value, version: edit?.version ?? data.version })} /></label>
        <button className="button primary" disabled={!edit?.text.trim() || save.isPending}>保存规划草案</button>
        {save.isSuccess && !edit && <span role="status">草案已保存，等待负责人提交方案。</span>}
        {save.error && <span role="alert">{errorMessage(save.error)}</span>}
      </form>
    </>}
  </section>;
}
