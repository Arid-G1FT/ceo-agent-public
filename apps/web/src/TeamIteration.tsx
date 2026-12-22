import type { Board } from './OrderBoard';

type Order = Pick<Board['orders'][number], 'task_id' | 'title' | 'receiver' | 'phase' | 'waiting_for'> & {
  kind?: string; branch?: string; slot?: number; manager?: string | null; directions?: string[]; parent_task?: string | null;
};

type Branch = { key: string; title: string; manager: string; design_author?: string; split_author?: string;
  minimum: number; workers: string[]; brief: string };
type Revision = {
  draft?: { id: string; design: Revision['design'] }; question_id?: string;
  actor: string; role: string; reason: string; response: string; evidence: string[];
  question: { challenge: string; condition: string; expected: string; test: string };
  design: {
    solution: string; contract: string; basis: string; alternative?: string | null;
    no_alternative_reason?: string | null; tradeoff: string; dependency: string;
    risk: string; mitigation: string; validation: string;
  };
};
export type Iteration = {
  id: string; workspace: string; sources: Record<string, string>;
  plan_reviews?: { id: string; verdict: string; reason: string }[];
  branches: Branch[]; designs: Record<string, Revision>;
  history: { id: string; status: string; orders: number; version: number }[];
};

const nextStep: Record<string, string> = {
  DISPATCHED: '已派单，待领取', DEPENDENCY: '等待上游独立验收', CLAIMED: '已领单，待开始执行',
  RUNNING: '执行中，待交付', SUBMITTED: '已提交，待独立复核', DONE: '独立复核通过',
  RETURNED: '已退回，待重新领取', REWORK_REQUESTED: '已要求整改，待复核人退回',
  EXPIRED: '租约到期，停止执行并核对领取记录', SUSPENDED: '已暂停，核对阻塞原因',
  FAILED: '执行失败，核对失败记录', CANCELLED: '已取消',
};

function DesignFields({ design }: { design: Revision['design'] }) {
  return <>
      <p><strong>设计依据</strong>　{design.basis}</p>
      <p><strong>输入与输出</strong>　{design.contract}</p>
      <p><strong>{design.alternative ? '备选方案' : '无备选的原因'}</strong>　{design.alternative || design.no_alternative_reason}</p>
      <p><strong>取舍</strong>　{design.tradeoff}</p>
      <p><strong>依赖</strong>　{design.dependency}</p>
      <p><strong>风险</strong>　{design.risk}　<strong>应对</strong>　{design.mitigation}</p>
      <p><strong>验证方法</strong>　{design.validation}</p>
  </>;
}

function DesignReview({ revision, item, branches }: { revision: string; item: Revision; branches: Branch[] }) {
  const { design, question } = item;
  const sources = item.evidence.map(id => id === 'brief' ? '本轮范围' :
    branches.find(branch => branch.key === id)?.title || '其他授权材料');
  return <>
    <p><strong>已采纳方案</strong>　{design.solution}</p>
    <details>
      <summary>设计依据与质询 · {item.role} · {revision.slice(0, 8)}</summary>
      {item.draft && <details>
        <summary>独立首稿 · {item.draft.id.slice(0, 8)}</summary>
        <p>{item.draft.design.solution}</p>
        <DesignFields design={item.draft.design} />
      </details>}
      <p><strong>修订稿</strong>　{design.solution}</p>
      <DesignFields design={design} />
      <p>材料　{sources.join('、')}</p>
      <p><strong>跨专业质询</strong>{item.question_id && ' · ' + item.question_id.slice(0, 8)}　{question.challenge}</p>
      <p>触发条件　{question.condition}<br/>预期结果　{question.expected}<br/>复验方法　{question.test}</p>
      <p><strong>原作者回应</strong>　{item.response}</p>
      <p><strong>主对话采纳理由</strong>　{item.reason}</p>
    </details>
  </>;
}

export function TeamIteration({ iteration, orders }: { iteration: Iteration; orders: Order[] }) {
  const { branches, designs, sources, history } = iteration;
  const byId = new Map(orders.map(order => [order.task_id, order.title]));
  const task = (id: string, label: string) => byId.has(id) ? label + '「' + byId.get(id) + '」' : '上游工单待核对';
  const owner = (order: Order) => order.kind === 'integration' ? undefined :
    branches.find(branch => order.branch ? order.branch === branch.key :
      order.kind === 'mission' && branch.split_author ? branch.split_author === order.receiver :
      order.manager ? branch.manager === order.manager :
      branch.manager === order.receiver || branch.workers.includes(order.receiver));
  const other = orders.filter(order => !owner(order));
  function workerSlot(order: Order, branch?: Branch) {
    if (!branch || (order.kind && order.kind !== 'worker')) return -1;
    if (order.branch === branch.key && order.slot && Number.isInteger(order.slot)
        && order.slot > 0 && order.slot <= branch.workers.length) return order.slot - 1;
    return branch.workers.indexOf(order.receiver);
  }

  function orderList(items: Order[], branch?: Branch) {
    return <ol>{items.map(order => {
      const slot = workerSlot(order, branch);
      const role = order.kind === 'integration' ? '跨专业集成' : order.kind === 'acceptance' ? '专业验收' :
        order.kind === 'mission' || branch?.manager === order.receiver ? '负责人拆单' :
        branch && slot >= 0 ? branch.title + ' Worker ' + (slot + 1) : '执行人待核对';
      return <li key={order.task_id}>
        <strong>{order.title}</strong> · {role} · {nextStep[order.phase] || '请核对工单状态'}
        {!!order.waiting_for.length && <p>{order.waiting_for.map(id => task(id, '等待')).join('、')}</p>}
        {order.parent_task && <div className="muted">{task(order.parent_task, '来自')}</div>}
        {!!order.directions?.length && <div className="muted">关联方案　{order.directions.map(id =>
          designs[id] ? designs[id].role + ' ' + id.slice(0, 8) : '版本待核对').join('、')}</div>}
      </li>;
    })}</ol>;
  }

  return <section aria-label="本轮团队">
    <h2>本轮团队 · {iteration.id}</h2>
    <p>{branches.length} 个专业　{orders.length ?
      '独立复核通过 ' + orders.filter(order => order.phase === 'DONE').length + ' / ' + orders.length + ' 张工单' :
      '本轮尚未派单'}　<span className="muted">未经人工抽验</span></p>
    {branches.map(branch => {
      const assigned = orders.filter(order => owner(order) === branch);
      const workers = new Set(assigned.map(order => workerSlot(order, branch)).filter(slot => slot >= 0));
      const adopted = Object.entries(designs).filter(([, item]) => item.actor === (branch.design_author ?? branch.manager));
      return <section key={branch.key} aria-label={branch.title + '负责人'}>
        <h3>{branch.title}负责人</h3>
        {branch.split_author && <p>原拆单人 {branch.split_author.slice(0, 12)} · 已审拆单和签名保留</p>}
        {branch.design_author && <p>原设计保留 · 设计作者 {branch.design_author.slice(0, 12)} · 当前负责人 {branch.manager.slice(0, 12)}</p>}
        <p>{branch.brief}</p>
        <p>Worker 至少 {branch.minimum} 人，预留 {branch.workers.length} 席。{workers.size ?
          '已派给 ' + workers.size + ' 名 Worker' : '尚未派单给 Worker'}</p>
        {adopted.length ? adopted.map(([id, item]) =>
          <DesignReview key={id} revision={id} item={item} branches={branches} />) :
          assigned.length ? <p role="alert">未找到采纳记录。已有工单，请核对设计版本。</p> :
          <p className="muted">尚无采纳的设计，等待专业会诊与主对话取舍。</p>}
        {!!assigned.length && orderList(assigned, branch)}
      </section>;
    })}
    {!!iteration.plan_reviews?.length && <details>
      <summary>实施方案独立复核意见 · {iteration.plan_reviews.length} 次</summary>
      <ol>{iteration.plan_reviews.map(row => <li key={row.id}>
        <strong>{row.verdict === 'ACCEPT' ? '复核通过' : '退回修改'}</strong> · {row.id.slice(0, 8)}　{row.reason}
      </li>)}</ol>
    </details>}
    {!!other.length && <section aria-label="跨专业及其他工单"><h3>跨专业及其他工单</h3>{orderList(other)}</section>}
    <details>
      <summary>本轮目录及只读来源 · {Object.keys(sources).length} 个文件</summary>
      <p>本轮工作目录　<code>{iteration.workspace}</code></p>
      {Object.keys(sources).length ? <ul>{Object.entries(sources).map(([path, sha]) =>
        <li key={path}><strong>{path}</strong><br/>SHA-256　<code>{sha}</code></li>)}</ul> :
        <p>本轮未引用历史文件。</p>}
    </details>
    {!!history.length && <details>
      <summary>历史轮次 · {history.length} 轮</summary>
      <ol>{history.map(row => <li key={row.id}>{row.id} · v{row.version} · {row.orders} 张工单 · {
        row.status === 'COMPLETED' ? '已完成' : row.status}</li>)}</ol>
    </details>}
  </section>;
}
