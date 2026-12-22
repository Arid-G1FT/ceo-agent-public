import { useEffect, useRef, useState } from 'react';
import type { ReactNode } from 'react';
import { reviewerLabel, taskState } from '../recordLabels';
import { explain, emptyReason, reasonText, seatIndex, useDesk } from './desk';
import { agentLabel, assignment, claimOf, concerns, dependencies, draftOpening, eventTitle, lead, managers, nativeStatus, number, orderRecord, owner, pending,
  pendingHandover, pendingMessages, planningStep, registeredRoles, registration, reviewerOf, scopePending, stamp, submissionOf, ticketStage } from './records';
import type { FileData, Run, Seat, Ticket } from './records';
import { Icon } from './Icon';
import { Portrait } from './Pixels';

export function SeatPortrait({ team, node, role }: { team: FileData; node?: Seat; role: 'root' | 'lead' | 'worker' }) {
  return <Portrait index={role === 'root' ? 0 : seatIndex(team, node)}/>;
}

export function Dialog({ title, children, close }: {
  title: string; children: ReactNode; close: () => void;
}) {
  const ref = useRef<HTMLDialogElement>(null);
  useEffect(() => {
    const el = ref.current!;
    const prev = document.activeElement;
    if (el.showModal) el.showModal();
    else el.setAttribute('open', '');
    return () => {
      el.close?.();
      if (prev instanceof HTMLElement) prev.focus({ preventScroll: true });
    };
  }, []);
  useEffect(() => { if (ref.current) ref.current.scrollTop = 0; }, [title]);
  return <dialog className="ds-dialog" ref={ref} aria-label={title}
    onCancel={e => { e.preventDefault(); close(); }} onClick={e => { if (e.target === ref.current) close(); }}>
    <header className="dialog-top"><h2>{title}</h2>
      <button className="icon-btn" onClick={close} aria-label="关闭"><Icon name="close"/></button>
    </header>
    <div className="sheet-body">{children}</div>
  </dialog>;
}

export function TaskLabel({ task }: { task: Ticket }) {
  const { file, stale } = useDesk();
  const { label, tone } = ticketStage(file, task, stale);
  return <span className={'state ' + tone}>{label}</span>;
}

export function TicketList({ rows }: { rows?: Ticket[] }) {
  const { file, focus, task, stale } = useDesk();
  const current = (rows ?? file.tasks).filter(t => !t.archived);
  const earlier = (rows ?? file.tasks).filter(t => t.archived);
  if (current.length && earlier.length) return <>
    <TicketList rows={current}/>
    <details><summary>历史工单 · {earlier.length}</summary><TicketList rows={earlier}/></details>
  </>;
  return <div className="ticket-list">
    {(rows ?? file.tasks).map(t => <button key={t.task_id} className="ds-row" aria-pressed={task?.task_id === t.task_id}
      onClick={() => focus({ panel: 'ticket', task: t.task_id })}>
      <b className="ds-index">{number(file.tasks.indexOf(t))}</b>
      <span><strong>{t.title}</strong><small>{t.archived && '历史 · '}{owner(file, t)}</small></span>
      <TaskLabel task={t}/><Icon name="next"/>
    </button>)}
    {!(rows ?? file.tasks).length && <p>{stale ? '工单状态未核实。' : emptyReason(file)}</p>}
  </div>;
}

export function ScopeLink() {
  const { file, focus, stale } = useDesk();
  const { draft } = file;
  if (!draft || stale || draft.revoked) return null;
  if (!draft.approval && draft.stage !== 'SCOPING' && !draft.native && !draft.objections?.length && !draft.board) return null;
  return <button className={scopePending(file) ? 'ds-main' : 'ds-quiet'} onClick={() => focus({ panel: 'scope' })}>
    <Icon name="ticket"/>{draft.approval ? '查看待确认范围' : draft.objections?.length ? '查看规划与异议' :
      draft.native ? '查看规划与原生团队' : '查看规划范围'}<Icon name="next"/></button>;
}

export function consoleUrl(projectId: string, page = 'briefing') {
  return '/' + page + '?project=' + encodeURIComponent(projectId);
}

function ProjectLink() {
  const { file, stale } = useDesk();
  if (stale) return null;
  return <a className="ds-quiet" href={consoleUrl(file.project.project_id)}>在控制台打开项目<Icon name="pop"/></a>;
}

export function Todo() {
  const { file, stale, focus } = useDesk();
  if (stale) return <p>状态未核实，已暂停待办操作。</p>;
  const messages = pendingMessages(file);
  const decisions = pending(file);
  const handover = pendingHandover(file);
  return <div className="ds-todos">
    {scopePending(file) && <div className="todo"><strong>{file.project.title}</strong>
      <p>{handover ?? (!file.draft?.approval ? '规划异议待处理' :
        file.draft.approval.delta ? '工单修订待确认新增权限' : '实施范围待确认')} · v{file.draft?.version}</p>
      {handover && <a className="ds-quiet" href={consoleUrl(file.project.project_id, 'chat')}>
        前往控制台核对接续<Icon name="pop"/></a>}
      <ScopeLink/></div>}
    {!!messages && <div className="todo">
      <p>项目问答待处理 · {messages} 条。请在控制台核验身份后查看正文。</p>
      <a className="ds-quiet" href={consoleUrl(file.project.project_id)}>查看项目问答<Icon name="pop"/></a>
    </div>}
    {decisions.map(d => {
      const a = d.requested_action;
      const t = file.tasks.find(t => concerns(d, t));
      return <div className="todo" key={d.decision_id}>
        <strong>{String(a.title || a.summary || d.decision_type)}</strong>
        <p>{d.reason || String(a.reason || a.description || '请核对请求参数。')}</p>
        {t && <button className="ds-quiet" onClick={() => focus({ panel: 'ticket', task: t.task_id })}>
          {t.title}<Icon name="next"/></button>}
        <a className="ds-quiet" href={consoleUrl(file.project.project_id, 'decisions')}>前往控制台核对决策<Icon name="pop"/></a>
      </div>;
    })}
    {!scopePending(file) && !decisions.length && !messages && <p>本项目暂无需要你处理的事项。</p>}
  </div>;
}

export function ProjectRecord({ task }: { task?: Ticket }) {
  const { file, focus } = useDesk();
  const event = task ? orderRecord(file, task) : file.events[0];
  if (!event) return <p>暂无对应的项目记录。</p>;
  return <button className="ds-row" aria-label={'查看项目记录 ' + event.event_id}
    onClick={() => focus({ panel: 'proof', task: task?.task_id, proof: event.event_id })}>
    <Icon name="ticket"/><span><strong>{eventTitle(event)}</strong><small>{event.event_id}</small></span><Icon name="next"/>
  </button>;
}

export function Links({ task, run, review = false }: { task: Ticket; run?: Run; review?: boolean }) {
  const { file, focus } = useDesk();
  if (!run) return review ? <p>尚无评审回执。</p> : <>
    <p>{task.order?.correction_origin ? '尚未收到领取回执。' : '未收到领取回执。'}</p><ProjectRecord task={task}/>
  </>;
  const claim = claimOf(file, run);
  const submitted = submissionOf(file, run);
  const open = (proof: string) => focus({ task: task.task_id, panel: 'proof', proof });
  const check = run.review;
  const artifacts = file.artifacts.filter(a => a.attempt_id === run.attempt_id);
  return <div className="ds-proofs">
    {review ? check ? <button className="ds-row" onClick={() => open(check.review_id)}>
      <Icon name="file"/><span><strong>{reviewerLabel(check.reviewer_type)} · {taskState(check.conclusion || check.status)}</strong>
        <small>{check.review_id} · 未经人工抽验</small></span><Icon name="next"/></button> : <p>尚无评审回执。</p>
      : <>
        {claim && <button className="ds-row" onClick={() => open(claim.event_id)} aria-label={'查看领取回执 ' + claim.event_id}>
          <Icon name="ticket"/><span><strong>领取回执</strong><small>{claim.event_id}</small></span><Icon name="next"/></button>}
        {submitted && <button className="ds-row" onClick={() => open(submitted.event_id)} aria-label={'查看提交回执 ' + submitted.event_id}>
          <Icon name="file"/><span><strong>提交回执</strong><small>{submitted.event_id}</small></span><Icon name="next"/></button>}
        {run.evidence?.map((e,i) => <button className="ds-row" key={e.evidence_id} onClick={() => open(e.evidence_id)}>
          <Icon name="file"/><span><strong>{'证据 ' + number(i) + ' · '}{artifacts.find(a => a.artifact_id === e.artifact_id)?.name ?? '交付证据'}</strong>
            <small>{e.evidence_id}</small></span><Icon name="next"/></button>)}
        {artifacts.filter(a => !run.evidence?.some(e => e.artifact_id === a.artifact_id)).map(a =>
          <button className="ds-row" key={a.artifact_id} onClick={() => open(a.artifact_id)}>
            <Icon name="file"/><span>{a.name}</span><Icon name="next"/></button>)}
        {!claim && !run.evidence?.length && !artifacts.length && <p>尚未提供匹配的领取回执或证据。</p>}
      </>}
  </div>;
}

function Evidence() {
  const { selection, file, task, focus } = useDesk();
  const key = selection.proof;
  const run = task?.runs.find(r => claimOf(file, r)?.event_id === key || submissionOf(file, r)?.event_id === key || r.review?.review_id === key
    || r.evidence?.some(e => e.evidence_id === key || e.artifact_id === key)
    || file.artifacts.some(a => a.attempt_id === r.attempt_id && a.artifact_id === key));
  const event = file.events.find(e => e.event_id === key);
  const registered = event?.event_type === 'ENGINEERING_REGISTERED' && registration(file);
  if (event && !run) return <>
    <h3>{eventTitle(event)}</h3><code>{event.event_id}</code>
    <dl className="ds-facts">
      <div><dt>来源项目</dt><dd>{file.project.title} · {file.project.project_id}</dd></div>
      {task && orderRecord(file, task) === event && <div><dt>对应工单</dt><dd>{task.title} · {task.task_id}</dd></div>}
      <div><dt>记录时间</dt><dd>{stamp(event.created_at)}</dd></div>
      <div><dt>事件</dt><dd>{event.event_type} · #{event.cursor}</dd></div>
      {planningStep(event) && <div><dt>已采纳步骤</dt><dd>{planningStep(event)}</dd></div>}
      {registered && <div><dt>原登记角色</dt><dd>{registeredRoles(registered).join('、')}</dd></div>}
      {typeof event.payload.stage === 'string' && <div><dt>记录阶段</dt><dd>{event.payload.stage}</dd></div>}
    </dl>
    <p>这条记录仅证明对应的项目事件。领取与验收需分别核对。</p>
    <button className="ds-quiet" onClick={() => focus({ panel: 'history' })}>查看项目事件</button>
  </>;
  if (!run || !task || !key) return <p>当前项目未找到对应证据，请重新核对工单。</p>;
  const claim = claimOf(file, run);
  const submitted = submissionOf(file, run);
  const proof = run.evidence?.find(e => e.evidence_id === key || e.artifact_id === key);
  const item = file.artifacts.find(a => a.attempt_id === run.attempt_id && a.artifact_id === (proof?.artifact_id || key));
  const review = run.review?.review_id === key && run.review;
  return <>
    <button className="ds-back" onClick={() => focus({ panel: 'ticket' })}><Icon name="back"/>{task.title}</button>
    <h3>{claim?.event_id === key ? '领取回执' : submitted?.event_id === key ? '提交回执' : review ? '评审回执' : item?.name || '交付证据'}</h3>
    <code>{key}</code>
    <dl className="ds-facts">
      <div><dt>来源项目</dt><dd>{file.project.title} · {file.project.project_id}</dd></div>
      <div><dt>工单</dt><dd>{task.task_id}</dd></div>
      <div><dt>{task.currentRun === run ? '本次执行' : '历史执行'}</dt><dd>{run.attempt_id}</dd></div>
      {claim?.event_id === key && <>
        <div><dt>领取者</dt><dd>{agentLabel(run.host_identity?.agent_id)}</dd></div>
        <div><dt>领取时间</dt><dd>{stamp(claim.created_at)}</dd></div>
        <div><dt>事件</dt><dd>{claim.event_type} · #{claim.cursor}</dd></div>
      </>}
      {submitted?.event_id === key && <>
        <div><dt>提交者</dt><dd>{agentLabel(run.host_identity?.agent_id)}</dd></div>
        <div><dt>提交时间</dt><dd>{stamp(submitted.created_at)}</dd></div>
        <div><dt>提交内容</dt><dd>{run.artifact_ids?.length} 份交付物 · {run.evidence_ids?.length} 条证据</dd></div>
        <div><dt>事件</dt><dd>{submitted.event_type} · #{submitted.cursor}</dd></div>
      </>}
      {review && <>
        <div><dt>复核者</dt><dd>{reviewerOf(file, run)} {reviewerLabel(review.reviewer_type)}</dd></div>
        <div><dt>评审结论</dt><dd>{taskState(review.conclusion ?? review.status)} · 未经人工抽验</dd></div>
        <div><dt>评审时间</dt><dd>{stamp(review.created_at)}</dd></div>
      </>}
      {proof && <div><dt>证据说明</dt><dd>{proof.statement}</dd></div>}
      {item && <>
        <div><dt>文件</dt><dd>{item.content_type} · v{item.version}</dd></div>
        <div><dt>访问范围</dt><dd>{item.access_scope}</dd></div>
        <div><dt>生成时间</dt><dd>{stamp(item.created_at)}</dd></div>
        <div><dt>SHA-256</dt><dd><code>{item.sha256 || '未提供'}</code></dd></div>
      </>}
    </dl>
    {item && <p>办公室只读，可查看证据和文件摘要。</p>}
    {claim?.event_id === key && <p>领取回执只证明此次领取。交付与验收各有独立记录。</p>}
    {submitted?.event_id === key && <p>这张回执证明交付已提交，验收结论请查看独立评审。</p>}
  </>;
}

export function Blockers({ task }: { task: Ticket }) {
  const { file, focus, stale } = useDesk();
  const [why, next] = explain(file, task, stale);
  const deps = dependencies(file, task);
  return <>
    <dl className="ds-facts">
      <div><dt>当前情况</dt><dd>{why}</dd></div>
      <div><dt>下一步</dt><dd>{next}</dd></div>
    </dl>
    {!!deps.length && <section className="ds-deps"><h4>前置依赖</h4>
      {deps.map(d => <button className="ds-row" key={d.id} disabled={!file.tasks.some(t => t.task_id === d.id)}
        onClick={() => focus({ task: d.id, panel: 'ticket' })}>
        <Icon name={d.done && !stale ? 'check' : 'lock'}/><span>{d.name}</span>
        <small>{stale ? '待核实' : d.done ? '已验收' : '等待验收'}</small><Icon name="next"/></button>)}
    </section>}
  </>;
}

export function TaskInfo() {
  const { file, task, focus, stale, selection } = useDesk();
  if (!task) return <><p>{emptyReason(file)}</p><ScopeLink/></>;
  const run = task.currentRun;
  const previous = task.runs.filter(r => r !== run);
  const seat = file.nodes.find(n => n.node_id === task.node_id);
  const relevant = pending(file).some(d => concerns(d, task));
  return <>
    <div className="ticket-heading"><code>{task.task_id}</code><TaskLabel task={task}/></div>
    <h3>{task.archived && '历史工单 · '}{task.title}</h3>
    {task.order?.correction_origin && <p>原单纠错 · 仅限 {task.order.correction_origin.path}。原签收和领取回执保留在历次执行。</p>}
    <button className="ds-row person-line" disabled={!seat} onClick={() => focus({ seat: seat?.node_id, panel: 'person' })}>
      <SeatPortrait team={file} node={seat} role={seat?.runtime_profile === 'project_manager' ? 'lead' : 'worker'}/><span><strong>{owner(file, task)}</strong>
        <small>{claimOf(file, run) ? '本次领取者' : '责任席位'} · {seat?.title ?? file.earlierNodes.find(n => n.node_id === task.node_id)?.title ?? '未上报'}</small></span><Icon name="people"/>
    </button>
    {run && <p>第 {run.execution_round_seq} 次执行 · {stale ? '历史记录' : '记录时间'} · {stamp(run.updated_at || run.created_at)}</p>}
    <Blockers task={task}/>
    {(scopePending(file) || relevant) && !stale && <button className="ds-main" onClick={() => focus({ panel: 'queue' })}>查看待处理事项</button>}
    {task.description && <details><summary>工单说明</summary><p>{task.description}</p></details>}
    <h4>回执与证据</h4>
    <Links task={task} run={run}/>
    <h4>独立评审</h4>
    <Links task={task} run={run} review/>
    {task.order && !stale && <>
      <p>工单沟通和处理需在控制台核验身份。请按工单编号核对收件人。</p>
      <ProjectLink/>
    </>}
    {!!previous.length && <details><summary>历次执行</summary>
      {previous.map(r => <div key={r.attempt_id}><code>{r.attempt_id}</code>
        <p>{taskState(r.status)} · {stamp(r.created_at)}</p><Links task={task} run={r}/><Links task={task} run={r} review/></div>)}
    </details>}
    {selection.seat && seat && file.tasks.filter(t => t.node_id === seat.node_id).length > 1 &&
      <details><summary>该席位的其他工单</summary><TicketList rows={file.tasks.filter(t => t.node_id === seat.node_id && t !== task)}/></details>}
  </>;
}

function Person() {
  const { file, selection, task, stale, visit } = useDesk();
  const seat = file.nodes.find(n => n.node_id === selection.seat);
  const root = selection.seat === 'root' || seat?.runtime_profile === 'router';
  const manager = !root && (seat?.runtime_profile === 'project_manager' || selection.seat === 'lead');
  const worker = !root && !manager;
  const assigned = seat ? file.tasks.filter(t => t.node_id === seat.node_id) : [];
  const order = seat ? assigned.find(t => t === task) ?? assignment(file, seat) : undefined;
  const title = root ? '根协调者' : manager ? '项目负责人' : seat?.runtime_profile === 'independent_reviewer' ? '独立复核' : 'Worker';
  const claimant = worker && order && claimOf(file, order.currentRun) && owner(file, order);
  const name = claimant || seat?.title || (root && agentLabel(file.draft?.approval?.actors[file.draft.approval.lead]?.agent)) || title;
  if (!seat && selection.seat?.startsWith('proposal:')) return <p>提案席位已更新，请重新选择。</p>;
  const context = [file.project.title, file.project.project_id, order?.title, order?.task_id].filter(Boolean).join(' · ');
  return <>
    <div className="member-head">
      <SeatPortrait team={file} node={seat} role={root ? 'root' : manager ? 'lead' : 'worker'}/>
      <div><h3>{name}</h3><p>{title}</p></div>
    </div>
    {!seat && (manager || root) && <>
      <p>{stale ? '席位未核实。' : root && registration(file)?.rootLabel ?
        '原登记根协调者为 ' + registration(file)?.rootLabel + '，当前接续情况请核对原生团队。' :
        registration(file) ? '建项时已登记此角色。暂无对应正式责任席位，登记记录未提供姓名。' :
        draftOpening(file) ? root ? '草案有规划牵头记录，接口未提供姓名。' : '本地草案不设二级负责人，执行席位在派单时建立。' :
        '暂无对应的正式责任席位。'}</p>
      <button className="ds-quiet" onClick={() => visit('team')}>查看角色与回执<Icon name="next"/></button>
    </>}
    <h4>项目对话</h4>
    <p>{context}</p>
    <p>{file.draft?.board ? '项目问答需在控制台核验身份后查看和发送。' : '本项目未提供可核对的席位对话入口。'}</p>
    <ProjectLink/>
    {!worker && <><h4>{root ? '待我处理' : '项目待办'}</h4><Todo/>
        {!scopePending(file) && <ScopeLink/>}
        <button className="ds-quiet fill" onClick={() => visit('project')}><Icon name="plan"/>查看项目详情<Icon name="next"/></button>
    </>}
    {(worker || !!assigned.length) && <><h4>相关工单</h4>{assigned.length ? <TicketList rows={assigned}/> : <p>尚未分配工单。</p>}</>}
  </>;
}

function Scope() {
  const { file, stale } = useDesk();
  const { draft, project } = file;
  if (!draft || draft.revoked || stale) return <p>提案或授权当前不可用，请刷新核对。</p>;
  return <section className="desk-scope">
    <h3>{project.title}</h3>
    <p>{project.project_id} · v{draft.version}</p>
    <p>{draft.scope || '尚未填写规划范围。'}</p>
    {draft.native && <p>{nativeStatus(draft.native)}</p>}
    {draft.reason && <p>{reasonText(draft.reason)}</p>}
    {draft.objections?.map(item => <section key={item.id}>
      <h4>待解决异议</h4><p>{item.detail}</p><p>复核条件 · {item.reopen}</p>
    </section>)}
    {draft.approval && <>
      <h4>提案摘要</h4><code>{draft.approval.digest}</code>
      {draft.approval.plan.tasks.map(t => <p key={t.key}>{t.key} · {t.title}</p>)}
    </>}
    <p>办公室只读。接续、确认、退回和裁决需在控制台核对后提交。</p>
    <ProjectLink/>
    {draft.receipt && <p>机主确认回执 · {draft.receipt.digest} · {stamp(draft.receipt.verified_at)}</p>}
  </section>;
}

export function Events({ limit }: { limit?: number }) {
  const { file, focus } = useDesk();
  const [shown, setShown] = useState(50);
  return <div className="ds-events">
    {file.events.slice(0, limit ?? shown).map(e => {
      const task = file.tasks.find(t => t.task_id === e.payload.task_id || t.runs.some(r => e.payload.attempt_id === r.attempt_id));
      const run = task?.runs.find(r => r.attempt_id === e.payload.attempt_id);
      const proof = run && (claimOf(file, run) === e || submissionOf(file, run) === e ? e.event_id :
        e.event_type === 'HOST_REVIEW_SUBMITTED' && run.review?.review_id === e.payload.review_id ? run.review?.review_id : undefined);
      const content = <>
        <time dateTime={e.created_at}>{stamp(e.created_at, !!limit)}</time>
        <strong>{eventTitle(e)}</strong>
        <small>{task?.title || file.project.title}{!limit && ' · ' + e.event_id}</small>
      </>;
      return <button key={e.event_id} onClick={() => focus(task ?
        { task: task.task_id, panel: proof ? 'proof' : 'ticket', proof } :
        { panel: 'proof', proof: e.event_id })}>{content}</button>;
    })}
    {!limit && shown < file.events.length && <button className="ds-quiet" onClick={() => setShown(n => n + 50)}>
      查看更早的事件 · {shown} / {file.events.length}</button>}
    {!file.events.length && <p>当前没有项目事件。</p>}
  </div>;
}

export function Inspector({ docked = false }: { docked?: boolean }) {
  const { selection, file, focus, stale } = useDesk();
  const panel = selection.panel!;
  const dock = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (docked) dock.current?.querySelector('button')?.focus({ preventScroll: true });
  }, [docked, panel, selection.task, selection.seat]);
  const title = { ticket: '工单详情', person: '席位详情', proof: '回执与证据', scope: '项目规划',
    history: '项目事件', queue: '待我处理', brief: '项目简报' }[panel];
  const close = () => focus({});
  const content = <>
    {stale && <p className="scope-notice">状态未核实 · 上次核实 {stamp(file.checked)}。仅供查阅。</p>}
    {panel === 'person' && <Person key={selection.seat}/>}
    {panel === 'ticket' && <TaskInfo/>}
    {panel === 'proof' && <Evidence/>}
    {panel === 'scope' && <Scope/>}
    {panel === 'history' && <Events/>}
    {panel === 'queue' && <Todo/>}
    {panel === 'brief' && <Brief/>}
  </>;
  if (!docked) return <Dialog title={title} close={close}>
    <small>本机 Kernel · 只读 · {file.project.title} · 未经人工抽验</small>{content}</Dialog>;
  return <div className="docked" ref={dock} key={panel + (selection.task || '')}
    onKeyDown={e => { if (e.key === 'Escape') close(); }}>
    <header className="dialog-top"><h2>{panel === 'person' ? '员工详情' : title}</h2>
      <button className="icon-btn" onClick={close} aria-label="关闭"><Icon name="close"/></button></header>
    <div className="sheet-body">{content}</div>
  </div>;
}

export function Deliverables() {
  const { file, focus } = useDesk();
  if (!file.artifacts.length) return <p>没有可查看的交付物。</p>;
  return <>{file.artifacts.map(a => {
    const t = file.tasks.find(t => t.runs.some(r => r.attempt_id === a.attempt_id));
    return <button key={a.artifact_id} className="ds-row" disabled={!t}
      onClick={() => focus({ panel: 'proof', proof: a.artifact_id, task: t?.task_id })}>
      <Icon name="file"/><span><strong>{a.name}</strong><small>{t?.title || '未关联本项目工单'} · v{a.version}</small></span>
      <Icon name="next"/></button>;
  })}</>;
}

export function Brief() {
  const { file, focus, visit, stale } = useDesk();
  const { project, draft } = file;
  const manager = lead(file);
  return <>
    <h3>{project.title}</h3><code>{project.project_id}</code><p>{project.goal}</p>
    {managers(file).length > 1 ? <button className="ds-quiet" onClick={() => visit('team')}>
      <Icon name="people"/>本轮负责人和 Worker</button> :
      <button className="ds-quiet" onClick={() => focus({ panel: 'person', seat: manager?.node_id ?? 'lead' })}>
        <Icon name="people"/>{manager?.title ?? '项目负责人'} · 席位详情</button>}
    <h4>规划与授权</h4>
    <p>{draft?.scope || '没有可展示的规划范围。'}</p>
    {draft?.reason && <p>{reasonText(draft.reason)}</p>}
    {!!project.expected_deliverables?.length && <p>预期交付 · {project.expected_deliverables.join('、')}</p>}
    {draft?.approval?.plan.tasks.map(t => <p key={t.key}>{t.key}　{t.title} · {t.dependencies.join('、') || '无前置'}</p>)}
    {draft?.receipt && <p>机主回执 · {draft.receipt.digest} · {stamp(draft.receipt.verified_at)}</p>}
    {stale ? <p>状态未核实</p> : <ScopeLink/>}
    <h4>最近事件</h4><Events limit={3}/>
  </>;
}

export function ProjectPicker() {
  const { file, pick, stage, refreshing, projects } = useDesk();
  return <div className="project-pick">
    <label><strong>{file.project.title}</strong><Icon name="down"/>
      <select aria-label="当前项目" value={file.project.project_id} onChange={e => pick(e.target.value)}>
        {projects.map(p => <option key={p.project_id} value={p.project_id}>{p.title} · {p.project_id}</option>)}
      </select>
    </label>
    <span className={'state ' + stage.tone} aria-label="项目状态">{stage.label}</span>
    <span className="ds-checked">{refreshing ? '正在核实…' :
      (stage.tone === 'unknown' ? '记录 ' : '核实 ') + stamp(file.checked, true)}</span>
  </div>;
}
